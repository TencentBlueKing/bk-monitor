from unittest.mock import patch

from django.test import TestCase
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.log_clustering.constants import ClusteringRuntimePhaseEnum
from apps.log_clustering.handlers.quix.replacement_import import import_log_replacements
from apps.log_clustering.models import ClusteringConfig, LogClusteringRuntime
from apps.log_clustering.serializers import ClusteringConfigSerializer
from apps.log_search.models import LogIndexSet


class TestLogReplacementImport(TestCase):
    def setUp(self):
        self.index_set = LogIndexSet(index_set_id=1, space_uid="example__space")
        self.config = ClusteringConfig.objects.create(
            index_set_id=self.index_set.index_set_id,
            bk_biz_id=2,
            min_members=10,
            max_log_length=100,
            filter_rules=[],
        )
        self.params = {
            "index_set_id": self.index_set.index_set_id,
            "bk_biz_id": self.config.bk_biz_id,
            "task_id": "test-task",
            "generation": 1,
            "sink": {"namespace": "example", "name": "example-sink"},
            "log_replacements": [{"method": "literal", "pattern": " label ", "replacement": " "}],
        }

    @patch("apps.log_clustering.handlers.quix.replacement_import.TransferApi")
    @patch("apps.log_clustering.handlers.quix.replacement_import.get_request_tenant_id", return_value="test")
    @patch("apps.log_clustering.handlers.quix.replacement_import.Space.get_tenant_id", return_value="test")
    @patch.object(LogIndexSet, "get_indexes", return_value=[{"result_table_id": "synthetic_logs"}])
    def test_sync_after_v4_readback_is_idempotent(self, _indexes, _tenant, _request_tenant, transfer):
        transfer.get_log_clustering_status.return_value = {"replacement_import_ready": True}

        self.assertEqual(import_log_replacements(self.index_set, self.params), self.params)
        self.config.refresh_from_db()
        updated_at = self.config.updated_at
        self.assertEqual(import_log_replacements(self.index_set, self.params), self.params)
        self.config.refresh_from_db()

        self.assertEqual(self.config.updated_at, updated_at)
        self.assertEqual(self.config.filter_rules, [])
        self.assertEqual(self.config.log_replacements, self.params["log_replacements"])
        self.assertFalse(LogClusteringRuntime.objects.exists())
        self.assertEqual([call[0] for call in transfer.mock_calls], ["get_log_clustering_status"] * 2)

    @patch("apps.log_clustering.handlers.quix.replacement_import.TransferApi")
    @patch("apps.log_clustering.handlers.quix.replacement_import.get_request_tenant_id", return_value="test")
    @patch("apps.log_clustering.handlers.quix.replacement_import.Space.get_tenant_id", return_value="test")
    @patch.object(LogIndexSet, "get_indexes", return_value=[{"result_table_id": "synthetic_logs"}])
    def test_rejects_wrong_business_and_unready_resources(self, _indexes, _tenant, _request_tenant, transfer):
        with self.assertRaises(PermissionDenied):
            import_log_replacements(self.index_set, {**self.params, "bk_biz_id": 3})
        transfer.get_log_clustering_status.assert_not_called()

        transfer.get_log_clustering_status.return_value = {"replacement_import_ready": False}
        with self.assertRaises(ValidationError):
            import_log_replacements(self.index_set, self.params)
        self.config.refresh_from_db()
        self.assertEqual(self.config.log_replacements, [])

    def test_serializer_preserves_whitespace_and_requires_text(self):
        serializer = ClusteringConfigSerializer(data={"bk_biz_id": 2, **self.params})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["log_replacements"], self.params["log_replacements"])

        rules = [{"method": "literal", "pattern": 12, "replacement": ""}]
        serializer = ClusteringConfigSerializer(data={"bk_biz_id": 2, "log_replacements": rules})
        self.assertFalse(serializer.is_valid())

    @patch("apps.log_clustering.handlers.quix.replacement_import.TransferApi")
    @patch("apps.log_clustering.handlers.quix.replacement_import.get_request_tenant_id", return_value="test")
    @patch("apps.log_clustering.handlers.quix.replacement_import.Space.get_tenant_id", return_value="test")
    def test_updates_only_the_matching_runtime(self, _tenant, _request_tenant, transfer):
        runtime = LogClusteringRuntime.objects.create(
            index_set_id=self.index_set.index_set_id,
            bk_biz_id=self.config.bk_biz_id,
            bk_tenant_id="test",
            collector_config_id=1,
            table_id="synthetic_logs",
            bk_data_id=1,
            phase=ClusteringRuntimePhaseEnum.RUNNING.value,
            bkfara_task_id=self.params["task_id"],
            generation=self.params["generation"],
            active_config={"log_filter": []},
            sink=self.params["sink"],
        )
        transfer.get_log_clustering_status.return_value = {"replacement_import_ready": True}

        with self.assertRaises(ValidationError):
            import_log_replacements(self.index_set, {**self.params, "generation": 2})
        transfer.get_log_clustering_status.assert_not_called()

        self.assertEqual(import_log_replacements(self.index_set, self.params), self.params)
        runtime.refresh_from_db()
        self.assertEqual(runtime.active_config, {"log_filter": [], "log_replacements": self.params["log_replacements"]})
        self.assertIsNone(runtime.pending_config)

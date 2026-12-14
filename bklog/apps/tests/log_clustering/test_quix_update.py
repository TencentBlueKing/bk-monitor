import base64
import json
from unittest.mock import MagicMock, Mock, patch

from django.test import TestCase

from apps.exceptions import ApiRequestError
from apps.log_clustering.constants import (
    ClusteringOperationStatusEnum,
    ClusteringOperationTypeEnum,
    ClusteringRuntimePhaseEnum,
)
from apps.log_clustering.exceptions import QuixClusteringParamsInvalidException
from apps.log_clustering.handlers.quix.adapter import build_clustering_config
from apps.log_clustering.handlers.quix.handler import QuixClusteringHandler
from apps.log_clustering.handlers.quix.operation import (
    POLL_INTERVAL_SECONDS,
    QuixClusteringOperationRunner,
)
from apps.log_clustering.models import ClusteringConfig, LogClusteringOperation, LogClusteringRuntime
from apps.log_search.models import LogIndexSet
from apps.tests.log_clustering.test_quix_operation import (
    ADOPTED_STATUS,
    INDEX_SET_ID,
    QUIX_CONFIG,
    create_enable_operation,
)

ERROR_RULES = [{"fields_name": "level", "op": "=", "value": ["ERROR"]}]
WARN_RULES = [{"fields_name": "level", "op": "=", "value": ["WARN"]}]
ADOPTED = {
    **ADOPTED_STATUS,
    "clustering_status": {"configuration_applied": True},
}


def create_running_runtime() -> LogClusteringRuntime:
    operation = create_enable_operation()
    LogClusteringOperation.objects.filter(pk=operation.pk).update(status=ClusteringOperationStatusEnum.SUCCESS.value)
    runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
    runtime.phase = ClusteringRuntimePhaseEnum.RUNNING.value
    runtime.active_config = {**build_clustering_config("log", ERROR_RULES), "kafka_cluster_id": 21}
    runtime.pending_config = None
    runtime.bkfara_task_id = "task-uuid"
    runtime.save()
    ClusteringConfig.objects.create(
        index_set_id=INDEX_SET_ID,
        bk_biz_id=2,
        min_members=1,
        max_dist_list="0.5",
        predefined_varibles="",
        delimeter="",
        max_log_length=1000,
        clustering_fields="log",
        filter_rules=ERROR_RULES,
    )
    return runtime


class TestQuixUpdateRunner(TestCase):
    def setUp(self):
        runtime = create_running_runtime()
        runtime.phase = ClusteringRuntimePhaseEnum.UPDATING.value
        runtime.pending_config = {**build_clustering_config("log", WARN_RULES), "kafka_cluster_id": 21}
        runtime.save()
        _, self.operation = LogClusteringRuntime.start_operation(
            INDEX_SET_ID, ClusteringOperationTypeEnum.UPDATE.value, {"filter_rules": WARN_RULES}
        )
        LogIndexSet.objects.create(index_set_id=INDEX_SET_ID, space_uid="bkcc__2")
        self.transfer = MagicMock()
        self.transfer.set_log_clustering_config.return_value = {
            "sink": {"name": "sink"},
            "databus": {"name": "databus"},
        }
        self.transfer.get_log_clustering_status.return_value = ADOPTED
        self.bkfara = MagicMock()
        for target, value in (
            ("apps.log_clustering.handlers.quix.operation.TransferApi", self.transfer),
            ("apps.log_clustering.handlers.quix.operation.BkFaraApi", self.bkfara),
            ("apps.log_clustering.handlers.quix.operation.get_quix_config", Mock(return_value=QUIX_CONFIG)),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_operation(self):
        return QuixClusteringOperationRunner(self.operation.operation_id).run()

    def test_update_waits_for_link_without_promoting_rules(self):
        self.transfer.get_log_clustering_status.return_value = {**ADOPTED, "ready": False}

        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)

        self.assertEqual(
            LogClusteringOperation.objects.get(pk=self.operation.pk).status,
            ClusteringOperationStatusEnum.RUNNING.value,
        )
        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual(runtime.phase, ClusteringRuntimePhaseEnum.UPDATING.value)
        self.assertEqual(runtime.active_config["log_filter"][0]["value"], ["ERROR"])
        self.assertEqual(runtime.pending_config["log_filter"][0]["value"], ["WARN"])

    def test_filter_update_applies_config_without_draining_or_touching_model(self):
        self.assertIsNone(self.run_operation())
        self.transfer.operate_log_clustering.assert_not_called()
        self.assertEqual(self.bkfara.mock_calls, [])
        set_params = self.transfer.set_log_clustering_config.call_args.args[0]
        self.assertEqual(set_params["binding"]["log_filter"][0]["value"], ["WARN"])
        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual(runtime.phase, ClusteringRuntimePhaseEnum.RUNNING.value)
        self.assertEqual(runtime.active_config["log_filter"][0]["value"], ["WARN"])
        self.assertIsNone(runtime.pending_config)
        self.assertEqual(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).filter_rules, WARN_RULES)

    def test_resource_not_ready_does_not_promote_filter(self):
        self.transfer.get_log_clustering_status.return_value = {"ready": False}
        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual(runtime.active_config["log_filter"][0]["value"], ["ERROR"])
        self.transfer.operate_log_clustering.assert_not_called()

    def test_receipt_retry_does_not_repeat_config_write(self):
        self.transfer.get_log_clustering_status.return_value = {**ADOPTED, "ready": False}
        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.transfer.get_log_clustering_status.return_value = ADOPTED
        self.assertIsNone(self.run_operation())
        self.transfer.set_log_clustering_config.assert_called_once()

    def prepare_model_update(self, mixed=False):
        self.parameters = {"predefined_variables": "encoded-regex", "delimeter": "encoded-delimiter", "depth": 7}
        self.operation.operation_type = (
            ClusteringOperationTypeEnum.UPDATE.value if mixed else ClusteringOperationTypeEnum.UPDATE_MODEL.value
        )
        self.operation.request_snapshot = {
            "update_model": True,
            "model_parameters": self.parameters,
            "filter_rules": WARN_RULES,
        }
        self.operation.save()
        if not mixed:
            LogClusteringRuntime.objects.filter(index_set_id=INDEX_SET_ID).update(pending_config=None)
        self.bkfara.get_task_parameters.side_effect = [
            {"control_version": 4},
            {"control_version": 5, "training": {"parameters": self.parameters}},
        ]

    def test_model_update_uses_existing_task_and_version_without_metadata(self):
        self.prepare_model_update()
        self.assertIsNone(self.run_operation())
        payload = self.bkfara.update_task_parameters.call_args.args[0]
        self.assertEqual(
            payload,
            {
                "task_id": "task-uuid",
                "expected_control_version": 4,
                "training": {"parameters": self.parameters},
                "Idempotency-Key": self.operation.get_idempotency_key("update_model_parameters"),
            },
        )
        self.assertEqual(
            {call[0] for call in self.bkfara.mock_calls}, {"get_task_parameters", "update_task_parameters"}
        )
        self.assertEqual(self.transfer.mock_calls, [])
        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual((runtime.bkfara_task_id, runtime.control_version, runtime.phase), ("task-uuid", 5, "running"))
        self.assertEqual(runtime.active_config["log_filter"][0]["value"], ["ERROR"])

    def test_model_write_retry_preserves_version_payload_and_idempotency(self):
        from apps.exceptions import ApiRequestError

        self.prepare_model_update()
        self.bkfara.update_task_parameters.side_effect = [ApiRequestError("timeout"), {}]
        self.assertIsNotNone(self.run_operation())
        self.assertIsNone(self.run_operation())
        first, second = self.bkfara.update_task_parameters.call_args_list
        self.assertEqual(first, second)
        self.assertEqual(self.bkfara.get_task_parameters.call_count, 2)

    def test_model_parameters_must_be_read_back_before_success(self):
        self.prepare_model_update()
        self.bkfara.get_task_parameters.side_effect = [{"control_version": 4}, {"control_version": 4, "training": {}}]
        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.operation.refresh_from_db()
        self.assertNotEqual(self.operation.status, ClusteringOperationStatusEnum.SUCCESS.value)
        self.bkfara.get_task_parameters.side_effect = None
        self.bkfara.get_task_parameters.return_value = {
            "control_version": 5,
            "training": {"parameters": self.parameters},
        }
        self.assertIsNone(self.run_operation())
        self.bkfara.update_task_parameters.assert_called_once()

    def test_model_rejection_does_not_rebuild_or_apply_filter(self):
        from apps.log_clustering.handlers.quix.operation import MAX_STEP_RETRIES

        self.prepare_model_update(mixed=True)
        self.bkfara.get_task_parameters.side_effect = None
        self.bkfara.get_task_parameters.return_value = {"control_version": 4}
        self.bkfara.update_task_parameters.side_effect = RuntimeError("TRAINING_STATE_REBUILD_REQUIRED")
        for _ in range(MAX_STEP_RETRIES):
            self.run_operation()
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.status, ClusteringOperationStatusEnum.FAILED.value)
        self.assertIn("TRAINING_STATE_REBUILD_REQUIRED", self.operation.last_error)
        self.assertEqual(
            {call[0] for call in self.bkfara.mock_calls}, {"get_task_parameters", "update_task_parameters"}
        )
        self.assertEqual(self.transfer.mock_calls, [])

    def test_version_conflict_reads_back_matching_target(self):
        self.prepare_model_update()
        failure = ApiRequestError("CONTROL_VERSION_CONFLICT")
        failure.http_status = 409
        self.bkfara.update_task_parameters.side_effect = failure
        saved = {"control_version": 5, "training": {"parameters": self.parameters}}
        self.bkfara.get_task_parameters.side_effect = [{"control_version": 4}, saved, saved]
        self.assertIsNone(self.run_operation())
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.status, "success")
        self.bkfara.update_task_parameters.assert_called_once()

    def test_mixed_update_applies_filter_only_after_model_config_confirmed(self):
        self.prepare_model_update(mixed=True)
        self.bkfara.get_task_parameters.side_effect = [{"control_version": 4}, {"control_version": 4, "training": {}}]
        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.transfer.set_log_clustering_config.assert_not_called()
        self.bkfara.get_task_parameters.side_effect = None
        self.bkfara.get_task_parameters.return_value = {
            "control_version": 5,
            "training": {"parameters": self.parameters},
        }
        self.assertIsNone(self.run_operation())
        self.transfer.set_log_clustering_config.assert_called_once()
        self.transfer.operate_log_clustering.assert_not_called()


@patch("apps.log_clustering.tasks.quix.run_quix_clustering_operation.delay")
class TestQuixClusteringHandlerUpdate(TestCase):
    def setUp(self):
        self.runtime = create_running_runtime()
        self.index_set = LogIndexSet(index_set_id=INDEX_SET_ID, space_uid="bkcc__2")

    @patch("apps.log_clustering.handlers.quix.operation.BkFaraApi")
    def test_rejected_mixed_update_releases_index_for_correction_and_close(self, bkfara, mock_delay):
        handler = QuixClusteringHandler(self.index_set)
        bkfara.get_task_parameters.return_value = {"control_version": 4, "training": {"parameters": {}}}
        for http_status in (409, 422):
            operation_id = handler.update({"filter_rules": WARN_RULES, "max_log_length": 2000})
            error = ApiRequestError("parameters rejected")
            error.http_status = http_status
            bkfara.update_task_parameters.side_effect = error
            self.assertIsNone(QuixClusteringOperationRunner(operation_id).run())
            operation = LogClusteringOperation.objects.get(operation_id=operation_id)
            self.assertEqual(operation.status, "canceled")
            self.assertIn("parameters rejected", operation.last_error)
            config = ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID)
            self.assertEqual((config.filter_rules, config.max_log_length), (ERROR_RULES, 1000))
            self.runtime.refresh_from_db()
            self.assertEqual((self.runtime.phase, self.runtime.pending_config), ("running", None))
        self.assertTrue(handler.disable())

    def test_storage_switch_triggers_clustering_follow(self, mock_delay):
        from apps.log_databus.handlers.etl.transfer import TransferEtlHandler

        self.index_set.storage_cluster_id = 1
        self.index_set.save()
        etl = TransferEtlHandler()
        etl.data = Mock(index_set_id=INDEX_SET_ID, clean_template_id=None, is_clustering=False, table_id="logs")
        etl.collector_config_id = None
        params = dict(etl_config="bk_log_text", table_id="logs", retention=7, allocation_min_days=0, storage_replies=1)
        cluster_info = {"cluster_type": "elasticsearch", "cluster_config": {"version": "7.10", "custom_option": {}}}
        storage = Mock()
        storage.return_value.get_cluster_info_by_id.return_value = cluster_info
        with (
            patch("apps.log_databus.handlers.etl.transfer.StorageHandler", storage),
            patch.object(TransferEtlHandler, "check_es_storage_capacity"),
            patch("apps.log_databus.handlers.etl.transfer.EtlStorage") as etl_storage,
            patch.object(
                TransferEtlHandler,
                "_update_or_create_index_set",
                return_value={"index_set_id": INDEX_SET_ID, "scenario_id": "log"},
            ),
            patch("apps.log_databus.handlers.etl.transfer.user_operation_record"),
            patch("apps.log_databus.handlers.etl.transfer.CollectorHandler"),
            patch("apps.log_clustering.tasks.quix.follow_quix_clustering_storage.delay") as follow,
        ):
            # 切存储不再要求先关闭聚类，提交后触发聚类表跟随；未切换时不触发。
            for cluster_id, expected in ((1, 0), (2, 1)):
                with self.captureOnCommitCallbacks(execute=True):
                    etl.update_or_create(storage_cluster_id=cluster_id, **params)
                self.assertEqual(follow.call_count, expected)
            follow.assert_called_with(INDEX_SET_ID)

            # 聚类未关闭时不能切到非 ES 集群，且不会先改结果表；关闭后放行。
            storage.return_value.get_cluster_info_by_id.return_value = {
                "cluster_type": "doris",
                "cluster_config": {"version": "", "custom_option": {}},
            }
            etl_storage.reset_mock()
            with self.assertRaises(QuixClusteringParamsInvalidException):
                etl.update_or_create(storage_cluster_id=3, **params)
            etl_storage.get_instance.assert_not_called()
            LogClusteringRuntime.objects.filter(pk=self.runtime.pk).update(
                phase=ClusteringRuntimePhaseEnum.STOPPED.value
            )
            etl.update_or_create(storage_cluster_id=3, **params)
            etl_storage.get_instance.assert_called_once()

    def test_follow_storage_redeclares_running_clustering(self, mock_delay):
        from apps.log_clustering.tasks.quix import follow_quix_clustering_storage

        self.runtime.sink = {"name": "sink"}
        self.runtime.save(update_fields=["sink"])
        follow_quix_clustering_storage(INDEX_SET_ID)
        operation = LogClusteringOperation.objects.get(
            index_set_id=INDEX_SET_ID, operation_type=ClusteringOperationTypeEnum.UPDATE.value
        )
        self.assertEqual(operation.request_snapshot, {"filter_rules": ERROR_RULES, "update_model": False})
        self.runtime.refresh_from_db()
        self.assertEqual(self.runtime.phase, ClusteringRuntimePhaseEnum.UPDATING.value)
        mock_delay.assert_called_once_with(operation.operation_id)

        # 已有在途操作或非运行阶段时跳过，不影响切存储本身。
        mock_delay.reset_mock()
        follow_quix_clustering_storage(INDEX_SET_ID)
        LogClusteringOperation.objects.filter(pk=operation.pk).update(
            status=ClusteringOperationStatusEnum.SUCCESS.value
        )
        LogClusteringRuntime.objects.filter(pk=self.runtime.pk).update(phase=ClusteringRuntimePhaseEnum.STOPPED.value)
        follow_quix_clustering_storage(INDEX_SET_ID)
        mock_delay.assert_not_called()

    def test_follow_storage_skips_runtime_without_sink(self, mock_delay):
        from apps.log_clustering.tasks.quix import follow_quix_clustering_storage

        follow_quix_clustering_storage(INDEX_SET_ID)
        follow_quix_clustering_storage(INDEX_SET_ID + 1)
        self.assertFalse(
            LogClusteringOperation.objects.filter(operation_type=ClusteringOperationTypeEnum.UPDATE.value).exists()
        )
        mock_delay.assert_not_called()

    def test_changed_rules_start_update(self, mock_delay):
        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        runtime.active_config["kafka_cluster_id"] = 21
        runtime.active_config["result_mode"] = "append"
        runtime.save()
        operation_id = QuixClusteringHandler(self.index_set).update(
            {"filter_rules": WARN_RULES, "regex_template_id": 3}
        )

        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual(runtime.phase, ClusteringRuntimePhaseEnum.UPDATING.value)
        self.assertEqual(runtime.pending_config["log_filter"][0]["value"], ["WARN"])
        self.assertEqual(runtime.pending_config["result_mode"], "append")
        self.assertEqual(runtime.pending_config["kafka_cluster_id"], 21)
        self.assertEqual(runtime.active_config["log_filter"][0]["value"], ["ERROR"])
        clustering_config = ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual((clustering_config.filter_rules, clustering_config.regex_template_id), (ERROR_RULES, 3))
        mock_delay.assert_called_once_with(operation_id)

    def test_update_rolls_back_operation_when_pending_config_save_fails(self, mock_delay):
        original_save = LogClusteringRuntime.save

        def fail_after_save(runtime, *args, **kwargs):
            original_save(runtime, *args, **kwargs)
            if "pending_config" in kwargs.get("update_fields", []):
                raise RuntimeError("pending config save interrupted")

        with patch.object(LogClusteringRuntime, "save", fail_after_save):
            with self.assertRaisesRegex(RuntimeError, "pending config save interrupted"):
                QuixClusteringHandler(self.index_set).update({"filter_rules": WARN_RULES})

        self.runtime.refresh_from_db()
        self.assertEqual(self.runtime.phase, ClusteringRuntimePhaseEnum.RUNNING.value)
        self.assertIsNone(self.runtime.pending_config)
        self.assertFalse(
            LogClusteringOperation.objects.filter(operation_type=ClusteringOperationTypeEnum.UPDATE.value).exists()
        )
        self.assertEqual(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).filter_rules, ERROR_RULES)
        mock_delay.assert_not_called()

    def test_unchanged_rules_start_model_update_when_parameters_changed(self, mock_delay):
        result = QuixClusteringHandler(self.index_set).update({"filter_rules": ERROR_RULES, "max_log_length": 2000})
        operation = LogClusteringOperation.objects.get(operation_id=result)
        self.assertEqual(operation.operation_type, ClusteringOperationTypeEnum.UPDATE_MODEL.value)
        self.assertEqual(operation.request_snapshot["model_parameters"], {"max_log_length": 2000})
        self.runtime.refresh_from_db()
        self.assertIsNone(self.runtime.pending_config)
        mock_delay.assert_called_once_with(result)

    def test_length_update_ignores_equivalent_regex_encoding(self, mock_delay):
        rules = ["JOB:任务", r"ID:\d+"]
        stored = base64.b64encode(json.dumps(rules, ensure_ascii=True, indent=2).encode()).decode()
        submitted = base64.b64encode(json.dumps(rules, ensure_ascii=False, separators=(",", ":")).encode()).decode()
        ClusteringConfig.objects.filter(index_set_id=INDEX_SET_ID).update(predefined_varibles=stored)
        handler = QuixClusteringHandler(self.index_set)

        self.assertIsNone(handler.update({"predefined_varibles": submitted, "max_log_length": 1000}))
        params = {"predefined_varibles": submitted, "max_log_length": 2000}
        operation_id = handler.update(params)
        mock_delay.assert_called_once_with(operation_id)
        self.assertEqual(handler.update(params), operation_id)
        operation = LogClusteringOperation.objects.get(operation_id=operation_id)
        self.assertEqual(operation.request_snapshot["model_parameters"], {"max_log_length": 2000})
        self.assertEqual(operation.request_snapshot["business_fields"], {"max_log_length": 2000})
        self.assertEqual(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).predefined_varibles, stored)

    @patch("apps.log_clustering.handlers.quix.operation.TransferApi")
    @patch("apps.log_clustering.handlers.quix.operation.BkFaraApi")
    def test_model_fields_reach_existing_task_from_handler(self, bkfara, transfer, mock_delay):
        params = {
            "min_members": 5,
            "predefined_varibles": "encoded-regex",
            "delimeter": "encoded-delimiter",
            "max_log_length": 2000,
            "is_case_sensitive": 1,
        }
        ClusteringConfig.objects.filter(index_set_id=INDEX_SET_ID).update(depth=7)
        operation_id = QuixClusteringHandler(self.index_set).update(params)
        expected = {
            "min_members": 5,
            "predefined_variables": "encoded-regex",
            "delimeter": "encoded-delimiter",
            "max_log_length": 2000,
            "is_case_sensitive": 1,
        }
        # 异步执行使用已提交的快照，不读取后来变化的页面配置。
        ClusteringConfig.objects.filter(index_set_id=INDEX_SET_ID).update(delimeter="later-change")
        bkfara.get_task_parameters.side_effect = [
            {"control_version": 4},
            {"control_version": 5, "training": {"parameters": expected}},
        ]
        self.assertIsNone(QuixClusteringOperationRunner(operation_id).run())
        self.assertEqual(bkfara.update_task_parameters.call_args.args[0]["training"]["parameters"], expected)
        self.assertEqual(bkfara.update_task_parameters.call_args.args[0]["task_id"], "task-uuid")
        self.assertEqual(transfer.mock_calls, [])
        self.assertEqual(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).delimeter, "encoded-delimiter")

    @patch("apps.log_clustering.handlers.quix.operation.BkFaraApi")
    def test_regex_update_preserves_runtime_parameter_values(self, bkfara, mock_delay):
        config = ClusteringConfig.objects.filter(index_set_id=INDEX_SET_ID)
        saved_distances = "0.1,0.3,0.5,0.7,0.9"
        config.update(max_dist_list=saved_distances)
        handler = QuixClusteringHandler(self.index_set)
        params = {"predefined_varibles": "encoded-regex", "max_log_length": 1000, "filter_rules": ERROR_RULES}

        operation_id = handler.update(params)
        expected = {"predefined_variables": "encoded-regex"}
        bkfara.update_task_parameters.return_value = {"operation_id": "remote-update", "status": "WAITING"}
        bkfara.get_clustering_operation.side_effect = [{"status": "WAITING"}, {"status": "SUCCEEDED"}]
        bkfara.get_task_parameters.side_effect = [
            {"control_version": 4},
            {
                "control_version": 5,
                "training": {
                    "parameters": {
                        **expected,
                        "max_log_length": 1000,
                        "max_dist_list": "0.5",
                        "max_child": 128,
                        "min_members": 2,
                    }
                },
            },
        ]

        self.assertEqual(QuixClusteringOperationRunner(operation_id).run(), POLL_INTERVAL_SECONDS)
        bkfara.get_task_parameters.assert_called_once()
        self.assertEqual(config.get().predefined_varibles, "")

        self.assertIsNone(QuixClusteringOperationRunner(operation_id).run())
        bkfara.update_task_parameters.assert_called_once()
        bkfara.get_clustering_operation.assert_called_with({"operation_id": "remote-update"})
        self.assertEqual(bkfara.update_task_parameters.call_args.args[0]["training"]["parameters"], expected)
        self.assertEqual(LogClusteringOperation.objects.get(operation_id=operation_id).status, "success")
        self.assertEqual(config.get().predefined_varibles, "encoded-regex")
        self.assertEqual(config.get().max_dist_list, saved_distances)
        self.assertIsNone(handler.update(params))
        mock_delay.assert_called_once_with(operation_id)

    @patch("apps.log_clustering.handlers.quix.operation.BkFaraApi")
    def test_superseded_shared_rule_operation_does_not_save_config(self, bkfara, mock_delay):
        operation_id = QuixClusteringHandler(self.index_set).update({"max_log_length": 2000})
        bkfara.get_task_parameters.return_value = {"control_version": 4}
        bkfara.update_task_parameters.return_value = {"operation_id": "remote-update", "status": "WAITING"}
        bkfara.get_clustering_operation.return_value = {"status": "SUPERSEDED"}

        self.assertIsNone(QuixClusteringOperationRunner(operation_id).run())
        self.assertEqual(LogClusteringOperation.objects.get(operation_id=operation_id).status, "canceled")
        self.assertEqual(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).max_log_length, 1000)

    @patch("apps.log_clustering.handlers.quix.operation.BkFaraApi")
    def test_close_requires_readback_after_model_write(self, bkfara, mock_delay):
        from apps.log_clustering.handlers.quix.operation import MAX_STEP_RETRIES

        handler = QuixClusteringHandler(self.index_set)
        operation_id = handler.update({"max_log_length": 2000})
        bkfara.update_task_parameters.return_value = {"status": "SUCCEEDED"}
        bkfara.get_task_parameters.side_effect = [
            {"control_version": 3},
            *[RuntimeError("readback unavailable")] * MAX_STEP_RETRIES,
        ]
        for _ in range(MAX_STEP_RETRIES):
            QuixClusteringOperationRunner(operation_id).run()

        with self.assertRaises(QuixClusteringParamsInvalidException):
            handler.disable()
        operation = LogClusteringOperation.objects.get(operation_id=operation_id)
        self.assertEqual(operation.status, ClusteringOperationStatusEnum.FAILED.value)
        self.assertEqual(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).max_log_length, 1000)

        bkfara.get_task_parameters.side_effect = [
            {"control_version": 4, "training": {"parameters": operation.request_snapshot["model_parameters"]}}
        ]
        handler.retry(operation_id)
        self.assertIsNone(QuixClusteringOperationRunner(operation_id).run())
        bkfara.update_task_parameters.assert_called_once()
        self.assertEqual(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).max_log_length, 2000)
        close = LogClusteringOperation.objects.get(operation_id=handler.disable())
        self.assertEqual(close.operation_type, ClusteringOperationTypeEnum.DISABLE.value)

    @patch("apps.log_clustering.handlers.quix.operation.BkFaraApi")
    def test_resubmit_after_failed_version_read_and_close_uses_existing_task(self, bkfara, mock_delay):
        from apps.log_clustering.handlers.quix.operation import MAX_STEP_RETRIES

        handler = QuixClusteringHandler(self.index_set)
        params = {"delimeter": "new-delimiter"}
        first = handler.update(params)
        bkfara.get_task_parameters.side_effect = RuntimeError("version unavailable")
        for _ in range(MAX_STEP_RETRIES):
            QuixClusteringOperationRunner(first).run()
        self.assertEqual(LogClusteringOperation.objects.get(operation_id=first).status, "failed")
        handler.disable()
        self.assertEqual(LogClusteringOperation.objects.get(operation_id=first).status, "canceled")
        self.assertEqual(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).delimeter, "")

        # 关闭和重开完成后任务身份保留，重新提交相同配置必须继续更新该任务。
        LogClusteringOperation.objects.filter(index_set_id=INDEX_SET_ID, operation_type="disable").update(
            status="success"
        )
        LogClusteringRuntime.objects.filter(index_set_id=INDEX_SET_ID).update(phase="running")
        second = handler.update(params)
        expected = LogClusteringOperation.objects.get(operation_id=second).request_snapshot["model_parameters"]
        bkfara.get_task_parameters.side_effect = [
            {"control_version": 3},
            {"control_version": 4, "training": {"parameters": expected}},
        ]
        self.assertIsNone(QuixClusteringOperationRunner(second).run())
        self.assertEqual(bkfara.update_task_parameters.call_args.args[0]["task_id"], "task-uuid")
        self.assertEqual(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).delimeter, "new-delimiter")

    def test_unchanged_parameters_do_not_create_operation(self, mock_delay):
        result = QuixClusteringHandler(self.index_set).update({"max_log_length": 1000})
        self.assertIsNone(result)
        mock_delay.assert_not_called()

    def test_mixed_update_snapshots_both_changes(self, mock_delay):
        result = QuixClusteringHandler(self.index_set).update({"filter_rules": WARN_RULES, "delimeter": "new"})
        operation = LogClusteringOperation.objects.get(operation_id=result)
        self.assertEqual(operation.operation_type, ClusteringOperationTypeEnum.UPDATE.value)
        self.assertEqual(operation.request_snapshot["filter_rules"], WARN_RULES)
        self.assertEqual(operation.request_snapshot["model_parameters"]["delimeter"], "new")
        self.assertTrue(operation.request_snapshot["update_model"])

    def test_model_update_can_resume_same_target_but_rejects_new_target(self, mock_delay):
        handler = QuixClusteringHandler(self.index_set)
        first_id = handler.update({"delimeter": "new"})
        LogClusteringOperation.objects.filter(operation_id=first_id).update(
            status=ClusteringOperationStatusEnum.FAILED.value
        )
        self.assertEqual(handler.update({"delimeter": "new"}), first_id)
        with self.assertRaises(QuixClusteringParamsInvalidException):
            handler.update({"delimeter": "different"})
        with self.assertRaises(QuixClusteringParamsInvalidException):
            handler.update({"delimeter": "new", "regex_template_id": 3})
        self.assertEqual(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).delimeter, "")

    def test_existing_full_parameter_snapshot_can_be_resumed(self, mock_delay):
        from apps.log_clustering.handlers.dataflow.dataflow_handler import DataFlowHandler

        handler = QuixClusteringHandler(self.index_set)
        params = {"max_log_length": 2000}
        operation_id = handler.update(params)
        operation = LogClusteringOperation.objects.get(operation_id=operation_id)
        config = ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID)
        config.max_log_length = params["max_log_length"]
        full_parameters = DataFlowHandler.get_clustering_training_params(config)
        operation.request_snapshot["model_parameters"] = full_parameters
        operation.status = ClusteringOperationStatusEnum.FAILED.value
        operation.save(update_fields=["request_snapshot", "status"])

        self.assertEqual(handler.update(params), operation_id)
        operation.refresh_from_db()
        self.assertEqual(operation.request_snapshot["model_parameters"], full_parameters)
        with self.assertRaises(QuixClusteringParamsInvalidException):
            handler.update({"max_log_length": 3000})

    def test_inflight_update_cannot_silently_revert_business_filter(self, mock_delay):
        first_id = QuixClusteringHandler(self.index_set).update({"filter_rules": WARN_RULES})
        mock_delay.reset_mock()

        with self.assertRaises(QuixClusteringParamsInvalidException):
            QuixClusteringHandler(self.index_set).update({"filter_rules": ERROR_RULES})

        self.runtime.refresh_from_db()
        self.assertEqual(self.runtime.pending_config["log_filter"][0]["value"], ["WARN"])
        self.assertEqual(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).filter_rules, ERROR_RULES)
        self.assertEqual(
            list(
                LogClusteringOperation.objects.filter(
                    operation_type=ClusteringOperationTypeEnum.UPDATE.value
                ).values_list("operation_id", flat=True)
            ),
            [first_id],
        )
        mock_delay.assert_not_called()

    @patch("apps.log_clustering.handlers.quix.handler.CollectorConfig.objects.get")
    @patch("apps.log_clustering.handlers.quix.operation.TransferApi")
    @patch("apps.log_clustering.handlers.quix.operation.BkFaraApi")
    def test_field_update_is_applied_to_existing_binding(self, bkfara, transfer, collector_get, mock_delay):
        collector_get.return_value.get_etl_config.return_value = {"fields": [{"field_name": "message"}]}
        self.index_set.save()
        handler = QuixClusteringHandler(self.index_set)
        operation_id = handler.update({"clustering_fields": "message"})
        self.assertEqual(handler.update({"clustering_fields": "message"}), operation_id)
        with self.assertRaises(QuixClusteringParamsInvalidException):
            handler.update({"clustering_fields": "log"})

        transfer.set_log_clustering_config.return_value = {"sink": {"name": "sink"}}
        transfer.get_log_clustering_status.return_value = {**ADOPTED, "ready": False}
        runner = QuixClusteringOperationRunner(operation_id)
        with patch("apps.log_clustering.handlers.quix.operation.get_quix_config", return_value=QUIX_CONFIG):
            self.assertEqual(runner.run(), POLL_INTERVAL_SECONDS)
        binding = transfer.set_log_clustering_config.call_args.args[0]["binding"]
        self.assertEqual(binding["input_mapping"], {"log": "message", "timestamp": "dtEventTimeStamp"})
        self.assertEqual(binding["task_id"], self.runtime.bkfara_task_id)
        config = ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual(config.clustering_fields, "log")

        transfer.get_log_clustering_status.return_value = ADOPTED
        self.assertIsNone(QuixClusteringOperationRunner(operation_id).run())
        self.runtime.refresh_from_db()
        config.refresh_from_db()
        self.assertEqual(config.clustering_fields, "message")
        self.assertEqual(self.runtime.active_config["input_mapping"]["log"], "message")
        self.assertIsNone(handler.update({"clustering_fields": "message"}))
        transfer.set_log_clustering_config.assert_called_once()
        self.assertEqual(bkfara.mock_calls, [])

    @patch("apps.log_clustering.handlers.quix.handler.CollectorConfig.objects.get")
    def test_unknown_field_rejected_before_update(self, collector_get, mock_delay):
        collector_get.return_value.get_etl_config.return_value = {"fields": [{"field_name": "message"}]}
        with self.assertRaises(ValueError):
            QuixClusteringHandler(self.index_set).update({"clustering_fields": "missing"})
        self.runtime.refresh_from_db()
        self.assertIsNone(self.runtime.pending_config)
        mock_delay.assert_not_called()

    def test_stopped_runtime_rejects_update(self, mock_delay):
        LogClusteringRuntime.objects.filter(pk=self.runtime.pk).update(phase=ClusteringRuntimePhaseEnum.STOPPED.value)

        with self.assertRaises(QuixClusteringParamsInvalidException):
            QuixClusteringHandler(self.index_set).update({"filter_rules": WARN_RULES})
        self.assertEqual(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).filter_rules, ERROR_RULES)

    def test_resubmitting_same_rules_resumes_failed_update(self, mock_delay):
        first_id = QuixClusteringHandler(self.index_set).update({"filter_rules": WARN_RULES})
        LogClusteringOperation.objects.filter(operation_id=first_id).update(
            status=ClusteringOperationStatusEnum.FAILED.value
        )

        second_id = QuixClusteringHandler(self.index_set).update({"filter_rules": WARN_RULES})

        self.assertEqual(second_id, first_id)
        self.assertEqual(
            LogClusteringOperation.objects.get(operation_id=first_id).status,
            ClusteringOperationStatusEnum.PENDING.value,
        )

    def test_omitted_filter_rules_keep_existing_rules(self, mock_delay):
        result = QuixClusteringHandler(self.index_set).update({"max_log_length": 2000})

        self.assertIsNotNone(result)
        clustering_config = ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual((clustering_config.filter_rules, clustering_config.max_log_length), (ERROR_RULES, 1000))
        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual(runtime.phase, ClusteringRuntimePhaseEnum.UPDATING.value)
        mock_delay.assert_called_once_with(result)

    def test_update_before_enable_finished_is_rejected(self, mock_delay):
        LogClusteringRuntime.objects.filter(pk=self.runtime.pk).update(
            phase=ClusteringRuntimePhaseEnum.ENABLING.value, active_config={}
        )

        with self.assertRaises(QuixClusteringParamsInvalidException):
            QuixClusteringHandler(self.index_set).update({"filter_rules": WARN_RULES})
        mock_delay.assert_not_called()

    def test_resubmitting_same_rules_while_running_returns_current_operation(self, mock_delay):
        first_id = QuixClusteringHandler(self.index_set).update({"filter_rules": WARN_RULES})
        LogClusteringOperation.objects.filter(operation_id=first_id).update(
            status=ClusteringOperationStatusEnum.RUNNING.value
        )
        mock_delay.reset_mock()

        second_id = QuixClusteringHandler(self.index_set).update({"filter_rules": WARN_RULES})

        self.assertEqual(second_id, first_id)
        mock_delay.assert_not_called()

    def test_access_status_reports_progress_of_update(self, mock_delay):
        operation_id = QuixClusteringHandler(self.index_set).update({"filter_rules": WARN_RULES})
        LogClusteringOperation.objects.filter(operation_id=operation_id).update(
            status=ClusteringOperationStatusEnum.RUNNING.value, step="register_query_routes"
        )

        status = QuixClusteringHandler(self.index_set).get_access_status()

        self.assertEqual(status["flow_create"]["status"], "SUCCESS")
        self.assertEqual(status["flow_run"], {"status": "RUNNING", "message": "register_query_routes"})

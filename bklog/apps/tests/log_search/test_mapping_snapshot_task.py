from unittest.mock import patch

from django.test import TestCase

from apps.log_search.exceptions import GrepRouteTargetTableNotReadyException
from apps.log_search.models import LogIndexSet, Scenario
from apps.log_search.tasks.mapping import sync_mapping_snapshot_subtask
from apps.utils.log import LoggerTraceback


class TestSyncMappingSnapshotSubtask(TestCase):
    """字段快照刷新任务的分支选择与日志分级。"""

    def setUp(self):
        self.index_set = LogIndexSet.objects.create(
            index_set_name="review_task_snapshot",
            space_uid="bkcc__2",
            scenario_id=Scenario.ES,
        )
        self.manual_doris_index_set = LogIndexSet.objects.create(
            index_set_name="review_task_snapshot_manual_doris",
            space_uid="bkcc__2",
            scenario_id=Scenario.ES,
            support_doris=True,
            doris_table_id="591_review_task.__doris__",
        )

    @staticmethod
    def _log_message(message):
        return f"{LoggerTraceback.build_message('')}{message}"

    def test_skips_route_snapshot_when_capability_disabled(self):
        with (
            patch("apps.log_search.models.LogIndexSet.sync_fields_snapshot") as mock_fields,
            patch("apps.log_search.models.LogIndexSet.sync_grep_route_fields_snapshot") as mock_route,
            self.assertLogs("root", level="INFO") as logs,
        ):
            sync_mapping_snapshot_subtask(self.index_set.index_set_id)

        mock_fields.assert_called_once_with()
        mock_route.assert_not_called()
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(logs.records[0].levelname, "INFO")
        self.assertEqual(
            logs.records[0].getMessage(),
            self._log_message(
                f"[sync_single_index_set_mapping_snapshot] index_set({self.index_set.index_set_id}) sync success"
            ),
        )

    def test_syncs_route_snapshot_when_capability_enabled(self):
        with (
            patch("apps.log_search.models.LogIndexSet.sync_fields_snapshot") as mock_fields,
            patch("apps.log_search.models.LogIndexSet.sync_grep_route_fields_snapshot") as mock_route,
            self.assertLogs("root", level="INFO") as logs,
        ):
            sync_mapping_snapshot_subtask(self.manual_doris_index_set.index_set_id)

        mock_fields.assert_called_once_with()
        mock_route.assert_called_once_with()
        index_set_id = self.manual_doris_index_set.index_set_id
        self.assertEqual(len(logs.records), 2)
        self.assertEqual([record.levelname for record in logs.records], ["INFO", "INFO"])
        self.assertEqual(
            [record.getMessage() for record in logs.records],
            [
                self._log_message(
                    f"[sync_single_index_set_mapping_snapshot] index_set({index_set_id}) sync success"
                ),
                self._log_message(
                    f"[sync_single_index_set_mapping_snapshot] "
                    f"index_set({index_set_id}) sync grep route snapshot success"
                ),
            ],
        )

    def test_no_target_tables_logs_warning_without_exception(self):
        with (
            patch("apps.log_search.models.LogIndexSet.sync_fields_snapshot"),
            patch(
                "apps.log_search.models.LogIndexSet.sync_grep_route_fields_snapshot",
                side_effect=GrepRouteTargetTableNotReadyException(GrepRouteTargetTableNotReadyException.MESSAGE),
            ),
            self.assertLogs("root", level="WARNING") as logs,
        ):
            sync_mapping_snapshot_subtask(self.manual_doris_index_set.index_set_id)

        self.assertEqual(len(logs.records), 1)
        self.assertEqual(logs.records[0].levelname, "WARNING")
        self.assertEqual(
            logs.records[0].getMessage(),
            self._log_message(
                f"[sync_single_index_set_mapping_snapshot] "
                f"index_set({self.manual_doris_index_set.index_set_id}) "
                f"grep route target tables unavailable: {GrepRouteTargetTableNotReadyException.MESSAGE}"
            ),
        )
        self.assertIsNone(logs.records[0].exc_info)

    def test_other_errors_keep_exception_log(self):
        with (
            patch("apps.log_search.models.LogIndexSet.sync_fields_snapshot"),
            patch(
                "apps.log_search.models.LogIndexSet.sync_grep_route_fields_snapshot",
                side_effect=ValueError("metadata failed"),
            ),
            self.assertLogs("root", level="ERROR") as logs,
        ):
            sync_mapping_snapshot_subtask(self.manual_doris_index_set.index_set_id)

        self.assertEqual(len(logs.records), 1)
        self.assertEqual(logs.records[0].levelname, "ERROR")
        self.assertEqual(
            logs.records[0].getMessage(),
            self._log_message(
                f"[sync_single_index_set_mapping_snapshot] "
                f"index_set({self.manual_doris_index_set.index_set_id}) "
                f"sync grep route snapshot failed: metadata failed"
            ),
        )
        self.assertIsNotNone(logs.records[0].exc_info)

    def test_missing_index_set_logs_and_returns(self):
        with self.assertLogs("root", level="ERROR") as logs:
            sync_mapping_snapshot_subtask(999999)

        self.assertEqual(len(logs.records), 1)
        self.assertEqual(logs.records[0].levelname, "ERROR")
        self.assertEqual(
            logs.records[0].getMessage(),
            self._log_message("[sync_single_index_set_mapping_snapshot]index_set(999999) not exist"),
        )
        self.assertIsNotNone(logs.records[0].exc_info)

from unittest.mock import MagicMock, Mock, patch

from django.test import TestCase

from apps.log_clustering.constants import ClusteringOperationTypeEnum, StrategiesType
from apps.log_clustering.handlers.clustering_config import ClusteringConfigHandler
from apps.log_clustering.handlers.quix.cleanup import ClusteringAlertCleaner
from apps.log_clustering.handlers.quix.operation import QuixClusteringOperationRunner
from apps.log_clustering.models import (
    ClusteringConfig,
    ClusteringRemark,
    ClusteringSubscription,
    LogClusteringRuntime,
    SignatureStrategySettings,
)
from apps.tests.log_clustering.test_quix_operation import INDEX_SET_ID, QUIX_CONFIG
from apps.tests.log_clustering.test_quix_update import create_running_runtime

OTHER_INDEX_SET_ID = INDEX_SET_ID + 1
NEW_CLS_STRATEGY_ID = 101
NORMAL_STRATEGY_ID = 102
OWNED_PATTERN_STRATEGY_ID = 201
OTHER_PATTERN_STRATEGY_ID = 202
DETACHED = {"configured": True, "attached": False, "detached": True}


def pattern_strategy(strategy_id: int, index_set_id: int) -> dict:
    return {"id": strategy_id, "items": [{"query_configs": [{"index_set_id": index_set_id}]}]}


def search_pattern_strategies(params):
    strategies = [
        pattern_strategy(OWNED_PATTERN_STRATEGY_ID, INDEX_SET_ID),
        pattern_strategy(OTHER_PATTERN_STRATEGY_ID, OTHER_INDEX_SET_ID),
    ]
    ids = params["conditions"][0]["value"]
    return {"strategy_config_list": [strategy for strategy in strategies if strategy["id"] in ids]}


def create_signature_strategy(strategy_type: str, strategy_id, index_set_id: int = INDEX_SET_ID):
    return SignatureStrategySettings.objects.create(
        index_set_id=index_set_id, strategy_id=strategy_id, strategy_type=strategy_type, signature="", bk_biz_id=2
    )


def create_pattern_remark(strategy_id: int, signature: str) -> ClusteringRemark:
    return ClusteringRemark.objects.create(
        bk_biz_id=2, signature=signature, group_hash="", strategy_id=strategy_id, strategy_enabled=True
    )


def create_subscription(index_set_id: int = INDEX_SET_ID) -> ClusteringSubscription:
    return ClusteringSubscription.objects.create(
        space_uid="bkcc__2", index_set_id=index_set_id, title="t", receivers=[], managers=[], frequency={}
    )


def create_alert_items():
    create_signature_strategy(StrategiesType.NEW_CLS_strategy, NEW_CLS_STRATEGY_ID)
    create_signature_strategy(StrategiesType.NORMAL_STRATEGY, NORMAL_STRATEGY_ID)
    create_signature_strategy(StrategiesType.NORMAL_STRATEGY, None)
    create_signature_strategy(StrategiesType.NORMAL_STRATEGY, 103, index_set_id=OTHER_INDEX_SET_ID)
    create_pattern_remark(OWNED_PATTERN_STRATEGY_ID, "owned")
    create_pattern_remark(OTHER_PATTERN_STRATEGY_ID, "other")
    create_pattern_remark(0, "no-strategy")
    create_subscription()
    create_subscription()
    create_subscription(OTHER_INDEX_SET_ID)


def deleted_strategy_ids(monitor) -> list[int]:
    return [call.kwargs["params"]["ids"][0] for call in monitor.delete_alarm_strategy_v3.call_args_list]


class TestClusteringAlertCleaner(TestCase):
    def setUp(self):
        create_running_runtime()
        ClusteringConfig.objects.filter(index_set_id=INDEX_SET_ID).update(
            new_cls_strategy_enable=True, normal_strategy_enable=True
        )
        create_alert_items()
        self.monitor = MagicMock()
        self.monitor.search_alarm_strategy_v3.side_effect = search_pattern_strategies
        patcher = patch("apps.log_clustering.handlers.quix.cleanup.MonitorApi", self.monitor)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_preview_counts_only_items_of_current_index_set(self):
        self.assertEqual(
            ClusteringAlertCleaner(INDEX_SET_ID).preview(),
            {
                "new_cls_strategy_count": 1,
                "normal_strategy_count": 1,
                "pattern_strategy_count": 1,
                "subscription_count": 2,
            },
        )
        self.monitor.delete_alarm_strategy_v3.assert_not_called()

    def test_run_deletes_current_index_set_items_and_keeps_others(self):
        ClusteringAlertCleaner(INDEX_SET_ID).run()

        self.assertEqual(
            deleted_strategy_ids(self.monitor),
            [NEW_CLS_STRATEGY_ID, NORMAL_STRATEGY_ID, OWNED_PATTERN_STRATEGY_ID],
        )
        self.assertFalse(SignatureStrategySettings.objects.filter(index_set_id=INDEX_SET_ID, strategy_id__gt=0))
        self.assertTrue(SignatureStrategySettings.objects.filter(index_set_id=OTHER_INDEX_SET_ID).exists())
        owned = ClusteringRemark.objects.get(signature="owned")
        self.assertEqual((owned.strategy_id, owned.strategy_enabled), (0, False))
        self.assertEqual(ClusteringRemark.objects.get(signature="other").strategy_id, OTHER_PATTERN_STRATEGY_ID)
        self.assertFalse(ClusteringSubscription.objects.filter(index_set_id=INDEX_SET_ID).exists())
        self.assertEqual(ClusteringSubscription.origin_objects.filter(index_set_id=INDEX_SET_ID).count(), 2)
        self.assertTrue(ClusteringSubscription.objects.filter(index_set_id=OTHER_INDEX_SET_ID).exists())
        config = ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual((config.new_cls_strategy_enable, config.normal_strategy_enable), (False, False))

    def test_rerun_after_success_does_not_delete_again(self):
        ClusteringAlertCleaner(INDEX_SET_ID).run()
        ClusteringAlertCleaner(INDEX_SET_ID).run()
        self.assertEqual(self.monitor.delete_alarm_strategy_v3.call_count, 3)

    def test_monitor_failure_keeps_failed_strategy_for_retry(self):
        self.monitor.delete_alarm_strategy_v3.side_effect = [None, RuntimeError("monitor unavailable"), None, None]

        with self.assertRaisesRegex(RuntimeError, f"strategy_id={NORMAL_STRATEGY_ID}"):
            ClusteringAlertCleaner(INDEX_SET_ID).run()
        self.assertTrue(SignatureStrategySettings.objects.filter(strategy_id=NORMAL_STRATEGY_ID).exists())
        self.assertFalse(SignatureStrategySettings.objects.filter(strategy_id=NEW_CLS_STRATEGY_ID).exists())
        self.assertTrue(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).normal_strategy_enable)

        ClusteringAlertCleaner(INDEX_SET_ID).run()
        self.assertEqual(
            deleted_strategy_ids(self.monitor),
            [NEW_CLS_STRATEGY_ID, NORMAL_STRATEGY_ID, NORMAL_STRATEGY_ID, OWNED_PATTERN_STRATEGY_ID],
        )

    def test_close_preview_uses_quix_runtime(self):
        handler = ClusteringConfigHandler.__new__(ClusteringConfigHandler)
        handler.index_set_id = INDEX_SET_ID
        with patch.object(ClusteringConfigHandler, "_get_quix_handler") as get_quix_handler:
            get_quix_handler.return_value.get_disable_preview.return_value = {"subscription_count": 2}
            self.assertEqual(handler.close_preview(), {"subscription_count": 2})


class TestQuixDisableAlertCleanupStep(TestCase):
    def setUp(self):
        create_running_runtime()
        LogClusteringRuntime.objects.filter(index_set_id=INDEX_SET_ID).update(phase="disabling", sink={"name": "sink"})
        _, self.operation = LogClusteringRuntime.start_operation(
            INDEX_SET_ID, ClusteringOperationTypeEnum.DISABLE.value, {}
        )
        create_signature_strategy(StrategiesType.NEW_CLS_strategy, NEW_CLS_STRATEGY_ID)
        create_subscription()
        self.bkfara = MagicMock()
        self.bkfara.stop_clustering.return_value = {"state": "STOPPED"}
        self.transfer = MagicMock()
        self.transfer.get_log_clustering_status.return_value = DETACHED
        self.monitor = MagicMock()
        for target, value in (
            ("apps.log_clustering.handlers.quix.operation.BkFaraApi", self.bkfara),
            ("apps.log_clustering.handlers.quix.operation.TransferApi", self.transfer),
            ("apps.log_clustering.handlers.quix.operation.LogIndexSet.delete_tag_by_name", Mock()),
            ("apps.log_clustering.handlers.quix.operation.get_quix_config", Mock(return_value=QUIX_CONFIG)),
            ("apps.log_clustering.handlers.quix.cleanup.MonitorApi", self.monitor),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_operation(self):
        return QuixClusteringOperationRunner(self.operation.operation_id).run()

    def test_cleanup_runs_after_detach_and_before_stop(self):
        steps = QuixClusteringOperationRunner.STEPS[ClusteringOperationTypeEnum.DISABLE.value]
        self.assertEqual(steps.index("clear_alert_subscriptions"), steps.index("wait_detached") + 1)
        self.assertEqual(steps.index("clear_alert_subscriptions"), steps.index("stop_completed") - 1)

        self.assertIsNone(self.run_operation())
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.status, "success")
        self.assertEqual(deleted_strategy_ids(self.monitor), [NEW_CLS_STRATEGY_ID])
        self.assertFalse(ClusteringSubscription.objects.filter(index_set_id=INDEX_SET_ID).exists())
        self.bkfara.stop_clustering.assert_called_once()

    def test_cleanup_failure_retries_without_stopping_worker(self):
        self.monitor.delete_alarm_strategy_v3.side_effect = [RuntimeError("monitor unavailable"), None]

        self.assertGreater(self.run_operation(), 0)
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.step, "clear_alert_subscriptions")
        self.assertIn(f"strategy_id={NEW_CLS_STRATEGY_ID}", self.operation.last_error)
        self.bkfara.stop_clustering.assert_not_called()

        self.assertIsNone(self.run_operation())
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.status, "success")
        self.assertEqual(
            [c.args[0]["action"] for c in self.transfer.operate_log_clustering.call_args_list], ["disable", "detach"]
        )
        self.assertFalse(SignatureStrategySettings.objects.filter(strategy_id=NEW_CLS_STRATEGY_ID).exists())
        self.bkfara.stop_clustering.assert_called_once()

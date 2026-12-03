from unittest.mock import patch

from django.db.models import TextField, Value
from django.test import TestCase

from alarm_backends.core.context import ActionContext
from alarm_backends.service.fta_action.tasks.action_tasks import (
    _actions_for_document_sync,
    sync_actions_sharding_task,
)
from alarm_backends.service.fta_action.utils import get_target_info_from_ctx
from bkmonitor.documents import ActionInstanceDocument, AlertDocument
from bkmonitor.models import ActionInstance, ConvergeInstance, ConvergeRelation
from constants.action import ActionPluginType, ActionSignal, ActionStatus, ConvergeType


class TestDocumentSyncStrategy(TestCase):
    def test_strategy_name_matches_snapshot_without_fetching_deferred_items(self):
        snapshots = [{"name": '历史名称 "A"', "items": [{"target": ["sample"]}]}, {}, {"name": None}, {"name": ""}]
        actions = [
            ActionInstance.objects.create(strategy=snapshot, strategy_id=1, signal=ActionSignal.ABNORMAL)
            for snapshot in snapshots
        ]
        with patch("alarm_backends.service.fta_action.utils.ActionContext"):
            expected = {a.id: get_target_info_from_ctx(a, [])["strategy_name"] for a in actions}
            with self.assertNumQueries(1, using=ActionInstance.objects.db):
                projected = list(_actions_for_document_sync(expected))
                self.assertCountEqual([a.id for a in projected], expected)
                for action in projected:
                    self.assertIn("strategy", action.get_deferred_fields())
                    self.assertNotIn("items", action.document_strategy)
                    self.assertEqual(get_target_info_from_ctx(action, [])["strategy_name"], expected[action.id])

    def test_legacy_empty_text_keeps_original_null_value(self):
        action = ActionInstance.objects.create(strategy_id=1, signal=ActionSignal.ABNORMAL)
        ActionInstance.objects.filter(pk=action.pk).update(strategy=Value("", output_field=TextField()))
        self.assertIsNone(ActionInstance.objects.get(pk=action.pk).strategy)
        self.assertIsNone(_actions_for_document_sync([action.pk]).get().document_strategy)

    def test_collect_sync_skips_converged_strategy_and_extra_alerts(self):
        converge = ConvergeInstance.objects.create(
            converge_type=ConvergeType.ACTION, bk_biz_id=2, converge_config={"converged_condition": []}
        )
        skipped = ActionInstance.objects.create(
            strategy={"name": "s", "items": [{"target": ["sample"]}]},
            strategy_id=1,
            signal=ActionSignal.ABNORMAL,
            status=ActionStatus.SKIPPED,
            alerts=["a1"],
        )
        ConvergeRelation.objects.create(
            converge_id=converge.id, related_id=skipped.id, related_type=ConvergeType.ACTION
        )
        collect = ActionInstance.objects.create(
            signal=ActionSignal.COLLECT,
            strategy_id=0,
            status=ActionStatus.SUCCESS,
            alerts=["a1", "a2"],
            inputs={"converge_id": converge.id},
            action_config={"name": "collect"},
            action_plugin={"plugin_type": ActionPluginType.COLLECT, "plugin_key": ActionPluginType.NOTICE},
        )
        with (
            patch.object(AlertDocument, "mget", return_value=[]) as mget,
            patch.object(ActionInstanceDocument, "bulk_create"),
        ):
            sync_actions_sharding_task([collect.id])
        self.assertEqual(mget.call_args_list[0].kwargs["ids"], ["a1"])

        related = ActionContext(collect).related_actions
        self.assertEqual([a.id for a in related], [skipped.id])
        self.assertIn("strategy", related[0].get_deferred_fields())

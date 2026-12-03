import json
from unittest.mock import patch

from django.db.models import TextField, Value
from django.test import TestCase

from alarm_backends.core.alert.alert import Alert, AlertKey
from alarm_backends.core.cache.key import ALERT_SNAPSHOT_KEY
from alarm_backends.core.context import ActionContext
from alarm_backends.service.fta_action.tasks.action_tasks import (
    _actions_for_document_sync,
    sync_actions_sharding_task,
)
from alarm_backends.service.fta_action.utils import DOCUMENT_ALERT_FIELDS, get_target_info_from_ctx
from bkmonitor.documents import ActionInstanceDocument, AlertDocument
from bkmonitor.models import ActionInstance, ConvergeInstance, ConvergeRelation
from constants.action import ActionPluginType, ActionSignal, ActionStatus, ConvergeType


class TestDocumentSyncStrategy(TestCase):
    def setUp(self):
        ALERT_SNAPSHOT_KEY.client.flushall()

    def _collect(self, member_alerts, **fields):
        converge = ConvergeInstance.objects.create(
            converge_type=ConvergeType.ACTION, bk_biz_id=2, converge_config={"converged_condition": []}
        )
        for alert_id in member_alerts:
            skipped = ActionInstance.objects.create(
                strategy={"name": "s", "items": [{"target": ["sample"]}]},
                strategy_id=1,
                signal=ActionSignal.ABNORMAL,
                status=ActionStatus.SKIPPED,
                alerts=[alert_id],
            )
            ConvergeRelation.objects.create(
                converge_id=converge.id, related_id=skipped.id, related_type=ConvergeType.ACTION
            )
        return ActionInstance.objects.create(
            signal=ActionSignal.COLLECT,
            strategy_id=0,
            inputs={"converge_id": converge.id},
            action_config={"name": "collect"},
            action_plugin={"plugin_type": ActionPluginType.COLLECT, "plugin_key": ActionPluginType.NOTICE},
            **fields,
        )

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

    def test_non_standard_json_snapshot_is_returned_whole(self):
        action = ActionInstance.objects.create(strategy_id=1, signal=ActionSignal.ABNORMAL)
        raw = '{"name": "n", "items": [{"threshold": NaN}]}'
        ActionInstance.objects.filter(pk=action.pk).update(strategy=Value(raw, output_field=TextField()))
        strategy = _actions_for_document_sync([action.pk]).get().document_strategy
        self.assertEqual(strategy["name"], "n")
        self.assertIn("items", strategy)

    def test_collect_sync_skips_converged_strategy_and_extra_alerts(self):
        collect = self._collect(["a1"], status=ActionStatus.SUCCESS, alerts=["a1", "a2"])
        with (
            patch.object(AlertDocument, "mget", return_value=[]) as mget,
            patch.object(ActionInstanceDocument, "bulk_create"),
        ):
            sync_actions_sharding_task([collect.id])
        self.assertEqual(mget.call_args_list[0].kwargs["ids"], ["a1"])

        related = ActionContext(collect).related_actions
        self.assertEqual(len(related), 1)
        self.assertIn("strategy", related[0].get_deferred_fields())

    def test_collect_without_alert_docs_reads_one_snapshot(self):
        collect = self._collect(["a1", "a2"], status=ActionStatus.RUNNING)
        snapshot = {"id": "a2", "strategy_id": 1, "event": {"target": "host-a2", "bk_biz_id": 2}}
        ALERT_SNAPSHOT_KEY.client.set(AlertKey("a2", 1).get_snapshot_key(), json.dumps(snapshot))
        with patch.object(Alert, "mget", wraps=Alert.mget) as mget:
            target_info = get_target_info_from_ctx(collect, None)
        self.assertEqual([[str(key) for key in call.args[0]] for call in mget.call_args_list], [["a2|1"]])
        self.assertEqual(target_info["bk_target_display"], "host-a2")

    def test_collect_without_snapshots_reads_es_without_strategy(self):
        collect = self._collect(["a1", "a2"], status=ActionStatus.RUNNING)
        docs = [AlertDocument(id=i, event={"target": f"host-{i}", "bk_biz_id": 2}) for i in ("a2", "a1")]
        with patch.object(AlertDocument, "mget", return_value=docs) as mget:
            target_info = get_target_info_from_ctx(collect, None)
        mget.assert_called_once_with(ids=["a1", "a2"], fields=DOCUMENT_ALERT_FIELDS)
        self.assertEqual(target_info["bk_target_display"], "host-a2")

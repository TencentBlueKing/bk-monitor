from unittest.mock import patch

from django.test import TestCase

from apps.log_clustering.constants import NEW_SERIES_NOTICE_TEMPLATE, StrategiesType
from apps.log_clustering.handlers.group import (
    GroupClusteringContext,
    GroupClusteringRouteSyncer,
)
from apps.log_clustering.handlers.group_monitor import GROUP_PATTERN_NOTICE_TEMPLATE, GroupClusteringMonitorHandler
from apps.log_clustering.handlers.group_pattern import GroupPatternHandler
from apps.log_clustering.models import (
    ClusteringGroupConfig,
    ClusteringGroupPatternStrategy,
    ClusteringGroupRouteState,
    ClusteringGroupStrategyOperation,
    ClusteringRemark,
    LogClusteringRuntime,
    SignatureStrategySettings,
)
from apps.log_search.models import LogIndexSet, LogIndexSetData, Scenario, Space

SPACE_UID = "bkcc__2"
TENANT_ID = "system"


def create_group_env(runtime_active=True):
    Space.objects.get_or_create(
        space_uid=SPACE_UID,
        defaults={
            "bk_biz_id": 2,
            "space_type_id": "bkcc",
            "space_type_name": "业务",
            "space_id": "2",
            "space_name": "biz",
        },
    )
    group = LogIndexSet.objects.create(
        index_set_name="group", space_uid=SPACE_UID, scenario_id=Scenario.LOG, is_group=True
    )
    child = LogIndexSet.objects.create(
        index_set_name="child", space_uid=SPACE_UID, scenario_id=Scenario.LOG, is_active=runtime_active
    )
    LogIndexSetData.objects.create(
        index_set_id=group.index_set_id,
        result_table_id=str(child.index_set_id),
        scenario_id=Scenario.LOG,
        bk_biz_id=2,
        type="index_set",
        apply_status="normal",
    )
    runtime = LogClusteringRuntime.objects.create(
        index_set_id=child.index_set_id,
        bk_biz_id=2,
        bk_tenant_id=TENANT_ID,
        collector_config_id=1,
        table_id=f"2_bklog.child_{child.index_set_id}",
        bk_data_id=1,
        phase="running" if runtime_active else "stopped",
        active_config=(
            {"input_mapping": {"log": "log"}, "result_mode": "append", "distance_threshold": "0.5"}
            if runtime_active
            else {}
        ),
    )
    config = ClusteringGroupConfig.objects.create(
        index_set_id=group.index_set_id,
        bk_biz_id=2,
        related_space_pre_bk_biz_id=2,
        group_fields=["host"],
    )
    return group, child, runtime, config


class TestGroupClusteringContextAndRoutes(TestCase):
    def test_context_routes_only_active_effective_runtime(self):
        group, child, runtime, config = create_group_env()
        inactive_child = LogIndexSet.objects.create(
            index_set_name="inactive", space_uid=SPACE_UID, scenario_id=Scenario.LOG, is_active=False
        )
        LogIndexSetData.objects.create(
            index_set_id=group.index_set_id,
            result_table_id=str(inactive_child.index_set_id),
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            type="index_set",
            apply_status="normal",
        )
        context = GroupClusteringContext(group, tenant_id=TENANT_ID)
        self.assertEqual((context.N, context.M), (1, 1))
        self.assertEqual(context.clustered_table_id(child.index_set_id), f"bklog_index_set_{group.index_set_id}_c_{child.index_set_id}_clustered.__default__")
        routes = context.expected_routes
        clustered = routes[f"bklog_index_set_{group.index_set_id}_clustered"]
        pattern = routes[f"bklog_index_set_{group.index_set_id}_pattern"]
        self.assertEqual(len(clustered), 1)
        self.assertEqual(
            clustered[0]["origin_table_id"], f"2_bklog.index_set_{child.index_set_id}_clustered"
        )
        self.assertEqual(
            pattern[0]["origin_table_id"], f"2_bklog.index_set_{child.index_set_id}_pattern"
        )
        self.assertEqual(clustered[0]["query_alias_settings"][0]["query_alias"], "signature")

    def test_route_syncer_publishes_and_verifies_expected_set(self):
        group, child, runtime, config = create_group_env()
        state = ClusteringGroupRouteState.objects.create(
            bk_tenant_id=TENANT_ID, index_set_id=group.index_set_id, pending_version=3, pending_sync=True
        )
        context = GroupClusteringContext(group, tenant_id=TENANT_ID)
        status_tables = {}
        for label, infos in context.expected_routes.items():
            for info in infos:
                status_tables[info["table_id"]] = {
                    "data_label": label,
                    "is_enable": True,
                    "is_deleted": False,
                    "origin_table_id": info["origin_table_id"],
                    "storage_cluster_id": 100,
                    "route_sync_pending": False,
                    "redis_published": True,
                    "redis_storage_id": 100,
                    "redis_data_label": label,
                    "redis_field_alias": {
                        alias["query_alias"]: alias["field_name"]
                        for alias in info.get("query_alias_settings") or []
                    },
                }
        with (
            patch("apps.log_clustering.handlers.group.TransferApi") as transfer,
            patch("apps.log_clustering.handlers.group.schedule_group_clustering_route_sync"),
        ):
            transfer.get_log_clustering_routes_status.return_value = {
                "tables": status_tables,
                "pending_sink_pks": [],
            }
            GroupClusteringRouteSyncer(group.index_set_id).sync_locked(group, tenant_id=TENANT_ID)
        self.assertEqual(transfer.bulk_create_or_update_log_router.call_count, 2)
        state.refresh_from_db()
        self.assertEqual(state.published_version, 3)
        self.assertFalse(state.pending_sync)
        self.assertIsNotNone(state.first_ready_at)

    def test_m0_cleaner_disables_group_strategies_and_cleans_two_routes(self):
        group, child, runtime, config = create_group_env(runtime_active=False)
        SignatureStrategySettings.objects.create(
            index_set_id=group.index_set_id,
            strategy_type=StrategiesType.NEW_CLS_strategy,
            signature="",
            strategy_id=301,
            enabled=True,
            bk_biz_id=2,
        )
        remark = ClusteringRemark.objects.create(
            bk_biz_id=2, signature="sig", group_hash="h", groups={}, owners=["admin"]
        )
        ClusteringGroupPatternStrategy.objects.create(
            index_set_id=group.index_set_id,
            remark_id=remark.id,
            strategy_id=302,
            strategy_enabled=True,
            notice_group_id=9,
        )
        config.new_cls_strategy_enable = True
        config.save(update_fields=["new_cls_strategy_enable"])
        with (
            patch("apps.log_clustering.handlers.group.group_clustering_lock"),
            patch("apps.log_clustering.handlers.group.MonitorApi") as monitor,
            patch("apps.log_clustering.handlers.group.TransferApi") as transfer,
        ):
            monitor.search_alarm_strategy_v3.return_value = {
                "strategy_config_list": [{"id": 301, "is_enabled": False}, {"id": 302, "is_enabled": False}]
            }
            with self.captureOnCommitCallbacks(execute=True):
                GroupClusteringRouteSyncer(group.index_set_id, tenant_id=TENANT_ID).sync_locked(
                    group, tenant_id=TENANT_ID
                )
        monitor.update_partial_strategy_v3.assert_called_once_with(
            {"bk_biz_id": 2, "ids": [301, 302], "edit_data": {"is_enabled": False}}
        )
        self.assertEqual(
            [call.args[0]["data_label"] for call in transfer.clean_log_router.call_args_list],
            [f"bklog_index_set_{group.index_set_id}_clustered", f"bklog_index_set_{group.index_set_id}_pattern"],
        )
        self.assertFalse(
            SignatureStrategySettings.objects.get(index_set_id=group.index_set_id, strategy_id=301).enabled
        )
        self.assertFalse(
            ClusteringGroupPatternStrategy.objects.get(index_set_id=group.index_set_id, remark_id=remark.id).strategy_enabled
        )
        self.assertFalse(ClusteringGroupConfig.objects.get(index_set_id=group.index_set_id).new_cls_strategy_enable)


class TestGroupMonitorStrategy(TestCase):
    def setUp(self):
        self.group, self.child, self.runtime, self.config = create_group_env()
        self.remote_store = {}

    def _fake_save(self, params=None):
        payload = dict(params)
        strategy_id = payload.get("id") or 501
        payload["id"] = strategy_id
        self.remote_store[int(strategy_id)] = payload
        return {"id": strategy_id}

    def _fake_search(self, params=None):
        if params.get("conditions"):
            ids = [str(item) for item in params["conditions"][0]["value"]]
            return {
                "strategy_config_list": [
                    self.remote_store[int(sid)] for sid in ids if int(sid) in self.remote_store
                ]
            }
        return {"strategy_config_list": list(self.remote_store.values())}

    def test_create_update_disable_new_cls_strategy(self):
        handler = GroupClusteringMonitorHandler(self.group.index_set_id, tenant_id=TENANT_ID)
        with (
            patch("apps.log_clustering.handlers.group_monitor.check_group_routes_available", return_value=True),
            patch("apps.log_clustering.handlers.group_monitor.MonitorApi") as monitor,
            patch("apps.log_clustering.handlers.group_monitor.space_uid_to_bk_biz_id", return_value=2),
        ):
            monitor.save_alarm_strategy_v3.side_effect = self._fake_save
            monitor.search_alarm_strategy_v3.side_effect = self._fake_search
            result = handler.create_or_update_clustering_strategy(
                StrategiesType.NEW_CLS_strategy,
                {"level": 2, "user_groups": [88], "interval": 30, "threshold": 3, "is_enabled": True},
            )
            self.assertEqual(result["strategy_id"], 501)
            stored = self.remote_store[501]
            self.assertIs(stored["is_enabled"], True)
            self.assertEqual(stored["labels"][-2:], [f"LogClustering/Count/{self.group.index_set_id}", f"LogClustering/Group/{self.group.index_set_id}"])
            query = stored["items"][0]["query_configs"][0]
            self.assertEqual(query["index_set_id"], self.group.index_set_id)
            self.assertEqual(query["metric_id"], f"bk_log_search.index_set.{self.group.index_set_id}")
            self.assertEqual(query["result_table_id"], "")
            self.assertEqual(query["agg_dimension"], ["signature", "host"])
            self.assertIn("alarm.log_related_fields", stored["notice"]["config"]["template"][0]["message_tmpl"])
            binding = SignatureStrategySettings.objects.get(
                index_set_id=self.group.index_set_id, strategy_type=StrategiesType.NEW_CLS_strategy, signature=""
            )
            self.assertEqual((binding.strategy_id, binding.enabled), (501, True))
            self.assertTrue(ClusteringGroupConfig.objects.get(index_set_id=self.group.index_set_id).new_cls_strategy_enable)
            self.assertEqual(ClusteringGroupStrategyOperation.objects.filter(index_set_id=self.group.index_set_id).count(), 1)
            self.assertEqual(
                ClusteringGroupStrategyOperation.objects.get().status,
                ClusteringGroupStrategyOperation.Status.CONFIRMED,
            )

            updated = handler.create_or_update_clustering_strategy(
                StrategiesType.NEW_CLS_strategy,
                {"level": 2, "user_groups": [88], "interval": 60, "threshold": 5, "is_enabled": False},
            )
            self.assertEqual(updated["strategy_id"], 501)
            self.assertIs(self.remote_store[501]["is_enabled"], False)
            binding.refresh_from_db()
            self.assertFalse(binding.enabled)
            self.assertFalse(ClusteringGroupConfig.objects.get(index_set_id=self.group.index_set_id).new_cls_strategy_enable)

    def test_partial_update_fallback_uses_old_gateway(self):
        from apps.api.modules.monitor import MonitorApi

        with (
            patch("apps.api.modules.monitor.settings.USE_NEW_MONITOR_APIGATEWAY", False),
            patch("apps.api.modules.monitor.settings.USE_APIGW", False),
            patch.object(MonitorApi, "search_alarm_strategy_v3") as search,
            patch.object(MonitorApi, "save_alarm_strategy_v3") as save,
            patch("apps.log_clustering.handlers.group_monitor.space_uid_to_bk_biz_id", return_value=2),
        ):
            search.return_value = {
                "strategy_config_list": [{"id": 7, "bk_biz_id": 2, "is_enabled": True, "name": "x"}]
            }
            save.return_value = {"id": 7}
            MonitorApi.update_partial_strategy_v3(
                {"bk_biz_id": 2, "ids": [7], "edit_data": {"is_enabled": False}}
            )
        saved = save.call_args.kwargs["params"]["strategy_config"]
        self.assertIs(saved["is_enabled"], False)
        self.assertEqual(saved["id"], 7)




class TestGroupDeleteTaskRunner(TestCase):
    def test_delete_task_cleans_group_owned_strategies_and_four_routes(self):
        from contextlib import nullcontext

        from apps.log_clustering.handlers.group import GroupClusteringDeleteTaskRunner
        from apps.log_clustering.models import ClusteringGroupDeleteTask

        group, child, runtime, config = create_group_env()
        SignatureStrategySettings.objects.create(
            index_set_id=group.index_set_id,
            strategy_type=StrategiesType.NEW_CLS_strategy,
            signature="",
            strategy_id=701,
            bk_biz_id=2,
        )
        remark = ClusteringRemark.objects.create(bk_biz_id=2, signature="sig", group_hash="h", groups={})
        ClusteringGroupPatternStrategy.objects.create(
            index_set_id=group.index_set_id, remark_id=remark.id, strategy_id=702, strategy_enabled=True
        )
        labels = [f"LogClustering/Count/{group.index_set_id}", f"LogClustering/Group/{group.index_set_id}"]
        remote = {
            701: {
                "id": 701,
                "labels": labels,
                "items": [{"query_configs": [{"index_set_id": group.index_set_id}]}],
            },
            702: {
                "id": 702,
                "labels": labels,
                "items": [{"query_configs": [{"index_set_id": group.index_set_id}]}],
            },
        }
        task = ClusteringGroupDeleteTask.objects.create(
            bk_tenant_id=TENANT_ID,
            index_set_id=group.index_set_id,
            space_type="bkcc",
            space_id="2",
            bk_biz_id=2,
            monitor_bk_biz_id=2,
            strategy_snapshot={"strategies": [{"strategy_id": 701}, {"strategy_id": 702}]},
            data_labels=[
                f"bklog_index_set_{group.index_set_id}",
                f"bklog_index_set_{group.index_set_id}_analysis",
                f"bklog_index_set_{group.index_set_id}_clustered",
                f"bklog_index_set_{group.index_set_id}_pattern",
            ],
        )

        def search(params=None):
            ids = params["conditions"][0]["value"]
            return {"strategy_config_list": [remote[int(i)] for i in ids if int(i) in remote]}

        def delete(params=None):
            for sid in params["ids"]:
                remote.pop(int(sid), None)

        with (
            patch("apps.log_clustering.handlers.group.group_clustering_lock", return_value=nullcontext()),
            patch("apps.log_clustering.handlers.group.MonitorApi") as monitor,
            patch("apps.log_clustering.handlers.group.TransferApi") as transfer,
        ):
            monitor.search_alarm_strategy_v3.side_effect = search
            monitor.delete_alarm_strategy_v3.side_effect = delete
            GroupClusteringDeleteTaskRunner(task.pk).run()
        self.assertEqual({c.kwargs["params"]["ids"][0] for c in monitor.delete_alarm_strategy_v3.call_args_list}, {701, 702})
        self.assertEqual(
            [c.args[0]["data_label"] for c in transfer.clean_log_router.call_args_list],
            task.data_labels,
        )
        task.refresh_from_db()
        self.assertEqual(task.stage, ClusteringGroupDeleteTask.Stage.DONE)
        self.assertFalse(SignatureStrategySettings.objects.filter(index_set_id=group.index_set_id, signature="").exists())
        self.assertFalse(ClusteringGroupPatternStrategy.objects.filter(index_set_id=group.index_set_id).exists())


class TestGroupFieldsUpdate(TestCase):
    def test_update_group_fields_with_enabled_new_cls_resaves_remote(self):
        from apps.log_clustering.handlers.group_monitor import GroupClusteringConfigHandler

        group, child, runtime, config = create_group_env()
        config.new_cls_strategy_enable = True
        config.save(update_fields=["new_cls_strategy_enable"])
        SignatureStrategySettings.objects.create(
            index_set_id=group.index_set_id,
            strategy_type=StrategiesType.NEW_CLS_strategy,
            signature="",
            strategy_id=801,
            enabled=True,
            bk_biz_id=2,
        )
        remote_payload = {
            "id": 801,
            "is_enabled": True,
            "labels": [f"LogClustering/Count/{group.index_set_id}", f"LogClustering/Group/{group.index_set_id}"],
            "name": "group - 日志新类异常告警",
            "items": [
                {
                    "algorithms": [
                        {
                            "type": "NewSeries",
                            "level": 2,
                            "config": {"detect_range": 30 * 24 * 60 * 60 * 1000, "threshold": 2},
                        }
                    ],
                    "query_configs": [
                        {
                            "index_set_id": group.index_set_id,
                            "metric_id": f"bk_log_search.index_set.{group.index_set_id}",
                            "result_table_id": "",
                            "agg_dimension": ["signature", "host"],
                        }
                    ],
                }
            ],
            "notice": {
                "user_groups": [88],
                "config": {"template": [{"signal": "abnormal", "message_tmpl": "alarm.log_related_fields"}]},
            },
        }
        store = {801: remote_payload}

        def save(params=None):
            payload = dict(params)
            payload["id"] = payload.get("id") or 801
            if payload.get("notice"):
                payload["notice"] = {
                    **payload["notice"],
                    "config": {
                        **payload["notice"].get("config", {}),
                        "template": [
                            {**t, "message_tmpl": NEW_SERIES_NOTICE_TEMPLATE}
                            for t in payload["notice"].get("config", {}).get("template", [])
                        ],
                    },
                }
            store[payload["id"]] = payload
            return {"id": payload["id"]}

        def search(params=None):
            ids = [str(v) for v in params["conditions"][0]["value"]]
            return {"strategy_config_list": [store[int(i)] for i in ids if int(i) in store]}

        with (
            patch("apps.log_clustering.handlers.group_monitor.MonitorApi") as monitor,
            patch("apps.log_clustering.handlers.group_monitor.space_uid_to_bk_biz_id", return_value=2),
        ):
            monitor.save_alarm_strategy_v3.side_effect = save
            monitor.search_alarm_strategy_v3.side_effect = search
            result = GroupClusteringConfigHandler(group.index_set_id).update_group_fields(["host", "env"])
        self.assertEqual(result["group_fields"], ["host", "env"])
        self.assertEqual(store[801]["items"][0]["query_configs"][0]["agg_dimension"], ["signature", "host", "env"])
        self.assertEqual(ClusteringGroupConfig.objects.get(index_set_id=group.index_set_id).group_fields, ["host", "env"])

class TestGroupPatternStrategy(TestCase):
    def setUp(self):
        self.group, self.child, self.runtime, self.config = create_group_env()
        self.remark = ClusteringRemark.objects.create(
            bk_biz_id=2,
            signature="sig",
            origin_pattern="p",
            groups={"host": "h1"},
            group_hash=ClusteringRemark.convert_groups_to_groups_hash({"host": "h1"}),
            owners=["admin"],
            remark=[{"remark": "r", "username": "u", "create_time": 1}],
        )
        self.remote_store = {}
        self.remote_store[601] = {
            "id": 601,
            "is_enabled": True,
            "labels": [
                f"LogClustering/Count/{self.group.index_set_id}",
                f"LogClustering/Group/{self.group.index_set_id}",
            ],
            "name": f"group#{self.remark.id}_日志聚类数量告警",
            "items": [
                {
                    "query_configs": [
                        {
                            "index_set_id": self.group.index_set_id,
                            "metric_id": f"bk_log_search.index_set.{self.group.index_set_id}",
                            "result_table_id": "",
                            "agg_dimension": ["signature", "host"],
                        }
                    ]
                }
            ],
            "notice": {"config": {"template": [{"message_tmpl": "x"}]}},
        }

    def _fake_save(self, params=None):
        payload = dict(params)
        strategy_id = payload.get("id") or 601
        payload["id"] = strategy_id
        if payload.get("notice"):
            payload["notice"] = {
                **payload["notice"],
                "config": {
                    **payload["notice"].get("config", {}),
                    "template": [
                        {**t, "message_tmpl": GROUP_PATTERN_NOTICE_TEMPLATE}
                        for t in payload["notice"].get("config", {}).get("template", [])
                    ],
                },
            }
        self.remote_store[strategy_id] = payload
        return {"id": strategy_id}

    def _fake_search(self, params=None):
        if params.get("conditions"):
            ids = [str(v) for v in params["conditions"][0]["value"]]
            return {"strategy_config_list": [self.remote_store[int(i)] for i in ids if int(i) in self.remote_store]}
        return {"strategy_config_list": list(self.remote_store.values())}

    def test_enable_disable_pattern_strategy_without_touching_shared_remark(self):
        handler = GroupClusteringMonitorHandler(self.group.index_set_id, tenant_id=TENANT_ID)
        with (
            patch("apps.log_clustering.handlers.group_monitor.check_group_routes_available", return_value=True),
            patch("apps.log_clustering.handlers.group_monitor.space_uid_to_bk_biz_id", return_value=2),
            patch("apps.log_clustering.handlers.group_monitor.MonitorApi") as monitor,
            patch.object(handler, "_ensure_notice_group", return_value=88),
        ):
            monitor.save_alarm_strategy_v3.side_effect = self._fake_save
            monitor.search_alarm_strategy_v3.side_effect = self._fake_search
            result = handler.create_or_update_pattern_strategy(
                {
                    "signature": "sig",
                    "origin_pattern": "p",
                    "groups": {"host": "h1"},
                    "strategy_enabled": True,
                }
            )
            self.assertEqual(result, {"strategy_id": 601})
            binding = ClusteringGroupPatternStrategy.objects.get(
                index_set_id=self.group.index_set_id, remark_id=self.remark.id
            )
            self.assertEqual((binding.strategy_id, binding.strategy_enabled, binding.notice_group_id), (601, True, 88))
            payload = self.remote_store[601]
            self.assertEqual(
                payload["labels"][-2:],
                [f"LogClustering/Count/{self.group.index_set_id}", f"LogClustering/Group/{self.group.index_set_id}"],
            )
            query = payload["items"][0]["query_configs"][0]
            self.assertEqual(query["result_table_id"], "")
            self.assertEqual(query["agg_dimension"], ["signature", "host"])
            self.assertEqual(
                [(c["key"], c["method"], c["value"]) for c in query["agg_condition"]],
                [("signature", "eq", ["sig"]), ("host", "eq", ["h1"])],
            )
            self.assertEqual(payload["notice"]["config"]["template"][0]["message_tmpl"], GROUP_PATTERN_NOTICE_TEMPLATE)
            self.remark.refresh_from_db()
            self.assertEqual((self.remark.strategy_id, self.remark.strategy_enabled, self.remark.notice_group_id), (0, False, 0))

            result = handler.create_or_update_pattern_strategy(
                {
                    "signature": "sig",
                    "origin_pattern": "p",
                    "groups": {"host": "h1"},
                    "strategy_enabled": False,
                }
            )
            self.assertEqual(result, {"strategy_id": 601})
            binding.refresh_from_db()
            self.assertFalse(binding.strategy_enabled)
            self.assertIs(self.remote_store[601]["is_enabled"], False)

    def test_owner_clear_rejected_when_group_binding_enabled_and_update_schedules_notice(self):
        binding = ClusteringGroupPatternStrategy.objects.create(
            index_set_id=self.group.index_set_id,
            remark_id=self.remark.id,
            strategy_id=601,
            strategy_enabled=True,
            notice_group_id=88,
        )
        handler = GroupPatternHandler(self.group.index_set_id, {})
        with self.assertRaises(Exception):
            handler.set_clustering_owner(
                {
                    "signature": "sig",
                    "origin_pattern": "p",
                    "groups": {"host": "h1"},
                    "owners": [],
                }
            )
        self.assertTrue(ClusteringGroupPatternStrategy.objects.get(pk=binding.pk).strategy_enabled)
        with (
            patch("apps.log_clustering.tasks.group.sync_remark_owner_notice.delay") as delay,
            patch("apps.log_clustering.handlers.group_pattern.sync_single_remark_owner_notice"),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                handler.set_clustering_owner(
                    {
                        "signature": "sig",
                        "origin_pattern": "p",
                        "groups": {"host": "h1"},
                        "owners": ["new_owner"],
                    }
                )
        self.remark.refresh_from_db()
        self.assertEqual(self.remark.owners, ["new_owner"])
        delay.assert_called_once_with("group", binding.pk)

class TestGroupPatternSearchMeta(TestCase):
    def setUp(self):
        self.group, self.child, self.runtime, self.config = create_group_env()
        self.handler = GroupPatternHandler(
            self.group.index_set_id,
            {
                "pattern_level": "05",
                "show_new_pattern": False,
                "start_time": "2026-01-01 00:00:00",
                "end_time": "2026-01-01 01:00:00",
                "time_range": "customized",
                "size": 1,
                "year_on_year_hour": 1,
                "group_by": ["host"],
                "addition": [{"field": "__dist_05", "operator": "is", "value": ["abc"]}],
                "bk_biz_id": 2,
            },
        )
        self.handler._query["group_by"] = ["host"]

    def _patch_search_deps(self):
        return (
            patch.object(self.handler, "_lookup_patterns", return_value={"s1": {"pattern": "p1", "origin_pattern": "p1"}}),
            patch.object(self.handler, "_get_new_class", return_value=set()),
            patch.object(self.handler, "_remarks_context", return_value=({}, {})),
            patch.object(self.handler, "_strategy_bindings", return_value={}),
            patch.object(self.handler, "_query_window"),
        )

    def test_merge_truncation_refill_and_yoy(self):
        current_meta = {
            "rows": [
                {"key": "s1", "group_values": ["a|b"], "group": "a|b", "doc_count": 5},
                {"key": "s2", "group_values": ["c"], "group": "c", "doc_count": 9},
            ],
            "is_partial": False,
            "truncated": True,
        }
        compare_meta = {
            "rows": [
                {"key": "s1", "group_values": ["a|b"], "group": "a|b", "doc_count": 10},
                {"key": "s2", "group_values": ["c"], "group": "c", "doc_count": 3},
            ],
            "is_partial": False,
            "truncated": True,
        }
        p1, p2, p3, p4, query_patch = self._patch_search_deps()
        with p1, p2, p3, p4, query_patch as query_window:
            query_window.side_effect = [current_meta, compare_meta]
            with patch.object(
                self.handler,
                "_refill_keys",
                side_effect=lambda q, keys, gb, shift, budget: {
                    key: (({"s1": 20, "s2": 1} if shift == 0 else {"s1": 10, "s2": 1})[key[0]])
                    for key in keys
                },
            ):
                rows, meta = self.handler.pattern_search_with_meta()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["signature"], "s1")
        self.assertEqual(rows[0]["count"], 20)
        self.assertEqual(rows[0]["year_on_year_count"], 10)
        self.assertEqual(rows[0]["year_on_year_percentage"], 100.0)
        self.assertTrue(meta["truncated"])
        self.assertFalse(meta["compare_unavailable"])
        # 条件中的错档 field 已被统一改写为 signature
        prepared = self.handler._prepare_query()
        self.assertEqual(prepared["addition"][0]["field"], "signature")

    def test_partial_result_marks_compare_unavailable_and_headers_flags(self):
        p1, p2, p3, p4, query_patch = self._patch_search_deps()
        with p1, p2, p3, p4, query_patch as query_window:
            query_window.side_effect = [
                {
                    "rows": [{"key": "s1", "group_values": ["x"], "group": "x", "doc_count": 2}],
                    "is_partial": True,
                    "truncated": False,
                },
                {
                    "rows": [],
                    "is_partial": False,
                    "truncated": False,
                },
            ]
            self.handler._year_on_year_hour = 1
            rows, meta = self.handler.pattern_search_with_meta()
        self.assertTrue(meta["partial"])
        self.assertTrue(meta["compare_unavailable"])
        self.assertIsNone(rows[0]["year_on_year_count"])
        self.assertIsNone(rows[0]["year_on_year_percentage"])

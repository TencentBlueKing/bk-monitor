from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from jinja2 import Environment

from apps.exceptions import CreateOrUpdateLogRouterException, ValidationError
from apps.log_clustering.constants import (
    GROUP_PATTERN_NOTICE_TEMPLATE,
    NEW_SERIES_NOTICE_TEMPLATE,
    QUIX_CLUSTERED_LOG_AGG_CONDITION,
    StrategiesType,
)
from apps.log_clustering.exceptions import ClusteringGroupPartialResultException, ClusteringOwnersNotExistException
from apps.log_clustering.handlers.clustering_monitor import ClusteringMonitorHandler
from apps.log_clustering.handlers.group import GroupClusteringContext, sync_group_clustering_routes
from apps.log_clustering.handlers.group_pattern import GroupPatternHandler
from apps.log_clustering.handlers.pattern import PatternHandler
from apps.log_clustering.handlers.quix.query import ClusteredLogQuery
from apps.log_clustering.models import (
    ClusteringConfig,
    ClusteringRemark,
    LogClusteringRuntime,
    SignatureStrategySettings,
)
from apps.log_clustering.serializers import CreateOrUpdateReportSerializer, SendReportSerializer
from apps.log_clustering.tasks.group import sync_group_routes
from apps.log_clustering.views.clustering_config_views import ClusteringConfigViewSet
from apps.log_clustering.views.pattern_views import PatternViewSet
from apps.log_search.constants import IndexSetDataType
from apps.log_search.exceptions import GetAllFieldsException, PlatformIndexRouterSyncException
from apps.log_search.handlers.index_set import BaseIndexSetHandler, IndexSetHandler, LogIndexSetHandler
from apps.log_search.models import LogIndexSet, LogIndexSetData, Scenario
from apps.log_search.views.aggs_views import AggsViewSet
from apps.log_search.views.search_views import SearchViewSet
from apps.log_unifyquery.handler.mapping import UnifyQueryMappingHandler
from apps.utils.local import del_local_param, set_local_param


class TestGroupClustering(TestCase):
    def setUp(self):
        self.group = LogIndexSet.objects.create(
            index_set_id=10, space_uid="bkcc__2", index_set_name="group", is_group=True, scenario_id=Scenario.LOG
        )
        for child_id in (1, 2, 3):
            LogIndexSet.objects.create(
                index_set_id=child_id,
                storage_cluster_id=child_id,
                space_uid=self.group.space_uid,
                index_set_name=str(child_id),
                scenario_id=Scenario.LOG,
                is_active=True,
            )
            LogIndexSetData.objects.create(
                index_set_id=10,
                result_table_id=str(child_id),
                type=IndexSetDataType.INDEX_SET.value,
                scenario_id=Scenario.LOG,
                bk_biz_id=2,
            )
        for child_id, mode, path in [(1, "update_original", "log"), (2, "append", "payload.text")]:
            LogClusteringRuntime.objects.create(
                index_set_id=child_id,
                bk_biz_id=2,
                table_id=f"test.source{child_id}",
                phase="running" if child_id == 1 else "updating",
                active_config={"result_mode": mode, "input_mapping": {"log": path}},
            )
        self.toggle = self.enterContext(patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle"))
        self.toggle.return_value.feature_config = {}
        self.query = {
            "bk_biz_id": 2,
            "start_time": "2025-01-01 00:00:00",
            "end_time": "2025-01-01 01:00:00",
            "time_range": "customized",
            "addition": [],
            "group_by": [],
            "size": 100,
            "sort_list": [["dtEventTimeStamp", "desc"]],
            "include_origin_log": True,
            "year_on_year_hour": 1,
        }

    def test_group_fields_preserve_search_config_without_mutating_snapshot(self):
        field = {"field_name": "level", "field_type": "keyword", "field_operator": [{"operator": "="}]}
        old_config = [{"name": "clustering_config", "is_active": False}]
        self.group.fields_snapshot = {"fields": [field], "config": old_config.copy()}
        request = SimpleNamespace(data={}, query_params={})
        params = {"bk_biz_id": 2, "scope": "default", "is_realtime": False}
        view = SimpleNamespace(params_valid=lambda _: params, get_object=lambda: self.group)
        shared = {"default_filter_fields": ["level"]}
        with patch(
            "apps.log_search.views.search_views.IndexSetCustomConfigHandler.get_index_set_config", return_value=shared
        ):
            result = SearchViewSet.fields(view, request, index_set_id="10").data
        self.assertEqual(result["custom_config"], shared)
        self.assertEqual(result["user_custom_config"]["filterSetting"], [field])
        (entry,) = result["config"]
        self.assertTrue(entry["is_active"])
        self.assertEqual(entry["extra"]["group_summary"]["clustered_count"], 2)
        self.assertEqual(self.group.fields_snapshot["config"], old_config)

    def test_group_status_returns_coverage_for_active_transitioning_and_empty_groups(self):
        view = ClusteringConfigViewSet()
        request = SimpleNamespace(data={}, query_params={})
        for phase, count in (("running", 2), ("reopening", 0), ("stopped", 0)):
            with self.subTest(phase=phase):
                LogClusteringRuntime.objects.update(phase=phase)
                status = view.access_status(request, index_set_id="10").data
                self.assertEqual(status, view.get_config(request, index_set_id="10").data)
                self.assertTrue(status["is_group"])
                self.assertIs(status["access_finished"], count > 0)
                self.assertEqual(status["group_summary"]["clustered_count"], count)
                self.assertEqual(status["group_summary"]["total_count"], 3)
                if not count:
                    page = SimpleNamespace(params_valid=lambda _: self.query.copy())
                    self.assertEqual(PatternViewSet.search(page, request, "10").data, [])
        self.assertFalse(ClusteringConfig.objects.exists())

    @patch("apps.log_clustering.handlers.group.TransferApi")
    def test_mixed_group_routes_and_scope(self, api):
        sync_group_clustering_routes(10)
        clustered, pattern = [c.args[0] for c in api.bulk_create_or_update_log_router.call_args_list]
        self.assertEqual(clustered["data_label"], "bklog_index_set_10_clustered")
        self.assertEqual(pattern["data_label"], "bklog_index_set_10_pattern")
        self.assertCountEqual(
            [t["origin_table_id"] for t in clustered["table_info"]], ["test.source1", "test.index_set_2_clustered"]
        )
        self.assertCountEqual(
            [t["origin_table_id"] for t in pattern["table_info"]],
            ["test.index_set_1_pattern", "test.index_set_2_pattern"],
        )
        for route in (clustered, pattern):
            self.assertCountEqual([t["cluster_id"] for t in route["table_info"]], [1, 2])
            for table in route["table_info"]:
                self.assertNotIn("follow_origin_storage", table)
        for table in clustered["table_info"]:
            self.assertIn({"field_name": "__log_signature", "query_alias": "signature"}, table["query_alias_settings"])
        payload = GroupClusteringContext(self.group).config_payload()
        self.assertEqual(payload["clustering_fields"], "")
        self.assertIs(payload["placeholder_analysis_supported"], False)
        summary = payload["group_summary"]
        self.assertEqual((summary["total_count"], summary["clustered_count"]), (3, 2))
        self.assertFalse(ClusteringConfig.objects.exists())
        LogClusteringRuntime.objects.filter(index_set_id=1).update(source_type=Scenario.BKDATA)
        LogIndexSet.objects.filter(index_set_id=2).update(is_active=False)
        summary = GroupClusteringContext(self.group).summary()
        self.assertEqual((summary["total_count"], summary["clustered_count"]), (2, 0))
        self.assertEqual(summary["unsupported_bkdata_count"], 1)
        with self.assertRaises(ValidationError):
            ClusteringMonitorHandler(10).create_or_update_clustering_strategy(StrategiesType.NORMAL_STRATEGY, {})

    @patch.object(BaseIndexSetHandler, "_schedule_index_sync")
    @patch("apps.log_clustering.tasks.group.sync_group_routes.delay", side_effect=sync_group_clustering_routes)
    @patch("apps.log_clustering.handlers.group.TransferApi")
    def test_active_child_storage_switch_refreshes_both_routes_after_commit(self, api, delay, _):
        child = LogIndexSet.objects.get(pk=1)
        handler = LogIndexSetHandler(child.index_set_name, child.space_uid, 4, [], is_trace_log=False)
        handler.index_set_obj = child
        with self.captureOnCommitCallbacks(execute=True):
            handler.update(preserve_active=True)
            delay.assert_not_called()
        delay.assert_called_once_with(10)
        self.assertEqual(api.bulk_create_or_update_log_router.call_count, 2)
        for call in api.bulk_create_or_update_log_router.call_args_list:
            tables = call.args[0]["table_info"]
            self.assertCountEqual([table["cluster_id"] for table in tables], [4, 2])

        delay.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            handler.update(preserve_active=True)
        delay.assert_not_called()

    @patch("apps.log_clustering.handlers.group.TransferApi")
    def test_group_scope_excludes_other_spaces_and_platform_members(self, api):
        LogIndexSet.objects.filter(index_set_id=1).update(space_uid="bkcc__3")
        LogIndexSet.objects.filter(index_set_id=3).update(is_platform_index=True)
        sync_group_clustering_routes(10)
        self.assertEqual(api.bulk_create_or_update_log_router.call_count, 2)
        for call in api.bulk_create_or_update_log_router.call_args_list:
            (table,) = call.args[0]["table_info"]
            self.assertIn("_c_2_", table["table_id"])
        summary = GroupClusteringContext(self.group).summary()
        self.assertEqual((summary["total_count"], summary["clustered_count"], summary["excluded_count"]), (3, 1, 2))
        self.assertEqual([child["index_set_id"] for child in summary["children"]], [2])
        LogIndexSet.objects.filter(index_set_id=2).update(is_platform_index=True)
        self.assertEqual(GroupPatternHandler(self.group, self.query).pattern_search(), [])
        sync_group_clustering_routes(10)
        self.assertEqual(api.clean_log_router.call_count, 2)

    @patch("apps.log_clustering.handlers.group.ClusteringAlertCleaner")
    @patch("apps.log_clustering.handlers.group.TransferApi")
    def test_scope_change_during_reopen_keeps_only_eligible_routes(self, api, cleaner):
        LogIndexSet.objects.filter(index_set_id=1).update(is_platform_index=True)
        LogClusteringRuntime.objects.filter(index_set_id=2).update(phase="reopening")
        sync_group_clustering_routes(10)
        cleaner.assert_not_called()
        api.clean_log_router.assert_not_called()
        self.assertEqual(api.bulk_create_or_update_log_router.call_count, 2)
        for call in api.bulk_create_or_update_log_router.call_args_list:
            (table,) = call.args[0]["table_info"]
            self.assertIn("_c_2_", table["table_id"])

    @patch("apps.log_clustering.handlers.group.ClusteringAlertCleaner")
    @patch("apps.log_clustering.handlers.group.TransferApi")
    def test_removed_member_during_reopen_is_not_routed(self, api, cleaner):
        remaining = LogClusteringRuntime.objects.filter(index_set_id=2)
        remaining.update(phase="reopening")
        sync_group_clustering_routes(10)
        for call in api.bulk_create_or_update_log_router.call_args_list:
            (table,) = call.args[0]["table_info"]
            self.assertIn("_c_1_", table["table_id"])
        api.reset_mock()

        LogIndexSetData.objects.filter(index_set_id=10, result_table_id="1").delete()
        sync_group_clustering_routes(10)
        api.clean_log_router.assert_not_called()
        cleaner.assert_not_called()
        self.assertCountEqual(
            [
                table["origin_table_id"]
                for call in api.bulk_create_or_update_log_router.call_args_list
                for table in call.args[0]["table_info"]
            ],
            ["test.index_set_2_clustered", "test.index_set_2_pattern"],
        )

    @patch("bkm_space.api.SpaceApi.get_space_detail", return_value=SimpleNamespace(id=3))
    @patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi.save_alarm_strategy_v3", return_value={"id": 7})
    def test_non_bkcc_group_shares_quix_remark_and_strategy_scope(self, save, _):
        LogIndexSet.objects.update(space_uid="bkci__test")
        self.group.refresh_from_db()
        child = PatternHandler(1, {}, ClusteringConfig(bk_biz_id=-3, group_fields=[]))
        params = {"signature": "a", "origin_pattern": "p", "groups": {}}
        child.set_clustering_owner({**params, "owners": ["first"]})
        group = GroupPatternHandler(self.group, {})
        self.assertEqual(group.get_signature_owners(), ["first"])
        group.set_clustering_owner({**params, "owners": ["second"]})
        self.assertEqual(ClusteringRemark.objects.get().owners, ["second"])
        ClusteringMonitorHandler(10).create_or_update_clustering_strategy(
            StrategiesType.NORMAL_STRATEGY, {"user_groups": [1]}
        )
        self.assertEqual(save.call_args.kwargs["params"]["bk_biz_id"], -3)

    @patch("apps.log_search.views.aggs_views.UnifyQueryFieldHandler")
    @patch("apps.log_search.views.search_views.UnifyQueryHandler")
    def test_signature_with_only_excluded_runtimes_uses_normal_routes(self, search, histogram):
        search.return_value.search.return_value = {}
        histogram.return_value.date_histogram.return_value = {}
        LogIndexSet.objects.filter(index_set_id=1).update(is_platform_index=True)
        LogIndexSet.objects.filter(index_set_id=2).update(space_uid="bkcc__3")
        request = SimpleNamespace(data={}, query_params={})
        for action, handler in ((SearchViewSet.search, search), (AggsViewSet.date_histogram, histogram)):
            for field in ("signature", "__log_signature", "__dist_05"):
                params = {**self.query, "addition": [{"field": field, "operator": "is", "value": ["a"]}]}
                view = SimpleNamespace(params_valid=lambda _: params, get_object=lambda: self.group)
                handler.reset_mock()
                action(view, request, index_set_id="10")
                handler.assert_called_once_with(params, allow_partial_results=True)

    def test_report_serializers_keep_log_display_mode_and_group_by(self):
        config = {"log_col_show_type": "log", "group_by": ["host", "service"]}
        for serializer_class in (CreateOrUpdateReportSerializer, SendReportSerializer):
            serializer = serializer_class(data={"scenario_config": config}, partial=True)
            self.assertTrue(serializer.is_valid(), serializer.errors)
            self.assertEqual(serializer.validated_data["scenario_config"], config)

    @patch("apps.log_clustering.handlers.group.TransferApi")
    @patch.object(UnifyQueryMappingHandler, "get_fields_by_table_id")
    def test_group_alias_mapping_handles_failures_and_empty_fields(self, fields, api):
        alias = {"field_name": "host", "query_alias": "node"}
        self.group.query_alias_settings = [alias]
        self.group.save()
        indexes = [{"result_table_id": f"test.source{i}"} for i in (1, 2, 3)]
        self.enterContext(patch.object(LogIndexSet, "get_indexes", return_value=indexes))

        def mapping(table_id, **kwargs):
            if "source1" in table_id:
                return [{"field_name": "host"}]
            if "source2" in table_id and empty:
                return []
            raise RuntimeError("mapping failed")

        fields.side_effect = mapping
        empty = False
        with self.assertRaises(GetAllFieldsException):
            sync_group_clustering_routes(10)
        api.bulk_create_or_update_log_router.assert_not_called()
        empty = True
        sync_group_clustering_routes(10)
        tables = api.bulk_create_or_update_log_router.call_args_list[0].args[0]["table_info"]
        self.assertIn(alias, tables[0]["query_alias_settings"])
        self.assertEqual([a["query_alias"] for a in tables[1]["query_alias_settings"]], ["signature"])
        self.assertFalse(any("source3" in call.kwargs["table_id"] for call in fields.call_args_list))

    @patch("apps.log_clustering.tasks.group.RedisLock")
    def test_lock_retry_covers_lease(self, lock):
        lock.return_value.acquire.return_value = False
        with patch.object(sync_group_routes, "retry", side_effect=RuntimeError) as retry:
            for attempt in range(sync_group_routes.retry_kwargs["max_retries"]):
                sync_group_routes.push_request(retries=attempt)
                try:
                    with self.assertRaises(RuntimeError):
                        sync_group_routes.run(10)
                finally:
                    sync_group_routes.pop_request()
        delays = [call.kwargs["countdown"] for call in retry.call_args_list]
        self.assertFalse(sync_group_routes.retry_jitter)
        self.assertGreater(sum(delays), lock.call_args.kwargs["ttl"])

    @patch.object(BaseIndexSetHandler, "get_index_set_table_info_list", return_value=[{"is_enable": True}])
    @patch("apps.log_search.handlers.index_set.schedule_group_clustering_route_sync")
    @patch("apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router")
    def test_group_refresh_registered_after_normal_writes_even_on_failure(self, write, schedule, _):
        other = LogIndexSet(index_set_id=11, is_group=True, space_uid=self.group.space_uid)
        other.get_child_index_set_ids = lambda: [1]
        scheduled = []
        schedule.side_effect = lambda ids: scheduled.append((ids, write.call_count))
        write.side_effect = [None, None, RuntimeError("route failed"), None]
        with self.assertRaises(PlatformIndexRouterSyncException):
            BaseIndexSetHandler.sync_router([self.group, other], raise_exception=True)
        self.assertEqual(scheduled, [([10, 11], 4)])

        write.reset_mock()
        write.side_effect = RuntimeError("route failed")
        BaseIndexSetHandler.sync_router(self.group)
        self.assertEqual(scheduled[-1], ([10], 2))

    @patch("apps.log_clustering.tasks.group.sync_group_routes.delay")
    @patch("apps.log_search.handlers.index_set.TransferApi")
    def test_group_alias_update_requires_normal_route_before_commit(self, api, delay):
        LogIndexSetData.objects.create(
            index_set_id=1,
            result_table_id="test.source1",
            scenario_id=Scenario.LOG,
            bk_biz_id=2,
            type=IndexSetDataType.RESULT_TABLE.value,
            apply_status=LogIndexSetData.Status.NORMAL,
        )
        aliases = [{"field_name": "log", "query_alias": "message"}]
        resolve = self.enterContext(
            patch.object(IndexSetHandler, "get_rt_alias_settings", return_value=({"test.source1": aliases}, {}))
        )
        original = self.group.query_alias_settings
        route = api.bulk_create_or_update_log_router
        route.side_effect = RuntimeError("route failed")
        with self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(CreateOrUpdateLogRouterException):
                IndexSetHandler(10).update_alias_settings(aliases)
        self.group.refresh_from_db()
        self.assertEqual(self.group.query_alias_settings, original)
        delay.assert_not_called()

        route.reset_mock(side_effect=True)
        resolve.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            IndexSetHandler(10).update_alias_settings(aliases)
            resolve.assert_called_once_with(10, aliases)
            route.assert_called_once()
            self.assertIn(aliases[0], route.call_args.args[0]["table_info"][0]["query_alias_settings"])
            delay.assert_not_called()
        delay.assert_called_once_with(10)
        self.group.refresh_from_db()
        self.assertEqual(self.group.query_alias_settings, aliases)

        resolve.return_value = ({}, {})
        IndexSetHandler(10).update_alias_settings([])
        cleared = route.call_args.args[0]["table_info"][0]["query_alias_settings"]
        self.assertEqual([alias["query_alias"] for alias in cleared], ["signature"])

    @patch.object(BaseIndexSetHandler, "sync_router")
    @patch("apps.log_clustering.tasks.group.sync_group_routes.delay")
    def test_stop_child_only_refreshes_group_clustering_after_commit(self, delay, sync_router):
        child = IndexSetHandler(1)
        with self.captureOnCommitCallbacks(execute=True):
            child.stop()
            child.stop()
            delay.assert_not_called()
        delay.assert_called_once_with(10)
        sync_router.assert_not_called()

        with self.captureOnCommitCallbacks(execute=True):
            child.start()
        sync_router.assert_called_once_with([self.group])

    @patch("apps.log_search.handlers.index_set.user_operation_record.delay")
    @patch("apps.log_clustering.tasks.group.sync_group_routes.delay", side_effect=sync_group_clustering_routes)
    @patch("apps.log_clustering.handlers.group.TransferApi")
    @patch("apps.log_clustering.handlers.quix.cleanup.MonitorApi")
    def test_generic_delete_cleans_group_only(self, monitor, api, delay, record):
        GroupPatternHandler(self.group, {}).update_group_fields(["host"])
        SignatureStrategySettings.objects.create(index_set_id=10, bk_biz_id=2, strategy_id=4)
        with self.captureOnCommitCallbacks(execute=True):
            IndexSetHandler(10).delete()
            delay.assert_not_called()
        record.assert_called_once()
        delay.assert_called_once_with(10)
        monitor.delete_alarm_strategy_v3.assert_called_once_with(params={"bk_biz_id": 2, "ids": [4]})
        self.assertEqual(api.clean_log_router.call_count, 4)
        self.assertFalse(ClusteringConfig.objects.filter(index_set_id=10).exists())
        self.assertFalse(LogIndexSetData.objects.filter(index_set_id=10).exists())
        self.assertTrue(LogIndexSet.objects.filter(index_set_id=1).exists())

    @patch("apps.log_clustering.handlers.group.TransferApi")
    @patch("apps.log_clustering.handlers.quix.cleanup.MonitorApi")
    def test_transition_keeps_routes_until_group_binding_cleanup_succeeds(self, monitor, api):
        remark = ClusteringRemark.objects.create(bk_biz_id=2, signature="a", strategy_id=4, strategy_enabled=True)
        for key in (10, 11):
            SignatureStrategySettings.objects.create(
                bk_biz_id=2,
                index_set_id=key,
                strategy_type=StrategiesType.PATTERN_STRATEGY,
                remark_id=remark.id,
                signature="a",
                strategy_id=key,
            )
        for phase in ("disabling", "reopening"):
            LogClusteringRuntime.objects.update(phase=phase)
            sync_group_clustering_routes(10)
        monitor.delete_alarm_strategy_v3.assert_not_called()
        api.clean_log_router.assert_not_called()
        self.assertEqual(api.bulk_create_or_update_log_router.call_count, 4)
        LogClusteringRuntime.objects.update(phase="stopped")
        monitor.delete_alarm_strategy_v3.side_effect = ValueError
        with self.assertRaises(RuntimeError):
            sync_group_clustering_routes(10)
        api.clean_log_router.assert_not_called()
        monitor.delete_alarm_strategy_v3.side_effect = None
        sync_group_clustering_routes(10)
        monitor.delete_alarm_strategy_v3.assert_called_with(params={"bk_biz_id": 2, "ids": [10]})
        self.assertEqual(SignatureStrategySettings.objects.get().index_set_id, 11)
        remark.refresh_from_db()
        self.assertEqual(remark.strategy_id, 4)
        self.assertCountEqual(
            [call.args[0]["data_label"] for call in api.clean_log_router.call_args_list],
            ["bklog_index_set_10_pattern", "bklog_index_set_10_clustered"],
        )

    @patch("apps.log_clustering.handlers.group.ClusteringAlertCleaner")
    @patch("apps.log_clustering.handlers.group.TransferApi")
    def test_enabling_and_empty_transition_do_not_keep_routes(self, api, cleaner):
        LogClusteringRuntime.objects.filter(index_set_id=1).update(phase="enabling")
        LogClusteringRuntime.objects.filter(index_set_id=2).update(phase="reopening", active_config={})
        sync_group_clustering_routes(10)
        cleaner.return_value.run.assert_called_once()
        api.bulk_create_or_update_log_router.assert_not_called()
        self.assertEqual(api.clean_log_router.call_count, 2)

    @patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi.save_alarm_strategy_v3")
    def test_new_series_and_count_use_group_route(self, save):
        strategy = ClusteringMonitorHandler(10)
        GroupPatternHandler(self.group, {}).update_group_fields(["host"])
        for key, dimensions in [
            (StrategiesType.NEW_CLS_strategy, ["signature", "host"]),
            (StrategiesType.NORMAL_STRATEGY, ["signature"]),
        ]:
            save.return_value = {"id": 7}
            strategy.create_or_update_clustering_strategy(key, {"user_groups": [1]})
            params = save.call_args.kwargs["params"]
            query = params["items"][0]["query_configs"][0]
            self.assertEqual(query["agg_dimension"], dimensions)
            self.assertEqual((query["result_table_id"], query["time_field"]), ("", "dtEventTimeStamp"))
            self.assertEqual(query["agg_condition"], QUIX_CLUSTERED_LOG_AGG_CONDITION)
            self.assertIn("LogClustering/Count/10", params["labels"])
            self.assertIn("LogClustering/Group/10", params["labels"])
            template = params["notice"]["config"]["template"][0]["message_tmpl"]
            self.assertIn("alarm.log_related_fields", template)
            self.assertNotIn("json.loads", template)
            if key == StrategiesType.NEW_CLS_strategy:
                self.assertEqual(template, NEW_SERIES_NOTICE_TEMPLATE)
            else:
                rendered = (
                    Environment()
                    .from_string(template)
                    .render(
                        content={},
                        strategy=SimpleNamespace(items=[SimpleNamespace(query_configs=[{"agg_interval": 60}])]),
                        alarm={
                            "bkm_info": {"alert_msg": "突增"},
                            "current_value": 8,
                            "log_related_fields": {"log": "x" * 1025},
                        },
                    )
                )
                self.assertIn("**内容:** 日志聚类检测到异常, 异常类型: 突增, 近 1 分钟出现次数 (8)", rendered)
                self.assertIn("**日志示例:** " + "x" * 1021 + "...", rendered)
        config = ClusteringConfig.objects.get(index_set_id=10)
        self.assertTrue(config.is_group and config.new_cls_strategy_enable and config.normal_strategy_enable)
        self.assertFalse(config.signature_enable or config.access_finished)

    @patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi.save_alarm_strategy_v3")
    def test_first_group_fields_reuses_concurrently_created_strategy_config(self, save):
        handler = GroupPatternHandler(self.group, {})
        save.return_value = {"id": 7}
        ClusteringMonitorHandler(10).create_or_update_clustering_strategy(
            StrategiesType.NEW_CLS_strategy, {"user_groups": [1]}
        )
        with patch.object(ClusteringMonitorHandler, "resave_new_cls_clustering_strategy") as resave:
            handler.update_group_fields(["host"])
        resave.assert_called_once()
        config = ClusteringConfig.objects.get(index_set_id=10)
        self.assertTrue(config.new_cls_strategy_enable)
        self.assertEqual(config.group_fields, ["host"])

    @patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi")
    def test_disable_missing_remote_and_stale_local_strategy(self, monitor):
        monitor.search_alarm_strategy_v3.return_value = {"strategy_config_list": []}
        params = {"signature": "a", "origin_pattern": "p", "groups": {}, "strategy_enabled": False}
        handler = GroupPatternHandler(self.group, {})
        handler.set_clustering_owner({**params, "owners": ["first"]})
        remark = ClusteringRemark.objects.get()
        binding = SignatureStrategySettings.objects.create(
            index_set_id=10,
            strategy_type=StrategiesType.PATTERN_STRATEGY,
            remark_id=remark.id,
            signature="a",
            bk_biz_id=2,
            strategy_id=5,
            notice_group_id=6,
        )
        for strategy_id in (5, 0):
            binding.strategy_id = strategy_id
            binding.enabled = True
            binding.save()
            ClusteringMonitorHandler(10).create_or_update_pattern_strategy(params)
            binding.refresh_from_db()
            self.assertEqual((binding.strategy_id, binding.enabled, binding.notice_group_id), (0, False, 6))
        monitor.search_alarm_strategy_v3.assert_called_once()
        monitor.save_alarm_strategy_v3.assert_not_called()
        handler.set_clustering_owner({**params, "owners": []})

    @override_settings(USE_NEW_MONITOR_APIGATEWAY=True)
    @patch("apps.log_clustering.utils.monitor.MonitorApi")
    def test_shared_owner_skips_missing_notice_group_but_rolls_back_on_rpc_error(self, monitor):
        handler = GroupPatternHandler(self.group, {})
        params = {"signature": "a", "origin_pattern": "p", "groups": {}}
        handler.set_clustering_owner({**params, "owners": ["first"]})
        remark = ClusteringRemark.objects.get()
        for group_id, notice_id in ((10, 6), (11, 7)):
            SignatureStrategySettings.objects.create(
                index_set_id=group_id,
                strategy_type=StrategiesType.PATTERN_STRATEGY,
                remark_id=remark.id,
                bk_biz_id=2,
                notice_group_id=notice_id,
            )

        monitor.search_user_groups.side_effect = lambda query: (
            [] if query["ids"] == [6] else [{"name": "group", "bk_biz_id": 2}]
        )
        with self.assertLogs("apps.log_clustering.utils.monitor", level="WARNING"):
            handler.set_clustering_owner({**params, "owners": ["second"]})
        monitor.save_notice_group.assert_called_once()
        saved = monitor.save_notice_group.call_args.kwargs["params"]
        self.assertEqual(saved["id"], 7)
        self.assertEqual(saved["duty_arranges"][0]["users"], [{"type": "user", "id": "second"}])

        monitor.search_user_groups.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            handler.set_clustering_owner({**params, "owners": ["third"]})
        remark.refresh_from_db()
        self.assertEqual(remark.owners, ["second"])

    @override_settings(USE_NEW_MONITOR_APIGATEWAY=True)
    @patch("apps.log_clustering.handlers.clustering_monitor.MonitorUtils.save_notice_group", return_value={"id": 6})
    @patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi")
    def test_pattern_binding_and_owner_changes(self, monitor, create):
        self.enterContext(patch("apps.log_clustering.utils.monitor.MonitorApi", monitor))
        monitor.save_alarm_strategy_v3.return_value = {"id": 5}
        monitor.search_alarm_strategy_v3.return_value = {"strategy_config_list": [{"id": 5}]}
        monitor.search_user_groups.return_value = [{"id": 6, "bk_biz_id": 2, "name": "group"}]
        sync = monitor.save_notice_group

        def assert_notice_owner(owner):
            saved = sync.call_args.kwargs["params"]
            self.assertEqual((saved["id"], saved["bk_biz_id"]), (6, 2))
            self.assertEqual(saved["duty_arranges"][0]["users"], [{"type": "user", "id": owner}])

        handler = GroupPatternHandler(self.group, {})
        params = {"signature": "a", "origin_pattern": "p", "groups": {}}
        handler.set_clustering_owner({**params, "owners": ["first"]})
        strategy = ClusteringMonitorHandler(10)
        strategy.create_or_update_pattern_strategy({**params, "strategy_enabled": True})
        query = monitor.save_alarm_strategy_v3.call_args.kwargs["params"]["items"][0]["query_configs"][0]
        self.assertEqual((query["result_table_id"], query["time_field"]), ("", "dtEventTimeStamp"))
        notice = monitor.save_alarm_strategy_v3.call_args.kwargs["params"]["notice"]
        self.assertEqual([t["message_tmpl"] for t in notice["config"]["template"]], [GROUP_PATTERN_NOTICE_TEMPLATE] * 3)
        fields = {"log": "x" * 5000, "owners": "first", "pattern": "example", "remark_text": "备注", "bklog_link": "/"}
        body = (
            Environment()
            .from_string(GROUP_PATTERN_NOTICE_TEMPLATE)
            .render(content={}, alarm={"log_related_fields": fields})
        )
        for value in (
            "**Pattern:** example",
            "**负责人:** first",
            "**备注:** 备注",
            "x" * 1021 + "...",
            "[更多日志](/)",
        ):
            self.assertIn(value, body)
        remark = ClusteringRemark.objects.get()
        self.assertFalse(remark.strategy_id)
        binding = SignatureStrategySettings.objects.get()
        self.assertEqual((binding.remark_id, binding.strategy_id, binding.notice_group_id), (remark.id, 5, 6))
        self.assertEqual(handler._resolve_row_strategy({"id": remark.id}), (5, True))
        with self.assertRaises(ClusteringOwnersNotExistException):
            handler.set_clustering_owner({**params, "owners": []})
        handler.set_clustering_owner({**params, "owners": ["second"]})
        sync.assert_called_once()
        assert_notice_owner("second")
        strategy.create_or_update_pattern_strategy({**params, "strategy_enabled": False})
        handler.set_clustering_owner({**params, "owners": ["third"]})
        self.assertEqual(sync.call_count, 1)
        monitor.search_user_groups.reset_mock()
        strategy.create_or_update_pattern_strategy({**params, "strategy_enabled": True})
        monitor.search_user_groups.assert_called_once_with({"bk_biz_ids": [2], "ids": [6]})
        assert_notice_owner("third")
        self.assertEqual(create.call_count, 1)

        self.enterContext(patch("apps.log_clustering.handlers.group.TransferApi"))
        self.enterContext(patch("apps.log_clustering.handlers.quix.cleanup.MonitorApi"))
        LogClusteringRuntime.objects.update(phase="stopped")
        sync_group_clustering_routes(10)
        handler.set_clustering_owner({**params, "owners": ["fourth"]})
        LogClusteringRuntime.objects.update(phase="running")
        monitor.save_alarm_strategy_v3.return_value = {"id": 7}
        ClusteringMonitorHandler(10).create_or_update_pattern_strategy({**params, "strategy_enabled": True})
        self.assertNotIn("id", monitor.save_alarm_strategy_v3.call_args.kwargs["params"])
        self.assertEqual(SignatureStrategySettings.objects.get().strategy_id, 7)
        assert_notice_owner("fourth")
        create.assert_called_once()

    @patch(
        "apps.log_unifyquery.handler.mapping.UnifyQueryMappingHandler.get_all_fields_by_index_id", return_value=([], [])
    )
    @patch("apps.log_search.models.LogIndexSet.get_indexes", return_value=[{"result_table_id": "test.source1"}])
    @patch("apps.log_unifyquery.handler.base.UnifyQueryApi.query_ts_raw")
    @patch("apps.log_unifyquery.handler.base.UnifyQueryApi.query_ts_reference")
    def test_group_query_and_partial_comparison(self, reference, raw, *_):
        self.enterContext(timezone.override("UTC"))
        set_local_param("time_zone", "UTC")
        self.addCleanup(del_local_param, "time_zone")
        handler = GroupPatternHandler(self.group, self.query)

        def run(tasks, return_exception=False):
            for task in tasks.task_list:
                task.run(return_exception=return_exception)
            return tasks.results

        self.enterContext(patch("apps.log_clustering.handlers.pattern.MultiExecuteFunc.run", run))
        handler._get_new_class = lambda: {("a",)}
        series = [{"group_keys": ["signature"], "group_values": ["a"], "values": [[0, 3]]}]
        for show_new in (False, True):
            handler._show_new_pattern = show_new
            reference.side_effect = [{"series": series}, {"series": series, "is_partial": True}]
            raw.side_effect = [
                {"list": [{"signature": "a", "pattern": "p"}]},
                {
                    "list": [
                        {
                            "__result_table": "bklog_index_set_10_c_2_clustered.__default__",
                            "signature": "a",
                            "log": "unrelated",
                            "payload": {"text": "sample"},
                        }
                    ]
                },
            ]
            (row,) = handler.pattern_search()
            self.assertEqual((row["count"], row["pattern"], row["origin_log"]), (3, "p", "sample"))
            self.assertIsNone(row["year_on_year_count"])
            self.assertIsNone(row["year_on_year_percentage"])
            self.assertEqual(reference.call_args.args[0]["query_list"][0]["table_id"], "bklog_index_set_10_clustered")
            self.assertEqual(reference.call_args.args[0]["query_list"][0]["field_name"], "signature")
            for request in (reference.call_args_list[-2].args[0], raw.call_args_list[-1].args[0]):
                self.assertEqual((request["start_time"], request["end_time"]), ("1735689600000", "1735693200000"))
            lookup = raw.call_args_list[-2].args[0]["query_list"][0]
            self.assertEqual(lookup["table_id"], "bklog_index_set_10_pattern")
            self.assertCountEqual(lookup["conditions"]["field_list"][0]["value"], ["1", "2"])
            partial = {"is_partial": True} if show_new else {"status": {"code": "QUERY_TS_PARTIAL"}}
            reference.side_effect = [{"series": series, **partial}, {"series": series}]
            raw.reset_mock()
            with self.assertRaises(ClusteringGroupPartialResultException):
                handler.pattern_search()
            raw.assert_not_called()
        handler._get_new_class = lambda: {("a",), ("b",)}
        reference.side_effect = [{"series": series}, {"is_partial": True}, {}, {}]
        with patch("apps.log_clustering.handlers.pattern.NEW_CLASS_SIGNATURE_CHUNK_SIZE", 1):
            with self.assertRaises(ClusteringGroupPartialResultException):
                handler.pattern_search()
        raw.assert_not_called()
        self.assertIsNone(handler._merge_year_on_year_results([{"a": 1}, None]))

    @patch(
        "apps.log_unifyquery.handler.mapping.UnifyQueryMappingHandler.get_all_fields_by_index_id", return_value=([], [])
    )
    @patch("apps.log_search.models.LogIndexSet.get_indexes", return_value=[{"result_table_id": "test.source1"}])
    @patch("apps.log_unifyquery.handler.base.UnifyQueryApi.query_ts_raw")
    def test_group_samples_keep_first_valid_hit_in_one_pass(self, raw, *_):
        handler = GroupPatternHandler(self.group, {**self.query, "group_by": ["host"]})
        rows = [{"signature": key, "group": ["node"]} for key in ("a", "b", "c")]
        self.enterContext(patch.object(PatternHandler, "pattern_search", return_value=rows))
        source = handler.context.table_id(1, "clustered")
        other = handler.context.table_id(2, "clustered")
        raw.return_value = {
            "list": [
                {"signature": "a", "__result_table": source, "log": "first"},
                {"signature": "a", "__result_table": other, "payload": {"text": "second"}},
                {"signature": "b", "__result_table": other, "payload": {"text": "nested"}},
            ]
        }
        self.assertEqual([row["origin_log"] for row in handler.pattern_search()], ["first", "nested", ""])
        raw.assert_called_once()
        request = raw.call_args.args[0]
        self.assertEqual(request["limit"], 3)
        query = request["query_list"][0]
        self.assertEqual(query["collapse"], {"field": "signature"})
        fields = {item["field_name"]: item["value"] for item in query["conditions"]["field_list"]}
        self.assertEqual(fields, {"host": ["node"], "signature": ["a", "b", "c"]})

    @patch("apps.log_clustering.handlers.quix.query.result_query")
    def test_group_samples_batch_signatures_per_group(self, query):
        handler = GroupPatternHandler(self.group, {**self.query, "group_by": ["host"]})
        rows = [{"signature": str(n), "group": ["x"]} for n in range(101)]
        rows.append({"signature": "0", "group": ["y"]})
        query.return_value.base_dict = {"query_list": [{}]}
        query.return_value._deal_query_result.return_value = {"origin_log_list": []}
        with patch.object(PatternHandler, "pattern_search", return_value=rows):
            handler.pattern_search()
        batches = [call.args[2]["addition"] for call in query.call_args_list]
        self.assertEqual(
            [(host["value"], len(signatures["value"])) for host, signatures in batches],
            [(["x"], 100), (["x"], 1), (["y"], 1)],
        )

    def test_origin_log_resolves_physical_tables_and_rejects_ambiguous_paths(self):
        handler = GroupPatternHandler(self.group, self.query)
        hit = {"log": "first", "payload": {"text": "second"}}
        self.assertEqual(handler._extract_origin_log({**hit, "__result_table": "test.source1"}), "first")
        self.assertEqual(handler._extract_origin_log({**hit, "__result_table": "test.index_set_2_clustered"}), "second")
        self.assertEqual(handler._extract_origin_log(hit), "")
        handler = GroupPatternHandler(self.group, self.query)
        handler.context.runtimes[1].table_id = "test.index_set_2_clustered"
        self.assertEqual(handler._extract_origin_log({**hit, "__result_table": "test.index_set_2_clustered"}), "")
        self.assertEqual(
            handler._extract_origin_log({**hit, "__result_table": handler.context.table_id(2, "clustered")}), "second"
        )

    @patch("apps.log_clustering.handlers.quix.query.UnifyQueryApi.query_ts_raw")
    @patch("apps.log_clustering.handlers.quix.query.TransferApi.get_result_table_storage")
    def test_group_pattern_lookup_uses_default_window_and_single_pass_batches(self, storage, raw):
        set_local_param("time_zone", "UTC")
        self.addCleanup(del_local_param, "time_zone")
        self.toggle.return_value.feature_config = {"bkbase_quix": {"pattern_full_lookup": True}}
        handler = GroupPatternHandler(self.group, self.query)
        signatures = [str(n) for n in range(101)]
        raw.side_effect = [
            {"list": [{"signature": "0", "pattern": str(i), "dtEventTimeStamp": i} for i in reversed(range(100))]},
            {"list": []},
        ]
        now = datetime(2025, 1, 2, 12, tzinfo=UTC)
        clocks = (now, now + timedelta(seconds=5))
        with patch("apps.log_clustering.handlers.quix.query.timezone.now", side_effect=clocks):
            (record,) = handler._signature_patterns(signatures)
        self.assertEqual(record["pattern"], "99")
        storage.assert_not_called()
        self.assertEqual(raw.call_count, 2)
        for call, batch, current in zip(raw.call_args_list, (signatures[:100], signatures[100:]), clocks):
            params = call.args[0]
            self.assertEqual(params["limit"], len(batch))
            self.assertEqual(params["query_list"][0]["conditions"]["field_list"][-1]["value"], batch)
            start = datetime(2024, 12, 31, tzinfo=UTC)
            self.assertEqual(params["start_time"], str(int(start.timestamp() * 1000)))
            self.assertEqual(params["end_time"], str(int((current + timedelta(hours=1)).timestamp() * 1000)))

    @patch("apps.log_clustering.handlers.quix.query.UnifyQueryApi.query_ts_raw")
    def test_partial_pattern_lookup_keeps_rows(self, raw):
        page = SimpleNamespace(params_valid=lambda _: {**self.query, "include_origin_log": False})
        request = SimpleNamespace(data={}, query_params={})
        raw.return_value = {"list": [], "status": {"code": "QUERY_RAW_PARTIAL"}}
        result = {"pattern_aggs": [{"key": "a", "doc_count": 2}]}
        with patch.object(GroupPatternHandler, "_multi_query", return_value=result):
            (row,) = PatternViewSet.search(page, request, "10").data
        self.assertEqual((row["count"], row["pattern"]), (2, ""))
        self.assertNotIn("lookup_incomplete", row)

    @patch("apps.log_clustering.tasks.group.sync_group_routes.delay")
    def test_backfill_dispatches_each_parent_once_after_commit(self, delay):
        with self.captureOnCommitCallbacks(execute=True):
            call_command("sync_group_clustering_routes")
            delay.assert_not_called()
        delay.assert_called_once_with(10)

    @patch(
        "apps.log_unifyquery.handler.mapping.UnifyQueryMappingHandler.get_all_fields_by_index_id", return_value=([], [])
    )
    @patch("apps.log_search.models.LogIndexSet.get_indexes", return_value=[{"result_table_id": "test.source1"}])
    def test_signature_drilldown_and_histogram_use_same_route(self, *_):
        first = self.group.get_child_index_set_ids()[0]
        LogClusteringRuntime.objects.filter(index_set_id=first).delete()
        LogIndexSet.objects.filter(index_set_id=first).update(scenario_id=Scenario.ES, time_field="@timestamp")
        request = SimpleNamespace(data={}, query_params={})
        params = {
            **self.query,
            "addition": [{"field": "signature", "operator": "is", "value": ["a"]}],
            "interval": "1m",
            "group_field": "",
        }
        view = SimpleNamespace(params_valid=lambda _: params, get_object=lambda: self.group)
        for enabled in (True, False):
            with (
                patch("apps.log_unifyquery.handler.base.FeatureToggleObject.switch", return_value=enabled) as switch,
                patch.object(ClusteredLogQuery, "search", autospec=True, return_value={}) as search,
                patch.object(ClusteredLogQuery, "query_ts_reference", return_value={}) as histogram,
            ):
                SearchViewSet.search(view, request, index_set_id="10")
                AggsViewSet.date_histogram(view, request, index_set_id="10")
            switch.assert_any_call("retrieve_partial_es_results", biz_id=2)
            handler = search.call_args.args[0]
            self.assertIs(handler.allow_partial_es_results, enabled)
            self.assertEqual(handler.time_field, "dtEventTimeStamp")
            payload = histogram.call_args.args[0]
            self.assertIs(payload.get("allow_partial_es_results", False), enabled)
            self.assertEqual(payload["query_list"][0]["function"][0]["method"], "count")
            for query in (handler.base_dict["query_list"][0], payload["query_list"][0]):
                self.assertEqual(query["field_name"], "dtEventTimeStamp")
                self.assertEqual(query["table_id"], "bklog_index_set_10_clustered")
                self.assertEqual(query["conditions"]["field_list"][0]["field_name"], "signature")

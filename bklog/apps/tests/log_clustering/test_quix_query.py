import copy
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache.backends.locmem import LocMemCache
from django.test import TestCase
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.log_clustering.handlers.clustering_monitor import ClusteringMonitorHandler
from apps.log_clustering.handlers.pattern import PatternHandler
from apps.log_clustering.handlers.quix.config import pattern_full_lookup_enabled
from apps.log_clustering.handlers.quix.query import (
    ClusteringPreviewQuery,
    QuixPatternHandler,
    apply_query_scope,
    result_query,
)
from apps.log_clustering.models import (
    ClusteringConfig,
    ClusteringRemark,
    LogClusteringOperation,
    LogClusteringRuntime,
)
from apps.log_search.models import LogIndexSet, Scenario
from apps.log_search.views.search_views import SearchViewSet
from apps.log_clustering.views.clustering_config_views import ClusteringConfigViewSet
from apps.log_clustering.views.pattern_views import PatternViewSet
from apps.tests.log_clustering.test_pattern_search import PARAMS

MODULE = "apps.log_clustering.handlers.quix.query"


class TestQuixPatternQuery(TestCase):
    def setUp(self):
        self.index = LogIndexSet.objects.create(index_set_id=42, space_uid="bkcc__2", scenario_id=Scenario.LOG)
        self.runtime = SimpleNamespace(
            index_set_id=42,
            table_id="2_bklog.source",
            bk_tenant_id="system",
            active_config={"distance_threshold": "0.5", "input_mapping": {"log": "message"}},
            pending_config={"distance_threshold": "0.7"},
        )
        self.params = {
            **copy.deepcopy(PARAMS),
            "bk_biz_id": 2,
            "sort_list": [["dtEventTimeStamp", "desc"]],
            "owner_config": "all",
            "group_by": ["host"],
            "addition": [{"field": "__dist_05", "operator": "is not", "value": ""}],
        }
        ClusteringConfig.objects.create(
            index_set_id=42,
            bk_biz_id=2,
            min_members=1,
            max_dist_list="0.5",
            predefined_varibles="",
            delimeter="",
            max_log_length=1000,
        )
        self.handler = QuixPatternHandler(self.runtime, self.params)
        self.policy_cache = self.start_patch(MODULE + ".cache", new=LocMemCache(self.id(), {}))
        self.addCleanup(self.policy_cache.clear)
        self.start_patch(
            "apps.log_unifyquery.handler.mapping.UnifyQueryMappingHandler.get_all_fields_by_index_id",
            return_value=([], []),
        )
        self.start_patch(
            "apps.log_search.models.LogIndexSet.get_indexes", return_value=[{"result_table_id": "2_bklog.source"}]
        )

    def test_creation_preview_reads_source_and_preserves_rule_connectors(self):
        view = ClusteringConfigViewSet()
        view.params_valid = lambda _: {
            "start_time": self.params["start_time"],
            "end_time": self.params["end_time"],
            "addition": [
                {"field": "level", "operator": "=", "value": ["error"]},
                {"field": "message", "operator": "starts_with", "value": ["timeout"], "condition": "OR"},
            ],
        }
        request = SimpleNamespace(data={"bk_biz_id": 2}, query_params={})
        with (
            patch.object(ClusteringPreviewQuery, "search", return_value={"list": []}) as search,
            patch.object(ClusteringPreviewQuery, "date_histogram", autospec=True, return_value={"aggs": {}}) as trend,
        ):
            response = view.preview_access(request, index_set_id=42)
        search.assert_called_once_with(search_type="")
        query = trend.call_args.args[0]
        self.assertEqual(query.index_set_ids, [42])
        conditions = query.base_dict["query_list"][0]["conditions"]
        self.assertEqual(conditions["condition_list"], ["or"])
        self.assertEqual([f["op"] for f in conditions["field_list"]], ["eq", "req"])
        self.assertEqual(conditions["field_list"][1]["field_name"], "message")
        self.assertEqual(response.data, {"list": [], "aggs": {}})

    def test_preview_prefix_suffix_use_selected_field(self):
        query = object.__new__(ClusteringPreviewQuery)
        ops = ["starts_with", "not_starts_with", "ends_with", "not_ends_with"]
        query.search_params = {
            "addition": [{"field": "log", "operator": op, "value": ["a.*%_!", "z"], "condition": "or"} for op in ops]
        }
        conditions = query._transform_additions({})
        self.assertEqual(conditions["condition_list"], ["or", "or", "or"])
        fields = conditions["field_list"]
        self.assertEqual([item["op"] for item in fields], ["req", "nreq", "req", "nreq"])
        self.assertTrue(all(item["field_name"] == "log" for item in fields))
        prefix, suffix = [r"^a\.\*%_!", "^z"], [r"a\.\*%_!$", "z$"]
        self.assertEqual([item["value"] for item in fields], [prefix, prefix, suffix, suffix])

    def start_patch(self, target, **kwargs):
        p = patch(target, **kwargs)
        obj = p.start()
        self.addCleanup(p.stop)
        return obj

    def test_page_counts_from_clustered_and_templates_from_pattern(self):
        self._check_page_counts()

    def test_append_page_reads_system_signature_and_preserves_user_fields(self):
        self.runtime.active_config["result_mode"] = "append"
        self._check_page_counts()

    def _check_page_counts(self):
        # 保留真实条件组装、响应解析和备注继承，只替换外部传输。
        self.start_patch("apps.log_clustering.handlers.pattern.PatternHandler._get_new_class", return_value=set())

        def run(tasks):
            for task in tasks.task_list:
                task.run(return_exception=True)
            for value in tasks.results.values():
                if isinstance(value, Exception):
                    raise value
            return tasks.results

        self.start_patch(MODULE + ".QuixPatternHandler._run_multi_execute", side_effect=run)
        query = self.start_patch(
            "apps.log_unifyquery.handler.base.UnifyQueryApi.query_ts_reference",
            return_value={
                "series": [
                    {"group_keys": ["host", "signature"], "group_values": ["node", "b"], "values": [[0, 2]]},
                    {"group_keys": ["host", "signature"], "group_values": ["node", "a"], "values": [[0, 3]]},
                ]
            },
        )
        self.start_patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle", return_value=None)
        ClusteringRemark.objects.create(bk_biz_id=2, signature="a", group_hash="", owners=["operator"])
        self.handler._include_origin_log = True
        raw = self.start_patch(
            "apps.log_unifyquery.handler.base.UnifyQueryApi.query_ts_raw",
            side_effect=[
                {"list": [{"signature": "a", "pattern": " error $NUMBER at $PATH"}]},
                {"list": [{"log_signature": "business", "signature": "a", "message": "sample log", "host": "node"}]},
            ],
        )
        rows = self.handler.pattern_search()
        self.assertEqual([r["origin_log"] for r in rows], ["sample log", ""])
        self.assertEqual(raw.call_count, 2)
        self.assertEqual(raw.call_args.args[0]["query_list"][0]["collapse"], {"field": "signature"})
        self.assertEqual(
            [(row["signature"], row["count"], row["pattern"], row["group"]) for row in rows],
            [("a", 3, " error #NUMBER# at #PATH#", ["node"]), ("b", 2, "", ["node"])],
        )
        self.assertEqual([p["name"] for p in rows[0]["placeholders"]], ["NUMBER", "PATH"])
        self.assertEqual(rows[0]["owners"], ["operator"])
        args = query.call_args.args[0]
        # 签名聚合不带文档排序，避免开启前的旧索引缺签名字段 mapping 时报错。
        self.assertEqual(args["order_by"], [])
        q = args["query_list"][0]
        self.assertEqual(q["table_id"], "bklog_index_set_42_clustered")
        self.assertEqual(q["function"][0]["dimensions"], ["signature", "host"])
        threshold_filter = {"field_name": "log_cluster_distance_threshold", "op": "eq", "value": ["0.5"]}
        self.assertNotIn(threshold_filter, q["conditions"]["field_list"])
        template_call = raw.call_args_list[0]
        self.assertEqual(template_call.kwargs["bk_tenant_id"], "system")
        template_request = template_call.args[0]
        self.assertEqual(template_request["bk_biz_id"], 2)
        template = template_request["query_list"][0]
        self.assertEqual(template["table_id"], "bklog_index_set_42_pattern")
        conditions = {f["field_name"]: set(f["value"]) for f in template["conditions"]["field_list"]}
        expected = {"signature": {"a", "b"}, "index_set_id": {"42"}}
        self.assertEqual(conditions, expected)
        self.assertEqual(template["conditions"]["condition_list"], ["and"])

    def _success_enable(self, created_at):
        operation = LogClusteringOperation.objects.create(
            operation_id=uuid.uuid4().hex,
            index_set_id=42,
            operation_type="enable",
            status="success",
        )
        LogClusteringOperation.objects.filter(pk=operation.pk).update(created_at=created_at)
        return operation

    def test_reaccess_limits_pattern_window_to_latest_enable(self):
        self._success_enable(datetime(2024, 7, 1, tzinfo=timezone.utc))
        self._success_enable(datetime(2024, 7, 8, tzinfo=timezone.utc))
        self.start_patch(MODULE + ".get_local_param", return_value="UTC")
        query = self.start_patch(MODULE + ".result_query")
        query.return_value.query_pattern.return_value = []
        window = {
            "start_time": "2024-07-04 14:21:32",
            "end_time": "2024-07-11 14:21:32",
            "time_range": "customized",
            "bk_biz_id": 2,
        }

        self.handler._get_pattern_aggs_result(42, window)

        limited = query.call_args.args[2]
        self.assertEqual(limited["start_time"], "2024-07-08 00:00:00")
        self.assertEqual(limited["end_time"], "2024-07-11 14:21:32")
        self.assertEqual(window["start_time"], "2024-07-04 14:21:32")

    def test_pattern_window_before_reaccess_is_empty(self):
        self._success_enable(datetime(2024, 7, 1, tzinfo=timezone.utc))
        self._success_enable(datetime(2024, 7, 8, tzinfo=timezone.utc))
        self.start_patch(MODULE + ".get_local_param", return_value="UTC")
        query = self.start_patch(MODULE + ".result_query")

        rows = self.handler._get_pattern_aggs_result(
            42,
            {
                "start_time": "2024-07-01 00:00:00",
                "end_time": "2024-07-02 00:00:00",
                "time_range": "customized",
            },
        )

        self.assertEqual(rows, [])
        query.assert_not_called()

    def test_first_enable_does_not_hide_earlier_window_or_shared_remarks(self):
        self._success_enable(datetime(2024, 7, 8, tzinfo=timezone.utc))
        self.start_patch(MODULE + ".get_local_param", return_value="UTC")
        query = self.start_patch(MODULE + ".result_query")
        query.return_value.query_pattern.return_value = []

        self.handler._get_pattern_aggs_result(
            42,
            {
                "start_time": "2024-07-04 14:21:32",
                "end_time": "2024-07-11 14:21:32",
                "time_range": "customized",
            },
        )

        self.assertEqual(query.call_args.args[2]["start_time"], "2024-07-04 14:21:32")

    def test_reaccess_hides_remarks_created_before_latest_enable(self):
        self._success_enable(datetime(2024, 7, 1, tzinfo=timezone.utc))
        opened_at = datetime(2024, 7, 8, tzinfo=timezone.utc)
        self._success_enable(opened_at)
        self.start_patch("apps.log_clustering.handlers.pattern.PatternHandler._get_new_class", return_value=set())
        self.start_patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle", return_value=None)

        def run(tasks):
            for task in tasks.task_list:
                task.run(return_exception=True)
            for value in tasks.results.values():
                if isinstance(value, Exception):
                    raise value
            return tasks.results

        self.start_patch(MODULE + ".QuixPatternHandler._run_multi_execute", side_effect=run)
        self.start_patch(
            "apps.log_unifyquery.handler.base.UnifyQueryApi.query_ts_reference",
            return_value={
                "series": [
                    {"group_keys": ["host", "signature"], "group_values": ["node", "a"], "values": [[0, 3]]},
                ]
            },
        )
        self.start_patch(
            MODULE + ".UnifyQueryApi.query_ts_raw",
            return_value={"list": [{"signature": "a", "pattern": " error $NUMBER"}]},
        )
        old = ClusteringRemark.objects.create(bk_biz_id=2, signature="a", group_hash="", owners=["old-owner"])
        ClusteringRemark.objects.filter(pk=old.pk).update(created_at=datetime(2024, 7, 2, tzinfo=timezone.utc))
        new = ClusteringRemark.objects.create(bk_biz_id=2, signature="a", group_hash="", owners=["new-owner"])
        ClusteringRemark.objects.filter(pk=new.pk).update(created_at=opened_at)

        rows = self.handler.pattern_search()

        self.assertEqual(rows[0]["owners"], ["new-owner"])

    def _create_runtime(self):
        LogClusteringRuntime.objects.create(
            index_set_id=42,
            bk_biz_id=2,
            collector_config_id=1,
            bk_data_id=1,
            table_id="synthetic",
            phase="running",
            active_config=self.runtime.active_config,
        )

    def test_reenabled_strategy_and_owner_use_the_visible_remark(self):
        self._create_runtime()
        first = datetime(2024, 7, 1, tzinfo=timezone.utc)
        self._success_enable(first)
        params = {"groups": {"host": "x"}, "signature": "s", "origin_pattern": ""}
        old = ClusteringRemark.objects.create(
            **params,
            bk_biz_id=2,
            group_hash=ClusteringRemark.convert_groups_to_groups_hash(params["groups"]),
            owners=["old"],
            strategy_id=3,
            strategy_enabled=True,
        )
        ClusteringRemark.objects.filter(pk=old.pk).update(created_at=first)
        self._success_enable(first + timedelta(days=1))
        self.start_patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle", return_value=None)
        handler = PatternHandler(42, {})
        created = handler.set_clustering_remark({**params, "remark": "current"})
        handler.set_clustering_owner({**params, "owners": ["new"]})
        monitor = ClusteringMonitorHandler.__new__(ClusteringMonitorHandler)
        monitor.index_set_id, monitor.bk_biz_id = 42, 2
        monitor.clustering_config, monitor.conf, monitor.index_set = handler._clustering_config, {}, self.index
        with (
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as api,
            patch(
                "apps.log_clustering.handlers.clustering_monitor.MonitorUtils.save_notice_group", return_value={"id": 4}
            ) as create_group,
        ):
            api.search_user_groups.return_value = []
            api.save_alarm_strategy_v3.return_value = {"id": 5}
            monitor.save_pattern_strategy("synthetic", {**params, "strategy_enabled": True})
            api.search_alarm_strategy_v3.assert_not_called()
            self.assertEqual(create_group.call_args.kwargs["notice_receiver"], [{"type": "user", "id": "new"}])
            current = ClusteringRemark.objects.get(pk=created["id"])
            self.assertEqual((current.strategy_id, current.notice_group_id, current.strategy_enabled), (5, 4, True))
            api.search_alarm_strategy_v3.return_value = {"strategy_config_list": [{"id": 5}]}
            api.search_user_groups.return_value = [{"id": 4}]
            monitor.save_pattern_strategy("synthetic", {**params, "strategy_enabled": False})
        old.refresh_from_db()
        current.refresh_from_db()
        self.assertEqual((old.owners, old.strategy_id, old.strategy_enabled), (["old"], 3, True))
        self.assertFalse(current.strategy_enabled)
        self.assertEqual(current.remark, created["remark"])

    def test_remark_writes_follow_latest_successful_enable(self):
        self._create_runtime()
        self.start_patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle", return_value=None)
        self.start_patch("apps.log_clustering.handlers.pattern.get_request_username", return_value="author")
        self.start_patch(MODULE + ".QuixPatternHandler._signature_patterns", return_value=[])
        groups = {"host": "x|y"}
        self.start_patch(
            MODULE + ".QuixPatternHandler._multi_query",
            return_value={"pattern_aggs": [{"key": "s", "doc_count": 1, "group_values": ["x|y"]}]},
        )

        def write(method, **kwargs):
            params = {"groups": groups, "signature": "s", "bk_biz_id": 2, **kwargs}
            return PatternHandler(42, {}).set_clustering_remark(params, method)

        def read():
            row = QuixPatternHandler(self.runtime, self.params).pattern_search()[0]
            self.assertEqual(row["groups"], groups)
            return row["remark"]

        first = datetime(2024, 7, 1, tzinfo=timezone.utc)
        cutoff = datetime(2024, 7, 8, tzinfo=timezone.utc)
        self._success_enable(first)
        old = write("create", remark="old")
        ancestor = write("create", remark="parent", groups={})
        ClusteringRemark.objects.filter(pk__in=[old["id"], ancestor["id"]]).update(created_at=first)
        self.assertEqual(read(), old["remark"])
        self._success_enable(cutoff)
        self.assertEqual(read(), [])
        timestamp = old["affected_remark"]["create_time"]
        for method in ("update", "delete"):
            result = write(method, create_time=timestamp, remark="old", old_remark="old", new_remark="edited")
            self.assertEqual(result, {"changed": False, "signature": "s", "groups": groups, "remark": []})

        created = write("create", remark="new")
        self.assertNotEqual(created["id"], old["id"])
        self.assertGreaterEqual(created["created_at"], cutoff)
        self.assertEqual(created["remark"], [created["affected_remark"]])
        self.assertEqual(read(), created["remark"])
        edited = write(
            "update", create_time=created["affected_remark"]["create_time"], old_remark="new", new_remark="edited"
        )
        self.assertEqual(read(), [edited["affected_remark"]])
        deleted = write("delete", create_time=edited["affected_remark"]["create_time"], remark="edited")
        self.assertTrue(deleted["changed"])
        self.assertEqual(read(), [])
        self.assertEqual(ClusteringRemark.objects.get(pk=old["id"]).remark, old["remark"])
        self.assertEqual(ClusteringRemark.objects.get(pk=ancestor["id"]).remark, ancestor["remark"])

        # 同一业务下另一个分组仅有隐藏的精确记录时，物化必须复制本次开启后的父级。
        other = {"host": ""}
        hidden = ClusteringRemark.objects.create(
            bk_biz_id=2,
            signature="s",
            groups=other,
            group_hash=ClusteringRemark.convert_groups_to_groups_hash(other),
            remark=old["remark"],
        )
        ClusteringRemark.objects.filter(pk=hidden.pk).update(created_at=first)
        visible_parent = write("create", groups={}, remark="visible")["affected_remark"]
        materialized = write("create", groups=other, remark="child")
        self.assertNotEqual(materialized["id"], hidden.pk)
        self.assertEqual(materialized["remark"], [visible_parent, materialized["affected_remark"]])

    def test_historical_page_template_window_includes_later_refresh(self):
        self.start_patch(MODULE + ".get_local_param", return_value="Asia/Shanghai")
        now = datetime(2026, 11, 2, 4, tzinfo=timezone.utc)
        self.start_patch(MODULE + ".timezone.now", return_value=now)
        raw = self.start_patch(MODULE + ".UnifyQueryApi.query_ts_raw", return_value={"list": []})
        self.params.update(start_time="2026-11-01 10:00:00", end_time="2026-11-01 11:00:00")
        self.handler._signature_patterns(["a"])
        payload = raw.call_args.args[0]
        expected_start = datetime(2026, 10, 31, 2, tzinfo=timezone.utc)
        self.assertEqual(payload["start_time"], str(int(expected_start.timestamp() * 1000)))
        self.assertEqual(payload["end_time"], str(int((now + timedelta(hours=1)).timestamp() * 1000)))

    def test_pattern_full_lookup_is_opt_in(self):
        config = {}
        toggle = self.start_patch(
            "apps.log_clustering.handlers.quix.config.FeatureToggleObject.toggle",
            return_value=SimpleNamespace(feature_config={"bkbase_quix": config}),
        )
        self.assertFalse(pattern_full_lookup_enabled(42))
        config["pattern_full_lookup"] = [42]
        self.assertTrue(pattern_full_lookup_enabled(42))
        self.assertFalse(pattern_full_lookup_enabled(43))
        config["pattern_full_lookup"] = True
        self.assertTrue(pattern_full_lookup_enabled(43))
        toggle.return_value = None
        self.assertFalse(pattern_full_lookup_enabled(42))

    def test_disabled_lookup_skips_cache_and_metadata(self):
        self.start_patch(MODULE + ".pattern_full_lookup_enabled", return_value=False)
        self.start_patch(MODULE + ".get_local_param", return_value="Asia/Shanghai")
        storage = self.start_patch(MODULE + ".TransferApi.get_result_table_storage")
        with patch.object(self.policy_cache, "get") as read:
            self.handler._pattern_lookup_start()
        read.assert_not_called()
        storage.assert_not_called()

    def test_pattern_policy_expires_without_freezing_the_lookup_window(self):
        self.start_patch(MODULE + ".pattern_full_lookup_enabled", return_value=True)
        table = "2_bklog.index_set_42_pattern"
        config = {"retention": 7, "warm_phase_days": 0, "extra": "unused"}
        storage = self.start_patch(
            MODULE + ".TransferApi.get_result_table_storage", return_value={table: {"storage_config": config}}
        )
        now = datetime(2026, 1, 12, tzinfo=timezone.utc)
        clock = self.start_patch(MODULE + ".timezone.now", return_value=now)
        with patch("time.time", return_value=now.timestamp()) as seconds:
            with patch.object(self.policy_cache, "set", wraps=self.policy_cache.set) as write:
                self.assertEqual(self.handler._pattern_lookup_start().datetime, now - timedelta(days=7))
                write.assert_called_once()
                self.assertEqual(write.call_args.args[1], (7, 0))
            config["retention"] = 14
            seconds.return_value += 299
            clock.return_value = now + timedelta(seconds=299)
            self.assertEqual(self.handler._pattern_lookup_start().datetime, clock.return_value - timedelta(days=7))
            storage.assert_called_once()
            seconds.return_value += 1
            clock.return_value += timedelta(seconds=1)
            self.assertEqual(self.handler._pattern_lookup_start().datetime, clock.return_value - timedelta(days=14))
        self.assertEqual(storage.call_count, 2)

    def test_pattern_policy_is_scoped_to_tenant_and_table(self):
        self.start_patch(MODULE + ".pattern_full_lookup_enabled", return_value=True)
        config = {"storage_config": {"retention": 7, "warm_phase_days": 0}}
        storage = self.start_patch(
            MODULE + ".TransferApi.get_result_table_storage",
            return_value={"2_bklog.index_set_42_pattern": config, "other.index_set_42_pattern": config},
        )
        self.handler._pattern_lookup_start()
        self.runtime.bk_tenant_id = "other"
        self.handler._pattern_lookup_start()
        self.runtime.table_id = "other.source"
        self.handler._pattern_lookup_start()
        self.handler._pattern_lookup_start()
        self.assertEqual(storage.call_count, 3)

    def test_invalid_pattern_policy_is_not_cached(self):
        self.start_patch(MODULE + ".pattern_full_lookup_enabled", return_value=True)
        self.start_patch(MODULE + ".get_local_param", return_value="Asia/Shanghai")
        self.params.update(start_time="2026-01-11 08:00:00", end_time="2026-01-11 09:00:00")
        now = datetime(2026, 1, 12, tzinfo=timezone.utc)
        self.start_patch(MODULE + ".timezone.now", return_value=now)
        config = {"retention": 0, "warm_phase_days": 0}
        storage = self.start_patch(
            MODULE + ".TransferApi.get_result_table_storage",
            return_value={"2_bklog.index_set_42_pattern": {"storage_config": config}},
        )
        self.assertEqual(self.handler._pattern_lookup_start().datetime, now - timedelta(days=2))
        config["retention"] = 7
        self.assertEqual(self.handler._pattern_lookup_start().datetime, now - timedelta(days=7))
        self.assertEqual(storage.call_count, 2)

    def test_pattern_cache_failure_preserves_metadata_result(self):
        self.start_patch(MODULE + ".pattern_full_lookup_enabled", return_value=True)
        now = datetime(2026, 1, 12, tzinfo=timezone.utc)
        self.start_patch(MODULE + ".timezone.now", return_value=now)
        storage = self.start_patch(
            MODULE + ".TransferApi.get_result_table_storage",
            return_value={"2_bklog.index_set_42_pattern": {"storage_config": {"retention": 7, "warm_phase_days": 0}}},
        )
        for method in ("get", "set"):
            self.policy_cache.clear()
            with self.subTest(method=method), patch.object(self.policy_cache, method, side_effect=ConnectionError):
                self.assertEqual(self.handler._pattern_lookup_start().datetime, now - timedelta(days=7))
        self.assertEqual(storage.call_count, 2)

    def test_hot_lookup_uses_actual_retention_and_refreshes_each_batch(self):
        self.start_patch(MODULE + ".pattern_full_lookup_enabled", return_value=True)
        table = "2_bklog.index_set_42_pattern"
        storage = self.start_patch(
            MODULE + ".TransferApi.get_result_table_storage",
            return_value={table: {"storage_config": {"retention": 7, "warm_phase_days": 0}}},
        )
        now = datetime(2026, 1, 12, 23, 59, 55, tzinfo=timezone.utc)
        self.start_patch(MODULE + ".timezone.now", side_effect=[now, now, now + timedelta(seconds=9)])
        raw = self.start_patch(MODULE + ".UnifyQueryApi.query_ts_raw", return_value={"list": []})
        self.handler._signature_patterns([str(i) for i in range(501)])
        storage.assert_called_once_with(
            {"result_table_list": table, "storage_type": "elasticsearch"}, bk_tenant_id="system", timeout=3
        )
        first, second = [call.args[0] for call in raw.call_args_list]
        self.assertEqual(int(first["start_time"]), int((now - timedelta(days=7)).timestamp() * 1000))
        expected_end = datetime(2026, 1, 13, 0, 59, 55, tzinfo=timezone.utc)
        self.assertEqual(int(first["end_time"]), int(expected_end.timestamp() * 1000))
        self.assertEqual(int(second["end_time"]) - int(first["end_time"]), 9000)
        self.assertEqual(second["limit"], 1)
        self.assertEqual(first["order_by"], ["-dtEventTimeStamp"])
        self.assertEqual(first["query_list"][0]["collapse"], {"field": "signature"})

    def test_storage_timeout_falls_back_to_page_window(self):
        self.start_patch(MODULE + ".pattern_full_lookup_enabled", return_value=True)
        self.start_patch(MODULE + ".get_local_param", return_value="Asia/Shanghai")
        storage = self.start_patch(MODULE + ".TransferApi.get_result_table_storage", side_effect=TimeoutError)
        self.params.update(start_time="2026-01-11 08:00:00", end_time="2026-01-11 09:00:00")
        raw = self.start_patch(
            MODULE + ".UnifyQueryApi.query_ts_raw", return_value={"list": [{"signature": "a", "pattern": "A"}]}
        )

        rows = self.handler._signature_patterns(["a"])

        expected_start = datetime(2026, 1, 10, tzinfo=timezone.utc)
        self.assertEqual(int(raw.call_args.args[0]["start_time"]), int(expected_start.timestamp() * 1000))
        self.assertEqual(rows[0]["pattern"], "A")
        self.handler._pattern_lookup_start()
        self.assertEqual(storage.call_count, 2)

    def test_hot_lookup_respects_reaccess_and_falls_back_if_warm(self):
        self.start_patch(MODULE + ".pattern_full_lookup_enabled", return_value=True)
        self.start_patch(MODULE + ".get_local_param", return_value="Asia/Shanghai")
        config = {"retention": 30, "warm_phase_days": 0}
        self.start_patch(
            MODULE + ".TransferApi.get_result_table_storage",
            return_value={"2_bklog.index_set_42_pattern": {"storage_config": config}},
        )
        now = datetime(2026, 1, 12, tzinfo=timezone.utc)
        self.start_patch(MODULE + ".timezone.now", return_value=now)
        cutoff = now - timedelta(days=7)
        self.handler.remark_created_after = cutoff
        raw = self.start_patch(MODULE + ".UnifyQueryApi.query_ts_raw", return_value={"list": []})
        self.params.update(start_time="2026-01-11 08:00:00", end_time="2026-01-11 09:00:00")
        self.handler._signature_patterns(["a"])
        self.assertEqual(int(raw.call_args.args[0]["start_time"]), int(cutoff.timestamp() * 1000))
        self.policy_cache.clear()
        config["warm_phase_days"] = 2
        self.handler._signature_patterns(["a"])
        self.assertEqual(int(raw.call_args.args[0]["start_time"]), int((now - timedelta(days=2)).timestamp() * 1000))

    def test_historical_clusters_duplicate_signature_does_not_hide_other_pattern(self):
        raw = self.start_patch(
            MODULE + ".UnifyQueryApi.query_ts_raw",
            side_effect=[
                {
                    "list": [
                        {"signature": "a", "pattern": "A", "dtEventTimeStamp": 2},
                        {"signature": "a", "pattern": "old", "dtEventTimeStamp": 1},
                    ]
                },
                {"list": [{"signature": "b", "pattern": "B"}]},
            ],
        )
        rows = self.handler._signature_patterns(["a", "b"])
        self.assertEqual({r["signature"]: r["pattern"] for r in rows}, {"a": "A", "b": "B"})
        self.assertEqual(raw.call_count, 2)
        retry = raw.call_args.args[0]
        self.assertEqual(retry["limit"], 1)
        self.assertEqual(retry["query_list"][0]["conditions"]["field_list"][-1]["value"], ["b"])

    def test_page_deduplicates_patterns_across_rollover_and_recovers_missing_signature(self):
        self.start_patch(
            MODULE + ".QuixPatternHandler._multi_query",
            return_value={"pattern_aggs": [{"key": "a", "doc_count": 3}, {"key": "b", "doc_count": 2}]},
        )
        self.start_patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle", return_value=None)
        # 轮转前后的两个索引各返回一条 a，第一批的两个名额都被占满。
        raw = self.start_patch(
            MODULE + ".UnifyQueryApi.query_ts_raw",
            side_effect=[
                {"list": [{"signature": "a", "pattern": "A"}, {"signature": "a", "pattern": "A"}]},
                {"list": [{"signature": "b", "pattern": "B"}]},
            ],
        )

        rows = self.handler.pattern_search()

        self.assertCountEqual(
            [(row["signature"], row["pattern"], row["count"]) for row in rows],
            [("a", "A", 3), ("b", "B", 2)],
        )
        first, retry = [call.args[0] for call in raw.call_args_list]
        for request, signatures in [(first, ["a", "b"]), (retry, ["b"])]:
            query = request["query_list"][0]
            self.assertEqual(query["table_id"], "bklog_index_set_42_pattern")
            self.assertEqual(request["limit"], len(signatures))
            fields = {f["field_name"]: f["value"] for f in query["conditions"]["field_list"]}
            self.assertCountEqual(fields["signature"], signatures)

    def test_missing_pattern_after_duplicate_hits_finishes_without_more_retries(self):
        raw = self.start_patch(
            MODULE + ".UnifyQueryApi.query_ts_raw",
            side_effect=[
                {"list": [{"signature": "a", "pattern": "A"}, {"signature": "a", "pattern": "A"}]},
                {"list": []},
            ],
        )
        self.assertEqual(len(self.handler._signature_patterns(["a", "b"])), 1)
        self.assertEqual(raw.call_count, 2)

    def test_drilldown_keeps_time_group_and_effective_level(self):
        params = {
            **self.params,
            "addition": [
                {"field": "host", "operator": "is", "value": ["node"]},
                {"field": "__dist_05", "operator": "is", "value": ["a"]},
            ],
        }
        query = result_query(42, self.runtime.active_config, params).base_dict
        self.assertLess(int(query["start_time"]), int(query["end_time"]))
        fields = query["query_list"][0]["conditions"]["field_list"]
        self.assertEqual(
            [(x["field_name"], x["value"]) for x in fields],
            [("host", ["node"]), ("signature", ["a"])],
        )
        self.assertEqual(query["query_list"][0]["table_id"], "bklog_index_set_42_clustered")
        self.assertEqual(params["addition"][-1]["field"], "__dist_05")
        params["addition"][-1]["field"] = "__dist_07"
        with self.assertRaises(ValidationError):
            result_query(42, self.runtime.active_config, params)
        self.assertEqual(QuixPatternHandler(self.runtime, {**self.params, "pattern_level": "07"}).pattern_search(), [])

    def test_adopted_sample_accepts_physical_signature(self):
        self.runtime.active_config.update(result_mode="append", clustered_rt="result", pattern_rt="templates")
        query = self.start_patch(MODULE + ".result_query").return_value
        query.base_dict = {"query_list": [{}]}
        query._deal_query_result.return_value = {"origin_log_list": [{"__log_signature": "a", "message": "text"}]}
        rows = [{"signature": "a", "group": []}]
        self.handler._fill_origin_logs(rows)
        self.assertEqual(rows[0]["origin_log"], "text")

    def test_adopted_results_share_clustered_label_and_keep_pattern_isolated(self):
        config = self.runtime.active_config
        config.update(result_mode="append", clustered_rt="result", pattern_rt="templates")
        query = result_query(42, config, self.params).base_dict
        self.assertEqual(query["query_list"][0]["table_id"], "bklog_index_set_42_clustered")
        raw = self.start_patch(MODULE + ".UnifyQueryApi.query_ts_raw", return_value={"list": []})
        policy = self.start_patch(MODULE + ".TransferApi.get_result_table_storage")
        self.handler._signature_patterns(["a"])
        self.assertEqual(raw.call_args.args[0]["query_list"][0]["table_id"], "bklog_index_set_42_v4_pattern")
        policy.assert_not_called()

    def test_append_drilldown_preserves_business_field_and_resolves_signature(self):
        config = {**self.runtime.active_config, "result_mode": "append"}
        for field in ("__dist_05", "signature", "__log_signature"):
            with self.subTest(field=field):
                params = {
                    **self.params,
                    "addition": [
                        {"field": "log_signature", "operator": "is", "value": ["business"]},
                        {"field": field, "operator": "is", "value": ["model"]},
                    ],
                }
                q = result_query(42, config, params).base_dict["query_list"][0]
                self.assertEqual(q["table_id"], "bklog_index_set_42_clustered")
                self.assertEqual(
                    [(f["field_name"], f["value"]) for f in q["conditions"]["field_list"]],
                    [("log_signature", ["business"]), ("signature", ["model"])],
                )

    def test_search_for_unprefixed_business_field_uses_regular_log_search(self):
        view = SimpleNamespace(
            params_valid=lambda _: {"addition": [{"field": "log_signature", "operator": "is", "value": ["app"]}]},
            get_object=lambda: self.index,
        )
        with (
            patch("apps.log_search.views.search_views.get_query_runtime") as runtime,
            patch("apps.log_search.views.search_views.UnifyQueryHandler") as search,
        ):
            search.return_value.search.return_value = {"list": []}
            SearchViewSet.search(view, SimpleNamespace(data={}, query_params={}), "42")
        runtime.assert_not_called()
        search.return_value.search.assert_called_once()

    def test_template_query_error_is_not_a_missing_template(self):
        raw = self.start_patch(MODULE + ".UnifyQueryApi.query_ts_raw", side_effect=RuntimeError("route unavailable"))
        self.assertEqual(self.handler._signature_patterns([]), [])
        raw.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "route unavailable"):
            self.handler._signature_patterns(["a"])

    def test_product_entry_points_use_effective_runtime_after_close(self):
        LogClusteringRuntime.objects.create(
            index_set_id=42,
            bk_biz_id=2,
            collector_config_id=1,
            bk_data_id=1,
            table_id="2_bklog.source",
            phase="stopped",
            active_config=self.runtime.active_config,
            pending_config=self.runtime.pending_config,
        )
        request = SimpleNamespace(data={}, query_params={})
        search_params = {
            **self.params,
            "begin": 0,
            "size": 1,
            "addition": [{"field": "__dist_05", "operator": "is", "value": ["a"]}],
        }
        raw = self.start_patch(
            "apps.log_unifyquery.handler.base.UnifyQueryApi.query_ts_raw",
            return_value={"list": [{"signature": "a", "message": "original"}], "total": 1},
        )
        self.start_patch("apps.log_unifyquery.handler.base.UnifyQueryHandler._analyze_field_length", return_value={})
        self.start_patch("apps.log_unifyquery.handler.base.UnifyQueryHandler._save_history")
        view = SimpleNamespace(params_valid=lambda serializer: search_params, get_object=lambda: self.index)
        response = SearchViewSet.search(view, request, "42")
        self.assertEqual(response.data["list"][0]["message"], "original")
        q = raw.call_args.args[0]["query_list"][0]
        self.assertEqual(q["table_id"], "bklog_index_set_42_clustered")
        self.assertEqual(
            [(f["field_name"], f["value"]) for f in q["conditions"]["field_list"]],
            [("signature", ["a"])],
        )
        page = SimpleNamespace(params_valid=lambda serializer: {**self.params, "pattern_level": "07"})
        self.assertEqual(PatternViewSet.search(page, request, "42").data, [])

    def test_cross_space_request_denied(self):
        self.index.is_platform_index = True
        with self.assertRaises(PermissionDenied):
            apply_query_scope(self.index, {"bk_biz_id": 3}, SimpleNamespace(data={}, query_params={}))

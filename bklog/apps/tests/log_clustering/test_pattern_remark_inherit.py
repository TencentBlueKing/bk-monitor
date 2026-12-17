import copy
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, local
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.db import connections
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from rest_framework.exceptions import PermissionDenied

from apps.exceptions import ApiRequestError, ApiResultError
from apps.feature_toggle.handlers.toggle import Toggle
from apps.log_clustering.constants import CLUSTERING_REMARK_GROUP_FALLBACK_BIZ_ID_BLACK_LIST
from apps.log_clustering.exceptions import ClusteringOwnersNotExistException
from apps.log_clustering.handlers.clustering_monitor import ClusteringMonitorHandler
from apps.log_clustering.handlers.pattern import PatternHandler
from apps.log_clustering.models import AiopsSignatureAndPattern, ClusteringConfig, ClusteringRemark
from apps.log_clustering.serializers import DeleteRemarkSerializer, SetRemarkSerializer, UpdateRemarkSerializer
from apps.log_unifyquery.handler.pattern import UnifyQueryPatternHandler
from bkm_space.middleware import ParamInjectMiddleware

INDEX_SET_ID = 123
BK_BIZ_ID = 2
SIGNATURE = "e4b60ecf"
GROUP_FIELDS = ["service_name", "func"]
CURRENT_GROUPS = {"service_name": "service_a", "func": "func_a"}

PARAMS = {
    "addition": [],
    "start_time": "2024-07-04 14:21:32",
    "end_time": "2024-07-11 14:21:32",
    "time_range": "customized",
    "keyword": "*",
    "size": 10000,
    "pattern_level": "05",
    "show_new_pattern": False,
    "year_on_year_hour": 0,
    "group_by": GROUP_FIELDS,
    "remark_config": "all",
    "owner_config": "all",
    "owners": [],
}

INHERITED_REMARK = {"username": "tester", "create_time": 1000, "remark": "inherited remark"}


def build_remark(groups, **kwargs):
    return ClusteringRemark.objects.create(
        bk_biz_id=BK_BIZ_ID,
        signature=kwargs.pop("signature", SIGNATURE),
        groups=groups,
        group_hash=ClusteringRemark.convert_groups_to_groups_hash(groups),
        **kwargs,
    )


class TestPatternRemarkSubsetInherit(TestCase):
    """展示端：备注分组维度是当前分组组合子集时可继承。"""

    def setUp(self) -> None:  # pylint: disable=invalid-name
        ClusteringConfig.objects.create(
            index_set_id=INDEX_SET_ID,
            min_members=100,
            max_dist_list="xxx",
            predefined_varibles="^hi",
            delimeter="x",
            max_log_length=1024,
            bk_biz_id=BK_BIZ_ID,
            model_id="model_1",
            group_fields=GROUP_FIELDS,
        )
        AiopsSignatureAndPattern.objects.create(model_id="model_1", signature=SIGNATURE, pattern="some pattern")

    def search(self, feature_config=None):
        with (
            patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle") as mock_toggle,
            patch.object(PatternHandler, "_multi_query") as mock_multi_query,
        ):
            mock_toggle.return_value = Toggle(feature_config=feature_config or {})
            mock_multi_query.return_value = {
                "pattern_aggs": [{"key": SIGNATURE, "doc_count": 34, "group": "service_a|func_a"}],
                "year_on_year_result": {},
                "new_class": set(),
            }
            return PatternHandler(INDEX_SET_ID, copy.deepcopy(PARAMS)).pattern_search()

    def test_inherits_remark_from_subset_group(self):
        build_remark({"service_name": "service_a"}, remark=[INHERITED_REMARK], owners=["admin"])

        result = self.search()

        self.assertEqual(result[0]["remark"], [INHERITED_REMARK])
        self.assertEqual(result[0]["owners"], ["admin"])

    def test_inherits_remark_from_empty_group(self):
        build_remark({}, remark=[INHERITED_REMARK])

        result = self.search()

        self.assertEqual(result[0]["remark"], [INHERITED_REMARK])

    def test_inherits_remark_only_when_source_has_no_owner(self):
        build_remark({"service_name": "service_a"}, remark=[INHERITED_REMARK], owners=[])

        result = self.search()

        self.assertEqual(result[0]["remark"], [INHERITED_REMARK])
        self.assertEqual(result[0]["owners"], [])

    def test_inherits_owner_only_when_source_has_no_remark(self):
        build_remark({"service_name": "service_a"}, remark=[], owners=["admin"])

        result = self.search()

        self.assertEqual(result[0]["remark"], [])
        self.assertEqual(result[0]["owners"], ["admin"])

    def test_inherits_remark_and_owner_from_different_ancestors(self):
        # 业务常把默认负责人挂在空维、把备注写在中间层，绑定成同一条会丢掉其中一半
        build_remark({}, remark=[INHERITED_REMARK], owners=[])
        build_remark({"service_name": "service_a"}, remark=[], owners=["admin"])

        result = self.search()

        self.assertEqual(result[0]["remark"], [INHERITED_REMARK])
        self.assertEqual(result[0]["owners"], ["admin"])

    def test_inherits_owner_from_empty_group_while_remark_comes_from_deeper(self):
        build_remark({}, remark=[], owners=["admin"])
        build_remark({"service_name": "service_a"}, remark=[INHERITED_REMARK], owners=[])

        result = self.search()

        self.assertEqual(result[0]["remark"], [INHERITED_REMARK])
        self.assertEqual(result[0]["owners"], ["admin"])

    def test_each_field_picks_its_own_deepest_ancestor(self):
        build_remark({}, remark=[{**INHERITED_REMARK, "remark": "empty group"}], owners=["biz_owner"])
        build_remark({"service_name": "service_a"}, remark=[{**INHERITED_REMARK, "remark": "one dimension"}], owners=[])

        result = self.search()

        self.assertEqual(result[0]["remark"][0]["remark"], "one dimension")
        self.assertEqual(result[0]["owners"], ["biz_owner"])

    def test_exact_owner_only_record_stops_inheriting_parent_remark(self):
        # 精确记录整条胜出，否则用户在该行删光备注后祖先备注会重新冒出来
        build_remark({"service_name": "service_a"}, remark=[INHERITED_REMARK], owners=[])
        build_remark(CURRENT_GROUPS, remark=[], owners=["admin"])

        result = self.search()

        self.assertEqual(result[0]["remark"], [])
        self.assertEqual(result[0]["owners"], ["admin"])

    def test_exact_remark_only_record_stops_inheriting_parent_owner(self):
        build_remark({}, remark=[], owners=["biz_owner"])
        build_remark(CURRENT_GROUPS, remark=[INHERITED_REMARK], owners=[])

        result = self.search()

        self.assertEqual(result[0]["remark"], [INHERITED_REMARK])
        self.assertEqual(result[0]["owners"], [])

    def test_empty_exact_record_still_blocks_inheritance(self):
        # 删光备注后精确记录会变成空记录，不认它的话祖先内容会重新冒出来，删除等于白删
        build_remark({"service_name": "service_a"}, remark=[INHERITED_REMARK], owners=["admin"])
        build_remark(CURRENT_GROUPS, remark=[], owners=[])

        result = self.search()

        self.assertEqual(result[0]["remark"], [])
        self.assertEqual(result[0]["owners"], [])

    def test_skips_remark_when_shared_dimension_value_differs(self):
        build_remark({"service_name": "service_b"}, remark=[INHERITED_REMARK])

        result = self.search()

        self.assertEqual(result[0]["remark"], [])

    def test_skips_remark_when_group_is_not_subset(self):
        build_remark({"service_name": "service_a", "module": "module_a"}, remark=[INHERITED_REMARK])

        result = self.search()

        self.assertEqual(result[0]["remark"], [])

    def test_prefers_candidate_with_more_matched_dimensions(self):
        build_remark({}, remark=[{**INHERITED_REMARK, "remark": "empty group"}])
        build_remark({"service_name": "service_a"}, remark=[{**INHERITED_REMARK, "remark": "one dimension"}])
        build_remark(CURRENT_GROUPS, remark=[{**INHERITED_REMARK, "remark": "exact"}])

        result = self.search()

        self.assertEqual(result[0]["remark"][0]["remark"], "exact")

    def test_breaks_same_length_tie_by_group_fields_order(self):
        build_remark({"func": "func_a"}, remark=[{**INHERITED_REMARK, "remark": "by func"}])
        build_remark({"service_name": "service_a"}, remark=[{**INHERITED_REMARK, "remark": "by service_name"}])

        result = self.search()

        self.assertEqual(result[0]["remark"][0]["remark"], "by service_name")

    def test_does_not_inherit_for_black_list_biz(self):
        build_remark({"service_name": "service_a"}, remark=[INHERITED_REMARK], owners=["admin"])

        result = self.search(feature_config={CLUSTERING_REMARK_GROUP_FALLBACK_BIZ_ID_BLACK_LIST: [BK_BIZ_ID]})

        self.assertEqual(result[0]["remark"], [])
        self.assertEqual(result[0]["owners"], [])

    def test_does_not_inherit_strategy_binding(self):
        build_remark(
            {"service_name": "service_a"},
            remark=[INHERITED_REMARK],
            owners=["admin"],
            strategy_id=7,
            strategy_enabled=True,
        )

        result = self.search()

        # 备注可继承，但策略属于父维度：子维度行展示成已启用会得到一个停不掉的开关
        self.assertEqual(result[0]["remark"], [INHERITED_REMARK])
        self.assertEqual(result[0]["strategy_id"], 0)
        self.assertFalse(result[0]["strategy_enabled"])

    def test_keeps_strategy_binding_on_exact_group(self):
        build_remark(CURRENT_GROUPS, remark=[INHERITED_REMARK], strategy_id=7, strategy_enabled=True)

        result = self.search()

        self.assertEqual(result[0]["strategy_id"], 7)
        self.assertTrue(result[0]["strategy_enabled"])

    def test_group_value_is_compared_strictly(self):
        # 等长时该判定必须与 group_hash 相等等价，否则展示端会命中写入端定位不到的记录
        self.assertTrue(ClusteringRemark.is_groups_inheritable({"service_name": "1"}, {"service_name": "1"}))
        self.assertFalse(ClusteringRemark.is_groups_inheritable({"service_name": 1}, {"service_name": "1"}))

    def test_keeps_exact_group_remark_for_black_list_biz(self):
        build_remark(CURRENT_GROUPS, remark=[INHERITED_REMARK])

        result = self.search(feature_config={CLUSTERING_REMARK_GROUP_FALLBACK_BIZ_ID_BLACK_LIST: [BK_BIZ_ID]})

        self.assertEqual(result[0]["remark"], [INHERITED_REMARK])


class TestPatternRemarkMaterialize(TestCase):
    """写入端：继承内容先物化成当前分组组合的独立记录，再执行原有写入。"""

    def setUp(self) -> None:  # pylint: disable=invalid-name
        ClusteringConfig.objects.create(
            index_set_id=INDEX_SET_ID,
            min_members=100,
            max_dist_list="xxx",
            predefined_varibles="^hi",
            delimeter="x",
            max_log_length=1024,
            bk_biz_id=BK_BIZ_ID,
            group_fields=GROUP_FIELDS,
        )
        self.source = build_remark(
            {"service_name": "service_a"},
            remark=[INHERITED_REMARK],
            owners=["admin"],
            strategy_id=7,
            strategy_enabled=True,
            notice_group_id=11,
        )
        toggle_patcher = patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle")
        toggle_patcher.start().return_value = Toggle(feature_config={})
        self.addCleanup(toggle_patcher.stop)
        username_patcher = patch("apps.log_clustering.handlers.pattern.get_request_username", return_value="tester")
        username_patcher.start()
        self.addCleanup(username_patcher.stop)
        self.handler = PatternHandler(INDEX_SET_ID, copy.deepcopy(PARAMS))

    def get_materialized(self):
        return ClusteringRemark.objects.get(group_hash=ClusteringRemark.convert_groups_to_groups_hash(CURRENT_GROUPS))

    def base_params(self, **kwargs):
        return {"signature": SIGNATURE, "origin_pattern": "", "groups": copy.deepcopy(CURRENT_GROUPS), **kwargs}

    def test_locked_candidates_require_case_sensitive_template_match(self):
        other = build_remark(CURRENT_GROUPS, signature="one", origin_pattern="Example", remark=[INHERITED_REMARK])
        params = self.base_params(
            signature="two", origin_pattern="example", create_time=1000, remark="inherited remark"
        )
        # SQLite 默认区分大小写，这里模拟不区分大小写的数据库候选集，保留真实行锁与匹配流程。
        with patch.object(
            ClusteringRemark, "filter_matched_remarks", return_value=ClusteringRemark.objects.filter(pk=other.pk)
        ):
            self.assertEqual(self.handler.set_clustering_remark(params, "delete"), {"changed": False, "remark": []})
        other.refresh_from_db()
        self.assertEqual(other.remark, [INHERITED_REMARK])

    def test_reject_related_business_before_reading_shared_remarks(self):
        self.handler._clustering_config.related_space_pre_bk_biz_id = -1
        for method in ("create", "update", "delete"):
            with self.subTest(method=method), self.assertRaises(PermissionDenied), self.assertNumQueries(0):
                self.handler.set_clustering_remark(self.base_params(bk_biz_id=-1), method)
        self.source.refresh_from_db()
        self.assertEqual(self.source.remark, [INHERITED_REMARK])
        self.assertEqual(ClusteringRemark.objects.count(), 1)

    @override_settings(BKM_SPACE_INJECT_REQUEST_ENABLED=True)
    def test_remarks_keep_whitespace_and_raw_space_dimensions_through_middleware(self):
        middleware = ParamInjectMiddleware(lambda request: None)
        for groups in ({"bk_biz_id": "2"}, {"space_uid": "bkcc__2"}):
            timestamp = None
            for verb, path, serializer, method, fields in (
                ("POST", "remark", SetRemarkSerializer, "create", {"remark": " a "}),
                ("PUT", "update_remark", UpdateRemarkSerializer, "update", {"old_remark": " a ", "new_remark": " a  "}),
                ("DELETE", "delete_remark", DeleteRemarkSerializer, "delete", {"remark": " a  "}),
            ):
                with self.subTest(groups=groups, method=method):
                    params = self.base_params(bk_biz_id=BK_BIZ_ID, groups=groups, **fields)
                    if timestamp:
                        params["create_time"] = timestamp
                    request = RequestFactory().generic(
                        verb,
                        f"/api/v1/pattern/{INDEX_SET_ID}/{path}/",
                        json.dumps(params),
                        content_type="application/json",
                    )
                    middleware.process_request(request)
                    body = json.loads(request.body)
                    self.assertEqual(body["groups"], groups)
                    self.assertEqual(body["space_uid"], "bkcc__2")
                    for field in fields:
                        invalid = serializer(data={**body, field: " \t "})
                        self.assertFalse(invalid.is_valid())
                        self.assertIn(field, invalid.errors)
                    valid = serializer(data=body)
                    valid.is_valid(raise_exception=True)
                    self.assertEqual(valid.validated_data["bk_biz_id"], BK_BIZ_ID)
                    receipt = self.handler.set_clustering_remark(valid.validated_data, method)
                    self.assertTrue(receipt["changed"])
                    self.assertEqual(receipt["groups"], groups)
                    self.assertEqual(receipt["affected_remark"]["remark"], " a " if method == "create" else " a  ")
                    timestamp = receipt["affected_remark"]["create_time"]
                    self.assertEqual(ClusteringRemark.objects.get(groups=groups).remark, receipt["remark"])
            self.assertEqual(receipt["remark"], [])
            for extra_path in ("owner", "pattern_strategy"):
                request = RequestFactory().post(
                    f"/api/v1/pattern/{INDEX_SET_ID}/{extra_path}/",
                    json.dumps({"bk_biz_id": BK_BIZ_ID, "groups": groups}),
                    content_type="application/json",
                )
                middleware.process_request(request)
                body = json.loads(request.body)
                self.assertEqual(body["groups"], groups)
                self.assertEqual(body["space_uid"], "bkcc__2")

    def test_materialize_recheck_miss_rolls_back_savepoint_and_preserves_inheritance(self):
        original_materialize = self.handler._materialize_remark

        def stale_materialize(params):
            # 模拟父分组并发修改后，物化出的副本已不再包含旧原文。
            self.source.remark = [{"username": "tester", "create_time": 2000, "remark": "parent edited"}]
            self.source.save(update_fields=["remark"])
            return original_materialize(params)

        with patch.object(self.handler, "_materialize_remark", side_effect=stale_materialize):
            result = self.handler.set_clustering_remark(
                self.base_params(create_time=1000, old_remark="inherited remark", new_remark="child edit"),
                method="update",
            )

        self.assertEqual(result, {"changed": False, "remark": self.source.remark})
        self.assertEqual(ClusteringRemark.objects.count(), 1)
        self.assertFalse(
            ClusteringRemark.objects.filter(
                group_hash=ClusteringRemark.convert_groups_to_groups_hash(CURRENT_GROUPS)
            ).exists()
        )

    def test_raw_group_values_match_written_remarks_and_keep_buckets_distinct(self):
        for fields, dimensions in ((["host"], [[""], ["a|b"]]), (["a", "b"], [["x|y", "z"], ["x", "y|z"]])):
            buckets = UnifyQueryPatternHandler.handle_result_formats(
                {
                    "series": [
                        {"group_values": [SIGNATURE, *values], "values": [[0, i]]}
                        for i, values in enumerate(dimensions, 1)
                    ]
                }
            )
            merged = PatternHandler._merge_pattern_aggs_results([[buckets[0]], [buckets[1]]], 10)
            self.assertEqual(len(merged), 2)
            handler = PatternHandler(INDEX_SET_ID, {**PARAMS, "group_by": fields, "year_on_year_hour": 1})
            with (
                patch.object(handler, "_get_pattern_aggs_result", return_value=buckets),
                patch("apps.utils.local.get_local_param", return_value="UTC"),
            ):
                comparison = handler._get_year_on_year_aggs_result()
            for i, values in enumerate(dimensions, 1):
                handler.set_clustering_remark(self.base_params(groups=dict(zip(fields, values)), remark=str(i)))
            with (
                patch.object(
                    handler, "_multi_query", return_value={"pattern_aggs": merged, "year_on_year_result": comparison}
                ),
                patch.object(handler, "_signature_patterns", return_value=[]),
            ):
                rows = handler.pattern_search()
            for row in rows:
                index = row["count"]
                self.assertEqual(row["group"], dimensions[index - 1])
                self.assertEqual(row["groups"], dict(zip(fields, row["group"])))
                self.assertEqual(row["year_on_year_count"], index)
                self.assertEqual([item["remark"] for item in row["remark"]], [str(index)])

    def test_create_without_origin_pattern(self):
        result = self.handler.set_clustering_remark(self.base_params(groups={}, origin_pattern=None, remark="first"))
        self.assertTrue(result["changed"])
        self.assertEqual(result["affected_remark"], result["remark"][0])
        self.assertEqual(ClusteringRemark.objects.get(groups={}).origin_pattern, "")

    def test_stale_or_foreign_remark_never_materializes_or_saves(self):
        for method in ("update", "delete"):
            for username, timestamp, text in (
                ("other", 1000, "inherited remark"),
                ("tester", 1001, "inherited remark"),
                ("tester", 1000, "stale"),
            ):
                with (
                    self.subTest(method=method, username=username, timestamp=timestamp, text=text),
                    patch("apps.log_clustering.handlers.pattern.get_request_username", return_value=username),
                    patch.object(ClusteringRemark, "save") as save,
                ):
                    params = self.base_params(create_time=timestamp, old_remark=text, new_remark="edited", remark=text)
                    result = self.handler.set_clustering_remark(params, method)
                    self.assertEqual(result, {"changed": False, "remark": [INHERITED_REMARK]})
                    save.assert_not_called()
                    self.assertEqual(ClusteringRemark.objects.count(), 1)

    def test_same_text_does_not_materialize_or_change_timestamp(self):
        params = self.base_params(create_time=1000, old_remark="inherited remark", new_remark="inherited remark")
        with patch.object(self.handler, "_materialize_remark") as materialize:
            result = self.handler.set_clustering_remark(params, "update")
        materialize.assert_not_called()
        self.assertEqual(result, {"changed": False, "remark": [INHERITED_REMARK]})

    def test_exact_record_blocks_inheritance_and_foreign_edits(self):
        exact = build_remark(CURRENT_GROUPS, remark=[{**INHERITED_REMARK, "username": "other"}])
        with patch.object(ClusteringRemark, "save") as save:
            for method in ("update", "delete"):
                params = self.base_params(
                    create_time=1000, old_remark="inherited remark", new_remark="edited", remark="inherited remark"
                )
                result = self.handler.set_clustering_remark(params, method)
                self.assertFalse(result["changed"])
                self.assertEqual(result["remark"], exact.remark)
            save.assert_not_called()

    def test_disabled_inheritance_cannot_delete_ancestor(self):
        feature_config = {CLUSTERING_REMARK_GROUP_FALLBACK_BIZ_ID_BLACK_LIST: [BK_BIZ_ID]}
        with patch(
            "apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle",
            return_value=Toggle(feature_config=feature_config),
        ):
            result = self.handler.set_clustering_remark(
                self.base_params(create_time=1000, remark="inherited remark"), "delete"
            )
        self.assertFalse(result["changed"])
        self.assertEqual(ClusteringRemark.objects.count(), 1)

    def test_create_remark_keeps_inherited_content(self):
        self.handler.set_clustering_remark(self.base_params(remark="new remark"), method="create")

        materialized = self.get_materialized()
        self.assertEqual([item["remark"] for item in materialized.remark], ["inherited remark", "new remark"])
        self.assertEqual(materialized.owners, ["admin"])

    def test_materialized_record_does_not_copy_strategy_binding(self):
        self.handler.set_clustering_remark(self.base_params(remark="new remark"), method="create")

        materialized = self.get_materialized()
        self.assertEqual(materialized.strategy_id, 0)
        self.assertFalse(materialized.strategy_enabled)
        self.assertEqual(materialized.notice_group_id, 0)

    def test_materialize_copies_instead_of_moving_source(self):
        self.handler.set_clustering_remark(self.base_params(remark="new remark"), method="create")

        self.source.refresh_from_db()
        self.assertEqual(self.source.remark, [INHERITED_REMARK])
        self.assertEqual(self.source.strategy_id, 7)

    def test_update_inherited_remark_after_materialize(self):
        self.handler.set_clustering_remark(
            self.base_params(create_time=1000, old_remark="inherited remark", new_remark="edited remark"),
            method="update",
        )

        self.assertEqual(self.get_materialized().remark[0]["remark"], "edited remark")
        self.source.refresh_from_db()
        self.assertEqual(self.source.remark, [INHERITED_REMARK])

    def test_delete_inherited_remark_after_materialize(self):
        result = self.handler.set_clustering_remark(
            self.base_params(create_time=1000, remark="inherited remark"), method="delete"
        )

        self.assertTrue(result["changed"])
        self.assertEqual(result["affected_remark"], INHERITED_REMARK)
        self.assertEqual(result["remark"], [])
        self.assertEqual(self.get_materialized().remark, [])
        self.source.refresh_from_db()
        self.assertEqual(self.source.remark, [INHERITED_REMARK])

    def test_set_owner_keeps_inherited_remark(self):
        self.handler.set_clustering_owner(self.base_params(owners=["new_owner"]))

        materialized = self.get_materialized()
        self.assertEqual(materialized.remark, [INHERITED_REMARK])
        self.assertEqual(materialized.owners, ["new_owner"])

    def test_does_not_materialize_for_black_list_biz(self):
        with patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle") as mock_toggle:
            mock_toggle.return_value = Toggle(
                feature_config={CLUSTERING_REMARK_GROUP_FALLBACK_BIZ_ID_BLACK_LIST: [BK_BIZ_ID]}
            )
            handler = PatternHandler(INDEX_SET_ID, copy.deepcopy(PARAMS))
            handler.set_clustering_remark(self.base_params(remark="new remark"), method="create")

        self.assertEqual([item["remark"] for item in self.get_materialized().remark], ["new remark"])


class TestPatternRemarkMaterializeSplitContent(TestCase):
    """写入端：备注与负责人分散在不同深度记录时，物化必须把两个来源都固化下来。"""

    def setUp(self) -> None:  # pylint: disable=invalid-name
        ClusteringConfig.objects.create(
            index_set_id=INDEX_SET_ID,
            min_members=100,
            max_dist_list="xxx",
            predefined_varibles="^hi",
            delimeter="x",
            max_log_length=1024,
            bk_biz_id=BK_BIZ_ID,
            group_fields=GROUP_FIELDS,
        )
        toggle_patcher = patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle")
        toggle_patcher.start().return_value = Toggle(feature_config={})
        self.addCleanup(toggle_patcher.stop)
        username_patcher = patch("apps.log_clustering.handlers.pattern.get_request_username", return_value="tester")
        username_patcher.start()
        self.addCleanup(username_patcher.stop)
        self.handler = PatternHandler(INDEX_SET_ID, copy.deepcopy(PARAMS))

    def create_remark(self):
        self.handler.set_clustering_remark(
            {
                "signature": SIGNATURE,
                "origin_pattern": "",
                "groups": copy.deepcopy(CURRENT_GROUPS),
                "remark": "new remark",
            },
            method="create",
        )
        return ClusteringRemark.objects.get(group_hash=ClusteringRemark.convert_groups_to_groups_hash(CURRENT_GROUPS))

    def test_materialize_carries_owner_from_remark_less_source(self):
        build_remark({"service_name": "service_a"}, remark=[], owners=["admin"])

        materialized = self.create_remark()

        self.assertEqual([item["remark"] for item in materialized.remark], ["new remark"])
        self.assertEqual(materialized.owners, ["admin"])

    def test_materialize_merges_remark_and_owner_from_different_ancestors(self):
        build_remark({}, remark=[INHERITED_REMARK], owners=[])
        build_remark({"service_name": "service_a"}, remark=[], owners=["admin"])

        materialized = self.create_remark()

        # 精确记录一旦建成该行就不再向上继承，两个来源都必须固化
        self.assertEqual([item["remark"] for item in materialized.remark], ["inherited remark", "new remark"])
        self.assertEqual(materialized.owners, ["admin"])


class TestDeleteInheritedRemarkRoundTrip(TestCase):
    """删除继承来的备注后，该行不能再把祖先内容展示回来。"""

    def setUp(self) -> None:  # pylint: disable=invalid-name
        ClusteringConfig.objects.create(
            index_set_id=INDEX_SET_ID,
            min_members=100,
            max_dist_list="xxx",
            predefined_varibles="^hi",
            delimeter="x",
            max_log_length=1024,
            bk_biz_id=BK_BIZ_ID,
            model_id="model_1",
            group_fields=GROUP_FIELDS,
        )
        AiopsSignatureAndPattern.objects.create(model_id="model_1", signature=SIGNATURE, pattern="some pattern")
        toggle_patcher = patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle")
        toggle_patcher.start().return_value = Toggle(feature_config={})
        self.addCleanup(toggle_patcher.stop)
        username_patcher = patch("apps.log_clustering.handlers.pattern.get_request_username", return_value="tester")
        username_patcher.start()
        self.addCleanup(username_patcher.stop)

    def search(self):
        with patch.object(PatternHandler, "_multi_query") as mock_multi_query:
            mock_multi_query.return_value = {
                "pattern_aggs": [{"key": SIGNATURE, "doc_count": 34, "group": "service_a|func_a"}],
                "year_on_year_result": {},
                "new_class": set(),
            }
            return PatternHandler(INDEX_SET_ID, copy.deepcopy(PARAMS)).pattern_search()[0]

    def delete_inherited_remark(self):
        PatternHandler(INDEX_SET_ID, copy.deepcopy(PARAMS)).set_clustering_remark(
            {
                "signature": SIGNATURE,
                "origin_pattern": "",
                "groups": copy.deepcopy(CURRENT_GROUPS),
                "create_time": INHERITED_REMARK["create_time"],
                "remark": INHERITED_REMARK["remark"],
            },
            method="delete",
        )

    def test_delete_sticks_when_no_owner_exists(self):
        build_remark({}, remark=[INHERITED_REMARK], owners=[])

        self.assertEqual(self.search()["remark"], [INHERITED_REMARK])
        self.delete_inherited_remark()

        self.assertEqual(self.search()["remark"], [])

    def test_delete_sticks_and_keeps_inherited_owner(self):
        build_remark({}, remark=[INHERITED_REMARK], owners=["admin"])

        self.delete_inherited_remark()

        row = self.search()
        self.assertEqual(row["remark"], [])
        self.assertEqual(row["owners"], ["admin"])


class TestSavePatternStrategyRemarkFallback(TestCase):
    """启停告警入口：无精确记录时先物化，彻底没有可继承内容时也不能抛 AttributeError。"""

    def setUp(self) -> None:  # pylint: disable=invalid-name
        self.handler = ClusteringMonitorHandler.__new__(ClusteringMonitorHandler)
        self.handler.index_set_id = INDEX_SET_ID
        self.handler.bk_biz_id = BK_BIZ_ID
        self.handler.conf = {}
        self.handler.clustering_config = SimpleNamespace(
            bk_biz_id=BK_BIZ_ID, group_fields=GROUP_FIELDS, new_cls_index_set_id=None
        )
        self.handler.index_set = SimpleNamespace(index_set_name="test_set", time_field="dtEventTimeStamp")

    def params(self, strategy_enabled):
        return {
            "signature": SIGNATURE,
            "origin_pattern": "",
            "groups": copy.deepcopy(CURRENT_GROUPS),
            "strategy_enabled": strategy_enabled,
        }

    def test_disable_without_any_remark_returns_empty_strategy(self):
        result = self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=False))

        self.assertEqual(result, {"strategy_id": None})

    def test_enable_without_any_remark_raises_owners_not_exist(self):
        with self.assertRaises(ClusteringOwnersNotExistException):
            self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=True))

    def test_enable_with_inherited_owner_creates_dedicated_strategy(self):
        source = build_remark(
            {"service_name": "service_a"},
            remark=[INHERITED_REMARK],
            owners=["admin"],
            strategy_id=7,
            strategy_enabled=True,
        )

        with (
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api,
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorUtils") as mock_utils,
            patch("apps.log_clustering.handlers.clustering_monitor.LogIndexSet") as mock_index_set,
        ):
            mock_api.search_user_groups.return_value = []
            mock_api.save_alarm_strategy_v3.return_value = {"id": 888}
            mock_utils.save_notice_group.return_value = {"id": 555}
            mock_index_set.objects.filter.return_value.first.return_value = SimpleNamespace(index_set_name="test_set")

            result = self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=True))

            strategy_params = mock_api.save_alarm_strategy_v3.call_args.kwargs["params"]
            notice_receiver = mock_utils.save_notice_group.call_args.kwargs["notice_receiver"]

        materialized = ClusteringRemark.objects.get(
            group_hash=ClusteringRemark.convert_groups_to_groups_hash(CURRENT_GROUPS)
        )
        source.refresh_from_db()

        self.assertEqual(result, {"strategy_id": 888})
        self.assertEqual(materialized.owners, ["admin"])
        self.assertEqual(materialized.strategy_id, 888)
        self.assertTrue(materialized.strategy_enabled)
        self.assertEqual(materialized.notice_group_id, 555)
        self.assertEqual(notice_receiver, [{"type": "user", "id": "admin"}])
        self.assertEqual(
            strategy_params["items"][0]["query_configs"][0]["agg_dimension"],
            ["__dist_05", "service_name", "func"],
        )
        # 请求不带 id 才是新建；带上会把父分组那条策略改成子分组的配置
        self.assertNotIn("id", strategy_params)
        self.assertEqual(source.strategy_id, 7)
        self.assertTrue(source.strategy_enabled)

    def test_disable_materializes_inherited_remark_without_strategy_binding(self):
        build_remark(
            {"service_name": "service_a"},
            remark=[INHERITED_REMARK],
            owners=["admin"],
            strategy_id=7,
            strategy_enabled=True,
            notice_group_id=11,
        )

        result = self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=False))

        materialized = ClusteringRemark.objects.get(
            group_hash=ClusteringRemark.convert_groups_to_groups_hash(CURRENT_GROUPS)
        )
        self.assertEqual(result, {"strategy_id": None})
        self.assertEqual(materialized.remark, [INHERITED_REMARK])
        self.assertEqual(materialized.owners, ["admin"])
        self.assertEqual(materialized.strategy_id, 0)
        self.assertEqual(materialized.notice_group_id, 0)

    def test_save_pattern_strategy_runs_remote_calls_outside_lock_and_preserves_concurrent_remarks(self):
        build_remark(
            {"service_name": "service_a"},
            remark=[INHERITED_REMARK],
            owners=["admin"],
        )
        lock_depth = 0
        original_lock_group = ClusteringRemark.lock_group

        from contextlib import contextmanager

        @contextmanager
        def tracking_lock_group(bk_biz_id, groups):
            nonlocal lock_depth
            lock_depth += 1
            try:
                with original_lock_group(bk_biz_id, groups):
                    yield
            finally:
                lock_depth -= 1

        def remote_save_strategy(params):
            self.assertEqual(lock_depth, 0)
            # 模拟远程调用期间另一用户向同一精确记录追加备注，回写策略字段不得覆盖。
            exact = ClusteringRemark.objects.get(
                group_hash=ClusteringRemark.convert_groups_to_groups_hash(CURRENT_GROUPS)
            )
            exact.remark = [*exact.remark, {"username": "other", "create_time": 2000, "remark": "concurrent"}]
            exact.save(update_fields=["remark"])
            return {"id": 999}

        with (
            patch.object(ClusteringRemark, "lock_group", side_effect=tracking_lock_group),
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api,
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorUtils") as mock_utils,
            patch("apps.log_clustering.handlers.clustering_monitor.LogIndexSet") as mock_index_set,
        ):
            mock_api.search_user_groups.side_effect = lambda *_a, **_kw: (self.assertEqual(lock_depth, 0), [])[1]
            mock_utils.save_notice_group.side_effect = lambda *_a, **_kw: (
                self.assertEqual(lock_depth, 0),
                {"id": 666},
            )[1]
            mock_api.save_alarm_strategy_v3.side_effect = remote_save_strategy
            mock_index_set.objects.filter.return_value.first.return_value = SimpleNamespace(index_set_name="test_set")

            result = self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=True))

        self.assertEqual(result, {"strategy_id": 999})
        materialized = ClusteringRemark.objects.get(
            group_hash=ClusteringRemark.convert_groups_to_groups_hash(CURRENT_GROUPS)
        )
        self.assertEqual(materialized.strategy_id, 999)
        self.assertTrue(materialized.strategy_enabled)
        self.assertEqual(materialized.notice_group_id, 666)
        self.assertEqual([item["remark"] for item in materialized.remark], ["inherited remark", "concurrent"])

    def test_enable_syncs_latest_owners_to_reused_notice_group(self):
        exact = build_remark(
            CURRENT_GROUPS,
            remark=[INHERITED_REMARK],
            owners=["new_owner"],
            strategy_id=0,
            strategy_enabled=False,
            notice_group_id=666,
        )
        custom_alert_notice = [{"time_range": "00:00:00--23:59:59", "notify_config": [{"level": 1, "type": ["rtx"]}]}]
        custom_action_notice = [{"time_range": "00:00:00--23:59:59", "notify_config": [{"phase": 1, "type": ["rtx"]}]}]
        for use_new_gw, use_apigw, expect_new_protocol in (
            (True, False, True),
            (False, True, True),
            (False, False, False),
        ):
            with self.subTest(use_new_gw=use_new_gw, use_apigw=use_apigw):
                exact.strategy_id = 0
                exact.strategy_enabled = False
                exact.save(update_fields=["strategy_id", "strategy_enabled"])
                with (
                    self.settings(USE_NEW_MONITOR_APIGATEWAY=use_new_gw, USE_APIGW=use_apigw),
                    patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api,
                ):
                    mock_api.search_user_groups.return_value = [
                        {
                            "id": 666,
                            "name": f"test_set#{exact.id}_日志聚类告警组",
                            "bk_biz_id": BK_BIZ_ID,
                            "need_duty": False,
                            "users": [{"type": "user", "id": "old_owner"}],
                            "notice_receiver": [{"type": "user", "id": "old_owner"}],
                        }
                    ]
                    mock_api.search_user_group_detail.return_value = {
                        "id": 666,
                        "name": f"test_set#{exact.id}_日志聚类告警组",
                        "bk_biz_id": BK_BIZ_ID,
                        "need_duty": False,
                        "desc": "custom desc",
                        "channels": ["user", "wxwork-bot"],
                        "mention_list": [{"type": "group", "id": "all"}],
                        "duty_arranges": [{"users": [{"type": "user", "id": "old_owner"}], "order": 1}],
                        "alert_notice": custom_alert_notice,
                        "action_notice": custom_action_notice,
                    }
                    mock_api.search_alarm_strategy_v3.return_value = {"strategy_config_list": []}
                    mock_api.save_alarm_strategy_v3.return_value = {"id": 999}

                    result = self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=True))

                    self.assertEqual(result, {"strategy_id": 999})
                    mock_api.save_notice_group.assert_called_once()
                    notice_params = mock_api.save_notice_group.call_args.kwargs["params"]
                    self.assertEqual(notice_params["id"], 666)
                    if expect_new_protocol:
                        self.assertEqual(
                            notice_params["duty_arranges"],
                            [{"users": [{"type": "user", "id": "new_owner"}], "order": 1}],
                        )
                        self.assertEqual(notice_params["alert_notice"], custom_alert_notice)
                        self.assertEqual(notice_params["action_notice"], custom_action_notice)
                        self.assertEqual(notice_params["desc"], "custom desc")
                        self.assertEqual(notice_params["channels"], ["user", "wxwork-bot"])
                    else:
                        self.assertEqual(notice_params["notice_receiver"], [{"type": "user", "id": "new_owner"}])

    def test_enable_skips_notice_group_save_when_owners_unchanged_or_duty_enabled(self):
        exact = build_remark(
            CURRENT_GROUPS,
            remark=[INHERITED_REMARK],
            owners=["admin"],
            strategy_id=0,
            strategy_enabled=False,
            notice_group_id=666,
        )
        cases = [
            (
                "unchanged_owners",
                {
                    "id": 666,
                    "name": f"test_set#{exact.id}_日志聚类告警组",
                    "bk_biz_id": BK_BIZ_ID,
                    "need_duty": False,
                    "users": [{"type": "user", "id": "admin"}],
                },
            ),
            (
                "duty_rotation_enabled",
                {
                    "id": 666,
                    "name": f"test_set#{exact.id}_日志聚类告警组",
                    "bk_biz_id": BK_BIZ_ID,
                    "need_duty": True,
                    "duty_rules": [10],
                    "users": [{"type": "user", "id": "other_owner"}],
                },
            ),
        ]
        for label, group_payload in cases:
            with self.subTest(case=label):
                for use_new_gw, use_apigw in ((True, True), (False, False)):
                    exact.strategy_id = 0
                    exact.strategy_enabled = False
                    exact.save(update_fields=["strategy_id", "strategy_enabled"])
                    with (
                        self.settings(USE_NEW_MONITOR_APIGATEWAY=use_new_gw, USE_APIGW=use_apigw),
                        patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api,
                    ):
                        mock_api.search_user_groups.return_value = [group_payload]
                        mock_api.search_alarm_strategy_v3.return_value = {"strategy_config_list": []}
                        mock_api.save_alarm_strategy_v3.return_value = {"id": 999}

                        result = self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=True))

                        self.assertEqual(result, {"strategy_id": 999})
                        mock_api.save_notice_group.assert_not_called()

    def test_notice_group_sync_aborts_on_incomplete_detail_and_preserves_empty_lists(self):
        from apps.log_clustering.utils.monitor import MonitorUtils

        base_group = {
            "id": 666,
            "name": "g",
            "bk_biz_id": BK_BIZ_ID,
            "need_duty": False,
            "users": [{"type": "user", "id": "old_owner"}],
        }
        # 1) 详情接口返回空或缺少 alert_notice/action_notice 时必须终止，不得回退默认值覆盖原配置。
        for bad_detail in ({}, {"id": 666, "name": "g", "alert_notice": []}):
            mock_api = Mock()
            mock_api.use_apigw = True
            mock_api.search_user_group_detail.return_value = bad_detail
            with self.assertRaises(ApiResultError):
                MonitorUtils.sync_notice_group_owners(
                    bk_biz_id=BK_BIZ_ID,
                    notice_group_id=666,
                    owners=["new_owner"],
                    user_group=base_group,
                    monitor_api=mock_api,
                )
            mock_api.save_notice_group.assert_not_called()

        # 2) 详情中原本合法的空列表 alert_notice=[] / action_notice=[] 必须原样保留。
        mock_api = Mock()
        mock_api.use_apigw = True
        mock_api.search_user_group_detail.return_value = {
            "id": 666,
            "name": "g",
            "bk_biz_id": BK_BIZ_ID,
            "need_duty": False,
            "duty_arranges": [{"users": [{"type": "user", "id": "old_owner"}]}],
            "alert_notice": [],
            "action_notice": [],
        }
        changed = MonitorUtils.sync_notice_group_owners(
            bk_biz_id=BK_BIZ_ID,
            notice_group_id=666,
            owners=["new_owner"],
            user_group=base_group,
            monitor_api=mock_api,
        )
        self.assertTrue(changed)
        saved_params = mock_api.save_notice_group.call_args.kwargs["params"]
        self.assertEqual(saved_params["alert_notice"], [])
        self.assertEqual(saved_params["action_notice"], [])

    def test_first_enable_failure_cleans_up_untouched_materialized_remark(self):
        parent = build_remark(
            {"service_name": "service_a"},
            remark=[INHERITED_REMARK],
            owners=["admin"],
        )
        for label, fail_stage in (("before_save", "search_user_groups"), ("api_result_error", "save_strategy")):
            with self.subTest(stage=fail_stage):
                with (
                    patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api,
                    patch("apps.log_clustering.handlers.clustering_monitor.MonitorUtils") as mock_utils,
                    patch("apps.log_clustering.handlers.clustering_monitor.LogIndexSet") as mock_index_set,
                ):
                    if fail_stage == "search_user_groups":
                        mock_api.search_user_groups.side_effect = RuntimeError("notice query failed")
                    else:
                        mock_api.search_user_groups.return_value = []
                        mock_utils.save_notice_group.return_value = {"id": 666}
                        mock_api.search_alarm_strategy_v3.return_value = {"strategy_config_list": []}
                        mock_api.save_alarm_strategy_v3.side_effect = ApiResultError("invalid strategy")
                    mock_index_set.objects.filter.return_value.first.return_value = SimpleNamespace(
                        index_set_name="test_set"
                    )

                    with self.assertRaises((RuntimeError, ApiResultError)):
                        self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=True))

                self.assertFalse(
                    ClusteringRemark.objects.filter(
                        group_hash=ClusteringRemark.convert_groups_to_groups_hash(CURRENT_GROUPS)
                    ).exists(),
                    msg=label,
                )

        # 父分组后续更新备注与负责人后，子分组仍正常继承。
        updated_remark = {**INHERITED_REMARK, "remark": "parent updated"}
        parent.remark = [updated_remark]
        parent.owners = ["new_parent_owner"]
        parent.save(update_fields=["remark", "owners"])
        resolved = ClusteringRemark.resolve_inherited_content(
            ClusteringRemark.filter_matched_remarks(BK_BIZ_ID, SIGNATURE, ""),
            signature=SIGNATURE,
            origin_pattern="",
            group_dict=CURRENT_GROUPS,
            group_fields=GROUP_FIELDS,
        )
        self.assertIsNone(resolved.exact)
        self.assertEqual(resolved.remark_source.remark, [updated_remark])
        self.assertEqual(resolved.owner_source.owners, ["new_parent_owner"])

    def test_first_enable_unknown_outcome_keeps_copy_and_recovers_strategy_on_retry(self):
        build_remark(
            {"service_name": "service_a"},
            remark=[INHERITED_REMARK],
            owners=["admin"],
        )
        with (
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api,
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorUtils") as mock_utils,
            patch("apps.log_clustering.handlers.clustering_monitor.LogIndexSet") as mock_index_set,
        ):
            mock_api.search_user_groups.return_value = []
            mock_utils.save_notice_group.return_value = {"id": 666}
            mock_api.search_alarm_strategy_v3.return_value = {"strategy_config_list": []}
            mock_api.save_alarm_strategy_v3.side_effect = ApiRequestError("read timeout")
            mock_index_set.objects.filter.return_value.first.return_value = SimpleNamespace(index_set_name="test_set")

            with self.assertRaises(ApiRequestError):
                self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=True))

        # 远程超时结果未知时，必须保留本次物化副本并记录 notice_group_id 与待恢复标记，避免重试更换 remark_id 重复建策略。
        exact = ClusteringRemark.objects.get(group_hash=ClusteringRemark.convert_groups_to_groups_hash(CURRENT_GROUPS))
        self.assertEqual(exact.notice_group_id, 666)
        self.assertEqual(exact.strategy_id, 0)
        self.assertTrue(exact.strategy_recovery_pending)

        # 重试时按通知组 + 索引集 + 分组条件做跨语言唯一回查，不依赖翻译名称，也不误覆盖无关策略。
        matching_strategy = {
            "id": 999,
            "name": "English translated strategy name",
            "notice": {"user_groups": [666]},
            "items": [
                {
                    "query_configs": [
                        {
                            "data_source_label": "bk_log_search",
                            "index_set_id": INDEX_SET_ID,
                            "agg_condition": [
                                {"key": "__dist_05", "method": "eq", "value": [SIGNATURE]},
                                {"key": "service_name", "method": "eq", "value": ["service_a"]},
                                {"key": "func", "method": "eq", "value": ["func_a"]},
                            ],
                        }
                    ]
                }
            ],
        }
        unrelated_strategy = {
            "id": 777,
            "name": f"test_set#{exact.id}_日志聚类数量告警",
            "notice": {"user_groups": [111]},
            "items": [{"query_configs": [{"data_source_label": "bk_log_search", "index_set_id": 9999}]}],
        }
        with patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api:
            # 模拟真实路由参数为字符串而监控返回整数 index_set_id，同时模拟旧版监控单值转字符串的过滤行为。
            self.handler.index_set_id = str(INDEX_SET_ID)
            mock_api.search_user_groups.return_value = [
                {"id": 666, "name": "g", "bk_biz_id": BK_BIZ_ID, "users": [{"type": "user", "id": "admin"}]}
            ]

            def legacy_filter_search(query_params):
                cond = query_params["conditions"][0]
                raw_values = cond["value"]
                if len(raw_values) == 1:
                    raw_values = [str(raw_values[0])]
                target_ids = set(raw_values)
                all_items = [
                    {**unrelated_strategy, "id": 2000 + idx, "notice": {"user_groups": [666]}} for idx in range(100)
                ] + [matching_strategy]
                filtered = [item for item in all_items if target_ids.intersection(item["notice"]["user_groups"])]
                page = query_params.get("page", 1)
                page_size = query_params.get("page_size", 10)
                start = (page - 1) * page_size
                return {
                    "strategy_config_list": filtered[start : start + page_size],
                    "total": len(filtered),
                }

            mock_api.search_alarm_strategy_v3.side_effect = legacy_filter_search
            mock_api.save_alarm_strategy_v3.return_value = {"id": 999}

            result = self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=True))

            self.assertEqual(result, {"strategy_id": 999})
            self.assertEqual(mock_api.search_alarm_strategy_v3.call_count, 2)
            first_query = mock_api.search_alarm_strategy_v3.call_args_list[0].args[0]
            second_query = mock_api.search_alarm_strategy_v3.call_args_list[1].args[0]
            self.assertEqual(first_query["conditions"], [{"key": "user_group_id", "value": [666, 666]}])
            self.assertEqual((first_query["page"], first_query["page_size"]), (1, 100))
            self.assertIs(first_query["with_alert_summary"], False)
            self.assertEqual((second_query["page"], second_query["page_size"]), (2, 100))
            self.assertEqual(mock_api.save_alarm_strategy_v3.call_args.kwargs["params"]["id"], 999)

        exact.refresh_from_db()
        self.assertEqual(exact.strategy_id, 999)
        self.assertTrue(exact.strategy_enabled)
        self.assertFalse(exact.strategy_recovery_pending)

        # 若待恢复记录在监控端返回多条匹配策略（无法唯一确认），必须停止写入并报错。
        exact.strategy_id = 0
        exact.strategy_enabled = False
        exact.strategy_recovery_pending = True
        exact.save(update_fields=["strategy_id", "strategy_enabled", "strategy_recovery_pending"])
        with patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api:
            mock_api.search_user_groups.return_value = [
                {"id": 666, "name": "g", "bk_biz_id": BK_BIZ_ID, "users": [{"type": "user", "id": "admin"}]}
            ]
            mock_api.search_alarm_strategy_v3.return_value = {
                "strategy_config_list": [matching_strategy, {**matching_strategy, "id": 1000}]
            }
            with self.assertRaises(ApiResultError):
                self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=True))
            mock_api.save_alarm_strategy_v3.assert_not_called()

    def test_deleted_original_strategy_does_not_overwrite_cloned_strategy(self):
        # 监控端克隆的策略保留相同通知组、索引集和聚合条件，但修改了阈值/名称。
        # 原策略被删除后（无论直接重新启用，还是先停用再启用），都不应进入恢复逻辑去覆盖克隆副本。
        exact = build_remark(
            CURRENT_GROUPS,
            remark=[INHERITED_REMARK],
            owners=["admin"],
            strategy_id=999,
            strategy_enabled=True,
            notice_group_id=666,
            strategy_recovery_pending=False,
        )
        cloned_strategy = {
            "id": 1001,
            "name": f"test_set#{exact.id}_日志聚类数量告警_copy",
            "notice": {"user_groups": [666]},
            "items": [
                {
                    "query_configs": [
                        {
                            "data_source_label": "bk_log_search",
                            "index_set_id": INDEX_SET_ID,
                            "agg_condition": [
                                {"key": "__dist_05", "method": "eq", "value": [SIGNATURE]},
                                {"key": "service_name", "method": "eq", "value": ["service_a"]},
                                {"key": "func", "method": "eq", "value": ["func_a"]},
                            ],
                        }
                    ]
                }
            ],
        }

        def search_strategy(query_params):
            cond = query_params["conditions"][0]
            if cond["key"] == "strategy_id":
                return {"strategy_config_list": []}
            return {"strategy_config_list": [cloned_strategy]}

        # 场景 1：原策略被删后直接重新启用 -> 必须按新建处理，不带 id 覆盖克隆策略 1001。
        with patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api:
            mock_api.search_alarm_strategy_v3.side_effect = search_strategy
            mock_api.search_user_groups.return_value = [
                {"id": 666, "name": "g", "bk_biz_id": BK_BIZ_ID, "users": [{"type": "user", "id": "admin"}]}
            ]
            mock_api.save_alarm_strategy_v3.return_value = {"id": 1002}

            result = self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=True))
            self.assertEqual(result, {"strategy_id": 1002})
            self.assertNotIn("id", mock_api.save_alarm_strategy_v3.call_args.kwargs["params"])
            # 只查了原 strategy_id=999，未按 user_group_id 触发恢复查询。
            self.assertEqual(mock_api.search_alarm_strategy_v3.call_count, 1)
            self.assertEqual(
                mock_api.search_alarm_strategy_v3.call_args.args[0]["conditions"],
                [{"key": "strategy_id", "value": [999]}],
            )

        exact.refresh_from_db()
        self.assertEqual(exact.strategy_id, 1002)
        self.assertTrue(exact.strategy_enabled)
        self.assertFalse(exact.strategy_recovery_pending)

        # 场景 2：原策略 1002 再次被删 -> 先停用清零 strategy_id（保留 notice_group_id），再重新启用 -> 同样按新建处理。
        with patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api:
            mock_api.search_alarm_strategy_v3.side_effect = search_strategy
            disabled = self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=False))
            self.assertEqual(disabled, {"strategy_id": None})

        exact.refresh_from_db()
        self.assertEqual(exact.strategy_id, 0)
        self.assertEqual(exact.notice_group_id, 666)
        self.assertFalse(exact.strategy_recovery_pending)

        with patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api:
            mock_api.search_alarm_strategy_v3.side_effect = search_strategy
            mock_api.search_user_groups.return_value = [
                {"id": 666, "name": "g", "bk_biz_id": BK_BIZ_ID, "users": [{"type": "user", "id": "admin"}]}
            ]
            mock_api.save_alarm_strategy_v3.return_value = {"id": 1003}

            result = self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=True))
            self.assertEqual(result, {"strategy_id": 1003})
            self.assertNotIn("id", mock_api.save_alarm_strategy_v3.call_args.kwargs["params"])
            mock_api.search_alarm_strategy_v3.assert_not_called()

    def test_first_enable_writeback_failure_after_remote_save_keeps_copy(self):
        build_remark(
            {"service_name": "service_a"},
            remark=[INHERITED_REMARK],
            owners=["admin"],
        )
        real_update = self.handler._update_remark_strategy_fields

        def fail_only_final_writeback(remark_obj, groups, strategy_lock=None, **updates):
            if "strategy_id" in updates:
                raise RuntimeError("db writeback failed")
            return real_update(remark_obj, groups, strategy_lock=strategy_lock, **updates)

        with (
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api,
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorUtils") as mock_utils,
            patch("apps.log_clustering.handlers.clustering_monitor.LogIndexSet") as mock_index_set,
            patch.object(self.handler, "_update_remark_strategy_fields", side_effect=fail_only_final_writeback),
        ):
            mock_api.search_user_groups.return_value = []
            mock_utils.save_notice_group.return_value = {"id": 666}
            mock_api.search_alarm_strategy_v3.return_value = {"strategy_config_list": []}
            mock_api.save_alarm_strategy_v3.return_value = {"id": 999}
            mock_index_set.objects.filter.return_value.first.return_value = SimpleNamespace(index_set_name="test_set")

            with self.assertRaisesRegex(RuntimeError, "db writeback failed"):
                self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=True))

        exact = ClusteringRemark.objects.get(group_hash=ClusteringRemark.convert_groups_to_groups_hash(CURRENT_GROUPS))
        self.assertEqual(exact.notice_group_id, 666)
        self.assertEqual(exact.strategy_id, 0)
        self.assertTrue(exact.strategy_recovery_pending)

    def test_first_enable_failure_preserves_remark_modified_concurrently(self):
        build_remark(
            {"service_name": "service_a"},
            remark=[INHERITED_REMARK],
            owners=["admin"],
        )

        def fail_after_concurrent_remark(params):
            exact = ClusteringRemark.objects.get(
                group_hash=ClusteringRemark.convert_groups_to_groups_hash(CURRENT_GROUPS)
            )
            exact.remark = [*exact.remark, {"username": "other", "create_time": 2000, "remark": "concurrent"}]
            exact.save(update_fields=["remark"])
            raise ApiResultError("monitor rejected")

        with (
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api,
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorUtils") as mock_utils,
            patch("apps.log_clustering.handlers.clustering_monitor.LogIndexSet") as mock_index_set,
        ):
            mock_api.search_user_groups.return_value = []
            mock_utils.save_notice_group.return_value = {"id": 666}
            mock_api.search_alarm_strategy_v3.return_value = {"strategy_config_list": []}
            mock_api.save_alarm_strategy_v3.side_effect = fail_after_concurrent_remark
            mock_index_set.objects.filter.return_value.first.return_value = SimpleNamespace(index_set_name="test_set")

            with self.assertRaises(ApiResultError):
                self.handler.save_pattern_strategy("2_bklog.rt", self.params(strategy_enabled=True))

        exact = ClusteringRemark.objects.get(group_hash=ClusteringRemark.convert_groups_to_groups_hash(CURRENT_GROUPS))
        self.assertEqual([item["remark"] for item in exact.remark], ["inherited remark", "concurrent"])
        self.assertEqual(exact.notice_group_id, 666)
        self.assertEqual(exact.strategy_id, 0)
        self.assertFalse(exact.strategy_recovery_pending)

    def test_lock_strategy_renews_redis_lock_detects_loss_and_ignores_release_error(self):
        import time

        from redis.exceptions import LockNotOwnedError
        from redis.lock import Lock as RedisLock

        # 1) 继承真实的 redis.lock.Lock（保留其 thread_local 令牌校验），用内存到期时间验证跨线程续租与互斥。
        store = {}

        class InMemoryRedisLock(RedisLock):
            def register_scripts(self):
                return None

            def do_acquire(self, token):
                now = time.monotonic()
                current = store.get(self.name)
                if current is not None and current[1] > now:
                    return False
                store[self.name] = (token, now + (self.timeout or 60))
                return True

            def do_extend(self, additional_time, replace_ttl):
                now = time.monotonic()
                current = store.get(self.name)
                if current is None or current[1] <= now or current[0] != self.local.token:
                    raise LockNotOwnedError("Cannot extend a lock that's no longer owned")
                new_expiry = (now if replace_ttl else current[1]) + additional_time
                store[self.name] = (current[0], new_expiry)
                return True

            def do_release(self, expected_token):
                current = store.get(self.name)
                if current is None or current[0] != expected_token:
                    raise LockNotOwnedError("Cannot release a lock that's no longer owned")
                store.pop(self.name, None)

            def owned(self):
                current = store.get(self.name)
                return bool(
                    current is not None
                    and current[1] > time.monotonic()
                    and self.local.token is not None
                    and current[0] == self.local.token
                )

        captured = {}

        def make_real_lock(key, **kwargs):
            captured["key"] = key
            captured.update(kwargs)
            return InMemoryRedisLock(None, key, **kwargs)

        real_lock_cache = SimpleNamespace(lock=make_real_lock)
        fake_conn = SimpleNamespace(vendor="mysql")
        with (
            self.settings(USE_REDIS=True),
            patch("apps.log_clustering.models.connection", fake_conn),
            patch("apps.log_clustering.models.cache", real_lock_cache),
        ):
            with ClusteringRemark.lock_strategy(
                BK_BIZ_ID, CURRENT_GROUPS, timeout=0.25, blocking_timeout=1, renew_interval=0.05
            ) as handle:
                self.assertIs(captured.get("thread_local"), False)
                # 等待超过初始租期 0.25s，确认后台线程真正续租了 redis.lock.Lock。
                Event().wait(0.35)
                handle.ensure_owned()
                competing = InMemoryRedisLock(None, captured["key"], timeout=1)
                self.assertFalse(competing.acquire(blocking=False))

            # 退出后锁已正常释放，后续请求可以重新获取。
            reacquire = InMemoryRedisLock(None, captured["key"], timeout=1)
            self.assertTrue(reacquire.acquire(blocking=False))
            reacquire.release()

        # 2) 验证续租失败丢锁阻断提交，以及提交后释放过期锁不抛错。
        extended_event = Event()
        fake_lock = Mock()
        fake_lock.acquire.return_value = True
        fake_lock.owned.return_value = True
        fake_lock.extend.side_effect = lambda *_a, **_kw: (extended_event.set(), True)[1]
        fake_lock.release.side_effect = RuntimeError("expired on release")

        fake_cache = SimpleNamespace(lock=Mock(return_value=fake_lock))
        with (
            self.settings(USE_REDIS=True),
            patch("apps.log_clustering.models.connection", fake_conn),
            patch("apps.log_clustering.models.cache", fake_cache),
        ):
            with ClusteringRemark.lock_strategy(
                BK_BIZ_ID, CURRENT_GROUPS, timeout=2, blocking_timeout=1, renew_interval=0.02
            ) as handle:
                self.assertTrue(extended_event.wait(timeout=1))
                handle.ensure_owned()

            lost_lock = Mock()
            lost_lock.acquire.return_value = True
            lost_lock.owned.return_value = False
            lost_lock.extend.side_effect = RuntimeError("lock expired")
            fake_cache.lock.return_value = lost_lock

            with ClusteringRemark.lock_strategy(
                BK_BIZ_ID, CURRENT_GROUPS, timeout=2, blocking_timeout=1, renew_interval=0.02
            ) as handle:
                with self.assertRaisesRegex(RuntimeError, "lock lost"):
                    handle.ensure_owned()

    def test_lock_strategy_mysql_advisory_lock_without_redis(self):
        executed = []

        class FakeCursor:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def execute(self, sql, params):
                executed.append((sql, params))

            def fetchone(self):
                return (1,)

        fake_conn = SimpleNamespace(vendor="mysql", cursor=lambda: FakeCursor())
        with (
            self.settings(USE_REDIS=False),
            patch("apps.log_clustering.models.connection", fake_conn),
        ):
            with ClusteringRemark.lock_strategy(BK_BIZ_ID, CURRENT_GROUPS, blocking_timeout=5) as handle:
                handle.ensure_owned()

        sqls = [sql for sql, _params in executed]
        self.assertEqual(
            sqls,
            [
                "SELECT GET_LOCK(%s, %s)",
                "SELECT IS_USED_LOCK(%s) = CONNECTION_ID()",
                "SELECT RELEASE_LOCK(%s)",
            ],
        )


class TestConcurrentRemarkWrites(TransactionTestCase):
    def setUp(self):
        ClusteringConfig.objects.create(
            index_set_id=INDEX_SET_ID,
            min_members=1,
            max_dist_list="",
            predefined_varibles="",
            delimeter="",
            max_log_length=1,
            bk_biz_id=BK_BIZ_ID,
            group_fields=GROUP_FIELDS,
        )

    def concurrent_write(self, method, payloads):
        barrier = Barrier(2, timeout=10)
        user = local()
        database = connections["default"]
        share_connection = database.vendor == "sqlite" and database.is_in_memory_db()
        if share_connection:
            database.inc_thread_sharing()
            self.addCleanup(database.dec_thread_sharing)

        def write(payload):
            try:
                if share_connection:
                    connections["default"] = database
                user.name, fields = payload
                handler = PatternHandler(INDEX_SET_ID, {})
                barrier.wait()
                return handler.set_clustering_remark(
                    {"signature": SIGNATURE, "groups": CURRENT_GROUPS, **fields}, method
                )
            finally:
                if not share_connection:
                    connections.close_all()

        with (
            patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle", return_value=None),
            patch("apps.log_clustering.handlers.pattern.get_request_username", side_effect=lambda: user.name),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            return list(pool.map(write, payloads))

    def test_concurrent_first_create_then_edit_both_authors(self):
        results = self.concurrent_write("create", [(name, {"remark": name}) for name in ("a", "b")])
        self.assertTrue(all(r["changed"] for r in results))
        exact = ClusteringRemark.objects.get(groups=CURRENT_GROUPS)
        self.assertCountEqual([r["remark"] for r in exact.remark], ["a", "b"])
        edits = [
            (
                r["username"],
                {"create_time": r["create_time"], "old_remark": r["remark"], "new_remark": r["remark"] + "!"},
            )
            for r in exact.remark
        ]
        self.assertTrue(all(r["changed"] for r in self.concurrent_write("update", edits)))
        exact.refresh_from_db()
        self.assertCountEqual([r["remark"] for r in exact.remark], ["a!", "b!"])

    def test_concurrent_inherited_edit_materializes_only_once_and_rechecks_target(self):
        parent = build_remark({}, remark=[INHERITED_REMARK])
        edits = [
            ("tester", {"create_time": 1000, "old_remark": INHERITED_REMARK["remark"], "new_remark": text})
            for text in ("a", "b")
        ]
        results = self.concurrent_write("update", edits)
        self.assertCountEqual([r["changed"] for r in results], [True, False])
        self.assertEqual(ClusteringRemark.objects.get(groups=CURRENT_GROUPS).remark, results[0]["remark"])
        parent.refresh_from_db()
        self.assertEqual(parent.remark, [INHERITED_REMARK])

    def _run_in_threads(self, tasks):
        database = connections["default"]
        share_connection = database.vendor == "sqlite" and database.is_in_memory_db()
        if share_connection:
            database.inc_thread_sharing()
            self.addCleanup(database.dec_thread_sharing)

        def runner(fn):
            try:
                if share_connection:
                    connections["default"] = database
                return fn()
            finally:
                if not share_connection:
                    connections.close_all()

        with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
            return list(pool.map(runner, tasks))

    def _build_monitor_handler(self):
        handler = ClusteringMonitorHandler.__new__(ClusteringMonitorHandler)
        handler.index_set_id = INDEX_SET_ID
        handler.bk_biz_id = BK_BIZ_ID
        handler.conf = {}
        handler.is_quix = False
        handler.clustering_config = SimpleNamespace(
            bk_biz_id=BK_BIZ_ID, group_fields=GROUP_FIELDS, new_cls_index_set_id=None
        )
        handler.index_set = SimpleNamespace(index_set_name="test_set", time_field="dtEventTimeStamp")
        return handler

    def test_concurrent_enable_disable_keeps_local_and_remote_state_consistent(self):
        build_remark(
            CURRENT_GROUPS,
            remark=[INHERITED_REMARK],
            owners=["admin"],
            strategy_id=888,
            strategy_enabled=False,
            notice_group_id=42,
        )
        first_entered_remote = Event()
        remote_state = {"is_enabled": False}
        in_flight = []

        def fake_save_strategy(params):
            in_flight.append(params["is_enabled"])
            if params["is_enabled"]:
                first_entered_remote.set()
                # 留出窗口验证第二个停用请求不会在首个请求回写前插队执行远程保存。
                Event().wait(0.08)
            remote_state["is_enabled"] = params["is_enabled"]
            return {"id": 888}

        def run_toggle(enabled):
            if not enabled:
                first_entered_remote.wait(timeout=5)
            handler = self._build_monitor_handler()
            return handler.save_pattern_strategy(
                "2_bklog.rt",
                {
                    "signature": SIGNATURE,
                    "origin_pattern": "",
                    "groups": copy.deepcopy(CURRENT_GROUPS),
                    "strategy_enabled": enabled,
                },
            )

        with patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as mock_api:
            mock_api.search_alarm_strategy_v3.return_value = {"strategy_config_list": [{"id": 888}]}
            mock_api.search_user_groups.return_value = [{"id": 42, "name": "g", "bk_biz_id": BK_BIZ_ID}]
            mock_api.save_alarm_strategy_v3.side_effect = fake_save_strategy

            self._run_in_threads([lambda: run_toggle(True), lambda: run_toggle(False)])

        exact = ClusteringRemark.objects.get(groups=CURRENT_GROUPS)
        self.assertEqual(in_flight, [True, False])
        self.assertEqual(exact.strategy_enabled, remote_state["is_enabled"])
        self.assertFalse(exact.strategy_enabled)

    def test_concurrent_first_enable_and_owner_update_keeps_notice_group_synced(self):
        build_remark(
            {"service_name": "service_a"},
            remark=[INHERITED_REMARK],
            owners=["old_owner"],
        )
        enable_in_remote = Event()
        remote_notice_users = []

        def fake_create_notice_group(**kwargs):
            enable_in_remote.set()
            # 留出窗口让负责人修改并发到达，验证策略锁会串行化两者并在启用后同步新负责人。
            Event().wait(0.08)
            remote_notice_users.append([item["id"] for item in kwargs["notice_receiver"]])
            return {"id": 666}

        def fake_update_notice_group(params):
            users = (
                [u["id"] for u in params["duty_arranges"][0]["users"]]
                if "duty_arranges" in params
                else [u["id"] for u in params["notice_receiver"]]
            )
            remote_notice_users.append(users)
            return {"id": params["id"]}

        def run_enable():
            handler = self._build_monitor_handler()
            return handler.save_pattern_strategy(
                "2_bklog.rt",
                {
                    "signature": SIGNATURE,
                    "origin_pattern": "",
                    "groups": copy.deepcopy(CURRENT_GROUPS),
                    "strategy_enabled": True,
                },
            )

        def run_set_owner():
            enable_in_remote.wait(timeout=5)
            handler = PatternHandler(INDEX_SET_ID, {})
            return handler.set_clustering_owner(
                {
                    "signature": SIGNATURE,
                    "origin_pattern": "",
                    "groups": copy.deepcopy(CURRENT_GROUPS),
                    "owners": ["new_owner"],
                }
            )

        with (
            patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle", return_value=None),
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as monitor_api,
            patch("apps.log_clustering.handlers.pattern.MonitorApi") as pattern_monitor_api,
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorUtils") as mock_utils,
            patch("apps.log_clustering.handlers.clustering_monitor.LogIndexSet") as mock_index_set,
        ):
            monitor_api.search_user_groups.return_value = []
            monitor_api.save_alarm_strategy_v3.return_value = {"id": 999}
            mock_utils.save_notice_group.side_effect = fake_create_notice_group
            mock_index_set.objects.filter.return_value.first.return_value = SimpleNamespace(index_set_name="test_set")
            pattern_monitor_api.search_user_groups.return_value = [
                {"id": 666, "name": "test_set#1_日志聚类告警组", "bk_biz_id": BK_BIZ_ID}
            ]
            pattern_monitor_api.save_notice_group.side_effect = fake_update_notice_group

            self._run_in_threads([run_enable, run_set_owner])

        exact = ClusteringRemark.objects.get(groups=CURRENT_GROUPS)
        self.assertEqual(exact.strategy_id, 999)
        self.assertTrue(exact.strategy_enabled)
        self.assertEqual(exact.owners, ["new_owner"])
        self.assertEqual(remote_notice_users, [["old_owner"], ["new_owner"]])

    def test_concurrent_clear_owners_rejected_after_strategy_enabled(self):
        build_remark(
            {"service_name": "service_a"},
            remark=[INHERITED_REMARK],
            owners=["old_owner"],
        )
        enable_in_remote = Event()
        clear_errors = []

        def fake_create_notice_group(**kwargs):
            enable_in_remote.set()
            Event().wait(0.08)
            return {"id": 666}

        def run_enable():
            handler = self._build_monitor_handler()
            return handler.save_pattern_strategy(
                "2_bklog.rt",
                {
                    "signature": SIGNATURE,
                    "origin_pattern": "",
                    "groups": copy.deepcopy(CURRENT_GROUPS),
                    "strategy_enabled": True,
                },
            )

        def run_clear_owner():
            enable_in_remote.wait(timeout=5)
            handler = PatternHandler(INDEX_SET_ID, {})
            try:
                handler.set_clustering_owner(
                    {
                        "signature": SIGNATURE,
                        "origin_pattern": "",
                        "groups": copy.deepcopy(CURRENT_GROUPS),
                        "owners": [],
                    }
                )
            except ClusteringOwnersNotExistException as exc:
                clear_errors.append(exc)

        with (
            patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle", return_value=None),
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorApi") as monitor_api,
            patch("apps.log_clustering.handlers.pattern.MonitorApi") as pattern_monitor_api,
            patch("apps.log_clustering.handlers.clustering_monitor.MonitorUtils") as mock_utils,
            patch("apps.log_clustering.handlers.clustering_monitor.LogIndexSet") as mock_index_set,
        ):
            monitor_api.search_user_groups.return_value = []
            monitor_api.save_alarm_strategy_v3.return_value = {"id": 999}
            mock_utils.save_notice_group.side_effect = fake_create_notice_group
            mock_index_set.objects.filter.return_value.first.return_value = SimpleNamespace(index_set_name="test_set")

            self._run_in_threads([run_enable, run_clear_owner])

        self.assertEqual(len(clear_errors), 1)
        exact = ClusteringRemark.objects.get(groups=CURRENT_GROUPS)
        self.assertTrue(exact.strategy_enabled)
        self.assertEqual(exact.owners, ["old_owner"])
        pattern_monitor_api.save_notice_group.assert_not_called()

    def test_set_clustering_owner_uses_monitor_bk_biz_id_and_fails_when_notice_group_missing(self):
        config = ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID)
        config.related_space_pre_bk_biz_id = -99
        config.save(update_fields=["related_space_pre_bk_biz_id"])
        build_remark(
            CURRENT_GROUPS,
            remark=[INHERITED_REMARK],
            owners=["old_owner"],
            strategy_id=999,
            strategy_enabled=True,
            notice_group_id=666,
        )
        handler = PatternHandler(INDEX_SET_ID, {})
        payload = {
            "signature": SIGNATURE,
            "origin_pattern": "",
            "groups": copy.deepcopy(CURRENT_GROUPS),
            "owners": ["new_owner"],
        }
        with (
            self.settings(USE_NEW_MONITOR_APIGATEWAY=True, USE_APIGW=True),
            patch("apps.log_clustering.handlers.pattern.FeatureToggleObject.toggle", return_value=None),
            patch("apps.log_clustering.handlers.pattern.MonitorApi") as mock_api,
        ):
            mock_api.search_user_groups.return_value = [
                {"id": 666, "name": "g", "bk_biz_id": -99, "users": [{"type": "user", "id": "old_owner"}]}
            ]
            mock_api.search_user_group_detail.return_value = {
                "id": 666,
                "name": "g",
                "bk_biz_id": -99,
                "need_duty": False,
                "duty_arranges": [{"users": [{"type": "user", "id": "old_owner"}]}],
                "alert_notice": [],
                "action_notice": [],
            }
            handler.set_clustering_owner(payload)

            self.assertEqual(mock_api.search_user_groups.call_args.args[0]["bk_biz_ids"], [-99])
            self.assertEqual(mock_api.save_notice_group.call_args.kwargs["params"]["bk_biz_id"], -99)

            # 已启用策略查不到通知组时必须明确报错，且本地负责人保持原值不变。
            mock_api.search_user_groups.return_value = []
            with self.assertRaises(ApiResultError):
                handler.set_clustering_owner({**payload, "owners": ["another_owner"]})
            exact = ClusteringRemark.objects.get(groups=CURRENT_GROUPS)
            self.assertEqual(exact.owners, ["new_owner"])

            # 通知组详情缺少通知方式字段导致同步失败时，本地负责人同样不能被提前提交。
            mock_api.search_user_groups.return_value = [
                {"id": 666, "name": "g", "bk_biz_id": -99, "users": [{"type": "user", "id": "new_owner"}]}
            ]
            mock_api.search_user_group_detail.return_value = {"id": 666, "name": "g", "need_duty": False}
            with self.assertRaises(ApiResultError):
                handler.set_clustering_owner({**payload, "owners": ["third_owner"]})
            exact.refresh_from_db()
            self.assertEqual(exact.owners, ["new_owner"])

            # 通知组同步期间并发追加的备注在本地回写 owners 时必须保留。
            def append_concurrent_remark_on_save(params):
                row = ClusteringRemark.objects.get(groups=CURRENT_GROUPS)
                row.remark = [*row.remark, {"username": "other", "create_time": 3000, "remark": "during sync"}]
                row.save(update_fields=["remark"])
                return {"id": 666}

            mock_api.search_user_group_detail.return_value = {
                "id": 666,
                "name": "g",
                "bk_biz_id": -99,
                "need_duty": False,
                "duty_arranges": [{"users": [{"type": "user", "id": "new_owner"}]}],
                "alert_notice": [],
                "action_notice": [],
            }
            mock_api.save_notice_group.side_effect = append_concurrent_remark_on_save
            result = handler.set_clustering_owner({**payload, "owners": ["final_owner"]})
            exact.refresh_from_db()
            self.assertEqual(exact.owners, ["final_owner"])
            self.assertEqual([item["remark"] for item in exact.remark], ["inherited remark", "during sync"])
            self.assertEqual([item["remark"] for item in result["remark"]], ["inherited remark", "during sync"])

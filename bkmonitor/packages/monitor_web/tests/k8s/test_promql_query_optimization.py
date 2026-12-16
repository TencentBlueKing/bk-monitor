"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import re
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from django.conf import settings

try:
    import promql_parser
except ImportError:  # pragma: no cover - optional in slim local venv
    promql_parser = None

from api.unify_query.default import QueryDataByPromqlResource
from bkmonitor.share.api_auth_resource import ApiAuthResource
from monitor_web.k8s.core.meta import (
    K8sClusterMeta,
    K8sContainerMeta,
    K8sIngressMeta,
    K8sNamespaceMeta,
    K8sNodeMeta,
    K8sPodMeta,
    K8sServiceMeta,
    K8sWorkloadMeta,
)
from monitor_web.k8s.core.promql_query import (
    K8S_SHORT_WINDOW_SECONDS,
    _normalize_timestamp_ms,
    format_unify_query_promql_series,
    get_k8s_short_window,
    is_k8s_list_query_optimize_enabled,
    query_k8s_promql_series,
)
from monitor_web.k8s.resources import K8sOverviewResource, ListK8SResources, ResourceTrendResource

CLUSTER_ID = "BCS-K8S-00001"
BIZ_ID = 2
END_TS = 1700604800
LAST_MINUTE_MS = (END_TS // 60 * 60 - 60) * 1000
SEVEN_DAYS = 7 * 86400
FIVE_DAYS = 5 * 86400


def _raw_series(dimensions: dict[str, str], points: list[list[float | int | None]]) -> dict:
    """构造 /query/ts/promql 原始响应行：columns=["_time", "_value"]，values=[[ts_ms, value], ...]。"""
    keys = list(dimensions.keys())
    return {
        "name": "_result0",
        "columns": ["_time", "_value"],
        "types": ["time", "float"],
        "group_keys": keys,
        "group_values": [dimensions[k] for k in keys],
        "values": [[ts, val] for val, ts in points],
    }


def _make_meta(meta_cls, *, optimize_templates: bool = True):
    with patch("api.kubernetes.default.GetClusterInfoFromBcsSpaceResource.request", return_value={}):
        meta = meta_cls(BIZ_ID, CLUSTER_ID)
    meta.use_legacy_promql = not optimize_templates
    return meta


class TestPromqlFormatter(TestCase):
    def test_minute_sampling_preserves_legacy_window_rounding(self):
        meta = _make_meta(K8sContainerMeta)
        meta.set_agg_method("max")
        for seconds, expected in [(0, "1m"), (30, "1m"), (3601, "2h"), (77 * 60, "2h"), (SEVEN_DAYS, "7d")]:
            with self.subTest(seconds=seconds):
                meta.set_agg_interval(END_TS - seconds, END_TS)
                self.assertEqual(meta.subquery_range, f"[{expected}:1m]")

    def test_ascending_sort_negates_the_entire_gauge_difference(self):
        meta = _make_meta(K8sNodeMeta)
        meta.set_agg_method("max")
        meta.set_agg_interval(END_TS - SEVEN_DAYS, END_TS)
        expr = meta.meta_prom_with_node_memory_working_set_bytes
        self.assertEqual(meta.meta_prom_by_sort("node_memory_working_set_bytes", 2), f"topk(2, ({expr}) * -1) * -1")

    def test_short_window_clamps_to_start_time(self):
        self.assertEqual(get_k8s_short_window(END_TS - SEVEN_DAYS, END_TS), (END_TS - K8S_SHORT_WINDOW_SECONDS, END_TS))
        self.assertEqual(get_k8s_short_window(END_TS - 300, END_TS), (END_TS - 300, END_TS))
        self.assertEqual(get_k8s_short_window(END_TS - 600, END_TS), (END_TS - 600, END_TS))

    def test_format_unify_query_promql_series_extracts_dimensions_and_points(self):
        raw = [
            {
                "columns": ["_time", "_value"],
                "group_keys": ["namespace_table0", "pod_name"],
                "group_values": ["ns-a", "pod-a"],
                "values": [
                    [1700000000, 0],
                    [1700000060000, float("nan")],
                    [1700000120000, 12.5],
                ],
            }
        ]
        formatted = format_unify_query_promql_series(raw)
        self.assertEqual(
            formatted,
            [
                {
                    "dimensions": {"namespace": "ns-a", "pod_name": "pod-a"},
                    "datapoints": [
                        [0, 1700000000000],
                        [None, 1700000060000],
                        [12.5, 1700000120000],
                    ],
                }
            ],
        )

    def test_format_unify_query_promql_series_skips_invalid_timestamp(self):
        # 时间戳为 None / 非数值 / NaN 时跳过该点，不抛异常、不污染 datapoints
        raw = [
            {
                "name": "_result0",
                "columns": ["_time", "_value"],
                "group_keys": ["pod_name"],
                "group_values": ["pod-b"],
                "values": [
                    [None, 1.0],
                    ["not-a-number", 2.0],
                    [float("nan"), 3.0],
                    [1700000180000, 4.0],
                ],
            }
        ]
        formatted = format_unify_query_promql_series(raw)
        self.assertEqual(
            formatted,
            [
                {
                    "dimensions": {"pod_name": "pod-b"},
                    "datapoints": [[4.0, 1700000180000]],
                }
            ],
        )

    def test_normalize_timestamp_ms_handles_invalid_values(self):
        self.assertIsNone(_normalize_timestamp_ms(None))
        self.assertIsNone(_normalize_timestamp_ms(""))
        self.assertIsNone(_normalize_timestamp_ms("abc"))
        self.assertIsNone(_normalize_timestamp_ms(float("nan")))
        self.assertIsNone(_normalize_timestamp_ms(float("inf")))
        self.assertEqual(_normalize_timestamp_ms(1700000000), 1700000000000)
        self.assertEqual(_normalize_timestamp_ms("1700000000000"), 1700000000000)
        self.assertEqual(_normalize_timestamp_ms("1700604780.5"), 1700604780500)
        self.assertEqual(_normalize_timestamp_ms(1700604780.5), 1700604780500)
        self.assertEqual(_normalize_timestamp_ms("2023-11-21T12:00:00Z"), 1700568000000)

    def test_format_unify_query_promql_series_rounds_values_to_point_precision(self):
        raw = [
            {
                "columns": ["_time", "_value"],
                "group_keys": ["pod_name"],
                "group_values": ["pod-p"],
                "values": [[1700000000, 12.3456789], [1700000060, float("inf")]],
            }
        ]
        formatted = format_unify_query_promql_series(raw)
        self.assertEqual(formatted[0]["datapoints"][0], [12.345679, 1700000000000])
        self.assertIsNone(formatted[0]["datapoints"][1][0])

    def test_range_decodes_only_the_last_valid_point_before_end(self):
        end = END_TS * 1000
        raw = [
            _raw_series({"pod_name": "a"}, [[9, end - 180000], [0, end - 120000], [None, end - 60000], [2, end]]),
            _raw_series({"pod_name": "b"}, [[1, end]]),
        ]
        result = format_unify_query_promql_series(raw, last_timestamp_ms=end - 60000)
        self.assertEqual(result, [{"dimensions": {"pod_name": "a"}, "datapoints": [[0, end - 120000]]}])

    def test_query_data_by_promql_serializer_accepts_not_time_align(self):
        for payload in (
            {"promql": "up", "start": "100", "end": "200", "step": "60s", "not_time_align": True},
            {"promql": "up", "start": "100", "end": "200", "step": "60s"},
        ):
            serializer = QueryDataByPromqlResource.RequestSerializer(data=payload)
            self.assertTrue(serializer.is_valid(), serializer.errors)
            if "not_time_align" in payload:
                self.assertIs(serializer.validated_data["not_time_align"], True)
            else:
                self.assertNotIn("not_time_align", serializer.validated_data)

    def test_query_k8s_promql_series_propagates_cookies_filter_as_match(self):
        with (
            patch(
                "monitor_web.k8s.core.promql_query.get_cookies_filter",
                return_value={"namespace": "ns-share"},
            ),
            patch(
                "api.unify_query.default.QueryDataByPromqlResource.perform_request", return_value={"series": []}
            ) as mock_uq,
        ):
            query_k8s_promql_series(
                bk_biz_id=BIZ_ID,
                promql="up",
                start_time=END_TS - 600,
                end_time=END_TS,
                step=60,
            )
        req = mock_uq.call_args.args[0]
        self.assertTrue(req["match"])
        self.assertIn("namespace='ns-share'", req["match"])

    def test_range_ends_at_legacy_last_complete_minute(self):
        raw_end = END_TS + 17
        with patch(
            "api.unify_query.default.QueryDataByPromqlResource.perform_request", return_value={"series": []}
        ) as mock_uq:
            query_k8s_promql_series(
                bk_biz_id=BIZ_ID,
                promql="up",
                start_time=raw_end - SEVEN_DAYS,
                end_time=raw_end,
                step=60,
            )
        req = mock_uq.call_args.args[0]
        self.assertNotIn("instant", req)
        self.assertEqual(req["end"], str(raw_end // 60 * 60 - 60))
        self.assertNotIn("not_time_align", req)
        self.assertEqual(req["step"], "60s")
        self.assertEqual(req["bk_biz_ids"], [str(BIZ_ID)])

    def test_query_k8s_promql_series_range_drops_incomplete_minute(self):
        aligned_end = 1700604780  # 60s 整数倍
        start = aligned_end - 600
        raw = {
            "series": [
                _raw_series(
                    {"pod_name": "pod-a"},
                    [[1.0, (aligned_end - 60) * 1000], [2.0, aligned_end * 1000]],
                )
            ]
        }
        with patch("api.unify_query.default.QueryDataByPromqlResource.perform_request", return_value=raw) as mock_uq:
            range_series = query_k8s_promql_series(
                bk_biz_id=BIZ_ID,
                promql="up",
                start_time=start,
                end_time=aligned_end,
                step=60,
            )
        self.assertEqual(range_series[0]["datapoints"], [[1.0, (aligned_end - 60) * 1000]])
        range_req = mock_uq.call_args.args[0]
        self.assertEqual(range_req["end"], str(aligned_end - 60))
        self.assertNotIn("instant", range_req)

    def test_query_k8s_promql_series_sub_step_window_only_evaluates_raw_end(self):
        start = 1700604781
        end = 1700604799  # 窗口 18s < step 60s：不对齐、不丢弃末点
        raw = {"series": [_raw_series({"pod_name": "pod-a"}, [[3.0, end * 1000]])]}
        with patch("api.unify_query.default.QueryDataByPromqlResource.perform_request", return_value=raw) as mock_uq:
            series = query_k8s_promql_series(
                bk_biz_id=BIZ_ID,
                promql="up",
                start_time=start,
                end_time=end,
                step=60,
            )
        req = mock_uq.call_args.args[0]
        self.assertTrue(req["not_time_align"])
        self.assertNotIn("instant", req)
        self.assertEqual(req["start"], str(end))
        self.assertEqual(req["end"], str(end))
        self.assertEqual(series[0]["datapoints"], [[3.0, end * 1000]])


class TestListResourcesPromqlStrategy(TestCase):
    def setUp(self):
        # 该模块为纯 unittest.TestCase，无法使用 Django override_settings，直接在运行时开启灰度
        patcher = patch.object(settings, "K8S_LIST_QUERY_OPTIMIZE_ENABLED", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_sum_short_window_hit_skips_full_window_fallback(self):
        meta = _make_meta(K8sContainerMeta)
        start_ts = END_TS - SEVEN_DAYS
        latest_ms = LAST_MINUTE_MS
        series = [
            _raw_series(
                {
                    "workload_kind": "Deployment",
                    "workload_name": "app",
                    "namespace": "ns-a",
                    "pod_name": f"pod-{i}",
                    "container_name": f"c-{i}",
                },
                [[10.0 + i, latest_ms]],
            )
            for i in range(4)
        ]

        with patch(
            "api.unify_query.default.QueryDataByPromqlResource.perform_request", return_value={"series": series}
        ) as mock_uq:
            result = meta.get_from_promql(
                start_ts,
                END_TS,
                order_by="-container_cpu_usage_seconds_total",
                page_size=4,
                method="sum",
                count_mode="none",
            )

        self.assertEqual(mock_uq.call_count, 1)
        req = mock_uq.call_args.args[0]
        self.assertNotIn("instant", req)
        self.assertEqual(req["step"], "60s")
        self.assertEqual(int(req["end"]) - int(req["start"]) + 60, K8S_SHORT_WINDOW_SECONDS)
        self.assertIn("rate(container_cpu_usage_seconds_total", req["promql"])
        self.assertIn("[1m])[1m:1m]", req["promql"])
        self.assertEqual([obj.name for obj in result], ["c-3", "c-2", "c-1", "c-0"])

    def test_short_window_merges_only_preceding_minutes(self):
        meta = _make_meta(K8sContainerMeta)
        start_ts = END_TS - SEVEN_DAYS
        latest_ms = LAST_MINUTE_MS
        old_ms = (END_TS - 3 * 86400) * 1000

        short_resp = {
            "series": [
                _raw_series(
                    {
                        "workload_kind": "Deployment",
                        "workload_name": "app",
                        "namespace": "ns-a",
                        "pod_name": "pod-1",
                        "container_name": "live-a",
                    },
                    [[50.0, latest_ms]],
                ),
                # 重复同资源名不应被重复计入有效当前数
                _raw_series(
                    {
                        "workload_kind": "Deployment",
                        "workload_name": "app",
                        "namespace": "ns-a",
                        "pod_name": "pod-1",
                        "container_name": "live-a",
                    },
                    [[49.0, latest_ms]],
                ),
            ]
        }
        fallback_resp = {
            "series": [
                _raw_series(
                    {
                        "workload_kind": "Deployment",
                        "workload_name": "app",
                        "namespace": "ns-a",
                        "pod_name": "pod-1",
                        "container_name": "live-a",
                    },
                    [[45.0, latest_ms]],
                ),
                _raw_series(
                    {
                        "workload_kind": "Deployment",
                        "workload_name": "app",
                        "namespace": "ns-a",
                        "pod_name": "pod-old-1",
                        "container_name": "hist-high",
                    },
                    [[80.0, old_ms]],
                ),
                _raw_series(
                    {
                        "workload_kind": "Deployment",
                        "workload_name": "app",
                        "namespace": "ns-a",
                        "pod_name": "pod-old-2",
                        "container_name": "hist-low",
                    },
                    [[20.0, old_ms]],
                ),
            ]
        }

        with patch(
            "api.unify_query.default.QueryDataByPromqlResource.perform_request",
            side_effect=[short_resp, fallback_resp],
        ) as mock_uq:
            result = meta.get_from_promql(
                start_ts,
                END_TS,
                order_by="-container_cpu_usage_seconds_total",
                page_size=2,
                method="sum",
                count_mode="none",
            )

        self.assertEqual(mock_uq.call_count, 2)
        short_req = mock_uq.call_args_list[0].args[0]
        fb_req = mock_uq.call_args_list[1].args[0]
        self.assertEqual(short_req["step"], "60s")
        self.assertEqual(fb_req["step"], "60s")
        self.assertIn("[1m])[1m:1m]", fb_req["promql"])
        self.assertEqual(int(fb_req["end"]) + 60, int(short_req["start"]))
        self.assertNotIn(":]", fb_req["promql"])
        # 当前活跃资源排最前且去重，历史资源紧随其后按值降序
        self.assertEqual([obj.name for obj in result], ["live-a", "hist-high"])

    def test_fallback_preserves_history_order(self):
        meta = _make_meta(K8sContainerMeta)
        start_ts = END_TS - SEVEN_DAYS
        latest_ms = LAST_MINUTE_MS
        recent_stopped_ms = (END_TS - 180) * 1000
        old_ms = (END_TS - 2 * 86400) * 1000

        def _dims(pod: str, container: str) -> dict[str, str]:
            return {
                "workload_kind": "Deployment",
                "workload_name": "app",
                "namespace": "ns-a",
                "pod_name": pod,
                "container_name": container,
            }

        short_resp = {
            "series": [
                _raw_series(_dims("pod-live", "live-a"), [[10.0, latest_ms]]),
                _raw_series(_dims("pod-recent", "recent-high"), [[80.0, recent_stopped_ms]]),
            ]
        }
        # 旧区间的最后一个点也属于历史，按数值和短窗内停报的资源一起排序。
        fallback_resp = {
            "series": [
                _raw_series(_dims("pod-live", "live-a"), [[9.0, latest_ms]]),
                _raw_series(_dims("pod-bucket", "bucket-low"), [[30.0, (END_TS - 720) * 1000]]),
                _raw_series(_dims("pod-old", "old-mid"), [[50.0, old_ms]]),
            ]
        }

        with patch(
            "api.unify_query.default.QueryDataByPromqlResource.perform_request",
            side_effect=[short_resp, fallback_resp],
        ) as mock_uq:
            result = meta.get_from_promql(
                start_ts,
                END_TS,
                order_by="-container_cpu_usage_seconds_total",
                page_size=4,
                method="sum",
                count_mode="none",
            )

        self.assertEqual(mock_uq.call_count, 2)
        self.assertEqual([obj.name for obj in result], ["live-a", "recent-high", "old-mid", "bucket-low"])

    def test_fixed_agg_properties_do_not_pollute_state_or_fallback_stage(self):
        fixed_props = (
            "node_cpu_usage_ratio",
            "node_gpu_usage_ratio",
            "node_gpu_mem_usage_ratio",
            "node_gpu_temperature",
        )
        start_ts = END_TS - SEVEN_DAYS

        for meta_cls in (K8sClusterMeta, K8sNodeMeta):
            for prop in fixed_props:
                with self.subTest(meta=meta_cls.__name__, prop=prop):
                    meta = _make_meta(meta_cls)
                    meta.set_agg_method("sum")
                    meta.set_agg_interval(END_TS - 600, END_TS)
                    _ = getattr(meta, f"meta_prom_with_{prop}")
                    self.assertEqual(meta.method, "sum")
                    self.assertEqual(meta.agg_interval, "1m")
                    self.assertEqual(meta.subquery_range, "[1m:1m]")

        # 触发阶段 2 回退时，阶段 2 的 set_agg_interval 不因属性污染误走 7 天整段聚合
        for prop in ("node_cpu_usage_ratio", "node_gpu_usage_ratio"):
            with self.subTest(fallback_prop=prop):
                meta = _make_meta(K8sNodeMeta)
                observed_stage_states = []
                original_set_agg_interval = meta.set_agg_interval

                def _record_set_agg_interval(*args, **kwargs):
                    original_set_agg_interval(*args, **kwargs)
                    observed_stage_states.append((meta.method, meta.agg_interval))

                with (
                    patch.object(meta, "set_agg_interval", side_effect=_record_set_agg_interval),
                    patch(
                        "api.unify_query.default.QueryDataByPromqlResource.perform_request",
                        side_effect=[{"series": []}, {"series": []}],
                    ) as mock_uq,
                ):
                    meta.get_from_promql(
                        start_ts,
                        END_TS,
                        order_by=f"-{prop}",
                        page_size=20,
                        method="sum",
                        count_mode="none",
                    )

                self.assertEqual(mock_uq.call_count, 2)
                self.assertEqual(observed_stage_states, [("sum", "1m")])
                fb_promql = mock_uq.call_args_list[1].args[0]["promql"]
                self.assertNotIn("7d", fb_promql)

    def test_sum_short_total_window_does_not_fallback_twice(self):
        meta = _make_meta(K8sContainerMeta)
        with patch(
            "api.unify_query.default.QueryDataByPromqlResource.perform_request", return_value={"series": []}
        ) as mock_uq:
            result = meta.get_from_promql(
                END_TS - 300,
                END_TS,
                order_by="-container_cpu_usage_seconds_total",
                page_size=20,
                method="sum",
                count_mode="none",
            )
        self.assertEqual(mock_uq.call_count, 1)
        self.assertEqual(result, [])

    def test_avg_max_min_use_one_three_point_range_with_minute_step(self):
        meta = _make_meta(K8sContainerMeta)
        start_ts = END_TS - FIVE_DAYS
        resp = {
            "series": [
                _raw_series(
                    {
                        "workload_kind": "Deployment",
                        "workload_name": "app",
                        "namespace": "ns-a",
                        "pod_name": "pod-a",
                        "container_name": "c-a",
                    },
                    [[12.3, LAST_MINUTE_MS]],
                )
            ]
        }

        for method in ("avg", "max", "min"):
            with (
                self.subTest(method=method),
                patch(
                    "api.unify_query.default.QueryDataByPromqlResource.perform_request", return_value=resp
                ) as mock_uq,
            ):
                result = meta.get_from_promql(
                    start_ts,
                    END_TS,
                    order_by="-container_cpu_usage_seconds_total",
                    page_size=20,
                    method=method,
                )
                self.assertEqual(mock_uq.call_count, 1)
                req = mock_uq.call_args.args[0]
                self.assertNotIn("instant", req)
                self.assertEqual(req["step"], "60s")
                self.assertEqual(int(req["end"]) - int(req["start"]), 120)
                self.assertIn(f"{method}_over_time(rate(", req["promql"])
                self.assertIn("[1m])[5d:1m]", req["promql"])
                self.assertNotIn("topk(", req["promql"])
                self.assertNotIn(":]", req["promql"])
                self.assertEqual([obj.name for obj in result], ["c-a"])

    def test_count_uses_short_window_and_no_over_time(self):
        meta = _make_meta(K8sContainerMeta)
        resp = {
            "series": [
                _raw_series(
                    {
                        "workload_kind": "Deployment",
                        "workload_name": "app",
                        "namespace": "ns-a",
                        "pod_name": "pod-a",
                        "container_name": "c-a",
                    },
                    [[1, LAST_MINUTE_MS]],
                )
            ]
        }
        with patch("api.unify_query.default.QueryDataByPromqlResource.perform_request", return_value=resp) as mock_uq:
            result = meta.get_from_promql(
                END_TS - SEVEN_DAYS,
                END_TS,
                order_by="-container_memory_working_set_bytes",
                page_size=1,
                method="count",
                count_mode="none",
            )
        self.assertEqual(mock_uq.call_count, 1)
        req = mock_uq.call_args.args[0]
        self.assertNotIn("instant", req)
        self.assertNotIn("_over_time", req["promql"])
        self.assertIn("count by", req["promql"])
        self.assertEqual([obj.name for obj in result], ["c-a"])

    def test_count_fallback_keeps_one_minute_rate(self):
        meta = _make_meta(K8sContainerMeta)
        start_ts = END_TS - SEVEN_DAYS
        old_ms = (END_TS - 3 * 86400) * 1000
        fallback = {
            "series": [
                _raw_series(
                    {
                        "workload_kind": "Deployment",
                        "workload_name": "app",
                        "namespace": "ns-a",
                        "pod_name": "pod-old",
                        "container_name": "c-a",
                    },
                    [[1, old_ms]],
                )
            ]
        }
        with patch(
            "api.unify_query.default.QueryDataByPromqlResource.perform_request",
            side_effect=[{"series": []}, fallback],
        ) as mock_uq:
            result = meta.get_from_promql(
                start_ts,
                END_TS,
                order_by="-container_cpu_usage_seconds_total",
                page_size=2,
                method="count",
                count_mode="none",
            )
        self.assertEqual(mock_uq.call_count, 2)
        fb_req = mock_uq.call_args_list[1].args[0]
        self.assertEqual(fb_req["step"], "60s")
        self.assertIn("rate(container_cpu_usage_seconds_total{", fb_req["promql"])
        self.assertNotIn("[1h])", fb_req["promql"])
        self.assertIn("[1m])", fb_req["promql"])
        self.assertEqual([obj.name for obj in result], ["c-a"])

    def test_gray_disabled_capacity_ratio_keeps_fixed_one_minute_numerator(self):
        meta = _make_meta(K8sNodeMeta, optimize_templates=False)
        start_ts = END_TS - SEVEN_DAYS
        with (
            patch("monitor_web.k8s.core.promql_query.settings") as mock_settings,
            patch(
                "monitor_web.grafana.resources.unify_query.GraphUnifyQueryResource.request", return_value={"series": []}
            ) as mock_graph_uq,
        ):
            mock_settings.K8S_LIST_QUERY_OPTIMIZE_ENABLED = False
            mock_settings.K8S_LIST_QUERY_OPTIMIZE_BIZ_WHITE_LIST = []
            meta.get_from_promql(
                start_ts,
                END_TS,
                order_by="-node_cpu_capacity_ratio",
                page_size=20,
                method="avg",
            )
        req = mock_graph_uq.call_args.args[0]
        promql = req["query_configs"][0]["promql"]
        filter_string = ",".join([meta.filter.filter_string(), 'resource="cpu"'])
        request_expr = meta.pod_requests_with_sidecar_expr(filter_string)
        self.assertIn(f"avg_over_time({request_expr}[1m:])", promql)
        self.assertNotIn(f"avg_over_time({request_expr}[7d", promql)
        self.assertNotIn(f"avg_over_time({request_expr}[1m:1m])", promql)


class TestListAndTrendContract(TestCase):
    column = "container_cpu_usage_seconds_total"
    end = END_TS // 60 * 60

    def setUp(self):
        self.meta = _make_meta(K8sContainerMeta)
        self.params = {
            "bk_biz_id": BIZ_ID,
            "bcs_cluster_id": CLUSTER_ID,
            "resource_type": "container",
            "with_history": True,
            "start_time": self.end - SEVEN_DAYS,
            "end_time": self.end,
            "method": "sum",
            "column": self.column,
            "filter_dict": {},
            "scenario": "performance",
            "query_string": "",
            "page": 1,
            "page_size": 2,
            "order_by": "desc",
            "count_mode": "has_more",
            "include_sort_values": True,
        }
        self.enterContext(patch.object(settings, "K8S_LIST_QUERY_OPTIMIZE_ENABLED", True))
        self.enterContext(patch("monitor_web.k8s.resources.load_resource_meta", return_value=self.meta))
        self.enterContext(
            patch("monitor_web.k8s.resources.GetScenarioMetric.request", return_value={"unit": "core", "name": "CPU"})
        )
        self.db = self.enterContext(patch.object(self.meta, "get_from_meta", return_value=[]))
        self.uq = self.enterContext(patch("api.unify_query.default.QueryDataByPromqlResource.perform_request"))

    def row(self, pod, value, age=60):
        return _raw_series(
            {"namespace": "ns", "pod_name": pod, "container_name": "app"},
            [[value, (self.end - age) * 1000]],
        )

    def test_three_complete_minutes_are_shared_by_sort_and_trend(self):
        # 末点缺失时按分钟回看，旧值仍可参与列表排序，不能无限期当作当前值。
        for method in ("sum", "count", "avg", "min", "max"):
            for age in (60, 120, 180, 240, 540):
                with self.subTest(method=method, age=age):
                    self.uq.reset_mock()
                    self.uq.return_value = {"series": [self.row("a", 0, age)]}
                    params = {**self.params, "method": method, "page_size": 1, "count_mode": "none"}
                    listing = ListK8SResources().perform_request(params)
                    trend = ResourceTrendResource().perform_request({**params, "resource_list": ["ns|a:app"]})
                    self.assertEqual(self.uq.call_count, 2)
                    if age <= 180:
                        self.assertEqual(listing["sort_values"], trend)
                        self.assertEqual(trend[0][self.column]["datapoints"], [[0, (self.end - age) * 1000]])
                    else:
                        self.assertNotIn("sort_values", listing)
                        self.assertEqual(trend[0][self.column]["datapoints"], [])
                        self.assertEqual(listing["items"][0]["pod"], "a")

    def test_latest_valid_point_per_resource_skips_nonfinite_and_incomplete_points(self):
        column = "container_cpu_cfs_throttled_ratio"
        rows = [self.row("a", 2, 180), self.row("b", 7, 180), self.row("c", 4, 240)]
        rows[0]["values"].extend(
            [[(self.end - 120) * 1000, 0], [(self.end - 60) * 1000, float("nan")], [self.end * 1000, 9]]
        )
        rows[1]["values"].extend([[(self.end - 120) * 1000, float("inf")], [(self.end - 60) * 1000, None]])
        self.uq.return_value = {"series": rows}
        for method in ("avg", "min", "max"):
            with self.subTest(method=method):
                self.uq.reset_mock()
                params = {
                    **self.params,
                    "column": column,
                    "method": method,
                    "start_time": self.end - SEVEN_DAYS + 27,
                    "end_time": self.end + 27,
                }
                trends = ResourceTrendResource().perform_request(
                    {**params, "resource_list": ["ns|a:app", "ns|b:app", "ns|c:app"]}
                )
                self.assertEqual(
                    [item[column]["datapoints"] for item in trends],
                    [[[0, (self.end - 120) * 1000]], [[7, (self.end - 180) * 1000]], []],
                )
                self.uq.assert_called_once()
                request = self.uq.call_args.args[0]
                self.assertNotIn("instant", request)
                self.assertEqual((int(request["start"]), int(request["end"])), (self.end - 180, self.end - 60))
                self.assertIn("[7d:1m]", request["promql"])

    def test_reuse_per_resource_when_latest_points_are_staggered(self):
        params = {**self.params, "method": "max"}
        self.uq.return_value = {"series": [self.row("a", 0, 60), self.row("b", 7, 180)]}
        listing = ListK8SResources().perform_request(params)
        self.uq.assert_called_once()
        self.assertFalse(listing["has_more"])
        trend = ResourceTrendResource().perform_request({**params, "resource_list": ["ns|a:app", "ns|b:app"]})
        self.assertEqual(listing["sort_values"], trend)
        self.assertEqual(trend[1][self.column]["datapoints"], [[7, (self.end - 180) * 1000]])

        # 第三个完整分钟入榜、第二个完整分钟落榜时，不能证明入榜值可复用。
        self.uq.return_value = {
            "series": [self.row("a", 0), self.row("b", 7, 180), self.row("c", 5, 120), self.row("d", 4, 120)]
        }
        self.assertNotIn("sort_values", ListK8SResources().perform_request(params))

    def test_fixed_and_joined_columns_find_deleted_resources_when_paging(self):
        for meta_cls, resource_type, scenario, column, dimension in (
            (K8sNodeMeta, "node", "capacity", "node_cpu_usage_ratio", "node"),
            (K8sPodMeta, "pod", "performance", "kube_pod_container_resource_requests_cpu_cores", "pod_name"),
            (K8sPodMeta, "pod", "performance", "kube_pod_cpu_requests_ratio", "pod_name"),
            (K8sPodMeta, "pod", "performance", "kube_pod_memory_limits_ratio", "pod_name"),
        ):
            meta = _make_meta(meta_cls)

            def query(params):
                start, end = int(params["start"]), int(params["end"])
                return {
                    "series": [
                        _raw_series({dimension: name, "namespace": "ns"}, [[value, (self.end - age) * 1000]])
                        for name, age, value in (("live", 60, 2), ("old", 1800, 8))
                        if start <= self.end - age <= end
                    ]
                }

            with (
                self.subTest(column=column),
                patch("monitor_web.k8s.resources.load_resource_meta", return_value=meta),
                patch.object(meta, "get_from_meta", return_value=[]),
            ):
                self.uq.side_effect = query
                params = {
                    **self.params,
                    "method": "avg",
                    "resource_type": resource_type,
                    "column": column,
                    "scenario": scenario,
                    "page_size": 1,
                }
                self.uq.reset_mock()
                first = ListK8SResources().perform_request(params)
                self.assertTrue(first["has_more"])
                self.assertEqual(self.uq.call_count, 2)
                tail, history = [call.args[0] for call in self.uq.call_args_list]
                self.assertEqual(int(history["end"]) + 60, int(tail["start"]))
                self.assertNotIn("[7d:1m]", history["promql"])
                second = ListK8SResources().perform_request({**params, "page": 2})
                self.assertFalse(second["has_more"])
                self.assertEqual([row[resource_type] for row in second["items"]], ["live", "old"])
                self.assertNotIn("sort_values", second)
                total = ListK8SResources().perform_request({**params, "count_mode": "total"})
                self.assertEqual(total["count"], 2)

    def test_total_counts_all_historical_nodes_when_tail_is_empty(self):
        meta = _make_meta(K8sNodeMeta)
        history = [_raw_series({"node": f"n{i}"}, [[i, (self.end - i * 600) * 1000]]) for i in (1, 2, 3)]
        self.uq.side_effect = [{"series": []}, {"series": history}]
        params = {
            **self.params,
            "method": "avg",
            "scenario": "capacity",
            "resource_type": "node",
            "column": "node_cpu_usage_ratio",
            "page_size": 1,
        }
        del params["count_mode"]
        with (
            patch("monitor_web.k8s.resources.load_resource_meta", return_value=meta),
            patch.object(meta, "get_from_meta", return_value=[]),
        ):
            result = ListK8SResources().perform_request(params)
        self.assertEqual(result["count"], 3)
        self.assertEqual([row["node"] for row in result["items"]], ["n1"])
        self.assertNotIn("sort_values", result)

    def test_newest_valid_point_wins_across_series_for_the_same_pod(self):
        meta = _make_meta(K8sPodMeta)
        rows = [
            _raw_series(
                {"namespace": "ns", "pod_name": "p", "workload_kind": "Deployment", "workload_name": workload},
                [[value, (self.end - age) * 1000]],
            )
            for workload, age, value in (("new", 60, 0), ("old", 120, 5), ("missing", 60, None))
        ]
        params = {**self.params, "resource_type": "pod", "resource_list": ["ns|p"]}
        for ordered in (rows, rows[::-1], rows[:2]):
            with patch("monitor_web.k8s.resources.load_resource_meta", return_value=meta):
                self.uq.return_value = {"series": ordered}
                trend = ResourceTrendResource().perform_request(params)
            self.assertEqual(trend[0][self.column]["datapoints"], [[0, (self.end - 60) * 1000]])

    def test_one_more_live_row_skips_history_and_metadata_and_reuses_zero(self):
        self.uq.return_value = {"series": [self.row("a", 0), self.row("b", 2), self.row("c", 1)]}
        result = ListK8SResources().perform_request({**self.params, "order_by": "asc"})
        self.assertTrue(result["has_more"])
        self.assertNotIn("count", result)
        self.assertEqual([v["resource_name"] for v in result["sort_values"]], ["ns|a:app", "ns|c:app"])
        self.assertEqual(result["sort_values"][0][self.column]["datapoints"], [[0, (self.end - 60) * 1000]])
        self.assertTrue(self.uq.call_args.args[0]["promql"].startswith("topk(3,"))
        self.uq.assert_called_once()
        self.db.assert_not_called()

    def test_short_window_can_prove_next_page_without_full_history(self):
        self.uq.return_value = {"series": [self.row("a", 2), self.row("b", 1), self.row("old", 9, 180)]}
        result = ListK8SResources().perform_request(self.params)
        self.assertTrue(result["has_more"])
        self.assertEqual([row["pod"] for row in result["items"]], ["a", "b"])
        self.uq.assert_called_once()
        self.db.assert_not_called()

    def test_exactly_full_page_finds_history_in_last_partial_hour(self):
        recent = {"series": [self.row("a", 3), self.row("b", 2)]}
        past = {"series": [self.row("old", 9, 1800)]}
        self.uq.side_effect = [recent, past, recent, past]
        first = ListK8SResources().perform_request(self.params)
        self.assertTrue(first["has_more"])
        self.assertEqual(len(first["items"]), 2)
        short, previous = [call.args[0] for call in self.uq.call_args_list]
        self.assertEqual(int(previous["end"]) + 60, int(short["start"]))
        self.assertEqual(previous["step"], "60s")
        self.assertLess(int(previous["start"]), self.end - 1800)
        self.assertGreater(int(previous["end"]), self.end - 1800)
        second = ListK8SResources().perform_request({**self.params, "page": 2})
        self.assertFalse(second["has_more"])
        self.assertEqual([item["pod"] for item in second["items"]], ["a", "b", "old"])
        self.assertNotIn("sort_values", second)

    def test_empty_tail_preserves_latest_reporting_group_before_larger_old_values(self):
        past = {"series": [self.row("older", 9, 2400), self.row("latest", 1, 1800)]}
        self.uq.side_effect = [{"series": []}, past]
        result = ListK8SResources().perform_request(self.params)
        self.assertEqual([item["pod"] for item in result["items"]], ["latest", "older"])
        self.assertFalse(result["has_more"])
        self.assertNotIn("sort_values", result)

    def test_chart_top_and_bottom_match_full_range_with_historical_extremes(self):
        # 图表默认按 sum 选资源。全窗口也先取末分钟上报的资源，只有不足才按历史值补位。
        history = [self.row("high", 99, 3600), self.row("low", 0, 3600)]
        active = [self.row("a", 3), self.row("b", 1)]
        for order in ("asc", "desc"):
            for live_count in (0, 1, 2):
                with self.subTest(order=order, live_count=live_count):
                    params = {**self.params, "include_sort_values": False, "order_by": order}
                    live = active[:live_count]
                    self.uq.side_effect = [{"series": live + history}]
                    full = ListK8SResources().perform_request({**params, "count_mode": "total"})
                    self.assertEqual(int(self.uq.call_args.args[0]["start"]), params["start_time"])
                    self.uq.reset_mock()
                    self.uq.side_effect = [{"series": live}, {"series": history}]
                    chart = ListK8SResources().perform_request({**params, "count_mode": "none"})
                    self.assertEqual(chart, {"items": full["items"]})
                    self.assertEqual(self.uq.call_count, 1 if live_count == 2 else 2)
                    if live_count < 2:
                        self.assertEqual(int(self.uq.call_args.args[0]["start"]), params["start_time"])

    def test_chart_and_legacy_count_modes(self):
        self.uq.return_value = {"series": [self.row("a", 2), self.row("b", 1)]}
        chart = ListK8SResources().perform_request({**self.params, "count_mode": "none", "include_sort_values": False})
        self.assertEqual(set(chart), {"items"})
        self.uq.assert_called_once()
        self.db.assert_not_called()
        self.uq.return_value = {"series": [self.row("a", 2), self.row("b", 1), self.row("old", 9, 1800)]}
        params = {k: v for k, v in self.params.items() if k not in {"count_mode", "include_sort_values"}}
        legacy = ListK8SResources().perform_request(params)
        self.assertEqual(legacy, {"count": 3, "items": chart["items"]})
        self.assertEqual(int(self.uq.call_args.args[0]["start"]), self.end - SEVEN_DAYS)

    def test_aggregates_probe_one_more_at_minute_resolution(self):
        self.uq.return_value = {"series": [self.row("a", 2), self.row("b", 1), self.row("c", 3)]}
        result = ListK8SResources().perform_request({**self.params, "method": "max"})
        self.uq.assert_called_once()
        req = self.uq.call_args.args[0]
        self.assertNotIn("instant", req)
        self.assertEqual(req["end"], str(self.end - 60))
        self.assertTrue(req["promql"].startswith("topk(3,"))
        self.assertIn("[1m])[7d:1m]", req["promql"])
        self.assertTrue(result["has_more"])
        self.assertEqual([item["pod"] for item in result["items"]], ["c", "a"])
        self.db.assert_not_called()

    def test_missing_qualified_ids_are_empty_only_for_complete_responses(self):
        params = {**self.params, "resource_list": ["ns|a:app", "ns|b:app"]}
        self.uq.return_value = {"series": []}
        empty = ResourceTrendResource().perform_request(params)
        self.assertEqual([item["resource_name"] for item in empty], params["resource_list"])
        self.assertEqual([item[self.column]["datapoints"] for item in empty], [[], []])
        for flags in (
            {"is_partial": True},
            {"status": {"code": "QUERY_TS_PARTIAL"}},
            {"status": {"series_limit_reached": True}},
        ):
            with self.subTest(flags=flags):
                self.uq.return_value = {"series": [self.row("a", 0)], **flags}
                result = ResourceTrendResource().perform_request(params)
                self.assertEqual([item["resource_name"] for item in result], ["ns|a:app"])
                self.uq.return_value = {"series": [self.row("a", 0), self.row("b", 2)], **flags}
                listing = ListK8SResources().perform_request({**self.params, "method": "max"})
                self.assertNotIn("sort_values", listing)

    def test_gray_off_ignores_optional_fields(self):
        with (
            patch.object(settings, "K8S_LIST_QUERY_OPTIMIZE_ENABLED", False),
            patch.object(settings, "K8S_LIST_QUERY_OPTIMIZE_BIZ_WHITE_LIST", []),
            patch(
                "monitor_web.grafana.resources.unify_query.GraphUnifyQueryResource.request", return_value={"series": []}
            ),
        ):
            self.assertEqual(ListK8SResources().perform_request(self.params), {"count": 0, "items": []})
        self.uq.assert_not_called()


class TestResourceTrendPromqlStrategy(TestCase):
    def setUp(self):
        # 该模块为纯 unittest.TestCase，无法使用 Django override_settings，直接在运行时开启灰度
        patcher = patch.object(settings, "K8S_LIST_QUERY_OPTIMIZE_ENABLED", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_trend_sum_uses_short_window_only_and_handles_empty_or_stale_series(self):
        start_ts = END_TS - SEVEN_DAYS
        latest_ms = LAST_MINUTE_MS
        stale_ms = (END_TS - 300) * 1000
        raw = {
            "series": [
                _raw_series({"namespace": "ns-a", "pod_name": "pod-live"}, [[0, latest_ms]]),
                _raw_series({"namespace": "ns-a", "pod_name": "pod-stale"}, [[42, stale_ms]]),
                _raw_series({"namespace": "ns-a", "pod_name": "pod-empty"}, []),
            ]
        }
        with (
            patch("api.kubernetes.default.GetClusterInfoFromBcsSpaceResource.request", return_value={}),
            patch(
                "monitor_web.k8s.resources.GetScenarioMetric.request",
                return_value={"unit": "bytes", "name": "Memory"},
            ),
            patch("api.unify_query.default.QueryDataByPromqlResource.perform_request", return_value=raw) as mock_uq,
        ):
            trends = ResourceTrendResource().perform_request(
                {
                    "bk_biz_id": BIZ_ID,
                    "bcs_cluster_id": CLUSTER_ID,
                    "resource_type": "pod",
                    "scenario": "performance",
                    "resource_list": ["ns-a|pod-live", "ns-a|pod-stale", "ns-a|pod-empty"],
                    "start_time": start_ts,
                    "end_time": END_TS,
                    "method": "sum",
                    "filter_dict": {},
                    "column": "container_memory_working_set_bytes",
                }
            )

        self.assertEqual(mock_uq.call_count, 1)
        req = mock_uq.call_args.args[0]
        self.assertNotIn("instant", req)
        self.assertEqual(req["step"], "60s")
        self.assertEqual(int(req["end"]) - int(req["start"]), 120)
        by_name = {item["resource_name"]: item["container_memory_working_set_bytes"]["datapoints"] for item in trends}
        self.assertEqual(by_name["ns-a|pod-live"], [[0, latest_ms]])
        self.assertEqual(by_name["ns-a|pod-stale"], [])
        self.assertEqual(by_name["ns-a|pod-empty"], [])

    def test_trend_avg_preserves_long_inner_window_and_three_minute_outer_range(self):
        start_ts = END_TS - SEVEN_DAYS
        raw = {
            "series": [
                _raw_series(
                    {"namespace": "ns-a", "pod_name": "pod-a", "container_name": "c-a"},
                    [[0.25, LAST_MINUTE_MS]],
                )
            ]
        }
        with (
            patch("api.kubernetes.default.GetClusterInfoFromBcsSpaceResource.request", return_value={}),
            patch(
                "monitor_web.k8s.resources.GetScenarioMetric.request",
                return_value={"unit": "cores", "name": "CPU"},
            ),
            patch("api.unify_query.default.QueryDataByPromqlResource.perform_request", return_value=raw) as mock_uq,
        ):
            trends = ResourceTrendResource().perform_request(
                {
                    "bk_biz_id": BIZ_ID,
                    "bcs_cluster_id": CLUSTER_ID,
                    "resource_type": "container",
                    "scenario": "performance",
                    "resource_list": ["ns-a|pod-a:c-a"],
                    "start_time": start_ts,
                    "end_time": END_TS,
                    "method": "avg",
                    "filter_dict": {},
                    "column": "container_cpu_usage_seconds_total",
                }
            )

        self.assertEqual(mock_uq.call_count, 1)
        req = mock_uq.call_args.args[0]
        self.assertNotIn("instant", req)
        self.assertEqual(req["step"], "60s")
        self.assertIn("[1m])[7d:1m]", req["promql"])
        self.assertEqual(int(req["end"]), END_TS // 60 * 60 - 60)
        self.assertNotIn(":]", req["promql"])
        self.assertEqual(trends[0]["container_cpu_usage_seconds_total"]["datapoints"], [[0.25, LAST_MINUTE_MS]])

    def test_resource_trend_inherits_k8s_overview_resource_and_checks_token_permission(self):
        self.assertTrue(issubclass(ResourceTrendResource, ApiAuthResource))
        self.assertTrue(issubclass(ResourceTrendResource, K8sOverviewResource))
        fake_request = object()
        payload = {
            "bk_biz_id": BIZ_ID,
            "bcs_cluster_id": CLUSTER_ID,
            "column": "container_cpu_usage_seconds_total",
            "resource_type": "pod",
            "method": "sum",
            "resource_list": ["ns-a|pod-a"],
            "start_time": END_TS - 600,
            "end_time": END_TS,
            "filter_dict": {},
        }
        with (
            patch("bkmonitor.share.api_auth_resource.get_request", return_value=fake_request),
            patch("bkmonitor.share.api_auth_resource.check_api_permission") as mock_check_perm,
        ):
            validated = ResourceTrendResource().validate_request_data(payload)

        expected_auth_data = {**payload, "type": "overview"}
        mock_check_perm.assert_called_once_with(fake_request, expected_auth_data)
        self.assertEqual(validated["bcs_cluster_id"], CLUSTER_ID)

    def test_gray_switch_controls_global_whitelist_and_legacy_fallback(self):
        with patch("monitor_web.k8s.core.promql_query.settings") as mock_settings:
            mock_settings.K8S_LIST_QUERY_OPTIMIZE_ENABLED = True
            mock_settings.K8S_LIST_QUERY_OPTIMIZE_BIZ_WHITE_LIST = []
            self.assertTrue(is_k8s_list_query_optimize_enabled(BIZ_ID))

            mock_settings.K8S_LIST_QUERY_OPTIMIZE_ENABLED = False
            mock_settings.K8S_LIST_QUERY_OPTIMIZE_BIZ_WHITE_LIST = [99]
            self.assertFalse(is_k8s_list_query_optimize_enabled(BIZ_ID))
            self.assertTrue(is_k8s_list_query_optimize_enabled(99))
            self.assertTrue(is_k8s_list_query_optimize_enabled("99"))

        # 配置项缺失（例如升级后未下发动态配置）时应默认关闭，保持旧链路
        with patch("monitor_web.k8s.core.promql_query.settings", SimpleNamespace()):
            self.assertFalse(is_k8s_list_query_optimize_enabled(BIZ_ID))

        meta = _make_meta(K8sContainerMeta)
        start_ts = END_TS - FIVE_DAYS
        legacy_series = [
            {
                "dimensions": {
                    "workload_kind": "Deployment",
                    "workload_name": "app",
                    "namespace": "ns-a",
                    "pod_name": "pod-a",
                    "container_name": "c-a",
                },
                "datapoints": [[0.5, LAST_MINUTE_MS]],
            }
        ]
        with (
            patch("monitor_web.k8s.core.promql_query.settings") as mock_settings,
            patch("monitor_web.grafana.resources.unify_query.GraphUnifyQueryResource.request") as mock_graph_uq,
            patch("api.unify_query.default.QueryDataByPromqlResource.request") as mock_promql_uq,
        ):
            mock_settings.K8S_LIST_QUERY_OPTIMIZE_ENABLED = False
            mock_settings.K8S_LIST_QUERY_OPTIMIZE_BIZ_WHITE_LIST = []
            mock_graph_uq.return_value = {"series": legacy_series}

            objs = meta.get_from_promql(
                start_ts, END_TS, order_by="-container_cpu_usage_seconds_total", page_size=20, method="sum"
            )
            self.assertEqual(len(objs), 1)
            mock_promql_uq.assert_not_called()
            mock_graph_uq.assert_called_once()
            legacy_req = mock_graph_uq.call_args.args[0]
            self.assertEqual(legacy_req["start_time"], start_ts)
            self.assertEqual(legacy_req["end_time"], END_TS)
            self.assertEqual(legacy_req["type"], "range")
            self.assertEqual(legacy_req["query_configs"][0]["interval"], 60)

            mock_graph_uq.reset_mock()
            with (
                patch("monitor_web.k8s.resources.load_resource_meta", return_value=_make_meta(K8sContainerMeta)),
                patch(
                    "monitor_web.k8s.resources.GetScenarioMetric.request",
                    return_value={"unit": "core", "name": "CPU"},
                ),
            ):
                trends = ResourceTrendResource().perform_request(
                    {
                        "bk_biz_id": BIZ_ID,
                        "bcs_cluster_id": CLUSTER_ID,
                        "resource_type": "container",
                        "scenario": "performance",
                        "resource_list": ["ns-a|pod-a:c-a"],
                        "start_time": start_ts,
                        "end_time": END_TS,
                        "method": "avg",
                        "filter_dict": {},
                        "column": "container_cpu_usage_seconds_total",
                    }
                )
            self.assertEqual(len(trends), 1)
            mock_promql_uq.assert_not_called()
            mock_graph_uq.assert_called_once()
            trend_req = mock_graph_uq.call_args.args[0]
            self.assertEqual(trend_req["start_time"], start_ts)
            self.assertEqual(trend_req["end_time"], END_TS)
            self.assertEqual(trend_req["type"], "range")
            self.assertEqual(trend_req["query_configs"][0]["interval"], 60)

    def test_trend_reads_gray_switch_once_per_request(self):
        start_ts = END_TS - FIVE_DAYS
        meta = _make_meta(K8sContainerMeta)
        series_resp = {
            "series": [
                _raw_series(
                    {"namespace": "ns-a", "pod_name": "pod-a", "container_name": "c-a"},
                    [[0.5, LAST_MINUTE_MS]],
                )
            ]
        }
        with (
            patch("monitor_web.k8s.resources.is_k8s_list_query_optimize_enabled", side_effect=[True, False]) as mock_sw,
            patch("monitor_web.k8s.resources.load_resource_meta", return_value=meta),
            patch("monitor_web.k8s.resources.GetScenarioMetric.request", return_value={"unit": "", "name": ""}),
            patch("api.unify_query.default.QueryDataByPromqlResource.request", return_value=series_resp) as mock_uq,
            patch("monitor_web.grafana.resources.unify_query.GraphUnifyQueryResource.request") as mock_legacy,
        ):
            trends = ResourceTrendResource().perform_request(
                {
                    "bk_biz_id": BIZ_ID,
                    "bcs_cluster_id": CLUSTER_ID,
                    "resource_type": "container",
                    "scenario": "performance",
                    "resource_list": ["ns-a|pod-a:c-a"],
                    "start_time": start_ts,
                    "end_time": END_TS,
                    "method": "avg",
                    "filter_dict": {},
                    "column": "container_cpu_usage_seconds_total",
                }
            )
        mock_sw.assert_called_once_with(BIZ_ID)
        mock_uq.assert_called_once()
        mock_legacy.assert_not_called()
        self.assertEqual(len(trends), 1)
        self.assertEqual(trends[0]["container_cpu_usage_seconds_total"]["datapoints"], [[0.5, LAST_MINUTE_MS]])

    def test_trend_restores_meta_legacy_flag_after_request(self):
        meta = _make_meta(K8sContainerMeta, optimize_templates=False)
        self.assertTrue(meta.use_legacy_promql)
        start_ts = END_TS - 600
        payload = {
            "bk_biz_id": BIZ_ID,
            "bcs_cluster_id": CLUSTER_ID,
            "resource_type": "container",
            "scenario": "performance",
            "resource_list": ["ns-a|pod-a:c-a"],
            "start_time": start_ts,
            "end_time": END_TS,
            "method": "sum",
            "filter_dict": {},
            "column": "container_cpu_usage_seconds_total",
        }
        series_resp = {
            "series": [
                _raw_series(
                    {"namespace": "ns-a", "pod_name": "pod-a", "container_name": "c-a"},
                    [[0.5, LAST_MINUTE_MS]],
                )
            ]
        }
        with (
            patch("monitor_web.k8s.resources.load_resource_meta", return_value=meta),
            patch("monitor_web.k8s.resources.GetScenarioMetric.request", return_value={"unit": "", "name": ""}),
            patch("api.unify_query.default.QueryDataByPromqlResource.request", return_value=series_resp),
        ):
            ResourceTrendResource().perform_request(payload)
        self.assertTrue(meta.use_legacy_promql)

        with (
            patch("monitor_web.k8s.resources.load_resource_meta", return_value=meta),
            patch("monitor_web.k8s.resources.GetScenarioMetric.request", side_effect=RuntimeError("boom")),
        ):
            with self.assertRaises(RuntimeError):
                ResourceTrendResource().perform_request(payload)
        self.assertTrue(meta.use_legacy_promql)

    def test_trend_chooses_recent_minute_independently_per_resource(self):
        start_ts = END_TS - FIVE_DAYS
        meta = _make_meta(K8sContainerMeta)
        series_resp = {
            "series": [
                _raw_series(
                    {"namespace": "ns-a", "pod_name": "pod-a", "container_name": "c-a"},
                    [[0.3, LAST_MINUTE_MS - 120000]],
                ),
                _raw_series(
                    {"namespace": "ns-a", "pod_name": "pod-b", "container_name": "c-b"},
                    [[0.7, LAST_MINUTE_MS]],
                ),
            ]
        }
        column = "container_cpu_usage_seconds_total"
        with (
            patch("monitor_web.k8s.resources.load_resource_meta", return_value=meta),
            patch("monitor_web.k8s.resources.GetScenarioMetric.request", return_value={"unit": "", "name": ""}),
            patch("api.unify_query.default.QueryDataByPromqlResource.request", return_value=series_resp),
        ):
            trends = ResourceTrendResource().perform_request(
                {
                    "bk_biz_id": BIZ_ID,
                    "bcs_cluster_id": CLUSTER_ID,
                    "resource_type": "container",
                    "scenario": "performance",
                    "resource_list": ["ns-a|pod-a:c-a", "ns-a|pod-b:c-b"],
                    "start_time": start_ts,
                    "end_time": END_TS,
                    "method": "avg",
                    "filter_dict": {},
                    "column": column,
                }
            )
        by_res = {item["resource_name"]: item[column]["datapoints"] for item in trends}
        self.assertEqual(by_res["ns-a|pod-a:c-a"], [[0.3, LAST_MINUTE_MS - 120000]])
        self.assertEqual(by_res["ns-a|pod-b:c-b"], [[0.7, LAST_MINUTE_MS]])

    def test_trend_legacy_endpoint_keeps_trailing_null_semantics(self):
        start_ts = END_TS - FIVE_DAYS
        latest_ms = END_TS * 1000
        old_ms = (END_TS - 600) * 1000
        legacy_series = {
            "series": [
                {
                    "dimensions": {"namespace": "ns-a", "pod_name": "pod-live"},
                    "datapoints": [[5, latest_ms]],
                },
                {
                    "dimensions": {"namespace": "ns-a", "pod_name": "pod-stale"},
                    "datapoints": [[7, old_ms], [None, latest_ms]],
                },
            ]
        }
        with (
            patch("monitor_web.k8s.resources.is_k8s_list_query_optimize_enabled", return_value=False),
            patch(
                "monitor_web.k8s.resources.load_resource_meta",
                return_value=_make_meta(K8sPodMeta, optimize_templates=False),
            ),
            patch(
                "monitor_web.k8s.resources.GetScenarioMetric.request",
                return_value={"unit": "bytes", "name": "Memory"},
            ),
            patch(
                "monitor_web.grafana.resources.unify_query.GraphUnifyQueryResource.request",
                return_value=legacy_series,
            ) as mock_graph_uq,
        ):
            trends = ResourceTrendResource().perform_request(
                {
                    "bk_biz_id": BIZ_ID,
                    "bcs_cluster_id": CLUSTER_ID,
                    "resource_type": "pod",
                    "scenario": "performance",
                    "resource_list": ["ns-a|pod-live", "ns-a|pod-stale"],
                    "start_time": start_ts,
                    "end_time": END_TS,
                    "method": "sum",
                    "filter_dict": {},
                    "column": "container_memory_working_set_bytes",
                }
            )
        mock_graph_uq.assert_called_once()
        by_name = {item["resource_name"]: item["container_memory_working_set_bytes"]["datapoints"] for item in trends}
        self.assertEqual(by_name["ns-a|pod-live"], [[5, latest_ms]])
        self.assertEqual(by_name["ns-a|pod-stale"], [[None, latest_ms]])


class TestPromqlTemplatesSyntaxAndSemantics(TestCase):
    """校验全部资源类型 × 聚合方法 × 代表指标生成的 PromQL 括号平衡、区间合法且无无步长子查询。"""

    RANGE_BRACKET_RE = re.compile(r"\[([^\]]+)\]")
    VALID_RANGE_RE = re.compile(r"^\d+(ms|s|m|h|d|w|y)(:\d+(ms|s|m|h|d|w|y))?$")

    def _assert_valid_promql_structure(self, promql: str):
        self.assertNotIn(":]", promql, f"Unexpected empty subquery step in: {promql}")
        # 校验 () / {} / [] 严格平衡
        pairs = {")": "(", "}": "{", "]": "["}
        stack = []
        in_str = False
        escaped = False
        for ch in promql:
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch in "({[":
                stack.append(ch)
            elif ch in ")}]":
                self.assertTrue(stack and stack[-1] == pairs[ch], f"Unbalanced bracket {ch} in: {promql}")
                stack.pop()
        self.assertFalse(in_str, f"Unterminated string in: {promql}")
        self.assertEqual(stack, [], f"Unclosed brackets {stack} in: {promql}")
        # 校验所有 [range] / [range:step] 均为合法 PromQL duration，无空格或空步长
        for match in self.RANGE_BRACKET_RE.finditer(promql):
            self.assertRegex(match.group(1), self.VALID_RANGE_RE, f"Invalid range [{match.group(1)}] in: {promql}")
        if promql_parser is not None:
            self.assertIsNotNone(promql_parser.parse(promql))

    def test_all_resource_types_and_methods_generate_valid_promql_without_empty_subquery_step(self):
        cases = [
            (
                K8sContainerMeta,
                [
                    "container_cpu_usage_seconds_total",
                    "container_memory_working_set_bytes",
                    "container_cpu_cfs_throttled_ratio",
                    "kube_pod_cpu_requests_ratio",
                    "kube_pod_memory_limits_ratio",
                    "container_gpu_utilization",
                ],
            ),
            (
                K8sPodMeta,
                [
                    "container_cpu_usage_seconds_total",
                    "container_memory_working_set_bytes",
                    "container_cpu_cfs_throttled_ratio",
                    "nw_container_network_receive_bytes_total",
                    "node_boot_time_seconds",
                ],
            ),
            (
                K8sWorkloadMeta,
                [
                    "container_cpu_usage_seconds_total",
                    "container_memory_working_set_bytes",
                    "container_cpu_cfs_throttled_ratio",
                ],
            ),
            (
                K8sNamespaceMeta,
                [
                    "container_cpu_usage_seconds_total",
                    "container_memory_working_set_bytes",
                    "container_cpu_cfs_throttled_ratio",
                    "nw_container_network_receive_bytes_total",
                    "container_gpu_utilization",
                ],
            ),
            (
                K8sNodeMeta,
                [
                    "node_cpu_seconds_total",
                    "node_boot_time_seconds",
                    "node_cpu_capacity_ratio",
                    "node_memory_capacity_ratio",
                    "node_memory_working_set_bytes",
                    "node_gpu_mem_used",
                    "node_gpu_anomaly_count",
                ],
            ),
            (
                K8sClusterMeta,
                [
                    "node_cpu_seconds_total",
                    "node_boot_time_seconds",
                    "node_cpu_capacity_ratio",
                    "node_memory_capacity_ratio",
                    "node_memory_working_set_bytes",
                    "node_gpu_mem_used",
                    "node_gpu_anomaly_count",
                ],
            ),
            (K8sServiceMeta, ["nw_container_network_receive_bytes_total"]),
            (K8sIngressMeta, ["nw_container_network_receive_bytes_total"]),
        ]

        start_ts = END_TS - SEVEN_DAYS
        for meta_cls, metrics in cases:
            for method in ("sum", "avg", "max", "min", "count"):
                for metric in metrics:
                    with self.subTest(meta=meta_cls.__name__, method=method, metric=metric):
                        meta = _make_meta(meta_cls)
                        meta.set_agg_method(method)
                        meta.set_agg_interval(start_ts, END_TS)
                        promql = meta.meta_prom_by_sort(order_by=f"-{metric}", page_size=20)
                        self._assert_valid_promql_structure(promql)

    def test_gauge_and_composite_both_use_minute_grid(self):
        start_ts = END_TS - SEVEN_DAYS

        # 与原查询一致，裸 gauge 也在分钟网格采样。
        for meta_cls, metric in (
            (K8sContainerMeta, "container_memory_working_set_bytes"),
            (K8sWorkloadMeta, "container_memory_working_set_bytes"),
            (K8sNamespaceMeta, "container_memory_working_set_bytes"),
            (K8sNodeMeta, "node_boot_time_seconds"),
            (K8sClusterMeta, "node_boot_time_seconds"),
        ):
            meta = _make_meta(meta_cls)
            meta.set_agg_method("avg")
            meta.set_agg_interval(start_ts, END_TS)
            promql = getattr(meta, f"meta_prom_with_{metric}")
            self.assertIn("[7d:1m]", promql)
            self._assert_valid_promql_structure(promql)

        # 复合表达式（pod_memory_usage、gpu_or）：保留显式步长子查询 [7d:1m]
        for meta_cls, metric in (
            (K8sPodMeta, "container_memory_working_set_bytes"),
            (K8sNamespaceMeta, "container_gpu_utilization"),
            (K8sNodeMeta, "node_gpu_mem_used"),
        ):
            meta = _make_meta(meta_cls)
            meta.set_agg_method("avg")
            meta.set_agg_interval(start_ts, END_TS)
            promql = getattr(meta, f"meta_prom_with_{metric}")
            self.assertIn("[7d:1m]", promql)
            self._assert_valid_promql_structure(promql)

    def test_capacity_ratio_numerator_keeps_fixed_one_minute_window(self):
        start_ts = END_TS - SEVEN_DAYS
        for meta_cls in (K8sNodeMeta, K8sClusterMeta):
            for metric, resource in (
                ("node_cpu_capacity_ratio", "cpu"),
                ("node_memory_capacity_ratio", "memory"),
            ):
                for method in ("sum", "avg", "max", "min", "count"):
                    with self.subTest(meta=meta_cls.__name__, metric=metric, method=method):
                        meta = _make_meta(meta_cls)
                        meta.set_agg_method(method)
                        meta.set_agg_interval(start_ts, END_TS)
                        promql = getattr(meta, f"meta_prom_with_{metric}")
                        filter_string = ",".join([meta.filter.filter_string(), f'resource="{resource}"'])
                        request_expr = meta.pod_requests_with_sidecar_expr(filter_string)
                        self.assertIn(f"_over_time({request_expr}[1m:1m])", promql)
                        self.assertNotIn(f"_over_time({request_expr}[7d", promql)
                        self._assert_valid_promql_structure(promql)

    def test_gpu_anomaly_baseline_uses_fixed_step_in_optimized_templates(self):
        start_ts = END_TS - SEVEN_DAYS
        for meta_cls in (K8sNodeMeta, K8sClusterMeta):
            with self.subTest(meta=meta_cls.__name__):
                meta = _make_meta(meta_cls)
                meta.set_agg_method("avg")
                meta.set_agg_interval(start_ts, END_TS)
                promql = meta.meta_prom_with_node_gpu_anomaly_count
                self.assertIn("[1d:1m]", promql)
                self.assertNotIn("[1d:1h]", promql)
                self._assert_valid_promql_structure(promql)

    def test_legacy_templates_match_baseline_when_gray_disabled(self):
        start_ts = END_TS - SEVEN_DAYS

        # 容量比分子：旧模板固定 [1m:] 窗口，不随 agg_interval 放大
        for meta_cls in (K8sNodeMeta, K8sClusterMeta):
            for metric, resource in (
                ("node_cpu_capacity_ratio", "cpu"),
                ("node_memory_capacity_ratio", "memory"),
            ):
                for method in ("sum", "avg", "max", "min", "count"):
                    with self.subTest(meta=meta_cls.__name__, metric=metric, method=method):
                        meta = _make_meta(meta_cls, optimize_templates=False)
                        meta.set_agg_method(method)
                        meta.set_agg_interval(start_ts, END_TS)
                        promql = getattr(meta, f"meta_prom_with_{metric}")
                        filter_string = ",".join([meta.filter.filter_string(), f'resource="{resource}"'])
                        request_expr = meta.pod_requests_with_sidecar_expr(filter_string)
                        self.assertIn(f"{meta.agg_method}_over_time({request_expr}[1m:])", promql)
                        self.assertNotIn(f"_over_time({request_expr}[7d", promql)
                        self.assertNotIn("[1m:1m]", promql)

        # 裸 gauge 保持 [agg_interval:] 子查询，速率窗口保持 1m
        container = _make_meta(K8sContainerMeta, optimize_templates=False)
        container.set_agg_method("avg")
        container.set_agg_interval(start_ts, END_TS)
        memory_promql = container.meta_prom_with_container_memory_working_set_bytes
        self.assertIn("[7d:]", memory_promql)
        self.assertNotIn("[7d:1m]", memory_promql)
        self.assertNotIn("[7d]", memory_promql)
        cpu_promql = container.meta_prom_with_container_cpu_usage_seconds_total
        self.assertIn("[1m])[7d:]", cpu_promql)
        self.assertNotIn("[7d:1h]", cpu_promql)

        # 复合表达式保持 [agg_interval:] 子查询
        pod = _make_meta(K8sPodMeta, optimize_templates=False)
        pod.set_agg_method("avg")
        pod.set_agg_interval(start_ts, END_TS)
        pod_memory_promql = pod.meta_prom_with_container_memory_working_set_bytes
        self.assertIn("[7d:]", pod_memory_promql)
        self.assertNotIn("[7d:1m]", pod_memory_promql)

        # GPU 掉卡基线保持 [1d:]
        for meta_cls in (K8sNodeMeta, K8sClusterMeta):
            meta = _make_meta(meta_cls, optimize_templates=False)
            meta.set_agg_method("avg")
            meta.set_agg_interval(start_ts, END_TS)
            promql = meta.meta_prom_with_node_gpu_anomaly_count
            self.assertIn("[1d:]", promql)
            self.assertNotIn("[1d:1m]", promql)

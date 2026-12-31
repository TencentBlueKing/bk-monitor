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
import threading
from unittest import TestCase
from unittest.mock import MagicMock, patch

try:
    import promql_parser
except ImportError:  # pragma: no cover - optional in slim local venv
    promql_parser = None

from api.unify_query.default import QueryDataByPromqlResource
from bkmonitor.share.api_auth_resource import ApiAuthResource
from django.test import override_settings
from monitor_web.k8s.core import promql_query
from monitor_web.k8s.core.filters import load_resource_filter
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
    query_history_windows,
    query_k8s_promql_series,
)
from monitor_web.k8s.resources import K8sOverviewResource, ListK8SResources, ResourceTrendResource

CLUSTER_ID = "BCS-K8S-00001"
BIZ_ID = 2
END_TS = 1700604800
LAST_MINUTE_MS = (END_TS // 60 * 60 - 60) * 1000
ONE_DAY = 86400
SEVEN_DAYS = 7 * ONE_DAY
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


def _range_query(*rows):
    """按实际查询边界返回构造的分钟点，避免跨段重复返回同一批数据。"""

    def query(params):
        start, end = int(params["start"]) * 1000, int(params["end"]) * 1000
        series = []
        for row in rows:
            values = [point for point in row["values"] if start <= point[0] <= end]
            if values:
                series.append({**row, "values": values})
        return {"series": series}

    return query


def _make_meta(meta_cls):
    with patch("api.kubernetes.default.GetClusterInfoFromBcsSpaceResource.request", return_value={}):
        return meta_cls(BIZ_ID, CLUSTER_ID)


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
                    [[45.0, old_ms]],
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
            side_effect=_range_query(*short_resp["series"], *fallback_resp["series"]),
        ) as mock_uq:
            result = meta.get_from_promql(
                start_ts,
                END_TS,
                order_by="-container_cpu_usage_seconds_total",
                page_size=2,
                method="sum",
                count_mode="none",
            )

        self.assertEqual(mock_uq.call_count, 8)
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
                _raw_series(_dims("pod-live", "live-a"), [[9.0, old_ms]]),
                _raw_series(_dims("pod-bucket", "bucket-low"), [[30.0, (END_TS - 720) * 1000]]),
                _raw_series(_dims("pod-old", "old-mid"), [[50.0, old_ms]]),
            ]
        }

        with patch(
            "api.unify_query.default.QueryDataByPromqlResource.perform_request",
            side_effect=_range_query(*short_resp["series"], *fallback_resp["series"]),
        ) as mock_uq:
            result = meta.get_from_promql(
                start_ts,
                END_TS,
                order_by="-container_cpu_usage_seconds_total",
                page_size=4,
                method="sum",
                count_mode="none",
            )

        self.assertEqual(mock_uq.call_count, 8)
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
                        return_value={"series": []},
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

                self.assertEqual(mock_uq.call_count, 8)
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
            side_effect=_range_query(*fallback["series"]),
        ) as mock_uq:
            result = meta.get_from_promql(
                start_ts,
                END_TS,
                order_by="-container_cpu_usage_seconds_total",
                page_size=2,
                method="count",
                count_mode="none",
            )
        self.assertEqual(mock_uq.call_count, 8)
        fb_req = mock_uq.call_args_list[1].args[0]
        self.assertEqual(fb_req["step"], "60s")
        self.assertIn("rate(container_cpu_usage_seconds_total{", fb_req["promql"])
        self.assertNotIn("[1h])", fb_req["promql"])
        self.assertIn("[1m])", fb_req["promql"])
        self.assertEqual([obj.name for obj in result], ["c-a"])


class TestNamespaceHistory(TestCase):
    column = "nw_container_network_receive_bytes_total"
    end = END_TS // 60 * 60
    boundary = end - K8S_SHORT_WINDOW_SECONDS - ONE_DAY

    def setUp(self):
        self.meta = _make_meta(K8sNamespaceMeta)
        self.uq = self.enterContext(patch("api.unify_query.default.QueryDataByPromqlResource.perform_request"))
        self.uq.side_effect = self.query
        self.data = [("a", 0, 60), ("a", 1, 3600)]
        self.probe = {}
        self.recent = {}
        self.calls = []
        self.markers = None

    def query(self, params):
        self.calls.append(params)
        start, end = int(params["start"]), int(params["end"])
        if params["promql"].startswith("absent_over_time"):
            if isinstance(self.probe, Exception):
                raise self.probe
            markers = self.markers if self.markers is not None else range(start, end + 1, ONE_DAY)
            series = [_raw_series({}, [[1, ts * 1000] for ts in markers])]
            return {"series": series, "result_table_id": ["table"], "is_partial": False, **self.probe}

        self.assertEqual(params["step"], "60s")
        self.assertNotIn("namespace!~", params["promql"])
        return {
            "result_table_id": ["table"],
            "is_partial": False,
            "series": [
                _raw_series({"namespace": name}, [[value, (self.end - age) * 1000]])
                for name, value, age in self.data
                if start <= self.end - age <= end
            ],
            **(self.recent if start == self.boundary else {}),
        }

    def listing(self, days=7, **kwargs):
        self.calls.clear()
        options = {"page_size": 2, "method": "sum", "count_mode": "has_more", "order_by": "-" + self.column}
        values = self.meta.get_from_promql(self.end - days * ONE_DAY + 17, self.end + 17, **{**options, **kwargs})
        return [v.namespace for v in values]

    def test_active_namespaces_only_skip_confirmed_days_and_reuse_zero(self):
        for days in (7, 30):
            with self.subTest(days=days):
                latest = []
                self.assertEqual(self.listing(days, sort_series=latest), ["a"])
                self.assertEqual(latest[0]["datapoints"], [[0, (self.end - 60) * 1000]])
                tail, recent, probe = self.calls
                self.assertEqual(int(tail["start"]), self.end - K8S_SHORT_WINDOW_SECONDS)
                self.assertEqual(int(recent["end"]) + 60, int(tail["start"]))
                self.assertEqual(int(probe["end"]), int(recent["start"]))
                self.assertEqual(int(probe["start"]), self.end - (days - 1) * ONE_DAY - K8S_SHORT_WINDOW_SECONDS)
                self.assertEqual(probe["step"], "86400s")
                self.assertTrue(probe["not_time_align"])
                self.assertFalse(probe.get("reference"))
                self.assertIn('namespace!~"^(a)$"', probe["promql"])
                self.assertIn("[86580s]", probe["promql"])
                self.assertIn("container_network_receive_bytes_total{", probe["promql"])
                self.assertIn(CLUSTER_ID, probe["promql"])
                self.assertEqual(probe["match"], tail["match"])

    def test_unknown_days_keep_original_topk_and_historical_extremes(self):
        # 若排除 a 后重排，d 会提前入榜，旧高值会被遮住。
        self.data.extend(
            [
                ("a", 10, 2 * ONE_DAY),
                ("b", 9, 2 * ONE_DAY),
                ("c", 8, 2 * ONE_DAY),
                ("d", 100, SEVEN_DAYS),
            ]
        )
        self.markers = [self.boundary - i * ONE_DAY for i in range(1, 5)]
        self.assertEqual(self.listing(), ["a", "d", "b"])
        self.assertEqual(len(self.calls), 5)
        for request in self.calls[-2:]:
            self.assertTrue(request["promql"].startswith("topk(3,"))
            self.assertEqual(request["promql"], self.calls[0]["promql"])
        self.assertEqual(int(self.calls[-1]["start"]), self.end - SEVEN_DAYS)

    def test_unreliable_probes_keep_all_minute_queries(self):
        self.data.append(("old", 8, SEVEN_DAYS))
        for invalid in (
            RuntimeError("unavailable"),
            {"is_partial": True},
            {"is_partial": None},
            {"status": {"series_limit_reached": True}},
            {"result_table_id": []},
            {"result_table_id": ["other"]},
            {"series": []},
            {"series": [_raw_series({}, [[1, (self.boundary - 60) * 1000]])]},
            {"series": [_raw_series({}, [[0, self.boundary * 1000]])]},
            {"series": [_raw_series({}, [[0.99999999, self.boundary * 1000]])]},
        ):
            with self.subTest(invalid=invalid):
                self.probe = invalid
                self.assertEqual(self.listing(), ["a", "old"])
                self.assertEqual(sum(p["step"] == "60s" for p in self.calls), 8)

    def test_fast_paths_never_probe(self):
        self.data.extend([("b", 2, 60), ("c", 1, 60)])
        self.assertEqual(self.listing(), ["b", "c", "a"])
        self.assertEqual(len(self.calls), 1)
        self.data = self.data[:2]
        for days in (2, 3, 32):
            self.assertEqual(self.listing(days), ["a"])
            self.assertEqual(len(self.calls), days + 1)
        self.assertEqual(self.listing(page_size=1), ["a"])
        self.assertEqual(len(self.calls), 8)
        self.data.append(("b", 8, 3600))
        self.assertEqual(self.listing(page_size=1), ["a", "b"])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.listing(), ["a", "b"])
        self.assertEqual(len(self.calls), 8)

    def test_unconfirmed_history_does_not_probe(self):
        for recent in (
            {"is_partial": None},
            {"is_partial": True},
            {"status": {"code": "QUERY_TS_PARTIAL"}},
            {"result_table_id": ["other"]},
            {"result_table_id": [{}]},
            {"series": [_raw_series({"namespace": "a"}, [[None, self.boundary * 1000]])]},
            {"series": [_raw_series({"namespace": "b"}, [[8, self.boundary * 1000]])]},
        ):
            with self.subTest(recent=recent):
                self.recent = recent
                self.listing()
                self.assertEqual(len(self.calls), 8)
                self.assertTrue(all(p["step"] == "60s" for p in self.calls))

    def test_large_or_joined_namespace_sets_do_not_probe(self):
        for related in ("service", "ingress"):
            self.meta = _make_meta(K8sNamespaceMeta)
            ListK8SResources().add_filter(self.meta, {related: ["example"]})
            self.listing()
            self.assertEqual(len(self.calls), 8)
        self.meta = _make_meta(K8sNamespaceMeta)
        self.data = [(f"ns-{i}", i, age) for i in range(21) for age in (60, 3600)]
        self.assertEqual(len(self.listing(page_size=40)), 21)
        self.assertEqual(len(self.calls), 8)

    def test_other_contracts_do_not_probe(self):
        for opts in (
            {"count_mode": "total"},
            {"count_mode": "none"},
            {"method": "max"},
            {"method": "count"},
            {"order_by": "container_cpu_usage_seconds_total"},
            {"order_by": "nw_container_network_receive_errors_ratio"},
        ):
            with self.subTest(options=opts):
                self.listing(**opts)
                self.assertTrue(all(p["step"] == "60s" for p in self.calls))
        self.meta.federated_resource_filter = object()
        self.listing()
        self.assertEqual(len(self.calls), 8)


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
        self.uq.side_effect = _range_query(*history)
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

    def test_duplicate_current_rows_cannot_supply_ambiguous_sort_values(self):
        self.uq.return_value = {"series": [self.row("a", 1), self.row("a", 3), self.row("b", 2)]}
        result = ListK8SResources().perform_request({**self.params, "count_mode": "none"})
        self.uq.assert_called_once()
        self.assertEqual([row["pod"] for row in result["items"]], ["a", "b"])
        self.assertNotIn("sort_values", result)

    def test_short_window_can_prove_next_page_without_full_history(self):
        self.uq.return_value = {"series": [self.row("a", 2), self.row("b", 1), self.row("old", 9, 180)]}
        result = ListK8SResources().perform_request(self.params)
        self.assertTrue(result["has_more"])
        self.assertEqual([row["pod"] for row in result["items"]], ["a", "b"])
        self.uq.assert_called_once()
        self.db.assert_not_called()

    def test_same_workload_name_in_different_namespaces_does_not_trigger_history(self):
        meta = _make_meta(K8sWorkloadMeta)
        self.uq.return_value = {
            "series": [
                _raw_series(
                    {"workload_kind": "Deployment", "workload_name": "app", "namespace": ns},
                    [[value, (self.end - 60) * 1000]],
                )
                for ns, value in (("a", 2), ("b", 3), ("c", 0))
            ]
        }
        for duration in (ONE_DAY, SEVEN_DAYS):
            with (
                self.subTest(duration=duration),
                patch("monitor_web.k8s.resources.load_resource_meta", return_value=meta),
                patch.object(meta, "get_from_meta", side_effect=AssertionError("unnecessary metadata lookup")),
            ):
                self.uq.reset_mock()
                result = ListK8SResources().perform_request(
                    {**self.params, "resource_type": "workload", "start_time": self.end - duration}
                )
                self.uq.assert_called_once()
                self.assertEqual(int(self.uq.call_args.args[0]["start"]), self.end - K8S_SHORT_WINDOW_SECONDS)
                self.assertTrue(result["has_more"])
                self.assertEqual([item["namespace"] for item in result["items"]], ["b", "a"])
                self.assertEqual(
                    [entry["resource_name"] for entry in result["sort_values"]],
                    ["b|Deployment:app", "a|Deployment:app"],
                )

    def test_seven_day_history_is_disjoint_and_preserves_global_ranking(self):
        # 跨段重复的旧高值不应覆盖更新的低值，首日的其他资源依然能参与排序。
        rows = [
            self.row("live", 1),
            self.row("stopped", 5, 3600),
            self.row("other", 8, 3600),
            self.row("stopped", 100, 2 * ONE_DAY),
            self.row("high", None, 1800),
            self.row("high", 90, SEVEN_DAYS),
            self.row("low", 0, SEVEN_DAYS),
        ]
        for method in ("sum", "count"):
            for mode in ("none", "has_more", "total"):
                for order, expected in (("desc", "high"), ("asc", "low")):
                    with self.subTest(method=method, mode=mode, order=order):
                        self.uq.reset_mock()
                        self.uq.side_effect = _range_query(*rows)
                        params = {
                            **self.params,
                            "start_time": self.end - SEVEN_DAYS + 17,
                            "end_time": self.end + 17,
                            "method": method,
                            "count_mode": mode,
                            "order_by": order,
                        }
                        result = ListK8SResources().perform_request(params)
                        self.assertEqual([item["pod"] for item in result["items"]], ["live", expected])
                        self.assertNotIn("sort_values", result)
                        if mode == "has_more":
                            self.assertTrue(result["has_more"])
                        if mode == "total":
                            self.assertEqual(result["count"], 5)
                        self.assertEqual(self.uq.call_count, 7 if mode == "total" else 8)
                        upper = self.end
                        for call in self.uq.call_args_list:
                            request = call.args[0]
                            start = int(request["start"])
                            self.assertEqual(request["step"], "60s")
                            self.assertEqual(int(request["end"]), upper - 60)
                            self.assertEqual(start % 60, 0)
                            self.assertTrue(0 < upper - start <= ONE_DAY)
                            self.assertIn("[1m]", request["promql"])
                            upper = start
                        self.assertEqual(upper, self.end - SEVEN_DAYS)

    def test_short_window_crossing_a_minute_boundary_includes_that_minute_once(self):
        self.uq.side_effect = _range_query(self.row("old", 7, K8S_SHORT_WINDOW_SECONDS + 60))
        result = ListK8SResources().perform_request(
            {**self.params, "start_time": self.end - K8S_SHORT_WINDOW_SECONDS - 1}
        )
        self.assertEqual([item["pod"] for item in result["items"]], ["old"])
        tail, previous = [call.args[0] for call in self.uq.call_args_list]
        self.assertEqual(int(previous["end"]) + 60, int(tail["start"]))
        self.assertEqual(previous["start"], previous["end"])
        self.assertNotIn("not_time_align", previous)

    def test_exactly_full_page_finds_history_in_last_partial_hour(self):
        recent = {"series": [self.row("a", 3), self.row("b", 2)]}
        past = {"series": [self.row("old", 9, 1800)]}
        self.uq.side_effect = _range_query(*recent["series"], *past["series"])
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
        self.uq.side_effect = _range_query(*past["series"])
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
                    params = {
                        **self.params,
                        "start_time": self.end - ONE_DAY,
                        "include_sort_values": False,
                        "order_by": order,
                    }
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
        self.uq.side_effect = _range_query(self.row("a", 2), self.row("b", 1), self.row("old", 9, 1800))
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

    def test_seven_day_cpu_list_and_chart_only_query_recent_minutes_when_page_is_full(self):
        self.uq.return_value = {"series": [self.row("a", 3), self.row("b", 2), self.row("c", 1)]}
        for mode, limit in (("has_more", 3), ("none", 2)):
            with self.subTest(mode=mode):
                self.uq.reset_mock()
                result = ListK8SResources().perform_request(
                    {**self.params, "count_mode": mode, "include_sort_values": mode == "has_more"}
                )
                self.uq.assert_called_once()
                query = self.uq.call_args.args[0]
                self.assertTrue(query["promql"].startswith(f"topk({limit},"))
                self.assertIn("[1m])[1m:1m]", query["promql"])
                self.assertEqual(query["step"], "60s")
                self.assertEqual(int(query["start"]), self.end - K8S_SHORT_WINDOW_SECONDS)
                self.assertEqual(int(query["end"]), self.end - 60)
                self.assertEqual("sort_values" in result, mode == "has_more")
                self.db.assert_not_called()


class TestResourceTrendPromqlStrategy(TestCase):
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

    def test_gpu_anomaly_baseline_uses_fixed_step_in_list_and_trend_queries(self):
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


class TestChartNamespaceHistory(TestCase):
    column = "nw_container_network_receive_bytes_total"
    cpu_column = "container_cpu_usage_seconds_total"
    end = END_TS // 60 * 60

    def setUp(self):
        self.meta = _make_meta(K8sNamespaceMeta)
        self.uq = self.enterContext(patch("api.unify_query.default.QueryDataByPromqlResource.perform_request"))
        self.uq.side_effect = self.query
        self.data = [("a", 5, 60), ("a", 7, 3600)]
        self.markers = None
        self.realistic_probe = False
        self.probe_extra = {}
        self.apply_topk = False
        self.calls = []

    def query(self, params):
        self.calls.append(params)
        start, end = int(params["start"]), int(params["end"])
        if params["promql"].startswith("absent_over_time"):
            if isinstance(self.probe_extra, Exception):
                raise self.probe_extra
            if self.realistic_probe:
                match = re.search(r'namespace!~"\^\(([^)]+)\)\$"', params["promql"])
                self.assertIsNotNone(match)
                known = set(match.group(1).split("|"))
                markers = [
                    ts
                    for ts in range(start, end + 1, ONE_DAY)
                    if not any(n not in known and (ts - 86580) < (self.end - age) <= ts for n, _, age in self.data)
                ]
            else:
                markers = self.markers if self.markers is not None else range(start, end + 1, ONE_DAY)
                markers = [ts for ts in markers if start <= ts <= end]
            series = [_raw_series({}, [[1, ts * 1000] for ts in markers])]
            return {"series": series, "result_table_id": ["table"], "is_partial": False, **self.probe_extra}

        self.assertEqual(params["step"], "60s")
        self.assertNotIn("namespace!~", params["promql"])
        # 按 PromQL 真实子查询窗口与汇聚函数计算聚合值，而非一律返回末点。
        sub_range = re.search(r"\[(\d+)([smhd]):1m\]", params["promql"])
        unit_seconds = {"s": 1, "m": 60, "h": 3600, "d": ONE_DAY}
        window = (int(sub_range.group(1)) * unit_seconds[sub_range.group(2)]) if sub_range else 60
        method = re.search(r"(last|max|min|avg|count)_over_time|\b(count) by", params["promql"])
        agg = (method.group(1) or method.group(2)) if method else "last"
        by_ns = {}
        for name, value, age in self.data:
            t = self.end - age
            for ev in range(end, start - 60, -60):
                if ev - window < t <= ev:
                    by_ns.setdefault(name, []).append((value, ev))
                    break
        series = []
        for name, vals in by_ns.items():
            nums = [v for v, _ in vals]
            if agg in {"last", "count"}:
                out_val = nums[-1] if agg == "last" else len(nums)
            elif agg == "max":
                out_val = max(nums)
            elif agg == "min":
                out_val = min(nums)
            else:
                out_val = sum(nums) / len(nums)
            ts = max(t for _, t in vals) * 1000
            series.append(_raw_series({"namespace": name}, [[out_val, ts]]))
        if self.apply_topk:
            topk_match = re.search(r"topk\((\d+),", params["promql"])
            if topk_match:
                limit = int(topk_match.group(1))
                series = sorted(
                    series,
                    key=lambda row: max((p[1] for p in row["values"] if p[1] is not None), default=float("-inf")),
                    reverse=True,
                )[:limit]
        return {"result_table_id": ["table"], "is_partial": False, "series": series}

    def minute_calls(self):
        return [c for c in self.calls if not c["promql"].startswith("absent_over_time")]

    def probe_calls(self):
        return [c for c in self.calls if c["promql"].startswith("absent_over_time")]

    def fetch(self, days=30, **kwargs):
        self.calls.clear()
        options = {
            "page_size": 2,
            "method": "sum",
            "count_mode": "none",
            "order_by": "-" + self.column,
            "chart_scenario": "network",
        }
        values = self.meta.get_from_promql(self.end - days * ONE_DAY + 17, self.end + 17, **{**options, **kwargs})
        return [v.namespace for v in values]

    def test_all_empty_days_reduce_to_three_queries_and_match_serial_baseline(self):
        with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[]):
            baseline = self.fetch(days=30)
            self.assertEqual(baseline, ["a"])
            self.assertEqual(len(self.minute_calls()), 31)
            self.assertEqual(len(self.probe_calls()), 0)

        self.assertEqual(self.fetch(days=30), baseline)
        self.assertEqual(len(self.minute_calls()), 2)
        probes = self.probe_calls()
        self.assertEqual(len(probes), 1)
        self.assertEqual(int(probes[0]["end"]), int(self.minute_calls()[1]["start"]))
        self.assertIn('namespace!~"^(a)$"', probes[0]["promql"])

    def test_days_with_new_namespace_are_kept_and_results_match_baseline(self):
        self.data.extend([("b", 100, 3 * ONE_DAY + 1200), ("c", 50, 5 * ONE_DAY + 1200)])
        with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[]):
            baseline = self.fetch(days=30)
            minute_baseline = list(self.minute_calls())

        remaining_days = minute_baseline[2:]
        markers = []
        for q in remaining_days:
            qs, ts = int(q["start"]), int(q["end"]) + 60
            has_new = any(name != "a" and qs - 180 <= self.end - age <= ts for name, _, age in self.data)
            if not has_new:
                markers.append(ts)
        self.assertTrue(0 < len(markers) < len(remaining_days))
        self.markers = markers

        self.assertEqual(self.fetch(days=30), baseline)
        self.assertIn("b", baseline)
        self.assertEqual(len(self.minute_calls()), 2 + len(remaining_days) - len(markers))
        self.assertEqual(len(self.probe_calls()), 1)

    def test_performance_cpu_probe_uses_filter_and_network_uses_pod_filters(self):
        self.meta.add_filter(load_resource_filter("container", "app-1"))
        self.assertEqual(
            self.fetch(order_by=f"-{self.cpu_column}", chart_scenario="performance"),
            ["a"],
        )
        self.assertEqual(len(self.minute_calls()), 2)
        probes = self.probe_calls()
        self.assertEqual(len(probes), 1)
        self.assertIn(f"absent_over_time({self.cpu_column}{{", probes[0]["promql"])
        self.assertIn(self.meta.filter.filter_string(), probes[0]["promql"])
        self.assertIn('container_name="app-1"', probes[0]["promql"])
        for q in self.minute_calls():
            self.assertIn('container_name="app-1"', q["promql"])

        self.assertEqual(self.fetch(chart_scenario="network"), ["a"])
        self.assertEqual(len(self.probe_calls()), 1)
        self.assertNotIn("container_name=", self.probe_calls()[0]["promql"])

    def fetch_with_candidates(self, days=12, **kwargs):
        """返回 (资源列表, 进入排序的候选值记录)，让聚合值差异也能被断言。"""
        candidates = {}
        orig = self.meta._classify_promql_series

        def wrapped(batches, page_size, count_mode):
            current, historical, empty = orig(batches, page_size, count_mode)
            candidates["current"] = [(v, line["dimensions"].get("namespace")) for v, line in current]
            candidates["historical"] = [(v, line["dimensions"].get("namespace")) for v, _, line in historical]
            return current, historical, empty

        with patch.object(self.meta, "_classify_promql_series", side_effect=wrapped):
            names = self.fetch(days=days, **kwargs)
        return names, candidates

    def test_count_keeps_legacy_queries_without_probe(self):
        # 指标视图名单默认仅 sum 探测；count 保持原查询逻辑，不发起探测、不减少日段查询。
        self.data = [
            ("ns1", 10, 60),
            ("ns2", 30, 90),
            ("ns1", 50, 3600),
            ("ns2", 40, 3700),
            ("ns1", 999, 4 * ONE_DAY + 600),
            ("new_a", 80, 3 * ONE_DAY + 1200),
            ("new_b", 70, 7 * ONE_DAY + 2400),
        ]
        self.realistic_probe = True
        for col, scenario in ((self.cpu_column, "performance"), (self.column, "network")):
            for order_by in (f"-{col}", col):
                with self.subTest(col=col, order_by=order_by):
                    opts = {"page_size": 3, "method": "count", "order_by": order_by, "chart_scenario": scenario}
                    with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[]):
                        base_names, base_cand = self.fetch_with_candidates(days=12, **opts)
                        base_minutes = len(self.minute_calls())

                    with self.assertLogs("monitor_web.k8s.core.meta", level="INFO") as logs:
                        got_names, got_cand = self.fetch_with_candidates(days=12, **opts)
                    self.assertTrue(any("reason=unsupported_method" in line for line in logs.output))
                    self.assertEqual(got_names, base_names)
                    self.assertEqual(got_cand, base_cand)
                    self.assertEqual(self.probe_calls(), [])
                    self.assertEqual(len(self.minute_calls()), base_minutes)
                    for q in self.minute_calls():
                        self.assertIn("count by (namespace)", q["promql"])
                        self.assertNotIn("_over_time", q["promql"])
                        self.assertNotIn("namespace!~", q["promql"])

    def test_network_aggregate_methods_keep_legacy_queries_without_probe(self):
        # 网络 max/min/avg 保持原查询逻辑：首查子查询窗口为全跨度（如 [10d:1m]），补查段被切为 [1m:1m]，不探测。
        self.data = [
            ("ns1", 10, 60),
            ("ns2", 30, 90),
            ("ns1", 50, 3600),
            ("ns2", 40, 3700),
            ("ns1", 999, 4 * ONE_DAY + 600),
            ("old_only", 77, 6 * ONE_DAY + 600),
        ]
        self.realistic_probe = True
        for method in ("max", "min", "avg"):
            with self.subTest(method=method):
                opts = {"page_size": 5, "method": method, "order_by": f"-{self.column}", "chart_scenario": "network"}
                with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[]):
                    base_names, base_cand = self.fetch_with_candidates(days=10, **opts)
                    base_minutes = len(self.minute_calls())
                got_names, got_cand = self.fetch_with_candidates(days=10, **opts)
                self.assertEqual(got_names, base_names)
                self.assertEqual(got_cand, base_cand)
                self.assertEqual(self.probe_calls(), [])
                self.assertEqual(len(self.minute_calls()), base_minutes)

                proms = [c["promql"] for c in self.minute_calls()]
                agg_name = {"max": "max_over_time", "min": "min_over_time", "avg": "avg_over_time"}[method]
                self.assertIn(agg_name, proms[0])
                self.assertIn("[10d:1m]", " ".join(proms[0].split()))
                for seg_prom in proms[1:]:
                    self.assertIn(agg_name, seg_prom)
                    self.assertIn("[1m:1m]", " ".join(seg_prom.split()))
                    self.assertNotIn("namespace!~", seg_prom)

    def test_union_exclusion_handles_short_window_missing_namespace_with_new_days(self):
        # 典型误伤场景：短窗只有 ns1（10 分钟未上报），首日多一个 ns2（23 小时前），并集 {ns1, ns2}；
        # 第 4 天只有已知 ns1 的极高值（应被跳过且不能挤进补位），第 3 天出现并集外的新 namespace new_a。
        self.data = [
            ("ns1", 10, 60),
            ("ns1", 12, 3600),
            ("ns2", 50, 23 * 3600),
            ("ns1", 999, 4 * ONE_DAY + 600),
            ("new_a", 80, 3 * ONE_DAY + 1200),
        ]
        self.realistic_probe = True
        for order_by, scenario in (
            (f"-{self.column}", "network"),
            (f"-{self.cpu_column}", "performance"),
            (self.column, "network"),  # 升序
        ):
            with self.subTest(order_by=order_by):
                opts = {
                    "page_size": 3,  # len(tail)=1 < 3，len(recent)=2 < 3，均未被 TopK 截断；limit=3 需补位
                    "method": "sum",
                    "order_by": order_by,
                    "chart_scenario": scenario,
                }
                with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[]):
                    base_names, base_cand = self.fetch_with_candidates(days=12, **opts)
                    base_minutes = len(self.minute_calls())
                got_names, got_cand = self.fetch_with_candidates(days=12, **opts)
                self.assertEqual(got_names, base_names)
                self.assertEqual(got_cand, base_cand)
                self.assertEqual(len(self.probe_calls()), 1)
                self.assertIn('namespace!~"^(ns1|ns2)$"', self.probe_calls()[0]["promql"])
                self.assertTrue(len(self.minute_calls()) < base_minutes)
                self.assertEqual(len(got_names), 3)  # 确实发生了跨段历史补位，不是单批凑够即停

    def test_first_day_reaching_or_exceeding_topk_is_probed(self):
        # 首日恰好达到 topk=2（ns2/ns3），并集 {ns1, ns2, ns3} 仍需覆盖第 3 天新出现的 ns4。
        self.realistic_probe = True
        self.data = [("ns1", 10, 60), ("ns2", 20, 3600), ("ns3", 30, 3700), ("ns4", 90, 3 * ONE_DAY + 600)]
        opts = {"page_size": 2, "method": "sum", "order_by": f"-{self.column}", "chart_scenario": "network"}
        with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[]):
            base_names, base_cand = self.fetch_with_candidates(days=8, **opts)
            base_minutes = len(self.minute_calls())
        got_names, got_cand = self.fetch_with_candidates(days=8, **opts)
        self.assertEqual(got_names, base_names)
        self.assertEqual(got_cand, base_cand)
        self.assertIn("ns4", got_names)
        self.assertEqual(len(self.probe_calls()), 1)
        self.assertIn('namespace!~"^(ns1|ns2|ns3)$"', self.probe_calls()[0]["promql"])
        self.assertTrue(len(self.minute_calls()) < base_minutes)

        # range TopK 跨分钟轮换导致首日返回 4 个 > topk=3，并集仍在 20 以内时可探测并跳过无新日段。
        self.data = [
            ("ns1", 10, 60),
            ("ns2", 20, 120),
            ("ns1", 50, 3600),
            ("ns2", 40, 3700),
            ("ns3", 30, 3800),
            ("ns4", 25, 3900),
        ]
        opts = {"page_size": 3, "method": "sum", "order_by": f"-{self.column}", "chart_scenario": "network"}
        with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[]):
            base_names = self.fetch(days=8, **opts)
        got_names = self.fetch(days=8, **opts)
        self.assertEqual(got_names, base_names)
        self.assertEqual(len(self.probe_calls()), 1)
        self.assertIn('namespace!~"^(ns1|ns2|ns3|ns4)$"', self.probe_calls()[0]["promql"])
        self.assertEqual(len(self.minute_calls()), 2)

    def test_first_day_topk_truncation_hidden_namespace_remains_probed(self):
        # 首日有 11 个 namespace，TopK(10) 截断只返回高值前 10 个，隐藏 n10（首日低值 1）；
        # n10 在第 10 天左右有高值 999，未被排除集合覆盖，因此对应日段不会被跳过，结果与基线一致。
        self.realistic_probe = True
        self.apply_topk = True
        self.data = [(f"n{i}", 100 - i * 5, 60 * (i + 1)) for i in range(5)]
        self.data += [(f"n{i}", 100 - i * 5, 1800 + 60 * i) for i in range(10)]
        self.data += [("n10", 1, 3000), ("n10", 999, 10 * ONE_DAY + 1800)]
        opts = {"page_size": 10, "method": "sum", "order_by": f"-{self.column}", "chart_scenario": "network"}
        with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[]):
            base_names = self.fetch(days=30, **opts)
            base_minutes = len(self.minute_calls())
        got_names = self.fetch(days=30, **opts)
        self.assertEqual(got_names, base_names)
        self.assertIn("n10", got_names)
        self.assertEqual(len(self.probe_calls()), 1)
        self.assertIn(
            'namespace!~"^(n0|n1|n2|n3|n4|n5|n6|n7|n8|n9)$"',
            self.probe_calls()[0]["promql"],
        )
        self.assertLess(len(self.minute_calls()), base_minutes)
        self.assertEqual(len(self.minute_calls()), 3)  # 短窗 + 首日 + n10 所在历史段

    def test_known_union_over_twenty_still_blocks_probe(self):
        # 短窗 12 个 + 首日额外 10 个 = 并集 22 个 > 20，仍不探测。
        self.realistic_probe = True
        self.data = [(f"t{i}", i + 1, 60) for i in range(12)] + [(f"r{i}", i + 20, 3600 + i * 60) for i in range(10)]
        with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[]):
            base = self.fetch(days=8, page_size=25, order_by=f"-{self.column}")
            base_minutes = len(self.minute_calls())
        got = self.fetch(days=8, page_size=25, order_by=f"-{self.column}")
        self.assertEqual(got, base)
        self.assertEqual(self.probe_calls(), [])
        self.assertEqual(len(self.minute_calls()), base_minutes)

    def test_probe_observability_logs_bypass_reason_and_probe_cost(self):
        with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[]):
            with self.assertLogs("monitor_web.k8s.core.meta", level="INFO") as logs:
                self.fetch(days=12)
            self.assertTrue(
                any("probe bypassed" in line and "reason=scenario_disabled" in line for line in logs.output)
            )
        with self.assertLogs("monitor_web.k8s.core.meta", level="INFO") as logs:
            self.fetch(days=12, method="max")
        self.assertTrue(any("probe bypassed" in line and "reason=unsupported_method" in line for line in logs.output))

        self.meta.federated_resource_filter = object()
        with self.assertLogs("monitor_web.k8s.core.meta", level="INFO") as logs:
            self.fetch(days=12)
        self.assertTrue(any("reason=federated_filter" in line for line in logs.output))
        self.meta.federated_resource_filter = None

        with self.assertLogs("monitor_web.k8s.core.meta", level="INFO") as logs:
            self.fetch(days=12)
        done = [line for line in logs.output if "probe done" in line]
        self.assertEqual(len(done), 1)
        self.assertIn("probe_ms=", done[0])
        self.assertIn("skip_days=", done[0])
        self.assertIn("remain_days=", done[0])

    def test_sum_concurrent_scope_and_exclusions(self):
        # 并发仅对满足探测门禁的轻量 sum 生效；其他汇聚方法、探测关闭、联邦/关联/非白名单列均强制串行。
        self.data.extend([("b", 80, 3 * ONE_DAY + 1200), ("b", 95, 3 * ONE_DAY + 2400), ("c", 60, 6 * ONE_DAY + 1200)])
        self.realistic_probe = True
        pool_spy = self.enterContext(patch("monitor_web.k8s.core.meta.query_history_windows", return_value=iter([])))

        for method in ("avg", "max", "min", "count"):
            pool_spy.reset_mock()
            with override_settings(K8S_NAMESPACE_HISTORY_WORKERS=2):
                self.fetch(days=10, page_size=3, method=method, order_by=f"-{self.column}", chart_scenario="network")
            pool_spy.assert_not_called()
            self.assertEqual(self.probe_calls(), [])

        pool_spy.reset_mock()
        with override_settings(K8S_NAMESPACE_HISTORY_WORKERS=2, K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[]):
            self.fetch(days=10, page_size=3, method="sum", order_by=f"-{self.column}", chart_scenario="network")
        pool_spy.assert_not_called()

        self.meta.federated_resource_filter = object()
        with override_settings(K8S_NAMESPACE_HISTORY_WORKERS=2):
            self.fetch(days=10, page_size=3, method="sum", order_by=f"-{self.column}", chart_scenario="network")
        pool_spy.assert_not_called()
        self.meta.federated_resource_filter = None

        with override_settings(K8S_NAMESPACE_HISTORY_WORKERS=2):
            self.fetch(
                days=10,
                page_size=3,
                method="sum",
                order_by="-nw_container_network_receive_errors_ratio",
                chart_scenario="network",
            )
        pool_spy.assert_not_called()

        for related in ("service", "ingress"):
            self.meta = _make_meta(K8sNamespaceMeta)
            ListK8SResources().add_filter(self.meta, {related: ["example"]})
            pool_spy.reset_mock()
            with override_settings(K8S_NAMESPACE_HISTORY_WORKERS=2):
                self.fetch(days=10, page_size=3, method="sum", order_by=f"-{self.column}", chart_scenario="network")
            pool_spy.assert_not_called()

        # 并发范围命中 sum 时：委托真实并发函数，结果与关探测/关并发基线严格一致。
        self.meta = _make_meta(K8sNamespaceMeta)
        for col, scenario in ((self.cpu_column, "performance"), (self.column, "network")):
            with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[], K8S_NAMESPACE_HISTORY_WORKERS=1):
                baseline = self.fetch(days=10, page_size=3, method="sum", order_by=f"-{col}", chart_scenario=scenario)
            with patch(
                "monitor_web.k8s.core.meta.query_history_windows", side_effect=query_history_windows
            ) as real_spy:
                with override_settings(K8S_NAMESPACE_HISTORY_WORKERS=2):
                    got = self.fetch(days=10, page_size=3, method="sum", order_by=f"-{col}", chart_scenario=scenario)
            real_spy.assert_called_once()
            self.assertEqual(got, baseline)

    def test_cpu_aggregate_methods_keep_single_full_window_query_without_probe(self):
        self.realistic_probe = True
        for method in ("max", "min", "avg"):
            with self.subTest(method=method):
                with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[]):
                    baseline = self.fetch(order_by=f"-{self.cpu_column}", method=method, chart_scenario="performance")
                self.assertEqual(
                    self.fetch(order_by=f"-{self.cpu_column}", method=method, chart_scenario="performance"),
                    baseline,
                )
                self.assertEqual(len(self.minute_calls()), 1)
                self.assertEqual(self.probe_calls(), [])

    def test_unsupported_column_or_scenario_switch_does_not_probe(self):
        self.assertEqual(
            self.fetch(order_by=f"-{self.cpu_column}", chart_scenario="network"),
            ["a"],
        )
        self.assertEqual(len(self.probe_calls()), 0)
        self.assertEqual(
            self.fetch(order_by=f"-{self.column}", chart_scenario="performance"),
            ["a"],
        )
        self.assertEqual(len(self.probe_calls()), 0)
        self.fetch(order_by="-nw_container_network_receive_errors_ratio", chart_scenario="network")
        self.assertEqual(len(self.probe_calls()), 0)

        for scenarios, scenario, column in (
            (["network"], "performance", self.cpu_column),
            ([], "network", self.column),
        ):
            with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=scenarios):
                self.fetch(order_by=f"-{column}", chart_scenario=scenario)
                self.assertEqual(len(self.probe_calls()), 0)
                self.assertEqual(len(self.minute_calls()), 31)

        for method in ("count", "max", "min", "avg"):
            with self.subTest(method=method):
                with override_settings(K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS=[]):
                    baseline = self.fetch(days=30, method=method)
                    base_minutes = len(self.minute_calls())
                self.assertEqual(self.fetch(days=30, method=method), baseline)
                self.assertEqual(self.probe_calls(), [])
                self.assertEqual(len(self.minute_calls()), base_minutes)

    def test_probe_failure_falls_back_to_all_minute_queries(self):
        for extra in (RuntimeError("probe down"), {"is_partial": True}, {"result_table_id": ["other"]}):
            with self.subTest(extra=extra):
                self.probe_extra = extra
                self.assertEqual(self.fetch(days=30), ["a"])
                self.assertEqual(len(self.minute_calls()), 31)
                self.assertEqual(len(self.probe_calls()), 1)
                self.probe_extra = {}

    def test_chart_scenario_none_keeps_has_more_only_probe(self):
        self.fetch(count_mode="has_more", chart_scenario=None)
        self.assertEqual(len(self.probe_calls()), 1)
        self.assertEqual(len(self.minute_calls()), 2)
        self.assertIn('namespace!~"^(a)$"', self.probe_calls()[0]["promql"])

        self.fetch(days=3, count_mode="none", chart_scenario=None)
        self.assertEqual(self.probe_calls(), [])

    def test_has_more_probe_still_requires_first_day_below_topk(self):
        # has_more 保持原契约：首日达到 topk（page_size=2 -> limit/topk=3）时仍不探测。
        self.data = [("a", 10, 60), ("a", 20, 3600), ("b", 30, 3700), ("c", 40, 3800)]
        self.fetch(days=8, page_size=2, count_mode="has_more", chart_scenario=None)
        self.assertEqual(self.probe_calls(), [])
        self.assertGreater(len(self.minute_calls()), 2)

        # 短窗与首日集合一致且均小于 topk 时恢复探测。
        self.data = [("a", 10, 60), ("a", 20, 3600)]
        self.fetch(days=8, page_size=2, count_mode="has_more", chart_scenario=None)
        self.assertEqual(len(self.probe_calls()), 1)
        self.assertEqual(len(self.minute_calls()), 2)

    def test_workers_setting_controls_concurrent_delegation(self):
        pool_spy = self.enterContext(patch("monitor_web.k8s.core.meta.query_history_windows", return_value=iter([])))
        self.markers = []

        with override_settings(K8S_NAMESPACE_HISTORY_WORKERS=3):
            self.fetch(count_mode="has_more", chart_scenario=None)
            pool_spy.assert_not_called()

            self.fetch(days=30, chart_scenario="network")
            pool_spy.assert_called_once()
            args = pool_spy.call_args.args
            self.assertEqual(args[0], BIZ_ID)
            self.assertIn(self.column[3:], args[1])
            bounds = list(args[2])  # 惰性生成器，消费验证窗口数量与切分
            self.assertEqual(len(bounds), 29)
            self.assertEqual(args[3], 3)
            self.assertEqual(bounds[0][1] - bounds[0][0], ONE_DAY)

            pool_spy.reset_mock()
            self.calls.clear()
            with override_settings(K8S_NAMESPACE_HISTORY_WORKERS=5):
                self.fetch(days=30, chart_scenario="network")
                pool_spy.assert_not_called()
                self.assertEqual(len(self.minute_calls()), 31)


class TestQueryHistoryWindows(TestCase):
    def setUp(self):
        self.query = self.enterContext(patch("monitor_web.k8s.core.promql_query.query_k8s_promql_series"))
        self.windows = [(i, i + 10) for i in range(0, 60, 10)]

    def assert_slot_free(self):
        self.assertTrue(promql_query._history_pool_slot.acquire(blocking=False))
        promql_query._history_pool_slot.release()

    def test_concurrent_keeps_near_to_far_order_with_out_of_order_completion(self):
        # Q4：不依赖 sleep，用 Event 精确放行让后提交的窗口先完成，验证仍按提交顺序交付。
        gates = [threading.Event() for _ in self.windows]
        started = [threading.Event() for _ in self.windows]
        finished = [threading.Event() for _ in self.windows]
        state = {"active": 0, "max_active": 0}
        lock = threading.Lock()
        results = []
        done = threading.Event()

        def fake_query(**kwargs):
            idx = kwargs["start_time"] // 10
            with lock:
                state["active"] += 1
                state["max_active"] = max(state["max_active"], state["active"])
            started[idx].set()
            self.assertTrue(gates[idx].wait(timeout=5))
            with lock:
                state["active"] -= 1
            finished[idx].set()
            return (kwargs["start_time"], kwargs["end_time"])

        self.query.side_effect = fake_query

        def consume():
            results.extend(query_history_windows(BIZ_ID, "up", self.windows, 3))
            done.set()

        worker = threading.Thread(target=consume)
        worker.start()
        try:
            for idx in range(3):
                self.assertTrue(started[idx].wait(timeout=2))
            self.assertEqual(state["max_active"], 3)
            # 后提交的窗口先完成，首个窗口未放行时结果队列必须为空（保序等待）
            gates[2].set()
            self.assertTrue(finished[2].wait(timeout=2))
            gates[1].set()
            self.assertTrue(finished[1].wait(timeout=2))
            self.assertEqual(results, [])
            self.assertFalse(done.is_set())
            gates[0].set()
            for g in gates[3:]:
                g.set()
            self.assertTrue(done.wait(timeout=5))
        finally:
            for g in gates:
                g.set()
            worker.join(timeout=5)
        self.assertEqual(results, self.windows)
        self.assert_slot_free()

    def test_lazy_windows_generator_only_prefetches_workers(self):
        # Q1：传入无限生成器时，拿到首个结果前预取的任务数恒等于 workers，绝不一次性展开。
        pulled = []
        gates = [threading.Event() for _ in range(10)]
        started = [threading.Event() for _ in range(10)]
        first_returned = threading.Event()
        results = []

        def infinite_windows():
            i = 0
            while True:
                pulled.append(i)
                yield (i * 10, (i + 1) * 10)
                i += 1

        def fake_query(**kwargs):
            idx = kwargs["start_time"] // 10
            started[idx].set()
            if idx > 0:
                gates[idx].wait(timeout=5)
            return (kwargs["start_time"], kwargs["end_time"])

        self.query.side_effect = fake_query

        def consume():
            gen = query_history_windows(BIZ_ID, "up", infinite_windows(), 3)
            results.append(next(gen))
            first_returned.set()
            gen.close()

        worker = threading.Thread(target=consume)
        worker.start()
        try:
            self.assertTrue(first_returned.wait(timeout=3))
        finally:
            for g in gates:
                g.set()
            worker.join(timeout=5)
        # workers=3 时最多消费 3 个窗口即可产出首项，且不依赖 len(windows)
        self.assertEqual(results, [(0, 10)])
        self.assertEqual(pulled, [0, 1, 2])
        self.assert_slot_free()

    def test_serial_when_workers_one_or_slot_busy(self):
        pool_cls = self.enterContext(patch("monitor_web.k8s.core.promql_query.ThreadPoolExecutor"))
        self.query.side_effect = lambda **kw: (kw["start_time"], kw["end_time"])

        self.assertEqual(list(query_history_windows(BIZ_ID, "up", self.windows, 1)), self.windows)
        pool_cls.assert_not_called()

        self.assertTrue(promql_query._history_pool_slot.acquire(blocking=False))
        try:
            self.assertEqual(list(query_history_windows(BIZ_ID, "up", self.windows, 4)), self.windows)
        finally:
            promql_query._history_pool_slot.release()
        pool_cls.assert_not_called()
        self.assert_slot_free()

    def test_empty_windows_and_zero_workers(self):
        pool_cls = self.enterContext(patch("monitor_web.k8s.core.promql_query.ThreadPoolExecutor"))
        self.query.side_effect = lambda **kw: (kw["start_time"], kw["end_time"])
        self.assertEqual(list(query_history_windows(BIZ_ID, "up", [], 3)), [])
        self.query.assert_not_called()
        pool_cls.reset_mock()  # 空列表不提交任何任务；0 workers 走串行分支不创建池
        self.assertEqual(list(query_history_windows(BIZ_ID, "up", self.windows[:2], 0)), self.windows[:2])
        self.assertEqual(self.query.call_count, 2)
        pool_cls.assert_not_called()

    def test_exception_and_early_close_release_slot(self):
        self.query.side_effect = RuntimeError("query failed")
        with self.assertRaisesRegex(RuntimeError, "query failed"):
            list(query_history_windows(BIZ_ID, "up", self.windows, 3))
        self.assert_slot_free()

        self.query.side_effect = lambda **kw: (kw["start_time"], kw["end_time"])
        gen = query_history_windows(BIZ_ID, "up", self.windows, 3)
        self.assertEqual(next(gen), self.windows[0])
        gen.close()
        self.assert_slot_free()


class TestListResourcesChartScenario(TestCase):
    def setUp(self):
        self.end = END_TS // 60 * 60
        self.meta = _make_meta(K8sNamespaceMeta)
        self.pod_meta = _make_meta(K8sPodMeta)
        self.enterContext(
            patch("monitor_web.k8s.resources.GetScenarioMetric.request", return_value={"unit": "core", "name": "CPU"})
        )
        drf_resource = self.enterContext(patch("monitor_web.k8s.resources.resource", new=MagicMock()))
        drf_resource.k8s.get_scenario_metric.return_value = {"unit": "core", "name": "CPU"}
        self.enterContext(patch.object(self.meta, "get_from_meta", return_value=[]))
        self.enterContext(patch.object(self.pod_meta, "get_from_meta", return_value=[]))
        self.promql = self.enterContext(patch.object(self.meta, "get_from_promql", return_value=[]))
        self.pod_promql = self.enterContext(patch.object(self.pod_meta, "get_from_promql", return_value=[]))
        self.enterContext(
            patch(
                "monitor_web.k8s.resources.load_resource_meta",
                side_effect=lambda resource_type, *args: self.pod_meta if resource_type == "pod" else self.meta,
            )
        )
        self.params = {
            "bk_biz_id": BIZ_ID,
            "bcs_cluster_id": CLUSTER_ID,
            "resource_type": "namespace",
            "with_history": True,
            "start_time": self.end - 30 * ONE_DAY,
            "end_time": self.end,
            "method": "sum",
            "column": "container_cpu_usage_seconds_total",
            "filter_dict": {},
            "scenario": "performance",
            "query_string": "",
            "page": 1,
            "page_size": 10,
            "order_by": "desc",
            "count_mode": "none",
            "page_type": "scrolling",
        }

    def test_chart_scenario_passed_only_for_namespace_first_screen(self):
        cases = [
            ({}, "performance"),
            ({"scenario": "network", "column": "nw_container_network_receive_bytes_total"}, "network"),
            ({"method": "avg"}, "performance"),
            ({"method": "count"}, "performance"),
            (
                {"scenario": "network", "column": "nw_container_network_receive_bytes_total", "method": "max"},
                "network",
            ),
            ({"page": 2}, None),
            ({"count_mode": "total"}, None),
            ({"count_mode": "has_more"}, None),
            ({"page_type": "traditional"}, None),
            ({"scenario": "capacity"}, None),
            ({"resource_type": "pod"}, None),
        ]
        for overrides, expected in cases:
            with self.subTest(overrides=overrides):
                self.promql.reset_mock()
                self.pod_promql.reset_mock()
                ListK8SResources().perform_request({**self.params, **overrides})
                promql = self.pod_promql if overrides.get("resource_type") == "pod" else self.promql
                promql.assert_called_once()
                self.assertEqual(promql.call_args.kwargs["chart_scenario"], expected)

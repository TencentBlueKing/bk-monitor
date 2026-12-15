"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
import math
import re
from typing import Any

import arrow
from django.conf import settings
from django.utils import timezone

from bkmonitor.data_source import PrometheusTimeSeriesDataSource
from bkmonitor.utils.time_tools import time_interval_align
from core.drf_resource import api, resource
from monitor_web.grafana.utils import get_cookies_filter

logger = logging.getLogger(__name__)

# 最新态查询（method=sum/count）短尾窗宽度（秒），覆盖采集周期与上报抖动
K8S_SHORT_WINDOW_SECONDS = 600
# 默认基础步长（秒）
K8S_BASE_STEP_SECONDS = 60

# 自适应步长阶梯：(窗口时长上限秒数, 步长秒数)，保证常见窗口内步数稳定在 60~180 之间
K8S_ADAPTIVE_STEP_LADDER = (
    (1 * 3600, 60),  # ≤ 1h   -> 1m
    (6 * 3600, 300),  # ≤ 6h   -> 5m
    (24 * 3600, 900),  # ≤ 24h  -> 15m
    (72 * 3600, 1800),  # ≤ 72h  -> 30m
    (7 * 86400, 3600),  # ≤ 7d   -> 1h
    (14 * 86400, 7200),  # ≤ 14d  -> 2h
    (30 * 86400, 14400),  # ≤ 30d  -> 4h
)
# 超过阶梯末档（>30d）统一使用的步长，防止超长窗口步数失控
K8S_MAX_STEP_SECONDS = 21600

# 与 UnifyQuery.RE_DIMENSION_SUFFIX 保持一致：剥离多表关联后缀 "_tableN"
RE_DIMENSION_SUFFIX = re.compile(r"_table\d+$")


def is_k8s_list_query_optimize_enabled(bk_biz_id: int | str) -> bool:
    """判断指定业务是否启用 K8s 列表/趋势 PromQL 查询优化（短尾窗+单点+轻量通道）。

    - K8S_LIST_QUERY_OPTIMIZE_ENABLED=True：全量开启
    - K8S_LIST_QUERY_OPTIMIZE_ENABLED=False：仅对 K8S_LIST_QUERY_OPTIMIZE_BIZ_WHITE_LIST 内业务灰度开启
    """
    if getattr(settings, "K8S_LIST_QUERY_OPTIMIZE_ENABLED", False):
        return True
    white_list = getattr(settings, "K8S_LIST_QUERY_OPTIMIZE_BIZ_WHITE_LIST", None) or []
    return str(bk_biz_id) in {str(biz_id) for biz_id in white_list}


def query_k8s_promql_legacy(
    *,
    bk_biz_id: int,
    promql: str,
    start_time: int,
    end_time: int,
    interval: int = K8S_BASE_STEP_SECONDS,
) -> list[dict[str, Any]]:
    """灰度关闭时的旧查询回退通道（沿用 GraphUnifyQueryResource 全窗口 range 查询）。"""
    query_params = {
        "bk_biz_id": bk_biz_id,
        "query_configs": [
            {
                "data_source_label": "prometheus",
                "data_type_label": "time_series",
                "promql": promql,
                "interval": interval,
                "alias": "result",
            }
        ],
        "expression": "",
        "alias": "result",
        "start_time": start_time,
        "end_time": end_time,
        "type": "range",
        "slimit": 10001,
        "down_sample_range": "",
    }
    return resource.grafana.graph_unify_query(query_params)["series"]


def get_k8s_adaptive_step(start_time: int, end_time: int) -> int:
    """K8s 列表/趋势专用自适应步长阶梯（秒）。

    不复用 apm_web.utils.get_interval_number(..., interval="auto")，
    因为后者在 >72h 时会直接跳到 1d，粒度过粗导致子查询/统计结果严重失真。
    """
    duration = max(int(end_time) - int(start_time), K8S_BASE_STEP_SECONDS)
    for max_duration, step in K8S_ADAPTIVE_STEP_LADDER:
        if duration <= max_duration:
            return step
    return K8S_MAX_STEP_SECONDS


def format_promql_duration(seconds: int) -> str:
    """将秒数格式化为合法的单单位 PromQL duration 字符串（下限 1m）。"""
    seconds = max(int(seconds), K8S_BASE_STEP_SECONDS)
    if seconds % 86400 == 0:
        return f"{seconds // 86400}d"
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def get_k8s_short_window(
    start_time: int,
    end_time: int,
    window_seconds: int = K8S_SHORT_WINDOW_SECONDS,
) -> tuple[int, int]:
    """返回最新态查询的短尾窗 [max(start_time, end_time - window_seconds), end_time]。"""
    start_ts = int(start_time)
    end_ts = int(end_time)
    return max(start_ts, end_ts - window_seconds), end_ts


def _extract_dimensions(row: dict[str, Any]) -> dict[str, Any]:
    group_keys = row.get("group_keys") or []
    group_values = row.get("group_values") or []
    dimensions: dict[str, Any] = {}
    for index, key in enumerate(group_keys):
        clean_key = RE_DIMENSION_SUFFIX.sub("", key)
        dimensions[clean_key] = group_values[index] if index < len(group_values) else None
    return dimensions


def _normalize_timestamp_ms(raw_time: Any) -> int | None:
    """统一时间戳单位并解析为毫秒整数。

    兼容秒/毫秒数值、数字字符串与 ISO 时间字符串（对齐旧链路 arrow.get 语义），
    解析失败时返回 None，由调用方跳过该点，避免单点畸形数据打崩整个 series 转换。
    """
    if raw_time is None or isinstance(raw_time, bool):
        return None
    try:
        ts = float(raw_time)
    except (TypeError, ValueError, OverflowError):
        if not isinstance(raw_time, str):
            return None
        try:
            ts = arrow.get(raw_time.strip()).timestamp
        except (arrow.parser.ParserError, ValueError, TypeError, OverflowError):
            return None
    if not math.isfinite(ts):
        return None
    if 0 < ts < 10**11:
        ts *= 1000
    return int(ts)


def format_unify_query_promql_series(raw_series: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """将 /query/ts/promql 原始 series 轻量转换为 K8s 列表/趋势所需结构。

    直接提取 dimensions 与 datapoints([[value, timestamp_ms], ...])，
    跳过 UnifyQuery 逐点 dict 展开、AddNullDataProcessor 补点与 translate_dimensions。
    """
    formatted: list[dict[str, Any]] = []
    for row in raw_series or []:
        if "datapoints" in row and "dimensions" in row and "values" not in row:
            formatted.append({"dimensions": dict(row["dimensions"]), "datapoints": row["datapoints"]})
            continue

        dimensions = _extract_dimensions(row)
        columns = row.get("columns") or []
        time_idx = columns.index("_time") if "_time" in columns else 0
        if "_value" in columns:
            value_idx = columns.index("_value")
        elif "_result" in columns:
            value_idx = columns.index("_result")
        else:
            value_idx = 1

        datapoints: list[list[Any]] = []
        skipped_point_count = 0
        for point in row.get("values") or []:
            if len(point) <= max(time_idx, value_idx):
                skipped_point_count += 1
                continue
            timestamp_ms = _normalize_timestamp_ms(point[time_idx])
            if timestamp_ms is None:
                # 时间戳缺失/非法：跳过该点，避免污染后续末点筛选与排序
                skipped_point_count += 1
                continue
            val = point[value_idx]
            if isinstance(val, float) and math.isnan(val):
                val = None
            elif isinstance(val, int | float) and not isinstance(val, bool):
                # 对齐旧图表链路 data_format：数值按 POINT_PRECISION 取整
                val = round(val, getattr(settings, "POINT_PRECISION", 6))
            datapoints.append([val, timestamp_ms])

        if skipped_point_count:
            logger.warning(
                "skip %s invalid promql datapoints, name=%s, dimensions=%s",
                skipped_point_count,
                row.get("name"),
                dimensions,
            )

        formatted.append({"dimensions": dimensions, "datapoints": datapoints})
    return formatted


def query_k8s_promql_series(
    *,
    bk_biz_id: int,
    promql: str,
    start_time: int,
    end_time: int,
    step: int = K8S_BASE_STEP_SECONDS,
    instant: bool = False,
) -> list[dict[str, Any]]:
    """轻量执行 K8s PromQL 查询（直连 unify-query /query/ts/promql）。

    - 避开 GraphUnifyQueryResource 的图表格式化链路（AddNullDataProcessor / 逐点 dict 展开等）
    - 避开 QueryTypeProcessor 在 type="instant" 时截断 start_time 及覆写时间戳的副作用
    - 保持与 UnifyQueryAPIResource 一致的 space_uid / tenant_id / cookies_filter 路由
    """
    start_ts = int(start_time)
    end_ts = int(end_time)
    step_seconds = max(int(step), 1)
    aligned_end_ts: int | None = None
    # 窗口不足一个 step 时不对齐也不丢弃末点，避免对齐后的求值点落到请求窗口之外
    if not instant and end_ts - start_ts >= step_seconds:
        start_ts = time_interval_align(start_ts, step_seconds)
        end_ts = time_interval_align(end_ts, step_seconds)
        if end_ts < start_ts:
            end_ts = start_ts
        aligned_end_ts = end_ts

    cookies_filter = PrometheusTimeSeriesDataSource.filter_dict_to_promql_match(get_cookies_filter())
    params: dict[str, Any] = {
        "bk_biz_ids": [str(bk_biz_id)],
        "promql": promql,
        "match": cookies_filter,
        "start": str(start_ts),
        "end": str(end_ts),
        "step": f"{step_seconds}s",
        "timezone": timezone.get_current_timezone_name(),
        "is_verify_dimensions": False,
    }
    if instant:
        params["instant"] = True

    response = api.unify_query.query_data_by_promql(**params)
    series = format_unify_query_promql_series((response or {}).get("series"))
    if not instant and aligned_end_ts is not None:
        # 对齐旧链路 UnifyQuery.process_unify_query_data：range 查询丢弃时间戳等于对齐 end_time 的点
        drop_ts_ms = aligned_end_ts * 1000
        filtered_series: list[dict[str, Any]] = []
        for line in series:
            datapoints = line.get("datapoints") or []
            kept = [point for point in datapoints if point[1] != drop_ts_ms]
            if datapoints and not kept:
                continue
            line["datapoints"] = kept
            filtered_series.append(line)
        series = filtered_series
    return series

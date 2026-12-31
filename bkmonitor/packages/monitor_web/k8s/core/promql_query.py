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
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore
from collections.abc import Iterable
from typing import Any

import arrow
from django.conf import settings
from django.utils import timezone

from bkmonitor.data_source import PrometheusTimeSeriesDataSource
from bkmonitor.utils.thread_backend import ThreadPool
from bkmonitor.utils.time_tools import time_interval_align
from core.drf_resource import api
from monitor_web.grafana.utils import get_cookies_filter

logger = logging.getLogger(__name__)

# 最新态查询（method=sum/count）短尾窗宽度（秒），覆盖采集周期与上报抖动
K8S_SHORT_WINDOW_SECONDS = 600
# 默认基础步长（秒）
K8S_BASE_STEP_SECONDS = 60
# 历史按天查询，单次最多 1440 个分钟求值点，不扩大 step 或 rate 窗口。
K8S_HISTORY_WINDOW_SECONDS = 24 * 60 * K8S_BASE_STEP_SECONDS
# 表格允许两个采集周期的延迟。历史候选可以更早，不能作为当前值展示。
K8S_RECENT_WINDOW_SECONDS = 3 * K8S_BASE_STEP_SECONDS

# 与 UnifyQuery.RE_DIMENSION_SUFFIX 保持一致：剥离多表关联后缀 "_tableN"
RE_DIMENSION_SUFFIX = re.compile(r"_table\d+$")


def get_k8s_short_window(
    start_time: int,
    end_time: int,
    window_seconds: int = K8S_SHORT_WINDOW_SECONDS,
) -> tuple[int, int]:
    """返回最新态查询的短尾窗 [max(start_time, end_time - window_seconds), end_time]。"""
    start_ts = int(start_time)
    end_ts = int(end_time)
    return max(start_ts, end_ts - window_seconds), end_ts


def get_k8s_query_bounds(start_time: int, end_time: int, step: int = K8S_BASE_STEP_SECONDS) -> tuple[int, int]:
    """UQ 的 range 两端都包含。旧图表只保留对齐后 [start, end) 的点。"""
    if end_time - start_time < step:
        return end_time, end_time
    return time_interval_align(start_time, step), time_interval_align(end_time, step) - step


def get_k8s_recent_point(datapoints, bounds: tuple[int, int]):
    """按资源从新到旧选择最近三个完整分钟内的有效点，保留原始时间和零值。"""
    start, end = bounds
    for point in reversed(datapoints or []):
        value, timestamp = point
        if value is None or (isinstance(value, float) and not math.isfinite(value)):
            continue
        if start * 1000 <= timestamp <= end * 1000 and (end * 1000 - timestamp) % (K8S_BASE_STEP_SECONDS * 1000) == 0:
            return point
    return None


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


def format_unify_query_promql_series(
    raw_series: list[dict[str, Any]] | None, *, last_timestamp_ms: int | None = None
) -> list[dict[str, Any]]:
    """将 /query/ts/promql 原始 series 轻量转换为 K8s 列表/趋势所需结构。

    直接提取 dimensions 与 datapoints([[value, timestamp_ms], ...])，
    跳过 UnifyQuery 逐点 dict 展开、AddNullDataProcessor 补点与 translate_dimensions。
    """
    formatted: list[dict[str, Any]] = []
    for row in raw_series or []:
        if "datapoints" in row and "dimensions" in row and "values" not in row:
            points = row["datapoints"] or []
            if last_timestamp_ms is not None and points:
                points = [point for point in points if point[1] <= last_timestamp_ms]
                if not points:
                    continue
            formatted.append({"dimensions": dict(row["dimensions"]), "datapoints": points})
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
        # 列表排序与表格单元格只消费最后一个有效点。历史长窗口倒序查找，避免展开所有分钟。
        values = row.get("values") or []
        dropped_end = False
        for point in reversed(values) if last_timestamp_ms is not None else values:
            if len(point) <= max(time_idx, value_idx):
                skipped_point_count += 1
                continue
            timestamp_ms = _normalize_timestamp_ms(point[time_idx])
            if timestamp_ms is None:
                # 时间戳缺失/非法：跳过该点，避免污染后续末点筛选与排序
                skipped_point_count += 1
                continue
            if last_timestamp_ms is not None and timestamp_ms > last_timestamp_ms:
                dropped_end = True
                continue
            val = point[value_idx]
            if isinstance(val, float) and not math.isfinite(val):
                val = None
            elif isinstance(val, int | float) and not isinstance(val, bool):
                # 对齐旧图表链路 data_format：数值按 POINT_PRECISION 取整
                val = round(val, getattr(settings, "POINT_PRECISION", 6))
            if last_timestamp_ms is not None:
                if val is None:
                    if not datapoints:
                        datapoints.append([None, timestamp_ms])
                    continue
                datapoints = [[val, timestamp_ms]]
                break
            datapoints.append([val, timestamp_ms])

        if skipped_point_count:
            logger.warning(
                "skip %s invalid promql datapoints, name=%s, dimensions=%s",
                skipped_point_count,
                row.get("name"),
                dimensions,
            )

        if not dropped_end or datapoints:
            formatted.append({"dimensions": dimensions, "datapoints": datapoints})
    return formatted


class PromqlSeries(list):
    """只有完整响应才能用于复用排序值或确认请求的资源无数据。"""

    def __init__(self, series, *, complete: bool, table_ids: set[str] | None = None):
        super().__init__(series)
        self.complete = complete
        self.table_ids = table_ids


def query_k8s_promql_series(
    *,
    bk_biz_id: int,
    promql: str,
    start_time: int,
    end_time: int,
    step: int = K8S_BASE_STEP_SECONDS,
) -> PromqlSeries:
    """使用 range 保留分钟采样，UQ 在返回前会过滤 NaN 和 Inf，避免比率类指标序列化失败。"""
    step_seconds = max(int(step), 1)
    start_ts, end_ts = get_k8s_query_bounds(int(start_time), int(end_time), step_seconds)
    params = _range_params(bk_biz_id, promql, start_ts, end_ts, step_seconds)
    if int(end_time) - int(start_time) < step_seconds:
        # 不足一个周期时只在原始结束时刻求值，不能将起点对齐到窗外。
        params["not_time_align"] = True

    response = api.unify_query.query_data_by_promql(**params)
    series = format_unify_query_promql_series((response or {}).get("series"), last_timestamp_ms=end_ts * 1000)
    return PromqlSeries(series, complete=_complete_response(response), table_ids=_confirmed_table_ids(response))


def _range_params(bk_biz_id, promql, start_ts, end_ts, step_seconds):
    cookies_filter = PrometheusTimeSeriesDataSource.filter_dict_to_promql_match(get_cookies_filter())
    return {
        "bk_biz_ids": [str(bk_biz_id)],
        "promql": promql,
        "match": cookies_filter,
        "start": str(start_ts),
        "end": str(end_ts),
        "step": f"{step_seconds}s",
        "timezone": timezone.get_current_timezone_name(),
        "is_verify_dimensions": False,
    }


def _complete_response(response):
    status = (response or {}).get("status") or {}
    return (
        isinstance((response or {}).get("series"), list)
        and not response.get("is_partial")
        and not status.get("is_partial")
        and not status.get("series_limit_reached")
        and status.get("code") != "QUERY_TS_PARTIAL"
    )


def _confirmed_table_ids(response) -> set[str] | None:
    # 不支持来源表或部分结果标记的查询服务仍按原有方式逐段查询。
    if not response or response.get("is_partial") is not False:
        return None
    tables = response.get("result_table_id")
    if isinstance(tables, list) and tables and all(isinstance(name, str) and name for name in tables):
        return set(tables)
    return None


# 每个 Web 进程最多一组并行补查，其他请求仍按原串行路径执行。
_history_pool_slot = BoundedSemaphore(1)


def query_history_windows(bk_biz_id, promql, windows: Iterable[tuple[int, int]], workers: int):
    """限制预取数量，按时间从近到远交付结果，避免较早的值覆盖最新值。windows 可为生成器，按需惰性消费。"""
    workers = min(workers, 4)
    if workers <= 1 or not _history_pool_slot.acquire(blocking=False):
        for start, end in windows:
            yield query_k8s_promql_series(bk_biz_id=bk_biz_id, promql=promql, start_time=start, end_time=end)
        return

    try:
        query = ThreadPool.get_func_with_local(query_k8s_promql_series)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            pending = deque()
            for start, end in windows:
                pending.append(pool.submit(query, bk_biz_id=bk_biz_id, promql=promql, start_time=start, end_time=end))
                if len(pending) == workers:
                    yield pending.popleft().result()
            while pending:
                yield pending.popleft().result()
    finally:
        _history_pool_slot.release()


def empty_namespace_history_windows(bk_biz_id, selector, first, upper, table_ids) -> set[int]:
    """按历史分段的右边界探测原始样本。只有明确返回 1 的分段才能跳过。"""
    day = K8S_HISTORY_WINDOW_SECONDS
    ends = range(upper, first, -day)
    # 每分钟求值的 rate[1m] 和外层 [1m:1m] 都要回看，额外留出一个采集周期。
    lookback = day + 3 * K8S_BASE_STEP_SECONDS
    params = _range_params(bk_biz_id, f"absent_over_time({selector}[{lookback}s])", ends[-1], upper, day)
    # 使用分段自己的时间网格，禁止按自然日重对齐或平移一个 step。
    params["not_time_align"] = True
    try:
        response = api.unify_query.query_data_by_promql(**params)
        valid = (
            _complete_response(response)
            and _confirmed_table_ids(response) == table_ids
            and len(response["series"]) == 1
            and response["series"][0].get("columns") == ["_time", "_value"]
        )
        if not valid:
            logger.warning("K8s namespace history probe response incomplete or unexpected, using minute queries")
            return set()
        # 直接核对原始毫秒时间和标记，不能用图表的精度取整把其他值变成 1。
        row = response["series"][0]
        expected = {ts * 1000: ts for ts in ends}
        return {expected[ts] for ts, value in row["values"] if ts in expected and value == 1 and value is not True}
    except Exception:
        # 旧版查询服务可能不支持缺失探测，仍使用原始分钟查询。
        logger.warning("K8s namespace history probe failed, using minute queries", exc_info=True)
        return set()

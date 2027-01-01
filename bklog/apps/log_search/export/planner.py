"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""

import copy
from dataclasses import dataclass, replace
from itertools import groupby

import ujson

from apps.api import UnifyQueryApi
from apps.log_search.constants import ExportErrorCode, ExportJobStatus, ExportSearchType
from apps.log_search.export import state
from apps.log_search.export.config import policy_from_snapshot
from apps.log_search.export.query import SCENE_ROUTE_VERSION, apply_time_range, snapshot_time_fields, time_order
from apps.log_search.export.scheduler import request_parts_dispatch
from apps.log_unifyquery.handler.base import UnifyQueryHandler
from apps.log_unifyquery.handler.scene_search import SceneUnifyQueryHandler
from apps.utils.log import logger


class PlanError(Exception):
    """规划阶段的确定性失败；retryable 表示换一次尝试可能成功。"""

    def __init__(self, code, detail="", retryable=False):
        super().__init__(detail or code)
        self.code = code
        self.retryable = retryable


def encode_export_row(row):
    """与旧异步导出链路一致的 JSONL 编码方式。"""
    return (ujson.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")


def build_handler(job, start=None, end=None):
    """
    用任务创建时冻结的快照重建查询 Handler
    """
    if job.search_type == ExportSearchType.SCENE:
        # 不能重建并放宽在途任务创建时的选表范围，也不能继续使用未隔离的旧快照。
        if (
            any(
                condition.get("field_name") == "cluster_id"
                for group in job.search_params.get("table_id_conditions", [])
                for condition in group
            )
            and job.search_params.get("scene_route_version") != SCENE_ROUTE_VERSION
        ):
            raise PlanError(ExportErrorCode.PLANNING_FAILED, "集群导出路由已升级，请重新创建导出任务")
        handler = SceneUnifyQueryHandler(copy.deepcopy(job.search_params))
    else:
        handler = UnifyQueryHandler(copy.deepcopy(job.search_params))
    base_dict = copy.deepcopy(job.base_dict)
    fields = job.search_params.get("export_time_fields")
    if fields is None:
        fields = snapshot_time_fields(handler, job.search_type)
    handler.export_time_fields = fields
    if start is not None:
        apply_time_range(base_dict, fields, start, end)
    handler.base_dict = base_dict
    return handler


def _statistics_params(handler, start, end):
    params = copy.deepcopy(handler.base_dict)
    apply_time_range(params, handler.export_time_fields, start, end)
    params.update(
        {
            "from": 0,
            # 一期只做应用层时间分片，明确关闭 ES slice
            "slice_max": 0,
            "highlight": {"enable": False},
        }
    )
    return params


def _aggregate_params(handler, start, end):
    params = _statistics_params(handler, start, end)
    # 多索引集聚合统一归并到同一 reference_name，避免 PromQL 向量交集在部分路由无数据时丢桶或返回空序列
    for query in params.get("query_list", []):
        query["reference_name"] = "a"
    params["metric_merge"] = "a"
    return params


def _series_points(result, label):
    """取出聚合结果的单序列点位；聚合只应返回一条序列，多于一条说明统计口径不成立。"""
    series = result["series"]
    if len(series) > 1:
        raise PlanError(ExportErrorCode.STATISTICS_FAILED, f"unify-query {label}返回了多条序列", retryable=True)
    return [(item[0], item[1]) for item in (series[0]["values"] if series else [])]


def count_rows(handler, start, end):
    """
    区间内的总条数，用于配额校验和分片收益估算。

    不能用 query/ts/raw 的 total：unify-query 未设置 track_total_hits，超过 1 万会被 ES 截断
    （多路由成倍截断），配额和密度估算都会失真；聚合 count 不受 result window 限制。
    """
    params = _aggregate_params(handler, start, end)
    for query in params.get("query_list", []):
        query["function"] = [{"method": "count"}]
        query["time_aggregation"] = {}
    result = UnifyQueryApi.query_ts_reference(params)
    return int(sum(value for _, value in _series_points(result, "统计")))


def sample_rows(handler, start, end, limit):
    """采样少量日志用来估算平均序列化字节数，避免单条日志很大时只按条数判断失真。"""
    params = _statistics_params(handler, start, end)
    params["limit"] = limit
    result = UnifyQueryApi.query_ts_raw(params)
    # 复用 handler 的结果投影，保证采样口径与真实导出完全一致
    return [encode_export_row(row) for row in handler.project_export_rows(result)]


def histogram(handler, start, end, interval):
    """按 interval 统计时间密度，用于定位热点区间。返回 {桶起始毫秒: 条数}。"""
    window = f"{interval}ms"
    params = _aggregate_params(handler, start, end)
    for query in params.get("query_list", []):
        query["function"] = [{"method": "count"}, {"method": "date_histogram", "window": window}]
        query["time_aggregation"] = {}
    params.update({"step": window, "order_by": []})
    result = UnifyQueryApi.query_ts_reference(params)
    buckets = {}
    for timestamp, value in _series_points(result, "直方图"):
        buckets[timestamp] = buckets.get(timestamp, 0) + value
    return buckets


@dataclass(frozen=True)
class PartSpec:
    """一个待落库的分片时间范围，estimated_* 是规划期的预估值。"""

    start_time: int
    end_time: int
    estimated_rows: int
    estimated_bytes: int
    oversized: bool = False


@dataclass(frozen=True)
class PlanResult:
    """规划输入与产出，随计划版本落库。分片数由调用方按实际分片计划写入，不在此重复。"""

    total_rows: int
    avg_row_bytes: int
    initial_interval_ms: int


def is_hot(rows, avg_bytes, policy):
    if rows >= int(policy.target_rows * policy.split_factor):
        return True
    return rows * avg_bytes >= int(policy.target_bytes * policy.split_factor)


def can_merge(rows, size, policy):
    if rows > int(policy.target_rows * policy.merge_factor):
        return False
    return size <= int(policy.target_bytes * policy.merge_factor)


def _ceil_to(value, step):
    return -(-int(value) // step) * step


# unify-query 的 date_histogram 只接受规整时长，任意毫秒值（如 177078ms）会返回空序列
INTERVAL_LADDER_MS = (
    *(unit * 1000 for unit in (1, 2, 3, 5, 10, 15, 20, 30)),
    *(unit * 60_000 for unit in (1, 2, 3, 5, 10, 15, 30, 60)),
    *(unit * 3_600_000 for unit in (2, 3, 6, 12, 24)),
)


def _canonical_interval(interval, span):
    """把桶宽向上取整到 unify-query 接受的规整时长，且不超过查询跨度。"""
    candidates = [value for value in INTERVAL_LADDER_MS if value <= span]
    if not candidates:
        return span
    for value in candidates:
        if value >= interval:
            return value
    return candidates[-1]


def _bucket_origin(buckets, interval):
    """桶键锚点由 unify-query 决定，按 start_time 推出的网格可能取不到桶。"""
    return min(buckets) % interval


def choose_interval(total, start, end, tick, policy):
    """按数据密度反推初始统计桶宽，让桶数只和数据量有关，并用 max_buckets 兜住上限。"""
    span = max(tick, end - start)
    if total <= 0:
        return _canonical_interval(policy.bucket_seconds * 1000, span)
    interval = int(policy.target_rows * span / total)
    interval = max(interval, policy.bucket_seconds * 1000)
    interval = max(interval, _ceil_to(span / policy.max_buckets, tick))
    return _canonical_interval(interval, span)


def refine(handler, start, end, rows, tick, policy, avg_bytes):
    """把超过触发值的时间范围按时间二分，直到达到软目标或切分步长下界。"""
    parts = []
    pending = [(start, end, rows)]
    while pending:
        left, right, count = pending.pop()
        hot = is_hot(count, avg_bytes, policy)
        if not hot or right - left <= tick:
            # 到达最小步长仍超量时标记 oversized，交由 Worker 按原样受控执行
            parts.append(PartSpec(left, right, count, count * avg_bytes, oversized=hot))
            continue
        # 纯中点二分：不对齐步长，二分点必然落在区间内部，oversized 宽度也不会超过步长
        middle = (left + right) // 2
        pending.append((middle, right, count_rows(handler, middle, right)))
        pending.append((left, middle, count_rows(handler, left, middle)))
    return parts


def _walk_buckets(buckets, interval, start, end):
    """按 unify-query 的桶网格遍历区间，产出 (左端, 右端, 桶键)。"""
    cursor = start - (start - _bucket_origin(buckets, interval)) % interval
    while cursor < end:
        yield max(cursor, start), min(cursor + interval, end), cursor
        cursor += interval


def choose_refine_interval(rows, span, avg_bytes, tick, policy):
    """细化粒度：按段内密度反推，受最小步长与桶数上限约束，一次统计即可铺满该段。"""
    floor = max(tick, _ceil_to(span / policy.max_buckets, tick))
    by_rows = policy.target_rows * span / rows
    by_bytes = policy.target_bytes * span / (rows * avg_bytes)
    return _canonical_interval(max(int(min(by_rows, by_bytes)), floor), span)


def plan_hot_segment(handler, segment, avg_bytes, policy, parent_interval):
    """将连续原桶 (左端, 右端, 条数) 细化一次，仍超标的细桶交回二分。"""
    start, end = segment[0][0], segment[-1][1]
    tick = policy.split_step_ms
    interval = parent_interval
    if end - start > tick:
        rows = sum(count for _, _, count in segment)
        interval = choose_refine_interval(rows, end - start, avg_bytes, tick, policy)
    if interval < parent_interval:
        buckets = histogram(handler, start, end, interval)
        if not buckets:
            # 首轮能拿到分布而这里拿不到，说明统计链路异常；交给重试而不是猜一份计划
            raise PlanError(ExportErrorCode.STATISTICS_FAILED, "unify-query 直方图未返回任何数据点", retryable=True)
        segment = [
            (left, right, buckets.get(cursor, 0))
            for left, right, cursor in _walk_buckets(buckets, interval, start, end)
        ]
    # 无法细化时保留首轮桶及其计数，避免对合并区间重新二分统计。
    parts = []
    for left, right, count in segment:
        parts.extend(refine(handler, left, right, count, tick, policy, avg_bytes))
    return parts


def merge_adjacent(parts, policy):
    """相邻小分片合并，减少低密度区间产生的大量碎片。"""
    merged = []
    for part in parts:
        previous = merged[-1] if merged else None
        if (
            previous is not None
            and not previous.oversized
            and not part.oversized
            and previous.end_time == part.start_time
            and (
                # 空片不增加预估负载，可豁免容量阈值，但仍保留 oversized 和时间相邻约束。
                previous.estimated_rows == previous.estimated_bytes == 0
                or part.estimated_rows == part.estimated_bytes == 0
                or can_merge(
                    previous.estimated_rows + part.estimated_rows,
                    previous.estimated_bytes + part.estimated_bytes,
                    policy,
                )
            )
        ):
            merged[-1] = replace(
                previous,
                end_time=part.end_time,
                estimated_rows=previous.estimated_rows + part.estimated_rows,
                estimated_bytes=previous.estimated_bytes + part.estimated_bytes,
            )
            continue
        merged.append(part)
    return merged


def build_parts(job, policy):
    """生成覆盖 [start_time, end_time) 且无重叠无遗漏的完整分片计划，返回分片、总量与规划过程量。"""
    handler = build_handler(job)
    total = count_rows(handler, job.start_time, job.end_time)
    if total > policy.max_rows:
        raise PlanError(ExportErrorCode.QUOTA_EXCEEDED, f"预计条数 {total} 超过单任务上限 {policy.max_rows}")
    step = policy.split_step_ms
    interval = choose_interval(total, job.start_time, job.end_time, step, policy)
    if not total:
        parts = [PartSpec(job.start_time, job.end_time, 0, 0)]
        return parts, total, _plan_result(total, policy.fallback_row_bytes, interval)

    avg_bytes = policy.fallback_row_bytes
    sample = sample_rows(handler, job.start_time, job.end_time, policy.sample_rows)
    if sample:
        avg_bytes = max(1, sum(len(row) for row in sample) // len(sample))

    if time_order(job) is None:
        # 非时间主排序必须交给 UQ 在完整范围排序，不能拼接时间片后悄悄改变用户顺序。
        return (
            [PartSpec(job.start_time, job.end_time, total, total * avg_bytes)],
            total,
            _plan_result(total, avg_bytes, interval),
        )

    buckets = histogram(handler, job.start_time, job.end_time, interval)
    if not buckets:
        # 有总量却拿不到时间分布，说明统计链路异常；交给重试而不是猜一份没有密度依据的等分计划
        raise PlanError(ExportErrorCode.STATISTICS_FAILED, "unify-query 直方图未返回任何数据点", retryable=True)

    parts = []
    coarse = (
        (left, right, buckets.get(cursor, 0))
        for left, right, cursor in _walk_buckets(buckets, interval, job.start_time, job.end_time)
    )
    for hot, segment in groupby(coarse, key=lambda bucket: is_hot(bucket[2], avg_bytes, policy)):
        if hot:
            parts.extend(plan_hot_segment(handler, list(segment), avg_bytes, policy, interval))
        else:
            parts.extend(PartSpec(left, right, rows, rows * avg_bytes) for left, right, rows in segment)
        parts = merge_adjacent(parts, policy)
        if len(parts) > policy.max_parts:
            raise PlanError(ExportErrorCode.PART_LIMIT_EXCEEDED, f"分片数量超过上限 {policy.max_parts}")
    return parts, total, _plan_result(total, avg_bytes, interval)


def _plan_result(total, avg_bytes, interval):
    return PlanResult(total_rows=total, avg_row_bytes=avg_bytes, initial_interval_ms=interval)


def run_planning(job_id):
    """规划一个任务的完整分片计划；重复投递由状态流转保证幂等。"""
    job = state.claim_planning(job_id)
    # 认领失败、或次数耗尽（此时返回的是刚被判失败的任务）时不再发起规划查询，结果会被栅栏作废
    if job is None or job.status != ExportJobStatus.PLANNING:
        return
    try:
        # 使用任务创建时冻结的策略，避免灰度调整影响已准入的任务
        policy = policy_from_snapshot(job.policy)
        parts, total, result = build_parts(job, policy)
        planned_job = state.persist_plan(
            job.pk, job.planning_attempts, parts=parts, estimated_total=total, plan_result=result
        )
        if planned_job is not None:
            request_parts_dispatch()
    except PlanError as error:
        logger.warning("[run_planning] job=%s code=%s detail=%s", job.pk, error.code, error)
        state.fail_planning(job.pk, job.planning_attempts, error.code, str(error), retryable=error.retryable)
    except Exception as error:  # pylint: disable=broad-except
        logger.exception("[run_planning] job=%s planning failed: %s", job.pk, error)
        state.fail_planning(
            job.pk, job.planning_attempts, ExportErrorCode.PLANNING_FAILED, type(error).__name__, retryable=True
        )

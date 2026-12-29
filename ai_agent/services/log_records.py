"""小鲸日志明细卡只用本轮检索条件及对应的全量时间桶。"""

from collections import Counter
import json
import logging
import re

from ai_agent.services.card_interactions import _resolve_window_ms, _to_window_bound_ms

logger = logging.getLogger("ai_whale")
_MAX_BUCKETS = 120
_RAW_TOTAL_LIMIT = 10_000


def log_total_may_be_capped(payload: dict) -> bool:
    """未启用精确计数时，UQ 原始日志检索的 total 可能停在 ES 计数上限。"""
    return (
        payload.get("total") == _RAW_TOTAL_LIMIT
        and not payload.get("total_exact")
        and payload.get("matchCount") is None
        and payload.get("match_count") is None
    )


def safe_log_query(value) -> str | None:
    """检索式中的敏感值不能进入卡片、跳转参数或追问上下文。"""
    from ai_agent.services.tool_presentation import sanitize_value

    if not isinstance(value, str) or not value.strip() or value.strip() == "*":
        return ""
    if sanitize_value(value) != value or re.search(r"[\x00-\x1f\x7f]", value):
        return None
    return value.strip()


def _filter_text(conditions: dict) -> str:
    from ai_agent.services.tool_presentation import is_sensitive_key, sanitize_value

    fields = conditions.get("field_list") or []
    joins = conditions.get("condition_list") or []
    parts = []
    for i, field in enumerate(fields):
        name, op, values = field.get("field_name"), field.get("op"), field.get("value")
        if not safe_log_query(name) or not op or not isinstance(values, list) or not values:
            return "已设置字段过滤"
        if i:
            join = joins[i - 1].upper() if i <= len(joins) else "AND"
            if join not in ("AND", "OR"):
                return "已设置字段过滤"
            parts.append(join)
        if is_sensitive_key(name, dotted_keys=True) or sanitize_value(values) != values:
            parts.append(f"{name} [已隐藏]")
            continue
        operator = {"eq": "=", "ne": "!=", "req": "=~", "nreq": "!~"}.get(op, op)
        rendered = [json.dumps(v, ensure_ascii=False) for v in values]
        value = rendered[0]
        if len(rendered) > 1:
            operator = {"eq": "IN", "ne": "NOT IN"}.get(op, op)
            value = f"({', '.join(rendered)})"
        parts.append(f"{name} {operator} {value}")
    return " ".join(parts)


def log_pattern(entry, pattern):
    if isinstance(pattern, str):
        pattern = pattern.strip()
    if pattern and pattern != "*":
        return pattern
    if entry.get("tool_name") != "search_logs":
        return "未提供日志模式"
    args = entry.get("arguments") or {}
    query = safe_log_query(args.get("query_string"))
    if query is None:
        return "检索条件已隐藏"
    filters = _filter_text(args.get("conditions") or {})
    if query and filters:
        return f"({query}) AND ({filters})"
    return query or filters or ("当前场景的全部日志" if args.get("target_type") == "scene" else "全部日志")


def _read_histogram(user, biz_id, index, query, conditions, start, end, step):
    from ai_agent.services.observability_tools import inprocess_request_scope
    from bkm_space.utils import bk_biz_id_to_space_uid
    from kernel_api.resource.log_search import get_log_unify_query_table
    from kernel_api.resource.mcp_uq import query_uq
    from kernel_api.unified_mcp.permissions import (
        _unique_log_index_set,
        log_catalog_read_scope,
        session_permission_state,
    )
    from kernel_api.unified_mcp.registry import get_tool_registry

    with (
        inprocess_request_scope(user, biz_id) as request,
        log_catalog_read_scope(user.tenant_id, user.username, biz_id) as scope,
    ):
        tool = get_tool_registry().get("search_logs")
        state = session_permission_state(tool, request, biz_id, {"index_set_id": index}, native_only=True)
        if state["state"] != "granted" or state["resource"].get("index_set_id") != str(index):
            return None
        index_info = _unique_log_index_set(scope["catalog"], index)
        # 与日志检索页使用相同的 date_histogram。只传检索条件，不能沿用明细分页或排序。
        item = {
            "data_source": "bklog",
            "table_id": get_log_unify_query_table(index, conditions, query),
            "reference_name": "a",
            "time_field": "time",
            "field_name": index_info.get("time_field") or "dtEventTimeStamp",
            "query_string": query,
            "conditions": conditions or {"field_list": [], "condition_list": []},
            "function": [{"method": "count"}, {"method": "date_histogram", "window": step}],
            "time_aggregation": {},
        }
        return query_uq(
            "query_reference",
            {
                "query_list": [item],
                "metric_merge": "a",
                "space_uid": bk_biz_id_to_space_uid(biz_id),
                "start_time": str(start),
                "end_time": str(end),
                "step": step,
            },
        )


def _histogram_points(response, start, end, step_ms):
    if not response or response.get("is_partial") or response.get("truncated") or response.get("error"):
        return []
    series = response.get("series") or []
    if len(series) != 1 or series[0].get("group_values"):
        return []
    # UQ 返回 [桶起点, 条数]，首桶可能向下对齐到窗口开始前。缺桶不补零。
    points = {}
    for stamp, count in series[0]["values"]:
        stamp = _to_window_bound_ms(stamp)
        if type(count) not in (int, float) or count < 0 or not float(count).is_integer():
            return []
        if not stamp or not start - step_ms < stamp <= end or stamp in points:
            return []
        points[stamp] = int(count)
    # 明细检索包含结束时刻。仅移除 date_histogram 在右边界额外返回的空桶。
    if points.get(end) == 0:
        del points[end]
    if len(points) > _MAX_BUCKETS + 1:
        return []
    return [[points[stamp], stamp] for stamp in sorted(points)]


def _scene_points(payload, start, end, step_ms):
    # 场景检索由日志平台动态选表，不能套用一个索引集。只有整批日志都已返回才可本地分桶。
    rows = payload.get("list")
    if not rows or len(rows) != payload.get("total") or payload.get("done") is False:
        return []
    counts = Counter()
    for row in rows:
        stamp = _to_window_bound_ms(row.get("dtEventTimeStamp"))
        if not stamp or not start <= stamp <= end:
            return []
        counts[stamp - stamp % step_ms] += 1
    return [[counts[stamp], stamp] for stamp in sorted(counts)]


def complete_log_trend(data, entry, collector, user):
    """仅在实际发布明细卡时按原窗口补查，失败不影响已有明细。"""
    from ai_agent.services.hermes_executor import _tool_timeout_seconds, run_sync_with_timeout

    result = data["result"]
    if entry["tool_name"] != "search_logs" or result["series"] or not result["matchCount"]:
        return
    args = entry["arguments"]
    scope = entry.get("resource_scope") or {}
    window = _resolve_window_ms(entry["time_window"])
    if (
        not user
        or user.username != collector.username
        or (collector.tenant_id and user.tenant_id != collector.tenant_id)
        or collector.bk_biz_id != entry["bk_biz_id"]
        or not window
        or entry["data"].get("is_partial")
        or entry["data"].get("truncated")
    ):
        return
    start, end = window
    if not 0 < end - start <= 86_400_000:
        return
    minutes = next(m for m in (1, 5, 10, 15) if end - start <= m * 60_000 * _MAX_BUCKETS)
    step_ms = minutes * 60_000
    try:
        if scope.get("target_type") == "scene" and scope.get("index_set_ids"):
            points = _scene_points(entry["data"], start, end, step_ms)
        elif scope.get("target_type") == "index_set":
            index = scope.get("index_set_id")
            if type(index) is not int or index <= 0 or args.get("index_set_id", index) != index:
                return
            query = (args.get("query_string") or "*").strip()
            timed_out, response = run_sync_with_timeout(
                lambda: _read_histogram(
                    user, collector.bk_biz_id, index, query, args.get("conditions"), start, end, f"{minutes}m"
                ),
                timeout=min(3.0, _tool_timeout_seconds()),
            )
            if timed_out:
                logger.info("Log card trend timed out")
                return
            points = _histogram_points(response, start, end, step_ms)
            total = sum(count for count, _ in points)
            # 仅允许同一检索的完整聚合上调可能被截断的原始计数。
            if total > result["matchCount"] and log_total_may_be_capped(entry["data"]):
                result["matchCount"] = total
            elif total != result["matchCount"]:
                return
        else:
            return
        if points:
            result["series"] = [{"key": "logs", "datapoints": points}]
    except Exception as error:
        logger.info("Log card trend unavailable: %s", type(error).__name__)

"""General first-party authorized alert graph metric reader for AI Whale MCP."""

from __future__ import annotations

import logging
import math
from itertools import pairwise
from typing import Any

from django.conf import settings
from rest_framework.exceptions import PermissionDenied

from ai_whale.mcp.contracts import format_shanghai_iso
from ai_whale.mcp.settings import parse_strict_biz_id

logger = logging.getLogger("ai_whale")

_AUXILIARY_SERIES_TYPES = frozenset(
    {
        "threshold",
        "baseline",
        "upper_bound",
        "lower_bound",
        "predict",
        "forecast",
        "compare",
        "anomaly",
        "anomaly_score",
        "is_anomaly",
    }
)
_STATIC_THRESHOLD_METHODS = {
    "gt": lambda v, t: v > t,
    "gte": lambda v, t: v >= t,
    "lt": lambda v, t: v < t,
    "lte": lambda v, t: v <= t,
    "eq": lambda v, t: v == t,
    "neq": lambda v, t: v != t,
}
_MAX_SERIES = 5
_MAX_POINTS_PER_SERIES = 120
_MAX_CHART_POINTS = 10
_MAX_GRAPH_WINDOW_SECONDS = 86400


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def _is_auxiliary_series(series: dict[str, Any]) -> bool:
    for key in ("type", "metric_field", "alias", "target"):
        val = str(series.get(key) or "").strip().lower()
        if any(marker in val for marker in _AUXILIARY_SERIES_TYPES):
            return True
    if series.get("is_auxiliary") or series.get("is_baseline") or series.get("is_threshold"):
        return True
    return False


def _extract_static_threshold(strategy_snapshot: dict[str, Any] | None, severity: int | None) -> dict[str, Any]:
    if not isinstance(strategy_snapshot, dict) or severity is None:
        return {"status": "unavailable", "reason": "缺少策略快照或告警级别"}
    items = strategy_snapshot.get("items") or []
    if len(items) != 1 or not isinstance(items[0], dict):
        return {"status": "unsupported", "reason": "多指标项或复合策略不支持自动静态阈值比较"}
    algos = [a for a in (items[0].get("algorithms") or []) if isinstance(a, dict) and a.get("level") == severity]
    if len(algos) != 1:
        return {"status": "unsupported", "reason": "当前级别存在多条检测算法"}
    algo = algos[0]
    if algo.get("type") != "Threshold":
        return {"status": "unsupported", "reason": f"算法类型 {algo.get('type') or 'unknown'} 为非静态阈值"}
    if algo.get("unit_prefix"):
        return {"status": "unsupported", "reason": "阈值包含单位前缀换算，需人工核对"}
    config = algo.get("config") or []
    if len(config) != 1 or not isinstance(config[0], list) or len(config[0]) != 1 or not isinstance(config[0][0], dict):
        return {"status": "unsupported", "reason": "复合阈值条件不支持单一比较"}
    rule = config[0][0]
    method = str(rule.get("method") or "").lower()
    threshold = _finite_number(rule.get("threshold"))
    if method not in _STATIC_THRESHOLD_METHODS or threshold is None:
        return {"status": "unsupported", "reason": "阈值比较符或数值无效"}
    return {
        "status": "ok",
        "method": method,
        "threshold": threshold,
        "unit": str(algo.get("unit") or ""),
    }


def _downsample_points(points: list[list[Any]], limit: int = _MAX_POINTS_PER_SERIES) -> tuple[list[list[Any]], bool]:
    if len(points) <= limit:
        return points, False
    step = max(1, math.ceil(len(points) / limit))
    sampled = points[::step]
    if sampled[-1] != points[-1]:
        sampled.append(points[-1])
    return sampled[:limit], True


def _chart_points(points: list[list[Any]]) -> list[dict[str, Any]]:
    """Sample the full interior, before the legacy series is downsampled."""
    last = len(points) - 1
    if len(points) <= _MAX_CHART_POINTS:
        indices = range(len(points))
    else:
        valid = [i for i, (_, value) in enumerate(points) if value is not None]
        selected = {0, last, max(valid, key=lambda i: points[i][1]), min(valid, key=lambda i: points[i][1])}
        # Consecutive nulls form one gap. Preserve the values on both sides.
        gaps = 0
        for left, right in pairwise(valid):
            if right > left + 1:
                selected.update((left, left + 1, right))
                gaps += 1
                if gaps == 2:
                    break
        remaining = [i for i in valid if i not in selected]
        count = min(_MAX_CHART_POINTS - len(selected), len(remaining))
        for i in range(1, count + 1):
            selected.add(remaining[i * (len(remaining) + 1) // (count + 1) - 1])
        indices = sorted(selected)

    first_time = format_shanghai_iso(points[0][0])
    last_time = format_shanghai_iso(points[-1][0])
    cross_day = first_time and last_time and first_time[:10] != last_time[:10]
    anchors = {}
    for i in indices:
        ts, value = points[i]
        if instant := format_shanghai_iso(ts):
            label = instant[5:16].replace("T", " ") if cross_day else instant[11:16]
            anchors[instant] = {"time": instant, "label": label, "value": value}
    return [anchors[key] for key in sorted(anchors)]


def project_alert_graph_result(
    raw_graph: Any,
    *,
    strategy_snapshot: dict[str, Any] | None = None,
    severity: int | None = None,
    interval_seconds: int | None = None,
) -> dict[str, Any]:
    """Project raw AlertGraphQueryResource output into verified metric series statistics."""
    if not isinstance(raw_graph, dict):
        return {"status": "unsupported", "reason": "该告警类型不支持原图时序查询", "series": []}
    upstream_partial = bool(raw_graph.get("is_partial") or raw_graph.get("truncated"))
    empty = {"status": "partial" if upstream_partial else "empty", "series": []}
    raw_series = raw_graph.get("series")
    if not isinstance(raw_series, list):
        return empty

    primary = [s for s in raw_series if isinstance(s, dict) and not _is_auxiliary_series(s)]
    if not primary:
        return empty

    threshold_info = _extract_static_threshold(strategy_snapshot, severity)
    projected_series: list[dict[str, Any]] = []
    truncated_series = len(primary) > _MAX_SERIES

    for s in primary[:_MAX_SERIES]:
        datapoints = s.get("datapoints") if isinstance(s.get("datapoints"), list) else []
        valid_points: list[tuple[int, float]] = []
        normalized_points: list[list[Any]] = []
        missing_points = 0
        first_valid = last_valid = 0
        for pair in datapoints:
            if not isinstance(pair, list | tuple) or len(pair) < 2:
                continue
            val = _finite_number(pair[0])
            ts = pair[1]
            if isinstance(ts, bool) or not isinstance(ts, int | float):
                continue
            ts_int = int(ts)
            if val is None:
                missing_points += 1
                normalized_points.append([ts_int, None])
            else:
                last_valid = len(normalized_points)
                if not valid_points:
                    first_valid = last_valid
                valid_points.append((ts_int, val))
                normalized_points.append([ts_int, val])

        if not valid_points:
            continue

        interior = normalized_points[first_valid : last_valid + 1]
        interior_missing = len(interior) - len(valid_points)
        peak_ts, peak_val = max(valid_points, key=lambda item: item[1])
        min_ts, min_val = min(valid_points, key=lambda item: item[1])
        latest_ts, latest_val = valid_points[-1]
        sampled_points, points_downsampled = _downsample_points(normalized_points)

        series_unit = str(s.get("unit") or "").strip()
        threshold_unit = str(threshold_info.get("unit") or "").strip()
        comparison: dict[str, Any]
        if threshold_info.get("status") != "ok":
            comparison = threshold_info
        elif threshold_unit and not series_unit:
            comparison = {"status": "unsupported", "reason": "指标单位缺失，无法与带单位阈值安全比较"}
        elif threshold_unit and series_unit and threshold_unit != series_unit:
            comparison = {"status": "unsupported", "reason": "指标单位与阈值单位不一致"}
        else:
            comparator = _STATIC_THRESHOLD_METHODS[threshold_info["method"]]
            exceeded_pts = [(ts, v) for ts, v in valid_points if comparator(v, threshold_info["threshold"])]
            comparison = {
                "status": "ok",
                "method": threshold_info["method"],
                "threshold": threshold_info["threshold"],
                "exceeded_points": len(exceeded_pts),
                "peak_exceeded": comparator(peak_val, threshold_info["threshold"]),
                "latest_exceeded": comparator(latest_val, threshold_info["threshold"]),
            }
            if exceeded_pts:
                comparison["first_exceeded_time"] = format_shanghai_iso(exceeded_pts[0][0])
                comparison["last_exceeded_time"] = format_shanghai_iso(exceeded_pts[-1][0])
                comparison["last_exceeded_value"] = exceeded_pts[-1][1]

        projected_series.append(
            {
                "name": str(s.get("target") or s.get("alias") or s.get("metric_field") or "series")[:160],
                "dimensions": s.get("dimensions") if isinstance(s.get("dimensions"), dict) else {},
                "unit": series_unit,
                "interval_seconds": interval_seconds,
                "sample_count": len(valid_points),
                "missing_points": missing_points,
                "interior_missing_points": interior_missing,
                "boundary_missing_points": missing_points - interior_missing,
                "chart_points": _chart_points(interior),
                "peak": peak_val,
                "peak_time": format_shanghai_iso(peak_ts),
                "min": min_val,
                "min_time": format_shanghai_iso(min_ts),
                "latest": latest_val,
                "latest_time": format_shanghai_iso(latest_ts),
                "threshold_comparison": comparison,
                "points_downsampled": points_downsampled,
                "points": sampled_points,
            }
        )

    if not projected_series:
        return empty

    has_gaps = any(item["missing_points"] > 0 for item in projected_series)
    return {
        "status": "partial" if (truncated_series or has_gaps or upstream_partial) else "ok",
        "series_total": len(primary),
        "series_truncated": truncated_series or upstream_partial,
        "date_range": [
            format_shanghai_iso(raw_graph["date_range"][0]),
            format_shanghai_iso(raw_graph["date_range"][1]),
        ]
        if isinstance(raw_graph.get("date_range"), list) and len(raw_graph["date_range"]) == 2
        else None,
        "series": projected_series,
    }


def _graph_permissions(strategy_snapshot, bk_biz_id: int) -> list[tuple[str, dict[str, int]]]:
    """Only a complete strategy with known sources can authorize a server-rebuilt query."""
    if (
        not isinstance(strategy_snapshot, dict)
        or strategy_snapshot.get("is_partial")
        or strategy_snapshot.get("truncated")
    ):
        return []
    if "bk_biz_id" in strategy_snapshot and parse_strict_biz_id(strategy_snapshot["bk_biz_id"]) != bk_biz_id:
        return []
    items = strategy_snapshot.get("items")
    if not isinstance(items, list) or not items:
        return []
    permissions = []
    for item in items:
        if not isinstance(item, dict) or item.get("is_partial") or item.get("truncated"):
            return []
        configs = item.get("query_configs")
        if not isinstance(configs, list) or not configs:
            return []
        for config in configs:
            if not isinstance(config, dict) or config.get("is_partial") or config.get("truncated"):
                return []
            if "bk_biz_id" in config and parse_strict_biz_id(config["bk_biz_id"]) != bk_biz_id:
                return []
            source = config.get("data_source_label")
            kind = config.get("data_type_label")
            if source == "bk_log_search" and kind in ("log", "time_series"):
                index = config.get("index_set_id")
                if type(index) is not int or index <= 0:
                    return []
                permissions.append(("search_logs", {"bk_biz_id": bk_biz_id, "index_set_id": index}))
            elif source not in ("bk_monitor", "bk_data", "custom") or kind != "time_series":
                return []
            if kind == "time_series":
                permissions.append(("execute_range_query", {"bk_biz_id": bk_biz_id}))
    return permissions


def verify_query_alert(alert, actor, alert_id, bk_biz_id):
    tenant = getattr(alert, "bk_tenant_id", None)
    if (
        str(getattr(alert, "id", "")) != str(alert_id)
        or parse_strict_biz_id(getattr(getattr(alert, "event", None), "bk_biz_id", None)) != bk_biz_id
        or (tenant and tenant != actor.tenant_id)
        or (getattr(settings, "ENABLE_MULTI_TENANT_MODE", False) and not tenant)
    ):
        raise PermissionDenied()


class _UnknownGraphSource(Exception):
    pass


def authorize_graph_query(actor, bk_biz_id, alert_id, alert, params):
    """Check the actual strategy and final graph configuration. Retain all log scopes for replay."""
    from ai_whale.mcp.identity import authorize_observability_tool

    verify_query_alert(alert, actor, alert_id, bk_biz_id)
    if parse_strict_biz_id(params.get("bk_biz_id")) != bk_biz_id or params.get("include_trace") is not False:
        raise PermissionDenied()
    strategy = alert.strategy
    original = _graph_permissions(strategy, bk_biz_id)
    final = _graph_permissions({"items": [params]}, bk_biz_id)
    if not original or not final:
        raise _UnknownGraphSource()
    checked = set()
    for name, context in [*original, *final]:
        key = (name, context.get("index_set_id"))
        if key not in checked:
            authorize_observability_tool(actor, bk_biz_id, name, resource_context=context)
            checked.add(key)
    return sorted(index for _, index in checked if index is not None)


def read_authorized_alert_graph(
    *,
    session,
    alert_id: str,
    strategy_snapshot: dict[str, Any] | None = None,
    severity: int | None = None,
    interval_seconds: int | None = None,
    actor=None,
    bk_biz_id: int | None = None,
    start_time: int | None = None,
    end_time: int | None = None,
) -> dict[str, Any]:
    """Read the server-owned alert graph via real InlineObservabilitySession single-dict contract.

    Reuses the already-authorized `session` (which populated `_authorized_graph` during `get_alert_info`),
    or falls back to an explicitly authorized general alert graph query for non-custom alert types.
    """
    from ai_agent.services.observability_tools import (
        InlinePermissionDenied,
        _read_alert_graph,
    )
    from ai_whale.mcp.identity import AuthorizationUnavailable

    if actor is None or bk_biz_id is None:
        return {"status": "unsupported", "reason": "该告警未提供可核验的原图查询上下文", "series": []}
    checked_strategy = None
    upstream_partial = False
    query_window = None
    window_truncated = False

    def authorize_graph(alert, params):
        nonlocal checked_strategy
        authorize_graph_query(actor, bk_biz_id, alert_id, alert, params)
        checked_strategy = alert.strategy

    try:
        if getattr(session, "_authorized_graph", None):
            res = session.execute_tool(
                {"tool_name": "alert_graph_query", "tool_args": {"id": str(alert_id)}},
                graph_access_checker=authorize_graph,
            )
            raw_graph = res.get("data")
            upstream_partial = res.get("status") == "partial_result" or bool(res.get("truncated"))
        elif start_time and end_time and end_time > start_time:
            if end_time - start_time > _MAX_GRAPH_WINDOW_SECONDS:
                start_time = end_time - _MAX_GRAPH_WINDOW_SECONDS
                window_truncated = True
            query_window = {"start": int(start_time), "end": int(end_time)}
            raw_graph = _read_alert_graph(
                alert_id=str(alert_id),
                bk_biz_id=int(bk_biz_id),
                start_time=int(start_time),
                end_time=int(end_time),
                authorize_graph=authorize_graph,
            )
        else:
            raise _UnknownGraphSource()
        if checked_strategy is None:
            raise _UnknownGraphSource()
    except _UnknownGraphSource:
        return {"status": "unsupported", "reason": "缺少策略数据源上下文，无法安全核验原图权限", "series": []}
    except (PermissionDenied, InlinePermissionDenied):
        return {"status": "permission_denied", "reason": "缺少数据源查询权限，无法读取告警原图", "series": []}
    except AuthorizationUnavailable:
        return {"status": "unavailable", "reason": "权限服务暂不可用，无法读取告警原图", "series": []}
    except Exception as exc:
        logger.info("Whale alert graph query failed: error_type=%s", type(exc).__name__)
        return {"status": "unavailable", "reason": "原图指标查询暂不可用", "series": []}

    if isinstance(raw_graph, dict) and upstream_partial:
        raw_graph = {**raw_graph, "is_partial": True}
    result = project_alert_graph_result(
        raw_graph,
        strategy_snapshot=checked_strategy,
        severity=severity,
        interval_seconds=interval_seconds,
    )
    if query_window is not None:
        result.update(query_window=query_window, window_truncated=window_truncated)
        if window_truncated and result["status"] in {"ok", "empty"}:
            result["status"] = "partial"
    return result

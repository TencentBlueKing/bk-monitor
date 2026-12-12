"""从已授权的告警详情还原单指标查询，不执行上游返回的代码或任意表达式。"""

from datetime import datetime, timezone
import json
import re

_NAME = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]*")
_DEFAULT_TABLE = re.compile(r"[a-zA-Z0-9_]+\.__default__")
_TREND = re.compile(r"查看告警 ([0-9]{1,32}) 的指标趋势")


def trend_alert_id(question):
    if isinstance(question, str) and (match := _TREND.fullmatch(question.strip())):
        return match[1]
    return None


def _one(items):
    if isinstance(items, list) and len(items) == 1 and isinstance(items[0], dict):
        return items[0]
    return {}


def _name(value):
    return isinstance(value, str) and _NAME.fullmatch(value) and not value.startswith("__")


def alert_metric_query(alert, *, alert_id, bk_biz_id):
    """仅支持能完整保留分组、等值过滤和时间范围的自定义时序。其他情况继续走常规诊断。"""
    if not alert_id or bk_biz_id in (None, 0, -1, "0", "-1", ""):
        return None
    if (
        not isinstance(alert, dict)
        or alert.get("hide_graph")
        or alert.get("truncated")
        or alert.get("is_partial")
        or str(alert.get("id")) != str(alert_id)
        or str(alert.get("bk_biz_id")) != str(bk_biz_id)
    ):
        return None
    start, end = alert.get("begin_time"), alert.get("end_time")
    if type(start) is not int or type(end) is not int or not 0 < start < end or end - start > 86400:
        return None
    panel = alert.get("graph_panel")
    if not isinstance(panel, dict) or panel.get("type") != "graph":
        return None
    data = _one(panel.get("targets")).get("data")
    if (
        not isinstance(data, dict)
        or data.get("functions")
        or data.keys() - {"function", "expression", "functions", "query_configs"}
    ):
        return None
    # time_compare 只开启对照曲线，主曲线不参与计算。
    options = data.get("function") or {}
    if not isinstance(options, dict) or options.keys() - {"time_compare"}:
        return None
    query = _one(data.get("query_configs"))
    allowed = {"table", "bk_biz_id", "data_source_label", "data_type_label", "metrics", "interval", "where", "group_by"}
    empty_only = {
        "promql",
        "functions",
        "filter_dict",
        "extend_fields",
        "query_string",
        "data_label",
        "time_field",
        "custom_event_name",
        "index_set_id",
    }
    if (
        str(query.get("bk_biz_id")) != str(bk_biz_id)
        or query.get("data_source_label") != "custom"
        or query.get("data_type_label") != "time_series"
        or query.keys() - allowed - empty_only
        or any(query.get(k) for k in empty_only)
    ):
        return None
    table = query.get("table")
    metric = _one(query.get("metrics"))
    field, method = metric.get("field"), metric.get("method")
    interval = query.get("interval")
    if (
        not isinstance(table, str)
        or not _DEFAULT_TABLE.fullmatch(table)
        or not _name(field)
        or metric.keys() - {"field", "method", "alias"}
        or method not in ("SUM", "AVG", "MIN", "MAX")
        or data.get("expression") != "a"
        or metric.get("alias") != "a"
        or type(interval) is not int
        or not 1 <= interval <= 86400
        or (end - start) > 1500 * interval
    ):
        return None
    groups, conditions = query.get("group_by"), query.get("where")
    if (
        not isinstance(groups, list)
        or not all(_name(key) for key in groups)
        or not isinstance(conditions, list)
        or not conditions
    ):
        return None
    labels = {}
    for cond in conditions:
        if (
            not isinstance(cond, dict)
            or cond.keys() - {"key", "value", "method", "condition", "dimension_name"}
            or cond.get("method") != "eq"
            or cond.get("condition", "and") != "and"
        ):
            return None
        key, values = cond.get("key"), cond.get("value")
        if (
            not _name(key)
            or key in labels
            or not isinstance(values, list)
            or len(values) != 1
            or not isinstance(values[0], str)
            or not values[0].strip()
            # Grafana 会移除带全选占位符的过滤条件，不能把扩大范围后的曲线当作告警原图。
            or "__BKMONITOR_ALL__" in values[0]
            or "*" in values[0]
            or len(values[0]) > 512
        ):
            return None
        labels[key] = values[0]
    if len(set(groups)) != len(groups) or not set(groups).issubset(labels):
        return None
    selector = ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in labels.items())
    name = f"custom:{table.replace('.', ':')}:{field}"
    grouping = f" by ({', '.join(groups)})" if groups else ""
    promql = f"{method.lower()}{grouping} ({name}{{{selector}}})"
    from bkmonitor.utils.time_tools import time_interval_align

    try:
        # 上游按周期向下取整，且结束边界不含在结果内。将两端对齐到不早于原时间的
        # 首个采样时刻，使返回点恰好落在 [begin_time, end_time)，不漏掉最后一个未满周期的点。
        start = time_interval_align(start + interval - 1, interval)
        end = time_interval_align(end + interval - 1, interval)
        if not 0 < end - start <= 86400:
            return None
        window = {
            "start": datetime.fromtimestamp(start, timezone.utc).isoformat(),
            "end": datetime.fromtimestamp(end, timezone.utc).isoformat(),
        }
    except (ValueError, OverflowError, OSError):
        return None
    return {
        "tool_name": "execute_range_query",
        "tool_args": {"promql": promql, "step": f"{interval}s"},
        "time_range": window,
    }

"""从已授权的告警详情还原单指标查询，不执行上游返回的代码或任意表达式。"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import math
import re

from ai_agent.services.alert_questions import alert_question_key

_SHANGHAI_TZ = timezone(timedelta(hours=8))

_NAME = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]*")
_DEFAULT_TABLE = re.compile(r"[a-zA-Z0-9_]+\.__default__")
_TREND = re.compile(r"查看告警([0-9]{1,32})的指标趋势")
_THRESHOLD = re.compile(r"告警([0-9]{1,32})的峰值和触发阈值相差多少")


def trend_alert_id(question):
    if match := _TREND.fullmatch(alert_question_key(question)):
        return match[1]
    return None


def threshold_alert_id(question):
    if match := _THRESHOLD.fullmatch(alert_question_key(question)):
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
            "start": datetime.fromtimestamp(start, _SHANGHAI_TZ).isoformat(),
            "end": datetime.fromtimestamp(end, _SHANGHAI_TZ).isoformat(),
        }
    except (ValueError, OverflowError, OSError):
        return None
    return {
        "tool_name": "execute_range_query",
        "tool_args": {"promql": promql, "step": f"{interval}s"},
        "time_range": window,
    }


def graph_unit(series):
    """沿用原图单位，不自动缩放采样值，也不把自定义字符串当作 Markdown 输出。"""
    raw = series.get("unit")
    if not isinstance(raw, str) or not raw:
        return ""
    from core.errors.metric_meta import MetricUnitCategoryNotExist, MetricUnitIdInvalid
    from core.unit import load_unit

    try:
        unit = load_unit(raw)
    except (MetricUnitCategoryNotExist, MetricUnitIdInvalid):
        return ""
    if unit.gid == "percentunit":
        return "比值"
    if unit.gid == "none" or not re.fullmatch(r"[a-zA-Z0-9°µ%/²³]{1,20}", unit.suffix):
        return ""
    return unit.suffix


def threshold_comparison(series, peak, interval):
    """仅使用本次原图同一曲线的静态阈值线。原图已统一单位，但未提供触发方向和持续周期。"""
    line = _one(series.get("thresholds")).get("yAxis")
    if type(line) not in (int, float) or (type(line) is float and not math.isfinite(line)):
        return None
    diff = Decimal(str(peak)) - Decimal(str(line))
    if diff == 0:
        relation = "与阈值相等"
    else:
        relation = f"高出 {diff}" if diff > 0 else f"比阈值低 {abs(diff)}"
        if graph_unit(series) == "%":
            relation += " 个百分点"
    text = f"原图静态阈值为 {line}，峰值{relation}。"

    # 缺测、跳过一个周期或与阈值相等都会截断高于/低于阈值的一段。只计样本，不推算时长。
    counts = {"高于": 0, "等于": 0, "低于": 0}
    runs = dict.fromkeys(counts, 0)
    previous, last_stamp = None, None
    for value, stamp in series["datapoints"]:
        if value is None:
            previous = None
            continue
        kind = "高于" if value > line else "低于" if value < line else "等于"
        counts[kind] += 1
        if previous != kind or stamp - last_stamp != interval * 1000:
            runs[kind] += 1
        previous, last_stamp = kind, stamp
    parts = []
    for kind, count in counts.items():
        if count:
            segments = f"（分 {runs[kind]} 段）" if runs[kind] > 1 else ""
            parts.append(f"{count} 个{kind}阈值{segments}")
    return text + "有效采样中，" + "，".join(parts) + "。"

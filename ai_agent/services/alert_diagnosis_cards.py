"""Deterministic alert diagnosis projection and 0.1.3 card payload normalizers for AI Whale."""

import json
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from rest_framework.exceptions import PermissionDenied

from ai_agent.services.alert_timeline import alert_event_times, alert_timeline
from ai_agent.services.log_records import log_pattern
from ai_agent.services.manual_alert import ManualAlertSubmission
from ai_agent.services.generative_ui import MAX_CARDS_PER_TURN, normalize_bk_biz_id

logger = logging.getLogger("ai_whale")

ALERT_DIAGNOSIS_COMPONENTS = ("report", "conclusion", "dimension", "trace", "log", "event")
_REPORT_ORDER = ("conclusion", "dimension", "trace", "log", "event")
MAX_JSON_DECODE_LEN = 4096
_MAX_JSON_DECODE_DEPTH = 6
_DIMENSION_SEPARATOR = re.compile(r"\s*,\s*")
_TRACE_TEXT_BRACKET = re.compile(
    r"\[(?:(?:errno|winerror) -?\d+|trace|debug|info|warn(?:ing)?|error|fatal|critical|(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4})\]",
    re.IGNORECASE,
)
ROUTE_PARAMETER = re.compile(r"(?<=/)\{([A-Za-z_][A-Za-z0-9_.-]*)\}(?=/|[?,\s]|$)")
_TIMELINE_FIELDS = ("begin_time", "end_time", "first_anomaly_time", "create_time", "latest_time", "duration")
_ALERT_ID_RE = re.compile(r"^[0-9]{1,32}$")
_TARGET_LABELS = {
    "HOST": "主机",
    "SERVICE": "服务实例",
    "TOPO": "拓扑",
    "APM-SERVICE": "APM 服务",
    "K8S-POD": "Pod",
    "K8S-NODE": "Kubernetes 节点",
    "K8S-SERVICE": "Kubernetes 服务",
    "K8S-WORKLOAD": "Kubernetes 工作负载",
}

_SEVERITY_MAP = {
    "1": "fatal",
    "fatal": "fatal",
    "critical": "fatal",
    "2": "warning",
    "warning": "warning",
    "warn": "warning",
    "3": "remind",
    "remind": "remind",
    "info": "remind",
}
_STATUS_MAP = {
    "abnormal": "abnormal",
    "firing": "abnormal",
    "recovered": "recovered",
    "closed": "closed",
}
_UNSUPPORTED_STATUSES = {"recovering"}
_SHANGHAI_TZ = timezone(timedelta(hours=8))
_PLACEHOLDER_SERIES_RE = re.compile(r"^(?:_result_\d*|series_\d+)$", re.IGNORECASE)
_PROMQL_WRAPPERS = frozenset(
    {
        "sum",
        "avg",
        "min",
        "max",
        "count",
        "avg_over_time",
        "max_over_time",
        "min_over_time",
        "sum_over_time",
        "count_over_time",
        "rate",
        "irate",
        "increase",
        "delta",
        "idelta",
        "deriv",
        "changes",
        "resets",
        "abs",
        "ceil",
        "floor",
        "round",
    }
)
_PROMQL_LEADING_CALL_RE = re.compile(
    r"^(?P<func>[A-Za-z_][A-Za-z0-9_]*)\s*(?:(?P<mod>by|without)\s*\((?P<keys>[^()]*)\)\s*)?(?=\()"
)
_PROMQL_TRAILING_MOD_RE = re.compile(r"^\s*(?:(?P<mod>by|without)\s*\((?P<keys>[^()]*)\))?\s*$")
_PROMQL_RANGE_SUFFIX_RE = re.compile(r"\s*\[[0-9]+[smhdwy](?:[0-9]+[smhdwy])*\]\s*$")
_PROMQL_IDENT_RE = re.compile(r"^[A-Za-z_:][A-Za-z0-9_:]*$")
_PROMQL_LABEL_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PROMQL_MATCHER_RE = re.compile(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(=|!=|=~|!~)\s*"((?:[^"\\]|\\.)*)"\s*$')
_SAFE_UNIT_BAD_CHARS_RE = re.compile(r"[\r\n\t`<>\[\]()]")


class CardNormalizationError(ValueError):
    """Structured field-level validation error safe to return to the model for one retry."""

    def __init__(self, field_path: str, message: str):
        self.field_path = field_path
        super().__init__(f"{field_path}: {message}")


def _to_timestamp_ms(value: Any, *, field_path: str) -> int:
    if isinstance(value, bool):
        raise CardNormalizationError(field_path, "时间戳不能是布尔值")
    if isinstance(value, int | float):
        if not math.isfinite(value) or value <= 0:
            raise CardNormalizationError(field_path, "时间戳必须是正有限数值")
        num = float(value)
        return int(num * 1000) if num < 1e11 else int(num)
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", text):
            return _to_timestamp_ms(float(text), field_path=field_path)
        try:
            iso = text[:-1] + "+00:00" if text.endswith("Z") else text
            dt = datetime.fromisoformat(iso)
            return int(dt.timestamp() * 1000)
        except ValueError as error:
            raise CardNormalizationError(field_path, "无法解析时间格式，请传毫秒时间戳或 ISO 8601 时间") from error
    raise CardNormalizationError(field_path, "时间戳必须是数值或 ISO 8601 字符串")


def _normalize_kv_fields(raw_fields: Any, *, field_path: str) -> list[dict[str, str]]:
    if raw_fields is None:
        return []
    if isinstance(raw_fields, dict):
        return [{"key": str(k), "value": str(v)} for k, v in raw_fields.items() if str(k).strip()]
    if not isinstance(raw_fields, list):
        raise CardNormalizationError(field_path, "fields 必须是数组或键值对对象")
    normalized: list[dict[str, str]] = []
    for idx, item in enumerate(raw_fields):
        if not isinstance(item, dict):
            raise CardNormalizationError(f"{field_path}[{idx}]", "字段项必须是对象")
        key = item.get("key") if item.get("key") is not None else item.get("label")
        val = item.get("value")
        if key is None or str(key).strip() == "":
            raise CardNormalizationError(f"{field_path}[{idx}].key", "缺少字段名 key/label")
        normalized.append({"key": str(key).strip(), "value": "" if val is None else str(val)})
    return normalized


def _normalize_tokens(value: Any, *, field_path: str, max_chars: int = 2000) -> list[dict[str, str]]:
    if isinstance(value, str):
        text = value[:max_chars]
        return [{"text": text}]
    if isinstance(value, dict) and isinstance(value.get("tokens"), list):
        value = value["tokens"]
    if isinstance(value, list):
        tokens: list[dict[str, str]] = []
        for idx, item in enumerate(value):
            if isinstance(item, str):
                tokens.append({"text": item[:max_chars]})
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                token: dict[str, str] = {"text": item["text"][:max_chars]}
                if item.get("highlight") in ("value", "wildcard"):
                    token["highlight"] = item["highlight"]
                tokens.append(token)
            else:
                raise CardNormalizationError(f"{field_path}[{idx}]", "token 项必须是字符串或含 text 的对象")
        return tokens or [{"text": ""}]
    if isinstance(value, dict):
        parts = [f"{k}={v}" for k, v in value.items() if v is not None]
        return [{"text": " ".join(parts)[:max_chars]}]
    raise CardNormalizationError(field_path, "必须是字符串或 token 数组")


def _metric_point(point, path):
    if isinstance(point, list | tuple) and len(point) == 2:
        val, ts = point
    elif isinstance(point, dict):
        val = point.get("value")
        ts = point.get("time") if point.get("time") is not None else point.get("timestamp")
    else:
        raise CardNormalizationError(path, "采样点必须是 [值, 时间戳] 或 {value, time}")
    ts_ms = _to_timestamp_ms(ts, field_path=f"{path}[1]")
    if isinstance(val, bool) or not isinstance(val, int | float) or not math.isfinite(val):
        val = None
    return val, ts_ms


def alert_window_series(series, start, end):
    """原图按周期向下对齐。按采样时间取告警区间 [start, end)，图表和文字共用同一投影。"""
    projected = []
    excluded = 0
    for index, row in enumerate(series):
        path = f"series[{index}].datapoints"
        if not isinstance(row, dict) or not isinstance(row.get("datapoints"), list):
            raise CardNormalizationError(path, "无效的指标曲线")
        by_time = {}
        for point in row["datapoints"]:
            value, stamp = _metric_point(point, path)
            if not start * 1000 <= stamp < end * 1000:
                excluded += 1
                continue
            if stamp in by_time and by_time[stamp] != value:
                raise CardNormalizationError(path, "同一曲线的同一采样时间存在冲突")
            by_time[stamp] = value
        projected.append({**row, "datapoints": [[by_time[stamp], stamp] for stamp in sorted(by_time)]})
    return projected, excluded


def _normalize_datapoints_segments(
    raw_points: Any, *, field_path: str, interval: int | None = None
) -> tuple[list[list[list[float | int]]], int]:
    """Normalize datapoints into contiguous finite [value, ts_ms] segments without connecting across null gaps."""
    if not isinstance(raw_points, list):
        raise CardNormalizationError(field_path, "datapoints 必须是二维数组 [[数值, 时间戳], ...]")
    segments: list[list[list[float | int]]] = []
    current: list[list[float | int]] = []
    missing_count = 0
    previous = None
    step_ms = interval * 1000 if type(interval) is int and interval > 0 else None
    for idx, point in enumerate(raw_points):
        val, ts_ms = _metric_point(point, f"{field_path}[{idx}]")
        # 告警原图会将连续缺测压缩为一个空点。只统计已知周期、相邻时间戳间的完整空档。
        # 记录上一个时间戳（含空点），避免重复计数，也不在首尾外推。
        skipped = 0
        if step_ms and previous is not None and ts_ms - previous > step_ms:
            periods, remainder = divmod(ts_ms - previous, step_ms)
            if not remainder:
                skipped = periods - 1
        previous = ts_ms
        if val is None or skipped:
            missing_count += skipped + int(val is None)
            if current:
                segments.append(current)
                current = []
            if val is None:
                continue
        current.append([float(val) if isinstance(val, float) else int(val), ts_ms])

    if current:
        segments.append(current)
    return segments, missing_count


def summarize_metric_series(series: list, *, interval: int | None = None) -> list[dict]:
    """复用卡片的采样点口径。每条曲线独立统计，保留缺测，避免把末尾空值当成零。"""
    summaries = []
    for index, item in enumerate(series):
        if not isinstance(item, dict):
            summaries.append({"index": index, "invalid": True})
            continue
        summary = {k: item[k] for k in ("key", "target", "alias", "unit", "dimensions") if k in item}
        summary["index"] = index
        summaries.append(summary)
        try:
            segments, missing = _normalize_datapoints_segments(
                item.get("datapoints"), field_path="datapoints", interval=interval
            )
        except (OverflowError, OSError, ValueError):
            summary["invalid"] = True
            continue
        points = [point for segment in segments for point in segment]
        summary.update(valid_count=len(points), missing_count=missing)
        if points:
            summary["min"] = min(points, key=lambda point: point[0])
            summary["max"] = max(points, key=lambda point: point[0])
            summary["last_valid"] = max(points, key=lambda point: point[1])
    return summaries


def _format_display_number(val: Any) -> Any:
    """Format floating-point display values for card tooltips without mutating raw evidence statistics."""
    if isinstance(val, bool) or not isinstance(val, int | float):
        return val
    if isinstance(val, int):
        return val
    if not math.isfinite(val):
        return val
    if val == 0:
        return 0
    if val.is_integer() and abs(val) < 1e15:
        return int(val)
    rounded = round(val, 4) if abs(val) >= 1 else float(f"{val:.6g}")
    if not math.isfinite(rounded) or rounded == 0:
        return val
    if rounded.is_integer() and abs(rounded) < 1e15:
        return int(rounded)
    return rounded


def _resolve_metric_unit(raw_unit: Any, *, allow_plain_text: bool = False) -> str:
    """Resolve Grafana unit IDs (including percentunit -> 比值) or safe plain-text units."""
    if not isinstance(raw_unit, str):
        return ""
    text = raw_unit.strip()
    if not text or text.lower() in {"none", "short"}:
        return ""
    try:
        from core.errors.metric_meta import MetricUnitCategoryNotExist, MetricUnitIdInvalid
        from core.unit import load_unit
    except Exception:
        if text.lower() == "percentunit":
            return "比值"
        if allow_plain_text and len(text) <= 20 and not _SAFE_UNIT_BAD_CHARS_RE.search(text):
            return text
        return ""

    try:
        unit = load_unit(text)
    except (MetricUnitCategoryNotExist, MetricUnitIdInvalid):
        if allow_plain_text and len(text) <= 20 and not _SAFE_UNIT_BAD_CHARS_RE.search(text):
            return text
        return ""
    if unit.gid == "percentunit":
        return "比值"
    if unit.gid != "none":
        if re.fullmatch(r"[a-zA-Z0-9°µ%/²³]{1,20}", unit.suffix):
            return unit.suffix
        return ""
    if allow_plain_text and unit.suffix and len(unit.suffix) <= 20 and not _SAFE_UNIT_BAD_CHARS_RE.search(unit.suffix):
        return unit.suffix
    return ""


def _title_contains_unit(title: str, unit: str) -> bool:
    escaped = re.escape(unit)
    if re.search(rf"(?:[(（\[【]|单位[:：\s]*)\s*{escaped}\s*(?:[)）\]】]|$)", title, re.IGNORECASE):
        return True
    if not re.fullmatch(r"[A-Za-z0-9]+", unit):
        return unit in title
    return bool(re.search(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])", title))


def _append_unit_to_title(title: str, unit: str) -> str:
    clean_unit = str(unit or "").strip()
    if not clean_unit or _title_contains_unit(title, clean_unit):
        return title
    return f"{title} ({clean_unit})"


def _is_placeholder_series_name(value: Any) -> bool:
    if not isinstance(value, str):
        return True
    text = value.strip()
    return not text or bool(_PLACEHOLDER_SERIES_RE.fullmatch(text))


def _format_dimension_label(dims: dict[str, Any], *, max_pairs: int = 3) -> str:
    if not isinstance(dims, dict) or not dims:
        return ""
    filtered = [
        (str(k).strip(), str(v).strip())
        for k, v in dims.items()
        if str(k).strip() and not str(k).strip().startswith("__") and v is not None and str(v).strip()
    ]
    non_biz = [(k, v) for k, v in filtered if k != "bk_biz_id"]
    chosen = (non_biz or filtered)[:max_pairs]
    if not chosen:
        return ""
    text = ", ".join(f"{k}={v}" for k, v in chosen)
    return text[:80]


def _split_quoted_csv(text: str) -> list[str] | None:
    parts: list[str] = []
    buf: list[str] = []
    in_quote = False
    escaped = False
    for ch in text:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if in_quote:
            if ch == "\\":
                escaped = True
            elif ch == '"':
                in_quote = False
            buf.append(ch)
            continue
        if ch == '"':
            in_quote = True
            buf.append(ch)
        elif ch == ",":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if in_quote or escaped:
        return None
    parts.append("".join(buf))
    return parts


def _unwrap_simple_promql_call(expr: str) -> tuple[str, str, list[str]] | None:
    text = expr.strip()
    match = _PROMQL_LEADING_CALL_RE.match(text)
    if not match:
        return None
    func = match.group("func").lower()
    if func not in _PROMQL_WRAPPERS:
        return None
    open_idx = match.end()
    if open_idx >= len(text) or text[open_idx] != "(":
        return None
    depth = 0
    in_quote = False
    escaped = False
    close_idx = -1
    has_top_comma = False
    for idx in range(open_idx, len(text)):
        ch = text[idx]
        if escaped:
            escaped = False
            continue
        if in_quote:
            if ch == "\\":
                escaped = True
            elif ch == '"':
                in_quote = False
            continue
        if ch == '"':
            in_quote = True
        elif ch in "({":
            depth += 1
        elif ch in ")}":
            depth -= 1
            if depth == 0:
                if ch != ")":
                    return None
                close_idx = idx
                break
        elif ch == "," and depth == 1:
            has_top_comma = True
    if close_idx < 0 or has_top_comma:
        return None
    trailing = _PROMQL_TRAILING_MOD_RE.match(text[close_idx + 1 :])
    if not trailing:
        return None
    if match.group("mod") == "without" or trailing.group("mod") == "without":
        return None
    keys_raw = (
        match.group("keys")
        if match.group("mod") == "by"
        else (trailing.group("keys") if trailing.group("mod") == "by" else "")
    )
    group_by = [k.strip() for k in keys_raw.split(",") if k.strip()] if keys_raw else []
    if any(not _PROMQL_LABEL_KEY_RE.fullmatch(k) for k in group_by):
        return None
    return func, text[open_idx + 1 : close_idx].strip(), group_by


def _display_metric_name(raw_name: str) -> str:
    clean = str(raw_name or "").strip()
    if not clean:
        return ""
    if ":" not in clean:
        return clean[:80]
    parts = [p for p in clean.split(":") if p]
    if not parts:
        return ""
    if len(parts) >= 2 and parts[-2] not in {"__default__", "custom", "bkmonitor"} and not parts[-2][0].isdigit():
        return f"{parts[-2]}:{parts[-1]}"[:80]
    return parts[-1][:80]


def _extract_simple_promql_context(promql: Any) -> dict[str, Any] | None:
    """Strictly parse simple single-selector exact-equality PromQL for safe legend/dimension recovery."""
    if not isinstance(promql, str):
        return None
    expr = promql.strip()
    if not expr or len(expr) > 1000:
        return None
    outer_agg = ""
    group_by: list[str] = []
    for _ in range(4):
        unwrapped = _unwrap_simple_promql_call(expr)
        if not unwrapped:
            break
        func, inner, by_keys = unwrapped
        if not outer_agg:
            outer_agg = func
        if by_keys and not group_by:
            group_by = by_keys
        expr = inner
    expr = _PROMQL_RANGE_SUFFIX_RE.sub("", expr).strip()
    if not expr:
        return None

    raw_metric = ""
    exact_labels: dict[str, str] = {}
    brace_idx = expr.find("{")
    if brace_idx >= 0:
        if not expr.endswith("}"):
            return None
        prefix = expr[:brace_idx].strip()
        if prefix and not _PROMQL_IDENT_RE.fullmatch(prefix):
            return None
        raw_metric = prefix
        body = expr[brace_idx + 1 : -1].strip()
        if body:
            parts = _split_quoted_csv(body)
            if parts is None:
                return None
            for part in parts:
                if not part.strip():
                    continue
                matcher = _PROMQL_MATCHER_RE.match(part)
                if not matcher or matcher.group(2) != "=":
                    return None
                key = matcher.group(1)
                val = re.sub(r'\\(["\\])', r"\1", matcher.group(3))
                if not val.strip() or "*" in val or "__BKMONITOR_ALL__" in val:
                    return None
                if key == "__name__":
                    if raw_metric and raw_metric != val:
                        return None
                    raw_metric = val
                    continue
                if key in exact_labels and exact_labels[key] != val:
                    return None
                exact_labels[key] = val
    else:
        if not _PROMQL_IDENT_RE.fullmatch(expr):
            return None
        raw_metric = expr

    if not raw_metric and not exact_labels:
        return None
    return {
        "metric_name": _display_metric_name(raw_metric),
        "full_metric_name": raw_metric,
        "agg": outer_agg,
        "labels": exact_labels,
        "group_by": group_by,
    }


def _format_time_window_label(time_window: Any) -> str:
    if not isinstance(time_window, dict):
        return ""
    raw_start = time_window.get("start_local") or time_window.get("start_utc") or time_window.get("start")
    raw_end = time_window.get("end_local") or time_window.get("end_utc") or time_window.get("end")
    if not isinstance(raw_start, str) or not isinstance(raw_end, str):
        return ""
    try:
        s_iso = raw_start.strip()
        e_iso = raw_end.strip()
        s_dt = datetime.fromisoformat(s_iso[:-1] + "+00:00" if s_iso.endswith("Z") else s_iso)
        e_dt = datetime.fromisoformat(e_iso[:-1] + "+00:00" if e_iso.endswith("Z") else e_iso)
        if s_dt.tzinfo is not None:
            s_dt = s_dt.astimezone(_SHANGHAI_TZ)
        if e_dt.tzinfo is not None:
            e_dt = e_dt.astimezone(_SHANGHAI_TZ)
    except (ValueError, OverflowError):
        return ""
    if s_dt.date() == e_dt.date():
        return f"{s_dt:%m-%d %H:%M}~{e_dt:%H:%M}"
    return f"{s_dt:%m-%d %H:%M}~{e_dt:%m-%d %H:%M}"


def _normalize_dimensions_list(dimensions: Any) -> list[dict[str, str]]:
    norm_dims: list[dict[str, str]] = []
    if isinstance(dimensions, dict):
        for k, v in dimensions.items():
            if str(k).strip():
                norm_dims.append({"key": str(k).strip(), "alias": str(k).strip(), "value": str(v)})
    elif isinstance(dimensions, list):
        for idx, item in enumerate(dimensions):
            if not isinstance(item, dict):
                raise CardNormalizationError(f"dimensions[{idx}]", "维度项必须是对象")
            key = str(item.get("key") or "").strip()
            if not key:
                raise CardNormalizationError(f"dimensions[{idx}].key", "维度缺少 key")
            norm_dims.append(
                {
                    "key": key,
                    "alias": str(item.get("alias") or key).strip(),
                    "value": "" if item.get("value") is None else str(item.get("value")),
                }
            )
    return norm_dims


def _common_series_dimensions(series: list[dict]) -> list[dict[str, str]]:
    if not series or not all(isinstance(row, dict) and isinstance(row.get("dimensions"), dict) for row in series):
        return []
    result: list[dict[str, str]] = []
    for key, value in series[0]["dimensions"].items():
        if str(key).strip() and all(key in row["dimensions"] and row["dimensions"][key] == value for row in series):
            result.append({"key": str(key).strip(), "alias": str(key).strip(), "value": str(value)})
    return result


def _card_text_content(value: Any) -> str:
    """Extract trimmed text content from a plain string or a schema-valid formatted text object."""
    if isinstance(value, dict):
        value = value.get("content")
    return value.strip() if isinstance(value, str) else ""


def _markdown_text_value(value: Any) -> dict[str, str] | None:
    """Wrap non-empty text as {"content": ..., "format": "markdown"} without double-wrapping or leaking actions."""
    if isinstance(value, dict):
        if not set(value.keys()) <= {"content", "format"}:
            return None
        content = value.get("content")
        if not isinstance(content, str) or not content.strip():
            return None
        fmt = value.get("format")
        if fmt is not None and (not isinstance(fmt, str) or fmt not in {"json", "markdown", "text"}):
            return None
        return {"content": content.strip(), "format": fmt or "markdown"}
    if not isinstance(value, str):
        return None
    clean = value.strip()
    return {"content": clean, "format": "markdown"} if clean else None


def normalize_alert_conclusion_data(
    *,
    assessment: str,
    impact: str = "",
    suggestions: list[str] | None = None,
    extra_fields: list[dict] | None = None,
    variant: str = "unlinked",
    source_label: str = "",
) -> dict:
    """Build 0.1.3-valid alert.conclusion data without fabricating executed treatmentPlans."""
    text = str(assessment or "").strip()
    if not text:
        raise CardNormalizationError("assessment", "必须提供当前告警判断/结论文本")
    resolved_variant = variant if variant in ("linked", "unlinked") else "unlinked"
    fields: list[dict[str, Any]] = [
        {"label": "当前判断：", "value": {"content": text, "format": "markdown"}, "panel": "summary"},
    ]
    if str(impact or "").strip():
        fields.append(
            {"label": "影响范围：", "value": {"content": str(impact).strip(), "format": "markdown"}, "panel": "impact"}
        )
    if suggestions:
        if not isinstance(suggestions, list):
            raise CardNormalizationError("suggestions", "suggestions 必须是字符串数组")
        cleaned = [str(item).strip() for item in suggestions if str(item or "").strip()]
        if cleaned:
            joined = "\n".join(f"{idx}. {line}" for idx, line in enumerate(cleaned, start=1))
            fields.append(
                {"label": "处理建议：", "value": {"content": joined, "format": "markdown"}, "panel": "suggestion"}
            )
    if source_label:
        fields.append({"label": "结论来源：", "value": str(source_label).strip()})
    for idx, item in enumerate(extra_fields or []):
        if not isinstance(item, dict):
            raise CardNormalizationError(f"extra_fields[{idx}]", "附加字段必须是对象")
        label = str(item.get("label") or item.get("key") or "").strip()
        raw_val = item.get("value")
        value = _card_text_content(raw_val) if isinstance(raw_val, dict) else str(raw_val or "").strip()
        if label and value:
            fields.append(
                {
                    "label": label if label.endswith(("：", ":")) else f"{label}：",
                    "value": {"content": value, "format": "markdown"},
                }
            )
    return {"variant": resolved_variant, "fields": fields}


def normalize_metric_series_data(
    *,
    title: str,
    series: list[dict],
    unit: str = "",
    dimensions: Any = None,
    window_label: str = "",
    interval: int | None = None,
    reference_ids: list[str] | None = None,
    promql_context: dict[str, Any] | None = None,
) -> tuple[dict, dict]:
    """Build 0.1.3-valid alert.metric_series data; preserves null gaps by segmenting instead of faking zeros."""
    clean_title = str(title or "").strip()
    if not clean_title:
        raise CardNormalizationError("title", "指标卡片缺少标题 title")
    if not isinstance(series, list) or not series:
        raise CardNormalizationError("series", "series 必须为非空曲线数组")

    resolved_unit = _resolve_metric_unit(unit, allow_plain_text=True)
    if resolved_unit:
        clean_title = _append_unit_to_title(clean_title, resolved_unit)
    if window_label and window_label not in clean_title:
        clean_title = f"{clean_title} [{window_label}]"

    norm_dims = _normalize_dimensions_list(dimensions)

    # 曲线各自的实例不能作为全图过滤条件，只提取所有曲线相同的维度。
    if not norm_dims:
        norm_dims = _common_series_dimensions(series)

    prepared: list[tuple[str, str, dict[str, Any], list[list[list[float | int]]], str]] = []
    total_missing = 0
    for idx, item in enumerate(series):
        if not isinstance(item, dict):
            raise CardNormalizationError(f"series[{idx}]", "曲线项必须是对象")
        raw_alias = item.get("alias")
        raw_target = item.get("target")
        raw_key = item.get("key")
        row_dims = item.get("dimensions") if isinstance(item.get("dimensions"), dict) else {}

        base_alias = ""
        for candidate in (raw_alias, raw_target):
            if not _is_placeholder_series_name(candidate):
                base_alias = str(candidate).strip()
                break
        if not base_alias and row_dims:
            base_alias = _format_dimension_label(row_dims)
        if not base_alias and not _is_placeholder_series_name(raw_key):
            base_alias = str(raw_key).strip()
        if not base_alias and len(series) == 1:
            if isinstance(promql_context, dict) and not promql_context.get("group_by") and promql_context.get("labels"):
                base_alias = _format_dimension_label(promql_context["labels"])
            if not base_alias and norm_dims:
                dim_map = {d["key"]: d["value"] for d in norm_dims if d.get("key") and d.get("value")}
                base_alias = _format_dimension_label(dim_map)
            if not base_alias and isinstance(promql_context, dict) and promql_context.get("metric_name"):
                base_alias = str(promql_context["metric_name"]).strip()
        if not base_alias:
            base_alias = f"查询结果 {idx + 1}"

        base_key = ""
        for candidate in (raw_key, raw_target, raw_alias):
            if not _is_placeholder_series_name(candidate):
                base_key = str(candidate).strip()
                break
        if not base_key:
            base_key = f"series_{idx + 1}"

        segments, missing = _normalize_datapoints_segments(
            item.get("datapoints"), field_path=f"series[{idx}].datapoints", interval=interval
        )
        total_missing += missing
        if not segments:
            continue
        color = item.get("color").strip() if isinstance(item.get("color"), str) and item["color"].strip() else ""
        prepared.append((base_key, base_alias, row_dims, segments, color))

    if not prepared:
        raise CardNormalizationError("series", "所提供曲线全为空值/缺测，暂无可绘制的有效采样点，请改用文字说明")

    alias_totals: dict[str, int] = {}
    for _, base_alias, _, _, _ in prepared:
        alias_totals[base_alias] = alias_totals.get(base_alias, 0) + 1
    alias_seen: dict[str, int] = {}
    used_keys: set[str] = set()
    used_segment_keys: set[str] = set()
    norm_series: list[dict[str, Any]] = []
    total_points = 0
    for base_key, base_alias, row_dims, segments, color in prepared:
        resolved_alias = base_alias
        if alias_totals.get(base_alias, 0) > 1:
            alias_seen[base_alias] = alias_seen.get(base_alias, 0) + 1
            dim_suffix = _format_dimension_label(row_dims)
            if dim_suffix and dim_suffix != base_alias:
                resolved_alias = f"{base_alias} ({dim_suffix})"
            else:
                resolved_alias = f"{base_alias} ({alias_seen[base_alias]})"

        unique_base_key = base_key
        key_suffix = 2
        while unique_base_key in used_keys:
            unique_base_key = f"{base_key}_{key_suffix}"
            key_suffix += 1
        used_keys.add(unique_base_key)

        for seg_idx, seg_points in enumerate(segments):
            total_points += len(seg_points)
            display_points = [[_format_display_number(val), ts] for val, ts in seg_points]
            raw_seg_key = unique_base_key if len(segments) == 1 else f"{unique_base_key}_seg{seg_idx + 1}"
            seg_key = raw_seg_key
            seg_dup = 2
            while seg_key in used_segment_keys:
                seg_key = f"{raw_seg_key}_{seg_dup}"
                seg_dup += 1
            used_segment_keys.add(seg_key)
            seg_entry: dict[str, Any] = {
                "key": seg_key,
                "alias": resolved_alias if len(segments) == 1 else f"{resolved_alias} (段{seg_idx + 1})",
                "datapoints": display_points,
            }
            if color:
                seg_entry["color"] = color
            norm_series.append(seg_entry)

    if total_missing > 0 and "含缺测" not in clean_title:
        clean_title = f"{clean_title}（含 {total_missing} 个缺测点）"

    data: dict[str, Any] = {
        "result": {
            "title": clean_title,
            "dimensions": norm_dims,
            "series": norm_series,
        }
    }
    if reference_ids:
        data["referenceIds"] = [str(r) for r in reference_ids if str(r).strip()]
    meta = {"series_count": len(norm_series), "point_count": total_points, "missing_count": total_missing}
    return data, meta


def normalize_alert_list_data(*, alerts: list[dict], reference_ids: list[str] | None = None) -> tuple[dict, dict]:
    """Build 0.1.3-valid alert.alert_list data with strict severity/status mapping."""
    if not isinstance(alerts, list) or not alerts:
        raise CardNormalizationError("alerts", "alerts 必须为非空告警数组")
    norm_alerts: list[dict[str, Any]] = []
    for idx, item in enumerate(alerts):
        if not isinstance(item, dict):
            raise CardNormalizationError(f"alerts[{idx}]", "告警项必须是对象")
        aid = str(item.get("id") or "").strip()
        title = str(item.get("title") or item.get("alert_name") or "").strip()
        if not aid:
            raise CardNormalizationError(f"alerts[{idx}].id", "缺少告警 ID")
        if not title:
            raise CardNormalizationError(f"alerts[{idx}].title", "缺少告警标题")
        raw_sev = str(item.get("severity") or "").strip().lower()
        severity = _SEVERITY_MAP.get(raw_sev)
        if not severity:
            raise CardNormalizationError(f"alerts[{idx}].severity", "severity 必须是 fatal/warning/remind 或 1/2/3")
        raw_status = str(item.get("status") or "").strip().lower()
        if raw_status in _UNSUPPORTED_STATUSES:
            raise CardNormalizationError(
                f"alerts[{idx}].status",
                "当前卡片契约不支持 RECOVERING 状态，请不要强行写成 recovered，改用文字如实说明恢复中状态",
            )
        status = _STATUS_MAP.get(raw_status)
        if not status:
            raise CardNormalizationError(f"alerts[{idx}].status", "status 必须是 abnormal/recovered/closed")
        raw_begin = item.get("begin_time") if item.get("begin_time") is not None else item.get("beginTime")
        begin_ms = _to_timestamp_ms(raw_begin, field_path=f"alerts[{idx}].begin_time")
        entry: dict[str, Any] = {
            "id": aid,
            "title": title,
            "severity": severity,
            "status": status,
            "beginTime": begin_ms,
            "fields": _normalize_kv_fields(item.get("fields"), field_path=f"alerts[{idx}].fields"),
        }
        notify_text = item.get("notify_text") if item.get("notify_text") is not None else item.get("notifyText")
        if isinstance(notify_text, str) and notify_text.strip():
            entry["notifyText"] = notify_text.strip()
        norm_alerts.append(entry)

    data: dict[str, Any] = {"result": {"alerts": norm_alerts}}
    if reference_ids:
        data["referenceIds"] = [str(r) for r in reference_ids if str(r).strip()]
    return data, {"alert_count": len(norm_alerts)}


def _log_sample(row):
    # 优先呈现可用于定位的字段，避免索引元信息挤掉正文。保留已有 token 的高亮。
    if not isinstance(row, dict) or "tokens" in row:
        return row
    message = next((row.get(k) for k in ("body", "log", "message") if row.get(k)), None)
    if not isinstance(message, str):
        return row
    fields = ("dtEventTimeStamp", "timestamp", "resource.service.name", "service_name", "severity_text", "level")
    header = " · ".join(str(row[k]) for k in fields if row.get(k))
    return f"{header}\n{message}" if header else message


def normalize_log_records_data(
    *,
    match_count: Any,
    pattern: Any,
    samples: list[Any],
    sample_count: int = 5,
    series: list[dict] | None = None,
    reference_ids: list[str] | None = None,
) -> tuple[dict, dict]:
    """Build 0.1.3-valid alert.log_records data; never fabricates total count from sample length."""
    if isinstance(match_count, bool) or not isinstance(match_count, int | float) or not math.isfinite(match_count):
        raise CardNormalizationError("match_count", "必须提供真实查询得到的命中总数 match_count（严禁用样本条数替代）")
    if match_count < 0:
        raise CardNormalizationError("match_count", "match_count 不能为负数")
    if not isinstance(samples, list):
        raise CardNormalizationError("samples", "samples 必须是日志样本数组")

    norm_pattern = _normalize_tokens(pattern or "未提供日志模式", field_path="pattern")
    if type(sample_count) is not int or not 1 <= sample_count <= 50:
        raise CardNormalizationError("sample_count", "展示样本数必须为 1 到 50 的整数")
    norm_samples = [
        _normalize_tokens(_log_sample(sample), field_path=f"samples[{idx}]")
        for idx, sample in enumerate(samples[:sample_count])
    ]

    norm_series: list[dict[str, Any]] = []
    for idx, item in enumerate(series or []):
        if not isinstance(item, dict):
            raise CardNormalizationError(f"series[{idx}]", "日志趋势项必须是对象")
        key = str(item.get("key") or item.get("target") or f"log_series_{idx + 1}").strip()
        segments, _ = _normalize_datapoints_segments(item.get("datapoints"), field_path=f"series[{idx}].datapoints")
        for seg_idx, seg_points in enumerate(segments):
            entry: dict[str, Any] = {
                "key": key if len(segments) == 1 else f"{key}_seg{seg_idx + 1}",
                "datapoints": seg_points,
            }
            if isinstance(item.get("color"), str) and item["color"].strip():
                entry["color"] = item["color"].strip()
            norm_series.append(entry)

    data: dict[str, Any] = {
        "result": {
            "matchCount": int(match_count) if float(match_count).is_integer() else float(match_count),
            "pattern": norm_pattern,
            "samples": norm_samples,
            "series": norm_series,
        }
    }
    if reference_ids:
        data["referenceIds"] = [str(r) for r in reference_ids if str(r).strip()]
    return data, {"match_count": data["result"]["matchCount"], "sample_count": len(norm_samples)}


def _unwrap_event_cell(cell: Any, *, prefer_alias: bool = True) -> Any:
    if isinstance(cell, dict):
        primary, secondary = ("alias", "value") if prefer_alias else ("value", "alias")
        val = cell.get(primary)
        return val if val not in (None, "") else cell.get(secondary)
    return cell


def _project_search_event_log_items(rows: list[Any], *, limit: int = 20) -> list[dict[str, Any]]:
    """Project nested EventLogsResource rows into normalize_event_records_data inputs."""
    projected: list[dict[str, Any]] = []
    for idx, row in enumerate(rows[: max(1, limit)]):
        if not isinstance(row, dict):
            raise CardNormalizationError(f"items[{idx}]", "事件项必须是对象")
        if (
            all(k in row for k in ("event_name", "time"))
            and not isinstance(row.get("time"), dict)
            and not isinstance(row.get("event_name"), dict)
            and (
                "source_type" in row
                or "source_alias" in row
                or (isinstance(row.get("source"), dict) and "type" in row["source"])
            )
        ):
            projected.append(row)
            continue
        meta = row.get("_meta") if isinstance(row.get("_meta"), dict) else {}
        origin = row.get("origin_data") if isinstance(row.get("origin_data"), dict) else {}
        eid = str(row.get("id") or meta.get("__doc_id") or f"evt-{idx + 1}").strip() or f"evt-{idx + 1}"
        raw_name = _unwrap_event_cell(
            row.get("event_name") if row.get("event_name") is not None else row.get("eventName"),
            prefer_alias=True,
        )
        event_name = str(raw_name or "").strip()
        raw_time = _unwrap_event_cell(row.get("time"), prefer_alias=False)
        if raw_time in (None, "", 0):
            raw_time = meta.get("_time_") or origin.get("time")
        src = row.get("source")
        if isinstance(src, dict):
            raw_src_type = src.get("type") if src.get("type") not in (None, "") else src.get("value")
            src_type = str(raw_src_type or meta.get("__source") or "DEFAULT").strip()
            raw_alias = str(src.get("alias") or "").strip()
            src_alias = raw_alias if raw_alias and raw_alias != "/" else src_type
        else:
            src_alias = str(
                row.get("source_alias") or row.get("source_type") or meta.get("__source") or "DEFAULT"
            ).strip()
            src_type = str(row.get("source_type") or meta.get("__source") or src_alias).strip()

        if "fields" in row:
            fields: Any = row.get("fields")
        else:
            kv_fields: list[dict[str, str]] = []
            level_val = str(_unwrap_event_cell(row.get("type"), prefer_alias=True) or "").strip()
            if level_val and level_val != "Default":
                kv_fields.append({"key": "事件等级", "value": level_val[:100]})
            target_val = str(_unwrap_event_cell(row.get("target"), prefer_alias=True) or "").strip()
            if target_val:
                kv_fields.append({"key": "目标", "value": target_val[:300]})
            content_val = str(_unwrap_event_cell(row.get("event.content"), prefer_alias=True) or "").strip()
            if content_val:
                kv_fields.append({"key": "事件内容", "value": content_val[:500]})
            fields = kv_fields

        projected.append(
            {
                "id": eid,
                "event_name": event_name,
                "time": raw_time,
                "source": {"alias": src_alias, "type": src_type},
                "fields": fields,
            }
        )
    return projected


def normalize_event_records_data(
    *,
    total: Any,
    items: list[dict],
    reference_ids: list[str] | None = None,
) -> tuple[dict, dict]:
    """Build 0.1.4-valid alert.event_records data with real total and explicit source semantics."""
    if isinstance(total, bool) or not isinstance(total, int | float) or not math.isfinite(total) or total < 0:
        raise CardNormalizationError("total", "必须提供真实查询得到的事件总数 total（截断时勿用当前页条数冒充）")
    if not isinstance(items, list) or not items:
        raise CardNormalizationError("items", "items 必须为非空事件数组")

    norm_items: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise CardNormalizationError(f"items[{idx}]", "事件项必须是对象")
        eid = str(item.get("id") or f"evt-{idx + 1}").strip()
        event_name = str(
            _unwrap_event_cell(
                item.get("event_name") if item.get("event_name") is not None else item.get("eventName"),
                prefer_alias=True,
            )
            or ""
        ).strip()
        if not event_name:
            raise CardNormalizationError(f"items[{idx}].event_name", "缺少事件名称 event_name")
        time_ms = _to_timestamp_ms(
            _unwrap_event_cell(item.get("time"), prefer_alias=False), field_path=f"items[{idx}].time"
        )
        src = item.get("source")
        if isinstance(src, dict):
            raw_src_type = src.get("type") if src.get("type") not in (None, "") else src.get("value")
            src_alias = str(src.get("alias") or raw_src_type or "").strip()
            src_type = str(raw_src_type or src_alias).strip()
        else:
            src_alias = str(item.get("source_alias") or item.get("source_type") or "").strip()
            src_type = str(item.get("source_type") or src_alias).strip()
        if not src_alias or not src_type:
            raise CardNormalizationError(f"items[{idx}].source", "缺少事件来源 source_alias / source_type")
        norm_items.append(
            {
                "id": eid,
                "eventName": event_name,
                "time": time_ms,
                "source": {"alias": src_alias, "type": src_type},
                "fields": _normalize_kv_fields(item.get("fields"), field_path=f"items[{idx}].fields"),
            }
        )

    data: dict[str, Any] = {
        "result": {
            "total": int(total) if float(total).is_integer() else float(total),
            "items": norm_items,
        }
    }
    if reference_ids:
        data["referenceIds"] = [str(r) for r in reference_ids if str(r).strip()]
    return data, {"total": data["result"]["total"], "shown_count": len(norm_items)}


def extract_observability_from_evidence(
    card_type: str,
    evidence_entry: dict,
    *,
    title: str = "",
    series_keys=None,
    sample_count: int = 5,
    unit: str = "",
    dimensions: Any = None,
    window_label: str = "",
):
    """Extract normalized card inputs from a verified TurnEvidenceStore entry."""
    raw = evidence_entry.get("data")
    if isinstance(raw, dict) and isinstance(raw.get("data"), dict):
        payload = raw["data"]
    elif isinstance(raw, dict) and isinstance(raw.get("result"), dict):
        payload = raw["result"]
    elif isinstance(raw, dict):
        payload = raw
    else:
        raise CardNormalizationError("result_ref", "引用的查询结果不是结构化对象，请补充显式字段或改用文字回答")

    if card_type == "metric_series":
        series = payload.get("series")
        if not isinstance(series, list) or not series:
            raise CardNormalizationError("result_ref", "引用的结果中未找到非空 series 时序数据")
        if series_keys:
            wanted = {str(k) for k in series_keys}
            series = [
                s
                for s in series
                if isinstance(s, dict)
                and (
                    str(s.get("key") or "") in wanted
                    or str(s.get("target") or "") in wanted
                    or str(s.get("alias") or "") in wanted
                )
            ]
            if not series:
                raise CardNormalizationError("series_keys", "指定的 series_keys 在引用结果中不存在")

        arguments = evidence_entry.get("arguments") if isinstance(evidence_entry.get("arguments"), dict) else {}
        promql_context = _extract_simple_promql_context(arguments.get("promql"))

        # Evidence-first unit resolution: series-level units take precedence over wrapper payload;
        # explicit unitless markers (none/short) block fallback to model-supplied units.
        series_units: set[str] = set()
        series_unitless = False
        for row in series:
            if not isinstance(row, dict):
                continue
            raw_row_unit = row.get("unit")
            if isinstance(raw_row_unit, str) and raw_row_unit.strip():
                if row_unit := _resolve_metric_unit(raw_row_unit, allow_plain_text=True):
                    series_units.add(row_unit)
                elif raw_row_unit.strip().lower() in {"none", "short"}:
                    series_unitless = True
        if series_units:
            resolved_unit = next(iter(series_units)) if len(series_units) == 1 and not series_unitless else ""
        elif series_unitless:
            resolved_unit = ""
        else:
            raw_payload_unit = payload.get("unit")
            if isinstance(raw_payload_unit, str) and raw_payload_unit.strip():
                if payload_unit := _resolve_metric_unit(raw_payload_unit, allow_plain_text=True):
                    resolved_unit = payload_unit
                elif raw_payload_unit.strip().lower() in {"none", "short"}:
                    resolved_unit = ""
                else:
                    resolved_unit = _resolve_metric_unit(unit, allow_plain_text=True)
            else:
                resolved_unit = _resolve_metric_unit(unit, allow_plain_text=True)

        # Evidence-first dimensions: payload -> common series dimensions -> exact ungrouped simple PromQL filters.
        payload_dims = _normalize_dimensions_list(payload.get("dimensions"))
        common_dims = _common_series_dimensions(series)
        promql_dims: list[dict[str, str]] = []
        if promql_context and not promql_context.get("group_by") and promql_context.get("labels"):
            labels = promql_context["labels"]
            non_biz = [(k, v) for k, v in labels.items() if k != "bk_biz_id"]
            for k, v in non_biz or list(labels.items()):
                promql_dims.append({"key": k, "alias": k, "value": v})
        verified_pairs = {(d["key"], d["value"]) for d in (*payload_dims, *common_dims, *promql_dims) if d.get("key")}
        evidence_dims = payload_dims or common_dims or promql_dims
        resolved_dims = evidence_dims
        if dimensions is not None:
            caller_dims = _normalize_dimensions_list(dimensions)
            verified_caller_dims = [d for d in caller_dims if (d["key"], d["value"]) in verified_pairs]
            if verified_caller_dims:
                resolved_dims = verified_caller_dims

        resolved_window = (
            _format_time_window_label(evidence_entry.get("time_window")) or str(window_label or "").strip()
        )
        fallback_title = (
            str(payload.get("title") or payload.get("metric_name") or "").strip()
            or (promql_context.get("metric_name") if promql_context else "")
            or "指标趋势"
        )
        return normalize_metric_series_data(
            title=title or fallback_title,
            unit=resolved_unit,
            dimensions=resolved_dims,
            window_label=resolved_window,
            series=series,
            interval=payload.get("interval") if evidence_entry.get("tool_name") == "alert_graph_query" else None,
            reference_ids=[evidence_entry["ref_id"]],
            promql_context=promql_context,
        )

    if card_type == "alert_list":
        alerts = payload.get("alerts")
        if not isinstance(alerts, list) or not alerts:
            raise CardNormalizationError("result_ref", "引用的结果中未找到非空 alerts 列表")
        return normalize_alert_list_data(alerts=alerts, reference_ids=[evidence_entry["ref_id"]])

    if card_type == "log_records":
        match_count = payload.get("matchCount") if payload.get("matchCount") is not None else payload.get("match_count")
        if match_count is None:
            match_count = payload.get("total")
        samples = payload.get("samples") if isinstance(payload.get("samples"), list) else payload.get("list")
        if match_count is None or not isinstance(samples, list):
            raise CardNormalizationError("result_ref", "引用的结果缺少真实 match_count 或 samples，无法自动生成日志卡")
        return normalize_log_records_data(
            match_count=match_count,
            pattern=log_pattern(evidence_entry, payload.get("pattern")),
            samples=samples,
            sample_count=sample_count,
            series=payload.get("series") if isinstance(payload.get("series"), list) else [],
            reference_ids=[evidence_entry["ref_id"]],
        )

    if card_type == "event_records":
        if payload.get("host_filtered") is True:
            raise CardNormalizationError(
                "result_ref", "row_keyword 仅过滤当前页样本，无法确认全量事件总数，请用文字列出匹配样本，不要重试。"
            )
        if evidence_entry.get("tool_name") == "search_event_log" and payload.get("total") is None:
            raise CardNormalizationError(
                "result_ref", "未返回事件总数，无法生成卡片。请用文字列出当前页样本，不要重试。"
            )
        if isinstance(payload.get("items"), list):
            items = payload["items"]
        elif isinstance(payload.get("events"), list):
            items = payload["events"]
        elif isinstance(payload.get("list"), list):
            items = _project_search_event_log_items(payload["list"])
        else:
            items = None
        total = payload.get("total")
        if total is None or not isinstance(items, list) or not items:
            raise CardNormalizationError("result_ref", "引用的结果缺少真实 total 或 items，无法自动生成事件卡")
        return normalize_event_records_data(total=total, items=items, reference_ids=[evidence_entry["ref_id"]])

    raise CardNormalizationError("card_type", f"不支持从 result_ref 提取 {card_type}")


def _panel_scope(panel, rows, key):
    """Only attribute a panel to a single resource if every displayed row is covered."""
    if not isinstance(rows, list) or not rows:
        return {}
    keys = ("app_name", "appName") if key == "app_name" else (key,)

    def declared(source):
        return [source[k] for k in keys if source.get(k) is not None] if isinstance(source, dict) else []

    # 面板和每行的资源标识必须一致，避免鉴权与展示使用不同别名或默认值。
    resources = declared(panel) + declared(panel.get("content"))
    has_default = bool(resources)
    for row in rows:
        if not isinstance(row, dict):
            return {}
        fields = declared(row)
        if not fields and not has_default:
            return {}
        resources.extend(fields)

    values = set()
    for value in resources:
        if key == "index_set_id":
            if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 18:
                value = int(value)
            if type(value) is not int or value <= 0:
                return {}
        elif not isinstance(value, str) or not value or value != value.strip():
            return {}
        values.add(value)
    return {key: values.pop()} if len(values) == 1 else {}


def project_diagnosis_panels(
    raw_results: dict,
    *,
    components: list[str],
    alert_id: str,
    incident_id: str = "",
) -> dict:
    """Pure projection from monitor/BkFara remote incident_diagnosis snapshot into 0.1.3 alert.* card payloads."""
    diagnosis = raw_results.get("incident_diagnosis") if isinstance(raw_results, dict) else None
    sub_panels = diagnosis.get("sub_panels") if isinstance(diagnosis, dict) else None
    if not isinstance(sub_panels, dict) or not sub_panels:
        return {
            "status": "no_precomputed_analysis",
            "cards": [],
            "missing_panels": list(components),
            "running_panels": [],
        }

    wanted = list(_REPORT_ORDER) if components == ["report"] else list(components)
    cards: list[dict[str, Any]] = []
    missing_panels: list[str] = []
    running_panels: list[str] = []
    summary_notes: dict[str, Any] = {}

    def _panel_ready(panel_names: tuple[str, ...]) -> tuple[str | None, dict | None]:
        for name in panel_names:
            panel = sub_panels.get(name)
            if not isinstance(panel, dict):
                continue
            status = str(panel.get("status") or "").lower()
            if status == "running":
                running_panels.append(name)
                return None, None
            if panel.get("is_show", True) and panel.get("content"):
                return name, panel
        return None, None

    for comp in wanted:
        if comp == "conclusion":
            _, panel = _panel_ready(("summary",))
            if not panel:
                missing_panels.append("conclusion")
                continue
            content = panel.get("content")
            fields = []
            if isinstance(content, str) and content.strip():
                fields.append(
                    {
                        "label": "关联故障结论：",
                        "value": {"content": content.strip(), "format": "markdown"},
                        "panel": "summary",
                    }
                )
            elif isinstance(content, dict):
                for key, label in (
                    ("incident_reason", "故障原因："),
                    ("reason", "告警原因："),
                    ("summary", "分析结论："),
                    ("impact", "影响程度："),
                    ("suggestion", "处理建议："),
                ):
                    if md_val := _markdown_text_value(content.get(key)):
                        fields.append({"label": label, "value": md_val, "panel": key})
            if not fields:
                missing_panels.append("conclusion")
                continue
            scope_note = (
                f"来自关联故障 {incident_id} 的已有诊断（作用范围为该故障）" if incident_id else "来自已有告警诊断"
            )
            fields.append({"label": "数据范围：", "value": scope_note})
            cards.append(
                {
                    "card_type": "alert_conclusion",
                    "title": f"告警 {alert_id} 分析结论",
                    "data": {"variant": "linked" if incident_id else "unlinked", "fields": fields},
                }
            )
            summary_notes["conclusion"] = _card_text_content(fields[0]["value"])[:200]

        elif comp == "dimension":
            _, panel = _panel_ready(("anomaly_analysis", "alerts_analysis"))
            if not panel:
                missing_panels.append("dimension")
                continue
            raw_content = panel.get("content")
            drill_rows = []
            if isinstance(raw_content, dict):
                drill_rows = raw_content.get("dimension_drill_result") or raw_content.get("dimension_drill") or []
            elif isinstance(raw_content, list):
                drill_rows = raw_content
            items = []
            for idx, row in enumerate(drill_rows[:5]):
                if not isinstance(row, dict):
                    continue
                dims = row.get("dimensions") or row.get("dimension_values") or {}
                if isinstance(dims, dict):
                    clean_dims = {
                        str(k): (", ".join(map(str, v)) if isinstance(v, list) else str(v)) for k, v in dims.items()
                    }
                else:
                    clean_dims = {}
                if not clean_dims:
                    continue
                item: dict[str, Any] = {"id": f"dim-{idx + 1}", "dimensions": clean_dims}
                if isinstance(row.get("alert_ids"), list):
                    item["alertCount"] = len(row["alert_ids"])
                elif isinstance(row.get("alert_count"), int | float) and not isinstance(row.get("alert_count"), bool):
                    item["alertCount"] = int(row["alert_count"])
                if (
                    isinstance(row.get("score"), int | float)
                    and not isinstance(row.get("score"), bool)
                    and math.isfinite(row["score"])
                ):
                    item["score"] = float(row["score"])
                items.append(item)
            if not items:
                missing_panels.append("dimension")
                continue
            data: dict[str, Any] = {"items": items}
            if dim_summary := _markdown_text_value(panel.get("individual_summary")):
                data["summary"] = dim_summary
            cards.append({"card_type": "alert_dimension", "title": "异常维度分析", "data": data})
            summary_notes["dimension_count"] = len(items)

        elif comp == "trace":
            _, panel = _panel_ready(("trace_analysis", "trace"))
            if not panel:
                missing_panels.append("trace")
                continue
            raw_content = panel.get("content")
            trace_rows = []
            if isinstance(raw_content, dict):
                trace_rows = raw_content.get("trace_messages_analysis") or raw_content.get("items") or []
            elif isinstance(raw_content, list):
                trace_rows = raw_content
            scope = _panel_scope(panel, trace_rows, "app_name")
            if not scope:
                missing_panels.append("trace")
                continue
            items = []
            for idx, row in enumerate(trace_rows[:10]):
                if not isinstance(row, dict):
                    continue
                item = {"id": str(row.get("id") or f"trace-{idx + 1}")}
                for src_k, dst_k in (
                    ("app_name", "appName"),
                    ("appName", "appName"),
                    ("service_name", "serviceName"),
                    ("serviceName", "serviceName"),
                    ("span_name", "spanName"),
                    ("spanName", "spanName"),
                    ("trace_id", "traceId"),
                    ("traceId", "traceId"),
                    ("span_id", "spanId"),
                    ("spanId", "spanId"),
                    ("pattern", "pattern"),
                    ("error", "error"),
                    ("title", "title"),
                ):
                    if isinstance(row.get(src_k), str) and row[src_k].strip():
                        item[dst_k] = row[src_k].strip()
                items.append(item)
            if not items:
                missing_panels.append("trace")
                continue
            data = {"items": items}
            if trace_summary := _markdown_text_value(panel.get("individual_summary")):
                data["summary"] = trace_summary
            cards.append(
                {
                    "card_type": "alert_trace",
                    "title": "Trace 分析",
                    "data": data,
                    "query_context": scope,
                }
            )
            summary_notes["trace_count"] = len(items)

        elif comp == "log":
            _, panel = _panel_ready(("log_analysis", "logs_analysis", "log"))
            if not panel:
                missing_panels.append("log")
                continue
            raw_content = panel.get("content")
            log_rows = []
            if isinstance(raw_content, dict):
                for val in raw_content.values():
                    if isinstance(val, list):
                        log_rows.extend(val)
            elif isinstance(raw_content, list):
                log_rows = raw_content
            scope = _panel_scope(panel, log_rows, "index_set_id")
            if not scope:
                missing_panels.append("log")
                continue
            items = []
            for idx, row in enumerate(log_rows[:10]):
                if not isinstance(row, dict):
                    continue
                item = {"id": str(row.get("id") or f"log-{idx + 1}")}
                for src_k, dst_k in (
                    ("pattern", "pattern"),
                    ("sample", "sample"),
                    ("log", "sample"),
                    ("source", "source"),
                    ("title", "title"),
                ):
                    if isinstance(row.get(src_k), str) and row[src_k].strip():
                        item[dst_k] = row[src_k].strip()
                count = row.get("log_count") if row.get("log_count") is not None else row.get("count")
                if isinstance(count, int | float) and not isinstance(count, bool) and math.isfinite(count):
                    item["logCount"] = int(count)
                if len(item) > 1:
                    items.append(item)
            if not items:
                missing_panels.append("log")
                continue
            data = {"items": items}
            if log_summary := _markdown_text_value(panel.get("individual_summary")):
                data["summary"] = log_summary
            cards.append(
                {
                    "card_type": "alert_log",
                    "title": "日志聚类分析",
                    "data": data,
                    "query_context": scope,
                }
            )
            summary_notes["log_count"] = len(items)

        elif comp == "event":
            _, panel = _panel_ready(("event_analysis", "events_analysis", "event"))
            if not panel:
                missing_panels.append("event")
                continue
            raw_content = panel.get("content")
            display = panel.get("display") if isinstance(panel.get("display"), dict) else {}
            groups = []
            if isinstance(raw_content, dict):
                for grp_idx, (grp_key, grp_val) in enumerate(raw_content.items()):
                    if not isinstance(grp_val, list) or not grp_val:
                        continue
                    grp_items = []
                    for item_idx, row in enumerate(grp_val[:10]):
                        if not isinstance(row, dict):
                            continue
                        evt = {"id": str(row.get("id") or f"evt-{grp_idx + 1}-{item_idx + 1}")}
                        for src_k, dst_k in (
                            ("event_name", "eventName"),
                            ("eventName", "eventName"),
                            ("reason", "reason"),
                            ("title", "title"),
                        ):
                            if isinstance(row.get(src_k), str) and row[src_k].strip():
                                evt[dst_k] = row[src_k].strip()
                        if row.get("time") is not None:
                            evt["time"] = str(row["time"])
                        grp_items.append(evt)
                    if grp_items:
                        grp_title, grp_source = _resolve_event_group_meta(grp_key, display=display)
                        grp_entry: dict[str, Any] = {
                            "id": str(grp_key),
                            "title": grp_title,
                            "items": grp_items,
                            "total": len(grp_val),
                        }
                        if grp_source:
                            grp_entry["source"] = grp_source
                        groups.append(grp_entry)
            if not groups:
                missing_panels.append("event")
                continue
            data = {"groups": groups}
            if evt_summary := _markdown_text_value(panel.get("individual_summary")):
                data["summary"] = evt_summary
            cards.append({"card_type": "alert_event", "title": "事件分析", "data": data})
            summary_notes["event_groups"] = len(groups)

    if not cards and running_panels:
        return {"status": "running", "cards": [], "missing_panels": missing_panels, "running_panels": running_panels}
    if not cards:
        return {
            "status": "no_precomputed_analysis",
            "cards": [],
            "missing_panels": missing_panels,
            "running_panels": running_panels,
        }
    return {
        "status": "ready",
        "cards": cards,
        "missing_panels": missing_panels,
        "running_panels": running_panels,
        "summary": summary_notes,
    }


def _sample_to_text(value: Any, *, max_chars: int = 1000) -> str:
    if isinstance(value, str):
        return value.strip()[:max_chars]
    if isinstance(value, dict):
        parts = [f"{k}={v}" for k, v in value.items() if v is not None and str(v).strip()]
        return " ".join(parts)[:max_chars]
    if isinstance(value, list):
        return " ".join(_sample_to_text(item, max_chars=200) for item in value[:5] if item)[:max_chars]
    return ""


def _parse_joined_dimensions(text: str) -> list:
    """Recover card items after a plain prefix without splitting commas inside JSON strings."""
    decoder = json.JSONDecoder()
    items = []
    pos = 0
    while pos < len(text):
        if text[pos] in "{[":
            item, end = decoder.raw_decode(text, pos)
        else:
            end = text.find(",", pos)
            if end < 0:
                end = len(text)
            item = text[pos:end].strip()
            if "{" in item or "[" in item:
                raise ValueError("Ambiguous dimension prefix")
        items.append(item)
        if end == len(text):
            break
        separator = _DIMENSION_SEPARATOR.match(text, end)
        if not separator or separator.end() == len(text):
            raise ValueError("Ambiguous dimension suffix")
        pos = separator.end()
    return items


def decode_json_containers(value: Any, *, _depth: int = 0) -> Any:
    """Expose nested JSON keys for redaction before rendering diagnostic cards or MCP evidence."""
    if isinstance(value, str):
        # Keep route templates distinct from literal path segments after display filtering removes braces.
        if "/{" in value and not value.lstrip().startswith(("{", "[")):
            value = ROUTE_PARAMETER.sub(r":\1", value)
        if "{" not in value and "[" not in value:
            return value
        stripped = value.strip()
        if _depth >= _MAX_JSON_DECODE_DEPTH or len(stripped) > MAX_JSON_DECODE_LEN:
            return "[REDACTED]"
        try:
            # A value starting with a container must still be a single complete JSON document.
            parsed = json.loads(stripped) if stripped[0] in "{[" else _parse_joined_dimensions(stripped)
        except (ValueError, RecursionError):
            return "[REDACTED]"
        if isinstance(parsed, dict | list):
            return decode_json_containers(parsed, _depth=_depth + 1)
        return "[REDACTED]"
    if isinstance(value, dict):
        if _depth >= _MAX_JSON_DECODE_DEPTH:
            return "[REDACTED]"
        return {k: decode_json_containers(v, _depth=_depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple):
        if _depth >= _MAX_JSON_DECODE_DEPTH:
            return "[REDACTED]"
        return [decode_json_containers(item, _depth=_depth + 1) for item in value]
    return value


def _trace_sample_to_text(value: Any, *, max_chars: int = 1000) -> str:
    """Keep field boundaries through redaction, including dotted keys in nested samples."""
    from ai_agent.services.tool_presentation import sanitize_value

    if not isinstance(value, str | dict | list):
        return ""
    # A log prefix or bracketed IPv6 address is not a JSON array. Any other opening
    # bracket still goes through the bounded decoder, including after a known prefix.
    if isinstance(value, str) and "{" not in value and "[" not in _TRACE_TEXT_BRACKET.sub("", value):
        return sanitize_value(value).strip()[:max_chars]
    if isinstance(value, list):
        value = value[:5]
    try:
        decoded = decode_json_containers(value)
        if isinstance(decoded, list):
            decoded = decoded[:5]
        safe = sanitize_value(decoded, dotted_keys=True)
        if isinstance(safe, str):
            return safe.strip()[:max_chars]
        if isinstance(safe, list):
            # Keep the per-sample budget without cutting a structured item in the middle.
            safe = [
                item if len(json.dumps(item, ensure_ascii=False, separators=(",", ":"))) <= 200 else "[REDACTED]"
                for item in safe
            ]
        text = json.dumps(safe, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError):
        return ""
    # A partial document cannot be safely interpreted by downstream evidence projections.
    return text if len(text) <= max_chars else ""


def _incident_metadata(raw: dict) -> dict | None:
    source = raw["source"]
    incident_id = str(source.get("incident_id") or "")
    version = source.get("workspace_version_id")
    if (
        raw.get("is_mock") is not False
        or raw.get("schema_version") != "1.0"
        or source.get("reuse_incident") is not True
        or type(source.get("mode")) is not int
        or source.get("mode") != 1
        or not re.fullmatch(r"[1-9][0-9]{0,18}", incident_id)
        or type(version) is not int
        or version <= 0
    ):
        return None
    return {"incident_id": incident_id, "workspace_version_id": version}


def _workspace_conclusion(analysis, incident_id, alert_id):
    """只引用当前成员所属分组，旧版处置建议明确标注故障范围。"""
    summary = analysis.get("alert_summary")
    groups = analysis.get("alert_impact_severity")
    if not isinstance(summary, dict) or not isinstance(groups, dict):
        return None
    impacts = [
        group.get("impact_severity")
        for group in groups.values()
        if isinstance(group, dict)
        and isinstance(group.get("alert_ids"), list)
        and alert_id in map(str, group["alert_ids"])
    ]
    if len(impacts) != 1 or impacts[0] != summary.get("alert_impact_severity"):
        return None
    fields = []
    for label, value in (("告警原因：", analysis.get("alert_cause_reason")), ("告警影响：", impacts[0])):
        if not isinstance(value, str) or not value.strip():
            return None
        fields.append({"label": label, "value": {"content": value.strip(), "format": "markdown"}})
    for key, label in (("handling_suggestions", "处理建议："), ("incident_handling_suggestions", "故障处理建议：")):
        advice = analysis.get(key)
        if isinstance(advice, str) and advice.strip():
            fields.append({"label": label, "value": {"content": advice.strip(), "format": "markdown"}})
            break
    fields.append({"label": "数据范围：", "value": f"关联故障 #{incident_id} 中的当前告警。"})
    return {
        "card_type": "alert_conclusion",
        "title": f"告警 {alert_id} · 关联故障 #{incident_id}",
        "data": {"variant": "linked", "fields": fields},
    }


# 实体引用和行内代码原样保留，只取配对粗体的正文，避免改写转义符和幂运算。
_INCIDENT_INLINE = re.compile(
    r"\$\{[^{}\r\n]+\}|`[^`\r\n]+`"
    r"|(?<![\\*a-zA-Z0-9_])\*\*(?!\s)([^*\r\n]+)(?<![\\\s])\*\*(?!\*)"
)
_EVENT_GROUP_META: dict[str, tuple[str, str]] = {
    "k8s_warning_events": ("Kubernetes 警告事件", "bcs"),
    "k8s_events": ("Kubernetes 事件", "bcs"),
    "bcs_events": ("BCS 容器事件", "bcs"),
    "pod_terminated_events": ("Pod 异常退出事件", "bcs"),
    "deployment_events": ("工作负载变更事件", "bcs"),
    "incident_ticket_events": ("ITSM 变更与工单事件", "itsm"),
    "itsm_events": ("ITSM 工单事件", "itsm"),
    "incident_manage_events": ("故障管理事件", ""),
    "alert_system_events": ("系统主机异常事件", ""),
    "tencent_cloud_notice_events": ("云平台通知事件", ""),
    "sops_events": ("标准运维作业事件", ""),
    "tmp_events": ("关联平台事件", ""),
}
_INCIDENT_SECTION = re.compile(
    r"^[ \t]*-[ \t]+(?:\*\*)?(?:(?:影响面分析|因果关系链|告警详情|异常维度分析|日志分析)(?:(?:\*\*)?(?=[\s:：]|$)|(?=[ \t]*[:：][ \t]*\*\*))"
    r"|基于[ \t]*(?:APM[ \t]*Trace|eBPF))",
    re.MULTILINE | re.IGNORECASE,
)


def _resolve_event_group_meta(grp_key: Any, grp_val: Any = None, *, display: dict | None = None) -> tuple[str, str]:
    raw_key = str(grp_key or "").strip()
    mapped_title, mapped_source = _EVENT_GROUP_META.get(raw_key, ("", ""))
    explicit_title = ""
    if isinstance(display, dict) and isinstance(display.get(grp_key), dict):
        disp_name = display[grp_key].get("name")
        if isinstance(disp_name, str) and disp_name.strip():
            explicit_title = disp_name.strip()
    if not explicit_title and isinstance(grp_val, dict):
        for field in ("title", "name"):
            candidate = grp_val.get(field)
            if isinstance(candidate, str) and candidate.strip():
                explicit_title = candidate.strip()
                break
    explicit_source = ""
    if isinstance(grp_val, dict) and isinstance(grp_val.get("source"), str):
        src_candidate = grp_val["source"].strip().lower()
        if src_candidate in {"bcs", "itsm"}:
            explicit_source = src_candidate
    return explicit_title or mapped_title or raw_key, explicit_source or mapped_source


def _strip_paired_bold(value: str) -> str:
    return _INCIDENT_INLINE.sub(lambda match: match[1] or match[0], value).strip()


def _incident_field_text(value: Any, *, summary: bool) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or not summary:
        return text
    # 有明确结论标题或多个报告小节才收束，普通分段和项目列表不按长度截断。
    sections = _INCIDENT_SECTION.finditer(text)
    first = next(sections, None)
    if not first or not first.start():
        return text
    core = text[: first.start()].rstrip()
    plain_core = _strip_paired_bold(core)
    if not plain_core or re.fullmatch(r"最终结论\s*[:：]?", plain_core):
        return text
    return core if plain_core.startswith("最终结论") or next(sections, None) else text


def _extract_incident_derivation_tail(analysis: dict) -> str:
    raw_summary = analysis.get("incident_summary")
    if not isinstance(raw_summary, str):
        return ""
    stripped = raw_summary.strip()
    core = _incident_field_text(stripped, summary=True)
    if core and len(stripped) > len(core):
        return stripped[len(core) :].strip()[:1200]
    return ""


def _verified_incident_derivation(
    analysis: dict,
    *,
    components: list[str],
    cards: list[dict[str, Any]],
    panel_errors: dict[str, str],
    resource_permission,
) -> tuple[str, list[dict[str, Any]]] | None:
    """仅在整份报告对所涉日志/Trace 资源均已明确绑定范围并通过鉴权时保存推导长文。"""
    if components != ["report"] or resource_permission is None or panel_errors:
        return None
    tail = _extract_incident_derivation_tail(analysis)
    if not tail or re.search(r"\bebpf\b", tail, re.IGNORECASE):
        return None

    tools = analysis.get("tool_call_results") if isinstance(analysis.get("tool_call_results"), dict) else {}
    shown_trace = next(
        (
            c
            for c in cards
            if c.get("card_type") == "alert_trace" and isinstance(c.get("query_context"), dict) and c["query_context"]
        ),
        None,
    )
    shown_log = next(
        (
            c
            for c in cards
            if c.get("card_type") == "alert_log" and isinstance(c.get("query_context"), dict) and c["query_context"]
        ),
        None,
    )
    has_trace = (
        bool(tools.get("trace_analysis"))
        or bool(_markdown_text_value(analysis.get("trace_summary")))
        or bool(re.search(r"trace|调用链|span", tail, re.IGNORECASE))
    )
    if has_trace and shown_trace is None:
        return None
    has_log = (
        bool(tools.get("logs_analysis"))
        or bool(_markdown_text_value(analysis.get("logs_summary")))
        or bool(re.search(r"日志|\blogs?\b", tail, re.IGNORECASE))
    )
    if has_log and shown_log is None:
        return None

    scopes: list[dict[str, Any]] = []
    if shown_trace is not None:
        scopes.append(dict(shown_trace["query_context"]))
    if shown_log is not None:
        scopes.append(dict(shown_log["query_context"]))
    if not scopes:
        return None
    return tail, scopes


def _incident_conclusion(analysis: dict, incident_id: str, alert_id: str) -> dict | None:
    # 故障结论适用于整个故障，不混入同一响应中的单告警摘要。
    fields = []
    seen_plain: set[str] = set()
    for key, label in (
        ("incident_summary", "故障结论："),
        ("incident_root_cause", "故障根因："),
        ("incident_handling_suggestions", "处理建议："),
    ):
        value = _incident_field_text(analysis.get(key), summary=key == "incident_summary")
        plain = _strip_paired_bold(value)
        if value and plain and plain not in seen_plain:
            seen_plain.add(plain)
            fields.append({"label": label, "value": {"content": value, "format": "markdown"}})
    if not fields:
        return None
    fields.append({"label": "数据范围：", "value": f"关联故障 #{incident_id} 的已有分析，结论适用于整个故障。"})
    return {
        "card_type": "alert_conclusion",
        "title": f"告警 {alert_id} · 关联故障 #{incident_id}",
        "data": {"variant": "linked", "fields": fields},
    }


def _evidence_summary(value: Any, panel: dict, incident_id: str | None) -> str:
    if isinstance(value, dict):
        md = _markdown_text_value(value)
        summary = md["content"] if md else ""
    elif isinstance(value, str):
        summary = value.strip()
    else:
        summary = ""
    if not incident_id or panel.get("evidence_scope") != "incident":
        return summary
    if re.search(r"关联故障[^。！？\r\n]{0,32}共享|共享(?:分析|证据|结果)[^。！？\r\n]{0,32}关联故障", summary):
        return summary
    notice = f"来自关联故障 #{incident_id} 的共享分析证据。"
    return f"{notice}\n{summary}" if summary else notice


def _alert_members(analysis, alert_id):
    """分组是可选的展示信息，格式异常时仍保留已核验主体的分析结果。"""
    group = analysis.get("alert_group")
    ids = group.get("alert_ids") if isinstance(group, dict) else None
    if not isinstance(ids, list) or type(group.get("count")) is not int or len(ids) != group["count"]:
        return []
    if not all(type(item) in (str, int) and _ALERT_ID_RE.fullmatch(str(item)) for item in ids):
        return []
    members = [str(item) for item in ids]
    if len(set(members)) != len(members) or alert_id not in members:
        return []
    return [item for item in members if item != alert_id]


def _incident_text(value: Any, limit: int) -> str:
    """关联摘要仅接受短文本，旧版实体引用只保留显示名。"""
    from ai_agent.services.tool_presentation import sanitize_value

    if not isinstance(value, str) or len(value) > limit:
        return ""
    text = re.sub(r"\$\{[A-Za-z][A-Za-z0-9_]*:([^{}\r\n]+)\}", r"\1", value)
    if re.search(r"\$\{|<[/!A-Za-z]|\]\(|://|```|[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
        return ""
    return sanitize_value(" ".join(text.split()))


def _project_incident_context(raw: dict, alert_id: str, components: list[str]) -> dict:
    context = raw.get("incident_context")
    if (
        components not in (["report"], ["conclusion"])
        or raw.get("is_mock") is not False
        or not isinstance(context, dict)
    ):
        return _analysis_upstream_error()
    incident_id = str(context.get("incident_id"))
    source = raw.get("source", {})
    if (
        not re.fullmatch(r"[1-9][0-9]{0,19}", incident_id)
        or not isinstance(source, dict)
        or source.get("type") == "mock"
        or str(source.get("incident_id", incident_id)) != incident_id
    ):
        return _analysis_upstream_error()
    summary = _incident_text(context.get("summary"), 1000)
    evidence = context.get("evidence", [])
    if not summary or not isinstance(evidence, list):
        return _analysis_upstream_error()
    # 只展示当前告警的简短线索，不透传其他告警、操作、链接或整份故障报告。
    lines = [_incident_text(item, 240) for item in evidence[:3]]
    if not all(lines):
        return _analysis_upstream_error()
    fields = [{"label": "关联故障结论：", "value": summary, "panel": "summary"}]
    if lines:
        fields.append({"label": "相关证据：", "value": "\n".join(lines)})
    fields.append({"label": "数据来源：", "value": f"关联故障 {incident_id} 的已有诊断，仅供排查这条告警时参考。"})
    return {
        "status": "ready",
        "source_type": "incident_context",
        "is_mock": False,
        "cards": [
            {
                "card_type": "alert_conclusion",
                "title": f"告警 {alert_id} 关联故障分析",
                "data": {"variant": "linked", "fields": fields},
            }
        ],
        "missing_panels": [],
        "running_panels": [],
        # 工具回执和模型上下文不能保留受故障权限保护的内容。
        "summary": {"evidence_count": len(lines)},
    }


_SAFE_APPLY_NETLOC_RE = re.compile(r"^[A-Za-z0-9.-]+(?::[0-9]{1,5})?$")
_UNSAFE_APPLY_URL_CHAR_RE = re.compile(r"[\x00-\x20\x7f<>\"'`]")
_SAFE_ACTION_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_SAFE_INDEX_SET_ID_RE = re.compile(r"^[1-9][0-9]{0,18}$")
_SAFE_APP_NAME_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,50}$")
_PANEL_NOTICE_META = {
    "log": ("日志分析", "类聚类结果", "日志索引集", "关联日志索引集", "日志检索", "search_log_v2"),
    "trace": ("Trace 分析", "条调用链线索", "Trace 应用", "关联 Trace 应用", "APM 应用查看", "view_apm_application_v2"),
}


def sanitize_apply_url(url: Any) -> str:
    """Allow only clean http/https IAM apply URLs safe for card links and Markdown."""
    if not isinstance(url, str):
        return ""
    candidate = url.strip()
    if not candidate or len(candidate) > 2048 or _UNSAFE_APPLY_URL_CHAR_RE.search(candidate):
        return ""
    candidate = candidate.replace("(", "%28").replace(")", "%29").replace("[", "%5B").replace("]", "%5D")
    try:
        parsed = urlsplit(candidate)
        _ = parsed.port
    except ValueError:
        return ""
    if (
        parsed.scheme not in {"http", "https"}
        or not candidate.lower().startswith(("http://", "https://"))
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or not _SAFE_APPLY_NETLOC_RE.fullmatch(parsed.netloc)
    ):
        return ""
    return f"{parsed.scheme}://{candidate.split('://', 1)[1]}"


def _normalize_panel_permission_notice(
    panel_name: str,
    raw_decision: Any,
    *,
    omitted_count: int = 0,
) -> tuple[str, dict[str, Any] | None]:
    _, _, _, default_resource_label, _, default_action_id = _PANEL_NOTICE_META.get(
        panel_name, ("面板分析", "条结果", "观测资源", "关联观测资源", "观测数据查看", "")
    )
    resource_verified = False
    raw_resource_id = ""
    raw_action_id = ""
    raw_apply_url = ""
    if isinstance(raw_decision, dict):
        decision_val = raw_decision.get("decision")
        resource_verified = raw_decision.get("resource_verified") is True
        raw_resource_id = str(raw_decision.get("resource_id") or "").strip()
        raw_action_id = str(raw_decision.get("action_id") or "").strip()
        raw_apply_url = raw_decision.get("apply_url")
    else:
        decision_val = raw_decision

    if decision_val == "granted":
        return "granted", None

    reason = (
        decision_val
        if decision_val in {"permission_denied", "unsupported_log_index_set"}
        else "authorization_unavailable"
    )
    resource_label = default_resource_label
    if resource_verified and raw_resource_id:
        if panel_name == "log" and _SAFE_INDEX_SET_ID_RE.fullmatch(raw_resource_id):
            resource_label = f"日志索引集 #{raw_resource_id}"
        elif panel_name == "trace" and _SAFE_APP_NAME_ID_RE.fullmatch(raw_resource_id):
            resource_label = f"Trace 应用 {raw_resource_id}"

    action_id = ""
    apply_url = ""
    if reason == "permission_denied":
        action_id = raw_action_id if _SAFE_ACTION_ID_RE.fullmatch(raw_action_id) else default_action_id
        apply_url = sanitize_apply_url(raw_apply_url)

    safe_count = (
        omitted_count
        if isinstance(omitted_count, int) and not isinstance(omitted_count, bool) and omitted_count > 0
        else 0
    )
    return reason, {
        "panel": panel_name,
        "reason": reason,
        "omitted_count": safe_count,
        "resource_label": resource_label,
        "action_id": action_id,
        "apply_url": apply_url,
    }


def format_panel_notice_card_text(notice: dict[str, Any], *, clickable: bool = False) -> str:
    panel_name = str(notice.get("panel") or "")
    panel_title, unit, target_noun, default_res, action_title, _ = _PANEL_NOTICE_META.get(
        panel_name, ("面板分析", "条结果", "观测资源", "关联观测资源", "观测数据查看", "")
    )
    count = notice.get("omitted_count")
    count_part = (
        f"另有 {count} {unit}"
        if isinstance(count, int) and not isinstance(count, bool) and count > 0
        else "另有分析结果"
    )
    res_label = str(notice.get("resource_label") or default_res).strip() or default_res
    reason = str(notice.get("reason") or "")
    if reason == "unsupported_log_index_set":
        return f"{panel_title}{count_part}（{res_label}），当前不支持展示该类型日志索引集的分析数据"
    if reason == "authorization_unavailable":
        return f"{panel_title}{count_part}（{res_label}），暂时无法核实{target_noun}的查看权限，请稍后重试"
    raw_action = str(notice.get("action_id") or "").strip()
    action_id = raw_action if _SAFE_ACTION_ID_RE.fullmatch(raw_action) else ""
    action_desc = f"{action_title}（{action_id}）" if action_id else action_title
    suffix = "，点击申请权限" if clickable else ""
    return f"{panel_title}{count_part}（{res_label}），当前用户无权查看该{target_noun}的分析数据（缺少{action_desc}权限）{suffix}"


def format_panel_permission_reply(panel_notices: Any = None, panel_errors: Any = None) -> str:
    if isinstance(panel_notices, list):
        lines = []
        for item in panel_notices:
            if not isinstance(item, dict) or item.get("panel") not in _PANEL_NOTICE_META:
                continue
            base = format_panel_notice_card_text(item, clickable=False)
            url = sanitize_apply_url(item.get("apply_url")) if item.get("reason") == "permission_denied" else ""
            lines.append(f"{base}，[申请权限]({url})。" if url else f"{base}。")
        if len(lines) == 1:
            return lines[0]
        if len(lines) > 1:
            return "\n".join(f"- {line}" for line in lines)
    if isinstance(panel_errors, dict) and panel_errors:
        return panel_permission_hint(panel_errors)
    return ""


def panel_permission_hint(panel_errors: dict[str, str]) -> str:
    messages = []
    for panel, label in (("log", "日志索引集"), ("trace", "Trace 应用")):
        if panel_errors.get(panel) == "unsupported_log_index_set":
            messages.append("当前不支持展示该类型日志索引集的分析数据。")
        elif panel_errors.get(panel) == "permission_denied":
            messages.append(f"当前用户无权查看该{label}的分析数据。")
        elif panel_errors.get(panel) == "authorization_unavailable":
            messages.append(f"暂时无法核实{label}的查看权限，请稍后重试。")
    return "".join(messages)


def project_alert_analysis_result(
    raw_result: dict,
    *,
    components: list[str],
    alert_id: str,
    member_lookup=None,
    resource_permission=None,
) -> dict:
    """仅使用监控核验过的告警成员生成公开字段。未提供查询时只展示分组范围。"""
    # Older unversioned results may lack a subject. Never relabel a different alert as the requested one.
    status = str(raw_result.get("status") or "").lower() if isinstance(raw_result, dict) else ""
    if isinstance(raw_result, dict) and (
        "subject" in raw_result or "schema_version" in raw_result or status == "incident_context"
    ):
        subject = raw_result.get("subject")
        if not isinstance(subject, dict) or subject.get("type") != "alert" or str(subject.get("alert_id")) != alert_id:
            return {
                "status": "alert_analysis_subject_mismatch",
                "hint": "无法确认分析结果属于这条告警，已停止展示。请核对告警 ID 后重试。",
            }
    if status == "incident_context":
        return _project_incident_context(raw_result, alert_id, components)
    if status in ("pending", "running"):
        return {
            "status": "running",
            "cards": [],
            "missing_panels": [],
            "running_panels": list(components),
            "hint": "该告警的独立分析正在执行中，请稍后刷新或先使用监控查询工具实时查证。",
        }
    if status == "not_found":
        return {
            "status": "no_precomputed_analysis",
            "cards": [],
            "missing_panels": list(components),
            "running_panels": [],
            "hint": "暂无该告警的独立分析结果，请调用监控查询工具实时查证后整理结论。",
        }
    if status == "failed":
        return {"status": "alert_analysis_failed", "hint": "该告警的独立分析执行失败，可按需使用监控工具实时查证。"}
    if status != "succeeded":
        return _analysis_upstream_error()

    source = raw_result.get("source") if isinstance(raw_result.get("source"), dict) else {}
    is_mock = raw_result.get("is_mock") is True
    incident = source.get("type") == "incident_analysis"
    source_type = "mock" if is_mock else "alert_analysis"
    summary_notes: dict[str, Any] = {}
    if incident:
        metadata = _incident_metadata(raw_result)
        if metadata is None:
            return _analysis_upstream_error()
        source_type = "incident_analysis"
        summary_notes.update(metadata)
    elif source.get("reuse_incident"):
        return _analysis_upstream_error()

    analysis = raw_result.get("analysis")
    if not isinstance(analysis, dict) or (not analysis and not incident):
        return {
            "status": "no_precomputed_analysis",
            "cards": [],
            "missing_panels": list(components),
            "running_panels": [],
            "hint": "独立告警分析已完成但暂无可展示内容，请调用监控查询工具实时查证。",
        }

    # 复用故障时只投影该版本已返回的面板，不按告警分组扩查成员。
    members = [] if is_mock or incident else _alert_members(analysis, alert_id)
    related = member_lookup(members) if members and member_lookup else {}
    wanted = list(_REPORT_ORDER) if components == ["report"] else list(components)
    tools = analysis.get("tool_call_results") if isinstance(analysis.get("tool_call_results"), dict) else {}
    cards: list[dict[str, Any]] = []
    missing_panels: list[str] = []
    panel_errors: dict[str, str] = {}
    panel_notices: list[dict[str, Any]] = []

    def readable(panel_name, scope, *, omitted_count: int = 0):
        if resource_permission is None and not incident:
            return True
        tool = "search_logs" if panel_name == "log" else "search_spans"
        raw_decision = (
            resource_permission(tool, scope) if resource_permission is not None else "authorization_unavailable"
        )
        reason, notice = _normalize_panel_permission_notice(
            panel_name,
            raw_decision,
            omitted_count=omitted_count,
        )
        if reason == "granted":
            return True
        panel_errors[panel_name] = reason
        if notice is not None:
            panel_notices.append(notice)
        return False

    if members:
        # 单项面板和缺少结论的报告也必须说明聚合范围。
        summary_notes["alert_group_count"] = len(related) + 1
        summary_notes["group_incomplete"] = len(related) != len(members)
        summary_notes["related_alert_ids"] = list(related)
        recovering = [aid for aid, row in related.items() if row is None]
        if recovering:
            summary_notes["recovering_alert_ids"] = recovering

    for comp in wanted:
        if len(cards) >= MAX_CARDS_PER_TURN:
            break
        if comp == "conclusion":
            if incident:
                # 成员摘要只影响结论卡。归属不明确时保留故障级结论及其范围，不阻断独立面板。
                card = None
                if source.get("reuse_method") == "workspace":
                    card = _workspace_conclusion(analysis, summary_notes["incident_id"], alert_id)
                if card:
                    summary_notes["reuse_method"] = "workspace"
                else:
                    card = _incident_conclusion(analysis, summary_notes["incident_id"], alert_id)
                if card:
                    cards.append(card)
                else:
                    missing_panels.append("conclusion")
                continue
            alert_summary = analysis.get("alert_summary") if isinstance(analysis.get("alert_summary"), dict) else {}
            fields: list[dict[str, Any]] = []
            for key, label, panel_name in (
                ("alert_cause_reason", "告警原因：", "summary"),
                ("alert_impact_severity", "影响程度：", "summary"),
            ):
                if md_val := _markdown_text_value(alert_summary.get(key)):
                    fields.append({"label": label, "value": md_val, "panel": panel_name})
            suggestions = analysis.get("handling_suggestions")
            if md_sugg := _markdown_text_value(suggestions):
                fields.append({"label": "处理建议：", "value": md_sugg, "panel": "suggestion"})
            elif isinstance(suggestions, list):
                cleaned = [str(item).strip() for item in suggestions if str(item or "").strip()]
                if cleaned:
                    fields.append(
                        {
                            "label": "处理建议：",
                            "value": {
                                "content": "\n".join(f"{i}. {line}" for i, line in enumerate(cleaned, start=1)),
                                "format": "markdown",
                            },
                            "panel": "suggestion",
                        }
                    )
            if not fields:
                missing_panels.append("conclusion")
                continue
            summary_notes["conclusion"] = _card_text_content(fields[0]["value"])[:200]
            if members:
                mode = "手动关联分析" if source.get("trigger_type") == "manual" else "自动聚合分析"
                qualifier = "已核验" if summary_notes["group_incomplete"] else "共"
                fields.insert(
                    0, {"label": "分析范围：", "value": f"{qualifier} {len(related) + 1} 条告警，当前告警 {alert_id}"}
                )
                if related:
                    fields.append({"label": "已核验关联告警：", "value": "、".join(related)})
                if recovering:
                    fields.append({"label": "恢复中：", "value": "、".join(recovering)})
                fields.append({"label": "分析方式：", "value": mode})
            if is_mock:
                fields.append({"label": "数据来源：", "value": "测试数据（仅用于联调展示核对，请勿据此执行线上操作）"})
            cards.append(
                {
                    "card_type": "alert_conclusion",
                    "title": (
                        ("告警聚合分析" if summary_notes["group_incomplete"] else f"{len(related) + 1} 条告警聚合分析")
                        if members
                        else f"告警 {alert_id} 分析结论" + ("（测试数据）" if is_mock else "")
                    ),
                    "data": {"variant": "unlinked", "fields": fields},
                }
            )

        elif comp == "dimension":
            panel = tools.get("alerts_analysis") if isinstance(tools.get("alerts_analysis"), dict) else {}
            drill_rows = panel.get("dimension_drill") if isinstance(panel.get("dimension_drill"), list) else []
            items = []
            for idx, row in enumerate(drill_rows[:5]):
                if not isinstance(row, dict):
                    continue
                dims = row.get("dimensions") if isinstance(row.get("dimensions"), dict) else {}
                clean_dims = {
                    str(k): (", ".join(map(str, v)) if isinstance(v, list) else str(v))
                    for k, v in dims.items()
                    if v is not None and str(k).strip()
                }
                if not clean_dims:
                    continue
                item: dict[str, Any] = {
                    "id": str(row.get("bound_dimension_id") or f"dim-{idx + 1}"),
                    "dimensions": clean_dims,
                }
                if isinstance(row.get("alert_ids"), list):
                    item["alertCount"] = len(row["alert_ids"])
                elif isinstance(row.get("alert_count"), int | float) and not isinstance(row.get("alert_count"), bool):
                    item["alertCount"] = int(row["alert_count"])
                if (
                    isinstance(row.get("score"), int | float)
                    and not isinstance(row.get("score"), bool)
                    and math.isfinite(row["score"])
                ):
                    item["score"] = float(row["score"])
                items.append(item)
            if not items:
                missing_panels.append("dimension")
                continue
            dim_data: dict[str, Any] = {"items": items}
            if dim_summary := _markdown_text_value(analysis.get("dimension_summary")) or _markdown_text_value(
                analysis.get("alerts_summary")
            ):
                dim_data["summary"] = dim_summary
            cards.append({"card_type": "alert_dimension", "title": "异常维度分析", "data": dim_data})
            summary_notes["dimension_count"] = len(items)

        elif comp == "trace":
            panel = tools.get("trace_analysis") if isinstance(tools.get("trace_analysis"), dict) else {}
            rows = (
                panel.get("trace_messages_analysis") if isinstance(panel.get("trace_messages_analysis"), list) else []
            )
            scope = _panel_scope(panel, rows, "app_name")
            if not scope:
                missing_panels.append("trace")
                continue
            items = []
            for idx, row in enumerate(rows[:10]):
                if not isinstance(row, dict):
                    continue
                item: dict[str, Any] = {"id": str(row.get("id") or f"trace-{idx + 1}")}
                for src_k, dst_k in (
                    ("app_name", "appName"),
                    ("service_name", "serviceName"),
                    ("span_name", "spanName"),
                    ("trace_id", "traceId"),
                    ("span_id", "spanId"),
                    ("pattern", "pattern"),
                    ("title", "title"),
                ):
                    if isinstance(row.get(src_k), str) and row[src_k].strip():
                        item[dst_k] = row[src_k].strip()
                err_sample = _trace_sample_to_text(row.get("demo_log") or row.get("error"))
                if err_sample:
                    item["error"] = err_sample
                count = row.get("log_count")
                if isinstance(count, int | float) and not isinstance(count, bool) and math.isfinite(count):
                    item["logCount"] = int(count)
                if len(item) > 1:
                    items.append(item)
            raw_trace_summary = _markdown_text_value(analysis.get("trace_summary"))
            summary = raw_trace_summary["content"] if raw_trace_summary else ""
            if not items and not summary:
                missing_panels.append("trace")
                continue
            if not readable(comp, scope, omitted_count=len(items) or 1):
                continue
            data: dict[str, Any] = {"items": items}
            if merged_summary := _evidence_summary(summary, panel, summary_notes.get("incident_id")):
                data["summary"] = _markdown_text_value(
                    {**raw_trace_summary, "content": merged_summary} if raw_trace_summary else merged_summary
                )
            cards.append(
                {
                    "card_type": "alert_trace",
                    "title": "Trace 分析",
                    "data": data,
                    "query_context": scope,
                }
            )
            summary_notes["trace_count"] = len(items)

        elif comp == "log":
            panel = tools.get("logs_analysis") if isinstance(tools.get("logs_analysis"), dict) else {}
            rows = panel.get("logs_from_alerts") if isinstance(panel.get("logs_from_alerts"), list) else []
            scope = _panel_scope(panel, rows, "index_set_id")
            if not scope:
                missing_panels.append("log")
                continue
            items = []
            for idx, row in enumerate(rows[:10]):
                if not isinstance(row, dict):
                    continue
                item: dict[str, Any] = {"id": str(row.get("id") or f"log-{idx + 1}")}
                if isinstance(row.get("pattern"), str) and row["pattern"].strip():
                    item["pattern"] = row["pattern"].strip()
                sample = _sample_to_text(row.get("demo_log") or row.get("sample"))
                if sample:
                    item["sample"] = sample
                count = row.get("log_count")
                if isinstance(count, int | float) and not isinstance(count, bool) and math.isfinite(count):
                    item["logCount"] = int(count)
                if len(item) > 1:
                    items.append(item)
            if not items:
                missing_panels.append("log")
                continue
            if not readable(comp, scope, omitted_count=len(items)):
                continue
            data = {"items": items}
            raw_log_summary = _markdown_text_value(analysis.get("logs_summary"))
            if merged_summary := _evidence_summary(
                raw_log_summary["content"] if raw_log_summary else "", panel, summary_notes.get("incident_id")
            ):
                data["summary"] = _markdown_text_value(
                    {**raw_log_summary, "content": merged_summary} if raw_log_summary else merged_summary
                )
            cards.append(
                {
                    "card_type": "alert_log",
                    "title": "日志聚类分析",
                    "data": data,
                    "query_context": scope,
                }
            )
            summary_notes["log_count"] = len(items)

        elif comp == "event":
            panel = tools.get("events_analysis") if isinstance(tools.get("events_analysis"), dict) else {}
            groups = []
            for grp_idx, (grp_key, grp_val) in enumerate(panel.items()):
                rows = grp_val.get("items") if isinstance(grp_val, dict) else grp_val
                if not isinstance(rows, list) or not rows:
                    continue
                grp_items = []
                for item_idx, row in enumerate(rows[:10]):
                    if not isinstance(row, dict):
                        continue
                    evt: dict[str, Any] = {"id": str(row.get("id") or f"{grp_key}-{item_idx + 1}")}
                    for src_k, dst_k in (
                        ("title", "title"),
                        ("name", "title"),
                        ("event_name", "eventName"),
                        ("eventName", "eventName"),
                        ("reason", "reason"),
                        ("event_content", "reason"),
                        ("description", "reason"),
                    ):
                        if dst_k not in evt and isinstance(row.get(src_k), str) and row[src_k].strip():
                            evt[dst_k] = row[src_k].strip()
                    when = row.get("time") or row.get("dtEventTime")
                    if when is not None and str(when).strip():
                        evt["time"] = str(when).strip()
                    if len(evt) > 1:
                        grp_items.append(evt)
                if grp_items:
                    total = (
                        grp_val.get("total")
                        if isinstance(grp_val, dict) and isinstance(grp_val.get("total"), int)
                        else len(rows)
                    )
                    grp_title, grp_source = _resolve_event_group_meta(grp_key, grp_val)
                    grp_entry: dict[str, Any] = {
                        "id": str(grp_key),
                        "title": grp_title,
                        "items": grp_items,
                        "total": total,
                    }
                    if grp_source:
                        grp_entry["source"] = grp_source
                    groups.append(grp_entry)
            if not groups:
                missing_panels.append("event")
                continue
            data = {"groups": groups}
            if evt_summary := _markdown_text_value(analysis.get("events_summary")):
                data["summary"] = evt_summary
            cards.append({"card_type": "alert_event", "title": "事件分析", "data": data})
            summary_notes["event_groups"] = len(groups)

    errors = (
        {
            "panel_errors": panel_errors,
            "panel_notices": panel_notices,
            "hint": format_panel_permission_reply(panel_notices, panel_errors) or panel_permission_hint(panel_errors),
        }
        if panel_errors
        else {}
    )
    if not cards and panel_errors:
        # 资源权限失败时不能按无分析结果处理，否则直查会错误触发原始数据补查。
        # 仅有不支持的索引集时不续查。混合报告仍允许用户恢复其他面板的权限后重试。
        status = next(
            reason
            for reason in ("permission_denied", "authorization_unavailable", "unsupported_log_index_set")
            if reason in panel_errors.values()
        )
        return {
            "status": status,
            **errors,
            "missing_panels": missing_panels,
            "cards": [],
        }
    if not cards:
        return {
            "status": "no_precomputed_analysis",
            "cards": [],
            "missing_panels": missing_panels,
            "running_panels": [],
            "hint": "分析结果中不包含所选面板数据，请调用监控查询工具实时查证。",
        }
    if incident and not is_mock and summary_notes.get("reuse_method") != "workspace":
        verified_derivation = _verified_incident_derivation(
            analysis,
            components=components,
            cards=cards,
            panel_errors=panel_errors,
            resource_permission=resource_permission,
        )
        if verified_derivation is not None:
            derivation_notes, derivation_scopes = verified_derivation
            for card in cards:
                if card.get("card_type") == "alert_conclusion":
                    card["query_context"] = {
                        **(card.get("query_context") or {}),
                        "derivation_notes": derivation_notes,
                        "derivation_scopes": derivation_scopes,
                    }
                    break
    if components == ["report"] and panel_notices:
        conclusion_card = next((c for c in cards if c.get("card_type") == "alert_conclusion"), None)
        fields = (conclusion_card.get("data") or {}).get("fields") if isinstance(conclusion_card, dict) else None
        if isinstance(fields, list):
            single_url = (
                sanitize_apply_url(panel_notices[0].get("apply_url"))
                if len(panel_notices) == 1 and panel_notices[0].get("reason") == "permission_denied" and not is_mock
                else ""
            )
            if single_url:
                restricted_value: Any = {
                    "content": format_panel_notice_card_text(panel_notices[0], clickable=True),
                    "interaction": {"type": "link", "target": single_url},
                }
            else:
                restricted_value = (
                    "；".join(format_panel_notice_card_text(item, clickable=False) for item in panel_notices) + "。"
                )
            fields.append({"label": "受限证据：", "value": restricted_value})
    rows = [row for row in related.values() if row is not None]
    if rows and components == ["report"] and len(cards) < MAX_CARDS_PER_TURN:
        cards.insert(1, {"card_type": "alert_list", "title": "关联告警", "data": {"result": {"alerts": rows}}})
    return {
        "status": "ready",
        "cards": cards,
        **errors,
        "missing_panels": missing_panels,
        "running_panels": [],
        "is_mock": is_mock,
        "source_type": source_type,
        "summary": summary_notes,
    }


def _analysis_upstream_error(http_status: int | None = None) -> dict:
    return {
        "status": "alert_analysis_upstream_error",
        "hint": "暂时无法读取独立告警分析结果，可按需使用监控工具实时查证。",
        **({"upstream_http_status": http_status} if http_status else {}),
    }


def _standalone_analysis_failure(error: Exception) -> dict:
    from requests.exceptions import HTTPError, Timeout

    # APIResource wraps requests exceptions in BKAPIError. Its business code is not an HTTP status.
    current: BaseException | None = error
    while current is not None:
        if isinstance(current, DjangoPermissionDenied | PermissionDenied) or getattr(current, "status_code", 0) == 403:
            return {"status": "permission_denied", "hint": "当前用户无权读取该告警的独立分析结果。"}
        if isinstance(current, Timeout):
            return {"status": "alert_analysis_timeout", "hint": "读取独立告警分析超时，可按需使用监控工具实时查证。"}
        if isinstance(current, HTTPError) and current.response is not None:
            response = current.response
            if response.status_code == 403:
                return {
                    "status": "permission_denied",
                    "hint": "当前用户无权读取该告警的独立分析结果。",
                    "upstream_http_status": 403,
                }
            if response.status_code == 404:
                try:
                    body = response.json()
                except ValueError:
                    body = None
                # A route-level HTTP 404 must not be reported as a missing analysis task.
                if (
                    isinstance(body, dict)
                    and body.get("code") == "not_found"
                    and body.get("message") == "当前告警没有分析任务，请先发起分析"
                ):
                    return {
                        "status": "analysis_task_missing",
                        "hint": "该告警尚无独立分析任务，可按需使用监控工具实时查证。",
                        "upstream_http_status": 404,
                    }
            return _analysis_upstream_error(response.status_code)
        current = current.__cause__
    return _analysis_upstream_error()


def _report_completion(raw: dict) -> tuple[str, datetime] | None:
    """只提取已校验主体的正式独立任务信息，不透传任务标识或上游文本。"""
    source = raw.get("source")
    if (
        raw.get("schema_version") != "1.0"
        or raw.get("is_mock") is not False
        or not isinstance(source, dict)
        or source.get("type") != "alert_analysis"
        or not isinstance(raw.get("analysis_id"), str)
        or not re.fullmatch(r"alert-v1-[a-f0-9]{32}", raw["analysis_id"])
    ):
        return None
    stamp = raw.get("completed_at")
    if not isinstance(stamp, str) or len(stamp) > 40:
        return None
    try:
        completed = datetime.fromisoformat(stamp)
        if completed.tzinfo is None:
            return None
        completed = completed.astimezone(timezone(timedelta(hours=8)))
    except (ValueError, OverflowError):
        return None
    trigger = source.get("trigger_type")
    label = {"auto": "自动分析", "manual": "手动分析"}.get(trigger) if isinstance(trigger, str) else None
    return label or "独立分析", completed


def _report_note(completion: tuple[str, datetime], data: dict) -> str:
    label, completed = completion
    note = f"{label}报告完成于北京时间 {completed:%Y-%m-%d %H:%M:%S}。"
    # 完成时间不是证据截止时间，只提示可核实的后续变化。
    start, end, _, latest = alert_event_times(data)
    completed_at = completed.timestamp()
    if not start or start > completed_at:
        return note
    if data["status"] == "RECOVERED" and end and completed_at < end:
        return note + "报告完成后，监控记录到告警恢复。"
    if latest and completed_at < latest:
        return note + "报告完成后，监控还记录到新的告警事件。"
    return note


def _trigger_note(severity, target_type) -> str:
    level = {1: "致命", 2: "预警", 3: "提醒"}.get(severity) if type(severity) is int else None
    target = _TARGET_LABELS.get(target_type) if isinstance(target_type, str) else None
    facts = []
    if level:
        facts.append(f"告警级别为{level}")
    if target:
        facts.append(f"最近一次事件的监控对象是 {target}")
    return "，".join(facts) + "。" if facts else ""


def _fetch_standalone_alert_analysis(
    *,
    alert_id: str,
    bk_biz_id: int,
    components: list[str],
    username: str = "",
    manual: tuple[str, str] | None = None,
    member_lookup=None,
    resource_permission=None,
) -> dict:
    """优先独立分析。仅实名用户查询报告或结论时允许复用故障分析或关联摘要。"""
    from opentelemetry import trace

    mock_enabled = bool(getattr(settings, "AI_WHALE_ALERT_ANALYSIS_MOCK_ENABLED", False))
    params: dict[str, Any] = {"bk_biz_id": bk_biz_id, "alert_id": alert_id}
    if username:
        params["bk_username"] = username
    if manual:
        if mock_enabled or not username or manual[0] not in {"start", "progress"} or not manual[1]:
            return {"status": "manual_unavailable", "hint": "无法在当前上下文中执行手动分析。"}
        params["request_key" if manual[0] == "start" else "analysis_id"] = manual[1]
    elif username and not mock_enabled and components in (["report"], ["conclusion"]):
        # 两版网关分别返回故障分析结果和关联摘要，仅在用户主动读取报告或结论时请求。
        params.update(include_incident=True, include_incident_context=True)
    if mock_enabled:
        params["mock"] = True
        scenario = str(getattr(settings, "AI_WHALE_ALERT_ANALYSIS_MOCK_SCENARIO", "full") or "full").strip()
        if scenario:
            params["mock_scenario"] = scenario

    tracer = trace.get_tracer("bkmonitor.ai_whale")
    with tracer.start_as_current_span(
        "ai_whale.alert_analysis.lookup", record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            from core.drf_resource import api

            started = time.monotonic()
            try:
                if manual and manual[0] == "start":
                    raw = api.bk_incident.start_alert_analysis(**params)
                else:
                    try:
                        raw = api.bk_incident.get_alert_analysis_result(**params)
                    except Exception as error:
                        # 旧网关可能不接受新增参数。仅对带该参数的只读请求降级一次。
                        if (
                            "include_incident" not in params
                            or _standalone_analysis_failure(error).get("upstream_http_status") != 400
                        ):
                            raise
                        params.pop("include_incident")
                        params.pop("include_incident_context")
                        raw = api.bk_incident.get_alert_analysis_result(**params)
            finally:
                span.set_attribute("bk.alert_analysis.upstream_seconds", time.monotonic() - started)
        except Exception as error:
            result = _standalone_analysis_failure(error)
            logger.info("Standalone alert analysis lookup failed: %s", result["status"])
        else:
            source = raw.get("source") if isinstance(raw, dict) else None
            # 非主动请求的故障面板不能用于资源鉴权或展示，包括旧网关降级重试的响应。
            if (
                isinstance(source, dict)
                and source.get("type") == "incident_analysis"
                and not params.get("include_incident")
            ):
                return _analysis_upstream_error()
            if manual and (
                not isinstance(source, dict)
                or source.get("type") != "alert_analysis"
                or source.get("trigger_type") != "manual"
                or raw.get("schema_version") != "1.0"
                or raw.get("is_mock") is not False
                or not re.fullmatch(r"alert-v1-[a-f0-9]{32}", str(raw.get("analysis_id") or ""))
                or (manual[0] == "progress" and raw["analysis_id"] != manual[1])
            ):
                return _analysis_upstream_error()
            # Legacy responses may omit is_mock; reject explicit mock or invalid markers before projection.
            if (
                not mock_enabled
                and isinstance(raw, dict)
                and (
                    ("is_mock" in raw and raw["is_mock"] is not False)
                    or (isinstance(source, dict) and source.get("type") == "mock")
                )
            ):
                result = {
                    "status": "unexpected_mock_result",
                    "hint": "真实告警分析查询返回了测试数据或无效来源标记，已停止展示，请检查分析服务配置。",
                }
            else:
                result = project_alert_analysis_result(
                    raw,
                    components=components,
                    alert_id=alert_id,
                    member_lookup=member_lookup,
                    resource_permission=resource_permission,
                )
                if manual and result["status"] == "running":
                    result["analysis_id"] = raw["analysis_id"]
                if manual and manual[0] == "start":
                    # 任务已确认但没有可展示的面板时，也应允许下次主动分析。
                    result["_submission_confirmed"] = result["status"] != "alert_analysis_subject_mismatch" and raw.get(
                        "status"
                    ) in ("pending", "running", "succeeded", "failed")
                    if result.get("panel_errors") and result["status"] in {
                        "permission_denied",
                        "authorization_unavailable",
                    }:
                        # 幂等重放可能直接返回已完成的报告。任务号只进服务端回执，不进工具错误消息。
                        result["_submission_analysis_id"] = raw["analysis_id"]
                if result.get("source_type") in {"incident_analysis", "incident_context"}:
                    if not params.get("include_incident"):
                        result = _analysis_upstream_error()
                    else:
                        span.set_attribute("bk.alert_analysis.source_type", result["source_type"])
                elif not mock_enabled and result["status"] in {"ready", "alert_analysis_failed"}:
                    if completion := _report_completion(raw):
                        result["_completion"] = completion
        status = result["status"]
        span.set_attribute("bk.alert_analysis.status", status)
        if http_status := result.get("upstream_http_status"):
            span.set_attribute("http.response.status_code", http_status)
        if status not in {"ready", "running", "no_precomputed_analysis", "analysis_task_missing"}:
            span.set_attribute("error.type", status)
            span.set_status(trace.StatusCode.ERROR)
        return result


def _verified_members(members, document, biz, tenant):
    """只公开同租户、同业务的告警。恢复中状态只展示文字，不伪造列表状态。"""
    ids = [item for item in members if len(item) > 10 and not item.startswith("0")]
    if not ids:
        return {}
    try:
        docs = []
        for start in range(0, len(ids), 100):
            docs.extend(
                document.mget(
                    ids=ids[start : start + 100],
                    fields=[
                        "id",
                        "bk_tenant_id",
                        "event.bk_biz_id",
                        "alert_name",
                        "severity",
                        "status",
                        "extra_info.is_recovering",
                        "begin_time",
                    ],
                )
                or []
            )
    except Exception as error:
        logger.info("Related alert details unavailable: %s", type(error).__name__)
        return {}
    requested = set(ids)
    verified = {}
    for doc in docs:
        try:
            aid = str(doc.id)
            if aid not in requested or not _matches_scope(doc, biz, tenant):
                continue
            status = getattr(doc, "status_detail", None) or doc.status
            if str(status).lower() in _UNSUPPORTED_STATUSES:
                verified[aid] = None
                continue
            begin = doc.begin_time
            row = {
                "id": aid,
                "title": doc.alert_name,
                "severity": doc.severity,
                "status": status,
                "begin_time": begin.isoformat() if isinstance(begin, datetime) else begin,
                "fields": {"告警 ID": aid},
            }
            data, _ = normalize_alert_list_data(alerts=[row])
            verified[aid] = data["result"]["alerts"][0]
        except (AttributeError, TypeError, ValueError, OverflowError):
            continue
    return {aid: verified[aid] for aid in ids if aid in verified}


def _matches_scope(doc, biz, tenant):
    current_tenant = getattr(doc, "bk_tenant_id", None)
    if current_tenant and current_tenant != tenant:
        return False
    if not current_tenant and getattr(settings, "ENABLE_MULTI_TENANT_MODE", False):
        return False
    return normalize_bk_biz_id(getattr(getattr(doc, "event", None), "bk_biz_id", None)) == biz


def load_and_project_alert_diagnosis(
    *,
    alert_id: str,
    bk_biz_id: Any,
    components: list[str],
    tenant_id: str,
    username: str = "",
    manual: ManualAlertSubmission | tuple[str, str] | None = None,
    resource_permission=None,
) -> dict:
    """Read the authorized alert and project existing analysis into scoped cards."""
    req_biz = normalize_bk_biz_id(bk_biz_id)
    if req_biz is None:
        return {"status": "permission_denied", "hint": "当前会话缺少有效的业务空间权限，无法读取告警诊断。"}
    if not isinstance(alert_id, str) or not _ALERT_ID_RE.fullmatch(alert_id.strip()):
        return {"status": "invalid_alert_id", "hint": "告警 ID 必须为纯数字字符串，请核对后重试。"}
    clean_alert_id = alert_id.strip()
    mock_enabled = bool(getattr(settings, "AI_WHALE_ALERT_ANALYSIS_MOCK_ENABLED", False))

    try:
        from ai_agent.services.direct_trace import alert_timing_span
        from bkmonitor.documents import AlertDocument
    except Exception as error:
        logger.warning("Alert diagnosis dependencies unavailable: %s", type(error).__name__)
        return _analysis_upstream_error()

    alert_doc = None
    # Production ES alert IDs encode a 10-digit Unix timestamp prefix (>= 10**10); short numeric IDs
    # (e.g. mock IDs) would compute a 1970-01 index range and fail across hundreds of monthly indices.
    if len(clean_alert_id) > 10 and not clean_alert_id.startswith("0"):
        # mget filters _source and keeps the latest copy during daily reindexing.
        started = time.monotonic()
        try:
            docs = AlertDocument.mget(
                ids=[clean_alert_id],
                fields=[
                    "id",
                    "bk_tenant_id",
                    "event.bk_biz_id",
                    "event.target_type",
                    "alert_name",
                    "severity",
                    "status",
                    "extra_info.is_recovering",
                    *_TIMELINE_FIELDS,
                ],
            )
            if docs:
                (alert_doc,) = docs
        except Exception as error:
            logger.warning("Alert document lookup failed: %s", type(error).__name__)
            return {"status": "alert_lookup_failed", "hint": "暂时无法读取告警详情，请稍后重试。"}
        finally:
            alert_timing_span().set_attribute("bk.alert_analysis.document_seconds", time.monotonic() - started)
    if not alert_doc:
        if mock_enabled and not manual:
            standalone = _fetch_standalone_alert_analysis(
                alert_id=clean_alert_id, bk_biz_id=req_biz, components=components, username=username
            )
            if standalone["status"] not in {"no_precomputed_analysis", "analysis_task_missing"}:
                return standalone
        return {"status": "not_found", "hint": f"未找到告警 {clean_alert_id}，请确认告警 ID 是否正确。"}

    event = getattr(alert_doc, "event", None)
    if str(getattr(alert_doc, "id", "")) != clean_alert_id or not _matches_scope(alert_doc, req_biz, tenant_id):
        return {"status": "permission_denied", "hint": "当前业务空间无权查看该告警的诊断信息。"}

    alert_summary = {
        "alert_id": clean_alert_id,
        "alert_name": str(getattr(alert_doc, "alert_name", "") or ""),
        "severity": getattr(alert_doc, "severity", None),
        "status": str(getattr(alert_doc, "status", "") or ""),
    }
    for key in ("begin_time", "end_time"):
        value = getattr(alert_doc, key, None)
        if isinstance(value, datetime):
            value = (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()
        if type(value) in (int, str):
            alert_summary[key] = value

    submission = manual if isinstance(manual, ManualAlertSubmission) else None
    if submission:
        if mock_enabled:
            return {"status": "manual_unavailable"}
        try:
            key = submission.reserve(tenant_id=tenant_id, username=username, bk_biz_id=req_biz, alert_id=clean_alert_id)
        except Exception as error:
            logger.warning("Cannot reserve manual alert submission: %s", type(error).__name__)
            return {"status": "manual_submission_unavailable", "hint": "暂时无法保存分析请求，请稍后重试。"}
        manual = ("start", key)

    standalone = _fetch_standalone_alert_analysis(
        alert_id=clean_alert_id,
        bk_biz_id=req_biz,
        components=components,
        username=username,
        member_lookup=lambda ids: _verified_members(ids, AlertDocument, req_biz, tenant_id),
        resource_permission=resource_permission,
        **({"manual": manual} if manual else {}),
    )
    if manual and manual[0] == "start":
        confirmed = standalone.pop("_submission_confirmed", False)
        confirmed_id = standalone.pop("_submission_analysis_id", "")
        if submission:
            submission.confirmed = confirmed
            submission.confirmed_analysis_id = confirmed_id
    if standalone["status"] in {
        "permission_denied",
        "alert_analysis_subject_mismatch",
        "authorization_unavailable",
        "unsupported_log_index_set",
    }:
        return standalone

    timeline_data = {
        "id": clean_alert_id,
        "bk_biz_id": req_biz,
        "status": getattr(alert_doc, "status_detail", alert_summary["status"]),
        **{key: getattr(alert_doc, key, None) for key in _TIMELINE_FIELDS},
    }
    completion = standalone.pop("_completion", None)
    if standalone["status"] == "ready" and completion:
        alert_summary["report_note"] = _report_note(completion, timeline_data)

    # Only the verified document supplies timestamps. Missing analysis never triggers a new task.
    if (
        not mock_enabled
        and not manual
        and components == ["report"]
        and (
            standalone["status"]
            in {"no_precomputed_analysis", "analysis_task_missing", "running", "alert_analysis_timeout"}
            or standalone.get("source_type") in {"incident_context", "incident_analysis"}
            or (standalone["status"] == "alert_analysis_failed" and completion is not None)
            or (
                standalone["status"] == "alert_analysis_upstream_error"
                and standalone.get("upstream_http_status") in {500, 502, 503, 504}
            )
        )
    ):
        if timeline := alert_timeline(timeline_data, alert_id=clean_alert_id, bk_biz_id=req_biz):
            alert_summary["status"] = timeline_data["status"]
            alert_summary["timeline"] = timeline
            if note := _trigger_note(alert_summary["severity"], getattr(event, "target_type", None)):
                alert_summary["trigger_note"] = note
    standalone["alert_summary"] = alert_summary
    return standalone

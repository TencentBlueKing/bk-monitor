"""为小鲸保留 APM 返回的 Span 状态和样本范围。"""

from collections import Counter
from collections.abc import Callable
from copy import deepcopy
import re

# 与 semconv.constants.SpanStatusCode 对齐。不能从耗时、Apdex 或异常文本推断状态。
_STATUS_NAMES = {0: "UNSET", 1: "OK", 2: "ERROR"}
_STATUS_HINT = "status.code：0 未设置，1 正常，2 异常，其他或缺失为未知。耗时高或 Apdex 不满意不代表调用失败。"
_MAX_DIAG_TEXT = 160
_MAX_ERROR_EVENTS = 2
_MAX_DIAG_ATTRS = 6
_DIAGNOSTIC_ATTR_KEYS = (
    "error.type",
    "error.code",
    "error.message",
    "exception.type",
    "exception.message",
    "http.status_code",
    "http.response.status_code",
    "http.response.code",
    "http.response.code_text",
    "http.response.message",
    "http.response.errors",
    "rpc.grpc.status_code",
    "db.system",
    "db.name",
    "db.operation",
    "net.peer.name",
    "peer.service",
    "query-storage-status",
    "query-storage-missing",
    "partial-reasons",
    "datasource",
    "data_source",
    "result_table",
    "table_id",
    "index_set_id",
)
_STORAGE_SUMMARY_KEYS = ("cluster", "table_id_list", "vm_rt_list", "datasource", "table_id")
_UNSAFE_TEXT_RE = re.compile(
    r"(?i)(?:traceback\s*\(most recent call last\)|\b(?:select|insert|update|delete|drop|union)\b.+\bfrom\b|"
    r"[a-z][a-z0-9+.-]*://[^\s\"']*:[^\s\"']*@)"
)


def span_status_code(row):
    status = row.get("status")
    nested = status.get("code") if isinstance(status, dict) else None
    code = row.get("status.code", nested)
    if type(code) not in (str, int) or code not in (0, 1, 2, "0", "1", "2"):
        return None
    if isinstance(status, dict) and "code" in status and str(nested) != str(code):
        return None
    return int(code)


def span_status_name(row):
    return _STATUS_NAMES.get(span_status_code(row), "UNKNOWN")


def _clean_short_text(value) -> str:
    if not isinstance(value, str):
        return ""
    from ai_agent.services.tool_presentation import sanitize_value

    cleaned = sanitize_value(value)
    if not isinstance(cleaned, str):
        return ""
    compact = " ".join(cleaned.split())
    if not compact or _UNSAFE_TEXT_RE.search(compact):
        return ""
    return compact[:_MAX_DIAG_TEXT]


def _clean_scalar(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return value
    if isinstance(value, str):
        return _clean_short_text(value) or None
    return None


def _clean_attr_value(key: str, value):
    scalar = _clean_scalar(value)
    if scalar is not None:
        return scalar
    if isinstance(value, list) and value:
        # 仅允许短标量列表或受控存储覆盖摘要（如 query-storage-missing），拒绝任意嵌套对象。
        items = []
        for entry in value[:3]:
            if (elem := _clean_scalar(entry)) is not None:
                items.append(str(elem))
            elif key == "query-storage-missing" and isinstance(entry, dict):
                parts = []
                for sub_key in _STORAGE_SUMMARY_KEYS:
                    sub_val = entry.get(sub_key)
                    if isinstance(sub_val, str) and (txt := _clean_short_text(sub_val)):
                        parts.append(f"{sub_key}={txt}")
                    elif isinstance(sub_val, list) and sub_val:
                        sub_items = [t for v in sub_val[:5] if isinstance(v, str) and (t := _clean_short_text(v))]
                        if sub_items:
                            parts.append(f"{sub_key}=[{','.join(sub_items)}]")
                if parts:
                    items.append("; ".join(parts))
        joined = " | ".join(items)
        return joined[:_MAX_DIAG_TEXT] if joined else None
    return None


def _span_app_name(row: dict) -> str:
    resource = row.get("resource") if isinstance(row.get("resource"), dict) else {}
    for candidate in (
        row.get("bk_app_name"),
        row.get("app_name"),
        row.get("resource.bk.app_name"),
        row.get("resource.bk_app_name"),
        resource.get("bk.app_name"),
        resource.get("bk_app_name"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


def _allow_diagnostics(row: dict, app_name: str) -> bool:
    if row.get("permission") is False:
        return False
    span_app = _span_app_name(row)
    if app_name and span_app and span_app != app_name:
        return False
    return True


def _redact_unauthorized_span(row: dict, app_name: str) -> dict:
    """对跨应用或无权限的原始 Span 仅保留统计与结构字段；授权 Span 也做凭据脱敏。"""
    if not isinstance(row, dict):
        return row
    if not _allow_diagnostics(row, app_name):
        safe = {
            key: row[key]
            for key in ("span_id", "parent_span_id", "trace_id", "start_time", "elapsed_time")
            if key in row
        }
        code = span_status_code(row)
        if code is not None:
            safe["status"] = {"code": code}
        if row.get("permission") is False:
            safe["permission"] = False
        return safe
    from ai_agent.services.tool_presentation import sanitize_value

    return sanitize_value(row)


def _status_message(row: dict) -> str:
    status = row.get("status")
    nested = status.get("message") if isinstance(status, dict) else None
    flat = row.get("status.message")
    if isinstance(flat, str) and isinstance(nested, str) and flat.strip() and nested.strip() and flat != nested:
        return ""
    return _clean_short_text(flat if isinstance(flat, str) and flat.strip() else nested)


def _error_events(row: dict) -> list[dict]:
    events = row.get("events")
    if not isinstance(events, list):
        return []
    out = []
    for event in events:
        if not isinstance(event, dict):
            continue
        name = _clean_short_text(event.get("name"))
        attrs = event.get("attributes") if isinstance(event.get("attributes"), dict) else {}
        extracted = {}
        for attr_key in ("exception.type", "exception.message", "error.message", "error.type"):
            raw = event.get(attr_key, attrs.get(attr_key))
            if txt := _clean_short_text(raw):
                extracted[attr_key] = txt
        if not extracted and name.lower() not in {"exception", "error"}:
            continue
        entry = {}
        if name:
            entry["name"] = name
        entry.update(extracted)
        if entry:
            out.append(entry)
        if len(out) >= _MAX_ERROR_EVENTS:
            break
    return out


def _diagnostic_attributes(row: dict) -> dict:
    nested = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
    out = {}
    for key in _DIAGNOSTIC_ATTR_KEYS:
        raw = row.get(f"attributes.{key}", nested.get(key))
        if raw is None:
            continue
        cleaned = _clean_attr_value(key, raw)
        if cleaned is not None and cleaned != "":
            out[key] = cleaned
        if len(out) >= _MAX_DIAG_ATTRS:
            break
    return out


def _sample(row, *, include_diagnostics: bool = False, app_name: str = ""):
    from ai_agent.services.tool_presentation import sanitize_value

    allowed = _allow_diagnostics(row, app_name)
    resource = row.get("resource")
    code = span_status_code(row)
    raw_service = (
        row.get("resource.service.name", resource.get("service.name") if isinstance(resource, dict) else None)
        if allowed
        else None
    )
    raw_span_name = row.get("span_name") if allowed else None
    fields = {
        "spanId": row.get("span_id"),
        "traceId": row.get("trace_id"),
        "serviceName": sanitize_value(raw_service) if isinstance(raw_service, str) else raw_service,
        "spanName": sanitize_value(raw_span_name) if isinstance(raw_span_name, str) else raw_span_name,
        "start_time": row.get("start_time"),
        "duration_us": row.get("elapsed_time"),
        "status_code": code,
    }
    if row.get("parent_span_id") and row["parent_span_id"] != "0000000000000000":
        fields["parentSpanId"] = row["parent_span_id"]
    if "status.code" in row or "status" in row:
        fields["status_name"] = span_status_name(row)
    result = {
        key: value[:160] if isinstance(value, str) else value
        for key, value in fields.items()
        if type(value) in (str, float, int)
    }
    if not allowed:
        result["cross_app"] = True
        return result
    if include_diagnostics:
        if msg := _status_message(row):
            result["status_message"] = msg
        if events := _error_events(row):
            result["error_events"] = events
        if attrs := _diagnostic_attributes(row):
            result["diagnostic_attributes"] = attrs
    return result


def _strip_diagnostics(sample: dict) -> dict:
    return {
        key: value
        for key, value in sample.items()
        if key not in {"status_message", "error_events", "diagnostic_attributes"}
    }


def _counts(spans):
    counts = Counter(span_status_code(row) for row in spans)
    return {
        "status_hint": _STATUS_HINT,
        "span_count": len(spans),
        "ok_count": counts[1],
        "error_count": counts[2],
        "unset_count": counts[0],
        "unknown_count": counts[None],
    }


def trace_detail_summary(data: dict, *, app_name: str = "") -> dict | None:
    if not isinstance(data, dict) or any(data.get(key) for key in ("is_partial", "error", "isError")):
        return None
    rows = data.get("trace_data")
    if not isinstance(rows, list):
        return None
    spans = [row for row in rows if isinstance(row, dict)]
    if not spans:
        return None
    span_ids = {row["span_id"] for row in spans if isinstance(row.get("span_id"), str) and row["span_id"]}
    children = [
        row
        for row in spans
        if isinstance(row.get("parent_span_id"), str)
        and row["parent_span_id"] in span_ids
        and type(row.get("elapsed_time")) in (int, float)
        and row["elapsed_time"] >= 0
    ]
    slowest = sorted(children, key=lambda row: row["elapsed_time"], reverse=True)[:8]

    # 仅显式无父节点的 Span 可作为入口候选。缺失父 Span 可能是采样造成的。
    roots = [row for row in spans if row.get("parent_span_id") in ("", "0000000000000000")]
    errors = [row for row in spans if span_status_code(row) == 2]
    return {
        **_counts(spans),
        "scope": "仅统计本次详情返回的 Span，不推断缺失的调用。",
        "root_samples": [_sample(row, app_name=app_name) for row in roots[:3]],
        "error_samples": [_sample(row, include_diagnostics=True, app_name=app_name) for row in errors[:5]],
        "slowest_children": [_sample(row, app_name=app_name) for row in slowest],
    }


def annotate_trace_result(tool_name, data, *, app_name=""):
    """在过滤和权限裁剪后统计状态，剥离跨应用/无权限原始 Span 敏感内容。"""
    if not isinstance(data, dict) or data.get("error") or data.get("isError"):
        return data
    if tool_name == "get_trace_detail":
        raw_rows = data.get("trace_data")
        safe_rows = (
            [_redact_unauthorized_span(row, app_name) for row in raw_rows] if isinstance(raw_rows, list) else raw_rows
        )
        summary = trace_detail_summary(data, app_name=app_name)
        if not summary:
            return {**data, "trace_data": safe_rows} if isinstance(raw_rows, list) and raw_rows else data
        if app_name:
            summary["app_name"] = app_name
        return {**data, "trace_data": safe_rows, "trace_summary": summary}
    if tool_name == "search_spans" and isinstance(data.get("data"), list):
        spans = [row for row in data["data"] if isinstance(row, dict)]
        summary = {
            **_counts(spans),
            "scope": "仅统计本页返回的 Span 样本，不能推断整条调用链的错误数、父子关系或根因。",
        }
        safe_rows = [_redact_unauthorized_span(row, app_name) for row in data["data"]]
        return {**data, "data": safe_rows, "trace_summary": summary}
    if tool_name == "get_span_detail" and (
        "span_id" in data or isinstance(data.get("status"), dict) or "status.code" in data
    ):
        summary = {
            "status_hint": _STATUS_HINT,
            "span": _sample(data, include_diagnostics=True, app_name=app_name),
            "scope": "仅限本次查询的单个 Span。",
        }
        safe_data = _redact_unauthorized_span(data, app_name)
        return {**safe_data, "trace_summary": summary}
    return data


def compact_trace_result(result: dict, fits: Callable[[dict], bool]) -> dict | None:
    """属性或事件过大时，仅保留状态、范围和可核对的有限样本。"""
    data = result["data"]
    summary = data.get("trace_summary")
    if not isinstance(summary, dict):
        return None
    summary = deepcopy(summary)
    if result["tool_name"] == "search_spans" and isinstance(data.get("data"), list):
        # 返回顺序未必按状态排序。列表被截断时仍保留前面未展示的错误证据。
        spans = [row for row in data["data"] if isinstance(row, dict)]
        summary = {**summary, "samples": [_sample(row) for row in spans[:8]]}
        errors = [row for row in spans[8:] if span_status_code(row) == 2]
        if errors:
            summary["error_samples"] = [_sample(row) for row in errors[:5]]
    view = {**result, "data": {"trace_summary": summary}, "truncated": True}
    if fits(view):
        return view
    # 模型的预算可能比宿主更小。先缩减样本条数，再剥离诊断详情，最后退到状态计数。
    for strip_diag, size in ((False, 3), (False, 1), (True, 3), (True, 1), (True, 0)):
        smaller = {}
        for key, value in summary.items():
            if isinstance(value, list):
                trimmed = value[:size]
                if strip_diag:
                    trimmed = [_strip_diagnostics(item) if isinstance(item, dict) else item for item in trimmed]
                smaller[key] = trimmed
            elif key == "span" and isinstance(value, dict) and strip_diag:
                smaller[key] = _strip_diagnostics(value)
            else:
                smaller[key] = value
        view["data"] = {"trace_summary": smaller}
        if fits(view):
            return view
    return None

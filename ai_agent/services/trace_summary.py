"""为小鲸保留 APM 返回的 Span 状态和样本范围。"""

from collections import Counter
from collections.abc import Callable

# 与 semconv.constants.SpanStatusCode 对齐。不能从耗时、Apdex 或异常文本推断状态。
_STATUS_NAMES = {0: "UNSET", 1: "OK", 2: "ERROR"}
_STATUS_HINT = "status.code：0 未设置，1 正常，2 异常，其他或缺失为未知。耗时高或 Apdex 不满意不代表调用失败。"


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


def _sample(row):
    resource = row.get("resource")
    code = span_status_code(row)
    fields = {
        "spanId": row.get("span_id"),
        "traceId": row.get("trace_id"),
        "serviceName": row.get(
            "resource.service.name", resource.get("service.name") if isinstance(resource, dict) else None
        ),
        "spanName": row.get("span_name"),
        "start_time": row.get("start_time"),
        "duration_us": row.get("elapsed_time"),
        "status_code": code,
    }
    if row.get("parent_span_id") and row["parent_span_id"] != "0000000000000000":
        fields["parentSpanId"] = row["parent_span_id"]
    if "status.code" in row or "status" in row:
        fields["status_name"] = span_status_name(row)
    return {
        key: value[:160] if isinstance(value, str) else value
        for key, value in fields.items()
        if type(value) in (str, float, int)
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


def trace_detail_summary(data: dict) -> dict | None:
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
        "root_samples": [_sample(row) for row in roots[:3]],
        "error_samples": [_sample(row) for row in errors[:5]],
        "slowest_children": [_sample(row) for row in slowest],
    }


def annotate_trace_result(tool_name, data, *, app_name=""):
    """在过滤和权限裁剪后统计状态，保留原始行供卡片和追问使用。"""
    if not isinstance(data, dict) or data.get("error") or data.get("isError"):
        return data
    if tool_name == "get_trace_detail":
        summary = trace_detail_summary(data)
        if not summary:
            return data
        if app_name:
            summary["app_name"] = app_name
    elif tool_name == "search_spans" and isinstance(data.get("data"), list):
        spans = [row for row in data["data"] if isinstance(row, dict)]
        summary = {
            **_counts(spans),
            "scope": "仅统计本页返回的 Span 样本，不能推断整条调用链的错误数、父子关系或根因。",
        }
    elif tool_name == "get_span_detail" and (
        "span_id" in data or isinstance(data.get("status"), dict) or "status.code" in data
    ):
        summary = {"status_hint": _STATUS_HINT, "span": _sample(data), "scope": "仅限本次查询的单个 Span。"}
    else:
        return data
    return {**data, "trace_summary": summary}


def compact_trace_result(result: dict, fits: Callable[[dict], bool]) -> dict | None:
    """属性或事件过大时，仅保留状态、范围和可核对的有限样本。"""
    data = result["data"]
    summary = data.get("trace_summary")
    if not isinstance(summary, dict):
        return None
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
    # 模型的预算可能比宿主更小。先保留各类样本第一条，再退到状态计数。
    for size in (1, 0):
        smaller = {key: value[:size] if isinstance(value, list) else value for key, value in summary.items()}
        view["data"] = {"trace_summary": smaller}
        if fits(view):
            return view
    return None

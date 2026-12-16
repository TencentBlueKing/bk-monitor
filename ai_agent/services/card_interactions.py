"""Server-trusted card interaction builders aligned with @blueking/ai-whale-cards@0.1.3."""

from copy import deepcopy
import json
import re
from typing import Any
from urllib.parse import urlencode

from django.conf import settings

from ai_agent.services.agent_trace import valid_trace_id
from ai_agent.services.generative_ui import normalize_bk_biz_id

_SPAN_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_APP_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,50}$")
_SAFE_SITE_PATH_RE = re.compile(r"^/(?!/)[^\s?#]*$")
_TRACE_ADD_TO_CHAT_PROMPT = {"text": "请结合这条 Trace 线索继续分析。"}
_DIMENSION_ADD_TO_CHAT_PROMPT = {"text": "请结合这个异常维度继续分析。"}
_METRIC_DIM_ADD_TO_CHAT_PROMPT = {"text": "请结合这个指标维度继续分析。"}
_MAX_SAFE_TEXT_LEN = 500


def valid_span_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_SPAN_ID_RE.fullmatch(value)) and value != "0" * 16


def valid_app_name(value: Any) -> bool:
    return isinstance(value, str) and bool(_APP_NAME_RE.fullmatch(value))


def _safe_site_prefix() -> str:
    raw = str(getattr(settings, "SITE_URL", "/") or "/").strip()
    if not _SAFE_SITE_PATH_RE.fullmatch(raw):
        return "/"
    return raw if raw.endswith("/") else f"{raw}/"


def build_trace_hash_link(*, app_name: str, trace_id: str, span_id: str = "", bk_biz_id=None) -> str:
    """Build an environment-independent in-app link for APM Trace/Span navigation."""
    clean_app = str(app_name or "").strip()
    clean_trace = str(trace_id or "").strip().lower()
    clean_span = str(span_id or "").strip().lower()
    if not valid_app_name(clean_app) or not valid_trace_id(clean_trace):
        return ""
    resolved_span = clean_span if valid_span_id(clean_span) else ""
    incident_query = {
        "type": "spanDetail" if resolved_span else "traceDetail",
        "trace_id": clean_trace,
        "span_id": resolved_span,
    }
    params = {
        "app_name": clean_app,
        "sceneMode": "trace",
        "search_type": "accurate",
        "trace_id": clean_trace,
        "incident_query": json.dumps(incident_query, separators=(",", ":")),
    }
    hash_fragment = f"#/trace/home?{urlencode(params)}"
    biz_id = normalize_bk_biz_id(bk_biz_id)
    if biz_id not in (None, 0, -1):
        return f"{_safe_site_prefix()}?bizId={biz_id}{hash_fragment}"
    return hash_fragment


def _is_safe_trace_add_to_chat(item: dict[str, Any]) -> bool:
    """0.1.3 shares addToChat across all rows in a trace item; disable if error/pattern is oversized or raw-control."""
    for key in ("error", "pattern"):
        value = item.get(key)
        if value is None:
            continue
        if (
            not isinstance(value, str)
            or len(value) > _MAX_SAFE_TEXT_LEN
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", value)
        ):
            return False
    return any(
        isinstance(item.get(key), str) and item[key].strip() for key in ("traceId", "spanId", "serviceName", "appName")
    )


def decorate_trusted_card_data(
    card_type: str, data: dict[str, Any], *, is_mock: bool = False, bk_biz_id=None
) -> dict[str, Any]:
    """Attach server-validated fieldInteractions and addToChat metadata on trusted card projections."""
    if not isinstance(data, dict):
        return data
    copied = deepcopy(data)

    if card_type == "alert_trace":
        items = copied.get("items")
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                if not is_mock:
                    app_name = str(item.get("appName") or "").strip()
                    trace_id = str(item.get("traceId") or "").strip().lower()
                    span_id = str(item.get("spanId") or "").strip().lower()
                    field_interactions: dict[str, dict[str, str]] = {}
                    if trace_target := build_trace_hash_link(app_name=app_name, trace_id=trace_id, bk_biz_id=bk_biz_id):
                        field_interactions["traceId"] = {"type": "link", "target": trace_target}
                    if valid_span_id(span_id) and (
                        span_target := build_trace_hash_link(
                            app_name=app_name, trace_id=trace_id, span_id=span_id, bk_biz_id=bk_biz_id
                        )
                    ):
                        field_interactions["spanId"] = {"type": "link", "target": span_target}
                    if field_interactions:
                        item["fieldInteractions"] = field_interactions
                if _is_safe_trace_add_to_chat(item):
                    item["addToChat"] = True
                    item["addToChatPrompt"] = dict(_TRACE_ADD_TO_CHAT_PROMPT)
        return copied

    if card_type == "alert_dimension":
        items = copied.get("items")
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("dimensions"), dict) and item["dimensions"]:
                    item["addToChat"] = True
                    item["addToChatPrompt"] = dict(_DIMENSION_ADD_TO_CHAT_PROMPT)
        return copied

    if card_type == "metric_series":
        result = copied.get("result")
        dims = result.get("dimensions") if isinstance(result, dict) else None
        if isinstance(dims, list):
            for dim in dims:
                if isinstance(dim, dict) and str(dim.get("key") or "").strip():
                    dim["addToChat"] = True
                    dim["addToChatPrompt"] = dict(_METRIC_DIM_ADD_TO_CHAT_PROMPT)
        return copied

    return copied

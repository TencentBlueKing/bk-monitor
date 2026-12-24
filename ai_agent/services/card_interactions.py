"""Server-trusted card interaction builders for @blueking/ai-whale-cards."""

from copy import deepcopy
from datetime import datetime
import json
import re
import time
from typing import Any
from urllib.parse import quote, urlencode

from django.conf import settings

from ai_agent.services.agent_trace import valid_trace_id
from ai_agent.services.generative_ui import normalize_bk_biz_id

_SPAN_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_APP_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,50}$")
_SAFE_SITE_PATH_RE = re.compile(r"^/(?!/)[^\\\s?#<>'\"\x00-\x1f\x7f]*$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_TRACE_ADD_TO_CHAT_PROMPT = {"text": "请结合这条 Trace 线索继续分析。"}
_DIMENSION_ADD_TO_CHAT_PROMPT = {"text": "请结合这个异常维度继续分析。"}
_METRIC_DIM_ADD_TO_CHAT_PROMPT = {"text": "请结合这个指标维度继续分析。"}
_MAX_SAFE_TEXT_LEN = 500
_MAX_TIMESTAMP_MS = 253_402_300_799_999  # Last millisecond of year 9999.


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


def _valid_service_name(value: Any) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 255 and not _CONTROL_CHAR_RE.search(value)


def _to_window_bound_ms(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        if not (0 < value <= _MAX_TIMESTAMP_MS):
            return None
        ms = int(value * 1000) if value < 1e11 else int(value)
        return ms if 0 < ms <= _MAX_TIMESTAMP_MS else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", text):
            return _to_window_bound_ms(float(text))
        try:
            iso = text[:-1] + "+00:00" if text.endswith("Z") else text
            dt = datetime.fromisoformat(iso)
            if dt.utcoffset() is None:
                return None
            ms = int(dt.timestamp() * 1000)
            return ms if 0 < ms <= _MAX_TIMESTAMP_MS else None
        except (ValueError, OverflowError, OSError):
            return None
    return None


def _resolve_window_ms(
    time_window: dict[str, Any] | None,
    query_args: dict[str, Any] | None = None,
) -> tuple[int, int] | None:
    for source in (time_window, query_args):
        if not isinstance(source, dict):
            continue
        start_raw = (
            source.get("start_utc")
            if source.get("start_utc") is not None
            else (source.get("start_time") if source.get("start_time") is not None else source.get("begin_time"))
        )
        end_raw = source.get("end_utc") if source.get("end_utc") is not None else source.get("end_time")
        start_ms = _to_window_bound_ms(start_raw)
        end_ms = _to_window_bound_ms(end_raw)
        if start_ms is not None and end_ms is not None and start_ms <= end_ms:
            return start_ms, end_ms
    return None


def _list_link(
    card_type: str,
    result: dict,
    bk_biz_id,
    event_query: dict | None,
    time_window: dict | None = None,
) -> str:
    if isinstance(bk_biz_id, str) and len(bk_biz_id.strip()) > 20:
        return ""
    biz_id = normalize_bk_biz_id(bk_biz_id)
    if biz_id in (None, 0, -1, -2) or abs(biz_id) > 2**53 - 1:
        return ""

    is_alert = card_type == "alert_list"
    rows = result.get("alerts" if is_alert else "items")
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        return ""
    times = [row.get("beginTime" if is_alert else "time") for row in rows]
    if not all(type(t) is int and 0 < t <= _MAX_TIMESTAMP_MS - 1000 for t in times):
        return ""

    window_bounds = _resolve_window_ms(time_window, event_query)
    if is_alert:
        ids = [row.get("id") for row in rows]
        if not all(isinstance(aid, str) and re.fullmatch(r"[0-9]{1,32}", aid) for aid in ids):
            return ""
        from_ms = max(1, min(times) - 1000)
        to_ms = max(times) + 1000
        if window_bounds is not None:
            from_ms = min(from_ms, window_bounds[0])
            to_ms = max(to_ms, window_bounds[1])
        if any(row.get("status") == "abnormal" for row in rows):
            now_ms = min(_MAX_TIMESTAMP_MS, int(time.time() * 1000))
            if now_ms > to_ms:
                to_ms = now_ms
        route = "trace/alarm-center"
        params: dict[str, int | str] = {
            "from": from_ms,
            "to": to_ms,
            "alarmType": "alert",
            "filterMode": "queryString",
            "queryString": " OR ".join(f"id : {aid}" for aid in ids),
        }
    else:
        if not isinstance(event_query, dict):
            return ""
        if window_bounds is not None:
            from_ms = min(window_bounds[0], min(times))
            to_ms = max(window_bounds[1], max(times))
            if from_ms == to_ms:
                to_ms = min(_MAX_TIMESTAMP_MS, to_ms + 1000)
        else:
            from_ms = max(1, min(times) - 1000)
            to_ms = max(times) + 1000
        params = {"from": from_ms, "to": to_ms}

        raw_app = event_query.get("app_name")
        raw_service = event_query.get("service_name")
        for raw_val in (raw_app, raw_service):
            if raw_val is not None and (not isinstance(raw_val, str) or (raw_val and not raw_val.strip())):
                return ""
        clean_app = raw_app.strip() if isinstance(raw_app, str) else ""
        clean_service = raw_service.strip() if isinstance(raw_service, str) else ""

        if clean_app and clean_service:
            if not valid_app_name(clean_app) or not _valid_service_name(clean_service):
                return ""
            route = "apm/service"
            config: dict[str, Any] = {
                "result_table_id": "builtin",
                "data_source_label": "apm",
                "data_type_label": "event",
            }
            params.update(
                {
                    "sceneId": "apm_service",
                    "sceneType": "overview",
                    "dashboardId": "service-default-event",
                    "filter-app_name": clean_app,
                    "filter-service_name": clean_service,
                }
            )
        else:
            table = event_query.get("table") if event_query.get("table") is not None else event_query.get("table_id")
            source = event_query.get("data_source_label")
            kind = event_query.get("data_type_label")
            if not isinstance(table, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,255}", table):
                return ""
            if (source, kind) not in (("custom", "event"), ("bk_monitor", "log")):
                return ""
            route = "event-explore"
            config = {"result_table_id": table, "data_source_label": source, "data_type_label": kind}

        raw_qs = event_query.get("query_string")
        if raw_qs is not None:
            if not isinstance(raw_qs, str) or len(raw_qs) > 2000 or _CONTROL_CHAR_RE.search(raw_qs):
                return ""
            clean_qs = raw_qs.strip()
            if clean_qs and clean_qs != "*":
                config["query_string"] = clean_qs
                params["filterMode"] = "queryString"
        params["targets"] = json.dumps([{"data": {"query_configs": [config]}}], separators=(",", ":"))

    return f"{_safe_site_prefix()}?bizId={biz_id}#/{route}?{urlencode(params, quote_via=quote)}"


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
    card_type: str,
    data: dict[str, Any],
    *,
    is_mock: bool = False,
    bk_biz_id=None,
    event_query: dict | None = None,
    time_window: dict | None = None,
) -> dict[str, Any]:
    """Attach server-validated interactions on trusted card projections."""
    if not isinstance(data, dict):
        return data
    copied = deepcopy(data)

    if card_type in ("alert_list", "event_records"):
        result = copied.get("result")
        if isinstance(result, dict):
            result.pop("interaction", None)
            if not is_mock and (target := _list_link(card_type, result, bk_biz_id, event_query, time_window)):
                result["interaction"] = {"type": "link", "target": target}
        return copied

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

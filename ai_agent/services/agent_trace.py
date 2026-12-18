"""Correlate a completed assistant message with the host's OpenTelemetry trace."""

import json
import re
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from django.conf import settings

AGENT_TRACE_ID_KEY = "agent_trace_id"
TRACE_ROUTE = "/trace/home"


def valid_trace_id(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{32}", value)) and value != "0" * 32


def trace_url(trace_id) -> str:
    if not valid_trace_id(trace_id):
        return ""
    base = getattr(settings, "AI_WHALE_TRACE_URL", "") or getattr(settings, "BK_MONITOR_HOST", "")
    try:
        url = urlsplit(base.strip())
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or re.search(r"[\s<>()\\]", url.netloc)
        ):
            return ""
        page_params = dict(parse_qsl(url.query))
        route, _, trace_query = url.fragment.partition("?")
        if route and route.rstrip("/") != TRACE_ROUTE:
            return ""
        trace_params = dict(parse_qsl(trace_query))
    except ValueError:
        return ""

    app = trace_params.get("app_name") or getattr(settings, "AI_WHALE_TRACE_APM_APP_NAME", "")
    biz_id = page_params.get("bizId") or str(getattr(settings, "AI_WHALE_TRACE_APM_BIZ_ID", ""))
    if not app or not re.fullmatch(r"[1-9][0-9]*", biz_id):
        return ""
    page_params["bizId"] = biz_id
    trace_params.update(
        app_name=app,
        sceneMode="trace",
        search_type="accurate",
        trace_id=trace_id,
        incident_query=json.dumps({"trace_id": trace_id, "span_id": ""}),
    )
    path = quote(url.path or "/", safe="/%:@")
    fragment = f"{TRACE_ROUTE}?{urlencode(trace_params)}"
    return urlunsplit((url.scheme, url.netloc, path, urlencode(page_params), fragment))


def trace_footer(trace_id) -> str:
    if url := trace_url(trace_id):
        return f"[查看小鲸执行链路 ↗]({url})"
    if valid_trace_id(trace_id):
        return f"小鲸执行链路 ID：`{trace_id}`"
    return ""

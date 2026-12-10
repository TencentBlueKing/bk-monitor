"""Correlate a completed assistant message with the host's OpenTelemetry trace."""

import json
import re
from urllib.parse import urlencode

from django.conf import settings

AGENT_TRACE_ID_KEY = "agent_trace_id"


def valid_trace_id(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{32}", value)) and value != "0" * 32


def trace_footer(trace_id) -> str:
    if not valid_trace_id(trace_id):
        return ""
    app = getattr(settings, "AI_WHALE_TRACE_APM_APP_NAME", "")
    biz_id = str(getattr(settings, "AI_WHALE_TRACE_APM_BIZ_ID", ""))
    if not app or not biz_id.isdecimal():
        return f"Trace ID：`{trace_id}`"
    query = urlencode(
        {
            "app_name": app,
            "sceneMode": "trace",
            "search_type": "accurate",
            "trace_id": trace_id,
            "incident_query": json.dumps({"trace_id": trace_id, "span_id": ""}),
        }
    )
    return f"[查看本轮 Trace](/?bizId={biz_id}#/trace/home?{query})"

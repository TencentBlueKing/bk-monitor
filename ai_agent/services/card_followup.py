"""Rebuild a card selection from the authenticated session's bound publication."""

import re
from datetime import datetime, timezone
from copy import deepcopy

from rest_framework.exceptions import PermissionDenied

from ai_agent.services.generative_ui import (
    GenerativeUIPublicationStore,
    normalize_bk_biz_id,
    resolve_canonical_card_type,
)

_ID = r"[0-9a-f]{32}\.[0-9]{1,2}"
_INPUT = re.compile(rf"\n\n\[卡片上下文\]\(#whale-context=(?P<ref>{_ID})\)\s*$")
_NUMERIC_ID = re.compile(r"[0-9]{1,32}")
_TRACE_ID = re.compile(r"[0-9a-fA-F]{32}")
_LABELS = {
    "alert_conclusion": "补查告警证据",
    "alert_dimension": "查询维度下的告警",
    "alert_list": "分析这条告警",
    "alert_trace": "展开 Trace 并查找最慢子调用",
    "alert_log": "查看聚类日志明细",
    "log_records": "沿用条件继续查询日志",
    "alert_event": "查询关联事件明细",
    "event_records": "查看事件发生前后",
    "metric_series": "分析指标变化",
}


def split_followup_input(content):
    if not isinstance(content, str) or not (match := _INPUT.search(content)):
        return content, None
    return content[: match.start()].rstrip(), match["ref"]


def _options(spec: dict) -> list[tuple[str, dict, tuple | None]]:
    node = spec["elements"][spec["root"]]
    if node["type"] == "common.text":
        return []
    canonical = resolve_canonical_card_type(node["type"])
    label = _LABELS.get(canonical)
    data = node["props"].get("data") or {}
    if not label:
        return []
    if canonical == "alert_dimension":
        return [
            (f"{label} {i + 1}", {"dimensions": row["dimensions"]}, ("items", i))
            for i, row in enumerate(data.get("items", [])[:5])
            if row.get("dimensions")
        ]
    if canonical == "alert_list":
        return [
            (f"{label} {i + 1}", {"alert_id": row["id"]}, None)
            for i, row in enumerate(data.get("result", {}).get("alerts", [])[:5])
            if _NUMERIC_ID.fullmatch(row.get("id", ""))
        ]
    if canonical == "alert_trace":
        return [
            (f"{label} {i + 1}", {"trace_id": row["traceId"], "app_name": row.get("appName", "")}, ("items", i))
            for i, row in enumerate(data.get("items", [])[:5])
            if _TRACE_ID.fullmatch(row.get("traceId", ""))
        ]
    if canonical == "alert_log":
        return [
            (f"{label} {i + 1}", {"pattern": row["pattern"]}, ("items", i))
            for i, row in enumerate(data.get("items", [])[:5])
            if row.get("pattern")
        ]
    if canonical == "alert_event":
        return [
            (f"{label} {i + 1}", {"event_group": group.get("title") or group.get("id")}, ("groups", i))
            for i, group in enumerate(data.get("groups", [])[:5])
        ] or [(label, {}, None)]
    return [(label, {}, None)]


def card_presentation(spec: dict, publication_id: str) -> tuple[dict, str]:
    """Emit native card prompts and a link for hosts without the native action."""
    if not re.fullmatch(r"[0-9a-f]{32}", publication_id):
        return spec, ""
    options = _options(spec)
    if not options:
        return spec, ""
    decorated = deepcopy(spec)
    node = decorated["elements"][decorated["root"]]
    data = node["props"]["data"]
    links = []
    for index, (label, _, path) in enumerate(options):
        ref = f"{publication_id}.{index}"
        links.append(f"[{label}](#whale-followup={ref})")
        if path is not None:
            key, offset = path
            prompt = f"{label}\n\n[卡片上下文](#whale-context={ref})"
            data[key][offset]["promptAction"] = {"text": prompt, "label": "追问"}
            if key == "items":
                data[key][offset]["addToChatPrompt"] = {"text": prompt}
    return decorated, " · ".join(links)


def followup_time_range(context: dict) -> dict:
    window = context.get("time_window") or context.get("alert_window") or {}
    start = window.get("start_utc") or window.get("begin_time")
    end = window.get("end_utc") or window.get("end_time")
    try:
        start = datetime.fromtimestamp(start, timezone.utc).isoformat() if isinstance(start, int) else start
        end = datetime.fromtimestamp(end, timezone.utc).isoformat() if isinstance(end, int) else end
    except (ValueError, OverflowError, OSError):
        return {}
    if isinstance(start, str) and isinstance(end, str):
        try:
            if datetime.fromisoformat(end) > datetime.fromisoformat(start):
                result = {"start": start, "end": end}
                if native_format := window.get("native_format"):
                    result["format"] = native_format
                return result
        except (ValueError, TypeError):
            pass
    return {}


def resolve_followup(ref: str, *, session_code: str, username: str, bk_biz_id) -> dict:
    from ai_agent.services.observability_tools import capture_user_context, inprocess_request_scope
    from kernel_api.unified_mcp.permissions import (
        authenticated_session_user,
        ensure_session_monitor_business_permission,
        session_permission_state,
    )
    from kernel_api.unified_mcp.registry import get_tool_registry

    denied = "卡片引用不可用，请在当前业务的原会话中打开卡片后重试。"
    if not re.fullmatch(_ID, ref):
        raise PermissionDenied(denied)
    publication_id, index = ref.split(".")
    user = capture_user_context()
    bk_biz_id = normalize_bk_biz_id(bk_biz_id)
    if user is None or user.username != username or bk_biz_id in (None, 0, -1):
        raise PermissionDenied(denied)
    record = GenerativeUIPublicationStore.get_authorized(
        publication_id, session_code=session_code, username=username, bk_biz_id=bk_biz_id
    )
    if record is None or (record.get("tenant_id") and record["tenant_id"] != user.tenant_id):
        raise PermissionDenied(denied)
    options = _options(record["spec"])
    if int(index) >= len(options):
        raise PermissionDenied(denied)
    title, selection, _ = options[int(index)]
    context = {**record.get("query_context", {}), **{key: value for key, value in selection.items() if value}}
    if record.get("source_alert_id") and not context.get("alert_id"):
        context["alert_id"] = record["source_alert_id"]
    with inprocess_request_scope(user, bk_biz_id) as request:
        authenticated_session_user(request, bk_biz_id)
        if context.pop("requires_incident_view", False):
            ensure_session_monitor_business_permission(request, bk_biz_id, ("view_incident",))
        if context.get("alert_id"):
            tool = get_tool_registry().get("get_alert_info")
            state = session_permission_state(tool, request, bk_biz_id, include_apply_guide=True)
            if state["state"] != "granted":
                raise PermissionDenied(denied)
    return {"action": title, **context}

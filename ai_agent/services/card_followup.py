"""Rebuild a card selection from the authenticated session's bound publication."""

import re
from datetime import datetime, timezone

from django.conf import settings
from rest_framework.exceptions import PermissionDenied

from ai_agent.services.agent_trace import valid_trace_id
from ai_agent.services.generative_ui import (
    HistoryPublicationAccess,
    GENERATIVE_UI_EXTRA_KEY,
    GenerativeUIPublicationStore,
    normalize_bk_biz_id,
    required_apm_event_scope,
    required_apm_trace_apps,
    requires_alert_view,
    requires_incident_view,
    resolve_canonical_card_type,
)

_ID = r"[0-9a-f]{32}\.[0-9]{1,2}"
_INPUT = re.compile(rf"\n\n\[卡片上下文\]\(#whale-context=(?P<ref>{_ID})\)\s*$")
_NUMERIC_ID = re.compile(r"[0-9]{1,32}")
_TRACE_ID = re.compile(r"[0-9a-fA-F]{32}")
_SPAN_ID = re.compile(r"[0-9a-fA-F]{16}")
_APP_NAME = re.compile(r"[A-Za-z0-9_.-]{1,50}")
_EXPLICIT_TRACE_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])")
_EXPLICIT_ALERT_MENTION_RE = re.compile(
    r"(?:告警(?:\s*(?:ID|id))?\s*(?:为|是|:|：|#)?|alert_id\s*[:=：])\s*([0-9]{1,32})(?![0-9])",
    re.I,
)
_MAX_TRACE_TARGETS = 10
_TRACE_SUBJECT_RE = re.compile(r"(?i)(?:trace|span|调用链|链路)")
_TRACE_DRILLDOWN_INTENT_RE = re.compile(
    r"(?i)(?:取样|采样|上面|上述|刚才|这条|这个|该|线索|继续分析|进一步|展开|完整|详细|详情|具体|下探|排查|缺失|哪个|什么|为什么|失败|错误|共同点|规律|汇总|根因|分布|堆栈|属性|字段|数据源|datasource|报错|异常|原因|错误分布|耗时)"
)
_ALERT_REPORT_HINT_RE = re.compile(
    r"^(?:帮我)?分析(?:一下)?告警(?:\s*[0-9]{1,32})?(?:的告警事件)?[？?。！!\s]*$"
    r"|^(?:帮我)?分析(?:一下)?(?:这(?:条|个)|该|当前)告警(?:的告警事件)?[？?。！!\s]*$"
    r"|(?:查看|看看|展示|显示)?(?:这(?:条|个)|该|当前)?告警(?:\s*[0-9]{1,32})?\s*的\s*(?:trace|日志|异常维度|事件)\s*(?:分析|卡片|面板|报告)",
    re.I,
)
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


def extract_explicit_trace_ids(content) -> list[str]:
    if not isinstance(content, str) or not content.strip():
        return []
    found: list[str] = []
    for match in _EXPLICIT_TRACE_RE.finditer(content):
        candidate = match.group(0).lower()
        if valid_trace_id(candidate) and candidate not in found:
            found.append(candidate)
    return found


def extract_explicit_trace_id(content) -> str:
    ids = extract_explicit_trace_ids(content)
    return ids[0] if ids else ""


def extract_explicit_alert_ids(content) -> set[str]:
    if not isinstance(content, str) or not content.strip():
        return set()
    return {match.group(1).strip() for match in _EXPLICIT_ALERT_MENTION_RE.finditer(content) if match.group(1)}


def is_trace_drilldown_question(content) -> bool:
    """识别对具体 Trace/Span 明细的下探追问，排除常规告警分析、日志Trace核对直查与报告面板查看。"""
    from ai_agent.services.alert_log_query import trace_log_alert_id
    from ai_agent.services.alert_questions import short_question_template

    if not isinstance(content, str):
        return False
    text = content.strip()
    if not text:
        return False
    if trace_log_alert_id(text):
        return False
    if (short_tmpl := short_question_template(text)) and trace_log_alert_id(short_tmpl.format("1")):
        return False
    if extract_explicit_trace_ids(text) and _TRACE_SUBJECT_RE.search(text):
        return True
    if _ALERT_REPORT_HINT_RE.search(text):
        return False
    return bool(_TRACE_SUBJECT_RE.search(text) and _TRACE_DRILLDOWN_INTENT_RE.search(text))


def _safe_canonical_card_type(name) -> str:
    if not isinstance(name, str) or not name.strip():
        return ""
    try:
        return resolve_canonical_card_type(name.strip())
    except ValueError:
        return ""


def _valid_span_id(value) -> bool:
    return isinstance(value, str) and bool(_SPAN_ID.fullmatch(value)) and value != "0" * 16


def _valid_app_name(value) -> bool:
    return isinstance(value, str) and bool(_APP_NAME.fullmatch(value))


def resolve_recent_trace_targets(
    last_assistant,
    *,
    session_code: str,
    username: str,
    bk_biz_id,
    trace_id: str = "",
    trace_ids=None,
    expected_alert_ids=None,
) -> dict | None:
    """从紧邻的已完成助手消息中安全提取已绑定 alert_trace 卡片的合法定位标识（不含错误正文）。"""
    from ai_agent.services.observability_tools import capture_user_context, inprocess_request_scope
    from bkmonitor.iam import ActionEnum
    from kernel_api.unified_mcp.permissions import (
        authenticated_session_user,
        ensure_session_monitor_business_permission,
        session_permission_state,
    )
    from kernel_api.unified_mcp.registry import get_tool_registry

    if not isinstance(last_assistant, dict):
        return None
    role = str(last_assistant.get("role") or "")
    status = last_assistant.get("status")
    if role not in ("assistant", "ai") or (status not in (None, "", "complete", "success")):
        return None
    prop = last_assistant.get("property") or {}
    builtin = prop.get("builtin_property") if isinstance(prop, dict) else {}
    assistant_ids = {
        str(val)
        for val in (
            last_assistant.get("id"),
            last_assistant.get("message_id"),
            builtin.get("message_id") if isinstance(builtin, dict) else None,
        )
        if val not in (None, "")
    }
    assistant_turn_id = str(prop.get("turn_id") or "") if isinstance(prop, dict) else ""
    extra = (prop.get("extra") or {}) if isinstance(prop, dict) else {}
    refs = extra.get(GENERATIVE_UI_EXTRA_KEY)
    if not isinstance(refs, list):
        return None
    trace_pub_ids = [
        ref["publication_id"]
        for ref in refs
        if isinstance(ref, dict)
        and isinstance(ref.get("publication_id"), str)
        and (ref.get("card_type") == "alert_trace" or _safe_canonical_card_type(ref.get("component")) == "alert_trace")
    ]
    if not trace_pub_ids:
        return None
    if not assistant_ids or not assistant_turn_id:
        return {"mode": "missing"}

    user = capture_user_context()
    biz_id = normalize_bk_biz_id(bk_biz_id)
    if user is None or user.username != username or biz_id in (None, 0, -1):
        return {"mode": "permission_denied"}

    filter_tids = {str(tid).strip().lower() for tid in (trace_ids or ()) if str(tid or "").strip()}
    if single_tid := str(trace_id or "").strip().lower():
        filter_tids.add(single_tid)
    expected_alerts = {str(aid).strip() for aid in (expected_alert_ids or ()) if str(aid or "").strip()}
    targets_by_key: dict[tuple[str, str], dict] = {}
    needs_alert_check = False
    needs_incident_check = False
    apm_apps_to_check: set[str] = set()
    multi_tenant = bool(getattr(settings, "ENABLE_MULTI_TENANT_MODE", False))
    user_tenant = getattr(user, "tenant_id", "")

    access = HistoryPublicationAccess(session_code, username, biz_id)
    for pub_id in trace_pub_ids[:10]:
        record = GenerativeUIPublicationStore.get_authorized(
            pub_id, session_code=session_code, username=username, bk_biz_id=biz_id, replay=access.replay
        )
        if access.replay.denied:
            return {"mode": "permission_denied"}
        if record is None:
            continue
        record_tenant = record.get("tenant_id") or ""
        if multi_tenant and (not record_tenant or record_tenant != user_tenant):
            continue
        if record_tenant and record_tenant != user_tenant:
            continue
        linked = requires_incident_view(record)
        if linked and not record_tenant:
            continue
        rec_msg_id = str(record.get("assistant_message_id") or "")
        if not rec_msg_id or rec_msg_id not in assistant_ids:
            continue
        rec_turn_id = str(record.get("turn_id") or "")
        if not rec_turn_id or rec_turn_id != assistant_turn_id:
            continue
        spec = record.get("spec") or {}
        node = (spec.get("elements") or {}).get(spec.get("root"))
        if not isinstance(node, dict) or _safe_canonical_card_type(node.get("type")) != "alert_trace":
            continue
        qctx = record.get("query_context") or {}
        trusted_source = qctx.get("trusted_trace_source")
        if qctx.get("is_mock") or trusted_source not in {"alert_diagnosis", "apm_trace_detail"}:
            continue
        rec_alert_id = str(record.get("source_alert_id") or "")
        if expected_alerts and rec_alert_id and rec_alert_id not in expected_alerts:
            continue
        if expected_alerts and not rec_alert_id and not filter_tids:
            continue
        rec_window = qctx.get("alert_window") if isinstance(qctx.get("alert_window"), dict) else None
        items = ((node.get("props") or {}).get("data") or {}).get("items") or []
        matched_in_record = False
        for row in items[:10]:
            if not isinstance(row, dict):
                continue
            raw_tid = str(row.get("traceId") or "").strip().lower()
            raw_app = str(row.get("appName") or "").strip()
            if not valid_trace_id(raw_tid) or not _valid_app_name(raw_app):
                continue
            if filter_tids and raw_tid not in filter_tids:
                continue
            matched_in_record = True
            if trusted_source == "apm_trace_detail":
                apm_apps_to_check.add(raw_app)
            key = (raw_app, raw_tid)
            if key not in targets_by_key:
                targets_by_key[key] = {
                    "app_name": raw_app,
                    "trace_id": raw_tid,
                    "span_ids": [],
                    "alert_id": rec_alert_id,
                    "alert_window": rec_window,
                }
            else:
                existing = targets_by_key[key]
                if existing["alert_id"] != rec_alert_id:
                    existing["alert_id"] = ""
                    existing["alert_window"] = None
                elif existing["alert_window"] != rec_window:
                    existing["alert_window"] = None
            entry = targets_by_key[key]
            raw_sid = str(row.get("spanId") or "").strip().lower()
            if _valid_span_id(raw_sid) and raw_sid not in entry["span_ids"] and len(entry["span_ids"]) < 5:
                entry["span_ids"].append(raw_sid)
        if matched_in_record:
            needs_incident_check |= linked
            needs_alert_check |= requires_alert_view(record, linked=linked)

    try:
        with inprocess_request_scope(user, biz_id) as request:
            authenticated_session_user(request, biz_id)
            if needs_incident_check:
                ensure_session_monitor_business_permission(request, biz_id, (ActionEnum.VIEW_BUSINESS.id,))
            if needs_alert_check:
                tool = get_tool_registry().get("get_alert_info")
                if tool is None:
                    return {"mode": "permission_denied"}
                state = session_permission_state(tool, request, biz_id, include_apply_guide=True, native_only=True)
                if state["state"] != "granted":
                    return {"mode": "permission_denied"}
            if apm_apps_to_check:
                trace_tool = get_tool_registry().get("get_trace_detail")
                if trace_tool is None:
                    return {"mode": "permission_denied"}
                for apm_app in sorted(apm_apps_to_check):
                    state = session_permission_state(
                        trace_tool, request, biz_id, {"app_name": apm_app}, include_apply_guide=True
                    )
                    if state["state"] != "granted":
                        return {"mode": "permission_denied"}
    except Exception:
        return {"mode": "permission_denied"}

    all_entries = list(targets_by_key.values())
    total_targets = len(all_entries)
    entries = all_entries[:_MAX_TRACE_TARGETS]
    if not entries:
        return {"mode": "missing"}
    targets = []
    for entry in entries:
        item = {"app_name": entry["app_name"], "trace_id": entry["trace_id"]}
        if len(entry["span_ids"]) == 1:
            item["span_id"] = entry["span_ids"][0]
        elif entry["span_ids"]:
            item["span_ids"] = entry["span_ids"]
        targets.append(item)

    if len(targets) == 1:
        only = entries[0]
        result = {"mode": "unique", "target": targets[0]}
        if only["alert_id"]:
            result["alert_id"] = only["alert_id"]
        if only["alert_window"]:
            result["alert_window"] = only["alert_window"]
        return result
    return {
        "mode": "multiple",
        "targets": targets,
        "total_targets": total_targets,
        "truncated": total_targets > len(targets),
    }


def _options(spec: dict) -> list[tuple[str, dict]]:
    """Resolve selections sent by clients before card follow-up actions were retired."""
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
            (f"{label} {i + 1}", {"dimensions": row["dimensions"]})
            for i, row in enumerate(data.get("items", [])[:5])
            if row.get("dimensions")
        ]
    if canonical == "alert_list":
        return [
            (f"{label} {i + 1}", {"alert_id": row["id"]})
            for i, row in enumerate(data.get("result", {}).get("alerts", [])[:5])
            if _NUMERIC_ID.fullmatch(row.get("id", ""))
        ]
    if canonical == "alert_trace":
        return [
            (f"{label} {i + 1}", {"trace_id": row["traceId"], "app_name": row.get("appName", "")})
            for i, row in enumerate(data.get("items", [])[:5])
            if _TRACE_ID.fullmatch(row.get("traceId", ""))
        ]
    if canonical == "alert_log":
        return [
            (f"{label} {i + 1}", {"pattern": row["pattern"]})
            for i, row in enumerate(data.get("items", [])[:5])
            if row.get("pattern")
        ]
    if canonical == "alert_event":
        return [
            (f"{label} {i + 1}", {"event_group": group.get("title") or group.get("id")})
            for i, group in enumerate(data.get("groups", [])[:5])
        ] or [(label, {})]
    return [(label, {})]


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
    from bkmonitor.iam import ActionEnum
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
    linked = requires_incident_view(record)
    diagnosis = requires_alert_view(record, linked=linked)
    if (linked or (diagnosis and getattr(settings, "ENABLE_MULTI_TENANT_MODE", False))) and not record.get("tenant_id"):
        raise PermissionDenied(denied)
    options = _options(record["spec"])
    if int(index) >= len(options):
        raise PermissionDenied(denied)
    title, selection = options[int(index)]
    context = {**record.get("query_context", {}), **{key: value for key, value in selection.items() if value}}
    if record.get("source_alert_id") and not context.get("alert_id"):
        context["alert_id"] = record["source_alert_id"]
    with inprocess_request_scope(user, bk_biz_id) as request:
        authenticated_session_user(request, bk_biz_id)
        context.pop("member_evidence", None)
        context.pop("requires_incident_view", None)
        if linked:
            ensure_session_monitor_business_permission(request, bk_biz_id, (ActionEnum.VIEW_BUSINESS.id,))
        context.pop("requires_alert_view", None)
        if diagnosis or context.get("alert_id"):
            tool = get_tool_registry().get("get_alert_info")
            state = session_permission_state(tool, request, bk_biz_id, include_apply_guide=True, native_only=diagnosis)
            if state["state"] != "granted":
                raise PermissionDenied(denied)
        if (trace_apps := required_apm_trace_apps(record)) is not None:
            trace_tool = get_tool_registry().get("get_trace_detail")
            if not trace_apps or trace_tool is None:
                raise PermissionDenied(denied)
            for app_name in trace_apps:
                state = session_permission_state(
                    trace_tool, request, bk_biz_id, {"app_name": app_name}, include_apply_guide=True
                )
                if state["state"] != "granted":
                    raise PermissionDenied(denied)
        if (apm_event := required_apm_event_scope(record)) is not None:
            app_name, service_name = apm_event
            event_tool = get_tool_registry().get("search_event_log")
            if not app_name or not service_name or event_tool is None:
                raise PermissionDenied(denied)
            state = session_permission_state(
                event_tool,
                request,
                bk_biz_id,
                {"app_name": app_name, "service_name": service_name},
                include_apply_guide=True,
            )
            if state["state"] != "granted":
                raise PermissionDenied(denied)
    return {"action": title, **context}

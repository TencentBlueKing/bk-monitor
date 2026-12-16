"""Session and message contracts used by the AG-UI HTTP endpoints."""

from collections import deque
from copy import deepcopy

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from rest_framework.exceptions import NotFound

from ai_agent.services.agui import ChatRun, normalize_duration_ms
from ai_agent.services.agui_history import AguiSessionHistory
from ai_agent.services.alert_questions import record_recent_question
from ai_agent.services.card_followup import (
    extract_explicit_trace_id,
    is_trace_drilldown_question,
    resolve_followup,
    resolve_recent_trace_targets,
    split_followup_input,
)
from ai_agent.services.generative_ui import hydrate_history_records


def enabled():
    protocol = getattr(settings, "AI_AGENT_STREAM_PROTOCOL", "legacy")
    if protocol not in {"legacy", "agui"}:
        raise ImproperlyConfigured("AI_AGENT_STREAM_PROTOCOL 必须是 legacy 或 agui")
    return protocol == "agui"


def platform_data(response):
    if not isinstance(response, dict) or response.get("result") is False or "data" not in response:
        raise RuntimeError("平台请求未成功，无法确认会话状态")
    return response["data"]


def response_data(response):
    # ResourceViewSet supplies the HTTP envelope. The new helper expects data
    # directly inside it, rather than another platform result/data envelope.
    return platform_data(response) if enabled() else response


def frontend_history(response, *, session_code=None, username=None, bk_biz_id=None):
    if not enabled():
        return response
    records = platform_data(response)
    if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
        raise RuntimeError("平台返回了无效会话历史")
    roles = {
        "activity",
        "assistant",
        "developer",
        "guide",
        "hidden",
        "hidden-assistant",
        "hidden-guide",
        "hidden-system",
        "hidden-user",
        "info",
        "interrupt",
        "loading",
        "pause",
        "placeholder",
        "reasoning",
        "system",
        "template-assistant",
        "template-guide",
        "template-hidden",
        "template-system",
        "template-user",
        "tool",
        "user",
    }
    result = []
    for record in records:
        if record.get("role") not in roles:
            continue
        item = deepcopy(record)
        builtin = (item.get("property") or {}).get("builtin_property") or {}
        merged = {**builtin, **item} if isinstance(builtin, dict) else item
        for container in (builtin if isinstance(builtin, dict) else None, merged):
            if not isinstance(container, dict):
                continue
            if "duration" in container:
                container["duration"] = normalize_duration_ms(container["duration"])
            additional = container.get("additional_kwargs")
            if isinstance(additional, dict) and "duration" in additional:
                additional["duration"] = normalize_duration_ms(additional["duration"])
            tool_calls = container.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    if isinstance(tc, dict) and "duration" in tc:
                        tc["duration"] = normalize_duration_ms(tc["duration"])
        result.append(merged)
    return hydrate_history_records(
        result,
        session_code=str(session_code or ""),
        username=str(username or ""),
        bk_biz_id=bk_biz_id,
    )


def prepare_history(interface, session_code, username, message_id=None, *, bk_biz_id=None):
    if not username:
        raise ValueError("缺少登录用户身份")
    try:
        session = interface.retrieve_owned_chat_session(session_code, username=username, access_only=True)
    except NotFound as error:
        raise ValueError("会话不可用") from error
    # 遍历到最后一页确认当前轮次。只为短问保留相邻问答，另记近期短问题，避免长期会话累积大段工具结果。
    user = last = previous = prev_assistant = None
    recent_questions = deque(maxlen=32)
    for record in interface.iter_chat_session_contents(session_code, username=username):
        record_recent_question(recent_questions, record)
        if record.get("role") == "user":
            previous = None
            prev_assistant = last if last and last.get("role") in ("assistant", "ai") else None
            # 动态推荐的问题没有固定句式。这里只保留相邻记录，是否属于本轮推荐由服务端校验。
            text = record.get("content")
            if (
                user
                and last
                and last.get("role") in ("assistant", "ai")
                and isinstance(text, str)
                and 0 < len(text) <= 60
                and "\n" not in text
                and "\r" not in text
            ):
                previous = (user, last)
            user = record
        last = record
    prop = (user or {}).get("property") or {}
    current_id = (prop.get("builtin_property") or {}).get("message_id") or (user or {}).get("message_id")
    if message_id and str(message_id) not in {str(current_id or ""), str((user or {}).get("id") or "")}:
        raise ValueError("用户消息与当前会话轮次不一致")
    if not prop.get("turn_id"):
        raise ValueError("会话缺少当前用户轮次，请先保存用户消息")
    history = AguiSessionHistory(interface.api_client.api, session_code, username=username, turn_id=prop["turn_id"])
    if isinstance(session, dict) and isinstance(session.get("data"), dict):
        history.is_temporary = bool(session["data"].get("is_temporary", False))
    # 引用、指令及标签会改变完整提问。普通告警入口附带的业务和告警定位信息不影响问法。
    extra = prop.get("extra") or {}
    history.has_input_context = bool(
        prop.get("docSchema")
        or prop.get("doc_schema")
        or not isinstance(extra, dict)
        or any(extra.get(key) for key in ("cite", "command", "shortcut", "rendered_content", "renderedContent"))
    )
    history.user_input = user.get("content") or ""
    if last is user and not history.has_input_context:
        history.previous_exchange = previous
        history.alert_context = extra.get("context")
    history.recent_questions = frozenset(recent_questions)
    _, ref = split_followup_input(history.user_input)
    if ref:
        history.followup_context = resolve_followup(
            ref, session_code=session_code, username=username, bk_biz_id=bk_biz_id
        )
    elif last is user and is_trace_drilldown_question(history.user_input):
        history.trace_drilldown = True
        explicit_tid = extract_explicit_trace_id(history.user_input)
        targets_ctx = resolve_recent_trace_targets(
            prev_assistant,
            session_code=session_code,
            username=username,
            bk_biz_id=bk_biz_id,
            trace_id=explicit_tid,
        )
        if explicit_tid:
            if isinstance(targets_ctx, dict) and targets_ctx.get("mode") in {"unique", "multiple", "permission_denied"}:
                history.trace_drilldown_context = targets_ctx
                if targets_ctx["mode"] == "unique":
                    target = targets_ctx["target"]
                    context = {"app_name": target["app_name"], "trace_id": explicit_tid}
                    if target.get("span_id"):
                        context["span_id"] = target["span_id"]
                    if targets_ctx.get("alert_id"):
                        context["alert_id"] = targets_ctx["alert_id"]
                    if targets_ctx.get("alert_window"):
                        context["alert_window"] = targets_ctx["alert_window"]
                    history.followup_context = context
                else:
                    history.followup_context = {"trace_id": explicit_tid}
            else:
                history.followup_context = {"trace_id": explicit_tid}
        elif targets_ctx is not None:
            history.trace_drilldown_context = targets_ctx
            if targets_ctx.get("mode") == "unique":
                target = targets_ctx["target"]
                context = {"app_name": target["app_name"], "trace_id": target["trace_id"]}
                if target.get("span_id"):
                    context["span_id"] = target["span_id"]
                if targets_ctx.get("alert_id"):
                    context["alert_id"] = targets_ctx["alert_id"]
                if targets_ctx.get("alert_window"):
                    context["alert_window"] = targets_ctx["alert_window"]
                history.followup_context = context
    return history, ChatRun(session_code, username)

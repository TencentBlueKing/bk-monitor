"""Session and message contracts used by the AG-UI HTTP endpoints."""

from collections import deque

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from rest_framework.exceptions import NotFound

from ai_agent.services.agui import ChatRun
from ai_agent.services.agui_history import AguiSessionHistory
from ai_agent.services.alert_questions import record_recent_question
from ai_agent.services.card_followup import resolve_followup, split_followup_input
from ai_agent.services.generative_ui import hydrate_history_records
from ai_agent.services.manual_alert import manual_message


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
        builtin = (record.get("property") or {}).get("builtin_property") or {}
        # 任务引用和幂等键只供服务端在相邻轮次恢复任务。
        prop = record.get("property") or {}
        extra = prop.get("extra")
        if isinstance(extra, dict) and "manual_alert_task" in extra:
            public_extra = {key: value for key, value in extra.items() if key != "manual_alert_task"}
            record = {**record, "property": {**prop, "extra": public_extra}}
        if record.get("role") == "user":
            record, _ = manual_message(record, session_code=session_code, username=username, bk_biz_id=bk_biz_id)
        result.append({**builtin, **record})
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
    user = last = previous = None
    recent_questions = deque(maxlen=32)
    for record in interface.iter_chat_session_contents(session_code, username=username):
        record_recent_question(recent_questions, record)
        if record.get("role") == "user":
            previous = None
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
    # 使用平台保存的消息标识，避免同一条消息用不同请求参数重放时更换幂等键。
    _, origin = manual_message(user, session_code=session_code, username=username, bk_biz_id=bk_biz_id)
    history.user_message_id = str(origin)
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
    return history, ChatRun(session_code, username)

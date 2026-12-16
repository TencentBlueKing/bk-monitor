"""Session and message contracts used by the AG-UI HTTP endpoints."""

from collections import deque
import hashlib
import logging

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from rest_framework.exceptions import NotFound

from ai_agent.services.agui import ChatRun
from ai_agent.services.agui_history import (
    EVIDENCE_SCOPES_KEY,
    HISTORY_SCOPE_KEY,
    NO_EVIDENCE_KEY,
    UNVERIFIED_EVIDENCE_KEY,
    WEB_STOPPED_KEY,
    AguiSessionHistory,
    EvidenceScopes,
    alert_context_ids,
)
from ai_agent.services.alert_questions import record_recent_question
from ai_agent.services.card_followup import resolve_followup, split_followup_input
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, hydrate_history_records

logger = logging.getLogger("ai_whale")
_PRIVATE_FIELDS = {EVIDENCE_SCOPES_KEY, HISTORY_SCOPE_KEY, NO_EVIDENCE_KEY, UNVERIFIED_EVIDENCE_KEY, WEB_STOPPED_KEY}
_CONTENT_SESSION_TTL = 14400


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


def _content_session_key(username, content_id):
    digest = hashlib.sha256(f"{username}\0{content_id}".encode()).hexdigest()
    return f"ai_agent:agui:content_session:{digest}"


def _classify_frontend_records(records, *, session_code=None, username=None):
    buckets = []
    protected = set()
    unsealed_followups = []
    has_evidence = False
    synthetic_idx = 0
    current_synthetic = ""
    for record in records:
        role = record.get("role")
        prop = record.get("property") or {}
        tid = str(prop.get("turn_id") or "")
        if tid:
            bucket = tid
            current_synthetic = ""
        else:
            if role == "user" or not current_synthetic:
                synthetic_idx += 1
                current_synthetic = f"\0legacy:{synthetic_idx}"
            bucket = current_synthetic
        buckets.append(bucket)
        extra = prop.get("extra")
        if role == "user":
            if (isinstance(extra, dict) and "alert_id" in extra) or any(
                alert_context_ids(extra.get("context") if isinstance(extra, dict) else None, record.get("content"))
            ):
                has_evidence = True
                protected.add(bucket)
            continue
        if role not in {"assistant", "ai", "tool"}:
            continue
        self_marked = bool(
            (role == "tool" and (tid or session_code or username))
            or (isinstance(extra, dict) and (_PRIVATE_FIELDS.intersection(extra) or GENERATIVE_UI_EXTRA_KEY in extra))
            or record.get("tool_calls")
            or (prop.get("builtin_property") or {}).get("tool_calls")
        )
        if self_marked:
            has_evidence = True
            protected.add(bucket)
        elif has_evidence:
            protected.add(bucket)
            if role in {"assistant", "ai"} and record.get("id") is not None:
                unsealed_followups.append(record)
    return buckets, protected, unsealed_followups


def seal_unattested_followups(interface, session_code, username, records, *, strict=False):
    """Persist an unverified marker on legacy follow-ups after an evidence turn so deleting
    the earlier evidence turn cannot re-expose unattested summaries on reload."""
    if not enabled() or not session_code or not username or not isinstance(records, list):
        return True
    _, _, unsealed = _classify_frontend_records(records, session_code=session_code, username=username)
    if not unsealed:
        return True
    all_sealed = True
    for record in unsealed:
        prop = dict(record.get("property") or {})
        extra = dict(prop.get("extra") or {}) if isinstance(prop.get("extra"), dict) else {}
        extra[UNVERIFIED_EVIDENCE_KEY] = True
        prop["extra"] = extra
        params = {
            "id": record["id"],
            "session_code": session_code,
            "role": record["role"],
            "content": record.get("content", ""),
            "property": prop,
        }
        if record.get("status"):
            params["status"] = record["status"]
        try:
            resp = interface.update_chat_session_content(params=params, username=username)
            ok = isinstance(resp, dict) and resp.get("result") is not False
        except Exception as exc:
            logger.warning("AG-UI followup seal failed, error_type=%s", type(exc).__name__)
            ok = False
        if ok:
            record["property"] = prop
        else:
            all_sealed = False
    if not all_sealed:
        for row in records:
            if row.get("id") is not None:
                cache.set(_content_session_key(username, row["id"]), session_code, timeout=_CONTENT_SESSION_TTL)
        if strict:
            raise ValueError("无法保护后续历史记录，已中止删除，请稍后重试")
    return all_sealed


def prepare_delete_session_contents(interface, content_ids, username, *, session_code=""):
    """Before deleting records, seal any surviving unattested follow-ups in the affected session."""
    if not enabled() or not username:
        return
    codes = set()
    if isinstance(session_code, str) and session_code.strip():
        codes.add(session_code.strip())
    for cid in content_ids or ():
        if cid is None:
            continue
        cached = cache.get(_content_session_key(username, cid))
        if isinstance(cached, str) and cached:
            codes.add(cached)
    for code in sorted(codes):
        interface.retrieve_owned_chat_session(code, username=username, access_only=True)
        records = list(interface.iter_chat_session_contents(code, username=username))
        seal_unattested_followups(interface, code, username, records, strict=True)


def frontend_history(response, *, session_code=None, username=None, bk_biz_id=None, session=None):
    if not enabled():
        return response
    records = platform_data(response)
    if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
        raise RuntimeError("平台返回了无效会话历史")
    # Keep ordinary legacy Web messages intact. Once a session has any evidence-bearing
    # turn (tools, cards, scopes, or alert context), check that turn and any subsequent
    # turn before stripping private metadata or hydrating any of its bound publications.
    buckets, protected, _ = _classify_frontend_records(records, session_code=session_code, username=username)
    if protected:
        from ai_whale.mcp.sessions import authorized_web_turns

        protected -= authorized_web_turns(session_code, username, bk_biz_id, session, records, protected)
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
    for record, bucket in zip(records, buckets):
        if record.get("role") not in roles:
            continue
        prop = record.get("property") or {}
        if record["role"] != "user" and bucket in protected:
            if record.get("id") is not None:
                tid = str(prop.get("turn_id") or "")
                placeholder = {
                    "id": record["id"],
                    "role": "hidden",
                    "content": "",
                    "status": "complete",
                    "property": {"turn_id": tid} if tid else {},
                }
                if record.get("session_code") is not None:
                    placeholder["session_code"] = record["session_code"]
                result.append(placeholder)
            continue
        builtin = prop.get("builtin_property") or {}
        extra = prop.get("extra")
        if isinstance(extra, dict) and _PRIVATE_FIELDS.intersection(extra):
            public = {key: value for key, value in extra.items() if key not in _PRIVATE_FIELDS}
            record = {**record, "property": {**prop, "extra": public}}
        result.append({**builtin, **record})
    return hydrate_history_records(
        result,
        session_code=str(session_code or ""),
        username=str(username or ""),
        bk_biz_id=bk_biz_id,
    )


def _previous_turn_kept(original, filtered, previous_user):
    """The filter keeps user rows by identity and may normalize assistant/tool fields."""
    if original[-1] is not filtered[-1]:
        return False
    for size, row in enumerate(reversed(original), 1):
        if size > 1 and row.get("role") == "user":
            # Removing even one intermediate row changes the distance between the two questions.
            return row is previous_user and len(filtered) >= size and filtered[-size] is row
    return False


def prepare_history(
    interface,
    session_code,
    username,
    message_id=None,
    *,
    bk_biz_id=None,
    run=None,
    mark_final_answer=False,
    history_filter=None,
    alert_reader=None,
):
    if not username:
        raise ValueError("缺少登录用户身份")
    try:
        session = interface.retrieve_owned_chat_session(session_code, username=username, access_only=True)
    except NotFound as error:
        raise ValueError("会话不可用") from error
    # 遍历到最后一页确认当前轮次。只为短问保留相邻问答，另记近期短问题，避免长期会话累积大段工具结果。
    user = last = previous = None
    recent_questions = deque(maxlen=32)
    scopes = EvidenceScopes()
    records = interface.iter_chat_session_contents(session_code, username=username)
    if history_filter is not None:
        original = list(records)
        records = history_filter(session, original)
    for record in records:
        scopes.observe(record)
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
    history = AguiSessionHistory(
        interface.api_client.api,
        session_code,
        username=username,
        turn_id=prop["turn_id"],
        mark_final_answer=mark_final_answer,
    )
    history.evidence_scopes = scopes
    history.alert_reader = alert_reader
    if history_filter is not None:
        history.model_records = records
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
    if isinstance(extra, dict):
        history.alert_context = extra.get("context")
    if last is user and not history.has_input_context:
        if previous and history_filter is not None and not _previous_turn_kept(original, records, previous[0]):
            previous = None
        history.previous_exchange = previous
    history.recent_questions = frozenset(recent_questions)
    _, ref = split_followup_input(history.user_input)
    if ref:
        if history_filter is not None:
            authorized = {
                item.get("publication_id") if isinstance(item, dict) else item
                for row in records
                if row.get("role") in {"assistant", "ai"}
                for item in ((row.get("property") or {}).get("extra") or {}).get("generative_ui_publications", [])
            }
            if ref.split(".")[0] not in authorized:
                raise ValueError("卡片引用不可用")
        history.followup_context = resolve_followup(
            ref, session_code=session_code, username=username, bk_biz_id=bk_biz_id
        )
    if run is None:
        ChatRun.reconcile_web(session_code, username, lambda: (user, last))
        run = ChatRun(session_code, username, user_message=user)
    return history, run

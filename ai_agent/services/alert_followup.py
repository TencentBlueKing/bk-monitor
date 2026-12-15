"""仅承接紧邻上一轮已确认的单告警查询。缓存不保存正文、查询结果或授权。"""

import hashlib
import json
import logging
import re

from django.core.cache import cache

from ai_agent.services.agui_history import has_tool_calls
from ai_agent.services.alert_questions import short_question_template
from ai_agent.services.alert_timeline import alert_event_times, alert_status

logger = logging.getLogger("ai_whale")
_MAX_ANSWER = 8192


def _key(collector, turn_id, message_id, question, answer):
    fields = [
        collector.tenant_id,
        collector.username,
        collector.bk_biz_id,
        collector.session_code,
        turn_id,
        message_id,
        question,
        answer,
    ]
    digest = hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()
    return f"ai_whale:alert_followup:{digest}"


def _matches_page(context, alert_id, biz_id):
    if context is None:
        return True
    if not isinstance(context, list):
        return False
    expected = {"alert_id": alert_id, "bk_biz_id": str(biz_id)}
    for item in context:
        if not isinstance(item, dict) or (key := item.get("__key")) not in ("alert_id", "bk_biz_id"):
            return False
        if str(item.get("__value")) != expected[key] or any(
            str(item[field]) != value for field, value in expected.items() if field in item
        ):
            return False
    return True


def remember_alert(history, collector, answer):
    """落库及卡片绑定成功后，短暂记住本轮实际执行的目标。"""
    alert_id = history.direct_alert_id or history.suggested_alert_id
    if not (
        alert_id
        and len(answer) <= _MAX_ANSWER
        and history.last_assistant_message_id
        and collector.tenant_id
        and collector.bk_biz_id not in (None, 0, -1)
        and _matches_page(history.alert_context, alert_id, collector.bk_biz_id)
    ):
        return
    try:
        key = _key(collector, history.turn_id, history.last_assistant_message_id, history.user_input, answer)
        cache.set(key, alert_id, timeout=900)
    except Exception as error:
        logger.warning("Cannot remember alert follow-up, error_type=%s", type(error).__name__)


def confirmed_alert(user, reply, collector, *, current_turn=None, page_context=None) -> tuple[str, str] | None:
    """生成与使用推荐时，都按未截断的原问答校验实际执行过的告警。"""
    if user.get("role") != "user" or not collector.tenant_id or collector.bk_biz_id in (None, 0, -1):
        return None
    prop = reply.get("property")
    source = user.get("property")
    question, answer = user.get("content"), reply.get("content")
    if (
        reply.get("role") not in ("assistant", "ai")
        or reply.get("status") != "complete"
        or user.get("status") not in (None, "complete")
        or not isinstance(prop, dict)
        or not isinstance(source, dict)
        or not (turn := prop.get("turn_id"))
        or turn == current_turn
        or turn != source.get("turn_id")
        or not isinstance(builtin := prop.get("builtin_property") or {}, dict)
        or not (message := builtin.get("message_id") or reply.get("message_id"))
        or has_tool_calls(builtin)
        or has_tool_calls(reply)
        or not isinstance(question, str)
        or len(question) > 128
        or not isinstance(answer, str)
        or len(answer) > _MAX_ANSWER
    ):
        return None
    try:
        key = _key(collector, turn, message, question, answer)
        alert_id = cache.get(key)
    except Exception as error:
        logger.warning("Cannot resolve alert follow-up, error_type=%s", type(error).__name__)
        return None
    if (
        isinstance(alert_id, str)
        and re.fullmatch(r"[0-9]{1,32}", alert_id)
        and _matches_page(page_context, alert_id, collector.bk_biz_id)
    ):
        return key, alert_id
    return None


def _previous_alert(history, collector):
    if not history.previous_exchange:
        return None
    return confirmed_alert(
        *history.previous_exchange, collector, current_turn=history.turn_id, page_context=history.alert_context
    )


def verified_alert_detail(collector, alert_id):
    """上一轮只确定查询目标。发结论卡和继续推荐共用本轮最近一次详情查询的校验。"""
    store = collector.evidence_store
    if (
        collector.bk_biz_id in (None, 0, -1)
        or store.turn_id != collector.turn_id
        or store.session_code != collector.session_code
        or store.username != collector.username
        or store.bk_biz_id != collector.bk_biz_id
    ):
        return None
    entry = store.latest_entry("get_alert_info")
    if not entry:
        return None
    data = entry["data"]
    if (
        not isinstance(data, dict)
        or str(data.get("id")) != alert_id
        or str(data.get("bk_biz_id")) != str(collector.bk_biz_id)
        or data.get("is_partial")
        or data.get("truncated")
        or not alert_status(data)
        or not alert_event_times(data)[0]
    ):
        return None
    return entry


def remember_suggestions(key, questions) -> bool:
    """仅保存推荐原文的指纹，独立于告警缓存，不能延长告警绑定。"""
    try:
        digests = [hashlib.sha256(text.encode()).hexdigest() for text in questions]
        return cache.set(f"{key}:questions", digests, timeout=600) is not False
    except Exception as error:
        logger.warning("Cannot remember alert suggestions, error_type=%s", type(error).__name__)
        return False


def resolve_suggested_alert(history, collector):
    """固定短问优先直查，不能直查时仍限定目标。自由问法必须精确匹配已展示的推荐。"""
    if not (binding := _previous_alert(history, collector)):
        return None
    key, alert_id = binding
    if short_question_template(history.user_input):
        return alert_id
    try:
        digests = cache.get(f"{key}:questions")
        if isinstance(digests, list) and hashlib.sha256(history.user_input.encode()).hexdigest() in digests:
            return alert_id
    except Exception as error:
        logger.warning("Cannot resolve alert suggestion, error_type=%s", type(error).__name__)
    return None

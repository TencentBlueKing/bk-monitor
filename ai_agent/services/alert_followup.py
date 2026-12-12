"""仅承接紧邻上一轮已确认的单告警查询。缓存不保存正文、查询结果或授权。"""

import hashlib
import json
import logging
import re

from django.core.cache import cache

from ai_agent.services.alert_questions import short_question_template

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
    alert_id = history.direct_alert_id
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


def resolve_short_question(history, collector):
    """缓存未命中或上下文不一致，保留原问法交给模型。命中后仍须执行本轮工具鉴权。"""
    if not history.previous_exchange or not (template := short_question_template(history.user_input)):
        return None
    user, reply = history.previous_exchange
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
        or turn == history.turn_id
        or turn != source.get("turn_id")
        or not isinstance(builtin := prop.get("builtin_property") or {}, dict)
        or not (message := builtin.get("message_id") or reply.get("message_id"))
        or builtin.get("tool_calls")
        or reply.get("tool_calls")
        or not isinstance(question, str)
        or len(question) > 128
        or not isinstance(answer, str)
        or len(answer) > _MAX_ANSWER
    ):
        return None
    try:
        alert_id = cache.get(_key(collector, turn, message, question, answer))
    except Exception as error:
        logger.warning("Cannot resolve alert follow-up, error_type=%s", type(error).__name__)
        return None
    if (
        isinstance(alert_id, str)
        and re.fullmatch(r"[0-9]{1,32}", alert_id)
        and _matches_page(history.alert_context, alert_id, collector.bk_biz_id)
    ):
        return template.format(alert_id)
    return None

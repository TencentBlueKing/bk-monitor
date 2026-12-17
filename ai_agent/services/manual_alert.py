"""跨轮次保存手动分析的未确认提交，前端重新生成时可以删除整段会话记录。"""

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import logging
import re
import secrets

from django.core.signing import BadSignature, Signer
from django.db import router, transaction

logger = logging.getLogger("ai_whale")


_ORIGIN = "manual_alert_origin"


def manual_progress_id(exchange, alert_id):
    """只从相邻、已完成的同告警回执恢复任务号，不读取答复正文。"""
    from ai_agent.services.alert_questions import progress_alert_id, start_alert_id

    if not exchange or not alert_id:
        return ""
    user, reply = exchange
    prop = reply.get("property") or {}
    extra = prop.get("extra") if isinstance(prop, dict) else None
    task = extra.get("manual_alert_task") if isinstance(extra, dict) else None
    task_id = task.get("analysis_id") if isinstance(task, dict) else None
    if (
        isinstance(task_id, str)
        and re.fullmatch(r"alert-v1-[a-f0-9]{32}", task_id)
        and reply.get("status") == "complete"
        and reply.get("role") in ("assistant", "ai")
        and user.get("role") == "user"
        and prop.get("turn_id")
        and prop["turn_id"] == (user.get("property") or {}).get("turn_id")
        and task.get("alert_id") == alert_id
        and alert_id in (start_alert_id(user.get("content")), progress_alert_id(user.get("content")))
    ):
        return task_id
    return ""


def manual_message(record, *, session_code, username, bk_biz_id):
    """重新生成会丢弃轮次和消息 ID，但保留 extra。仅接受本身份在原会话中原文重发的签名。"""
    from ai_agent.services.alert_questions import start_alert_id
    from ai_agent.services.generative_ui import normalize_bk_biz_id

    prop = record.get("property") or {}
    current = (
        (prop.get("builtin_property") or {}).get("message_id")
        or record.get("message_id")
        or record.get("id")
        or prop.get("turn_id")
    )
    content = record.get("content")
    if record.get("role") != "user" or not start_alert_id(content) or not current:
        return record, current
    # 普通会话不依赖可选的监控工具运行时。
    from ai_agent.services.observability_tools import capture_user_context

    identity = capture_user_context()
    biz = normalize_bk_biz_id(bk_biz_id)
    if (
        not identity
        or identity.username != username
        or not identity.tenant_id
        or not session_code
        or biz in (None, 0, -1, -2)
    ):
        return record, current
    extra = prop.get("extra") or {}
    if not isinstance(extra, dict):
        return record, current
    scope = [identity.tenant_id, username, biz, session_code, content]
    signer = Signer(salt="ai_whale.manual_alert." + hashlib.sha256(json.dumps(scope).encode()).hexdigest())
    token = extra.get(_ORIGIN)
    if isinstance(token, str) and len(token) <= 512:
        try:
            return record, signer.unsign(token)
        except BadSignature:
            # 编辑提问或切换上下文后，原请求标识失效。
            pass
    prop = {**prop, "extra": {**extra, _ORIGIN: signer.sign(str(current))}}
    return {**record, "property": prop}, current


@contextmanager
def _submission_records():
    from ai_whale.models import AIWhalePendingAlertSubmission

    db = router.db_for_write(AIWhalePendingAlertSubmission)
    with transaction.atomic(using=db):
        yield AIWhalePendingAlertSubmission.objects.using(db).select_for_update()


@dataclass
class ManualAlertSubmission:
    session_code: str
    message_id: str
    scope_digest: str = ""
    request_key: str = ""
    confirmed: bool = False
    retry_from_original: bool = False
    confirmed_analysis_id: str = ""

    def reserve(self, *, tenant_id, username, bk_biz_id, alert_id):
        identity = [tenant_id, username, bk_biz_id, self.session_code, alert_id]
        if not all(identity) or not self.message_id:
            raise ValueError("缺少手动分析上下文")
        self.scope_digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        # 作用域记录在未确认期间跨轮复用。每条消息另存一份映射，确认后重放仍使用原键。
        message_digest = hashlib.sha256(json.dumps([*identity, self.message_id]).encode()).hexdigest()
        with _submission_records() as records:
            pending, created = records.get_or_create(
                scope_digest=self.scope_digest, defaults={"request_key": secrets.token_hex(32)}
            )
            message, first = records.get_or_create(
                scope_digest=message_digest, defaults={"request_key": pending.request_key}
            )
            if created and not first:
                # 重放也可能超时。仅恢复本事务刚创建的作用域，不能覆盖另一条待确认请求。
                records.filter(scope_digest=self.scope_digest, request_key=pending.request_key).update(
                    request_key=message.request_key
                )
            # 另一条待确认请求占用作用域时，只有重放原消息才能继续使用本次的键。
            self.retry_from_original = not created and pending.request_key != message.request_key
            self.request_key = message.request_key
        return self.request_key

    def acknowledge(self):
        if not self.confirmed or not self.request_key:
            return
        try:
            # 迟到的确认不能删除下一次独立提交。
            with _submission_records() as records:
                records.filter(scope_digest=self.scope_digest, request_key=self.request_key).delete()
        except Exception as error:
            logger.warning("Failed to acknowledge manual alert submission: %s", type(error).__name__)

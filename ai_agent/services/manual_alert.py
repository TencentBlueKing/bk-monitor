"""跨轮次保存手动分析的未确认提交，前端重新生成时可以删除整段会话记录。"""

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import logging
import secrets

from django.db import router, transaction

logger = logging.getLogger("ai_whale")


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
                # 原消息重放无需占用下一次主动提交的作用域。
                records.filter(scope_digest=self.scope_digest, request_key=pending.request_key).delete()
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

"""跨轮次保存手动分析的未确认提交，前端重新生成时可以删除整段会话记录。"""

from dataclasses import dataclass
import hashlib
import json
import logging
import secrets

logger = logging.getLogger("ai_whale")


def _pending_requests():
    from ai_whale.models import AIWhalePendingAlertSubmission

    return AIWhalePendingAlertSubmission.objects


@dataclass
class ManualAlertSubmission:
    session_code: str
    scope_digest: str = ""
    request_key: str = ""
    confirmed: bool = False

    def reserve(self, *, tenant_id, username, bk_biz_id, alert_id):
        identity = [tenant_id, username, bk_biz_id, self.session_code, alert_id]
        if not all(identity):
            raise ValueError("缺少手动分析上下文")
        self.scope_digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        # 作用域为主键，并发提交也必须在调用 BkFara 前取得同一把键。
        row, _ = _pending_requests().get_or_create(
            scope_digest=self.scope_digest, defaults={"request_key": secrets.token_hex(32)}
        )
        self.request_key = row.request_key
        return self.request_key

    def acknowledge(self):
        if not self.confirmed or not self.request_key:
            return
        try:
            # 迟到的确认不能删除下一次独立提交。
            _pending_requests().filter(scope_digest=self.scope_digest, request_key=self.request_key).delete()
        except Exception as error:
            logger.warning("Failed to acknowledge manual alert submission: %s", type(error).__name__)

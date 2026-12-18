"""Durable publication storage for AI Whale Generative UI cards."""

from django.db import models


class AIWhaleGenerativeUIPublication(models.Model):
    """Server-validated Generative UI card publication bound to an authenticated chat turn."""

    STATUS_STAGED = "staged"
    STATUS_BOUND = "bound"
    STATUS_CHOICES = (
        (STATUS_STAGED, "Staged"),
        (STATUS_BOUND, "Bound"),
    )

    publication_id = models.CharField(primary_key=True, max_length=64)
    tenant_id = models.CharField(max_length=64, blank=True, default="")
    session_code = models.CharField(max_length=128)
    username = models.CharField(max_length=64)
    # Signed integer to support negative space IDs in BlueKing Monitor.
    bk_biz_id = models.IntegerField(null=True, blank=True)
    turn_id = models.CharField(max_length=128, blank=True, default="")
    assistant_message_id = models.CharField(max_length=128, blank=True, default="")
    sequence = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_STAGED)
    source_alert_id = models.CharField(max_length=64, blank=True, default="")
    contract_version = models.CharField(max_length=32, default="0.1.3")
    card_type = models.CharField(max_length=64)
    component = models.CharField(max_length=128)
    block_id = models.CharField(max_length=128, blank=True, default="")
    content_digest = models.CharField(max_length=64, blank=True, default="")
    title = models.CharField(max_length=200, blank=True, default="")
    spec = models.JSONField(default=dict)
    query_context = models.JSONField(default=dict)
    fallback_text = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_whale_generative_ui_publication"
        indexes = [
            models.Index(
                fields=("username", "session_code", "status", "created_at"),
                name="whale_genui_sess_stat_idx",
            ),
            models.Index(
                fields=("username", "session_code", "bk_biz_id", "status", "created_at"),
                name="whale_genui_biz_stat_idx",
            ),
            models.Index(
                fields=("turn_id", "content_digest"),
                name="whale_genui_turn_dig_idx",
            ),
        ]


class AIWhalePendingAlertSubmission(models.Model):
    """手动分析待确认的作用域及各消息的重放映射。仅存摘要和随机请求键。"""

    scope_digest = models.CharField(primary_key=True, max_length=64)
    request_key = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "ai_whale_pending_alert_submission"

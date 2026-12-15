"""Durable publication storage and cross-client session coordination for AI Whale."""

import uuid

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


class WhaleSessionBinding(models.Model):
    """Server-owned personal session binding and single-writer turn lock shared by Web and MCP."""

    SOURCE_WEB = "web"
    SOURCE_MCP = "mcp"
    SOURCE_LEGACY = "legacy"
    SOURCE_CHOICES = (
        (SOURCE_WEB, "Web"),
        (SOURCE_MCP, "MCP"),
        (SOURCE_LEGACY, "Legacy"),
    )

    STATE_IDLE = "idle"
    STATE_WEB_PENDING = "web_pending"
    STATE_RUNNING = "running"
    STATE_STOPPING = "stopping"
    STATE_RECONCILING = "reconciling"
    STATE_CHOICES = (
        (STATE_IDLE, "Idle"),
        (STATE_WEB_PENDING, "Web Pending"),
        (STATE_RUNNING, "Running"),
        (STATE_STOPPING, "Stopping"),
        (STATE_RECONCILING, "Reconciling"),
    )

    id = models.BigAutoField(primary_key=True)
    tenant_id = models.CharField(max_length=64)
    username = models.CharField(max_length=64)
    # Signed integer to support negative space IDs in BlueKing Monitor.
    bk_biz_id = models.IntegerField()
    session_code = models.CharField(max_length=128, unique=True)
    source = models.CharField(max_length=16, choices=SOURCE_CHOICES, default=SOURCE_MCP)
    state = models.CharField(max_length=24, choices=STATE_CHOICES, default=STATE_IDLE)
    active_request_id = models.UUIDField(null=True, blank=True)
    active_turn_id = models.CharField(max_length=128, blank=True, default="")
    active_message_id = models.CharField(max_length=128, blank=True, default="")
    lease_token = models.UUIDField(null=True, blank=True)
    generation = models.PositiveBigIntegerField(default=0)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    lease_until = models.DateTimeField(null=True, blank=True)
    cancel_requested_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_whale_session_binding"
        indexes = [
            models.Index(
                fields=("tenant_id", "username", "bk_biz_id", "updated_at"),
                name="whale_bind_owner_biz_idx",
            ),
            models.Index(
                fields=("state", "lease_until"),
                name="whale_bind_state_lease_idx",
            ),
        ]


class WhaleMCPRun(models.Model):
    """Idempotent async execution record for Monitor XiaoJing MCP turns."""

    STATUS_INITIALIZING = "initializing"
    STATUS_QUEUED = "queued"
    STATUS_RUNNING = "running"
    STATUS_STOPPING = "stopping"
    STATUS_RECONCILING = "reconciling"
    STATUS_SUCCEEDED = "succeeded"
    STATUS_FAILED = "failed"
    STATUS_CANCELLED = "cancelled"
    STATUS_TIMED_OUT = "timed_out"
    STATUS_NEEDS_WEB = "needs_web"
    STATUS_CHOICES = (
        (STATUS_INITIALIZING, "Initializing"),
        (STATUS_QUEUED, "Queued"),
        (STATUS_RUNNING, "Running"),
        (STATUS_STOPPING, "Stopping"),
        (STATUS_RECONCILING, "Reconciling"),
        (STATUS_SUCCEEDED, "Succeeded"),
        (STATUS_FAILED, "Failed"),
        (STATUS_CANCELLED, "Cancelled"),
        (STATUS_TIMED_OUT, "Timed Out"),
        (STATUS_NEEDS_WEB, "Needs Web"),
    )

    ACTIVE_STATUSES = (STATUS_INITIALIZING, STATUS_QUEUED, STATUS_RUNNING, STATUS_STOPPING, STATUS_RECONCILING)
    TERMINAL_STATUSES = (STATUS_SUCCEEDED, STATUS_FAILED, STATUS_CANCELLED, STATUS_TIMED_OUT, STATUS_NEEDS_WEB)

    request_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant_id = models.CharField(max_length=64)
    username = models.CharField(max_length=64)
    bk_biz_id = models.IntegerField()
    session_code = models.CharField(max_length=128)
    idempotency_digest = models.CharField(max_length=64, unique=True)
    input_digest = models.CharField(max_length=64)
    turn_id = models.CharField(max_length=128, blank=True, default="")
    user_message_id = models.CharField(max_length=128, blank=True, default="")
    assistant_message_id = models.CharField(max_length=128, blank=True, default="")
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default=STATUS_INITIALIZING)
    lease_token = models.UUIDField(null=True, blank=True)
    generation = models.PositiveBigIntegerField(default=0)
    dispatch_attempts = models.PositiveIntegerField(default=0)
    next_dispatch_at = models.DateTimeField(null=True, blank=True)
    last_dispatched_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    lease_until = models.DateTimeField(null=True, blank=True)
    cancel_requested_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    deadline_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    progress = models.JSONField(default=dict)
    error_code = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_whale_mcp_run"
        indexes = [
            models.Index(
                fields=("tenant_id", "username", "session_code", "created_at"),
                name="whale_run_owner_sess_idx",
            ),
            models.Index(
                fields=("status", "next_dispatch_at"),
                name="whale_run_dispatch_idx",
            ),
            models.Index(
                fields=("status", "lease_until"),
                name="whale_run_lease_idx",
            ),
            models.Index(
                fields=("expires_at",),
                name="whale_run_expires_idx",
            ),
        ]

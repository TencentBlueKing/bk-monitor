"""Database-backed single-writer coordination, leases, idempotency, and cancellation for Web + MCP."""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound, PermissionDenied

from ai_whale.mcp.contracts import (
    compute_idempotency_digest,
    compute_input_digest,
)
from ai_whale.mcp.settings import max_concurrent_runs_per_user
from ai_whale.models import WhaleMCPRun, WhaleSessionBinding

logger = logging.getLogger("ai_whale")

LEASE_SECONDS = 60
HEARTBEAT_INTERVAL_SECONDS = 10
HEARTBEAT_STALE_SECONDS = 45
WEB_PENDING_TTL_SECONDS = 60
QUEUED_STALE_SECONDS = 120
RUN_LIFETIME_SECONDS = 900
IDEMPOTENCY_TTL_DAYS = 7


class SessionBusy(APIException):
    status_code = 409
    default_detail = "当前会话有一轮问答正在执行，请等待完成或先停止后再继续。"


class IdempotencyConflict(APIException):
    status_code = 409
    default_detail = "该 idempotency_key 已被不同的请求参数使用，请生成新的幂等键。"


class SessionWebRequired(APIException):
    status_code = 409
    default_detail = "当前会话存在未完成的网页轮次，请先在监控网页确认或停止后再试。"


class ConcurrentRunLimitExceeded(APIException):
    status_code = 429
    default_detail = "当前账号正在执行的异步小鲸问答数量已达上限，请等待部分完成后重试。"


def _empty_progress(stage: str) -> dict[str, Any]:
    return {
        "stage": stage,
        "steps": 0,
        "active_tool": "",
        "tool_calls_started": 0,
        "tool_calls_completed": 0,
    }


class CoordinatedRunHandle:
    """Adapter compatible with ai_agent.services.agui.ChatRun for coordinated Web and MCP turns."""

    def __init__(
        self,
        *,
        session_code: str,
        username: str,
        tenant_id: str,
        lease_token: uuid.UUID,
        generation: int,
        request_id: uuid.UUID | None = None,
        is_mcp: bool = False,
    ):
        self.session_code = session_code
        self.username = username
        self.tenant_id = tenant_id
        self.lease_token = lease_token
        self.generation = generation
        self.request_id = request_id
        self.is_mcp = is_mcp
        self._closed = False

    def cancelled(self) -> bool:
        if self.is_mcp and self.request_id is not None:
            return WhaleSessionCoordinator.is_mcp_run_cancelled(self.request_id, self.lease_token, self.generation)
        return WhaleSessionCoordinator.is_web_turn_cancelled(self.session_code, self.lease_token, self.generation)

    def owns_lease(self) -> bool:
        """Return True only while this exact lease_token/generation still owns write rights."""
        now = timezone.now()
        if self.is_mcp and self.request_id is not None:
            row = (
                WhaleMCPRun.objects.filter(pk=self.request_id)
                .values("status", "lease_token", "generation", "lease_until", "deadline_at", "cancel_requested_at")
                .first()
            )
            if row is None:
                return False
            if row["lease_token"] != self.lease_token or row["generation"] != self.generation:
                return False
            if row["status"] not in {WhaleMCPRun.STATUS_RUNNING, WhaleMCPRun.STATUS_INITIALIZING}:
                return False
            if row["cancel_requested_at"] is not None:
                return False
            if row["deadline_at"] and row["deadline_at"] <= now:
                return False
            if row["lease_until"] and row["lease_until"] <= now:
                return False
            return True

        row = (
            WhaleSessionBinding.objects.filter(session_code=self.session_code)
            .values("state", "lease_token", "generation", "lease_until", "cancel_requested_at")
            .first()
        )
        if row is None:
            return False
        if row["lease_token"] != self.lease_token or row["generation"] != self.generation:
            return False
        if row["state"] != WhaleSessionBinding.STATE_RUNNING or row["cancel_requested_at"] is not None:
            return False
        if row["lease_until"] and row["lease_until"] <= now:
            return False
        return True

    def refresh_web_heartbeat(self) -> bool:
        if self.is_mcp:
            return False
        now = timezone.now()
        return bool(
            WhaleSessionBinding.objects.filter(
                session_code=self.session_code,
                state=WhaleSessionBinding.STATE_RUNNING,
                active_request_id__isnull=True,
                lease_token=self.lease_token,
                generation=self.generation,
                cancel_requested_at__isnull=True,
            ).update(
                heartbeat_at=now,
                lease_until=now + timedelta(seconds=RUN_LIFETIME_SECONDS),
                updated_at=now,
            )
        )

    def close(self) -> None:
        # MCP worker owns lease lifecycle externally until AIDEV persistence is verified.
        if self.is_mcp or self._closed:
            return
        self._closed = True
        WhaleSessionCoordinator.release_web_turn(
            session_code=self.session_code,
            lease_token=self.lease_token,
            generation=self.generation,
        )


class WhaleSessionCoordinator:
    """Short-transaction DB coordinator for Web and MCP personal Monitor XiaoJing sessions."""

    @staticmethod
    def register_session_binding(
        *,
        tenant_id: str,
        username: str,
        bk_biz_id: int,
        session_code: str,
        source: str = WhaleSessionBinding.SOURCE_WEB,
    ) -> WhaleSessionBinding:
        """Create or verify a server-owned session binding (caller MUST verify AIDEV ownership first)."""
        with transaction.atomic():
            binding = WhaleSessionBinding.objects.select_for_update().filter(session_code=session_code).first()
            if binding is not None:
                if (binding.tenant_id, binding.username) != (tenant_id, username):
                    raise PermissionDenied("当前账号无权绑定该小鲸会话")
                if binding.bk_biz_id != bk_biz_id:
                    raise PermissionDenied("该会话已绑定至其他业务空间")
                return binding
            return WhaleSessionBinding.objects.create(
                tenant_id=tenant_id,
                username=username,
                bk_biz_id=bk_biz_id,
                session_code=session_code,
                source=source,
                state=WhaleSessionBinding.STATE_IDLE,
            )

    @staticmethod
    def get_owned_binding(
        *,
        tenant_id: str,
        username: str,
        session_code: str,
        bk_biz_id: int | None = None,
    ) -> WhaleSessionBinding | None:
        qs = WhaleSessionBinding.objects.filter(
            tenant_id=tenant_id,
            username=username,
            session_code=session_code,
        )
        if bk_biz_id is not None:
            qs = qs.filter(bk_biz_id=bk_biz_id)
        return qs.first()

    @staticmethod
    def has_binding(session_code: str) -> bool:
        return WhaleSessionBinding.objects.filter(session_code=session_code).exists()

    @staticmethod
    def assert_session_writable(*, tenant_id: str, username: str, session_code: str) -> None:
        """Block destructive history edits when a session is actively held by a running MCP turn."""
        now = timezone.now()
        with transaction.atomic():
            binding = WhaleSessionBinding.objects.select_for_update().filter(session_code=session_code).first()
            if binding is None:
                return
            if (binding.tenant_id, binding.username) != (tenant_id, username):
                raise PermissionDenied("当前账号无权修改该小鲸会话")
            WhaleSessionCoordinator._expire_stale_binding_locked(binding, now)
            if binding.state != WhaleSessionBinding.STATE_IDLE and binding.active_request_id is not None:
                raise SessionBusy()

    @staticmethod
    def _expire_stale_binding_locked(binding: WhaleSessionBinding, now) -> bool:
        """Release expired web_pending or orphaned web-only running/stopping locks inside atomic tx."""
        if binding.state == WhaleSessionBinding.STATE_IDLE:
            return False
        if binding.active_request_id is not None:
            run = WhaleMCPRun.objects.filter(pk=binding.active_request_id).values("status").first()
            if run is None or run["status"] in WhaleMCPRun.TERMINAL_STATUSES:
                binding.state = WhaleSessionBinding.STATE_IDLE
                binding.active_request_id = None
                binding.active_turn_id = ""
                binding.active_message_id = ""
                binding.lease_token = None
                binding.lease_until = None
                binding.cancel_requested_at = None
                binding.save(
                    update_fields=[
                        "state",
                        "active_request_id",
                        "active_turn_id",
                        "active_message_id",
                        "lease_token",
                        "lease_until",
                        "cancel_requested_at",
                        "updated_at",
                    ]
                )
                return True
            return False

        # Web-only pending / running / stopping lock with expired lease.
        expired = False
        if binding.lease_until is not None and binding.lease_until <= now:
            expired = True
        elif binding.state == WhaleSessionBinding.STATE_WEB_PENDING and binding.updated_at <= now - timedelta(
            seconds=WEB_PENDING_TTL_SECONDS
        ):
            expired = True
        elif binding.state in {WhaleSessionBinding.STATE_RUNNING, WhaleSessionBinding.STATE_STOPPING} and (
            binding.updated_at <= now - timedelta(seconds=RUN_LIFETIME_SECONDS)
        ):
            expired = True

        if expired:
            binding.state = WhaleSessionBinding.STATE_IDLE
            binding.active_turn_id = ""
            binding.active_message_id = ""
            binding.lease_token = None
            binding.lease_until = None
            binding.cancel_requested_at = None
            binding.save(
                update_fields=[
                    "state",
                    "active_turn_id",
                    "active_message_id",
                    "lease_token",
                    "lease_until",
                    "cancel_requested_at",
                    "updated_at",
                ]
            )
            return True
        return False

    @classmethod
    def claim_web_pending(
        cls,
        *,
        tenant_id: str,
        username: str,
        bk_biz_id: int,
        session_code: str,
        turn_id: str = "",
        message_id: str = "",
        allow_create_binding: bool = True,
    ) -> tuple[uuid.UUID, int] | None:
        """Claim web_pending occupancy BEFORE saving a Web user message to AIDEV."""
        now = timezone.now()
        with transaction.atomic():
            binding = WhaleSessionBinding.objects.select_for_update().filter(session_code=session_code).first()
            if binding is None:
                if not allow_create_binding:
                    return None
                binding = WhaleSessionBinding.objects.create(
                    tenant_id=tenant_id,
                    username=username,
                    bk_biz_id=bk_biz_id,
                    session_code=session_code,
                    source=WhaleSessionBinding.SOURCE_WEB,
                    state=WhaleSessionBinding.STATE_IDLE,
                )
            else:
                if (binding.tenant_id, binding.username) != (tenant_id, username):
                    raise PermissionDenied("当前账号无权操作该小鲸会话")
                if binding.bk_biz_id != bk_biz_id:
                    raise PermissionDenied("当前会话已绑定至其他业务空间")
                cls._expire_stale_binding_locked(binding, now)

            if binding.state != WhaleSessionBinding.STATE_IDLE:
                raise SessionBusy()

            lease_token = uuid.uuid4()
            generation = binding.generation + 1
            binding.state = WhaleSessionBinding.STATE_WEB_PENDING
            binding.active_request_id = None
            binding.active_turn_id = str(turn_id or "")[:128]
            binding.active_message_id = str(message_id or "")[:128]
            binding.lease_token = lease_token
            binding.generation = generation
            binding.heartbeat_at = now
            binding.lease_until = now + timedelta(seconds=WEB_PENDING_TTL_SECONDS)
            binding.cancel_requested_at = None
            binding.save(
                update_fields=[
                    "state",
                    "active_request_id",
                    "active_turn_id",
                    "active_message_id",
                    "lease_token",
                    "generation",
                    "heartbeat_at",
                    "lease_until",
                    "cancel_requested_at",
                    "updated_at",
                ]
            )
            return lease_token, generation

    @classmethod
    def bind_web_pending_message(
        cls,
        *,
        session_code: str,
        lease_token: uuid.UUID,
        generation: int,
        turn_id: str = "",
        message_id: str = "",
    ) -> None:
        now = timezone.now()
        WhaleSessionBinding.objects.filter(
            session_code=session_code,
            state=WhaleSessionBinding.STATE_WEB_PENDING,
            lease_token=lease_token,
            generation=generation,
        ).update(
            active_turn_id=str(turn_id or "")[:128],
            active_message_id=str(message_id or "")[:128],
            lease_until=now + timedelta(seconds=WEB_PENDING_TTL_SECONDS),
            updated_at=now,
        )

    @classmethod
    def upgrade_web_running(
        cls,
        *,
        tenant_id: str,
        username: str,
        bk_biz_id: int,
        session_code: str,
        message_id: str = "",
        alternate_message_ids: tuple[str, ...] = (),
        turn_id: str = "",
        allow_create_binding: bool = True,
    ) -> CoordinatedRunHandle | None:
        """Upgrade a web_pending (or idle verified) session lock to running for Web completion."""
        now = timezone.now()
        acceptable_ids = {str(mid) for mid in (message_id, *alternate_message_ids) if mid}
        with transaction.atomic():
            binding = WhaleSessionBinding.objects.select_for_update().filter(session_code=session_code).first()
            if binding is None:
                if not allow_create_binding:
                    return None
                binding = WhaleSessionBinding.objects.create(
                    tenant_id=tenant_id,
                    username=username,
                    bk_biz_id=bk_biz_id,
                    session_code=session_code,
                    source=WhaleSessionBinding.SOURCE_WEB,
                    state=WhaleSessionBinding.STATE_IDLE,
                )
            else:
                if (binding.tenant_id, binding.username) != (tenant_id, username):
                    raise PermissionDenied("当前账号无权操作该小鲸会话")
                if binding.bk_biz_id != bk_biz_id:
                    raise PermissionDenied("当前会话已绑定至其他业务空间")
                cls._expire_stale_binding_locked(binding, now)

            if binding.state == WhaleSessionBinding.STATE_WEB_PENDING:
                expected_msg = binding.active_message_id
                if expected_msg and acceptable_ids and expected_msg not in acceptable_ids:
                    # Also allow stored composite "client_id|db_id" matching.
                    stored_parts = {p for p in expected_msg.split("|") if p}
                    if not (stored_parts & acceptable_ids):
                        raise SessionBusy("网页消息轮次与待执行占位不一致")
            elif binding.state != WhaleSessionBinding.STATE_IDLE:
                raise SessionBusy()

            lease_token = uuid.uuid4()
            generation = binding.generation + 1
            binding.state = WhaleSessionBinding.STATE_RUNNING
            binding.active_request_id = None
            binding.active_turn_id = str(turn_id or binding.active_turn_id or "")[:128]
            binding.active_message_id = str(message_id or binding.active_message_id or "")[:128]
            binding.lease_token = lease_token
            binding.generation = generation
            binding.heartbeat_at = now
            binding.lease_until = now + timedelta(seconds=RUN_LIFETIME_SECONDS)
            binding.cancel_requested_at = None
            binding.save(
                update_fields=[
                    "state",
                    "active_request_id",
                    "active_turn_id",
                    "active_message_id",
                    "lease_token",
                    "generation",
                    "heartbeat_at",
                    "lease_until",
                    "cancel_requested_at",
                    "updated_at",
                ]
            )
            return CoordinatedRunHandle(
                session_code=session_code,
                username=username,
                tenant_id=tenant_id,
                lease_token=lease_token,
                generation=generation,
                is_mcp=False,
            )

    @staticmethod
    def release_web_turn(*, session_code: str, lease_token: uuid.UUID, generation: int) -> bool:
        now = timezone.now()
        updated = WhaleSessionBinding.objects.filter(
            session_code=session_code,
            active_request_id__isnull=True,
            lease_token=lease_token,
            generation=generation,
        ).update(
            state=WhaleSessionBinding.STATE_IDLE,
            active_turn_id="",
            active_message_id="",
            lease_token=None,
            lease_until=None,
            cancel_requested_at=None,
            updated_at=now,
        )
        return bool(updated)

    @staticmethod
    def is_web_turn_cancelled(session_code: str, lease_token: uuid.UUID, generation: int) -> bool:
        row = (
            WhaleSessionBinding.objects.filter(session_code=session_code)
            .values("state", "lease_token", "generation", "cancel_requested_at")
            .first()
        )
        if row is None:
            return True
        if row["lease_token"] != lease_token or row["generation"] != generation:
            return True
        return row["state"] == WhaleSessionBinding.STATE_STOPPING or row["cancel_requested_at"] is not None

    @classmethod
    def reserve_mcp_run(
        cls,
        *,
        tenant_id: str,
        username: str,
        bk_biz_id: int,
        session_code: str,
        idempotency_key: str,
        normalized_input: dict[str, Any],
        source: str = WhaleSessionBinding.SOURCE_MCP,
    ) -> tuple[WhaleMCPRun, bool]:
        """Atomically reserve an idempotent WhaleMCPRun and session single-writer slot.

        Returns (run, created). Handles IntegrityError cleanly outside rolled-back transactions
        and serializes per-(tenant, username) active run accounting via row-level locks.
        """
        idem_digest = compute_idempotency_digest(tenant_id, username, idempotency_key)
        in_digest = compute_input_digest(normalized_input)
        now = timezone.now()

        # Fast-path idempotency check before taking locks.
        existing = WhaleMCPRun.objects.filter(idempotency_digest=idem_digest).first()
        if existing is not None:
            if (existing.tenant_id, existing.username) != (tenant_id, username):
                raise PermissionDenied("无权访问该运行记录")
            if existing.status in WhaleMCPRun.TERMINAL_STATUSES and existing.expires_at <= now:
                WhaleMCPRun.objects.filter(pk=existing.pk, status__in=WhaleMCPRun.TERMINAL_STATUSES).delete()
            else:
                if existing.input_digest != in_digest:
                    raise IdempotencyConflict()
                return existing, False

        try:
            with transaction.atomic():
                existing = WhaleMCPRun.objects.select_for_update().filter(idempotency_digest=idem_digest).first()
                if existing is not None:
                    if existing.status in WhaleMCPRun.TERMINAL_STATUSES and existing.expires_at <= now:
                        existing.delete()
                    else:
                        if existing.input_digest != in_digest:
                            raise IdempotencyConflict()
                        return existing, False

                # Serialize per-(tenant, username) concurrency accounting on active rows + user bindings.
                active_ids = list(
                    WhaleMCPRun.objects.select_for_update()
                    .filter(
                        tenant_id=tenant_id,
                        username=username,
                        status__in=WhaleMCPRun.ACTIVE_STATUSES,
                    )
                    .order_by("created_at")
                    .values_list("request_id", flat=True)
                )
                if len(active_ids) >= max_concurrent_runs_per_user():
                    raise ConcurrentRunLimitExceeded()

                binding = WhaleSessionBinding.objects.select_for_update().filter(session_code=session_code).first()
                if binding is None:
                    binding = WhaleSessionBinding.objects.create(
                        tenant_id=tenant_id,
                        username=username,
                        bk_biz_id=bk_biz_id,
                        session_code=session_code,
                        source=source,
                        state=WhaleSessionBinding.STATE_IDLE,
                    )
                else:
                    if (binding.tenant_id, binding.username) != (tenant_id, username):
                        raise PermissionDenied("当前账号无权操作该小鲸会话")
                    if binding.bk_biz_id != bk_biz_id:
                        raise PermissionDenied("指定业务与原会话归属业务不一致")
                    cls._expire_stale_binding_locked(binding, now)

                if binding.state != WhaleSessionBinding.STATE_IDLE:
                    raise SessionBusy()

                # Re-check idempotency after acquiring binding lock to close races cleanly.
                existing_after = WhaleMCPRun.objects.filter(idempotency_digest=idem_digest).first()
                if existing_after is not None:
                    if existing_after.input_digest != in_digest:
                        raise IdempotencyConflict()
                    return existing_after, False

                request_id = uuid.uuid4()
                turn_id = str(request_id)
                user_message_id = f"{turn_id}:user"
                assistant_message_id = f"{turn_id}:assistant"
                lease_token = uuid.uuid4()
                generation = binding.generation + 1

                run = WhaleMCPRun.objects.create(
                    request_id=request_id,
                    tenant_id=tenant_id,
                    username=username,
                    bk_biz_id=bk_biz_id,
                    session_code=session_code,
                    idempotency_digest=idem_digest,
                    input_digest=in_digest,
                    turn_id=turn_id,
                    user_message_id=user_message_id,
                    assistant_message_id=assistant_message_id,
                    status=WhaleMCPRun.STATUS_INITIALIZING,
                    lease_token=lease_token,
                    generation=generation,
                    lease_until=now + timedelta(seconds=LEASE_SECONDS),
                    deadline_at=now + timedelta(seconds=RUN_LIFETIME_SECONDS),
                    expires_at=now + timedelta(days=IDEMPOTENCY_TTL_DAYS),
                    progress=_empty_progress("initializing"),
                )

                binding.state = WhaleSessionBinding.STATE_RUNNING
                binding.active_request_id = request_id
                binding.active_turn_id = turn_id
                binding.active_message_id = user_message_id
                binding.lease_token = lease_token
                binding.generation = generation
                binding.heartbeat_at = now
                binding.lease_until = now + timedelta(seconds=LEASE_SECONDS)
                binding.cancel_requested_at = None
                binding.save(
                    update_fields=[
                        "state",
                        "active_request_id",
                        "active_turn_id",
                        "active_message_id",
                        "lease_token",
                        "generation",
                        "heartbeat_at",
                        "lease_until",
                        "cancel_requested_at",
                        "updated_at",
                    ]
                )
                return run, True
        except IntegrityError:
            # Transaction has cleanly rolled back; read committed winner outside the failed tx.
            existing = WhaleMCPRun.objects.filter(idempotency_digest=idem_digest).first()
            if existing is not None:
                if (existing.tenant_id, existing.username) != (tenant_id, username):
                    raise PermissionDenied("无权访问该运行记录") from None
                if existing.input_digest != in_digest:
                    raise IdempotencyConflict() from None
                return existing, False
            raise SessionBusy() from None

    @staticmethod
    def is_initializing_lease_valid(request_id: uuid.UUID, lease_token: uuid.UUID, generation: int) -> bool:
        now = timezone.now()
        row = (
            WhaleMCPRun.objects.filter(pk=request_id)
            .values("status", "lease_token", "generation", "lease_until", "deadline_at", "cancel_requested_at")
            .first()
        )
        if row is None:
            return False
        if row["status"] != WhaleMCPRun.STATUS_INITIALIZING:
            return False
        if row["lease_token"] != lease_token or row["generation"] != generation:
            return False
        if row["cancel_requested_at"] is not None:
            return False
        if row["deadline_at"] and row["deadline_at"] <= now:
            return False
        if row["lease_until"] and row["lease_until"] <= now:
            return False
        return True

    @staticmethod
    def mark_run_queued(run: WhaleMCPRun) -> bool:
        now = timezone.now()
        with transaction.atomic():
            updated = WhaleMCPRun.objects.filter(
                pk=run.pk,
                status=WhaleMCPRun.STATUS_INITIALIZING,
                lease_token=run.lease_token,
                generation=run.generation,
                cancel_requested_at__isnull=True,
                lease_until__gt=now,
                deadline_at__gt=now,
            ).update(
                status=WhaleMCPRun.STATUS_QUEUED,
                next_dispatch_at=now,
                lease_until=now + timedelta(seconds=QUEUED_STALE_SECONDS),
                progress=_empty_progress("queued"),
                updated_at=now,
            )
            if not updated:
                return False
            WhaleSessionBinding.objects.filter(
                session_code=run.session_code,
                active_request_id=run.pk,
                generation=run.generation,
            ).update(
                lease_until=now + timedelta(seconds=QUEUED_STALE_SECONDS),
                updated_at=now,
            )
            return True

    @staticmethod
    def mark_run_dispatched(request_id: str | uuid.UUID, *, backoff_seconds: int = 15) -> bool:
        """Record immediate broker enqueue so periodic dispatcher does not double-send."""
        now = timezone.now()
        with transaction.atomic():
            run = WhaleMCPRun.objects.select_for_update().filter(pk=request_id).first()
            if run is None or run.status != WhaleMCPRun.STATUS_QUEUED:
                return False
            run.dispatch_attempts += 1
            run.last_dispatched_at = now
            run.next_dispatch_at = now + timedelta(seconds=max(5, backoff_seconds))
            run.save(update_fields=["dispatch_attempts", "last_dispatched_at", "next_dispatch_at", "updated_at"])
            return True

    @staticmethod
    def claim_queued_run(request_id: str | uuid.UUID) -> WhaleMCPRun | None:
        """Atomically claim a queued run for execution with a fresh lease_token & generation."""
        now = timezone.now()
        with transaction.atomic():
            run = WhaleMCPRun.objects.select_for_update().filter(pk=request_id).first()
            if run is None or run.status != WhaleMCPRun.STATUS_QUEUED:
                return None
            if run.cancel_requested_at is not None or run.deadline_at <= now:
                return None
            lease_token = uuid.uuid4()
            generation = run.generation + 1
            run.status = WhaleMCPRun.STATUS_RUNNING
            run.lease_token = lease_token
            run.generation = generation
            run.started_at = now
            run.heartbeat_at = now
            run.lease_until = now + timedelta(seconds=LEASE_SECONDS)
            run.progress = _empty_progress("running")
            run.save(
                update_fields=[
                    "status",
                    "lease_token",
                    "generation",
                    "started_at",
                    "heartbeat_at",
                    "lease_until",
                    "progress",
                    "updated_at",
                ]
            )
            WhaleSessionBinding.objects.filter(
                session_code=run.session_code,
                active_request_id=run.pk,
            ).update(
                state=WhaleSessionBinding.STATE_RUNNING,
                lease_token=lease_token,
                generation=generation,
                heartbeat_at=now,
                lease_until=now + timedelta(seconds=LEASE_SECONDS),
                updated_at=now,
            )
            return run

    @staticmethod
    def refresh_run_heartbeat(
        request_id: uuid.UUID,
        lease_token: uuid.UUID,
        generation: int,
        *,
        progress: dict[str, Any] | None = None,
    ) -> bool:
        now = timezone.now()
        updates: dict[str, Any] = {
            "heartbeat_at": now,
            "lease_until": now + timedelta(seconds=LEASE_SECONDS),
            "updated_at": now,
        }
        if progress is not None:
            updates["progress"] = progress
        with transaction.atomic():
            updated = WhaleMCPRun.objects.filter(
                pk=request_id,
                status=WhaleMCPRun.STATUS_RUNNING,
                lease_token=lease_token,
                generation=generation,
                cancel_requested_at__isnull=True,
                lease_until__gt=now,
                deadline_at__gt=now,
            ).update(**updates)
            if not updated:
                return False
            WhaleSessionBinding.objects.filter(
                active_request_id=request_id,
                lease_token=lease_token,
                generation=generation,
            ).update(
                heartbeat_at=now,
                lease_until=now + timedelta(seconds=LEASE_SECONDS),
                updated_at=now,
            )
            return True

    @staticmethod
    def is_mcp_run_cancelled(request_id: uuid.UUID, lease_token: uuid.UUID, generation: int) -> bool:
        row = (
            WhaleMCPRun.objects.filter(pk=request_id)
            .values("status", "lease_token", "generation", "cancel_requested_at", "deadline_at")
            .first()
        )
        if row is None:
            return True
        if row["lease_token"] != lease_token or row["generation"] != generation:
            return True
        if row["deadline_at"] and row["deadline_at"] <= timezone.now():
            return True
        return row["status"] != WhaleMCPRun.STATUS_RUNNING or row["cancel_requested_at"] is not None

    @staticmethod
    def finish_run(
        *,
        request_id: uuid.UUID,
        lease_token: uuid.UUID,
        generation: int,
        status: str,
        error_code: str = "",
        progress: dict[str, Any] | None = None,
        assistant_message_id: str = "",
        from_reconciler: bool = False,
    ) -> bool:
        """Atomically commit terminal status and release the session binding if lease still owned."""
        if status not in WhaleMCPRun.TERMINAL_STATUSES:
            raise ValueError(f"Unsupported terminal status: {status}")
        now = timezone.now()
        with transaction.atomic():
            run = WhaleMCPRun.objects.select_for_update().filter(pk=request_id).first()
            if run is None or run.status in WhaleMCPRun.TERMINAL_STATUSES:
                return False
            if run.lease_token != lease_token or run.generation != generation:
                return False
            # Workers MUST NOT turn a stopping/cancel-requested run into succeeded.
            if not from_reconciler and status == WhaleMCPRun.STATUS_SUCCEEDED:
                if run.status == WhaleMCPRun.STATUS_STOPPING or run.cancel_requested_at is not None:
                    return False

            run.status = status
            run.error_code = str(error_code or "")[:64]
            run.finished_at = now
            run.lease_until = None
            if assistant_message_id:
                run.assistant_message_id = str(assistant_message_id)[:128]
            if progress is not None:
                run.progress = progress
            run.save(
                update_fields=[
                    "status",
                    "error_code",
                    "finished_at",
                    "lease_until",
                    "assistant_message_id",
                    "progress",
                    "updated_at",
                ]
            )
            WhaleSessionBinding.objects.filter(
                session_code=run.session_code,
                active_request_id=run.pk,
                generation=generation,
            ).update(
                state=WhaleSessionBinding.STATE_IDLE,
                active_request_id=None,
                active_turn_id="",
                active_message_id="",
                lease_token=None,
                lease_until=None,
                cancel_requested_at=None,
                updated_at=now,
            )
            return True

    @staticmethod
    def cancel_run_by_id(
        *,
        tenant_id: str,
        username: str,
        request_id: str | uuid.UUID,
        session_code: str = "",
    ) -> dict[str, Any]:
        """Precisely cancel one owned MCP run without releasing in-flight remote writers prematurely."""
        try:
            uid = uuid.UUID(str(request_id))
        except (ValueError, TypeError) as exc:
            raise NotFound("找不到指定的运行记录") from exc

        now = timezone.now()
        with transaction.atomic():
            run = WhaleMCPRun.objects.select_for_update().filter(pk=uid).first()
            if run is None or (run.tenant_id, run.username) != (tenant_id, username):
                raise NotFound("找不到指定的运行记录")
            if session_code and run.session_code != session_code:
                raise NotFound("该运行记录不属于指定会话")

            if run.status in WhaleMCPRun.TERMINAL_STATUSES:
                return {
                    "request_id": str(run.pk),
                    "session_code": run.session_code,
                    "bk_biz_id": run.bk_biz_id,
                    "status": run.status,
                    "cancel_requested": run.cancel_requested_at is not None,
                    "terminal": True,
                }

            # ONLY queued runs (no active remote writer yet) can immediately cancel and release lock!
            if run.status == WhaleMCPRun.STATUS_QUEUED:
                run.status = WhaleMCPRun.STATUS_CANCELLED
                run.cancel_requested_at = now
                run.finished_at = now
                run.lease_until = None
                run.save(
                    update_fields=[
                        "status",
                        "cancel_requested_at",
                        "finished_at",
                        "lease_until",
                        "updated_at",
                    ]
                )
                WhaleSessionBinding.objects.filter(
                    session_code=run.session_code,
                    active_request_id=run.pk,
                ).update(
                    state=WhaleSessionBinding.STATE_IDLE,
                    active_request_id=None,
                    active_turn_id="",
                    active_message_id="",
                    lease_token=None,
                    lease_until=None,
                    cancel_requested_at=None,
                    updated_at=now,
                )
                return {
                    "request_id": str(run.pk),
                    "session_code": run.session_code,
                    "bk_biz_id": run.bk_biz_id,
                    "status": run.status,
                    "cancel_requested": True,
                    "terminal": True,
                }

            # initializing / running / stopping / reconciling -> cooperative stop while holding lock
            # until the active remote HTTP writer or worker exits cleanly and releases the lease.
            if run.status in {WhaleMCPRun.STATUS_INITIALIZING, WhaleMCPRun.STATUS_RUNNING}:
                run.status = WhaleMCPRun.STATUS_STOPPING
            if run.cancel_requested_at is None:
                run.cancel_requested_at = now
            run.save(update_fields=["status", "cancel_requested_at", "updated_at"])
            WhaleSessionBinding.objects.filter(
                session_code=run.session_code,
                active_request_id=run.pk,
            ).update(
                state=WhaleSessionBinding.STATE_STOPPING,
                cancel_requested_at=now,
                updated_at=now,
            )
            return {
                "request_id": str(run.pk),
                "session_code": run.session_code,
                "bk_biz_id": run.bk_biz_id,
                "status": run.status,
                "cancel_requested": True,
                "terminal": False,
            }

    @classmethod
    def stop_session_turn(
        cls,
        *,
        tenant_id: str,
        username: str,
        session_code: str,
        web_only: bool = True,
    ) -> bool:
        """Stop the active turn on an owned session (by default Web Stop only stops Web turns)."""
        now = timezone.now()
        with transaction.atomic():
            binding = WhaleSessionBinding.objects.select_for_update().filter(session_code=session_code).first()
            if binding is None or (binding.tenant_id, binding.username) != (tenant_id, username):
                return False
            if binding.state == WhaleSessionBinding.STATE_IDLE:
                return False
            if binding.active_request_id is not None:
                if web_only:
                    return False
                run = WhaleMCPRun.objects.select_for_update().filter(pk=binding.active_request_id).first()
                if run is None or run.status in WhaleMCPRun.TERMINAL_STATUSES:
                    return False
                if run.status in {WhaleMCPRun.STATUS_INITIALIZING, WhaleMCPRun.STATUS_RUNNING}:
                    run.status = WhaleMCPRun.STATUS_STOPPING
                if run.cancel_requested_at is None:
                    run.cancel_requested_at = now
                run.save(update_fields=["status", "cancel_requested_at", "updated_at"])
                binding.state = WhaleSessionBinding.STATE_STOPPING
                binding.cancel_requested_at = now
                binding.save(update_fields=["state", "cancel_requested_at", "updated_at"])
                return True

            # Unstarted web_pending can release immediately; active Web running marks stopping.
            if binding.state == WhaleSessionBinding.STATE_WEB_PENDING:
                binding.state = WhaleSessionBinding.STATE_IDLE
                binding.active_turn_id = ""
                binding.active_message_id = ""
                binding.lease_token = None
                binding.lease_until = None
                binding.cancel_requested_at = None
                binding.save(
                    update_fields=[
                        "state",
                        "active_turn_id",
                        "active_message_id",
                        "lease_token",
                        "lease_until",
                        "cancel_requested_at",
                        "updated_at",
                    ]
                )
                return True

            binding.state = WhaleSessionBinding.STATE_STOPPING
            binding.cancel_requested_at = now
            binding.save(update_fields=["state", "cancel_requested_at", "updated_at"])
            return True

    @staticmethod
    def cleanup_expired_terminal_runs(*, limit: int = 200) -> int:
        """Delete expired terminal WhaleMCPRun records so idempotency keys & progress expire cleanly."""
        now = timezone.now()
        expired_ids = list(
            WhaleMCPRun.objects.filter(
                status__in=WhaleMCPRun.TERMINAL_STATUSES,
                expires_at__lte=now,
            )
            .order_by("expires_at")
            .values_list("request_id", flat=True)[:limit]
        )
        if not expired_ids:
            return 0
        deleted, _ = WhaleMCPRun.objects.filter(
            request_id__in=expired_ids,
            status__in=WhaleMCPRun.TERMINAL_STATUSES,
        ).delete()
        return int(deleted)

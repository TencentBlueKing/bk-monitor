"""Explicit SchedulerCelery task dispatch and expired-run reconciliation for AI Whale MCP.

IMPORTANT: Under settings.ROLE == "api", the default Celery app enables task_always_eager = True,
and Web/API roles do NOT define Worker-only REDIS_CELERY_CONF. Therefore async MCP turns NEVER use
the default Celery app's .delay(); they are durably queued in WhaleMCPRun and dispatched explicitly
via SchedulerCelery (`alarm_backends.service.scheduler.app`) by name `ai_whale.run_mcp` to the
dedicated `celery_whale_mcp` queue (or picked up by the standalone `whale_mcp_dispatch` worker).
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from ai_whale.mcp.coordination import (
    HEARTBEAT_STALE_SECONDS,
    QUEUED_STALE_SECONDS,
    RUN_LIFETIME_SECONDS,
    WEB_PENDING_TTL_SECONDS,
    WhaleSessionCoordinator,
)
from ai_whale.mcp.settings import allow_local_execution, dispatch_queue_name
from ai_whale.models import WhaleMCPRun, WhaleSessionBinding

logger = logging.getLogger("ai_whale")

_BACKOFF_SECONDS = (5, 10, 20, 30, 60)
TASK_NAME = "ai_whale.run_mcp"


def _next_backoff(attempts: int) -> int:
    idx = min(max(0, attempts - 1), len(_BACKOFF_SECONDS) - 1)
    return _BACKOFF_SECONDS[idx]


def enqueue_run_on_scheduler(request_id: str) -> str:
    """Enqueue a WhaleMCPRun on the non-eager backend SchedulerCelery application by task name."""
    if not hasattr(settings, "REDIS_CELERY_CONF"):
        # API Pods without worker broker settings rely on the worker-role `whale_mcp_dispatch` loop.
        return ""
    from alarm_backends.service.scheduler.app import app as scheduler_app

    queue = dispatch_queue_name()
    result = scheduler_app.send_task(TASK_NAME, args=(str(request_id),), queue=queue)
    WhaleSessionCoordinator.mark_run_dispatched(request_id, backoff_seconds=15)
    return str(getattr(result, "id", "") or "")


def dispatch_pending_runs(*, limit: int = 20, local_execute: bool = False) -> dict[str, int]:
    """Scan queued runs ready for dispatch and send them to SchedulerCelery (or local dev runner)."""
    if local_execute and not allow_local_execution():
        raise RuntimeError("AI_WHALE_ANYWHERE_ALLOW_LOCAL_EXECUTION 未开启，生产环境禁止本地同步执行")

    now = timezone.now()
    dispatched = 0
    failed = 0

    candidates = list(
        WhaleMCPRun.objects.filter(
            status=WhaleMCPRun.STATUS_QUEUED,
            cancel_requested_at__isnull=True,
            deadline_at__gt=now,
        )
        .filter(Q(next_dispatch_at__isnull=True) | Q(next_dispatch_at__lte=now))
        .order_by("created_at")
        .values_list("request_id", flat=True)[:limit]
    )

    for req_id in candidates:
        with transaction.atomic():
            run = WhaleMCPRun.objects.select_for_update().filter(pk=req_id).first()
            if run is None or run.status != WhaleMCPRun.STATUS_QUEUED or run.cancel_requested_at is not None:
                continue
            if run.next_dispatch_at is not None and run.next_dispatch_at > now:
                continue
            attempts = run.dispatch_attempts + 1
            run.dispatch_attempts = attempts
            run.last_dispatched_at = now
            run.next_dispatch_at = now + timedelta(seconds=_next_backoff(attempts))
            run.save(update_fields=["dispatch_attempts", "last_dispatched_at", "next_dispatch_at", "updated_at"])

        try:
            if local_execute:
                from ai_whale.mcp.executor import execute_run

                execute_run(str(req_id))
            else:
                enqueue_run_on_scheduler(str(req_id))
            dispatched += 1
        except Exception as exc:
            failed += 1
            logger.warning("Whale MCP dispatch failed: request_id=%s error_type=%s", req_id, type(exc).__name__)

    return {"scanned": len(candidates), "dispatched": dispatched, "failed": failed}


def reconcile_expired_runs(*, limit: int = 50) -> dict[str, int]:
    """Reconcile stale queued/running/stopping/reconciling runs, stale web locks, and expired rows."""
    from ai_whale.mcp.executor import reconcile_run

    now = timezone.now()
    stale_hb = now - timedelta(seconds=HEARTBEAT_STALE_SECONDS)
    stale_queue = now - timedelta(seconds=QUEUED_STALE_SECONDS)
    stale_web_running = now - timedelta(seconds=RUN_LIFETIME_SECONDS)

    # 1. Release stale web-only locks (web_pending, running, stopping) not linked to any MCP run.
    released_web = WhaleSessionBinding.objects.filter(
        state__in=[
            WhaleSessionBinding.STATE_WEB_PENDING,
            WhaleSessionBinding.STATE_RUNNING,
            WhaleSessionBinding.STATE_STOPPING,
        ],
        active_request_id__isnull=True,
        lease_until__lte=now,
    ).update(
        state=WhaleSessionBinding.STATE_IDLE,
        active_turn_id="",
        active_message_id="",
        lease_token=None,
        lease_until=None,
        cancel_requested_at=None,
        updated_at=now,
    )
    released_web += WhaleSessionBinding.objects.filter(
        state=WhaleSessionBinding.STATE_WEB_PENDING,
        active_request_id__isnull=True,
        lease_until__isnull=True,
        updated_at__lte=now - timedelta(seconds=WEB_PENDING_TTL_SECONDS),
    ).update(
        state=WhaleSessionBinding.STATE_IDLE,
        active_turn_id="",
        active_message_id="",
        lease_token=None,
        cancel_requested_at=None,
        updated_at=now,
    )
    released_web += WhaleSessionBinding.objects.filter(
        state__in=[WhaleSessionBinding.STATE_RUNNING, WhaleSessionBinding.STATE_STOPPING],
        active_request_id__isnull=True,
        lease_until__isnull=True,
        updated_at__lte=stale_web_running,
    ).update(
        state=WhaleSessionBinding.STATE_IDLE,
        active_turn_id="",
        active_message_id="",
        lease_token=None,
        cancel_requested_at=None,
        updated_at=now,
    )

    # 2. Reconcile stale or expired MCP runs.
    stale_runs = list(
        WhaleMCPRun.objects.filter(status__in=WhaleMCPRun.ACTIVE_STATUSES)
        .filter(
            Q(deadline_at__lte=now)
            | Q(lease_until__lte=now)
            | Q(status__in=[WhaleMCPRun.STATUS_RUNNING, WhaleMCPRun.STATUS_STOPPING], heartbeat_at__lte=stale_hb)
            | Q(status=WhaleMCPRun.STATUS_QUEUED, created_at__lte=stale_queue)
        )
        .order_by("updated_at")
        .values_list("request_id", flat=True)[:limit]
    )

    reconciled = 0
    for req_id in stale_runs:
        outcome = reconcile_run(str(req_id))
        if outcome not in {"noop", "active"}:
            reconciled += 1

    cleaned_expired = WhaleSessionCoordinator.cleanup_expired_terminal_runs()
    return {
        "released_web": released_web,
        "scanned_runs": len(stale_runs),
        "reconciled": reconciled,
        "cleaned_expired": cleaned_expired,
    }

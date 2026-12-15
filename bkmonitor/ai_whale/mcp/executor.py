"""Worker execution, independent lease heartbeat, structured progress tracking, and reconciliation."""

from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import timedelta
from time import monotonic
from typing import Any

from django.conf import settings
from django.db import close_old_connections, transaction
from django.utils import timezone

from ai_agent.services import agui_api
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY
from ai_agent.services.observability_tools import CapturedUserContext, inprocess_request_scope
from ai_agent.services.tool_presentation import tool_display_name
from ai_whale.mcp.contracts import sanitize_untrusted_text
from ai_whale.mcp.coordination import (
    HEARTBEAT_INTERVAL_SECONDS,
    HEARTBEAT_STALE_SECONDS,
    LEASE_SECONDS,
    QUEUED_STALE_SECONDS,
    CoordinatedRunHandle,
    WhaleSessionCoordinator,
)
from ai_whale.mcp.identity import WhaleActor, authorize_business_id
from ai_whale.mcp.settings import is_pilot_user
from ai_whale.models import WhaleMCPRun, WhaleSessionBinding

logger = logging.getLogger("ai_whale")

_PROGRESS_FLUSH_SECONDS = 2.0
_RECONCILE_LEASE_SECONDS = 30
_SSE_DATA_PREFIX = "data:"


class _RunHeartbeat:
    """Background daemon thread keeping the DB lease alive even during slow LLM/tool calls."""

    def __init__(self, run: WhaleMCPRun):
        self.run = run
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._progress: dict[str, Any] = dict(run.progress or {})
        self._thread = threading.Thread(
            target=self._loop,
            name=f"whale-mcp-hb-{str(run.pk)[:8]}",
            daemon=True,
        )

    def set_progress(self, progress: dict[str, Any]) -> None:
        with self._lock:
            self._progress = dict(progress)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_args):
        self._stop.set()
        self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        try:
            while not self._stop.wait(HEARTBEAT_INTERVAL_SECONDS):
                with self._lock:
                    snap = dict(self._progress)
                try:
                    alive = WhaleSessionCoordinator.refresh_run_heartbeat(
                        self.run.pk,
                        self.run.lease_token,
                        self.run.generation,
                        progress=snap,
                    )
                    if not alive:
                        return
                except Exception as exc:
                    logger.warning(
                        "Whale MCP heartbeat refresh failed: request_id=%s error_type=%s",
                        self.run.pk,
                        type(exc).__name__,
                    )
        finally:
            close_old_connections()


class _ProgressTracker:
    """Structured SSE progress tracker — NEVER persists raw assistant text or card JSON."""

    def __init__(self, run: WhaleMCPRun, heartbeat: _RunHeartbeat):
        self.run = run
        self.heartbeat = heartbeat
        self.tools: dict[str, str] = {}
        self.tool_calls_started = 0
        self.tool_calls_completed = 0
        self._dirty = False
        self._next_write = 0.0

    def snapshot(self, *, stage: str = "running") -> dict[str, Any]:
        return {
            "stage": stage,
            "steps": self.tool_calls_completed,
            "active_tool": next(reversed(self.tools.values()), ""),
            "tool_calls_started": self.tool_calls_started,
            "tool_calls_completed": self.tool_calls_completed,
        }

    def consume_sse_line(self, raw_chunk: str | bytes) -> dict[str, Any] | None:
        text = raw_chunk.decode("utf-8", errors="replace") if isinstance(raw_chunk, bytes) else str(raw_chunk or "")
        payload_lines = []
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith(_SSE_DATA_PREFIX):
                payload_lines.append(stripped[len(_SSE_DATA_PREFIX) :].strip())
        if not payload_lines:
            return None
        raw_json = "\n".join(payload_lines).strip()
        if not raw_json or raw_json == "[DONE]":
            return None
        try:
            event = json.loads(raw_json)
        except ValueError:
            return None
        if not isinstance(event, dict):
            return None

        kind = event.get("type")
        prev_tool = next(reversed(self.tools.values()), "")
        if kind == "TOOL_CALL_START":
            cid = str(event.get("toolCallId") or "")
            name = str(event.get("toolCallName") or "")
            label = sanitize_untrusted_text(event.get("description") or tool_display_name(name, None), max_length=64)
            if cid:
                self.tools[cid] = label
            self.tool_calls_started += 1
            self._dirty = True
        elif kind == "TOOL_CALL_END":
            cid = str(event.get("toolCallId") or "")
            self.tools.pop(cid, None)
            self.tool_calls_completed += 1
            self._dirty = True

        tool_changed = prev_tool != next(reversed(self.tools.values()), "")
        self._dirty |= tool_changed
        self.flush(force=tool_changed)
        return event

    def flush(self, *, force: bool = False) -> None:
        now = monotonic()
        if not self._dirty or (not force and now < self._next_write):
            return
        self._next_write = now + _PROGRESS_FLUSH_SECONDS
        snap = self.snapshot()
        self.heartbeat.set_progress(snap)
        try:
            WhaleSessionCoordinator.refresh_run_heartbeat(
                self.run.pk,
                self.run.lease_token,
                self.run.generation,
                progress=snap,
            )
            self._dirty = False
        except Exception as exc:
            logger.warning(
                "Whale MCP progress flush failed: request_id=%s error_type=%s", self.run.pk, type(exc).__name__
            )


def _build_worker_actor(run: WhaleMCPRun) -> tuple[WhaleActor, CapturedUserContext]:
    from types import SimpleNamespace

    user = SimpleNamespace(
        username=run.username,
        tenant_id=run.tenant_id,
        is_authenticated=True,
        is_superuser=False,
    )
    actor = WhaleActor(username=run.username, tenant_id=run.tenant_id, user=user)
    captured = CapturedUserContext(user=user, username=run.username, tenant_id=run.tenant_id)
    return actor, captured


def _record_message_id(row: dict[str, Any]) -> str:
    prop = row.get("property") or {}
    builtin = prop.get("builtin_property") if isinstance(prop.get("builtin_property"), dict) else {}
    return str(builtin.get("message_id") or row.get("message_id") or row.get("id") or "")


def _check_assistant_answer_state(
    interface,
    *,
    session_code: str,
    username: str,
    turn_id: str,
    expected_message_id: str = "",
) -> tuple[str, str]:
    """Tri-state AIDEV history verification: returns ('confirmed'|'absent'|'uncertain', final_msg_id).

    Prevents:
    1) swallowing remote readback timeouts as 'absent' (returns 'uncertain' instead);
    2) misclassifying intermediate pre-tool assistant text or failed tool turns as 'confirmed'.
    """
    try:
        records = list(interface.iter_chat_session_contents(session_code, username=username))
    except Exception:
        return "uncertain", ""

    turn_rows = [row for row in records if str(((row.get("property") or {}).get("turn_id")) or "") == str(turn_id)]
    if not turn_rows:
        return "absent", ""

    # Inspect the last meaningful non-user record in chronological order.
    meaningful = [row for row in turn_rows if row.get("role") in {"assistant", "ai", "tool"}]
    if not meaningful:
        return "absent", ""

    # Any assistant error message at the tail or unmatched tool failure means the turn did not succeed.
    last_row = meaningful[-1]
    if last_row.get("role") not in {"assistant", "ai"}:
        return "absent", ""
    status = str(last_row.get("status") or "").lower()
    if status not in {"complete", "completed"}:
        return "absent", ""

    prop = last_row.get("property") or {}
    builtin = prop.get("builtin_property") if isinstance(prop.get("builtin_property"), dict) else {}
    if builtin.get("tool_calls") or last_row.get("tool_calls"):
        return "absent", ""

    msg_id = _record_message_id(last_row)
    if expected_message_id and msg_id and msg_id != str(expected_message_id):
        # Allow matching if expected_message_id was a synthetic placeholder before completion.
        if not expected_message_id.endswith(":assistant"):
            return "absent", ""

    extra = prop.get("extra") if isinstance(prop.get("extra"), dict) else {}
    has_body = isinstance(last_row.get("content"), str) and bool(last_row["content"].strip())
    has_pubs = bool(extra.get(GENERATIVE_UI_EXTRA_KEY))
    if has_body or has_pubs:
        return "confirmed", msg_id
    return "absent", ""


def _get_aidev_interface():
    from ai_whale.resources.resources import aidev_interface

    return aidev_interface


def _close_stream_response(response: Any, stream: Any) -> None:
    """Properly close Django StreamingHttpResponse (and underlying generator) BEFORE releasing lock."""
    for obj in (response, stream):
        close_fn = getattr(obj, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception as exc:
                logger.warning("Whale MCP stream close error: error_type=%s", type(exc).__name__)


def execute_run(request_id: str) -> str:
    """Execute one queued WhaleMCPRun in an isolated worker with lease, heartbeat, and verification."""
    close_old_connections()
    run = WhaleSessionCoordinator.claim_queued_run(request_id)
    if run is None:
        return "skipped"

    aidev_interface = _get_aidev_interface()
    actor, captured_user = _build_worker_actor(run)
    handle = CoordinatedRunHandle(
        session_code=run.session_code,
        username=run.username,
        tenant_id=run.tenant_id,
        lease_token=run.lease_token,
        generation=run.generation,
        request_id=run.pk,
        is_mcp=True,
    )

    terminal_status = WhaleMCPRun.STATUS_FAILED
    error_code = ""
    final_msg_id = ""
    progress_snapshot: dict[str, Any] = dict(run.progress or {})

    try:
        if not is_pilot_user(actor.username, actor.tenant_id):
            terminal_status = WhaleMCPRun.STATUS_FAILED
            error_code = "pilot_revoked"
            return terminal_status
        if getattr(settings, "AI_AGENT_BACKEND", "aidev") != "hermes" or not agui_api.enabled():
            terminal_status = WhaleMCPRun.STATUS_FAILED
            error_code = "hermes_agui_disabled"
            return terminal_status

        with inprocess_request_scope(captured_user, run.bk_biz_id):
            authorize_business_id(actor, run.bk_biz_id)
            if handle.cancelled() or not handle.owns_lease():
                terminal_status = WhaleMCPRun.STATUS_CANCELLED
                return terminal_status

            with _RunHeartbeat(run) as heartbeat:
                tracker = _ProgressTracker(run, heartbeat)
                history, prepared_run = agui_api.prepare_history(
                    aidev_interface,
                    run.session_code,
                    run.username,
                    run.user_message_id or None,
                    bk_biz_id=run.bk_biz_id,
                    run=handle,
                )
                # Guard every AIDEV history write so a stale/reconciled worker can NEVER append after losing lease.
                history.write_guard = handle.owns_lease

                response = aidev_interface.create_chat_completion(
                    session_code=run.session_code,
                    execute_kwargs={"stream": True},
                    agent_code=settings.AIDEV_AGENT_APP_CODE,
                    username=run.username,
                    temperature=settings.AIDEV_AGENT_LLM_DEFAULT_TEMPERATURE,
                    switch_agent_by_scene=False,
                    agui_history=history,
                    agui_run=prepared_run,
                    bk_biz_id=run.bk_biz_id,
                )

                saw_run_finished = False
                saw_run_error = False
                stream = getattr(response, "streaming_content", None) or ()
                try:
                    for chunk in stream:
                        event = tracker.consume_sse_line(chunk)
                        if event is None:
                            continue
                        etype = event.get("type")
                        if etype == "RUN_FINISHED":
                            saw_run_finished = True
                        elif etype == "RUN_ERROR":
                            saw_run_error = True
                        if handle.cancelled() or not handle.owns_lease():
                            break
                finally:
                    # MUST close StreamingHttpResponse INSIDE active lease & request scope!
                    _close_stream_response(response, stream)

                progress_snapshot = tracker.snapshot()
                expected_msg_id = str(getattr(history, "last_assistant_message_id", "") or "")
                if handle.cancelled():
                    terminal_status = WhaleMCPRun.STATUS_CANCELLED
                elif saw_run_finished and not saw_run_error and not getattr(history, "failed", False):
                    state, confirmed_msg_id = _check_assistant_answer_state(
                        aidev_interface,
                        session_code=run.session_code,
                        username=run.username,
                        turn_id=run.turn_id,
                        expected_message_id=expected_msg_id,
                    )
                    if state == "confirmed":
                        terminal_status = WhaleMCPRun.STATUS_SUCCEEDED
                        final_msg_id = confirmed_msg_id or expected_msg_id
                    elif state == "uncertain":
                        # Leave for reconciler rather than falsely failing an unverified network readback.
                        terminal_status = WhaleMCPRun.STATUS_RECONCILING
                        WhaleMCPRun.objects.filter(
                            pk=run.pk,
                            lease_token=run.lease_token,
                            generation=run.generation,
                        ).update(
                            status=WhaleMCPRun.STATUS_RECONCILING,
                            assistant_message_id=expected_msg_id[:128] if expected_msg_id else run.assistant_message_id,
                            lease_until=timezone.now() + timedelta(seconds=_RECONCILE_LEASE_SECONDS),
                            updated_at=timezone.now(),
                        )
                        return WhaleMCPRun.STATUS_RECONCILING
                    else:
                        terminal_status = WhaleMCPRun.STATUS_FAILED
                        error_code = "unconfirmed_answer"
                else:
                    terminal_status = WhaleMCPRun.STATUS_FAILED
                    error_code = "run_error" if saw_run_error else "incomplete_stream"
    except Exception as exc:
        logger.warning("Whale MCP execute_run failed: request_id=%s error_type=%s", run.pk, type(exc).__name__)
        terminal_status = WhaleMCPRun.STATUS_CANCELLED if handle.cancelled() else WhaleMCPRun.STATUS_FAILED
        error_code = type(exc).__name__[:64]
    finally:
        if terminal_status in WhaleMCPRun.TERMINAL_STATUSES:
            progress_snapshot = {**progress_snapshot, "stage": terminal_status}
            committed = WhaleSessionCoordinator.finish_run(
                request_id=run.pk,
                lease_token=run.lease_token,
                generation=run.generation,
                status=terminal_status,
                error_code=error_code,
                progress=progress_snapshot,
                assistant_message_id=final_msg_id,
                from_reconciler=False,
            )
            if not committed:
                # Re-check actual persisted status (e.g., cancelled/reconciled concurrently).
                actual = WhaleMCPRun.objects.filter(pk=run.pk).values_list("status", flat=True).first()
                if actual:
                    terminal_status = actual
        close_old_connections()

    return terminal_status


def reconcile_run(request_id: str) -> str:
    """Freeze an expired/lost run lease and reconcile its terminal state against AIDEV history."""
    aidev_interface = _get_aidev_interface()

    now = timezone.now()
    with transaction.atomic():
        run = WhaleMCPRun.objects.select_for_update().filter(pk=request_id).first()
        if run is None or run.status in WhaleMCPRun.TERMINAL_STATUSES:
            return "noop"

        # NEVER preempt an in-flight reconciler whose own short lease is still live!
        if run.status == WhaleMCPRun.STATUS_RECONCILING and run.lease_until and run.lease_until > now:
            return "active"

        expired_deadline = run.deadline_at <= now
        expired_lease = run.lease_until is not None and run.lease_until <= now
        stale_hb = run.status in {WhaleMCPRun.STATUS_RUNNING, WhaleMCPRun.STATUS_STOPPING} and (
            (run.heartbeat_at or run.updated_at) <= now - timedelta(seconds=HEARTBEAT_STALE_SECONDS)
        )
        stale_queue = run.status == WhaleMCPRun.STATUS_QUEUED and run.created_at <= now - timedelta(
            seconds=QUEUED_STALE_SECONDS
        )
        stale_init = run.status in {WhaleMCPRun.STATUS_INITIALIZING, WhaleMCPRun.STATUS_STOPPING} and (
            run.updated_at <= now - timedelta(seconds=LEASE_SECONDS)
        )
        reconcile_retry = run.status == WhaleMCPRun.STATUS_RECONCILING and (
            run.lease_until is None or run.lease_until <= now
        )
        if not (expired_deadline or expired_lease or stale_hb or stale_queue or stale_init or reconcile_retry):
            return "active"

        # Freeze active lease by rotating lease_token & incrementing generation BEFORE inspecting AIDEV!
        freeze_token = uuid.uuid4()
        freeze_gen = run.generation + 1
        was_cancel_requested = run.cancel_requested_at is not None
        deadline_at = run.deadline_at
        run.status = WhaleMCPRun.STATUS_RECONCILING
        run.lease_token = freeze_token
        run.generation = freeze_gen
        run.lease_until = now + timedelta(seconds=_RECONCILE_LEASE_SECONDS)
        run.save(update_fields=["status", "lease_token", "generation", "lease_until", "updated_at"])
        WhaleSessionBinding.objects.filter(
            session_code=run.session_code,
            active_request_id=run.pk,
        ).update(
            lease_token=freeze_token,
            generation=freeze_gen,
            lease_until=now + timedelta(seconds=_RECONCILE_LEASE_SECONDS),
            updated_at=now,
        )

    # Inspect AIDEV outside the DB transaction using tri-state confirmation.
    state, confirmed_msg_id = _check_assistant_answer_state(
        aidev_interface,
        session_code=run.session_code,
        username=run.username,
        turn_id=run.turn_id,
        expected_message_id=run.assistant_message_id,
    )

    if state == "confirmed":
        final_status = WhaleMCPRun.STATUS_SUCCEEDED
        error_code = ""
    elif state == "uncertain":
        if timezone.now() < deadline_at:
            # Keep reconciling with fresh short lease; DO NOT falsely fail or release session lock!
            WhaleMCPRun.objects.filter(
                pk=run.pk,
                status=WhaleMCPRun.STATUS_RECONCILING,
                lease_token=freeze_token,
                generation=freeze_gen,
            ).update(
                lease_until=timezone.now() + timedelta(seconds=_RECONCILE_LEASE_SECONDS),
                updated_at=timezone.now(),
            )
            return WhaleMCPRun.STATUS_RECONCILING
        final_status = WhaleMCPRun.STATUS_TIMED_OUT
        error_code = "reconcile_remote_uncertain"
    elif was_cancel_requested:
        final_status = WhaleMCPRun.STATUS_CANCELLED
        error_code = ""
    elif expired_deadline:
        final_status = WhaleMCPRun.STATUS_TIMED_OUT
        error_code = "deadline_exceeded"
    else:
        final_status = WhaleMCPRun.STATUS_FAILED
        error_code = "worker_lease_lost"

    committed = WhaleSessionCoordinator.finish_run(
        request_id=run.pk,
        lease_token=freeze_token,
        generation=freeze_gen,
        status=final_status,
        error_code=error_code,
        progress={**(run.progress or {}), "stage": final_status},
        assistant_message_id=confirmed_msg_id,
        from_reconciler=True,
    )
    if not committed:
        actual = WhaleMCPRun.objects.filter(pk=run.pk).values_list("status", flat=True).first()
        return str(actual or "noop")
    return final_status

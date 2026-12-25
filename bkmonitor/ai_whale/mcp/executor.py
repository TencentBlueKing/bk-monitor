"""Worker execution, independent lease heartbeat, structured progress tracking, and reconciliation."""

from __future__ import annotations

import json
import logging
import threading
from collections import deque
from collections.abc import Callable
from time import monotonic
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import close_old_connections
from django.utils import timezone

from ai_agent.services import agui_api
from ai_agent.services.agui_history import history_list, record_has_tool_calls
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, GenerativeUIPublicationStore
from ai_agent.services.hermes_executor import run_sync_with_timeout
from ai_agent.services.observability_tools import CapturedUserContext, inprocess_request_scope
from ai_agent.services.tool_presentation import TOOL_DISPLAY_NAMES
from ai_whale.mcp.contracts import compute_input_digest
from ai_whale.mcp.coordination import (
    HEARTBEAT_INTERVAL_SECONDS,
    CoordinatedRunHandle,
    WhaleRunState,
    WhaleSessionCoordinator,
    WhaleUnavailable,
)
from ai_whale.mcp.identity import WhaleActor, authorize_business_id

logger = logging.getLogger("ai_whale")

_PROGRESS_FLUSH_SECONDS = 2.0
_RUN_SLOTS = threading.BoundedSemaphore(16)
_SSE_DATA_PREFIX = "data:"
_READBACK_TIMEOUT = 5.0
_READBACK_SLOTS = threading.BoundedSemaphore(16)


class _RunHeartbeat:
    """Keep the Redis lease alive even during slow LLM/tool calls."""

    def __init__(self, run: WhaleRunState):
        self.run = run
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._progress: dict[str, Any] = dict(run.progress or {})
        self._thread = threading.Thread(
            target=self._loop,
            name=f"whale-mcp-hb-{str(run.request_id)[:8]}",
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
                        self.run.request_id,
                        self.run.lease_token,
                        self.run.generation,
                        progress=snap,
                    )
                    if not alive:
                        return
                except Exception as exc:
                    logger.warning(
                        "Whale MCP heartbeat refresh failed: request_id=%s error_type=%s",
                        self.run.request_id,
                        type(exc).__name__,
                    )
        finally:
            close_old_connections()


class _ProgressTracker:
    """Structured SSE progress tracker — NEVER persists raw assistant text or card JSON."""

    def __init__(self, run: WhaleRunState, heartbeat: _RunHeartbeat):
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
            label = TOOL_DISPLAY_NAMES.get(name, "调用观测工具")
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
                self.run.request_id,
                self.run.lease_token,
                self.run.generation,
                progress=snap,
            )
            self._dirty = False
        except Exception as exc:
            logger.warning(
                "Whale MCP progress flush failed: request_id=%s error_type=%s", self.run.request_id, type(exc).__name__
            )


def _build_worker_actor(run: WhaleRunState) -> tuple[WhaleActor, CapturedUserContext]:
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


def _check_assistant_answer_state(
    interface,
    *,
    session_code: str,
    username: str,
    turn_id: str,
    expected_message_id: str = "",
    tenant_id: str = "",
    bk_biz_id: int | None = None,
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
    if record_has_tool_calls(last_row):
        return "absent", ""

    # A storage row ID is not the AG-UI message ID issued by the worker.
    msg_id = str(builtin.get("message_id") or last_row.get("message_id") or "")
    if expected_message_id and msg_id != expected_message_id:
        return "absent", ""

    extra = prop.get("extra") if isinstance(prop.get("extra"), dict) else {}
    if not expected_message_id and extra.get("final_answer") is not True:
        return "absent", ""
    has_body = isinstance(last_row.get("content"), str) and bool(last_row["content"].strip())
    refs = history_list(extra.get(GENERATIVE_UI_EXTRA_KEY, []))
    if refs is None:
        return "absent", ""
    if refs:
        if not msg_id or not tenant_id or bk_biz_id is None:
            return "absent", ""
        try:
            bound = GenerativeUIPublicationStore.list_authorized_for_mcp(
                refs,
                tenant_id=tenant_id,
                username=username,
                session_code=session_code,
                bk_biz_id=bk_biz_id,
                turn_id=turn_id,
                assistant_message_id=msg_id,
            )
        except Exception:
            return "uncertain", ""
        if len(bound) != len(refs):
            return "absent", ""
    if has_body or refs:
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


def require_hermes_agui():
    try:
        enabled = getattr(settings, "AI_AGENT_BACKEND", "aidev") == "hermes" and agui_api.enabled()
    except ImproperlyConfigured:
        enabled = False
    if not enabled:
        raise WhaleUnavailable("当前环境未启用 Hermes + AG-UI 小鲸后端")


def acquire_execution_slot() -> Callable[[], None]:
    """Reserve worker capacity before any remote writes and return its release callback."""
    if not _RUN_SLOTS.acquire(blocking=False):
        raise WhaleUnavailable("小鲸并发任务已满，请稍后重试。")
    lock = threading.Lock()
    release = _RUN_SLOTS.release

    def release_once():
        nonlocal release
        with lock:
            if release is not None:
                release()
                release = None

    return release_once


def submit_run_in_background(request_id: str, *, release: Callable[[], None] | None = None) -> threading.Event:
    """The submitter and worker may both unwind. They share one release handle."""
    release = release or acquire_execution_slot()

    def run():
        try:
            execute_run(request_id)
        except BaseException as exc:
            WhaleSessionCoordinator.fail_queued_run(request_id)
            if not isinstance(exc, Exception):
                raise
            logger.warning(
                "Whale MCP execution interrupted: request_id=%s error_type=%s", request_id, type(exc).__name__
            )
        finally:
            release()
            done.set()

    try:
        done = threading.Event()
        threading.Thread(target=run, name=f"whale-mcp-run-{request_id[:8]}", daemon=True).start()
    except BaseException as exc:
        release()
        WhaleSessionCoordinator.fail_queued_run(request_id)
        if not isinstance(exc, Exception):
            raise
        raise WhaleUnavailable() from exc
    return done


def _read_answer_with_budget(run, interface, *, expected_message_id, deadline):
    """Bound both the original worker's verification and subsequent lost-lease reads."""

    def read():
        if not _READBACK_SLOTS.acquire(blocking=False):
            return "uncertain", ""
        try:
            return _check_assistant_answer_state(
                interface or _get_aidev_interface(),
                session_code=run.session_code,
                username=run.username,
                turn_id=run.turn_id,
                expected_message_id=expected_message_id,
                tenant_id=run.tenant_id,
                bk_biz_id=run.bk_biz_id,
            )
        finally:
            _READBACK_SLOTS.release()

    now = timezone.now()
    if run.deadline_at <= now:
        return "timed_out", ""
    budget = min(_READBACK_TIMEOUT, (min(deadline, run.deadline_at) - now).total_seconds())
    if budget <= 0 or run.cancel_requested:
        return "uncertain", ""
    try:
        timed_out, result = run_sync_with_timeout(read, timeout=budget)
    except Exception:
        return ("timed_out", "") if run.deadline_at <= timezone.now() else ("uncertain", "")
    if run.deadline_at <= timezone.now():
        return "timed_out", ""
    return ("uncertain", "") if timed_out else result


def _stream_answer(interface, run, handle, tracker, actor):
    from functools import partial

    from ai_whale.mcp.alert_evidence import read_inline_alert
    from ai_whale.mcp.sessions import authorized_model_history

    history, prepared_run = agui_api.prepare_history(
        interface,
        run.session_code,
        run.username,
        run.user_message_id,
        bk_biz_id=run.bk_biz_id,
        run=handle,
        mark_final_answer=True,
        history_filter=lambda session, records: authorized_model_history(actor, run, session, records),
        alert_reader=partial(read_inline_alert, actor, run.bk_biz_id),
    )
    history.write_guard = handle.owns_lease
    if handle.cancelled():
        return run.STATUS_CANCELLED, "", ""
    response = interface.create_chat_completion(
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
    stream = None
    finished = failed = False
    try:
        stream = response.streaming_content
        for chunk in stream:
            event = tracker.consume_sse_line(chunk)
            if event:
                finished |= event.get("type") == "RUN_FINISHED"
                failed |= event.get("type") == "RUN_ERROR"
            if handle.cancelled():
                break
    finally:
        _close_stream_response(response, stream)

    if handle.cancelled():
        return run.STATUS_CANCELLED, "", ""
    if failed or not finished or history.failed:
        return run.STATUS_FAILED, "run_error" if failed or history.failed else "incomplete_stream", ""

    expected = str(getattr(history, "last_assistant_message_id", "") or "")
    state, message_id = _read_answer_with_budget(run, interface, expected_message_id=expected, deadline=run.deadline_at)
    if state == "timed_out":
        return run.STATUS_TIMED_OUT, "deadline_exceeded", ""
    if state == "confirmed":
        return run.STATUS_SUCCEEDED, "", message_id
    if state == "uncertain":
        return run.STATUS_RECONCILING, "", expected
    return run.STATUS_FAILED, "unconfirmed_answer", ""


def execute_run(request_id: str) -> str:
    """Claim once. Recheck IAM inside the isolated request before invoking the same Hermes adapter as Web."""
    close_old_connections()
    try:
        run = WhaleSessionCoordinator.claim_queued_run(request_id)
        if run is None:
            return "skipped"
        handle = CoordinatedRunHandle(run)
        heartbeat = _RunHeartbeat(run)
        tracker = _ProgressTracker(run, heartbeat)
        try:
            require_hermes_agui()
            actor, captured_user = _build_worker_actor(run)
            with inprocess_request_scope(captured_user, run.bk_biz_id), heartbeat:
                authorize_business_id(actor, run.bk_biz_id)
                if handle.cancelled():
                    status, error, message_id = run.STATUS_CANCELLED, "", ""
                else:
                    status, error, message_id = _stream_answer(_get_aidev_interface(), run, handle, tracker, actor)
        except BaseException as exc:
            if not isinstance(exc, Exception):
                WhaleSessionCoordinator.finish_run(
                    request_id=request_id,
                    lease_token=run.lease_token,
                    generation=run.generation,
                    status=run.STATUS_FAILED,
                    error_code=type(exc).__name__,
                )
                raise
            logger.warning("Whale MCP run failed: request_id=%s error_type=%s", request_id, type(exc).__name__)
            status, error, message_id = run.STATUS_FAILED, type(exc).__name__, ""

        if status == run.STATUS_RECONCILING:
            WhaleSessionCoordinator.freeze_for_reconciliation(request_id, worker=run, assistant_message_id=message_id)
        else:
            committed = WhaleSessionCoordinator.finish_run(
                request_id=request_id,
                lease_token=run.lease_token,
                generation=run.generation,
                status=status,
                error_code=error,
                progress=tracker.snapshot(),
                assistant_message_id=message_id,
            )
            if not committed and status == run.STATUS_SUCCEEDED and handle.cancelled():
                # A stop may have arrived between readback and commit. The original fence still applies.
                WhaleSessionCoordinator.finish_run(
                    request_id=request_id,
                    lease_token=run.lease_token,
                    generation=run.generation,
                    status=run.STATUS_CANCELLED,
                )
        current = WhaleSessionCoordinator.get_run(request_id)
        return current.status if current else "skipped"
    finally:
        close_old_connections()


def user_write_confirmed(interface, run, digest):
    """Bound the immediate verification and each subsequent read of a pending POST."""

    def read():
        if not _READBACK_SLOTS.acquire(blocking=False):
            return None
        try:
            aidev = interface or _get_aidev_interface()
            return deque(aidev.iter_chat_session_contents(run.session_code, username=run.username), maxlen=1)
        finally:
            _READBACK_SLOTS.release()

    budget = min(_READBACK_TIMEOUT, (run.deadline_at - timezone.now()).total_seconds())
    if budget <= 0:
        return False
    try:
        timed_out, tail = run_sync_with_timeout(read, timeout=budget)
    except Exception:
        return False
    if timed_out or not tail or tail[0].get("role") != "user":
        return False
    last = tail[0]
    prop = last.get("property") or {}
    builtin = prop.get("builtin_property") if isinstance(prop.get("builtin_property"), dict) else {}
    msg_id = builtin.get("message_id") or last.get("message_id")
    return (
        prop.get("turn_id") == run.turn_id
        and msg_id == run.user_message_id
        and compute_input_digest({"message": last.get("content")}) == digest
    )


def reconcile_run(request_id: str, *, interface=None) -> str:
    """Freeze a lost lease before reading AIDEV. Never re-execute a possibly completed turn."""
    pending = WhaleSessionCoordinator.get_run(request_id)
    if pending and pending.pending_user_digest:
        confirmed = user_write_confirmed(interface, pending, pending.pending_user_digest)
        WhaleSessionCoordinator.reconcile_user_write(pending, confirmed=confirmed)
        current = WhaleSessionCoordinator.get_run(request_id)
        return current.status if current else "noop"
    run = WhaleSessionCoordinator.freeze_for_reconciliation(request_id)
    if not run:
        current = WhaleSessionCoordinator.get_run(request_id)
        return "active" if current and current.active else "noop"

    if not run.active:
        return run.status

    state, message_id = _read_answer_with_budget(
        run, interface, expected_message_id=run.assistant_message_id, deadline=run.lease_until
    )
    if run.cancel_requested:
        status, error = run.STATUS_CANCELLED, ""
    elif state == "timed_out" or run.deadline_at <= timezone.now():
        status, error = run.STATUS_TIMED_OUT, "deadline_exceeded"
    elif state == "uncertain" or run.expired():
        # A single read (or this reader's lease) may expire before the task deadline.
        # Leave the fence in place. A later poll can acquire the next bounded read.
        current = WhaleSessionCoordinator.get_run(request_id)
        return current.status if current else "noop"
    elif state == "confirmed":
        status, error = run.STATUS_SUCCEEDED, ""
    else:
        status, error = run.STATUS_FAILED, "worker_lease_lost"

    WhaleSessionCoordinator.finish_run(
        request_id=request_id,
        lease_token=run.lease_token,
        generation=run.generation,
        status=status,
        error_code=error,
        assistant_message_id=message_id,
        from_reconciler=True,
    )
    current = WhaleSessionCoordinator.get_run(request_id)
    return current.status if current else "noop"

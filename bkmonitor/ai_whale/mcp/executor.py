"""Worker execution, independent lease heartbeat, structured progress tracking, and reconciliation."""

from __future__ import annotations

import json
import logging
import threading
from time import monotonic
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import close_old_connections
from django.utils import timezone

from ai_agent.services import agui_api
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY
from ai_agent.services.observability_tools import CapturedUserContext, inprocess_request_scope
from ai_agent.services.tool_presentation import TOOL_DISPLAY_NAMES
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
    if expected_message_id and msg_id != expected_message_id:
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


def require_hermes_agui():
    try:
        enabled = getattr(settings, "AI_AGENT_BACKEND", "aidev") == "hermes" and agui_api.enabled()
    except ImproperlyConfigured:
        enabled = False
    if not enabled:
        raise WhaleUnavailable("当前环境未启用 Hermes + AG-UI 小鲸后端")


def submit_run_in_background(request_id: str) -> threading.Event:
    """Run in the API process with no unbounded backlog. The caller owns rollback until start succeeds."""
    done = threading.Event()
    if not _RUN_SLOTS.acquire(blocking=False):
        raise WhaleUnavailable("小鲸并发任务已满，请稍后重试。")

    def run():
        try:
            execute_run(request_id)
        except Exception as exc:
            logger.warning(
                "Whale MCP execution interrupted: request_id=%s error_type=%s", request_id, type(exc).__name__
            )
        finally:
            _RUN_SLOTS.release()
            done.set()

    try:
        threading.Thread(target=run, name=f"whale-mcp-run-{request_id[:8]}", daemon=True).start()
    except Exception as exc:
        _RUN_SLOTS.release()
        raise WhaleUnavailable() from exc
    return done


def _stream_answer(interface, run, handle, tracker):
    history, prepared_run = agui_api.prepare_history(
        interface,
        run.session_code,
        run.username,
        run.user_message_id,
        bk_biz_id=run.bk_biz_id,
        run=handle,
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
    state, message_id = _check_assistant_answer_state(
        interface,
        session_code=run.session_code,
        username=run.username,
        turn_id=run.turn_id,
        expected_message_id=expected,
    )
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
                    status, error, message_id = _stream_answer(_get_aidev_interface(), run, handle, tracker)
        except Exception as exc:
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


def reconcile_run(request_id: str, *, interface=None) -> str:
    """Freeze a lost lease before reading AIDEV. Never re-execute a possibly completed turn."""
    run = WhaleSessionCoordinator.freeze_for_reconciliation(request_id)
    if not run:
        current = WhaleSessionCoordinator.get_run(request_id)
        return "active" if current and current.active else "noop"

    state, message_id = _check_assistant_answer_state(
        interface or _get_aidev_interface(),
        session_code=run.session_code,
        username=run.username,
        turn_id=run.turn_id,
        expected_message_id=run.assistant_message_id,
    )
    if state == "confirmed":
        status, error = run.STATUS_SUCCEEDED, ""
    elif state == "uncertain" and timezone.now() < run.deadline_at:
        return run.STATUS_RECONCILING
    elif run.cancel_requested:
        status, error = run.STATUS_CANCELLED, ""
    elif timezone.now() >= run.deadline_at:
        status, error = run.STATUS_TIMED_OUT, "deadline_exceeded"
    else:
        status, error = run.STATUS_FAILED, "worker_lease_lost"

    if WhaleSessionCoordinator.finish_run(
        request_id=request_id,
        lease_token=run.lease_token,
        generation=run.generation,
        status=status,
        error_code=error,
        assistant_message_id=message_id,
        from_reconciler=True,
    ):
        return status
    current = WhaleSessionCoordinator.get_run(request_id)
    return current.status if current else "noop"

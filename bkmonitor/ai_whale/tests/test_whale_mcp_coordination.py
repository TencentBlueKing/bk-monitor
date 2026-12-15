"""Offline database-backed coordination, worker execution, lease reconciliation, and dispatch tests."""

from __future__ import annotations

import os
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import django
import pytest
from django.apps import apps
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.utils import timezone

_BKMONITOR_ROOT = Path(__file__).resolve().parents[2]
_REPO_ROOT = _BKMONITOR_ROOT.parent
for _p in (str(_BKMONITOR_ROOT), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ai_whale.tests.offline_settings")
if not apps.ready:
    django.setup()

from ai_whale.mcp.coordination import (
    ConcurrentRunLimitExceeded,
    CoordinatedRunHandle,
    IdempotencyConflict,
    SessionBusy,
    WhaleSessionCoordinator,
)
from ai_whale.mcp.dispatch import dispatch_pending_runs, enqueue_run_on_scheduler, reconcile_expired_runs
from ai_whale.mcp.executor import _check_assistant_answer_state, execute_run, reconcile_run
from ai_whale.models import WhaleMCPRun, WhaleSessionBinding


@pytest.fixture(autouse=True)
def whale_db_tables(monkeypatch):
    """Ensure WhaleSessionBinding & WhaleMCPRun tables exist on the offline SQLite in-memory connection."""
    assert connection.vendor == "sqlite" and connection.settings_dict.get("NAME") == ":memory:", (
        "Refusing to run offline schema/table cleanup against a non-in-memory database"
    )
    existing = set(connection.introspection.table_names())
    with connection.schema_editor() as editor:
        for model in (WhaleSessionBinding, WhaleMCPRun):
            if model._meta.db_table not in existing:
                editor.create_model(model)
    WhaleMCPRun.objects.all().delete()
    WhaleSessionBinding.objects.all().delete()
    monkeypatch.setattr(settings, "AI_WHALE_ANYWHERE_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "AI_WHALE_ANYWHERE_PILOT_USERS", {"system": ["alice"]}, raising=False)
    monkeypatch.setattr(settings, "AI_WHALE_ANYWHERE_MAX_CONCURRENT_RUNS_PER_USER", 2, raising=False)
    monkeypatch.setattr(settings, "AI_WHALE_ANYWHERE_ALLOW_LOCAL_EXECUTION", False, raising=False)
    yield
    WhaleMCPRun.objects.all().delete()
    WhaleSessionBinding.objects.all().delete()


def test_reserve_mcp_run_idempotency_conflict_and_user_concurrency_cap():
    session_a = "monitor-2-" + "a" * 32
    session_b = "monitor-2-" + "b" * 32
    session_c = "monitor-2-" + "c" * 32

    run1, created1 = WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id="system",
        username="alice",
        bk_biz_id=2,
        session_code=session_a,
        idempotency_key="idem-1",
        normalized_input={"bk_biz_id": 2, "message": "check cpu"},
    )
    assert created1 is True
    assert run1.status == WhaleMCPRun.STATUS_INITIALIZING

    # Exact replay with same idempotency_key + same payload returns existing run.
    replay, created_replay = WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id="system",
        username="alice",
        bk_biz_id=2,
        session_code="monitor-2-" + "f" * 32,
        idempotency_key="idem-1",
        normalized_input={"bk_biz_id": 2, "message": "check cpu"},
    )
    assert created_replay is False
    assert replay.pk == run1.pk
    assert replay.session_code == session_a

    # Same idempotency_key with different message raises 409 IdempotencyConflict.
    with pytest.raises(IdempotencyConflict):
        WhaleSessionCoordinator.reserve_mcp_run(
            tenant_id="system",
            username="alice",
            bk_biz_id=2,
            session_code=session_a,
            idempotency_key="idem-1",
            normalized_input={"bk_biz_id": 2, "message": "different question"},
        )

    # Same session with a new idempotency key is busy (409 SessionBusy).
    with pytest.raises(SessionBusy):
        WhaleSessionCoordinator.reserve_mcp_run(
            tenant_id="system",
            username="alice",
            bk_biz_id=2,
            session_code=session_a,
            idempotency_key="idem-same-session",
            normalized_input={"bk_biz_id": 2, "message": "another question"},
        )

    # Second concurrent session succeeds (cap=2), third hits TooManyActiveRuns (429).
    run2, created2 = WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id="system",
        username="alice",
        bk_biz_id=-100,
        session_code=session_b,
        idempotency_key="idem-2",
        normalized_input={"bk_biz_id": -100, "message": "check k8s"},
    )
    assert created2 is True
    assert run2.bk_biz_id == -100

    with pytest.raises(ConcurrentRunLimitExceeded):
        WhaleSessionCoordinator.reserve_mcp_run(
            tenant_id="system",
            username="alice",
            bk_biz_id=2,
            session_code=session_c,
            idempotency_key="idem-3",
            normalized_input={"bk_biz_id": 2, "message": "third run"},
        )


def test_web_and_mcp_mutual_exclusion_and_precise_cancel():
    session_code = "monitor-2-" + "d" * 32
    WhaleSessionCoordinator.register_session_binding(
        tenant_id="system",
        username="alice",
        bk_biz_id=2,
        session_code=session_code,
        source=WhaleSessionBinding.SOURCE_WEB,
    )

    # Web submits a user message -> enters web_pending -> blocks MCP reserve.
    WhaleSessionCoordinator.claim_web_pending(
        tenant_id="system", username="alice", bk_biz_id=2, session_code=session_code, message_id="msg-w1"
    )
    with pytest.raises(SessionBusy):
        WhaleSessionCoordinator.reserve_mcp_run(
            tenant_id="system",
            username="alice",
            bk_biz_id=2,
            session_code=session_code,
            idempotency_key="idem-blocked-by-web",
            normalized_input={"bk_biz_id": 2, "message": "mcp while web pending"},
        )

    # Web transitions web_pending -> running -> idle.
    handle = WhaleSessionCoordinator.upgrade_web_running(
        tenant_id="system", username="alice", bk_biz_id=2, session_code=session_code, message_id="msg-w1"
    )
    assert isinstance(handle, CoordinatedRunHandle)
    with pytest.raises(SessionBusy):
        WhaleSessionCoordinator.reserve_mcp_run(
            tenant_id="system",
            username="alice",
            bk_biz_id=2,
            session_code=session_code,
            idempotency_key="idem-blocked-by-web-running",
            normalized_input={"bk_biz_id": 2, "message": "mcp while web running"},
        )
    handle.close()

    # Now MCP can reserve & queue; Web is blocked while MCP run is active.
    run, _ = WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id="system",
        username="alice",
        bk_biz_id=2,
        session_code=session_code,
        idempotency_key="idem-mcp-1",
        normalized_input={"bk_biz_id": 2, "message": "mcp turn"},
    )
    WhaleSessionCoordinator.mark_run_queued(run)
    with pytest.raises(SessionBusy):
        WhaleSessionCoordinator.claim_web_pending(
            tenant_id="system", username="alice", bk_biz_id=2, session_code=session_code
        )

    # Precise cancel of queued MCP run transitions immediately to cancelled and frees binding.
    cancel_res = WhaleSessionCoordinator.cancel_run_by_id(
        tenant_id="system", username="alice", request_id=run.pk, session_code=session_code
    )
    assert cancel_res["cancel_requested"] is True
    assert cancel_res["terminal"] is True
    assert cancel_res["status"] == WhaleMCPRun.STATUS_CANCELLED
    binding = WhaleSessionBinding.objects.get(session_code=session_code)
    assert binding.state == WhaleSessionBinding.STATE_IDLE
    assert binding.active_request_id is None


def test_execute_run_persists_assistant_and_holds_lease_until_verified(monkeypatch):
    session_code = "monitor-2-" + "e" * 32
    run, _ = WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id="system",
        username="alice",
        bk_biz_id=2,
        session_code=session_code,
        idempotency_key="idem-exec-1",
        normalized_input={"bk_biz_id": 2, "message": "diagnose latency"},
    )
    WhaleSessionCoordinator.mark_run_queued(run)

    records = [
        {
            "id": 1,
            "role": "user",
            "content": "diagnose latency",
            "status": "complete",
            "property": {"turn_id": run.turn_id, "builtin_property": {"message_id": run.user_message_id}},
        }
    ]
    fake_interface = Mock()
    fake_interface.iter_chat_session_contents.side_effect = lambda *_a, **_kw: list(records)

    close_events = []

    def fake_prepare_history(interface, code, username, message_id=None, *, bk_biz_id=None, run=None):
        assert isinstance(run, CoordinatedRunHandle)
        assert run.is_mcp is True
        # Calling run.close() inside AG-UI stream MUST be a no-op for MCP runs!
        run.close()
        still_running = WhaleMCPRun.objects.get(pk=run.request_id)
        assert still_running.status == WhaleMCPRun.STATUS_RUNNING
        return SimpleNamespace(failed=False, write_guard=None), run

    def fake_completion(**kwargs):
        history_arg = kwargs["agui_history"]
        assert callable(history_arg.write_guard)
        assert history_arg.write_guard() is True

        def _gen():
            records.append(
                {
                    "id": 2,
                    "role": "assistant",
                    "content": "CPU saturation on host-node-01 caused latency spike.",
                    "status": "complete",
                    "property": {"turn_id": run.turn_id},
                }
            )
            yield 'data: {"type":"TOOL_CALL_START","toolCallId":"t1","toolCallName":"get_alert_info"}\n\n'
            yield 'data: {"type":"TEXT_MESSAGE_CONTENT","delta":"RAW_SSE_TEXT_MUST_NOT_PERSIST"}\n\n'
            yield 'data: {"type":"TOOL_CALL_END","toolCallId":"t1","toolCallName":"get_alert_info"}\n\n'
            yield 'data: {"type":"RUN_FINISHED"}\n\n'

        def _close_resp():
            # Stream response MUST be closed while run is STILL running (active lease held)!
            close_events.append(WhaleMCPRun.objects.get(pk=run.pk).status)

        return SimpleNamespace(streaming_content=_gen(), close=_close_resp)

    fake_interface.create_chat_completion.side_effect = fake_completion

    monkeypatch.setattr("ai_whale.mcp.executor._get_aidev_interface", lambda: fake_interface)
    monkeypatch.setattr(
        "ai_whale.mcp.executor.authorize_business_id",
        lambda _actor, biz: {"bk_biz_id": biz, "space_uid": f"bkcc__{biz}"},
    )
    monkeypatch.setattr("ai_whale.mcp.executor.agui_api.prepare_history", fake_prepare_history)
    monkeypatch.setattr("ai_whale.mcp.executor.inprocess_request_scope", lambda *_a, **_kw: _NullCtx())

    final_status = execute_run(str(run.pk))
    assert final_status == WhaleMCPRun.STATUS_SUCCEEDED
    assert close_events == [WhaleMCPRun.STATUS_RUNNING]

    refreshed = WhaleMCPRun.objects.get(pk=run.pk)
    assert refreshed.status == WhaleMCPRun.STATUS_SUCCEEDED
    assert refreshed.progress["steps"] == 1
    assert "recent_notes" not in refreshed.progress
    assert "RAW_SSE_TEXT_MUST_NOT_PERSIST" not in str(refreshed.progress)
    assert WhaleSessionBinding.objects.get(session_code=session_code).state == WhaleSessionBinding.STATE_IDLE


def test_reconcile_freezes_stale_lease_and_blocks_stale_worker(monkeypatch):
    session_code = "monitor-2-" + "9" * 32
    run, _ = WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id="system",
        username="alice",
        bk_biz_id=2,
        session_code=session_code,
        idempotency_key="idem-reconcile-1",
        normalized_input={"bk_biz_id": 2, "message": "long query"},
    )
    WhaleSessionCoordinator.mark_run_queued(run)
    claimed = WhaleSessionCoordinator.claim_queued_run(run.pk)
    assert claimed is not None
    old_token = claimed.lease_token
    old_gen = claimed.generation

    # Expire lease artificially in DB.
    past = timezone.now() - timedelta(seconds=120)
    WhaleMCPRun.objects.filter(pk=run.pk).update(lease_until=past)

    # AIDEV already contains the terminal assistant message for this turn -> reconciler promotes to succeeded.
    fake_interface = Mock()
    fake_interface.iter_chat_session_contents.return_value = [
        {
            "id": 10,
            "role": "assistant",
            "content": "Recovered final answer.",
            "status": "complete",
            "property": {"turn_id": claimed.turn_id},
        }
    ]
    monkeypatch.setattr("ai_whale.mcp.executor._get_aidev_interface", lambda: fake_interface)

    reconciled_status = reconcile_run(str(run.pk))
    assert reconciled_status == WhaleMCPRun.STATUS_SUCCEEDED

    refreshed = WhaleMCPRun.objects.get(pk=run.pk)
    assert refreshed.generation > old_gen
    assert refreshed.status == WhaleMCPRun.STATUS_SUCCEEDED

    # Stale worker trying to overwrite with old lease_token / generation MUST be rejected!
    updated = WhaleSessionCoordinator.finish_run(
        request_id=run.pk,
        lease_token=old_token,
        generation=old_gen,
        status=WhaleMCPRun.STATUS_FAILED,
        error_code="stale_worker_error",
    )
    assert updated is False
    assert WhaleMCPRun.objects.get(pk=run.pk).status == WhaleMCPRun.STATUS_SUCCEEDED


def test_dispatch_and_management_command_guard_local_execution(monkeypatch):
    session_code = "monitor-2-" + "7" * 32
    run, _ = WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id="system",
        username="alice",
        bk_biz_id=2,
        session_code=session_code,
        idempotency_key="idem-dispatch-1",
        normalized_input={"bk_biz_id": 2, "message": "dispatch me"},
    )
    WhaleSessionCoordinator.mark_run_queued(run)

    # Default local execution is forbidden unless AI_WHALE_ANYWHERE_ALLOW_LOCAL_EXECUTION=True.
    with pytest.raises((CommandError, RuntimeError), match="AI_WHALE_ANYWHERE_ALLOW_LOCAL_EXECUTION"):
        call_command("whale_mcp_dispatch", "--once", "--local")

    # Non-local dispatch uses scheduler enqueue helper and skips eager API Celery execution.
    dispatched_ids = []
    monkeypatch.setattr("ai_whale.mcp.dispatch.enqueue_run_on_scheduler", lambda rid: dispatched_ids.append(rid))
    res = dispatch_pending_runs()
    assert res["dispatched"] == 1
    assert dispatched_ids == [str(run.pk)]

    # Reset next_dispatch_at so local mode can pick it up when explicitly enabled for dev/test.
    WhaleMCPRun.objects.filter(pk=run.pk).update(next_dispatch_at=None)
    monkeypatch.setattr(settings, "AI_WHALE_ANYWHERE_ALLOW_LOCAL_EXECUTION", True, raising=False)
    executed = []
    monkeypatch.setattr("ai_whale.mcp.executor.execute_run", lambda rid: executed.append(rid))
    call_command("whale_mcp_dispatch", "--once", "--local")
    assert executed == [str(run.pk)]

    # Expired lease reconciler picks up stale runs.
    WhaleMCPRun.objects.filter(pk=run.pk).update(
        status=WhaleMCPRun.STATUS_RUNNING,
        lease_until=timezone.now() - timedelta(seconds=30),
    )
    reconciled = []
    monkeypatch.setattr("ai_whale.mcp.executor.reconcile_run", lambda rid: (reconciled.append(rid) or "timed_out"))
    rec_res = reconcile_expired_runs()
    assert rec_res["reconciled"] == 1
    assert reconciled == [str(run.pk)]


def test_cancel_initializing_enters_stopping_and_guards_worker_transitions(monkeypatch):
    session_code = "monitor-2-" + "1" * 32
    run, created = WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id="system",
        username="alice",
        bk_biz_id=2,
        session_code=session_code,
        idempotency_key="idem-cancel-init",
        normalized_input={"bk_biz_id": 2, "message": "init test"},
    )
    assert created is True
    assert WhaleSessionCoordinator.is_initializing_lease_valid(run.pk, run.lease_token, run.generation) is True

    # Cancelling an `initializing` run MUST NOT immediately release binding (avoids concurrent writer race).
    cancel_res = WhaleSessionCoordinator.cancel_run_by_id(
        tenant_id="system", username="alice", request_id=run.pk, session_code=session_code
    )
    assert cancel_res["status"] == WhaleMCPRun.STATUS_STOPPING
    assert cancel_res["terminal"] is False
    assert WhaleSessionCoordinator.is_initializing_lease_valid(run.pk, run.lease_token, run.generation) is False
    assert WhaleSessionCoordinator.mark_run_queued(run) is False

    # Worker MUST NOT transition `stopping -> succeeded`; only reconciler can promote to succeeded.
    assert (
        WhaleSessionCoordinator.finish_run(
            request_id=run.pk,
            lease_token=run.lease_token,
            generation=run.generation,
            status=WhaleMCPRun.STATUS_SUCCEEDED,
            from_reconciler=False,
        )
        is False
    )
    # Worker CAN finish cleanly to `cancelled`.
    assert (
        WhaleSessionCoordinator.finish_run(
            request_id=run.pk,
            lease_token=run.lease_token,
            generation=run.generation,
            status=WhaleMCPRun.STATUS_CANCELLED,
            from_reconciler=False,
        )
        is True
    )
    assert WhaleSessionBinding.objects.get(session_code=session_code).state == WhaleSessionBinding.STATE_IDLE


def test_tri_state_answer_check_reconcile_lease_and_expired_cleanup(monkeypatch):
    # Pre-tool interim assistant text + tool record at tail MUST NOT confirm as succeeded!
    fake_iface = Mock()
    fake_iface.iter_chat_session_contents.return_value = [
        {"id": 1, "role": "user", "content": "q", "status": "complete", "property": {"turn_id": "t-1"}},
        {
            "id": 2,
            "role": "assistant",
            "content": "Let me check...",
            "status": "complete",
            "property": {"turn_id": "t-1"},
        },
        {
            "id": 3,
            "role": "assistant",
            "content": "",
            "status": "complete",
            "property": {"turn_id": "t-1", "builtin_property": {"tool_calls": [{"id": "c1"}]}},
        },
        {"id": 4, "role": "tool", "content": "error", "status": "error", "property": {"turn_id": "t-1"}},
    ]
    assert _check_assistant_answer_state(fake_iface, session_code="s", username="alice", turn_id="t-1") == (
        "absent",
        "",
    )

    # Remote timeout returns 'uncertain', keeping run in STATUS_RECONCILING before deadline (never falsely failed!).
    fake_iface.iter_chat_session_contents.side_effect = RuntimeError("aidev timeout")
    assert _check_assistant_answer_state(fake_iface, session_code="s", username="alice", turn_id="t-1") == (
        "uncertain",
        "",
    )

    session_code = "monitor-2-" + "2" * 32
    run, _ = WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id="system",
        username="alice",
        bk_biz_id=2,
        session_code=session_code,
        idempotency_key="idem-reconcile-uncertain",
        normalized_input={"bk_biz_id": 2, "message": "uncertain test"},
    )
    WhaleSessionCoordinator.mark_run_queued(run)
    claimed = WhaleSessionCoordinator.claim_queued_run(run.pk)
    WhaleMCPRun.objects.filter(pk=run.pk).update(lease_until=timezone.now() - timedelta(seconds=60))

    # Heartbeat refresh MUST fail once lease_until has expired.
    assert WhaleSessionCoordinator.refresh_run_heartbeat(run.pk, claimed.lease_token, claimed.generation) is False

    monkeypatch.setattr("ai_whale.mcp.executor._get_aidev_interface", lambda: fake_iface)
    status_1 = reconcile_run(str(run.pk))
    assert status_1 == WhaleMCPRun.STATUS_RECONCILING

    # Second concurrent reconciler MUST NOT preempt a live reconciling lease.
    assert reconcile_run(str(run.pk)) == "active"

    # Cleanup removes expired terminal runs without touching active or unexpired runs.
    WhaleMCPRun.objects.filter(pk=run.pk).update(
        status=WhaleMCPRun.STATUS_FAILED,
        expires_at=timezone.now() - timedelta(hours=1),
    )
    assert WhaleSessionCoordinator.cleanup_expired_terminal_runs() == 1
    assert not WhaleMCPRun.objects.filter(pk=run.pk).exists()


def test_web_celery_autodiscovery_isolation():
    # Web app MUST NOT contain `ai_whale/tasks.py` importing Worker-only `scheduler_app`.
    assert not (_BKMONITOR_ROOT / "ai_whale" / "tasks.py").exists()
    assert (_BKMONITOR_ROOT / "alarm_backends" / "service" / "scheduler" / "tasks" / "ai_whale_mcp.py").is_file()
    # Without REDIS_CELERY_CONF in Web/offline settings, enqueue_run_on_scheduler degrades safely to "".
    assert not hasattr(settings, "REDIS_CELERY_CONF")
    assert enqueue_run_on_scheduler("00000000-0000-0000-0000-000000000000") == ""


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

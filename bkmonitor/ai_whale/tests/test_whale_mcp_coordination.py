"""Offline cache coordination and bounded API process execution tests."""

from __future__ import annotations

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import django
import pytest
from django.apps import apps
from django.core.cache import cache, caches
from django.core.cache.backends.locmem import LocMemCache
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ai_whale.tests.offline_settings")
if not apps.ready:
    django.setup()

from ai_agent.services.agui import ChatRun
from ai_whale.mcp import executor, sessions
from ai_whale.mcp.coordination import (
    ConcurrentRunLimitExceeded,
    CoordinatedRunHandle,
    IdempotencyConflict,
    SessionBusy,
    WhaleSessionCoordinator,
    WhaleUnavailable,
)
from ai_whale.mcp.executor import _check_assistant_answer_state, execute_run, reconcile_run, submit_run_in_background
from ai_whale.mcp.identity import WhaleActor
from bkmonitor.utils.request import get_request

ACTOR = WhaleActor(username="user-a", tenant_id="system")
CODE = "monitor-2-" + "a" * 32


@pytest.fixture(autouse=True)
def offline_cache():
    assert isinstance(caches["default"], LocMemCache)
    cache.clear()
    yield
    cache.clear()


def _reserve(key="key", message="question", code=CODE, actor=ACTOR):
    return WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id=actor.tenant_id,
        username=actor.username,
        bk_biz_id=2,
        session_code=code,
        idempotency_key=key,
        normalized_input={"message": message},
    )


def _claim():
    run, _ = _reserve()
    assert WhaleSessionCoordinator.mark_run_queued(run)
    return WhaleSessionCoordinator.claim_queued_run(run.request_id)


def _finish(run, status):
    return WhaleSessionCoordinator.finish_run(
        request_id=run.request_id, lease_token=run.lease_token, generation=run.generation, status=status
    )


def _cancel(run):
    return WhaleSessionCoordinator.cancel_run_by_id(
        tenant_id=run.tenant_id, username=run.username, request_id=run.request_id, session_code=run.session_code
    )


def _expire(run, *, deadline=False):
    key = f"whale_mcp:run:{run.request_id}"
    state = cache.get(key)
    state["deadline_at" if deadline else "lease_until"] = timezone.now() - timedelta(seconds=1)
    cache.set(key, state)


def test_concurrent_idempotent_replay_one_creator_conflicting_payload_and_user_cap():
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: _reserve(), range(16)))
    assert sum(created for _, created in results) == 1
    assert len({run.request_id for run, _ in results}) == 1
    run = results[0][0]
    assert "question" not in str(cache.get(f"whale_mcp:run:{run.request_id}"))
    with pytest.raises(IdempotencyConflict):
        _reserve(message="different")
    with pytest.raises(SessionBusy):
        _reserve(key="other")
    for index in range(2):
        _reserve(key=str(index), code=f"monitor-2-{uuid.uuid4().hex}")
    with pytest.raises(ConcurrentRunLimitExceeded):
        _reserve(key="fourth", code=f"monitor-2-{uuid.uuid4().hex}")
    assert _finish(run, run.STATUS_FAILED)
    assert _reserve(key="retry")[1]
    assert _reserve(actor=WhaleActor(username="user-b", tenant_id="system"))[1]
    assert _reserve(actor=WhaleActor(username="user-a", tenant_id="other"), code="another")[1]


def test_web_exclusion_and_cross_replica_stop_use_native_chat_run_keys():
    web = ChatRun(CODE, ACTOR.username)
    with pytest.raises(SessionBusy):
        _reserve()
    web.close()
    run = _claim()
    handle = CoordinatedRunHandle(run)
    handle.close()
    assert ChatRun.is_active(CODE, ACTOR.username)
    with pytest.raises(ValueError):
        ChatRun(CODE, ACTOR.username)
    assert handle.owns_lease() and not handle.cancelled()
    assert WhaleSessionCoordinator.refresh_run_heartbeat(run.request_id, run.lease_token, run.generation)
    assert ChatRun.stop(CODE, ACTOR.username)
    assert cache.get(run.cancel_key) and handle.cancelled() and not handle.owns_lease()
    assert not WhaleSessionCoordinator.refresh_run_heartbeat(run.request_id, run.lease_token, run.generation)
    assert not _finish(run, run.STATUS_SUCCEEDED)
    assert _finish(run, run.STATUS_CANCELLED)
    assert not ChatRun.is_active(CODE, ACTOR.username)


def test_cancel_during_initialization_and_queued_cancel_release_at_different_times():
    run, _ = _reserve()
    assert WhaleSessionCoordinator.is_initializing_lease_valid(run.request_id, run.lease_token, run.generation)
    result = _cancel(run)
    assert result["status"] == "stopping" and not result["terminal"]
    assert cache.get(run.cancel_key) and ChatRun.is_active(CODE, ACTOR.username)
    assert not WhaleSessionCoordinator.is_initializing_lease_valid(run.request_id, run.lease_token, run.generation)
    assert not WhaleSessionCoordinator.mark_run_queued(run)
    assert not _finish(run, run.STATUS_SUCCEEDED)
    assert _finish(run, run.STATUS_CANCELLED)

    queued, _ = _reserve(key="second")
    assert WhaleSessionCoordinator.mark_run_queued(queued)
    result = _cancel(queued)
    assert result["terminal"] and result["cancel_requested"] and result["status"] == "cancelled"
    assert not ChatRun.is_active(CODE, ACTOR.username)
    assert execute_run(queued.request_id) == "skipped"


def test_lease_replacement_never_cancels_or_deletes_new_web_run():
    old = _claim()
    assert WhaleSessionCoordinator.claim_queued_run(old.request_id) is None
    cache.delete(old.session_key)
    web = ChatRun(CODE, ACTOR.username)
    assert not CoordinatedRunHandle(old).owns_lease()
    assert not WhaleSessionCoordinator.refresh_run_heartbeat(old.request_id, old.lease_token, old.generation)
    assert not _finish(old, old.STATUS_SUCCEEDED)
    _cancel(old)
    assert not web.cancelled()
    interface = Mock()
    interface.iter_chat_session_contents.return_value = []
    assert reconcile_run(old.request_id, interface=interface) == "cancelled"
    assert cache.get(web.key) == web.run_id
    web.close()


def test_reconcile_rotates_fence_before_remote_read_and_confirms_committed_answer():
    run = _claim()
    _expire(run)
    assert not _finish(run, run.STATUS_FAILED)
    assert not WhaleSessionCoordinator.refresh_run_heartbeat(run.request_id, run.lease_token, run.generation)

    def inspect_history(code, username):
        frozen = WhaleSessionCoordinator.get_run(run.request_id)
        assert frozen.generation > run.generation and frozen.lease_token != run.lease_token
        assert frozen.status == "reconciling"
        assert not CoordinatedRunHandle(run).owns_lease()
        assert reconcile_run(run.request_id) == "active"
        return [{"role": "assistant", "content": "answer", "status": "complete", "property": {"turn_id": run.turn_id}}]

    interface = Mock()
    interface.iter_chat_session_contents.side_effect = inspect_history
    assert reconcile_run(run.request_id, interface=interface) == "succeeded"
    assert not _finish(run, run.STATUS_FAILED)
    assert not ChatRun.is_active(CODE, ACTOR.username)


def test_intermediate_tool_reply_and_unavailable_readback_are_not_success():
    interface = Mock()
    run = _claim()
    prop = {"turn_id": run.turn_id}
    interface.iter_chat_session_contents.return_value = [
        {"role": "assistant", "content": "checking", "status": "complete", "property": prop},
        {"role": "tool", "content": "error", "status": "error", "property": prop},
    ]
    kwargs = dict(session_code=CODE, username=ACTOR.username, turn_id=run.turn_id)
    assert _check_assistant_answer_state(interface, **kwargs) == ("absent", "")
    interface.iter_chat_session_contents.side_effect = TimeoutError()
    assert _check_assistant_answer_state(interface, **kwargs) == ("uncertain", "")
    _expire(run)
    assert reconcile_run(run.request_id, interface=interface) == "reconciling"
    assert reconcile_run(run.request_id, interface=interface) == "active"
    assert ChatRun.is_active(CODE, ACTOR.username)
    _expire(run, deadline=True)
    _expire(run)
    assert reconcile_run(run.request_id, interface=interface) == "timed_out"
    assert not ChatRun.is_active(CODE, ACTOR.username)


def test_cache_errors_are_unavailable_and_never_authorize_writes(monkeypatch):
    run = _claim()
    monkeypatch.setattr(cache, "get_many", Mock(side_effect=ConnectionError()))
    with pytest.raises(WhaleUnavailable):
        CoordinatedRunHandle(run).owns_lease()
    monkeypatch.setattr(cache, "get", Mock(side_effect=ConnectionError()))
    with pytest.raises(WhaleUnavailable):
        _reserve()
    with pytest.raises(WhaleUnavailable):
        _finish(run, run.STATUS_FAILED)


def test_execution_rechecks_iam_in_request_scope_and_closes_both_streams_before_finish(monkeypatch):
    run, _ = _reserve()
    assert WhaleSessionCoordinator.mark_run_queued(run)
    interface = Mock()
    records = [
        {
            "role": "user",
            "content": "question",
            "status": "complete",
            "property": {"turn_id": run.turn_id, "builtin_property": {"message_id": run.user_message_id}},
        }
    ]
    interface.iter_chat_session_contents.side_effect = lambda *args, **kwargs: list(records)
    interface.retrieve_owned_chat_session.return_value = {"data": {"session_code": CODE}}
    monkeypatch.setattr(executor, "_get_aidev_interface", lambda: interface)
    events = []

    def check_scope(actor, biz):
        request = get_request()
        assert actor.username == request.user.username == ACTOR.username
        assert request.biz_id == biz == 2 and request.skip_check is False
        events.append("iam")

    def close(which):
        assert get_request().biz_id == 2
        assert WhaleSessionCoordinator.get_run(run.request_id).status == "running"
        assert ChatRun.is_active(CODE, ACTOR.username)
        events.append(which)

    class Stream:
        def __iter__(self):
            yield 'data: {"type":"TOOL_CALL_START","toolCallId":"t1","description":"private"}\n\n'
            yield 'data: {"type":"TEXT_MESSAGE_CONTENT","delta":"private"}\n\n'
            yield 'data: {"type":"TOOL_CALL_END","toolCallId":"t1"}\n\n'
            records.append(
                {"role": "assistant", "content": "answer", "status": "complete", "property": {"turn_id": run.turn_id}}
            )
            yield 'data: {"type":"RUN_FINISHED"}\n\n'

        def close(self):
            close("stream")

    def completion(**kwargs):
        assert kwargs["agui_history"].write_guard()
        assert kwargs["agui_run"].run_id == run.request_id
        kwargs["agui_run"].close()
        return SimpleNamespace(streaming_content=Stream(), close=lambda: close("response"))

    monkeypatch.setattr(executor, "authorize_business_id", check_scope)
    interface.create_chat_completion.side_effect = completion
    assert submit_run_in_background(run.request_id).wait(5)
    result = WhaleSessionCoordinator.get_run(run.request_id)
    assert (result.status, events) == ("succeeded", ["iam", "response", "stream"])
    assert result.progress["steps"] == 1 and "private" not in str(result.progress)
    assert not ChatRun.is_active(CODE, ACTOR.username)


def test_submit_saturation_and_thread_start_failure_release_capacity(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(executor, "_RUN_SLOTS", slots)
    assert slots.acquire(blocking=False)
    with pytest.raises(WhaleUnavailable):
        submit_run_in_background("one")
    slots.release()
    monkeypatch.setattr(threading.Thread, "start", Mock(side_effect=RuntimeError()))
    with pytest.raises(WhaleUnavailable):
        submit_run_in_background("two")
    assert slots.acquire(blocking=False)


def test_cancel_and_poll_require_same_tenant_owner_and_live_iam(monkeypatch):
    run = _claim()
    authorize = Mock(side_effect=PermissionDenied())
    monkeypatch.setattr(sessions, "authorize_business_id", authorize)
    for action in (sessions.get_whale_session, sessions.cancel_whale_run):
        for actor in (WhaleActor("user-b", "system"), WhaleActor("user-a", "other")):
            with pytest.raises(NotFound):
                action(actor, request_id=run.request_id)
        with pytest.raises(PermissionDenied):
            action(ACTOR, request_id=run.request_id)
    assert not cache.get(run.cancel_key)
    authorize.side_effect = None
    interface = Mock()
    assert sessions.get_whale_session(ACTOR, request_id=run.request_id, interface=interface)["status"] == "running"
    assert not interface.mock_calls
    assert sessions.cancel_whale_run(ACTOR, request_id=run.request_id)["status"] == "stopping"
    assert cache.get(run.cancel_key)
    assert not _finish(run, run.STATUS_SUCCEEDED)
    assert _finish(run, run.STATUS_CANCELLED)


def test_running_deadline_and_generation_cannot_be_extended_or_overwritten():
    run = _claim()
    assert not WhaleSessionCoordinator.refresh_run_heartbeat(run.request_id, run.lease_token, run.generation + 1)
    assert not WhaleSessionCoordinator.finish_run(
        request_id=run.request_id, lease_token=run.lease_token, generation=run.generation + 1, status=run.STATUS_FAILED
    )
    _expire(run, deadline=True)
    assert not CoordinatedRunHandle(run).owns_lease()
    assert not WhaleSessionCoordinator.refresh_run_heartbeat(run.request_id, run.lease_token, run.generation)
    assert not _finish(run, run.STATUS_SUCCEEDED)
    interface = Mock()
    interface.iter_chat_session_contents.return_value = []
    assert reconcile_run(run.request_id, interface=interface) == "timed_out"


def test_worker_permission_revocation_does_not_start_hermes(monkeypatch):
    run, _ = _reserve()
    assert WhaleSessionCoordinator.mark_run_queued(run)
    monkeypatch.setattr(executor, "authorize_business_id", Mock(side_effect=PermissionDenied()))
    loader = Mock()
    monkeypatch.setattr(executor, "_get_aidev_interface", loader)
    assert execute_run(run.request_id) == "failed"
    loader.assert_not_called()
    assert not ChatRun.is_active(run.session_code, run.username)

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
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ai_whale.tests.offline_settings")
if not apps.ready:
    django.setup()

from ai_agent.services.agui import ChatRun
from ai_agent.services.agui_history import AguiSessionHistory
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
        return [
            {
                "role": "assistant",
                "content": "answer",
                "status": "complete",
                "property": {"turn_id": run.turn_id, "extra": {"final_answer": True}},
            }
        ]

    interface = Mock()
    interface.iter_chat_session_contents.side_effect = inspect_history
    assert reconcile_run(run.request_id, interface=interface) == "succeeded"
    assert not _finish(run, run.STATUS_FAILED)
    assert not ChatRun.is_active(CODE, ACTOR.username)


@pytest.mark.parametrize("flush_event", ["TEXT_MESSAGE_END", "TOOL_CALL_START"])
def test_reconciliation_never_confirms_pre_tool_text_on_lost_lease(flush_event):
    run = _claim()
    interface = Mock()
    records = []

    def write(*, json, headers):
        records.append(json)
        return {"data": {"id": 1, **json}}

    interface.iter_chat_session_contents.return_value = records
    history = AguiSessionHistory(
        SimpleNamespace(create_chat_session_content=write),
        CODE,
        username=ACTOR.username,
        turn_id=run.turn_id,
        mark_final_answer=True,
    )
    history.record({"type": "TEXT_MESSAGE_START", "messageId": "pre-tool"})
    history.record({"type": "TEXT_MESSAGE_CONTENT", "delta": "checking"})
    history.record({"type": flush_event, "toolCallId": "call", "toolCallName": "list_alerts"})
    assert len(records) == 1 and records[0]["status"] == "complete"
    assert "final_answer" not in records[0]["property"].get("extra", {})
    _expire(run)
    assert reconcile_run(run.request_id, interface=interface) == "failed"
    assert WhaleSessionCoordinator.get_run(run.request_id).error_code == "worker_lease_lost"


def test_final_publication_and_expected_message_id_are_verified(monkeypatch):
    interface = Mock()
    api = Mock()
    api.create_chat_session_content.side_effect = lambda json, headers: {"data": {"id": 1, **json}}
    history = AguiSessionHistory(api, CODE, username=ACTOR.username, turn_id="turn", mark_final_answer=True)
    history.set_publications([{"publication_id": "card"}])
    history.finish(publication_message_id="final")
    record = api.create_chat_session_content.call_args.kwargs["json"]
    assert not record["content"] and record["property"]["extra"]["final_answer"] is True
    interface.iter_chat_session_contents.return_value = [record]
    kwargs = dict(session_code=CODE, username=ACTOR.username, turn_id="turn", tenant_id=ACTOR.tenant_id, bk_biz_id=2)
    bound = Mock(return_value=[])
    monkeypatch.setattr(executor.GenerativeUIPublicationStore, "list_authorized_for_mcp", bound)
    assert _check_assistant_answer_state(interface, **kwargs) == ("absent", "")
    assert bound.call_args.kwargs["assistant_message_id"] == "final"
    bound.return_value = [{"publication_id": "card"}]
    assert _check_assistant_answer_state(interface, **kwargs) == ("confirmed", "final")
    assert _check_assistant_answer_state(interface, **kwargs, expected_message_id="other") == ("absent", "")
    record["property"]["extra"]["final_answer"] = 1
    assert _check_assistant_answer_state(interface, **kwargs) == ("absent", "")
    assert _check_assistant_answer_state(interface, **kwargs, expected_message_id="final") == ("confirmed", "final")
    record["property"]["builtin_property"].pop("message_id")
    record["id"] = "final"
    assert _check_assistant_answer_state(interface, **kwargs, expected_message_id="final") == ("absent", "")


def test_web_cannot_forge_final_answer_or_write_user_messages_while_mcp_owns_session(monkeypatch):
    from ai_whale.resources import resources

    serializer = resources.SessionContentSerializer(
        data={
            "session_code": CODE,
            "role": "assistant",
            "content": "text",
            "property": {
                "extra": {"final_answer": True, "whale_iam_scope": {}, "whale_no_evidence": True, "evidence_scopes": []}
            },
        }
    )
    assert serializer.is_valid(), serializer.errors
    assert not serializer.validated_data["property"]["extra"]
    interface = Mock()
    interface.create_chat_session_content.return_value = {"data": {"id": 1}}
    monkeypatch.setattr(resources, "aidev_interface", interface)
    monkeypatch.setattr(resources, "get_request_username", lambda: ACTOR.username)
    run, _ = _reserve()
    resource = resources.CreateChatSessionContentResource()
    payload = {"session_code": CODE, "role": "user", "content": "question"}
    with pytest.raises(ValidationError, match="当前会话正在生成回复"):
        resource.perform_request(payload)
    interface.create_chat_session_content.assert_not_called()
    assert _finish(run, run.STATUS_CANCELLED)
    assert resource.perform_request(payload) == {"id": 1}
    interface.create_chat_session_content.assert_called_once()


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


@pytest.mark.parametrize("slow_read", [False, True])
def test_execution_rechecks_iam_in_request_scope_and_closes_both_streams_before_finish(monkeypatch, slow_read):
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

    def write(*, json, headers):
        records.append(json)
        return {"data": {"id": 2, **json}}

    interface.api_client.api.create_chat_session_content.side_effect = write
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
        def __init__(self, history):
            self.history = history

        def __iter__(self):
            yield 'data: {"type":"TOOL_CALL_START","toolCallId":"t1","description":"private"}\n\n'
            yield 'data: {"type":"TEXT_MESSAGE_CONTENT","delta":"private"}\n\n'
            yield 'data: {"type":"TOOL_CALL_END","toolCallId":"t1"}\n\n'
            self.history.record({"type": "TEXT_MESSAGE_START", "messageId": "answer-id"})
            self.history.record({"type": "TEXT_MESSAGE_CONTENT", "delta": "answer"})
            self.history.finish()
            yield 'data: {"type":"RUN_FINISHED"}\n\n'

        def close(self):
            close("stream")

    def completion(**kwargs):
        assert kwargs["agui_history"].write_guard()
        assert kwargs["agui_run"].run_id == run.request_id
        kwargs["agui_run"].close()
        return SimpleNamespace(streaming_content=Stream(kwargs["agui_history"]), close=lambda: close("response"))

    monkeypatch.setattr(executor, "authorize_business_id", check_scope)
    interface.create_chat_completion.side_effect = completion
    if slow_read:
        read = Mock(return_value=(True, None))
        monkeypatch.setattr(executor, "run_sync_with_timeout", read)
    assert submit_run_in_background(run.request_id).wait(5)
    result = WhaleSessionCoordinator.get_run(run.request_id)
    if slow_read:
        assert read.call_args.kwargs["timeout"] == 5
        assert result.status == "reconciling" and not result.error_code and result.assistant_message_id == "answer-id"
        assert ChatRun.is_active(CODE, ACTOR.username)
        monkeypatch.setattr(sessions, "authorize_business_id", Mock())
        read.side_effect = lambda fn, timeout: (False, fn())
        polled = sessions.get_whale_session(ACTOR, request_id=run.request_id, interface=interface)
        assert polled["status"] == "succeeded" and polled["answer_text"] == "answer"
        assert read.call_count == 2
        interface.create_chat_completion.assert_called_once()
        assert not ChatRun.is_active(CODE, ACTOR.username)
        return
    assert (result.status, events) == ("succeeded", ["iam", "response", "stream"])
    assert records[-1]["property"]["extra"]["final_answer"] is True
    assert result.assistant_message_id == "answer-id"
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


@pytest.mark.parametrize("new_session", [False, True])
def test_full_execution_pool_fails_before_remote_writes_and_replay_skips_slot(monkeypatch, new_session):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(executor, "_RUN_SLOTS", slots)
    monkeypatch.setattr(sessions, "authorize_business_id", lambda actor, biz: {"bk_biz_id": biz})
    interface = Mock()
    kwargs = dict(
        message="question",
        idempotency_key="capacity",
        bk_biz_id=2,
        interface=interface,
        session_code="" if new_session else CODE,
    )
    assert slots.acquire(blocking=False)
    with pytest.raises(WhaleUnavailable) as exc:
        sessions.ask_whale(ACTOR, **kwargs)
    assert exc.value.status_code == 503
    slots.release()
    monkeypatch.setattr(sessions, "acquire_execution_slot", Mock(side_effect=AssertionError("unexpected reservation")))
    replay = sessions.ask_whale(ACTOR, **kwargs)
    assert replay["status"] == "failed" and replay["error_code"] == "capacity_full"
    assert sessions.get_whale_session(ACTOR, request_id=replay["request_id"], interface=interface) == replay
    assert not ChatRun.is_active(replay["session_code"], ACTOR.username)
    assert not interface.mock_calls


@pytest.mark.parametrize("scenario", ["init_error", "cancel", "start_error", "worker_error", "success"])
def test_reserved_slot_is_released_exactly_once_on_every_exit(monkeypatch, scenario):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(executor, "_RUN_SLOTS", slots)
    run, _ = _reserve()
    checked = []

    def initialize(*args):
        checked.append(not slots.acquire(blocking=False))
        if scenario == "init_error":
            raise WhaleUnavailable()
        return scenario != "cancel"

    def execute(request_id):
        checked.append(not slots.acquire(blocking=False))
        if scenario == "worker_error":
            raise RuntimeError()

    monkeypatch.setattr(sessions, "_initialize_run", initialize)
    monkeypatch.setattr(executor, "execute_run", execute)
    if scenario == "start_error":
        monkeypatch.setattr(threading.Thread, "start", Mock(side_effect=RuntimeError()))
    args = (ACTOR, run, Mock(), False, "", "question", None)
    if scenario in {"init_error", "start_error"}:
        with pytest.raises(WhaleUnavailable):
            sessions._submit(*args)
    elif scenario == "cancel":
        assert sessions._submit(*args) is None
    else:
        assert sessions._submit(*args).wait(5)
    assert checked == ([True, True] if scenario in {"worker_error", "success"} else [True])
    assert slots.acquire(blocking=False) and not slots.acquire(blocking=False)
    slots.release()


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


def test_web_reserves_before_post_and_hands_over_only_the_matching_turn(monkeypatch):
    from ai_agent.services import agui_api
    from ai_whale.resources import resources

    interface = Mock()
    user = {"session_code": CODE, "role": "user", "content": "question", "property": {"turn_id": "web"}}

    def write(**kwargs):
        assert 0 < kwargs["timeout"] < 60
        with pytest.raises(SessionBusy):
            _reserve()
        with pytest.raises(ValueError):
            ChatRun(CODE, ACTOR.username, user_message=user)
        return {"data": {**user, "id": 1}}

    interface.create_chat_session_content.side_effect = write
    monkeypatch.setattr(resources, "aidev_interface", interface)
    monkeypatch.setattr(resources, "get_request_username", lambda: ACTOR.username)
    resource = resources.CreateChatSessionContentResource()
    resource.perform_request(user)
    with pytest.raises(SessionBusy):
        _reserve()
    with pytest.raises(ValueError):
        ChatRun(CODE, ACTOR.username, user_message={"property": {"turn_id": "other"}})
    interface.iter_chat_session_contents.return_value = [user]
    _, run = agui_api.prepare_history(interface, CODE, ACTOR.username, bk_biz_id=2)
    with pytest.raises(SessionBusy):
        _reserve()
    with pytest.raises(ValueError):
        ChatRun(CODE, ACTOR.username, user_message=user)
    run.close()
    assert _reserve()[1]


def test_web_definite_post_error_releases_reservation(monkeypatch):
    failure = RuntimeError()
    from ai_whale.resources import resources

    interface = Mock()
    interface.create_chat_session_content.side_effect = failure
    monkeypatch.setattr(resources, "aidev_interface", interface)
    monkeypatch.setattr(resources, "get_request_username", lambda: ACTOR.username)
    with pytest.raises(type(failure)):
        resources.CreateChatSessionContentResource().perform_request(
            {"session_code": CODE, "role": "user", "content": "question"}
        )
    assert _reserve()[1]


@pytest.mark.parametrize("committed", [True, False])
def test_stop_during_remote_read_wins_at_commit(committed):
    run = _claim()
    _expire(run)

    def inspect(*args, **kwargs):
        _cancel(run)
        return (
            [
                {
                    "role": "assistant",
                    "status": "complete",
                    "content": "answer",
                    "property": {"turn_id": run.turn_id, "extra": {"final_answer": True}},
                }
            ]
            if committed
            else []
        )

    interface = SimpleNamespace(iter_chat_session_contents=inspect)
    assert reconcile_run(run.request_id, interface=interface) == "cancelled"
    assert not ChatRun.is_active(CODE, ACTOR.username)


def test_reconcile_hung_reader_cannot_extend_deadline_or_commit_late(monkeypatch):
    run = _claim()
    _expire(run)
    release = threading.Event()
    started = threading.Event()

    def stall(*args, **kwargs):
        started.set()
        release.wait(3)
        return []

    interface = SimpleNamespace(iter_chat_session_contents=stall)
    monkeypatch.setattr(executor, "_READBACK_TIMEOUT", 0.1)
    try:
        assert reconcile_run(run.request_id, interface=interface) == "reconciling"
        assert started.is_set() and ChatRun.is_active(CODE, ACTOR.username)
        with pytest.raises(SessionBusy):
            _reserve(key="next")
        _expire(run, deadline=True)
        assert reconcile_run(run.request_id, interface=interface) == "timed_out"
        assert not ChatRun.is_active(CODE, ACTOR.username)
        successor, _ = _reserve(key="next")
    finally:
        release.set()
    assert cache.get(successor.session_key) == successor.request_id
    assert WhaleSessionCoordinator.get_run(run.request_id).status == "timed_out"


def test_expired_reader_cannot_replace_a_live_deadline_with_a_timeout():
    run = _claim()
    assert not _finish(run, run.STATUS_TIMED_OUT)
    _expire(run)
    reader = WhaleSessionCoordinator.freeze_for_reconciliation(run.request_id)
    _expire(reader)
    assert not WhaleSessionCoordinator.finish_run(
        request_id=reader.request_id,
        lease_token=reader.lease_token,
        generation=reader.generation,
        status=run.STATUS_SUCCEEDED,
        from_reconciler=True,
    )
    assert WhaleSessionCoordinator.get_run(run.request_id).status == "reconciling"
    assert ChatRun.is_active(CODE, ACTOR.username)
    next_reader = WhaleSessionCoordinator.freeze_for_reconciliation(run.request_id)
    assert next_reader.generation > reader.generation
    assert next_reader.deadline_at == run.deadline_at


def test_expired_reconciliation_finalizes_without_new_lease():
    run = _claim()
    _expire(run)
    frozen = WhaleSessionCoordinator.freeze_for_reconciliation(run.request_id)
    _expire(run, deadline=True)
    interface = Mock()
    assert reconcile_run(run.request_id, interface=interface) == "timed_out"
    assert not interface.mock_calls
    assert WhaleSessionCoordinator.get_run(run.request_id).generation == frozen.generation


@pytest.mark.parametrize("leave_ours", [True, False])
def test_ambiguous_idempotency_add_is_compensated_by_owner_only(monkeypatch, leave_ours):
    original_add = cache.add
    keys = []

    def add(key, value, **kwargs):
        if key.startswith("whale_mcp:idem:"):
            run_key = f"whale_mcp:run:{value['request_id']}"
            keys.extend([key, run_key])
            cache.set(key, value if leave_ours else {"request_id": "successor"})
            if not leave_ours:
                cache.set(run_key, {"lease_token": "successor"})
            raise TimeoutError()
        return original_add(key, value, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(cache, "add", add)
        with pytest.raises(WhaleUnavailable):
            _reserve()
    assert cache.get(keys[0]) == (None if leave_ours else {"request_id": "successor"})
    assert cache.get(keys[1]) == (None if leave_ours else {"lease_token": "successor"})
    assert not ChatRun.is_active(CODE, ACTOR.username)
    if leave_ours:
        assert _reserve()[1]


def test_terminal_read_repairs_unlock_without_touching_later_web_owner(monkeypatch):
    from ai_whale.mcp import coordination

    run = _claim()
    with monkeypatch.context() as scoped:
        scoped.setattr(coordination, "_update_session", Mock(side_effect=TimeoutError()))
        with pytest.raises(WhaleUnavailable):
            _finish(run, run.STATUS_SUCCEEDED)
    assert ChatRun.is_active(CODE, ACTOR.username)
    assert WhaleSessionCoordinator.get_run(run.request_id).status == "succeeded"
    web = ChatRun(CODE, ACTOR.username)
    assert WhaleSessionCoordinator.get_run(run.request_id).status == "succeeded"
    assert cache.get(web.key) == web.run_id
    web.close()


@pytest.mark.parametrize("step", ["init", "submit", "start"])
def test_cancelled_error_never_leaks_capacity_or_queue(monkeypatch, step):
    from asyncio import CancelledError

    run, _ = _reserve()
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(executor, "_RUN_SLOTS", slots)

    def initialize(*args):
        if step == "init":
            raise CancelledError()
        return WhaleSessionCoordinator.mark_run_queued(run)

    monkeypatch.setattr(sessions, "_initialize_run", initialize)
    if step == "start":
        monkeypatch.setattr(threading.Thread, "start", Mock(side_effect=CancelledError()))
    submit = Mock(side_effect=CancelledError()) if step == "submit" else None
    with pytest.raises(CancelledError):
        sessions._submit(ACTOR, run, Mock(), False, "", "question", submit)
    assert not WhaleSessionCoordinator.get_run(run.request_id).active
    assert not ChatRun.is_active(CODE, ACTOR.username)
    assert slots.acquire(blocking=False) and not slots.acquire(blocking=False)
    slots.release()


def test_heartbeat_during_initialization_stops_after_fence_change(monkeypatch):
    run, _ = _reserve()
    refreshed = threading.Event()
    original = WhaleSessionCoordinator.refresh_run_heartbeat

    def refresh(*args, **kwargs):
        ok = original(*args, **kwargs)
        if ok and "progress" in kwargs:
            refreshed.set()
        return ok

    monkeypatch.setattr(WhaleSessionCoordinator, "refresh_run_heartbeat", refresh)
    monkeypatch.setattr(executor, "HEARTBEAT_INTERVAL_SECONDS", 0.01)
    interface = Mock()
    rows = []
    interface.retrieve_owned_chat_session.return_value = {"data": {"session_code": CODE}}
    interface.iter_chat_session_contents.side_effect = lambda *args, **kw: rows

    def write(*, params, timeout, username):
        assert timeout < 60 and refreshed.wait(1)
        rows.append(params)

    interface.create_chat_session_content.side_effect = write
    assert sessions._initialize_run(ACTOR, run, interface, False, "", "question")
    assert not original(run.request_id, run.lease_token, run.generation)
    assert WhaleSessionCoordinator.get_run(run.request_id).status == "queued"


@pytest.mark.parametrize("frozen", [True, False])
def test_cancellation_fences_stale_writer_before_any_remote_read(monkeypatch, frozen):
    run = _claim()
    _expire(run)
    if frozen:
        WhaleSessionCoordinator.freeze_for_reconciliation(run.request_id)
    monkeypatch.setattr(sessions, "authorize_business_id", Mock())
    interface = Mock()
    result = sessions.cancel_whale_run(ACTOR, request_id=run.request_id, interface=interface)
    assert result["status"] == "cancelled" and result["terminal"] and result["cancel_requested"]
    interface.iter_chat_session_contents.assert_not_called()
    assert not ChatRun.is_active(CODE, ACTOR.username)


def test_ambiguous_session_add_does_not_leave_a_busy_session(monkeypatch):
    original = cache.add

    def add(key, value, **kwargs):
        assert key == ChatRun.session_key(CODE, ACTOR.username)
        assert original(key, value, **kwargs)
        raise TimeoutError()

    with monkeypatch.context() as scoped:
        scoped.setattr(cache, "add", add)
        with pytest.raises(WhaleUnavailable):
            _reserve()
    assert _reserve()[1]


def test_initialization_does_not_start_a_write_past_the_remaining_budget():
    run, _ = _reserve()
    run.deadline_at = timezone.now() + timedelta(seconds=1)
    interface = Mock()
    interface.retrieve_owned_chat_session.return_value = {"data": {"session_code": CODE}}
    interface.iter_chat_session_contents.return_value = []
    with pytest.raises(WhaleUnavailable):
        sessions._submit(ACTOR, run, interface, False, "", "next", None)
    interface.create_chat_session_content.assert_not_called()
    assert not ChatRun.is_active(CODE, ACTOR.username)


def test_worker_cancellation_after_claim_releases_the_lease(monkeypatch):
    from asyncio import CancelledError

    run, _ = _reserve()
    assert WhaleSessionCoordinator.mark_run_queued(run)
    monkeypatch.setattr(executor, "authorize_business_id", Mock(side_effect=CancelledError()))
    with pytest.raises(CancelledError):
        executor.execute_run(run.request_id)
    assert WhaleSessionCoordinator.get_run(run.request_id).status == "failed"
    assert not ChatRun.is_active(CODE, ACTOR.username)


@pytest.mark.parametrize("binding", [None, "different", "answer"])
def test_reconcile_checks_staged_publication_even_when_final_text_is_present(monkeypatch, binding):
    from ai_agent.services import generative_ui
    from ai_agent.services.alert_diagnosis_cards import normalize_log_records_data

    monkeypatch.setattr(generative_ui, "_get_publication_model", lambda: None)
    monkeypatch.setattr(generative_ui.settings, "AI_WHALE_GENERATIVE_UI_REQUIRE_DB", False, raising=False)
    run = _claim()
    collector = generative_ui.TurnPublicationCollector(
        session_code=CODE, username=run.username, tenant_id=run.tenant_id, turn_id=run.turn_id, bk_biz_id=run.bk_biz_id
    )
    data, _ = normalize_log_records_data(match_count=1, pattern="sample", samples=["sample"])
    collector.publish("log_records", data, query_context={"index_set_id": 3})
    interface = Mock()
    api = Mock()
    api.create_chat_session_content.side_effect = lambda json, headers: {"data": {"id": 1, **json}}
    history = AguiSessionHistory(api, CODE, username=run.username, turn_id=run.turn_id, mark_final_answer=True)
    history.record({"type": "TEXT_MESSAGE_START", "messageId": "answer"})
    history.record({"type": "TEXT_MESSAGE_CONTENT", "delta": "synthetic"})
    history.set_publications(collector.refs)
    history.finish()
    assert not history.failed
    interface.iter_chat_session_contents.return_value = [api.create_chat_session_content.call_args.kwargs["json"]]
    if binding:
        collector.bind(assistant_message_id=binding)
    _expire(run)
    assert reconcile_run(run.request_id, interface=interface) == ("succeeded" if binding == "answer" else "failed")


@pytest.fixture
def web(monkeypatch):
    from ai_agent.services import metrics_reporter
    from ai_whale.resources import resources

    interface = Mock()
    user = {"role": "user", "session_code": CODE, "content": "question", "property": {"turn_id": "web"}}
    saved = [user]

    def save_content(params, **_kw):
        row = {**params, "id": 1}
        saved[:] = [row]
        return {"data": row}

    interface.create_chat_session_content.side_effect = save_content
    interface.iter_chat_session_contents.side_effect = lambda *_a, **_kw: list(saved)
    monkeypatch.setattr(resources, "aidev_interface", interface)
    monkeypatch.setattr(resources, "get_request_username", lambda: ACTOR.username)
    monkeypatch.setattr(metrics_reporter, "get_request_username", lambda: ACTOR.username)
    monkeypatch.setattr(resources, "get_agent_code_by_scenario_route", lambda: resources.settings.AIDEV_AGENT_APP_CODE)
    monkeypatch.setattr(resources, "_request_bk_biz_id", lambda data: 2)
    monkeypatch.setattr(resources.settings, "AIDEV_AGENT_LLM_DEFAULT_TEMPERATURE", 0, raising=False)
    return SimpleNamespace(
        interface=interface,
        user=user,
        saved=saved,
        sent=lambda: interface.create_chat_session_content.call_args.kwargs["params"],
        create=lambda: resources.CreateChatSessionContentResource().perform_request(user),
        complete=lambda stream: resources.CreateChatCompletionResource().perform_request(
            {"session_code": CODE, "execute_kwargs": {"stream": stream}}
        ),
    )


def test_database_cache_web_stream_handover_and_mcp_release(web):
    from django.core.management import call_command
    from django.db import connection
    from django.test import override_settings

    from ai_agent.services.agui import stream_events

    backend = {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "whale_test_cache"}
    assert connection.vendor == "sqlite"
    with override_settings(CACHES={"default": backend}, DATABASE_ROUTERS=[]):
        call_command("createcachetable", verbosity=0)
        try:
            assert web.create()["id"] == 1
            assert ChatRun.is_active(CODE, ACTOR.username)
            with pytest.raises(SessionBusy):
                _reserve()

            def complete(agui_run, agui_history, **kwargs):
                assert kwargs["allow_manual_alert_submission"] is True
                assert cache.get(agui_run.key) == agui_run.run_id
                chunks = iter(['data: {"event":"text","content":"answer"}', 'data: {"event":"done"}'])
                return stream_events(CODE, chunks, agui_history, agui_run, Mock())

            web.interface.create_chat_completion.side_effect = complete
            web.interface.api_client.api.create_chat_session_content.side_effect = lambda json, **kw: {
                "data": {**json, "id": 2}
            }
            assert "RUN_FINISHED" in "".join(web.complete(True))
            assert not ChatRun.is_active(CODE, ACTOR.username)
            run = _claim()
            assert _finish(run, run.STATUS_SUCCEEDED)
            assert not ChatRun.is_active(CODE, ACTOR.username)
            writer = ChatRun(CODE, ACTOR.username, writing=True)
            assert ChatRun.stop(CODE, ACTOR.username)
            with pytest.raises(ValueError, match="已停止"):
                writer.pending(web.saved[0])
            writer.close()
            with pytest.raises(ValidationError, match="已停止"):
                web.complete(True)
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TABLE whale_test_cache")


@pytest.mark.parametrize("record", [{"id": 1}, {"property": {"turn_id": "web"}}])
def test_web_stop_before_handover_rejects_late_generation_only_for_that_turn(record):
    reservation = ChatRun(CODE, ACTOR.username, writing=True)
    reservation.pending(record)
    assert ChatRun.stop(CODE, ACTOR.username)
    assert not ChatRun.is_active(CODE, ACTOR.username)
    with pytest.raises(ValueError, match="已停止"):
        ChatRun(CODE, ACTOR.username, user_message=record)
    ChatRun(CODE, ACTOR.username, user_message={"id": 2}).close()


@pytest.mark.parametrize("stream, error", [(True, "cancel"), (False, "cancel"), (False, "error"), (False, "")])
def test_web_after_handover_always_releases_on_setup_error_or_nonstream(web, stream, error):
    from asyncio import CancelledError

    web.create()
    failure = CancelledError if error == "cancel" else RuntimeError

    def execute(**kwargs):
        assert ChatRun.is_active(CODE, ACTOR.username)
        if error:
            raise failure()
        return "answer"

    web.interface.create_chat_completion.side_effect = execute
    if error:
        with pytest.raises(failure):
            web.complete(stream)
    else:
        assert web.complete(stream) == "answer"
    assert not ChatRun.is_active(CODE, ACTOR.username)


@pytest.mark.parametrize("successor", [False, True])
def test_ambiguous_redis_handover_cleans_up_only_the_new_owner(monkeypatch, web, successor):
    web.create()

    def redis_eval(script, count, key, owner, ttl, value):
        assert count == 1
        if cache.get(key) != owner:
            return 0
        if not ttl:
            return cache.delete(key)
        cache.set(key, value, timeout=ttl)
        if owner.startswith("web-pending:"):
            assert ttl <= 60
            if successor:
                cache.set(key, "other")
            raise TimeoutError()
        return 1

    client = SimpleNamespace(
        get_client=lambda write: SimpleNamespace(eval=redis_eval), make_key=lambda key: key, encode=lambda value: value
    )
    monkeypatch.setattr(caches["default"], "client", client, raising=False)
    with pytest.raises(TimeoutError):
        web.complete(True)
    assert cache.get(ChatRun.session_key(CODE, ACTOR.username)) == ("other" if successor else None)
    web.interface.create_chat_completion.assert_not_called()


def test_non_redis_client_without_eval_uses_cache_fallback(monkeypatch, web):
    client = SimpleNamespace(get_client=lambda write: object())
    monkeypatch.setattr(caches["default"], "client", client, raising=False)
    web.create()
    web.complete(False)
    assert not ChatRun.is_active(CODE, ACTOR.username)


@pytest.mark.parametrize("response, uncertain", [({"result": False}, False), ({}, True), ({"data": {}}, True)])
def test_web_only_releases_definitively_rejected_posts(web, response, uncertain):
    web.interface.create_chat_session_content.side_effect = None
    web.interface.create_chat_session_content.return_value = response
    with pytest.raises(ValidationError):
        web.create()
    assert ChatRun.is_active(CODE, ACTOR.username) is uncertain


@pytest.mark.parametrize("failure", [TimeoutError(), ConnectionError()])
def test_web_uncertain_post_holds_until_latest_turn_is_visible(web, failure):
    from ai_agent.services import agui_api

    web.interface.create_chat_session_content.side_effect = failure
    web.interface.iter_chat_session_contents.side_effect = None
    web.interface.iter_chat_session_contents.return_value = []
    with pytest.raises(type(failure)):
        web.create()
    sent_user = web.sent()
    assert sent_user["property"]["turn_id"] != "web"
    key = ChatRun.session_key(CODE, ACTOR.username)
    assert cache.get(key).startswith("web-uncertain:")
    with pytest.raises(SessionBusy):
        _reserve()
    with pytest.raises(ValidationError):
        web.create()
    web.interface.create_chat_session_content.assert_called_once()
    web.interface.iter_chat_session_contents.return_value = [{**sent_user, "content": "other"}]
    with pytest.raises(ValidationError):
        web.complete(True)
    assert cache.get(key).startswith("web-uncertain:")
    web.interface.iter_chat_session_contents.return_value = [sent_user]
    _, run = agui_api.prepare_history(web.interface, CODE, ACTOR.username)
    assert cache.get(key) == run.run_id
    run.close()
    assert _reserve()[1]


def test_stopped_uncertain_web_post_waits_for_late_write_and_cannot_generate(web):
    web.interface.create_chat_session_content.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        web.create()
    sent_user = web.sent()
    web.saved[:] = [sent_user]
    assert ChatRun.stop(CODE, ACTOR.username)
    with pytest.raises(SessionBusy):
        _reserve()
    with pytest.raises(ValidationError, match="已停止"):
        web.complete(True)
    web.interface.create_chat_completion.assert_not_called()
    assert _reserve()[1]


def test_only_stopped_pending_web_turn_can_be_continued_from_mcp(monkeypatch, web):
    monkeypatch.setattr(sessions, "authorize_business_id", lambda actor, biz: {"bk_biz_id": biz})
    web.interface.retrieve_owned_chat_session.return_value = {"data": {"session_code": CODE}}
    created = web.create()
    assert created["property"]["turn_id"] != "web"
    assert ChatRun.stop(CODE, ACTOR.username)
    state = sessions.get_whale_session(ACTOR, session_code=CODE, interface=web.interface)
    assert state["status"] == state["turns"][-1]["status"] == "cancelled"
    latest = {**created, "property": {"turn_id": "later"}}
    web.saved[:] = [created, latest]
    with pytest.raises(sessions.SessionWebRequired):
        sessions._ensure_ready_history(
            web.interface, SimpleNamespace(session_code=CODE, username=ACTOR.username, tenant_id=ACTOR.tenant_id)
        )
    rows = [created]
    web.saved[:] = rows
    web.interface.iter_chat_session_contents.side_effect = lambda *_a, **_kw: list(rows)
    web.interface.create_chat_session_content.side_effect = lambda params, **kw: rows.append(params)
    submit = Mock(return_value=None)
    result = sessions.ask_whale(
        ACTOR, message="continue", idempotency_key="next", session_code=CODE, interface=web.interface, submit_fn=submit
    )
    assert result["status"] == "queued"
    submit.assert_called_once_with(result["request_id"])


def test_session_poll_reconciles_uncertain_web_post_from_the_loaded_page(monkeypatch, web):
    monkeypatch.setattr(sessions, "authorize_business_id", Mock())
    web.interface.create_chat_session_content.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        web.create()
    web.saved[:] = [web.sent()]
    web.interface.retrieve_owned_chat_session.return_value = {"data": {"session_code": CODE}}
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=web.interface)
    web.interface.iter_chat_session_contents.assert_called_once()
    assert result["status"] == "running" and cache.get(ChatRun.session_key(CODE, ACTOR.username)).startswith(
        "web-pending:"
    )
    web.complete(False)
    assert not ChatRun.is_active(CODE, ACTOR.username)


def test_uncertain_mcp_write_readback_respects_deadline_and_never_posts_again(monkeypatch):
    run, _ = _reserve()
    interface = Mock()
    interface.create_chat_session_content.side_effect = TimeoutError()
    read = Mock(return_value=(True, None))
    monkeypatch.setattr(executor, "run_sync_with_timeout", read)
    assert not sessions._create_or_confirm_user_message(interface, run=run, message="question")
    assert 0 < read.call_args.kwargs["timeout"] < 60
    assert ChatRun.is_active(CODE, ACTOR.username)
    _expire(run, deadline=True)
    assert reconcile_run(run.request_id, interface=interface) == "timed_out"
    assert not ChatRun.is_active(CODE, ACTOR.username)
    read.assert_called_once()
    interface.create_chat_session_content.assert_called_once()


@pytest.mark.parametrize("late", [True, False])
def test_mcp_uncertain_post_never_repeats_or_releases_on_first_empty_read(monkeypatch, late):
    monkeypatch.setattr(sessions, "authorize_business_id", lambda actor, biz: {"bk_biz_id": biz})
    interface = Mock()
    interface.retrieve_owned_chat_session.return_value = {"data": {"session_code": CODE}}
    interface.create_chat_session_content.side_effect = TimeoutError()
    interface.iter_chat_session_contents.return_value = []
    submit = Mock()
    kwargs = dict(message="question", session_code=CODE, idempotency_key="ask", interface=interface, submit_fn=submit)
    first = sessions.ask_whale(ACTOR, **kwargs)
    assert first["status"] == "reconciling"
    run = WhaleSessionCoordinator.get_run(first["request_id"])
    assert run.pending_user_digest and "question" not in str(run)
    assert sessions.ask_whale(ACTOR, **kwargs)["request_id"] == first["request_id"]
    with pytest.raises(SessionBusy):
        sessions.ask_whale(ACTOR, **{**kwargs, "idempotency_key": "different"})
    posted = interface.create_chat_session_content.call_args.kwargs["params"]
    interface.iter_chat_session_contents.return_value = [{**posted, "content": "other"}]
    assert sessions.get_whale_session(ACTOR, request_id=run.request_id, interface=interface)["status"] == "reconciling"
    if late:
        interface.iter_chat_session_contents.return_value = [posted]
    else:
        _expire(run)
    result = sessions.get_whale_session(ACTOR, request_id=run.request_id, interface=interface)
    assert result["status"] == ("needs_web" if late else "failed")
    assert not ChatRun.is_active(CODE, ACTOR.username)
    interface.create_chat_session_content.assert_called_once()
    submit.assert_not_called()


def test_web_stop_between_reconcile_decision_and_commit_wins(monkeypatch):
    from ai_whale.mcp import coordination

    run = _claim()
    _expire(run)
    frozen = WhaleSessionCoordinator.freeze_for_reconciliation(run.request_id)
    finish = coordination._finish

    def stop_before_commit(*args):
        assert ChatRun.stop(CODE, ACTOR.username)
        return finish(*args)

    monkeypatch.setattr(coordination, "_finish", stop_before_commit)
    assert WhaleSessionCoordinator.finish_run(
        request_id=run.request_id,
        lease_token=frozen.lease_token,
        generation=frozen.generation,
        status=run.STATUS_SUCCEEDED,
        assistant_message_id="answer",
        from_reconciler=True,
    )
    current = WhaleSessionCoordinator.get_run(run.request_id)
    assert current.status == "cancelled" and not current.assistant_message_id


def test_poll_persisted_timeout_never_reads_aidev_again(monkeypatch):
    monkeypatch.setattr(sessions, "authorize_business_id", Mock())
    run = _claim()
    _expire(run, deadline=True)
    interface = Mock()
    interface.iter_chat_session_contents.side_effect = TimeoutError()
    for _ in range(2):
        result = sessions.get_whale_session(ACTOR, request_id=run.request_id, interface=interface)
        assert result["status"] == "timed_out"
    assert not interface.mock_calls


def test_orphan_idempotency_entry_repairs_only_its_own_reservation():
    original, _ = _reserve()
    cache.delete(f"whale_mcp:run:{original.request_id}")
    new, created = _reserve()
    assert created and new.request_id != original.request_id
    assert _reserve()[0].request_id == new.request_id
    cache.delete(f"whale_mcp:run:{new.request_id}")
    cache.set(new.session_key, "successor")
    with pytest.raises(SessionBusy):
        _reserve()
    assert cache.get(new.session_key) == "successor"


@pytest.mark.parametrize("published", [True, False])
@pytest.mark.parametrize("snapshot", ["empty", "user", "intermediate"])
def test_session_rereads_once_when_success_overtakes_history(monkeypatch, published, snapshot):
    monkeypatch.setattr(sessions, "authorize_business_id", Mock())
    run = _claim()
    interface = Mock()
    interface.retrieve_owned_chat_session.return_value = {"data": {"session_code": CODE}}
    user = {"role": "user", "property": {"turn_id": run.turn_id}}
    answer = {
        "role": "assistant",
        "content": "answer",
        "status": "complete",
        "property": {
            "turn_id": run.turn_id,
            "builtin_property": {"message_id": "final"},
            "extra": {"evidence_scopes": []},
        },
    }

    def page(*args, **kwargs):
        if interface.iter_chat_session_contents.call_count == 1:
            assert WhaleSessionCoordinator.finish_run(
                request_id=run.request_id,
                lease_token=run.lease_token,
                generation=run.generation,
                status=run.STATUS_SUCCEEDED,
                assistant_message_id="final",
            )
            if snapshot == "empty":
                return []
            if snapshot == "intermediate":
                return [user, {**answer, "content": "partial", "property": {"turn_id": run.turn_id}}]
            return [user]
        return [user, answer] if published else [user]

    interface.iter_chat_session_contents.side_effect = page
    if published:
        result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
        assert result["status"] == "succeeded" and result["answer_text"] == "answer"
    else:
        with pytest.raises(WhaleUnavailable):
            sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert interface.iter_chat_session_contents.call_count == 2


def test_stopped_pending_web_turn_persists_terminal_record_surviving_cache_expiry(monkeypatch, web):
    monkeypatch.setattr(sessions, "authorize_business_id", lambda actor, biz: {"bk_biz_id": biz})
    web.interface.retrieve_owned_chat_session.return_value = {"data": {"session_code": CODE}}
    rows = []

    def append_content(params, **_kw):
        rows.append(params)
        return {"result": True, "data": {"id": len(rows), **params}}

    web.interface.create_chat_session_content.side_effect = append_content
    web.interface.iter_chat_session_contents.side_effect = lambda *_a, **_kw: list(rows)
    web.create()
    assert ChatRun.stop(CODE, ACTOR.username, interface=web.interface)
    assert len(rows) == 2 and rows[-1]["role"] == "assistant" and rows[-1]["status"] == "error"
    assert rows[-1]["property"]["extra"]["whale_web_stopped"] is True
    assert not ChatRun.is_active(CODE, ACTOR.username)

    # Simulate 4-hour stop cache expiry: persisted stop record still reads back as cancelled and allows MCP continue.
    cache.clear()
    state = sessions.get_whale_session(ACTOR, session_code=CODE, interface=web.interface)
    assert state["status"] == state["turns"][-1]["status"] == "cancelled"
    submit = Mock(return_value=None)
    result = sessions.ask_whale(
        ACTOR,
        message="continue after ttl",
        idempotency_key="after-ttl",
        session_code=CODE,
        interface=web.interface,
        submit_fn=submit,
    )
    assert result["status"] == "queued"
    submit.assert_called_once_with(result["request_id"])


def test_stopping_pending_web_turn_holds_lease_during_write_and_reconciles_timeout(monkeypatch, web):
    monkeypatch.setattr(sessions, "authorize_business_id", lambda actor, biz: {"bk_biz_id": biz})
    web.interface.retrieve_owned_chat_session.return_value = {"data": {"session_code": CODE}}
    rows = []
    seen_busy_during_write = []

    def append_content(params, **_kw):
        if params.get("role") == "assistant":
            key = ChatRun.session_key(CODE, ACTOR.username)
            assert str(cache.get(key) or "").startswith("web-stopping:")
            with pytest.raises(SessionBusy):
                _reserve()
            seen_busy_during_write.append(True)
        rows.append(params)
        return {"result": True, "data": {"id": len(rows), **params}}

    web.interface.create_chat_session_content.side_effect = append_content
    web.interface.iter_chat_session_contents.side_effect = lambda *_a, **_kw: list(rows)
    web.create()
    assert ChatRun.stop(CODE, ACTOR.username, interface=web.interface)
    assert seen_busy_during_write == [True]
    assert not ChatRun.is_active(CODE, ACTOR.username)

    # Uncertain timeout during stop write keeps bounded web-stopping lease until reconcile_web sees the row.
    rows.clear()
    web.create()
    stop_turn_id = rows[-1]["property"]["turn_id"]

    def timeout_on_stop(params, **_kw):
        if params.get("role") == "assistant":
            raise TimeoutError("stop write timed out")
        rows.append(params)
        return {"result": True, "data": {"id": len(rows), **params}}

    web.interface.create_chat_session_content.side_effect = timeout_on_stop
    assert ChatRun.stop(CODE, ACTOR.username, interface=web.interface)
    assert str(cache.get(ChatRun.session_key(CODE, ACTOR.username)) or "").startswith("web-stopping:")
    with pytest.raises(SessionBusy):
        _reserve()
    # Once the late stop record becomes visible, reconcile_web releases the stopping lease.
    rows.append(
        {
            "role": "assistant",
            "content": "对话已停止",
            "status": "error",
            "property": {"turn_id": stop_turn_id, "extra": {"evidence_scopes": [], "whale_web_stopped": True}},
        }
    )
    ChatRun.reconcile_web(CODE, ACTOR.username, lambda: list(rows))
    assert not ChatRun.is_active(CODE, ACTOR.username)


def test_hoisted_aidev_message_id_confirms_user_write_pending_prefix_and_tool_duration(monkeypatch):
    from ai_agent.services.agui import _pending_prefix
    from ai_whale.mcp.contracts import compute_input_digest
    from ai_whale.mcp.projection import _summarize_tool_pair

    run, _ = _reserve(key="hoisted-msg", message="check hoisted message")
    digest = compute_input_digest({"message": "check hoisted message"})
    interface = Mock()
    # Real AIDEV hoists builtin_property keys to top-level and sets property.builtin_property to None.
    interface.iter_chat_session_contents.return_value = [
        {
            "id": 9001,
            "role": "user",
            "content": "check hoisted message",
            "status": "complete",
            "message_id": run.user_message_id,
            "property": {"turn_id": run.turn_id, "builtin_property": None},
        }
    ]
    assert executor.user_write_confirmed(interface, run, digest) is True

    # Mismatched hoisted message_id MUST still fail confirmation.
    interface.iter_chat_session_contents.return_value[0]["message_id"] = "wrong-message-id"
    assert executor.user_write_confirmed(interface, run, digest) is False

    # End-to-end ask_whale queues cleanly instead of deferring with user_write_unconfirmed.
    monkeypatch.setattr(sessions, "authorize_business_id", lambda actor, biz: {"bk_biz_id": biz})
    ask_aidev = Mock()
    ask_aidev.retrieve_owned_chat_session.return_value = {"data": {"session_code": CODE}}
    stored_rows = []

    def create_content(params, **_kw):
        prop = params.get("property") or {}
        hoisted_mid = (prop.get("builtin_property") or {}).get("message_id")
        stored_rows.append(
            {
                "id": len(stored_rows) + 1,
                "role": params["role"],
                "content": params["content"],
                "status": params["status"],
                "message_id": hoisted_mid,
                "property": {"turn_id": prop.get("turn_id"), "builtin_property": None},
            }
        )
        return {"result": True, "data": stored_rows[-1]}

    ask_aidev.create_chat_session_content.side_effect = create_content
    ask_aidev.iter_chat_session_contents.side_effect = lambda *_a, **_kw: list(stored_rows)
    assert _finish(run, run.STATUS_CANCELLED)
    submit = Mock(return_value=None)
    queued = sessions.ask_whale(
        ACTOR,
        message="analyze alert with hoisted id",
        idempotency_key="ask-hoisted-id",
        session_code=CODE,
        interface=ask_aidev,
        submit_fn=submit,
    )
    assert queued["status"] == "queued"
    submit.assert_called_once_with(queued["request_id"])

    # _pending_prefix handles hoisted top-level message_id when turn_id is absent.
    prefix_builtin = _pending_prefix({"property": {"builtin_property": {"message_id": "mid-1"}}})
    prefix_hoisted = _pending_prefix({"message_id": "mid-1", "property": {"builtin_property": None}})
    assert prefix_builtin and prefix_builtin == prefix_hoisted

    # _summarize_tool_pair picks up hoisted top-level duration when additional_kwargs is absent.
    summary = _summarize_tool_pair(
        {"function": {"name": "search_spans"}},
        {"status": "complete", "duration": 245, "property": {"builtin_property": None}},
    )
    assert summary["status"] == "succeeded" and summary["duration_ms"] == 245

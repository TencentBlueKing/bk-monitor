"""Exercise AG-UI integration with the installed host platform adapter."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bkapi_client_core.exceptions import HTTPResponseError, JSONResponseError, ReadTimeout
from django.conf import settings
from rest_framework.exceptions import NotFound

from ai_agent.core.aidev_interface import AIDevInterface
from ai_agent.services.agui import ChatRun, stream_events
from ai_agent.services.agui_history import AguiSessionHistory
from ai_agent.services.hermes_executor import HermesChatExecutor
from ai_agent.services.metrics_reporter import EnhancedStreamingResponseWrapper, StreamingMetricsTracker


def test_session_create_and_list_share_v2_protocol_without_mutating_input(monkeypatch):
    monkeypatch.setattr(settings, "AI_AGENT_STREAM_PROTOCOL", "agui", raising=False)
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    interface.api_client.api.create_chat_session.return_value = {
        "result": True,
        "data": {"role_info": {"role_content": [{"content": "system"}]}},
    }
    interface.create_chat_session_content = Mock()
    params = {"session_code": "s1", "session_name": "会话"}
    interface.create_chat_session(params, "alice")
    payload = interface.api_client.api.create_chat_session.call_args.kwargs
    assert params == {"session_code": "s1", "session_name": "会话"}
    assert payload["headers"] == {"X-BKAIDEV-USER": "alice"}
    assert payload["json"]["protocol_version"] == "v2"
    assert payload["json"]["session_type"] == "agent"
    assert payload["json"]["channel_type"] == "popup"
    interface.list_chat_sessions("alice", page=2, page_size=10)
    assert interface.api_client.api.list_chat_session.call_args.kwargs == {
        "headers": {"X-BKAIDEV-USER": "alice"},
        "params": {"protocol_version": "v2", "session_type": "agent", "page": 2, "page_size": 10},
    }


@pytest.mark.parametrize("owner_field", ["username", "bk_username"])
def test_session_update_is_authorized_for_the_owner(owner_field):
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    api.retrieve_chat_session.return_value = {"data": {owner_field: "alice"}, "result": True}

    payload = {"session_code": "s1", "session_name": "New name"}
    interface.update_chat_session("s1", payload, username="alice")
    api.update_chat_session.assert_called_once_with(
        path_params={"session_code": "s1"}, json=payload, headers={"X-BKAIDEV-USER": "alice"}
    )
    api.list_chat_session.assert_not_called()

    api.update_chat_session.reset_mock()
    with pytest.raises(NotFound):
        interface.update_chat_session("s1", payload, username="bob")
    api.update_chat_session.assert_not_called()


@pytest.mark.parametrize("access_only", [False, True])
def test_session_detail_created_by_owner_is_accepted_without_list_lookup(access_only):
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    response = {
        "result": True,
        "data": {
            "session_code": "s1",
            "created_by": "alice",
            "updated_by": "alice",
            "is_temporary": True,
        },
    }
    api.retrieve_chat_session.return_value = response

    assert interface.retrieve_owned_chat_session("s1", username="alice", access_only=access_only) == response
    api.list_chat_session.assert_not_called()


def test_session_detail_created_by_for_another_user_is_rejected():
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    api.retrieve_chat_session.return_value = {
        "result": True,
        "data": {"session_code": "s1", "created_by": "bob", "is_temporary": True},
    }
    api.list_chat_session.return_value = {
        "result": True,
        "data": {"results": [{"session_code": "s1"}], "count": 1},
    }

    with pytest.raises(NotFound):
        interface.retrieve_owned_chat_session("s1", username="alice")
    api.list_chat_session.assert_not_called()


def test_access_only_accepts_created_by_owner_for_temporary_session():
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    code = "monitor-7-" + "a" * 32
    api.list_chat_session.return_value = {"result": True, "data": {"results": [], "count": 0}}
    api.retrieve_chat_session.return_value = {
        "result": True,
        "data": {"session_code": code, "created_by": "alice", "is_temporary": True},
    }

    assert (
        interface.retrieve_owned_chat_session(code, username="alice", access_only=True)
        == api.retrieve_chat_session.return_value
    )
    api.list_chat_session.assert_called_once()


def test_legacy_session_without_owner_is_checked_against_user_session_list(monkeypatch):
    monkeypatch.setattr(settings, "AI_AGENT_STREAM_PROTOCOL", "agui", raising=False)
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    response = {"data": {"is_temporary": False}, "result": True}
    api.retrieve_chat_session.return_value = response
    api.list_chat_session.side_effect = [
        {"data": {"results": [{"session_code": "s2"}], "count": 101}},
        {"data": {"results": [{"session_code": "s1"}], "count": 101}},
        {"data": []},
    ]

    assert interface.retrieve_owned_chat_session("s1", username="alice") == response
    with pytest.raises(NotFound):
        interface.retrieve_owned_chat_session("s1", username="bob")
    assert api.list_chat_session.call_args.kwargs["headers"] == {"X-BKAIDEV-USER": "bob"}
    assert api.list_chat_session.call_args.kwargs["params"] == {"page": 1, "page_size": 100}


@pytest.mark.parametrize("access_only", [True, False])
@pytest.mark.parametrize("changes", [{"created_by": "user-b"}, {"session_code": "other"}])
def test_session_detail_conflicts_are_rejected_in_both_modes(access_only, changes):
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    code = "monitor-2-" + "a" * 32
    row = {"session_code": code, "username": "user-a"}
    interface.api_client.api.list_chat_session.return_value = {"data": [row]}
    interface.api_client.api.retrieve_chat_session.return_value = {"data": {**row, **changes}}
    with pytest.raises(NotFound):
        interface.retrieve_owned_chat_session(code, username="user-a", access_only=access_only)


def test_recent_session_access_reads_current_owner_once_per_request():
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    code = "monitor-7-" + "a" * 32
    row = {"session_code": code, "created_by": "alice", "protocol_version": "v2"}
    api.list_chat_session.side_effect = [
        {"result": True, "data": {"results": [row], "count": 1}},
        {"result": True, "data": [{**row, "created_by": "bob"}]},
    ]
    assert interface.retrieve_owned_chat_session(code, username="alice", access_only=True)["data"] == row
    with pytest.raises(NotFound):
        interface.retrieve_owned_chat_session(code, username="alice", access_only=True)
    assert api.list_chat_session.call_count == 2
    for call in api.list_chat_session.call_args_list:
        assert call.kwargs == {"params": {"page": 1, "page_size": 100}, "headers": {"X-BKAIDEV-USER": "alice"}}
    api.retrieve_chat_session.assert_not_called()
    api.retrieve_chat_session.return_value = {"result": True, "data": {"username": "alice", "tools": []}}
    assert interface.retrieve_owned_chat_session(code, username="alice")["data"]["tools"] == []


@pytest.mark.parametrize("error", [ReadTimeout, HTTPResponseError, JSONResponseError])
@pytest.mark.parametrize("owner_field", ["bk_username", "created_by"])
def test_optional_list_failure_uses_explicit_detail_owner(error, owner_field):
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    code = "monitor-7-" + "d" * 32
    api.list_chat_session.side_effect = error()
    detail = {"result": True, "data": {owner_field: "alice"}}
    api.retrieve_chat_session.return_value = detail

    assert interface.retrieve_owned_chat_session(code, username="alice", access_only=True) == detail
    api.list_chat_session.assert_called_once()
    api.retrieve_chat_session.assert_called_once_with(
        path_params={"session_code": code}, headers={"X-BKAIDEV-USER": "alice"}
    )


@pytest.mark.parametrize(
    "session", [{}, {"username": "bob"}, {"username": "alice", "created_by": "bob"}]
)
def test_optional_list_timeout_rejects_unverified_detail_without_retry(session):
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    api.list_chat_session.side_effect = ReadTimeout()
    api.retrieve_chat_session.return_value = {"result": True, "data": session}

    with pytest.raises(NotFound):
        interface.retrieve_owned_chat_session("monitor-7-" + "e" * 32, username="alice", access_only=True)
    api.list_chat_session.assert_called_once()
    api.retrieve_chat_session.assert_called_once()


def test_list_probe_does_not_hide_unexpected_errors():
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    api.list_chat_session.side_effect = RuntimeError()

    with pytest.raises(RuntimeError):
        interface.retrieve_owned_chat_session("monitor-7-" + "f" * 32, username="alice", access_only=True)
    api.retrieve_chat_session.assert_not_called()


@pytest.mark.parametrize(
    "case", ["missing", "failed", "other_user", "conflict", "duplicate", "invalid", "stale", "malformed"]
)
def test_unconfirmed_access_cannot_read_messages(case):
    from ai_agent.services.agui_api import prepare_history

    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    code = "monitor--7-" + "b" * 32
    row = {"session_code": code, "created_by": "alice", "protocol_version": "v2"}
    data = {
        "missing": [{**row, "session_code": "other"}],
        "failed": [row],
        "other_user": [{**row, "created_by": "bob"}],
        "conflict": [{**row, "bk_username": "bob"}],
        "duplicate": [row, row],
        "invalid": {"results": None},
        "stale": [{"session_code": code}],
        "malformed": [row],
    }[case]
    api.list_chat_session.return_value = {"result": None if case == "malformed" else case != "failed", "data": data}
    api.retrieve_chat_session.return_value = {
        "data": {"created_by": "bob"} if case == "stale" else {"session_code": code}
    }
    with pytest.raises(ValueError, match="会话不可用"):
        prepare_history(interface, code, "alice")
    if case in {"other_user", "conflict", "duplicate"}:
        api.retrieve_chat_session.assert_not_called()
    api.get_chat_session_contents.assert_not_called()


@pytest.mark.parametrize("case", ["later", "temporary", "legacy", "no_creator"])
def test_session_access_fallback_reuses_first_page_and_retains_temporary_flag(case):
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    code = "monitor-7-" + "c" * 32
    row = {"session_code": code, "created_by": "alice", "protocol_version": "v2"}
    detail = {"data": {"is_temporary": case == "temporary"}}
    api.retrieve_chat_session.return_value = detail
    if case == "later":
        api.list_chat_session.side_effect = [
            {"data": {"results": [{"session_code": "other"}], "count": 101}},
            {"data": {"results": [row], "count": 101}},
        ]
    elif case == "temporary":
        detail["data"]["username"] = "alice"
        api.list_chat_session.return_value = {"data": []}
    else:
        row.pop("protocol_version" if case == "legacy" else "created_by")
        api.list_chat_session.return_value = {"data": [row]}

    assert interface.retrieve_owned_chat_session(code, username="alice", access_only=True) == detail
    api.retrieve_chat_session.assert_called_once_with(
        path_params={"session_code": code}, headers={"X-BKAIDEV-USER": "alice"}
    )
    pages = [call.kwargs["params"]["page"] for call in api.list_chat_session.call_args_list]
    assert pages == ([1, 2] if case == "later" else [1])


def test_session_content_update_checks_the_owned_history():
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    api.retrieve_chat_session.return_value = {"result": True, "data": {"username": "alice"}}
    api.get_chat_session_contents.return_value = {"result": True, "data": [{"id": 17}]}
    params = {"session_code": "s1", "id": "17", "content": "Updated"}

    interface.update_chat_session_content(params, username="alice")

    api.get_chat_session_contents.assert_called_once_with(
        params={"session_code": "s1"}, headers={"X-BKAIDEV-USER": "alice"}
    )
    api.update_chat_session_content.assert_called_once_with(
        path_params={"id": "17"}, json=params, headers={"X-BKAIDEV-USER": "alice"}
    )

    api.update_chat_session_content.reset_mock()
    api.get_chat_session_contents.return_value = {"result": True, "data": []}
    with pytest.raises(NotFound):
        interface.update_chat_session_content(params, username="alice")
    api.update_chat_session_content.assert_not_called()


def test_session_content_update_accepts_a_message_on_a_later_history_page():
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    api.retrieve_chat_session.return_value = {"result": True, "data": {"username": "alice"}}
    api.get_chat_session_contents.side_effect = [
        {"result": True, "data": {"count": 2, "next": "?page=2", "results": [{"id": 17}]}},
        {"result": True, "data": {"count": 2, "next": None, "results": [{"id": 18}]}},
    ]
    params = {"session_code": "s1", "id": "18", "content": "Updated"}

    interface.update_chat_session_content(params, username="alice")

    api.get_chat_session_contents.assert_called_with(
        params={"session_code": "s1", "page": 2}, headers={"X-BKAIDEV-USER": "alice"}
    )
    api.update_chat_session_content.assert_called_once_with(
        path_params={"id": "18"}, json=params, headers={"X-BKAIDEV-USER": "alice"}
    )


def test_session_feedback_accepts_owned_messages_and_requires_a_matching_record():
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    api.retrieve_chat_session.return_value = {"result": True, "data": {"username": "alice"}}
    api.get_chat_session_contents.return_value = {"result": True, "data": [{"id": 17}, {"id": 18}]}
    params = {"session_code": "s1", "session_content_ids": ["17", 18], "rate": 1}

    interface.create_chat_session_feedback(params, username="alice")

    api.create_feedback.assert_called_once_with(json=params, headers={"X-BKAIDEV-USER": "alice"})
    api.create_feedback.reset_mock()
    api.get_chat_session_contents.return_value = {"result": True, "data": [{"id": 17}]}
    with pytest.raises(NotFound):
        interface.create_chat_session_feedback(params, username="alice")
    api.create_feedback.assert_not_called()


@pytest.mark.parametrize(
    ("method_name", "api_name", "params", "api_params"),
    [
        ("destroy_chat_session_content", "destroy_chat_session_content", "17", {"path_params": {"id": "17"}}),
        (
            "batch_delete_session_contents",
            "batch_delete_chat_session_content",
            {"ids": ["17"]},
            {"json": {"ids": ["17"]}},
        ),
        (
            "update_chat_session_content",
            "update_chat_session_content",
            {"id": "17", "content": "Updated"},
            {"path_params": {"id": "17"}, "json": {"id": "17", "content": "Updated"}},
        ),
    ],
)
def test_message_id_only_mutations_send_the_authenticated_actor(method_name, api_name, params, api_params):
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    mutation = getattr(interface, method_name)
    platform_mutation = getattr(interface.api_client.api, api_name)

    mutation(params, username="alice")
    platform_mutation.assert_called_once_with(**api_params, headers={"X-BKAIDEV-USER": "alice"})

    platform_mutation.reset_mock()
    with pytest.raises(NotFound):
        mutation(params, username="")
    platform_mutation.assert_not_called()


def test_session_update_preserves_old_host_call_and_rejects_empty_actor():
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    payload = {"session_name": "New name"}
    interface.update_chat_session("s1", payload)
    api.update_chat_session.assert_called_once_with(path_params={"session_code": "s1"}, json=payload)
    api.retrieve_chat_session.assert_not_called()
    api.update_chat_session.reset_mock()

    with pytest.raises(NotFound):
        interface.update_chat_session("s1", payload, username=None)
    api.update_chat_session.assert_not_called()


@pytest.mark.parametrize("failure", ["sdk", "save"])
def test_agui_sdk_or_save_error_reports_one_failure_and_no_completion(failure):
    reporter = Mock()
    tracker = StreamingMetricsTracker(reporter, "CreateChatCompletionResource", "agent", "alice")
    api = SimpleNamespace(create_chat_session_content=Mock(return_value={"result": False}))
    executor = HermesChatExecutor(None, "session-metrics", "agent", "alice", [], None)
    executor.on_error = tracker.on_streaming_error
    agent = Mock()
    agent.stream.return_value = iter(
        []
        if failure == "sdk"
        else [
            SimpleNamespace(type="text_delta", delta="正文"),
            SimpleNamespace(type="done", result=None),
        ]
    )
    history = AguiSessionHistory(api, "session-metrics", username="alice", turn_id="t1")
    run = ChatRun("session-metrics", "alice")

    def on_error(error):
        if not tracker.error_occurred:
            tracker.on_streaming_error(error)

    response = EnhancedStreamingResponseWrapper(
        stream_events("session-metrics", executor._stream(agent, None, [], "问题"), history, run, on_error), tracker
    ).as_streaming_response()
    assert b'"RUN_ERROR"' in b"".join(response.streaming_content)
    response.close()
    statuses = [call.kwargs["status"] for call in reporter.report_request.call_args_list]
    assert statuses.count("error") == 1
    assert "completed" not in statuses


def test_update_verified_session_contents_checks_once_and_reuses_snapshot():
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    api = interface.api_client.api
    api.retrieve_chat_session.return_value = {"result": True, "data": {"username": "alice"}}
    api.get_chat_session_contents.return_value = {"result": True, "data": [{"id": 17}, {"id": 18}]}
    api.update_chat_session_content.return_value = {"result": True, "data": {"id": 17}}

    updates = [{"id": 17, "content": "a"}, {"id": 18, "content": "b"}]
    # Without pre-verified records, checks ownership and history only once for the full batch.
    results = interface.update_verified_session_contents("s1", updates, username="alice")
    assert len(results) == 2
    assert api.retrieve_chat_session.call_count == 1
    assert api.get_chat_session_contents.call_count == 1
    assert api.update_chat_session_content.call_count == 2

    # With pre-verified records snapshot, skips redundant ownership and history reads completely.
    api.retrieve_chat_session.reset_mock()
    api.get_chat_session_contents.reset_mock()
    api.update_chat_session_content.reset_mock()
    interface.update_verified_session_contents(
        "s1", updates, username="alice", verified_records=[{"id": 17}, {"id": 18}]
    )
    api.retrieve_chat_session.assert_not_called()
    api.get_chat_session_contents.assert_not_called()
    assert api.update_chat_session_content.call_count == 2

    # Unknown ID is rejected before any PUT is issued.
    api.update_chat_session_content.reset_mock()
    with pytest.raises(NotFound):
        interface.update_verified_session_contents(
            "s1", [{"id": 99, "content": "x"}], username="alice", verified_records=[{"id": 17}]
        )
    api.update_chat_session_content.assert_not_called()

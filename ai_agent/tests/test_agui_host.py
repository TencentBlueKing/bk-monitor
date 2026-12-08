"""Exercise AG-UI integration with the installed host platform adapter."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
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

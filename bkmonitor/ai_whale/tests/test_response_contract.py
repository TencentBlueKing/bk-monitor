import json
from unittest.mock import Mock

import pytest
from django.http import StreamingHttpResponse
from django.urls import resolve
from rest_framework.test import APIRequestFactory, force_authenticate

from ai_whale.resources.resources import CreateChatCompletionResource, GetAgentInfoResource, RetrieveChatSessionResource
from bkmonitor.iam.drf import BusinessActionPermission
from bkmonitor.views.renderers import MonitorJSONRenderer


@pytest.fixture
def request_view(monkeypatch):
    monkeypatch.setattr(BusinessActionPermission, "has_permission", lambda *args: True)

    def dispatch(method, path, resource, output):
        monkeypatch.setattr(resource, "request", Mock(return_value=output))
        request = APIRequestFactory().generic(method, path)
        force_authenticate(request, user=Mock(is_authenticated=True))
        match = resolve(path, urlconf="ai_whale.urls")
        return match.func(request, **match.kwargs)

    return dispatch


@pytest.mark.parametrize(
    ("path", "resource", "output", "expected"),
    [
        ("/chat/agent/info/", GetAgentInfoResource, {}, {"data": {}}),
        (
            "/chat/session/",
            RetrieveChatSessionResource,
            {"results": [], "count": 0},
            {"data": [], "_meta": {"count": 0}},
        ),
    ],
)
def test_success_code(request_view, path, resource, output, expected):
    response = request_view("GET", path, resource, output)
    assert response.status_code == 200
    assert json.loads(response.render().content) == {"result": True, "code": "success", "message": "OK", **expected}


@pytest.mark.parametrize(("result", "code", "expected_code"), [(True, 200, "success"), (False, 42, 42)])
def test_preformatted_response(request_view, result, code, expected_code):
    envelope = {"result": result, "code": code, "message": "", "data": None}
    response = request_view("GET", "/chat/agent/info/", GetAgentInfoResource, envelope)
    assert json.loads(response.render().content) == {**envelope, "code": expected_code}
    assert envelope["code"] == code


@pytest.mark.parametrize("saved", [True, False])
def test_content_saved_header_tracks_persistence(request_view, saved):
    from ai_whale.resources.resources import UpdateChatSessionContentResource

    response = request_view(
        "PUT", "/chat/session_content/12/", UpdateChatSessionContentResource, {"result": saved, "data": None}
    )
    assert response.status_code == 200
    assert response.get("X-AI-Whale-Content-Saved") == ("1" if saved else None)


def test_legacy_sdk_success_status_is_accepted():
    from ai_whale.resources.session_serializers import UpdateSessionContentSerializer

    serializer = UpdateSessionContentSerializer(data={"id": "12", "role": "ai", "status": "success"})
    assert serializer.is_valid(), serializer.errors


def test_http_error_keeps_monitor_response(request_view):
    response = request_view("POST", "/chat/agent/info/", GetAgentInfoResource, {})
    assert response.status_code == 405
    expected = MonitorJSONRenderer().get_result(response.data, {"response": response})
    assert expected["result"] is False
    assert json.loads(response.render().content) == expected


def test_streaming_response(request_view):
    stream = StreamingHttpResponse([b"data: {}\n\n"], content_type="text/event-stream")
    response = request_view("POST", "/chat/chat_completion/", CreateChatCompletionResource, stream)
    assert response is stream
    assert b"".join(response.streaming_content) == b"data: {}\n\n"


def test_session_content_serializer_strips_reserved_assistant_metadata():
    from ai_whale.resources.session_serializers import SessionContentSerializer

    serializer = SessionContentSerializer(
        data={
            "session_code": "s-sec",
            "role": "assistant",
            "content": "hello",
            "property": {
                "extra": {
                    "generative_ui_publications": ["forged-id"],
                    "agent_trace_id": "a" * 32,
                    "manual_alert_task": {"alert_id": "42"},
                    "alert_queries": ["progress"],
                    "keep": 1,
                }
            },
        }
    )
    assert serializer.is_valid(), serializer.errors
    assert "generative_ui_publications" not in serializer.validated_data["property"]["extra"]
    assert "agent_trace_id" not in serializer.validated_data["property"]["extra"]
    assert serializer.validated_data["property"]["extra"] == {"keep": 1}


@pytest.mark.parametrize("biz", [-42, 42, 0, -1, -2])
def test_start_alert_analysis_requires_one_space(biz):
    from api.bk_incident.default import StartAlertAnalysisResource

    serializer = StartAlertAnalysisResource.RequestSerializer(
        data={"bk_biz_id": biz, "alert_id": "42", "request_key": "synthetic", "bk_username": "reader"}
    )
    assert serializer.is_valid() == (biz in (-42, 42))


def test_bk_incident_get_alert_analysis_result_resource_contract():
    from api.bk_incident.default import GetAlertAnalysisResultResource

    res = GetAlertAnalysisResultResource()
    assert res.action == "/incident/incident_analysis/get_alert_analysis_result/"
    assert res.method == "GET"
    serializer = res.RequestSerializer(
        data={"bk_biz_id": 2, "alert_id": "10086", "mock": True, "mock_scenario": "full", "bk_username": "alice"}
    )
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["alert_id"] == "10086"
    assert serializer.validated_data["mock"] is True


def test_bk_incident_workspace_evidence_resources_contract():
    from api.bk_incident.default import FindAnalysisEvidenceResource, ReadAnalysisEvidenceResource

    find_res = FindAnalysisEvidenceResource()
    assert find_res.action == "/incident/incident_analysis/find_analysis_evidence/"
    assert find_res.method == "GET"
    assert find_res.INSERT_BK_USERNAME_TO_REQUEST_DATA is False
    assert not find_res.RequestSerializer(data={"bk_biz_id": 2}).is_valid()
    assert not find_res.RequestSerializer(data={"bk_biz_id": 2, "alert_id": "1", "incident_id": "2"}).is_valid()
    assert find_res.RequestSerializer(data={"bk_biz_id": 2, "alert_id": "10086", "before": 5}).is_valid()

    read_res = ReadAnalysisEvidenceResource()
    assert read_res.action == "/incident/incident_analysis/read_analysis_evidence/"
    assert read_res.method == "GET"
    assert read_res.INSERT_BK_USERNAME_TO_REQUEST_DATA is False
    valid_read = read_res.RequestSerializer(
        data={
            "bk_biz_id": 2,
            "incident_id": "9",
            "workspace_id": "11111111-2222-5333-8444-555555555555",
            "record_id": "aaaaaaaa-bbbb-5ccc-8ddd-eeeeeeeeeeee",
            "record_version": 1,
        }
    )
    assert valid_read.is_valid(), valid_read.errors


def test_bk_incident_workspace_evidence_headers_and_space_guard(monkeypatch):
    from django.conf import settings
    from rest_framework.exceptions import PermissionDenied

    from api.bk_incident.default import FindAnalysisEvidenceResource

    monkeypatch.setattr(settings, "APP_CODE", "bk_monitorv3", raising=False)
    monkeypatch.setattr(settings, "SECRET_KEY", "synthetic-app-secret", raising=False)
    monkeypatch.setattr(settings, "BK_INCIDENT_APIGW_URL", "https://incident.example.test/prod/", raising=False)

    find_res = FindAnalysisEvidenceResource()
    get_mock = Mock()
    get_mock.return_value.raise_for_status = Mock()
    get_mock.return_value.json.return_value = {"result": True, "code": 0, "data": {"records": [], "next_before": None}}
    monkeypatch.setattr(find_res.session, "get", get_mock)

    out = find_res.request(
        {
            "bk_biz_id": 2,
            "alert_id": "170000000000000123",
            "bk_tenant_id": "system",
            "_user_auth": {"bk_ticket": "test-login-cred"},
        }
    )
    assert out == {"records": [], "next_before": None}
    call_kwargs = get_mock.call_args.kwargs
    assert call_kwargs["params"] == {"scope_type": "bkcc", "scope_value": "2", "alert_id": "170000000000000123"}
    assert "bk_username" not in call_kwargs["params"]
    assert "bk_tenant_id" not in call_kwargs["params"]
    assert call_kwargs["headers"]["X-Bk-Tenant-Id"] == "system"
    assert json.loads(call_kwargs["headers"]["x-bkapi-authorization"]) == {
        "bk_app_code": "bk_monitorv3",
        "bk_app_secret": "synthetic-app-secret",
        "bk_ticket": "test-login-cred",
    }

    monkeypatch.setattr("api.bk_incident.default.extract_gateway_user_auth", lambda *_a, **_kw: {})
    with pytest.raises(PermissionDenied):
        find_res.request({"bk_biz_id": 2, "alert_id": "42"})

    monkeypatch.setattr("api.bk_incident.default.bk_biz_id_to_scope_id", lambda _biz: "bcs_100")
    with pytest.raises(PermissionDenied):
        find_res.request({"bk_biz_id": -100, "alert_id": "42", "_user_auth": {"bk_ticket": "test-login-cred"}})


@pytest.mark.parametrize(
    ("options", "include"),
    [
        ({}, False),
        ({"include_incident_context": "false"}, False),
        ({"include_incident_context": True}, True),
        ({"include_incident_context": True, "analysis_id": "sample-task"}, False),
        ({"include_incident_context": True, "mock": True}, False),
    ],
)
def test_alert_analysis_forwards_incident_context_only_for_default_lookup(monkeypatch, options, include):
    from api.bk_incident.default import GetAlertAnalysisResultResource

    resource = GetAlertAnalysisResultResource()
    get = Mock()
    get.return_value.json.return_value = {"code": 0, "data": {}}
    monkeypatch.setattr(resource.session, "get", get)
    monkeypatch.setattr(resource, "get_headers", lambda: {})
    resource.request(bk_biz_id=7, alert_id="42", bk_username="reader", **options)

    params = get.call_args.kwargs["params"]
    assert (params["scope_type"], params["scope_value"], params["alert_id"], params["bk_username"]) == (
        "bkcc",
        "7",
        "42",
        "reader",
    )
    assert params.get("analysis_id") == options.get("analysis_id")
    assert params["mock"] == options.get("mock", False)
    if include:
        assert params["include_incident_context"] is True
    else:
        assert "include_incident_context" not in params


def test_prompt_suggestion_http_route(request_view):
    from ai_whale.resources.resources import CreatePromptSuggestionsResource

    res = request_view(
        "POST", "/chat/prompt_suggestion/", CreatePromptSuggestionsResource, {"suggestions": ["查看错误率"]}
    )
    assert res.status_code == 200
    assert json.loads(res.render().content)["data"] == {"suggestions": ["查看错误率"]}


def test_prompt_suggestions_check_ownership_before_access(monkeypatch, settings):
    from rest_framework.exceptions import NotFound

    from ai_agent.services import prompt_suggestions
    from ai_whale.resources import resources

    settings.AI_AGENT_BACKEND = "hermes"
    settings.AI_AGENT_STREAM_PROTOCOL = "agui"
    monkeypatch.setattr(resources, "get_request_username", lambda: "sample-user")
    require_owner = Mock(side_effect=NotFound())
    generate = Mock()
    monkeypatch.setattr(resources.aidev_interface, "retrieve_owned_chat_session", require_owner)
    monkeypatch.setattr(prompt_suggestions, "suggest_for_session", generate)

    with pytest.raises(NotFound):
        resources.CreatePromptSuggestionsResource().perform_request({"session_code": "sample-session"})

    require_owner.assert_called_once_with("sample-session", username="sample-user", access_only=True)
    generate.assert_not_called()


def test_prompt_suggestions_use_current_business(monkeypatch, settings):
    from ai_agent.services import prompt_suggestions
    from ai_whale.resources import resources

    settings.AI_AGENT_BACKEND = "hermes"
    settings.AI_AGENT_STREAM_PROTOCOL = "agui"
    monkeypatch.setattr(resources, "get_request_username", lambda: "sample-user")
    monkeypatch.setattr(resources, "get_local_request", lambda: Mock(biz_id=-7))
    monkeypatch.setattr(resources, "get_agent_code_by_scenario_route", lambda: "agent")
    monkeypatch.setattr(resources.aidev_interface, "retrieve_owned_chat_session", Mock())
    generate = Mock(return_value=[])
    monkeypatch.setattr(prompt_suggestions, "suggest_for_session", generate)
    resources.CreatePromptSuggestionsResource().perform_request({"session_code": "sample-session"})
    generate.assert_called_once_with(
        resources.aidev_interface,
        session_code="sample-session",
        username="sample-user",
        agent_code="agent",
        bk_biz_id=-7,
    )


def test_manual_request_rebuild_keeps_signed_origin_with_receipt_only(monkeypatch, settings):
    from types import SimpleNamespace

    from ai_agent.services import observability_tools
    from ai_whale.resources import resources

    settings.AI_AGENT_STREAM_PROTOCOL = "agui"
    monkeypatch.setattr(resources, "get_request_username", lambda: "user")
    monkeypatch.setattr(resources, "get_local_request", lambda: Mock(biz_id=7))
    monkeypatch.setattr(
        observability_tools, "capture_user_context", lambda: SimpleNamespace(username="user", tenant_id="tenant")
    )
    monkeypatch.setattr(resources.aidev_interface, "retrieve_owned_chat_session", Mock())
    create = Mock(return_value={"result": True, "data": {"id": "saved"}})
    monkeypatch.setattr(resources.aidev_interface, "create_chat_session_content", create)

    def submit(message):
        saved = resources.CreateChatSessionContentResource().perform_request(message)
        # 写入和生成共用会话锁。只有已保存的轮次能接管，结束后才允许下一次写入。
        params = create.call_args.kwargs["params"]
        run = resources.ChatRun("session", "user", user_message={**params, "id": saved["id"]})
        run.close()
        return saved

    record = {
        "role": "user",
        "session_code": "session",
        "content": "重新分析告警 42",
        "property": {"builtin_property": {"message_id": "one"}, "extra": {"context": []}},
    }
    first = submit(record)
    assert first["id"] == "saved"
    extra = first["property"]["extra"]
    assert extra["context"] == [] and extra["manual_alert_origin"]
    assert "request_key" not in str(first)
    second = submit({**record, "property": {"builtin_property": {"message_id": "two"}, "extra": extra}})
    assert second["property"]["turn_id"] != first["property"]["turn_id"]
    assert second["property"]["extra"] == extra
    assert create.call_args.kwargs["params"]["property"]["extra"] == extra
    assert submit({**record, "content": "分析告警 42"}) == {"id": "saved"}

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
    assert call_kwargs["verify"] is True
    assert call_kwargs["params"] == {"scope_type": "bkcc", "scope_value": "2", "alert_id": "170000000000000123"}
    assert "bk_username" not in call_kwargs["params"]
    assert "bk_tenant_id" not in call_kwargs["params"]
    assert call_kwargs["headers"]["X-Bk-Tenant-Id"] == "system"
    assert json.loads(call_kwargs["headers"]["x-bkapi-authorization"]) == {
        "bk_app_code": "bk_monitorv3",
        "bk_app_secret": "synthetic-app-secret",
        "bk_ticket": "test-login-cred",
    }

    from core.errors.api import BKAPIError

    monkeypatch.setattr(settings, "BKFARA_CA_BUNDLE", "/nonexistent/ca.pem", raising=False)
    with pytest.raises(BKAPIError):
        find_res.request({"bk_biz_id": 2, "alert_id": "42", "_user_auth": {"bk_ticket": "test-login-cred"}})
    monkeypatch.setattr(settings, "BKFARA_CA_BUNDLE", "", raising=False)

    monkeypatch.setattr("api.bk_incident.default.extract_gateway_user_auth", lambda *_a, **_kw: {})
    with pytest.raises(PermissionDenied):
        find_res.request({"bk_biz_id": 2, "alert_id": "42"})

    monkeypatch.setattr("api.bk_incident.default.bk_biz_id_to_scope_id", lambda _biz: "bcs_100")
    with pytest.raises(PermissionDenied):
        find_res.request({"bk_biz_id": -100, "alert_id": "42", "_user_auth": {"bk_ticket": "test-login-cred"}})


def test_workspace_evidence_agui_history_replay_and_revocation(monkeypatch):
    from types import SimpleNamespace

    from django.conf import settings

    from ai_agent.services import agui_api, observability_tools, workspace_evidence as ws
    from ai_agent.services.agui import public_tool_call
    from ai_agent.services.agui_history import AguiSessionHistory
    from ai_agent.tests.test_generative_ui import _fake_api
    from ai_whale.mcp import projection, sessions
    from ai_whale.mcp.identity import WhaleActor

    ws_id = "11111111-2222-5333-8444-555555555555"
    rec_id = "aaaaaaaa-bbbb-5ccc-8ddd-eeeeeeeeeeee"
    session_code = "monitor-7-" + "a" * 32
    user_obj = SimpleNamespace(username="user-a", tenant_id="system", is_authenticated=True, is_superuser=False)
    actor = WhaleActor(username="user-a", tenant_id="system", user=user_obj)
    browser_ctx = observability_tools.CapturedUserContext(
        user=user_obj,
        username="user-a",
        tenant_id="system",
        gateway_user_auth={"bk_ticket": "test-login-cred"},
    )
    monkeypatch.setattr(settings, "AI_AGENT_STREAM_PROTOCOL", "agui", raising=False)
    monkeypatch.setattr(observability_tools, "capture_user_context", lambda **_kw: browser_ctx)
    monkeypatch.setattr(sessions, "authorize_business_id", lambda _actor, biz: {"bk_biz_id": biz})
    monkeypatch.setattr(sessions, "authorize_incident_view", lambda _actor, biz: {"bk_biz_id": biz})
    monkeypatch.setattr(
        sessions,
        "authorize_observability_tool",
        lambda _actor, _biz, tool_name, **_kw: (_ for _ in ()).throw(KeyError(tool_name))
        if tool_name != "get_alert_info"
        else True,
    )

    live_state = {"revoked": False}

    def fake_read_resource(_ctx, *, biz_id, workspace_id, record_id, record_version, alert_id="", incident_id=""):
        assert biz_id == 7
        if live_state["revoked"]:
            raise RuntimeError("not_found")
        return {
            "workspace_id": workspace_id,
            "record_id": record_id,
            "record_version": record_version,
            "kind": "finding",
            "summary": "共享排查结论",
            "publication": "final",
            "reference_only": True,
            "links_complete": True,
        }

    monkeypatch.setattr(ws, "_call_read_resource", fake_read_resource)

    def _persist_turn(records: list, turn_id: str, question: str, call_ns: SimpleNamespace, answer: str):
        records.append({"id": len(records) + 1, "role": "user", "content": question, "property": {"turn_id": turn_id}})
        hist = AguiSessionHistory(_fake_api(records), session_code, username="user-a", turn_id=turn_id)
        pub = public_tool_call(call_ns, "end")
        hist.record(
            {
                "type": "TOOL_CALL_START",
                "toolCallId": pub["id"],
                "toolCallName": pub["name"],
                "description": pub["display_name"],
            }
        )
        hist.record({"type": "TOOL_CALL_ARGS", "toolCallId": pub["id"], "delta": pub["arguments"]})
        hist.record(
            {
                "type": "TOOL_CALL_RESULT",
                "toolCallId": pub["id"],
                "content": pub["result"],
                "isError": pub["is_error"],
                "duration": 12,
            }
        )
        msg_id = f"{turn_id}:ans"
        hist.record({"type": "TEXT_MESSAGE_START", "messageId": msg_id})
        hist.record({"type": "TEXT_MESSAGE_CONTENT", "messageId": msg_id, "delta": answer})
        hist.finish()

    # 1) Turn 1: slow-path publish_alert_diagnosis prefetch hits Workspace record (no cards published)
    # 2) Turn 2: explicit find_analysis_evidence + read_analysis_evidence
    rows: list[dict] = []
    _persist_turn(
        rows,
        "turn-1",
        "分析告警 42",
        SimpleNamespace(
            id="c1",
            name="publish_alert_diagnosis",
            arguments={"alert_id": "42"},
            result=json.dumps(
                {
                    "isError": True,
                    "error": "analysis_task_missing",
                    "workspace_checked": True,
                    "workspace_evidence": {
                        "status": "ok",
                        "subject": {"type": "alert", "alert_id": "42"},
                        "records": [
                            {
                                "workspace_id": ws_id,
                                "record_id": rec_id,
                                "record_version": 1,
                                "summary": "预检命中的共享判断",
                            }
                        ],
                    },
                },
                ensure_ascii=False,
            ),
        ),
        "根据预检线索回答第一轮",
    )
    _persist_turn(
        rows,
        "turn-2",
        "继续查看共享证据详情",
        SimpleNamespace(
            id="c2",
            name="read_analysis_evidence",
            arguments={"workspace_id": ws_id, "record_id": rec_id, "record_version": 1, "alert_id": "42"},
            result=json.dumps(
                {
                    "status": "ok",
                    "subject": {"type": "alert", "alert_id": "42"},
                    "record": {
                        "workspace_id": ws_id,
                        "record_id": rec_id,
                        "record_version": 1,
                        "summary": "显式读取的共享证据",
                    },
                },
                ensure_ascii=False,
            ),
        ),
        "显式读取后的第二轮回答",
    )
    _persist_turn(
        rows,
        "turn-2b",
        "查看关联故障 9 的共享线索",
        SimpleNamespace(
            id="c3",
            name="find_analysis_evidence",
            arguments={"incident_id": "9"},
            result=json.dumps(
                {
                    "status": "ok",
                    "subject": {"type": "incident", "incident_id": "9"},
                    "records": [
                        {
                            "workspace_id": ws_id,
                            "record_id": rec_id,
                            "record_version": 1,
                            "summary": "故障级关联判断",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
        ),
        "关联故障线索回答",
    )

    session_meta = {"data": {"session_code": session_code, "bk_biz_id": 7, "bk_tenant_id": "system"}}

    # While Workspace record is live -> BOTH turns pass Web frontend_history and next-turn model history
    web_ok = agui_api.frontend_history(
        {"result": True, "data": rows},
        session_code=session_code,
        username="user-a",
        bk_biz_id=7,
        session=session_meta,
    )
    assert "根据预检线索回答第一轮" in str(web_ok)
    assert "显式读取后的第二轮回答" in str(web_ok)
    assert "关联故障线索回答" in str(web_ok)

    rows_with_followup = [*rows, {"id": 99, "role": "user", "content": "第三轮追问", "property": {"turn_id": "turn-3"}}]
    filter_fn, _ = sessions.web_history_access(session_code, "user-a", 7)
    accepted_ok = filter_fn(session_meta, rows_with_followup).records
    assert "根据预检线索回答第一轮" in str(accepted_ok)
    assert "显式读取后的第二轮回答" in str(accepted_ok)
    assert "关联故障线索回答" in str(accepted_ok)

    # Once Workspace record is revoked (404) -> ALL THREE turns are hidden even though user still has Monitor IAM!
    live_state["revoked"] = True
    web_revoked = agui_api.frontend_history(
        {"result": True, "data": rows},
        session_code=session_code,
        username="user-a",
        bk_biz_id=7,
        session=session_meta,
    )
    assert "根据预检线索回答第一轮" not in str(web_revoked)
    assert "显式读取后的第二轮回答" not in str(web_revoked)
    assert "关联故障线索回答" not in str(web_revoked)

    accepted_revoked = filter_fn(session_meta, rows_with_followup).records
    assert accepted_revoked == [rows_with_followup[-1]]
    assert "根据预检线索回答第一轮" not in str(accepted_revoked)
    assert "显式读取后的第二轮回答" not in str(accepted_revoked)

    # Without gateway_user_auth (e.g. MCP personal token), replay also fails closed even when record is unrevoked
    live_state["revoked"] = False
    mcp_ctx = observability_tools.CapturedUserContext(
        user=user_obj,
        username="user-a",
        tenant_id="system",
        gateway_user_auth=None,
    )
    monkeypatch.setattr(observability_tools, "capture_user_context", lambda **_kw: mcp_ctx)
    mcp_turns, _ = projection.project_session_turns(
        rows,
        tenant_id="system",
        username="user-a",
        session_code=session_code,
        bk_biz_id=7,
        turn_access_checker=sessions._turn_access_checker(actor, 7),
    )
    assert "根据预检线索回答第一轮" not in str(mcp_turns)
    assert "显式读取后的第二轮回答" not in str(mcp_turns)


def test_workspace_revocation_blocks_cached_suggestions_session_share_and_truncated_receipts(monkeypatch):
    from types import SimpleNamespace

    from django.conf import settings
    from django.core.cache import cache

    from ai_agent.services import (
        agui_api,
        observability_tools,
        prompt_suggestions,
        tool_presentation,
        whale_capabilities,
        workspace_evidence as ws,
    )
    from ai_agent.services.agui import public_tool_call
    from ai_agent.services.agui_history import UNVERIFIED_EVIDENCE_KEY, AguiSessionHistory
    from ai_agent.tests.test_generative_ui import _fake_api
    from ai_whale.mcp import sessions

    cache.clear()
    ws_id = "11111111-2222-5333-8444-555555555555"
    rec_id = "aaaaaaaa-bbbb-5ccc-8ddd-eeeeeeeeeeee"
    session_code = "monitor-7-" + "b" * 32
    user_obj = SimpleNamespace(username="user-a", tenant_id="system", is_authenticated=True, is_superuser=False)
    browser_ctx = observability_tools.CapturedUserContext(
        user=user_obj,
        username="user-a",
        tenant_id="system",
        gateway_user_auth={"bk_ticket": "test-login-cred"},
    )
    monkeypatch.setattr(settings, "AI_AGENT_STREAM_PROTOCOL", "agui", raising=False)
    monkeypatch.setattr(observability_tools, "capture_user_context", lambda **_kw: browser_ctx)
    monkeypatch.setattr(sessions, "authorize_business_id", lambda _actor, biz: {"bk_biz_id": biz})
    monkeypatch.setattr(sessions, "authorize_observability_tool", lambda *_a, **_kw: True)

    live_state = {"revoked": False}

    def fake_read_resource(_ctx, *, biz_id, workspace_id, record_id, record_version, alert_id="", incident_id=""):
        if live_state["revoked"]:
            raise RuntimeError("not_found")
        return {
            "workspace_id": workspace_id,
            "record_id": record_id,
            "record_version": record_version,
            "kind": "finding",
            "summary": "共享排查判断",
            "publication": "final",
            "reference_only": True,
            "links_complete": True,
        }

    monkeypatch.setattr(ws, "_call_read_resource", fake_read_resource)

    # 1) Long >16,000-char hint in slow-path publish_alert_diagnosis prefetch preserves valid JSON & RecordRef scopes
    rows: list[dict] = [
        {"id": 10, "role": "user", "content": "深入排查告警 42 关联线索", "property": {"turn_id": "t-long"}}
    ]
    hist = AguiSessionHistory(_fake_api(rows), session_code, username="user-a", turn_id="t-long")
    long_diag_call = SimpleNamespace(
        id="c-long",
        name="publish_alert_diagnosis",
        arguments={"alert_id": "42"},
        result=json.dumps(
            {
                "isError": True,
                "error": "analysis_task_missing",
                "hint": "超长提示" * 5000,
                "alert_summary": {"detail": "超长告警摘要" * 4000},
                "workspace_checked": True,
                "workspace_evidence": {
                    "status": "ok",
                    "subject": {"type": "alert", "alert_id": "42"},
                    "records": [
                        {
                            "workspace_id": ws_id,
                            "record_id": rec_id,
                            "record_version": 1,
                            "summary": "预检命中的共享判断",
                        }
                    ],
                },
            },
            ensure_ascii=False,
        ),
    )
    pub = public_tool_call(long_diag_call, "end")
    assert len(pub["result"]) <= tool_presentation.TOOL_RESULT_DISPLAY_LIMIT
    assert json.loads(pub["result"])["workspace_evidence"]["refs"][0]["record_id"] == rec_id
    hist.record({"type": "TOOL_CALL_START", "toolCallId": pub["id"], "toolCallName": pub["name"]})
    hist.record({"type": "TOOL_CALL_ARGS", "toolCallId": pub["id"], "delta": pub["arguments"]})
    hist.record(
        {
            "type": "TOOL_CALL_RESULT",
            "toolCallId": pub["id"],
            "content": pub["result"],
            "isError": pub["is_error"],
            "duration": 8,
            "_workspace_receipt": pub.get("_workspace_receipt"),
        }
    )
    hist.record({"type": "TEXT_MESSAGE_START", "messageId": "t-long:ans"})
    hist.record({"type": "TEXT_MESSAGE_CONTENT", "messageId": "t-long:ans", "delta": "自由追问引用了共享判断"})
    hist.finish()
    ans_id = rows[-1]["id"]

    session_meta = {"result": True, "data": {"session_code": session_code, "bk_biz_id": 7, "bk_tenant_id": "system"}}
    fake_iface = SimpleNamespace(
        retrieve_owned_chat_session=lambda code, username, **_kw: session_meta,
        iter_chat_session_contents=lambda *_a, **_kw: iter(rows),
        api_client=SimpleNamespace(api=SimpleNamespace()),
    )

    # 2) Suggestions: succeeds & caches while live; returns [] (ignoring cache!) once Workspace record is revoked
    monkeypatch.setattr(prompt_suggestions, "_call_model", lambda *_a: '["查看关联服务慢请求分布？"]')
    monkeypatch.setattr(prompt_suggestions, "run_sync_with_timeout", lambda fn, **_kw: (False, fn()))
    assert prompt_suggestions.suggest_for_session(
        fake_iface, session_code=session_code, username="user-a", agent_code="agent", bk_biz_id=7
    ) == ["查看关联服务慢请求分布？"]

    class _SharePermErr(Exception):
        pass

    def _fake_create_share(_api_client, *, session_code, content_ids, username, authorize_owner, **_kw):
        authorize_owner(session_code, list(content_ids), username)
        return {"share_token": "tok-ok"}

    monkeypatch.setitem(
        __import__("sys").modules,
        "hermes_core.whale",
        SimpleNamespace(
            WhaleSharePermissionError=_SharePermErr,
            create_session_share=_fake_create_share,
            build_attachment_scope_key=lambda **_kw: "scope-key",
        ),
    )
    monkeypatch.setattr(whale_capabilities, "current_request_tenant_id", lambda: "system")
    monkeypatch.setattr(whale_capabilities, "current_request_ticket", lambda: "test-login-cred")
    monkeypatch.setattr(whale_capabilities, "get_share_snapshot_store", lambda: SimpleNamespace())
    monkeypatch.setattr(whale_capabilities, "get_attachment_store", lambda: SimpleNamespace())

    assert (
        whale_capabilities.create_monitor_session_share(
            fake_iface, session_code=session_code, content_ids=[10, ans_id], username="user-a"
        )["share_token"]
        == "tok-ok"
    )

    # Revoke Workspace record -> cached suggestions & share creation (even with only user content_id) both fail closed!
    live_state["revoked"] = True
    assert (
        prompt_suggestions.suggest_for_session(
            fake_iface, session_code=session_code, username="user-a", agent_code="agent", bk_biz_id=7
        )
        == []
    )
    for bad_ids in ([10, ans_id], [ans_id], [10]):
        with pytest.raises(_SharePermErr):
            whale_capabilities.create_monitor_session_share(
                fake_iface, session_code=session_code, content_ids=bad_ids, username="user-a"
            )

    # 3) Pathological >16,000-char ref list or mid-JSON truncated string fails closed even when live_state is unrevoked
    live_state["revoked"] = False
    huge_refs = [
        {"workspace_id": ws_id, "record_id": rec_id, "record_version": idx, "summary": "s"} for idx in range(1, 260)
    ]
    huge_str, _ = tool_presentation.format_public_tool_result(
        "publish_alert_diagnosis",
        {
            "isError": True,
            "error": "analysis_task_missing",
            "workspace_checked": True,
            "workspace_evidence": {
                "status": "ok",
                "subject": {"type": "alert", "alert_id": "42"},
                "records": huge_refs,
            },
        },
    )
    assert json.loads(huge_str)["workspace_evidence"]["truncated_refs"] is True

    trunc_rows: list[dict] = [{"id": 20, "role": "user", "content": "分析告警 42", "property": {"turn_id": "t-trunc"}}]
    trunc_hist = AguiSessionHistory(_fake_api(trunc_rows), session_code, username="user-a", turn_id="t-trunc")
    trunc_hist.record({"type": "TOOL_CALL_START", "toolCallId": "ct", "toolCallName": "publish_alert_diagnosis"})
    trunc_hist.record({"type": "TOOL_CALL_ARGS", "toolCallId": "ct", "delta": '{"alert_id": "42"}'})
    trunc_hist.record(
        {"type": "TOOL_CALL_RESULT", "toolCallId": "ct", "content": huge_str, "isError": True, "duration": 5}
    )
    trunc_hist.record({"type": "TEXT_MESSAGE_START", "messageId": "t-trunc:ans"})
    trunc_hist.record({"type": "TEXT_MESSAGE_CONTENT", "messageId": "t-trunc:ans", "delta": "引用超长截断回执的回答"})
    trunc_hist.finish()
    assert trunc_rows[-1]["property"]["extra"].get(UNVERIFIED_EVIDENCE_KEY) is True

    web_trunc = agui_api.frontend_history(
        {"result": True, "data": trunc_rows},
        session_code=session_code,
        username="user-a",
        bk_biz_id=7,
        session=session_meta,
    )
    assert "引用超长截断回执的回答" not in str(web_trunc)
    assert (
        prompt_suggestions.suggest_for_session(
            fake_iface_trunc := SimpleNamespace(
                retrieve_owned_chat_session=lambda code, username, **_kw: session_meta,
                iter_chat_session_contents=lambda *_a, **_kw: iter(trunc_rows),
                api_client=SimpleNamespace(api=SimpleNamespace()),
            ),
            session_code=session_code,
            username="user-a",
            agent_code="agent",
            bk_biz_id=7,
        )
        == []
    )
    with pytest.raises(_SharePermErr):
        whale_capabilities.create_monitor_session_share(
            fake_iface_trunc, session_code=session_code, content_ids=[trunc_rows[-1]["id"]], username="user-a"
        )

    # 4) Multi-tenant >10-digit alert_id missing bk_tenant_id fails closed cleanly without tuple unpack TypeError
    from bkmonitor.documents import AlertDocument

    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", True)
    long_alert_id = "170000000042"
    monkeypatch.setattr(
        AlertDocument,
        "mget",
        lambda ids, fields=None: [
            SimpleNamespace(id=long_alert_id, bk_tenant_id=None, event=SimpleNamespace(bk_biz_id=7))
        ],
    )
    mt_rows: list[dict] = [
        {"id": 30, "role": "user", "content": "查询线索", "property": {"turn_id": "t-mt"}},
    ]
    mt_hist = AguiSessionHistory(_fake_api(mt_rows), session_code, username="user-a", turn_id="t-mt")
    mt_pub = public_tool_call(
        SimpleNamespace(
            id="c-mt",
            name="find_analysis_evidence",
            arguments={"alert_id": long_alert_id},
            result=json.dumps(
                {
                    "status": "ok",
                    "subject": {"type": "alert", "alert_id": long_alert_id},
                    "workspace_ids": [ws_id],
                    "record_count": 1,
                    "records": [{"workspace_id": ws_id, "record_id": rec_id, "record_version": 1, "summary": "线索"}],
                },
                ensure_ascii=False,
            ),
        ),
        "end",
    )
    mt_hist.record({"type": "TOOL_CALL_START", "toolCallId": mt_pub["id"], "toolCallName": mt_pub["name"]})
    mt_hist.record({"type": "TOOL_CALL_ARGS", "toolCallId": mt_pub["id"], "delta": mt_pub["arguments"]})
    mt_hist.record(
        {
            "type": "TOOL_CALL_RESULT",
            "toolCallId": mt_pub["id"],
            "content": mt_pub["result"],
            "isError": False,
            "duration": 4,
        }
    )
    mt_hist.record({"type": "TEXT_MESSAGE_START", "messageId": "t-mt:ans"})
    mt_hist.record({"type": "TEXT_MESSAGE_CONTENT", "messageId": "t-mt:ans", "delta": "缺租户文档的回答"})
    mt_hist.finish()
    web_mt = agui_api.frontend_history(
        {"result": True, "data": mt_rows},
        session_code=session_code,
        username="user-a",
        bk_biz_id=7,
        session=session_meta,
    )
    assert "缺租户文档的回答" not in str(web_mt)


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


def test_whale_get_alert_evidence_merges_workspace_clues_when_diagnosis_missing_and_user_auth_verified(monkeypatch):
    from types import SimpleNamespace

    from ai_agent.services import workspace_evidence as ws
    from ai_whale.mcp import alert_evidence
    from ai_whale.mcp.identity import WhaleActor

    actor = WhaleActor(
        username="synth_user",
        tenant_id="system",
        user=SimpleNamespace(username="synth_user", tenant_id="system", is_authenticated=True),
    )
    fake_doc = SimpleNamespace(
        id="99001",
        bk_tenant_id="system",
        alert_name="合成延迟告警",
        severity=2,
        status="ABNORMAL",
        is_ack=False,
        is_handled=False,
        is_shielded=False,
        strategy_id=101,
        begin_time=1730000000,
        create_time=1730000000,
        first_anomaly_time=1730000000,
        end_time=0,
        latest_time=1730000300,
        update_time=1730000300,
        ack_duration=0,
        extra_info={},
        event=SimpleNamespace(bk_biz_id=2, category="apm", target_type="service", target="synth-svc"),
    )

    class _FakeObsSession:
        def __init__(self, **_kw):
            pass

        def execute_tool(self, payload):
            name = payload.get("tool_name")
            if name == "get_alert_info":
                return {
                    "data": {
                        "id": "99001",
                        "bk_biz_id": 2,
                        "status": "ABNORMAL",
                        "begin_time": 1730000000,
                        "first_anomaly_time": 1730000000,
                        "create_time": 1730000000,
                        "latest_time": 1730000300,
                        "end_time": 0,
                    }
                }
            if name == "get_strategy_snapshot":
                return {
                    "data": {
                        "id": 101,
                        "name": "合成延迟策略",
                        "items": [{"name": "p99", "query_configs": [{"metric_field": "duration"}]}],
                    }
                }
            return {"data": {}}

    verified_mcp_req = SimpleNamespace(
        user=actor.user,
        META={
            "HTTP_X_BKAPI_FROM": "apigw",
            "HTTP_AUTHORIZATION": "Bearer synth-personal-oauth",
        },
        jwt=SimpleNamespace(is_valid=True, user={"verified": True, "username": "synth_user"}),
    )
    monkeypatch.setattr("bkmonitor.utils.request.get_request", lambda **_kw: verified_mcp_req)

    ws_calls = []

    def _fake_find(ctx, *, biz_id, alert_id="", incident_id="", before=None, timeout_sec=None):
        ws_calls.append((ctx.username, ctx.gateway_user_auth, biz_id, alert_id))
        return {
            "records": [
                {
                    "workspace_id": "11111111-2222-5333-8444-555555555555",
                    "record_id": "aaaaaaaa-bbbb-5ccc-8ddd-eeeeeeeeeeee",
                    "record_version": 2,
                    "kind": "finding",
                    "summary": "关联服务 ${APMService:synth-svc} 下游超时?workspace_version_id=7",
                    "publication": "final",
                    "reference_only": True,
                    "links_complete": True,
                }
            ],
            "next_before": None,
        }

    monkeypatch.setattr(ws, "_call_find_resource", _fake_find)

    # 1) Missing preset diagnosis + verified gateway user auth -> merges sanitized workspace_evidence
    ev_missing = alert_evidence.get_alert_evidence(
        actor,
        alert_id="99001",
        include_metric=False,
        include_instances=False,
        include_traces=False,
        include_logs=False,
        alert_lookup_fn=lambda *_a: (fake_doc, 2),
        session_factory=lambda *_a: _FakeObsSession(),
        diagnosis_fn=lambda **_kw: {"status": "analysis_task_missing"},
    )
    assert ev_missing["status"] == "ok"
    assert ev_missing["partial"] is False
    assert ev_missing["diagnosis"]["status"] == "not_found"
    assert ev_missing["diagnosis"]["workspace_checked"] is True
    ws_pack = ev_missing["diagnosis"]["workspace_evidence"]
    assert ws_pack["status"] == "ok"
    assert ws_pack["records"][0]["clue_only"] is True
    assert "synth-svc" in ws_pack["records"][0]["summary"]
    assert "${APMService:" not in ws_pack["records"][0]["summary"]
    assert "workspace_version_id" not in ws_pack["records"][0]["summary"]
    assert ws_calls == [("synth_user", {"access_token": "synth-personal-oauth"}, 2, "99001")]

    # 2) Ready preset diagnosis -> skips Workspace call (fast-path zero overhead)
    ws_calls.clear()
    ev_ready = alert_evidence.get_alert_evidence(
        actor,
        alert_id="99001",
        include_metric=False,
        include_instances=False,
        include_traces=False,
        include_logs=False,
        alert_lookup_fn=lambda *_a: (fake_doc, 2),
        session_factory=lambda *_a: _FakeObsSession(),
        diagnosis_fn=lambda **_kw: {
            "status": "ready",
            "summary": "合成现成结论",
            "cards": [{"card_type": "report"}],
        },
    )
    assert ev_ready["diagnosis"]["status"] == "available"
    assert "workspace_evidence" not in ev_ready["diagnosis"]
    assert ws_calls == []

    # 3) Missing verifiable user auth -> skips Workspace call cleanly without error
    monkeypatch.setattr(
        "bkmonitor.utils.request.get_request",
        lambda **_kw: SimpleNamespace(user=actor.user, META={}),
    )
    ev_no_auth = alert_evidence.get_alert_evidence(
        actor,
        alert_id="99001",
        include_metric=False,
        include_instances=False,
        include_traces=False,
        include_logs=False,
        alert_lookup_fn=lambda *_a: (fake_doc, 2),
        session_factory=lambda *_a: _FakeObsSession(),
        diagnosis_fn=lambda **_kw: {"status": "analysis_task_missing"},
    )
    assert ev_no_auth["status"] == "ok"
    assert "workspace_evidence" not in ev_no_auth["diagnosis"]
    assert ws_calls == []

    # 4) Exhausted overall evidence budget (remaining <= 0.2s) -> skips Workspace prefetch without extra 1.0s call
    monkeypatch.setattr("bkmonitor.utils.request.get_request", lambda **_kw: verified_mcp_req)
    clock_ticks = iter([100.0, 100.5, 115.0, 115.0, 115.0])
    monkeypatch.setattr(alert_evidence.time, "monotonic", lambda: next(clock_ticks, 115.0))
    ev_expired = alert_evidence.get_alert_evidence(
        actor,
        alert_id="99001",
        include_metric=False,
        include_instances=False,
        include_traces=False,
        include_logs=False,
        alert_lookup_fn=lambda *_a: (fake_doc, 2),
        session_factory=lambda *_a: _FakeObsSession(),
        diagnosis_fn=lambda **_kw: {"status": "analysis_task_missing"},
    )
    assert "workspace_evidence" not in ev_expired["diagnosis"]
    assert ws_calls == []


def test_no_card_diagnosis_fallthrough_with_same_turn_metric_card_survives_history_replay_and_rechecks_alert_iam(
    monkeypatch,
):
    from types import SimpleNamespace

    from ai_agent.services import agui_api, observability_tools as obs
    from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, GenerativeUIPublicationStore
    from ai_whale.mcp import sessions
    from ai_whale.mcp.identity import WhaleActor
    from rest_framework.exceptions import PermissionDenied

    session_code = "monitor-2-" + "c" * 32
    actor = WhaleActor(
        username="synth_user",
        tenant_id="system",
        user=SimpleNamespace(username="synth_user", tenant_id="system", is_authenticated=True),
    )
    user_ctx = obs.CapturedUserContext(
        user=actor.user,
        username="synth_user",
        tenant_id="system",
        gateway_user_auth={"bk_ticket": "test-login-cred"},
    )
    monkeypatch.setattr(obs, "capture_user_context", lambda **_kw: user_ctx)

    metric_artifact = {
        "publication_id": "pub-metric-1",
        "turn_id": "turn-1",
        "assistant_message_id": "msg-ans-1",
        "sequence": 0,
        "contract_version": "0.1.4",
        "card_type": "metric_series",
        "component": "metric_series",
        "block_id": "blk-m1",
        "title": "CPU 使用率趋势",
        "spec": {"root": "card", "elements": {}},
        "fallback_text": "CPU 峰值 92%",
        "source_alert_id": "",
        "query_context": {"bk_biz_id": 2, "source_tool": "execute_range_query"},
    }
    monkeypatch.setattr(
        GenerativeUIPublicationStore,
        "list_authorized_for_mcp",
        classmethod(lambda cls, refs, **_kw: [metric_artifact] if refs else []),
    )

    alert_allowed = {"ok": True}

    def _fake_authorize_obs(_act, _biz, tool_name, **_kw):
        if tool_name == "get_alert_info" and not alert_allowed["ok"]:
            raise PermissionDenied("revoked alert perm")
        return None

    monkeypatch.setattr(sessions, "authorize_business_id", lambda _actor, biz: {"bk_biz_id": biz})
    monkeypatch.setattr(sessions, "authorize_observability_tool", _fake_authorize_obs)

    def _make_turn_rows(*, diag_result_content: dict, spoof_arg: bool = False):
        diag_args = {"alert_id": "42", "components": ["report"]}
        if spoof_arg:
            diag_args["_no_card_receipt"] = True
        return [
            {
                "id": 1,
                "role": "user",
                "content": "帮我分析告警ID为42的告警事件",
                "status": "complete",
                "property": {"turn_id": "turn-1"},
            },
            {
                "id": 2,
                "role": "assistant",
                "content": "",
                "status": "complete",
                "property": {
                    "turn_id": "turn-1",
                    "builtin_property": {
                        "message_id": "msg-tc-1",
                        "tool_calls": [
                            {
                                "id": "call-diag-1",
                                "type": "function",
                                "function": {
                                    "name": "publish_alert_diagnosis",
                                    "arguments": json.dumps(diag_args, ensure_ascii=False),
                                },
                            },
                            {
                                "id": "call-comp-1",
                                "type": "function",
                                "function": {
                                    "name": "publish_component",
                                    "arguments": json.dumps(
                                        {"component": "metric_series", "result_ref": "r1"}, ensure_ascii=False
                                    ),
                                },
                            },
                        ],
                    },
                },
            },
            {
                "id": 3,
                "role": "tool",
                "content": json.dumps(diag_result_content, ensure_ascii=False),
                "status": "complete",
                "property": {
                    "turn_id": "turn-1",
                    "builtin_property": {"message_id": "call-diag-1", "tool_call_id": "call-diag-1"},
                },
            },
            {
                "id": 4,
                "role": "tool",
                "content": json.dumps({"status": "staged", "card_count": 1}, ensure_ascii=False),
                "status": "complete",
                "property": {
                    "turn_id": "turn-1",
                    "builtin_property": {"message_id": "call-comp-1", "tool_call_id": "call-comp-1"},
                },
            },
            {
                "id": 5,
                "role": "assistant",
                "content": "已通过监控实时指标定位 CPU 突增。",
                "status": "complete",
                "property": {
                    "turn_id": "turn-1",
                    "builtin_property": {"message_id": "msg-ans-1"},
                    "extra": {
                        GENERATIVE_UI_EXTRA_KEY: [{"publication_id": "pub-metric-1", "card_type": "metric_series"}],
                        "evidence_scopes": [
                            {"tool_name": "get_alert_info", "tool_args": {"id": "42"}},
                            {
                                "publication_id": "pub-metric-1",
                                "turn_id": "turn-1",
                                "assistant_message_id": "msg-ans-1",
                            },
                        ],
                    },
                },
            },
        ]

    # 1) Valid no-card publish_alert_diagnosis receipt + same-turn metric_series card -> turn & chart stay visible!
    rows_valid = _make_turn_rows(
        diag_result_content={"status": "analysis_task_missing", "message": "暂未查到这条告警的预置分析报告。"}
    )
    iface_valid = SimpleNamespace(
        retrieve_owned_chat_session=lambda *_a, **_kw: {
            "data": {"session_code": session_code, "bk_biz_id": 2, "bk_tenant_id": "system"}
        },
        iter_chat_session_contents=lambda *_a, **_kw: rows_valid,
    )
    mcp_view = sessions.get_whale_session(actor, session_code=session_code, interface=iface_valid)
    assert "CPU 突增" in (mcp_view["answer_text"] or "")
    assert len(mcp_view["turns"][0]["artifacts"]) == 1
    _, denied_buckets = agui_api.denied_agui_turn_buckets(
        rows_valid, session_code=session_code, username="synth_user", bk_biz_id=2
    )
    assert denied_buckets == set()

    # 2) Revoking get_alert_info IAM -> hides the turn even though metric_series permission is still granted
    alert_allowed["ok"] = False
    mcp_revoked = sessions.get_whale_session(actor, session_code=session_code, interface=iface_valid)
    assert "CPU 突增" not in (mcp_revoked["answer_text"] or "")
    assert mcp_revoked["turns"][0]["artifacts"] == []

    # 3) Forged _no_card_receipt=True argument when receipt actually staged diagnosis cards -> fails closed!
    alert_allowed["ok"] = True
    rows_forged = _make_turn_rows(
        diag_result_content={"status": "staged", "card_count": 2},
        spoof_arg=True,
    )
    iface_forged = SimpleNamespace(
        retrieve_owned_chat_session=lambda *_a, **_kw: {
            "data": {"session_code": session_code, "bk_biz_id": 2, "bk_tenant_id": "system"}
        },
        iter_chat_session_contents=lambda *_a, **_kw: rows_forged,
    )
    mcp_forged = sessions.get_whale_session(actor, session_code=session_code, interface=iface_forged)
    assert "CPU 突增" not in (mcp_forged["answer_text"] or "")
    assert mcp_forged["turns"][0]["artifacts"] == []

"""Unit tests for BKFARA Workspace read-only integration in Monitor XiaoJing slow-path."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from django.conf import settings as django_settings
from requests.exceptions import HTTPError

from ai_agent.services import observability_tools as obs
from ai_agent.services import tool_presentation, workspace_evidence as ws
from ai_agent.services.generative_ui import TurnPublicationCollector
from api.bk_incident import user_auth
from kernel_api.unified_mcp import permissions, registry

SYNTHETIC_WS_ID = "11111111-2222-5333-8444-555555555555"
SYNTHETIC_REC_ID = "aaaaaaaa-bbbb-5ccc-8ddd-eeeeeeeeeeee"
SYNTHETIC_ALERT_ID = "170000000000000123"


def _browser_request(username: str = "synthetic_user", tenant_id: str = "system", ticket: str = "test-login-cred"):
    user = SimpleNamespace(username=username, tenant_id=tenant_id, is_authenticated=True)
    return SimpleNamespace(
        user=user,
        COOKIES={"bk_ticket": ticket} if ticket else {},
        GET={},
        is_rio=lambda: False,
        is_wechat=lambda: False,
    )


def _http_error(status_code: int, payload: dict | str):
    response = Mock()
    response.status_code = status_code
    if isinstance(payload, dict):
        response.text = json.dumps(payload)
        response.json.return_value = payload
    else:
        response.text = payload
        response.json.side_effect = ValueError("not json")
    http_err = HTTPError(f"HTTP {status_code}", response=response)
    wrapper = RuntimeError("upstream api error")
    wrapper.__cause__ = http_err
    return wrapper


def test_extract_gateway_user_auth_strips_app_and_unverified_username(monkeypatch):
    monkeypatch.setattr(
        user_auth,
        "_resolve_login_ticket",
        lambda _req: {
            "bk_ticket": "test-login-cred",
            "bk_username": "spoofed_user",
            "bk_app_secret": "should-not-pass",
        },
    )
    req = _browser_request()
    assert user_auth.extract_gateway_user_auth(req) == {"bk_ticket": "test-login-cred"}

    # Fallback to bkoauth access_token when login ticket helper yields empty
    monkeypatch.setattr(user_auth, "_resolve_login_ticket", lambda _req: {})
    monkeypatch.setattr(user_auth, "_resolve_oauth_access_token", lambda _req: "test-oauth-cred")
    assert user_auth.extract_gateway_user_auth(req) == {"access_token": "test-oauth-cred"}

    # MCP / external requests without browser cookies yield empty dict (no bk_username fallback)
    mcp_req = SimpleNamespace(user=SimpleNamespace(username="mcp_user", is_authenticated=True))
    assert user_auth.extract_gateway_user_auth(mcp_req) == {}


def test_workspace_tools_not_mounted_without_gateway_user_auth_or_on_negative_space_or_false_string_switch(monkeypatch):
    monkeypatch.setattr(user_auth, "_resolve_login_ticket", lambda _r: {"bk_ticket": "test-login-cred"})
    browser_ctx = obs.capture_user_context(request=_browser_request())
    assert browser_ctx is not None
    assert browser_ctx.gateway_user_auth == {"bk_ticket": "test-login-cred"}

    mcp_ctx = obs.capture_user_context(
        request=SimpleNamespace(user=SimpleNamespace(username="mcp_u", tenant_id="system", is_authenticated=True))
    )
    assert mcp_ctx is not None
    assert mcp_ctx.gateway_user_auth is None

    assert ws.build_workspace_evidence_tools(bk_biz_id=2, captured_user=mcp_ctx) == []
    assert ws.build_workspace_evidence_tools(bk_biz_id=-5, captured_user=browser_ctx) == []

    for falsy in ("false", "FALSE", "0", "off", "disabled", False, 0):
        monkeypatch.setattr(django_settings, "AI_WHALE_WORKSPACE_EVIDENCE_ENABLED", falsy, raising=False)
        assert ws.workspace_evidence_available(browser_ctx, 2) is False
        assert ws.build_workspace_evidence_tools(bk_biz_id=2, captured_user=browser_ctx) == []

    monkeypatch.setattr(django_settings, "AI_WHALE_WORKSPACE_EVIDENCE_ENABLED", "true", raising=False)
    assert ws.workspace_evidence_available(browser_ctx, 2) is True

    monkeypatch.setattr(django_settings, "AI_WHALE_ALERT_ANALYSIS_MOCK_ENABLED", "false", raising=False)
    assert ws.workspace_evidence_available(browser_ctx, 2) is True
    monkeypatch.setattr(django_settings, "AI_WHALE_ALERT_ANALYSIS_MOCK_ENABLED", "true", raising=False)
    assert ws.workspace_evidence_available(browser_ctx, 2) is False


def test_workspace_evidence_module_imports_without_requests_or_jsonschema(monkeypatch):
    """Simulate minimal agui-contract CI environment where requests and jsonschema are absent."""
    monkeypatch.setitem(sys.modules, "requests", None)
    monkeypatch.setitem(sys.modules, "requests.exceptions", None)
    monkeypatch.setitem(sys.modules, "jsonschema", None)
    reloaded = importlib.reload(ws)
    out, is_err = tool_presentation.format_public_tool_result(
        "find_analysis_evidence",
        {
            "status": "ok",
            "subject": {"type": "alert", "alert_id": "42"},
            "records": [
                {
                    "workspace_id": SYNTHETIC_WS_ID,
                    "record_id": SYNTHETIC_REC_ID,
                    "record_version": 1,
                    "summary": "敏感摘要",
                }
            ],
        },
    )
    assert is_err is False
    assert "敏感摘要" not in out
    assert reloaded.WORKSPACE_EVIDENCE_TOOL_NAMES == frozenset({"find_analysis_evidence", "read_analysis_evidence"})


def test_fast_path_and_ready_report_never_query_workspace_while_slow_path_missing_task_prefetches(monkeypatch):
    monkeypatch.setattr(django_settings, "AI_WHALE_GENERATIVE_UI_REQUIRE_DB_PERSISTENCE", False, raising=False)
    user_ctx = obs.CapturedUserContext(
        user=SimpleNamespace(username="synthetic_user", tenant_id="system", is_authenticated=True),
        username="synthetic_user",
        tenant_id="system",
        gateway_user_auth={"bk_ticket": "test-login-cred"},
    )
    monkeypatch.setattr(obs, "capture_user_context", lambda **_kw: user_ctx)
    monkeypatch.setattr(registry, "get_tool_registry", lambda: {"get_alert_info": SimpleNamespace(iam_action="read")})
    monkeypatch.setattr(
        permissions,
        "session_permission_state",
        lambda *_a, **_kw: {"authorized": True, "state": "granted", "authorization_source": "native"},
    )
    prefetch_calls = []

    def fake_find_call(ctx, *, biz_id, alert_id="", incident_id="", before=None, timeout_sec=None):
        prefetch_calls.append((ctx.username, biz_id, alert_id))
        return {
            "records": [
                {
                    "workspace_id": SYNTHETIC_WS_ID,
                    "record_id": SYNTHETIC_REC_ID,
                    "record_version": 1,
                    "kind": "finding",
                    "summary": "疑似整批发布?workspace_version_id=99",
                    "publication": "final",
                    "reference_only": True,
                    "links_complete": False,
                    "links": [
                        {
                            "rel": "supported_by",
                            "ref": {
                                "workspace_id": SYNTHETIC_WS_ID,
                                "record_id": SYNTHETIC_REC_ID,
                                "record_version": 1,
                            },
                        }
                    ],
                }
            ],
            "next_before": None,
        }

    monkeypatch.setattr(ws, "_call_find_resource", fake_find_call)

    # 1) Fast path (for_model=False) with analysis_task_missing -> MUST NOT call Workspace
    monkeypatch.setattr(
        tool_presentation,
        "load_and_project_alert_diagnosis",
        lambda **_kw: {"status": "analysis_task_missing", "hint": "尚无独立任务"},
    )
    collector = TurnPublicationCollector(session_code="s1", username="synthetic_user", bk_biz_id=2, tenant_id="system")
    fast_tools = tool_presentation.build_generative_ui_tools(collector, for_model=False)
    fast_diag = next(t for t in fast_tools if t.name == "publish_alert_diagnosis")

    fast_out = json.loads(asyncio.run(fast_diag.handler(alert_id="42")))
    assert fast_out["error"] == "analysis_task_missing"
    assert "workspace_evidence" not in fast_out
    assert prefetch_calls == []

    # 2) Slow path (for_model=True) when precomputed report IS ready -> MUST NOT call Workspace
    from ai_agent.services.alert_diagnosis_cards import project_alert_analysis_result

    ready_projection = project_alert_analysis_result(
        {
            "status": "succeeded",
            "analysis": {"alert_summary": {"alert_cause_reason": "下游超时"}, "handling_suggestions": "检查连接池"},
        },
        components=["report"],
        alert_id="42",
    )
    monkeypatch.setattr(tool_presentation, "load_and_project_alert_diagnosis", lambda **_kw: ready_projection)
    slow_tools = tool_presentation.build_generative_ui_tools(collector, for_model=True)
    slow_diag = next(t for t in slow_tools if t.name == "publish_alert_diagnosis")
    ready_out = json.loads(asyncio.run(slow_diag.handler(alert_id="42")))
    assert ready_out["status"] == "staged"
    assert prefetch_calls == []

    # 3) Slow path (for_model=True) when analysis_task_missing -> pre-checks Workspace & marks clue_only
    monkeypatch.setattr(
        tool_presentation,
        "load_and_project_alert_diagnosis",
        lambda **_kw: {"status": "analysis_task_missing", "hint": "尚无独立任务"},
    )
    missing_out = json.loads(asyncio.run(slow_diag.handler(alert_id="42")))
    assert prefetch_calls == [("synthetic_user", 2, "42")]
    assert missing_out["workspace_checked"] is True
    rec = missing_out["workspace_evidence"]["records"][0]
    assert rec["summary"] == "疑似整批发布"
    assert rec["clue_only"] is True
    assert "不得当成当前告警已确认的根因" in rec["usage_constraint"]

    # 4) Persisted session result strips summary text, keeping only RecordRef triples
    persisted_str, is_err = tool_presentation.format_public_tool_result("publish_alert_diagnosis", missing_out)
    assert is_err is True
    persisted = json.loads(persisted_str)
    assert "疑似整批发布" not in persisted_str
    assert persisted["workspace_evidence"]["record_count"] == 1
    assert persisted["workspace_evidence"]["refs"][0]["record_id"] == SYNTHETIC_REC_ID


def test_find_and_read_tools_enforce_monitor_iam_revocation_and_storage_stripping(monkeypatch):
    user_ctx = obs.CapturedUserContext(
        user=SimpleNamespace(username="synthetic_user", tenant_id="system", is_authenticated=True),
        username="synthetic_user",
        tenant_id="system",
        gateway_user_auth={"bk_ticket": "test-login-cred"},
    )
    monkeypatch.setattr(ws, "_authorize_subject_in_monitor", lambda *_a, **_kw: None)

    # Target pinning rejects mismatched alert_id during alert follow-up
    mismatch = ws.execute_find_analysis_evidence(user_ctx, 2, alert_id="99", pinned_alert_id="42")
    assert mismatch["isError"] is True
    assert mismatch["error"] == "alert_target_mismatch"

    # Backend 404 on find_analysis_evidence -> status='empty' (ordinary alert not in BKFARA event table)
    monkeypatch.setattr(
        ws,
        "_call_find_resource",
        Mock(side_effect=_http_error(404, {"result": False, "code": "not_found", "message": "Not found."})),
    )
    empty_res = ws.execute_find_analysis_evidence(user_ctx, 2, alert_id="42")
    assert empty_res["status"] == "empty"
    assert empty_res["records"] == []

    # Backend 404 on read_analysis_evidence -> revocation error 'evidence_not_found_or_revoked'
    monkeypatch.setattr(
        ws,
        "_call_read_resource",
        Mock(side_effect=_http_error(404, {"result": False, "code": "not_found", "message": "Not found."})),
    )
    revoked_res = ws.execute_read_analysis_evidence(
        user_ctx,
        2,
        workspace_id=SYNTHETIC_WS_ID,
        record_id=SYNTHETIC_REC_ID,
        record_version=1,
        alert_id="42",
    )
    assert revoked_res["isError"] is True
    assert revoked_res["error"] == "evidence_not_found_or_revoked"

    # Gateway route-level 404 (HTML / API_NOT_FOUND) -> 'workspace_unavailable' (not mistaken for revocation)
    monkeypatch.setattr(
        ws,
        "_call_read_resource",
        Mock(side_effect=_http_error(404, "404 page not found")),
    )
    gw_unavail = ws.execute_read_analysis_evidence(
        user_ctx,
        2,
        workspace_id=SYNTHETIC_WS_ID,
        record_id=SYNTHETIC_REC_ID,
        record_version=1,
        alert_id="42",
    )
    assert gw_unavail["error"] == "workspace_unavailable"

    # Valid read_analysis_evidence -> Turn model sees summary, persisted session result strips summary
    monkeypatch.setattr(
        ws,
        "_call_read_resource",
        Mock(
            return_value={
                "workspace_id": SYNTHETIC_WS_ID,
                "record_id": SYNTHETIC_REC_ID,
                "record_version": 1,
                "kind": "evidence",
                "schema_ref": "alert.impact/v1",
                "summary": "结账超时计数样本",
                "publication": "final",
                "reference_only": False,
                "links_complete": True,
                "links": [],
                "source": {"type": "alert_archive", "task_id": "2", "alert_ids": ["42"]},
            }
        ),
    )
    ok_read = ws.execute_read_analysis_evidence(
        user_ctx,
        2,
        workspace_id=SYNTHETIC_WS_ID,
        record_id=SYNTHETIC_REC_ID,
        record_version=1,
        pinned_alert_id="42",
    )
    assert ok_read["status"] == "ok"
    assert ok_read["record"]["summary"] == "结账超时计数样本"
    assert ok_read["record"]["clue_only"] is False

    stored_json, stored_err = tool_presentation.format_public_tool_result("read_analysis_evidence", ok_read)
    assert stored_err is False
    assert "结账超时计数样本" not in stored_json
    assert json.loads(stored_json)["ref"]["record_version"] == 1


def test_mounted_workspace_hermes_tools_execute_handlers_and_handle_timeout_and_iam(monkeypatch):
    from ai_agent.services import hermes_executor

    class _FakeHermesTool:
        def __init__(self, *, name, description, parameters, handler):
            self.name = name
            self.description = description
            self.parameters = parameters
            self.handler = handler

    monkeypatch.setitem(sys.modules, "hermes_core", SimpleNamespace(HermesTool=_FakeHermesTool))
    user_ctx = obs.CapturedUserContext(
        user=SimpleNamespace(username="synthetic_user", tenant_id="system", is_authenticated=True),
        username="synthetic_user",
        tenant_id="system",
        gateway_user_auth={"bk_ticket": "test-login-cred"},
    )
    monkeypatch.setattr(
        registry, "get_tool_registry", lambda: {"get_alert_info": SimpleNamespace(iam_action="using_alarm_mcp")}
    )
    allowed = {"flag": False}

    def fake_perm(*_a, **_kw):
        if allowed["flag"]:
            return {"authorized": True, "state": "granted", "authorization_source": "native"}
        return {
            "authorized": False,
            "state": "missing",
            "action_id": "view_event_v2",
            "apply_url": "https://iam.example.test/apply",
        }

    monkeypatch.setattr(permissions, "session_permission_state", fake_perm)
    find_mock = Mock(
        return_value={
            "records": [
                {
                    "workspace_id": SYNTHETIC_WS_ID,
                    "record_id": SYNTHETIC_REC_ID,
                    "record_version": 2,
                    "kind": "finding",
                    "summary": "上游网关连接池饱和",
                    "publication": "final",
                    "reference_only": False,
                    "links_complete": True,
                }
            ],
            "next_before": None,
        }
    )
    read_mock = Mock(
        return_value={
            "workspace_id": SYNTHETIC_WS_ID,
            "record_id": SYNTHETIC_REC_ID,
            "record_version": 2,
            "kind": "evidence",
            "summary": "连接池活跃度 100%",
            "publication": "final",
            "reference_only": False,
            "links_complete": True,
        }
    )
    monkeypatch.setattr(ws, "_call_find_resource", find_mock)
    monkeypatch.setattr(ws, "_call_read_resource", read_mock)

    mounted = {
        t.name: t
        for t in ws.build_workspace_evidence_tools(
            bk_biz_id=2,
            captured_user=user_ctx,
            followup_context={"dynamic_alert": True, "alert_id": "42"},
        )
    }
    assert set(mounted) == {"find_analysis_evidence", "read_analysis_evidence"}

    # 1) IAM denied via mounted HermesTool.handler -> does not hit upstream
    denied = json.loads(mounted["find_analysis_evidence"].handler(alert_id="42"))
    assert denied["isError"] is True
    assert denied["error"] == "permission_denied"
    assert denied["apply_url"] == "https://iam.example.test/apply"
    find_mock.assert_not_called()

    # 2) IAM granted -> actual mounted handlers invoke run_sync_with_timeout(fn, timeout=...) & unpack tuple
    allowed["flag"] = True
    find_out = json.loads(mounted["find_analysis_evidence"].handler())
    assert find_out["status"] == "ok"
    assert find_out["subject"] == {"type": "alert", "alert_id": "42"}
    assert find_out["records"][0]["summary"] == "上游网关连接池饱和"

    read_out = json.loads(
        mounted["read_analysis_evidence"].handler(
            workspace_id=SYNTHETIC_WS_ID,
            record_id=SYNTHETIC_REC_ID,
            record_version=2,
        )
    )
    assert read_out["status"] == "ok"
    assert read_out["record"]["summary"] == "连接池活跃度 100%"

    # 3) Timeout unpack branch returns structured timeout error
    monkeypatch.setattr(hermes_executor, "run_sync_with_timeout", lambda _fn, *, timeout: (True, None))
    timeout_out = json.loads(mounted["find_analysis_evidence"].handler(alert_id="42"))
    assert timeout_out["isError"] is True
    assert timeout_out["error"] == "timeout"

    prompt_with_ws = tool_presentation.build_runtime_system_prompt(
        bk_biz_id=2,
        mounted_tool_names=["execute_tool", "find_analysis_evidence", "read_analysis_evidence"],
        include_generative_ui=False,
    )
    assert "find_analysis_evidence" in prompt_with_ws
    assert "clue_only=true" in prompt_with_ws

    prompt_without_ws = tool_presentation.build_runtime_system_prompt(
        bk_biz_id=2,
        mounted_tool_names=["execute_tool"],
        include_generative_ui=False,
    )
    assert "find_analysis_evidence" not in prompt_without_ws


def test_create_chat_completion_mounts_workspace_tools_only_on_agui_stream(monkeypatch):
    from aidev_agent.services.agent import AgentInstanceFactory

    from ai_agent.core.custom_config_manager import CustomConfigManager
    from ai_agent.services import generative_ui, hermes_executor, whale_capabilities

    monkeypatch.setattr(hermes_executor, "require_runtime", lambda: None)
    monkeypatch.setattr(generative_ui, "generative_ui_enabled", lambda: False)
    monkeypatch.setattr(CustomConfigManager, "for_request", classmethod(lambda cls, **_kw: object))
    monkeypatch.setattr(
        whale_capabilities,
        "get_session_pref_store",
        lambda: SimpleNamespace(overlay_session=lambda *_a, **_kw: {}),
    )
    monkeypatch.setattr(whale_capabilities, "session_pref_scope_key", lambda **_kw: "pref-key")
    monkeypatch.setattr(
        whale_capabilities,
        "prepare_monitor_doc_schema_runtime",
        lambda _iface, *, host_tools, pinned_tool_names, **_kw: (None, list(host_tools), ""),
    )
    monkeypatch.setattr(whale_capabilities, "current_request_tenant_id", lambda: "system")
    monkeypatch.setattr(whale_capabilities, "interrupt_scope_key", lambda **_kw: "int-key")
    monkeypatch.setattr(whale_capabilities, "stream_scope_key", lambda **_kw: "stream-key")
    monkeypatch.setattr(
        whale_capabilities,
        "get_stream_hub",
        lambda: SimpleNamespace(start_producer=lambda _key, fn: fn(None)),
    )
    monkeypatch.setattr(django_settings, "AI_WHALE_ARTIFACTS_ENABLED", False, raising=False)
    monkeypatch.setattr(django_settings, "AI_WHALE_ASK_USER_ENABLED", False, raising=False)
    monkeypatch.setattr(django_settings, "AI_WHALE_STREAM_ATTACH_ENABLED", False, raising=False)

    class _FakeFactory:
        def __init__(self, **_kw):
            pass

        def _build_from_session(self):
            return {"agent_code": "agent", "session_context_data": [], "switch_agent": False}

        def handle_agent_switch(self, *_a, **_kw):
            return None

    monkeypatch.setattr(AgentInstanceFactory, "__init__", _FakeFactory.__init__)
    monkeypatch.setattr(AgentInstanceFactory, "_build_from_session", _FakeFactory._build_from_session)
    monkeypatch.setattr(AgentInstanceFactory, "handle_agent_switch", _FakeFactory.handle_agent_switch)
    monkeypatch.setattr(obs, "build_inline_observability_tools", lambda **_kw: [])

    ws_mount_calls = []

    def _fake_build_ws(**kwargs):
        ws_mount_calls.append(kwargs)
        return [
            SimpleNamespace(name="find_analysis_evidence"),
            SimpleNamespace(name="read_analysis_evidence"),
        ]

    monkeypatch.setattr(ws, "build_workspace_evidence_tools", _fake_build_ws)

    captured_extra_tools: list[list[str]] = []

    class _FakeExecutor:
        def __init__(self, _iface, _code, agent_code, _user, _ctx, _cfg, *_a, extra_tools=(), **_kw):
            self.agent_code = agent_code
            self.steer_scope_key = None
            self.steer_run_id = None
            self.on_error = None
            self.agui_history = None
            captured_extra_tools.append([t.name for t in extra_tools])

        def execute_invoke(self):
            return {"ok": True}

        def execute_stream(self):
            return iter(())

    monkeypatch.setattr(hermes_executor, "HermesChatExecutor", _FakeExecutor)

    iface = SimpleNamespace(
        api_client=SimpleNamespace(),
        metrics_reporter=None,
        retrieve_owned_chat_session=lambda *_a, **_kw: {"data": {"is_temporary": False}},
    )

    def _make_hist(*, trace_drilldown=False):
        return SimpleNamespace(
            session_code="s1",
            username="alice",
            is_temporary=False,
            session_data={},
            model_records=[],
            evidence_store=None,
            followup_context=None,
            trace_drilldown=trace_drilldown,
            trace_drilldown_context=None,
            user_input="排查线索",
            turn_id="t1",
            alert_reader=None,
            tools={},
            failed=False,
            finish=lambda **_kw: None,
            record=lambda *_a, **_kw: None,
        )

    # 1) Legacy SSE (agui_history=None, stream=True) -> MUST NOT mount Workspace tools
    hermes_executor.create_chat_completion(
        iface,
        session_code="s1",
        execute_kwargs={"stream": True},
        agent_code="agent",
        username="alice",
        temperature=0,
        switch_agent_by_scene=False,
        agui_history=None,
        bk_biz_id=2,
    )
    assert ws_mount_calls == []
    assert captured_extra_tools[-1] == []

    # 2) Non-streaming invoke (agui_history!=None, stream=False) -> MUST NOT mount Workspace tools
    hermes_executor.create_chat_completion(
        iface,
        session_code="s1",
        execute_kwargs={"stream": False},
        agent_code="agent",
        username="alice",
        temperature=0,
        switch_agent_by_scene=False,
        agui_history=_make_hist(),
        bk_biz_id=2,
    )
    assert ws_mount_calls == []
    assert captured_extra_tools[-1] == []

    # 3) AG-UI streaming + trace_drilldown=True -> MUST NOT mount Workspace tools
    hermes_executor.create_chat_completion(
        iface,
        session_code="s1",
        execute_kwargs={"stream": True},
        agent_code="agent",
        username="alice",
        temperature=0,
        switch_agent_by_scene=False,
        agui_history=_make_hist(trace_drilldown=True),
        bk_biz_id=2,
    )
    assert ws_mount_calls == []
    assert captured_extra_tools[-1] == []

    # 4) AG-UI streaming + normal slow-path turn -> mounts Workspace tools
    hermes_executor.create_chat_completion(
        iface,
        session_code="s1",
        execute_kwargs={"stream": True},
        agent_code="agent",
        username="alice",
        temperature=0,
        switch_agent_by_scene=False,
        agui_history=_make_hist(trace_drilldown=False),
        bk_biz_id=2,
    )
    assert len(ws_mount_calls) == 1
    assert captured_extra_tools[-1] == ["find_analysis_evidence", "read_analysis_evidence"]


def test_extract_gateway_user_auth_supports_verified_apigw_bearer_and_rejects_unverified():
    verified_req = SimpleNamespace(
        user=SimpleNamespace(username="synthetic_user", is_authenticated=True),
        META={
            "HTTP_X_BKAPI_FROM": "apigw",
            "HTTP_AUTHORIZATION": "Bearer synth-oauth-cred",
        },
        jwt=SimpleNamespace(
            is_valid=True,
            user={"verified": True, "username": "synthetic_user"},
        ),
    )
    assert user_auth.extract_gateway_user_auth(verified_req) == {"access_token": "synth-oauth-cred"}

    # Mismatched JWT username vs request user -> rejected
    mismatch_req = SimpleNamespace(
        user=SimpleNamespace(username="other_user", is_authenticated=True),
        META=dict(verified_req.META),
        jwt=verified_req.jwt,
    )
    assert user_auth.extract_gateway_user_auth(mismatch_req) == {}

    # Unverified JWT user or non-apigw request -> rejected
    unverified_req = SimpleNamespace(
        user=SimpleNamespace(username="synthetic_user", is_authenticated=True),
        META=dict(verified_req.META),
        jwt=SimpleNamespace(is_valid=True, user={"verified": False, "username": "synthetic_user"}),
    )
    assert user_auth.extract_gateway_user_auth(unverified_req) == {}

    non_apigw_req = SimpleNamespace(
        user=SimpleNamespace(username="synthetic_user", is_authenticated=True),
        META={"HTTP_AUTHORIZATION": "Bearer synth-oauth-cred"},
        jwt=verified_req.jwt,
    )
    assert user_auth.extract_gateway_user_auth(non_apigw_req) == {}


def test_slow_path_deterministic_workspace_prefetch_three_states_and_ready_card_skip(monkeypatch):
    user_ctx = obs.CapturedUserContext(
        user=SimpleNamespace(username="synthetic_user", tenant_id="system", is_authenticated=True),
        username="synthetic_user",
        tenant_id="system",
        gateway_user_auth={"bk_ticket": "test-login-cred"},
    )
    monkeypatch.setattr(ws, "_authorize_subject_in_monitor", lambda *_a, **_kw: None)

    # 1) Confirmed record (clue_only=False) -> instructs model to align conclusion with backend state
    monkeypatch.setattr(
        ws,
        "_call_find_resource",
        Mock(
            return_value={
                "records": [
                    {
                        "workspace_id": SYNTHETIC_WS_ID,
                        "record_id": SYNTHETIC_REC_ID,
                        "record_version": 3,
                        "kind": "finding",
                        "summary": "合成存储连接池耗尽",
                        "publication": "final",
                        "reference_only": False,
                        "links_complete": True,
                    }
                ],
                "next_before": None,
            }
        ),
    )
    call_ok, prompt_ok = ws.run_deterministic_workspace_prefetch(user_ctx, bk_biz_id=2, alert_id="42")
    assert call_ok is not None and call_ok.name == "find_analysis_evidence"
    assert call_ok.result["status"] == "ok"
    assert "合成存储连接池耗尽" in prompt_ok
    assert "必须与后台最新状态保持口径一致" in prompt_ok

    # 2) Clue-only record (reference_only=True) -> forbids treating clue as confirmed root cause
    monkeypatch.setattr(
        ws,
        "_call_find_resource",
        Mock(
            return_value={
                "records": [
                    {
                        "workspace_id": SYNTHETIC_WS_ID,
                        "record_id": SYNTHETIC_REC_ID,
                        "record_version": 1,
                        "kind": "finding",
                        "summary": "历史相似抖动线索",
                        "publication": "final",
                        "reference_only": True,
                        "links_complete": False,
                    }
                ],
                "next_before": None,
            }
        ),
    )
    call_clue, prompt_clue = ws.run_deterministic_workspace_prefetch(user_ctx, bk_biz_id=2, alert_id="42")
    assert call_clue is not None and call_clue.result["records"][0]["clue_only"] is True
    assert "严禁不经核实直接当成当前告警已确认的根因" in prompt_clue

    # 3) Empty / 404 not_found -> emits empty receipt and instructs not to re-call find_analysis_evidence
    monkeypatch.setattr(
        ws,
        "_call_find_resource",
        Mock(side_effect=_http_error(404, {"result": False, "code": "not_found", "message": "Not found."})),
    )
    call_empty, prompt_empty = ws.run_deterministic_workspace_prefetch(user_ctx, bk_biz_id=2, alert_id="42")
    assert call_empty is not None and call_empty.result["status"] == "empty"
    assert "暂无该告警的分析记录" in prompt_empty
    assert "请勿重复调用相同告警的 `find_analysis_evidence`" in prompt_empty

    # 4) Forbidden / ungranted space -> skips tool call emission cleanly and instructs direct monitor tools
    monkeypatch.setattr(
        ws,
        "_call_find_resource",
        Mock(side_effect=_http_error(403, {"result": False, "code": "permission_denied", "message": "Forbidden"})),
    )
    call_skip, prompt_skip = ws.run_deterministic_workspace_prefetch(user_ctx, bk_biz_id=2, alert_id="42")
    assert call_skip is None
    assert "请勿再调用 `find_analysis_evidence`" in prompt_skip

    # 5) Target resolution skips prefetch when session already published a ready alert_* diagnosis card
    ready_session_records = [
        {
            "role": "user",
            "content": "帮我分析告警ID为42的告警事件",
            "property": {"turn_id": "t-ready"},
        },
        {
            "role": "assistant",
            "content": "以下是这条告警的分析结果。",
            "property": {
                "turn_id": "t-ready",
                "extra": {"generative_ui_publications": [{"publication_id": "p1", "card_type": "alert_conclusion"}]},
            },
        },
    ]
    hist_with_ctx = SimpleNamespace(
        trace_drilldown=False,
        followup_context=None,
        user_input="那帮我分析一下",
        previous_exchange=None,
        alert_context=[{"__key": "alert_id", "__value": "42"}, {"__key": "bk_biz_id", "__value": "2"}],
    )
    assert (
        ws.resolve_slow_path_workspace_alert_target(
            hist_with_ctx,
            session_records=ready_session_records,
        )
        == ""
    )
    assert ws.resolve_slow_path_workspace_alert_target(hist_with_ctx, session_records=[]) == "42"

    # 6) Free-form alert switch ("告警 99999 为什么还没恢复") or multi-target question MUST NOT reuse previous alert 42
    from ai_agent.services import alert_followup

    monkeypatch.setattr(alert_followup, "_previous_alert", lambda *_a, **_kw: ("k-prev", "42"))
    collector = TurnPublicationCollector(
        session_code="s-prev", username="synthetic_user", bk_biz_id=2, tenant_id="system"
    )

    hist_switch = SimpleNamespace(
        trace_drilldown=False,
        followup_context=None,
        user_input="告警 99999 为什么还没恢复",
        previous_exchange=({"role": "user"}, {"role": "assistant"}),
        alert_context=None,
    )
    assert ws.resolve_slow_path_workspace_alert_target(hist_switch, collector, session_records=[]) == ""

    hist_ctx_conflict = SimpleNamespace(
        trace_drilldown=False,
        followup_context=None,
        user_input="告警 99999 为什么还没恢复",
        previous_exchange=None,
        alert_context=[{"__key": "alert_id", "__value": "42"}, {"__key": "bk_biz_id", "__value": "2"}],
    )
    assert ws.resolve_slow_path_workspace_alert_target(hist_ctx_conflict, collector, session_records=[]) == ""

    hist_multi = SimpleNamespace(
        trace_drilldown=False,
        followup_context=None,
        user_input="对比告警 42 和告警 99999 的触发时间",
        previous_exchange=({"role": "user"}, {"role": "assistant"}),
        alert_context=None,
    )
    assert ws.resolve_slow_path_workspace_alert_target(hist_multi, collector, session_records=[]) == ""

    hist_same = SimpleNamespace(
        trace_drilldown=False,
        followup_context=None,
        user_input="告警 42 为什么还没恢复",
        previous_exchange=({"role": "user"}, {"role": "assistant"}),
        alert_context=None,
    )
    assert ws.resolve_slow_path_workspace_alert_target(hist_same, collector, session_records=[]) == "42"

    hist_unit_phrase = SimpleNamespace(
        trace_drilldown=False,
        followup_context=None,
        user_input="最近告警 5 分钟内有哪些异常",
        previous_exchange=None,
        alert_context=None,
    )
    assert ws.resolve_slow_path_workspace_alert_target(hist_unit_phrase, None, session_records=[]) == ""


def test_web_first_turn_missing_report_falls_through_to_slow_path_while_ready_report_stays_fast_path(monkeypatch):
    from aidev_agent.services.agent import AgentInstanceFactory

    from ai_agent.core.custom_config_manager import CustomConfigManager
    from ai_agent.services import agui_api, hermes_executor, whale_capabilities
    from ai_agent.services.alert_diagnosis_cards import project_alert_analysis_result
    from ai_agent.tests.test_generative_ui import _fake_api, _install_fake_hermes

    _install_fake_hermes(monkeypatch)
    monkeypatch.setattr(django_settings, "AI_WHALE_GENERATIVE_UI_ENABLED", True, raising=False)
    monkeypatch.setattr(django_settings, "AI_WHALE_GENERATIVE_UI_REQUIRE_DB_PERSISTENCE", False, raising=False)
    monkeypatch.setattr(django_settings, "AI_AGENT_INLINE_OBSERVABILITY_TOOLS_ENABLED", True, raising=False)
    monkeypatch.setattr(django_settings, "AI_WHALE_WORKSPACE_EVIDENCE_ENABLED", True, raising=False)
    monkeypatch.setattr(django_settings, "AI_WHALE_ARTIFACTS_ENABLED", False, raising=False)
    monkeypatch.setattr(django_settings, "AI_WHALE_ASK_USER_ENABLED", False, raising=False)
    monkeypatch.setattr(django_settings, "AI_WHALE_STREAM_ATTACH_ENABLED", False, raising=False)

    monkeypatch.setattr(hermes_executor, "require_runtime", lambda: None)
    user_ctx = obs.CapturedUserContext(
        user=SimpleNamespace(username="alice", tenant_id="system", is_authenticated=True),
        username="alice",
        tenant_id="system",
        gateway_user_auth={"bk_ticket": "test-login-cred"},
    )
    monkeypatch.setattr(obs, "capture_user_context", lambda **_kw: user_ctx)
    monkeypatch.setattr(hermes_executor, "capture_user_context", lambda **_kw: user_ctx, raising=False)
    monkeypatch.setattr(registry, "get_tool_registry", lambda: {"get_alert_info": SimpleNamespace(iam_action="read")})
    monkeypatch.setattr(
        permissions,
        "session_permission_state",
        lambda *_a, **_kw: {"authorized": True, "state": "granted", "authorization_source": "native"},
    )
    monkeypatch.setattr(obs, "build_inline_observability_tools", lambda **_kw: [SimpleNamespace(name="execute_tool")])

    monkeypatch.setattr(CustomConfigManager, "for_request", classmethod(lambda cls, **_kw: object))
    monkeypatch.setattr(
        whale_capabilities,
        "get_session_pref_store",
        lambda: SimpleNamespace(overlay_session=lambda *_a, **_kw: {}),
    )
    monkeypatch.setattr(whale_capabilities, "session_pref_scope_key", lambda **_kw: "pref-key")
    monkeypatch.setattr(
        whale_capabilities,
        "prepare_monitor_doc_schema_runtime",
        lambda _iface, *, host_tools, pinned_tool_names, **_kw: (None, list(host_tools), ""),
    )
    monkeypatch.setattr(whale_capabilities, "current_request_tenant_id", lambda: "system")
    monkeypatch.setattr(whale_capabilities, "interrupt_scope_key", lambda **_kw: "int-key")
    monkeypatch.setattr(whale_capabilities, "stream_scope_key", lambda **_kw: "stream-key")

    class _FakeFactory:
        def __init__(self, **_kw):
            pass

        def _build_from_session(self):
            return {"agent_code": "agent", "session_context_data": [], "switch_agent": False}

        def handle_agent_switch(self, *_a, **_kw):
            return None

    monkeypatch.setattr(AgentInstanceFactory, "__init__", _FakeFactory.__init__)
    monkeypatch.setattr(AgentInstanceFactory, "_build_from_session", _FakeFactory._build_from_session)
    monkeypatch.setattr(AgentInstanceFactory, "handle_agent_switch", _FakeFactory.handle_agent_switch)

    find_calls = []

    def _fake_find(ctx, *, biz_id, alert_id="", incident_id="", before=None, timeout_sec=None):
        find_calls.append((ctx.username, biz_id, alert_id))
        return {
            "records": [
                {
                    "workspace_id": SYNTHETIC_WS_ID,
                    "record_id": SYNTHETIC_REC_ID,
                    "record_version": 2,
                    "kind": "finding",
                    "summary": "合成后台阶段判断：下游缓存节点连接超时",
                    "publication": "final",
                    "reference_only": False,
                    "links_complete": True,
                }
            ],
            "next_before": None,
        }

    monkeypatch.setattr(ws, "_call_find_resource", _fake_find)

    class _FakeAgent:
        def stream(self, _message, **_kwargs):
            yield SimpleNamespace(type="text_delta", delta="已对齐共享分析空间阶段判断并核实监控指标。")
            yield SimpleNamespace(
                type="done",
                result=SimpleNamespace(text="已对齐共享分析空间阶段判断并核实监控指标。", finish_reason="stop"),
            )

        def interrupt(self):
            return None

        def close(self):
            return None

    captured_prompts: list[str] = []
    captured_tools: list[list[str]] = []

    def _fake_prepare(self):
        captured_prompts.append(self.extra_system_prompt)
        captured_tools.append([t.name for t in self.extra_tools])
        return _FakeAgent(), "static-role", [], "帮我分析告警ID为42的告警事件"

    monkeypatch.setattr(hermes_executor.HermesChatExecutor, "prepare", _fake_prepare)

    # Case A: Missing preset report on web page -> falls through to Hermes slow-path & prefetches Workspace
    diag_lookup_missing = Mock(
        return_value={
            "status": "analysis_task_missing",
            "alert_summary": {"alert_id": "42", "timeline": "告警 42 未恢复。"},
        }
    )
    monkeypatch.setattr(tool_presentation, "load_and_project_alert_diagnosis", diag_lookup_missing)

    rows_missing = [{"role": "user", "content": "帮我分析告警ID为42的告警事件", "property": {"turn_id": "t-miss"}}]
    iface_missing = Mock()
    iface_missing.iter_chat_session_contents.return_value = rows_missing
    iface_missing.retrieve_owned_chat_session.return_value = {"data": {"is_temporary": False}}
    iface_missing.api_client.api = _fake_api(rows_missing)
    hist_m, run_m = agui_api.prepare_history(iface_missing, "s-miss", "alice", bk_biz_id=2)
    resp_m = hermes_executor.create_chat_completion(
        iface_missing,
        session_code="s-miss",
        execute_kwargs={"stream": True},
        agent_code="agent",
        username="alice",
        temperature=0,
        switch_agent_by_scene=False,
        agui_history=hist_m,
        agui_run=run_m,
        bk_biz_id=2,
        allow_manual_alert_submission=True,
    )
    frames_m = [json.loads(line[6:]) for line in resp_m.streaming_content if line.startswith(b"data: ")]
    assert frames_m[-1]["type"] == "RUN_FINISHED"
    assert diag_lookup_missing.call_count == 1
    assert find_calls == [("alice", 2, "42")]
    assert len(captured_prompts) == 1
    assert "合成后台阶段判断：下游缓存节点连接超时" in captured_prompts[0]
    assert "请勿只回复“暂无预置报告”" in captured_prompts[0]
    assert "publish_alert_diagnosis" not in captured_tools[0]
    assert "find_analysis_evidence" in captured_tools[0]

    tool_starts = [f["toolCallName"] for f in frames_m if f["type"] == "TOOL_CALL_START"]
    assert tool_starts == ["publish_alert_diagnosis", "find_analysis_evidence"]

    # Persisted tool rows strip Workspace summary while recording exact RecordRef evidence scopes
    tool_rows = [r for r in rows_missing if r.get("role") == "tool"]
    assert len(tool_rows) == 2
    assert "合成后台阶段判断" not in json.dumps(tool_rows, ensure_ascii=False)
    scopes = rows_missing[-1]["property"]["extra"]["evidence_scopes"]
    assert any(
        s["tool_name"] == "read_analysis_evidence"
        and s["tool_args"].get("record_id") == SYNTHETIC_REC_ID
        and s["tool_args"].get("record_version") == 2
        and s["tool_args"].get("verify_workspace_ref") is True
        for s in scopes
    )

    # Case B: Ready preset report on web page -> stays on 0-LLM fast-path (0 extra lookup, 0 Workspace call)
    find_calls.clear()
    captured_prompts.clear()
    ready_proj = project_alert_analysis_result(
        {
            "status": "succeeded",
            "analysis": {"alert_summary": {"alert_cause_reason": "合成异常"}, "handling_suggestions": "扩容实例"},
        },
        components=["report"],
        alert_id="42",
    )
    diag_lookup_ready = Mock(return_value=ready_proj)
    monkeypatch.setattr(tool_presentation, "load_and_project_alert_diagnosis", diag_lookup_ready)

    rows_ready = [{"role": "user", "content": "帮我分析告警ID为42的告警事件", "property": {"turn_id": "t-ready"}}]
    iface_ready = Mock()
    iface_ready.iter_chat_session_contents.return_value = rows_ready
    iface_ready.retrieve_owned_chat_session.return_value = {"data": {"is_temporary": False}}
    iface_ready.api_client.api = _fake_api(rows_ready)
    hist_r, run_r = agui_api.prepare_history(iface_ready, "s-ready", "alice", bk_biz_id=2)
    resp_r = hermes_executor.create_chat_completion(
        iface_ready,
        session_code="s-ready",
        execute_kwargs={"stream": True},
        agent_code="agent",
        username="alice",
        temperature=0,
        switch_agent_by_scene=False,
        agui_history=hist_r,
        agui_run=run_r,
        bk_biz_id=2,
        allow_manual_alert_submission=True,
    )
    frames_r = [json.loads(line[6:]) for line in resp_r.streaming_content if line.startswith(b"data: ")]
    assert frames_r[-1]["type"] == "RUN_FINISHED"
    assert diag_lookup_ready.call_count == 1
    assert find_calls == []
    assert captured_prompts == []

    # Case C: Valid negative space (bk_biz_id=-7) without Workspace still falls through to Hermes slow-path on missing report
    diag_lookup_neg = Mock(
        return_value={
            "status": "analysis_task_missing",
            "alert_summary": {"alert_id": "42", "timeline": "告警 42 未恢复。"},
        }
    )
    monkeypatch.setattr(tool_presentation, "load_and_project_alert_diagnosis", diag_lookup_neg)
    rows_neg = [{"role": "user", "content": "帮我分析告警ID为42的告警事件", "property": {"turn_id": "t-neg"}}]
    iface_neg = Mock()
    iface_neg.iter_chat_session_contents.return_value = rows_neg
    iface_neg.retrieve_owned_chat_session.return_value = {"data": {"is_temporary": False}}
    iface_neg.api_client.api = _fake_api(rows_neg)
    hist_n, run_n = agui_api.prepare_history(iface_neg, "s-neg", "alice", bk_biz_id=-7)
    resp_n = hermes_executor.create_chat_completion(
        iface_neg,
        session_code="s-neg",
        execute_kwargs={"stream": True},
        agent_code="agent",
        username="alice",
        temperature=0,
        switch_agent_by_scene=False,
        agui_history=hist_n,
        agui_run=run_n,
        bk_biz_id=-7,
        allow_manual_alert_submission=True,
    )
    frames_n = [json.loads(line[6:]) for line in resp_n.streaming_content if line.startswith(b"data: ")]
    assert frames_n[-1]["type"] == "RUN_FINISHED"
    assert diag_lookup_neg.call_count == 1
    assert find_calls == []
    assert len(captured_prompts) == 1
    assert "共享分析空间" not in captured_prompts[0]
    assert "请立即调用 `get_alert_info`" in captured_prompts[0]

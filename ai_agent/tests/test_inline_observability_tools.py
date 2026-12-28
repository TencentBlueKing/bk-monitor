"""Tests for in-process read-only observability tools, strict user IAM, and Hermes host-tools-only isolation."""

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import threading
import time
import types
from types import SimpleNamespace
from unittest.mock import ANY, Mock

from django.conf import settings
import pytest

from ai_agent.services import observability_tools as obs
from ai_agent.services.agui import public_tool_call
from ai_agent.services.alert_diagnosis_cards import load_and_project_alert_diagnosis
from ai_agent.services.generative_ui import TurnEvidenceStore, TurnPublicationCollector
from ai_agent.services.hermes_executor import run_sync_with_timeout
from ai_agent.services import tool_presentation
from kernel_api.unified_mcp import permissions as auth
from kernel_api.unified_mcp.registry import NATIVE_PERMISSIONS, ToolDefinition, load_tool_registry


@pytest.mark.parametrize(
    ("name", "target", "expected"),
    [
        ("lookup_tool_schema", "list_alerts", "查看参数 · 查询告警列表"),
        ("execute_tool", "list_alerts", "查询告警列表"),
        ("execute_tool", "not_a_registered_tool", "执行监控查询"),
        ("execute_tool", ["list_alerts"], "执行监控查询"),
    ],
)
def test_public_tool_title_uses_only_registered_names(name, target, expected):
    call = SimpleNamespace(id="call", name=name, arguments={"tool_name": target})
    assert public_tool_call(call, "start")["display_name"] == expected


def _fake_user(username="alice", tenant_id="default", is_authenticated=True):
    return SimpleNamespace(username=username, tenant_id=tenant_id, is_authenticated=is_authenticated)


def _fake_request(user=None):
    return SimpleNamespace(user=user if user is not None else _fake_user())


def _sample_readonly_tool(
    name="list_alerts",
    category="alert",
    capabilities=("query",),
    risk="query",
    requires_confirmation=False,
    iam_action="using_alarm_mcp",
    with_time_range=True,
    extra_props=None,
    required=None,
):
    props = {
        "bk_biz_id": {"type": "string"},
        "page_size": {"type": "integer", "default": 20, "maximum": 100},
    }
    if with_time_range:
        props["start_time"] = {"type": "integer"}
        props["end_time"] = {"type": "integer"}
    if extra_props:
        props.update(extra_props)
    return ToolDefinition(
        name=name,
        title=f"工具 {name}",
        category=category,
        capabilities=capabilities,
        description=f"Synthetic read-only tool {name}",
        input_schema={
            "type": "object",
            "properties": props,
            "required": list(required or ["bk_biz_id"]),
        },
        backend_method="POST",
        backend_path=f"/api/v4/synthetic/{name}/",
        iam_action=iam_action,
        risk=risk,
        native_permission=NATIVE_PERMISSIONS.get(name),
        requires_confirmation=requires_confirmation,
    )


class _FakeRegistry:
    catalog_version = "synthetic-v1"

    def __init__(self, tools):
        self._tools = {t.name: t for t in tools}

    def get(self, name):
        return self._tools[name]

    def list(self, *, tool_name=None, category=None, capability=None):
        items = list(self._tools.values())
        if tool_name:
            items = [t for t in items if t.name == tool_name]
        if category:
            items = [t for t in items if t.category == category]
        if capability:
            items = [t for t in items if capability in t.capabilities]
        return items


class _FakePermissionClient:
    def __init__(self, allowed_actions=None, *, raise_on_check=None, apply_url="https://iam.example.com/apply"):
        self.allowed_actions = set(allowed_actions or ())
        self.raise_on_check = raise_on_check
        self.apply_url = apply_url
        self.skip_check = True
        self.checked_queries = []
        self.iam_client = self

    def make_request(self, action_id, resources):
        return SimpleNamespace(system="bk_monitorv3", action=SimpleNamespace(id=action_id), resources=resources)

    def is_allowed(self, query):
        assert self.skip_check is False, "skip_check MUST be forced to False"
        if self.raise_on_check:
            raise self.raise_on_check
        self.checked_queries.append(query.action.id)
        return query.action.id in self.allowed_actions

    def get_apply_url(self, actions, resources=None):
        if isinstance(actions, list):
            return self.apply_url
        return True, "", self.apply_url


@pytest.fixture
def patched_env(monkeypatch):
    alerts_tool = _sample_readonly_tool(
        name="list_alerts",
        category="alert",
        iam_action="using_alarm_mcp",
        extra_props={"show_aggs": {"type": "boolean"}},
    )
    metric_tool = _sample_readonly_tool(
        name="find_metrics",
        category="metrics",
        capabilities=("discovery",),
        iam_action="using_metrics_mcp",
        with_time_range=False,
    )
    mutation_tool = _sample_readonly_tool(
        name="create_alarm_shield",
        category="alert_handling",
        capabilities=("mutation",),
        risk="mutation",
        requires_confirmation=True,
        iam_action="using_alarm_handling_mcp",
        with_time_range=False,
    )
    export_tool = _sample_readonly_tool(
        name="export_profile_pprof",
        category="apm",
        capabilities=("export",),
        risk="data_export",
        iam_action="using_apm_mcp",
        with_time_range=False,
    )
    bcs_tool = _sample_readonly_tool(
        name="list_bcs_clusters",
        category="metadata",
        capabilities=("discovery",),
        iam_action="using_metadata_mcp",
        with_time_range=False,
    )
    registry = _FakeRegistry([alerts_tool, metric_tool, mutation_tool, export_tool, bcs_tool])
    monkeypatch.setattr(obs, "get_tool_registry", lambda: registry)
    monkeypatch.setattr(auth, "_validate_business_scope", lambda user, biz_id: None)
    monkeypatch.setattr(settings, "BK_IAM_SYSTEM_ID", "bk_monitorv3", raising=False)
    monkeypatch.setattr(
        auth,
        "_business_resource",
        lambda biz_id: SimpleNamespace(
            system="bk_monitorv3", type="space", id=str(biz_id), attribute={"name": str(biz_id)}
        ),
    )
    monkeypatch.setattr(auth, "_validate_native_target", lambda *args, **kwargs: None)
    monkeypatch.setattr(auth, "log_mcp_event", lambda *args, **kwargs: None)
    return registry


@pytest.mark.parametrize("is_partial", [False, True])
def test_strict_user_iam_native_allowed_and_skip_check_forced_false(monkeypatch, patched_env, is_partial):
    perm = _FakePermissionClient(allowed_actions={"view_event_v2"})
    monkeypatch.setattr(auth, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))

    dispatched = {}

    def fake_dispatch(tool_name, tool_args):
        from bkmonitor.utils.request import get_request

        req = get_request()
        dispatched["username"] = req.user.username
        dispatched["skip_check"] = req.skip_check
        dispatched["biz_id"] = req.biz_id
        dispatched["native_mcp_tool"] = req.native_mcp_tool
        dispatched["source"] = req.mcp_permission_source
        dispatched["tool_args"] = tool_args
        return {
            "alerts": [{"id": "1001", "alert_name": "High CPU"}],
            "total": 1,
            "is_partial": is_partial,
            "partial_reasons": [{"scopes": ["aggs"]}] if is_partial else [],
        }

    monkeypatch.setattr(obs, "dispatch_tool", fake_dispatch)

    anchor = datetime(2026, 5, 1, 10, 0, 0, tzinfo=timezone.utc)
    session = obs.InlineObservabilitySession(
        user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=2, time_anchor=anchor
    )
    res = session.call(
        "execute_tool",
        {
            "tool_name": "list_alerts",
            "tool_args": {},
            "time_range": {"lookback": 15, "unit": "minutes"},
        },
    )
    assert res["status"] == ("partial_result" if is_partial else "success")
    if is_partial:
        assert res["partial_scopes"] == ["aggs"]
    assert dispatched["tool_args"]["show_aggs"] is False
    assert dispatched["username"] == "alice"
    assert dispatched["skip_check"] is False
    assert dispatched["biz_id"] == 2
    assert dispatched["native_mcp_tool"] == "list_alerts"
    assert dispatched["source"] == "native"
    assert dispatched["tool_args"]["bk_biz_id"] == "2"
    assert dispatched["tool_args"]["end_time"] - dispatched["tool_args"]["start_time"] == 900
    assert perm.checked_queries == ["using_alarm_mcp", "view_event_v2"]


def test_strict_user_iam_denies_when_neither_native_nor_legacy_allowed(monkeypatch, patched_env):
    perm = _FakePermissionClient(allowed_actions=set(), apply_url="https://iam.example.com/apply/view_event")
    monkeypatch.setattr(auth, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))
    dispatch_mock = Mock()
    monkeypatch.setattr(obs, "dispatch_tool", dispatch_mock)

    session = obs.InlineObservabilitySession(user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=2)
    with pytest.raises(obs.InlinePermissionDenied) as exc_info:
        session.call(
            "execute_tool",
            {"tool_name": "list_alerts", "tool_args": {}, "time_range": {"lookback": 10, "unit": "minutes"}},
        )
    assert exc_info.value.action_id == "using_alarm_mcp"
    assert exc_info.value.apply_url == "https://iam.example.com/apply/view_event"
    dispatch_mock.assert_not_called()
    # Both native and legacy were checked strictly
    assert perm.checked_queries == ["using_alarm_mcp", "view_event_v2"]


def test_strict_user_iam_fail_closed_on_iam_outage(monkeypatch, patched_env):
    perm = _FakePermissionClient(raise_on_check=RuntimeError("iam network down"))
    monkeypatch.setattr(auth, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))
    dispatch_mock = Mock()
    monkeypatch.setattr(obs, "dispatch_tool", dispatch_mock)

    session = obs.InlineObservabilitySession(user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=2)
    with pytest.raises(auth.AuthorizationUnavailable):
        session.call(
            "execute_tool",
            {"tool_name": "list_alerts", "tool_args": {}, "time_range": {"lookback": 10, "unit": "minutes"}},
        )
    dispatch_mock.assert_not_called()
    assert perm.checked_queries == []


def test_session_uses_same_grant_as_verified_gateway(monkeypatch, patched_env):
    perm = _FakePermissionClient(allowed_actions={"using_alarm_mcp", "view_event_v2"})
    monkeypatch.setattr(auth, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))
    tool = patched_env.get("list_alerts")
    user = obs.capture_user_context(request=_fake_request())
    with obs.inprocess_request_scope(user, 127) as request:
        session_state = auth.session_permission_state(tool, request, 127)
        request.jwt = SimpleNamespace(is_valid=True, user={"username": user.username, "verified": True})
        gateway_state = auth.permission_state(tool, request, 127)
    assert session_state == gateway_state
    assert session_state["authorization_source"] == "legacy"
    assert perm.checked_queries == ["using_alarm_mcp", "using_alarm_mcp"]


def test_session_respects_native_permission_rollout(monkeypatch, patched_env):
    perm = _FakePermissionClient(allowed_actions={"view_event_v2"})
    monkeypatch.setattr(auth, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))
    tool = replace(patched_env.get("list_alerts"), native_permission=None)
    user = obs.capture_user_context(request=_fake_request())
    with obs.inprocess_request_scope(user, 127) as request:
        state = auth.session_permission_state(tool, request, 127)
    assert state["state"] == "missing"
    assert perm.checked_queries == ["using_alarm_mcp"]


def test_readonly_filter_blocks_mutation_and_export_tools(monkeypatch, patched_env):
    perm = _FakePermissionClient(
        allowed_actions={"view_event_v2", "explore_metric_v2", "view_business_v2", "manage_downtime_v2"}
    )
    monkeypatch.setattr(auth, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))

    session = obs.InlineObservabilitySession(user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=2)
    catalog = session.call("lookup_tool", {})
    names = {item["name"] for item in catalog["tools"]}
    assert "list_alerts" in names
    assert "find_metrics" in names
    assert "create_alarm_shield" not in names
    assert "export_profile_pprof" not in names

    with pytest.raises(obs.InlineObservabilityError) as err:
        session.call("execute_tool", {"tool_name": "create_alarm_shield", "tool_args": {}})
    assert err.value.code == "tool_not_available_as_readonly"

    with pytest.raises(obs.InlineObservabilityError) as err2:
        session.call("execute_tool", {"tool_name": "export_profile_pprof", "tool_args": {}})
    assert err2.value.code == "tool_not_available_as_readonly"


def test_security_guards_reject_cross_biz_internal_fields_confirm_and_manual_timestamps(monkeypatch, patched_env):
    perm = _FakePermissionClient(allowed_actions={"view_event_v2"})
    monkeypatch.setattr(auth, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))
    session = obs.InlineObservabilitySession(user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=2)

    with pytest.raises(obs.InlineObservabilityError) as e1:
        session.call(
            "execute_tool",
            {
                "tool_name": "list_alerts",
                "tool_args": {"bk_biz_id": "999"},
                "time_range": {"lookback": 5, "unit": "minutes"},
            },
        )
    assert e1.value.code == "cross_business_query_rejected"

    with pytest.raises(obs.InlineObservabilityError) as e2:
        session.call(
            "execute_tool",
            {
                "tool_name": "list_alerts",
                "tool_args": {"bk_username": "admin"},
                "time_range": {"lookback": 5, "unit": "minutes"},
            },
        )
    assert e2.value.code == "internal_fields_forbidden"

    with pytest.raises(obs.InlineObservabilityError) as e3:
        session.call(
            "execute_tool",
            {
                "tool_name": "list_alerts",
                "tool_args": {"confirm": True},
                "time_range": {"lookback": 5, "unit": "minutes"},
            },
        )
    assert e3.value.code == "confirmation_not_allowed_by_readonly_schema"

    with pytest.raises(obs.InlineObservabilityError) as e4:
        session.call("execute_tool", {"tool_name": "list_alerts", "tool_args": {"start_time": 1, "end_time": 2}})
    assert e4.value.code == "use_time_range_instead_of_manual_timestamps"

    with pytest.raises(obs.InlineObservabilityError) as e5:
        session.call(
            "execute_tool",
            {"tool_name": "list_alerts", "tool_args": {}, "time_range": {"lookback": 48, "unit": "hours"}},
        )
    assert e5.value.code == "query_time_span_exceeded"

    with pytest.raises(obs.InlineObservabilityError) as e6:
        session.call(
            "execute_tool",
            {
                "tool_name": "list_alerts",
                "tool_args": {"page_size": 500},
                "time_range": {"lookback": 10, "unit": "minutes"},
            },
        )
    assert e6.value.code == "query_limit_exceeds_100"


def test_row_keyword_filtering_and_evidence_ref_recording(monkeypatch, patched_env):
    fake_hermes = types.ModuleType("hermes_core")
    fake_hermes.HermesTool = lambda **kwargs: SimpleNamespace(**kwargs)
    monkeypatch.setitem(sys.modules, "hermes_core", fake_hermes)

    perm = _FakePermissionClient(allowed_actions={"explore_metric_v2"})
    monkeypatch.setattr(auth, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))
    monkeypatch.setattr(
        obs,
        "dispatch_tool",
        lambda name, args: [
            {"metric": "cpu_usage", "desc": "CPU utilization"},
            {"metric": "mem_used", "desc": "Memory bytes"},
        ],
    )

    store = TurnEvidenceStore(session_code="s-inline", username="alice", bk_biz_id=2)
    tools = obs.build_inline_observability_tools(bk_biz_id=2, evidence_store=store, request=_fake_request())
    by_name = {t.name: t for t in tools}
    assert set(by_name) == obs.INLINE_OBSERVABILITY_TOOL_NAMES

    res = by_name["execute_tool"].handler(tool_name="find_metrics", tool_args={}, row_keyword="cpu")
    assert res["status"] == "success"
    assert res["host_filter"] == {"row_keyword": "cpu", "matched_rows": 1, "upstream_rows": 2}
    assert len(res["data"]) == 1
    assert res["result_ref"].startswith("ev-")
    evidence = store.get(res["result_ref"])
    assert evidence is not None
    assert evidence["tool_name"] == "find_metrics"
    assert len(evidence["data"]) == 1

    perm.allowed_actions.clear()
    denied = by_name["execute_tool"].handler(tool_name="find_metrics", tool_args={}, row_keyword="cpu")
    assert denied["error"] == "permission_denied"
    assert "result_ref" not in denied


def test_build_inline_tools_skips_when_user_unauthenticated(monkeypatch):
    fake_hermes = types.ModuleType("hermes_core")
    fake_hermes.HermesTool = lambda **kwargs: SimpleNamespace(**kwargs)
    monkeypatch.setitem(sys.modules, "hermes_core", fake_hermes)

    anon_req = _fake_request(user=_fake_user(username="", is_authenticated=False))
    assert obs.build_inline_observability_tools(bk_biz_id=2, request=anon_req) == []


@pytest.mark.parametrize("allowed", [False, True])
def test_diagnosis_checks_current_user_before_reading_alert(monkeypatch, patched_env, allowed):
    from kernel_api.unified_mcp import registry

    sdk = types.ModuleType("hermes_core")
    sdk.HermesTool = lambda **kwargs: SimpleNamespace(**kwargs)
    monkeypatch.setitem(sys.modules, "hermes_core", sdk)
    monkeypatch.setattr(obs, "get_request", lambda peaceful: _fake_request())
    tool = _sample_readonly_tool(name="get_alert_info")
    monkeypatch.setattr(registry, "get_tool_registry", lambda: _FakeRegistry([tool]))
    perm = _FakePermissionClient(allowed_actions={tool.iam_action} if allowed else set())
    monkeypatch.setattr(auth, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))
    loader = Mock(return_value={"status": "not_found"})
    monkeypatch.setattr(tool_presentation, "load_and_project_alert_diagnosis", loader)
    collector = TurnPublicationCollector(session_code="synthetic", username="alice", bk_biz_id=127)

    handler = next(
        tool.handler
        for tool in tool_presentation.build_generative_ui_tools(collector)
        if tool.name == "publish_alert_diagnosis"
    )
    result = json.loads(asyncio.run(handler(alert_id="123")))
    if allowed:
        assert result["error"] == "not_found"
        assert callable(loader.call_args.kwargs["resource_permission"])
        loader.assert_called_once_with(
            resource_permission=ANY,
            alert_id="123",
            bk_biz_id=127,
            components=["report"],
            username="alice",
            tenant_id="default",
        )
    else:
        assert result["error"] == "permission_denied"
        loader.assert_not_called()


def test_run_sync_with_timeout_isolates_hanging_calls():
    unblock = threading.Event()
    try:
        timed_out, val = run_sync_with_timeout(lambda: unblock.wait(timeout=5), timeout=0.05)
        assert timed_out is True
        assert val is None

        # Subsequent fast call succeeds immediately without being starved by a fixed pool
        started = time.monotonic()
        timed_out2, val2 = run_sync_with_timeout(lambda: "fast-ok", timeout=1.0)
        assert timed_out2 is False
        assert val2 == "fast-ok"
        assert time.monotonic() - started < 0.5
    finally:
        unblock.set()


def test_short_alert_id_skips_es_lookup_and_uses_standalone_when_mock_enabled(monkeypatch):
    monkeypatch.setattr(settings, "AI_WHALE_ALERT_ANALYSIS_MOCK_ENABLED", True, raising=False)

    get_mock = Mock(side_effect=AssertionError("AlertDocument.mget should not be called for short alert IDs"))
    docs = types.ModuleType("bkmonitor.documents")
    docs.AlertDocument = SimpleNamespace(mget=get_mock)
    docs.IncidentDocument = SimpleNamespace()
    resources = types.ModuleType("monitor_web.incident.resources")
    resources.IncidentBaseResource = SimpleNamespace()
    monkeypatch.setitem(sys.modules, docs.__name__, docs)
    monkeypatch.setitem(sys.modules, resources.__name__, resources)

    monkeypatch.setattr(
        "ai_agent.services.alert_diagnosis_cards._fetch_standalone_alert_analysis",
        lambda **kwargs: {
            "status": "ready",
            "cards": [{"card_type": "alert_conclusion", "title": "t", "data": {}}],
            "missing_panels": [],
            "running_panels": [],
            "is_mock": True,
        },
    )

    res = load_and_project_alert_diagnosis(
        tenant_id="default", alert_id="123", bk_biz_id=2, components=["report"], username="alice"
    )
    assert res["status"] == "ready"
    assert res["is_mock"] is True
    get_mock.assert_not_called()


def test_runtime_system_prompt_includes_inline_mcp_discipline_when_execute_tool_mounted():
    prompt = tool_presentation.build_runtime_system_prompt(
        bk_biz_id=2, mounted_tool_names={"lookup_tool", "execute_tool"}
    )
    assert "lookup_tool_schema" in prompt
    assert "time_range" in prompt
    assert "permission_denied" in prompt
    assert "按语义空行分段" in prompt
    assert "并列多项必用短列表结构化" in prompt
    assert "密排文字墙" in prompt


@pytest.mark.parametrize("bad_field", ["id", "tenant", "missing_tenant", "missing_biz", "empty", "ambiguous", "error"])
def test_alert_lookup_rejects_unverified_documents(monkeypatch, bad_field):
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", True, raising=False)
    monkeypatch.setattr(settings, "AI_WHALE_ALERT_ANALYSIS_MOCK_ENABLED", False, raising=False)
    doc = SimpleNamespace(
        id="17000000002" if bad_field == "id" else "17000000001",
        bk_tenant_id={"tenant": "other", "missing_tenant": None}.get(bad_field, "demo"),
        event=SimpleNamespace(bk_biz_id=None if bad_field == "missing_biz" else 7),
    )
    read = Mock(return_value={"empty": [], "ambiguous": [doc, doc]}.get(bad_field, [doc]))
    if bad_field == "error":
        read.side_effect = RuntimeError
    monkeypatch.setitem(sys.modules, "bkmonitor.documents", SimpleNamespace(AlertDocument=SimpleNamespace(mget=read)))
    fetch = Mock()
    monkeypatch.setattr("ai_agent.services.alert_diagnosis_cards._fetch_standalone_alert_analysis", fetch)

    result = load_and_project_alert_diagnosis(
        tenant_id="demo", alert_id="17000000001", bk_biz_id=7, components=["report"], username="alice"
    )
    assert result["status"] == {
        "empty": "not_found",
        "ambiguous": "alert_lookup_failed",
        "error": "alert_lookup_failed",
    }.get(bad_field, "permission_denied")
    assert "alert_summary" not in result
    fetch.assert_not_called()


def test_ready_standalone_analysis_does_not_read_or_authorize_linked_incident(monkeypatch):
    status = "ready"
    docs = types.ModuleType("bkmonitor.documents")
    docs.AlertDocument = SimpleNamespace(
        mget=Mock(
            return_value=[
                SimpleNamespace(
                    id="17000000001", bk_tenant_id="default", event=SimpleNamespace(bk_biz_id=127), incident_id=81
                )
            ]
        )
    )
    docs.IncidentDocument = SimpleNamespace(get=Mock(side_effect=AssertionError("unexpected incident read")))
    resources = types.ModuleType("monitor_web.incident.resources")
    resources.IncidentBaseResource = SimpleNamespace()
    monkeypatch.setitem(sys.modules, docs.__name__, docs)
    monkeypatch.setitem(sys.modules, resources.__name__, resources)
    guard = Mock(side_effect=AssertionError("unexpected incident permission check"))
    monkeypatch.setattr(auth, "ensure_session_monitor_business_permission", guard)
    fetch = Mock(return_value={"status": status, "is_mock": False, "source_type": "alert_analysis"})
    monkeypatch.setattr("ai_agent.services.alert_diagnosis_cards._fetch_standalone_alert_analysis", fetch)
    check = Mock()
    result = load_and_project_alert_diagnosis(
        resource_permission=check,
        tenant_id="default",
        alert_id="17000000001",
        bk_biz_id=127,
        components=["report"],
        username="alice",
    )
    assert result["status"] == status
    fetch.assert_called_once_with(
        resource_permission=check,
        alert_id="17000000001",
        bk_biz_id=127,
        components=["report"],
        username="alice",
        member_lookup=ANY,
    )
    guard.assert_not_called()
    docs.IncidentDocument.get.assert_not_called()
    assert ("alert_summary" in result) == (status != "permission_denied")


@pytest.mark.parametrize("mock_enabled", [False, True])
def test_standalone_query_rejects_unrequested_mock_results(monkeypatch, mock_enabled):
    from ai_agent.services import alert_diagnosis_cards as cards

    monkeypatch.setattr(settings, "AI_WHALE_ALERT_ANALYSIS_MOCK_ENABLED", mock_enabled, raising=False)
    api = SimpleNamespace(bk_incident=SimpleNamespace(get_alert_analysis_result=Mock(return_value={"is_mock": True})))
    resource = types.ModuleType("core.drf_resource")
    resource.api = api
    monkeypatch.setitem(sys.modules, "core.drf_resource", resource)
    project = Mock(return_value={"status": "ready", "is_mock": True})
    monkeypatch.setattr(cards, "project_alert_analysis_result", project)
    result = cards._fetch_standalone_alert_analysis(
        alert_id="17000000001", bk_biz_id=127, components=["report"], username="alice"
    )
    assert result["status"] == ("ready" if mock_enabled else "unexpected_mock_result")
    assert project.call_count == int(mock_enabled)
    assert api.bk_incident.get_alert_analysis_result.call_args.kwargs.get("mock", False) is mock_enabled


_UNREADY_ANALYSIS_STATUSES = [
    "no_precomputed_analysis",
    "analysis_task_missing",
    "alert_analysis_timeout",
    "alert_analysis_upstream_error",
    "permission_denied",
    "unexpected_mock_result",
    "running",
    "alert_analysis_failed",
]


@pytest.mark.parametrize("status", _UNREADY_ANALYSIS_STATUSES)
def test_alert_diagnosis_uses_only_standalone_result_even_for_linked_alerts(monkeypatch, status):
    docs = types.ModuleType("bkmonitor.documents")
    docs.AlertDocument = SimpleNamespace(
        mget=Mock(
            return_value=[
                SimpleNamespace(
                    id="17000000001", bk_tenant_id="default", event=SimpleNamespace(bk_biz_id=127), incident_id=81
                )
            ]
        )
    )
    docs.IncidentDocument = Mock()
    monkeypatch.setitem(sys.modules, docs.__name__, docs)
    standalone = Mock(return_value={"status": status})
    monkeypatch.setattr("ai_agent.services.alert_diagnosis_cards._fetch_standalone_alert_analysis", standalone)

    args = {"alert_id": "17000000001", "bk_biz_id": 127, "components": ["report"], "username": "alice"}
    result = load_and_project_alert_diagnosis(tenant_id="default", **args)
    assert result["status"] == status
    assert ("alert_summary" in result) == (status != "permission_denied")
    standalone.assert_called_once_with(**args, member_lookup=ANY, resource_permission=None)
    docs.IncidentDocument.get.assert_not_called()
    assert (
        load_and_project_alert_diagnosis(tenant_id="default", **{**args, "bk_biz_id": 128})["status"]
        == "permission_denied"
    )
    assert standalone.call_count == 1


@pytest.mark.parametrize(
    "raw",
    [
        {"is_mock": True},
        {"is_mock": "true"},
        {"is_mock": "false"},
        {"is_mock": 1},
        {"is_mock": 0},
        {"is_mock": None},
        {"source": {"type": "mock"}},
        {"is_mock": False, "source": {"type": "mock"}},
    ],
)
def test_real_query_rejects_invalid_or_conflicting_mock_markers_without_projection(monkeypatch, raw):
    from ai_agent.services import alert_diagnosis_cards as cards

    monkeypatch.setattr(settings, "AI_WHALE_ALERT_ANALYSIS_MOCK_ENABLED", False, raising=False)
    resource = types.ModuleType("core.drf_resource")
    resource.api = SimpleNamespace(bk_incident=SimpleNamespace(get_alert_analysis_result=Mock(return_value=raw)))
    monkeypatch.setitem(sys.modules, resource.__name__, resource)
    project = Mock(side_effect=AssertionError("Rejected content must not be projected"))
    monkeypatch.setattr(cards, "project_alert_analysis_result", project)
    result = cards._fetch_standalone_alert_analysis(alert_id="17000000001", bk_biz_id=127, components=["report"])
    assert result["status"] == "unexpected_mock_result"
    assert "cards" not in result
    project.assert_not_called()


def test_real_query_accepts_explicit_non_mock_result(monkeypatch):
    from ai_agent.services import alert_diagnosis_cards as cards

    monkeypatch.setattr(settings, "AI_WHALE_ALERT_ANALYSIS_MOCK_ENABLED", False, raising=False)
    raw = {"is_mock": False, "source": {"type": "alert_analysis"}}
    resource = types.ModuleType("core.drf_resource")
    resource.api = SimpleNamespace(bk_incident=SimpleNamespace(get_alert_analysis_result=Mock(return_value=raw)))
    monkeypatch.setitem(sys.modules, resource.__name__, resource)
    project = Mock(return_value={"status": "ready", "is_mock": False})
    monkeypatch.setattr(cards, "project_alert_analysis_result", project)
    check = Mock()
    result = cards._fetch_standalone_alert_analysis(
        resource_permission=check, alert_id="17000000001", bk_biz_id=127, components=["report"]
    )
    assert result["status"] == "ready"
    project.assert_called_once_with(
        raw, components=["report"], alert_id="17000000001", member_lookup=None, resource_permission=check
    )


@pytest.mark.parametrize(
    "status, expected",
    [
        ("pending", "running"),
        ("running", "running"),
        ("not_found", "no_precomputed_analysis"),
        ("failed", "alert_analysis_failed"),
        ("unknown", "alert_analysis_upstream_error"),
        (None, "alert_analysis_upstream_error"),
        ("succeeded", "ready"),
    ],
)
def test_legacy_result_without_mock_marker_keeps_status_and_cards(monkeypatch, status, expected):
    from ai_agent.services import alert_diagnosis_cards as cards

    monkeypatch.setattr(settings, "AI_WHALE_ALERT_ANALYSIS_MOCK_ENABLED", False, raising=False)
    raw = {"status": status} if status else {}
    if status == "succeeded":
        raw["analysis"] = {"alert_summary": {"alert_cause_reason": "Synthetic cause"}}
    resource = types.ModuleType("core.drf_resource")
    resource.api = SimpleNamespace(bk_incident=SimpleNamespace(get_alert_analysis_result=Mock(return_value=raw)))
    monkeypatch.setitem(sys.modules, resource.__name__, resource)
    result = cards._fetch_standalone_alert_analysis(alert_id="17000000001", bk_biz_id=127, components=["report"])
    assert result["status"] == expected
    if status == "succeeded":
        assert result["is_mock"] is False
        assert result["source_type"] == "alert_analysis"
        assert [card["card_type"] for card in result["cards"]] == ["alert_conclusion"]
    else:
        assert not result.get("cards")


def test_unavailable_authorization_stops_retries_in_this_turn_only(monkeypatch, patched_env):
    calls = []

    def unavailable(*args, **kwargs):
        calls.append(1)
        raise obs.AuthorizationUnavailable()

    monkeypatch.setattr(obs, "session_permission_state", unavailable)
    args = {"tool_name": "list_alerts", "tool_args": {}, "time_range": {"lookback": 5, "unit": "minutes"}}
    for expected in (1, 2):
        session = obs.InlineObservabilitySession(
            user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=7
        )
        for _ in range(2):
            with pytest.raises(obs.AuthorizationUnavailable):
                session.call("execute_tool", args)
        assert len(calls) == expected


def test_log_column_projection_preserves_full_evidence_and_total():
    source = {"data": {"list": [{"body": "retry", "__index": "sample"}], "total": 7}}
    projected = obs._project_log_columns(source, {"keep_columns": ["body"]})
    assert projected == {"data": {"list": [{"body": "retry"}], "total": 7}}
    assert obs._project_log_columns(source, {}) is source
    assert source["data"]["list"][0]["__index"] == "sample"


def test_diagnostic_query_retains_bound_template_and_roundtrips_alert_window(monkeypatch, patched_env):
    start = 1700000000
    segments = [{"start_time": start, "end_time": start + 300}, {"start_time": start, "end_time": start + 90000}]
    template = {"promql": 'sum(sample{node="one"})', "recommended_step": "1m"}
    candidate = {"metric_id": "sample", "scope": "entity", "entity_ref": "chosen", "templates": [template]}
    raw = {
        "mode": "diagnostic",
        "branch": "alert_only",
        "alert": {"analysis_window": {"segments": segments}},
        "trigger_metrics": {"items": [candidate]},
        "alert_object_metrics": {"items": [{"dimensions": ["dimension"] * 1000}]},
        "probe_status": "not_probed",
    }
    view = tool_presentation.bound_tool_result_for_model({"tool_name": "find_metrics", "data": raw}, limit=1200)
    assert view["truncated"] and view["data"]["probe_status"] == "not_probed"
    assert view["data"]["trigger_metrics"]["items"] == [candidate]
    first, invalid = view["data"]["alert"]["analysis_window"]["segments"]
    assert "time_range" not in segments[0] and "time_range" not in invalid
    metric = _sample_readonly_tool(name="execute_range_query", category="metrics")
    monkeypatch.setattr(obs, "get_tool_registry", lambda: _FakeRegistry([metric]))
    auth_check = Mock(return_value={"state": "granted", "authorization_source": "native", "matched_action_id": "read"})
    monkeypatch.setattr(obs, "session_permission_state", auth_check)
    dispatch = Mock(return_value={"series": []})
    monkeypatch.setattr(obs, "dispatch_tool", dispatch)
    session = obs.InlineObservabilitySession(user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=7)
    result = session.call(
        "execute_tool",
        {
            "tool_name": metric.name,
            "time_range": first["time_range"],
            "tool_args": {"promql": template["promql"], "step": "1m"},
        },
    )
    params = dispatch.call_args.args[1]
    assert auth_check.call_count == dispatch.call_count == 1
    assert params["start_time"] == start and params["end_time"] == start + 300
    assert params["promql"] == template["promql"] and result["data"] == {"series": []}


def test_search_logs_reports_only_upstream_filters_and_preserves_page_scope(monkeypatch, patched_env):
    tool = _sample_readonly_tool(name="search_logs", category="log")
    monkeypatch.setattr(obs, "get_tool_registry", lambda: _FakeRegistry([tool]))
    monkeypatch.setattr(
        obs,
        "session_permission_state",
        lambda *a, **kw: {"state": "granted", "authorization_source": "native", "matched_action_id": "read"},
    )
    dispatch = Mock(return_value={"list": [{"body": "one"}, {"body": "two"}], "total": 12})
    monkeypatch.setattr(obs, "dispatch_tool", dispatch)
    session = obs.InlineObservabilitySession(user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=7)
    args = {
        "tool_name": "search_logs",
        "row_keyword": "one",
        "tool_args": {"index_set_id": 3, "query_string": "error"},
        "time_range": {"lookback": 10, "unit": "minutes"},
    }
    keyword = session.call("execute_tool", args)
    assert keyword["host_evidence"]["structured_filter_fields"] == []
    assert keyword["host_evidence"]["reported_total"] == 12 and keyword["host_filter"]["matched_rows"] == 1
    args["tool_args"]["conditions"] = {
        "field_list": [{"field_name": "level", "op": "eq", "value": ["error"]}],
        "condition_list": [],
    }
    result = session.call("execute_tool", args)
    assert result["host_evidence"]["structured_filter_fields"] == ["level"]
    assert dispatch.call_args.args[1]["conditions"] == args["tool_args"]["conditions"]

    dispatch.return_value = {"list": [{"body": "one"}], "total": 10_000}
    capped = session.call("execute_tool", args)["host_evidence"]
    assert capped["reported_total"] == 10_000 and "上限" in capped["total_scope"]
    dispatch.return_value["total_exact"] = True
    assert "上限" not in session.call("execute_tool", args)["host_evidence"]["total_scope"]


def _trend_alert():
    config = {
        "bk_biz_id": 7,
        "data_source_label": "custom",
        "data_type_label": "time_series",
        "table": "units.__default__",
        "metrics": [{"alias": "a", "field": "load", "method": "SUM"}],
        "group_by": ["node"],
        "where": [{"key": "node", "method": "eq", "value": ["sample"]}],
        "interval": 60,
    }
    return {
        "id": "42",
        "bk_biz_id": 7,
        "begin_time": 1700000000,
        "end_time": 1700000120,
        "graph_panel": {"type": "graph", "targets": [{"data": {"expression": "a", "query_configs": [config]}}]},
    }


def test_trend_requires_exact_intent_and_reproducible_chart(settings):
    settings.USE_TZ = True
    from ai_agent.services.alert_metric_query import alert_metric_query, trend_alert_id

    assert trend_alert_id("查看告警 42 的指标趋势") == "42"
    assert trend_alert_id("查看告警 42 的指标趋势并对比昨日") is None
    alert = _trend_alert()
    assert alert_metric_query(alert, alert_id="43", bk_biz_id=7) is None
    assert alert_metric_query(alert, alert_id="42", bk_biz_id=8) is None
    for key in ("truncated", "is_partial", "hide_graph"):
        assert alert_metric_query({**alert, key: True}, alert_id="42", bk_biz_id=7) is None
    for update in (
        {"functions": ["rate"]},
        {"bk_biz_id": 8},
        {"group_by": ["zone"]},
        {"where": [{"key": "node", "method": "eq", "value": ["__BKMONITOR_ALL__"]}]},
        {"interval": 0},
        {"offset": 60},
        {"where": [{"key": "node", "method": "eq", "condition": "or", "value": ["a"]}]},
    ):
        alert = _trend_alert()
        alert["graph_panel"]["targets"][0]["data"]["query_configs"][0].update(update)
        assert alert_metric_query(alert, alert_id="42", bk_biz_id=7) is None
    alert = _trend_alert()
    alert["end_time"] += 86400
    assert alert_metric_query(alert, alert_id="42", bk_biz_id=7) is None


@pytest.mark.parametrize(
    "case",
    [
        "success",
        "empty",
        "missing",
        "partial",
        "truncated",
        "aligned",
        "outside",
        "conflict",
        "gap",
        "compressed_gap",
        "compare",
        "compare_missing",
        "compare_groups",
        "compare_denied",
        "get_alert_info",
        "execute_range_query",
    ],
)
def test_trend_stream_reauthorizes_each_read_and_publishes_once(settings, monkeypatch, case):
    settings.USE_TZ = True
    from ai_agent.services import agui_api, hermes_executor
    from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY
    from ai_agent.tests.test_generative_ui import _fake_api, _install_fake_hermes

    _install_fake_hermes(monkeypatch)
    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    settings.AI_WHALE_GENERATIVE_UI_COMPONENT_PREFIX = "alert"
    settings.BK_IAM_SYSTEM_ID = "sample"
    monkeypatch.setattr(hermes_executor, "require_runtime", lambda: None)
    monkeypatch.setattr(hermes_executor.HermesChatExecutor, "prepare", lambda self: pytest.fail("unexpected model"))
    user = obs.capture_user_context(request=_fake_request())
    monkeypatch.setattr(obs, "capture_user_context", lambda **kwargs: user)
    registry = _FakeRegistry(
        [
            _sample_readonly_tool("get_alert_info", with_time_range=False, extra_props={"id": {"type": "string"}}),
            _sample_readonly_tool(
                "execute_range_query",
                category="metrics",
                extra_props={"promql": {"type": "string"}, "step": {"type": "string"}},
            ),
        ]
    )
    monkeypatch.setattr(obs, "get_tool_registry", lambda: registry)
    monkeypatch.setattr(obs, "_action_display_name", lambda action: action)
    checks = []

    denied = "execute_range_query" if case == "compare_denied" else case

    def permission(tool, request, biz, *args, **kwargs):
        assert request.user.username == "alice" and biz == 7
        if tool.name == "execute_range_query":
            assert args[0]["promql"] == 'sum by (node) (custom:units:__default__:load{node="sample"})'
            assert args[0]["step"] == ("10s" if case == "compressed_gap" else "60s")
        checks.append(tool.name)
        return {
            "state": "missing" if tool.name == denied else "granted",
            "authorization_source": "native",
            "matched_action_id": "read",
        }

    monkeypatch.setattr(obs, "session_permission_state", permission)
    series = [] if case == "empty" else [{"target": "series", "datapoints": [[9, 1700000040], [0, 1700000100]]}]
    if case == "missing":
        series[0]["datapoints"] = [[None, 1700000040]]
    elif case == "aligned":
        series[0]["datapoints"] = [
            [99, 1699999980000],
            [0, 1700000100],
            [9, 1700000040],
            [9, 1700000040000],
            [87, 1700000120],
        ]
    elif case == "outside":
        series[0]["datapoints"] = [[99, 1699999980], [87, 1700000120]]
    elif case == "conflict":
        series[0]["datapoints"].append([8, 1700000040])
    elif case == "gap":
        series[0]["datapoints"].append([None, 1700000090])
    if case in ("aligned", "compare", "compare_groups"):
        series[0]["thresholds"] = [{"yAxis": 5}]
        series[0]["unit"] = "Time||ms"
    if case == "compare_groups":
        series.append({"target": "other", "datapoints": [[12, 1700000040]], "thresholds": [{"yAxis": 5}]})
    alert = _trend_alert()
    if case == "compressed_gap":
        alert.update(begin_time=1700000040, end_time=1700000110)
        alert["graph_panel"]["targets"][0]["data"]["query_configs"][0]["interval"] = 10
        series[0]["datapoints"].insert(1, [None, 1700000090])
    alert["description"] = "x" * 30000
    alert["latest_time"] = 1700000040
    dispatch = Mock(return_value=alert)
    graph = Mock(return_value={"series": series, "is_partial": case == "partial", "truncated": case == "truncated"})
    monkeypatch.setattr(obs, "_read_alert_graph", graph)
    monkeypatch.setattr(obs, "dispatch_tool", dispatch)
    question = "告警 42 的峰值和触发阈值相差多少？" if case.startswith("compare") else "查看告警 42 的指标趋势"
    rows = [{"role": "user", "content": question, "property": {"turn_id": "trend"}}]
    interface = Mock()
    interface.iter_chat_session_contents.return_value = rows
    interface.api_client.api = _fake_api(rows)
    history, run = agui_api.prepare_history(interface, "session", "alice", bk_biz_id=7)
    response = hermes_executor.create_chat_completion(
        interface,
        session_code="session",
        execute_kwargs={"stream": True},
        agent_code="agent",
        username="alice",
        temperature=0,
        switch_agent_by_scene=False,
        agui_history=history,
        agui_run=run,
        bk_biz_id=7,
    )
    frames = [json.loads(line[6:]) for line in response.streaming_content if line.startswith(b"data: ")]
    assert frames[-1]["type"] == "RUN_FINISHED"
    assert checks == (["get_alert_info"] if case == "get_alert_info" else ["get_alert_info", "execute_range_query"])
    assert [call.args[0] for call in dispatch.call_args_list] == (
        [] if case == "get_alert_info" else ["get_alert_info"]
    )
    answer = rows[-1]["content"]
    if denied in checks:
        graph.assert_not_called()
        assert "权限" in answer
        assert set(rows[-1]["property"].get("extra", {})) <= {"evidence_scopes"}
        return
    expected_end = 1700000110 if case == "compressed_gap" else 1700000160
    graph.assert_called_once_with(alert_id="42", bk_biz_id=7, start_time=1700000040, end_time=expected_end)
    if case.startswith("compare"):
        assert "generative_ui" not in answer and set(rows[-1]["property"]["extra"]) == {"evidence_scopes"}
        if case == "compare_groups":
            assert "分组" in answer and "高出" not in answer
        elif case == "compare_missing":
            assert "无法计算差值" in answer and "高出" not in answer
        else:
            assert "静态阈值为 5，峰值高出 4" in answer
            assert frames[-2]["name"] == "monitor.report_suggestions"
            assert question not in frames[-2]["value"]["questions"]
        return
    if case in ("empty", "missing", "partial", "truncated", "outside", "conflict"):
        assert "无法确认峰值" in answer and set(rows[-1]["property"]["extra"]) == {"evidence_scopes"}
        return
    assert frames[-2]["name"] == "monitor.report_suggestions"
    assert frames[-2]["value"]["questions"][0] == "查看告警 42 的时间线"
    assert all("触发阈值" not in q for q in frames[-2]["value"]["questions"])
    assert ("静态阈值为 5，峰值高出 4" in answer) == (case == "aligned")
    assert ("单位 ms" in answer) == (case == "aligned")
    assert "2 个有效采样点" in answer
    assert "峰值为 9（2023-11-15 06:14:00）" in answer and "最后一个有效值为 0（2023-11-15 06:15:00）" in answer
    assert "对应的采样值为 9" in answer
    assert ("曲线有缺测" in answer) == (case in ("gap", "compressed_gap"))
    if case in ("aligned", "compressed_gap"):
        block = next(f["delta"] for f in frames if "```generative_ui" in f.get("delta", ""))
        card = json.loads(block.split("```generative_ui")[1].split("```")[0])["elements"]["card"]
        result = card["props"]["data"]["result"]
        if case == "compressed_gap":
            assert "缺测（5 个点）" in answer and "含 5 个缺测点" in result["title"]
            assert [row["datapoints"] for row in result["series"]] == [[[9, 1700000040000]], [[0, 1700000100000]]]
        else:
            assert "排除" in answer and len(series[0]["datapoints"]) == 5
            assert "单位 ms" in result["title"]
            assert result["series"][0]["datapoints"] == [[9, 1700000040000], [0, 1700000100000]]
    assert len(rows[-1]["property"]["extra"][GENERATIVE_UI_EXTRA_KEY]) == 1


def test_metadata_unavailable_stops_sql_and_preserves_reason(monkeypatch):
    tool = _sample_readonly_tool("execute_sql_query", category="metrics", with_time_range=False)
    monkeypatch.setattr(obs, "get_tool_registry", lambda: _FakeRegistry([tool]))
    auth_check = Mock(side_effect=obs.AuthorizationUnavailable("private details", code="bkbase_metadata_unavailable"))
    monkeypatch.setattr(obs, "session_permission_state", auth_check)
    session = obs.InlineObservabilitySession(user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=7)
    for _ in range(2):
        with pytest.raises(obs.AuthorizationUnavailable) as error:
            session.call("execute_tool", {"tool_name": tool.name, "tool_args": {}})
        result = obs._format_inline_error(error.value, tool.name)
        assert result["error"] == "bkbase_metadata_unavailable" and "未执行 SQL" in result["message"]
        assert "private details" not in str(result)
    assert auth_check.call_count == 1


@pytest.mark.parametrize("case", ["success", "after_trend", "denied", "wrong_id", "wrong_biz", "partial", "truncated"])
def test_timeline_stream_reads_only_current_authorized_alert(settings, monkeypatch, case):
    from ai_agent.services import agui_api, hermes_executor, prompt_suggestions
    from ai_agent.tests.test_generative_ui import _fake_api, _install_fake_hermes

    _install_fake_hermes(monkeypatch)
    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    settings.BK_IAM_SYSTEM_ID = "sample"
    monkeypatch.setattr(hermes_executor, "require_runtime", lambda: None)
    monkeypatch.setattr(hermes_executor.HermesChatExecutor, "prepare", lambda self: pytest.fail("unexpected model"))
    user = obs.capture_user_context(request=_fake_request())
    monkeypatch.setattr(obs, "capture_user_context", lambda **kwargs: user)
    tool = _sample_readonly_tool("get_alert_info", with_time_range=False, extra_props={"id": {"type": "string"}})
    monkeypatch.setattr(obs, "get_tool_registry", lambda: _FakeRegistry([tool]))
    monkeypatch.setattr(obs, "_action_display_name", lambda action: action)
    permission = Mock(
        return_value={
            "state": "missing" if case == "denied" else "granted",
            "authorization_source": "native",
            "matched_action_id": "read",
        }
    )
    monkeypatch.setattr(obs, "session_permission_state", permission)
    dispatch = Mock(
        return_value={
            "id": "43" if case == "wrong_id" else "42",
            "bk_biz_id": 8 if case == "wrong_biz" else 7,
            "status": "RECOVERED",
            "begin_time": 1700000000,
            "end_time": 1700000120,
            "duration": "1m 20s",
            "is_partial": case == "partial",
            "truncated": case == "truncated",
            "private": "never-copy",
        }
    )
    monkeypatch.setattr(obs, "dispatch_tool", dispatch)
    previous = "42" if case == "after_trend" else "43"
    rows = [
        {"role": "user", "content": f"查看告警 {previous} 的指标趋势", "property": {"turn_id": "prior"}},
        {"role": "assistant", "content": "旧回答"},
        {"role": "user", "content": "查看告警 42 的时间线", "property": {"turn_id": "timeline"}},
    ]
    interface = Mock()
    interface.iter_chat_session_contents.return_value = rows
    interface.api_client.api = _fake_api(rows)
    history, run = agui_api.prepare_history(interface, "session", "alice", bk_biz_id=7)
    response = hermes_executor.create_chat_completion(
        interface,
        session_code="session",
        execute_kwargs={"stream": True},
        agent_code="agent",
        username="alice",
        temperature=0,
        switch_agent_by_scene=False,
        agui_history=history,
        agui_run=run,
        bk_biz_id=7,
    )
    assert not dispatch.called
    frames = [json.loads(line[6:]) for line in response.streaming_content if line.startswith(b"data: ")]
    assert frames[-1]["type"] == "RUN_FINISHED"
    assert "never-copy" not in str(frames) + str(rows)
    assert permission.call_count == 1
    assert permission.call_args.args[1].user.username == "alice" and permission.call_args.args[2] == 7
    if case == "denied":
        dispatch.assert_not_called()
        assert "无权" in rows[-1]["content"]
    else:
        assert dispatch.call_count == 1
        assert dispatch.call_args.args[0] == "get_alert_info" and dispatch.call_args.args[1]["id"] == "42"
    if case not in ("success", "after_trend"):
        assert "已恢复" not in rows[-1]["content"] and not any(f["type"] == "CUSTOM" for f in frames)
        return
    assert "告警持续时间 1m 20s" in rows[-1]["content"]
    assert "06:15:20　告警恢复" in rows[-1]["content"]
    assert frames[-2]["name"] == "monitor.report_suggestions"
    questions = frames[-2]["value"]["questions"]
    assert len(questions) == 3
    assert ("查看告警 42 的指标趋势" in questions) == (case != "after_trend")
    model = Mock(return_value='[{"intent":"trend","question":"恢复前指标有波动吗？"}]')
    monkeypatch.setattr(prompt_suggestions, "_call_model", model)
    result = prompt_suggestions.suggest_for_session(
        interface, session_code="session", username="alice", agent_code="agent", bk_biz_id=7
    )
    assert result == ([] if case == "after_trend" else ["恢复前指标有波动吗？"])
    assert ("trend" in model.call_args.args[2]["capabilities"]) == (case != "after_trend")


def test_timeline_separates_events_from_recovery_and_merges_equal_times():
    from ai_agent.services.alert_timeline import alert_timeline, timeline_alert_id

    assert timeline_alert_id("查看告警 42 的时间线并对比昨日") is None
    assert timeline_alert_id("不要查看告警 42 的时间线") is None
    data = {
        "id": "42",
        "bk_biz_id": 7,
        "status": "RECOVERED",
        "first_anomaly_time": 1700000000,
        "begin_time": 1700000000,
        "create_time": 1700000020,
        "latest_time": 1700000040,
        "end_time": 1700000120,
    }

    def show(**changes):
        return alert_timeline({**data, **changes}, alert_id="42", bk_biz_id=7)

    result = show()
    assert "持续时间" not in result and "从告警开始到恢复用时 2m" in result
    # 详情接口已格式化，文档提供秒数。两者都采用记录值，包括最短时长和关联策略。
    for duration in (60, "1m"):
        assert show(duration=duration) == show(duration="1m")
        assert "告警持续时间 1m" in show(duration=duration)
        assert "首次异常至最近一次事件相隔 40s" in show(duration=duration)
        assert "从告警开始到恢复用时 2m" in show(duration=duration)
        assert "最近一次事件到恢复相隔 1m 20s" in show(duration=duration)
    assert "告警持续时间 1m（首次异常至最近一次事件）" in show(duration=60, first_anomaly_time=1699999980)
    assert "最近一次事件到失效相隔 1m 20s" in show(status="CLOSED")
    # 详情的持续时间可能已截断到分钟，间隔仍按独立时间点精确计算。
    long_span = show(first_anomaly_time=1699996317, duration="1h 2m")
    assert "首次异常至最近一次事件相隔 1h 2m 3s" in long_span
    for latest in (None, 1699999999, 1700000120, 1700000121):
        assert "最近一次事件到恢复" not in show(latest_time=latest)
    assert "最近一次事件" not in show(latest_time=1700000121)
    assert "最近一次事件、告警恢复" in show(latest_time=1700000120)
    conflict = show(first_anomaly_time=1700000041)
    assert "首次异常至最近一次事件" not in conflict and "最近一次事件到恢复" not in conflict
    assert "告警持续时间 1h 2m" in show(duration=3723, status="ABNORMAL")
    assert "告警持续时间 3m" in show(duration="3m", status="CLOSED")
    for invalid in (None, False, -1, 1700000000000, "3m\nextra", "unknown", [], {}):
        assert show(duration=invalid) == result
    assert result.count("06:13:20") == 1 and "首次异常、告警开始" in result
    assert "06:13:40　创建告警" in result and "06:14:00　最近一次事件" in result
    assert "06:15:20　告警恢复" in result
    for end in (None, 0, True, 1700000000000, 1699999999):
        assert "无法确认结束时间" in show(end_time=end) and "告警恢复" not in show(end_time=end)
    assert "告警失效" in show(status="CLOSED") and "恢复" not in show(status="CLOSED")
    assert "告警恢复" not in show(status="ABNORMAL") and "持续" not in show(status="ABNORMAL")
    assert "恢复中" in show(status="ABNORMAL", extra_info={"is_recovering": True})
    assert show(status="UNKNOWN") is None and show(begin_time=None) is None


@pytest.mark.parametrize(
    "duration,merged",
    [(3660, True), (3661, False), ("1h 1m", False)],
)
def test_timeline_merges_only_exact_durations(duration, merged):
    from ai_agent.services.alert_timeline import alert_timeline

    data = {
        "id": "42",
        "bk_biz_id": 7,
        "status": "ABNORMAL",
        "first_anomaly_time": 1700000000,
        "begin_time": 1700000000,
        "latest_time": 1700003660,
        "duration": duration,
    }
    answer = alert_timeline(data, alert_id="42", bk_biz_id=7)
    assert "告警持续时间 1h 1m" in answer
    assert ("（首次异常至最近一次事件）" in answer) == merged
    assert ("首次异常至最近一次事件相隔 1h 1m" in answer) != merged
    if duration == 3661:
        assert "告警持续时间 1h 1m 1s" in answer


@pytest.mark.parametrize("duration", [1, 59, 60, 61, 120, 121, 86400])
def test_alert_original_chart_includes_last_in_window_sample(settings, duration):
    from ai_agent.services.alert_metric_query import alert_metric_query

    settings.USE_TZ = True
    alert = _trend_alert()
    start = 1700000040
    alert.update(begin_time=start, end_time=start + duration)
    query = alert_metric_query(alert, alert_id="42", bk_biz_id=7)
    window = query["time_range"]
    bounds = [int(datetime.fromisoformat(window[key]).timestamp()) for key in ("start", "end")]
    assert bounds[0] == start and bounds[1] - start <= 86400
    # 与范围查询处理器一致，向下对齐后以结束时间为开区间。
    samples = range(bounds[0] // 60 * 60, bounds[1] // 60 * 60, 60)
    assert list(samples) == list(range(start, start + duration, 60))


def test_graph_query_is_bound_to_host_selected_and_authorized_alert(monkeypatch, settings):
    settings.USE_TZ = True
    settings.BK_IAM_SYSTEM_ID = "sample"
    user = obs.capture_user_context(request=_fake_request())
    tool = _sample_readonly_tool("get_alert_info", with_time_range=False, extra_props={"id": {"type": "string"}})
    monkeypatch.setattr(obs, "get_tool_registry", lambda: _FakeRegistry([tool]))
    monkeypatch.setattr(
        obs,
        "session_permission_state",
        Mock(return_value={"state": "granted", "authorization_source": "native", "matched_action_id": "read"}),
    )
    monkeypatch.setattr(obs, "dispatch_tool", Mock(return_value=_trend_alert()))
    graph = Mock()
    monkeypatch.setattr(obs, "_read_alert_graph", graph)
    detail = {"tool_name": "get_alert_info", "tool_args": {"id": "42"}}
    query = {"tool_name": "alert_graph_query", "tool_args": {"id": "42"}}
    for selected in ("", "42", "43"):
        session = obs.InlineObservabilitySession(user_ctx=user, bk_biz_id=7, direct_alert_id=selected)
        with pytest.raises(obs.InlineObservabilityError, match="告警详情"):
            session.call("execute_tool", query)
        session.call("execute_tool", detail)
        for args in ({"id": "43"}, {"id": "42", "bk_biz_id": 8}, {"id": "42", "expression": "b"}):
            with pytest.raises(obs.InlineObservabilityError, match="告警详情"):
                session.call("execute_tool", {**query, "tool_args": args})
        if selected != "42":
            with pytest.raises(obs.InlineObservabilityError, match="告警详情"):
                session.call("execute_tool", query)
    graph.assert_not_called()


def test_alert_graph_reads_only_current_series(monkeypatch):
    current = {"time_offset": "current", "datapoints": [[3, 1700000040000]]}
    comparison = {"time_offset": "1d", "datapoints": [[7, 1700000040000]]}
    reader = Mock(return_value={"series": [current, comparison], "trace_series": [comparison]})
    resource = SimpleNamespace(alert_v2=SimpleNamespace(alert_graph_query=SimpleNamespace(request=reader)))
    monkeypatch.setitem(sys.modules, "core.drf_resource", SimpleNamespace(resource=resource))
    result = obs._read_alert_graph(alert_id="42", bk_biz_id=7, start_time=1700000040, end_time=1700000100)
    assert result["series"] == [current] and "trace_series" not in result
    reader.assert_called_once_with(
        id="42", bk_biz_id=7, start_time=1700000040, end_time=1700000100, expression="a", include_trace=False
    )


def test_threshold_comparison_uses_only_the_single_graph_line_and_current_window():
    from ai_agent.services.alert_metric_query import threshold_alert_id, threshold_comparison

    assert threshold_alert_id("告警 42 的峰值和触发阈值相差多少？") == "42"
    assert threshold_alert_id("告警 42 的峰值和触发阈值相差多少？并和昨日比较") is None
    assert threshold_alert_id("告警 42 的峰值和触发阈值相差多少？告警 43 呢") is None
    points = [[0.3, 0], [0.2, 60000], [None, 120000], [0.3, 180000], [0.2, 300000], [0.1, 360000], [0, 420000]]
    row = {"thresholds": [{"yAxis": 0.1}], "datapoints": points}
    answer = threshold_comparison(row, 0.3, 60)
    assert "峰值高出 0.2" in answer
    assert "4 个高于阈值（分 3 段），1 个等于阈值，1 个低于阈值" in answer
    assert "分钟" not in answer and "触发" not in answer
    for invalid in (
        None,
        [],
        [{}],
        [{"yAxis": 0}, {"yAxis": 1}],
        [{"yAxis": True}],
        [{"yAxis": "3"}],
        [{"yAxis": float("inf")}],
    ):
        assert threshold_comparison({**row, "thresholds": invalid}, 0.3, 60) is None
    for peak, expected in ((-2, "峰值比阈值低 2"), (0, "峰值与阈值相等"), (2, "峰值高出 2")):
        row = {"thresholds": [{"yAxis": 0}], "datapoints": [[peak, 0]]}
        assert expected in threshold_comparison(row, peak, 60)


def test_graph_unit_preserves_scale_and_ignores_untrusted_units():
    from ai_agent.services.alert_metric_query import graph_unit, threshold_comparison

    row = {"unit": "percent", "thresholds": [{"yAxis": 2}], "datapoints": [[3, 1000]]}
    assert graph_unit(row) == "%"
    assert "高出 1 个百分点" in threshold_comparison(row, 3, 60)
    assert graph_unit({"unit": "percentunit"}) == "比值"
    for raw in ("none", "unknown", "[link](example)", "missing||invalid", "a||b||c", None):
        assert not graph_unit({"unit": raw})


def test_large_trace_retains_root_error_and_slowest_child_at_both_limits():
    from ai_agent.services.tool_presentation import bound_tool_result_for_model

    rows = [
        {
            "span_id": "root",
            "parent_span_id": "",
            "resource": {"service.name": "sample"},
            "start_time": 12345,
            "attributes": {"large": "x" * (obs.MAX_RESPONSE_BYTES + 1)},
        },
        {"span_id": "child", "parent_span_id": "root", "elapsed_time": 40, "status": {"code": 2}},
        {"span_id": "orphan", "parent_span_id": "absent", "resource": []},
    ]
    summary = obs.annotate_trace_result("get_trace_detail", {"trace_data": rows})["trace_summary"]
    assert summary["root_samples"] == [{"spanId": "root", "serviceName": "sample", "start_time": 12345}]
    assert summary["error_samples"][0]["spanId"] == "child"
    assert summary["slowest_children"][0]["duration_us"] == 40
    result = {"tool_name": "get_trace_detail", "data": {"trace_data": rows, "trace_summary": summary}}
    session = obs.InlineObservabilitySession(user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=2)
    for view in (
        session._apply_row_keyword_and_cap(result, None),
        bound_tool_result_for_model(result, limit=1024, result_ref="ev-1"),
    ):
        assert view["data"] == {"trace_summary": summary}
        assert view["truncated"]
    assert len(result["data"]["trace_data"]) == 3


def test_dashboard_filter_operates_on_readable_items_instead_of_folders():
    data = [
        {
            "title": "group",
            "dashboards": [
                {"title": "visible", "uid": "one", "has_permission": True, "tags": ["x" * 10000]},
                {"title": "hidden", "has_permission": False},
                {"title": "unknown"},
            ],
        },
        {"dashboards": []},
    ]
    assert obs._dashboard_rows(data) == [{"title": "visible", "folder": "group", "uid": "one"}]


def test_event_samples_do_not_claim_total_or_publish_unverified_counts():
    from ai_agent.services.alert_diagnosis_cards import CardNormalizationError, extract_observability_from_evidence

    data = {
        "list": [{"time": {"value": 123}, "event_name": {"alias": "sample"}, "origin_data": {"x": 1}}],
        "query_config": {"limit": 100},
    }
    view = obs._event_samples(data)
    assert view["list"] == [{"time": 123, "event_name": "sample"}]
    assert view["sample_count"] == 1 and view["total"] is None
    with pytest.raises(CardNormalizationError, match="未返回事件总数"):
        extract_observability_from_evidence("event_records", {"tool_name": "search_event_log", "data": data})


@pytest.mark.parametrize("enabled", [False, True, None])
def test_log_clustering_hint_uses_only_explicit_field_configuration(monkeypatch, patched_env, enabled):
    tool = _sample_readonly_tool(name="get_index_set_fields", category="log", with_time_range=False)
    monkeypatch.setattr(obs, "get_tool_registry", lambda: _FakeRegistry([tool]))
    monkeypatch.setattr(
        obs,
        "session_permission_state",
        lambda *a, **kw: {"state": "granted", "authorization_source": "native", "matched_action_id": "read"},
    )
    config = [{"name": "clustering_config", "is_active": enabled}] if enabled is not None else []
    fields = [{"field_name": "detail", "description": "x" * 4000}, {"field_name": "severity"}]
    dispatch = Mock(return_value={"config": config, "fields": fields})
    monkeypatch.setattr(obs, "dispatch_tool", dispatch)
    session = obs.InlineObservabilitySession(user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=7)
    result = session.call("execute_tool", {"tool_name": tool.name, "tool_args": {"index_set_id": 3}})
    view = tool_presentation.bound_tool_result_for_model(result, limit=1000)
    assert view["data"]["fields"][0]["field_name"] == "severity"
    assert view.get("host_evidence", {}) == ({"clustering_enabled": enabled} if enabled is not None else {})
    assert dispatch.call_count == 1


@pytest.mark.parametrize("code,known", [("36102005", True), (36102001, True), (500, False)])
def test_log_clustering_error_preserves_failure_without_echoing_details(code, known):
    error = RuntimeError("do-not-echo")
    error.data = {"code": code, "message": "do-not-echo"}
    result = obs._format_inline_error(error, "search_log_clustering_pattern")
    assert result["isError"] and "do-not-echo" not in str(result)
    assert (result["error"] == "log_clustering_unavailable") is known
    assert obs._format_inline_error(error, "search_logs")["error"] == "tool_execution_failed"
    denied = obs.PermissionDenied()
    denied.data = error.data
    assert obs._format_inline_error(denied, "search_log_clustering_pattern")["error"] == "permission_denied"


def test_query_prompt_only_lists_shortcuts_when_execution_is_available():
    prompt = tool_presentation.build_runtime_system_prompt(mounted_tool_names={"execute_tool"})
    for key in (
        "clustering_enabled",
        "profile_summary",
        "strategy_status",
        "include_input_output=false",
        "timing_only=true",
        "strategy_scope.next_page",
        "status.code 只有 2 是错误",
        "无变量也是有效答案",
    ):
        assert key in prompt
    assert "进度说明和最终回复均使用简体中文" in prompt
    assert "clustering_enabled" not in tool_presentation.build_runtime_system_prompt()


def test_upstream_size_rejection_is_not_a_schema_error():
    error = obs.ValidationError({"reason": "result_too_large", "message": "do-not-echo"})
    result = obs._format_inline_error(error, "query_graph_profile")
    assert result["isError"] and result["error"] == "result_too_large"
    assert "实际窗口" in result["message"] and "do-not-echo" not in str(result)


@pytest.fixture
def query_session(monkeypatch, patched_env):
    # 使用实际只读目录和参数契约，只替换鉴权与取数，不访问外部系统。
    monkeypatch.setattr(settings, "BASE_DIR", str(Path(__file__).resolve().parents[2] / "bkmonitor"), raising=False)
    registry = load_tool_registry(native_tools=())
    monkeypatch.setattr(obs, "get_tool_registry", lambda: registry)

    def build(**kwargs):
        return obs.InlineObservabilitySession(
            user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=7, **kwargs
        )

    permission = Mock(return_value={"state": "granted", "authorization_source": "native", "matched_action_id": "read"})
    dispatch = Mock()
    monkeypatch.setattr(obs, "session_permission_state", permission)
    monkeypatch.setattr(obs, "dispatch_tool", dispatch)
    return build, permission, dispatch


def test_dynamic_alert_binds_snapshot_id_but_preserves_strategy_id(query_session):
    build, permission, dispatch = query_session
    dispatch.return_value = {}
    session = build(followup_context={"dynamic_alert": True, "alert_id": "42"})

    def execute(name, **args):
        return session.call("execute_tool", {"tool_name": name, "tool_args": args})

    for args in ({"id": "43"}, {"id": "43", "alert_id": "42"}, {"id": "42", "alert_id": "43"}):
        with pytest.raises(obs.InlineObservabilityError) as exc:
            execute("get_strategy_snapshot", **args)
        assert exc.value.code == "alert_target_mismatch"
    permission.assert_not_called()
    dispatch.assert_not_called()

    for args in ({}, {"id": "42"}):
        assert execute("get_strategy_snapshot", **args)["status"] == "success"
        assert permission.call_args.args[3]["id"] == "42"
        assert dispatch.call_args.args[1]["id"] == "42"
    # 策略详情使用策略 ID，不能用告警 ID 校验或补齐。
    assert execute("get_strategy_detail", id="43")["status"] == "success"
    assert dispatch.call_args.args[1]["id"] == "43"
    with pytest.raises(obs.InlineObservabilityError) as exc:
        execute("get_strategy_detail")
    assert exc.value.code == "arguments_do_not_match_tool_schema"


def test_filtered_alert_detail_cannot_authorize_graph_query(query_session, settings):
    settings.USE_TZ = True
    build, _, dispatch = query_session
    session = build(direct_alert_id="42")
    dispatch.return_value = {**_trend_alert(), "dimensions": ["zone-east", "zone-west"]}
    detail = {"tool_name": "get_alert_info", "tool_args": {"id": "42"}}
    full = session.call("execute_tool", {**detail, "row_keyword": "zone"})
    assert full["host_evidence"]["alert_metric_query"]
    filtered = session.call("execute_tool", {**detail, "row_keyword": "east"})
    assert "alert_metric_query" not in filtered.get("host_evidence", {})
    with pytest.raises(obs.InlineObservabilityError) as exc:
        session.call("execute_tool", {"tool_name": "alert_graph_query", "tool_args": {"id": "42"}})
    assert exc.value.code == "invalid_alert_graph"


def test_same_turn_uses_one_clock_for_keyword_and_field_queries(monkeypatch, query_session):
    build, _, dispatch = query_session
    dispatch.return_value = {"list": []}

    class Clock(datetime):
        ticks = iter([10, 15, 20])

        @classmethod
        def now(cls, tz):
            return cls(2030, 1, 1, 0, 1, next(cls.ticks), tzinfo=tz)

    monkeypatch.setattr(obs, "datetime", Clock)
    session = build()
    query = {
        "tool_name": "search_logs",
        "time_range": {"lookback": 2, "unit": "minutes"},
        "tool_args": {"index_set_id": 4},
    }
    first = session.call("execute_tool", query)
    query["tool_args"]["conditions"] = {"field_list": [{"field_name": "level", "op": "eq", "value": ["warn"]}]}
    second = session.call("execute_tool", query)
    assert first["host_query"]["time_window"] == second["host_query"]["time_window"]
    assert dispatch.call_args_list[0].args[1]["end_time"] == dispatch.call_args_list[1].args[1]["end_time"]
    assert build().call("execute_tool", query)["host_query"] != first["host_query"]
    query["time_range"] = {"start": "2029-01-01T00:00:00Z", "end": "2029-01-01T00:01:00Z"}
    assert session.call("execute_tool", query)["host_query"]["time_window"]["end_utc"] == "2029-01-01T00:01:00+00:00"


def test_filtered_spans_and_mcp_summary_use_same_status_rules(query_session):
    build, _, dispatch = query_session
    session = build()
    rows = [{"span_id": "slow", "status.code": 1}, {"span_id": "failed", "status.code": 2}]

    def oversized(name, args):
        summarize = obs.get_request().inline_trace_summary
        return {"summary_only": True, "trace_summary": summarize({"trace_data": rows})}

    dispatch.side_effect = oversized
    result = session.call(
        "execute_tool", {"tool_name": "get_trace_detail", "tool_args": {"app_name": "sample", "trace_id": "trace"}}
    )
    assert result["truncated"] and result["data"]["trace_summary"]["app_name"] == "sample"
    assert result["data"]["trace_summary"]["error_samples"][0]["spanId"] == "failed"
    dispatch.side_effect = None
    dispatch.return_value = {"data": rows, "columns": ["slow" * 200]}
    filtered = session.call(
        "execute_tool",
        {
            "tool_name": "search_spans",
            "tool_args": {"app_name": "sample"},
            "row_keyword": "slow",
            "time_range": {"lookback": 1, "unit": "minutes"},
        },
    )
    assert filtered["data"]["trace_summary"]["ok_count"] == 1
    assert filtered["data"]["trace_summary"]["error_count"] == 0
    assert "failed" not in str(filtered)


def test_strategy_scope_and_metric_stat_reach_the_model_and_card(query_session, monkeypatch):
    from importlib.util import find_spec

    from ai_agent.tests.test_generative_ui import _install_fake_hermes

    if find_spec("hermes_core") is None:
        _install_fake_hermes(monkeypatch)
    _, _, dispatch = query_session
    store = TurnEvidenceStore(session_code="turn", username="sample", bk_biz_id=7)
    tools = obs.build_inline_observability_tools(bk_biz_id=7, evidence_store=store, request=_fake_request())
    execute = next(tool for tool in tools if tool.name == "execute_tool").handler
    dispatch.return_value = {"strategy_config_list": [{"id": 1}], "total": 3}
    result = execute(tool_name="search_alarm_strategies", tool_args={"page": 2, "page_size": 1})
    assert result["strategy_scope"]["next_page"] == 3
    t = 1800000000000
    dispatch.return_value = {"series": [{"datapoints": [[5, t]], "stat": {"last": [t + 1000, 8]}}]}
    result = execute(
        tool_name="execute_range_query",
        tool_args={"promql": "demo_total"},
        time_range={"lookback": 3, "unit": "minutes"},
    )
    assert store.get(result["result_ref"])["data"] == result["data"]
    other = TurnEvidenceStore(session_code="turn", username="sample", bk_biz_id=7)
    other.record("search_alarm_strategies", {})
    other.record("execute_range_query", {})
    assert other.get(result["result_ref"]) is None
    assert result["data"]["series"][0]["stat"]["last"] == [t, 5]


def test_timing_directory_reuses_only_authorized_results_in_this_turn(query_session):
    build, permission, dispatch = query_session
    session = build()
    dispatch.return_value = [
        {"service_name": "other"},
        {"service_name": "demo", "system": {"is_support_llm": True}, "log_relations": ["hidden"]},
    ]
    args = {"tool_name": "list_apm_services", "tool_args": {"app_name": "one"}, "timing_only": True}
    first = session.call("execute_tool", {**args, "row_keyword": "demo"})
    assert first["data"] == [{"service_name": "demo", "is_support_llm": True}]
    assert len(session.call("execute_tool", args)["data"]) == 2
    assert dispatch.call_count == 1 and permission.call_count == 2
    session.call("execute_tool", {**args, "tool_args": {"app_name": "two"}})
    assert "log_relations" in session.call("execute_tool", {**args, "timing_only": False})["data"][1]
    build().call("execute_tool", args)
    assert dispatch.call_count == 4
    permission.return_value = {"state": "denied"}
    with pytest.raises(obs.InlinePermissionDenied):
        session.call("execute_tool", args)
    assert dispatch.call_count == 4


def test_timing_only_excludes_bodies_and_distinguishes_parallel_and_missing_durations(query_session):
    build, _, dispatch = query_session
    session = build()
    dispatch.return_value = {"items": [{"trace_id": "x", "input": "hidden", "output": "hidden", "user_id": "hidden"}]}
    query = {
        "tool_name": "llm_mcp_search_traces",
        "timing_only": True,
        "tool_args": {"app_name": "demo", "service_name": "sample"},
        "time_range": {"lookback": 1, "unit": "hours"},
    }
    result = session.call("execute_tool", query)
    assert result["data"]["items"] == [{"trace_id": "x", "has_output": True}]
    assert dispatch.call_args.args[1]["group_field"] == "trace_id"
    calls = [
        {"span_type": "LLM", "elapsed_time": 60, "status": {"code": 1}},
        {"span_type": "LLM", "elapsed_time": 70, "attributes": {"body": "hidden"}},
        {"span_type": "TOOL", "span_name": "test", "status": {"code": 2, "message": "hidden"}},
    ]
    trace = {"trace_id": "x", "elapsed_time": 100, "flow": [{"span_type": "AGENT", "childs": calls}], "input": "hidden"}
    dispatch.return_value = {"group_field": "trace_id", "traces": [trace, {"flow": []}]}
    args = {
        "tool_name": "llm_mcp_search_flows",
        "tool_args": {"app_name": "demo", "group_id": "x"},
        "timing_only": True,
    }
    result = session.call("execute_tool", args)
    assert dispatch.call_args.args[1]["include_input_output"] is False and "hidden" not in str(result)
    one, empty = result["data"]["traces"]
    assert "span_timing" not in empty and empty["timing_hint"]
    group = one["span_timing"]
    assert one["elapsed_time"] == 100 and group["LLM"]["sum_us"] == 130 and group["LLM"]["max_us"] == 70
    assert group["LLM"]["status_counts"] == {"OK": 1, "UNKNOWN": 1}
    assert group["TOOL"]["count"] == 1 and group["TOOL"]["timed_count"] == 0
    assert group["TOOL"]["error_samples"] == [{"span_name": "test"}]


def test_timing_directory_does_not_cache_failures_or_application_config(query_session):
    build, _, dispatch = query_session
    session = build()
    args = {"tool_name": "list_apm_applications", "tool_args": {}, "timing_only": True}
    dispatch.side_effect = [
        {"error": "unavailable"},
        [{"app_name": "example", "trace_config": {"extra": "x" * obs.MAX_RESPONSE_BYTES}}],
    ]
    with pytest.raises(obs.InlineObservabilityError, match="Agent"):
        session.call("execute_tool", args)
    for _ in range(2):
        assert session.call("execute_tool", args)["data"] == [{"app_name": "example"}]
    assert dispatch.call_count == 2
    with pytest.raises(obs.InlineObservabilityError, match="trace_id"):
        session.call(
            "execute_tool",
            {
                **args,
                "tool_name": "llm_mcp_search_flows",
                "tool_args": {"group_field": "attributes.gen_ai.conversation.id"},
            },
        )
    assert dispatch.call_count == 2


def test_mcp_domain_partition_covers_observability_queries_and_defers_config_operation_domains(monkeypatch):
    from kernel_api.unified_mcp.registry import CATEGORIES

    monkeypatch.setattr(settings, "BASE_DIR", str(Path(__file__).resolve().parents[2] / "bkmonitor"), raising=False)
    registry = load_tool_registry(native_tools=tuple(NATIVE_PERMISSIONS))

    assert set(obs.READ_CATEGORIES).isdisjoint(obs.DEFERRED_CONFIG_OPERATION_CATEGORIES)
    assert set(obs.READ_CATEGORIES) | set(obs.DEFERRED_CONFIG_OPERATION_CATEGORIES) == set(CATEGORIES)

    rum_tools = {t.name for t in registry.list(category="rum") if obs.is_readonly_observability_tool(t)}
    assert rum_tools == {
        "list_rum_applications",
        "list_rum_fields",
        "search_rum_records",
        "get_rum_record_detail",
        "get_rum_timeline",
        "get_rum_time_series",
        "get_rum_statistics",
        "get_rum_fields_topk",
    }

    uptime_tools = {t.name for t in registry.list(category="uptime_check") if obs.is_readonly_observability_tool(t)}
    assert uptime_tools == {
        "list_uptime_check_nodes",
        "list_uptime_check_groups",
        "list_uptime_check_tasks",
        "get_uptime_check_task",
        "get_uptime_check_task_status",
        "get_uptime_check_task_metrics",
    }
    assert not obs.is_readonly_observability_tool(registry.get("run_uptime_check_test"))

    for deferred_cat in obs.DEFERRED_CONFIG_OPERATION_CATEGORIES:
        for tool in registry.list(category=deferred_cat):
            assert not obs.is_readonly_observability_tool(tool), f"{tool.name} in {deferred_cat} must stay deferred"

    assert tool_presentation.tool_display_name("lookup_tool", {"category": "rum"}) == "检索前端体验工具"
    assert tool_presentation.tool_display_name("lookup_tool", {"category": "uptime_check"}) == "检索服务拨测工具"


def test_lookup_tool_default_page_size_returns_complete_domain_catalog(query_session):
    build, _, _ = query_session
    session = build()

    apm_catalog = session.call("lookup_tool", {"category": "apm"})
    assert apm_catalog["pagination"]["total"] == 22
    assert len(apm_catalog["tools"]) == 22

    rum_catalog = session.call("lookup_tool", {"category": "rum"})
    assert rum_catalog["pagination"]["total"] == 8
    assert len(rum_catalog["tools"]) == 8

    uptime_catalog = session.call("lookup_tool", {"category": "uptime_check"})
    assert uptime_catalog["pagination"]["total"] == 6
    assert len(uptime_catalog["tools"]) == 6

    for blocked in ("run_uptime_check_test", "list_log_collectors", "list_metric_collectors", "list_recording_rules"):
        with pytest.raises(obs.InlineObservabilityError) as exc:
            session.call("execute_tool", {"tool_name": blocked, "tool_args": {}})
        assert exc.value.code == "tool_not_available_as_readonly"


def test_optional_time_range_tools_allow_omission_while_required_time_tools_enforce_window(query_session):
    build, _, dispatch = query_session
    session = build()
    dispatch.return_value = {"fields": []}

    fields_schema = session.call("lookup_tool_schema", {"tool_name": "list_rum_fields"})
    assert fields_schema["host_time_input"]["required"] is False
    records_schema = session.call("lookup_tool_schema", {"tool_name": "search_rum_records"})
    assert records_schema["host_time_input"]["required"] is True

    res_no_window = session.call(
        "execute_tool",
        {"tool_name": "list_rum_fields", "tool_args": {"app_name": "synthetic-web"}},
    )
    assert res_no_window["status"] == "success"
    assert "start_time" not in dispatch.call_args.args[1]
    assert "end_time" not in dispatch.call_args.args[1]

    res_with_window = session.call(
        "execute_tool",
        {
            "tool_name": "get_rum_statistics",
            "tool_args": {"app_name": "synthetic-web", "cal_type": "count", "field": "session_id"},
            "time_range": {"lookback": 15, "unit": "minutes"},
        },
    )
    assert res_with_window["status"] == "success"
    assert dispatch.call_args.args[1]["end_time"] - dispatch.call_args.args[1]["start_time"] == 900

    with pytest.raises(obs.InlineObservabilityError) as exc_req:
        session.call("execute_tool", {"tool_name": "search_rum_records", "tool_args": {"app_name": "synthetic-web"}})
    assert exc_req.value.code == "time_range_required"


def test_list_rum_fields_compaction_strips_operator_bloat_and_prioritizes_url_and_error_fields():
    bloated_ops = [
        {"operator": f"op_{idx}", "label": f"操作符 {idx}", "placeholder": "请选择或直接输入过滤值" * 4}
        for idx in range(12)
    ]
    raw_fields = [
        {
            "field_name": f"attributes.custom.metric_{idx}",
            "field_alias": f"自定义字段 {idx}",
            "field_type": "keyword",
            "is_agg": True,
            "supported_operations": bloated_ops,
        }
        for idx in range(40)
    ]
    raw_fields.extend(
        [
            {
                "field_name": "attributes.view.url_template",
                "field_alias": "页面路径模板",
                "field_type": "keyword",
                "is_agg": True,
                "supported_operations": bloated_ops,
            },
            {
                "field_name": "attributes.error.message",
                "field_alias": "前端错误信息",
                "field_type": "text",
                "is_agg": False,
                "supported_operations": bloated_ops,
            },
        ]
    )
    payload = {
        "status": "success",
        "tool_name": "list_rum_fields",
        "data": {"default_sort": ["-end_time"], "fields": raw_fields},
    }
    compacted = tool_presentation.bound_tool_result_for_model(payload, limit=8000)
    assert compacted["truncated"] is True
    out_fields = compacted["data"]["fields"]
    assert len(out_fields) == 42
    assert out_fields[0]["field_name"] == "attributes.view.url_template"
    assert out_fields[1]["field_name"] == "attributes.error.message"
    assert all("supported_operations" not in row for row in out_fields)


def test_inline_session_attestation_allows_readonly_resources_and_blocks_unattested_requests(monkeypatch, patched_env):
    from django.http import HttpRequest

    perm = _FakePermissionClient(allowed_actions={"view_business_v2"})
    monkeypatch.setattr(auth, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))

    plain_req = HttpRequest()
    plain_req.user = _fake_user()
    with pytest.raises(obs.PermissionDenied):
        auth.verified_mcp_or_inline_user(plain_req, 7)

    user_ctx = obs.capture_user_context(request=_fake_request())
    with obs.inprocess_request_scope(user_ctx, 7) as scoped_req:
        # Before session_permission_state attests mcp_permission_source, fallback remains fail-closed.
        with pytest.raises(obs.PermissionDenied):
            auth.verified_mcp_or_inline_user(scoped_req, 7)

        scoped_req.mcp_permission_source = "native"
        assert auth.ensure_monitor_business_permission(scoped_req, 7, ("view_business_v2",)) == "view_business_v2"

        scoped_req.skip_check = True
        with pytest.raises(obs.PermissionDenied):
            auth.verified_mcp_or_inline_user(scoped_req, 7)


def test_list_alerts_normalizes_case_insensitive_status_and_string_pagination(monkeypatch, patched_env):
    monkeypatch.setattr(settings, "BASE_DIR", str(Path(__file__).resolve().parents[2] / "bkmonitor"), raising=False)
    real_list_alerts = load_tool_registry(native_tools=tuple(NATIVE_PERMISSIONS)).get("list_alerts")
    patched_env._tools["list_alerts"] = real_list_alerts

    perm = _FakePermissionClient(allowed_actions={"view_event_v2"})
    monkeypatch.setattr(auth, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))

    dispatched_args = {}

    def fake_dispatch(tool, values, request=None):
        dispatched_args.update(values)
        return {"alerts": [], "total": 0}

    monkeypatch.setattr(obs, "dispatch_tool", fake_dispatch)
    session = obs.InlineObservabilitySession(user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=2)
    res = session.call(
        "execute_tool",
        {
            "tool_name": "list_alerts",
            "tool_args": {"status": ["abnormal", "Recovered"], "page": 1, "page_size": 5},
            "time_range": {"lookback": 30, "unit": "minutes"},
        },
    )
    assert res["status"] == "success"
    assert dispatched_args["status"] == ["ABNORMAL", "RECOVERED"]
    assert dispatched_args["page"] == "1"
    assert dispatched_args["page_size"] == "5"

    with pytest.raises(obs.InlineObservabilityError) as bad_err:
        session.call(
            "execute_tool",
            {
                "tool_name": "list_alerts",
                "tool_args": {"status": ["invalid_state"]},
                "time_range": {"lookback": 30, "unit": "minutes"},
            },
        )
    assert bad_err.value.code == "arguments_do_not_match_tool_schema"

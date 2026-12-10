"""Tests for in-process read-only observability tools, strict user IAM, and Hermes host-tools-only isolation."""

from datetime import datetime, timezone
import sys
import threading
import time
import types
from types import SimpleNamespace
from unittest.mock import Mock

from django.conf import settings
import pytest

from ai_agent.services import observability_tools as obs
from ai_agent.services.alert_diagnosis_cards import load_and_project_alert_diagnosis
from ai_agent.services.generative_ui import TurnEvidenceStore
from ai_agent.services.hermes_executor import HermesChatExecutor, run_sync_with_timeout
from ai_agent.services.tool_presentation import build_runtime_system_prompt
from kernel_api.unified_mcp.permissions import AuthorizationUnavailable
from kernel_api.unified_mcp.registry import ToolDefinition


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
    alerts_tool = _sample_readonly_tool(name="list_alerts", category="alert", iam_action="using_alarm_mcp")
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
    monkeypatch.setattr(obs, "_validate_tenant_and_space", lambda user_ctx, biz_id: None)
    monkeypatch.setattr(
        obs,
        "_business_resource",
        lambda biz_id: SimpleNamespace(
            system="bk_monitorv3", type="space", id=str(biz_id), attribute={"name": str(biz_id)}
        ),
    )
    monkeypatch.setattr(obs, "_validate_native_target", lambda *args, **kwargs: None)
    monkeypatch.setattr(obs, "log_mcp_event", lambda *args, **kwargs: None)
    return registry


def test_strict_user_iam_native_allowed_and_skip_check_forced_false(monkeypatch, patched_env):
    perm = _FakePermissionClient(allowed_actions={"view_event_v2"})
    monkeypatch.setattr(obs, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))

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
        return {"alerts": [{"id": "1001", "alert_name": "High CPU"}], "total": 1}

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
    assert res["status"] == "success"
    assert dispatched["username"] == "alice"
    assert dispatched["skip_check"] is False
    assert dispatched["biz_id"] == 2
    assert dispatched["native_mcp_tool"] == "list_alerts"
    assert dispatched["source"] == "native"
    assert dispatched["tool_args"]["bk_biz_id"] == "2"
    assert dispatched["tool_args"]["end_time"] - dispatched["tool_args"]["start_time"] == 900
    assert perm.checked_queries == ["view_event_v2"]


def test_strict_user_iam_denies_when_neither_native_nor_legacy_allowed(monkeypatch, patched_env):
    perm = _FakePermissionClient(allowed_actions=set(), apply_url="https://iam.example.com/apply/view_event")
    monkeypatch.setattr(obs, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))
    dispatch_mock = Mock()
    monkeypatch.setattr(obs, "dispatch_tool", dispatch_mock)

    session = obs.InlineObservabilitySession(user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=2)
    with pytest.raises(obs.InlinePermissionDenied) as exc_info:
        session.call(
            "execute_tool",
            {"tool_name": "list_alerts", "tool_args": {}, "time_range": {"lookback": 10, "unit": "minutes"}},
        )
    assert exc_info.value.action_id == "view_event_v2"
    assert exc_info.value.apply_url == "https://iam.example.com/apply/view_event"
    dispatch_mock.assert_not_called()
    # Both native and legacy were checked strictly
    assert perm.checked_queries == ["view_event_v2", "using_alarm_mcp"]


def test_strict_user_iam_fail_closed_on_iam_outage(monkeypatch, patched_env):
    perm = _FakePermissionClient(raise_on_check=RuntimeError("iam network down"))
    monkeypatch.setattr(obs, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))
    dispatch_mock = Mock()
    monkeypatch.setattr(obs, "dispatch_tool", dispatch_mock)

    session = obs.InlineObservabilitySession(user_ctx=obs.capture_user_context(request=_fake_request()), bk_biz_id=2)
    with pytest.raises(AuthorizationUnavailable):
        session.call(
            "execute_tool",
            {"tool_name": "list_alerts", "tool_args": {}, "time_range": {"lookback": 10, "unit": "minutes"}},
        )
    dispatch_mock.assert_not_called()


def test_readonly_filter_blocks_mutation_and_export_tools(monkeypatch, patched_env):
    perm = _FakePermissionClient(
        allowed_actions={"view_event_v2", "explore_metric_v2", "view_business_v2", "manage_downtime_v2"}
    )
    monkeypatch.setattr(obs, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))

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
    monkeypatch.setattr(obs, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))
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
    monkeypatch.setattr(obs, "_monitor_permission", lambda user: (setattr(perm, "skip_check", False) or perm))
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


def test_build_inline_tools_skips_when_user_unauthenticated(monkeypatch):
    fake_hermes = types.ModuleType("hermes_core")
    fake_hermes.HermesTool = lambda **kwargs: SimpleNamespace(**kwargs)
    monkeypatch.setitem(sys.modules, "hermes_core", fake_hermes)

    anon_req = _fake_request(user=_fake_user(username="", is_authenticated=False))
    assert obs.build_inline_observability_tools(bk_biz_id=2, request=anon_req) == []


def test_hermes_host_tools_only_skips_aidev_tools_and_mcp_servers(monkeypatch):
    from ai_agent.services import hermes_executor

    captured = {}

    class FakeAgentConfig:
        def __init__(self, **kwargs):
            captured["agent_config_kwargs"] = kwargs

    class FakeHermesAgent:
        def __init__(self, config, tools=None, telemetry=None):
            captured["tools"] = tools

    fake_hermes = types.ModuleType("hermes_core")
    fake_hermes.AgentConfig = FakeAgentConfig
    fake_hermes.HermesAgent = FakeHermesAgent
    fake_hermes.HermesTool = lambda **kwargs: SimpleNamespace(**kwargs)
    fake_hermes.TelemetryConfig = lambda **kwargs: SimpleNamespace(**kwargs)
    monkeypatch.setitem(sys.modules, "hermes_core", fake_hermes)
    monkeypatch.setattr(hermes_executor, "prepare_home", lambda: "/tmp/synthetic-hermes-home")
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_API_KEY", "synthetic-key", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_BASE_URL", "https://llm.example.com/v1", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_MODEL", "synthetic-model", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_PROVIDER", "synthetic", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_OTEL_ENABLED", False, raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_HOST_TOOLS_ONLY", True, raising=False)

    api_client = Mock()
    interface = SimpleNamespace(app_code="app", app_secret="sec", api_client=api_client)
    config_manager = Mock()
    config_manager.get_config.return_value = SimpleNamespace(
        tool_codes=["remote_aidev_tool"],
        mcp_server_config={"remote-mcp": {"url": "https://mcp.example.com/sse", "transport": "sse"}},
        knowledgebase_ids=[],
        knowledge_ids=[],
        role_prompt="静态人设",
        llm_model_name="synthetic-model",
        agent_name="Synthetic",
    )
    inline_tool = SimpleNamespace(name="execute_tool")
    executor = HermesChatExecutor(
        interface,
        "session-host-only",
        "agent-host-only",
        "alice",
        [{"role": "user", "content": "查告警"}],
        config_manager,
        extra_tools=[inline_tool],
    )
    executor.prepare()
    api_client.construct_tool.assert_not_called()
    assert [t.name for t in captured["tools"]] == ["execute_tool"]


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

    import bkmonitor.documents as docs

    get_mock = Mock(side_effect=AssertionError("AlertDocument.get should not be called for short alert IDs"))
    monkeypatch.setattr(docs.AlertDocument, "get", get_mock)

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

    res = load_and_project_alert_diagnosis(alert_id="10086", bk_biz_id=2, components=["report"], username="alice")
    assert res["status"] == "ready"
    assert res["is_mock"] is True
    get_mock.assert_not_called()


def test_runtime_system_prompt_includes_inline_mcp_discipline_when_execute_tool_mounted():
    prompt = build_runtime_system_prompt(bk_biz_id=2, mounted_tool_names={"lookup_tool", "execute_tool"})
    assert "lookup_tool_schema" in prompt
    assert "time_range" in prompt
    assert "permission_denied" in prompt

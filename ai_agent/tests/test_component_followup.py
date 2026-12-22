"""Contracts for catalog publication, card selection and correlated Agent traces."""

import asyncio
from contextlib import nullcontext
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
import pytest
from rest_framework.exceptions import PermissionDenied

from ai_agent.services import observability_tools
from ai_agent.services.agui_api import prepare_history
from ai_agent.services.agui_history import AguiSessionHistory
from ai_agent.services.card_followup import followup_time_range, resolve_followup
from ai_agent.services.component_tools import build_component_tools
from ai_agent.services.generative_ui import (
    CONTRACT_VERSION,
    GenerativeUIPublicationStore,
    TurnPublicationCollector,
    hydrate_history_records,
)
from ai_agent.services.hermes_executor import HermesChatExecutor
from ai_agent.services.tool_presentation import format_public_tool_arguments
from kernel_api.unified_mcp import permissions, registry


def _user(monkeypatch):
    monkeypatch.setattr(observability_tools, "capture_user_context", lambda: SimpleNamespace(username="test-user"))
    monkeypatch.setattr(observability_tools, "inprocess_request_scope", lambda *args: nullcontext(object()))
    monkeypatch.setattr(permissions, "authenticated_session_user", Mock())
    monkeypatch.setattr(permissions, "session_permission_state", Mock(return_value={"state": "granted"}))
    monkeypatch.setattr(registry, "get_tool_registry", lambda: {"get_alert_info": object()})


def test_catalog_discovers_and_publishes_registered_component_without_specific_tool(monkeypatch):
    _user(monkeypatch)
    monkeypatch.setitem(sys.modules, "hermes_core", SimpleNamespace(HermesTool=lambda **kw: SimpleNamespace(**kw)))
    collector = TurnPublicationCollector(session_code="test-session", username="test-user", bk_biz_id=3)
    tools = {tool.name: tool.handler for tool in build_component_tools(collector)}
    available = json.loads(tools["lookup_component"](query="已停止"))
    assert available["components"][0]["component"] == "incident.stopped"
    schema = json.loads(tools["lookup_component"](component="incident.stopped"))
    assert schema["props"]["required"] == ["content"]
    payload = {"component": "incident.stopped", "version": schema["version"], "props": {"content": "已停止"}}
    invalid = json.loads(asyncio.run(tools["publish_component"](**{**payload, "version": "old"})))
    assert invalid["error"] == "unsupported_component"
    receipt = json.loads(asyncio.run(tools["publish_component"](**payload)))
    assert receipt["components"] == ["incident.stopped"]
    assert json.loads(format_public_tool_arguments("publish_component", payload)).get("props") is None


@pytest.fixture
def sdk_tools(monkeypatch):
    sdk = pytest.importorskip("hermes_core.generative_ui")
    _user(monkeypatch)
    collector = TurnPublicationCollector(
        session_code="sdk-session", username="test-user", bk_biz_id=3, turn_id="turn", max_cards=2
    )
    tools = {tool.name: tool.handler for tool in build_component_tools(collector)}
    assert isinstance(collector.component_turn, sdk.GenerativeUITurn)

    def publish(component, **kwargs):
        call = tools["publish_component"](component=component, version=CONTRACT_VERSION, **kwargs)
        return json.loads(asyncio.run(call))

    return collector, tools["lookup_component"], publish


def test_sdk_rejects_stale_results_and_binds_verified_projection_with_shortcuts(sdk_tools, monkeypatch):
    collector, lookup, publish = sdk_tools
    turn = collector.component_turn
    stage = Mock(wraps=turn.publish_component)
    monkeypatch.setattr(turn, "publish_component", stage)
    component = "alert.metric_series"
    assert component in [item["component"] for item in json.loads(lookup(query="指标趋势"))["components"]]
    assert json.loads(lookup(component=component))["version"] == CONTRACT_VERSION
    scope = dict(session_code="sdk-session", username="test-user", bk_biz_id=3)
    data = {"series": [{"alias": "sample", "datapoints": [[27, 1000], [51, 2000]]}]}
    stale = TurnPublicationCollector(**scope).evidence_store.record("execute_range_query", data)
    current = collector.evidence_store.record("execute_range_query", data)
    failed = collector.evidence_store.record("execute_range_query", {}, is_error=True)
    for invalid in ("", stale, failed):
        assert publish(component, result_ref=invalid, props={"data": data})["error"] == "invalid_evidence_ref"

    first = collector.publish("incident_stopped", props={"content": "已停止"})
    receipt = publish(component, result_ref=current, props={"data": {"series": ["fabricated"]}})
    assert receipt["status"] == "staged"
    assert publish(component, result_ref=current)["publication_ids"] == receipt["publication_ids"]
    assert publish("incident.stopped", props={"content": "已停止"})["publication_ids"] == [first["publication_id"]]
    assert publish("incident.stopped", props={"content": "超出上限"})["error"] == "validation_error"
    stage.assert_called_once()
    assert stage.call_args.kwargs["result_ref"] and stage.call_args.kwargs["props"] is None
    assert len(collector.refs) == 2
    assert "fabricated" not in collector.fences[1]
    ids = [first["publication_id"], *receipt["publication_ids"]]
    assert [ref["publication_id"] for ref in collector.refs] == ids
    assert all(GenerativeUIPublicationStore.get_authorized(key, **scope) is None for key in ids)
    collector.bind(assistant_message_id="answer")
    assert json.loads(lookup())["error"] == "turn_closed"
    for key in ids:
        record = GenerativeUIPublicationStore.get_authorized(key, **scope)
        assert record["assistant_message_id"] == "answer"
        assert GenerativeUIPublicationStore.get_authorized(key, **{**scope, "bk_biz_id": 4}) is None


def test_sdk_shortcut_only_still_binds(sdk_tools):
    collector, _, _ = sdk_tools
    ref = collector.publish("incident_stopped", props={"content": "完成"})
    collector.bind(assistant_message_id="shortcut")
    record = GenerativeUIPublicationStore.get_authorized(
        ref["publication_id"], session_code="sdk-session", username="test-user", bk_biz_id=3
    )
    assert record["assistant_message_id"] == "shortcut"


@pytest.mark.parametrize("outcome", ["done", "error", "missing_refs"])
def test_sdk_stream_only_emits_and_replays_after_history_confirmation(sdk_tools, settings, outcome):
    from ai_agent.services.agui import ChatRun, stream_events

    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    collector, lookup, publish = sdk_tools
    receipt = publish("incident.stopped", props={"content": "已停止"})
    rows = []

    def save(*, json, headers):
        row = {**json, "id": "saved"}
        if outcome == "missing_refs":
            row["property"] = {}
        rows.append(row)
        return {"result": True, "data": row}

    history = AguiSessionHistory(
        SimpleNamespace(create_chat_session_content=save), "sdk-session", username="test-user", turn_id="turn"
    )
    run = ChatRun("sdk-session", "test-user")
    end = "error" if outcome == "error" else "done"
    chunks = iter(['data: {"event":"text","content":"完成"}', "data: " + json.dumps({"event": end})])
    frames = list(stream_events("sdk-session", chunks, history, run, Mock(), generative_ui_collector=collector))
    assert json.loads(lookup())["error"] == "turn_closed"
    scope = dict(session_code="sdk-session", username="test-user", bk_biz_id=3)
    record = GenerativeUIPublicationStore.get_authorized(receipt["publication_ids"][0], **scope)
    committed = outcome == "done"
    assert (record is not None) == committed
    assert json.loads(frames[-1][6:])["type"] == ("RUN_FINISHED" if committed else "RUN_ERROR")
    assert ("```generative_ui" in "".join(frames)) == committed
    assert ("```generative_ui" in str(hydrate_history_records(rows, **scope))) == committed


def test_followup_restores_bound_selection_and_checks_scope_and_fresh_iam(monkeypatch):
    _user(monkeypatch)
    collector = TurnPublicationCollector(session_code="test-session", username="test-user", bk_biz_id=3)
    ref = collector.publish(
        "alert_dimension",
        {"items": [{"id": "first", "dimensions": {"service": "test-service"}}]},
        source_alert_id="123",
        query_context={"time_window": {"start": "2030-01-01T01:00:00Z", "end": "2030-01-01T01:05:00Z"}},
    )
    token = ref["publication_id"] + ".0"
    assert "#whale-followup=" not in collector.fences[0]
    assert "promptAction" not in collector.fences[0]
    assert "addToChatPrompt" not in collector.fences[0]
    scope = {"session_code": "test-session", "username": "test-user", "bk_biz_id": 3}
    with pytest.raises(PermissionDenied):
        resolve_followup(token, **scope)
    collector.bind(assistant_message_id="answer")
    interface = SimpleNamespace(
        retrieve_owned_chat_session=Mock(),
        iter_chat_session_contents=lambda *args, **kwargs: [
            {
                "role": "user",
                "content": f"查询维度下的告警 1\n\n[卡片上下文](#whale-context={token})",
                "property": {"turn_id": "next"},
            }
        ],
        api_client=SimpleNamespace(api=object()),
    )
    history, run = prepare_history(interface, **scope)
    run.close()
    assert history.followup_context["dimensions"] == {"service": "test-service"}
    assert history.followup_context["time_window"]["start"] == "2030-01-01T01:00:00Z"
    assert history.followup_context["alert_id"] == "123"
    permissions.session_permission_state.assert_called_once()
    for invalid in ({"session_code": "other-session"}, {"username": "other-user"}, {"bk_biz_id": 4}):
        with pytest.raises(PermissionDenied):
            resolve_followup(token, **{**scope, **invalid})
    with pytest.raises(PermissionDenied):
        resolve_followup(ref["publication_id"] + ".1", **scope)
    permissions.session_permission_state.return_value = {"state": "missing"}
    with pytest.raises(PermissionDenied):
        resolve_followup(token, **scope)


def test_followup_reuses_absolute_window_and_trace_aggregates_before_host_limit(monkeypatch):
    _user(monkeypatch)
    time_range = {"start_utc": "2030-01-01T01:00:00+00:00", "end_utc": "2030-01-01T01:05:00+00:00"}
    assert followup_time_range({"time_window": time_range}) == {
        "start": time_range["start_utc"],
        "end": time_range["end_utc"],
    }
    spans = [
        {"span_id": "1", "parent_span_id": "", "elapsed_time": 5000, "status": {"code": 0}},
        {"span_id": "2", "parent_span_id": "1", "elapsed_time": 200, "status": {"code": 0}},
        {"span_id": "3", "parent_span_id": "1", "elapsed_time": 3000, "status": {"code": 2}},
    ]
    summary = observability_tools.annotate_trace_result("get_trace_detail", {"trace_data": spans})["trace_summary"]
    assert summary["span_count"] == 3 and summary["error_count"] == 1
    assert [row["spanId"] for row in summary["slowest_children"]] == ["3", "2"]


def test_trace_correlates_child_span_and_persists_only_server_id(monkeypatch, settings):
    settings.AI_AGENT_OTEL_ENABLED = True
    settings.BK_MONITOR_HOST = "https://monitor.example.test/"
    settings.AI_WHALE_TRACE_APM_APP_NAME = "example"
    settings.AI_WHALE_TRACE_APM_BIZ_ID = "3"
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
    stored = []

    def store(*, json, headers):
        stored.append(json)
        return {"result": True, "data": {**json, "id": "saved"}}

    history = AguiSessionHistory(
        SimpleNamespace(create_chat_session_content=store), "test-session", username="test-user", turn_id="turn"
    )
    executor = HermesChatExecutor(None, "test-session", "test-agent", "test-user", [], None)
    executor.agui_history = history

    def chunks(*args):
        with provider.get_tracer("test").start_as_current_span("tool"):
            yield "chunk"

    monkeypatch.setattr(executor, "_stream", chunks)
    assert list(executor._stream_with_trace(None, None, None, None)) == ["chunk"]
    child, root = exporter.get_finished_spans()
    assert child.parent.span_id == root.context.span_id
    assert child.context.trace_id == root.context.trace_id
    history.text = ("message", ["完成"])
    history.finish()
    assert stored[0]["property"]["extra"]["agent_trace_id"] == f"{root.context.trace_id:032x}"
    hydrated = hydrate_history_records(stored, session_code="test-session", username="test-user", bk_biz_id=3)
    assert "[查看小鲸执行链路 ↗](https://monitor.example.test/" in hydrated[0]["content"]

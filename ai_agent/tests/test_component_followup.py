"""Contracts for catalog publication, card selection and correlated Agent traces."""

import asyncio
from contextlib import nullcontext
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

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
from ai_agent.services.card_interactions import decorate_trusted_card_data
from ai_agent.services.component_tools import build_component_tools
from ai_agent.services.generative_ui import (
    CONTRACT_VERSION,
    GENERATIVE_UI_EXTRA_KEY,
    GenerativeUIPublicationStore,
    TurnPublicationCollector,
    build_card_spec,
    hydrate_history_records,
)
from ai_agent.services.hermes_executor import HermesChatExecutor
from ai_agent.services.tool_presentation import build_generative_ui_tools, format_public_tool_arguments
from kernel_api.unified_mcp import permissions, registry


def _user(monkeypatch):
    monkeypatch.setattr(observability_tools, "capture_user_context", lambda: SimpleNamespace(username="test-user"))
    monkeypatch.setattr(observability_tools, "inprocess_request_scope", lambda *args: nullcontext(object()))
    monkeypatch.setattr(permissions, "authenticated_session_user", Mock())
    monkeypatch.setattr(permissions, "session_permission_state", Mock(return_value={"state": "granted"}))
    monkeypatch.setattr(
        registry,
        "get_tool_registry",
        lambda: {"get_alert_info": object(), "search_event_log": object(), "get_trace_detail": object()},
    )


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


@pytest.fixture(params=["alert_list", "event_records"])
def list_card(request):
    if request.param == "alert_list":
        row = {"id": "31", "title": "sample", "severity": 2, "status": "closed", "begin_time": 1800000002}
        return request.param, {"alerts": [row, {**row, "id": "32", "begin_time": 1800000000}]}
    return request.param, {"total": 5, "items": [{"event_name": "sample", "time": 1800000000, "source_type": "test"}]}


def test_list_card_contract_and_authorized_replay(sdk_tools, list_card, settings):
    settings.SITE_URL = "/monitor"
    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    collector, lookup, publish = sdk_tools
    card, payload = list_card
    component = f"alert.{card}"
    schema = json.loads(lookup(component=component))
    assert schema["version"] == "0.1.4"
    result = schema["props"]["properties"]["data"]["properties"]["result"]
    assert result["additionalProperties"] is False
    assert "interaction" in result["properties"] and "interaction" not in result["required"]

    args = {"table": "sample.events", "data_source_label": "custom", "data_type_label": "event"}
    forged = {"type": "link", "target": "javascript:alert(1)"}
    ref = collector.evidence_store.record(
        "list_alerts" if card == "alert_list" else "search_event_log",
        {**payload, "interaction": forged},
        arguments=args,
    )
    receipt = publish(component, result_ref=ref, props={"data": {"result": {"interaction": forged}}})
    assert receipt["status"] == "staged"
    history = [{"role": "assistant", "content": "", "property": {"extra": {GENERATIVE_UI_EXTRA_KEY: collector.refs}}}]
    scope = dict(session_code="sdk-session", username="test-user", bk_biz_id=3)
    assert "?bizId=" not in hydrate_history_records(history, **scope)[0]["content"]
    collector.bind(assistant_message_id="answer")
    stored = GenerativeUIPublicationStore.get_authorized(receipt["publication_ids"][0], **scope)
    data = stored["spec"]["elements"]["card"]["props"]["data"]
    interaction = data["result"]["interaction"]
    assert interaction["type"] == "link"
    link = urlsplit(interaction["target"])
    assert not link.scheme and not link.netloc
    assert (link.path, link.query) == ("/monitor/", "bizId=3")
    path, query = link.fragment.split("?")
    params = parse_qs(query)
    assert params["from"] == ["1799999999000"]
    if card == "alert_list":
        assert path == "/trace/alarm-center" and params["to"] == ["1800000003000"]
        assert params["alarmType"] == ["alert"] and params["filterMode"] == ["queryString"]
        assert params["queryString"] == ["id : 31 OR id : 32"]
    else:
        assert path == "/event-explore" and params["to"] == ["1800000001000"]
        assert json.loads(params["targets"][0])[0]["data"]["query_configs"] == [
            {"result_table_id": "sample.events", "data_source_label": "custom", "data_type_label": "event"}
        ]
    assert interaction["target"] in hydrate_history_records(history, **scope)[0]["content"]
    assert "?bizId=" not in hydrate_history_records(history, **{**scope, "bk_biz_id": 4})[0]["content"]
    for invalid in ({"type": "link"}, {"type": "link", "target": "/", "extra": 1}):
        with pytest.raises(ValueError):
            build_card_spec(card, {"result": {**data["result"], "interaction": invalid}})


def test_list_shortcut_only_decorates_evidence(sdk_tools, list_card):
    collector, _, _ = sdk_tools
    card, payload = list_card
    handler = next(t.handler for t in build_generative_ui_tools(collector) if t.name == f"publish_{card}_card")
    args = {"table": "sample.events", "data_source_label": "custom", "data_type_label": "event"}
    ref = collector.evidence_store.record(
        "list_alerts" if card == "alert_list" else "search_event_log",
        payload,
        arguments=args if card == "event_records" else {},
    )
    assert json.loads(asyncio.run(handler(**payload)))["status"] == "staged"
    assert json.loads(asyncio.run(handler(result_ref=ref)))["status"] == "staged"
    assert "interaction" not in collector.fences[0]
    assert "?bizId=3#/" in collector.fences[1]


@pytest.mark.parametrize("card", ["alert_list", "event_records"])
def test_list_links_reject_unsafe_inputs_and_never_reuse_targets(card, settings):
    forged = {"type": "link", "target": "//invalid.example"}
    row = {"id": "37", "beginTime": 1800000000000} if card == "alert_list" else {"time": 1800000000000}
    data = {"result": {"interaction": forged, "alerts" if card == "alert_list" else "items": [row]}}
    valid_query = (
        {"table": "sample.events", "data_source_label": "custom", "data_type_label": "event"}
        if card == "event_records"
        else None
    )

    def result(biz, **kwargs):
        merged = {"event_query": valid_query, **kwargs}
        return decorate_trusted_card_data(card, data, bk_biz_id=biz, **merged)["result"]

    for biz in (None, True, 0, -1, -2, "3#//invalid.example", "3&bizId=4", 2**53):
        assert "interaction" not in result(biz)
    assert "interaction" not in result(3, is_mock=True)
    if card == "event_records":
        assert "interaction" not in result(3, event_query=None)
        assert "interaction" not in result(3, event_query={})
    for prefix in ("//invalid.example", "/\\invalid.example", "javascript:alert(1)", "/<script>"):
        settings.SITE_URL = prefix
        assert result("-37")["interaction"]["target"].startswith("/?bizId=-37#/")
    assert data["result"]["interaction"] == forged
    if card == "alert_list":
        row["id"] = "37 OR *"
    else:
        for bad_args in (
            {"table": "<script>", "data_source_label": "custom", "data_type_label": "event"},
            {**valid_query, "app_name": "   ", "service_name": "svc"},
            {**valid_query, "query_string": "bad\x00query"},
        ):
            assert "interaction" not in result(3, event_query=bad_args)
        row["time"] = True
    assert "interaction" not in result(3)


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


def test_nested_event_log_payload_publishes_card_with_query_string_and_full_window(sdk_tools, settings):
    from ai_agent.services.alert_diagnosis_cards import CardNormalizationError, extract_observability_from_evidence
    from ai_agent.services.generative_ui import validate_ui_spec

    settings.SITE_URL = "/monitor"
    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    collector, _, publish = sdk_tools

    nested_row = {
        "_meta": {"__doc_id": "doc-synth-1", "__source": "BCS", "__domain": "K8S", "_time_": 1700000120000},
        "origin_data": {"time": 1700000120000, "event_name": "SyntheticRestart"},
        "time": {"value": 1700000120000, "alias": 1700000120000},
        "event_name": {"value": "SyntheticRestart", "alias": "容器重启（SyntheticRestart）"},
        "source": {"value": "BCS", "alias": "Kubernetes/BCS"},
        "type": {"value": "Warning", "alias": "Warning"},
        "target": {"value": "pod-1", "alias": "cluster-a/ns-a/Pod/pod-1", "url": ""},
        "event.content": {
            "value": "container restarted in synthetic test",
            "alias": "container restarted in synthetic test",
            "detail": {},
        },
    }
    resp = {"list": [nested_row], "query_config": {"limit": 20}, "total": 18}

    model_view = observability_tools._event_samples(resp)
    assert model_view["total"] == 18 and "origin_data" not in str(model_view) and "display_hint" not in model_view

    filtered_view = observability_tools._event_samples(resp, host_filtered=True)
    assert filtered_view["total"] is None and filtered_view["upstream_total"] == 18
    with pytest.raises(CardNormalizationError, match="row_keyword"):
        extract_observability_from_evidence(
            "event_records",
            {
                "tool_name": "search_event_log",
                "ref_id": "r-filtered",
                "data": {"list": [nested_row], "total": None, "host_filtered": True},
            },
        )

    window = {"start_utc": "2023-11-14T22:13:20+00:00", "end_utc": "2023-11-14T23:13:20+00:00"}
    ref = collector.evidence_store.record(
        "search_event_log",
        resp,
        arguments={
            "data_source_label": "custom",
            "data_type_label": "event",
            "table": "sample.events",
            "query_string": "event_name : SyntheticRestart",
        },
        time_window=window,
        resource_scope={"table": "sample.events", "data_source_label": "custom", "data_type_label": "event"},
    )
    receipt = publish("alert.event_records", result_ref=ref)
    assert receipt["status"] == "staged"
    collector.bind(assistant_message_id="msg-evt")
    stored = GenerativeUIPublicationStore.get_authorized(
        receipt["publication_ids"][0], session_code="sdk-session", username="test-user", bk_biz_id=3
    )
    validate_ui_spec(stored["spec"])
    card_data = stored["spec"]["elements"]["card"]["props"]["data"]["result"]
    assert card_data["total"] == 18
    item = card_data["items"][0]
    assert item["id"] == "doc-synth-1"
    assert item["eventName"] == "容器重启（SyntheticRestart）"
    assert item["time"] == 1700000120000
    assert item["source"] == {"alias": "Kubernetes/BCS", "type": "BCS"}
    assert {f["key"]: f["value"] for f in item["fields"]} == {
        "事件等级": "Warning",
        "目标": "cluster-a/ns-a/Pod/pod-1",
        "事件内容": "container restarted in synthetic test",
    }

    parsed = urlsplit(card_data["interaction"]["target"])
    frag_path, frag_qs = parsed.fragment.split("?", 1)
    q = parse_qs(frag_qs)
    assert frag_path == "/event-explore"
    assert q["from"] == ["1700000000000"] and q["to"] == ["1700003600000"]
    assert q["filterMode"] == ["queryString"]
    assert json.loads(q["targets"][0])[0]["data"]["query_configs"] == [
        {
            "result_table_id": "sample.events",
            "data_source_label": "custom",
            "data_type_label": "event",
            "query_string": "event_name : SyntheticRestart",
        }
    ]


def test_apm_and_normal_event_links_and_cross_day_alert_window(settings):
    import time as time_mod

    settings.SITE_URL = "/monitor"
    evt_data = {
        "result": {
            "total": 12,
            "items": [
                {
                    "id": "e1",
                    "eventName": "SyntheticEvent",
                    "time": 1700000500000,
                    "source": {"alias": "Kubernetes/BCS", "type": "BCS"},
                    "fields": [],
                }
            ],
        }
    }
    window = {"start_utc": "2023-11-14T22:13:20+00:00", "end_utc": "2023-11-14T23:13:20+00:00"}

    apm_decorated = decorate_trusted_card_data(
        "event_records",
        evt_data,
        bk_biz_id=3,
        event_query={
            "table": "sample.events",
            "data_source_label": "custom",
            "data_type_label": "event",
            "app_name": " demo-app ",
            "service_name": " order-svc ",
            "query_string": "SyntheticEvent",
        },
        time_window=window,
    )
    apm_link = urlsplit(apm_decorated["result"]["interaction"]["target"])
    apm_route, apm_qs = apm_link.fragment.split("?", 1)
    apm_params = parse_qs(apm_qs)
    assert apm_route == "/apm/service"
    assert apm_params["filter-app_name"] == ["demo-app"]
    assert apm_params["filter-service_name"] == ["order-svc"]
    assert apm_params["dashboardId"] == ["service-default-event"]
    assert apm_params["sceneId"] == ["apm_service"] and apm_params["sceneType"] == ["overview"]
    assert apm_params["filterMode"] == ["queryString"]
    assert apm_params["from"] == ["1700000000000"] and apm_params["to"] == ["1700003600000"]
    assert json.loads(apm_params["targets"][0])[0]["data"]["query_configs"] == [
        {
            "result_table_id": "builtin",
            "data_source_label": "apm",
            "data_type_label": "event",
            "query_string": "SyntheticEvent",
        }
    ]

    fallback_decorated = decorate_trusted_card_data(
        "event_records",
        evt_data,
        bk_biz_id=3,
        event_query={
            "table": "sample.events",
            "data_source_label": "custom",
            "data_type_label": "event",
            "app_name": "demo-app",
            "service_name": "",
            "query_string": "*",
        },
        time_window=window,
    )
    fb_route, fb_qs = urlsplit(fallback_decorated["result"]["interaction"]["target"]).fragment.split("?", 1)
    fb_params = parse_qs(fb_qs)
    assert fb_route == "/event-explore" and "filterMode" not in fb_params

    three_days_ago_ms = 1700000000000
    before_now_ms = int(time_mod.time() * 1000)
    abnormal_alert = decorate_trusted_card_data(
        "alert_list",
        {"result": {"alerts": [{"id": "81", "beginTime": three_days_ago_ms, "status": "abnormal"}]}},
        bk_biz_id=3,
    )
    abn_params = parse_qs(urlsplit(abnormal_alert["result"]["interaction"]["target"]).fragment.split("?", 1)[1])
    assert int(abn_params["from"][0]) == three_days_ago_ms - 1000
    assert int(abn_params["to"][0]) >= before_now_ms

    recovered_cross_day = decorate_trusted_card_data(
        "alert_list",
        {"result": {"alerts": [{"id": "82", "beginTime": three_days_ago_ms, "status": "recovered"}]}},
        bk_biz_id=3,
        time_window={"begin_time": 1700250000, "end_time": 1700259200},
    )
    rec_params = parse_qs(urlsplit(recovered_cross_day["result"]["interaction"]["target"]).fragment.split("?", 1)[1])
    assert rec_params["from"] == [str(three_days_ago_ms - 1000)]
    assert rec_params["to"] == ["1700259200000"]


def test_apm_event_records_web_replay_and_followup_recheck_iam(sdk_tools, monkeypatch, settings):
    from ai_agent.services.generative_ui import UNAUTHORIZED_PLACEHOLDER

    settings.SITE_URL = "/monitor"
    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    collector, _, _ = sdk_tools
    shortcut = next(t.handler for t in build_generative_ui_tools(collector) if t.name == "publish_event_records_card")

    sample_payload = {
        "total": 3,
        "list": [
            {
                "_meta": {"__doc_id": "apm-doc-1", "__source": "BCS", "_time_": 1700000100000},
                "time": {"value": 1700000100000, "alias": 1700000100000},
                "event_name": {"value": "PodEvicted", "alias": "PodEvicted"},
                "source": {"value": "BCS", "alias": "Kubernetes/BCS"},
            }
        ],
    }
    apm_ref = collector.evidence_store.record(
        "search_event_log",
        sample_payload,
        arguments={
            "table": "builtin",
            "data_source_label": "custom",
            "data_type_label": "event",
            "app_name": "demo-app",
            "service_name": "order-svc",
        },
    )
    r_apm = json.loads(asyncio.run(shortcut(result_ref=apm_ref)))
    assert r_apm["status"] == "staged"
    collector.bind(assistant_message_id="msg-replay")

    scope = dict(session_code="sdk-session", username="test-user", bk_biz_id=3)
    apm_history = [
        {
            "role": "assistant",
            "content": "APM 事件",
            "property": {"extra": {GENERATIVE_UI_EXTRA_KEY: [collector.refs[0]]}},
        }
    ]

    apm_allowed = True

    def web_perm(_tool, _req, _biz, ctx=None, **_kw):
        ok = apm_allowed and isinstance(ctx, dict) and ctx.get("app_name") == "demo-app"
        return {"state": "granted" if ok else "missing"}

    monkeypatch.setattr(permissions, "session_permission_state", web_perm)
    assert "#/apm/service?" in hydrate_history_records(apm_history, **scope)[0]["content"]
    assert resolve_followup(f"{r_apm['publication_ids'][0]}.0", **scope)["app_name"] == "demo-app"

    mcp_artifacts = GenerativeUIPublicationStore.list_authorized_for_mcp(
        collector.refs,
        tenant_id="default",
        include_resource_context=True,
        **scope,
    )
    assert mcp_artifacts[0]["query_context"] == {
        "bk_biz_id": 3,
        "source_tool": "search_event_log",
        "table": "builtin",
        "data_source_label": "custom",
        "data_type_label": "event",
        "app_name": "demo-app",
        "service_name": "order-svc",
    }

    apm_allowed = False
    hydrated_revoked = hydrate_history_records(apm_history, **scope)[0]["content"]
    assert "#/apm/service?" not in hydrated_revoked and hydrated_revoked == UNAUTHORIZED_PLACEHOLDER
    with pytest.raises(PermissionDenied):
        resolve_followup(f"{r_apm['publication_ids'][0]}.0", **scope)

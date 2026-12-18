"""告警首答按当前权限补查一次原图，历史回放只复用追问类型。"""

import json
from types import SimpleNamespace
from unittest.mock import Mock

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
import pytest

from ai_agent.services import agui_api, direct_diagnosis, hermes_executor, prompt_suggestions, tool_presentation
from ai_agent.services import observability_tools as obs
from ai_agent.services.agent_trace import trace_footer
from ai_agent.services.alert_diagnosis_cards import project_alert_analysis_result
from ai_agent.services.generative_ui import GENERATIVE_UI_PUBLICATION_MARKER
from ai_agent.tests.test_alert_instances import _service
from ai_agent.tests.test_generative_ui import _fake_api, _install_fake_hermes
from ai_agent.tests.test_inline_observability_tools import _FakeRegistry, _fake_request, _sample_readonly_tool
from kernel_api.unified_mcp import permissions, registry


@pytest.fixture
def spans(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
    yield exporter
    provider.shutdown()


@pytest.mark.parametrize(
    "case,expected",
    [
        ("missing", "verified"),
        ("changed", "changed"),
        ("recovered", "changed"),
        ("reopened", "changed"),
        ("recovering", "changed"),
        ("other_biz", "changed"),
        ("other_alert", "changed"),
        ("denied", "unauthorized"),
        ("detail_denied", "unauthorized"),
        ("partial", "incomplete"),
        ("timeout", "timeout"),
        ("conflict", "invalid"),
        ("ambiguous", "ambiguous"),
        ("empty", "empty"),
        ("unsupported", "unsupported"),
        ("running", "verified"),
        ("disabled", "not_attempted"),
        ("error", "not_attempted"),
        ("ready", None),
        ("forbidden", None),
    ],
)
@pytest.mark.usefixtures("authorized_web_history")
def test_report_first_answer(settings, monkeypatch, spans, case, expected):
    for feature in ("TOOL_CONTENT", "TOOL_DEFINITIONS"):
        monkeypatch.setenv(f"BKAI_OTEL_HERMES_CAPTURE_{feature}", "false")
    _install_fake_hermes(monkeypatch)
    settings.AI_AGENT_OTEL_ENABLED = case != "forbidden"
    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    settings.AI_AGENT_INLINE_OBSERVABILITY_TOOLS_ENABLED = case != "disabled"
    settings.BK_IAM_SYSTEM_ID = "sample"
    settings.USE_TZ = True
    monkeypatch.setattr(hermes_executor, "require_runtime", lambda: None)
    monkeypatch.setattr(hermes_executor.HermesChatExecutor, "prepare", lambda self: pytest.fail("unexpected model"))
    monkeypatch.setattr(prompt_suggestions, "_call_model", lambda *args: pytest.fail("unexpected model"))
    user = obs.capture_user_context(request=_fake_request())
    monkeypatch.setattr(obs, "capture_user_context", lambda **kwargs: user)
    monkeypatch.setattr(obs, "_action_display_name", lambda action: action)
    catalog = _FakeRegistry(
        [
            _sample_readonly_tool("get_alert_info", with_time_range=False, extra_props={"id": {"type": "string"}}),
            _sample_readonly_tool(
                "execute_range_query",
                category="metrics",
                extra_props={"promql": {"type": "string"}, "step": {"type": "string"}},
            ),
        ]
    )
    monkeypatch.setattr(registry, "get_tool_registry", lambda: catalog)
    monkeypatch.setattr(obs, "get_tool_registry", lambda: catalog)
    auth = Mock(return_value={"authorized": case != "forbidden"})
    monkeypatch.setattr(permissions, "session_permission_state", auth)
    checks = []

    def permit(tool, request, biz, values, **kwargs):
        assert request.user.username == "alice" and biz == 7 and values["bk_biz_id"] == "7"
        checks.append(tool.name)
        blocked = {"denied": "execute_range_query", "detail_denied": "get_alert_info"}.get(case)
        return {
            "state": "missing" if tool.name == blocked else "granted",
            "authorization_source": "native",
            "matched_action_id": "read",
        }

    monkeypatch.setattr(obs, "session_permission_state", permit)
    alert = _service()
    summary = {key: alert[key] for key in ("status", "begin_time", "end_time")}
    summary.update(alert_id="42", timeline="告警 42 已恢复。", trigger_note="告警对象为服务。")
    result = {"status": "analysis_task_missing", "alert_summary": summary}
    if case == "changed":
        alert["end_time"] += 60
    if case in ("recovered", "recovering"):
        summary.update(status="ABNORMAL", end_time=0, timeline="告警 42 未恢复。")
    if case == "recovering":
        alert.update(status="ABNORMAL", end_time=0, extra_info={"is_recovering": True})
    if case in ("reopened", "other_biz", "other_alert"):
        alert.update(status="ABNORMAL", end_time=0)
        if case == "other_biz":
            alert["bk_biz_id"] = 8
        if case == "other_alert":
            alert["id"] = "43"
    if case == "unsupported":
        alert["hide_graph"] = True
    if case == "running":
        result["status"] = "running"
    if case == "error":
        result.update(status="alert_analysis_upstream_error", upstream_http_status=503)
    if case == "ready":
        result = project_alert_analysis_result(
            {"status": "succeeded", "analysis": {"alert_summary": {"alert_cause_reason": "合成异常"}}},
            components=["report"],
            alert_id="42",
        )
        result["alert_summary"] = {"report_note": "报告已更新。"}
    lookup = Mock(return_value=result)
    monkeypatch.setattr(tool_presentation, "load_and_project_alert_diagnosis", lookup)
    detail = Mock(return_value=alert)
    series = {"datapoints": [[99, 1699999980], [9, 1700000040], [88, 1700000060]], "thresholds": [{"yAxis": 5}]}
    if case == "conflict":
        series["datapoints"].append([5, 1700000040])
    if case == "empty":
        series["datapoints"] = [[None, 1700000040]]
    graph = Mock(return_value={"series": [series] * (2 if case == "ambiguous" else 1), "is_partial": case == "partial"})
    if case == "timeout":
        # 预算耗尽就不发出请求，保留已核实的时间线。
        clock = Mock()
        clock.monotonic.return_value = float("inf")
        monkeypatch.setattr(obs, "time", clock)
    monkeypatch.setattr(obs, "dispatch_tool", detail)
    monkeypatch.setattr(obs, "_read_alert_graph", graph)

    rows = [{"role": "user", "content": "帮我分析告警ID为42的告警事件", "property": {"turn_id": "report"}}]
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
    assert auth.call_count == 1
    answer = rows[-1]["content"]
    if case == "forbidden":
        lookup.assert_not_called()
        assert not any("gen_ai.operation.name" in s.attributes for s in spans.get_finished_spans())
        assert not checks and not detail.called and not graph.called
        assert "无权" in answer and rows[-1]["property"]["extra"] == {
            "evidence_scopes": [{"tool_name": "get_alert_info", "tool_args": {"id": "42"}}]
        }
        assert not any(f["type"] == "CUSTOM" for f in frames)
        return

    finished = spans.get_finished_spans()
    (root,) = [s for s in finished if s.name.startswith("invoke_agent")]
    turn = root.attributes
    assert turn["gen_ai.agent.id"] == "agent" and "未调用模型" in turn["gen_ai.agent.description"]
    assert not any(s.attributes.get("gen_ai.operation.name") == "chat" for s in finished)
    assert not any(k.startswith(("gen_ai.usage.", "gen_ai.request.model", "gen_ai.system")) for k in turn)
    tools = [s for s in finished if s.attributes.get("gen_ai.operation.name") == "execute_tool"]
    ids = [frame["toolCallId"] for frame in frames if frame["type"] == "TOOL_CALL_START"]
    assert [s.attributes["gen_ai.tool.call.id"] for s in tools] == ids
    assert tools[0].name == "execute_tool publish_alert_diagnosis"
    for tool in tools:
        assert tool.parent.span_id == root.context.span_id
        assert tool.attributes["gen_ai.conversation.id"] == turn["gen_ai.conversation.id"]
        assert tool.attributes["gen_ai.tool.description"]
        assert not {"gen_ai.tool.call.arguments", "gen_ai.tool.call.result", "gen_ai.tool.definitions"} & set(
            tool.attributes
        )
    if case == "missing":
        assert [s.attributes["gen_ai.tool.name"] for s in tools] == [
            "publish_alert_diagnosis",
            "get_alert_info",
            "alert_graph_query",
        ]
        assert tools[0].attributes["bk.observability.outcome"] == "analysis_task_missing"
        assert all(s.status.is_ok for s in tools)
    if case in {"error", "timeout", "denied"}:
        assert tools[-1].status.status_code == trace.StatusCode.ERROR
        assert (
            tools[-1].attributes["error.type"]
            == {"error": "alert_analysis_upstream_error", "timeout": "timeout", "denied": "permission_denied"}[case]
        )
    assert turn.get("bk.alert_analysis.supplement") == expected
    assert turn["bk.turn.outcome"] == "complete"
    kind = "metric" if expected == "verified" else "report" if case == "ready" else "timeline_only"
    assert turn["bk.alert_analysis.answer_kind"] == kind
    assert ("bk.alert_analysis.first_evidence_seconds" in turn) == (kind != "timeline_only")
    assert turn["bk.turn.route"] == {"metric": "direct_alert_report_metric", "report": "direct_diagnosis"}.get(
        kind, "direct_alert_report_timeline"
    )
    if expected == "verified":
        assert "被调错误请求数" in answer and "峰值为 9" in answer and "峰值高出 4" in answer
        assert ("仍在分析中" in answer) == (case == "running")
    else:
        assert "峰值为" not in answer and "峰值高出" not in answer
    if case == "timeout":
        assert "补查监控数据超时" in answer
    assert ("报告已更新" in answer) == (case == "ready")
    if expected == "changed":
        streamed = "".join(f["delta"] for f in frames if f["type"] == "TEXT_MESSAGE_CONTENT")
        assert streamed == f"{answer}\n\n{trace_footer(history.agent_trace_id)}"
        assert "告警对象为服务" not in answer
        if case in ("other_biz", "other_alert"):
            assert "首次读取" in answer and "告警 42 已恢复。" in answer
            assert "未恢复" not in answer and "最新时间线" not in answer and "告警 43" not in answer
        else:
            assert "已变化" in answer and "最新时间线" in answer
            assert summary["timeline"] not in answer
            if case == "changed":
                assert "06:15:20　告警恢复" in answer
            if case == "recovered":
                assert "告警 42 已恢复" in answer and "06:14:20　告警恢复" in answer and "未恢复" not in answer
            if case == "reopened":
                assert "告警 42 未恢复" in answer and "已恢复" not in answer
            if case == "recovering":
                assert "告警 42 恢复中" in answer and "未恢复" not in answer
    else:
        assert ("告警对象为服务" in answer and "已恢复" in answer) == (case != "ready")

    queries = {
        "verified": ["trend", "instances", "logs"],
        "ambiguous": ["trend", "instances", "logs"],
        "unsupported": ["logs"],
        "empty": ["instances", "logs"],
        "invalid": ["instances", "logs"],
    }.get(expected, ["timeline"] if case == "ready" else [])
    if case not in {"running", "error"}:
        queries = ["start", *queries]
    assert rows[-1]["property"]["extra"]["alert_queries"] == queries
    # 未发布诊断卡片时，已核验的监控时间线和追问不应在重新打开会话时消失。
    if case != "ready":
        settings.AI_AGENT_STREAM_PROTOCOL = "agui"
        replay = agui_api.frontend_history({"data": rows}, session_code="session", username="alice", bk_biz_id=7)
        assert answer in replay[-1]["content"]
        assert replay[-1]["property"]["extra"]["alert_queries"] == queries
    assert frames[-2]["name"] == "monitor.report_suggestions"
    questions = frames[-2]["value"]["questions"]
    assert len(questions) == min(3, len(queries)) and all("告警 42" in q for q in questions)
    # 主回答没有调用推荐模型。独立接口接收本轮可查范围，问题由模型自由措辞。
    readonly = [kind for kind in queries if kind != "start"]
    fixed = ["重新分析告警 42"] if "start" in queries else []
    model = Mock(return_value=json.dumps([{"intent": readonly[0], "question": "下一步如何验证？"}] if readonly else []))
    monkeypatch.setattr(prompt_suggestions, "_call_model", model)
    suggestions = prompt_suggestions.suggest_for_session(
        interface, session_code="session", username="alice", agent_code="agent", bk_biz_id="7"
    )
    if readonly:
        assert suggestions == [*fixed, "下一步如何验证？"]
        assert set(model.call_args.args[2]["capabilities"]) == set(readonly)
    else:
        assert suggestions == fixed
        model.assert_not_called()
    lookup.assert_called_once()
    expected_reads = ["get_alert_info"] if expected == "changed" or case in ("detail_denied", "unsupported") else []
    read_graph = case in ("missing", "partial", "conflict", "ambiguous", "empty", "running")
    if read_graph or case == "denied":
        expected_reads = ["get_alert_info", "execute_range_query"]
    assert checks == expected_reads
    assert detail.call_count == int(bool(expected_reads) and case != "detail_denied")
    if read_graph:
        graph.assert_called_once_with(alert_id="42", bk_biz_id=7, start_time=1700000040, end_time=1700000100)
    else:
        graph.assert_not_called()


@pytest.fixture
def executor(settings):
    settings.AI_AGENT_OTEL_ENABLED = True
    executor = hermes_executor.HermesChatExecutor(None, "session", "agent", "alice", [], None)
    executor.agui_history = Mock(turn_id="turn")
    return executor


def test_direct_stream_closed_before_execution_creates_no_tool(spans, executor):
    def events(question, span):
        yield from direct_diagnosis._read(tool, {"tool_name": "get_alert_info", "tool_args": {"id": "42"}})

    tool = Mock()
    stream = executor._direct_stream(events)
    next(stream)
    stream.close()
    tool.handler.assert_not_called()
    (turn,) = spans.get_finished_spans()
    assert turn.attributes["bk.turn.outcome"] == "cancelled"


@pytest.mark.parametrize(("definitions", "content"), [(False, True), (True, False), (True, True)])
def test_direct_tool_capture_switches_and_redaction(spans, executor, monkeypatch, definitions, content):
    pytest.importorskip("bkai_otel_hermes")
    monkeypatch.setenv("BKAI_OTEL_HERMES_CAPTURE_MESSAGES", "false")
    monkeypatch.setenv("BKAI_OTEL_HERMES_CAPTURE_TOOL_DEFINITIONS", str(definitions).lower())
    monkeypatch.setenv("BKAI_OTEL_HERMES_CAPTURE_TOOL_CONTENT", str(content).lower())
    monkeypatch.setenv("BKAI_OTEL_HERMES_MAX_CONTENT_LENGTH", "1024")
    target = _sample_readonly_tool("get_alert_info", extra_props={"id": {"type": "string"}})
    monkeypatch.setattr(registry, "get_tool_registry", lambda: _FakeRegistry([target]))
    tool = SimpleNamespace(
        name="execute_tool",
        handler=Mock(return_value={"status": "success", "data": "private-data", "result_ref": "private-ref"}),
    )
    with executor._turn_span(direct=True):
        query = {"tool_name": target.name, "tool_args": {"id": "private-id"}}
        start, end = direct_diagnosis._read(tool, query)
        (execution,) = spans.get_finished_spans()
        assert execution.attributes["gen_ai.tool.call.id"] == start["tool_call"]["id"] == end["tool_call"]["id"]
    attrs = execution.attributes
    assert "private-" not in str(dict(attrs))
    assert ("gen_ai.tool.definitions" in attrs) == definitions
    if definitions:
        (definition,) = json.loads(attrs["gen_ai.tool.definitions"])
        assert definition["description"] == target.description
        assert definition["parameters"] == target.input_schema
    assert ("gen_ai.tool.call.arguments" in attrs) == ("gen_ai.tool.call.result" in attrs) == content
    if content:
        assert json.loads(attrs["gen_ai.tool.call.arguments"]) == {"id": "[REDACTED]"}
        assert json.loads(attrs["gen_ai.tool.call.result"]) == {"status": "success"}


@pytest.mark.parametrize("result", [{"status": "partial_result"}, {"status": "success", "host_truncation": True}])
def test_direct_tool_preserves_partial_result(spans, executor, result):
    tool = SimpleNamespace(name="execute_tool", handler=Mock(return_value=result))
    with executor._turn_span(direct=True):
        list(direct_diagnosis._read(tool, {"tool_name": "search_logs", "tool_args": {}}))
    execution, _ = spans.get_finished_spans()
    assert execution.attributes["bk.observability.outcome"] == "partial_result"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("alert_analysis_subject_mismatch", "alert_analysis_subject_mismatch"),
        ("unexpected_mock_result", "unexpected_mock_result"),
        ("incident_permission_denied", "incident_permission_denied"),
        ("incident_authorization_unavailable", "incident_authorization_unavailable"),
        ("private-upstream-error", "tool_execution_failed"),
    ],
)
def test_direct_diagnosis_reports_only_known_error_codes(spans, executor, error, expected):
    async def publish(**kwargs):
        return json.dumps({"isError": True, "error": error, "message": "private-detail"})

    tool = SimpleNamespace(name="publish_alert_diagnosis", handler=publish)
    with executor._turn_span(direct=True) as span:
        args = {"alert_id": "42", "components": ["report"]}
        events = list(direct_diagnosis.diagnosis_events(tool, args, "分析告警 42", span))
    execution, root = spans.get_finished_spans()
    assert not events[-1]["direct_answer"]
    assert execution.status.status_code == trace.StatusCode.ERROR
    assert execution.attributes["error.type"] == execution.attributes["bk.observability.outcome"] == expected
    assert all("private-" not in s.to_json() for s in (execution, root))


def test_failed_direct_tool_does_not_export_exception_or_leak_context(spans, executor):
    tool = SimpleNamespace(name="execute_tool", handler=Mock(side_effect=RuntimeError("private-error")))
    query = {"tool_name": "get_alert_info", "tool_args": {"id": "42"}}
    with pytest.raises(RuntimeError, match="private-error"), executor._turn_span(direct=True):
        list(direct_diagnosis._read(tool, query))
    execution, root = spans.get_finished_spans()
    assert execution.status.status_code == root.status.status_code == trace.StatusCode.ERROR
    assert execution.attributes["error.type"] == "tool_execution_failed"
    assert execution.attributes["bk.observability.outcome"] == "tool_execution_failed"
    assert not execution.events and not root.events
    assert all("private-error" not in s.to_json() for s in (execution, root))
    tool.handler.side_effect = None
    tool.handler.return_value = {"status": "success"}
    list(direct_diagnosis._read(tool, query))
    assert len(spans.get_finished_spans()) == 2


@pytest.mark.parametrize("case", ["expired", "report", "metric"])
def test_first_evidence_timing_with_slow_event_consumer(case, monkeypatch, settings):
    settings.USE_TZ = True
    clock = Mock()
    clock.monotonic.return_value = 10
    monkeypatch.setattr(direct_diagnosis, "time", clock)
    alert = _service()
    summary = {key: alert[key] for key in ("status", "begin_time", "end_time")}
    summary.update(alert_id="42", timeline="告警 42 已恢复。")

    async def publish(**kwargs):
        clock.monotonic.return_value += 0.25
        if case == "report":
            return json.dumps({GENERATIVE_UI_PUBLICATION_MARKER: True, "card_count": 1})
        return json.dumps({"error": "analysis_task_missing", "alert_summary": summary})

    store = {}

    def execute(tool_name, tool_args):
        clock.monotonic.return_value += 0.25
        data = alert if tool_name == "get_alert_info" else {"series": [{"datapoints": [[9, alert["begin_time"]]]}]}
        store[tool_name] = {"tool_name": tool_name, "arguments": tool_args, "bk_biz_id": 7, "data": data}
        return {"status": "success", "result_ref": tool_name}

    observations = Mock(return_value=[SimpleNamespace(name="execute_tool", handler=execute)])
    attributes = {}
    span = Mock(set_attribute=Mock(side_effect=attributes.__setitem__), is_recording=Mock(return_value=False))
    events = direct_diagnosis.diagnosis_events(
        SimpleNamespace(name="publish_alert_diagnosis", handler=publish),
        {"alert_id": "42", "components": ["report"]},
        "分析告警 42",
        span,
        observations=observations,
        collector=SimpleNamespace(bk_biz_id=7, evidence_store=store),
    )
    assert next(events)["tool_call"]["phase"] == "start"
    clock.monotonic.return_value += 4 if case == "expired" else 1
    assert next(events)["tool_call"]["duration"] == 250
    if case == "metric":
        for _ in range(2):
            assert next(events)["tool_call"]["phase"] == "start"
            assert next(events)["tool_call"]["duration"] == 250
    # 写入最后一个工具的历史记录耗时很长，证据此时已经返回。
    if case != "expired":
        clock.monotonic.return_value += 5
    assert list(events)[-1]["event"] == "done"
    if case != "metric":
        observations.assert_not_called()
    if case == "expired":
        assert attributes["bk.alert_analysis.supplement"] == "timeout"
        assert "bk.alert_analysis.first_evidence_seconds" not in attributes
    else:
        assert attributes["bk.alert_analysis.first_evidence_seconds"] == (1.25 if case == "report" else 1.75)


@pytest.mark.parametrize("is_mock", [True, False])
def test_report_uses_only_shown_evidence_without_another_read(is_mock):
    from ai_agent.services.direct_diagnosis import diagnosis_events, direct_questions

    async def publish(**kwargs):
        return json.dumps(
            {
                GENERATIVE_UI_PUBLICATION_MARKER: True,
                "is_mock": is_mock,
                "card_count": 2,
                "shown_panels": ["alert_trace", "alert_log"],
                "evidence_summary": {"trace_count": 3, "log_count": 1, "conclusion": "never-echo"},
            }
        )

    question = "分析告警 42"
    tool = SimpleNamespace(name="publish_alert_diagnosis", handler=publish)
    observations = Mock(side_effect=AssertionError("已有报告不应补查"))
    done = list(
        diagnosis_events(tool, {"alert_id": "42", "components": ["report"]}, question, None, observations=observations)
    )[-1]
    questions = direct_questions(
        question, done["content"], [{"card_type": "alert_trace"}], alert_queries=done.get("alert_queries")
    )
    assert "never-echo" not in done["content"]
    if is_mock:
        # 返回 None 才不会把测试告警记成可以续查的真实目标。
        assert questions is None and "测试数据" in done["content"]
    else:
        assert done["content"] == "以下是这条告警的分析结果。"
        assert "3 组 Trace" not in done["content"]
        assert questions == ["重新分析告警 42", "查看告警 42 的时间线", "告警 42 的错误日志能和 Trace 对上吗？"]

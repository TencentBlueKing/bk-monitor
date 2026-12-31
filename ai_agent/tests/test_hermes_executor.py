"""协议及生命周期检查；使用实际 SDK 的测试单独标记。"""

import contextvars
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.conf import settings

if not settings.configured:
    settings.configure(DEFAULT_CHARSET="utf-8")

from ai_agent.services.hermes_executor import HermesChatExecutor, iterate_in_context


def event(kind, **kwargs):
    return SimpleNamespace(type=kind, **kwargs)


@pytest.fixture
def executor():
    interface = SimpleNamespace(
        app_code="synthetic-app",
        app_secret="synthetic-secret",
        api_client=SimpleNamespace(
            api=SimpleNamespace(create_chat_session_content=Mock(return_value={"result": True}))
        ),
    )
    return HermesChatExecutor(interface, "session-a", "agent-a", "alice", [], Mock())


def test_stream_preserves_legacy_sse_and_caller_owned_persistence(executor):
    agent = Mock()
    agent.stream.return_value = iter(
        [
            event("heartbeat"),
            event("text_delta", delta="你好"),
            event("done", result=SimpleNamespace(text="你好")),
        ]
    )
    output = list(executor._stream(agent, None, [], "你好"))
    assert output[0] == ": heartbeat\n\n"
    assert output[-1] == "data: [DONE]\n\n"
    payloads = [json.loads(row[6:]) for row in output if row.startswith("data: {")]
    assert [row["event"] for row in payloads] == ["text", "think", "done"]
    executor.interface.api_client.api.create_chat_session_content.assert_not_called()
    agent.close.assert_called_once()


def test_legacy_stream_omits_private_history_reference(executor):
    call = SimpleNamespace(
        id="call",
        name="execute_tool",
        arguments={"tool_name": "search_logs"},
        result={"data": "x" * 18000, "result_ref": "ev-1"},
    )
    ws_call = SimpleNamespace(
        id="ws-call",
        name="find_analysis_evidence",
        arguments={"alert_id": "42"},
        result=json.dumps(
            {
                "status": "ok",
                "subject": {"type": "alert", "alert_id": "42"},
                "records": [
                    {
                        "workspace_id": "11111111-2222-5333-8444-555555555555",
                        "record_id": "aaaaaaaa-bbbb-5ccc-8ddd-eeeeeeeeeeee",
                        "record_version": 1,
                        "summary": "私密摘要",
                    }
                ],
            },
            ensure_ascii=False,
        ),
    )
    agent = Mock()
    agent.stream.return_value = iter(
        [
            event("tool_end", tool_call=call),
            event("tool_end", tool_call=ws_call),
            event("done", result=None),
        ]
    )
    output = "".join(executor._stream(agent, None, [], "question"))
    assert "execute_tool" in output and "已截断" in output
    assert "_result_ref" not in output and "ev-1" not in output
    assert "_workspace_receipt" not in output and "私密摘要" not in output


@pytest.mark.parametrize(
    "events", [[], [event("text_delta", delta="未完成")], [event("error", error="sk-sensitive-value")]]
)
def test_missing_completion_is_failure_and_never_persisted(executor, events):
    agent = Mock()
    agent.stream.return_value = iter(events)
    output = "".join(executor._stream(agent, None, [], "问题"))
    assert '"event": "error"' in output
    assert '"event": "done"' not in output
    assert "sk-sensitive-value" not in output
    executor.interface.api_client.api.create_chat_session_content.assert_not_called()


def test_browser_close_interrupts_and_closes_sdk(executor):
    agent = Mock()
    closed = []

    def events():
        try:
            yield event("text_delta", delta="第一段")
            yield event("done", result=SimpleNamespace(text="第一段"))
        finally:
            closed.append(True)

    agent.stream.return_value = events()
    stream = executor._stream(agent, None, [], "问题")
    next(stream)
    stream.close()
    agent.interrupt.assert_called_once()
    agent.close.assert_called_once()
    assert closed == [True]
    executor.interface.api_client.api.create_chat_session_content.assert_not_called()


def test_completion_does_not_call_storage_owned_by_the_caller(executor):
    agent = Mock()
    agent.stream.return_value = iter([event("text_delta", delta="回答"), event("done", result=None)])
    executor.interface.api_client.api.create_chat_session_content.side_effect = RuntimeError("storage-is-caller-owned")
    output = "".join(executor._stream(agent, None, [], "问题"))
    assert '"event": "error"' not in output
    assert '"event": "done"' in output
    executor.interface.api_client.api.create_chat_session_content.assert_not_called()


def test_close_before_first_chunk_releases_prepared_sdk(executor):
    agent = Mock()
    executor.prepare = Mock(return_value=(agent, None, [], "问题"))
    stream = executor.execute_stream()
    stream.close()
    stream.close()
    agent.close.assert_called_once()
    agent.stream.assert_not_called()


def test_stream_start_failure_is_sanitized_and_closes_sdk(executor):
    agent = Mock()
    agent.stream.side_effect = RuntimeError("synthetic-secret")
    output = "".join(executor._stream(agent, None, [], "问题"))
    assert '"event": "error"' in output
    assert "synthetic-secret" not in output
    agent.close.assert_called_once()


def test_delayed_iterator_restores_context_and_closes_inside_it():
    identity = contextvars.ContextVar("test_identity", default="none")
    identity.set("alice")
    captured = contextvars.copy_context()
    seen = []

    def iterator():
        try:
            seen.append(identity.get())
            yield identity.get()
        finally:
            seen.append(identity.get())

    stream = iterate_in_context(iterator(), captured)
    identity.set("bob")
    assert next(stream) == "alice"
    stream.close()
    assert seen == ["alice", "alice"]
    assert identity.get() == "bob"


@pytest.fixture(scope="module")
def tracing_runtime():
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    yield provider, exporter
    provider.shutdown()


@pytest.mark.parametrize(("streaming", "agui"), [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("async_tool", [False, True])
@pytest.mark.parametrize("tracing", [False, True])
def test_real_sdk_tool_roundtrip(
    executor, tmp_path, monkeypatch, tracing_runtime, streaming, async_tool, tracing, agui
):
    """回环 HTTP 固定模型响应，实际 SDK 执行工具并完成第二轮请求。"""
    if importlib.util.find_spec("hermes_core") is None or (
        tracing and importlib.util.find_spec("bkai_otel_hermes") is None
    ):
        pytest.skip("可选 SDK 未安装；私有运行时验收必须执行本项")
    from hermes_core import HermesTool
    from opentelemetry.trace import SpanKind

    from ai_agent.services.tool_presentation import bound_tool_result_for_model

    calls, requests = [], []

    def query(metric: str) -> dict:
        """返回当前请求允许的样例指标。"""
        calls.append(metric)
        return bound_tool_result_for_model({"result": "cpu=25", "api_key": "synthetic-secret-for-redaction"})

    async def query_async(metric: str) -> dict:
        """返回当前请求允许的样例指标。"""
        return query(metric)

    tool = HermesTool(
        name="query",
        description="Return a synthetic metric sample",
        parameters={"type": "object", "properties": {"metric": {"type": "string"}}, "required": ["metric"]},
        handler=query_async if async_tool else query,
    )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = json.dumps({"object": "list", "data": [{"id": "gpt-4o-mini", "object": "model"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "messages" not in payload:
                self.send_error(404)
                return
            requests.append(payload)
            has_result = any(row.get("role") == "tool" for row in payload["messages"])
            message = {"role": "assistant", "content": "CPU=25" if has_result else None}
            if not has_result:
                message["tool_calls"] = [
                    {
                        "id": "call-cpu",
                        "type": "function",
                        "function": {"name": tool.name, "arguments": '{"metric":"cpu"}'},
                    }
                ]
            result = {
                "id": "synthetic-reply",
                "object": "chat.completion",
                "created": 1,
                "model": "gpt-4o-mini",
                "choices": [{"index": 0, "message": message, "finish_reason": "stop" if has_result else "tool_calls"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }
            self.send_response(200)
            if payload.get("stream"):
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                delta = {key: value for key, value in message.items() if value is not None}
                for call in delta.get("tool_calls", []):
                    call["index"] = 0
                chunk = {
                    **result,
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                }
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                chunk["choices"] = [{"index": 0, "delta": {}, "finish_reason": "stop" if has_result else "tool_calls"}]
                self.wfile.write(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())
            else:
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for feature in ("MESSAGES", "TOOL_DEFINITIONS", "TOOL_CONTENT"):
            monkeypatch.setenv(f"BKAI_OTEL_HERMES_CAPTURE_{feature}", str(tracing).lower())
        monkeypatch.setenv("BKAI_OTEL_HERMES_MAX_CONTENT_LENGTH", "8192")
        for name, value in {
            "AI_AGENT_HERMES_LLM_API_KEY": "synthetic",
            "AI_AGENT_HERMES_LLM_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
            "AI_AGENT_HERMES_LLM_MODEL": "gpt-4o-mini",
            "AI_AGENT_HERMES_LLM_PROVIDER": "synthetic",
            "AI_AGENT_HERMES_HOME": str(tmp_path),
            "AI_AGENT_HERMES_MAX_ITERATIONS": 3,
            "AI_AGENT_OTEL_ENABLED": tracing,
            "AI_AGENT_OTEL_CAPTURE_CONTENT": tracing,
        }.items():
            monkeypatch.setattr(settings, name, value, raising=False)
        executor.context = [{"role": "user", "content": "查询 CPU"}]
        executor.extra_tools = [tool]
        executor.interface.api_client.construct_tool = Mock(side_effect=AssertionError("Only host tools are allowed"))
        executor.config_manager.get_config.return_value = SimpleNamespace(
            role_prompt="先使用工具，再回答。",
            llm_model_name="gpt-4o-mini",
            agent_name="Synthetic Agent",
        )
        provider, exporter = tracing_runtime
        exporter.clear()
        with provider.get_tracer("synthetic-http").start_as_current_span(
            "HTTP synthetic", kind=SpanKind.SERVER
        ) as parent:
            parent_context = parent.get_span_context()
            if streaming:
                stream = executor.execute_stream()
                if agui:
                    from copy import deepcopy

                    from ai_agent.services.agui import ChatRun, stream_events
                    from ai_agent.services.agui_history import AguiSessionHistory

                    def save(**kwargs):
                        return {"result": True, "data": {"id": "saved", **deepcopy(kwargs["json"])}}

                    executor.interface.api_client.api.create_chat_session_content.side_effect = save
                    history = AguiSessionHistory(
                        executor.interface.api_client.api, "session-a", username="alice", turn_id="turn-a"
                    )
                    executor.agui_history = history
                    stream = stream_events(
                        "session-a",
                        stream,
                        history,
                        ChatRun("session-a", "alice"),
                        lambda error: pytest.fail(str(error)),
                    )
            else:
                assert executor.execute_invoke()["choices"][0]["delta"]["content"] == "CPU=25"
        if streaming:
            output = "".join(stream)
            assert ('"type": "RUN_FINISHED"' if agui else '"event": "done"') in output
            assert '"event": "error"' not in output and '"type": "RUN_ERROR"' not in output
            assert "synthetic-secret-for-redaction" not in output
        assert calls == ["cpu"]
        executor.interface.api_client.construct_tool.assert_not_called()
        assert any(
            row.get("role") == "tool" and "cpu=25" in str(row.get("content")) for row in requests[-1]["messages"]
        )
        if not (streaming and agui):
            executor.interface.api_client.api.create_chat_session_content.assert_not_called()
        else:
            assert executor.interface.api_client.api.create_chat_session_content.call_count == 3
        if tracing:
            spans = exporter.get_finished_spans()
            roots = [span for span in spans if span.name.startswith("invoke_agent")]
            assert len(roots) == 1
            expected_parent = parent_context.span_id
            if agui:
                (turn,) = [span for span in spans if span.name == "ai_whale.chat_turn"]
                assert turn.parent.span_id == parent_context.span_id
                assert turn.attributes["bk.turn.outcome"] == "complete"
                assert turn.attributes["bk.turn.time_to_first_text_seconds"] >= 0
                assert history.agent_trace_id == f"{parent_context.trace_id:032x}"
                assert history.agent_trace_id in output
                stored_extra = executor.interface.api_client.api.create_chat_session_content.call_args.kwargs["json"][
                    "property"
                ]["extra"]
                assert stored_extra["agent_trace_id"] == history.agent_trace_id
                expected_parent = turn.context.span_id
            assert roots[0].parent.span_id == expected_parent
            assert roots[0].context.trace_id == parent_context.trace_id
            assert roots[0].attributes["gen_ai.agent.description"]
            chats = [s for s in spans if s.attributes.get("gen_ai.operation.name") == "chat"]
            assert len(chats) == 2
            for chat in chats:
                attrs = chat.attributes
                assert attrs["gen_ai.request.model"] == "gpt-4o-mini"
                assert attrs["gen_ai.usage.input_tokens"] == 10 and attrs["gen_ai.usage.output_tokens"] == 5
                assert any(m["role"] == "system" for m in json.loads(attrs["gen_ai.input.messages"]))
                definitions = json.loads(attrs["gen_ai.tool.definitions"])
                (definition,) = [d.get("function", d) for d in definitions]
                assert definition["name"] == tool.name and definition["description"] == tool.description
                assert "metric" in definition["parameters"]["properties"]
            (execution,) = [s for s in spans if s.attributes.get("gen_ai.operation.name") == "execute_tool"]
            assert execution.attributes["gen_ai.tool.call.id"] == "call-cpu"
            assert execution.attributes["gen_ai.tool.name"] == tool.name
            assert "gen_ai.tool.call.result" in execution.attributes
            assert "synthetic-secret-for-redaction" not in str([dict(span.attributes) for span in spans])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_prepare_separates_static_role_prompt_from_ephemeral_runtime_prompt(monkeypatch):
    import sys
    import types

    from ai_agent.services import hermes_executor
    from ai_agent.services.hermes_history import HISTORY_INSTRUCTION
    from ai_agent.services.tool_presentation import build_runtime_system_prompt

    captured = {}

    class FakeAgentConfig:
        def __init__(self, **kwargs):
            captured["agent_config_kwargs"] = kwargs

    class FakeHermesAgent:
        def __init__(self, config, tools=None, telemetry=None):
            captured["tools"] = tools

    fake_hermes_core = types.ModuleType("hermes_core")
    fake_hermes_core.AgentConfig = FakeAgentConfig
    fake_hermes_core.HermesAgent = FakeHermesAgent
    fake_hermes_core.HermesTool = lambda **kwargs: SimpleNamespace(**kwargs)
    fake_hermes_core.TelemetryConfig = lambda **kwargs: SimpleNamespace(**kwargs)
    monkeypatch.setitem(sys.modules, "hermes_core", fake_hermes_core)
    monkeypatch.setattr(hermes_executor, "prepare_home", lambda: "/tmp/synthetic-hermes-home")
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_API_KEY", "synthetic-key", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_BASE_URL", "https://llm.example.com/v1", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_MODEL", "synthetic-model", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_PROVIDER", "synthetic", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_OTEL_ENABLED", False, raising=False)

    interface = SimpleNamespace(app_code="app", app_secret="sec", api_client=Mock())
    config_manager = Mock()
    config_manager.get_config.return_value = SimpleNamespace(
        tool_codes=[],
        mcp_server_config={},
        knowledgebase_ids=[],
        knowledge_ids=[],
        role_prompt="静态平台人设",
        llm_model_name="synthetic-model",
        agent_name="Synthetic",
    )
    runtime_prompt = build_runtime_system_prompt(
        bk_biz_id=42,
        mounted_tool_names=["publish_alert_diagnosis"],
        include_generative_ui=True,
    )
    assert "bk_biz_id=42" in runtime_prompt
    assert "以本规范为准" in runtime_prompt
    assert "publish_alert_diagnosis" in runtime_prompt

    # 1. Default: static role_prompt stays in system_prompt (cacheable); runtime prompt goes to ephemeral_system_prompt
    monkeypatch.setattr(settings, "AI_AGENT_USE_AIDEV_ROLE_PROMPT", True, raising=False)
    executor = HermesChatExecutor(
        interface,
        "session-layer",
        "agent-layer",
        "alice",
        [{"role": "user", "content": "查一下 CPU"}],
        config_manager,
        extra_system_prompt=runtime_prompt,
    )
    _, static_prompt, _, _ = executor.prepare()
    assert static_prompt == "静态平台人设"
    ephemeral = captured["agent_config_kwargs"]["extra_agent_kwargs"]["ephemeral_system_prompt"]
    assert HISTORY_INSTRUCTION in ephemeral
    assert "bk_biz_id=42" in ephemeral
    assert "静态平台人设" not in ephemeral

    # 2. Escape hatch: AI_AGENT_USE_AIDEV_ROLE_PROMPT=False drops AIDEV role_prompt (including copied session system)
    monkeypatch.setattr(settings, "AI_AGENT_USE_AIDEV_ROLE_PROMPT", False, raising=False)
    executor_off = HermesChatExecutor(
        interface,
        "session-layer",
        "agent-layer",
        "alice",
        [{"role": "hidden-system", "content": "静态平台人设"}, {"role": "user", "content": "查一下 CPU"}],
        config_manager,
        extra_system_prompt=runtime_prompt,
    )
    _, static_prompt_off, _, _ = executor_off.prepare()
    assert static_prompt_off is None
    assert "bk_biz_id=42" in captured["agent_config_kwargs"]["extra_agent_kwargs"]["ephemeral_system_prompt"]


def test_direct_provider_reasoning_effort_temperature_and_telemetry(monkeypatch):
    import sys
    import types

    from ai_agent.services import hermes_executor

    captured = {}

    class FakeAgentConfig:
        def __init__(self, **kwargs):
            captured["agent_config_kwargs"] = kwargs

    class FakeTelemetryConfig:
        def __init__(self, **kwargs):
            captured["telemetry_kwargs"] = kwargs

    fake_hermes_core = types.ModuleType("hermes_core")
    fake_hermes_core.AgentConfig = FakeAgentConfig
    fake_hermes_core.TelemetryConfig = FakeTelemetryConfig
    monkeypatch.setitem(sys.modules, "hermes_core", fake_hermes_core)
    monkeypatch.setattr(hermes_executor, "prepare_home", lambda: "/tmp/synthetic-hermes-home")
    monkeypatch.setattr(settings, "AI_AGENT_OTEL_ENABLED", False, raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_API_KEY", "synthetic-token", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_BASE_URL", "https://gateway.example.com/v1", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_MODEL", "synthetic-flash", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_PROVIDER", "custom-provider", raising=False)

    # 1. Default: reasoning_effort omitted, temperature kept
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_REASONING_EFFORT", "", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_TEMPERATURE", "", raising=False)
    hermes_executor.build_model_config("s1", "ignored", "app", "sec", 0.3)
    assert captured["agent_config_kwargs"]["request_overrides"] == {"temperature": 0.3}
    assert hermes_executor.resolve_hermes_provider_name() == "custom-provider"

    # 2. Explicit reasoning_effort + unset temperature (none)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_REASONING_EFFORT", "low", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_TEMPERATURE", "none", raising=False)
    hermes_executor.build_model_config("s1", "ignored", "app", "sec", 0.3)
    assert captured["agent_config_kwargs"]["request_overrides"] == {"reasoning_effort": "low"}

    # 3. Explicit Whale model selection routes direct family to direct base_url and non-direct models to LLMGW
    monkeypatch.setattr(settings, "AIDEV_AGENT_LLM_GW_ENDPOINT", "https://llmgw.example.invalid/v1", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_MODEL", "hy4-flash", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_PROVIDER", "tokenlink", raising=False)

    hermes_executor.build_model_config("s1", "hy4", "app", "sec", 0.3, explicit_model=True)
    assert captured["agent_config_kwargs"]["base_url"] == "https://gateway.example.com/v1"
    assert captured["agent_config_kwargs"]["model"] == "hy4"
    assert hermes_executor.resolve_hermes_provider_name(channel="direct") == "tokenlink"

    hermes_executor.build_model_config(
        "s1", "deepseek-v4.1-flash", "app", "sec", 0.3, reasoning_effort="low", explicit_model=True
    )
    assert captured["agent_config_kwargs"]["base_url"] == "https://llmgw.example.invalid/v1"
    assert captured["agent_config_kwargs"]["model"] == "deepseek-v4.1-flash"
    assert (
        captured["agent_config_kwargs"]["request_overrides"]["extra_headers"]["X-Model-Name"] == "deepseek-v4.1-flash"
    )
    assert captured["agent_config_kwargs"]["request_overrides"]["reasoning_effort"] == "low"
    assert hermes_executor.resolve_hermes_provider_name(channel="llmgw") == "bkaidev"

    # 4. Whitespace-only direct key falls back cleanly to bkaidev in both config and telemetry
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_API_KEY", "   ", raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_HERMES_LLM_PROVIDER", "", raising=False)
    hermes_executor.build_telemetry(SimpleNamespace(agent_name="Whale"), "agent-a", "alice")
    assert captured["telemetry_kwargs"]["provider_name"] == "bkaidev"


@pytest.mark.parametrize("enabled", [False, True])
def test_direct_diagnosis_respects_message_capture(monkeypatch, enabled):
    from ai_agent.services.direct_diagnosis import _record_messages

    pytest.importorskip("bkai_otel_hermes")
    monkeypatch.setenv("BKAI_OTEL_HERMES_CAPTURE_MESSAGES", str(enabled).lower())
    monkeypatch.setenv("BKAI_OTEL_HERMES_MAX_CONTENT_LENGTH", "1024")
    span = Mock()
    _record_messages(span, "查看告警 42 的 Trace 分析", "已读取分析")
    attrs = dict(call.args for call in span.set_attribute.call_args_list)
    if enabled:
        assert json.loads(attrs["gen_ai.input.messages"])[0]["role"] == "user"
        assert json.loads(attrs["gen_ai.output.messages"])[0]["parts"][0]["content"] == "已读取分析"
    else:
        assert attrs == {}

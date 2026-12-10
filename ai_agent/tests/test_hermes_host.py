"""入口身份隔离及宿主流式统计回归，不调用业务服务。"""

import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.test import override_settings

from ai_agent.services.hermes_executor import HermesChatExecutor
from ai_agent.services.metrics_reporter import EnhancedStreamingResponseWrapper, StreamingMetricsTracker


def test_error_sse_is_not_reported_as_completed():
    reporter = Mock()
    tracker = StreamingMetricsTracker(reporter, "CreateChatCompletionResource", "agent", "alice")
    interface = SimpleNamespace(api_client=Mock())
    executor = HermesChatExecutor(interface, "session", "agent", "alice", [], Mock())
    executor.on_error = tracker.on_streaming_error
    agent = Mock()
    agent.stream.return_value = iter([])
    stream = EnhancedStreamingResponseWrapper(executor._stream(agent, None, [], "问题"), tracker)
    assert '"event": "error"' in "".join(stream._monitored_generator())
    statuses = [call.kwargs["status"] for call in reporter.report_request.call_args_list]
    assert statuses.count("error") == 1
    assert "completed" not in statuses


def test_response_close_propagates_to_sdk():
    agent = Mock()
    agent.stream.return_value = iter([SimpleNamespace(type="text_delta", delta="首段")])
    executor = HermesChatExecutor(SimpleNamespace(api_client=Mock()), "session", "agent", "alice", [], Mock())
    tracker = StreamingMetricsTracker(Mock(), "CreateChatCompletionResource", "agent", "alice")
    response = EnhancedStreamingResponseWrapper(
        executor._stream(agent, None, [], "问题"), tracker
    ).as_streaming_response()
    next(iter(response))
    response.close()
    agent.interrupt.assert_called_once()
    agent.close.assert_called_once()


def test_response_close_before_iteration_releases_prepared_sdk():
    agent = Mock()
    executor = HermesChatExecutor(SimpleNamespace(api_client=Mock()), "session", "agent", "alice", [], Mock())
    executor.prepare = Mock(return_value=(agent, None, [], "问题"))
    tracker = StreamingMetricsTracker(Mock(), "CreateChatCompletionResource", "agent", "alice")
    response = EnhancedStreamingResponseWrapper(executor.execute_stream(), tracker).as_streaming_response()
    response.close()
    agent.close.assert_called_once()
    agent.stream.assert_not_called()


@pytest.fixture
def agent_client():
    source = {
        "agent_name": "Synthetic agent",
        "prompt_setting": {
            "content": [{"role": "system", "content": "只读查询"}],
            "llm_code": "model",
            "non_thinking_llm": "",
        },
        "knowledgebase_settings": {"knowledgebases": []},
        "related_tools": [],
        "conversation_settings": {"opening_remark": "", "commands": []},
        "mcp_server_config": {"mcpServers": {"synthetic-metadata": {"url": "https://mcp.example.com"}}},
    }
    client = Mock()
    client.retrieve_agent_config.side_effect = lambda code: deepcopy(source)
    client.get_chat_session_context.side_effect = lambda code: [{"role": "user", "content": "查看 CPU"}]
    return client


@pytest.mark.parametrize("backend", ["aidev", "hermes"])
def test_entrypoint_matches_mcp_token_and_tenant_to_current_user(monkeypatch, backend, agent_client):
    from ai_agent.core import aidev_interface, custom_config_manager
    from ai_agent.services import hermes_executor

    monkeypatch.setattr(hermes_executor, "require_runtime", lambda: None)
    request = SimpleNamespace(user=SimpleNamespace(username="alice", tenant_id="tenant-a"))
    monkeypatch.setattr(custom_config_manager, "get_local_request", lambda: request)
    monkeypatch.setattr(custom_config_manager, "ENV_MODE", "open")
    create_token = Mock(
        side_effect=lambda request: {"access_token": f"token-{request.user.username}-{request.user.tenant_id}"}
    )
    monkeypatch.setattr(custom_config_manager, "_create_access_token_open", create_token)
    interface = aidev_interface.AIDevInterface.__new__(aidev_interface.AIDevInterface)
    interface.api_client = agent_client
    interface.retrieve_chat_session = Mock(return_value={"data": {}})
    captured = []

    def capture(config_manager):
        config = config_manager.get_config("agent", agent_client)
        captured.append(config.mcp_server_config["synthetic-metadata"]["headers"])

    def invoke(executor):
        capture(executor.config_manager)
        return {"ok": True}

    def build_agent(**kwargs):
        capture(kwargs["config_manager_class"])
        return SimpleNamespace(execute=lambda _: {"ok": True})

    monkeypatch.setattr(HermesChatExecutor, "execute_invoke", invoke)
    monkeypatch.setattr(aidev_interface.AgentInstanceFactory, "build_agent", build_agent)
    monkeypatch.setattr(aidev_interface, "get_langfuse_callback", lambda: None)
    identities = [("alice", "tenant-a"), ("alice", "tenant-b"), ("bob", "tenant-a"), ("alice", "tenant-a")]
    with override_settings(AI_AGENT_BACKEND=backend, ENABLE_MULTI_TENANT_MODE=True):
        for username, tenant_id in identities:
            request.user.username = username
            request.user.tenant_id = tenant_id
            result = interface.create_chat_completion(
                session_code="session",
                execute_kwargs={"stream": False},
                agent_code="agent",
                username=request.user.username,
            )
            assert result == {"ok": True}
            assert captured[-1]["X-Bk-Tenant-Id"] == tenant_id
            assert json.loads(captured[-1]["X-Bkapi-Authorization"]) == {
                "access_token": f"token-{username}-{tenant_id}"
            }
    assert agent_client.retrieve_agent_config.call_count == 4
    assert create_token.call_count == 3


@pytest.mark.parametrize(
    ("username", "tenant_id", "expected_error"),
    [("alice", "", "缺少租户 ID"), ("", "tenant-a", "无法识别 MCP 调用用户")],
)
def test_mcp_skips_token_acquisition_when_identity_is_incomplete(
    monkeypatch, agent_client, username, tenant_id, expected_error
):
    from ai_agent.core import custom_config_manager

    request = SimpleNamespace(user=SimpleNamespace(username=username, tenant_id=tenant_id), COOKIES={}, session={})
    monkeypatch.setattr(custom_config_manager, "get_local_request", lambda: request)
    monkeypatch.setattr(custom_config_manager, "ENV_MODE", "open")
    create_token = Mock()
    monkeypatch.setattr(custom_config_manager, "_create_access_token_open", create_token)

    with override_settings(ENABLE_MULTI_TENANT_MODE=True), pytest.raises(ValueError, match=expected_error):
        custom_config_manager.CustomConfigManager.for_request().get_config("agent", agent_client)
    create_token.assert_not_called()


def test_mcp_sends_default_tenant_when_single_tenant_user_has_no_tenant(monkeypatch, agent_client):
    from ai_agent.core import custom_config_manager

    request = SimpleNamespace(user=SimpleNamespace(username="alice", tenant_id=""))
    monkeypatch.setattr(custom_config_manager, "get_local_request", lambda: request)
    monkeypatch.setattr(custom_config_manager, "ENV_MODE", "open")
    create_token = Mock(return_value={"access_token": "token-default"})
    monkeypatch.setattr(custom_config_manager, "_create_access_token_open", create_token)

    with override_settings(ENABLE_MULTI_TENANT_MODE=False):
        config = custom_config_manager.CustomConfigManager.for_request().get_config("agent", agent_client)
    headers = config.mcp_server_config["synthetic-metadata"]["headers"]
    assert headers["X-Bk-Tenant-Id"] == "default"
    assert json.loads(headers["X-Bkapi-Authorization"]) == {"access_token": "token-default"}
    create_token.assert_called_once_with(request)


def test_mcp_config_strips_unknown_aidev_metadata_keys(monkeypatch, agent_client):
    from ai_agent.core import custom_config_manager

    source = {
        "agent_name": "Synthetic agent",
        "prompt_setting": {
            "content": [{"role": "system", "content": "只读查询"}],
            "llm_code": "model",
            "non_thinking_llm": "",
        },
        "knowledgebase_settings": {"knowledgebases": []},
        "related_tools": [],
        "conversation_settings": {"opening_remark": "", "commands": []},
        "mcp_server_config": {
            "mcpServers": {
                "synthetic-metadata": {
                    "url": "https://mcp.example.com/sse/",
                    "transport": "sse",
                    "credential_type": "null",
                    "selected_tools": ["list_clusters"],
                    "future_extra_field": {"nested": True},
                }
            }
        },
    }
    agent_client.retrieve_agent_config.side_effect = lambda code: deepcopy(source)
    request = SimpleNamespace(user=SimpleNamespace(username="alice", tenant_id="default"))
    monkeypatch.setattr(custom_config_manager, "get_local_request", lambda: request)
    monkeypatch.setattr(custom_config_manager, "ENV_MODE", "open")
    monkeypatch.setattr(
        custom_config_manager, "_create_access_token_open", Mock(return_value={"access_token": "token-default"})
    )

    with override_settings(ENABLE_MULTI_TENANT_MODE=False):
        config = custom_config_manager.CustomConfigManager.for_request().get_config("agent", agent_client)
    server_cfg = config.mcp_server_config["synthetic-metadata"]
    assert server_cfg["url"] == "https://mcp.example.com/sse/"
    assert server_cfg["transport"] == "sse"
    assert "selected_tools" not in server_cfg
    assert "credential_type" not in server_cfg
    assert "future_extra_field" not in server_cfg
    assert config.mcp_server_selected_tools == {"synthetic-metadata": ["list_clusters"]}


def test_real_config_manager_preserves_selected_tools_for_hermes_legacy_mcp(monkeypatch, agent_client):
    import sys
    import types

    import aidev_agent.packages.langchain.tools.base as tools_base

    from ai_agent.core import custom_config_manager
    from ai_agent.services import hermes_executor

    source = {
        "agent_name": "Synthetic agent",
        "prompt_setting": {
            "content": [{"role": "system", "content": "只读查询"}],
            "llm_code": "synthetic-model",
            "non_thinking_llm": "",
        },
        "knowledgebase_settings": {"knowledgebases": []},
        "related_tools": [],
        "conversation_settings": {"opening_remark": "", "commands": []},
        "mcp_server_config": {
            "mcpServers": {
                "synthetic-metadata": {
                    "url": "https://mcp.example.com/sse/",
                    "transport": "sse",
                    "credential_type": "null",
                    "selected_tools": ["list_clusters"],
                }
            }
        },
    }
    agent_client.retrieve_agent_config.side_effect = lambda code: deepcopy(source)
    request = SimpleNamespace(user=SimpleNamespace(username="alice", tenant_id="default"))
    monkeypatch.setattr(custom_config_manager, "get_local_request", lambda: request)
    monkeypatch.setattr(custom_config_manager, "ENV_MODE", "open")
    monkeypatch.setattr(
        custom_config_manager, "_create_access_token_open", Mock(return_value={"access_token": "token-default"})
    )

    captured = {}
    mcp_calls = []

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

    def fake_make_mcp_tools(server_cfg):
        mcp_calls.append(deepcopy(server_cfg))
        return [
            SimpleNamespace(name="list_clusters", description="clusters", args_schema=None, func=lambda: "ok"),
            SimpleNamespace(name="unselected_tool", description="other", args_schema=None, func=lambda: "no"),
        ]

    monkeypatch.setattr(tools_base, "make_mcp_tools", fake_make_mcp_tools)

    interface = SimpleNamespace(app_code="app", app_secret="sec", api_client=agent_client)
    config_manager = custom_config_manager.CustomConfigManager.for_request()
    with override_settings(
        ENABLE_MULTI_TENANT_MODE=False,
        AI_AGENT_HERMES_LLM_API_KEY="synthetic-key",
        AI_AGENT_HERMES_LLM_BASE_URL="https://llm.example.com/v1",
        AI_AGENT_HERMES_LLM_MODEL="synthetic-model",
        AI_AGENT_HERMES_LLM_PROVIDER="synthetic",
        AI_AGENT_OTEL_ENABLED=False,
    ):
        executor = HermesChatExecutor(
            interface,
            "session-real-cfg",
            "agent",
            "alice",
            [{"role": "user", "content": "查集群"}],
            config_manager,
            host_tools_only=False,
        )
        executor.prepare()

    assert len(mcp_calls) == 1
    assert "selected_tools" not in mcp_calls[0]["synthetic-metadata"]
    assert [tool.name for tool in captured["tools"]] == ["list_clusters"]


def test_create_chat_session_skips_hidden_role_when_custom_prompt_has_no_role_content():
    from ai_agent.core import aidev_interface

    interface = aidev_interface.AIDevInterface.__new__(aidev_interface.AIDevInterface)
    interface.api_client = SimpleNamespace(
        api=SimpleNamespace(
            create_chat_session=Mock(return_value={"result": True, "data": {"session_code": "s-1", "role_info": {}}})
        )
    )
    interface.create_chat_session_content = Mock()

    res = interface.create_chat_session({"session_code": "s-1"}, username="alice")
    assert res["result"] is True
    interface.create_chat_session_content.assert_not_called()


def test_runtime_absence_is_explicit(monkeypatch):
    from django.core.exceptions import ImproperlyConfigured

    from ai_agent.services import hermes_runtime

    monkeypatch.setattr(hermes_runtime, "runtime_available", lambda: False)
    with pytest.raises(ImproperlyConfigured, match="SDK 未安装"):
        hermes_runtime.require_runtime()

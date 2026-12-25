"""验证会话、过程和工具详情之间的消息关联。"""

import json
from types import SimpleNamespace
from unittest.mock import Mock, patch
from typing import cast

import pytest
from django.db.models import Q
from rest_framework import serializers

from apm_web.llm.adapter.utils import text_message
from apm_web.llm.builders.messages import build_process, build_session, build_tool
from apm_web.llm.resources import ListSessionMessagesResource
from bkmonitor.data_source.data_source import q_to_conditions
from apm_web.strategy.dispatch.entity import EntitySet

DEFAULT = cast(EntitySet, SimpleNamespace(service_names=[]))
INPUT = "gen_ai.input.messages"
OUTPUT = "gen_ai.output.messages"
CALL = {"type": "tool_call", "id": "shared", "name": "lookup", "arguments": {"n": 1}}


def span(sid: str, operation: str, parent: str = "", /, **attrs) -> dict:
    return {
        "trace_id": "trace",
        "span_id": sid,
        "parent_span_id": parent,
        "span_name": operation,
        "start_time": 1000,
        "end_time": 3500,
        "elapsed_time": 2500,
        "status": {"code": 1},
        "resource": {"service.name": "demo"},
        "attributes": {"gen_ai.operation.name": operation, **attrs},
    }


def model(sid: str, parent: str, *parts: dict) -> dict:
    return span(sid, "chat", parent, **{OUTPUT: [{"role": "assistant", "parts": list(parts) or [CALL]}]})


def tool(sid: str, parent: str) -> dict:
    attrs = {"gen_ai.tool.call.id": "shared", "gen_ai.tool.name": "lookup"}
    return span(sid, "execute_tool", parent, **attrs)


def test_session_orders_turns_and_skips_history_and_unfinished_answers():
    history = [text_message(role, role) for role in ("system", "user", "assistant")]
    first = span(
        "main",
        "invoke_agent",
        **{INPUT: [*history, text_message("user", "q")], OUTPUT: [text_message("assistant", "a")]},
    )
    second = model("next", "")
    second["trace_id"] = "next"
    second["attributes"][INPUT] = [text_message("user", "q2"), text_message("tool", "result")]

    data = build_session(["next", "trace"], [second, first], [], DEFAULT)
    assert [(m["role"], m["content"]) for m in data["messages"]] == [("user", "q"), ("assistant", "a"), ("user", "q2")]
    assert [link["trace_id"] for link in data["links"]] == ["trace", "trace", "next"]


def test_process_removes_only_the_repeated_final_text():
    answer = {"type": "text", "content": "answer"}
    thought = {"type": "reasoning", "content": "step"}
    main = span("main", "invoke_agent", **{OUTPUT: [text_message("assistant", "answer")]})
    spans = [main, model("first", "main", answer), model("last", "main", thought, answer)]

    data = build_process(spans, DEFAULT)
    assert [(m["role"], m["content"]) for m in data["messages"]] == [("assistant", "answer"), ("reasoning", ["step"])]
    assert "duration" not in data["messages"][-1]
    assert (data["links"][-1]["output_index"], data["links"][-1]["part_index"]) == (0, 0)
    assert [link["span_id"] for link in data["links"]] == ["first", "last"]


def test_call_ids_are_scoped_to_the_nearest_agent_across_wrappers():
    spans = [
        span("root", "invoke_agent"),
        span("task", "wrapper", "root"),
        model("a", "task"),
        tool("delegate", "root"),
        span("child", "invoke_agent", "delegate"),
        model("b", "child"),
        span("nested", "wrapper", "child"),
        tool("child-tool", "nested"),
    ]
    data = build_process(spans, DEFAULT)
    outer, inner = data["links"]
    assert (outer["span_id"], outer["agent_span_id"], outer["tool_span_id"]) == ("a", "root", "delegate")
    assert (inner["span_id"], inner["agent_span_id"], inner["tool_span_id"]) == ("b", "child", "child-tool")
    assert inner["parent_agent_span_id"] == "root"
    assert inner["parent_tool_span_id"] == outer["tool_span_id"]
    assert len({m["message_id"] for m in data["messages"]}) == 4
    assert len({m["tool_call_id"] for m in data["messages"] if m["role"] == "tool"}) == 2


@pytest.mark.parametrize(("requests", "results"), [(1, 0), (1, 2), (2, 1)])
def test_only_unique_matches_link_to_tool_execution(requests, results):
    spans = [span("root", "invoke_agent")]
    spans.extend(model(f"m{i}", "root") for i in range(requests))
    spans.extend(tool(f"t{i}", "root") for i in range(results))

    data = build_process(spans, DEFAULT)
    assert [m["role"] for m in data["messages"]] == ["assistant"] * requests
    assert all("tool_span_id" not in link for link in data["links"])


def test_tool_detail_updates_failed_call_in_place():
    execution = tool("exec", "root")
    execution["status"] = {"code": 2}
    data = build_process([span("root", "invoke_agent"), model("m", "root"), execution], DEFAULT)
    call, result = data["messages"]
    assert data["links"][0]["content_state"] == "deferred"
    assert data["links"][0]["tool_message_id"] == result["message_id"]
    assert call["tool_calls"][0]["id"] == result["tool_call_id"]
    assert json.loads(call["tool_calls"][0]["function"]["arguments"]) == {"n": 1}
    assert (result["status"], result["duration"], result["content"]) == ("error", 2.5, "")

    execution["status"] = {"code": 2, "message": "failed"}
    execution["attributes"].update(
        {
            "gen_ai.tool.description": "lookup value",
            "gen_ai.tool.call.arguments": {"n": 1},
            "gen_ai.tool.call.result": {"ok": False},
        }
    )
    detail = build_tool([execution], DEFAULT)
    updated, error = detail["messages"]
    assert detail["links"][0]["content_state"] == "loaded"
    assert [m["id"] for m in detail["messages"]] == [call["message_id"], result["message_id"]]
    assert updated["tool_calls"][0]["function"]["description"] == "lookup value"
    assert error["tool_call_id"] == result["tool_call_id"]
    assert (error["status"], error["error"], json.loads(error["content"])) == ("error", "failed", {"ok": False})


def test_aidev_legacy_agent_uses_the_model_output():
    topology = cast(
        EntitySet,
        SimpleNamespace(service_names=["demo"], get_system=lambda _: {"is_support_llm": True, "product": "aidev"}),
    )
    agent = span("root", "agent.execution")
    agent["attributes"] = {"agent.session.input": "q"}
    chat = span("model", "chat_model.generate", "root")
    chat["attributes"] = {"llm.output": [{"type": "ai", "content": "a"}]}

    data = build_session(["trace"], [agent], [chat], topology)
    assert [m["content"] for m in data["messages"]] == ["q", "a"]
    assert build_process([agent, chat], topology)["messages"] == []

    agent["attributes"]["agent.session.output"] = "summary"
    assert build_session(["trace"], [agent], [chat], topology)["messages"][-1]["content"] == "summary"
    assert build_process([agent, chat], topology)["messages"][0]["content"] == "a"


def test_unknown_execution_status_keeps_reported_tool_output():
    execution = tool("exec", "root")
    execution["status"] = {"code": 0}
    execution["attributes"]["gen_ai.tool.call.result"] = "value"
    data = build_tool([execution], DEFAULT)
    assert data["messages"][-1]["content"] == "value"
    assert data["links"][0]["tool_status"] == "unknown"


def test_detached_tools_do_not_match_by_id_alone():
    data = build_process([model("m", "missing"), tool("t", "other")], DEFAULT)
    assert data["links"][0]["content_state"] == "unmatched"
    assert len(data["messages"]) == 1


REQUEST = {"bk_biz_id": 2, "app_name": "demo"}


@pytest.mark.parametrize(
    "params",
    [
        {"mode": "session"},
        {"mode": "process"},
        {"mode": "tool", "span_id": "s"},
        {"mode": "tool", "trace_id": "t"},
        {"mode": "session", "session_id": "s", "start_time": 3},
        {"mode": "session", "session_id": "s", "start_time": 3, "end_time": 2},
        {"mode": "session", "session_id": "s", "limit": 31},
    ],
)
def test_mode_parameters(params):
    assert not ListSessionMessagesResource.RequestSerializer(data={**REQUEST, **params}).is_valid()


@pytest.fixture
def query(settings):
    settings.LLM_BIZ_LIST = [2]
    topology = SimpleNamespace(
        service_names=["demo"], get_system=lambda _: {"is_support_llm": True, "product": "aidev"}
    )
    with (
        patch("apm_web.llm.resources.Application.objects.get"),
        patch("apm_web.llm.resources.EntitySet", return_value=topology),
        patch("apm_web.llm.resources.get_query", return_value=Mock(QUERY_MAX_LIMIT=10000)) as get,
    ):
        yield get.return_value


def test_first_page_fetches_only_one_agent_per_turn_and_checks_session(query):
    question = [text_message("user", "question")]
    query.query_group_list.return_value = ["trace", "older"]
    agent = span("main", "invoke_agent", **{INPUT: question, "gen_ai.conversation.id": "s"})
    query.query_trace_preview.return_value = [agent]
    params = {**REQUEST, "mode": "session", "session_id": "s", "limit": 1}
    data = ListSessionMessagesResource().request(params)
    assert data["has_more"] and data["links"][0]["status"] == "stop"
    assert query.query_group_list.call_args.args[-1] == 2
    query.query_trace_preview.assert_called_once()
    assert query.query_trace_preview.call_args.args == (["trace"],)
    options = query.query_trace_preview.call_args.kwargs
    assert "attributes.gen_ai.tool.call.result" not in options["fields"]
    conditions = {c["key"]: c["value"] for c in q_to_conditions(options["extra_filter"])}
    assert conditions == {
        "attributes.gen_ai.operation.name": ["invoke_agent", "invoke_workflow"],
        "span_name": ["agent.execution"],
    }
    agent["attributes"]["gen_ai.conversation.id"] = "other"
    assert ListSessionMessagesResource().request(params)["messages"] == []


def test_process_queries_once_and_fails_instead_of_returning_partial_trace(query):
    row = model("m", "root")
    query.query_by_group_ids.return_value = [span("root", "invoke_agent"), row, row, tool("t", "root")]
    params = {**REQUEST, "mode": "process", "trace_id": "trace"}
    data = ListSessionMessagesResource().request(params)
    assert [m["role"] for m in data["messages"]] == ["assistant", "tool"]
    query.query_by_group_ids.assert_called_once()
    args, kwargs = query.query_by_group_ids.call_args
    assert args == ("trace_id", ["trace"]) and set(kwargs) == {"fields"}
    assert not {
        "events",
        "attributes.gen_ai.input.messages",
        "attributes.gen_ai.tool.call.result",
        "attributes.gen_ai.tool.call.arguments",
        "attributes.gen_ai.tool.definitions",
    }.intersection(kwargs["fields"])
    query.QUERY_MAX_LIMIT = 4
    with pytest.raises(serializers.ValidationError):
        ListSessionMessagesResource().request(params)


def test_tool_cannot_read_a_different_trace_or_non_tool_span(query):
    other = tool("t", "root")
    other["trace_id"] = "other"
    query.query_by_group_ids.return_value = [other, model("t", "root")]
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "tool", "trace_id": "trace", "span_id": "t"})
    assert data["messages"] == []
    args, kwargs = query.query_by_group_ids.call_args
    assert args == ("span_id", ["t"]) and kwargs["extra_filter"] == Q(trace_id__eq=["trace"])
    assert kwargs["limit"] == 1 and "attributes.gen_ai.tool.call.result" in kwargs["fields"]


def test_disabled_application_never_queries_spans(settings, query):
    settings.LLM_BIZ_LIST = []
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "process", "trace_id": "trace"})
    assert data["messages"] == data["links"] == []
    query.query_by_group_ids.assert_not_called()


def test_legacy_empty_output_fetches_only_latest_model_output(query):
    agent = span("root", "agent.execution")
    agent["attributes"] = {"agent.session.input": "q", "agent.session.output": "[]"}
    latest = model("last", "root", {"type": "text", "content": "answer"})
    query.query_group_list.return_value = ["trace"]
    query.query_trace_preview.side_effect = [[agent], [latest]]
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "session", "session_id": "s"})
    assert [m["content"] for m in data["messages"]] == ["q", "answer"]
    assert "attributes.gen_ai.input.messages" not in query.query_trace_preview.call_args.kwargs["fields"]

    agent["attributes"]["agent.session.output"] = "summary"
    latest["attributes"]["gen_ai.conversation.id"] = "other"
    query.query_trace_preview.side_effect = [[agent], [latest]]
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "session", "session_id": "s"})
    assert [m["content"] for m in data["messages"]] == ["q", "summary"]


def test_parallel_models_deduplicate_by_end_time():
    late = model("first", "", {"type": "text", "content": "answer"})
    early = model("next", "", {"type": "text", "content": "step"})
    late.update(start_time=1, end_time=5000)
    data = build_process([late, early], DEFAULT)
    assert [m["content"] for m in data["messages"]] == ["step"]

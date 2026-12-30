"""验证会话问答与单轮过程的小鲸消息。"""

import gzip
import json
from fnmatch import fnmatchcase
from types import SimpleNamespace
from unittest.mock import Mock, patch
from typing import cast

import pytest
from django.db.models import Q
from rest_framework import serializers
from rest_framework.test import APIRequestFactory

from apm_web.llm.adapter import message_fields
from apm_web.llm.adapter.utils import text_message
from apm_web.llm.adapter.message_fields import adapt_messages
from apm_web.llm.builders import messages
from apm_web.llm.resources import ListSessionMessagesResource
from apm_web.llm.views import LLMViewSet
from bkmonitor.data_source.data_source import BkApmTraceDataSource, q_to_conditions
from bkmonitor.views.renderers import MonitorJSONRenderer
from constants.apm import LLMProduct
from apm_web.strategy.dispatch.entity import EntitySet

DEFAULT = cast(EntitySet, SimpleNamespace(service_names=[]))
DEFAULT_AIDEV = cast(
    EntitySet,
    SimpleNamespace(service_names=["demo"], get_system=lambda _: {"is_support_llm": True, "product": "aidev"}),
)
INPUT = "gen_ai.input.messages"
OUTPUT = "gen_ai.output.messages"
DEFINITIONS = "gen_ai.tool.definitions"
CALL = {"type": "tool_call", "id": "shared", "name": "lookup", "arguments": {"n": 1}}


def build_process(rows, entity_set):
    return messages.ProcessBuilder(rows, adapt_messages(rows, entity_set)).build()


def build_session(first, last, entity_set):
    return messages.build_session(adapt_messages(first, entity_set), adapt_messages(last, entity_set))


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
    second.update(trace_id="next", start_time=4000, end_time=6500)
    second["attributes"][INPUT] = [text_message("user", "q2"), text_message("tool", "result")]

    data = build_session([second, first], [], DEFAULT)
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
    assert set(data) == {"messages"}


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
    for row in spans:
        if row["attributes"]["gen_ai.operation.name"] == "execute_tool":
            row["attributes"]["gen_ai.tool.call.result"] = row["span_id"]
    data = build_process(spans, DEFAULT)
    outer, parent, inner, child = data["messages"]
    assert [parent["content"], child["content"]] == ["delegate", "child-tool"]
    assert outer["tool_calls"][0]["id"] == parent["tool_call_id"]
    assert inner["tool_calls"][0]["id"] == child["tool_call_id"]
    assert len({m["message_id"] for m in data["messages"]}) == 4
    assert len({m["tool_call_id"] for m in data["messages"] if m["role"] == "tool"}) == 2


@pytest.mark.parametrize(("requests", "results"), [(1, 0), (1, 2), (2, 1)])
def test_process_omits_unmatched_or_ambiguous_calls(requests, results):
    spans = [span("root", "invoke_agent")]
    spans.extend(model(f"m{i}", "root") for i in range(requests))
    spans.extend(tool(f"t{i}", "root") for i in range(results))

    data = build_process(spans, DEFAULT)
    assert data == {"messages": []}


def test_process_includes_tool_arguments_output_and_error():
    execution = tool("exec", "root")
    execution["status"] = {"code": 2, "message": "failed"}
    execution["attributes"].update(
        {
            "gen_ai.tool.type": "skill",
            "gen_ai.tool.call.arguments": {"n": 1},
            "gen_ai.tool.call.result": {"ok": False},
        }
    )
    data = build_process([span("root", "invoke_agent"), model("m", "root"), execution], DEFAULT)
    call, error = data["messages"]
    invocation = call["tool_calls"][0]
    assert invocation["function"] == {"name": "lookup", "arguments": '{"n":1}', "function_type": "skill"}
    assert error["tool_call_id"] == invocation["id"]
    assert (error["status"], error["error"], error["duration"]) == ("error", "failed", 2.5)
    assert json.loads(error["content"]) == {"ok": False}


@pytest.mark.parametrize("description", ["  \n", 123])
def test_process_omits_blank_or_non_text_tool_description(description):
    execution = tool("exec", "root")
    execution["attributes"]["gen_ai.tool.description"] = description
    data = build_process([span("root", "invoke_agent"), model("m", "root"), execution], DEFAULT)
    assert "description" not in data["messages"][0]["tool_calls"][0]["function"]


def test_process_uses_only_the_calling_models_tool_definitions():
    first = model("first", "root", {**CALL, "id": "one"})
    first["attributes"][DEFINITIONS] = [{"name": "lookup", "description": "第一轮定义"}]
    second = model("second", "root")
    second["attributes"][DEFINITIONS] = json.dumps(
        [
            {"name": "other", "description": "其他工具"},
            {"type": "function", "function": {"name": "lookup", "description": "第二轮定义"}},
        ]
    )
    one, two = tool("one", "root"), tool("two", "root")
    one["attributes"].update({"gen_ai.tool.call.id": "one", "gen_ai.tool.description": "工具自身描述"})
    two["attributes"]["gen_ai.tool.description"] = " "
    rows = [span("root", "invoke_agent"), first, one, second, two]
    messages = build_process(rows, DEFAULT)["messages"]
    assert [m["tool_calls"][0]["function"]["description"] for m in messages if "tool_calls" in m] == [
        "工具自身描述",
        "第二轮定义",
    ]

    second["attributes"][DEFINITIONS] = [{"name": "other", "description": "其他工具"}]
    assert "description" not in build_process(rows, DEFAULT)["messages"][2]["tool_calls"][0]["function"]


def test_aidev_legacy_agent_uses_the_model_output():
    agent = span("root", "agent.execution")
    agent["attributes"] = {"agent.session.input": "q"}
    chat = span("model", "chat_model.generate", "root")
    chat["attributes"] = {"llm.output": [{"type": "ai", "content": "a"}]}

    data = build_session([agent], [chat], DEFAULT_AIDEV)
    assert [m["content"] for m in data["messages"]] == ["q", "a"]
    assert build_process([agent, chat], DEFAULT_AIDEV)["messages"] == []

    agent["attributes"]["agent.session.output"] = "summary"
    assert build_session([agent], [chat], DEFAULT_AIDEV)["messages"][-1]["content"] == "summary"
    assert build_process([agent, chat], DEFAULT_AIDEV)["messages"][0]["content"] == "a"


def test_unknown_execution_status_keeps_reported_tool_output():
    execution = tool("exec", "root")
    execution["status"] = {"code": 0}
    execution["attributes"]["gen_ai.tool.call.result"] = "value"
    rows = [span("root", "invoke_agent"), model("m", "root"), execution]
    data = build_process(rows, DEFAULT)
    assert data["messages"][-1]["content"] == "value"
    assert data["messages"][-1]["status"] == "complete"
    del execution["attributes"]["gen_ai.tool.call.result"]
    assert build_process(rows, DEFAULT) == {"messages": []}


def test_detached_tools_do_not_match_by_id_alone():
    data = build_process([model("m", "missing"), tool("t", "other")], DEFAULT)
    assert data == {"messages": []}


REQUEST = {"bk_biz_id": 2, "app_name": "demo"}


@pytest.mark.parametrize("params", [{"mode": "session", "session_id": "s"}, {"mode": "process", "trace_id": "t"}])
@pytest.mark.parametrize(("encoding", "compressed"), [("br, gzip", True), ("gzip;q=0", False), (None, False)])
def test_session_messages_negotiate_gzip(params, encoding, compressed):
    payload = {"messages": [{"role": "assistant", "content": "回复" * 200}]}
    if params["mode"] == "session":
        payload["links"] = []
    headers = {"HTTP_ACCEPT_ENCODING": encoding} if encoding else {}
    request = APIRequestFactory().post(
        "/apm/llm/list_session_messages/", {**REQUEST, **params}, format="json", **headers
    )
    request.biz_id = REQUEST["bk_biz_id"]
    LLMViewSet.generate_endpoint()
    with (
        patch("apm_web.decorators.UserVisitRecord.objects.create"),
        patch.object(LLMViewSet, "get_permissions", return_value=[]),
        patch.object(LLMViewSet, "renderer_classes", [MonitorJSONRenderer]),
        patch.object(ListSessionMessagesResource, "request", return_value=payload),
    ):
        response = LLMViewSet.as_view({"post": "list_session_messages"})(request).render()

    assert response.status_code == 200
    assert "Accept-Encoding" in response["Vary"]
    assert response.get("Content-Encoding") == ("gzip" if compressed else None)
    body = gzip.decompress(response.content) if compressed else response.content
    assert json.loads(body)["data"] == payload


@pytest.mark.parametrize(
    "params",
    [
        {"mode": "session"},
        {"mode": "process"},
        {"mode": "tool", "trace_id": "t", "span_id": "s"},
    ],
)
def test_mode_parameters(params):
    assert not ListSessionMessagesResource.RequestSerializer(data={**REQUEST, **params}).is_valid()


def test_process_only_requires_trace_id_in_addition_to_application():
    params = {**REQUEST, "mode": "process", "trace_id": "trace"}
    serializer = ListSessionMessagesResource.RequestSerializer(data=params)
    assert serializer.is_valid()
    assert serializer.validated_data == params
    assert "span_id" not in serializer.fields


@pytest.fixture
def query(request):
    product = getattr(request, "param", "aidev")
    topology = SimpleNamespace(
        service_names=["demo"], get_system=lambda _: {"is_support_llm": True, "product": product}
    )
    with (
        patch("apm_web.llm.resources.Application.objects.get"),
        patch("apm_web.llm.resources.EntitySet", return_value=topology),
        patch("apm_web.llm.resources.get_query", return_value=Mock(QUERY_MAX_LIMIT=10000)) as get,
    ):
        yield get.return_value


def test_session_request_only_needs_an_application_and_session_id():
    params = {**REQUEST, "mode": "session", "session_id": "s"}
    serializer = ListSessionMessagesResource.RequestSerializer(data=params)
    assert serializer.is_valid()
    assert serializer.validated_data == params


def test_session_returns_all_turns_in_start_order_without_loading_process(query):
    agents = []
    for i in range(60):
        agent = span(
            f"agent-{i}",
            "invoke_agent",
            **{INPUT: [text_message("user", f"q{i}")], OUTPUT: [text_message("assistant", f"a{i}")]},
        )
        agent.update(trace_id=f"trace-{i}", start_time=i * 5000, end_time=i * 5000 + 2500)
        agents.append(agent)

    ids = [agent["trace_id"] for agent in reversed(agents)]
    query.query_group_trace_list.return_value = [{"trace_id": tid} for tid in [*ids, ids[0]]]
    query.query_trace_preview.return_value = agents[1::2] + agents[::2]
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "session", "session_id": "s"})
    assert set(data) == {"messages", "links"}
    assert [m["content"] for m in data["messages"]] == [value for i in range(60) for value in (f"q{i}", f"a{i}")]
    assert [link["trace_id"] for link in data["links"][::2]] == [a["trace_id"] for a in agents]
    query.query_group_trace_list.assert_called_once()
    query.query_trace_preview.assert_called_once()
    assert query.query_trace_preview.call_args.args == (ids,)
    query.query_by_group_ids.assert_not_called()


def test_empty_session_skips_previews(query):
    query.query_group_trace_list.return_value = []
    assert ListSessionMessagesResource().request({**REQUEST, "mode": "session", "session_id": "s"}) == {
        "messages": [],
        "links": [],
    }
    query.query_trace_preview.assert_not_called()


def test_session_does_not_return_partial_turns_at_query_cap(query):
    query.QUERY_MAX_LIMIT = 2
    query.query_group_trace_list.return_value = [{"trace_id": "one"}, {"trace_id": "two"}]
    with pytest.raises(serializers.ValidationError, match="会话达到单次查询上限"):
        ListSessionMessagesResource().request({**REQUEST, "mode": "session", "session_id": "s"})
    query.query_trace_preview.assert_not_called()


def test_session_fetches_only_one_agent_per_turn_and_checks_session(query):
    question = [text_message("user", "question")]
    query.query_group_trace_list.return_value = [{"trace_id": "trace"}]
    agent = span("main", "invoke_agent", **{INPUT: question, "gen_ai.conversation.id": "s"})
    query.query_trace_preview.return_value = [agent]
    params = {**REQUEST, "mode": "session", "session_id": "s"}
    data = ListSessionMessagesResource().request(params)
    assert data["links"] == [{"message_id": data["messages"][0]["message_id"], "trace_id": "trace"}]
    assert query.query_group_trace_list.call_args.kwargs["group_ids"] == ["s"]
    query.query_trace_preview.assert_called_once()
    assert query.query_trace_preview.call_args.args == (["trace"],)
    options = query.query_trace_preview.call_args.kwargs
    assert "attributes.gen_ai.tool.call.result" not in options["fields"]
    assert "attributes.gen_ai.tool.description" not in options["fields"]
    assert "attributes.gen_ai.tool.definitions" not in options["fields"]
    conditions = {c["key"]: c["value"] for c in q_to_conditions(options["extra_filter"])}
    assert conditions["attributes.gen_ai.operation.name"] == ["invoke_agent", "invoke_workflow"]
    assert conditions["attributes.traceloop.span.kind"] == ["agent", "workflow"]
    assert "agent.execution" in {v for c in q_to_conditions(options["extra_filter"]) for v in c["value"]}
    agent["attributes"]["gen_ai.conversation.id"] = "other"
    assert ListSessionMessagesResource().request(params)["messages"] == []


@pytest.mark.parametrize("cross_service", [False, True])
def test_mixed_application_only_checks_roots_for_langfuse_traces(query, cross_service):
    topology = SimpleNamespace(
        service_names=["demo", "other"],
        get_system=lambda name: {"is_support_llm": True, "product": "default" if name == "demo" else "langfuse"},
    )
    records = [{"trace_id": "standard"}]
    main = span("main", "invoke_agent", **{INPUT: [text_message("user", "standard")]})
    agents = [{**main, "trace_id": "standard"}]
    results = [agents]
    if cross_service:
        root = _product_spans("langfuse")[0]
        root["resource"]["service.name"] = "other"
        records.append({"trace_id": "trace", "attributes.langfuse.observation.type": "span"})
        agents.append(main)
        results.append([root])
    query.query_group_trace_list.return_value = records
    query.query_trace_preview.side_effect = results
    with patch("apm_web.llm.resources.EntitySet", return_value=topology):
        data = ListSessionMessagesResource().request({**REQUEST, "mode": "session", "session_id": "s"})
    assert "attributes.langfuse.observation.type" in query.query_group_trace_list.call_args.kwargs["extra_fields"]
    assert [m["content"] for m in data["messages"]] == (["q", "a", "standard"] if cross_service else ["standard"])
    for call in query.query_trace_preview.call_args_list:
        assert call.kwargs["sort"] == ["start_time asc", "end_time desc", "span_id asc"]
    if cross_service:
        assert query.query_trace_preview.call_args.args == (["trace"],)
    else:
        query.query_trace_preview.assert_called_once()


@pytest.mark.parametrize("query", ["langfuse"], indirect=True)
def test_session_prefers_langfuse_roots_in_one_batch_and_keeps_unmarked_agents(query):
    root = _product_spans("langfuse")[0]
    child = span("child", "", "root")
    child["attributes"] = {"langfuse.observation.type": "agent", "langfuse.observation.input": "child"}
    unmarked = {
        **child,
        "trace_id": "unmarked",
        "attributes": {**child["attributes"], "langfuse.observation.input": "q2"},
    }
    query.query_group_trace_list.return_value = [{"trace_id": "trace"}, {"trace_id": "unmarked"}]
    query.query_trace_preview.side_effect = [[child, unmarked], [root]]
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "session", "session_id": "s"})
    assert [m["content"] for m in data["messages"]] == ["q", "a", "q2"]
    first, second = query.query_trace_preview.call_args_list
    assert set(second.args[0]) == {"trace", "unmarked"}
    assert second.kwargs["fields"] == first.kwargs["fields"]
    filters = {c["key"]: c["value"] for c in q_to_conditions(second.kwargs["extra_filter"])}
    assert filters["attributes.langfuse.internal.is_app_root"] == ["true"]
    assert set(filters["attributes.langfuse.observation.type"]) == {"span", "agent", "chain"}


def test_process_queries_once_and_fails_instead_of_returning_partial_trace(query):
    row = model("m", "root")
    query.query_by_group_ids.return_value = [span("root", "invoke_agent"), row, row, tool("t", "root")]
    params = {**REQUEST, "mode": "process", "trace_id": "trace"}
    data = ListSessionMessagesResource().request(params)
    assert [m["role"] for m in data["messages"]] == ["assistant", "tool"]
    query.query_by_group_ids.assert_called_once()
    args, kwargs = query.query_by_group_ids.call_args
    assert args == ("trace_id", ["trace"]) and set(kwargs) == {"fields"}
    assert {
        "status.message",
        "attributes.gen_ai.tool.description",
        "attributes.gen_ai.tool.definitions",
        "attributes.gen_ai.tool.call.arguments",
        "attributes.gen_ai.tool.call.result",
    }.issubset(kwargs["fields"])
    assert not {
        "events",
        "attributes.gen_ai.input.messages",
        "attributes.gen_ai.system_instructions",
    }.intersection(kwargs["fields"])
    query.QUERY_MAX_LIMIT = 4
    with pytest.raises(serializers.ValidationError):
        ListSessionMessagesResource().request(params)


def test_process_batches_tool_payloads_without_model_inputs(query):
    root = span("root", "invoke_agent", **{OUTPUT: [text_message("assistant", "done")]})
    first, second = tool("t1", "root"), tool("t2", "root")
    for execution in (first, second):
        sid = execution["span_id"]
        execution["attributes"] = {"tool.name": "lookup", "gen_ai.tool.call.id": sid, "tool.output": sid}
    rows = [root, model("m", "root", {**CALL, "id": "t1"}, {**CALL, "id": "t2"}), first, second]

    def fetch(key, ids, *, fields, extra_filter=None):
        assert key == "trace_id" and ids == ["trace"]
        if extra_filter is None:
            assert "attributes.traceloop.entity.input" not in fields
            return _project(rows, fields)
        assert extra_filter == Q(span_id__eq=["t1", "t2"])
        return _project([first, second], fields)

    query.query_by_group_ids.side_effect = fetch
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "process", "trace_id": "trace"})
    assert query.query_by_group_ids.call_count == 2
    assert [m["content"] for m in data["messages"] if m["role"] == "tool"] == ["t1", "t2"]


def test_process_excludes_tool_from_another_trace(query):
    other = tool("t", "root")
    other["trace_id"] = "other"
    query.query_by_group_ids.return_value = [span("root", "invoke_agent"), model("m", "root"), other]
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "process", "trace_id": "trace"})
    assert data == {"messages": []}


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"mode": "session", "session_id": "s"}, {"messages": [], "links": []}),
        ({"mode": "process", "trace_id": "trace"}, {"messages": []}),
    ],
)
def test_application_without_llm_services_skips_span_queries(params, expected):
    with (
        patch("apm_web.llm.resources.EntitySet", return_value=DEFAULT),
        patch("apm_web.llm.resources.get_query") as get_query,
    ):
        assert ListSessionMessagesResource().request({**REQUEST, **params}) == expected
    get_query.assert_not_called()


def test_legacy_empty_output_fetches_only_latest_model_output(query):
    agent = span("root", "agent.execution")
    agent["attributes"] = {"agent.session.input": "q", "agent.session.output": "[]"}
    latest = model("last", "root", {"type": "text", "content": "answer"})
    query.query_group_trace_list.return_value = [{"trace_id": "trace"}]
    query.query_trace_preview.side_effect = [[agent], [latest]]
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "session", "session_id": "s"})
    assert [m["content"] for m in data["messages"]] == ["q", "answer"]
    query.query_by_group_ids.assert_not_called()
    assert "attributes.gen_ai.input.messages" not in query.query_trace_preview.call_args.kwargs["fields"]

    agent["attributes"]["agent.session.output"] = "summary"
    latest["attributes"]["gen_ai.conversation.id"] = "other"
    query.query_trace_preview.side_effect = [[agent], [latest]]
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "session", "session_id": "s"})
    assert [m["content"] for m in data["messages"]] == ["q", "summary"]


@pytest.mark.parametrize("last_id", ["s", "other", None])
def test_model_only_session_needs_a_confirmed_last_output(query, last_id):
    first = model("first", "", {"type": "text", "content": "step"})
    first["attributes"][INPUT] = [text_message("user", "q")]
    last = model("last", "", {"type": "text", "content": "answer"})
    last["attributes"]["gen_ai.conversation.id"] = last_id
    query.query_group_trace_list.return_value = [{"trace_id": "trace"}]
    query.query_trace_preview.side_effect = [[], [first], [last] if last_id else []]
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "session", "session_id": "s"})
    assert [m["content"] for m in data["messages"]] == (["q", "answer"] if last_id == "s" else ["q"])
    assert len(data["links"]) == len(data["messages"])
    query.query_by_group_ids.assert_not_called()


@pytest.mark.parametrize("query", LLMProduct.values, indirect=True)
def test_single_model_can_be_both_previews_after_projection(query, request):
    product = request.node.callspec.params["query"]
    chat = model("m", "", {"type": "text", "content": "answer"})
    chat["attributes"][INPUT] = [text_message("user", "q")]
    if product == "aidev":
        chat["span_name"] = "chat_model.generate"
        chat["attributes"] = {"llm.input": "q", "llm.output": "answer"}
    elif product == "agentlens":
        chat["attributes"] = {
            "gen_ai.span.kind": "LLM",
            "gen_ai.prompts.0.content": "q",
            "gen_ai.completion.0.content": "answer",
        }
    elif product == "langfuse":
        chat["attributes"] = {
            "langfuse.observation.type": "generation",
            "langfuse.observation.input": "q",
            "langfuse.observation.output": "answer",
        }
    elif product == "galileo":
        chat["attributes"] = {"gen_ai.operation.name": "chat"}
        chat["events"] = [
            {"name": "gen_ai.user.message", "attributes": {"message.detail": "q"}},
            {"name": "gen_ai.choice", "attributes": {"message.detail": "answer"}},
        ]

    def preview(ids, *, extra_filter, sort, fields):
        assert all(not field.startswith("attributes.") for field in sort)
        if query.query_trace_preview.call_count == 1:
            return []
        if sort[0] == "end_time desc":
            assert "attributes.gen_ai.input.messages" not in fields
        else:
            assert "attributes.gen_ai.output.messages" not in fields
        return _project([chat], fields)

    query.query_group_trace_list.return_value = [{"trace_id": "trace"}]
    if product == "langfuse":
        query.query_group_trace_list.return_value[0]["attributes.langfuse.observation.type"] = "generation"
    query.query_trace_preview.side_effect = preview
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "session", "session_id": "s"})
    assert [m["content"] for m in data["messages"]] == ["q", "answer"]
    assert query.query_trace_preview.call_count == 3
    query.query_by_group_ids.assert_not_called()


@pytest.mark.parametrize("parent", ["wrapper", "invoke_agent"])
def test_legacy_answer_checks_the_model_owner_across_wrappers(query, parent):
    root = span("root", "agent.execution")
    root["attributes"] = {"agent.session.input": "q"}
    early = model("early", "root", {"type": "text", "content": "step"})
    early["end_time"] = 2000
    last = model("last", "task", {"type": "text", "content": "answer"})
    rows = [root, early, span("middle", parent, "root"), span("task", "wrapper", "middle"), last]
    query.query_group_trace_list.return_value = [{"trace_id": "trace"}]
    query.query_trace_preview.side_effect = [[root], [last]]
    query.query_by_group_ids.side_effect = lambda key, ids, *, fields: _project(rows, fields)
    session = ListSessionMessagesResource().request({**REQUEST, "mode": "session", "session_id": "s"})
    process = build_process(rows, DEFAULT_AIDEV)
    if parent == "wrapper":
        assert [m["content"] for m in session["messages"]] == ["q", "answer"]
        assert [m["content"] for m in process["messages"]] == ["step"]
    else:
        assert [m["content"] for m in session["messages"]] == ["q"]
        assert [m["content"] for m in process["messages"]] == ["step", "answer"]
    query.query_by_group_ids.assert_called_once()
    fields = query.query_by_group_ids.call_args.kwargs["fields"]
    assert not any("input" in f or "output" in f or f == "events" for f in fields)


def test_process_skips_child_agent_output_but_keeps_its_model(query):
    root = span("root", "invoke_agent", **{OUTPUT: [text_message("assistant", "done")]})
    child = span("child", "agent.execution", "root")
    child["attributes"] = {"traceloop.span.kind": "agent"}
    nested = model("m", "child", {"type": "text", "content": "step"})
    query.query_by_group_ids.return_value = [root, child, nested]
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "process", "trace_id": "trace"})
    query.query_by_group_ids.assert_called_once()
    assert data["messages"][0]["content"] == "step"
    assert set(data) == {"messages"}


def test_message_projection_and_filters_only_include_active_products():
    for mode in ("session", "input", "output", "process", "structure"):
        fields = message_fields.query_fields({"default"}, mode)
        assert not any("traceloop" in f or "langfuse" in f or f.endswith(".value") or f == "events" for f in fields)
    mixed = set(LLMProduct.values)
    fields = message_fields.query_fields(mixed, "session")
    assert {"attributes.gen_ai.input.messages", "attributes.input.value", "events"}.issubset(fields)
    for model_only in (False, True):
        conditions = q_to_conditions(message_fields.preview_filter(mixed, model=model_only))
        assert sum(c["key"] == "attributes.gen_ai.operation.name" for c in conditions) == 1


def test_parallel_models_deduplicate_by_end_time():
    late = model("first", "", {"type": "text", "content": "answer"})
    early = model("next", "", {"type": "text", "content": "step"})
    late.update(start_time=1, end_time=5000)
    data = build_process([late, early], DEFAULT)
    assert [m["content"] for m in data["messages"]] == ["step"]


def test_reused_call_id_needs_a_unique_name_on_both_sides():
    other = {**CALL, "name": "other"}
    rows = [span("root", "invoke_agent"), model("m", "root", other, CALL), tool("t", "root")]
    result = build_process(rows, DEFAULT)
    call, response = result["messages"]
    assert call["tool_calls"][0]["function"] == {"name": "lookup", "arguments": ""}
    assert response["tool_call_id"] == call["tool_calls"][0]["id"]


@pytest.mark.parametrize(("attrs", "expected"), [({}, ""), ({"gen_ai.tool.call.arguments": {"n": 2}}, '{"n":2}')])
def test_process_reads_arguments_from_tool_span(query, attrs, expected):
    execution = tool("t", "root")
    execution["attributes"].update(attrs)
    execution["attributes"]["gen_ai.tool.call.result"] = "ok"
    query.query_by_group_ids.return_value = [span("root", "invoke_agent"), model("m", "root"), execution]
    data = ListSessionMessagesResource().request({**REQUEST, "mode": "process", "trace_id": "trace"})
    call, result = data["messages"]
    assert call["tool_calls"][0]["function"]["arguments"] == expected
    assert result["content"] == "ok"
    query.query_by_group_ids.assert_called_once()


def _project(rows, fields):
    """只保留实际查询列，用数据源还原嵌套对象，避免完整样例掩盖漏查字段。"""
    source = object.__new__(BkApmTraceDataSource)
    source.select = list(fields)
    records = []
    for row in rows:
        flat = {}
        for key, value in row.items():
            if key in {"attributes", "resource", "status"}:
                flat.update({f"{key}.{name}": item for name, item in value.items()})
            else:
                flat[key] = value
        records.append({key: value for key, value in flat.items() if any(fnmatchcase(key, f) for f in fields)})
    return source.process_unify_query_log(records)


def _product_spans(product):
    root = span("root", "invoke_agent")
    step = model("step", "root", {"type": "text", "content": "step"}, CALL)
    execution = tool("exec", "root")
    answer = model("end", "root", {"type": "text", "content": "a"})
    args = {"n": 1}
    output = {"role": "assistant", "content": "step", "tool_calls": [CALL]}
    if product == "agentlens":
        root["attributes"] = {
            "gen_ai.span.kind": "AGENT",
            "gen_ai.session.id": "s",
            "input.value": "q",
            "output.value": "a",
        }
        step["attributes"] = {
            "gen_ai.span.kind": "LLM",
            "gen_ai.request.functions.0.name": "lookup",
            "gen_ai.request.functions.0.description": "按编号查询记录",
            "gen_ai.completion.0.content": "step",
            "gen_ai.completion.0.tool_calls.0.id": "shared",
            "gen_ai.completion.0.tool_calls.0.function.name": "lookup",
        }
        answer["attributes"] = {"gen_ai.span.kind": "LLM", "gen_ai.completion.0.content": "a"}
        execution["attributes"] = {
            "gen_ai.span.kind": "TOOL",
            "tool.name": "lookup",
            "input.value": args,
            "output.value": "ok",
        }
    elif product == "aidev":
        root["span_name"] = "agent.execution"
        root["attributes"] = {
            "agent.session.session_code": "s",
            "agent.session.input": "q",
            "agent.session.output": "a",
        }
        step["attributes"] = {
            "traceloop.span.kind": "llm",
            "traceloop.entity.output": [output],
            "gen_ai.request.tools": [{"function": {"name": "lookup", "description": "按编号查询记录"}}],
        }
        answer["attributes"] = {"traceloop.span.kind": "llm", "llm.output": "a"}
        execution["attributes"] = {"tool.name": "lookup", "tool.input": args, "tool.output": "ok"}
    elif product == "langfuse":

        def observation(kind, content, **attrs):
            return {"langfuse.observation.type": kind, "langfuse.observation.output": content, **attrs}

        root["attributes"] = observation(
            "span", "a", **{"session.id": "s", "langfuse.internal.is_app_root": True, "langfuse.observation.input": "q"}
        )
        step["attributes"] = observation("generation", output)
        answer["attributes"] = observation("generation", "a")
        execution["span_name"] = "tool-lookup"
        execution["attributes"] = observation("tool", "ok", **{"langfuse.observation.input": args})
    elif product == "galileo":

        def event(name, value):
            return {"name": f"gen_ai.{name}", "attributes": {"message.detail": value}}

        root["attributes"]["gen_ai.session_id"] = "s"
        root["events"] = [event("invoke_agent_request", "q"), event("invoke_agent_response", "a")]
        step["attributes"].pop(OUTPUT)
        step["events"] = [
            event("choice", output),
            event("tools", [{"name": "lookup", "description": "按编号查询记录"}]),
        ]
        answer["attributes"].pop(OUTPUT)
        answer["events"] = [event("choice", "a")]
        execution["events"] = [event("tool_call_args", args), event("tool_response", "ok")]
    else:
        root["attributes"].update(
            {
                "gen_ai.conversation.id": "s",
                INPUT: [text_message("user", "q")],
                OUTPUT: [text_message("assistant", "a")],
            }
        )
        execution["attributes"].update({"gen_ai.tool.call.arguments": args, "gen_ai.tool.call.result": "ok"})
    execution["attributes"]["gen_ai.tool.call.id"] = "shared"
    if product in ("default", "langfuse"):
        step["attributes"][DEFINITIONS] = [{"name": "lookup", "description": "按编号查询记录"}]
    answer.update(start_time=4000, end_time=5000)
    root.update(start_time=1, end_time=6000)
    return [root, step, execution, answer]


@pytest.mark.parametrize("query", LLMProduct.values, indirect=True)
@pytest.mark.parametrize("tool_description", [None, "工具自身描述"])
def test_product_message_round_trip_after_query_projection(query, request, tool_description):
    product = request.node.callspec.params["query"]
    rows = _product_spans(product)
    root, _, execution, _ = rows
    if tool_description:
        execution["attributes"]["gen_ai.tool.description"] = tool_description

    def preview(ids, *, extra_filter, sort, fields):
        assert any(
            c["value"]
            and (
                root["span_name"]
                if c["key"] == "span_name"
                else root["attributes"].get(c["key"].removeprefix("attributes."))
            )
            in c["value"]
            for c in q_to_conditions(extra_filter)
        )
        return _project([root], fields)

    def fetch(key, ids, *, fields, extra_filter=None, **kwargs):
        assert key == "trace_id" and ids == ["trace"]
        if extra_filter:
            targets = q_to_conditions(extra_filter)[0]["value"]
            if "exec" in targets:
                assert targets == ["exec"]
            else:
                assert not any("input" in f for f in fields)
            return _project([row for row in rows if row["span_id"] in targets], fields)
        assert not {
            "events",
            "attributes.langfuse.observation.output",
            "attributes.output.value",
            "attributes.traceloop.entity.output",
        }.intersection(fields)
        return _project(rows, fields)

    query.query_group_trace_list.return_value = [{"trace_id": "trace"}]
    query.query_trace_preview.side_effect = preview
    query.query_by_group_ids.side_effect = fetch
    read = ListSessionMessagesResource().request
    session = read({**REQUEST, "mode": "session", "session_id": "s"})
    keys = query.query_group_trace_list.call_args.kwargs["possible_group_fields"]
    assert any(f"attributes.{key}" in keys for key in root["attributes"] if root["attributes"][key] == "s")
    assert [m["content"] for m in session["messages"]] == ["q", "a"]
    query.query_trace_preview.assert_called_once()
    process = read({**REQUEST, "mode": "process", "trace_id": "trace"})
    assert query.query_by_group_ids.call_count == (1 if product == "default" else 3)
    assert [(m["role"], m["content"]) for m in process["messages"]] == [
        ("assistant", "step"),
        ("assistant", ""),
        ("tool", "ok"),
    ]
    call, result = process["messages"][-2:]
    assert call["tool_calls"][0]["id"] == result["tool_call_id"]
    assert call["tool_calls"][0]["function"]["description"] == (tool_description or "按编号查询记录")
    assert json.loads(call["tool_calls"][0]["function"]["arguments"]) == {"n": 1}
    assert result["content"] == "ok"


def test_standalone_model_only_matches_tools_in_its_own_subtree():
    rows = [model("m", ""), span("task", "wrapper", "m"), tool("t", "task"), tool("other", "")]
    rows[2]["attributes"]["gen_ai.tool.call.result"] = "matched"
    result = build_process(rows, DEFAULT)
    assert result["messages"][-1]["content"] == "matched"
    assert [m["role"] for m in result["messages"]] == ["assistant", "tool"]
    assert result["messages"][1]["tool_call_id"] == result["messages"][0]["tool_calls"][0]["id"]


def test_mixed_trace_only_supplements_the_service_missing_output(query):
    topology = SimpleNamespace(
        service_names=["demo", "child"],
        get_system=lambda name: {"is_support_llm": True, "product": "galileo" if name == "child" else "default"},
    )
    root = span("root", "invoke_agent", **{OUTPUT: [text_message("assistant", "a")]})
    child = span("child", "chat", "root")
    child["resource"]["service.name"] = "child"
    query.query_by_group_ids.side_effect = [
        [root, child, model("step", "root"), tool("exec", "root")],
        [
            {
                "trace_id": "trace",
                "span_id": "child",
                "events": [{"name": "gen_ai.choice", "attributes": {"message.detail": "step"}}],
            }
        ],
    ]
    with patch("apm_web.llm.resources.EntitySet", return_value=topology):
        result = ListSessionMessagesResource().request({**REQUEST, "mode": "process", "trace_id": "trace"})
    assert query.query_by_group_ids.call_count == 2
    assert query.query_by_group_ids.call_args.kwargs["extra_filter"] == Q(span_id__eq=["child"])
    assert [m["content"] for m in result["messages"]] == ["step", "", ""]

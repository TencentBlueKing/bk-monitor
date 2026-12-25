"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from opentelemetry.trace import StatusCode

from apm_web.llm.adapter import adapt_spans
from apm_web.llm.adapter.answer import has_final_answer
from apm_web.llm.adapter.fields import resolve_query_fields
from apm_web.llm.builders.flow import FlowBuilder
from apm_web.llm.constants import SpanType

if TYPE_CHECKING:
    from apm_web.strategy.dispatch.entity import EntitySet

Span = dict[str, Any]

# 保留普通 Span 的父链。模型输入、工具正文只在对应模式读取。
_BASE_FIELDS = (
    "trace_id",
    "span_id",
    "parent_span_id",
    "span_name",
    "start_time",
    "end_time",
    "elapsed_time",
    "resource.service.name",
    "status.code",
    "attributes.gen_ai.operation.name",
    "attributes.gen_ai.span.kind",
    "attributes.llm.request.type",
    "attributes.traceloop.span.kind",
    "attributes.chain.type",
    "attributes.langfuse.observation.type",
    "attributes.langfuse.internal.is_app_root",
)
_OUTPUT_FIELDS = (
    "attributes.gen_ai.output.messages",
    "attributes.llm.output",
    "attributes.agent.session.output",
    "attributes.gen_ai.completion.*",
)
_TOOL_FIELDS = (
    "attributes.gen_ai.tool.call.id",
    "attributes.gen_ai.tool.name",
    "attributes.gen_ai.tool.type",
    "attributes.tool.name",
    "attributes.traceloop.entity.name",
)
SESSION_KEYS = resolve_query_fields("attributes.gen_ai.conversation.id")
# 这些别名也用于记录工具参数和结果，不能随全链路过程一起读取。
_DETAIL_FIELDS = (
    "attributes.input.value",
    "attributes.output.value",
    "attributes.traceloop.entity.input",
    "attributes.traceloop.entity.output",
    "attributes.langfuse.observation.input",
    "attributes.langfuse.observation.output",
)
SESSION_FIELDS = (
    *_BASE_FIELDS,
    *_OUTPUT_FIELDS,
    *_DETAIL_FIELDS,
    *SESSION_KEYS,
    "attributes.gen_ai.input.messages",
    "attributes.llm.input",
    "attributes.agent.session.input",
    "attributes.gen_ai.prompt.*",
    "attributes.gen_ai.prompts.*",
)
PROCESS_FIELDS = (*_BASE_FIELDS, *_OUTPUT_FIELDS, *_TOOL_FIELDS)
TOOL_FIELDS = (
    *_BASE_FIELDS,
    *_TOOL_FIELDS,
    "status.message",
    "attributes.gen_ai.tool.description",
    "attributes.gen_ai.tool.call.arguments",
    "attributes.gen_ai.tool.call.result",
    "attributes.tool.input",
    "attributes.tool.output",
    *_DETAIL_FIELDS,
)


def _message(mid: str, role: str, content: str | list[str], status: str = "complete", **kwargs) -> dict[str, Any]:
    return {"id": mid, "message_id": mid, "role": role, "content": content, "status": status, **kwargs}


def _text(part: dict[str, Any]) -> str:
    value = part.get("content", part.get("text", part.get("thinking")))
    return value if isinstance(value, str) else ""


def _parts(message: Any) -> Iterator[tuple[int, dict[str, Any]]]:
    if isinstance(message, dict) and isinstance(parts := message.get("parts"), list):
        for index, part in enumerate(parts):
            if isinstance(part, dict):
                yield index, part


def _message_text(message: dict[str, Any]) -> str:
    return "".join(
        _text(p) for _, p in _parts(message) if p.get("type") in (None, "", "text", "input_text", "output_text")
    )


def _answer(span: Span) -> str:
    outputs = span["attributes"].get("gen_ai.output.messages")
    return _message_text(outputs[-1]) if has_final_answer(outputs) else ""


def _question(span: Span) -> str:
    inputs = span["attributes"].get("gen_ai.input.messages")
    if isinstance(inputs, list):
        for message in reversed(inputs):
            if isinstance(message, dict) and message.get("role") == "user":
                return _message_text(message)
    return ""


def _adapt(raw: list[Span], entity_set: EntitySet) -> list[Span]:
    for span in raw:
        for field in ("attributes", "resource", "status"):
            span.setdefault(field, {})
        span.setdefault("parent_span_id", "")
        span.setdefault("events", [])
    return adapt_spans(raw, entity_set)


def build_session(trace_ids: list[str], first: list[Span], last: list[Span], entity_set: EntitySet) -> dict[str, Any]:
    """每轮只取当前用户的问题和真正的终答。系统提示、历史回复与工具请求不能作为问答。"""
    starts = {span["trace_id"]: span for span in _adapt(first, entity_set)}
    ends = {span["trace_id"]: span for span in _adapt(last, entity_set)}
    messages: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    for trace_id in reversed(trace_ids):
        if trace_id not in starts:
            continue
        start = starts[trace_id]
        end = ends.get(trace_id, start)
        if end is not start and start["span_name"] == "agent.execution" and _answer(start):
            end = start
        question, answer = _question(start), _answer(end)
        failed = any(span["status"].get("code") == StatusCode.ERROR.value for span in (start, end))
        status = "error" if failed else "complete" if answer else "stop"
        for role, span, text, timestamp in (
            ("user", start, question, start["start_time"]),
            ("assistant", end, answer, end["end_time"]),
        ):
            if not text:
                continue
            mid = f"{trace_id}/{role}"
            created_at = datetime.fromtimestamp(timestamp / 1_000_000, UTC).isoformat()
            messages.append(
                _message(mid, role, text, status if role == "assistant" else "complete", created_at=created_at)
            )
            links.append({"message_id": mid, "trace_id": trace_id, "span_id": span["span_id"], "status": status})
    return {"mode": "session", "messages": messages, "links": links}


def _string(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _tool_messages(
    link: dict[str, Any], part: dict[str, Any], tool: Span | None, *, detail: bool = False
) -> list[dict[str, Any]]:
    """按实际执行的 Span 定位两条消息，展开工具无需再次查找发起模型。"""
    attrs = tool["attributes"] if tool else {}
    if tool:
        mid = link["message_id"] = f"{tool['trace_id']}/{tool['span_id']}/call"
        link.update(tool_span_id=tool["span_id"], content_state="loaded" if detail else "deferred")
    else:
        mid = link["message_id"]
        link["content_state"] = "unmatched"
    function = {
        "name": attrs.get("gen_ai.tool.name") or part.get("name", ""),
        "arguments": _string(attrs.get("gen_ai.tool.call.arguments", part.get("arguments", ""))),
    }
    if not isinstance(function["name"], str):
        function["name"] = ""
    if isinstance(description := attrs.get("gen_ai.tool.description"), str) and description:
        function["description"] = description
    if attrs.get("gen_ai.tool.type") in ("skill", "mcp", "subagent", "function"):
        function["function_type"] = attrs["gen_ai.tool.type"]
    call = {"id": mid, "type": "function", "function": function}
    messages = [_message(mid, "assistant", "", tool_calls=[call])] if function["name"] else []
    if not tool or (not messages and not detail):
        return messages
    code = tool["status"].get("code")
    if code not in (StatusCode.OK.value, StatusCode.ERROR.value):
        link["tool_status"] = "unknown"
        if "gen_ai.tool.call.result" not in attrs:
            return messages
    result_id = link["tool_message_id"] = f"{tool['trace_id']}/{tool['span_id']}/result"
    result = _message(result_id, "tool", _string(attrs.get("gen_ai.tool.call.result", "")), tool_call_id=mid)
    result["duration"] = max(0, tool["end_time"] - tool["start_time"]) / 1000
    if code == StatusCode.ERROR.value:
        result["status"] = "error"
        if error := tool["status"].get("message"):
            result["error"] = error
    messages.append(result)
    return messages


def build_tool(raw_spans: list[Span], entity_set: EntitySet) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    for span in _adapt(raw_spans, entity_set):
        if span.get("span_type") == SpanType.TOOL:
            link = {"trace_id": span["trace_id"], "span_id": span["span_id"]}
            messages = _tool_messages(link, {}, span, detail=True)
            if messages:
                links.append(link)
            break
    return {"mode": "tool", "messages": messages, "links": links}


def _agent_scopes(raw: list[Span], spans: list[Span]) -> dict[str, dict[str, str]]:
    """沿执行线穿过普通 Span，子 Agent 只继承委派关系，不共享工具调用 ID。"""
    scopes: dict[str, dict[str, str]] = {}
    stack: list[tuple[Span, dict[str, str], str]] = [(node, {}, "") for node in FlowBuilder(raw, spans).build_tree()]
    while stack:
        node, scope, tool_id = stack.pop()
        if node["attributes"].get("gen_ai.operation.name") in ("invoke_agent", "invoke_workflow"):
            parent = scope.get("agent_span_id")
            scope = {"agent_span_id": node["span_id"]}
            if parent:
                scope["parent_agent_span_id"] = parent
                if tool_id:
                    scope["parent_tool_span_id"] = tool_id
            tool_id = ""
        elif node["span_type"] == SpanType.TOOL:
            tool_id = node["span_id"]
        scopes[node["span_id"]] = scope
        stack.extend((child, scope, tool_id) for child in node["childs"])
    return scopes


def _model_parts(span: Span) -> Iterator[tuple[int, int, dict[str, Any]]]:
    outputs = span["attributes"].get("gen_ai.output.messages")
    if isinstance(outputs, list):
        for i, output in enumerate(outputs):
            if isinstance(output, dict) and output.get("role") in ("assistant", "model"):
                for j, part in _parts(output):
                    yield i, j, part


def _final_output(agents: list[Span], models: list[Span], scopes: dict[str, dict[str, str]]) -> tuple[str, int] | None:
    """与问答首屏按同一规则选取主调用和末次模型。"""
    main = min(agents, key=lambda s: (s["start_time"], -s["end_time"], s["span_id"]), default=None)
    main_id = main["span_id"] if main else ""
    last = max(
        (m for m in models if scopes[m["span_id"]].get("agent_span_id", "") == main_id),
        key=lambda m: (m["end_time"], m["span_id"]),
        default=None,
    )
    # 末次输出可能同时有思考和终答，只移除首屏已展示的文本。
    answer = _answer(main) if main else ""
    last_text = _answer(last) if last else ""
    fallback = not main or (main["span_name"] == "agent.execution" and not answer)
    if last and last_text and (fallback or last_text == answer):
        return last["span_id"], len(last["attributes"]["gen_ai.output.messages"]) - 1
    return None


def build_process(raw_spans: list[Span], entity_set: EntitySet) -> dict[str, Any]:
    """按模型输出顺序生成过程消息，工具摘要紧跟对应调用。"""
    spans = _adapt(raw_spans, entity_set)
    scopes = _agent_scopes(raw_spans, spans)
    models: list[Span] = []
    agents: list[Span] = []
    tools: dict[tuple[str, str], Span | None] = {}
    for span in spans:
        if span["span_id"] not in scopes:
            continue
        scope = scopes[span["span_id"]]
        agent = scope.get("agent_span_id")
        if span.get("span_type") == SpanType.LLM and span["attributes"]["gen_ai.operation.name"] != "embeddings":
            models.append(span)
        elif (
            agent
            and span.get("span_type") == SpanType.TOOL
            and (call_id := span["attributes"].get("gen_ai.tool.call.id"))
        ):
            key = (agent, str(call_id))
            tools[key] = None if key in tools else span
        elif agent == span["span_id"] and "parent_agent_span_id" not in scope:
            agents.append(span)

    # 同一调用 ID 在不同 Agent 中可重复。两端都唯一时才附带结果。
    parts = [(model, *item) for model in models for item in _model_parts(model)]
    calls = Counter(
        (scopes[model["span_id"]].get("agent_span_id"), str(part["id"]))
        for model, _, _, part in parts
        if part.get("type") == "tool_call" and part.get("id")
    )
    final = _final_output(agents, models, scopes)
    messages: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    for model, i, j, part in parts:
        trace_id, span_id = model["trace_id"], model["span_id"]
        scope = scopes[span_id]
        mid = f"{trace_id}/{span_id}/{i}/{j}"
        link = {"message_id": mid, "trace_id": trace_id, "span_id": span_id, "output_index": i, "part_index": j}
        link.update(scope)
        kind = part.get("type")
        if kind == "tool_call":
            key = (scope.get("agent_span_id", ""), str(part.get("id", "")))
            tool = tools.get(key) if calls[key] == 1 else None
            if not (pair := _tool_messages(link, part, tool)):
                continue
            messages.extend(pair)
        elif kind in ("reasoning", "thinking") and (text := _text(part)):
            messages.append(_message(mid, "reasoning", [text]))
        elif kind in (None, "", "text", "output_text") and (text := _text(part)):
            if (span_id, i) == final:
                continue
            messages.append(_message(mid, "assistant", text))
        else:
            continue
        links.append(link)
    return {"mode": "process", "messages": messages, "links": links}

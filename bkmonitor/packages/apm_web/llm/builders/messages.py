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
from typing import Any

from opentelemetry.trace import StatusCode

from apm_web.llm.adapter.answer import has_final_answer
from apm_web.llm.builders.flow import FlowBuilder
from apm_web.llm.constants import SpanType

Span = dict[str, Any]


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


def needs_model_answer(span: Span) -> bool:
    return bool(
        span.get("use_model_output") and span["status"].get("code") != StatusCode.ERROR.value and not _answer(span)
    )


def build_session(first: list[Span], last: list[Span]) -> dict[str, Any]:
    """每轮只取当前用户的问题和真正的终答。系统提示、历史回复与工具请求不能作为问答。"""
    starts = {span["trace_id"]: span for span in first}
    ends = {span["trace_id"]: span for span in last}
    messages: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    for start in sorted(starts.values(), key=lambda span: (span["start_time"], span["trace_id"])):
        trace_id = start["trace_id"]
        end = ends.get(trace_id) if start.get("span_type") == SpanType.LLM or needs_model_answer(start) else start
        question, answer = _question(start), _answer(end) if end else ""
        failed = any(span["status"].get("code") == StatusCode.ERROR.value for span in (start, end) if span)
        status = "error" if failed else "complete" if answer else "stop"
        for role, span, text, time_key in (
            ("user", start, question, "start_time"),
            ("assistant", end, answer, "end_time"),
        ):
            if not span or not text:
                continue
            mid = f"{trace_id}/{role}"
            created_at = datetime.fromtimestamp(span[time_key] / 1_000_000, UTC).isoformat()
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
    """调用和结果按工具执行实例生成稳定 ID，详情可整条替换摘要。"""
    attrs = tool["attributes"] if tool else {}
    if tool:
        mid = link["message_id"] = f"{tool['trace_id']}/{tool['span_id']}/call"
        link.update(tool_span_id=tool["span_id"], content_state="loaded" if detail else "deferred")
        arguments = attrs.get("gen_ai.tool.call.arguments", "") if detail else ""
    else:
        mid = link["message_id"]
        link["content_state"] = "unmatched"
        # 未匹配的调用没有详情入口，保留模型上报的参数。
        arguments = part.get("arguments", "")
    function = {
        "name": attrs.get("gen_ai.tool.name") or part.get("name", ""),
        "arguments": _string(arguments),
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


def build_tool(spans: list[Span]) -> dict[str, Any]:
    tool = next((span for span in spans if span.get("span_type") == SpanType.TOOL), None)
    if tool is None:
        return {"mode": "tool", "messages": [], "links": []}
    link = {"trace_id": tool["trace_id"], "span_id": tool["span_id"]}
    messages = _tool_messages(link, {}, tool, detail=True)
    return {"mode": "tool", "messages": messages, "links": [link] if messages else []}


def agent_scopes(raw: list[Span], spans: list[Span]) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """沿父链确定 Agent 和工具匹配范围。纯模型只关联本模型子树中的工具。"""
    scopes: dict[str, dict[str, str]] = {}
    owners: dict[str, str] = {}
    stack: list[tuple[Span, dict[str, str], str, str]] = [
        (node, {}, "", "") for node in FlowBuilder(raw, spans).build_tree()
    ]
    while stack:
        node, scope, tool_id, owner = stack.pop()
        operation = node["attributes"]["gen_ai.operation.name"].lower()
        if operation == "invoke_agent" or (operation == "invoke_workflow" and not scope):
            parent = scope.get("agent_span_id")
            scope = {"agent_span_id": node["span_id"]}
            if parent:
                scope["parent_agent_span_id"] = parent
                if tool_id:
                    scope["parent_tool_span_id"] = tool_id
            owner = node["span_id"]
            tool_id = ""
        elif node["span_type"] == SpanType.LLM and not scope:
            owner = node["span_id"]
        elif node["span_type"] == SpanType.TOOL:
            tool_id = node["span_id"]
        scopes[node["span_id"]] = scope
        owners[node["span_id"]] = owner
        stack.extend((child, scope, tool_id, owner) for child in node["childs"])
    return scopes, owners


def _model_parts(span: Span) -> Iterator[tuple[int, int, dict[str, Any]]]:
    outputs = span["attributes"].get("gen_ai.output.messages")
    if isinstance(outputs, list):
        for i, output in enumerate(outputs):
            if isinstance(output, dict) and output.get("role") in ("assistant", "model"):
                for j, part in _parts(output):
                    yield i, j, part


class ProcessBuilder:
    """先确定各调用的归属和需要正文的 Span，再按模型输出顺序组装过程消息。"""

    def __init__(self, raw: list[Span], spans: list[Span]):
        self.scopes, self.owners = agent_scopes(raw, spans)
        self.models: list[Span] = []
        self.tools: dict[tuple[str, str, str], Span | None] = {}
        agents: list[Span] = []
        for span in spans:
            sid = span["span_id"]
            if sid not in self.scopes:
                continue
            scope, owner = self.scopes[sid], self.owners[sid]
            attrs = span["attributes"]
            if span.get("span_type") == SpanType.LLM:
                if attrs["gen_ai.operation.name"].lower() != "embeddings":
                    self.models.append(span)
            elif owner and span.get("span_type") == SpanType.TOOL and (call_id := attrs.get("gen_ai.tool.call.id")):
                for name in {"", str(attrs.get("gen_ai.tool.name") or "")}:
                    key = (owner, str(call_id), name)
                    self.tools[key] = None if key in self.tools else span
            elif scope.get("agent_span_id") == sid and "parent_agent_span_id" not in scope:
                agents.append(span)

        self.main = min(
            agents,
            key=lambda s: (not s.get("is_app_root"), s["start_time"], -s["end_time"], s["span_id"]),
            default=None,
        )
        self.models.sort(key=lambda m: (m["start_time"], m["end_time"], m["span_id"]))
        main_id = self.main["span_id"] if self.main else None
        self.main_models = [m for m in self.models if self.owners[m["span_id"]] == main_id]

    def output_sources(self) -> list[Span]:
        # 只用主调用的输出做终答去重，子 Agent 仍展示各自的模型步骤。
        return [*self.models, self.main] if self.main and self.main_models else self.models

    def _final_output(self) -> tuple[str, int] | None:
        """只移除首屏已经展示的终答，保留同一条输出里的思考片段。"""
        main = self.main
        fallback = not main or needs_model_answer(main)
        candidates = self.models if fallback else self.main_models
        last = max(candidates, key=lambda m: (m["end_time"], m["span_id"]), default=None)
        if not last or (main and self.owners[last["span_id"]] != main["span_id"]):
            return None
        text = _answer(last)
        if not text or (main and not fallback and text != _answer(main)):
            return None
        return last["span_id"], len(last["attributes"]["gen_ai.output.messages"]) - 1

    def build(self) -> dict[str, Any]:
        # 先按 Agent 实例和调用 ID 匹配。ID 重用时再用工具名消歧，两端都唯一才关联。
        parts = [(model, *item) for model in self.models for item in _model_parts(model)]
        calls = Counter(
            (self.owners[model["span_id"]], str(part["id"]), name)
            for model, _, _, part in parts
            if part.get("type") == "tool_call" and part.get("id")
            for name in {"", str(part.get("name") or "")}
        )
        final = self._final_output()
        messages: list[dict[str, Any]] = []
        links: list[dict[str, Any]] = []
        for model, i, j, part in parts:
            trace_id, span_id = model["trace_id"], model["span_id"]
            scope = self.scopes[span_id]
            mid = f"{trace_id}/{span_id}/{i}/{j}"
            link = {"message_id": mid, "trace_id": trace_id, "span_id": span_id, "output_index": i, "part_index": j}
            link.update(scope)
            kind = part.get("type")
            if kind == "tool_call":
                key = (self.owners[span_id], str(part.get("id", "")), "")
                if (calls[key] > 1 or self.tools.get(key) is None) and part.get("name"):
                    key = (*key[:2], str(part["name"]))
                tool = self.tools.get(key) if calls[key] == 1 else None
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

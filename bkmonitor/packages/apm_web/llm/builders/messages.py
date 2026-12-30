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
        for role, span, text, time_key in (
            ("user", start, question, "start_time"),
            ("assistant", end, answer, "end_time"),
        ):
            if not span or not text:
                continue
            mid = f"{trace_id}/{role}"
            created_at = datetime.fromtimestamp(span[time_key] / 1_000_000, UTC).isoformat()
            status = "error" if role == "assistant" and failed else "complete"
            messages.append(_message(mid, role, text, status, created_at=created_at))
            links.append({"message_id": mid, "trace_id": trace_id})
    return {"messages": messages, "links": links}


def _string(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _tool_description(tool: Span, model: Span, name: str) -> str | None:
    """同名工具的定义可能随模型调用变化，只在发起本次调用的模型中查找。"""
    description = tool["attributes"].get("gen_ai.tool.description")
    if isinstance(description, str) and description.strip():
        return description
    definitions = model["attributes"].get("gen_ai.tool.definitions")
    if not isinstance(definitions, list):
        return None
    for item in definitions:
        if not isinstance(item, dict) or item.get("name") != name:
            continue
        description = item.get("description")
        if isinstance(description, str) and description.strip():
            return description
    return None


def _tool_messages(tool: Span, part: dict[str, Any], model: Span) -> list[dict[str, Any]]:
    """按小鲸的 tool_calls 和 tool_call_id 配对，一次返回调用及结果。"""
    attrs = tool["attributes"]
    name = attrs.get("gen_ai.tool.name") or part.get("name")
    if not isinstance(name, str) or not name:
        return []
    code = tool["status"].get("code")
    if code not in (StatusCode.OK.value, StatusCode.ERROR.value) and "gen_ai.tool.call.result" not in attrs:
        return []

    # 同一轮的不同 Agent 可以复用调用 ID，消息列表需要按执行实例唯一标识。
    prefix = f"{tool['trace_id']}/{tool['span_id']}"
    call_id = f"{prefix}/call"
    function = {"name": name, "arguments": _string(attrs.get("gen_ai.tool.call.arguments", ""))}
    if description := _tool_description(tool, model, part.get("name") or name):
        function["description"] = description
    if attrs.get("gen_ai.tool.type") in ("skill", "mcp", "subagent", "function"):
        function["function_type"] = attrs["gen_ai.tool.type"]
    call = {"id": call_id, "type": "function", "function": function}
    result = _message(
        f"{prefix}/result",
        "tool",
        _string(attrs.get("gen_ai.tool.call.result", "")),
        "error" if code == StatusCode.ERROR.value else "complete",
        tool_call_id=call_id,
        duration=max(0, tool["end_time"] - tool["start_time"]) / 1000,
    )
    if code == StatusCode.ERROR.value and (error := tool["status"].get("message")):
        result["error"] = error
    return [_message(call_id, "assistant", "", tool_calls=[call]), result]


def agent_owners(raw: list[Span], spans: list[Span]) -> tuple[dict[str, str], set[str]]:
    """跨普通 Span 找最近的 Agent。纯模型 Trace 按模型子树隔离工具调用。"""
    owners: dict[str, str] = {}
    roots: set[str] = set()
    stack = [(node, "", "") for node in FlowBuilder(raw, spans).build_tree()]
    while stack:
        node, agent, model = stack.pop()
        sid = node["span_id"]
        operation = node["attributes"]["gen_ai.operation.name"].lower()
        if operation == "invoke_agent" or (operation == "invoke_workflow" and not agent):
            if not agent:
                roots.add(sid)
            agent = sid
        elif node["span_type"] == SpanType.LLM:
            model = sid
        owners[sid] = agent or model
        stack.extend((child, agent, model) for child in node["childs"])
    return owners, roots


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
        self.owners, roots = agent_owners(raw, spans)
        self.models: list[Span] = []
        self.tools: dict[tuple[str, str, str], Span | None] = {}
        agents: list[Span] = []
        for span in spans:
            sid = span["span_id"]
            if sid not in self.owners:
                continue
            owner = self.owners[sid]
            attrs = span["attributes"]
            if span.get("span_type") == SpanType.LLM:
                if attrs["gen_ai.operation.name"].lower() != "embeddings":
                    self.models.append(span)
            elif owner and span.get("span_type") == SpanType.TOOL and (call_id := attrs.get("gen_ai.tool.call.id")):
                for name in {"", str(attrs.get("gen_ai.tool.name") or "")}:
                    key = (owner, str(call_id), name)
                    self.tools[key] = None if key in self.tools else span
            elif sid in roots:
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
        for model, i, j, part in parts:
            trace_id, span_id = model["trace_id"], model["span_id"]
            mid = f"{trace_id}/{span_id}/{i}/{j}"
            kind = part.get("type")
            if kind == "tool_call":
                key = (self.owners[span_id], str(part.get("id", "")), "")
                if (calls[key] > 1 or self.tools.get(key) is None) and part.get("name"):
                    key = (*key[:2], str(part["name"]))
                tool = self.tools.get(key) if calls[key] == 1 else None
                # 历史消息中孤立的 tool_calls 会被小鲸显示为仍在调用。
                if tool:
                    messages.extend(_tool_messages(tool, part, model))
            elif kind in ("reasoning", "thinking") and (text := _text(part)):
                messages.append(_message(mid, "reasoning", [text]))
            elif kind in (None, "", "text", "output_text") and (text := _text(part)):
                if (span_id, i) == final:
                    continue
                messages.append(_message(mid, "assistant", text))
        return {"messages": messages}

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
from typing import Any

from django.db.models import Q

from constants.apm import LLMProduct

from .fields import OPERATION_NAME_ALIASES, MessageFields
from .utils import (
    CONTENT_FIELDS,
    first,
    nonnegative_int,
    normalize_schema,
    put,
    safe_parse,
    split_system,
    standard_content,
    tool_call_part,
    tool_response_part,
)
from ..constants import STANDARD_FIELDS

ALIASES = {
    "gen_ai.conversation.id": "session.id",
    "gen_ai.request.model": "langfuse.observation.model.name",
    "gen_ai.request.reasoning.level": "langfuse.observation.metadata.reasoningEffort",
}

MESSAGE_FIELDS = MessageFields(
    shared_output="attributes.langfuse.observation.output",
    uses_shared_output=lambda attrs: bool(attrs.get("langfuse.observation.type")),
    structure=("langfuse.observation.type", "langfuse.internal.is_app_root"),
    inputs=("langfuse.observation.input",),
    tool=("langfuse.observation.input",),
)

OBSERVATION_TYPE = "attributes.langfuse.observation.type"
ROOT_TYPES = ("span", "agent", "chain")
APP_ROOT_FILTER = Q(**{"attributes.langfuse.internal.is_app_root": "true", OBSERVATION_TYPE: list(ROOT_TYPES)})


def _parse(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def is_app_root(attrs: dict[str, Any]) -> bool:
    # 同一轮的 event 也可能带根标记，不能用它判定回答。
    if attrs.get("langfuse.internal.is_app_root") is not True:
        return False
    return str(attrs.get("langfuse.observation.type", "")).lower() in ROOT_TYPES


def _text_part(value: Any) -> dict[str, Any] | None:
    if value in (None, ""):
        return None
    content = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return {"type": "text", "content": content}


def _message_part(source: Any) -> dict[str, Any] | None:
    if not isinstance(source, dict):
        return _text_part(source)

    part_type = str(source.get("type", "")).lower()
    if part_type in {"text", "reasoning"}:
        if part := _text_part(first(source, "content", "text")):
            part["type"] = part_type
        return part

    if part_type == "thinking":
        if part := _text_part(source.get("thinking")):
            part["type"] = "reasoning"
        return part

    if part_type in {"tool_use", "tool_call"}:
        name = source.get("name")
        if name in (None, ""):
            return None
        part: dict[str, Any] = {
            "type": "tool_call",
            "name": str(name),
            "arguments": _parse(first(source, "input", "arguments") or {}),
        }
        if (call_id := first(source, "id", "call_id")) is not None:
            part["id"] = str(call_id)
        return part

    if part_type in {"tool_result", "tool_call_response"}:
        response = first(source, "content", "response")
        if response is None:
            return None
        part = {"type": "tool_call_response", "response": _parse(response)}
        if (call_id := first(source, "tool_use_id", "id", "call_id")) is not None:
            part["id"] = str(call_id)
        return part

    return None


def _message(source: Any, default_role: str) -> dict[str, Any] | None:
    if not isinstance(source, dict):
        part = _text_part(source)
        return {"role": default_role, "parts": [part]} if part else None

    if "role" not in source:
        part = _text_part(source)
        return {"role": default_role, "parts": [part]} if part else None

    role = str(source.get("role") or default_role).lower()
    content = source.get("content")
    if role == "tool":
        parts = [tool_response_part(content, source.get("tool_call_id"))]
    else:
        values = content if isinstance(content, list) else [content]
        parts = [part for value in values if (part := _message_part(value))]
        tool_calls = source.get("tool_calls")
        if isinstance(tool_calls, list):
            parts.extend(tool_call_part(call) for call in tool_calls if isinstance(call, dict))
    if not parts:
        return None
    if all(part["type"] == "tool_call_response" for part in parts):
        role = "tool"
    return {"role": role, "parts": parts}


def _messages(value: Any, default_role: str) -> list[dict[str, Any]]:
    values = value if isinstance(value, list) else [value]
    return [message for item in values if (message := _message(item, default_role))]


def _definitions(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    definitions: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        function = item.get("function") if isinstance(item.get("function"), dict) else item
        if function.get("name") in (None, ""):
            continue
        definitions.append(
            {
                "type": str(item.get("type") or "function"),
                "name": str(function["name"]),
                "description": str(function.get("description", "")),
                "parameters": normalize_schema(safe_parse(function.get("parameters", {}))),
            }
        )
    return definitions


def _add_generation_content(target: dict[str, Any], attrs: dict[str, Any]) -> None:
    source = _parse(attrs.get("langfuse.observation.input"))
    instructions: list[dict[str, Any]] = []
    inputs: list[dict[str, Any]] = []
    definitions: list[dict[str, Any]] = []
    messages = None
    if isinstance(source, dict) and "role" not in source:
        if part := _text_part(source.get("systemPrompt")):
            instructions.append(part)
        messages = source.get("messages")
        if not isinstance(messages, list):
            messages = source.get("lastMessages")
        if isinstance(messages, list):
            inputs = _messages(messages, "user")
        elif source not in (None, "") and not any(
            key in source for key in ("systemPrompt", "messages", "lastMessages", "tools")
        ):
            inputs = _messages(source, "user")
        definitions = _definitions(source.get("tools"))
    elif source not in (None, ""):
        if isinstance(source, list) and all(isinstance(item, dict) and "role" in item for item in source):
            messages = source
        elif isinstance(source, dict) and "role" in source:
            messages = [source]
        inputs = _messages(source, "user")

    put(target, "gen_ai.operation.name", "chat" if isinstance(messages, list) else "text_completion")
    message_instructions, inputs = split_system(inputs)
    instructions.extend(message_instructions)
    put(target, "gen_ai.system_instructions", instructions)
    put(target, "gen_ai.input.messages", inputs)
    put(target, "gen_ai.tool.definitions", definitions)

    output = _parse(attrs.get("langfuse.observation.output"))
    if isinstance(output, list) and output and all(isinstance(item, dict) and item.get("role") for item in output):
        outputs = _messages(output, "assistant")
    elif isinstance(output, list):
        parts = [part for item in output if (part := _message_part(item))]
        if len(parts) == len(output):
            outputs = [{"role": "assistant", "parts": parts}] if parts else []
        else:
            part = _text_part(output)
            outputs = [{"role": "assistant", "parts": [part]}] if part else []
    else:
        outputs = _messages(output, "assistant") if output not in (None, "") else []
    put(target, "gen_ai.output.messages", outputs)


def _add_tool_content(target: dict[str, Any], span: dict[str, Any]) -> None:
    attrs = span["attributes"]
    arguments = _parse(attrs.get("langfuse.observation.input"))
    if isinstance(arguments, dict) and isinstance(arguments.get("arguments"), str):
        arguments = {**arguments, "arguments": _parse(arguments["arguments"])}
    put(target, "gen_ai.tool.call.arguments", arguments)
    put(target, "gen_ai.tool.call.result", _parse(attrs.get("langfuse.observation.output")))

    name = span.get("span_name")
    if isinstance(name, str):
        name = name.removeprefix("tool-").removeprefix("subagent-tool-")
        put(target, "gen_ai.tool.name", name)


def _add_root_content(target: dict[str, Any], attrs: dict[str, Any]) -> bool:
    """填充展示内容，返回末条输出能否用于判定。"""
    put(target, "gen_ai.input.messages", _messages(_parse(attrs.get("langfuse.observation.input")), "user"))
    if "gen_ai.output.messages" in target:
        return True
    raw = attrs.get("langfuse.observation.output")
    output = _parse(raw)
    # 展示允许把任意 JSON 转成文本，判定时排除截断内容、无角色对象和被过滤的末条消息。
    values = output if isinstance(output, list) else [output]
    messages = []
    last_message = None
    for item in values:
        last_message = _message(item, "assistant")
        if last_message:
            messages.append(last_message)
    put(target, "gen_ai.output.messages", messages)
    if not last_message:
        return False
    if isinstance(output, str) and output == raw and output.lstrip().startswith(("{", "[", '"')):
        return False
    last = values[-1]
    return isinstance(last, str) or (
        isinstance(last, dict)
        and bool(last.get("role"))
        and isinstance(last.get("content"), str | list)
        and not last.get("tool_calls")
        and last.get("finish_reason") not in ("tool_call", "tool_calls", "tool_use")
    )


def _add_usage(target: dict[str, Any], attrs: dict[str, Any]) -> None:
    source = _parse(attrs.get("langfuse.observation.usage_details"))
    if not isinstance(source, dict):
        return

    def token_sum(*keys: str) -> int | None:
        values = [value for key in keys if (value := nonnegative_int(source.get(key))) is not None]
        return sum(values) if values else None

    if "prompt_tokens" in source or "completion_tokens" in source:
        input_tokens = nonnegative_int(source.get("prompt_tokens"))
        output_tokens = nonnegative_int(source.get("completion_tokens"))
        prompt_details = source.get("prompt_tokens_details") or {}
        completion_details = source.get("completion_tokens_details") or {}
        cache_read_tokens = (
            nonnegative_int(prompt_details.get("cached_tokens")) if isinstance(prompt_details, dict) else None
        )
        reasoning_tokens = (
            nonnegative_int(completion_details.get("reasoning_tokens"))
            if isinstance(completion_details, dict)
            else None
        )
        cache_write_tokens = None
    else:
        cache_read_tokens = token_sum("input_cached_tokens", "cache_read_input_tokens")
        cache_write_tokens = token_sum("cache_creation_input_tokens")
        reasoning_tokens = token_sum("output_reasoning_tokens")
        input_tokens = token_sum(
            "input", "input_cached_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"
        )
        output_tokens = token_sum("output", "output_reasoning_tokens")

    put(target, "gen_ai.usage.input_tokens", input_tokens)
    put(target, "gen_ai.usage.output_tokens", output_tokens)
    put(target, "gen_ai.usage.cache_read.input_tokens", cache_read_tokens)
    put(target, "gen_ai.usage.cache_write.input_tokens", cache_write_tokens)
    put(target, "gen_ai.usage.reasoning.output_tokens", reasoning_tokens)


def convert(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    spans: list[dict[str, Any]] = []
    for span in raw:
        attrs = span["attributes"]
        attributes = {
            key: value
            for key, value in attrs.items()
            if key in STANDARD_FIELDS and key not in CONTENT_FIELDS and value not in (None, "", [])
        }
        attributes.update(standard_content(attrs))
        observation_type = str(attrs.get("langfuse.observation.type", "")).lower()
        operation: str | None = OPERATION_NAME_ALIASES[LLMProduct.LANGFUSE.value].get(observation_type)
        # generation 由消息结构细分；普通 span 只有应用根节点才归为 Agent。
        if observation_type == "generation" or (
            observation_type == "span" and attrs.get("langfuse.internal.is_app_root") is not True
        ):
            operation = None
        put(attributes, "gen_ai.operation.name", operation)
        for target, source_key in ALIASES.items():
            put(attributes, target, attrs.get(source_key))
        temperature = attrs.get("langfuse.observation.metadata.temperature")
        if isinstance(temperature, str):
            try:
                temperature = float(temperature)
            except ValueError:
                temperature = None
        if isinstance(temperature, int | float) and not isinstance(temperature, bool):
            put(attributes, "gen_ai.request.temperature", temperature)
        if observation_type == "agent":
            put(attributes, "gen_ai.agent.name", span.get("span_name"))
        _add_usage(attributes, attrs)
        display_only = False
        if observation_type == "generation":
            _add_generation_content(attributes, attrs)
        elif observation_type == "tool":
            _add_tool_content(attributes, span)
        elif observation_type in {"agent", "chain"} or (
            observation_type == "span" and attrs.get("langfuse.internal.is_app_root") is True
        ):
            display_only = not _add_root_content(attributes, attrs)
        if not attributes:
            continue
        spans.append(
            {
                "trace_id": span["trace_id"],
                "span_id": span["span_id"],
                "parent_span_id": span["parent_span_id"],
                "span_name": span["span_name"],
                "start_time": span["start_time"],
                "end_time": span["end_time"],
                "elapsed_time": span["elapsed_time"],
                "status": span["status"],
                "resource": span["resource"],
                "attributes": attributes,
                "_display_only": display_only,
            }
        )
    return spans

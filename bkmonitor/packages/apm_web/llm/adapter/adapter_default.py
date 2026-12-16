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

from typing import Any

from apm_web.llm.constants import STANDARD_FIELDS

from .utils import standard_content


def extract_system_instructions(content: dict[str, Any]) -> None:
    messages = content.get("gen_ai.input.messages")
    if not isinstance(messages, list):
        return

    regular: list[Any] = []
    extracted: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "system":
            regular.append(message)
            continue
        parts = message.get("parts")
        if not isinstance(parts, list) or not parts or any(not isinstance(part, dict) for part in parts):
            regular.append(message)
            continue
        extracted.extend(parts)

    if not extracted:
        return
    instructions: list[Any] = []
    for part in [*(content.get("gen_ai.system_instructions") or []), *extracted]:
        if part not in instructions:
            instructions.append(part)
    content["gen_ai.system_instructions"] = instructions
    if regular:
        content["gen_ai.input.messages"] = regular
    else:
        content.pop("gen_ai.input.messages", None)


def _flatten_tool_definition(item: Any) -> Any:
    """兼容 OpenAI 将工具名称、描述和参数放在 function 内的格式。"""
    if not isinstance(item, dict) or item.get("type") != "function" or "name" in item:
        return item
    function = item.get("function")
    if not isinstance(function, dict) or not isinstance(function.get("name"), str) or not function["name"].strip():
        return item
    # 保留顶层已有字段，不重复返回嵌套的参数定义，也不修改原始 Span。
    return {**function, **{key: value for key, value in item.items() if key != "function"}}


def convert(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    spans: list[dict[str, Any]] = []
    for span in raw:
        attrs = span["attributes"]
        attributes = {
            key: value for key, value in attrs.items() if key in STANDARD_FIELDS and value not in (None, "", [])
        }
        attributes.update(standard_content(attrs))
        extract_system_instructions(attributes)
        if isinstance(definitions := attributes.get("gen_ai.tool.definitions"), list):
            attributes["gen_ai.tool.definitions"] = [_flatten_tool_definition(item) for item in definitions]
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
            }
        )
    return spans

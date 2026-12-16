"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import re
from dataclasses import dataclass
from typing import Any

from opentelemetry.trace import StatusCode

from .adapter_langfuse import is_app_root


@dataclass
class MainCall:
    """每条 Trace 只保留主调用标识和判定结果，不持有正文。"""

    span_id: str
    require_success: bool = False
    has_final_answer: bool | None = None

    @classmethod
    def select(cls, spans: list[dict[str, Any]]) -> "MainCall | None":
        if not (span := _main_agent(spans)):
            return None
        return cls(span["span_id"], require_success=is_app_root(span["attributes"]))

    @property
    def output_fields(self) -> tuple[str, ...]:
        if self.require_success:
            return ("gen_ai.output.messages", "langfuse.observation.output")
        return ("gen_ai.output.messages",)

    def observe(self, span: dict[str, Any], source: dict[str, Any], *, display_only: bool) -> None:
        """在标准化后、正文裁剪前判定。展示层可能跳过空值或保留空数组原文。"""
        raw = source.get("gen_ai.output.messages")
        if not self.require_success and raw is None:
            return
        if raw == [] or isinstance(raw, str) and re.fullmatch(r"\s*(?:\[\s*\])?", raw):
            answer = False
        else:
            answer = None if display_only else has_final_answer(span["attributes"].get("gen_ai.output.messages"))
        if not self.require_success:
            self.has_final_answer = answer
            return
        code = (span.get("status") or {}).get("code")
        if code == StatusCode.ERROR.value:
            self.has_final_answer = False
        elif code == StatusCode.OK.value and answer:
            self.has_final_answer = True


def _main_agent(spans: list[dict[str, Any]]) -> dict[str, Any] | None:
    """从首尾预览或完整链路选末次外层调用。子 Agent 可能晚于父级结束。"""
    agents: list[dict[str, Any]] = [
        span
        for span in spans
        if span.get("span_id")
        and (attrs := span.get("attributes"))
        and (attrs.get("gen_ai.operation.name") in ("invoke_agent", "invoke_workflow") or is_app_root(attrs))
    ]
    if len(agents) <= 1:
        return agents[0] if agents else None
    parents: dict[str, str | None] = {
        span["span_id"]: span.get("parent_span_id") for span in spans if span.get("span_id")
    }
    agent_ids: set[str] = {span["span_id"] for span in agents}

    def is_outer(span: dict[str, Any]) -> bool:
        parent = span.get("parent_span_id")
        seen: set[str] = set()
        while parent and parent not in seen:
            if parent in agent_ids:
                return False
            seen.add(parent)
            parent = parents.get(parent)
        return True

    return max(
        filter(is_outer, agents),
        key=lambda span: (span.get("end_time") or 0, -(span.get("start_time") or 0)),
        default=None,
    )


def has_final_answer(messages: Any) -> bool | None:
    """只判定标准消息的最后一条。格式未知时沿用原始异常状态。"""
    if not isinstance(messages, list):
        return None
    if not messages:
        return False
    last = messages[-1]
    if not isinstance(last, dict) or not isinstance(last.get("parts"), list) or not isinstance(last.get("role"), str):
        return None
    if last.get("finish_reason") in ("tool_call", "tool_calls", "tool_use") or any(
        isinstance(part, dict) and part.get("type") == "tool_call" for part in last["parts"]
    ):
        return False
    return last["role"] in ("assistant", "model") and any(
        isinstance(part, dict)
        and part.get("type") in (None, "", "text", "input_text", "output_text")
        and (text := part.get("content", part.get("text"))) not in (None, "", [], {})
        and (not isinstance(text, str) or text.strip())
        for part in last["parts"]
    )

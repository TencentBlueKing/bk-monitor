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

from collections.abc import Collection
from typing import TYPE_CHECKING, Any

from django.db.models import Q

from constants.apm import LLMProduct

from . import adapt_spans, adapter_agentlens, adapter_bkaidev, adapter_galileo, adapter_langfuse
from .fields import operation_alias_query, resolve_product, resolve_query_field
from ..constants import SpanType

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
)
_TOOL_SUMMARY_FIELDS = ("gen_ai.tool.call.id", "gen_ai.tool.name", "gen_ai.tool.type")
_TOOL_FIELDS = ("gen_ai.tool.description", "gen_ai.tool.call.arguments", "gen_ai.tool.call.result")
_SESSION_ID = "attributes.gen_ai.conversation.id"

_PRODUCT_FIELDS = {
    LLMProduct.AGENTLENS.value: adapter_agentlens.MESSAGE_FIELDS,
    LLMProduct.AIDEV.value: adapter_bkaidev.MESSAGE_FIELDS,
    LLMProduct.LANGFUSE.value: adapter_langfuse.MESSAGE_FIELDS,
    LLMProduct.GALILEO.value: adapter_galileo.MESSAGE_FIELDS,
}


def session_keys(products: Collection[str]) -> tuple[str, ...]:
    keys = {_SESSION_ID} | {resolve_query_field(product, _SESSION_ID) for product in products}
    if LLMProduct.GALILEO.value in products:
        keys.update(f"attributes.{key}" for key in adapter_galileo.ALIASES["gen_ai.conversation.id"])
    return tuple(sorted(keys))


def query_fields(products: Collection[str], mode: str) -> tuple[str, ...]:
    """按当前应用的产品集合选择字段。父链查询仅需要结构和操作类型。"""
    fields: set[str] = set(_BASE_FIELDS)
    extras = [_PRODUCT_FIELDS[p] for p in products if p in _PRODUCT_FIELDS]
    attrs = {key for extra in extras for key in extra.structure}
    if mode in ("session", "input", "output"):
        fields.update(session_keys(products))
    if mode in ("session", "input"):
        attrs.add("gen_ai.input.messages")
        attrs.update(key for extra in extras for key in extra.inputs)
    if mode in ("session", "output", "process"):
        attrs.add("gen_ai.output.messages")
        attrs.update(key for extra in extras for key in extra.outputs)
    if mode in ("process", "tool"):
        attrs.update(_TOOL_SUMMARY_FIELDS)
        attrs.update(key for extra in extras for key in extra.summary)
    if mode == "tool":
        fields.add("status.message")
        attrs.update(_TOOL_FIELDS)
        attrs.update(key for extra in extras for key in extra.tool)
    if mode in ("session", "output", "tool"):
        fields.update(extra.shared_output for extra in extras)
    elif mode == "input" and LLMProduct.GALILEO.value in products:
        fields.add("events")
    fields.update(f"attributes.{key}" for key in attrs)
    return tuple(sorted(fields))


def preview_filter(products: Collection[str], *, model: bool = False) -> Q:
    """按标准操作查询首尾预览。用 | 展平各产品的别名，避免嵌套 OR。"""
    names = (
        ["chat", "generate_content", "text_completion", "fetch_response"]
        if model
        else ["invoke_agent", "invoke_workflow"]
    )
    condition = Q(**{"attributes.gen_ai.operation.name": names})
    for product in sorted(products):
        condition |= operation_alias_query(product, names)
    if LLMProduct.AIDEV.value in products:
        if model:
            condition |= Q(**{"attributes.traceloop.span.kind": ["llm"]})
        else:
            condition |= Q(**{"attributes.traceloop.span.kind": ["agent", "workflow"]})
            condition |= Q(**{"attributes.chain.type": ["workflow"]}) | Q(span_name="chain.workflow")
    return condition


def preview_order(products: Collection[str]) -> list[str]:
    root = ["attributes.langfuse.internal.is_app_root desc"] if LLMProduct.LANGFUSE.value in products else []
    return [*root, "start_time asc", "end_time desc", "span_id asc"]


def adapt_messages(raw: list[Span], entity_set: EntitySet) -> list[Span]:
    """按服务适配并保留会话消息需要的主调用标记。"""
    for span in raw:
        span.setdefault("parent_span_id", "")
    spans = adapt_spans(raw, entity_set)
    agents = {(s["trace_id"], s["span_id"]): s for s in spans if s.get("span_type") == SpanType.AGENT}
    if not agents:
        return spans
    for source in raw:
        if not (agent := agents.get((source["trace_id"], source["span_id"]))):
            continue
        if adapter_langfuse.is_app_root(source["attributes"]):
            agent["is_app_root"] = True
        elif (
            source["span_name"] == "agent.execution"
            and adapter_bkaidev.is_legacy(source["attributes"])
            and resolve_product(entity_set, source["resource"].get("service.name", "")) == LLMProduct.AIDEV.value
        ):
            agent["use_model_output"] = True
    return spans


def missing_outputs(spans: list[Span], sources: dict[str, Span], entity_set: EntitySet) -> dict[str, str]:
    """返回需补查的 Span ID 和所在字段。工具、普通 Span 和已含输出的调用都不补查。"""
    result: dict[str, str] = {}
    for span in spans:
        if "gen_ai.output.messages" in span["attributes"]:
            continue
        product = resolve_product(entity_set, span["resource"].get("service.name", ""))
        fields = _PRODUCT_FIELDS.get(product)
        if fields and fields.uses_shared_output(sources[span["span_id"]]["attributes"]):
            result[span["span_id"]] = fields.shared_output
    return result


def apply_outputs(outputs: list[Span], sources: dict[str, Span], extra: list[Span], entity_set: EntitySet) -> None:
    """只更新本次补查的消息正文，保留已有的执行关系和工具摘要。"""
    targets = {s["span_id"]: s for s in outputs}
    raw: list[Span] = []
    for row in extra:
        sid = row["span_id"]
        if sid not in targets or row["trace_id"] != targets[sid]["trace_id"]:
            continue
        source = sources[sid]
        source["attributes"].update(row.get("attributes", {}))
        if row.get("events"):
            source["events"] = row["events"]
        raw.append(source)
    for span in adapt_spans(raw, entity_set):
        if messages := span["attributes"].get("gen_ai.output.messages"):
            targets[span["span_id"]]["attributes"]["gen_ai.output.messages"] = messages

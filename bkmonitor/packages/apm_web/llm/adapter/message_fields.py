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

from . import adapt_spans, adapter_galileo
from .adapter_langfuse import is_app_root
from .fields import operation_query, resolve_product, resolve_query_fields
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
_TOOL_SUMMARY_FIELDS = (
    "attributes.gen_ai.tool.call.id",
    "attributes.gen_ai.tool.name",
    "attributes.gen_ai.tool.type",
    "attributes.tool.name",
    "attributes.traceloop.entity.name",
)
# Galileo 新旧版本分别上报标准字段和旧版别名，原有分组接口仍以标准字段为准。
SESSION_KEYS = (
    *resolve_query_fields("attributes.gen_ai.conversation.id"),
    *(f"attributes.{field}" for field in adapter_galileo.ALIASES["gen_ai.conversation.id"]),
)
# 这些别名也用于记录工具参数和结果，不能随全链路过程一起读取。
_DETAIL_FIELDS = (
    "attributes.input.value",
    "attributes.output.value",
    "attributes.traceloop.entity.input",
    "attributes.traceloop.entity.output",
    "attributes.langfuse.observation.input",
    "attributes.langfuse.observation.output",
)
_SESSION_FIELDS = (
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
PROCESS_FIELDS = (*_BASE_FIELDS, *_OUTPUT_FIELDS, *_TOOL_SUMMARY_FIELDS)
_TOOL_FIELDS = (
    *_BASE_FIELDS,
    *_TOOL_SUMMARY_FIELDS,
    "status.message",
    "attributes.gen_ai.tool.description",
    "attributes.gen_ai.tool.call.arguments",
    "attributes.gen_ai.tool.call.result",
    "attributes.tool.input",
    "attributes.tool.output",
    *_DETAIL_FIELDS,
)


# 共用字段在工具 Span 上可能是很大的返回值。仅对缺少标准输出的模型和主调用补查。
_SHARED_OUTPUT = {
    LLMProduct.AGENTLENS.value: "attributes.output.value",
    LLMProduct.AIDEV.value: "attributes.traceloop.entity.output",
    LLMProduct.LANGFUSE.value: "attributes.langfuse.observation.output",
    LLMProduct.GALILEO.value: "events",
}


def query_fields(products: Collection[str], mode: str) -> tuple[str, ...]:
    """首屏、末次模型和单工具已限定操作或 Span，可以读取对应产品的共用字段。"""
    if mode == "output":
        return (
            *_BASE_FIELDS,
            *_OUTPUT_FIELDS,
            *SESSION_KEYS,
            *sorted({_SHARED_OUTPUT[p] for p in products if p in _SHARED_OUTPUT}),
        )
    fields = _TOOL_FIELDS if mode == "tool" else _SESSION_FIELDS
    return (*fields, "events") if LLMProduct.GALILEO.value in products else fields


def preview_filter(products: Collection[str], *, model: bool = False) -> Q:
    """按标准操作查询首尾预览。用 | 展平各产品的别名，避免嵌套 OR。"""
    names = (
        ["chat", "generate_content", "text_completion", "fetch_response"]
        if model
        else ["invoke_agent", "invoke_workflow"]
    )
    condition = Q()
    for product in sorted(products):
        condition |= operation_query(product, names)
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
    """补齐按列查询的缺省容器，按服务统一走 adapt_spans。"""
    for span in raw:
        for field in ("attributes", "resource", "status"):
            span.setdefault(field, {})
        span.setdefault("parent_span_id", "")
        if span.get("events") is None:
            span["events"] = []
    spans = adapt_spans(raw, entity_set)
    sources = {(s["trace_id"], s["span_id"]): s for s in raw}
    for span in spans:
        if span.get("span_type") != SpanType.AGENT:
            continue
        source = sources[span["trace_id"], span["span_id"]]
        if is_app_root(source["attributes"]):
            span["is_app_root"] = True
        # 旧埋点由末次模型提供终答。标准 Agent 的缺失输出不能用中间回复代替。
        elif (
            source["span_name"] == "agent.execution"
            and not source["attributes"].get("gen_ai.operation.name")
            and resolve_product(entity_set, source["resource"].get("service.name", "")) == LLMProduct.AIDEV.value
        ):
            span["use_model_output"] = True
    return spans


def missing_outputs(spans: list[Span], sources: dict[str, Span], entity_set: EntitySet) -> dict[str, str]:
    """返回需补查的 Span ID 和所在字段。工具、普通 Span 和已含输出的调用都不补查。"""
    result: dict[str, str] = {}
    for span in spans:
        if span.get("span_type") not in (SpanType.AGENT, SpanType.LLM):
            continue
        attrs = span["attributes"]
        if "gen_ai.output.messages" in attrs or attrs["gen_ai.operation.name"].lower() == "embeddings":
            continue
        product = resolve_product(entity_set, span["resource"].get("service.name", ""))
        source = sources[span["span_id"]]["attributes"]
        if product == LLMProduct.AGENTLENS.value and str(source.get("gen_ai.span.kind")).upper() != "AGENT":
            continue
        # 带标准操作的 AIDEV Span 由默认适配器处理，不消费旧版 Traceloop 字段。
        if product == LLMProduct.AIDEV.value and source.get("gen_ai.operation.name"):
            continue
        if product == LLMProduct.LANGFUSE.value and not source.get("langfuse.observation.type"):
            continue
        if field := _SHARED_OUTPUT.get(product):
            result[span["span_id"]] = field
    return result

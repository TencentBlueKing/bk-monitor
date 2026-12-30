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

from collections.abc import Collection, Iterator
from typing import TYPE_CHECKING, Any

from django.db.models import Q

from constants.apm import LLMProduct

from . import adapt_spans, adapter_agentlens, adapter_bkaidev, adapter_galileo, adapter_langfuse
from .fields import operation_alias_query, resolve_product, resolve_query_field
from ..constants import SpanType
from ..query import LLMQuery

if TYPE_CHECKING:
    from apm_web.strategy.dispatch.entity import EntitySet

Span = dict[str, Any]

# 保留普通 Span 的父链。过程查询读取可用工具，不读取模型输入。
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
_TOOL_FIELDS = (
    "gen_ai.tool.call.id",
    "gen_ai.tool.name",
    "gen_ai.tool.description",
    "gen_ai.tool.definitions",
    "gen_ai.tool.type",
    "gen_ai.tool.call.arguments",
    "gen_ai.tool.call.result",
)
_SESSION_ID = "attributes.gen_ai.conversation.id"
# 部分索引没有根标记的映射，只能用它过滤，不能用它排序。
LANGFUSE_TYPE = resolve_query_field(LLMProduct.LANGFUSE.value, "attributes.gen_ai.operation.name")
LANGFUSE_ROOT_FILTER = Q(**{"attributes.langfuse.internal.is_app_root": "true"}) & operation_alias_query(
    LLMProduct.LANGFUSE.value, ["invoke_agent", "invoke_workflow"]
)
PREVIEW_ORDER = ("start_time asc", "end_time desc", "span_id asc")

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
    if mode == "process":
        fields.add("status.message")
        attrs.update(_TOOL_FIELDS)
        attrs.update(key for extra in extras for key in extra.summary)
    if mode in ("session", "output"):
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


def missing_langfuse_roots(records: list[Span], previews: list[Span]) -> list[str]:
    """跨服务时，会话 ID 所在的 Span 和选中的 Agent 都可能是 Langfuse 的调用。"""
    langfuse_ids = {
        row["trace_id"] for row in records if row.get("trace_id") and LLMQuery.get_field_value(row, LANGFUSE_TYPE)
    }
    return [
        row["trace_id"]
        for row in previews
        if (row["trace_id"] in langfuse_ids or row["attributes"].get("langfuse.observation.type"))
        and not adapter_langfuse.is_app_root(row["attributes"])
    ]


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


def supplements(
    outputs: list[Span], spans: list[Span], sources: dict[str, Span], entity_set: EntitySet
) -> Iterator[tuple[dict[str, Span], list[str]]]:
    """分批补齐产品共用字段，工具的输入列只能投影到工具，避免取回模型历史上下文。"""
    missing_outputs = (s for s in outputs if "gen_ai.output.messages" not in s["attributes"])
    missing_tools = (
        s
        for s in spans
        if s.get("span_type") == SpanType.TOOL
        and s["attributes"].get("gen_ai.tool.call.id")
        and not {"gen_ai.tool.call.arguments", "gen_ai.tool.call.result"} <= s["attributes"].keys()
    )
    for candidates in (missing_outputs, missing_tools):
        targets: dict[str, Span] = {}
        columns: set[str] = set()
        for span in candidates:
            sid = span["span_id"]
            product = resolve_product(entity_set, span["resource"].get("service.name", ""))
            fields = _PRODUCT_FIELDS.get(product)
            if not fields or not fields.uses_shared_output(sources[sid]["attributes"]):
                continue
            targets[sid] = span
            columns.add(fields.shared_output)
            if span["span_type"] == SpanType.TOOL:
                columns.update(f"attributes.{key}" for key in fields.tool)
        if targets:
            yield targets, sorted(columns)


def apply_supplement(
    targets: dict[str, Span], sources: dict[str, Span], extra: list[Span], entity_set: EntitySet
) -> None:
    """将补查结果交回同一产品适配器，保留已建立的模型与工具引用。"""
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
        targets[span["span_id"]]["attributes"].update(span["attributes"])

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
from collections import defaultdict
from collections.abc import Iterator, Sequence
from typing import Any

from django.conf import settings
from django.db.models import Q
from opentelemetry.semconv.resource import ResourceAttributes
from opentelemetry.trace import StatusCode
from rest_framework import serializers

from constants.apm import LLMProduct, OtlpKey
from constants.otel_query import OperatorEnum
from core.drf_resource import Resource, api

from apm_web.handlers.metric_group import GroupEnum, MetricGroupRegistry
from apm_web.handlers.trace_handler.query import QueryHandler, QueryStringBuilder, SpanQueryTransformer
from apm_web.llm.adapter import adapt_spans, message_fields
from apm_web.llm.adapter.answer import MainCall
from apm_web.llm.adapter.fields import (
    AGENT_CANDIDATE_Q,
    SPAN_TYPES,
    flow_query_fields,
    operation_query,
    resolve_product,
    resolve_query_field,
    resolve_query_fields,
)
from apm_web.llm.builders import messages
from apm_web.llm.builders.flow import TOKEN_FIELDS, FlowBuilder
from apm_web.llm.builders.preview import PREVIEW_LENGTH, prepare_flow_spans
from apm_web.llm.builders.summary import TraceSummary
from apm_web.llm.tokens import TokenUsageBuilder
from apm_web.llm.constants import CalculationType, SpanType
from apm_web.llm.metric_group import LLMMetricGroup
from apm_web.llm.query import LLMQuery, get_query
from apm_web.metric.resources import CalculateByRangeResource as MetricCalculateByRangeResource
from apm_web.models import Application
from apm_web.strategy.dispatch.entity import EntitySet
from bkmonitor.data_source import get_auto_interval
from bkmonitor.data_source.utils.statistics import process_growth_rates
from bkmonitor.utils.thread_backend import InheritParentThread, ThreadPool, run_threads
from bkmonitor.utils.time_tools import TIME_ABBREVIATION_MATCH


logger = logging.getLogger(__name__)


class ListTracesResource(Resource):
    """按指定字段折叠查询 Agent Trace。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        app_name = serializers.CharField(required=True, label="应用名称")
        start_time = serializers.IntegerField(required=True, label="开始时间")
        end_time = serializers.IntegerField(required=True, label="结束时间")
        group_field = serializers.CharField(required=False, default=OtlpKey.TRACE_ID, label="分组字段")
        service_name = serializers.CharField(required=True, label="服务名称")
        keyword = serializers.CharField(required=False, allow_blank=True, default="", label="关键词")
        offset = serializers.IntegerField(required=False, min_value=0, default=0, label="分页偏移")
        limit = serializers.IntegerField(required=False, min_value=1, max_value=100, default=20, label="分页大小")

        def validate(self, attrs):
            if attrs["start_time"] > attrs["end_time"]:
                raise serializers.ValidationError("start_time 不能大于 end_time")
            return attrs

    @staticmethod
    def _build_keyword_query(product: str, bk_biz_id: int, app_name: str, keyword: str) -> str:
        """构造关键词查询，避免 hex32 会话 ID 被误判为仅查询 Trace ID。"""
        if ":" not in keyword and (hex32 := QueryStringBuilder.extract_trace_id(keyword)):
            conversation_field = resolve_query_field(product, "attributes.gen_ai.conversation.id")
            fields = dict.fromkeys((OtlpKey.TRACE_ID, conversation_field))
            return " OR ".join(f'{field}: "{hex32}"' for field in fields)

        return QueryHandler.process_query_string(SpanQueryTransformer(bk_biz_id, app_name), keyword) or ""

    @staticmethod
    def iter_trace_items(
        *,
        bk_biz_id: int,
        app_name: str,
        span_query: LLMQuery,
        entity_set: EntitySet,
        trace_ids: list[str],
        product: str,
        cal_types: Sequence[CalculationType] = (CalculationType.INPUT_TOKENS, CalculationType.OUTPUT_TOKENS),
        include_input_output: bool = True,
        input_output_preview: bool = False,
    ) -> Iterator[dict[str, Any]]:
        """按 Trace 折叠查询预览及统计，不加载完整调用链。"""
        if not trace_ids:
            return

        metric_group = LLMMetricGroup(
            bk_biz_id,
            app_name,
            group_by=[OtlpKey.TRACE_ID],
            filter_dict={"trace_id__eq": trace_ids},
            product=product,
            query=span_query,
        )
        operations: list[str] = [
            name for name, span_type in SPAN_TYPES.items() if span_type in {SpanType.AGENT, SpanType.LLM}
        ]
        extra_filter: Q = operation_query(product, operations)
        # Langfuse 的会话、用户与首轮问答只挂在应用根节点上，而子 Span 可能与根节点同时开始、晚于根节点结束，
        # 仅按时间排序选不中根节点；未上报该字段的 Span 排在最后，没有根节点时退回按时间选取。
        root_first: list[str] = (
            ["attributes.langfuse.internal.is_app_root desc"] if product == LLMProduct.LANGFUSE.value else []
        )
        # 保留纯模型 Trace 的首尾预览；时间相同时优先选覆盖范围更大的外层 Agent。
        input_sort = [*root_first, "start_time asc", "end_time desc"]
        output_sort = [*root_first, "end_time desc", "start_time asc"]
        # 统计按需查询并去重；get() 传播异常，不能把失败伪装成空预览或零 Token。
        cal_types = tuple(dict.fromkeys(cal_types))
        preview_options: dict[str, Any] = {}
        if not include_input_output or input_output_preview:
            preview_options["fields"] = tuple(
                dict.fromkeys(
                    (
                        *flow_query_fields(
                            include_input_output, input_output_preview, products=(product,), include_status=True
                        ),
                        resolve_query_field(product, "attributes.gen_ai.conversation.id"),
                    )
                )
            )
        with ThreadPool(processes=3 + len(cal_types)) as pool:
            input_preview = pool.apply_async(
                span_query.query_trace_preview,
                (trace_ids,),
                {"extra_filter": extra_filter, "sort": input_sort, **preview_options},
            )
            output_preview = pool.apply_async(
                span_query.query_trace_preview,
                (trace_ids,),
                {
                    # agent.execution 恒无输出；UQ 不保留 ~Q 的取反标记，排除条件必须用 __neq。
                    "extra_filter": extra_filter & Q(span_name__neq=["agent.execution"])
                    if product == LLMProduct.AIDEV.value
                    else extra_filter,
                    "sort": output_sort,
                    **preview_options,
                },
            )
            token_queries = {
                cal_type.value: pool.apply_async(metric_group.handle, (cal_type.value,)) for cal_type in cal_types
            }
            errors = pool.apply_async(span_query.query_trace_errors, (trace_ids,))
            previews = [*input_preview.get(), *output_preview.get()]
            token_results: dict[str, list[dict[str, Any]]] = {
                name: query.get() for name, query in token_queries.items()
            }
            error_trace_ids: set[str] = {record[OtlpKey.TRACE_ID] for record in errors.get()}

        spans_by_trace: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        for span in previews:
            trace_id = span[OtlpKey.TRACE_ID]
            if trace_id not in trace_ids:
                continue
            spans_by_trace[trace_id][span[OtlpKey.SPAN_ID]] = span

        tokens_by_trace: dict[str, dict[str, float]] = defaultdict(dict)
        for name, records in token_results.items():
            for record in records:
                tokens_by_trace[record[OtlpKey.TRACE_ID]][name] = record["_result_"]

        if previews:
            del span
        del previews, input_preview, output_preview
        for trace_id in trace_ids:
            spans: dict[str, dict[str, Any]] = spans_by_trace.pop(trace_id, {})
            if not spans:
                continue
            raw_spans: list[dict[str, Any]] = list(spans.values())
            del spans
            main_call = MainCall.select(raw_spans)
            converted_spans = (
                adapt_spans(raw_spans, entity_set, main_call)
                if include_input_output and not input_output_preview
                else prepare_flow_spans(
                    raw_spans,
                    entity_set,
                    include_input_output=include_input_output,
                    preview=input_output_preview,
                    main_call=main_call,
                )
            )
            item: dict[str, Any] = TraceSummary.build(
                trace_id,
                raw_spans,
                converted_spans,
                {name: tokens_by_trace[trace_id].get(name, 0) for name in token_results},
                has_error=trace_id in error_trace_ids,
                has_final_answer=main_call.has_final_answer if main_call else None,
            )
            if input_output_preview:
                item["input"] = item["input"][:PREVIEW_LENGTH]
                item["output"] = item["output"][:PREVIEW_LENGTH]
            yield item

    @classmethod
    def _assemble_group_items(
        cls,
        group_field: str,
        group_ids: list[Any],
        childs_by_group: dict[Any, list[dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        """用已经算好的 compact child 拼分页顺序的 group item，不再碰 raw Span。"""
        items: list[dict[str, Any]] = []
        is_session = group_field in resolve_query_fields("attributes.gen_ai.conversation.id")
        for group_id in group_ids:
            childs: list[dict[str, Any]] | None = childs_by_group.get(group_id)
            if not childs:
                # 会话视角保留缺省行，避免短页掐掉下拉加载。
                if group_field != OtlpKey.TRACE_ID:
                    items.append(cls._empty_group_item(group_field, group_id))
                continue

            if group_field == OtlpKey.TRACE_ID:
                latest_child: dict[str, Any] = max(childs, key=lambda child: child["end_time"])
                items.append(latest_child.copy())
                continue

            childs.sort(key=lambda child: child["end_time"], reverse=True)
            start_time = min(child["start_time"] for child in childs)
            end_time = max(child["end_time"] for child in childs)
            first_input = min(
                (child for child in childs if child["input"]), key=lambda child: child["start_time"], default=None
            )
            if is_session:
                # 末轮中断时不借用历史回答，也不让历史异常覆盖本轮结果。
                status = childs[0]["status"]
                last_output = childs[0]
            else:
                status = "error" if any(child["status"] == "error" for child in childs) else "success"
                last_output = next((child for child in childs if child["output"]), None)
            items.append(
                {
                    "group_id": group_id,
                    "group_field": group_field,
                    "status": status,
                    "input": first_input["input"] if first_input else "",
                    "output": last_output["output"] if last_output else "",
                    "input_tokens": sum(child["input_tokens"] for child in childs),
                    "output_tokens": sum(child["output_tokens"] for child in childs),
                    "start_time": start_time,
                    "end_time": end_time,
                    "elapsed_time": max(0, end_time - start_time),
                    "user_id": next((child["user_id"] for child in childs if child["user_id"]), ""),
                    "childs": childs,
                }
            )

        return items

    @classmethod
    def _empty_group_item(cls, group_field: str, group_id: Any) -> dict[str, Any]:
        return {
            "group_id": group_id,
            "group_field": group_field,
            "status": "",
            "input": "",
            "output": "",
            "input_tokens": 0,
            "output_tokens": 0,
            "start_time": 0,
            "end_time": 0,
            "elapsed_time": 0,
            "user_id": "",
            "childs": [],
        }

    def perform_request(self, validated_request_data):
        group_field = validated_request_data["group_field"]

        bk_biz_id = validated_request_data["bk_biz_id"]
        app_name = validated_request_data["app_name"]
        service_name = validated_request_data["service_name"]
        application = Application.objects.get(
            bk_biz_id=bk_biz_id,
            app_name=app_name,
        )
        entity_set: EntitySet = EntitySet(
            bk_biz_id=bk_biz_id,
            app_name=app_name,
            service_names=[service_name],
        )
        product = resolve_product(entity_set, service_name)
        is_aidev = product == LLMProduct.AIDEV.value
        if is_aidev:
            entity_set = EntitySet(bk_biz_id=bk_biz_id, app_name=app_name)
            filters = []
        else:
            filters = [
                {
                    "key": OtlpKey.get_resource_key(ResourceAttributes.SERVICE_NAME),
                    "operator": OperatorEnum.EQUAL["operator"],
                    "value": [service_name],
                }
            ]
        query_group_field = resolve_query_field(product, group_field)
        query_string = self._build_keyword_query(
            product,
            bk_biz_id,
            app_name,
            validated_request_data["keyword"],
        )
        span_query = get_query(application.build_data_sources())
        group_ids = span_query.query_group_list(
            start_time=validated_request_data["start_time"],
            end_time=validated_request_data["end_time"],
            group_field=query_group_field,
            offset=validated_request_data["offset"],
            limit=validated_request_data["limit"],
            filters=filters,
            query_string=query_string,
            extra_filter=AGENT_CANDIDATE_Q if group_field == OtlpKey.TRACE_ID else None,
        )
        result = {
            "offset": validated_request_data["offset"],
            "limit": validated_request_data["limit"],
            "items": [],
        }
        if not group_ids:
            return result

        group_trace_records = span_query.query_group_trace_list(
            group_field=query_group_field,
            group_ids=group_ids,
        )
        trace_group_map: dict[str, Any] = {}
        for record in group_trace_records:
            trace_id = record.get(OtlpKey.TRACE_ID, "")
            if not trace_id:
                continue

            group_id = LLMQuery.get_field_value(record, query_group_field)
            if group_id is not None and group_id != "" and trace_id not in trace_group_map:
                trace_group_map[trace_id] = group_id

        childs_by_group: dict[Any, list[dict[str, Any]]] = defaultdict(list)
        for child in self.iter_trace_items(
            bk_biz_id=bk_biz_id,
            app_name=app_name,
            span_query=span_query,
            entity_set=entity_set,
            trace_ids=list(trace_group_map),
            product=product,
        ):
            childs_by_group[trace_group_map[child["trace_id"]]].append(child)
        result["items"] = self._assemble_group_items(group_field, group_ids, childs_by_group)
        return result


class ListSpansResource(Resource):
    """根据 Trace ID 或 Span ID 列表查询 Span 列表。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        app_name = serializers.CharField(required=True, label="应用名称")
        trace_id = serializers.CharField(required=False, allow_blank=True, default="", label="trace_id")
        span_id = serializers.CharField(required=False, allow_blank=True, default="", label="span_id")
        span_ids = serializers.ListField(
            child=serializers.CharField(),
            required=False,
            default=list,
            allow_empty=True,
            label="span_ids",
        )

        def validate(self, attrs):
            merged_span_ids = list(dict.fromkeys(sid for sid in [*attrs["span_ids"], attrs["span_id"]] if sid))
            if not attrs["trace_id"] and not merged_span_ids:
                raise serializers.ValidationError("trace_id 和 span_ids 至少传一个")
            attrs["span_ids"] = merged_span_ids
            return attrs

    def perform_request(self, validated_request_data):
        trace_id = validated_request_data["trace_id"]
        span_ids = validated_request_data["span_ids"]
        filters = []
        if trace_id:
            filters.append(
                {
                    "key": OtlpKey.TRACE_ID,
                    "operator": OperatorEnum.EQUAL["operator"],
                    "value": [trace_id],
                }
            )
        if span_ids:
            filters.append(
                {
                    "key": OtlpKey.SPAN_ID,
                    "operator": OperatorEnum.EQUAL["operator"],
                    "value": span_ids,
                }
            )
        params = {
            "bk_biz_id": validated_request_data["bk_biz_id"],
            "app_name": validated_request_data["app_name"],
            "filters": filters,
            "limit": 10000,
            "exclude_field": ["bk_app_code"],
        }
        response = api.apm_api.query_span_list(params)
        raw_spans = response["data"]
        entity_set: EntitySet = EntitySet(
            bk_biz_id=validated_request_data["bk_biz_id"],
            app_name=validated_request_data["app_name"],
        )
        spans = adapt_spans(raw_spans, entity_set)
        return {
            "total": len(spans),
            "spans": spans,
        }


class ListSessionMessagesResource(Resource):
    """按会话、执行过程和工具详情分步加载小鲸消息。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField()
        app_name = serializers.CharField()
        mode = serializers.ChoiceField(choices=("session", "process", "tool"))
        session_id = serializers.CharField(required=False)
        trace_id = serializers.CharField(required=False)
        span_id = serializers.CharField(required=False)
        model_span_id = serializers.CharField(required=False)
        start_time = serializers.IntegerField(required=False)
        end_time = serializers.IntegerField(required=False)
        offset = serializers.IntegerField(min_value=0, default=0)
        limit = serializers.IntegerField(min_value=1, max_value=30, default=20)

        def validate(self, attrs):
            required = {"session": ("session_id",), "process": ("trace_id",), "tool": ("trace_id", "span_id")}
            for field in required[attrs["mode"]]:
                if field not in attrs:
                    raise serializers.ValidationError({field: "该字段必填"})
            start, end = attrs.get("start_time"), attrs.get("end_time")
            if (start is None) != (end is None) or (start is not None and start > end):
                raise serializers.ValidationError("start_time 和 end_time 需同时传入，且开始时间不能晚于结束时间")
            return attrs

    @staticmethod
    def _session(query: LLMQuery, entity_set: EntitySet, products: set[str], params: dict[str, Any]) -> dict[str, Any]:
        limit = params["limit"]
        session_id = params["session_id"]
        session_filter = Q(*(Q(**{f"{key}__eq": [session_id]}) for key in message_fields.SESSION_KEYS), _connector=Q.OR)
        ids = query.query_group_list(
            params.get("start_time"),
            params.get("end_time"),
            OtlpKey.TRACE_ID,
            params["offset"],
            limit + 1,
            extra_filter=session_filter,
            order_by=("end_time desc", "trace_id asc"),
        )
        trace_ids = ids[:limit]
        if not trace_ids:
            return {"mode": "session", "messages": [], "links": [], "has_more": False}

        def preview(ids: list[str], *, model: bool = False, output: bool = False) -> list[dict[str, Any]]:
            rows = query.query_trace_preview(
                ids,
                extra_filter=message_fields.preview_filter(products, model=model),
                sort=["end_time desc", "span_id desc"] if output else message_fields.preview_order(products),
                fields=message_fields.query_fields(products, "output" if output else "session"),
            )
            return message_fields.adapt_messages(rows, entity_set)

        # 先折叠到每轮主调用，只有纯模型或缺少终答的旧版调用需要补取首尾模型。
        first = [span for span in preview(trace_ids) if span.get("span_type") == SpanType.AGENT]
        present = {span["trace_id"] for span in first}
        missing = [tid for tid in trace_ids if tid not in present]
        output_ids = missing + [s["trace_id"] for s in first if messages.needs_model_answer(s)]
        if missing:
            first.extend(preview(missing, model=True))
        last = preview(output_ids, model=True, output=True) if output_ids else []

        def in_session(span: dict[str, Any]) -> bool:
            return span["attributes"].get("gen_ai.conversation.id") in (None, "", session_id)

        result = messages.build_session(
            trace_ids, [s for s in first if in_session(s)], [s for s in last if in_session(s)]
        )
        return {**result, "has_more": len(ids) > limit}

    @staticmethod
    def _tool(query: LLMQuery, entity_set: EntitySet, products: set[str], params: dict[str, Any]) -> dict[str, Any]:
        trace_id = params["trace_id"]

        def read(span_id: str, mode: str) -> list[dict[str, Any]]:
            rows = query.query_by_group_ids(
                OtlpKey.SPAN_ID,
                [span_id],
                extra_filter=Q(trace_id__eq=[trace_id]),
                fields=message_fields.query_fields(products, mode),
                limit=1,
            )
            return message_fields.adapt_messages(
                [s for s in rows if s["trace_id"] == trace_id and s["span_id"] == span_id], entity_set
            )

        tools = read(params["span_id"], "tool")
        models: list[dict[str, Any]] = []
        if tools and tools[0].get("span_type") == SpanType.TOOL and (model_id := params.get("model_span_id")):
            attrs = tools[0]["attributes"]
            if attrs.get("gen_ai.tool.call.id") and (
                not attrs.get("gen_ai.tool.name") or "gen_ai.tool.call.arguments" not in attrs
            ):
                models = read(model_id, "output")
        return messages.build_tool(tools, models)

    @staticmethod
    def _process(query: LLMQuery, entity_set: EntitySet, trace_id: str) -> dict[str, Any]:
        rows = query.query_by_group_ids(OtlpKey.TRACE_ID, [trace_id], fields=message_fields.PROCESS_FIELDS)
        if len(rows) >= query.QUERY_MAX_LIMIT:
            raise serializers.ValidationError("Trace 达到单次查询上限，无法还原完整执行过程")
        # 保留普通 Span 的父链，按执行实例去除历史路由的重复记录。
        unique = {s["span_id"]: s for s in rows if s.get("span_id") and s["trace_id"] == trace_id}
        raw = list(unique.values())
        spans = message_fields.adapt_messages(raw, entity_set)
        if missing := message_fields.missing_outputs(spans, unique, entity_set):
            # 按 Trace 限定一次批量查询，不能把共用字段投影到工具或普通 Span 上。
            extra = query.query_by_group_ids(
                OtlpKey.TRACE_ID,
                [trace_id],
                extra_filter=Q(span_id__eq=list(missing)),
                fields=("trace_id", "span_id", *sorted(set(missing.values()))),
            )
            for row in extra:
                sid = row["span_id"]
                if row["trace_id"] == trace_id and sid in missing:
                    unique[sid]["attributes"].update(row.get("attributes", {}))
                    if row.get("events"):
                        unique[sid]["events"] = row["events"]
            enriched = message_fields.adapt_messages([unique[sid] for sid in missing], entity_set)
            by_id = {s["span_id"]: s for s in enriched}
            spans = [by_id.get(s["span_id"], s) for s in spans]
        return messages.build_process(raw, spans)

    def perform_request(self, validated_request_data):
        params = validated_request_data
        mode, biz_id, app_name = params["mode"], params["bk_biz_id"], params["app_name"]
        empty = {"mode": mode, "messages": [], "links": []}
        if mode == "session":
            empty["has_more"] = False
        if not (0 in settings.LLM_BIZ_LIST or biz_id in settings.LLM_BIZ_LIST):
            return empty
        entity_set = EntitySet(bk_biz_id=biz_id, app_name=app_name)
        products = {resolve_product(entity_set, name) for name in entity_set.service_names} - {""}
        if not products:
            return empty
        application = Application.objects.get(bk_biz_id=biz_id, app_name=app_name)
        query = get_query(application.build_data_sources())
        if mode == "session":
            return self._session(query, entity_set, products, params)
        if mode == "tool":
            return self._tool(query, entity_set, products, params)
        return self._process(query, entity_set, params["trace_id"])


class ListToolCallsResource(Resource):
    """按 Trace 或会话查询标准工具调用的执行摘要。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        app_name = serializers.CharField(required=True, label="应用名称")
        trace_id = serializers.CharField(required=False, allow_blank=True, default="", label="Trace ID")
        group_field = serializers.CharField(
            required=False, default="attributes.gen_ai.conversation.id", label="分组字段"
        )
        group_id = serializers.CharField(required=False, allow_blank=True, default="", label="分组值")
        offset = serializers.IntegerField(required=False, min_value=0, default=0, label="分页偏移")
        limit = serializers.IntegerField(required=False, min_value=1, max_value=10000, default=10000, label="分页大小")

        def validate(self, attrs):
            if attrs["trace_id"]:
                attrs["group_field"] = OtlpKey.TRACE_ID
                attrs["group_id"] = attrs["trace_id"]
            if not attrs["group_id"]:
                raise serializers.ValidationError("group_id 和 trace_id 至少传一个")
            return attrs

    def perform_request(self, validated_request_data):
        application = Application.objects.get(
            bk_biz_id=validated_request_data["bk_biz_id"], app_name=validated_request_data["app_name"]
        )
        span_query: LLMQuery = get_query(application.build_data_sources())
        spans: list[dict[str, Any]] = span_query.query_tool_calls(
            group_field=validated_request_data["group_field"],
            group_id=validated_request_data["group_id"],
            offset=validated_request_data["offset"],
            limit=validated_request_data["limit"],
        )
        tool_calls: list[dict[str, Any]] = [
            {
                "span_id": span.get(OtlpKey.SPAN_ID),
                "tool_call_id": LLMQuery.get_field_value(span, "attributes.gen_ai.tool.call.id") or None,
                "tool_name": LLMQuery.get_field_value(span, "attributes.gen_ai.tool.name") or None,
                "start_time": span.get(OtlpKey.START_TIME),
                "elapsed_time": span.get(OtlpKey.ELAPSED_TIME),
                "status": span.get(OtlpKey.STATUS) or {},
                "events": span.get(OtlpKey.EVENTS) or [],
            }
            for span in spans
        ]
        return {
            "trace_id": validated_request_data["trace_id"],
            "group_field": validated_request_data["group_field"],
            "group_id": validated_request_data["group_id"],
            "total": len(tool_calls),
            "tool_calls": tool_calls,
        }


class ListFlowsResource(Resource):
    """会话查询只返回 Trace 概览，按 Trace ID 查询完整执行线。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        app_name = serializers.CharField(required=True, label="应用名称")
        group_field = serializers.CharField(required=True, label="分组字段")
        group_id = serializers.CharField(required=True, label="分组值")
        include_input_output = serializers.BooleanField(required=False, default=True, label="包含输入输出")
        input_output_preview = serializers.BooleanField(required=False, default=False, label="仅返回输入输出预览")

    @staticmethod
    def _load_main_output(
        span_query: LLMQuery, trace_id: str, raw_spans: list[dict[str, Any]], main_call: MainCall
    ) -> None:
        """结构查询只补取一个主调用的输出，避免全链路的模型和工具正文进入首屏查询。"""
        try:
            outputs = span_query.query_by_group_ids(
                group_field=OtlpKey.SPAN_ID,
                group_ids=[main_call.span_id],
                extra_filter=Q(trace_id__eq=[trace_id]),
                fields=(OtlpKey.TRACE_ID, OtlpKey.SPAN_ID, *(f"attributes.{key}" for key in main_call.output_fields)),
                limit=1,
            )
        except Exception:
            # 附加查询失败时保留执行线和原始错误状态，不影响独立的正文加载。
            logger.warning("Failed to load main output for trace %s", trace_id, exc_info=True)
            return
        if not outputs or outputs[0].get("trace_id") != trace_id or outputs[0].get("span_id") != main_call.span_id:
            return
        output = outputs[0].get("attributes") or {}
        for index, raw in enumerate(raw_spans):
            if raw.get("span_id") == main_call.span_id:
                attrs = {**(raw.get("attributes") or {}), **output}
                raw_spans[index] = {**raw, "attributes": attrs}
                break

    @staticmethod
    def build_trace_flow(
        bk_biz_id: int,
        app_name: str,
        trace_id: str,
        entity_set: EntitySet | None = None,
        include_input_output: bool = True,
        input_output_preview: bool = False,
        include_status: bool = True,
    ) -> FlowBuilder | None:
        """按需加载单个 Trace 的 Span 字段，执行线与 Agent Token 统计共用一次构造。"""
        application = Application.objects.get(bk_biz_id=bk_biz_id, app_name=app_name)
        if entity_set is None:
            entity_set = EntitySet(bk_biz_id=bk_biz_id, app_name=app_name)
        products = tuple(resolve_product(entity_set, service) for service in entity_set.service_names)
        fields = flow_query_fields(
            include_input_output,
            # 正文加载阶段同时计数，响应仍可使用轻量预览。
            input_output_preview=False,
            products=products,
        )
        span_query = get_query(application.build_data_sources())
        raw_spans: list[dict[str, Any]] = span_query.query_by_group_ids(
            group_field=OtlpKey.TRACE_ID,
            group_ids=[trace_id],
            fields=fields,
        )
        if not raw_spans:
            return None
        # UQ 历史存储路由可能重复返回同一 Span，在转换前统一执行线与 Token 的去重口径。
        seen: set[tuple[str, str]] = set()
        unique_spans: list[dict[str, Any]] = []
        for span in raw_spans:
            span_trace_id: Any = span.get(OtlpKey.TRACE_ID)
            span_id: Any = span.get(OtlpKey.SPAN_ID)
            if isinstance(span_trace_id, str) and span_trace_id and isinstance(span_id, str) and span_id:
                key: tuple[str, str] = (span_trace_id, span_id)
                if key in seen:
                    continue
                seen.add(key)
            unique_spans.append(span)
        raw_spans = unique_spans
        main_call = MainCall.select(raw_spans) if include_status else None
        if main_call and not include_input_output:
            ListFlowsResource._load_main_output(span_query, trace_id, raw_spans, main_call)
        token_usage = TokenUsageBuilder() if include_input_output else None
        spans = prepare_flow_spans(
            raw_spans,
            entity_set,
            include_input_output=include_input_output,
            preview=input_output_preview,
            token_usage=token_usage,
            main_call=main_call,
        )
        builder = FlowBuilder(raw_spans, spans)
        builder.has_final_answer = main_call.has_final_answer if main_call else None
        if token_usage is not None:
            builder.token_matrix = token_usage.build()
        builder.build()
        return builder

    @staticmethod
    def list_session_traces(validated_request_data: dict[str, Any], entity_set: EntitySet) -> list[dict[str, Any]]:
        bk_biz_id: int = validated_request_data["bk_biz_id"]
        app_name: str = validated_request_data["app_name"]
        group_field: str = validated_request_data["group_field"]
        application = Application.objects.get(bk_biz_id=bk_biz_id, app_name=app_name)
        span_query = get_query(application.build_data_sources())
        service_field: str = OtlpKey.get_resource_key(ResourceAttributes.SERVICE_NAME)
        # 会话可能使用产品别名；附带服务名以确定每条 Trace 的统计口径。
        records: list[dict[str, Any]] = span_query.query_group_trace_list(
            group_field=group_field,
            group_ids=[validated_request_data["group_id"]],
            possible_group_fields=resolve_query_fields(group_field),
            extra_fields=[service_field],
        )
        if not records:
            return []

        trace_products: dict[str, str] = {}
        for record in records:
            trace_id: str = record.get(OtlpKey.TRACE_ID, "")
            if trace_id and trace_id not in trace_products:
                service_name: str = LLMQuery.get_field_value(record, service_field)
                trace_products[trace_id] = resolve_product(entity_set, service_name) or LLMProduct.DEFAULT.value

        traces_by_product: dict[str, list[str]] = defaultdict(list)
        for trace_id, product in trace_products.items():
            traces_by_product[product].append(trace_id)

        items: dict[str, dict[str, Any]] = {}
        for product, trace_ids in traces_by_product.items():
            for item in ListTracesResource.iter_trace_items(
                bk_biz_id=bk_biz_id,
                app_name=app_name,
                span_query=span_query,
                entity_set=entity_set,
                trace_ids=trace_ids,
                product=product,
                cal_types=tuple(CalculationType(name) for name in TOKEN_FIELDS),
                include_input_output=validated_request_data["include_input_output"],
                input_output_preview=validated_request_data["input_output_preview"],
            ):
                items[item["trace_id"]] = {**item, "flow": []}

        return [items[trace_id] for trace_id in trace_products if trace_id in items]

    def perform_request(self, validated_request_data):
        bk_biz_id: int = validated_request_data["bk_biz_id"]
        app_name: str = validated_request_data["app_name"]
        empty_result: dict[str, Any] = {"traces": []}
        if not (0 in settings.LLM_BIZ_LIST or bk_biz_id in settings.LLM_BIZ_LIST):
            return empty_result
        entity_set = EntitySet(bk_biz_id=bk_biz_id, app_name=app_name)
        if not any(resolve_product(entity_set, service_name) for service_name in entity_set.service_names):
            return empty_result

        traces: list[dict[str, Any]] = []
        if validated_request_data["group_field"] != OtlpKey.TRACE_ID:
            traces = self.list_session_traces(validated_request_data, entity_set)
        else:
            trace_id: str = validated_request_data["group_id"]
            include_input_output: bool = validated_request_data["include_input_output"]
            input_output_preview: bool = validated_request_data["input_output_preview"]
            builder = self.build_trace_flow(
                bk_biz_id, app_name, trace_id, entity_set, include_input_output, input_output_preview
            )
            if builder is None or not builder.flow:
                return empty_result
            item: dict[str, Any] = TraceSummary.build(
                trace_id,
                builder.raw_spans,
                builder.spans,
                builder.tokens,
                has_error=any(
                    (span.get(OtlpKey.STATUS) or {}).get("code") == StatusCode.ERROR.value for span in builder.raw_spans
                ),
                has_final_answer=builder.has_final_answer,
            )
            item["flow"] = builder.flow
            if builder.token_matrix is not None:
                item["token_matrix"] = builder.token_matrix
            if input_output_preview:
                item["input"] = item["input"][:PREVIEW_LENGTH]
                item["output"] = item["output"][:PREVIEW_LENGTH]
            traces.append(item)
        if not traces:
            return empty_result
        tokens: dict[str, float] = {name: sum(trace[name] for trace in traces) for name in TOKEN_FIELDS}
        tokens["total_tokens"] = tokens["input_tokens"] + tokens["output_tokens"]
        for trace in traces:
            trace["total_tokens"] = trace["input_tokens"] + trace["output_tokens"]
        start_time: int = min(trace["start_time"] for trace in traces)
        end_time: int = max(trace["end_time"] for trace in traces)
        return {
            "group_field": validated_request_data["group_field"],
            "group_id": validated_request_data["group_id"],
            **tokens,
            "start_time": start_time,
            "end_time": end_time,
            "elapsed_time": max(0, end_time - start_time),
            "traces": traces,
        }


class TokenStatisticsResource(Resource):
    """统计 Trace 内所有 Agent Span 子树的模型 Token。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        app_name = serializers.CharField(required=True, label="应用名称")
        trace_id = serializers.CharField(required=True, label="Trace ID")

    def perform_request(self, validated_request_data):
        trace_id = validated_request_data["trace_id"]
        builder = ListFlowsResource.build_trace_flow(
            validated_request_data["bk_biz_id"],
            validated_request_data["app_name"],
            trace_id,
            include_input_output=False,
            include_status=False,
        )
        return {"trace_id": trace_id, "statistics": builder.statistics if builder else {}}


class LLMMetricRequestSerializer(serializers.Serializer):
    bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
    app_name = serializers.CharField(required=True, label="应用名称")
    service_name = serializers.CharField(required=False, allow_blank=True, default="", label="服务名称")
    start_time = serializers.IntegerField(required=True, label="开始时间")
    end_time = serializers.IntegerField(required=True, label="结束时间")
    cal_type = serializers.ChoiceField(required=True, choices=sorted(LLMMetricGroup.AGGREGATIONS), label="指标类型")
    group_by = serializers.ListField(required=False, default=list, child=serializers.CharField(), label="聚合字段")

    def validate(self, attrs):
        if attrs["start_time"] > attrs["end_time"]:
            raise serializers.ValidationError("start_time 不能大于 end_time")
        return attrs


class LLMMetricGroupMixin:
    """解析服务对应的产品，构造 LLM 指标组。"""

    @staticmethod
    def _get_group(validated_request_data: dict[str, Any], time_shift: str | None = None) -> LLMMetricGroup:
        bk_biz_id: int = validated_request_data["bk_biz_id"]
        app_name: str = validated_request_data["app_name"]
        service_name: str = validated_request_data["service_name"]
        entity_set = EntitySet(
            bk_biz_id=bk_biz_id,
            app_name=app_name,
            service_names=[service_name] if service_name else None,
        )
        # 不指定服务时取应用下任一 LLM 服务的产品，否则字段映射会错落到标准名上
        service_names: list[str] = [service_name] if service_name else entity_set.service_names
        return MetricGroupRegistry.get(
            GroupEnum.LLM.value,
            bk_biz_id,
            app_name,
            group_by=validated_request_data["group_by"],
            time_shift=time_shift,
            product=next(filter(None, (resolve_product(entity_set, name) for name in service_names)), ""),
            service_name=service_name,
        )


class TimeSeriesResource(LLMMetricGroupMixin, Resource):
    """LLM 指标时序查询。"""

    class RequestSerializer(LLMMetricRequestSerializer):
        INTERVAL_FACTOR = LLMMetricGroup.INTERVAL_FACTOR

        interval = serializers.IntegerField(required=False, min_value=1, label="聚合周期")

        def validate(self, attrs):
            attrs = super().validate(attrs)
            if not attrs.get("interval"):
                attrs["interval"] = get_auto_interval(
                    LLMMetricGroup.COLLECT_INTERVAL,
                    attrs["start_time"],
                    attrs["end_time"],
                    factor=self.INTERVAL_FACTOR,
                )
            return attrs

    def perform_request(self, validated_request_data):
        return self._get_group(validated_request_data).time_series(
            validated_request_data["cal_type"],
            validated_request_data["interval"],
            start_time=validated_request_data["start_time"],
            end_time=validated_request_data["end_time"],
        )


class CalculateByRangeResource(LLMMetricGroupMixin, MetricCalculateByRangeResource):
    """LLM 指标区间聚合，返回结构与调用分析的 CalculateByRangeResource 保持一致。"""

    class RequestSerializer(LLMMetricRequestSerializer):
        ZERO_TIME_SHIFT = "0s"

        baseline = serializers.CharField(required=False, default=ZERO_TIME_SHIFT, label="对比基准")
        time_shifts = serializers.ListField(
            required=False,
            default=list,
            child=serializers.CharField(),
            label="时间偏移",
        )
        interval = serializers.IntegerField(required=False, min_value=1, label="聚合周期")

        def validate(self, attrs):
            attrs = super().validate(attrs)
            attrs["group_by"] = list(dict.fromkeys(attrs["group_by"]))
            if attrs.get("interval") is not None and LLMQuery.TIME_BUCKET_FIELD not in attrs["group_by"]:
                attrs["group_by"].append(LLMQuery.TIME_BUCKET_FIELD)
            elif LLMQuery.TIME_BUCKET_FIELD in attrs["group_by"] and not attrs.get("interval"):
                attrs["interval"] = get_auto_interval(
                    LLMMetricGroup.COLLECT_INTERVAL,
                    attrs["start_time"],
                    attrs["end_time"],
                    factor=LLMMetricGroup.INTERVAL_FACTOR,
                )
            for time_shift in [attrs["baseline"], *attrs["time_shifts"]]:
                if not TIME_ABBREVIATION_MATCH.fullmatch(time_shift):
                    raise serializers.ValidationError(f"不支持的时间偏移：{time_shift}")
            attrs["time_shifts"] = list(dict.fromkeys([*attrs["time_shifts"], self.ZERO_TIME_SHIFT]))
            if len(attrs["time_shifts"]) > 3:
                raise serializers.ValidationError("最多支持两次时间对比")
            if attrs["baseline"] not in attrs["time_shifts"]:
                raise serializers.ValidationError("baseline 必须包含在 time_shifts 中")
            return attrs

    @classmethod
    def format_value(cls, metric_cal_type: str, value: Any) -> float:
        """计数类算子取整：基类只认调用分析的 request_total，LLM 的计数算子用的是自己的取值名。"""
        formatted: float = super().format_value(metric_cal_type, value)
        if metric_cal_type in {
            CalculationType.REQUEST_COUNT.value,
            CalculationType.MODEL_CALL_COUNT.value,
            CalculationType.OPERATION_COUNT.value,
        }:
            return int(formatted)
        return formatted

    def perform_request(self, validated_request_data):
        def _collect(_alias: str, **_kwargs):
            alias_aggregated_records_map[_alias] = self._get_group(validated_request_data, _alias).handle(
                cal_type, **_kwargs
            )

        baseline: str = validated_request_data["baseline"]
        cal_type: str = validated_request_data["cal_type"]
        group_fields: list[str] = validated_request_data["group_by"]
        interval: int | None = validated_request_data.get("interval")
        alias_aggregated_records_map: dict[str, list[dict[str, Any]]] = {
            time_shift: [] for time_shift in validated_request_data["time_shifts"]
        }
        handle_kwargs: dict[str, Any] = {
            "start_time": validated_request_data["start_time"],
            "end_time": validated_request_data["end_time"],
        }
        if interval is not None:
            handle_kwargs["interval"] = interval

        run_threads(
            [
                InheritParentThread(
                    target=_collect,
                    args=(time_shift,),
                    kwargs=handle_kwargs,
                )
                for time_shift in validated_request_data["time_shifts"]
            ]
        )

        merged_records: list[dict[str, Any]] = self._merge(cal_type, group_fields, alias_aggregated_records_map)
        aliases: list[str] = list(alias_aggregated_records_map.keys())
        # 先按基准列有值优先及数值降序（概览页 TopK 卡片直接取前 N 条，真实 0 排在缺失值 None 之前）；
        # 启用时间分桶（dimensions 含 time）时，父类 _process_sorted 会利用稳定排序二次重排为「按时间倒序、同桶内按基准值降序」
        merged_records.sort(
            key=lambda record: (record.get(baseline) is not None, record.get(baseline) or 0),
            reverse=True,
        )
        process_growth_rates(baseline, aliases, merged_records)

        return {"total": len(merged_records), "data": self._process_sorted(merged_records)}

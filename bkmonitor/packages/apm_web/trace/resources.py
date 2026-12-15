"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import abc
import copy
import logging
from collections import defaultdict
from functools import partial
from typing import Any

from django.db.models import Q
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy
from opentelemetry.semconv.resource import ResourceAttributes
from opentelemetry.trace import StatusCode
from rest_framework import serializers

from apm_web.constants import DEFAULT_DIFF_TRACE_MAX_NUM, CategoryEnum, QueryMode
from apm_web.handlers.trace_handler.base import (
    StatisticsHandler,
    StatusCodeAttributePredicate,
    TraceHandler,
)
from apm_web.handlers.trace_handler.dimension_statistics import (
    DimensionStatisticsAPIHandler,
)
from apm_web.handlers.trace_handler.query import (
    QueryHandler,
    SpanQueryTransformer,
    TraceQueryTransformer,
)
from apm_web.handlers.trace_handler.view_config import TraceFieldsHandler
from apm_web.llm.builders.detail import attach_llm_detail, get_llm_entity_set, prepare_llm_spans
from apm_web.models import Application
from apm_web.models.trace import TraceComparison
from apm_web.trace.serializers import (
    BaseTraceRequestSerializer,
    GetFieldsOptionValuesRequestSerializer,
    ListLinkRequestSerializer,
    QuerySerializer,
    SpanIdInputSerializer,
    TraceFieldStatisticsGraphRequestSerializer,
    TraceFieldStatisticsInfoRequestSerializer,
    TraceFieldsTopkRequestSerializer,
    TraceGenerateQueryStringRequestSerializer,
)
from bkmonitor.data_source.format import flatten_dict_data
from bkmonitor.data_source.utils.apm import LogicSupportOperator
from bkmonitor.iam import ActionEnum, Permission, ResourceEnum
from bkmonitor.utils.cache import CacheType, using_cache
from bkmonitor.utils.common_utils import count_md5
from bkmonitor.utils.elasticsearch.handler import QueryStringGenerator
from bkmonitor.utils.request import get_request
from constants.otel_query import OperatorEnum
from constants.apm import (
    CallSide,
    OperatorGroupRelation,
    OtlpKey,
    PreCalculateSpecificField,
    SpanStandardField,
    TraceListQueryMode,
    TraceWaterFallDisplayKey,
)
from constants.otel_query import EnabledStatisticsDimension, StatisticsProperty
from core.drf_resource import Resource, api, FaultTolerantResource
from core.drf_resource.exceptions import CustomException
from core.errors.api import BKAPIError
from core.prometheus.base import OPERATION_REGISTRY
from core.prometheus.metrics import safe_push_to_gateway
from monitor_web.statistics.v2.query import unify_query_count

from ..handlers.host_handler import HostHandler
from .diagram import get_diagrammer
from .diagram.service_topo import trace_data_to_service_topo
from .diagram.topo import trace_data_to_topo_data
from ..handlers.metric_group import GroupEnum, MetricGroupRegistry, BaseMetricGroup, CalculationType

logger = logging.getLogger(__name__)


class BaseTraceFaultTolerantResource(FaultTolerantResource, abc.ABC):
    pass


class TraceChartsResource(Resource):
    TARGET_QUERY_CONFIG_FIELDS = [
        "data_source_label",
        "data_type_label",
        "table",
        "metrics",
        "group_by",
        "where",
        "filter_dict",
        "functions",
        "time_field",
        "data_label",
    ]

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        service_name = serializers.CharField(label="服务名称", required=False)

    @classmethod
    def build_target(
        cls, q: dict[str, Any], app_name: str, alias: str, unit: str | None = None, stack: str | None = None, **kwargs
    ) -> dict[str, Any]:
        query_configs: list[dict[str, Any]] = [
            cls._build_query_config(query_config) for query_config in q["query_configs"]
        ]
        query_params: dict[str, Any] = {"expression": q["expression"], "query_configs": query_configs}
        target_data: dict[str, Any] = {
            "app_name": app_name,
            **query_params,
            "unify_query_param": copy.deepcopy(query_params),
            "fill_bar": True,
        }

        if unit:
            target_data["unit"] = unit
        if stack:
            target_data["stack"] = stack

        return {
            "data_type": "time_series",
            "api": "apm_metric.dynamicUnifyQuery",
            "datasource": "time_series",
            "alias": alias,
            "data": target_data,
            **kwargs,
        }

    @classmethod
    def _build_query_config(cls, query_config: dict[str, Any]) -> dict[str, Any]:
        return {
            "display": True,
            "interval_unit": "s",
            **{k: v for k, v in query_config.items() if k in cls.TARGET_QUERY_CONFIG_FIELDS},
        }

    def perform_request(self, validated_request_data):
        try:
            app = Application.objects.get(
                bk_biz_id=validated_request_data["bk_biz_id"], app_name=validated_request_data["app_name"]
            )
        except Application.DoesNotExist:
            raise ValueError(_lazy("应用不存在"))

        get_span_group = partial(MetricGroupRegistry.get, GroupEnum.SPAN.value, **validated_request_data)
        span_groups: dict[str, BaseMetricGroup] = {
            "default": get_span_group(),
            CallSide.CALLEE.value: get_span_group(kind=CallSide.CALLEE.value),
            CallSide.CALLER.value: get_span_group(kind=CallSide.CALLER.value),
        }

        panels: list[dict[str, Any]] = [
            {
                "title": _lazy("请求数"),
                "gridPos": {"x": 0, "y": 16, "w": 8, "h": 4},
                "options": {
                    "apm_time_series": {"metric": "request_count", "unit": "number"},
                    "time_series": {"type": "bar", "hoverAllTooltips": True},
                },
                "target_specs": [
                    {
                        "group": span_groups[call_side.value],
                        "calculation_type": CalculationType.REQUEST_TOTAL.value,
                        "alias": _lazy(call_side.label),
                        "stack": "all",
                    }
                    for call_side in [CallSide.CALLER, CallSide.CALLEE]
                ],
            },
            {
                "title": _lazy("错误数"),
                "gridPos": {"x": 8, "y": 16, "w": 8, "h": 4},
                "options": {
                    "apm_time_series": {"metric": "error_count", "unit": "number"},
                    "time_series": {"type": "bar", "hoverAllTooltips": True},
                },
                "target_specs": [
                    {
                        "group": span_groups["default"],
                        "calculation_type": CalculationType.ERROR_COUNT.value,
                        "alias": _lazy("错误数"),
                        "yAxisIndex": 0,
                        "chart_type": "bar",
                    },
                    {
                        "group": span_groups["default"],
                        "calculation_type": CalculationType.EXCEPTION_RATE.value,
                        "alias": _lazy("错误率"),
                        "unit": "percentunit",
                        "yAxisIndex": 1,
                        "chart_type": "line",
                    },
                ],
            },
            {
                "title": _lazy("耗时"),
                "gridPos": {"x": 16, "y": 16, "w": 8, "h": 4},
                "options": {
                    "apm_time_series": {"metric": "avg_duration", "unit": "μs"},
                    "time_series": {"hoverAllTooltips": True},
                },
                "target_specs": [
                    {
                        "group": span_groups["default"],
                        "calculation_type": f"{alias}_DURATION".lower(),
                        "alias": alias,
                        "unit": "ns",
                    }
                    for alias in ["AVG", "P50", "P95", "P99"]
                ],
            },
        ]

        for idx, panel in enumerate(panels, 1):
            panel.update({"id": idx, "type": "apm-timeseries-chart", "targets": []})
            for target_spec in panel.pop("target_specs", []):
                group: BaseMetricGroup = target_spec.pop("group")
                query_config: dict[str, Any] = group.query_config(target_spec.pop("calculation_type"), raw=True)
                panel["targets"].append(self.build_target(query_config, app.app_name, **target_spec))

        return panels


class TraceOptionsResource(Resource):
    many_response_data = True

    class ResponseSerializer(serializers.Serializer):
        id = serializers.CharField(label="id")
        name = serializers.CharField(label="name")
        trace_key = serializers.CharField(label="trace_key")
        metric_key = serializers.CharField(label="metric_key")

    def perform_request(self, validated_request_data):
        return [
            {
                "name": str(_lazy("服务")),
                "id": "service",
                "trace_key": OtlpKey.get_resource_key(ResourceAttributes.SERVICE_NAME),
                "metric_key": OtlpKey.get_metric_dimension_key(
                    OtlpKey.get_resource_key(ResourceAttributes.SERVICE_NAME)
                ),
            },
            {
                "name": str(_lazy("实例")),
                "id": "instance",
                "trace_key": OtlpKey.get_resource_key(OtlpKey.BK_INSTANCE_ID),
                "metric_key": OtlpKey.get_metric_dimension_key(OtlpKey.get_resource_key(OtlpKey.BK_INSTANCE_ID)),
            },
            {
                "name": str(_lazy("接口")),
                "id": "endpoint",
                "trace_key": OtlpKey.SPAN_NAME,
                "metric_key": OtlpKey.get_metric_dimension_key(OtlpKey.SPAN_NAME),
            },
            {
                "name": str(_lazy("类型")),
                "id": "kind",
                "trace_key": OtlpKey.KIND,
                "metric_key": OtlpKey.get_metric_dimension_key(OtlpKey.KIND),
            },
        ]


class ListStandardFilterFieldsResource(Resource):
    def perform_request(self, data):
        return SpanStandardField.list_standard_fields()


class ListSpanResource(Resource):
    RequestSerializer = QuerySerializer

    def perform_request(self, data):
        response = self.get_span_list_api_data(data)

        QueryHandler.handle_span_list(response["data"])
        return response

    def get_span_list_api_data(self, data):
        bk_biz_id: int = data["bk_biz_id"]
        app_name: str = data["app_name"]
        query_string = QueryHandler.process_query_string(SpanQueryTransformer(bk_biz_id, app_name), data["query"])
        params = {
            "bk_biz_id": bk_biz_id,
            "app_name": app_name,
            "start_time": data["start_time"],
            "end_time": data["end_time"],
            "offset": data["offset"],
            "limit": data["limit"],
            "filters": data["filters"],
            "exclude_field": ["bk_app_code"],
            "query_string": query_string,
            "sort": data["sort"],
        }

        try:
            response = api.apm_api.query_span_list(params)
        except BKAPIError as e:
            raise CustomException(_lazy(f"Span列表请求失败: {e.data.get('message')}"))

        self.burial_point(data["bk_biz_id"], data["app_name"])
        return response

    def burial_point(self, bk_biz_id, app_name):
        # 查询指标埋点
        try:
            unify_query_count(data_type_label="trace", bk_biz_id=bk_biz_id, app_name=app_name)
        except Exception:  # noqa
            logger.exception("failed to add trace query count")
        else:
            safe_push_to_gateway(registry=OPERATION_REGISTRY)


class ListTraceResource(Resource):
    RequestSerializer = QuerySerializer

    # error 属于预计算特有字段，但 logic 过滤可在原始表转换为 status.code = 2，不应阻断空结果回退。
    ORIGIN_COMPATIBLE_PRECALCULATE_FILTERS: set[tuple[str, str]] = {
        (PreCalculateSpecificField.ERROR, LogicSupportOperator.LOGIC)
    }

    def perform_request(self, data):
        response = self.get_trace_list_api_data(data)
        QueryHandler.handle_trace_list(response["data"])
        return response

    @classmethod
    def _transform2origin_filters(cls, filters: list[dict[str, Any]]):
        """将预计算表的 filters 转换为原始表的 filters"""
        origin_filters = []
        for f in filters:
            origin_filter: dict[str, Any] = copy.deepcopy(f)
            origin_filter["key"] = TraceQueryTransformer.to_common_field(origin_filter["key"])
            origin_filters.append(origin_filter)
        return origin_filters

    def get_trace_list_api_data(self, data):
        bk_biz_id: int = data["bk_biz_id"]
        app_name: str = data["app_name"]
        params: dict[str, Any] = {
            "bk_biz_id": bk_biz_id,
            "app_name": app_name,
            "start_time": data["start_time"],
            "end_time": data["end_time"],
            "offset": data["offset"],
            "limit": data["limit"],
            "filters": data["filters"],
            "exclude_field": ["bk_app_code", "biz_name"],
            "sort": data["sort"],
        }

        is_contain_non_standard_fields = QueryHandler.has_field_not_in_fields(
            data["query"],
            data["filters"],
            fields=SpanStandardField.standard_fields() + PreCalculateSpecificField.search_fields(),
        )

        filters_for_specific_field_check: list[dict[str, Any]] = [
            trace_filter
            for trace_filter in data["filters"]
            if (
                TraceQueryTransformer.to_common_field(trace_filter["key"]),
                trace_filter["operator"],
            )
            not in self.ORIGIN_COMPATIBLE_PRECALCULATE_FILTERS
        ]
        is_has_specific_fields = QueryHandler.has_field_not_in_fields(
            data["query"],
            filters_for_specific_field_check,
            fields=PreCalculateSpecificField.specific_fields(),
            opposite=True,
        )

        if is_contain_non_standard_fields:
            # 如果查询包含了非标准字段 -> 走原始表（预计算表无法查询非标准字段）
            qm = TraceListQueryMode.ORIGIN
            params["filters"] = self._transform2origin_filters(params["filters"])
            params["query_string"] = QueryHandler.process_query_string(
                SpanQueryTransformer(bk_biz_id, app_name), data["query"]
            )
        else:
            qm = TraceListQueryMode.PRE_CALCULATION
            params["query_string"] = QueryHandler.process_query_string(
                TraceQueryTransformer(bk_biz_id, app_name), data["query"]
            )

        params["query_mode"] = qm
        try:
            response = api.apm_api.query_trace_list(params)
            if qm == TraceListQueryMode.PRE_CALCULATION and not response["data"] and not is_has_specific_fields:
                # 如果本次为预计算查询但是无数据时 切换为原始表再次查询 同时 es_dsl 也需要切换为 Span 表的 DSL 转换器
                qm = TraceListQueryMode.ORIGIN
                params["query_mode"] = qm
                params["filters"] = self._transform2origin_filters(params["filters"])
                params["query_string"] = QueryHandler.process_query_string(
                    SpanQueryTransformer(bk_biz_id, app_name), data["query"]
                )
                response = api.apm_api.query_trace_list(params)
        except BKAPIError as e:
            raise CustomException(_lazy(f"Trace列表请求失败: {e.data.get('message')}"))

        self.burial_point(data["bk_biz_id"], data["app_name"])
        response["type"] = qm
        return response

    @classmethod
    def burial_point(cls, bk_biz_id, app_name):
        # 查询指标埋点
        try:
            unify_query_count(data_type_label="trace", bk_biz_id=bk_biz_id, app_name=app_name)
        except Exception:  # noqa
            logger.exception("failed to add trace query count")
        else:
            safe_push_to_gateway(registry=OPERATION_REGISTRY)


class TraceStatisticsResource(Resource):
    class RequestSerializer(serializers.Serializer):
        class FilterSerializer(serializers.Serializer):
            filter_types = (
                ("service", _("服务")),
                ("error", _("错误")),
                ("max_duration", _("最大耗时")),
                ("keyword", _("关键词")),
            )
            type = serializers.ChoiceField(label="过滤条件", choices=filter_types)
            value = serializers.CharField(label="过滤值", allow_null=True, allow_blank=True)

        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        trace_id = serializers.CharField(label="Trace ID")
        filter = FilterSerializer(label="过滤", required=False, allow_null=True)
        group_fields = serializers.ListField(child=serializers.CharField(), label="分组字段列表")

    def perform_request(self, validated_data):
        trace = api.apm_api.query_trace_detail(
            {
                "bk_biz_id": validated_data["bk_biz_id"],
                "app_name": validated_data["app_name"],
                "trace_id": validated_data["trace_id"],
            }
        )
        if not trace.get("trace_data"):
            raise ValueError(_lazy(f"trace_id: {validated_data['trace_id']} 不存在"))

        return StatisticsHandler.get_trace_statistics(
            trace["trace_data"], validated_data["group_fields"], validated_data.get("filter") or {}
        )


class TraceDetailResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        trace_id = serializers.CharField(label="Trace ID")
        displays = serializers.ListField(
            child=serializers.ChoiceField(
                choices=TraceWaterFallDisplayKey.choices(),
                default=TraceWaterFallDisplayKey.SOURCE_CATEGORY_OPENTELEMETRY,
            ),
            default=list,
            allow_empty=True,
            required=False,
        )
        query_trace_relation_app = serializers.BooleanField(required=False, default=False)
        enabled_time_alignment = serializers.BooleanField(required=False, default=False, label="是否开启时间对齐")
        reduce_span_details = serializers.BooleanField(
            required=False, default=False, label="超过 500 个 Span 时按需加载详情"
        )

    @staticmethod
    def _get_error_message_permissions(
        spans: list[dict[str, Any]], bk_biz_id: int, app_name: str
    ) -> dict[tuple[str, str], bool]:
        """仅查询有错误正文的跨应用实例；无明确授权时沿用原有裁剪行为。"""
        targets: dict[str, set[str]] = defaultdict(set)
        for span in spans:
            status = span.get(OtlpKey.STATUS) or {}
            if status.get("code") != StatusCode.ERROR.value or not status.get("message"):
                continue
            biz, name = TraceHandler.span_app_key(span, bk_biz_id)
            if name and (biz, name) != (str(bk_biz_id), app_name):
                targets[biz].add(name)
        if not targets:
            return {}

        request = get_request(peaceful=True)
        # 临时分享的操作豁免不能用于放开其他应用的错误正文。
        if not request or getattr(request, "token", None):
            return {}
        try:
            permission = Permission(request=request)
            query = Q()
            for biz, names in targets.items():
                query |= Q(bk_biz_id=biz, app_name__in=names)
            rows = Application.objects.filter(query, bk_tenant_id=permission.bk_tenant_id).values(
                "application_id", "bk_biz_id", "app_name"
            )
            # 与 Span 详情的 get_application_id_by_app_name 一致，按模型默认顺序取首条。
            apps: dict[tuple[str, str], dict[str, Any]] = {}
            for row in rows:
                apps.setdefault((str(row["bk_biz_id"]), row["app_name"]), row)
            if not apps:
                return {}
            action = ActionEnum.VIEW_APM_APPLICATION
            resources = [[ResourceEnum.APM_APPLICATION.create_instance_by_info(app)] for app in apps.values()]
            decisions = permission.batch_is_allowed([action], resources)
            result: dict[tuple[str, str], bool] = {}
            for key, app in apps.items():
                allowed = decisions.get(str(app["application_id"]), {}).get(action.id)
                if isinstance(allowed, bool):
                    result[key] = allowed
            return result
        except Exception:
            logger.exception("批量校验跨应用 Span 错误信息查看权限失败")
            return {}

    def perform_request(self, validated_request_data):
        data = api.apm_api.query_trace_detail(
            {
                "bk_biz_id": validated_request_data["bk_biz_id"],
                "app_name": validated_request_data["app_name"],
                "trace_id": validated_request_data["trace_id"],
                "displays": validated_request_data["displays"],
                "query_trace_relation_app": validated_request_data["query_trace_relation_app"],
            }
        )
        if not data.get("trace_data"):
            raise CustomException(_lazy(f"trace_id: {validated_request_data['trace_id']} 不存在"))
        entity_set = get_llm_entity_set(validated_request_data["bk_biz_id"], validated_request_data["app_name"])
        raw_spans: list[dict[str, Any]] = (
            prepare_llm_spans(
                validated_request_data["bk_biz_id"],
                validated_request_data["app_name"],
                data["trace_data"],
                entity_set=entity_set,
            )
            if entity_set
            else data["trace_data"]
        )
        data["trace_data"] = raw_spans
        detail_span_ids: set[str] = TraceHandler.get_deferred_span_ids(
            raw_spans,
            validated_request_data["bk_biz_id"],
            validated_request_data["app_name"],
            reduce_span_details=validated_request_data["reduce_span_details"],
        )
        handled_data = TraceHandler.handle_trace(
            validated_request_data["app_name"],
            raw_spans,
            validated_request_data["trace_id"],
            data["relation_mapping"],
            validated_request_data.get("displays"),
            validated_request_data.get("enabled_time_alignment"),
            compact_groups=validated_request_data["reduce_span_details"],
            detail_span_ids=detail_span_ids,
        )
        if not handled_data.get("original_data", []):
            raise CustomException(
                _lazy("trace_id: {} 没有有效的 trace 数据").format(validated_request_data["trace_id"])
            )

        topo_data = trace_data_to_topo_data(handled_data["original_data"])
        handled_data["topo_relation"] = topo_data["relations"]
        handled_data["topo_nodes"] = topo_data["nodes"]
        service_topo_data = trace_data_to_service_topo(handled_data["original_data"])
        handled_data.update(service_topo_data)
        handled_data.update(data.get("options"))
        TraceHandler.sanitize_span_details(
            handled_data,
            validated_request_data["bk_biz_id"],
            validated_request_data["app_name"],
            detail_span_ids=detail_span_ids,
            error_message_permissions=self._get_error_message_permissions(
                handled_data["original_data"], validated_request_data["bk_biz_id"], validated_request_data["app_name"]
            ),
        )
        if entity_set is not None:
            attach_llm_detail(
                validated_request_data["bk_biz_id"],
                validated_request_data["app_name"],
                handled_data["trace_tree"],
                handled_data["original_data"],
                compact=True,
                entity_set=entity_set,
            )
        return handled_data


class SpanDetailResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        span_id = serializers.CharField(label="Span ID")

    def perform_request(self, validated_request_data):
        span = api.apm_api.query_span_detail(**validated_request_data)
        handled_data = TraceHandler.handle_span(validated_request_data["app_name"], span)
        if handled_data:
            attach_llm_detail(
                validated_request_data["bk_biz_id"],
                validated_request_data["app_name"],
                handled_data["trace_tree"],
                [span],
            )
        return handled_data


class TraceDiagramResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        trace_id = serializers.CharField(label="Trace ID")

        diagram_type = serializers.ChoiceField(
            label="图表类型", choices=("flamegraph", "sequence", "topo", "statistics")
        )
        displays = serializers.ListField(
            child=serializers.ChoiceField(
                choices=TraceWaterFallDisplayKey.choices(),
                default=TraceWaterFallDisplayKey.SOURCE_CATEGORY_OPENTELEMETRY,
            ),
            default=list,
            allow_empty=True,
            required=False,
        )
        diff_trace_id = serializers.CharField(label="对比 TraceID", required=False, allow_null=True, allow_blank=True)
        prefer_raw = serializers.BooleanField(label="是否优先展示原始数据", required=False, default=False)
        absolute_time_sequence = serializers.BooleanField(label="是否展示绝对时间", required=False, default=False)

        filter = TraceStatisticsResource.RequestSerializer.FilterSerializer(
            label="过滤", required=False, allow_null=True
        )
        group_fields = serializers.ListField(child=serializers.CharField(), label="分组字段列表", required=False)

    def get_comparison_details(self, bk_biz_id: str, app_name: str, trace_id: str, displays: list) -> dict:
        """获取对比详情
        - 先尝试从 DB 中查询已收藏的 Trace
        - 不存在则尝试查询
        """
        starred_comparisons = TraceComparison.objects.filter(trace_id=trace_id)
        if not starred_comparisons:
            diff_trace = api.apm_api.query_trace_detail(
                {"bk_biz_id": bk_biz_id, "app_name": app_name, "trace_id": trace_id, "displays": displays}
            )
            if not diff_trace.get("trace_data"):
                raise ValueError(_lazy("trace_id: {} 不存在").format(trace_id))
            return diff_trace

        starred_comparison = starred_comparisons[0]
        return {"trace_data": starred_comparison.spans, "relation_mapping": {}}

    def perform_request(self, validated_request_data):
        original_data = api.apm_api.query_trace_detail(
            {
                "bk_biz_id": validated_request_data["bk_biz_id"],
                "app_name": validated_request_data["app_name"],
                "trace_id": validated_request_data["trace_id"],
                "displays": validated_request_data["displays"],
            }
        )
        if not original_data.get("trace_data"):
            raise ValueError(_lazy("trace_id: {} 不存在").format(validated_request_data["trace_id"]))

        # TODO: displays would be [] instead of None in GET request
        # and handle_trace will return {} if [] is passed in, which is not clearly defined.
        displays = validated_request_data.get("displays") or []
        if TraceWaterFallDisplayKey.SOURCE_CATEGORY_OPENTELEMETRY not in displays:
            displays.append(TraceWaterFallDisplayKey.SOURCE_CATEGORY_OPENTELEMETRY)

        handled_data = TraceHandler.handle_trace(
            validated_request_data["app_name"],
            original_data["trace_data"],
            validated_request_data["trace_id"],
            original_data["relation_mapping"],
            displays,
        )

        diagrammer = get_diagrammer(validated_request_data["diagram_type"], {})
        response_handled_data: dict[str, Any] = handled_data
        # 当有对比 trace_id 时，需要对比两个 trace 的差异
        if validated_request_data.get("diff_trace_id"):
            if validated_request_data.get("diff_trace_id") == validated_request_data["trace_id"]:
                raise ValueError(_lazy("对比 TraceID 不能与原始 TraceID 相同"))

            diff_trace = self.get_comparison_details(
                bk_biz_id=validated_request_data["bk_biz_id"],
                app_name=validated_request_data["app_name"],
                trace_id=validated_request_data["diff_trace_id"],
                displays=displays,
            )

            other_handled_data = TraceHandler.handle_trace(
                validated_request_data["app_name"],
                diff_trace["trace_data"],
                validated_request_data["trace_id"],
                diff_trace["relation_mapping"],
                displays,
            )

            diagram = diagrammer.diff(
                handled_data["original_data"], other_handled_data["original_data"], **validated_request_data
            )
            response_handled_data = other_handled_data
        else:
            diagram = diagrammer.draw(handled_data["original_data"])

        TraceHandler.sanitize_span_details(
            response_handled_data,
            validated_request_data["bk_biz_id"],
            validated_request_data["app_name"],
        )
        result: dict[str, Any] = {
            "diagram_data": diagram,
            "original_data": response_handled_data["original_data"],
            "trace_tree": response_handled_data["trace_tree"],
        }
        if not validated_request_data.get("diff_trace_id"):
            result["trace_info"] = response_handled_data["trace_info"]

        return result


class TraceListByIdResource(Resource):
    TRACE_INFO_URL = (
        "/?bizId={bk_biz_id}#/trace/home?app_name={app_name}&search_id=traceID&search_type=accurate&trace_id={trace_id}"
    )

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField()
        trace_ids = serializers.ListField(child=serializers.CharField(), allow_empty=True)
        start_time = serializers.IntegerField()
        end_time = serializers.IntegerField()

    def generate_url(self, bk_biz_id, app_name, trace_id):
        """生成跳转url"""
        return self.TRACE_INFO_URL.format(bk_biz_id=bk_biz_id, app_name=app_name, trace_id=trace_id)

    def perform_request(self, validated_request_data):
        if not validated_request_data["trace_ids"]:
            return []
        trace_ids_mapping = api.apm_api.query_trace_by_ids(
            trace_ids=validated_request_data["trace_ids"],
            bk_biz_id=validated_request_data["bk_biz_id"],
            start_time=validated_request_data["start_time"],
            end_time=validated_request_data["end_time"],
        )
        res = []
        for trace_id, item in trace_ids_mapping.items():
            app_name = item["app_name"]

            if item["error"]:
                status = {"type": StatusCodeAttributePredicate.STATUS_ERROR, "value": _("异常")}
            else:
                status = {"type": StatusCodeAttributePredicate.STATUS_NORMAL, "value": _("正常")}

            res.append(
                {
                    "url": self.generate_url(validated_request_data["bk_biz_id"], app_name, trace_id),
                    "category": CategoryEnum.get_label_by_key(item["root_service_category"]),
                    "status_code": status,
                    "span_id": item.pop("root_span_id"),
                    **item,
                }
            )

        return res


class TraceListByHostInstanceResource(Resource):
    TRACE_INFO_URL = (
        "/?bizId={bk_biz_id}#/trace/home?app_name={app_name}&search_id=traceID&search_type=accurate&trace_id={trace_id}"
    )

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField()
        ip = serializers.CharField()
        bk_cloud_id = serializers.IntegerField()
        start_time = serializers.IntegerField()
        end_time = serializers.IntegerField()
        offset = serializers.IntegerField(required=False, label="偏移量", default=0)
        limit = serializers.IntegerField(required=False, label="每页数量", default=10)

    def generate_url(self, bk_biz_id, app_name, trace_id):
        """生成跳转url"""
        return self.TRACE_INFO_URL.format(bk_biz_id=bk_biz_id, app_name=app_name, trace_id=trace_id)

    def perform_request(self, validated_request_data):
        traces = api.apm_api.query_trace_by_host_instance(
            bk_biz_id=validated_request_data["bk_biz_id"],
            ip=validated_request_data["ip"],
            bk_cloud_id=validated_request_data["bk_cloud_id"],
            start_time=validated_request_data["start_time"],
            end_time=validated_request_data["end_time"],
            offset=validated_request_data["offset"],
            limit=validated_request_data["limit"],
        )

        if not traces:
            return {}

        bk_biz_id = traces["app_info"]["bk_biz_id"]
        app_name = traces["app_info"]["app_name"]
        total = traces["data"]["total"]

        res = []

        for trace_id, item in traces["data"]["data"].items():
            if item["error"]:
                status = {"type": StatusCodeAttributePredicate.STATUS_ERROR, "value": _("异常")}
            else:
                status = {"type": StatusCodeAttributePredicate.STATUS_NORMAL, "value": _("正常")}
            res.append(
                {
                    "url": self.generate_url(bk_biz_id, app_name, trace_id),
                    "category": CategoryEnum.get_label_by_key(item["root_service_category"]),
                    "status_code": status,
                    "trace_id": item.pop("trace_id")[0],
                    **item,
                }
            )

        return {"total": total, "data": res}


class ListOptionValuesResource(Resource):
    """
    获取Span/Trace表头下拉框候选值
    """

    TRACE_LIST_FIELDS = {
        QueryMode.TRACE: [
            "root_service",
            "root_service_span_name",
            "root_service_status_code",
            "root_service_category",
            "root_span_name",
            "root_span_service",
        ],
        QueryMode.SPAN: [
            "span_name",
            "status.code",
            "kind",
            "resource.telemetry.sdk.version",
            "resource.service.name",
            "resource.bk.instance.id",
        ],
    }

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField()
        app_name = serializers.CharField(label="应用名称")
        start_time = serializers.IntegerField()
        end_time = serializers.IntegerField()
        mode = serializers.ChoiceField(choices=QueryMode.choices(), label="查询模式")

    @using_cache(CacheType.APM(60 * 1))
    def perform_request(self, validated_data):
        validated_data["fields"] = self.TRACE_LIST_FIELDS[validated_data["mode"]]
        return QueryHandler.get_fields_option_values(**validated_data, filters=[], query_string="", limit=500)


class GetFieldOptionValuesResource(Resource):
    """
    获取标准字段下拉框候选值
    """

    class RequestSerializer(serializers.Serializer):
        mode_choices = (
            ("span", "span表查询"),
            ("pre_calculate", "预计算表查询"),
        )

        bk_biz_id = serializers.IntegerField()
        app_name = serializers.CharField(label="应用名称")
        start_time = serializers.IntegerField()
        end_time = serializers.IntegerField()
        fields = serializers.ListField(child=serializers.CharField(), label="查询字段列表")
        # 前端没有传递该值，span 模式下走 unify-query tag values 查询，性能优于 es
        mode = serializers.ChoiceField(label="查询表", choices=mode_choices, default="span")

    @using_cache(CacheType.APM(60 * 1))
    def perform_request(self, validated_request_data):
        return QueryHandler.get_file_option_values(**validated_request_data)


class GetFieldsOptionValuesResource(Resource):
    """获取指定字段列表的候选项值"""

    RequestSerializer = GetFieldsOptionValuesRequestSerializer

    @using_cache(CacheType.APM(60 * 1))
    def perform_request(self, validated_request_data):
        option_values_dict = QueryHandler.get_fields_option_values(**validated_request_data)
        data = {}
        for field_name, option_value_list in option_values_dict.items():
            data[field_name] = [option_value_dict.get("value", "") for option_value_dict in option_value_list]

        return data


class ApplyTraceComparisonResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        trace_id = serializers.CharField(label="trace ID", max_length=32)
        name = serializers.CharField(label="参照名称", max_length=16)

    class ResponseSerializer(serializers.ModelSerializer):
        class Meta:
            model = TraceComparison
            exclude = ["spans", "is_enabled", "is_deleted"]

    def perform_request(self, validated_data):
        params = dict(bk_biz_id=validated_data["bk_biz_id"], app_name=validated_data["app_name"])
        unique_params = copy.deepcopy(params)
        unique_params["trace_id"] = validated_data["trace_id"]
        comparison = TraceComparison.objects.filter(**unique_params)
        if comparison.exists():
            if (
                TraceComparison.objects.filter(**params, name=validated_data["name"])
                .exclude(trace_id=validated_data["trace_id"])
                .exists()
            ):
                raise ValueError(_lazy("该应用下已有名称为 {} 的常用参照").format(validated_data["name"]))

            update_params = {"name": validated_data["name"]}
            return comparison.update(**update_params)

        if (
            TraceComparison.objects.filter(
                bk_biz_id=validated_data["bk_biz_id"], app_name=validated_data["app_name"]
            ).count()
            >= DEFAULT_DIFF_TRACE_MAX_NUM
        ):
            raise ValueError(_lazy("参照数量已达上限({}), 请删除后再新增").format(DEFAULT_DIFF_TRACE_MAX_NUM))

        # 判断该应用下当前参照是否存在
        params["name"] = validated_data["name"]
        if TraceComparison.objects.filter(**params).exists():
            raise ValueError(_lazy("应用({})下存在重名的参照").format(validated_data["app_name"]))
        # 获取trace详情
        trace = api.apm_api.query_trace_detail(
            {
                "bk_biz_id": validated_data["bk_biz_id"],
                "app_name": validated_data["app_name"],
                "trace_id": validated_data["trace_id"],
            }
        )
        if not trace.get("trace_data"):
            raise ValueError(_lazy("trace_id({})对应的参照不存在或已过期").format(validated_data["trace_id"]))
        # 新建trace参照
        return TraceComparison.objects.create(
            bk_biz_id=validated_data["bk_biz_id"],
            app_name=validated_data["app_name"],
            trace_id=validated_data["trace_id"],
            name=validated_data["name"],
            spans=trace.get("trace_data"),
        )


class DeleteTraceComparisonResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称", max_length=50)
        trace_id = serializers.CharField(label="trace ID", max_length=32)

    def perform_request(self, validated_data):
        params = {
            "bk_biz_id": validated_data["bk_biz_id"],
            "app_name": validated_data["app_name"],
            "trace_id": validated_data["trace_id"],
        }
        try:
            TraceComparison.objects.get(**params).delete()
            return True
        except TraceComparison.DoesNotExist:
            raise ValueError(_lazy("trace_id({})对应的参照不存在").format(validated_data["trace_id"]))


class ListTraceComparisonResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")

    class TraceComparisonSerializer(serializers.ModelSerializer):
        class Meta:
            model = TraceComparison
            exclude = ["spans", "is_enabled", "is_deleted"]

    def perform_request(self, validated_data):
        filter_params = {"bk_biz_id": validated_data["bk_biz_id"], "app_name": validated_data["app_name"]}
        comparisons = TraceComparison.objects.filter(**filter_params).order_by("-update_time")
        data = self.TraceComparisonSerializer(comparisons, many=True).data
        total = comparisons.count()
        return {"total": total, "data": data}


class ListSpanHostInstancesResource(Resource):
    """
    获取Span中包含的主机实例列表
    """

    RequestSerializer = SpanIdInputSerializer

    def perform_request(self, validated_request_data):
        return HostHandler.find_host_in_span(**validated_request_data)


class ListTraceViewConfigResource(Resource):
    """获取 trace 检索页面的视图配置"""

    RequestSerializer = BaseTraceRequestSerializer

    def perform_request(self, validated_request_data):
        fields_handler = TraceFieldsHandler(validated_request_data["bk_biz_id"], validated_request_data["app_name"])

        return {
            "trace_config": fields_handler.get_fields_by_mode(QueryMode.TRACE),
            "span_config": fields_handler.get_fields_by_mode(QueryMode.SPAN),
        }


class TraceFieldsTopKResource(BaseTraceFaultTolerantResource):
    """获取 trace 字段的 topk 数据"""

    DEFAULT_RESPONSE_DATA = []

    RequestSerializer = TraceFieldsTopkRequestSerializer

    def perform_request(self, validated_data):
        return DimensionStatisticsAPIHandler.get_api_topk_data(validated_data)

    def handle_response_data(self, validated_request_data: dict[str, Any]) -> Any:
        return [
            {"total": 0, "distinct_count": 0, "field": field, "list": []} for field in validated_request_data["fields"]
        ]


class TraceFieldStatisticsInfoResource(BaseTraceFaultTolerantResource):
    """获取 trace 字段的维度统计信息"""

    DEFAULT_RESPONSE_DATA = {
        "total_count": 0,
        "field_count": 0,
        "distinct_count": 0,
        "field_percent": 0,
        "value_analysis": {},
    }

    RequestSerializer = TraceFieldStatisticsInfoRequestSerializer

    def perform_request(self, validated_data):
        if validated_data["field"]["field_name"] in {OtlpKey.ELAPSED_TIME, PreCalculateSpecificField.TRACE_DURATION}:
            validated_data["exclude_property"] = [
                StatisticsProperty.MEDIAN.value,
                StatisticsProperty.TOTAL_COUNT.value,
                StatisticsProperty.FIELD_COUNT.value,
                StatisticsProperty.DISTINCT_COUNT.value,
            ]
        return DimensionStatisticsAPIHandler.get_api_statistics_info_data(validated_data)


class TraceFieldStatisticsGraphResource(BaseTraceFaultTolerantResource):
    """获取 trace 字段的维度统计图表"""

    EMPTY_DATA = {"series": [{"datapoints": []}]}

    DEFAULT_RESPONSE_DATA = EMPTY_DATA

    RequestSerializer = TraceFieldStatisticsGraphRequestSerializer

    def perform_request(self, validated_data):
        field_info = validated_data["field"]
        # 边界场景，数值字段最小值，最大值为 None 时，直接返回空数据
        if EnabledStatisticsDimension.from_value(field_info["field_type"]).is_numeric():
            min_value, max_value, *_ = field_info["values"][:4]
            if min_value is None or max_value is None:
                return self.EMPTY_DATA

        return DimensionStatisticsAPIHandler.get_api_statistics_graph_data(validated_data)


class ListFlattenSpanResource(BaseTraceFaultTolerantResource):
    DEFAULT_RESPONSE_DATA = {"data": []}

    RequestSerializer = QuerySerializer

    def perform_request(self, data):
        response = ListSpanResource().get_span_list_api_data(data)
        response["data"] = [flatten_dict_data(data_dict) for data_dict in response["data"]]
        return response


class ListFlattenTraceResource(BaseTraceFaultTolerantResource):
    DEFAULT_RESPONSE_DATA = {"data": []}

    RequestSerializer = QuerySerializer

    def perform_request(self, data):
        response = ListTraceResource().get_trace_list_api_data(data)
        data_list = []
        for trace_data_dict in response["data"]:
            data_list.append(flatten_dict_data(trace_data_dict))
        response["data"] = data_list
        return response


class TraceGenerateQueryStringResource(Resource):
    RequestSerializer = TraceGenerateQueryStringRequestSerializer

    def perform_request(self, data):
        generator = QueryStringGenerator(OperatorEnum.QueryStringOperatorMapping)
        for f in data["filters"]:
            generator.add_filter(
                f["key"],
                f["operator"],
                f["value"],
                f.get("options", {}).get("is_wildcard", False),
                f.get("options", {}).get("group_relation", OperatorGroupRelation.OR),
            )
        return generator.to_query_string()


class ListLinkResource(Resource):
    """
    Links 反向关联查询资源
    支持通过 TraceID 和 SpanID 过滤正向与反向关联，并统一返回 OpenTelemetry Link 列表
    """

    RequestSerializer = ListLinkRequestSerializer

    @classmethod
    def build_links(
        cls,
        reported_spans: list[dict[str, Any]],
        reverse_spans: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """
        统一处理两路查询结果，转换为同构 Link 后合并去重

        :param reported_spans: 正向查询结果，读取 Span 的 links[]，字段缺失时按空列表处理
        :param reverse_spans: 反向查询结果，Span 数据包含 trace_id 和 span_id，trace_state 可缺失
        :return: OpenTelemetry Link 列表
        """
        links_dict: dict[tuple[str, str, str, str], dict[str, Any]] = {}

        for span in reported_spans:
            for link in span.get(OtlpKey.LINKS) or []:
                cls._add_link(
                    links_dict,
                    trace_id=link.get(OtlpKey.TRACE_ID),
                    span_id=link.get(OtlpKey.SPAN_ID),
                    trace_state=link.get(OtlpKey.TRACE_STATE),
                    attributes=link.get(OtlpKey.ATTRIBUTES) or {},
                )

        for span in reverse_spans:
            cls._add_link(
                links_dict,
                trace_id=span.get(OtlpKey.TRACE_ID),
                span_id=span.get(OtlpKey.SPAN_ID),
                trace_state=span.get(OtlpKey.TRACE_STATE),
                attributes={},
            )

        return list(links_dict.values())

    @classmethod
    def _add_link(
        cls,
        links_dict: dict[tuple[str, str, str, str], dict[str, Any]],
        trace_id: Any,
        span_id: Any,
        trace_state: Any,
        attributes: dict[str, Any],
    ) -> None:
        """标准化 Link 字段并写入去重集合。"""
        normalized_trace_id = str(trace_id or "")
        normalized_span_id = str(span_id or "")
        normalized_trace_state = "" if trace_state is None else str(trace_state)
        dedup_key: tuple[str, str, str, str] = (
            normalized_trace_id,
            normalized_span_id,
            normalized_trace_state,
            count_md5(attributes),
        )
        if dedup_key in links_dict:
            return

        links_dict[dedup_key] = {
            OtlpKey.TRACE_ID: normalized_trace_id,
            OtlpKey.SPAN_ID: normalized_span_id,
            OtlpKey.TRACE_STATE: normalized_trace_state,
            OtlpKey.ATTRIBUTES: attributes,
        }

    def perform_request(self, validated_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id: int = validated_data["bk_biz_id"]
        app_name: str = validated_data["app_name"]
        trace_id: str | None = validated_data.get("trace_id")
        span_id: str | None = validated_data.get("span_id")

        reported_filters: list[dict[str, Any]] = []
        reverse_filters: list[dict[str, Any]] = []
        for value, reported_key, reverse_key in (
            (trace_id, OtlpKey.TRACE_ID, f"{OtlpKey.LINKS}.{OtlpKey.TRACE_ID}"),
            (span_id, OtlpKey.SPAN_ID, f"{OtlpKey.LINKS}.{OtlpKey.SPAN_ID}"),
        ):
            if not value:
                continue

            reported_filters.append({"key": reported_key, "operator": OperatorEnum.EQUAL["operator"], "value": [value]})
            reverse_filters.append({"key": reverse_key, "operator": OperatorEnum.EQUAL["operator"], "value": [value]})

        common_params: dict[str, Any] = {
            "bk_biz_id": bk_biz_id,
            "app_name": app_name,
            "offset": 0,
            "limit": 1000,
            # SpanQuery 缺省会排除 links，Links 查询必须显式保留 links 用于构建正向关联。
            "exclude_field": [OtlpKey.ATTRIBUTES, OtlpKey.EVENTS],
        }
        reported_params: dict[str, Any] = {**common_params, "filters": reported_filters}
        reverse_params: dict[str, Any] = {**common_params, "filters": reverse_filters}

        reported_response, reverse_response = api.apm_api.query_span_list.bulk_request(
            [reported_params, reverse_params]
        )
        reported_spans: list[dict[str, Any]] = reported_response.get("data") or []
        reverse_spans: list[dict[str, Any]] = reverse_response.get("data") or []

        return {
            OtlpKey.TRACE_ID: trace_id,
            OtlpKey.SPAN_ID: span_id,
            OtlpKey.LINKS: self.build_links(reported_spans, reverse_spans),
        }

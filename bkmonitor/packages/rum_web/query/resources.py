"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from typing import Any

from django.utils.translation import gettext_lazy as _
from rest_framework.serializers import ValidationError

from bkmonitor.data_source.utils.apm import TraceDatasourceTarget
from bkmonitor.utils.thread_backend import ThreadPool
from constants.otel_query import EnabledStatisticsDimension, StatisticsProperty
from core.drf_resource import Resource
from rum_web.handlers.builder.utils import flatten_rum_data
from rum_web.handlers.level.factory import RumLevelHandlerFactory
from rum_web.handlers.level.span import SpanLevelHandler
from rum_web.models.application import Application
from rum_web.query.serializers import (
    BaseRumSearchSerializer,
    RumFieldsOptionValuesRequestSerializer,
    RumGenerateQueryStringRequestSerializer,
    RumRecordsRequestSerializer,
    RumStatisticsRequestSerializer,
    RumViewConfigRequestSerializer,
    RumFieldsTopKRequestSerializer,
    RumFieldStatisticsInfoRequestSerializer,
    RumFieldStatisticsGraphRequestSerializer,
    RumRecordDetailRequestSerializer,
    RumTimelineRequestSerializer,
    RumTimeSeriesRequestSerializer,
)


def _get_application(bk_biz_id: int, app_name: str) -> Application:
    """获取已鉴权的 RUM 应用实例"""
    try:
        return Application.objects.get(bk_biz_id=bk_biz_id, app_name=app_name)
    except Application.DoesNotExist:
        raise ValidationError(_("RUM 应用不存在: bk_biz_id={}, app_name={}").format(bk_biz_id, app_name))


def _build_data_sources(applications: list[Application]) -> list[TraceDatasourceTarget]:
    """从授权后的应用构造数据源目标列表，并携带 retention 以支持时间窗口补齐"""
    return [
        TraceDatasourceTarget.build(
            bk_biz_id=app.bk_biz_id,
            app_name=app.app_name,
            table_id=app.span_result_table_id,
            retention=app.retention_days,
        )
        for app in applications
    ]


class RumRecordsResource(Resource):
    """POST /rum/search/list_records/ — 分页查询记录列表"""

    RequestSerializer = RumRecordsRequestSerializer

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        application = _get_application(validated_request_data["bk_biz_id"], validated_request_data["app_name"])
        handler = RumLevelHandlerFactory.create(validated_request_data["mode"], _build_data_sources([application]))
        result = {
            "list": [
                flatten_rum_data(_data)
                for _data in handler.list_records(
                    start_time=validated_request_data["start_time"],
                    end_time=validated_request_data["end_time"],
                    offset=validated_request_data["offset"],
                    limit=validated_request_data["limit"],
                    filters=validated_request_data["filters"],
                    query_string=validated_request_data["query_string"],
                    sort=validated_request_data["sort"],
                )
            ]
        }
        virtual_fields = handler.query.virtual_fields
        for record in result["list"]:
            record.update({name: virtual.format(record) for name, virtual in virtual_fields.items()})
        return result


class RumTotalResource(Resource):
    """查询当前检索范围内的记录总数。"""

    RequestSerializer = BaseRumSearchSerializer

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, int]:
        application = _get_application(validated_request_data["bk_biz_id"], validated_request_data["app_name"])
        handler = RumLevelHandlerFactory.create(validated_request_data["mode"], _build_data_sources([application]))
        return handler.total(
            start_time=validated_request_data["start_time"],
            end_time=validated_request_data["end_time"],
            filters=validated_request_data["filters"],
            query_string=validated_request_data["query_string"],
        )


class RumTimeSeriesResource(Resource):
    """查询记录数量的时间趋势。"""

    RequestSerializer = RumTimeSeriesRequestSerializer

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        application = _get_application(validated_request_data["bk_biz_id"], validated_request_data["app_name"])
        handler = RumLevelHandlerFactory.create(validated_request_data["mode"], _build_data_sources([application]))
        return handler.time_series(
            start_time=validated_request_data["start_time"],
            end_time=validated_request_data["end_time"],
            interval=validated_request_data["interval"],
            group_by=validated_request_data["group_by"],
            filters=validated_request_data["filters"],
            query_string=validated_request_data["query_string"],
        )


class RumViewConfigResource(Resource):
    """GET /rum/search/view_config/ — 获取页面视图配置

    视图配置是字段映射，与时间范围无关，时间范围交由查询层基于 retention 自动补齐，
    避免切换时间选择器时因命中索引分片变化导致页面重新加载。
    """

    RequestSerializer = RumViewConfigRequestSerializer

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        application = _get_application(validated_request_data["bk_biz_id"], validated_request_data["app_name"])
        handler = RumLevelHandlerFactory.create(validated_request_data["mode"], _build_data_sources([application]))
        return handler.view_config(
            start_time=validated_request_data.get("start_time"),
            end_time=validated_request_data.get("end_time"),
        )


class RumFieldsOptionValuesResource(Resource):
    """POST /rum/search/get_fields_option_values/ — 批量查询字段可选枚举值"""

    RequestSerializer = RumFieldsOptionValuesRequestSerializer

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, list[str]]:
        application = _get_application(validated_request_data["bk_biz_id"], validated_request_data["app_name"])
        handler = RumLevelHandlerFactory.create(validated_request_data["mode"], _build_data_sources([application]))
        return handler.get_fields_option_values(
            start_time=validated_request_data["start_time"],
            end_time=validated_request_data["end_time"],
            fields=validated_request_data["fields"],
            limit=validated_request_data["limit"],
            filters=validated_request_data["filters"],
            query_string=validated_request_data["query_string"],
        )


class RumGenerateQueryStringResource(Resource):
    """POST /rum/search/generate_query_string/ — 将过滤条件转换为查询字符串"""

    RequestSerializer = RumGenerateQueryStringRequestSerializer

    def perform_request(self, validated_request_data: dict[str, Any]) -> str:
        application = _get_application(validated_request_data["bk_biz_id"], validated_request_data["app_name"])
        handler = RumLevelHandlerFactory.create(validated_request_data["mode"], _build_data_sources([application]))
        return handler.generate_query_string(validated_request_data["filters"])


class RumFieldsTopKResource(Resource):
    """查询字段 Top-K 值"""

    RequestSerializer = RumFieldsTopKRequestSerializer

    def perform_request(self, validated_request_data: dict[str, Any]) -> list[dict[str, Any]]:
        application = _get_application(validated_request_data["bk_biz_id"], validated_request_data["app_name"])
        handler = RumLevelHandlerFactory.create(validated_request_data["mode"], _build_data_sources([application]))
        start_time, end_time = validated_request_data["start_time"], validated_request_data["end_time"]
        limit = validated_request_data["limit"]
        filters, query_string = validated_request_data["filters"], validated_request_data["query_string"]

        if len(validated_request_data["fields"]) == 1:
            return [
                handler.field_topk(
                    start_time, end_time, validated_request_data["fields"][0], limit, filters, query_string
                )
            ]

        return ThreadPool().map_ignore_exception(
            lambda field: handler.field_topk(start_time, end_time, field, limit, filters, query_string),
            validated_request_data["fields"],
        )


class RumFieldStatisticsInfoResource(Resource):
    """查询字段统计信息"""

    RequestSerializer = RumFieldStatisticsInfoRequestSerializer

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        application = _get_application(validated_request_data["bk_biz_id"], validated_request_data["app_name"])
        handler = RumLevelHandlerFactory.create(validated_request_data["mode"], _build_data_sources([application]))
        field = validated_request_data["field"]
        exclude_property: list[str] = []
        if EnabledStatisticsDimension.from_value(field["field_type"]).is_numeric() and field["field_name"] in {
            "elapsed_time",
            "duration",
            "attributes.view.loading_time",
            "attributes.resource.size",
            "attributes.resource.transfer_size",
            "attributes.resource.encoded_body_size",
        }:
            exclude_property = [
                StatisticsProperty.MEDIAN.value,
                StatisticsProperty.TOTAL_COUNT.value,
                StatisticsProperty.FIELD_COUNT.value,
                StatisticsProperty.DISTINCT_COUNT.value,
            ]
        return handler.field_statistics_info(
            start_time=validated_request_data["start_time"],
            end_time=validated_request_data["end_time"],
            field=field,
            filters=validated_request_data["filters"],
            query_string=validated_request_data["query_string"],
            extra_config={"exclude_property": exclude_property},
        )


class RumFieldStatisticsGraphResource(Resource):
    """查询字段统计图表配置"""

    RequestSerializer = RumFieldStatisticsGraphRequestSerializer

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        application = _get_application(validated_request_data["bk_biz_id"], validated_request_data["app_name"])
        handler = RumLevelHandlerFactory.create(validated_request_data["mode"], _build_data_sources([application]))
        return handler.field_statistics_graph(
            start_time=validated_request_data["start_time"],
            end_time=validated_request_data["end_time"],
            field=validated_request_data["field"],
            filters=validated_request_data["filters"],
            query_string=validated_request_data["query_string"],
        )


class RumRecordDetailResource(Resource):
    """POST /rum/search/record_detail/ — 查询单条记录详情"""

    RequestSerializer = RumRecordDetailRequestSerializer

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        application = _get_application(validated_request_data["bk_biz_id"], validated_request_data["app_name"])
        handler = RumLevelHandlerFactory.create(validated_request_data["mode"], _build_data_sources([application]))
        return handler.record_detail(record_id=validated_request_data["record_id"])


class RumStatisticsResource(Resource):
    """POST /rum/search/statistics/ — 数据统计（多时间偏移聚合）"""

    RequestSerializer = RumStatisticsRequestSerializer

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        application = _get_application(validated_request_data["bk_biz_id"], validated_request_data["app_name"])
        handler = RumLevelHandlerFactory.create(validated_request_data["mode"], _build_data_sources([application]))
        return handler.statistics(
            start_time=validated_request_data.get("start_time"),
            end_time=validated_request_data.get("end_time"),
            field=validated_request_data["field"],
            cal_type=validated_request_data["cal_type"],
            baseline=validated_request_data["baseline"],
            time_shifts=validated_request_data["time_shifts"],
            group_by=validated_request_data["group_by"],
            interval=validated_request_data.get("interval"),
            filters=validated_request_data["filters"],
            query_string=validated_request_data["query_string"],
        )


class RumTimelineResource(Resource):
    """POST /rum/search/timeline/ — 查询会话或视图时间线。"""

    RequestSerializer = RumTimelineRequestSerializer

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        application = _get_application(validated_request_data["bk_biz_id"], validated_request_data["app_name"])
        handler = SpanLevelHandler(_build_data_sources([application]))
        return handler.timeline(
            session_id=validated_request_data.get("session_id"), view_id=validated_request_data.get("view_id")
        )

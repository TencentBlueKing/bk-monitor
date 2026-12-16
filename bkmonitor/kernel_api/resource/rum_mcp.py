"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

RUM 只读查询 MCP 资源：统一参数边界、时间窗口护栏与响应体大小保护。
"""

from __future__ import annotations

import time
from typing import Any

from django.conf import settings
from django.db.models import Case, IntegerField, Q, Value, When
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from bkmonitor.utils.request import get_request_tenant_id
from kernel_api.resource.mcp_response import MCPResource
from rum_web.constants import DataStatus, RumGroupName
from rum_web.models.application import Application
from rum_web.query.resources import (
    RumFieldsTopKResource,
    RumRecordDetailResource,
    RumRecordsResource,
    RumStatisticsResource,
    RumTimelineResource,
    RumTimeSeriesResource,
    RumViewConfigResource,
)
from rum_web.query.serializers import (
    RumFieldsTopKRequestSerializer,
    RumRecordsRequestSerializer,
    RumStatisticsRequestSerializer,
    RumTimeSeriesRequestSerializer,
    RumViewConfigRequestSerializer,
)

MAX_APP_PAGE_SIZE = 100
MAX_RECORD_LIMIT = 100
DEFAULT_RECORD_LIMIT = 20
MAX_TOPK_FIELDS = 10
MAX_TOPK_LIMIT = 50
DEFAULT_TOPK_LIMIT = 10
DEFAULT_MAX_TIME_SPAN_SECONDS = 86400


def _validate_time_range(attrs: dict[str, Any], *, required: bool = True) -> dict[str, Any]:
    """校验查询时间范围合法性及最大跨度，避免宽时间窗导致响应超限。"""
    max_span = getattr(settings, "MCP_MAX_TIME_SPAN_SECONDS", DEFAULT_MAX_TIME_SPAN_SECONDS)
    start_time = attrs.get("start_time")
    end_time = attrs.get("end_time")

    if start_time is None and end_time is None:
        if required:
            raise serializers.ValidationError({"start_time": _("start_time 和 end_time 必填")})
        end_time = int(time.time())
        attrs.update(start_time=end_time - max_span, end_time=end_time)
        return attrs

    if start_time is None or end_time is None:
        raise serializers.ValidationError({"time_range": _("start_time 和 end_time 必须同时提供或同时省略")})

    if start_time <= 0:
        raise serializers.ValidationError({"start_time": _("开始时间必须大于 0")})
    if end_time <= start_time:
        raise serializers.ValidationError({"end_time": _("结束时间必须晚于开始时间")})

    if end_time - start_time > max_span:
        raise serializers.ValidationError(
            {
                "time_span": (
                    f"Query time span exceeds the limit ({max_span} seconds). "
                    "Please narrow the time range or split into smaller queries."
                )
            }
        )
    return attrs


class ListRumApplicationsResource(MCPResource):
    """分页查询业务下的 RUM 应用列表，支持关键词与状态筛选。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label=_("业务 ID"))
        keyword = serializers.CharField(label=_("查询关键词"), required=False, default="", allow_blank=True)
        is_enabled = serializers.BooleanField(label=_("是否启用"), required=False)
        data_status = serializers.ChoiceField(
            label=_("数据状态"),
            choices=(
                (DataStatus.NORMAL, DataStatus.NORMAL),
                (DataStatus.NO_DATA, DataStatus.NO_DATA),
                (DataStatus.DISABLED, DataStatus.DISABLED),
            ),
            required=False,
        )
        page = serializers.IntegerField(label=_("页码"), default=1, min_value=1)
        page_size = serializers.IntegerField(label=_("每页数量"), default=20, min_value=1, max_value=MAX_APP_PAGE_SIZE)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        scope = {"bk_biz_id": validated_request_data["bk_biz_id"]}
        if settings.ENABLE_MULTI_TENANT_MODE:
            scope["bk_tenant_id"] = get_request_tenant_id()
        queryset = Application.objects.filter(**scope)

        keyword = (validated_request_data.get("keyword") or "").strip()
        if keyword:
            queryset = queryset.filter(
                Q(app_name__icontains=keyword) | Q(app_alias__icontains=keyword) | Q(description__icontains=keyword)
            )
        if "is_enabled" in validated_request_data:
            queryset = queryset.filter(is_enabled=validated_request_data["is_enabled"])
        if "data_status" in validated_request_data:
            queryset = queryset.filter(data_status=validated_request_data["data_status"])

        queryset = queryset.annotate(
            _status_order=Case(
                When(data_status=DataStatus.NORMAL, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        ).order_by("_status_order", "app_name")

        total = queryset.count()
        page = validated_request_data["page"]
        page_size = validated_request_data["page_size"]
        offset = (page - 1) * page_size

        page_rows = queryset.values(
            "application_id",
            "bk_biz_id",
            "app_name",
            "app_alias",
            "description",
            "client_type",
            "is_enabled",
            "data_status",
            "span_result_table_id",
            "metric_result_table_id",
            "create_time",
            "update_time",
            "create_user",
            "update_user",
        )[offset : offset + page_size]

        applications = []
        for row in page_rows:
            item = dict(row)
            span_rt = item.pop("span_result_table_id", "")
            metric_rt = item.pop("metric_result_table_id", "")
            item["is_create_finished"] = bool(span_rt and metric_rt)
            applications.append(item)

        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "applications": applications,
        }


class GetRumFilterFieldsResource(MCPResource, RumViewConfigResource):
    """获取指定 RUM 应用在对应查询层级下的可过滤字段与视图配置。"""

    class RequestSerializer(RumViewConfigRequestSerializer):
        def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
            return _validate_time_range(super().validate(attrs), required=False)


class SearchRumRecordsResource(MCPResource, RumRecordsResource):
    """分页检索 RUM 记录（支持 span / view / session 三层级）。"""

    class RequestSerializer(RumRecordsRequestSerializer):
        limit = serializers.IntegerField(
            label=_("每页数量"), default=DEFAULT_RECORD_LIMIT, min_value=1, max_value=MAX_RECORD_LIMIT
        )

        def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
            return _validate_time_range(super().validate(attrs), required=True)


class GetRumRecordDetailResource(MCPResource, RumRecordDetailResource):
    """查询单条 RUM 记录详情。"""


class GetRumTimelineResource(MCPResource, RumTimelineResource):
    """按 session_id 或 view_id 查询 RUM 会话/视图时间线。"""


class GetRumTimeSeriesResource(MCPResource, RumTimeSeriesResource):
    """查询 RUM 记录数量的时间趋势。"""

    class RequestSerializer(RumTimeSeriesRequestSerializer):
        def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
            return _validate_time_range(super().validate(attrs), required=True)


class GetRumStatisticsResource(MCPResource, RumStatisticsResource):
    """执行 RUM 聚合统计与多时间偏移对比查询。"""

    class RequestSerializer(RumStatisticsRequestSerializer):
        group_name = serializers.ChoiceField(
            label=_("计算组"), choices=RumGroupName.choices(), default=RumGroupName.ORIGIN.value
        )

        def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
            return _validate_time_range(super().validate(attrs), required=False)


class GetRumFieldsTopKResource(MCPResource, RumFieldsTopKResource):
    """查询 RUM 维度字段 Top-K 分布（定位高频报错页面、接口、终端等）。"""

    class RequestSerializer(RumFieldsTopKRequestSerializer):
        fields = serializers.ListField(
            label=_("查询字段列表"),
            child=serializers.CharField(),
            min_length=1,
            max_length=MAX_TOPK_FIELDS,
        )
        limit = serializers.IntegerField(
            label=_("数量限制"), default=DEFAULT_TOPK_LIMIT, min_value=1, max_value=MAX_TOPK_LIMIT
        )

        def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
            return _validate_time_range(super().validate(attrs), required=True)

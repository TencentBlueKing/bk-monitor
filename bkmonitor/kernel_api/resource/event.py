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
import math
from typing import Any

from apm_web.event.resources import (
    EventLogsResource as APMEventLogsResource,
    EventTotalResource as APMEventTotalResource,
    EventViewConfigResource as APMEventViewConfigResource,
)
from kernel_api.resource.mcp_response import MCPResource as Resource
from packages.monitor_web.grafana.resources.event import GetDataSourceConfigResource
from packages.monitor_web.data_explorer.event.resources import (
    EventLogsResource,
    EventTotalResource,
    EventViewConfigResource,
)
from kernel_api.serializers.mixins import TimeSpanValidationPassThroughSerializer
from rest_framework import serializers

logger = logging.getLogger(__name__)


class ListEventsResource(Resource):
    """
    事件MCP--事件列表
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        data_source_label = serializers.CharField(label="数据来源")
        data_type_label = serializers.CharField(label="数据类型")
        return_dimensions = serializers.BooleanField(label="是否返回维度", default=True)

    def perform_request(self, validated_request_data):
        logger.info("ListEventsResource: try to list events,bk_biz_id->[%s]", validated_request_data["bk_biz_id"])
        return GetDataSourceConfigResource().request(validated_request_data)


class EventScopeResource(Resource):
    def validate_request_data(self, request_data):
        # MCP 鉴权先于 Resource 序列化，不能把非空 APM 参数裁成空串后切换到普通事件分支。
        # 在通用 Resource 包装序列化错误之前拒绝，保留明确的参数错误而非通用 503。
        for field in ("app_name", "service_name"):
            value = request_data.get(field)
            if isinstance(value, str) and value and not value.strip():
                raise serializers.ValidationError({field: "APM scope must not contain only whitespace."})
        return super().validate_request_data(request_data)


class GetEventViewConfigResource(EventScopeResource):
    """
    事件MCP--事件视图配置
    """

    class RequestSerializer(TimeSpanValidationPassThroughSerializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        data_source_label = serializers.ChoiceField(label="数据来源", choices=["bk_monitor", "custom"])
        data_type_label = serializers.ChoiceField(label="数据类型", choices=["log", "event"])
        table = serializers.CharField(required=True, label="表名")
        start_time = serializers.CharField(required=True, label="开始时间")
        end_time = serializers.CharField(required=True, label="结束时间")
        # APM 相关参数
        app_name = serializers.CharField(required=False, label="APM应用名称", allow_blank=True, default="")
        service_name = serializers.CharField(required=False, label="APM服务名称", allow_blank=True, default="")

    @staticmethod
    def _build_data_source_config(data: dict) -> dict:
        """构建数据源配置项"""
        config_keys = ["data_source_label", "data_type_label", "table"]
        return {key: data[key] for key in config_keys}

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        logger.info(
            "GetEventViewConfigResource: try to get event view config,bk_biz_id->[%s]",
            validated_request_data["bk_biz_id"],
        )
        data_source_config = self._build_data_source_config(validated_request_data)
        # 提取顶层参数
        top_level_keys = ["start_time", "end_time", "bk_biz_id"]
        query_params: dict[str, Any] = {
            "data_sources": [data_source_config],
            **{key: validated_request_data[key] for key in top_level_keys},
        }

        # 如果传入了 APM 参数，则调用 APM 资源类
        if validated_request_data.get("app_name") and validated_request_data.get("service_name"):
            query_params["app_name"] = validated_request_data["app_name"]
            query_params["service_name"] = validated_request_data["service_name"]
            return APMEventViewConfigResource().request(query_params)

        return EventViewConfigResource().request(query_params)


class SearchEventLogResource(EventScopeResource):
    """
    事件MCP--事件日志查询
    """

    class RequestSerializer(TimeSpanValidationPassThroughSerializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        data_source_label = serializers.ChoiceField(label="数据来源", choices=["bk_monitor", "custom"])
        data_type_label = serializers.ChoiceField(label="数据类型", choices=["log", "event"])
        table = serializers.CharField(required=True, label="表名")
        query_string = serializers.CharField(required=False, default="*", label="查询字符串")
        start_time = serializers.CharField(required=True, label="开始时间")
        end_time = serializers.CharField(required=True, label="结束时间")
        limit = serializers.IntegerField(required=False, default=100, label="限制")
        offset = serializers.IntegerField(required=False, default=0, label="偏移")
        sort = serializers.ListSerializer(
            label="排序字段", required=False, child=serializers.CharField(), default=[], allow_empty=True
        )
        # APM 相关参数
        app_name = serializers.CharField(required=False, label="APM应用名称", allow_blank=True, default="")
        service_name = serializers.CharField(required=False, label="APM服务名称", allow_blank=True, default="")

    @staticmethod
    def _build_query_config(data: dict) -> dict:
        """构建查询配置项"""
        config_keys = ["data_source_label", "data_type_label", "table", "query_string"]
        return {key: data[key] for key in config_keys}

    @classmethod
    def _query_event_total(cls, total_params: dict[str, Any], *, is_apm: bool) -> int | None:
        """在不吞掉查询异常的前提下统计同一查询窗口的真实事件总数。"""
        try:
            resource = APMEventTotalResource() if is_apm else EventTotalResource()
            validated = resource.validate_request_data(total_params)
            base_total = EventTotalResource()
            total_data = (
                base_total.handle_response_data(validated)
                if base_total.is_return_default_early(validated)
                else base_total.perform_request(validated)
            )
        except Exception as exc:
            logger.warning("SearchEventLogResource: failed to query event total: %s", type(exc).__name__)
            return None
        raw_total = total_data.get("total") if isinstance(total_data, dict) else None
        if isinstance(raw_total, bool) or not isinstance(raw_total, int | float) or not math.isfinite(raw_total):
            return None
        total = int(raw_total)
        if total < 0 or float(raw_total) != total:
            return None
        return total

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        logger.info(
            "SearchEventLogResource: try to search event log,bk_biz_id->[%s]", validated_request_data["bk_biz_id"]
        )
        query_config = self._build_query_config(validated_request_data)
        # 提取顶层参数
        top_level_keys = ["start_time", "end_time", "bk_biz_id", "limit", "offset", "sort"]
        query_params: dict[str, Any] = {
            "query_configs": [dict(query_config)],
            **{key: validated_request_data[key] for key in top_level_keys},
        }
        total_params: dict[str, Any] = {
            "query_configs": [dict(query_config)],
            "start_time": validated_request_data["start_time"],
            "end_time": validated_request_data["end_time"],
            "bk_biz_id": validated_request_data["bk_biz_id"],
        }

        # 如果传入了 APM 参数，则调用 APM 资源类
        is_apm = bool(validated_request_data.get("app_name") and validated_request_data.get("service_name"))
        if is_apm:
            for params in (query_params, total_params):
                params["app_name"] = validated_request_data["app_name"]
                params["service_name"] = validated_request_data["service_name"]
            result = APMEventLogsResource().request(query_params)
        else:
            result = EventLogsResource().request(query_params)

        if isinstance(result, dict):
            rows = result.get("list") if isinstance(result.get("list"), list) else []
            total = self._query_event_total(total_params, is_apm=is_apm)
            offset = max(0, int(validated_request_data.get("offset") or 0))
            min_expected = len(rows) + (offset if rows and not is_apm else 0)
            if total is not None and total < min_expected:
                total = None
            result = {**result, "total": total}
        return result

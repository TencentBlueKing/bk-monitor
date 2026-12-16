"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

强制用户态鉴权的 RUM 查询 MCP 入口。
"""

from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet
from kernel_api.resource import rum_mcp as _rum_mcp


class RumMCPViewSet(ResourceViewSet):
    resource_routes = [
        ResourceRoute("POST", _rum_mcp.ListRumApplicationsResource, endpoint="list_applications"),
        ResourceRoute("GET", _rum_mcp.GetRumFilterFieldsResource, endpoint="get_filter_fields"),
        ResourceRoute("POST", _rum_mcp.SearchRumRecordsResource, endpoint="search_records"),
        ResourceRoute("POST", _rum_mcp.GetRumRecordDetailResource, endpoint="get_record_detail"),
        ResourceRoute("POST", _rum_mcp.GetRumTimelineResource, endpoint="get_timeline"),
        ResourceRoute("POST", _rum_mcp.GetRumTimeSeriesResource, endpoint="get_time_series"),
        ResourceRoute("POST", _rum_mcp.GetRumStatisticsResource, endpoint="get_statistics"),
        ResourceRoute("POST", _rum_mcp.GetRumFieldsTopKResource, endpoint="get_fields_topk"),
    ]

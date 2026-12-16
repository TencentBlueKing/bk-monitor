"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

RUM 只读查询 MCP 工具、路由与原生权限测试。
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from rest_framework.exceptions import PermissionDenied

from bkmonitor.iam import ActionEnum
from kernel_api.resource import rum_mcp
from kernel_api.resource.mcp_response import MCPResource
from kernel_api.tests.test_unified_mcp import _assert_complete_bilingual_schema
from kernel_api.unified_mcp import dispatcher, permissions as mcp_permissions, registry as unified_registry
from rum_web.query import resources as rum_query_resources

BASE = Path(__file__).resolve().parents[2]


def _load_rum_mcp_viewset():
    view_path = BASE / "kernel_api" / "views" / "v4" / "rum_mcp.py"
    spec = importlib.util.spec_from_file_location("rum_mcp_view_module", view_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.RumMCPViewSet


RUM_TOOLS = {
    "list_rum_applications",
    "get_rum_filter_fields",
    "search_rum_records",
    "get_rum_record_detail",
    "get_rum_timeline",
    "get_rum_time_series",
    "get_rum_statistics",
    "get_rum_fields_topk",
}


def test_rum_mcp_registry_routes_and_bilingual_contracts():
    catalog = unified_registry.get_tool_registry()
    rum_tools = catalog.list(category="rum")
    assert {tool.name for tool in rum_tools} == RUM_TOOLS

    route_map = {
        (route.method.upper(), f"/api/v4/rum_mcp/{route.endpoint}"): route.resource_class
        for route in _load_rum_mcp_viewset().resource_routes
    }
    assert "from .rum_mcp import *" in (BASE / "kernel_api" / "views" / "v4" / "__init__.py").read_text(
        encoding="utf-8"
    )
    for tool in rum_tools:
        action = ActionEnum.VIEW_BUSINESS if tool.name == "list_rum_applications" else ActionEnum.VIEW_RUM_APPLICATION
        assert tool.iam_action == action.id
        assert re.search(r"[A-Za-z]", tool.description)
        assert re.search(r"[\u4e00-\u9fff]", tool.description)
        _assert_complete_bilingual_schema(tool.input_schema, tool.name)
        resource_cls = route_map[(tool.backend_method, tool.backend_path.rstrip("/"))]
        assert issubclass(resource_cls, MCPResource)
        assert tool.name in dispatcher.TOOL_EXECUTORS


def test_list_rum_applications_filters_orders_and_paginates(monkeypatch):
    rows = [
        {
            "application_id": 101,
            "bk_biz_id": 2,
            "app_name": "alpha-web",
            "app_alias": "Alpha Web",
            "description": "main checkout web",
            "client_type": "web",
            "is_enabled": True,
            "data_status": "normal",
            "span_result_table_id": "2_rum_alpha",
            "metric_result_table_id": "2_rum_alpha_metric",
            "create_time": "2026-01-01 00:00:00",
            "update_time": "2026-01-02 00:00:00",
            "create_user": "bob",
            "update_user": "bob",
        },
        {
            "application_id": 102,
            "bk_biz_id": 2,
            "app_name": "beta-web",
            "app_alias": "Beta Web",
            "description": "no data app",
            "client_type": "web",
            "is_enabled": True,
            "data_status": "no_data",
            "span_result_table_id": "",
            "metric_result_table_id": "",
            "create_time": "2026-01-01 00:00:00",
            "update_time": "2026-01-02 00:00:00",
            "create_user": "alice",
            "update_user": "alice",
        },
    ]

    qs = MagicMock()
    qs.filter.return_value = qs
    qs.annotate.return_value = qs
    qs.order_by.return_value = qs
    qs.count.return_value = len(rows)
    qs.values.return_value = rows
    monkeypatch.setattr(rum_mcp.Application, "objects", SimpleNamespace(filter=Mock(return_value=qs)))

    result = rum_mcp.ListRumApplicationsResource().request(
        bk_biz_id=2, keyword="web", is_enabled=True, page=1, page_size=1
    )
    qs.order_by.assert_called_once_with("_status_order", "app_name")
    assert result["total"] == 2
    assert result["page"] == 1
    assert result["page_size"] == 1
    assert len(result["applications"]) == 1
    app = result["applications"][0]
    assert app["app_name"] == "alpha-web"
    assert app["is_create_finished"] is True
    assert "span_result_table_id" not in app
    assert "metric_result_table_id" not in app


def test_search_rum_records_rejects_invalid_time_range_and_oversized_limit(settings):
    settings.MCP_MAX_TIME_SPAN_SECONDS = 3600

    with pytest.raises(Exception, match="结束时间必须晚于开始时间"):
        rum_mcp.SearchRumRecordsResource().request(bk_biz_id=2, app_name="demo", start_time=2000, end_time=1000)

    with pytest.raises(Exception, match="Query time span exceeds the limit"):
        rum_mcp.SearchRumRecordsResource().request(bk_biz_id=2, app_name="demo", start_time=1000, end_time=5000)

    with pytest.raises(Exception):
        rum_mcp.SearchRumRecordsResource().request(
            bk_biz_id=2, app_name="demo", start_time=1000, end_time=2000, limit=101
        )


def test_rum_timeline_requires_exactly_one_of_session_or_view():
    with pytest.raises(Exception, match="session_id 和 view_id 必须且只能提供一个"):
        rum_mcp.GetRumTimelineResource().request(bk_biz_id=2, app_name="demo")

    with pytest.raises(Exception, match="session_id 和 view_id 必须且只能提供一个"):
        rum_mcp.GetRumTimelineResource().request(bk_biz_id=2, app_name="demo", session_id="sess-1", view_id="view-1")


def test_rum_fields_topk_validates_fields_and_limit():
    with pytest.raises(Exception):
        rum_mcp.GetRumFieldsTopKResource().request(
            bk_biz_id=2,
            app_name="demo",
            start_time=1000,
            end_time=2000,
            fields=[f"f{i}" for i in range(11)],
        )

    with pytest.raises(Exception):
        rum_mcp.GetRumFieldsTopKResource().request(
            bk_biz_id=2,
            app_name="demo",
            start_time=1000,
            end_time=2000,
            fields=["attributes.span_type"],
            limit=51,
        )


def test_rum_resources_inherit_rum_web_execution_without_double_validation(monkeypatch, settings):
    settings.MCP_MAX_TIME_SPAN_SECONDS = 3600
    fake_app = SimpleNamespace(
        bk_biz_id=2,
        app_name="demo",
        span_result_table_id="2_rum_demo",
        retention_days=7,
    )
    handler = MagicMock()
    handler.query.virtual_fields = {}
    handler.view_config.return_value = {"fields": []}
    handler.list_records.return_value = []
    handler.record_detail.return_value = {"span_id": "s1"}
    handler.time_series.return_value = {"series": []}
    handler.statistics.return_value = {"metrics": []}
    handler.field_topk.return_value = {"field": "span_name", "list": []}

    monkeypatch.setattr(rum_query_resources, "_get_application", lambda bk_biz_id, app_name: fake_app)
    monkeypatch.setattr(rum_query_resources.RumLevelHandlerFactory, "create", lambda mode, sources: handler)
    timeline_mock = Mock(return_value={"items": []})
    monkeypatch.setattr(rum_query_resources.SpanLevelHandler, "timeline", timeline_mock)

    assert rum_mcp.GetRumFilterFieldsResource().request(bk_biz_id=2, app_name="demo", mode="span") == {"fields": []}
    assert rum_mcp.SearchRumRecordsResource().request(
        bk_biz_id=2, app_name="demo", mode="view", start_time=1000, end_time=2000
    ) == {"list": []}
    assert rum_mcp.GetRumRecordDetailResource().request(bk_biz_id=2, app_name="demo", mode="span", record_id="s1") == {
        "span_id": "s1"
    }
    assert rum_mcp.GetRumTimelineResource().request(bk_biz_id=2, app_name="demo", session_id="sess-1") == {"items": []}
    assert rum_mcp.GetRumTimeSeriesResource().request(
        bk_biz_id=2, app_name="demo", mode="span", start_time=1000, end_time=2000, interval="60"
    ) == {"series": []}
    assert handler.time_series.call_args.kwargs["group_by"] == ["attributes.span_type"]
    assert handler.time_series.call_args.kwargs["interval"] == 60
    stats_resource = rum_mcp.GetRumStatisticsResource()
    assert stats_resource.request(bk_biz_id=2, app_name="demo", mode="span", cal_type="count", field="span_id") == {
        "metrics": []
    }
    for call in (handler.statistics.call_args, handler.view_config.call_args):
        assert call.kwargs["end_time"] - call.kwargs["start_time"] == 3600
    assert stats_resource.request_serializer.validated_data["group_name"] == "origin"
    assert handler.statistics.call_args.kwargs["cal_type"] == "count"
    assert handler.statistics.call_args.kwargs["time_shifts"] == ["0s"]
    assert rum_mcp.GetRumFieldsTopKResource().request(
        bk_biz_id=2, app_name="demo", mode="span", start_time=1000, end_time=2000, fields=["span_name"]
    ) == [{"field": "span_name", "list": []}]


def test_rum_application_resource_resolver_and_cross_biz_rejection(monkeypatch, settings):
    from rum_web.models import application as rum_app_module

    settings.ENABLE_MULTI_TENANT_MODE = True
    request = SimpleNamespace(user=SimpleNamespace(tenant_id="tenant-a"))
    app = SimpleNamespace(application_id=2001, app_name="checkout-web", bk_biz_id=2)
    get = Mock(return_value=app)
    monkeypatch.setattr(rum_app_module.Application, "objects", SimpleNamespace(get=get))
    resource = mcp_permissions._rum_application_resource(2, {"app_name": "checkout-web"}, request)
    assert resource.type == "rum_application"
    assert resource.id == "2001"
    assert resource.attribute["_bk_iam_path_"] == "/space,2/"
    get.assert_called_once_with(bk_biz_id=2, app_name="checkout-web", bk_tenant_id="tenant-a")

    get.side_effect = rum_app_module.Application.DoesNotExist()
    with pytest.raises(PermissionDenied, match="RUM application does not belong"):
        mcp_permissions._rum_application_resource(3, {"app_name": "checkout-web"}, request)


def test_rum_mcp_schema_limits_prerequisites_and_field_selection_docs():
    import yaml

    catalog = unified_registry.get_tool_registry()

    filter_fields_tool = catalog.get("get_rum_filter_fields")
    assert "is_searchable=true" in filter_fields_tool.description
    assert "supported_operations[].operator" in filter_fields_tool.description
    assert "is_agg=true" in filter_fields_tool.description

    ts_tool = catalog.get("get_rum_time_series")
    assert ts_tool.prerequisites == ("list_rum_applications", "get_rum_filter_fields")
    assert "get_rum_filter_fields" in ts_tool.description
    ts_payload = ts_tool.schema_payload(catalog.catalog_version)
    assert [item["tool"] for item in ts_payload["prerequisites"]] == [
        "list_rum_applications",
        "get_rum_filter_fields",
    ]
    assert "filters" in ts_payload["prerequisites"][1]["condition"]

    expected_max_results = {
        "get_rum_filter_fields": None,
        "search_rum_records": 100,
        "get_rum_time_series": None,
        "get_rum_statistics": None,
        "get_rum_fields_topk": 50,
    }
    for tool_name, max_results in expected_max_results.items():
        tool = catalog.get(tool_name)
        assert "86400" in tool.description
        limits = tool.schema_payload(catalog.catalog_version)["limits"]
        assert limits.get("max_time_span_seconds") == 86400
        if max_results is not None:
            assert limits.get("max_results") == max_results

    unified_doc = yaml.safe_load(
        (BASE / "support-files" / "apigw" / "resources" / "internal" / "user" / "unified_mcp.yaml").read_text(
            encoding="utf-8"
        )
    )
    resource_context = unified_doc["paths"]["/mcp/lookup_permissions/"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]["properties"]["resource_context"]
    assert "native-permission" in resource_context["description"]
    assert "原生权限" in resource_context["description"]
    app_name_desc = resource_context["properties"]["app_name"]["description"]
    assert "list_rum_applications" in app_name_desc
    assert "applications[].app_name" in app_name_desc
    assert "list_apm_applications" in app_name_desc

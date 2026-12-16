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
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
import requests
from rest_framework.exceptions import PermissionDenied, ValidationError

from bkmonitor.data_source.utils.apm import TraceDatasourceTarget
from bkmonitor.iam import ActionEnum
from kernel_api.resource import rum_mcp, unified_mcp
from kernel_api.resource.mcp_response import MCPResource
from kernel_api.tests.test_unified_mcp import _assert_complete_bilingual_schema
from kernel_api.unified_mcp import dispatcher, permissions as mcp_permissions, registry as unified_registry
from rum_web.handlers.level.session import SessionLevelHandler
from rum_web.handlers.level.span import SpanLevelHandler
from rum_web.handlers.level.view import ViewLevelHandler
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
    handler.query.retention = 7
    handler.query.TIME_BUCKET_FIELD = "time"
    handler.query.get_queries.return_value = ["q"]
    handler.query._get_time_range.side_effect = lambda s, e: (s * 1000, e * 1000)
    handler.query._query_statistic_group.return_value = []
    handler.query._format_statistics_value.side_effect = lambda cal_type, value: int(value)
    handler.query.query_field_aggregated_value.return_value = 0
    handler.query.query_field_topk.return_value = []
    handler._value_transform.side_effect = lambda field, value: value
    handler.view_config.return_value = {"fields": []}
    handler.list_records.return_value = []
    handler.record_detail.return_value = {"span_id": "s1"}
    handler.time_series.return_value = {"series": []}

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
        "total": 0,
        "data": [],
    }
    assert handler.view_config.call_args.kwargs["end_time"] - handler.view_config.call_args.kwargs["start_time"] == 3600
    assert (
        stats_resource.request_serializer.validated_data["end_time"]
        - stats_resource.request_serializer.validated_data["start_time"]
        == 3600
    )
    assert stats_resource.request_serializer.validated_data["group_name"] == "origin"
    assert stats_resource.request_serializer.validated_data["time_shifts"] == ["0s"]
    assert rum_mcp.GetRumFieldsTopKResource().request(
        bk_biz_id=2, app_name="demo", mode="span", start_time=1000, end_time=2000, fields=["span_name"]
    ) == [{"field": "span_name", "distinct_count": 0, "list": []}]


def test_rum_statistics_propagates_subwindow_errors_and_rejects_retention_truncation(monkeypatch):
    now = int(time.time())
    fake_app = SimpleNamespace(
        bk_biz_id=2,
        app_name="demo",
        span_result_table_id="2_rum_demo",
        retention_days=7,
    )
    monkeypatch.setattr(rum_query_resources, "_get_application", lambda bk_biz_id, app_name: fake_app)

    def _make_handler():
        sources = [TraceDatasourceTarget.build(bk_biz_id=2, app_name="demo", table_id="2_rum_demo", retention=7)]
        return SpanLevelHandler(sources)

    monkeypatch.setattr(rum_query_resources.RumLevelHandlerFactory, "create", lambda mode, sources: _make_handler())

    # 1. Comparison window exceeding retention (7d shift on 7d retention) must fail with 400 instead of fake +100%.
    with pytest.raises(Exception, match="retention period"):
        rum_mcp.GetRumStatisticsResource().request(
            bk_biz_id=2,
            app_name="demo",
            mode="span",
            cal_type="count",
            field="span_id",
            start_time=now - 3600,
            end_time=now,
            time_shifts=["7d"],
        )

    # 2. Comparison window partially crossing retention (6d 23h shift on 2h window) must also fail with 400.
    with pytest.raises(Exception, match="retention period"):
        rum_mcp.GetRumStatisticsResource().request(
            bk_biz_id=2,
            app_name="demo",
            mode="span",
            cal_type="count",
            field="span_id",
            start_time=now - 7200,
            end_time=now,
            time_shifts=["167h"],
        )

    # 3. Future-shifted comparison window must fail with 400.
    with pytest.raises(Exception, match="beyond the current time"):
        rum_mcp.GetRumStatisticsResource().request(
            bk_biz_id=2,
            app_name="demo",
            mode="span",
            cal_type="count",
            field="span_id",
            start_time=now - 3600,
            end_time=now,
            time_shifts=["-1h"],
        )

    # 4. Sub-window query failure must propagate instead of being swallowed into fake +100% growth.
    handler = _make_handler()
    call_count = 0

    def _failing_group(queries, start_s, end_s, field, cal_type, group_by, interval):
        nonlocal call_count
        call_count += 1
        if start_s < now - 40000:
            raise requests.Timeout("comparison window timed out")
        return [{"_result_": 100}]

    monkeypatch.setattr(handler.query, "_query_statistic_group", _failing_group)
    monkeypatch.setattr(rum_query_resources.RumLevelHandlerFactory, "create", lambda mode, sources: handler)

    with pytest.raises(requests.Timeout, match="comparison window timed out"):
        rum_mcp.GetRumStatisticsResource().request(
            bk_biz_id=2,
            app_name="demo",
            mode="span",
            cal_type="count",
            field="span_id",
            start_time=now - 3600,
            end_time=now,
            time_shifts=["1d"],
        )
    assert call_count == 2

    # 5. Valid comparison within retention computes exact growth rate and proportions.
    def _ok_group(queries, start_s, end_s, field, cal_type, group_by, interval):
        return [{"_result_": 120}] if start_s >= now - 40000 else [{"_result_": 100}]

    monkeypatch.setattr(handler.query, "_query_statistic_group", _ok_group)
    result = rum_mcp.GetRumStatisticsResource().request(
        bk_biz_id=2,
        app_name="demo",
        mode="span",
        cal_type="count",
        field="span_id",
        start_time=now - 3600,
        end_time=now,
        time_shifts=["1d"],
    )
    assert result["total"] == 1
    assert result["data"][0]["0s"] == 120
    assert result["data"][0]["1d"] == 100
    assert result["data"][0]["growth_rates"]["1d"] == 20


def test_rum_fields_topk_propagates_subquery_and_multifield_errors(monkeypatch):
    fake_app = SimpleNamespace(
        bk_biz_id=2,
        app_name="demo",
        span_result_table_id="2_rum_demo",
        retention_days=7,
    )
    sources = [TraceDatasourceTarget.build(bk_biz_id=2, app_name="demo", table_id="2_rum_demo", retention=7)]
    handler = SpanLevelHandler(sources)

    monkeypatch.setattr(rum_query_resources, "_get_application", lambda bk_biz_id, app_name: fake_app)
    monkeypatch.setattr(rum_query_resources.RumLevelHandlerFactory, "create", lambda mode, ds: handler)

    # 1. Total count timeout must NOT return fake 0% proportions.
    def _agg_total_timeout(start_time, end_time, field, method, filters, query_string):
        if method == "count":
            raise requests.Timeout("total count timeout")
        return 3

    monkeypatch.setattr(handler.query, "query_field_aggregated_value", _agg_total_timeout)
    monkeypatch.setattr(
        handler.query,
        "query_field_topk",
        lambda *args, **kwargs: [{"span_name": "click", "_result_": 50}],
    )

    with pytest.raises(requests.Timeout, match="total count timeout"):
        rum_mcp.GetRumFieldsTopKResource().request(
            bk_biz_id=2,
            app_name="demo",
            mode="span",
            start_time=1000,
            end_time=2000,
            fields=["span_name"],
        )

    # 2. Multi-field query must NOT silently drop failing fields.
    def _agg_fail_second(start_time, end_time, field, method, filters, query_string):
        if field == "bad_field":
            raise RuntimeError("bad_field aggregation failed")
        return 100 if method == "count" else 2

    def _topk_ok(start_time, end_time, field, limit, filters, query_string):
        return [{field: "val1", "_result_": 60}, {field: "val2", "_result_": 40}]

    monkeypatch.setattr(handler.query, "query_field_aggregated_value", _agg_fail_second)
    monkeypatch.setattr(handler.query, "query_field_topk", _topk_ok)

    with pytest.raises(RuntimeError, match="bad_field aggregation failed"):
        rum_mcp.GetRumFieldsTopKResource().request(
            bk_biz_id=2,
            app_name="demo",
            mode="span",
            start_time=1000,
            end_time=2000,
            fields=["span_name", "bad_field"],
        )

    # 3. Healthy multi-field query preserves order and calculates accurate proportions.
    result = rum_mcp.GetRumFieldsTopKResource().request(
        bk_biz_id=2,
        app_name="demo",
        mode="span",
        start_time=1000,
        end_time=2000,
        fields=["span_name", "attributes.span_type"],
    )
    assert [item["field"] for item in result] == ["span_name", "attributes.span_type"]
    assert result[0]["distinct_count"] == 2
    assert result[0]["list"][0] == {"value": "val1", "count": 60, "proportions": 60}


def test_rum_exact_id_search_and_summary_enrichment_preserve_time_window(monkeypatch):
    now = int(time.time())
    start_time, end_time = now - 3600, now
    fake_app = SimpleNamespace(
        bk_biz_id=2,
        app_name="demo",
        span_result_table_id="2_rum_demo",
        retention_days=7,
    )
    monkeypatch.setattr(rum_query_resources, "_get_application", lambda bk_biz_id, app_name: fake_app)

    # 1. Span exact ID filter & bare ID query_string keep [start_time, end_time].
    span_sources = [TraceDatasourceTarget.build(bk_biz_id=2, app_name="demo", table_id="2_rum_demo", retention=7)]
    span_handler = SpanLevelHandler(span_sources)
    captured_span_ranges: list[tuple[int | None, int | None]] = []

    def _fake_span_list(queries, s, e, offset=0, limit=20):
        captured_span_ranges.append((s, e))
        return []

    monkeypatch.setattr(span_handler.query, "_query_list", _fake_span_list)
    monkeypatch.setattr(rum_query_resources.RumLevelHandlerFactory, "create", lambda mode, ds: span_handler)

    rum_mcp.SearchRumRecordsResource().request(
        bk_biz_id=2,
        app_name="demo",
        mode="span",
        start_time=start_time,
        end_time=end_time,
        filters=[{"key": "span_id", "operator": "equal", "value": ["0123456789abcdef"]}],
    )
    rum_mcp.SearchRumRecordsResource().request(
        bk_biz_id=2,
        app_name="demo",
        mode="span",
        start_time=start_time,
        end_time=end_time,
        query_string="0123456789abcdef",
    )
    assert captured_span_ranges == [(start_time, end_time), (start_time, end_time)]

    # 2. Time series exact ID filter also keeps [start_time, end_time].
    captured_ts_config: list[dict] = []
    monkeypatch.setattr(span_handler, "_query_graph", lambda cfg: captured_ts_config.append(cfg) or {"series": []})
    rum_mcp.GetRumTimeSeriesResource().request(
        bk_biz_id=2,
        app_name="demo",
        mode="span",
        start_time=start_time,
        end_time=end_time,
        filters=[{"key": "span_id", "operator": "equal", "value": ["0123456789abcdef"]}],
    )
    assert captured_ts_config[0]["start_time"] == start_time * 1000
    assert captured_ts_config[0]["end_time"] == end_time * 1000

    # 3. View & Session fallback list + query_summaries pin ALL summary tasks to [start_time, end_time].
    for mode, handler_cls, id_field, sample_id in (
        ("view", ViewLevelHandler, "attributes.view.id", "view-123-abc"),
        ("session", SessionLevelHandler, "attributes.session.id", "session-123-abc"),
    ):
        sources = [TraceDatasourceTarget.build(bk_biz_id=2, app_name="demo", table_id="2_rum_demo", retention=7)]
        handler = handler_cls(sources)
        summary_ranges: list[tuple[int, int]] = []
        list_ranges: list[tuple[int | None, int | None]] = []

        def _fake_span_group_list(queries, s, e, group_field, offset=0, limit=20):
            list_ranges.append((s, e))
            return [{id_field: sample_id, "start_time": start_time * 1000, "end_time": end_time * 1000}]

        def _fake_stat_group(queries, s, e, field, method, group_by, interval):
            summary_ranges.append((s, e))
            return []

        def _fake_summary_list(queries, s, e, offset=0, limit=20):
            eff_s, eff_e = handler.query._get_time_range(s, e)
            summary_ranges.append((eff_s // 1000, eff_e // 1000))
            return []

        monkeypatch.setattr(handler.query.span_query, "_query_group_list", _fake_span_group_list)
        monkeypatch.setattr(handler.query, "_query_statistic_group", _fake_stat_group)
        monkeypatch.setattr(handler.query, "_query_list", _fake_summary_list)
        monkeypatch.setattr(rum_query_resources.RumLevelHandlerFactory, "create", lambda m, ds, _h=handler: _h)

        rum_mcp.SearchRumRecordsResource().request(
            bk_biz_id=2,
            app_name="demo",
            mode=mode,
            start_time=start_time,
            end_time=end_time,
            filters=[{"key": id_field, "operator": "equal", "value": [sample_id]}],
        )
        assert list_ranges == [(start_time, end_time)]
        assert summary_ranges
        assert all(rng == (start_time, end_time) for rng in summary_ranges)


def test_rum_statistics_limits_virtual_dimension_time_buckets(monkeypatch):
    now = int(time.time())

    # 24h at 1s interval with virtual.browser -> 86,400 buckets -> rejected with 400.
    with pytest.raises(Exception, match="exceeding the limit"):
        rum_mcp.GetRumStatisticsResource().request(
            bk_biz_id=2,
            app_name="demo",
            mode="span",
            cal_type="count",
            field="span_id",
            start_time=now - 86400,
            end_time=now,
            group_by=["time", "virtual.browser"],
            interval=1,
        )

    # Virtual target field + time with small interval -> rejected with 400.
    with pytest.raises(Exception, match="exceeding the limit"):
        rum_mcp.GetRumStatisticsResource().request(
            bk_biz_id=2,
            app_name="demo",
            mode="span",
            cal_type="count",
            field="virtual.browser",
            start_time=now - 3600,
            end_time=now,
            group_by=["time"],
            interval=10,
        )

    # Multi-shift total bucket count exceeding 120 -> rejected with 400 (61 * 3 = 183 > 120).
    with pytest.raises(Exception, match="exceeding the limit"):
        rum_mcp.GetRumStatisticsResource().request(
            bk_biz_id=2,
            app_name="demo",
            mode="span",
            cal_type="count",
            field="span_id",
            start_time=now - 3600,
            end_time=now,
            group_by=["time", "virtual.browser"],
            interval=60,
            time_shifts=["1d", "2d"],
        )

    # Reasonable interval (e.g. 3600s over 24h -> 24-25 buckets) passes validation.
    serializer = rum_mcp.GetRumStatisticsResource.RequestSerializer(
        data={
            "bk_biz_id": 2,
            "app_name": "demo",
            "mode": "span",
            "cal_type": "count",
            "field": "span_id",
            "start_time": now - 86400,
            "end_time": now,
            "group_by": ["time", "virtual.browser"],
            "interval": 3600,
        }
    )
    assert serializer.is_valid(), serializer.errors

    # Non-virtual dimension with interval=1 is not blocked by the virtual bucket limit.
    non_virtual = rum_mcp.GetRumStatisticsResource.RequestSerializer(
        data={
            "bk_biz_id": 2,
            "app_name": "demo",
            "mode": "span",
            "cal_type": "count",
            "field": "span_id",
            "start_time": now - 3600,
            "end_time": now,
            "group_by": ["time", "attributes.span_type"],
            "interval": 1,
        }
    )
    assert non_virtual.is_valid(), non_virtual.errors


def test_rum_mcp_filter_validation_rejects_empty_values_invalid_operators_and_bad_between():
    base_payloads = [
        (
            rum_mcp.SearchRumRecordsResource.RequestSerializer,
            {"bk_biz_id": 2, "app_name": "demo", "start_time": 1000, "end_time": 2000},
        ),
        (
            rum_mcp.GetRumTimeSeriesResource.RequestSerializer,
            {"bk_biz_id": 2, "app_name": "demo", "start_time": 1000, "end_time": 2000},
        ),
        (
            rum_mcp.GetRumStatisticsResource.RequestSerializer,
            {
                "bk_biz_id": 2,
                "app_name": "demo",
                "start_time": 1000,
                "end_time": 2000,
                "cal_type": "count",
                "field": "span_id",
            },
        ),
        (
            rum_mcp.GetRumFieldsTopKResource.RequestSerializer,
            {
                "bk_biz_id": 2,
                "app_name": "demo",
                "start_time": 1000,
                "end_time": 2000,
                "fields": ["span_name"],
            },
        ),
    ]

    for serializer_cls, base in base_payloads:
        # Empty value for non-existence operator -> 400
        s_empty = serializer_cls(data={**base, "filters": [{"key": "span_name", "operator": "equal", "value": []}]})
        assert not s_empty.is_valid()
        with pytest.raises(ValidationError):
            s_empty.is_valid(raise_exception=True)

        # Invalid operator (including 'logic' / 'contains' / 'not_exists') -> 400
        for bad_op in ("contains", "not_exists", "logic"):
            s_bad_op = serializer_cls(
                data={**base, "filters": [{"key": "span_name", "operator": bad_op, "value": ["x"]}]}
            )
            assert not s_bad_op.is_valid()

        # between with != 2 values -> 400
        for bad_values in ([], ["1"], ["1", "2", "3"]):
            s_bad_between = serializer_cls(
                data={**base, "filters": [{"key": "elapsed_time", "operator": "between", "value": bad_values}]}
            )
            assert not s_bad_between.is_valid()

        # Valid between, exists (empty or [""]), not exists -> passes
        s_ok = serializer_cls(
            data={
                **base,
                "filters": [
                    {"key": "elapsed_time", "operator": "between", "value": ["1", "100"]},
                    {"key": "attributes.error.message", "operator": "exists", "value": []},
                    {"key": "attributes.user.id", "operator": "not exists", "value": [""]},
                ],
            }
        )
        assert s_ok.is_valid(), s_ok.errors


def test_native_only_denied_lookup_permissions_next_step_excludes_legacy_mcp(monkeypatch):
    monkeypatch.setattr(unified_mcp, "get_request", lambda: SimpleNamespace())
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: SimpleNamespace())

    denied_native_only = {
        "system_id": "bk_monitorv3",
        "action_id": "view_rum_application_v2",
        "resource_type": "rum_application",
        "resource_arg": "app_name",
        "mode": "native_only",
        "tool_name": "search_rum_records",
        "resource": {"bk_biz_id": "2"},
        "native_authorized": False,
        "legacy_authorized": None,
        "authorization_source": "none",
        "state": "missing",
        "authorized": False,
        "matched_action_id": "",
    }
    monkeypatch.setattr(unified_mcp, "permission_state", lambda *args, **kwargs: dict(denied_native_only))

    result = unified_mcp.LookupPermissionsResource().request(
        bk_biz_id=2,
        tool_name="search_rum_records",
        resource_context={"app_name": "demo"},
    )
    assert result["authorized"] is False
    assert result["next_step"] == "申请 SaaS 原生权限后重试"
    assert "MCP 独立权限" not in result["next_step"]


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


def test_rum_mcp_schema_limits_prerequisites_and_field_selection_docs(settings):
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

    # Batch-merge non-additivity warnings for TopK, distinct, and cp50.
    stats_tool = catalog.get("get_rum_statistics")
    assert "distinct" in stats_tool.description and "cp50" in stats_tool.description
    assert "不能直接合并" in stats_tool.description
    topk_tool = catalog.get("get_rum_fields_topk")
    assert "Top-K" in topk_tool.description and "distinct_count" in topk_tool.description
    assert "不能直接拼接" in topk_tool.description

    # Filter operator enum is exposed in input_schema.
    search_tool = catalog.get("search_rum_records")
    operator_schema = search_tool.input_schema["properties"]["filters"]["items"]["properties"]["operator"]
    assert set(operator_schema["enum"]) == set(rum_mcp.SUPPORTED_FILTER_OPERATORS)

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
        assert limits.get("max_time_span_seconds") == settings.MCP_MAX_TIME_SPAN_SECONDS
        if max_results is not None:
            assert limits.get("max_results") == max_results

    # Unified limits dynamically track settings.MCP_MAX_TIME_SPAN_SECONDS.
    settings.MCP_MAX_TIME_SPAN_SECONDS = 3600
    assert (
        catalog.get("search_rum_records").schema_payload(catalog.catalog_version)["limits"]["max_time_span_seconds"]
        == 3600
    )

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

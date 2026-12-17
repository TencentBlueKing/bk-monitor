"""Native MCP MVP checks, runnable without project settings or external services.

PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=bkmonitor bkmonitor/.venv/bin/python -m pytest \
  -c /dev/null -p no:cacheprovider bkmonitor/kernel_api/tests/test_native_mcp_permissions.py

Native permission/registry modules run normally. Heavy HTTP facade methods are
executed from their unchanged AST with mocked adapters; not an end-to-end server test.
"""

from __future__ import annotations

import ast
import json
import logging
import re
import secrets
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import Mock

import django
import pytest
import yaml
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.cache.backends.locmem import LocMemCache
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.test import RequestFactory
from jsonschema import Draft7Validator
from iam import Action, Request, Resource, Subject
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError

BASE = Path(__file__).resolve().parents[2]
if not settings.configured:
    settings.configure(SECRET_KEY="offline", INSTALLED_APPS=[], DATABASES={}, USE_I18N=False, BASE_DIR=str(BASE))
    django.setup()

from bkmonitor.utils import tenant
from kernel_api.mcp_read_routes import APPLICATION_READ_BACKENDS, MCP_READ_PREFIX, is_application_read_route
from kernel_api.metric_collector_errors import CONFIGMAP_WRITE_ERRORS
from kernel_api.unified_mcp import permissions as auth, registry


def source_method(path, name, **namespace):
    node = ast.parse((BASE / path).read_text())
    for part in name.split("."):
        node = next(child for child in node.body if getattr(child, "name", None) == part)
    node.decorator_list = []
    tree = ast.Module(
        body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), node],
        type_ignores=[],
    )
    exec(compile(ast.fix_missing_locations(tree), str(BASE / path), "exec"), namespace)
    return namespace[node.name]


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for key, value in {
        "BASE_DIR": str(BASE),
        "MCP_NATIVE_PERMISSION_TOOLS": list(registry.NATIVE_PERMISSIONS),
        "MCP_LOG_IAM_PROFILE": {"mode": "v3-current", "gateway_url": "https://iam.invalid/"},
        "ENABLE_MULTI_TENANT_MODE": False,
        "ROLE": "api",
        "BK_IAM_SYSTEM_ID": "bk_monitorv3",
        "SAAS_APP_CODE": "monitor-saas",
        "SAAS_SECRET_KEY": "offline",
        "MCP_PERMISSION_EXEMPT_TOOLS": ["list_spaces"],
    }.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    monkeypatch.setattr(socket.socket, "connect", Mock(side_effect=AssertionError("network forbidden")))
    monkeypatch.setattr(socket, "getaddrinfo", Mock(side_effect=AssertionError("DNS forbidden")))
    registry._cached_tool_registry.cache_clear()
    registry._cached_route_registry.cache_clear()
    yield
    registry._cached_tool_registry.cache_clear()
    registry._cached_route_registry.cache_clear()


@pytest.fixture
def request_factory():
    def build(path="/api/v4/unified_mcp/execute_tool/", body=None, method="POST"):
        factory = RequestFactory()
        if method == "GET":
            request = factory.get(path, body or {})
        elif method == "HEAD":
            request = factory.head(path, body or {})
        else:
            request = factory.generic(method, path, json.dumps(body or {}), content_type="application/json")
        request.META["HTTP_X_BKAPI_MCP_SERVER_NAME"] = "bk-monitor-prod-unified"
        request.user = NS(username="alice", tenant_id="system", is_authenticated=True)
        request.jwt = NS(is_valid=True, user={"username": "alice", "verified": True})
        request.skip_check = True
        request.unified_mcp_permission_checked = True
        return request

    return build


@pytest.fixture
def io(monkeypatch):
    iam = Mock()
    iam.is_allowed.return_value = True
    iam.get_apply_url.return_value = (True, "", "https://iam.invalid/log-apply")
    catalog = Mock(
        return_value=[
            {
                "index_set_id": 123,
                "index_set_name": "synthetic",
                "bk_biz_id": 2,
                "space_uid": "bkcc__2",
                "is_platform_index": False,
                "is_group": False,
            }
        ]
    )
    monitor = Mock()
    # Permission.is_allowed_by_biz masks some SDK errors as False; the new path must not call it.
    monitor.is_allowed_by_biz.return_value = False
    monitor.filter_space_list_by_action.return_value = [{"bk_biz_id": 2}]
    monitor.iam_client.is_allowed.side_effect = lambda query: not query.action.id.startswith("using_")
    monitor.iam_client.get_apply_url.return_value = (True, "", "https://iam.invalid/monitor-apply")
    monitor.make_request.side_effect = lambda action, resources: Request(
        "bk_monitorv3", Subject("user", "alice"), Action(action), resources, None
    )
    monitor.get_apply_url.return_value = "https://iam.invalid/monitor-apply"
    monkeypatch.setattr(
        auth, "_business_resource", lambda biz: Resource("bk_monitorv3", "space", str(biz), {"name": str(biz)})
    )
    real_target_scope = auth._validate_alert_target
    target_scope = Mock()
    monkeypatch.setattr(auth, "_validate_alert_target", target_scope)
    monkeypatch.setattr(auth, "_log_iam", lambda user: iam)
    monkeypatch.setattr(auth, "log_index_sets", catalog)
    monkeypatch.setattr(auth, "_monitor_permission", lambda user: monitor)
    # 这里只替换外部角色查询，V4 用户授权组合由 test_user_as_code 覆盖。
    monkeypatch.setattr(
        auth,
        "_can_import_dashboards",
        lambda user, biz: monitor.iam_client.is_allowed(
            monitor.make_request("manage_dashboard_v2", [auth._business_resource(biz)])
        ),
    )
    dispatcher = ModuleType("kernel_api.unified_mcp.dispatcher")
    dispatcher.dispatch_tool = Mock(return_value={"ok": True})
    monkeypatch.setitem(sys.modules, dispatcher.__name__, dispatcher)
    return NS(
        iam=iam,
        catalog=catalog,
        monitor=monitor,
        dispatch=dispatcher.dispatch_tool,
        target_scope=target_scope,
        real_target_scope=real_target_scope,
    )


@pytest.fixture
def native_http(monkeypatch, request_factory):
    for module_name, class_name in [
        ("bkmonitor.views.renderers", "MonitorJSONRenderer"),
        ("kernel_api.adapters", "ApiRenderer"),
    ]:
        module = ModuleType(module_name)
        setattr(module, class_name, lambda: NS(render=lambda data, **kwargs: json.dumps(data).encode()))
        monkeypatch.setitem(sys.modules, module_name, module)
    handle = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware._handle_native_mcp",
        log_mcp_event=auth.log_mcp_event,
        logging=logging,
        HttpResponse=HttpResponse,
        JsonResponse=JsonResponse,
    )

    def call(tool, args, unified):
        request = (
            request_factory(body={"tool_name": tool.name, "tool_args": args})
            if unified
            else request_factory(tool.backend_path, args, tool.backend_method)
        )
        if not unified and request.method == "GET":
            args = tool.standalone_query_args(request.GET)
        return handle(NS(_report_mcp_metric=Mock()), request, tool, args, unified=unified), request

    return call


def log_args(**extra):
    return {"bk_biz_id": "2", "index_set_id": 123, "start_time": "1", "end_time": "2", **extra}


@pytest.fixture
def validated_log_resource(monkeypatch, io):
    """Run the original Resource validation and MCP adapter without services."""
    from django.db import models

    from core.errors import Error
    from kernel_api.serializers.mixins import TimeSpanValidationPassThroughSerializer

    monkeypatch.setattr(settings, "MCP_MAX_TIME_SPAN_SECONDS", 86400, raising=False)
    custom_exception = source_method(
        "core/drf_resource/exceptions.py", "CustomException", Error=Error, _lazy=lambda text: text
    )

    class Resource:
        many_request_data = False
        validate_request_data = source_method(
            "core/drf_resource/base.py",
            "Resource.validate_request_data",
            models=models,
            logger=logging.getLogger(__name__),
            CustomException=custom_exception,
            format_serializer_errors=lambda serializer: serializer.errors,
            _=lambda text: text,
        )

        def get_resource_name(self):
            return type(self).__name__

        def request(self, **args):
            return self.perform_request(self.validate_request_data(args))

    is_mcp = Mock(return_value=True)
    mcp_resource = source_method(
        "kernel_api/resource/mcp_response.py",
        "MCPResource",
        Resource=Resource,
        is_mcp_request=is_mcp,
        ValidationError=ValidationError,
        models=models,
    )
    log_resource = source_method(
        "kernel_api/resource/log_search.py",
        "SearchLogResource",
        Resource=mcp_resource,
        TimeSpanValidationPassThroughSerializer=TimeSpanValidationPassThroughSerializer,
        serializers=serializers,
        SceneRouteConditionSerializer=source_method(
            "kernel_api/resource/log_search.py", "SceneRouteConditionSerializer", serializers=serializers
        ),
    )
    query = Mock(return_value={"list": [], "total": 0})
    monkeypatch.setattr(log_resource, "perform_request", query)
    io.dispatch.side_effect = lambda _name, args: log_resource().request(**args)
    return NS(
        resource=log_resource,
        base=Resource,
        query=query,
        is_mcp=is_mcp,
        custom_exception=custom_exception,
    )


@pytest.mark.parametrize("unified", [False, True])
@pytest.mark.parametrize(
    "start_time,end_time",
    [
        ("1800000000", "1800086401"),
        ("1800000000000", "1800086401000"),
        ("1800000000000000000", "1800086401000000000"),
        ("invalid-timestamp", "1800086401"),
    ],
)
def test_log_serializer_errors_return_400_with_details(
    native_http, validated_log_resource, unified, start_time, end_time, caplog
):
    response, _ = native_http(
        registry.get_tool_registry().get("search_logs"), log_args(start_time=start_time, end_time=end_time), unified
    )
    body = json.loads(response.content)
    assert response.status_code == body["code"] == 400
    assert body["result"] is False
    detail = body["data"]["time_span"]
    if start_time == "invalid-timestamp":
        assert "must be valid integers" in str(detail)
    else:
        assert "split into batch queries" in str(detail) and "86400 seconds" in str(detail)
    assert body["message"].startswith("MCP request validation failed: time_span: ")
    assert str(detail[0]) in body["message"]
    validated_log_resource.query.assert_not_called()
    fields = next(r for r in audit_records(caplog) if r["phase"] == "execution")
    assert fields["decision"] == "aborted" and fields["error_type"] == "ValidationError"


@pytest.mark.parametrize("unified", [False, True])
def test_log_query_at_time_limit_still_succeeds(native_http, validated_log_resource, unified):
    response, _ = native_http(
        registry.get_tool_registry().get("search_logs"),
        log_args(start_time="1800000000", end_time="1800086400"),
        unified,
    )
    assert response.status_code == 200
    validated_log_resource.query.assert_called_once()


def test_mcp_preserves_all_serializer_field_errors(validated_log_resource):
    with pytest.raises(ValidationError) as error:
        validated_log_resource.resource().validate_request_data({"bk_biz_id": "invalid-business"})
    assert set(error.value.detail) == {"bk_biz_id", "start_time", "end_time"}


def test_non_mcp_keeps_original_resource_validation_exception(validated_log_resource):
    validated_log_resource.is_mcp.return_value = False
    with pytest.raises(validated_log_resource.custom_exception):
        validated_log_resource.resource().validate_request_data(log_args(end_time="86402"))


def test_mcp_does_not_reclassify_unrelated_custom_errors(validated_log_resource, monkeypatch):
    error = validated_log_resource.custom_exception("private-execution-detail")

    class Serializer(validated_log_resource.resource.RequestSerializer):
        def validate(self, attrs):
            raise error

    monkeypatch.setattr(validated_log_resource.resource, "RequestSerializer", Serializer)
    with pytest.raises(validated_log_resource.custom_exception) as caught:
        validated_log_resource.resource().validate_request_data(log_args())
    assert caught.value is error


def test_mcp_resource_without_serializer_still_passes_through(validated_log_resource, monkeypatch):
    monkeypatch.setattr(validated_log_resource.resource, "RequestSerializer", None)
    args = log_args()
    assert validated_log_resource.resource().validate_request_data(args) is args


def test_registry_safe_loaders_preserve_catalog_and_all_tool_contracts(monkeypatch):
    actual = registry.load_tool_registry()
    monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    fallback = registry.load_tool_registry()
    assert actual.catalog_version == fallback.catalog_version
    assert actual.list() == fallback.list()


def test_concurrent_first_queries_share_one_registry_build(monkeypatch):
    start = Barrier(4)
    load = Mock(wraps=registry.load_tool_registry)
    monkeypatch.setattr(registry, "load_tool_registry", load)

    def query():
        start.wait(timeout=10)
        return registry.get_tool_registry()

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(query) for _ in range(4)]
        catalogs = [future.result(timeout=15) for future in futures]
    assert all(catalog is catalogs[0] for catalog in catalogs)
    load.assert_called_once_with(native_tools=registry.native_tool_names())


def test_catalog_defaults_and_opt_in_change_version(monkeypatch):
    native = registry.get_tool_registry()
    tool = native.get("search_logs")
    assert len(native) == 159
    assert sum(bool(tool.native_permission) for tool in native.list()) == 151
    assert native.get("llm_mcp_search_spans").native_permission["resource_type"] == "apm_application"
    assert native.get("search_rum_records").native_permission["resource_type"] == "rum_application"
    assert {
        tool.name for tool in native.list() if not tool.permission_exempt and tool.category != "recording_rule"
    } == set(registry.NATIVE_PERMISSIONS)
    assert all(tool.native_permission is None for tool in native.list(category="recording_rule"))
    assert native.get_by_backend("POST", "/api/v4/log_search/search_log/") is tool
    assert native.get_by_backend("GET", "/api/v4/log_search/search_log/") is None
    assert native.get_by_backend("POST", "/api/v4/log_search/search_log.json/") is tool
    assert native.get_by_backend("HEAD", "/api/v4/log_search/get_index_set_list/").name == "list_index_sets"
    assert tool.permission_payload()["action_id"] == "using_log_mcp"
    assert tool.permission_payload()["fallback_permission"]["system_id"] == "bk_log_search"
    assert tool.permission_payload()["fallback_permission"]["resource_arg"] == "index_set_id"
    assert tool.input_schema["properties"]["target_type"]["enum"] == ["index_set", "scene"]
    assert "table_id_conditions" in tool.input_schema["properties"]
    assert tool.resolve_native_permission({"target_type": "scene"})["action_id"] == "view_business_v2"
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    legacy = registry.get_tool_registry()
    assert legacy.catalog_version != native.catalog_version
    assert legacy.get("search_logs").permission_payload() == {
        "action_id": "using_log_mcp",
        "resource_type": "space",
        "resource_arg": "bk_biz_id",
    }
    assert {tool.name for tool in legacy.list() if tool.native_permission} == set(registry.NATIVE_ONLY_PERMISSIONS)


def test_tools_with_mcp_fallback_have_reviewed_native_permissions():
    catalog = registry.get_tool_registry()
    expected = {}

    def add(names, action, system="bk_monitorv3", resource_type="space", resource_arg="bk_biz_id"):
        for name in names:
            expected[name] = (system, action, resource_type, resource_arg)

    add(
        (
            "list_time_series_groups",
            "list_time_series_metrics",
            "find_metrics",
            "execute_range_query",
            "execute_sql_query",
            "find_relations",
            "find_relations_range",
        ),
        "explore_metric_v2",
    )
    add(
        (
            "get_index_set_fields",
            "search_logs",
            "search_index_set_context",
            "analyze_field",
            "search_log_clustering_pattern",
            "set_log_clustering_remark",
            "update_log_clustering_remark",
            "delete_log_clustering_remark",
        ),
        "search_log_v2",
        "bk_log_search",
        "indices",
        "index_set_id",
    )
    add(
        (
            "list_index_sets",
            "find_index_sets",
            "list_log_scenes",
            "list_scene_dimension_values",
            "get_scene_log_fields",
        ),
        "view_business_v2",
        "bk_log_search",
    )
    alert_tools = {tool.name for tool in catalog.list(category="alert")}
    add(alert_tools - {"get_strategy_detail"}, "view_event_v2")
    add(("get_strategy_detail",), "view_rule_v2")
    add(("list_events", "get_event_view_config", "search_event_log"), "explore_metric_v2")
    add(("list_apm_applications", "find_apm_applications", "get_profile_application_service"), "view_business_v2")
    add(
        {tool.name for tool in catalog.list(category="apm")}
        - {"list_apm_applications", "find_apm_applications", "get_profile_application_service"}
        - set(registry.ACTIVE_PROFILING_TOOL_NAMES),
        "view_apm_application_v2",
        resource_type="apm_application",
        resource_arg="app_name",
    )
    # Active profiling follows the Profiling page: business access for both queries and collection.
    add(registry.ACTIVE_PROFILING_TOOL_NAMES, "view_business_v2")
    add(("get_dashboard_tree_list", "get_dashboard_variable_value"), "view_dashboard_v2")
    add(
        ("get_dashboard_detail_by_uid",),
        "view_single_dashboard",
        resource_type="grafana_dashboard",
        resource_arg="dashboard_uid",
    )
    add(
        (
            "search_alarm_strategies",
            "get_alarm_strategy",
            "search_alarm_action_configs",
            "get_alarm_action_config",
            "search_alarm_assign_groups",
        ),
        "view_rule_v2",
    )
    add(("search_alarm_shields", "get_alarm_shield"), "view_downtime_v2")
    add(("search_alarm_notice_groups",), "view_notify_team_v2")
    add(
        (
            "list_log_collectors",
            "find_log_collectors",
            "get_log_collector",
            "get_log_index_set",
            "list_third_party_es_clusters",
            "list_log_storage_clusters",
            "list_result_tables",
            "list_log_index_set_groups",
        ),
        "view_business_v2",
    )
    add(("preview_log_etl", "get_log_collector_status"), "view_collection_v2")
    add(
        (
            "list_log_extract_topology",
            "search_log_extract_hosts",
            "list_log_extract_allowed_paths",
            "get_log_extract_task",
        ),
        "view_business_v2",
        "bk_log_search",
    )
    add(("list_bcs_clusters",), "view_business_v2")
    add(
        (
            "create_alarm_strategy",
            "update_alarm_strategy",
            "update_alarm_action_config",
            "save_alarm_assign_group",
            "delete_alarm_assign_group",
        ),
        "manage_rule_v2",
    )
    add(("create_alarm_shield", "update_alarm_shield", "disable_alarm_shield"), "manage_downtime_v2")
    add(("create_alarm_notice_group", "update_alarm_notice_group"), "manage_notify_team_v2")
    add(("create_dashboard", "update_dashboard"), "manage_dashboard_v2")
    add(
        (
            "update_log_collector_clean_config",
            "update_log_collector_storage",
            "fast_create_log_collector",
            "create_custom_report",
            "create_bkdata_index_set",
            "create_third_party_es",
            "update_custom_report",
            "update_third_party_es",
            "update_bkdata_index_set",
            "fast_update_log_collector",
        ),
        "manage_collection_v2",
    )
    add(("search_log_extract_files",), "view_business_v2", "bk_log_search")
    add(("create_log_extract_task",), "create_client_log_task", "bk_log_search")
    add(("get_log_extract_download_url",), "download_client_log", "bk_log_search")
    add(
        (
            "list_uptime_check_nodes",
            "list_uptime_check_tasks",
            "get_uptime_check_task",
            "get_uptime_check_task_metrics",
            "get_uptime_check_task_status",
            "list_uptime_check_groups",
        ),
        "view_synthetic_v2",
    )
    add(
        (
            "run_uptime_check_test",
            "add_uptime_check_task",
            "update_uptime_check_task",
            "apply_uptime_check_task",
            "toggle_uptime_check_task",
            "clone_uptime_check_task",
            "remove_uptime_check_task",
        ),
        "manage_synthetic_v2",
    )
    add(("list_metric_collector_plugins", "get_metric_collector_plugin"), "view_plugin_v2")
    add(
        (
            "list_metric_collectors",
            "get_metric_collector",
            "get_metric_collector_status",
            "get_metric_collector_log",
        ),
        "view_collection_v2",
    )
    add(
        (
            "create_metric_collector",
            "update_metric_collector",
            "toggle_metric_collector",
            "retry_metric_collector",
            "clone_metric_collector",
            "delete_metric_collector",
        ),
        "manage_collection_v2",
    )
    add(("list_rum_applications",), "view_business_v2")
    add(
        (
            "list_rum_fields",
            "search_rum_records",
            "get_rum_record_detail",
            "get_rum_timeline",
            "get_rum_time_series",
            "get_rum_statistics",
            "get_rum_fields_topk",
        ),
        "view_rum_application_v2",
        resource_type="rum_application",
        resource_arg="app_name",
    )

    # RecordingRule directly uses its business view/manage actions and has no second permission fallback.
    protected_tools = {
        tool.name for tool in catalog.list() if not tool.permission_exempt and tool.category != "recording_rule"
    }
    assert set(expected) == protected_tools == set(registry.NATIVE_PERMISSIONS)
    assert {
        name: tuple(
            registry.NATIVE_PERMISSIONS[name][field]
            for field in (
                "system_id",
                "action_id",
                "resource_type",
                "resource_arg",
            )
        )
        for name in expected
    } == expected


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("allowed", [False, True])
@pytest.mark.parametrize("tool_name", sorted(registry.NATIVE_ONLY_PERMISSIONS))
def test_rum_uses_only_existing_api_permission(monkeypatch, request_factory, io, tool_name, enabled, allowed):
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [tool_name] if enabled else [])
    tool = registry.get_tool_registry().get(tool_name)
    assert tool.permission_payload()["mode"] == "native_only"
    assert not tool.legacy_action_ids
    context = {}
    if tool_name == "list_rum_applications":
        expected = ("view_business_v2", "space", "2")
    else:
        expected = ("view_rum_application_v2", "rum_application", "2001")
        context["app_name"] = "demo"
        monkeypatch.setattr(
            auth, "_rum_application_resource", lambda *_args: Resource("bk_monitorv3", "rum_application", "2001", {})
        )
    io.monitor.iam_client.is_allowed.side_effect = None
    io.monitor.iam_client.is_allowed.return_value = allowed
    result = auth.permission_state(tool, request_factory(), 2, context, include_apply_guide=True)
    assert result["authorized"] is allowed
    assert result["legacy_authorized"] is None
    assert "fallback_permission" not in result
    io.monitor.iam_client.is_allowed.assert_called_once()
    query = io.monitor.iam_client.is_allowed.call_args.args[0]
    assert (query.action.id, query.resources[0].type, query.resources[0].id) == expected


@pytest.mark.parametrize(
    "tool_name", sorted(registry.NATIVE_PERMISSIONS.keys() - registry.NATIVE_ONLY_PERMISSIONS.keys())
)
@pytest.mark.parametrize(
    "legacy_result,native_allowed",
    [(True, False), (False, True), (False, False), ("error", True)],
)
def test_every_native_tool_uses_strict_mcp_then_native(
    monkeypatch, request_factory, io, tool_name, legacy_result, native_allowed
):
    tool = registry.get_tool_registry().get(tool_name)
    context = {}
    spec = tool.resolve_native_permission(context)
    if spec["resource_type"] == "indices":
        context["index_set_id"] = 123
    elif spec["resource_type"] == "apm_application":
        context["app_name"] = "demo"
        monkeypatch.setattr(
            auth,
            "_apm_application_resource",
            lambda *_args: Resource("bk_monitorv3", "apm_application", "1001", {"name": "demo"}),
        )
    elif spec["resource_type"] == "grafana_dashboard":
        context["dashboard_uid"] = "dash-1"
        monkeypatch.setattr(
            auth,
            "_dashboard_resource",
            lambda *_args: Resource("bk_monitorv3", "grafana_dashboard", "dash-1", {"name": "Demo"}),
        )
    monkeypatch.setattr(auth, "_validate_native_target", Mock())

    def legacy_decision():
        if legacy_result == "error":
            raise RuntimeError("private IAM failure")
        return legacy_result

    io.iam.is_allowed.return_value = native_allowed
    io.monitor.iam_client.is_allowed.side_effect = lambda query: (
        legacy_decision() if query.action.id == tool.iam_action else native_allowed
    )

    if legacy_result == "error":
        with pytest.raises(auth.AuthorizationUnavailable):
            auth.permission_state(tool, request_factory(), 2, context)
        io.iam.is_allowed.assert_not_called()
        assert [call.args[0].action.id for call in io.monitor.iam_client.is_allowed.call_args_list] == [tool.iam_action]
        return

    result = auth.permission_state(tool, request_factory(), 2, context)
    expected_source = "legacy" if legacy_result else "native" if native_allowed else "none"
    assert result["authorized"] is bool(legacy_result or native_allowed)
    assert result["authorization_source"] == expected_source
    assert result["legacy_authorized"] is legacy_result
    assert result["native_authorized"] is (None if legacy_result else native_allowed)
    if legacy_result:
        io.iam.is_allowed.assert_not_called()
        assert [call.args[0].action.id for call in io.monitor.iam_client.is_allowed.call_args_list] == [tool.iam_action]


def test_conditional_native_permissions_follow_the_actual_query_branch():
    catalog = registry.get_tool_registry()
    log = catalog.get("search_logs")
    event = catalog.get("search_event_log")

    assert log.resolve_native_permission({"target_type": "index_set"})["action_id"] == "search_log_v2"
    assert log.resolve_native_permission({"target_type": "scene"}) == {
        "system_id": "bk_log_search",
        "action_id": "view_business_v2",
        "resource_type": "space",
        "resource_arg": "bk_biz_id",
    }
    assert event.resolve_native_permission({"app_name": "demo", "service_name": "api"}) == {
        "system_id": "bk_monitorv3",
        "action_id": "view_apm_application_v2",
        "resource_type": "apm_application",
        "resource_arg": "app_name",
    }
    assert event.resolve_native_permission({"app_name": "demo"})["action_id"] == "explore_metric_v2"
    assert event.permission_payload()["action_id"] == "using_log_mcp"
    assert event.permission_payload()["fallback_permission"]["conditional"]["permission"]["action_id"] == (
        "view_apm_application_v2"
    )
    assert log.permission_payload()["fallback_permission"]["conditional"]["permission"]["action_id"] == (
        "view_business_v2"
    )


@pytest.mark.parametrize("tool_name", ["search_logs", "analyze_field"])
def test_scene_search_uses_log_business_permission_and_keeps_dynamic_route(request_factory, io, tool_name):
    tool = registry.get_tool_registry().get(tool_name)
    args = {
        "target_type": "scene",
        "bk_biz_id": "2",
        "table_id_conditions": [[{"field_name": "scene", "value": ["k8s"], "op": "eq"}]],
        "start_time": "1",
        "end_time": "2",
    }
    if tool_name == "analyze_field":
        args["field_name"] = "level"

    assert auth.execute_native_tool(tool, args, request_factory()) == {"ok": True}

    query = io.iam.is_allowed.call_args.args[0]
    assert (query.system, query.action.id) == ("bk_log_search", "view_business_v2")
    assert (query.resources[0].system, query.resources[0].type, query.resources[0].id) == (
        "bk_monitorv3",
        "space",
        "2",
    )
    io.catalog.assert_not_called()
    io.dispatch.assert_called_once_with(tool_name, args)


@pytest.mark.parametrize("native_enabled", [True, False])
def test_field_analyze_publishes_both_conditional_prerequisite_chains(monkeypatch, native_enabled):
    if not native_enabled:
        monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    catalog = registry.get_tool_registry()
    tool = catalog.get("analyze_field")
    summary = tool.summary()
    schema = tool.schema_payload(catalog.catalog_version)
    expected_chains = {
        "index_set": ["list_index_sets", "get_index_set_fields"],
        "scene": ["list_log_scenes", "list_scene_dimension_values", "get_scene_log_fields"],
    }

    assert summary["required_context"] == ["bk_biz_id"]
    assert "index_set_id" not in schema["input_schema"]["required"]
    for target_type, names in expected_chains.items():
        prerequisites = [item for item in schema["prerequisites"] if f"target_type={target_type} " in item["condition"]]
        assert [item["tool"] for item in prerequisites] == names
        assert all(item["kind"] == "conditional" for item in prerequisites)
    assert summary["prerequisites"] == [name for names in expected_chains.values() for name in names]


@pytest.mark.parametrize("native_enabled", [True, False])
@pytest.mark.parametrize(
    "tool_name,native_context",
    [
        ("search_logs", ["bk_biz_id"]),
        ("analyze_field", ["bk_biz_id"]),
        ("get_index_set_fields", ["bk_biz_id", "index_set_id"]),
        ("search_event_log", ["bk_biz_id"]),
        ("query_graph_profile", ["bk_biz_id", "app_name"]),
        ("export_profile_pprof", ["bk_biz_id"]),
    ],
)
def test_tool_summaries_preserve_required_context(monkeypatch, native_enabled, tool_name, native_context):
    if not native_enabled:
        monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    tool = registry.get_tool_registry().get(tool_name)

    assert tool.summary()["required_context"] == (native_context if native_enabled else ["bk_biz_id"])


def test_profile_pprof_export_native_permission_matches_query_scope():
    tool = registry.get_tool_registry().get("export_profile_pprof")
    assert tool.resolve_native_permission({"app_name": "demo"})["action_id"] == "view_apm_application_v2"
    assert tool.resolve_native_permission({"global_query": True})["action_id"] == "view_business_v2"


@pytest.mark.parametrize("tool_name", ["search_logs", "analyze_field"])
@pytest.mark.parametrize("target_type", [None, "index_set", "scene"])
@pytest.mark.parametrize("unified", [False, True])
def test_log_query_modes_validate_required_context_before_permissions(native_http, io, tool_name, target_type, unified):
    args = {"bk_biz_id": "2", "start_time": "1", "end_time": "2"}
    if target_type is not None:
        args["target_type"] = target_type
    if tool_name == "analyze_field":
        args["field_name"] = "level"

    response, _ = native_http(registry.get_tool_registry().get(tool_name), args, unified)

    required_arg = "table_id_conditions" if target_type == "scene" else "index_set_id"
    assert response.status_code == 400
    assert required_arg in json.loads(response.content)["data"]
    io.catalog.assert_not_called()
    io.iam.is_allowed.assert_not_called()
    io.monitor.iam_client.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


def test_apm_event_branch_uses_application_instance(monkeypatch, request_factory, io):
    resource = Resource(
        "bk_monitorv3",
        "apm_application",
        "1001",
        {"name": "demo", "_bk_iam_path_": "/space,2/"},
    )
    resolve = Mock(return_value=resource)
    monkeypatch.setattr(auth, "_apm_application_resource", resolve)
    tool = registry.get_tool_registry().get("search_event_log")
    args = {
        "bk_biz_id": "2",
        "data_source_label": "custom",
        "data_type_label": "event",
        "table": "demo.event",
        "start_time": "1",
        "end_time": "2",
        "app_name": "demo",
        "service_name": "api",
    }

    assert auth.execute_native_tool(tool, args, request_factory()) == {"ok": True}

    resolve.assert_called_once_with(2, args)
    query = io.monitor.iam_client.is_allowed.call_args.args[0]
    assert (query.action.id, query.resources[0].type, query.resources[0].id) == (
        "view_apm_application_v2",
        "apm_application",
        "1001",
    )


@pytest.fixture(
    params=[("search_event_log", "SearchEventLogResource"), ("get_event_view_config", "GetEventViewConfigResource")]
)
def event_resource(request, monkeypatch, io):
    """Exercise real validation/branch logic without project services, tracing or metrics."""
    from django.db import models
    from kernel_api.serializers.mixins import TimeSpanValidationPassThroughSerializer

    monkeypatch.setattr(settings, "MCP_MAX_TIME_SPAN_SECONDS", 86400, raising=False)
    ordinary, apm = Mock(return_value={"branch": "ordinary"}), Mock(return_value={"branch": "apm"})

    class ValidatedResource:
        many_request_data = False
        validate_request_data = source_method(
            "core/drf_resource/base.py",
            "Resource.validate_request_data",
            models=models,
            logger=logging.getLogger(__name__),
            CustomException=RuntimeError,
            format_serializer_errors=lambda serializer: serializer.errors,
            _=lambda text: text,
        )

        def get_resource_name(self):
            return type(self).__name__

        def request(self, **args):
            return self.perform_request(self.validate_request_data(args))

    scope_resource = source_method(
        "kernel_api/resource/event.py", "EventScopeResource", Resource=ValidatedResource, serializers=serializers
    )
    tool_name, resource_name = request.param
    resource = source_method(
        "kernel_api/resource/event.py",
        resource_name,
        EventScopeResource=scope_resource,
        TimeSpanValidationPassThroughSerializer=TimeSpanValidationPassThroughSerializer,
        serializers=serializers,
        logger=logging.getLogger(__name__),
        EventLogsResource=lambda: NS(request=ordinary),
        EventViewConfigResource=lambda: NS(request=ordinary),
        APMEventLogsResource=lambda: NS(request=apm),
        APMEventViewConfigResource=lambda: NS(request=apm),
    )
    catalog = Mock(return_value=[{"id": "demo.event"}])
    guard = source_method(
        "kernel_api/unified_mcp/dispatcher.py",
        "_ensure_event_table_belongs_to_biz",
        _ensure_apm_application_permission=Mock(),
        ListEventsResource=lambda: NS(request=catalog),
        ValidationError=ValidationError,
    )
    monkeypatch.setattr(
        sys.modules["kernel_api.unified_mcp.dispatcher"], "_ensure_event_table_belongs_to_biz", guard, raising=False
    )
    execute = source_method(
        "kernel_api/unified_mcp/dispatcher.py", "_event_resource_executor", _ensure_event_table_belongs_to_biz=guard
    )(resource)
    io.dispatch.side_effect = lambda _name, args: execute(args)
    monkeypatch.setattr(
        auth, "_apm_application_resource", lambda *_args: Resource("bk_monitorv3", "apm_application", "1001", {})
    )
    return NS(tool=registry.get_tool_registry().get(tool_name), ordinary=ordinary, apm=apm, catalog=catalog)


def event_args(**scope):
    return {
        "bk_biz_id": "2",
        "data_source_label": "custom",
        "data_type_label": "event",
        "table": "demo.event",
        "start_time": "1",
        "end_time": "2",
        **scope,
    }


@pytest.mark.parametrize("unified", [False, True])
@pytest.mark.parametrize("mcp_allowed", [False, True])
@pytest.mark.parametrize("field", ["app_name", "service_name"])
@pytest.mark.parametrize("whitespace", ["   ", "\t\n", "\u3000"])
def test_event_whitespace_scope_cannot_switch_authorized_branch(
    event_resource, native_http, io, unified, mcp_allowed, field, whitespace
):
    io.monitor.iam_client.is_allowed.side_effect = lambda query: (
        mcp_allowed if query.action.id.startswith("using_") else query.action.id == "view_apm_application_v2"
    )
    args = event_args(app_name="demo", service_name="api")
    args[field] = whitespace
    response, request = native_http(event_resource.tool, args, unified)

    assert response.status_code == 400
    assert field in json.loads(response.content)["data"]
    assert request.mcp_permission_source == ("legacy" if mcp_allowed else "native")
    event_resource.ordinary.assert_not_called()
    event_resource.apm.assert_not_called()


@pytest.mark.parametrize("unified", [False, True])
@pytest.mark.parametrize(
    "scope,branch",
    [
        ({}, "ordinary"),
        ({"app_name": "", "service_name": ""}, "ordinary"),
        ({"app_name": "demo"}, "ordinary"),
        ({"service_name": "api"}, "ordinary"),
        ({"app_name": "demo", "service_name": "api"}, "apm"),
        ({"app_name": "demo", "service_name": " api "}, "apm"),
    ],
)
def test_event_valid_scope_preserves_permission_and_execution_branch(
    event_resource, native_http, io, unified, scope, branch
):
    response, request = native_http(event_resource.tool, event_args(**scope), unified)

    assert response.status_code == 200
    assert request.mcp_permission_source == "native"
    expected_action = "view_apm_application_v2" if branch == "apm" else "explore_metric_v2"
    assert io.monitor.iam_client.is_allowed.call_args.args[0].action.id == expected_action
    getattr(event_resource, branch).assert_called_once()
    getattr(event_resource, "ordinary" if branch == "apm" else "apm").assert_not_called()
    if branch == "ordinary":
        # IAM scope validation and dispatcher both enforce table ownership.
        assert event_resource.catalog.call_count == 2
    else:
        event_resource.catalog.assert_not_called()
        assert event_resource.apm.call_args.args[0]["service_name"] == "api"


@pytest.mark.parametrize("unified", [False, True])
def test_event_apm_permission_alone_cannot_authorize_ordinary_query(event_resource, native_http, io, unified):
    io.monitor.iam_client.is_allowed.side_effect = lambda query: query.action.id == "view_apm_application_v2"
    response, _request = native_http(event_resource.tool, event_args(app_name="demo", service_name=""), unified)

    assert response.status_code == 403
    event_resource.catalog.assert_called_once()
    event_resource.ordinary.assert_not_called()
    event_resource.apm.assert_not_called()


@pytest.mark.parametrize("unified", [False, True])
def test_event_foreign_table_still_rejected_with_mcp_permission(event_resource, native_http, io, unified):
    io.monitor.iam_client.is_allowed.side_effect = lambda _query: True
    response, _request = native_http(event_resource.tool, event_args(table="foreign.event"), unified)

    assert response.status_code == 400
    io.monitor.iam_client.is_allowed.assert_not_called()
    event_resource.ordinary.assert_not_called()
    event_resource.apm.assert_not_called()


@pytest.mark.parametrize(
    "scenario,keyword,expected_ids",
    [
        ("es", "logs-*", ["logs-2026", "logs-2025"]),
        ("es", "*", ["logs-2026", "logs-2025"]),
        ("es", "logs-2026,logs-2025", ["logs-2026", "logs-2025"]),
        ("es", "logs-alias", ["logs-2026", "logs-2025"]),
        ("bkdata", "LOGS-2026", ["logs-2026"]),
        ("bkdata", "missing", []),
        ("bkdata", "", ["logs-2026", "logs-2025"]),
    ],
)
def test_mcp_result_table_filter_preserves_es_expressions(scenario, keyword, expected_ids):
    tables = [{"result_table_id": "logs-2026"}, {"result_table_id": "logs-2025"}]
    backend, check_clusters = Mock(return_value=tables), Mock()
    perform = source_method(
        "kernel_api/resource/log_collection_discovery.py",
        "ListResultTablesResource.perform_request",
        api=NS(log_search=NS(list_result_tables=backend)),
        ensure_storage_clusters_visible=check_clusters,
    )
    args = {"bk_biz_id": 2, "scenario_id": scenario, "result_table_id": keyword}
    if scenario == "es":
        args["storage_cluster_id"] = 61
    result = perform(None, args)

    assert [table["result_table_id"] for table in result] == expected_ids
    backend.assert_called_once_with(**args)
    if scenario == "es":
        assert result is tables
        check_clusters.assert_called_once_with(2, {61})
    else:
        check_clusters.assert_not_called()


def test_apm_dispatcher_skips_duplicate_check_only_for_matching_native_scope(monkeypatch):
    application_query = NS(values_list=lambda *_args, **_kwargs: NS(first=lambda: 1001))
    permission = Mock()
    check = source_method(
        "kernel_api/unified_mcp/dispatcher.py",
        "_ensure_apm_application_permission",
        Application=NS(objects=NS(filter=lambda **_kwargs: application_query)),
        get_request=lambda **_kwargs: NS(native_mcp_tool="search_spans", mcp_permission_source="legacy"),
        Permission=lambda: permission,
        ActionEnum=NS(VIEW_APM_APPLICATION="view_apm_application_v2"),
        ResourceEnum=NS(APM_APPLICATION=NS(create_simple_instance=lambda value: value)),
        ValidationError=ValidationError,
    )
    native_tool = NS(resolve_native_permission=lambda _args: {"resource_type": "apm_application"})
    monkeypatch.setattr(registry, "get_tool_registry", lambda: NS(get=lambda _name: native_tool))

    check({"bk_biz_id": 2, "app_name": "demo"})
    permission.is_allowed.assert_not_called()

    native_tool.resolve_native_permission = lambda _args: {"resource_type": "space"}
    check({"bk_biz_id": 2, "app_name": "demo"})
    permission.is_allowed.assert_called_once()


def test_instance_native_permissions_remain_unresolved_without_the_instance(request_factory, io):
    catalog = registry.get_tool_registry()
    for name in ("get_apm_filter_fields", "get_dashboard_detail_by_uid"):
        result = auth.permission_state(catalog.get(name), request_factory(), 2)
        assert result["state"] == "requires_resource" and result["authorized"] is False
    io.monitor.iam_client.is_allowed.assert_not_called()


def test_sql_scope_is_validated_before_iam(monkeypatch, request_factory, io):
    scope = Mock(side_effect=ValidationError({"table_id": "foreign table"}))
    metrics_module = ModuleType("kernel_api.resource.metrics")
    metrics_module.ensure_bkbase_result_table_belongs_to_biz = scope
    metrics_module.ensure_sql_reads_declared_table = Mock()
    monkeypatch.setitem(sys.modules, metrics_module.__name__, metrics_module)
    args = {
        "bk_biz_id": "2",
        "table_id": "other.table",
        "sql": "SELECT * FROM other.table",
        "start_time": "1",
        "end_time": "2",
    }

    with pytest.raises(ValidationError, match="foreign table"):
        auth.execute_native_tool(registry.get_tool_registry().get("execute_sql_query"), args, request_factory())

    scope.assert_called_once_with(2, "other.table")
    io.monitor.iam_client.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


def test_sql_query_only_reads_the_declared_single_table():
    import sqlparse
    from sqlparse import sql as sql_nodes
    from sqlparse import tokens as sql_tokens

    validate = source_method(
        "kernel_api/resource/metrics.py",
        "ensure_sql_reads_declared_table",
        sqlparse=sqlparse,
        sql_nodes=sql_nodes,
        sql_tokens=sql_tokens,
        serializers=serializers,
    )
    for statement in (
        "SELECT * FROM db.table",
        "SELECT value FROM `db`.`table` AS source WHERE value > 0",
        "SELECT count(*) FROM db.table LIMIT 10",
    ):
        validate(statement, "db.table")

    for statement in (
        "SELECT * FROM other.table",
        "SELECT * FROM db.table JOIN other.table AS other ON 1=1",
        "SELECT * FROM db.table LEFT JOIN other.table AS other ON 1=1",
        "SELECT * FROM db.table UNION SELECT * FROM other.table",
        "SELECT * FROM (SELECT * FROM db.table) AS source",
        "SELECT * FROM db.table; SELECT * FROM other.table",
        "SELECT * FROM db.table -- hidden source",
        "UPDATE db.table SET value = 1",
    ):
        with pytest.raises(ValidationError):
            validate(statement, "db.table")


@pytest.fixture
def bkbase_table_lookup(monkeypatch):
    from requests.exceptions import RequestException

    from core.errors.api import BKAPIError

    get_table = Mock()
    new_client = Mock(side_effect=lambda: NS(request=get_table))
    api_module = ModuleType("api.bkdata.default")
    api_module.GetResultTableResource = new_client
    monkeypatch.setitem(sys.modules, api_module.__name__, api_module)
    tenant = Mock(return_value="synthetic-tenant")
    validate = source_method(
        "kernel_api/resource/metrics.py",
        "ensure_bkbase_result_table_belongs_to_biz",
        re=re,
        serializers=serializers,
        get_request_tenant_id=tenant,
        BKAPIError=BKAPIError,
        RequestException=RequestException,
    )
    return NS(validate=validate, new_client=new_client, get_table=get_table, tenant=tenant)


def test_bkbase_result_table_lookup_uses_request_local_client_for_each_tenant(bkbase_table_lookup):
    scope = bkbase_table_lookup
    scope.get_table.return_value = {"result_table_id": "2_synthetic", "bk_biz_id": "2"}
    scope.tenant.side_effect = ["tenant-a", "tenant-b"]

    scope.validate(2, "2_synthetic")
    scope.validate(2, "2_synthetic")

    assert scope.new_client.call_count == 2
    assert [call.kwargs["bk_tenant_id"] for call in scope.get_table.call_args_list] == ["tenant-a", "tenant-b"]


@pytest.mark.parametrize(
    "info,error,message",
    [
        ({}, ValidationError, "does not exist"),
        ({"result_table_id": "2_synthetic", "bk_biz_id": 3}, ValidationError, "does not belong"),
        ({"result_table_id": "other", "bk_biz_id": 2}, ValidationError, "does not belong"),
        ({"result_table_id": "2_synthetic"}, ValidationError, "does not belong"),
        ({"result_table_id": "2_synthetic", "bk_biz_id": True}, ValidationError, "does not belong"),
        (None, auth.AuthorizationUnavailable, "metadata is unavailable"),
    ],
)
def test_bkbase_result_table_rejects_missing_or_inconsistent_metadata(bkbase_table_lookup, info, error, message):
    bkbase_table_lookup.get_table.return_value = info
    with pytest.raises(error, match=message):
        bkbase_table_lookup.validate(2, "2_synthetic")


def test_bkbase_result_table_rejects_invalid_params_before_lookup(bkbase_table_lookup):
    with pytest.raises(ValidationError, match="Invalid BkBase result table ID"):
        bkbase_table_lookup.validate(2, "invalid table")
    with pytest.raises(ValidationError, match="positive BkBase business ID"):
        bkbase_table_lookup.validate(-1, "2_synthetic")
    bkbase_table_lookup.get_table.assert_not_called()


def test_bkbase_result_table_fails_closed_when_metadata_is_unavailable(bkbase_table_lookup):
    from requests.exceptions import Timeout

    bkbase_table_lookup.get_table.side_effect = Timeout
    with pytest.raises(auth.AuthorizationUnavailable, match="metadata is unavailable") as error:
        bkbase_table_lookup.validate(2, "2_synthetic")
    assert error.value.get_codes() == "bkbase_metadata_unavailable"


def test_apm_and_dashboard_resources_are_resolved_inside_the_requested_business(monkeypatch):
    class APMQuery:
        def values(self, *_fields):
            return self

        def first(self):
            return {"application_id": 1001, "app_name": "demo", "bk_biz_id": 2}

    apm_filter = Mock(return_value=APMQuery())
    apm_models = ModuleType("apm_web.models")
    apm_models.Application = NS(objects=NS(filter=apm_filter))
    monkeypatch.setitem(sys.modules, "apm_web.models", apm_models)

    app = auth._apm_application_resource(2, {"app_name": "demo"})
    assert (app.system, app.type, app.id, app.attribute["_bk_iam_path_"]) == (
        "bk_monitorv3",
        "apm_application",
        "1001",
        "/space,2/",
    )
    apm_filter.assert_called_once_with(bk_biz_id=2, app_name="demo")

    class OrgQuery:
        def values_list(self, *_fields, **_kwargs):
            return [7]

    class DashboardQuery:
        def values(self, *_fields):
            return [{"uid": "dash-1", "title": "Demo"}]

    org_filter = Mock(return_value=OrgQuery())
    dashboard_filter = Mock(return_value=DashboardQuery())
    dashboard_models = ModuleType("bk_dataview.models")
    dashboard_models.Org = NS(objects=NS(filter=org_filter))
    dashboard_models.Dashboard = NS(objects=NS(filter=dashboard_filter))
    monkeypatch.setitem(sys.modules, "bk_dataview.models", dashboard_models)

    dashboard = auth._dashboard_resource(2, {"dashboard_uid": "dash-1"})
    assert (dashboard.system, dashboard.type, dashboard.id, dashboard.attribute["_bk_iam_path_"]) == (
        "bk_monitorv3",
        "grafana_dashboard",
        "dash-1",
        "/space,2/",
    )
    org_filter.assert_called_once_with(name="2")
    dashboard_filter.assert_called_once_with(org_id=7, uid="dash-1", is_folder=0)


def test_time_series_scope_checks_platform_fallback(monkeypatch):
    group = NS(bk_biz_id=9, bk_data_id=1001)
    groups = NS(objects=NS(filter=lambda **_kwargs: NS(first=lambda: group)))
    platform = Mock(return_value=True)
    data_sources = NS(objects=NS(filter=lambda **_kwargs: NS(exists=platform)))
    validate = source_method(
        "kernel_api/resource/metrics.py",
        "ensure_time_series_table_belongs_to_biz",
        get_request_tenant_id=lambda: "system",
        TimeSeriesGroup=groups,
        DataSource=data_sources,
        serializers=serializers,
    )

    validate(2, "demo.table", allow_platform=True)
    with pytest.raises(ValidationError, match="does not belong"):
        validate(2, "demo.table", allow_platform=False)
    platform.assert_called_once_with()


def test_lookup_metadata_reuses_native_bcs_permission(request_factory):
    request = request_factory()
    tool = NS(native_permission={"action_id": "view_business_v2"})
    execute = Mock(return_value=[{"cluster_id": "demo"}])
    perform = source_method(
        "kernel_api/resource/unified_mcp.py",
        "LookupMetadataResource.perform_request",
        get_tool_registry=lambda: NS(get=lambda name: tool),
        execute_native_tool=execute,
        get_request=lambda: request,
    )

    result = perform(NS(), {"metadata_type": "bcs_clusters", "bk_biz_id": 2})

    assert result == {"metadata_type": "bcs_clusters", "bcs_clusters": [{"cluster_id": "demo"}]}
    execute.assert_called_once_with(tool, {"bk_biz_id": "2"}, request)


def test_public_tools_publish_executable_permission_and_confirmation_contracts():
    catalog = registry.get_tool_registry()
    dashboard = catalog.get("create_dashboard")
    export = catalog.get("create_log_extract_task")

    assert dashboard.risk == "mutation"
    assert dashboard.permission_payload() == {
        "system_id": "bk_monitorv3",
        "action_id": "using_dashboard_mcp",
        "resource_type": "space",
        "resource_arg": "bk_biz_id",
        "mode": "mcp_then_native",
        "fallback_permission": {
            "system_id": "bk_monitorv3",
            "action_id": "manage_dashboard_v2",
            "resource_type": "space",
            "resource_arg": "bk_biz_id",
        },
        "fallback_on": "explicit_denial_only",
    }
    assert dashboard.requires_confirmation is True and dashboard.forwards_confirmation is False
    assert dashboard.input_schema["properties"]["configs"]["type"] == "object"
    assert dashboard.input_schema["properties"]["configs"]["additionalProperties"] == {"type": "string"}
    assert export.risk == "data_export"
    assert export.permission_payload()["system_id"] == "bk_monitorv3"
    assert export.permission_payload()["action_id"] == "using_log_extract_mcp"
    assert export.permission_payload()["fallback_permission"]["system_id"] == "bk_log_search"
    assert export.permission_payload()["fallback_permission"]["action_id"] == "create_client_log_task"
    assert export.requires_confirmation is True and export.forwards_confirmation is True
    schema = dashboard.schema_payload(catalog.catalog_version)
    assert schema["execution"] == {
        "status": "executable",
        "requires_confirmation": True,
        "reason": "",
    }
    assert schema["input_schema"]["properties"]["confirm"]["enum"] == [True]
    assert "confirm" in schema["input_schema"]["required"]
    assert "用户明确确认" in schema["guidelines"][0]


def test_standalone_parameters_match_unified_validation():
    """独立工具的参数不能依赖 Unified 在加载后补齐或隐藏。"""
    catalog = registry.get_tool_registry()
    checked = set()
    for filenames in registry.SOURCE_FILES.values():
        for filename in filenames:
            document = yaml.safe_load((registry._catalog_root() / filename).read_bytes())
            for path_item in document["paths"].values():
                for operation in path_item.values():
                    operation_id = operation.get("operationId")
                    name = registry.PUBLIC_TOOL_NAMES.get(operation_id, operation_id)
                    if name not in registry.CAPABILITIES:
                        continue
                    tool = catalog.get(name)
                    checked.add(name)
                    schema = registry._extract_input_schema(operation)
                    # 旧告警接口保留由 Unified 从业务 ID 派生的兼容参数。
                    for key in ("properties", "required"):
                        fields = set(schema.get(key, ())).difference(tool.backend_derived_fields)
                        assert fields == set(tool.input_schema.get(key, ())), (name, key)
                    if tool.requires_confirmation or name in {"get_profile_label", "list_time_series_groups"}:
                        assert operation["requestBody"]["required"] is True, name
                    if tool.requires_confirmation:
                        confirm = schema["properties"]["confirm"]
                        assert confirm["type"] == "boolean" and confirm["enum"] == [True], name
                        assert "default" not in confirm, name
                    if name == "list_time_series_groups":
                        assert schema["properties"]["is_platform"]["enum"] == [False]
    assert checked == set(catalog.names)


@pytest.mark.parametrize(
    "name", ["search_log_extract_files", "create_log_extract_task", "get_log_extract_download_url"]
)
def test_log_extract_forwards_only_explicit_boolean_confirmation(name):
    tool = registry.get_tool_registry().get(name)
    assert tool.requires_confirmation and tool.forwards_confirmation
    args = tool.normalize_standalone_args({"confirm": "true"})
    assert args["confirm"] == "true"
    assert not Draft7Validator(tool.input_schema["properties"]["confirm"]).is_valid(args["confirm"])


def test_public_schema_converts_openapi_nullable_to_json_schema_null():
    catalog = registry.get_tool_registry()
    strategy_schema = catalog.get("update_alarm_strategy").input_schema["properties"]
    third_party_schema = catalog.get("update_third_party_es").input_schema["properties"]

    for schema in (strategy_schema["priority"], strategy_schema["issue_config"], third_party_schema["time_field_unit"]):
        assert "nullable" not in schema
        Draft7Validator(schema).validate(None)
    assert None in third_party_schema["time_field_unit"]["enum"]


def test_catalog_version_tracks_schema_normalization_version(monkeypatch):
    source_root = BASE / "support-files/apigw/resources/internal/user"
    original_version = registry.load_tool_registry(source_root).catalog_version

    monkeypatch.setattr(registry, "SCHEMA_NORMALIZATION_VERSION", registry.SCHEMA_NORMALIZATION_VERSION + 1)

    assert registry.load_tool_registry(source_root).catalog_version != original_version


def test_standard_tools_reuse_original_mcp_and_route_permissions():
    catalog = registry.get_tool_registry()
    log_collection = catalog.get("list_log_collectors")
    metadata_discovery = catalog.get("search_spaces")

    assert log_collection.legacy_action_ids == ("using_log_collection_mcp", "view_business_v2")
    assert log_collection.permission_payload() == {
        "system_id": "bk_monitorv3",
        "action_id": "using_log_collection_mcp",
        "resource_type": "space",
        "resource_arg": "bk_biz_id",
        "mode": "mcp_then_native",
        "fallback_permission": {
            "system_id": "bk_monitorv3",
            "action_id": "view_business_v2",
            "resource_type": "space",
            "resource_arg": "bk_biz_id",
        },
        "fallback_on": "explicit_denial_only",
    }
    assert metadata_discovery.permission_exempt is True
    assert metadata_discovery.permission_payload() == {
        "mode": "exempt",
        "reason": "platform-visible metadata discovery",
    }


def test_registry_rejects_unreviewed_mcp_source_file(tmp_path):
    source_root = BASE / "support-files/apigw/resources/internal/user"
    for filenames in registry.SOURCE_FILES.values():
        for filename in filenames:
            (tmp_path / filename).symlink_to(source_root / filename)
    (tmp_path / "future_mcp.yaml").write_text("paths: {}")

    with pytest.raises(RuntimeError, match="source-file drift"):
        registry.load_tool_registry(tmp_path)


def test_private_mcp_sources_are_not_part_of_tool_search():
    catalog = registry.get_tool_registry()
    assert registry.IGNORED_SOURCE_FILES == {
        "ai_whale_mcp.yaml",
        "openclaw_recovering_mcp.yaml",
        "operation_mcp.yaml",
        "ops_mcp.yaml",
    }
    assert "operation" not in registry.CATEGORIES
    from constants.mcp import get_mcp_permission_action_by_server_name

    assert get_mcp_permission_action_by_server_name("bk-monitor-prod-operation") == "using_operation_mcp"
    for tool_name in (
        "whale_list_spaces",
        "whale_get_duty_brief",
        "whale_get_alert_evidence",
        "whale_list_sessions",
        "whale_get_session",
        "whale_ask",
        "whale_cancel_run",
        "search_openclaw_spans",
        "get_openclaw_trace_detail",
        "search_openclaw_logs",
        "query_datalink_metadata",
        "query_data_link_info",
        "diagnose_metadata_datalink",
        "get_data_link_metadata",
        "list_operation_metrics",
        "get_operation_metric",
        "get_operation_overview",
    ):
        with pytest.raises(KeyError):
            catalog.get(tool_name)


def test_unified_openapi_filters_cover_the_full_catalog_taxonomy():
    document = yaml.safe_load((BASE / "support-files/apigw/resources/internal/user/unified_mcp.yaml").read_text())
    paths = document["paths"]
    tool_properties = paths["/mcp/lookup_tool/"]["post"]["requestBody"]["content"]["application/json"]["schema"][
        "properties"
    ]
    permission_properties = paths["/mcp/lookup_permissions/"]["post"]["requestBody"]["content"]["application/json"][
        "schema"
    ]["properties"]

    assert tool_properties["category"]["enum"] == list(registry.CATEGORIES)
    assert permission_properties["category"]["enum"] == list(registry.CATEGORIES)
    assert set(tool_properties["capability"]["enum"]) == {
        capability for capabilities in registry.CAPABILITIES.values() for capability in capabilities
    }


def test_unified_facade_descriptions_publish_agent_workflow():
    document = yaml.safe_load((BASE / "support-files/apigw/resources/internal/user/unified_mcp.yaml").read_text())

    def description(tool_name):
        return document["paths"][f"/mcp/{tool_name}/"]["post"]["description"]

    lookup = description("lookup_tool")
    assert "tool_name only accepts an exact registered ID" in lookup
    assert "call lookup_tool_schema before execute_tool" in lookup
    assert "required_context and prerequisites" in lookup

    schema = description("lookup_tool_schema")
    assert "current catalog_version" in schema
    assert "use lookup_metadata for spaces/BCS clusters" in schema
    assert "mutation or data-export tools" in schema

    metadata = description("lookup_metadata")
    assert "never invent or infer a business ID" in metadata
    assert "prerequisite tools returned by lookup_tool_schema" in metadata

    permissions = description("lookup_permissions")
    assert "Do not call it before every ordinary read-only query" in permissions
    assert "requires_resource means unresolved, not granted" in permissions
    assert "Never open or submit an application automatically" in permissions

    execute = description("execute_tool")
    assert "never guess IDs or permission actions" in execute
    assert "explicit user confirmation and confirm=true" in execute
    assert "verify both the transport envelope and the business result" in execute


def test_dispatcher_contains_every_public_catalog_tool():
    tree = ast.parse((BASE / "kernel_api/unified_mcp/dispatcher.py").read_text())
    assignment = next(
        node
        for node in tree.body
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == "TOOL_EXECUTORS"
    )
    dispatcher_names = {ast.literal_eval(key) for key in assignment.value.keys}

    assert dispatcher_names == registry.EXECUTABLE_TOOL_NAMES


def test_dispatcher_emits_bounded_tool_flow_without_payload(caplog):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    executor = Mock(return_value={"ok": True})
    dispatch = source_method(
        "kernel_api/unified_mcp/dispatcher.py",
        "dispatch_tool",
        TOOL_EXECUTORS={"search_logs": executor},
        time=time,
        logging=logging,
    )

    result = dispatch("search_logs", {"query_string": "private-query"})

    assert result == {"ok": True}
    records = [row.getMessage() for row in caplog.records if row.getMessage().startswith("MCP_TOOL:")]
    assert [record.split(" ", 2)[1] for record in records] == [
        "event=dispatch_started",
        "event=dispatch_finished",
    ]
    assert '"decision": "succeeded"' in records[-1]
    assert "private-query" not in "\n".join(records)


def test_dispatcher_logs_failure_type_without_exception_text(caplog):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    dispatch = source_method(
        "kernel_api/unified_mcp/dispatcher.py",
        "dispatch_tool",
        TOOL_EXECUTORS={"search_logs": Mock(side_effect=ValueError("private-error"))},
        time=time,
        logging=logging,
    )

    with pytest.raises(ValueError, match="private-error"):
        dispatch("search_logs", {})

    record = [row.getMessage() for row in caplog.records if "event=dispatch_finished " in row.getMessage()][-1]
    assert record.startswith("MCP_TOOL: event=dispatch_finished ")
    assert '"decision": "failed"' in record and '"error_type": "ValueError"' in record
    assert "private-error" not in record


@pytest.mark.parametrize(
    "names",
    [
        ["search_spaces"],
        ["get_operation_metric"],
        ["typo"],
        "search_logs",
        [True],
        None,
        "",
        0,
    ],
)
def test_invalid_opt_in_does_not_silently_fall_back(monkeypatch, names):
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", names)
    with pytest.raises(ImproperlyConfigured):
        registry.get_tool_registry()


@pytest.mark.parametrize("redis_enabled", [False, True])
def test_dynamic_configuration_round_trip_rebuilds_catalog(monkeypatch, redis_enabled):
    # Evaluate only the two real registrations, without unrelated project settings.
    tree = ast.parse((BASE / "bkmonitor/define/global_config.py").read_text())
    defaults = {"MCP_NATIVE_PERMISSION_TOOLS": [], "MCP_LOG_IAM_PROFILE": {}}
    fields = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Tuple) and len(node.elts) == 2:
            key = node.elts[0]
            if isinstance(key, ast.Constant) and key.value in defaults:
                fields[key.value] = eval(
                    compile(ast.Expression(node.elts[1]), "global_config.py", "eval"), {"slz": serializers}
                )
    assert set(fields) == set(defaults)
    for name, field in fields.items():
        assert field.default == defaults[name]
        # init_or_update_global_config persists these kwargs into GlobalConfig.options.
        assert json.loads(json.dumps(field._kwargs))["default"] == defaults[name]
    static_tree = ast.parse((BASE / "config/default.py").read_text())
    for node in static_tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) in defaults:
            assert ast.literal_eval(node.value) == defaults[node.target.id]

    module = ModuleType("bkmonitor.define.global_config")
    module.GLOBAL_CONFIGS = list(fields)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    import bkmonitor.define

    monkeypatch.setattr(bkmonitor.define, "global_config", module, raising=False)
    locmem = LocMemCache("mcp-dynamic-test", {})
    redis = LocMemCache("mcp-dynamic-redis-test", {}) if redis_enabled else None
    locmem.clear()
    if redis is not None:
        redis.clear()
    dynamic_class = source_method(
        "bkmonitor/utils/dynamic_settings.py",
        "DynamicSettings",
        locmem_cache=locmem,
        redis_cache=redis,
        json=json,
        logger=logging.getLogger("test"),
        kms=NS(enabled=lambda: False),
    )
    db = {}
    model = NS(get=lambda key, default, **kwargs: db.get(key, default), set=lambda key, value: db.update({key: value}))
    wrapped = NS(**defaults, BASE_DIR=str(BASE), BK_IAM_SYSTEM_ID="bk_monitorv3")
    dynamic = dynamic_class(wrapped, model)
    monkeypatch.setattr(registry, "settings", dynamic)

    legacy = registry.get_tool_registry()
    enabled = ["execute_range_query", "search_logs", "search_index_set_context"]
    dynamic.MCP_NATIVE_PERMISSION_TOOLS = enabled
    assert db["MCP_NATIVE_PERMISSION_TOOLS"] == enabled
    assert locmem.get("MCP_NATIVE_PERMISSION_TOOLS") is None
    if redis is not None:
        assert redis.get("MCP_NATIVE_PERMISSION_TOOLS") is None
    native = registry.get_tool_registry()
    if redis is not None:
        assert json.loads(redis.get("MCP_NATIVE_PERMISSION_TOOLS")) == enabled
        locmem.clear()
        assert dynamic.MCP_NATIVE_PERMISSION_TOOLS == enabled
    assert native.catalog_version != legacy.catalog_version
    for name in enabled:
        assert native.get(name).permission_payload()["mode"] == "mcp_then_native"
    assert native.get("search_logs").input_schema["properties"]["target_type"]["enum"] == ["index_set", "scene"]
    assert native.get("execute_sql_query").native_permission is None

    profile = {"mode": "v3-current", "gateway_url": "https://iam.invalid/"}
    dynamic.MCP_LOG_IAM_PROFILE = profile
    assert dynamic.MCP_LOG_IAM_PROFILE == db["MCP_LOG_IAM_PROFILE"] == profile
    dynamic.MCP_NATIVE_PERMISSION_TOOLS = []
    rollback = registry.get_tool_registry()
    assert rollback.catalog_version == legacy.catalog_version
    assert {tool.name for tool in rollback.list() if tool.native_permission} == set(registry.NATIVE_ONLY_PERMISSIONS)
    assert "scene" in rollback.get("search_logs").input_schema["properties"]["target_type"]["enum"]


@pytest.fixture
def permission_lookup(request_factory, io):
    request = request_factory()
    mixed = source_method(
        "kernel_api/resource/unified_mcp.py",
        "_mixed_permission_scopes",
        get_request=lambda: request,
        _permission_state_by_action=source_method("kernel_api/resource/unified_mcp.py", "_permission_state_by_action"),
        permission_state=auth.permission_state,
        get_action_by_id=lambda action: NS(name=action),
        ResourceEnum=NS(BUSINESS=NS(create_simple_instance=auth._business_resource)),
    )
    cls = source_method(
        "kernel_api/resource/unified_mcp.py",
        "LookupPermissionsResource",
        Resource=object,
        serializers=serializers,
        CATEGORIES=registry.CATEGORIES,
        CATEGORY_ACTIONS=registry.CATEGORY_ACTIONS,
        get_tool_registry=registry.get_tool_registry,
        ValidationError=ValidationError,
        get_permission_client=lambda: io.monitor,
        _mixed_permission_scopes=mixed,
        get_action_by_id=lambda action: NS(name=action),
        ResourceEnum=NS(BUSINESS=NS(create_simple_instance=auth._business_resource)),
    )

    def lookup(_request=None, **params):
        nonlocal request
        if _request is not None:
            request = _request
        serializer = cls.RequestSerializer(data=params)
        serializer.is_valid(raise_exception=True)
        return cls().perform_request(serializer.validated_data)

    return lookup


def test_permission_lookup_preserves_exempt_space_discovery(permission_lookup, io):
    result = permission_lookup(tool_name="search_spaces")

    assert result["authorized"] is True
    assert result["scopes"] == [
        {
            "category": "metadata",
            "tool_name": "search_spaces",
            "state": "exempt",
            "authorized": True,
        }
    ]
    io.monitor.is_allowed_by_biz.assert_not_called()
    io.monitor.filter_space_list_by_action.assert_not_called()


def test_permission_lookup_uses_mcp_action_first(permission_lookup, io):
    io.monitor.iam_client.is_allowed.side_effect = lambda query: query.action.id == "using_log_collection_mcp"

    result = permission_lookup(bk_biz_id=2, tool_name="list_log_collectors")

    scope = result["scopes"][0]
    assert result["authorized"] is True
    assert scope["action_id"] == "using_log_collection_mcp"
    assert scope["fallback_permission"]["action_id"] == "view_business_v2"
    assert scope["native_authorized"] is None
    assert scope["legacy_authorized"] is True
    assert scope["authorization_source"] == "legacy"


@pytest.mark.parametrize("tool_name", ["search_logs", "search_index_set_context"])
def test_permission_context_explains_disabled_native_mode(monkeypatch, permission_lookup, io, tool_name):
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    with pytest.raises(ValidationError) as error:
        permission_lookup(bk_biz_id=2, tool_name=tool_name, resource_context={"index_set_id": 123})
    assert "MCP_NATIVE_PERMISSION_TOOLS" in str(error.value.detail)
    assert "using_log_mcp" in str(error.value.detail)
    io.iam.is_allowed.assert_not_called()
    io.monitor.is_allowed_by_biz.assert_not_called()
    # Omitting instance context remains a legacy permission probe, not a native grant.
    io.monitor.is_allowed_by_biz.return_value = True
    result = permission_lookup(bk_biz_id=2, tool_name=tool_name)
    assert result["authorized"] is True
    assert result["scopes"][0]["action_id"] == "using_log_mcp"


@pytest.mark.parametrize("tool_name", ["search_logs", "search_index_set_context"])
@pytest.mark.parametrize("native_allowed,legacy_allowed", [(True, False), (False, True), (False, False)])
def test_permission_context_reports_source_and_apply_links(
    permission_lookup, io, tool_name, native_allowed, legacy_allowed
):
    io.iam.is_allowed.return_value = native_allowed
    io.monitor.iam_client.is_allowed.side_effect = lambda query: legacy_allowed
    result = permission_lookup(
        bk_biz_id=2,
        tool_name=tool_name,
        resource_context={"target_type": "index_set", "index_set_id": 123},
        include_apply_guide=True,
    )
    scope = result["scopes"][0]
    assert scope["resource"] == {"bk_biz_id": "2", "index_set_id": "123"}
    assert scope["authorization_source"] == ("legacy" if legacy_allowed else "native" if native_allowed else "none")
    assert scope["legacy_authorized"] is legacy_allowed
    assert scope["native_authorized"] is (None if legacy_allowed else native_allowed)
    assert result["authorized"] == (native_allowed or legacy_allowed)
    assert bool(result["missing_permissions"]) == (not result["authorized"])
    if not result["authorized"]:
        assert scope["action_id"] == "using_log_mcp"
        assert scope["fallback_permission"]["action_id"] == "search_log_v2"
        assert scope["fallback_permission"]["apply_url"] == "https://iam.invalid/log-apply"
        assert scope["apply_url"] == scope["legacy_permission"]["apply_url"] == "https://iam.invalid/monitor-apply"
    else:
        assert "apply_url" not in scope
    if legacy_allowed:
        io.iam.is_allowed.assert_not_called()


def test_event_table_permission_probe_uses_business_catalog_without_wire_labels(monkeypatch, permission_lookup, io):
    sources = Mock(side_effect=lambda **kwargs: [{"id": "demo.event"}] if kwargs["data_type_label"] == "event" else [])
    module = ModuleType("kernel_api.resource.event")
    module.ListEventsResource = lambda: NS(request=sources)
    monkeypatch.setitem(sys.modules, module.__name__, module)

    scope = permission_lookup(bk_biz_id=2, tool_name="search_event_log", resource_context={"table": "demo.event"})[
        "scopes"
    ][0]
    assert scope["authorization_source"] == "native"
    assert scope["fallback_permission"]["action_id"] == "explore_metric_v2"
    sources.assert_called_once_with(
        bk_biz_id=2, data_source_label="custom", data_type_label="event", return_dimensions=False
    )

    io.monitor.iam_client.is_allowed.reset_mock()
    with pytest.raises(PermissionDenied, match="does not belong"):
        permission_lookup(bk_biz_id=2, tool_name="search_event_log", resource_context={"table": "foreign.event"})
    io.monitor.iam_client.is_allowed.assert_not_called()


def test_execution_event_table_checks_exact_data_source_in_requested_business(monkeypatch, request_factory, io):
    check = Mock()
    monkeypatch.setattr(
        sys.modules["kernel_api.unified_mcp.dispatcher"], "_ensure_event_table_belongs_to_biz", check, raising=False
    )
    context = {
        "table": "demo.event",
        "data_source_label": "custom",
        "data_type_label": "event",
    }
    result = auth.permission_state(registry.get_tool_registry().get("search_event_log"), request_factory(), 2, context)
    assert result["authorization_source"] == "native"
    check.assert_called_once_with({**context, "bk_biz_id": 2})


def test_apm_event_permission_probe_accepts_table_but_authorizes_application(monkeypatch, permission_lookup):
    monkeypatch.setattr(
        auth,
        "_apm_application_resource",
        lambda *_args: Resource("bk_monitorv3", "apm_application", "1001", {"name": "demo"}),
    )
    scope = permission_lookup(
        bk_biz_id=2,
        tool_name="search_event_log",
        resource_context={"table": "demo.event", "app_name": "demo", "service_name": "api"},
    )["scopes"][0]
    assert scope["authorization_source"] == "native"
    assert scope["fallback_permission"]["action_id"] == "view_apm_application_v2"
    assert scope["fallback_permission"]["resource_type"] == "apm_application"


def test_snapshot_source_requires_alert_id_not_event_id():
    path = BASE / "support-files/apigw/resources/internal/user/alert_mcp.yaml"
    operation = yaml.safe_load(path.read_text())["paths"]["/mcp/get_strategy_snapshot/"]["post"]
    assert "numeric alert ID" in operation["description"]
    id_schema = operation["requestBody"]["content"]["application/json"]["schema"]["properties"]["id"]
    assert "do not use event_id" in id_schema["description"]


def test_permission_context_rejects_mismatch_and_keeps_missing_instance_unresolved(permission_lookup, io):
    with pytest.raises(ValidationError, match="does not match"):
        permission_lookup(bk_biz_id=2, tool_name="search_logs", resource_context={"alert_id": "123"})
    result = permission_lookup(bk_biz_id=2, tool_name="search_logs")
    assert result["authorized"] is False
    assert result["scopes"][0]["state"] == "requires_resource"
    io.iam.is_allowed.assert_not_called()
    io.monitor.iam_client.is_allowed.assert_not_called()


@pytest.mark.parametrize("begin", [-10, 0, 10])
def test_log_context_preserves_position_and_checks_space_before_backend(begin):
    params = {
        "bk_biz_id": "2",
        "index_set_id": 123,
        "zero": True,
        "begin": str(begin),
        "size": "10",
        "dtEventTimeStamp": "1788783672000",
        "serverIp": "localhost",
        "gseIndex": "12",
        "iterationIndex": "1",
        "path": "/logs/app.log",
    }
    backend = Mock(return_value={"list": []})
    resource = source_method(
        "kernel_api/resource/log_search.py",
        "SearchIndexSetContextResource",
        Resource=object,
        serializers=serializers,
        logger=logging.getLogger("test"),
        call_log_api=backend,
    )
    serializer = resource.RequestSerializer(data=params)
    serializer.is_valid(raise_exception=True)
    catalog = Mock(return_value=[{"index_set_id": 123}])
    ensure_scope = source_method(
        "kernel_api/unified_mcp/dispatcher.py",
        "_ensure_index_set_belongs_to_biz",
        GetIndexSetListResource=lambda: NS(request=catalog),
        ValidationError=ValidationError,
        _index_set_ids=source_method("kernel_api/unified_mcp/dispatcher.py", "_index_set_ids"),
    )
    dispatch = source_method(
        "kernel_api/unified_mcp/dispatcher.py",
        "_log_resource_executor",
        _ensure_index_set_belongs_to_biz=ensure_scope,
    )(lambda: NS(request=lambda **kwargs: resource().perform_request(kwargs)))
    assert dispatch(serializer.validated_data) == {"list": []}
    backend.assert_called_once_with("search_index_set_context", **serializer.validated_data)
    assert backend.call_args.kwargs["begin"] == begin
    assert backend.call_args.kwargs["gseIndex"] == "12"
    backend.reset_mock()
    catalog.return_value = []
    with pytest.raises(ValidationError, match="does not belong"):
        dispatch(serializer.validated_data)
    backend.assert_not_called()


def test_log_uses_native_system_subject_instance_and_path(request_factory, io):
    request = request_factory()
    result = auth.execute_native_tool(registry.get_tool_registry().get("search_logs"), log_args(), request)
    assert result == {"ok": True}
    query = io.iam.is_allowed.call_args.args[0]
    assert (query.system, query.subject.id, query.action.id) == ("bk_log_search", "alice", "search_log_v2")
    assert (query.resources[0].system, query.resources[0].type, query.resources[0].id) == (
        "bk_log_search",
        "indices",
        "123",
    )
    assert query.resources[0].attribute["_bk_iam_path_"] == "/space,2/"
    assert request.skip_check is False
    assert request.native_mcp_tool is None
    io.monitor.is_allowed_by_biz.assert_not_called()
    assert io.monitor.iam_client.is_allowed.call_args_list[0].args[0].action.id == "using_log_mcp"
    io.dispatch.assert_called_once_with("search_logs", log_args())


@pytest.mark.parametrize("granted_biz, allowed", [(-7, True), (2, False)])
def test_associated_space_index_set_is_authorized_by_owner_space(
    monkeypatch, request_factory, io, granted_biz, allowed
):
    # BKCC 业务目录中可见、归属关联 BKCI 项目的普通索引集：SaaS 兜底只认归属空间的授权。
    io.catalog.return_value[0].update(bk_biz_id=-7, space_uid="bkci__demo")
    monkeypatch.setattr("bkm_space.utils.space_uid_to_bk_biz_id", lambda uid: -7 if uid == "bkci__demo" else 0)
    granted_path = f"/space,{granted_biz}/"
    io.iam.is_allowed.side_effect = lambda query: query.resources[0].attribute["_bk_iam_path_"] == granted_path
    tool = registry.get_tool_registry().get("search_logs")
    if allowed:
        assert auth.execute_native_tool(tool, log_args(), request_factory()) == {"ok": True}
    else:
        with pytest.raises(PermissionDenied):
            auth.execute_native_tool(tool, log_args(), request_factory())
        io.dispatch.assert_not_called()
    native = io.iam.is_allowed.call_args.args[0].resources[0]
    assert (native.id, native.attribute["bk_biz_id"]) == ("123", "-7")
    assert io.monitor.iam_client.is_allowed.call_args_list[0].args[0].resources[0].id == "2"


def test_native_denial_is_not_bypassed_by_old_checked_flag(request_factory, io):
    io.iam.is_allowed.return_value = False
    request = request_factory()
    with pytest.raises(PermissionDenied) as error:
        auth.execute_native_tool(registry.get_tool_registry().get("search_logs"), log_args(), request)
    assert error.value.detail["action_id"] == "using_log_mcp"
    assert error.value.detail["permission"]["system_id"] == "bk_monitorv3"
    assert error.value.detail["apply_url"] == "https://iam.invalid/monitor-apply"
    assert error.value.detail["fallback_permission"]["permission"]["system_id"] == "bk_log_search"
    assert error.value.detail["fallback_permission"]["apply_url"] == "https://iam.invalid/log-apply"
    assert error.value.detail["native_authorized"] is False
    assert error.value.detail["legacy_authorized"] is False
    assert error.value.detail["authorized"] is False
    io.dispatch.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        "unverified",
        "other_user",
        "anonymous",
        "missing_tenant",
        "missing_jwt",
        "wrong_tenant",
        "wrong_business",
        "no_space",
    ],
)
def test_identity_and_tenant_fail_closed(monkeypatch, request_factory, io, case):
    request = request_factory()
    if case == "unverified":
        request.jwt.user["verified"] = False
    if case == "other_user":
        request.jwt.user["username"] = "bob"
    if case == "anonymous":
        request.user.is_authenticated = False
    if case == "missing_tenant":
        request.user.tenant_id = ""
    if case == "missing_jwt":
        request.jwt = None
    if case == "wrong_tenant":
        monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", True)
        request.META["HTTP_X_BK_TENANT_ID"] = "other"
    if case == "wrong_business":
        monkeypatch.setattr(tenant, "is_biz_in_tenant", lambda *args: False)
    if case == "no_space":
        monkeypatch.setattr("bkm_space.utils.bk_biz_id_to_space_uid", lambda *args: None)
    with pytest.raises(PermissionDenied):
        auth.execute_native_tool(registry.get_tool_registry().get("search_logs"), log_args(), request)
    io.catalog.assert_not_called()
    io.dispatch.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"is_platform_index": True},
        {"is_platform_index": None},
        {"is_group": True},
        {"platform_index_owner_space_uid": "bkcc__9"},
        {"bk_biz_id": 9},
        {"space_uid": "bkcc__9"},
        {"space_uid": ""},
    ],
)
@pytest.mark.parametrize("standalone", [False, True])
@pytest.mark.parametrize("mcp_allowed", [True, False])
def test_saas_only_index_rules_do_not_block_mcp_permission(native_http, io, change, standalone, mcp_allowed):
    # 平台级／分组、目录字段缺失或归属不一致只让 SaaS 兜底不可用，有 MCP 权限时照常执行。
    io.monitor.iam_client.is_allowed.side_effect = lambda query: mcp_allowed
    io.catalog.return_value[0].update(change)
    args = log_args(index_set_id="123" if standalone else 123)
    response, _ = native_http(registry.get_tool_registry().get("search_logs"), args, unified=not standalone)
    io.catalog.assert_called_once()
    io.monitor.iam_client.is_allowed.assert_called_once()
    io.iam.is_allowed.assert_not_called()
    if mcp_allowed:
        assert response.status_code == 200
        io.dispatch.assert_called_once()
    else:
        assert response.status_code in {400, 403}
        io.dispatch.assert_not_called()


@pytest.mark.parametrize("standalone", [False, True])
def test_invisible_index_set_is_rejected_before_any_iam(native_http, io, standalone):
    io.monitor.iam_client.is_allowed.side_effect = lambda query: True
    io.catalog.return_value[0]["index_set_id"] = 456
    args = log_args(index_set_id="123" if standalone else 123)
    response, _ = native_http(registry.get_tool_registry().get("search_logs"), args, unified=not standalone)
    assert response.status_code == 403
    io.catalog.assert_called_once()
    io.iam.is_allowed.assert_not_called()
    io.monitor.iam_client.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


def test_duplicate_catalog_match_is_rejected(request_factory, io):
    io.catalog.return_value *= 2
    with pytest.raises(PermissionDenied):
        auth.execute_native_tool(registry.get_tool_registry().get("search_logs"), log_args(), request_factory())
    io.dispatch.assert_not_called()


@pytest.mark.parametrize(
    "extra",
    [
        {"skip_check": True},
        {"bk_username": "bob"},
        {"bk_tenant_id": "other"},
        {"target_type": "scene"},
        {"table_id_conditions": []},
        {"index_set_id": True},
        {"bk_biz_id": "0"},
    ],
)
def test_bad_or_server_owned_parameters_are_rejected(request_factory, io, extra):
    with pytest.raises(ValidationError):
        auth.execute_native_tool(registry.get_tool_registry().get("search_logs"), log_args(**extra), request_factory())
    io.dispatch.assert_not_called()


@pytest.mark.parametrize("case", ["async", "query_conflict", "form", "head"])
def test_transport_cannot_bypass_authorization(request_factory, io, case):
    request = request_factory()
    if case == "async":
        request.META["HTTP_X_ASYNC_TASK"] = "0"
    if case == "query_conflict":
        request.GET = request.GET.copy()
        request.GET["bk_biz_id"] = "9"
    if case == "form":
        request.content_type = "application/x-www-form-urlencoded"
    if case == "head":
        request.method = "HEAD"
    with pytest.raises(ValidationError):
        auth.execute_native_tool(registry.get_tool_registry().get("search_logs"), log_args(), request)
    io.iam.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


def test_get_and_aggregate_share_normalized_log_arguments(native_http, io):
    tool = registry.get_tool_registry().get("get_index_set_fields")
    response, request = native_http(tool, {"bk_biz_id": "2", "index_set_id": "123"}, unified=False)
    assert request.method == "GET"
    assert response.status_code == 200
    assert request.mcp_usage_tool == "get_index_set_fields"
    io.dispatch.assert_called_once_with(tool.name, {"bk_biz_id": "2", "index_set_id": 123})


@pytest.mark.parametrize("value", [None, "false", 1])
def test_non_boolean_iam_result_is_not_permission(request_factory, io, value):
    io.iam.is_allowed.return_value = value
    with pytest.raises(auth.AuthorizationUnavailable):
        auth.execute_native_tool(registry.get_tool_registry().get("search_logs"), log_args(), request_factory())
    io.dispatch.assert_not_called()


def test_mcp_allow_skips_cross_system_iam_but_checks_index_ownership(monkeypatch, request_factory, io):
    log_iam = Mock(side_effect=AssertionError("log IAM should only be queried after MCP denial"))
    monkeypatch.setattr(auth, "_log_iam", log_iam)
    io.monitor.iam_client.is_allowed.side_effect = lambda query: True
    state = auth.permission_state(
        registry.get_tool_registry().get("search_logs"), request_factory(), 2, {"index_set_id": 123}
    )
    assert state["authorization_source"] == "legacy"
    assert state["native_authorized"] is None
    io.catalog.assert_called_once()
    log_iam.assert_not_called()


def test_iam_failure_is_unavailable_without_legacy_fallback(request_factory, io):
    io.iam.is_allowed.side_effect = RuntimeError("private upstream details")
    with pytest.raises(auth.AuthorizationUnavailable) as error:
        auth.execute_native_tool(registry.get_tool_registry().get("search_logs"), log_args(), request_factory())
    assert "private upstream" not in str(error.value)
    io.dispatch.assert_not_called()


def test_metrics_use_original_monitor_action(request_factory, io):
    tool = registry.get_tool_registry().get("list_time_series_groups")
    assert auth.execute_native_tool(tool, {"bk_biz_id": "2"}, request_factory()) == {"ok": True}
    query = io.monitor.iam_client.is_allowed.call_args.args[0]
    assert (query.system, query.action.id, query.resources[0].id) == ("bk_monitorv3", "explore_metric_v2", "2")
    io.monitor.is_allowed_by_biz.assert_not_called()
    io.iam.is_allowed.assert_not_called()


def test_log_directory_checks_log_action_with_external_space(request_factory, io, caplog):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    tool = registry.get_tool_registry().get("list_index_sets")
    auth.execute_native_tool(tool, {"bk_biz_id": "2"}, request_factory())
    query = io.iam.is_allowed.call_args.args[0]
    assert query.system == "bk_log_search" and query.action.id == "view_business_v2"
    assert query.resources[0].system == "bk_monitorv3" and query.resources[0].type == "space"
    check = next(row for row in audit_records(caplog) if row["phase"] == "native")
    assert check["system_id"] == "bk_log_search" and check["resource_system"] == "bk_monitorv3"


@pytest.mark.parametrize(
    "profile", [{}, {"mode": "v4"}, {"mode": "union"}, {"mode": "v3-current", "gateway_url": "file:///etc/config"}]
)
def test_log_model_must_be_explicit(monkeypatch, request_factory, profile):
    monkeypatch.setattr(settings, "MCP_LOG_IAM_PROFILE", profile)
    with pytest.raises(ImproperlyConfigured):
        auth._log_iam(request_factory().user)


@pytest.mark.parametrize(
    "system,kind,resource_id",
    [("bk_monitorv3", "space", "9"), ("other", "space", "2"), ("bk_monitorv3", "indices", "2")],
)
def test_business_resource_cannot_change_authorized_identity(monkeypatch, system, kind, resource_id):
    module = ModuleType("bkmonitor.iam")
    module.ResourceEnum = NS(BUSINESS=NS(create_simple_instance=lambda biz: Resource(system, kind, resource_id, {})))
    monkeypatch.setitem(sys.modules, module.__name__, module)
    with pytest.raises(auth.AuthorizationUnavailable):
        auth._business_resource(2)


def test_log_client_uses_monitor_credentials_not_log_secret(request_factory):
    client = auth._log_iam(request_factory().user)
    assert client._client._app_code == "monitor-saas"
    assert client._client._bk_tenant_id == "system"
    assert settings.BK_IAM_SYSTEM_ID == "bk_monitorv3"


def test_missing_business_never_claims_unscoped_native_metric_access(request_factory, io):
    result = auth.permission_state(registry.get_tool_registry().get("execute_range_query"), request_factory())
    assert result["state"] == "requires_resource" and result["authorized"] is False
    io.monitor.is_allowed_by_biz.assert_not_called()
    io.monitor.filter_space_list_by_action.assert_not_called()


def test_missing_instance_is_discoverable_but_not_authorized(request_factory, io):
    result = auth.permission_state(registry.get_tool_registry().get("search_logs"), request_factory(), 2)
    assert result["state"] == "requires_resource" and result["authorized"] is False
    io.iam.is_allowed.assert_not_called()
    io.catalog.assert_not_called()


def test_execution_marker_is_restored_after_failure(request_factory, io):
    request = request_factory()
    io.dispatch.side_effect = RuntimeError("query failed")
    with pytest.raises(RuntimeError):
        auth.execute_native_tool(registry.get_tool_registry().get("search_logs"), log_args(), request)
    assert request.native_mcp_tool is None


@pytest.mark.parametrize("suffix", ["/", ".json/"])
@pytest.mark.parametrize(
    "tool_name,args",
    [
        ("search_logs", log_args()),
        ("execute_range_query", {"bk_biz_id": "2", "start_time": "1", "end_time": "2", "promql": "test_metric"}),
        ("search_rum_records", {"bk_biz_id": "2", "app_name": "demo", "start_time": 1, "end_time": 2}),
        ("list_alerts", {"bk_biz_id": "2", "start_time": "1", "end_time": "2"}),
    ],
)
def test_standalone_and_unified_middleware_route_from_same_catalog(
    monkeypatch, request_factory, io, suffix, tool_name, args
):
    if tool_name == "search_rum_records":
        monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
        monkeypatch.setattr(
            auth, "_rum_application_resource", lambda *_args: Resource("bk_monitorv3", "rum_application", "2001", {})
        )
    for name in ("bkmonitor.iam", "bkmonitor.iam.action", "bkmonitor.iam.drf"):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    legacy = Mock(side_effect=AssertionError("legacy permission must not be called"))
    sys.modules["bkmonitor.iam.action"].get_action_by_id = legacy
    sys.modules["bkmonitor.iam.drf"].MCPPermission = legacy
    handle = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware._handle_mcp_auth",
        logger=logging.getLogger("test"),
        json=json,
        settings=settings,
        time=time,
        secrets=secrets,
        log_mcp_event=auth.log_mcp_event,
        log_mcp_tool_event=auth.log_mcp_tool_event,
        HttpResponseForbidden=HttpResponseForbidden,
    )
    delegate = Mock(
        side_effect=lambda request, tool, args, unified=False: auth.execute_native_tool(
            tool, args if unified else tool.normalize_standalone_args(args), request
        )
    )
    extract = source_method(
        "kernel_api/middlewares/authentication.py", "AuthenticationMiddleware.extract_tool_name_from_path"
    )
    middleware = NS(extract_tool_name_from_path=extract, _handle_native_mcp=delegate)
    tool = registry.get_tool_registry().get(tool_name)
    standalone_args = dict(args)
    if "index_set_id" in standalone_args:
        standalone_args["index_set_id"] = str(standalone_args["index_set_id"])
    if tool.backend_derived_fields:
        standalone_args["bk_biz_ids"] = [args["bk_biz_id"]]
    standalone = request_factory(tool.backend_path.rstrip("/") + suffix, standalone_args)
    standalone.META["HTTP_X_BKAPI_PERMISSION_ACTION"] = "using_dashboard_mcp"
    aggregate = request_factory(
        "/api/v4/unified_mcp/execute_tool" + suffix, body={"tool_name": tool_name, "tool_args": args}
    )
    assert handle(middleware, standalone, "alice") == {"ok": True}
    assert handle(middleware, aggregate, "alice") == {"ok": True}
    assert [call.args[1].name for call in delegate.call_args_list] == [tool_name, tool_name]
    assert delegate.call_args_list[1].kwargs["unified"] is True
    expected_checks = 2 if tool_name == "search_rum_records" else 4
    assert io.iam.is_allowed.call_count + io.monitor.iam_client.is_allowed.call_count == expected_checks
    assert all(call.args == (tool_name, args) for call in io.dispatch.call_args_list)
    legacy.assert_not_called()


def test_middleware_preserves_exempt_space_discovery(monkeypatch, request_factory):
    for name in ("bkmonitor.iam", "bkmonitor.iam.action", "bkmonitor.iam.drf"):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    legacy = Mock(side_effect=AssertionError("exempt tool must not query permissions"))
    sys.modules["bkmonitor.iam.action"].get_action_by_id = legacy
    sys.modules["bkmonitor.iam.drf"].MCPPermission = legacy
    handle = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware._handle_mcp_auth",
        logger=logging.getLogger("test"),
        logging=logging,
        json=json,
        settings=settings,
        time=time,
        secrets=secrets,
        log_mcp_event=auth.log_mcp_event,
        log_mcp_tool_event=auth.log_mcp_tool_event,
        HttpResponseForbidden=HttpResponseForbidden,
    )
    extract = source_method(
        "kernel_api/middlewares/authentication.py", "AuthenticationMiddleware.extract_tool_name_from_path"
    )
    report = Mock()
    request = request_factory(
        "/api/v4/unified_mcp/execute_tool/",
        body={"tool_name": "search_spaces", "tool_args": {"space_name": "demo"}},
    )

    response = handle(NS(extract_tool_name_from_path=extract, _report_mcp_metric=report), request, "alice")

    assert response is None
    assert request.unified_mcp_permission_checked is True
    assert len(request.mcp_usage_event_id) == 32
    assert request.mcp_usage_tool == "search_spaces"
    assert request.mcp_usage_target_tool == ""
    report.assert_called_once()
    legacy.assert_not_called()


def test_middleware_keeps_facade_and_target_tool_separate(monkeypatch, request_factory):
    for name in ("bkmonitor.iam", "bkmonitor.iam.action", "bkmonitor.iam.drf"):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    legacy = Mock(side_effect=AssertionError("facade tool must not query permissions"))
    sys.modules["bkmonitor.iam.action"].get_action_by_id = legacy
    sys.modules["bkmonitor.iam.drf"].MCPPermission = legacy
    handle = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware._handle_mcp_auth",
        logger=logging.getLogger("test"),
        logging=logging,
        json=json,
        settings=settings,
        time=time,
        secrets=secrets,
        log_mcp_event=auth.log_mcp_event,
        log_mcp_tool_event=auth.log_mcp_tool_event,
        HttpResponseForbidden=HttpResponseForbidden,
    )
    extract = source_method(
        "kernel_api/middlewares/authentication.py", "AuthenticationMiddleware.extract_tool_name_from_path"
    )
    request = request_factory(
        "/api/v4/unified_mcp/lookup_tool_schema/",
        body={"tool_name": "search_logs"},
    )

    response = handle(NS(extract_tool_name_from_path=extract, _report_mcp_metric=Mock()), request, "alice")

    assert response is None
    assert request.mcp_usage_operation == request.mcp_usage_tool == "lookup_tool_schema"
    assert request.mcp_usage_target_tool == "search_logs"
    assert request.mcp_permission_source == "exempt"
    legacy.assert_not_called()


def test_middleware_closes_unified_tool_trace_with_http_status(request_factory, caplog):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    process_response = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware.process_response",
        time=time,
        logging=logging,
        log_mcp_tool_event=auth.log_mcp_tool_event,
    )
    request = request_factory()
    request.unified_mcp_operation = "execute_tool"
    request.unified_mcp_tool = "search_logs"
    request.unified_mcp_started_at = time.monotonic() - 0.01
    response = HttpResponse(status=403)

    assert process_response(NS(), request, response) is response
    record = caplog.records[-1].getMessage()
    assert record.startswith("MCP_TOOL: event=response_finished ")
    fields = json.loads(record.split(" ", 2)[2])
    assert fields["operation"] == "execute_tool" and fields["tool"] == "search_logs"
    assert fields["decision"] == "failed" and fields["status_code"] == 403
    assert fields["duration_ms"] >= 0


def test_middleware_emits_one_complete_usage_record(request_factory, caplog):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    process_response = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware.process_response",
        time=time,
        logging=logging,
        MCP_USAGE_SCHEMA_VERSION=1,
        log_mcp_tool_event=auth.log_mcp_tool_event,
        log_mcp_usage_event=auth.log_mcp_usage_event,
    )
    request = request_factory()
    request.META.update(
        HTTP_X_BK_REQUEST_FROM="knot",
        HTTP_X_BK_REQUEST_SOURCE="bkm-mcp-client",
        HTTP_X_REQUEST_ID="request-id-1",
        HTTP_X_BKAPI_REQUEST_ID="gateway-id-1",
    )
    request.mcp_usage_started_at = time.monotonic() - 0.01
    request.mcp_usage_event_id = "event-id-1"
    request.mcp_usage_app_code = "knot-app"
    request.mcp_usage_entry_point = "unified"
    request.mcp_usage_operation = "execute_tool"
    request.mcp_usage_tool = "search_logs"
    request.mcp_usage_target_tool = ""
    request.unified_mcp_tool = "search_logs"
    request.mcp_permission_action = "search_log_v2"
    request.mcp_permission_source = "native"
    request.biz_id = 2

    response = HttpResponse(status=200)
    assert process_response(NS(), request, response) is response

    records = [row.getMessage() for row in caplog.records if row.getMessage().startswith("MCP_USAGE:")]
    assert len(records) == 1
    fields = json.loads(records[0].split(" ", 2)[2])
    assert fields == {
        "action_id": "search_log_v2",
        "app_code": "knot-app",
        "authorization_source": "native",
        "bk_biz_id": "2",
        "checked_action_id": "search_log_v2",
        "decision": "succeeded",
        "duration_ms": fields["duration_ms"],
        "entry_point": "unified",
        "mcp_server_name": "bk-monitor-prod-unified",
        "method": "POST",
        "operation": "execute_tool",
        "path": "/api/v4/unified_mcp/execute_tool/",
        "request_event_id": "event-id-1",
        "request_from": "knot",
        "request_source": "bkm-mcp-client",
        "status_code": 200,
        "target_tool": "",
        "tenant_id": "system",
        "tool": "search_logs",
        "trace_id": request.mcp_trace_id,
        "usage_schema_version": 1,
        "username": "alice",
        "x_request_id": "request-id-1",
        "gateway_request_id": "gateway-id-1",
    }
    assert fields["duration_ms"] >= 0


def test_usage_record_does_not_report_denied_action_as_effective(request_factory, caplog):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    process_response = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware.process_response",
        time=time,
        logging=logging,
        MCP_USAGE_SCHEMA_VERSION=1,
        log_mcp_tool_event=auth.log_mcp_tool_event,
        log_mcp_usage_event=auth.log_mcp_usage_event,
    )
    request = request_factory()
    request.mcp_usage_started_at = time.monotonic()
    request.mcp_permission_action = "using_log_mcp"
    request.mcp_permission_source = "none"

    process_response(NS(), request, HttpResponse(status=403))

    record = next(row.getMessage() for row in caplog.records if row.getMessage().startswith("MCP_USAGE:"))
    fields = json.loads(record.split(" ", 2)[2])
    assert fields["action_id"] == ""
    assert fields["checked_action_id"] == "using_log_mcp"
    assert fields["authorization_source"] == "none"
    assert fields["decision"] == "failed"


def test_usage_record_clears_internal_permission_probe_from_exempt_facade(request_factory, caplog):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    process_response = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware.process_response",
        time=time,
        logging=logging,
        MCP_USAGE_SCHEMA_VERSION=1,
        log_mcp_tool_event=auth.log_mcp_tool_event,
        log_mcp_usage_event=auth.log_mcp_usage_event,
    )
    request = request_factory("/api/v4/unified_mcp/lookup_permissions/")
    request.mcp_usage_started_at = time.monotonic()
    request.mcp_usage_operation = "lookup_permissions"
    request.mcp_usage_tool = "lookup_permissions"
    request.mcp_usage_target_tool = "search_logs"
    request.mcp_permission_action = "search_log_v2"
    request.mcp_permission_source = "exempt"

    process_response(NS(), request, HttpResponse(status=200))

    record = next(row.getMessage() for row in caplog.records if row.getMessage().startswith("MCP_USAGE:"))
    fields = json.loads(record.split(" ", 2)[2])
    assert fields["operation"] == fields["tool"] == "lookup_permissions"
    assert fields["target_tool"] == "search_logs"
    assert fields["action_id"] == fields["checked_action_id"] == ""
    assert fields["authorization_source"] == "exempt"


def test_middleware_marks_wrapped_application_error_as_failed(request_factory, caplog):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    process_response = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware.process_response",
        time=time,
        logging=logging,
        log_mcp_tool_event=auth.log_mcp_tool_event,
    )
    request = request_factory()
    request.unified_mcp_operation = "execute_tool"
    request.unified_mcp_tool = "update_dashboard"
    request.unified_mcp_started_at = time.monotonic() - 0.01
    request.unified_mcp_response_failed = True
    request.unified_mcp_result_code = 400
    response = NS(status_code=200, data=None)

    assert process_response(NS(), request, response) is response
    record = caplog.records[-1].getMessage()
    fields = json.loads(record.split(" ", 2)[2])
    assert fields["decision"] == "failed"
    assert fields["status_code"] == 200
    assert fields["result_code"] == 400
    assert "data" not in fields


def test_strategy_update_preflight_rejects_late_issue_validation():
    events = []

    class CandidateStrategy:
        def __init__(self, **_kwargs):
            events.append("build")

        def convert(self):
            events.append("convert")

    class InvalidIssueConfig:
        def __init__(self, **_kwargs):
            pass

        def validate(self, _strategy):
            events.append("validate")
            raise ValidationError("invalid issue config")

    preflight = source_method(
        "kernel_api/resource/alert.py",
        "_validate_strategy_before_write",
        Strategy=CandidateStrategy,
        IssueConfig=InvalidIssueConfig,
    )

    with pytest.raises(ValidationError, match="invalid issue config"):
        preflight({"issue_config": {}})
    assert events == ["build", "convert", "validate"]


def test_native_discovery_keeps_unresolved_tool_without_old_grant(request_factory, io):
    request = request_factory()
    legacy = Mock()
    legacy.is_allowed_by_biz.return_value = False
    legacy.filter_space_list_by_action.return_value = []
    states = source_method("kernel_api/resource/unified_mcp.py", "_permission_state_by_action")
    lookup = source_method(
        "kernel_api/resource/unified_mcp.py",
        "LookupToolResource.perform_request",
        get_tool_registry=registry.get_tool_registry,
        get_permission_client=lambda: legacy,
        _permission_state_by_action=states,
        permission_state=auth.permission_state,
        get_request=lambda: request,
        ValidationError=ValidationError,
    )
    result = lookup(
        NS(), {"tool_name": "search_logs", "bk_biz_id": 2, "available_only": True, "page": 1, "page_size": 50}
    )
    assert [(tool["name"], tool["permission_state"]) for tool in result["tools"]] == [
        ("search_logs", "requires_resource")
    ]
    legacy.is_allowed_by_biz.assert_not_called()
    io.iam.is_allowed.assert_not_called()


def test_tool_lookup_requires_actions_on_the_same_space(monkeypatch, request_factory):
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    request = request_factory()
    permission = Mock()
    permission.filter_space_list_by_action.side_effect = lambda action: [
        {"bk_biz_id": 2 if action == "using_log_collection_mcp" else 3}
    ]
    states = source_method("kernel_api/resource/unified_mcp.py", "_permission_state_by_action")
    lookup = source_method(
        "kernel_api/resource/unified_mcp.py",
        "LookupToolResource.perform_request",
        get_tool_registry=registry.get_tool_registry,
        get_permission_client=lambda: permission,
        _permission_state_by_action=states,
        _legacy_tool_state=source_method("kernel_api/resource/unified_mcp.py", "_legacy_tool_state"),
        permission_state=auth.permission_state,
        get_request=lambda: request,
        ValidationError=ValidationError,
    )

    result = lookup(
        NS(),
        {
            "tool_name": "list_log_collectors",
            "available_only": True,
            "page": 1,
            "page_size": 50,
        },
    )

    assert result["tools"] == []


def test_lookup_permission_uses_native_instance_and_apply_guide(request_factory, io):
    request = request_factory()
    io.iam.is_allowed.return_value = False
    legacy = Mock(side_effect=AssertionError("legacy must not be evaluated"))
    states = source_method("kernel_api/resource/unified_mcp.py", "_permission_state_by_action")
    lookup = source_method(
        "kernel_api/resource/unified_mcp.py",
        "_mixed_permission_scopes",
        get_request=lambda: request,
        _permission_state_by_action=states,
        permission_state=auth.permission_state,
    )
    result = lookup(
        [registry.get_tool_registry().get("search_logs")],
        {
            "bk_biz_id": 2,
            "resource_context": {"index_set_id": 123},
            "include_apply_guide": True,
        },
        legacy,
    )
    assert result["authorized"] is False
    assert result["missing_permissions"][0]["action_id"] == "using_log_mcp"
    assert result["missing_permissions"][0]["fallback_permission"]["system_id"] == "bk_log_search"
    assert result["missing_permissions"][0]["resource"]["index_set_id"] == "123"
    assert result["missing_permissions"][0]["fallback_permission"]["apply_url"] == "https://iam.invalid/log-apply"
    assert result["missing_permissions"][0]["apply_url"] == "https://iam.invalid/monitor-apply"


@pytest.mark.parametrize(
    "api_name,tool_name",
    [
        ("log_search_index_set", "get_index_set_fields"),
        ("search_index_set_context", "search_index_set_context"),
        ("scene_fields", "get_scene_log_fields"),
    ],
)
def test_native_log_api_uses_new_instance_and_current_identity(monkeypatch, request_factory, api_name, tool_name):
    from bkmonitor.utils import request as request_utils

    instances = []

    class FakeAPI:
        def __init__(self):
            self.request = Mock()
            self.request.cacheless = Mock(return_value={"ok": True})
            self.legacy = Mock(return_value={"legacy": True})
            instances.append(self)

        def __call__(self, **kwargs):
            return self.legacy(**kwargs)

    pooled = FakeAPI()
    module = ModuleType("core.drf_resource")
    module.api = NS(log_search=NS(**{api_name: pooled}))
    monkeypatch.setitem(sys.modules, module.__name__, module)
    request = request_factory()
    monkeypatch.setattr(request_utils, "get_request", lambda **kwargs: request)
    assert auth.call_log_api(api_name, index_set_id=123) == {"legacy": True}
    assert len(instances) == 1
    request.native_mcp_tool = tool_name
    assert auth.call_log_api(api_name, index_set_id=123) == {"ok": True}
    instances[-1].request.cacheless.assert_called_once_with(
        index_set_id=123, bk_username="alice", bk_tenant_id="system"
    )
    assert len(instances) == 2
    pooled.request.assert_not_called()


def audit_records(caplog):
    prefix = "MCP_AUTH: event=permission_check "
    return [
        json.loads(record.getMessage()[len(prefix) :])
        for record in caplog.records
        if record.name == auth.__name__ and record.getMessage().startswith(prefix)
    ]


@pytest.mark.parametrize(
    "tool_name,args,native_action,legacy_action",
    [
        ("search_logs", log_args(), "search_log_v2", "using_log_mcp"),
        (
            "search_index_set_context",
            {
                "bk_biz_id": "2",
                "index_set_id": 123,
                "zero": True,
                "begin": "-10",
                "size": "10",
                "dtEventTimeStamp": "1788783672000",
                "serverIp": "localhost",
                "gseIndex": "12",
                "iterationIndex": "1",
            },
            "search_log_v2",
            "using_log_mcp",
        ),
        (
            "execute_range_query",
            {"bk_biz_id": "2", "start_time": "1", "end_time": "2", "promql": "test_metric"},
            "explore_metric_v2",
            "using_metrics_mcp",
        ),
        ("list_time_series_groups", {"bk_biz_id": "2"}, "explore_metric_v2", "using_metrics_mcp"),
        ("list_alerts", {"bk_biz_id": "2", "start_time": "1", "end_time": "2"}, "view_event_v2", "using_alarm_mcp"),
    ],
)
@pytest.mark.parametrize("native_allowed,legacy_allowed", [(True, True), (True, False), (False, True), (False, False)])
def test_mcp_first_fallback_matrix_and_english_logs(
    request_factory, io, caplog, tool_name, args, native_action, legacy_action, native_allowed, legacy_allowed
):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    io.iam.is_allowed.return_value = native_allowed
    io.monitor.iam_client.is_allowed.side_effect = lambda query: (
        legacy_allowed if query.action.id.startswith("using_") else native_allowed
    )
    request = request_factory()
    request.META["HTTP_X_BKAPI_PERMISSION_ACTION"] = "using_dashboard_mcp"
    tool = registry.get_tool_registry().get(tool_name)
    if native_allowed or legacy_allowed:
        assert auth.execute_native_tool(tool, args, request) == {"ok": True}
        io.dispatch.assert_called_once_with(tool_name, args)
    else:
        with pytest.raises(PermissionDenied):
            auth.execute_native_tool(tool, args, request)
        io.dispatch.assert_not_called()
    source = "legacy" if legacy_allowed else "native" if native_allowed else "none"
    assert request.mcp_permission_source == source
    assert request.mcp_permission_action == (legacy_action if legacy_allowed else native_action)
    checks = [record for record in audit_records(caplog) if record["decision"] == "checking"]
    assert [(row["phase"], row["action_id"]) for row in checks] == (
        [("legacy", legacy_action)] + ([] if legacy_allowed else [("native", native_action)])
    )
    assert all(row["bk_biz_id"] == "2" and row["username"] == "alice" for row in checks)
    assert len({row["trace_id"] for row in checks}) == 1 and checks[0]["trace_id"]
    assert any(row["phase"] == "final" and row["authorization_source"] == source for row in audit_records(caplog))
    assert all(record.getMessage().isascii() for record in caplog.records if record.name == auth.__name__)
    rows = audit_records(caplog)
    assert (rows[0]["phase"], rows[0]["decision"]) == ("route", "resolved")
    assert all(row["backend_path"] == tool.backend_path for row in rows)
    assert [(row["phase"], row["decision"]) for row in rows if row["phase"] == "execution"] == (
        [("execution", "started"), ("execution", "succeeded")]
        if native_allowed or legacy_allowed
        else [("execution", "aborted")]
    )
    assert next(i for i, row in enumerate(rows) if row["phase"] == "scope" and row["decision"] == "resolved") < next(
        i for i, row in enumerate(rows) if row["phase"] == "legacy"
    )
    io.monitor.is_allowed_by_biz.assert_not_called()


@pytest.mark.parametrize("phase", ["native", "legacy"])
def test_monitor_iam_error_is_not_a_denial_or_fallback_grant(request_factory, io, caplog, phase):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    calls = []

    def check(query):
        calls.append(query.action.id)
        if (phase == "native") == (not query.action.id.startswith("using_")):
            raise RuntimeError("private upstream response")
        return False

    io.monitor.iam_client.is_allowed.side_effect = check
    # This older wrapper would mask the error as False. It must not be used.
    io.monitor.is_allowed_by_biz.return_value = False
    with pytest.raises(auth.AuthorizationUnavailable):
        auth.execute_native_tool(
            registry.get_tool_registry().get("list_alerts"),
            {"bk_biz_id": "2", "start_time": "1", "end_time": "2"},
            request_factory(),
        )
    assert calls == ["using_alarm_mcp"] + (["view_event_v2"] if phase == "native" else [])
    assert any(row["phase"] == phase and row["decision"] == "error" for row in audit_records(caplog))
    assert "private upstream response" not in caplog.text
    io.dispatch.assert_not_called()
    io.monitor.is_allowed_by_biz.assert_not_called()


@pytest.mark.parametrize(
    "tool_name",
    [name for name in registry.NATIVE_PERMISSIONS if name.startswith("get_alert_")]
    + ["list_alerts", "get_strategy_snapshot", "get_strategy_detail"],
)
def test_alert_queries_have_explicit_native_and_legacy_actions(request_factory, io, tool_name):
    tool = registry.get_tool_registry().get(tool_name)
    assert tool.category == "alert"
    action = "view_rule_v2" if tool_name == "get_strategy_detail" else "view_event_v2"
    assert tool.native_permission["action_id"] == action
    assert tool.permission_payload()["action_id"] == "using_alarm_mcp"
    assert tool.permission_payload()["fallback_permission"]["action_id"] == action
    assert tool.permission_payload()["mode"] == "mcp_then_native"
    values = {
        "bk_biz_id": "2",
        "id": "123",
        "alert_id": "123",
        "start_time": "1",
        "end_time": "2",
        "fields": ["severity"],
    }
    args = {key: values[key] for key in tool.input_schema["required"]}
    auth.execute_native_tool(tool, args, request_factory())
    query = io.monitor.iam_client.is_allowed.call_args.args[0]
    assert query.action.id == action and query.resources[0].id == "2"
    if tool.native_permission.get("target_arg"):
        io.target_scope.assert_called_once_with(tool.native_permission, 2, args)
    else:
        io.target_scope.assert_not_called()
    io.dispatch.assert_called_once_with(tool_name, args)


@pytest.mark.parametrize(
    "tool_name", ["get_alert_info", "get_strategy_snapshot", "get_strategy_detail", "get_alert_events"]
)
def test_foreign_alert_or_strategy_cannot_use_legacy_fallback(monkeypatch, request_factory, io, caplog, tool_name):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    monkeypatch.setattr(auth, "_validate_alert_target", io.real_target_scope)
    module = ModuleType("kernel_api.resource.alert")
    module.ensure_alert_belongs_to_biz = source_method(
        "kernel_api/resource/alert.py",
        "ensure_alert_belongs_to_biz",
        AlertDocument=NS(get=lambda value: NS(event=NS(bk_biz_id=9))),
        ValidationError=ValidationError,
    )
    module.ensure_strategy_ids_belong_to_biz = source_method(
        "kernel_api/resource/alert.py",
        "ensure_strategy_ids_belong_to_biz",
        StrategyModel=NS(objects=NS(filter=lambda **kwargs: NS(values_list=lambda *args, **kwargs: []))),
        ValidationError=ValidationError,
    )
    monkeypatch.setitem(sys.modules, module.__name__, module)
    io.monitor.iam_client.is_allowed.side_effect = lambda query: True
    tool = registry.get_tool_registry().get(tool_name)
    args = {"bk_biz_id": "2", tool.native_permission["target_arg"]: "123"}
    with pytest.raises(ValidationError):
        auth.execute_native_tool(tool, args, request_factory())
    io.monitor.iam_client.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()
    assert not any(row["phase"] == "legacy" for row in audit_records(caplog))


@pytest.mark.parametrize("values", [[], ["9"], ["2", "9"], ["2", "2"], "2"])
def test_alert_business_array_cannot_expand_scope(request_factory, io, values):
    io.monitor.iam_client.is_allowed.side_effect = lambda query: True
    with pytest.raises(ValidationError):
        auth.execute_native_tool(
            registry.get_tool_registry().get("list_alerts"),
            {"bk_biz_id": "2", "bk_biz_ids": values, "start_time": "1", "end_time": "2"},
            request_factory(),
        )
    io.monitor.iam_client.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


@pytest.mark.parametrize(
    "function,resource_name", [("_list_alerts", "ListAlertResource"), ("_alert_top_n", "ListAlertTopNResource")]
)
def test_alert_dispatcher_derives_only_authorized_business(function, resource_name):
    backend = Mock(return_value={"ok": True})
    execute = source_method(
        "kernel_api/unified_mcp/dispatcher.py", function, **{resource_name: lambda: NS(request=backend)}
    )
    execute({"bk_biz_id": "2", "bk_biz_ids": ["9"]})
    assert backend.call_args.kwargs["bk_biz_ids"] == ["2"]


def test_alert_all_business_sentinel_is_not_a_single_space_permission(request_factory, io):
    with pytest.raises(ValidationError):
        auth.execute_native_tool(
            registry.get_tool_registry().get("list_alerts"),
            {"bk_biz_id": "-1", "start_time": "1", "end_time": "2"},
            request_factory(),
        )
    io.monitor.iam_client.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


def test_permission_probe_reports_legacy_success_without_missing_permissions(request_factory, io):
    io.iam.is_allowed.return_value = False
    io.monitor.iam_client.is_allowed.side_effect = lambda query: True
    result = auth.permission_state(
        registry.get_tool_registry().get("search_logs"), request_factory(), 2, {"index_set_id": 123}, True
    )
    assert result["authorized"] is True and result["state"] == "granted"
    assert result["native_authorized"] is None and result["legacy_authorized"] is True
    assert result["authorization_source"] == "legacy" and result["matched_action_id"] == "using_log_mcp"
    assert "apply_url" not in result
    io.iam.get_apply_url.assert_not_called()


@pytest.mark.parametrize(
    "mode", ["success", "denied", "iam_error", "legacy_iam_error", "query_error", "render_error", "invalid_args"]
)
def test_http_response_logs_match_execution_and_last_attempted_action(monkeypatch, request_factory, io, caplog, mode):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    render = Mock(return_value=b'{"result":true}')
    for module_name, class_name in [
        ("bkmonitor.views.renderers", "MonitorJSONRenderer"),
        ("kernel_api.adapters", "ApiRenderer"),
    ]:
        module = ModuleType(module_name)
        setattr(module, class_name, lambda: NS(render=render))
        monkeypatch.setitem(sys.modules, module_name, module)
    tool = registry.get_tool_registry().get("search_logs")
    args = log_args(query_string="private-query")
    expected_code = {"success": 200, "denied": 403, "invalid_args": 400}.get(mode, 503)
    if mode in {"denied", "legacy_iam_error"}:
        io.iam.is_allowed.return_value = False
    if mode == "iam_error":
        io.iam.is_allowed.side_effect = RuntimeError("private-upstream")
    if mode == "legacy_iam_error":
        io.monitor.iam_client.is_allowed.side_effect = RuntimeError("private-upstream")
    if mode == "query_error":
        io.dispatch.side_effect = RuntimeError("private-upstream")
    if mode == "render_error":
        render.side_effect = RuntimeError("private-upstream")
    if mode == "invalid_args":
        args["token"] = "private-token"
    handle = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware._handle_native_mcp",
        log_mcp_event=auth.log_mcp_event,
        logging=logging,
        HttpResponse=HttpResponse,
        JsonResponse=JsonResponse,
    )
    request, metric = request_factory(), Mock()
    response = handle(NS(_report_mcp_metric=metric), request, tool, args, unified=True)
    assert response.status_code == expected_code
    record = next(r for r in caplog.records if r.getMessage().startswith("MCP_AUTH: event=response_finished "))
    fields = json.loads(record.getMessage().split(" ", 2)[2])
    assert fields["status_code"] == expected_code and fields["entry_point"] == "unified"
    assert fields["trace_id"] == request.mcp_trace_id
    assert bool(fields["error_type"]) == (mode != "success")
    if mode == "legacy_iam_error":
        assert fields["action_id"] == metric.call_args.args[4] == "using_log_mcp"
    execution = [r["decision"] for r in audit_records(caplog) if r["phase"] == "execution"]
    assert ("succeeded" in execution) == (mode in {"success", "render_error"})
    assert ("started" in execution) == (mode in {"success", "render_error", "query_error"})
    assert not any(secret in caplog.text for secret in ("private-query", "private-token", "private-upstream"))


@pytest.mark.parametrize("method", ["GET", "POST", "FORM"])
def test_ingress_logs_do_not_dump_headers_or_parameters(request_factory, caplog, method):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    args = {"query_string": "private-query", "bk_app_secret": "private-secret"}
    request = request_factory(body=args, method=method)
    if method == "FORM":
        request = RequestFactory().post(request.path, args)
    user = NS(username="alice", tenant_id="system")
    request.META["HTTP_X_BKAPI_JWT"] = "private-jwt"
    jwt = NS(app={"app_code": "monitor"}, user={"username": "alice"}, validate=lambda: (True, ""))
    process = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware.process_view",
        settings=settings,
        secrets=secrets,
        BkJWTClient=lambda *args: jwt,
        auth=NS(authenticate=lambda **kwargs: user),
        DEFAULT_TENANT_ID="system",
        log_mcp_event=auth.log_mcp_event,
    )
    middleware = NS(
        use_apigw_auth=lambda request: True,
        get_apigw_public_keys=lambda: {},
        use_mcp_auth=lambda *args: True,
        _handle_mcp_auth=lambda *args, **kwargs: "handled",
    )
    assert process(middleware, request, NS()) == "handled"
    record = next(row.getMessage() for row in caplog.records if "event=request_received " in row.getMessage())
    fields = json.loads(record.split(" ", 2)[2])
    assert len(request.mcp_usage_event_id) == 32
    assert fields["request_event_id"] == request.mcp_usage_event_id
    assert not any(
        s in caplog.text for s in ("private-query", "private-secret", "private-jwt", "get_params", "post_params")
    )


@pytest.mark.parametrize("reason", ["invalid_jwt", "missing_tenant"])
def test_gateway_rejection_is_logged_without_token_or_exception_text(monkeypatch, request_factory, caplog, reason):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", True)
    request = request_factory()
    jwt = NS(
        app={"app_code": "monitor"},
        user={"username": "alice"},
        validate=lambda: (reason != "invalid_jwt", "private-jwt-error"),
    )
    process = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware.process_view",
        settings=settings,
        BkJWTClient=lambda *args: jwt,
        log_mcp_event=auth.log_mcp_event,
        logging=logging,
        HttpResponseForbidden=HttpResponseForbidden,
    )
    middleware = NS(
        use_apigw_auth=lambda request: True, get_apigw_public_keys=lambda: {}, use_mcp_auth=lambda *args: True
    )
    assert process(middleware, request, NS()).status_code == 403
    assert "event=gateway_auth_denied " in caplog.text and reason in caplog.text
    assert "private-jwt-error" not in caplog.text


@pytest.mark.parametrize("path", ["/api/v4/log_search/search_log/", "/api/v4/unified_mcp/execute_tool/"])
def test_routing_configuration_errors_are_logged_without_legacy_fallback(
    monkeypatch, request_factory, io, caplog, path
):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", ["unsupported"])
    for name, attr in [("bkmonitor.iam.action", "get_action_by_id"), ("bkmonitor.iam.drf", "MCPPermission")]:
        module = ModuleType(name)
        setattr(module, attr, Mock(side_effect=AssertionError("legacy must not be called")))
        monkeypatch.setitem(sys.modules, name, module)
    handle = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware._handle_mcp_auth",
        settings=settings,
        time=time,
        secrets=secrets,
        json=json,
        log_mcp_event=auth.log_mcp_event,
        log_mcp_tool_event=auth.log_mcp_tool_event,
        logging=logging,
        JsonResponse=JsonResponse,
        HttpResponseForbidden=HttpResponseForbidden,
    )
    extract = source_method(
        "kernel_api/middlewares/authentication.py", "AuthenticationMiddleware.extract_tool_name_from_path"
    )
    request = request_factory(path, {"tool_name": "search_logs", "tool_args": log_args()})
    assert handle(NS(extract_tool_name_from_path=extract), request, "alice").status_code == 503
    assert "event=routing_failed " in caplog.text and "ImproperlyConfigured" in caplog.text
    io.iam.is_allowed.assert_not_called()
    io.monitor.iam_client.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


@pytest.mark.parametrize("failure", ["exception", "invalid_response"])
def test_apply_guide_failure_is_logged_but_does_not_change_denial(request_factory, io, caplog, failure):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    io.iam.is_allowed.return_value = False
    if failure == "exception":
        io.iam.get_apply_url.side_effect = RuntimeError("private-apply-response")
    else:
        io.iam.get_apply_url.return_value = (False, "private-apply-response", "")
    request = request_factory()
    state = auth.permission_state(
        registry.get_tool_registry().get("search_logs"), request, 2, {"index_set_id": 123}, True
    )
    assert not state["authorized"] and state["apply_url"] == "https://iam.invalid/monitor-apply"
    assert "apply_url" not in state["fallback_permission"]
    assert "event=apply_guide_unavailable " in caplog.text and request.mcp_trace_id in caplog.text
    assert "private-apply-response" not in caplog.text


def test_log_format_is_ascii_single_line_and_bounded(request_factory, caplog):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    request = request_factory()
    request.user.username = "用户\nforged entry"
    auth.log_mcp_event("auth_begin", request, tool="x" * 300)
    record = caplog.records[-1].getMessage()
    assert record.startswith("MCP_AUTH: event=auth_begin ") and record.isascii() and "\n" not in record
    fields = json.loads(record.split(" ", 2)[2])
    assert len(fields["tool"]) == 256 and fields["username"] == request.user.username
    assert fields["trace_id"] == request.mcp_trace_id


def test_usage_log_uses_separate_prefix_and_same_trace(request_factory, caplog):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    request = request_factory()

    auth.log_mcp_usage_event("request_finished", request, request_from="knot", action_id="search_log_v2")

    record = caplog.records[-1].getMessage()
    assert record.startswith("MCP_USAGE: event=request_finished ") and record.isascii() and "\n" not in record
    fields = json.loads(record.split(" ", 2)[2])
    assert fields["request_from"] == "knot" and fields["action_id"] == "search_log_v2"
    assert fields["trace_id"] == request.mcp_trace_id


def test_tool_log_uses_separate_prefix_and_same_trace(request_factory, caplog):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    request = request_factory()

    auth.log_mcp_tool_event("request_received", request, operation="execute_tool", tool="search_logs")

    record = caplog.records[-1].getMessage()
    assert record.startswith("MCP_TOOL: event=request_received ") and record.isascii() and "\n" not in record
    fields = json.loads(record.split(" ", 2)[2])
    assert fields["operation"] == "execute_tool" and fields["tool"] == "search_logs"
    assert fields["trace_id"] == request.mcp_trace_id


@pytest.mark.parametrize(
    "tool_name,args",
    [
        ("get_index_set_fields", {"bk_biz_id": "2", "index_set_id": "123"}),
        ("search_logs", log_args(index_set_id="123", limit=1)),
        (
            "search_index_set_context",
            {
                "bk_biz_id": "2",
                "index_set_id": "123",
                "zero": "true",
                "begin": "0",
                "size": "2",
                "dtEventTimeStamp": "1000",
                "serverIp": "localhost",
                "gseIndex": "5",
                "iterationIndex": "1",
            },
        ),
        (
            "analyze_field",
            log_args(
                index_set_id="123",
                field_name="log",
                group_by="false",
                limit="20",
                conditions={
                    "field_list": [{"field_name": "log", "op": "eq", "value": ["False"]}],
                    "condition_list": [],
                },
            ),
        ),
        (
            "search_log_clustering_pattern",
            log_args(
                index_set_id="123",
                pattern_level="05",
                show_new_pattern="false",
                size=2,
            ),
        ),
    ],
)
@pytest.mark.parametrize("native_allowed,legacy_allowed", [(True, False), (False, True), (False, False)])
def test_standalone_log_wire_formats_use_same_permission_route(
    native_http, io, tool_name, args, native_allowed, legacy_allowed
):
    io.iam.is_allowed.return_value = native_allowed
    io.monitor.iam_client.is_allowed.side_effect = lambda query: legacy_allowed
    tool = registry.get_tool_registry().get(tool_name)
    original = json.loads(json.dumps(args))
    response, request = native_http(tool, args, unified=False)
    assert args == original  # The adapter must not rewrite caller-owned dictionaries.
    if not legacy_allowed:
        assert io.iam.is_allowed.call_args.args[0].resources[0].id == "123"
    else:
        io.iam.is_allowed.assert_not_called()
    assert request.mcp_permission_source == ("legacy" if legacy_allowed else "native" if native_allowed else "none")
    if native_allowed or legacy_allowed:
        assert response.status_code == 200
        normalized = io.dispatch.call_args.args[1]
        assert normalized["index_set_id"] == 123
        assert type(normalized["index_set_id"]) is int
        if tool_name == "analyze_field":
            assert normalized["group_by"] is False
            assert normalized["conditions"]["field_list"][0]["value"] == ["False"]
        if tool_name == "search_index_set_context":
            assert normalized["zero"] is True
        if tool_name == "search_log_clustering_pattern":
            assert normalized["show_new_pattern"] is False
    else:
        assert response.status_code == 403
        data = json.loads(response.content)["data"]
        assert data["native_authorized"] is False and data["legacy_authorized"] is False
        assert data["authorized"] is False
        assert data["resource"]["index_set_id"] == "123"
        assert data["fallback_permission"]["apply_url"] == "https://iam.invalid/log-apply"
        assert data["apply_url"] == "https://iam.invalid/monitor-apply"
        io.dispatch.assert_not_called()
    assert io.monitor.iam_client.is_allowed.call_args_list[0].args[0].action.id == "using_log_mcp"


@pytest.mark.parametrize(
    "value",
    [True, False, 1.5, 123.0, "123.0", "1e2", "0", "-1", "", "null", [], {}, pytest.param("9" * 5000, id="oversized")],
)
@pytest.mark.parametrize("unified", [False, True])
def test_invalid_log_identifier_never_reaches_iam(native_http, io, value, unified):
    response, _ = native_http(registry.get_tool_registry().get("search_logs"), log_args(index_set_id=value), unified)
    assert response.status_code == 400
    io.catalog.assert_not_called()
    io.iam.is_allowed.assert_not_called()
    io.monitor.iam_client.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


def test_standalone_adapter_uses_schema_not_tool_or_field_names():
    tool = replace(
        registry.get_tool_registry().get("search_logs"),
        name="unrelated_tool",
        category="other",
        input_schema={
            "properties": {
                "count": {"type": "integer"},
                "enabled": {"type": "boolean"},
                "criteria": {"type": "object"},
                "group_by": {"type": "array"},
                "label": {"type": "string"},
            }
        },
    )
    args = {
        "count": " +003 ",
        "enabled": "False",
        "criteria": "{}",
        "group_by": "false",
        "label": "123",
        "unknown": "true",
    }
    original = dict(args)
    normalized = tool.normalize_standalone_args(args)
    assert normalized == {**args, "count": 3, "enabled": False}
    assert args == original
    assert normalized is not args


@pytest.mark.parametrize(
    "field_type,value",
    [
        ("integer", "123.0"),
        ("integer", "1e2"),
        ("integer", 123.0),
        ("integer", True),
        ("boolean", "1"),
        ("boolean", "0"),
        ("boolean", "yes"),
        ("boolean", "on"),
        ("boolean", 1),
        ("boolean", 0),
    ],
)
def test_standalone_adapter_does_not_expose_broad_serializer_coercion(field_type, value):
    tool = replace(
        registry.get_tool_registry().get("search_logs"), input_schema={"properties": {"value": {"type": field_type}}}
    )
    result = tool.normalize_standalone_args({"value": value})
    assert result["value"] == value
    assert type(result["value"]) is type(value)


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_executor_requires_normalized_ids_regardless_of_transport(request_factory, io, method):
    tool = registry.get_tool_registry().get("get_index_set_fields")
    args = {"bk_biz_id": "2", "index_set_id": "123"}
    request = request_factory(tool.backend_path, args, method)
    with pytest.raises(ValidationError):
        auth.execute_native_tool(tool, args, request)
    io.catalog.assert_not_called()
    io.iam.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


@pytest.mark.parametrize("value", [False, "false", "False", "true"])
def test_standalone_metric_boolean_conversion_keeps_resource_restrictions(native_http, io, value):
    tool = registry.get_tool_registry().get("list_time_series_groups")
    response, request = native_http(tool, {"bk_biz_id": "2", "is_platform": value}, unified=False)
    assert request.method == "POST"
    if value == "true":
        assert response.status_code == 400
        io.monitor.iam_client.is_allowed.assert_not_called()
        io.dispatch.assert_not_called()
    else:
        assert response.status_code == 200
        assert io.dispatch.call_args.args[1]["is_platform"] is False


def test_unified_does_not_inherit_standalone_string_adaptation(native_http, io):
    response, _ = native_http(registry.get_tool_registry().get("search_logs"), log_args(index_set_id="123"), True)
    assert response.status_code == 400
    io.iam.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


@pytest.mark.parametrize("conditions", ["invalid-json", "{}", "[]", "null", '"nested-json"', {"bk_biz_id": "9"}])
@pytest.mark.parametrize("unified", [False, True])
def test_filter_requires_schema_object_without_json_string_decoding(native_http, io, conditions, unified):
    response, _ = native_http(
        registry.get_tool_registry().get("analyze_field"),
        log_args(index_set_id=123 if unified else "123", field_name="log", conditions=conditions),
        unified,
    )
    assert response.status_code == 400
    io.catalog.assert_not_called()
    io.iam.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


@pytest.mark.parametrize(
    "tool_name",
    [
        name
        for name in registry.NATIVE_PERMISSIONS
        if name.startswith("get_alert_") or name in {"list_alerts", "get_strategy_snapshot", "get_strategy_detail"}
    ],
)
@pytest.mark.parametrize("unified", [False, True])
@pytest.mark.parametrize("native_allowed,legacy_allowed", [(True, False), (False, True), (False, False)])
def test_alert_pilot_http_permission_matrix(
    native_http, io, caplog, tool_name, unified, native_allowed, legacy_allowed
):
    caplog.set_level(logging.INFO, logger=auth.__name__)
    io.monitor.iam_client.is_allowed.side_effect = lambda query: (
        legacy_allowed if query.action.id == "using_alarm_mcp" else native_allowed
    )
    tool = registry.get_tool_registry().get(tool_name)
    values = {
        "bk_biz_id": "2",
        "id": "123",
        "alert_id": "123",
        "fields": ["severity"],
        "start_time": "1",
        "end_time": "2",
    }
    args = {key: values[key] for key in tool.input_schema["required"]}
    if not unified and tool.backend_derived_fields:
        args["bk_biz_ids"] = ["2"]
    response, request = native_http(tool, args, unified)
    native_action = "view_rule_v2" if tool_name == "get_strategy_detail" else "view_event_v2"
    queries = [call.args[0] for call in io.monitor.iam_client.is_allowed.call_args_list]
    assert [query.action.id for query in queries] == ["using_alarm_mcp"] + ([] if legacy_allowed else [native_action])
    assert all(query.resources[0].id == "2" for query in queries)
    if tool.native_permission.get("target_arg"):
        io.target_scope.assert_called_once()
    else:
        io.target_scope.assert_not_called()
    source = "legacy" if legacy_allowed else "native" if native_allowed else "none"
    assert request.mcp_permission_source == source
    assert response.status_code == (200 if native_allowed or legacy_allowed else 403)
    if response.status_code == 403:
        data = json.loads(response.content)["data"]
        assert data["native_authorized"] is False and data["legacy_authorized"] is False
        assert (
            data["apply_url"]
            == data["fallback_permission"]["apply_url"]
            == data["legacy_permission"]["apply_url"]
            == "https://iam.invalid/monitor-apply"
        )
        io.dispatch.assert_not_called()
    else:
        assert "bk_biz_ids" not in io.dispatch.call_args.args[1]
    message = next(row.getMessage() for row in caplog.records if "event=response_finished " in row.getMessage())
    fields = json.loads(message.split(" ", 2)[2])
    assert fields["entry_point"] == ("unified" if unified else "standalone")
    assert fields["authorization_source"] == source


@pytest.mark.parametrize("unified", [False, True])
def test_http_permission_state_preserves_null_and_message_strings(monkeypatch, native_http, io, unified):
    state = {
        "state": "requires_resource",
        "authorized": False,
        "native_authorized": None,
        "legacy_authorized": None,
        "authorization_source": "none",
        "label": "False",
        "count": 0,
    }
    monkeypatch.setattr(auth, "permission_state", lambda *args, **kwargs: state)
    response, _ = native_http(registry.get_tool_registry().get("search_logs"), log_args(), unified)
    assert response.status_code == 403
    assert json.loads(response.content)["data"] == state
    io.dispatch.assert_not_called()


def test_permission_denied_keeps_drf_error_introspection():
    state = {"authorized": False, "native_authorized": None, "count": 0, "reasons": [{"label": "False"}]}
    denial = auth.MCPPermissionDenied(state)
    standard = PermissionDenied(state)
    assert denial.status_code == 403
    assert denial.get_codes() == standard.get_codes()
    assert denial.get_full_details() == standard.get_full_details()
    assert json.loads(json.dumps(denial.detail)) == state


@pytest.mark.parametrize("handler_kind", ["resource", "api"])
def test_global_exception_handlers_preserve_permission_state(handler_kind):
    import six
    from rest_framework.exceptions import APIException
    from rest_framework.response import Response

    from core.errors import Error, ErrorDetails
    from core.errors.common import DrfApiError

    state = {"state": "denied", "authorized": False, "native_authorized": None, "label": "False", "count": 0}
    denial = auth.MCPPermissionDenied(state)
    if handler_kind == "resource":
        handler = source_method(
            "core/drf_resource/exceptions.py",
            "custom_exception_handler",
            CsrfTokenMismatch=source_method(
                "core/drf_resource/exceptions.py", "CsrfTokenMismatch", PermissionDenied=PermissionDenied
            ),
            Error=Error,
            APIException=APIException,
            CsrfTokenMismatch=source_method(
                "core/drf_resource/exceptions.py", "CsrfTokenMismatch", PermissionDenied=PermissionDenied
            ),
            DrfApiError=DrfApiError,
            ErrorDetails=ErrorDetails,
            Response=Response,
        )
        response = handler(denial, {})
        assert response.status_code == 403
        assert response.data["data"] == state
        assert response.exception_instance is denial
    else:
        handler = source_method(
            "kernel_api/exceptions.py",
            "api_exception_handler",
            IGNORE_EXCEPTIONS=(ValidationError,),
            CONFIGMAP_WRITE_ERRORS=CONFIGMAP_WRITE_ERRORS,
            logger=Mock(),
            six=six,
            failed=source_method("bkmonitor/utils/common_utils.py", "failed", ErrorDetails=ErrorDetails),
            Response=Response,
        )
        response = handler(denial, {})
        # Preserve the API role's existing business-code envelope, not a new status convention.
        assert response.data["code"] == 403
        assert response.data["detail"] == state


def test_api_exception_handler_marks_unified_failure_on_request():
    import six
    from rest_framework.response import Response

    from core.errors import ErrorDetails

    handler = source_method(
        "kernel_api/exceptions.py",
        "api_exception_handler",
        IGNORE_EXCEPTIONS=(ValidationError,),
        CONFIGMAP_WRITE_ERRORS=CONFIGMAP_WRITE_ERRORS,
        logger=Mock(),
        six=six,
        failed=source_method("bkmonitor/utils/common_utils.py", "failed", ErrorDetails=ErrorDetails),
        Response=Response,
    )
    request = NS(unified_mcp_operation="execute_tool")
    drf_request = NS(_request=request)

    response = handler(ValidationError("must not be copied"), {"request": drf_request})

    assert response.data["code"] == 400
    assert request.unified_mcp_response_failed is True
    assert request.unified_mcp_result_code == 400
    assert "must not be copied" not in vars(request).values()
    assert not hasattr(drf_request, "unified_mcp_response_failed")


def test_log_context_zero_false_begin_zero_does_not_query():
    fetch = Mock(return_value=Mock())
    search_context = source_method(
        "../bklog/apps/log_search/handlers/search/search_handlers_esquery.py",
        "SearchHandler.search_context",
        Scenario=NS(ES="es"),
        IndicesOptimizerContextTail=lambda *args, **kwargs: NS(index=[]),
        StorageClusterRecord=NS(objects=NS(none=lambda: None)),
    )
    result = search_context(
        NS(
            scenario_id="log",
            indices=[],
            dtEventTimeStamp=None,
            zero=False,
            start=0,
            fetch_esquery_method=fetch,
        )
    )
    assert result == {"list": []}
    fetch.return_value.assert_not_called()


def test_log_context_schema_describes_per_direction_window():
    tool = registry.get_tool_registry().get("search_index_set_context")
    assert "2*size" in tool.description
    assert "2*size" in tool.input_schema["properties"]["size"]["description"]
    assert "zero=false" in tool.input_schema["properties"]["begin"]["description"]
    for name in ("zero", "begin"):
        assert "begin=0 returns an empty list" in tool.input_schema["properties"][name]["description"]


@pytest.mark.parametrize("filename", ["log_mcp.yaml", "metrics_mcp.yaml", "alert_mcp.yaml"])
def test_source_schema_defaults_match_declared_types(filename):
    document = yaml.safe_load((registry._catalog_root() / filename).read_text())

    def check(schema):
        if "default" in schema:
            assert not list(Draft7Validator(schema).iter_errors(schema["default"])), schema
        for value in schema.get("properties", {}).values():
            check(value)
        if isinstance(schema.get("items"), dict):
            check(schema["items"])

    for path_item in document["paths"].values():
        for operation in path_item.values():
            if isinstance(operation, dict) and "operationId" in operation:
                check(registry._extract_input_schema(operation))


def test_unified_resource_reuses_original_route_permission_native_first(request_factory, io):
    request = request_factory()
    perform = source_method(
        "kernel_api/resource/unified_mcp.py",
        "ExecuteToolResource.perform_request",
        normalize_biz_id_arg=auth.normalize_biz_id_arg,
        get_tool_registry=registry.get_tool_registry,
        get_request=lambda **kwargs: request,
        execute_native_tool=auth.execute_native_tool,
    )

    result = perform(NS(), {"tool_name": "list_log_collectors", "tool_args": {"bk_biz_id": "2"}})

    assert result["data"] == {"ok": True}
    query = io.monitor.iam_client.is_allowed.call_args.args[0]
    assert query.action.id == "view_business_v2"
    io.dispatch.assert_called_once_with("list_log_collectors", {"bk_biz_id": "2"})

    io.monitor.iam_client.is_allowed.side_effect = lambda query: query.action.id == "using_log_collection_mcp"
    io.dispatch.reset_mock()
    result = perform(NS(), {"tool_name": "list_log_collectors", "tool_args": {"bk_biz_id": "2"}})
    assert result["data"] == {"ok": True}
    assert [call.args[0].action.id for call in io.monitor.iam_client.is_allowed.call_args_list[-2:]] == [
        "view_business_v2",
        "using_log_collection_mcp",
    ]


def test_unified_resource_requires_and_routes_explicit_confirmation(request_factory, io):
    request = request_factory()
    perform = source_method(
        "kernel_api/resource/unified_mcp.py",
        "ExecuteToolResource.perform_request",
        normalize_biz_id_arg=auth.normalize_biz_id_arg,
        get_tool_registry=registry.get_tool_registry,
        get_request=lambda **kwargs: request,
        Draft7Validator=Draft7Validator,
        ValidationError=ValidationError,
        get_permission_client=lambda: Mock(),
        execute_native_tool=auth.execute_native_tool,
        dispatch_tool=io.dispatch,
    )
    dashboard_args = {"bk_biz_id": "2", "configs": {"grafana/demo.json": "{}"}}

    with pytest.raises(ValidationError, match="confirm"):
        perform(NS(), {"tool_name": "create_dashboard", "tool_args": dashboard_args})
    io.dispatch.assert_not_called()

    perform(NS(), {"tool_name": "create_dashboard", "tool_args": {**dashboard_args, "confirm": True}})
    io.dispatch.assert_called_once_with("create_dashboard", dashboard_args)

    io.dispatch.reset_mock()
    shield_args = {"bk_biz_id": "2", "id": ["1"], "confirm": True}
    perform(NS(), {"tool_name": "disable_alarm_shield", "tool_args": shield_args})
    io.dispatch.assert_called_once_with("disable_alarm_shield", shield_args)


def test_unified_resource_preserves_exempt_space_discovery(request_factory):
    request = request_factory()
    dispatch = Mock(return_value={"ok": True})
    perform = source_method(
        "kernel_api/resource/unified_mcp.py",
        "ExecuteToolResource.perform_request",
        normalize_biz_id_arg=auth.normalize_biz_id_arg,
        get_tool_registry=registry.get_tool_registry,
        get_request=lambda **kwargs: request,
        Draft7Validator=Draft7Validator,
        ValidationError=ValidationError,
        get_permission_client=lambda: (_ for _ in ()).throw(AssertionError("permission must not be queried")),
        execute_native_tool=auth.execute_native_tool,
        dispatch_tool=dispatch,
    )

    result = perform(NS(), {"tool_name": "search_spaces", "tool_args": {"space_name": "demo"}})

    assert result["data"] == {"ok": True}
    dispatch.assert_called_once_with("search_spaces", {"space_name": "demo"})


def test_unified_resource_rejects_private_mcp_tool_as_unknown():
    perform = source_method(
        "kernel_api/resource/unified_mcp.py",
        "ExecuteToolResource.perform_request",
        normalize_biz_id_arg=auth.normalize_biz_id_arg,
        get_tool_registry=registry.get_tool_registry,
        ValidationError=ValidationError,
    )

    with pytest.raises(ValidationError, match="unknown unified MCP tool"):
        perform(NS(), {"tool_name": "search_openclaw_spans", "tool_args": {}})


def test_unified_resource_cannot_reuse_legacy_checked_flag(request_factory, io):
    request = request_factory()
    io.iam.is_allowed.return_value = False
    legacy = Mock(side_effect=AssertionError("legacy permission must not be called"))
    perform = source_method(
        "kernel_api/resource/unified_mcp.py",
        "ExecuteToolResource.perform_request",
        normalize_biz_id_arg=auth.normalize_biz_id_arg,
        get_tool_registry=registry.get_tool_registry,
        Draft7Validator=Draft7Validator,
        ValidationError=ValidationError,
        get_request=lambda **kwargs: request,
        get_permission_client=legacy,
        execute_native_tool=auth.execute_native_tool,
    )
    with pytest.raises(PermissionDenied):
        perform(NS(), {"tool_name": "search_logs", "tool_args": log_args()})
    legacy.assert_not_called()
    io.dispatch.assert_not_called()


@pytest.fixture
def direct_gateway(monkeypatch, request_factory, native_http, io):
    """Exercise the real process_view -> MCP handler -> executor chain without a server marker."""
    for name, value in [
        ("AIDEV_AGENT_MCP_REQUEST_HEADER_VALUE", "mcp-client"),
        ("AIDEV_AGENT_MCP_REQUEST_AGENT_CODE", "mcp-app"),
    ]:
        monkeypatch.setattr(settings, name, value, raising=False)
    for name, attr in [("bkmonitor.iam.action", "get_action_by_id"), ("bkmonitor.iam.drf", "MCPPermission")]:
        module = ModuleType(name)
        setattr(module, attr, Mock(side_effect=AssertionError("old MCP action selection must not run")))
        monkeypatch.setitem(sys.modules, name, module)
    common = dict(
        settings=settings,
        logger=logging.getLogger(__name__),
        json=json,
        time=time,
        secrets=secrets,
        logging=logging,
        HttpResponseForbidden=HttpResponseForbidden,
        JsonResponse=JsonResponse,
        log_mcp_event=auth.log_mcp_event,
        log_mcp_tool_event=auth.log_mcp_tool_event,
    )
    handle = source_method(
        "kernel_api/middlewares/authentication.py", "AuthenticationMiddleware._handle_mcp_auth", **common
    )
    execute = source_method(
        "kernel_api/middlewares/authentication.py",
        "AuthenticationMiddleware._handle_native_mcp",
        HttpResponse=HttpResponse,
        **common,
    )
    recognize = source_method(
        "kernel_api/middlewares/authentication.py", "AuthenticationMiddleware.use_mcp_auth", settings=settings
    )
    extract = source_method(
        "kernel_api/middlewares/authentication.py", "AuthenticationMiddleware.extract_tool_name_from_path"
    )
    ordinary = Mock(return_value=True)

    def run(
        tool_name="search_logs",
        args=None,
        *,
        marker=False,
        verified=True,
        valid_jwt=True,
        gateway=True,
        bearer=False,
        path=None,
        method=None,
        username="alice",
        user_name="alice",
        authenticated=True,
        user_tenant="system",
        tenant_header=None,
        app_code="ordinary-cli-app",
        app_verified=False,
        app_scope_allowed=True,
        spoof_headers=False,
        missing_claim=None,
        jwt_factory=None,
        raw_jwt=None,
        script_name="",
        api_token_expected=False,
    ):
        tool = registry.get_tool_registry().get(tool_name)
        request = request_factory(
            path or tool.backend_path, args if args is not None else log_args(), method or tool.backend_method
        )
        if not gateway:
            del request.jwt
        if script_name:
            request.path = script_name.rstrip("/") + request.path
        if not marker:
            request.META.pop("HTTP_X_BKAPI_MCP_SERVER_NAME", None)
        if bearer:
            request.META["HTTP_AUTHORIZATION"] = "Bearer synthetic-personal-token"
        request.META["HTTP_X_BKAPI_REQUEST_ID"] = "gateway-request-test"
        if tenant_header is not None:
            request.META["HTTP_X_BK_TENANT_ID"] = tenant_header
        if raw_jwt is not None:
            request.META["HTTP_X_BKAPI_JWT"] = raw_jwt
        if spoof_headers:
            request.META.update(
                HTTP_BK_APP_CODE="spoofed-app", HTTP_BK_USERNAME="admin", HTTP_X_BKAPI_PERMISSION_ACTION="forged_action"
            )
        ordinary.reset_mock()
        ordinary.return_value = app_scope_allowed
        user = request.user
        user.username, user.tenant_id, user.is_authenticated = user_name, user_tenant, authenticated
        claims = {"username": username, "verified": verified}
        jwt = NS(
            is_valid=valid_jwt,
            app={"app_code": app_code, "verified": app_verified},
            user=claims,
            validate=lambda: (valid_jwt, "invalid JWT"),
        )
        if missing_claim == "app_code":
            jwt.app.pop("app_code")
        if missing_claim == "username":
            jwt.user.pop("username")
        permission = Mock()
        permission.is_allowed_by_biz.side_effect = lambda biz, action, **kw: (
            True
            if io.monitor.iam_client.is_allowed(NS(action=NS(id=action)))
            else (_ for _ in ()).throw(PermissionDenied("MCP permission denied"))
        )
        perform = source_method(
            "kernel_api/resource/unified_mcp.py",
            "ExecuteToolResource.perform_request",
            normalize_biz_id_arg=auth.normalize_biz_id_arg,
            get_tool_registry=registry.get_tool_registry,
            get_request=lambda **kw: request,
            Draft7Validator=Draft7Validator,
            ValidationError=ValidationError,
            get_permission_client=lambda: permission,
            execute_native_tool=auth.execute_native_tool,
            dispatch_tool=io.dispatch,
        )
        module = ModuleType("kernel_api.resource.unified_mcp")
        module.ExecuteToolResource = lambda: NS(perform_request=lambda data: perform(NS(), data))
        monkeypatch.setitem(sys.modules, module.__name__, module)
        process = source_method(
            "kernel_api/middlewares/authentication.py",
            "AuthenticationMiddleware.process_view",
            BkJWTClient=jwt_factory or (lambda *a: jwt),
            DEFAULT_TENANT_ID="system",
            auth=NS(authenticate=lambda **kw: user),
            is_match_api_token=ordinary,
            get_admin_username=lambda *a: "admin",
            get_backend_username=lambda **kw: "admin",
            **common,
        )
        middleware = NS(
            use_apigw_auth=lambda req: gateway,
            get_apigw_public_keys=lambda: {},
            use_mcp_auth=recognize,
            use_api_token_auth=lambda req: "HTTP_AUTHORIZATION" in req.META,
            _handle_api_token_auth=(
                Mock(return_value=HttpResponse(status=204))
                if api_token_expected
                else Mock(side_effect=AssertionError("gateway identity must not become an API token"))
            ),
            extract_tool_name_from_path=extract,
            _report_mcp_metric=Mock(),
        )
        middleware._handle_native_mcp = lambda *a, **kw: execute(middleware, *a, **kw)
        middleware._handle_mcp_auth = lambda *a, **kw: handle(middleware, *a, **kw)
        response = process(middleware, request, NS())
        return response, request, permission, ordinary

    return run


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("unified", [False, True])
def test_remark_denied_never_dispatches(monkeypatch, direct_gateway, io, native, unified):
    if not native:
        monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    io.iam.is_allowed.return_value = False
    name = "set_log_clustering_remark"
    args = {
        "bk_biz_id": 2,
        "index_set_id": 123,
        "signature": "s",
        "origin_pattern": None,
        "groups": {},
        "remark": "first",
        "confirm": True,
    }
    body = {"tool_name": name, "tool_args": args} if unified else args
    path = "/api/v4/unified_mcp/execute_tool/" if unified else None
    response, _, _, ordinary = direct_gateway(name, body, marker=True, path=path)
    assert response.status_code == 403
    ordinary.assert_not_called()
    io.dispatch.assert_not_called()


@pytest.mark.parametrize(
    "index_data", [{"is_group": True}, {"is_platform_index": True}, {"space_uid": "bkcc__3", "bk_biz_id": 3}]
)
def test_remark_permission_probe_rejects_unsupported_index_even_with_mcp_access(request_factory, io, index_data):
    io.monitor.iam_client.is_allowed.side_effect = lambda query: True
    io.catalog.return_value = [{**io.catalog.return_value[0], **index_data}]
    tool = registry.get_tool_registry().get("delete_log_clustering_remark")
    with pytest.raises((PermissionDenied, ValidationError)):
        auth.permission_state(tool, request_factory(), 2, {"index_set_id": 123})
    io.monitor.iam_client.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("unified", [False, True])
@pytest.mark.parametrize("action", ["set", "update", "delete"])
@pytest.mark.parametrize("confirm", [True, False, "true", None])
def test_remark_gateway_checks_permission_and_dispatches_once(
    monkeypatch, direct_gateway, io, native, unified, action, confirm
):
    if not native:
        monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
        io.monitor.iam_client.is_allowed.side_effect = None
        io.monitor.iam_client.is_allowed.return_value = True
    name = f"{action}_log_clustering_remark"
    args = {"bk_biz_id": 2, "index_set_id": 123, "signature": "s", "origin_pattern": None, "groups": {}}
    if confirm is not None:
        args["confirm"] = confirm
    if action != "set":
        args["create_time"] = 1000
    if action == "update":
        args.update(old_remark="first", new_remark="next")
    else:
        args["remark"] = "first"
    body = {"tool_name": name, "tool_args": args} if unified else args
    path = "/api/v4/unified_mcp/execute_tool/" if unified else None
    response, request, permission, ordinary = direct_gateway(name, body, marker=unified, path=path)
    ordinary.assert_not_called()
    if confirm is not True:
        assert response.status_code == 400
        io.dispatch.assert_not_called()
        return
    assert response.status_code == 200
    io.dispatch.assert_called_once_with(name, {**args, "bk_biz_id": "2"})
    if native:
        assert request.mcp_permission_action == "search_log_v2"
        assert io.iam.is_allowed.call_args.args[0].resources[0].id == "123"
    else:
        permission.is_allowed_by_biz.assert_called_once_with(2, "using_log_mcp", raise_exception=True)


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize(
    "filters,status",
    [
        ({}, 200),
        ({"log_access_type": ["linux"]}, 200),
        ({"log_access_type": ["linux", "bkdata"]}, 200),
        ({"log_access_type": ["unknown"]}, 400),
        ({"unknown_parameter": "value"}, 400),
    ],
)
def test_direct_collector_query_retains_declared_array_values(monkeypatch, direct_gateway, io, native, filters, status):
    name = "list_log_collectors"
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [name] if native else [])
    io.monitor.iam_client.is_allowed.side_effect = None
    io.monitor.iam_client.is_allowed.return_value = True

    response, _, _, ordinary = direct_gateway(name, {"bk_biz_id": "2", **filters})

    assert response.status_code == status
    ordinary.assert_not_called()
    if status == 200:
        io.dispatch.assert_called_once_with(name, {"bk_biz_id": "2", **filters})
    else:
        io.dispatch.assert_not_called()


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("owner,status", [(2, 200), (3, 400)])
def test_direct_sql_checks_bkbase_ownership(
    monkeypatch, direct_gateway, io, bkbase_table_lookup, native, owner, status
):
    import sqlparse
    from sqlparse import sql as sql_nodes
    from sqlparse import tokens as sql_tokens

    name = "execute_sql_query"
    table_id = "synthetic.result_table"
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [name] if native else [])
    io.monitor.iam_client.is_allowed.side_effect = None
    io.monitor.iam_client.is_allowed.return_value = True
    bkbase_table_lookup.get_table.return_value = {"result_table_id": table_id, "bk_biz_id": owner}
    guard = source_method(
        "kernel_api/resource/metrics.py",
        "ensure_sql_reads_declared_table",
        sqlparse=sqlparse,
        sql_nodes=sql_nodes,
        sql_tokens=sql_tokens,
        serializers=serializers,
    )
    metrics_module = ModuleType("kernel_api.resource.metrics")
    metrics_module.ensure_bkbase_result_table_belongs_to_biz = bkbase_table_lookup.validate
    metrics_module.ensure_sql_reads_declared_table = guard
    monkeypatch.setitem(sys.modules, metrics_module.__name__, metrics_module)
    sql_resource = Mock(return_value=NS(request=Mock(return_value={"list": []})))
    execute = source_method(
        "kernel_api/unified_mcp/dispatcher.py",
        "_bkbase_sql",
        ensure_bkbase_result_table_belongs_to_biz=bkbase_table_lookup.validate,
        ensure_sql_reads_declared_table=guard,
        ExecuteSQLQueryResource=sql_resource,
    )
    io.dispatch.side_effect = lambda _, args: execute(args)
    args = {
        "bk_biz_id": "2",
        "table_id": table_id,
        "sql": "SELECT * FROM synthetic.result_table",
        "start_time": "1710000000000",
        "end_time": "1710000060000",
    }
    response, _, _, ordinary = direct_gateway(name, args, bearer=True)
    assert response.status_code == status, response.content
    ordinary.assert_not_called()
    if status == 200:
        sql_resource.assert_called_once_with()
    else:
        sql_resource.assert_not_called()


def test_sql_catalog_describes_bkbase_discovery_limit():
    catalog = registry.get_tool_registry()
    schema = catalog.get("execute_sql_query").schema_payload(catalog.catalog_version)

    assert schema["permission"]["fallback_permission"]["target_kind"] == "bkbase_result_table"
    assert schema["prerequisites"][0]["tool"] == "list_result_tables"
    assert "scenario_id=bkdata" in schema["prerequisites"][0]["condition"]
    assert any("ES" in guideline and "关联空间" in guideline for guideline in schema["guidelines"])


@pytest.mark.parametrize("marker", [False, True])
@pytest.mark.parametrize("bearer", [False, True])
@pytest.mark.parametrize(
    "mcp_allowed,native_allowed,status", [(True, False, 200), (False, True, 200), (False, False, 403)]
)
def test_direct_gateway_permission_matrix(direct_gateway, io, marker, bearer, mcp_allowed, native_allowed, status):
    io.monitor.iam_client.is_allowed.side_effect = None
    io.monitor.iam_client.is_allowed.return_value = mcp_allowed
    io.iam.is_allowed.return_value = native_allowed
    response, request, _, ordinary = direct_gateway(marker=marker, bearer=bearer)
    assert response.status_code == status
    assert io.dispatch.call_count == (1 if status == 200 else 0)
    assert io.iam.is_allowed.call_count == (0 if mcp_allowed else 1)
    assert request.mcp_usage_entry_point == "standalone"
    assert request.mcp_usage_tool == "search_logs"
    ordinary.assert_not_called()


@pytest.mark.parametrize(
    "reason", ["invalid_jwt", "unverified_user", "no_gateway", "tenant", "foreign_index", "iam_error"]
)
def test_direct_gateway_fails_closed(monkeypatch, direct_gateway, io, reason):
    if reason == "tenant":
        monkeypatch.setattr(tenant, "is_biz_in_tenant", lambda *args: False)
    if reason == "foreign_index":
        io.catalog.return_value = []
    if reason == "iam_error":
        io.monitor.iam_client.is_allowed.side_effect = RuntimeError("private IAM error")
    response, _, _, ordinary = direct_gateway(
        valid_jwt=reason != "invalid_jwt", verified=reason != "unverified_user", gateway=reason != "no_gateway"
    )
    assert response.status_code in {400, 403, 503}
    io.dispatch.assert_not_called()
    io.iam.is_allowed.assert_not_called()
    ordinary.assert_not_called()


@pytest.mark.parametrize("allowed", [False, True])
def test_direct_gateway_without_native_fallback_still_checks_mcp(monkeypatch, direct_gateway, io, allowed):
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    io.monitor.iam_client.is_allowed.side_effect = None
    io.monitor.iam_client.is_allowed.return_value = allowed
    response, request, permission, ordinary = direct_gateway()
    assert response.status_code == (200 if allowed else 403)
    permission.is_allowed_by_biz.assert_called_once_with(2, "using_log_mcp", raise_exception=True)
    io.iam.is_allowed.assert_not_called()
    assert io.dispatch.call_count == int(allowed)
    assert request.unified_mcp_permission_checked is False
    ordinary.assert_not_called()


@pytest.mark.parametrize("native_enabled", [False, True])
def test_direct_gateway_passes_platform_permission_error_through(monkeypatch, direct_gateway, io, native_enabled):
    from core.errors.iam import PermissionDeniedError

    denial = PermissionDeniedError(
        context={"action_name": "MCP 日志查询"},
        data={"apply_url": "https://iam.invalid/apply", "raw": "private-upstream"},
        extra={"permission": {"system_id": "bk_monitorv3", "actions": [{"id": "using_log_mcp"}]}},
    )
    if native_enabled:
        io.dispatch.side_effect = denial
    else:
        # 未启用原生权限时走 Permission.is_allowed_by_biz(raise_exception=True)，其拒绝异常不是 DRF 异常。
        monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
        io.monitor.iam_client.is_allowed.side_effect = denial
    response, request, permission, ordinary = direct_gateway()

    body = json.loads(response.content)
    assert response.status_code == body["code"] == 403
    assert body["message"] == "当前用户无 [MCP 日志查询] 权限"
    assert body["data"] == {
        "error_type": "PermissionDeniedError",
        "error_code": 9900403,
        "request_id": "gateway-request-test",
        "apply_url": "https://iam.invalid/apply",
        "permission": {"system_id": "bk_monitorv3", "actions": [{"id": "using_log_mcp"}]},
    }
    assert "private-upstream" not in response.content.decode()
    assert io.dispatch.call_count == int(native_enabled)
    ordinary.assert_not_called()


@pytest.mark.parametrize("native_enabled", [False, True])
@pytest.mark.parametrize(
    "error,status",
    [
        ("bkapi", 500),
        ("uq_syntax", 500),
        ("uq_client_error", 400),
        ("legacy_success_status", 500),
        ("upstream_timeout", 504),
        ("unexpected", 503),
    ],
)
def test_direct_gateway_business_errors_keep_message_without_upstream_body(
    monkeypatch, direct_gateway, io, native_enabled, error, status
):
    import requests

    from core.errors import Error
    from core.errors.api import BKAPIError

    class LegacySuccessStatusError(Error):
        status_code = 200
        code = 3300999
        message_tpl = "历史业务错误"

    if not native_enabled:
        monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
        io.monitor.iam_client.is_allowed.side_effect = None
        io.monitor.iam_client.is_allowed.return_value = True
    uq_client_error = BKAPIError("unify-query", "http://private-uq/query/ts/raw", "parse [ee_metric] failed")
    # query_uq 把 UQ 的 4xx 拒绝标记为调用方参数问题。
    uq_client_error.status_code = 400
    io.dispatch.side_effect = {
        "bkapi": BKAPIError("bk_log", "/private/url/", {"code": 1, "message": "索引集不存在", "raw": "private"}),
        # MCP 专用 UQ 读取器把上游非 200 响应截断为字符串后抛出 BKAPIError。
        "uq_syntax": BKAPIError("unify-query", "http://private-uq/query/ts/raw", "query_string parse error"),
        "uq_client_error": uq_client_error,
        "legacy_success_status": LegacySuccessStatusError(),
        "upstream_timeout": requests.Timeout("read timeout http://private-uq/query/ts/raw"),
        "unexpected": RuntimeError("private-upstream"),
    }[error]
    response, _, _, ordinary = direct_gateway()

    body = json.loads(response.content)
    assert response.status_code == body["code"] == status
    content = response.content.decode()
    assert body["data"]["error_type"] == type(io.dispatch.side_effect).__name__
    assert body["data"]["request_id"] == "gateway-request-test"
    if error in {"unexpected", "upstream_timeout"}:
        assert set(body["data"]) == {"error_type", "request_id"}
        assert type(io.dispatch.side_effect).__name__ in body["message"]
        assert "request_id=gateway-request-test" in body["message"]
        assert not any(secret in content for secret in ("private-upstream", "private-uq"))
    else:
        assert set(body["data"]) == {"error_type", "error_code", "request_id"}
        expected = {
            "bkapi": "索引集不存在",
            "uq_syntax": "query_string parse error",
            "uq_client_error": "parse [ee_metric] failed",
        }.get(error, "历史业务错误")
        assert expected in body["message"]
        assert not any(secret in content for secret in ('"raw"', "/private/url/", "private-uq"))
    ordinary.assert_not_called()


@pytest.mark.parametrize("native_enabled", [False, True])
@pytest.mark.parametrize(
    "detail,expected",
    [
        (
            {"time_span": ["Query time span exceeds the limit. The limit is 86400 seconds."]},
            "time_span: Query time span exceeds the limit. The limit is 86400 seconds.",
        ),
        (
            {"reason": "result_too_large", "max_response_bytes": 1000, "message": "查询结果过大，请缩短时间范围"},
            "查询结果过大，请缩短时间范围",
        ),
    ],
)
def test_direct_gateway_guard_errors_put_reason_in_message(
    monkeypatch, direct_gateway, io, native_enabled, detail, expected
):
    if not native_enabled:
        monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
        io.monitor.iam_client.is_allowed.side_effect = None
        io.monitor.iam_client.is_allowed.return_value = True
    io.dispatch.side_effect = ValidationError(detail)
    response, _, _, ordinary = direct_gateway()

    body = json.loads(response.content)
    assert response.status_code == body["code"] == 400
    assert body["message"] == f"MCP request validation failed: {expected}"
    assert body["data"] == json.loads(json.dumps(ValidationError(detail).detail))
    ordinary.assert_not_called()


def test_unregistered_route_keeps_ordinary_branch(direct_gateway, io):
    response, _, _, ordinary = direct_gateway(path="/api/v4/unrelated/read/")
    assert response is None
    ordinary.assert_called_once()
    io.dispatch.assert_not_called()


def test_direct_gateway_catalog_error_never_falls_back(monkeypatch, direct_gateway, io):
    original = registry.get_tool_registry
    calls = []

    def get_registry():
        calls.append(1)
        if len(calls) == 1:
            return original()
        raise ImproperlyConfigured("catalog invalid")

    monkeypatch.setattr(registry, "get_tool_registry", get_registry)
    response, _, _, ordinary = direct_gateway()
    assert response.status_code == 503
    io.dispatch.assert_not_called()
    ordinary.assert_not_called()


def test_unrelated_api_does_not_depend_on_native_permission_switch(monkeypatch):
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", ["invalid-tool"])
    assert registry.resolve_readonly_tool("GET", "/api/v4/unrelated/read/") is None
    with pytest.raises(ImproperlyConfigured):
        registry.resolve_readonly_tool("POST", "/api/v4/log_search/search_log/")


@pytest.mark.parametrize("name", ["create_alarm_strategy", "get_log_extract_download_url", "create_recording_rule"])
def test_direct_route_auto_detection_excludes_non_queries(name):
    tool = registry.get_tool_registry().get(name)
    assert registry.resolve_readonly_tool(tool.backend_method, tool.backend_path) is None


@pytest.mark.parametrize("suffix", ["/", ".json", ".json/"])
def test_direct_readonly_route_uses_registered_aliases(suffix):
    tool = registry.get_tool_registry().get("search_logs")
    assert registry.resolve_readonly_tool("POST", tool.backend_path.rstrip("/") + suffix) is tool


@pytest.mark.parametrize("tool_name", ["export_profile_pprof", "run_uptime_check_test"])
@pytest.mark.parametrize("identity", [{"verified": False}, {"valid_jwt": False}, {"gateway": False}])
def test_direct_export_and_probe_require_verified_gateway_user(direct_gateway, io, tool_name, identity):
    response, _, _, ordinary = direct_gateway(tool_name, spoof_headers=True, **identity)
    assert response.status_code == 403
    io.dispatch.assert_not_called()
    ordinary.assert_not_called()


@pytest.mark.parametrize(
    "native_enabled,mcp_allowed,native_allowed,status",
    [
        (False, True, False, 200),
        (False, False, True, 403),
        (True, True, False, 200),
        (True, False, True, 200),
        (True, False, False, 403),
    ],
)
def test_profile_export_personal_token_uses_the_configured_permissions(
    monkeypatch, direct_gateway, io, native_enabled, mcp_allowed, native_allowed, status
):
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", ["export_profile_pprof"] if native_enabled else [])
    io.monitor.iam_client.is_allowed.side_effect = lambda query: {
        "using_apm_mcp": mcp_allowed,
        "view_business_v2": native_allowed,
    }[query.action.id]
    args = {
        "bk_biz_id": "2",
        "global_query": True,
        "profile_id": "synthetic-profile",
        "start_time": 1710000000,
        "end_time": 1710000060,
        "confirm": True,
    }

    response, _, _, ordinary = direct_gateway("export_profile_pprof", args, marker=True, bearer=True)

    assert response.status_code == status
    expected_actions = ["using_apm_mcp"]
    if native_enabled and not mcp_allowed:
        expected_actions.append("view_business_v2")
    assert [call.args[0].action.id for call in io.monitor.iam_client.is_allowed.call_args_list] == expected_actions
    ordinary.assert_not_called()
    if status == 200:
        io.dispatch.assert_called_once_with("export_profile_pprof", args)
    else:
        io.dispatch.assert_not_called()


@pytest.mark.parametrize("tool_name", ["list_log_collectors", "find_log_collectors"])
def test_direct_legacy_checks_additional_actions(monkeypatch, direct_gateway, io, tool_name):
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    io.monitor.iam_client.is_allowed.side_effect = lambda query: query.action.id == "using_log_collection_mcp"
    response, _, permission, _ = direct_gateway(tool_name, {"bk_biz_id": "2", "keyword": "demo"})
    assert response.status_code == 403
    assert [c.args[1] for c in permission.is_allowed_by_biz.call_args_list] == [
        "using_log_collection_mcp",
        "view_business_v2",
    ]
    io.dispatch.assert_not_called()


def test_direct_exempt_discovery_still_requires_authenticated_user(direct_gateway, io):
    response, _, _, _ = direct_gateway("search_spaces", {"space_name": "demo"}, verified=False)
    assert response.status_code == 403
    io.dispatch.assert_not_called()
    response, _, _, _ = direct_gateway("search_spaces", {"space_name": "demo"})
    assert response.status_code == 200
    io.dispatch.assert_called_once_with("search_spaces", {"space_name": "demo"})


def test_diagnostic_routes_match_gateway_contract():
    document = yaml.safe_load((BASE / "support-files/apigw/resources/internal/user/unified_mcp.yaml").read_text())
    matched = set()
    for item in document["paths"].values():
        for operation in item.values():
            backend = operation["x-bk-apigateway-resource"]["backend"]
            if registry.is_unified_diagnostic_route(backend["method"].upper(), backend["path"]):
                matched.add(operation["operationId"])
    assert matched == registry.UNIFIED_DIAGNOSTIC_OPERATIONS
    assert "execute_tool" not in matched


@pytest.mark.parametrize("operation", sorted(registry.UNIFIED_DIAGNOSTIC_OPERATIONS))
@pytest.mark.parametrize(
    "marker,bearer,app_code", [(False, True, "personal"), (False, False, "ordinary-cli-app"), (True, True, "mcp-app")]
)
def test_diagnostic_gateway_identity_reaches_facade(direct_gateway, io, operation, marker, bearer, app_code):
    response, request, _, ordinary = direct_gateway(
        path=f"/api/v4/unified_mcp/{operation}/", marker=marker, bearer=bearer, app_code=app_code
    )
    assert response is None  # The existing Resource runs; middleware must not dispatch a business tool.
    assert request.mcp_usage_operation == request.mcp_usage_tool == operation
    assert request.mcp_permission_source == "exempt"
    io.dispatch.assert_not_called()
    io.iam.is_allowed.assert_not_called()
    ordinary.assert_not_called()


@pytest.mark.parametrize("operation", sorted(registry.UNIFIED_DIAGNOSTIC_OPERATIONS))
@pytest.mark.parametrize(
    "identity",
    [
        {"valid_jwt": False},
        {"verified": False},
        {"gateway": False},
        {"username": ""},
        {"authenticated": False},
        {"user_name": "another-user"},
        {"user_tenant": ""},
        {"tenant_header": "another-tenant"},
        {"tenant_header": None},
    ],
)
def test_diagnostic_gateway_rejects_invalid_identity(monkeypatch, direct_gateway, io, operation, identity):
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", True)
    params = {"tenant_header": "system", **identity}
    response, _, _, ordinary = direct_gateway(
        path=f"/api/v4/unified_mcp/{operation}/", bearer=True, marker=True, **params
    )
    assert response.status_code == 403
    io.dispatch.assert_not_called()
    ordinary.assert_not_called()


@pytest.mark.parametrize("suffix", ["", "/", ".json", ".json/"])
def test_diagnostic_route_aliases(direct_gateway, suffix):
    response, request, _, ordinary = direct_gateway(path="/api/v4/unified_mcp/lookup_tool_schema" + suffix, bearer=True)
    assert response is None
    assert request.mcp_permission_source == "exempt"
    ordinary.assert_not_called()


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/v4/unified_mcp/lookup_tool_schema/"),
        ("POST", "/api/v4/unified_mcp/execute_tool/"),
        ("POST", "/api/v4/unified_mcp/lookup_unknown/"),
        ("POST", "/api/v4/unified_mcp/lookup_tool_schema/extra/"),
        ("POST", "/prefix/api/v4/unified_mcp/lookup_permissions/"),
        ("POST", "/api/v4/unrelated/lookup_permissions/"),
    ],
)
def test_diagnostic_recognition_preserves_other_token_routes(direct_gateway, io, method, path):
    assert not registry.is_unified_diagnostic_route(method, path)
    response, _, _, ordinary = direct_gateway(path=path, method=method, bearer=True, api_token_expected=True)
    assert response.status_code == 204
    io.dispatch.assert_not_called()
    ordinary.assert_not_called()


@pytest.mark.parametrize("allowed", [True, False])
def test_diagnostic_preflight_does_not_grant_execution(direct_gateway, permission_lookup, io, allowed):
    io.monitor.iam_client.is_allowed.side_effect = None
    io.monitor.iam_client.is_allowed.return_value = allowed
    io.iam.is_allowed.return_value = False
    response, request, _, _ = direct_gateway(path="/api/v4/unified_mcp/lookup_permissions/", bearer=True)
    assert response is None
    result = permission_lookup(
        _request=request, tool_name="search_logs", bk_biz_id=2, resource_context={"index_set_id": 123}
    )
    assert result["authorized"] is allowed
    assert bool(result["missing_permissions"]) is not allowed
    io.dispatch.assert_not_called()
    # Even a successful probe cannot authorize the next request after permissions are revoked.
    io.monitor.iam_client.is_allowed.return_value = False
    response, _, _, _ = direct_gateway(bearer=True)
    assert response.status_code == 403
    io.dispatch.assert_not_called()


def test_diagnostic_schema_resource_returns_existing_contract(direct_gateway):
    response, _, _, _ = direct_gateway(path="/api/v4/unified_mcp/lookup_tool_schema/", bearer=True)
    assert response is None
    perform = source_method(
        "kernel_api/resource/unified_mcp.py",
        "LookupToolSchemaResource.perform_request",
        get_tool_registry=registry.get_tool_registry,
        ValidationError=ValidationError,
    )
    result = perform(NS(), {"tool_name": "search_logs"})
    tool_registry = registry.get_tool_registry()
    assert result == tool_registry.get("search_logs").schema_payload(tool_registry.catalog_version)
    with pytest.raises(ValidationError) as error:
        perform(NS(), {"tool_name": "unknown-tool"})
    assert "tool_name" in error.value.detail


@pytest.mark.parametrize("allowed", [True, False])
def test_diagnostic_metadata_forces_resource_permission(monkeypatch, direct_gateway, allowed):
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    response, request, _, _ = direct_gateway(path="/api/v4/unified_mcp/lookup_metadata/", bearer=True)
    assert response is None
    assert request.skip_check is True
    permission = NS(skip_check=True)

    def check(*args, **kwargs):
        assert permission.skip_check is False
        if not allowed:
            raise PermissionDenied("MCP permission denied")

    permission.is_allowed_by_biz = Mock(side_effect=check)
    get_permission = source_method(
        "kernel_api/resource/unified_mcp.py",
        "get_permission_client",
        get_request=lambda: request,
        Permission=lambda *args, **kwargs: permission,
    )
    backend = Mock(return_value=[{"cluster_id": "demo"}])
    perform = source_method(
        "kernel_api/resource/unified_mcp.py",
        "LookupMetadataResource.perform_request",
        get_tool_registry=registry.get_tool_registry,
        get_permission_client=get_permission,
        ListBCSClusterInfoByBizResource=lambda: NS(request=backend),
    )
    if allowed:
        assert perform(NS(), {"metadata_type": "bcs_clusters", "bk_biz_id": 2})["bcs_clusters"] == [
            {"cluster_id": "demo"}
        ]
        backend.assert_called_once_with(bk_biz_id=2)
    else:
        with pytest.raises(PermissionDenied):
            perform(NS(), {"metadata_type": "bcs_clusters", "bk_biz_id": 2})
        backend.assert_not_called()
    permission.is_allowed_by_biz.assert_called_once_with(2, "using_metadata_mcp", raise_exception=True)


MIGRATED_READ_ARGS = {
    "get_alert_info": {"bk_biz_id": "2", "id": "123"},
    "list_time_series_metrics": {"bk_biz_id": "2", "table_id": "2_demo.__default__"},
    "search_spaces": {"space_name": "demo"},
    "get_dashboard_tree_list": {"bk_biz_id": "2"},
    "get_dashboard_detail_by_uid": {"bk_biz_id": "2", "dashboard_uid": "dash-1"},
    "get_dashboard_variable_value": {"bk_biz_id": "2", "type": "collect", "scenario": "os", "params": {}},
    "list_apm_services": {"bk_biz_id": "2", "app_name": "demo"},
    "calculate_by_range": {
        "bk_biz_id": "2",
        "app_name": "demo",
        "metric_group_name": "trpc",
        "metric_cal_type": "request_total",
    },
    "llm_mcp_search_traces": {
        "bk_biz_id": "2",
        "app_name": "demo",
        "service_name": "agent",
        "start_time": 1,
        "end_time": 2,
    },
    "llm_mcp_search_flows": {
        "bk_biz_id": "2",
        "app_name": "demo",
        "group_field": "trace_id",
        "group_id": "0123456789abcdef0123456789abcdef",
    },
    "llm_mcp_search_spans": {
        "bk_biz_id": "2",
        "app_name": "demo",
        "span_ids": ["0123456789abcdef"],
    },
    "llm_mcp_calculate_by_range": {
        "bk_biz_id": "2",
        "app_name": "demo",
        "start_time": 1,
        "end_time": 2,
        "cal_type": "input_tokens",
    },
}


@pytest.mark.parametrize("tool_name", sorted(APPLICATION_READ_BACKENDS))
@pytest.mark.parametrize("missing_user", [False, True])
def test_original_application_read_routes_keep_app_scope(direct_gateway, io, tool_name, missing_user):
    method, path = APPLICATION_READ_BACKENDS[tool_name]
    response, request, permission, ordinary = direct_gateway(
        tool_name,
        MIGRATED_READ_ARGS[tool_name],
        path=path,
        method=method,
        app_verified=True,
        verified=False,
        username=None if missing_user else "alice",
        missing_claim="username" if missing_user else None,
    )
    assert response is None
    ordinary.assert_called_once_with(request, "system", "ordinary-cli-app")
    permission.is_allowed_by_biz.assert_not_called()
    io.dispatch.assert_not_called()
    assert registry.resolve_readonly_tool(method, path) is None


@pytest.mark.parametrize("tool_name", sorted(APPLICATION_READ_BACKENDS))
@pytest.mark.parametrize("allowed", [False, True])
def test_original_application_scope_rejections_remain(direct_gateway, tool_name, allowed):
    method, path = APPLICATION_READ_BACKENDS[tool_name]
    response, request, _, ordinary = direct_gateway(
        tool_name,
        MIGRATED_READ_ARGS[tool_name],
        path=path,
        method=method,
        app_verified=True,
        verified=False,
        app_scope_allowed=allowed,
    )
    assert response is None if allowed else response.status_code == 403
    ordinary.assert_called_once_with(request, "system", "ordinary-cli-app")


@pytest.mark.parametrize("tool_name", sorted(APPLICATION_READ_BACKENDS))
@pytest.mark.parametrize("marker", [False, True])
def test_user_cannot_downgrade_through_original_application_read_route(direct_gateway, io, tool_name, marker):
    method, path = APPLICATION_READ_BACKENDS[tool_name]
    response, _, _, ordinary = direct_gateway(
        tool_name,
        MIGRATED_READ_ARGS[tool_name],
        path=path,
        method=method,
        app_verified=False,
        verified=True,
        marker=marker,
        spoof_headers=True,
    )
    assert response.status_code == 403
    ordinary.assert_not_called()
    io.dispatch.assert_not_called()


@pytest.mark.parametrize(
    "options",
    [
        {"gateway": False, "spoof_headers": True},
        {"valid_jwt": False},
        {"app_verified": "true"},
        {"app_verified": False},
        {"app_code": ""},
        {"app_code": None},
        {"missing_claim": "app_code"},
        {"marker": True},
        {"app_code": "mcp-app"},
        {"bearer": True},
    ],
)
def test_original_application_routes_require_real_gateway_app_identity(direct_gateway, io, options):
    args = dict(path="/api/v4/alert/alert/detail/", method="GET", app_verified=True, verified=False)
    args.update(options)
    response, _, _, ordinary = direct_gateway(**args)
    assert response.status_code == 403
    ordinary.assert_not_called()
    io.dispatch.assert_not_called()


@pytest.mark.parametrize("tenant_header,user_tenant", [(None, "system"), ("tenant-a", "tenant-b")])
def test_original_application_route_still_rejects_tenant_mismatch(
    monkeypatch, direct_gateway, tenant_header, user_tenant
):
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", True)
    response, _, _, _ = direct_gateway(
        path="/api/v4/alert/alert/detail/",
        method="GET",
        app_verified=True,
        tenant_header=tenant_header,
        user_tenant=user_tenant,
    )
    assert response.status_code == 403


@pytest.mark.parametrize("suffix", ["/", ".json", ".json/", ".api", ".xml", ".jsonl/"])
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_original_application_aliases_cannot_bypass_identity(direct_gateway, suffix, method):
    path = "/api/v4/alert/alert/detail" + suffix
    assert is_application_read_route(method, path)
    response, _, _, ordinary = direct_gateway(path=path, method=method, app_verified=False, spoof_headers=True)
    assert response.status_code == 403
    ordinary.assert_not_called()


def test_application_request_does_not_depend_on_mcp_catalog(monkeypatch, direct_gateway):
    monkeypatch.setattr(registry, "resolve_readonly_tool", Mock(side_effect=RuntimeError("catalog unavailable")))
    response, _, _, ordinary = direct_gateway(
        path="/api/v4/alert/alert/detail/", method="GET", app_verified=True, verified=False
    )
    assert response is None
    ordinary.assert_called_once()


@pytest.mark.parametrize("tool_name", sorted(APPLICATION_READ_BACKENDS))
@pytest.mark.parametrize("marker,bearer", [(False, False), (False, True), (True, False)])
@pytest.mark.parametrize("allowed", [False, True])
def test_migrated_mcp_routes_keep_legacy_tool_permissions(
    monkeypatch, direct_gateway, io, tool_name, marker, bearer, allowed
):
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    io.monitor.iam_client.is_allowed.side_effect = None
    io.monitor.iam_client.is_allowed.return_value = allowed
    response, request, permission, ordinary = direct_gateway(
        tool_name, MIGRATED_READ_ARGS[tool_name], marker=marker, bearer=bearer, spoof_headers=True
    )
    tool = registry.get_tool_registry().get(tool_name)
    assert request.path == MCP_READ_PREFIX + tool_name + "/"
    if tool.permission_exempt:
        assert response.status_code == 200
        permission.is_allowed_by_biz.assert_not_called()
    else:
        assert response.status_code == (200 if allowed else 403)
        assert tool.iam_action in [call.args[1] for call in permission.is_allowed_by_biz.call_args_list]
    assert io.dispatch.call_count == int(allowed or tool.permission_exempt)
    ordinary.assert_not_called()


@pytest.mark.parametrize("tool_name", sorted(APPLICATION_READ_BACKENDS))
@pytest.mark.parametrize("reason", ["invalid_jwt", "unverified_user", "no_gateway", "mismatched_user"])
def test_migrated_mcp_routes_never_use_app_identity(direct_gateway, io, tool_name, reason):
    response, _, _, ordinary = direct_gateway(
        tool_name,
        MIGRATED_READ_ARGS[tool_name],
        app_verified=True,
        valid_jwt=reason != "invalid_jwt",
        verified=reason != "unverified_user",
        gateway=reason != "no_gateway",
        user_name="bob" if reason == "mismatched_user" else "alice",
    )
    assert response.status_code == 403
    ordinary.assert_not_called()
    io.dispatch.assert_not_called()


@pytest.mark.parametrize(
    "mcp_allowed,native_allowed,status", [(True, False, 200), (False, True, 200), (False, False, 403)]
)
def test_migrated_alert_route_retains_native_fallback(direct_gateway, io, mcp_allowed, native_allowed, status):
    io.monitor.iam_client.is_allowed.side_effect = lambda query: (
        mcp_allowed if query.action.id == "using_alarm_mcp" else native_allowed
    )
    response, _, _, ordinary = direct_gateway("get_alert_info", MIGRATED_READ_ARGS["get_alert_info"], bearer=True)
    assert response.status_code == status
    assert io.dispatch.call_count == int(status == 200)
    ordinary.assert_not_called()


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", MCP_READ_PREFIX + "unknown/"),
        ("POST", MCP_READ_PREFIX + "get_alert_info/"),
        ("GET", MCP_READ_PREFIX + "get_alert_info/extra/"),
        ("POST", MCP_READ_PREFIX + "create_dashboard/"),
    ],
)
def test_mcp_read_namespace_never_falls_back_to_application(direct_gateway, method, path):
    response, _, _, ordinary = direct_gateway(path=path, method=method, app_verified=True)
    assert response.status_code == 403
    ordinary.assert_not_called()


def test_mcp_read_catalog_has_no_application_backend_overlap():
    resources = BASE / "support-files/apigw/resources"
    catalog = registry.load_tool_registry(native_tools=())
    apps = set()
    for filename in resources.glob("*/app/*.yaml"):
        for methods in yaml.safe_load(filename.read_text())["paths"].values():
            for operation in methods.values():
                backend = operation["x-bk-apigateway-resource"]["backend"]
                pair = (backend["method"].upper(), backend["path"])
                apps.add(pair)
                assert catalog.get_by_backend(*pair) is None
    assert set(APPLICATION_READ_BACKENDS.values()) <= apps
    for name, (method, original) in APPLICATION_READ_BACKENDS.items():
        tool = catalog.get(name)
        assert (tool.backend_method, tool.backend_path) == (method, MCP_READ_PREFIX + name + "/")
        assert is_application_read_route(method, original)
    # These dedicated ops resources are outside the Unified/readonly registry.
    for path in ("query_data_link_metadata", "get_data_link_metadata"):
        backend = "/api/v3/meta/" + path + "/"
        assert ("GET", backend) in apps
        assert registry.resolve_readonly_tool("GET", backend) is None
        assert not is_application_read_route("GET", backend)


def test_mcp_read_viewset_registers_only_the_shared_read_resources():
    routes = source_method(
        "kernel_api/views/v4/mcp.py",
        "MCPViewSet",
        ResourceViewSet=object,
        ResourceRoute=lambda method, resource, endpoint: (method, resource, endpoint),
        resource=NS(alert=NS(alert_detail="alert-detail")),
        GetTimeSeriesMetricsResource="time-series-metrics",
        ListSpacesResource="spaces",
        GetDirectoryTree="dashboard-tree",
        GetDashboardDetail="dashboard-detail",
        GetDashboardVariableValueResource="dashboard-variable",
        ServiceListResource="apm-services",
        CalculateByRangeResource="apm-calculation",
        LLMListTracesResource="llm-traces",
        LLMListFlowsResource="llm-flows",
        LLMListSpansResource="llm-spans",
        LLMCalculateByRangeResource="llm-calculation",
    ).resource_routes
    assert {name: method for method, _, name in routes} == {
        name: method for name, (method, _) in APPLICATION_READ_BACKENDS.items()
    }
    assert {resource for _, resource, _ in routes} == {
        "alert-detail",
        "time-series-metrics",
        "spaces",
        "dashboard-tree",
        "dashboard-detail",
        "dashboard-variable",
        "apm-services",
        "apm-calculation",
        "llm-traces",
        "llm-flows",
        "llm-spans",
        "llm-calculation",
    }
    assert "from .mcp import *" in (BASE / "kernel_api/views/v4/__init__.py").read_text()


@pytest.mark.parametrize("tampered", [False, True])
def test_application_gate_verifies_real_gateway_signature(direct_gateway, tampered):
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    client = source_method("kernel_api/middlewares/authentication.py", "BkJWTClient", jwt=jwt)
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048) if tampered else private
    encoded = jwt.encode(
        {"app": {"app_code": "signed-application", "verified": True}, "user": {}},
        signing_key,
        algorithm="RS512",
        headers={"kid": "offline-key"},
    )
    response, request, _, ordinary = direct_gateway(
        path="/api/v4/alert/alert/detail/",
        method="GET",
        raw_jwt=encoded,
        jwt_factory=lambda request, _: client(request, {"offline-key": private.public_key()}),
    )
    if tampered:
        assert response.status_code == 403
        ordinary.assert_not_called()
    else:
        assert response is None
        ordinary.assert_called_once_with(request, "system", "signed-application")


def test_migrated_alert_still_checks_actual_business_before_iam(monkeypatch, direct_gateway, io):
    monkeypatch.setattr(auth, "_validate_alert_target", io.real_target_scope)
    module = ModuleType("kernel_api.resource.alert")
    module.ensure_alert_belongs_to_biz = source_method(
        "kernel_api/resource/alert.py",
        "ensure_alert_belongs_to_biz",
        AlertDocument=NS(get=lambda value: NS(event=NS(bk_biz_id=9))),
        ValidationError=ValidationError,
    )
    module.ensure_strategy_ids_belong_to_biz = Mock(side_effect=AssertionError("not a strategy request"))
    monkeypatch.setitem(sys.modules, module.__name__, module)
    response, _, _, ordinary = direct_gateway("get_alert_info", MIGRATED_READ_ARGS["get_alert_info"], bearer=True)
    assert response.status_code == 400
    ordinary.assert_not_called()
    io.monitor.iam_client.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


def test_migrated_mcp_iam_error_never_falls_back_to_application(direct_gateway, io):
    io.monitor.iam_client.is_allowed.side_effect = RuntimeError("IAM unavailable")
    response, _, _, ordinary = direct_gateway("get_alert_info", MIGRATED_READ_ARGS["get_alert_info"], app_verified=True)
    assert response.status_code == 503
    ordinary.assert_not_called()
    io.dispatch.assert_not_called()


def test_mcp_read_routes_resolve_through_real_drf_router():
    from django.http import StreamingHttpResponse
    from django.urls import Resolver404, get_resolver, re_path, include
    from django.utils.decorators import method_decorator
    from django.views.decorators.cache import cache_control
    from rest_framework import viewsets
    from rest_framework.decorators import action
    from rest_framework.response import Response
    from rest_framework.routers import DefaultRouter

    from bkmonitor.utils.text import camel_to_underscore

    class Resource:
        RequestSerializer = ResponseSerializer = serializers.Serializer
        many_request_data = many_response_data = False

    route = source_method("core/drf_resource/viewsets.py", "ResourceRoute", Resource=Resource, _=lambda text: text)
    view = source_method(
        "core/drf_resource/viewsets.py",
        "ResourceViewSet",
        ResourceRoute=route,
        viewsets=viewsets,
        Serializer=serializers.Serializer,
        swagger_auto_schema=lambda **kw: lambda func: func,
        method_decorator=method_decorator,
        cache_control=cache_control,
        action=action,
        Response=Response,
        HttpResponse=HttpResponse,
        StreamingHttpResponse=StreamingHttpResponse,
        _=lambda text: text,
    )
    endpoint = source_method(
        "kernel_api/views/v4/mcp.py",
        "MCPViewSet",
        ResourceViewSet=view,
        ResourceRoute=route,
        resource=NS(alert=NS(alert_detail=Resource)),
        GetTimeSeriesMetricsResource=Resource,
        ListSpacesResource=Resource,
        GetDirectoryTree=Resource,
        GetDashboardDetail=Resource,
        GetDashboardVariableValueResource=Resource,
        ServiceListResource=Resource,
        CalculateByRangeResource=Resource,
        LLMListTracesResource=Resource,
        LLMListFlowsResource=Resource,
        LLMListSpansResource=Resource,
        LLMCalculateByRangeResource=Resource,
    )
    endpoint.generate_endpoint()
    basename = source_method(
        "core/drf_resource/tools.py", "get_underscore_viewset_name", camel_to_underscore=camel_to_underscore
    )(endpoint)
    assert basename == "mcp"
    router = DefaultRouter()
    router.register(basename, endpoint, basename=basename)
    resolver = get_resolver((re_path(r"^api/v4/", include(router.urls)),))
    for name, (method, _) in APPLICATION_READ_BACKENDS.items():
        match = resolver.resolve(MCP_READ_PREFIX + name + "/")
        assert match.func.cls is endpoint
        assert match.func.actions[method.lower()] == name
    for path in (MCP_READ_PREFIX + "unknown/", MCP_READ_PREFIX + "get_alert_info/extra/"):
        with pytest.raises(Resolver404):
            resolver.resolve(path)


@pytest.mark.parametrize("tool_name", sorted(APPLICATION_READ_BACKENDS))
@pytest.mark.parametrize("app_verified", [False, True])
def test_mounted_application_read_paths_keep_identity_boundary(direct_gateway, tool_name, app_verified):
    method, path = APPLICATION_READ_BACKENDS[tool_name]
    response, request, _, ordinary = direct_gateway(
        tool_name,
        MIGRATED_READ_ARGS[tool_name],
        path=path,
        method=method,
        script_name="/monitor-api",
        app_verified=app_verified,
    )
    assert request.path == "/monitor-api" + path
    assert request.path_info == path
    if app_verified:
        assert response is None
        ordinary.assert_called_once()
    else:
        assert response.status_code == 403
        ordinary.assert_not_called()


@pytest.mark.parametrize("tool_name", sorted(APPLICATION_READ_BACKENDS))
@pytest.mark.parametrize("verified", [False, True])
def test_mounted_mcp_read_paths_keep_user_and_iam_boundary(monkeypatch, direct_gateway, io, tool_name, verified):
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    io.monitor.iam_client.is_allowed.side_effect = None
    io.monitor.iam_client.is_allowed.return_value = True
    response, request, permission, ordinary = direct_gateway(
        tool_name,
        MIGRATED_READ_ARGS[tool_name],
        script_name="/monitor-api",
        app_verified=True,
        verified=verified,
    )
    assert request.path_info == MCP_READ_PREFIX + tool_name + "/"
    assert response.status_code == (200 if verified else 403)
    assert io.dispatch.call_count == int(verified)
    ordinary.assert_not_called()
    if verified and not registry.get_tool_registry().get(tool_name).permission_exempt:
        permission.is_allowed_by_biz.assert_called()


@pytest.mark.parametrize("format_suffix", [".api", ".xml", ".jsonl/"])
def test_other_mcp_formats_cannot_select_application_authorization(direct_gateway, format_suffix):
    response, _, _, ordinary = direct_gateway(
        path=MCP_READ_PREFIX + "get_alert_info" + format_suffix,
        method="GET",
        script_name="/monitor-api",
        app_verified=True,
    )
    assert response.status_code == 403
    ordinary.assert_not_called()


# ---- Profiling 主动采集：按 MCP 工具开发流程验收权限与资源归属 ----

ACTIVE_PROFILING_SCHEDULED_AT = 1800000000000
# 列表工具的最小参数，时间跨度在 MCP 上限内
ACTIVE_PROFILING_LIST_ARGS = {"start_time": 1800000000, "end_time": 1800003600}
ACTIVE_PROFILING_ARGS = {
    "get_active_profiling_execution": {
        "bk_biz_id": "2",
        "schedule_type": "immediate",
        "scheduled_at": ACTIVE_PROFILING_SCHEDULED_AT,
    },
    "switch_active_profiling_plan": {"bk_biz_id": "2", "task_id": 7, "enabled": False, "confirm": True},
    "start_active_profiling": {"bk_biz_id": "2", "collection_type": "go_cpu", "ips": ["127.0.0.1"], "confirm": True},
    "update_active_profiling_execution_name": {
        "bk_biz_id": "2",
        "schedule_type": "immediate",
        "scheduled_at": ACTIVE_PROFILING_SCHEDULED_AT,
        "task_name": "renamed",
        "confirm": True,
    },
    "export_active_profiling_result": {
        "bk_biz_id": "2",
        "schedule_type": "immediate",
        "scheduled_at": ACTIVE_PROFILING_SCHEDULED_AT,
        "bk_host_id": 1,
        "confirm": True,
    },
}
# 换成其他业务的执行、计划和主机
ACTIVE_PROFILING_FOREIGN_ARGS = {
    "get_active_profiling_execution": {"scheduled_at": ACTIVE_PROFILING_SCHEDULED_AT + 1},
    "switch_active_profiling_plan": {"task_id": 8},
    "start_active_profiling": {"ips": ["127.0.1.11"]},
    "export_active_profiling_result": {"scheduled_at": ACTIVE_PROFILING_SCHEDULED_AT + 1},
    "update_active_profiling_execution_name": {"scheduled_at": ACTIVE_PROFILING_SCHEDULED_AT + 1},
}


@pytest.fixture
def active_profiling_scope(monkeypatch):
    """业务 2 只有一次立即执行、计划 7 与主机 127.0.0.1；归属校验走真实代码，页面接口与 CMDB 换成桩"""
    from kernel_api.resource import apm as facade

    lookups = NS(executions=[], plans=[], hosts=[])

    def list_executions(_self, bk_biz_id, start_time, end_time, filters=None, **_kwargs):
        lookups.executions.append(bk_biz_id)
        owned = bk_biz_id == 2 and start_time <= ACTIVE_PROFILING_SCHEDULED_AT <= end_time
        return {"data": [{"scheduled_at": ACTIVE_PROFILING_SCHEDULED_AT}] if owned else []}

    def list_tasks(_self, bk_biz_id, **_kwargs):
        lookups.plans.append(bk_biz_id)
        return {"data": [{"task_id": 7}] if bk_biz_id == 2 else [], "total": 1}

    def list_biz_hosts_topo(params):
        # 与门面一致按 IP 批量查询 CMDB 原始主机记录
        lookups.hosts.append(params["bk_biz_id"])
        ips = {value for rule in params["host_property_filter"]["rules"] for value in rule["value"]}
        owned = params["bk_biz_id"] == 2 and "127.0.0.1" in ips
        host = {"bk_host_id": 1, "bk_host_innerip": "127.0.0.1", "bk_host_innerip_v6": "", "bk_cloud_id": 0}
        info = [{"host": host, "topo": []}] if owned else []
        return {"count": len(info), "info": info}

    monkeypatch.setattr(facade.active_collection.ListExecutionsResource, "request", list_executions)
    monkeypatch.setattr(facade.active_collection.ListTasksResource, "request", list_tasks)
    monkeypatch.setattr(
        facade.active_collection.ActiveProfilingMetaConfigResource, "_is_enabled", staticmethod(lambda bk_biz_id: True)
    )
    monkeypatch.setattr(facade, "api", NS(cmdb=NS(get_host_by_id=Mock(return_value=[]))))
    monkeypatch.setattr(facade, "cmdb_client", NS(list_biz_hosts_topo=list_biz_hosts_topo))
    return lookups


@pytest.mark.parametrize("tool_name", sorted(ACTIVE_PROFILING_ARGS))
@pytest.mark.parametrize("legacy_allowed", [True, False])
def test_active_profiling_owned_resources_are_authorized_mcp_first(
    active_profiling_scope, request_factory, io, tool_name, legacy_allowed
):
    """有权限时能操作本业务资源：先查工具的 MCP 动作（查询为 using_apm_mcp，采集为 using_profiling_collect_mcp），
    只有明确拒绝才查原 SaaS 动作 view_business_v2"""
    tool = registry.get_tool_registry().get(tool_name)
    assert tool.iam_action == (
        "using_profiling_collect_mcp" if tool.requires_confirmation and tool.risk == "mutation" else "using_apm_mcp"
    )
    io.monitor.iam_client.is_allowed.side_effect = lambda query: (
        legacy_allowed if query.action.id == tool.iam_action else True
    )
    args = ACTIVE_PROFILING_ARGS[tool_name]

    assert auth.execute_native_tool(tool, args, request_factory()) == {"ok": True}

    actions = [call.args[0].action.id for call in io.monitor.iam_client.is_allowed.call_args_list]
    assert actions == ([tool.iam_action] if legacy_allowed else [tool.iam_action, "view_business_v2"])
    assert {call.args[0].resources[0].id for call in io.monitor.iam_client.is_allowed.call_args_list} == {"2"}
    expected = dict(args)
    if tool.requires_confirmation and not tool.forwards_confirmation:
        expected.pop("confirm")
    io.dispatch.assert_called_once_with(tool_name, expected)


@pytest.mark.parametrize("tool_name", sorted(ACTIVE_PROFILING_ARGS))
def test_active_profiling_foreign_resources_are_rejected_before_iam(
    active_profiling_scope, request_factory, io, tool_name
):
    """换成其他业务的执行、计划或主机：即使 IAM 全部放行，也在查 IAM 前拒绝"""
    io.monitor.iam_client.is_allowed.side_effect = lambda query: True
    tool = registry.get_tool_registry().get(tool_name)
    args = {**ACTIVE_PROFILING_ARGS[tool_name], **ACTIVE_PROFILING_FOREIGN_ARGS[tool_name]}

    with pytest.raises(ValidationError):
        auth.execute_native_tool(tool, args, request_factory())
    io.monitor.iam_client.is_allowed.assert_not_called()
    io.dispatch.assert_not_called()


@pytest.mark.parametrize("unified", [False, True])
def test_active_profiling_http_status_for_owned_and_foreign_execution(active_profiling_scope, native_http, io, unified):
    tool = registry.get_tool_registry().get("get_active_profiling_execution")
    args = ACTIVE_PROFILING_ARGS["get_active_profiling_execution"]

    response, _request = native_http(tool, args, unified)
    assert response.status_code == 200

    response, _request = native_http(tool, {**args, **ACTIVE_PROFILING_FOREIGN_ARGS[tool.name]}, unified)
    assert response.status_code == 400
    io.dispatch.assert_called_once()


@pytest.mark.parametrize("tool_name", sorted(ACTIVE_PROFILING_ARGS))
@pytest.mark.parametrize(
    "case", ["unverified_identity", "missing_tenant", "iam_error", "ownership_lookup_error", "denied"]
)
def test_active_profiling_identity_and_permission_errors_return_no_data(
    monkeypatch, active_profiling_scope, request_factory, io, tool_name, case
):
    """身份缺失、IAM 查询异常或资源归属查询异常都不能当作授权成功；两种权限都被拒绝时同样不执行"""
    from kernel_api.resource import apm as facade

    request = request_factory()
    expected = {
        "unverified_identity": PermissionDenied,
        "missing_tenant": PermissionDenied,
        "iam_error": auth.AuthorizationUnavailable,
        "ownership_lookup_error": RuntimeError,
        "denied": auth.MCPPermissionDenied,
    }[case]
    if case == "unverified_identity":
        request.jwt.user["verified"] = False
    if case == "missing_tenant":
        request.user.tenant_id = ""
    if case == "iam_error":
        io.monitor.iam_client.is_allowed.side_effect = RuntimeError("private upstream details")
    if case == "ownership_lookup_error":
        unavailable = Mock(side_effect=RuntimeError("backend unavailable"))
        monkeypatch.setattr(facade, "ensure_active_profiling_target_belongs_to_biz", unavailable)
    if case == "denied":
        io.monitor.iam_client.is_allowed.side_effect = lambda query: False

    with pytest.raises(expected):
        auth.execute_native_tool(registry.get_tool_registry().get(tool_name), ACTIVE_PROFILING_ARGS[tool_name], request)
    io.dispatch.assert_not_called()
    if case in {"unverified_identity", "missing_tenant", "ownership_lookup_error"}:
        io.monitor.iam_client.is_allowed.assert_not_called()


@pytest.mark.parametrize(
    "tool_name", ["switch_active_profiling_plan", "start_active_profiling", "export_active_profiling_result"]
)
def test_active_profiling_writes_require_confirmation(active_profiling_scope, request_factory, io, tool_name):
    args = {key: value for key, value in ACTIVE_PROFILING_ARGS[tool_name].items() if key != "confirm"}
    with pytest.raises(ValidationError):
        auth.execute_native_tool(registry.get_tool_registry().get(tool_name), args, request_factory())
    io.dispatch.assert_not_called()


@pytest.mark.parametrize("native_enabled", [False, True])
def test_direct_gateway_accepts_integer_biz_id_from_standalone_schema(monkeypatch, direct_gateway, io, native_enabled):
    """standalone 网关 Schema 的 bk_biz_id 为整数，Unified 公共 Schema 为字符串：
    未启用原生权限时也要先转成字符串，不能按 Unified Schema 直接拒掉整数"""
    if not native_enabled:
        monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    io.monitor.iam_client.is_allowed.side_effect = None
    io.monitor.iam_client.is_allowed.return_value = True

    response, request, permission, ordinary = direct_gateway(
        tool_name="get_active_profiling_config", args={"bk_biz_id": 2}
    )

    assert response.status_code == 200, response.content
    io.dispatch.assert_called_once_with("get_active_profiling_config", {"bk_biz_id": "2"})


def test_unified_resource_without_native_permission_accepts_integer_biz_id(monkeypatch, request_factory, io):
    """unified.execute_tool 未启用原生权限的分支与原生分支一致：整数 bk_biz_id 转为字符串，bool 仍按 Schema 拒绝"""
    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    request = request_factory()
    request.unified_mcp_permission_checked = False
    permission = Mock()
    perform = source_method(
        "kernel_api/resource/unified_mcp.py",
        "ExecuteToolResource.perform_request",
        normalize_biz_id_arg=auth.normalize_biz_id_arg,
        get_tool_registry=registry.get_tool_registry,
        get_request=lambda **kwargs: request,
        Draft7Validator=Draft7Validator,
        ValidationError=ValidationError,
        get_permission_client=lambda: permission,
        execute_native_tool=auth.execute_native_tool,
        dispatch_tool=io.dispatch,
    )

    perform(
        NS(),
        {
            "tool_name": "search_active_profiling_executions",
            "tool_args": {**ACTIVE_PROFILING_LIST_ARGS, "bk_biz_id": 2},
        },
    )

    io.dispatch.assert_called_once_with(
        "search_active_profiling_executions", {**ACTIVE_PROFILING_LIST_ARGS, "bk_biz_id": "2"}
    )
    permission.is_allowed_by_biz.assert_called_once_with(2, "using_apm_mcp", raise_exception=True)

    io.dispatch.reset_mock()
    # 只转换整数：bool、None、浮点数与容器在 Schema 阶段直接报类型错误，不会被转成 "None"、"2.0" 再往下走
    for value in (True, None, 2.0, [2], {}):
        with pytest.raises(ValidationError) as error:
            perform(
                NS(),
                {
                    "tool_name": "search_active_profiling_executions",
                    "tool_args": {**ACTIVE_PROFILING_LIST_ARGS, "bk_biz_id": value},
                },
            )
        assert "is not of type 'string'" in str(error.value.detail["tool_args.bk_biz_id"]), value
    io.dispatch.assert_not_called()


def test_normalize_biz_id_arg_only_converts_integers():
    assert auth.normalize_biz_id_arg({"bk_biz_id": 2}) == {"bk_biz_id": "2"}
    assert auth.normalize_biz_id_arg({"bk_biz_id": "2"}) == {"bk_biz_id": "2"}
    assert auth.normalize_biz_id_arg({}) == {}
    for value in (True, None, 2.0, [2], {}):
        assert auth.normalize_biz_id_arg({"bk_biz_id": value}) == {"bk_biz_id": value}


def test_active_profiling_status_filter_is_an_array_in_unified_schema():
    """执行状态筛选与后端序列化器一致为数组：Unified 按 Schema 校验时接受数组、拒绝单值"""
    tool = registry.get_tool_registry().get("search_active_profiling_host_executions")
    validator = Draft7Validator(tool.input_schema)
    base = {**ACTIVE_PROFILING_LIST_ARGS, "bk_biz_id": "2"}

    assert not list(validator.iter_errors({**base, "filters": {"status": ["succeed", "failed"]}}))
    assert list(validator.iter_errors({**base, "filters": {"status": "succeed"}}))


def test_config_policy_is_closed_and_independent_of_optional_native_fallback(monkeypatch):
    from kernel_api.unified_mcp.config import config_tool, resolve_config_tool

    monkeypatch.setattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    tools = registry.get_tool_registry().list()
    changes = [tool for tool in tools if config_tool(tool)]
    assert len(changes) == 42
    for source in changes:
        tool = resolve_config_tool(source.backend_path)
        assert tool.name == source.name and not source.config_only
        assert tool.native_only and not tool.legacy_action_ids
        assert tool.permission_payload()["mode"] == "management"
        assert not source.native_only
        assert tool.config_only and tool.requires_confirmation and tool.risk == "mutation"
        assert tool.input_schema["properties"]["confirm"]["enum"] == [True]
        assert tool.native_permission["action_id"] == tool.iam_action
        assert tool.iam_action.startswith("manage_") or tool.iam_action == "using_profiling_collect_mcp"
    for name in ("run_uptime_check_test", "start_active_profiling", "search_logs", "create_log_extract_task"):
        assert config_tool(registry.get_tool_registry().get(name)) is None
    for path in ("/api/v4/ai_whale_mcp/whale_ask/", "/api/v4/unified_mcp/execute_tool/"):
        assert resolve_config_tool(path) is None


@pytest.mark.parametrize(
    "name,fields,action,forward",
    [
        ("create_dashboard", {"configs": {"grafana/a.json": "{}"}}, "manage_dashboard_v2", False),
        ("update_dashboard", {"configs": {"grafana/b.json": "{}"}}, "manage_dashboard_v2", False),
        ("create_alarm_strategy", {"name": "sample", "scenario": "os"}, "manage_rule_v2", True),
        ("delete_recording_rule", {"id": 3}, "manage_recording_rule_v2", True),
        ("delete_metric_collector", {"id": 4}, "manage_collection_v2", True),
        ("remove_uptime_check_task", {"task_id": 5}, "manage_synthetic_v2", True),
    ],
)
@pytest.mark.parametrize("marker", [False, True])
def test_config_user_requests_require_manage_action(direct_gateway, io, name, fields, action, forward, marker):
    args = {"bk_biz_id": 2, "confirm": True, **fields}
    io.monitor.iam_client.is_allowed.side_effect = lambda query: query.action.id != action
    response, _, _, ordinary = direct_gateway(name, args, marker=marker, bearer=True)
    assert response.status_code == 403
    ordinary.assert_not_called()
    io.dispatch.assert_not_called()
    io.monitor.iam_client.is_allowed.side_effect = lambda query: query.action.id == action
    response, request, _, ordinary = direct_gateway(name, args, marker=marker, missing_claim="app_code")
    assert response.status_code == 200, response.content
    assert request.biz_id == 2 and request.skip_check is False
    expected = {"bk_biz_id": "2", **fields}
    if forward:
        expected["confirm"] = True
    io.dispatch.assert_called_once_with(name, expected)
    ordinary.assert_not_called()


@pytest.mark.parametrize("confirm", [False, "true", 1, None])
def test_config_confirmation_is_strict(direct_gateway, io, confirm):
    args = {"bk_biz_id": "2", "configs": {"grafana/a.json": "{}"}}
    if confirm is not None:
        args["confirm"] = confirm
    response, _, _, _ = direct_gateway("create_dashboard", args)
    assert response.status_code == 400
    io.dispatch.assert_not_called()


@pytest.mark.parametrize(
    "opts",
    [
        {"verified": False},
        {"gateway": False},
        {"method": "GET"},
        {"method": "PUT", "marker": True},
        {"verified": False, "spoof_headers": True},
        {"verified": False, "path": "/api/v4/grafana/create_dashboard.json", "script_name": "/monitor"},
        {"gateway": False, "bearer": True},
        {"user_name": "other"},
    ],
)
def test_config_denies_unverified_or_unreviewed_requests(direct_gateway, io, opts):
    args = {"bk_biz_id": "2", "configs": {"grafana/a.json": "{}"}, "confirm": True}
    response, _, _, ordinary = direct_gateway("create_dashboard", args, **opts)
    assert response.status_code == 403
    ordinary.assert_not_called()
    io.dispatch.assert_not_called()


def test_config_check_never_inherits_query_permission(permission_lookup, io):
    io.monitor.iam_client.is_allowed.side_effect = lambda query: query.action.id == "using_dashboard_mcp"
    result = permission_lookup(tool_name="create_dashboard", bk_biz_id=2, for_config=True)
    assert result["config_action"] == "manage_dashboard_v2"
    assert result["scopes"][0]["mode"] == "management"
    assert "legacy_permission" not in result["scopes"][0]
    assert "fallback_permission" not in result["scopes"][0]
    assert result["authorized"] is False
    assert result["scopes"][0]["state"] == "missing"
    with pytest.raises(ValidationError):
        permission_lookup(tool_name="search_logs", bk_biz_id=2, for_config=True)
    io.dispatch.assert_not_called()


def test_cli_discovery_reports_management_access_without_granting_writes(request_factory, io, monkeypatch):
    request = request_factory()
    lookup = source_method(
        "kernel_api/resource/unified_mcp.py",
        "LookupToolResource.perform_request",
        get_tool_registry=registry.get_tool_registry,
        permission_state=auth.permission_state,
        get_request=lambda: request,
    )
    query = {
        "for_cli": True,
        "category": "dashboard",
        "capability": "mutation",
        "bk_biz_id": 2,
        "page": 1,
        "page_size": 50,
        "available_only": True,
    }
    check = Mock(return_value=False)
    monkeypatch.setattr(auth, "_can_import_dashboards", check)
    io.monitor.iam_client.is_allowed.side_effect = AssertionError("unexpected legacy permission check")
    assert lookup(NS(), query)["tools"] == []
    check.return_value = True
    cards = lookup(NS(), query)["tools"]
    assert all(card["authorization_options"][0]["minimum_grafana_role"] == "Editor" for card in cards)
    assert {card["name"] for card in cards} == {"create_dashboard", "update_dashboard"}
    assert all(card["config_action"] == "manage_dashboard_v2" for card in cards)
    io.dispatch.assert_not_called()


@pytest.mark.parametrize("name", ["create_dashboard", "update_dashboard"])
def test_config_dashboard_uses_import_permissions(monkeypatch, direct_gateway, permission_lookup, io, name):
    check = Mock(return_value=True)
    monkeypatch.setattr(auth, "_can_import_dashboards", check)
    io.monitor.iam_client.is_allowed.side_effect = AssertionError("unexpected legacy permission check")
    params = {"bk_biz_id": 2, "configs": {"grafana/folder/a.json": "{}"}, "confirm": True}
    assert permission_lookup(tool_name=name, bk_biz_id=2, for_config=True)["authorized"]
    assert direct_gateway(name, params)[0].status_code == 200
    check.return_value = False
    missing = permission_lookup(tool_name=name, bk_biz_id=2, for_config=True)
    assert not missing["authorized"]
    assert "Editor" in missing["next_step"]
    io.monitor.iam_client.get_apply_url.assert_not_called()
    assert direct_gateway(name, params)[0].status_code == 403
    io.dispatch.assert_called_once()


@pytest.mark.parametrize("id_type", [int, str])
@pytest.mark.parametrize("route", ["direct", "native", "legacy"])
def test_config_strategy_detail_round_trip(direct_gateway, request_factory, io, id_type, route):
    from kernel_api.unified_mcp.config import config_tool

    name = "update_alarm_strategy"
    tool = registry.get_tool_registry().get(name)
    if route != "direct":
        spec = config_tool(tool).native_permission if route == "native" else None
        selected = replace(tool, native_permission=spec)
        request = request_factory()
        perform = source_method(
            "kernel_api/resource/unified_mcp.py",
            "ExecuteToolResource.perform_request",
            normalize_biz_id_arg=auth.normalize_biz_id_arg,
            get_tool_registry=lambda: NS(get=lambda _: selected),
            get_request=lambda **kwargs: request,
            Draft7Validator=Draft7Validator,
            ValidationError=ValidationError,
            get_permission_client=lambda: io.monitor,
            execute_native_tool=auth.execute_native_tool,
            dispatch_tool=io.dispatch,
        )

    def submit(args):
        if route == "direct":
            return direct_gateway(name, args)[0].status_code
        try:
            perform(NS(), {"tool_name": name, "tool_args": args})
        except ValidationError:
            return 400
        return 200

    query = {
        "id": id_type(4),
        "alias": "a",
        "data_source_label": "bk_monitor",
        "data_type_label": "time_series",
        "metric_field": "sample_count",
        "data_label": "sample",
        "unit": "ms",
        "agg_interval": 60,
    }
    item = {
        "id": id_type(3),
        "name": "sample",
        "query_configs": [query],
        "no_data_config": {},
        "target": [],
        "algorithms": [{"id": 8, "type": "Threshold", "config": [[{"method": "gt", "threshold": 7}]]}],
        "time_delay": 60,
        "access_lookback_periods": 2,
        "query_output_config": {"response_contract": "sample"},
    }
    detail = {
        "id": id_type(1),
        "bk_biz_id": 2,
        "name": "sample",
        "type": "monitor",
        "source": "bk_monitor",
        "scenario": "os",
        "is_enabled": True,
        "is_invalid": False,
        "invalid_type": "",
        "version": "v2",
        "create_time": "earlier",
        "update_time": "current",
        "config_version": "revision",
        "edit_allowed": True,
        "is_bcs_managed": False,
        "create_user": "creator",
        "update_user": "editor",
        "items": [item],
        "detects": [{"id": id_type(5), "level": 2, "trigger_config": {}, "recovery_config": {}}],
        "notice": {"user_groups": [6], "user_group_list": []},
        "actions": [{"id": 7, "user_group_list": []}],
        "labels": [],
        "app": "",
        "path": "",
        "priority": None,
        "priority_group_key": "",
        "metric_type": "time_series",
        "issue_config": None,
        "confirm": True,
    }
    item["algorithms"][0]["config"][0][0]["threshold"] = 9
    assert submit(detail) == 200
    sent = io.dispatch.call_args.args[1]
    assert sent["config_version"] == "revision" and sent["update_time"] == "current"
    readonly = {"version", "edit_allowed", "is_bcs_managed", "create_time", "create_user", "update_user"}
    assert readonly.isdisjoint(sent)
    assert detail["is_bcs_managed"] is False
    expected = {k: v for k, v in item.items() if k not in {"time_delay", "access_lookback_periods"}}
    expected["query_configs"] = [{**query, "id": 4}]
    assert sent["items"] == [expected]
    assert query["id"] == id_type(4)
    assert sent["notice"] == {"user_groups": [6]} and sent["actions"] == [{"id": 7}]
    assert "time_delay" in item
    for invalid in [
        {"from_dashboard": {}},
        {"config_version": None},
        {"items": [{**item, "unknown": 0}]},
        {"items": [{**item, "query_configs": [{**query, "id": " 4"}]}]},
        {"items": [{**item, "query_configs": [{**query, "id": "4\n"}]}]},
        {"items": [{**item, "query_configs": [{**query, "id": True}]}]},
        {"confirm": False},
    ]:
        assert submit({**detail, **invalid}) == 400
    io.dispatch.assert_called_once()


def test_config_schema_reports_management_action_only():
    lookup = source_method(
        "kernel_api/resource/unified_mcp.py",
        "LookupToolSchemaResource.perform_request",
        get_tool_registry=registry.get_tool_registry,
        ValidationError=ValidationError,
    )
    schema = lookup(NS(), {"tool_name": "create_dashboard", "for_config": True})
    assert schema["permission"]["mode"] == "management"
    assert "MCP 权限优先" not in schema["description"]
    assert schema["permission"]["action_id"] == "manage_dashboard_v2"
    assert schema["permission"]["authorization_options"] == [
        {"minimum_grafana_role": "Editor"},
        {"business_action": "new_dashboard", "all_dashboards_action": "edit_single_dashboard"},
    ]
    assert schema["execution"]["requires_confirmation"] is True
    assert schema["input_schema"]["properties"]["configs"]["type"] == "object"
    with pytest.raises(ValidationError):
        lookup(NS(), {"tool_name": "search_logs", "for_config": True})


@pytest.mark.parametrize(
    "path,content",
    [
        ("rule/a.yaml", "{}"),
        ("grafana/a/b/c.json", "{}"),
        ("grafana/../a.json", "{}"),
        ("grafana/b.json", "[]"),
        ("grafana/b.json", "{"),
    ],
)
def test_config_dashboard_import_rejects_invalid_entries_as_a_batch(direct_gateway, io, path, content):
    params = {"bk_biz_id": "2", "configs": {"grafana/a.json": "{}", path: content}, "confirm": True}
    response, *_ = direct_gateway("create_dashboard", params)
    assert response.status_code == 400
    io.dispatch.assert_not_called()

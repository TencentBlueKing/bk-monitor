"""指标采集管理 MCP 的网关契约、双轨权限复用、业务归属与写确认测试。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from django.urls import include, path, resolve
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIRequestFactory

from bkmonitor.iam import ActionEnum
from bkmonitor.iam.definitions import Roles
from constants.mcp import get_mcp_permission_action_by_server_name
from core.drf_resource.routers import ResourceRouter
from kernel_api.resource import metric_collector_mcp
from kernel_api.unified_mcp import dispatcher
from kernel_api.unified_mcp.registry import NATIVE_PERMISSIONS, load_tool_registry
from kernel_api.views.v4 import metric_collector_mcp as mcp_views

ROOT = Path(__file__).resolve().parents[2]
QUERY_ACTION = ActionEnum.USING_METRIC_COLLECTION_MCP.id
EDIT_ACTION = ActionEnum.USING_METRIC_COLLECTION_EDIT_MCP.id

QUERY_TOOLS = (
    ("list_metric_collector_plugins", "GET", "list_plugins", "view_plugin_v2"),
    ("get_metric_collector_plugin", "GET", "get_plugin", "view_plugin_v2"),
    ("list_metric_collectors", "POST", "list_collectors", "view_collection_v2"),
    ("get_metric_collector", "GET", "get_collector", "view_collection_v2"),
    ("get_metric_collector_status", "GET", "get_collector_status", "view_collection_v2"),
    ("get_metric_collector_log", "GET", "get_collector_log", "view_collection_v2"),
)
EDIT_TOOLS = (
    ("create_metric_collector", "POST", "create_collector"),
    ("update_metric_collector", "POST", "update_collector"),
    ("toggle_metric_collector", "POST", "toggle_collector"),
    ("retry_metric_collector", "POST", "retry_collector"),
    ("clone_metric_collector", "POST", "clone_collector"),
    ("delete_metric_collector", "POST", "delete_collector"),
)


@pytest.fixture
def authenticated(mocker, settings):
    settings.ENABLE_MULTI_TENANT_MODE = True
    request = SimpleNamespace(
        user=SimpleNamespace(username="alice", tenant_id="tenant-a", is_authenticated=True),
        jwt=SimpleNamespace(is_valid=True, user={"username": "alice", "verified": True}),
        META={
            "HTTP_X_BK_TENANT_ID": "tenant-a",
            "HTTP_X_BKAPI_MCP_SERVER_NAME": "bk-monitor-prod-metric-collector-edit",
        },
        mcp_permission_source="none",
        skip_check=False,
    )
    mocker.patch.object(metric_collector_mcp, "get_request", return_value=request)
    mocker.patch("kernel_api.resource.mcp_response.get_request", return_value=request)
    mocker.patch("bkmonitor.utils.tenant.is_biz_in_tenant", return_value=True)
    permission = mocker.patch.object(metric_collector_mcp, "Permission")
    return request, permission


def test_metric_collector_mcp_contracts_routes_and_dual_permissions():
    yaml_path = ROOT / "support-files/apigw/resources/internal/user/metric_collector_mcp.yaml"
    paths = yaml.safe_load(yaml_path.read_text())["paths"]
    assert len(paths) == 12

    registry = load_tool_registry(native_tools=tuple(NATIVE_PERMISSIONS))
    router = ResourceRouter()
    router.register_module(mcp_views)
    urlconf = (path("api/v4/", include(router.urls)),)

    for tool_name, method, endpoint, expected_native in QUERY_TOOLS:
        tool = registry.get(tool_name)
        assert tool.category == "metric_collection"
        assert tool.iam_action == QUERY_ACTION
        assert tool.native_permission["action_id"] == expected_native
        assert tool.backend_method == method
        assert tool.backend_path == f"/api/v4/metric_collector_mcp/{endpoint}/"
        assert tool_name in dispatcher.TOOL_EXECUTORS
        assert (
            paths[f"/mcp/{tool_name}/"][method.lower()]["x-bk-apigateway-resource"]["authConfig"][
                "oauth2PersonalClientEnabled"
            ]
            is True
        )
        resolve(tool.backend_path, urlconf=urlconf)

    for tool_name, method, endpoint in EDIT_TOOLS:
        tool = registry.get(tool_name)
        assert tool.category == "metric_collection"
        assert tool.iam_action == EDIT_ACTION
        assert tool.native_permission["action_id"] == "manage_collection_v2"
        assert tool.backend_method == method
        assert tool.backend_path == f"/api/v4/metric_collector_mcp/{endpoint}/"
        assert tool_name in dispatcher.TOOL_EXECUTORS
        auth_cfg = paths[f"/mcp/{tool_name}/"][method.lower()]["x-bk-apigateway-resource"]["authConfig"]
        assert not auth_cfg.get("oauth2PersonalClientEnabled")
        resolve(tool.backend_path, urlconf=urlconf)

    assert get_mcp_permission_action_by_server_name("bk-monitor-prod-metric-collector-query") == QUERY_ACTION
    assert get_mcp_permission_action_by_server_name("bk-monitor-prod-metric-collector-edit") == EDIT_ACTION

    iam_json = json.loads((ROOT / "support-files/iam/0019_uptime_check_metric_collection_mcp.json").read_text())
    upserted_ids = {op["data"]["id"] for op in iam_json["operations"] if op["operation"] == "upsert_action"}
    assert {QUERY_ACTION, EDIT_ACTION} <= upserted_ids
    viewer_actions = {binding.action_id for binding in Roles.SPACE_VIEWER.actions}
    operator_actions = {binding.action_id for binding in Roles.SPACE_OPERATOR.actions}
    assert QUERY_ACTION in viewer_actions
    assert EDIT_ACTION in operator_actions


def test_direct_call_enforces_mcp_action_and_rejects_unverified_user(authenticated, mocker):
    request, permission = authenticated
    mocker.patch.object(metric_collector_mcp, "_get_owned_collect_config", return_value=SimpleNamespace(id=10))
    status_mock = mocker.patch.object(
        metric_collector_mcp.CollectTargetStatusResource,
        "request",
        return_value={"config_info": {"id": 10}, "contents": []},
    )

    result = metric_collector_mcp.GetMetricCollectorStatusResource().request(bk_biz_id="2", id=10)
    assert result["config_info"]["id"] == 10
    permission.assert_called_once_with("alice", bk_tenant_id="tenant-a")
    permission.return_value.is_allowed_by_biz.assert_called_once_with(2, QUERY_ACTION, raise_exception=True)
    status_mock.assert_called_once()

    request.jwt.user["verified"] = False
    with pytest.raises(PermissionDenied):
        metric_collector_mcp.GetMetricCollectorStatusResource().request(bk_biz_id="2", id=10)


def test_create_rejects_log_collect_type_and_mismatched_plugin(authenticated, mocker):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    base_payload = {
        "bk_biz_id": "2",
        "name": "nginx-exporter",
        "collect_type": "Log",
        "plugin_id": "nginx_exporter",
        "target_object_type": "HOST",
        "target_node_type": "INSTANCE",
        "target_nodes": [{"bk_host_id": 1}],
        "params": {"collector": {"period": 60}, "plugin": {}},
        "label": "component",
        "confirm": True,
    }
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(**base_payload)

    base_payload["collect_type"] = "Exporter"
    mocker.patch.object(
        metric_collector_mcp,
        "_get_visible_plugin",
        return_value=SimpleNamespace(plugin_id="nginx_exporter", plugin_type="Script"),
    )
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(**base_payload)


def test_update_forbids_changing_collect_type_or_plugin_id(authenticated, mocker):
    request, _ = authenticated
    request.mcp_permission_source = "native"
    mocker.patch.object(
        metric_collector_mcp,
        "_get_owned_collect_config",
        return_value=SimpleNamespace(id=10, collect_type="Exporter", plugin_id="redis_exporter"),
    )
    payload = {
        "bk_biz_id": "2",
        "id": 10,
        "name": "redis",
        "collect_type": "Exporter",
        "plugin_id": "other_plugin",
        "target_object_type": "HOST",
        "target_node_type": "INSTANCE",
        "target_nodes": [{"bk_host_id": 1}],
        "params": {"collector": {"period": 60}, "plugin": {}},
        "label": "component",
        "confirm": True,
    }
    with pytest.raises(ValidationError):
        metric_collector_mcp.UpdateMetricCollectorResource().request(**payload)


def test_retry_switches_between_single_instance_and_batch_and_route_works(authenticated, mocker):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    mocker.patch.object(metric_collector_mcp, "_get_owned_collect_config", return_value=SimpleNamespace(id=10))
    single_retry = mocker.patch.object(metric_collector_mcp.RetryTargetNodesResource, "request", return_value="success")
    batch_retry = mocker.patch.object(metric_collector_mcp.BatchRetryConfigResource, "request", return_value="success")

    router = ResourceRouter()
    router.register_module(mcp_views)
    match = resolve("/api/v4/metric_collector_mcp/retry_collector/", urlconf=(path("api/v4/", include(router.urls)),))

    resp_single = match.func(
        APIRequestFactory().post(
            "/api/v4/metric_collector_mcp/retry_collector/",
            {"bk_biz_id": "2", "id": 10, "instance_id": "host|instance|host|1", "confirm": True},
            format="json",
        ),
        **match.kwargs,
    )
    assert resp_single.status_code == 200
    single_retry.assert_called_once_with(bk_biz_id=2, id=10, instance_id="host|instance|host|1")
    batch_retry.assert_not_called()

    resp_batch = match.func(
        APIRequestFactory().post(
            "/api/v4/metric_collector_mcp/retry_collector/",
            {"bk_biz_id": "2", "id": 10, "confirm": True},
            format="json",
        ),
        **match.kwargs,
    )
    assert resp_batch.status_code == 200
    batch_retry.assert_called_once_with(bk_biz_id=2, id=10)


def test_list_collectors_refresh_status_paginates_after_excluding_unsupported_types(authenticated, mocker):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"

    config = SimpleNamespace(
        id=21,
        bk_biz_id=2,
        name="redis-metrics",
        collect_type="Exporter",
        plugin_id="redis_exporter",
        label="component",
        target_object_type="HOST",
        last_operation="CREATE",
        operation_result="DEPLOYING",
        cache_data={"total_instance_count": 2, "error_instance_count": 0},
        update_user="alice",
        update_time=None,
        deployment_config=SimpleNamespace(
            target_node_type="INSTANCE",
            target_nodes=[{"bk_host_id": 1}, {"bk_host_id": 2}],
            subscription_id=901,
            plugin_version=SimpleNamespace(
                config_version=1,
                info_version=2,
                info=SimpleNamespace(plugin_display_name="Redis Exporter"),
            ),
        ),
    )

    queryset = mocker.MagicMock()
    queryset.select_related.return_value = queryset
    queryset.filter.return_value = queryset
    queryset.exclude.return_value = queryset
    queryset.order_by.return_value = queryset
    queryset.count.return_value = 3
    queryset.__getitem__.return_value = [config]
    mocker.patch.object(metric_collector_mcp.CollectConfigMeta, "objects", queryset)

    def _refresh(configs, bk_tenant_id):
        assert configs == [config]
        assert bk_tenant_id == "tenant-a"
        configs[0].operation_result = "SUCCESS"
        configs[0].cache_data = {"total_instance_count": 2, "error_instance_count": 1}

    refresh_mock = mocker.patch.object(
        metric_collector_mcp.CollectConfigListResource,
        "get_realtime_data",
        side_effect=_refresh,
    )

    result = metric_collector_mcp.ListMetricCollectorsResource().request(
        bk_biz_id="2",
        refresh_status=True,
        page=1,
        page_size=1,
    )

    queryset.exclude.assert_called_once_with(collect_type__in=metric_collector_mcp.EXCLUDED_COLLECT_TYPES)
    refresh_mock.assert_called_once_with([config], "tenant-a")
    assert result["count"] == 3
    assert len(result["results"]) == 1
    assert result["results"][0]["operation_result"] == "SUCCESS"
    assert result["results"][0]["error_instance_count"] == 1

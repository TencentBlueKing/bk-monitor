"""拨测配置 MCP 的网关契约、双轨权限复用、公共节点鉴权与业务隔离测试。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from bk_monitor_base.uptime_check import (
    UptimeCheckGroup,
    UptimeCheckNode,
    UptimeCheckNodeIPType,
    UptimeCheckTask,
    UptimeCheckTaskProtocol,
    UptimeCheckTaskStatus,
)
from django.urls import include, path, resolve
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIRequestFactory

from bkmonitor.iam import ActionEnum
from bkmonitor.iam.definitions import Roles
from constants.mcp import get_mcp_permission_action_by_server_name
from core.drf_resource.exceptions import CustomException
from core.drf_resource.routers import ResourceRouter
from kernel_api.resource import unified_mcp, uptime_check_mcp
from kernel_api.unified_mcp import dispatcher
from kernel_api.unified_mcp.registry import NATIVE_PERMISSIONS, load_tool_registry, resolve_readonly_tool
from kernel_api.views.v4 import unified_mcp as unified_views
from kernel_api.views.v4 import uptime_check_mcp as mcp_views

ROOT = Path(__file__).resolve().parents[2]
QUERY_ACTION = ActionEnum.USING_UPTIME_CHECK_MCP.id
EDIT_ACTION = ActionEnum.USING_UPTIME_CHECK_EDIT_MCP.id

QUERY_TOOLS = (
    ("list_uptime_check_nodes", "GET", "list_nodes"),
    ("list_uptime_check_tasks", "POST", "list_tasks"),
    ("get_uptime_check_task", "GET", "get_task"),
    ("get_uptime_check_task_metrics", "POST", "get_task_metrics"),
    ("get_uptime_check_task_status", "GET", "get_task_status"),
    ("list_uptime_check_groups", "GET", "list_groups"),
)
EDIT_TOOLS = (
    ("run_uptime_check_test", "POST", "run_test"),
    ("add_uptime_check_task", "POST", "add_task"),
    ("update_uptime_check_task", "POST", "update_task"),
    ("apply_uptime_check_task", "POST", "apply_task"),
    ("toggle_uptime_check_task", "POST", "toggle_task"),
    ("clone_uptime_check_task", "POST", "clone_task"),
    ("remove_uptime_check_task", "POST", "remove_task"),
)


@pytest.fixture
def authenticated(mocker, settings):
    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.ENABLE_PUBLIC_SYNTHETIC_LOCATION_AUTH = True
    settings.ENABLE_UPTIMECHECK_TEST = True
    request = SimpleNamespace(
        user=SimpleNamespace(username="alice", tenant_id="tenant-a", is_authenticated=True),
        jwt=SimpleNamespace(is_valid=True, user={"username": "alice", "verified": True}),
        META={"HTTP_X_BK_TENANT_ID": "tenant-a", "HTTP_X_BKAPI_MCP_SERVER_NAME": "bk-monitor-prod-uptime-check-edit"},
        mcp_permission_source="none",
        skip_check=False,
    )
    mocker.patch.object(uptime_check_mcp, "get_request", return_value=request)
    mocker.patch("kernel_api.resource.mcp_response.get_request", return_value=request)
    mocker.patch("bkmonitor.utils.tenant.is_biz_in_tenant", return_value=True)
    permission = mocker.patch.object(uptime_check_mcp, "Permission")
    return request, permission


def _sample_task(bk_biz_id: int = 2, task_id: int = 101, status=UptimeCheckTaskStatus.RUNNING):
    return UptimeCheckTask(
        bk_tenant_id="tenant-a",
        id=task_id,
        bk_biz_id=bk_biz_id,
        name="sg-ping-check",
        protocol=UptimeCheckTaskProtocol.ICMP,
        config={"period": 60, "ip_list": ["127.0.0.1"], "max_rtt": 1000, "total_num": 3, "size": 68},
        node_ids=[11],
        group_ids=[21],
        status=status,
        independent_dataid=True,
    )


def _sample_node(node_id: int = 11, bk_biz_id: int = 2, is_common: bool = False, biz_scope=None):
    return UptimeCheckNode(
        bk_tenant_id="tenant-a",
        id=node_id,
        bk_biz_id=bk_biz_id,
        name="新加坡电信",
        ip="127.0.0.1",
        bk_host_id=1001,
        plat_id=0,
        ip_type=UptimeCheckNodeIPType.IPv4,
        location={"country": "新加坡", "city": "新加坡"},
        carrieroperator="电信",
        is_common=is_common,
        biz_scope=biz_scope or [],
    )


@pytest.fixture
def http_task_with_credentials():
    return UptimeCheckTask(
        bk_tenant_id="tenant-a",
        bk_biz_id=4321,
        id=101,
        name="http-check",
        protocol=UptimeCheckTaskProtocol.HTTP,
        config={
            "urls": "https://example.test/health?session=mock-url-value#mock-fragment-value",
            "method": "GET",
            "period": 60,
            "authorize": {"auth_type": "bearer_token", "auth_config": {"token": "mock-auth-value"}},
            "headers": [{"key": "X-Custom-Header", "value": "mock-header-value"}],
            "query_params": [{"key": "session", "value": "mock-query-value"}],
            "body": {"data_type": "raw", "content": "mock-body-value"},
        },
    )


@pytest.mark.parametrize("with_config", [False, True])
def test_list_tasks_returns_safe_config_and_target(authenticated, mocker, http_task_with_credentials, with_config):
    task = http_task_with_credentials
    config = task.config
    urls = [
        config["urls"],
        "https://http-user:mock-userinfo-value@example.test/ready",
        "https://example.test/token=mock-path-value",
    ]
    raw_item = {"protocol": task.protocol.value, "target": {"type": "url", "preview": urls}}
    if with_config:
        raw_item["config"] = config
    mocker.patch.object(uptime_check_mcp.UptimeCheckTaskQueryResource, "request", return_value={"results": [raw_item]})

    result = uptime_check_mcp.ListUptimeCheckTasksResource().request(bk_biz_id=task.bk_biz_id, with_config=with_config)
    item = result["results"][0]
    assert item["target"]["preview"] == [
        "https://example.test/health",
        "https://example.test/ready",
        uptime_check_mcp.REDACTED_VALUE,
    ]
    assert ("config" in item) == with_config
    assert "mock-" not in json.dumps(item)
    assert raw_item["target"]["preview"] == urls


@pytest.mark.parametrize("tool", ["get_uptime_check_task", "add_uptime_check_task", "update_uptime_check_task"])
def test_task_tools_keep_credentials_out_of_responses(authenticated, mocker, http_task_with_credentials, tool):
    task = http_task_with_credentials
    mocker.patch.object(uptime_check_mcp, "get_task", return_value=task)
    mocker.patch.object(uptime_check_mcp, "list_tasks", return_value=[])
    save = mocker.patch.object(uptime_check_mcp, "save_task", return_value=task.id)
    args = {"bk_biz_id": task.bk_biz_id}
    if tool == "add_uptime_check_task":
        node = _sample_node(bk_biz_id=task.bk_biz_id)
        mocker.patch.object(uptime_check_mcp, "list_nodes", return_value=[node])
        args.update(
            name=task.name, protocol=task.protocol.value, config=task.config, node_id_list=[node.id], confirm=True
        )
    else:
        args["task_id"] = task.id
        if tool == "update_uptime_check_task":
            args.update(name="renamed-http-check", confirm=True)

    result = dispatcher.TOOL_EXECUTORS[tool](args)

    assert result["config"]["period"] == 60
    assert "mock-" not in json.dumps(result, default=str)
    if tool != "get_uptime_check_task":
        assert save.call_args.kwargs["task"].config["authorize"]["auth_config"]["token"] == "mock-auth-value"
    assert task.config["headers"][0]["value"] == "mock-header-value"


def test_task_status_sanitizes_collector_diagnostics(authenticated, mocker, http_task_with_credentials):
    task = http_task_with_credentials
    task.status = UptimeCheckTaskStatus.START_FAILED
    mocker.patch.object(uptime_check_mcp, "get_task", return_value=task)
    mocker.patch.object(uptime_check_mcp, "refresh_task_status", return_value={})
    raw_logs = [
        {
            "message": f"Connection timeout: {task.config['urls']}",
            "config": task.config,
            "headers": task.config["headers"],
            "code": "TIMEOUT",
        },
        "Authorization: Bearer mock-log-value",
        '{"headers":{"X-Custom-Header":"mock-embedded-value"}}',
    ]
    mocker.patch.object(uptime_check_mcp, "list_collector_logs", return_value=raw_logs)

    result = uptime_check_mcp.GetUptimeCheckTaskStatusResource().request(bk_biz_id=task.bk_biz_id, task_id=task.id)

    assert result["error_log"][0] == {"message": "Connection timeout: https://example.test/health", "code": "TIMEOUT"}
    assert "mock-" not in json.dumps(result)
    assert raw_logs[0]["config"]["headers"][0]["value"] == "mock-header-value"


def test_run_test_keeps_credentials_out_of_error_response(authenticated, mocker, http_task_with_credentials):
    task = http_task_with_credentials
    node = _sample_node(bk_biz_id=task.bk_biz_id)
    mocker.patch.object(uptime_check_mcp, "list_nodes", return_value=[node])
    probe = mocker.patch.object(
        uptime_check_mcp.TestTaskResource,
        "request",
        side_effect=CustomException(f"Connection timeout: {task.config['urls']}"),
    )

    with pytest.raises(CustomException) as raised:
        uptime_check_mcp.RunUptimeCheckTestResource().request(
            bk_biz_id=task.bk_biz_id,
            protocol=task.protocol.value,
            config=task.config,
            node_id_list=[node.id],
            confirm=True,
        )

    assert "Connection timeout: https://example.test/health" in str(raised.value)
    assert "mock-" not in str(raised.value)
    assert probe.call_args.kwargs["config"] == task.config


def test_uptime_check_mcp_contracts_routes_and_dual_permissions():
    yaml_path = ROOT / "support-files/apigw/resources/internal/user/uptime_check_mcp.yaml"
    paths = yaml.safe_load(yaml_path.read_text())["paths"]
    assert len(paths) == 13

    registry = load_tool_registry(native_tools=tuple(NATIVE_PERMISSIONS))
    router = ResourceRouter()
    router.register_module(mcp_views)
    urlconf = (path("api/v4/", include(router.urls)),)

    for tool_name, method, endpoint in QUERY_TOOLS:
        tool = registry.get(tool_name)
        assert tool.category == "uptime_check"
        assert tool.iam_action == QUERY_ACTION
        assert tool.native_permission["action_id"] == "view_synthetic_v2"
        assert tool.backend_method == method
        assert tool.backend_path == f"/api/v4/uptime_check_mcp/{endpoint}/"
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
        assert tool.category == "uptime_check"
        assert tool.iam_action == EDIT_ACTION
        assert tool.native_permission["action_id"] == "manage_synthetic_v2"
        assert tool.risk == "mutation"
        assert tool.requires_confirmation and tool.forwards_confirmation
        assert "confirm" in tool.input_schema["required"]
        assert tool.backend_method == method
        assert tool.backend_path == f"/api/v4/uptime_check_mcp/{endpoint}/"
        assert tool_name in dispatcher.TOOL_EXECUTORS
        auth_cfg = paths[f"/mcp/{tool_name}/"][method.lower()]["x-bk-apigateway-resource"]["authConfig"]
        assert auth_cfg.get("oauth2PersonalClientEnabled", False) is (tool_name != "run_uptime_check_test")
        resolve(tool.backend_path, urlconf=urlconf)

    assert get_mcp_permission_action_by_server_name("bk-monitor-prod-uptime-check-query") == QUERY_ACTION
    assert get_mcp_permission_action_by_server_name("bk-monitor-prod-uptime-check-edit") == EDIT_ACTION

    iam_json = json.loads((ROOT / "support-files/iam/0019_uptime_check_metric_collection_mcp.json").read_text())
    upserted_ids = {op["data"]["id"] for op in iam_json["operations"] if op["operation"] == "upsert_action"}
    assert {QUERY_ACTION, EDIT_ACTION} <= upserted_ids
    viewer_actions = {binding.action_id for binding in Roles.SPACE_VIEWER.actions}
    operator_actions = {binding.action_id for binding in Roles.SPACE_OPERATOR.actions}
    assert QUERY_ACTION in viewer_actions
    assert EDIT_ACTION in operator_actions


def test_direct_call_enforces_mcp_action_and_skips_when_already_checked(authenticated, mocker):
    request, permission = authenticated
    mocker.patch.object(
        uptime_check_mcp,
        "list_groups",
        return_value=[UptimeCheckGroup(bk_tenant_id="tenant-a", id=1, bk_biz_id=2, name="g1", task_ids=[101])],
    )

    result = uptime_check_mcp.ListUptimeCheckGroupsResource().request(bk_biz_id="2")
    assert result["count"] == 1
    permission.assert_called_once_with("alice", bk_tenant_id="tenant-a")
    permission.return_value.is_allowed_by_biz.assert_called_once_with(2, QUERY_ACTION, raise_exception=True)

    # 已由双轨权限复用（native 或 legacy）放行时，Mixin 不再覆盖二次检查
    permission.reset_mock()
    request.mcp_permission_source = "native"
    result = uptime_check_mcp.ListUptimeCheckGroupsResource().request(bk_biz_id="2")
    assert result["count"] == 1
    permission.assert_not_called()


def test_unverified_user_rejected(authenticated):
    request, _ = authenticated
    request.jwt.user["verified"] = False
    with pytest.raises(PermissionDenied):
        uptime_check_mcp.ListUptimeCheckGroupsResource().request(bk_biz_id="2")


@pytest.mark.parametrize(
    ("endpoint", "tool_name"),
    [("get_task", "get_uptime_check_task"), ("get_task_status", "get_uptime_check_task_status")],
)
def test_missing_task_is_not_found_in_standalone_and_unified(authenticated, mocker, settings, endpoint, tool_name):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    request.unified_mcp_permission_checked = True
    settings.MCP_NATIVE_PERMISSION_TOOLS = []
    mocker.patch.object(unified_mcp, "get_request", return_value=request)
    mocker.patch.object(uptime_check_mcp, "get_task", side_effect=uptime_check_mcp.UptimeCheckTaskModel.DoesNotExist)
    refresh = mocker.patch.object(uptime_check_mcp, "refresh_task_status")

    router = ResourceRouter()
    router.register_module(mcp_views)
    router.register_module(unified_views)
    urlconf = (path("api/v4/", include(router.urls)),)
    factory = APIRequestFactory()
    args = {"bk_biz_id": "2", "task_id": 101}
    standalone_url = f"/api/v4/uptime_check_mcp/{endpoint}/"
    unified_url = "/api/v4/unified_mcp/execute_tool/"
    for api_request in (
        factory.get(standalone_url, args),
        factory.post(unified_url, {"tool_name": tool_name, "tool_args": args}, format="json"),
    ):
        match = resolve(api_request.path, urlconf=urlconf)
        response = match.func(api_request, **match.kwargs)
        assert response.status_code == 200
        assert response.data["code"] == 404
        assert response.data["result"] is False
        assert "拨测任务 101 在当前业务下不存在" in response.data["message"]
    refresh.assert_not_called()


def test_write_tools_require_confirm_true(authenticated):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    with pytest.raises(ValidationError):
        uptime_check_mcp.ApplyUptimeCheckTaskResource().request(bk_biz_id="2", task_id=101, confirm=False)


@pytest.mark.parametrize("extra", [{}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}])
def test_probe_requires_explicit_confirmation_before_dispatch(authenticated, mocker, extra):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    args = {"bk_biz_id": "2", "protocol": "ICMP", "config": {}, "node_id_list": [11], **extra}
    probe = mocker.patch.object(uptime_check_mcp.TestTaskResource, "request")
    with pytest.raises(ValidationError, match="confirm"):
        uptime_check_mcp.RunUptimeCheckTestResource().request(**args)
    probe.assert_not_called()


def test_probe_keeps_gateway_identity_check():
    tool = resolve_readonly_tool("POST", "/api/v4/uptime_check_mcp/run_test/")
    assert tool.name == "run_uptime_check_test"
    assert not tool.personal_enabled


def test_list_nodes_filters_visibility_and_facets(authenticated, mocker):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    nodes = [
        _sample_node(node_id=11, bk_biz_id=2, is_common=False),
        _sample_node(node_id=12, bk_biz_id=99, is_common=True, biz_scope=[2]),
        _sample_node(node_id=13, bk_biz_id=99, is_common=True, biz_scope=[3]),
        _sample_node(node_id=14, bk_biz_id=99, is_common=False),
    ]
    mocker.patch.object(uptime_check_mcp, "list_nodes", return_value=nodes)
    mocker.patch.object(uptime_check_mcp, "list_tasks", return_value=[_sample_task()])

    res = uptime_check_mcp.ListUptimeCheckNodesResource().request(bk_biz_id="2")
    assert [item["id"] for item in res["results"]] == [11, 12]
    assert res["results"][0]["task_num"] == 1


def test_public_node_requires_public_location_permission_and_blocks_foreign_private_node(authenticated, mocker):
    request, permission = authenticated
    request.mcp_permission_source = "native"
    mocker.patch.object(
        uptime_check_mcp,
        "list_nodes",
        return_value=[_sample_node(node_id=12, bk_biz_id=99, is_common=True, biz_scope=[])],
    )
    test_mock = mocker.patch.object(uptime_check_mcp.TestTaskResource, "request", return_value="ok")

    res = uptime_check_mcp.RunUptimeCheckTestResource().request(
        bk_biz_id="2",
        protocol="ICMP",
        config={"period": 60, "ip_list": ["127.0.0.1"]},
        node_id_list=[12],
        confirm=True,
    )
    assert res == "ok"
    test_mock.assert_called_once()
    assert "confirm" not in test_mock.call_args.kwargs
    permission.return_value.is_allowed.assert_called_once_with(
        ActionEnum.USE_PUBLIC_SYNTHETIC_LOCATION, raise_exception=True
    )

    mocker.patch.object(
        uptime_check_mcp,
        "list_nodes",
        return_value=[_sample_node(node_id=14, bk_biz_id=99, is_common=False)],
    )
    with pytest.raises(ValidationError):
        uptime_check_mcp.RunUptimeCheckTestResource().request(
            bk_biz_id="2",
            protocol="ICMP",
            config={"period": 60, "ip_list": ["127.0.0.1"]},
            node_id_list=[14],
            confirm=True,
        )


def test_remove_running_task_stops_before_delete_and_view_route_works(authenticated, mocker):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    mocker.patch.object(uptime_check_mcp, "get_task", return_value=_sample_task(status=UptimeCheckTaskStatus.RUNNING))
    control = mocker.patch.object(uptime_check_mcp, "control_task")
    delete = mocker.patch.object(uptime_check_mcp, "delete_task")

    router = ResourceRouter()
    router.register_module(mcp_views)
    match = resolve("/api/v4/uptime_check_mcp/remove_task/", urlconf=(path("api/v4/", include(router.urls)),))
    response = match.func(
        APIRequestFactory().post(
            "/api/v4/uptime_check_mcp/remove_task/",
            {"bk_biz_id": "2", "task_id": 101, "confirm": True},
            format="json",
        ),
        **match.kwargs,
    )
    assert response.status_code == 200
    control.assert_called_once_with(bk_tenant_id="tenant-a", bk_biz_id=2, task_id=101, action="stop", operator="alice")
    delete.assert_called_once_with(bk_tenant_id="tenant-a", bk_biz_id=2, task_id=101, operator="alice")

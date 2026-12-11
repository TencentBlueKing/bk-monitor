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


def _fake_qcloud_plugin_config():
    return {
        "plugin_display_name": "腾讯云指标采集",
        "label": "os",
        "tag": "cloud",
        "collector_json": {"template": "helm-template-body"},
    }


def _fake_qcloud_configmap_yaml(*, access_key="", secret_key="", token=""):
    cred_lines = ["      region: ap-guangzhou"]
    if access_key:
        cred_lines.append(f"      access_key: {access_key}")
    if secret_key:
        cred_lines.append(f"      secret_key: {secret_key}")
    if token:
        cred_lines.append(f"      token: {token}")
    cred_block = "\n".join(cred_lines)
    return (
        "apiVersion: v1\n"
        "kind: ConfigMap\n"
        "metadata:\n"
        "  name: demo-qcloud\n"
        "data:\n"
        "  qcloud.yml: |\n"
        "    credential:\n"
        f"{cred_block}\n"
        "    products:\n"
        "      - namespace: QCE/CVM\n"
    )


def _mock_plugin_list_orm(mocker, *, db_plugins=(), db_versions=(), has_non_k8s_same_name=False):
    meta_qs = mocker.MagicMock()
    meta_qs.filter.return_value = meta_qs
    meta_qs.exclude.return_value = meta_qs
    meta_qs.exists.return_value = has_non_k8s_same_name
    meta_qs.values_list.return_value = [p.plugin_id for p in db_plugins]
    meta_qs.__iter__.side_effect = lambda: iter(db_plugins)
    mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)

    ver_qs = mocker.MagicMock()
    ver_qs.filter.return_value = ver_qs
    ver_qs.select_related.return_value = ver_qs
    ver_qs.defer.return_value = ver_qs
    ver_qs.order_by.return_value = list(db_versions)
    mocker.patch.object(metric_collector_mcp.PluginVersionHistory, "objects", ver_qs)

    cfg_qs = mocker.MagicMock()
    cfg_qs.filter.return_value = cfg_qs
    cfg_qs.count.return_value = 2
    cfg_qs.values.return_value = cfg_qs
    cfg_qs.annotate.return_value = []
    mocker.patch.object(metric_collector_mcp.CollectConfigMeta, "objects", cfg_qs)


def test_list_plugins_injects_pinned_qcloud_virtual_entry_and_paginates(authenticated, mocker, settings):
    from datetime import datetime

    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()

    p1 = SimpleNamespace(plugin_id="p_old", plugin_type="Exporter", bk_biz_id=0, label="os", tag="")
    p2 = SimpleNamespace(plugin_id="p_new", plugin_type="Exporter", bk_biz_id=2, label="os", tag="")
    v1 = SimpleNamespace(
        plugin_id="p_old",
        is_release=True,
        config_version=1,
        info_version=1,
        config=SimpleNamespace(is_support_remote=False),
        info=SimpleNamespace(plugin_display_name="Old Plugin"),
        update_user="bob",
        update_time=datetime(2026, 1, 1, 0, 0, 0),
    )
    v2 = SimpleNamespace(
        plugin_id="p_new",
        is_release=True,
        config_version=1,
        info_version=1,
        config=SimpleNamespace(is_support_remote=True),
        info=SimpleNamespace(plugin_display_name="New Plugin"),
        update_user="alice",
        update_time=datetime(2026, 2, 1, 0, 0, 0),
    )
    _mock_plugin_list_orm(mocker, db_plugins=[p1, p2], db_versions=[v1, v2])

    page1 = metric_collector_mcp.ListMetricCollectorPluginsResource().request(bk_biz_id="2", page=1, page_size=2)
    assert page1["count"] == 3
    assert [row["plugin_id"] for row in page1["results"]] == ["qcloud_exporter", "p_new"]
    assert page1["results"][0]["plugin_type"] == "K8S"
    assert page1["results"][0]["related_conf_count"] == 2

    page2 = metric_collector_mcp.ListMetricCollectorPluginsResource().request(bk_biz_id="2", page=2, page_size=2)
    assert page2["count"] == 3
    assert [row["plugin_id"] for row in page2["results"]] == ["p_old"]

    # DB 无真实插件但环境已配置时，不早退返回空页
    _mock_plugin_list_orm(mocker, db_plugins=[], db_versions=[])
    only_virtual = metric_collector_mcp.ListMetricCollectorPluginsResource().request(bk_biz_id="2", plugin_type="K8S")
    assert only_virtual["count"] == 1
    assert only_virtual["results"][0]["plugin_id"] == "qcloud_exporter"

    # 过滤条件不命中（status=debug / labels / search_key）或配置为空时不注入
    assert (
        metric_collector_mcp.ListMetricCollectorPluginsResource().request(bk_biz_id="2", status="debug")["count"] == 0
    )
    assert (
        metric_collector_mcp.ListMetricCollectorPluginsResource().request(bk_biz_id="2", labels="component")["count"]
        == 0
    )
    assert (
        metric_collector_mcp.ListMetricCollectorPluginsResource().request(bk_biz_id="2", search_key="unmatched")[
            "count"
        ]
        == 0
    )

    # 同名非 K8S 普通插件存在时不重复注入虚拟条目
    _mock_plugin_list_orm(mocker, db_plugins=[], db_versions=[], has_non_k8s_same_name=True)
    assert metric_collector_mcp.ListMetricCollectorPluginsResource().request(bk_biz_id="2")["count"] == 0

    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = {}
    _mock_plugin_list_orm(mocker, db_plugins=[], db_versions=[])
    assert metric_collector_mcp.ListMetricCollectorPluginsResource().request(bk_biz_id="2")["count"] == 0


def test_get_plugin_qcloud_virtual_business_conflict_and_ordinary_regression(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()

    # 1) base ID（无 DB 行）返回 ConfigMap 虚拟表单，无 logo/signature
    meta_qs = mocker.MagicMock()
    meta_qs.filter.return_value = meta_qs
    meta_qs.first.return_value = None
    mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)
    virtual_detail = metric_collector_mcp.GetMetricCollectorPluginResource().request(
        bk_biz_id="2", plugin_id="qcloud_exporter"
    )
    assert virtual_detail["config_mode"] == "configmap"
    assert [item["name"] for item in virtual_detail["config_json"]] == ["access_key", "secret_key", "configmaps"]
    assert "logo" not in virtual_detail
    assert "signature" not in virtual_detail
    assert virtual_detail["label"] == "os"

    # 2) 业务后缀 ID（有 DB 行）同样返回 ConfigMap 表单，且不修改模型源 collector_json.template
    source_collector_json = {"template": "helm-template-body"}
    biz_plugin = SimpleNamespace(
        plugin_id="qcloud_exporter_2",
        plugin_type="K8S",
        bk_biz_id=2,
        refresh_metric_json=mocker.MagicMock(),
        get_plugin_detail=lambda: {
            "plugin_id": "qcloud_exporter_2",
            "plugin_type": "K8S",
            "label": "os",
            "logo": "base64-big-logo",
            "signature": "sig",
            "collector_json": source_collector_json,
        },
    )
    meta_qs.first.return_value = biz_plugin
    biz_detail = metric_collector_mcp.GetMetricCollectorPluginResource().request(
        bk_biz_id="2", plugin_id="qcloud_exporter_2"
    )
    assert biz_detail["config_mode"] == "configmap"
    assert biz_detail["collector_json"] == {}
    assert "logo" not in biz_detail
    assert source_collector_json["template"] == "helm-template-body"
    biz_plugin.refresh_metric_json.assert_not_called()

    # 3) 同租户异业务 K8S 冲突拒绝
    meta_qs.first.return_value = SimpleNamespace(plugin_id="qcloud_exporter_2", plugin_type="K8S", bk_biz_id=999)
    with pytest.raises(ValidationError):
        metric_collector_mcp.GetMetricCollectorPluginResource().request(bk_biz_id="2", plugin_id="qcloud_exporter_2")

    # 4) 同名非 K8S 普通插件回落原普通插件语义，不被改投影
    ordinary_same_name = SimpleNamespace(
        plugin_id="qcloud_exporter",
        plugin_type="Exporter",
        bk_biz_id=2,
        refresh_metric_json=mocker.MagicMock(),
        get_plugin_detail=lambda: {"plugin_id": "qcloud_exporter", "plugin_type": "Exporter", "config_json": []},
    )
    meta_qs.first.return_value = ordinary_same_name
    mocker.patch.object(metric_collector_mcp, "_get_visible_plugin", return_value=ordinary_same_name)
    same_name_detail = metric_collector_mcp.GetMetricCollectorPluginResource().request(
        bk_biz_id="2", plugin_id="qcloud_exporter"
    )
    assert "config_mode" not in same_name_detail
    ordinary_same_name.refresh_metric_json.assert_called_once()

    # 5) 普通插件原样返回
    ordinary = SimpleNamespace(
        plugin_id="redis_exporter",
        plugin_type="Exporter",
        bk_biz_id=0,
        refresh_metric_json=mocker.MagicMock(),
        get_plugin_detail=lambda: {"plugin_id": "redis_exporter", "plugin_type": "Exporter", "config_json": []},
    )
    mocker.patch.object(metric_collector_mcp, "_get_visible_plugin", return_value=ordinary)
    ordinary_detail = metric_collector_mcp.GetMetricCollectorPluginResource().request(
        bk_biz_id="2", plugin_id="redis_exporter"
    )
    assert "config_mode" not in ordinary_detail
    ordinary.refresh_metric_json.assert_called_once()


def test_create_qcloud_layered_validation_and_slot_protection(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    save_mock = mocker.patch.object(
        metric_collector_mcp.SaveCollectConfigResource,
        "request",
        return_value={"id": 100, "deployment_id": 200, "can_rollback": False},
    )

    def _set_existing_plugins(rows, *, has_non_k8s_same_name=False):
        meta_qs = mocker.MagicMock()
        meta_qs.filter.return_value = meta_qs
        meta_qs.exclude.return_value = meta_qs
        meta_qs.exists.return_value = has_non_k8s_same_name
        meta_qs.__iter__.side_effect = lambda: iter(rows)
        meta_qs.first.return_value = rows[0] if rows else None
        mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)

    def _payload(**overrides):
        base = {
            "bk_biz_id": "2",
            "name": "qcloud-demo",
            "collect_type": "K8S",
            "plugin_id": "qcloud_exporter",
            "target_object_type": "CLUSTER",
            "target_node_type": "CLUSTER",
            "target_nodes": [],
            "params": {
                "collector": {"period": 60, "timeout": 60},
                "plugin": {
                    "config_mode": "configmap",
                    "access_key": "fake-ak",
                    "secret_key": "fake-sk",
                    "configmaps": [
                        {
                            "uid": "550e8400-e29b-41d4-a716-446655440000",
                            "filename": "demo.yaml",
                            "content": _fake_qcloud_configmap_yaml(),
                        }
                    ],
                },
            },
            "label": "os",
            "confirm": True,
        }
        base.update(overrides)
        return base

    # 1) base ID 漏 config_mode -> 400 且不调用 SaveCollectConfigResource
    _set_existing_plugins([])
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(
            **_payload(params={"collector": {"period": 60}, "plugin": {}})
        )
    save_mock.assert_not_called()

    # 2) 新业务后缀 ID（无 DB 行）漏 config_mode -> 400 且不调用保存
    _set_existing_plugins([])
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(
            **_payload(plugin_id="qcloud_exporter_2", params={"collector": {"period": 60}, "plugin": {}})
        )
    save_mock.assert_not_called()

    # 3) 后缀 ID 带 configmaps 却漏 config_mode / 非法 config_mode -> 400 且不调用保存
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(
            **_payload(
                plugin_id="qcloud_exporter_2",
                params={"collector": {"period": 60}, "plugin": {"configmaps": []}},
            )
        )
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(
            **_payload(
                plugin_id="qcloud_exporter_2",
                params={"collector": {"period": 60}, "plugin": {"config_mode": "legacy"}},
            )
        )
    save_mock.assert_not_called()

    # 4) 槽位冲突保护：同名非 K8S 存量插件或异业务 K8S 槽位占用 -> 400 且不调用保存
    _set_existing_plugins([SimpleNamespace(plugin_id="qcloud_exporter_2", plugin_type="Exporter", bk_biz_id=2)])
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(**_payload())
    _set_existing_plugins([SimpleNamespace(plugin_id="qcloud_exporter_2", plugin_type="K8S", bk_biz_id=999)])
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(**_payload())
    save_mock.assert_not_called()

    # 5) 缺明文凭据 / 带 metric_relabel_configs / 超出回读总量上限 -> 400 且不调用保存
    _set_existing_plugins([])
    bad_cred = _payload()
    bad_cred["params"]["plugin"]["secret_key"] = ""
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(**bad_cred)
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(
            **_payload(metric_relabel_configs=[{"action": "keep"}])
        )
    mocker.patch.object(metric_collector_mcp, "get_max_response_bytes", return_value=64)
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(**_payload())
    mocker.patch.object(metric_collector_mcp, "get_max_response_bytes", return_value=5 * 1024 * 1024)
    save_mock.assert_not_called()

    # 6) 合法 base ID 与新业务后缀 ID 显式 ConfigMap 均可放行保存
    res_base = metric_collector_mcp.CreateMetricCollectorResource().request(**_payload())
    assert res_base["id"] == 100
    res_suffix = metric_collector_mcp.CreateMetricCollectorResource().request(**_payload(plugin_id="qcloud_exporter_2"))
    assert res_suffix["id"] == 100
    assert save_mock.call_count == 2

    # 7) 已有 DB 行的后缀 ID 走旧表单仍兼容放行
    _set_existing_plugins([SimpleNamespace(plugin_id="qcloud_exporter_2", plugin_type="K8S", bk_biz_id=2)])
    metric_collector_mcp.CreateMetricCollectorResource().request(
        **_payload(
            plugin_id="qcloud_exporter_2",
            params={"collector": {"period": 60}, "plugin": {"region": "ap-guangzhou"}},
            metric_relabel_configs=[{"action": "keep"}],
        )
    )
    assert save_mock.call_count == 3

    # 8) 同名非 K8S 普通插件未声明 ConfigMap 时维持普通插件创建
    _set_existing_plugins(
        [SimpleNamespace(plugin_id="qcloud_exporter", plugin_type="Exporter", bk_biz_id=2)],
        has_non_k8s_same_name=True,
    )
    metric_collector_mcp.CreateMetricCollectorResource().request(
        **_payload(
            collect_type="Exporter",
            target_object_type="HOST",
            target_node_type="INSTANCE",
            target_nodes=[{"bk_host_id": 1}],
            params={"collector": {"period": 60}, "plugin": {}},
        )
    )
    assert save_mock.call_count == 4

    # 9) 他业务后缀 ID 走强查被拒绝
    _set_existing_plugins([])
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(**_payload(plugin_id="qcloud_exporter_999"))


def test_get_collector_trims_qcloud_new_and_legacy_and_keeps_ordinary_plugins(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"

    # 1) 新版 ConfigMap 快照
    mocker.patch.object(
        metric_collector_mcp,
        "_get_owned_collect_config",
        return_value=SimpleNamespace(id=10, bk_biz_id=2, collect_type="K8S", plugin_id="qcloud_exporter_2"),
    )
    mocker.patch.object(
        metric_collector_mcp.CollectConfigDetailResource,
        "request",
        return_value={
            "id": 10,
            "deployment_id": 22,
            "plugin_info": {"logo": "big-logo", "signature": "sig", "collector_json": {}},
            "params": {
                "collector": {"period": 60, "timeout": 50, "metric_relabel_configs": [{"action": "drop"}]},
                "plugin": {
                    "config_mode": "configmap",
                    "access_key": True,
                    "secret_key": True,
                    "configmaps": [
                        {
                            "uid": "550e8400-e29b-41d4-a716-446655440000",
                            "filename": "a.yaml",
                            "content": "raw-content",
                            "preview": {"qcloud_yaml": "rendered"},
                        }
                    ],
                },
            },
        },
    )
    cm_detail = metric_collector_mcp.GetMetricCollectorResource().request(bk_biz_id="2", id=10)
    assert cm_detail["plugin_id"] == "qcloud_exporter_2"
    assert "logo" not in cm_detail["plugin_info"]
    assert "signature" not in cm_detail["plugin_info"]
    assert "preview" not in cm_detail["params"]["plugin"]["configmaps"][0]
    assert cm_detail["params"]["plugin"]["configmaps"][0]["content"] == "raw-content"
    assert cm_detail["params"]["collector"] == {"period": 60, "timeout": 50}

    # 2) legacy 快照（无 config_mode）同样裁剪 logo/signature/template 且不污染源 dict
    source_collector_json = {"template": "very-large-helm-template", "keep": 1}
    mocker.patch.object(
        metric_collector_mcp.CollectConfigDetailResource,
        "request",
        return_value={
            "id": 11,
            "plugin_info": {"logo": "big-logo", "signature": "sig", "collector_json": source_collector_json},
            "params": {"collector": {"period": 60}, "plugin": {"region": "ap-guangzhou"}},
        },
    )
    legacy_detail = metric_collector_mcp.GetMetricCollectorResource().request(bk_biz_id="2", id=11)
    assert legacy_detail["plugin_info"]["collector_json"] == {"keep": 1}
    assert source_collector_json["template"] == "very-large-helm-template"

    # 3) 普通插件含同名 configmaps 自定义参数原样保留
    mocker.patch.object(
        metric_collector_mcp,
        "_get_owned_collect_config",
        return_value=SimpleNamespace(id=12, bk_biz_id=2, collect_type="Exporter", plugin_id="custom_exporter"),
    )
    mocker.patch.object(
        metric_collector_mcp.CollectConfigDetailResource,
        "request",
        return_value={
            "id": 12,
            "plugin_info": {"logo": "keep-me"},
            "params": {
                "collector": {"period": 60, "extra": "ok"},
                "plugin": {"config_mode": "configmap", "configmaps": ["str-item", {"preview": "keep"}]},
            },
        },
    )
    ordinary = metric_collector_mcp.GetMetricCollectorResource().request(bk_biz_id="2", id=12)
    assert ordinary["plugin_id"] == "custom_exporter"
    assert ordinary["plugin_info"]["logo"] == "keep-me"
    assert ordinary["params"]["plugin"]["configmaps"] == ["str-item", {"preview": "keep"}]
    assert ordinary["params"]["collector"] == {"period": 60, "extra": "ok"}


def test_update_qcloud_relabel_and_roundtrip_size_guard(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "native"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    mocker.patch.object(
        metric_collector_mcp,
        "_get_owned_collect_config",
        return_value=SimpleNamespace(id=10, bk_biz_id=2, collect_type="K8S", plugin_id="qcloud_exporter_2"),
    )
    save_mock = mocker.patch.object(
        metric_collector_mcp.SaveCollectConfigResource,
        "request",
        return_value={"id": 10, "deployment_id": 23, "can_rollback": True},
    )
    base = {
        "bk_biz_id": "2",
        "id": 10,
        "name": "qcloud-demo",
        "collect_type": "K8S",
        "plugin_id": "qcloud_exporter_2",
        "target_object_type": "CLUSTER",
        "target_node_type": "CLUSTER",
        "target_nodes": [],
        "label": "os",
        "deployment_id": 22,
        "confirm": True,
    }
    # ConfigMap 路径拒绝 metric_relabel_configs
    with pytest.raises(ValidationError):
        metric_collector_mcp.UpdateMetricCollectorResource().request(
            **base,
            params={
                "collector": {"period": 60, "timeout": 60},
                "plugin": {"config_mode": "configmap", "configmaps": []},
            },
            metric_relabel_configs=[{"action": "keep"}],
        )
    # ConfigMap 路径超回读预算拒绝
    mocker.patch.object(metric_collector_mcp, "get_max_response_bytes", return_value=64)
    with pytest.raises(ValidationError):
        metric_collector_mcp.UpdateMetricCollectorResource().request(
            **base,
            params={
                "collector": {"period": 60, "timeout": 60},
                "plugin": {"config_mode": "configmap", "configmaps": [{"uid": "u", "content": "x" * 64}]},
            },
        )
    mocker.patch.object(metric_collector_mcp, "get_max_response_bytes", return_value=5 * 1024 * 1024)
    save_mock.assert_not_called()

    # 旧表单更新带 relabel 仍放行
    metric_collector_mcp.UpdateMetricCollectorResource().request(
        **base,
        params={"collector": {"period": 60}, "plugin": {"region": "ap-guangzhou"}},
        metric_relabel_configs=[{"action": "keep"}],
    )
    save_mock.assert_called_once()


def test_qcloud_credential_rejection_messages_are_actionable():
    from core.errors.collecting import CollectConfigParamsError
    from monitor_web.collecting.deploy.tencent_cloud import validated_files
    from monitor_web.collecting.tencent_cloud import validate_files

    uid = "550e8400-e29b-41d4-a716-446655440000"
    res = validate_files(
        [{"uid": uid, "filename": "a.yaml", "content": _fake_qcloud_configmap_yaml(access_key="ak-in-yaml")}],
        {"period": 60, "timeout": 60},
    )
    assert res["valid"] is False
    err = res["files"][0]["errors"][0]
    assert err["code"] == "CREDENTIAL_IN_CONFIGMAP"
    assert err["path"] == "qcloud.yml.credential.access_key"
    assert "credential.region" in err["message"]
    assert "params.plugin.access_key/secret_key" in err["message"]

    with pytest.raises(CollectConfigParamsError) as exc_info:
        validated_files(
            {
                "collector": {"period": 60, "timeout": 60},
                "plugin": {
                    "config_mode": "configmap",
                    "access_key": "fake-secret-ak-value",
                    "secret_key": "fake-secret-sk-value",
                    "configmaps": [
                        {
                            "uid": uid,
                            "filename": "a.yaml",
                            "content": _fake_qcloud_configmap_yaml() + "# fake-secret-ak-value\n",
                        }
                    ],
                },
            }
        )
    msg = str(exc_info.value)
    assert "params.plugin" in msg
    assert "页面" not in msg


def test_m1_collecting_error_sanitization_merge_and_deploy_uid_location():
    from core.errors.api import BKAPIError
    from core.errors.collecting import CollectConfigDeployError, CollectConfigParamsError
    from kernel_api.exceptions import api_exception_handler
    from kernel_api.unified_mcp.errors import build_mcp_error
    from monitor_web.collecting.deploy.tencent_cloud import validated_files

    valid_uid_1 = "550e8400-e29b-41d4-a716-446655440000"
    valid_uid_2 = "550e8400-e29b-41d4-a716-446655440001"
    leaked_uid = "FAKE_SECRET_IN_UID_FIELD"

    # 1) 真实触发静态校验非法 uid：两出口用 index=0 定位、不回显非法 uid 原文与文件正文/preview/filename
    with pytest.raises(CollectConfigParamsError) as params_exc_info:
        validated_files(
            {
                "collector": {"period": 60, "timeout": 60},
                "plugin": {
                    "config_mode": "configmap",
                    "access_key": "fake-ak",
                    "secret_key": "fake-sk",
                    "configmaps": [
                        {
                            "uid": leaked_uid,
                            "filename": "sensitive-name.yaml",
                            "content": _fake_qcloud_configmap_yaml() + "# raw-file-body-marker\n",
                        }
                    ],
                },
            }
        )
    params_exc = params_exc_info.value
    params_exc.data["error_code"] = "CUSTOM_ERR"
    params_exc.data["next_actions"] = ["fix_uid"]

    api_resp = api_exception_handler(params_exc, {})
    api_data = api_resp.data["data"]
    assert api_data["error_code"] == "CUSTOM_ERR"
    assert api_data["next_actions"] == ["fix_uid"]
    assert api_data["files"] == [
        {
            "index": 0,
            "valid": False,
            "errors": [{"code": "QCLOUD_CONFIG_INVALID", "path": "uid", "message": "uid 必须是 UUID"}],
        }
    ]
    assert "id" not in api_data
    api_text = json.dumps(api_resp.data, ensure_ascii=False)
    for forbidden in (leaked_uid, "sensitive-name.yaml", "raw-file-body-marker", "preview"):
        assert forbidden not in api_text

    _, _, _, mcp_data = build_mcp_error(params_exc)
    assert mcp_data["error_code"] == "CUSTOM_ERR"
    assert mcp_data["next_actions"] == ["fix_uid"]
    assert mcp_data["files"] == api_data["files"]
    assert "id" not in mcp_data
    mcp_text = json.dumps(mcp_data, ensure_ascii=False)
    for forbidden in (leaked_uid, "sensitive-name.yaml", "raw-file-body-marker", "preview"):
        assert forbidden not in mcp_text

    # 2) 合法 UUID 静态校验失败保留 index + uid + 合法 related_uid
    dup_exc = CollectConfigParamsError(
        msg="DUPLICATE_FILE (content)",
        data={
            "errors": [],
            "files": [
                {"uid": valid_uid_1, "valid": True, "errors": [], "preview": {"qcloud_yaml": "secret-preview"}},
                {
                    "uid": valid_uid_2,
                    "filename": "dup.yaml",
                    "valid": False,
                    "errors": [
                        {
                            "code": "DUPLICATE_FILE",
                            "path": "content",
                            "message": "文件全文重复",
                            "related_uid": valid_uid_1,
                        }
                    ],
                },
            ],
        },
    )
    dup_api = api_exception_handler(dup_exc, {}).data["data"]
    assert dup_api["files"][1] == {
        "index": 1,
        "uid": valid_uid_2,
        "valid": False,
        "errors": [
            {
                "code": "DUPLICATE_FILE",
                "path": "content",
                "message": "文件全文重复",
                "related_uid": valid_uid_1,
            }
        ],
    }
    assert "secret-preview" not in json.dumps(dup_api, ensure_ascii=False)

    # 3) 部署失败仅返回第 2 个失败文件：两出口按 uid 定位、不输出误导性 index，保留 id/deployment_id/can_rollback 且不含 status
    deploy_exc = CollectConfigDeployError(
        msg="ConfigMap apply failed",
        data={
            "id": 88,
            "deployment_id": 99,
            "can_rollback": True,
            "status": "FAILED",
            "error_code": "DEPLOY_ERR",
            "next_actions": ["retry_or_update"],
            "files": [{"uid": valid_uid_2, "errors": [{"path": "ConfigMap", "message": "conflict"}]}],
        },
    )
    deploy_api = api_exception_handler(deploy_exc, {}).data["data"]
    _, _, _, deploy_mcp = build_mcp_error(deploy_exc)
    for out in (deploy_api, deploy_mcp):
        assert out["id"] == 88
        assert out["deployment_id"] == 99
        assert out["can_rollback"] is True
        assert "status" not in out
        assert out["error_code"] == "DEPLOY_ERR"
        assert out["next_actions"] == ["retry_or_update"]
        assert out["files"] == [
            {"uid": valid_uid_2, "valid": False, "errors": [{"path": "ConfigMap", "message": "conflict"}]}
        ]
        assert "index" not in out["files"][0]

    # 4) BKAPIError 上游原始 data 不透传回归
    upstream_exc = BKAPIError(system_name="demo", url="/internal", result="upstream failed")
    upstream_exc.data = {"files": [{"uid": valid_uid_1}], "raw_upstream_secret": "do-not-leak"}
    upstream_api_data = api_exception_handler(upstream_exc, {}).data["data"]
    _, _, _, upstream_mcp_data = build_mcp_error(upstream_exc)
    assert upstream_api_data == {}
    assert "raw_upstream_secret" not in json.dumps(upstream_mcp_data, ensure_ascii=False)
    assert "files" not in upstream_mcp_data


def test_r2_case_insensitive_slot_and_atomic_get_collector_plugin(mocker, settings):
    from contextlib import nullcontext

    from core.errors.collecting import CollectConfigParamsError
    from monitor_web.collecting.resources import backend as collecting_backend

    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()

    # 1) MCP 前哨：模拟 MySQL 大小写不敏感 collation 返回不同大小写的跨业务 / 全局后缀槽位
    for conflict_row in (
        SimpleNamespace(plugin_id="QCLOUD_EXPORTER_2", plugin_type="K8S", bk_biz_id=999),
        SimpleNamespace(plugin_id="QCLOUD_EXPORTER_2", plugin_type="K8S", bk_biz_id=0),
        SimpleNamespace(plugin_id="QCLOUD_EXPORTER", plugin_type="K8S", bk_biz_id=999),
    ):
        meta_qs = mocker.MagicMock()
        meta_qs.filter.return_value = [conflict_row]
        mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)
        with pytest.raises(ValidationError):
            metric_collector_mcp._assert_qcloud_plugin_slot_available(
                bk_tenant_id="system", bk_biz_id=2, plugin_id="qcloud_exporter"
            )

    # 2) 底层 get_collector_plugin：事务内 select_for_update 同记录校验并直接传该记录更新版本
    mocker.patch.object(collecting_backend.transaction, "atomic", return_value=nullcontext())
    mocker.patch.object(collecting_backend, "get_request_tenant_id", return_value="system")
    create_plugin_mock = mocker.patch.object(collecting_backend.resource.plugin, "create_plugin")
    manager_mock = mocker.MagicMock()
    get_manager_mock = mocker.patch.object(
        collecting_backend.PluginManagerFactory, "get_manager", return_value=manager_mock
    )

    def _mock_locked_row(row):
        meta_qs = mocker.MagicMock()
        meta_qs.select_for_update.return_value.filter.return_value.first.return_value = row
        mocker.patch.object(collecting_backend.CollectorPluginMeta, "objects", meta_qs)

    base_data = {"bk_biz_id": 2, "collect_type": "K8S", "plugin_id": "qcloud_exporter"}

    # 2a) 命中跨业务或非 K8S 存量记录（含大小写差异）-> CollectConfigParamsError，不更新也不创建
    for bad_row in (
        SimpleNamespace(plugin_id="QCLOUD_EXPORTER_2", plugin_type="K8S", bk_biz_id=999),
        SimpleNamespace(plugin_id="QCLOUD_EXPORTER_2", plugin_type="K8S", bk_biz_id=0),
        SimpleNamespace(plugin_id="QCLOUD_EXPORTER_2", plugin_type="Exporter", bk_biz_id=2),
    ):
        _mock_locked_row(bad_row)
        with pytest.raises(CollectConfigParamsError):
            collecting_backend.SaveCollectConfigResource.get_collector_plugin(base_data)
    get_manager_mock.assert_not_called()
    create_plugin_mock.assert_not_called()

    _mock_locked_row(SimpleNamespace(plugin_id="QCLOUD_EXPORTER_2", plugin_type="K8S", bk_biz_id=2))
    with pytest.raises(CollectConfigParamsError, match="大小写"):
        collecting_backend.SaveCollectConfigResource.get_collector_plugin(base_data)
    get_manager_mock.assert_not_called()
    create_plugin_mock.assert_not_called()

    owned_row = SimpleNamespace(plugin_id="qcloud_exporter_2", plugin_type="K8S", bk_biz_id=2)
    _mock_locked_row(owned_row)
    result = collecting_backend.SaveCollectConfigResource.get_collector_plugin(base_data)
    assert result is owned_row
    get_manager_mock.assert_called_once_with(bk_tenant_id="system", plugin=owned_row, plugin_type="K8S")
    assert manager_mock.update_version.call_args.args[0]["plugin_id"] == "qcloud_exporter_2"
    create_plugin_mock.assert_not_called()


def test_r2_same_name_ordinary_plugin_custom_params_not_hijacked(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "native"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    save_mock = mocker.patch.object(metric_collector_mcp.SaveCollectConfigResource, "request", return_value={"id": 101})

    ordinary_plugin = SimpleNamespace(plugin_id="qcloud_exporter", plugin_type="Script", bk_biz_id=2)
    meta_qs = mocker.MagicMock()
    meta_qs.filter.return_value = meta_qs
    meta_qs.exclude.return_value = meta_qs
    meta_qs.exists.return_value = True
    mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)
    mocker.patch.object(metric_collector_mcp, "_get_visible_plugin", return_value=ordinary_plugin)

    # 同名普通 Script 插件带 config_mode / configmaps 自定义参数 -> 走普通分支放行保存
    res = metric_collector_mcp.CreateMetricCollectorResource().request(
        bk_biz_id="2",
        name="ordinary-script-with-custom-param",
        collect_type="Script",
        plugin_id="qcloud_exporter",
        target_object_type="HOST",
        target_node_type="INSTANCE",
        target_nodes=[{"bk_host_id": 1}],
        params={"collector": {"period": 60}, "plugin": {"config_mode": "custom", "configmaps": ["a"]}},
        label="os",
        confirm=True,
    )
    assert res == {"id": 101}
    save_mock.assert_called_once()

    # 若无同名普通插件，传非 K8S + config_mode=configmap 仍明确提示必须使用 K8S
    save_mock.reset_mock()
    meta_qs.exists.return_value = False
    with pytest.raises(ValidationError) as exc_info:
        metric_collector_mcp.CreateMetricCollectorResource().request(
            bk_biz_id="2",
            name="wrong-collect-type",
            collect_type="Script",
            plugin_id="qcloud_exporter",
            target_object_type="CLUSTER",
            target_node_type="CLUSTER",
            target_nodes=[],
            params={"collector": {"period": 60}, "plugin": {"config_mode": "configmap", "configmaps": []}},
            label="os",
            confirm=True,
        )
    assert "K8S" in str(exc_info.value)
    save_mock.assert_not_called()


def test_r2_dynamic_small_response_limit_and_target_nodes_validation(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "native"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()

    meta_qs = mocker.MagicMock()
    meta_qs.filter.return_value = meta_qs
    meta_qs.exclude.return_value = meta_qs
    meta_qs.exists.return_value = False
    meta_qs.__iter__.side_effect = lambda: iter([])
    mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)
    save_mock = mocker.patch.object(
        metric_collector_mcp.SaveCollectConfigResource,
        "request",
        return_value={"id": 202, "deployment_id": 303},
    )

    mocker.patch.object(metric_collector_mcp, "get_max_response_bytes", return_value=128 * 1024)

    small_payload = {
        "bk_biz_id": "2",
        "name": "qcloud-small",
        "collect_type": "K8S",
        "plugin_id": "qcloud_exporter",
        "target_object_type": "CLUSTER",
        "target_node_type": "CLUSTER",
        "target_nodes": [],
        "params": {
            "collector": {"period": 60, "timeout": 60},
            "plugin": {
                "config_mode": "configmap",
                "access_key": "fake-ak",
                "secret_key": "fake-sk",
                "configmaps": [
                    {
                        "uid": "550e8400-e29b-41d4-a716-446655440000",
                        "filename": "small.yaml",
                        "content": _fake_qcloud_configmap_yaml(),
                    }
                ],
            },
        },
        "label": "os",
        "confirm": True,
    }
    assert metric_collector_mcp.CreateMetricCollectorResource().request(**small_payload) == {
        "id": 202,
        "deployment_id": 303,
    }
    save_mock.assert_called_once()

    save_mock.reset_mock()
    oversized = json.loads(json.dumps(small_payload))
    oversized["params"]["plugin"]["configmaps"][0]["content"] = "a" * (128 * 1024)
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(**oversized)
    save_mock.assert_not_called()

    # 2) create / update 非空 target_nodes 与非 CLUSTER 目标返回结构化 400 且指引清空为 []
    bad_nodes = json.loads(json.dumps(small_payload))
    bad_nodes["target_nodes"] = [{"bk_host_id": 1}]
    with pytest.raises(ValidationError) as exc_info:
        metric_collector_mcp.CreateMetricCollectorResource().request(**bad_nodes)
    assert "[]" in str(exc_info.value)

    bad_target_type = json.loads(json.dumps(small_payload))
    bad_target_type["target_object_type"] = "HOST"
    with pytest.raises(ValidationError) as exc_info:
        metric_collector_mcp.CreateMetricCollectorResource().request(**bad_target_type)
    assert "CLUSTER" in str(exc_info.value)

    existing_cfg = SimpleNamespace(id=202, bk_biz_id=2, collect_type="K8S", plugin_id="qcloud_exporter_2")
    mocker.patch.object(metric_collector_mcp, "_get_owned_collect_config", return_value=existing_cfg)
    update_bad_nodes = {
        "bk_biz_id": "2",
        "id": 202,
        "name": "qcloud-small",
        "collect_type": "K8S",
        "plugin_id": "qcloud_exporter_2",
        "target_object_type": "CLUSTER",
        "target_node_type": "CLUSTER",
        "target_nodes": [{"bcs_cluster_id": "BCS-K8S-00001"}],
        "params": {
            "collector": {"period": 60, "timeout": 60},
            "plugin": {"config_mode": "configmap", "access_key": True, "secret_key": True, "configmaps": []},
        },
        "label": "os",
        "deployment_id": 303,
        "confirm": True,
    }
    with pytest.raises(ValidationError) as exc_info:
        metric_collector_mcp.UpdateMetricCollectorResource().request(**update_bad_nodes)
    assert "[]" in str(exc_info.value)
    save_mock.assert_not_called()


@pytest.mark.parametrize("padding,can_read_back", [(0, True), (2830, False)])
def test_configmap_save_checks_full_mcp_detail_before_deploy(padding, can_read_back, authenticated, mocker, settings):
    from contextlib import contextmanager
    from datetime import datetime

    from monitor_web.collecting.resources import tencent_cloud

    request, _ = authenticated
    request.mcp_permission_source = "native"
    request.unified_mcp_operation = "execute_tool"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    settings.MCP_MAX_RESPONSE_BYTES = 4096

    files = [
        {
            "uid": "550e8400-e29b-41d4-a716-446655440000",
            "filename": "example.yaml",
            "content": _fake_qcloud_configmap_yaml() + "# " + "a" * padding + "\n",
        }
    ]
    data = {
        "bk_biz_id": 2,
        "name": "example",
        "collect_type": "K8S",
        "plugin_id": "qcloud_exporter",
        "label": "os",
        "target_object_type": "CLUSTER",
        "target_node_type": "CLUSTER",
        "target_nodes": [],
        "params": {
            "collector": {"period": 60, "timeout": 60},
            "plugin": {
                "config_mode": "configmap",
                "access_key": "fixture-ak",
                "secret_key": "fixture-sk",
                "configmaps": files,
            },
        },
    }
    mocker.patch.object(tencent_cloud, "get_request_tenant_id", return_value="tenant-a")
    capture = mocker.Mock()

    @contextmanager
    def atomic():
        try:
            yield
        except ValidationError:
            capture("rollback")
            raise
        else:
            capture("commit")

    mocker.patch.object(tencent_cloud.transaction, "atomic", side_effect=atomic)
    installer = mocker.patch.object(tencent_cloud, "get_collect_installer").return_value
    query = mocker.patch.object(metric_collector_mcp.CollectConfigMeta.objects, "select_related")
    timestamp = datetime(2026, 1, 1)

    def record_install(install_config, operation):
        version = SimpleNamespace(
            pk=2,
            parent_id=0,
            params=install_config["params"],
            target_node_type="CLUSTER",
            target_nodes=[],
            remote_collecting_host=None,
            subscription_id=0,
            plugin_version=SimpleNamespace(
                get_plugin_version_detail=lambda: {"plugin_id": "qcloud_exporter_2", "plugin_type": "K8S"}
            ),
        )
        query.return_value.get.return_value = SimpleNamespace(
            id=1,
            deployment_config_id=2,
            deployment_config=version,
            plugin_id="qcloud_exporter_2",
            bk_biz_id=2,
            name="example",
            collect_type="K8S",
            label="os",
            label_info="example",
            target_object_type="CLUSTER",
            create_time=timestamp,
            update_time=timestamp,
            create_user="example",
            update_user="example",
        )
        return version

    installer.record_install.side_effect = record_install

    def validate_detail(config):
        config.id = 1
        metric_collector_mcp._validate_qcloud_configmap_detail(config)

    def save():
        return tencent_cloud.save_configmap(
            data, None, lambda _: SimpleNamespace(plugin_id="qcloud_exporter_2"), validate_detail=validate_detail
        )[1]

    metric_collector_mcp._validate_qcloud_readback_size(files)
    if can_read_back:
        assert save()["deployment_id"] == 2
        capture.assert_called_once_with("commit")
        installer.apply_current.assert_called_once()
        request.native_mcp_tool = "get_metric_collector"
        stored = query.return_value.get.return_value
        get_resource = metric_collector_mcp.GetMetricCollectorResource()
        detail = get_resource.get_detail(
            stored, {"bk_biz_id": 2, "id": 1, "resolve_target": False, "with_agent_status": False}
        )
        assert get_resource.validate_response_data(detail)["params"]["plugin"]["configmaps"] == files
    else:
        with pytest.raises(ValidationError, match="result_too_large"):
            save()
        capture.assert_called_once_with("rollback")
        installer.apply_current.assert_not_called()

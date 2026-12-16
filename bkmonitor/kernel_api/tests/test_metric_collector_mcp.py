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


def test_list_plugins_matches_qcloud_virtual_entry_by_update_user(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    _mock_plugin_list_orm(mocker, db_plugins=[], db_versions=[])

    page1 = metric_collector_mcp.ListMetricCollectorPluginsResource().request(
        bk_biz_id="2", search_key="SystEm", page=1, page_size=1
    )
    assert page1["count"] == 1
    assert [row["plugin_id"] for row in page1["results"]] == ["qcloud_exporter"]
    assert page1["results"][0]["update_user"] == "system"
    page2 = metric_collector_mcp.ListMetricCollectorPluginsResource().request(
        bk_biz_id="2", search_key="SystEm", page=2, page_size=1
    )
    assert page2["count"] == 1
    assert page2["results"] == []


def test_qcloud_uses_default_display_name_when_config_omits_it(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = {
        "label": "os",
        "tag": "cloud",
        "collector_json": {"template": "helm-template-body"},
    }
    _mock_plugin_list_orm(mocker, db_plugins=[], db_versions=[])

    listed = metric_collector_mcp.ListMetricCollectorPluginsResource().request(
        bk_biz_id="2", search_key="腾讯云指标采集"
    )
    assert listed["count"] == 1
    assert listed["results"][0]["plugin_display_name"] == "腾讯云指标采集"

    meta_qs = mocker.MagicMock()
    meta_qs.filter.return_value = meta_qs
    meta_qs.exclude.return_value = meta_qs
    meta_qs.first.return_value = None
    meta_qs.exists.return_value = False
    mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)
    mocker.patch.object(metric_collector_mcp, "_qcloud_related_conf_count", return_value=0)
    detail = metric_collector_mcp.GetMetricCollectorPluginResource().request(bk_biz_id="2", plugin_id="qcloud_exporter")
    assert detail["plugin_display_name"] == "腾讯云指标采集"


def test_qcloud_base_virtual_detail_uses_list_related_conf_count(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    meta_qs = mocker.MagicMock()
    meta_qs.filter.return_value = meta_qs
    meta_qs.exclude.return_value = meta_qs
    meta_qs.first.return_value = None
    meta_qs.exists.return_value = False
    meta_qs.values_list.return_value = []
    meta_qs.__iter__.return_value = iter(())
    mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)
    cfg_qs = mocker.MagicMock()
    cfg_qs.filter.return_value = cfg_qs
    cfg_qs.count.return_value = 1
    cfg_qs.values.return_value = cfg_qs
    cfg_qs.annotate.return_value = []
    mocker.patch.object(metric_collector_mcp.CollectConfigMeta, "objects", cfg_qs)

    listed = metric_collector_mcp.ListMetricCollectorPluginsResource().request(bk_biz_id="2")
    base_detail = metric_collector_mcp.GetMetricCollectorPluginResource().request(
        bk_biz_id="2", plugin_id="qcloud_exporter"
    )
    assert listed["results"][0]["related_conf_count"] == 1
    assert base_detail["related_conf_count"] == 1
    expected = {
        "bk_tenant_id": "tenant-a",
        "bk_biz_id": 2,
        "collect_type": "K8S",
        "plugin_id__in": ["qcloud_exporter", "qcloud_exporter_2"],
    }
    count_calls = [call.kwargs for call in cfg_qs.filter.call_args_list if "collect_type" in call.kwargs]
    assert count_calls == [expected, expected]

    # 业务后缀 ID 的虚拟详情不复用列表合计计数
    suffix_detail = metric_collector_mcp.GetMetricCollectorPluginResource().request(
        bk_biz_id="2", plugin_id="qcloud_exporter_2"
    )
    assert suffix_detail["related_conf_count"] == 0
    count_calls = [call.kwargs for call in cfg_qs.filter.call_args_list if "collect_type" in call.kwargs]
    assert count_calls == [expected, expected]

    # 已存在插件可读取真实详情，无需用当前模板重新初始化。
    existing = SimpleNamespace(
        plugin_id="qcloud_exporter_2",
        plugin_type="K8S",
        bk_biz_id=2,
        get_plugin_detail=lambda: {"plugin_id": "qcloud_exporter_2", "related_conf_count": 2},
    )
    meta_qs.first.return_value = existing
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = {"collector_json": {}}
    biz_detail = metric_collector_mcp.GetMetricCollectorPluginResource().request(
        bk_biz_id="2", plugin_id="qcloud_exporter_2"
    )
    assert biz_detail["related_conf_count"] == 2
    count_calls = [call.kwargs for call in cfg_qs.filter.call_args_list if "collect_type" in call.kwargs]
    assert count_calls == [expected, expected]


def test_get_plugin_qcloud_virtual_and_ordinary_regression(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()

    meta_qs = mocker.MagicMock()
    meta_qs.filter.return_value = meta_qs
    meta_qs.exclude.return_value = meta_qs
    meta_qs.first.return_value = None
    mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)
    mocker.patch.object(metric_collector_mcp, "_qcloud_related_conf_count", return_value=0)

    # 1) base ID 返回 ConfigMap 虚拟表单，无 logo/signature
    virtual_detail = metric_collector_mcp.GetMetricCollectorPluginResource().request(
        bk_biz_id="2", plugin_id="qcloud_exporter"
    )
    assert virtual_detail["config_mode"] == "configmap"
    assert [item["name"] for item in virtual_detail["config_json"]] == ["access_key", "secret_key", "configmaps"]
    assert "logo" not in virtual_detail
    assert "signature" not in virtual_detail
    assert virtual_detail["label"] == "os"
    assert virtual_detail["bk_biz_id"] == 0
    desc = virtual_detail["description_md"]
    assert "qcloud.yml" in desc and "QCE/CVM" in desc
    assert "only_include_metrics" in desc and "only_include_instances" in desc
    assert "all_metrics: true" not in desc and "all_instances: true" not in desc
    assert "create_metric_collector" in desc and '"target_nodes": []' in desc
    assert "TENCENTCLOUD_SECRET_ID" in desc and "新建时不可原样回填" in desc
    assert "get_metric_collector_status" in desc and "find_metrics" in desc and "execute_range_query" in desc
    assert "bk_collect_config_id" in desc and "deployment_id" in desc
    assert "toggle_metric_collector" in desc and "refresh_status=true" in desc and "3311007" in desc

    # 非默认分类时，MCP 创建示例复用插件实际 label，避免写死 os
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = {**_fake_qcloud_plugin_config(), "label": "component"}
    custom_label_detail = metric_collector_mcp.GetMetricCollectorPluginResource().request(
        bk_biz_id="2", plugin_id="qcloud_exporter"
    )
    assert custom_label_detail["label"] == "component"
    assert '"label": "component"' in custom_label_detail["description_md"]
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()

    from monitor_web.collecting.tencent_cloud import configmap_description

    web_desc = configmap_description()
    assert "qcloud.yml" in web_desc and "QCE/CVM" in web_desc
    assert "create_metric_collector" not in web_desc and "target_nodes" not in web_desc

    # 2) 业务后缀 ID 同样返回 ConfigMap 表单，bk_biz_id 回填当前业务
    biz_detail = metric_collector_mcp.GetMetricCollectorPluginResource().request(
        bk_biz_id="2", plugin_id="qcloud_exporter_2"
    )
    assert biz_detail["config_mode"] == "configmap"
    assert biz_detail["collector_json"] == {}
    assert biz_detail["bk_biz_id"] == 2

    # 3) 环境未启用时明确报错
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = {}
    with pytest.raises(ValidationError, match="未启用"):
        metric_collector_mcp.GetMetricCollectorPluginResource().request(bk_biz_id="2", plugin_id="qcloud_exporter")
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()

    # 4) 同名非 K8S 普通插件回落原普通插件语义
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


def test_create_qcloud_core_validation_and_ordinary_plugin(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    save_mock = mocker.patch.object(
        metric_collector_mcp.SaveCollectConfigResource,
        "request",
        return_value={"id": 100, "deployment_id": 200, "can_rollback": False},
    )

    def _set_non_k8s_same_name(value):
        meta_qs = mocker.MagicMock()
        meta_qs.filter.return_value = meta_qs
        meta_qs.exclude.return_value = meta_qs
        meta_qs.exists.return_value = value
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

    k8s_plugin = SimpleNamespace(plugin_id="qcloud_exporter_2", plugin_type="K8S", bk_biz_id=2)
    ordinary_plugin = SimpleNamespace(plugin_id="qcloud_exporter", plugin_type="Exporter", bk_biz_id=2)

    _set_non_k8s_same_name(False)

    # 1) base 漏 config_mode -> 400
    with pytest.raises(ValidationError, match="config_mode"):
        metric_collector_mcp.CreateMetricCollectorResource().request(
            **_payload(params={"collector": {"period": 60}, "plugin": {}})
        )
    save_mock.assert_not_called()

    # 2) 业务后缀 ID + 旧表单 -> 保留普通路径
    mocker.patch.object(metric_collector_mcp, "_get_visible_plugin", return_value=k8s_plugin)
    metric_collector_mcp.CreateMetricCollectorResource().request(
        **_payload(
            plugin_id="qcloud_exporter_2",
            params={"collector": {"period": 60}, "plugin": {"region": "ap-guangzhou"}},
        )
    )
    assert save_mock.call_count == 1

    # 3) base + 非 K8S 采集方式 -> 400
    with pytest.raises(ValidationError, match="K8S"):
        metric_collector_mcp.CreateMetricCollectorResource().request(
            **_payload(
                collect_type="Exporter",
                params={"collector": {"period": 60}, "plugin": {"config_mode": "configmap"}},
            )
        )
    assert save_mock.call_count == 1

    # 4) 同名非 K8S 普通插件 + 普通采集 -> 保留普通路径
    _set_non_k8s_same_name(True)
    mocker.patch.object(metric_collector_mcp, "_get_visible_plugin", return_value=ordinary_plugin)
    metric_collector_mcp.CreateMetricCollectorResource().request(
        **_payload(
            collect_type="Exporter",
            target_object_type="HOST",
            target_node_type="INSTANCE",
            target_nodes=[{"bk_host_id": 1}],
            params={"collector": {"period": 60}, "plugin": {}},
        )
    )
    assert save_mock.call_count == 2
    _set_non_k8s_same_name(False)

    # 5) 合法 base / 业务后缀 ID 的 ConfigMap 创建均放行
    assert metric_collector_mcp.CreateMetricCollectorResource().request(**_payload())["id"] == 100
    assert (
        metric_collector_mcp.CreateMetricCollectorResource().request(**_payload(plugin_id="qcloud_exporter_2"))["id"]
        == 100
    )
    assert save_mock.call_count == 4

    # 6) 他业务后缀 ID 落回 DB 强查被拒绝
    mocker.patch.object(
        metric_collector_mcp, "_get_visible_plugin", side_effect=ValidationError({"plugin_id": "not visible"})
    )
    with pytest.raises(ValidationError):
        metric_collector_mcp.CreateMetricCollectorResource().request(**_payload(plugin_id="qcloud_exporter_999"))


def test_qcloud_configmap_field_errors_and_size_guard(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    save_mock = mocker.patch.object(metric_collector_mcp.SaveCollectConfigResource, "request")

    meta_qs = mocker.MagicMock()
    meta_qs.filter.return_value = meta_qs
    meta_qs.exclude.return_value = meta_qs
    meta_qs.exists.return_value = False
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

    # 创建入口：缺 collector.timeout 时返回字段级错误
    with pytest.raises(ValidationError) as exc_info:
        metric_collector_mcp.CreateMetricCollectorResource().request(
            **_payload(
                params={
                    "collector": {"period": 60},
                    "plugin": _payload()["params"]["plugin"],
                }
            )
        )
    assert "timeout" in str(exc_info.value)
    save_mock.assert_not_called()

    # 更新入口：同样返回字段级错误
    mocker.patch.object(
        metric_collector_mcp,
        "_get_owned_collect_config",
        return_value=SimpleNamespace(id=10, bk_biz_id=2, collect_type="K8S", plugin_id="qcloud_exporter_2"),
    )
    with pytest.raises(ValidationError) as exc_info:
        metric_collector_mcp.UpdateMetricCollectorResource().request(
            bk_biz_id="2",
            id=10,
            name="qcloud-demo",
            collect_type="K8S",
            plugin_id="qcloud_exporter_2",
            target_object_type="CLUSTER",
            target_node_type="CLUSTER",
            target_nodes=[],
            label="os",
            deployment_id=22,
            confirm=True,
            params={"collector": {"period": 60}, "plugin": {"config_mode": "configmap", "configmaps": []}},
        )
    assert "timeout" in str(exc_info.value)
    save_mock.assert_not_called()

    # 文件列表本身超过 MCP 回读上限时，入口直接拒绝
    mocker.patch.object(metric_collector_mcp, "get_max_response_bytes", return_value=64)
    with pytest.raises(ValidationError) as exc_info:
        metric_collector_mcp.CreateMetricCollectorResource().request(
            **_payload(
                params={
                    "collector": {"period": 60, "timeout": 60},
                    "plugin": {
                        "config_mode": "configmap",
                        "access_key": "fake-ak",
                        "secret_key": "fake-sk",
                        "configmaps": [
                            {
                                "uid": "550e8400-e29b-41d4-a716-446655440000",
                                "filename": "demo.yaml",
                                "content": _fake_qcloud_configmap_yaml() + "x" * 128,
                            }
                        ],
                    },
                }
            )
        )
    detail = exc_info.value.detail
    assert "回读上限" in str(detail["params"]["plugin"]["configmaps"])
    assert "configmaps" not in detail["params"]
    save_mock.assert_not_called()


def test_qcloud_expected_plugin_check_uses_same_record(mocker, settings):
    from core.errors.collecting import CollectConfigParamsError
    from monitor_web.collecting.resources import backend as collecting_backend

    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    mocker.patch.object(collecting_backend, "get_request_tenant_id", return_value="system")
    data = {"bk_biz_id": 2, "collect_type": "K8S", "plugin_id": "qcloud_exporter"}

    meta_qs = mocker.MagicMock()
    mocker.patch.object(collecting_backend.CollectorPluginMeta, "objects", meta_qs)
    meta_qs.select_for_update.return_value = meta_qs
    meta_qs.filter.return_value.first.return_value = SimpleNamespace(
        plugin_id="qcloud_exporter_2", plugin_type="Exporter", bk_biz_id=2
    )
    with pytest.raises(CollectConfigParamsError, match="归属或类型"):
        collecting_backend.SaveCollectConfigResource.get_collector_plugin(
            data, expected_plugin_type="K8S", expected_bk_biz_id=2
        )
    meta_qs.select_for_update.assert_called_once()

    manager = mocker.MagicMock()
    mocker.patch.object(collecting_backend.PluginManagerFactory, "get_manager", return_value=manager)

    # 大小写变体在更新版本前拒绝
    meta_qs.filter.return_value.first.return_value = SimpleNamespace(
        plugin_id="QCLOUD_EXPORTER_2", plugin_type="K8S", bk_biz_id=2
    )
    with pytest.raises(CollectConfigParamsError, match="大小写"):
        collecting_backend.SaveCollectConfigResource.get_collector_plugin(
            data, expected_plugin_type="K8S", expected_bk_biz_id=2
        )
    manager.update_version.assert_not_called()

    valid = SimpleNamespace(plugin_id="qcloud_exporter_2", plugin_type="K8S", bk_biz_id=2)
    meta_qs.filter.return_value.first.return_value = valid
    result = collecting_backend.SaveCollectConfigResource.get_collector_plugin(
        data, expected_plugin_type="K8S", expected_bk_biz_id=2
    )
    assert result is valid
    manager.update_version.assert_called_once()
    assert collecting_backend.PluginManagerFactory.get_manager.call_args.kwargs["plugin"] is valid
    assert meta_qs.select_for_update.call_count == 3


def test_get_collector_trims_qcloud_configmap_and_keeps_ordinary_plugins(authenticated, mocker, settings):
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

    # 2) legacy 快照（无 config_mode）保持原样，不在本期裁剪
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
    assert legacy_detail["plugin_info"]["collector_json"] == source_collector_json
    assert legacy_detail["plugin_info"]["logo"] == "big-logo"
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
    assert "凭据字段" in err["message"]

    with pytest.raises(CollectConfigParamsError) as credential_exc:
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
                            "content": _fake_qcloud_configmap_yaml(access_key="ak-in-yaml"),
                        }
                    ],
                },
            }
        )
    msg = str(credential_exc.value)
    assert "CREDENTIAL_IN_CONFIGMAP" in msg
    assert "qcloud.yml.credential.access_key" in msg
    assert "credential.region" not in msg
    assert "ak-in-yaml" not in msg
    assert "fake-secret-ak-value" not in msg

    from kernel_api.exceptions import api_exception_handler

    direct = api_exception_handler(credential_exc.value, {}).data
    assert "CREDENTIAL_IN_CONFIGMAP" in direct["message"]
    assert "凭据字段" not in direct["message"]
    assert direct["data"] == {}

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
    assert "凭据字段" in msg
    assert "页面" not in msg
    assert "fake-secret-ak-value" not in msg


def test_list_plugins_skips_virtual_lookup_when_filter_not_matched(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    meta_qs = mocker.MagicMock()
    meta_qs.filter.return_value = meta_qs
    meta_qs.exclude.return_value = meta_qs
    meta_qs.exists.return_value = False
    meta_qs.values_list.return_value = []
    mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)
    cfg_qs = mocker.MagicMock()
    mocker.patch.object(metric_collector_mcp.CollectConfigMeta, "objects", cfg_qs)

    result = metric_collector_mcp.ListMetricCollectorPluginsResource().request(bk_biz_id="2", status="debug")
    assert result["count"] == 0
    assert meta_qs.filter.call_count == 1
    cfg_qs.filter.assert_not_called()


def _qcloud_write_payload():
    return {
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


@pytest.mark.parametrize("mode", ["create", "update"])
@pytest.mark.parametrize(
    ("field", "code", "error_path", "hint"),
    [
        ("products", "QCLOUD_CONFIG_INVALID", "qcloud.yml.products", "至少配置一个云产品，例如 QCE/CVM"),
        ("empty_products", "QCLOUD_CONFIG_INVALID", "qcloud.yml.products", "至少配置一个云产品，例如 QCE/CVM"),
        ("region", "QCLOUD_CONFIG_INVALID", "qcloud.yml.credential.region", "必须指定地域"),
        ("credential", "CREDENTIAL_IN_CONFIGMAP", "qcloud.yml.credential.access_key", "凭据字段"),
        ("uid", "QCLOUD_CONFIG_INVALID", "uid", "uid 必须是 UUID"),
    ],
)
def test_mcp_reports_invalid_configmap_file(authenticated, mocker, settings, mode, field, code, error_path, hint):
    from core.errors.collecting import CollectConfigParamsError
    from kernel_api.exceptions import api_exception_handler
    from kernel_api.unified_mcp.errors import build_mcp_error
    from monitor_web.collecting.deploy.tencent_cloud import validated_files

    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    _mock_plugin_list_orm(mocker)
    payload = _qcloud_write_payload()
    files = payload["params"]["plugin"]["configmaps"]
    content = _fake_qcloud_configmap_yaml(access_key="fixture-yaml-marker")
    if field == "products":
        content = files[0]["content"].split("    products:", 1)[0]
    if field == "empty_products":
        content = files[0]["content"].split("    products:", 1)[0] + "    products: []\n"
    if field == "region":
        content = files[0]["content"].replace("    credential:\n      region: ap-guangzhou", "    credential: {}")
    files.append(
        {
            "uid": "fixture-uid-marker" if field == "uid" else "550e8400-e29b-41d4-a716-446655440001",
            "filename": "fixture-filename-marker.yaml",
            "content": content,
        }
    )
    if mode == "update":
        mocker.patch.object(
            metric_collector_mcp,
            "_get_owned_collect_config",
            return_value=SimpleNamespace(id=10, bk_biz_id=2, collect_type="K8S", plugin_id="qcloud_exporter_2"),
        )
        payload.update(id=10, plugin_id="qcloud_exporter_2", deployment_id=1)
        resource = metric_collector_mcp.UpdateMetricCollectorResource()
    else:
        resource = metric_collector_mcp.CreateMetricCollectorResource()

    mocker.patch.object(
        metric_collector_mcp.SaveCollectConfigResource,
        "request",
        side_effect=lambda **data: validated_files(data["params"]),
    )
    with pytest.raises(CollectConfigParamsError) as exc_info:
        resource.request(**payload)

    status, route_status, message, native_data = build_mcp_error(exc_info.value)
    assert (status, route_status) == (400, "invalid_params")
    assert native_data["error_type"] == "CollectConfigParamsError"
    direct = api_exception_handler(exc_info.value, {}).data
    assert direct["result"] is False
    assert direct["code"] == native_data["error_code"] == CollectConfigParamsError.code
    for msg, data in ((message, native_data), (direct["message"], direct["data"])):
        assert f"{code} ({error_path})" in msg
        assert hint in msg
        assert len(data["files"]) == 1
        file_error = data["files"][0]["errors"][0]
        assert data["files"] == [
            {"index": 1, "errors": [{"code": code, "path": error_path, "message": file_error["message"]}]}
        ]
        assert hint in file_error["message"]
        rendered = json.dumps({"message": msg, "data": data})
        assert "fixture-" not in rendered and "fake-ak" not in rendered and "fake-sk" not in rendered


@pytest.mark.django_db(transaction=True, databases=["default", "monitor_api"])
def test_mcp_returns_saved_config_and_version_if_create_deployment_fails(authenticated, mocker, settings):
    from core.errors.collecting import CollectConfigDeployError
    from kernel_api.exceptions import api_exception_handler
    from kernel_api.unified_mcp.errors import build_mcp_error
    from monitor_web.collecting.constant import OperationResult
    from monitor_web.collecting.deploy import qcloud_lifecycle
    from monitor_web.collecting.resources import backend, tencent_cloud
    from monitor_web.models import CollectorPluginConfig, CollectorPluginInfo, CollectorPluginMeta, PluginVersionHistory
    from monitor_web.models.collecting import CollectConfigMeta, DeploymentConfigVersion

    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    tenant_id = request.user.tenant_id
    payload = _qcloud_write_payload()
    for module in (backend, tencent_cloud, qcloud_lifecycle):
        mocker.patch.object(module, "get_request_tenant_id", return_value=tenant_id)
    mocker.patch.object(backend.PluginManagerFactory, "get_manager")
    plugin = CollectorPluginMeta.objects.create(
        bk_tenant_id=tenant_id, bk_biz_id=2, plugin_id="qcloud_exporter_2", plugin_type="K8S"
    )
    version = PluginVersionHistory.objects.create(
        bk_tenant_id=tenant_id,
        plugin_id=plugin.plugin_id,
        stage="release",
        config_version=1,
        info_version=1,
        config=CollectorPluginConfig.objects.create(
            collector_json=settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG["collector_json"]
        ),
        info=CollectorPluginInfo.objects.create(),
    )
    reconcile = mocker.patch.object(
        qcloud_lifecycle.TencentCloudInstaller, "reconcile", side_effect=RuntimeError("fixture-upstream-marker")
    )

    with pytest.raises(CollectConfigDeployError) as exc_info:
        metric_collector_mcp.CreateMetricCollectorResource().request(**payload)

    saved = CollectConfigMeta.objects.get(bk_tenant_id=tenant_id, bk_biz_id=2, plugin_id=plugin.plugin_id)
    assert saved.operation_result == OperationResult.FAILED
    deployment = DeploymentConfigVersion.objects.get(config_meta_id=saved.id, plugin_version=version)
    assert saved.deployment_config_id == deployment.id

    status, route_status, message, native_data = build_mcp_error(exc_info.value)
    assert (status, route_status) == (400, "invalid_params")
    assert native_data["error_type"] == "CollectConfigDeployError"
    direct = api_exception_handler(exc_info.value, {}).data
    assert direct["result"] is False
    assert direct["code"] == native_data["error_code"] == CollectConfigDeployError.code
    assert "fixture-upstream-marker" not in message and "fixture-upstream-marker" not in direct["message"]
    expected = {
        "id": saved.id,
        "deployment_id": deployment.id,
        "status": "FAILED",
        "can_rollback": False,
        "next_actions": direct["data"]["next_actions"],
    }
    assert direct["data"] == expected
    assert native_data == {
        **expected,
        "error_type": "CollectConfigDeployError",
        "error_code": CollectConfigDeployError.code,
    }
    guidance = " ".join(expected["next_actions"])
    assert "get_metric_collector_status" in guidance and "retry_metric_collector" in guidance

    reconcile.side_effect = None
    metric_collector_mcp.RetryMetricCollectorResource().request(bk_biz_id=2, id=native_data["id"], confirm=True)
    assert reconcile.call_count == 2
    assert reconcile.call_args.args[0].pk == deployment.id
    assert (
        CollectConfigMeta.objects.filter(bk_tenant_id=tenant_id, bk_biz_id=2, plugin_id=plugin.plugin_id).count() == 1
    )


@pytest.mark.parametrize("mode", ["create", "update"])
@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("target_object_type", "HOST", "必须为 CLUSTER"),
        ("target_node_type", "INSTANCE", "必须为 CLUSTER"),
        ("target_nodes", [{"bcs_cluster_id": "synthetic-cluster"}], "必须为空数组"),
    ],
)
def test_qcloud_configmap_target_fields_validated_before_save(
    authenticated, mocker, settings, mode, field, value, expected
):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    meta_qs = mocker.MagicMock()
    meta_qs.filter.return_value = meta_qs
    meta_qs.exclude.return_value = meta_qs
    meta_qs.exists.return_value = False
    mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)
    save_mock = mocker.patch.object(metric_collector_mcp.SaveCollectConfigResource, "request")
    payload = {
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
    payload[field] = value
    if mode == "update":
        mocker.patch.object(
            metric_collector_mcp,
            "_get_owned_collect_config",
            return_value=SimpleNamespace(id=10, bk_biz_id=2, collect_type="K8S", plugin_id="qcloud_exporter_2"),
        )
        payload.update(id=10, plugin_id="qcloud_exporter_2", deployment_id=1)
        resource = metric_collector_mcp.UpdateMetricCollectorResource()
    else:
        resource = metric_collector_mcp.CreateMetricCollectorResource()

    with pytest.raises(ValidationError) as exc_info:
        resource.request(**payload)
    assert field in exc_info.value.detail
    assert expected in str(exc_info.value.detail[field])
    save_mock.assert_not_called()


def test_qcloud_disabled_error_takes_precedence_for_base_plugin_id(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = {}
    meta_qs = mocker.MagicMock()
    meta_qs.filter.return_value = meta_qs
    meta_qs.exclude.return_value = meta_qs
    meta_qs.exists.return_value = False
    mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)
    save_mock = mocker.patch.object(metric_collector_mcp.SaveCollectConfigResource, "request")
    payload = {
        "bk_biz_id": "2",
        "name": "qcloud-demo",
        "collect_type": "Exporter",
        "plugin_id": "qcloud_exporter",
        "target_object_type": "CLUSTER",
        "target_node_type": "CLUSTER",
        "target_nodes": [],
        "params": {"collector": {"period": 60}, "plugin": {}},
        "label": "os",
        "confirm": True,
    }
    with pytest.raises(ValidationError, match="未启用"):
        metric_collector_mcp.CreateMetricCollectorResource().request(**payload)
    payload["collect_type"] = "K8S"
    with pytest.raises(ValidationError, match="未启用"):
        metric_collector_mcp.CreateMetricCollectorResource().request(**payload)
    save_mock.assert_not_called()


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({"plugin_display_name": "腾讯云指标采集"}, "collector_json"),
        ({"collector_json": {}}, "collector_json.template"),
        ({"collector_json": {"template": " "}}, "collector_json.template"),
    ],
)
def test_qcloud_incomplete_plugin_config_is_unavailable(authenticated, mocker, settings, config, expected):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = config
    meta_qs = mocker.MagicMock()
    meta_qs.filter.return_value = meta_qs
    meta_qs.exclude.return_value = meta_qs
    meta_qs.first.return_value = None
    meta_qs.exists.return_value = False
    meta_qs.values_list.return_value = []
    meta_qs.__iter__.return_value = iter(())
    mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)
    cfg_qs = mocker.MagicMock()
    cfg_qs.filter.return_value = cfg_qs
    cfg_qs.count.return_value = 0
    cfg_qs.values.return_value = cfg_qs
    cfg_qs.annotate.return_value = []
    mocker.patch.object(metric_collector_mcp.CollectConfigMeta, "objects", cfg_qs)
    save_mock = mocker.patch.object(metric_collector_mcp.SaveCollectConfigResource, "request")

    assert metric_collector_mcp.ListMetricCollectorPluginsResource().request(bk_biz_id="2")["count"] == 0
    with pytest.raises(ValidationError, match=expected):
        metric_collector_mcp.GetMetricCollectorPluginResource().request(bk_biz_id="2", plugin_id="qcloud_exporter")
    payload = {
        "bk_biz_id": "2",
        "name": "qcloud-demo",
        "collect_type": "K8S",
        "plugin_id": "qcloud_exporter",
        "target_object_type": "CLUSTER",
        "target_node_type": "CLUSTER",
        "target_nodes": [],
        "params": {
            "collector": {"period": 60, "timeout": 60},
            "plugin": {"config_mode": "configmap", "access_key": "fake-ak", "secret_key": "fake-sk", "configmaps": []},
        },
        "label": "os",
        "confirm": True,
    }
    with pytest.raises(ValidationError, match=expected):
        metric_collector_mcp.CreateMetricCollectorResource().request(**payload)
    save_mock.assert_not_called()


def test_qcloud_virtual_timestamps_are_stable_unknown(authenticated, mocker, settings):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    _mock_plugin_list_orm(mocker, db_plugins=[], db_versions=[])

    for _ in range(2):
        listed = metric_collector_mcp.ListMetricCollectorPluginsResource().request(bk_biz_id="2")
        assert listed["results"][0]["update_time"] is None

    meta_qs = mocker.MagicMock()
    meta_qs.filter.return_value = meta_qs
    meta_qs.exclude.return_value = meta_qs
    meta_qs.first.return_value = None
    meta_qs.exists.return_value = False
    mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", meta_qs)
    mocker.patch.object(metric_collector_mcp, "_qcloud_related_conf_count", return_value=0)
    for _ in range(2):
        detail = metric_collector_mcp.GetMetricCollectorPluginResource().request(
            bk_biz_id="2", plugin_id="qcloud_exporter"
        )
        assert detail["create_time"] is None
        assert detail["update_time"] is None


class _FakePluginQuerySet:
    def __init__(self, rows):
        self.rows = list(rows)

    def filter(self, **kwargs):
        rows = self.rows
        for key, value in kwargs.items():
            if key == "bk_tenant_id":
                rows = [row for row in rows if row.bk_tenant_id == value]
            elif key == "bk_biz_id":
                rows = [row for row in rows if row.bk_biz_id == value]
            elif key == "bk_biz_id__in":
                rows = [row for row in rows if row.bk_biz_id in value]
            elif key == "plugin_id":
                rows = [row for row in rows if row.plugin_id == value]
            elif key == "plugin_id__in":
                rows = [row for row in rows if row.plugin_id in value]
            elif key == "plugin_type":
                rows = [row for row in rows if row.plugin_type == value]
        return _FakePluginQuerySet(rows)

    def exclude(self, **kwargs):
        rows = self.rows
        if "plugin_type" in kwargs:
            rows = [row for row in rows if row.plugin_type != kwargs["plugin_type"]]
        if "plugin_type__in" in kwargs:
            rows = [row for row in rows if row.plugin_type not in kwargs["plugin_type__in"]]
        return _FakePluginQuerySet(rows)

    def exists(self):
        return bool(self.rows)

    def first(self):
        return self.rows[0] if self.rows else None

    def values_list(self, field, flat=True):
        return [getattr(row, field) for row in self.rows]

    def __iter__(self):
        return iter(self.rows)


@pytest.mark.parametrize(("plugin_type", "bk_biz_id"), [("Exporter", 3), ("Log", 0), ("SNMP_Trap", 2)])
def test_qcloud_base_id_ignores_plugins_unavailable_to_mcp(authenticated, mocker, settings, plugin_type, bk_biz_id):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    same_name_plugin = SimpleNamespace(
        bk_tenant_id="tenant-a",
        plugin_id="qcloud_exporter",
        plugin_type=plugin_type,
        bk_biz_id=bk_biz_id,
        label="os",
        tag="",
    )
    mocker.patch.object(
        metric_collector_mcp.CollectorPluginMeta,
        "objects",
        _FakePluginQuerySet([same_name_plugin]),
    )
    cfg_qs = mocker.MagicMock()
    cfg_qs.filter.return_value = cfg_qs
    cfg_qs.count.return_value = 0
    cfg_qs.values.return_value = cfg_qs
    cfg_qs.annotate.return_value = []
    mocker.patch.object(metric_collector_mcp.CollectConfigMeta, "objects", cfg_qs)

    listed = metric_collector_mcp.ListMetricCollectorPluginsResource().request(bk_biz_id="2")
    assert listed["count"] == 1
    assert [row["plugin_id"] for row in listed["results"]] == ["qcloud_exporter"]

    detail = metric_collector_mcp.GetMetricCollectorPluginResource().request(bk_biz_id="2", plugin_id="qcloud_exporter")
    assert detail["config_mode"] == "configmap"

    save_mock = mocker.patch.object(
        metric_collector_mcp.SaveCollectConfigResource,
        "request",
        return_value={"id": 1, "deployment_id": 2, "can_rollback": False},
    )
    payload = {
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
    assert metric_collector_mcp.CreateMetricCollectorResource().request(**payload)["id"] == 1
    save_mock.assert_called_once()


@pytest.mark.parametrize("plugin_type", ["K8S", "Exporter"])
def test_qcloud_detail_rejects_suffix_id_occupied_by_another_business(authenticated, mocker, settings, plugin_type):
    request, _ = authenticated
    request.mcp_permission_source = "legacy"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_ID = "qcloud_exporter"
    settings.TENCENT_CLOUD_METRIC_PLUGIN_CONFIG = _fake_qcloud_plugin_config()
    occupied_plugin = SimpleNamespace(
        bk_tenant_id="tenant-a", plugin_id="qcloud_exporter_2", plugin_type=plugin_type, bk_biz_id=3
    )
    mocker.patch.object(metric_collector_mcp.CollectorPluginMeta, "objects", _FakePluginQuerySet([occupied_plugin]))

    with pytest.raises(ValidationError, match="无权使用"):
        metric_collector_mcp.GetMetricCollectorPluginResource().request(bk_biz_id="2", plugin_id="qcloud_exporter_2")


def test_api_exception_handler_flattens_validation_error_for_mcp_only(mocker):
    from kernel_api.exceptions import api_exception_handler
    from kernel_api.unified_mcp.errors import build_mcp_error

    mocker.patch("bkmonitor.utils.request.get_request", return_value=None)
    exc = ValidationError({"params": {"collector": {"timeout": ["This field is required."]}}})

    mcp_request = SimpleNamespace(META={"HTTP_X_BKAPI_MCP_SERVER_NAME": "bk-monitor-prod-metric-collector-edit"})
    mcp_resp = api_exception_handler(exc, {"request": SimpleNamespace(_request=mcp_request)}).data
    assert mcp_resp["result"] is False
    assert mcp_resp["code"] == 400
    assert mcp_resp["message"] == "params.collector.timeout: This field is required."
    assert "ErrorDetail" not in mcp_resp["message"]

    # 多文件对象列表校验错误保留下标，便于直接定位出错文件
    multi_exc = ValidationError(
        {"params": {"plugin": {"configmaps": [{}, {"uid": ["This field is required."]}]}}}
    )
    multi_mcp_resp = api_exception_handler(multi_exc, {"request": SimpleNamespace(_request=mcp_request)}).data
    assert multi_mcp_resp["message"] == "params.plugin.configmaps[1].uid: This field is required."
    _, _, native_msg, _ = build_mcp_error(multi_exc)
    assert "params.plugin.configmaps[1].uid: This field is required." in native_msg

    plain_request = SimpleNamespace(META={})
    plain_resp = api_exception_handler(exc, {"request": SimpleNamespace(_request=plain_request)}).data
    assert plain_resp["code"] == 400
    assert "ErrorDetail(" in plain_resp["message"]

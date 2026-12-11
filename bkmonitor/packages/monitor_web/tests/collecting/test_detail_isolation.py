from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from constants.cmdb import TargetNodeType, TargetObjectType
from core.errors.collecting import CollectConfigNotExist
from monitor_web.collecting.resources import backend, frontend
from monitor_web.commons.cc.resources import backend_resources as cc


@pytest.fixture
def config_meta(mocker):
    config_json = [
        {"name": "password", "mode": "plugin", "type": "password", "default": "", "description": "密码"},
        {"name": "secret", "mode": "plugin", "type": "encrypt", "default": "", "description": "密钥"},
    ]
    plugin_detail = {
        "plugin_id": "sample",
        "plugin_display_name": "Sample",
        "config_json": config_json,
        "metric_json": [],
    }
    deployment = SimpleNamespace(
        target_node_type=TargetNodeType.TOPO,
        target_nodes=[{"bk_obj_id": "module", "bk_inst_id": 8}],
        plugin_version=SimpleNamespace(config_version=1, config=SimpleNamespace(config_json=config_json)),
        params={"collector": {"period": 60}, "plugin": {"password": "sample-password", "secret": "sample-secret"}},
        remote_collecting_host=None,
        subscription_id=1,
    )
    meta = SimpleNamespace(
        id=1,
        bk_biz_id=2,
        name="Sample config",
        collect_type="Script",
        label="host",
        target_object_type=TargetObjectType.HOST,
        deployment_config_id=1,
        deployment_config=deployment,
        plugin=SimpleNamespace(
            get_release_ver_by_config_ver=Mock(
                return_value=SimpleNamespace(get_plugin_version_detail=Mock(return_value=plugin_detail))
            )
        ),
        label_info={},
        create_time="",
        create_user="admin",
        update_time="",
        update_user="admin",
    )
    query = mocker.patch.object(backend.CollectConfigMeta.objects, "select_related")
    query.return_value.get.return_value = meta
    return meta, query


def config_detail(**params):
    handler = backend.CollectConfigDetailResource()
    return handler.perform_request(handler.validate_request_data({"id": 1, "bk_biz_id": 2, **params}))


@pytest.mark.parametrize("target_object_type", [TargetObjectType.HOST, TargetObjectType.SERVICE])
@pytest.mark.parametrize(
    "node_type",
    [
        TargetNodeType.TOPO,
        TargetNodeType.INSTANCE,
        TargetNodeType.SERVICE_TEMPLATE,
        TargetNodeType.SET_TEMPLATE,
        TargetNodeType.DYNAMIC_GROUP,
    ],
)
def test_basic_info_never_resolves_targets_and_masks_secrets(mocker, config_meta, target_object_type, node_type):
    meta, query = config_meta
    meta.target_object_type = target_object_type
    meta.deployment_config.target_node_type = node_type
    commons = Mock()
    cmdb = Mock()
    mocker.patch.object(backend.resource, "commons", new=commons)
    mocker.patch.object(backend.api, "cmdb", new=cmdb)
    commons.get_host_instance_by_node.side_effect = TimeoutError
    cmdb.search_dynamic_group.side_effect = TimeoutError
    mocker.patch.object(frontend.resource.collecting, "collect_config_detail", side_effect=config_detail)
    targets = mocker.patch.object(frontend.resource.collecting, "frontend_collect_config_target_info")

    result = frontend.FrontendCollectConfigDetailResource().perform_request(
        {"id": 1, "bk_biz_id": 2, "with_target_info": False}
    )

    assert result["basic_info"]["name"] == meta.name
    assert result["extend_info"]["plugin"] == {"password": True, "secret": True}
    assert [item["value"] for item in result["runtime_params"]] == [True, True]
    query.return_value.get.assert_called_once_with(id=1, bk_biz_id=2)
    assert not commons.mock_calls
    assert not cmdb.mock_calls
    targets.assert_not_called()


def test_basic_info_preserves_configuration_and_plugin_errors(mocker, config_meta):
    meta, query = config_meta
    query.return_value.get.side_effect = backend.CollectConfigMeta.DoesNotExist
    with pytest.raises(CollectConfigNotExist):
        config_detail(resolve_target=False)
    query.return_value.get.side_effect = None
    meta.plugin.get_release_ver_by_config_ver.side_effect = RuntimeError("plugin version unavailable")
    with pytest.raises(RuntimeError, match="plugin version unavailable"):
        config_detail(resolve_target=False)


@pytest.mark.parametrize("with_agent_status", [True, False])
def test_full_detail_preserves_default_target_resolution(mocker, config_meta, with_agent_status):
    targets = mocker.patch.object(backend.resource.commons, "get_host_instance_by_node", return_value=[{"count": 3}])
    result = config_detail(**({} if with_agent_status else {"with_agent_status": False}))
    assert result["target"] == [{"count": 3}]
    assert targets.call_args.args[0]["with_agent_status"] is with_agent_status


@pytest.mark.parametrize("agent_status", ["normal", "abnormal", "not_exist"])
def test_instance_target_keeps_existing_agent_status(mocker, config_meta, agent_status):
    meta, _ = config_meta
    meta.deployment_config.target_node_type = TargetNodeType.INSTANCE
    meta.deployment_config.target_nodes = [{"bk_host_id": 1}]
    row = {
        "display_name": "sample-host",
        "bk_host_id": 1,
        "ip": "host-a",
        "agent_status": agent_status,
        "bk_cloud_name": "cloud",
    }
    mocker.patch.object(backend.resource.commons, "get_host_instance_by_ip", return_value=[row])
    detail = mocker.patch.object(frontend.resource.collecting, "collect_config_detail", side_effect=config_detail)
    result = frontend.FrontendCollectConfigTargetInfoResource().perform_request({"id": 1, "bk_biz_id": 2})
    assert result["table_data"] == [row]
    assert detail.call_args.kwargs["with_agent_status"] is False


def test_frontend_default_still_composes_target_info(mocker, config_meta):
    mocker.patch.object(frontend.resource.collecting, "collect_config_detail", side_effect=config_detail)
    targets = mocker.patch.object(
        frontend.resource.collecting, "frontend_collect_config_target_info", return_value={"table_data": []}
    )
    handler = frontend.FrontendCollectConfigDetailResource()
    result = handler.perform_request(handler.validate_request_data({"id": 1, "bk_biz_id": 2}))
    assert result["target_info"] == {"table_data": []}
    targets.assert_called_once_with(id=1, bk_biz_id=2)


def node(kind, ident, children=None):
    return {"bk_obj_id": kind, "bk_inst_id": ident, "bk_inst_name": f"{kind}-{ident}", "child": children or []}


@pytest.fixture
def topology(mocker):
    tree = node("biz", 2, [node("set", 1, [node("module", 8), node("module", 9)])])
    mocker.patch.object(cc.resource.cc, "topo_tree", return_value=tree)
    mocker.patch.object(
        cc.api.cmdb,
        "get_module",
        return_value=[
            SimpleNamespace(bk_module_id=ident, service_category_id=1, service_template_id=4) for ident in [8, 9]
        ],
    )
    mocker.patch.object(cc, "ServiceCategorySearcher").return_value.search.return_value = "category"
    hosts = [
        SimpleNamespace(bk_host_id=1, bk_module_ids=[8, 9]),
        SimpleNamespace(bk_host_id=2, bk_module_ids=[8]),
        SimpleNamespace(bk_host_id=3, bk_module_ids=[9]),
    ]
    mocker.patch.object(cc.api.cmdb, "get_host_by_topo_node", return_value=hosts)
    mocker.patch.object(cc.api.cmdb, "get_host_page", return_value={"items": hosts, "total": len(hosts)})
    mocker.patch.object(
        cc.api.cmdb,
        "get_service_instance_by_topo_node",
        return_value=[
            SimpleNamespace(bk_host_id=1, bk_module_id=8, service_instance_id=10),
            SimpleNamespace(bk_host_id=1, bk_module_id=9, service_instance_id=11),
            SimpleNamespace(bk_host_id=2, bk_module_id=8, service_instance_id=12),
            SimpleNamespace(bk_host_id=999, bk_module_id=8, service_instance_id=13),
        ],
    )
    return hosts


@pytest.mark.parametrize("inst_type", [TargetObjectType.HOST, TargetObjectType.SERVICE])
def test_target_api_topology_survives_agent_query_timeout(mocker, config_meta, topology, inst_type):
    meta, _ = config_meta
    meta.target_object_type = inst_type
    mocker.patch.object(frontend.resource.collecting, "collect_config_detail", side_effect=config_detail)
    handler_type = (
        cc.GetHostInstanceByNodeResource if inst_type == TargetObjectType.HOST else cc.GetServiceInstanceByNodeResource
    )
    handler = handler_type()
    target_resource = (
        "get_host_instance_by_node" if inst_type == TargetObjectType.HOST else "get_service_instance_by_node"
    )
    mocker.patch.object(
        cc.resource.commons,
        target_resource,
        side_effect=lambda data: handler.perform_request(handler.validate_request_data(data)),
    )
    agent = mocker.patch.object(cc.resource.cc, "get_agent_status", side_effect=TimeoutError("query unavailable"))
    result = frontend.FrontendCollectConfigTargetInfoResource().perform_request({"id": 1, "bk_biz_id": 2})
    assert result == {
        "target_node_type": TargetNodeType.TOPO,
        "table_data": [{"bk_inst_name": "module-8", "count": 2, "labels": ["category"]}],
    }
    agent.assert_not_called()


@pytest.mark.parametrize("handler_type", [cc.GetHostInstanceByNodeResource, cc.GetServiceInstanceByNodeResource])
def test_counts_labels_and_host_dedup_are_preserved_without_agent_query(mocker, topology, handler_type):
    agent = mocker.patch.object(cc.resource.cc, "get_agent_status", return_value={1: 0, 2: -1, 3: 2})
    data = {"bk_biz_id": 2, "node_list": [{"bk_biz_id": 2, "bk_obj_id": "set", "bk_inst_id": 1}]}
    handler = handler_type()
    full = handler.perform_request(handler.validate_request_data(deepcopy(data)))[0]
    agent.assert_called_once()
    agent.reset_mock(side_effect=True)
    agent.side_effect = TimeoutError("query unavailable")
    count = handler.perform_request(handler.validate_request_data({**deepcopy(data), "with_agent_status": False}))[0]
    assert "agent_error_count" not in count
    assert full.pop("agent_error_count") == (2 if handler_type is cc.GetHostInstanceByNodeResource else 1)
    assert count == full
    assert count["count"] == 3
    assert set(count["all_host"]) == ({1, 2, 3} if handler_type is cc.GetHostInstanceByNodeResource else {1, 2})
    assert count["labels"] == ["category"]
    agent.assert_not_called()


def test_host_counts_page_only_selected_modules_and_reset_previous_scope(mocker, topology):
    hosts = [SimpleNamespace(bk_host_id=ident, bk_module_ids=[8, 9]) for ident in range(501)]
    all_hosts = mocker.patch.object(cc.api.cmdb, "get_host_by_topo_node", side_effect=AssertionError("full inventory"))
    agent = mocker.patch.object(cc.resource.cc, "get_agent_status", side_effect=TimeoutError)
    get_page = mocker.patch.object(
        cc.api.cmdb,
        "get_host_page",
        side_effect=[{"items": hosts[:500], "total": 501}, {"items": hosts[500:], "total": 501}],
    )
    handler = cc.GetHostInstanceByNodeResource()
    handler.need_search_module_ids = {999}
    data = {
        "bk_biz_id": 2,
        "node_list": [{"bk_biz_id": 2, "bk_obj_id": "set", "bk_inst_id": 1}],
        "with_agent_status": False,
    }
    result = handler.perform_request(handler.validate_request_data(data))[0]
    assert result["count"] == 501
    assert len(result["all_host"]) == 501
    assert [call.kwargs["page"] for call in get_page.call_args_list] == [1, 2]
    assert all(call.kwargs["topo_nodes"] == {"module": [8, 9]} for call in get_page.call_args_list)
    all_hosts.assert_not_called()
    agent.assert_not_called()


def test_host_counts_push_filter_before_reading_large_inventory(mocker, topology):
    from api.cmdb import default as cmdb

    inventory = [(ident, 999) for ident in range(100000)] + [(100001, 8), (100002, 9)]

    def query(params):
        rules = params["module_property_filter"]["rules"]
        assert rules == [{"field": "bk_module_id", "operator": "in", "value": [8, 9]}]
        selected = [(ident, module) for ident, module in inventory if module in rules[0]["value"]]
        return {
            "count": len(selected),
            "info": [
                {
                    "host": {"bk_host_id": ident, "bk_host_innerip": f"host-{ident}", "bk_cloud_id": 0},
                    "topo": [{"bk_set_id": 1, "module": [{"bk_module_id": module}]}],
                }
                for ident, module in selected
            ],
        }

    get_all = mocker.patch.object(cmdb, "get_host_dict_by_biz", side_effect=AssertionError("full inventory"))
    client = mocker.patch.object(cmdb.client, "list_biz_hosts_topo", side_effect=query)
    mocker.patch.object(cmdb.api.cmdb, "search_cloud_area", return_value=[])
    page_handler = cmdb.GetHostPage()
    mocker.patch.object(
        cc.api.cmdb,
        "get_host_page",
        side_effect=lambda **data: page_handler.perform_request(page_handler.validate_request_data(data)),
    )
    handler = cc.GetHostInstanceByNodeResource()
    result = handler.perform_request(
        handler.validate_request_data(
            {
                "bk_biz_id": 2,
                "node_list": [{"bk_biz_id": 2, "bk_obj_id": "set", "bk_inst_id": 1}],
                "with_agent_status": False,
            }
        )
    )
    assert result[0]["count"] == 2
    assert set(result[0]["all_host"]) == {100001, 100002}
    client.assert_called_once()
    get_all.assert_not_called()


@pytest.mark.parametrize("inst_type", [TargetObjectType.HOST, TargetObjectType.SERVICE])
@pytest.mark.parametrize("template_type", [TargetNodeType.SERVICE_TEMPLATE, TargetNodeType.SET_TEMPLATE])
def test_template_counts_pass_agent_switch_to_host_and_service(mocker, topology, inst_type, template_type):
    selected = SimpleNamespace(
        bk_inst_id=1 if template_type == TargetNodeType.SET_TEMPLATE else 8,
        bk_inst_name="target",
        bk_obj_id="set" if template_type == TargetNodeType.SET_TEMPLATE else "module",
        bk_module_id=8,
        service_category_id=1,
        set_template_id=4,
        service_template_id=4,
    )
    mocker.patch.object(cc.api.cmdb, "get_set", return_value=[selected])
    if template_type == TargetNodeType.SERVICE_TEMPLATE:
        mocker.patch.object(cc.api.cmdb, "get_module", return_value=[selected])
    handler_type = (
        cc.GetHostInstanceByNodeResource if inst_type == TargetObjectType.HOST else cc.GetServiceInstanceByNodeResource
    )
    handler = handler_type()
    target_resource = (
        "get_host_instance_by_node" if inst_type == TargetObjectType.HOST else "get_service_instance_by_node"
    )
    mocker.patch.object(
        cc.resource.commons,
        target_resource,
        side_effect=lambda data: handler.perform_request(handler.validate_request_data(data)),
    )
    mocker.patch.object(cc, "ServiceCategorySearcher").return_value.search.return_value = None
    agent = mocker.patch.object(cc.resource.cc, "get_agent_status", side_effect=TimeoutError)
    template_handler = cc.GetNodesByTemplate()
    result = template_handler.perform_request(
        template_handler.validate_request_data(
            {
                "bk_biz_id": 2,
                "bk_obj_id": template_type,
                "bk_inst_ids": [4],
                "bk_inst_type": inst_type,
                "with_agent_status": False,
            }
        )
    )
    assert result[0]["count"] == (3 if template_type == TargetNodeType.SET_TEMPLATE else 2)
    assert "agent_error_count" not in result[0]
    agent.assert_not_called()


@pytest.mark.parametrize(
    "handler_type", [cc.GetHostInstanceByNodeResource, cc.GetServiceInstanceByNodeResource, cc.GetNodesByTemplate]
)
def test_count_only_and_status_responses_have_distinct_cache_keys(handler_type):
    handler = handler_type()
    params = {"bk_biz_id": 2, "node_list": []}
    full_key = handler._using_cache._cache_key(handler._cache_target_func, (params,), {})
    count_key = handler._using_cache._cache_key(
        handler._cache_target_func, ({**params, "with_agent_status": False},), {}
    )
    assert full_key != count_key


def test_host_node_with_agent_status_pushes_target_for_small_scope_and_skips_for_large(mocker, topology):
    extra_host = SimpleNamespace(bk_host_id=99, bk_module_ids=[999])
    mocker.patch.object(cc.api.cmdb, "get_host_by_topo_node", return_value=[*topology, extra_host])
    agent = mocker.patch.object(cc.resource.cc, "get_agent_status", return_value={1: 0, 2: 3})

    handler = cc.GetHostInstanceByNodeResource()
    data = {"bk_biz_id": 2, "node_list": [{"bk_biz_id": 2, "bk_obj_id": "module", "bk_inst_id": 8}]}
    result = handler.perform_request(handler.validate_request_data(data))[0]

    agent.assert_called_once()
    called_biz_id, called_hosts = agent.call_args.args
    assert called_biz_id == 2
    assert [host.bk_host_id for host in called_hosts] == [1, 2]
    assert agent.call_args.kwargs == {"push_host_target": True, "check_nodeman": False}
    assert result["count"] == 2
    assert result["agent_error_count"] == 1

    # 超过阈值时关闭线性目标下推
    agent.reset_mock()
    mocker.patch.object(cc.GetHostInstanceByNodeResource, "MAX_PUSH_HOST_TARGET_COUNT", 1)
    handler = cc.GetHostInstanceByNodeResource()
    handler.perform_request(handler.validate_request_data(data))
    assert agent.call_args.kwargs == {"push_host_target": False, "check_nodeman": False}


def test_service_node_with_agent_status_threshold_controls_uq_conditions(mocker, topology, settings):
    settings.IPV6_SUPPORT_BIZ_LIST = []
    hosts = [
        SimpleNamespace(bk_host_id=1, bk_host_innerip="127.0.0.1", bk_cloud_id=0, bk_module_ids=[8]),
        SimpleNamespace(bk_host_id=2, bk_host_innerip="127.0.0.2", bk_cloud_id=0, bk_module_ids=[8]),
    ]
    mocker.patch.object(cc.api.cmdb, "get_host_by_topo_node", return_value=hosts)
    unify_query = mocker.patch("monitor_web.cc.resources.cmdb.UnifyQuery")
    unify_query.return_value.is_partial = False
    unify_query.return_value.query_data.return_value = [
        {"_result_": 12.0, "bk_host_id": "1", "bk_target_ip": "127.0.0.1", "bk_target_cloud_id": "0"},
    ]
    host_details = mocker.patch("monitor_web.cc.resources.cmdb.host_queries.details")

    # 小集合（<= 阈值）：保留 UQ 目标下推
    handler = cc.GetServiceInstanceByNodeResource()
    data = {"bk_biz_id": 2, "node_list": [{"bk_biz_id": 2, "bk_obj_id": "module", "bk_inst_id": 8}]}
    result = handler.perform_request(handler.validate_request_data(data))[0]
    small_conditions = unify_query.call_args.kwargs["data_sources"][0].to_unify_query_config()[0]["conditions"]
    assert small_conditions["field_list"] == [
        {"field_name": "bk_target_ip", "value": ["127.0.0.1", "127.0.0.2"], "op": "contains"},
        {"field_name": "bk_target_cloud_id", "value": ["0"], "op": "contains"},
    ]
    assert result["count"] == 2
    assert result["agent_error_count"] == 1
    host_details.assert_not_called()

    # 大集合（> 阈值）：关闭 UQ 目标下推，生成空过滤条件
    unify_query.reset_mock()
    mocker.patch.object(cc.GetHostInstanceByNodeResource, "MAX_PUSH_HOST_TARGET_COUNT", 1)
    handler = cc.GetServiceInstanceByNodeResource()
    result = handler.perform_request(handler.validate_request_data(data))[0]
    large_conditions = unify_query.call_args.kwargs["data_sources"][0].to_unify_query_config()[0]["conditions"]
    assert large_conditions == {"field_list": [], "condition_list": []}
    assert result["count"] == 2
    assert result["agent_error_count"] == 1
    host_details.assert_not_called()


def test_host_counts_fallback_to_cached_inventory_when_modules_exceed_cmdb_in_limit(mocker):
    child_modules = [
        {"bk_obj_id": "module", "bk_inst_id": idx, "bk_inst_name": f"m-{idx}", "child": []} for idx in range(501)
    ]
    mocker.patch.object(
        cc.resource.cc,
        "topo_tree",
        return_value={"bk_obj_id": "biz", "bk_inst_id": 2, "bk_inst_name": "biz-2", "child": child_modules},
    )
    hosts = [SimpleNamespace(bk_host_id=1, bk_module_ids=[0]), SimpleNamespace(bk_host_id=2, bk_module_ids=[500])]
    all_hosts = mocker.patch.object(cc.api.cmdb, "get_host_by_topo_node", return_value=hosts)
    get_page = mocker.patch.object(
        cc.api.cmdb, "get_host_page", side_effect=AssertionError("should not page >500 modules")
    )
    mocker.patch.object(cc.api.cmdb, "get_module", return_value=[])

    handler = cc.GetHostInstanceByNodeResource()
    data = {
        "bk_biz_id": 2,
        "node_list": [{"bk_biz_id": 2, "bk_obj_id": "biz", "bk_inst_id": 2}],
        "with_agent_status": False,
        "with_service_category": False,
    }
    result = handler.perform_request(handler.validate_request_data(data))[0]

    assert result["count"] == 2
    assert set(result["all_host"]) == {1, 2}
    all_hosts.assert_called_once_with(bk_biz_id=2)
    get_page.assert_not_called()


def test_host_counts_fallback_to_cached_inventory_when_first_page_reports_large_total(mocker, topology):
    hosts = [SimpleNamespace(bk_host_id=ident, bk_module_ids=[8]) for ident in range(2501)]
    all_hosts = mocker.patch.object(cc.api.cmdb, "get_host_by_topo_node", return_value=hosts)
    get_page = mocker.patch.object(
        cc.api.cmdb,
        "get_host_page",
        return_value={"items": hosts[:500], "total": 2501},
    )

    handler = cc.GetHostInstanceByNodeResource()
    data = {
        "bk_biz_id": 2,
        "node_list": [{"bk_biz_id": 2, "bk_obj_id": "set", "bk_inst_id": 1}],
        "with_agent_status": False,
    }
    result = handler.perform_request(handler.validate_request_data(data))[0]

    assert result["count"] == 2501
    get_page.assert_called_once()
    all_hosts.assert_called_once_with(bk_biz_id=2)


def test_get_template_with_count_skips_agent_status(mocker):
    mocker.patch.object(
        cc.api.cmdb,
        "get_dynamic_query",
        return_value={"children": [{"id": 10, "name": "tpl-a"}]},
    )
    get_nodes = mocker.patch.object(
        cc.resource.commons,
        "get_nodes_by_template",
        return_value=[{"SERVICE_TEMPLATE": 10, "count": 4}],
    )

    handler = cc.GetTemplateResource()
    result = handler.perform_request(
        handler.validate_request_data(
            {
                "bk_biz_id": 2,
                "bk_obj_id": TargetNodeType.SERVICE_TEMPLATE,
                "bk_inst_type": TargetObjectType.HOST,
                "with_count": True,
            }
        )
    )

    get_nodes.assert_called_once_with(
        {
            "bk_biz_id": 2,
            "bk_obj_id": TargetNodeType.SERVICE_TEMPLATE,
            "bk_inst_type": TargetObjectType.HOST,
            "bk_inst_ids": [10],
            "with_agent_status": False,
        }
    )
    assert result["children"][0]["nodes_count"] == 1
    assert result["children"][0]["instances_count"] == 4


def test_host_agent_status_skips_linear_target(mocker):
    from monitor_web.commons.cc.resources import frontend_resources as cc_frontend

    host = SimpleNamespace(
        bk_host_id=1,
        bk_host_innerip="127.0.0.1",
        bk_host_innerip_v6="",
        bk_cloud_id=0,
        bk_os_type="1",
        bk_os_type_name="linux",
        bk_os_name="Linux",
        bk_cloud_name="default",
        display_name="127.0.0.1",
    )
    mocker.patch.object(cc_frontend.api.cmdb, "get_host_by_topo_node", return_value=[host])
    agent = mocker.patch.object(cc_frontend.resource.cc, "get_agent_status", return_value={1: 0})

    handler = cc_frontend.HostAgentStatusResource()
    result = handler.perform_request(handler.validate_request_data({"bk_biz_id": 2}))

    agent.assert_called_once_with(bk_biz_id=2, hosts=[host], push_host_target=False)
    assert len(result) == 1
    assert result[0]["agent_status"] == 0

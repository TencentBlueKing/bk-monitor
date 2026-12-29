#! /usr/bin/env python
"""merge_resources 的 operationId 唯一性校验测试。

apigateway 要求 operationId 全局唯一，重复会在部署阶段被网关以 `40002 校验失败`
拒绝，导致 migrate Job CrashLoopBackOff。这里在合并阶段就拦住该类回归。

脚本不是包模块，按文件路径动态加载，便于在任意 python 环境下独立运行：
    python support-files/apigw/scripts/test_merge_resources.py
"""

import ast
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

_SCRIPT = Path(__file__).with_name("merge_resources.py")
_spec = importlib.util.spec_from_file_location("merge_resources", _SCRIPT)
merge_resources = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(merge_resources)

check_unique_operation_ids = merge_resources.check_unique_operation_ids
merge_resources_func = merge_resources.merge_resources

_RESOURCES_DIR = _SCRIPT.parent.parent / "resources"
_DOCS_DIR = _SCRIPT.parent.parent / "docs/zh"
_INTERNAL_APM_FILE = _RESOURCES_DIR / "internal/app/apm.yaml"
_EXTERNAL_APM_FILE = _RESOURCES_DIR / "external/app/apm.yaml"
_METADATA_FILE = _RESOURCES_DIR / "internal/app/metadata.yaml"
_ALARM_STRATEGY_FILE = _RESOURCES_DIR / "external/app/alarm_strategy.yaml"
_ALERT_FILE = _RESOURCES_DIR / "external/app/alert.yaml"
_ALERT_MCP_FILE = _RESOURCES_DIR / "internal/user/alert_mcp.yaml"
_ALERT_HANDLING_MCP_FILE = _RESOURCES_DIR / "internal/user/alert_handling_mcp.yaml"
_LOG_COLLECTION_MCP_FILE = _RESOURCES_DIR / "internal/user/log_collection_mcp.yaml"
_LOG_COLLECTION_INDEX_SET_MCP_FILE = _RESOURCES_DIR / "internal/user/log_collection_index_set_mcp.yaml"
_LOG_COLLECTION_SPECIAL_CREATE_MCP_FILE = _RESOURCES_DIR / "internal/user/log_collection_special_create_mcp.yaml"
_LOG_COLLECTION_SPECIAL_UPDATE_MCP_FILE = _RESOURCES_DIR / "internal/user/log_collection_special_update_mcp.yaml"

_ALERT_QUERY_OPERATION_IDS = {
    "list_alerts",
    "get_alert_top_n",
    "get_strategy_snapshot",
    "get_strategy_detail",
    "get_alert_info",
    "get_alert_events",
    "get_alert_event_ts",
    "get_alert_event_tag_detail",
    "get_alert_k8s_target",
    "get_alert_host_target",
    "get_alert_traces",
    "get_alert_log_relations",
}
_ALERT_HANDLING_OPERATION_IDS = {
    "search_alarm_strategies",
    "get_alarm_strategy",
    "create_alarm_strategy",
    "update_alarm_strategy",
    "search_alarm_shields",
    "get_alarm_shield",
    "create_alarm_shield",
    "update_alarm_shield",
    "disable_alarm_shield",
    "search_alarm_notice_groups",
    "create_alarm_notice_group",
    "update_alarm_notice_group",
    "search_alarm_action_configs",
    "get_alarm_action_config",
    "update_alarm_action_config",
    "search_alarm_assign_groups",
    "save_alarm_assign_group",
    "delete_alarm_assign_group",
}


def _load_paths(file: Path) -> dict[str, dict]:
    return yaml.safe_load(file.read_text())["paths"]


def _operation_ids(paths: dict[str, dict]) -> set[str]:
    return {method_data["operationId"] for path_data in paths.values() for method_data in path_data.values()}


def test_check_unique_operation_ids_passes_on_unique():
    merged = {
        "/app/apm/calculate_by_range/": {"post": {"operationId": "calculate_by_range"}},
        "/mcp/calculate_by_range/": {"post": {"operationId": "apm_mcp_calculate_by_range"}},
    }
    # 不应抛出
    check_unique_operation_ids(merged)


def test_check_unique_operation_ids_raises_on_duplicate():
    merged = {
        "/app/apm/calculate_by_range/": {"post": {"operationId": "calculate_by_range"}},
        "/mcp/calculate_by_range/": {"post": {"operationId": "calculate_by_range"}},
    }
    with pytest.raises(ValueError, match="duplicate operationId 'calculate_by_range'"):
        check_unique_operation_ids(merged)


def test_check_unique_operation_ids_ignores_missing_operation_id():
    # 缺失 operationId 的方法不参与唯一性校验，不应误报
    merged = {
        "/a/": {"get": {}},
        "/b/": {"get": {}},
    }
    check_unique_operation_ids(merged)


def test_check_openapi_schema_types_rejects_type_list():
    schema = {"type": "object", "properties": {"limit": {"type": ["string", "null"]}}}
    merged = {"/mcp/a/": {"post": {"requestBody": {"content": {"application/json": {"schema": schema}}}}}}
    with pytest.raises(ValueError, match=r"properties\.limit: OpenAPI 3\.0 schema type must be a string"):
        merge_resources.check_openapi_schema_types(merged)

    schema["properties"]["limit"] = {"type": "string", "nullable": True}
    merge_resources.check_openapi_schema_types(merged)


def test_alert_mcp_resource_groups_are_disjoint():
    """告警查询与处置 MCP 必须保持独立，查询资源固定为当前 12 个。"""
    query_paths = _load_paths(_ALERT_MCP_FILE)
    handling_paths = _load_paths(_ALERT_HANDLING_MCP_FILE)

    assert len(query_paths) == 12
    assert _operation_ids(query_paths) == _ALERT_QUERY_OPERATION_IDS
    assert set(query_paths).isdisjoint(handling_paths)
    assert _operation_ids(query_paths).isdisjoint(_operation_ids(handling_paths))


def test_alert_handling_mcp_contract():
    """告警处置 MCP 必须精确包含 18 个资源并使用独立标签。"""
    paths = _load_paths(_ALERT_HANDLING_MCP_FILE)

    assert len(paths) == 18
    assert set(paths) == {f"/mcp/{operation_id}/" for operation_id in _ALERT_HANDLING_OPERATION_IDS}
    assert _operation_ids(paths) == _ALERT_HANDLING_OPERATION_IDS
    for path_data in paths.values():
        for method_data in path_data.values():
            assert method_data["tags"] == ["alert_handling_mcp"]


def test_log_collection_clean_config_mcp_contract():
    """清洗写入必须传完整配置；存储写入只允许传存储参数。"""
    clean_config_mcp_file = _RESOURCES_DIR / "internal/user/log_collection_clean_config_mcp.yaml"
    paths = _load_paths(clean_config_mcp_file)

    assert set(paths) == {"/mcp/update_log_collector_clean_config/", "/mcp/update_log_collector_storage/"}
    method_data = paths["/mcp/update_log_collector_clean_config/"]["post"]
    schema = method_data["requestBody"]["content"]["application/json"]["schema"]
    assert method_data["operationId"] == "update_log_collector_clean_config"
    assert method_data["tags"] == ["log_collection_mcp"]
    assert method_data["x-bk-apigateway-resource"]["backend"] == {
        "name": "default",
        "method": "post",
        "path": "/api/v4/log_collection_clean_config/update_clean_config/",
        "matchSubpath": False,
        "timeout": 30,
    }
    assert {
        "storage_cluster_id",
        "retention",
        "allocation_min_days",
        "storage_replies",
        "es_shards",
        "confirm",
    }.issubset(schema["required"])
    assert schema["properties"]["confirm"]["enum"] == [True]
    assert schema["additionalProperties"] is False
    assert "template_id" not in schema["properties"]
    assert "template_name" not in schema["properties"]

    storage = paths["/mcp/update_log_collector_storage/"]["post"]
    assert storage["operationId"] == "update_log_collector_storage"
    assert storage["tags"] == ["log_collection_mcp"]
    resource = storage["x-bk-apigateway-resource"]
    assert resource["backend"]["method"] == "post"
    assert resource["backend"]["path"] == "/api/v4/log_collection_clean_config/update_storage/"
    assert resource["authConfig"]["oauth2PersonalClientEnabled"] is True
    schema = storage["requestBody"]["content"]["application/json"]["schema"]
    required = {"bk_biz_id", "collector_config_id", "confirm"}
    optional = {"storage_cluster_id", "retention", "allocation_min_days", "storage_replies", "es_shards"}
    assert set(schema["required"]) == required
    assert set(schema["properties"]) == required | optional
    assert "anyOf" not in schema
    assert schema["properties"]["confirm"]["enum"] == [True]
    assert schema["additionalProperties"] is False


def test_log_clustering_remark_mcp_contract():
    paths = _load_paths(_RESOURCES_DIR / "internal/user/log_mcp.yaml")
    search = paths["/mcp/search_log_clustering_pattern/"]["post"]
    assert "groups" in search["description"]
    for action, fields in (
        ("set", {"remark"}),
        ("update", {"old_remark", "new_remark", "create_time"}),
        ("delete", {"remark", "create_time"}),
    ):
        name = f"{action}_log_clustering_remark"
        operation = paths[f"/mcp/{name}/"]["post"]
        assert operation["operationId"] == name
        assert name in search["description"]
        assert "search_log_clustering_pattern" in operation["description"]
        assert "confirm=true" in operation["description"]
        assert "不要自动重试" in operation["description"]
        assert "Do not retry automatically" in operation["description"]
        resource = operation["x-bk-apigateway-resource"]
        assert resource["backend"]["method"] == "post"
        assert resource["backend"]["path"] == f"/api/v4/log_search/{name}/"
        assert resource["authConfig"]["userVerifiedRequired"] is True
        assert resource["authConfig"]["resourcePermissionRequired"] is True
        assert resource["authConfig"]["oauth2PersonalClientEnabled"] is False
        schema = operation["requestBody"]["content"]["application/json"]["schema"]
        required = {"bk_biz_id", "index_set_id", "signature", "origin_pattern", "groups", "confirm"} | fields
        assert set(schema["required"]) == set(schema["properties"]) == required
        assert schema["additionalProperties"] is False
        assert schema["properties"]["confirm"]["enum"] == [True]
        assert schema["properties"]["groups"]["additionalProperties"] == {"type": "string"}
        assert schema["properties"]["origin_pattern"]["nullable"] is True


def test_log_storage_cluster_discovery_mcp_contract():
    paths = _load_paths(_RESOURCES_DIR / "internal/user/log_collection_discovery_mcp.yaml")
    method = paths["/mcp/list_log_storage_clusters/"]["get"]
    assert method["operationId"] == "list_log_storage_clusters"
    assert method["tags"] == ["log_collection_mcp"]
    params = {param["name"]: param for param in method["parameters"]}
    assert params["bk_biz_id"]["required"]
    assert not params["cluster_type"]["required"]
    assert params["cluster_type"]["schema"]["enum"] == ["all", "elasticsearch", "doris"]
    assert params["cluster_type"]["schema"]["default"] == "all"
    resource = method["x-bk-apigateway-resource"]
    assert resource["backend"]["method"] == "get"
    assert resource["backend"]["path"] == "/api/v4/log_collection/list_storage_clusters/"
    assert resource["authConfig"]["oauth2PersonalClientEnabled"] is True


def test_log_collection_mcp_contract():
    """日志采集 MCP 暴露列表、采集器详情和索引集详情查询。"""
    paths = _load_paths(_LOG_COLLECTION_MCP_FILE)

    assert set(paths) == {
        "/mcp/list_log_collectors/",
        "/mcp/find_log_collectors/",
        "/mcp/get_log_collector/",
        "/mcp/get_log_index_set/",
    }
    assert _operation_ids(paths) == {
        "find_log_collectors",
        "list_log_collectors",
        "get_log_collector",
        "get_log_index_set",
    }
    list_schema = paths["/mcp/list_log_collectors/"]["get"]["parameters"]
    list_parameter_names = {parameter["name"] for parameter in list_schema}
    assert {"conditions", "ordering"}.issubset(list_parameter_names)
    assert {
        "parent_index_set_id",
        "exclude_parent_index_set_id",
        "exclude_not_completed",
        "exclude_not_data",
        "include_related_spaces",
    }.isdisjoint(list_parameter_names)
    access_type_parameter = next(parameter for parameter in list_schema if parameter["name"] == "log_access_type")
    assert "bkdata" in access_type_parameter["schema"]["items"]["enum"]
    index_set_parameters = paths["/mcp/get_log_index_set/"]["get"]["parameters"]
    assert {parameter["name"] for parameter in index_set_parameters} == {"bk_biz_id", "index_set_id"}
    assert paths["/mcp/get_log_index_set/"]["get"]["x-bk-apigateway-resource"]["backend"]["path"] == (
        "/api/v4/log_collection/get_index_set/"
    )
    for path_data in paths.values():
        for method_data in path_data.values():
            assert method_data["tags"] == ["log_collection_mcp"]
            resource = method_data["x-bk-apigateway-resource"]
            assert resource["backend"]["method"] == "get"
            assert {k: v for k, v in resource["authConfig"].items() if k != "oauth2PersonalClientEnabled"} == {
                "userVerifiedRequired": True,
                "appVerifiedRequired": False,
                "resourcePermissionRequired": True,
            }


def test_log_collection_mcp_exposes_index_groups_and_mixed_access_types():
    index_set_paths = _load_paths(_LOG_COLLECTION_INDEX_SET_MCP_FILE)
    assert set(index_set_paths) == {"/mcp/list_log_index_set_groups/"}
    method_data = index_set_paths["/mcp/list_log_index_set_groups/"]["get"]
    assert method_data["operationId"] == "list_log_index_set_groups"
    assert method_data["tags"] == ["log_collection_mcp"]
    assert method_data["x-bk-apigateway-resource"]["backend"]["path"] == (
        "/api/v4/log_collection/list_index_set_groups/"
    )
    bk_biz_id_parameter = next(parameter for parameter in method_data["parameters"] if parameter["name"] == "bk_biz_id")
    assert "minimum" not in bk_biz_id_parameter["schema"]

    special_paths = _load_paths(_LOG_COLLECTION_SPECIAL_CREATE_MCP_FILE)
    assert set(special_paths) == {
        "/mcp/create_custom_report/",
        "/mcp/create_third_party_es/",
        "/mcp/create_bkdata_index_set/",
    }
    assert _operation_ids(special_paths) == {
        "create_custom_report",
        "create_third_party_es",
        "create_bkdata_index_set",
    }
    for path_data in special_paths.values():
        method_data = path_data["post"]
        schema = method_data["requestBody"]["content"]["application/json"]["schema"]
        parent_ids_schema = schema["properties"]["parent_index_set_ids"]
        assert parent_ids_schema["type"] == "array"
        assert parent_ids_schema["items"]["minimum"] == 1
        assert "minimum" not in schema["properties"]["bk_biz_id"]
        assert schema["properties"]["confirm"]["enum"] == [True]
        assert method_data["tags"] == ["log_collection_mcp"]
    third_party_index_schema = special_paths["/mcp/create_third_party_es/"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]["properties"]["indexes"]["items"]["properties"]
    assert third_party_index_schema["result_table_id"]["maxLength"] == 255
    assert "minimum" not in third_party_index_schema["bk_biz_id"]

    special_update_paths = _load_paths(_LOG_COLLECTION_SPECIAL_UPDATE_MCP_FILE)
    assert set(special_update_paths) == {
        "/mcp/update_custom_report/",
        "/mcp/update_third_party_es/",
        "/mcp/update_bkdata_index_set/",
    }
    assert _operation_ids(special_update_paths) == {
        "update_custom_report",
        "update_third_party_es",
        "update_bkdata_index_set",
    }
    for path_data in special_update_paths.values():
        method_data = path_data["post"]
        schema = method_data["requestBody"]["content"]["application/json"]["schema"]
        parent_ids_schema = schema["properties"]["parent_index_set_ids"]
        assert parent_ids_schema["type"] == "array"
        assert parent_ids_schema["items"]["minimum"] == 1
        assert "minimum" not in schema["properties"]["bk_biz_id"]
        assert schema["properties"]["confirm"]["enum"] == [True]
        assert method_data["tags"] == ["log_collection_mcp"]
    third_party_update_index_schema = special_update_paths["/mcp/update_third_party_es/"]["post"]["requestBody"][
        "content"
    ]["application/json"]["schema"]["properties"]["indexes"]["items"]["properties"]
    assert third_party_update_index_schema["result_table_id"]["maxLength"] == 255
    assert "minimum" not in third_party_update_index_schema["bk_biz_id"]
    required_full_update_fields = {
        "time_field",
        "time_field_type",
        "time_field_unit",
        "category_id",
        "is_trace_log",
        "target_fields",
        "sort_fields",
    }
    for path in ("/mcp/update_third_party_es/", "/mcp/update_bkdata_index_set/"):
        schema = special_update_paths[path]["post"]["requestBody"]["content"]["application/json"]["schema"]
        assert required_full_update_fields.issubset(schema["required"])
    bkdata_update_schema = special_update_paths["/mcp/update_bkdata_index_set/"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    assert bkdata_update_schema["properties"]["indexes"]["minItems"] == 1
    assert bkdata_update_schema["properties"]["indexes"]["items"]["properties"]["result_table_id"]["maxLength"] == 255
    assert "time_field" in bkdata_update_schema["required"]


def test_log_collection_create_and_update_support_parent_index_set_ids():
    create_schema = _load_paths(_RESOURCES_DIR / "internal/user/log_collection_create_mcp.yaml")[
        "/mcp/fast_create_log_collector/"
    ]["post"]["requestBody"]["content"]["application/json"]["schema"]
    update_schema = _load_paths(_RESOURCES_DIR / "internal/user/log_collection_update_mcp.yaml")[
        "/mcp/fast_update_log_collector/"
    ]["post"]["requestBody"]["content"]["application/json"]["schema"]
    for schema in (create_schema, update_schema):
        parent_ids_schema = schema["properties"]["parent_index_set_ids"]
        assert parent_ids_schema["type"] == "array"
        assert parent_ids_schema["items"]["minimum"] == 1


def test_log_collection_status_mcp_contract():
    """采集状态 MCP 仅开放单采集项查询，并保持只读后端契约。"""
    status_mcp_file = _RESOURCES_DIR / "internal/user/log_collection_status_mcp.yaml"
    paths = _load_paths(status_mcp_file)

    assert set(paths) == {"/mcp/get_log_collector_status/"}
    method_data = paths["/mcp/get_log_collector_status/"]["post"]
    assert method_data["operationId"] == "get_log_collector_status"
    assert method_data["tags"] == ["log_collection_mcp"]
    schema = method_data["requestBody"]["content"]["application/json"]["schema"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["collector_config_id"]["minimum"] == 1
    task_ids_schema = schema["properties"]["task_ids"]
    assert task_ids_schema["minItems"] == 1
    assert task_ids_schema["maxItems"] == 100
    assert task_ids_schema["items"]["oneOf"] == [
        {"type": "string", "maxLength": 20, "pattern": "^[1-9][0-9]{0,19}$"},
        {"type": "integer", "minimum": 1, "maximum": 99999999999999999999},
    ]
    resource = method_data["x-bk-apigateway-resource"]
    assert resource["backend"] == {
        "name": "default",
        "method": "post",
        "path": "/api/v4/log_collection_status/get_status/",
        "matchSubpath": False,
        "timeout": 30,
    }
    assert {k: v for k, v in resource["authConfig"].items() if k != "oauth2PersonalClientEnabled"} == {
        "userVerifiedRequired": True,
        "appVerifiedRequired": False,
        "resourcePermissionRequired": True,
    }


def test_promql_query_config_apigw_contract():
    """query_config 与 PromQL 互转接口必须保持外部应用态注册，并提供对应中文文档。"""
    paths = _load_paths(_ALARM_STRATEGY_FILE)
    expected = {
        "/app/alarm_strategy/query_config_to_promql/": {
            "operation_id": "query_config_to_promql",
            "backend": "/api/v4/alarm_strategy_v3/query_config_to_promql/",
        },
        "/app/alarm_strategy/promql_to_query_config/": {
            "operation_id": "promql_to_query_config",
            "backend": "/api/v4/alarm_strategy_v3/promql_to_query_config/",
        },
    }

    for path, expect in expected.items():
        method_data = paths[path]["post"]
        gateway_resource = method_data["x-bk-apigateway-resource"]
        assert method_data["operationId"] == expect["operation_id"]
        assert gateway_resource["isPublic"] is True
        assert gateway_resource["backend"]["method"] == "post"
        assert gateway_resource["backend"]["path"] == expect["backend"]
        assert (_DOCS_DIR / f"{method_data['operationId']}.md").is_file()


def test_search_alert_events_apigw_contract():
    """旧告警关联异常事件查询必须按原语义迁移到公开应用态网关。"""
    method_data = _load_paths(_ALERT_FILE)["/app/alert/search_alert_events/"]["post"]
    gateway_resource = method_data["x-bk-apigateway-resource"]

    assert method_data["operationId"] == "search_alert_events"
    assert gateway_resource["isPublic"] is True
    assert gateway_resource["backend"] == {
        "name": "default",
        "method": "post",
        "path": "/api/v4/alert/search_alert_events/",
        "matchSubpath": False,
    }
    assert {k: v for k, v in gateway_resource["authConfig"].items() if k != "oauth2PersonalClientEnabled"} == {
        "appVerifiedRequired": True,
        "userVerifiedRequired": False,
        "resourcePermissionRequired": True,
    }
    assert (_DOCS_DIR / "search_alert_events.md").is_file()


def test_log_collection_create_mcp_contract():
    """采集创建 MCP 的可选存储参数应保留底层默认值与写操作权限约束。"""
    create_mcp_file = _RESOURCES_DIR / "internal/user/log_collection_create_mcp.yaml"
    paths = _load_paths(create_mcp_file)

    assert set(paths) == {"/mcp/fast_create_log_collector/"}
    method_data = paths["/mcp/fast_create_log_collector/"]["post"]
    assert method_data["operationId"] == "fast_create_log_collector"
    assert method_data["tags"] == ["log_collection_mcp"]
    schema = method_data["requestBody"]["content"]["application/json"]["schema"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["environment"]["enum"] == ["linux", "windows", "container"]
    assert schema["properties"]["confirm"]["enum"] == [True]
    for name, minimum in {"storage_cluster_id": 1, "retention": 1, "es_shards": 1, "storage_replies": 0}.items():
        field_schema = schema["properties"][name]
        assert field_schema["type"] == "integer"
        assert field_schema["minimum"] == minimum
        assert name not in schema["required"]
        assert "default" not in field_schema
    assert "data_link_id" not in schema["properties"]
    assert "bk_username" not in schema["properties"]
    assert schema["properties"]["target_nodes"]["items"]["additionalProperties"] is False
    assert schema["properties"]["params"]["additionalProperties"] is False
    assert schema["properties"]["configs"]["items"]["additionalProperties"] is False
    assert schema["properties"]["configs"]["items"]["properties"]["params"]["additionalProperties"] is False
    resource = method_data["x-bk-apigateway-resource"]
    assert resource["backend"] == {
        "name": "default",
        "method": "post",
        "path": "/api/v4/log_collection_create/fast_create/",
        "matchSubpath": False,
        "timeout": 30,
    }
    assert {k: v for k, v in resource["authConfig"].items() if k != "oauth2PersonalClientEnabled"} == {
        "userVerifiedRequired": True,
        "appVerifiedRequired": False,
        "resourcePermissionRequired": True,
    }


def test_negative_space_id_related_info_apigw_contract():
    """负数空间换正数业务必须保持内部应用态注册，并转到已有内核接口。"""
    method_data = _load_paths(_METADATA_FILE)["/app/metadata/get_negative_space_id_related_info/"]["get"]
    gateway_resource = method_data["x-bk-apigateway-resource"]

    assert method_data["operationId"] == "metadata_get_negative_space_id_related_info"
    assert gateway_resource["isPublic"] is False
    assert gateway_resource["backend"]["method"] == "get"
    assert gateway_resource["backend"]["path"] == "/api/v3/meta/get_negative_space_id_related_info/"
    assert (_DOCS_DIR / f"{method_data['operationId']}.md").is_file()


def test_result_table_storage_status_apigw_contract():
    """结果表存储状态接口必须保持内部应用态注册，并提供对应中文文档。"""
    method_data = _load_paths(_METADATA_FILE)["/app/metadata/get_result_table_storage_status/"]["get"]
    gateway_resource = method_data["x-bk-apigateway-resource"]

    assert method_data["operationId"] == "metadata_get_result_table_storage_status"
    assert gateway_resource["isPublic"] is False
    assert gateway_resource["backend"]["method"] == "get"
    assert gateway_resource["backend"]["path"] == "/api/v3/meta/get_result_table_storage_status/"
    assert (_DOCS_DIR / f"{method_data['operationId']}.md").is_file()


def test_log_collection_update_mcp_contract():
    """采集更新 MCP 只提供 Fast Update，并使用写请求后端。"""
    update_mcp_file = _RESOURCES_DIR / "internal/user/log_collection_update_mcp.yaml"
    paths = _load_paths(update_mcp_file)

    assert set(paths) == {"/mcp/fast_update_log_collector/"}
    method_data = paths["/mcp/fast_update_log_collector/"]["post"]
    assert method_data["operationId"] == "fast_update_log_collector"
    assert method_data["tags"] == ["log_collection_mcp"]
    schema = method_data["requestBody"]["content"]["application/json"]["schema"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["collector_config_id"]["minimum"] == 1
    assert "environment" not in schema["properties"]
    assert "etl_config" not in schema["properties"]
    assert schema["properties"]["target_nodes"]["items"]["additionalProperties"] is False
    assert schema["properties"]["params"]["additionalProperties"] is False
    assert schema["properties"]["configs"]["items"]["additionalProperties"] is False
    assert schema["properties"]["configs"]["items"]["properties"]["params"]["additionalProperties"] is False
    assert schema["properties"]["extra_labels"]["items"]["additionalProperties"] is False
    resource = method_data["x-bk-apigateway-resource"]
    assert resource["backend"] == {
        "name": "default",
        "method": "post",
        "path": "/api/v4/log_collection_update/fast_update/",
        "matchSubpath": False,
        "timeout": 30,
    }
    assert {k: v for k, v in resource["authConfig"].items() if k != "oauth2PersonalClientEnabled"} == {
        "userVerifiedRequired": True,
        "appVerifiedRequired": False,
        "resourcePermissionRequired": True,
    }


def test_apm_platform_integration_apigw_contract() -> None:
    """平台对接依赖的服务列表与指标计算接口必须使用约定的网关配置。"""
    internal_paths = _load_paths(_INTERNAL_APM_FILE)
    external_paths = _load_paths(_EXTERNAL_APM_FILE)
    expected_resources: dict[str, tuple[str, str]] = {
        "/app/apm/service/service_list/": ("apm_service_list", "/api/v4/service_web/service_list/"),
        "/app/apm/calculate_by_range/": ("calculate_by_range", "/api/v4/apm_metric_web/calculate_by_range/"),
    }

    for path, (operation_id, backend_path) in expected_resources.items():
        assert path not in internal_paths

        method_data = external_paths[path]["post"]
        gateway_resource = method_data["x-bk-apigateway-resource"]
        assert method_data["operationId"] == operation_id
        assert gateway_resource["isPublic"] is True
        assert gateway_resource["backend"] == {
            "name": "default",
            "method": "post",
            "path": backend_path,
            "matchSubpath": False,
        }
        assert (_DOCS_DIR / f"{operation_id}.md").is_file()


def test_apm_return_code_configuration_apigw_contract(tmp_path) -> None:
    """返回码配置经合并后仍使用受授权的应用态路由，并指向已注册的 Resource。"""
    import shutil

    backend_root: Path = _RESOURCES_DIR.parents[2]
    service_tree: ast.Module = ast.parse((backend_root / "packages/apm_web/service/views.py").read_text())
    routes: dict[str, tuple[str, str]] = {
        ast.literal_eval(node.args[2]): (ast.literal_eval(node.args[0]), node.args[1].id)
        for node in ast.walk(service_tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "ResourceRoute"
        and len(node.args) >= 3
    }
    expected_resources: dict[str, str] = {
        "list_code_redefined_rule": "ListCodeRedefinedRuleResource",
        "set_code_redefined_rule": "SetCodeRedefinedRuleResource",
        "get_code_remarks": "GetCodeRemarksResource",
        "set_code_remark": "SetCodeRemarkResource",
    }
    shutil.copytree(_RESOURCES_DIR, tmp_path / "resources")
    merge_resources_func(tmp_path / "resources")
    merged_paths: dict = _load_paths(tmp_path / "resources.yaml")

    for endpoint, resource_class in expected_resources.items():
        path: str = f"/app/apm/service/{endpoint}/"
        assert routes[endpoint] == ("POST", resource_class)
        assert path not in _load_paths(_EXTERNAL_APM_FILE)
        operation: dict = merged_paths[path]["post"]
        assert operation["operationId"] == f"apm_{endpoint}"
        assert operation["tags"] == ["apm"]
        resource: dict = operation["x-bk-apigateway-resource"]
        assert resource["isPublic"] is False
        assert resource["matchSubpath"] is False
        assert resource["backend"] == {
            "name": "default",
            "method": "post",
            "path": f"/api/v4/service_web/{endpoint}/",
            "matchSubpath": False,
        }
        assert resource["authConfig"] == {
            "appVerifiedRequired": True,
            "userVerifiedRequired": False,
            "resourcePermissionRequired": True,
        }
        assert (_DOCS_DIR / f"apm_{endpoint}.md").is_file()


def test_llm_observability_apigw_contract() -> None:
    """旧 APM Trace API 保持不变，新增 LLM API 转发到 V4 Resource。"""
    paths = _load_paths(_INTERNAL_APM_FILE)
    expected_legacy_resources = {
        "/app/apm/list_spans/": {
            "post": {
                "operationId": "list_spans",
                "description": "查询 span",
                "x-bk-apigateway-resource": {
                    "isPublic": False,
                    "allowApplyPermission": True,
                    "matchSubpath": False,
                    "backend": {
                        "name": "default",
                        "method": "post",
                        "path": "/api/v4/trace_query_web/list_spans/",
                        "matchSubpath": False,
                    },
                    "authConfig": {
                        "appVerifiedRequired": True,
                        "userVerifiedRequired": False,
                        "resourcePermissionRequired": True,
                    },
                    "descriptionEn": "query span list",
                },
            }
        },
        "/app/apm/list_traces/": {
            "post": {
                "operationId": "list_traces",
                "description": "查询 span",
                "x-bk-apigateway-resource": {
                    "isPublic": False,
                    "allowApplyPermission": True,
                    "matchSubpath": False,
                    "backend": {
                        "name": "default",
                        "method": "post",
                        "path": "/api/v4/trace_query_web/list_traces/",
                        "matchSubpath": False,
                    },
                    "authConfig": {
                        "appVerifiedRequired": True,
                        "userVerifiedRequired": False,
                        "resourcePermissionRequired": True,
                    },
                    "descriptionEn": "query span list",
                },
            }
        },
    }
    for path, expected_resource in expected_legacy_resources.items():
        assert paths[path] == expected_resource

    expected_resources: dict[str, tuple[str, str]] = {
        "/app/apm/list_llm_spans/": ("list_llm_spans", "/api/v4/apm_llm_web/list_spans/"),
        "/app/apm/list_llm_flows/": ("list_llm_flows", "/api/v4/apm_llm_web/list_flows/"),
        "/app/apm/list_llm_session_messages/": (
            "list_llm_session_messages",
            "/api/v4/apm_llm_web/list_session_messages/",
        ),
        "/app/apm/llm_token_statistics/": (
            "llm_token_statistics",
            "/api/v4/apm_llm_web/token_statistics/",
        ),
        "/app/apm/list_llm_traces/": ("list_llm_traces", "/api/v4/apm_llm_web/list_traces/"),
        "/app/apm/llm_time_series/": ("llm_time_series", "/api/v4/apm_llm_web/time_series/"),
        "/app/apm/llm_calculate_by_range/": (
            "llm_calculate_by_range",
            "/api/v4/apm_llm_web/calculate_by_range/",
        ),
    }

    for path, (operation_id, backend_path) in expected_resources.items():
        method_data = paths[path]["post"]
        gateway_resource = method_data["x-bk-apigateway-resource"]
        assert method_data["operationId"] == operation_id
        assert gateway_resource["backend"] == {
            "name": "default",
            "method": "post",
            "path": backend_path,
            "matchSubpath": False,
        }
        assert (_DOCS_DIR / f"{operation_id}.md").is_file()


def test_session_message_examples_follow_the_same_turn():
    doc = (_DOCS_DIR / "list_llm_session_messages.md").read_text()

    blocks = [json.loads(block.split("\n```", 1)[0]) for block in doc.split("```json\n")[1:]]
    session_request, process_request, session_response, process_response = blocks
    assert session_request["mode"] == "session"
    assert process_request["mode"] == "process"
    session, process = session_response["data"], process_response["data"]
    assert set(session) == {"messages", "links"}
    assert session["links"] == [
        {"message_id": message["message_id"], "trace_id": process_request["trace_id"]}
        for message in session["messages"]
    ]
    assert set(process) == {"messages"}
    call, result = process["messages"]
    assert call["tool_calls"][0]["id"] == result["tool_call_id"]
    assert json.loads(call["tool_calls"][0]["function"]["arguments"])
    assert result["content"]


def test_repository_resources_have_unique_operation_ids():
    """仓库内现有 apigw 资源定义必须无重复 operationId（回归基线）。"""
    public_dirs = ["internal", "external"]
    verify_dirs = ["app", "user"]
    merged: dict[str, dict] = {}
    for public_dir in public_dirs:
        for verify_dir in verify_dirs:
            for file in _RESOURCES_DIR.glob(f"{public_dir}/{verify_dir}/*.yaml"):
                for path, path_data in _load_paths(file).items():
                    # 带上来源文件，避免同一路径被 dict.update 覆盖后漏检 operationId 冲突。
                    merged[f"{file.relative_to(_RESOURCES_DIR)}::{path}"] = path_data
    check_unique_operation_ids(merged)


def test_log_collection_etl_preview_mcp_contract():
    """清洗预览 MCP 仅暴露无确认参数的只读预览 Tool。"""
    etl_preview_mcp_file = _RESOURCES_DIR / "internal/user/log_collection_etl_preview_mcp.yaml"
    paths = _load_paths(etl_preview_mcp_file)

    assert set(paths) == {"/mcp/preview_log_etl/"}
    method_data = paths["/mcp/preview_log_etl/"]["post"]
    assert method_data["operationId"] == "preview_log_etl"
    assert method_data["tags"] == ["log_collection_mcp"]
    schema = method_data["requestBody"]["content"]["application/json"]["schema"]
    assert schema["properties"]["etl_config"]["enum"] == [
        "bk_log_text",
        "bk_log_json",
        "bk_log_regexp",
        "bk_log_delimiter",
    ]
    assert schema["properties"]["data"]["maxLength"] == 10_000
    assert schema["properties"]["etl_params"]["additionalProperties"] is False
    assert "confirm" not in schema["properties"]

    gateway_resource = method_data["x-bk-apigateway-resource"]
    assert gateway_resource["backend"] == {
        "name": "default",
        "method": "post",
        "path": "/api/v4/log_collection_etl_preview/preview/",
        "matchSubpath": False,
        "timeout": 30,
    }
    assert {k: v for k, v in gateway_resource["authConfig"].items() if k != "oauth2PersonalClientEnabled"} == {
        "userVerifiedRequired": True,
        "appVerifiedRequired": False,
        "resourcePermissionRequired": True,
    }


@pytest.mark.parametrize(
    ("operation", "resource_class"),
    [
        ("find_relations", "QueryMultiResourceRelationResource"),
        ("find_relations_range", "QueryMultiResourceRelationRangeResource"),
    ],
)
def test_relation_gateway_backend_matches_registered_resource(operation, resource_class):
    """Compare independent gateway and server route declarations without loading services."""
    backend_root = _RESOURCES_DIR.parents[2]
    view = ast.parse((backend_root / "kernel_api/views/v4/relation.py").read_text())
    routes = {}
    for node in ast.walk(view):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != "ResourceRoute":
            continue
        endpoint = next(keyword.value for keyword in node.keywords if keyword.arg == "endpoint")
        routes[node.args[1].id] = (ast.literal_eval(node.args[0]), ast.literal_eval(endpoint))
    method, endpoint = routes[resource_class]
    operation_data = _load_paths(_RESOURCES_DIR / "internal/user/relation_mcp.yaml")[f"/mcp/{operation}/"]["post"]
    backend = operation_data["x-bk-apigateway-resource"]["backend"]
    assert backend["method"].upper() == method
    assert backend["path"] == f"/api/v4/relation/{endpoint}/"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))


def _extract_dict_constant(tree: ast.Module, name: str) -> dict:
    merged: dict = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            merged.update(ast.literal_eval(node.value))
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            func = node.value.func
            if (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == name
                and func.attr == "update"
                and node.value.args
            ):
                merged.update(ast.literal_eval(node.value.args[0]))
    return merged


def test_personal_tokens_are_opted_in_and_survive_merge(tmp_path):
    """Keep personal authentication user-scoped and require explicit review of export and configuration opt-ins."""
    import shutil

    registry_path = _SCRIPT.parents[3] / "kernel_api/unified_mcp/registry.py"
    tree = ast.parse(registry_path.read_text())
    capabilities = _extract_dict_constant(tree, "CAPABILITIES")
    aliases = _extract_dict_constant(tree, "PUBLIC_TOOL_NAMES")
    shutil.copytree(_RESOURCES_DIR, tmp_path / "resources")
    merge_resources_func(tmp_path / "resources")
    merged = yaml.safe_load((tmp_path / "resources.yaml").read_text())["paths"]
    personal_token_config = {
        "create_dashboard",
        "update_dashboard",
        "create_alarm_strategy",
        "update_alarm_strategy",
        "update_alarm_action_config",
        "save_alarm_assign_group",
        "delete_alarm_assign_group",
        "create_alarm_shield",
        "update_alarm_shield",
        "disable_alarm_shield",
        "create_alarm_notice_group",
        "update_alarm_notice_group",
        "fast_create_log_collector",
        "fast_update_log_collector",
        "update_log_collector_clean_config",
        "update_log_collector_storage",
        "create_custom_report",
        "update_custom_report",
        "create_bkdata_index_set",
        "update_bkdata_index_set",
        "create_third_party_es",
        "update_third_party_es",
        "create_metric_collector",
        "update_metric_collector",
        "toggle_metric_collector",
        "retry_metric_collector",
        "clone_metric_collector",
        "delete_metric_collector",
        "add_uptime_check_task",
        "update_uptime_check_task",
        "apply_uptime_check_task",
        "toggle_uptime_check_task",
        "clone_uptime_check_task",
        "remove_uptime_check_task",
        "create_recording_rule",
        "update_recording_rule",
        "delete_recording_rule",
        "apply_recording_rule",
        "create_active_profiling_plan",
        "update_active_profiling_plan",
        "switch_active_profiling_plan",
        "delete_active_profiling_plan",
    }
    personal_token_exports = {"export_profile_pprof"}
    external_user_personal_token_ops = {
        "user_as_code_import_config": "as_code",
        "user_as_code_export_config": "as_code",
        "user_apm_start_active_profiling": "apm",
        "user_apm_query_active_profiling_result": "apm",
        "user_apm_export_active_profiling_result": "apm",
        "user_apm_get_active_profiling_config": "apm",
        "user_apm_create_active_profiling_plan": "apm",
        "user_apm_list_active_profiling_plans": "apm",
        "user_apm_update_active_profiling_plan": "apm",
        "user_apm_switch_active_profiling_plan": "apm",
        "user_apm_delete_active_profiling_plan": "apm",
        "user_apm_list_active_profiling_executions": "apm",
    }
    enabled = set()
    hidden_files = ("operation_mcp.yaml", "ops_mcp.yaml", "openclaw_recovering_mcp.yaml")
    hidden_paths = {
        path for filename in hidden_files for path in _load_paths(_RESOURCES_DIR / "internal/user" / filename)
    }
    for path, methods in merged.items():
        for operation in methods.values():
            resource = operation["x-bk-apigateway-resource"]
            config = resource["authConfig"]
            if path in hidden_paths:
                assert not config.get("oauth2PersonalClientEnabled")
                assert resource["isPublic"] is False
            if not config.get("oauth2PersonalClientEnabled"):
                if path.startswith("/mcp/"):
                    assert resource["isPublic"] is False
                continue
            assert resource["isPublic"] is True
            name = operation["operationId"]
            assert config["userVerifiedRequired"] is True
            assert config["appVerifiedRequired"] is False
            if name in external_user_personal_token_ops:
                module = external_user_personal_token_ops[name]
                assert path.startswith(f"/user/{module}/")
                assert operation["tags"] == [module]
                assert config["resourcePermissionRequired"] is True
                enabled.add(name)
                continue
            assert operation["tags"] == [merge_resources.PERSONAL_TOKEN_TAG]
            operation_capabilities = set(capabilities.get(aliases.get(name, name), ()))
            if name in personal_token_config:
                assert "mutation" in operation_capabilities
                assert path == f"/mcp/{name}/"
                assert list(methods) == ["post"]
                assert resource["backend"]["method"].lower() == "post"
                assert config["resourcePermissionRequired"] is True
                schema = operation["requestBody"]["content"]["application/json"]["schema"]
                assert {"confirm", "bk_biz_id"} <= set(schema["required"])
                assert schema["properties"]["confirm"]["type"] == "boolean"
                assert schema["properties"]["confirm"]["enum"] == [True]
            else:
                assert not {"mutation", "task"}.intersection(operation_capabilities)
            if name in personal_token_exports:
                assert "export" in operation_capabilities
                assert config["resourcePermissionRequired"] is True
                schema = operation["requestBody"]["content"]["application/json"]["schema"]
                assert "confirm" in schema["required"]
                assert schema["properties"]["confirm"]["enum"] == [True]
            else:
                assert "export" not in operation_capabilities
            enabled.add(name)
    assert {
        "search_logs",
        "get_trace_detail",
        "execute_range_query",
        "lookup_tool",
        "lookup_tool_schema",
        "lookup_permissions",
        "lookup_metadata",
        "whale_list_spaces",
        "whale_get_duty_brief",
        "whale_get_alert_evidence",
        "whale_list_sessions",
        "whale_get_session",
        "whale_ask",
        "whale_cancel_run",
        *personal_token_config,
        *personal_token_exports,
        *external_user_personal_token_ops,
    } <= enabled
    assert "execute_tool" not in enabled


def test_personal_token_resources_get_generated_docs(tmp_path):
    import shutil

    shutil.copytree(_RESOURCES_DIR, tmp_path / "resources")
    (tmp_path / "docs/zh").mkdir(parents=True)
    (tmp_path / "docs/zh/search_spaces.md").write_text("hand-written")
    merge_resources_func(tmp_path / "resources")
    merged = yaml.safe_load((tmp_path / "resources.yaml").read_text())["paths"]

    names = {
        operation["operationId"]
        for methods in merged.values()
        for operation in methods.values()
        if operation["tags"] == [merge_resources.PERSONAL_TOKEN_TAG]
    }
    assert {path.stem for path in (tmp_path / "docs/zh").glob("*.md")} == names
    assert (tmp_path / "docs/zh/search_spaces.md").read_text() == "hand-written"

    tree_doc = (tmp_path / "docs/zh/get_dashboard_tree_list.md").read_text()
    assert "`GET /mcp/get_dashboard_tree_list/`" in tree_doc
    assert "| bk_biz_id | number | 是 | Business ID 业务ID |" in tree_doc

    profile_doc = (tmp_path / "docs/zh/query_graph_profile.md").read_text()
    assert "| bk_biz_id | integer | 是 |" in profile_doc
    assert "| app_name | string | 条件必填 |" in profile_doc
    assert "| service_name | string | 条件必填 |" in profile_doc
    assert "| profile_id | string | 条件必填 |" in profile_doc
    assert "| global_query | boolean | 条件必填 |" in profile_doc
    assert (
        "参数组合约束（满足以下有且仅有一项）：\n"
        "- `global_query` = `false`；必填 `app_name`、`service_name`\n"
        "- `global_query` = `true`；必填 `global_query`、`profile_id`"
    ) in profile_doc

    extract_doc = (tmp_path / "docs/zh/list_log_extract_allowed_paths.md").read_text()
    assert "| target_node_type | string | 条件必填 |" in extract_doc
    assert "| ip_list[].bk_host_id | integer | 条件必填 |" in extract_doc
    assert (
        "`ip_list[]` 参数组合约束（至少满足以下一项）：\n"
        "- Host ID：必填 `ip_list[].bk_host_id`\n"
        "- IP and cloud area：必填 `ip_list[].ip`、`ip_list[].bk_cloud_id`"
    ) in extract_doc

    collector_doc = (tmp_path / "docs/zh/get_log_collector_status.md").read_text()
    assert "| task_ids | array[string / integer] | 否 |" in collector_doc
    assert "参数组合约束" not in collector_doc


def test_render_resource_doc_flattens_request_body():
    operation = {
        "description": "demo",
        "requestBody": {
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "required": ["filters"],
                        "oneOf": [{"required": ["a"]}, {"required": ["b"]}],
                        "properties": {
                            "filters": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "required": ["op"],
                                    "properties": {
                                        "op": {"type": "string", "enum": ["eq", "ne"], "description": "a|b"}
                                    },
                                },
                            },
                            "ids": {"type": "array", "items": {"oneOf": [{"type": "string"}, {"type": "integer"}]}},
                            "limit": {"type": "integer", "default": 10},
                            "a": {"type": "string"},
                            "b": {"type": "string"},
                        },
                    }
                }
            }
        },
    }

    doc = merge_resources.render_resource_doc("/mcp/demo/", "post", operation)

    assert "`POST /mcp/demo/`" in doc
    assert "| filters | array[object] | 是 |  |" in doc
    assert '| filters[].op | string | 是 | a\\|b 可选值：`"eq"`、`"ne"` |' in doc
    assert "| ids | array[string / integer] | 否 |  |" in doc
    assert "| limit | integer | 否 | 默认值：`10` |" in doc
    assert "| a | string | 条件必填 |  |" in doc
    assert "| b | string | 条件必填 |  |" in doc
    assert "参数组合约束（满足以下有且仅有一项）：\n- 必填 `a`\n- 必填 `b`" in doc


def test_shared_read_backends_move_only_mcp_resources(tmp_path):
    """Check the generated gateway deployment input; original app paths stay intact."""
    import shutil

    expected = {
        "get_alert_info": ("get", "/app/alert/detail/", "/api/v4/alert/alert/detail/"),
        "list_time_series_metrics": (
            "get",
            "/app/metadata/get_time_series_metrics/",
            "/api/v3/meta/get_time_series_metrics/",
        ),
        "search_spaces": ("get", "/app/metadata/list_spaces/", "/api/v3/meta/list_spaces/"),
        "get_dashboard_tree_list": (
            "get",
            "/app/dashboard/get_dashboard_directory_tree/",
            "/api/v4/grafana/get_directory_tree/",
        ),
        "get_dashboard_detail_by_uid": (
            "get",
            "/app/dashboard/get_dashboard_detail/",
            "/api/v4/grafana/get_dashboard_detail/",
        ),
        "get_dashboard_variable_value": (
            "post",
            "/app/data_query/get_variable_value/",
            "/api/v4/grafana/get_variable_value/",
        ),
        "list_apm_services": ("post", "/app/apm/service/service_list/", "/api/v4/service_web/service_list/"),
        "calculate_by_range": ("post", "/app/apm/calculate_by_range/", "/api/v4/apm_metric_web/calculate_by_range/"),
        "llm_search_traces": ("post", "/app/apm/list_llm_traces/", "/api/v4/apm_llm_web/list_traces/"),
        "llm_search_flows": ("post", "/app/apm/list_llm_flows/", "/api/v4/apm_llm_web/list_flows/"),
        "llm_search_spans": ("post", "/app/apm/list_llm_spans/", "/api/v4/apm_llm_web/list_spans/"),
        "llm_calculate_by_range": (
            "post",
            "/app/apm/llm_calculate_by_range/",
            "/api/v4/apm_llm_web/calculate_by_range/",
        ),
    }
    operation_ids = {
        "calculate_by_range": "apm_mcp_calculate_by_range",
        "llm_search_traces": "llm_mcp_search_traces",
        "llm_search_flows": "llm_mcp_search_flows",
        "llm_search_spans": "llm_mcp_search_spans",
        "llm_calculate_by_range": "llm_mcp_calculate_by_range",
    }
    shutil.copytree(_RESOURCES_DIR, tmp_path / "resources")
    merge_resources_func(tmp_path / "resources")
    paths = yaml.safe_load((tmp_path / "resources.yaml").read_text())["paths"]
    app_backends, mcp_backends = set(), {}
    for frontend, methods in paths.items():
        for operation in methods.values():
            resource = operation["x-bk-apigateway-resource"]
            backend = resource["backend"]
            pair = (backend["method"].lower(), backend["path"])
            if frontend.startswith("/app/"):
                app_backends.add(pair)
            elif frontend.startswith("/mcp/"):
                mcp_backends[frontend] = pair
    for name, (method, app_frontend, original) in expected.items():
        app = paths[app_frontend][method]["x-bk-apigateway-resource"]
        user_operation = paths["/mcp/" + name + "/"][method]
        user = user_operation["x-bk-apigateway-resource"]
        assert app["backend"]["path"] == original
        assert app["authConfig"]["appVerifiedRequired"] is True
        assert app["authConfig"]["userVerifiedRequired"] is False
        assert app["authConfig"]["resourcePermissionRequired"] is True
        backend_name = name if name == "calculate_by_range" else operation_ids.get(name, name)
        assert user["backend"]["path"] == "/api/v4/mcp/" + backend_name + "/"
        assert user["authConfig"]["userVerifiedRequired"] is True
        assert user["authConfig"]["oauth2PersonalClientEnabled"] is True
        assert user["authConfig"]["resourcePermissionRequired"] is True
        assert user["matchSubpath"] is False and user["backend"]["matchSubpath"] is False
        assert user_operation["operationId"] == operation_ids.get(name, name)
    # The two ops MCP overlaps are intentionally unchanged and remain user-only.
    assert app_backends & set(mcp_backends.values()) == {
        ("get", "/api/v3/meta/query_data_link_metadata/"),
        ("get", "/api/v3/meta/get_data_link_metadata/"),
    }
    for name in ("query_datalink_metadata", "get_data_link_metadata"):
        auth = paths["/mcp/" + name + "/"]["get"]["x-bk-apigateway-resource"]["authConfig"]
        assert auth["userVerifiedRequired"] is True
        assert not auth.get("oauth2PersonalClientEnabled", False)


def test_user_as_code_api_contract(tmp_path):
    """AsCode 用户态接口与原应用态接口保持参数兼容，但网关路径与后端路径完全隔离。"""
    import shutil

    shutil.copytree(_RESOURCES_DIR, tmp_path / "resources")
    merge_resources_func(tmp_path / "resources")
    merged = yaml.safe_load((tmp_path / "resources.yaml").read_text())["paths"]

    pairs = (
        ("import_config", "as_code_import_config", "user_as_code_import_config"),
        ("export_config", "as_code_export_config", "user_as_code_export_config"),
    )
    for action, app_op_id, user_op_id in pairs:
        app_op = merged[f"/app/as_code/{action}/"]["post"]
        user_op = merged[f"/user/as_code/{action}/"]["post"]
        app_res = app_op["x-bk-apigateway-resource"]
        user_res = user_op["x-bk-apigateway-resource"]

        assert app_op["operationId"] == app_op_id
        assert app_res["backend"]["path"] == f"/api/v4/as_code/{action}/"
        assert app_res["authConfig"] == {
            "appVerifiedRequired": True,
            "userVerifiedRequired": False,
            "resourcePermissionRequired": True,
        }

        assert user_op["operationId"] == user_op_id
        assert user_op["tags"] == ["as_code"]
        assert user_res["isPublic"] is True
        assert user_res["allowApplyPermission"] is True
        assert user_res["backend"]["method"] == "post"
        assert user_res["backend"]["path"] == f"/api/v4/user_as_code/{action}/"
        assert user_res["backend"]["path"] != app_res["backend"]["path"]
        assert user_res["authConfig"] == {
            "appVerifiedRequired": False,
            "userVerifiedRequired": True,
            "resourcePermissionRequired": True,
            "oauth2PersonalClientEnabled": True,
        }

        app_schema = app_op["requestBody"]["content"]["application/json"]["schema"]
        user_schema = user_op["requestBody"]["content"]["application/json"]["schema"]
        assert set(user_schema["properties"]) == set(app_schema["properties"])
        assert user_schema.get("required") == app_schema.get("required")
        assert user_schema.get("anyOf") == app_schema.get("anyOf")
        assert (_DOCS_DIR / f"{user_op_id}.md").exists()


def test_merge_resources_rejects_duplicate_paths_across_files(tmp_path):
    """不同 YAML 文件声明同一网关路径时必须在合并阶段 fail-fast，避免静默覆盖。"""
    (tmp_path / "resources/internal/user").mkdir(parents=True)
    doc_a = {
        "paths": {
            "/mcp/dup_test/": {
                "post": {
                    "operationId": "dup_test_a",
                    "description": "a",
                    "x-bk-apigateway-resource": {
                        "backend": {"name": "default", "method": "post", "path": "/api/v4/a/"},
                        "authConfig": {},
                    },
                }
            }
        }
    }
    doc_b = {
        "paths": {
            "/mcp/dup_test/": {
                "post": {
                    "operationId": "dup_test_b",
                    "description": "b",
                    "x-bk-apigateway-resource": {
                        "backend": {"name": "default", "method": "post", "path": "/api/v4/b/"},
                        "authConfig": {},
                    },
                }
            }
        }
    }
    (tmp_path / "resources/internal/user/a_mcp.yaml").write_text(yaml.safe_dump(doc_a), encoding="utf-8")
    (tmp_path / "resources/internal/user/b_mcp.yaml").write_text(yaml.safe_dump(doc_b), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate path '/mcp/dup_test/'"):
        merge_resources_func(tmp_path / "resources")


def test_merge_resources_rejects_intra_file_duplicate_yaml_keys(tmp_path):
    """单文件内重复路径键必须在 YAML 解析阶段直接报错，不能静默覆盖。"""
    for sub in ("internal/app", "internal/user", "external/app", "external/user"):
        (tmp_path / "resources" / sub).mkdir(parents=True, exist_ok=True)
    dup_yaml = (
        "paths:\n"
        "  /mcp/same_path/:\n"
        "    post:\n"
        "      operationId: first_op\n"
        "      x-bk-apigateway-resource:\n"
        "        backend:\n"
        "          name: default\n"
        "          method: post\n"
        "          path: /api/v4/a/\n"
        "        authConfig: {}\n"
        "  /mcp/same_path/:\n"
        "    post:\n"
        "      operationId: second_op\n"
        "      x-bk-apigateway-resource:\n"
        "        backend:\n"
        "          name: default\n"
        "          method: post\n"
        "          path: /api/v4/b/\n"
        "        authConfig: {}\n"
    )
    (tmp_path / "resources/internal/user/dup_file.yaml").write_text(dup_yaml, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate YAML key"):
        merge_resources_func(tmp_path / "resources")


def test_ai_whale_mcp_apigw_contract(tmp_path):
    """监控小鲸 MCP Anywhere 7 个工具必须使用个人态鉴权并对齐独立后端路由。"""
    import shutil

    expected_ops = {
        "whale_list_spaces",
        "whale_get_duty_brief",
        "whale_get_alert_evidence",
        "whale_list_sessions",
        "whale_get_session",
        "whale_ask",
        "whale_cancel_run",
    }
    whale_paths = _load_paths(_RESOURCES_DIR / "internal/user/ai_whale_mcp.yaml")
    assert set(whale_paths) == {f"/mcp/{op}/" for op in expected_ops}
    assert _operation_ids(whale_paths) == expected_ops

    backend_root = _RESOURCES_DIR.parents[2]
    view_tree = ast.parse((backend_root / "kernel_api/views/v4/ai_whale_mcp.py").read_text())
    view_routes = {}
    for node in ast.walk(view_tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "ResourceRoute":
            endpoint = next(kw.value for kw in node.keywords if kw.arg == "endpoint")
            view_routes[ast.literal_eval(endpoint)] = ast.literal_eval(node.args[0])
    assert set(view_routes) == expected_ops

    shutil.copytree(_RESOURCES_DIR, tmp_path / "resources")
    merge_resources_func(tmp_path / "resources")
    merged = yaml.safe_load((tmp_path / "resources.yaml").read_text())["paths"]
    for op in expected_ops:
        operation = merged[f"/mcp/{op}/"]["post"]
        assert operation["operationId"] == op
        assert view_routes[op] == "POST"
        schema = operation["requestBody"]["content"]["application/json"]["schema"]
        assert schema["additionalProperties"] is False
        if op not in {"whale_list_spaces", "whale_cancel_run"}:
            # 开启类型转换的客户端会让同一 ID 同时匹配整数和字符串，oneOf 因此拒绝请求。
            # 字符串分支在前，避免长整数字符串先被转成有精度损失的数字。
            biz_id = schema["properties"]["bk_biz_id"]
            assert "oneOf" not in biz_id
            assert biz_id["anyOf"] == [
                {"type": "string", "pattern": "^-?[1-9][0-9]{0,18}$"},
                {"type": "integer"},
            ]
        if op == "whale_get_session":
            assert schema["oneOf"] == [
                {"required": ["request_id"]},
                {"required": ["session_code"]},
                {"required": ["web_url"]},
            ]
        resource = operation["x-bk-apigateway-resource"]
        assert resource["backend"] == {
            "name": "default",
            "method": "post",
            "path": f"/api/v4/ai_whale_mcp/{op}/",
            "matchSubpath": False,
            "timeout": 30,
        }
        assert resource["authConfig"] == {
            "userVerifiedRequired": True,
            "appVerifiedRequired": False,
            "resourcePermissionRequired": True,
            "oauth2PersonalClientEnabled": True,
        }
        assert (tmp_path / f"docs/zh/{op}.md").is_file()


def test_rum_mcp_apigw_contract(tmp_path):
    """RUM 只读查询 MCP 契约：路径、后端路由、用户态个人令牌鉴权及自动生成文档完整一致。"""
    import shutil

    shutil.copytree(_RESOURCES_DIR, tmp_path / "resources")
    merge_resources_func(tmp_path / "resources")
    merged = yaml.safe_load((tmp_path / "resources.yaml").read_text())["paths"]

    expected_tools = {
        "/mcp/list_rum_applications/": ("post", "list_rum_applications", "/api/v4/rum_mcp/list_applications/"),
        "/mcp/list_rum_fields/": ("get", "list_rum_fields", "/api/v4/rum_mcp/list_fields/"),
        "/mcp/search_rum_records/": ("post", "search_rum_records", "/api/v4/rum_mcp/search_records/"),
        "/mcp/get_rum_record_detail/": ("post", "get_rum_record_detail", "/api/v4/rum_mcp/get_record_detail/"),
        "/mcp/get_rum_timeline/": ("post", "get_rum_timeline", "/api/v4/rum_mcp/get_timeline/"),
        "/mcp/get_rum_time_series/": ("post", "get_rum_time_series", "/api/v4/rum_mcp/get_time_series/"),
        "/mcp/get_rum_statistics/": ("post", "get_rum_statistics", "/api/v4/rum_mcp/get_statistics/"),
        "/mcp/get_rum_fields_topk/": ("post", "get_rum_fields_topk", "/api/v4/rum_mcp/get_fields_topk/"),
    }

    for path, (method, operation_id, backend_path) in expected_tools.items():
        operation = merged[path][method]
        resource = operation["x-bk-apigateway-resource"]
        assert operation["operationId"] == operation_id
        assert resource["isPublic"] is True
        assert resource["allowApplyPermission"] is True
        assert resource["backend"]["method"] == method
        assert resource["backend"]["path"] == backend_path
        assert resource["authConfig"] == {
            "appVerifiedRequired": False,
            "userVerifiedRequired": True,
            "resourcePermissionRequired": True,
            "oauth2PersonalClientEnabled": True,
        }
        assert (tmp_path / "docs" / "zh" / f"{operation_id}.md").is_file()


def test_issue_followup_internal_apigw_contract(tmp_path):
    """告警跟进新增 3 个内部 /app/issue/* 路由在 merge_resources 后与 V4 ViewSet 声明完全一致。"""
    import shutil

    backend_root = _RESOURCES_DIR.parents[2]
    view_tree = ast.parse((backend_root / "kernel_api/views/v4/issue.py").read_text())
    view_routes: dict[str, str] = {}
    for node in ast.walk(view_tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "ResourceRoute":
            endpoint_kw = next((kw for kw in node.keywords if kw.arg == "endpoint"), None)
            if endpoint_kw is not None:
                view_routes[ast.literal_eval(endpoint_kw.value)] = ast.literal_eval(node.args[0])

    shutil.copytree(_RESOURCES_DIR, tmp_path / "resources")
    merge_resources_func(tmp_path / "resources")
    merged = yaml.safe_load((tmp_path / "resources.yaml").read_text())["paths"]

    expected = {
        "/app/issue/create_from_alert/": ("issue_create_from_alert", "create_from_alert"),
        "/app/issue/update_deadline/": ("issue_update_deadline", "update_deadline"),
        "/app/issue/evaluate_shield_coverage/": ("issue_evaluate_shield_coverage", "evaluate_shield_coverage"),
    }
    for path, (operation_id, endpoint) in expected.items():
        assert view_routes[endpoint] == "POST"
        operation = merged[path]["post"]
        resource = operation["x-bk-apigateway-resource"]
        assert operation["operationId"] == operation_id
        assert resource["isPublic"] is False
        assert resource["allowApplyPermission"] is True
        assert resource["backend"] == {
            "name": "default",
            "method": "post",
            "path": f"/api/v4/issue/{endpoint}/",
            "matchSubpath": False,
        }
        assert resource["authConfig"] == {
            "appVerifiedRequired": True,
            "userVerifiedRequired": False,
            "resourcePermissionRequired": True,
        }

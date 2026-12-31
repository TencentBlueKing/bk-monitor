"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from typing import Any

from django.db import transaction
from django.db.models import Q

from core.drf_resource.exceptions import CustomException
from kernel_api.rpc import KernelRPCRegistry
from kernel_api.rpc.functions.admin.common import (
    PAGE_LIST_TENANT_SCHEMA,
    REQUIRED_TENANT_SCHEMA,
    SAFETY_LEVEL_WRITE,
    _mask_sensitive_fields,
    build_response,
    filter_by_bk_tenant_id,
    get_bk_tenant_id,
    get_page_list_bk_tenant_id,
    normalize_include,
    normalize_int_list_filter,
    normalize_optional_bool,
    normalize_pagination,
    normalize_string_list_filter,
    paginate_queryset,
    require_bk_tenant_id,
    serialize_model,
    tenant_filter_kwargs,
)
from kernel_api.rpc.functions.admin.metric_doris import metric_pipeline
from metadata import models
from metadata.config import DATABASE_CONNECTION_NAME
from metadata.models.data_link.data_link_configs import ClusterConfig, COMPONENT_CLASS_MAP
from metadata.models.data_link.relation import SimpleDatabusRelationError, rebuild_simple_databus_relation
from metadata.models.data_link.vm_query_cluster import VmQueryClusterConfig

FUNC_COMPONENT_LIST = "admin.datalink.component_list"
FUNC_COMPONENT_DETAIL = "admin.datalink.component_detail"
FUNC_COMPONENT_CONFIG = "admin.datalink.component_config"
FUNC_CLUSTER_CONFIG_LIST = "admin.datalink.cluster_config_list"
FUNC_CLUSTER_CONFIG_DETAIL = "admin.datalink.cluster_config_detail"
FUNC_CLUSTER_CONFIG_COMPONENT_CONFIG = "admin.datalink.cluster_config_component_config"
FUNC_DATALINK_LIST = "admin.datalink.datalink_list"
FUNC_DATALINK_DETAIL = "admin.datalink.datalink_detail"
FUNC_DATALINK_COMPONENT_CONFIG = "admin.datalink.datalink_component_config"

DRLRB_COMMON_FIELDS = [
    "name",
    "namespace",
    "create_time",
    "last_modify_time",
    "status",
    "data_link_name",
    "bk_biz_id",
    "bk_tenant_id",
]

KIND_EXTRA_FIELDS = {
    "DataId": ["bk_data_id", "event_type_override"],
    "ResultTable": ["id", "table_id", "data_type", "bkbase_table_id"],
    "Flow": ["alias", "input_result_tables", "output_table_ids"],
    "ChannelBinding": ["bkbase_result_table_name", "channel_name"],
    "VmStorageBinding": ["vm_cluster_name", "bkbase_result_table_name", "table_id"],
    "ElasticSearchBinding": ["es_cluster_name", "table_id", "bkbase_result_table_name", "timezone"],
    "DorisBinding": ["id", "table_id", "bkbase_result_table_name", "doris_cluster_name", "physical_tables"],
    "SurrealDBBinding": ["table_id", "bkbase_result_table_name", "surrealdb_cluster_name"],
    "Databus": [
        "data_id_name",
        "bk_data_id",
        "source_kind",
        "source_name",
        "role",
        "sink_names",
        "consumer_group",
        "options",
    ],
    "ConditionalSink": [],
    "BasereportSink": ["vm_storage_binding_names", "result_table_ids"],
}

CLUSTER_CONFIG_FIELDS = [
    "name",
    "kind",
    "namespace",
    "bk_tenant_id",
    "origin_config",
    "create_time",
    "update_time",
]

VM_QUERY_CLUSTER_FIELDS = [
    "bk_tenant_id",
    "namespace",
    "name",
    "cluster_name",
    "cluster_domain",
    "num_replicas",
    "monitor_storage_clusters",
    "k8s_cluster",
    "k8s_namespace",
    "version",
    "status",
    "last_synced_at",
    "origin_config",
    "create_time",
    "last_modify_time",
]

DATALINK_FIELDS = [
    "data_link_name",
    "bk_tenant_id",
    "namespace",
    "data_link_strategy",
    "bk_data_id",
    "table_ids",
    "create_time",
    "last_modify_time",
]

ORDERING_FIELDS = {"name", "namespace", "create_time", "last_modify_time", "status", "bk_biz_id"}
CLUSTER_CONFIG_ORDERING_FIELDS = {"name", "namespace", "kind", "create_time", "update_time"}
DATALINK_ORDERING_FIELDS = {
    "data_link_name",
    "namespace",
    "data_link_strategy",
    "bk_data_id",
    "create_time",
    "last_modify_time",
}
INCLUDE_VALUES = {"component_config"}

DATALINK_DETAIL_KIND_ORDER = [
    "DataId",
    "ResultTable",
    "ChannelBinding",
    "Flow",
    "VmStorageBinding",
    "ElasticSearchBinding",
    "DorisBinding",
    "BasereportSink",
    "Databus",
    "ConditionalSink",
]

DRLRB_KINDS = set(COMPONENT_CLASS_MAP.keys())
CLUSTER_CONFIG_KINDS = set(ClusterConfig.KIND_TO_NAMESPACES_MAP.keys())
VALID_KINDS_FOR_LIST = DRLRB_KINDS | CLUSTER_CONFIG_KINDS | {VmQueryClusterConfig.kind}
VALID_KINDS_FOR_COMPONENT_CONFIG = VALID_KINDS_FOR_LIST

KIND_FILTER_MAP: dict[str, list[str]] = {
    "DataId": ["bk_data_id"],
    "Databus": ["bk_data_id"],
    "ResultTable": ["data_type"],
    "VmStorageBinding": ["vm_cluster_name"],
    "ElasticSearchBinding": ["es_cluster_name"],
    "DorisBinding": ["doris_cluster_name"],
    "SurrealDBBinding": ["surrealdb_cluster_name"],
    "ConditionalSink": [],
}


def _get_component_model(kind: str):
    if kind not in COMPONENT_CLASS_MAP:
        raise CustomException(
            message=f"未知的组件类型 (kind={kind})，有效值: {', '.join(sorted(COMPONENT_CLASS_MAP.keys()))}"
        )
    return COMPONENT_CLASS_MAP[kind]


def _valid_kind_message(kinds: set[str]) -> str:
    return ", ".join(sorted(kinds))


def _get_component_config_instance(kind: str, bk_tenant_id: str, namespace: str, name: str):
    if kind == VmQueryClusterConfig.kind:
        try:
            return VmQueryClusterConfig.objects.get(bk_tenant_id=bk_tenant_id, namespace=namespace, name=name)
        except VmQueryClusterConfig.DoesNotExist as error:
            raise CustomException(message=f"未找到组件: kind={kind}, namespace={namespace}, name={name}") from error

    if kind in COMPONENT_CLASS_MAP:
        model_class = COMPONENT_CLASS_MAP[kind]
        try:
            return model_class.objects.get(bk_tenant_id=bk_tenant_id, namespace=namespace, name=name)
        except model_class.DoesNotExist as error:
            raise CustomException(message=f"未找到组件: kind={kind}, namespace={namespace}, name={name}") from error

    if kind in CLUSTER_CONFIG_KINDS:
        try:
            return ClusterConfig.objects.get(
                bk_tenant_id=bk_tenant_id,
                namespace=namespace,
                kind=kind,
                name=name,
            )
        except ClusterConfig.DoesNotExist as error:
            raise CustomException(
                message=f"未找到 ClusterConfig: kind={kind}, namespace={namespace}, name={name}"
            ) from error

    raise CustomException(
        message=f"未知的组件类型 (kind={kind})，有效值: {_valid_kind_message(VALID_KINDS_FOR_COMPONENT_CONFIG)}"
    )


def _serialize_component(instance, kind: str) -> dict[str, Any]:
    fields = DRLRB_COMMON_FIELDS + KIND_EXTRA_FIELDS.get(kind, [])
    item = serialize_model(instance, fields)
    item["created_at"] = item.pop("create_time", None)
    item["updated_at"] = item.pop("last_modify_time", None)
    item["kind"] = kind
    return item


def _serialize_vm_query_cluster(instance: VmQueryClusterConfig) -> dict[str, Any]:
    """序列化独立的 VM Query 镜像，不添加链路或业务归属字段。"""
    item = serialize_model(instance, VM_QUERY_CLUSTER_FIELDS)
    item["kind"] = instance.kind
    item["created_at"] = item.pop("create_time", None)
    item["updated_at"] = item.pop("last_modify_time", None)
    item["origin_config"] = _mask_sensitive_fields(item["origin_config"])
    return item


def _serialize_cluster_config(instance) -> dict[str, Any]:
    item = serialize_model(instance, CLUSTER_CONFIG_FIELDS)
    item["created_at"] = item.pop("create_time", None)
    item["updated_at"] = item.pop("update_time", None)
    return item


def _serialize_cluster_config_as_component(instance) -> dict[str, Any]:
    item = _serialize_cluster_config(instance)
    item["status"] = ""
    item["data_link_name"] = None
    item["bk_biz_id"] = 0
    return item


def _serialize_datalink_for_list(instance) -> dict[str, Any]:
    item = serialize_model(instance, DATALINK_FIELDS)
    table_ids = item.pop("table_ids", [])
    item["table_ids_count"] = len(table_ids) if isinstance(table_ids, list) else 0
    item["created_at"] = item.pop("create_time", None)
    item["updated_at"] = item.pop("last_modify_time", None)
    return item


def _serialize_datalink_for_detail(instance) -> dict[str, Any]:
    item = serialize_model(instance, DATALINK_FIELDS)
    item["created_at"] = item.pop("create_time", None)
    item["updated_at"] = item.pop("last_modify_time", None)
    return item


def _handle_component_config(params, operation_name, func_name):
    bk_tenant_id = get_bk_tenant_id(params)

    kind = str(params.get("kind", "")).strip()
    if not kind:
        raise CustomException(message="kind 为必填项")
    namespace = str(params.get("namespace", "")).strip()
    if not namespace:
        raise CustomException(message="namespace 为必填项")
    name = str(params.get("name", "")).strip()
    if not name:
        raise CustomException(message="name 为必填项")

    instance = _get_component_config_instance(kind, bk_tenant_id, namespace, name)

    try:
        component_config = instance.component_config
        component_config = _mask_sensitive_fields(component_config)
    except Exception:
        component_config = None

    return build_response(
        operation=operation_name,
        func_name=func_name,
        bk_tenant_id=bk_tenant_id,
        data={
            "component_config": component_config,
            "namespace": namespace,
            "kind": kind,
            "name": name,
        },
    )


def _fetch_component_config_for_item(instance, item, warnings_list):
    try:
        item["component_config"] = _mask_sensitive_fields(instance.component_config)
    except Exception:
        item["component_config"] = None
        warnings_list.append(
            {
                "code": "COMPONENT_CONFIG_UNAVAILABLE",
                "message": (
                    f"component_config 获取失败: namespace={instance.namespace}, "
                    f"kind={instance.kind}, name={instance.name}"
                ),
            }
        )


# =============================================================================
# RPC Handler: component_list
# =============================================================================
@KernelRPCRegistry.register(
    FUNC_COMPONENT_LIST,
    summary="Admin 查询 DataLink 组件列表",
    description="按 kind 查询 DataLink 组件、ClusterConfig 或 VmQueryCluster 镜像，支持条件过滤和分页。",
    params_schema={
        "bk_tenant_id": PAGE_LIST_TENANT_SCHEMA,
        "kind": "必填，组件类型: " + _valid_kind_message(VALID_KINDS_FOR_LIST),
        "namespace": "可选，命名空间精确匹配",
        "namespaces": "可选，命名空间数组，最多 100 项；与 namespace 合并去重",
        "search": "可选，按名称模糊匹配。ResultTable 和 DorisBinding 可精确匹配逻辑表 ID。Flow 还支持别名模糊匹配、输入结果表名称或 namespace/name 精确匹配、输出结果表 ID 精确匹配",
        "vmstorage": "可选，VmQueryCluster 的 monitor_storage_clusters 数组成员精确匹配",
        "status": "可选，状态精确匹配",
        "statuses": "可选，状态数组，最多 100 项；与 status 合并去重",
        "bk_data_id": "可选，数据源 ID (DataId/Databus 类型)",
        "bk_data_ids": "可选，数据源 ID 正整数数组，最多 100 项；与 bk_data_id 合并去重",
        "data_type": "可选，结果表类型 (ResultTable 类型)",
        "data_types": "可选，结果表类型数组，最多 100 项；与 data_type 合并去重",
        "vm_cluster_name": "可选，VM 集群名称 (VmStorageBinding 类型)",
        "vm_cluster_names": "可选，VM 集群名称数组，最多 100 项；与 vm_cluster_name 合并去重",
        "es_cluster_name": "可选，ES 集群名称 (ElasticSearchBinding 类型)",
        "es_cluster_names": "可选，ES 集群名称数组，最多 100 项；与 es_cluster_name 合并去重",
        "doris_cluster_name": "可选，Doris 集群名称 (DorisBinding 类型)",
        "doris_cluster_names": "可选，Doris 集群名称数组，最多 100 项；与 doris_cluster_name 合并去重",
        "surrealdb_cluster_name": "可选，SurrealDB 集群名称 (SurrealDBBinding 类型)",
        "surrealdb_cluster_names": "可选，SurrealDB 集群名称数组，最多 100 项；与 surrealdb_cluster_name 合并去重",
        "has_data_link": "可选，true=筛选已关联 DataLink 的组件，false=筛选未关联的组件",
        "page": "可选，默认 1",
        "page_size": "可选，默认 20，最大 100",
    },
    example_params={
        "bk_tenant_id": "system",
        "kind": "VmStorageBinding",
        "namespaces": ["default", "bkdata"],
        "vm_cluster_names": ["vm-primary", "vm-backup"],
        "page": 1,
        "page_size": 20,
    },
)
def list_components(params: dict[str, Any]) -> dict[str, Any]:
    bk_tenant_id = get_page_list_bk_tenant_id(params)
    page, page_size = normalize_pagination(params)

    kind = str(params.get("kind", "")).strip()
    if not kind:
        raise CustomException(message="kind 为必填项")
    if kind not in VALID_KINDS_FOR_LIST:
        raise CustomException(
            message=f"未知的组件类型 (kind={kind})，有效值: {_valid_kind_message(VALID_KINDS_FOR_LIST)}"
        )

    if kind == VmQueryClusterConfig.kind:
        queryset = filter_by_bk_tenant_id(VmQueryClusterConfig.objects.all(), bk_tenant_id)
        namespaces = normalize_string_list_filter(params, "namespace", "namespaces")
        if namespaces:
            queryset = queryset.filter(namespace__in=namespaces)
        if params.get("search"):
            queryset = queryset.filter(name__contains=str(params["search"]).strip())
        vmstorage = str(params.get("vmstorage") or "").strip()
        if vmstorage:
            queryset = queryset.filter(monitor_storage_clusters__contains=[vmstorage])
        statuses = normalize_string_list_filter(params, "status", "statuses")
        if statuses:
            queryset = queryset.filter(status__in=statuses)
        queryset = queryset.order_by("-create_time", "-pk")
        items_raw, total = paginate_queryset(queryset, page=page, page_size=page_size)
        items = [_serialize_vm_query_cluster(item) for item in items_raw]
    elif kind in CLUSTER_CONFIG_KINDS:
        queryset = ClusterConfig.objects.filter(kind=kind, **tenant_filter_kwargs(bk_tenant_id))

        namespaces = normalize_string_list_filter(params, "namespace", "namespaces")
        if namespaces:
            if "namespaces" not in params and len(namespaces) == 1:
                queryset = queryset.filter(namespace=namespaces[0])
            else:
                queryset = queryset.filter(namespace__in=namespaces)
        if params.get("search"):
            queryset = queryset.filter(name__contains=str(params["search"]).strip())

        queryset = queryset.order_by("-create_time")
        items_raw, total = paginate_queryset(queryset, page=page, page_size=page_size)
        items = [_serialize_cluster_config_as_component(item) for item in items_raw]
    else:
        model_class = _get_component_model(kind)
        queryset = filter_by_bk_tenant_id(model_class.objects.all(), bk_tenant_id)

        namespaces = normalize_string_list_filter(params, "namespace", "namespaces")
        if namespaces:
            queryset = queryset.filter(namespace__in=namespaces)
        if params.get("search"):
            search = str(params["search"]).strip()
            condition = Q(name__contains=search)
            if kind in ("ResultTable", "DorisBinding"):
                condition |= Q(table_id=search)
            if kind == "Flow":
                namespace, _, name = search.rpartition("/")
                source = {"name": name}
                if namespace:
                    source["namespace"] = namespace
                condition |= (
                    Q(alias__contains=search)
                    | Q(input_result_tables__contains=[source])
                    | Q(output_table_ids__contains=[search])
                )
            queryset = queryset.filter(condition)
        statuses = normalize_string_list_filter(params, "status", "statuses")
        if statuses:
            queryset = queryset.filter(status__in=statuses)

        has_data_link = normalize_optional_bool(params.get("has_data_link"), "has_data_link")
        if has_data_link is True:
            queryset = queryset.filter(data_link_name__isnull=False).exclude(data_link_name="")
        elif has_data_link is False:
            queryset = queryset.filter(Q(data_link_name="") | Q(data_link_name__isnull=True))

        for field_name in KIND_FILTER_MAP.get(kind, []):
            plural_field = f"{field_name}s"
            if field_name == "bk_data_id":
                values = normalize_int_list_filter(params, field_name, plural_field, positive=True)
            else:
                values = normalize_string_list_filter(params, field_name, plural_field)
            if values:
                queryset = queryset.filter(**{f"{field_name}__in": values})

        queryset = queryset.order_by("-create_time")
        items_raw, total = paginate_queryset(queryset, page=page, page_size=page_size)
        items = [_serialize_component(item, kind) for item in items_raw]

    return build_response(
        operation="datalink.component_list",
        func_name=FUNC_COMPONENT_LIST,
        bk_tenant_id=bk_tenant_id,
        data={"items": items, "page": page, "page_size": page_size, "total": total},
    )


# =============================================================================
# RPC Handler: component_detail
# =============================================================================
@KernelRPCRegistry.register(
    FUNC_COMPONENT_DETAIL,
    summary="Admin 查询 DataLink 组件详情",
    description="按 kind、namespace、name 查询 DataLink 组件、ClusterConfig 或 VmQueryCluster 镜像详情。",
    params_schema={
        "bk_tenant_id": "可选，租户 ID",
        "kind": "必填，组件类型: " + _valid_kind_message(VALID_KINDS_FOR_LIST),
        "namespace": "必填，命名空间",
        "name": "必填，组件名称",
        "include": "可选，展开范围: component_config",
    },
    example_params={
        "bk_tenant_id": "system",
        "kind": "VmStorageBinding",
        "namespace": "bkmonitor",
        "name": "test-component",
    },
)
def get_component_detail(params: dict[str, Any]) -> dict[str, Any]:
    bk_tenant_id = get_bk_tenant_id(params)
    includes = normalize_include(params.get("include"), INCLUDE_VALUES)
    warnings_list: list[dict[str, Any]] = []

    kind = str(params.get("kind", "")).strip()
    if not kind:
        raise CustomException(message="kind 为必填项")
    if kind not in VALID_KINDS_FOR_LIST:
        raise CustomException(
            message=f"未知的组件类型 (kind={kind})，有效值: {_valid_kind_message(VALID_KINDS_FOR_LIST)}"
        )
    namespace = str(params.get("namespace", "")).strip()
    if not namespace:
        raise CustomException(message="namespace 为必填项")
    name = str(params.get("name", "")).strip()
    if not name:
        raise CustomException(message="name 为必填项")

    if kind == VmQueryClusterConfig.kind:
        instance = _get_component_config_instance(kind, bk_tenant_id, namespace, name)
        item = _serialize_vm_query_cluster(instance)
    elif kind in CLUSTER_CONFIG_KINDS:
        try:
            instance = ClusterConfig.objects.get(bk_tenant_id=bk_tenant_id, kind=kind, namespace=namespace, name=name)
        except ClusterConfig.DoesNotExist as error:
            raise CustomException(
                message=f"未找到 ClusterConfig: kind={kind}, namespace={namespace}, name={name}"
            ) from error
        item = _serialize_cluster_config_as_component(instance)
    else:
        model_class = _get_component_model(kind)
        try:
            instance = model_class.objects.get(bk_tenant_id=bk_tenant_id, namespace=namespace, name=name)
        except model_class.DoesNotExist as error:
            raise CustomException(message=f"未找到组件: kind={kind}, namespace={namespace}, name={name}") from error

        item = _serialize_component(instance, kind)

    if "component_config" in includes:
        _fetch_component_config_for_item(instance, item, warnings_list)

    return build_response(
        operation="datalink.component_detail",
        func_name=FUNC_COMPONENT_DETAIL,
        bk_tenant_id=bk_tenant_id,
        data=item,
        warnings=warnings_list,
    )


# =============================================================================
# RPC Handler: component_config (lazy fetch)
# =============================================================================
@KernelRPCRegistry.register(
    FUNC_COMPONENT_CONFIG,
    summary="Admin 查询单个组件的 ComponentConfig",
    description="根据 kind、namespace、name 查询单个组件的远程配置。",
    params_schema={
        "bk_tenant_id": "可选，租户 ID",
        "kind": "必填，组件类型: " + _valid_kind_message(VALID_KINDS_FOR_COMPONENT_CONFIG),
        "namespace": "必填，命名空间",
        "name": "必填，组件名称",
    },
    example_params={
        "bk_tenant_id": "system",
        "kind": "VmStorage",
        "namespace": "bkmonitor",
        "name": "default-vm",
    },
)
def get_component_config(params: dict[str, Any]) -> dict[str, Any]:
    return _handle_component_config(params, "datalink.component_config", FUNC_COMPONENT_CONFIG)


# =============================================================================
# RPC Handler: cluster_config_list
# =============================================================================
@KernelRPCRegistry.register(
    FUNC_CLUSTER_CONFIG_LIST,
    summary="Admin 查询 ClusterConfig 列表",
    description="查询集群配置列表，支持按 kind、namespace、name 过滤和分页。",
    params_schema={
        "bk_tenant_id": PAGE_LIST_TENANT_SCHEMA,
        "kind": "可选，集群类型: KafkaChannel, VmStorage, ElasticSearch, Doris, SurrealDB",
        "kinds": "可选，集群类型数组，最多 100 项；与 kind 合并去重",
        "namespace": "可选，命名空间精确匹配",
        "namespaces": "可选，命名空间数组，最多 100 项；与 namespace 合并去重",
        "search": "可选，按 name 模糊匹配",
        "page": "可选，默认 1",
        "page_size": "可选，默认 20，最大 100",
    },
    example_params={
        "bk_tenant_id": "system",
        "kinds": ["ElasticSearch", "Doris"],
        "namespaces": ["default", "bkdata"],
        "page": 1,
        "page_size": 20,
    },
)
def list_cluster_configs(params: dict[str, Any]) -> dict[str, Any]:
    bk_tenant_id = get_page_list_bk_tenant_id(params)
    page, page_size = normalize_pagination(params)

    queryset = filter_by_bk_tenant_id(ClusterConfig.objects.all(), bk_tenant_id)

    kinds = normalize_string_list_filter(params, "kind", "kinds")
    if kinds:
        queryset = queryset.filter(kind__in=kinds)
    namespaces = normalize_string_list_filter(params, "namespace", "namespaces")
    if namespaces:
        queryset = queryset.filter(namespace__in=namespaces)
    if params.get("search") not in (None, ""):
        queryset = queryset.filter(name__contains=str(params["search"]).strip())

    queryset = queryset.order_by("-create_time")
    items_raw, total = paginate_queryset(queryset, page=page, page_size=page_size)
    items = [_serialize_cluster_config(item) for item in items_raw]

    return build_response(
        operation="datalink.cluster_config_list",
        func_name=FUNC_CLUSTER_CONFIG_LIST,
        bk_tenant_id=bk_tenant_id,
        data={"items": items, "page": page, "page_size": page_size, "total": total},
    )


# =============================================================================
# RPC Handler: cluster_config_detail
# =============================================================================
@KernelRPCRegistry.register(
    FUNC_CLUSTER_CONFIG_DETAIL,
    summary="Admin 查询 ClusterConfig 详情",
    description="按 kind、namespace、name 查询单个集群配置详情。",
    params_schema={
        "bk_tenant_id": "可选，租户 ID",
        "kind": "必填，集群类型: KafkaChannel, VmStorage, ElasticSearch, Doris",
        "namespace": "必填，命名空间",
        "name": "必填，集群名称",
        "include": "可选，展开范围: component_config",
    },
    example_params={
        "bk_tenant_id": "system",
        "kind": "ElasticSearch",
        "namespace": "bklog",
        "name": "es-cluster-1",
    },
)
def get_cluster_config_detail(params: dict[str, Any]) -> dict[str, Any]:
    bk_tenant_id = get_bk_tenant_id(params)
    includes = normalize_include(params.get("include"), INCLUDE_VALUES)
    warnings_list: list[dict[str, Any]] = []

    kind = str(params.get("kind", "")).strip()
    if not kind:
        raise CustomException(message="kind 为必填项")
    namespace = str(params.get("namespace", "")).strip()
    if not namespace:
        raise CustomException(message="namespace 为必填项")
    name = str(params.get("name", "")).strip()
    if not name:
        raise CustomException(message="name 为必填项")

    try:
        instance = ClusterConfig.objects.get(bk_tenant_id=bk_tenant_id, kind=kind, namespace=namespace, name=name)
    except ClusterConfig.DoesNotExist as error:
        raise CustomException(
            message=f"未找到 ClusterConfig: kind={kind}, namespace={namespace}, name={name}"
        ) from error

    item = _serialize_cluster_config(instance)

    if "component_config" in includes:
        try:
            item["component_config"] = _mask_sensitive_fields(instance.component_config)
        except Exception:
            item["component_config"] = None
            warnings_list.append(
                {
                    "code": "COMPONENT_CONFIG_UNAVAILABLE",
                    "message": (
                        f"component_config 获取失败: namespace={instance.namespace}, "
                        f"kind={instance.kind}, name={instance.name}"
                    ),
                }
            )

    return build_response(
        operation="datalink.cluster_config_detail",
        func_name=FUNC_CLUSTER_CONFIG_DETAIL,
        bk_tenant_id=bk_tenant_id,
        data=item,
        warnings=warnings_list,
    )


# =============================================================================
# RPC Handler: cluster_config_component_config (lazy fetch)
# =============================================================================
@KernelRPCRegistry.register(
    FUNC_CLUSTER_CONFIG_COMPONENT_CONFIG,
    summary="Admin 查询单个 ClusterConfig 的 ComponentConfig",
    description="按 kind、namespace、name 查询单个集群配置的远程配置。",
    params_schema={
        "bk_tenant_id": "可选，租户 ID",
        "kind": "必填，集群类型: KafkaChannel, VmStorage, ElasticSearch, Doris",
        "namespace": "必填，命名空间",
        "name": "必填，集群名称",
    },
    example_params={
        "bk_tenant_id": "system",
        "kind": "ElasticSearch",
        "namespace": "bklog",
        "name": "es-cluster-1",
    },
)
def get_cluster_config_component_config(params: dict[str, Any]) -> dict[str, Any]:
    bk_tenant_id = get_bk_tenant_id(params)

    kind = str(params.get("kind", "")).strip()
    if not kind:
        raise CustomException(message="kind 为必填项")
    namespace = str(params.get("namespace", "")).strip()
    if not namespace:
        raise CustomException(message="namespace 为必填项")
    name = str(params.get("name", "")).strip()
    if not name:
        raise CustomException(message="name 为必填项")

    try:
        instance = ClusterConfig.objects.get(bk_tenant_id=bk_tenant_id, kind=kind, namespace=namespace, name=name)
    except ClusterConfig.DoesNotExist as error:
        raise CustomException(
            message=f"未找到 ClusterConfig: kind={kind}, namespace={namespace}, name={name}"
        ) from error

    try:
        component_config = instance.component_config
        component_config = _mask_sensitive_fields(component_config)
    except Exception:
        component_config = None

    return build_response(
        operation="datalink.cluster_config_component_config",
        func_name=FUNC_CLUSTER_CONFIG_COMPONENT_CONFIG,
        bk_tenant_id=bk_tenant_id,
        data={
            "component_config": component_config,
            "namespace": namespace,
            "kind": kind,
            "name": name,
        },
    )


# =============================================================================
# RPC Handler: datalink_list
# =============================================================================
@KernelRPCRegistry.register(
    FUNC_DATALINK_LIST,
    summary="Admin 查询 DataLink 列表",
    description="查询数据链路编排列表，支持按名称、策略、命名空间过滤和分页。",
    params_schema={
        "bk_tenant_id": PAGE_LIST_TENANT_SCHEMA,
        "namespace": "可选，命名空间精确匹配",
        "namespaces": "可选，命名空间数组，最多 100 项；与 namespace 合并去重",
        "search": "可选，按 data_link_name 模糊匹配",
        "data_link_strategy": "可选，链路策略精确匹配",
        "data_link_strategies": "可选，链路策略数组，最多 100 项；与 data_link_strategy 合并去重",
        "bk_data_id": "可选，关联数据源 ID 精确匹配",
        "bk_data_ids": "可选，关联数据源 ID 正整数数组，最多 100 项；与 bk_data_id 合并去重",
        "page": "可选，默认 1",
        "page_size": "可选，默认 20，最大 100",
    },
    example_params={
        "bk_tenant_id": "system",
        "namespaces": ["default", "bkdata"],
        "data_link_strategies": ["bk_standard_v2_time_series", "bk_log"],
        "bk_data_ids": [50010, 50011],
        "page": 1,
        "page_size": 20,
    },
)
def list_datalinks(params: dict[str, Any]) -> dict[str, Any]:
    bk_tenant_id = get_page_list_bk_tenant_id(params)
    page, page_size = normalize_pagination(params)

    queryset = filter_by_bk_tenant_id(models.DataLink.objects.all(), bk_tenant_id)

    namespaces = normalize_string_list_filter(params, "namespace", "namespaces")
    if namespaces:
        queryset = queryset.filter(namespace__in=namespaces)
    if params.get("search") not in (None, ""):
        queryset = queryset.filter(data_link_name__contains=str(params["search"]).strip())
    data_link_strategies = normalize_string_list_filter(params, "data_link_strategy", "data_link_strategies")
    if data_link_strategies:
        queryset = queryset.filter(data_link_strategy__in=data_link_strategies)
    bk_data_ids = normalize_int_list_filter(params, "bk_data_id", "bk_data_ids", positive=True)
    if bk_data_ids:
        queryset = queryset.filter(bk_data_id__in=bk_data_ids)

    queryset = queryset.order_by("-create_time")
    items_raw, total = paginate_queryset(queryset, page=page, page_size=page_size)
    items = [_serialize_datalink_for_list(item) for item in items_raw]

    return build_response(
        operation="datalink.datalink_list",
        func_name=FUNC_DATALINK_LIST,
        bk_tenant_id=bk_tenant_id,
        data={"items": items, "page": page, "page_size": page_size, "total": total},
    )


# =============================================================================
# RPC Handler: datalink_detail
# =============================================================================
@KernelRPCRegistry.register(
    FUNC_DATALINK_DETAIL,
    summary="Admin 查询 DataLink 详情",
    description="查询数据链路和子组件。指标 Doris 链路另含 metric_pipeline 和期望输出的 Job。",
    params_schema={
        "bk_tenant_id": "可选，租户 ID",
        "data_link_name": "必填，数据链路名称",
        "include": "可选，展开范围: component_config",
    },
    example_params={
        "bk_tenant_id": "system",
        "data_link_name": "test-data-link",
        "include": ["component_config"],
    },
)
def get_datalink_detail(params: dict[str, Any]) -> dict[str, Any]:
    bk_tenant_id = get_bk_tenant_id(params)
    includes = normalize_include(params.get("include"), INCLUDE_VALUES)
    warnings_list: list[dict[str, Any]] = []

    data_link_name = str(params.get("data_link_name", "")).strip()
    if not data_link_name:
        raise CustomException(message="data_link_name 为必填项")

    try:
        datalink = models.DataLink.objects.get(bk_tenant_id=bk_tenant_id, data_link_name=data_link_name)
    except models.DataLink.DoesNotExist as error:
        raise CustomException(message=f"未找到 DataLink: data_link_name={data_link_name}") from error

    data = _serialize_datalink_for_detail(datalink)

    components: dict[str, list[dict[str, Any]]] = {}
    for kind in DATALINK_DETAIL_KIND_ORDER:
        if kind not in DRLRB_KINDS:
            continue
        model_class = COMPONENT_CLASS_MAP[kind]
        child_instances = list(model_class.objects.filter(bk_tenant_id=bk_tenant_id, data_link_name=data_link_name))

        serialized_items: list[dict[str, Any]] = []
        for child in child_instances:
            item = _serialize_component(child, kind)
            if "component_config" in includes:
                _fetch_component_config_for_item(child, item, warnings_list)
            serialized_items.append(item)

        components[kind] = serialized_items

    data["components"] = components
    if datalink.data_link_strategy in models.DataLink.METRIC_DORIS_STRATEGIES:
        data["metric_pipeline"] = metric_pipeline(datalink)

    return build_response(
        operation="datalink.datalink_detail",
        func_name=FUNC_DATALINK_DETAIL,
        bk_tenant_id=bk_tenant_id,
        data=data,
        warnings=warnings_list,
    )


# =============================================================================
# RPC Handler: datalink_component_config (lazy fetch)
# =============================================================================
@KernelRPCRegistry.register(
    FUNC_DATALINK_COMPONENT_CONFIG,
    summary="Admin 查询单个组件的 ComponentConfig (DataLink 入口)",
    description="根据 kind、namespace、name 查询单个组件的远程配置。与 component_config 逻辑一致。",
    params_schema={
        "bk_tenant_id": "可选，租户 ID",
        "kind": "必填，组件类型: " + _valid_kind_message(VALID_KINDS_FOR_COMPONENT_CONFIG),
        "namespace": "必填，命名空间",
        "name": "必填，组件名称",
    },
    example_params={
        "bk_tenant_id": "system",
        "kind": "VmStorage",
        "namespace": "bkmonitor",
        "name": "default-vm",
    },
)
def get_datalink_component_config(params: dict[str, Any]) -> dict[str, Any]:
    return _handle_component_config(params, "datalink.datalink_component_config", FUNC_DATALINK_COMPONENT_CONFIG)


SIMPLE_RELATION_PARAMS = {
    "bk_tenant_id": REQUIRED_TENANT_SCHEMA,
    "namespace": "必填，目标 Databus 的命名空间",
    "name": "必填，目标 Databus 的完整名称",
}
SIMPLE_RELATION_EXAMPLE = {"bk_tenant_id": "system", "namespace": "bkmonitor", "name": "databus_example"}


def _simple_relation_target(params, *, lock=False):
    tenant = require_bk_tenant_id(params)
    namespace = str(params.get("namespace") or "").strip()
    name = str(params.get("name") or "").strip()
    if not namespace or not name:
        raise CustomException(message="namespace 和 name 为必填项")
    model = COMPONENT_CLASS_MAP["Databus"]
    queryset = model.objects.select_for_update() if lock else model.objects
    try:
        target = queryset.get(bk_tenant_id=tenant, namespace=namespace, name=name)
    except model.DoesNotExist as error:
        raise CustomException(message=f"租户 {tenant} 下未找到 Databus {namespace}/{name}") from error
    if target.data_link_name:
        raise CustomException(message=f"Databus {namespace}/{name} 已归属链路 {target.data_link_name}")
    return target


@KernelRPCRegistry.register(
    "admin.datalink.preview_simple_relation",
    summary="预览 Databus 简单链路重建",
    description="解析未配置 data_link_name 的单个 Databus，返回拟关联的链路、结果表与存储绑定。",
    params_schema=SIMPLE_RELATION_PARAMS,
    example_params=SIMPLE_RELATION_EXAMPLE,
)
def preview_simple_relation(params: dict[str, Any]) -> dict[str, Any]:
    target = _simple_relation_target(params)
    try:
        plan = rebuild_simple_databus_relation(target, dry_run=True, raise_on_skip=True)
    except SimpleDatabusRelationError as error:
        raise CustomException(message=str(error)) from error
    return build_response(
        operation="datalink.preview_simple_relation",
        func_name="admin.datalink.preview_simple_relation",
        bk_tenant_id=target.bk_tenant_id,
        data={
            key: plan[key]
            for key in ("data_link_name", "strategy", "bk_data_id", "table_ids", "sinks", "result_tables")
        },
    )


@KernelRPCRegistry.register(
    "admin.datalink.rebuild_simple_relation",
    summary="重建 Databus 简单链路",
    description="按现有元数据重建一个未归属链路的 Databus 及其存储绑定、结果表映射。",
    params_schema=SIMPLE_RELATION_PARAMS,
    example_params=SIMPLE_RELATION_EXAMPLE,
)
def rebuild_simple_relation(params: dict[str, Any]) -> dict[str, Any]:
    with transaction.atomic(using=DATABASE_CONNECTION_NAME):
        target = _simple_relation_target(params, lock=True)
        try:
            link = rebuild_simple_databus_relation(target, dry_run=False, raise_on_skip=True)
        except SimpleDatabusRelationError as error:
            raise CustomException(message=str(error)) from error
    return build_response(
        operation="datalink.rebuild_simple_relation",
        func_name="admin.datalink.rebuild_simple_relation",
        bk_tenant_id=target.bk_tenant_id,
        data={"data_link_name": link.data_link_name},
        safety_level=SAFETY_LEVEL_WRITE,
    )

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

from django.conf import settings
from django.db.models import Count, Exists, OuterRef, Q
from rest_framework import serializers

from api.bkdata.default import list_bkbase_namespaces
from bkmonitor.utils.user import single_tenant_backend_username
from core.drf_resource import api
from core.drf_resource.exceptions import CustomException
from kernel_api.rpc import KernelRPCRegistry
from kernel_api.rpc.functions.admin.common import (
    SAFETY_LEVEL_WRITE,
    build_response,
    count_by_field,
    count_by_tenant_and_field,
    filter_by_bk_tenant_id,
    filter_by_tenant_resource_pairs,
    get_page_list_bk_tenant_id,
    get_scoped_map_value,
    normalize_include,
    normalize_int_list_filter,
    normalize_ordering,
    normalize_optional_bool,
    normalize_pagination,
    normalize_string_list_filter,
    paginate_queryset,
    require_bk_tenant_id,
    serialize_model,
    serialize_option,
    serialize_value,
)
from metadata import config, models
from metadata.resources.resources import _MANAGED_DATA_SOURCE_NAMESPACES, ApplyDataSourceResource

FUNC_DATASOURCE_SHARE = "admin.datasource.share"
FUNC_DATASOURCE_NAMESPACE_LIST = "admin.datasource.namespace_list"
FUNC_DATASOURCE_LIST = "admin.datasource.list"
FUNC_DATASOURCE_DETAIL = "admin.datasource.detail"
FUNC_DATASOURCE_GSE_ROUTE = "admin.datasource.gse_route"
FUNC_DATASOURCE_DATA_ID_CONFIG_COMPONENT_CONFIG = "admin.datasource.data_id_config.component_config"

DATASOURCE_FIELDS = [
    "bk_data_id",
    "bk_tenant_id",
    "data_name",
    "data_description",
    "etl_config",
    "type_label",
    "source_label",
    "custom_label",
    "source_system",
    "is_enable",
    "is_custom_source",
    "is_platform_data_id",
    "space_type_id",
    "space_uid",
    "created_from",
    "mq_cluster_id",
    "mq_config_id",
    "transfer_cluster_id",
    "creator",
    "create_time",
    "last_modify_user",
    "last_modify_time",
]
DATASOURCE_DETAIL_FIELDS = DATASOURCE_FIELDS[:4] + [
    "mq_cluster_id",
    "mq_config_id",
    "etl_config",
    "is_custom_source",
    "type_label",
    "source_label",
    "custom_label",
    "source_system",
    "is_enable",
    "transfer_cluster_id",
    "is_platform_data_id",
    "space_type_id",
    "space_uid",
    "created_from",
    "creator",
    "create_time",
    "last_modify_user",
    "last_modify_time",
]
ORDERING_FIELDS = {
    "bk_data_id",
    "data_name",
    "etl_config",
    "created_from",
    "source_label",
    "type_label",
    "is_enable",
    "is_custom_source",
    "is_platform_data_id",
    "space_uid",
    "create_time",
    "last_modify_time",
}
INCLUDE_VALUES = {"options", "spaces", "result_tables", "data_id_config", "data_id_config_component_config"}
DEFAULT_DETAIL_INCLUDE = {"spaces", "result_tables"}
KAFKA_CLUSTER_FIELDS = [
    "cluster_id",
    "cluster_name",
    "display_name",
    "cluster_type",
    "is_default_cluster",
    "registered_system",
    "label",
]
KAFKA_TOPIC_FIELDS = ["id", "bk_data_id", "topic", "partition", "batch_size", "flush_interval", "consume_rate"]
SENSITIVE_GSE_CONFIG_KEYS = {"password", "passwd", "sasl_passwd", "secret", "token"}


def _normalize_bk_data_id(value: Any) -> int:
    if value in (None, ""):
        raise CustomException(message="bk_data_id 为必填项")
    try:
        return int(value)
    except (TypeError, ValueError) as error:
        raise CustomException(message="bk_data_id 必须是整数") from error


def _serialize_datasource(datasource: models.DataSource) -> dict[str, Any]:
    item = serialize_model(datasource, DATASOURCE_FIELDS)
    item["has_token"] = bool(getattr(datasource, "token", ""))
    return item


def _serialize_datasource_detail(datasource: models.DataSource) -> dict[str, Any]:
    item = serialize_model(datasource, DATASOURCE_DETAIL_FIELDS)
    item["has_token"] = bool(getattr(datasource, "token", ""))
    return item


def _serialize_space_datasource(space_datasource: models.SpaceDataSource) -> dict[str, Any]:
    item = serialize_model(
        space_datasource,
        ["space_type_id", "space_id", "bk_tenant_id", "bk_data_id", "from_authorization"],
    )
    item["space_uid"] = f"{space_datasource.space_type_id}__{space_datasource.space_id}"
    return item


def _serialize_datasource_result_table(relation: models.DataSourceResultTable) -> dict[str, Any]:
    return serialize_model(relation, ["bk_data_id", "table_id", "bk_tenant_id", "creator", "create_time"])


def _serialize_result_table(result_table: models.ResultTable) -> dict[str, Any]:
    return serialize_model(
        result_table,
        [
            "table_id",
            "bk_tenant_id",
            "table_name_zh",
            "bk_biz_id",
            "data_label",
            "default_storage",
            "is_enable",
            "is_deleted",
        ],
    )


def _serialize_data_id_config(data_id_config: models.DataIdConfig) -> dict[str, Any]:
    return {
        "namespace": data_id_config.namespace,
        "kind": data_id_config.kind,
        "name": data_id_config.name,
        "bk_data_id": data_id_config.bk_data_id,
        "bk_tenant_id": data_id_config.bk_tenant_id,
        "created_at": serialize_value(data_id_config.create_time),
        "updated_at": serialize_value(data_id_config.last_modify_time),
    }


def _serialize_kafka_cluster(cluster: models.ClusterInfo | None) -> dict[str, Any] | None:
    if cluster is None:
        return None
    return serialize_model(cluster, KAFKA_CLUSTER_FIELDS)


def _serialize_kafka_topic(topic: models.KafkaTopicInfo | None) -> dict[str, Any] | None:
    if topic is None:
        return None
    return serialize_model(topic, KAFKA_TOPIC_FIELDS)


def _get_route_stream_to(route: Any) -> dict[str, Any]:
    if isinstance(route, dict):
        stream_to = route.get("stream_to")
    else:
        stream_to = getattr(route, "stream_to", None)
    return stream_to if isinstance(stream_to, dict) else {}


def _get_route_stream_to_id(route: Any) -> int | None:
    stream_to_id = _get_route_stream_to(route).get("stream_to_id")
    if stream_to_id in (None, ""):
        return None
    try:
        return int(stream_to_id)
    except (TypeError, ValueError):
        return None


def _get_route_topic_name(route: Any) -> str | None:
    kafka = _get_route_stream_to(route).get("kafka")
    if not isinstance(kafka, dict):
        return None
    topic_name = kafka.get("topic_name")
    return str(topic_name) if topic_name not in (None, "") else None


def _mask_gse_sensitive_config(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "***" if str(key).lower() in SENSITIVE_GSE_CONFIG_KEYS else _mask_gse_sensitive_config(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_mask_gse_sensitive_config(item) for item in value]
    return value


def _serialize_gse_route(route: Any, stream_to_config_map: dict[int, dict[str, Any]]) -> dict[str, Any]:
    route_dict = route if isinstance(route, dict) else {}
    stream_to = _get_route_stream_to(route)
    stream_to_id = _get_route_stream_to_id(route)
    stream_to_config = stream_to_config_map.get(stream_to_id) if stream_to_id is not None else None

    return {
        "name": route_dict.get("name") or getattr(route, "name", None),
        "deliver_type": route_dict.get("deliver_type") if isinstance(route_dict, dict) else None,
        "stream_to_id": stream_to_id,
        "stream_to_topic_name": _get_route_topic_name(route),
        "stream_to": _mask_gse_sensitive_config(stream_to),
        "stream_to_config": _mask_gse_sensitive_config(stream_to_config),
        "raw": _mask_gse_sensitive_config(route),
    }


def _query_gse_stream_to_configs(
    stream_to_ids: set[int], warnings_list: list[dict[str, Any]]
) -> dict[int, dict[str, Any]]:
    result: dict[int, dict[str, Any]] = {}
    for stream_to_id in sorted(stream_to_ids):
        params = {
            "condition": {
                "stream_to_id": stream_to_id,
                "plat_name": config.DEFAULT_GSE_API_PLAT_NAME,
            },
            "operation": {
                "operator_name": single_tenant_backend_username(getattr(settings, "COMMON_USERNAME", "system"))
            },
        }
        try:
            stream_to_list = api.gse.query_stream_to(**params)
        except Exception as error:
            warnings_list.append(
                {
                    "code": "GSE_STREAM_TO_QUERY_FAILED",
                    "message": f"query_stream_to 失败: stream_to_id={stream_to_id}, error={error}",
                }
            )
            continue

        for stream_to_config in stream_to_list or []:
            if not isinstance(stream_to_config, dict):
                continue
            config_stream_to_id = stream_to_config.get("stream_to_id", stream_to_id)
            try:
                normalized_id = int(config_stream_to_id)
            except (TypeError, ValueError):
                normalized_id = stream_to_id
            result[normalized_id] = _mask_gse_sensitive_config(stream_to_config)
            break
    return result


def _normalize_gse_route_groups(route_info_list: Any, warnings_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
    route_groups = [item for item in route_info_list or [] if isinstance(item, dict)]
    stream_to_ids: set[int] = set()
    for route_group in route_groups:
        for route in route_group.get("route") or []:
            stream_to_id = _get_route_stream_to_id(route)
            if stream_to_id is not None:
                stream_to_ids.add(stream_to_id)

    stream_to_config_map = _query_gse_stream_to_configs(stream_to_ids, warnings_list)

    return [
        {
            "metadata": route_group.get("metadata"),
            "routes": [_serialize_gse_route(route, stream_to_config_map) for route in route_group.get("route") or []],
            "raw": _mask_gse_sensitive_config(route_group),
        }
        for route_group in route_groups
    ]


def _get_kafka_topic(datasource: models.DataSource) -> models.KafkaTopicInfo | None:
    topic = models.KafkaTopicInfo.objects.filter(id=datasource.mq_config_id).first()
    if topic is not None:
        return topic
    return models.KafkaTopicInfo.objects.filter(bk_data_id=datasource.bk_data_id).first()


def _active_result_table_relations():
    enabled_tables = models.ResultTable.objects.filter(
        bk_tenant_id=OuterRef("bk_tenant_id"), table_id=OuterRef("table_id"), is_enable=True
    )
    return models.DataSourceResultTable.objects.filter(Exists(enabled_tables))


def _build_datasource_queryset(params: dict[str, Any], bk_tenant_id: str | None):
    queryset = filter_by_bk_tenant_id(models.DataSource.objects.all(), bk_tenant_id)

    bk_data_ids = normalize_int_list_filter(params, "bk_data_id", "bk_data_ids", positive=True)
    if bk_data_ids:
        queryset = queryset.filter(bk_data_id__in=bk_data_ids)
    if params.get("data_name"):
        queryset = queryset.filter(data_name__contains=str(params["data_name"]).strip())
    string_filters = [
        ("etl_config", "etl_configs"),
        ("created_from", "created_froms"),
        ("source_label", "source_labels"),
        ("type_label", "type_labels"),
        ("space_uid", "space_uids"),
        ("transfer_cluster_id", "transfer_cluster_ids"),
    ]
    for singular_field, plural_field in string_filters:
        values = normalize_string_list_filter(params, singular_field, plural_field)
        if values:
            queryset = queryset.filter(**{f"{singular_field}__in": values})
    mq_cluster_ids = normalize_int_list_filter(params, "mq_cluster_id", "mq_cluster_ids", positive=True)
    if mq_cluster_ids:
        queryset = queryset.filter(mq_cluster_id__in=mq_cluster_ids)
    for field in ["is_enable", "is_custom_source", "is_platform_data_id"]:
        field_value = normalize_optional_bool(params.get(field), field)
        if field_value is not None:
            queryset = queryset.filter(**{field: field_value})
    table_ids = normalize_string_list_filter(params, "table_id", "table_ids")
    if table_ids:
        relation_queryset = models.DataSourceResultTable.objects.filter(table_id__in=table_ids)
        if bk_tenant_id:
            bk_data_ids = relation_queryset.filter(bk_tenant_id=bk_tenant_id).values_list("bk_data_id", flat=True)
            queryset = queryset.filter(bk_data_id__in=bk_data_ids)
        else:
            queryset = filter_by_tenant_resource_pairs(
                queryset,
                "bk_data_id",
                relation_queryset.values_list("bk_tenant_id", "bk_data_id"),
            )

    return queryset


@KernelRPCRegistry.register(
    FUNC_DATASOURCE_LIST,
    summary="Admin 查询 DataSource 列表",
    description="只读查询 DataSource，支持受控过滤、白名单排序和分页；不会返回 token 明文。",
    params_schema={
        "bk_tenant_id": "可选，租户 ID；缺省或空表示全租户查询",
        "bk_data_id": "可选，数据源 ID",
        "bk_data_ids": "可选，数据源 ID 数组，最多 100 个",
        "data_name": "可选，数据源名称包含匹配",
        "etl_config": "可选，清洗配置精确匹配",
        "etl_configs": "可选，清洗配置数组，最多 100 个",
        "created_from": "可选，数据源来源",
        "created_froms": "可选，数据源来源数组，最多 100 个",
        "source_label": "可选，数据源标签",
        "source_labels": "可选，数据源标签数组，最多 100 个",
        "type_label": "可选，数据类型标签",
        "type_labels": "可选，数据类型标签数组，最多 100 个",
        "is_enable": "可选，是否启用",
        "is_custom_source": "可选，是否自定义数据源",
        "is_platform_data_id": "可选，是否平台级 ID",
        "space_uid": "可选，所属空间 UID",
        "space_uids": "可选，所属空间 UID 数组，最多 100 个",
        "mq_cluster_id": "可选，Kafka 集群 ID 精确匹配",
        "mq_cluster_ids": "可选，Kafka 集群 ID 数组，最多 100 个",
        "transfer_cluster_id": "可选，传输集群 ID 精确匹配",
        "transfer_cluster_ids": "可选，传输集群 ID 数组，最多 100 个",
        "table_id": "可选，通过 DataSourceResultTable 关联过滤",
        "table_ids": "可选，通过 DataSourceResultTable 关联过滤的结果表 ID 数组，最多 100 个",
        "page": "可选，默认 1",
        "page_size": "可选，默认 20，最大 100",
        "ordering": f"可选，白名单字段: {', '.join(sorted(ORDERING_FIELDS))}",
    },
    example_params={
        "bk_tenant_id": "system",
        "bk_data_ids": [50010, 50011],
        "source_labels": ["bk_monitor", "custom"],
        "page": 1,
        "page_size": 20,
        "ordering": "-last_modify_time",
    },
)
def list_datasources(params: dict[str, Any]) -> dict[str, Any]:
    bk_tenant_id = get_page_list_bk_tenant_id(params)
    page, page_size = normalize_pagination(params)
    ordering = normalize_ordering(params.get("ordering"), ORDERING_FIELDS, default="-last_modify_time")

    queryset = _build_datasource_queryset(params, bk_tenant_id).order_by(ordering, "bk_data_id")
    datasources, total = paginate_queryset(queryset, page=page, page_size=page_size)

    bk_data_ids = [datasource.bk_data_id for datasource in datasources]
    count_func = count_by_field if bk_tenant_id else count_by_tenant_and_field
    result_table_count_map = count_func(
        models.DataSourceResultTable,
        group_field="bk_data_id",
        values=bk_data_ids,
        **({"bk_tenant_id": bk_tenant_id} if bk_tenant_id else {}),
    )
    active_relations = _active_result_table_relations().filter(bk_data_id__in=bk_data_ids)
    active_relations = filter_by_bk_tenant_id(active_relations, bk_tenant_id)
    active_result_table_count_map = {
        (row["bk_tenant_id"], row["bk_data_id"]): row["total"]
        for row in active_relations.values("bk_tenant_id", "bk_data_id").annotate(
            total=Count("table_id", distinct=True)
        )
    }
    space_count_map = count_func(
        models.SpaceDataSource,
        group_field="bk_data_id",
        values=bk_data_ids,
        **({"bk_tenant_id": bk_tenant_id} if bk_tenant_id else {}),
    )
    option_count_map = count_func(
        models.DataSourceOption,
        group_field="bk_data_id",
        values=bk_data_ids,
        **({"bk_tenant_id": bk_tenant_id} if bk_tenant_id else {}),
    )
    data_id_config_queryset = models.DataIdConfig.objects.filter(bk_data_id__in=bk_data_ids)
    if bk_tenant_id:
        data_id_config_ids = set(
            data_id_config_queryset.filter(bk_tenant_id=bk_tenant_id).values_list("bk_data_id", flat=True)
        )
    else:
        data_id_config_ids = set(data_id_config_queryset.values_list("bk_tenant_id", "bk_data_id"))
    mq_cluster_ids = [datasource.mq_cluster_id for datasource in datasources]
    kafka_cluster_queryset = models.ClusterInfo.objects.filter(
        cluster_id__in=mq_cluster_ids,
        cluster_type=models.ClusterInfo.TYPE_KAFKA,
    )
    if bk_tenant_id:
        kafka_cluster_queryset = kafka_cluster_queryset.filter(bk_tenant_id=bk_tenant_id)
    kafka_cluster_map = {
        (cluster.cluster_id if bk_tenant_id else (cluster.bk_tenant_id, cluster.cluster_id)): cluster
        for cluster in kafka_cluster_queryset
    }

    items = []
    for datasource in datasources:
        item = _serialize_datasource(datasource)
        item.update(
            {
                "result_table_count": get_scoped_map_value(
                    result_table_count_map, datasource.bk_tenant_id, datasource.bk_data_id
                )
                or 0,
                "active_result_table_count": active_result_table_count_map.get(
                    (datasource.bk_tenant_id, datasource.bk_data_id), 0
                ),
                "space_count": get_scoped_map_value(space_count_map, datasource.bk_tenant_id, datasource.bk_data_id)
                or 0,
                "option_count": get_scoped_map_value(option_count_map, datasource.bk_tenant_id, datasource.bk_data_id)
                or 0,
                "has_data_id_config": (
                    datasource.bk_data_id in data_id_config_ids
                    if bk_tenant_id
                    else (datasource.bk_tenant_id, datasource.bk_data_id) in data_id_config_ids
                ),
                "kafka_cluster": _serialize_kafka_cluster(
                    kafka_cluster_map.get(
                        datasource.mq_cluster_id
                        if bk_tenant_id
                        else (datasource.bk_tenant_id, datasource.mq_cluster_id)
                    )
                ),
            }
        )
        items.append(item)

    return build_response(
        operation="datasource.list",
        func_name=FUNC_DATASOURCE_LIST,
        bk_tenant_id=bk_tenant_id,
        data={"items": items, "page": page, "page_size": page_size, "total": total},
    )


@KernelRPCRegistry.register(
    FUNC_DATASOURCE_DETAIL,
    summary="Admin 查询 DataSource 详情",
    description="只读查询 DataSource 详情，include 支持 options、spaces、result_tables、data_id_config；不会返回 token 明文。",
    params_schema={
        "bk_tenant_id": "必填，租户 ID",
        "bk_data_id": "必填，数据源 ID",
        "include": f"可选，展开范围: {', '.join(sorted(INCLUDE_VALUES))}",
    },
    example_params={"bk_tenant_id": "system", "bk_data_id": 50010, "include": ["spaces", "result_tables"]},
)
def get_datasource_detail(params: dict[str, Any]) -> dict[str, Any]:
    bk_tenant_id = require_bk_tenant_id(params)
    bk_data_id = _normalize_bk_data_id(params.get("bk_data_id"))
    includes = normalize_include(params.get("include"), INCLUDE_VALUES, default=DEFAULT_DETAIL_INCLUDE)
    warnings_list: list[dict[str, Any]] = []

    try:
        datasource = models.DataSource.objects.get(bk_tenant_id=bk_tenant_id, bk_data_id=bk_data_id)
    except models.DataSource.DoesNotExist as error:
        raise CustomException(message=f"未找到 DataSource: bk_data_id={bk_data_id}") from error

    kafka_cluster = models.ClusterInfo.objects.filter(
        bk_tenant_id=bk_tenant_id,
        cluster_id=datasource.mq_cluster_id,
        cluster_type=models.ClusterInfo.TYPE_KAFKA,
    ).first()
    kafka_topic = _get_kafka_topic(datasource)

    data: dict[str, Any] = {
        "datasource": _serialize_datasource_detail(datasource),
        "kafka_cluster": _serialize_kafka_cluster(kafka_cluster),
        "kafka_topic_config": _serialize_kafka_topic(kafka_topic),
    }

    if "options" in includes:
        data["options"] = [
            serialize_option(option)
            for option in models.DataSourceOption.objects.filter(
                bk_tenant_id=bk_tenant_id, bk_data_id=bk_data_id
            ).order_by("name")
        ]
    if "spaces" in includes:
        data["space_datasources"] = [
            _serialize_space_datasource(space_datasource)
            for space_datasource in models.SpaceDataSource.objects.filter(
                bk_tenant_id=bk_tenant_id, bk_data_id=bk_data_id
            ).order_by("space_type_id", "space_id")
        ]
    if "result_tables" in includes:
        relations = list(
            models.DataSourceResultTable.objects.filter(bk_tenant_id=bk_tenant_id, bk_data_id=bk_data_id).order_by(
                "table_id"
            )
        )
        table_ids = [relation.table_id for relation in relations]
        result_tables = models.ResultTable.objects.filter(bk_tenant_id=bk_tenant_id, table_id__in=table_ids).order_by(
            "table_id"
        )
        data["data_source_result_tables"] = [_serialize_datasource_result_table(relation) for relation in relations]
        data["result_tables"] = [_serialize_result_table(result_table) for result_table in result_tables]
    if "data_id_config" in includes:
        data_id_configs_qs = models.DataIdConfig.objects.filter(
            Q(bk_tenant_id=bk_tenant_id), Q(bk_data_id=bk_data_id)
        ).order_by("namespace", "name")
        data["data_id_configs"] = [_serialize_data_id_config(cfg) for cfg in data_id_configs_qs]
    if "data_id_config_component_config" in includes:
        data_id_configs = list(
            models.DataIdConfig.objects.filter(Q(bk_tenant_id=bk_tenant_id), Q(bk_data_id=bk_data_id)).order_by(
                "namespace", "name"
            )
        )
        items = []
        for cfg in data_id_configs:
            item = _serialize_data_id_config(cfg)
            try:
                item["component_config"] = cfg.component_config
            except Exception:
                item["component_config"] = None
                warnings_list.append(
                    {
                        "code": "COMPONENT_CONFIG_UNAVAILABLE",
                        "message": (
                            f"component_config 获取失败: namespace={cfg.namespace}, kind={cfg.kind}, name={cfg.name}"
                        ),
                    }
                )
            items.append(item)
        data.setdefault("data_id_configs", items)

    return build_response(
        operation="datasource.detail",
        func_name=FUNC_DATASOURCE_DETAIL,
        bk_tenant_id=bk_tenant_id,
        data=data,
        warnings=warnings_list,
    )


def query_gse_routes(bk_data_id):
    route_params = {
        "condition": {"plat_name": config.DEFAULT_GSE_API_PLAT_NAME, "channel_id": bk_data_id},
        "operation": {"operator_name": single_tenant_backend_username(getattr(settings, "COMMON_USERNAME", "system"))},
    }
    return api.gse.query_route(**route_params)


@KernelRPCRegistry.register(
    FUNC_DATASOURCE_GSE_ROUTE,
    summary="Admin 查询 DataSource 的 GSE route 配置",
    description=(
        "根据 bk_data_id 调用 GSE query_route，并按 route 中的 stream_to_id 查询 query_stream_to 实际配置；"
        "created_from=bkdata 时 KafkaTopic 可能不准确，应以 route 中的 topic 为准。"
    ),
    params_schema={
        "bk_tenant_id": "必填，租户 ID",
        "bk_data_id": "必填，数据源 ID",
        "include_stream_to_config": "可选，兼容参数，当前固定查询 stream_to 实际配置",
    },
    example_params={"bk_tenant_id": "system", "bk_data_id": 1600250, "include_stream_to_config": True},
)
def get_datasource_gse_route(params: dict[str, Any]) -> dict[str, Any]:
    bk_tenant_id = require_bk_tenant_id(params)
    bk_data_id = _normalize_bk_data_id(params.get("bk_data_id"))
    warnings_list: list[dict[str, Any]] = []

    try:
        datasource = models.DataSource.objects.get(bk_tenant_id=bk_tenant_id, bk_data_id=bk_data_id)
    except models.DataSource.DoesNotExist as error:
        raise CustomException(message=f"未找到 DataSource: bk_data_id={bk_data_id}") from error

    try:
        route_info_list = query_gse_routes(datasource.bk_data_id)
    except Exception as error:
        raise CustomException(message=f"GSE query_route 失败: bk_data_id={bk_data_id}, error={error}") from error

    route_groups = _normalize_gse_route_groups(route_info_list, warnings_list)
    data_warnings: list[str] = []
    if datasource.created_from == "bkdata":
        data_warnings.append(
            "created_from=bkdata 时 KafkaTopic 记录可能不是实际消费 topic，请以 GSE route 中的 topic_name 为准。"
        )
    if not route_groups:
        data_warnings.append("未查询到 GSE route 配置。")

    return build_response(
        operation="datasource.gse_route",
        func_name=FUNC_DATASOURCE_GSE_ROUTE,
        bk_tenant_id=bk_tenant_id,
        data={
            "bk_tenant_id": bk_tenant_id,
            "bk_data_id": bk_data_id,
            "plat_name": config.DEFAULT_GSE_API_PLAT_NAME,
            "route_groups": route_groups,
            "warnings": data_warnings,
        },
        warnings=warnings_list,
    )


@KernelRPCRegistry.register(
    FUNC_DATASOURCE_DATA_ID_CONFIG_COMPONENT_CONFIG,
    summary="Admin 查询单个 DataIdConfig 的 ComponentConfig",
    description="根据 bk_tenant_id、namespace、name 查询单个 DataIdConfig 的 component_config。",
    params_schema={
        "bk_tenant_id": "必填，租户 ID",
        "namespace": "必填，数据链路命名空间",
        "name": "必填，数据源名称",
    },
    example_params={
        "bk_tenant_id": "system",
        "namespace": "bkmonitor",
        "name": "data-source-name",
    },
)
def get_data_id_config_component_config(params: dict[str, Any]) -> dict[str, Any]:
    bk_tenant_id = require_bk_tenant_id(params)

    namespace = params.get("namespace")
    if not namespace:
        raise CustomException(message="namespace 为必填项")
    name = params.get("name")
    if not name:
        raise CustomException(message="name 为必填项")

    from metadata.models.data_link.constants import DataLinkKind

    kind = DataLinkKind.DATAID.value

    try:
        cfg = models.DataIdConfig.objects.get(
            bk_tenant_id=bk_tenant_id,
            namespace=str(namespace).strip(),
            name=str(name).strip(),
        )
    except models.DataIdConfig.DoesNotExist as error:
        raise CustomException(message=f"未找到 DataIdConfig: namespace={namespace}, name={name}") from error

    try:
        component_config = cfg.component_config
    except Exception:
        component_config = None

    return build_response(
        operation="datasource.data_id_config.component_config",
        func_name=FUNC_DATASOURCE_DATA_ID_CONFIG_COMPONENT_CONFIG,
        bk_tenant_id=bk_tenant_id,
        data={
            "component_config": component_config,
            "namespace": namespace,
            "kind": kind,
            "name": name,
        },
    )


def _belongs_to_business(project: dict, bk_biz_id: int) -> bool:
    spec = project.get("spec") or {}
    return str(spec.get("bk_biz_id", spec.get("bkBizId"))) == str(bk_biz_id)


@KernelRPCRegistry.register(
    FUNC_DATASOURCE_NAMESPACE_LIST,
    summary="Admin 查询业务可共享的 BKBase 项目",
    description="按租户和所属业务筛选项目，排除平台受管命名空间。",
    params_schema={
        "bk_tenant_id": "必填，租户 ID",
        "bk_biz_id": "必填，目标业务 ID",
        "page": "页码，默认 1",
        "page_size": "每页条数，默认 20，最大 100",
    },
)
def list_datasource_namespaces(params: dict[str, Any]) -> dict[str, Any]:
    tenant = require_bk_tenant_id(params)
    biz_id = serializers.IntegerField(min_value=1).run_validation(params.get("bk_biz_id"))
    page, page_size = normalize_pagination(params)
    names = sorted(
        {
            project["metadata"]["name"]
            for project in list_bkbase_namespaces(tenant)
            if _belongs_to_business(project, biz_id)
            and project["metadata"]["name"] not in _MANAGED_DATA_SOURCE_NAMESPACES
        }
    )
    start = (page - 1) * page_size
    items = [{"namespace": name, "bk_biz_id": biz_id} for name in names[start : start + page_size]]
    return build_response(
        operation="datasource.namespace_list",
        func_name=FUNC_DATASOURCE_NAMESPACE_LIST,
        bk_tenant_id=tenant,
        data={"items": items, "total": len(names), "page": page, "page_size": page_size},
    )


class ShareDataSourceParams(ApplyDataSourceResource.RequestSerializer):
    bk_tenant_id = serializers.CharField()
    bk_biz_id = serializers.IntegerField(min_value=1)
    alias = None
    description = None

    def validate_target_namespace(self, value):
        # 项目详情接口将名称作为单个 URL 路径段。
        if (
            not isinstance(self.initial_data["target_namespace"], str)
            or value in (".", "..")
            or any(c in value for c in "/?#%\\")
        ):
            raise serializers.ValidationError("目标命名空间格式无效")
        return super().validate_target_namespace(value)


@KernelRPCRegistry.register(
    FUNC_DATASOURCE_SHARE,
    summary="Admin 共享数据源到 BKBase 项目",
    description="写操作，按租户查询目标项目所属业务并共享已登记的 DataId。",
    params_schema={
        "bk_tenant_id": "必填，租户 ID",
        "bk_data_id": "必填，数据源 ID",
        "bk_biz_id": "必填，目标业务 ID",
        "target_namespace": "必填，目标 BKBase 项目名称",
    },
)
def share_datasource(params: dict[str, Any]) -> dict[str, Any]:
    serializer = ShareDataSourceParams(data=params)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    tenant = data["bk_tenant_id"]
    # 选项列表可能来自缓存，手输与选择均以当前项目详情为准。
    project = api.bkdata.get_namespace(bk_tenant_id=tenant, name=data["target_namespace"])
    if not project or not _belongs_to_business(project, data["bk_biz_id"]):
        raise CustomException(message="目标项目不存在或不属于所选业务")
    try:
        result = ApplyDataSourceResource().perform_request(data)
    except ValueError as error:
        raise CustomException(message=str(error)) from error
    return build_response(
        operation="datasource.share",
        func_name=FUNC_DATASOURCE_SHARE,
        bk_tenant_id=tenant,
        safety_level=SAFETY_LEVEL_WRITE,
        data=result,
    )

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import copy
import hashlib
import json
import logging
from typing import Any

import pydantic
from django.conf import settings
from django.db import transaction
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from tenacity import RetryError

from bkmonitor.utils.serializers import TenantIdField
from core.drf_resource import Resource, api
from core.errors.api import BKAPIError
from metadata import models
from metadata.config import DATABASE_CONNECTION_NAME
from metadata.models.constants import DataIdCreatedFromSystem
from metadata.models.data_link import DataLinkResourceConfigBase
from metadata.models.data_link import utils as data_link_utils
from metadata.models.data_link.constants import DataLinkKind, DataLinkNameScene, DataLinkResourceStatus
from metadata.models.data_link.data_link_configs import ClusterConfig
from metadata.models.result_table import LogV4DataLinkOption
from metadata.task.datalink import apply_log_datalink

logger = logging.getLogger("metadata")

__all__ = ["SetLogClusteringConfigResource", "OperateLogClusteringResource", "GetLogClusteringStatusResource"]

CLUSTERING_ENABLE_ACTIONS = {"disable": False, "enable": True}
# metadata 内部动作：切换 Databus 是否引用聚类 Sink 后完整下发日志链路
SINK_REFERENCE_ACTIONS = {"detach": False, "attach": True}

RESULT_MODES = ["update_original", "append"]


class LogClusteringStoreSerializer(serializers.Serializer):
    table_id = serializers.CharField(label="结果表ID")
    cluster_id = serializers.IntegerField(label="ES 集群ID")


class LogClusteringResourceRefSerializer(serializers.Serializer):
    kind = serializers.CharField(label="资源类型")
    name = serializers.CharField(label="资源名称")
    namespace = serializers.CharField(label="命名空间")
    tenant = serializers.CharField(label="租户ID", required=False)


def get_log_clustering_datalink(bk_tenant_id: str, table_id: str, check_storage: bool = True) -> models.DataLink:
    """按监控结果表定位日志 V4 链路，check_storage 时校验其有 ES 存储可作为 raw_sink"""
    bkbase_rt = models.BkBaseResultTable.objects.filter(bk_tenant_id=bk_tenant_id, monitor_table_id=table_id).first()
    if bkbase_rt is None:
        raise ValidationError(f"table_id({table_id}) has no bkbase datalink")
    datalink = models.DataLink.objects.filter(
        bk_tenant_id=bk_tenant_id, data_link_name=bkbase_rt.data_link_name
    ).first()
    if datalink is None or datalink.data_link_strategy != models.DataLink.BK_LOG:
        raise ValidationError(f"table_id({table_id}) is not a bk_log datalink")
    if not check_storage:
        return datalink

    # 与 compose_log_configs 生成存储绑定的条件保持一致：存储记录存在且 V4 Option 声明了对应存储配置
    option = models.ResultTableOption.objects.filter(
        bk_tenant_id=bk_tenant_id, table_id=table_id, name=models.ResultTableOption.OPTION_V4_LOG_DATA_LINK
    ).first()
    if option is None:
        raise ValidationError(f"table_id({table_id}) has no log v4 datalink option")
    try:
        datalink_option = LogV4DataLinkOption(**json.loads(option.value))
    except (pydantic.ValidationError, TypeError, ValueError):
        raise ValidationError(f"table_id({table_id}) log v4 datalink option is invalid") from None
    if not (
        datalink_option.es_storage_config
        and models.ESStorage.objects.filter(bk_tenant_id=bk_tenant_id, table_id=table_id).exists()
    ):
        raise ValidationError(f"table_id({table_id}) has no elasticsearch storage")
    return datalink


def get_log_kafka_channel(datalink: models.DataLink, cluster_id: int) -> dict[str, str]:
    cluster_names = models.ClusterInfo.objects.filter(
        bk_tenant_id=datalink.bk_tenant_id,
        cluster_id=cluster_id,
        cluster_type=models.ClusterInfo.TYPE_KAFKA,
        registered_to_bkbase=True,
    ).values("cluster_name")
    channel = ClusterConfig.objects.filter(
        bk_tenant_id=datalink.bk_tenant_id,
        namespace=datalink.namespace,
        kind=DataLinkKind.KAFKACHANNEL.value,
        name__in=cluster_names,
    ).first()
    # 注册流程先建本地记录，BKBase 接受配置后才保存 origin_config。
    if channel is None or not channel.origin_config:
        raise ValidationError(
            {"kafka_cluster_id": f"KafkaChannel for cluster {cluster_id} not registered in {datalink.namespace}"}
        )
    ref = {"kind": channel.kind, "name": channel.name, "namespace": channel.namespace}
    if settings.ENABLE_MULTI_TENANT_MODE:
        ref["tenant"] = datalink.bk_tenant_id
    return ref


def get_log_clustering_databus(datalink: models.DataLink) -> models.DataBusConfig:
    databus_list = list(
        models.DataBusConfig.objects.filter(
            bk_tenant_id=datalink.bk_tenant_id,
            namespace=datalink.namespace,
            data_link_name=datalink.data_link_name,
        )
    )
    if len(databus_list) != 1:
        raise ValidationError(
            f"data_link_name({datalink.data_link_name}) requires exactly one databus, got {len(databus_list)}"
        )
    return databus_list[0]


def get_log_clustering_sink(
    datalink: models.DataLink, for_update: bool = False
) -> models.LogClusteringSinkConfig | None:
    queryset = models.LogClusteringSinkConfig.objects.filter(
        bk_tenant_id=datalink.bk_tenant_id,
        namespace=datalink.namespace,
        data_link_name=datalink.data_link_name,
    )
    if for_update:
        queryset = queryset.select_for_update()
    return queryset.first()


def lock_log_clustering_datalink(datalink: models.DataLink) -> None:
    """同一链路上的聚类配置落库串行执行，避免并发首次接入分配出多个聚类 Sink"""
    models.DataLink.objects.select_for_update().get(pk=datalink.pk)


def get_log_clustering_raw_sink(datalink: models.DataLink) -> dict[str, str] | None:
    """聚类 Sink 的 raw_sink：本链路唯一的 ES 存储绑定，与完整生成配置时认领的绑定一致；无法唯一确定时返回 None"""
    bindings = list(
        models.ESStorageBindingConfig.objects.filter(
            bk_tenant_id=datalink.bk_tenant_id,
            namespace=datalink.namespace,
            data_link_name=datalink.data_link_name,
        )[:2]
    )
    return bindings[0].reference if len(bindings) == 1 else None


def is_databus_referencing_sink(databus_config: dict[str, Any] | None, sink: models.LogClusteringSinkConfig) -> bool:
    return any(
        ref.get("kind") == sink.kind and ref.get("name") == sink.name for ref in get_databus_sink_refs(databus_config)
    )


def apply_log_clustering_sink_only(
    datalink: models.DataLink, sink: models.LogClusteringSinkConfig, raw_sink: dict[str, str]
) -> None:
    from metadata.models.data_link.log_clustering import prepare_clustering_stores

    configs = prepare_clustering_stores(sink) + [sink.compose_config(raw_sink=raw_sink)]
    if sink.result.get("mode", "update_original") == "update_original":
        from metadata.models.data_link.utils import generate_result_table_field_list
        from metadata.models.result_table import LogV4DataLinkOption

        option = models.ResultTableOption.objects.get(
            table_id=sink.table_id,
            bk_tenant_id=sink.bk_tenant_id,
            name=models.ResultTableOption.OPTION_V4_LOG_DATA_LINK,
        )
        keys = LogV4DataLinkOption(**json.loads(option.value)).es_storage_config.unique_field_list
        source = models.ResultTableConfig.objects.get(
            table_id=sink.table_id,
            bk_tenant_id=sink.bk_tenant_id,
            namespace=datalink.namespace,
            data_link_name=datalink.data_link_name,
        )
        configs.insert(
            0,
            source.compose_config(
                fields=generate_result_table_field_list(
                    sink.table_id,
                    sink.bk_tenant_id,
                    unique_field_list=keys,
                )
            ),
        )
    configs = datalink.merge_existing_component_configs(configs)
    try:
        datalink.apply_data_link_with_retry(configs)
    except RetryError as e:
        raise e.__cause__ if e.__cause__ else e


def format_log_clustering_identity(bk_tenant_id: str, component: DataLinkResourceConfigBase) -> dict[str, str]:
    return {"tenant": bk_tenant_id, "namespace": component.namespace, "name": component.name}


def get_databus_sink_refs(databus_config: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not databus_config:
        return []
    return databus_config.get("spec", {}).get("sinks", [])


def result_only_configured(tenant: str, table_id: str) -> bool:
    return f"{tenant}/{table_id}" in settings.LOG_CLUSTERING_RESULT_ONLY_TABLES


def has_only_sink(databus: dict[str, Any], expected: dict[str, str]) -> bool:
    refs = get_databus_sink_refs(databus)
    return len(refs) == 1 and all(refs[0].get(key) == value for key, value in expected.items())


def result_only_databus(datalink: models.DataLink, sink: models.LogClusteringSinkConfig) -> dict[str, Any]:
    """Copy the effective Clean configuration once, using a separate consumer group."""
    original = get_log_clustering_databus(datalink)
    source = datalink.get_existing_component_config(original.kind, original.name, original.namespace) or {}
    spec = source.get("spec", {})
    raw = get_log_clustering_raw_sink(datalink)
    if (
        not raw
        or not has_only_sink(source, raw)
        or source.get("status", {}).get("phase") != DataLinkResourceStatus.OK.value
        or source.get("metadata", {}).get("annotations", {}).get("task_stopped") == "true"
    ):
        raise ValidationError("result_only requires a running Databus with its original ES sink")

    sources = spec.get("sources", [])
    transforms = spec.get("transforms", [])
    if (
        len(sources) != 1
        or sources[0].get("kind") != DataLinkKind.DATAID.value
        or sources[0].get("name") != (original.source_name or original.data_id_name)
        or len(transforms) != 1
        or transforms[0].get("kind") != "Clean"
    ):
        raise ValidationError("result_only requires an existing DataID and Clean transform")

    identity = f"{sink.bk_tenant_id}/{sink.namespace}/{sink.name}"
    consumer_group = f"bklog-clustering-{hashlib.sha256(identity.encode()).hexdigest()}"
    if consumer_group == spec.get("consumerGroup"):
        raise ValidationError("result_only cannot reuse the original consumer group")

    return {
        "kind": original.kind,
        "metadata": {
            "name": sink.name,
            "namespace": sink.namespace,
            **({"tenant": sink.bk_tenant_id} if settings.ENABLE_MULTI_TENANT_MODE else {}),
            "labels": {"bk_biz_id": str(sink.datalink_biz_ids.label_biz_id)},
        },
        "spec": {
            **{
                key: copy.deepcopy(spec[key])
                for key in ("sources", "transforms", "batch", "maintainers")
                if key in spec
            },
            "sinks": [sink.reference],
            "consumerGroup": consumer_group,
            "autoOffsetReset": "latest",
            "preferCluster": sink.runtime_cluster,
        },
    }


def reconcile_result_only(datalink: models.DataLink) -> str:
    """Use the latest stored intent for retries. Never apply or delete the source Databus."""
    from metadata.models.data_link.log_clustering import prepare_clustering_stores

    with transaction.atomic(using=DATABASE_CONNECTION_NAME):
        lock_log_clustering_datalink(datalink)
        sink = get_log_clustering_sink(datalink, for_update=True)
        if sink is None or not sink.result_only:
            raise ValidationError("independent clustering configuration was removed")
        remote = datalink.get_existing_component_config(DataLinkKind.DATABUS.value, sink.name, sink.namespace)
        if remote and not has_only_sink(remote, sink.reference):
            raise ValidationError("existing Databus does not belong to the result_only Sink")

        terminating = remote and remote.get("status", {}).get("phase") == "Terminating"
        if not sink.attached:
            if remote and not terminating:
                try:
                    api.bkdata.delete_data_link(
                        bk_tenant_id=sink.bk_tenant_id,
                        kind=DataLinkKind.get_choice_value(DataLinkKind.DATABUS.value),
                        name=sink.name,
                        namespace=sink.namespace,
                    )
                except BKAPIError as error:
                    if not datalink._is_remote_component_not_found(error):
                        raise
            return "detached_requested"

        if terminating:
            raise ValidationError("waiting for the previous result_only Databus to stop")

        # Keep the original rules and Kafka position on filter updates. Reopen
        # uses a new resource with the same name and consumer group.
        databus = None if remote else result_only_databus(datalink, sink)
        configs = prepare_clustering_stores(sink) + [sink.compose_config()]
        if databus:
            configs.append(databus)
        configs = datalink.merge_existing_component_configs(configs)
        try:
            datalink.apply_data_link_with_retry(configs)
        except RetryError as error:
            raise error.__cause__ if error.__cause__ else error
    return "databus" if databus else "sink_only"


def clustering_databus_identity(datalink, sink, databus=None) -> dict[str, str]:
    # The independent Databus shares the Sink name across kinds. Its identity
    # survives deletion, so reopen reuses the same consumer group.
    component = sink if sink.result_only else (databus or get_log_clustering_databus(datalink))
    return format_log_clustering_identity(datalink.bk_tenant_id, component)


def _source_ref(link, refs, kind):
    if len(refs) != 1:
        raise ValidationError(f"expected one {kind} reference on source databus")
    ref = refs[0]
    if ref.get("kind") != kind or ref.get("namespace") != link.namespace or not ref.get("name"):
        raise ValidationError(f"unexpected {kind} reference on source databus")
    if settings.ENABLE_MULTI_TENANT_MODE and ref.get("tenant", link.bk_tenant_id) != link.bk_tenant_id:
        raise ValidationError(f"unexpected tenant on {kind} reference")
    resource = link.get_existing_component_config(kind, ref["name"], link.namespace)
    if not resource:
        raise ValidationError(f"{kind}({ref['name']}) does not exist")
    return resource


def _field_rules(fields):
    # Consul 的 lite 模式会省略空选项及展示字段；只比较参与清洗的内容。
    normalized = []
    for field in fields:
        option = dict(field.get("option") or {})
        if (
            (field.get("alias_name") or field["field_name"]) == "dtEventTimeStamp"
            and not option.get("real_path")
            and not option.get("default_function")
            and option.get("es_type") == "date"
            and option.get("time_format") == "yyyy-MM-dd HH:mm:ss"
            and option.get("time_zone") == 0
            and option.get("timestamp_unit") is None
        ):
            option["timestamp_unit"] = "s"
        normalized.append(
            (
                field["field_name"],
                field.get("alias_name") or "",
                field.get("type") or field.get("field_type"),
                option,
                field.get("default_value"),
                bool(field.get("is_disabled")),
            )
        )
    return sorted(normalized, key=lambda field: field[:2])


def _clean_options(options):
    return {
        k: v
        for k, v in options.items()
        if k not in {"log_v4_data_link", "enable_log_v4_data_link", "time_field"}
        and k != models.ResultTableOption.OPTION_TRANSFER_TAKEOVER_GROUP
        and not (k in {"separator_configs", "separator_fields_remove", "etl_flat"} and not v)
    }


def _comparable_clean_rules(rules):
    # BKBase 回读会补齐算子的协议默认值。仅在比较时去掉这些值，保留保存时的声明。
    nullable = {
        "assign": {
            "desc",
            "fixed_value",
            "in_place_time_parsing",
            "input_type",
            "is_time_field",
            "time_fallback",
            "time_format",
        },
        "get": {"default", "missing_strategy"},
    }
    normalized = []
    for rule in rules:
        operator = rule["operator"].copy()
        operator_type = operator.get("type")
        for key in nullable.get(operator_type, ()):
            if operator.get(key) is None:
                operator.pop(key, None)
        if operator_type in {"split_str", "regex"} and operator.get("error_strategy") == "drop":
            del operator["error_strategy"]
        normalized.append({**rule, "operator": operator})
    return normalized


def _source_table(tenant, table_id, options):
    fields = models.ResultTableField.batch_get_fields([table_id], False, tenant).get(table_id, [])
    return {"table_id": table_id, "field_list": fields, "option": _clean_options(options)}


def _source_revision(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _source_storage_revision(tenant, table_id):
    scope = {"bk_tenant_id": tenant, "table_id": table_id}
    # 包含正常保存会重写的物理 ES 配置，以及决定参数生成的集群配置。
    storage = models.ESStorage.objects.filter(**scope).values().get()
    cluster = (
        models.ClusterInfo.objects.filter(bk_tenant_id=tenant, cluster_id=storage["storage_cluster_id"])
        .values("cluster_name", "cluster_type", "version", "custom_option")
        .get()
    )
    table = models.ResultTable.objects.filter(**scope).values("is_enable", "default_storage").get()
    return storage, cluster, table


def _check_dedicated_source(tenant, table_id, data_id):
    related = models.DataSourceResultTable.objects.filter(bk_tenant_id=tenant)
    if (
        related.filter(bk_data_id=data_id).exclude(table_id=table_id).exists()
        or related.filter(table_id=table_id).exclude(bk_data_id=data_id).exists()
    ):
        raise ValidationError("source is not dedicated to this table and DataID")


def resave_clustering_source(result_table, request, changes):
    """在普通保存的结果表写锁内校验聚类读取的源版本。"""
    tenant, table_id = result_table.bk_tenant_id, result_table.table_id
    data_id = request["data_id"]
    with transaction.atomic(using=DATABASE_CONNECTION_NAME):
        model = models.ResultTable.objects.select_for_update().get(pk=result_table.pk)
        source = clustering_source(tenant, table_id, data_id)
        if source.get("source_revision") != request["revision"] or not source.get("ready"):
            raise ValidationError("source cleaning or storage changed before save")
        if source["consumer"] == "transfer":
            ds = models.DataSource.objects.get(bk_tenant_id=tenant, bk_data_id=data_id)
            consumer_group = data_link_utils.compose_transfer_consumer_group(ds)
            if not consumer_group:
                raise ValidationError("Transfer consumer group is missing")
            models.ResultTableOption.objects.update_or_create(
                bk_tenant_id=tenant,
                table_id=table_id,
                name=models.ResultTableOption.OPTION_TRANSFER_TAKEOVER_GROUP,
                defaults={
                    "value": consumer_group,
                    "value_type": models.ResultTableOption.TYPE_STRING,
                    "creator": "system",
                },
            )
        model.modify(**changes)


def clustering_source(tenant, table_id, data_id, inspect_rules=True):
    """确认当前源消费者，并返回构造 Clean 所需的清洗字段；不返回 shipper 或连接配置。"""
    scope = {"bk_tenant_id": tenant, "table_id": table_id}
    if not models.DataSourceResultTable.objects.filter(**scope, bk_data_id=data_id).exists():
        raise ValidationError("collector DataID does not own this table")
    relations = set(
        models.BkBaseResultTable.objects.filter(bk_tenant_id=tenant, monitor_table_id=table_id)
        .exclude(data_link_name="")
        .values_list("data_link_name", flat=True)
    )
    if len(relations) > 1:
        raise ValidationError("source table belongs to multiple V4 data links")
    if not relations:
        source = models.DataSource.objects.get(bk_tenant_id=tenant, bk_data_id=data_id)
        if source.can_refresh_consul_and_gse():
            if inspect_rules and result_only_configured(tenant, table_id):
                raise ValidationError("independent clustering requires an already prepared V4 Clean source")
            if not models.DataBusConfig.objects.filter(
                bk_tenant_id=tenant, namespace="bklog", bk_data_id=data_id
            ).exists():
                # 手迁任务使用 l_<DataID>，本地镜像未同步时也不能把它当 Transfer。
                probe = models.DataLink(bk_tenant_id=tenant, namespace="bklog")
                if not probe.get_existing_component_config(DataLinkKind.DATABUS.value, f"l_{data_id}", "bklog"):
                    if not inspect_rules:
                        return {"consumer": "transfer"}
                    # 切换消费权作用于整个 DataID，只能对独占的源表执行。
                    _check_dedicated_source(tenant, table_id, data_id)
                    options = models.ResultTableOption.batch_result_table_option([table_id], tenant).get(table_id, {})
                    table = _source_table(tenant, table_id, options)
                    return {
                        "consumer": "transfer",
                        "ready": True,
                        "prepared": False,
                        "result_table": table,
                        "source_revision": _source_revision(
                            "transfer", tenant, data_id, table, options, _source_storage_revision(tenant, table_id)
                        ),
                    }
        raise ValidationError("V4 source relation is incomplete")
    link = get_log_clustering_datalink(tenant, table_id, check_storage=False)
    if link.namespace != "bklog" or link.bk_data_id != data_id or link.table_ids != [table_id]:
        raise ValidationError("V4 source is not dedicated to this table and DataID")
    bus = get_log_clustering_databus(link)
    remote = link.get_existing_component_config(bus.kind, bus.name, bus.namespace)
    if not remote:
        raise ValidationError("source databus does not exist")
    spec = remote["spec"]
    data = _source_ref(link, spec["sources"], DataLinkKind.DATAID.value)
    if str(data["spec"].get("predefined", {}).get("dataId")) != str(data_id):
        raise ValidationError("source databus consumes a different DataID")
    if not inspect_rules:
        return {"consumer": "v4"}
    # 已有 Databus 时，确认当前消费权已完成切换。
    if not models.DataSource.objects.filter(
        bk_tenant_id=tenant, bk_data_id=data_id, created_from=DataIdCreatedFromSystem.BKDATA.value
    ).exists():
        raise ValidationError("source consumer ownership is not confirmed for V4")
    if str(remote.get("metadata", {}).get("annotations", {}).get("task_stopped", "")).lower() == "true":
        raise ValidationError("source databus is stopped")

    if (spec.get("consumerGroup") or "") != (bus.consumer_group or ""):
        raise ValidationError("source consumer group differs from metadata")
    binding = _source_ref(link, spec["sinks"], DataLinkKind.ESSTORAGEBINDING.value)
    raw = get_log_clustering_raw_sink(link)
    if not raw or raw["name"] != binding["metadata"]["name"]:
        raise ValidationError("source ES binding differs from metadata")
    es = models.ESStorage.objects.get(**scope)
    storage = binding["spec"]
    alias = storage.get("write_alias", {}).get("TimeBased", {})
    if (
        storage["storage"]["name"] != es.storage_cluster.cluster_name
        or alias.get("format") != "write_%Y%m%d_" + table_id.replace(".", "_")
        or alias.get("timezone") != es.time_zone
    ):
        raise ValidationError("source ES storage or write alias differs from metadata")
    if remote.get("status", {}).get("phase") != "Ok" or binding.get("status", {}).get("phase") != "Ok":
        return {"consumer": "v4", "ready": False}
    transforms = spec["transforms"]
    if len(transforms) != 1 or transforms[0]["kind"] not in {"Clean", "TransferAdaptor"}:
        raise ValidationError("unsupported source databus transforms")
    transform = transforms[0]
    store = {
        "unique_field_list": storage["unique_field_list"],
        "timezone": es.time_zone,
        "json_field_list": storage.get("json_field_list", []),
    }
    options = models.ResultTableOption.batch_result_table_option([table_id], bk_tenant_id=tenant)[table_id]
    takeover_group = options.get(models.ResultTableOption.OPTION_TRANSFER_TAKEOVER_GROUP)
    if takeover_group and spec.get("consumerGroup") != takeover_group:
        raise ValidationError("Databus has not joined the Transfer consumer group")
    saved = options.get("log_v4_data_link") or {}
    if isinstance(saved, str):
        saved = json.loads(saved)
    if saved.get("doris_storage_config"):
        raise ValidationError("source has another configured storage")
    if saved.get("es_storage_config"):
        existing = LogV4DataLinkOption.ESStorageConfig(**saved["es_storage_config"])
        if (
            existing.unique_field_list != store["unique_field_list"]
            or existing.json_field_list != store["json_field_list"]
        ):
            raise ValidationError("configured ES keys or JSON fields differ from source binding")
        # compose_log_configs 从 ESStorage 读取写别名时区。保留 option 中已有的时区。
        store["timezone"] = existing.timezone
    if transform["kind"] == "Clean":
        if transform.get("filter_rules", "True") != "True" or transform.get("context_map", {}) != {
            "use_default_value": "__parse_failure"
        }:
            raise ValidationError("source Clean uses a custom filter or context")
        option = {"clean_rules": transform["rules"], "es_storage_config": store}
        comparable_rules = _comparable_clean_rules(option["clean_rules"])
        comparable_saved = saved
        if saved.get("clean_rules"):
            saved_rules = _comparable_clean_rules(saved["clean_rules"])
            if saved_rules != comparable_rules:
                raise ValidationError("source Clean rules differ from the configured rules")
            comparable_saved = {**saved, "clean_rules": saved_rules}
        ready = (
            options.get("enable_log_v4_data_link") is True
            and saved
            and LogV4DataLinkOption(**comparable_saved)
            == LogV4DataLinkOption(**{**option, "clean_rules": comparable_rules})
        )
        result = {"consumer": "v4", "ready": True, "prepared": bool(ready), "option": option}
    else:
        tables = transform["result_table_list"]
        if len(tables) != 1 or tables[0]["result_table"] != table_id:
            raise ValidationError("TransferAdaptor does not uniquely select the source table")
        active = tables[0]
        consul_fields = models.ResultTableField.batch_get_fields([table_id], True, tenant)[table_id]
        if (
            _field_rules(active["field_list"]) != _field_rules(consul_fields)
            or _clean_options(active["option"]) != _clean_options(options)
            or active["option"].get("time_field", {"name": "dtEventTimeStamp", "type": "date", "unit": "millisecond"})
            != options.get("time_field", {"name": "dtEventTimeStamp", "type": "date", "unit": "millisecond"})
            or store["unique_field_list"] != options.get("es_unique_field_list")
        ):
            raise ValidationError("active TransferAdaptor fields, cleaning options or ES keys differ from metadata")
        result = {
            "consumer": "v4",
            "ready": True,
            "prepared": False,
            "es_storage_config": store,
            "result_table": _source_table(tenant, table_id, options),
            "es_version": es.storage_cluster.version,
        }
    if takeover_group:
        result["transfer_cleanup_pending"] = True
    sink = get_log_clustering_sink(link)
    independent = sink.result_only if sink else result_only_configured(tenant, table_id)
    if independent and (not result.get("prepared") or result.get("transfer_cleanup_pending")):
        raise ValidationError("independent clustering requires an already prepared V4 Clean source")
    result["source_revision"] = _source_revision(
        bus.name, spec, storage, options, result, _source_storage_revision(tenant, table_id)
    )
    return result


def prepare_clustering_source(tenant, table_id, data_id, revision, option):
    link = get_log_clustering_datalink(tenant, table_id, check_storage=False)
    with transaction.atomic(using=DATABASE_CONNECTION_NAME):
        models.ResultTable.objects.select_for_update().get(bk_tenant_id=tenant, table_id=table_id)
        lock_log_clustering_datalink(link)
        source = clustering_source(tenant, table_id, data_id)
        if source.get("prepared") and not source.get("transfer_cleanup_pending"):
            return {"prepared": True}
        if not source.get("ready") or source["source_revision"] != revision:
            raise ValidationError("source databus changed during preparation")
        if source.get("prepared"):
            _check_dedicated_source(tenant, table_id, data_id)
            models.DataSource.objects.get(bk_tenant_id=tenant, bk_data_id=data_id).delete_consul_config()
            models.ResultTableOption.objects.filter(
                bk_tenant_id=tenant,
                table_id=table_id,
                name=models.ResultTableOption.OPTION_TRANSFER_TAKEOVER_GROUP,
            ).delete()
            return {"prepared": True}
        validated = LogV4DataLinkOption(**option)
        expected = source.get("option")
        if validated.doris_storage_config or not validated.es_storage_config or expected != option:
            raise ValidationError("source storage or Clean rules changed")
        current = (
            models.ResultTableOption.objects.select_for_update()
            .filter(bk_tenant_id=tenant, table_id=table_id, name="log_v4_data_link")
            .first()
        )
        if current:
            current_rules = json.loads(current.value).get("clean_rules")
            if current_rules:
                if _comparable_clean_rules(current_rules) != _comparable_clean_rules(option["clean_rules"]):
                    raise ValidationError("proposed Clean differs from configured rules")
                option = {**option, "clean_rules": current_rules}
        for name, value in {"log_v4_data_link": option, "enable_log_v4_data_link": True}.items():
            encoded, value_type = models.ResultTableOption._parse_value(value)
            models.ResultTableOption.objects.update_or_create(
                bk_tenant_id=tenant,
                table_id=table_id,
                name=name,
                defaults={"value": encoded, "value_type": value_type, "creator": "system"},
            )
    return {"prepared": False}


class SetLogClusteringConfigResource(Resource):
    """
    保存日志聚类绑定并下发 LogClusteringSink

    Databus 尚未引用聚类 Sink 时（首次接入、关闭后重新保存）按日志链路完整下发；
    已引用时只下发聚类 Sink，过滤规则等绑定变更不重复下发 Databus；raw_sink 无法唯一确定时仍按日志链路完整下发。
    下发失败时调用方重试同一请求即可。
    过滤更新由 BKBase 内部完成交接，调用方无需先执行排空动作；本接口不代表 Runtime 已采用新配置。
    """

    class RequestSerializer(serializers.Serializer):
        bk_tenant_id = TenantIdField(label="租户ID")
        table_id = serializers.CharField(label="监控结果表ID")
        # 由调用方按 BKBase LogClusteringSink 协议组装，metadata 原样保存和下发。
        binding = serializers.DictField(label="聚类绑定配置")
        kafka_cluster_id = serializers.IntegerField(label="源日志 Kafka 集群 ID", min_value=1)
        runtime_cluster = LogClusteringResourceRefSerializer(label="专用 Databus 集群")
        recovery_resource = LogClusteringResourceRefSerializer(label="结果关联存储资源", required=False)
        result_mode = serializers.ChoiceField(choices=RESULT_MODES, required=False)
        pattern_store = LogClusteringStoreSerializer(label="Pattern 表")
        result_store = LogClusteringStoreSerializer(label="独立聚类结果表", required=False)

        def validate(self, attrs):
            if not attrs["binding"].get("index_id"):
                raise ValidationError({"binding": "index_id is required"})
            if attrs.get("result_mode") == "append" and not attrs.get("result_store"):
                raise ValidationError({"result_store": "required when result_mode is append"})
            references = [("runtime_cluster", attrs["runtime_cluster"], "DatabusCluster")]
            if "recovery_resource" in attrs:
                references.append(("recovery_resource", attrs["recovery_resource"], "ElasticSearch"))
            for field, ref, kind in references:
                if ref["kind"] != kind:
                    raise ValidationError({field: f"kind must be {kind}"})
                if ref.get("tenant", attrs["bk_tenant_id"]) != attrs["bk_tenant_id"]:
                    raise ValidationError({field: "cross-tenant resource reference is not allowed"})
                if settings.ENABLE_MULTI_TENANT_MODE:
                    ref.setdefault("tenant", attrs["bk_tenant_id"])
            return attrs

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_tenant_id = validated_request_data["bk_tenant_id"]
        table_id = validated_request_data["table_id"]
        datalink = get_log_clustering_datalink(bk_tenant_id, table_id)
        kafka_resource = get_log_kafka_channel(datalink, validated_request_data["kafka_cluster_id"])
        config_fields = {
            "binding": validated_request_data["binding"],
            "kafka_resource": kafka_resource,
            "runtime_cluster": validated_request_data["runtime_cluster"],
            "recovery_resource": validated_request_data.get("recovery_resource", {}),
        }

        databus = get_log_clustering_databus(datalink)
        dsrt = models.DataSourceResultTable.objects.filter(bk_tenant_id=bk_tenant_id, table_id=table_id).last()
        if dsrt is None:
            raise ValidationError(f"table_id({table_id}) related datasource not found")

        with transaction.atomic(using=DATABASE_CONNECTION_NAME):
            lock_log_clustering_datalink(datalink)
            sink = get_log_clustering_sink(datalink, for_update=True)
            independent = sink.result_only if sink else result_only_configured(bk_tenant_id, table_id)
            requested_mode = validated_request_data.get("result_mode")
            if independent and requested_mode != "append" and (requested_mode is not None or sink is None):
                raise ValidationError({"result_mode": "independent clustering requires append"})
            if sink is None:
                sink = data_link_utils.create_resource_with_random_name(
                    models.LogClusteringSinkConfig,
                    DataLinkNameScene.LOG_CLUSTERING_SINK,
                    dsrt.bk_data_id,
                    bk_tenant_id=bk_tenant_id,
                    namespace=datalink.namespace,
                    data_link_name=datalink.data_link_name,
                    bk_biz_id=databus.bk_biz_id,
                    table_id=table_id,
                )
            mode = requested_mode or sink.result.get("mode") or "update_original"
            result = {"mode": "result_only" if independent else mode}
            if independent or mode == "append":
                result_store = validated_request_data.get("result_store") or {
                    key: sink.result[key] for key in ("table_id", "cluster_id") if key in sink.result
                }
                if not result_store:
                    raise ValidationError({"result_store": "required when result_mode is append"})
                if (
                    independent
                    and sink.result
                    and any(sink.result.get(key) != value for key, value in result_store.items())
                ):
                    raise ValidationError({"result_store": "independent clustering cannot change its result target"})
                # 同一结果表的已登记引用由准备存储时按当前集群覆盖
                result = {**sink.result, **result_store, **result}
            pattern_store = validated_request_data["pattern_store"]
            if (
                independent
                and sink.pattern_store
                and any(sink.pattern_store.get(key) != value for key, value in pattern_store.items())
            ):
                raise ValidationError({"pattern_store": "independent clustering cannot change its Pattern target"})
            sink.result = result
            sink.pattern_store = {**sink.pattern_store, **pattern_store}
            if independent:
                from metadata.models.data_link.log_clustering import validate_result_only_targets

                validate_result_only_targets(sink)
            for field, value in config_fields.items():
                setattr(sink, field, value)
            sink.attached = True
            sink.save()

        if sink.result_only:
            applied_scope = reconcile_result_only(datalink)
            return {
                "attached": sink.attached,
                "applied_scope": applied_scope,
                "sink": format_log_clustering_identity(bk_tenant_id, sink),
                "databus": clustering_databus_identity(datalink, sink, databus),
            }

        # 本地绑定先提交；下发失败时调用方重试同一请求，按远端 Databus 实际引用情况重新下发
        remote_databus = datalink.get_existing_component_config(
            DataLinkKind.DATABUS.value, databus.name, databus.namespace
        )
        raw_sink = get_log_clustering_raw_sink(datalink)
        if (
            raw_sink
            and is_databus_referencing_sink(remote_databus, sink)
            and all(
                (remote_databus["spec"].get("preferCluster") or {}).get(key, bk_tenant_id)
                == sink.runtime_cluster.get(key, bk_tenant_id)
                for key in ("kind", "namespace", "name", "tenant")
            )
        ):
            apply_log_clustering_sink_only(datalink, sink, raw_sink)
            applied_scope = "sink_only"
        else:
            apply_log_datalink(bk_tenant_id=bk_tenant_id, table_id=table_id)
            applied_scope = "datalink"

        logger.info(
            "SetLogClusteringConfigResource: table_id->[%s] sink->[%s] applied_scope->[%s]",
            table_id,
            sink.name,
            applied_scope,
        )
        return {
            "attached": sink.attached,
            "applied_scope": applied_scope,
            "sink": format_log_clustering_identity(bk_tenant_id, sink),
            "databus": format_log_clustering_identity(bk_tenant_id, databus),
        }


def apply_clustering_enabled(datalink, sink, enabled: bool) -> None:
    remote_sink = datalink.get_existing_component_config(sink.kind, sink.name, sink.namespace)
    if remote_sink is None:
        raise ValidationError(f"log clustering sink({sink.name}) does not exist in BKBase")
    # 保留完整远端配置，只更新开关；不把 status 等运行态写回，也不重下发 Databus。
    config = {key: copy.deepcopy(remote_sink[key]) for key in ("kind", "metadata", "spec")}
    config["spec"]["clustering"]["enabled"] = enabled
    try:
        datalink.apply_data_link_with_retry([config])
    except RetryError as error:
        raise error.__cause__ if error.__cause__ else error


class OperateLogClusteringResource(Resource):
    """
    执行日志聚类控制动作

    disable/enable 通过原资源 apply 修改 spec.clustering.enabled；
    detach/attach 是 metadata 内部动作：切换 Databus 是否引用聚类 Sink 后完整下发日志链路，
    detach 即恢复原存储绑定，调用方应先确认 disable 收尾完成。动作只表示请求已提交，
    实际收尾、解绑结果需通过状态接口回读。模型更新、Worker 维护不调用这些业务动作。
    动作失败时调用方重试同一动作即可。
    """

    class RequestSerializer(serializers.Serializer):
        bk_tenant_id = TenantIdField(label="租户ID")
        table_id = serializers.CharField(label="监控结果表ID")
        action = serializers.ChoiceField(
            label="动作", choices=[*CLUSTERING_ENABLE_ACTIONS, *SINK_REFERENCE_ACTIONS, "prepare_source"]
        )

        source_data_id = serializers.IntegerField(min_value=1, required=False)
        source_revision = serializers.CharField(required=False)
        source_option = serializers.DictField(required=False)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_tenant_id = validated_request_data["bk_tenant_id"]
        table_id = validated_request_data["table_id"]
        action = validated_request_data["action"]
        if action == "prepare_source":
            for key in ("source_data_id", "source_revision", "source_option"):
                if key not in validated_request_data:
                    raise ValidationError({key: "required for source preparation"})
            return prepare_clustering_source(
                bk_tenant_id,
                table_id,
                validated_request_data["source_data_id"],
                validated_request_data["source_revision"],
                validated_request_data["source_option"],
            )

        datalink = get_log_clustering_datalink(bk_tenant_id, table_id)

        with transaction.atomic(using=DATABASE_CONNECTION_NAME):
            lock_log_clustering_datalink(datalink)
            sink = get_log_clustering_sink(datalink, for_update=True)
            if sink is None:
                raise ValidationError(f"table_id({table_id}) has no log clustering config")
            if action in SINK_REFERENCE_ACTIONS:
                sink.attached = SINK_REFERENCE_ACTIONS[action]
                sink.save()
            elif sink.result_only:
                # 与独立 Databus 下发串行，避免配置更新覆盖刚提交的开关。
                apply_clustering_enabled(datalink, sink, CLUSTERING_ENABLE_ACTIONS[action])

        if action in SINK_REFERENCE_ACTIONS:
            if sink.result_only:
                reconcile_result_only(datalink)
            else:
                apply_log_datalink(bk_tenant_id=bk_tenant_id, table_id=table_id)
        elif not sink.result_only:
            apply_clustering_enabled(datalink, sink, CLUSTERING_ENABLE_ACTIONS[action])

        logger.info("OperateLogClusteringResource: table_id->[%s] sink->[%s] action->[%s]", table_id, sink.name, action)
        return {
            "action": action,
            "attached": sink.attached,
        }


class GetLogClusteringStatusResource(Resource):
    """
    查询日志聚类链路状态

    按 BKBase 回读的聚类 Sink 与 Databus 汇总链路是否就绪、是否已恢复原存储绑定。
    远端查询失败不影响其他字段返回，错误记录在 errors 中。
    """

    class RequestSerializer(serializers.Serializer):
        bk_tenant_id = TenantIdField(label="租户ID")
        table_id = serializers.CharField(label="监控结果表ID")

        source_data_id = serializers.IntegerField(min_value=1, required=False)
        inspect_rules = serializers.BooleanField(default=False)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_tenant_id = validated_request_data["bk_tenant_id"]
        table_id = validated_request_data["table_id"]

        if "source_data_id" in validated_request_data:
            return clustering_source(
                bk_tenant_id,
                table_id,
                validated_request_data["source_data_id"],
                validated_request_data.get("inspect_rules", False),
            )

        datalink = get_log_clustering_datalink(bk_tenant_id, table_id, check_storage=False)
        sink = get_log_clustering_sink(datalink)
        if sink is None:
            return {"configured": False}
        databus = clustering_databus_identity(datalink, sink)

        errors: list[dict[str, Any]] = []

        def fetch(source: str, func):
            try:
                return func()
            except Exception as e:  # pylint: disable=broad-except
                logger.warning(
                    "GetLogClusteringStatusResource: table_id->[%s] fetch %s failed, error_type->[%s]",
                    table_id,
                    source,
                    type(e).__name__,
                )
                errors.append({"source": source, "message": "failed to fetch BKBase resource"})
                return None

        sink_resource = (
            fetch("sink_resource", lambda: datalink.get_existing_component_config(sink.kind, sink.name, sink.namespace))
            or {}
        )
        databus_resource = (
            fetch(
                "databus_resource",
                lambda: datalink.get_existing_component_config(
                    DataLinkKind.DATABUS.value, databus["name"], databus["namespace"]
                ),
            )
            or {}
        )
        sink_phase = (sink_resource.get("status") or {}).get("phase")
        databus_ok = (databus_resource.get("status") or {}).get("phase") == DataLinkResourceStatus.OK.value
        sink_referenced = is_databus_referencing_sink(databus_resource, sink)
        if sink.result_only:
            detached = not sink.attached and not databus_resource and not errors
        else:
            raw_sink = get_log_clustering_raw_sink(datalink)
            raw_sink_referenced = bool(raw_sink) and any(
                ref.get("kind") == raw_sink["kind"] and ref.get("name") == raw_sink["name"]
                for ref in get_databus_sink_refs(databus_resource)
            )
            detached = raw_sink_referenced and not sink_referenced and databus_ok

        result = {
            "configured": True,
            "attached": sink.attached,
            "sink": format_log_clustering_identity(bk_tenant_id, sink),
            "databus": databus,
            "enabled": ((sink_resource.get("spec") or {}).get("clustering") or {}).get("enabled"),
            "sink_phase": sink_phase,
            # Databus 已引用聚类 Sink，且两者均为 Ok
            "ready": (
                (not sink.result_only or sink.attached)
                and sink_referenced
                and databus_ok
                and sink_phase == DataLinkResourceStatus.OK.value
            ),
            "detached": detached,
            "clustering_status": parse_clustering_status(sink_resource),
            "errors": errors,
        }
        return result


def parse_clustering_status(sink_resource: dict[str, Any]) -> dict[str, Any] | None:
    """旧版 BKBase 在 status.message 中返回 JSON 进度，仅停用收尾使用；普通文本返回 None。"""
    message = (sink_resource.get("status") or {}).get("message")
    try:
        progress = json.loads(message) if message else None
    except (ValueError, TypeError):
        return None
    return progress if isinstance(progress, dict) else None

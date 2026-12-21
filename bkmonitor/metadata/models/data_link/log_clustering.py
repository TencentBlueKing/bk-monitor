"""聚类 Pattern 结果表注册及存储历史，复用 metadata 的实体表和资源配置。"""

import json
import logging
import re
from typing import NamedTuple

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from metadata.config import DATABASE_CONNECTION_NAME

logger = logging.getLogger("metadata")

PATTERN_FIELDS = {
    "index_set_id": "string",
    "distance_threshold": "string",
    "signature": "string",
    "pattern": "string",
    "pattern_hash": "string",
    "task_id": "string",
    "generation": "long",
    "publish_revision": "long",
    "dtEventTimeStamp": "long",
}
PATTERN_KEYS = ["index_set_id", "distance_threshold", "signature"]

_GROUP_CLUSTERING_ROUTE_PATTERN = re.compile(
    r"^bklog_index_set_(?P<group_id>\d+)_c_(?P<child_id>\d+)_(?P<kind>pattern|clustered)\.__default__$"
)
_SINGLE_CLUSTERING_ROUTE_PATTERN = re.compile(
    r"^bklog_index_set_(?P<child_id>\d+)_(?P<kind>pattern|clustered)\.__default__$"
)


class ClusteringVirtualTableId(NamedTuple):
    group_id: str | None
    child_id: str
    kind: str


def parse_clustering_virtual_table_id(table_id: str) -> ClusteringVirtualTableId | None:
    """解析日志聚类虚拟表名，区分单集表与父组聚合表。"""
    if not table_id or len(table_id) > 128:
        return None
    match = _GROUP_CLUSTERING_ROUTE_PATTERN.fullmatch(table_id)
    if match:
        return ClusteringVirtualTableId(
            group_id=match.group("group_id"), child_id=match.group("child_id"), kind=match.group("kind")
        )
    match = _SINGLE_CLUSTERING_ROUTE_PATTERN.fullmatch(table_id)
    if match:
        return ClusteringVirtualTableId(group_id=None, child_id=match.group("child_id"), kind=match.group("kind"))
    return None


def clustering_route_origin(sink, kind: str) -> str:
    """按路由类型获取当前聚类对应的物理结果表。"""
    if kind == "pattern":
        return (sink.pattern_store or {}).get("table_id") or ""
    if kind == "clustered":
        result = sink.result or {}
        if result.get("mode") == "append":
            return result.get("table_id") or ""
        return sink.table_id or ""
    return ""


def clustering_routes(sink):
    """只跟随当前聚类的虚拟表，普通检索和第三方路由由原调用方维护。"""
    prefix = f"bklog_index_set_{sink.binding['index_id']}"
    return {
        f"{prefix}_pattern.__default__": clustering_route_origin(sink, "pattern"),
        f"{prefix}_clustered.__default__": clustering_route_origin(sink, "clustered"),
    }


def active_clustering_route_table_ids(sink) -> list[str]:
    """当前租户下该 Sink 应维护的启用单集表及父组表，仅保留与子集及来源一致的虚拟表。"""
    from metadata import models

    index_id = str((sink.binding or {}).get("index_id") or "")
    if not index_id.isdigit():
        return []
    origins_by_kind = {
        kind: origin
        for kind in ("pattern", "clustered")
        if (origin := clustering_route_origin(sink, kind))
    }
    if not origins_by_kind:
        return []

    storages = models.ESStorage.objects.filter(
        bk_tenant_id=sink.bk_tenant_id, origin_table_id__in=set(origins_by_kind.values())
    ).values_list("table_id", "origin_table_id")
    candidates = set()
    for table_id, origin_table_id in storages:
        parsed = parse_clustering_virtual_table_id(table_id)
        if not parsed or parsed.child_id != index_id:
            continue
        if origins_by_kind.get(parsed.kind) != origin_table_id:
            continue
        candidates.add(table_id)
    if not candidates:
        return []

    enabled_table_ids = set(
        models.ResultTable.objects.filter(
            bk_tenant_id=sink.bk_tenant_id,
            table_id__in=candidates,
            is_enable=True,
            is_deleted=False,
        ).values_list("table_id", flat=True)
    )
    return sorted(candidates & enabled_table_ids)


def _sync_clustering_routes(sink, cluster_id):
    from metadata import models

    table_ids = active_clustering_route_table_ids(sink)
    if not table_ids:
        return
    with transaction.atomic(using=DATABASE_CONNECTION_NAME):
        models.ESStorage.objects.filter(
            bk_tenant_id=sink.bk_tenant_id, table_id__in=table_ids
        ).update(storage_cluster_id=cluster_id)
        models.LogClusteringSinkConfig.objects.filter(
            bk_tenant_id=sink.bk_tenant_id, pk=sink.pk
        ).update(route_sync_pending=True, route_sync_version=F("route_sync_version") + 1)
        sink.refresh_from_db(fields=["route_sync_pending", "route_sync_version"])
    transaction.on_commit(
        lambda: _enqueue_clustering_routes_for_sink(sink.bk_tenant_id, sink.pk), using=DATABASE_CONNECTION_NAME
    )


def _enqueue_clustering_routes_for_sink(tenant, sink_pk):
    """切群已提交，异步任务会按最新版本重新选取活跃路由并确认发布。"""
    try:
        from metadata.task.tasks import publish_clustering_routes_for_sink

        publish_clustering_routes_for_sink.apply_async(args=(tenant, sink_pk), retry=False)
    except Exception:
        logger.exception("enqueue clustering routes failed, tenant=%s sink_pk=%s", tenant, sink_pk)


def _enqueue_clustering_routes(tenant, routes):
    """兼容旧补发入口，任务只携带表名，重试时重新取数。"""
    try:
        from metadata.task.tasks import retry_clustering_routes

        retry_clustering_routes.apply_async(args=(tenant, routes), retry=False)
    except Exception:
        logger.exception("enqueue clustering routes failed, tenant=%s routes=%s", tenant, routes)


def publish_clustering_routes_for_sink(bk_tenant_id: str, sink_pk: int) -> None:
    """按 Sink 当前版本发布活跃路由，仅当版本未变化时确认待补发标记。"""
    from metadata import models
    from metadata.models.space.space_table_id_redis import SpaceTableIDRedis

    sink = models.LogClusteringSinkConfig.objects.filter(bk_tenant_id=bk_tenant_id, pk=sink_pk).first()
    if not sink or not sink.route_sync_pending:
        return
    version = sink.route_sync_version
    table_ids = active_clustering_route_table_ids(sink)
    if not table_ids:
        current = models.LogClusteringSinkConfig.objects.filter(bk_tenant_id=bk_tenant_id, pk=sink_pk).first()
        if not current or current.route_sync_version != version:
            return
        table_ids = active_clustering_route_table_ids(current)
        if not table_ids:
            # 空列表不触发全租户刷新，仅确认当前版本确实没有活跃表。
            models.LogClusteringSinkConfig.objects.filter(
                bk_tenant_id=bk_tenant_id,
                pk=sink_pk,
                route_sync_pending=True,
                route_sync_version=version,
            ).update(route_sync_pending=False)
            return
    SpaceTableIDRedis().push_clustering_routes(bk_tenant_id, table_ids)
    models.LogClusteringSinkConfig.objects.filter(
        bk_tenant_id=bk_tenant_id,
        pk=sink_pk,
        route_sync_pending=True,
        route_sync_version=version,
    ).update(route_sync_pending=False)


RESULT_FIELDS = {
    "__log_signature": "string",
    "__log_cluster_publish_revision": "long",
}


def register_result_fields(table_id, tenant):
    """登记 BKBase 回写的聚类字段，不覆盖业务字段选项；查询别名由日志平台随路由下发。"""
    from metadata import models

    for field, kind in RESULT_FIELDS.items():
        models.ResultTableField.objects.update_or_create(
            bk_tenant_id=tenant,
            table_id=table_id,
            field_name=field,
            defaults={
                "field_type": "int" if kind == "long" else kind,
                "tag": "dimension",
                "is_config_by_user": True,
                "creator": "system",
                "last_modify_user": "system",
            },
        )
        models.ResultTableFieldOption.objects.update_or_create(
            table_id=table_id,
            field_name=field,
            name="es_type",
            bk_tenant_id=tenant,
            defaults={"value": "long" if kind == "long" else "keyword", "value_type": "string", "creator": "system"},
        )


def _derived_index_settings(source, cluster):
    """索引级 ignore_above 从 ES 8.16 开始支持，字段映射不受影响。"""
    options = json.loads(source.index_settings or "{}")
    version = re.fullmatch(r"(\d+)(?:\.(\d+)(?:\.\d+)?)?(?:-SNAPSHOT)?", cluster.version or "")
    if version and tuple(map(int, version.groups("0"))) >= (8, 16):
        return options

    def remove_option(node, path):
        key, *rest = path
        if not rest:
            node.pop(key, None)
        elif isinstance(node.get(key), dict):
            remove_option(node[key], rest)
            if not node[key]:
                node.pop(key)

    for path in (
        ("index.mapping.ignore_above",),
        ("mapping.ignore_above",),
        ("index.mapping", "ignore_above"),
        ("mapping", "ignore_above"),
        ("index", "mapping.ignore_above"),
        ("index", "mapping", "ignore_above"),
    ):
        remove_option(options, path)
    return options


def prepare_clustering_stores(sink, source=None):
    """完整下发与 Sink 单独重试都从原表读取同一份当前存储，忽略历史请求中的集群。"""
    from metadata import models
    from metadata.models.data_link.utils import generate_result_table_field_list

    if not (sink.pattern_store or {}).get("table_id"):
        raise ValueError(f"log clustering sink({sink.name}) pattern storage is not declared")
    if source is None:
        source = models.ESStorage.objects.get(bk_tenant_id=sink.bk_tenant_id, table_id=sink.table_id)
    cluster = models.ClusterInfo.objects.get(
        bk_tenant_id=sink.bk_tenant_id, cluster_id=source.storage_cluster_id, cluster_type=models.ClusterInfo.TYPE_ES
    )
    sink.pattern_store = {**sink.pattern_store, "cluster_id": cluster.cluster_id}
    configs, refs = _prepare_store(sink, "pattern", PATTERN_FIELDS, sink.pattern_store, source, cluster)
    sink.pattern_store = {**sink.pattern_store, **refs}
    if sink.result.get("mode") == "append":
        from metadata.models.result_table import LogV4DataLinkOption

        option = models.ResultTableOption.objects.get(
            bk_tenant_id=sink.bk_tenant_id,
            table_id=sink.table_id,
            name=models.ResultTableOption.OPTION_V4_LOG_DATA_LINK,
        )
        es_config = LogV4DataLinkOption(**json.loads(option.value)).es_storage_config
        fields = {
            field["field_name"]: field["field_type"]
            for field in generate_result_table_field_list(
                sink.table_id, sink.bk_tenant_id, unique_field_list=es_config.unique_field_list
            )
        }
        fields.update(RESULT_FIELDS)
        sink.result = {**sink.result, "cluster_id": cluster.cluster_id}
        result_configs, result_refs = _prepare_store(
            sink, "clustered", fields, sink.result, source, cluster, es_config=es_config
        )
        sink.result = {**sink.result, **result_refs}
        configs.extend(result_configs)
    else:
        register_result_fields(sink.table_id, sink.bk_tenant_id)
        if source.update_index_and_aliases(ahead_time=0, strict=True) is False:
            raise RuntimeError(f"{sink.table_id} ES 索引或写别名未准备完成")
    sink.save(update_fields=["pattern_store", "result"])
    _sync_clustering_routes(sink, cluster.cluster_id)
    return configs


def _is_valid_es_binding_name(binding_name, base_name):
    """校验 Binding 名称为固定名或历史 ``{base_name}_{cluster_id}`` 格式。"""
    if not binding_name:
        return False
    if binding_name == base_name:
        return True
    prefix = f"{base_name}_"
    if not binding_name.startswith(prefix):
        return False
    suffix = binding_name[len(prefix) :]
    return suffix.isascii() and suffix.isdigit()


def _resolve_es_binding_name(tenant, namespace, name, table_id, target):
    """解析聚类表的 ESStorageBinding 名称：优先沿用本表最早绑定名，新建使用固定名。

    BKBase 会校验聚类任务关联的 ES Binding 身份，切换 ES 集群时必须原地更新同一 Binding 的
    storage 配置而非按 cluster_id 换名；同时兼容存量已建成的 ``{name}_{cluster_id}`` 绑定名。
    优先取本表最早落库的 Binding，使旧代码切集群失败并已改写 target 引用的存量配置重新保存即可恢复。
    """
    from metadata import models

    declared_name = (target.get("es_binding") or {}).get("name")
    existing_binding = (
        models.ESStorageBindingConfig.objects.filter(
            bk_tenant_id=tenant,
            namespace=namespace,
            data_link_name=name,
            table_id=table_id,
        )
        .order_by("id")
        .first()
    )
    if existing_binding is not None:
        if declared_name and declared_name != existing_binding.name:
            logger.warning(
                "log clustering es_binding ref drifted for table_id->[%s]: declared->[%s], recover to->[%s]",
                table_id,
                declared_name,
                existing_binding.name,
            )
        return existing_binding.name
    if _is_valid_es_binding_name(declared_name, name):
        return declared_name
    return name


def pattern_hot_routing(cluster) -> dict:
    """按目标集群声明的属性固定热节点，普通集群不引入额外约束。"""
    options = json.loads(cluster.custom_option or "{}")
    policy = (options or {}).get("hot_warm_config") or {}
    if not policy.get("is_enabled"):
        return {}
    name, value = policy.get("hot_attr_name"), policy.get("hot_attr_value")
    if not name or not value:
        raise ValueError("冷热集群缺少热节点属性")
    return {f"index.routing.allocation.include.{name}": value}


def _prepare_store(sink, suffix, fields, target, source, cluster, *, es_config=None):
    """按调用方声明的 table_id 与原表 ES 集群登记聚类结果或 Pattern 表，保留和轮转设置沿用源日志。

    资源单独归组，避免被原日志链路的单 RT/Binding 认领和清理逻辑误处理。
    不创建 DataID、Databus 或源数据关联，只有聚类算子向该表写入。
    """
    from metadata import models

    tenant = sink.bk_tenant_id
    table_id = target["table_id"]
    name = f"bklog_{table_id.rsplit('.', 1)[-1]}"
    with transaction.atomic(using=DATABASE_CONNECTION_NAME):
        table, _ = models.ResultTable.objects.get_or_create(
            bk_tenant_id=tenant,
            table_id=table_id,
            defaults={
                "table_name_zh": f"日志聚类 {suffix}",
                "is_custom_table": True,
                "default_storage": models.ClusterInfo.TYPE_ES,
                "bk_biz_id": sink.bk_biz_id,
                "creator": "system",
                "is_enable": True,
            },
        )
        models.ResultTable.objects.select_for_update().get(pk=table.pk)
        if suffix == "pattern":
            existing_fields = set(
                models.ResultTableField.objects.filter(table_id=table_id, bk_tenant_id=tenant).values_list(
                    "field_name", flat=True
                )
            )
            models.ResultTableField.bulk_create_fields(
                table_id,
                [
                    {
                        "field_name": field,
                        "field_type": "int" if kind == "long" else kind,
                        "tag": "dimension",
                        "is_config_by_user": True,
                        "operator": "system",
                    }
                    for field, kind in fields.items()
                    if field not in existing_fields
                ],
                bk_tenant_id=tenant,
            )
        if suffix == "pattern":
            mapped = set(
                models.ResultTableFieldOption.objects.filter(
                    table_id=table_id, bk_tenant_id=tenant, name="es_type"
                ).values_list("field_name", flat=True)
            )
            missing_options = [
                {
                    "table_id": table_id,
                    "field_name": field,
                    "name": "es_type",
                    "value": "date" if field == "dtEventTimeStamp" else ("long" if kind == "long" else "keyword"),
                    "creator": "system",
                }
                for field, kind in fields.items()
                if field not in mapped
            ]
            if missing_options:
                models.ResultTableFieldOption.bulk_create_options(table_id, missing_options, bk_tenant_id=tenant)
            # V4 用毫秒 long；ES 必须以时间字段索引，兼容 UnifyQuery 时间过滤。
            for option, value in (("es_type", "date"), ("es_format", "epoch_millis")):
                models.ResultTableFieldOption.objects.update_or_create(
                    table_id=table_id,
                    field_name="dtEventTimeStamp",
                    name=option,
                    bk_tenant_id=tenant,
                    defaults={"value": value, "value_type": "string", "creator": "system"},
                )
        if suffix == "clustered":
            # 独立日志表复用原字段及 ES 字段选项，保留分词、时间与对象字段语义。
            source_fields = list(models.ResultTableField.objects.filter(table_id=sink.table_id, bk_tenant_id=tenant))
            models.ResultTableField.objects.filter(table_id=table_id, bk_tenant_id=tenant).exclude(
                field_name__in=[field.field_name for field in source_fields] + list(RESULT_FIELDS)
            ).delete()
            for source_field in source_fields:
                if source_field.field_name in RESULT_FIELDS:
                    continue
                values = {
                    f.name: getattr(source_field, f.name)
                    for f in source_field._meta.fields
                    if f.name not in ("id", "table_id", "bk_tenant_id", "field_name")
                }
                models.ResultTableField.objects.update_or_create(
                    table_id=table_id, bk_tenant_id=tenant, field_name=source_field.field_name, defaults=values
                )
            models.ResultTableFieldOption.objects.filter(table_id=table_id, bk_tenant_id=tenant).delete()
            for option in models.ResultTableFieldOption.objects.filter(table_id=sink.table_id, bk_tenant_id=tenant):
                if option.field_name not in RESULT_FIELDS:
                    option.pk = None
                    option.table_id = table_id
                    option.save()
            register_result_fields(table_id, tenant)
        rt, _ = models.ResultTableConfig.objects.update_or_create(
            bk_tenant_id=tenant,
            namespace=sink.namespace,
            name=name,
            defaults={"data_link_name": name, "bk_biz_id": sink.bk_biz_id, "table_id": table_id, "data_type": "log"},
        )
        rt_config = rt.compose_config(
            fields=[
                {
                    "field_name": field,
                    "field_type": kind,
                    "field_alias": field,
                    "description": field,
                    "is_dimension": field in PATTERN_KEYS,
                    "field_index": index,
                }
                for index, (field, kind) in enumerate(fields.items())
            ]
        )
        binding_name = _resolve_es_binding_name(tenant, sink.namespace, name, table_id, target)
        binding, _ = models.ESStorageBindingConfig.objects.update_or_create(
            bk_tenant_id=tenant,
            namespace=sink.namespace,
            name=binding_name,
            defaults={
                "data_link_name": name,
                "bk_biz_id": sink.bk_biz_id,
                "table_id": table_id,
                "bkbase_result_table_name": rt.name,
                "es_cluster_name": cluster.cluster_name,
                "timezone": source.time_zone,
            },
        )
        # 与原日志表相同，物理名称由 table_id 推导；不同集群使用同一名称，历史路由可复用原查询目标。
        physical_name = table_id.replace(".", "_")
        storage = models.ESStorage.objects.filter(bk_tenant_id=tenant, table_id=table_id).first()
        is_moving_cluster = storage is None or storage.storage_cluster_id != cluster.cluster_id
        storage_options = {
            key: getattr(source, key)
            for key in ("date_format", "slice_size", "slice_gap", "retention", "warm_phase_days", "time_zone")
        }
        storage_options.update(
            index_settings=_derived_index_settings(source, cluster),
            warm_phase_settings=source.warm_phase_settings,
        )
        if suffix == "pattern":
            # 模板跨日志时间窗口复用。关闭定时转冷，保留初始热节点约束和源表保留期。
            storage_options.update(warm_phase_days=0, warm_phase_settings={})
            storage_options["index_settings"].update(pattern_hot_routing(cluster))
            # Pattern Binding 使用按日写别名，与原表的日期格式独立。
            storage_options["date_format"] = "%Y%m%d"
            # 生命周期任务要求已登记 mapping；index_body 从 Pattern 自身的字段生成 properties。
            if storage is None or not json.loads(storage.mapping_settings or "{}"):
                storage_options["mapping_settings"] = {"properties": {}}
        else:
            storage_options["mapping_settings"] = json.loads(source.mapping_settings or "{}")
        if storage is None:
            storage = models.ESStorage.create_table(
                bk_tenant_id=tenant,
                table_id=table_id,
                cluster_id=cluster.cluster_id,
                source_type="log" if suffix == "pattern" else source.source_type,
                index_set=physical_name,
                need_create_index=True,
                enable_create_index=False,
                is_sync_db=False,
                **storage_options,
            )
        else:
            if suffix == "pattern":
                storage.source_type = "log"
            storage.need_create_index = True
            for key, value in storage_options.items():
                setattr(storage, key, json.dumps(value) if key in ("index_settings", "mapping_settings") else value)
            # 与源日志使用相同的切存储时间边界。关闭、重开和重试不产生重复分段。
            source_record = (
                models.StorageClusterRecord.objects.filter(
                    bk_tenant_id=tenant,
                    table_id=sink.table_id,
                    cluster_id=cluster.cluster_id,
                    is_current=True,
                    is_deleted=False,
                )
                .order_by("-enable_time", "-id")
                .first()
            )
            models.StorageClusterRecord.switch_current_cluster(
                table_id=table_id,
                bk_tenant_id=tenant,
                target_cluster_id=cluster.cluster_id,
                target_storage_type=models.ClusterInfo.TYPE_ES,
                switch_time=source_record.enable_time
                if source_record and source_record.enable_time
                else timezone.now(),
                creator="system",
            )
            storage.storage_cluster_id = cluster.cluster_id
            storage.save()
        if storage.update_index_and_aliases(ahead_time=0, is_moving_cluster=is_moving_cluster, strict=True) is False:
            raise RuntimeError(f"{table_id} ES 索引或写别名未准备完成")
        binding_ref = binding.reference
        if settings.ENABLE_MULTI_TENANT_MODE:
            binding_ref["tenant"] = tenant
        refs = {
            "result_table": {**binding_ref, "kind": rt.kind, "name": rt.name},
            "es_binding": binding_ref,
        }

    binding_config = binding.compose_config(
        storage_cluster_name=cluster.cluster_name,
        write_alias_format=f"write_%Y%m%d_{physical_name}",
        unique_field_list=PATTERN_KEYS,
        rt_name=rt.name,
    )
    binding_config["metadata"]["annotations"] = {"physical_table_name": physical_name}
    if suffix == "pattern":
        binding_config["spec"].update(doc_value_fields=PATTERN_KEYS)
    else:
        binding_config["spec"].update(
            unique_field_list=es_config.unique_field_list,
            json_field_list=es_config.json_field_list,
        )
    return [rt_config, binding_config], refs

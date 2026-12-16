"""聚类 Pattern 结果表注册及存储历史，复用 metadata 的实体表和资源配置。"""

import json
import logging

from django.conf import settings
from django.db import transaction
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


def prepare_clustering_stores(sink):
    """按调用方登记的表名和集群，准备 Pattern 表及独立结果表。"""
    from metadata.models.data_link.utils import generate_result_table_field_list

    if not (sink.pattern_store or {}).get("table_id"):
        raise ValueError(f"log clustering sink({sink.name}) pattern storage is not declared")
    configs, refs = _prepare_store(sink, "pattern", PATTERN_FIELDS, sink.pattern_store)
    sink.pattern_store = {**sink.pattern_store, **refs}
    if sink.result.get("mode") == "append":
        from metadata import models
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
        result_configs, result_refs = _prepare_store(sink, "clustered", fields, sink.result, es_config=es_config)
        sink.result = {**sink.result, **result_refs}
        configs.extend(result_configs)
    else:
        from metadata import models

        register_result_fields(sink.table_id, sink.bk_tenant_id)
        source = models.ESStorage.objects.get(table_id=sink.table_id, bk_tenant_id=sink.bk_tenant_id)
        if source.update_index_and_aliases(ahead_time=0, strict=True) is False:
            raise RuntimeError(f"{sink.table_id} ES 索引或写别名未准备完成")
    sink.save(update_fields=["pattern_store", "result"])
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


def pattern_allocation(cluster) -> tuple[dict, dict]:
    """按目标集群声明的属性固定热节点，普通集群不引入额外约束。"""
    options = json.loads(cluster.custom_option or "{}")
    policy = (options or {}).get("hot_warm_config") or {}
    if not policy.get("is_enabled"):
        return {}, {}
    name, value = policy.get("hot_attr_name"), policy.get("hot_attr_value")
    if not name or not value:
        raise ValueError("冷热集群缺少热节点属性")
    hot = {f"index.routing.allocation.include.{name}": value}
    return hot, policy


def _prepare_store(sink, suffix, fields, target, *, es_config=None):
    """按调用方声明的 table_id 与 ES 集群登记聚类结果或 Pattern 表，保留和轮转设置沿用源日志。

    资源单独归组，避免被原日志链路的单 RT/Binding 认领和清理逻辑误处理。
    不创建 DataID、Databus 或源数据关联，只有聚类算子向该表写入。
    """
    from metadata import models

    tenant = sink.bk_tenant_id
    table_id = target["table_id"]
    name = f"bklog_{table_id.rsplit('.', 1)[-1]}"
    source = models.ESStorage.objects.get(bk_tenant_id=tenant, table_id=sink.table_id)
    cluster = models.ClusterInfo.objects.get(
        bk_tenant_id=tenant, cluster_id=target["cluster_id"], cluster_type=models.ClusterInfo.TYPE_ES
    )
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
            index_settings=json.loads(source.index_settings or "{}"),
            warm_phase_settings=source.warm_phase_settings,
        )
        if suffix == "pattern":
            # 模板跨日志时间窗口复用。关闭定时转冷，保留初始热节点约束和源表保留期。
            storage_options.update(warm_phase_days=0, warm_phase_settings={})
            hot, _ = pattern_allocation(cluster)
            storage_options["index_settings"].update(hot)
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

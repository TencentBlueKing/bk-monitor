"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import datetime
import logging
from typing import Any

from django.db.models import Q
from django.db.transaction import atomic
from django.utils import timezone
from rest_framework import serializers

from bkm_space.api import SpaceApi
from bkm_space.define import Space, SpaceTypeEnum
from bkmonitor.utils.request import get_request_tenant_id
from bkmonitor.utils.serializers import TenantIdField
from bkmonitor.utils.user import get_request_username
from core.drf_resource import Resource
from core.errors.alarm_backends import LockError
from metadata import config, models
from metadata.models.constants import BULK_CREATE_BATCH_SIZE, BULK_UPDATE_BATCH_SIZE, EsSourceType
from metadata.models.space.space_table_id_redis import (
    LOG_VIRTUAL_TABLE_PREFIX,
    SpaceTableIDRedis,
    finalize_inactive_virtual_tables,
)

logger = logging.getLogger(__name__)


def _is_log_virtual_table_id(table_id: str) -> bool:
    """判断是否为日志虚拟路由结果表，避免误停用或删除底层实体结果表。"""

    return bool(table_id) and table_id.startswith(LOG_VIRTUAL_TABLE_PREFIX)


def _push_space_routes(
    space_type: str,
    space_id: str,
    *,
    bk_tenant_id: str | None = None,
    pushed_spaces: set[tuple[str, str]] | None = None,
    caller: str = "LogRouter",
) -> None:
    """推送当前空间及关联业务空间路由（按租户校验关联空间并支持去重）。"""

    def _push_single(target_space_type: str, target_space_id: str) -> None:
        key = (target_space_type, str(target_space_id))
        if pushed_spaces is not None:
            if key in pushed_spaces:
                return
            pushed_spaces.add(key)
        logger.info("%s: pushing routes for space [%s:%s]", caller, target_space_type, target_space_id)
        SpaceTableIDRedis().push_space_table_ids(
            space_type=target_space_type,
            space_id=str(target_space_id),
            bk_tenant_id=bk_tenant_id,
            is_publish=True,
        )

    _push_single(space_type, space_id)

    if space_type != SpaceTypeEnum.BKCC.value:
        related_space: Space = SpaceApi.get_related_space(f"{space_type}__{space_id}", SpaceTypeEnum.BKCC.value)
        if not related_space:
            return
        if bk_tenant_id is not None:
            related_tenant_id = getattr(related_space, "bk_tenant_id", None)
            if related_tenant_id and related_tenant_id != bk_tenant_id:
                logger.warning(
                    "%s: skip cross-tenant related space [%s:%s] (tenant=%s, expected=%s)",
                    caller,
                    related_space.space_type_id,
                    related_space.space_id,
                    related_tenant_id,
                    bk_tenant_id,
                )
                return
            if not models.Space.objects.filter(
                bk_tenant_id=bk_tenant_id,
                space_type_id=related_space.space_type_id,
                space_id=str(related_space.space_id),
            ).exists():
                logger.warning(
                    "%s: skip missing or cross-tenant related space [%s:%s] for tenant [%s]",
                    caller,
                    related_space.space_type_id,
                    related_space.space_id,
                    bk_tenant_id,
                )
                return
        _push_single(related_space.space_type_id, str(related_space.space_id))


class ParamsSerializer(serializers.Serializer):
    """参数序列化器"""

    class RtOption(serializers.Serializer):
        name = serializers.CharField(required=True, label="名称")
        value = serializers.CharField(required=True, label="值")
        value_type = serializers.CharField(required=False, label="值类型", default="dict")
        creator = serializers.CharField(required=False, label="创建者", default="system")

    bk_tenant_id = TenantIdField(label="租户ID")
    options = serializers.ListField(required=False, child=RtOption(), default=list)


def _create_or_update_options(bk_tenant_id: str, table_id: str, options: list[dict]) -> None:
    """创建或者更新结果表 option。"""

    exist_objs = {
        obj.name: obj for obj in models.ResultTableOption.objects.filter(bk_tenant_id=bk_tenant_id, table_id=table_id)
    }
    need_update_objs, need_add_objs = [], []
    update_fields = set()

    for option in options:
        exist_obj = exist_objs.get(option["name"])
        need_update = False
        if exist_obj:
            if option["value"] != exist_obj.value:
                exist_obj.value = option["value"]
                update_fields.add("value")
                need_update = True
            if option["value_type"] != exist_obj.value_type:
                exist_obj.value_type = option["value_type"]
                update_fields.add("value_type")
                need_update = True
            if need_update:
                need_update_objs.append(exist_obj)
        else:
            need_add_objs.append(models.ResultTableOption(bk_tenant_id=bk_tenant_id, table_id=table_id, **dict(option)))

    if need_add_objs:
        models.ResultTableOption.objects.bulk_create(need_add_objs, batch_size=BULK_CREATE_BATCH_SIZE)
    if need_update_objs:
        models.ResultTableOption.objects.bulk_update(
            need_update_objs, list(update_fields), batch_size=BULK_UPDATE_BATCH_SIZE
        )


def _resolve_route_cluster_id(
    *,
    storage_model,
    bk_tenant_id: str,
    origin_table_id: str | None,
    requested_cluster_id: int | None,
    current_cluster_id: int | None,
) -> int | None:
    """解析路由集群，请求值优先，其次沿当前路由或 origin Storage 继承。"""

    if requested_cluster_id is not None:
        return requested_cluster_id
    if current_cluster_id is not None:
        return current_cluster_id
    if not origin_table_id:
        return None
    return (
        storage_model.objects.filter(bk_tenant_id=bk_tenant_id, table_id=origin_table_id)
        .values_list("storage_cluster_id", flat=True)
        .first()
    )


def _save_changed_fields(storage, update_values: dict[str, Any]) -> None:
    """只保存发生变化的 Storage 字段。"""

    update_fields: list[str] = []
    for field_name, value in update_values.items():
        if getattr(storage, field_name) != value:
            setattr(storage, field_name, value)
            update_fields.append(field_name)
    if update_fields:
        storage.save(update_fields=update_fields)


def _sync_external_es_cluster_record(storage: models.ESStorage) -> None:
    """第三方独立 ES 查询路由仅保留一条覆盖全时间范围的有效集群记录。

    调用方须持有 ResultTable 行锁，并与 Storage 更新共用 metadata DB 事务。
    """

    if storage.source_type != EsSourceType.ES.value or storage.need_create_index or storage.origin_table_id:
        return
    # 与路由组装保持一致：ES origin 缺失时可能仍沿用 Doris 配置中的实体表历史。
    if (
        models.DorisStorage.objects.filter(bk_tenant_id=storage.bk_tenant_id, table_id=storage.table_id)
        .exclude(origin_table_id__isnull=True)
        .exclude(origin_table_id="")
        .exists()
    ):
        return
    if not models.ClusterInfo.objects.filter(
        bk_tenant_id=storage.bk_tenant_id,
        cluster_id=storage.storage_cluster_id,
        cluster_type=models.ClusterInfo.TYPE_ES,
    ).exists():
        raise ValueError(f"ES存储集群[{storage.storage_cluster_id}]不存在、租户不匹配或类型错误")

    records = models.StorageClusterRecord.objects.using(config.DATABASE_CONNECTION_NAME).filter(
        bk_tenant_id=storage.bk_tenant_id, table_id=storage.table_id
    )
    # 沿用 ESStorage.create_table 的初始时间基准；查询目标替换不能使用本次修改时间分段。
    current_record, _ = records.get_or_create(
        bk_tenant_id=storage.bk_tenant_id,
        table_id=storage.table_id,
        cluster_id=storage.storage_cluster_id,
        enable_time=timezone.make_aware(datetime.datetime(1970, 1, 1)),
        defaults={"creator": get_request_username() or "system", "is_current": True},
    )
    # 查询侧读取全部未删除记录，仅关闭 is_current 仍会查询到旧集群。
    records.exclude(pk=current_record.pk).filter(Q(is_deleted=False) | Q(is_current=True)).update(
        is_current=False, is_deleted=True, disable_time=timezone.now()
    )
    _save_changed_fields(
        current_record,
        {"is_current": True, "is_deleted": False, "disable_time": None, "delete_time": None},
    )


def _sync_es_route_storage(
    *,
    bk_tenant_id: str,
    result_table: models.ResultTable,
    requested_origin_table_id: str | None,
    requested_cluster_id: int | None,
    index_set: str | None,
    source_type: str | None,
    publish_route_on_create: bool = True,
) -> None:
    """同步 ES 日志路由 Storage，并将结果表切换为 ES。

    ``index_set`` 和 ``source_type`` 为 ``None`` 表示请求未提供，更新时保留原值；空字符串表示显式清空。
    """

    result_table = models.ResultTable.objects.select_for_update().get(pk=result_table.pk)
    storage = models.ESStorage.objects.filter(bk_tenant_id=bk_tenant_id, table_id=result_table.table_id).first()
    resolved_origin_table_id = (
        requested_origin_table_id
        if requested_origin_table_id is not None
        else storage.origin_table_id
        if storage
        else None
    )
    if resolved_origin_table_id == result_table.table_id:
        resolved_origin_table_id = None

    resolved_cluster_id = _resolve_route_cluster_id(
        storage_model=models.ESStorage,
        bk_tenant_id=bk_tenant_id,
        origin_table_id=resolved_origin_table_id,
        requested_cluster_id=requested_cluster_id,
        current_cluster_id=storage.storage_cluster_id if storage else None,
    )

    if storage is None:
        storage = models.ESStorage.create_table(
            bk_tenant_id=bk_tenant_id,
            table_id=result_table.table_id,
            cluster_id=resolved_cluster_id,
            is_sync_db=False,
            enable_create_index=False,
            source_type=source_type if source_type is not None else "",
            index_set=index_set if index_set is not None else "",
            need_create_index=False,
            origin_table_id=resolved_origin_table_id,
            create_storage_cluster_record=False,
            publish_route_on_create=publish_route_on_create,
        )
    else:
        update_values = {
            "origin_table_id": resolved_origin_table_id,
            "storage_cluster_id": resolved_cluster_id,
            "need_create_index": False,
        }
        if index_set is not None:
            update_values["index_set"] = index_set
        if source_type is not None:
            update_values["source_type"] = source_type
        _save_changed_fields(storage, update_values)

    if result_table.default_storage != models.ClusterInfo.TYPE_ES:
        result_table.default_storage = models.ClusterInfo.TYPE_ES
        result_table.save(update_fields=["default_storage"])

    _sync_external_es_cluster_record(storage)


def _sync_doris_route_storage(
    *,
    bk_tenant_id: str,
    result_table: models.ResultTable,
    requested_origin_table_id: str | None,
    requested_cluster_id: int | None,
    index_set: str | None,
    source_type: str | None,
    bkbase_table_id: str | None,
) -> None:
    """同步 Doris 日志路由 Storage，并将结果表切换为 Doris。

    可选路由字段为 ``None`` 表示请求未提供，更新时保留原值；空字符串表示显式清空。
    """

    result_table = models.ResultTable.objects.select_for_update().get(pk=result_table.pk)
    storage = models.DorisStorage.objects.filter(bk_tenant_id=bk_tenant_id, table_id=result_table.table_id).first()
    resolved_origin_table_id = (
        requested_origin_table_id
        if requested_origin_table_id is not None
        else storage.origin_table_id
        if storage
        else None
    )
    if resolved_origin_table_id == result_table.table_id:
        resolved_origin_table_id = None

    resolved_cluster_id = _resolve_route_cluster_id(
        storage_model=models.DorisStorage,
        bk_tenant_id=bk_tenant_id,
        origin_table_id=resolved_origin_table_id,
        requested_cluster_id=requested_cluster_id,
        current_cluster_id=storage.storage_cluster_id if storage else None,
    )

    if storage is None:
        storage = models.DorisStorage.create_table(
            bk_tenant_id=bk_tenant_id,
            table_id=result_table.table_id,
            is_sync_db=False,
            source_type=source_type if source_type is not None else "",
            bkbase_table_id=bkbase_table_id,
            origin_table_id=resolved_origin_table_id,
            index_set=index_set,
            storage_cluster_id=resolved_cluster_id,
            create_storage_cluster_record=False,
        )
    else:
        update_values = {
            "origin_table_id": resolved_origin_table_id,
            "storage_cluster_id": resolved_cluster_id,
        }
        if index_set is not None:
            update_values["index_set"] = index_set
        if source_type is not None:
            update_values["source_type"] = source_type
        if bkbase_table_id is not None:
            update_values["bkbase_table_id"] = bkbase_table_id
        _save_changed_fields(storage, update_values)

    if result_table.default_storage != models.ClusterInfo.TYPE_DORIS:
        result_table.default_storage = models.ClusterInfo.TYPE_DORIS
        result_table.save(update_fields=["default_storage"])


def _create_or_update_log_router(
    *,
    bk_tenant_id: str,
    space: models.Space,
    result_table: models.ResultTable | None,
    table_id: str,
    storage_type: str,
    options: list[dict[str, Any]],
    data_label: str = "",
    is_enable: bool | None = None,
    requested_cluster_id: int | None = None,
    index_set: str | None = None,
    source_type: str | None = None,
    requested_origin_table_id: str | None = None,
    bkbase_table_id: str | None = None,
    publish_route_on_create: bool = True,
) -> models.ResultTable | None:
    """创建或更新日志路由的 ResultTable、options 和目标 Storage。"""

    if result_table is None:
        if is_enable is False:
            return None
        result_table = models.ResultTable.objects.create(
            bk_tenant_id=bk_tenant_id,
            table_id=table_id,
            table_name_zh=table_id,
            is_custom_table=True,
            default_storage=storage_type,
            creator="system",
            bk_biz_id=space.get_bk_biz_id(),
            data_label=data_label,
            is_enable=True,
        )
    else:
        update_fields: list[str] = []
        if data_label and data_label != result_table.data_label:
            result_table.data_label = data_label
            update_fields.append("data_label")
        if is_enable is not None and is_enable != result_table.is_enable:
            result_table.is_enable = is_enable
            update_fields.append("is_enable")
        if is_enable is True and result_table.is_deleted:
            result_table.is_deleted = False
            update_fields.append("is_deleted")
        if update_fields:
            result_table.save(update_fields=update_fields)

    if options:
        _create_or_update_options(bk_tenant_id=bk_tenant_id, table_id=table_id, options=options)

    if storage_type == models.ClusterInfo.TYPE_ES:
        _sync_es_route_storage(
            bk_tenant_id=bk_tenant_id,
            result_table=result_table,
            requested_origin_table_id=requested_origin_table_id,
            requested_cluster_id=requested_cluster_id,
            index_set=index_set,
            source_type=source_type,
            publish_route_on_create=publish_route_on_create,
        )
    else:
        _sync_doris_route_storage(
            bk_tenant_id=bk_tenant_id,
            result_table=result_table,
            requested_origin_table_id=requested_origin_table_id,
            requested_cluster_id=requested_cluster_id,
            index_set=index_set,
            source_type=source_type,
            bkbase_table_id=bkbase_table_id,
        )
    return result_table


class CreateOrUpdateLogRouter(Resource):
    """更新或者创建log路由信息"""

    class RequestSerializer(ParamsSerializer):
        space_type = serializers.CharField(required=True, label="空间类型")
        space_id = serializers.CharField(required=True, label="空间ID")
        table_id = serializers.CharField(required=True, label="结果表ID")
        data_label = serializers.CharField(required=False, allow_blank=True, label="数据标签")
        cluster_id = serializers.IntegerField(required=False, allow_null=True, label="集群ID")
        index_set = serializers.CharField(required=False, allow_blank=True, label="索引集规则")
        source_type = serializers.CharField(required=False, allow_blank=True, label="数据源类型")
        bkbase_table_id = serializers.CharField(required=False, label="计算平台结果表ID")
        storage_type = serializers.ChoiceField(
            required=False,
            choices=[models.ClusterInfo.TYPE_ES, models.ClusterInfo.TYPE_DORIS],
            label="存储类型",
            default=models.ClusterInfo.TYPE_ES,
        )
        origin_table_id = serializers.CharField(required=False, label="原始结果表ID")

        class QueryAliasSettingSerializer(serializers.Serializer):
            field_name = serializers.CharField(required=True, label="字段名", help_text="需要设置查询别名的字段名")
            query_alias = serializers.CharField(required=True, label="查询别名", help_text="字段的查询别名")

        query_alias_settings = QueryAliasSettingSerializer(
            required=False, label="查询别名设置", default=None, many=True
        )

    def perform_request(self, validated_request_data: dict) -> None:
        space = models.Space.objects.get(
            space_type_id=validated_request_data["space_type"],
            space_id=validated_request_data["space_id"],
            bk_tenant_id=get_request_tenant_id(),
        )
        bk_tenant_id: str = space.bk_tenant_id

        # 根据结果表判断是创建或更新
        table_id: str = validated_request_data["table_id"]
        result_table = models.ResultTable.objects.filter(bk_tenant_id=bk_tenant_id, table_id=table_id).first()
        is_create = result_table is None
        old_data_label = result_table.data_label if result_table else ""
        storage_type = validated_request_data["storage_type"]
        options = validated_request_data["options"]
        data_label = validated_request_data.get("data_label", "")
        requested_cluster_id = validated_request_data.get("cluster_id")
        index_set = validated_request_data.get("index_set")
        source_type = validated_request_data.get("source_type")
        requested_origin_table_id = validated_request_data.get("origin_table_id")
        bkbase_table_id = validated_request_data.get("bkbase_table_id")

        logger.info(
            "CreateOrUpdateLogRouter: try to create or update log router for table id->[%s],with storage_type->[%s]",
            table_id,
            storage_type,
        )

        # 查询别名与日志路由 Storage/default_storage 使用同一个 metadata DB 事务。
        with atomic(config.DATABASE_CONNECTION_NAME):
            if validated_request_data.get("query_alias_settings") is not None:
                operator = get_request_username() or "system"
                models.ESFieldQueryAliasOption.manage_query_alias_settings(
                    table_id=table_id,
                    query_alias_settings=validated_request_data["query_alias_settings"],
                    operator=operator,
                    bk_tenant_id=bk_tenant_id,
                )

            _create_or_update_log_router(
                bk_tenant_id=bk_tenant_id,
                space=space,
                result_table=result_table,
                table_id=table_id,
                storage_type=storage_type,
                options=options,
                data_label=data_label,
                requested_cluster_id=requested_cluster_id,
                index_set=index_set,
                source_type=source_type,
                requested_origin_table_id=requested_origin_table_id,
                bkbase_table_id=bkbase_table_id,
            )

        space_client = SpaceTableIDRedis()
        logger.info("CreateOrUpdateLogRouter: try to push table detail route for table_id->[%s]", table_id)
        space_client.push_table_id_detail(
            bk_tenant_id=bk_tenant_id,
            table_id_list=[table_id],
            is_publish=True,
        )

        if is_create:
            logger.info("CreateOrUpdateLogRouter: try to push space route for table_id->[%s]", table_id)
            space_client.push_space_table_ids(
                space_type=space.space_type_id,
                space_id=space.space_id,
                is_publish=True,
            )

        if data_label and data_label != old_data_label:
            data_labels = [data_label]
            if old_data_label:
                data_labels.append(old_data_label)
            logger.info(
                "CreateOrUpdateLogRouter: try to push data label routes for table_id->[%s], data_labels->[%s]",
                table_id,
                data_labels,
            )
            space_client.push_data_label_table_ids(
                data_label_list=data_labels,
                bk_tenant_id=bk_tenant_id,
                is_publish=True,
            )


def _parse_clustering_virtual_table_id(table_id):
    from metadata.models.data_link.log_clustering import parse_clustering_virtual_table_id

    return parse_clustering_virtual_table_id(table_id)


def _clustering_route_sink_ids(tenant, table_info_list):
    """事务外按索引集定位候选主键，避免加锁扫描 JSON 字段。"""
    index_ids = {}
    for info in table_info_list:
        if (
            info.get("storage_type", models.ClusterInfo.TYPE_ES) != models.ClusterInfo.TYPE_ES
            or info.get("is_enable") is False
        ):
            continue
        parsed = _parse_clustering_virtual_table_id(info["table_id"])
        if parsed:
            index_ids[info["table_id"]] = parsed.child_id
    if not index_ids:
        return {}

    candidates = (
        models.LogClusteringSinkConfig.objects.filter(
            bk_tenant_id=tenant, binding__index_id__in=set(index_ids.values())
        )
        .order_by("pk")
        .values_list("binding__index_id", "pk")
    )
    by_index = {}
    for index_id, pk in candidates:
        by_index.setdefault(str(index_id), pk)
    return {table_id: by_index[index_id] for table_id, index_id in index_ids.items() if index_id in by_index}


def _lock_clustering_route_sinks(tenant, sink_ids):
    """可重复读下，先按主键顺序锁定本批 Sink，再读取切群提交后的路由和存储。"""
    if not sink_ids:
        return {}
    pks = set(sink_ids.values())
    locked = {
        sink.pk: sink
        for sink in models.LogClusteringSinkConfig.objects.select_for_update()
        .filter(bk_tenant_id=tenant, pk__in=pks)
        .order_by("pk")
    }
    if locked.keys() != pks:
        raise serializers.ValidationError("log clustering route is no longer current")
    return {table_id: locked[pk] for table_id, pk in sink_ids.items()}


def _clustering_route_cluster(tenant, table_info, sink, data_label=""):
    """旧版重放会携带历史集群，仅接管当前聚类拥有的路由。"""
    from metadata.models.data_link.log_clustering import clustering_route_origin

    if sink:
        parsed = _parse_clustering_virtual_table_id(table_info["table_id"])
        if (
            not parsed
            or parsed.child_id != str((sink.binding or {}).get("index_id") or "")
            or (
                parsed.group_id
                and data_label != f"bklog_index_set_{parsed.group_id}_{parsed.kind}"
            )
        ):
            raise serializers.ValidationError("log clustering route is no longer current")
        origin = clustering_route_origin(sink, parsed.kind)
        if not sink.attached or not origin or origin != table_info.get("origin_table_id"):
            raise serializers.ValidationError("log clustering route is no longer current")
        return models.ESStorage.objects.get(bk_tenant_id=tenant, table_id=origin).storage_cluster_id
    if table_info.get("follow_origin_storage"):
        raise serializers.ValidationError("log clustering route has no matching sink")
    return table_info.get("cluster_id")


class BulkCreateOrUpdateLogRouter(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_tenant_id = TenantIdField(label="租户ID")
        space_type = serializers.CharField(label="空间类型")
        space_id = serializers.CharField(label="空间ID")
        data_label = serializers.CharField(allow_blank=True, label="数据标签")

        class TableInfoSerializer(ParamsSerializer):
            table_id = serializers.CharField(required=True, label="结果表ID")
            cluster_id = serializers.IntegerField(required=False, allow_null=True, label="集群ID")
            follow_origin_storage = serializers.BooleanField(required=False, default=False)
            index_set = serializers.CharField(required=False, allow_blank=True, label="索引集规则")
            source_type = serializers.CharField(required=False, allow_blank=True, label="数据源类型")
            bkbase_table_id = serializers.CharField(required=False, label="计算平台结果表ID")
            origin_table_id = serializers.CharField(required=False, label="原始结果表ID")
            storage_type = serializers.ChoiceField(
                required=False,
                choices=[models.ClusterInfo.TYPE_ES, models.ClusterInfo.TYPE_DORIS],
                label="存储类型",
                default=models.ClusterInfo.TYPE_ES,
            )
            is_enable = serializers.BooleanField(required=False, label="是否启用")

            class QueryAliasSettingSerializer(serializers.Serializer):
                field_name = serializers.CharField(required=True, label="字段名", help_text="需要设置查询别名的字段名")
                query_alias = serializers.CharField(required=True, label="查询别名", help_text="字段的查询别名")

            query_alias_settings = QueryAliasSettingSerializer(
                required=False, label="查询别名设置", default=None, many=True
            )

        table_info = serializers.ListField(child=TableInfoSerializer(), label="结果表信息列表", min_length=1)

    def perform_request(self, validated_request_data: dict[str, Any]):
        bk_tenant_id = validated_request_data["bk_tenant_id"]
        space_type = validated_request_data["space_type"]
        space_id = validated_request_data["space_id"]
        data_label = validated_request_data.get("data_label", "")
        table_info_list = validated_request_data["table_info"]

        space = models.Space.objects.get(space_type_id=space_type, space_id=space_id, bk_tenant_id=bk_tenant_id)
        logger.info(
            "CreateOrUpdateLogDataLink: processing %d table(s) for space [%s:%s] with data_label [%s]",
            len(table_info_list),
            space_type,
            space_id,
            data_label,
        )

        # 批量处理所有表信息
        processed_table_ids: list[str] = []
        enabled_table_ids: list[str] = []
        disabled_virtual_table_ids: list[str] = []
        sink_ids = _clustering_route_sink_ids(bk_tenant_id, table_info_list)
        with atomic(config.DATABASE_CONNECTION_NAME):
            sinks = _lock_clustering_route_sinks(bk_tenant_id, sink_ids)
            # 清理会在广播后清空 data_label。恢复路由必须等清理提交后再判断哪些字段需要写回。
            table_ids = [info["table_id"] for info in table_info_list]
            tables = models.ResultTable.objects.filter(bk_tenant_id=bk_tenant_id, table_id__in=table_ids)
            if any(_is_log_virtual_table_id(tid) for tid in table_ids):
                tables = tables.using(config.DATABASE_CONNECTION_NAME).select_for_update().order_by("table_id")
            table_mapping = {table.table_id: table for table in tables}

            for table_info in table_info_list:
                table_id = table_info["table_id"]
                storage_type = table_info.get("storage_type", models.ClusterInfo.TYPE_ES)
                options = table_info["options"]
                is_enable = table_info.get("is_enable")
                requested_origin_table_id = table_info.get("origin_table_id")
                requested_cluster_id = (
                    _clustering_route_cluster(bk_tenant_id, table_info, sinks.get(table_id), data_label)
                    if storage_type == models.ClusterInfo.TYPE_ES and is_enable is not False
                    else table_info.get("cluster_id")
                )
                index_set = table_info.get("index_set")
                source_type = table_info.get("source_type")
                bkbase_table_id = table_info.get("bkbase_table_id")

                try:
                    result_table = _create_or_update_log_router(
                        bk_tenant_id=bk_tenant_id,
                        space=space,
                        result_table=table_mapping.get(table_id),
                        table_id=table_id,
                        storage_type=storage_type,
                        options=options,
                        data_label=data_label,
                        is_enable=is_enable,
                        requested_cluster_id=requested_cluster_id,
                        index_set=index_set,
                        source_type=source_type,
                        requested_origin_table_id=requested_origin_table_id,
                        bkbase_table_id=bkbase_table_id,
                        # 聚类虚拟表等别名和整批路由提交后，再持发布锁统一刷新。
                        publish_route_on_create=table_id not in sinks,
                    )
                    if result_table is None:
                        logger.info(
                            "CreateOrUpdateLogDataLink: skip disabled new route table [%s]",
                            table_id,
                        )
                        continue

                    # 处理查询别名设置
                    if table_info.get("query_alias_settings") is not None:
                        operator = get_request_username() or "system"
                        models.ESFieldQueryAliasOption.manage_query_alias_settings(
                            table_id=table_id,
                            query_alias_settings=table_info["query_alias_settings"],
                            operator=operator,
                            bk_tenant_id=bk_tenant_id,
                        )

                    processed_table_ids.append(table_id)
                    if result_table.is_enable and not result_table.is_deleted:
                        enabled_table_ids.append(table_id)
                    elif _is_log_virtual_table_id(table_id):
                        disabled_virtual_table_ids.append(table_id)
                    logger.info("CreateOrUpdateLogDataLink: processed table_id [%s]", table_id)
                except Exception as e:
                    logger.error(
                        "CreateOrUpdateLogDataLink: failed to process table_id [%s], error: %s",
                        table_id,
                        str(e),
                    )
                    raise e

        # 阶段一：在刷新空间/标签路由前先停用多余虚拟表（保留 data_label 供失败重试补偿）并解绑多余实体表
        excess_virtual_table_ids: list[str] = []
        excess_entity_table_ids: list[str] = []
        if data_label:
            excess_virtual_table_ids, excess_entity_table_ids = self._prepare_excess_data_label_cleanup(
                bk_tenant_id, data_label, processed_table_ids
            )

        _push_space_routes(
            space_type,
            space_id,
            bk_tenant_id=bk_tenant_id,
            caller="CreateOrUpdateLogDataLink",
        )
        client = SpaceTableIDRedis()
        ordinary_routes = [table_id for table_id in enabled_table_ids if table_id not in sinks]
        if ordinary_routes:
            client.push_table_id_detail(bk_tenant_id=bk_tenant_id, table_id_list=ordinary_routes, is_publish=True)
        routes = [table_id for table_id in enabled_table_ids if table_id in sinks]
        if routes:
            # 首次注册或重放与切群任务可能交错。锁被占用时重新排队，不能在锁外发布旧快照。
            from metadata.task.tasks import retry_clustering_routes

            try:
                client.push_clustering_routes(bk_tenant_id, routes)
            except LockError:
                retry_clustering_routes.apply_async(args=(bk_tenant_id, routes), retry=False)
        if data_label and (processed_table_ids or excess_virtual_table_ids or excess_entity_table_ids):
            logger.info("CreateOrUpdateLogDataLink: pushing data_label route for [%s]", data_label)
            client.push_data_label_table_ids(
                data_label_list=[data_label],
                bk_tenant_id=bk_tenant_id,
                is_publish=True,
            )

        # 阶段二：空间/标签路由刷新全部成功后，再二次确认停用状态并删 Redis 详情、广播删除频道、清空多余虚拟表 data_label
        finalized_table_ids = finalize_inactive_virtual_tables(
            bk_tenant_id=bk_tenant_id,
            candidate_table_ids=[*excess_virtual_table_ids, *disabled_virtual_table_ids],
            data_label=data_label,
            clear_label_table_ids=excess_virtual_table_ids,
        )
        if finalized_table_ids:
            logger.info(
                "CreateOrUpdateLogDataLink: finalized Redis detail cleanup for %d inactive virtual table(s)",
                len(finalized_table_ids),
            )

        logger.info(
            "CreateOrUpdateLogDataLink: successfully processed all %d table(s) for space [%s:%s]",
            len(table_info_list),
            space_type,
            space_id,
        )

    def _prepare_excess_data_label_cleanup(
        self, bk_tenant_id: str, data_label: str, processed_table_ids: list[str]
    ) -> tuple[list[str], list[str]]:
        """清理阶段一：停用多余虚拟表（保留 data_label 供失败重试补偿）并解绑多余实体表。"""
        logger.info("CreateOrUpdateLogDataLink: cleaning up excess configurations for data_label [%s]", data_label)

        existing_tables = models.ResultTable.objects.filter(
            bk_tenant_id=bk_tenant_id, data_label=data_label
        ).values_list("table_id", flat=True)
        excess_table_ids = sorted(set(existing_tables) - set(processed_table_ids))

        if not excess_table_ids:
            logger.info("CreateOrUpdateLogDataLink: no excess configurations found for data_label [%s]", data_label)
            return [], []

        logger.info(
            "CreateOrUpdateLogDataLink: found %d excess tables to clean up: %s",
            len(excess_table_ids),
            excess_table_ids,
        )

        virtual_table_ids = [table_id for table_id in excess_table_ids if _is_log_virtual_table_id(table_id)]
        entity_table_ids = [table_id for table_id in excess_table_ids if not _is_log_virtual_table_id(table_id)]

        if virtual_table_ids:
            # 暂保留 data_label，待空间/标签路由刷新与 Redis 详情删除全部完成后再清空
            models.ResultTable.objects.filter(
                bk_tenant_id=bk_tenant_id, table_id__in=virtual_table_ids, data_label=data_label
            ).update(is_enable=False, is_deleted=True, last_modify_time=timezone.now())

        if entity_table_ids:
            # 实体结果表保持启用，需在刷新 data_label 路由前解绑 data_label，避免误停底层实体表
            logger.warning(
                "CreateOrUpdateLogDataLink: skip disabling non-virtual excess tables for data_label [%s]: %s",
                data_label,
                entity_table_ids,
            )
            models.ResultTable.objects.filter(
                bk_tenant_id=bk_tenant_id, table_id__in=entity_table_ids, data_label=data_label
            ).update(data_label="")

        return virtual_table_ids, entity_table_ids


class CleanLogRouter(Resource):
    """清理日志路由数据"""

    class RequestSerializer(serializers.Serializer):
        bk_tenant_id = TenantIdField(label="租户ID")
        data_label = serializers.CharField(label="数据标签")
        space_type = serializers.CharField(required=False, allow_blank=True, default="", label="空间类型")
        space_id = serializers.CharField(required=False, allow_blank=True, default="", label="空间ID")
        compensate_only = serializers.BooleanField(
            required=False,
            default=False,
            label="是否仅执行失败补偿（仅处理仍处于停用/软删状态的虚拟表，跳过已恢复启用的路由）",
        )
        table_ids = serializers.ListField(
            child=serializers.CharField(),
            required=False,
            default=list,
            label="可选的目标虚拟表ID列表，用于补偿重试时限定原清理范围",
        )

    def _resolve_affected_spaces(
        self,
        *,
        bk_tenant_id: str,
        bk_biz_ids: set[int],
        space_type: str = "",
        space_id: str = "",
    ) -> list[tuple[str, str]]:
        """批量查询并校验归属当前租户的受影响空间列表（去重，缺失或跨租户空间记录告警并跳过）。"""

        query_filter = Q()
        if space_type and space_id:
            query_filter |= Q(space_type_id=space_type, space_id=str(space_id))

        positive_biz_ids = sorted({biz_id for biz_id in bk_biz_ids if biz_id and biz_id > 0})
        negative_space_pks = sorted({abs(biz_id) for biz_id in bk_biz_ids if biz_id and biz_id < 0})

        if positive_biz_ids:
            query_filter |= Q(
                space_type_id=SpaceTypeEnum.BKCC.value,
                space_id__in=[str(biz_id) for biz_id in positive_biz_ids],
            )
        if negative_space_pks:
            query_filter |= Q(id__in=negative_space_pks)

        if not query_filter:
            return []

        matched_spaces = list(
            models.Space.objects.filter(bk_tenant_id=bk_tenant_id)
            .filter(query_filter)
            .values("id", "space_type_id", "space_id")
        )
        valid_spaces: set[tuple[str, str]] = {(row["space_type_id"], str(row["space_id"])) for row in matched_spaces}
        by_pk: dict[int, tuple[str, str]] = {
            row["id"]: (row["space_type_id"], str(row["space_id"])) for row in matched_spaces
        }

        spaces: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()

        def _add_space(key: tuple[str, str]) -> None:
            if key not in seen:
                seen.add(key)
                spaces.append(key)

        if space_type and space_id:
            requested_key = (space_type, str(space_id))
            if requested_key in valid_spaces:
                _add_space(requested_key)
            else:
                logger.warning(
                    "CleanLogRouter: skip missing or cross-tenant space [%s:%s] for tenant [%s]",
                    space_type,
                    space_id,
                    bk_tenant_id,
                )

        for bk_biz_id in sorted(bk_biz_ids):
            if not bk_biz_id:
                continue
            if bk_biz_id > 0:
                candidate = (SpaceTypeEnum.BKCC.value, str(bk_biz_id))
                resolved = candidate if candidate in valid_spaces else None
            else:
                resolved = by_pk.get(abs(bk_biz_id))

            if resolved:
                _add_space(resolved)
            else:
                logger.warning(
                    "CleanLogRouter: skip missing or cross-tenant space for bk_biz_id [%s] under tenant [%s]",
                    bk_biz_id,
                    bk_tenant_id,
                )

        return spaces

    def perform_request(self, validated_request_data: dict[str, Any]):
        bk_tenant_id = validated_request_data["bk_tenant_id"]
        data_label = validated_request_data["data_label"]
        space_type = validated_request_data.get("space_type", "")
        space_id = validated_request_data.get("space_id", "")
        compensate_only = validated_request_data.get("compensate_only", False)
        target_table_ids = validated_request_data.get("table_ids") or []

        qs = models.ResultTable.objects.filter(bk_tenant_id=bk_tenant_id, data_label=data_label)
        if target_table_ids:
            qs = qs.filter(table_id__in=target_table_ids)
        if compensate_only:
            # 失败补偿模式仅处理当前仍处于停用或软删状态的虚拟表，跳过重试前已经重新恢复启用的路由
            qs = qs.filter(Q(is_enable=False) | Q(is_deleted=True))

        matched_rows = list(qs.values("table_id", "bk_biz_id"))
        virtual_rows = [row for row in matched_rows if _is_log_virtual_table_id(row["table_id"])]
        entity_table_ids = [row["table_id"] for row in matched_rows if not _is_log_virtual_table_id(row["table_id"])]
        if entity_table_ids:
            logger.warning(
                "CleanLogRouter: skip non-virtual tables for tenant [%s] data_label [%s]: %s",
                bk_tenant_id,
                data_label,
                entity_table_ids,
            )

        virtual_table_ids = [row["table_id"] for row in virtual_rows]
        if not virtual_table_ids:
            logger.info(
                "CleanLogRouter: no log virtual tables found for tenant [%s] data_label [%s] (compensate_only=%s)",
                bk_tenant_id,
                data_label,
                compensate_only,
            )
            return

        # 1. 首次清理时先停用并软删虚拟路由表，暂保留 data_label 作为失败补偿的定位依据；
        #    补偿模式（compensate_only=True）严禁再次执行停用更新，避免误杀已恢复启用的路由。
        if not compensate_only:
            models.ResultTable.objects.filter(
                bk_tenant_id=bk_tenant_id,
                table_id__in=virtual_table_ids,
                data_label=data_label,
            ).update(is_enable=False, is_deleted=True, last_modify_time=timezone.now())

        # 2. 刷新涉及空间（含关联 bkcc 空间）的 space_to_result_table 路由（按租户校验并去重）
        affected_spaces = self._resolve_affected_spaces(
            bk_tenant_id=bk_tenant_id,
            bk_biz_ids={row["bk_biz_id"] for row in virtual_rows},
            space_type=space_type,
            space_id=space_id,
        )
        pushed_spaces: set[tuple[str, str]] = set()
        for target_space_type, target_space_id in affected_spaces:
            _push_space_routes(
                target_space_type,
                target_space_id,
                bk_tenant_id=bk_tenant_id,
                pushed_spaces=pushed_spaces,
                caller="CleanLogRouter",
            )

        # 3. 刷新 data_label_to_result_table 路由
        SpaceTableIDRedis().push_data_label_table_ids(
            data_label_list=[data_label],
            bk_tenant_id=bk_tenant_id,
            is_publish=True,
        )

        # 4. 二次确认仍处于停用/软删状态的虚拟表后删除 Redis 详情、广播删除频道并清空 data_label，
        #    避免并发误删期间重新启用的路由，且确保中途失败可按原 data_label 重试补偿。
        still_inactive_table_ids = finalize_inactive_virtual_tables(
            bk_tenant_id=bk_tenant_id,
            candidate_table_ids=virtual_table_ids,
            data_label=data_label,
        )

        logger.info(
            "CleanLogRouter: cleaned %d virtual table(s) for tenant [%s] data_label [%s] (compensate_only=%s)",
            len(still_inactive_table_ids),
            bk_tenant_id,
            data_label,
            compensate_only,
        )


class GetLogClusteringRoutesStatusResource(Resource):
    """只读查询日志聚类虚拟路由状态，供日志平台核对路由集合、存储、别名与补发状态。"""

    class RequestSerializer(serializers.Serializer):
        bk_tenant_id = TenantIdField(label="租户ID")
        space_type = serializers.CharField(label="空间类型")
        space_id = serializers.CharField(label="空间ID")
        data_labels = serializers.ListField(
            child=serializers.CharField(), min_length=1, label="数据标签列表"
        )

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        import json

        from django.conf import settings

        from metadata.models.space.constants import RESULT_TABLE_DETAIL_KEY
        from metadata.models.space.utils import reformat_table_id
        from metadata.utils.redis_tools import RedisTools

        bk_tenant_id = validated_request_data["bk_tenant_id"]
        space_type = validated_request_data["space_type"]
        space_id = validated_request_data["space_id"]
        data_labels = list(dict.fromkeys(validated_request_data["data_labels"]))
        models.Space.objects.get(space_type_id=space_type, space_id=space_id, bk_tenant_id=bk_tenant_id)

        rows = list(
            models.ResultTable.objects.filter(
                bk_tenant_id=bk_tenant_id,
                data_label__in=data_labels,
                table_id__startswith=LOG_VIRTUAL_TABLE_PREFIX,
            ).values("table_id", "data_label", "is_enable", "is_deleted", "default_storage")
        )
        table_ids = [row["table_id"] for row in rows]
        storages = {
            storage["table_id"]: storage
            for storage in models.ESStorage.objects.filter(
                bk_tenant_id=bk_tenant_id, table_id__in=table_ids
            ).values("table_id", "storage_cluster_id", "origin_table_id")
        }

        alias_map: dict[str, dict[str, str]] = {}
        for alias in models.ESFieldQueryAliasOption.objects.filter(
            bk_tenant_id=bk_tenant_id, table_id__in=table_ids, is_deleted=False
        ).values("table_id", "query_alias", "field_path"):
            alias_map.setdefault(alias["table_id"], {})[alias["query_alias"]] = alias["field_path"]

        redis_fields = []
        for table_id in table_ids:
            field = reformat_table_id(table_id) if len(table_id.split(".")) <= 2 else table_id
            if settings.ENABLE_MULTI_TENANT_MODE:
                field = f"{field}|{bk_tenant_id}"
            redis_fields.append(field)
        redis_details: dict[str, dict] = {}
        if redis_fields:
            for table_id, raw_value in zip(
                table_ids, RedisTools.hmget(RESULT_TABLE_DETAIL_KEY, redis_fields) or []
            ):
                if not raw_value:
                    continue
                try:
                    detail = json.loads(raw_value)
                except (TypeError, ValueError):
                    continue
                if isinstance(detail, dict):
                    redis_details[table_id] = detail

        child_ids = set()
        parsed_tables = {}
        for table_id in table_ids:
            parsed = _parse_clustering_virtual_table_id(table_id)
            if parsed:
                parsed_tables[table_id] = parsed
                child_ids.add(parsed.child_id)
        pending_sink_by_child = {}
        if child_ids:
            pending_sink_by_child = {
                str(index_id): pk
                for pk, index_id in models.LogClusteringSinkConfig.objects.filter(
                    bk_tenant_id=bk_tenant_id,
                    route_sync_pending=True,
                    binding__index_id__in=child_ids,
                ).values_list("pk", "binding__index_id")
            }

        tables = {}
        for row in rows:
            table_id = row["table_id"]
            storage = storages.get(table_id) or {}
            redis_detail = redis_details.get(table_id) or {}
            parsed = parsed_tables.get(table_id)
            pending_sink_pk = pending_sink_by_child.get(parsed.child_id) if parsed else None
            tables[table_id] = {
                "data_label": row["data_label"],
                "is_enable": row["is_enable"],
                "is_deleted": row["is_deleted"],
                "default_storage": row["default_storage"],
                "storage_cluster_id": storage.get("storage_cluster_id"),
                "origin_table_id": storage.get("origin_table_id"),
                "query_alias_settings": alias_map.get(table_id, {}),
                "route_sync_pending": pending_sink_pk is not None,
                "pending_sink_pk": pending_sink_pk,
                "redis_published": bool(redis_detail),
                "redis_storage_id": redis_detail.get("storage_id"),
                "redis_data_label": redis_detail.get("data_label"),
                "redis_field_alias": redis_detail.get("field_alias") or {},
            }
        return {"tables": tables, "pending_sink_pks": sorted(set(pending_sink_by_child.values()))}

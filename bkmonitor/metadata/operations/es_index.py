"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
import logging
from collections import defaultdict

from rest_framework import serializers

from metadata.models import ESStorage, ResultTable
from metadata.utils import es_tools

from .registry import operation

logger = logging.getLogger("metadata")


class Cluster(serializers.Serializer):
    storage_cluster_id = serializers.IntegerField(min_value=1)


class Tables(serializers.Serializer):
    table_ids = serializers.ListField(child=serializers.CharField(), allow_empty=False)


class Inspect(serializers.Serializer):
    storage_cluster_id = serializers.IntegerField(min_value=1, required=False)
    table_ids = serializers.ListField(child=serializers.CharField(), allow_empty=False, required=False)

    def validate(self, attrs):
        if len(attrs) != 1:
            raise serializers.ValidationError("请指定 storage_cluster_id 或 table_ids 其中之一")
        return attrs


class Rotate(Tables):
    force = serializers.BooleanField(default=False, label="允许索引未完全就绪时切换别名")


class Move(Tables):
    force_move = serializers.BooleanField(default=False)
    dry_run = serializers.BooleanField(default=False)


class Shards(serializers.Serializer):
    table_id = serializers.CharField()
    number_of_shards = serializers.IntegerField(min_value=1, allow_null=True, label="主分片数，null 恢复默认值")


class Settings(serializers.Serializer):
    items = Shards(many=True, allow_empty=False)


def _storages(tenant, **filters):
    return ESStorage.objects.filter(bk_tenant_id=tenant, **filters)


@operation("es_cluster.inspect", Cluster, asynchronous=True)
def inspect_cluster(tenant, storage_cluster_id):
    """查询集群健康和节点分配属性。"""
    client = es_tools.get_client(bk_tenant_id=tenant, cluster_id=storage_cluster_id)
    return {
        "health": client.cluster.health(),
        "nodes": client.cat.nodes(format="json", h="name,ip,node.role"),
        "attributes": client.cat.nodeattrs(format="json", h="node,attr,value"),
    }


def _inspect_group(storages, items):
    client = storages[0].es_client
    # 单次拉取集群状态和别名，按写入端的日期定位实际写索引。
    health = client.cluster.health(level="indices")
    aliases = defaultdict(list)
    for row in client.cat.aliases(format="json", h="alias,index"):
        aliases[row["alias"]].append(row["index"])
    for es in storages:
        alias = f"write_{es.write_now.strftime(es.date_format)}_{es.index_name}"
        indices = []
        for index in aliases[alias]:
            info = health["indices"].get(index, {})
            indices.append(dict(index=index, status=info.get("status"), physical_shards=info.get("number_of_shards")))
        items[es.table_id].update(
            success=True,
            storage_cluster_id=es.storage_cluster_id,
            cluster_status=health["status"],
            write_alias=alias,
            write_indices=indices,
            configured_shards=json.loads(es.index_settings or "{}").get("number_of_shards"),
        )


@operation("es_index.inspect", Inspect, asynchronous=True)
def inspect_indices(tenant, table_ids=None, storage_cluster_id=None):
    """按结果表或集群查询写别名、索引健康和分片数。集群查询仅含启用实体表。"""
    if table_ids:
        rows = _storages(tenant, table_id__in=table_ids)
    else:
        enabled = ResultTable.objects.filter(bk_tenant_id=tenant, is_enable=True, is_deleted=False).values("table_id")
        rows = _storages(tenant, storage_cluster_id=storage_cluster_id, table_id__in=enabled)
    groups = defaultdict(list)
    items = {tid: dict(table_id=tid, success=False, error="结果表不存在或为虚拟表") for tid in table_ids or []}
    for es in rows.only(
        "table_id",
        "origin_table_id",
        "storage_cluster_id",
        "bk_tenant_id",
        "time_zone",
        "date_format",
        "index_settings",
    ):
        if not es.origin_table_id:
            groups[es.storage_cluster_id].append(es)
            items[es.table_id] = dict(table_id=es.table_id, success=False)
    for group in groups.values():
        try:
            _inspect_group(group, items)
        except Exception as exc:
            logger.exception("ES cluster inspection failed: %s", group[0].storage_cluster_id)
            for es in group:
                if not items[es.table_id]["success"]:
                    items[es.table_id]["error"] = type(exc).__name__
    return {"items": list(items.values())}


def _batch(tenant, table_ids, action):
    storages = {es.table_id: es for es in _storages(tenant, table_id__in=table_ids)}
    items = []
    for tid in dict.fromkeys(table_ids):
        item = {"table_id": tid, "success": False}
        items.append(item)
        es = storages.get(tid)
        if not es or es.origin_table_id:
            item["error"] = "结果表不存在或为虚拟表"
            continue
        try:
            action(es, item)
            item["success"] = True
        except Exception as exc:
            logger.exception("ES operation failed: %s", tid)
            item["error"] = type(exc).__name__
    return {"items": items}


@operation("es_index.rotate", Rotate, write=True, asynchronous=True)
def rotate(tenant, table_ids, force=False):
    """创建新物理索引并切换读写别名。重复提交会再次滚动。"""

    def apply(es, item):
        item["stage"] = "create"
        if es.update_index_v2(force_rotate=True) is False:
            item["stage"] = "disabled"
            raise ValueError("结果表未启用索引管理")
        item["stage"] = "locate"
        info = es.current_index_info()
        item["new_index"] = es.make_index_name(info["datetime_object"], info["index"])
        item["stage"] = "aliases"
        es.create_or_update_aliases(ahead_time=es.slice_gap, force_rotate=force, strict=True)
        item["stage"] = "complete"

    return _batch(tenant, table_ids, apply)


@operation("es_index.move_write_alias", Move, write=True, asynchronous=True)
def move_write_alias(tenant, table_ids, force_move=False, dry_run=False):
    """将前一天的写别名迁移到最新索引，默认只处理旧索引为 red 的情况。"""

    def apply(es, item):
        item["action"] = (
            ESStorage.move_last_day_write_alias(es, force_move=force_move, dry_run=dry_run, output=logger.info)
            or "skipped"
        )

    return _batch(tenant, table_ids, apply)


@operation("es_index.update_settings", Settings, write=True)
def update_settings(tenant, items):
    """调整 Metadata 主分片数，不滚动索引。"""
    targets = {row["table_id"]: row["number_of_shards"] for row in items}

    def apply(es, item):
        settings = json.loads(es.index_settings or "{}")
        target = targets[es.table_id]
        item["before"] = settings.get("number_of_shards")
        if target is None:
            settings.pop("number_of_shards", None)
        else:
            settings["number_of_shards"] = target
        es.index_settings = json.dumps(settings)
        es.save(update_fields=["index_settings"])
        item["after"] = target

    return _batch(tenant, list(targets), apply)

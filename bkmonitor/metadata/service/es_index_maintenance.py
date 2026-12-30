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
import json
from fnmatch import fnmatchcase

import elasticsearch
import elasticsearch5
import elasticsearch6
from django.utils import timezone as django_timezone

from bkmonitor.utils.elasticsearch.curator import IndexList
from bkmonitor.utils.time_tools import datetime_str_to_datetime
from metadata.models.constants import ES_ALIAS_EXPIRED_DELAY_DAYS
from metadata.models.es_index_operation import ESIndexOperation
from metadata.models.es_snapshot import EsSnapshotIndice
from metadata.utils import es_tools


def _maintenance_times(storage, aliases, ahead_days, days):
    """仅在日期保护或别名可能到期时重算对应索引，使用原有表时间语义。"""
    table_now = storage.now
    now = django_timezone.now()
    yield now, table_now, aliases
    if not ahead_days:
        return
    last_day = django_timezone.localdate(now, django_timezone.get_default_timezone()) + datetime.timedelta(
        days=ahead_days
    )
    changes = {}
    for name, info in aliases.items():
        match = storage.index_re_v2.fullmatch(name)
        if not match:
            continue
        stamps = [storage.get_alias_datetime_str(alias) for alias in info["aliases"]]
        for stamp in [match["datetime"], *stamps]:
            if not stamp:
                continue
            try:
                date = datetime_str_to_datetime(stamp, storage.date_format, storage.time_zone)
            except ValueError:
                continue
            due = date + datetime.timedelta(days=days)
            at = now + (due - table_now)
            if at > now and django_timezone.localdate(at, django_timezone.get_default_timezone()) <= last_day:
                changes.setdefault(due, {})[name] = info
    for due, subset in sorted(changes.items()):
        yield now + (due - table_now), due, subset


def _plan_sizes(storage):
    """仅生成删除计划时独立估算容量，统计不可用不阻塞标记。"""
    try:
        stats = storage.es_client.indices.stats(index=storage.search_format_v2(), metric="store")
    except (
        TimeoutError,
        elasticsearch.ElasticsearchException,
        elasticsearch5.ElasticsearchException,
        elasticsearch6.ElasticsearchException,
    ):
        return {}
    return {
        name: info.get("total", {}).get("store", {}).get("size_in_bytes")
        for name, info in stats.get("indices", {}).items()
    }


def plan_cleanup(storage, aliases, ahead_days, current_groups, empty_indices, *, latest):
    sizes = None
    if empty_indices:
        sizes = _plan_sizes(storage)
        ESIndexOperation.mark(storage, storage.storage_cluster_id, empty_indices, "EMPTY", index_sizes=sizes)
    delay = storage.retention + ES_ALIAS_EXPIRED_DELAY_DAYS
    for at, when, subset in _maintenance_times(storage, aliases, ahead_days, delay):
        groups = (
            current_groups
            if subset is aliases
            else storage.group_expired_alias(subset, storage.retention, evaluation_time=when)
        )
        deletes, remove_aliases = [], []
        for name in subset:
            group = groups[name]
            if when.strftime(storage.date_format) in name or storage._is_ahead_index_without_alias(name, subset, when):
                continue
            if group["not_expired_alias"] or name == latest:
                if group["expired_alias"]:
                    remove_aliases.append(name)
            else:
                if ahead_days and not subset[name]["aliases"]:
                    stamp = storage.index_re_v2.fullmatch(name)["datetime"]
                    if datetime_str_to_datetime(
                        stamp, storage.date_format, storage.time_zone
                    ) > when - datetime.timedelta(days=delay):
                        continue
                deletes.append(name)
        if deletes and sizes is None:
            sizes = _plan_sizes(storage)
        for reason, names in (("EXPIRED", deletes), ("ALIAS", remove_aliases)):
            ESIndexOperation.mark(
                storage,
                storage.storage_cluster_id,
                names,
                reason,
                scheduled_at=at,
                index_sizes=sizes if reason == "EXPIRED" else None,
            )


def plan_reallocation(storage, aliases, ahead_days):
    planned = {}
    for at, when, subset in _maintenance_times(storage, aliases, ahead_days, storage.warm_phase_days):
        for name in storage._reallocation_candidates(subset, when):
            planned.setdefault(name, at)
    return planned


def mark_reallocation(storage, ilo, planned):
    sizes = {}
    batches = {}
    shard_counts = {}
    for name in ilo.indices:
        if name in planned:
            batches.setdefault(planned[name], []).append(name)
            # Curator 已经取到每个索引的主分片及副本配置，无需额外查询。
            info = ilo.index_info.get(name, {})
            sizes[name] = info.get("size_in_bytes")
            if info.get("number_of_shards") and info.get("number_of_replicas") is not None:
                shard_counts[name] = int(info["number_of_shards"]) * (1 + int(info["number_of_replicas"]))
    for at, names in batches.items():
        ESIndexOperation.mark(
            storage,
            storage.storage_cluster_id,
            names,
            "WARM",
            scheduled_at=at,
            index_sizes=sizes,
            shard_counts=shard_counts,
        )


def _eligible_for_queued_delete(storage, task, aliases):
    """复用过期别名规则，执行阶段不修改任何别名。"""
    name = task.index_name
    groups = storage.group_expired_alias(aliases, storage.retention)
    if name not in groups or groups[name]["not_expired_alias"]:
        return False
    if storage.now.strftime(storage.date_format) in name:
        return False
    if task.reason == "HISTORY":
        return True
    if storage._is_ahead_index_without_alias(name, aliases):
        return False
    # 别名已移除时不能仅凭空的别名集合判过期，保留期可能在排队期间被延长。
    if not aliases[name]["aliases"]:
        stamp = storage.index_re_v2.fullmatch(name)["datetime"]
        index_time = datetime_str_to_datetime(stamp, storage.date_format, storage.time_zone)
        if index_time > storage.now - datetime.timedelta(days=storage.retention + ES_ALIAS_EXPIRED_DELAY_DAYS):
            return False
    return (
        not storage.have_snapshot_conf
        or EsSnapshotIndice.objects.filter(
            bk_tenant_id=storage.bk_tenant_id, table_id=storage.table_id, index_name=name
        ).exists()
    )


def execute_index_operation(storage, task, check_lease, *, config=None):
    """按最新配置和目标集群状态复判。条件失效取消，查询异常交给任务层重试。"""

    def submit(request, target=None, **kwargs):
        # 请求返回或连接中断后才记录提交。进程提前退出时由恢复路径重新复判。
        try:
            response = request(index=name, **kwargs)
        except Exception:
            task.submitting(target)
            raise
        task.submitting(target)
        return response.get("acknowledged")

    name = task.index_name
    if task.reason in ("HISTORY", "HISTORY_ALIAS"):
        from metadata.models.storage import StorageClusterRecord

        if (
            task.cluster_id == storage.storage_cluster_id
            or not StorageClusterRecord.objects.filter(
                bk_tenant_id=storage.bk_tenant_id,
                table_id=storage.table_id,
                cluster_id=task.cluster_id,
                is_current=False,
                is_deleted=False,
            ).exists()
        ):
            return False
        client = es_tools.get_client(bk_tenant_id=storage.bk_tenant_id, cluster_id=task.cluster_id)
    else:
        if storage.storage_cluster_id != task.cluster_id:
            return False
        client = storage.es_client

    deleting = not task.warm
    if deleting:
        try:
            long_term_indices = json.loads(storage.long_term_storage_settings or "[]")
        except (TypeError, ValueError):
            long_term_indices = []
        if not isinstance(long_term_indices, list):
            long_term_indices = []
        if name in long_term_indices or not storage.can_delete():
            return False

    if task.reason == "EMPTY":
        # 比较最新索引需要读取同表别名，文档与未刷新写入统计只查询目标索引。
        _, candidates = storage.get_rotation_state()
        if name not in candidates or not storage._get_empty_indices([name], index=name):
            return False
    else:
        try:
            aliases = client.indices.get_alias(index=name)
        except (elasticsearch5.NotFoundError, elasticsearch.NotFoundError, elasticsearch6.NotFoundError):
            return False
        if name not in aliases:
            return False
        if task.operation == ESIndexOperation.DELETE_ALIAS:
            if storage.now.strftime(storage.date_format) in name:
                return False
            group = storage.group_expired_alias(aliases, storage.retention).get(name)
            if not group or not group["expired_alias"]:
                return False
            if not group["not_expired_alias"]:
                # 全部别名过期时，仅当前集群仍受保护的最新索引允许单独清理别名。
                if task.reason != "ALIAS":
                    return False
                latest, _ = storage._latest_index(client.indices.get_alias(index=storage.search_format_v2()))
                if name != latest:
                    return False
            expired = group["expired_alias"]
            check_lease()
            return submit(client.indices.delete_alias, {"aliases": expired}, name=",".join(expired))
        if deleting:
            if not _eligible_for_queued_delete(storage, task, aliases):
                return False
        elif storage.warm_phase_days <= 0 or name not in storage._reallocation_candidates(aliases):
            return False

    if deleting:
        if config and config.get("size_intervals"):
            try:
                info = client.indices.stats(index=name, metric="store")
                task.index_size_bytes = info["indices"][name]["total"]["store"]["size_in_bytes"]
            except (
                KeyError,
                TimeoutError,
                elasticsearch.ElasticsearchException,
                elasticsearch5.ElasticsearchException,
                elasticsearch6.ElasticsearchException,
            ):
                task.index_size_bytes = None
        check_lease()
        try:
            return submit(client.indices.delete)
        except (elasticsearch5.NotFoundError, elasticsearch.NotFoundError, elasticsearch6.NotFoundError):
            # 上一次请求超时但 ES 已完成删除。
            return True

    settings = {
        k: storage.warm_phase_settings[k] for k in ("allocation_attr_name", "allocation_attr_value", "allocation_type")
    }
    ilo = IndexList(client, index_names=[name])
    ilo.filter_allocated(
        key=settings["allocation_attr_name"],
        value=settings["allocation_attr_value"],
        allocation_type=settings["allocation_type"],
    )
    check_lease()
    if not ilo.indices:
        # 分配规则已写入不代表迁移完成。
        task.submitting(settings)
        return True
    ilo.filter_closed()
    if not ilo.indices:
        return False
    # Curator.do_action 不返回 acknowledged。单索引按相同规则提交并保留响应。
    key = f"index.routing.allocation.{settings['allocation_type']}.{settings['allocation_attr_name']}"
    return submit(client.indices.put_settings, settings, body={key: settings["allocation_attr_value"]})


def confirm_index_operation(task):
    """只确认提交时的目标。确认期限内不重复提交。"""
    client = es_tools.get_client(bk_tenant_id=task.bk_tenant_id, cluster_id=task.cluster_id)
    name = task.index_name
    if task.operation == ESIndexOperation.DELETE:
        return client.indices.exists(index=name) is False
    try:
        if task.operation == ESIndexOperation.DELETE_ALIAS:
            aliases = client.indices.get_alias(index=name)[name]["aliases"]
            return not set(task.target["aliases"]).intersection(aliases)
        state = client.cluster.state(
            index=name,
            metric="routing_table,nodes",
            filter_path="routing_table.indices.*.shards,nodes.*.attributes,nodes.*.name,nodes.*.transport_address",
        )
    except (elasticsearch5.NotFoundError, elasticsearch.NotFoundError, elasticsearch6.NotFoundError):
        return True
    routing = state.get("routing_table", {}).get("indices", {}).get(name)
    if not routing:
        return client.indices.exists(index=name) is False
    target = task.target
    key = target["allocation_attr_name"]
    patterns = str(target["allocation_attr_value"]).split(",")
    shards = routing.get("shards", {})
    for copies in shards.values():
        if not copies:
            return False
        for copy in copies:
            if copy.get("state") != "STARTED":
                return False
            node = state.get("nodes", {}).get(copy.get("node"))
            if not node:
                return False
            host = node.get("transport_address", "").rpartition(":")[0]
            attrs = dict(
                node.get("attributes", {}), _name=node.get("name", ""), _id=copy["node"], _ip=host, _publish_ip=host
            )
            matches = any(fnmatchcase(attrs.get(key, ""), v.strip()) for v in patterns)
            if matches == (target["allocation_type"] == "exclude"):
                return False
    return bool(shards)

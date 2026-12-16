"""按租户和索引集检查或修复日志聚类模板表。默认只预览。"""

import json
import re

from django.core.management.base import BaseCommand, CommandError

from metadata import models
from metadata.models.data_link.log_clustering import pattern_allocation


def index_changes(storage, hot, policy):
    """只处理当前实体表的精确索引名，保留无关分配约束。"""
    changes = {}
    # 重开聚类可能已经清空 Metadata 的转暖配置，存量索引仍保留旧分配规则。
    warm = storage.warm_phase_settings
    cold = {}
    if policy.get("warm_attr_name") and policy.get("warm_attr_value"):
        cold[f"index.routing.allocation.include.{policy['warm_attr_name']}"] = policy["warm_attr_value"]
    if warm:
        key = f"index.routing.allocation.{warm['allocation_type']}.{warm['allocation_attr_name']}"
        cold[key] = warm["allocation_attr_value"]
    names = storage.get_index_names()
    if not names:
        raise ValueError("未找到物理索引")
    for name in names:
        if not storage.index_re_common.fullmatch(name):
            raise ValueError(f"非目标索引 {name}")
        settings = storage.es_client.indices.get_settings(index=name, flat_settings=True)[name]["settings"]
        patch = {k: v for k, v in hot.items() if settings.get(k) != v}
        for key, value in cold.items():
            if key not in hot and settings.get(key) == value:
                patch[key] = None
        if patch:
            changes[name] = patch
    return changes


def verify_shards(storage, hot):
    """ES 接受路由设置后分片仍可能在搬迁，未全部落热前不能通过验收。"""
    key, value = next(iter(hot.items()))
    attr = key.removeprefix("index.routing.allocation.include.")
    for name in storage.get_index_names():
        state = storage.es_client.cluster.state(index=name, metric="nodes,routing_table")
        shards = state["routing_table"]["indices"][name]["shards"]
        if not shards or any(
            shard["state"] != "STARTED" or state["nodes"][shard["node"]]["attributes"].get(attr) != value
            for copies in shards.values()
            for shard in copies
        ):
            raise ValueError(f"{name} 分片尚未全部落热，请等待迁移完成后再预览")


class Command(BaseCommand):
    help = "检查日志聚类 Pattern 热存储；指定 --apply 才修改当前集群的实体表和物理索引"

    def add_arguments(self, parser):
        parser.add_argument("--tenant", required=True)
        parser.add_argument("--index-set-ids", nargs="+", type=int, required=True)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        tenant = options["tenant"]
        targets = dict.fromkeys(options["index_set_ids"])
        sinks = models.LogClusteringSinkConfig.objects.filter(bk_tenant_id=tenant).only("table_id", "pattern_store")
        for sink in sinks:
            table_id = (sink.pattern_store or {}).get("table_id", "")
            match = re.fullmatch(r"\w+\.index_set_(\d+)_pattern", table_id)
            if match and int(match[1]) in targets:
                key = int(match[1])
                if targets[key] is not None:
                    raise CommandError(f"索引集 {key} 对应多个 Sink")
                targets[key] = sink

        failed = []
        for key, sink in targets.items():
            try:
                if sink is None:
                    raise ValueError("未找到对应聚类 Sink")
                self.reconcile(tenant, sink, options["apply"])
            except Exception as exc:
                failed.append(key)
                self.stderr.write(f"{key}: {exc}")
        if failed:
            raise CommandError(f"未通过检查的索引集 {failed}")

    def reconcile(self, tenant, sink, apply):
        tables = models.ESStorage.objects.filter(bk_tenant_id=tenant)
        source = tables.get(table_id=sink.table_id)
        storage = tables.get(table_id=sink.pattern_store["table_id"])
        if (
            storage.origin_table_id
            or not storage.need_create_index
            or source.table_id == storage.table_id
            or storage.storage_cluster_id != source.storage_cluster_id
            or storage.storage_cluster_id != sink.pattern_store["cluster_id"]
        ):
            raise ValueError("非独立受管实体表或存储集群不一致，请人工核对")

        hot, policy = pattern_allocation(storage.storage_cluster)
        if not hot and (source.warm_phase_days or storage.warm_phase_days):
            raise ValueError("集群未开启冷热但表仍配置转冷，请核实集群策略")
        settings = json.loads(storage.index_settings or "{}")
        settings.update(hot)
        desired = dict(retention=source.retention, warm_phase_days=0, warm_phase_settings={}, index_settings=settings)
        before = {k: getattr(storage, k) for k in desired}
        before["index_settings"] = json.loads(storage.index_settings or "{}")
        diff = [k for k in desired if desired[k] != before[k]]
        changes = index_changes(storage, hot, policy) if hot else {}
        self.stdout.write(f"{storage.table_id} 变更字段={diff} 索引变更={changes}")
        if apply:
            for name, patch in changes.items():
                storage.es_client.indices.put_settings(index=name, body=patch)
            if hot and index_changes(storage, hot, policy):
                raise ValueError("ES 分配设置回读不一致")
            if diff:
                for key in diff:
                    setattr(storage, key, json.dumps(settings) if key == "index_settings" else desired[key])
                storage.save(update_fields=diff)
                storage.refresh_from_db()
                if (
                    any(getattr(storage, k) != v for k, v in desired.items() if k != "index_settings")
                    or json.loads(storage.index_settings) != settings
                ):
                    raise ValueError("存储配置回读不一致")
        if hot and (apply or not changes):
            verify_shards(storage, hot)
        if apply or not (diff or changes):
            self.stdout.write(f"{storage.table_id} 检查通过")

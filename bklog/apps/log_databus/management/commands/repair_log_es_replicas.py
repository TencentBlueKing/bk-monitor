"""V4 迁移前检查 Transfer 采集项，仅为确认的内置单数据节点 ES 降低副本。"""

import logging
import os
import re
from collections import Counter
from contextlib import ExitStack, nullcontext
from copy import copy

import yaml
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.api import TransferApi
from apps.log_databus.constants import (
    BUILT_IN_MAX_DATAID,
    BUILT_IN_MIN_DATAID,
    STORAGE_CLUSTER_TYPE,
    ETLProcessorChoices,
)
from apps.log_databus.handlers.storage import StorageHandler
from apps.log_databus.management.commands.migrate_log_collectors_to_v4 import get_request_for_collector, get_scope
from apps.log_databus.models import CollectorConfig
from apps.log_databus.tasks.collector import modify_result_table_sync
from apps.log_esquery.utils.es_client import get_es_client
from apps.log_search.constants import CollectorScenarioEnum
from apps.log_search.models import LogIndexSet
from apps.utils.local import temporary_request


class Blocked(Exception):
    """可安全输出的阻塞原因。"""


def builtin_collectors():
    path = os.getenv("BK_LOG_BUILTIN_COLLECT_CONFIG_PATH")
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as stream:
            entries = yaml.safe_load(stream)["builtin_collect"]
        result = {}
        for entry in entries:
            data_id = int(entry["dataId"])
            if data_id in result:
                raise CommandError("内置清单存在重复 DataID")
            if BUILT_IN_MIN_DATAID <= data_id <= BUILT_IN_MAX_DATAID:
                result[data_id] = entry["moduleName"].replace("-", "_")
        return result
    except (OSError, KeyError, TypeError, AttributeError, ValueError, yaml.YAMLError):
        raise CommandError("无法读取内置采集清单，请检查 BK_LOG_BUILTIN_COLLECT_CONFIG_PATH") from None


def is_builtin(collector, tenant, manifest):
    return (
        tenant == settings.BK_APP_TENANT_ID
        and collector.bk_biz_id == collector.get_bk_biz_id() == settings.BLUEKING_BK_BIZ_ID
        and collector.collector_scenario_id == CollectorScenarioEnum.CUSTOM.value
        and collector.bk_app_code == settings.APP_CODE
        and collector.collector_config_name_en
        and manifest.get(collector.bk_data_id) == collector.collector_config_name_en
    )


def read_storage(collector):
    # 独立禁用结果表缓存，避免读到迁移或修复前的旧值。
    read_table = copy(TransferApi.get_result_table)
    read_table.cache_time = 0
    table = read_table({"table_id": collector.table_id})
    if (
        table["table_id"] != collector.table_id
        or table["bk_data_id"] != collector.bk_data_id
        or not table["is_enable"]
        or table["default_storage"] != STORAGE_CLUSTER_TYPE
    ):
        raise Blocked("Metadata 结果表、DataID、启停状态或存储类型不一致")
    storage = TransferApi.get_result_table_storage(
        {"result_table_list": collector.table_id, "storage_type": STORAGE_CLUSTER_TYPE}
    )[collector.table_id]
    config = storage["cluster_config"]
    if not LogIndexSet.objects.filter(
        pk=collector.index_set_id, collector_config_id=collector.pk, storage_cluster_id=config["cluster_id"]
    ).exists():
        raise Blocked("采集项、索引集和存储集群绑定不一致")
    return storage


def client_for(storage):
    config = storage["cluster_config"]
    auth = storage["auth_info"]
    return get_es_client(
        version=config.get("version", ""),
        hosts=[config["domain_name"]],
        port=config["port"],
        scheme=config["schema"],
        username=auth.get("username"),
        password=auth.get("password"),
        verify_certs=config["schema"] == "https",
        timeout=10,
        max_retries=0,
    )


def check_allocation(client, name, shard):
    explanation = client.cluster.allocation_explain(body={"index": name, "shard": int(shard), "primary": False})
    decisions = explanation.get("node_allocation_decisions") or []
    reasons = {d["decider"] for node in decisions for d in node.get("deciders", []) if d["decision"] != "YES"}
    reason = (explanation.get("unassigned_info") or {}).get("reason")
    if (
        explanation.get("index") != name
        or explanation.get("shard") != int(shard)
        or explanation.get("primary") is not False
        or explanation.get("current_state") != "unassigned"
        or explanation.get("can_allocate") != "no"
        or reason not in {"INDEX_CREATED", "REPLICA_ADDED", "CLUSTER_RECOVERED"}
        or len(decisions) != 1
        or decisions[0].get("node_decision") != "no"
        or reasons != {"same_shard"}
        or not any(d["decider"] == "same_shard" and d["decision"] == "NO" for d in decisions[0]["deciders"])
    ):
        raise Blocked(f"{name} 分片 {shard} 未分配原因 {reason}，分配决策 {sorted(reasons)}，需人工检查")


def check_index(client, row):
    name = row["index"]
    # 写入前按精确名称确认 UUID，拒绝别名、重建的同名索引以及自动扩缩副本。
    actual = client.indices.get_settings(index=name)
    if set(actual) != {name}:
        raise Blocked(f"{name} 无法唯一定位物理索引")
    config = actual[name]["settings"]["index"]
    if not row.get("uuid") or config["uuid"] != row["uuid"] or config.get("auto_expand_replicas", "false") != "false":
        raise Blocked(f"{name} UUID 不一致或启用了自动扩缩副本")
    health = client.cluster.health(index=name, level="shards")
    index = health["indices"][name]
    replicas = int(config["number_of_replicas"])
    if (
        health["timed_out"]
        or health["number_of_data_nodes"] != 1
        or index["status"] != "yellow"
        or index["number_of_replicas"] != replicas
        or replicas != int(row["rep"])
        or replicas < 1
        or index["number_of_shards"] != int(row["pri"])
        or len(index["shards"]) != index["number_of_shards"]
    ):
        raise Blocked(f"{name} 集群或索引状态已变化，请重新预演")
    for shard, detail in index["shards"].items():
        if not detail["primary_active"] or detail["unassigned_shards"] != replicas:
            raise Blocked(f"{name} 分片 {shard} 尚未稳定")
        check_allocation(client, name, shard)


def inspect_indices(table_id):
    rows = StorageHandler.get_result_table_indices(table_id)
    if not rows:
        raise Blocked("无法确认受管物理索引，请检查 Metadata 探测结果")
    prefix = re.escape(table_id.replace(".", "_"))
    for row in rows:
        name = row.get("index") or ""
        if not re.fullmatch(r"[a-z0-9_.-]+", name) or not re.fullmatch(rf"(?:v2_)?{prefix}_\d+_\d+", name):
            raise Blocked("物理索引名称与结果表不匹配")
        if row["health"] not in {"yellow", "green"} or int(row["pri"]) <= 0:
            raise Blocked(f"{name} 健康状态 {row['health']} 或主分片数异常")
    return rows


def repair_index(client, row):
    name = row["index"]
    check_index(client, row)
    response = client.indices.put_settings(index=name, body={"index": {"number_of_replicas": 0}})
    if not response.get("acknowledged"):
        raise Blocked(f"{name} 设置未获确认")
    health = client.cluster.health(index=name, wait_for_status="green", timeout="20s", request_timeout=25)
    config = client.indices.get_settings(index=name)[name]["settings"]["index"]
    if (
        health["timed_out"]
        or health["status"] != "green"
        or config["uuid"] != row["uuid"]
        or int(config["number_of_replicas"]) != 0
        or int(config["number_of_shards"]) != int(row["pri"])
    ):
        raise Blocked(f"{name} 写后未通过健康或分片检查")


def sync_config(collector, original):
    if read_storage(collector) != original:
        raise Blocked("存储配置已变化，请重新预演")
    current = original["storage_config"]["index_settings"]
    if int(current["number_of_replicas"]) > 0:
        # Metadata 整体替换 index_settings。只提交此字段，不重建清洗规则或改动保留期。
        expected = {**current, "number_of_replicas": 0}
        modify_result_table_sync(
            {
                "table_id": collector.table_id,
                "bk_biz_id": collector.get_bk_biz_id(),
                "default_storage": STORAGE_CLUSTER_TYPE,
                "default_storage_config": {"index_settings": expected},
            }
        )
        saved = read_storage(collector)["storage_config"]
        if saved != {**original["storage_config"], "index_settings": expected}:
            raise Blocked("Metadata 存储配置回读不一致")
    if collector.storage_replies != 0:
        CollectorConfig.objects.filter(pk=collector.pk).update(storage_replies=0)
        collector.refresh_from_db(fields=["storage_replies"])
        if collector.storage_replies != 0:
            raise Blocked("采集项副本配置回读不一致")


class Command(BaseCommand):
    help = "检查 Transfer 采集项的 ES 副本。仅对明确确认的蓝鲸自带单数据节点集群降至零副本。"

    def add_arguments(self, parser):
        parser.add_argument("--bk_tenant_id", required=True)
        scope = parser.add_mutually_exclusive_group(required=True)
        scope.add_argument("--bk_biz_id", type=int)
        scope.add_argument("--all", action="store_true", help="检查该租户的所有 Transfer 采集项")
        parser.add_argument("--collector_config_ids", type=int, nargs="+", help="指定业务下的采集项 ID，以空格分隔")
        parser.add_argument("--builtin-only", action="store_true", help="仅处理清单可核实的内置采集项")
        parser.add_argument("--builtin-es-cluster-id", type=int, help="经部署方确认的蓝鲸自带单数据节点 ES 集群 ID")
        parser.add_argument("--confirm", action="store_true", help="确认接受零副本风险并执行修复，默认只预演")

    def handle(self, *args, **options):
        tenant = options["bk_tenant_id"].strip()
        biz = options["bk_biz_id"]
        ids = options["collector_config_ids"]
        apply = options["confirm"]
        if ids and (biz is None or any(i <= 0 for i in ids)):
            raise CommandError("请使用 --bk_biz_id 和有效的 --collector_config_ids")
        if apply and ((options["builtin_es_cluster_id"] or 0) <= 0 or not (ids or options["builtin_only"])):
            raise CommandError("正式执行须指定 --builtin-es-cluster-id，并使用 --builtin-only 或指定采集项 ID")
        selected = get_scope(tenant, biz, ids)
        manifest = builtin_collectors()
        if options["builtin_only"] and not manifest:
            raise CommandError("没有可核实的内置采集清单，无法执行 --builtin-only")
        self.stdout.write(f"mode={'APPLY' if apply else 'PREVIEW'} selected={len(selected)}")
        counts = Counter()
        level = logging.root.manager.disable
        # 避免将底层 API 的认证参数或异常响应写入升级报告。
        logging.disable(max(level, logging.CRITICAL))
        try:
            with ExitStack() as stack:
                clients = {}
                for pk in selected:
                    try:
                        status = self.run_one(pk, options, manifest, clients, stack)
                    except Blocked as exc:
                        status = f"BLOCKED {exc}"
                    except Exception as exc:
                        status = f"FAILED {type(exc).__name__}，请检查接口权限与实际写入状态"
                    counts[status.split()[0]] += 1
                    self.stdout.write(f"collector_config_id={pk} {status}")
        finally:
            logging.disable(level)
        self.stdout.write(" ".join(f"{key}={value}" for key, value in sorted(counts.items())) or "没有匹配的采集项")
        if counts["BLOCKED"] or counts["FAILED"]:
            raise CommandError("存在未完成的采集项，请回读 ES 和 Metadata 后重新预演")

    def run_one(self, pk, options, manifest, clients, stack):
        apply = options["confirm"]
        tenant = options["bk_tenant_id"].strip()
        biz = options["bk_biz_id"]
        with transaction.atomic() if apply else nullcontext():
            query = CollectorConfig.objects
            collector = (query.select_for_update() if apply else query).get(pk=pk)
            if biz is not None and collector.bk_biz_id != biz:
                raise Blocked("业务已变化")
            builtin = is_builtin(collector, tenant, manifest)
            if options["builtin_only"] and not builtin:
                return "SKIP 非内置或无法核实"
            if (
                collector.etl_processor != ETLProcessorChoices.TRANSFER.value
                or collector.storage_cluster_type != STORAGE_CLUSTER_TYPE
            ):
                return "SKIP 非 Transfer ES 采集项"
            if not collector.is_active:
                return "SKIP 停用采集项"
            if not collector.table_id or not collector.bk_data_id or not collector.index_set_id:
                raise Blocked("缺少结果表、DataID 或索引集")
            with temporary_request(get_request_for_collector(collector, tenant)):
                return self.process(collector, builtin, options, clients, stack)

    def process(self, collector, builtin, options, clients, stack):
        storage = read_storage(collector)
        cluster = storage["cluster_config"]
        cluster_id = cluster["cluster_id"]
        index_settings = storage["storage_config"]["index_settings"]
        remote = int(index_settings["number_of_replicas"])
        rows = inspect_indices(collector.table_id)
        yellow = [row for row in rows if row["health"] == "yellow"]
        self.stdout.write(
            f"collector_config_id={collector.pk} biz={collector.bk_biz_id} table={collector.table_id} "
            f"index_set={collector.index_set_id} builtin={bool(builtin)} cluster={cluster_id} "
            f"metadata={remote} local={collector.storage_replies} indices={len(rows)} yellow={len(yellow)}"
        )
        for row in yellow:
            self.stdout.write(f"  index={row['index']} health=yellow pri={row['pri']} rep={row['rep']}")
        if cluster["is_default_cluster"] is not True or options["builtin_es_cluster_id"] not in (None, cluster_id):
            return "BLOCKED 非目标默认集群，仅诊断" if yellow else "SKIP 非目标默认集群"
        key = (cluster_id, cluster["domain_name"], cluster["port"], cluster["schema"])
        if key not in clients:
            client = client_for(storage)
            stack.callback(client.transport.close)
            clients[key] = client
        client = clients[key]
        health = client.cluster.health()
        nodes = health["number_of_data_nodes"]
        self.stdout.write(f"  data_nodes={nodes}")
        if health["timed_out"] or health["status"] == "red" or nodes < 1:
            raise Blocked("ES 集群状态异常")
        if nodes > 1:
            return "BLOCKED 多数据节点集群，请人工检查分配" if yellow else "SKIP 多数据节点集群"
        if (
            remote < 0
            or "index.number_of_replicas" in index_settings
            or "index.auto_expand_replicas" in index_settings
            or "index" in index_settings
            or str(index_settings.get("auto_expand_replicas", False)).lower() != "false"
        ):
            raise Blocked("副本配置异常或启用了自动扩缩")
        if any(row["health"] == "green" and int(row["rep"]) != 0 for row in rows):
            raise Blocked("单节点与绿色索引的副本数不一致，请重新预演")
        if not yellow and remote == 0 and collector.storage_replies == 0:
            return "OK"
        for row in yellow:
            check_index(client, row)
        self.stdout.write(
            f"  target_replicas=0 physical_changes={len(yellow)} "
            f"metadata_change={remote != 0} local_change={collector.storage_replies != 0}"
        )
        if not builtin and not options["collector_config_ids"]:
            return "REVIEW 非内置或无法核实，请按业务显式指定采集项"
        if yellow:
            self.stdout.write("  分配检查通过，未分配副本仅受同分片不能共用数据节点的限制")
        if not options["confirm"]:
            return "WOULD_REPAIR 请确认集群为蓝鲸自带单数据节点 ES"
        if yellow and read_storage(collector) != storage:
            raise Blocked("存储配置已变化，取消索引修改")
        for row in yellow:
            repair_index(client, row)
        if any(row["health"] != "green" for row in inspect_indices(collector.table_id)):
            raise Blocked("仍有非绿色索引，未同步配置")
        fresh = client.cluster.health()
        if fresh["timed_out"] or fresh["number_of_data_nodes"] != 1 or fresh["status"] == "red":
            raise Blocked("集群状态已变化，取消配置同步")
        sync_config(collector, storage)
        if any(row["health"] != "green" or int(row["rep"]) != 0 for row in inspect_indices(collector.table_id)):
            raise Blocked("同步后索引未全部转绿或副本数不一致")
        return "REPAIRED"

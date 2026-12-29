import logging
from collections import Counter
from copy import copy
from functools import partial
from inspect import signature
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.api import TransferApi
from apps.log_clustering.models import ClusteringConfig
from apps.log_databus.constants import STORAGE_CLUSTER_TYPE, ETLProcessorChoices
from apps.log_databus.handlers.etl import transfer
from apps.log_databus.handlers.storage import StorageHandler
from apps.log_databus.models import CollectorConfig
from apps.log_databus.tasks import collector as collector_tasks
from apps.log_search.models import LogIndexSet, Space
from apps.utils.local import get_backend_username, temporary_request
from apps.utils.thread import generate_request


class PayloadCaptured(Exception):
    def __init__(self, params):
        super().__init__()
        self.params = params


class MigrationBlocked(Exception):
    pass


def check_es_index(table_id):
    # Metadata 已按管理索引版本筛选，StorageHandler 按日期和数字序号倒序排列。
    indices = StorageHandler.get_result_table_indices(table_id)
    if not indices or not indices[0].get("index"):
        raise MigrationBlocked("无法确认当前 ES 物理索引，请核对 Metadata 存储状态")
    index = indices[0]
    health = index.get("health") or "unknown"
    replicas = index.get("rep")
    detail = (
        f"es_index={index['index']} es_health={health} "
        f"es_primary_shards={index.get('pri', 'unknown')} es_replicas={replicas if replicas is not None else 'unknown'}"
    )
    if health == "yellow":
        raise MigrationBlocked(f"{detail}，请检查 ES 数据节点数量和目标索引的副本分配")
    if health != "green":
        raise MigrationBlocked(f"{detail}，等待当前物理索引恢复 green")
    return detail, replicas


def normalize_tenant_id(bk_tenant_id: str) -> str:
    """单租户升级参数使用 default，采集项和空间归属使用应用租户。"""
    tenant = bk_tenant_id.strip()
    if not settings.ENABLE_MULTI_TENANT_MODE and tenant == "default":
        return settings.BK_APP_TENANT_ID
    return tenant


def get_scope(bk_tenant_id, bk_biz_id, collector_ids):
    if not bk_tenant_id or bk_biz_id == 0:
        raise CommandError("请提供有效的 --bk_tenant_id 和 --bk_biz_id")
    if not settings.ENABLE_MULTI_TENANT_MODE and bk_tenant_id != settings.BK_APP_TENANT_ID:
        raise CommandError("--bk_tenant_id 与当前应用租户不一致")

    collectors = CollectorConfig.objects.all()
    if bk_biz_id is not None:
        if Space.get_tenant_id(bk_biz_id=bk_biz_id, is_need_default=False) != bk_tenant_id:
            raise CommandError("指定业务不属于该租户")
        collectors = collectors.filter(bk_biz_id=bk_biz_id)
    elif settings.ENABLE_MULTI_TENANT_MODE:
        spaces = Space.objects.filter(bk_tenant_id=bk_tenant_id).values("bk_biz_id")
        collectors = collectors.filter(bk_biz_id__in=spaces)

    if collector_ids:
        requested_ids = set(collector_ids)
        selected_ids = set(collectors.filter(pk__in=requested_ids).values_list("pk", flat=True))
        if missing_ids := sorted(requested_ids - selected_ids):
            raise CommandError(f"采集项不存在或不属于指定业务和租户 {missing_ids}")
        return sorted(selected_ids)

    collectors = collectors.filter(etl_processor=ETLProcessorChoices.TRANSFER.value)
    return list(
        collectors.exclude(table_id__isnull=True).exclude(table_id="").order_by("pk").values_list("pk", flat=True)
    )


def get_clean_rules(table):
    options = table.get("option") or {}
    if options.get("enable_log_v4_data_link") is not True:
        return []
    return (options.get("log_v4_data_link") or {}).get("clean_rules") or []


def get_field_names(table):
    names = {field["field_name"] for field in table["field_list"]}
    if table.get("is_time_field_only"):
        names.add("time")
    return names


def get_request_for_collector(collector, bk_tenant_id):
    if settings.ENABLE_MULTI_TENANT_MODE:
        data_tenant = Space.get_tenant_id(bk_biz_id=collector.get_bk_biz_id(), is_need_default=False)
        if data_tenant != bk_tenant_id:
            raise ValueError("采集项的数据归属空间与指定租户不一致")

    username = get_backend_username(peaceful=False, bk_tenant_id=bk_tenant_id)
    request = generate_request(username)
    request.user = SimpleNamespace(username=username, tenant_id=bk_tenant_id, is_authenticated=True)
    request.META["HTTP_X_BK_TENANT_ID"] = bk_tenant_id
    return request


def reject_create_result_table(params):
    raise ValueError(f"重存将创建结果表 {params['table_id']}，请核对采集项的原结果表")


def migrate_one(collector_id, bk_tenant_id, bk_biz_id, apply, state):
    with transaction.atomic():
        collectors = CollectorConfig.objects
        if apply:
            collectors = collectors.select_for_update()
        collector = collectors.get(pk=collector_id)
        state["table_id"] = collector.table_id
        if bk_biz_id is not None and collector.bk_biz_id != bk_biz_id:
            raise ValueError("采集项已离开指定业务")
        if collector.etl_processor != ETLProcessorChoices.TRANSFER.value:
            return "SKIP", "清洗引擎不是 Transfer"
        if not collector.table_id or not collector.bk_data_id or not collector.index_set_id:
            return "SKIP", "采集项缺少结果表、Data ID 或索引集"

        # 使用独立的 DataAPI 实例回读，避免读取迁移前的缓存。
        read_result_table = copy(TransferApi.get_result_table)
        read_result_table.cache_time = 0

        with temporary_request(get_request_for_collector(collector, bk_tenant_id)):
            baseline = read_result_table({"table_id": collector.table_id})
            if baseline["table_id"] != collector.table_id or baseline["bk_data_id"] != collector.bk_data_id:
                raise ValueError("Metadata 的结果表或 Data ID 与采集项不一致")
            if collector.is_active != baseline["is_enable"]:
                raise MigrationBlocked("采集项与 Metadata 结果表启停状态不一致")
            prepare_only = not collector.is_active
            metadata_v4 = bool(get_clean_rules(baseline))
            if collector.enable_v4 and metadata_v4:
                if prepare_only:
                    return "ALREADY_PREPARED_V4", "停用采集项已预置 V4 清洗规则"
                return "ALREADY_V4", "已开启 V4 并存在清洗规则"

            old_clustering = (
                ClusteringConfig.objects.filter(
                    collector_config_id=collector_id, signature_enable=True, access_finished=True
                )
                .exclude(bkdata_data_id__in=[0, collector.bk_data_id])
                .exclude(bkdata_data_id__isnull=True)
            )
            if old_clustering.exists() or (baseline.get("option") or {}).get("log_clustering_transfer_takeover_group"):
                return "SKIP", "采集项由旧聚类链路接管，需要按旧聚类迁移流程处理"

            # Metadata 已保存 V4 清洗规则时，只对齐本地标记。
            if metadata_v4:
                if not apply:
                    return "WOULD_RECONCILE_V4", "Metadata 已配置 V4，仅需对齐采集项标记"
                CollectorConfig.objects.filter(pk=collector_id).update(enable_v4=True)
                return "RECONCILED_V4", "已对齐采集项标记"

            es_detail, es_replicas = "", None
            # 停用时只保存配置，索引和写别名由 Metadata 在启用结果表时准备。
            if not prepare_only and baseline["default_storage"] == STORAGE_CLUSTER_TYPE:
                es_detail, es_replicas = check_es_index(collector.table_id)

            index_set = LogIndexSet.objects.get(pk=collector.index_set_id)
            baseline_fields = get_field_names(baseline)
            original_sync = collector_tasks.modify_result_table_sync
            original_clustering_delay = transfer.update_clustering_clean.delay

            def schedule_clustering(*args, **kwargs):
                transaction.on_commit(partial(original_clustering_delay, *args, **kwargs))

            def save_result_table(params):
                current = read_result_table({"table_id": collector.table_id})
                if current != baseline:
                    raise ValueError("Metadata 结果表在准备重存期间已变化，请重跑预览")
                state["submitted"] = True
                original_sync(params)

            def submit(params):
                nonlocal es_detail
                if (
                    params["table_id"] != collector.table_id
                    or params["bk_data_id"] != collector.bk_data_id
                    or params["default_storage"] != baseline["default_storage"]
                    or params["default_storage_config"]["cluster_id"] != index_set.storage_cluster_id
                ):
                    raise ValueError("重存的结果表、Data ID 或存储与现有配置不一致")
                proposed_fields = get_field_names(params)
                if proposed_fields != baseline_fields:
                    removed = sorted(baseline_fields - proposed_fields)
                    added = sorted(proposed_fields - baseline_fields)
                    raise ValueError(f"重存会改变 Metadata 字段，新增={added}，删除={removed}")

                rules = get_clean_rules(params)
                if not rules:
                    raise ValueError("重存生成的 Metadata V4 清洗规则为空")
                state["rules"] = rules
                if es_detail:
                    index_settings = params["default_storage_config"].get("index_settings") or {}
                    save_replicas = index_settings.get("number_of_replicas")
                    if save_replicas is not None:
                        es_detail += f" es_save_replicas={save_replicas}"
                        if es_replicas is not None and str(es_replicas) != str(save_replicas):
                            es_detail += "；物理索引与重存配置的副本数不一致，请核对 ES 与 BKLog 存储配置"
                if not apply or prepare_only:
                    raise PayloadCaptured(params)
                save_result_table(params)

            handler = transfer.TransferEtlHandler(collector_config_id=collector_id)
            if apply and not prepare_only and not collector.enable_v4:
                CollectorConfig.objects.filter(pk=collector_id).update(enable_v4=True)

            # 自定义上报会在锁内重新读取采集项。预览和停用项预置只能为本次载荷启用 V4。
            parameters = signature(handler.patch_update).parameters
            save_options = {}
            if "prepare_v4" in parameters:
                save_options["prepare_v4"] = True
            else:
                handler.data.enable_v4 = True
            # 兼容仍使用 delay 的旧版处理器。
            if "sync_result_table" in parameters:
                save_options["sync_result_table"] = True

            try:
                with (
                    transaction.atomic(),
                    patch.object(TransferApi, "create_result_table", new=reject_create_result_table),
                    patch.object(collector_tasks, "modify_result_table_sync", new=submit),
                    patch.object(collector_tasks.modify_result_table, "delay", new=submit),
                    patch.object(transfer.update_clustering_clean, "delay", new=schedule_clustering),
                ):
                    handler.patch_update(**save_options)
            except PayloadCaptured as captured:
                if not apply:
                    if prepare_only:
                        return "WOULD_PREPARE_V4", f"保持停用 clean_rules={len(state['rules'])}"
                    return "WOULD_MIGRATE", f"clean_rules={len(state['rules'])} {es_detail}".rstrip()

                # 回滚生成载荷过程中的本地副作用，仅保存仍处于停用状态的结果表配置。
                save_result_table({**captured.params, "is_enable": False})

            if not state.get("submitted"):
                raise ValueError("清洗重存未触发 Metadata 结果表更新")
            actual = read_result_table({"table_id": collector.table_id})
            if get_clean_rules(actual) != state["rules"] or get_field_names(actual) != baseline_fields:
                raise ValueError("Metadata 回读的 V4 清洗规则或结果表字段与预期不一致")
            if actual["bk_data_id"] != collector.bk_data_id or actual["default_storage"] != baseline["default_storage"]:
                raise ValueError("Metadata 回读的 Data ID 或存储类型有变化")
            if actual["is_enable"] != baseline["is_enable"]:
                raise ValueError("Metadata 结果表启停状态发生变化")
            if prepare_only:
                CollectorConfig.objects.filter(pk=collector_id).update(enable_v4=True)
                return "PREPARED_V4", f"保持停用 clean_rules={len(state['rules'])}"
            if not CollectorConfig.objects.values_list("enable_v4", flat=True).get(pk=collector_id):
                raise ValueError("BKLog 采集项开关回读仍为关闭")
            return "METADATA_V4", f"clean_rules={len(state['rules'])} {es_detail}".rstrip()


class Command(BaseCommand):
    help = "预览或执行 BKLog 存量 Transfer 采集项的 V4 迁移，停用项保留停用状态并预置 V4。"

    def add_arguments(self, parser):
        parser.add_argument("--bk_tenant_id", required=True, help="业务所属租户")
        scope = parser.add_mutually_exclusive_group(required=True)
        scope.add_argument("--bk_biz_id", type=int, help="迁移指定业务")
        scope.add_argument("--all", action="store_true", help="迁移该租户下所有符合条件的采集项")
        parser.add_argument(
            "--collector_config_ids", type=int, nargs="+", help="仅处理指定采集项 ID，多个 ID 用空格分隔"
        )
        parser.add_argument("--confirm", action="store_true", help="正式迁移。省略时仅预览")

    def handle(self, *args, **options):
        # 下游请求的 INFO 日志可能带出存储认证信息，命令仅输出状态和异常。
        current_log_level = logging.root.manager.disable
        logging.disable(max(current_log_level, logging.INFO))
        try:
            self.run_migration(options)
        finally:
            logging.disable(current_log_level)

    def run_migration(self, options):
        bk_tenant_id = normalize_tenant_id(options["bk_tenant_id"])
        bk_biz_id = options["bk_biz_id"]
        collector_ids = options["collector_config_ids"]
        if options["all"] and collector_ids:
            raise CommandError("--collector_config_ids 需与 --bk_biz_id 一起使用")
        apply = options["confirm"]
        selected_ids = get_scope(bk_tenant_id, bk_biz_id, collector_ids)
        self.stdout.write(f"mode={'APPLY' if apply else 'PREVIEW'} selected={len(selected_ids)}")

        counts = Counter()
        for collector_id in selected_ids:
            state = {}
            try:
                status, detail = migrate_one(collector_id, bk_tenant_id, bk_biz_id, apply, state)
            except MigrationBlocked as exc:
                status = "BLOCKED"
                detail = str(exc)
            except Exception as exc:
                status = "FAILED" if state.get("submitted") else "BLOCKED"
                detail = f"{type(exc).__name__}: {exc}"
                if state.get("submitted"):
                    detail += "。已发起 Metadata 写入，请核对远端状态后重试"
            counts[status] += 1
            table_id = state.get("table_id") or "-"
            self.stdout.write(f"[{status}] collector_config_id={collector_id} table_id={table_id} {detail}")

        self.stdout.write(
            " ".join(f"{status}={count}" for status, count in sorted(counts.items())) or "没有匹配的采集项"
        )
        if counts["FAILED"] or (apply and counts["BLOCKED"]):
            raise CommandError(f"迁移存在未完成采集项，阻塞 {counts['BLOCKED']}，失败 {counts['FAILED']}")

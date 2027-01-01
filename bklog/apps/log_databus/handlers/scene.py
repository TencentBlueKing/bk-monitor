"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
"""

import re
import time
from collections import defaultdict

from django.conf import settings
from django.db import transaction

from apps.api import TransferApi
from apps.exceptions import ApiRequestError, ApiResultError
from apps.feature_toggle.models import FeatureToggle
from apps.feature_toggle.plugins.constants import SCENE_SEARCH
from apps.log_databus.constants import ADMIN_REQUEST_USER, build_collector_scene_labels, detect_container_stream
from apps.log_databus.handlers.collector.base import CollectorHandler
from apps.log_databus.models import CollectorConfig, ContainerCollectorConfig
from apps.log_search.constants import CustomTypeEnum
from apps.log_search.models import TAG_TYPE_SCENE, TAG_TYPE_USER, IndexSetTag, LogIndexSet, Space
from apps.utils.log import logger

# 特性开关 feature_config 中的标记：是否已完成首次全量校正并转正。
# 一旦为 True，周期任务不再自动翻开关，回滚到 debug/off 后也不会被任务重新打开。
SCENE_SEARCH_RELEASED_KEY = "scene_search_released"
COMPARE_MODE_LOCAL = "local"
COMPARE_MODE_REMOTE = "remote"
# Metadata 存储配置类异常：默认存储集群无效、结果表缺少默认存储类型配置。
INVALID_STORAGE_CONFIG_MARKERS = (
    ("默认存储集群[", "不存在、租户不匹配或类型不是["),
    ("不存在默认存储类型[",),
)


def get_container_streams(collector_config_ids: list[int]) -> dict[int, str]:
    """批量查询容器采集类型并解析 stream，避免 N+1。"""
    collector_types = defaultdict(set)
    for collector_config_id, collector_type in ContainerCollectorConfig.objects.filter(
        collector_config_id__in=collector_config_ids
    ).values_list("collector_config_id", "collector_type"):
        collector_types[collector_config_id].add(collector_type)
    return {
        collector_config_id: detect_container_stream(types) for collector_config_id, types in collector_types.items()
    }


def get_local_scene_labels(index_set_id: int | None) -> dict:
    """从本地 LogIndexSet.tag_ids 还原场景标签（纯 DB 查询，0 远端调用）。"""
    if not index_set_id:
        return {}
    try:
        index_set = LogIndexSet.objects.get(index_set_id=index_set_id)
    except LogIndexSet.DoesNotExist:
        return {}
    values = defaultdict(set)
    for name, value in IndexSetTag.objects.filter(tag_id__in=index_set.tag_ids, tag_type=TAG_TYPE_SCENE).values_list(
        "name", "value"
    ):
        values[name].add(value)
    return {name: _label_value(items) for name, items in values.items()}


def _label_value(values):
    return next(iter(values)) if len(values) == 1 else sorted(values)


BCS_TAG = re.compile(r"BCS-K8S-[0-9]+")


def _space_cluster_ids(space_uid):
    from apps.log_bcs.handlers.bcs_handler import BcsHandler
    from apps.log_search.handlers.index_set import IndexSetHandler

    spaces = IndexSetHandler.get_all_related_space_uids(space_uid)
    clusters = set()
    for biz_id in Space.objects.filter(space_uid__in=spaces).values_list("bk_biz_id", flat=True):
        clusters.update(item["cluster_id"].upper() for item in BcsHandler.list_bcs_cluster(biz_id))
    return clusters


def _is_custom_bcs(cfg):
    return (
        cfg.collector_scenario_id == "custom"
        and cfg.custom_type == "log"
        and cfg.environment != "container"
        and not cfg.bcs_cluster_id
        and isinstance(getattr(cfg, "index_set_id", None), int)
    )


def with_custom_bcs_labels(cfg, labels: dict, cluster_cache=None) -> dict:
    """自定义上报的身份独立于用户标签，只有通过空间校验的集群才参与选表。"""
    if not settings.CUSTOM_BCS_SCENE_WRITE_ENABLED or labels.get("scene") != "k8s" or not _is_custom_bcs(cfg):
        return labels

    labels = {**labels, "is_custom_bcs": "true"}
    indexes = LogIndexSet.objects
    if transaction.get_connection().in_atomic_block:
        indexes = indexes.select_for_update()
    index = indexes.filter(index_set_id=cfg.index_set_id).first()
    if not index or not index.tag_ids:
        return labels
    names = IndexSetTag.objects.filter(
        tag_id__in=index.tag_ids, tag_type=TAG_TYPE_USER, space_uid__in=["", index.space_uid]
    ).values_list("name", flat=True)
    candidates = {name.upper() for name in names if BCS_TAG.fullmatch(name.upper())}
    if not candidates:
        return labels

    if cluster_cache is None:
        cluster_cache = {}
    if index.space_uid not in cluster_cache:
        cluster_cache[index.space_uid] = _space_cluster_ids(index.space_uid)
    valid = candidates & cluster_cache[index.space_uid]
    if not valid:
        return labels
    return {**labels, "cluster_id": _label_value(valid)}


def sync_bcs_tag_change(index_set_id, tag_id, action):
    if not settings.CUSTOM_BCS_SCENE_WRITE_ENABLED:
        return
    name = IndexSetTag.objects.filter(tag_id=tag_id, tag_type=TAG_TYPE_USER).values_list("name", flat=True).first()
    if not name or not BCS_TAG.fullmatch(name.upper()):
        return

    def after_commit():
        try:
            logger.info("BCS tag committed: index_set=%s action=%s tag_id=%s", index_set_id, action, tag_id)
            reconcile_bcs_index(index_set_id)
        except Exception:
            logger.exception("BCS scene sync failed after commit: index_set=%s", index_set_id)
            try:
                from apps.log_databus.tasks.scene import retry_bcs_scene_sync

                retry_bcs_scene_sync.apply_async(args=[index_set_id], countdown=30)
            except Exception:
                logger.exception("BCS retry enqueue failed, periodic sync will reconcile index_set=%s", index_set_id)

    transaction.on_commit(after_commit)


def reconcile_bcs_index(index_set_id):
    if not settings.CUSTOM_BCS_SCENE_WRITE_ENABLED:
        return
    ids = CollectorConfig.objects.filter(
        index_set_id=index_set_id, collector_scenario_id="custom", custom_type="log", is_active=True
    ).values_list("collector_config_id", flat=True)
    for collector_id in ids:
        _reconcile_bcs_collector(collector_id, index_set_id)


@transaction.atomic
def _reconcile_bcs_collector(collector_id, index_set_id, cluster_cache=None):
    """加锁后再读采集配置和用户标签。重试只传 ID，不重放历史标签。"""
    cfg = (
        CollectorConfig.objects.select_for_update()
        .filter(collector_config_id=collector_id, index_set_id=index_set_id, is_active=True)
        .first()
    )
    if not cfg or not _is_custom_bcs(cfg) or not cfg.table_id:
        return False
    if not LogIndexSet.objects.select_for_update().filter(index_set_id=index_set_id).first():
        return False
    labels = CollectorHandler(data=cfg).build_scene_labels(cluster_cache=cluster_cache)
    if labels.get("scene") != "k8s":
        return False
    # 远端可能已写成功而客户端超时，不能仅凭本地标签决定跳过。
    remote = get_remote_scene_labels(cfg.table_id, uncached=True)
    if remote == labels and get_local_scene_labels(index_set_id) == labels:
        return False
    # Metadata 可能已经落库但推送路由失败。本地未确认时也要幂等重推。
    _sync_labels(cfg, labels)
    logger.info("BCS scene reconciled: collector=%s index_set=%s", collector_id, index_set_id)
    return True


@transaction.atomic
def _sync_labels(cfg, labels):
    # 先校验本地标签容量，远端更新失败则回滚本地变更。
    CollectorHandler.sync_scene_tags_to_index_set(cfg.index_set_id, labels)
    TransferApi.switch_result_table(
        {
            "table_id": cfg.table_id,
            "bk_biz_id": cfg.bk_biz_id,
            "operator": ADMIN_REQUEST_USER,
            "labels": labels,
        }
    )


def get_remote_scene_labels(table_id: str, *, uncached=False) -> dict:
    """读取远端场景标签；网关错误等待 0.2 秒后重试一次，其他错误直接抛出。"""
    for attempt in range(2):
        try:
            fetch = TransferApi.get_result_table_uncached if uncached else TransferApi.get_result_table
            result_table = fetch({"table_id": table_id})
            return result_table.get("labels") or {}
        except (ApiRequestError, ApiResultError) as e:
            error_text = str(e).lower()
            is_gateway_error = str(e.code) == "502" or any(
                marker in error_text for marker in ("[502]", "bad_gateway", "bad gateway", "upstream_error")
            )
            if not is_gateway_error or attempt == 1:
                raise

            logger.warning(
                "[refresh_scene_labels] get result table failed with gateway error, retry once: %s; %s",
                table_id,
                e,
            )
            time.sleep(0.2)


def refresh_scene_labels(
    bk_biz_id: int | None = None,
    compare_mode: str = COMPARE_MODE_LOCAL,
    dry_run: bool = False,
    batch_size: int = 50,
    sleep: float = 0.5,
) -> dict:
    """刷新采集项的场景标签。

    compare_mode=local：常规采集项对比本地 tag_ids；自定义 BCS 路由始终核对远端。
    compare_mode=remote：读取 ResultTable.labels 后再比较；首次校正和人工命令使用此模式。

    返回统计：{total, success, failed, skipped, failed_result_table_ids, missing_result_table_ids,
    invalid_storage_cluster_result_table_ids}。
    - failed 为本次写入失败的 RT；首次转正前会在下一轮按远端标签继续重试；
    - skipped 为标签已一致、结果表不存在或存储配置无效（默认存储集群无效、缺少默认存储类型配置）
      而跳过的数量；相关异常由人工处理，不阻断首次转正。
    """
    if compare_mode not in {COMPARE_MODE_LOCAL, COMPARE_MODE_REMOTE}:
        raise ValueError(f"unsupported scene label compare mode: {compare_mode}")

    qs = CollectorConfig.objects.filter(table_id__isnull=False, index_set_id__isnull=False).exclude(table_id="")
    qs = qs.filter(is_active=True).exclude(custom_type=CustomTypeEnum.OTLP_TRACE.value)
    if bk_biz_id is not None:
        qs = qs.filter(bk_biz_id=bk_biz_id)
    qs = qs.order_by("collector_config_id")

    configs = qs.values_list(
        "collector_config_id",
        "table_id",
        "collector_config_name_en",
        "collector_scenario_id",
        "custom_type",
        "environment",
        "bcs_cluster_id",
        "bk_app_code",
        "bk_biz_id",
        "index_set_id",
        named=True,
    )

    success = failed = skipped = 0
    failed_result_table_ids = []
    missing_result_table_ids = []
    invalid_storage_cluster_result_table_ids = []
    total = qs.count()
    last_collector_config_id = 0
    while True:
        batch = list(configs.filter(collector_config_id__gt=last_collector_config_id)[:batch_size])
        if not batch:
            break

        container_streams = get_container_streams([cfg.collector_config_id for cfg in batch])
        cluster_cache = {}
        for cfg in batch:
            labels = build_collector_scene_labels(
                collector_scenario_id=cfg.collector_scenario_id,
                custom_type=cfg.custom_type,
                environment=cfg.environment,
                bcs_cluster_id=cfg.bcs_cluster_id,
                container_stream=container_streams.get(cfg.collector_config_id, ""),
                bk_app_code=cfg.bk_app_code,
                table_id=cfg.table_id,
                collector_config_name_en=cfg.collector_config_name_en,
            )

            try:
                if not dry_run and labels.get("scene") == "k8s" and _is_custom_bcs(cfg):
                    # 关开关后也要校正首次写入超时、未留下本地标识的远端表。
                    local = get_local_scene_labels(cfg.index_set_id)
                    if settings.CUSTOM_BCS_SCENE_WRITE_ENABLED or local.get("is_custom_bcs") or local == labels:
                        if _reconcile_bcs_collector(cfg.collector_config_id, cfg.index_set_id, cluster_cache):
                            success += 1
                        else:
                            skipped += 1
                        continue
                if dry_run:
                    labels = with_custom_bcs_labels(cfg, labels, cluster_cache)
                    logger.info("[refresh_scene_labels][dry-run] %s -> %s", cfg.table_id, labels)
                    success += 1
                    continue

                if compare_mode == COMPARE_MODE_LOCAL:
                    current_labels = get_local_scene_labels(cfg.index_set_id)
                else:
                    current_labels = get_remote_scene_labels(cfg.table_id)
                if current_labels == labels:
                    if compare_mode == COMPARE_MODE_REMOTE and labels != get_local_scene_labels(cfg.index_set_id):
                        CollectorHandler.sync_scene_tags_to_index_set(cfg.index_set_id, labels)
                    skipped += 1
                    continue

                _sync_labels(cfg, labels)
                success += 1
                logger.info("[refresh_scene_labels] %s -> %s", cfg.table_id, labels)
            except ApiResultError as e:
                error_text = str(e).lower()
                if "resulttable matching query does not exist" in error_text:
                    skipped += 1
                    missing_result_table_ids.append(cfg.table_id)
                    logger.warning(
                        "[refresh_scene_labels] result table does not exist, skip and wait for manual handling: %s; %s",
                        cfg.table_id,
                        e,
                    )
                    continue
                if any(all(marker in error_text for marker in markers) for markers in INVALID_STORAGE_CONFIG_MARKERS):
                    skipped += 1
                    invalid_storage_cluster_result_table_ids.append(cfg.table_id)
                    logger.warning(
                        "[refresh_scene_labels] invalid storage config, skip and wait for manual handling: %s; %s",
                        cfg.table_id,
                        e,
                    )
                    continue

                failed += 1
                failed_result_table_ids.append(cfg.table_id)
                logger.exception("[refresh_scene_labels] %s failed: %s", cfg.table_id, e)
            except Exception as e:  # pylint: disable=broad-except
                failed += 1
                failed_result_table_ids.append(cfg.table_id)
                logger.exception("[refresh_scene_labels] %s failed: %s", cfg.table_id, e)

        last_collector_config_id = batch[-1].collector_config_id
        if not dry_run and len(batch) == batch_size:
            time.sleep(max(sleep, 0))

    return {
        "total": total,
        "success": success,
        "failed": failed,
        "skipped": skipped,
        "failed_result_table_ids": failed_result_table_ids,
        "missing_result_table_ids": missing_result_table_ids,
        "invalid_storage_cluster_result_table_ids": invalid_storage_cluster_result_table_ids,
    }


def is_scene_search_released() -> bool:
    """是否已走过首次全量校正并转正（通过 feature_config 标记判断）。"""
    toggle = FeatureToggle.objects.filter(name=SCENE_SEARCH).first()
    if not toggle:
        return False
    return bool((toggle.feature_config or {}).get(SCENE_SEARCH_RELEASED_KEY))


def release_scene_search() -> bool:
    """记录场景检索已发布，必要时将 debug 开关转为 on。"""
    with transaction.atomic():
        toggle = FeatureToggle.objects.select_for_update().filter(name=SCENE_SEARCH).first()
        if not toggle:
            logger.error("[scene_search] toggle missing: %s", SCENE_SEARCH)
            return False

        feature_config = dict(toggle.feature_config or {})
        if feature_config.get(SCENE_SEARCH_RELEASED_KEY):
            return False

        if toggle.status not in {"debug", "on"}:
            logger.warning("[scene_search] skip automatic release because status=%s", toggle.status)
            return False

        feature_config[SCENE_SEARCH_RELEASED_KEY] = True
        update_kwargs = {"feature_config": feature_config}
        if toggle.status == "debug":
            update_kwargs["status"] = "on"

        # 带上旧状态，避免校正结束前人工修改开关状态时被任务覆盖。
        updated = FeatureToggle.objects.filter(pk=toggle.pk, status=toggle.status).update(**update_kwargs)
        return updated == 1


def run_scene_search_sync() -> dict:
    """首次按远端校正，后续普通表按本地补差，自定义 BCS 表持续对账。"""
    if is_scene_search_released():
        result = refresh_scene_labels(compare_mode=COMPARE_MODE_LOCAL)
        logger.info("[scene_search] steady refresh done: %s", result)
        return result

    result = refresh_scene_labels(compare_mode=COMPARE_MODE_REMOTE)
    if result["failed"]:
        # 存在失败项时不打 released 标记、不翻开关，保持 debug，留给下一轮继续按远端重试。
        # 失败项通过人工命令 `refresh_result_table_labels --compare-remote` 排查修复，
        # 修复后下一轮 failed 归零即可自动转正。
        logger.warning(
            "[scene_search] %d result tables failed, defer release to next round; failed ids: %s; missing ids: %s; "
            "invalid storage cluster ids: %s",
            result["failed"],
            result["failed_result_table_ids"],
            result["missing_result_table_ids"],
            result["invalid_storage_cluster_result_table_ids"],
        )
        return result

    if release_scene_search():
        logger.info("[scene_search] released after first remote sync: %s", result)
    return result

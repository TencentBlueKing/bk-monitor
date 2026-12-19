"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""

import datetime
import time
import re
import traceback
from collections import defaultdict

import pytz
from blueapps.contrib.celery_tools.periodic import periodic_task
from celery.schedules import crontab
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.utils.translation import gettext as _
from django.db import transaction

from apps.api import BKLoginApi, BkLogApi, TransferApi
from apps.api.modules.bkdata_databus import BkDataDatabusApi
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.plugins.constants import FEATURE_BKDATA_DATAID
from apps.log_databus.constants import (
    CACHE_KEY_CLUSTER_INFO,
    DORIS_CLUSTER_TYPE,
    ETLProcessorChoices,
    REGISTERED_SYSTEM_DEFAULT,
    RETRY_TIMES,
    STORAGE_CLUSTER_TYPE,
    WAIT_FOR_RETRY,
    CollectItsmStatus,
    ContainerCollectStatus,
    BATCH_SYNC_CLUSTER_COUNT,
)
from apps.log_databus.handlers.collector import CollectorHandler
from apps.log_databus.handlers.etl import EtlHandler
from apps.log_databus.handlers.storage import METADATA_CLUSTER_STATUS_BATCH_SIZE
from apps.log_databus.models import (
    BcsStorageClusterConfig,
    CollectorConfig,
    CollectorStartRecovery,
    ContainerCollectorConfig,
    StorageUsed,
)
from apps.log_measure.handlers.elastic import ElasticHandle
from apps.log_search.constants import CustomTypeEnum
from apps.log_search.models import LogIndexSet, Space
from apps.utils.bcs import Bcs
from apps.utils import md5_sum
from apps.utils.local import del_local_param, get_local_param, set_local_param
from apps.utils.log import logger
from apps.utils.task import high_priority_task


@high_priority_task(ignore_result=True)
def shutdown_collector_warm_storage_config(cluster_id):
    """异步关闭冷热集群的采集项"""

    collectors = list(
        CollectorConfig.objects.exclude(table_id__isnull=True).exclude(table_id="").values("table_id", "bk_biz_id")
    )

    if not collectors:
        return

    result_table_list = [collector["table_id"] for collector in collectors]
    cluster_infos = CollectorHandler.bulk_cluster_infos(result_table_list=result_table_list)

    for collector in collectors:
        try:
            cluster_info = cluster_infos.get(collector["table_id"])
            if not cluster_info:
                continue
            if cluster_info["cluster_config"]["cluster_id"] != cluster_id:
                continue
            TransferApi.modify_result_table(
                {
                    "table_id": collector["table_id"],
                    "default_storage": "elasticsearch",
                    "default_storage_config": {"warm_phase_days": 0},
                    "bk_biz_id": collector["bk_biz_id"],
                }
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.error("refresh collector storage config error", e)
            continue


@periodic_task(run_every=crontab(minute="0", hour="1"))
def collector_status():
    """
    检测采集项：24小时未入库自动停止
    :return:
    """

    # 筛选24小时未入库的采集项
    day_ago = datetime.datetime.now(pytz.timezone("UTC")) - datetime.timedelta(days=1)
    collector_configs = CollectorConfig.objects.filter(
        table_id=None, is_active=True, created_at__lt=day_ago, collector_plugin_id=None
    ).exclude(itsm_ticket_status=CollectItsmStatus.APPLYING)
    # 停止采集项
    for _collector in collector_configs:
        if (
            FeatureToggleObject.switch(FEATURE_BKDATA_DATAID)
            and _collector.bkdata_data_id
            and BkDataDatabusApi.get_cleans(
                params={"raw_data_id": _collector.bkdata_data_id, "bk_biz_id": _collector.bk_biz_id}
            )
        ):
            continue
        CollectorHandler.get_instance(_collector.collector_config_id).stop()


# metadata 探测失败时仍会返回状态记录，字段为 None、status 为 unknown/unavailable
# 这些响应不能折算成 0 写入，否则会覆盖上次有效指标
UNUSABLE_DORIS_STATUS = {"unknown", "unavailable"}


def list_storage_clusters_by_tenant(cluster_type):
    """
    按租户枚举存储集群。

    后台任务没有 request 上下文时，DataAPI 会回退到 settings.BK_APP_TENANT_ID（默认 system），
    Metadata 的 QueryClusterInfoResource 又严格按该租户过滤。因此必须显式传 bk_tenant_id，
    否则非 system 租户的集群不会进入同步范围。
    :return: [(bk_tenant_id, clusters), ...]
    """
    try:
        tenants = BKLoginApi.list_tenant()
    except Exception as e:  # pylint: disable=broad-except
        logger.exception(f"[sync_storage_capacity] list tenant failed: {e}")
        tenants = [{"id": settings.BK_APP_TENANT_ID}]

    result = []
    for tenant in tenants or []:
        tenant_id = tenant.get("id")
        if not tenant_id:
            continue
        try:
            clusters = TransferApi.get_cluster_info({"cluster_type": cluster_type}, bk_tenant_id=tenant_id) or []
        except Exception as e:  # pylint: disable=broad-except
            logger.exception(f"[sync_storage_capacity] get {cluster_type} cluster info failed, tenant={tenant_id}: {e}")
            continue
        result.append((tenant_id, clusters))
    return result


def get_cluster_biz_count_map():
    """流式构建集群业务数量映射，避免缓存完整 LogIndexSet 模型。"""
    cluster_biz_count_map = defaultdict(set)
    index_sets = LogIndexSet.objects.filter().values_list("storage_cluster_id", "space_uid")
    for storage_cluster_id, space_uid in index_sets.iterator(chunk_size=2000):
        cluster_biz_count_map[storage_cluster_id].add(space_uid)
    return cluster_biz_count_map


@periodic_task(run_every=crontab(minute="0"))
def sync_storage_capacity():
    """
    每小时同步业务各集群已用容量
    :return:
    """
    # 1、按租户获取所有集群，doris 与 ES 的容量指标取数方式不同，分别获取后合并处理
    es_clusters = []
    for _tenant_id, clusters in list_storage_clusters_by_tenant(STORAGE_CLUSTER_TYPE):
        es_clusters.extend(clusters)

    # doris 指标依赖 metadata，单个租户取不到时跳过该租户，不影响 ES 集群
    doris_clusters = []
    doris_cluster_stats = {}
    for tenant_id, clusters in list_storage_clusters_by_tenant(DORIS_CLUSTER_TYPE):
        doris_clusters.extend(clusters)
        try:
            doris_cluster_stats.update(get_doris_cluster_stats(clusters, bk_tenant_id=tenant_id))
        except Exception as e:  # pylint: disable=broad-except
            logger.exception(f"[sync_storage_capacity] sync doris cluster capacity failed, tenant={tenant_id}: {e}")

    # 2、构建集群业务映射
    cluster_biz_cnt_map = get_cluster_biz_count_map()

    # 批量收集所有需要创建或更新的 StorageUsed 对象
    storage_used_objects = []

    for _cluster in es_clusters + doris_clusters:
        try:
            cluster_id = _cluster["cluster_config"]["cluster_id"]
            is_doris = _cluster.get("cluster_type") == DORIS_CLUSTER_TYPE
            if is_doris:
                cluster_stats = doris_cluster_stats.get(cluster_id)
                if not cluster_stats:
                    continue
                usage = cluster_stats["storage_usage"]
                total = cluster_stats["storage_total"]
                index_count = cluster_stats["index_count"]
            else:
                usage, total = get_storage_usage_and_all(cluster_id)
                index_count = count_storage_indices(cluster_id)

            # 按集群归纳的 StorageUsed 对象
            cluster_storage_obj = StorageUsed(
                bk_biz_id=0,
                storage_cluster_id=cluster_id,
                storage_total=total,
                storage_usage=usage,
                index_count=index_count,
                biz_count=len(cluster_biz_cnt_map.get(cluster_id, ())),
            )
            storage_used_objects.append(cluster_storage_obj)

            # doris 按业务的用量依赖 ES 索引名解析业务，metadata 侧暂无等价接口，只记录集群级指标
            if is_doris:
                continue

            # 2-1公共集群：所有业务都需要查询
            if _cluster["cluster_config"].get("registered_system") == REGISTERED_SYSTEM_DEFAULT:
                # 一次性获取该集群下所有业务的存储容量
                all_biz_storage = get_all_biz_storage_capacity(_cluster)
                for biz_id, storage_used in all_biz_storage.items():
                    biz_storage_obj = StorageUsed(
                        bk_biz_id=biz_id,
                        storage_cluster_id=_cluster["cluster_config"]["cluster_id"],
                        storage_used=storage_used,
                    )
                    storage_used_objects.append(biz_storage_obj)
            # 2-2第三方集群：只需查询指定业务
            else:
                bk_biz_id = _cluster["cluster_config"].get("custom_option", {}).get("bk_biz_id")
                if bk_biz_id:
                    storage_used = get_biz_storage_capacity(bk_biz_id, _cluster)
                    biz_storage_obj = StorageUsed(
                        bk_biz_id=bk_biz_id,
                        storage_cluster_id=_cluster["cluster_config"]["cluster_id"],
                        storage_used=storage_used,
                    )
                    storage_used_objects.append(biz_storage_obj)
        except Exception as e:  # pylint: disable=broad-except
            logger.exception(f"sync_storage_info error: {e}")

    # 进行批量处理
    if storage_used_objects:
        try:
            batch_upsert_storage_used(storage_used_objects)
        except Exception as e:
            logger.exception(f"批量处理storage_used记录失败: {e}")


def query(cluster_id):
    def get(url):
        try:
            return BkLogApi.es_route({"scenario_id": "es", "storage_cluster_id": cluster_id, "url": url})
        except Exception as e:  # pylint:disable=broad-except
            logger.exception(f"request es info error {e}")
            return None

    return get


def get_storage_usage_and_all(cluster_id):
    storage_config = query(cluster_id)("_cat/allocation?bytes=b")
    usage = 0
    total = 0
    if not storage_config:
        return usage, total
    for _storage in storage_config:
        total += int(_storage.get("disk.total") or 0)
        usage += int(_storage.get("disk.used") or 0)
    return int((usage / total) * 100), total


def count_storage_indices(cluster_id):
    indices = query(cluster_id)("_cat/indices?bytes=b")
    if not indices:
        return 0

    return len(indices) if indices else 0


def get_cluster_owner_biz_id(cluster_config):
    """
    获取集群归属业务：公共集群归属蓝鲸业务，其余集群取 custom_option 中登记的业务
    :return: 业务 ID，取不到时返回 None
    """
    if cluster_config.get("registered_system") == REGISTERED_SYSTEM_DEFAULT:
        return settings.BLUEKING_BK_BIZ_ID
    try:
        return int((cluster_config.get("custom_option") or {}).get("bk_biz_id"))
    except (TypeError, ValueError):
        return None


def _parse_doris_cluster_stats(status):
    """
    将 metadata 集群状态转成 StorageUsed 指标。
    unknown / unavailable，或核心采集字段为 None 时返回 None，避免把探测失败折算成 0。
    """
    cluster_id = status.get("cluster_id")
    if not cluster_id:
        return None
    if status.get("status") in UNUSABLE_DORIS_STATUS:
        logger.info(
            "[sync_storage_capacity] skip doris cluster(%s) due to unusable status=%s",
            cluster_id,
            status.get("status"),
        )
        return None

    capacity = status.get("capacity") or {}
    details = status.get("details") or {}
    total_bytes = capacity.get("total_bytes")
    used_bytes = capacity.get("used_bytes")
    tablet_count = details.get("tablet_count")
    if total_bytes is None or used_bytes is None or tablet_count is None:
        logger.info(
            "[sync_storage_capacity] skip doris cluster(%s) due to empty metrics, status=%s",
            cluster_id,
            status.get("status"),
        )
        return None

    total = int(total_bytes)
    used = int(used_bytes)
    return {
        "storage_usage": int((used / total) * 100) if total else 0,
        "storage_total": total,
        # doris 无 ES 索引概念，「索引数」按产品口径展示存储层 tablet 数
        "index_count": int(tablet_count),
    }


def get_doris_cluster_stats(clusters, bk_tenant_id=None):
    """
    获取 doris 集群的容量与分片指标
    doris 没有 ES 的 _cat/allocation、_cat/indices 路由，容量与分片数改从 metadata 集群状态接口获取
    :param clusters: get_cluster_info 返回的 doris 集群列表
    :param bk_tenant_id: 集群所属租户，后台任务必须显式传入，避免回退到 system
    :return: {cluster_id: {"storage_usage": 使用率百分比, "storage_total": 总容量字节数, "index_count": tablet 数}}
    """
    # metadata 集群状态接口按业务鉴权并据此解析租户，因此按集群归属业务分组批量查询
    biz_cluster_ids_map = defaultdict(list)
    for _cluster in clusters:
        cluster_config = _cluster["cluster_config"]
        bk_biz_id = get_cluster_owner_biz_id(cluster_config)
        if not bk_biz_id:
            logger.warning(
                f"[sync_storage_capacity] doris cluster({cluster_config['cluster_id']}) has no owner biz, skipped"
            )
            continue
        biz_cluster_ids_map[bk_biz_id].append(cluster_config["cluster_id"])

    cluster_stats = {}
    for bk_biz_id, cluster_ids in biz_cluster_ids_map.items():
        for start in range(0, len(cluster_ids), METADATA_CLUSTER_STATUS_BATCH_SIZE):
            batch_cluster_ids = cluster_ids[start : start + METADATA_CLUSTER_STATUS_BATCH_SIZE]
            try:
                status_kwargs = {}
                if bk_tenant_id:
                    status_kwargs["bk_tenant_id"] = bk_tenant_id
                statuses = TransferApi.get_cluster_status(
                    {"cluster_ids": batch_cluster_ids, "bk_biz_id": bk_biz_id},
                    **status_kwargs,
                )
            except Exception as e:  # pylint: disable=broad-except
                logger.exception(f"[sync_storage_capacity] get doris cluster status failed: {e}")
                continue
            for status in statuses:
                parsed = _parse_doris_cluster_stats(status)
                if not parsed:
                    continue
                cluster_stats[status["cluster_id"]] = parsed
    return cluster_stats


def _get_cluster_connection_info(cluster):
    """
    提取集群连接信息的公共逻辑
    :param cluster: 集群信息
    :return: (domain_name, port, username, password)
    """
    cluster_config = cluster["cluster_config"]
    domain_name = cluster_config["domain_name"]
    port = cluster_config["port"]
    auth_info = cluster.get("auth_info", {})
    username = auth_info.get("username")
    password = auth_info.get("password")
    return domain_name, port, username, password


def _get_indices_info(cluster, index_format):
    """
    获取索引信息的公共逻辑
    :param cluster: 集群信息
    :param index_format: 索引格式
    :return: 索引信息列表
    """
    # 获取集群连接信息
    domain_name, port, username, password = _get_cluster_connection_info(cluster)

    # 获取索引信息并过滤掉关闭状态的索引
    try:
        indices_info = ElasticHandle(domain_name, port, username, password).get_indices_cat(
            index=index_format, bytes="mb", column=["index", "store.size", "status"]
        )
        return [index_info for index_info in indices_info if index_info["status"] != "close"]
    except Exception as e:  # pylint: disable=broad-except
        logger.exception(f"集群[{domain_name}] 索引cat信息获取失败，错误信息：{e}")
        raise


def get_biz_storage_capacity(bk_biz_id, cluster):
    """
    获取指定业务的存储容量
    :param bk_biz_id: 业务ID
    :param cluster: 集群信息
    :return: 存储容量（GB）
    """
    index_format = f"{bk_biz_id}_bklog_*"
    active_indices = _get_indices_info(cluster, index_format)

    # 累加存储容量
    total_size = 0
    for _info in active_indices:
        total_size += int(_info["store.size"])
    return round(total_size / 1024, 2)


def get_all_biz_storage_capacity(cluster):
    """
    获取集群下所有业务的存储容量
    :param cluster: 集群信息
    :return: 字典格式 {biz_id: storage_size}
    """
    index_format = "*_bklog_*"
    active_indices = _get_indices_info(cluster, index_format)

    # 按业务ID分组累加存储容量
    biz_storage_map = defaultdict(int)
    for index_info in active_indices:
        index_name = index_info["index"]

        # 尝试解析biz_id，如果解析失败说明不是有效的bklog索引
        biz_id = parse_index_to_biz_id(index_name)
        if biz_id is None:
            continue
        # 处理存储大小转换
        store_size = int(index_info["store.size"])
        # 累加存储容量
        biz_storage_map[biz_id] += store_size

    # 转换为GB并保留两位小数
    result = {}
    for biz_id, total_size in biz_storage_map.items():
        result[biz_id] = round(total_size / 1024, 2)

    return result


def parse_index_to_biz_id(index_name):
    """
    解析索引名称获取biz_id
    :param index_name: 完整的索引名称
    :return: biz_id 或 None
    """
    # 定义所有支持的索引格式模式
    patterns = [
        r"^v2_(\d+)_bklog_.*$",  # v2_x_bklog_* 格式
        r"^v2_space_(\d+)_bklog_.*$",  # v2_space_x_bklog_* 格式
    ]

    # 尝试每个模式
    for pattern in patterns:
        match = re.match(pattern, index_name)
        if match:
            if "v2_space_" in pattern:
                # 对于空间ID，取负数才是真正的业务ID
                space_id = int(match.group(1))
                biz_id = -space_id
            else:
                biz_id = int(match.group(1))
            return biz_id
    return None


@high_priority_task(ignore_result=True)
def create_container_release(bcs_cluster_id: str, container_config_id: int, config_name: str, config_params: dict):
    for __ in range(RETRY_TIMES):
        try:
            container_config: ContainerCollectorConfig = ContainerCollectorConfig.objects.get(pk=container_config_id)
            container_config.status = ContainerCollectStatus.RUNNING.value
            container_config.status_detail = _("配置下发中")
            container_config.save(update_fields=["status", "status_detail"])
            break
        except ContainerCollectorConfig.DoesNotExist:
            # db的事务可能还未结束，这里需要重试
            time.sleep(WAIT_FOR_RETRY)
        except Exception as e:  # pylint: disable=broad-except
            logger.error(f"[create_container_release] get container config failed: {e}")
            raise e
    else:
        logger.error(f"[create_container_release] retry container_config[{container_config_id}] {RETRY_TIMES} times")
        return

    try:
        labels = None
        if settings.CONTAINER_COLLECTOR_CR_LABEL_BKENV:
            labels = {"bk_env": settings.CONTAINER_COLLECTOR_CR_LABEL_BKENV}
        Bcs(bcs_cluster_id).save_bklog_config(bklog_config_name=config_name, bklog_config=config_params, labels=labels)
        container_config.status = ContainerCollectStatus.SUCCESS.value
        container_config.status_detail = _("配置下发成功")
    except Exception as e:  # pylint: disable=broad-except
        logger.exception("[create_container_release] save bklog config failed: %s", e)
        container_config.status = ContainerCollectStatus.FAILED.value
        container_config.status_detail = _("配置下发失败: {reason}").format(reason=e)
    container_config.save(update_fields=["status", "status_detail"])


@high_priority_task(ignore_result=True)
def delete_container_release(
    bcs_cluster_id: str, container_config_id: int, config_name: str, delete_config: bool = False
):
    delete_error = None
    try:
        # 删除配置，如果没抛异常，则必定成功
        Bcs(bcs_cluster_id).delete_bklog_config(config_name)
    except Exception as e:  # pylint: disable=broad-except
        logger.exception("[delete_container_release] delete bklog config failed: %s", e)
        delete_error = e

    try:
        container_config = ContainerCollectorConfig.objects.get(pk=container_config_id)
    except ContainerCollectorConfig.DoesNotExist:
        # 采集配置可能已经被删掉，这种情况下直接返回就行，不用更新采集状态
        return

    if delete_error:
        container_config.status = ContainerCollectStatus.FAILED.value
        container_config.status_detail = _("配置删除失败: {reason}").format(reason=delete_error)
        container_config.save(update_fields=["status", "status_detail"])
    elif delete_config:
        # 停用后直接删掉
        container_config.delete()
    else:
        container_config.status = ContainerCollectStatus.TERMINATED.value
        container_config.status_detail = _("配置已停用")
        container_config.save(update_fields=["status", "status_detail"])


@periodic_task(run_every=crontab(minute="0"))
def create_custom_log_group():
    """
    将存量的 Otlp Log 创建 Log Group
    """

    otlp_logs = CollectorConfig.objects.filter(custom_type=CustomTypeEnum.OTLP_LOG.value, log_group_id__isnull=True)
    for log in otlp_logs:
        try:
            CollectorHandler.create_custom_log_group(log)
            log.refresh_from_db(fields=["log_group_id"])
            logger.info(
                "[CreateCustomLogGroupSuccess] Collector => %s; LogGroupID => %s",
                log.collector_config_id,
                log.log_group_id,
            )
        except Exception as err:
            msg = traceback.format_exc()
            logger.error(
                "[CreateCustomLogGroupFailed] Collector => %s; Error => %s ; Detail => %s",
                log.collector_config_id,
                str(err),
                msg,
            )


@high_priority_task(ignore_result=True)
def switch_bcs_collector_storage(bk_biz_id, bcs_cluster_id, storage_cluster_id, bk_app_code):
    collectors = CollectorConfig.objects.filter(
        bk_biz_id=bk_biz_id, bcs_cluster_id=bcs_cluster_id, bk_app_code=bk_app_code
    )
    # 新增bcs采集存储集群全局配置更新
    BcsStorageClusterConfig.objects.update_or_create(
        bcs_cluster_id=bcs_cluster_id, bk_biz_id=bk_biz_id, defaults={"storage_cluster_id": storage_cluster_id}
    )

    # 存量bcs采集存储集群更新
    from apps.log_databus.handlers.etl import EtlHandler

    for collector in collectors:
        try:
            collect_config = CollectorHandler.get_instance(collector.collector_config_id).retrieve()
            if collect_config["storage_cluster_id"] == storage_cluster_id:
                logger.info(
                    f"switch collector->[{collector.collector_config_id}] old storage cluster is the same: {storage_cluster_id}, skip it."
                )
                continue
            etl_params = {
                "table_id": collector.collector_config_name_en,
                "storage_cluster_id": storage_cluster_id,
                "retention": collect_config["retention"],
                "allocation_min_days": collect_config["allocation_min_days"],
                "storage_replies": collect_config["storage_replies"],
                "etl_params": collect_config["etl_params"],
                "etl_config": collect_config["etl_config"],
                "fields": [field for field in collect_config["fields"] if not field["is_built_in"]],
            }
            etl_handler = EtlHandler.get_instance(collector.collector_config_id)
            etl_handler.update_or_create(**etl_params)
            logger.info(
                "switch collector->[{}] storage cluster success: {} -> {}".format(
                    collector.collector_config_id, collect_config["storage_cluster_id"], storage_cluster_id
                )
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.exception(f"switch collector->[{collector.collector_config_id}] storage cluster error: {e}")


@high_priority_task(ignore_result=True)
def update_collector_storage_config(storage_cluster_id):
    """
    非冷热修改为冷热数据时,更新采集项存储配置
    :param storage_cluster_id: 存储集群ID
    """
    index_set_ids = LogIndexSet.objects.filter(storage_cluster_id=storage_cluster_id).values_list(
        "index_set_id", flat=True
    )
    collectors = CollectorConfig.objects.filter(index_set_id__in=index_set_ids, is_active=True)
    for collector in collectors:
        try:
            # bk_biz_id 为空时 get_tenant_id 会回落到默认租户，不能拿来判断空间是否有租户
            tenant_id = (
                Space.get_tenant_id(bk_biz_id=collector.bk_biz_id, is_need_default=False)
                if collector.bk_biz_id
                else None
            )
            if not tenant_id:
                logger.error(
                    "[update_collector_storage_config] executed failed, collector_config_id->%s, "
                    "reason: space tenant is empty",
                    collector.collector_config_id,
                )
                continue
            # 后续查集群和改结果表都走这条租户，不能用应用默认租户
            set_local_param("bk_tenant_id", tenant_id)
            if collector.is_custom_scenario and collector.etl_processor == ETLProcessorChoices.TRANSFER.value:
                # 查询待刷新列表后采集项可能已切换集群，锁内对账后再确认归属。
                EtlHandler.get_instance(collector.collector_config_id).patch_update(
                    require_active=True, expected_storage_cluster_id=storage_cluster_id
                )
                continue
            handler = CollectorHandler.get_instance(collector.collector_config_id)
            collect_config = handler.retrieve()
            clean_stash = handler.get_clean_stash()
            etl_params = clean_stash["etl_params"] if clean_stash else collect_config["etl_params"]
            etl_fields = (
                clean_stash["etl_fields"]
                if clean_stash
                else [field for field in collect_config["fields"] if not field["is_built_in"]]
            )

            etl_params = {
                "table_id": collector.collector_config_name_en,
                "storage_cluster_id": storage_cluster_id,
                "retention": collect_config["retention"],
                "allocation_min_days": collect_config.get("allocation_min_days") or 0,
                "storage_replies": collect_config["storage_replies"],
                "es_shards": collect_config["storage_shards_nums"],
                "etl_params": etl_params,
                "etl_config": collect_config["etl_config"],
                "fields": etl_fields,
            }
            etl_handler = EtlHandler.get_instance(collector.collector_config_id)
            etl_handler.update_or_create(**etl_params)
            logger.info(
                "[update_collector_storage_config] executed successfully, collector_config_id->%s",
                collector.collector_config_id,
            )
        except Exception as e:  # pylint: disable=broad-except
            logger.exception(
                "[update_collector_storage_config] executed failed, collector_config_id->%s, reason: %s",
                collector.collector_config_id,
                e,
            )
        finally:
            del_local_param("bk_tenant_id")


@high_priority_task(ignore_result=True)
def modify_result_table(params):
    """
    更新结果表
    """
    try:
        modify_result_table_sync(params)
    except Exception:
        logger.exception("[modify_result_table] update failed, table_id->%s", params["table_id"])


def modify_result_table_sync(params):
    TransferApi.modify_result_table(params)
    logger.info("[modify_result_table] executed successfully, table_id->%s", params["table_id"])
    try:
        md5_key = md5_sum(CACHE_KEY_CLUSTER_INFO.format(params["table_id"]))
        cache.delete(md5_key)
    except Exception as e:  # pylint: disable=broad-except
        logger.exception(
            "[modify_result_table] delete cluster info cache failed, table_id->%s, reason: %s",
            params["table_id"],
            e,
        )


@high_priority_task(bind=True, max_retries=3, default_retry_delay=10, ignore_result=True)
def reconcile_collector_etl_local_state(self, collector_config_id, local_state, bk_tenant_id=None, recovery_id=None):
    """写入结果未知或本地落库失败时，按远端当前版本恢复。"""
    from apps.log_databus.handlers.etl.transfer import ResultTableWritePending, TransferEtlHandler

    pending = None
    previous_tenant = get_local_param("bk_tenant_id")
    if bk_tenant_id:
        set_local_param("bk_tenant_id", bk_tenant_id)
    try:
        if recovery_id is not None:
            pending = CollectorStartRecovery.objects.filter(
                pk=recovery_id,
                collector_config_id=collector_config_id,
                bk_tenant_id=bk_tenant_id or "",
                action=CollectorStartRecovery.TABLE,
            ).first()
            if pending is None:
                return
            local_state = pending.payload
        if local_state.get("initial_write") and local_state.get("itsm_ticket_sn"):
            # 锁内读取原始采集项，已软删除时只清理未关联表。普通处理器初始化会过滤这类记录。
            etl_handler = TransferEtlHandler()
            etl_handler.collector_config_id = collector_config_id
        else:
            if pending and not CollectorConfig.objects.filter(pk=collector_config_id).exists():
                pending.delete()
                return
            etl_handler = EtlHandler.get_instance(collector_config_id)
        etl_handler.reconcile_local_state(**local_state)
        if recovery_id is not None:
            pending.delete()
        logger.info(
            "[reconcile_collector_etl_local_state] reconciled successfully, collector_config_id->%s",
            collector_config_id,
        )
    except ResultTableWritePending as exc:
        if pending is None:
            # 事务回滚后数据库暂不可用时仅有队列消息，同样要为迟到提交留出复核间隔。
            raise self.retry(exc=exc, countdown=CollectorStartRecovery.RETRY_INTERVAL.total_seconds())
        pending.defer_unconfirmed_write()
    except Exception as exc:  # pylint: disable=broad-except
        logger.exception(
            "[reconcile_collector_etl_local_state] reconcile failed, collector_config_id->%s, reason: %s",
            collector_config_id,
            exc,
        )
        raise self.retry(exc=exc)
    finally:
        if bk_tenant_id and previous_tenant is not None:
            set_local_param("bk_tenant_id", previous_tenant)
        elif bk_tenant_id:
            del_local_param("bk_tenant_id")


@periodic_task(run_every=crontab(minute="*/5"))
def retry_collector_start_recovery():
    """重试回滚后未完成的操作，兼容消息未投递、丢失和消费重试耗尽。"""
    from apps.log_databus.handlers.collector.host import HostCollectorHandler
    from apps.log_databus.handlers.etl.transfer import TransferEtlHandler

    now = timezone.now()
    due = CollectorStartRecovery.objects.filter(retry_at__lte=now).order_by("retry_at")[:100]
    for pending in due:
        # 多个调度进程只允许一个领取。进程中断后下一轮可以重新领取。
        if not CollectorStartRecovery.objects.filter(pk=pending.pk, retry_at=pending.retry_at).update(
            retry_at=now + CollectorStartRecovery.RETRY_INTERVAL
        ):
            continue
        previous_tenant = get_local_param("bk_tenant_id")
        try:
            set_local_param("bk_tenant_id", pending.bk_tenant_id or None)
            if pending.action == CollectorStartRecovery.SUBSCRIPTION:
                HostCollectorHandler.stop_rolled_back_subscription(pending)
            elif pending.action == CollectorStartRecovery.STOPPED_TABLE:
                TransferEtlHandler.stop_superseded_table(pending)
            elif pending.action == CollectorStartRecovery.TABLE:
                reconcile_collector_etl_local_state.delay(
                    collector_config_id=pending.collector_config_id,
                    local_state=pending.payload,
                    bk_tenant_id=pending.bk_tenant_id or None,
                    recovery_id=pending.pk,
                )
        except Exception:
            logger.exception("Failed to retry collector start recovery, id=%s", pending.pk)
        finally:
            if previous_tenant is None:
                del_local_param("bk_tenant_id")
            else:
                set_local_param("bk_tenant_id", previous_tenant)


def batch_upsert_storage_used(storage_used_objects):
    """
    批量处理 StorageUsed 对象的创建和更新
    """
    if not storage_used_objects:
        raise ValueError("没有StorageUsed需要处理")

    total_count = len(storage_used_objects)

    # 查询现有数据
    existing_objects = StorageUsed.objects.filter(
        bk_biz_id__in=set([obj.bk_biz_id for obj in storage_used_objects]),
        storage_cluster_id__in=set([obj.storage_cluster_id for obj in storage_used_objects]),
    )
    existing_map = {(obj.bk_biz_id, obj.storage_cluster_id): obj for obj in existing_objects}

    # 分类处理：需要创建的和需要更新的
    to_create = []
    to_update = []

    for obj in storage_used_objects:
        key = (obj.bk_biz_id, obj.storage_cluster_id)
        if key in existing_map:
            # 更新现有对象
            existing_obj = existing_map[key]
            existing_obj.storage_used = obj.storage_used
            existing_obj.storage_total = obj.storage_total
            existing_obj.storage_usage = obj.storage_usage
            existing_obj.index_count = obj.index_count
            existing_obj.biz_count = obj.biz_count
            to_update.append(existing_obj)
        else:
            # 创建新对象
            to_create.append(obj)

    # 使用事务进行批量操作
    with transaction.atomic():
        # 批量创建
        if to_create:
            StorageUsed.objects.bulk_create(to_create, batch_size=BATCH_SYNC_CLUSTER_COUNT)

        # 批量更新
        if to_update:
            StorageUsed.objects.bulk_update(
                to_update,
                ["storage_used", "storage_total", "storage_usage", "index_count", "biz_count"],
                batch_size=BATCH_SYNC_CLUSTER_COUNT,
            )
    logger.info(f"批量处理完成，共处理 {total_count} 条记录（创建: {len(to_create)}, 更新: {len(to_update)}）")

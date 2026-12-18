"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

# TODO 需要优化一下，将后台定时任务移到公共代码中
# 这里需要使用告警后台的celery应用，因为后台只有告警后台的worker实例
import datetime
import logging
import time
import traceback
from collections import defaultdict
from typing import Any

import requests
from celery import current_task
from django.conf import settings
from django.db.models import Case, F, OuterRef, Q, Subquery, Value, When
from django.utils import timezone
from opentelemetry.trace import get_current_span

from alarm_backends.core.lock.service_lock import renewing_redis_lock
from alarm_backends.service.scheduler.app import app
from api.unify_query.query_user import backend_query_batch
from apm.constants import ApmCacheType
from apm.core.application_config import ApplicationConfig
from apm.core.cluster_config import BkCollectorInstaller
from apm.core.discover.base import DiscoverContainer, TopoHandler
from apm.core.discover.precalculation.check import PreCalculateCheck
from apm.core.discover.precalculation.consul_handler import ConsulHandler
from apm.core.discover.precalculation.storage import PrecalculateStorage
from apm.core.discover.profile.base import DiscoverHandler as ProfileDiscoverHandler
from apm.core.handlers.apm_cache_handler import ApmCacheHandler
from apm.core.handlers.bk_data.tail_sampling import TailSamplingFlow
from apm.core.handlers.bk_data.virtual_metric import VirtualMetricFlow
from apm.core.handlers.profile.active_profiling import ActiveProfilingConsulHandler, ActiveProfilingNodeManHandler
from apm.core.handlers.trace_index_set import TraceScopeIndexSetHandler
from apm.core.platform_config import PlatformConfig
from apm.models import (
    ApmApplication,
    AppConfigBase,
    EbpfApplicationConfig,
    LogDataSource,
    MetricDataSource,
    ProfileDataSource,
    QpsConfig,
    TraceDataSource,
)
from apm.task import DISCOVERY_SCHEDULED_AT, TOPO_DISCOVER_TASK_NAME
from apm.utils.report_event import EventReportHelper
from bkmonitor.data_source.data_source import BkApmTraceDataSource
from bkmonitor.data_source.unify_query.query import UnifyQuery
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id, get_local_tenant_id, set_local_tenant_id
from bkmonitor.utils.user import get_user_display_name
from constants.apm import OtlpKey, TelemetryDataType
from constants.common import DEFAULT_TENANT_ID
from core.drf_resource import api
from core.errors.alarm_backends import LockError
from metadata.models import ESStorage

logger = logging.getLogger("apm")

PROBE_BATCH_SIZE = 150
IDLE_CLEANUP_INTERVAL_MINUTES = 360


@app.task(bind=True, ignore_result=True, queue="celery_cron")
@backend_query_batch()
def handler(self, bk_biz_id, app_name):
    start: float = time.monotonic()
    started_at: float = time.time()
    # 用消息头传递时间，兼容滚动发布期间仍接收旧参数的 worker。
    enqueued_at: float | None = (self.request.headers or {}).get("discovery_enqueued_at")
    task_id: str | None = self.request.id
    logger.info(
        "[trace_discovery] event=started bk_biz_id=%s app_name=%s task_id=%s queue_delay_s=%s",
        bk_biz_id,
        app_name,
        task_id,
        round(started_at - enqueued_at, 3) if enqueued_at is not None else None,
    )
    status: str = "failed"
    try:
        topo_handler = TopoHandler(bk_biz_id, app_name, task_id=task_id)
        if not topo_handler.is_valid():
            status = "skipped"
            return
        lock_key = _app_discover_lock_key(bk_biz_id, app_name)
        lock = ApmCacheHandler.get_redis_client().lock(lock_key, timeout=60, thread_local=False)
        with renewing_redis_lock(lock, lock.timeout) as lease:
            if lease is None:
                logger.info(
                    "[trace_discovery] event=skipped bk_biz_id=%s app_name=%s task_id=%s reason=app_lock_held",
                    bk_biz_id,
                    app_name,
                    task_id,
                )
                status = "skipped"
                return
            discover_ok = topo_handler.discover()
        status = "success" if discover_ok else "partial"
    except Exception:
        logger.exception(
            "[trace_discovery] event=failed bk_biz_id=%s app_name=%s task_id=%s",
            bk_biz_id,
            app_name,
            task_id,
        )
        raise
    finally:
        logger.info(
            "[trace_discovery] event=finished bk_biz_id=%s app_name=%s task_id=%s status=%s duration_s=%.3f",
            bk_biz_id,
            app_name,
            task_id,
            status,
            time.monotonic() - start,
        )


def _app_discover_lock_key(bk_biz_id: int, app_name: str) -> str:
    return f"apm.tasks.topo.discover.app.{settings.PLATFORM}.{settings.ENVIRONMENT}.{bk_biz_id}.{app_name}.lock"


def query_shared_rts_by_app_ids(app_ids: list[int]) -> dict[int, str | None]:
    """批量查询启用且非 eBPF 应用的首条 Trace 数据源共享表名（独占或无共享表时为 None）。"""
    if not app_ids:
        return {}

    # 对齐 trace_datasource.first() 语义：先按 pk 升序取首条数据源，再判定是否绑定共享表。
    first_shared_rt = (
        TraceDataSource.objects.filter(
            bk_biz_id=OuterRef("bk_biz_id"),
            app_name=OuterRef("app_name"),
        )
        .order_by("pk")
        .values_list(Case(When(shared_datasource_id__isnull=False, then=F("result_table_id"))))[:1]
    )
    rows = (
        ApmApplication.objects.filter(pk__in=app_ids, is_enabled=True)
        .exclude(pk__in=EbpfApplicationConfig.objects.values("application_id"))
        .values_list("id", Subquery(first_shared_rt))
    )
    return {app_id: shared_rt or None for app_id, shared_rt in rows}


def _probe_shared_rt_latest_end_us(rt_id: str, candidate_names: list[str], probe_now: int) -> dict[str, int]:
    """跨业务聚合共享表候选 app_name 最近 1 小时的最大 end_time（微秒），分片部分失败时抛异常回退。"""
    # bk_biz_id=None 配合系统租户上下文发起跨业务聚合；同名应用仅共享唤醒信号，实际发现仍按业务隔离。
    datasource = BkApmTraceDataSource(
        bk_biz_id=None,
        table=rt_id,
        time_field=OtlpKey.END_TIME,
        filter_dict={"app_name__eq": candidate_names},
        metrics=[{"field": OtlpKey.END_TIME, "method": "MAX", "alias": "a"}],
        group_by=["app_name"],
        is_time_agg=False,
    )
    query = UnifyQuery(
        bk_biz_id=None,
        bk_tenant_id=DEFAULT_TENANT_ID,
        data_sources=[datasource],
        expression="a",
    )
    start_ms = (probe_now - TopoHandler.FALLBACK_MAX_LOOKBACK_SECONDS) * 1000
    end_ms = probe_now * 1000
    params = query.get_unify_query_params(start_ms, end_ms, time_alignment=False)
    params["timezone"] = timezone.get_current_timezone_name()
    params["instant"] = True
    params["step"] = "1m"
    params["query_list"][0].update({"limit": len(candidate_names), "from": 0})

    previous_tenant = get_local_tenant_id()
    try:
        set_local_tenant_id(DEFAULT_TENANT_ID)
        raw_data = api.unify_query.query_reference(**params)
    finally:
        set_local_tenant_id(previous_tenant)

    if raw_data.get("is_partial") or (raw_data.get("status") or {}).get("code") == "QUERY_TS_PARTIAL":
        raise ValueError(f"partial unify_query reference response for {rt_id}")

    records = query.process_unify_query_data(params, raw_data, end_time=end_ms)
    return {
        record["app_name"]: int(record["_result_"])
        for record in records
        if record.get("app_name") and record.get("_result_")
    }


def _probe_shared_rt_batch(
    client: Any,
    rt_id: str,
    batch_items: list[tuple[int, str, int]],
    probe_now: int,
) -> tuple[list[tuple[int, str, int]], list[tuple[int, str, int]]]:
    # 父任务只读不推进检查点，避免晚落盘 Span 在下一轮落入 10 min 近窗与新检查点之间被漏扫。
    check_keys = [
        ApmCacheHandler.get_cache_key(ApmCacheType.TRACE_DISCOVERY_CHECK, bk_biz_id, app_name)
        for bk_biz_id, app_name, _ in batch_items
    ]
    raw_checkpoints = client.mget(check_keys)
    unique_names = list(dict.fromkeys(app_name for _, app_name, _ in batch_items))
    latest_end_by_name = _probe_shared_rt_latest_end_us(rt_id, unique_names, probe_now)

    recent_window_start = probe_now - TopoHandler.TRACE_ID_LOOKBACK_SECONDS
    active_apps: list[tuple[int, str, int]] = []
    idle_apps: list[tuple[int, str, int]] = []
    for (bk_biz_id, app_name, app_id), raw_ckpt in zip(batch_items, raw_checkpoints, strict=True):
        fallback_start = TopoHandler.calculate_fallback_start(raw_ckpt, probe_now)
        threshold_us = min(recent_window_start, fallback_start) * 1_000_000
        latest_end_us = latest_end_by_name.get(app_name)
        if latest_end_us is not None and latest_end_us >= threshold_us:
            active_apps.append((bk_biz_id, app_name, app_id))
        else:
            idle_apps.append((bk_biz_id, app_name, app_id))
    return active_apps, idle_apps


def _cleanup_idle_shared_apps(
    cleanups_by_rt: dict[str, list[tuple[int, str, int]]],
    *,
    round_minute: int,
    redis_client: Any,
) -> None:
    """在分钟锁释放后按共享表读取一次保留期，逐应用持锁执行轻量拓扑过期清理。"""
    for rt_id, idle_items in cleanups_by_rt.items():
        try:
            retention_days = (
                ESStorage.objects.filter(table_id=rt_id, bk_tenant_id=DEFAULT_TENANT_ID)
                .values_list("retention", flat=True)
                .get()
            )
        except Exception:
            logger.exception(
                "[trace_discovery] event=probe_retention_failed rt_id=%s round=%s idle_count=%s",
                rt_id,
                round_minute,
                len(idle_items),
            )
            continue

        for bk_biz_id, app_name, app_id in idle_items:
            lock_key = _app_discover_lock_key(bk_biz_id, app_name)
            lock = redis_client.lock(lock_key, timeout=60, thread_local=False)
            try:
                with renewing_redis_lock(lock, lock.timeout) as lease:
                    if lease is None:
                        logger.info(
                            "[trace_discovery] event=idle_cleanup_skipped rt_id=%s round=%s app_id=%s bk_biz_id=%s app_name=%s reason=app_lock_held",
                            rt_id,
                            round_minute,
                            app_id,
                            bk_biz_id,
                            app_name,
                        )
                        continue
                    TopoHandler.cleanup_idle(bk_biz_id, app_name, retention_days)
            except Exception:
                logger.exception(
                    "[trace_discovery] event=idle_cleanup_failed rt_id=%s round=%s app_id=%s bk_biz_id=%s app_name=%s",
                    rt_id,
                    round_minute,
                    app_id,
                    bk_biz_id,
                    app_name,
                )


def topo_discover_cron():
    started_at = timezone.now()
    parent = current_task if current_task and current_task.name == TOPO_DISCOVER_TASK_NAME else None
    headers = (parent.request.headers or {}) if parent else {}
    scheduled_at = headers.get(DISCOVERY_SCHEDULED_AT, started_at.timestamp())
    scheduled_time = datetime.datetime.fromtimestamp(scheduled_at, tz=started_at.tzinfo).replace(
        second=0, microsecond=0
    )
    try:
        _dispatch_discovery_round(scheduled_time, started_at)
    except Exception as exc:
        if parent and not parent.request.called_directly:
            raise parent.retry(exc=exc, countdown=30, headers={**headers, DISCOVERY_SCHEDULED_AT: scheduled_at})
        raise


def _dispatch_discovery_round(scheduled_time: datetime.datetime, started_at: datetime.datetime) -> None:
    regular_interval = 10
    interval_quick = settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL
    quick_age = datetime.timedelta(minutes=settings.APM_APPLICATION_QUICK_REFRESH_DELTA)
    ebpf_application_ids = [e["application_id"] for e in EbpfApplicationConfig.objects.all().values("application_id")]
    applications = ApmApplication.objects.filter(Q(is_enabled=True) & ~Q(id__in=ebpf_application_ids)).values_list(
        "bk_biz_id", "app_name", "id", "create_time"
    )
    due: list[tuple[int, str, int]] = []
    quick_app_ids: set[int] = set()
    for bk_biz_id, app_name, app_id, create_time in applications:
        # 新应用仍保留快速发现频率，未命中本轮的应用不访问 Redis 锁。
        if create_time > scheduled_time:
            continue
        is_quick = scheduled_time - create_time < quick_age
        if is_quick:
            quick_app_ids.add(app_id)
        refresh_interval = interval_quick if is_quick and interval_quick > 0 else regular_interval
        if app_id % refresh_interval == scheduled_time.minute % refresh_interval:
            due.append((bk_biz_id, app_name, app_id))
    if not due:
        return

    round_minute = int(scheduled_time.timestamp() // 60)
    key = f"apm.tasks.topo.discover.{settings.PLATFORM}.{settings.ENVIRONMENT}.{round_minute}"
    client = ApmCacheHandler.get_redis_client()
    lock = client.lock(f"{key}.lock", timeout=60, thread_local=False)
    due_cleanups_by_rt: dict[str, list[tuple[int, str, int]]] = defaultdict(list)
    last_error: Exception | None = None

    with renewing_redis_lock(lock, lock.timeout) as check_lease:
        if check_lease is None:
            raise LockError(msg=f"topology discovery round {round_minute} is being dispatched")
        sent = {int(app_id) for app_id in client.smembers(key)}
        pending_due = [(bk_biz_id, app_name, app_id) for bk_biz_id, app_name, app_id in due if app_id not in sent]
        skipped = len(due) - len(pending_due)

        def dispatch_one(bk_biz_id: int, app_name: str, app_id: int) -> None:
            nonlocal last_error
            check_lease()
            try:
                enqueued_at = time.time()
                task = handler.apply_async(args=(bk_biz_id, app_name), headers={"discovery_enqueued_at": enqueued_at})
            except Exception as exc:
                last_error = exc
                logger.exception(
                    "[trace_discovery] event=dispatch_failed bk_biz_id=%s app_name=%s", bk_biz_id, app_name
                )
                return
            # 与发布确认逐条对应，重试时只补本轮尚未派发的应用。TTL 覆盖父任务最长有效期。
            with client.pipeline() as pipe:
                pipe.sadd(key, app_id)
                pipe.expire(key, 3600)
                pipe.execute()
            logger.info(
                "[trace_discovery] event=dispatched bk_biz_id=%s app_name=%s task_id=%s dispatch_delay_s=%.3f round=%s",
                bk_biz_id,
                app_name,
                task.id,
                enqueued_at - started_at.timestamp(),
                round_minute,
            )

        # 新建快刷与 UQ 黑名单业务不参与共享表探活。
        shared_rts_by_id: dict[int, str | None] = {}
        black_bizs = {str(item) for item in (settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST or [])}
        if "*" not in black_bizs:
            probe_candidate_ids = [
                app_id
                for bk_biz_id, _, app_id in pending_due
                if app_id not in quick_app_ids and str(bk_biz_id) not in black_bizs
            ]
            shared_rts_by_id = query_shared_rts_by_app_ids(probe_candidate_ids)

        # 独占数据源、快刷与黑名单应用先行直派，避免受后续共享表探活耗时影响。
        probe_groups: dict[str, list[tuple[int, str, int]]] = defaultdict(list)
        for bk_biz_id, app_name, app_id in pending_due:
            shared_rt = shared_rts_by_id.get(app_id)
            if shared_rt:
                probe_groups[shared_rt].append((bk_biz_id, app_name, app_id))
            else:
                dispatch_one(bk_biz_id, app_name, app_id)

        # 常规应用已按 regular_interval（10 min）取模分入各分钟，需先整除消去分钟余数再按 6 小时周期错峰（避免 lcm(10, 36)=180 缩半周期）。
        cleanup_slots = IDLE_CLEANUP_INTERVAL_MINUTES // regular_interval
        cleanup_slot = (round_minute // regular_interval) % cleanup_slots
        idle_skipped = 0
        probe_circuit_open = False
        for rt_id, items in probe_groups.items():
            for offset in range(0, len(items), PROBE_BATCH_SIZE):
                batch_items = items[offset : offset + PROBE_BATCH_SIZE]
                check_lease()
                to_dispatch = batch_items
                if not probe_circuit_open:
                    try:
                        to_dispatch, idle_apps = _probe_shared_rt_batch(client, rt_id, batch_items, int(time.time()))
                    except Exception as exc:
                        # 单次 UQ 超时为 60 s，遇网络异常开启本轮短路防连续阻塞；单批协议或数据异常仅回退当前批次。
                        probe_circuit_open = isinstance(exc, requests.Timeout | requests.ConnectionError)
                        logger.exception(
                            "[trace_discovery] event=%s rt_id=%s round=%s batch_size=%s",
                            "probe_network_fallback" if probe_circuit_open else "probe_batch_fallback",
                            rt_id,
                            round_minute,
                            len(batch_items),
                        )
                    else:
                        # 静默应用不记入 sent，若本轮因其他应用入队失败触发 30 s 重试，新到数据仍可被重探唤醒。
                        idle_skipped += len(idle_apps)
                        due_cleanups_by_rt[rt_id].extend(
                            (bk_biz_id, app_name, app_id)
                            for bk_biz_id, app_name, app_id in idle_apps
                            if (app_id // regular_interval) % cleanup_slots == cleanup_slot
                        )

                for bk_biz_id, app_name, app_id in to_dispatch:
                    dispatch_one(bk_biz_id, app_name, app_id)

        logger.info(
            "[trace_discovery] event=dispatch_round round=%s due=%s already_sent=%s idle_skipped=%s cleanup_due=%s",
            round_minute,
            len(due),
            skipped,
            idle_skipped,
            sum(len(items) for items in due_cleanups_by_rt.values()),
        )

    if last_error:
        raise last_error
    if due_cleanups_by_rt:
        _cleanup_idle_shared_apps(due_cleanups_by_rt, round_minute=round_minute, redis_client=client)


@app.task(ignore_result=True, queue="celery_cron")
@backend_query_batch()
def datasource_discover_handler(
    datasource: MetricDataSource | LogDataSource,
    interval: int,
    start_time: int,
    data_type: str = TelemetryDataType.METRIC.value,
) -> None:
    cur: datetime.datetime = timezone.now()
    all_seconds: int = interval * 60
    for discover_cls in DiscoverContainer.list_discovers(data_type):
        split_seconds: int = discover_cls.SPLIT_SECONDS or all_seconds
        for offset in range(0, all_seconds, split_seconds):
            discover_cls(datasource).discover(start_time + offset, start_time + offset + split_seconds)

    logger.info(
        f"[datasource_discover_handler] finished datasource discover, "
        f"({datasource.bk_biz_id}){datasource.app_name} elapsed: {(timezone.now() - cur).seconds}s"
    )


def datasource_discover_cron() -> None:
    """Metric、Log 数据源数据发现。"""
    interval: int = 10
    current_time: datetime.datetime = timezone.now()
    current_timestamp: int = int(current_time.timestamp())
    slug: int = current_time.minute % interval
    valid_application_mapping: dict[tuple[int, str], dict[str, Any]] = {
        (item["bk_biz_id"], item["app_name"]): item
        for item in ApmApplication.objects.filter(is_enabled=Value(1)).values(
            "id", "bk_biz_id", "app_name", "is_enabled_metric", "is_enabled_log"
        )
    }
    for data_type, datasource_model in (
        (TelemetryDataType.METRIC.value, MetricDataSource),
        (TelemetryDataType.LOG.value, LogDataSource),
    ):
        datasource_mapping: dict[tuple[int, str], MetricDataSource | LogDataSource] = {
            (item.bk_biz_id, item.app_name): item
            for item in datasource_model.objects.filter(~Q(result_table_id="") & ~Q(bk_data_id=-1))
            if valid_application_mapping.get((item.bk_biz_id, item.app_name), {}).get(f"is_enabled_{data_type}")
        }
        for key, datasource in datasource_mapping.items():
            app_id: int = valid_application_mapping[key]["id"]
            # 未命中本轮的应用不访问 Redis 锁
            if app_id % interval != slug:
                continue
            try:
                apm_cache_handler = ApmCacheHandler()
                with apm_cache_handler.distributed_lock("datasource_discover", app_id=app_id):
                    logger.info(f"[datasource_discover_cron] delay {data_type} task for app_id: {app_id}")
                    datasource_discover_handler.delay(
                        datasource, interval, current_timestamp - interval * 60, data_type
                    )
            except LockError:
                logger.info(f"skipped: [datasource_discover_cron] already running. app_id: {app_id}")
                continue
            except Exception:
                logger.exception(f"[datasource_discover_cron] dispatch {data_type} task failed for app_id: {app_id}")
                continue


def refresh_apm_config():
    # 30分钟刷新一次
    interval = 30
    to_be_refreshed = list(ApmApplication.objects.filter(is_enabled=True).values_list("bk_biz_id", "app_name"))
    slug = datetime.datetime.now().minute % interval
    for index, application in enumerate(to_be_refreshed):
        bk_biz_id, app_name = application
        if index % interval == slug:
            logger.info(f"[refresh_apm_config]: publish application [{bk_biz_id}]({app_name})")
            refresh_apm_application_config.delay(bk_biz_id, app_name, skip_k8s=True)


def refresh_apm_config_to_k8s():
    """
    刷新所有 APM 应用的 K8s 配置（获取全部数据进行批量调度）
    """
    # 获取所有启用的应用
    applications = list(ApmApplication.objects.filter(is_enabled=True))
    if not applications:
        return

    try:
        ApplicationConfig.refresh_k8s(applications, need_config_cache=True)
        logger.info(f"[refresh_apm_config_to_k8s]: batch publish k8s config for {len(applications)} applications")
    except Exception as e:  # pylint: disable=broad-except
        logger.exception(f"[RefreshApmApplicationK8sConfigFailed] Err => {str(e)}; Applications => {applications}")


def refresh_apm_platform_config():
    # 每个租户下发一份平台配置
    for tenant in api.bk_login.list_tenant():
        try:
            PlatformConfig.refresh(tenant["id"])
        except Exception as e:  # pylint: disable=broad-except
            logger.error(f"[refresh_apm_platform_config]: refresh tenant_id({tenant}) platform config error({e})")

    # 每个集群下发一份平台配置
    PlatformConfig.refresh_k8s()


@app.task(ignore_result=True, queue="celery_cron")
def refresh_apm_application_config(bk_biz_id: int, app_name: str, skip_k8s: bool = False):
    _app = ApmApplication.objects.get(bk_biz_id=bk_biz_id, app_name=app_name)
    # 刷新k8s配置
    if not skip_k8s:
        ApplicationConfig.refresh_k8s([_app])
    # 刷新节点管理配置
    ApplicationConfig(_app).refresh()


@app.task(ignore_result=True, queue="celery_cron")
def create_virtual_metric(bk_biz_id, app_name):
    """创建APM应用在计算平台的虚拟指标计算Flow"""
    logger.info(f"[create_virtual_metric] start create virtual metric, bk_biz_id: {bk_biz_id} app_name: {app_name}")
    metric = MetricDataSource.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).first()
    if not metric:
        logger.info(f"[create_virtual_metric] bk_biz_id: {bk_biz_id} app_name: {app_name} metric table not found, skip")
        return

    # 空间下应用不创建虚拟指标
    if int(metric.bk_biz_id) > 0 and settings.IS_ACCESS_BK_DATA:
        try:
            VirtualMetricFlow(metric).update_or_create()
        except Exception as e:  # noqa
            EventReportHelper.report(f"应用：({bk_biz_id}){app_name} 开启虚拟指标失败")


@app.task(ignore_result=True, queue="celery_cron")
def create_or_update_tail_sampling(trace_datasource, data, operator=None):
    """创建/更新尾部采样Flow"""
    bk_biz_id = trace_datasource.bk_biz_id
    app_name = trace_datasource.app_name
    if settings.ENABLE_MULTI_TENANT_MODE:
        set_local_tenant_id(bk_biz_id_to_bk_tenant_id(bk_biz_id))
    operator_display_name = get_user_display_name(operator) if operator else operator
    try:
        TailSamplingFlow(trace_datasource, data).start()
        EventReportHelper.report(
            f"应用: ({bk_biz_id}){app_name} 开启尾部采样成功，操作人：{operator_display_name}, 规则: {data}"
        )
    except Exception as e:  # noqa
        EventReportHelper.report(f"应用：({bk_biz_id}){app_name} 开启尾部采样失败，操作人：{operator_display_name}")


@app.task(ignore_result=True, queue="celery_cron")
def sync_tail_sampling_es_storage(bk_biz_id, app_name):
    """存储配置变更后，让尾部采样 Flow 的 ES 写入目标跟随 Trace 结果表当前集群"""
    if settings.ENABLE_MULTI_TENANT_MODE:
        set_local_tenant_id(bk_biz_id_to_bk_tenant_id(bk_biz_id))
    trace_datasource = TraceDataSource.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).first()
    if not trace_datasource or not TailSamplingFlow.should_sync_v4_es_storage(bk_biz_id, app_name):
        return

    flow = TailSamplingFlow(trace_datasource, {})
    try:
        switched = flow.sync_v4_es_storage()
        if switched:
            before, after = switched
            EventReportHelper.report(f"应用：({bk_biz_id}){app_name} 尾部采样 Flow 已切换存储集群：{before} -> {after}")
    except Exception as e:  # noqa
        flow.logger.exception(f"sync tail sampling es storage failed: {e}")
        EventReportHelper.report(f"应用：({bk_biz_id}){app_name} 尾部采样 Flow 切换存储集群失败")


@app.task(ignore_result=True, queue="celery_cron")
def check_pre_calculate_fields_update():
    logger.info(f"[check_pre_calculate_fields_update] start {datetime.datetime.now()}")
    PrecalculateStorage.handle_fields_update()
    logger.info(f"[check_pre_calculate_fields_update] end {datetime.datetime.now()}")


@app.task(ignore_result=True, queue="celery_cron")
def check_apm_consul_config():
    """遍历应用检查consul配置是否需要更新"""
    logger.info(f"[check_apm_consul_config] start {datetime.datetime.now()}")
    ConsulHandler.check_update()
    logger.info(f"[check_apm_consul_config] end {datetime.datetime.now()}")


@app.task(ignore_result=True, queue="celery_cron")
def refresh_active_profiling_consul_config(bk_biz_id: int):
    """业务开通主动 Profiling 后，同步其事件分组 DataID 的 Kafka 信息到 consul"""
    ActiveProfilingConsulHandler.refresh(bk_biz_id)


@app.task(ignore_result=True, queue="celery_cron")
def check_active_profiling_consul_config():
    """遍历开通主动 Profiling 的业务，对账 consul 中的事件分组 DataID 配置"""
    logger.info(f"[check_active_profiling_consul_config] start {datetime.datetime.now()}")
    ActiveProfilingConsulHandler.check_update()
    logger.info(f"[check_active_profiling_consul_config] end {datetime.datetime.now()}")


@app.task(ignore_result=True, queue="celery_cron")
def stop_expired_active_profiling_tasks():
    """主动 Profiling 的指定时间/周期计划最后一次执行过去 1 天后停用，由节点管理移除各主机上残留的子配置"""
    logger.info(f"[stop_expired_active_profiling_tasks] start {datetime.datetime.now()}")
    ActiveProfilingNodeManHandler.stop_expired_tasks()
    logger.info(f"[stop_expired_active_profiling_tasks] end {datetime.datetime.now()}")


@app.task(ignore_result=True, queue="celery_cron")
def profile_handler(bk_biz_id: int, app_name: str):
    logger.info(f"[profile_handler] ({bk_biz_id}){app_name} start at {datetime.datetime.now()}")
    try:
        ProfileDiscoverHandler(bk_biz_id, app_name).discover()
    except Exception as e:  # noqa
        logger.error(f"[profile_handler] occur exception of {bk_biz_id}-{app_name}: {e}")
    logger.info(f"[profile_handler] ({bk_biz_id}){app_name} end at {datetime.datetime.now()}")


def profile_discover_cron() -> None:
    """定时发现 Profile 服务。"""
    logger.info(f"[profile_discover_cron] start at {datetime.datetime.now()}")
    apps = [
        (i["bk_biz_id"], i["app_name"])
        for i in ApmApplication.objects.filter(is_enabled=True, is_enabled_profiling=True).values(
            "bk_biz_id", "app_name"
        )
    ]
    apps = [i for i in ProfileDataSource.objects.all() if (i.bk_biz_id, i.app_name) in apps]

    for item in apps:
        logger.info(f"[profile_discover_cron] start handle. ({item.bk_biz_id}){item.app_name}")
        profile_handler(item.bk_biz_id, item.app_name)
        logger.info(f"[profile_discover_cron] finished handle. ({item.bk_biz_id}){item.app_name}")

    logger.info(f"[profile_discover_cron] end at {datetime.datetime.now()}")


def k8s_bk_collector_discover_cron():
    """
    定时寻找安装 bk-collector 的集群
    """
    logger.info("[bk_collector_discover_cron] start")

    # TODO 这里需要改为走 api 直接获取到集群列表
    from apm_ebpf.models import ClusterRelation

    cluster_mapping = ClusterRelation.all_cluster_ids()
    logger.info(f"[bk_collector_discover_cron] start to discover bk-collector in {len(cluster_mapping)} clusters")

    collector_checker = BkCollectorInstaller.generator()
    for cluster_id, related_bk_biz_ids in cluster_mapping.items():
        related_bk_biz_ids = list(related_bk_biz_ids)
        next(collector_checker)(cluster_id=cluster_id, related_bk_biz_ids=related_bk_biz_ids).check_installed()

    # [2] 为安装了 bk-collector 的集群创建默认应用 && 下发配置 !!!具体实现交给 apm.tasks 模块处理
    logger.info("[bk_collector_discover_cron] end")


@app.task(ignore_result=True, queue="celery_cron")
def sync_trace_scope_index_set(bk_biz_id: int) -> None:
    """同步单个白名单 Trace 数据源域的 BKLog 索引集。"""
    if bk_biz_id not in settings.APM_CROSS_APP_TRACE_SEARCH_SCOPE_WHITE_LIST:
        logger.info("[sync_trace_scope_index_set] skipped non-whitelisted scope: bk_biz_id=%s", bk_biz_id)
        return

    bk_tenant_id = bk_biz_id_to_bk_tenant_id(bk_biz_id)
    set_local_tenant_id(bk_tenant_id)
    with ApmCacheHandler().distributed_lock(
        "trace_scope_index_set",
        wait_time=20,
        bk_tenant_id=bk_tenant_id,
        bk_biz_id=bk_biz_id,
    ):
        TraceScopeIndexSetHandler.sync(bk_tenant_id, bk_biz_id)


@app.task(ignore_result=True, queue="celery_cron")
def sync_trace_scope_index_sets() -> None:
    """扫描白名单并投递单 Trace 数据源域同步任务。"""
    for bk_biz_id in settings.APM_CROSS_APP_TRACE_SEARCH_SCOPE_WHITE_LIST:
        sync_trace_scope_index_set.delay(bk_biz_id)


def _schedule_trace_scope_index_set_sync(bk_biz_id: int) -> None:
    if bk_biz_id in settings.APM_CROSS_APP_TRACE_SEARCH_SCOPE_WHITE_LIST:
        sync_trace_scope_index_set.delay(bk_biz_id)


@app.task(ignore_result=True, queue="celery_cron")
def create_application_async(application_id, storage_config, options, cur_retry_times=0):
    """后台创建应用"""

    try:
        application = ApmApplication.objects.get(id=application_id)
        if settings.ENABLE_MULTI_TENANT_MODE:
            set_local_tenant_id(application.bk_tenant_id)
        application.apply_datasource(storage_config, storage_config, options)
        create_user = get_user_display_name(application.create_user)
        EventReportHelper.report(
            f"[异步创建任务] 业务：{application.bk_biz_id}，"
            f"应用：{application.app_name}，"
            f"创建人：{create_user}，创建成功"
        )
    except Exception as e:  # pylint: disable=broad-except
        logger.error(f"[create_application_async] occur exception of app_id:{application_id} error: {e}")
        EventReportHelper.report(
            f"[异步创建任务] 应用 ID {application_id} 异步创建失败，需要人工介入，当前重试次数({cur_retry_times})，错误详情：{e}"
        )
        next_retry_times = cur_retry_times + 1
        if next_retry_times <= 2:
            create_application_async.apply_async(
                args=(application_id, storage_config, options, next_retry_times),
                countdown=next_retry_times * 60,
            )
        return

    _schedule_trace_scope_index_set_sync(application.bk_biz_id)

    # 创建成功后立即下发一次配置
    application = ApmApplication.objects.get(id=application_id)  # 这里从 DB 重新获取一次
    # ApplicationConfig(application).refresh()   # 走节点管理的方式，这里太慢。暂时不下发，走周期的方式
    ApplicationConfig.refresh_k8s([application])

    # 异步分派预计算任务
    bmw_task_cron.apply_async(countdown=60)


@app.task(ignore_result=True, queue="celery_cron")
@backend_query_batch()
def bmw_task_cron():
    """
    定时检测所有应用的 BMW 预计算任务是否正常运行
    """
    if settings.APM_BMW_TASK_CRON_DRY_RUN:
        logger.info("[bmw_task_cron] dry run, skip")
        return

    set_local_tenant_id(DEFAULT_TENANT_ID)
    unopened_mapping, running_mapping, removed_tasks = PreCalculateCheck.get_application_info_mapping()
    distribution = PreCalculateCheck.calculate_distribution(running_mapping, unopened_mapping)
    PreCalculateCheck.distribute(distribution)
    if len(removed_tasks) > 5:
        # 删除大量任务时 进行告警&人工处理
        EventReportHelper.report(
            f"[预计算定时任务] 出现 {len(removed_tasks)} 个删除任务，请检查数据是否正确。{removed_tasks}"
        )
    else:
        PreCalculateCheck.batch_remove(removed_tasks)


@app.task(ignore_result=True, queue="celery_cron")
def delete_application_async(bk_biz_id, app_name, operator=None):
    """
    异步删除 API 侧 APM 应用
    """
    application = ApmApplication.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).first()
    if settings.ENABLE_MULTI_TENANT_MODE:
        bk_tenant_id = application.bk_tenant_id if application else bk_biz_id_to_bk_tenant_id(bk_biz_id)
        set_local_tenant_id(bk_tenant_id)
    operator_display_name = get_user_display_name(operator) if operator else operator
    if not application:
        logger.info(f"[DeleteApplication] application: {bk_biz_id}-{app_name} not found")
        EventReportHelper.report(
            f"操作人: {operator_display_name} 尝试删除应用: ({bk_biz_id}){app_name} 但是此应用未在 DB 中"
        )
        return

    qps = QpsConfig.get_application_qps(bk_biz_id, app_name)
    if qps != -1:
        QpsConfig.refresh_config(
            application.bk_biz_id,
            application.app_name,
            AppConfigBase.APP_LEVEL,
            application.app_name,
            [{"qps": -1}],
        )

    try:
        refresh_apm_application_config(application.bk_biz_id, application.app_name)
        application.stop_trace()
        application.stop_profiling()
        application.stop_metric()
        application.stop_log()
        EventReportHelper.report(f"操作人: {operator_display_name} 删除了应用: ({bk_biz_id}){app_name}")
    except Exception as e:  # noqa
        logger.exception(
            f"[DeleteApplication] stop app: {application.bk_biz_id}-{application.app_name} failed {e} "
            f"{traceback.format_exc()}"
        )
        get_current_span().record_exception(e)
        EventReportHelper.report(f"删除应用: ({bk_biz_id}){app_name} 失败，操作人: {operator_display_name}")
    application.delete()
    _schedule_trace_scope_index_set_sync(bk_biz_id)

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

# 数据源
import logging

from django.conf import settings
from prometheus_client.exposition import push_to_gateway
from prometheus_client.utils import INF

from core.prometheus.base import (
    REGISTRY,
    BkCollectorRegistry,
    Counter,
    Gauge,
    Histogram,
)
from core.prometheus.tools import get_metric_agg_gateway_url, udp_handler

logger = logging.getLogger(__name__)


class Empty:
    pass


DeploymentNotSet = Empty()
DEPLOYMENT = DeploymentNotSet


def refresh_deployment():
    try:
        with open("/etc/hostname") as f:
            hostname = f.read().strip()
        if hostname.count("-") < 2:
            return ""
        return hostname.rsplit("-", 2)[0]
    except FileNotFoundError:
        return ""


def report_all(job: str = settings.DEFAULT_METRIC_PUSH_JOB, registry: BkCollectorRegistry = REGISTRY):
    """
    批量上报指标
    """
    global DEPLOYMENT
    if registry.is_empty():
        return
    if DEPLOYMENT is DeploymentNotSet:
        DEPLOYMENT = refresh_deployment()
    if not get_metric_agg_gateway_url():
        return
    METRIC_PUSH_COUNT.labels(deployment=DEPLOYMENT).inc()
    snapshot = registry.take_snapshot()
    try:
        # 发送消息
        push_to_gateway(gateway="", job=job, registry=snapshot, handler=udp_handler)
    except Exception:
        # handler已经打了日志了，这里只是为了防止上报过程出现任何异常导致正常逻辑无法走下去
        # 数据放回 registry，随下次上报重发
        snapshot.restore()
        return

    snapshot.commit()


def safe_push_to_gateway(job: str = settings.DEFAULT_METRIC_PUSH_JOB, registry: BkCollectorRegistry = REGISTRY):
    """安全批量上报指标"""
    # Q: 为什么该函数会在请求中被直接调用，而不是定期后台上报？
    # A: 当前我们的 prometheus client 是以单进程维度启动，数据存储放在进程内存中
    #    而如果我们改用多进程模式，push gateway 反而不合适了
    #    https://github.com/prometheus/client_python#multiprocess-mode-eg-gunicorn
    #    可以理解为 pushgateway 充当一个远端的分布式共享内存，所以这里可以直推
    try:
        report_all(job, registry)
    except Exception:
        logger.exception("failed to report data to gateway")


class StatusEnum:
    """
    任务状态枚举
    """

    SUCCESS = "success"
    FAILED = "failed"
    DEFERRED = "deferred"

    @classmethod
    def from_exc(cls, expr):
        return cls.FAILED if expr else cls.SUCCESS


METRIC_PUSH_COUNT = Counter(
    name="bkmonitor_metric_push_count",
    documentation="metric 推送次数",
    labelnames=("deployment",),
)

SPACE_QUERY_COUNT = Counter(
    name="bkmonitor_space_query_count",
    documentation="空间查询次数",
    labelnames=("using_cache", "role"),
)

CRON_TASK_EXECUTE_TIME = Histogram(
    name="bkmonitor_cron_task_execute_time",
    documentation="周期任务执行时间",
    labelnames=("task_name", "queue"),
    buckets=(1, 5, 10, 30, 60, 120, 180, 240, 300, 450, 600, 900, 1800, 3000, 10000, INF),
)

CRON_TASK_EXECUTE_COUNT = Counter(
    name="bkmonitor_cron_task_execute_count",
    documentation="周期任务执行次数",
    labelnames=("task_name", "status", "exception", "queue"),
)

CRON_BCS_SUB_TASK_EXECUTE_TIME = Histogram(
    name="bkmonitor_cron_bcs_sub_task_execute_time",
    documentation="BCS子任务执行时间",
    labelnames=("task_name", "sync_bcs_cluster_id", "queue"),
    buckets=(1, 5, 10, 30, 60, 120, 180, 240, 300, 450, 600, 900, 1800, 3000, 10000, INF),
)

CRON_BCS_SUB_TASK_EXECUTE_COUNT = Counter(
    name="bkmonitor_cron_bcs_sub_task_execute_count",
    documentation="BCS子任务执行次数",
    labelnames=("task_name", "sync_bcs_cluster_id", "status", "exception", "queue"),
)

DATASOURCE_QUERY_TIME = Histogram(
    name="bkmonitor_datasource_query_time",
    documentation="各数据源查询请求耗时",
    labelnames=("data_source_label", "data_type_label", "role", "result_table", "api"),
)

DATASOURCE_QUERY_COUNT = Counter(
    name="bkmonitor_datasource_query_count",
    documentation="各数据源查询请求次数",
    labelnames=("data_source_label", "data_type_label", "role", "result_table", "api", "status", "exception"),
)

# access
ACCESS_DATA_PROCESS_TIME = Histogram(
    name="bkmonitor_access_data_process_time",
    documentation="access(data) 模块处理耗时",
    labelnames=("strategy_group_key",),
)

ACCESS_DATA_PROCESS_COUNT = Counter(
    name="bkmonitor_access_data_process_count",
    documentation="access(data) 模块处理次数",
    labelnames=("strategy_group_key", "status", "exception"),
)

ACCESS_DATA_PROCESS_PULL_DATA_COUNT = Counter(
    name="bkmonitor_access_data_process_pull_data_count",
    documentation="access(data) 模块数据拉取条数",
    labelnames=("strategy_group_key",),
)

ACCESS_EVENT_PROCESS_TIME = Histogram(
    name="bkmonitor_access_event_process_time",
    documentation="access(event) 模块处理耗时",
    labelnames=("data_id",),
)

ACCESS_EVENT_PROCESS_COUNT = Counter(
    name="bkmonitor_access_event_process_count",
    documentation="access(event) 模块处理次数",
    labelnames=("data_id", "status", "exception"),
)

ACCESS_EVENT_PROCESS_PULL_DATA_COUNT = Counter(
    name="bkmonitor_access_event_process_pull_data_count",
    documentation="access(event) 模块数据拉取条数",
    labelnames=("data_id",),
)

ACCESS_PROCESS_PUSH_DATA_COUNT = Counter(
    name="bkmonitor_access_process_push_data_count",
    documentation="access 模块数据推送条数",
    labelnames=("strategy_id", "type"),
)

ACCESS_TOKEN_FORBIDDEN_COUNT = Counter(
    name="bkmonitor_access_token_forbidden_count",
    documentation="access 流控限制次数",
)

ACCESS_INCIDENT_PROCESS_COUNT = Counter(
    name="bkmonitor_access_incident_process_count",
    documentation="access(incident) 模块处理次数",
    labelnames=("status", "exception"),
)

# detect
DETECT_PROCESS_TIME = Histogram(
    name="bkmonitor_detect_process_time",
    documentation="detect 模块处理耗时",
    labelnames=("strategy_id",),
)

DETECT_PROCESS_COUNT = Counter(
    name="bkmonitor_detect_process_count",
    documentation="detect 模块处理次数",
    labelnames=("strategy_id", "status", "exception"),
)

DETECT_PROCESS_DATA_COUNT = Counter(
    name="bkmonitor_detect_process_data_count",
    documentation="detect 模块数据处理条数",
    labelnames=("strategy_id", "type"),
)

# 新维度值检测(NewSeries)自监控：失败安全分支会静默不报，故指标是能力闭环的一部分。
NEW_SERIES_PROCESS_TIME = Histogram(
    name="bkmonitor_new_series_pre_detect_time",
    documentation="NewSeries pre_detect(读旧态+写新态)耗时",
    labelnames=("strategy_id",),
    # 显式桶覆盖到 60s(整次 strategy detect 锁顶): 包装类默认桶顶=30s, 超 30s 全塌进 +Inf,
    # p95/p99 会饱和、分不清 31s 与 59s(恰是锁危险区)。低端保留亚秒分辨率(现实最坏 ~7s)。
    buckets=(0.1, 0.5, 1.0, 2.5, 5.0, 7.5, 10.0, 15.0, 20.0, 30.0, 45.0, 60.0, INF),
)

NEW_SERIES_PROCESS_COUNT = Counter(
    name="bkmonitor_new_series_process_count",
    documentation=(
        "NewSeries 处理计数(type: seen_write/trim/over_limit/invalid_value/active_failure/active_over_limit/active_trim/claimed_trim/failure)"
    ),
    labelnames=("strategy_id", "type"),
)

# trigger
TRIGGER_PROCESS_TIME = Histogram(
    name="bkmonitor_trigger_process_time",
    documentation="trigger 模块处理耗时",
    labelnames=("strategy_id",),
)

TRIGGER_PROCESS_COUNT = Counter(
    name="bkmonitor_trigger_process_count",
    documentation="trigger 模块处理次数",
    labelnames=("strategy_id", "status", "exception"),
)

TRIGGER_PROCESS_PULL_DATA_COUNT = Counter(
    name="bkmonitor_trigger_process_pull_data_count",
    documentation="trigger 模块数据拉取条数",
    labelnames=("strategy_id",),
)

TRIGGER_PROCESS_PUSH_DATA_COUNT = Counter(
    name="bkmonitor_trigger_process_push_data_count",
    documentation="trigger 模块数据推送条数",
    labelnames=("strategy_id",),
)

# alarmd Detect→Trigger Shadow 自监控：旁路对旧链 fail-open，broker 拒绝只在指标和日志可见，
# 因此发布结果、耗时和已确认条数本身就是能力闭环的一部分。
# stage/status 都是有界枚举，禁止按 strategy_id、topic、partition 或错误文本展开。
ALARMD_SHADOW_PUBLISH_COUNT = Counter(
    name="bkmonitor_alarmd_shadow_publish_count",
    documentation="alarmd Shadow 发布次数(stage: access_v2/reference; status: success/failed)",
    labelnames=("stage", "status"),
)

ALARMD_SHADOW_PUBLISH_RECORD_COUNT = Counter(
    name="bkmonitor_alarmd_shadow_publish_record_count",
    documentation="alarmd Shadow 已获 broker 确认的记录条数(stage: access_v2/reference)",
    labelnames=("stage",),
)

ALARMD_SHADOW_PUBLISH_TIME = Histogram(
    name="bkmonitor_alarmd_shadow_publish_time",
    documentation="alarmd Shadow 异步发布耗时，含等待 broker 确认",
    labelnames=("stage", "status"),
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, INF),
)

ALARMD_SHADOW_ASYNC_JOB_COUNT = Counter(
    name="bkmonitor_alarmd_shadow_async_job_count",
    documentation="alarmd Shadow 异步任务阶段次数（阶段诊断指标，不用于计数守恒）",
    labelnames=("stage", "status"),
)

ALARMD_SHADOW_ACCESS_RECORD_COUNT = Counter(
    name="bkmonitor_alarmd_shadow_access_record_count",
    documentation="alarmd Access v2 终态记录漏斗(status: source/acked/dropped/ack_unknown)",
    labelnames=("status",),
)

ALARMD_SHADOW_ACCESS_RECORD_EXCLUSION_COUNT = Counter(
    name="bkmonitor_alarmd_shadow_access_record_exclusion_count",
    documentation="alarmd Access v2 从 source 到 wire 前排除的记录条数",
    labelnames=("reason",),
)

ALARMD_SHADOW_ACCESS_MESSAGE_COUNT = Counter(
    name="bkmonitor_alarmd_shadow_access_wire_message_count",
    documentation="alarmd Access v2 终态 wire message 漏斗(status: planned/acked/dropped/ack_unknown)",
    labelnames=("status",),
)

ALARMD_SHADOW_ACCESS_BYTES = Counter(
    name="bkmonitor_alarmd_shadow_access_wire_bytes",
    documentation="alarmd Access v2 终态 wire bytes 漏斗(status: planned/acked/dropped/ack_unknown)",
    labelnames=("status",),
)

STRATEGY_ROUTER_CACHE_REFRESH_FAIL = Counter(
    name="bkmonitor_strategy_router_cache_refresh_fail",
    documentation="告警后台 CacheRouter 进程路由缓存刷新失败次数（stale-while-error 保旧快照）",
    labelnames=("cluster",),
)

# nodata
NODATA_PROCESS_TIME = Histogram(
    name="bkmonitor_nodata_process_time",
    documentation="nodata 模块处理耗时",
    labelnames=("strategy_id",),
)

NODATA_PROCESS_COUNT = Counter(
    name="bkmonitor_nodata_process_count",
    documentation="nodata 模块处理次数",
    labelnames=("strategy_id", "status", "exception"),
)

NODATA_PROCESS_PULL_DATA_COUNT = Counter(
    name="bkmonitor_nodata_process_pull_data_count",
    documentation="nodata 模块数据拉取条数",
    labelnames=("strategy_id",),
)

NODATA_PROCESS_PUSH_DATA_COUNT = Counter(
    name="bkmonitor_nodata_process_push_data_count",
    documentation="nodata 模块数据推送条数",
    labelnames=("strategy_id",),
)

# alert
ALERT_PROCESS_TIME = Histogram(
    name="bkmonitor_alert_process_time",
    documentation="alert(builder) 模块处理耗时",
    labelnames=(),
)

ALERT_MANAGE_TIME = Histogram(
    name="bkmonitor_alert_manage_time",
    documentation="alert(manager) 模块处理耗时",
    labelnames=("status", "exception"),
)

ALERT_MANAGE_COUNT = Counter(
    name="bkmonitor_alert_manage_count",
    documentation="alert(manager) 模块处理告警量",
    labelnames=("status", "exception"),
)

ALERT_MANAGE_DEFERRED_COUNT = Counter(
    name="bkmonitor_alert_manage_deferred_count",
    documentation="alert(manager) 模块因瞬态基础设施错误延后重试的告警量(本批未 finalize, 下周期重跑, 不计入处理成功率)",
    labelnames=("exception",),
)

ALERT_PROCESS_PULL_EVENT_COUNT = Counter(
    name="bkmonitor_alert_process_pull_event_count",
    documentation="alert(builder) 模块事件拉取条数",
    labelnames=("status", "exception"),
)

ALERT_PROCESS_DROP_EVENT_COUNT = Counter(
    name="bkmonitor_alert_process_drop_event_count",
    documentation="alert(builder) 模块事件丢弃条数",
    labelnames=("bk_data_id", "topic", "strategy_id"),
)

ALERT_PROCESS_PUSH_DATA_COUNT = Counter(
    name="bkmonitor_alert_process_push_data_count",
    documentation="alert(builder) 模块数据推送条数",
    labelnames=("bk_data_id", "topic", "strategy_id", "is_saved"),
)

PROCESS_BIG_LATENCY = Histogram(
    name="bkmonitor_big_process_latency",
    documentation="处理延迟过大",
    labelnames=(
        "strategy_id",
        "module",
        "bk_biz_id",
        "strategy_name",
    ),
    buckets=(60, 90, 120, 180, 300, 450, 600, 900, 1200, 1800, INF),
)

PROCESS_OVER_FLOW = Counter(
    name="bkmonitor_process_overflow",
    documentation="模块处理量级过大",
    labelnames=("module", "strategy_id", "bk_biz_id", "strategy_name", "redis_node"),
)

CHECK_RESULT_OPPORTUNITY_TRIM_COUNT = Counter(
    name="bkmonitor_check_result_opportunity_trim_count",
    documentation="CHECK_RESULT 机会裁剪扫描、命令和删除成员计数",
    labelnames=("type",),
)

CHECK_RESULT_OPPORTUNITY_TRIM_TIME = Histogram(
    name="bkmonitor_check_result_opportunity_trim_time",
    documentation="CHECK_RESULT 机会裁剪任务耗时",
    labelnames=(),
)

CHECK_RESULT_OPPORTUNITY_TRIM_QUEUE_DELAY = Histogram(
    name="bkmonitor_check_result_opportunity_trim_queue_delay",
    documentation="CHECK_RESULT 机会裁剪任务排队耗时",
    labelnames=(),
)

TRIGGER_EVENT_RATE_LIMIT_DROP = Counter(
    name="bkmonitor_trigger_event_rate_limit_drop_total",
    documentation="trigger 模块按策略+数据时间戳限流后丢弃的 event 数",
    labelnames=("module", "strategy_id", "bk_biz_id", "strategy_name", "redis_node"),
)

DETECT_PROCESS_LATENCY = Histogram(
    name="bkmonitor_detect_process_latency",
    documentation="告警从 access 到 detect 模块的整体处理延迟",
    labelnames=("strategy_id",),
    buckets=(1, 2, 3, 5, 10, 15, 20, 30, 60, 180, 300, INF),
)

AIOPS_DETECT_ERROR_COUNT = Gauge(
    name="bkmonitor_aiops_detect_error_count",
    documentation="AIOPS SDK检测异常类型统计",
    labelnames=("strategy_id", "strategy_name", "bk_biz_id", "error_code"),
)

AIOPS_DETECT_DIMENSION_COUNT = Gauge(
    name="bkmonitor_aiops_detect_dimension_count",
    documentation="AIOPS SDK策略覆盖维度数量",
    labelnames=("strategy_id", "strategy_name", "bk_biz_id"),
)

AIOPS_DETECT_INVALID_DIMENSION_RATE = Gauge(
    name="bkmonitor_aiops_detect_invalid_dimension_rate",
    documentation="AIOPS SDK策略无效维度比例",
    labelnames=("strategy_id", "strategy_name", "bk_biz_id"),
)

AIOPS_PRE_DETECT_LATENCY = Gauge(
    name="bkmonitor_aiops_pre_detect_latency",
    documentation="AIOPS SDK策略预检测耗时",
    labelnames=("strategy_id", "strategy_name", "bk_biz_id"),
)

AIOPS_SAS_REQUEST_LATENCY = Histogram(
    name="bkmonitor_aiops_sas_request_latency",
    documentation="SAS 异常等级评分任务侧等待耗时，包含线程池调度时间",
    labelnames=("status",),
    buckets=(0.5, 1, 2, 3, 5, 8, 10, 15, 20, 30, 45, 60, INF),
)

AIOPS_SAS_REQUEST_COUNT = Counter(
    name="bkmonitor_aiops_sas_request_count_total",
    documentation="SAS 异常等级评分请求统计",
    labelnames=("status",),
)

AIOPS_SAS_REQUEST_POINT_COUNT = Histogram(
    name="bkmonitor_aiops_sas_request_point_count",
    documentation="单次 SAS 异常等级评分请求包含的异常点数量",
    buckets=(1, 2, 5, 10, 20, 50, 100, 200, 500, INF),
)

AIOPS_SAS_CLIENT_REQUEST_COUNT = Counter(
    name="bkmonitor_aiops_sas_client_request_count_total",
    documentation="SAS 客户端实际调用统计，batch_timeout 表示调用未在批次预算内完成",
    labelnames=("status",),
)

AIOPS_SAS_CLIENT_REQUEST_LATENCY = Histogram(
    name="bkmonitor_aiops_sas_client_request_latency",
    documentation="SAS 客户端实际调用耗时，不包含线程池调度时间；batch_timeout 记录批次截止时已观测耗时",
    labelnames=("status",),
    buckets=(0.5, 1, 2, 3, 5, 8, 10, 15, 20, 30, 45, 60, INF),
)

AIOPS_SAS_BATCH_COUNT = Counter(
    name="bkmonitor_aiops_sas_batch_count_total",
    documentation="SAS 动态告警等级处理批次统计",
    labelnames=("status",),
)

AIOPS_SAS_BATCH_LATENCY = Histogram(
    name="bkmonitor_aiops_sas_batch_latency",
    documentation="SAS 动态告警等级处理批次耗时",
    labelnames=("status",),
    buckets=(0.5, 1, 2, 3, 5, 8, 10, 15, 20, 30, 45, 60, INF),
)

AIOPS_SAS_BATCH_POINT_COUNT = Histogram(
    name="bkmonitor_aiops_sas_batch_point_count",
    documentation="单个 SAS 动态告警等级处理批次包含的异常点数量",
    buckets=(1, 2, 5, 10, 20, 50, 100, 200, 500, INF),
)

AIOPS_SAS_BATCH_REQUEST_COUNT = Histogram(
    name="bkmonitor_aiops_sas_batch_request_count",
    documentation="单个 SAS 动态告警等级处理批次发起的请求数量",
    buckets=(1, 2, 5, 10, 20, 50, 100, 200, 500, INF),
)

AIOPS_DYNAMIC_ALERT_LEVEL_POINT_COUNT = Counter(
    name="bkmonitor_aiops_dynamic_alert_level_point_count_total",
    documentation="智能异常检测动态告警等级功能覆盖点数",
    labelnames=("mode", "stage"),
)

AIOPS_SAS_RESULT_COUNT = Counter(
    name="bkmonitor_aiops_sas_result_count_total",
    documentation="SAS 异常等级评分结果统计",
    labelnames=("status",),
)

AIOPS_SAS_FALLBACK_COUNT = Counter(
    name="bkmonitor_aiops_sas_fallback_count_total",
    documentation="SAS 异常等级评分回退统计",
    labelnames=("reason",),
)

AIOPS_SAS_ALERT_LEVEL_COUNT = Counter(
    name="bkmonitor_aiops_sas_alert_level_count_total",
    documentation="SAS 动态告警等级分布",
    labelnames=("source", "alert_level"),
)

AIOPS_SAS_ALERT_LEVEL_PROJECTION_COUNT = Counter(
    name="bkmonitor_aiops_sas_alert_level_projection_count_total",
    documentation="SAS 原始告警等级到允许输出等级的投影统计",
    labelnames=("raw_alert_level", "alert_level"),
)

TRIGGER_PROCESS_LATENCY = Histogram(
    name="bkmonitor_trigger_process_latency",
    documentation="告警从 detect 到 trigger 模块的整体处理延迟",
    labelnames=("strategy_id",),
    buckets=(1, 2, 3, 5, 10, 15, 20, 30, 60, 180, 300, INF),
)

ALERT_PROCESS_LATENCY = Histogram(
    name="bkmonitor_alert_process_latency",
    documentation="告警从 trigger 到 builder 模块的整体处理延迟",
    labelnames=("bk_data_id", "topic", "strategy_id"),
    buckets=(1, 2, 3, 5, 10, 15, 20, 30, 60, 180, 300, INF),
)

ACCESS_TO_ALERT_PROCESS_LATENCY = Histogram(
    name="bkmonitor_access_to_alert_process_latency",
    documentation="告警从 access 到 builder 模块的整体处理延迟",
    labelnames=("bk_data_id", "topic", "strategy_id"),
    buckets=(1, 2, 3, 5, 10, 15, 20, 30, 60, 180, 300, INF),
)

ALERT_MANAGE_PUSH_DATA_COUNT = Counter(
    name="bkmonitor_alert_manage_push_data_count",
    documentation="alert(manager) 模块数据推送条数",
    labelnames=("strategy_id", "signal"),
)

ALERT_QOS_COUNT = Counter(
    name="bkmonitor_alert_qos_count",
    documentation="composite 模块动作推送条数",
    labelnames=("strategy_id", "is_blocked"),
)

ISSUE_FINGERPRINT_BLOCKED = Counter(
    name="bkmonitor_issue_fingerprint_blocked",
    documentation="Issue 聚合按指纹路径中跳过创建的次数（按原因分类）",
    # reason 取值：
    #   - missing_dim：告警 dimensions 缺失 issue 配置中的某个 aggregate_dimension，无法生成指纹
    #   - high_cardinality：单策略活跃 Issue 数已达 ISSUE_MAX_ACTIVE_PER_STRATEGY 阈值
    #     （warn-only，告警不被丢弃；本 metric 仅用于运维监控高基数策略）
    # label 用 bk_biz_id（业务粒度）而非 strategy_id（策略粒度），避免高基数策略推爆 metric series
    labelnames=("bk_biz_id", "reason"),
)

ISSUE_CREATE_ACTIVITY_LOST = Counter(
    name="bkmonitor_issue_create_activity_lost",
    documentation="Issue CREATE 活动日志写入永久失败计数（retry 后仍失败）。"
    "活动日志缺失不影响主功能但影响审计完整性，运维可据此发现 ES 持续异常",
    labelnames=("bk_biz_id",),
)

ISSUE_LEGACY_FALLBACK_HIT = Counter(
    name="bkmonitor_issue_legacy_fallback_hit",
    documentation="部署窗口期 read-only legacy fallback 命中次数。"
    "fingerprint 改造部署期内,worker 可能先于 web migrate 完成而看到 fingerprint=null 的活跃 Issue,"
    "alert 被关联到 legacy Issue（不写 fingerprint）。migrate 完成后该 Issue 被 RESOLVE,"
    "alert.issue_id 永久指向 RESOLVED Issue（best-effort,不会重新关联到新 fingerprint Issue)。"
    "正常上线后此 metric 应在分钟级回零;持续非零说明 migrate 未成功执行",
    labelnames=("bk_biz_id",),
)

ISSUE_LLM_TITLE_TOTAL = Counter(
    name="bkmonitor_issue_llm_title_total",
    documentation="Issue LLM 标题生成结果计数",
    # result 取值：
    #   - ok / shadow_ok：生成并写入 / shadow 模式生成未写入
    #   - empty_log：关联日志为空（非日志类告警或取数失败），不适用
    #   - ratelimited：业务级限流丢弃
    #   - timeout：soft_time_limit 触发（取日志或调 LLM 阶段）
    #   - llm_error：LLM 调用 / Issue 读写失败
    #   - invalid_output：输出校验不过（多行/禁项/空）
    #   - name_changed：CAS 失败（用户已改名），放弃写入
    #   - alert_not_found：Alert 查询未找到；自动路径在 1s/3s 重试耗尽后计入，显式补偿路径直接计入
    #   - alert_error：其他 Alert 查询错误
    #   - retry_schedule_error：Alert 暂不可见后的定向重试派发失败
    #   - skipped_merged_member：活跃合并成员，跳过（自动与运维显式补偿路径均可能产生）
    #   仅运维显式补偿路径（regenerate_issue_llm_title）产生的额外取值：
    #   - not_found：Issue 不存在或业务归属不匹配
    #   - skipped_user_renamed：最近一次真实用户改名或标题来源无法确认，跳过
    #   - skipped_inactive：非活跃 Issue，跳过
    #   - eligibility_error：资格检查依赖查询失败，失败关闭
    #   - no_alert：Issue 无关联告警，无重跑素材
    # examples_source 取值 strategy|biz|static：自动 few-shot 是否生效及其层级；
    # auto 桶（strategy/biz）违例率劣化是 few-shot 漂移信号，回退 = 停周期任务等缓存过期
    labelnames=("bk_biz_id", "result", "examples_source"),
)

ISSUE_LLM_TITLE_ALERT_LOOKUP_TOTAL = Counter(
    name="bkmonitor_issue_llm_title_alert_lookup_total",
    documentation=(
        "Issue LLM 标题任务查询关联 Alert 的结果计数。result="
        "first_attempt_success|retry_scheduled|retry_recovered|retry_exhausted|error|retry_schedule_error"
    ),
    labelnames=("bk_biz_id", "result"),
)

ISSUE_LLM_TITLE_STEP_SECONDS = Histogram(
    name="bkmonitor_issue_llm_title_step_seconds",
    documentation="Issue LLM 标题生成分步耗时。step=fetch_log（关联日志取数，长尾在日志平台查询侧）| llm_call",
    labelnames=("step",),
    buckets=(0.1, 0.5, 1, 2, 5, 10, 20, 30, 60, INF),
)

# composite
COMPOSITE_PROCESS_TIME = Histogram(
    name="bkmonitor_composite_process_time",
    documentation="composite 模块处理耗时",
    labelnames=("strategy_id",),
)

COMPOSITE_PROCESS_COUNT = Counter(
    name="bkmonitor_composite_process_count",
    documentation="composite 模块处理次数",
    labelnames=("strategy_id", "status", "exception"),
)

COMPOSITE_PUSH_ACTION_COUNT = Counter(
    name="bkmonitor_composite_push_action_count",
    documentation="composite 模块动作推送条数",
    labelnames=("strategy_id", "signal", "is_qos", "status"),
)

COMPOSITE_PUSH_EVENT_COUNT = Counter(
    name="bkmonitor_composite_push_event_count",
    documentation="composite 模块事件推送条数",
    labelnames=("strategy_id", "signal"),
)

# converge
CONVERGE_PROCESS_TIME = Histogram(
    name="bkmonitor_converge_process_time",
    documentation="converge 模块处理耗时",
    labelnames=(
        "bk_biz_id",
        "strategy_id",
        "instance_type",
    ),
)

CONVERGE_PROCESS_COUNT = Counter(
    name="bkmonitor_converge_process_count",
    documentation="converge 模块处理次数",
    labelnames=("bk_biz_id", "strategy_id", "instance_type", "status", "exception"),
)

CONVERGE_PUSH_CONVERGE_COUNT = Counter(
    name="bkmonitor_converge_push_converge_count",
    documentation="converge 模块收敛记录推送条数",
    labelnames=("bk_biz_id", "instance_type"),
)

CONVERGE_PUSH_ACTION_COUNT = Counter(
    name="bkmonitor_converge_push_action_count",
    documentation="converge 模块动作记录推送条数",
    labelnames=("bk_biz_id", "plugin_type", "strategy_id", "signal"),
)

# assign
ALERT_ASSIGN_PROCESS_TIME = Histogram(
    name="bkmonitor_alert_assign_process_time",
    documentation="分派处理耗时",
    labelnames=("bk_biz_id", "assign_type", "alert_source", "notice_type"),
)

ALERT_ASSIGN_PROCESS_COUNT = Counter(
    name="bkmonitor_alert_assign_process_count",
    documentation="分派处理数量",
    labelnames=("bk_biz_id", "rule_group_id", "assign_type", "alert_source", "notice_type", "status"),
)

# action
ACTION_CREATE_PROCESS_TIME = Histogram(
    name="bkmonitor_action_create_process_time",
    documentation="action 模块动作创建耗时",
    labelnames=("strategy_id", "signal", "run_type", "notice_type"),
)

ACTION_CREATE_PROCESS_COUNT = Counter(
    name="bkmonitor_action_create_process_count",
    documentation="action 模块动作创建次数",
    labelnames=("strategy_id", "signal", "run_type", "status", "exception", "notice_type"),
)

ACTION_CREATE_PUSH_COUNT = Counter(
    name="bkmonitor_action_create_push_count",
    documentation="action 模块数据推送条数",
    labelnames=("strategy_id", "signal", "run_type", "notice_type"),
)

ACTION_EXECUTE_TIME = Histogram(
    name="bkmonitor_action_execute_time",
    documentation="action 模块动作执行耗时",
    labelnames=("bk_biz_id", "plugin_type", "strategy_id", "signal"),
)

ACTION_EXECUTE_COUNT = Counter(
    name="bkmonitor_action_execute_count",
    documentation="action 模块动作执行次数",
    labelnames=("bk_biz_id", "plugin_type", "strategy_id", "signal", "status", "exception"),
)

ACTION_EXECUTE_STATUS_COUNT = Counter(
    name="bkmonitor_action_execute_status_count",
    documentation="action 执行结果",
    labelnames=("bk_biz_id", "plugin_type", "strategy_id", "signal", "status", "failure_type"),
)

ACTION_EXECUTE_LATENCY = Histogram(
    name="bkmonitor_action_execute_latency",
    documentation="动作从 alert 到 action 模块的整体执行延迟",
    labelnames=("bk_biz_id", "plugin_type", "strategy_id", "signal"),
    buckets=(1, 2, 3, 5, 10, 15, 20, 30, 60, 180, 300, INF),
)

ACTION_NOTICE_API_CALL_COUNT = Counter(
    name="bkmonitor_action_notice_api_call_count",
    documentation="通知类 API 调用次数",
    labelnames=("notice_way", "status"),
)

# cache
ALARM_CACHE_TASK_TIME = Histogram(
    name="bkmonitor_alarm_cache_task_time",
    documentation="数据缓存任务执行耗时",
    labelnames=("bk_biz_id", "type", "exception"),
    buckets=(1, 3, 5, 10, 30, 60, 300, INF),
)

ALARM_CACHE_STRATEGY_PUBLICATION_FALLBACK_COUNT = Counter(
    name="bkmonitor_alarm_cache_strategy_publication_fallback_total",
    documentation="策略缓存因 Redis 跑不了发布脚本（不认 EVAL、CROSSSLOT、无权限等）退回旧写法的次数，此时不写离场标记",
    labelnames=("step",),
)

ALARM_CACHE_STRATEGY_SCRIPTS_SUPPORT_CHANGE_COUNT = Counter(
    name="bkmonitor_alarm_cache_strategy_scripts_support_change_total",
    documentation="策略缓存判定 Redis 能否跑发布脚本的结果变化次数：unsupported 转入退路，supported 从退路恢复",
    labelnames=("state", "reason"),
)

ALARM_CACHE_STRATEGY_REFRESH_TIME_WITHHELD_COUNT = Counter(
    name="bkmonitor_alarm_cache_strategy_refresh_time_withheld_total",
    documentation="增量刷新已完成，但近期有离场标记、应列回或本轮期间被启用的策略不在发布列表里，因而不写刷新完成时刻的轮数，读方对这些策略继续按宽限",
    labelnames=("reason",),
)

# mail report
MAIL_REPORT_SEND_LATENCY = Histogram(
    name="bkmonitor_mail_report_send_latency",
    documentation="邮件订阅报表发送延迟",
    labelnames=("item_id",),
    buckets=(10, 30, 60, 120, 180, 240, 300, 450, 600, 900, 1800, INF),
)

MAIL_REPORT_SEND_COUNT = Counter(
    name="bkmonitor_mail_report_send_count",
    documentation="邮件订阅报表发送数量",
    labelnames=("item_id", "status", "exception"),
)

CELERY_TASK_EXECUTE_TIME = Histogram(
    name="bkmonitor_celery_task_execute_time",
    documentation="celery 任务执行耗时",
    labelnames=("task_name", "queue", "exception"),
    buckets=(0.1, 0.5, 1, 3, 5, 10, 30, 60, 300, 1800, INF),
)


ALARM_CONTEXT_GET_FIELD_TIME = Histogram(
    name="bkmonitor_alarm_context_get_field_time",
    documentation="处理套餐上下文字段获取耗时",
    labelnames=("field", "exception"),
)

# redis 指标
ACTIVE_DEFRAG_RUNNING = Gauge(
    name="redis_active_defrag_running",
    documentation="Automatic memory defragmentation current aggressiveness (% cpu)",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

AOF_CURRENT_REWRITE_DURATION_SEC = Gauge(
    name="redis_aof_current_rewrite_duration_sec",
    documentation="Duration of the on-going AOF rewrite operation if any",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

AOF_ENABLED = Gauge(
    name="redis_aof_enabled",
    documentation="是否开启aof，默认没开启",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

AOF_LAST_BGREWRITE_STATUS = Gauge(
    name="redis_aof_last_bgrewrite_status",
    documentation="Status of the last AOF rewrite operation",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

AOF_LAST_COW_SIZE_BYTES = Gauge(
    name="redis_aof_last_cow_size_bytes",
    documentation="The size in bytes of copy-on-write memory during the last AOF rewrite operation",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

AOF_LAST_REWRITE_DURATION_SEC = Gauge(
    name="redis_aof_last_rewrite_duration_sec",
    documentation="Duration of the last AOF rewrite operation in seconds",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

AOF_LAST_WRITE_STATUS = Gauge(
    name="redis_aof_last_write_status",
    documentation="Status of the last write operation to the AOF",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

AOF_REWRITE_IN_PROGRESS = Gauge(
    name="redis_aof_rewrite_in_progress",
    documentation="Flag indicating a AOF rewrite operation is on-going",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

AOF_REWRITE_SCHEDULED = Gauge(
    name="redis_aof_rewrite_scheduled",
    documentation="Flag indicating an AOF rewrite operation will be scheduled once the on-going RDB save is complete",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CLUSTER_ENABLED = Gauge(
    name="redis_cluster_enabled",
    documentation="Indicate Redis cluster is enabled",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

COMMANDS_DURATION_SECONDS_TOTAL = Gauge(
    name="redis_commands_duration_seconds_total",
    documentation="How many seconds spend on processing Redis commands",
    labelnames=("node", "role", "cmd", "host", "port", "cluster_name"),
)

COMMANDS_PROCESSED_TOTAL = Gauge(
    name="redis_commands_processed_total",
    documentation="How many commands processed by Redis",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

COMMANDS_TOTAL = Gauge(
    name="redis_commands_total",
    documentation="Total number of calls per command",
    labelnames=("node", "role", "cmd", "host", "port", "cluster_name"),
)

CONFIG_MAXCLIENTS = Gauge(
    name="redis_config_maxclients",
    documentation="Maximum client number for Redis",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CONFIG_MAXMEMORY = Gauge(
    name="redis_config_maxmemory",
    documentation="The value of the maxmemory configuration directive",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

# 聚合类型的紧凑编码阈值：成员数越过该阈值后 zset/hash 由 listpack 转为 skiplist/hashtable，
# 单成员内存开销显著上升且转换不可逆。估算检测态内存成本时必须知道实际阈值，不能假定默认值。
CONFIG_ZSET_MAX_LISTPACK_ENTRIES = Gauge(
    name="redis_config_zset_max_listpack_entries",
    documentation="The value of the zset-max-listpack-entries configuration directive (-1 if unavailable)",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CONFIG_HASH_MAX_LISTPACK_ENTRIES = Gauge(
    name="redis_config_hash_max_listpack_entries",
    documentation="The value of the hash-max-listpack-entries configuration directive (-1 if unavailable)",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CONNECTIONS_RECEIVED_TOTAL = Gauge(
    name="redis_connections_received_total",
    documentation="Total number of connections accepted by the server",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CPU_SYS_CHILDREN_SECONDS_TOTAL = Gauge(
    name="redis_cpu_sys_children_seconds_total",
    documentation="System CPU consumed by the background processes",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CPU_SYS_SECONDS_TOTAL = Gauge(
    name="redis_cpu_sys_seconds_total",
    documentation="System CPU consumed by the Redis server, which is the sum of system CPU consumed "
    "by all threads of the server process (main thread and background threads)",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CPU_USER_CHILDREN_SECONDS_TOTAL = Gauge(
    name="redis_cpu_user_children_seconds_total",
    documentation="User CPU consumed by the background processes",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CPU_USER_SECONDS_TOTAL = Gauge(
    name="redis_cpu_user_seconds_total",
    documentation="User CPU consumed by the Redis server, which is the sum of user CPU consumed "
    "by all threads of the server process (main thread and background threads)",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

DB_AVG_TTL_SECONDS = Gauge(
    name="redis_db_avg_ttl_seconds",
    documentation="Avg TTL in seconds",
    labelnames=("node", "role", "db", "host", "port", "cluster_name"),
)

DEFRAG_HITS = Gauge(
    name="redis_defrag_hits",
    documentation="Number of value reallocations performed by active the defragmentation process",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

DEFRAG_KEY_HITS = Gauge(
    name="redis_defrag_key_hits",
    documentation="Number of keys that were actively defragmented",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

DEFRAG_KEY_MISSES = Gauge(
    name="redis_defrag_key_misses",
    documentation="Number of keys that were skipped by the active defragmentation process",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

DEFRAG_MISSES = Gauge(
    name="redis_defrag_misses",
    documentation="Number of aborted value reallocations started by the active defragmentation process",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

EVICTED_KEYS_TOTAL = Gauge(
    name="redis_evicted_keys_total",
    documentation="Number of evicted keys due to maxmemory limit in Redis",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

EXPIRED_KEYS_TOTAL = Gauge(
    name="redis_expired_keys_total",
    documentation="number of keys that has expired",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

EXPIRED_STALE_PERCENTAGE = Gauge(
    name="redis_expired_stale_percentage",
    documentation="The percentage of keys probably expired",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

EXPIRED_TIME_CAP_REACHED_TOTAL = Gauge(
    name="redis_expired_time_cap_reached_total",
    documentation="The count of times that active expiry cycles have stopped early",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

EXPORTER_BUILD_INFO = Gauge(
    name="redis_exporter_build_info",
    documentation="redis exporter build_info",
    labelnames=("node", "role", "commit_sha", "version", "build_date", "host", "port", "cluster_name"),
)

EXPORTER_LAST_SCRAPE_CONNECT_TIME_SECONDS = Gauge(
    name="redis_exporter_last_scrape_connect_time_seconds",
    documentation="The duration(in seconds) to connect when scrape",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

EXPORTER_LAST_SCRAPE_DURATION_SECONDS = Gauge(
    name="redis_exporter_last_scrape_duration_seconds",
    documentation="The last scrape duration",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

EXPORTER_LAST_SCRAPE_ERROR = Gauge(
    name="redis_exporter_last_scrape_error",
    documentation="The last scrape error status",
    labelnames=("node", "err", "host", "port", "cluster_name"),
)

EXPORTER_SCRAPE_DURATION_SECONDS_SUM = Gauge(
    name="redis_exporter_scrape_duration_seconds_sum",
    documentation="Durations of scrapes by the exporter",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

EXPORTER_SCRAPE_DURATION_SECONDS_COUNT = Gauge(
    name="redis_exporter_scrape_duration_seconds_count",
    documentation="Durations of scrapes by the exporter",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

REDIS_STRATEGY_COST_SNAPSHOT_EXECUTE_COUNT = Counter(
    name="redis_strategy_cost_snapshot_execute_count",
    documentation="Redis strategy cost snapshot execution count",
    labelnames=("cluster_name", "node_id", "status"),
)

REDIS_STRATEGY_COST_SNAPSHOT_DURATION_SECONDS = Histogram(
    name="redis_strategy_cost_snapshot_duration_seconds",
    documentation="Redis strategy cost snapshot execution duration in seconds",
    labelnames=("cluster_name", "node_id", "status"),
    buckets=(0.1, 0.5, 1, 2, 5, 10, 15, 20, 30, 60, INF),
)

EXPORTER_SCRAPES_TOTAL = Gauge(
    name="redis_exporter_scrapes_total",
    documentation="Current total redis scrapes",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

INSTANCE_INFO = Gauge(
    name="redis_instance_info",
    documentation="Information about the Redis instance",
    labelnames=(
        "node_type",
        "mastername",
        "role",
        "os",
        "redis_version",
        "redis_build_id",
        "maxmemory_policy",
        "run_id",
        "tcp_port",
        "redis_mode",
        "process_id",
        "host",
        "port",
        "cluster_name",
    ),
)

KEYSPACE_HITS_TOTAL = Gauge(
    name="redis_keyspace_hits_total",
    documentation="Number of successful lookup of keys in Redis",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

KEYSPACE_MISSES_TOTAL = Gauge(
    name="redis_keyspace_misses_total",
    documentation="Number of failed lookup of keys in Redis",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

LAST_KEY_GROUPS_SCRAPE_DURATION_MILLISECONDS = Gauge(
    name="redis_last_key_groups_scrape_duration_milliseconds",
    documentation="Duration of the last key group metrics scrape in milliseconds",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

LAST_SLOW_EXECUTION_DURATION_SECONDS = Gauge(
    name="redis_last_slow_execution_duration_seconds",
    documentation="The amount of time needed for last slow execution, in seconds",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

LATEST_FORK_SECONDS = Gauge(
    name="redis_latest_fork_seconds",
    documentation="The amount of time needed for last fork, in seconds",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

LAZYFREE_PENDING_OBJECTS = Gauge(
    name="redis_lazyfree_pending_objects",
    documentation="The number of objects waiting to be freed (as a result of calling UNLINK, "
    "or FLUSHDB and FLUSHALL with the ASYNC option)",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

LOADING_DUMP_FILE = Gauge(
    name="redis_loading_dump_file",
    documentation="loading dump file",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

MEMORY_MAX_BYTES = Gauge(
    name="redis_memory_max_bytes",
    documentation="The value of the Redis maxmemory configuration directive",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

MEMORY_USED_BYTES = Gauge(
    name="redis_memory_used_bytes",
    documentation="Total number of bytes allocated by Redis using its allocator",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

MEMORY_USED_DATASET_BYTES = Gauge(
    name="redis_memory_used_dataset_bytes",
    documentation="The size in bytes of the dataset (used_memory_overhead subtracted from used_memory)",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

MEMORY_USED_LUA_BYTES = Gauge(
    name="redis_memory_used_lua_bytes",
    documentation="Number of bytes used by the Lua engine",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

MEMORY_USED_OVERHEAD_BYTES = Gauge(
    name="redis_memory_used_overhead_bytes",
    documentation="The sum in bytes of all overheads that the server allocated "
    "for managing its internal data structures",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

MEMORY_USED_PEAK_BYTES = Gauge(
    name="redis_memory_used_peak_bytes",
    documentation="Peak memory consumed by Redis (in bytes)",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

MEMORY_USED_RSS_BYTES = Gauge(
    name="redis_memory_used_rss_bytes",
    documentation="Number of bytes that Redis allocated as seen by the operating system (a.k.a resident set size). "
    "This is the number reported by tools such as top(1) and ps(1)",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

MEMORY_USED_STARTUP_BYTES = Gauge(
    name="redis_memory_used_startup_bytes",
    documentation="Initial amount of memory consumed by Redis at startup in bytes",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

MIGRATE_CACHED_SOCKETS_TOTAL = Counter(
    name="redis_migrate_cached_sockets_total",
    documentation="The number of sockets open for MIGRATE purposes",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

NET_INPUT_BYTES_TOTAL = Gauge(
    name="redis_net_input_bytes_total",
    documentation="Total input bytes",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

NET_OUTPUT_BYTES_TOTAL = Gauge(
    name="redis_net_output_bytes_total",
    documentation="Total output bytes",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

PROCESS_ID = Gauge(
    name="redis_process_id",
    documentation="Process ID",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

RDB_BGSAVE_IN_PROGRESS = Gauge(
    name="redis_rdb_bgsave_in_progress",
    documentation="Flag indicating a RDB save is on-going",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

RDB_CURRENT_BGSAVE_DURATION_SEC = Gauge(
    name="redis_rdb_current_bgsave_duration_sec",
    documentation="Duration of the on-going RDB save operation if any",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

RDB_LAST_BGSAVE_DURATION_SEC = Gauge(
    name="redis_rdb_last_bgsave_duration_sec",
    documentation="Duration of the last RDB save operation in seconds",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

RDB_LAST_BGSAVE_STATUS = Gauge(
    name="redis_rdb_last_bgsave_status",
    documentation="Status of the last RDB save operation",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

RDB_LAST_COW_SIZE_BYTES = Gauge(
    name="redis_rdb_last_cow_size_bytes",
    documentation="The size in bytes of copy-on-write memory during the last RDB save operation",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

RDB_LAST_SAVE_TIMESTAMP_SECONDS = Gauge(
    name="redis_rdb_last_save_timestamp_seconds",
    documentation="Epoch-based timestamp of last successful RDB save",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

REJECTED_CONNECTIONS_TOTAL = Gauge(
    name="redis_rejected_connections_total",
    documentation="Number of connections rejected by Redis",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

REPL_BACKLOG_FIRST_BYTE_OFFSET = Gauge(
    name="redis_repl_backlog_first_byte_offset",
    documentation="The master offset of the replication backlog buffer",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

REPL_BACKLOG_HISTORY_BYTES = Gauge(
    name="redis_repl_backlog_history_bytes",
    documentation="Size in bytes of the data in the replication backlog buffer",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

REPL_BACKLOG_IS_ACTIVE = Gauge(
    name="redis_repl_backlog_is_active",
    documentation="Flag indicating replication backlog is active",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

REPLICA_PARTIAL_RESYNC_ACCEPTED = Gauge(
    name="redis_replica_partial_resync_accepted",
    documentation="The number of accepted partial resync requests",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

REPLICA_PARTIAL_RESYNC_DENIED = Gauge(
    name="redis_replica_partial_resync_denied",
    documentation="The number of denied partial resync requests",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

REPLICA_RESYNCS_FULL = Gauge(
    name="redis_replica_resyncs_full",
    documentation="The number of full resyncs with replicas",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

REPLICATION_BACKLOG_BYTES = Gauge(
    name="redis_replication_backlog_bytes",
    documentation="Memory used by replication backlog",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

SECOND_REPL_OFFSET = Gauge(
    name="redis_second_repl_offset",
    documentation="The offset up to which replication IDs are accepted",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

SLAVE_EXPIRES_TRACKED_KEYS = Gauge(
    name="redis_slave_expires_tracked_keys",
    documentation="The number of keys tracked for expiry purposes (applicable only to writable replicas)",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

SLOWLOG_LAST_ID = Gauge(
    name="redis_slowlog_last_id",
    documentation="Last id of slowlog",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

SLOWLOG_LENGTH = Gauge(
    name="redis_slowlog_length",
    documentation="Number of of entries in the Redis slow log",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

START_TIME_SECONDS = Gauge(
    name="redis_start_time_seconds",
    documentation="Start time of the Redis instance since unix epoch in seconds",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

TARGET_SCRAPE_REQUEST_ERRORS_TOTAL = Gauge(
    name="redis_target_scrape_request_errors_total",
    documentation="Errors in requests to the exporter",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

UP = Gauge(
    name="redis_up",
    documentation="Information about the Redis instance",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CONNECTED_CLIENTS = Gauge(
    name="Redis_connected_clients",
    documentation="Number of client connections (excluding connections from slaves)",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CLIENT_LONGEST_OUTPUT_LIST = Gauge(
    name="redis_client_longest_output_list",
    documentation="当前客户端连接最大输出列表",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CLIENT_BIGGEST_INPUT_BUF = Gauge(
    name="redis_client_biggest_input_buf",
    documentation="客户端最大输入缓存",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

BLOCKED_CLIENTS = Gauge(
    name="redis_blocked_clients",
    documentation="被阻塞的客户端数",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

MEM_FRAGMENTATION_RATIO = Gauge(
    name="redis_mem_fragmentation_ratio",
    documentation="内存碎片率",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

AOF_BUFFER_LENGTH = Gauge(
    name="redis_aof_buffer_length",
    documentation="aof缓冲区的大小",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

AOF_REWRITE_BUFFER_LENGTH = Gauge(
    name="redis_aof_rewrite_buffer_length",
    documentation="rewrite缓冲区大小",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

AOF_CURRENT_SIZE = Gauge(
    name="redis_aof_current_size",
    documentation="aof当前文件大小",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

RDB_CHANGES_SINCE_LAST_SAVE = Gauge(
    name="redis_rdb_changes_since_last_save",
    documentation="最近生成rdb文件后写入命令的个数",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

PUBSUB_CHANNELS = Gauge(
    name="redis_pubsub_channels",
    documentation="当前发布/订阅频道量",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

PUBSUB_PATTERNS = Gauge(
    name="redis_pubsub_patterns",
    documentation="当前发布/订阅模式数",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CONNECTED_SLAVES = Gauge(
    name="redis_connected_slaves",
    documentation="已连接slave实例数",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CONNECTED_SLAVE_OFFSET_BYTES = Gauge(
    name="redis_connected_slave_offset_bytes",
    documentation="slave的偏移量",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

CONNECTED_SLAVE_LAG_SECONDS = Gauge(
    name="redis_connected_slave_lag_seconds",
    documentation="从机的延迟时长",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

MASTER_REPL_OFFSET = Gauge(
    name="redis_master_repl_offset",
    documentation="master的偏移量",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

MASTER_LAST_IO_SECONDS_AGO = Gauge(
    name="redis_master_last_io_seconds_ago",
    documentation="master延迟复制时长差值",
    labelnames=("node", "role", "host", "port", "cluster_name"),
)

DB_KEYS = Gauge(
    name="redis_db_keys",
    documentation="key总数",
    labelnames=("node", "role", "db", "host", "port", "cluster_name"),
)

DB_KEYS_EXPIRING = Gauge(
    name="redis_db_keys_expiring",
    documentation="设置了ttl的 key 数量",
    labelnames=("node", "role", "db", "host", "port", "cluster_name"),
)

API_FAILED_REQUESTS_TOTAL = Counter(
    name="bkmonitor_api_failed_requests_total",
    documentation="API调用失败计数",
    labelnames=("action", "module", "code", "role", "exception", "user_name"),
)

AIOPS_ACCESS_TASK_COUNT = Gauge(
    name="bkmonitor_aiops_access_task_count",
    documentation="智能监控接入任务执行",
    labelnames=(
        "bk_biz_id",
        "strategy_id",
        "algorithm",
        "data_source_label",
        "data_type_label",
        "metric_id",
        "task_id",
        "result",
        "retries",
        "exception",
        "exc_type",
    ),
)

AIOPS_STRATEGY_CHECK = Gauge(
    name="bkmonitor_aiops_strategy_check",
    documentation="智能监控策略巡检",
    labelnames=(
        "bk_biz_id",
        "strategy_id",
        "algorithm",
        "data_source_label",
        "data_type_label",
        "metric_id",
        "flow_id",
        "status",
        "exception",
        "exc_type",
    ),
)

AIOPS_STRATEGY_ERROR_COUNT = Counter(
    name="bkmonitor_aiops_strategy_error_count",
    documentation="智能监控策略错误统计数",
    labelnames=("exc_type",),
)

METADATA_DATA_LINK_STATUS_INFO = Gauge(
    name="bkmonitor_metadata_data_link_info",
    documentation="监控元数据数据链路状态统计",
    labelnames=("data_link_name", "biz_id", "kind"),
)

METADATA_CRON_TASK_COST_SECONDS = Histogram(
    name="bkmonitor_metadata_cron_task_cost_seconds",
    documentation="监控元数据定时任务耗时统计",
    labelnames=("task_name", "process_target"),
    buckets=(0, 1, 5, 10, 30, 60, 120, 180, 240, 300, 600, 900, 1800, 3000, 6000, INF),
)

METADATA_CRON_TASK_STATUS_TOTAL = Counter(
    name="bkmonitor_metadata_cron_task_status_total",
    documentation="监控元数据定时任务状态统计",
    labelnames=("task_name", "status", "process_target"),
)

METADATA_DATA_LINK_ACCESS_TOTAL = Counter(
    name="bkmonitor_metadata_data_link_access_total",
    documentation="监控元数据数据链路接入统计",
    labelnames=("version", "biz_id", "strategy", "status"),
)

METADATA_DATA_LINK_REFRESH_TOTAL = Counter(
    name="bkmonitor_metadata_data_link_refresh_total",
    documentation="监控元数据数据链路组件刷新结果统计",
    labelnames=("operation",),
)

API_REQUESTS_TOTAL = Counter(
    name="bkmonitor_api_requests_total",
    documentation="三方APi调用统计",
    labelnames=("action", "module", "code", "role"),
)

AI_AGENTS_REQUESTS_TOTAL = Counter(
    name="ai_agents_requests_total",
    documentation="AI小鲸服务调用统计",
    labelnames=("agent_code", "resource_name", "status", "username", "command"),
)

MCP_REQUESTS_TOTAL = Counter(
    name="bkmonitor_mcp_requests_total",
    documentation="MCP工具调用统计",
    labelnames=("tool_name", "bk_biz_id", "username", "status", "permission_action", "mcp_server_name"),
)

MCP_RESOURCE_REQUESTS_TOTAL = Counter(
    name="bkmonitor_mcp_resource_requests_total",
    documentation="MCP Resource调用统计",
    labelnames=("resource_name", "tool_name", "bk_biz_id", "username", "status", "exception_type", "has_data"),
)

MCP_RESOURCE_REQUESTS_COST_SECONDS = Histogram(
    name="bkmonitor_mcp_resource_requests_cost_seconds",
    documentation="MCP Resource调用耗时统计",
    labelnames=("resource_name", "tool_name", "bk_biz_id", "username", "status"),
    buckets=(0.1, 0.5, 1, 3, 5, 10, 30, 60, 300, INF),
)

AI_AGENTS_REQUESTS_COST_SECONDS = Gauge(
    name="ai_agents_requests_cost_seconds",
    documentation="AI小鲸服务调用耗时统计",
    labelnames=("agent_code", "resource_name", "status", "username", "command"),
)

LOG_INDEX_ROTATE_TOTAL = Counter(
    name="bkmonitor_log_index_rotate_total",
    documentation="日志索引轮转状态",
    labelnames=("table_id", "storage_cluster_id", "status"),
)

LOG_INDEX_ROTATE_REASON_TOTAL = Counter(
    name="bkmonitor_log_index_rotate_reason_total",
    documentation="日志索引轮转原因",
    labelnames=("table_id", "storage_cluster_id", "reason"),
)

APM_ACTIVE_PROFILING_ES_FALLBACK_TOTAL = Counter(
    name="bkmonitor_apm_active_profiling_es_fallback_total",
    documentation="主动 Profiling 查询回退 Event ES 的次数：switch 为整个查询改查 ES（reason=lagging 预计算落后，"
    "reason=no_rows MySQL 没有匹配行而 ES 有），reconcile 为按 Event 补上预计算没按时写入的主机行（reason=overdue）",
    labelnames=("bk_biz_id", "method", "action", "reason"),
)

TOTAL_TAG = "__total__"

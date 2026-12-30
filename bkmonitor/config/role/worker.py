"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
import os
import sys

from jinja2 import DebugUndefined

from config import kms
from config.tools.consul import get_consul_settings
from config.tools.rabbitmq import get_rabbitmq_management_host, get_rabbitmq_settings
from config.tools.redis import get_cache_redis_settings, get_redis_settings

from ..tools.environment import (
    DJANGO_CONF_MODULE,
    ENVIRONMENT,
    IS_CONTAINER_MODE,
    NEW_ENV,
)

# 按照环境变量中的配置，加载对应的配置文件
try:
    _module = __import__(f"config.{NEW_ENV}", globals(), locals(), ["*"])
except ImportError as e:
    logging.exception(e)
    raise ImportError(f"Could not import config '{DJANGO_CONF_MODULE}' (Is it on sys.path?): {e}")

for _setting in dir(_module):
    if _setting == _setting.upper():
        locals()[_setting] = getattr(_module, _setting)

ROOT_URLCONF = "alarm_backends.urls"

# SUPERVISOR 配置
SUPERVISOR_PORT = 9001
SUPERVISOR_SERVER = "unix:///var/run/bkmonitorv3/monitor-supervisor.sock"
SUPERVISOR_USERNAME = ""
SUPERVISOR_PASSWORD = ""

INSTALLED_APPS += (  # noqa: F405,F821
    "django_celery_beat",
    "django_celery_results",
    "django_elasticsearch_dsl",
    "django_jinja",
    "bkmonitor",
    "bkm_space",
    "calendars",
    "metadata",
    "alarm_backends",
    "apm",
    "apm_ebpf",
    "rum",
    "rum_web",
    "core.drf_resource",
    "ai_whale",
)

# 系统名称
BACKEND_NAME = "BK Monitor Backend"

# access最大向前拉取事件, second
MIN_DATA_ACCESS_CHECKPOINT = 30 * 60
# access 每次往前多拉取1个周期的数据
NUM_OF_COUNT_FREQ_ACCESS = 1
# access.data 模块数据处理最大时间点数量，默认 10 个时间点
# 用于限制故障恢复后一次性处理过量数据，防止给下游模块造成压力
# 仅对 TIME_SERIES 类型数据生效
# 注意：限制的是时间点数量，同一时间点的所有序列数据会被完整处理
ACCESS_DATA_MAX_TIME_POINTS = 10

# access-detect 合并处理开关
# 当策略的所有检测算法均为静态阈值时，在 access 模块直接执行检测
# 跳过 Redis 队列传递和 detect 异步任务调度，减少延迟和资源消耗
ACCESS_DETECT_MERGE_ENABLED = True

# 流控配置
QOS_DROP_ALARM_THREADHOLD = 3

TEMPLATES = [
    {
        "NAME": "jinja2",
        "BACKEND": "django_jinja.backend.Jinja2",
        "DIRS": ["templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "match_extension": ".jinja",
            "context_processors": [
                "django.template.context_processors.i18n",
                "django.contrib.messages.context_processors.messages",
            ],
            "undefined": DebugUndefined,
        },
    },
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.i18n",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# 是否启用通知出图
GRAPH_RENDER_SERVICE_ENABLED = True

# 告警检测范围动态关联开关
DETECT_RANGE_DYNAMIC_ASSOCIATE = True

# 告警开关
ENABLE_PING_ALARM = True
ENABLE_AGENT_ALARM = True
ENABLE_DIRECT_AREA_PING_COLLECT = True  # 是否开启直连区域的PING采集

HEALTHZ_ALARM_CONFIG = {}

# CRONTAB
DEFAULT_CRONTAB = [
    # eg:
    # (module_name, every, run_type) like: ("fta.poll_alarm.main start", "* * * * *", "global")
    # Notice Notice Notice:
    # Use UTC's time zone to set your crontab instead of the local time zone
    # run_type: global/cluster
    # model cache
    # 策略全量更新频率降低
    ("alarm_backends.core.cache.strategy", "*/6 * * * *", "global"),
    # 策略增量更新
    ("alarm_backends.core.cache.strategy.smart_refresh", "* * * * *", "global"),
    ("alarm_backends.core.cache.models.collect_config", "* * * * *", "global"),
    ("alarm_backends.core.cache.models.custom_ts_group", "*/10 * * * *", "global"),
    ("alarm_backends.core.cache.models.uptimecheck", "* * * * *", "global"),
    ("alarm_backends.core.cache.action_config.refresh_total", "*/60 * * * *", "global"),
    ("alarm_backends.core.cache.assign", "* * * * *", "global"),
    # alarm_backends.core.cache.issue (StrategyIssueConfigCache) 已废弃，issue_config 合并进策略缓存
    ("alarm_backends.core.cache.calendar", "* * * * *", "global"),
    ("alarm_backends.core.cache.subscribe", "* * * * *", "global"),
    # api cache
    ("alarm_backends.core.cache.result_table", "*/10 * * * *", "global"),
    # delay queue
    ("alarm_backends.core.cache.delay_queue", "* * * * *", "global"),
    # bcs cluster cache
    ("alarm_backends.core.cache.bcs_cluster", "*/10 * * * *", "global"),
    # clean detect result cache
    ("alarm_backends.core.detect_result.opportunity.trim_scheduled_strategy", "17,47 * * * *", "global"),
    ("alarm_backends.core.detect_result.tasks.clean_expired_detect_result", "0 */2 * * *", "global"),
    ("alarm_backends.core.detect_result.tasks.clean_md5_to_dimension_cache", "0 23 * * *", "global"),
    # clean new series(新维度值检测) seen cache: 按 max_series 收口
    ("alarm_backends.core.detect_result.tasks.clean_new_series_seen_cache", "0 */2 * * *", "global"),
    # 定期清理超时未执行任务
    ("alarm_backends.service.fta_action.tasks.check_timeout_actions", "* * * * *", "global"),
    # 定期清理mysql内半个月前的数据
    ("alarm_backends.service.fta_action.tasks.clear_mysql_action_data", "* * * * *", "global"),
    # mail_report 配置管理和告警接收人信息缓存
    ("alarm_backends.core.cache.mail_report", "*/30 * * * *", "global"),
    # apm topo discover: 每分钟触发，每次分片处理1/10应用
    ("apm.task.tasks.topo_discover_cron", "* * * * *", "global"),
    # apm datasource discover: 每分钟触发，每次分片处理1/10应用
    ("apm.task.tasks.datasource_discover_cron", "* * * * *", "global"),
    # apm 配置下发: 每分钟触发，每次分片处理1/30应用
    ("apm.task.tasks.refresh_apm_config", "* * * * *", "global"),
    # apm k8s 批量配置下发: 每5分钟触发，获取全部数据进行批量调度
    ("apm.task.tasks.refresh_apm_config_to_k8s", "*/10 * * * *", "global"),
    ("apm.task.tasks.refresh_apm_platform_config", "*/30 * * * *", "global"),
    # apm 检测预计算表字段是否有更新 1小时执行检测一次
    ("apm.task.tasks.check_pre_calculate_fields_update", "0 */1 * * *", "global"),
    # apm 检查consul配置是否有更新 1小时执行检测一次
    ("apm.task.tasks.check_apm_consul_config", "0 */1 * * *", "global"),
    # apm 主动 Profiling 事件分组 DataID 的 consul 配置对账 1小时执行一次
    ("apm.task.tasks.check_active_profiling_consul_config", "0 */1 * * *", "global"),
    # apm 主动 Profiling 过期计划停用先不调度，测试环境手动验证后再打开（每天凌晨2点半执行）
    # ("apm.task.tasks.stop_expired_active_profiling_tasks", "30 2 * * *", "global"),
    # apm Trace 数据源域索引集兜底同步 每 3 小时触发
    ("apm.task.tasks.sync_trace_scope_index_sets", "0 */3 * * *", "global"),
    # apm_ebpf 定时检查业务集群是否安装DeepFlow 每15分钟触发
    ("apm_ebpf.task.tasks.ebpf_discover_cron", "*/15 * * * *", "global"),
    # apm_ebpf 定时检查集群和业务绑定关系 每十分钟触发
    ("apm_ebpf.task.tasks.cluster_discover_cron", "*/10 * * * *", "global"),
    # apm_profile 定时发现profile服务 每十分钟触发
    ("apm.task.tasks.profile_discover_cron", "*/10 * * * *", "global"),
    # apm 定时对已安装 collector 的集群进行后置操作 每半小时触发
    ("apm.task.tasks.k8s_bk_collector_discover_cron", "*/15 * * * *", "global"),
    # apm 定时检查预计算任务是否正常执行 每15分钟触发
    ("apm.task.tasks.bmw_task_cron", "*/15 * * * *", "global"),
    # metadata 更新 bkcc 空间名称任务，因为不要求实时性，每6分钟执行一次
    ("metadata.task.sync_space.refresh_bkcc_space_name", "*/6 * * * *", "global"),
    # metadata 全量刷新 ResourceDefinition/RelationDefinition 到 Redis 兜底任务，每10分钟一次
    ("metadata.task.entity_relation.refresh_entity_definition_to_redis", "*/10 * * * *", "global"),
    # rum k8s 批量配置下发: 每5分钟触发，获取全部数据进行批量调度
    ("rum.task.tasks.refresh_rum_config_to_k8s", "*/10 * * * *", "global"),
]

if BCS_API_GATEWAY_HOST:  # noqa: F821
    DEFAULT_CRONTAB += [
        # bcs资源同步
        ("api.bcs.tasks.sync_bcs_cluster_to_db", "*/15 * * * *", "global"),
        # 下列 7 个 to_db 均按集群 apply_async 到 celery_cron；同分钟触发会把队列瞬时堆到上万条。
        # 错开约 4 分钟、每小时 2 次（间隔 30min，原 */25 约 25min），避开 :00/:15/:30/:45。
        ("api.bcs.tasks.sync_bcs_service_to_db", "2,32 * * * *", "global"),
        ("api.bcs.tasks.sync_bcs_workload_to_db", "6,36 * * * *", "global"),
        ("api.bcs.tasks.sync_bcs_pod_to_db", "10,40 * * * *", "global"),
        ("api.bcs.tasks.sync_bcs_node_to_db", "14,44 * * * *", "global"),
        ("api.bcs.tasks.sync_bcs_service_monitor_to_db", "18,48 * * * *", "global"),
        ("api.bcs.tasks.sync_bcs_pod_monitor_to_db", "22,52 * * * *", "global"),
        ("api.bcs.tasks.sync_bcs_ingress_to_db", "26,56 * * * *", "global"),
        # bcs资源数据状态同步
        ("api.bcs.tasks.sync_bcs_cluster_resource", "*/260 * * * *", "global"),
        ("api.bcs.tasks.sync_bcs_workload_resource", "*/260 * * * *", "global"),
        ("api.bcs.tasks.sync_bcs_service_resource", "*/260 * * * *", "global"),
        ("api.bcs.tasks.sync_bcs_pod_resource", "*/260 * * * *", "global"),
        ("api.bcs.tasks.sync_bcs_container_resource", "*/260 * * * *", "global"),
        ("api.bcs.tasks.sync_bcs_node_resource", "*/260 * * * *", "global"),
        # bcs集群安装operator信息，一天同步一次
        ("api.bcs.tasks.sync_bkmonitor_operator_info", "0 2 * * *", "global"),
    ]

ACTION_TASK_CRONTAB = [
    # 策略缓存更新
    ("alarm_backends.core.cache.shield.main", "* * * * *", "global"),
    # 分集群任务
    # 定期检测异常告警
    ("alarm_backends.service.alert.manager.tasks.check_abnormal_alert", "* * * * *", "cluster"),
    # 定期关闭流控告警，避免与整点之类的任务并发，设置每小时执行一次
    ("alarm_backends.service.alert.manager.tasks.check_blocked_alert", "40 */1 * * *", "cluster"),
    ("alarm_backends.service.alert.manager.shield_tasks.check_shield_end_close_alert", "* * * * *", "cluster"),
    # 定期检测屏蔽策略，进行告警的屏蔽
    ("alarm_backends.service.converge.shield.tasks.check_and_send_shield_notice", "* * * * *", "cluster"),
    # 全局任务
    # 定期同步数据至es
    ("alarm_backends.service.fta_action.tasks.sync_action_instances", "* * * * *", "global"),
    # 定期维护排班计划
    ("alarm_backends.service.fta_action.tasks.generate_duty_plan_task", "* * * * *", "global"),
    # 定期处理demo任务
    ("alarm_backends.service.fta_action.tasks.dispatch_demo_action_tasks", "* * * * *", "global"),
    # 定期进行告警索引轮转 隔天创建，时间稍微拉长一点，避免短时间任务堵塞的时候容易过期，导致创建不成功
    ("bkmonitor.documents.tasks.rollover_indices", "*/24 * * * *", "global"),
    # 定期同步活跃 Issue 的告警统计（含漏关联补偿和 orphan issue 检测）
    ("alarm_backends.service.fta_action.tasks.sync_issue_alert_stats", "*/5 * * * *", "cluster"),
    # 分钟级扫描并派发未解决 Issue 的到期前提醒（提前 15 分钟）与独立超时通知
    ("alarm_backends.service.fta_action.tasks.check_issue_deadline_reminders", "* * * * *", "cluster"),
    # 定期预计算 Issue LLM 标题 few-shot 示例缓存（用户改名采样）
    ("alarm_backends.service.fta_action.tasks.refresh_issue_llm_title_examples", "0 * * * *", "cluster"),
    # 定期清理停用的ai 策略对应的flow任务(每天2点半)
    ("bkmonitor.management.commands.clean_aiflow.run_clean", "30 2 * * *", "global"),
    # aiops sdk策略历史依赖管理
    ("alarm_backends.service.preparation.tasks.maintain_all_aiops_sdk_depend_data", "45 * * * *", "global"),
]

DEFAULT_CRONTAB += [
    # metadata
    # metadata更新每个influxdb的存储RP，UTC时间的22点进行更新，待0点influxdb进行清理
    ("metadata.task.refresh_default_rp", "0 22 * * *", "global"),
    # metadata同步pingserver配置，下发iplist到proxy机器，每10分钟执行一次
    ("metadata.task.ping_server.refresh_ping_server_2_node_man", "*/10 * * * *", "global"),
    # metadata同步自定义上报配置到节点管理，完成配置订阅，理论上，在配置变更的时候，会执行一次，所以这里运行周期可以放大
    ("metadata.task.custom_report.refresh_all_custom_report_2_node_man", "*/5 * * * *", "global"),
    # metadata同步自定义日志配置到节点管理，虽然 1 分钟一次，实际只会运行ID对30取模后和当前分钟对齐的任务
    ("metadata.task.custom_report.refresh_all_log_config", "* * * * *", "global"),
    # metadata同步自定义日志k8s批量配置，每5分钟触发，获取全部数据进行批量调度
    ("metadata.task.custom_report.refresh_all_log_config_to_k8s", "*/10 * * * *", "global"),
    # metadata自动部署bkmonitorproxy
    ("metadata.task.auto_deploy_proxy", "30 */2 * * *", "global"),
    ("metadata.task.config_refresh.refresh_kafka_storage", "*/10 * * * *", "global"),
    ("metadata.task.config_refresh.refresh_consul_es_info", "*/10 * * * *", "global"),
    ("metadata.task.config_refresh.refresh_consul_storage", "*/10 * * * *", "global"),
    ("metadata.task.config_refresh.refresh_redis_storage", "*/10 * * * *", "global"),
    # 检查V4数据源是否存在对应的Consul配置，若存在则删除
    ("metadata.task.config_refresh.check_and_delete_ds_consul_config", "0 1 * * *", "global"),
    ("metadata.task.config_refresh.refresh_bcs_info", "*/10 * * * *", "global"),
    # 刷新回溯配置
    ("metadata.task.config_refresh.refresh_es_restore", "* * * * *", "global"),
    # 上报自采集指标--每分钟一次
    ("metadata.task.custom_report.report_custom_metrics", "* * * * *", "global"),
    # bcs信息刷新
    ("metadata.task.bcs.refresh_bcs_metrics_label", "*/10 * * * *", "global"),
    ("metadata.task.bcs.refresh_bcs_monitor_info", "*/10 * * * *", "global"),
    ("metadata.task.bcs.discover_bcs_clusters", "*/5 * * * *", "global"),
    # BkBase信息同步,一小时一次
    ("metadata.task.bkbase.sync_all_bkbase_cluster_info", "0 */1 * * *", "global"),
    # 检查并执行接入vm命令, 每5分钟执行一次
    ("metadata.task.vm.check_access_vm_task", "*/5 * * * *", "global"),
    # 同步空间信息
    ("metadata.task.sync_space.sync_bkcc_space", "*/10 * * * *", "global"),
    ("metadata.task.sync_space.sync_bcs_space", "*/10 * * * *", "global"),
    ("metadata.task.sync_space.refresh_bcs_project_biz", "*/10 * * * *", "global"),
    # 关联协议数据同步--cmdb_relation
    ("metadata.task.sync_cmdb_relation.sync_relation_redis_data", "0 * * * *", "global"),
    # 计算平台元数据一致性 Redis Watch
    ("metadata.task.bkbase.watch_bkbase_meta_redis_task", "* * * * *", "global"),
    # ES集群关键配置检查,六小时检查一次
    ("metadata.task.config_refresh.check_es_clusters_key_settings", "0 */6 * * *", "global"),
]
# 耗时任务单独队列处理
LONG_TASK_CRONTAB = [
    # 清理任务耗时较久，半个小时执行一次
    # ("metadata.task.config_refresh.clean_influxdb_tag", "*/30 * * * *", "global"),
    # ("metadata.task.config_refresh.clean_influxdb_storage", "*/30 * * * *", "global"),
    # ("metadata.task.config_refresh.clean_influxdb_cluster", "*/30 * * * *", "global"),
    # ("metadata.task.config_refresh.clean_influxdb_host", "*/30 * * * *", "global"),
    # 刷新 storage 信息给unify-query使用
    # TODO: 待确认是否还有使用，如没使用可以删除
    ("metadata.task.config_refresh.refresh_consul_influxdb_tableinfo", "*/10 * * * *", "global"),
    # 刷新结果表路由配置
    ("metadata.task.config_refresh.refresh_influxdb_route", "*/10 * * * *", "global"),
    # 刷新空间信息，业务、BCS的关联资源
    ("metadata.task.sync_space.refresh_cluster_resource", "*/30 * * * *", "global"),
    ("metadata.task.sync_space.sync_bkcc_space_data_source", "* */1 * * *", "global"),
    # metadata 同步自定义事件维度及事件，每三分钟将会从ES同步一次
    ("metadata.task.custom_report.check_event_update", "*/3 * * * *", "global"),
    # metadata 同步 bkci 空间名称任务，因为不要求实时性，每天3点执行一次
    ("metadata.task.sync_space.refresh_bkci_space_name", "0 3 * * *", "global"),
    # metadata 刷新 unify_query 视图需要的字段，因为变动性很低，每天 4 点执行一次
    # ("metadata.task.config_refresh.refresh_unify_query_additional_config", "0 4 * * *", "global"),
    # 删除数据库中已经不存在的数据源
    ("metadata.task.config_refresh.clean_datasource_from_consul", "30 4 * * *", "global"),
    # 每天同步一次蓝鲸应用的使用的集群
    ("metadata.task.sync_space.refresh_bksaas_space_resouce", "0 1 * * *", "global"),
    # 自定义事件休眠检查，对长期没有数据的自定义事件进行休眠
    ("metadata.task.custom_report.check_custom_event_group_sleep", "0 4 * * *", "global"),
    # ES 周期性任务 从report_cron 队列迁回 LONG_TASK_CRONTAB (周期调整 10-> 15min)
    ("metadata.task.config_refresh.refresh_es_index_operations", "* * * * *", "global"),
    ("metadata.task.config_refresh.refresh_es_storage", "*/15 * * * *", "global"),
    # BkBase RT 路由同步任务，6h一次
    ("metadata.task.bkbase.sync_bkbase_rt_meta_info_all", "0 */6 * * *", "global"),
    # 禁用采集项索引清理任务，30min
    ("metadata.task.config_refresh.manage_disable_es_storage", "*/30 * * * *", "global"),
    # BkBase V4 链路组件同步与状态自动兜底刷新，30min 一次
    ("metadata.task.refresh_data_link.refresh_data_link_status", "*/30 * * * *", "global"),
    ("metadata.task.tasks.reconcile_log_router_cleanup", "*/5 * * * *", "global"),
    ("metadata.task.tasks.reconcile_doris_jobs", "* * * * *", "global"),
]

# 排除特定的定时任务
EXCLUDE_WORKER_TASKS = []

AES_X_KEY_FIELD = "SAAS_SECRET_KEY"

# gse alarm dataid
GSE_CUSTOM_EVENT_DATAID = 1100000

BKMONITOR_WORKER_INET_DEV = ""
BKMONITOR_WORKER_INCLUDE_LIST = []
BKMONITOR_WORKER_EXCLUDE_LIST = []

# ACTION
MESSAGE_QUEUE_MAX_LENGTH = 0

# SELF-MONITOR
SUPERVISOR_PROCESS_UPTIME = 10

SELFMONITOR_PORTS = {"gse-data": 58625}

# 计算平台localTime与UTC时间的差值
BKDATA_LOCAL_TIMEZONE_OFFSET = -8
# 计算平台数据的localTime与当前时间比较的阈值，小于该值时下次再拉取数据
BKDATA_LOCAL_TIME_THRESHOLD = 10

# 跳过权限中心检查
SKIP_IAM_PERMISSION_CHECK = True

# event 模块最大容忍无数据周期数
EVENT_NO_DATA_TOLERANCE_WINDOW_SIZE = 5

ANOMALY_RECORD_COLLECT_WINDOW = 100
ANOMALY_RECORD_CONVERGED_ACTION_WINDOW = 3

# access模块策略拉取耗时限制（每10分钟）
ACCESS_TIME_PER_WINDOW = 30

# access 模块流控数据源列表
QOS_DATASOURCE_LABELS = []
QOS_INTERVAL_EXPAND = 3

# 环境变量
PYTHON_HOME = sys.executable.rsplit("/", 1)[0]  # virtualenv path
PYTHON = PYTHON_HOME + "/python"  # python bin
GUNICORN = PYTHON_HOME + "/gunicorn"  # gunicorn bin

# 日志轮转配置
LOG_LOGFILE_MAXSIZE = 1024 * 1024 * 200  # 200m
LOG_LOGFILE_BACKUP_COUNT = 12
LOG_PROCESS_CHECK_TIME = 60 * 60 * 4
LOG_LOGFILE_BACKUP_GZIP = True


# LOGGING
LOGGER_LEVEL = os.environ.get("BKAPP_LOG_LEVEL", "INFO")
if IS_CONTAINER_MODE or ENVIRONMENT == "dev":
    LOGGER_HANDLERS = ["console"]
else:
    LOGGER_HANDLERS = ["file", "console"]


LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "loggers": {
        "": {"level": LOGGER_LEVEL, "handlers": LOGGER_HANDLERS},
        **{k: {"level": v, "handlers": LOGGER_HANDLERS} for k, v in LOG_LEVEL_MAP.items()},  # noqa: F821
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "level": LOGGER_LEVEL, "formatter": "standard"},
        "file": {
            "class": "logging.handlers.WatchedFileHandler",
            "level": LOGGER_LEVEL,
            "formatter": "standard",
            "filename": os.path.join(LOG_PATH, f"{LOG_FILE_PREFIX}kernel.log"),  # noqa: F821
            "encoding": "utf-8",
        },
    },
    "formatters": {
        "standard": {
            "format": ("%(asctime)s %(levelname)-8s %(process)-8d%(name)-15s %(filename)20s[%(lineno)03d] %(message)s"),
            "datefmt": "%Y-%m-%d %H:%M:%S",
        }
    },
}


# Consul
(
    CONSUL_CLIENT_HOST,
    CONSUL_CLIENT_PORT,
    CONSUL_HTTPS_PORT,
    CONSUL_CLIENT_CERT_FILE,
    CONSUL_CLIENT_KEY_FILE,
    CONSUL_SERVER_CA_CERT,
) = get_consul_settings()

# Redis
CACHE_BACKEND_TYPE, REDIS_HOST, REDIS_PORT, REDIS_PASSWD, REDIS_MASTER_NAME, REDIS_SENTINEL_PASS = get_redis_settings()
(
    CACHE_REDIS_HOST,
    CACHE_REDIS_PORT,
    CACHE_REDIS_PASSWD,
    CACHE_REDIS_MASTER_NAME,
    CACHE_REDIS_SENTINEL_PASS,
) = get_cache_redis_settings(CACHE_BACKEND_TYPE)
CACHE_REDIS_HOST, CACHE_REDIS_PORT, CACHE_REDIS_PASSWD, CACHE_REDIS_MASTER_NAME, CACHE_REDIS_SENTINEL_PASS = (
    CACHE_REDIS_HOST or REDIS_HOST,
    CACHE_REDIS_PORT or REDIS_PORT,
    CACHE_REDIS_PASSWD if CACHE_REDIS_PASSWD is None else REDIS_PASSWD,
    CACHE_REDIS_MASTER_NAME or REDIS_MASTER_NAME,
    CACHE_REDIS_SENTINEL_PASS if CACHE_REDIS_SENTINEL_PASS is None else REDIS_SENTINEL_PASS,
)

# redis中的db分配[7，8，9，10]，共4个db
# 7.[不重要，可清理] 日志相关数据使用log配置
# 8.[一般，可清理]   配置相关缓存使用cache配置，例如：cmdb的数据、策略、屏蔽等配置数据
# 9.[重要，不可清理] 各个services之间交互的队列，使用queue配置
# 9.[重要，不可清理] celery的broker，使用celery配置
# 10.[重要，不可清理] service自身的数据，使用service配置
REDIS_LOG_CONF = {"host": REDIS_HOST, "port": REDIS_PORT, "db": 7, "password": REDIS_PASSWD}
REDIS_CACHE_CONF = {
    "host": CACHE_REDIS_HOST,
    "port": CACHE_REDIS_PORT,
    "db": 8,
    "password": CACHE_REDIS_PASSWD,
    "master_name": CACHE_REDIS_MASTER_NAME,
    "sentinel_password": CACHE_REDIS_SENTINEL_PASS,
}
REDIS_CELERY_CONF = REDIS_QUEUE_CONF = {"host": REDIS_HOST, "port": REDIS_PORT, "db": 9, "password": REDIS_PASSWD}
REDIS_SERVICE_CONF = {"host": REDIS_HOST, "port": REDIS_PORT, "db": 10, "password": REDIS_PASSWD, "socket_timeout": 10}

# TRANSFER
TRANSFER_HOST = os.environ.get("BK_TRANSFER_HOST", "transfer.bkmonitorv3.service.consul")
TRANSFER_PORT = os.environ.get("BK_TRANSFER_HTTP_PORT", 10202)

# INFLUXDB
INFLUXDB_HOST = os.environ.get("BK_INFLUXDB_PROXY_HOST", "influxdb-proxy.bkmonitorv3.service.consul")
INFLUXDB_PORT = int(os.environ.get("BK_INFLUXDB_PROXY_PORT", 10203))

CERT_PATH = os.environ.get("BK_CERT_PATH", "")
LICENSE_HOST = os.environ.get("BK_LICENSE_HOST", "license.service.consul")
LICENSE_PORT = os.environ.get("BK_LICENSE_PORT", "8443")
LICENSE_REQ_INTERVAL = [20, 60, 120]  # 连续请求n次，每次请求间隔(单位：秒)

RABBITMQ_HOST, RABBITMQ_PORT, RABBITMQ_VHOST, RABBITMQ_USER, RABBITMQ_PASS, _ = get_rabbitmq_settings(
    app_code=APP_CODE,  # noqa: F821
    backend=True,
)
RABBITMQ_MANAGEMENT_HOST = get_rabbitmq_management_host(RABBITMQ_HOST, backend=True)

# esb组件地址
COMMON_USERNAME = os.environ.get("BK_ESB_SUPER_USER", "admin")

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "django_cache",
        "OPTIONS": {"MAX_ENTRIES": 100000, "CULL_FREQUENCY": 10},
    },
    "db": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "django_cache",
        "OPTIONS": {"MAX_ENTRIES": 100000, "CULL_FREQUENCY": 10},
    },
    "login_db": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "account_cache"},
    "locmem": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "OPTIONS": {
            "MAX_ENTRIES": 10000,
            "CULL_FREQUENCY": 0,
        },
    },
    "space": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "space",
        "OPTIONS": {
            # 5w空间支持
            "MAX_ENTRIES": 50000,
            "CULL_FREQUENCY": 0,
        },
    },
}

# BkBase Redis
BKBASE_REDIS_HOST = os.environ.get("BKBASE_REDIS_HOST")
BKBASE_REDIS_PORT = os.environ.get("BKBASE_REDIS_PORT")
BKBASE_REDIS_PASSWORD = (
    kms.value("redis", "bkbase", "password") if kms.enabled() else os.environ.get("BKBASE_REDIS_PASSWORD")
)

# django cache backend using redis
DJANGO_REDIS_PASSWORD = os.environ.get("DJANGO_REDIS_PASSWORD")
DJANGO_REDIS_HOST = os.environ.get("DJANGO_REDIS_HOST")
DJANGO_REDIS_PORT = os.environ.get("DJANGO_REDIS_PORT")
DJANGO_REDIS_DB = os.environ.get("DJANGO_REDIS_DB")
USE_DJANGO_CACHE_REDIS = "DJANGO_REDIS_HOST" in os.environ and "DJANGO_REDIS_PORT" in os.environ
if USE_DJANGO_CACHE_REDIS:
    CACHES["redis"] = {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": "redis://:{}@{}:{}/{}".format(
            DJANGO_REDIS_PASSWORD or "", DJANGO_REDIS_HOST, DJANGO_REDIS_PORT, DJANGO_REDIS_DB or "0"
        ),
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "COMPRESSOR": "django_redis.compressors.zlib.ZlibCompressor",
        },
    }
    CACHES["default"] = CACHES["redis"]
    CACHES["login_db"] = CACHES["redis"]

# 全局告警屏蔽开关
GLOBAL_SHIELD_ENABLED = False

# 处理动作丢弃阈值
QOS_DROP_ACTION_THRESHOLD = 100
# 处理动作流控窗口大小
QOS_DROP_ACTION_WINDOW = 60

# 处理动作丢弃阈值
QOS_ALERT_THRESHOLD = 200
# 处理动作流控窗口大小
QOS_ALERT_WINDOW = 60

# Issue 单策略活跃数观测阈值（warn-only，**不阻塞新建**）
# 0 = 关闭观测；>0 = 单策略活跃 Issue 达此值后仅 metric + warning（继续创建新 Issue），
# 避免触发后所有缺失 fingerprint 的告警永久失联。
# 运维通过 `bkmonitor_issue_fingerprint_blocked{reason=high_cardinality}` 速率告警发现高基数策略
# （metric 由 ISSUE_ACTIVE_COUNT_KEY 5min Redis cache 驱动，存在 ≤5min 滞后）。
ISSUE_MAX_ACTIVE_PER_STRATEGY = 500

# Issue 单个合并组的成员总数上限（**超限拒绝合并**，不是 warn-only）
# 0 = 关闭该门禁；>0 = 合并后组成员数超过此值时 MergeResource 抛 MergeGroupTooLargeError(3337110)。
# 把已成组的主并入另一主时，被并入主的成员会一起改挂过来，组规模可成倍增长；
# IssueMergeResolver.hydrate_aggregations 与 IssueDocument.bulk_follow_status 的 ES 查询是
# size=len(member_ids)，无界组会退化成慢查询。
# 与上面 ISSUE_MAX_ACTIVE_PER_STRATEGY 的 warn-only 取向刻意不同：那边放行是因为阻塞会让告警
# 永久失联（数据代价），这里超限只是用户一次交互失败（先拆分再合并即可），无数据代价。
ISSUE_MAX_MERGE_GROUP_SIZE = 500

# Issue LLM 标题生成动态配置的静态占位（值与 bkmonitor/define/global_config.py 的 serializer default 对齐）。
# 必须保留：DynamicSettings.__getattr__ 读 DB 前先 getattr 静态 settings（dynamic_settings.py L74），
# 缺占位会抛 AttributeError 短路掉 DB 查询，导致 GlobalConfig 页面改的值被静默忽略、功能无法开启。
ISSUE_LLM_TITLE_BIZ_WHITE_LIST = []
ISSUE_LLM_TITLE_BIZ_TEMPLATES = {}
ISSUE_LLM_TITLE_SHADOW = False
ISSUE_LLM_TITLE_MODEL = "hy3-preview"
ISSUE_LLM_TITLE_RATE_LIMIT_PER_MINUTE = 100

# 第三方事件接入白名单
BIZ_WHITE_LIST_FOR_3RD_EVENT = []

# 自定义指标拉取最大步长
MAX_METRICS_FETCH_STEP = os.environ.get("MAX_METRICS_FETCH_STEP", 500)
METRICS_KEY_PREFIX = "bkmonitor:metrics_"
METRIC_DIMENSIONS_KEY_PREFIX = "bkmonitor:metric_dimensions_"

# 默认 Kafka 存储集群 ID
DEFAULT_KAFKA_STORAGE_CLUSTER_ID = None
# BCS Kafka 存储集群 ID
BCS_KAFKA_STORAGE_CLUSTER_ID = None
# 自定义上报时间存储集群
BCS_CUSTOM_EVENT_STORAGE_CLUSTER_ID = None

# 无数据告警过期时间
NO_DATA_ALERT_EXPIRED_TIMEDELTA = 24 * 60 * 60

# 计算平台计算 FLOW 存储数据的 HDFS 的集群
BKDATA_FLOW_HDFS_CLUSTER = os.environ.get("BKDATA_FLOW_HDFS_CLUSTER", "hdfsOnline4")

# 单次build告警的event数量设置
MAX_BUILD_EVENT_NUMBER = 0

# AIOPS 故障分析结果同步队列
AIOPS_INCIDENT_BROKER_URL = os.environ.get("AIOPS_INCIDENT_BROKER_URL", "")
AIOPS_INCIDENT_SYNC_QUEUE = os.environ.get("AIOPS_INCIDENT_SYNC_QUEUE", "")

# AIOPS SDK批量预测并行度
AIOPS_SDK_PREDICT_CONCURRENCY = int(os.environ.get("AIOPS_SDK_PREDICT_CONCURRENCY", 20))
AIOPS_SDK_INIT_CONCURRENCY = int(os.environ.get("AIOPS_SDK_INIT_CONCURRENCY", 20))
AIOPS_SAS_PREDICT_CONCURRENCY = max(1, int(os.environ.get("AIOPS_SAS_PREDICT_CONCURRENCY", 20)))

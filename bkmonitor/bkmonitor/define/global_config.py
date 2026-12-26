"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from collections import OrderedDict

from django.conf import settings
from django.db.utils import DatabaseError
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers as slz

ADVANCED_OPTIONS = OrderedDict(
    [
        (
            "ADMIN_UNIFY_QUERY_TARGETS",
            slz.DictField(label="Admin 原生统一查询实例", default=settings.ADMIN_UNIFY_QUERY_TARGETS),
        ),
        ("UNIFY_QUERY_ROUTING_RULES", slz.ListField(label="统一查询路由规则", default=[])),
        (
            "UNIFY_QUERY_MAX_TARGET_INSTANCES",
            slz.IntegerField(
                label="统一查询目标展开最大实例数上限（默认0表示不限制）",
                default=getattr(settings, "UNIFY_QUERY_MAX_TARGET_INSTANCES", 0),
                min_value=0,
            ),
        ),
        (
            "ENABLE_BMW_ROUTE_REFRESH",
            slz.BooleanField(
                label="通过 bk-monitor-worker 定向刷新 metadata 查询路由", default=settings.ENABLE_BMW_ROUTE_REFRESH
            ),
        ),
        (
            "ALARM_BACKEND_CLUSTER_ROUTING_RULES",
            slz.ListField(
                label="集群路由规则",
                default=[
                    {"target_type": "biz", "cluster_name": "default", "matcher_type": "true", "matcher_config": None}
                ],
            ),
        ),
        ("FRONTEND_REPORT_DATA_ID", slz.IntegerField(label="前端上报数据ID", default=0)),
        ("FRONTEND_REPORT_DATA_TOKEN", slz.CharField(label="前端上报数据Token", default="")),
        ("FRONTEND_REPORT_DATA_HOST", slz.CharField(label="前端上报地址", default="")),
        ("QOS_DROP_ALARM_THREADHOLD", slz.IntegerField(label="流控丢弃阈值", default=3)),
        ("QOS_DROP_ACTION_THRESHOLD", slz.IntegerField(label="处理动作流控丢弃阈值", default=100)),
        ("QOS_DROP_ACTION_WINDOW", slz.IntegerField(label="处理动作流控窗口大小(秒)", default=60)),
        ("QOS_ALERT_THRESHOLD", slz.IntegerField(label="告警生成流控丢弃阈值", default=100)),
        ("QOS_ALERT_WINDOW", slz.IntegerField(label="告警生成流控窗口大小(秒)", default=60)),
        ("SAAS_APP_CODE", slz.CharField(label="SAAS 应用码", default=settings.APP_CODE)),
        ("SAAS_SECRET_KEY", slz.CharField(label="SAAS 应用密钥", default=settings.SECRET_KEY)),
        (
            "CELERY_WORKERS",
            slz.IntegerField(label="后台处理队列的子进程数（需重启scheduler:*）", default=0, min_value=0),
        ),
        ("HEALTHZ_ALARM_CONFIG", slz.JSONField(label="healthz告警配置", default={}, binary=True)),
        ("ENABLE_MESSAGE_QUEUE", slz.BooleanField(label="是否开启告警通知队列", default=True)),
        ("COMPATIBLE_ALARM_FORMAT", slz.BooleanField(label="是否兼容老版本数据字段格式", default=False)),
        ("ENABLE_RESOURCE_DATA_COLLECT", slz.BooleanField(label="是否开启Resource数据收集", default=False)),
        ("RESOURCE_DATA_COLLECT_RATIO", slz.IntegerField(label="Resource数据采样率", default=0)),
        (
            "ENABLE_REDIS_STRATEGY_COST_SNAPSHOT",
            slz.BooleanField(label="是否开启Redis策略成本周期快照", default=False),
        ),
        (
            "REDIS_STRATEGY_COST_SNAPSHOT_TOTAL_BUDGET_SECONDS",
            slz.IntegerField(
                label="Redis策略成本快照命令间软预算(秒)",
                default=20,
                min_value=5,
                max_value=30,
            ),
        ),
        ("DIMENSION_COLLECT_THRESHOLD", slz.IntegerField(label="同维度汇总阈值", default=2)),
        ("DIMENSION_COLLECT_WINDOW", slz.IntegerField(label="同维度汇总时间窗口", default=120)),
        ("MULTI_STRATEGY_COLLECT_THRESHOLD", slz.IntegerField(label="多策略汇总阈值", default=3)),
        ("MULTI_STRATEGY_COLLECT_WINDOW", slz.IntegerField(label="多策略汇总时间窗口", default=120)),
        ("WEBHOOK_TIMEOUT", slz.IntegerField(label="Webhook超时时间", default=3)),
        ("ENABLE_DEFAULT_STRATEGY", slz.BooleanField(label="是否开启默认策略", default=True)),
        ("IS_ENABLE_VIEW_CMDB_LEVEL", slz.BooleanField(label="是否开启前端视图部分的CMDB预聚合", default=False)),
        (
            "K8S_OPERATOR_DEPLOY_NAMESPACE",
            slz.JSONField(label="bkmonitor-operator 特殊集群部署命名空间信息", default={}),
        ),
        ("K8S_COLLECTOR_CONFIG", slz.JSONField(label="集群内 collector 数据接收端特殊配置", default={})),
        # === BKDATA & AIOPS 相关配置 开始 ===
        ("AIOPS_BIZ_WHITE_LIST", slz.ListField(label="开启智能异常算法的业务白名单", default=[])),
        ("AIOPS_INCIDENT_BIZ_WHITE_LIST", slz.ListField(label="开启根因故障定位的业务白名单", default=[])),
        # Issue AI 分析：白名单为空 = 功能关闭，-1 表示全量
        ("ISSUE_AI_ANALYSIS_BIZ_WHITE_LIST", slz.ListField(label=_("Issue AI 分析业务白名单"), default=[])),
        # Issue LLM 标题生成：白名单为空 = 功能关闭（注意与 AIOPS 白名单"空=全开"语义不同），-1 表示全量
        ("ISSUE_LLM_TITLE_BIZ_WHITE_LIST", slz.ListField(label="Issue LLM 标题生成业务白名单", default=[])),
        # 业务级 prompt 模板：{bk_biz_id: 模板文本}（一业务一模板字符串，自适应模板已覆盖日志行/事件两形态）。
        # 模板须含 {log} 占位符。配置走 django shell 辅助函数（自带校验+安全合并，别直接改这个共用 dict
        # 否则会抹掉其他业务模板）：alarm_backends.service.fta_action.llm_title.set_biz_template(biz_id, 模板)；
        # 范例常量 EXAMPLE_BIZ_TEMPLATE，配置前可用 preview_biz_template(biz_id) 预览实际 prompt。
        # 非字符串值（如误配成 dict）会被运行时校验拒绝并 fallback 内置模板，不影响任务。
        ("ISSUE_LLM_TITLE_BIZ_TEMPLATES", slz.DictField(label="Issue LLM 标题业务级模板", default={})),
        # shadow 模式：只生成+打日志+打点，不写 Issue name。默认关闭（开白名单即直接改名）；
        # 需先抽检质量的环境可手工开启 True 观察一段时间再关。
        ("ISSUE_LLM_TITLE_SHADOW", slz.BooleanField(label="Issue LLM 标题 shadow 模式", default=False)),
        # 默认 hy3-preview：经 trpc/C++/etcd 真实日志样本实测（6/6 零幻觉）；改模型走 GlobalConfig 覆盖
        ("ISSUE_LLM_TITLE_MODEL", slz.CharField(label="Issue LLM 标题生成模型", default="hy3-preview")),
        # 业务级限流阈值（次/分钟），<=0 表示不限流
        ("ISSUE_LLM_TITLE_RATE_LIMIT_PER_MINUTE", slz.IntegerField(label="Issue LLM 标题生成限流", default=100)),
        ("BK_DATA_PROJECT_ID", slz.IntegerField(label="监控在计算平台使用的公共项目ID", default=1)),
        ("BK_DATA_BK_BIZ_ID", slz.IntegerField(label="监控在计算平台使用的公共业务ID", default=2)),
        (
            "BK_DATA_RT_ID_PREFIX",
            slz.CharField(label="监控在计算平台的数据表前缀(prefix)", default=settings.BKAPP_DEPLOY_PLATFORM),
        ),
        ("BK_DATA_PROJECT_MAINTAINER", slz.CharField(label="计算平台项目的维护人员", default="admin")),
        ("BK_DATA_DATA_EXPIRES_DAYS", slz.IntegerField(label="计算平台中结果表(MYSQL)默认保存天数", default=30)),
        (
            "BK_DATA_DATA_EXPIRES_DAYS_BY_HDFS",
            slz.IntegerField(label="计算平台中结果表(HDFS)默认保存天数", default=180),
        ),
        (
            "BK_DATA_MYSQL_STORAGE_CLUSTER_NAME",
            slz.CharField(label="计算平台 MYSQL 存储集群名称", default="mysql-default", allow_blank=True),
        ),
        (
            "BK_DATA_MYSQL_STORAGE_CLUSTER_TYPE",
            slz.CharField(label="计算平台 MYSQL类 存储类型", default="mysql_storage", allow_blank=True),
        ),
        (
            "BK_DATA_HDFS_STORAGE_CLUSTER_NAME",
            slz.CharField(label="计算平台 HDFS 存储集群名称", default="hdfs-default", allow_blank=True),
        ),
        (
            "BK_DATA_DRUID_STORAGE_CLUSTER_NAME",
            slz.CharField(label="计算平台 DRUID 存储集群名称", default="", allow_blank=True),
        ),
        ("BK_DATA_KAFKA_BROKER_URL", slz.CharField(label="与计算平台对接的消息队列BROKER地址", default="")),
        (
            "BK_DATA_INTELLIGENT_DETECT_DELAY_WINDOW",
            slz.IntegerField(label="数据接入计算平台后dataflow延时时间", default=5),
        ),
        ("BK_DATA_SCENE_ID_INTELLIGENT_DETECTION", slz.IntegerField(label="计算平台单指标异常检测场景ID", default=0)),
        ("BK_DATA_SCENE_ID_TIME_SERIES_FORECASTING", slz.IntegerField(label="计算平台时序预测场景ID", default=0)),
        ("BK_DATA_SCENE_ID_ABNORMAL_CLUSTER", slz.IntegerField(label="计算平台离群检测场景ID", default=0)),
        (
            "BK_DATA_SCENE_ID_MULTIVARIATE_ANOMALY_DETECTION",
            slz.IntegerField(label="计算平台多指标异常检测场景ID", default=0),
        ),
        ("BK_DATA_SCENE_ID_METRIC_RECOMMENDATION", slz.IntegerField(label="计算平台指标推荐场景ID", default=0)),
        ("BK_DATA_SCENE_ID_HOST_ANOMALY_DETECTION", slz.IntegerField(label="计算平台主机异常检测场景ID", default=0)),
        ("BK_DATA_FLOW_CLUSTER_GROUP", slz.CharField(label="计算平台 dataflow 计算集群组", default="default_inland")),
        ("BK_DATA_REALTIME_NODE_WAIT_TIME", slz.IntegerField(label="计算平台 实时节点等待时间", default=10)),
        (
            "BK_DATA_DIMENSION_DRILL_PROCESSING_ID",
            slz.CharField(label="维度下钻 API Serving 请求的数据处理ID", default="multidimension_drill"),
        ),
        (
            "BK_DATA_METRIC_RECOMMEND_PROCESSING_ID_PREFIX",
            slz.CharField(label="指标推荐 API Serving 请求的数据处理ID前缀", default="metric_recommendation"),
        ),
        (
            "BK_DATA_METRIC_RECOMMEND_SOURCE_PROCESSING_ID",
            slz.CharField(label="指标推荐 FLOW 数据源", default="ieod_system_multivariate_delay"),
        ),
        (
            "BK_DATA_AIOPS_INCIDENT_BROKER_URL",
            slz.CharField(
                label=_("故障接入的 RabbitMQ 地址"),
                default="amqp://bkbase-rabbitmq.bkbase.svc.cluster.local:5672/aiops_incident",
            ),
        ),
        (
            "BK_DATA_AIOPS_INCIDENT_SYNC_QUEUE",
            slz.CharField(label=_("故障接入队列名"), default="aiops_incident"),
        ),
        # === AIOPS 相关配置 结束 ===
        ("EVENT_NO_DATA_TOLERANCE_WINDOW_SIZE", slz.IntegerField(label="Event 模块最大容忍无数据周期数", default=5)),
        (
            "ANOMALY_RECORD_COLLECT_WINDOW",
            slz.IntegerField(label="单事件异常点清理触发计数", default=100),
        ),
        ("SAAS_VERSION", slz.CharField(label="SaaS版本号", default="unknown")),
        ("BACKEND_VERSION", slz.CharField(label="Backend版本号", default="unknown")),
        ("WXWORK_BOT_WEBHOOK_URL", slz.CharField(label="企业微信机器人回调地址", default="", allow_blank=True)),
        ("ACCESS_TIME_PER_WINDOW", slz.IntegerField(label="access模块策略拉取耗时限制（每10分钟）", default=30)),
        ("QOS_DATASOURCE_LABELS", slz.ListField(label="access模块流控数据源列表", default=[])),
        ("QOS_INTERVAL_EXPAND", slz.IntegerField(label="access模块触发流控后周期放大倍数", default=3)),
        ("RSA_PRIVATE_KEY", slz.CharField(label="RSA PRIVATE KEY", default=settings.RSA_PRIVATE_KEY)),
        ("SKIP_PLUGIN_DEBUG", slz.BooleanField(label="跳过插件调试", default=False)),
        ("BKUNIFYLOGBEAT_METRIC_BIZ", slz.IntegerField(label="日志采集器指标所属业务", default=0)),
        ("EVENT_RELATED_INFO_LENGTH", slz.IntegerField(label="事件关联信息截断长度", default=1024)),
        (
            "NOTICE_MESSAGE_MAX_LENGTH",
            slz.DictField(label="各渠道通知消息最大长度", default={"rtx": 4000, "wxwork-bot": 5120}),
        ),
        ("STRATEGY_NOTICE_BUCKET_WINDOW", slz.IntegerField(label="策略告警限流窗口(s)", default=60)),
        ("STRATEGY_NOTICE_BUCKET_SIZE", slz.IntegerField(label="策略告警限流数量", default=100)),
        ("GLOBAL_SHIELD_ENABLED", slz.BooleanField(label="是否开启全局告警屏蔽", default=False)),
        ("BIZ_WHITE_LIST_FOR_3RD_EVENT", slz.ListField(label="第三方事件接入业务白名单", default=[])),
        ("TIME_SERIES_METRIC_EXPIRED_SECONDS", slz.IntegerField(label="自定义指标过期时间", default=30 * 24 * 3600)),
        ("AIDEV_AGENT_LLM_DEFAULT_TEMPERATURE", slz.IntegerField(label="LLM默认温度参数", default=0.3)),
        # Keep defaults aligned with config/default.py; empty means legacy-only permissions.
        # Do not add serializer instances to field kwargs: options are persisted as JSON.
        (
            "MCP_NATIVE_PERMISSION_TOOLS",
            slz.ListField(label="启用MCP权限优先、SaaS权限兜底的工具列表（空列表只查MCP权限）", default=[]),
        ),
        (
            "MCP_LOG_IAM_PROFILE",
            slz.DictField(label="MCP原生日志IAM配置（mode=v3-current及gateway_url）", default={}),
        ),
        (
            "MCP_LOG_INDEX_CATALOG_TTL",
            slz.IntegerField(
                label="MCP只读索引集归属缓存秒数（0 关闭跨请求复用）", default=30, min_value=0, max_value=30
            ),
        ),
        ("MCP_MAX_TIME_SPAN_SECONDS", slz.IntegerField(label="MCP查询跨度限制", default=86400)),
        (
            "MCP_MAX_RESPONSE_BYTES",
            slz.IntegerField(label="MCP最大JSON响应体大小（字节）", default=5 * 1024 * 1024, min_value=1),
        ),
        (
            "MCP_RATE_LIMIT_CONFIG",
            slz.DictField(
                label="MCP入口限频配置（默认关闭，按用户+工具维度动态控制）",
                default={
                    "enabled": False,
                    "dry_run": False,
                    "window_seconds": 60,
                    "default_tool_limit": 0,
                    "user_limit": 0,
                    "tool_limits": {},
                    "user_overrides": {},
                    "blocked_users": [],
                    "whitelist_users": [],
                    "exempt_tools": [],
                },
            ),
        ),
        (
            "APM_PROFILING_MCP_MAX_TIME_SPAN_SECONDS",
            slz.IntegerField(label="APM Profiling MCP 查询跨度限制(秒)", default=30 * 60),
        ),
        ("AI_BIZ_LIST", slz.ListField(label="AI小鲸灰度业务名单", default=[])),
        ("AIDEV_COMMAND_AGENT_MAPPING", slz.DictField(label="快捷指令<->Agent映射", default={})),
        ("AIDEV_SCENE_AGENT_CODE_MAPPING", slz.DictField(label="场景-Agent映射配置", default={})),
        ("FETCH_TIME_SERIES_METRIC_INTERVAL_SECONDS", slz.IntegerField(label="获取自定义指标的间隔时间", default=7200)),
        ("ENABLE_BKDATA_METRIC_CACHE", slz.BooleanField(label="是否开启数据平台指标缓存", default=True)),
        ("ENABLE_CONSUL_LITE_MODE", slz.BooleanField(label="是否开启Consul Lite模式", default=False)),
        (
            "TRANSLATE_SNMP_TRAP_DIMENSIONS",
            slz.BooleanField(label="是否翻译snmp trap的oid维度", default=settings.TRANSLATE_SNMP_TRAP_DIMENSIONS),
        ),
        ("FAKE_EVENT_AGG_INTERVAL", slz.IntegerField(label="事件型时序检测周期(默认60s，最小10s)", default=60)),
        ("ENABLE_CREATE_CHAT_GROUP", slz.CharField(label="是否允许一键拉群", default=False)),
        ("BK_PLUGIN_APP_INFO", slz.JSONField(label="蓝鲸插件实际调用APP", default={})),
        ("DELAY_TO_GET_RELATED_INFO_INTERVAL", slz.IntegerField(label="重新获取关联信息时间间隔(ms)", default=500)),
        ("NOISE_REDUCE_TIMEDELTA", slz.IntegerField(label="降噪时间窗口(min)", default=5)),
        ("NO_DATA_ALERT_EXPIRED_TIMEDELTA", slz.IntegerField(label="无数据告警过期时间窗口(s)", default=24 * 60 * 60)),
        ("APM_APP_DEFAULT_ES_STORAGE_CLUSTER", slz.IntegerField(label="APM应用默认集群ID", default=-1)),
        ("APM_APP_DEFAULT_ES_RETENTION", slz.IntegerField(label="APM应用默认过期时间", default=7)),
        ("APM_APP_DEFAULT_ES_SLICE_LIMIT", slz.IntegerField(label="APM应用ES索引集默认切分大小", default=100)),
        ("APM_APP_DEFAULT_ES_REPLICAS", slz.IntegerField(label="APM应用默认副本数", default=0)),
        ("APM_APP_DEFAULT_ES_SHARDS", slz.IntegerField(label="APM应用默认索引分片数", default=3)),
        ("APM_APP_BKDATA_OPERATOR", slz.CharField(label="APM应用操作数据平台所用到的用户名", default="admin")),
        ("APM_APP_BKDATA_MAINTAINER", slz.ListField(label="APM应用操作数据平台时数据源的默认维护人", default=[])),
        ("APM_APPLICATION_QUICK_REFRESH_INTERVAL", slz.IntegerField(label=_("新建应用的刷新频率"), default=2)),
        (
            "APM_RELATED_LOG_INDEX_STATUS_CACHE_TTL",
            slz.IntegerField(label=_("APM 关联日志索引状态快照有效期（秒）"), default=15 * 60, min_value=1),
        ),
        (
            "APM_APPLICATION_QUICK_REFRESH_DELTA",
            slz.IntegerField(label=_("新建应用的创建时间到当前时间的时长范围"), default=30),
        ),
        (
            "APM_APPLICATION_METRIC_DISCOVER_SPLIT_DELTA",
            slz.IntegerField(label=_("指标数据源数据发现时需要将周期切分为每批查询几分钟的数据"), default=200),
        ),
        (
            "APM_APP_BKDATA_FETCH_STATUS_THRESHOLD",
            slz.IntegerField(label="APM应用操作BkdataFlow时拉取运行状态的最大操作次数", default=10),
        ),
        (
            "APM_APP_BKDATA_REQUIRED_TEMP_CONVERT_NODE",
            slz.BooleanField(label="APM应用操作BkdataFlow的尾部采样 Flow 时是否需要创建临时中转节点", default=False),
        ),
        ("APM_APP_BKDATA_TAIL_SAMPLING_PROJECT_ID", slz.IntegerField(label="APM尾部采样项目id", default=0)),
        # 用 getattr 取默认值：精简 settings（如离线单测）下导入本模块时不因缺少配置而失败。
        # 尾部采样是否走 V4 的开关 ENABLE_APM_TRACE_TAIL_SAMPLING_V4 是环境变量，不在全局配置中。
        (
            "APM_TRACE_TAIL_SAMPLING_V4_RESOURCES",
            slz.DictField(
                label="APM Trace V4 尾部采样 BKBase 资源"
                "（kafka_channel：前置 KafkaChannel，tenant/namespace/name；stream_cluster：Flink 计算集群）",
                default=getattr(
                    settings,
                    "APM_TRACE_TAIL_SAMPLING_V4_RESOURCES",
                    {
                        "kafka_channel": "default/bkbase/bkmonitor-bkbase-inner",
                        "stream_cluster": "StreamCluster/bkmonitor/stream-bkmonitor-cluster",
                    },
                ),
            ),
        ),
        ("APM_APP_BKDATA_VIRTUAL_METRIC_PROJECT_ID", slz.IntegerField(label="APM虚拟指标项目id", default=0)),
        ("APM_APP_BKDATA_VIRTUAL_METRIC_STORAGE_EXPIRE", slz.IntegerField(label="APM虚拟指标存储过期时间", default=30)),
        ("APM_APP_BKDATA_VIRTUAL_METRIC_STORAGE", slz.CharField(label="APM虚拟指标存储集群", default="")),
        (
            "APM_APP_BKDATA_STORAGE_REGISTRY_AREA_CODE",
            slz.CharField(label="APM Flow注册存储资源时地区代号", default="inland"),
        ),
        ("APM_APP_PRE_CALCULATE_STORAGE_SLICE_SIZE", slz.IntegerField(label="APM预计算存储ES分片大小", default=100)),
        ("APM_APP_PRE_CALCULATE_STORAGE_RETENTION", slz.IntegerField(label="APM预计算存储ES过期时间", default=15)),
        ("APM_APP_PRE_CALCULATE_STORAGE_SHARDS", slz.IntegerField(label="APM预计算存储ES分片数", default=1)),
        ("APM_APP_QUERY_TRACE_MAX_COUNT", slz.IntegerField(label="APM单次查询TraceID最大的数量", default=10)),
        ("APM_V4_METRIC_DATA_STATUS_CONFIG", slz.DictField(label="APMv4链路metric数据状态配置", default={})),
        (
            "APM_PROFILING_AGG_METHOD_MAPPING",
            slz.DictField(
                label="profiling汇聚方法映射配置",
                default={
                    "HEAP-SPACE": "AVG",
                    "WALL-TIME": "SUM",
                    "ALLOC-SPACE": "AVG",
                    "ALLOC_SPACE": "AVG",
                    "ALLOC_OBJECTS": "AVG",
                    "CPU-TIME": "SUM",
                    "EXCEPTION-SAMPLES": "SUM",
                    "CPU": "SUM",
                    "INUSE_SPACE": "AVG",
                    "INUSE_OBJECTS": "AVG",
                    "DELAY": "AVG",
                    "GOROUTINE": "AVG",
                },
            ),
        ),
        ("APM_CUSTOM_METRIC_SDK_MAPPING_CONFIG", slz.DictField(label="APM自定义指标sdk映射配置", default={})),
        # APM 共享数据源匹配规则配置
        # 按数据源类型（trace/log/…）分组，每个类型下 list 内的 group 为 OR 关系，单 group 内 rules 可通过 connector（AND/OR）组合
        (
            "APM_SHARED_DATASOURCE_RULES",
            slz.DictField(
                label="APM 共享数据源规则配置",
                default={
                    "trace": {
                        "list": [],
                    },
                },
            ),
        ),
        # 表映射关系，用于在 UnifyQuery 数据检索时，路由到灰度表验证功能（比如 Doris 切换）。
        ("UNIFY_QUERY_TABLE_MAPPING_CONFIG", slz.DictField(label="UnifyQuery查询表映射配置", default={})),
        ("SPECIFY_AES_KEY", slz.CharField(label="特别指定的AES使用密钥", default="")),
        ("ENTERPRISE_CODE", slz.CharField(label="企业代号", default="")),
        ("LINUX_GSE_AGENT_PATH", slz.CharField(label="Linux Agent 安装路径", default="/usr/local/gse/")),
        ("LINUX_PLUGIN_DATA_PATH", slz.CharField(label="Linux 数据保存路径", default="/var/lib/gse")),
        ("LINUX_PLUGIN_PID_PATH", slz.CharField(label="Linux PID 文件保存路径", default="/var/run/gse")),
        ("LINUX_PLUGIN_LOG_PATH", slz.CharField(label="Linux 日志保存路径", default="/var/log/gse")),
        ("LINUX_GSE_AGENT_IPC_PATH", slz.CharField(label="Linux IPC 路径", default="/var/run/ipc.state.report")),
        ("WINDOWS_GSE_AGENT_PATH", slz.CharField(label="Windows Agent 安装路径", default="C:\\gse")),
        ("WINDOWS_GSE_AGENT_IPC_PATH", slz.CharField(label="Windows IPC 路径", default="127.0.0.1:47000")),
        ("WECOM_ROBOT_BIZ_WHITE_LIST", slz.ListField(label="分级告警业务白名单", default=[])),
        ("WECOM_ROBOT_ACCOUNT", slz.DictField(label="分级告警企业微信机器人账户", default={})),
        ("WECOM_APP_ACCOUNT", slz.DictField(label="分级告警企业微信应用号账户", default={})),
        ("IS_WECOM_ROBOT_ENABLED", slz.BooleanField(label="是否启用分级机器人告警", default=False)),
        ("MD_SUPPORTED_NOTICE_WAYS", slz.ListField(label="支持MD的通知方式列表", default=["wxwork-bot"])),
        ("BK_DATA_PLAN_ID_INTELLIGENT_DETECTION", slz.IntegerField(label="ai设置单指标异常检测默认plan id", default=0)),
        (
            "BK_DATA_PLAN_ID_MULTIVARIATE_ANOMALY_DETECTION",
            slz.IntegerField(label="ai设置多指标异常检测默认plan id", default=0),
        ),
        (
            "BK_DATA_PLAN_ID_METRIC_RECOMMENDATION",
            slz.IntegerField(label="指标推荐默认plan id", default=0),
        ),
        ("BK_DATA_PLAN_ID_HOST_ANOMALY_DETECTION", slz.IntegerField(label="计算平台主机异常检测方案ID", default=0)),
        (
            "BK_DATA_MULTIVARIATE_HOST_RT_ID",
            slz.CharField(
                label="多指标异常检测通用flow结果输出表",
                default=f"2_{settings.BKAPP_DEPLOY_PLATFORM}_host_multivariate",
            ),
        ),
        (
            "BK_DATA_MULTIVARIATE_HOST_MIDDLE_SUFFIX",
            slz.IntegerField(label="多指标异常检测业务FLOW检测表后缀", default="multivariate_detection"),
        ),
        (
            "BK_DATA_ROBOT_LINK_LIST",
            slz.ListField(
                label="机器人默认跳转链接列表",
                default=[
                    {
                        "link": "https://bk.tencent.com/docs/document/7.0/248/40001",
                        "name": "产品白皮书",
                        "icon_name": "icon-bangzhuzhongxin",
                    }
                ],
            ),
        ),
        ("WECOM_ROBOT_CONTENT_LENGTH", slz.IntegerField(label="分级机器人内容最大长度（0表示不限制）", default=0)),
        ("OPTZ_FAKE_EVENT_BIZ_IDS", slz.ListField(label="启用进程端口，ping不可达优化的业务ID列表", default=[])),
        ("ACCESS_DATA_TIME_DELAY", slz.IntegerField(label="access数据拉取延迟时间(s)", default=10)),
        ("ACCESS_LATENCY_INTERVAL_FACTOR", slz.IntegerField(label="access数据源延迟上报周期因子", default=1)),
        ("ACCESS_LATENCY_THRESHOLD_CONSTANT", slz.IntegerField(label="access数据源延迟上报常量阈值", default=180)),
        ("ACCESS_DETECT_MERGE_STRATEGY_IDS", slz.ListField(label="access合并detect策略列表", default=[])),
        ("ENABLE_DETECT_INLINE_TRIGGER", slz.BooleanField(label="Detect完成后是否同步执行Trigger", default=True)),
        ("ENABLE_EVENT_INLINE_TRIGGER", slz.BooleanField(label="Event完成后是否同步执行Trigger", default=True)),
        (
            "EVENT_INLINE_TRIGGER_MAX_CONCURRENCY_PER_ITEM",
            slz.IntegerField(label="单Event策略项内联Trigger最大并发", default=1, min_value=1),
        ),
        ("KAFKA_AUTO_COMMIT", slz.BooleanField(label="kafka是否自动提交", default=True)),
        ("MAX_BUILD_EVENT_NUMBER", slz.IntegerField(label="单次告警生成任务处理的event数量", default=0)),
        ("HOST_DYNAMIC_FIELDS", slz.ListField(label="主机动态属性", default=[])),
        ("METRIC_CACHE_TASK_PERIOD", slz.IntegerField(label="指标缓存任务周期(min)", default=10)),
        ("LAST_MIGRATE_VERSION", slz.CharField(label="最后一次迁移版本", default="")),
        ("GSE_MANAGERS", slz.ListField(label="GSE平台管理员", default=[])),
        ("OFFICIAL_PLUGINS_MANAGERS", slz.ListField(label="官方插件管理员", default=[])),
        (
            "HEADER_FOOTER_CONFIG",
            slz.JSONField(
                label="header footer 配置",
                default={
                    "header": [{"zh-cn": "监控平台 | 腾讯蓝鲸智云", "en": "Monitor | Tencent BlueKing"}],
                    "footer": [
                        {
                            "zh-cn": [
                                {
                                    "text": "技术支持",
                                    "link": "https://wpa1.qq.com/KziXGWJs?_type=wpa&qidian=true",
                                },
                                {"text": "社区论坛", "link": "https://bk.tencent.com/s-mart/community/"},
                                {"text": "产品官网", "link": "https://bk.tencent.com/index/"},
                            ],
                            "en": [
                                {
                                    "text": "Support",
                                    "link": "http://wpa.b.qq.com/cgi/wpa.php?"
                                    "ln=1&key=XzgwMDgwMjAwMV80NDMwOTZfODAwODAyMDAxXzJf",
                                },
                                {"text": "Forum", "link": "https://bk.tencent.com/s-mart/community"},
                                {"text": "Official", "link": "https://bk.tencent.com/"},
                            ],
                        }
                    ],
                    "copyright": "Copyright © 2012-{current_year} Tencent BlueKing. All Rights Reserved. ",
                },
            ),
        ),
        ("SHOW_REALTIME_STRATEGY", slz.BooleanField(label="是否默认展示策略模块实时功能", default=False)),
        ("BKDATA_CMDB_LEVEL_TABLES", slz.ListField(label="数据平台CMDB聚合表", default=[])),
        ("MAX_TASK_PROCESS_NUM", slz.IntegerField(label="后台任务多进程并行数量", default=1)),
        ("MAIL_REPORT_FULL_PAGE_WAIT_TIME", slz.IntegerField(label="邮件报表整屏渲染等待时间", default=60)),
        ("KUBERNETES_CMDB_ENRICH_BIZ_WHITE_LIST", slz.ListField(label="容器关联关系丰富业务白名单", default=[])),
        ("IS_RESTRICT_DS_BELONG_SPACE", slz.BooleanField(label="是否限制数据源归属具体空间", default=True)),
        ("MAX_FIELD_PAGE_SIZE", slz.IntegerField(label="最大的指标分片页查询的大小", default=1000)),
        ("BKPAAS_AUTHORIZED_DATA_ID_LIST", slz.ListField(label="需要授权的 PaaS 创建的数据源 ID", default=[])),
        ("ACCESS_DBM_RT_SPACE_UID", slz.ListField(label="访问 dbm 结果表的空间 UID", default=[])),
        ("BLOCK_SPACE_RULE", slz.CharField(label="用户名规则【屏蔽空间信息】", default="")),
        ("INNER_COLLOCTOR_HOST", slz.CharField(label="collector内网域名", default="")),
        ("OUTER_COLLOCTOR_HOST", slz.CharField(label="collector外网域名", default="")),
        ("ES_SERIAL_CLUSTER_LIST", slz.ListField(label="ES 串行集群列表", default=[])),
        ("ES_CLUSTER_BLACKLIST", slz.ListField(label="ES 黑名单集群列表", default=[])),
        ("ENABLE_V2_ROTATION_ES_CLUSTER_IDS", slz.ListField(label="启用新版索引轮转的ES集群ID列表", default=[])),
        (
            "SYNC_BKBASE_META_BLACK_BIZ_ID_LIST",
            slz.ListField(label="同步计算平台RT元信息时的黑名单业务ID列表", default=[]),
        ),
        ("ENABLE_BKBASE_RESULT_TABLE_V4", slz.BooleanField(label="使用 BKBase v4 查询结果表列表及详情", default=False)),
        ("ENABLE_SYNC_BKBASE_META_TASK", slz.BooleanField(label="是否开启计算平台RT元信息同步任务", default=False)),
        (
            "SYNC_BKBASE_META_SUPPORTED_STORAGE_TYPES",
            slz.ListField(label="同步计算平台RT元信息时支持的存储类型", default=["mysql", "tspider", "hdfs"]),
        ),
        (
            "SYNC_BKBASE_META_BIZ_BATCH_SIZE",
            slz.IntegerField(label="同步计算平台RT元信息时的单轮拉取业务ID个数", default=10),
        ),
        (
            "BKDATA_USE_UNIFY_QUERY_GRAY_BIZ_LIST",
            slz.ListField(label="UNIFY-QUERY支持bkdata查询灰度业务列表", default=[]),
        ),
        (
            "BCS_DATA_CONVERGENCE_CONFIG",
            slz.JSONField(
                label="BCS 数据合流配置", default={"is_enabled": False, "k8s_metric_rt": "", "custom_metric_rt": ""}
            ),
        ),
        (
            "BCS_RULE_PATH_MIGRATIONS",
            slz.DictField(label="BCS 全量导入规则改名（旧相对路径到新相对路径）", default={}),
        ),
        ("SINGLE_VM_SPACE_ID_LIST", slz.ListField(label="使用独立VM集群的空间ID列表", default=[])),
        (
            "ALWAYS_RUNNING_FAKE_BCS_CLUSTER_ID_LIST",
            slz.ListField(label="特殊的不会被置为删除状态的BCS集群列表", default=[]),
        ),
        (
            "SPECIAL_RT_ROUTE_ALIAS_RESULT_TABLE_LIST",
            slz.ListField(label="使用RT中的路由过滤别名的结果表列表", default=[]),
        ),
        ("BKCI_SPACE_ACCESS_PLUGIN_LIST", slz.ListField(label="蓝盾空间允许访问的插件列表", default=[])),
        ("KAFKA_TAIL_API_RETRY_TIMES", slz.IntegerField(label="Kafka采样接口重试次数", default=3)),
        ("KAFKA_TAIL_API_RETRY_INTERVAL_SECONDS", slz.IntegerField(label="Kafka采样接口超时时间(秒)", default=2)),
        ("KAFKA_TAIL_API_TIMEOUT_SECONDS", slz.IntegerField(label="Kafka采样接口Consumer超时时间(秒)", default=1000)),
        (
            "DEFAULT_VM_DATA_LINK_NAMESPACE",
            slz.CharField(label="创建计算平台链路资源所属的命名空间", default="bkmonitor"),
        ),
        ("BKBASE_REDIS_PATTERN", slz.CharField(label="计算平台Redis监听模式", default="databus_v4_dataid")),
        ("BKBASE_REDIS_SCAN_COUNT", slz.IntegerField(label="计算平台Redis单次SCAN数量", default=1000)),
        (
            "BKBASE_REDIS_WATCH_LOCK_RENEWAL_INTERVAL_SECONDS",
            slz.IntegerField(label="Redis Watch锁续约间隔(秒)", default=15),
        ),
        ("BKBASE_REDIS_WATCH_LOCK_EXPIRE_SECONDS", slz.IntegerField(label="Redis Watch锁过期时间(秒)", default=60)),
        (
            "BKBASE_REDIS_TASK_MAX_EXECUTION_TIME_SECONDS",
            slz.IntegerField(label="计算平台Redis任务最大执行时间(秒)", default=600),
        ),
        ("BKBASE_REDIS_RECONNECT_INTERVAL_SECONDS", slz.IntegerField(label="计算平台Redis重连间隔(秒)", default=2)),
        ("BKBASE_REDIS_LOCK_NAME", slz.CharField(label="计算平台Redis锁名称", default="watch_bkbase_meta_redis_lock")),
        ("ENABLE_SYNC_BKBASE_METADATA_TO_DB", slz.BooleanField(label="是否同步bkbase元数据至DB", default=False)),
        (
            "RELATION_V1BETA3_BIZ_ID_WHITE_LIST",
            slz.ListField(label="v1beta3 关联查询业务白名单（含 -1 时为全部业务）", default=[]),
        ),
        (
            "ACCESS_DATA_BATCH_PROCESS_THRESHOLD",
            slz.IntegerField(label="access数据批量处理触发阈值(0为不触发)", default=0),
        ),
        (
            "ACD_SINGLE_TIMESTAMP_STRATEGY_IDS",
            slz.ListField(
                label="按单时间点送检的离群检测策略（仅独立采集组）",
                default=[],
                max_length=8,
            ),
        ),
        ("ACCESS_DATA_BATCH_PROCESS_SIZE", slz.IntegerField(label="access数据批量处理单次处理量", default=50000)),
        ("BASE64_ENCODE_TRIGGER_CHARS", slz.ListField(label="需要base64编码的特殊字符", default=[])),
        ("AIDEV_KNOWLEDGE_BASE_IDS", slz.ListField(label="aidev的知识库ID", default=[])),
        ("AIDEV_AGENT_AI_GENERATING_KEYWORD", slz.CharField(label="AIAgent内容生成关键字", default="生成中")),
        ("OPENCLAW_RECOVERING_BK_BIZ_ID", slz.IntegerField(label="OpenClaw自愈分析业务ID", default=0)),
        ("OPENCLAW_RECOVERING_APM_APP_NAME", slz.CharField(label="OpenClaw自愈分析APM应用名", default="")),
        (
            "OPENCLAW_RECOVERING_TRACE_OWNER_FIELD",
            slz.CharField(label="OpenClaw自愈分析Trace归属字段", default="attributes.agent.session.executor"),
        ),
        (
            "OPENCLAW_RECOVERING_LOG_OWNER_FIELD",
            slz.CharField(label="OpenClaw自愈分析日志归属字段", default="__ext.owner"),
        ),
        (
            "OPENCLAW_RECOVERING_LOG_INDEX_SET_MAP",
            slz.JSONField(
                label="OpenClaw自愈分析日志流索引集映射",
                default={},
            ),
        ),
        ("OPENCLAW_RECOVERING_ADMIN_USERS", slz.ListField(label="OpenClaw自愈分析管理员列表", default=[])),
        (
            "OPENCLAW_RECOVERING_MCP_SERVER_NAME",
            slz.CharField(label="OpenClaw自愈分析MCP服务名", default=""),
        ),
        ("AIDEV_AGENT_MCP_REQUEST_AGENT_CODE", slz.CharField(label="AIAgent请求Agent的代码", default="bkmonitor-mcp")),
        ("AIDEV_AGENT_ENABLE_LANGFUSE", slz.BooleanField(label="是否开启langfuse上报", default=False)),
        ("ENABLE_AI_RENAME", slz.BooleanField(label="是否开启AI RENAME", default=False)),
        (
            "BK_DATA_RECORD_RULE_PROJECT_ID",
            slz.IntegerField(label="监控使用计算平台的预计算流程的公共项目ID", default=1),
        ),
        (
            "RECORD_RULE_V4_CONFIG",
            slz.JSONField(
                label="RecordingRule V4 配置",
                default={"max_sources": 20, "max_rules": 20},
                help_text="max_sources 为单 Flow 去重后的 source 上限，max_rules 为 group 中 rule 条数上限，均为正整数，默认 20。",
            ),
        ),
        ("METADATA_REQUEST_ES_TIMEOUT", slz.JSONField(label="metadata请求ES超时时间", default={"default": 10})),
        ("SKIP_INFLUXDB_TABLE_ID_LIST", slz.BooleanField(label="跳过写入influxdb的结果表列表", default=[])),
        ("ENABLE_UPTIMECHECK_TEST", slz.BooleanField(label="是否开启拨测联通性测试", default=True)),
        ("CHECK_RESULT_TTL_HOURS", slz.CharField(label="检测结果缓存 TTL(小时)", default=1)),
        ("K8S_PLUGIN_COLLECT_CLUSTER_ID", slz.CharField(label="默认K8S插件采集集群ID", default="")),
        ("TENCENT_CLOUD_METRIC_PLUGIN_CONFIG", slz.JSONField(label="腾讯云监控插件配置", default={})),
        ("ENABLED_TARGET_CACHE_BK_BIZ_IDS", slz.ListField(label="启用监控目标缓存的业务ID列表", default=[])),
        ("ES_INDEX_ROTATION_SLEEP_INTERVAL_SECONDS", slz.IntegerField(label="ES索引轮转等待间隔", default=3)),
        ("ES_INDEX_ROTATION_STEP", slz.IntegerField(label="ES索引轮转并发个数", default=50)),
        (
            "ES_INDEX_ROTATION_BATCH_SHADOW_CLUSTER_IDS",
            slz.ListField(label="启用ES索引轮转批量判断旁路对账的集群ID列表", default=[]),
        ),
        (
            "ES_INDEX_ROTATION_BATCH_SKIP_CLUSTER_IDS",
            slz.ListField(label="启用ES索引轮转批量判断跳过的集群ID列表", default=[]),
        ),
        ("ES_STORAGE_OFFSET_HOURS", slz.IntegerField(label="ES采集项整体时间偏移量", default=8)),
        ("METADATA_REQUEST_ES_TIMEOUT_SECONDS", slz.IntegerField(label="Metadata轮转任务请求ES超时时间", default=10)),
        ("HOME_PAGE_ALARM_GRAPH_BIZ_LIMIT", slz.IntegerField(label="首页告警图业务数量限制", default=5)),
        ("HOME_PAGE_ALARM_GRAPH_LIMIT", slz.IntegerField(label="首页告警图图表数量限制", default=10)),
        ("INITIALIZED_TENANT_LIST", slz.ListField(label="已经初始化的租户列表", default=["system"])),
        # RUM 配置
        (
            "RUM_REPORT_ENDPOINTS",
            slz.JSONField(label=_("RUM 浏览器上报地址列表（endpoint 为根地址，alias 为别名，首项优先）"), default=[]),
        ),
        ("RUM_KAFKA_CLUSTER_ID", slz.IntegerField(label="RUM默认Kafka集群ID", default=None, allow_null=True)),
        ("RUM_ELASTICSEARCH_CLUSTER_ID", slz.IntegerField(label="RUM默认ES集群ID", default=None, allow_null=True)),
        ("RUM_APP_DEFAULT_ES_STORAGE_CLUSTER", slz.IntegerField(label="RUM应用默认集群ID", default=-1)),
        ("RUM_APP_DEFAULT_ES_RETENTION", slz.IntegerField(label="RUM应用默认过期时间", default=7)),
        ("RUM_APP_DEFAULT_ES_SLICE_LIMIT", slz.IntegerField(label="RUM应用ES索引集默认切分大小", default=100)),
        ("RUM_APP_DEFAULT_ES_REPLICAS", slz.IntegerField(label="RUM应用默认副本数", default=0)),
        ("RUM_APP_DEFAULT_ES_SHARDS", slz.IntegerField(label="RUM应用默认索引分片数", default=3)),
        ("COLLECTING_UPGRADE_WITH_UPDATE_BIZ", slz.ListField(label="采集升级使用订阅更新模式的业务列表", default=[0])),
        ("EXCLUDE_WORKER_TASKS", slz.ListField(label="排除特定的worker任务(需要重启alarm-beat生效)", default=[])),
        (
            "NEW_ENV_BIZ_BLACK_LIST",
            slz.ListField(label="新环境业务黑名单业务ID列表", default=[]),
        ),
        (
            "NEW_ENV_BIZ_WHITE_LIST",
            slz.ListField(label="新环境业务白名单业务ID列表", default=[]),
        ),
        (
            "NEW_ENV_CLUSTER_BLACK_LIST",
            slz.ListField(label="新环境集群黑名单业务ID列表", default=[]),
        ),
        (
            "NEW_ENV_CLUSTER_WHITE_LIST",
            slz.ListField(label="新环境集群白名单业务ID列表", default=[]),
        ),
        (
            "ALARM_CACHE_REFRESH_BIZ_CONCURRENT",
            slz.IntegerField(label="告警缓存刷新任务的业务并发度", default=3),
        ),
        # === 运营数据(operation) MCP 环境相关配置 ===
        ("OPERATION_MCP_ENV", slz.CharField(label="运营MCP当前环境标识(bkte/bkop/sg)", default="")),
        (
            "OPERATION_MCP_FRONTEND_EVENT_TABLE",
            slz.CharField(label="运营MCP前端埋点事件bkdata结果表", default=""),
        ),
        (
            "OPERATION_MCP_FRONTEND_EVENT_TARGET",
            slz.CharField(label="运营MCP前端埋点事件target取值", default=""),
        ),
        (
            "OPERATION_MCP_LOG_QUERY_API_PROMQL",
            slz.CharField(label="运营MCP日志查询量(API)PromQL", default=""),
        ),
        (
            "OPERATION_MCP_DORIS_STORAGE_PROMQL",
            slz.JSONField(label="运营MCP doris存储量PromQL(按环境, 形如{bkte:.., sg:..})", default={}),
        ),
        (
            "OPERATION_MCP_PLATFORM_BIZ_ID",
            slz.IntegerField(label="运营MCP平台统计指标所在业务ID", default=0),
        ),
        (
            "OPERATION_MCP_STAT_BIZ_IDS",
            slz.JSONField(label="运营MCP按指标族的统计业务ID(形如{default:id,logbeat:id})", default={}),
        ),
        # ------------------------------------------------------------------
        # Runtime read mode only. It must not control provider loading or dual writes.
        # Explicit BKAPP_IAM_PERMISSION_MODE overrides this configuration-center value.
        (
            "BK_IAM_PERMISSION_MODE",
            slz.ChoiceField(label="IAM鉴权模式", choices=["v3", "v4", "union"], default="v3"),
        ),
    ]
)

# ！！！注意！！！
# 上面高级配置定义， 不提供用户配置页面， 所以 label 不要标记！不要标记！不要标记！


STANDARD_CONFIGS = OrderedDict(
    [
        ("ENABLE_PING_ALARM", slz.BooleanField(label=_("全局 Ping 告警开关"), default=True)),
        ("ENABLE_AGENT_ALARM", slz.BooleanField(label=_("全局 Agent失联 告警开关"), default=True)),
        ("ALARM_MOBILE_NOTICE_WAY", slz.ListField(label=_("移动端告警的通知渠道"), default=[])),
        ("ALARM_MOBILE_URL", slz.CharField(label=_("移动端告警访问链接"), default="")),
        (
            "FILE_SYSTEM_TYPE_IGNORE",
            slz.ListField(
                label=_("全局磁盘类型屏蔽配置"),
                default=["iso9660", "tmpfs", "udf"],
                help_text=_("可通过该配置屏蔽指定类型的磁盘的告警"),
            ),
        ),
        (
            "GRAPH_WATERMARK",
            slz.BooleanField(
                label=_("显示图表水印"), default=True, help_text=_("开启后，页面上的数据图表将带上当前用户名的水印")
            ),
        ),
        ("ENABLED_NOTICE_WAYS", slz.ListField(label=_("告警通知渠道"), default=["weixin", "mail", "sms", "voice"])),
        (
            "MESSAGE_QUEUE_DSN",
            slz.CharField(
                label=_("告警通知消息队列DSN"),
                default="",
                allow_blank=True,
                help_text=_(
                    '例如 "redis://:${passowrd}@${host}:${port}/${db}/${key}" ，注意用户名和密码需要进行 urlencode'
                ),
            ),
        ),
        (
            "TS_DATA_SAVED_DAYS",
            slz.IntegerField(
                label=_("监控采集数据保存天数"),
                default=30,
                min_value=1,
                help_text=_("采集上报数据在influxdb的保留天数，超出保留天数的将被清理。数值越大对存储资源要求越高"),
            ),
        ),
        (
            "MESSAGE_QUEUE_MAX_LENGTH",
            slz.IntegerField(
                label=_("通知消息队列长度上限"),
                default=0,
                help_text=_("若队列长度超出该值，则丢弃旧消息。值为 0 代表无长度限制"),
            ),
        ),
        ("IS_AUTO_DEPLOY_CUSTOM_REPORT_SERVER", slz.BooleanField(label=_("是否自动部署自定义上报服务"), default=False)),
        ("CUSTOM_REPORT_DEFAULT_PROXY_IP", slz.ListField(label=_("自定义上报默认服务器"), default=[])),
        ("CUSTOM_REPORT_DEFAULT_PROXY_DOMAIN", slz.ListField(label=_("自定义上报默认服务器(域名显示)"), default=[])),
        ("CUSTOM_REPORT_DEFAULT_DEPLOY_CLUSTER", slz.ListField(label=_("自定义上报默认部署K8S集群"), default=[])),
        (
            "CUSTOM_REPORT_ENDPOINTS",
            slz.JSONField(
                label=_("集群内上报服务配置"),
                default=[
                    {"endpoint": "bkm-collector.bkmonitor-operator", "alias": "集群内服务"},
                ],
            ),
        ),
        (
            "CUSTOM_REPORT_K8S_SECRETS_CONFIG",
            slz.DictField(label=_("自定义上报K8S集群中 Secrets 分配逻辑"), default={}),
        ),
        ("PING_SERVER_TARGET_NUMBER_LIMIT", slz.IntegerField(label=_("单台机器Ping采集目标数量限制"), default=6000)),
        (
            "MAX_AVAILABLE_DURATION_LIMIT",
            slz.IntegerField(label=_("拨测任务最大超时限制(ms)"), default=60000, min_value=1000),
        ),
        (
            "HOST_DISABLE_MONITOR_STATES",
            slz.ListField(label=_("主机不监控字段列表"), default=[_("备用机"), _("测试中"), _("故障中")]),
        ),
        (
            "HOST_DISABLE_NOTICE_STATES",
            slz.ListField(label=_("主机不告警字段列表"), default=[_("运营中[无告警]"), _("开发中[无告警]")]),
        ),
        (
            "OS_GLOBAL_SWITCH",
            slz.MultipleChoiceField(
                label=_("操作系统全局开关"),
                default=["linux", "windows", "linux_aarch64"],
                choices=(
                    ("linux", "Linux"),
                    ("windows", "Windows"),
                    ("aix", "AIX"),
                    ("linux_aarch64", "Linux_aarch64"),
                ),
            ),
        ),
        ("IS_ALLOW_ALL_CMDB_LEVEL", slz.BooleanField(label=_("是否允许所有数据源配置CMDB聚合"), default=False)),
        ("ES_RETAIN_INVALID_ALIAS", slz.BooleanField(label=_("当 ES 存在不合法别名时，是否保留该索引"), default=True)),
        ("DEMO_BIZ_ID", slz.IntegerField(label=_("Demo业务ID"), default=0)),
        ("DEMO_BIZ_WRITE_PERMISSION", slz.BooleanField(label=_("Demo业务写权限"), default=False)),
        ("DEMO_BIZ_APPLY", slz.CharField(label=_("业务接入链接"), default="", allow_blank=True)),
        ("ECOSYSTEM_REPOSITORY_URL", slz.CharField(label=_("接入样例代码仓库"), default="", allow_blank=True)),
        # 区别于 ECOSYSTEM_REPOSITORY_URL，每个 Git 对代码路径定义不同，同时可以控制展示分支
        ("ECOSYSTEM_CODE_ROOT_URL", slz.CharField(label=_("接入样例代码根 URL"), default="", allow_blank=True)),
        ("APM_ACCESS_URL", slz.CharField(label=_("APM接入链接"), default="", allow_blank=True)),
        ("APM_DATA_PUSH_URL", slz.CharField(label=_("APM数据上报链接汇总"), default="", allow_blank=True)),
        ("APM_BEST_PRACTICE_URL", slz.CharField(label=_("APM最佳实践链接"), default="", allow_blank=True)),
        ("APM_METRIC_DESCRIPTION_URL", slz.CharField(label=_("APM指标说明"), default="", allow_blank=True)),
        ("APM_FUNC_INTRODUCTION_URL", slz.CharField(label=_("APM产品白皮书"), default="", allow_blank=True)),
        ("APM_APDEX_T_VALUE", slz.IntegerField(label=_("APM平台apdex_t默认配置"), default=800)),
        ("APM_SAMPLING_PERCENTAGE", slz.IntegerField(label=_("APM中默认采样比例"), default=100)),
        ("APM_APP_QPS", slz.IntegerField(label=_("APM中应用默认QPS"), default=500)),
        (
            "APM_FIELD_NORMALIZER_ENABLED",
            slz.BooleanField(label=_("是否下发平台级别字段标准化配置"), default=True),
        ),
        ("APM_CUSTOM_EVENT_REPORT_CONFIG", slz.DictField(label=_("APM事件上报配置"), default={})),
        ("APM_TRACE_DIAGRAM_CONFIG", slz.DictField(label=_("APM Trace 检索图表配置"), default={})),
        ("APM_DORIS_STORAGE_CONFIG", slz.DictField(label=_("APM Doris 存储配置"), default={})),
        ("APM_PROFILE_V4_BIZ_WHITE_LIST", slz.ListField(label=_("APM Profile V4 链路业务白名单"), default=[])),
        (
            "APM_PROFILING_DEFAULT_USE_BKDATA_V4",
            slz.BooleanField(label=_("APM Profiling 默认使用 BKData V4 链路"), default=False),
        ),
        (
            "APM_PROFILE_V4_DORIS_BINDING_CLUSTER",
            slz.CharField(label=_("APM Profile V4 DorisBinding 存储集群名称"), default="", allow_blank=True),
        ),
        ("APM_PROFILING_ENABLED_APPS", slz.DictField(label=_("APM Profiling 开启应用白名单"), default={})),
        ("APM_PROFILING_ENABLED", slz.BooleanField(label=_("APM Profiling 开启功能"), default=False)),
        ("APM_EBPF_ENABLED", slz.BooleanField(label=_("APM 前端是否开启EBPF功能"), default=False)),
        ("APM_TRPC_ENABLED", slz.BooleanField(label=_("APM 是否针对TRPC有特殊配置"), default=False)),
        (
            "APM_TRPC_APPS",
            slz.DictField(label=_("APM TRPC 应用标记（应用列表包含 * 时表示整业务）"), default={}),
        ),
        ("APM_APP_STORAGE_ROUTES", slz.ListField(label=_("APM 应用存储路由"), default=[])),
        (
            "APM_RESOURCE_FILTER_METRICS_ENABLED_APPS",
            slz.DictField(label=_("APM metrics维度补充功能应用白名单"), default={}),
        ),
        (
            "APM_RESOURCE_FILTER_LOGS_ENABLED_APPS",
            slz.DictField(label=_("APM logs维度补充功能应用白名单"), default={}),
        ),
        (
            "APM_CROSS_APP_TRACE_SEARCH_SCOPE_WHITE_LIST",
            slz.ListField(label=_("APM 跨应用 Trace 检索数据源域白名单"), default=[]),
        ),
        (
            "APM_BMW_DEPLOY_BIZ_ID",
            slz.IntegerField(label=_("APM BMW 模块部署集群所属的业务 ID(用来查询指标)"), default=0),
        ),
        ("APM_CREATE_VIRTUAL_METRIC_ENABLED_BK_BIZ_ID", slz.ListField(label=_("APM 创建虚拟指标业务列表"), default=[])),
        ("APM_BMW_TASK_QUEUES", slz.ListField(label=_("APM BMW 任务能够使用的队列名称"), default=["apm-01"])),
        (
            "APM_BMW_TASK_CRON_DRY_RUN",
            slz.BooleanField(label=_("APM BMW 预计算任务定时分派空跑(跳过分派，不下发/删除任务)"), default=False),
        ),
        ("PER_ROUND_SPAN_MAX_SIZE", slz.IntegerField(label=_("拓扑发现允许的最大 Span 数量"), default=1000)),
        ("WXWORK_BOT_NAME", slz.CharField(label=_("蓝鲸监控机器人名称"), default="BK-Monitor", allow_blank=True)),
        ("WXWORK_BOT_SEND_IMAGE", slz.BooleanField(label=_("蓝鲸监控机器人发送图片"), default=True)),
        ("COLLECTING_CONFIG_FILE_MAXSIZE", slz.IntegerField(label=_("采集配置文件参数最大值(M)"), default=2)),
        (
            "UNIFY_QUERY_URL",
            slz.CharField(
                label=_("统一查询模块地址(后台自动刷新)"),
                default="http://unify-query.bkmonitorv3.service.consul:10205/",
            ),
        ),
        (
            "INFLUXDB_DEFAULT_PROXY_CLUSTER_NAME",
            slz.CharField(label=_("influxdb proxy默认使用集群名"), default="default", allow_blank=False),
        ),
        (
            "INFLUXDB_DEFAULT_PROXY_CLUSTER_NAME_FOR_K8S",
            slz.CharField(label=_("influxdb proxy给k8s默认使用集群名"), default="default", allow_blank=False),
        ),
        (
            "DEFAULT_TRANSFER_CLUSTER_ID",
            slz.CharField(label=_("默认Transfer集群ID"), default="default", allow_blank=False),
        ),
        (
            "TRANSFER_BUILTIN_CLUSTER_ID",
            slz.CharField(
                label=_("Transfer内置的集群ID，不需要在页面展示(多个以逗号分隔)"), default="", allow_blank=True
            ),
        ),
        (
            "DEFAULT_TRANSFER_CLUSTER_ID_FOR_K8S",
            slz.CharField(label=_("默认容器监控使用的Transfer集群ID"), default="default", allow_blank=False),
        ),
        ("TRANSFER_ALLOW_MAX_OFFSET_DELTA", slz.CharField(label=_("transfer消费kafka的offset告警阈值"), default=10000)),
        ("TRANSFER_CONSUMER_GROUP_ID", slz.CharField(label=_("transfer默认消费组"), default="bkmonitorv3_transfer")),
        # 订阅报表相关配置
        ("MAIL_REPORT_BIZ", slz.CharField(label=_("订阅报表默认业务ID(为0时关闭)"), default="0")),
        ("MAIL_REPORT_ALL_BIZ_USERNAMES", slz.ListField(label=_("全业务订阅报表接收人"), default=[])),
        ("MONITOR_MANAGERS", slz.ListField(label=_("监控平台管理员"), default=[])),
        ("DISABLE_BIZ_ID", slz.ListField(label=_("业务黑名单"), default=[])),
        ("NOTICE_TITLE", slz.CharField(label=_("告警通知标题"), default="蓝鲸监控")),
        (
            "DEFAULT_KAFKA_STORAGE_CLUSTER_ID",
            slz.CharField(label=_("默认 kafka 存储集群ID"), default=None, allow_null=True),
        ),
        (
            "SCENE_DEFAULT_STORAGE_CLUSTERS",
            slz.DictField(
                label=_("场景默认存储集群（租户 -> 场景 -> 存储类型 -> 集群ID）"),
                default={},
            ),
        ),
        ("BCS_KAFKA_STORAGE_CLUSTER_ID", slz.CharField(label=_("BCS kafka 存储集群ID"), default=None, allow_null=True)),
        (
            "BCS_CUSTOM_EVENT_STORAGE_CLUSTER_ID",
            slz.CharField(label=_("自定义上报存储集群ID"), default=None, allow_null=True),
        ),
        (
            "ENABLE_METADATA_DOWNSAMPLE_BY_BKDATA",
            slz.BooleanField(label=_("是否启用计算平台处理influxdb降精度流程"), default=False),
        ),
        (
            "ENABLE_UNIFY_QUERY_DOWNSAMPLE_BY_BKDATA",
            slz.BooleanField(label=_("是否启用unify-query查询计算平台降精度数据"), default=False),
        ),
        ("FTA_ES_SLICE_SIZE", slz.IntegerField(label=_("自愈ES分裂索引的大小(G)"), default=50)),
        ("FTA_ES_RETENTION", slz.IntegerField(label=_("自愈ES数据保留时间"), default=365)),
        ("DOUBLE_CHECK_SUM_STRATEGY_IDS", slz.ListField(label=_("适用 SUM 聚合方法二次确认的策略ID列表"), default=[])),
        ("SMS_CONTENT_LENGTH", slz.IntegerField(label=_("发送短信内容最大长度（0表示不限制）"), default=0)),
        (
            "SMS_NOTICE_TEMPLATE_MODE",
            slz.ChoiceField(
                label=_("短信文案模式"),
                choices=[("legacy", _("原文案")), ("standard", _("标准文案"))],
                default=settings.SMS_NOTICE_TEMPLATE_MODE,
            ),
        ),
        ("IS_ACCESS_BK_DATA", slz.BooleanField(label=_("是否开启与计算平台的功能对接"), default=False)),
        (
            "IS_MIGRATE_AIOPS_STRATEGY",
            slz.BooleanField(label=_("是否已经把AIOPS算法方案配置迁移到监控平台"), default=False),
        ),
        ("BCS_CLUSTER_BK_ENV_LABEL", slz.CharField(label=_("BCS 集群配置来源标签"), default="")),
        # IPv6相关配置
        ("IPV6_SUPPORT_BIZ_LIST", slz.ListField(label=_("支持ipv6的业务列表"), default=[])),
        (
            "HOST_DISPLAY_FIELDS",
            slz.ListField(label=_("主机展示字段"), default=["bk_host_innerip", "bk_host_name", "bk_host_innerip_v6"]),
        ),
        (
            "HOST_VIEW_DISPLAY_FIELDS",
            slz.ListField(label=_("主机视图展示字段"), default=["display_name", "bk_host_name"]),
        ),
        ("USE_GSE_AGENT_STATUS_NEW_API", slz.BooleanField(label=_("是否使用新的gse agent状态接口"), default=True)),
        (
            "UPTIMECHECK_OUTPUT_FIELDS",
            slz.ListField(label=_("拨测默认输出字段"), default=["bk_host_innerip", "bk_host_innerip_v6"]),
        ),
        ("IS_SUBSCRIPTION_ENABLED", slz.BooleanField(label="是否开启采集订阅巡检功能", default=True)),
        # K8S新版灰度配置
        ("K8S_V2_BIZ_LIST", slz.ListField(label=_("K8S新版灰度配置"), default=[])),
        # APM UnifyQuery 查询业务黑名单，在此列表内的业务，检索能力不切换到 UnifyQuery。
        ("APM_UNIFY_QUERY_BLACK_BIZ_LIST", slz.ListField(label=_("APM UnifyQuery 查询业务黑名单"), default=[])),
        # 事件 UnifyQuery 查询业务黑名单，在此列表内的业务，检索能力不切换到 UnifyQuery。
        ("EVENT_UNIFY_QUERY_BLACK_BIZ_LIST", slz.ListField(label=_("事件 UnifyQuery 查询业务黑名单"), default=[])),
        # APM 调用分析启用全局指标的应用列表，在此列表内的应用，调用分析将使用带 data_label（APM）的全局指标进行出图。
        # 背景：APM 策略模板基于「查询模板」能力进行开发，查询模板定义指标查询、计算方式来固化部分通用计算场景，
        # 为避免模板管理复杂度及保障导入导出、仪表盘配置、asCode 等的易用性，使用 data_label 屏蔽原有指标表名带「应用名」所带来的差异性。
        # 为了得到更准确的告警关联，需要和策略模板保持一致，使用全局指标进行出图，全局指标依赖 bk-collector 新版本，
        # 考虑到升级节奏问题，提供该配置项进行灰度控制。
        (
            "APM_RPC_GLOBAL_METRIC_ENABLE_APP_LIST",
            slz.ListField(label=_("APM 调用分析启用全局指标的应用列表"), default=[]),
        ),
        # 文档链接配置
        ("DOC_LINK_MAPPING", slz.DictField(label=_("文档链接配置"), default={})),
        # 自定义事件休眠开关
        ("ENABLE_CUSTOM_EVENT_SLEEP", slz.BooleanField(label=_("是否开启自定义事件休眠"), default=False)),
        # 事件中心AIOps功能灰度业务列表
        ("ENABLE_AIOPS_EVENT_CENTER_BIZ_LIST", slz.ListField(label=_("事件中心AIOps功能灰度业务列表"), default=[])),
        # APM 按服务缓存指标的灰度应用列表，格式：["业务ID-应用名1", "业务ID-应用名2"]
        ("APM_SERVICE_CACHE_APPLICATIONS", slz.ListField(label=_("APM 按服务缓存指标的灰度应用列表"), default=[])),
        # 企业微信模块化（layouts）消息通知灰度业务列表
        ("WECOM_LAYOUTS_BIZ_LIST", slz.ListField(label=_("企业微信模块化消息通知灰度业务列表"), default=[])),
        # 是否默认开启 APM 指标维度分组接入
        (
            "APM_METRIC_GROUP_DIMENSIONS_ENABLED",
            slz.BooleanField(label=_("是否默认开启 APM 指标维度分组接入"), default=False),
        ),
        # metric_group_dimensions 分组配置白名单，格式：["业务ID-应用名1", "业务ID-应用名2"]
        (
            "APM_METRIC_GROUP_DIMENSIONS_WHITELIST",
            slz.ListField(
                label=_("允许 APM 配置指标分组维度的白名单，支持业务ID(整业务)或'业务ID-应用名'(单应用)格式"),
                default=[],
            ),
        ),
        # APM 自定义指标 V2 开启的白名单，格式：["2"](整业务) 或 ["2-app_name"](单应用)
        (
            "APM_CUSTOM_METRIC_V2_ENABLED_LIST",
            slz.ListField(
                label=_("APM 自定义指标 V2 开启的白名单，支持业务ID(整业务)或'业务ID-应用名'(单应用)格式"), default=[]
            ),
        ),
        # RUM
        (
            "RUM_GUIDE_URLS",
            slz.DictField(label=_("RUM 文档链接"), default={"access_url": "", "func_introduction": ""}),
        ),
        # RUM新版灰度配置
        ("RUM_BIZ_LIST", slz.ListField(label=_("RUM 新版灰度配置"), default=[])),
        # Profiling 主动采集下发的 bkmonitorbeat 插件版本
        ("ACTIVE_PROFILING_PLUGIN_VERSION", slz.CharField(label=_("Profiling 主动采集插件版本"), default="latest")),
        # LLM 观测灰度业务列表
        ("LLM_BIZ_LIST", slz.ListField(label=_("LLM 观测灰度业务列表"), default=[])),
    ]
)

GLOBAL_CONFIGS = list(ADVANCED_OPTIONS.keys()) + list(STANDARD_CONFIGS.keys())


def init_or_update_global_config(GlobalConfig):
    for config_key in GLOBAL_CONFIGS:
        if config_key in ADVANCED_OPTIONS:
            serializer = ADVANCED_OPTIONS[config_key]
            is_advanced = True
        elif config_key in STANDARD_CONFIGS:
            serializer = STANDARD_CONFIGS[config_key]
            is_advanced = False
        else:
            continue

        should_save = False

        try:
            config = GlobalConfig.objects.get(key=config_key)
        except GlobalConfig.DoesNotExist:
            config = GlobalConfig(
                key=config_key,
                value=serializer.default,
                is_advanced=is_advanced,
                is_internal=True,
            )
            should_save = True

        # 减少不必要的保存
        if config.description != serializer.label:
            config.description = serializer.label
            should_save = True

        data_type = serializer.__class__.__name__.replace("Field", "")
        if config.data_type != data_type:
            config.data_type = data_type
            should_save = True

        if config.options != serializer._kwargs:
            config.options = serializer._kwargs
            should_save = True

        # 更新配置是否为高级配置
        if config.is_advanced != is_advanced:
            config.is_advanced = is_advanced
            should_save = True

        if should_save:
            config.save()


def run(apps, *args):
    GlobalConfig = apps.get_model("bkmonitor.GlobalConfig")
    try:
        init_or_update_global_config(GlobalConfig)
    except DatabaseError:
        pass

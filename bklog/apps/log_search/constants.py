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

import re
from enum import Enum

from django.apps import apps
from django.conf import settings
from django.utils.translation import gettext_lazy as _

from apps.log_databus.constants import (
    ETL_DELIMITER_DELETE,
    ETL_DELIMITER_END,
    ETL_DELIMITER_IGNORE,
    CollectStatus,
    Environment,
    ContainerCollectorType,
)
from apps.log_search.exceptions import (
    ESQuerySyntaxException,
    FieldNoMappingException,
    HighlightException,
    UnsupportedOperationException,
    QueryServerUnavailableException,
    IndexMappingEmptyException,
    TooManyBucketsException,
    ParseDateFieldException,
)
from apps.utils import ChoicesEnum
from apps.utils.custom_report import render_otlp_report_config
from bkm_space.define import SpaceTypeEnum


class InnerTag(ChoicesEnum):
    TRACE = "trace"
    RESTORING = "restoring"
    RESTORED = "restored"
    NO_DATA = "no_data"
    HAVE_DELAY = "have_delay"
    BKDATA = "bkdata"
    BCS = "bcs"
    CLUSTERING = "clustering"
    DORIS = "Doris"

    _choices_labels = (
        (TRACE, _("trace")),
        (RESTORING, _("回溯中")),
        (RESTORED, _("回溯日志")),
        (NO_DATA, _("无数据")),
        (HAVE_DELAY, _("有延迟")),
        (BKDATA, _("计算平台")),
        (BCS, _("BCS")),
        (CLUSTERING, _("数据指纹")),
        (DORIS, _("Doris")),
    )


class TagColor(ChoicesEnum):
    RED = "red"
    YELLOW = "yellow"
    BLUE = "blue"
    GREEN = "green"
    GRAY = "gray"

    _choices_labels = (
        (RED, _("red")),
        (YELLOW, _("yellow")),
        (BLUE, _("blue")),
        (GREEN, _("green")),
        (GRAY, _("gray")),
    )


class SearchScopeEnum(ChoicesEnum):
    """搜索类型枚举"""

    DEFAULT = "default"
    SEARCH_CONTEXT = "search_context"

    _choices_labels = (
        (DEFAULT, _("默认")),
        (SEARCH_CONTEXT, _("上下文检索")),
    )
    _choices_keys = (DEFAULT, SEARCH_CONTEXT)


BIZ_PROPERTY_TYPE_ENUM = "enum"
DEFAULT_TAG_COLOR = TagColor.BLUE
DEFAULT_BK_CLOUD_ID = 0
MAX_RESULT_WINDOW = 10000
MAX_SEARCH_SIZE = 100000
DEFAULT_QUERY_OFFSET = 0
DEFAULT_QUERY_LIMIT = 10000
SCROLL = "1m"
DEFAULT_TIME_FIELD = "dtEventTimeStamp"
DEFAULT_TIME_FIELD_ALIAS_NAME = "utctime"
BK_SUPPLIER_ACCOUNT = "0"
BK_BCS_APP_CODE = "bk_bcs"

RESULT_WINDOW_COST_TIME = 1 / 3
# API请求异常编码
API_RESULT_ERROR_AUTH = "40000"

# 角色组
BK_PROPERTY_GROUP_ROLE = "role"

# cc api find_module_with_relation
MAX_LIST_BIZ_HOSTS_PARAMS_COUNT = 200

# 上下文gseIndex
CONTEXT_GSE_INDEX_SIZE = 10000

# 数据平台异步导出必需字段
BKDATA_ASYNC_FIELDS = ["dtEventTimeStamp", "ip", "gseindex", "_iteration_idx"]
# 数据平台容器类型异步导出必需字段
BKDATA_ASYNC_CONTAINER_FIELDS = ["dtEventTimeStamp", "container_id", "gseindex", "_iteration_idx"]
# 采集异步导出必需字段
LOG_ASYNC_FIELDS = ["dtEventTimeStamp", "serverIp", "gseIndex", "iterationIndex"]
# 获取异步导出目标多少
ASYNC_COUNT_SIZE = 1
# 异步导出最大条数
MAX_ASYNC_COUNT = 2000000
# 快速下载单分片异步导出最大条数
MAX_QUICK_EXPORT_ASYNC_COUNT = 5000000
# 快速下载异步导出最大分片数
MAX_QUICK_EXPORT_ASYNC_SLICE_COUNT = 3
# 异步导出时间
ASYNC_EXPORT_TIME_RANGE = "customized"
# 场景化检索导出任务场景标识
ASYNC_EXPORT_SCENE_ID = "scene"
# 异步导出目录
ASYNC_APP_CODE = settings.APP_CODE.replace("-", "_")
ASYNC_DIR = f"/tmp/{ASYNC_APP_CODE}"
# 异步导出配置名称
FEATURE_ASYNC_EXPORT_COMMON = "feature_async_export"
# 外部版异步导出配置名称
FEATURE_ASYNC_EXPORT_EXTERNAL = "feature_async_export_external"
# 异步导出通知方式
FEATURE_ASYNC_EXPORT_NOTIFY_TYPE = "notify_type"
# 异步导出存储方式
FEATURE_ASYNC_EXPORT_STORAGE_TYPE = "storage_type"
# 异步导出邮件模板名
ASYNC_EXPORT_EMAIL_TEMPLATE = "async_export_email_template"
# 异步导出邮件默认中文模板路径
ASYNC_EXPORT_EMAIL_TEMPLATE_PATH = "templates/email_template/email_template.html"
# 异步导出邮件默认英文模板路径
ASYNC_EXPORT_EMAIL_TEMPLATE_PATH_EN = "templates/email_template/email_template_en.html"
# 异步导出邮件模板名
ASYNC_EXPORT_EMAIL_ERR_TEMPLATE = "async_export_email_err_template"
# 异步导出邮件默认中文模板路径
ASYNC_EXPORT_EMAIL_ERR_TEMPLATE_PATH = "templates/email_template/email_template_err.html"
# 异步导出邮件默认英文模板路径
ASYNC_EXPORT_EMAIL_ERR_TEMPLATE_PATH_EN = "templates/email_template/email_template_err_en.html"
# 异步导出文件过期天数
ASYNC_EXPORT_FILE_EXPIRED_DAYS = 2
# 异步导出链接expired时间 24*60*60
ASYNC_EXPORT_EXPIRED = 86400
HAVE_DATA_ID = "have_data_id"
HAVE_TABLE_ID = "have_table_id"
BKDATA_OPEN = "bkdata"
NOT_CUSTOM = "not_custom"
IGNORE_DISPLAY_CONFIG = "ignore_display_config"
# 异步导出滚动查询超时时间
ASYNC_EXPORT_SCROLL = "5m"

FIND_MODULE_WITH_RELATION_FIELDS = ["bk_module_id", "bk_module_name", "service_template_id"]

COMMON_LOG_INDEX_RE = r"^(v2_)?{}_(?P<datetime>\d+)_(?P<index>\d+)$"
BKDATA_INDEX_RE = r"^{}_\d+$"

MAX_EXPORT_REQUEST_RETRY = 3

ISO_8601_TIME_FORMAT_NAME = "rfc3339"

FILTER_KEY_LIST = ["gettext", "_", "LANGUAGES"]

MAX_GET_ATTENTION_SIZE = 10


class SearchConditionFieldType:
    INTEGER = "integer"
    LONG = "long"
    TEXT = "text"


CHECK_FIELD_LIST = [SearchConditionFieldType.INTEGER, SearchConditionFieldType.LONG]

CHECK_FIELD_MAX_VALUE_MAPPING = {
    SearchConditionFieldType.INTEGER: 2**31 - 1,
    SearchConditionFieldType.LONG: 2**63 - 1,
}

CHECK_FIELD_MIN_VALUE_MAPPING = {
    SearchConditionFieldType.INTEGER: -(2**31),
    SearchConditionFieldType.LONG: -(2**63),
}


# 导出类型
class ExportType:
    ASYNC = "async"
    SYNC = "sync"


# 导出状态
class ExportStatus:
    DOWNLOAD_LOG = "download_log"
    EXPORT_PACKAGE = "export_package"
    EXPORT_UPLOAD = "export_upload"
    SUCCESS = "success"
    FAILED = "failed"
    DOWNLOAD_EXPIRED = "download_expired"
    DATA_EXPIRED = "data_expired"


# 消息模式
class MsgModel:
    NORMAL = "normal"
    ABNORMAL = "abnormal"


# 分片异步导出的检索方式
class ExportSearchType:
    INDEX_SET = "index_set"
    SCENE = "scene"

    CHOICES = (
        (INDEX_SET, "索引集检索"),
        (SCENE, "场景化检索"),
    )


# 分片异步导出任务状态
class ExportJobStatus:
    PENDING = "PENDING"
    PLANNING = "PLANNING"
    READY = "READY"
    RUNNING = "RUNNING"
    FINALIZING = "FINALIZING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    CANCELED = "CANCELED"

    CHOICES = (
        (PENDING, "待规划"),
        (PLANNING, "规划中"),
        (READY, "待调度"),
        (RUNNING, "执行中"),
        (FINALIZING, "生成清单中"),
        (SUCCESS, "成功"),
        (FAILED, "失败"),
        (CANCELED, "已取消"),
    )
    # 仍会占用并发额度的状态
    ACTIVE = [PENDING, PLANNING, READY, RUNNING, FINALIZING]
    TERMINAL = [SUCCESS, FAILED, CANCELED]
    # 发通知的终态：用户主动取消的任务不发
    NOTIFIABLE = [SUCCESS, FAILED]


# 分片状态
class ExportPartStatus:
    WAITING = "WAITING"
    DISPATCHED = "DISPATCHED"
    RUNNING = "RUNNING"
    UPLOADING = "UPLOADING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    SPLIT = "SPLIT"
    CANCELED = "CANCELED"

    CHOICES = (
        (WAITING, "待投递"),
        (DISPATCHED, "已投递"),
        (RUNNING, "执行中"),
        (UPLOADING, "上传中"),
        (SUCCESS, "成功"),
        (FAILED, "失败"),
        (SPLIT, "已细分"),
        (CANCELED, "已取消"),
    )
    # 已开始执行、允许回填结果或推进阶段的运行态
    EXECUTING = [RUNNING, UPLOADING]
    # 已占用 Worker 资源、需要计入侵占额度的状态
    INFLIGHT = [DISPATCHED, RUNNING, UPLOADING]
    # 已细分、由子分片接管的分片：不产出产物、不进清单
    NON_LEAF = [SPLIT]


# 导出计划状态
class ExportPlanStatus:
    PLANNING = "PLANNING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"

    CHOICES = (
        (PLANNING, "规划中"),
        (SUCCESS, "规划成功"),
        (FAILED, "规划失败"),
    )


# 分片导出任务的稳定错误分类，文案直接用于前端展示
class ExportErrorCode:
    PLANNING_FAILED = "PLANNING_FAILED"
    PLANNING_RETRIES_EXHAUSTED = "PLANNING_RETRIES_EXHAUSTED"
    STATISTICS_FAILED = "STATISTICS_FAILED"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    PART_LIMIT_EXCEEDED = "PART_LIMIT_EXCEEDED"
    DISPATCH_FAILED = "DISPATCH_FAILED"
    UNIFY_QUERY_FAILED = "UNIFY_QUERY_FAILED"
    PART_EXECUTION_FAILED = "PART_EXECUTION_FAILED"
    PART_RETRIES_EXHAUSTED = "PART_RETRIES_EXHAUSTED"
    PART_TIMEOUT = "PART_TIMEOUT"
    FETCH_TIMEOUT = "FETCH_TIMEOUT"
    SOFT_TIME_LIMIT_EXCEEDED = "SOFT_TIME_LIMIT_EXCEEDED"
    OVERSIZED_PART_FAILED = "OVERSIZED_PART_FAILED"
    UPLOAD_FAILED = "UPLOAD_FAILED"
    STORAGE_UNSUPPORTED = "STORAGE_UNSUPPORTED"
    FINALIZATION_FAILED = "FINALIZATION_FAILED"
    MERGE_FAILED = "MERGE_FAILED"
    # 以下是任务终态对应的展示分类，只用于读取，不写回 error_code 字段
    CANCELED = "CANCELED"
    FILE_EXPIRED = "FILE_EXPIRED"

    MESSAGES = {
        PLANNING_FAILED: _("导出计划生成失败，请稍后重试"),
        PLANNING_RETRIES_EXHAUSTED: _("导出计划多次生成失败，请稍后重试"),
        STATISTICS_FAILED: _("导出数据量统计失败，请稍后重试"),
        QUOTA_EXCEEDED: _("预计导出条数超过单任务上限，请缩小查询范围或增加过滤条件"),
        PART_LIMIT_EXCEEDED: _("导出分片数量超过上限，请缩小查询范围或增加过滤条件"),
        DISPATCH_FAILED: _("导出分片投递失败，请稍后重试"),
        UNIFY_QUERY_FAILED: _("日志查询失败，请稍后重试"),
        PART_EXECUTION_FAILED: _("导出分片执行失败，请稍后重试"),
        PART_RETRIES_EXHAUSTED: _("导出分片多次重试后仍然失败"),
        PART_TIMEOUT: _("导出分片执行超时，已重新调度"),
        FETCH_TIMEOUT: _("导出分片取数超过时间预算，请稍后重试"),
        SOFT_TIME_LIMIT_EXCEEDED: _("导出分片执行超时，请稍后重试"),
        OVERSIZED_PART_FAILED: _("同一时间点日志密度过高，请增加过滤条件或缩小查询范围"),
        UPLOAD_FAILED: _("导出文件上传失败，请稍后重试"),
        STORAGE_UNSUPPORTED: _("导出产物存储配置不支持，请联系管理员"),
        FINALIZATION_FAILED: _("导出清单生成失败"),
        MERGE_FAILED: _("导出文件合并失败，请稍后重试"),
        CANCELED: _("任务已取消"),
        FILE_EXPIRED: _("导出文件已过期，请重新发起任务"),
    }

    @classmethod
    def label(cls, code):
        """取错误码对应的展示文案；未登记的码返回空串，避免把内部码直接抛给用户。"""
        message = cls.MESSAGES.get(code)
        return str(message) if message else ""


# 只有「取数超时」才允许失败后按时间细分。
WORKLOAD_ERROR_CODES = frozenset(
    {
        ExportErrorCode.FETCH_TIMEOUT,
    }
)


# 分片导出阶段（仅用于前端展示进度）
class ExportStage:
    DOWNLOAD_LOG = "DOWNLOAD_LOG"
    PACKAGE = "PACKAGE"
    UPLOAD = "UPLOAD"
    FINALIZING = "FINALIZING"

    CHOICES = (
        (DOWNLOAD_LOG, "取数"),
        (PACKAGE, "打包"),
        (UPLOAD, "上传"),
        (FINALIZING, "生成清单"),
    )


# 数据平台mapping返回错误
class BkDataErrorCode:
    COULD_NOT_GET_METADATA_ERROR = 1532013
    STORAGE_TYPE_ERROR = 1532007


class EsHealthStatus(ChoicesEnum):
    RED = "red"
    GREEN = "green"
    YELLOW = "yellow"


class TraceMatchFieldType(ChoicesEnum):
    MUST = "MUST"
    SUGGEST = "SUGGEST"
    USER_DEFINE = "USER_DEFINE"

    _choices_labels = ((MUST, _("必须")), (SUGGEST, _("建议")), (USER_DEFINE, _("用户自定义")))


class TraceMatchResult(ChoicesEnum):
    SUCCESS = "SUCCESS"
    FIELD_MISS = "FIELD_MISS"
    TYPE_NOT_MATCH = "TYPE_NOT_MATCH"
    OTHER = "OTHER"

    _choices_labels = (
        (SUCCESS, _("正常")),
        (FIELD_MISS, _("字段缺失")),
        (TYPE_NOT_MATCH, _("数据类型不匹配")),
        (OTHER, _("其他")),
    )


class TimeEnum(Enum):
    """
    时间枚举
    """

    ONE_SECOND: int = 1
    ONE_MINUTE_SECOND: int = ONE_SECOND * 60
    FIVE_MINUTE_SECOND: int = ONE_MINUTE_SECOND * 5
    ONE_HOUR_SECOND: int = ONE_MINUTE_SECOND * 60
    ONE_DAY_SECOND: int = ONE_HOUR_SECOND * 24
    ONE_YEAR_SECOND: int = ONE_DAY_SECOND * 365


class CCInstanceType(ChoicesEnum):
    BUSINESS = "biz"
    SET = "set"
    MODULE = "module"
    _choices_labels = (
        (BUSINESS, _("业务")),
        (SET, _("集群")),
        (MODULE, _("模块")),
    )


class TemplateType(ChoicesEnum):
    SERIVCE_TEMPLATE = "SERVICE_TEMPLATE"
    SET_TEMPLATE = "SET_TEMPLATE"

    _choices_labels = (
        (SERIVCE_TEMPLATE, _("服务模版")),
        (SET_TEMPLATE, _("集群模版")),
    )


class BKDataProjectEnum(Enum):
    """
    数据平台项目常量
    """

    TAGS = ["inland"]


class AgentStatusEnum(ChoicesEnum):
    """
    agent状态
    """

    UNKNOWN = -1
    ON = 0
    OFF = 1
    NOT_EXIST = 2
    NO_DATA = 3

    _choices_labels = (
        (UNKNOWN, _("异常（未知）")),
        (ON, _("正常")),
        (OFF, _("关闭")),
        (NOT_EXIST, _("Agent未安装")),
        (NO_DATA, _("无数据")),
    )


class AgentStatusTranslationEnum(ChoicesEnum):
    """
    agent 状态为前端所做的改变
    """

    ON = 0
    NOT_EXIST = 2

    _choices_labels = (
        (ON, "normal"),
        (NOT_EXIST, "not_exist"),
    )


class InstanceTypeEnum(ChoicesEnum):
    SERVICE = "service"
    HOST = "host"

    _choices_labels = ((SERVICE, _("服务")), (HOST, _("主机")))


class GlobalTypeEnum(ChoicesEnum):
    """
    meta全局类型枚举
    """

    CATEGORY = "category"
    COLLECTOR_SCENARIO = "collector_scenario"
    ETL_CONFIG = "etl_config"
    DATA_DELIMITER = "data_delimiter"
    DATA_ENCODING = "data_encoding"
    STORAGE_DURATION_TIME = "storage_duration_time"
    FIELD_DATA_TYPE = "field_data_type"
    Field_DATE_FORMAT = "field_date_format"
    FIELD_BUILT_IN = "field_built_in"
    TIME_ZONE = "time_zone"
    TIME_FIELD_TYPE = "time_field_type"
    TIME_FIELD_UNIT = "time_field_unit"
    ES_SOURCE_TYPE = "es_source_type"
    LOG_CLUSTERING_LEVEL = "log_clustering_level"
    LOG_CLUSTERING_YEAR_ON_YEAR = "log_clustering_level_year_on_year"
    DATABUS_CUSTOM = "databus_custom"
    HOST_IDENTIFIER_PRIORITY = "host_identifier_priority"
    IS_K8S_DEPLOY = "is_k8s_deploy"
    PAAS_API_HOST = "paas_api_host"
    BK_DOMAIN = "bk_domain"
    RETAIN_EXTRA_JSON = "retain_extra_json"
    LOG_BUILT_IN_FIELD = "log_built_in_field"

    _choices_labels = (
        (CATEGORY, _("数据分类")),
        (COLLECTOR_SCENARIO, _("采集场景")),
        (DATA_DELIMITER, _("分隔符列表")),
        (DATA_ENCODING, _("编码格式")),
        (STORAGE_DURATION_TIME, _("数据保留时间")),
        (ETL_CONFIG, _("字段提取方式")),
        (FIELD_DATA_TYPE, _("字段类型")),
        (Field_DATE_FORMAT, _("时间格式")),
        (FIELD_BUILT_IN, _("内置字段")),
        (TIME_FIELD_TYPE, _("时间字段类型")),
        (TIME_FIELD_UNIT, _("时间字段单位")),
        (ES_SOURCE_TYPE, _("日志来源类型")),
        (LOG_CLUSTERING_LEVEL, _("日志聚类敏感度")),
        (LOG_CLUSTERING_YEAR_ON_YEAR, _("日志聚类同比配置")),
        (DATABUS_CUSTOM, _("自定义上报")),
        (HOST_IDENTIFIER_PRIORITY, _("主机标识优先级")),
        (IS_K8S_DEPLOY, _("是否容器化部署")),
        (PAAS_API_HOST, _("网关地址")),
        (BK_DOMAIN, _("蓝鲸域名")),
        (RETAIN_EXTRA_JSON, _("是否开启保留额外JSON字段开关")),
        (LOG_BUILT_IN_FIELD, _("日志内置字段")),
    )


class CustomTypeEnum(ChoicesEnum):
    LOG = "log"
    OTLP_TRACE = "otlp_trace"
    OTLP_LOG = "otlp_log"

    @classmethod
    def get_choices_list_dict(cls) -> list:
        import markdown

        render_context = {"otlp_report_config": render_otlp_report_config()}
        result = []
        for key, value in cls.get_dict_choices().items():
            if key not in settings.CUSTOM_REPORT_TYPE.split(","):
                continue
            introduction = cls._custom_introductions.value.get(key, "").format(**render_context)
            result.append({"id": key, "name": value, "introduction": markdown.markdown(introduction)})
        return result

    _choices_labels = (
        (LOG, _("容器日志上报")),
        (OTLP_TRACE, _("otlpTrace上报")),
        (OTLP_LOG, _("otlp日志上报")),
    )

    """
    {{}} 为占位符 需要前端动态填充的时候
    """
    _custom_introductions = {
        LOG: _(
            """
# 日志自定义上报
日志自定义上报适用于自行上报的服务或者场景，如下

- 容器日志采集
- 服务自定义上报
- 其他
        """
        ),
        OTLP_TRACE: _(
            """
# 注意事项

- sdk内注入的属性类型应该一致，不然会出现入库失败的情况

# 使用方法


不同云区域的自定义上报服务地址

{otlp_report_config}

[opentelemetry官方文档](https://opentelemetry.io/)

# SDK配置

python

[python-SDK](https://github.com/open-telemetry/opentelemetry-python)

    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
    otlp_exporter = OTLPSpanExporter(endpoint="grpc 上报服务地址)    
    span_processor = BatchSpanProcessor(otlp_exporter)
    tracer_provider = TracerProvider(
        resource=Resource.create(
            {{
                "service.name": "你的服务名称",
                "bk_data_id": {{{{bk_data_id}}}},
            }}
        )
    )
    tracer_provider.add_span_processor(span_processor)
    trace.set_tracer_provider(tracer_provider)
    
        """  # noqa
        ),
        OTLP_LOG: _(
            """
# 注意事项

API 频率限制 5w/s

# 上报地址

{otlp_report_config}

# 使用方法

安装依赖

    $ pip install "opentelemetry-api>=1.7.1,<1.13.0" "opentelemetry-sdk>=1.7.1,<1.13.0"
    $ pip install "opentelemetry-exporter-otlp>=1.7.1,<1.13.0"

    # 依赖版本
    # Package                                Version
    # -------------------------------------- ---------
    # opentelemetry-api                      1.11.1
    # opentelemetry-sdk                      1.11.1
    # opentelemetry-exporter-otlp            1.11.1

上报日志

    import logging
    import time

    from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
    from opentelemetry.sdk._logs import LogEmitterProvider, set_log_emitter_provider
    from opentelemetry.sdk._logs.export import BatchLogProcessor
    from opentelemetry.sdk.resources import Resource

    try:
        from opentelemetry.sdk._logs import LoggingHandler
    except ImportError:
        from opentelemetry.sdk._logs import OTLPHandler as LoggingHandler

    # init settings
    service_name = "${{service_name}}"
    bk_data_token = "${{bk_data_token}}"
    endpoint = "${{endpoint}}"

    # init log emitter
    log_emitter_provider = LogEmitterProvider(
        resource=Resource.create({{"service.name": service_name, "bk.data.token": bk_data_token}})
    )
    set_log_emitter_provider(log_emitter_provider)

    # init exporter
    exporter = OTLPLogExporter(endpoint=endpoint)
    log_emitter_provider.add_log_processor(BatchLogProcessor(exporter))

    # init logger
    handler = LoggingHandler(
        level=logging.NOTSET,
        log_emitter=log_emitter_provider.get_log_emitter(__name__),
    )
    logging.getLogger("root").addHandler(handler)

    # init log
    logger = logging.getLogger("root")
    logger.setLevel(logging.INFO)

    # report log
    logger.info(msg="msg content", extra={{"attribute.a": "a", "attribute.b": "b"}})

    # 防止未上报进程结束
    time.sleep(3)

[opentelemetry官方文档](https://opentelemetry.io/)
"""
        ),
    }


class SceneLabelEnum(ChoicesEnum):
    """ResultTable.labels 中 scene 字段的合法取值（场景化检索路由标签）"""

    K8S = "k8s"
    HOST = "host"
    BK_PAAS = "bk_paas"
    APM = "apm"
    CLIENT = "client"
    TRPC = "trpc"

    _choices_labels = (
        (K8S, _("容器场景")),
        (HOST, _("主机场景")),
        (BK_PAAS, _("蓝鲸 PaaS 场景")),
        (APM, _("APM 场景")),
        (CLIENT, _("客户端场景")),
        (TRPC, _("TRPC 场景")),
    )


class CollectorScenarioEnum(ChoicesEnum):
    ROW = "row"
    SECTION = "section"
    WIN_EVENT = "wineventlog"
    CUSTOM = "custom"
    REDIS_SLOWLOG = "redis_slowlog"
    SYSLOG = "syslog"
    KAFKA = "kafka"
    CLIENT = "client"

    _choices_labels = (
        (ROW, _("行日志文件")),
        (SECTION, _("段日志文件")),
        (WIN_EVENT, _("win event日志")),
        (CUSTOM, _("自定义")),
        (REDIS_SLOWLOG, _("Redis慢日志")),
        (SYSLOG, _("Syslog Server")),
        (KAFKA, _("KAFKA")),
        (CLIENT, _("客户端日志")),
    )

    @classmethod
    def get_choices_list_dict(cls) -> list:
        """
        获取_choices_keys的某个key值的value
        :return: list[dict{id, name, is_active}]
        """
        return [
            {"id": key, "name": value, "is_active": True if key in settings.COLLECTOR_SCENARIOS else False}
            for key, value in cls.get_dict_choices().items()
            if key not in [cls.CUSTOM.value]
        ]


class EtlConfigEnum(ChoicesEnum):
    BK_LOG_JSON = "bk_log_json"
    BK_LOG_DELIMITER = "bk_log_delimiter"
    BK_LOG_REGEXP = "bk_log_regexp"

    _choices_labels = (
        (BK_LOG_JSON, _("JSON")),
        (BK_LOG_DELIMITER, _("分隔符")),
        (BK_LOG_REGEXP, _("正则表达式")),
    )


class CollectorScenarioDescriptionEnum(ChoicesEnum):
    _choices_labels = (
        (CollectorScenarioEnum.ROW.value, _("行日志")),
        (CollectorScenarioEnum.SECTION.value, _("段日志")),
        (CollectorScenarioEnum.WIN_EVENT.value, _("win event")),
    )


# 日志编码
ENCODINGS = [
    "utf-8",
    "gbk",
    "gb18030",
    "big5",
    # 8bit char map encodings
    "iso8859-6e",
    "iso8859-6i",
    "iso8859-8e",
    "iso8859-8i",
    "iso8859-1",  # latin-1
    "iso8859-2",  # latin-2
    "iso8859-3",  # latin-3
    "iso8859-4",  # latin-4
    "iso8859-5",  # latin/cyrillic
    "iso8859-6",  # latin/arabic
    "iso8859-7",  # latin/greek
    "iso8859-8",  # latin/hebrew
    "iso8859-9",  # latin-5
    "iso8859-10",  # latin-6
    "iso8859-13",  # latin-7
    "iso8859-14",  # latin-8
    "iso8859-15",  # latin-9
    "iso8859-16",  # latin-10
    # ibm codepages
    "cp437",
    "cp850",
    "cp852",
    "cp855",
    "cp858",
    "cp860",
    "cp862",
    "cp863",
    "cp865",
    "cp866",
    "ebcdic-037",
    "ebcdic-1040",
    "ebcdic-1047",
    # cyrillic
    "koi8r",
    "koi8u",
    # macintosh
    "macintosh",
    "macintosh-cyrillic",
    # windows
    "windows1250",  # central and eastern european
    "windows1251",  # russian, serbian cyrillic
    "windows1252",  # legacy
    "windows1253",  # modern greek
    "windows1254",  # turkish
    "windows1255",  # hebrew
    "windows1256",  # arabic
    "windows1257",  # estonian, latvian, lithuanian
    "windows1258",  # vietnamese
    "windows874",
    # utf16 bom codecs (seekable data source required)
    "utf-16-bom",
    "utf-16be-bom",
    "utf-16le-bom",
]


class EncodingsEnum(ChoicesEnum):
    """
    字符编码枚举
    """

    UTF = "UTF-8"
    GBK = "GBK"

    @classmethod
    def get_choices(cls):
        return [key.upper() for key in ENCODINGS]

    @classmethod
    def get_choices_list_dict(cls):
        return [{"id": key.upper(), "name": key.upper()} for key in ENCODINGS if key]


class GlobalCategoriesEnum(ChoicesEnum):
    """
    数据分类枚举
    """

    HOSTS = {
        "id": "hosts",
        "name": _("主机&云平台"),
        "children": [
            {"id": "host_process", "name": _("进程"), "children": []},
            {"id": "os", "name": _("操作系统"), "children": []},
            {"id": "host_device", "name": _("主机设备"), "children": []},
            {"id": "kubernetes", "name": "Kubernetes", "children": []},
        ],
    }

    SERVICES = {
        "id": "services",
        "name": _("服务"),
        "children": [{"id": "service_module", "name": _("服务模块"), "children": []}],
    }

    APPLICATIONS = {
        "id": "applications",
        "name": _("应用"),
        "children": [
            {"id": "application_check", "name": _("业务应用"), "children": []},
        ],
    }

    OTHER = {"id": "others", "name": _("其他"), "children": [{"id": "other_rt", "name": _("其他"), "children": []}]}

    @classmethod
    def get_init_categories(cls):
        """
        获取初始化的数据分类
        :return: list[{
            id
            name
            children
        }]
        """
        return [cls.HOSTS.value, cls.SERVICES.value, cls.APPLICATIONS.value, cls.OTHER.value]

    @classmethod
    def get_display(cls, key: str) -> str:
        """
        获取指定分类的显示名
        :param key: others
        :return: 其他
        """

        def _get_display(_key, categories):
            if isinstance(categories, dict):
                if categories.get("id") == _key:
                    return categories.get("name")
                for _category in categories.get("children", []):
                    _name = _get_display(_key, _category)
                    if _name:
                        return _name

            if isinstance(categories, list):
                for _category in categories:
                    if _category.get("id") == _key:
                        return _category.get("name")

        for category in cls.get_init_categories():
            name = _get_display(key, category)
            if name:
                return name
        return ""

    @classmethod
    def get_choices_list_dict(cls) -> list:
        """
        获取_choices_keys的某个key值的value
        :return: list[dict{id, name, children}]
        """
        return [{"id": key, "name": value} for key, value in cls.get_dict_choices().items()]


class ConditionFilterTypeEnum(ChoicesEnum):
    """
    过滤方式枚举
    """

    INCLUDE = "include"
    EXCLUDE = "exclude"
    EQ = "eq"
    NEQ = "neq"
    REGEX = "regex"
    NREGEX = "nregex"

    _choices_labels = (
        (INCLUDE, _("包含")),
        (EXCLUDE, _("不包含")),
        (EQ, _("等于")),
        (NEQ, _("不等于")),
        (REGEX, _("正则匹配")),
        (NREGEX, _("正则不匹配")),
    )


class ConditionTypeEnum(ChoicesEnum):
    """
    过滤方式类型枚举
    """

    STRING = "match"
    DELIMITER = "separator"
    NONE = "none"

    _choices_labels = (
        (STRING, _("字符串")),
        (DELIMITER, _("分隔符")),
        (NONE, _("无过滤")),
    )


class SeparatorEnum(ChoicesEnum):
    """
    分隔符枚举
    """

    BAR = "|"
    COMMA = ","
    BACK_QUOTE = "`"
    SPACE = " "
    SEMICOLON = ";"
    TABS = "\t"

    _choices_labels = (
        (BAR, _("竖线(|)")),
        (COMMA, _("逗号(,)")),
        (BACK_QUOTE, _("反引号(`)")),
        (SPACE, _("空格")),
        (SEMICOLON, _("分号(;)")),
        (TABS, _("制表符(\\t)")),
    )


class StorageDurationTimeEnum(ChoicesEnum):
    """
    ES过期时间枚举
    """

    ONE_DAY = "1"
    THREE_DAY = "3"
    SEVEN_DAY = "7"
    FOURTEEN_DAY = "14"
    THIRTY_DAY = "30"

    @classmethod
    def get_choices_list_dict(cls) -> list:
        """
        获取_choices_keys的某个key值的value
        :return: list[dict{id, name, is_active}]
        """
        return [
            {"id": key, "name": value, "default": True if key == str(settings.ES_STORAGE_DEFAULT_DURATION) else False}
            for key, value in cls.get_dict_choices().items()
        ]

    _choices_labels = (
        (ONE_DAY, _("1天")),
        (THREE_DAY, _("3天")),
        (SEVEN_DAY, _("7天")),
        (FOURTEEN_DAY, _("14天")),
        (THIRTY_DAY, _("30天")),
    )


class TimeFieldTypeEnum(ChoicesEnum):
    """
    时间字段类型
    """

    DATE = "date"
    LONG = "long"

    _choices_labels = (
        (DATE, _("date")),
        (LONG, _("long")),
    )


class TimeFieldUnitEnum(ChoicesEnum):
    """
    时间字段单位
    """

    SECOND = "second"
    MILLISECOND = "millisecond"
    MICROSECOND = "microsecond"

    _choices_labels = ((SECOND, _("second")), (MILLISECOND, _("millisecond")), (MICROSECOND, _("microsecond")))


# 时间单位倍数映射关系
TIME_FIELD_MULTIPLE_MAPPING = {
    TimeFieldUnitEnum.SECOND.value: 1000,
    TimeFieldUnitEnum.MILLISECOND.value: 1,
    TimeFieldUnitEnum.MICROSECOND.value: 1 / 1000,
}


class FieldDataTypeEnum(ChoicesEnum):
    """
    字段类型
    """

    STRING = "string"
    INT = "int"
    LONG = "long"
    DOUBLE = "double"
    OBJECT = "object"
    NESTED = "nested"
    FLATTENED = "flattened"

    choices_list = [(STRING, STRING), (INT, INT), (LONG, LONG), (DOUBLE, DOUBLE)]

    if settings.FEATURE_TOGGLE.get("es_type_object") == "on":
        choices_list.append((OBJECT, OBJECT))

    if settings.FEATURE_TOGGLE.get("es_type_nested") == "on":
        choices_list.append((NESTED, NESTED))

    choices_list.append((FLATTENED, FLATTENED))

    _choices_labels = tuple(choices_list)

    @classmethod
    def get_meta_field_type(cls, es_field_type):
        return {
            "ip": "string",
            "keyword": "string",
            "integer": "int",
            "long": "long",
            "float": "float",
            "double": "float",
            "object": "object",
            "nested": "nested",
            "flattened": "flattened",
        }.get(es_field_type, "string")

    @classmethod
    def get_es_field_type(cls, field_type, is_analyzed=False, is_time=False):
        field_type = {
            "string": "keyword",
            "int": "integer",
            "long": "long",
            "double": "double",
            "object": "object",
            "nested": "nested",
            "flattened": "flattened",
        }.get(field_type, "keyword")
        if is_analyzed:
            field_type = "text"
        if is_time:
            field_type = "date"
        return field_type

    @classmethod
    def get_field_type(cls, es_field_type):
        return {
            "ip": "string",
            "keyword": "string",
            "integer": "int",
            "long": "long",
            "float": "float",
            "double": "double",
            "object": "object",
            "nested": "nested",
            "boolean": "boolean",
            "flattened": "flattened",
        }.get(es_field_type, "string")


class FieldDateFormatEnum(ChoicesEnum):
    """
    时间格式
    """

    @classmethod
    def get_choices_list_dict(cls) -> list:
        """
        获取时间格式
        id: transfer格式
        name: web校验格式（python）
        description: DEMO
        :return: list[dict{id, name, description}]
        """
        # 解决循环引用问题
        FieldDateFormat = apps.get_model("log_databus", "FieldDateFormat")
        # 加入自定义时间格式
        custom_time_format = FieldDateFormat.get_field_date_format()
        return [
            {
                "id": "yyyy-MM-dd HH:mm:ss",
                "name": "YYYY-MM-DD HH:mm:ss",
                "description": "2006-01-02 15:04:05",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "yyyy-MM-dd HH:mm:ss,SSS",
                "name": "YYYY-MM-DD HH:mm:ss,SSS",
                "description": "2006-01-02 15:04:05,000",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "yyyy-MM-dd HH:mm:ss.SSS",
                "name": "YYYY-MM-DD HH:mm:ss.SSS",
                "description": "2006-01-02 15:04:05.000",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "yyyy-MM-dd HH:mm:ss.SSSSSS",
                "name": "YYYY-MM-DD HH:mm:ss.SSSSSS",
                "description": "2006-01-02 15:04:05.000000",
                "es_format": "strict_date_optional_time_nanos",
                "es_type": "date_nanos",
                "timestamp_unit": "µs",
            },
            {
                "id": "yyyy-MM-dd+HH:mm:ss",
                "name": "YYYY-MM-DD+HH:mm:ss",
                "description": "2006-01-02+15:04:05",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "MM/dd/yyyy HH:mm:ss",
                "name": "MM/DD/YYYY HH:mm:ss",
                "description": "01/02/2006 15:04:05",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "yyyyMMddHHmmss",
                "name": "YYYYMMDDHHmmss",
                "description": "20060102150405",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "yyyyMMdd HHmmss",
                "name": "YYYYMMDD HHmmss",
                "description": "20060102 150405",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "yyyyMMdd HHmmss.SSS",
                "name": "YYYYMMDD HHmmss.SSS",
                "description": "20060102 150405.000",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "dd/MMM/yyyy:HH:mm:ss",
                "name": "DD/MMM/YYYY:HH:mm:ss",
                "description": "02/Jan/2006:15:04:05",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "dd/MMM/yyyy:HH:mm:ssZ",
                "name": "DD/MMM/YYYY:HH:mm:ssZ",
                "description": "02/Jan/2006:15:04:05-0700",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "dd/MMM/yyyy:HH:mm:ss Z",
                "name": "DD/MMM/YYYY:HH:mm:ss Z",
                "description": "02/Jan/2006:15:04:05 -0700",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "dd/MMM/yyyy:HH:mm:ssZZ",
                "name": "DD/MMM/YYYY:HH:mm:ssZZ",
                "description": "02/Jan/2006:15:04:05-07:00",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "dd/MMM/yyyy:HH:mm:ss ZZ",
                "name": "DD/MMM/YYYY:HH:mm:ss ZZ",
                "description": "02/Jan/2006:15:04:05 -07:00",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": ISO_8601_TIME_FORMAT_NAME,
                "name": ISO_8601_TIME_FORMAT_NAME,
                "description": "2006-01-02T15:04:05Z07:00",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "date_hour_minute_second",
                "name": "YYYY-MM-DDTHH:mm:ss",
                "description": "2006-01-02T15:04:05",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "date_hour_minute_second_millis",
                "name": "YYYY-MM-DDTHH:mm:ss.SSS",
                "description": "2006-01-02T15:04:05.000",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "basic_date_time_no_millis",
                "name": "YYYYMMDDTHHmmssZ",
                "description": "20060102T150405-0700",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "basic_date_time_micros",
                "name": "YYYYMMDDTHHmmss.SSSSSSZ",
                "description": "20060102T150405.000000-0700",
                "es_format": "strict_date_optional_time_nanos",
                "es_type": "date_nanos",
                "timestamp_unit": "µs",
            },
            {
                "id": "strict_date_time",
                "name": "YYYY-MM-DDTHH:mm:ss.SSSZ",
                "description": "2006-01-02T15:04:05.000-07:00",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "YYYY-MM-DDTHH:mm:ss.SSSSSSZ",
                "name": "YYYY-MM-DDTHH:mm:ss.SSSSSSZ",
                "description": "2006-01-02T15:04:05.000000Z",
                "es_format": "strict_date_optional_time_nanos",
                "es_type": "date_nanos",
                "timestamp_unit": "µs",
            },
            {
                "id": "ISO8601",
                "name": "ISO8601",
                "description": "2006-01-02T15:04:05.000-0700",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "strict_date_time_no_millis",
                "name": "YYYY-MM-DDTHH:mm:ssZ",
                "description": "2006-01-02T15:04:05-0700",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "strict_date_time_micros",
                "name": "YYYY-MM-DDTHH:mm:ss.SSSSSSZZ",
                "description": "2006-01-02T15:04:05.000000-07:00",
                "es_format": "strict_date_optional_time_nanos",
                "es_type": "date_nanos",
                "timestamp_unit": "µs",
            },
            {
                "id": "epoch_micros",
                "name": "epoch_micros",
                "description": "1136185445000000",
                "es_format": "strict_date_optional_time_nanos",
                "es_type": "date_nanos",
                "timestamp_unit": "µs",
            },
            {
                "id": "epoch_millis",
                "name": "epoch_millis",
                "description": "1136185445000",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
            {
                "id": "epoch_second",
                "name": "epoch_second",
                "description": "1136185445",
                "es_format": "epoch_millis",
                "es_type": "date",
            },
        ] + custom_time_format


# 监控保留字
RT_RESERVED_WORD_EXAC = [
    "SERVER",
    "REPO",
    "VIEW",
    "TAGKEY",
    "ILLEGAL",
    "EOF",
    "WS",
    "IDENT",
    "BOUNDPARAM",
    "NUMBER",
    "INTEGER",
    "DURATIONVAL",
    "STRING",
    "BADSTRING",
    "BADESCAPE",
    "TRUE",
    "FALSE",
    "REGEX",
    "BADREGEX",
    "ADD",
    "SUB",
    "MUL",
    "DIV",
    "AND",
    "OR",
    "EQ",
    "NEQ",
    "EQREGEX",
    "NEQREGEX",
    "LT",
    "LTE",
    "GT",
    "GTE",
    "LPAREN",
    "RPAREN",
    "COMMA",
    "COLON",
    "DOUBLECOLON",
    "SEMICOLON",
    "DOT",
    "ALL",
    "ALTER",
    "ANY",
    "AS",
    "ASC",
    "BEGIN",
    "BY",
    "CREATE",
    "CONTINUOUS",
    "DATABASE",
    "DATABASES",
    "DEFAULT",
    "DELETE",
    "DESC",
    "DESTINATIONS",
    "DIAGNOSTICS",
    "DISTINCT",
    "DROP",
    "DURATION",
    "END",
    "EVERY",
    "EXISTS",
    "EXPLAIN",
    "FIELD",
    "FOR",
    "FROM",
    "GROUP",
    "GROUPS",
    "IF",
    "IN",
    "INF",
    "INSERT",
    "INTO",
    "KEY",
    "KEYS",
    "KILL",
    "LIMIT",
    "MEASUREMENT",
    "MEASUREMENTS",
    "NAME",
    "NOT",
    "OFFSET",
    "ON",
    "ORDER",
    "PASSWORD",
    "POLICY",
    "POLICIES",
    "PRIVILEGES",
    "QUERIES",
    "QUERY",
    "READ",
    "REPLICATION",
    "RESAMPLE",
    "RETENTION",
    "REVOKE",
    "SELECT",
    "SERIES",
    "SET",
    "SHOW",
    "SHARD",
    "SHARDS",
    "SLIMIT",
    "SOFFSET",
    "STATS",
    "SUBSCRIPTION",
    "SUBSCRIPTIONS",
    "TAG",
    "TO",
    "TIME",
    "VALUES",
    "WHERE",
    "WITH",
    "WRITE",
    "TIMESTAMP",
    "TIME",
    # 内置字段
    "BK_BIZ_ID",
    "BK_HOST_ID",
    "IP",
    "PLAT_ID",
    "BK_CLOUD_ID",
    "CLOUD_ID",
    "COMPANY_ID",
    "BK_SUPPLIER_ID",
    # CMDB拆分字段
    "bk_cmdb_level_name",
    "bk_cmdb_level_id",
    # 日志平台内置字段
    "cloudId",
    "serverIp",
    "path",
    "gseIndex",
    "iterationIndex",
    "__ext",
    "__ext_json",
    "__parse_failure",
    "log",
    "dtEventTimeStamp",
    "dtEventTimeStampNanos",
    "datetime",
    "filename",
    "items",
    "utctime",
    "signature",
    "__dist_01",
    "__dist_03",
    "__dist_05",
    "__dist_07",
    "__dist_09",
    "__shard_key__",
    "__unique_key__",
    # wineventlog field
    "winEventApi",
    "winEventActivityId",
    "winEventChannel",
    "winEventRecordId",
    "winEventRelatedActivityId",
    "winEventOpcode",
    "winEventData",
    "winEventId",
    "winEventKeywords",
    "winEventProcessPid",
    "winEventProviderGuid",
    "winEventTask",
    "winEventUserData",
    "winEventUserDomain",
    "winEventUserIdentifier",
    "winEventUserName",
    "winEventUserType",
    "winEventVersion",
    "winEventProcessThreadId",
    "winEventComputerName",
    "winEventLevel",
    "winEventTimeCreated",
    # ignore、delete、end
    ETL_DELIMITER_IGNORE,
    ETL_DELIMITER_DELETE,
    ETL_DELIMITER_END,
    # V4清洗管道内部节点名
    # "json_data",
    # "iter_item",
    # "iter_string",
    # "bk_separator_object",
    # "bk_separator_object_path",
    # BKBase V4内置保留字段
    # "__time",
    # "dteventtimestamp",
    # "dteventtime",
    # "localtime",
    # "thedate",
    # "now",
    # "dt_year",
    # "dt_month",
    # "dt_day",
    # "dt_hour",
]


class FieldBuiltInEnum:
    """
    系统内置字段
    """

    @classmethod
    def get_choices(cls):
        return [key.lower() for key in RT_RESERVED_WORD_EXAC]

    @classmethod
    def get_choices_list_dict(cls):
        return [{"id": key.lower(), "name": key.lower()} for key in RT_RESERVED_WORD_EXAC if key]


class TimeZoneEnum(ChoicesEnum):
    """
    时区
    """

    @classmethod
    def get_choices_list_dict(cls) -> list:
        result = []
        for i in range(-12, 13, 1):
            result.append(
                {
                    "id": i,
                    "name": "UTC" + ("+" if i >= 0 else "-") + f"{abs(i):02}:00",
                    "default": True if i == 8 else False,
                }
            )
        return result


# CMDB 查询字段
CMDB_HOST_SEARCH_FIELDS = [
    "bk_host_id",
    "bk_os_type",
    "bk_os_name",
    "bk_cloud_id",
    "bk_host_innerip",
    "bk_supplier_account",
]

CMDB_SET_INFO_FIELDS = ["bk_set_id", "bk_chn_name"]

GET_SET_INFO_FILEDS_MAX_IDS_LEN = 500


class UserMetaConfType:
    """
    用户元数据配置类型
    """

    USER_GUIDE = "user_guide"
    FUNCTION_GUIDE = "function_guide"


class UserFunctionGuideType(ChoicesEnum):
    """
    用户功能引导类型
    """

    # 检索收藏
    SEARCH_FAVORITE = "search_favorite"

    _choices_keys = (SEARCH_FAVORITE,)


class IndexSetType(ChoicesEnum):
    """
    索引集类型
    """

    SINGLE = "single"
    UNION = "union"

    _choices_labels = ((SINGLE, _("单索引集")), (UNION, _("联合索引集")))


class IndexSetDataType(ChoicesEnum):
    """
    索引类型
    """

    RESULT_TABLE = "result_table"
    INDEX_SET = "index_set"

    _choices_labels = ((RESULT_TABLE, _("结果表")), (INDEX_SET, _("索引集")))


class PlatformIndexVisibleType(ChoicesEnum):
    """
    平台级索引集可见范围类型
    """

    MULTI_BIZ = "multi_biz"
    BIZ_ATTR = "biz_attr"

    _choices_labels = ((MULTI_BIZ, _("指定业务")), (BIZ_ATTR, _("业务属性")))


class PlatformIndexFilterValueRef(ChoicesEnum):
    """
    平台级数据隔离维度取值来源，与 metadata query_router_config 的 filter_value 对齐
    """

    SPACE_ID = "space_id"
    BK_BIZ_ID = "bk_biz_id"

    _choices_labels = ((SPACE_ID, _("空间ID")), (BK_BIZ_ID, _("业务ID")))


# metadata ResultTableOption 中承载跨空间路由过滤的 option 名
QUERY_ROUTER_CONFIG_OPTION_NAME = "query_router_config"

# query_router_config.space_type 取该值时 metadata 不限空间类型，对所有空间组装路由
ROUTER_SPACE_TYPE_ALL = "all"

# metadata SpaceTableIDRedis.SUPPORT_SPACE_TYPES，注意不含 bcs：
# 下发 metadata 不认识的类型会让它跳过整张表，该表在所有空间都拿不到路由
METADATA_ROUTER_SPACE_TYPES = {
    SpaceTypeEnum.BKCC.value,
    SpaceTypeEnum.BKCI.value,
    SpaceTypeEnum.BKSAAS.value,
}

# 检索索引集列表中标记「本条是从其它空间分发过来的」，值为归属空间
PLATFORM_INDEX_OWNER_SPACE_UID_FIELD = "platform_index_owner_space_uid"


class SearchMode(ChoicesEnum):
    """
    检索模式
    """

    UI = "ui"
    SQL = "sql"

    _choices_labels = ((UI, _("UI模式")), (SQL, _("SQL模式")))


class QueryMode(ChoicesEnum):
    """
    查询模式
    """

    UI = "ui"
    SQL = "sql"

    _choices_labels = ((UI, _("UI模式")), (SQL, _("SQL模式")))


class SQLGenerateMode(Enum):
    """
    SQL生成模式
    """

    COMPLETE = "complete"
    WHERE_CLAUSE = "where_clause"


# 索引集无数据检查缓存前缀
INDEX_SET_NO_DATA_CHECK_PREFIX = "index_set_no_data_check_prefix"

# 索引集无数据检查时间间隔
INDEX_SET_NO_DATA_CHECK_INTERVAL = 15

ERROR_MSG_CHECK_FIELDS_FROM_BKDATA = _(", 请在计算平台清洗中调整")
ERROR_MSG_CHECK_FIELDS_FROM_LOG = _(", 请联系平台管理员")


class ExportFileType(ChoicesEnum):
    """
    日志下载文件类型枚举
    """

    LOG = "log"
    CSV = "csv"

    _choices_labels = (
        (LOG, _("log类型")),
        (CSV, _("csv类型")),
    )


class FavoriteVisibleType(ChoicesEnum):
    """
    检索收藏可见类型枚举
    """

    PRIVATE = "private"
    PUBLIC = "public"

    _choices_labels = (
        (PRIVATE, _("个人可见")),
        (PUBLIC, _("公开可见")),
    )


class FavoriteGroupType(ChoicesEnum):
    """
    检索收藏组类型枚举
    """

    PRIVATE = "private"
    PUBLIC = "public"
    UNGROUPED = "unknown"

    _choices_labels = (
        (PRIVATE, _("个人收藏")),
        (PUBLIC, _("公共组")),
        (UNGROUPED, _("未分组")),
    )


class FavoriteListOrderType(ChoicesEnum):
    """
    检索列表排序类型
    """

    NAME_ASC = "NAME_ASC"
    NAME_DESC = "NAME_DESC"
    UPDATED_AT_DESC = "UPDATED_AT_DESC"

    _choices_labels = (
        (NAME_ASC, _("名称升序")),
        (NAME_DESC, _("名称降序")),
        (UPDATED_AT_DESC, _("更新时间降序")),
    )


class FavoriteType(ChoicesEnum):
    """
    收藏类型
    """

    SEARCH = "search"
    CHART = "chart"

    _choices_labels = ((SEARCH, _("检索")), (CHART, _("图表")))


class FavoriteSourceType(ChoicesEnum):
    """
    收藏来源类型：用于区分索引集场景收藏与场景化检索收藏。
    """

    INDEX_SET = "index_set"
    SCENE = "scene"

    _choices_labels = (
        (INDEX_SET, _("索引集检索")),
        (SCENE, _("场景化检索")),
    )


# 用户指引步骤
USER_GUIDE_STEP_LIST = [
    {"title": _("业务选择框"), "target": "#bizSelectorGuide", "content": _("业务选择框的位置全部换到左侧导航")},
    {
        "title": _("管理能力增强"),
        "target": "#manageMenuGuide",
        "content": _("日志提取任务挪到管理；增加数据存储、使用等状态管理"),
    },
]

INDEX_SET_NOT_EXISTED = _("索引集不存在")
FULL_TEXT_SEARCH_FIELD_NAME = _("全文检索")


class OperatorEnum:
    """操作符枚举"""

    EQ = {"operator": "=", "label": "=", "placeholder": _("请选择或直接输入，Enter分隔")}
    NE = {"operator": "!=", "label": "!=", "placeholder": _("请选择或直接输入，Enter分隔")}
    EQ_WILDCARD = {
        "operator": "=",
        "label": "=",
        "placeholder": _("请选择或直接输入，Enter分隔"),
        "wildcard_operator": "=~",
    }
    NE_WILDCARD = {
        "operator": "!=",
        "label": "!=",
        "placeholder": _("请选择或直接输入，Enter分隔"),
        "wildcard_operator": "!=~",
    }
    LT = {"operator": "<", "label": "<", "placeholder": _("请选择或直接输入")}
    GT = {"operator": ">", "label": ">", "placeholder": _("请选择或直接输入")}
    LTE = {"operator": "<=", "label": "<=", "placeholder": _("请选择或直接输入")}
    GTE = {"operator": ">=", "label": ">=", "placeholder": _("请选择或直接输入")}
    EXISTS = {"operator": "exists", "label": _("存在"), "placeholder": _("确认字段已存在")}
    NOT_EXISTS = {"operator": "does not exists", "label": _("不存在"), "placeholder": _("确认字段不存在")}
    IS_TRUE = {"operator": "is true", "label": "is true", "placeholder": _("字段为true")}
    IS_FALSE = {"operator": "is false", "label": "is false", "placeholder": _("字段为false")}
    CONTAINS = {"operator": "contains", "label": _("包含"), "placeholder": _("请选择或直接输入，Enter分隔")}
    NOT_CONTAINS = {"operator": "not contains", "label": _("不包含"), "placeholder": _("请选择或直接输入，Enter分隔")}
    CONTAINS_MATCH_PHRASE = {
        "operator": "contains match phrase",
        "label": _("包含"),
        "placeholder": _("请选择或直接输入，Enter分隔"),
        "wildcard_operator": "=~",
    }
    NOT_CONTAINS_MATCH_PHRASE = {
        "operator": "not contains match phrase",
        "label": _("不包含"),
        "placeholder": _("请选择或直接输入，Enter分隔"),
        "wildcard_operator": "!=~",
    }
    ALL_CONTAINS_MATCH_PHRASE = {
        "operator": "all contains match phrase",
        "label": _("全部包含"),
        "placeholder": _("请选择或直接输入，Enter分隔"),
        "wildcard_operator": "&=~",
    }
    ALL_NOT_CONTAINS_MATCH_PHRASE = {
        "operator": "all not contains match phrase",
        "label": _("全部不包含"),
        "placeholder": _("请选择或直接输入，Enter分隔"),
        "wildcard_operator": "&!=~",
    }


OPERATORS = {
    "keyword": [
        OperatorEnum.EQ_WILDCARD,
        OperatorEnum.NE_WILDCARD,
        OperatorEnum.EXISTS,
        OperatorEnum.NOT_EXISTS,
        OperatorEnum.CONTAINS,
        OperatorEnum.NOT_CONTAINS,
    ],
    "text": [
        OperatorEnum.CONTAINS_MATCH_PHRASE,
        OperatorEnum.NOT_CONTAINS_MATCH_PHRASE,
        OperatorEnum.EXISTS,
        OperatorEnum.NOT_EXISTS,
    ],
    "integer": [
        OperatorEnum.EQ,
        OperatorEnum.NE,
        OperatorEnum.LT,
        OperatorEnum.LTE,
        OperatorEnum.GT,
        OperatorEnum.GTE,
        OperatorEnum.EXISTS,
        OperatorEnum.NOT_EXISTS,
    ],
    "long": [
        OperatorEnum.EQ,
        OperatorEnum.NE,
        OperatorEnum.LT,
        OperatorEnum.LTE,
        OperatorEnum.GT,
        OperatorEnum.GTE,
        OperatorEnum.EXISTS,
        OperatorEnum.NOT_EXISTS,
    ],
    "double": [
        OperatorEnum.EQ,
        OperatorEnum.NE,
        OperatorEnum.LT,
        OperatorEnum.LTE,
        OperatorEnum.GT,
        OperatorEnum.GTE,
        OperatorEnum.EXISTS,
        OperatorEnum.NOT_EXISTS,
    ],
    "date": [
        OperatorEnum.EQ,
        OperatorEnum.NE,
        OperatorEnum.LT,
        OperatorEnum.LTE,
        OperatorEnum.GT,
        OperatorEnum.GTE,
        OperatorEnum.EXISTS,
        OperatorEnum.NOT_EXISTS,
    ],
    "boolean": [OperatorEnum.IS_TRUE, OperatorEnum.IS_FALSE, OperatorEnum.EXISTS, OperatorEnum.NOT_EXISTS],
    "conflict": [
        OperatorEnum.EQ,
        OperatorEnum.NE,
        OperatorEnum.LT,
        OperatorEnum.LTE,
        OperatorEnum.GT,
        OperatorEnum.GTE,
        OperatorEnum.EXISTS,
        OperatorEnum.NOT_EXISTS,
    ],
    "flattened": [
        OperatorEnum.EQ_WILDCARD,
        OperatorEnum.NE_WILDCARD,
        OperatorEnum.EXISTS,
        OperatorEnum.NOT_EXISTS,
        OperatorEnum.CONTAINS,
        OperatorEnum.NOT_CONTAINS,
    ],
}

DEFAULT_INDEX_OBJECT_FIELDS_PRIORITY = ["__ext.io_kubernetes_pod", "serverIp", "ip"]

# 默认索引集字段配置名称
DEFAULT_INDEX_SET_FIELDS_CONFIG_NAME = _("默认")

# 压缩indices缓存key的长度
COMPRESS_INDICES_CACHE_KEY_LENGTH = 256

# 检索选项历史记录API返回数据数量大小
SEARCH_OPTION_HISTORY_NUM = 20

# 字段分析支持列表下载的最大数
MAX_FIELD_VALUE_LIST_NUM = 10000

# SQL模板
SQL_PREFIX = "SELECT minute1, COUNT(*) AS log_count"
SQL_SUFFIX = "GROUP BY minute1 ORDER BY minute1 DESC LIMIT 100"

# 日志检索条件到sql操作符的映射
SQL_CONDITION_MAPPINGS = {
    ">": ">",
    ">=": ">=",
    "<": "<",
    "<=": "<=",
    "=": "=",
    "!=": "!=",
    "=~": "LIKE",
    "&=~": "LIKE",
    "!=~": "NOT LIKE",
    "&!=~": "NOT LIKE",
    "contains": "LIKE",
    "not contains": "NOT LIKE",
    "contains match phrase": "MATCH_PHRASE",
    "not contains match phrase": "NOT MATCH_PHRASE",
    "all contains match phrase": "MATCH_PHRASE",
    "all not contains match phrase": "NOT MATCH_PHRASE",
    "is true": "IS TRUE",
    "is false": "IS FALSE",
}

# 图表分析

# es保留字符
ES_RESERVED_CHARACTERS = [
    "\\",
    "+",
    "-",
    "=",
    "&&",
    "||",
    ">",
    "<",
    "!",
    "(",
    ")",
    "{",
    "}",
    "[",
    "]",
    "^",
    '"',
    "~",
    "*",
    "?",
    ":",
    "/",
    " ",
]


class DataFlowResourceUsageType:
    online = "log_clustering_online"
    agg = "log_clustering_agg"


class AlertStatusEnum(ChoicesEnum):
    ALL = "ALL"
    ABNORMAL = "ABNORMAL"
    NOT_SHIELDED_ABNORMAL = "NOT_SHIELDED_ABNORMAL"
    MY_ASSIGNEE = "MY_ASSIGNEE"

    _choices_labels = (
        (ALL, _("全部")),
        (ABNORMAL, _("未恢复")),
        (NOT_SHIELDED_ABNORMAL, _("未恢复（未屏蔽）")),
        (MY_ASSIGNEE, _("我收到的")),
    )


MAX_WORKERS = 5


class DateFormat:
    """
    datetime库和arrow库的日期时间格式
    """

    DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S.%f"
    ARROW_FORMAT = "YYYY-MM-DD HH:mm:ss.SSSSSS"


class HighlightConfig:
    PRE_TAG = "<mark>"
    POST_TAG = "</mark>"


ES_ERROR_PATTERNS = [
    (r"ERROR DSL is|Lexical error at line|Failed to parse query|parse_exception", ESQuerySyntaxException),
    (r"No mapping found for \[(?P<field_name>.*?)] in order to sort on", FieldNoMappingException),
    (r"The length of \[(?P<field_name>.*?)] field.*?analyzed for highlighting", HighlightException),
    (r"The length \[\d+] of field \[(?P<field_name>.*?)].*?highlight", HighlightException),
    (r"Can't load fielddata on \[(?P<field_name>.*?)]", UnsupportedOperationException),
    (r"Set fielddata=true on \[(?P<field_name>.*?)] in order to load fielddata", UnsupportedOperationException),
    (
        r"connect_timeout|timed out after|Read timed out|context deadline exceeded|Gateway Time-out|Connection to .*? timed out",
        QueryServerUnavailableException,
    ),
    (r"index is empty with \[(?P<result_table_id>.*?)]", IndexMappingEmptyException),
    (r"too_many_buckets_exception.*?Trying to create too many buckets", TooManyBucketsException),
    (r"failed to parse date field", ParseDateFieldException),
]


class DorisFieldTypeEnum(Enum):
    BOOLEAN = "boolean"
    TINYINT = "tinyint"
    SMALLINT = "smallint"
    INT = "int"
    BIGINT = "bigint"
    LARGEINT = "largeint"
    FLOAT = "float"
    DOUBLE = "double"
    DECIMAL = "decimal"
    DATE = "date"
    DATETIME = "datetime"
    CHAR = "char"
    VARCHAR = "varchar"
    STRING = "string"
    ARRAY = "array"
    MAP = "map"
    STRUCT = "struct"
    JSON = "json"
    VARIANT = "variant"

    @classmethod
    def get_es_field_type(cls, field: dict) -> str:
        """
        获取ES字段类型，TINYINT、SMALLINT 先直接映射为integer
        """
        field_type_mapping = {
            cls.BOOLEAN.value: "boolean",
            cls.TINYINT.value: "integer",
            cls.SMALLINT.value: "integer",
            cls.INT.value: "integer",
            cls.BIGINT.value: "long",
            cls.FLOAT.value: "float",
            cls.DOUBLE.value: "double",
            cls.CHAR.value: "keyword",
            cls.VARCHAR.value: "keyword",
            cls.STRING.value: "keyword",
            cls.DATE.value: "date",
            cls.DATETIME.value: "date",
            cls.VARIANT.value: "object",
        }
        # 特殊判断 dtEventTimeStamp 默认为 date，开启了分词默认为 text
        if field.get("field_name") in {"dtEventTimeStamp", "time", "dtEventTimeStampNanos"}:
            return "date"
        if field.get("is_analyzed", False):
            return "text"
        field_type = field.get("field_type")
        if not field_type:
            return ""
        # 特殊判断 text 类型但未开启分词，视为 keyword
        if field_type == "text":
            return "keyword"
        # 去除字段长度信息 例如：varchar(32)、decimal(10,2)
        cleaned_type = re.sub(r"\(.*?\)", "", field_type)
        return field_type_mapping.get(cleaned_type, field_type)

    @classmethod
    def is_match_mode_field(cls, field: dict) -> bool:
        """判断 Doris 字段是否支持匹配模式。"""

        if field.get("is_analyzed", False):
            return False
        field_type = re.sub(r"\(.*?\)", "", str(field.get("field_type") or "")).strip().lower()
        return field_type in {"text", cls.STRING.value}


# Doris 侧可能出现在字段类型里的 SQL 类型名，供混挂索引组判定使用。
DORIS_SQL_FIELD_TYPES = frozenset(item.value for item in DorisFieldTypeEnum)

# 页面可识别的 ES 字段类型，与 web/src/store/constant.js 的 fieldTypeMap 键严格对齐。
# 任一侧新增类型都必须同步修改，并由对应的白名单一致性用例固化。
ES_FIELD_TYPES = frozenset(
    {
        "any",
        "number",
        "integer",
        "double",
        "float",
        "keyword",
        "long",
        "text",
        "date",
        "date_nanos",
        "boolean",
        "conflict",
        "__virtual__",
        "object",
        "flattened",
    }
)

# 仅供混挂索引组的字段规范化使用，不得并入 DorisFieldTypeEnum.get_es_field_type。
# 后者同时被原生 Doris 分支与 apps/log_search/export/query.py 的导出时间字段判定使用，
# 修改其映射表会改变这两条链路的既有行为。
MIXED_STORAGE_EXTRA_TYPE_MAP = {
    "largeint": "long",
    "decimal": "double",
    "array": "object",
    "map": "object",
    "struct": "object",
    "json": "object",
}


class MixedStorageFieldTypeNormalizer:
    """把混挂索引组里 UQ 返回的 SQL 类型规范化为页面可识别的 ES 类型。

    用于 UnifyQueryMappingHandler.get_final_fields() 的 is_doris=False 分支与快照兜底分支。
    判定与转换共用同一清洗实现，且不修改 DorisFieldTypeEnum 的既有映射表。
    """

    @staticmethod
    def _clean_field_type(field_type: str) -> str:
        """清洗类型字符串，返回小写且不带参数的类型名。

        去除圆括号内的长度或精度信息，并截取尖括号之前的类型前缀，例如
        varchar(32) -> varchar、decimal(10,2) -> decimal、array<int> -> array。

        :param field_type: UQ 返回的原始字段类型
        :return: 清洗后的类型名；空值或非字符串返回空字符串
        """
        if not field_type or not isinstance(field_type, str):
            return ""
        value = re.sub(r"\(.*?\)", "", field_type.strip().lower())
        return value.split("<", 1)[0].strip()

    @classmethod
    def is_sql_field_type(cls, field_type: str) -> bool:
        """判断字段类型是否为需要规范化的 SQL 类型。

        :param field_type: UQ 返回的原始字段类型
        :return: 属于 SQL 类型且不是页面已可识别的类型时返回 True
        """
        cleaned_type = cls._clean_field_type(field_type)
        if not cleaned_type:
            return False
        is_declared = cleaned_type in DORIS_SQL_FIELD_TYPES
        is_extra = cleaned_type in MIXED_STORAGE_EXTRA_TYPE_MAP
        return (is_declared or is_extra) and cleaned_type not in ES_FIELD_TYPES

    @classmethod
    def normalize_field_type(cls, field: dict) -> str:
        """把单个字段的 SQL 类型规范化为页面可识别的 ES 类型。

        保持幂等：非 SQL 类型原样返回。先查混挂专用映射表，未命中时复用
        DorisFieldTypeEnum.get_es_field_type 的既有映射。

        :param field: 字段字典，至少包含 field_type，可含 field_name、is_analyzed
        :return: 规范化后的字段类型；非 SQL 类型原样返回
        """
        field_type = field.get("field_type")
        if not cls.is_sql_field_type(field_type):
            return field_type
        cleaned_type = cls._clean_field_type(field_type)
        extra_type = MIXED_STORAGE_EXTRA_TYPE_MAP.get(cleaned_type)
        if extra_type:
            return extra_type
        return DorisFieldTypeEnum.get_es_field_type(field)


LOG_BUILT_IN_FIELD_LIST = [
    "gseIndex",
    "gseindex",
    "iterationIndex",
    "iterationindex",
    "_iteration_idx",
    "__dist_01",
    "__dist_03",
    "__dist_05",
    "__dist_07",
    "__dist_09",
    "__log_signature",
    "__log_cluster_publish_revision",
    "__ipv6__",
    "__parse_failure",
    "time",
    "__module__",
    "__set__",
    "__ipv6__",
    "__shard_key__",
    "__unique_key__",
    "__bcs_cluster_name__",
]


class LogBuiltInFieldTypeEnum:
    """
    日志内置字段枚举类
    """

    @classmethod
    def get_choices(cls):
        return LOG_BUILT_IN_FIELD_LIST

    @classmethod
    def get_choices_list_dict(cls):
        return [{"id": key, "name": key} for key in LOG_BUILT_IN_FIELD_LIST if key]


class LogAccessTypeEnum(ChoicesEnum):
    """
    日志接入类型枚举
    """

    LINUX = "linux"
    WIN_EVENT = "winevent"
    CONTAINER_FILE = "container_file"
    CONTAINER_STDOUT = "container_stdout"
    BKDATA = "bkdata"
    ES = "es"
    CUSTOM_REPORT = "custom_report"

    _choices_labels = (
        (LINUX, _("主机日志")),
        (WIN_EVENT, _("Windows Event 日志")),
        (CONTAINER_FILE, _("容器文件采集")),
        (CONTAINER_STDOUT, _("容器标准输出")),
        (BKDATA, _("计算平台")),
        (ES, _("第三方ES")),
        (CUSTOM_REPORT, _("自定义上报")),
    )

    @classmethod
    def get_log_access_type(
        cls, scenario_id: str, collector_scenario_id: str, environment: str, container_collector_type: str
    ) -> str:
        """
        判断接入类型
        """
        from apps.log_search.models import Scenario

        if scenario_id:
            if scenario_id == Scenario.BKDATA:
                return cls.BKDATA.value
            if scenario_id == Scenario.ES:
                return cls.ES.value

        elif environment == Environment.CONTAINER:
            if container_collector_type in [ContainerCollectorType.CONTAINER, ContainerCollectorType.NODE]:
                return cls.CONTAINER_FILE.value
            elif container_collector_type == ContainerCollectorType.STDOUT:
                return cls.CONTAINER_STDOUT.value

        elif collector_scenario_id:
            if collector_scenario_id == CollectorScenarioEnum.CUSTOM.value:
                return cls.CUSTOM_REPORT.value
            if collector_scenario_id in [CollectorScenarioEnum.ROW.value, CollectorScenarioEnum.SECTION.value]:
                return cls.LINUX.value
            if collector_scenario_id == CollectorScenarioEnum.WIN_EVENT.value:
                return cls.WIN_EVENT.value
        return ""

    @classmethod
    def get_original_fields(cls, log_access_type: str) -> dict:
        """
        根据日志接入类型获取原始字段
        """
        from apps.log_search.models import Scenario

        scenario_id_list = []
        collector_scenario_id_list = []
        environment_list = []
        container_collector_type_list = []

        if log_access_type == cls.LINUX.value:
            environment_list.append(Environment.LINUX)
            collector_scenario_id_list.extend([CollectorScenarioEnum.ROW.value, CollectorScenarioEnum.SECTION.value])
        elif log_access_type == cls.WIN_EVENT.value:
            collector_scenario_id_list.append(CollectorScenarioEnum.WIN_EVENT.value)
        elif log_access_type == cls.CONTAINER_FILE.value:
            environment_list.append(Environment.CONTAINER)
            container_collector_type_list.extend([ContainerCollectorType.CONTAINER, ContainerCollectorType.NODE])
        elif log_access_type == cls.CONTAINER_STDOUT.value:
            environment_list.append(Environment.CONTAINER)
            container_collector_type_list.append(ContainerCollectorType.STDOUT)
        elif log_access_type == cls.BKDATA.value:
            scenario_id_list.append(Scenario.BKDATA)
        elif log_access_type == cls.ES.value:
            scenario_id_list.append(Scenario.ES)
        elif log_access_type == cls.CUSTOM_REPORT.value:
            collector_scenario_id_list.append(CollectorScenarioEnum.CUSTOM.value)

        return {
            "scenario_id_list": scenario_id_list,
            "collector_scenario_id_list": collector_scenario_id_list,
            "environment_list": environment_list,
            "container_collector_type_list": container_collector_type_list,
        }


class CollectStatusEnum(ChoicesEnum):
    """
    采集状态枚举
    """

    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    TERMINATED = "terminated"
    UNKNOWN = "unknown"

    _choices_labels = (
        (RUNNING, _("部署中")),
        (SUCCESS, _("正常")),
        (FAILED, _("异常")),
        (TERMINATED, _("停用")),
        (UNKNOWN, _("未知")),
    )

    @classmethod
    def get_collect_status(cls, original_status) -> str:
        """将旧的采集状态转换为新的采集状态"""
        if not original_status:
            return ""
        elif original_status == CollectStatus.SUCCESS:
            return cls.SUCCESS.value
        elif original_status == CollectStatus.FAILED:
            return cls.FAILED.value
        elif original_status == CollectStatus.TERMINATED:
            return cls.TERMINATED.value
        elif original_status == CollectStatus.UNKNOWN:
            return cls.UNKNOWN.value
        else:
            return cls.RUNNING.value

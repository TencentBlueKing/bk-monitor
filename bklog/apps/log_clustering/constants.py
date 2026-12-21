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

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.utils import ChoicesEnum

DEFAULT_NEW_CLS_HOURS = 24

CONTENT_PATTERN_INDEX = 1
LATEST_PUBLISH_STATUS = "latest"
PATTERN_SIGNATURE_INDEX = 5
PATTERN_INDEX = 0
ORIGIN_LOG_INDEX = 3

HOUR_MINUTES = 60
PERCENTAGE_RATE = 100
MIN_COUNT = 0
DOUBLE_PERCENTAGE = 100
EX_MAX_SIZE = 10000
IS_NEW_PATTERN_PREFIX = "is_new_class"
AGGS_FIELD_PREFIX = "__dist"
NEW_CLASS_FIELD_PREFIX = "dist"

NEW_CLASS_SENSITIVITY_FIELD = "sensitivity"
SIGNATURE_FIELD = "signature"
DEFAULT_SIGNATURE_FORMAT_UDF = "udf_single_signature_format_java"
QUIX_SIGNATURE_FIELD = "__log_signature"
NEW_CLASS_QUERY_FIELDS = [SIGNATURE_FIELD]
NEW_CLASS_QUERY_TIME_RANGE = "customized"
NEW_CLASS_ALERT_SEARCH_PAGE_SIZE = 5000
NO_DATA_ALERT_DIMENSION_KEY = "__NO_DATA_DIMENSION__"
NO_DATA_ALERT_DEDUPE_KEY = f"tags.{NO_DATA_ALERT_DIMENSION_KEY}"

CLUSTERING_CONFIG_EXCLUDE = ["sample_set_id", "model_id"]
CLUSTERING_CONFIG_DEFAULT = "default_clustering_config"
CLUSTERING_REMARK_GROUP_FALLBACK_BIZ_ID_BLACK_LIST = "remark_group_fallback_biz_id_black_list"

DEFAULT_CLUSTERING_FIELDS = "log"
DEFAULT_IS_CASE_SENSITIVE = 0

SAMPLE_SET_SLEEP_TIMER = 15 * 60

DEFULT_FILTER_NOT_CLUSTERING_OPERATOR = "is not"

NOTICE_RECEIVER = "user"

#  查找策略page_size 设置
DEFAULT_PAGE = 1
MAX_STRATEGY_PAGE_SIZE = 100

DEFAULT_SCENARIO = "other_rt"
DEFAULT_LABEL = [_("日志平台日志聚类告警")]
DEFAULT_NOTIFY_RECEIVER_TYPE = "user"
DEFAULT_NOTICE_WAY = {"3": ["rtx"], "2": ["rtx"], "1": ["rtx"]}
DEFAULT_NO_DATA_CONFIG = {"level": 2, "continuous": 10, "is_enabled": False, "agg_dimension": []}
DEFAULT_EXPRESSION = "a"
DEFAULT_DATA_SOURCE_LABEL = "bk_log_search"
DEFAULT_DATA_SOURCE_LABEL_BKDATA = "bk_data"
DEFAULT_DATA_TYPE_LABEL = "log"
DEFAULT_DATA_TYPE_LABEL_BKDATA = "time_series"
DEFAULT_AGG_METHOD_BKDATA = "COUNT"
DEFAULT_AGG_INTERVAL = 60
DEFAULT_TIME_FIELD = "dtEventTimeStamp"
DEFAULT_ALGORITHMS = [
    {"type": "Threshold", "level": 2, "config": [[{"method": "gte", "threshold": 1}]], "unit_prefix": ""}
]
DEFAULT_CLUSTERING_ITEM_NAME = _("日志聚类新类(近24H)")
DEFAULT_METRIC = "event_time"

# 保存告警策略 v3部分参数
DEFAULT_AGG_METHOD = "SUM"
ITEM_NAME_CLUSTERING = "SUM(log_count)"
ITEM_NAME_NEW_CLASS = f"COUNT({SIGNATURE_FIELD})"
DEFAULT_METRIC_CLUSTERING = "log_count"
ALARM_INTERVAL_CLUSTERING = 7200
# 数量突增告警
AGG_DIMENSION_NORMAL = ["__dist_05"]
CLUSTERED_LOG_AGG_CONDITION = [
    {"key": "__dist_05", "dimension_name": "__dist_05", "value": [""], "method": "neq", "condition": "and"}
]
# 日志聚类小型化告警统一使用 signature 签名字段
QUIX_AGG_DIMENSION_NORMAL = [SIGNATURE_FIELD]
QUIX_CLUSTERED_LOG_AGG_CONDITION = [
    {"key": SIGNATURE_FIELD, "dimension_name": SIGNATURE_FIELD, "value": [""], "method": "exists", "condition": "and"}
]
# 新类告警
LEGACY_NEW_CLASS_AGG_DIMENSION = ["sensitivity", SIGNATURE_FIELD]
LEGACY_NEW_CLASS_AGG_CONDITION = [
    {"key": "sensitivity", "dimension_name": "sensitivity", "value": ["__dist_05"], "method": "eq", "condition": "and"}
]
NEW_SERIES_ALGORITHM_TYPE = "NewSeries"
NEW_SERIES_THRESHOLD_CONFIG_KEY = "threshold"
TRIGGER_CONFIG = {
    "count": 1,
    "check_window": 5,
    "uptime": {"calendars": [], "time_ranges": [{"start": "00:00", "end": "23:59"}]},
}

DETECTS = [
    {
        "level": 2,
        "expression": "",
        "trigger_config": TRIGGER_CONFIG,
        "recovery_config": {"check_window": 5},
        "connector": "and",
    }
]

DEFAULT_ALERT_NOTICE = [
    {
        "time_range": "00:00:00--23:59:00",
        "notify_config": [
            {"notice_ways": [{"name": "rtx"}], "level": 3},
            {"notice_ways": [{"name": "rtx"}], "level": 2},
            {"notice_ways": [{"name": "rtx"}], "level": 1},
        ],
    }
]

DEFAULT_ACTION_NOTICE = [
    {
        "time_range": "00:00:00--23:59:00",
        "notify_config": [
            {"notice_ways": [{"name": "rtx"}], "phase": 3},
            {"notice_ways": [{"name": "rtx"}], "phase": 2},
            {"notice_ways": [{"name": "rtx"}], "phase": 1},
        ],
    }
]

DEFAULT_MENTION_LIST = [{"id": "all", "display_name": "all", "type": "group"}]

DEFAULT_DETECTS = [
    {
        "level": 2,
        "expression": "",
        "trigger_config": {"count": 1, "check_window": 5},
        "recovery_config": {"check_window": 5},
        "connector": "and",
    }
]
DEFAULT_ACTION_TYPE = "notice"
DEFAULT_ACTION_CONFIG = {
    "alarm_start_time": "00:00:00",
    "alarm_end_time": "23:59:59",
    "alarm_interval": 1440,
    "send_recovery_alarm": False,
}
NOT_NEED_EDIT_NODES = ["format_signature"]

_CLUSTERING_NOTICE_HEADER = """
{{content.level}}
{{content.begin_time}}
{{content.time}}
{{content.duration}}
{{content.target_type}}
{{content.data_source}}
{{content.current_value}}
{{content.biz}}
{{content.target}}
{{content.dimension}}
{{content.detail}}
"""

DEFAULT_PATTERN_MONITOR_MSG = (
    _CLUSTERING_NOTICE_HEADER
    + """
**内容:** 日志聚类检测到异常, 异常类型: {{alarm.bkm_info.alert_msg}}, 近 {{ (strategy.items[0].query_configs[0]["agg_interval"]\
 / 60) | int }} 分钟出现次数 ({{alarm.current_value | int }})
**负责人:** {{ json.loads(alarm.related_info)["owners"] or '无' }}
**备注:** {% if "remark_text" in json.loads(alarm.related_info) %}{{ json.loads(alarm.related_info)["remark_text"] }}\
【{{ json.loads(alarm.related_info)["remark_time"] }}】({{ json.loads(alarm.related_info)["remark_user"] }} ){% else %}\
 无 {% endif %}
**日志示例:** {{ json.loads(alarm.related_info)["log"] }}
[更多日志]({{ json.loads(alarm.related_info)["bklog_link"] }})
"""
)

# NewSeries 事件没有 BKData 异常类型。解析完整关联信息，避免长日志截断后续的备注和跳转链接。
NEW_SERIES_NOTICE_TEMPLATE = (
    _CLUSTERING_NOTICE_HEADER
    + """
**内容:** 日志聚类检测到新类，近 {{ (strategy.items[0].query_configs[0]["agg_interval"] / 60) | int }} 分钟出现次数 ({{alarm.current_value | int }})
**负责人:** {{ alarm.log_related_fields.owners or '无' }}
**备注:** {% if alarm.log_related_fields.remark_text %}{{ alarm.log_related_fields.remark_text }}【{{ alarm.log_related_fields.remark_time }}】({{ alarm.log_related_fields.remark_user }} ){% else %}无{% endif %}
**日志示例:** {{ (alarm.log_related_fields.log or '无') | truncate(1024, true, '...', 0) }}
{% if alarm.log_related_fields.bklog_link %}[更多日志]({{ alarm.log_related_fields.bklog_link }}){% endif %}
"""
)

GROUP_NORMAL_NOTICE_TEMPLATE = (
    _CLUSTERING_NOTICE_HEADER
    + """
**内容:** 日志聚类检测到数量突增异常, 异常类型: {{alarm.bkm_info.alert_msg}}, 近 {{ (strategy.items[0].query_configs[0]["agg_interval"] / 60) | int }} 分钟出现次数 ({{alarm.current_value | int }})
**负责人:** {{ alarm.log_related_fields.owners or '无' }}
**备注:** {% if alarm.log_related_fields.remark_text %}{{ alarm.log_related_fields.remark_text }}【{{ alarm.log_related_fields.remark_time }}】({{ alarm.log_related_fields.remark_user }} ){% else %}无{% endif %}
**日志示例:** {{ (alarm.log_related_fields.log or '无') | truncate(1024, true, '...', 0) }}
{% if alarm.log_related_fields.bklog_link %}[更多日志]({{ alarm.log_related_fields.bklog_link }}){% endif %}
"""
)

# 组级单 Pattern 模板使用结构化日志关联字段，不解析可能被截断的 related_info。
GROUP_PATTERN_NOTICE_TEMPLATE = (
    _CLUSTERING_NOTICE_HEADER
    + """
**Pattern:** {{ alarm.log_related_fields.pattern or '' }}
**负责人:** {{ alarm.log_related_fields.owners or '无' }}
**备注:** {% if alarm.log_related_fields.remark_text %}{{ alarm.log_related_fields.remark_text }}【{{ alarm.log_related_fields.remark_time }}】({{ alarm.log_related_fields.remark_user }} ){% else %}无{% endif %}
**日志示例:** {{ (alarm.log_related_fields.log or '无') | truncate(1024, true, '...', 0) }}
{% if alarm.log_related_fields.bklog_link %}[更多日志]({{ alarm.log_related_fields.bklog_link }}){% endif %}
"""
)

PATTERN_MONITOR_MSG_BY_SWITCH = """
{{content.level}}
{{content.begin_time}}
{{content.time}}
{{content.duration}}
{{content.target_type}}
{{content.data_source}}
{{content.content}}
{{content.current_value}}
{{content.biz}}
{{content.target}}
{{content.dimension}}
{{content.detail}}
{{content.assign_detail}}
{{content.related_info}}
"""


class StrategiesType:
    NEW_CLS_strategy = "new_cls_strategy"
    NORMAL_STRATEGY = "normal_strategy"


class StrategiesAlarmLevelEnum(ChoicesEnum):
    CRITICAL = 1
    WARNING = 2
    REMIND = 3

    _choices_labels = (
        (CRITICAL, gettext_lazy("致命")),
        (WARNING, gettext_lazy("预警")),
        (REMIND, gettext_lazy("提醒")),
    )


class YearOnYearEnum(ChoicesEnum):
    NOT = 0
    ONE_HOUR = 1
    TWO_HOUR = 2
    THREE_HOUR = 3
    SIX_HOUR = 6
    HALF_DAY = 12
    ONE_DAY = 24

    _choices_labels = (
        (NOT, gettext_lazy("不比对")),
        (ONE_HOUR, gettext_lazy("1小时前")),
        (TWO_HOUR, gettext_lazy("2小时前")),
        (THREE_HOUR, gettext_lazy("3小时前")),
        (SIX_HOUR, gettext_lazy("6小时前")),
        (HALF_DAY, gettext_lazy("12小时前")),
        (ONE_DAY, gettext_lazy("24小时前")),
    )


class PatternEnum(ChoicesEnum):
    LEVEL_05 = "05"

    _choices_labels = ((LEVEL_05, "LEVEL_05"),)


class ActionEnum(ChoicesEnum):
    CREATE = "create"
    DELETE = "delete"

    @classmethod
    def get_choices(cls) -> tuple:
        return (
            cls.CREATE.value,
            cls.DELETE.value,
        )


class StorageTypeEnum(ChoicesEnum):
    ELASTICSEARCH = "elasticsearch"
    DORIS = "doris"

    _choices_labels = (
        (ELASTICSEARCH, _("Elasticsearch")),
        (DORIS, _("Doris")),
    )


class ClusteringRuntimePhaseEnum(ChoicesEnum):
    """轻量化聚类运行阶段"""

    ENABLING = "enabling"
    RUNNING = "running"
    UPDATING = "updating"
    DISABLING = "disabling"
    STOPPED = "stopped"
    REOPENING = "reopening"

    _choices_labels = (
        (ENABLING, _("开启中")),
        (RUNNING, _("运行中")),
        (UPDATING, _("更新中")),
        (DISABLING, _("关闭中")),
        (STOPPED, _("已关闭")),
        (REOPENING, _("重开中")),
    )


class ClusteringOperationTypeEnum(ChoicesEnum):
    """轻量化聚类控制操作类型"""

    ENABLE = "enable"
    UPDATE = "update"
    UPDATE_MODEL = "update_model"
    DISABLE = "disable"
    REOPEN = "reopen"

    _choices_labels = (
        (ENABLE, _("开启")),
        (UPDATE, _("更新过滤规则")),
        (UPDATE_MODEL, _("更新模型参数")),
        (DISABLE, _("关闭")),
        (REOPEN, _("重开")),
    )


class ClusteringOperationStatusEnum(ChoicesEnum):
    """轻量化聚类控制操作状态"""

    PENDING = "pending"
    RUNNING = "running"
    AWAITING_RECEIPT = "awaiting_receipt"
    FAILED = "failed"
    SUCCESS = "success"
    CANCELED = "canceled"

    _choices_labels = (
        (PENDING, _("等待执行")),
        (RUNNING, _("执行中")),
        (AWAITING_RECEIPT, _("配置已下发，待采用确认")),
        (FAILED, _("失败")),
        (SUCCESS, _("成功")),
        (CANCELED, _("已取消")),
    )

    @classmethod
    def unfinished_statuses(cls) -> tuple:
        # 失败的操作需要原样续跑或显式取消，期间同索引不能开始新的控制操作
        return cls.PENDING.value, cls.RUNNING.value, cls.AWAITING_RECEIPT.value, cls.FAILED.value

    @classmethod
    def runnable_statuses(cls) -> tuple:
        return cls.PENDING.value, cls.RUNNING.value, cls.AWAITING_RECEIPT.value


# 日志聚类失败重试次数
MAX_FAILED_REQUEST_RETRY = 3


class SubscriptionTypeEnum(ChoicesEnum):
    EMAIL = "email"
    WECHAT = "wechat"

    _choices_labels = (
        (EMAIL, _("邮件")),
        (WECHAT, _("企业微信")),
    )


class YearOnYearChangeEnum(ChoicesEnum):
    ALL = "all"
    RISE = "rise"
    DECLINE = "decline"

    _choices_labels = (
        (ALL, _("所有")),
        (RISE, _("上升")),
        (DECLINE, _("下降")),
    )


class LogColShowTypeEnum(ChoicesEnum):
    PATTERN = "pattern"
    LOG = "log"

    _choices_labels = (
        (PATTERN, _("PATTERN模式")),
        (LOG, _("采样日志")),
    )


class FrequencyTypeEnum(ChoicesEnum):
    MINUTE = 1
    DAY = 2
    WEEK = 3


class RemarkConfigEnum(ChoicesEnum):
    ALL = "all"
    NO_REMARK = "no_remark"
    REMARKED = "remarked"

    _choices_labels = (
        (ALL, _("全部")),
        (NO_REMARK, _("未备注")),
        (REMARKED, _("已备注")),
    )


class OwnerConfigEnum(ChoicesEnum):
    ALL = "all"
    NO_OWNER = "no_owner"
    OWNER = "owner"

    _choices_labels = (
        (ALL, _("全部")),
        (NO_OWNER, _("未指定责任人")),
        (OWNER, _("指定责任人")),
    )


class RegexRuleTypeEnum(ChoicesEnum):
    CUSTOMIZE = "customize"
    TEMPLATE = "template"

    _choices_labels = (
        (CUSTOMIZE, _("自定义")),
        (TEMPLATE, _("模板")),
    )

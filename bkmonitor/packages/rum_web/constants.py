"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from functools import cached_property

from django.utils.translation import gettext_lazy as _

from constants.apm import CachedEnum
from semconv.rum.constants import RumSpanType
from semconv.rum.common import COUNT_FIELDS, LIFECYCLE_FIELDS
from semconv.rum.session import SessionSpec
from semconv.rum.view import ViewSpec


# 告警级别常量
class AlertLevel:
    ERROR = 1
    WARN = 2
    INFO = 3


# 告警状态常量
class AlertStatus:
    ABNORMAL = "ABNORMAL"
    RECOVERED = "RECOVERED"


# 数据状态常量
class DataStatus:
    NORMAL = "normal"
    NO_DATA = "no_data"
    DISABLED = "disabled"


# 无数据告警策略配置 key
NODATA_ERROR_STRATEGY_CONFIG_KEY = "nodata_error_strategy_id"

# 无数据告警检测周期（分钟）
DEFAULT_NO_DATA_PERIOD = 10

# 默认 QPS 限制
DEFAULT_RUM_APP_QPS = 500

# 默认 Apdex 配置（单位 ms）
DEFAULT_RUM_APDEX_CONFIG = {
    "apdex_api_request": 500,
    "apdex_view_load": 500,
}

# 应用列表异步指标列名
ASYNC_COLUMN_LCP_P75 = "lcp_p75"
ASYNC_COLUMN_JS_ERROR_RATE = "js_error_rate"
ASYNC_COLUMN_API_FAIL_RATE = "api_fail_rate"

# 首页应用列表异步指标列名选择
ASYNC_COLUMN_CHOICES = [ASYNC_COLUMN_LCP_P75, ASYNC_COLUMN_JS_ERROR_RATE, ASYNC_COLUMN_API_FAIL_RATE]


class DefaultSetupConfig:
    """RUM 创建应用默认配置"""

    DEFAULT_ES_RETENTION_DAYS = 7
    DEFAULT_ES_NUMBER_OF_REPLICAS = 1
    DEFAULT_ES_RETENTION_DAYS_MAX = 7
    DEFAULT_ES_NUMBER_OF_REPLICAS_MAX = 3
    PRIVATE_ES_RETENTION_DAYS_MAX = 30
    PRIVATE_ES_NUMBER_OF_REPLICAS_MAX = 10


class BizConfigKey:
    """业务级配置键名"""

    DEFAULT_ES_RETENTION_DAYS_MAX = "default_es_retention_days_max"
    PRIVATE_ES_RETENTION_DAYS_MAX = "private_es_retention_days_max"
    DEFAULT_ES_NUMBER_OF_REPLICAS_MAX = "default_es_number_of_replicas_max"
    PRIVATE_ES_NUMBER_OF_REPLICAS_MAX = "private_es_number_of_replicas_max"


RUM_WEB_CLIENT_CHOICES = [
    "web",
]


class CalculationMethod:
    # 健康度
    APDEX = "apdex"


class Apdex:
    DIMENSION_KEY = "apdex_type"
    SATISFIED = "satisfied"
    TOLERATING = "tolerating"
    FRUSTRATED = "frustrated"
    ERROR = "error"

    @classmethod
    def get_label_by_key(cls, key: str):
        return {cls.SATISFIED: _("满意"), cls.TOLERATING: _("可容忍"), cls.FRUSTRATED: _("烦躁期")}.get(key, key)

    @classmethod
    def get_status_by_key(cls, key: str):
        return {
            cls.SATISFIED: {"type": Status.SUCCESS, "text": cls.get_label_by_key(key)},
            cls.TOLERATING: {"type": Status.WAITING, "text": cls.get_label_by_key(key)},
            cls.FRUSTRATED: {"type": Status.FAILED, "text": cls.get_label_by_key(key)},
        }.get(key, {"type": None, "text": "--"})


class Status:
    """状态"""

    NORMAL = "normal"
    WARNING = "warning"
    FAILED = "failed"
    SUCCESS = "success"
    DISABLED = "disabled"
    WAITING = "waiting"

    @classmethod
    def get_label_by_key(cls, key: str):
        return {
            cls.NORMAL: _("正常"),
            cls.WARNING: _("预警"),
            cls.FAILED: _("异常"),
            cls.SUCCESS: _("成功"),
            cls.DISABLED: _("禁用"),
            cls.WAITING: _("等待"),
        }.get(key, key)


RUM_APPLICATION_DEFAULT_METRIC = {
    "lcp_p75": 0.0,
    "js_error_rate": 0.0,
    "api_fail_rate": 0.0,
}

# RUM 应用列表页, 应用相关指标 key -> BKMONITOR_{PLATFORM}_{ENVIRONMENT}_RUM_APPLICATION_METRIC_{bk_biz_id}_{application_id}
RUM_APPLICATION_METRIC = "BKMONITOR_{}_{}_RUM_APPLICATION_METRIC_{}_{}"


class RumQueryMode(CachedEnum):
    """RUM 查询层级模式"""

    SPAN = "span"
    VIEW = "view"
    SESSION = "session"

    @cached_property
    def label(self) -> str:
        return self.value

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class RumGroupName(CachedEnum):
    """RUM 计算组"""

    ORIGIN = "origin"

    @cached_property
    def label(self) -> str:
        return {self.ORIGIN.value: _("原始字段")}.get(self.value, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


# RUM 检索页分组配置（新协议：每个分组含 name、alias、fields 列表）
# fields 列表中每项为字段名，view_config 构建时会从 query_fields 结果中填充完整字段信息
# supported_span_types：该分组适用的 Span 类型列表，前端据此在切换类型时折叠不相关分组
RUM_SEARCH_PAGE_GROUPS: dict[str, list[dict]] = {
    "span": [
        {
            "name": "COMMON",
            "alias": _("公共字段"),
            "supported_span_types": RumSpanType.values(),
            "field_names": [
                "kind",
                "span_name",
                "attributes.span_type",
                "elapsed_time",
                "status.code",
            ],
        },
        {
            "name": "APP_VERSION",
            "alias": _("应用 & 版本"),
            "supported_span_types": RumSpanType.values(),
            "field_names": [
                "resource.service.name",
                "resource.service.version",
                "resource.deployment.environment.name",
                "resource.telemetry.sdk.version",
                "resource.telemetry.sdk.language",
                "resource.telemetry.sdk.name",
            ],
        },
        {
            "name": "DEVICE_BROWSER",
            "alias": _("终端 & 浏览器"),
            "supported_span_types": RumSpanType.values(),
            "field_names": [
                "resource.device.type",
                "resource.user_agent.name",
                "resource.user_agent.version",
                "resource.user_agent.os.name",
                "virtual.browser",
                "virtual.viewport",
            ],
        },
        {
            "name": "NETWORK_GEO",
            "alias": _("网络 & 地域"),
            "supported_span_types": RumSpanType.values(),
            "field_names": [
                "attributes.network.connection.type",
                "attributes.network.effective_type",
                "virtual.network",
            ],
        },
        {
            "name": "USER",
            "alias": _("用户"),
            "supported_span_types": RumSpanType.values(),
            "field_names": [
                "attributes.user.id",
            ],
        },
        {
            "name": "RESOURCE",
            "alias": _("资源加载"),
            "supported_span_types": [RumSpanType.RESOURCE.value],
            "field_names": [
                "attributes.resource.type",
                "attributes.url.template",
                "attributes.url.full",
                "attributes.http.request.method",
                "attributes.http.response.status_code",
                "attributes.resource.size",
                "attributes.resource.protocol",
            ],
        },
        {
            "name": "WEBSOCKET",
            "alias": "WebSocket",
            "supported_span_types": [RumSpanType.WEBSOCKET.value],
            "field_names": [
                "attributes.websocket.phase",
                "attributes.websocket.connection.id",
                "attributes.websocket.error.phase",
                "attributes.websocket.close.code",
                "attributes.websocket.close.was_clean",
                "attributes.websocket.close.reason",
            ],
        },
        {
            "name": "VIEW",
            "alias": _("视图"),
            "supported_span_types": [RumSpanType.VIEW.value],
            "field_names": [
                "attributes.view.referrer",
                "attributes.view.url_template",
            ],
        },
        {
            "name": "ACTION",
            "alias": _("用户交互"),
            "supported_span_types": [RumSpanType.ACTION.value],
            "field_names": [
                "attributes.action.type",
                "attributes.action.target.name",
            ],
        },
        {
            "name": "WEB_VITALS",
            "alias": _("网页指标（Web Vitals）"),
            "supported_span_types": [RumSpanType.VITAL.value],
            "field_names": [
                "CLS",
                "INP",
                "LCP",
                "FCP",
                "TTFB",
            ],
        },
    ],
    "view": [],
    "session": [],
}


# 分组沿用 Span 页协议，字段集合以聚合层语义目录为准。
for _mode, _spec in (("view", ViewSpec), ("session", SessionSpec)):
    _names = {field.field_name for field in _spec.fields()}
    RUM_SEARCH_PAGE_GROUPS[_mode] = [
        {
            "name": group["name"],
            "alias": group["alias"],
            "field_names": (["app_name"] if group["name"] == "APP_VERSION" else [])
            + [name for name in group["field_names"] if name in _names],
        }
        for group in RUM_SEARCH_PAGE_GROUPS["span"]
        if group["name"] in {"APP_VERSION", "DEVICE_BROWSER", "NETWORK_GEO", "USER"}
    ] + [
        {
            "name": "SESSION",
            "alias": _("会话"),
            "field_names": [
                field.field_name for field in _spec.fields() if field.field_name.startswith("attributes.session.")
            ],
        },
        {
            "name": "VIEW",
            "alias": _("视图"),
            "field_names": [
                field.field_name
                for field in _spec.fields()
                if field.field_name.startswith("attributes.view.")
                or field.field_name in {"enter_url_template", "exit_url_template"}
            ],
        },
        {
            "name": "TIMING",
            "alias": _("页面时序"),
            "field_names": [
                field.field_name for field in _spec.fields() if field.field_name.startswith("attributes.timing.")
            ],
        },
        {
            "name": "WEB_VITALS",
            "alias": _("网页指标（Web Vitals）"),
            "field_names": [field.field_name for field in _spec.fields() if field.field_name.startswith("web_vitals.")],
        },
        {
            "name": "COUNTS",
            "alias": _("数量统计"),
            "field_names": (["view_count"] if _mode == "session" else [])
            + [field.field_name for field in COUNT_FIELDS],
        },
        {"name": "LIFECYCLE", "alias": _("生命周期"), "field_names": [field.field_name for field in LIFECYCLE_FIELDS]},
    ]
    RUM_SEARCH_PAGE_GROUPS[_mode] = [group for group in RUM_SEARCH_PAGE_GROUPS[_mode] if group["field_names"]]

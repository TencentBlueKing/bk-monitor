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
from semconv.constants import SpanKind

SPAN_TYPE_COMMON_DISPLAY_FIELDS = [
    "span_name",
    "attributes.span_type",
    "elapsed_time",
    "virtual.browser",
    "attributes.user.id",
    "end_time",
]


class RumSpanKind:
    """复用 SpanKind 的取值和顺序，仅调整 RUM 展示名称。"""

    @classmethod
    def choices(cls) -> list[tuple[int, str]]:
        labels: dict[SpanKind, str] = {
            SpanKind.SERVER: _("服务端"),
            SpanKind.CLIENT: _("客户端"),
            SpanKind.PRODUCER: _("生产者"),
            SpanKind.CONSUMER: _("消费者"),
        }
        return [(kind.value, labels.get(kind, kind.label)) for kind in SpanKind]


class RumSpanType(CachedEnum):
    """RUM Span 数据类型"""

    VIEW = "view"
    RESOURCE = "resource"
    ERROR = "error"
    VITAL = "vital"
    LONG_TASK = "long_task"
    ACTION = "action"
    WEBSOCKET = "websocket"
    CUSTOM = "custom"
    SESSION = "session"

    @cached_property
    def label(self) -> str:
        return str(
            {
                self.VIEW: _("页面"),
                self.RESOURCE: _("资源"),
                self.ERROR: _("错误"),
                self.VITAL: _("Web 性能指标"),
                self.LONG_TASK: _("长任务"),
                self.ACTION: _("用户操作"),
                self.WEBSOCKET: "WebSocket",
                self.CUSTOM: _("自定义事件"),
                self.SESSION: _("会话"),
            }.get(self, str(self.value))
        )

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]

    @classmethod
    def values(cls) -> list[str]:
        return [member.value for member in cls]

    @cached_property
    def resident_fields(self) -> list[str]:
        """各类型固定的常驻筛选字段，独立于表格展示列，每类最多八项。"""
        return {
            self.VIEW: [
                "attributes.session.id",
                "attributes.view.url_template",
                "resource.deployment.environment.name",
                "resource.user_agent.name",
                "attributes.user.id",
                "attributes.view.loading_time",
            ],
            self.RESOURCE: [
                "attributes.session.id",
                "attributes.url.template",
                "resource.deployment.environment.name",
                "resource.user_agent.name",
                "attributes.user.id",
                "attributes.http.request.method",
                "attributes.http.response.status_code",
                "elapsed_time",
            ],
            self.ERROR: [
                "attributes.session.id",
                "attributes.view.url_template",
                "events.attributes.exception.type",
                "attributes.error.source",
                "resource.deployment.environment.name",
                "resource.user_agent.name",
                "attributes.user.id",
            ],
            self.VITAL: [
                "attributes.session.id",
                "attributes.view.url_template",
                "attributes.vital.metric",
                "attributes.network.effective_type",
                "resource.deployment.environment.name",
                "resource.user_agent.name",
                "attributes.user.id",
            ],
            self.LONG_TASK: [
                "attributes.session.id",
                "attributes.view.url_template",
                "attributes.long_task.entry_type",
                "events.attributes.long_task.script.source_url",
                "resource.deployment.environment.name",
                "resource.user_agent.name",
                "attributes.user.id",
            ],
            self.ACTION: [
                "attributes.session.id",
                "attributes.view.url_template",
                "attributes.action.type",
                "attributes.action.frustration.type",
                "resource.deployment.environment.name",
                "resource.user_agent.name",
                "attributes.user.id",
            ],
            self.WEBSOCKET: [
                "span_name",
                "attributes.websocket.phase",
                "attributes.websocket.connection.id",
                "attributes.url.full",
                "attributes.view.url_template",
                "resource.user_agent.name",
                "resource.service.version",
                "attributes.user.id",
            ],
            self.CUSTOM: [
                "span_name",
                "elapsed_time",
                "attributes.view.url_template",
                "attributes.user.id",
                "resource.service.version",
                "resource.user_agent.name",
                "resource.device.type",
            ],
            self.SESSION: [
                "attributes.session.id",
                "attributes.session.phase",
                "attributes.session.type",
                "resource.deployment.environment.name",
                "resource.user_agent.name",
                "attributes.user.id",
            ],
        }[self]

    @cached_property
    def display_fields(self) -> list[str]:
        return {
            self.VIEW: [
                "span_name",
                "attributes.view.loading_time",
                "virtual.browser",
                "attributes.user.id",
                "end_time",
            ],
            self.RESOURCE: [
                "span_name",
                "elapsed_time",
                "attributes.resource.size",
                "attributes.view.url_template",
                "virtual.browser",
                "attributes.user.id",
                "end_time",
            ],
            self.ERROR: [
                "span_name",
                "attributes.error.source",
                "attributes.view.url_template",
                "virtual.browser",
                "attributes.user.id",
                "end_time",
            ],
            self.VITAL: [
                "span_name",
                "attributes.vital.value",
                "attributes.view.url_template",
                "virtual.browser",
                "attributes.user.id",
                "end_time",
            ],
            self.LONG_TASK: [
                "span_name",
                "elapsed_time",
                "attributes.long_task.blocking_duration",
                "events.attributes.long_task.script.source_url",
                "attributes.view.url_template",
                "virtual.browser",
                "attributes.user.id",
                "end_time",
            ],
            self.ACTION: [
                "span_name",
                "elapsed_time",
                "attributes.view.url_template",
                "virtual.browser",
                "attributes.user.id",
                "end_time",
            ],
            self.WEBSOCKET: [
                "span_name",
                "attributes.websocket.phase",
                "attributes.websocket.connection.id",
                "attributes.view.url_template",
                "virtual.browser",
                "attributes.user.id",
                "start_time",
            ],
            self.CUSTOM: [
                "span_name",
                "elapsed_time",
                "attributes.view.url_template",
                "virtual.browser",
                "attributes.user.id",
                "end_time",
            ],
        }.get(self, SPAN_TYPE_COMMON_DISPLAY_FIELDS)


class ViewLoadingTimeSource(CachedEnum):
    """页面加载计时方式"""

    AUTO = "auto"
    MANUAL = "manual"

    @cached_property
    def label(self) -> str:
        return {
            self.AUTO: _("自动"),
            self.MANUAL: _("手动"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class ViewLoadingType(CachedEnum):
    """视图加载类型"""

    INITIAL_LOAD = "initial_load"
    ROUTE_CHANGE = "route_change"
    SESSION_RENEWAL = "session_renewal"
    BF_CACHE = "bf_cache"

    @cached_property
    def label(self) -> str:
        return {
            self.INITIAL_LOAD: _("初始加载"),
            self.ROUTE_CHANGE: _("路由切换"),
            self.SESSION_RENEWAL: _("会话切换"),
            self.BF_CACHE: _("前进后退缓存恢复"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class ViewPhase(CachedEnum):
    """视图生命周期阶段"""

    START = "start"
    UPDATE = "update"
    END = "end"

    @cached_property
    def label(self) -> str:
        return {
            self.START: _("开始"),
            self.UPDATE: _("更新"),
            self.END: _("结束"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class VitalInpInteractionType(CachedEnum):
    """INP 交互类型"""

    KEYUP = "keyup"
    KEYDOWN = "keydown"
    POINTERDOWN = "pointerdown"
    POINTERUP = "pointerup"

    @cached_property
    def label(self) -> str:
        return self.value

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class BlankScreenReason(CachedEnum):
    """白屏原因"""

    EMPTY_VIEWPORT = "empty_viewport"
    MISSING_ROOT = "missing_root"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    ACTIVITY_TIMEOUT = "activity_timeout"

    @cached_property
    def label(self) -> str:
        return {
            self.EMPTY_VIEWPORT: _("视口空白"),
            self.MISSING_ROOT: _("根元素缺失"),
            self.INSUFFICIENT_EVIDENCE: _("有效采样点不足"),
            self.ACTIVITY_TIMEOUT: _("等待页面稳定超时"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class BlankScreenPhase(CachedEnum):
    """白屏记录阶段"""

    DETECTED = "detected"
    RECOVERED = "recovered"
    OBSERVATION = "observation"

    @cached_property
    def label(self) -> str:
        return {
            self.DETECTED: _("确认白屏"),
            self.RECOVERED: _("已恢复"),
            self.OBSERVATION: _("仅观察"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class CspDisposition(CachedEnum):
    """CSP 处置方式"""

    ENFORCE = "enforce"
    REPORT = "report"

    @cached_property
    def label(self) -> str:
        return {
            self.ENFORCE: _("拦截"),
            self.REPORT: _("仅报告"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class WebSocketPhase(CachedEnum):
    """WebSocket 连接阶段"""

    CONNECT = "connect"
    OPEN = "open"
    ERROR = "error"
    CLOSE = "close"

    @cached_property
    def label(self) -> str:
        return {
            self.CONNECT: _("发起连接"),
            self.OPEN: _("连接成功"),
            self.ERROR: _("连接出错"),
            self.CLOSE: _("连接关闭"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class WebSocketErrorPhase(CachedEnum):
    """WebSocket 出错阶段"""

    CONNECT = "connect"
    RUNTIME = "runtime"

    @cached_property
    def label(self) -> str:
        return {
            self.CONNECT: _("连接建立前"),
            self.RUNTIME: _("连接建立后"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class LongTaskEntryType(CachedEnum):
    """长任务采集类型"""

    LONG_ANIMATION_FRAME = "long-animation-frame"
    LONG_TASK = "long-task"

    @cached_property
    def label(self) -> str:
        return {
            self.LONG_ANIMATION_FRAME: _("长动画帧"),
            self.LONG_TASK: _("长任务"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class ErrorSource(CachedEnum):
    """错误来源"""

    WINDOW_ERROR = "window.error"
    RESOURCE = "resource"
    UNHANDLED_REJECTION = "unhandledrejection"
    CONSOLE = "console"
    CUSTOM = "custom"
    CSP = "csp"
    BLANK_SCREEN = "blank_screen"

    @cached_property
    def label(self) -> str:
        return {
            self.WINDOW_ERROR: _("未捕获的 JS 异常"),
            self.RESOURCE: _("资源加载失败"),
            self.UNHANDLED_REJECTION: _("未处理的 Promise 拒绝"),
            self.CONSOLE: _("控制台错误"),
            self.CUSTOM: _("主动上报"),
            self.CSP: _("CSP 违规"),
            self.BLANK_SCREEN: _("白屏"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class DeviceType(CachedEnum):
    """设备类型"""

    DESKTOP = "desktop"
    MOBILE = "mobile"
    TABLET = "tablet"
    OTHER = "other"

    @cached_property
    def label(self) -> str:
        return {
            self.DESKTOP: _("桌面端"),
            self.MOBILE: _("移动端"),
            self.TABLET: _("平板端"),
            self.OTHER: _("其他"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class NetworkStatus(CachedEnum):
    """网络状态"""

    CONNECTED = "connected"
    NOT_CONNECTED = "not_connected"

    @cached_property
    def label(self) -> str:
        return {
            self.CONNECTED: _("已连接"),
            self.NOT_CONNECTED: _("未连接"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class NetworkEffectiveType(CachedEnum):
    """网络质量等级，对应浏览器 navigator.connection.effectiveType 的原始值。

    由近期往返时延和下行吞吐量估算，与 Wi-Fi、蜂窝等连接类型无关。
    """

    SLOW_2G = "slow-2g"
    G2 = "2g"
    G3 = "3g"
    G4 = "4g"

    @cached_property
    def label(self) -> str:
        return {
            self.SLOW_2G: _("低速 2G 级"),
            self.G2: _("2G 级"),
            self.G3: _("3G 级"),
            self.G4: _("4G 级"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class NetworkConnectionType(CachedEnum):
    """网络连接类型，对应浏览器 navigator.connection.type 的原始值"""

    BLUETOOTH = "bluetooth"
    CELLULAR = "cellular"
    ETHERNET = "ethernet"
    MIXED = "mixed"
    NONE = "none"
    OTHER = "other"
    UNKNOWN = "unknown"
    WIFI = "wifi"
    WIMAX = "wimax"

    @cached_property
    def label(self) -> str:
        return {
            self.BLUETOOTH: _("蓝牙"),
            self.CELLULAR: _("蜂窝网络"),
            self.ETHERNET: _("以太网"),
            self.MIXED: _("混合连接"),
            self.NONE: _("无连接"),
            self.OTHER: _("其他"),
            self.UNKNOWN: _("未知"),
            self.WIFI: _("Wi-Fi"),
            self.WIMAX: _("WiMAX"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class SessionType(CachedEnum):
    """会话类型"""

    USER = "user"

    @cached_property
    def label(self) -> str:
        return {
            self.USER: _("用户"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class SessionPhase(CachedEnum):
    """会话阶段"""

    START = "start"
    ROTATE = "rotate"
    END = "end"

    @cached_property
    def label(self) -> str:
        return {
            self.START: _("创建"),
            self.ROTATE: _("会话切换"),
            self.END: _("结束"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class SdkLanguage(CachedEnum):
    """SDK 语言"""

    WEBJS = "webjs"

    @cached_property
    def label(self) -> str:
        return {
            self.WEBJS: _("Web JS"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class VitalMetric(CachedEnum):
    """核心 Web 指标"""

    CLS = "cls"
    INP = "inp"
    LCP = "lcp"
    FCP = "fcp"
    TTFB = "ttfb"

    @cached_property
    def label(self) -> str:
        return {
            self.CLS: _("CLS"),
            self.INP: _("INP"),
            self.LCP: _("LCP"),
            self.FCP: _("FCP"),
            self.TTFB: _("TTFB"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class ResourceType(CachedEnum):
    """资源类型"""

    FETCH = "fetch"
    XHR = "xhr"
    BEACON = "beacon"
    DOCUMENT = "document"
    CSS = "css"
    JS = "js"
    IMAGE = "image"
    FONT = "font"
    MEDIA = "media"
    OTHER = "other"

    @cached_property
    def label(self) -> str:
        return self.value

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class ResourceRenderBlockingStatus(CachedEnum):
    """资源渲染阻塞状态"""

    BLOCKING = "blocking"
    NON_BLOCKING = "non-blocking"

    @cached_property
    def label(self) -> str:
        return {
            self.BLOCKING: _("可能阻塞渲染"),
            self.NON_BLOCKING: _("不阻塞渲染"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class FrustrationType(CachedEnum):
    """异常点击类型"""

    RAGE_CLICK = "rage_click"
    ERROR_CLICK = "error_click"
    DEAD_CLICK = "dead_click"

    @cached_property
    def label(self) -> str:
        return {
            self.RAGE_CLICK: _("快速连点"),
            self.ERROR_CLICK: _("点击报错"),
            self.DEAD_CLICK: _("无响应点击"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class ActionEndReason(CachedEnum):
    """操作结束原因"""

    ACTIVITY_END = "activity_end"
    NO_ACTIVITY = "no_activity"
    TIMEOUT = "timeout"
    VIEW_CHANGE = "view_change"
    SESSION_EXPIRED = "session_expired"
    PAGE_HIDDEN = "page_hidden"
    PAGE_EXIT = "page_exit"
    SHUTDOWN = "shutdown"

    @cached_property
    def label(self) -> str:
        return {
            self.ACTIVITY_END: _("页面活动结束"),
            self.NO_ACTIVITY: _("未检测到活动"),
            self.TIMEOUT: _("观察超时"),
            self.VIEW_CHANGE: _("页面结束或切换"),
            self.SESSION_EXPIRED: _("会话结束"),
            self.PAGE_HIDDEN: _("页面隐藏"),
            self.PAGE_EXIT: _("页面退出"),
            self.SHUTDOWN: _("SDK 停止"),
        }.get(self, self.value)

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]


class RatingLevel(CachedEnum):
    """评分等级枚举：仅提供评级名称与别名，阈值由 ``SpanSpec`` 下发统一管理。"""

    GOOD = "good"
    NEEDS_IMPROVEMENT = "needs_improvement"
    POOR = "poor"

    @cached_property
    def label(self) -> str:
        return str(
            {
                self.GOOD: _("良好"),
                self.NEEDS_IMPROVEMENT: _("需改进"),
                self.POOR: _("差"),
            }.get(self, self.value)
        )

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]

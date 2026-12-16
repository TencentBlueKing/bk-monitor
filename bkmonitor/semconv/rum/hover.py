"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.utils.translation import gettext_lazy as _

from semconv.rum.field import HoverConfig

MDN_WEB_API_URL = "https://developer.mozilla.org/en-US/docs/Web/API"
MDN_RESOURCE_TIMING_URL = f"{MDN_WEB_API_URL}/PerformanceResourceTiming"
MDN_CSP_EVENT_URL = f"{MDN_WEB_API_URL}/SecurityPolicyViolationEvent"
MDN_LOAF_URL = f"{MDN_WEB_API_URL}/PerformanceLongAnimationFrameTiming"
OTEL_TRACE_SIGNALS_URL = "https://opentelemetry.io/docs/concepts/signals/traces/"
OTEL_SAMPLING_URL = "https://opentelemetry.io/docs/concepts/sampling/#head-sampling"
OTEL_URL_SEMCONV_URL = "https://opentelemetry.io/docs/specs/semconv/registry/attributes/url/#url-template"


# ── Web Vitals 性能指标 ─────────────────────────────────────────────────────
TTFB: HoverConfig = {
    "title": _("TTFB（首字节时间）"),
    "description": _(
        "从导航开始到收到主文档响应首字节的时间，可能包括重定向、DNS 查询、建连和服务端处理。预渲染页面从激活时算起，从前进后退缓存恢复时记为 0。"
    ),
    "source": {"label": _("web.dev · Time to First Byte"), "url": "https://web.dev/articles/ttfb"},
}
FCP: HoverConfig = {
    "title": _("FCP（首次内容绘制）"),
    "description": _(
        "从开始加载到首次绘制文字、图片、SVG 或非空白 Canvas 的时间。从前进后退缓存恢复时，取恢复绘制的估算时间。"
    ),
    "source": {"label": _("web.dev · First Contentful Paint"), "url": "https://web.dev/articles/fcp"},
}
LCP: HoverConfig = {
    "title": _("LCP（最大内容绘制）"),
    "description": _(
        "从开始加载到视口内最大内容元素绘制的时间。视频取封面与首帧中较早显示的一项。从前进后退缓存恢复时，取恢复绘制的估算时间。"
    ),
    "source": {"label": _("web.dev · Largest Contentful Paint"), "url": "https://web.dev/articles/lcp"},
}
INP: HoverConfig = {
    "title": _("INP（交互到下一次绘制）"),
    "description": _(
        "衡量点击、轻触或按键到下一次绘制的延迟。SDK 按本次页面访问估算第 98 百分位，交互较少时通常取最慢一次。"
    ),
    "user_experience": _("数值越低，操作后越快看到画面变化。"),
    "source": {"label": _("web.dev · Interaction to Next Paint"), "url": "https://web.dev/articles/inp"},
}
CLS: HoverConfig = {
    "title": _("CLS（累积布局偏移）"),
    "description": _("将间隔小于 1 秒的意外布局偏移分组，每组最长 5 秒。取累计得分最高的一组，越接近 0 越稳定。"),
    "user_experience": _("文字或按钮突然移位时，用户可能读错行或误点。"),
    "source": {"label": _("web.dev · Cumulative Layout Shift"), "url": "https://web.dev/articles/cls"},
}
VITAL_INP_INTERACTION_TYPE: HoverConfig = {
    "title": _("交互类型"),
    "description": _("INP 对应的浏览器事件名，例如 pointerdown、click 或 keydown。"),
}
VITAL_CLS_TARGET_SELECTOR: HoverConfig = {
    "title": _("CLS 元素选择器"),
    "description": _("在累计得分最高的一组里，取单次得分最高的偏移，定位其中受影响面积最大的元素。"),
}

# ── 公共与链路字段 ──────────────────────────────────────────────────────────
USER_ID: HoverConfig = {
    "title": _("用户"),
    "description": _("业务上报的用户标识，用于查找同一用户的访问记录。"),
}
SPAN_KIND: HoverConfig = {
    "title": _("调用类型"),
    "description": _(
        "Web SDK 内置埋点使用 1 和 3。\n"
        "1 内部调用 · 页面访问、点击等页内操作\n"
        "3 客户端 · Fetch、XHR、静态资源或 WebSocket 请求\n"
        "0 未定义 · 未指定角色\n"
        "2 服务端 · 接收并处理请求\n"
        "4 生产者 · 安排后续任务\n"
        "5 消费者 · 执行生产者发起的任务"
    ),
    "source": {"label": _("OpenTelemetry · Span Kind"), "url": f"{OTEL_TRACE_SIGNALS_URL}#span-kind"},
}
STATUS_CODE: HoverConfig = {
    "title": _("状态"),
    "description": _(
        "0 未设置 · 未显式标记结果，正常请求和主动取消都可能出现\n"
        "1 正常 · 埋点明确标记成功\n"
        "2 异常 · 如实时采集的 Fetch 或 XHR 超时、网络失败或 HTTP 状态码 ≥ 400\n"
        "WebSocket 错误按 websocket.phase = error 查询。"
    ),
    "source": {"label": _("OpenTelemetry · Span Status"), "url": f"{OTEL_TRACE_SIGNALS_URL}#span-status"},
}
SESSION_SAMPLE_RATE: HoverConfig = {
    "title": _("会话采样率"),
    "description": _("每个会话被选中采集的概率，范围为 0～1。例如 0.1 表示 10%，1 表示全量采样。"),
    "source": {"label": _("OpenTelemetry · Head Sampling"), "url": OTEL_SAMPLING_URL},
}
VIRTUAL_BROWSER: HoverConfig = {
    "title": _("终端"),
    "description": _("显示浏览器名称和版本，例如 Chrome 130。"),
}
VIRTUAL_NETWORK: HoverConfig = {
    "title": _("网络"),
    "description": _("依次显示连接类型和网络质量。例如 wifi / 4g 表示设备连接 Wi-Fi，估算的网络质量为 4G 级。"),
}

# ── 网络字段 ────────────────────────────────────────────────────────────────
NETWORK_STATUS: HoverConfig = {
    "title": _("网络状态"),
    "description": _("浏览器判断的联网状态。显示已连接时，目标服务仍可能无法访问。"),
}
NETWORK_EFFECTIVE_TYPE: HoverConfig = {
    "title": _("网络质量"),
    "description": _(
        "浏览器根据近期往返延迟和下行带宽估算的网络等级。连接 Wi-Fi 时也可能显示 4G 级。\n"
        "从慢到快依次为 slow-2g、2g、3g、4g。"
    ),
    "source": {
        "label": _("MDN · NetworkInformation.effectiveType"),
        "url": f"{MDN_WEB_API_URL}/NetworkInformation/effectiveType",
    },
}

# ── Session 与 View 字段 ────────────────────────────────────────────────────
SESSION_PHASE: HoverConfig = {
    "title": _("会话阶段"),
    "description": _("start · 创建会话\nrotate · 旧会话到期后创建新会话，记录新会话 ID\nend · 当前会话结束"),
}
VIEW_NAME: HoverConfig = {
    "title": _("页面名称"),
    "description": _("优先显示业务指定的名称。未指定时，默认使用页面路径模板。"),
}
VIEW_PREVIOUS_URL_TEMPLATE: HoverConfig = {
    "title": _("上一页"),
    "description": _("本次访问之前的页面，按页面模板展示。"),
}
VIEW_REFERRER: HoverConfig = {
    "title": _("初始来源 URL"),
    "description": _("首次加载页面时浏览器提供的来源地址，已脱敏。浏览器未提供来源时可能为空。"),
}
VIEW_URL_TEMPLATE: HoverConfig = {
    "title": _("页面"),
    "description": _(
        "用于归类访问记录的路径模板。例如 /orders/123 和 /orders/456 默认归到 /orders/:id。具体地址见「页面 URL」。"
    ),
}
VIEW_LOADING_TYPE: HoverConfig = {
    "title": _("页面加载类型"),
    "description": _(
        "initial_load · 首次打开或刷新页面\n"
        "route_change · 单页应用内切换路由\n"
        "session_renewal · 旧会话到期，新会话重新记录当前页面\n"
        "bf_cache · 从浏览器前进后退缓存恢复页面"
    ),
}
VIEW_LOADING_TIME: HoverConfig = {
    "title": _("页面加载耗时"),
    "description": _(
        "从进入页面到加载完成的时间。自动计时以页面活动结束为准。首次加载还需等 load 事件结束，从前进后退缓存恢复时还需等恢复绘制。手动计时以业务标记为准。"
    ),
}
VIEW_LOADING_TIME_SOURCE: HoverConfig = {
    "title": _("加载计时方式"),
    "description": _("auto · SDK 根据网络请求和 DOM 变化判断页面何时稳定\nmanual · 业务代码标记页面何时加载完成"),
}
VIEW_PHASE: HoverConfig = {
    "title": _("页面阶段"),
    "description": _(
        "同一次页面访问可多次上报。\n"
        "start · 进入页面\n"
        "update · 补充加载耗时或更新页面名称、URL、属性等\n"
        "end · 本次页面访问结束"
    ),
}
VIEW_END_REASON: HoverConfig = {
    "title": _("页面结束原因"),
    "description": _(
        "pushState、replaceState、popstate、hashchange · 路由切换\n"
        "manual · 业务代码主动切换页面\n"
        "pagehide · 离开、刷新或关闭页面\n"
        "bfcache · 页面进入前进后退缓存\n"
        "session_expired · 会话到期\n"
        "shutdown · SDK 停止采集"
    ),
}
TRACE_COUNT: HoverConfig = {
    "title": _("关联 Trace 数"),
    "description": _("统计关联的 Trace ID。同一 ID 可能重复计入。"),
}
ERROR_COUNT: HoverConfig = {
    "title": _("错误数"),
    "description": _("当前页面访问或会话中的错误事件总数，包括 JS 异常、资源加载错误等。"),
}
JS_ERROR_COUNT: HoverConfig = {
    "title": _("JS 异常数"),
    "description": _("只统计未捕获的 JS 异常和未处理的 Promise 拒绝，对应 window.error 和 unhandledrejection。"),
}
REQUEST_COUNT: HoverConfig = {
    "title": _("请求数"),
    "description": _("统计 Fetch 和 XHR 请求，包括通过这两种方式加载的静态资源。"),
}
REQUEST_ERROR_COUNT: HoverConfig = {
    "title": _("失败请求数"),
    "description": _("Fetch 和 XHR 请求中，状态为异常（status.code = 2）的请求次数。"),
}
VIEW_COUNT: HoverConfig = {
    "title": _("页面访问数"),
    "description": _("按页面 ID 去重。同一页面多次上报只计 1 次，再次访问产生新 ID 时另计。"),
}
ENTER_URL_TEMPLATE: HoverConfig = {
    "title": _("入口页面"),
    "description": _("会话中第一个访问的页面，按页面模板展示。"),
}
EXIT_URL_TEMPLATE: HoverConfig = {
    "title": _("退出页面"),
    "description": _("会话中最后一个访问的页面，按页面模板展示。"),
}
IS_ACTIVE: HoverConfig = {
    "title": _("是否进行中"),
    "description": _("true · 仍视为进行中\nfalse · 已结束或已过期\n时间信息不足时可能为空。"),
}
CLOSE_REASON: HoverConfig = {
    "title": _("关闭原因"),
    "description": _("normal · 收到结束事件\ntimeout · 系统按超时关闭\n没有关闭记录时可能为空。"),
}

# ── Resource 与 HTTP 字段 ───────────────────────────────────────────────────
URL_TEMPLATE: HoverConfig = {
    "title": _("资源路径"),
    "description": _(
        "按路径归类请求。默认将数字 ID、UUID 等替换为 :id，例如 /api/orders/123 归到 /api/orders/:id。业务可自定义模板。"
    ),
    "source": {"label": _("OpenTelemetry · url.template"), "url": OTEL_URL_SEMCONV_URL},
}
RESOURCE_TYPE: HoverConfig = {
    "title": _("资源类型"),
    "description": _(
        "fetch、xhr、beacon · 按请求方式分类，Fetch 也可加载静态文件\n"
        "js、css、font · 脚本、样式表、字体\n"
        "image、media · 图片和音视频\n"
        "document · iframe 等子文档\n"
        "other · 其他资源"
    ),
}
RESOURCE_INITIATOR_TYPE: HoverConfig = {
    "title": _("资源发起方式"),
    "description": _(
        "触发请求的接口或标签，如 fetch、script、img。样式表加载背景图时，发起方式为 css，资源本身是图片。"
    ),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.initiatorType"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/initiatorType",
    },
}
RESOURCE_DELIVERY_TYPE: HoverConfig = {
    "title": _("资源获取方式"),
    "description": _(
        "cache · 浏览器报告缓存交付，可能经过网络校验\n"
        "navigational-prefetch · 导航预取缓存\n"
        "service_worker · SDK 确认由 Service Worker 的 Cache Storage 提供响应\n"
        "cache-storage · 浏览器原始标记，需结合最终路由来源判断\n"
        "other · 浏览器返回空值，无法据此判断缓存命中"
    ),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.deliveryType"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/deliveryType",
    },
}
RESOURCE_PROTOCOL: HoverConfig = {
    "title": _("资源协议"),
    "description": _("获取资源使用的协议，如 http/1.1、h2、h3。浏览器未公开协议时可能为空。"),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.nextHopProtocol"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/nextHopProtocol",
    },
}
RESOURCE_TRANSFER_SIZE: HoverConfig = {
    "title": _("传输大小"),
    "description": _(
        "网络传输量的估算值，响应头按 300 字节计算。\n"
        "0 · 可能命中本地缓存或受到跨域限制\n"
        "300 · 可能经网络校验复用缓存，也可能是空响应体\n"
        "大于 300 · 超出部分为传输的响应体大小\n"
        "跨域受限时也可能没有记录。"
    ),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.transferSize"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/transferSize",
    },
}
RESOURCE_ENCODED_BODY_SIZE: HoverConfig = {
    "title": _("压缩后大小"),
    "description": _("响应体解压前的字节数。未压缩时与资源大小相同。跨域受限时可能为 0 或未上报。"),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.encodedBodySize"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/encodedBodySize",
    },
}
RESOURCE_SIZE: HoverConfig = {
    "title": _("资源大小"),
    "description": _("响应体解压后的字节数，不含响应头。跨域受限时可能为 0 或未上报。"),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.decodedBodySize"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/decodedBodySize",
    },
}
RESOURCE_RENDER_BLOCKING_STATUS: HoverConfig = {
    "title": _("渲染阻塞状态"),
    "description": _(
        "blocking · 浏览器可能要等资源加载并处理完才能开始绘制，如部分样式表和同步脚本\nnon-blocking · 资源不阻塞绘制"
    ),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.renderBlockingStatus"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/renderBlockingStatus",
    },
}
TIMING_FETCH_START: HoverConfig = {
    "title": _("资源获取开始"),
    "description": _(
        "浏览器开始获取最终资源的时间。若发生重定向，取最后一次跳转后的获取时间。发出请求的时间见「请求开始时间」。"
    ),
}
TIMING_WORKER_ROUTER_EVALUATION_START: HoverConfig = {
    "title": _("Service Worker 路由评估开始"),
    "description": _("浏览器开始检查 Service Worker 静态路由规则的时间。"),
}
TIMING_DOM_INTERACTIVE: HoverConfig = {
    "title": _("HTML 解析完成"),
    "description": _("浏览器已解析完 HTML，文档进入 interactive 状态。部分脚本和资源可能仍在加载。"),
}
TIMING_INCOMPLETE: HoverConfig = {
    "title": _("请求时序不完整"),
    "description": _(
        "Fetch 或 XHR 未匹配到可用的资源时序，部分分段耗时可能缺失。成功的 Fetch 可能只计到收到响应头，无法据此判断下载是否完成。"
    ),
}

# ── Action 字段 ─────────────────────────────────────────────────────────────
ACTION_TARGET_WIDTH: HoverConfig = {
    "title": _("操作元素宽度"),
    "description": _("操作元素的宽度，单位为 CSS 像素。"),
}
ACTION_TARGET_HEIGHT: HoverConfig = {
    "title": _("操作元素高度"),
    "description": _("操作元素的高度，单位为 CSS 像素。"),
}
ACTION_POSITION_X: HoverConfig = {
    "title": _("点击横坐标"),
    "description": _("点击位置相对操作元素左边缘的横坐标，单位为 CSS 像素。键盘触发时不记录。"),
}
ACTION_POSITION_Y: HoverConfig = {
    "title": _("点击纵坐标"),
    "description": _("点击位置相对操作元素上边缘的纵坐标，单位为 CSS 像素。键盘触发时不记录。"),
}
ACTION_FRUSTRATION_TYPE: HoverConfig = {
    "title": _("异常点击类型"),
    "description": _(
        "一次操作可命中多种类型。\n"
        "rage_click 快速连点 · 1 秒内点击同一元素至少 3 次，相邻点击间距不超过 100 CSS 像素。滚动或选择文本会中断判定。\n"
        "dead_click 无响应点击 · 未检测到请求、资源加载、DOM 变化、打开窗口、输入、滚动或文本选择。带地址的链接、文本框等除外。\n"
        "error_click 点击报错 · 与本次操作关联的前端错误通过了采样和过滤。"
    ),
}
FRUSTRATION_COUNT: HoverConfig = {
    "title": _("异常点击数"),
    "description": _(
        "统计被标记为快速连点、无响应点击或点击报错的操作次数。同一次操作命中多种类型只计 1 次。一次连点中被标记的每次点击分别计数。"
    ),
}
ACTION_END_REASON: HoverConfig = {
    "title": _("操作结束原因"),
    "description": _(
        "仅适用于自动采集的点击。只有 activity_end 可用于计算页面稳定耗时。\n"
        "activity_end · 跟踪的请求均已结束，连续 100 ms 没有新活动。末尾等待不计入耗时\n"
        "no_activity · 点击后 100 ms 内未检测到页面活动\n"
        "timeout · 达到观察上限，默认 10 秒，可配置\n"
        "view_change · 页面结束或切换\n"
        "page_hidden · 页面转入后台\n"
        "page_exit · 离开页面\n"
        "session_expired · 会话结束\n"
        "shutdown · 插件停止"
    ),
}

# ── Error、白屏与 CSP 字段 ──────────────────────────────────────────────────
ERROR_SOURCE: HoverConfig = {
    "title": _("错误来源"),
    "description": _(
        "window.error · 未捕获的 JS 异常\n"
        "unhandledrejection · 未处理的 Promise 拒绝\n"
        "resource · 脚本、样式或图片等资源加载失败\n"
        "console · console.error 输出的错误\n"
        "custom · 业务主动上报的错误\n"
        "csp · 违反内容安全策略\n"
        "blank_screen · 确认白屏"
    ),
}
BLANK_SCREEN_PHASE: HoverConfig = {
    "title": _("白屏检测阶段"),
    "description": _(
        "detected · 初检和复检的空白点占比均达到阈值，计为一次错误\n"
        "recovered · 已确认的白屏恢复显示\n"
        "observation · 仅记录检测结果\n"
        "恢复和仅观察均不计入错误。"
    ),
}
BLANK_SCREEN_REASON: HoverConfig = {
    "title": _("白屏判定依据"),
    "description": _(
        "empty_viewport · 空白点占比达到阈值（默认 80%）\n"
        "missing_root · 未找到应用根节点，检测整页仍为空白\n"
        "loading_visible · 显示骨架屏或加载动画\n"
        "insufficient_evidence · 有效采样点不足\n"
        "activity_timeout · 等待页面稳定超时\n"
        "document_not_ready · 文档尚未就绪\n"
        "detection_unavailable · 检测失败"
    ),
}
BLANK_SCREEN_VALID_SAMPLE_COUNT: HoverConfig = {
    "title": _("有效采样点数"),
    "description": _("能判断为空白或有内容的采样点数。加载中或无法判断的点不计入。至少需要 5 个有效点才能判定白屏。"),
}
CSP_EFFECTIVE_DIRECTIVE: HoverConfig = {
    "title": _("CSP 生效指令"),
    "description": _(
        "浏览器判定违规时使用的具体指令，如 script-src-elem 或 img-src。即使策略只配置了 default-src，也可能显示具体指令。"
    ),
    "source": {
        "label": _("MDN · SecurityPolicyViolationEvent.effectiveDirective"),
        "url": f"{MDN_CSP_EVENT_URL}/effectiveDirective",
    },
}
CSP_VIOLATED_DIRECTIVE: HoverConfig = {
    "title": _("CSP 违规指令"),
    "description": _("浏览器报告的违规指令。按 CSP 规范，该字段是「CSP 生效指令」的历史别名。"),
    "source": {
        "label": _("MDN · SecurityPolicyViolationEvent.violatedDirective"),
        "url": f"{MDN_CSP_EVENT_URL}/violatedDirective",
    },
}
CSP_BLOCKED_URI: HoverConfig = {
    "title": _("CSP 违规目标"),
    "description": _("触发违规的资源地址或代码标识，如 inline、eval、wasm-eval。"),
    "source": {
        "label": _("MDN · SecurityPolicyViolationEvent.blockedURI"),
        "url": f"{MDN_CSP_EVENT_URL}/blockedURI",
    },
}
CSP_DISPOSITION: HoverConfig = {
    "title": _("CSP 处置方式"),
    "description": _("enforce · 此策略会阻止违规资源加载或执行\nreport · 此策略仅报告违规，不执行拦截"),
    "source": {
        "label": _("MDN · SecurityPolicyViolationEvent.disposition"),
        "url": f"{MDN_CSP_EVENT_URL}/disposition",
    },
}
CSP_STATUS_CODE: HoverConfig = {
    "title": _("CSP 页面状态码"),
    "description": _("发生违规的页面自身的 HTTP 状态码。浏览器无法确定时可能为 0。"),
    "source": {
        "label": _("MDN · SecurityPolicyViolationEvent.statusCode"),
        "url": f"{MDN_CSP_EVENT_URL}/statusCode",
    },
}

# ── Long Task 字段 ──────────────────────────────────────────────────────────
LONG_TASK_FIRST_UI_EVENT_TIMESTAMP: HoverConfig = {
    "title": _("首个交互事件时间"),
    "description": _("该帧处理的首个交互事件发生的时间，相对文档时间原点计时。事件可能早于帧开始。"),
}
LONG_TASK_ENTRY_TYPE: HoverConfig = {
    "title": _("长任务类型"),
    "description": _(
        "SDK 默认采集阈值为 50 ms。\n"
        "long-animation-frame · 记录长动画帧，可包含阻塞时长和脚本信息\n"
        "long-task · 浏览器不支持长动画帧时，改为记录单个长任务"
    ),
    "source": {"label": _("MDN · PerformanceLongAnimationFrameTiming"), "url": MDN_LOAF_URL},
}
LONG_TASK_BLOCKING_DURATION: HoverConfig = {
    "title": _("主线程阻塞时长"),
    "description": _("仅长动画帧提供。将渲染耗时计入该帧最长的任务，再把各任务超过 50 ms 的部分相加。"),
    "user_experience": _("阻塞越久，点击、输入或滚动越容易卡顿。"),
    "source": {
        "label": _("MDN · PerformanceLongAnimationFrameTiming.blockingDuration"),
        "url": f"{MDN_LOAF_URL}/blockingDuration",
    },
}
LONG_TASK_SCRIPT_FORCED_STYLE_AND_LAYOUT_DURATION: HoverConfig = {
    "title": _("强制样式与布局耗时"),
    "description": _("脚本触发浏览器同步重算样式和布局的耗时，单位为毫秒。例如修改 DOM 后立即读取 offsetHeight。"),
    "source": {
        "label": _("MDN · PerformanceScriptTiming.forcedStyleAndLayoutDuration"),
        "url": f"{MDN_WEB_API_URL}/PerformanceScriptTiming/forcedStyleAndLayoutDuration",
    },
}

# ── WebSocket 字段 ──────────────────────────────────────────────────────────
WEBSOCKET_PHASE: HoverConfig = {
    "title": _("连接阶段"),
    "description": _(
        "connect · 创建 WebSocket 实例\n"
        "open · 连接已建立\n"
        "error · 浏览器报告错误，具体阶段见「出错阶段」\n"
        "close · 连接已关闭"
    ),
}
WEBSOCKET_ERROR_PHASE: HoverConfig = {
    "title": _("出错阶段"),
    "description": _("connect · 发生在 open 事件之前\nruntime · 发生在 open 事件之后"),
}
WEBSOCKET_CLOSE_CODE: HoverConfig = {
    "title": _("关闭码"),
    "description": _(
        "1000 · 通信正常结束\n1001 · 一端离开，例如页面跳转或服务端关闭\n1006 · 未收到关闭帧，浏览器报告异常关闭"
    ),
    "source": {"label": _("MDN · CloseEvent.code"), "url": f"{MDN_WEB_API_URL}/CloseEvent/code"},
}
WEBSOCKET_CLOSE_WAS_CLEAN: HoverConfig = {
    "title": _("是否正常关闭"),
    "description": _(
        "浏览器是否确认连接已按协议关闭。\n"
        "true · 关闭握手完成后断开\n"
        "false · 未完成正常关闭流程\n"
        "关闭码 1000 说明关闭原因，握手是否完成要看本字段。"
    ),
    "source": {"label": _("MDN · CloseEvent.wasClean"), "url": f"{MDN_WEB_API_URL}/CloseEvent/wasClean"},
}

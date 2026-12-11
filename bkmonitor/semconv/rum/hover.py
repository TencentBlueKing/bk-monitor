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
        "从开始请求页面到浏览器收到服务器响应首字节的耗时，包含重定向、DNS 解析、建立连接和服务端处理时间。"
    ),
    "user_experience": _("请求发出后等待服务器首次回应的时间，过慢时页面会一直停在空白等待状态。"),
    "source": {"label": _("web.dev · Time to First Byte"), "url": "https://web.dev/articles/ttfb"},
}
FCP: HoverConfig = {
    "title": _("FCP（首次内容绘制）"),
    "description": _("从开始打开页面到屏幕首次渲染出文本、图片、SVG 或非空白 Canvas 等内容的耗时。"),
    "user_experience": _("页面告别白屏、首次浮现内容的时刻，让用户确认页面正在正常加载。"),
    "source": {"label": _("web.dev · First Contentful Paint"), "url": "https://web.dev/articles/fcp"},
}
LCP: HoverConfig = {
    "title": _("LCP（最大内容绘制）"),
    "description": _("从开始打开页面到视口内最大内容元素（图片、视频封面或文本块）完成渲染的耗时。"),
    "user_experience": _("页面主要内容呈现完毕的时刻，用户由此判断页面已基本可用。"),
    "source": {"label": _("web.dev · Largest Contentful Paint"), "url": "https://web.dev/articles/lcp"},
}
INP: HoverConfig = {
    "title": _("INP（交互到下一次绘制）"),
    "description": _(
        "评估页面在访问期间对点击、轻触和按键操作的整体响应速度，通常取剔除极端异常值后最慢一次交互的延迟。"
    ),
    "user_experience": _("点击、轻触或按键后等待界面给出视觉反馈的快慢，数值越低操作越流畅跟手。"),
    "source": {"label": _("web.dev · Interaction to Next Paint"), "url": "https://web.dev/articles/inp"},
}
CLS: HoverConfig = {
    "title": _("CLS（累积布局偏移）"),
    "description": _(
        "衡量页面元素在无用户操作时发生意外位移的严重程度，取最大一轮连续位移的累计无单位得分，越接近 0 版面越稳定。"
    ),
    "user_experience": _("浏览或点击时文字、图片和按钮是否突然错位跳动，分值过高容易让人看串行或误触控件。"),
    "source": {"label": _("web.dev · Cumulative Layout Shift"), "url": "https://web.dev/articles/cls"},
}

# ── 公共与链路字段 ──────────────────────────────────────────────────────────
SPAN_KIND: HoverConfig = {
    "title": _("调用类型"),
    "description": _(
        "操作在调用链中的角色，前端默认仅产生「内部调用」和「同步主调」，其余类型仅在自定义埋点时出现：\n"
        "- 1（内部调用）：页面访问、点击交互、前端异常、长任务等页内事件\n"
        "- 3（同步主调）：Fetch、XHR、静态资源和 WebSocket 等外部网络请求\n"
        "- 0（未定义）：未指定调用角色\n"
        "- 2（同步被调）：服务端接收并处理同步请求\n"
        "- 4（异步主调）：生产者投递异步消息\n"
        "- 5（异步被调）：消费者处理异步消息"
    ),
    "source": {"label": _("OpenTelemetry · Span Kind"), "url": f"{OTEL_TRACE_SIGNALS_URL}#span-kind"},
}
STATUS_CODE: HoverConfig = {
    "title": _("状态"),
    "description": _(
        "操作的执行结果状态，按 OpenTelemetry 约定，正常完成的操作默认保持「未设置」而无需标为「正常」：\n"
        "- 0（未设置）：操作正常完成，未发生错误（含 HTTP 1xx～3xx 请求和主动取消的请求）\n"
        "- 1（正常）：由开发者通过自定义埋点显式确认无误\n"
        "- 2（异常）：操作发生错误，例如前端异常、页面白屏、CSP 拦截、网络失败或 HTTP 4xx、5xx 响应"
    ),
    "source": {"label": _("OpenTelemetry · Span Status"), "url": f"{OTEL_TRACE_SIGNALS_URL}#span-status"},
}
SESSION_SAMPLE_RATE: HoverConfig = {
    "title": _("会话采样率"),
    "description": _(
        "SDK 按整段会话抽样采集的比例，取值 0～1，例如 1 代表全量采集、0.1 代表抽样 10% 的会话并完整上报其内部事件。"
    ),
    "source": {"label": _("OpenTelemetry · Head Sampling"), "url": OTEL_SAMPLING_URL},
}
VIRTUAL_NETWORK: HoverConfig = {
    "title": _("网络质量"),
    "description": _(
        "合并展示设备的网络连接方式与浏览器评估的实际网速等级，格式为「连接类型 / 网络质量」（如 wifi / 4g）。"
    ),
}

# ── 网络字段 ────────────────────────────────────────────────────────────────
NETWORK_EFFECTIVE_TYPE: HoverConfig = {
    "title": _("网络质量"),
    "description": _(
        "浏览器根据近期网络往返延迟和下行带宽估算的等效连接等级，反映实际网速快慢，与是否连接 Wi-Fi 无关：\n"
        "- slow-2g：网络极慢，仅适合传输少量文本\n"
        "- 2g：网络较慢，加载图片和脚本容易出现停顿\n"
        "- 3g：速度适中，加载大体积资源或复杂页面仍需等待\n"
        "- 4g：连接良好，可流畅加载常规富媒体内容"
    ),
    "source": {
        "label": _("MDN · NetworkInformation.effectiveType"),
        "url": f"{MDN_WEB_API_URL}/NetworkInformation/effectiveType",
    },
}

# ── Session 与 View 字段 ────────────────────────────────────────────────────
SESSION_PHASE: HoverConfig = {
    "title": _("会话阶段"),
    "description": _(
        "用户会话所处的生命周期节点：\n"
        "- start：创建新会话\n"
        "- rotate：旧会话闲置超时或达到时长上限后，轮换开启新会话\n"
        "- end：当前会话结束"
    ),
}
VIEW_LOADING_TYPE: HoverConfig = {
    "title": _("页面加载类型"),
    "description": _(
        "用户进入当前页面的导航方式：\n"
        "- initial_load：首次打开或刷新页面触发的整页加载\n"
        "- route_change：单页应用内的前端路由切换\n"
        "- session_renewal：会话续期后在当前页面重建视图\n"
        "- bf_cache：从浏览器的前进后退缓存直接恢复页面"
    ),
}
VIEW_LOADING_TIME: HoverConfig = {
    "title": _("页面加载耗时"),
    "description": _(
        "从进入页面（整页加载或路由切换）开始，到初始网络请求和页面内容变化趋于静止的总耗时，"
        "也可由业务代码手动指定完成时刻。"
    ),
    "user_experience": _("页面不仅展示出框架，首屏异步数据也加载完毕、不再频繁请求或跳动的时刻。"),
}
VIEW_LOADING_TIME_SOURCE: HoverConfig = {
    "title": _("页面加载计时方式"),
    "description": _(
        "页面加载耗时的统计方式：\n"
        "- auto：SDK 观察页面网络请求和 DOM 变化，自动判定页面稳定时刻\n"
        "- manual：业务代码调用接口，主动标记页面就绪时刻"
    ),
}
VIEW_PHASE: HoverConfig = {
    "title": _("页面阶段"),
    "description": _(
        "单次页面访问在不同节点分批上报的记录阶段：\n"
        "- start：进入页面时立即上报初始记录\n"
        "- update：页面加载耗时计算完成后补充更新\n"
        "- end：路由离开、页面关闭或会话到期时完成收尾上报"
    ),
}
VIEW_END_REASON: HoverConfig = {
    "title": _("页面结束原因"),
    "description": _(
        "触发当前页面访问结束的原因：\n"
        "- pushState、replaceState、popstate、hashchange：前端路由跳转离开当前页\n"
        "- manual：业务代码主动切换新页面视图\n"
        "- pagehide：关闭标签页、刷新或跳转到站外地址\n"
        "- bfcache：页面转入浏览器的前进后退缓存\n"
        "- session_expired：所属会话到期轮换\n"
        "- shutdown：SDK 停止采集"
    ),
}
IS_ACTIVE: HoverConfig = {
    "title": _("是否进行中"),
    "description": _(
        "当前会话或页面访问是否仍在进行中：\n"
        "- true：仍在进行中，后续产生的事件还会继续计入统计\n"
        "- false：已收到结束事件，或超过最大等待窗口后自动收口"
    ),
}
CLOSE_REASON: HoverConfig = {
    "title": _("关闭原因"),
    "description": _(
        "已结束的会话或页面访问的收口方式，仍在进行中时为空：\n"
        "- normal：收到页面离开、路由跳转或会话结束事件后正常关闭\n"
        "- timeout：长时间未收到结束事件（如浏览器崩溃或直接强退），由服务端超时自动收口"
    ),
}

# ── Resource 与 HTTP 字段 ───────────────────────────────────────────────────
URL_TEMPLATE: HoverConfig = {
    "title": _("资源路径"),
    "description": _(
        "隐去查询参数并将路径中的数字 ID、UUID 等动态片段替换为占位符后的路径模板（如 /api/orders/:id），"
        "便于按同类接口或资源聚合分析。"
    ),
    "source": {"label": _("OpenTelemetry · url.template"), "url": OTEL_URL_SEMCONV_URL},
}
RESOURCE_TYPE: HoverConfig = {
    "title": _("资源类型"),
    "description": _(
        "按请求接口或文件用途归类的资源类别：\n"
        "- fetch、xhr、beacon：脚本发起的异步数据请求和信标上报\n"
        "- js、css、font：脚本（含模块与 Worker）、样式表和字体文件\n"
        "- image、media：图片、图标和音视频文件\n"
        "- document：iframe 等页面内嵌子文档\n"
        "- other：未归入以上类别的其他资源"
    ),
}
RESOURCE_INITIATOR_TYPE: HoverConfig = {
    "title": _("资源发起方式"),
    "description": _(
        "发起本次资源请求的浏览器接口或标签（如 fetch、script、img），"
        "反映触发来源而非文件类型，例如样式表加载背景图时会记为 css。"
    ),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.initiatorType"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/initiatorType",
    },
}
RESOURCE_DELIVERY_TYPE: HoverConfig = {
    "title": _("资源获取方式"),
    "description": _(
        "浏览器实际交付资源响应的来源渠道：\n"
        "- other：常规网络请求，或跨域未配置 Timing-Allow-Origin 时浏览器未公开来源\n"
        "- cache：直接从浏览器 HTTP 缓存读取\n"
        "- navigational-prefetch：命中推测规则（Speculation Rules）预先拉取的内存缓存\n"
        "- cache-storage：由 Cache Storage 缓存交付\n"
        "- service_worker：由 Service Worker 拦截并从缓存交付响应"
    ),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.deliveryType"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/deliveryType",
    },
}
RESOURCE_PROTOCOL: HoverConfig = {
    "title": _("资源协议"),
    "description": _(
        "浏览器获取资源时协商使用的网络协议（如 http/1.1、h2、h3），跨域资源未开放 Timing-Allow-Origin 时为空。"
    ),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.nextHopProtocol"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/nextHopProtocol",
    },
}
RESOURCE_TRANSFER_SIZE: HoverConfig = {
    "title": _("传输大小"),
    "description": _(
        "资源经网络传输的估算字节数，浏览器为保护 Cookie 等隐私会用固定的 300 字节代替真实响应头大小：\n"
        "- 0：直接命中本地强缓存，或跨域资源未配置 Timing-Allow-Origin\n"
        "- 300：经服务端 304 协商校验后复用本地缓存，未重新下载正文\n"
        "- 大于 300：压缩后的响应体大小加上 300 字节固定响应头估值"
    ),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.transferSize"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/transferSize",
    },
}
RESOURCE_ENCODED_BODY_SIZE: HoverConfig = {
    "title": _("压缩后大小"),
    "description": _(
        "响应体在解压 gzip、Brotli 等内容编码前的字节大小，未启用压缩时与「资源大小」相同，"
        "跨域未开放 Timing-Allow-Origin 时为 0。"
    ),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.encodedBodySize"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/encodedBodySize",
    },
}
RESOURCE_SIZE: HoverConfig = {
    "title": _("资源大小"),
    "description": _(
        "响应体解压 gzip、Brotli 等内容编码后的实际字节大小，可对比「压缩后大小」评估压缩效果，"
        "跨域未开放 Timing-Allow-Origin 时为 0。"
    ),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.decodedBodySize"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/decodedBodySize",
    },
}
RESOURCE_RENDER_BLOCKING_STATUS: HoverConfig = {
    "title": _("渲染阻塞状态"),
    "description": _(
        "资源在加载完成前是否会推迟页面的首次画面渲染，常见于头部样式表和未加 async 或 defer 的同步脚本：\n"
        "- blocking：阻塞渲染，浏览器须先加载并处理完资源才能绘制画面\n"
        "- non-blocking：不阻塞渲染，可异步或延后加载"
    ),
    "source": {
        "label": _("MDN · PerformanceResourceTiming.renderBlockingStatus"),
        "url": f"{MDN_RESOURCE_TIMING_URL}/renderBlockingStatus",
    },
}
TIMING_INCOMPLETE: HoverConfig = {
    "title": _("请求时序不完整"),
    "description": _(
        "请求因中途取消、等待超时或缓冲区已满而未关联到浏览器资源时序记录，此时无 DNS、建连等分段耗时，"
        "总耗时仅统计到收到响应头为止。"
    ),
}

# ── Action 字段 ─────────────────────────────────────────────────────────────
ACTION_FRUSTRATION_TYPE: HoverConfig = {
    "title": _("异常点击类型"),
    "description": _(
        "用户在点击交互时遭遇受阻的信号，单次点击可同时命中多项：\n"
        "- rage_click（愤怒点击）：1 秒内对同一元素连续点击至少 3 次\n"
        "- dead_click（无响应点击）：点击可交互控件后，页面既无网络请求，也无界面变化或跳转\n"
        "- error_click（报错点击）：点击后的观察窗口内捕获到前端异常"
    ),
    "user_experience": _("点击按钮或链接后页面毫无反应、触发报错，以致用户焦急连点时的受阻体验。"),
}
FRUSTRATION_COUNT: HoverConfig = {
    "title": _("挫败行为数"),
    "description": _("页面访问或会话期间，触发愤怒点击、无响应点击或报错点击的用户操作次数。"),
}
ACTION_END_REASON: HoverConfig = {
    "title": _("操作观察结束原因"),
    "description": _(
        "SDK 结束本次点击交互耗时统计的原因：\n"
        "- activity_end：点击引发的网络请求和界面更新均已完成，耗时反映完整的交互响应时长\n"
        "- no_activity：点击后未触发网络请求或界面变化，耗时记为 0\n"
        "- timeout：交互活动持续超过 10 秒观察上限后停止统计\n"
        "- view_change、page_hidden、page_exit：观察期间发生路由跳转、切入后台或关闭页面\n"
        "- session_expired、shutdown：观察期间会话到期或 SDK 停止采集"
    ),
}

# ── Error、白屏与 CSP 字段 ──────────────────────────────────────────────────
ERROR_SOURCE: HoverConfig = {
    "title": _("错误来源"),
    "description": _(
        "捕获前端异常或页面质量问题的来源渠道：\n"
        "- window.error：未捕获的 JavaScript 运行时错误\n"
        "- unhandledrejection：未处理的 Promise 拒绝异常\n"
        "- resource：脚本、样式表或图片等静态资源加载失败\n"
        "- console：应用调用 console.error 输出的错误\n"
        "- custom：业务代码调用 SDK 接口主动上报的错误\n"
        "- csp：内容安全策略（CSP）违规事件\n"
        "- blank_screen：页面白屏确认告警"
    ),
}
BLANK_SCREEN_PHASE: HoverConfig = {
    "title": _("白屏记录阶段"),
    "description": _(
        "页面白屏检测所处的阶段：\n"
        "- detected（确认白屏）：初检疑似白屏且延迟复检仍为空白，正式记为白屏错误\n"
        "- recovered（已恢复）：此前确认白屏的页面后续渲染出有效内容\n"
        "- observation（观测）：仅作单次诊断记录（如页面处于骨架屏加载态或复检已恢复），不计为错误"
    ),
}
BLANK_SCREEN_REASON: HoverConfig = {
    "title": _("白屏原因"),
    "description": _(
        "视口网格采样得出的白屏诊断结论：\n"
        "- empty_viewport：挂载根节点存在，但视口采样点的空白比例达到白屏阈值\n"
        "- missing_root：未找到配置的应用挂载根节点，回退检测整页后仍为空白\n"
        "- loading_visible：页面正显示骨架屏或加载动画，仅作观测记录\n"
        "- insufficient_evidence：视口过小或被加载态遮挡导致有效采样点不足，跳过判定\n"
        "- activity_timeout：等待页面稳定超时，仅记录观测状态而不判为白屏\n"
        "- document_not_ready、detection_unavailable：文档尚未就绪或当前环境不支持采样"
    ),
}
BLANK_SCREEN_VALID_SAMPLE_COUNT: HoverConfig = {
    "title": _("有效采样点数"),
    "description": _("视口网格采样时剔除骨架屏、加载动画等占位元素后，实际参与空白比例计算的采样点数量。"),
}
CSP_EFFECTIVE_DIRECTIVE: HoverConfig = {
    "title": _("CSP 有效指令"),
    "description": _(
        "实际触发内容安全策略（CSP）违规的细分指令（如 script-src-elem、img-src），"
        "即便原策略仅配置了 default-src 兜底也会记录具体命中的指令。"
    ),
    "source": {
        "label": _("MDN · SecurityPolicyViolationEvent.effectiveDirective"),
        "url": f"{MDN_CSP_EVENT_URL}/effectiveDirective",
    },
}
CSP_VIOLATED_DIRECTIVE: HoverConfig = {
    "title": _("CSP 违反指令"),
    "description": _(
        "被违反的内容安全策略（CSP）指令名称，属于「CSP 有效指令」的历史兼容属性，现代浏览器中两者取值一致。"
    ),
    "source": {
        "label": _("MDN · SecurityPolicyViolationEvent.violatedDirective"),
        "url": f"{MDN_CSP_EVENT_URL}/violatedDirective",
    },
}
CSP_BLOCKED_URI: HoverConfig = {
    "title": _("CSP 违规目标"),
    "description": _(
        "因违反内容安全策略而被拦截或上报的资源地址，内联代码或动态求值违规时会记为 inline、eval、data 或 blob 等标识。"
    ),
    "source": {
        "label": _("MDN · SecurityPolicyViolationEvent.blockedURI"),
        "url": f"{MDN_CSP_EVENT_URL}/blockedURI",
    },
}
CSP_DISPOSITION: HoverConfig = {
    "title": _("CSP 处置方式"),
    "description": _(
        "浏览器按策略配置对违规资源采取的处理方式：\n"
        "- enforce（拦截）：执行强制策略，阻断违规资源的加载或运行\n"
        "- report（仅报告）：处于仅报告模式（Report-Only），只上报违规事件而不阻断页面运行"
    ),
    "source": {
        "label": _("MDN · SecurityPolicyViolationEvent.disposition"),
        "url": f"{MDN_CSP_EVENT_URL}/disposition",
    },
}
CSP_STATUS_CODE: HoverConfig = {
    "title": _("CSP 状态码"),
    "description": _(
        "触发内容安全策略违规的宿主页面自身的 HTTP 状态码（如 200），而非被拦截资源的响应码，非 HTTP 页面时为 0。"
    ),
    "source": {
        "label": _("MDN · SecurityPolicyViolationEvent.statusCode"),
        "url": f"{MDN_CSP_EVENT_URL}/statusCode",
    },
}

# ── Long Task 字段 ──────────────────────────────────────────────────────────
LONG_TASK_ENTRY_TYPE: HoverConfig = {
    "title": _("长任务类型"),
    "description": _(
        "浏览器采集主线程超过 50 ms 耗时任务所使用的接口类型：\n"
        "- long-animation-frame（长动画帧）：包含完整的渲染帧周期、主线程阻塞时长和慢脚本函数归因\n"
        "- long-task（长任务）：不支持长动画帧时的降级采集，仅记录长任务的起止时间和总耗时"
    ),
    "source": {"label": _("MDN · PerformanceLongAnimationFrameTiming"), "url": MDN_LOAF_URL},
}
LONG_TASK_BLOCKING_DURATION: HoverConfig = {
    "title": _("主线程阻塞耗时"),
    "description": _(
        "长动画帧超出 50 ms 预算、实际阻塞主线程响应用户输入等高优先级任务的时长（毫秒），"
        "普通长任务降级采集时无此数据。"
    ),
    "user_experience": _("阻塞时间越长，点击、输入或滚动时越容易感觉到页面卡顿和掉帧。"),
    "source": {
        "label": _("MDN · PerformanceLongAnimationFrameTiming.blockingDuration"),
        "url": f"{MDN_LOAF_URL}/blockingDuration",
    },
}
LONG_TASK_SCRIPT_FORCED_STYLE_AND_LAYOUT_DURATION: HoverConfig = {
    "title": _("强制样式与布局耗时"),
    "description": _(
        "脚本修改 DOM 后立即读取几何属性（如 offsetHeight），迫使浏览器同步重算样式与布局所耗费的时间（毫秒），"
        "过高通常意味着存在布局抖动。"
    ),
    "source": {
        "label": _("MDN · PerformanceScriptTiming.forcedStyleAndLayoutDuration"),
        "url": f"{MDN_WEB_API_URL}/PerformanceScriptTiming/forcedStyleAndLayoutDuration",
    },
}

# ── WebSocket 字段 ──────────────────────────────────────────────────────────
WEBSOCKET_CLOSE_CODE: HoverConfig = {
    "title": _("关闭码"),
    "description": _(
        "WebSocket 连接断开时返回的状态码（1000～4999），用于标识关闭原因，常见取值包括：\n"
        "- 1000：通信正常结束并关闭连接\n"
        "- 1001：一端主动离开，例如关闭标签页、页面跳转或服务端重启\n"
        "- 1006：连接异常中断（如网络闪断），未收到关闭握手帧"
    ),
    "source": {"label": _("MDN · CloseEvent.code"), "url": f"{MDN_WEB_API_URL}/CloseEvent/code"},
}
WEBSOCKET_CLOSE_WAS_CLEAN: HoverConfig = {
    "title": _("正常关闭握手"),
    "description": _(
        "WebSocket 连接是否完成完整的关闭握手后正常断开：\n"
        "- true：客户端与服务端已完成关闭帧交换，连接正常关闭\n"
        "- false：网络中断、连接重置或对端未响应，连接异常断开"
    ),
    "source": {"label": _("MDN · CloseEvent.wasClean"), "url": f"{MDN_WEB_API_URL}/CloseEvent/wasClean"},
}

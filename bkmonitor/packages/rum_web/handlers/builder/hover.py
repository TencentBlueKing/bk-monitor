"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from copy import deepcopy
from typing import Any

from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from semconv.rum import hover as vital_hover
from semconv.rum.field import HoverConfig


Hover = dict[str, Any]
Text = str | Promise
Source = tuple[Text, str]

RESOURCE_TIMING_SOURCE: Source = (_("W3C · Resource Timing"), "https://www.w3.org/TR/resource-timing/")
SERVICE_WORKER_SOURCE: Source = (
    _("W3C · Service Worker respondWith"),
    "https://w3c.github.io/ServiceWorker/#fetch-event-respondwith",
)
NAVIGATION_TIMING_SOURCE: Source = (
    _("W3C · Navigation Timing Level 2"),
    "https://www.w3.org/TR/navigation-timing-2/",
)
LOADING_TIME_SOURCE: Source = (
    _("Datadog · Loading Time"),
    "https://docs.datadoghq.com/real_user_monitoring/browser/monitoring_page_performance/",
)
VITAL_HOVERS: dict[str, HoverConfig] = {
    "ttfb": vital_hover.TTFB,
    "fcp": vital_hover.FCP,
    "lcp": vital_hover.LCP,
    "inp": vital_hover.INP,
    "cls": vital_hover.CLS,
}
VITAL_SOURCES: dict[str, Source] = {
    metric: (hover["source"]["label"], hover["source"]["url"]) for metric, hover in VITAL_HOVERS.items()
}


def _hover(
    title: Text,
    description: Text,
    *,
    source: Source | None = None,
) -> Hover:
    result: Hover = {"title": title, "description": description}
    if source is not None:
        result["source"] = {"label": source[0], "url": source[1]}
    return result


RESOURCE_PHASE_HOVERS: dict[str, Hover] = {
    "total": _hover(
        _("总耗时"),
        _("从请求开始到接收完响应的总时间。"),
        source=RESOURCE_TIMING_SOURCE,
    ),
    "redirect": _hover(
        _("重定向"),
        _("从第一次重定向开始到最后一次重定向结束的时间。"),
        source=RESOURCE_TIMING_SOURCE,
    ),
    "prepare": _hover(
        _("发起前等待"),
        _("从请求开始或重定向结束，到开始查询 DNS 或获取资源的时间。"),
        source=RESOURCE_TIMING_SOURCE,
    ),
    "queueing": _hover(
        _("排队"),
        _("从请求开始或重定向结束到 workerStart 的时间。"),
        source=RESOURCE_TIMING_SOURCE,
    ),
    "sw_startup": _hover(
        _("启动"),
        _("从 workerStart 到 fetchStart 的时间，用来估算 Service Worker 启动阶段。"),
        source=RESOURCE_TIMING_SOURCE,
    ),
    "sw_request": _hover(
        _("发送请求"),
        _("从 fetchStart 到 requestStart 的时间，用来估算请求交给 Service Worker 的阶段。"),
        source=RESOURCE_TIMING_SOURCE,
    ),
    "sw_respond_with": _hover(
        _("respondWith"),
        _("从请求开始到响应开始的估算时长，可能与等待首字节重叠。"),
        source=SERVICE_WORKER_SOURCE,
    ),
    "dns": _hover(
        _("DNS 查询"),
        _("将域名解析为服务器地址的时间。命中 DNS 缓存或复用连接时可能为 0。"),
        source=RESOURCE_TIMING_SOURCE,
    ),
    "connect": _hover(
        _("建立连接"),
        _("浏览器与服务器建立连接的时间。TLS 握手单独计时，复用连接时此项可为 0。"),
        source=RESOURCE_TIMING_SOURCE,
    ),
    "tls": _hover(
        _("TLS 握手"),
        _("浏览器与服务器协商加密连接的时间。复用连接时可能为 0。"),
        source=RESOURCE_TIMING_SOURCE,
    ),
    "first_byte": _hover(
        _("等待首字节"),
        _(
            "从连接完成到收到响应首字节的时间。缓存响应从 fetchStart 算起，Service Worker 响应优先从 requestStart 算起。"
        ),
        source=RESOURCE_TIMING_SOURCE,
    ),
    "download": _hover(
        _("内容传输"),
        _("从收到响应首字节到接收完响应的时间。缺少首字节时间时，部分请求从开始获取资源算起。"),
        source=RESOURCE_TIMING_SOURCE,
    ),
}

VIEW_PHASE_HOVERS: dict[str, Hover] = {
    "prepare": _hover(
        _("浏览器准备"),
        _("从导航开始或页面激活，到 Service Worker 介入或开始获取主文档的时间，可能包含重定向。"),
        source=VITAL_SOURCES["ttfb"],
    ),
    "dns": _hover(
        _("DNS 查询"),
        _("将页面域名解析为服务器地址的时间。命中 DNS 缓存时通常接近 0。"),
        source=VITAL_SOURCES["ttfb"],
    ),
    "connect": _hover(
        _("建立连接"),
        _("浏览器与服务器建立连接的时间，HTTPS 连接还包括 TLS 握手。"),
        source=VITAL_SOURCES["ttfb"],
    ),
    "first_byte": _hover(
        _("等待首字节"),
        _("从连接完成到收到主文档响应首字节的时间，包括发出请求前的等待。"),
        source=VITAL_SOURCES["ttfb"],
    ),
    "dom_processing": _hover(
        _("内容传输与 DOM 处理"),
        _("从收到首字节到 DOMContentLoaded 的时间，包括接收 HTML、构建 DOM 和执行相关脚本。"),
        source=NAVIGATION_TIMING_SOURCE,
    ),
    "resource_load": _hover(
        _("剩余资源加载"),
        _("从 DOMContentLoaded 到 load 事件的时间，可能仍在加载图片、字体等资源。"),
        source=NAVIGATION_TIMING_SOURCE,
    ),
    "page_stable": _hover(
        _("等待页面稳定"),
        _("自动计时时，从 load 事件到 SDK 判定页面稳定的时间。若页面更早稳定，此项为 0。"),
        source=LOADING_TIME_SOURCE,
    ),
}

VIEW_NAVIGATION_PHASE_HOVERS: dict[str, Hover] = {
    **{key: RESOURCE_PHASE_HOVERS[key] for key in ("redirect", "dns", "connect", "tls", "download")},
    "prepare": _hover(
        _("发起前等待"),
        _("从导航开始或重定向结束，到开始获取主文档的时间。"),
        source=NAVIGATION_TIMING_SOURCE,
    ),
    "first_byte": _hover(
        _("等待首字节"),
        _("从连接完成到收到主文档响应首字节的时间。"),
        source=NAVIGATION_TIMING_SOURCE,
    ),
    "dom_parsing": _hover(
        _("DOM 解析"),
        _("从接收完主文档到 HTML 解析完成的时间，可能包含同步脚本执行。"),
        source=NAVIGATION_TIMING_SOURCE,
    ),
    "resource_load": _hover(
        _("资源加载"),
        _("从 HTML 解析完成到 load 事件开始的时间，包括延迟脚本执行、DOMContentLoaded 事件处理和子资源加载。"),
        source=NAVIGATION_TIMING_SOURCE,
    ),
    "page_stable": _hover(
        _("等待页面稳定"),
        _("从 load 事件开始计时。等到 load 事件处理结束且 SDK 判定页面稳定时停止，仅适用于自动计时。"),
        source=LOADING_TIME_SOURCE,
    ),
}

MILESTONE_HOVERS: dict[str, Hover] = {
    "dom_complete": _hover(
        _("DOM 加载完成"),
        _("文档和初始子资源已加载完成，页面仍可能发起异步请求。"),
        source=NAVIGATION_TIMING_SOURCE,
    ),
    "load_event": _hover(
        _("load 事件结束"),
        _("浏览器已处理完页面的 load 事件，包括该事件的同步回调。"),
        source=NAVIGATION_TIMING_SOURCE,
    ),
    "page_stable": _hover(
        _("页面稳定"),
        _("自动计时时，SDK 判定页面稳定的时间。导航时序中若 load 事件结束得更晚，以事件结束时间为准。"),
        source=LOADING_TIME_SOURCE,
    ),
}

RATING_HOVERS: dict[str, Hover] = {
    "good": _hover(_("良好"), _("指标值不超过良好上限。")),
    "needs_improvement": _hover(_("需改进"), _("指标值高于良好上限，且不超过需改进上限。")),
    "poor": _hover(_("差"), _("指标值高于需改进上限。")),
}


def clone_hover(hover: Hover | None) -> Hover | None:
    return deepcopy(hover) if hover is not None else None


def get_vital_hover(metric: str) -> Hover | None:
    return clone_hover(VITAL_HOVERS.get(metric.lower()))


def get_milestone_hover(milestone: str) -> Hover | None:
    return clone_hover(MILESTONE_HOVERS.get(milestone))


def get_rating_hover(rating: str) -> Hover | None:
    return clone_hover(RATING_HOVERS.get(rating))

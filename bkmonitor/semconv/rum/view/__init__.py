"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from dataclasses import replace
from constants.otel_query import FieldTypeEnum
from semconv.rum import common, virtual
from semconv.rum.field import FieldSpec
from semconv.rum.registry import FieldRegistry
from semconv.rum.trace import SpanSpec


class ViewSpec(FieldSpec):
    """View 层级保留维度与派生字段目录。"""

    VIRTUAL_BROWSER = virtual.BROWSER
    VIRTUAL_NETWORK = virtual.NETWORK
    VIRTUAL_VIEWPORT = virtual.VIEWPORT

    APP_NAME = common.raw_field("app_name")
    RESOURCE_SERVICE_NAME = common.raw_field("resource.service.name")
    RESOURCE_SERVICE_VERSION = common.raw_field("resource.service.version")
    RESOURCE_DEPLOYMENT_ENVIRONMENT_NAME = common.raw_field("resource.deployment.environment.name")
    RESOURCE_TELEMETRY_SDK_NAME = common.raw_field("resource.telemetry.sdk.name")
    RESOURCE_TELEMETRY_SDK_VERSION = common.raw_field("resource.telemetry.sdk.version")
    RESOURCE_TELEMETRY_SDK_LANGUAGE = common.raw_field("resource.telemetry.sdk.language")
    RESOURCE_DEVICE_TYPE = common.raw_field("resource.device.type")
    RESOURCE_USER_AGENT_NAME = common.raw_field("resource.user_agent.name")
    RESOURCE_USER_AGENT_VERSION = common.raw_field("resource.user_agent.version")
    RESOURCE_USER_AGENT_OS_NAME = common.raw_field("resource.user_agent.os.name")
    ATTRIBUTES_NETWORK_CONNECTION_TYPE = common.raw_field("attributes.network.connection.type")
    ATTRIBUTES_NETWORK_EFFECTIVE_TYPE = common.raw_field("attributes.network.effective_type")
    ATTRIBUTES_BROWSER_VIEWPORT_WIDTH = common.raw_field("attributes.browser.viewport.width")
    ATTRIBUTES_BROWSER_VIEWPORT_HEIGHT = common.raw_field("attributes.browser.viewport.height")
    ATTRIBUTES_USER_ID = common.raw_field("attributes.user.id")
    ATTRIBUTES_SESSION_ID = common.raw_field("attributes.session.id")
    ATTRIBUTES_VIEW_ID = common.raw_field("attributes.view.id")
    ATTRIBUTES_VIEW_NAME = common.raw_field("attributes.view.name")
    ATTRIBUTES_VIEW_LOADING_TYPE = common.raw_field("attributes.view.loading_type")
    ATTRIBUTES_VIEW_URL = common.raw_field("attributes.view.url")
    ATTRIBUTES_VIEW_URL_TEMPLATE = common.raw_field("attributes.view.url_template")
    ATTRIBUTES_VIEW_PREVIOUS_URL_TEMPLATE = common.raw_field("attributes.view.previous_url_template")
    ATTRIBUTES_VIEW_LOADING_TIME = common.raw_field("attributes.view.loading_time", FieldTypeEnum.DOUBLE.value)
    # 页面加载时序与 Span attributes.timing.* 共用元数据。
    ATTRIBUTES_TIMING_START_TIME = common.raw_field("attributes.timing.start_time")
    ATTRIBUTES_TIMING_REDIRECT_START = common.raw_field("attributes.timing.redirect_start")
    ATTRIBUTES_TIMING_REDIRECT_END = common.raw_field("attributes.timing.redirect_end")
    ATTRIBUTES_TIMING_FETCH_START = common.raw_field("attributes.timing.fetch_start")
    ATTRIBUTES_TIMING_WORKER_START = common.raw_field("attributes.timing.worker_start")
    ATTRIBUTES_TIMING_WORKER_ROUTER_EVALUATION_START = common.raw_field(
        "attributes.timing.worker_router_evaluation_start"
    )
    ATTRIBUTES_TIMING_WORKER_CACHE_LOOKUP_START = common.raw_field("attributes.timing.worker_cache_lookup_start")
    ATTRIBUTES_TIMING_DOMAIN_LOOKUP_START = common.raw_field("attributes.timing.domain_lookup_start")
    ATTRIBUTES_TIMING_DOMAIN_LOOKUP_END = common.raw_field("attributes.timing.domain_lookup_end")
    ATTRIBUTES_TIMING_CONNECT_START = common.raw_field("attributes.timing.connect_start")
    ATTRIBUTES_TIMING_SECURE_CONNECTION_START = common.raw_field("attributes.timing.secure_connection_start")
    ATTRIBUTES_TIMING_CONNECT_END = common.raw_field("attributes.timing.connect_end")
    ATTRIBUTES_TIMING_REQUEST_START = common.raw_field("attributes.timing.request_start")
    ATTRIBUTES_TIMING_RESPONSE_START = common.raw_field("attributes.timing.response_start")
    ATTRIBUTES_TIMING_FINAL_RESPONSE_HEADERS_START = common.raw_field("attributes.timing.final_response_headers_start")
    ATTRIBUTES_TIMING_RESPONSE_END = common.raw_field("attributes.timing.response_end")
    ATTRIBUTES_TIMING_UNLOAD_EVENT_START = common.raw_field("attributes.timing.unload_event_start")
    ATTRIBUTES_TIMING_UNLOAD_EVENT_END = common.raw_field("attributes.timing.unload_event_end")
    ATTRIBUTES_TIMING_DOM_INTERACTIVE = common.raw_field("attributes.timing.dom_interactive")
    ATTRIBUTES_TIMING_DOM_CONTENT_LOADED_EVENT_START = common.raw_field(
        "attributes.timing.dom_content_loaded_event_start"
    )
    ATTRIBUTES_TIMING_DOM_CONTENT_LOADED_EVENT_END = common.raw_field("attributes.timing.dom_content_loaded_event_end")
    ATTRIBUTES_TIMING_DOM_COMPLETE = common.raw_field("attributes.timing.dom_complete")
    ATTRIBUTES_TIMING_LOAD_EVENT_START = common.raw_field("attributes.timing.load_event_start")
    ATTRIBUTES_TIMING_LOAD_EVENT_END = common.raw_field("attributes.timing.load_event_end")
    ATTRIBUTES_TIMING_ACTIVATION_START = common.raw_field("attributes.timing.activation_start")
    ATTRIBUTES_TIMING_WORKER_MATCHED_ROUTER_SOURCE = common.raw_field("attributes.timing.worker_matched_router_source")
    ATTRIBUTES_TIMING_WORKER_FINAL_ROUTER_SOURCE = common.raw_field("attributes.timing.worker_final_router_source")
    ATTRIBUTES_TIMING_INCOMPLETE = common.raw_field("attributes.timing.incomplete")
    TRACE_COUNT = common.TRACE_COUNT
    ERROR_COUNT = common.ERROR_COUNT
    JS_ERROR_COUNT = common.JS_ERROR_COUNT
    ACTION_COUNT = common.ACTION_COUNT
    FRUSTRATION_COUNT = common.FRUSTRATION_COUNT
    REQUEST_COUNT = common.REQUEST_COUNT
    REQUEST_ERROR_COUNT = common.REQUEST_ERROR_COUNT
    LONG_TASK_COUNT = common.LONG_TASK_COUNT
    IS_ACTIVE = common.IS_ACTIVE
    CLOSE_REASON = common.CLOSE_REASON
    CLOSE_TIME = common.CLOSE_TIME
    DURATION = common.DURATION
    START_TIME = common.START_TIME
    END_TIME = common.END_TIME
    CLS = replace(SpanSpec.from_field("CLS"), field_name="web_vitals.cls")
    LCP = replace(SpanSpec.from_field("LCP"), field_name="web_vitals.lcp")
    FCP = replace(SpanSpec.from_field("FCP"), field_name="web_vitals.fcp")
    INP = replace(SpanSpec.from_field("INP"), field_name="web_vitals.inp")
    TTFB = replace(SpanSpec.from_field("TTFB"), field_name="web_vitals.ttfb")

    @classmethod
    def fields(cls) -> list[FieldSpec]:
        return _FIELDS.fields()

    @classmethod
    def from_field(cls, field_name: str) -> FieldSpec:
        return _FIELDS.from_field(field_name)


_FIELDS = FieldRegistry(ViewSpec(field_name=""))

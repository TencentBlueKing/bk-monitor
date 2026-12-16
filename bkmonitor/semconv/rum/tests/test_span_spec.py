"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import pytest

from semconv.constants import SpanKind, SpanStatusCode
from semconv.rum.constants import (
    ActionEndReason,
    BlankScreenPhase,
    CspDisposition,
    ErrorSource,
    ResourceType,
    RumSpanKind,
    RumSpanType,
    SdkLanguage,
    ViewLoadingType,
    VitalMetric,
    NetworkStatus,
    NetworkConnectionType,
    WebSocketErrorPhase,
    WebSocketPhase,
)
from semconv.rum.attributes import (
    common_attributes,
    error_attributes,
    device_attributes,
    vital_attributes,
    virtual_attributes,
    http_attributes,
)
from semconv.rum.field import FieldSpec, RatingThreshold
from semconv.rum.registry import FieldRegistry
from semconv.rum.session import SessionSpec
from semconv.rum.trace import SpanSpec
from semconv.rum.trace.status import Status
from semconv.rum.view import ViewSpec


class TestRatingThreshold:
    """RatingThreshold 基础行为测试。"""

    def test_frozen_immutable(self):
        """RatingThreshold 为 frozen dataclass，不可修改。"""
        level = RatingThreshold(rating="good", value=2500)
        with pytest.raises((AttributeError, TypeError)):
            level.rating = "poor"  # type: ignore[misc]

    def test_poor_level_no_value(self):
        """末项省略 value 并兜底。"""
        level = RatingThreshold(rating="poor")
        assert level.value is None

    def test_equality(self):
        """相同参数的 RatingThreshold 相等。"""
        a = RatingThreshold(rating="good", value=2500)
        b = RatingThreshold(rating="good", value=2500)
        assert a == b


class TestFieldSpec:
    """FieldSpec 基础行为测试。"""

    def test_default_alias_is_empty(self):
        """原子字段不含结构前缀，field_alias 默认空串。"""
        spec = FieldSpec(field_name="foo")
        assert spec.field_alias == ""

    def test_default_display_type_is_none(self):
        """field_display_type 默认为 None。"""
        spec = FieldSpec(field_name="foo")
        assert spec.field_display_type is None

    def test_default_rating_config_is_empty(self):
        """rating_config 默认为空元组。"""
        spec = FieldSpec(field_name="foo")
        assert spec.rating_config == ()

    def test_frozen_immutable(self):
        """FieldSpec 为 frozen dataclass，不可修改。"""
        spec = FieldSpec(field_name="foo")
        with pytest.raises((AttributeError, TypeError)):
            spec.field_name = "bar"  # type: ignore[misc]

    def test_children_only_uppercase_fieldspec(self):
        """children() 只返回大写类属性中的 FieldSpec 实例。"""
        children = list(SpanSpec.KIND.children())
        assert children == []

    def test_children_composite(self):
        """复合字段的 children() 返回直接子字段。"""
        children = list(Status(field_name="status").children())
        assert Status.CODE in children
        assert Status.MESSAGE in children


class TestFieldRegistry:
    """FieldRegistry 注册与查找行为测试。"""

    def test_duplicate_path_raises(self):
        """重复路径注册时明确失败。"""

        class DupSpec(FieldSpec):
            A = FieldSpec(field_name="x")
            B = FieldSpec(field_name="x")

        with pytest.raises(ValueError, match="重复注册"):
            FieldRegistry(DupSpec(field_name=""))

    def test_unknown_field_returns_bare_spec(self):
        """未注册路径返回仅含原始字段名的 FieldSpec。"""
        result = SpanSpec.from_field("xxx.unknown")
        assert result == FieldSpec("xxx.unknown")
        assert result.field_alias == ""

    def test_unknown_field_is_not_cached(self):
        """未注册路径每次返回新对象（不共享引用）。"""
        a = SpanSpec.from_field("not_exist")
        b = SpanSpec.from_field("not_exist")
        assert a == b
        assert a is not b

    def test_known_field_returns_bound_spec(self):
        """已注册路径返回 bound spec，get_full_field_name() 返回完整路径。"""
        spec = SpanSpec.from_field("attributes.span_type")
        assert spec.get_full_field_name() == "attributes.span_type"
        # bound spec 是新对象，不与原始 FieldSpec 实例共享引用
        assert spec is not SpanSpec.ATTRIBUTES.SPAN_TYPE
        # 但字段语义相同
        assert spec.field_name == SpanSpec.ATTRIBUTES.SPAN_TYPE.field_name
        assert spec.field_alias == SpanSpec.ATTRIBUTES.SPAN_TYPE.field_alias


class TestSpanSpec:
    """SpanSpec 字段树查找行为测试。"""

    # ------------------------------------------------------------------
    # 字段路径可查找（get_full_field_name() 返回完整路径）
    # ------------------------------------------------------------------

    @pytest.mark.parametrize(
        "path",
        [
            # 根级标量字段
            "kind",
            "elapsed_time",
            "span_name",
            "start_time",
            "end_time",
            "time",
            "app_name",
            "bk_biz_id",
            "trace_state",
            # 根级复合字段
            "status",
            "attributes",
            "events",
            "links",
            # status.*
            "status.code",
            "status.message",
            # attributes 深层嵌套
            "attributes.span_type",
            "attributes.url.template",
            "attributes.url.full",
            "attributes.url.scheme",
            "attributes.http.request.method",
            "attributes.server.address",
            "attributes.browser.screen.height",
            "attributes.browser.viewport.width",
            "attributes.code.lineno",
            "attributes.code.filepath",
            "attributes.error.source",
            "attributes.session.id",
            "attributes.tab.id",
            "attributes.blank_screen.reason",
            "attributes.blank_screen.empty_ratio",
            "attributes.blank_screen.phase",
            "attributes.blank_screen.valid_sample_count",
            "attributes.blank_screen.id",
            "attributes.csp.effective_directive",
            "attributes.csp.blocked_uri",
            "attributes.csp.disposition",
            "attributes.csp.violated_directive",
            "attributes.csp.source_file",
            "attributes.csp.line_number",
            "attributes.csp.column_number",
            "attributes.csp.status_code",
            "attributes.csp.original_policy",
            "attributes.websocket.phase",
            "attributes.websocket.connection.id",
            "attributes.websocket.error.phase",
            "attributes.websocket.close.code",
            "attributes.websocket.close.was_clean",
            "attributes.websocket.close.reason",
            "attributes.view.id",
            "attributes.view.loading_type",
            "attributes.view.url",
            "attributes.view.url_template",
            "attributes.view.end_reason",
            "attributes.resource.encoded_body_size",
            "attributes.resource.transfer_size",
            "attributes.resource.delivery_type",
            "attributes.resource.render_blocking_status",
            "attributes.resource.initiator_type",
            "attributes.action.name",
            "attributes.action.ids",
            "attributes.action.target.path",
            "attributes.network.effective_type",
            "attributes.vital.id",
            "attributes.vital.version",
            "attributes.vital.lcp.target",
            "attributes.vital.inp.target_selector",
            "attributes.vital.cls.target_selector",
            "attributes.timing.incomplete",
            # resource.*
            "resource.user_agent.name",
            "resource.device.type",
            "resource.session.sample_rate",
            "resource.telemetry.sdk.language",
            # events.*
            "events.name",
            "events.timestamp",
            "events.attributes.exception.type",
            # Web Vitals 虚拟字段（根级）
            "LCP",
            "CLS",
            "INP",
            "FCP",
            "TTFB",
        ],
    )
    def test_field_full_name(self, path: str):
        """所有已注册字段路径，get_full_field_name() 均返回完整路径。"""
        spec = SpanSpec.from_field(path)
        assert spec in SpanSpec.fields()
        assert spec.get_full_field_name() == path

    def test_deprecated_fields_are_not_registered(self):
        field_names = {field.get_full_field_name() for field in SpanSpec.fields()}
        assert "status.code" in field_names
        assert field_names.isdisjoint(
            {
                "attributes.outcome.type",
                "attributes.resource.url",
                "attributes.view.version",
                "resource.url",
            }
        )

    # ------------------------------------------------------------------
    # 字段语义与原始 spec 一致（field_name 对齐）
    # ------------------------------------------------------------------

    def test_field_name_semantics(self):
        """bound spec 的 field_name 与原始 FieldSpec 实例保持一致。"""
        assert SpanSpec.from_field("kind").field_name == SpanSpec.KIND.field_name
        assert SpanSpec.from_field("links").field_name == SpanSpec.LINKS.field_name
        assert SpanSpec.from_field("events").field_name == SpanSpec.EVENTS.field_name
        assert SpanSpec.from_field("status.code").field_name == Status.CODE.field_name
        assert SpanSpec.from_field("status.message").field_name == Status.MESSAGE.field_name
        assert SpanSpec.from_field("attributes.span_type").field_name == common_attributes.SPAN_TYPE.field_name
        assert SpanSpec.from_field("attributes.url.template").field_name == http_attributes.URL_TEMPLATE.field_name
        assert SpanSpec.from_field("attributes.code.lineno").field_name == error_attributes.ERROR_LINENO.field_name
        assert SpanSpec.from_field("attributes.vital.id").field_name == vital_attributes.VITAL_ID.field_name
        assert (
            SpanSpec.from_field("attributes.vital.lcp.target").field_name
            == vital_attributes.VITAL_LCP_TARGET.field_name
        )
        assert (
            SpanSpec.from_field("resource.user_agent.name").field_name == common_attributes.USER_AGENT_NAME.field_name
        )
        assert SpanSpec.from_field("resource.device.type").field_name == device_attributes.DEVICE_TYPE.field_name
        assert SpanSpec.from_field("LCP").field_name == virtual_attributes.LCP.field_name
        assert SpanSpec.from_field("CLS").field_name == virtual_attributes.CLS.field_name

    # ------------------------------------------------------------------
    # 枚举字段的 option_values
    # ------------------------------------------------------------------

    @pytest.mark.parametrize(
        "path, expected",
        [
            ("attributes.span_type", RumSpanType),
            ("kind", RumSpanKind),
            ("status.code", SpanStatusCode),
            ("attributes.view.loading_type", ViewLoadingType),
            ("attributes.vital.metric", VitalMetric),
            ("attributes.network.status", NetworkStatus),
            ("attributes.network.connection.type", NetworkConnectionType),
            ("attributes.action.end_reason", ActionEndReason),
            ("attributes.error.source", ErrorSource),
            ("attributes.resource.type", ResourceType),
            ("resource.telemetry.sdk.language", SdkLanguage),
            ("attributes.blank_screen.phase", BlankScreenPhase),
            ("attributes.csp.disposition", CspDisposition),
            ("attributes.websocket.phase", WebSocketPhase),
            ("attributes.websocket.error.phase", WebSocketErrorPhase),
        ],
    )
    def test_enum_option_values(self, path: str, expected):
        """枚举字段携带正确的 option_values 类型。"""
        assert SpanSpec.from_field(path).option_values is expected

    def test_rum_span_kind_only_changes_display_names(self):
        assert [value for value, _ in RumSpanKind.choices()] == [kind.value for kind in SpanKind]
        assert dict(RumSpanKind.choices()) == {
            0: "未定义",
            1: "内部调用",
            2: "服务端",
            3: "客户端",
            4: "生产者",
            5: "消费者",
        }
        assert SpanKind.CLIENT.label == "同步主调"

    def test_resource_type_choices_use_raw_values_as_labels(self):
        assert ResourceType.choices() == [(member.value, member.value) for member in ResourceType]

    def test_view_loading_type_choices(self):
        """页面加载类型枚举展示名称与设计规范对齐。"""
        choices: list[tuple[str, str]] = [(value, str(label)) for value, label in ViewLoadingType.choices()]
        assert choices == [
            ("initial_load", "初始加载"),
            ("route_change", "路由切换"),
            ("session_renewal", "会话切换"),
            ("bf_cache", "前进后退缓存恢复"),
        ]

    # ------------------------------------------------------------------
    # 时间字段的单位与展示类型
    # ------------------------------------------------------------------

    @pytest.mark.parametrize(
        "path, unit, display_type",
        [
            ("start_time", "us", "datetime"),
            ("end_time", "us", "datetime"),
            ("elapsed_time", "us", "duration"),
            ("attributes.timing.fetch_start", "ms", "duration"),
            ("attributes.view.custom_timings.checkout_ready", "ms", "duration"),
        ],
    )
    def test_time_field_metadata(self, path: str, unit: str, display_type):
        """时间字段携带正确的单位和展示类型。"""
        spec = SpanSpec.from_field(path)
        assert spec.field_unit == unit
        assert spec.field_display_type == display_type

    def test_deprecated_fields_are_unregistered(self):
        fields = {spec.get_full_field_name() for spec in SpanSpec.fields()}
        assert fields.isdisjoint(
            {
                "attributes.error.handled",
                "attributes.session.has_replay",
                "attributes.view.previous",
                "attributes.resource.cache.hit",
                "events.attributes.exception.message",
            }
        )

    # ------------------------------------------------------------------
    # Web Vitals 单位、展示类型与评级阈值
    # ------------------------------------------------------------------

    @pytest.mark.parametrize(
        "path, unit, display_type",
        [
            ("LCP", "ms", "duration"),
            ("INP", "ms", "duration"),
            ("FCP", "ms", "duration"),
            ("TTFB", "ms", "duration"),
            ("CLS", None, None),
        ],
    )
    def test_vital_field_metadata(self, path: str, unit, display_type):
        """Web Vitals 字段携带正确的单位和展示类型。"""
        spec = SpanSpec.from_field(path)
        assert spec.field_unit == unit
        assert spec.field_display_type == display_type

    def test_lcp_rating_config(self):
        """LCP 评级阈值使用字段单位（ms），末项省略 value 并兜底。"""
        lcp = SpanSpec.from_field("LCP")
        assert len(lcp.rating_config) == 3
        assert lcp.rating_config[0] == RatingThreshold(rating="good", value=2500)
        assert lcp.rating_config[1] == RatingThreshold(rating="needs_improvement", value=4000)
        assert lcp.rating_config[2] == RatingThreshold(rating="poor")
        assert lcp.rating_config[2].value is None

    def test_cls_rating_config(self):
        """CLS 评级阈值无单位，数值为小数。"""
        cls_spec = SpanSpec.from_field("CLS")
        assert len(cls_spec.rating_config) == 3
        assert cls_spec.rating_config[0] == RatingThreshold(rating="good", value=0.1)
        assert cls_spec.rating_config[1] == RatingThreshold(rating="needs_improvement", value=0.25)
        assert cls_spec.rating_config[2] == RatingThreshold(rating="poor")

    @pytest.mark.parametrize("metric", ["LCP", "INP", "CLS", "FCP", "TTFB"])
    def test_web_vitals_short_alias_and_hover(self, metric):
        """Web Vitals 别名为简称，Span 与 View 层级共用 extra_config.hover。"""
        span_spec = SpanSpec.from_field(metric)
        view_spec = ViewSpec.from_field(f"web_vitals.{metric.lower()}")
        assert span_spec.field_alias == view_spec.field_alias == metric
        assert span_spec.extra_config["hover"] is view_spec.extra_config["hover"]
        assert str(span_spec.extra_config["hover"]["title"]).startswith(f"{metric}（")
        assert span_spec.extra_config["hover"]["source"]["url"] == f"https://web.dev/articles/{metric.lower()}"

    @pytest.mark.parametrize(
        "path",
        [
            "kind",
            "status.code",
            "virtual.browser",
            "attributes.user.id",
            "virtual.network",
            "resource.session.sample_rate",
            "attributes.session.phase",
            "attributes.network.effective_type",
            "attributes.view.name",
            "attributes.view.url_template",
            "attributes.view.previous_url_template",
            "attributes.view.referrer",
            "attributes.view.loading_type",
            "attributes.view.loading_time",
            "attributes.view.loading_time_source",
            "attributes.view.phase",
            "attributes.view.end_reason",
            "attributes.url.template",
            "attributes.resource.type",
            "attributes.resource.initiator_type",
            "attributes.resource.protocol",
            "attributes.resource.size",
            "attributes.resource.transfer_size",
            "attributes.resource.encoded_body_size",
            "attributes.resource.delivery_type",
            "attributes.resource.render_blocking_status",
            "attributes.timing.fetch_start",
            "attributes.timing.worker_router_evaluation_start",
            "attributes.timing.dom_interactive",
            "attributes.timing.incomplete",
            "attributes.action.target.width",
            "attributes.action.target.height",
            "attributes.action.position.x",
            "attributes.action.position.y",
            "attributes.action.end_reason",
            "attributes.action.frustration.type",
            "attributes.error.source",
            "attributes.csp.effective_directive",
            "attributes.csp.violated_directive",
            "attributes.csp.blocked_uri",
            "attributes.csp.disposition",
            "attributes.csp.status_code",
            "attributes.blank_screen.phase",
            "attributes.blank_screen.reason",
            "attributes.blank_screen.valid_sample_count",
            "attributes.long_task.entry_type",
            "attributes.long_task.first_ui_event_timestamp",
            "attributes.vital.cls.target_selector",
            "attributes.long_task.blocking_duration",
            "events.attributes.long_task.script.forced_style_and_layout_duration",
            "attributes.websocket.phase",
            "attributes.websocket.error.phase",
            "attributes.websocket.close.code",
            "attributes.websocket.close.was_clean",
        ],
    )
    def test_core_fields_carry_hover_with_multiline_enum_descriptions(self, path: str):
        spec = SpanSpec.from_field(path)
        hover = spec.extra_config.get("hover")
        assert hover is not None
        assert str(hover["title"])
        description = str(hover["description"])
        assert description
        if spec.option_values is not None:
            assert "\n" in description
        if "source" in hover:
            assert str(hover["source"]["label"])
            assert hover["source"]["url"].startswith("https://")

    @pytest.mark.parametrize(
        "path, detail",
        [
            ("attributes.network.status", "目标服务"),
            ("attributes.vital.inp.interaction_type", "pointerdown"),
        ],
    )
    def test_browser_fields_explain_reported_values(self, path: str, detail: str):
        hover = SpanSpec.from_field(path).extra_config["hover"]
        assert detail in str(hover["description"])

    @pytest.mark.parametrize("spec_cls", [SpanSpec, ViewSpec, SessionSpec])
    def test_hover_titles_match_field_aliases(self, spec_cls):
        for spec in spec_cls.fields():
            if hover := spec.extra_config.get("hover"):
                title = str(hover["title"])
                assert title.split("（", 1)[0] == spec.field_alias, spec.get_full_field_name()
                assert str(hover["description"])

    @pytest.mark.parametrize("path", ["view_count", "enter_url_template", "exit_url_template"])
    def test_session_page_fields_carry_hover(self, path: str):
        assert "hover" in SessionSpec.from_field(path).extra_config

    def test_lifecycle_and_count_fields_carry_hover(self):
        for spec_cls in (ViewSpec, SessionSpec):
            for field_name in (
                "is_active",
                "close_reason",
                "frustration_count",
                "trace_count",
                "error_count",
                "js_error_count",
                "request_count",
                "request_error_count",
            ):
                hover = spec_cls.from_field(field_name).extra_config.get("hover")
                assert hover is not None
                assert str(hover["title"])
                assert str(hover["description"])

    def test_view_spec_reuses_span_timing_metadata(self):
        """View 页面时序与 Span attributes.timing.* 共用别名、单位和说明。"""
        span_timing = {
            spec.get_full_field_name()
            for spec in SpanSpec.fields()
            if spec.get_full_field_name().startswith("attributes.timing.")
        }
        view_timing = {
            spec.get_full_field_name()
            for spec in ViewSpec.fields()
            if spec.get_full_field_name().startswith("attributes.timing.")
        }
        assert span_timing
        assert view_timing == span_timing
        assert not any(spec.get_full_field_name().startswith("attributes.timing.") for spec in SessionSpec.fields())
        for name in span_timing:
            span = SpanSpec.from_field(name)
            view = ViewSpec.from_field(name)
            assert view.field_alias == span.field_alias
            assert view.field_unit == span.field_unit
            assert view.field_display_type == span.field_display_type
            assert view.extra_config.get("hover") == span.extra_config.get("hover")

    @pytest.mark.parametrize(
        "path",
        [
            "start_time",
            "end_time",
            "elapsed_time",
            "app_name",
            "span_name",
            "attributes.span_type",
            "resource.telemetry.sdk.language",
            "resource.device.type",
            "virtual.viewport",
            "attributes.network.connection.type",
            "attributes.session.type",
            "attributes.action.type",
            "attributes.action.target.selector",
            "attributes.action.ids",
            "attributes.blank_screen.empty_sample_count",
            "attributes.vital.metric",
            "attributes.vital.value",
        ],
    )
    def test_self_explanatory_fields_omit_hover(self, path: str):
        assert "hover" not in SpanSpec.from_field(path).extra_config

    # ------------------------------------------------------------------
    # 未注册字段
    # ------------------------------------------------------------------

    def test_unknown_field_returns_bare_spec(self):
        """未注册字段返回仅含原始字段名的 FieldSpec，所有元数据为默认值。"""
        result = SpanSpec.from_field("xxx")
        assert result == FieldSpec("xxx")
        assert result.field_alias == ""
        assert result.field_unit is None
        assert result.field_display_type is None
        assert result.option_values is None
        assert result.rating_config == ()

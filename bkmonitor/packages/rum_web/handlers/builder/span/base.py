"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from rum_web.handlers.builder.base import BaseOverview, BaseSection, NamedKeyValueItem
from rum_web.handlers.builder.hover import get_vital_hover
from rum_web.handlers.builder.utils import build_rating_config, flatten_rum_data
from semconv.rum.constants import RumSpanType
from semconv.rum.field import FieldSpec


def named(*field_names: str) -> tuple[NamedKeyValueItem, ...]:
    return tuple(NamedKeyValueItem(field_name=name) for name in field_names)


def insert_after(
    items: tuple[NamedKeyValueItem, ...], field_name: str, *extra: NamedKeyValueItem
) -> tuple[NamedKeyValueItem, ...]:
    index = next(i for i, item in enumerate(items) if item.field_name == field_name) + 1
    return (*items[:index], *extra, *items[index:])


def _clean_text(value: Any) -> str | None:
    if value in (None, ""):
        return None
    return str(value)


@dataclass(frozen=True, slots=True)
class RatingConfigItem:
    metric: str | None = None
    key: str = "display.rating_config"

    def render(self, flatten_data: dict[str, Any]) -> dict[str, Any]:
        metric = self.metric or flatten_data.get("attributes.vital.metric", "")
        return {self.key: build_rating_config(metric)}


@dataclass(frozen=True, slots=True)
class VitalHoverItem:
    metric: str | None = None
    key: str = "hover"

    def render(self, flatten_data: dict[str, Any]) -> dict[str, Any]:
        metric = self.metric or flatten_data.get("attributes.vital.metric", "")
        hover = get_vital_hover(metric)
        return {self.key: hover} if hover is not None else {}


@dataclass(frozen=True, slots=True)
class SpanTypeItem(NamedKeyValueItem):
    field_name: str = "display.span_type"
    field_alias: str | Promise = _("类型")

    SPAN_TYPE_MAP = {
        RumSpanType.SESSION.value: "Session",
        RumSpanType.VIEW.value: "View",
        RumSpanType.RESOURCE.value: "Resource",
        RumSpanType.ERROR.value: "Error",
        RumSpanType.VITAL.value: "Web Vital",
        RumSpanType.LONG_TASK.value: "Long Task",
        RumSpanType.ACTION.value: "Action",
        RumSpanType.WEBSOCKET.value: "WebSocket",
        RumSpanType.CUSTOM.value: "Custom",
    }

    def render(self, flatten_data: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {"field_name": self.field_name, "field_alias": self.field_alias}
        span_type: str = flatten_data.get("attributes.span_type", "")
        span_type_display: str = self.SPAN_TYPE_MAP.get(span_type, span_type)
        if span_type == RumSpanType.RESOURCE.value:
            resource_type: str = flatten_data.get("attributes.resource.type", "")
            result["alias"] = result["value"] = (
                f"{span_type_display}({resource_type})" if resource_type else span_type_display
            )
        else:
            result["alias"] = result["value"] = span_type_display
        return result


@dataclass(frozen=True, slots=True)
class ServiceItem(NamedKeyValueItem):
    field_name: str = "display.service"
    field_alias: str | Promise = _("服务")

    def render(self, flatten_data: dict[str, Any]) -> dict[str, Any]:
        name: str | None = _clean_text(flatten_data.get("resource.service.name"))
        version: str | None = _clean_text(flatten_data.get("resource.service.version"))
        value: str | None = f"{name}@{version}" if name and version else (name or version)
        return {"field_name": self.field_name, "field_alias": self.field_alias, "value": value}


@dataclass(frozen=True, slots=True)
class TerminalItem(NamedKeyValueItem):
    field_name: str = "display.terminal"
    field_alias: str | Promise = _("终端")

    def render(self, flatten_data: dict[str, Any]) -> dict[str, Any]:
        ua_name: str | None = _clean_text(flatten_data.get("resource.user_agent.name"))
        ua_version: str | None = _clean_text(flatten_data.get("resource.user_agent.version"))
        os_name: str | None = _clean_text(flatten_data.get("resource.user_agent.os.name"))
        browser: str | None = f"{ua_name or '--'} {ua_version or '--'}" if (ua_name or ua_version) else None
        parts: list[str] = [part for part in (browser, os_name) if part]
        return {
            "field_name": self.field_name,
            "field_alias": self.field_alias,
            "value": " · ".join(parts) if parts else None,
        }


class SpanOverview(BaseOverview):
    BADGES: tuple[NamedKeyValueItem, ...] = ()
    ITEMS: tuple[NamedKeyValueItem, ...] = (
        SpanTypeItem(),
        *named("app_name"),
        ServiceItem(),
        *named("attributes.view.url_template"),
        TerminalItem(),
        *named(
            "start_time",
            "end_time",
            "attributes.user.id",
            "resource.deployment.environment.name",
        ),
    )


class SpanBuilder:
    """Span 详情 Builder 基类。

    子类通过声明 ``OVERVIEW`` 与 ``SECTIONS`` 组装区块，特殊类型可覆盖
    :meth:`_prepare_flatten_data` 或 :meth:`process` 自定义装配逻辑。
    公共头部 ``origin_data``、``span_id`` 与空 ``sections`` 在此统一处理。
    """

    RECORD_ID_FIELD: str = ""
    RELATED_SPAN_TYPES: tuple[str, ...] = ()
    ORIGIN_NESTED_PREFIXES: tuple[str, ...] = ("attributes", "resource")
    ORIGIN_EXTRA_PREFIXES: tuple[str, ...] = ()
    OVERVIEW: type[BaseOverview] = SpanOverview
    SECTIONS: tuple[type[BaseSection], ...] = ()

    @classmethod
    def _set_origin_field(cls, origin: dict[str, Any], name: str, value: Any) -> None:
        prefix, sep, rest = name.partition(".")
        if sep and prefix in cls.ORIGIN_NESTED_PREFIXES:
            origin.setdefault(prefix, {})[rest] = value
        else:
            origin[name] = value

    @classmethod
    def _build_origin_data(
        cls,
        span: dict[str, Any],
        flatten_data: Mapping[str, Any],
        origin_fields: Sequence[FieldSpec] | None = None,
        summary: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """未指定层级字段时原样返回 Span；指定时按层级字段（排除虚拟字段）组装嵌套结构。"""
        if origin_fields is None:
            return span
        summary_data: Mapping[str, Any] = summary or {}
        origin: dict[str, Any] = {}
        for field in origin_fields:
            if "virtual" in field.extra_config:
                continue
            name: str = field.get_full_field_name()
            value: Any = flatten_data.get(name)
            if value is None or value == "":
                fallback_value: Any = summary_data.get(name)
                if fallback_value is not None:
                    value = fallback_value
            cls._set_origin_field(origin, name, value)
        if cls.ORIGIN_EXTRA_PREFIXES:
            for name, value in flatten_data.items():
                if name.startswith(cls.ORIGIN_EXTRA_PREFIXES):
                    cls._set_origin_field(origin, name, value)
        return origin

    @classmethod
    def _render(
        cls,
        span: dict[str, Any],
        flatten_data: dict[str, Any],
        *,
        origin_fields: Sequence[FieldSpec] | None = None,
        summary: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "origin_data": cls._build_origin_data(span, flatten_data, origin_fields=origin_fields, summary=summary),
            "span_id": span.get("span_id", ""),
            "overview": cls.OVERVIEW(flatten_data).render(),
            "sections": [result for section in cls.SECTIONS if (result := section(flatten_data).render()) is not None],
        }

    @classmethod
    def process(
        cls,
        span: dict[str, Any],
        related_spans: Sequence[dict[str, Any]] = (),
        summary: Mapping[str, Any] | None = None,
        *,
        origin_fields: Sequence[FieldSpec] | None = None,
    ) -> dict[str, Any]:
        """保留主记录，在准备后的展示数据上按声明渲染概览与区块。"""
        return cls._render(
            span, cls._prepare_flatten_data(span, related_spans), origin_fields=origin_fields, summary=summary
        )

    @classmethod
    def _prepare_flatten_data(
        cls,
        span: dict[str, Any],
        related_spans: Sequence[dict[str, Any]] = (),
    ) -> dict[str, Any]:
        """默认返回主 Span 打平后的字典；子类可注入关联 Span 附加信息。"""
        return flatten_rum_data(span)

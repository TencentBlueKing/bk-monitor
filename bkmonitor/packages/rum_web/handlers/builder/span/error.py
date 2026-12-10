"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from dataclasses import dataclass
from typing import Any

from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from rum_web.handlers.builder.base import KeyInfoSection, KeyValueItem, KeyValueListSection, NamedKeyValueItem, group
from rum_web.handlers.builder.span.base import SpanBuilder, SpanOverview, named
from semconv.rum.constants import ErrorSource


def _primary_exception_type(flatten_data: dict[str, Any]) -> Any:
    value: Any = flatten_data.get("events.attributes.exception.type")
    return (value[0] if value else None) if isinstance(value, list) else value


@dataclass(frozen=True, slots=True)
class ExceptionTypeItem(KeyValueItem):
    key: str = "events.attributes.exception.type"

    def render(self, flatten_data: dict[str, Any]) -> dict[str, Any]:
        return {self.key: _primary_exception_type(flatten_data)}


@dataclass(frozen=True, slots=True)
class ExceptionTypeBadgeItem(NamedKeyValueItem):
    field_name: str = "events.attributes.exception.type"

    def render(self, flatten_data: dict[str, Any]) -> dict[str, Any]:
        return {"field_name": self.field_name, "value": _primary_exception_type(flatten_data)}


@dataclass(frozen=True, slots=True)
class ErrorLocationItem(NamedKeyValueItem):
    field_name: str = "display.error.location"
    field_alias: str | Promise = _("错误位置")

    def render(self, flatten_data: dict[str, Any]) -> dict[str, Any]:
        parts: list[str] = [
            str(raw)
            for key in ("attributes.code.filepath", "attributes.code.lineno", "attributes.code.column")
            if (raw := flatten_data.get(key)) not in (None, "")
        ]
        return {
            "field_name": self.field_name,
            "field_alias": self.field_alias,
            "value": ":".join(parts) if parts else None,
        }


class ErrorSpanOverview(SpanOverview):
    BADGES = (ExceptionTypeBadgeItem(),)


class ErrorKeyInfoListSection(KeyValueListSection):
    SOURCE_ITEMS: dict[str, tuple[NamedKeyValueItem, ...]] = {
        ErrorSource.RESOURCE.value: named("attributes.url.full"),
        ErrorSource.CSP.value: named(
            "attributes.csp.effective_directive",
            "attributes.csp.blocked_uri",
            "attributes.csp.disposition",
        ),
        ErrorSource.BLANK_SCREEN.value: named(
            "attributes.blank_screen.reason",
            "attributes.blank_screen.empty_sample_count",
            "attributes.blank_screen.valid_sample_count",
            "attributes.blank_screen.id",
        ),
    }
    DEFAULT_ITEMS: tuple[NamedKeyValueItem, ...] = (ErrorLocationItem(),)

    def get_items(self) -> tuple[NamedKeyValueItem, ...]:
        source: Any = self.flatten_data.get("attributes.error.source")
        return (*named("attributes.error.source"), *self.SOURCE_ITEMS.get(source, self.DEFAULT_ITEMS))


class ErrorKeyInfoSection(KeyInfoSection):
    DATA = (
        group("error_type", ExceptionTypeItem()),
        group("source", "attributes.code.filepath", "attributes.code.lineno", "attributes.code.column"),
    )


class ErrorSpanBuilder(SpanBuilder):
    OVERVIEW = ErrorSpanOverview
    SECTIONS = (ErrorKeyInfoListSection, ErrorKeyInfoSection)

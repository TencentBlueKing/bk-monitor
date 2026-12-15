"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from typing import Any

from rum_web.handlers.builder.base import KeyValueListSection, NamedKeyValueItem
from rum_web.handlers.builder.span.base import SpanBuilder, SpanOverview, named
from semconv.rum.constants import WebSocketPhase


class WebSocketSpanOverview(SpanOverview):
    BADGES = named("elapsed_time", "attributes.websocket.phase")


class WebSocketKeyInfoListSection(KeyValueListSection):
    BASE_ITEMS: tuple[NamedKeyValueItem, ...] = named(
        "attributes.url.full",
        "attributes.websocket.connection.id",
    )
    PHASE_ITEMS: dict[str, tuple[NamedKeyValueItem, ...]] = {
        WebSocketPhase.ERROR.value: named("attributes.websocket.error.phase"),
        WebSocketPhase.CLOSE.value: named(
            "attributes.websocket.close.code",
            "attributes.websocket.close.was_clean",
            "attributes.websocket.close.reason",
        ),
    }

    def get_items(self) -> tuple[NamedKeyValueItem, ...]:
        phase: Any = self.flatten_data.get("attributes.websocket.phase")
        return (*self.BASE_ITEMS, *self.PHASE_ITEMS.get(phase, ()))


class WebSocketSpanBuilder(SpanBuilder):
    OVERVIEW = WebSocketSpanOverview
    SECTIONS = (WebSocketKeyInfoListSection,)

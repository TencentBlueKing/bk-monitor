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

from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import ValidationError

from bkmonitor.data_source.utils.apm import TraceDatasourceTarget
from rum_web.constants import RumQueryMode
from rum_web.handlers.builder.span.session import SessionSpanBuilder
from rum_web.handlers.level.base import BaseRumLevelHandler
from rum_web.handlers.query.session import SessionQuery
from semconv.rum.session import SessionSpec


class SessionLevelHandler(BaseRumLevelHandler):
    query: SessionQuery

    DISPLAY_FIELDS = [
        "attributes.session.id",
        "duration",
        "virtual.browser",
        "attributes.user.id",
        "start_time",
        "view_count",
        "action_count",
        "error_count",
    ]
    RESIDENT_FIELDS = [
        "attributes.session.id",
        "attributes.user.id",
        "resource.user_agent.name",
        "resource.user_agent.os.name",
    ]

    MODE: str = RumQueryMode.SESSION.value
    SPEC = SessionSpec

    def __init__(self, data_sources: list[TraceDatasourceTarget]):
        super().__init__(data_sources)
        self.query = SessionQuery(data_sources)

    def record_detail(
        self,
        record_id: str,
        extra_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        span: dict[str, Any] = self.query.query_detail(record_id)
        if not span:
            raise ValidationError(_("{} = {} 记录不存在").format(self.query.RECORD_ID_FIELD, record_id))
        related_spans: list[dict[str, Any]] = self._query_related_spans(span, SessionSpanBuilder)
        return SessionSpanBuilder.process(span, related_spans, summary=self.query.query_summary(record_id))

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

from bkmonitor.data_source.format import flatten_dict_data
from bkmonitor.data_source.utils.apm import TraceDatasourceTarget
from rum_web.handlers.builder.lifecycle import view_time_range
from rum_web.handlers.builder.timeline import build as build_timeline
from rum_web.handlers.builder.timeline import summary as build_timeline_summary
from rum_web.handlers.level.base import BaseRumLevelHandler
from rum_web.handlers.query.base import equal_filter
from rum_web.handlers.query.span import SpanQuery
from semconv.rum.constants import SPAN_TYPE_COMMON_DISPLAY_FIELDS, RumSpanType


class SpanLevelHandler(BaseRumLevelHandler):
    """Span 层级处理器

    以 SpanQuery 作为主查询，实现 BaseRumLevelHandler 的全部接口能力。
    """

    query: SpanQuery

    DISPLAY_FIELDS = SPAN_TYPE_COMMON_DISPLAY_FIELDS

    #: 常驻筛选字段，前端置顶展示并默认带出的筛选维度
    RESIDENT_FIELDS = [
        "attributes.session.id",
        "links.trace_id",
        "span_name",
        "resource.deployment.environment.name",
        "resource.user_agent.name",
        "attributes.view.url_template",
        "status.code",
        "attributes.user.id",
        "elapsed_time",
    ]

    def __init__(self, data_sources: list[TraceDatasourceTarget]):
        super().__init__(data_sources)
        self.query = SpanQuery(data_sources)

    def view_config(
        self,
        start_time: int | None,
        end_time: int | None,
        extra_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        config = super().view_config(start_time, end_time, extra_config)
        config["span_type_resident_fields"] = {kind.value: list(kind.resident_fields) for kind in RumSpanType}
        config["span_type_display_fields"] = {kind.value: kind.display_fields for kind in RumSpanType}
        return config

    def timeline(self, session_id: str | None = None, view_id: str | None = None) -> dict[str, Any]:
        """查询会话或单个 View 的时间线，最多用 10000 条 Span 组装结果。"""
        record_id = session_id or view_id
        if not record_id:
            raise ValidationError(_("session_id 和 view_id 至少提供一个"))

        scope_field = "attributes.session.id" if session_id else "attributes.view.id"
        spans = self.query.query_timeline([equal_filter(scope_field, [record_id])], include_session=not view_id)
        if not spans:
            raise ValidationError(_("{} = {} 记录不存在").format(scope_field, record_id))
        timeline = build_timeline(spans)
        if view_id:
            timeline["start_time"], timeline["end_time"] = self._view_time_range(spans)
        timeline.update(build_timeline_summary(spans, timeline["start_time"], timeline["end_time"]))
        return timeline

    @staticmethod
    def _view_time_range(spans: list[dict[str, Any]]) -> tuple[int | float | None, int | float | None]:
        """开始取最早 View 快照的起点，结束取 end 快照的最晚终点。"""
        views = [
            view
            for span in spans
            if (view := flatten_dict_data(span)).get("attributes.span_type") == RumSpanType.VIEW.value
        ]
        return view_time_range(views)

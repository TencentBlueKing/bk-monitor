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

from django.db.models import Q

from bkmonitor.data_source.format import flatten_dict_data
from bkmonitor.data_source.utils import types
from bkmonitor.data_source.utils.base import sort_fields
from rum_web.handlers.builder.timeline import (
    EVENT_FIELDS,
    EVENT_TYPES,
    LIFECYCLE_FIELDS,
    LIFECYCLE_TYPES,
    MEMBER_FIELDS,
)
from rum_web.handlers.query.base import BaseRumQuery
from rum_web.handlers.query.session import SessionQuery
from rum_web.handlers.query.view import ViewQuery
from semconv.rum.constants import RumSpanType


class SpanQuery(BaseRumQuery):
    """原始 Span 查询。"""

    TRACE_ID_FIELDS = ("trace_id", "links.trace_id")

    def query_timeline(self, filters: list[types.Filter], *, include_session: bool) -> list[dict[str, Any]]:
        """按 Span 类型读取展示字段，合并后截取全局排序的前 10000 条。"""
        limit = self.QUERY_MAX_LIMIT
        order_by = ["start_time", "span_id"]
        lifecycle_types = [kind for kind in LIFECYCLE_TYPES if include_session or kind != RumSpanType.SESSION.value]
        # 普通成员包含未登记的 Span 类型，以及缺少类型但仍可挂在 View 下的 Span。
        member_filter = Q(**{"attributes.span_type__neq": [*LIFECYCLE_TYPES, *EVENT_TYPES]}) | Q(
            **{"attributes.span_type__nexists": [""]}
        )
        groups = (
            (Q(**{"attributes.span_type__eq": lifecycle_types}), LIFECYCLE_FIELDS),
            (Q(**{"attributes.span_type__eq": list(EVENT_TYPES)}), EVENT_FIELDS),
            (member_filter, MEMBER_FIELDS),
        )
        # 同一请求的各组共用保留期窗口和业务范围。
        qs = self.get_qs(None, None).limit(limit)
        base_queries = [query.order_by(*order_by) for query in self.get_queries(filters)]
        records: list[dict[str, Any]] = []
        for condition, fields in groups:
            queries = [query.filter(condition).values(*fields) for query in base_queries]
            records.extend(self._add_query(qs, queries))
        return sort_fields(records, order_by)[:limit]

    def query_detail(self, record_id: str) -> dict[str, Any]:
        span = super().query_detail(record_id)
        flat: dict[str, Any] = flatten_dict_data(span)
        query_class = {
            RumSpanType.VIEW.value: ViewQuery,
            RumSpanType.SESSION.value: SessionQuery,
        }.get(flat.get("attributes.span_type") or "")
        if query_class is not None:
            business_id = flat.get(query_class.RECORD_ID_FIELD)
            if isinstance(business_id, str) and business_id:
                return query_class(self.data_sources).query_detail(business_id)
        return span

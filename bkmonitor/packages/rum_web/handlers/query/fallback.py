"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from functools import partial
from typing import Any

from django.db.models import Q

from bkmonitor.data_source.format import flatten_dict_data
from bkmonitor.data_source.unify_query.builder import QueryConfigBuilder
from bkmonitor.data_source.utils import types
from bkmonitor.data_source.utils.apm import FilterOperator, TraceDatasourceTarget, TraceQueryGuard
from bkmonitor.data_source.utils.statistics import merge_records
from bkmonitor.utils.thread_backend import ThreadPool
from constants.otel_query import AggregatedMethod
from rum_web.constants import RumQueryMode
from rum_web.handlers.builder.utils import get_safe_number
from rum_web.handlers.query.base import BaseRumQuery, equal_filter
from semconv.constants import SpanStatusCode
from semconv.rum.constants import ErrorSource, FrustrationType, ResourceType, RumSpanType, SessionPhase, ViewPhase

Record = dict[str, Any]
Summaries = dict[str, Record]
SummaryTask = Callable[[], Summaries]
SummaryTasks = list[SummaryTask]


class BaseFallbackRumQuery(BaseRumQuery, ABC):
    """Session / View 的折叠查询与补查，任务直接返回按 ID 组织的回填值。"""

    DEFAULT_SORT = ["-start_time"]
    ANALYSIS_PHASE: str
    SNAPSHOT_SORT: tuple[str, ...] = ("-end_time",)
    SNAPSHOT_DISPLAY_FIELDS: tuple[str, ...] = ()
    SPAN_COUNT_FIELDS: dict[str, tuple[str, ...]] = {
        RumSpanType.ERROR.value: ("error_count",),
        RumSpanType.ACTION.value: ("action_count",),
        RumSpanType.LONG_TASK.value: ("long_task_count",),
    }
    JS_ERROR_SOURCES: tuple[str, ...] = (ErrorSource.WINDOW_ERROR.value, ErrorSource.UNHANDLED_REJECTION.value)

    def __init__(self, data_sources: list[TraceDatasourceTarget]):
        super().__init__([*data_sources])
        self.span_query = BaseRumQuery([*data_sources])
        self.use_precomputed = bool(data_sources) and all(
            target.get_level_table_ids(self.MODE) for target in data_sources
        )
        self.level_query = (
            BaseRumQuery(
                [
                    replace(target, table_id=table)
                    for target in data_sources
                    for table in target.get_level_table_ids(self.MODE)
                ]
            )
            if self.use_precomputed
            else None
        )
        if self.level_query is not None:
            self.level_query.DEFAULT_TIME_FIELD = "start_time"
            self.level_query.DEFAULT_SORT = self.DEFAULT_SORT
            self.level_query.RECORD_ID_FIELD = self.RECORD_ID_FIELD
            self.level_query.SPEC = self.SPEC
            self.level_query.MODE = self.MODE
            self.level_query.use_precomputed = True

    def get_queries(
        self, filters: list[types.Filter] | None = None, query_string: str = "", *, for_analysis: bool = True
    ) -> list[QueryConfigBuilder]:
        if self.level_query is not None:
            return self.level_query.get_queries(filters, query_string)
        filters = [*(filters or []), *self._identity_filters()]
        if for_analysis:
            filters.extend(
                [
                    equal_filter("attributes.span_type", [self.MODE]),
                    equal_filter(f"attributes.{self.MODE}.phase", [self.ANALYSIS_PHASE]),
                ]
            )
        return self.span_query.get_queries(filters, query_string)

    @property
    def raw_query(self) -> BaseRumQuery:
        return self.span_query

    def query_detail(self, record_id: str) -> Record:
        """优先查询对应生命周期记录，缺失时回退查询同业务 ID 最早一条 Span。"""
        span: Record = super().query_detail(record_id)
        if span:
            return span
        records: list[Record] = self.raw_query.query_list(
            start_time=None,
            end_time=None,
            offset=0,
            limit=1,
            filters=[equal_filter(self.RECORD_ID_FIELD, [record_id])],
            sort=["start_time"],
        )
        return records[0] if records else {}

    def query_summary(self, record_id: str) -> Record:
        """查询单条业务记录的汇总字段（预计算优先，回退复用列表聚合口径）。"""
        if self.level_query is not None:
            rows = self.level_query.query_list(None, None, 0, 1, [equal_filter(self.RECORD_ID_FIELD, [record_id])])
            return flatten_dict_data(rows[0]) if rows else {}
        ids: list[str] = [record_id]
        q: QueryConfigBuilder = self._get_q(self.span_query.DEFAULT_TIME_FIELD).filter(**{self.group_field: ids})
        return self._collect_summaries(ids, self._build_aggregation_tasks(ids, q)).get(record_id, {})

    def query_option_values(
        self,
        start_time: int,
        end_time: int,
        fields: list[str],
        limit: int,
        filters: list[types.Filter],
        query_string: str,
    ) -> dict[str, list[str]]:
        if self.level_query is not None:
            return self.level_query.query_option_values(start_time, end_time, fields, limit, filters, query_string)
        # 候选值与列表使用相同范围，避免仅在开始阶段缺失的字段无法筛选。
        return self.span_query.query_option_values(
            start_time, end_time, fields, limit, [*filters, *self._identity_filters()], query_string
        )

    def query_list(
        self,
        start_time: int | None,
        end_time: int | None,
        offset: int,
        limit: int,
        filters: list[types.Filter] | None = None,
        query_string: str = "",
        sort: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        sort = sort or self.DEFAULT_SORT
        if self.level_query is not None:
            return self.level_query.query_list(start_time, end_time, offset, limit, filters, query_string, sort)
        if any(field.removeprefix("-") in self.virtual_fields for field in sort):
            sort = [*sort, *self.DEFAULT_SORT, self.RECORD_ID_FIELD]
        records = self.span_query.query_group_list(
            start_time,
            end_time,
            self.group_field,
            offset,
            limit,
            [*(filters or []), *self._identity_filters()],
            query_string,
            sort,
        )

        if not records:
            return []
        ids: list[str] = list(dict.fromkeys(record_id for record_id, _ in self._group_records(records)))
        return self.fill_records(records, self.query_summaries(ids))

    @property
    def group_field(self) -> str:
        return self.RECORD_ID_FIELD

    def _identity_filters(self) -> list[types.Filter]:
        return [
            {"key": self.group_field, "value": [""], "operator": FilterOperator.NOT_EQUAL},
        ]

    def query_summaries(self, ids: list[str]) -> Summaries:
        """按当前页 ID 补查保留期数据，不继承列表筛选。"""
        if not ids:
            return {}
        q = self._get_q(self.span_query.DEFAULT_TIME_FIELD).filter(**{self.group_field: ids})
        tasks = self._build_summary_tasks(ids, q)
        self._add_summary_tasks(ids, q, tasks)
        return self._collect_summaries(ids, tasks)

    @abstractmethod
    def _add_summary_tasks(self, ids: list[str], q: QueryConfigBuilder, tasks: SummaryTasks) -> None:
        """追加层级专属补查任务。"""
        ...

    def _build_aggregation_tasks(self, ids: list[str], q: QueryConfigBuilder) -> SummaryTasks:
        return [
            self._build_metric_task(ids, q, "start_time", "start_time", AggregatedMethod.MIN.value),
            self._build_metric_task(ids, q, "end_time", "end_time", AggregatedMethod.MAX.value),
            self._build_metric_task(ids, q, "trace_count", "links.trace_id", AggregatedMethod.COUNT.value),
            self._build_span_count_task(ids, q),
            # 数组只用于筛选，对匹配的 Action 记录计数。
            self._build_metric_task(
                ids,
                q.filter(
                    **{
                        "attributes.span_type": [RumSpanType.ACTION.value],
                        "attributes.action.frustration.type": [kind.value for kind in FrustrationType],
                    }
                ),
                "frustration_count",
                "_index",
                AggregatedMethod.COUNT.value,
            ),
            self._build_js_error_count_task(ids, q),
        ]

    def _build_summary_tasks(self, ids: list[str], q: QueryConfigBuilder) -> SummaryTasks:
        return [
            *self._build_aggregation_tasks(ids, q),
            partial(self._query_snapshot, ids, q),
        ]

    def _build_span_count_task(self, ids: list[str], q: QueryConfigBuilder) -> SummaryTask:
        count_fields: dict[tuple[str, ...], tuple[str, ...]] = {
            (span_type, str(status.value)): fields
            for span_type, fields in self.SPAN_COUNT_FIELDS.items()
            for status in SpanStatusCode
        }
        count_fields.update(
            {
                (RumSpanType.RESOURCE.value, str(status.value)): ("request_count", "request_error_count")
                if status == SpanStatusCode.ERROR
                else ("request_count",)
                for status in SpanStatusCode
            }
        )
        return partial(
            self._query_counts,
            ids,
            q.filter(
                Q(**{"attributes.span_type": list(self.SPAN_COUNT_FIELDS)})
                | Q(
                    **{
                        "attributes.span_type": [RumSpanType.RESOURCE.value],
                        "attributes.resource.type": [ResourceType.XHR.value, ResourceType.FETCH.value],
                    }
                )
            ),
            ["attributes.span_type", "status.code"],
            count_fields,
        )

    def _build_js_error_count_task(self, ids: list[str], q: QueryConfigBuilder) -> SummaryTask:
        return self._build_metric_task(
            ids,
            q.filter(
                **{
                    "attributes.span_type": [RumSpanType.ERROR.value],
                    "attributes.error.source": list(self.JS_ERROR_SOURCES),
                }
            ),
            "js_error_count",
            "_index",
            AggregatedMethod.COUNT.value,
        )

    def _build_metric_task(
        self, ids: list[str], q: QueryConfigBuilder, target_field: str, field: str, method: str
    ) -> SummaryTask:
        def query() -> Summaries:
            records = self._query_metric_records(q, field, method, len(ids))
            result = self._project_records(records, ids, {target_field: "_result_"})
            if method == AggregatedMethod.COUNT.value:
                for record_id in ids:
                    result.setdefault(record_id, {target_field: 0})
            return result

        return query

    def _get_summary_queries(self, q: QueryConfigBuilder) -> list[QueryConfigBuilder]:
        """为补查模板绑定原始表，并保留各数据源的应用隔离条件。"""
        return [TraceQueryGuard.apply_q(q.table(target.table_id), [target]) for target in self.span_query.data_sources]

    def _query_metric_records(
        self,
        q: QueryConfigBuilder,
        field: str,
        method: str,
        limit: int,
        group_by: list[str] | None = None,
    ) -> list[Record]:
        # 补查只有一个窗口，直接查询分组聚合，让异常传到补查线程池，而不是被统计窗口吞掉。
        start_time, end_time = self._get_time_range()
        dimensions = group_by or [self.group_field]
        records = self._query_statistic_group(
            self._get_summary_queries(q), start_time // 1000, end_time // 1000, field, method, dimensions, None
        )
        rows = merge_records(dimensions, {"0": records}, partial(self._format_statistics_value, method))
        return [{**row["dimensions"], "_result_": row["0"]} for row in rows][:limit]

    def _query_snapshot(self, ids: list[str], q: QueryConfigBuilder) -> Summaries:
        q = q.filter(**{"attributes.span_type": [self.MODE]}).order_by(
            *self.process_sort_fields(list(self.SNAPSHOT_SORT))
        )
        records = self._query_group_list(self._get_summary_queries(q), None, None, self.group_field, limit=len(ids))
        return {record_id: {"snapshot": record} for record_id, record in self._group_records(records, ids)}

    def _query_counts(
        self,
        ids: list[str],
        q: QueryConfigBuilder,
        dimensions: list[str],
        count_fields: Mapping[tuple[str, ...], tuple[str, ...]],
    ) -> Summaries:
        """按维度值映射，将计数累计到对应字段。"""
        records = self._query_metric_records(
            q,
            "_index",
            AggregatedMethod.COUNT.value,
            len(ids) * len(count_fields),
            group_by=[self.group_field, *dimensions],
        )
        # 查询成功后，才将没有分桶的计数字段补零。
        defaults = dict.fromkeys((field for fields in count_fields.values() for field in fields), 0)
        result: Summaries = {record_id: defaults.copy() for record_id in ids}
        for record_id, record in self._group_records(records, ids):
            dimension_values: tuple[str, ...] = tuple(str(record[dimension]) for dimension in dimensions)
            for count_field in count_fields.get(dimension_values, ()):
                result[record_id][count_field] += record["_result_"] or 0
        return result

    def _group_records(self, records: list[Record], ids: list[str] | None = None) -> Iterator[tuple[str, Record]]:
        allowed_ids = set(ids) if ids is not None else None
        for record in records:
            flat: Record = flatten_dict_data(record)
            record_id = flat.get(self.group_field)
            if not isinstance(record_id, str) or not record_id:
                continue
            if allowed_ids is None or record_id in allowed_ids:
                yield record_id, flat

    def _project_records(self, records: list[Record], ids: list[str], fields: dict[str, str]) -> Summaries:
        return {
            record_id: {target: record.get(source) for target, source in fields.items()}
            for record_id, record in self._group_records(records, ids)
        }

    @staticmethod
    def _collect_summaries(ids: list[str], tasks: SummaryTasks) -> Summaries:
        summaries: Summaries = {record_id: {} for record_id in ids}
        with ThreadPool(processes=len(tasks)) as pool:
            # 单个补查任务失败只丢失对应指标，不拖垮整页列表（异常已由 map_ignore_exception 记录）。
            for result in pool.map_ignore_exception(lambda task: task(), tasks):
                for record_id, values in result.items():
                    summary = summaries.get(record_id)
                    if summary is not None:
                        summary.update(values)
        return summaries

    def fill_records(self, records: list[Record], summaries: Summaries) -> list[Record]:
        """按折叠分页顺序回填，缺失指标保留 None，成功查询无计数桶时为零。"""
        result: list[Record] = []
        for record in records:
            flat: Record = flatten_dict_data(record)
            record_id = flat.get(self.group_field)
            summary = summaries.get(record_id, {}) if isinstance(record_id, str) else {}
            snapshot_value = summary.get("snapshot")
            snapshot: Record = snapshot_value if isinstance(snapshot_value, dict) else {}
            row: Record = {
                field.field_name: flat.get(field.field_name, snapshot.get(field.field_name))
                if field.is_real
                else summary.get(field.field_name)
                for field in self.SPEC.fields()
            }
            row.update({field: snapshot[field] for field in self.SNAPSHOT_DISPLAY_FIELDS if field in snapshot})
            row.update(self._lifecycle_values(summary, snapshot))
            result.append(row)
        return result

    def _lifecycle_values(self, summary: Record, snapshot: Record) -> Record:
        start_time = get_safe_number(summary.get("start_time"), None)
        end_time = get_safe_number(summary.get("end_time"), None)
        phase_value = snapshot.get(f"attributes.{self.MODE}.phase")
        phase = phase_value if isinstance(phase_value, str) else None
        end_phase = SessionPhase.END.value if self.MODE == RumQueryMode.SESSION.value else ViewPhase.END.value
        # 没有预计算窗口时，不推测超时关闭。
        return {
            "duration": max(0, end_time - start_time) if start_time is not None and end_time is not None else None,
            "is_active": phase != end_phase if phase else None,
            "close_reason": "normal" if phase == end_phase else None,
            "close_time": snapshot.get("end_time") if phase == end_phase else None,
        }

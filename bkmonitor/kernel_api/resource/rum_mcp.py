"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from __future__ import annotations

from functools import partial
import time
from typing import Any

from django.conf import settings
from django.db.models import Case, IntegerField, Q, Value, When
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from bkmonitor.data_source.utils.apm import FilterOperator
from bkmonitor.data_source.utils.base import get_bar_interval_number
from bkmonitor.data_source.utils.query import BaseQuery
from bkmonitor.data_source.utils.statistics import merge_records, process_growth_rates, process_proportions
from bkmonitor.utils.common_utils import format_percent
from bkmonitor.utils.request import get_request_tenant_id
from bkmonitor.utils.thread_backend import InheritParentThread, run_threads
from bkmonitor.utils.time_tools import parse_time_compare_abbreviation, time_interval_align
from constants.otel_query import AggregatedMethod
from kernel_api.resource.mcp_response import MCPResource
from rum_web.constants import DataStatus, RumGroupName
from rum_web.handlers.builder.utils import flatten_rum_data
from rum_web.handlers.level.factory import RumLevelHandlerFactory
from rum_web.handlers.query.base import BaseRumQuery
from rum_web.models.application import Application
from rum_web.query import resources as rum_query_resources
from rum_web.query.resources import (
    RumFieldsTopKResource,
    RumRecordDetailResource,
    RumRecordsResource,
    RumStatisticsResource,
    RumTimelineResource,
    RumTimeSeriesResource,
    RumViewConfigResource,
)
from rum_web.query.serializers import (
    FilterSerializer,
    RumFieldsTopKRequestSerializer,
    RumRecordsRequestSerializer,
    RumStatisticsRequestSerializer,
    RumTimeSeriesRequestSerializer,
    RumViewConfigRequestSerializer,
)
from rum_web.virtual_fields import get_virtual_fields

MAX_APP_PAGE_SIZE = 100
MAX_RECORD_LIMIT = 100
DEFAULT_RECORD_LIMIT = 20
MAX_TOPK_FIELDS = 10
MAX_TOPK_LIMIT = 50
DEFAULT_TOPK_LIMIT = 10
DEFAULT_MAX_TIME_SPAN_SECONDS = 86400
MAX_VIRTUAL_TIME_BUCKETS = 120

SUPPORTED_FILTER_OPERATORS: tuple[str, ...] = (
    FilterOperator.EQUAL,
    FilterOperator.NOT_EQUAL,
    FilterOperator.LIKE,
    FilterOperator.NOT_LIKE,
    FilterOperator.GT,
    FilterOperator.GTE,
    FilterOperator.LT,
    FilterOperator.LTE,
    FilterOperator.BETWEEN,
    FilterOperator.EXISTS,
    FilterOperator.NOT_EXISTS,
)
EXISTENCE_FILTER_OPERATORS: frozenset[str] = frozenset({FilterOperator.EXISTS, FilterOperator.NOT_EXISTS})


class MCPFilterSerializer(FilterSerializer):
    """MCP 侧过滤条件校验：拦截非法操作符、缺边界的 between 及非存在性操作符的空值数组。"""

    operator = serializers.ChoiceField(label=_("操作符"), choices=SUPPORTED_FILTER_OPERATORS)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        attrs = super().validate(attrs)
        operator = attrs["operator"]
        value = attrs["value"]
        if operator == FilterOperator.BETWEEN:
            if len(value) != 2:
                raise serializers.ValidationError({"value": _("between 操作符必须提供包含 2 个边界值的数组")})
        elif operator not in EXISTENCE_FILTER_OPERATORS and not value:
            raise serializers.ValidationError({"value": _("操作符 {} 的过滤值数组不能为空").format(operator)})
        return attrs


def _validate_time_range(attrs: dict[str, Any], *, required: bool = True) -> dict[str, Any]:
    """校验查询时间范围合法性及最大跨度，避免宽时间窗导致响应超限。"""
    max_span = getattr(settings, "MCP_MAX_TIME_SPAN_SECONDS", DEFAULT_MAX_TIME_SPAN_SECONDS)
    start_time = attrs.get("start_time")
    end_time = attrs.get("end_time")

    if start_time is None and end_time is None:
        if required:
            raise serializers.ValidationError({"start_time": _("start_time 和 end_time 必填")})
        end_time = int(time.time())
        attrs.update(start_time=end_time - max_span, end_time=end_time)
        return attrs

    if start_time is None or end_time is None:
        raise serializers.ValidationError({"time_range": _("start_time 和 end_time 必须同时提供或同时省略")})

    if start_time <= 0:
        raise serializers.ValidationError({"start_time": _("开始时间必须大于 0")})
    if end_time <= start_time:
        raise serializers.ValidationError({"end_time": _("结束时间必须晚于开始时间")})

    if end_time - start_time > max_span:
        raise serializers.ValidationError(
            {
                "time_span": (
                    f"Query time span exceeds the limit ({max_span} seconds). "
                    "Please narrow the time range or split into smaller queries."
                )
            }
        )
    return attrs


def _validate_virtual_time_buckets(attrs: dict[str, Any]) -> None:
    """限制虚拟维度按 time 分桶的总桶数上限，避免小间隔导致逐桶查询爆炸。"""
    group_by = attrs.get("group_by") or []
    if BaseQuery.TIME_BUCKET_FIELD not in group_by:
        return
    handler_cls = RumLevelHandlerFactory.HANDLERS.get(attrs["mode"])
    if handler_cls is None:
        return
    virtual_fields = get_virtual_fields(handler_cls.SPEC.fields())
    if attrs["field"] not in virtual_fields and not any(dim in virtual_fields for dim in group_by):
        return
    start_time = attrs["start_time"]
    end_time = attrs["end_time"]
    interval = attrs.get("interval") or get_bar_interval_number(start_time, end_time)
    first_bucket = time_interval_align(start_time, interval)
    bucket_count = max(1, (end_time - first_bucket + interval - 1) // interval)
    shift_count = max(1, len(attrs.get("time_shifts") or []))
    total_buckets = bucket_count * shift_count
    if total_buckets > MAX_VIRTUAL_TIME_BUCKETS:
        raise serializers.ValidationError(
            {
                "interval": (
                    f"Virtual-dimension time bucketing produces {total_buckets} buckets "
                    f"({bucket_count} per shift x {shift_count} shift(s)), exceeding the limit of "
                    f"{MAX_VIRTUAL_TIME_BUCKETS}. Please increase interval or narrow the time range."
                )
            }
        )


def _create_handler(bk_biz_id: int, app_name: str, mode: str) -> tuple[Application, Any]:
    """复用 rum_web 的应用解析与层级处理器构造。"""
    application = rum_query_resources._get_application(bk_biz_id, app_name)
    handler = rum_query_resources.RumLevelHandlerFactory.create(
        mode, rum_query_resources._build_data_sources([application])
    )
    return application, handler


def _pin_query_time_range(query: Any, start_time: int, end_time: int) -> None:
    """将 MCP 请求的时间窗显式绑定到当前请求的查询实例及其子查询。

    1. 禁止精确 ID 检索把起止时间置空并扩大到全保留期；
    2. 让 session/view 补查任务（默认传入 None, None）沿用本次请求时间窗，避免混入窗外数据。
    """
    if not isinstance(query, BaseRumQuery):
        return

    targets: list[BaseRumQuery] = [query]
    for attr in ("span_query", "level_query"):
        sub_query = getattr(query, attr, None)
        if isinstance(sub_query, BaseRumQuery):
            targets.append(sub_query)

    for target in targets:
        target.is_id_query = lambda filters=None, query_string="": False
        original_get_time_range = target._get_time_range

        def _pinned_get_time_range(
            s: int | None = None,
            e: int | None = None,
            _orig=original_get_time_range,
            _start=start_time,
            _end=end_time,
        ) -> tuple[int, int]:
            return _orig(_start if s is None else s, _end if e is None else e)

        target._get_time_range = _pinned_get_time_range


def _resolve_retention_days(application: Application, query: Any) -> int:
    retention = getattr(query, "retention", None)
    if isinstance(retention, int) and not isinstance(retention, bool) and retention > 0:
        return retention
    app_retention = getattr(application, "retention_days", None)
    if isinstance(app_retention, int) and not isinstance(app_retention, bool) and app_retention > 0:
        return app_retention
    return BaseQuery.DEFAULT_RETENTION


def _validate_statistics_shift_coverage(
    start_time: int,
    end_time: int,
    time_shifts: list[str],
    retention_days: int,
    now: int,
) -> None:
    """校验多时间偏移对比窗口均完整落在应用数据保留期且不越过当前时间，防止产出假增长率。"""
    if len(time_shifts) <= 1:
        return

    effective_end = min(end_time, now)
    if effective_end <= start_time:
        raise serializers.ValidationError(
            {
                "time_range": (
                    "Query time range is in the future or empty after clamping to current time; "
                    "cannot compute reliable comparison growth rates."
                )
            }
        )

    earliest_start = now - retention_days * 86400
    for time_shift in time_shifts:
        offset = parse_time_compare_abbreviation(time_shift)
        win_start = start_time + offset
        win_end = effective_end + offset
        if win_start < earliest_start:
            raise serializers.ValidationError(
                {
                    "time_shifts": (
                        f"Comparison window for time_shift '{time_shift}' exceeds the application's "
                        f"data retention period ({retention_days} days); truncated or expired windows "
                        "would produce inaccurate growth rates. Please reduce time_shifts or adjust the time range."
                    )
                }
            )
        if win_end > now:
            raise serializers.ValidationError(
                {
                    "time_shifts": (
                        f"Comparison window for time_shift '{time_shift}' extends beyond the current time; "
                        "partial future windows would produce inaccurate growth rates. "
                        "Please adjust time_shifts or the time range."
                    )
                }
            )


def _execute_statistics_strict(
    handler: Any,
    application: Application,
    validated_request_data: dict[str, Any],
) -> dict[str, Any]:
    """MCP 专属统计执行：检查保留期覆盖并保留所有子窗口异常，避免假 ±100% 增长率。"""
    query = handler.query
    start_time: int = validated_request_data["start_time"]
    end_time: int = validated_request_data["end_time"]
    field: str = validated_request_data["field"]
    cal_type: str = validated_request_data["cal_type"]
    baseline: str = validated_request_data["baseline"]
    time_shifts: list[str] = validated_request_data["time_shifts"]
    group_by: list[str] = validated_request_data["group_by"] or []
    interval: int | None = validated_request_data.get("interval")
    filters = validated_request_data["filters"]
    query_string: str = validated_request_data["query_string"]

    retention_days = _resolve_retention_days(application, query)
    _validate_statistics_shift_coverage(start_time, end_time, time_shifts, retention_days, int(time.time()))

    queries = query.get_queries(filters, query_string)
    start_ms, end_ms = query._get_time_range(start_time, end_time)
    start_seconds, end_seconds = start_ms // 1000, end_ms // 1000
    if query.TIME_BUCKET_FIELD in group_by and interval is None:
        interval = get_bar_interval_number(start_seconds, end_seconds)

    alias_records_map: dict[str, list[dict[str, Any]]] = {}
    errors: dict[str, Exception] = {}

    def _collect(time_shift: str) -> None:
        try:
            offset = parse_time_compare_abbreviation(time_shift)
            shift_start = start_seconds + offset
            shift_end = end_seconds + offset
            if len(time_shifts) > 1:
                actual_start_ms, actual_end_ms = query._get_time_range(shift_start, shift_end)
                if actual_start_ms != shift_start * 1000 or actual_end_ms != shift_end * 1000:
                    raise serializers.ValidationError(
                        {
                            "time_shifts": (
                                f"Comparison window for time_shift '{time_shift}' was truncated by the application's "
                                f"data retention period ({retention_days} days) or current time."
                            )
                        }
                    )
            records = query._query_statistic_group(
                queries,
                shift_start,
                shift_end,
                field,
                cal_type,
                group_by=group_by,
                interval=interval,
            )
            bucket_delta_ms = (
                (time_interval_align(shift_start, interval) - time_interval_align(start_seconds, interval)) * 1000
                if interval
                else 0
            )
            for record in records:
                if "_time_" in record:
                    record["_time_"] -= bucket_delta_ms
            alias_records_map[time_shift] = records
        except Exception as exc:
            errors[time_shift] = exc

    if len(time_shifts) == 1:
        _collect(time_shifts[0])
    else:
        run_threads([InheritParentThread(target=_collect, args=(ts,)) for ts in time_shifts])

    for time_shift in time_shifts:
        if time_shift in errors:
            raise errors[time_shift]

    ordered_records_map = {time_shift: alias_records_map[time_shift] for time_shift in time_shifts}
    merged_records: list[dict[str, Any]] = merge_records(
        group_by, ordered_records_map, partial(query._format_statistics_value, cal_type)
    )
    process_growth_rates(baseline, time_shifts, merged_records)
    if cal_type == AggregatedMethod.COUNT.value:
        process_proportions(time_shifts, merged_records)

    return {"total": len(merged_records), "data": merged_records}


def _query_field_topk_strict(
    handler: Any,
    start_time: int,
    end_time: int,
    field: str,
    limit: int,
    filters: list[dict[str, Any]],
    query_string: str,
) -> dict[str, Any]:
    """单字段 Top-K 严格查询：任一子查询失败即抛出异常，不吞错也不返回假 0% 占比。"""
    query = handler.query
    if field in query.virtual_fields:
        values = query.query_virtual_counts(start_time, end_time, field, filters, query_string)
        values.pop(None, None)
        results: dict[str, Any] = {
            "total": sum(values.values()),
            "distinct": len(values),
            "topk": [
                {field: value, "_result_": count}
                for value, count in sorted(values.items(), key=lambda item: (-item[1], item[0]))[:limit]
            ],
        }
    else:
        results = {}
        errors: dict[str, Exception] = {}

        def _run(key: str, fn) -> None:
            try:
                results[key] = fn()
            except Exception as exc:
                errors[key] = exc

        tasks = (
            (
                "total",
                lambda: query.query_field_aggregated_value(start_time, end_time, field, "count", filters, query_string),
            ),
            (
                "distinct",
                lambda: query.query_field_aggregated_value(
                    start_time, end_time, field, "distinct", filters, query_string
                ),
            ),
            ("topk", lambda: query.query_field_topk(start_time, end_time, field, limit, filters, query_string)),
        )
        run_threads([InheritParentThread(target=_run, args=(key, fn)) for key, fn in tasks])
        for key, _fn in tasks:
            if key in errors:
                raise errors[key]

    total_count = int(results["total"] or 0)
    distinct_count = int(results["distinct"] or 0)
    topk_buckets: list[dict[str, Any]] = results["topk"] or []

    topk_list: list[dict[str, Any]] = []
    for bucket in topk_buckets:
        count = bucket.get("_result_", 0)
        proportions = format_percent(
            100 * count / total_count if total_count > 0 else 0,
            precision=3,
            sig_fig_cnt=3,
            readable_precision=3,
        )
        topk_list.append(
            {
                "value": handler._value_transform(field, bucket.get(field)),
                "count": count,
                "proportions": proportions,
            }
        )

    return {"field": field, "distinct_count": distinct_count, "list": topk_list}


class ListRumApplicationsResource(MCPResource):
    """分页查询业务下的 RUM 应用列表，支持关键词与状态筛选。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label=_("业务 ID"))
        keyword = serializers.CharField(label=_("查询关键词"), required=False, default="", allow_blank=True)
        is_enabled = serializers.BooleanField(label=_("是否启用"), required=False)
        data_status = serializers.ChoiceField(
            label=_("数据状态"),
            choices=(
                (DataStatus.NORMAL, DataStatus.NORMAL),
                (DataStatus.NO_DATA, DataStatus.NO_DATA),
                (DataStatus.DISABLED, DataStatus.DISABLED),
            ),
            required=False,
        )
        page = serializers.IntegerField(label=_("页码"), default=1, min_value=1)
        page_size = serializers.IntegerField(label=_("每页数量"), default=20, min_value=1, max_value=MAX_APP_PAGE_SIZE)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        scope = {"bk_biz_id": validated_request_data["bk_biz_id"]}
        if settings.ENABLE_MULTI_TENANT_MODE:
            scope["bk_tenant_id"] = get_request_tenant_id()
        queryset = Application.objects.filter(**scope)

        keyword = (validated_request_data.get("keyword") or "").strip()
        if keyword:
            queryset = queryset.filter(
                Q(app_name__icontains=keyword) | Q(app_alias__icontains=keyword) | Q(description__icontains=keyword)
            )
        if "is_enabled" in validated_request_data:
            queryset = queryset.filter(is_enabled=validated_request_data["is_enabled"])
        if "data_status" in validated_request_data:
            queryset = queryset.filter(data_status=validated_request_data["data_status"])

        queryset = queryset.annotate(
            _status_order=Case(
                When(data_status=DataStatus.NORMAL, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        ).order_by("_status_order", "app_name")

        total = queryset.count()
        page = validated_request_data["page"]
        page_size = validated_request_data["page_size"]
        offset = (page - 1) * page_size

        page_rows = queryset.values(
            "application_id",
            "bk_biz_id",
            "app_name",
            "app_alias",
            "description",
            "client_type",
            "is_enabled",
            "data_status",
            "span_result_table_id",
            "metric_result_table_id",
            "create_time",
            "update_time",
            "create_user",
            "update_user",
        )[offset : offset + page_size]

        applications = []
        for row in page_rows:
            item = dict(row)
            span_rt = item.pop("span_result_table_id", "")
            metric_rt = item.pop("metric_result_table_id", "")
            item["is_create_finished"] = bool(span_rt and metric_rt)
            applications.append(item)

        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "applications": applications,
        }


class GetRumFilterFieldsResource(MCPResource, RumViewConfigResource):
    """获取指定 RUM 应用在对应查询层级下的可过滤字段与视图配置。"""

    class RequestSerializer(RumViewConfigRequestSerializer):
        def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
            return _validate_time_range(super().validate(attrs), required=False)


class SearchRumRecordsResource(MCPResource, RumRecordsResource):
    """分页检索 RUM 记录（支持 span / view / session 三层级）。"""

    class RequestSerializer(RumRecordsRequestSerializer):
        filters = serializers.ListField(label=_("过滤条件"), child=MCPFilterSerializer(), default=list)
        limit = serializers.IntegerField(
            label=_("每页数量"), default=DEFAULT_RECORD_LIMIT, min_value=1, max_value=MAX_RECORD_LIMIT
        )

        def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
            return _validate_time_range(super().validate(attrs), required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        _application, handler = _create_handler(
            validated_request_data["bk_biz_id"],
            validated_request_data["app_name"],
            validated_request_data["mode"],
        )
        _pin_query_time_range(
            handler.query,
            validated_request_data["start_time"],
            validated_request_data["end_time"],
        )
        result = {
            "list": [
                flatten_rum_data(_data)
                for _data in handler.list_records(
                    start_time=validated_request_data["start_time"],
                    end_time=validated_request_data["end_time"],
                    offset=validated_request_data["offset"],
                    limit=validated_request_data["limit"],
                    filters=validated_request_data["filters"],
                    query_string=validated_request_data["query_string"],
                    sort=validated_request_data["sort"],
                )
            ]
        }
        virtual_fields = handler.query.virtual_fields
        for record in result["list"]:
            record.update({name: virtual.format(record) for name, virtual in virtual_fields.items()})
        return result


class GetRumRecordDetailResource(MCPResource, RumRecordDetailResource):
    """查询单条 RUM 记录详情。"""


class GetRumTimelineResource(MCPResource, RumTimelineResource):
    """按 session_id 或 view_id 查询 RUM 会话/视图时间线。"""


class GetRumTimeSeriesResource(MCPResource, RumTimeSeriesResource):
    """查询 RUM 记录数量的时间趋势。"""

    class RequestSerializer(RumTimeSeriesRequestSerializer):
        filters = serializers.ListField(label=_("过滤条件"), child=MCPFilterSerializer(), default=list)

        def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
            return _validate_time_range(super().validate(attrs), required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        _application, handler = _create_handler(
            validated_request_data["bk_biz_id"],
            validated_request_data["app_name"],
            validated_request_data["mode"],
        )
        _pin_query_time_range(
            handler.query,
            validated_request_data["start_time"],
            validated_request_data["end_time"],
        )
        return handler.time_series(
            start_time=validated_request_data["start_time"],
            end_time=validated_request_data["end_time"],
            interval=validated_request_data["interval"],
            group_by=validated_request_data["group_by"],
            filters=validated_request_data["filters"],
            query_string=validated_request_data["query_string"],
        )


class GetRumStatisticsResource(MCPResource, RumStatisticsResource):
    """执行 RUM 聚合统计与多时间偏移对比查询。"""

    class RequestSerializer(RumStatisticsRequestSerializer):
        filters = serializers.ListField(label=_("过滤条件"), child=MCPFilterSerializer(), default=list)
        group_name = serializers.ChoiceField(
            label=_("计算组"), choices=RumGroupName.choices(), default=RumGroupName.ORIGIN.value
        )

        def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
            attrs = _validate_time_range(super().validate(attrs), required=False)
            _validate_virtual_time_buckets(attrs)
            return attrs

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        application, handler = _create_handler(
            validated_request_data["bk_biz_id"],
            validated_request_data["app_name"],
            validated_request_data["mode"],
        )
        return _execute_statistics_strict(handler, application, validated_request_data)


class GetRumFieldsTopKResource(MCPResource, RumFieldsTopKResource):
    """查询 RUM 维度字段 Top-K 分布（定位高频报错页面、接口、终端等）。"""

    class RequestSerializer(RumFieldsTopKRequestSerializer):
        filters = serializers.ListField(label=_("过滤条件"), child=MCPFilterSerializer(), default=list)
        fields = serializers.ListField(
            label=_("查询字段列表"),
            child=serializers.CharField(),
            min_length=1,
            max_length=MAX_TOPK_FIELDS,
        )
        limit = serializers.IntegerField(
            label=_("数量限制"), default=DEFAULT_TOPK_LIMIT, min_value=1, max_value=MAX_TOPK_LIMIT
        )

        def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
            return _validate_time_range(super().validate(attrs), required=True)

    def perform_request(self, validated_request_data: dict[str, Any]) -> list[dict[str, Any]]:
        _application, handler = _create_handler(
            validated_request_data["bk_biz_id"],
            validated_request_data["app_name"],
            validated_request_data["mode"],
        )
        start_time = validated_request_data["start_time"]
        end_time = validated_request_data["end_time"]
        limit = validated_request_data["limit"]
        filters = validated_request_data["filters"]
        query_string = validated_request_data["query_string"]
        fields = validated_request_data["fields"]

        if len(fields) == 1:
            return [_query_field_topk_strict(handler, start_time, end_time, fields[0], limit, filters, query_string)]

        field_results: dict[int, dict[str, Any]] = {}
        field_errors: dict[int, Exception] = {}

        def _run_field(idx: int, field_name: str) -> None:
            try:
                field_results[idx] = _query_field_topk_strict(
                    handler, start_time, end_time, field_name, limit, filters, query_string
                )
            except Exception as exc:
                field_errors[idx] = exc

        run_threads(
            [InheritParentThread(target=_run_field, args=(idx, field_name)) for idx, field_name in enumerate(fields)]
        )
        for idx in range(len(fields)):
            if idx in field_errors:
                raise field_errors[idx]
        return [field_results[idx] for idx in range(len(fields))]

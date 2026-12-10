"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import bisect
import copy
import re
from collections.abc import Mapping
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any
from uuid import UUID

from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import ValidationError

from apm.utils.ui_optimizations import HistogramNiceNumberGenerator
from bkmonitor.data_source.format import flatten_dict_data
from bkmonitor.data_source.utils import types
from bkmonitor.data_source.utils.apm import FilterOperator, TraceDatasourceTarget
from bkmonitor.utils.common_utils import format_percent
from bkmonitor.utils.elasticsearch.handler import QueryStringGenerator
from bkmonitor.utils.thread_backend import ThreadPool
from constants.apm import OperatorGroupRelation
from constants.otel_query import EnabledStatisticsDimension, FieldTypeEnum, OperatorEnum, StatisticsProperty
from core.drf_resource import resource
from rum_web.constants import RUM_SEARCH_PAGE_GROUPS, RumQueryMode
from rum_web.handlers.builder.span import BUILDERS, build as build_span_detail
from rum_web.handlers.builder.span.base import SpanBuilder
from rum_web.handlers.builder.span.session import SessionSpanBuilder
from rum_web.handlers.query.base import BaseRumQuery, equal_filter
from rum_web.handlers.query.fallback import BaseFallbackRumQuery
from rum_web.handlers.query.session import SessionQuery
from semconv.constants import FieldDisplayType, FieldUnit
from semconv.rum.constants import RumSpanType
from semconv.rum.trace import SpanSpec


class BaseRumLevelHandler:
    """RUM 各层级共用的字段分析、统计和列表响应协议。"""

    query: BaseRumQuery
    DISPLAY_FIELDS: list[str] = []
    RESIDENT_FIELDS: list[str] = []

    SPEC = SpanSpec
    MODE: str = RumQueryMode.SPAN.value

    SPAN_ID_PATTERN = re.compile(r"[0-9a-f]{16}")
    # SDK 的随机值为 0 时，回退 ID 的十六进制尾串为空。
    PREFIXED_ID_PATTERN = re.compile(r"(view|session)-[0-9]+-[0-9a-f]*")

    _BUCKET_SIZES_BY_UNIT: dict[str | None, tuple[int, ...]] = {
        FieldUnit.BYTES.value: tuple(
            step * multiplier
            for multiplier in (1, 1024, 1024**2, 1024**3, 1024**4, 1024**5, 1024**6)
            for step in (1, 2, 4, 5, 10, 20, 25, 40, 50, 100, 200, 250, 400, 512)
        ),
    }

    VIEW_CONFIG_IGNORE_KEYS = ["is_case_sensitive", "is_analyzed", "wildcard_case_insensitive", "tokenize_on_chars"]
    BASE_STATISTICS_PROPERTIES: set[str] = {
        StatisticsProperty.TOTAL_COUNT.value,
        StatisticsProperty.FIELD_COUNT.value,
        StatisticsProperty.DISTINCT_COUNT.value,
    }
    #: 数值型统计属性（用于归类到 value_analysis）
    NUMERIC_STATISTICS_PROPERTIES: set[str] = {
        StatisticsProperty.MAX.value,
        StatisticsProperty.MIN.value,
        StatisticsProperty.MEDIAN.value,
        StatisticsProperty.AVG.value,
    }
    BOOLEAN_VALUE_TRANSFORM_MAP = {
        "1": True,
        "0": False,
        1: True,
        0: False,
        "true": True,
        "false": False,
        "True": True,
        "False": False,
    }

    def __init__(self, data_sources: list[TraceDatasourceTarget]):
        self.data_sources = data_sources

    @classmethod
    def enhance_query_string(cls, query_string: str) -> str:
        """将裸 ID 转为当前层级的字段等值查询。"""
        raw = query_string.strip()
        if match := cls.PREFIXED_ID_PATTERN.fullmatch(raw):
            candidates = (f"attributes.{match.group(1)}.id",)
        elif len(raw) == 36:
            try:
                uuid = UUID(raw)
            except ValueError:
                return query_string
            if uuid.version != 4 or str(uuid) != raw:
                return query_string
            candidates = ("attributes.view.id", "attributes.session.id")
        elif cls.SPAN_ID_PATTERN.fullmatch(raw):
            candidates = ("span_id",)
        else:
            return query_string

        available_fields = {field.get_full_field_name() for field in cls.SPEC.fields()}
        terms = [f'{field}:"{raw}"' for field in candidates if field in available_fields]
        if len(terms) > 1:
            return "(" + " OR ".join(terms) + ")"
        return terms[0] if terms else query_string

    def list_records(
        self,
        start_time: int,
        end_time: int,
        offset: int = 0,
        limit: int = 10,
        filters: list[types.Filter] | None = None,
        query_string: str = "",
        sort: list[str] | None = None,
        extra_config: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        query_string = self.enhance_query_string(query_string)
        return self.query.query_list(start_time, end_time, offset, limit, filters, query_string, sort)

    def total(
        self,
        start_time: int,
        end_time: int,
        filters: list[types.Filter] | None = None,
        query_string: str = "",
    ) -> dict[str, int]:
        query_string = self.enhance_query_string(query_string)
        return {"total": self.query.query_total(start_time, end_time, filters, query_string)}

    def time_series(
        self,
        start_time: int,
        end_time: int,
        interval: int | str,
        group_by: list[str],
        filters: list[types.Filter] | None = None,
        query_string: str = "",
    ) -> dict[str, Any]:
        query_string = self.enhance_query_string(query_string)
        config: dict[str, Any] = self.query.query_time_series_config(
            start_time, end_time, interval, group_by, filters, query_string
        )
        # 返回实际生效的间隔（auto 已按有效窗口换算）。
        return {**self._query_graph(config), "query_config": {"interval": config["query_configs"][0]["interval"]}}

    @staticmethod
    def _query_graph(config: dict[str, Any]) -> dict[str, Any]:
        return resource.grafana.graph_unify_query(
            {
                **config,
                "time_alignment": False,
                "query_method": "query_reference",
                "null_as_zero": True,
                "start_time": config["start_time"] // 1000,
                "end_time": config["end_time"] // 1000,
            }
        )

    @classmethod
    def _value_transform(cls, field: str, value: Any) -> Any:
        span_spec = cls.SPEC.from_field(field)
        if span_spec.field_type == FieldTypeEnum.BOOLEAN.value:
            return cls.BOOLEAN_VALUE_TRANSFORM_MAP.get(value, bool(value))
        return value

    def get_fields_option_values(
        self,
        start_time: int,
        end_time: int,
        fields: list[str],
        limit: int = 10,
        filters: list[types.Filter] | None = None,
        query_string: str = "",
        extra_config: dict[str, Any] | None = None,
    ) -> dict[str, list[Any]]:
        result: dict[str, list[Any]] = self.query.query_option_values(
            start_time, end_time, fields, limit, filters or [], query_string
        )
        for field, values in result.items():
            result[field] = [self._value_transform(field, value) for value in values]
        return result

    def field_topk(
        self,
        start_time: int,
        end_time: int,
        field: str,
        limit: int = 5,
        filters: list[types.Filter] | None = None,
        query_string: str = "",
        extra_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """查询字段 Top-K 值。

        并发计算 total_count（用于比例）、distinct_count（去重数）与 Top-K 桶列表，
        按协议组装 {"field", "distinct_count", "list": [{"value", "count", "proportions"}]}。
        """
        filters = filters or []

        results: dict[str, Any] = {}

        def _query_total():
            results["total"] = self.query.query_field_aggregated_value(
                start_time, end_time, field, "count", filters, query_string
            )

        def _query_distinct():
            results["distinct"] = self.query.query_field_aggregated_value(
                start_time, end_time, field, "distinct", filters, query_string
            )

        def _query_topk():
            results["topk"] = self.query.query_field_topk(start_time, end_time, field, limit, filters, query_string)

        if field in self.query.virtual_fields:
            values = self.query.query_virtual_counts(start_time, end_time, field, filters, query_string)
            values.pop(None, None)
            results = {
                "total": sum(values.values()),
                "distinct": len(values),
                "topk": [
                    {field: value, "_result_": count}
                    for value, count in sorted(values.items(), key=lambda item: (-item[1], item[0]))[:limit]
                ],
            }
        else:
            ThreadPool().map_ignore_exception(lambda fn: fn(), [_query_total, _query_distinct, _query_topk])

        total_count: int = int(results.get("total") or 0)
        distinct_count: int = int(results.get("distinct") or 0)
        topk_buckets: list[dict[str, Any]] = results.get("topk") or []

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
                {"value": self._value_transform(field, bucket.get(field)), "count": count, "proportions": proportions}
            )

        return {"field": field, "distinct_count": distinct_count, "list": topk_list}

    @classmethod
    def _uses_range_buckets(cls, field: dict[str, Any]) -> bool:
        """耗时和字节大小的数值字段始终按区间展示。"""
        if not EnabledStatisticsDimension.from_value(field["field_type"]).is_numeric():
            return False
        spec = cls.SPEC.from_field(field["field_name"])
        return spec.field_unit == FieldUnit.BYTES.value or (
            spec.field_display_type == FieldDisplayType.DURATION.value
            and spec.field_unit in {FieldUnit.US.value, FieldUnit.MS.value}
        )

    def field_statistics_info(
        self,
        start_time: int,
        end_time: int,
        field: dict[str, Any],
        filters: list[types.Filter] | None = None,
        query_string: str = "",
        extra_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """查询字段统计信息。

        - keyword 类型：返回 total_count、field_count、distinct_count、field_percent
        - 数值类型：额外补充 value_analysis: {max, min, avg, median}
        - 区间字段：仅查询分桶所需的 min/max 和展示用的 avg，桶计数由 graph 查询
        - 支持通过 extra_config["exclude_property"] 排除部分统计属性
        """
        filters = filters or []
        extra_config = extra_config or {}
        exclude_property = set(extra_config.get("exclude_property") or [])

        statistics_properties: set[str] = (
            self.BASE_STATISTICS_PROPERTIES | self.NUMERIC_STATISTICS_PROPERTIES
            if EnabledStatisticsDimension.from_value(field["field_type"]).is_numeric()
            else self.BASE_STATISTICS_PROPERTIES
        )
        if self._uses_range_buckets(field):
            exclude_property.update(
                statistics_properties
                - {StatisticsProperty.MIN.value, StatisticsProperty.MAX.value, StatisticsProperty.AVG.value}
            )
        target_properties = statistics_properties - exclude_property

        statistics_info: dict[str, Any] = {}
        if field["field_name"] in self.query.virtual_fields:
            counts = self.query.query_virtual_counts(start_time, end_time, field["field_name"], filters, query_string)
            total_count = sum(counts.values())
            counts.pop(None, None)
            virtual_statistics = {
                StatisticsProperty.TOTAL_COUNT.value: total_count,
                StatisticsProperty.FIELD_COUNT.value: sum(counts.values()),
                StatisticsProperty.DISTINCT_COUNT.value: len(counts),
            }
            return self._process_statistics_info(
                {key: value for key, value in virtual_statistics.items() if key in target_properties}
            )
        ThreadPool().map_ignore_exception(
            lambda property_name: self._query_statistics_info(
                start_time, end_time, field, filters, query_string, property_name, statistics_info
            ),
            list(target_properties),
        )
        return self._process_statistics_info(statistics_info)

    def _query_statistics_info(
        self,
        start_time: int,
        end_time: int,
        field: dict[str, Any],
        filters: list[types.Filter],
        query_string: str,
        property_name: str,
        statistics_info: dict[str, Any],
    ) -> None:
        method_mapping = StatisticsProperty.method_mapping()
        if property_name not in method_mapping:
            raise ValueError(_("未知的字段统计属性: {}").format(property_name))

        field_name: str = field["field_name"]
        query_filters: list[types.Filter] = copy.deepcopy(filters)
        # 字段计数：排除空值。数值类型使用 exists 判断，其他类型排除空字符串。
        if property_name == StatisticsProperty.FIELD_COUNT.value:
            use_exists = (
                EnabledStatisticsDimension.from_value(field["field_type"]).is_numeric()
                or field["field_type"] == EnabledStatisticsDimension.BOOLEAN.value
            )
            exclude_empty_operator = FilterOperator.EXISTS if use_exists else FilterOperator.NOT_EQUAL
            query_filters.append({"key": field_name, "value": [""], "operator": exclude_empty_operator})

        # TOTAL_COUNT 使用 _index 计数，确保分母包含所有 Span（含缺失该字段的记录）
        query_field = "_index" if property_name == StatisticsProperty.TOTAL_COUNT.value else field_name
        statistics_info[property_name] = self.query.query_field_aggregated_value(
            start_time,
            end_time,
            query_field,
            method_mapping[property_name],
            query_filters,
            query_string,
        )

    @classmethod
    def _process_statistics_info(cls, statistics_info: dict[str, Any]) -> dict[str, Any]:
        processed: dict[str, Any] = {}
        for statistics_property, value in statistics_info.items():
            # graph 使用原始极值确定分桶边界，不能在 info 中提前舍入。
            if statistics_property not in (StatisticsProperty.MIN.value, StatisticsProperty.MAX.value):
                value = format_percent(value, 3, 3, 3)
            if statistics_property in cls.NUMERIC_STATISTICS_PROPERTIES:
                processed.setdefault("value_analysis", {})[statistics_property] = value
                continue
            processed[statistics_property] = value

        # 计算字段占比
        if (
            StatisticsProperty.FIELD_COUNT.value in statistics_info
            and StatisticsProperty.TOTAL_COUNT.value in statistics_info
        ):
            field_percent = 0
            total_count = statistics_info[StatisticsProperty.TOTAL_COUNT.value]
            if total_count > 0:
                field_percent = statistics_info[StatisticsProperty.FIELD_COUNT.value] / total_count * 100
            processed["field_percent"] = format_percent(field_percent, 3, 3, 3)
        return processed

    def field_statistics_graph(
        self,
        start_time: int,
        end_time: int,
        field: dict[str, Any],
        filters: list[types.Filter] | None = None,
        query_string: str = "",
        extra_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """查询字段统计图表。

        - keyword 类型：按取值分组构建时序图（走 grafana.graph_unify_query）
        - 数值类型：根据 min/max/distinct_count/interval_num 划分区间，并发统计各区间计数
        """
        filters = filters or []
        field_name: str = field["field_name"]
        values: list[Any] = field.get("values") or []

        if field_name in self.query.virtual_fields:
            if not values:
                values = [
                    bucket[field_name]
                    for bucket in self.query.query_field_topk(
                        start_time, end_time, field_name, 5, filters, query_string
                    )
                ]
            result: dict[str, Any] = {"series": []}
            for value in dict.fromkeys(values):
                config = self.query.query_graph_config(
                    start_time, end_time, None, [*filters, equal_filter(field_name, [value])], query_string
                )
                data = self._query_graph(config)
                result.update({key: item for key, item in data.items() if key != "series"})
                for series in data.get("series", []):
                    series.setdefault("dimensions", {})[field_name] = value
                    result["series"].append(series)
            return result

        field_type_enum = EnabledStatisticsDimension(field["field_type"])
        # 非数值类型（keyword）：按取值分组构建时序图
        if not field_type_enum.is_numeric():
            keyword_filters = filters + [{"key": field_name, "value": values, "operator": FilterOperator.EQUAL}]
            config = self.query.query_graph_config(start_time, end_time, field_name, keyword_filters, query_string)
            data = self._query_graph(config)
            if field["field_type"] != EnabledStatisticsDimension.BOOLEAN.value:
                return data
            for s in data.get("series", []):
                s.setdefault("dimensions", {})[field_name] = self._value_transform(
                    field_name, s["dimensions"].get(field_name)
                )

            return data

        # 数值类型：values 至少 4 项 [min_value, max_value, distinct_count, interval_num]
        min_value, max_value, distinct_count, interval_num = values[:4]
        if min_value is None or max_value is None or interval_num is None:
            return self._process_graph_info([])

        # 普通数值字段在去重数较少或整数取值范围较窄时可按值枚举。
        use_discrete_values = distinct_count is not None and (
            distinct_count <= interval_num
            or (field_type_enum.is_integer() and (max_value - min_value + 1) <= interval_num)
        )

        if use_discrete_values and not self._uses_range_buckets(field):
            topk_buckets = self.query.query_field_topk(
                start_time, end_time, field_name, distinct_count, filters, query_string
            )
            value_parser = float if field_type_enum.is_float() else int
            datapoints: list[list[int | float]] = [
                [bucket.get("_result_", 0), value_parser(bucket[field_name])] for bucket in topk_buckets
            ]
            datapoints.sort(key=lambda b: b[1])
            return self._process_graph_info(datapoints)

        intervals = self._calculate_intervals(
            min_value,
            max_value,
            interval_num,
            field["field_type"],
            bucket_sizes=self._BUCKET_SIZES_BY_UNIT.get(self.SPEC.from_field(field_name).field_unit),
        )
        return self._process_graph_info(
            self._calculate_interval_buckets(start_time, end_time, field_name, filters, query_string, intervals)
        )

    def statistics(
        self,
        start_time: int | None,
        end_time: int | None,
        field: str,
        cal_type: str,
        baseline: str,
        time_shifts: list[str],
        group_by: list[str] | None = None,
        interval: int | None = None,
        filters: list[types.Filter] | None = None,
        query_string: str = "",
        extra_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self.query.statistics(
            start_time=start_time,
            end_time=end_time,
            field=field,
            cal_type=cal_type,
            baseline=baseline,
            time_shifts=time_shifts,
            group_by=group_by,
            interval=interval,
            filters=filters,
            query_string=query_string,
        )

    @staticmethod
    def _process_graph_info(datapoints: list[list[Any]]) -> dict[str, Any]:
        """处理数值趋势图格式，和时序趋势图保持一致。

        如果只有一个 bucket，且数据为 0，则返回空数据。
        """
        if len(datapoints) == 1 and datapoints[0][0] == 0:
            datapoints = []
        return {"series": [{"datapoints": datapoints}]}

    @staticmethod
    def _calculate_intervals(
        min_value: int | float,
        max_value: int | float,
        interval_num: int,
        field_type: str = "",
        *,
        bucket_sizes: tuple[int, ...] | None = None,
    ) -> list[tuple[int | float, int | float]]:
        """计算区间列表，每个元素为 [左闭右开) 区间 (min, max)。

        - integer / long：使用整数 nice number 生成器。
        - double / float：使用 Decimal 计算支持小数的 nice bucket size，避免精度丢失。
        """
        if EnabledStatisticsDimension.from_value(field_type).is_integer():
            left_x, _right_x, bucket_size, num_buckets = HistogramNiceNumberGenerator.align_histogram_bounds(
                min_value, max_value, interval_num, bucket_sizes=bucket_sizes
            )
            return [(left_x + i * bucket_size, left_x + (i + 1) * bucket_size) for i in range(num_buckets)]

        d_min = Decimal(str(min_value))
        d_max = Decimal(str(max_value))
        raw_size = (d_max - d_min) / interval_num

        magnitude = (
            Decimal(10) ** raw_size.adjusted()
        )  # 对应 raw_size 的数量级, 比如 1.5 -> 0 -> 10 ** 0, 15 -> 1 -> 10 ** 1
        normalized_size = raw_size / magnitude  # 归一化到 10 的区间
        _NICE_FACTORS = [Decimal("1"), Decimal("2"), Decimal("2.5"), Decimal("4"), Decimal("5"), Decimal("10")]

        factor = _NICE_FACTORS[bisect.bisect_left(_NICE_FACTORS, normalized_size)]
        bucket_size = factor * magnitude

        left = (d_min / bucket_size).to_integral_value(rounding=ROUND_FLOOR) * bucket_size
        right = (d_max / bucket_size).to_integral_value(rounding=ROUND_CEILING) * bucket_size
        if right == d_max:
            right += bucket_size

        def _to_number(d: Decimal) -> int | float:
            """Decimal 转为 int 或 float，整数值返回 int 避免冗余小数点。"""
            return int(d) if d == d.to_integral_value() else float(d)

        bucket_count = int((right - left) / bucket_size)
        return [
            (_to_number(left + index * bucket_size), _to_number(left + (index + 1) * bucket_size))
            for index in range(bucket_count)
        ]

    def _calculate_interval_buckets(
        self,
        start_time: int,
        end_time: int,
        field_name: str,
        filters: list[types.Filter],
        query_string: str,
        intervals: list[tuple[int, int]],
    ) -> list[list[Any]]:
        """并发统计各区间计数，返回按区间起点升序排列的数据点列表。"""
        buckets: list[tuple[int, list[Any]]] = []

        def _collect(left: int, right: int):
            interval_filters = filters + [
                {"key": field_name, "value": [left, right], "operator": FilterOperator.BETWEEN}
            ]
            interval_count = self.query.query_field_aggregated_value(
                start_time, end_time, "_index", "count", interval_filters, query_string
            )
            buckets.append((left, [int(interval_count or 0), f"{left}-{right}"]))

        ThreadPool().map_ignore_exception(_collect, intervals)
        buckets.sort(key=lambda item: item[0])
        return [data_point for _start, data_point in buckets]

    def generate_query_string(
        self,
        filters: list[types.Filter],
        extra_config: dict[str, Any] | None = None,
    ) -> str:
        expressions: list[str] = []
        for f in filters:
            if f["key"] in self.query.virtual_fields:
                expressions.append(self._virtual_query_string(self.query._build_filters([f])))
                continue
            generator = QueryStringGenerator(OperatorEnum.QueryStringOperatorMapping)
            generator.add_filter(
                f["key"],
                f["operator"],
                f["value"],
                f.get("options", {}).get("is_wildcard", False),
                f.get("options", {}).get("group_relation", OperatorGroupRelation.OR),
            )
            expressions.append(generator.to_query_string())
        return " AND ".join(expressions)

    @classmethod
    def _virtual_query_string(cls, condition: Q) -> str:
        expressions: list[str] = []
        operators = {"eq": "equal", "neq": "not_equal", "exists": "exists", "nexists": "not exists"}
        for child in condition.children:
            if isinstance(child, Q):
                expressions.append(cls._virtual_query_string(child))
                continue
            lookup, value = child
            field, operator = lookup.rsplit("__", 1)
            values = value if isinstance(value, list | tuple) else [value]
            # 生成器负责引号，原值中的反斜杠须先保留为字面量。
            values = [item.replace("\\", "\\\\") if isinstance(item, str) else item for item in values]
            generator = QueryStringGenerator(OperatorEnum.QueryStringOperatorMapping)
            generator.add_filter(field, operators[operator], values)
            expressions.append(generator.to_query_string())
        expression = f" {condition.connector} ".join(expressions) or "*"
        return f"NOT ({expression})" if condition.negated else f"({expression})"

    def view_config(
        self,
        start_time: int | None,
        end_time: int | None,
        extra_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        field_map: dict[str, Any] = self.query.query_fields(start_time, end_time)

        # 丢弃查询层私有键，其余字段直接透传给接口层
        for field_name, field_dict in field_map.items():
            for key in self.VIEW_CONFIG_IGNORE_KEYS:
                field_dict.pop(key, None)

        return {
            "default_sort": list(self.query.DEFAULT_SORT),
            "fields": list(field_map.values()),
            "groups": [
                {
                    "name": group["name"],
                    "alias": group["alias"],
                    **(
                        {"supported_span_types": group["supported_span_types"]}
                        if "supported_span_types" in group
                        else {}
                    ),
                    "field_names": [name for name in group["field_names"] if name in field_map],
                }
                for group in RUM_SEARCH_PAGE_GROUPS.get(self.MODE, [])
            ],
            "display_fields": list(self.DISPLAY_FIELDS),
            "resident_fields": list(self.RESIDENT_FIELDS),
        }

    ORIGIN_NESTED_PREFIXES: tuple[str, ...] = ("attributes", "resource")

    def record_detail(
        self,
        record_id: str,
        extra_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """共用原始记录定位、关联查询与详情构建；非 Span 层级按当前 SPEC 输出 origin_data。"""
        span: dict[str, Any] = self.query.query_detail(record_id)
        if not span:
            raise ValidationError(_("{} = {} 记录不存在").format(self.query.RECORD_ID_FIELD, record_id))
        if isinstance(self.query, BaseFallbackRumQuery):
            return self._build_level_detail(self.query, record_id, span)
        related_spans: list[dict[str, Any]] = self._query_related_spans(span)
        return build_span_detail(span, related_spans, summary=self._query_session_summary(span))

    def _build_level_detail(self, query: BaseFallbackRumQuery, record_id: str, span: dict[str, Any]) -> dict[str, Any]:
        """构建 Session / View 层级详情，origin_data 严格按当前层级 SPEC 语义输出。"""
        builder: type[SpanBuilder] = BUILDERS[self.MODE]
        related_spans: list[dict[str, Any]] = self._query_related_spans(span, builder)
        summary: dict[str, Any] = query.query_summary(record_id)
        flatten_data: dict[str, Any] = (
            SessionSpanBuilder._prepare_flatten_data(span, related_spans, summary=summary)
            if builder is SessionSpanBuilder
            else builder._prepare_flatten_data(span, related_spans)
        )
        detail: dict[str, Any] = builder._render(span, flatten_data)
        detail["origin_data"] = self._build_level_origin_data(flatten_data, summary)
        return detail

    @classmethod
    def _build_level_origin_data(
        cls,
        flatten_data: Mapping[str, Any],
        summary: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """按当前层级 SPEC（排除虚拟字段）组装嵌套 origin_data。"""
        summary_data: Mapping[str, Any] = summary or {}
        origin: dict[str, Any] = {}
        for field in cls.SPEC.fields():
            if "virtual" in field.extra_config:
                continue
            name: str = field.get_full_field_name()
            value: Any = flatten_data.get(name)
            if value is None or value == "":
                fallback_value: Any = summary_data.get(name)
                if fallback_value is not None:
                    value = fallback_value
            prefix, sep, rest = name.partition(".")
            if sep and prefix in cls.ORIGIN_NESTED_PREFIXES:
                origin.setdefault(prefix, {})[rest] = value
            else:
                origin[name] = value
        return origin

    RELATED_SPAN_LIMIT = 1000

    def _query_session_summary(self, span: dict[str, Any]) -> dict[str, Any] | None:
        flat = flatten_dict_data(span)
        if flat.get("attributes.span_type") != RumSpanType.SESSION.value:
            return None
        session_id = flat.get("attributes.session.id")
        if not isinstance(session_id, str) or not session_id:
            return None
        session_query = self.query if isinstance(self.query, SessionQuery) else SessionQuery(self.query.data_sources)
        return session_query.query_summary(session_id)

    def _query_related_spans(
        self, span: dict[str, Any], builder: type[SpanBuilder] | None = None
    ) -> list[dict[str, Any]]:
        """按业务 ID 补查保留期内的生命周期记录与详情所需的关联记录。"""
        flat = flatten_dict_data(span)
        builder = builder or BUILDERS.get(flat.get("attributes.span_type") or "")
        if builder is None or not builder.RELATED_SPAN_TYPES:
            return []
        record_id = flat.get(builder.RECORD_ID_FIELD)
        if not isinstance(record_id, str) or not record_id:
            return []
        return self.query.raw_query.query_list(
            start_time=None,
            end_time=None,
            offset=0,
            limit=self.RELATED_SPAN_LIMIT,
            filters=[
                {"key": builder.RECORD_ID_FIELD, "value": [record_id], "operator": FilterOperator.EQUAL},
                {
                    "key": "attributes.span_type",
                    "value": list(builder.RELATED_SPAN_TYPES),
                    "operator": FilterOperator.EQUAL,
                },
            ],
        )

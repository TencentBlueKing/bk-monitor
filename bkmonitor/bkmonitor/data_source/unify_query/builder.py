"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import copy
import itertools
from typing import Any
from collections.abc import Callable

from bkmonitor.data_source import load_data_source
from bkmonitor.data_source.backends.base.compiler import SQLCompiler
from bkmonitor.data_source.backends.base.connection import BaseDatabaseConnection
from bkmonitor.data_source.backends.base.operations import BaseDatabaseOperations
from bkmonitor.data_source.data_source import (
    DataSource,
    filter_dict_to_conditions,
    q_to_dict,
)
from bkmonitor.data_source.models.query import (
    BaseDataQuery,
    DslMixin,
    IterMixin,
    QueryMixin,
)
from bkmonitor.data_source.models.sql import Query
from bkmonitor.data_source.models.sql.query import get_limit_range
from bkmonitor.data_source.models.sql.where import WhereNode
from bkmonitor.data_source.unify_query.query import UnifyQuery

"""
做了什么：复用已有 datasource 模块，支持使用类 ORM 模式进行 UnifyQuery 查询

背景：
- 监控统一查询结构目前主要供前端数据检索/告警配置使用，由【前端拼接参数】，后台负责解析查询
- APM 存在预计算路由，服务接口统计等复杂查询场景，可能需要对多结果表进行聚合查询，所以在后台有一个模块提供查询功能

解决了什么问题？
- 在切换到 UnifyQuery 的背景下，后台查询模块也需要和前端一样，拼接通用查询参数，查询 ES or UnifyQuery
- 在过程中发现每个场景的查询都在进行相似的数据结构拼装，过于重复冗长，基于 unify[query_configs] 场景进行类 ORM 的封装
- 后台逻辑实现从 dict 构造转为基于查询条件编写 ORM 语句，提升可维护和可读性
"""


class QueryConfig(Query):
    def __init__(self, using: tuple[str, str], where: type[WhereNode] = WhereNode):
        super().__init__(using, where)

        self.data_label: str = ""
        self.reference_name: str = ""
        # unit：seconds
        self.interval: int | None = None
        self.metrics: list[dict[str, Any]] = []
        self.dimension_fields: list[str] = []
        self.functions: list[dict[str, Any]] = []
        self.conditions: list[dict[str, Any]] = []

    def clone(self) -> "QueryConfig":
        obj: QueryConfig = super().clone()
        obj.data_label = self.data_label
        obj.reference_name = self.reference_name
        obj.interval = self.interval
        obj.metrics = self.metrics[:]
        obj.functions = self.functions[:]
        obj.conditions = self.conditions[:]
        obj.dimension_fields = self.dimension_fields[:]
        return obj

    def set_data_label(self, data_label: str | None):
        if data_label:
            self.data_label = data_label

    def set_reference_name(self, reference_name: str | None):
        if reference_name:
            self.reference_name = reference_name

    def set_interval(self, interval: int):
        self.interval = interval

    def add_metric(self, field: str, method: str, alias: str | None = ""):
        self.metrics.append({"field": field, "alias": alias or method, "method": method})

    def add_func(self, _id: str, params: list[dict[str, Any]]):
        self.functions.append({"id": _id, "params": params})

    def add_condition(self, condition: dict[str, Any]):
        self.conditions.append(copy.deepcopy(condition))

    def add_dimension_fields(self, field: str):
        if field not in self.dimension_fields:
            self.dimension_fields.append(field)


class QueryConfigBuilder(BaseDataQuery, QueryMixin, DslMixin):
    QUERY_CLASS = QueryConfig

    def data_label(self, data_label: str | None) -> "QueryConfigBuilder":
        clone = self._clone()
        clone.query.set_data_label(data_label)
        return clone

    def alias(self, alias: str | None) -> "QueryConfigBuilder":
        clone = self._clone()
        clone.query.set_reference_name(alias)
        return clone

    def metric(self, field: str, method: str, alias: str | None = "") -> "QueryConfigBuilder":
        clone = self._clone()
        clone.query.add_metric(field, method, alias)
        return clone

    def func(self, _id: str, params: list[dict[str, Any]]) -> "QueryConfigBuilder":
        clone = self._clone()
        clone.query.add_func(_id, params)
        return clone

    def conditions(self, conditions: list[dict[str, Any]]) -> "QueryConfigBuilder":
        clone = self._clone()
        for cond in conditions:
            clone.query.add_condition(cond)
        return clone

    def tag_values(self, *fields) -> "QueryConfigBuilder":
        clone = self._clone()
        for field in fields:
            clone.query.add_dimension_fields(field)
        return clone

    def interval(self, interval: int) -> "QueryConfigBuilder":
        clone = self._clone()
        clone.query.set_interval(interval)
        return clone

    def index_set_id(self, index_set_id: str) -> "QueryConfigBuilder":
        clone = self._clone()
        clone = clone.dsl_index_set_id(index_set_id)
        return clone

    """以下只是显示声明支持方法，同时供 IDE 补全"""

    def table(self, table_name: str) -> "QueryConfigBuilder":
        return super().table(table_name)

    def values(self, *fields) -> "QueryConfigBuilder":
        return super().values(*fields)

    def filter(self, *args, **kwargs) -> "QueryConfigBuilder":
        return super().filter(*args, **kwargs)

    def group_by(self, *fields) -> "QueryConfigBuilder":
        return super().group_by(*fields)

    def order_by(self, *fields) -> "QueryConfigBuilder":
        return super().order_by(*fields)

    def time_field(self, field: str) -> "QueryConfigBuilder":
        return super().time_field(field)

    def query_string(self, query_string: str, nested_paths: dict[str, str] | None = None) -> "QueryConfigBuilder":
        return super().dsl_raw_query_string(query_string, nested_paths)


class QueryHelper:
    @classmethod
    def _query_log_with_total(
        cls, unify_query: UnifyQuery, query_body: dict[str, Any], **kwargs
    ) -> tuple[list[dict[str, Any]], int | None]:
        return unify_query.query_log(
            start_time=query_body["start_time"],
            end_time=query_body["end_time"],
            limit=query_body["limit"],
            order_by=query_body["order_by"],
            offset=query_body["offset"],
            search_after_key=query_body["search_after_key"],
            time_alignment=query_body["is_time_align"],
            is_es_batch=query_body["is_es_batch"],
            **kwargs,
        )

    @classmethod
    def _query_log(cls, unify_query: UnifyQuery, query_body: dict[str, Any]) -> list[dict[str, Any]]:
        data, __ = cls._query_log_with_total(unify_query, query_body)
        return data

    @classmethod
    def _query_data(cls, unify_query: UnifyQuery, query_body: dict[str, Any]) -> list[dict[str, Any]]:
        data = unify_query.query_data(
            start_time=query_body["start_time"],
            end_time=query_body["end_time"],
            limit=query_body["limit"],
            offset=query_body["offset"],
            search_after_key=query_body["search_after_key"],
            instant=query_body["instant"],
            time_alignment=query_body["is_time_align"],
        )
        return data

    @classmethod
    def _query_reference(cls, unify_query: UnifyQuery, query_body: dict[str, Any]) -> list[dict[str, Any]]:
        data = unify_query.query_reference(
            start_time=query_body["start_time"],
            end_time=query_body["end_time"],
            limit=query_body["limit"],
            offset=query_body["offset"],
            instant=query_body["instant"],
            order_by=query_body["order_by"],
            time_alignment=query_body["is_time_align"],
        )
        return data

    @classmethod
    def _query_dimensions(cls, unify_query: UnifyQuery, query_body: dict[str, Any]) -> list[dict[str, Any]]:
        dimension_fields: list[str] = query_body["dimension_fields"]
        data = unify_query.query_dimensions(
            dimension_field=dimension_fields,
            start_time=query_body["start_time"],
            end_time=query_body["end_time"],
            limit=query_body["limit"],
            # 业务层处理鉴权（读取 requests 的空间信息），底层模块无需额外增加鉴权信息，确保在后台使用不会抛出无权限
            space_uid=None,
        )

        values_list: list[list[str]] = []
        dimension_field_values_mapping: dict[str] = data.get("values") or {}
        for dimension_field in dimension_fields:
            values_list.append(dimension_field_values_mapping.get(dimension_field) or [])

        # ["a", "b", "c"] + [["a1", "b2", "b3"]] -> [{"a": "a1", "b": "b1", "c": "c1"}]
        dimensions: list[dict[str, Any]] = []
        for dimension_values in itertools.product(*values_list):
            # refer: https://stackoverflow.com/questions/209840
            dimensions.append(dict(zip(dimension_fields, dimension_values)))
        return dimensions

    @classmethod
    def _get_query_func(
        cls, query_body: dict[str, Any]
    ) -> Callable[[UnifyQuery, dict[str, Any]], list[dict[str, Any]]]:
        # 1. Dimensions
        if query_body.get("dimension_fields"):
            return cls._query_dimensions

        # 2. Data
        for query_config in query_body.get("query_configs") or []:
            if query_config.get("metrics"):
                # 存储端按 window 分桶时仍需保留时间聚合，但不经过 Prom 引擎。
                if query_config["is_time_agg"] and query_config.get("time_alignment", True):
                    return cls._query_data
                return cls._query_reference

        # 3. Log
        return cls._query_log

    @classmethod
    def _build_unify_query(cls, query_body: dict[str, Any]) -> UnifyQuery:
        data_sources: list[DataSource] = []
        for query_config in query_body["query_configs"]:
            if "data_source_label" not in query_config or "data_type_label" not in query_config:
                continue
            data_source_class = load_data_source(query_config["data_source_label"], query_config["data_type_label"])
            data_source = data_source_class(
                bk_biz_id=query_body["bk_biz_id"], use_full_index_names=True, **query_config
            )
            data_sources.append(data_source)

        return UnifyQuery(
            bk_biz_id=query_body["bk_biz_id"],
            data_sources=data_sources,
            expression=query_body["expression"],
            functions=query_body["functions"],
        )

    @classmethod
    def query(cls, table_id: str, query_body: dict[str, Any]) -> list[dict[str, Any]]:
        return cls._get_query_func(query_body)(cls._build_unify_query(query_body), query_body)

    @classmethod
    def query_scroll_log(cls, query_body: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
        unify_query: UnifyQuery = cls._build_unify_query(query_body)
        return unify_query.query_scroll_log(
            start_time=query_body["start_time"],
            end_time=query_body["end_time"],
            limit=query_body["limit"],
            order_by=query_body["order_by"],
            time_alignment=query_body["is_time_align"],
            clear_cache=query_body.get("clear_cache", False),
        )

    @classmethod
    def query_log_with_total(cls, query_body: dict[str, Any]) -> tuple[list[dict[str, Any]], int | None]:
        configs = query_body["query_configs"]
        if (
            len(configs) != 1
            or "data_source_label" not in configs[0]
            or configs[0]["metrics"]
            or configs[0]["group_by"]
            or configs[0]["dimension_fields"]
            or configs[0]["functions"]
            or query_body["functions"]
            or query_body["is_es_batch"]
            or query_body.get("is_scroll")
            or query_body["expression"] != configs[0]["reference_name"]
        ):
            raise ValueError("exact total requires one plain raw query")
        return cls._query_log_with_total(cls._build_unify_query(query_body), query_body, exact_total=True)


class UnifyQueryCompiler(SQLCompiler):
    def as_sql(self) -> tuple[str, dict[str, Any]]:
        query_configs: list[dict[str, Any]] = []
        for query_config_obj in self.query.query_configs:
            query_config = {
                "data_label": query_config_obj.data_label or "",
                "data_type_label": query_config_obj.using[0],
                "data_source_label": query_config_obj.using[1],
                "reference_name": query_config_obj.reference_name or "a",
                "table": query_config_obj.table_name,
                "time_field": query_config_obj.time_field,
                "select": query_config_obj.select,
                "distinct": query_config_obj.distinct,
                "where": query_config_obj.conditions,
                "metrics": query_config_obj.metrics,
                "functions": query_config_obj.functions,
                "group_by": query_config_obj.group_by,
                "dimension_fields": query_config_obj.dimension_fields or [],
                "filter_dict": q_to_dict(query_config_obj.where),
                "query_string": query_config_obj.raw_query_string or "*",
                "nested_paths": query_config_obj.nested_paths,
                "order_by": query_config_obj.order_by,
                "is_time_agg": self.query.is_time_agg,
            }
            if self.query.exact_range:
                query_config["time_alignment"] = False
            if query_config_obj.interval:
                query_config["interval"] = query_config_obj.interval
            if query_config_obj.index_set_id:
                query_config["index_set_id"] = query_config_obj.index_set_id
            query_configs.append(query_config)

        query_configs = query_configs or [{"order_by": "", "reference_name": "a", "dimension_fields": []}]

        order_by: list[str] = []
        for ordering in query_configs[0]["order_by"]:
            if len(ordering.split()) == 1:
                field, order = ordering, "asc"
            else:
                field, order = ordering.split(maxsplit=1)
            order_by.append({"asc": "", "desc": "-"}[order.lower()] + field)

        return "unifyquery", {
            "bk_biz_id": self.query.bk_biz_id,
            "query_configs": query_configs,
            "dimension_fields": query_configs[0]["dimension_fields"],
            "functions": self.query.functions,
            "instant": self.query.instant,
            "expression": self.query.expression or query_configs[0]["reference_name"],
            "limit": self.query.get_limit(),
            "offset": self.query.offset,
            "order_by": order_by,
            "start_time": self.query.start_time,
            "end_time": self.query.end_time,
            "search_after_key": self.query.search_after_key,
            "is_time_align": self.query.is_time_align and not self.query.exact_range,
            "is_es_batch": self.query.is_es_batch,
            "is_scroll": self.query.is_scroll,
            "clear_cache": self.query.clear_cache,
        }


class DatabaseOperations(BaseDatabaseOperations):
    compiler_module = "bkmonitor.data_source.unify_query.builder"


class DatabaseConnection(BaseDatabaseConnection):
    vendor = "unifyquery"
    prefer_storage = "unifyquery"

    def __init__(self, query_func):
        self.query_func = query_func
        self.ops = DatabaseOperations(self)

    def execute(self, table_id: str, query_body: dict[str, Any]):
        return self.query_func(table_id=table_id, query_body=query_body)


class UnifyQueryConfig:
    compiler = "UnifyQueryCompiler"

    def __init__(self):
        # 是否返回瞬时量
        self.bk_biz_id: int | None = None
        self.instant: bool = False
        self.is_time_agg: bool = True
        self.exact_range: bool = False
        self.is_time_align: bool = True
        self.is_es_batch: bool = False
        self.is_scroll: bool = False
        self.clear_cache: bool = False
        self.expression: str = ""
        self.functions: list[dict[str, Any]] = []
        self.query_configs: list[QueryConfig] = []
        self.start_time: int = 0
        self.end_time: int = 0
        self.offset: int = 0
        self.low_mark: int = 0
        self.high_mark: int | None = None

        # to be deprecation
        self.search_after_key: dict[str, Any] | None = None

    def clone(self) -> "UnifyQueryConfig":
        obj: UnifyQueryConfig = self.__class__()
        obj.bk_biz_id = self.bk_biz_id
        obj.instant = self.instant
        obj.is_time_agg = self.is_time_agg
        obj.exact_range = self.exact_range
        obj.is_time_align = self.is_time_align
        obj.is_es_batch = self.is_es_batch
        obj.is_scroll = self.is_scroll
        obj.clear_cache = self.clear_cache
        obj.expression = self.expression
        obj.functions = self.functions[:]
        obj.query_configs = self.query_configs[:]
        obj.start_time = self.start_time
        obj.end_time = self.end_time
        obj.offset = self.offset
        obj.low_mark = self.low_mark
        obj.high_mark = self.high_mark

        if self.search_after_key is not None:
            obj.search_after_key = self.search_after_key.copy()

        return obj

    def set_search_after_key(self, search_after_key: dict[str, Any] | None):
        # None 表示重置
        self.search_after_key = search_after_key

    def set_scope(self, bk_biz_id: int):
        self.bk_biz_id = bk_biz_id

    def set_instant(self, instant: bool):
        self.instant = instant

    def set_time_agg(self, is_time_agg: bool, *, exact_range: bool = False):
        self.is_time_agg = is_time_agg
        self.exact_range = is_time_agg and exact_range

    def set_time_align(self, is_time_align: bool):
        self.is_time_align = is_time_align

    def set_is_es_batch(self, is_es_batch: bool):
        self.is_es_batch = is_es_batch

    def set_is_scroll(self, is_scroll: bool, clear_cache: bool = False):
        self.is_scroll = is_scroll
        self.clear_cache = clear_cache if is_scroll else False

    def set_expression(self, expression: str | None):
        if expression:
            self.expression = expression

    def add_func(self, _id: str, params: list[dict[str, Any]]):
        self.functions.append({"id": _id, "params": params})

    def add_q(self, query_config: QueryConfig | None):
        if query_config:
            self.query_configs.append(query_config)

    def set_start_time(self, start_time: int | None):
        if start_time:
            self.start_time = start_time

    def set_end_time(self, end_time: int | None):
        if end_time:
            self.end_time = end_time

    def set_offset(self, offset: int | None):
        if offset:
            self.offset = offset

    def set_limits(self, low: int | None = None, high: int | None = None):
        self.low_mark, self.high_mark = get_limit_range(low, high, self.low_mark, self.high_mark)

    def get_limit(self) -> int:
        if self.high_mark is None:
            return 0
        return self.high_mark - self.low_mark

    def get_compiler(self, using: tuple[str, str] | None = None) -> SQLCompiler:
        connection: DatabaseConnection = DatabaseConnection(QueryHelper.query)
        return connection.ops.compiler(self.compiler)(self, connection, using)


class CompilerMixin:
    @property
    def query_config(self):
        """导出数据查询配置"""
        compiler = self.query.get_compiler(using=self.using)
        __, params = compiler.as_sql()
        query_configs: list[dict[str, Any]] = []
        for query_config in params["query_configs"]:
            query_configs.append(
                {
                    "data_label": query_config["data_label"],
                    "data_source_label": query_config["data_source_label"],
                    "data_type_label": query_config["data_type_label"],
                    "agg_condition": filter_dict_to_conditions(query_config["filter_dict"], []),
                    "agg_dimension": query_config["group_by"],
                    "agg_interval": query_config["interval"],
                    "agg_method": query_config["metrics"][0]["method"],
                    "alias": query_config["metrics"][0]["alias"],
                    "functions": [function for function in query_config["functions"] if function["id"] != "time_shift"],
                    "metric_field": query_config["metrics"][0]["field"],
                    "result_table_id": query_config["table"],
                    "name": query_config["metrics"][0]["field"],
                    "unit": "",
                }
            )

        conf = {"expression": params["expression"], "query_configs": query_configs, "functions": []}
        return conf

    @property
    def config(self) -> dict[str, Any]:
        """导出 UnifyQuery 查询配置"""
        compiler = self.query.get_compiler(using=self.using)
        __, params = compiler.as_sql()
        config: dict[str, Any] = {
            "bk_biz_id": params["bk_biz_id"],
            "query_configs": params["query_configs"],
            "expression": params["expression"],
            "start_time": params["start_time"],
            "end_time": params["end_time"],
            "time_alignment": params.get("time_alignment", True),
        }
        if self.query.exact_range:
            config.update(time_alignment=False, query_method="query_reference")
        return config


class UnifyQuerySet(IterMixin, CompilerMixin):
    @property
    def done(self) -> bool | None:
        return self._done

    def query_log_with_total(self) -> tuple[list[dict[str, Any]], int | None]:
        """查询原始明细及可信总数；无精确总数回执时返回 None。"""
        compiler = self.query.get_compiler(using=self.using)
        _, params = compiler.as_sql()
        return QueryHelper.query_log_with_total(params)

    def __init__(self, query: UnifyQueryConfig = None):
        self.using = None
        self._result_cache = None
        self._done: bool | None = None
        self.query = query or UnifyQueryConfig()

    def __iter__(self):
        if self.query.is_scroll:
            self._result_cache = None
        return super().__iter__()

    def _fetch_all(self):
        if not self.query.is_scroll:
            return super()._fetch_all()
        if self._result_cache is not None:
            return

        compiler = self.query.get_compiler(using=self.using)
        _, params = compiler.as_sql()
        records, done = QueryHelper.query_scroll_log(params)
        self.query.clear_cache = False
        self._result_cache = records
        self._done = done

    def _clone(self) -> "UnifyQuerySet":
        query = self.query.clone()
        clone = self.__class__(query=query)
        return clone

    def scope(self, bk_biz_id: int) -> "UnifyQuerySet":
        clone = self._clone()
        clone.query.set_scope(bk_biz_id)
        return clone

    def after(self, after_key: dict[str, Any] | None = None) -> "UnifyQuerySet":
        clone = self._clone()
        clone.query.set_search_after_key(after_key)
        return clone

    def instant(self, instant: bool = True, align_interval: int | None = None) -> "UnifyQuerySet":
        clone = self._clone()
        clone.query.set_instant(instant)

        if not align_interval:
            return clone

        # 时序数据在 SaaS 侧的处理策略为「丢弃最后一个时间戳为 end_time 的点」。
        # 瞬时量（instant）在相同时间范围内是返回时间戳为 end_time 的点。
        # 为保证瞬时和时序行为一致（end_time - interval），instant 的 end_time 需要往前推一个 interval。
        clone.query.set_end_time(clone.query.end_time - align_interval)
        return clone

    def time_agg(self, is_time_agg: bool = True, *, exact_range: bool = False) -> "UnifyQuerySet":
        """启用时间聚合时，exact_range 让首尾桶只统计原始查询范围内的数据，优先于 time_align。"""
        clone = self._clone()
        clone.query.set_time_agg(is_time_agg, exact_range=exact_range)
        return clone

    def time_align(self, is_time_align: bool = True) -> "UnifyQuerySet":
        """"""
        clone = self._clone()
        clone.query.set_time_align(is_time_align)
        return clone

    def is_es_batch(self, is_es_batch: bool = True) -> "UnifyQuerySet":
        clone = self._clone()
        clone.query.set_is_es_batch(is_es_batch)
        return clone

    def is_scroll(self, is_scroll: bool = True) -> "UnifyQuerySet":
        clone = self._clone()
        clone.query.set_is_scroll(is_scroll, clear_cache=is_scroll)
        return clone

    def func(self, _id: str, params: list[dict[str, Any]]) -> "UnifyQuerySet":
        clone = self._clone()
        clone.query.add_func(_id, params)
        return clone

    def expression(self, expression: str | None) -> "UnifyQuerySet":
        clone = self._clone()
        clone.query.set_expression(expression)
        return clone

    def add_query(self, q: QueryConfigBuilder) -> "UnifyQuerySet":
        clone = self._clone()
        clone.query.add_q(q.query)
        return clone

    def start_time(self, start_time: int) -> "UnifyQuerySet":
        clone = self._clone()
        clone.query.set_start_time(start_time)
        return clone

    def end_time(self, end_time: int) -> "UnifyQuerySet":
        clone = self._clone()
        clone.query.set_end_time(end_time)
        return clone

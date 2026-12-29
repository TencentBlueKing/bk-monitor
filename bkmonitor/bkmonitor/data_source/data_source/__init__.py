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
import html
import json
import logging
import re
from abc import ABCMeta, ABC, abstractmethod
from collections import defaultdict
from functools import reduce
from itertools import product
from typing import Any

from django.conf import settings
from django.db.models import Q
from django.db.models.sql.where import AND, OR
from django.utils import timezone, tree
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from bkmonitor.utils.cache import lru_cache_with_ttl
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
import constants.event
from bkm_space.api import SpaceApi
from bkm_space.define import SpaceTypeEnum
from bkmonitor.data_source.unify_query.functions import (
    AggMethods,
    CpAggMethods,
    Function,
    Functions,
    Params,
    SubQueryFunctions,
    normalize_metric_method,
)
from bkmonitor.utils.common_utils import to_bk_data_rt_id
from bkmonitor.utils.range import load_agg_condition_instance
from bkmonitor.utils.time_tools import (
    parse_time_compare_abbreviation,
    time_interval_align,
)
from constants.alert import EventStatus
from constants.apm import OtlpKey, PreCalculateSpecificField, DEFAULT_DATA_LABEL as APM_METRIC_DATA_LABEL
from constants.data_source import RECOVERY, DataSourceLabel, DataTypeLabel, UnifyQueryDataSources
from constants.strategy import (
    AGG_METHOD_REAL_TIME,
    SPLIT_DIMENSIONS,
    AdvanceConditionMethod,
)
from core.drf_resource import api
from core.errors.bkmonitor.data_source import (
    FunctionNotFoundError,
    FunctionNotSupportedError,
    MultipleTimeAggregateFunctionError,
    ParamRequiredError,
)
from core.errors.iam import PermissionDeniedError

logger = logging.getLogger(__name__)

allowed_interval = [10, 30, 60, 120, 300, 600, 1800, 3600, 7200, 10800]


def get_auto_interval(collect_interval: int, start_time: int, end_time: int, factor: int = 1):
    """
    自动周期计算
    """
    # 以2880个为预期聚合后点数计算汇聚周期
    expect_interval = (end_time - start_time) / collect_interval / 1440 * 60
    # 缩放期望的 interval
    expect_interval *= factor

    # 如果预期周期比采集周期小，则直接使用采集周期
    if expect_interval <= collect_interval:
        return collect_interval

    # 在预定的聚合周期中选择合适的汇聚周期
    for interval in allowed_interval:
        if expect_interval <= interval:
            return interval

    return allowed_interval[-1]


def is_build_in_process_data_source(table_id: str):
    # BuildInProcessMetric.result_table_list() only in web
    return table_id in ["process.perf", "process.port"]


def q_to_dict(q: tree.Node):
    _inner_or, _inner_and = "__q_to_dict_or", "__q_to_dict_and"

    if not q.children:
        return {}

    sub_dicts: list[dict[str, Any]] = []
    for idx, child in enumerate(q.children):
        if isinstance(child, tree.Node):
            sub_dicts.append(q_to_dict(child))
        else:
            sub_dicts.append({child[0]: child[1]})

    filter_dict: dict[str, Any] = {}
    for idx, sub_dict in enumerate(sub_dicts):
        if q.connector == Q.AND:
            for k, v in sub_dict.items():
                if k in filter_dict:
                    if filter_dict[k] == v:
                        continue
                    # 找到一个坑，填进去
                    cursor = 0
                    while True:
                        sub = filter_dict.get(f"{_inner_and}_{cursor}", {})
                        if k not in sub:
                            break
                        if sub[k] == v:
                            cursor = -1
                            break
                        cursor += 1

                    if cursor != -1:
                        filter_dict.setdefault(f"{_inner_and}_{cursor}", {})[k] = v
                else:
                    filter_dict[k] = v
        else:
            filter_dict.setdefault(_inner_or, []).append(sub_dict)

    cursor = 0
    while True:
        and_k: str = f"{_inner_and}_{cursor}"
        sub: dict[str, Any] | None = filter_dict.get(and_k)
        if sub is None:
            break

        if isinstance(sub, dict) and list(sub.keys()) == [_inner_or]:
            # {"and_xx": {or: []}} -> {"or_xx": []}
            filter_dict[f"{_inner_or}_{cursor}"] = filter_dict.pop(and_k)[_inner_or]

        if not sub:
            filter_dict.pop(and_k, None)

        cursor += 1

    return filter_dict


def dict_to_q(filter_dict):
    """
    把前端传过来的filter_dict的格式变成django的Q
    规则：遍历每一个key:
    #         1.当val是个列表时：
    #            a.列表的内容是dict则递归调用自身，得到条件列表，用and拼接成一个条件字符串
    #            b.列表内容不是dict则根据key op val 生成一个条件字符串
    #            用or拼接上面列表生成的条件字符串
    #         2.当val不是个列表时：则根据key op val 生成一个条件字符串
    #         用and拼接上面的条件字符串
    """
    ret = None
    # dict下都是and条件
    list_filter = {}
    single_filter = {}
    for key, value in filter_dict.items():
        if isinstance(value, list):
            list_filter[key] = value
        elif isinstance(value, dict):
            _ret = dict_to_q(value)
            if not _ret:
                continue

            if ret is None:
                ret = _ret
            else:
                ret &= _ret
        else:
            single_filter[key] = value

    if single_filter:
        ret = Q(**single_filter) if ret is None else ret & Q(**single_filter)

    for key, value in list_filter.items():
        _ret = _list_to_q(key, value)
        if not _ret.children:
            continue

        if ret:
            ret &= _ret
        else:
            ret = _ret

    return ret


def conditions_to_q(conditions):
    if not conditions:
        return Q()

    ret = Q()

    where_cond = []
    for cond in conditions:
        field_lookup = "{}__{}".format(cond["key"], cond["method"])
        value = cond["value"]

        if not isinstance(value, list | tuple):
            value = [value]

        condition = cond.get("condition") or "and"
        if condition.upper() == AND:
            where_cond.append(Q(**{field_lookup: value}))
        elif condition.upper() == OR:
            if where_cond:
                q = Q(reduce(lambda x, y: x & y, where_cond))
                ret = (ret | q) if ret else q
            where_cond = [Q(**{field_lookup: value})]
        else:
            raise Exception(f"Unsupported connector({condition})")

    if where_cond:
        q = Q(reduce(lambda x, y: x & y, where_cond))
        ret = (ret | q) if ret else q

    return ret


def filter_dict_to_conditions(filter_dict: dict, conditions: list[dict]):
    return _filter_dict_to_conditions(filter_dict, conditions)


def q_to_conditions(q: Q) -> list[dict]:
    return _filter_dict_to_conditions(q_to_dict(q), [])


def filter_dict_to_q(filter_dict: dict, conditions: list[dict] | None = None) -> Q:
    return conditions_to_q(filter_dict_to_conditions(filter_dict, conditions or []))


def _list_to_q(key, value):
    # value是list,key是上一个循环的键
    # 用于辅助dict_to_q
    ret = Q()
    operator, operator_is_false = _operator_is_exist(key)

    # 判断value是否为空
    if operator:
        if not value:
            # 没有操作符的空列表不解析,跳过
            return Q()
    else:
        if not value:
            # 有操作符的空列表解析空字符串
            return Q(**{key: ""})

    #  # list要看下里面的元素是什么类型,list条件下的三种情况,dict,list,str
    #  双层否定会表肯定,变成and条件
    if operator_is_false:
        if isinstance(value[0], dict):
            # temp_ret用来防止第一个q是空的情况,不能让空q取或
            temp_ret = dict_to_q(value[0])
            ret = (ret | temp_ret) if temp_ret else ret
            for i in value[1:]:
                ret = ret | dict_to_q(i)
        elif isinstance(value[0], list):
            temp_ret = _list_to_q(key, value[0])
            ret = (ret | temp_ret) if temp_ret else ret
            for i in value[1:]:
                ret = ret | _list_to_q(key, i)
        else:
            temp_ret = Q(**{key: value[0]})
            ret = (ret | temp_ret) if temp_ret else ret
            for i in value[1:]:
                ret = ret | Q(**{key: i})
    else:
        if isinstance(value[0], dict):
            for i in value:
                ret = ret & dict_to_q(i)
        elif isinstance(value[0], list):
            for i in value:
                ret = ret & _list_to_q(key, i)
        else:
            for i in value:
                ret = ret & Q(**{key: i})
    return ret


def _operator_is_exist(key):
    key_split = key.split("__")
    # 列表下默认or条件
    operator_is_false = True
    if len(key_split) > 1:
        operator = key_split[-1]
        if operator in ["neq", "!=", "not like"]:
            operator_is_false = False
    else:
        operator = ""

    return operator, operator_is_false


def _filter_dict_to_conditions(filter_dict: dict, conditions: list[dict]) -> list[dict]:
    """
    将filter_dict解析为condition，filter_dict最多只有两层嵌套
    """

    def parse_key(_k: str):
        _key: list[str] = _k.split("__")
        if len(_key) > 1 and _key[-2]:
            return "__".join(_key[:-1]), _key[-1]
        else:
            return "__".join(_key), "eq"

    filter_dict = copy.deepcopy(filter_dict)
    conditions = copy.deepcopy(conditions)

    filter_conditions_list: list[list[dict]] = []
    extend_conditions_list: list[list[list[dict]]] = []
    filter_dict_list = [filter_dict]
    while filter_dict_list:
        filter_dict = filter_dict_list.pop()
        filter_conditions = []
        for key, value in filter_dict.items():
            if isinstance(value, dict):
                for k, v in value.items():
                    k, method = parse_key(k)
                    v = v if isinstance(v, list) else [v]
                    v = [str(value) for value in v]
                    filter_conditions.append({"condition": "and", "key": k, "value": v, "method": method})
            elif isinstance(value, list):
                if not value:
                    continue
                if isinstance(value[0], dict):
                    _conditions_list = []
                    for record in value:
                        _conditions: list[dict] = []
                        for k, v in record.items():
                            k, method = parse_key(k)
                            v = v if isinstance(v, list) else [v]
                            v = [str(value) for value in v]
                            _conditions.append({"condition": "and", "key": k, "value": v, "method": method})
                        _conditions_list.append(_conditions)
                    extend_conditions_list.append(_conditions_list)
                else:
                    key, method = parse_key(key)
                    value = [str(v) for v in value]
                    filter_conditions.append({"condition": "and", "key": key, "value": value, "method": method})
            else:
                key, method = parse_key(key)
                value = str(value)
                filter_conditions.append({"condition": "and", "key": key, "value": [value], "method": method})
        if not filter_conditions:
            continue
        filter_conditions_list.append(filter_conditions)

    conditions_list: list[list[dict]] = []
    _conditions = []
    for condition in conditions:
        if condition.get("condition") == "or":
            if _conditions:
                conditions_list.append(_conditions)
            _conditions = []
        else:
            condition["condition"] = "and"
        _conditions.append(condition)

    if _conditions:
        conditions_list.append(_conditions)

    result = []
    if not filter_conditions_list:
        filter_conditions_list = [[]]
    if not conditions_list:
        conditions_list = [[]]

    for conditions in product(filter_conditions_list, conditions_list, *extend_conditions_list):
        new_condition = []
        for condition in conditions:
            new_condition.extend(condition)
        new_condition = copy.deepcopy(new_condition)
        for condition in new_condition:
            condition["condition"] = "and"
        if result and new_condition:
            new_condition[0]["condition"] = "or"
        result.extend(new_condition)

    if result and "condition" in result[0]:
        del result[0]["condition"]

    return result


def _parse_conditions(
    filter_dict: dict[str, Any],
    where: list[dict[str, Any]],
    operator_mapping: dict[str, str],
) -> dict[str, list[Any]]:
    conditions: dict[str, list[Any]] = {"field_list": [], "condition_list": []}
    for condition in _filter_dict_to_conditions(filter_dict, where):
        if conditions["field_list"]:
            conditions["condition_list"].append(condition.get("condition", "and"))

        options: dict[str, Any] = condition.get("options") or {}
        value: list[Any] = condition["value"] if isinstance(condition["value"], list) else [condition["value"]]
        value = [str(v) for v in value]
        operator: str = operator_mapping.get(condition["method"], condition["method"])
        if operator in ["include", "exclude"]:
            value = [re.escape(v) for v in value]

        if operator in ["existed", "nexisted"]:
            value = [""]

        # UnifyQuery 模糊检索通过 options.is_wildcard=true 的查询配置进行启用。
        # 在 ORM 场景传递 options 并不优雅，于是抽象 wildcard / nwildcard 作为新 lookup。
        if operator in ["wildcard", "nwildcard"]:
            operator = {"wildcard": "contains", "nwildcard": "ncontains"}[operator]
            options["is_wildcard"] = True

        conditions["field_list"].append({"field_name": condition["key"], "value": value, "op": operator, **options})
    return conditions


def _check_function_support_or_raise(name: str):
    # 函数不支持在多指标计算中使用
    unsupported_functions: set[str] = {"top", "bottom"}
    if name in unsupported_functions:
        raise FunctionNotSupportedError(func_name=name)


def _check_function_exists_or_raise(name: str):
    # 函数不存在
    if name not in Functions:
        raise FunctionNotFoundError(func_name=name)


def _check_histogram_dimensions_or_raise(name: str, dimensions: list[str]):
    # 分位数计算必须存在 le 维度
    if name == "histogram_quantile" and "le" not in dimensions:
        raise ParamRequiredError(func_name=name, param_name="le")


def _parse_value_from_params_or_raise(params: dict[str, Any], func_params: Params) -> int | float:
    value = params[func_params.id]
    if func_params.type == "int":
        return int(value)
    elif func_params.type == "float":
        return float(value)
    else:
        raise ValueError(f"Unknown value type -> {func_params.type}")


def _parse_func_from_sub_query_or_raise(name: str, params: dict[str, Any]) -> dict[str, Any]:
    function: Function = SubQueryFunctions[name]
    processed_function: dict[str, Any] = {"method": function.id, "is_sub_query": True}
    for param in function.params:
        if param.id not in params:
            raise ParamRequiredError(func_name=name, param_name=param.id)
        processed_function[param.id] = params[param.id]
    return processed_function


def _is_time_agg_func(function: Function) -> bool:
    return True if function.time_aggregation else False


def _parse_function_params(
    functions: list[dict[str, Any]], group_by: list[str]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    time_aggregation: dict[str, Any] = {}
    processed_functions: list[dict[str, Any]] = []
    for function_params in functions:
        name: str = function_params["id"]
        params: dict[str, Any] = {param["id"]: param["value"] for param in function_params["params"]}

        if name in SubQueryFunctions:
            processed_functions.append(_parse_func_from_sub_query_or_raise(name, params))
            continue

        _check_function_support_or_raise(name)
        _check_function_exists_or_raise(name)
        _check_histogram_dimensions_or_raise(name, group_by)

        function: Function = Functions[name]
        is_time_agg_func: bool = _is_time_agg_func(function)
        if is_time_agg_func and time_aggregation:
            # 不能有多个时间函数
            raise MultipleTimeAggregateFunctionError()

        window: str | None = None
        vargs_list: list[int | float] = []
        for param in function.params:
            if param.id not in params:
                raise ParamRequiredError(func_name=name, param_name=param.id)

            # 事件窗口参数特殊处理
            if is_time_agg_func and param.id == "window":
                window = params[param.id]
                continue

            try:
                vargs_list.append(_parse_value_from_params_or_raise(params, param))
            except ValueError:
                pass

        config: dict[str, Any] = {"vargs_list": vargs_list, "position": function.position or 0}
        if is_time_agg_func:
            config["function"] = function.id
            if window is not None:
                config["window"] = window
            time_aggregation = config
        else:
            config["method"] = function.id
            processed_functions.append(config)

        # 是否是维度聚合函数
        if function.with_dimensions:
            config["dimensions"] = group_by

    return time_aggregation, processed_functions


class DataSource(metaclass=ABCMeta):
    data_source_label = ""
    data_type_label = ""
    supports_unify_query_dimensions: bool = False

    bk_tenant_id: str | None
    metrics: list[dict]
    group_by: list[str]
    interval: int
    time_field: str
    where: list[dict]
    _advance_where: list[dict]
    functions: list[dict]

    DEFAULT_TIME_FIELD = "time"
    ADVANCE_CONDITION_METHOD = AdvanceConditionMethod

    def __init__(self, *args, name="", functions: list[dict] | None = None, bk_tenant_id: str | None = None, **kwargs):
        self.name = name
        self.bk_tenant_id = bk_tenant_id
        self.functions, self.time_shift, self.time_offset = self._parse_time_shift_function(functions)
        self._advance_where = []

    def set_bk_tenant_id(self, bk_tenant_id: str):
        self.bk_tenant_id = bk_tenant_id

    @classmethod
    def query_data(cls, *args, **kwargs) -> list:
        return []

    @classmethod
    def query_dimensions(cls, *args, **kwargs) -> list:
        return []

    @classmethod
    def query_log(cls, *args, **kwargs) -> tuple[list, int]:
        return [], 0

    @classmethod
    def init_by_query_config(cls, query_config: dict, *args, bk_biz_id: int, **kwargs) -> "DataSource":
        return cls()

    @property
    def id(self) -> tuple[str, str]:
        return self.data_source_label, self.data_type_label

    @classmethod
    def _get_time_field(cls, interval):
        if not interval:
            return
        return f"time({interval}s)"

    def _parse_time_shift_function(self, functions: list | None) -> tuple[list, str, int]:
        time_shift = None
        functions = functions or []
        for f in functions:
            if f["id"] != "time_shift":
                continue
            time_shift = f["params"][0].get("value") if f["params"] else None

        functions = [f for f in functions if f["id"] != "time_shift"]
        if not time_shift:
            return functions, "", 0

        time_offset = parse_time_compare_abbreviation(time_shift) * 1000
        return functions, time_shift, time_offset

    @classmethod
    def _get_queryset(
        cls,
        *,
        bk_tenant_id: str | None = None,
        metrics: list[dict] | None = None,
        select: list[str] | None = None,
        table: str | None = None,
        agg_condition: list | None = None,
        where: dict | None = None,
        group_by: list[str] | None = None,
        distinct: str | None = None,
        index_set_id: int | None = None,
        query_string: str = "",
        nested_paths: list[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
        slimit: int | None = None,
        order_by: list[str] | None = None,
        time_field: str | None = None,
        interval: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
        time_align: bool = True,
        use_full_index_names: bool = False,
    ):
        from bkmonitor.data_source.handler import DataQueryHandler

        metrics = json.loads(json.dumps(metrics)) or []
        select = select or []
        agg_condition = agg_condition or []
        where = where.copy() or {}
        group_by = (group_by or [])[:]
        time_field = time_field or cls.DEFAULT_TIME_FIELD
        order_by = order_by or [f"{time_field} desc"]

        # 实时监控方法处理
        for metric in metrics:
            if metric.get("method") == AGG_METHOD_REAL_TIME:
                metric["method"] = "AVG"

        # 过滤条件中添加时间字段
        time_filter = {}

        if start_time:
            if interval and time_align:
                start_time = time_interval_align(start_time // 1000, interval) * 1000

            time_filter[f"{time_field}__gte"] = start_time
        if end_time:
            if interval and time_align:
                end_time = time_interval_align(end_time // 1000, interval) * 1000
            time_filter[f"{time_field}__lt"] = end_time

        # 添加时间聚合字段
        if interval:
            group_by.append(cls._get_time_field(interval))

        q = DataQueryHandler(cls.data_source_label, cls.data_type_label)
        if where:
            where_node = dict_to_q(where)
            if where_node:
                q = q.where(where_node)

        if time_filter:
            q = q.where(**time_filter)

        return (
            q.select(*select)
            .bk_tenant_id(bk_tenant_id)
            .metrics(metrics)
            .table(table)
            .agg_condition(agg_condition)
            .group_by(*group_by)
            .dsl_index_set_id(index_set_id)
            .dsl_raw_query_string(query_string, nested_paths=nested_paths)
            .use_full_index_names(use_full_index_names)
            .order_by(*order_by)
            .distinct(distinct)
            .limit(limit)
            .slimit(slimit)
            .offset(offset)
            .time_field(time_field)
        )

    def _format_time_series_records(self, records: list[dict]):
        """
        数据标准化
        """

        if self.interval:
            interval = self.interval
        else:
            interval = 1

        for record in records:
            # 去除时间为空的数据
            if not record.get(self.time_field):
                continue

            # 时间字段统一
            record["_time_"] = time_interval_align(record[self.time_field] // 1000, interval) * 1000 - self.time_offset
            del record[self.time_field]

        return records

    def _filter_by_advance_method(self, records: list):
        """
        根据高级条件过滤数据
        """
        if not self.ADVANCE_CONDITION_METHOD or not self._advance_where:
            return records

        condition_filter = load_agg_condition_instance(self._advance_where)
        return [record for record in records if condition_filter.is_match(record)]

    def _update_params_by_advance_method(self):
        """
        如果存在高级过滤条件，不再查询时提供过滤条件，并且在聚合维度中添加过滤字段
        """
        has_advance_method = False
        condition_fields = set()
        # 有高级匹配条件的场景，数据查询后过滤
        if self.ADVANCE_CONDITION_METHOD:
            for condition in self.where:
                condition_fields.add(condition["key"])
                method = condition.get("_origin_method", condition["method"])
                if method in self.ADVANCE_CONDITION_METHOD:
                    has_advance_method = True

        if has_advance_method:
            self._advance_where = self.where
            self.where = []
            for field in condition_fields:
                if field in self.group_by:
                    continue
                self.group_by.append(field)
            # group by 去掉数值型字段，数值型的过滤依然留在self.where中
            # 由于group by 去掉数值型类型， 所有数据中不会有对应数值型字段
            # 但_advance_where中有对应key是数值型的condition，由于待匹配的数据没有对应字段， 所以这个condition不生效，符合预期
            # con = [{'key': 'fail_user_num', 'value': [10], 'method': 'gte'}]
            # In[1]: load_agg_condition_instance(con).is_match({})
            # Out[1]: True
            # In[2]: load_agg_condition_instance(con).is_match({"fail_user_num": 11})
            # Out[2]: True
            # In[3]: load_agg_condition_instance(con).is_match({"fail_user_num": 1})
            # Out[3]: False
            num_compare_method = ["gt", "gte", "lt", "lte"]
            remove_num_fields = set()
            for condition in self._advance_where:
                if condition["method"] in num_compare_method:
                    self.where.append(condition)
                    remove_num_fields.add(condition["key"])
            if remove_num_fields:
                self.group_by = [field for field in self.group_by if field not in remove_num_fields]

    @property
    def metric_display(self):
        return ""

    @classmethod
    def is_cmdb_level_query(cls, *args, **kwargs):
        return False

    def _is_system_disk(self):
        return False

    def _is_system_net(self):
        return False


class InfluxdbDimensionFetcher:
    def query_dimensions(
        self, dimension_field, limit=settings.SQL_MAX_LIMIT, start_time=None, end_time=None, *args, **kwargs
    ):
        conditions_param = self.to_unify_query_config()[0]
        query_data = {
            "limit": limit,
            "table_id": conditions_param["table_id"],
            "info_type": "tag_values",
        }
        # 修复 management 场景下获取维度候选值无权限的问题，同时仅对显示传入的 case 进行处理。
        if "space_uid" in kwargs:
            query_data["space_uid"] = kwargs["space_uid"]

        if conditions_param["field_name"]:
            query_data["metric_name"] = conditions_param["field_name"]

        if start_time:
            query_data["start_time"] = start_time // 1000
            query_data["end_time"] = end_time // 1000

        if conditions_param.get("conditions"):
            query_data["conditions"] = conditions_param.get("conditions")

        if isinstance(dimension_field, str):
            dimension_field = [dimension_field]
        query_data["keys"] = dimension_field

        logger.info(f"UNIFY_QUERY DIMENSIONS: {json.dumps(query_data)}")
        return api.unify_query.get_dimension_data(**query_data)


class PrometheusTimeSeriesDataSource(DataSource):
    data_source_label = "prometheus"
    data_type_label = "time_series"
    metrics = []
    time_field = "time"

    @classmethod
    def init_by_query_config(cls, query_config: dict, *args, bk_biz_id: int, **kwargs):
        if bk_biz_id is None:
            raise ValueError("bk_biz_id can not be empty")

        return cls(
            bk_tenant_id=bk_biz_id_to_bk_tenant_id(bk_biz_id),
            bk_biz_id=bk_biz_id,
            promql=query_config["promql"],
            interval=query_config["agg_interval"],
            alias=query_config.get("alias", ""),
            filter_dict=query_config.get("filter_dict"),
        )

    def __init__(
        self,
        bk_biz_id: int,
        promql: str,
        interval: int,
        filter_dict: dict = None,
        alias: str = "",
        query_output_config: dict = None,
        *args,
        **kwargs,
    ):
        self.bk_biz_id = bk_biz_id
        self.promql = promql
        self.interval = interval
        self.alias = alias
        self.filter_dict = filter_dict or {}
        # 命名输出配置（expression 已翻译为完整 PromQL），透传给 /query/ts/promql
        self.query_output_config = query_output_config
        # 命名输出查询是否部分失败，由 UnifyQuery 汇总到顶层 is_partial
        self.is_partial = False
        super().__init__()

    @staticmethod
    def filter_dict_to_promql_match(filter_dict: dict) -> str:
        """
        将filter_dict转换为promql的match表达式
        @param filter_dict: 过滤条件
        @return: match表达式
        """
        match = ""
        if not filter_dict:
            return match

        filter_items = [filter_dict]
        match_items = []
        while len(filter_items) > 0:
            item = filter_items.pop()
            for key, value in item.items():
                if isinstance(value, dict):
                    filter_items.append(value)
                elif isinstance(value, str):
                    match_items.append(f"{key}={repr(value)}")
        if match_items:
            match = f"{{{','.join(match_items)}}}"
        return match

    def _execute_promql(self, start_time: int, end_time: int) -> tuple[dict, int]:
        """执行 PromQL 查询，返回 (原始响应, 对齐后的结束时间毫秒)。"""
        start_time = time_interval_align(start_time // 1000, self.interval)
        end_time = time_interval_align(end_time // 1000, self.interval)

        match = self.filter_dict_to_promql_match(self.filter_dict)
        params = dict(
            bk_biz_ids=[self.bk_biz_id],
            promql=self.promql,
            match=match,
            start=start_time,
            end=end_time,
            step=f"{self.interval}s",
            timezone=timezone.get_current_timezone_name(),
        )

        # 命名输出：将 response_contract / legacy_output_ref / output_list 透传给 UQ
        if self.query_output_config:
            params.update(self.query_output_config)

        data = api.unify_query.query_data_by_promql(**params)
        return data, end_time * 1000

    def query_data(self, start_time: int, end_time: int, *args, **kwargs) -> list:
        from bkmonitor.data_source.unify_query.query import UnifyQuery

        data, end_time_ms = self._execute_promql(start_time, end_time)

        # 无命名输出配置：走普通解析
        if not self.query_output_config:
            return UnifyQuery.process_unify_query_data({}, data, end_time=end_time_ms)

        # 命名输出：UQ /query/ts/promql 支持后，响应带 contract_version + outputs，
        # 复用 UnifyQuery.process_named_outputs_data 解析；若 UQ 未升级（无 contract_version），
        # 降级为普通解析并标记命名输出 UNSUPPORTED，避免检测失败。
        from bkmonitor.data_source.unify_query.constants import REF_VALUES_RESERVED_FIELD

        legacy_output_ref = self.query_output_config["legacy_output_ref"]
        params = {"query_list": [{"reference_name": legacy_output_ref}], "legacy_output_ref": legacy_output_ref}

        if "contract_version" in data:
            records, is_partial, _ = UnifyQuery.process_named_outputs_data(params, data, end_time=end_time_ms)
            self.is_partial = is_partial
            return records

        records = UnifyQuery.process_unify_query_data(params, data, end_time=end_time_ms)
        self.is_partial = bool(data.get("is_partial", False))
        state = "PARTIAL" if self.is_partial else "SUCCESS"
        for record in records:
            ref_values = {
                output["reference_name"]: {"state": "UNSUPPORTED"} for output in self.query_output_config["output_list"]
            }
            ref_values[legacy_output_ref] = {"value": record.get("_result_"), "state": state}
            record[REF_VALUES_RESERVED_FIELD] = ref_values
        return records

    def query_data_with_stat(self, start_time: int, end_time: int, *args, **kwargs) -> tuple[list, dict]:
        from bkmonitor.data_source.unify_query.query import UnifyQuery

        data, end_time_ms = self._execute_promql(start_time, end_time)

        # 无命名输出配置：走普通解析
        if not self.query_output_config:
            # 先提取 stat 再处理 data，因为 process_unify_query_data 会消费 series 内容
            series_stat = UnifyQuery.process_unify_query_series_stat({}, data)
            records = UnifyQuery.process_unify_query_data({}, data, end_time=end_time_ms)
            return records, series_stat

        # 命名输出：UQ /query/ts/promql 支持后，响应带 contract_version + outputs，
        # 复用 UnifyQuery.process_named_outputs_data 解析；若 UQ 未升级（无 contract_version），
        # 降级为普通解析并标记命名输出 UNSUPPORTED，避免检测失败。
        from bkmonitor.data_source.unify_query.constants import REF_VALUES_RESERVED_FIELD

        legacy_output_ref = self.query_output_config["legacy_output_ref"]
        params = {"query_list": [{"reference_name": legacy_output_ref}], "legacy_output_ref": legacy_output_ref}

        if "contract_version" in data:
            records, is_partial, series_stat = UnifyQuery.process_named_outputs_data(params, data, end_time=end_time_ms)
            self.is_partial = is_partial
            return records, series_stat

        series_stat = UnifyQuery.process_unify_query_series_stat(params, data)
        records = UnifyQuery.process_unify_query_data(params, data, end_time=end_time_ms)
        self.is_partial = bool(data.get("is_partial", False))
        state = "PARTIAL" if self.is_partial else "SUCCESS"
        for record in records:
            ref_values = {
                output["reference_name"]: {"state": "UNSUPPORTED"} for output in self.query_output_config["output_list"]
            }
            ref_values[legacy_output_ref] = {"value": record.get("_result_"), "state": state}
            record[REF_VALUES_RESERVED_FIELD] = ref_values
        return records, series_stat


class TimeSeriesDataSource(DataSource):
    data_source_label = ""
    data_type_label = ""

    DEFAULT_TIME_FIELD = "time"

    def rollback_query(self):
        pass

    def switch_unify_query(self, bk_biz_id):
        raise NotImplementedError("Not implemented yet")

    @classmethod
    def init_by_query_config(cls, query_config: dict, *args, bk_biz_id: int, name="", **kwargs):
        """
        根据查询配置实例化
        """
        # 过滤空维度
        agg_dimension = [dimension for dimension in query_config.get("agg_dimension", []) if dimension]
        agg_method = query_config.get("agg_method", "COUNT")

        # 指标设置
        metrics = []
        if query_config.get("metric_field"):
            alias = query_config.get("alias") or query_config["metric_field"]
            metrics.append({"field": query_config["metric_field"], "method": agg_method, "alias": alias})
        else:
            alias = query_config.get("alias") or "alias"
            metrics.append({"field": "_index", "method": "COUNT", "alias": alias})

        for extend_metric_field in query_config.get("values", []):
            if "data_flow_id" in query_config and extend_metric_field in [
                "extra_info",
                "predict",
                "cluster",
                "upper_bound",
                "lower_bound",
            ]:
                # !!! 特殊逻辑 重要提示 !!!
                # 如果查询配置是智能异常检测的，且查询字段为 extra_info 或者 predict，则不进行聚合
                # 因为它们是一个字符串，聚合之后会变成空字符串
                # 由于离群检测算法的使用，需要对cluster字段使用GROUP_CONCAT
                if extend_metric_field == "cluster":
                    metrics.append({"field": extend_metric_field, "method": "GROUP_CONCAT"})
                else:
                    metrics.append({"field": extend_metric_field, "method": ""})
            else:
                metrics.append({"field": extend_metric_field, "method": agg_method})

        time_field = query_config.get("time_field")
        index_set_id = query_config.get("index_set_id")

        return cls(
            bk_tenant_id=kwargs.get("bk_tenant_id") or bk_biz_id_to_bk_tenant_id(bk_biz_id),
            name=name,
            table=query_config.get("result_table_id", ""),
            metrics=metrics,
            interval=query_config.get("agg_interval", 60),
            group_by=agg_dimension,
            where=query_config.get("agg_condition", []),
            time_field=time_field,
            index_set_id=index_set_id,
            query_string=query_config.get("query_string", ""),
            bk_biz_id=bk_biz_id,
            functions=query_config.get("functions", {}),
            data_label=query_config.get("data_label", ""),
        )

    def _parse_function_params(self) -> tuple[dict, list[dict]]:
        """
        函数参数转换为查询配置
        """
        time_aggregation = {}
        functions = []
        for function_params in self.functions:
            name = function_params["id"]
            params = {param["id"]: param["value"] for param in function_params["params"]}

            # 单独处理子查询函数，减少代码改动影响面
            if name in SubQueryFunctions:
                function = SubQueryFunctions[name]
                config = {"method": function.id, "is_sub_query": True}
                for param in function.params:
                    if param.id not in params:
                        raise ParamRequiredError(func_name=name, param_name=param.id)
                    config[param.id] = params[param.id]

                functions.append(config)
                continue

            # 函数不支持在多指标计算中使用
            if name in ["top", "bottom"]:
                raise FunctionNotSupportedError(func_name=name)

            # 函数不存在
            if name not in Functions:
                raise FunctionNotFoundError(func_name=name)

            function = Functions[name]

            # 不能有多个时间函数
            if function.time_aggregation and time_aggregation:
                raise MultipleTimeAggregateFunctionError()

            # 转换为位置参数
            vargs_list = []
            # 时间窗口参数
            window = None
            for param in function.params:
                # 参数不存在
                if param.id not in params:
                    raise ParamRequiredError(func_name=name, param_name=param.id)

                # 事件窗口参数特殊处理
                if function.time_aggregation and param.id == "window":
                    window = params[param.id]
                    continue

                value = params[param.id]

                # 参数类型转换
                if param.type == "int":
                    value = int(value)
                elif param.type == "float":
                    value = float(value)

                vargs_list.append(value)

            config = {"vargs_list": vargs_list}
            # 判断是否是时间聚合函数
            if function.time_aggregation:
                time_aggregation = config
                config["function"] = function.id
                if window is not None:
                    config["window"] = window
            else:
                functions.append(config)
                config["method"] = function.id

            # position参数
            if function.position:
                config["position"] = function.position
            else:
                config["position"] = 0

            # 是否是维度聚合函数
            if function.with_dimensions:
                config["dimensions"] = self.group_by

            # 分位数计算必须存在le维度
            if function.name == "histogram_quantile" and "le" not in self.group_by:
                raise ParamRequiredError(func_name=name, param_name="le")

        return time_aggregation, functions

    def to_unify_query_config(self) -> list[dict]:
        """
        生成统一查询配置
        """
        # 查询条件格式转换，融合filter_dic和条件语句
        conditions = {"field_list": [], "condition_list": []}
        operator_mapping = {
            "reg": "req",
            "nreg": "nreq",
            "include": "req",
            "exclude": "nreq",
            "eq": "contains",
            "neq": "ncontains",
        }
        for condition in _filter_dict_to_conditions(self.filter_dict, self.where):
            if conditions["field_list"]:
                conditions["condition_list"].append(condition.get("condition", "and"))

            value = condition["value"] if isinstance(condition["value"], list) else [condition["value"]]
            value = [str(v) for v in value]
            operator = operator_mapping.get(condition["method"], condition["method"])
            if operator in ["include", "exclude"]:
                value = [re.escape(v) for v in value]
            conditions["field_list"].append({"field_name": condition["key"], "value": value, "op": operator})
        for con in conditions["field_list"]:
            if None in con["value"]:
                con["value"].remove(None)
                con["value"].append("")

        query_list = []
        for metric in self.metrics:
            if self.data_source_label == DataSourceLabel.BK_DATA:
                # 计算平台表名大小写敏感
                table = self.table
            elif self.table == f"{APM_METRIC_DATA_LABEL}.__default__":
                # APM data_label 大小写敏感，且需要去掉 __default__ 前缀。
                table = APM_METRIC_DATA_LABEL
            else:
                table = self.table.lower()

            # 如果接入了数据平台，且是cmdb level表的查询，则需要去除后缀
            if settings.IS_ACCESS_BK_DATA and self.is_cmdb_level_query(
                where=self.where, filter_dict=self.filter_dict, group_by=self.group_by
            ):
                table, _, _ = table.partition("_cmdb_level")

            query: dict[str, Any] = {
                "table_id": self.data_label or table,
                "time_aggregation": {},
                "field_name": metric["field"],
                "reference_name": (metric.get("alias") or metric["field"]).lower(),
                "dimensions": self.group_by,
                "driver": "influxdb",
                "time_field": self.time_field,
                "conditions": conditions,
                "function": [],
                "offset": f"{abs(self.time_offset // 1000)}s" if self.time_shift else "",
                "offset_forward": self.time_offset > 0,
            }

            if metric.get("method") and metric["method"] != AGG_METHOD_REAL_TIME:
                # 归一化方法名（大小写/未解析占位符兜底，如 MAX_without_time / ${method}_without_time）
                method = normalize_metric_method(metric["method"])

                # 分位数method特殊处理
                cp_agg_method = CpAggMethods.get(method)
                if cp_agg_method:
                    query["time_aggregation"]["vargs_list"] = cp_agg_method.vargs_list
                    query["time_aggregation"]["position"] = cp_agg_method.position
                    method = cp_agg_method.method

                if method.lower() in AggMethods:
                    method_mapping = {"avg": "mean"}
                    method = AggMethods[method].method
                else:
                    method_mapping = {"avg": "mean", "count": "sum"}
                    query["time_aggregation"].update(
                        {
                            "function": f"{method}_over_time",
                            "window": f"{self.interval}s" if self.interval else "1h",
                        }
                    )

                time_aggregation_func = {"method": method_mapping.get(method, method), "dimensions": self.group_by}

                if query["time_aggregation"].get("vargs_list"):
                    time_aggregation_func["vargs_list"] = query["time_aggregation"]["vargs_list"]

                query["function"].append(time_aggregation_func)

            # 解析函数参数
            time_aggregation, functions = self._parse_function_params()
            if time_aggregation:
                query["time_aggregation"].update(time_aggregation)
            query["function"].extend(functions)

            query["keep_columns"] = ["_time", query["reference_name"], *self.group_by]
            query_list.append(query)
        return query_list

    def _is_system_disk(self):
        return (
            self.table == settings.FILE_SYSTEM_TYPE_RT_ID
            and self.data_source_label == DataSourceLabel.BK_MONITOR_COLLECTOR
            and self.data_type_label == DataTypeLabel.TIME_SERIES
        )

    def _is_system_net(self):
        return (
            self.table == settings.SYSTEM_NET_GROUP_RT_ID
            and self.data_source_label == DataSourceLabel.BK_MONITOR_COLLECTOR
            and self.data_type_label == DataTypeLabel.TIME_SERIES
        )

    def __init__(
        self,
        *args,
        table,
        metrics: list = None,
        interval: int = 0,
        where: list = None,
        filter_dict: dict = None,
        group_by: list[str] = None,
        order_by: list[str] = None,
        time_field: str = None,
        index_set_id: int = None,
        query_string: str = "",
        data_label: str = "",
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.data_label = data_label
        self.table = table
        self.metrics = metrics or []
        self.interval = interval
        self.where = where or []
        self.filter_dict = filter_dict or {}
        self.group_by = group_by or []
        self.time_field = time_field or self.DEFAULT_TIME_FIELD
        self.index_set_id = index_set_id
        self.query_string = query_string
        self.order_by = order_by or [f"{self.time_field} desc"]

        # 过滤空维度
        self.group_by = [d for d in self.group_by if d]
        self._update_params_by_advance_method()

    def query_data(
        self,
        start_time: int = None,
        end_time: int = None,
        limit: int | None = settings.SQL_MAX_LIMIT,
        slimit: int | None = None,
        *args,
        **kwargs,
    ) -> list:
        filter_dict = self.filter_dict.copy()
        if self._is_system_disk():
            filter_dict[f"{settings.FILE_SYSTEM_TYPE_FIELD_NAME}__neq"] = settings.FILE_SYSTEM_TYPE_IGNORE
        elif self._is_system_net():
            value = [condition["sql_statement"] for condition in settings.ETH_FILTER_CONDITION_LIST]
            filter_dict[f"{settings.SYSTEM_NET_GROUP_FIELD_NAME}__neq"] = value

        if start_time:
            start_time = start_time + self.time_offset
        if end_time:
            end_time = end_time + self.time_offset

        q = self._get_queryset(
            bk_tenant_id=self.bk_tenant_id,
            metrics=self.metrics,
            table=self.table,
            index_set_id=self.index_set_id,
            query_string=self.query_string,
            agg_condition=self.where,
            group_by=self.group_by,
            interval=self.interval,
            where=filter_dict,
            time_field=self.time_field,
            order_by=self.order_by,
            limit=limit,
            slimit=slimit,
            start_time=start_time,
            end_time=end_time,
        )

        records = q.raw_data
        records = self._format_time_series_records(records)
        return self._filter_by_advance_method(records)

    def query_dimensions(
        self,
        dimension_field: str,
        start_time: int = None,
        end_time: int = None,
        limit: int | None = None,
        slimit: int | None = None,
        *args,
        **kwargs,
    ) -> list:
        if isinstance(dimension_field, list):
            dimension_field = dimension_field[0]

        q = self._get_queryset(
            bk_tenant_id=self.bk_tenant_id,
            metrics=self.metrics[:1],
            table=self.table,
            query_string=self.query_string,
            index_set_id=self.index_set_id,
            agg_condition=self.where,
            group_by=[dimension_field],
            where=self.filter_dict,
            limit=limit,
            slimit=slimit,
            time_field=self.time_field,
            order_by=self.order_by,
            start_time=start_time,
            end_time=end_time,
            interval=kwargs.get("interval"),
        )
        records = self._filter_by_advance_method(q.raw_data)
        return [record[dimension_field.strip("`")] for record in records]

    @property
    def metric_display(self):
        field = self.name or self.metrics[0]["field"]
        method = self.metrics[0].get("method", "").lower()
        if method and method != AGG_METHOD_REAL_TIME:
            return f"{method}({field})"
        else:
            return field


class BkMonitorTimeSeriesDataSource(TimeSeriesDataSource):
    """
    监控采集时序型数据源
    """

    data_source_label = DataSourceLabel.BK_MONITOR_COLLECTOR
    data_type_label = DataTypeLabel.TIME_SERIES
    query_dimensions = InfluxdbDimensionFetcher.query_dimensions

    ADVANCE_CONDITION_METHOD = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if settings.IS_ACCESS_BK_DATA and self.is_cmdb_level_query(
            where=self.where, filter_dict=self.filter_dict, group_by=self.group_by
        ):
            self.time_field = BkdataTimeSeriesDataSource.DEFAULT_TIME_FIELD
            self.order_by = [f"{self.time_field} desc"]

    @classmethod
    def is_cmdb_level_query(cls, where: list = None, filter_dict: dict = None, group_by: list[str] = None):
        where = where or []
        filter_dict = filter_dict or {}
        group_by = group_by or []

        fields = set()
        # 解析filter_dict，取出实际的过滤字段
        for key, value in filter_dict.items():
            if not value:
                continue

            if isinstance(value, dict):
                value = [value]

            # 如果值是字典类型，则取字典字段作为key
            if isinstance(value, list) and isinstance(value[0], dict):
                for v in value:
                    if not isinstance(v, dict):
                        continue
                    fields.update(v)
            else:
                fields.add(key)

        fields.update(condition["key"] for condition in where)
        fields.update(group_by)
        # 只要字段中包含有bk_obj_id 或者 bk_inst_id则转到计算平台查询
        return fields & set(SPLIT_DIMENSIONS)

    @classmethod
    def _get_queryset(
        cls,
        *,
        bk_tenant_id: str | None = None,
        table: str | None = None,
        agg_condition: list | None = None,
        where: dict | None = None,
        group_by: list[str] | None = None,
        **kwargs,
    ):
        if settings.IS_ACCESS_BK_DATA and cls.is_cmdb_level_query(
            where=agg_condition, filter_dict=where, group_by=group_by
        ):
            # ！！！cmdb level 数据查询路由逻辑！！！
            # 通过 is_cmdb_level_query 判定是否查询cmdb 层级表（和unify-query）判定逻辑保持一致
            # 如果是层级表查询，则转到计算平台查询
            # 将_cmdb_level 替换成去掉， 再转换成 bk_data 的结果表，直接使用 bk_sql 进行查询
            # 后续次逻辑去掉。直接将结果表传递给unify-query即可。
            # 在UnifyQuery.use_unify_query判定中，如果是cmdb-level查询，并且在白名单(settings.BKDATA_CMDB_LEVEL_TABLES)里
            # 会走到这个逻辑

            raw_table, _, _ = table.partition("_cmdb_level")
            replace_table_id = to_bk_data_rt_id(raw_table, settings.BK_DATA_CMDB_SPLIT_TABLE_SUFFIX)
            return BkdataTimeSeriesDataSource._get_queryset(
                bk_tenant_id=bk_tenant_id,
                table=replace_table_id,
                agg_condition=agg_condition,
                where=where,
                group_by=group_by,
                **kwargs,
            )

        return super()._get_queryset(
            bk_tenant_id=bk_tenant_id,
            table=table,
            agg_condition=agg_condition,
            where=where,
            group_by=group_by,
            **kwargs,
        )


class BkdataTimeSeriesDataSource(TimeSeriesDataSource):
    """
    计算平台时序型数据源
    """

    data_source_label = DataSourceLabel.BK_DATA
    data_type_label = DataTypeLabel.TIME_SERIES

    DEFAULT_TIME_FIELD = "dtEventTimeStamp"

    def switch_unify_query(self, bk_biz_id):
        def _check(bk_biz_id):
            # __init__ 之前的会有该判定被调用， 此时属性还未被赋值
            # 0. web服务统一走unify-query
            if settings.ROLE == "web":
                return True
            # 1. 如果使用了查询函数，会走统一查询模块
            if getattr(self, "functions", []):
                return True
            # 2. 不支持一次查询多个指标，使用 bksql
            # 当 metrics 有多个时，表示特殊逻辑
            if len(getattr(self, "metrics", [])) > 1:
                return False
            # 3. 灰度状态： 灰度业务列表不包含0业务表示灰度中
            grayscale = 0 not in settings.BKDATA_USE_UNIFY_QUERY_GRAY_BIZ_LIST
            if grayscale:
                # 3.1 灰度数据源基于业务进行灰度
                return bk_biz_id in settings.BKDATA_USE_UNIFY_QUERY_GRAY_BIZ_LIST
            # 4. 不灰度就是全量(灰度列表包含 0 业务)
            return True

        self._using_unify_query = _check(bk_biz_id)
        if self._using_unify_query:
            if getattr(self, "_advance_where", []):
                # 使用unify-query，不处理高级条件
                self.ADVANCE_CONDITION_METHOD = []
                self.where = self._advance_where
                self._advance_where = []
        else:
            if hasattr(self, "_advance_where"):
                # 实例初始化完成后的判定，需要重新处理高级条件
                self.rollback_query()

        return self._using_unify_query

    def rollback_query(self):
        # 回退 bksql, 高级过滤转换。
        self.ADVANCE_CONDITION_METHOD = AdvanceConditionMethod
        if self._advance_where:
            # 已经处理过高级条件，不重复处理
            return
        self._update_params_by_advance_method()

    def __init__(self, *args, **kwargs):
        # datasource初始化部分基于 init_by_query_config， 部分是直接初始化
        # 风险： 初始化参数中可能不存在业务id信息
        bk_biz_id = kwargs.get("bk_biz_id")
        if bk_biz_id and self.switch_unify_query(bk_biz_id):
            # 当计算平台查询走unify-query的时候，不额外处理高级过滤方法
            # 影响函数： _update_params_by_advance_method
            self.ADVANCE_CONDITION_METHOD = []
        super().__init__(*args, **kwargs)

        # 对用户的请求进行鉴权
        if bk_biz_id:
            table_prefix = re.match(r"^(\d*)", self.table).groups()[0]
            if not table_prefix or table_prefix == str(settings.BK_DATA_BK_BIZ_ID):
                # 目标表前缀没有业务信息，或者前缀业务属于监控平台对接计算平台的业务，则不需要鉴权
                return
            if table_prefix != str(bk_biz_id):
                if bk_biz_id < 0:
                    space_uid = SpaceApi.get_space_detail(bk_biz_id=bk_biz_id).space_uid
                    target_space = SpaceApi.get_related_space(space_uid, SpaceTypeEnum.BKCC.value)
                    if target_space and str(target_space.bk_biz_id) == table_prefix:
                        return
                logger.error(f"用户请求bkdata数据源无权限(result_table_id:{self.table}, 业务id: {bk_biz_id})")
                raise PermissionDeniedError(action_name=bk_biz_id)

    def to_unify_query_config(self) -> list[dict]:
        # unify 定义 bkdata 查询配置制定data_source字段
        query_list = super().to_unify_query_config()
        for query in query_list:
            query["data_source"] = "bkdata"
        return query_list

    @classmethod
    def _get_queryset(cls, *, bk_tenant_id: str | None = None, metrics: list[dict] = None, **kwargs):
        # 计算平台查询的指标使用反引号，避免与关键字冲突
        metrics = copy.deepcopy(metrics)
        for metric in metrics:
            if not metric["field"].startswith("`"):
                metric["field"] = f"`{metric['field']}`"

            if metric.get("alias") and not metric["alias"].startswith("`"):
                metric["alias"] = f"`{metric['alias']}`"

        return super()._get_queryset(bk_tenant_id=bk_tenant_id, metrics=metrics, **kwargs)

    @classmethod
    def _get_time_field(cls, interval):
        if not interval:
            return
        if interval < 60:
            raise Exception(_("计算平台聚合周期不能低于一分钟"))
        return f"minute{interval // 60}"

    def _format_time_series_records(self, records: list[dict]):
        """
        数据标准化
        """
        # bkdata 数据源返回字段多了(minuteX)字段, 一并去除
        records = super()._format_time_series_records(records)
        minute_field = self._get_time_field(self.interval)
        for record in records:
            record.pop(minute_field, None)
        return records

    def query_dimensions(
        self,
        dimension_field: str,
        start_time: int = None,
        end_time: int = None,
        limit: int | None = None,
        slimit: int | None = None,
        *args,
        **kwargs,
    ) -> list:
        if not isinstance(dimension_field, list):
            dimension_field = [dimension_field]
        dimension_field = [dmf if dmf.startswith("`") else f"`{dmf}`" for dmf in dimension_field]
        self.rollback_query()
        return super().query_dimensions(
            dimension_field=dimension_field,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            slimit=slimit,
            *args,
            **kwargs,
        )


class CustomTimeSeriesDataSource(TimeSeriesDataSource):
    """
    自定义时序型数据源
    """

    data_source_label = DataSourceLabel.CUSTOM
    data_type_label = DataTypeLabel.TIME_SERIES
    query_dimensions = InfluxdbDimensionFetcher.query_dimensions
    ADVANCE_CONDITION_METHOD = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


class BaseBkMonitorLogDataSource(DataSource, ABC):
    supports_unify_query_dimensions: bool = True

    RESERVED_FIELDS: list[str] = ["_after_key_"]
    INNER_DIMENSIONS: list[str] = []
    # 加上 dimensions. 前缀之后才从下推条件里去掉。日志检索不加前缀，顶层 bk_collect_config_id 仍会下推。
    DROPPED_WHERE_KEY = "dimensions.bk_collect_config_id"
    DISTINCT_METHODS: set[str] = {"AVG", "SUM", "COUNT"}

    EXTRA_DISTINCT_FIELD: str | None = None
    EXTRA_AGG_DIMENSIONS: list[str] = []

    # 对象字段分隔符
    OBJECT_FIELD_SEPERATOR: str = "."

    # 查询操作符映射关系：监控 -> UnifyQuery
    OPERATOR_MAPPING: dict[str, str] = {
        "reg": "req",
        "nreg": "nreq",
        "neq": "ne",
        "exists": "existed",
        "nexists": "nexisted",
        "include": "contains",
        "exclude": "ncontains",
        "gt": "gt",
        "lt": "lt",
        "gte": "gte",
        "lte": "lte",
        "wildcard": "wildcard",
        "nwildcard": "nwildcard",
        # 日志数据源操作符映射
        # 背景：监控日志两个平台的操作符不一致，导致跳转告警场景存入了很多特殊操作符。
        # all contains match phrase & all not contains match phrase 表示全匹配，比较特殊，手动迁移到 contains & ncontains
        "is one of": "eq",
        "is not one of": "ne",
        "contains match phrase": "contains",
        "not contains match phrase": "ncontains",
        "=": "eq",
        "!=": "ne",
        "is": "eq",
        "is not": "ne",
        ">": "gt",
        ">=": "gte",
        "<": "lt",
        "<=": "lte",
    }
    # 分位数聚合方法映射关系：监控 -> UnifyQuery
    PERCENTILES_AGG_TRANSLATE: dict[float, str] = {
        CpAggMethods["cp50"].vargs_list[0]: "50.0",
        CpAggMethods["cp90"].vargs_list[0]: "90.0",
        CpAggMethods["cp95"].vargs_list[0]: "95.0",
        CpAggMethods["cp99"].vargs_list[0]: "99.0",
    }

    # 聚合函数映射，背景：UnifyQuery / SaaS 对去重、求和等函数名定义可能不一致，此处统一映射为 UnifyQuery 所支持的函数
    FUNC_METHOD_MAPPING: dict[str, str] = {"distinct": "cardinality"}

    # 默认展示字段
    DEFAULT_SELECT: list[str] = []

    def __init__(
        self,
        *,
        table,
        metrics: list[dict] = None,
        interval: int = 0,
        where: list = None,
        filter_dict: dict = None,
        query_string: str = "",
        nested_paths: list[str] = None,
        group_by: list[str] = None,
        order_by: list[str] = None,
        time_field: str = None,
        index_set_id: int = None,
        topo_nodes: dict[str, list] = None,
        select: list[str] = None,
        distinct: str | None = None,
        use_full_index_names: bool = False,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.metrics = metrics or []
        self.table = table
        self.interval = interval
        self.where = where or []
        self.filter_dict = filter_dict or {}
        self.query_string = query_string
        self.nested_paths = nested_paths
        self.group_by = group_by or []
        self.time_field = time_field or self.DEFAULT_TIME_FIELD
        self.index_set_id = index_set_id
        self.order_by = order_by or [f"{self.time_field} desc"]
        self.select = select or self.DEFAULT_SELECT
        self.distinct = distinct
        # 是否使用索引全名进行检索
        self.use_full_index_names = use_full_index_names

        # 过滤空维度
        self.group_by = [d for d in self.group_by if d]

        # 如果维度中包含实例，则不按节点聚合
        if {"bk_target_ip", "bk_target_service_instance_id"} & set(self.group_by):
            topo_nodes = {}
        self.topo_nodes = topo_nodes or {}

        # 是否进行时间聚合
        self.is_time_agg: bool = kwargs.get("is_time_agg", True)
        # 是否按时间对齐，不对齐将返回最后一个周期（数据点）的实时数据。
        self.time_alignment: bool = kwargs.get("time_alignment", True)
        self.reference_name: str = kwargs.get("reference_name") or "a"

        bk_biz_id: int = kwargs.get("bk_biz_id", 0)
        if self.ADVANCE_CONDITION_METHOD and not self.switch_unify_query(bk_biz_id):
            # 没有切换 UnifyQuery 场景下，需要处理高级条件。
            self._update_params_by_advance_method()

    @abstractmethod
    def _fetch_black_list(self) -> list[str | int]:
        raise NotImplementedError

    @abstractmethod
    def _get_unify_query_table(self) -> str:
        raise NotImplementedError

    @abstractmethod
    def process_unify_query_data(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def process_unify_query_log(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        raise NotImplementedError

    def switch_unify_query(self, bk_biz_id: int) -> bool:
        for ordering in self.order_by or []:
            # _value 是内置的聚合排序（TopK）关键字，仅 UnifyQuery 支持。
            field: str = ordering.split(maxsplit=1)[0]
            if field == "_value":
                return True

        # query_string 可能存在 nested 场景，仅 UnifyQuery 支持。
        if self.query_string and self.query_string != "*":
            return True

        # 如果业务在黑名单中，则不使用 UnifyQuery。
        black_list: list[str | int] = self._fetch_black_list()
        if "*" in black_list:
            # * 在黑名单中，则不使用 UnifyQuery
            return False
        return bk_biz_id not in black_list and str(bk_biz_id) not in black_list

    def _get_unify_query_string(self) -> str:
        return self.query_string or "*"

    def to_unify_query_config(self) -> list[dict]:
        group_by: list[str] = self._get_group_by()
        base_query: dict[str, Any] = {
            "driver": "influxdb",
            # UnifyQuery 数据源字段，目前没有 custom 来表示自定义事件，故统一用：
            # bkapm 代表监控侧的数据源（事件、Trace），bklog 代表日志数据源。
            "data_source": self._get_datasource(),
            "table_id": self._get_unify_query_table(),
            "reference_name": "",
            "field_name": "",
            "time_field": self.time_field,
            "dimensions": group_by,
            "query_string": self._get_unify_query_string(),
            "conditions": self._get_conditions(),
            "function": [],
            "time_aggregation": {},
            "keep_columns": [],
            "order_by": [],
        }

        query_list: list[dict[str, Any]] = []
        for metric in self.metrics:
            query: dict[str, Any] = copy.deepcopy(base_query)
            method: str = metric["method"].lower()
            # 非时间聚合，直接使用传入的方法
            func_method: str = method
            if self.is_time_agg and self.time_alignment and method == "count":
                # 时间聚合场景下且进行对齐的场景下，COUNT 外层需使用 SUM 进行聚合。
                func_method = "sum"
            function: dict[str, Any] = {
                "method": self.FUNC_METHOD_MAPPING.get(func_method, func_method),
                "dimensions": group_by,
            }
            if method in CpAggMethods:
                cp_agg_method = CpAggMethods[method]
                function["vargs_list"] = [float(self.PERCENTILES_AGG_TRANSLATE[CpAggMethods[method].vargs_list[0]])]
                function["method"] = "percentiles"
                query["time_aggregation"]["position"] = cp_agg_method.position
                query["time_aggregation"]["vargs_list"] = cp_agg_method.vargs_list

            query["function"].append(function)

            if self.is_time_agg:
                if self.time_alignment:
                    # 日志场景是根据 Log 条数统计，一条日志可以看成时序的一个点，即使用 Count 计算点数。
                    agg_func_name: str = f"{method}_over_time"
                    query["time_aggregation"].update({"function": agg_func_name, "window": f"{self.interval}s"})
                else:
                    # 非时间对齐场景，直接在查询函数里指定聚合周期，由对应的存储后端进行聚合，不走 Prom 引擎。
                    function["window"] = f"{self.interval}s"

            query["field_name"] = metric["field"]
            query["reference_name"] = (metric.get("alias") or metric["field"]).lower()

            if self.is_time_agg and self.time_alignment:
                time_aggregation, functions = _parse_function_params(self.functions, group_by)
                query["function"].extend(functions)
                if time_aggregation:
                    query["time_aggregation"].update(time_aggregation)

            query_list.append(query)

        if not query_list:
            query: dict[str, Any] = copy.deepcopy(base_query)
            query["reference_name"] = self.reference_name or "a"
            # distinct 表示根据某个字段进行折叠，仅返回折叠序最高的数据，通常用于数据整行去重，例如 Trace 列表场景。
            # 为什么需要折叠？相对于聚合来说，支持分页、排序，并且查询效率更高，此外，Doris / ES 都支持类似语义。
            if self.distinct:
                query["collapse"] = {"field": self.distinct}

            # 原始数据保留字段
            for select_field in self.select:
                if "(" in select_field and ")" in select_field:
                    continue
                query["keep_columns"].append(select_field)

            query_list.append(query)

        return query_list

    def is_dimensions_field(self, field: str) -> bool:
        """
        判断是否需要补全dimensions前缀
        """
        return field not in self.INNER_DIMENSIONS and not field.startswith("dimensions")

    @classmethod
    def drops_where_key(cls, key: str) -> bool:
        """agg_condition 中的 key 经 _get_where 改写后是否会被丢掉。"""
        if cls.is_dimensions_field(cls, key):
            key = f"dimensions.{key}"
        return key == cls.DROPPED_WHERE_KEY

    @classmethod
    def _get_datasource(cls) -> str:
        return "bkapm"

    def _get_metrics(self):
        """
        metric字段处理
        """
        metrics = self.metrics.copy()
        methods = {metric.get("method", "").upper() for metric in self.metrics}
        if methods & self.DISTINCT_METHODS and self.EXTRA_DISTINCT_FIELD:
            metrics.append({"field": self.EXTRA_DISTINCT_FIELD, "method": "distinct", "alias": "distinct"})
        return metrics

    def _get_conditions(self) -> dict[str, list[Any]]:
        return _parse_conditions(self._get_filter_dict(), self._get_where(), self.OPERATOR_MAPPING)

    def _get_group_by(self, bk_obj_id: str = None) -> list:
        """
        聚合维度处理，判断是否需要按节点聚合
        """
        group_by = self.group_by[:]

        # 去除补全的特殊维度
        if "bk_obj_id" in group_by:
            group_by.remove("bk_obj_id")
        if "bk_inst_id" in group_by:
            group_by.remove("bk_inst_id")

        # 如果没有实例维度，则按节点聚合
        if not ({"bk_target_ip", "bk_target_service_instance_id"} & set(group_by)) and bk_obj_id:
            group_by.append(f"bk_{bk_obj_id}_id")

        # 维度补充dimensions.前缀
        return [
            f"dimensions.{dimension}" if self.is_dimensions_field(dimension) else dimension for dimension in group_by
        ]

    def _get_where(self):
        """
        非内置维度需要补充dimensions.
        """
        where = copy.deepcopy(self.where)
        for condition in where:
            if self.is_dimensions_field(condition["key"]):
                condition["key"] = f"dimensions.{condition['key']}"

        # 只去掉已经写成 dimensions.bk_collect_config_id 的条件。日志检索不加前缀，顶层字段名保持下推。
        return [condition for condition in where if condition["key"] != self.DROPPED_WHERE_KEY]

    def _add_dimension_prefix(self, filter_dict: dict) -> dict:
        """
        为filter_dict添加维度前缀
        """
        new_filter_dict = {}

        # 将bk_inst_id和bk_obj_id过滤条件调整真实的层级维度
        if "bk_inst_id" in filter_dict and "bk_obj_id" in filter_dict:
            new_filter_dict[f"dimensions.bk_{filter_dict['bk_obj_id']}_id"] = filter_dict["bk_inst_id"]

        for key, value in filter_dict.items():
            # 如果value是数组类型且其中为字典，则需要遍历每一个子value
            if isinstance(value, list | tuple) and value and isinstance(value[0], dict):
                new_filter_dict[key] = [self._add_dimension_prefix(v) for v in value]
                continue

            if key in ["bk_collect_config_id", "bk_inst_id", "bk_obj_id"]:
                continue

            # 如果是字典类型，则处理value中的key
            if isinstance(value, dict):
                new_filter_dict[key] = self._add_dimension_prefix(value)
                continue

            lookup = ""
            if "__" in key:
                key, lookup = key.rsplit("__", 2)

            if self.is_dimensions_field(key):
                key = f"dimensions.{key}"

            if lookup:
                key = f"{key}__{lookup}"

            new_filter_dict[key] = value
        return new_filter_dict

    def _get_filter_dict(self, bk_obj_id: str = None, bk_inst_ids: list = None) -> dict:
        """
        过滤条件按target过滤及添加dimensions.前缀
        """
        filter_dict = self.filter_dict.copy() if self.filter_dict else {}
        if bk_obj_id and bk_inst_ids:
            filter_dict[f"bk_{bk_obj_id}_id"] = bk_inst_ids

        return self._add_dimension_prefix(filter_dict)

    def _process_distinct_calculate_group_by(self, group_by: list[str]):
        if self.interval:
            # 聚合场景下才需要按时间字段去重复。
            group_by.append(self.time_field)

    def _distinct_calculate(self, group_by: list[str], records: list[dict]) -> list:
        """
        根据聚合方法和bk_module_id的重复数量计算实际的值
        """

        dimension_count: dict[tuple, int] = defaultdict(int)
        reserved_fields: dict[tuple, dict[str, Any]] = defaultdict(dict)
        metric_values: dict[tuple, dict[str, int | float]] = defaultdict(lambda: defaultdict(int))

        self._process_distinct_calculate_group_by(group_by)
        for record in records:
            key = tuple((dimension, record[dimension]) for dimension in group_by)
            dimension_count[key] += 1

            for field in self.RESERVED_FIELDS:
                if field in record:
                    reserved_fields[key][field] = record[field]

            for metric in self.metrics:
                method = metric.get("method", "")
                alias = metric.get("alias") or metric["field"]

                if method in ["COUNT", "SUM"]:
                    record[alias] /= record.get("distinct") or 1

                if method in self.DISTINCT_METHODS:
                    metric_values[key][alias] += record[alias] or 0
                else:
                    metric_values[key][alias] = record[alias] or 0

        # 平均值计算
        for metric in self.metrics:
            method = metric.get("method", "")
            alias = metric.get("alias") or metric["field"]

            if method != "AVG":
                continue

            for key, value in metric_values.items():
                value[alias] /= dimension_count[key]

        # 只保留需要的维度和指标
        deduplicated_records: list[dict] = []
        for key, value in metric_values.items():
            record = dict(key)
            record.update(value)
            record.update(reserved_fields.get(key, {}))
            deduplicated_records.append(record)

        return deduplicated_records

    @staticmethod
    def _remove_dimensions_prefix(data: list, bk_obj_id=None):
        """请求结果中去除dimensions.前缀"""
        result = []
        for record in data:
            new_record = {}
            for key, value in record.items():
                if key.startswith("dimensions."):
                    key = key[11:]

                if key == f"bk_{bk_obj_id}_id":
                    new_record["bk_obj_id"] = bk_obj_id
                    new_record["bk_inst_id"] = value
                else:
                    new_record[key] = value

            result.append(new_record)
        return result

    @staticmethod
    def _remove_dimension_prefix(dimension_field: str) -> str:
        if "." in dimension_field:
            dimension_field = dimension_field.split(".")[-1]
        return dimension_field

    def _add_builtin_dimensions(self, group_by: list[str]):
        for builtin_dimension in self.EXTRA_AGG_DIMENSIONS:
            if builtin_dimension not in group_by:
                group_by.append(builtin_dimension)

    def _process_data_queryset(self, queryset):
        # Q: 为什么执行 _process_log_queryset？
        # A: query_data 存在按时间聚合及非聚合（计算一段时间内的汇总数据）的场景，当 interval 不存在时，一样需要停用日期分桶。
        return self._process_log_queryset(queryset)

    def _process_log_queryset(self, queryset):
        if self.interval:
            return queryset
        # 原始日志查询场景，停用日期分桶。
        return queryset.dsl_date_histogram(False)

    @classmethod
    def handle_limit(cls, limit) -> int | None:
        return None

    def query_data(
        self,
        start_time: int = None,
        end_time: int = None,
        limit: int = None,
        search_after_key: dict[str, Any] | None = None,
        *args,
        **kwargs,
    ) -> list:
        metrics = self._get_metrics()
        where = self._get_where()

        if start_time:
            start_time = start_time + self.time_offset
        if end_time:
            end_time = end_time + self.time_offset

        topo_nodes = self.topo_nodes.copy()
        if not topo_nodes:
            topo_nodes[""] = []

        records = []
        for bk_obj_id, bk_inst_ids in topo_nodes.items():
            group_by = self._get_group_by(bk_obj_id)
            self._add_builtin_dimensions(group_by)

            q = self._get_queryset(
                bk_tenant_id=self.bk_tenant_id,
                metrics=metrics,
                table=self.table,
                agg_condition=where,
                group_by=group_by,
                order_by=self.order_by,
                interval=self.interval,
                where=self._get_filter_dict(bk_obj_id, bk_inst_ids),
                limit=self.handle_limit(limit),
                time_field=self.time_field,
                index_set_id=self.index_set_id,
                start_time=start_time,
                end_time=end_time,
                query_string=self.query_string,
                nested_paths=self.nested_paths,
                use_full_index_names=self.use_full_index_names,
            ).dsl_search_after(search_after_key)
            q = self._process_data_queryset(q)

            data = self._distinct_calculate(self._get_group_by(bk_obj_id), q.raw_data)
            data = self._remove_dimensions_prefix(data, bk_obj_id)

            records.extend(data)

        records = self._filter_by_advance_method(records)
        records = self._format_time_series_records(records)
        return records[:limit]

    def query_dimensions(
        self,
        dimension_field: str,
        start_time: int = None,
        end_time: int = None,
        limit: int = None,
        *args,
        **kwargs,
    ) -> list:
        if isinstance(dimension_field, list):
            dimension_field = dimension_field[0]

        if self.is_dimensions_field(dimension_field):
            dimension_field = f"dimensions.{dimension_field}"

        q = self._get_queryset(
            bk_tenant_id=self.bk_tenant_id,
            metrics=self.metrics[:1],
            table=self.table,
            agg_condition=self._get_where(),
            group_by=[dimension_field],
            where=self._get_filter_dict(),
            limit=limit,
            time_field=self.time_field,
            index_set_id=self.index_set_id,
            start_time=start_time,
            end_time=end_time,
            query_string=self.query_string,
            nested_paths=self.nested_paths,
            interval=kwargs.get("interval"),
            use_full_index_names=self.use_full_index_names,
        )

        records = self._remove_dimensions_prefix(q.raw_data)
        records = self._filter_by_advance_method(records)
        dimension_field: str = self._remove_dimension_prefix(dimension_field)
        return [record[dimension_field] for record in records][:limit]

    def query_log(
        self, start_time: int = None, end_time: int = None, limit: int = None, offset: int = None, *args, **kwargs
    ) -> tuple[list, int]:
        q = self._get_queryset(
            bk_tenant_id=self.bk_tenant_id,
            table=self.table,
            select=self.select,
            agg_condition=self._get_where(),
            where=self._get_filter_dict(),
            limit=limit,
            offset=offset,
            order_by=self.order_by,
            time_field=self.time_field,
            index_set_id=self.index_set_id,
            distinct=self.distinct,
            start_time=start_time,
            end_time=end_time,
            query_string=self.query_string,
            nested_paths=self.nested_paths,
            use_full_index_names=self.use_full_index_names,
        )
        q = self._process_log_queryset(q)

        data = q.original_data
        total = data["hits"]["total"]
        if isinstance(total, dict):
            total = total["value"]

        result = [record["_source"] for record in data["hits"]["hits"][:limit]]
        return result, total


class LogSearchTimeSeriesDataSource(BaseBkMonitorLogDataSource):
    """
    日志时序型数据源
    """

    data_source_label = DataSourceLabel.BK_LOG_SEARCH
    data_type_label = DataTypeLabel.TIME_SERIES

    DEFAULT_TIME_FIELD = "dtEventTimeStamp"

    EXTRA_DISTINCT_FIELD = None
    EXTRA_AGG_DIMENSIONS = []

    WILDCARD_PATTERN: str = "*"
    QUERY_SPECIAL_REGEX = re.compile(r"[+\-=&|><!(){}\[\]^\"~*?:/]|AND|OR|TO|NOT")

    # 用于灰度对账的临时黑名单列表（类成员变量），对账完成后会清空此列表以恢复正常逻辑。
    LOG_UNIFY_QUERY_BLACK_BIZ_LIST: list[int] | None = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # 条件方法替换
        condition_mapping = {
            "eq": "is one of",
            "neq": "is not one of",
        }
        for condition in self.where:
            if condition["method"] in condition_mapping:
                condition["_origin_method"] = condition["method"]
                condition["method"] = condition_mapping[condition["method"]]

    @classmethod
    def _fetch_black_list(cls) -> list[str | int]:
        # 仅用于命令行对账，线上环境恒定为 None。
        if cls.LOG_UNIFY_QUERY_BLACK_BIZ_LIST is not None:
            return cls.LOG_UNIFY_QUERY_BLACK_BIZ_LIST

        return settings.LOG_UNIFY_QUERY_BLACK_BIZ_LIST_ENV

    @classmethod
    def is_unify_query_black_biz(cls, bk_biz_id: int | None) -> bool:
        black_list: list[str | int] = cls._fetch_black_list()
        return bk_biz_id in black_list or str(bk_biz_id) in black_list

    def _get_unify_query_string(self) -> str:
        # 背景：没有切换 UnifyQuery 的场景直调日志平台 API，此处对其日志平台对 query_string 的处理逻辑。
        # Ref：https://github.com/TencentBlueKing/bk-monitor/blob/master/bklog/apps/log_esquery/esquery/builder/query_string_builder.py#L46
        query_string: str = html.unescape(self.query_string) if self.query_string else ""
        if query_string.strip() == "":
            return self.WILDCARD_PATTERN
        if self.QUERY_SPECIAL_REGEX.search(query_string):
            return query_string
        return f"{self.WILDCARD_PATTERN}{query_string}{self.WILDCARD_PATTERN}"

    def switch_unify_query(self, bk_biz_id: int) -> bool:
        # 如果数据源在 UnifyQueryDataSources 列表中，则使用 unify-query 查询
        if (self.data_source_label, self.data_type_label) in UnifyQueryDataSources:
            return True

        # 日志聚类场景，使用 unify-query 查询。
        if self._get_unify_query_table_suffix() == "_clustered":
            return True

        # 黑名单机制，命中的业务不使用 unify-query 查询，其他业务默认使用。
        return not self.is_unify_query_black_biz(bk_biz_id)

    @classmethod
    def _get_datasource(cls) -> str:
        return "bklog"

    def _get_unify_query_table_suffix(self) -> str:
        condition_fields: set[str] = {
            cond.get("field_name", "") for cond in self._get_conditions().get("field_list", [])
        }
        if any(field.startswith("__dist") for field in condition_fields) or "__dist_05" in (self.query_string or ""):
            return "_clustered"

        # 日志聚类小型化以 signature 为签名字段，仅在已注册聚类路由时改查聚类表，避免误伤同名业务字段。
        if (
            self.index_set_id
            and LOG_CLUSTERING_SIGNATURE_FIELD in condition_fields | set(self.group_by)
            and has_log_clustered_route(str(self.index_set_id))
        ):
            return "_clustered"
        return ""

    def _get_unify_query_table(self) -> str:
        """获取 unify-query 查询表名
        存在 __dist 聚类字段时，查询表名后缀为 _clustered，参考：
        https://github.com/TencentBlueKing/bk-monitor/blob/master/bklog/apps/log_esquery/serializers.py#L114-L125
        """
        suffix: str = self._get_unify_query_table_suffix()
        return f"bklog_index_set_{self.index_set_id}{suffix}"

    @classmethod
    def init_by_query_config(cls, query_config: dict, *args, bk_biz_id: int, name="", **kwargs):
        """
        根据查询配置实例化
        """
        # 过滤空维度
        agg_dimension = [dimension for dimension in query_config.get("agg_dimension", []) if dimension]
        agg_method = query_config.get("agg_method", "COUNT")

        # 指标设置
        metrics = []
        if query_config.get("metric_field"):
            alias = query_config.get("alias") or query_config["metric_field"]
            metrics.append({"field": query_config["metric_field"], "method": agg_method, "alias": alias})
        else:
            alias = query_config.get("alias") or "alias"
            metrics.append({"field": "_index", "method": "COUNT", "alias": alias})

        time_field = query_config.get("time_field")
        index_set_id = query_config.get("index_set_id")

        return cls(
            bk_tenant_id=kwargs.get("bk_tenant_id") or bk_biz_id_to_bk_tenant_id(bk_biz_id),
            name=name,
            table=query_config.get("result_table_id", ""),
            metrics=metrics,
            interval=query_config.get("agg_interval", 60),
            group_by=agg_dimension,
            where=query_config.get("agg_condition", []),
            time_field=time_field,
            index_set_id=index_set_id,
            query_string=query_config.get("query_string", ""),
            bk_biz_id=bk_biz_id,
            functions=query_config.get("functions", {}),
            data_label=query_config.get("data_label", ""),
        )

    def process_unify_query_data(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return records

    def process_unify_query_log(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        processed_records: list[dict[str, Any]] = []
        for record in records:
            processed_record: dict[str, Any] = {}
            for field, value in record.items():
                if field == "_meta":
                    # 排除无需返回的字段。
                    continue

                if self.OBJECT_FIELD_SEPERATOR not in field:
                    # 不包含分隔符，设置 kv 并提前返回。
                    processed_record[field] = value
                    continue

                current: dict[str, Any] = processed_record
                field_parts: list[str] = field.split(self.OBJECT_FIELD_SEPERATOR)
                for field_part in field_parts[:-1]:
                    if field_part not in current:
                        current[field_part] = {}
                    current = current[field_part]
                current[field_parts[-1]] = value

            processed_records.append(processed_record)

        return processed_records

    def is_dimensions_field(self, field: str) -> bool:
        """日志检索维度都是完整的，不需要补全"""
        return False

    @staticmethod
    def _remove_dimensions_prefix(data: list, bk_obj_id=None) -> list:
        return data

    @staticmethod
    def _remove_dimension_prefix(dimension_field: str) -> str:
        return dimension_field

    def _add_dimension_prefix(self, filter_dict: dict) -> dict:
        return filter_dict

    def query_data(
        self,
        start_time: int = None,
        end_time: int = None,
        *args,
        **kwargs,
    ) -> list:
        # 日志查询中limit仅能限制返回的原始日志数量，因此固定为1
        if "limit" in kwargs:
            kwargs.pop("limit")

        return super().query_data(start_time, end_time, limit=None, *args, **kwargs)

    def query_dimensions(
        self,
        dimension_field: str,
        start_time: int = None,
        end_time: int = None,
        limit: int = None,
        *args,
        **kwargs,
    ) -> list:
        # 日志查询中limit仅能限制返回的原始日志数量，因此固定为1
        if "limit" in kwargs:
            kwargs.pop("limit")

        if isinstance(dimension_field, list):
            if not dimension_field:
                raise ValueError(_("维度查询参数，维度字段是必须的"))
            dimension_field = dimension_field[0]

        return super().query_dimensions(dimension_field, start_time, end_time, *args, **kwargs)[:limit]


class LogSearchLogDataSource(LogSearchTimeSeriesDataSource):
    """
    日志关键字数据源
    """

    data_source_label = DataSourceLabel.BK_LOG_SEARCH
    data_type_label = DataTypeLabel.LOG

    DEFAULT_TIME_FIELD = "dtEventTimeStamp"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.metrics and not self.distinct:
            self.metrics = [{"field": "_index", "method": "COUNT"}]

    @property
    def metric_display(self):
        time_display = _("{}秒").format(self.interval)
        if self.interval > 60:
            time_display = _("{}分钟").format(self.interval // 60)
        return _("{}内匹配到关键字次数").format(time_display)


class BkMonitorLogDataSource(BaseBkMonitorLogDataSource):
    data_source_label = DataSourceLabel.BK_MONITOR_COLLECTOR
    data_type_label = DataTypeLabel.LOG

    _INDEX: str = "_index"

    INNER_DIMENSIONS: list[str] = ["target", "event_name", "event.content", "event.count", "time"]

    EXTRA_DISTINCT_FIELD: str | None = "dimensions.bk_module_id"
    EXTRA_AGG_DIMENSIONS: list[str] = ["dimensions.bk_target_ip", "dimensions.bk_target_cloud_id"]

    OBJECT_FIELDS: set[str] = {"dimensions", "event"}

    METHOD_DESC: dict[str, str] = {
        "avg": _lazy("均值"),
        "sum": _lazy("总和"),
        "max": _lazy("最大值"),
        "min": _lazy("最小值"),
        "count": "",
    }

    DEFAULT_SELECT: list[str] = ["dimensions", "event", "time", "target", "event_name"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        for metric in self.metrics:
            is_index_field: bool = metric["field"] in [self._INDEX, self._INDEX.upper(), "__INDEX__"]
            if self.is_dimensions_field(metric["field"]) and not is_index_field:
                metric["field"] = f"dimensions.{metric['field']}"

            if not self.is_time_agg:
                continue

            if metric["field"] == "event.count" and metric["method"] == "COUNT":
                metric["method"] = "SUM"
            elif is_index_field:
                metric["field"] = self._INDEX
                metric["method"] = "COUNT"

    def _get_conditions(self) -> dict[str, list[Any]]:
        # unify-query 查询场景，补充 topo_nodes 过滤条件（仅日志关键字场景支持）。
        filter_dict: dict[str, Any] = self._get_filter_dict()
        for bk_inst_id, bk_obj_ids in self.topo_nodes.items():
            filter_dict[f"dimensions.bk_{bk_inst_id}_id"] = bk_obj_ids
        return _parse_conditions(filter_dict, self._get_where(), self.OPERATOR_MAPPING)

    def _fetch_black_list(self) -> list[str | int]:
        return settings.EVENT_UNIFY_QUERY_BLACK_BIZ_LIST

    def switch_unify_query(self, bk_biz_id: int) -> bool:
        if "type" in self.group_by:
            # 聚合补 0 仅 UnifyQuery 支持。
            return True

        return super().switch_unify_query(bk_biz_id)

    def _get_unify_query_table(self) -> str:
        return f"{self.table}.__default__"

    @classmethod
    def init_by_query_config(cls, query_config: dict, name="", *args, bk_biz_id: int, **kwargs):
        # 过滤空维度
        agg_dimension = [dimension for dimension in query_config.get("agg_dimension", []) if dimension]

        # 统计聚合目标节点
        topo_nodes = defaultdict(list)
        if query_config.get("target") and query_config["target"][0]:
            target = query_config["target"][0][0]
            if target["field"] in ["host_topo_node", "service_topo_node"]:
                for value in target["value"]:
                    topo_nodes[value["bk_obj_id"]].append(value["bk_inst_id"])

        # 指标设置
        metrics = [{"field": "event.count", "method": query_config["agg_method"], "alias": "a"}]
        time_field = query_config.get("time_field")

        return cls(
            bk_biz_id=bk_biz_id,
            bk_tenant_id=bk_biz_id_to_bk_tenant_id(bk_biz_id),
            name=name,
            table=query_config["result_table_id"],
            metrics=metrics,
            interval=query_config.get("agg_interval", 60),
            group_by=agg_dimension,
            where=query_config.get("agg_condition", []),
            time_field=time_field,
            topo_nodes=topo_nodes,
        )

    def process_unify_query_data(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # TODO 日志关键字在配置告警时，需要通过 distinct_calculate 按 IP / 管控区域 对事件进行去重，后续切换时需要考虑。
        records: list[dict[str, Any]] = self._remove_dimensions_prefix(records)
        return records

    def process_unify_query_log(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        processed_records: list[dict[str, Any]] = []
        for record in records:
            processed_record: dict[str, Any] = {}
            exists_object_fields: set[str] = set()
            for field, value in record.items():
                if self.OBJECT_FIELD_SEPERATOR not in field:
                    # 不包含分隔符，设置 kv 并提前返回。
                    processed_record[field] = value
                    continue

                root_field, attr_field = field.split(".", 1)
                if root_field in self.OBJECT_FIELDS:
                    exists_object_fields.add(root_field)
                    if attr_field.startswith("extra."):
                        extra_field: str = attr_field.split(".", 1)[1]
                        processed_record.setdefault(root_field, {}).setdefault("extra", {})[extra_field] = value
                    else:
                        processed_record.setdefault(root_field, {})[attr_field] = value
                else:
                    processed_record[field] = value

            if self.select:
                # 指定某些字段进行返回，仅需确保这些字段存在。
                select_object_fields: set[str] = set(self.select) & self.OBJECT_FIELDS
            else:
                select_object_fields = self.OBJECT_FIELDS

            for field in select_object_fields:
                if field not in exists_object_fields:
                    # 如果 select 中的对象字段不存在，则添加空对象。
                    processed_record[field] = {}

            processed_records.append(processed_record)

        return processed_records

    @property
    def metric_display(self):
        time_display = _("{}秒").format(self.interval)
        if self.interval > 60:
            time_display = _("{}分钟").format(self.interval // 60)
        method = self.metrics[0]["method"].lower()
        return _("{}内接收到事件次数{}").format(time_display, self.METHOD_DESC[method])


class BkApmTraceDataSource(BaseBkMonitorLogDataSource):
    data_source_label = DataSourceLabel.BK_APM
    data_type_label = DataTypeLabel.LOG

    EXTRA_DISTINCT_FIELD = None
    EXTRA_AGG_DIMENSIONS = []

    # Span 对象字段
    SPAN_OBJECT_FIELDS: set[str] = {OtlpKey.ATTRIBUTES, OtlpKey.RESOURCE, OtlpKey.STATUS}

    # 预计算对象字段
    PRE_CALCULATE_OBJECT_FIELDS: set[str] = {
        PreCalculateSpecificField.CATEGORY_STATISTICS.value,
        PreCalculateSpecificField.KIND_STATISTICS.value,
        PreCalculateSpecificField.COLLECTIONS.value,
    }

    # 对象字段，需要进行存在性校验，选用 Set 结构以提升效率。
    OBJECT_FIELDS: set[str] = SPAN_OBJECT_FIELDS | PRE_CALCULATE_OBJECT_FIELDS

    NESTED_FIELDS: set[str] = {OtlpKey.EVENTS, OtlpKey.LINKS}

    # 字段映射
    # 背景：后台 API 模块在接口层部分字段强制转换以规范命名，为保证数据 ES & UnifyQuery 返回数据一致，UnifyQuery 查询结果也相应进行转换。
    # refer：kernel_api/adapters.py
    FIELD_MAPPING: dict[str, str] = {"biz_id": "bk_biz_id", "app_id": "bk_app_code"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.use_full_index_names: bool = True

    def _fetch_black_list(self) -> list[str | int]:
        return settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST

    def switch_unify_query(self, bk_biz_id: int) -> bool:
        # PREFIX# 开头的表名表示按索引前缀检索，无法被结果表路由解析，只能走 ES 查询。
        if self.table.startswith("PREFIX#"):
            return False

        for field_cond in self._get_conditions().get("field_list", []):
            # 如果存在 ES 检索的特殊操作符，则不使用 unify-query。
            # 背景：之前用户输入 events.a.b.c 时，SaaS 需要根据 mapping 判断是否为嵌套字段，增加 nested 检索关键字。
            if field_cond.get("op") in ["nested"]:
                return False

            # 通配符检索，仅 UnifyQuery 支持。
            if field_cond.get("is_wildcard"):
                return True

            # 嵌套字段直接检索（eg：events.name = xxx）仅 UnifyQuery 支持。
            field_name: str = field_cond.get("field_name", "")
            for nested_field in self.NESTED_FIELDS:
                if field_name.startswith(nested_field):
                    return True

        return super().switch_unify_query(bk_biz_id)

    def _get_unify_query_table(self) -> str:
        table_mapping: dict[str, str] = settings.UNIFY_QUERY_TABLE_MAPPING_CONFIG or {}
        return table_mapping.get(self.table, self.table)

    def process_unify_query_data(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return records

    def process_unify_query_log(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        processed_records: list[dict[str, Any]] = []
        for record in records:
            processed_record: dict[str, Any] = {}
            exists_object_fields: set[str] = set()
            for field, value in record.items():
                field = self.FIELD_MAPPING.get(field, field)
                if field in ["_meta"]:
                    # 排除无需返回的字段。
                    continue

                # 新版本 collector 会补充 app_name & bk_biz_id 作为 Span 元数据。
                # 如果旧版本没有补充，增量应用会返回字段默认值，在此进行移除，避免干扰上层逻辑。
                if field in ["bk_biz_id", "app_name"] and value in (None, "", "0", 0):
                    continue

                # TODO(crayon) 目前 Nested 字段在 Doris 查询仅返回字符串，为保证功能可用，此处转为结构化数据，等待 unify-query 支持
                if field in self.NESTED_FIELDS and isinstance(value, str):
                    try:
                        value = json.loads(value)
                    except Exception:  # pylint: disable=broad-except
                        value = []

                if self.OBJECT_FIELD_SEPERATOR not in field:
                    # 不包含分隔符，设置 kv 并提前返回。
                    processed_record[field] = value
                    if field in self.OBJECT_FIELDS:
                        exists_object_fields.add(field)
                    continue

                root_field, attr_field = field.split(".", 1)
                if root_field in self.OBJECT_FIELDS:
                    # unify-query 将 object 字段打平返回，这里将其重新转为结构化数据，确保和之前的逻辑一致。
                    # events 等 nested 字段返回格式与之前一致，无需处理。
                    # 转换示例：resource.a.b / resource.a.c -> resource: {"a.b": "xxx", "a.c": "xxxx"}
                    exists_object_fields.add(root_field)
                    processed_record.setdefault(root_field, {})[attr_field] = value
                else:
                    processed_record[field] = value

            # 对于 Object 类型的数据：
            # 1）ES 返回结构化的数据，即：{"attributes": {"a": "xxx"}}
            # 2）UnifyQuery 返回打平后的数据，例如 {"attributes.a": "xxx"}
            # 如果 attributes 为 {}，UnifyQuery 将不会返回该字段，而在 Trace 场景，部分 object 字段是必需的，
            # 例如 attributes、resource、status，下面逻辑将对上述情况，对标准字段进行补全。
            if self.select:
                # 指定字段（含对象子键）返回时，确保对应对象根字段存在。
                select_object_fields: set[str] = {
                    field.split(self.OBJECT_FIELD_SEPERATOR, 1)[0] for field in self.select
                } & self.OBJECT_FIELDS
            else:
                # 如果没有指定 select，则需根据数据类型（Span or 预计算），确保返回的对象字段存在。
                is_span: bool = OtlpKey.SPAN_ID in processed_record
                select_object_fields: set[str] = self.PRE_CALCULATE_OBJECT_FIELDS
                if is_span:
                    select_object_fields = self.SPAN_OBJECT_FIELDS

            for field in select_object_fields:
                if field not in exists_object_fields:
                    # 如果 select 中的对象字段不存在，则添加空对象。
                    processed_record[field] = {}

            processed_records.append(processed_record)

        return processed_records

    @classmethod
    def init_by_query_config(cls, query_config: dict, *args, bk_biz_id: int, **kwargs):
        return cls(
            bk_tenant_id=bk_biz_id_to_bk_tenant_id(bk_biz_id),
            table=query_config["table"],
            reference_name=query_config.get("reference_name"),
            time_field=query_config["time_field"],
            select=query_config.get("select") or [],
            distinct=query_config.get("distinct"),
            where=query_config.get("where") or [],
            metrics=query_config.get("metrics") or [],
            group_by=query_config.get("group_by") or [],
            filter_dict=query_config.get("filter_dict") or {},
            query_string=query_config.get("query_string") or "*",
            nested_paths=query_config.get("nested_paths") or [],
            order_by=query_config["order_by"],
            use_full_index_names=True,
        )

    def is_dimensions_field(self, field: str) -> bool:
        """APM 维度都是完整的，不需要补全"""
        return False

    @staticmethod
    def _remove_dimensions_prefix(data: list, bk_obj_id=None) -> list:
        return data

    def _add_dimension_prefix(self, filter_dict: dict) -> dict:
        return filter_dict

    def _process_distinct_calculate_group_by(self, group_by: list[str]):
        if self.interval:
            group_by.append(self.time_field)

    def _process_data_queryset(self, queryset):
        # 聚合场景下，不需要返回原始日志，设置 dsl_group_hits 为 -1。
        return super()._process_log_queryset(queryset.dsl_group_hits(-1))

    @classmethod
    def handle_limit(cls, limit) -> int:
        return limit

    def _process_time_range(self, start_time: int | None, end_time: int | None) -> tuple[int | None, int | None]:
        if self.time_field == self.DEFAULT_TIME_FIELD:
            return start_time, end_time

        if start_time:
            start_time = start_time * 1000
        if end_time:
            end_time = end_time * 1000
        return start_time, end_time

    def query_data(
        self,
        start_time: int = None,
        end_time: int = None,
        limit: int = None,
        search_after_key: dict[str, Any] | None = None,
        *args,
        **kwargs,
    ) -> list:
        if limit is not None:
            limit = min(limit, 10000)

        start_time, end_time = self._process_time_range(start_time, end_time)
        return super().query_data(start_time, end_time, limit, search_after_key, *args, **kwargs)

    def query_log(
        self, start_time: int = None, end_time: int = None, limit: int = None, offset: int = None, *args, **kwargs
    ) -> tuple[list, int]:
        start_time, end_time = self._process_time_range(start_time, end_time)
        result, total = super().query_log(start_time, end_time, limit, offset, *args, **kwargs)
        return self.process_unify_query_log(result), total


class BkApmTraceTimeSeriesDataSource(BkApmTraceDataSource):
    data_source_label = DataSourceLabel.BK_APM
    data_type_label = DataTypeLabel.TIME_SERIES


class CustomEventDataSource(BkMonitorLogDataSource):
    """
    自定义事件数据源
    """

    data_source_label = DataSourceLabel.CUSTOM
    data_type_label = DataTypeLabel.EVENT

    # 内置事件表
    INNER_TABLE: set[str] = ["system_event", "k8s_event", "cicd_event"]

    @classmethod
    def init_by_query_config(cls, query_config: dict, name="", *args, bk_biz_id: int, **kwargs):
        # 过滤空维度
        agg_dimension = [dimension for dimension in query_config.get("agg_dimension", []) if dimension]
        time_fields = query_config.get("time_field")
        custom_event_name = query_config.get("custom_event_name", "")

        return cls(
            bk_tenant_id=bk_biz_id_to_bk_tenant_id(bk_biz_id),
            name=name,
            metrics=[{"field": "_index", "method": "COUNT", "alias": "a"}],
            table=query_config.get("result_table_id", ""),
            interval=query_config.get("agg_interval", 60),
            group_by=agg_dimension,
            query_string=query_config.get("query_string", ""),
            where=query_config.get("agg_condition", []),
            time_field=time_fields,
            custom_event_name=custom_event_name,
            data_label=query_config.get("data_label", ""),
            bk_biz_id=bk_biz_id,
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # 添加自定义事件过滤条件
        if kwargs.get("custom_event_name"):
            self.filter_dict["event_name"] = kwargs["custom_event_name"]

        # 过滤掉恢复事件
        self.filter_dict["event_type__neq"] = RECOVERY

        bk_biz_id: int = kwargs.get("bk_biz_id", 0)
        if not self.switch_unify_query(bk_biz_id):
            # 使用 UnifyQuery 查询的情况下，无需 SaaS 处理空间路由，否则，增加空间查询条件。
            self.filter_dict.update(judge_auto_filter(bk_biz_id, self.table))

    def switch_unify_query(self, bk_biz_id: int) -> bool:
        if self.table in self.INNER_TABLE:
            # 内置事件表必须使用 unify-query
            return True
        return super().switch_unify_query(bk_biz_id)

    def _get_unify_query_table(self) -> str:
        if self.table in self.INNER_TABLE or self.table.endswith(".__default__"):
            return self.table
        return super()._get_unify_query_table()

    @classmethod
    def add_recovery_filter(cls, datasource):
        """
        去除原有默认的异常事件筛选，增加恢复过滤条件
        :return: 增加恢复事件筛选的DataSource
        """
        # 原有 datasource 默认不筛选恢复事件，弹出
        datasource.filter_dict.pop("event_type__neq")

        # 新增恢复事件筛选条件
        datasource.filter_dict["event_type__eq"] = RECOVERY

        return datasource

    def query_data(
        self,
        start_time: int = None,
        end_time: int = None,
        limit: int = None,
        *args,
        **kwargs,
    ) -> list:
        where = self._get_where()
        filter_dict = self._get_filter_dict()
        group_by = self._get_group_by()

        if start_time:
            start_time = start_time + self.time_offset
        if end_time:
            end_time = end_time + self.time_offset

        # 为什么去掉 limit=1
        # 之前 limit=1 用于限制原始日志返回(size=1)，而聚合分桶数固定为（size=1440）
        # 现在 limit 可用于调整聚合分桶数，而原始日志默认就是 1
        # 不传 limit 以保持原逻辑的默认行为
        q = self._get_queryset(
            bk_tenant_id=self.bk_tenant_id,
            metrics=self.metrics,
            table=self.table,
            agg_condition=where,
            interval=self.interval,
            group_by=group_by,
            where=filter_dict,
            query_string=self.query_string,
            time_field=self.time_field,
            start_time=start_time,
            end_time=end_time,
        )
        q = self._process_data_queryset(q)

        records = self._remove_dimensions_prefix(q.raw_data)
        records = self._filter_by_advance_method(records)
        records = self._format_time_series_records(records)
        return records[:limit]


class BkMonitorEventDataSource(DataSource):
    """
    系统事件数据源
    """

    data_source_label = DataSourceLabel.BK_MONITOR_COLLECTOR
    data_type_label = DataTypeLabel.EVENT


class BkFtaEventDataSource(DataSource):
    data_source_label = DataSourceLabel.BK_FTA
    data_type_label = DataTypeLabel.EVENT

    DEFAULT_TIME_FIELD = "time"
    ADVANCE_CONDITION_METHOD = []

    @classmethod
    def init_by_query_config(cls, query_config: dict, bk_biz_id: int, name: str = "", *args, **kwargs):
        return cls(
            bk_tenant_id=bk_biz_id_to_bk_tenant_id(bk_biz_id),
            name=name,
            metrics=[
                {
                    "field": query_config["alert_name"],
                    "method": "COUNT",
                    "alias": query_config.get("alias", ""),
                }
            ],
            interval=query_config.get("agg_interval", 60),
            group_by=query_config.get("agg_dimension", []),
            where=query_config.get("agg_condition", []),
            bk_biz_id=bk_biz_id,
        )

    def __init__(
        self,
        metrics: list[dict] = None,
        interval: int = 60,
        where: list = None,
        group_by: list[str] = None,
        filter_dict: dict = None,
        alert_name: str = None,
        bk_biz_id: int = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.interval = interval // 60
        self.where = copy.deepcopy(where) or []
        self.group_by = [d for d in group_by if d] if group_by else []
        self._update_params_by_advance_method()
        self.time_field = self.DEFAULT_TIME_FIELD

        self.metrics = copy.deepcopy(metrics)

        if alert_name:
            # 如果传了告警名称，就直接用
            self.alert_name = str(alert_name)
        elif self.metrics:
            # 如果没有传告警名称，那必定传了 metrics，从 metrics 提取
            self.alert_name = str(self.metrics[0]["field"])
            self.metrics[0].update(
                {
                    "field": "_index",
                    "method": "COUNT",
                }
            )
        else:
            self.alert_name = None

        self.filter_dict = copy.deepcopy(filter_dict) or {}
        # 追加过滤条件
        self.filter_dict["status"] = EventStatus.ABNORMAL

        if self.alert_name:
            if self.alert_name == constants.event.ALL_EVENT_PLUGIN_METRIC:
                self.filter_dict["plugin_id__neq"] = "bkmonitor"
            elif self.alert_name.startswith(constants.event.EVENT_PLUGIN_METRIC_PREFIX):
                self.filter_dict["plugin_id"] = self.alert_name[len(constants.event.EVENT_PLUGIN_METRIC_PREFIX) :]
            else:
                self.filter_dict["alert_name.raw"] = self.alert_name

        if bk_biz_id:
            self.filter_dict["bk_biz_id"] = bk_biz_id

    def query_data(
        self,
        start_time: int = None,
        end_time: int = None,
        limit: int = None,
        *args,
        **kwargs,
    ) -> list:
        if start_time:
            start_time = start_time + self.time_offset
        if end_time:
            end_time = end_time + self.time_offset

        q = self._get_queryset(
            bk_tenant_id=self.bk_tenant_id,
            table=f"{start_time}|{end_time}",
            metrics=self.metrics,
            agg_condition=self.where,
            interval=self.interval,
            group_by=self.group_by,
            where=self.filter_dict,
            time_field=self.time_field,
            start_time=start_time,
            end_time=end_time,
        )
        records = q.raw_data
        records = self._filter_by_advance_method(records)
        records = self._format_time_series_records(records)
        return records[:limit]

    def query_dimensions(
        self,
        dimension_field: str,
        start_time: int = None,
        end_time: int = None,
        limit: int | None = None,
        *args,
        **kwargs,
    ) -> list:
        if isinstance(dimension_field, list):
            dimension_field = dimension_field[0]

        if dimension_field in ["description"]:
            # 不可聚合字段，直接返回空
            return []

        q = self._get_queryset(
            bk_tenant_id=self.bk_tenant_id,
            table=f"{start_time}|{end_time}",
            metrics=self.metrics,
            agg_condition=self.where,
            interval=self.interval,
            group_by=[dimension_field],
            where=self.filter_dict,
            time_field=self.time_field,
            start_time=start_time,
            end_time=end_time,
        )
        records = self._filter_by_advance_method(q.raw_data)
        return [record[dimension_field] for record in records]

    def query_log(
        self, start_time: int = None, end_time: int = None, limit: int = None, offset: int = None, *args, **kwargs
    ) -> tuple[list, int]:
        q = self._get_queryset(
            bk_tenant_id=self.bk_tenant_id,
            table=f"{start_time}|{end_time}" if start_time and end_time else None,
            metrics=self.metrics,
            agg_condition=self.where,
            interval=self.interval,
            group_by=self.group_by,
            where=self.filter_dict,
            time_field=self.time_field,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            offset=offset,
        )

        data = q.original_data
        total = data["hits"]["total"]
        if isinstance(total, dict):
            total = total["value"]

        result = [record["_source"] for record in data["hits"]["hits"][:limit]]
        return result, total

    @property
    def metric_display(self):
        return _("{}分钟内接收到事件次数").format(self.interval)


class BkFtaAlertDataSource(BkFtaEventDataSource):
    data_source_label = DataSourceLabel.BK_FTA
    data_type_label = DataTypeLabel.ALERT


class BkMonitorAlertDataSource(BkFtaEventDataSource):
    data_source_label = DataSourceLabel.BK_MONITOR_COLLECTOR
    data_type_label = DataTypeLabel.ALERT

    @classmethod
    def init_by_query_config(cls, query_config: dict, bk_biz_id: int, name: str = "", *args, **kwargs):
        return cls(
            bk_tenant_id=bk_biz_id_to_bk_tenant_id(bk_biz_id),
            name=name,
            metrics=[
                {
                    "field": query_config["bkmonitor_strategy_id"],
                    "method": "COUNT",
                    "alias": query_config.get("alias", ""),
                }
            ],
            interval=query_config.get("agg_interval", 60),
            group_by=query_config.get("agg_dimension", []),
            where=query_config.get("agg_condition", []),
        )

    def __init__(
        self, metrics: list[dict] = None, filter_dict: dict = None, bkmonitor_strategy_id: int = None, *args, **kwargs
    ):
        super().__init__(metrics, *args, **kwargs)

        self.metrics = copy.deepcopy(metrics)

        if bkmonitor_strategy_id:
            self.strategy_id = bkmonitor_strategy_id
        elif self.metrics:
            self.strategy_id = self.metrics[0]["field"]
            self.metrics[0].update(
                {
                    "field": "_index",
                    "method": "COUNT",
                }
            )
        else:
            self.strategy_id = None

        self.filter_dict = copy.deepcopy(filter_dict) or {}
        # 追加过滤条件
        self.filter_dict["status"] = EventStatus.ABNORMAL

        if self.strategy_id:
            self.filter_dict["strategy_id"] = self.strategy_id


class BkRumDataSource(BkApmTraceDataSource):
    data_source_label = DataSourceLabel.BK_RUM
    data_type_label = DataTypeLabel.LOG

    # Span 对象字段
    SPAN_OBJECT_FIELDS: set[str] = {OtlpKey.ATTRIBUTES, OtlpKey.RESOURCE, OtlpKey.STATUS}

    # 预计算字段
    PRE_CALCULATE_OBJECT_FIELDS: set[str] = set()

    # 对象字段，需要进行存在性校验，选用 Set 结构以提升效率。
    OBJECT_FIELDS: set[str] = SPAN_OBJECT_FIELDS | PRE_CALCULATE_OBJECT_FIELDS

    def _fetch_black_list(self) -> list[str | int]:
        return []


class BkRumTimeSeriesDataSource(BkRumDataSource):
    data_source_label = DataSourceLabel.BK_RUM
    data_type_label = DataTypeLabel.TIME_SERIES


LOG_CLUSTERING_SIGNATURE_FIELD = "signature"
LOG_CLUSTERING_PHYSICAL_SIGNATURE_FIELD = "__log_signature"


@lru_cache_with_ttl(ttl=60)
def has_log_clustered_route(index_set_id: str) -> bool:
    """索引集是否已注册聚类结果路由，日志聚类小型化通过该路由查询 signature。索引集 ID 全局唯一，无需区分租户。"""
    from metadata.models import ResultTable

    return ResultTable.objects.filter(
        table_id__startswith=f"bklog_index_set_{index_set_id}_",
        data_label=f"bklog_index_set_{index_set_id}_clustered",
        is_deleted=False,
        is_enable=True,
    ).exists()


@lru_cache_with_ttl(ttl=60)
def has_signature_clustered_route(index_set_id: str) -> bool:
    """索引集的聚类结果路由是否已切换为小型化签名字段（signature -> __log_signature）。

    旧版 V2/V3 聚类路由将 signature 指向 __dist_05，仍以 __dist_* 存储签名；
    小型化聚类路由将 signature 指向 __log_signature，表中不再存在 __dist_* 字段。
    """
    from metadata.models import ESFieldQueryAliasOption, ResultTable

    table_ids = list(
        ResultTable.objects.filter(
            table_id__startswith=f"bklog_index_set_{index_set_id}_",
            data_label=f"bklog_index_set_{index_set_id}_clustered",
            is_deleted=False,
            is_enable=True,
        ).values_list("table_id", flat=True)
    )
    if not table_ids:
        return False
    return ESFieldQueryAliasOption.objects.filter(
        table_id__in=table_ids,
        query_alias=LOG_CLUSTERING_SIGNATURE_FIELD,
        field_path=LOG_CLUSTERING_PHYSICAL_SIGNATURE_FIELD,
        is_deleted=False,
    ).exists()


@lru_cache_with_ttl(ttl=120)
def judge_auto_filter(bk_biz_id: int, table_id: str) -> dict[str, Any]:
    """
    是否注入 bk_biz_id / projectId 过滤条件逻辑：
    - 平台级自定义指标：
      - 查询参数业务 id（projectId） 等于 自定义指标的所属业务（项目）不过滤（平台级查看）
      - 查询参数业务 id（projectId） 不等于 自定义指标的所属业务（项目） 过滤（单业务 / 项目视角）
    - 内置进程采集 需要过滤(单业务视角)
    - 非平台级自定义指标 不需要过滤(自定义指标不一定有 bk_biz_i d字段，无需过滤)

    方案：
    api.metadata.get_result_table(table_id) -> 拿到所属业务信息，业务id为0 则表示为全局
    而绑定的平台业务id，在data_name里面获取
    data_name 生成规则：
    1. 事件： 业务id在最后面"{}_{}_{}".format(self.CUSTOM_EVENT_DATA_NAME, event_group_name, bk_biz_id)
    2. 指标： 业务id在最前面"{}_{}_{}".format(bk_biz_id, self.CUSTOM_TS_NAME, ts_name)
    """
    # todo 平台级判定需要根据项目空间调整
    from metadata.models import (
        DataSource,
        DataSourceResultTable,
        EventGroup,
        ResultTable,
    )

    biz_filter: dict[str, int] = {"bk_biz_id": bk_biz_id}

    if not bk_biz_id:
        return {}

    if not table_id:
        return biz_filter

    need_add_filter = is_build_in_process_data_source(table_id=table_id)
    if need_add_filter:
        return biz_filter

    if settings.ENVIRONMENT == "development":
        table_info = api.metadata.get_result_table(table_id=table_id)
        if table_info["bk_biz_id"] != 0:
            return {}

        data_id = table_info["bk_data_id"]
        data_source_data = api.metadata.get_data_id(bk_data_id=data_id, with_rt_info=False)
        space_uid = data_source_data.get("space_uid", "")
        space_type_id = data_source_data.get("space_type_id", "")
        if space_uid:
            platform_biz_id = space_uid.split("__", -1)[-1]
        else:
            data_name = data_source_data.get("data_name", "0")
            event_groups = [
                group for group in api.metadata.query_event_group(bk_biz_id=bk_biz_id) if group["bk_data_id"] == data_id
            ]
            if event_groups:
                # 自定义事件 data_name 的业务ID在最后面
                platform_biz_id = data_name.split("_")[-1]
            else:
                platform_biz_id = data_name.split("_")[0]
    else:
        result_table = ResultTable.objects.filter(table_id=table_id).first()
        if not result_table:
            return {}

        data_id = DataSourceResultTable.objects.get(table_id=table_id).bk_data_id
        data_source_data = DataSource.objects.get(bk_data_id=data_id)

        # 如果数据源不是平台级数据源且结果表业务ID不为0，则不进行过滤
        if not data_source_data.is_platform_data_id and result_table.bk_biz_id != 0:
            return {}

        space_uid = data_source_data.space_uid
        space_type_id = data_source_data.space_type_id
        if space_uid:
            # 通过space_uid确认管理业务
            platform_biz_id = space_uid.split("__", -1)[-1]
        else:
            # 通过data_name确认管理业务
            data_name = data_source_data.data_name
            if EventGroup.objects.filter(bk_data_id=data_id).exists():
                platform_biz_id = data_name.split("_")[-1]
            else:
                platform_biz_id = data_name.split("_")[0]

    # 如果空间类型为BKCI，则需要使用projectId来进行数据过滤
    if space_type_id == SpaceTypeEnum.BKCI.value:
        space = SpaceApi.get_space_detail(bk_biz_id=bk_biz_id)
        if space.space_id == platform_biz_id:
            return {}
        return {"projectId": space.space_id}
    else:
        if str(bk_biz_id) == platform_biz_id:
            return {}
        return biz_filter


def load_data_source(data_source_label: str, data_type_label: str) -> type[DataSource]:
    """
    加载对应的DataSource
    """
    data_sources = [
        BkMonitorTimeSeriesDataSource,
        BkMonitorLogDataSource,
        BkMonitorEventDataSource,
        BkdataTimeSeriesDataSource,
        CustomEventDataSource,
        CustomTimeSeriesDataSource,
        LogSearchLogDataSource,
        LogSearchTimeSeriesDataSource,
        BkMonitorAlertDataSource,
        BkFtaAlertDataSource,
        BkFtaEventDataSource,
        BkApmTraceDataSource,
        BkApmTraceTimeSeriesDataSource,
        BkRumDataSource,
        BkRumTimeSeriesDataSource,
        PrometheusTimeSeriesDataSource,
    ]

    data_source_mapping = {
        (data_source.data_source_label, data_source.data_type_label): data_source for data_source in data_sources
    }

    return data_source_mapping[(data_source_label, data_type_label)]

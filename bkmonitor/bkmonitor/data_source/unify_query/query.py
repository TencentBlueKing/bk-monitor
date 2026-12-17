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
import json
import logging
import re
import time
from collections.abc import Callable
from itertools import chain
from typing import Any

import arrow
from django.conf import settings
from django.utils import timezone
from django.utils.functional import cached_property
from opentelemetry import trace

from bkm_space.utils import bk_biz_id_to_space_uid
from bkmonitor.data_source.data_source import DataSource, PrometheusTimeSeriesDataSource, TimeSeriesDataSource
from bkmonitor.data_source.promql_expression import compile_promql_expression
from bkmonitor.data_source.unify_query.constants import REF_VALUES_RESERVED_FIELD
from bkmonitor.data_source.unify_query.functions import (
    AggMethods,
    CpAggMethods,
    add_expression_functions,
)
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from bkmonitor.utils.thread_backend import ThreadPool
from bkmonitor.utils.time_tools import time_interval_align
from constants.common import DEFAULT_TENANT_ID
from constants.data_source import (
    DataSourceLabel,
    DataTypeLabel,
    GrayUnifyQueryDataSources,
    UnifyQueryDataSources,
)
from core.drf_resource import api
from core.errors.api import BKAPIError
from core.prometheus import metrics

tracer = trace.get_tracer(__name__)
logger = logging.getLogger(__name__)
MAX_UNIFY_QUERY_LOG_CHARS = 16384


def _truncate_query_statement(statement: str, max_chars: int = MAX_UNIFY_QUERY_LOG_CHARS) -> str:
    if len(statement) <= max_chars:
        return statement
    return f"{statement[:max_chars]}...(truncated, total={len(statement)} chars)"


class UnifyQuery:
    """
    统一查询模块
    """

    RE_DIMENSION_SUFFIX = re.compile(r"_table\d+$")

    def __init__(
        self,
        bk_biz_id: int | None,
        data_sources: list[DataSource],
        expression: str,
        functions: list | None = None,
        bk_tenant_id: str | None = None,
        query_output_config: dict | None = None,
        promql_multi_expression: bool = False,
    ):
        self.is_partial = False
        self.functions = [] if functions is None else functions
        self.query_output_config = query_output_config
        # 不传业务指标时传 0，为 None 时查询所有业务
        self.bk_biz_id = bk_biz_id
        # alias -> 原始 promql 映射，用于把命名输出的 expression（alias）翻译成完整 PromQL。
        # 单条与多条 PromQL 场景均构建（单条时仅一个 alias），供查询时透传给 UQ。
        self.promql_output_map: dict[str, str] = {
            source.alias: source.promql
            for source in data_sources
            if isinstance(source, PrometheusTimeSeriesDataSource) and source.alias
        }
        if promql_multi_expression:
            if len(data_sources) < 2 or not all(
                isinstance(source, PrometheusTimeSeriesDataSource) for source in data_sources
            ):
                raise ValueError("multiple Prometheus time-series queries are required")
            filter_dict = data_sources[0].filter_dict
            if any(source.filter_dict != filter_dict for source in data_sources[1:]):
                raise ValueError("PromQL queries must use the same filters")
            promql = compile_promql_expression(
                [
                    {
                        "data_source_label": source.data_source_label,
                        "data_type_label": source.data_type_label,
                        "alias": source.alias,
                        "promql": source.promql,
                        "interval": source.interval,
                    }
                    for source in data_sources
                ],
                expression,
            )
            data_sources = [
                PrometheusTimeSeriesDataSource(
                    bk_biz_id=data_sources[0].bk_biz_id,
                    promql=promql,
                    interval=int(data_sources[0].interval),
                    filter_dict=filter_dict,
                )
            ]
        self.data_sources = data_sources

        # Prometheus 命名输出：把 output_list 的 expression（alias）翻译成完整 PromQL，
        # 设置到 data_source 上，由 PrometheusTimeSeriesDataSource.query_data 透传并解析。
        if self.query_output_config and self.promql_output_map:
            self.data_sources[0].query_output_config = self._translate_promql_named_output_config()

        # 如果未传入租户ID，则根据业务ID获取租户ID
        if not bk_tenant_id and bk_biz_id:
            bk_tenant_id = bk_biz_id_to_bk_tenant_id(bk_biz_id)
        self.bk_tenant_id = bk_tenant_id
        if not bk_tenant_id:
            logger.warning("get_unify_query_tenant_id is None")
            bk_tenant_id = DEFAULT_TENANT_ID

        # 设置租户ID
        for data_source in self.data_sources:
            data_source.set_bk_tenant_id(bk_tenant_id)

        self.expression = expression

    @cached_property
    def space_uid(self):
        if self.bk_biz_id is None:
            return None

        return bk_biz_id_to_space_uid(self.bk_biz_id)

    @property
    def metrics(self) -> list[dict]:
        """
        指标列表
        """
        metric_fields = set()
        metrics = []

        # 多指标查询仅支持最终计算结果展示，无法查询多余指标
        if len(self.data_sources) > 1:
            return [{"field": "_result_"}]

        for data_source in self.data_sources:
            for metric in data_source.metrics:
                metric_field = metric.get("alias") or metric["field"]
                if metric_field in metric_fields:
                    continue
                metrics.append(metric)

        # 目标值设置为_result_
        metrics.append({"field": "_result_"})
        return metrics

    @property
    def metric_display(self) -> str:
        return ",".join(data_source.metric_display for data_source in self.data_sources)

    @property
    def dimensions(self) -> list[str] | None:
        if not hasattr(self.data_sources[0], "group_by"):
            return None

        dimensions = set()
        for data_source in self.data_sources:
            dimensions.update(data_source.group_by)
        return list(dimensions)

    @classmethod
    def process_time_range(cls, start_time: int | None, end_time: int | None) -> tuple[int, int]:
        if not start_time or not end_time:
            end_time = int(time.time()) * 1000
            start_time = end_time - 60 * 60 * 1000
        return start_time, end_time

    @classmethod
    def process_data_sources(cls, data_sources: list[DataSource]):
        # 补充特殊网络和磁盘维度过滤
        for data_source in data_sources:
            if data_source._is_system_disk():
                data_source.filter_dict[f"{settings.FILE_SYSTEM_TYPE_FIELD_NAME}__neq"] = (
                    settings.FILE_SYSTEM_TYPE_IGNORE
                )
            elif data_source._is_system_net():
                value = [condition["sql_statement"] for condition in settings.ETH_FILTER_CONDITION_LIST]
                data_source.filter_dict[f"{settings.SYSTEM_NET_GROUP_FIELD_NAME}__neq"] = value

    @classmethod
    def process_unify_query_data(cls, params: dict, data: dict, end_time: int = None) -> list[dict[str, Any]]:
        """
        处理统一查询模块返回值

        示例（基于 data 入参）:
            data = {
                "series": [{
                    "name": "_result0",
                    "metric_name": "system.cpu_summary.usage",
                    "columns": ["_time", "_value", "bk_target_ip"],
                    "types": ["time", "double", "string"],
                    "group_keys": ["bk_target_ip"],
                    "group_values": ["127.0.1.10"],
                    "values": [
                        [1657848000, 12.5, "127.0.1.11"],
                        [1657848060, 13.1, "127.0.1.12"]
                    ]
                }]
            }

            # 返回：
            [
                {"bk_target_ip": "127.0.1.10", "_time_": 1657848000000, "_result_": 12.5},
                {"bk_target_ip": "127.0.1.11", "_time_": 1657848060000, "_result_": 13.1}
            ]
        """
        records = []

        rows = data.get("series") or []
        for row in rows:
            dimensions = cls.extract_unify_query_series_dimensions(row)

            for value in row["values"]:
                record = {**dimensions}
                for column, column_type, v in zip(row["columns"], row["types"], value):
                    if column_type == "time":
                        v = arrow.get(v).timestamp * 1000

                    if column == "_time":
                        column = "_time_"
                    elif column in ["_result", "_value"]:
                        column = "_result_"

                    record[column] = v

                # 单指标情况下避免缺少_result_字段
                if "_result_" not in record:
                    record["_result_"] = record[params["query_list"][0]["reference_name"]]

                # 如果是最后一条数据，且时间戳等于结束时间，不返回
                if not params.get("instant") and end_time and record.get("_time_") == end_time:
                    continue

                records.append(record)
        return records

    @classmethod
    def extract_unify_query_series_dimensions(cls, row: dict[str, Any]) -> dict[str, Any]:
        """
        从 series 的 group_keys/group_values 中提取维度字典。

        逻辑：
            - group_keys 与 group_values 一一对应（按索引对齐），组成 {维度名: 维度值}
            - 维度名可能带多表关联后缀 "_tableN"（RE_DIMENSION_SUFFIX = r"_table\\d+$"），
              如 "bk_target_ip_table0"，此处将其剥离还原为原始维度名 "bk_target_ip"
            - 若 group_values 长度不足（index 越界），维度值记为 None

        入参 row 示例：
            {"group_keys": ["bk_target_ip"], "group_values": ["127.0.1.12"]}
        返回示例：
            {"bk_target_ip": "127.0.1.10"}
        """
        dimensions = {}
        group_values = row.get("group_values") or []
        for index, group_key in enumerate(row.get("group_keys") or []):
            end_string = cls.RE_DIMENSION_SUFFIX.findall(group_key)
            if end_string:
                end_string = end_string[0]
                group_key = group_key[: -len(end_string)]
            dimensions[group_key] = group_values[index] if index < len(group_values) else None
        return dimensions

    @classmethod
    def get_unify_query_series_dimensions(cls, row: dict[str, Any]) -> tuple[tuple[str, Any], ...]:
        dimensions = cls.extract_unify_query_series_dimensions(row)
        return tuple(sorted(dimensions.items()))

    @classmethod
    def get_unify_query_series_metric_field(cls, row: dict[str, Any], params: dict[str, Any]) -> str:
        """
        解析 series 对应的指标字段名（用于 series_stat 的 key 与 records 的 _result_ 对齐）。

        逻辑：
            - reference_names：汇总 params["query_list"] 中所有 reference_name（如 a0/a1/a2/a3）
            - columns：取 series 的列名，排除时间列 "_time"
            - 取首列 column 判定：
                * 若为 "_result"/"_value" 或命中 reference_names → 归一化为 "_result_"
                  （多指标查询时各指标列名即 reference_name，统一回退为 _result_ 便于聚合）
                * 否则（如普通维度指标列）直接返回该列名
            - 无列时：回退取 query_list[0].reference_name；仍无则兜底 "_result_"

        返回示例：
            "_result_" 或 "bk_target_ip"
        """
        reference_names = {
            query["reference_name"] for query in params.get("query_list") or [] if query.get("reference_name")
        }
        columns = [column for column in row.get("columns") or [] if column != "_time"]
        if columns:
            column = columns[0]
            if column in ["_result", "_value"] or column in reference_names:
                return "_result_"
            return column

        if params.get("query_list"):
            return params["query_list"][0]["reference_name"]

        return "_result_"

    @classmethod
    def process_unify_query_series_stat(cls, params: dict[str, Any], data: dict[str, Any]) -> dict:
        """
        聚合各 series 的统计数据（avg/max/min/count 等），以 (维度, 指标) 为 key 归并。

        返回示例：
            {
                (("bk_target_ip", "127.0.1.11"), "_result_"): {
                    "avg": 12.8, "max": 13.1, "min": 12.5, "count": 2
                }
            }
        """
        series_stat = {}
        for row in data.get("series") or []:
            stat = row.get("stat") or {}
            key = (cls.get_unify_query_series_dimensions(row), cls.get_unify_query_series_metric_field(row, params))
            series_stat[key] = stat
        return series_stat

    def process_data_by_datasource(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        first_ds: DataSource = self.data_sources[0]
        if (first_ds.data_source_label, first_ds.data_type_label) in [
            (DataSourceLabel.CUSTOM, DataTypeLabel.EVENT),
            (DataSourceLabel.BK_MONITOR_COLLECTOR, DataTypeLabel.LOG),
        ]:
            records = first_ds.process_unify_query_data(records)
        return records

    def process_log_by_datasource(self, records: list[dict[str, Any]]):
        first_ds: DataSource = self.data_sources[0]
        if (first_ds.data_source_label, first_ds.data_type_label) in [
            (DataSourceLabel.BK_APM, DataTypeLabel.LOG),
            (DataSourceLabel.BK_RUM, DataTypeLabel.LOG),
            (DataSourceLabel.CUSTOM, DataTypeLabel.EVENT),
            (DataSourceLabel.BK_MONITOR_COLLECTOR, DataTypeLabel.LOG),
            (DataSourceLabel.BK_LOG_SEARCH, DataTypeLabel.LOG),
        ]:
            records = first_ds.process_unify_query_log(records)
        return records

    @classmethod
    def process_unify_query_log(cls, params: dict[str, Any], data: dict[str, Any]) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for record in data.get("list") or []:
            record["_meta"] = {
                meta_field: record.pop(meta_field, "")
                for meta_field in ["__data_label", "__doc_id", "__index", "__result_table", "__parse_failure"]
            }
            # 可能是字符串或事件戳（各种时间单位都有可能），这里仅将内置时间字段移动到 _meta 下，无需统一时间格式。
            record["_meta"]["_time_"] = record.pop("_time", 0)
            records.append(record)
        return records

    def get_observe_labels(self) -> dict[str, str]:
        result_tables: list[str] = []
        for data_source in self.data_sources:
            result_table = str(
                getattr(data_source, "table", "")
                or getattr(data_source, "index_set_id", "")
                or getattr(data_source, "alert_name", "")
            )

            if not result_table and data_source.metrics:
                result_table = data_source.metrics[0]["field"]
            result_tables.append(result_table)

        # 上报数据源查询时间指标
        result_tables.sort()
        labels: dict[str, str] = {
            "data_source_label": self.data_sources[0].data_source_label,
            "data_type_label": self.data_sources[0].data_type_label,
            "role": settings.ROLE,
            "result_table": "|".join(result_tables),
        }

        return labels

    def use_unify_query(self) -> bool:
        """
        判断使用使用统一查询模块进行查询
        """
        # 数据源是否支持多指标
        if self.data_sources[0].id not in UnifyQueryDataSources + GrayUnifyQueryDataSources:
            return False

        # 如果是多指标，必然会走统一查询模块
        # APM 的灰度仅通过 switch_unify_query 判断
        if len(self.data_sources) > 1 and self.data_sources[0].id not in (
            (DataSourceLabel.BK_APM, DataTypeLabel.LOG),
            (DataSourceLabel.BK_RUM, DataTypeLabel.LOG),
        ):
            return True

        # 如果使用表达式，走统一查询模块
        if len(self.expression.strip()) > 1:
            return True

        # 如果使用了查询函数，比如会走统一查询模块
        if self.data_sources[0].functions:
            return True

        # 灰度切换unify-query判定， 不灰度就全量放开
        if self.data_sources[0].id in GrayUnifyQueryDataSources:
            # 先排除特殊查询： aiops策略定义的特殊查询, 搜索关键字： !!! 特殊逻辑 重要提示 !!!
            # init_by_query_config 逻辑中，metrics列表 正常只有指标(field_name)或者日志关键字(_index)
            # 只有开启灰度的数据源需要定义 using_unify_query 判断
            return self.data_sources[0].switch_unify_query(self.bk_biz_id)

        # 使用特殊函数必须走统一查询模块
        for metric in self.data_sources[0].metrics:
            method = metric["method"].lower()
            if method in AggMethods or method in CpAggMethods:
                return True

        # kubernetes，直接使用查询模块
        is_negative_biz_id = self.bk_biz_id is not None and int(self.bk_biz_id) < 0
        if not self.data_sources[0].table or is_negative_biz_id:
            return True

        # 接入数据平台时，cmdb level表在白名单中的，不走统一查询模块
        # 直接用datasource查询： _query_data_using_datasource
        for data_source in self.data_sources:
            if (
                settings.IS_ACCESS_BK_DATA
                and data_source.is_cmdb_level_query(
                    where=data_source.where, filter_dict=data_source.filter_dict, group_by=data_source.group_by
                )
                and data_source.table in settings.BKDATA_CMDB_LEVEL_TABLES
            ):
                return False
        return True

    def get_unify_query_params(
        self,
        start_time: int = None,
        end_time: int = None,
        time_alignment: bool = True,
        order_by: list[str] | None = None,
        not_time_align: bool = False,
    ):
        """
        生成查询参数
        """
        self.data_sources: list[TimeSeriesDataSource]

        # 子查询配置
        query_list: list[dict] = list(
            chain(*[data_source.to_unify_query_config() for data_source in self.data_sources])
        )

        # 计算查询步长
        step = 0
        for data_source in self.data_sources:
            if data_source.interval:
                step = min([data_source.interval, step]) if step else data_source.interval

        # 目前的默认步长为一分钟
        if not step:
            step = 60

        # 默认表达式
        if not self.expression:
            expression = " or ".join([query["reference_name"] for query in query_list])
        else:
            expression = self.expression

        params = {
            "query_list": query_list,
            "metric_merge": add_expression_functions(expression, self.functions),
            # 使用 unify-query 虚拟时间字段 "_time"，会按 query_list 中的 time_field 替换为真实时间字段。
            # 背景：但在 bkdata / bklog 等以 dtEventTimeStamp 为时间字段的索引上，
            # 硬编码为 time 要么被 uq 静默丢弃（降级为不排序），要么命中 keyword 导致查询报错。
            "order_by": order_by or ["-_time"],
            "step": f"{step}s",
            "space_uid": self.space_uid,
            "bk_tenant_id": self.bk_tenant_id,
            "not_time_align": not_time_align,
        }
        if self.query_output_config:
            params.update(self.query_output_config)

        if start_time and end_time:
            if time_alignment and not not_time_align:
                params["start_time"] = str(time_interval_align(start_time // 1000, step))
                params["end_time"] = str(time_interval_align(end_time // 1000, step))
            else:
                params["start_time"] = str(start_time // 1000)
                params["end_time"] = str(end_time // 1000)

        return params

    @classmethod
    def _index_named_output_records(
        cls, params: dict[str, Any], output: dict[str, Any]
    ) -> dict[tuple[int, tuple[tuple[str, Any], ...]], dict[str, Any]]:
        output_params = {**params, "query_list": [{"reference_name": output.get("reference_name")}]}
        records = cls.process_unify_query_data(output_params, {"series": output.get("series") or []})
        indexed = {}
        for record in records:
            record.pop(output.get("reference_name"), None)
            # PromQL arithmetic drops the metric name; match snapshots by business labels instead.
            dimensions = tuple(
                sorted((key, value) for key, value in record.items() if key not in {"_time_", "_result_", "__name__"})
            )
            key = (record["_time_"], dimensions)
            if key in indexed:
                raise ValueError(f"duplicate named output point: {output.get('reference_name')}")
            indexed[key] = record
        return indexed

    @classmethod
    def process_named_outputs_data(
        cls, params: dict[str, Any], data: dict[str, Any], end_time: int | None = None
    ) -> tuple[list[dict[str, Any]], bool, dict]:
        contract_version = data.get("contract_version")
        if contract_version != "named_outputs/v1":
            raise ValueError(f"unsupported named outputs response contract: {contract_version}")

        legacy_output_ref = params["legacy_output_ref"]
        outputs = data.get("outputs") or []
        outputs_by_ref = {}
        for output in outputs:
            reference_name = output.get("reference_name")
            if not reference_name or reference_name in outputs_by_ref:
                raise ValueError(f"duplicate or empty named output reference: {reference_name}")
            outputs_by_ref[reference_name] = output
        if legacy_output_ref not in outputs_by_ref:
            raise ValueError(f"legacy output is missing: {legacy_output_ref}")

        indexed_outputs = {
            reference_name: cls._index_named_output_records(params, output)
            for reference_name, output in outputs_by_ref.items()
        }
        condition_output = outputs_by_ref[legacy_output_ref]
        condition_records = indexed_outputs[legacy_output_ref]
        records = []
        for key, condition_record in condition_records.items():
            record = dict(condition_record)
            ref_values = {}
            for reference_name, output in outputs_by_ref.items():
                state = output.get("state") or ("PARTIAL" if output.get("is_partial") else "SUCCESS")
                referenced_record = indexed_outputs[reference_name].get(key)
                if referenced_record is None:
                    ref_values[reference_name] = {"state": state if state in {"ERROR", "UNSUPPORTED"} else "MISSING"}
                else:
                    ref_values[reference_name] = {"value": referenced_record.get("_result_"), "state": state}
            record[REF_VALUES_RESERVED_FIELD] = ref_values
            if not params.get("instant") and end_time and record.get("_time_") == end_time:
                continue
            records.append(record)

        condition_state = condition_output.get("state")
        is_partial = bool(condition_output.get("is_partial")) or condition_state in {"PARTIAL", "ERROR"}
        condition_params = {**params, "query_list": [{"reference_name": legacy_output_ref}]}
        series_stat = cls.process_unify_query_series_stat(
            condition_params, {"series": condition_output.get("series") or []}
        )
        return records, is_partial, series_stat

    def _query_unify_query(
        self,
        start_time: int,
        end_time: int,
        limit: int | None = None,
        slimit: int | None = None,
        offset: int | None = None,
        down_sample_range: int | None = "",
        time_alignment: bool = True,
        instant: bool = None,
        not_time_align: bool = False,
    ) -> tuple[list[dict], bool, dict]:
        """
        使用统一查询模块进行查询

        :param start_time: 查询起始时间（秒级时间戳）
        :param end_time: 查询结束时间（秒级时间戳）
        :param limit: 单序列最大点数
        :param slimit: 最大序列数
        :param offset: 分页偏移
        :param down_sample_range: 降采样区间
        :param time_alignment: 是否时间对齐
        :param instant: 是否瞬时查询
        :param not_time_align: 是否关闭时间对齐
        :return: (records, is_partial, series_stat) 三元组
                 - records: 处理后的记录列表（同 process_unify_query_data 返回）
                 - is_partial: 是否仅返回了部分数据
                 - series_stat: 按 (维度, 指标) 聚合的统计，无统计时为 {}

        返回示例：
            (
                [
                    {"bk_target_ip": "127.0.1.12", "_time_": 1657848000000, "_result_": 12.5},
                    {"bk_target_ip": "127.0.1.10", "_time_": 1657848060000, "_result_": 13.1}
                ],
                False,
                {
                    ({"bk_target_ip": "127.0.1.11"}, "_result_"): {
                        "avg": 12.8, "max": 13.1, "min": 12.5, "count": 2
                    }
                }
            )
        """
        is_partial = False
        params = self.get_unify_query_params(start_time, end_time, time_alignment, not_time_align=not_time_align)
        if not params["query_list"]:
            return [], is_partial, {}

        params.update(dict(down_sample_range=down_sample_range, timezone=timezone.get_current_timezone_name()))

        if instant:
            params["instant"] = instant
            # 使用 instant 查询时 step 固定为 1m
            params["step"] = "1m"

        params_json = _truncate_query_statement(json.dumps(params))
        logger.info(f"UNIFY_QUERY: {params_json}")

        with tracer.start_as_current_span("unify_query") as span:
            span.set_attribute("bk.system", "unify_query")
            span.set_attribute("bk.unify_query.statement", params_json)
            data = api.unify_query.query_data(**params)
            if self.query_output_config and "contract_version" in data:
                records, is_partial, series_stat = self.process_named_outputs_data(params, data, end_time=end_time)
            else:
                if self.query_output_config and "series" not in data:
                    raise ValueError("legacy named outputs response is missing series")
                is_partial = data.get("is_partial", False)
                series_stat = self.process_unify_query_series_stat(params, data)
                records = self.process_unify_query_data(params, data, end_time=end_time)
                if self.query_output_config:
                    legacy_output_ref = self.query_output_config["legacy_output_ref"]
                    state = "PARTIAL" if is_partial else "SUCCESS"
                    for record in records:
                        ref_values = {
                            output["reference_name"]: {"state": "UNSUPPORTED"}
                            for output in self.query_output_config["output_list"]
                        }
                        ref_values[legacy_output_ref] = {"value": record.get("_result_"), "state": state}
                        record[REF_VALUES_RESERVED_FIELD] = ref_values
            records = self.process_data_by_datasource(records)
        return records, is_partial, series_stat

    @staticmethod
    def _is_usable_single_table_reference_response(params: dict[str, Any], data: Any) -> bool:
        """校验单显式结果表的 Reference 响应已命中目标路由且未发生部分失败或空样本退化。"""
        query_list: list[dict[str, Any]] = params.get("query_list") or []
        if not isinstance(data, dict) or len(query_list) != 1:
            return False

        # 1. 路由命中校验：零路由（如表未同步至路由表）时 UQ 仍返回 HTTP 200 与空 series，须确认目标表在 result_table_id 中。
        expected_table_id: Any = query_list[0].get("table_id")
        table_ids: Any = data.get("result_table_id")
        if not (isinstance(expected_table_id, str) and expected_table_id and isinstance(table_ids, list)):
            return False
        if expected_table_id not in table_ids:
            return False

        # 2. 完整性校验：拦截 ES 分片部分失败（is_partial 或 QUERY_TS_PARTIAL），但不拒绝其他非致命路由提示码（如字段映射兜底）。
        status: Any = data.get("status")
        if data.get("is_partial") is not False:
            return False
        if status is not None and (not isinstance(status, dict) or status.get("code") == "QUERY_TS_PARTIAL"):
            return False

        # 3. 序列结构校验：合法静默时 series 为空列表；非空时每条序列须携带非空样本点 values。
        series: Any = data.get("series")
        if not isinstance(series, list):
            return False
        return all(
            isinstance(row, dict) and isinstance(row.get("values"), list) and bool(row["values"]) for row in series
        )

    def _execute_reference_using_unify_query(
        self,
        start_time: int,
        end_time: int,
        limit: int | None = None,
        offset: int | None = None,
        time_alignment: bool = True,
        instant: bool | None = None,
        order_by: list[str] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, list[dict[str, Any]]]:
        params: dict[str, Any] = self.get_unify_query_params(start_time, end_time, time_alignment, order_by)
        if not params["query_list"]:
            return params, None, []

        params["timezone"] = timezone.get_current_timezone_name()

        for query in params["query_list"]:
            query.update({"limit": limit or 1, "from": offset or 0})

        if instant:
            params["instant"] = instant
            params["step"] = "1m"

        params_json: str = _truncate_query_statement(json.dumps(params))
        logger.info("UNIFY_QUERY: %s", params_json)
        with tracer.start_as_current_span("unify_query") as span:
            span.set_attribute("bk.system", "unify_query")
            span.set_attribute("bk.unify_query.statement", params_json)
            span.set_attribute("bk.unify_query.api", "query_reference")

            data: dict[str, Any] = api.unify_query.query_reference(**params)
            records: list[dict[str, Any]] = self.process_unify_query_data(params, data, end_time=end_time)
            records = self.process_data_by_datasource(records)
        return params, data, records

    def _query_reference_using_unify_query(
        self,
        start_time: int,
        end_time: int,
        limit: int | None = None,
        offset: int | None = None,
        time_alignment: bool = True,
        instant: bool | None = None,
        order_by: list[str] | None = None,
    ) -> list[dict]:
        """使用统一查询模块进行 Reference 查询（保留 offset 参数兼容 kernel_api 等既有私有入口调用方）。"""
        return self._execute_reference_using_unify_query(
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            offset=offset,
            time_alignment=time_alignment,
            instant=instant,
            order_by=order_by,
        )[2]

    def _query_log_using_unify_query(
        self,
        start_time: int,
        end_time: int,
        limit: int | None = None,
        offset: int | None = None,
        order_by: list[str] | None = None,
        time_alignment: bool = True,
        is_es_batch: bool = False,
        exact_total: bool = False,
    ) -> tuple[list[dict], int | None]:
        params: dict[str, Any] = self.get_unify_query_params(start_time, end_time, time_alignment, order_by)
        if not params["query_list"]:
            return [], 0 if not exact_total else None

        for query in params["query_list"]:
            # 原始日志查询，无需聚合及函数。
            query.update({"function": [], "field_name": "", "time_aggregation": {}})

        params["limit"] = limit or 1
        params["_from"] = offset or 0
        params["timezone"] = timezone.get_current_timezone_name()
        if is_es_batch:
            params["is_es_batch"] = True

        metric_merge = params.get("metric_merge")
        if exact_total:
            # 精确总数协议仅支持单条非聚合原始查询，不接受 metric_merge（包括单别名）。
            params["query_list"][0]["exact_total"] = True
            params.pop("metric_merge", None)

        params_json: str = _truncate_query_statement(json.dumps(params))
        logger.info("UNIFY_QUERY: %s", params_json)
        with tracer.start_as_current_span("unify_query") as span:
            span.set_attribute("bk.system", "unify_query")
            span.set_attribute("bk.unify_query.api", "query_raw")
            span.set_attribute("bk.unify_query.statement", params_json)
            try:
                data = api.unify_query.query_raw(**params)
            except BKAPIError as e:
                if not exact_total:
                    raise
                try:
                    error_response = json.loads(e.data.get("message"))
                except (TypeError, ValueError):
                    raise e
                if not isinstance(error_response, dict) or error_response.get("error") != (
                    "ES exact total request requires one non-aggregated ES raw branch"
                ):
                    raise
                # 自定义事件可能已迁至非 ES 存储；仅协议明确不支持时退回原始查询及 COUNT。
                params = {
                    **params,
                    "query_list": [
                        {key: value for key, value in query.items() if key != "exact_total"}
                        for query in params["query_list"]
                    ],
                    "metric_merge": metric_merge,
                }
                data = api.unify_query.query_raw(**params)
            records: list[dict[str, Any]] = self.process_unify_query_log(params, data)
            records = self.process_log_by_datasource(records)
        total = None
        if data.get("total_exact") is True and type(data.get("total")) is int and data["total"] >= 0:
            total = data["total"]
        return records, total if exact_total else 0

    def _query_scroll_log_using_unify_query(
        self,
        start_time: int,
        end_time: int,
        limit: int | None = None,
        order_by: list[str] | None = None,
        time_alignment: bool = True,
        clear_cache: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        params: dict[str, Any] = self.get_unify_query_params(start_time, end_time, time_alignment, order_by)
        if not params["query_list"]:
            return [], True

        for query in params["query_list"]:
            # 原始日志查询，无需聚合及函数。
            query.update({"function": [], "field_name": "", "time_aggregation": {}})

        params["limit"] = limit or 1
        params["_from"] = 0
        params["timezone"] = timezone.get_current_timezone_name()
        if clear_cache:
            params["clear_cache"] = True

        params_json: str = json.dumps(params)
        logger.info("UNIFY_QUERY: %s", params_json)
        with tracer.start_as_current_span("unify_query") as span:
            span.set_attribute("bk.system", "unify_query")
            span.set_attribute("bk.unify_query.api", "query_raw_with_scroll")
            span.set_attribute("bk.unify_query.statement", params_json)
            data: dict[str, Any] = api.unify_query.query_raw_with_scroll(**params)
            records: list[dict[str, Any]] = self.process_unify_query_log(params, data)
            records = self.process_log_by_datasource(records)

        # UQ 命中 0 条路由时 ScrollSession 无分片且 done 返回 False，无目标表空响应直接结束滚动。
        done: bool = bool(data.get("done")) or (data.get("list") == [] and data.get("result_table_id") == [])
        return records, done

    def _translate_promql_named_output_config(self) -> dict:
        """把 query_output_config 的 output_list expression 从 alias 翻译成完整 PromQL。

        平台侧保存的 output_list 里 expression 是 query alias（如 "a"），而 UQ 的
        /query/ts/promql 要求 expression 是完整 PromQL，因此查询前需要翻译：
        - legacy 输出（reference_name == legacy_output_ref）-> 编译后的 promql（检测值）
        - 非 legacy 输出 -> 对应 alias 的原始 promql
        """
        legacy_output_ref = self.query_output_config["legacy_output_ref"]
        translated = []
        for output in self.query_output_config["output_list"]:
            reference_name = output["reference_name"]
            if reference_name == legacy_output_ref:
                translated_expression = self.data_sources[0].promql
            else:
                translated_expression = self.promql_output_map[output["expression"].strip()]
            translated.append({"reference_name": reference_name, "expression": translated_expression})
        return {
            "response_contract": self.query_output_config["response_contract"],
            "legacy_output_ref": legacy_output_ref,
            "output_list": translated,
        }

    def _query_data_using_datasource(
        self,
        start_time: int,
        end_time: int,
        limit: int | None = None,
        slimit: int | None = None,
        offset: int | None = None,
        with_series_stat: bool = False,
        **kwargs,
    ) -> tuple[list[dict], dict]:
        """
        使用原始数据源进行查询
        """

        all_data = []
        # 多数据源场景下，相同 key 的 stat 会被后者覆盖；当前业务中单次查询通常只有一个数据源
        all_series_stat: dict = {}
        for datasource in self.data_sources:
            if with_series_stat and hasattr(datasource, "query_data_with_stat"):
                data, stat = datasource.query_data_with_stat(
                    start_time=start_time, end_time=end_time, limit=limit, slimit=slimit, offset=offset, **kwargs
                )
                all_series_stat.update(stat)
            else:
                data = datasource.query_data(
                    start_time=start_time, end_time=end_time, limit=limit, slimit=slimit, offset=offset, **kwargs
                )
            if len(self.data_sources) == 1:
                # 如果只有一个指标，就直接将 result 字段当前指标，否则不设置
                for record in data:
                    if not datasource.metrics:
                        continue
                    metric_field = datasource.metrics[0].get("alias") or datasource.metrics[0]["field"]
                    record["_result_"] = record[metric_field]
            # 汇总 data_source 的 partial 状态（PromQL 命名输出会在 query_data 里设置）
            if getattr(datasource, "is_partial", False):
                self.is_partial = True
            all_data.extend(data)

        return all_data, all_series_stat

    def _query_log_using_datasource(
        self,
        start_time: int,
        end_time: int,
        limit: int | None = settings.SQL_MAX_LIMIT,
        offset: int | None = None,
        search_after_key: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        def _query_log(_datasource) -> tuple[list[dict[str, Any]], int]:
            return _datasource.query_log(
                start_time=start_time, end_time=end_time, limit=limit, offset=offset, search_after_key=search_after_key
            )

        if len(self.data_sources) <= 1:
            return _query_log(self.data_sources[0])

        total: int = 0
        data: list[dict[str, Any]] = []
        params_list: list[tuple] = [(datasource,) for datasource in self.data_sources]
        for partial_data, partial_total in ThreadPool().map_ignore_exception(_query_log, params_list):
            total += partial_total
            data.extend(partial_data)

        return data, total

    def _query_data_internal(
        self,
        start_time: int = None,
        end_time: int = None,
        limit: int | None = settings.SQL_MAX_LIMIT,
        slimit: int | None = settings.SQL_MAX_LIMIT,
        offset: int | None = None,
        down_sample_range: str | None = "",
        not_time_align: bool = False,
        *args,
        with_series_stat: bool = False,
        **kwargs,
    ) -> tuple[list[dict], dict]:
        """
        内部统一查询入口：根据配置选择统一查询模块或原始数据源拉取时序数据，
        返回处理后的记录列表与（可选的）序列统计信息。

        :param start_time: 查询起始时间（秒级时间戳）
        :param end_time: 查询结束时间（秒级时间戳）
        :param limit: 单序列最大点数
        :param slimit: 最大序列数
        :param offset: 分页偏移
        :param down_sample_range: 降采样区间
        :param not_time_align: 是否关闭时间对齐
        :param args: 透传位置参数
        :param with_series_stat: 是否返回序列统计（avg/max/min/count 等）
        :param kwargs: 透传关键字参数（如 instant、time_alignment）
        :return: (records, series_stat) 二元组
                 - records: 处理后的记录列表（同 process_unify_query_data 返回）
                 - series_stat: with_series_stat=True 时的序列统计，否则为 {}

        返回示例（with_series_stat=False）:
            (
                [
                    {"bk_target_ip": "127.0.1.12", "_time_": 1657848000000, "_result_": 12.5},
                    {"bk_target_ip": "127.0.1.10", "_time_": 1657848060000, "_result_": 13.1}
                ],
                {}
            )

        返回示例（with_series_stat=True）:
            (
                [
                    {"bk_target_ip": "127.0.1.11", "_time_": 1657848000000, "_result_": 12.5},
                    {"bk_target_ip": "127.0.1.12", "_time_": 1657848060000, "_result_": 13.1}
                ],
                {
                    ({"bk_target_ip": "127.0.1.10"}, "_result_"): {
                        "avg": 12.8, "max": 13.1, "min": 12.5, "count": 2
                    }
                }
            )
        """
        self.is_partial = False
        if not self.data_sources:
            return [], {}

        self.process_data_sources(self.data_sources)

        exc = None
        labels: dict[str, str] = self.get_observe_labels()
        start_time, end_time = self.process_time_range(start_time, end_time)
        series_stat = {}

        # 使用统一查询模块或原始数据源进行查询
        if self.use_unify_query():
            labels["api"] = "unify_query"
            try:
                time_alignment = kwargs.get("time_alignment", True)
                if not_time_align:
                    time_alignment = False
                with metrics.DATASOURCE_QUERY_TIME.labels(**labels).time():
                    data, is_partial, series_stat = self._query_unify_query(
                        start_time=start_time,
                        end_time=end_time,
                        limit=limit,
                        slimit=slimit,
                        down_sample_range=down_sample_range,
                        time_alignment=time_alignment,
                        instant=kwargs.get("instant"),
                        not_time_align=not_time_align,
                    )
                    self.is_partial = is_partial
            except Exception as e:
                exc = e
        else:
            try:
                labels["api"] = "query_api"
                with metrics.DATASOURCE_QUERY_TIME.labels(**labels).time():
                    data, series_stat = self._query_data_using_datasource(
                        start_time=start_time,
                        end_time=end_time,
                        limit=limit,
                        slimit=slimit,
                        offset=offset,
                        with_series_stat=with_series_stat,
                        **kwargs,
                    )
            except Exception as e:
                exc = e

        metrics.DATASOURCE_QUERY_COUNT.labels(**labels, status=metrics.StatusEnum.from_exc(exc), exception=exc).inc()
        metrics.report_all()

        if exc:
            raise exc

        return data, (series_stat if with_series_stat else {})

    def query_data(
        self,
        start_time: int = None,
        end_time: int = None,
        limit: int | None = settings.SQL_MAX_LIMIT,
        slimit: int | None = settings.SQL_MAX_LIMIT,
        offset: int | None = None,
        down_sample_range: str | None = "",
        not_time_align: bool = False,
        *args,
        **kwargs,
    ) -> list[dict]:
        data, _ = self._query_data_internal(
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            slimit=slimit,
            offset=offset,
            down_sample_range=down_sample_range,
            not_time_align=not_time_align,
            *args,
            **kwargs,
        )
        return data

    def query_data_with_stat(
        self,
        start_time: int = None,
        end_time: int = None,
        limit: int | None = settings.SQL_MAX_LIMIT,
        slimit: int | None = settings.SQL_MAX_LIMIT,
        offset: int | None = None,
        down_sample_range: str | None = "",
        not_time_align: bool = False,
        *args,
        **kwargs,
    ) -> dict[str, Any]:
        data, series_stat = self._query_data_internal(
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            slimit=slimit,
            offset=offset,
            down_sample_range=down_sample_range,
            not_time_align=not_time_align,
            with_series_stat=True,
            *args,
            **kwargs,
        )
        return {"series": data, "series_stat": series_stat}

    def _query_reference_internal(
        self,
        start_time: int | None = None,
        end_time: int | None = None,
        limit: int | None = settings.SQL_MAX_LIMIT,
        offset: int | None = None,
        order_by: list[str] | None = None,
        *,
        require_unify_query: bool = False,
        **kwargs,
    ) -> tuple[list[dict[str, Any]], bool]:
        if not self.data_sources:
            return [], False

        self.process_data_sources(self.data_sources)
        use_uq: bool = self.use_unify_query()
        # 要求可信回执的场景（如共享表探活）若未命中 UQ 开关，直接判定不可信由调用方回退，不冒用旧数据源路径。
        if require_unify_query and not use_uq:
            return [], False

        exc: Exception | None = None
        data: list[dict[str, Any]] = []
        is_usable: bool = False
        labels: dict[str, str] = self.get_observe_labels()
        resolved_start, resolved_end = self.process_time_range(start_time, end_time)

        if use_uq:
            labels["api"] = "unify_query"
            try:
                with metrics.DATASOURCE_QUERY_TIME.labels(**labels).time():
                    params, raw_data, data = self._execute_reference_using_unify_query(
                        start_time=resolved_start,
                        end_time=resolved_end,
                        limit=limit,
                        time_alignment=kwargs.get("time_alignment", True),
                        instant=kwargs.get("instant"),
                        order_by=order_by,
                    )
                    if require_unify_query:
                        is_usable = self._is_usable_single_table_reference_response(params, raw_data)
            except Exception as e:
                exc = e
        else:
            labels["api"] = "query_api"
            try:
                with metrics.DATASOURCE_QUERY_TIME.labels(**labels).time():
                    data, _ = self._query_data_using_datasource(
                        start_time=resolved_start, end_time=resolved_end, limit=limit, offset=offset, **kwargs
                    )
            except Exception as e:
                exc = e

        metrics.DATASOURCE_QUERY_COUNT.labels(**labels, status=metrics.StatusEnum.from_exc(exc), exception=exc).inc()
        metrics.report_all()

        if exc:
            raise exc

        return data, is_usable

    def query_reference(
        self,
        start_time: int = None,
        end_time: int = None,
        limit: int | None = settings.SQL_MAX_LIMIT,
        offset: int | None = None,
        order_by: list[str] | None = None,
        *args,
        **kwargs,
    ) -> list[dict]:
        return self._query_reference_internal(
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            offset=offset,
            order_by=order_by,
            **kwargs,
        )[0]

    def query_reference_with_status(
        self,
        start_time: int | None = None,
        end_time: int | None = None,
        limit: int | None = settings.SQL_MAX_LIMIT,
        *,
        time_alignment: bool = True,
        instant: bool | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        """执行单显式结果表的 UnifyQuery Reference 查询并返回 (记录列表, 响应是否完整可信)。"""
        return self._query_reference_internal(
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            require_unify_query=True,
            time_alignment=time_alignment,
            instant=instant,
        )

    def query_log(
        self,
        start_time: int = None,
        end_time: int = None,
        limit: int = None,
        offset: int = None,
        order_by: list[str] | None = None,
        is_es_batch: bool = False,
        *args,
        exact_total: bool = False,
        **kwargs,
    ) -> tuple[list[dict[str, Any]], int | None]:
        if not self.data_sources:
            return [], 0

        exc = None
        labels: dict[str, str] = self.get_observe_labels()
        start_time, end_time = self.process_time_range(start_time, end_time)

        if self.use_unify_query():
            labels["api"] = "unify_query"
            try:
                with metrics.DATASOURCE_QUERY_TIME.labels(**labels).time():
                    data, total = self._query_log_using_unify_query(
                        start_time=start_time,
                        end_time=end_time,
                        limit=limit,
                        offset=offset,
                        order_by=order_by,
                        time_alignment=kwargs.get("time_alignment", True),
                        is_es_batch=is_es_batch,
                        exact_total=exact_total,
                    )
            except Exception as e:
                exc = e
        else:
            try:
                labels["api"] = "query_api"
                with metrics.DATASOURCE_QUERY_TIME.labels(**labels).time():
                    data, total = self._query_log_using_datasource(
                        start_time, end_time, limit, offset, kwargs.get("search_after_key")
                    )
                    if exact_total:
                        # 旧数据源接口没有精确性回执，保留调用方原有 COUNT 查询。
                        total = None
            except Exception as e:
                exc = e

        metrics.DATASOURCE_QUERY_COUNT.labels(**labels, status=metrics.StatusEnum.from_exc(exc), exception=exc).inc()
        metrics.report_all()

        if exc:
            raise exc

        return data, total

    def query_scroll_log(
        self,
        start_time: int | None = None,
        end_time: int | None = None,
        limit: int | None = None,
        order_by: list[str] | None = None,
        time_alignment: bool = True,
        clear_cache: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        if not self.data_sources:
            return [], True

        exc: Exception | None = None
        data: list[dict[str, Any]] = []
        done: bool = True
        labels: dict[str, str] = self.get_observe_labels()
        resolved_start_time, resolved_end_time = self.process_time_range(start_time, end_time)

        if self.use_unify_query():
            labels["api"] = "unify_query"
            try:
                with metrics.DATASOURCE_QUERY_TIME.labels(**labels).time():
                    data, done = self._query_scroll_log_using_unify_query(
                        start_time=resolved_start_time,
                        end_time=resolved_end_time,
                        limit=limit,
                        order_by=order_by,
                        time_alignment=time_alignment,
                        clear_cache=clear_cache,
                    )
            except Exception as e:
                exc = e
        else:
            labels["api"] = "query_api"
            try:
                with metrics.DATASOURCE_QUERY_TIME.labels(**labels).time():
                    data, _ = self._query_log_using_datasource(resolved_start_time, resolved_end_time, limit, offset=0)
            except Exception as e:
                exc = e

        metrics.DATASOURCE_QUERY_COUNT.labels(**labels, status=metrics.StatusEnum.from_exc(exc), exception=exc).inc()
        metrics.report_all()

        if exc is not None:
            raise exc

        return data, done

    def _query_dimensions_using_unify_query(
        self,
        dimension_field: list[str] | str,
        limit: int,
        start_time: int | None,
        end_time: int | None,
        *args: Any,
        **kwargs: Any,
    ) -> list[Any]:
        data_source: DataSource = copy.copy(self.data_sources[0])
        data_source.group_by = [dimension_field] if isinstance(dimension_field, str) else dimension_field[:]
        config: dict[str, Any] = data_source.to_unify_query_config()[0]
        keys: list[str] = config["dimensions"][:1]
        if not keys:
            return self._query_dimensions_using_datasource(
                dimension_field=dimension_field,
                limit=limit,
                start_time=start_time,
                end_time=end_time,
                *args,
                **kwargs,
            )

        start_time, end_time = self.process_time_range(start_time, end_time)
        space_uid: str | None = kwargs["space_uid"] if "space_uid" in kwargs else self.space_uid
        params: dict[str, Any] = {
            "info_type": "tag_values",
            "data_source": config["data_source"],
            "table_id": config["table_id"],
            "keys": keys,
            "space_uid": space_uid,
            "bk_tenant_id": self.bk_tenant_id,
            "start_time": str(start_time // 1000),
            "end_time": str(end_time // 1000),
            "limit": limit,
        }
        if config.get("field_name"):
            params["metric_name"] = config["field_name"]
        if config.get("conditions"):
            params["conditions"] = config["conditions"]

        response: dict[str, Any] = api.unify_query.get_dimension_data(**params)
        return response["values"].get(keys[0], [])

    def _query_dimensions_using_datasource(
        self,
        dimension_field: list[str] | str,
        limit: int,
        start_time: int | None,
        end_time: int | None,
        *args: Any,
        **kwargs: Any,
    ) -> list[Any] | dict[str, Any]:
        data_source: DataSource = self.data_sources[0]
        return data_source.query_dimensions(
            dimension_field=dimension_field,
            limit=limit,
            start_time=start_time,
            end_time=end_time,
            *args,
            **kwargs,
        )

    def query_dimensions(
        self,
        dimension_field: list[str] | str,
        limit: int,
        start_time: int | None,
        end_time: int | None,
        *args: Any,
        **kwargs: Any,
    ) -> list[Any] | dict[str, Any]:
        """
        查询维度
        """
        if not self.data_sources:
            return []

        if len(self.data_sources) > 1:
            if isinstance(dimension_field, list):
                dimension_field = dimension_field[0]
            points = self.query_data(start_time, end_time)
            dimensions = set()
            for point in points:
                dimension = point.get(dimension_field)
                if dimension is None:
                    continue
                dimensions.add(dimension)
            return list(dimensions)

        exc: Exception | None = None
        data: list[Any] | dict[str, Any] = []
        labels: dict[str, str] = self.get_observe_labels()
        data_source: DataSource = self.data_sources[0]
        query_dimension: Callable[..., list[Any] | dict[str, Any]]
        if data_source.supports_unify_query_dimensions and self.use_unify_query():
            labels["api"] = "unify_query"
            query_dimension = self._query_dimensions_using_unify_query
        else:
            labels["api"] = "query_api"
            query_dimension = self._query_dimensions_using_datasource

        try:
            with metrics.DATASOURCE_QUERY_TIME.labels(**labels).time():
                data = query_dimension(
                    dimension_field=dimension_field,
                    limit=limit,
                    start_time=start_time,
                    end_time=end_time,
                    *args,
                    **kwargs,
                )
        except Exception as error:
            exc = error

        metrics.DATASOURCE_QUERY_COUNT.labels(**labels, status=metrics.StatusEnum.from_exc(exc), exception=exc).inc()
        metrics.report_all()

        if exc:
            raise exc

        return data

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
import datetime
import functools
import json
import logging
import operator
from collections import defaultdict
from collections.abc import Callable
from typing import Any


from django.db.models import Q
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy
from opentelemetry.semconv.resource import ResourceAttributes
from opentelemetry.semconv.trace import SpanAttributes
from rest_framework import serializers

from api.cmdb.define import Host
from apm_web.constants import (
    COLLECT_SERVICE_CONFIG_KEY,
    AlertLevel,
    AlertStatus,
    ApdexCachedEnum,
    CategoryCachedEnum,
    DataStatus,
    SceneEventKey,
    ServiceStatus,
    ServiceStatusCachedEnum,
    TopoNodeKind,
    component_filter_mapping,
    component_where_mapping,
)
from apm_web.db.db_utils import get_service_from_params
from apm_web.handlers import metric_group
from apm_web.handlers.component_handler import ComponentHandler
from apm_web.handlers.host_handler import HostHandler
from apm_web.handlers.metric_group import PreCalculateHelper
from apm_web.handlers.service_handler import ServiceHandler
from apm_web.handlers.span_handler import SpanHandler
from apm_web.icon import get_icon
from apm_web.metric.constants import ErrorMetricCategory, StatisticsMetric, ProcessorHookType
from apm_web.metric.handler import call_analysis, statistics, top_n
from apm_web.metric_handler import (
    ApdexInstance,
    ApdexRange,
    AvgDurationInstance,
    DurationBucket,
    ErrorRateInstance,
    RequestCountInstance,
)
from apm_web.metrics import ENDPOINT_DETAIL_LIST, ENDPOINT_LIST, INSTANCE_LIST
from apm_web.models import ApmMetaConfig, Application
from apm_web.resources import AsyncColumnsListResource, ServiceAndComponentCompatibleResource
from apm_web.serializers import AsyncSerializer
from apm_web.topo.handle.relation.relation_metric import RelationMetricHandler
from apm_web.utils import (
    Calculator,
    fill_series,
    fill_unify_query_series,
    get_bar_interval_number,
    get_interval_number,
    handle_filter_fields,
)
from bkmonitor.data_source import filter_dict_to_conditions, q_to_dict
from bkmonitor.data_source.utils.statistics import merge_records, process_growth_rates, process_proportions
from bkmonitor.share.api_auth_resource import ApiAuthResource
from bkmonitor.utils import group_by
from bkmonitor.utils.common_utils import format_percent
from bkmonitor.utils.thread_backend import InheritParentThread, ThreadPool, run_threads
from bkmonitor.utils.time_tools import parse_time_compare_abbreviation
from constants.apm import (
    TraceMetric,
    OtlpKey,
    SpanKindCachedEnum,
    TelemetryDataType,
    CallSide,
)
from core.drf_resource import Resource, api, resource
from core.unit import load_unit
from monitor_web.collecting.constant import CollectStatus
from monitor_web.scene_view.resources import GetHostOrTopoNodeDetailResource
from monitor_web.scene_view.resources.base import PageListResource
from monitor_web.scene_view import table_format
from apm_web.metric import serializers as metric_serializers

logger = logging.getLogger(__name__)


class UnifyQueryResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        start_time = serializers.IntegerField(label="开始时间")
        end_time = serializers.IntegerField(label="结束时间")
        unify_query_param = serializers.DictField(label="统一接口参数")

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]

        try:
            application = Application.objects.get(app_name=validated_request_data["app_name"], bk_biz_id=bk_biz_id)
        except Application.DoesNotExist:
            raise ValueError("Application does not exist")
        metric_result_table_id = application.metric_result_table_id
        unify_query_param = validated_request_data["unify_query_param"]
        for query_config in unify_query_param.get("query_configs", []):
            query_config["table"] = metric_result_table_id

        for param_key in ["start_time", "end_time", "bk_biz_id"]:
            unify_query_param[param_key] = validated_request_data[param_key]

        return resource.grafana.graph_unify_query(validated_request_data["unify_query_param"])


class DynamicUnifyQueryResource(Resource, call_analysis.PreCalculateHelperMixin):
    """
    组件指标值查询
    不同分类的组件 查询unify-query参数会有所变化
    支持以下类型：
    1. 普通服务：不处理
    2. 组件服务：增加 predicate_value 等查询参数
    3. 自定义服务：增加 peer_service 等查询参数
    参数解释:
    alias_prefix / alias_suffix: 用于控制主被调需要调转的时候 例如进入了 xxx-mysql 时页面显示的是被调但是实际查询走的是主调查询
    fill_bar: 补充柱子，让页面上所有指标图标的柱子数量一致，能够让页面实现多图表联动
    extra_filter_dict: 额外的查询条件，有时候只知道 service_name 并不能获取所有的查询条件。
                       例如在接口页面，接口区分了类型(如 celery等)但是此时 node 并没有这个信息所有需要别的地方传进来。
    """

    RequestSerializer = metric_serializers.DynamicUnifyQueryRequestSerializer

    def perform_request(self, validate_data):
        unify_query_params = {
            **validate_data["unify_query_param"],
            "start_time": validate_data["start_time"],
            "end_time": validate_data["end_time"],
            "bk_biz_id": validate_data["bk_biz_id"],
        }

        require_fill_series = False

        # 替换自定义统计指标方法
        custom_metric_methods = validate_data["unify_query_param"].pop("custom_metric_methods", None)
        if custom_metric_methods:
            for config in unify_query_params["query_configs"]:
                self.fill_custom_metric_method(config, custom_metric_methods)

        if validate_data.get("fill_bar"):
            interval = self.get_bar_interval(
                validate_data["start_time"],
                validate_data["end_time"],
            )
            for config in unify_query_params["query_configs"]:
                config["interval"] = interval

            require_fill_series = True

        if validate_data.get("group_by_limit") and validate_data["group_by_limit"].get("enabled", True):
            group_limit_filter_dict = QueryDimensionsByLimitResource().perform_request(
                {
                    "bk_biz_id": validate_data["bk_biz_id"],
                    "app_name": validate_data["app_name"],
                    "method": validate_data["group_by_limit"]["method"],
                    "metric_group_name": validate_data["group_by_limit"]["metric_group_name"],
                    "metric_cal_type": validate_data["group_by_limit"]["metric_cal_type"],
                    "group_by": unify_query_params["query_configs"][0]["group_by"],
                    "limit": validate_data["group_by_limit"]["limit"],
                    "filter_dict": validate_data["group_by_limit"]["filter_dict"],
                    "options": validate_data["group_by_limit"]["options"],
                    "start_time": validate_data["start_time"],
                    "end_time": validate_data["end_time"],
                    "with_filter_dict": True,
                }
            )["extra_filter_dict"]
            validate_data["extra_filter_dict"].update(group_limit_filter_dict)

        if validate_data.get("extra_filter_dict"):
            for config in unify_query_params["query_configs"]:
                config["filter_dict"].update(validate_data["extra_filter_dict"])

        self._run_processors(ProcessorHookType.BEFORE_REQUEST.value, unify_query_params, None, validate_data)

        if not validate_data.get("service_name"):
            return self.fill_unit_and_series(
                unify_query_params,
                resource.grafana.graph_unify_query(unify_query_params),
                validate_data,
                require_fill_series,
            )

        node = ServiceHandler.get_node(
            validate_data["bk_biz_id"],
            validate_data["app_name"],
            validate_data["service_name"],
            raise_exception=False,
        )
        if not node:
            return self.fill_unit_and_series(
                unify_query_params,
                resource.grafana.graph_unify_query(unify_query_params),
                validate_data,
                require_fill_series,
            )

        if ComponentHandler.is_component_by_node(node):
            # 替换service_name
            pure_service_name = ComponentHandler.get_component_belong_service(validate_data["service_name"])

            if node["extra_data"]["category"] not in component_where_mapping:
                raise ValueError(_lazy(f"组件指标值查询不支持{validate_data['category']}分类"))

            # 追加where条件
            for config in unify_query_params["query_configs"]:
                # 增加组件实例查询条件
                if validate_data.get("component_instance_id"):
                    contain_or_condition = any(i.get("condition", "and") == "or" for i in config["where"])
                    if contain_or_condition:
                        # 如果包含 or 条件 那么不能使用 where 构建查询了因为 where 不支持 (a OR b) AND c 的查询
                        filter_dict = ComponentHandler.get_component_instance_query_dict(
                            validate_data["bk_biz_id"],
                            validate_data["app_name"],
                            node["extra_data"]["kind"],
                            node["extra_data"]["category"],
                            validate_data["component_instance_id"],
                        )
                        config["filter_dict"].update(filter_dict)
                    else:
                        component_filter = ComponentHandler.get_component_instance_query_params(
                            validate_data["bk_biz_id"],
                            validate_data["app_name"],
                            node["extra_data"]["kind"],
                            node["extra_data"]["category"],
                            validate_data["component_instance_id"],
                            config["where"],
                            template=ComponentHandler.unify_query_operator,
                            key_generator=OtlpKey.get_metric_dimension_key,
                        )
                        config["where"] += component_filter

                else:
                    # 没有组件实例时 单独添加组件类型的条件
                    filter_dict = component_filter_mapping[node["extra_data"]["category"]]
                    config["filter_dict"].update(
                        json.loads(
                            json.dumps(filter_dict).replace("{predicate_value}", node["extra_data"]["predicate_value"])
                        )
                    )

            # 替换service名称
            unify_query_params = json.loads(
                json.dumps(unify_query_params).replace(validate_data["service_name"], pure_service_name)
            )
        elif ServiceHandler.is_remote_service_by_node(node):
            pure_service_name = ServiceHandler.get_remote_service_origin_name(validate_data["service_name"])
            for config in unify_query_params["query_configs"]:
                config["filter_dict"]["peer_service"] = pure_service_name
                config["filter_dict"].pop("service_name", None)
            # 替换service名称
            unify_query_params = json.loads(
                json.dumps(unify_query_params).replace(validate_data["service_name"], pure_service_name)
            )

        return self.fill_unit_and_series(
            unify_query_params,
            resource.grafana.graph_unify_query(unify_query_params),
            validate_data,
            require_fill_series,
            node=node,
        )

    @classmethod
    def _process_map(cls) -> dict[str, Callable]:
        return {
            "format_percent": cls.format_percent,
            "fill_empty_dimensions": cls.fill_empty_dimensions,
            "recovery_query_metadata": cls._recovery_query_metadata,
            "process_pre_calculate": cls._process_rpc_pre_calculate,
        }

    @classmethod
    def _run_processors(cls, hook: str, query_params, response, validate_data):
        processor_map = cls._process_map()
        for processor_info in validate_data["hook_processors"].get(hook) or []:
            processor = processor_map.get(processor_info["name"])
            if processor is None:
                continue
            processor(query_params, response, validate_data, **processor_info.get("options", {}))

    @classmethod
    def _process_rpc_pre_calculate(cls, query_params, response, validate_data, app_config_key=None):
        """预计算处理
        处理流程
        1）在给定的 app_config_key 下找到应用配置。
        2）尝试找到预计算指标。
        3）查询参数处理：替换 rt / 指标、去掉可能存在的 increase。
        :param query_params:
        :param response:
        :param validate_data:
        :param app_config_key:
        :return:
        """
        helper: PreCalculateHelper | None = cls.get_helper_or_none(
            validate_data["bk_biz_id"], validate_data["app_name"], app_config_key
        )
        if helper is None:
            return

        # 备份原查询
        validate_data["table_map"] = {}
        validate_data["metric_map"] = {}
        validate_data["backup_query_params"] = copy.deepcopy(query_params)

        used_labels: list[str] = []
        is_pre_cal_hit: bool = False
        is_time_shift_exists: bool = False
        service_names: list[str] | None = None
        for query_config in query_params["query_configs"]:
            used_labels.extend(query_config.get("group_by") or [])
            for cond in query_config.get("where") or []:
                used_labels.append(cond["key"])
                if cond["key"] == "service_name":
                    service_names = cond.get("value")

            table_id: str = query_config["table"]
            metric: str = query_config["metrics"][0]["field"]

            functions: list[dict[str, Any]] = []
            increase_function: dict[str, Any] | None = None
            time_shift_function: dict[str, Any] = {"id": "time_shift", "params": [{"id": "n", "value": None}]}
            for func in query_config.get("functions") or []:
                if func["id"] == "increase":
                    increase_function = func
                    continue

                if func["id"] == "time_shift":
                    time_shift_function = func
                    continue

                functions.append(func)

            query_config["functions"] = functions

            origin_time_shift: str | None = None
            try:
                origin_time_shift = time_shift_function["params"][0]["value"]
                if origin_time_shift:
                    is_time_shift_exists = True
            except (KeyError, IndexError):
                time_shift_function["params"] = [{"id": "n", "value": None}]

            filter_labels = [
                cond["key"] for cond in filter_dict_to_conditions(query_config.get("filter_dict") or {}, [])
            ]
            result: dict[str, Any] = helper.router(
                table_id,
                metric,
                [*used_labels, *filter_labels],
                query_params["start_time"],
                query_params["end_time"],
                origin_time_shift,
                service_names,
            )
            if not result["is_hit"]:
                if increase_function:
                    query_config["functions"].append(increase_function)
                if time_shift_function["params"][0]["value"] is not None:
                    query_config["functions"].append(time_shift_function)
                continue

            is_pre_cal_hit = True
            query_config["functions"].append(time_shift_function)
            time_shift_function["params"][0]["value"] = helper.adjust_time_shift(origin_time_shift)

            # 更换 rt 及 metric
            validate_data["table_map"][result["table_id"]] = query_config["table"]
            validate_data["metric_map"][result["metric"]] = query_config["metrics"][0]["field"]

            query_config["table"] = result["table_id"]
            query_config["metrics"][0]["field"] = result["metric"]

            if result.get("filter_dict"):
                query_config["where"] = filter_dict_to_conditions(
                    result["filter_dict"], query_config.get("where") or []
                )

            # 去掉可能存在的 data_label
            query_config.pop("data_label", None)

        if is_pre_cal_hit and not is_time_shift_exists:
            query_params["start_time"], query_params["end_time"] = helper.adjust_time_range(
                query_params["start_time"], query_params["end_time"]
            )

    @classmethod
    def fill_empty_dimensions(cls, query_params, response, validate_data, **kwargs):
        try:
            dimension_fields: list[str] = validate_data["unify_query_param"]["query_configs"][0]["group_by"]
        except (IndexError, KeyError):
            # 找不到 group by，就不做填充了
            return

        for i in response.get("series", []):
            if "dimensions" not in i:
                continue
            # 不存在的维度补空值（""）、按 groupBy 顺序对齐 dimensions
            i["dimensions"] = {dimension: i["dimensions"].get(dimension) or "" for dimension in dimension_fields}

    @classmethod
    def format_percent(cls, query_params, response, validate_data, precision: int = 2, sig_fig_cnt: int = 2):
        for i in response.get("series", []):
            datapoints = []
            for dp in i.get("datapoints") or []:
                percent, timestamp = dp
                if percent is None:
                    datapoints.append(dp)
                else:
                    datapoints.append(
                        (format_percent(percent, precision=precision, sig_fig_cnt=sig_fig_cnt), timestamp)
                    )
            i["datapoints"] = datapoints

    @classmethod
    def _recovery_query_metadata(cls, query_params, response, validate_data):
        """还原查询元数据信息
        预计算等逻辑对指标、结果表的路由查询不应暴露给用户，跳转数据检索/告警配置正常还是走原指标。
        """
        backup_query_params: dict[str, Any] | None = validate_data.get("backup_query_params")
        if not backup_query_params:
            return

        response["query_config"] = backup_query_params

        table_metric_map: dict[str, str] = {**validate_data.get("table_map", {}), **validate_data.get("metric_map", {})}
        if not table_metric_map:
            return

        recovery_metrics: list[dict[str, Any]] = []
        for metric in response.get("metrics") or []:
            metric_json = json.dumps(metric)
            for old, new in table_metric_map.items():
                metric_json = metric_json.replace(old, new)
            recovery_metrics.append(json.loads(metric_json))

        response["metrics"] = recovery_metrics

    @classmethod
    def fill_unit_and_series(cls, query_params, response, validate_data, require_fill_series=False, node=None):
        """补充单位、时间点、展示名称"""
        unit = validate_data.get("unit")
        start_time = validate_data["start_time"]
        end_time = validate_data["end_time"]

        if require_fill_series:
            interval = cls.get_bar_interval(
                validate_data["start_time"],
                validate_data["end_time"],
            )
            response = {
                "metrics": response.get("metrics"),
                "series": fill_unify_query_series(response.get("series", []), start_time, end_time, interval),
            }

        if validate_data.get("unit"):
            for i in response.get("series", []):
                i["unit"] = unit

        if validate_data.get("alias_prefix") and node:
            # 如果同时配置了 alias 判断类型和后缀 则进行更名
            prefix = validate_data["alias_prefix"]
            suffix = validate_data.get("alias_suffix", "")

            if ComponentHandler.is_component_by_node(node) or ServiceHandler.is_remote_service_by_node(node):
                # 如果是组件类服务或者自定义服务 将图表的主调改为被调
                prefix = {CallSide.CALLEE.value: CallSide.CALLER, CallSide.CALLER.value: CallSide.CALLEE}[prefix].label
            else:
                prefix = CallSide.from_value(prefix).label
            for i in response.get("series", []):
                i["target"] = prefix + _(f"{suffix}")

        # 添加处理后的 unifyQuery 参数 用于给前端实现跳转到指标检索
        response["query_config"] = query_params

        cls._run_processors(ProcessorHookType.AFTER_RESPONSE.value, query_params, response, validate_data)

        return response

    @classmethod
    def fill_custom_metric_method(cls, config, custom_metric_methods):
        if not custom_metric_methods:
            return
        metric_functions = {func["id"]: func for func in config.get("functions", []) if func.get("id")}
        for metric in config.get("metrics", []):
            if metric["method"] in custom_metric_methods:
                custom_method_config = custom_metric_methods[metric["method"]]
                metric["method"] = custom_method_config["method"]
                metric_functions[custom_method_config["function"]["id"]] = custom_method_config["function"]
        config["functions"] = list(metric_functions.values())

    @classmethod
    def get_bar_interval(cls, start_time: int, end_time: int) -> int:
        """获取时间间隔

        因为数据是以一分钟的间隔聚合的，所以返回的间隔需要是 60 的倍数
        柱子数在默认值 30 的上下浮动
        """
        return round(get_bar_interval_number(start_time, end_time) / 60) * 60


class ServiceListResource(PageListResource):
    """服务列表接口"""

    def get_columns(self, column_type=None):
        return [
            table_format.CollectTableFormat(
                id="collect",
                name="",
                checked=True,
                width=40,
                api="apm_metric.collectService",
                params_get=lambda item: {
                    "service_name": item["service_name"],
                    "app_name": item["app_name"],
                },
                filterable=False,
                disabled=True,
            ),
            table_format.SyncTimeLinkTableFormat(
                id="service_name",
                min_width=200,
                name=_lazy("服务名称"),
                checked=True,
                url_format="/service/?filter-service_name={service_name}&filter-app_name={app_name}",
                icon_get=lambda row: get_icon(row["category"]),
                sortable=True,
                disabled=True,
            ),
            table_format.StringTableFormat(
                id="type",
                name=_lazy("类型"),
                checked=False,
                filterable=True,
                display_handler=lambda d: d.get("view_mode") == self.RequestSerializer.VIEW_MODE_SERVICES,
            ),
            table_format.StringTableFormat(
                id="language",
                name=_lazy("语言"),
                checked=False,
                filterable=True,
                display_handler=lambda d: d.get("view_mode") == self.RequestSerializer.VIEW_MODE_SERVICES,
            ),
            table_format.DataPointsTableFormat(
                id="request_count",
                name=_lazy("调用次数"),
                checked=True,
                asyncable=True,
                min_width=160,
            ),
            table_format.DataPointsTableFormat(
                id="error_rate",
                name=_lazy("错误率"),
                checked=True,
                asyncable=True,
                unit="percentunit",
                min_width=160,
            ),
            table_format.DataPointsTableFormat(
                id="avg_duration",
                name=_lazy("平均响应耗时"),
                checked=True,
                unit="ns",
                asyncable=True,
                min_width=160,
            ),
            # 2025-10-13 临时去掉 bk_apm_duration_bucket 指标，以及页面对应的pXX展示，待新方案上线后再放开，预计半年后
            # NumberTableFormat(
            #     id="p50",
            #     name=_lazy("P50"),
            #     checked=True,
            #     unit="ns",
            #     decimal=2,
            #     asyncable=True,
            #     width=80,
            # ),
            # NumberTableFormat(
            #     id="p90",
            #     name=_lazy("P90"),
            #     checked=True,
            #     unit="ns",
            #     decimal=2,
            #     asyncable=True,
            #     width=80,
            # ),
            # 四个数据状态 ↓
            table_format.DataStatusTableFormat(
                id="metric_data_status",
                name=_lazy("指标"),
                width=55,
                checked=True,
                filterable=False,
                props={
                    "align": "center",
                },
                asyncable=True,
            ),
            table_format.DataStatusTableFormat(
                id="log_data_status",
                name=_lazy("日志"),
                width=55,
                checked=True,
                filterable=False,
                props={
                    "align": "center",
                },
                asyncable=True,
            ),
            table_format.DataStatusTableFormat(
                id="trace_data_status",
                name=_lazy("调用链"),
                width=70,
                checked=True,
                filterable=False,
                props={
                    "align": "center",
                },
                asyncable=True,
            ),
            table_format.DataStatusTableFormat(
                id="profiling_data_status",
                name=_lazy("性能分析"),
                width=80,
                checked=True,
                filterable=False,
                props={
                    "align": "center",
                },
                asyncable=True,
            ),
            table_format.NumberTableFormat(
                id="strategy_count",
                name=_lazy("策略数"),
                checked=True,
                decimal=0,
                asyncable=True,
                display_handler=lambda d: d.get("view_mode") == self.RequestSerializer.VIEW_MODE_SERVICES,
            ),
            table_format.StatusTableFormat(
                id="alert_status",
                name=_lazy("告警状态"),
                checked=True,
                status_map_cls=ServiceStatusCachedEnum,
                asyncable=True,
                display_handler=lambda d: d.get("view_mode") == self.RequestSerializer.VIEW_MODE_SERVICES,
            ),
            table_format.LinkListTableFormat(
                id="operation",
                name=_lazy("操作"),
                checked=True,
                links=[
                    table_format.LinkTableFormat(
                        id="config",
                        name=_lazy("配置"),
                        url_format="/service-config?app_name={app_name}&service_name={service_name}",
                    ),
                ],
                disabled=True,
                width=80,
                link_handler=lambda i: i.get("kind") in [TopoNodeKind.SERVICE, TopoNodeKind.REMOTE_SERVICE],
            ),
        ]

    class RequestSerializer(serializers.Serializer):
        # 服务列表有两种观察模式 一种是首页 另一个是服务列表 两个返回的 columns 不一致 所以加以区分
        VIEW_MODE_HOME = "page_home"
        VIEW_MODE_SERVICES = "page_services"

        VIEW_MODE_CHOICES = (
            (VIEW_MODE_HOME, "首页"),
            (VIEW_MODE_SERVICES, "服务列表页"),
        )

        class FieldConditionSerializer(serializers.Serializer):
            key = serializers.CharField()
            value = serializers.ListField(child=serializers.CharField(), min_length=1)

        bk_biz_id = serializers.IntegerField(label=_("业务id"))
        app_name = serializers.CharField(label=_("应用名称"))
        keyword = serializers.CharField(required=False, label=_("查询关键词"), allow_blank=True)
        start_time = serializers.IntegerField(label=_("数据开始时间"))
        end_time = serializers.IntegerField(label=_("数据结束时间"))
        page = serializers.IntegerField(required=False, label=_("页码"))
        page_size = serializers.IntegerField(required=False, label=_("每页条数"))
        sort = serializers.CharField(required=False, label=_("排序方式"), allow_blank=True)
        filter = serializers.CharField(label=_("分类过滤条件"), default="all", allow_blank=True)
        filter_dict = serializers.DictField(label=_("筛选条件"), default={})
        field_conditions = serializers.ListField(default=[], label=_("or 条件列表"), child=FieldConditionSerializer())
        view_mode = serializers.ChoiceField(
            label=_("展示模式"),
            choices=VIEW_MODE_CHOICES,
            default=VIEW_MODE_SERVICES,
        )
        include_data_status = serializers.BooleanField(label=_("是否包含数据状态"), default=False)

        def validate(self, attrs):
            res = super().validate(attrs)
            if not res.get("filter"):
                # 兼容服务 tab 页面前端无法传递 all 的问题
                res["filter"] = "all"
            return res

    def get_filter_fields(self):
        return ["service_name", "language", "type"]

    def get_sort_fields(self):
        return ["-collect"]

    class FieldStatistics:
        """根据字段统计"""

        key = None
        all_fields = None
        ignore_ids = {}

        @classmethod
        def list_filter_fields(cls, services):
            count_mapping = defaultdict(int)
            for item in services:
                if item.get(cls.key):
                    count_mapping[item[cls.key]] += 1
            res = []
            if cls.all_fields:
                for f in cls.all_fields:
                    if f["id"] in cls.ignore_ids:
                        continue

                    res.append(
                        {
                            "id": f["id"],
                            "name": _(f["name"]),
                            "count": count_mapping[f["id"]],
                        }
                    )
            else:
                for k, v in count_mapping.items():
                    res.append(
                        {
                            "id": k,
                            "name": k,
                            "count": v,
                        }
                    )
            return res

        @classmethod
        def filter_by_fields(cls, values, services):
            res = []
            for i in services:
                if i.get(cls.key) in values:
                    res.append(i)
            return res

    class StatisticsCategory(FieldStatistics):
        key = "category"
        name = _("分类")
        all_fields = CategoryCachedEnum.get_filter_fields()
        ignore_ids = ["all"]

    class StatisticsLanguage(FieldStatistics):
        key = "language"
        name = _("语言")

    class StatisticsApplyModule:
        key = "apply_module"
        name = _("数据上报")

        @classmethod
        def list_filter_fields(cls, services):
            count_mapping = defaultdict(int)
            # 只要功能开启了 就计数
            valid_data_status = [DataStatus.NORMAL, DataStatus.NO_DATA]
            for item in services:
                if item.get("metric_data_status") in valid_data_status:
                    count_mapping["metric"] += 1
                if item.get("log_data_status") in valid_data_status:
                    count_mapping["log"] += 1
                if item.get("trace_data_status") in valid_data_status:
                    count_mapping["trace"] += 1
                if item.get("profiling_data_status") in valid_data_status:
                    count_mapping["profiling"] += 1
            res = []
            for f in TelemetryDataType.get_filter_fields():
                res.append(
                    {
                        "id": f["id"],
                        "name": f["name"],
                        "count": count_mapping[f["id"]],
                    }
                )
            return res

        @classmethod
        def filter_by_fields(cls, values, services):
            res = []
            valid_data_status = [DataStatus.NORMAL, DataStatus.NO_DATA]
            for i in services:
                for j in values:
                    if j == "metric" and i.get("metric_data_status") in valid_data_status:
                        res.append(i)
                    elif j == "log" and i.get("log_data_status") in valid_data_status:
                        res.append(i)
                    elif j == "trace" and i.get("trace_data_status") in valid_data_status:
                        res.append(i)
                    elif j == "profiling" and i.get("profiling_data_status") in valid_data_status:
                        res.append(i)
            return res

    class StatisticsHaveData:
        key = "have_data"
        name = _("数据状态")

        @classmethod
        def list_filter_fields(cls, services):
            # 区分有数据 / 无数据
            module_fields = ["metric", "log", "trace", "profiling"]
            return [
                {
                    "id": "true",
                    "name": _("有数据"),
                    "count": len(
                        [
                            i
                            for i in services
                            if any(i.get(f"{j}_data_status") == DataStatus.NORMAL for j in module_fields)
                        ]
                    ),
                },
                {
                    "id": "false",
                    "name": _("无数据"),
                    "count": len(
                        [
                            i
                            for i in services
                            if all(i.get(f"{j}_data_status") != DataStatus.NORMAL for j in module_fields)
                        ]
                    ),
                },
            ]

        @classmethod
        def filter_by_fields(cls, values, services):
            module_fields = ["metric", "log", "trace", "profiling"]
            res = []
            for i in services:
                ds = any(i.get(f"{j}_data_status") == DataStatus.NORMAL for j in module_fields)
                # 因为前端传过来是字符串 这里进行一次转换
                ds = "true" if ds else "false"
                if ds in values:
                    res.append(i)

            return res

    class Labels:
        key = "labels"
        name = _("自定义标签")

        @classmethod
        def list_filter_fields(cls, services):
            count_mapping = defaultdict(int)
            for i in services:
                for j in i.get("labels", []):
                    count_mapping[j] += 1
            res = []
            for label, c in count_mapping.items():
                res.append({"id": label, "name": label, "count": c})
            return res

        @classmethod
        def filter_by_fields(cls, values, services):
            res = []
            for i in services:
                for v in values:
                    if v in i.get("labels", []):
                        res.append(i)

            return res

    def _get_filter_fields_by_services(self, services, mode=None):
        """根据服务数据获取筛选项目"""
        field_groups = {
            "sync": [
                self.StatisticsCategory,
                self.StatisticsLanguage,
                self.Labels,
            ],
            "async": [
                self.StatisticsApplyModule,
                self.StatisticsHaveData,
            ],
        }
        fields = field_groups.get(mode) or [field for group in field_groups.values() for field in group]
        res = []
        for f in fields:
            res.append({"id": f.key, "name": _(f.name), "data": f.list_filter_fields(services)})
        return res

    def _filter_by_fields(self, services, field_conditions):
        """根据字段过滤进行过滤服务"""
        key_mapping = {
            i.key: i
            for i in [
                self.StatisticsCategory,
                self.StatisticsLanguage,
                self.StatisticsApplyModule,
                self.StatisticsHaveData,
                self.Labels,
            ]
        }
        res = []
        for condition in field_conditions:
            instance = key_mapping.get(condition["key"])
            if instance:
                res.extend(instance.filter_by_fields(condition["value"], services))

        return list({i["service_name"]: i for i in res}.values())

    def perform_request(self, validate_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validate_data["bk_biz_id"]
        app_name = validate_data["app_name"]
        application = Application.objects.get(bk_biz_id=bk_biz_id, app_name=app_name)

        if not application.trace_result_table_id or not application.metric_result_table_id:
            # 接入中应用 返回空数据
            filter_fields = []
            # 获取顶部过滤项 (服务 tab 页)
            if validate_data["view_mode"] == self.RequestSerializer.VIEW_MODE_SERVICES:
                filter_fields = CategoryCachedEnum.get_filter_fields()
            elif validate_data["view_mode"] == self.RequestSerializer.VIEW_MODE_HOME:
                filter_fields = self._get_filter_fields_by_services([])

            paginated_data = self.get_pagination_data([], validate_data)
            paginated_data["filter"] = filter_fields
            return paginated_data

        # 1. 获取服务列表，状态筛选复用本次读取的节点。
        field_condition_keys = {condition.get("key") for condition in validate_data["field_conditions"]}
        include_data_status = validate_data["include_data_status"] or not field_condition_keys.isdisjoint(
            {"apply_module", "have_data"}
        )
        services = ServiceHandler.list_services(application, include_data_status=include_data_status)
        service_names = [i["topo_key"] for i in services]

        # 主动更新一下缓存，防止出现服务数和缓存里数量不一致的问题
        # 这里通过 update 方式，指定字段更新，是为了不自动变更 update_user， update_time 字段
        Application.objects.filter(bk_biz_id=application.bk_biz_id, app_name=application.app_name).update(
            service_count=len(services)
        )

        # 2. 获取服务收藏列表
        collects = CollectServiceResource.get_collect_config(application).config_value

        res = []
        labels_mapping = group_by(
            ApmMetaConfig.list_service_config_values(bk_biz_id, app_name, service_names, "labels"),
            operator.attrgetter("level_key"),
        )
        for service in services:
            # 分类过滤
            if validate_data["filter"] != "all" and validate_data["filter"] != service["extra_data"]["category"]:
                continue
            name = service["topo_key"]
            labels = []
            if ApmMetaConfig.get_service_level_key(bk_biz_id, app_name, name) in labels_mapping:
                labels = json.loads(
                    labels_mapping[ApmMetaConfig.get_service_level_key(bk_biz_id, app_name, name)][0].config_value,
                )
            res_item = {
                "app_name": application.app_name,
                "collect": name in collects,
                "service_name": name,
                "type": CategoryCachedEnum.from_value(service["extra_data"]["category"]).label,
                "language": service["extra_data"]["service_language"] or _("其他语言"),
                "operation": {
                    "config": _lazy("配置"),
                },
                # category 附加数据 不显示
                "category": service["extra_data"]["category"],
                # kind 附加数据 不显示
                "kind": service["extra_data"]["kind"],
                "labels": labels,
            }
            if include_data_status:
                res_item.update(
                    {f"{data_type}_data_status": status for data_type, status in service["data_status"].items()}
                )
            res.append(res_item)

        filter_fields = []
        # 获取顶部过滤项 (服务 tab 页)
        if validate_data["view_mode"] == self.RequestSerializer.VIEW_MODE_SERVICES:
            filter_fields = CategoryCachedEnum.get_filter_fields()
        elif validate_data["view_mode"] == self.RequestSerializer.VIEW_MODE_HOME:
            filter_fields = self._get_filter_fields_by_services(res, mode="sync")

        if validate_data["field_conditions"]:
            res = self._filter_by_fields(res, validate_data["field_conditions"])

        paginated_data = self.get_pagination_data(res, validate_data)
        paginated_data["filter"] = filter_fields
        return paginated_data


class ServiceListAsyncResource(AsyncColumnsListResource):
    """
    服务列表异步接口
    """

    METRIC_MAP = {
        "avg_duration": {"calculation_type": metric_group.CalculationType.AVG_DURATION.value},
        "request_count": {"calculation_type": metric_group.CalculationType.REQUEST_TOTAL.value},
        "error_rate": {"calculation_type": metric_group.CalculationType.EXCEPTION_RATE.value},
        "p50": {
            "metric": functools.partial(
                DurationBucket,
                functions=[{"id": "histogram_quantile", "params": [{"id": "scalar", "value": "0.5"}]}],
            ),
            "ignore_keys": ["le"],
            "type": "instant",
        },
        "p90": {
            "metric": functools.partial(
                DurationBucket,
                functions=[{"id": "histogram_quantile", "params": [{"id": "scalar", "value": "0.9"}]}],
            ),
            "ignore_keys": ["le"],
            "type": "instant",
        },
        # strategy_count 特殊处理
        "strategy_count": {},
        # alert_status 特殊处理
        "alert_status": {},
        # data_status相关 特殊处理
        "data_status": {},
        "metric_data_status": {},
        "log_data_status": {},
        "trace_data_status": {},
        "profiling_data_status": {},
    }

    SyncResource = ServiceListResource

    class RequestSerializer(AsyncSerializer):
        app_name = serializers.CharField(label="应用名称")
        service_names = serializers.ListSerializer(child=serializers.CharField(), default=[], label="服务列表")
        start_time = serializers.IntegerField(required=True, label="数据开始时间")
        end_time = serializers.IntegerField(required=True, label="数据结束时间")
        filter_keys = serializers.ListSerializer(
            child=serializers.CharField(), default=[], label="异步加载的过滤器类表"
        )

    @classmethod
    def _get_column_metric_mapping(
        cls, column_metric: dict[str, Any], metric_params: dict[str, Any], service_names: list[str]
    ) -> dict[str, Any]:
        """查询服务列表的异步指标列，按服务名称返回指标值。"""

        if column_metric.get("type") == "instant":
            return ServiceHandler.get_service_metric_instant_mapping(
                column_metric["metric"],
                **metric_params,
                ignore_keys=column_metric.get("ignore_keys"),
            )

        start_time, end_time = metric_params["start_time"], metric_params["end_time"]
        interval = get_bar_interval_number(start_time, end_time)
        calculation_type = column_metric["calculation_type"]
        # 平均耗时沿用时序查询步长，其余两列按柱状图间隔取数。三列均按柱状图间隔补点。
        query_interval = (
            get_interval_number(start_time, end_time)
            if calculation_type == metric_group.CalculationType.AVG_DURATION.value
            else interval
        )
        response = ServiceHandler.get_service_metric_range_mapping(
            calculation_type,
            **metric_params,
            service_names=service_names,
            interval=query_interval,
        )
        # 仅为命中的请求目标补点，最终响应保留原始服务顺序和重复项。
        filled: dict[str, list[list[int | float | None]]] = {}
        for name in dict.fromkeys(service_names):
            if name not in response:
                continue
            series = fill_series([{"datapoints": response[name]}], start_time, end_time, interval=interval)
            filled[name] = series[0]["datapoints"]
        return filled

    @classmethod
    def _get_condition_service_names(cls, strategy: dict):
        """获取策略配置的条件，检查是否有配置 service_name=xxx"""
        service_names = []
        for item in strategy.get("items", []):
            for query_config in item.get("query_configs", []):
                for condition in query_config.get("agg_condition", []):
                    if condition.get("key") == "service_name" and condition.get("value"):
                        service_names.extend(condition["value"])
        return service_names

    @classmethod
    def _get_data_status_mapping(
        cls,
        application: Application,
        service_names: list[str],
        data_status_type: str | None = None,
        filter_keys: list[str] | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """获取服务的数据状态"""
        services = ServiceHandler.list_services(application)
        if not filter_keys:
            requested = set(service_names)
            services = [node for node in services if node["topo_key"] in requested]
        data_status_mapping = ServiceHandler.build_service_data_status(
            application, services, data_type=data_status_type if not filter_keys else None
        )
        filter_fields = []
        if filter_keys:
            res = [
                {f"{data_type}_data_status": status for data_type, status in statuses.items()}
                for statuses in data_status_mapping.values()
            ]
            filter_fields = ServiceListResource()._get_filter_fields_by_services(res, mode="async")

        # 列表和异步状态是两次独立请求，期间其他页面可能删除手动服务或关闭 Profiling，导致服务集合变化。
        # 对请求中已不在当前服务集合的名称补齐默认状态，保证响应字段完整；筛选计数仍只统计上面重新读取的当前服务集合。
        default_status = {
            data_type.value: DataStatus.NO_DATA
            if getattr(application, f"is_enabled_{data_type.value}")
            else DataStatus.DISABLED
            for data_type in TelemetryDataType
        }
        response_mapping: dict[str, Any] = {}
        for name in service_names:
            status = data_status_mapping.get(name, default_status)
            response_mapping[name] = status[data_status_type] if data_status_type else status

        return response_mapping, filter_fields

    @classmethod
    def _get_service_strategy_mapping(cls, column, application, start_time, end_time):
        """获取服务的策略和告警信息"""
        query_params = {
            "bk_biz_id": application.bk_biz_id,
            "conditions": [
                {
                    "key": "metric_id",
                    "value": [f"custom.{application.metric_result_table_id}.{m}" for m in TraceMetric.all()],
                }
            ],
            "page": 0,
            "page_size": 1000,
        }
        strategies = resource.strategies.get_strategy_list_v2(**query_params).get("strategy_config_list", [])
        # 获取指标的告警事件
        query_params = {
            "bk_biz_ids": [application.bk_biz_id],
            "query_string": f"metric: custom.{application.metric_result_table_id}.*",
            "start_time": start_time,
            "end_time": end_time,
            "page_size": 1000,
        }
        alert_infos = resource.fta_web.alert.search_alert(**query_params).get("alerts", [])

        strategy_events_mapping = {}
        service_alert_level_count_mapping = defaultdict(
            lambda: {
                AlertLevel.ERROR: 0,
                AlertLevel.WARN: 0,
                AlertLevel.INFO: 0,
            }
        )
        for strategy in strategies:
            events = [i for i in alert_infos if i["strategy_id"] == strategy["id"]]
            strategy_events_mapping[strategy["id"]] = {
                "info": strategy,
                "events": events,
            }

        service_strategy_count_mapping = defaultdict(int)
        for items in strategy_events_mapping.values():
            # Step1: 检查策略配置中是否包含服务的值 记录为服务的策略数
            service_names = cls._get_condition_service_names(items["info"])
            for name in service_names:
                service_strategy_count_mapping[name] += 1

            # Step2: 检查告警事件中是否包含服务的值 记录为服务的告警数
            for alert in items["events"]:
                alert_service_name = next(
                    (i.get("value") for i in alert.get("dimensions", []) if i.get("key") == "tags.service_name"), None
                )
                if not alert_service_name:
                    continue

                service_alert_level_count_mapping[alert_service_name][alert["severity"]] += 1

        service_alert_status_mapping = defaultdict(int)
        for svr, alert_status in service_alert_level_count_mapping.items():
            err_count = alert_status[AlertLevel.ERROR]
            warn_count = alert_status[AlertLevel.WARN]
            info_count = alert_status[AlertLevel.INFO]
            if err_count:
                service_alert_status_mapping[svr] = ServiceStatus.FATAL
            elif warn_count:
                service_alert_status_mapping[svr] = ServiceStatus.WARNING
            elif info_count:
                service_alert_status_mapping[svr] = ServiceStatus.REMIND
            else:
                service_alert_status_mapping[svr] = ServiceStatus.NORMAL

        return {"strategy_count": service_strategy_count_mapping, "alert_status": service_alert_status_mapping}.get(
            column, {}
        )

    def perform_request(self, validated_data: dict[str, Any]) -> dict[str, Any]:
        result_data = {"data": []}
        column = validated_data["column"]
        if column not in self.METRIC_MAP or not validated_data.get("service_names"):
            return result_data

        res = []
        filter_fields = []
        m: dict = self.METRIC_MAP[column]
        app = Application.objects.get(bk_biz_id=validated_data["bk_biz_id"], app_name=validated_data["app_name"])
        metric_params = {
            "application": app,
            "start_time": validated_data["start_time"],
            "end_time": validated_data["end_time"],
        }

        multi_sub_columns = None
        default_value = None
        service_names = validated_data["service_names"]
        filter_keys = validated_data.get("filter_keys", [])

        if column in ["data_status"]:
            info_mapping, filter_fields = self._get_data_status_mapping(app, service_names, filter_keys=filter_keys)
            multi_sub_columns = TelemetryDataType.values()
            default_value = DataStatus.DISABLED
        elif column in [f"{data_type}_data_status" for data_type in TelemetryDataType.values()]:
            data_status_type = column.split("_data_status")[0]
            info_mapping, filter_fields = self._get_data_status_mapping(
                app, service_names, data_status_type=data_status_type, filter_keys=filter_keys
            )
        elif column in ["strategy_count", "alert_status"]:
            info_mapping = self._get_service_strategy_mapping(column, **metric_params)
        else:
            info_mapping = self._get_column_metric_mapping(m, metric_params, service_names)

        for service_name in service_names:
            res.append(
                {
                    "service_name": service_name,
                    **self.get_async_column_item(
                        {column: info_mapping.get(service_name)},
                        column,
                        multi_sub_columns=multi_sub_columns,
                        default_value=default_value,
                    ),
                }
            )
        multi_output_columns = (
            [f"{sub_column}_{column}" for sub_column in multi_sub_columns] if multi_sub_columns else None
        )
        result_data["data"] = self.get_async_data(
            res, validated_data["column"], multi_output_columns=multi_output_columns
        )
        if filter_fields:
            result_data["filter"] = filter_fields
        return result_data


class CollectServiceResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        service_name = serializers.CharField(label="服务名称", required=False, allow_blank=True)

    def add_or_remove(self, config_instance: ApmMetaConfig, service_name: str):
        if service_name in config_instance.config_value:
            config_instance.config_value.remove(service_name)
        else:
            config_instance.config_value.append(service_name)
        config_instance.save()

    @staticmethod
    def get_collect_config(app: Application):
        try:
            return ApmMetaConfig.objects.get(
                config_level=ApmMetaConfig.APPLICATION_LEVEL,
                level_key=app.application_id,
                config_key=COLLECT_SERVICE_CONFIG_KEY,
            )
        except ApmMetaConfig.DoesNotExist:
            return ApmMetaConfig(
                config_level=ApmMetaConfig.APPLICATION_LEVEL,
                level_key=app.application_id,
                config_key=COLLECT_SERVICE_CONFIG_KEY,
                config_value=[],
            )

    @staticmethod
    def get_or_create_collect(app: Application, service_name: str):
        return ApmMetaConfig.objects.get_or_create(
            config_level=ApmMetaConfig.APPLICATION_LEVEL,
            level_key=app.application_id,
            config_key=COLLECT_SERVICE_CONFIG_KEY,
            defaults={"config_value": [service_name] if service_name is not None else []},
        )

    def perform_request(self, validated_request_data):
        # 获取应用id
        try:
            app = Application.objects.get(
                bk_biz_id=validated_request_data["bk_biz_id"], app_name=validated_request_data["app_name"]
            )
        except Application.DoesNotExist:
            raise ValueError(_lazy("应用不存在"))
        # 获取配置信息
        config, is_created = self.get_or_create_collect(app, validated_request_data["service_name"])
        # 新创建直接返回
        if is_created:
            return
        # 收藏或取消收藏
        self.add_or_remove(config, validated_request_data["service_name"])
        return


class InstanceListResource(Resource):
    """获取实例列表"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        service_name = serializers.CharField(label="服务名称", required=False, allow_blank=True)
        keyword = serializers.CharField(label="关键字", required=False, allow_blank=True)
        category = serializers.CharField(label="分类", required=False)
        start_time = serializers.IntegerField(label="开始时间")
        end_time = serializers.IntegerField(label="结束时间")

    def perform_request(self, validated_data):
        instances = RelationMetricHandler.list_instances(
            validated_data["bk_biz_id"],
            validated_data["app_name"],
            validated_data["start_time"],
            validated_data["end_time"],
            service_name=validated_data.get("service_name"),
            filter_component=True,
        )
        return self.convert_to_response(validated_data["app_name"], validated_data.get("keyword"), instances)

    def convert_to_response(self, app_name, keyword, instances):
        data = []
        for instance in instances:
            data.append(
                {
                    "id": instance["apm_service_instance_name"],
                    "name": instance["apm_service_instance_name"],
                    "app_name": app_name,
                }
            )
        return self.filter_keyword(data, keyword)

    def filter_keyword(self, data, keyword):
        if not keyword:
            return data

        res = []
        for item in data:
            if keyword.lower() in item["name"].lower():
                res.append(item)

        return res


class ErrorListResource(ServiceAndComponentCompatibleResource):
    app_name = ""

    need_dynamic_sort_column = True
    need_overview = True

    return_time_range = True
    timestamp_fields = ["start_time", "end_time"]

    def get_sort_fields(self):
        return ["error_count"]

    def get_filter_fields(self):
        return ["service", "exception_type", "endpoint"]

    def get_status_filter(self):
        # 状态过滤条件
        return [{"id": "has_stack", "name": _lazy("有堆栈")}]

    def get_columns(self, column_type=None):
        service_format = table_format.LinkTableFormat(
            id="service",
            name=_lazy("服务"),
            checked=True,
            target="blank",
            event_key=SceneEventKey.SWITCH_SCENES_TYPE,
            filterable=True,
            url_format="/?bizId={bk_biz_id}#/apm/service/?filter-service_name={service}&filter-app_name={app_name}",
            min_width=120,
        )
        if column_type:
            service_format = table_format.ServiceComponentAdaptLinkFormat(
                id="service",
                name=_lazy("服务"),
                checked=True,
                target="event",
                event_key=SceneEventKey.SWITCH_SCENES_TYPE,
                filterable=True,
                url_format="/service/?filter-service_name={service}" + "&filter-app_name={app_name}&"
                "dashboardId=service-default-overview&sceneId=apm_service&sceneType=overview",
                min_width=120,
            )

        return [
            table_format.StackLinkOverviewDataTableFormat(
                id="message",
                title=_lazy("错误概览"),
                name=_lazy("错误"),
                checked=True,
                disabled=True,
                width=248,
                min_width=120,
                max_width=400,
            ),
            table_format.StringTableFormat(
                id="endpoint",
                name="Span Name",
                checked=True,
                min_width=120,
            ),
            table_format.StringLabelTableFormat(
                id="category",
                name=_lazy("分类"),
                checked=True,
                filterable=True,
                label_getter=CategoryCachedEnum,
                icon_getter=lambda row: get_icon(row["category"]),
                min_width=120,
            ),
            service_format,
            table_format.TimeTableFormat(id="first_time", name=_lazy("首次出现时间"), checked=True),
            table_format.TimeTableFormat(id="last_time", name=_lazy("最新出现时间"), checked=True),
            table_format.CustomProgressTableFormat(
                id="error_count",
                name=_lazy("错误次数"),
                checked=True,
                overview_calculator=Calculator.sum(),
                color_getter=lambda _: "FAILED",
                max_if_overview=True,
                min_width=120,
                clear_if_not_sorted=True,
            ),
            table_format.LinkListTableFormat(
                id="operations",
                name=_lazy("操作"),
                links=[
                    table_format.LinkTableFormat(
                        id="operate",
                        name=_lazy("调用链"),
                        url_format="/?bizId={bk_biz_id}#/trace/home/?app_name={app_name}"
                        + "&search_type=scope"
                        + "&start_time={start_time}&end_time={end_time}"
                        + "&sceneMode=span&filterMode=ui",
                        target="blank",
                        event_key=SceneEventKey.SWITCH_SCENES_TYPE,
                    ),
                ],
                min_width=120,
            ),
        ]

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        start_time = serializers.IntegerField(label="开始时间")
        end_time = serializers.IntegerField(label="结束时间")
        keyword = serializers.CharField(label="关键字", allow_blank=True)
        filter = serializers.CharField(label="条件", allow_blank=True, default="")
        service_name = serializers.CharField(label="服务", allow_blank=True, default="")
        page = serializers.IntegerField(required=False, label="页码")
        page_size = serializers.IntegerField(required=False, label="每页条数")
        sort = serializers.CharField(required=False, label="排序方法", allow_blank=True)
        filter_dict = serializers.DictField(required=False, label="筛选条件", default={})
        filter_fields = serializers.DictField(required=False, label="匹配条件", default={})
        check_filter_dict = serializers.DictField(required=False, label="勾选条件", default={})
        status = serializers.CharField(required=False, label="状态筛选")

        def validate_filter(self, value):
            if value == "all":
                return ""
            return value

    def list_error_event_spans(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        bk_biz_id: int = data["bk_biz_id"]
        app_name: str = data["app_name"]

        query_params: dict[str, Any] = {
            "bk_biz_id": data["bk_biz_id"],
            "app_name": data["app_name"],
            "filter_params": [{"key": "status.code", "op": "=", "value": ["2"]}],
            "start_time": data["start_time"],
            "end_time": data["end_time"],
            "fields": SpanHandler.ERROR_SPAN_FIELDS,
        }

        # 分类可以通过两种方式进行查询
        # 1. 通过filter_dict: {"category": "http"}
        # 2. 通过filter: "http"
        if data["filter"]:
            query_params["category"] = data["filter"]

        if data["service_name"]:
            node = ServiceHandler.get_node(bk_biz_id, app_name, data["service_name"], raise_exception=False)
            if ComponentHandler.is_component_by_node(node):
                ComponentHandler.build_component_filter_params(
                    data["bk_biz_id"],
                    data["app_name"],
                    data["service_name"],
                    query_params["filter_params"],
                )
            elif ServiceHandler.is_remote_service_by_node(node):
                query_params["filter_params"].append(
                    {
                        "key": OtlpKey.get_attributes_key(SpanAttributes.PEER_SERVICE),
                        "op": "=",
                        "value": [ServiceHandler.get_remote_service_origin_name(data["service_name"])],
                    }
                )
            else:
                query_params["filter_params"].append(
                    {
                        "key": OtlpKey.get_resource_key(ResourceAttributes.SERVICE_NAME),
                        "op": "=",
                        "value": [data["service_name"]],
                    }
                )

        return api.apm_api.query_span(query_params)

    def format_time(self, time_int):
        return datetime.datetime.fromtimestamp(int(time_int) // 1000).strftime("%Y-%m-%d %H:%M:%S")

    def compare_time(self, times: list[int]) -> tuple[int, int]:
        times.sort()
        # 将微秒时间戳转换为秒级时间戳
        return int(times[0]) // 1000000, int(times[-1]) // 1000000

    def combine_errors(
        self,
        bk_biz_id: int,
        service_mappings: dict[str, dict[str, Any]],
        service: str,
        endpoint: str,
        exception_type: str,
        exception_alias: str,
        exception_refer: str,
        errors: list[dict[str, Any]],
    ) -> dict[str, Any]:
        errors = sorted(errors, key=lambda error: (error["has_stack"], error["timestamp"]), reverse=True)
        times: set[int] = {error["timestamp"] for error in errors}
        first_time, last_time = self.compare_time(list(times))

        return {
            "bk_biz_id": bk_biz_id,
            "first_time": first_time,
            "last_time": last_time,
            "endpoint": endpoint,
            "message": {
                "title": f"{endpoint}: {exception_alias}",
                "subtitle": "",
                "is_stack": _lazy("有Stack") if errors[0]["has_stack"] else _lazy("没有Stack"),
            },
            "category": service_mappings.get(service, {}).get("extra_data", {}).get("category"),
            "error_count": len(errors),
            "service": service,
            "trace_id": errors[0]["trace_id"],
            "app_name": self.app_name,
            "operations": {"operate": _lazy("调用链")},
            "exception_type": exception_type,
            "exception_alias": exception_alias,
            "exception_refer": exception_refer,
        }

    def update_error_map(
        self,
        error_map: dict[tuple[str, str, str, str], dict[str, Any]],
        key: tuple[str, str, str, str],
        service: str,
        endpoint: str,
        trace_id: str,
        exception_event: dict[str, Any],
    ) -> None:
        error: dict[str, Any] = {**exception_event, "trace_id": trace_id}
        error_map.setdefault(
            key,
            {
                "service": service,
                "endpoint": endpoint,
                "exception_type": exception_event["exception_type"],
                "exception_alias": exception_event["exception_alias"],
                "exception_refer": exception_event["exception_refer"],
                "errors": [],
            },
        )["errors"].append(error)

    def parse_errors(self, bk_biz_id: int, error_spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # 获取service
        service_mappings: dict[str, dict[str, Any]] = {
            item["topo_key"]: item for item in ServiceHandler.list_nodes(bk_biz_id, self.app_name)
        }

        error_map: dict[tuple[str, str, str, str], dict[str, Any]] = {}

        for span in error_spans:
            service: str | None = span[OtlpKey.RESOURCE].get(ResourceAttributes.SERVICE_NAME)
            if not service:
                continue

            endpoint: str = span[OtlpKey.SPAN_NAME]
            for exception_event in SpanHandler.get_matched_exception_events(span, include_unknown=True):
                key: tuple[str, str, str, str] = (
                    service,
                    endpoint,
                    exception_event["exception_type"],
                    exception_event["exception_refer"],
                )
                self.update_error_map(error_map, key, service, endpoint, span["trace_id"], exception_event)

        return [
            self.combine_errors(bk_biz_id, service_mappings, **service_error_map)
            for service_error_map in error_map.values()
        ]

    def has_stack_filter(self, data: list[dict[str, Any]], validated_data: dict[str, Any]) -> list[dict[str, Any]]:
        """
        过滤是否有堆栈
        同时兼容两种的过滤方式:
        1. 通过stats:"has_stack" 过滤有堆栈
        2. 通过check_filter_dict: {"is_stack": True}
        """
        filter_from_filter_dict = validated_data.get("check_filter_dict", {}).get("is_stack", False)
        filter_from_status = validated_data.get("status") == "has_stack"

        if filter_from_filter_dict or filter_from_status:
            return [item for item in data if item["message"]["is_stack"] == _lazy("有Stack")]

        return data

    def get_data(self, data):
        self.app_name = data["app_name"]
        error_spans = self.list_error_event_spans(data)
        error_data = self.parse_errors(data["bk_biz_id"], error_spans)
        return self.has_stack_filter(error_data, data)

    def perform_request(self, data):
        error_data = self.get_data(data)
        # 统计错误次数百分比 此接口在多处用到(告警中心trace错误) 故暂不从get_data方法更改
        error_all_count = sum([i.get("error_count") for i in error_data])

        for i in error_data:
            i["error_count"] = {
                "value": round((i["error_count"] / error_all_count) * 100, 2) if error_all_count else 0,
                "label": i["error_count"],
            }

        error_data = handle_filter_fields(
            error_data, data.get("filter_fields"), value_getter=lambda k, i: i.get("title") if k == "message" else i
        )
        paginated_data = self.get_pagination_data(error_data, data, data["service_name"])
        paginated_data["filter"] = self.get_status_filter()
        return paginated_data

    def get_pagination_data(
        self, origin_data: list[dict[str, Any]], params: dict[str, Any], column_type: str | None = None
    ) -> dict[str, Any]:
        items: dict[str, Any] = super().get_pagination_data(origin_data, params, column_type)
        # url 拼接
        for item in items["data"]:
            filters: list[dict[str, Any]] = [
                {
                    "key": OtlpKey.get_resource_key(ResourceAttributes.SERVICE_NAME),
                    "operator": "equal",
                    "value": [item["service_name"]],
                },
                {"key": OtlpKey.SPAN_NAME, "operator": "equal", "value": [item["endpoint"]]},
                {"key": OtlpKey.STATUS_CODE, "operator": "equal", "value": [2]},
            ]

            filters.extend(
                SpanHandler.build_exception_params(
                    item["exception_type"],
                    item["exception_refer"],
                    operator_key="operator",
                )
            )

            for i in item["operations"]:
                i["url"] = i["url"] + "&where=" + json.dumps(filters)

        return items


class TopNQueryResource(ApiAuthResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        start_time = serializers.IntegerField(label="开始时间")
        end_time = serializers.IntegerField(label="结束时间")
        size = serializers.IntegerField(label="查询数量", default=5)
        query_type = serializers.ChoiceField(label="查询类型", choices=top_n.get_top_n_query_type())
        filter_dict = serializers.DictField(label="过滤条件", required=False)

    def perform_request(self, validated_request_data):
        start_time = validated_request_data["start_time"]
        end_time = validated_request_data["end_time"]
        try:
            application = Application.objects.get(
                app_name=validated_request_data["app_name"], bk_biz_id=validated_request_data["bk_biz_id"]
            )
        except Application.DoesNotExist:
            raise ValueError("Application does not exist")
        result = top_n.load_top_n_handler(validated_request_data["query_type"])(
            application,
            start_time,
            end_time,
            validated_request_data["size"],
            validated_request_data.get("filter_dict"),
        ).get_topo_n_data()
        return {"data": result}


class ApdexQueryResource(ApiAuthResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        start_time = serializers.IntegerField(label="开始时间")
        end_time = serializers.IntegerField(label="结束时间")

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        app_name = validated_request_data["app_name"]
        start_time = validated_request_data["start_time"]
        end_time = validated_request_data["end_time"]
        try:
            application = Application.objects.get(app_name=app_name, bk_biz_id=bk_biz_id)
        except Application.DoesNotExist:
            raise ValueError("Application does not exist")

        interval = get_bar_interval_number(start_time, end_time)
        response = ApdexRange(application, start_time, end_time, interval=interval).query_range()
        return {
            "metrics": [],
            "series": fill_series(response.get("series", []), start_time, end_time, interval=interval),
        }


class EndpointDetailListResource(Resource):
    STATUS_SORT = ["success", "failed", "disabled"]

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        service_name = serializers.CharField(label="服务名称", required=False, default="")
        show_type = serializers.CharField(label="显示类型", default="list")
        filter = serializers.CharField(label="条件", allow_blank=True, required=False)
        keyword = serializers.CharField(label="关键词", allow_blank=True, required=False)

    def get_status(self, metric):
        if not metric:
            return {"text": _lazy("无数据"), "type": "disabled"}

        if metric.get("error_count", 0):
            return {
                "text": _lazy("异常"),
                "type": "failed",
            }
        if metric.get("request_count", 0):
            return {
                "text": _lazy("正常"),
                "type": "success",
            }
        return {"text": _lazy("无数据"), "type": "disabled"}

    def filter_keyword(self, data, keyword):
        if not keyword:
            return data

        res = []
        for item in data:
            if keyword.lower() in item["name"].lower():
                res.append(item)

        return res

    def calc_percecnt(self, item_count, all_count):
        return round((item_count / all_count) * 100, 2) if all_count else 0

    def perform_request(self, validated_request_data):
        try:
            app = Application.objects.get(
                app_name=validated_request_data["app_name"], bk_biz_id=validated_request_data["bk_biz_id"]
            )
        except Application.DoesNotExist:
            raise ValueError("Application does not exist")

        query_params = {
            "bk_biz_id": validated_request_data["bk_biz_id"],
            "app_name": validated_request_data["app_name"],
            "service_name": validated_request_data["service_name"],
        }
        if validated_request_data.get("filter"):
            query_params["category"] = validated_request_data["filter"]

        endpoints = api.apm_api.query_endpoint(query_params)
        endpoints_metric = ENDPOINT_DETAIL_LIST(app)
        endpoint_set = set()

        status_count = {"success": 0, "failed": 0, "disabled": 0}
        request_all_count = sum([i.get("request_count", 0) for i in endpoints_metric.values()])
        error_all_count = sum([i.get("error_count", 0) for i in endpoints_metric.values()])
        duration_all_count = sum([i.get("avg_duration") for i in endpoints_metric.values()])

        if validated_request_data["show_type"] == "topo":
            res = []
            for endpoint in endpoints:
                service_name = endpoint["service_name"]
                endpoint_name = endpoint["endpoint_name"]
                name = f"{service_name}: {endpoint_name}"
                endpoint_id = f"{endpoint_name}|{service_name}"

                endpoint_metric = endpoints_metric.get(
                    endpoint_id, {"request_count": 0, "error_count": 0, "avg_duration": 0}
                )
                status_count[self.get_status(endpoint_metric)["type"]] += 1

                if endpoint_id in endpoint_set:
                    continue
                endpoint_set.add(endpoint_id)

                request_percent = self.calc_percecnt(endpoint_metric.get("request_count", 0), request_all_count)
                error_percent = self.calc_percecnt(endpoint_metric.get("error_count", 0), error_all_count)
                avg_percent = self.calc_percecnt(endpoint_metric.get("avg_duration", 0), duration_all_count)

                res.append(
                    {
                        "id": f"{validated_request_data['app_name']}|{service_name}|{endpoint_name}",
                        "name": name,
                        "app_name": validated_request_data["app_name"],
                        "service_name": service_name,
                        "endpoint": endpoint_name,
                        "status": self.get_status(endpoint_metric),
                        "metric": {
                            "request_count": {
                                "value": endpoint_metric.get("request_count", 0),
                                "percent": request_percent,
                            },
                            "error_count": {
                                "value": endpoint_metric.get("error_count", 0),
                                "percent": error_percent,
                            },
                            "avg_duration": {
                                "value": endpoint_metric.get("avg_duration", 0),
                                "percent": avg_percent,
                            },
                        },
                    }
                )

            for item in res:
                value, unit = load_unit("ns").auto_convert(item["metric"]["avg_duration"]["value"], decimal=2)
                item["metric"]["avg_duration"]["value"] = f"{value}{unit}"

            return {
                "data": self.filter_keyword(res, validated_request_data.get("keyword")),
                "filter": [
                    {
                        "id": "success",
                        "status": "success",
                        "name": status_count["success"],
                        "tips": _lazy("1小时内无异常"),
                    },
                    {
                        "id": "failed",
                        "status": "failed",
                        "name": status_count["failed"],
                        "tips": _lazy("1小时内有异常"),
                    },
                    {
                        "id": "disabled",
                        "status": "disabled",
                        "name": status_count["disabled"],
                        "tips": _lazy("1小时内无数据"),
                    },
                ],
                "sort": [
                    {
                        "id": "request_count",
                        "status": "request_count",
                        "name": _lazy("请求数"),
                        "tips": _lazy("请求数"),
                    },
                    {"id": "error_count", "status": "error_count", "name": _lazy("错误数"), "tips": _lazy("错误数")},
                    {"id": "avg_duration", "status": "avg_duration", "name": _lazy("耗时"), "tips": _lazy("耗时")},
                ],
            }

        result = []

        for endpoint in endpoints:
            endpoint_id = f"{endpoint['endpoint_name']}|{endpoint['service_name']}"
            if endpoint_id in endpoint_set:
                continue
            endpoint_set.add(endpoint_id)
            endpoint_metric = endpoints_metric.get(
                endpoint_id, {"request_count": 0, "error_count": 0, "avg_duration": 0}
            )
            status_count[self.get_status(endpoint_metric)["type"]] += 1

            request_percent = self.calc_percecnt(endpoint_metric.get("request_count", 0), request_all_count)
            error_percent = self.calc_percecnt(endpoint_metric.get("error_count", 0), error_all_count)
            avg_percent = self.calc_percecnt(endpoint_metric.get("avg_duration", 0), duration_all_count)

            result.append(
                {
                    "id": f"{validated_request_data['app_name']}"
                    f"|{endpoint['service_name']}|{endpoint['endpoint_name']}",
                    "name": endpoint["endpoint_name"],
                    "endpoint": endpoint["endpoint_name"],
                    "service_name": endpoint["service_name"],
                    "app_name": validated_request_data["app_name"],
                    "status": self.get_status(endpoint_metric),
                    "metric": {
                        "request_count": {
                            "value": endpoint_metric.get("request_count", 0),
                            "percent": request_percent,
                        },
                        "error_count": {
                            "value": endpoint_metric.get("error_count", 0),
                            "percent": error_percent,
                        },
                        "avg_duration": {
                            "value": endpoint_metric.get("avg_duration", 0),
                            "percent": avg_percent,
                        },
                    },
                }
            )
        result.sort(key=lambda x: self.STATUS_SORT.index(x["status"]["type"]))

        for item in result:
            value, unit = load_unit("ns").auto_convert(item["metric"]["avg_duration"]["value"], decimal=2)
            item["metric"]["avg_duration"]["value"] = f"{value}{unit}"

        return {
            "data": self.filter_keyword(result, validated_request_data.get("keyword")),
            "filter": [
                {"id": "success", "status": "success", "name": status_count["success"], "tips": _lazy("1小时内无异常")},
                {"id": "failed", "status": "failed", "name": status_count["failed"], "tips": _lazy("1小时内有异常")},
                {
                    "id": "disabled",
                    "status": "disabled",
                    "name": status_count["disabled"],
                    "tips": _lazy("1小时内无数据"),
                },
            ],
            "sort": [
                {"id": "request_count", "status": "request_count", "name": _lazy("请求数"), "tips": _lazy("请求数")},
                {"id": "error_count", "status": "error_count", "name": _lazy("错误数"), "tips": _lazy("错误数")},
                {"id": "avg_duration", "status": "avg_duration", "name": _lazy("耗时"), "tips": _lazy("耗时")},
            ],
        }


class EndpointListResource(ServiceAndComponentCompatibleResource):
    need_overview = True
    need_dynamic_sort_column = True

    return_time_range = True
    timestamp_fields = ["start_time", "end_time"]

    SPAN_KEY_TO_CATEGORY = {
        SpanAttributes.DB_SYSTEM: CategoryCachedEnum.DB.value,
        SpanAttributes.MESSAGING_SYSTEM: CategoryCachedEnum.MESSAGING.value,
        SpanAttributes.RPC_SYSTEM: CategoryCachedEnum.RPC.value,
        SpanAttributes.HTTP_METHOD: CategoryCachedEnum.HTTP.value,
        SpanAttributes.MESSAGING_DESTINATION: CategoryCachedEnum.MESSAGING.value,
    }

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        view_options = serializers.JSONField(label="页面设置", required=False)
        start_time = serializers.IntegerField(label="开始时间")
        end_time = serializers.IntegerField(label="结束时间")
        keyword = serializers.CharField(label="关键字", allow_blank=True)
        filter = serializers.CharField(label="条件", allow_blank=True, required=False)
        service_name = serializers.CharField(label="服务", allow_blank=True, default="")
        page = serializers.IntegerField(required=False, label="页码")
        page_size = serializers.IntegerField(required=False, label="每页条数")
        filter_dict = serializers.DictField(required=False, label="筛选条件", default={})
        filter_fields = serializers.DictField(required=False, label="匹配条件", default={})
        sort = serializers.CharField(required=False, label="排序条件", allow_blank=True)
        status = serializers.CharField(required=False, label="状态过滤", allow_blank=True)

    def get_sort_fields(self):
        return ["request_count", "error_rate", "error_count", "avg_duration"]

    def get_filter_fields(self):
        return ["service", "endpoint_name"]

    @staticmethod
    def overview_error_rate(data):
        request_count_sum = sum(
            i.get("request_count", {}).get("label", 0)
            if isinstance(i.get("request_count"), dict)
            else i.get("request_count", 0)
            for i in data
        )

        error_count = sum(
            i.get("error_count", {}).get("label", 0)
            if isinstance(i.get("error_count"), dict)
            else i.get("error_count", 0)
            for i in data
        )

        return round((error_count / request_count_sum) * 100, 2) if request_count_sum else None

    def get_columns(self, column_type=None):
        service_format = table_format.LinkTableFormat(
            id="service",
            name=_lazy("服务名称"),
            min_width=120,
            checked=True,
            target="blank",
            filterable=True,
            event_key=SceneEventKey.SWITCH_SCENES_TYPE,
            url_format="/?bizId={bk_biz_id}#/apm/service/?filter-service_name={service}&filter-app_name={app_name}",
        )
        if column_type:
            service_format = table_format.ServiceComponentAdaptLinkFormat(
                id="service",
                name=_lazy("服务名称"),
                min_width=120,
                checked=True,
                target="event",
                filterable=True,
                event_key=SceneEventKey.SWITCH_SCENES_TYPE,
                url_format="/service/?filter-service_name={service}&filter-app_name={app_name}&"
                "dashboardId=service-default-overview&sceneId=apm_service&sceneType=overview",
            )

        # 定义调用链链接格式，用于 endpoint_name 列
        trace_link = table_format.LinkTableFormat(
            id="trace",
            name=_lazy("调用链"),
            url_format="/?bizId={bk_biz_id}#/trace/home/?app_name={app_name}"
            + "&search_type=scope"
            + "&start_time={start_time}&end_time={end_time}"
            + "&sceneMode=span&filterMode=ui"
            + "&where=["
            '{{"key": "resource.service.name","operator": "equal","value": ["{service_name}"]}},'
            '{{"key": "span_name","operator": "equal","value": ["{endpoint_name}"]}}'
            "]",
            target="blank",
            event_key=SceneEventKey.SWITCH_SCENES_TYPE,
        )

        # columns 默认顺序: 接口、调用类型、调用次数、错误次数、错误率、平均响应时间、状态、类型、分类、服务
        columns = [
            table_format.EndpointListTableFormat(
                id="endpoint_name",
                title=_lazy("接口概览"),
                name=_lazy("接口"),
                checked=True,
                disabled=True,
                width=248,
                min_width=120,
                max_width=370,
                links=[trace_link],
            ),
            table_format.StringTableFormat(
                id="kind",
                name=_lazy("调用类型"),
                checked=True,
                filterable=True,
                min_width=120,
            ),
            table_format.CustomProgressTableFormat(
                id="request_count",
                name=_lazy("调用次数"),
                overview_calculator=Calculator.sum(),
                color_getter=lambda _: "SUCCESS",
                max_if_overview=True,
                min_width=120,
                clear_if_not_sorted=True,
            ),
            table_format.CustomProgressTableFormat(
                id="error_count",
                name=_lazy("错误次数"),
                overview_calculator=Calculator.sum(),
                color_getter=lambda _: "FAILED",
                max_if_overview=True,
                min_width=120,
                clear_if_not_sorted=True,
            ),
            table_format.ProgressTableFormat(
                id="error_rate",
                name=_lazy("错误率"),
                overview_calculate_handler=EndpointListResource.overview_error_rate,
                color_getter=lambda _: "FAILED",
                min_width=120,
            ),
            table_format.NumberTableFormat(
                id="avg_duration",
                name=_lazy("平均响应时间"),
                checked=True,
                overview_calculator=Calculator.avg(),
                min_width=120,
                unit="ns",
                decimal=2,
            ),
            table_format.StatusTableFormat(
                id="apdex",
                name=_lazy("Apdex"),
                checked=True,
                status_map_cls=ApdexCachedEnum,
                filterable=True,
                min_width=120,
            ),
            table_format.StringTableFormat(
                id="category_kind",
                name=_lazy("类型"),
                checked=True,
                filterable=True,
                min_width=120,
            ),
            table_format.StringLabelTableFormat(
                id="category",
                name=_lazy("分类"),
                checked=True,
                filterable=True,
                label_getter=CategoryCachedEnum,
                icon_getter=lambda row: get_icon(row["category"]),
                min_width=120,
            ),
            service_format,
        ]

        return columns

    @classmethod
    def _build_group_key(cls, endpoint, ignore_index=None, overwrite_service_name=None):
        category = []
        for category_k in CategoryCachedEnum.list_span_keys():
            if category_k == endpoint["category_kind"]["key"]:
                category.append(str(endpoint["category_kind"]["value"]))
                continue
            category.append("")

        if ignore_index:
            category = category[:ignore_index]

        return "|".join(
            [
                endpoint["endpoint_name"],
                str(endpoint["kind"]),
                overwrite_service_name or endpoint["service_name"],
            ]
            + category
        )

    @classmethod
    def _build_status_count_group_key(cls, endpoint, value_getter=lambda i: i):
        category = []
        for category_k in CategoryCachedEnum.list_span_keys():
            if category_k == endpoint["origin_category_kind"]["key"]:
                category.append(str(endpoint["origin_category_kind"]["value"]))
                continue
            category.append("")
        return "|".join(
            [
                value_getter(endpoint["endpoint_name"]),
                str(endpoint["origin_kind"]),
                value_getter(endpoint["service_name"]),
            ]
            + category
        )

    def perform_request(self, validate_data):
        service_name = validate_data["service_name"]

        endpoints, metric = self.list_endpoints(validate_data, service_name)
        status_count = self.get_status_count(validate_data, endpoints, service_name, metric)
        endpoints = self.filter_status(validate_data, endpoints)
        endpoints = handle_filter_fields(endpoints, validate_data.get("filter_fields"))
        res = self.get_pagination_data(endpoints, validate_data, service_name)
        res["filter"] = self.get_filter(status_count)
        return res

    def get_status_count(self, params, endpoints, service_name, metric):
        # 获取过滤数量 需要根据keyword、filter_dict过滤
        _, column_format_map = self.get_columns_config(endpoints, service_name)
        data = self.handle_filter(params, endpoints, column_format_map)
        return self.calc_status_count(data, metric)

    def filter_status(self, data, endpoints):
        res = []
        if data.get("status", "all") == "all":
            return endpoints

        require_status = data.get("status")
        for item in endpoints:
            if item["status"]["type"] == require_status:
                res.append(item)

        return res

    def calc_status_count(self, data, endpoints_metric):
        status_count = {"success": 0, "failed": 0, "disabled": 0}

        for endpoint in data:
            endpoint_metric = endpoints_metric.get(self._build_status_count_group_key(endpoint), {})
            if endpoint_metric or "status" not in endpoint:
                status_count[self.get_status(endpoint_metric)["type"]] += 1
            else:
                status_count[endpoint["status"]["type"]] += 1

        return status_count

    def get_filter(self, status_count):
        return [
            {"id": "success", "status": "success", "name": status_count["success"], "tips": _lazy("1小时内无异常")},
            {"id": "failed", "status": "failed", "name": status_count["failed"], "tips": _lazy("1小时内有异常")},
            {"id": "disabled", "status": "disabled", "name": status_count["disabled"], "tips": _lazy("1小时内无数据")},
        ]

    def get_status(self, metric):
        if not metric:
            return {"text": _lazy("无数据"), "type": "disabled"}

        if metric.get("error_count", 0):
            return {
                "text": _lazy("异常"),
                "type": "failed",
            }
        if metric.get("request_count", 0):
            return {
                "text": _lazy("正常"),
                "type": "success",
            }
        return {"text": _lazy("无数据"), "type": "disabled"}

    def list_endpoints(self, data, service_name):
        bk_biz_id = data["bk_biz_id"]
        app_name = data["app_name"]
        endpoint_name = None

        query_param = {
            "bk_biz_id": bk_biz_id,
            "app_name": app_name,
        }
        if "bk_instance_id" in data.get("view_options", {}):
            query_param["bk_instance_id"] = data["view_options"]["bk_instance_id"]

        if data.get("filter"):
            query_param["category"] = data["filter"]

        filter_fields = data.get("filter_fields")
        if filter_fields:
            if "service_name" in filter_fields:
                service_name = filter_fields["service_name"]
            if "endpoint_name" in filter_fields:
                endpoint_name = filter_fields["endpoint_name"]
                query_param["filters"] = {"endpoint_name": endpoint_name}

        application = Application.objects.get(bk_biz_id=data["bk_biz_id"], app_name=data["app_name"])

        node_mapping = {}
        pool = ThreadPool()
        if service_name:
            endpoint_metrics_param = {
                "metric": ENDPOINT_LIST,
                "application": application,
                "start_time": data["start_time"],
                "end_time": data["end_time"],
                "service_name": service_name,
                "bk_instance_id": query_param.get("bk_instance_id"),
                "raise_exception": False,
            }
            if endpoint_name:
                endpoint_metrics_param["where"] = [{"key": "span_name", "method": "eq", "value": [endpoint_name]}]

            endpoints_metric_res = pool.apply_async(ServiceHandler.get_service_metric, kwds=endpoint_metrics_param)

            node = ServiceHandler.get_node(bk_biz_id, app_name, service_name, raise_exception=False)
            if ComponentHandler.is_component_by_node(node):
                query_param["category"] = node["extra_data"]["category"]
                query_param["service_name"] = ComponentHandler.get_component_belong_service(service_name)
                query_param["category_kind_value"] = node["extra_data"]["predicate_value"]
            else:
                # 自定义服务 / 普通服务
                query_param["service_name"] = service_name

            node_mapping[service_name] = node
        else:
            endpoint_metrics_param = {
                "application": application,
                "start_time": data["start_time"],
                "end_time": data["end_time"],
            }
            if endpoint_name:
                endpoint_metrics_param["where"] = [{"key": "span_name", "method": "eq", "value": [endpoint_name]}]

            # 如果无指定服务 需要在数据获取时获取服务信息
            endpoints_metric_res = pool.apply_async(ENDPOINT_LIST, kwds=endpoint_metrics_param)

        endpoints_res = pool.apply_async(api.apm_api.query_endpoint, kwds=query_param)
        pool.close()
        pool.join()

        endpoints = endpoints_res.get()

        # 获取时间范围内endpoint的指标
        endpoints_metric = endpoints_metric_res.get()
        endpoints = self._merge_metric_endpoints(
            endpoints=endpoints,
            endpoints_metric=endpoints_metric,
            query_param=query_param,
            service_name=service_name,
            endpoint_name=endpoint_name,
            node_mapping=node_mapping,
            bk_biz_id=bk_biz_id,
            app_name=application.app_name,
        )
        request_all_count = 0
        error_all_count = 0
        duration_all_count = 0
        for i in endpoints:
            node_name = i["service_name"]
            if i.get("category_kind", {}).get("key") in [SpanAttributes.DB_SYSTEM, SpanAttributes.MESSAGING_SYSTEM]:
                node_name = ComponentHandler.generate_component_name(node_name, i["category_kind"]["value"])

            if node_name not in node_mapping:
                node_mapping[node_name] = ServiceHandler.get_node(
                    bk_biz_id,
                    app_name,
                    node_name,
                    raise_exception=False,
                )
            metric = self.get_endpoint_metric(endpoints_metric, node_mapping.get(node_name), i)

            request_all_count += metric.get("request_count", 0)
            error_all_count += metric.get("error_count", 0)
            duration_all_count += metric.get("avg_duration", 0)

        logger.info(f"[apm] endpoint_list request_all_count: {request_all_count}")

        for endpoint in endpoints:
            node_name = endpoint["service_name"]

            # 添加额外的查询条件 让右侧图标查询指标时查到正确的数据(通过图标配置中 metric_condition 指定)
            extra_filter_dict = {"kind": endpoint["kind"]}
            category_kind_key = endpoint.get("category_kind", {}).get("key")
            if category_kind_key in CategoryCachedEnum.list_component_generate_keys():
                # 如果此接口是 db\messaging 类型 那么需要获取这个接口的服务名称(添加上后缀)
                node_name = ComponentHandler.generate_component_name(node_name, endpoint["category_kind"]["value"])
                extra_filter_dict.update(
                    {
                        OtlpKey.get_metric_dimension_key(category_kind_key): endpoint["category_kind"]["value"],
                    }
                )
            # 放入 value 字段中(兼容前端的格式)
            endpoint["extra_filter_dict"] = {"value": extra_filter_dict}

            metric = self.get_endpoint_metric(endpoints_metric, node_mapping.get(node_name), endpoint)

            request_count = metric.get("request_count")
            if request_count:
                request_count_percent = round((request_count / request_all_count) * 100, 2) if request_all_count else 0
                endpoint["request_count"] = {"value": request_count_percent, "label": request_count}
            else:
                endpoint["request_count"] = {"value": 0, "label": 0}

            error_count = metric.get("error_count")
            if error_count:
                error_count_percent = round((error_count / error_all_count) * 100, 2) if error_all_count else 0
                endpoint["error_count"] = {"value": error_count_percent, "label": error_count}
            else:
                endpoint["error_count"] = {"value": 0, "label": 0}

            avg_duration = metric.get("avg_duration")
            if avg_duration:
                endpoint["avg_duration"] = avg_duration
            else:
                endpoint["avg_duration"] = None

            endpoint["origin_kind"] = endpoint["kind"]
            endpoint["kind"] = SpanKindCachedEnum.from_value(endpoint["kind"]).label
            endpoint["app_name"] = application.app_name
            endpoint["origin_category_kind"] = endpoint["category_kind"]
            endpoint["category_kind"] = endpoint["category_kind"]["value"] or "--"
            endpoint["bk_biz_id"] = data["bk_biz_id"]
            endpoint["status"] = self.get_status(metric)
            endpoint["service"] = endpoint["service_name"]
            if metric.get("apdex"):
                endpoint["apdex"] = metric.get("apdex")
            else:
                endpoint["apdex"] = None
            if metric.get("error_rate") is not None:
                endpoint["error_rate"] = metric.get("error_rate")
            else:
                endpoint["error_rate"] = None

        return endpoints, endpoints_metric

    @classmethod
    def _merge_metric_endpoints(
        cls,
        endpoints,
        endpoints_metric,
        query_param,
        service_name,
        endpoint_name,
        node_mapping,
        bk_biz_id,
        app_name,
    ):
        if not endpoints_metric:
            return endpoints
        if query_param.get("bk_instance_id") and not service_name:
            return endpoints

        matched_metric_keys = set()
        existing_identities = set()
        for endpoint in endpoints:
            node_name = endpoint["service_name"]
            category_kind = endpoint.get("category_kind") or {}
            if category_kind.get("key") in [SpanAttributes.DB_SYSTEM, SpanAttributes.MESSAGING_SYSTEM]:
                node_name = ComponentHandler.generate_component_name(node_name, category_kind.get("value", ""))
            if node_name not in node_mapping:
                node_mapping[node_name] = ServiceHandler.get_node(
                    bk_biz_id,
                    app_name,
                    node_name,
                    raise_exception=False,
                )
            matched_key = cls._match_endpoint_metric_key(endpoints_metric, node_mapping.get(node_name), endpoint)
            if matched_key is not None:
                matched_metric_keys.add(matched_key)
            existing_identities.add(
                (
                    endpoint["endpoint_name"],
                    str(endpoint["kind"]),
                    endpoint["service_name"],
                    category_kind.get("key", ""),
                    str(category_kind.get("value", "")),
                )
            )

        raw_category_filter = query_param.get("category")
        if isinstance(raw_category_filter, str):
            category_filter = {raw_category_filter} if raw_category_filter else set()
        elif raw_category_filter:
            category_filter = set(raw_category_filter)
        else:
            category_filter = set()
        category_kind_value_filter = query_param.get("category_kind_value")
        target_service_name = query_param.get("service_name")
        is_remote_service = bool(
            service_name and ServiceHandler.is_remote_service_by_node(node_mapping.get(service_name))
        )
        span_keys = CategoryCachedEnum.list_span_keys()
        expected_parts = len(span_keys) + 3

        merged_endpoints = list(endpoints)
        for group_key, metric_value in endpoints_metric.items():
            if group_key in matched_metric_keys or not metric_value:
                continue
            parts = group_key.rsplit("|", len(span_keys) + 2)
            if len(parts) != expected_parts:
                continue
            span_name, raw_kind, metric_service_name, *category_values = parts
            if not span_name or not metric_service_name:
                continue
            kind = int(raw_kind) if raw_kind.isdigit() else 0
            category_kind_key = ""
            category_kind_value = ""
            for span_key, value in zip(span_keys, category_values):
                if value:
                    category_kind_key = span_key
                    category_kind_value = value
                    break
            category = cls.SPAN_KEY_TO_CATEGORY.get(category_kind_key, CategoryCachedEnum.OTHER.value)
            endpoint_service_name = service_name if is_remote_service else metric_service_name

            if category_filter and category not in category_filter:
                continue
            if category_kind_value_filter and category_kind_value != category_kind_value_filter:
                continue
            if endpoint_name and span_name != endpoint_name:
                continue
            if target_service_name and not is_remote_service and endpoint_service_name != target_service_name:
                continue

            identity = (span_name, str(kind), endpoint_service_name, category_kind_key, category_kind_value)
            if identity in existing_identities:
                continue
            existing_identities.add(identity)
            merged_endpoints.append(
                {
                    "endpoint_name": span_name,
                    "kind": kind,
                    "service_name": endpoint_service_name,
                    "category_kind": {"key": category_kind_key, "value": category_kind_value},
                    "category": category,
                    "extra_data": None,
                    "app_name": app_name,
                }
            )

        return merged_endpoints

    @classmethod
    def _match_endpoint_metric_key(cls, metric, node, endpoint):
        if node and ServiceHandler.is_remote_service_by_node(node):
            # 自定义服务需要忽略掉调用方的服务名称来匹配指标
            remote_service_prefix = "|".join([endpoint["endpoint_name"], str(endpoint["kind"])])
            remote_service_suffix = "|".join([endpoint["category_kind"]["value"], ""])
            return next(
                (
                    key
                    for key in metric
                    if key.startswith(remote_service_prefix) and key.endswith(remote_service_suffix)
                ),
                None,
            )
        elif node and ComponentHandler.is_component_by_node(node):
            if node["extra_data"]["category"] == CategoryCachedEnum.DB.value:
                # 如果是 DB 类服务 则直接对比所有项目 服务名称需要改为原始名称
                component_prefix = cls._build_group_key(
                    endpoint,
                    overwrite_service_name=ComponentHandler.get_component_belong_service(node["topo_key"]),
                )
            elif node["extra_data"]["category"] == CategoryCachedEnum.MESSAGING.value:
                # 如果是 Messaging 类服务 不对比最后一项
                # (messaging.destination, 因为消息队列场景中可能同时存在 message.system 和 message.destination
                # 又因为拓扑发现中没有针对多个category_kind场景做处理所以这里忽略最后一项)
                component_prefix = cls._build_group_key(
                    endpoint,
                    ignore_index=-1,
                    overwrite_service_name=ComponentHandler.get_component_belong_service(node["topo_key"]),
                )
            else:
                component_prefix = cls._build_group_key(endpoint)

            # 组件类服务因为 endpoints 表已经根据特征字段(predicate_key)进行区分 所以直接对比前三项即可
            return next((key for key in metric if key.startswith(component_prefix)), None)

        else:
            group_key = cls._build_group_key(endpoint)
            if group_key in metric:
                return group_key
            if endpoint.get("category_kind", {}).get("key") == SpanAttributes.MESSAGING_SYSTEM:
                component_prefix = cls._build_group_key(endpoint, ignore_index=-1)
                return next((key for key in metric if key.startswith(component_prefix)), None)
            return None

    @classmethod
    def get_endpoint_metric(cls, metric, node, endpoint):
        matched_key = cls._match_endpoint_metric_key(metric, node, endpoint)
        return metric.get(matched_key, {}) if matched_key is not None else {}


class AlertQueryResource(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        start_time = serializers.IntegerField(label="开始时间")
        end_time = serializers.IntegerField(label="结束时间")
        strategy_id = serializers.IntegerField(label="策略ID", required=False)

    def format_alert_data(self, alert_level_result):
        # 所有时刻
        all_time_list = {}
        # 红色预警-时刻
        red_time_list = {}
        # 黄色预警-时刻
        yellow_time_list = {}
        # 蓝色提醒-时刻
        blue_time_list = {}
        # 存储各个时刻的颜色
        result_time = []
        for level in alert_level_result:
            series_dict = alert_level_result.get(level, {})
            series = series_dict.get("series", [])
            for data_series in series:
                name = data_series.get("name", "")
                data_list = data_series.get("data", [])
                # 如果是未恢复
                if name == AlertStatus.ABNORMAL:
                    for item_data in data_list:
                        num = item_data[1] if item_data[1] else 0
                        if num > 0:
                            if level == AlertLevel.ERROR:
                                red_time_list[item_data[0]] = num
                                # red_time_list.append(item_data[0])
                            elif level == AlertLevel.WARN:
                                yellow_time_list[item_data[0]] = num
                            else:
                                blue_time_list[item_data[0]] = num
                                # yellow_time_list.append(item_data[0])
                # 用"提示"-"已恢复"的时刻列表，去获取所有的时刻列表
                elif level == AlertLevel.INFO and name == AlertStatus.RECOVERED:
                    for item_data in data_list:
                        all_time_list[item_data[0]] = item_data[1] if item_data[1] else 0
                        # all_time_list.append(item_data[0])

        for time, value in all_time_list.items():
            if time in red_time_list:
                item = [[1, red_time_list[time]], time]
            elif time in yellow_time_list:
                item = [[2, yellow_time_list[time]], time]
            elif time in blue_time_list:
                item = [[3, blue_time_list[time]], time]
            else:
                item = [[4, 0], time]
            result_time.append(item)

        return result_time

    def get_alert_params(self, *params):
        application, bk_biz_id, start_time, end_time, level, strategy_id = params
        para = {
            "bk_biz_ids": [bk_biz_id],
            "start_time": start_time,
            "end_time": end_time,
            "interval": get_bar_interval_number(start_time, end_time),
            "query_string": f"metric: custom.{application.metric_result_table_id}.*",
            "conditions": [
                {"key": "severity", "value": [level]},
            ],
        }
        if strategy_id is not None:
            para["conditions"].append({"key": "strategy_id", "value": [strategy_id]})
        return para

    def get_alert_data(
        self,
        application: Application,
        bk_biz_id: int,
        start_time: int,
        end_time: int,
        strategy_id: int | None,
    ) -> dict[int, dict[str, Any]]:
        alert_level_result = {}
        for level in (AlertLevel.ERROR, AlertLevel.WARN, AlertLevel.INFO):
            para = self.get_alert_params(application, bk_biz_id, start_time, end_time, level, strategy_id)
            response = resource.fta_web.alert.alert_date_histogram(para)
            alert_level_result[level] = {"series": response["series"], "unit": ""}
        return alert_level_result

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        app_name = validated_request_data["app_name"]
        start_time = validated_request_data["start_time"]
        end_time = validated_request_data["end_time"]
        strategy_id = validated_request_data.get("strategy_id", None)
        try:
            application = Application.objects.get(app_name=app_name, bk_biz_id=bk_biz_id)
        except Application.DoesNotExist:
            raise ValueError("Application does not exist")

        format_alert_data = self.get_alert_data(application, bk_biz_id, start_time, end_time, strategy_id)
        time_list = self.format_alert_data(format_alert_data)

        # 告警直方图会多返回一个时间点，去掉尾点以匹配柱状图数量。
        return {
            "metrics": [],
            "series": [{"datapoints": time_list[:-1], "dimensions": {}, "target": "alert", "type": "bar", "unit": ""}],
        }


class ServiceInstancesResource(ServiceAndComponentCompatibleResource):
    need_dynamic_sort_column = True
    need_overview = True

    def get_sort_fields(self):
        return ["request_count", "error_rate"]

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        view_options = serializers.JSONField(label="页面设置", required=False)
        start_time = serializers.IntegerField(label="开始时间")
        end_time = serializers.IntegerField(label="结束时间")
        keyword = serializers.CharField(label="关键字", allow_blank=True)
        service_name = serializers.CharField(label="服务", allow_blank=True, default="")
        page = serializers.IntegerField(required=False, label="页码")
        page_size = serializers.IntegerField(required=False, label="每页条数")
        sort = serializers.CharField(required=False, label="排序条件", allow_blank=True)
        filter_dict = serializers.DictField(required=False, label="筛选条件", default={})
        filter_fields = serializers.DictField(required=False, label="匹配条件", default={})

    def get_columns(self, column_type=None):
        return [
            table_format.OverviewDataTableFormat(
                id="bk_instance_id",
                title=_lazy("实例概览"),
                name=_lazy("实例"),
                checked=True,
                disabled=True,
                width=248,
                min_width=120,
                max_width=300,
            ),
            table_format.StatusTableFormat(
                id="apdex",
                name=_lazy("状态"),
                checked=True,
                status_map_cls=ApdexCachedEnum,
                filterable=True,
                min_width=120,
            ),
            table_format.NumberTableFormat(
                id="request_count",
                name=_lazy("调用次数"),
                checked=True,
                overview_calculator=Calculator.sum(),
                min_width=120,
            ),
            table_format.NumberTableFormat(
                id="error_rate",
                name=_lazy("错误率"),
                checked=True,
                unit="percent",
                decimal=2,
                overview_calculator=Calculator.avg(),
                min_width=120,
            ),
            table_format.NumberTableFormat(
                id="avg_duration",
                name=_lazy("平均响应时间"),
                checked=True,
                unit="ns",
                decimal=2,
                overview_calculator=Calculator.avg(),
                min_width=120,
            ),
        ]

    def get_metric_handlers(self):
        return [
            RequestCountInstance,
            ApdexInstance,
            ErrorRateInstance,
            AvgDurationInstance,
        ]

    def get_filter_fields(self):
        return ["instance_id"]

    def perform_request(self, validated_request_data):
        application = Application.objects.filter(
            bk_biz_id=validated_request_data["bk_biz_id"], app_name=validated_request_data["app_name"]
        ).first()

        query_dict = {
            "bk_biz_id": validated_request_data["bk_biz_id"],
            "app_name": validated_request_data["app_name"],
            "service_name": [validated_request_data["service_name"]],
        }

        node = ServiceHandler.get_node(
            validated_request_data["bk_biz_id"],
            validated_request_data["app_name"],
            validated_request_data["service_name"],
            raise_exception=False,
        )

        if ComponentHandler.is_component_by_node(node):
            metric_data = ComponentHandler.get_service_component_instance_metrics(
                application,
                ComponentHandler.get_component_belong_service(node["topo_key"]),
                node["extra_data"]["kind"],
                node["extra_data"]["category"],
                validated_request_data["start_time"],
                validated_request_data["end_time"],
            )

        else:
            query_dict["filters"] = {
                "instance_topo_kind": TopoNodeKind.SERVICE,
            }

            metric_data = INSTANCE_LIST(
                application,
                start_time=validated_request_data["start_time"],
                end_time=validated_request_data["end_time"],
            )

        instances = RelationMetricHandler.list_instances(
            validated_request_data["bk_biz_id"],
            validated_request_data["app_name"],
            validated_request_data["start_time"],
            validated_request_data["end_time"],
            service_name=validated_request_data["service_name"],
        )

        for instance in instances:
            instance["app_name"] = validated_request_data["app_name"]
            instance["bk_instance_id"] = instance["apm_service_instance_name"]
            instance["service"] = validated_request_data["service_name"]

            instance.update(metric_data.get(instance["apm_service_instance_name"], {}))

        instances = handle_filter_fields(instances, validated_request_data.get("filter_fields"))
        return self.get_pagination_data(instances, validated_request_data)


class ServiceQueryExceptionResource(PageListResource):
    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务id")
        app_name = serializers.CharField(label="应用名称")
        page = serializers.IntegerField(required=False, label="页码")
        page_size = serializers.IntegerField(required=False, label="每页条数")
        start_time = serializers.IntegerField(required=True, label="数据开始时间")
        end_time = serializers.IntegerField(required=True, label="数据开始时间")
        filter_dict = serializers.DictField(required=False, label="过滤条件", default={})
        filter_params = serializers.DictField(required=False, label="过滤参数", default={})
        sort = serializers.CharField(required=False, label="排序条件", allow_blank=True)
        component_instance_id = serializers.CharField(required=False, label="组件实例id(组件页面下有效)")

    def get_columns(self, column_type=None):
        return [
            table_format.StringTableFormat(id="span_name", name="Span Name", checked=True),
            table_format.NumberTableFormat(id="count", name=_lazy("出现次数"), checked=True, sortable=True),
            table_format.LinkTableFormat(
                id="operate",
                name=_lazy("调用链"),
                url_format="/?bizId={bk_biz_id}#/trace/home/?app_name={app_name}"
                + "&search_type=scope"
                + "&listType=trace"
                + "&start_time={start_time}&end_time={end_time}"
                + "&sceneMode=span&filterMode=ui"
                + "&where=["
                '{{"key": "resource.service.name","operator": "equal","value": ["{service_name}"]}},'
                '{{"key": "span_name","operator": "equal","value": ["{span_name}"]}},'
                '{{"key": "resource.bk.instance.id","operator": "equal","value": ["{bk_instance_id}"]}},'
                '{{"key": "status.code","operator": "equal","value": [2]}}'
                "]",
                target="blank",
                event_key=SceneEventKey.SWITCH_SCENES_TYPE,
            ),
        ]

    def add_extra_params(self, params):
        return {"start_time": int(params["start_time"]) * 1000, "end_time": int(params["end_time"]) * 1000}

    def build_filter_params(self, filter_dict):
        result = [{"key": "status.code", "op": "=", "value": ["2"]}]
        for key, value in filter_dict.items():
            if value == "undefined":
                continue
            result.append({"key": key, "op": "=", "value": value if isinstance(value, list) else [value]})
        return result

    def perform_request(self, data):
        filter_params = self.build_filter_params(data["filter_params"])
        service_name = get_service_from_params(filter_params)
        if service_name:
            node = ServiceHandler.get_node(data["bk_biz_id"], data["app_name"], service_name, raise_exception=False)
            if ComponentHandler.is_component_by_node(node):
                ComponentHandler.build_component_filter_params(
                    data["bk_biz_id"],
                    data["app_name"],
                    service_name,
                    filter_params,
                    data.get("component_instance_id"),
                )

        query_dict = {
            "start_time": data["start_time"],
            "end_time": data["end_time"],
            "app_name": data["app_name"],
            "bk_biz_id": data["bk_biz_id"],
            "filter_params": filter_params,
        }

        exception_spans = api.apm_api.query_span(query_dict)
        mappings = {}

        service_name = data["filter_params"].get(OtlpKey.get_resource_key(ResourceAttributes.SERVICE_NAME))

        # 相同span, stats.message的作为一组
        for span in exception_spans:
            span_name = span[OtlpKey.SPAN_NAME]
            message = span.get(OtlpKey.STATUS, {}).get("message", "")
            if span["events"]:
                for event in span["events"]:
                    stacktrace = event.get(OtlpKey.ATTRIBUTES, {}).get(SpanAttributes.EXCEPTION_STACKTRACE, "")
                    key = (stacktrace, message, span_name)
                    if key in mappings:
                        mappings[key]["count"] += 1
                    else:
                        mappings[key] = {
                            "service_name": service_name,
                            "app_name": data["app_name"],
                            "bk_biz_id": data["bk_biz_id"],
                            "bk_instance_id": span[OtlpKey.RESOURCE].get(OtlpKey.BK_INSTANCE_ID),
                            "span_name": span_name,
                            "content": f"{message}\n{stacktrace}" if message or stacktrace else None,
                            "count": 1,
                            "operate": _lazy("调用链"),
                        }
            else:
                key = (None, message, span_name)
                if key in mappings:
                    mappings[key]["count"] += 1
                else:
                    mappings[key] = {
                        "service_name": service_name,
                        "app_name": data["app_name"],
                        "bk_biz_id": data["bk_biz_id"],
                        "bk_instance_id": span[OtlpKey.RESOURCE].get(OtlpKey.BK_INSTANCE_ID),
                        "span_name": span_name,
                        "content": message if message else None,
                        "count": 1,
                        "operate": _lazy("调用链"),
                    }

        return self.get_pagination_data(list(mappings.values()), data)


class ExceptionDetailListResource(Resource):
    UNKNOWN_EXCEPTION = "unknown"

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        start_time = serializers.IntegerField(label="开始时间")
        end_time = serializers.IntegerField(label="结束时间")
        filter_dict = serializers.DictField(label="过滤条件", required=False, default={})
        filter = serializers.CharField(label="条件", allow_blank=True, required=False)
        keyword = serializers.CharField(label="关键字", allow_blank=True, required=False)
        is_stack = serializers.BooleanField(label="是否有堆栈", required=False)

    def build_filter_params(self, filter_dict):
        result = [{"key": "status.code", "op": "=", "value": ["2"]}]
        for key, value in filter_dict.items():
            if value == "undefined":
                continue
            result.append({"key": key, "op": "=", "value": value if isinstance(value, list) else [value]})

        return result

    def handle_exception_type(self, type_mapping, app_name, total_count, span_name, service_name, exception_type):
        key = f"{span_name}: {exception_type}"
        if key in type_mapping:
            type_mapping[key]["count"] += 1
            percent = f"{round((type_mapping[key]['count'] / total_count) * 100, 2)}%"
            type_mapping[key]["percent"] = percent
        else:
            type_mapping[key] = {
                "id": f"{app_name}|{exception_type}",
                "name": key,
                "app_name": app_name,
                "exception_type": exception_type,
                "count": 1,
                "percent": f"{round((1 / total_count) * 100, 2)}%",
                "service_name": service_name,
                "endpoint_name": span_name,
            }

    def perform_request(self, validated_request_data):
        query_dict = {
            "start_time": validated_request_data["start_time"],
            "end_time": validated_request_data["end_time"],
            "app_name": validated_request_data["app_name"],
            "bk_biz_id": validated_request_data["bk_biz_id"],
            "filter_params": self.build_filter_params(validated_request_data["filter_dict"]),
        }
        if validated_request_data.get("filter"):
            query_dict["category"] = validated_request_data["filter"]

        exception_spans = api.apm_api.query_span(query_dict)
        trace_mapping = group_by(exception_spans, operator.itemgetter("trace_id"))

        mappings = {}
        total_count = 0
        for trace_id, spans in trace_mapping.items():
            event_errors = [span for span in (e for e in spans) if span["events"]]
            if not event_errors:
                total_count += len(spans)
                mappings[trace_id] = spans
            else:
                total_count += len(event_errors)
                mappings[trace_id] = event_errors

        type_mapping = {}
        # 不同的trace_id可能有相同的异常类型
        for trace_id, spans in mappings.items():
            for span in spans:
                span_name = span.get(OtlpKey.SPAN_NAME)
                service_name = span.get(OtlpKey.RESOURCE, {}).get(ResourceAttributes.SERVICE_NAME)
                if span["events"]:
                    # 此span有异常事件

                    for event in span["events"]:
                        exception_type = event.get(OtlpKey.ATTRIBUTES, {}).get(
                            SpanAttributes.EXCEPTION_TYPE, self.UNKNOWN_EXCEPTION
                        )
                        self.handle_exception_type(
                            type_mapping,
                            validated_request_data["app_name"],
                            total_count,
                            span_name,
                            service_name,
                            exception_type,
                        )
                else:
                    if not validated_request_data.get("is_stack", False):
                        self.handle_exception_type(
                            type_mapping,
                            validated_request_data["app_name"],
                            total_count,
                            span_name,
                            service_name,
                            self.UNKNOWN_EXCEPTION,
                        )

        return {
            "data": self.filter_keyword(
                sorted(list(type_mapping.values()), key=lambda i: i["count"], reverse=True),
                validated_request_data.get("keyword"),
            ),
            "filter": [],
            "sort": [],
        }

    def filter_keyword(self, data, keyword):
        if not keyword:
            return data

        res = []
        for r in data:
            if (
                keyword.lower() in r["name"].lower()
                or keyword.lower() in r["service_name"].lower()
                or keyword.lower() in r["endpoint_name"]
                or keyword.lower() in r["exception_type"]
            ):
                res.append(r)

        return res


class ErrorListByTraceIdsResource(PageListResource):
    def get_columns(self, column_type=None):
        endpoint_format = table_format.LinkTableFormat(
            id="endpoint",
            name=_lazy("接口"),
            checked=True,
            url_format="/application/?filter-endpoint_name={endpoint}"
            + "&filter-service_name={service_name}"
            + "&filter-app_name={app_name}&dashboardId=endpoint&sceneType=detail&sceneId=apm_application",
            target="event",
            event_key=SceneEventKey.SWITCH_SCENES_TYPE,
        )
        error_format = table_format.StackLinkTableFormat(
            id="message",
            name=_lazy("错误"),
            checked=True,
            url_format="/application/?filter-endpoint_name={endpoint}"
            + "&filter-exception_type={exception_type}&filter-service_name={service_name}"
            + "&filter-app_name={app_name}&dashboardId=error&sceneType=detail&sceneId=apm_application",
            target="event",
            event_key=SceneEventKey.SWITCH_SCENES_TYPE,
        )
        return [
            error_format,
            endpoint_format,
            table_format.LinkTableFormat(
                id="service_name",
                name=_lazy("服务"),
                checked=True,
                url_format="/service/?filter-service_name={service_name}&filter-app_name={app_name}",
                sortable=True,
            ),
            table_format.TimeTableFormat(id="first_time", name=_lazy("首次出现时间"), checked=True, sortable=True),
            table_format.TimeTableFormat(id="last_time", name=_lazy("最新出现时间"), checked=True, sortable=True),
            table_format.NumberTableFormat(id="error_count", name=_lazy("错误次数"), checked=True, sortable=True),
            table_format.LinkListTableFormat(
                id="operations",
                name=_lazy("操作"),
                links=[
                    table_format.LinkTableFormat(
                        id="operate",
                        name=_lazy("调用链"),
                        url_format="/?bizId={bk_biz_id}#/trace/home/?app_name={app_name}"
                        + "&search_type=scope"
                        + '&filter_dict={{"service":["{service_name}"],"endpoint":["{endpoint}"]}}'
                        + "&query_string=status.code:+2+",
                        target="blank",
                        event_key=SceneEventKey.SWITCH_SCENES_TYPE,
                    ),
                ],
            ),
        ]

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.CharField(label="业务ID")
        trace_ids = serializers.ListField(child=serializers.CharField(), label="traceId列表")
        view_options = serializers.JSONField(label="页面设置", required=False)
        start_time = serializers.CharField(label="开始时间")
        end_time = serializers.CharField(label="结束时间")
        keyword = serializers.CharField(label="关键字", allow_blank=True)
        filter = serializers.CharField(label="条件", allow_blank=True)
        service_name = serializers.CharField(label="服务", allow_blank=True, default="")
        page = serializers.IntegerField(required=False, label="页码")
        page_size = serializers.IntegerField(required=False, label="每页条数")
        sort = serializers.CharField(required=False, label="排序方法", allow_blank=True)
        filter_dict = serializers.DictField(required=False, label="筛选条件", default={})
        check_filter_dict = serializers.DictField(required=False, label="勾选条件", default={})

    def perform_request(self, validated_request_data):
        res = []
        app_relation = api.apm_api.query_app_by_trace(
            trace_ids=validated_request_data.pop("trace_ids"),
            bk_biz_id=validated_request_data["bk_biz_id"],
            start_time=validated_request_data["start_time"],
            end_time=validated_request_data["end_time"],
        )

        app_names = {(item["bk_biz_id"], item["app_name"]) for _, item in app_relation.items()}
        for bk_biz_id, app in app_names:
            request_data = dict(validated_request_data)
            request_data["bk_biz_id"] = bk_biz_id
            request_data["app_name"] = app
            res += ErrorListResource().get_data(request_data)

        paginated_data = self.get_pagination_data(res, validated_request_data)
        paginated_data["filter"] = CategoryCachedEnum.get_filter_fields()
        paginated_data["check_filter"] = []

        return paginated_data


class HostDetailResource(GetHostOrTopoNodeDetailResource):
    """主机详情"""

    class RequestSerializer(GetHostOrTopoNodeDetailResource.RequestSerializer):
        source_type = serializers.CharField(label="主机关联来源")

    def perform_request(self, params):
        # 此接口的作用是在主机详情的基础上增加一个关联来源字段 用在页面显示
        response = GetHostOrTopoNodeDetailResource()(**params)
        if not response or not isinstance(response, list):
            return response
        response.append(
            {"name": _("关联来源"), "type": "string", "value": HostHandler.SourceType.get_label(params["source_type"])}
        )
        return response


class HostInstanceDetailListResource(Resource):
    """关联主机列表"""

    class SpanSourceType:
        SPAN = "通过 Span 发现"
        SERVICE = "通过 Service 发现"

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        service_name = serializers.CharField(label="服务名称")
        keyword = serializers.CharField(label="关键字", allow_blank=True, required=False)
        start_time = serializers.IntegerField(label="开始时间", required=False)
        end_time = serializers.IntegerField(label="结束时间", required=False)
        span_id = serializers.CharField(label="SpanId", required=False)

    def perform_request(self, data):
        keyword = data.pop("keyword", None)
        span_id = data.pop("span_id", None)
        host_instances = [
            {**i, "source": self.SpanSourceType.SERVICE} for i in HostHandler.list_application_hosts(**data)
        ]

        if span_id:
            # 优先展示 span 关联的主机信息
            host_instances = [
                {**i, "source": self.SpanSourceType.SPAN}
                for i in HostHandler.find_host_in_span(data["bk_biz_id"], data["app_name"], span_id)
            ] + host_instances

        host_mapping = {
            int(i["bk_host_id"]): {
                **i,
                "id": i["bk_host_id"],
                "name": i["bk_host_innerip"],
                "status": CollectStatus.NODATA,
                "app_name": data["app_name"],
                "service_name": data["service_name"],
            }
            for i in self.remove_duplicates(host_instances)
        }

        res = self.filter_keyword(host_mapping, keyword)
        self.add_status(data["bk_biz_id"], res)
        return list(res.values())

    @classmethod
    def remove_duplicates(cls, hosts):
        visited = set()
        res = []
        for d in hosts:
            v = d.get("bk_host_innerip")
            if v not in visited:
                visited.add(v)
                res.append(d)
        return res

    def add_status(self, bk_biz_id, hosts):
        """添加主机 agent 状态字段"""
        if not hosts:
            return
        try:
            resource.performance.search_host_metric.get_agent_status(
                bk_biz_id,
                [
                    Host(
                        bk_host_innerip=hosts[i]["bk_host_innerip"],
                        bk_cloud_id=hosts[i]["bk_cloud_id"],
                        bk_host_id=hosts[i]["bk_host_id"],
                    )
                    for i in hosts
                ],
                hosts,
                check_nodeman=False,
            )
        except Exception as exc:
            logger.warning(
                "HostInstanceDetailListResource.add_status failed, bk_biz_id=%s, error=%s",
                bk_biz_id,
                exc,
                exc_info=True,
            )
            return
        # 根据 status 字段
        for k in hosts:
            status = hosts[k].get("status")
            if status is None:
                continue
            if status == 0:
                hosts[k]["status"] = CollectStatus.SUCCESS
            else:
                hosts[k]["status"] = CollectStatus.NODATA

    def filter_keyword(self, data, keyword):
        if not keyword:
            return data

        res = {}
        for i in data:
            for k, v in data[i].items():
                if keyword in v:
                    res[i] = data[i]
        return res


class MetricDetailStatisticsResource(Resource):
    """获取指标详情表格"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        app_name = serializers.CharField(label="应用名称")
        start_time = serializers.IntegerField(label="开始时间")
        end_time = serializers.IntegerField(label="结束时间")
        service_name = serializers.CharField(label="服务名称过滤", required=False)
        option_kind = serializers.CharField(label="选项主调/被调")
        data_type = serializers.ChoiceField(label="指标类型", choices=StatisticsMetric.get_choices())
        # 请求数无维度 错误数维度为 总数量+状态码 响应耗时维度为 平均耗时+MAX/MIN/P90/...
        dimension = serializers.CharField(label="下拉框维度", required=False, default="default")
        dimension_category = serializers.ChoiceField(
            label="下拉框维度分类",
            choices=ErrorMetricCategory.get_choices(),
            required=False,
        )

    def perform_request(self, validated_data):
        template = statistics.ServiceMetricStatistics.get_template(
            validated_data["data_type"],
            validated_data.get("option_kind"),
            validated_data.pop("dimension"),
            validated_data.get("service_name"),
            validated_data.get("dimension_category"),
        )
        s = statistics.ServiceMetricStatistics(**validated_data)
        return s.list(template)


class GetFieldOptionValuesResource(Resource):
    RequestSerializer = metric_serializers.GetFieldOptionValuesRequestSerializer

    def perform_request(self, validated_request_data):
        metric_helper: metric_group.MetricHelper = metric_group.MetricHelper(
            validated_request_data["bk_biz_id"], validated_request_data["app_name"]
        )
        option_values: list[str] = metric_helper.get_field_option_values(
            metric_field=validated_request_data["metric_field"],
            field=validated_request_data["field"],
            filter_dict=validated_request_data.get("filter_dict"),
            limit=validated_request_data["limit"],
            start_time=validated_request_data["start_time"],
            end_time=validated_request_data["end_time"],
        )
        return [{"value": value, "text": value} for value in sorted(option_values)]


class CalculateByRangeResource(Resource, call_analysis.RecordHelperMixin, call_analysis.PreCalculateHelperMixin):
    RequestSerializer = metric_serializers.CalculateByRangeRequestSerializer

    @classmethod
    def _merge(
        cls,
        metric_cal_type: str,
        group_fields: list[str],
        alias_aggregated_records_map: dict[str, list[dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        return merge_records(
            group_fields, alias_aggregated_records_map, functools.partial(cls.format_value, metric_cal_type)
        )

    def perform_request(self, validated_request_data):
        def _collect(_alias: str | None, **_kwargs):
            _group: metric_group.BaseMetricGroup = metric_group.MetricGroupRegistry.get(
                group_name,
                validated_request_data["bk_biz_id"],
                validated_request_data["app_name"],
                group_by=group_fields,
                filter_dict=validated_request_data.get("filter_dict"),
                time_shift=_alias,
                pre_calculate_helper=pre_calculate_helper,
                **(validated_request_data["options"].get(group_name) or {}),
            )
            alias_aggregated_records_map[_alias] = _group.handle(metric_cal_type, **_kwargs)

        baseline: str = validated_request_data["baseline"]
        metric_cal_type: str = validated_request_data["metric_cal_type"]
        alias_aggregated_records_map: dict[str, list[dict[str, Any]]] = {}
        group_name: str = validated_request_data["metric_group_name"]
        group_fields: list[str] = validated_request_data.get("group_by") or []
        pre_calculate_helper: PreCalculateHelper | None = self.get_helper_or_none(
            validated_request_data["bk_biz_id"], validated_request_data["app_name"]
        )

        run_threads(
            [
                InheritParentThread(
                    target=_collect,
                    args=(time_shift,),
                    kwargs={
                        "start_time": validated_request_data.get("start_time"),
                        "end_time": validated_request_data.get("end_time"),
                    },
                )
                for time_shift in validated_request_data["time_shifts"]
            ]
        )

        # 合并数据
        merged_records: list[dict[str, Any]] = self._merge(metric_cal_type, group_fields, alias_aggregated_records_map)

        aliases: list[str] = list(alias_aggregated_records_map.keys())
        # 计算增长率
        process_growth_rates(baseline, aliases, merged_records)
        if validated_request_data["metric_cal_type"] == metric_group.CalculationType.REQUEST_TOTAL.value:
            # 计算占比
            process_proportions(aliases, merged_records)

        return {"total": len(merged_records), "data": self._process_sorted(merged_records)}


class QueryDimensionsByLimitResource(Resource, call_analysis.RecordHelperMixin, call_analysis.PreCalculateHelperMixin):
    RequestSerializer = metric_serializers.QueryDimensionsByLimitRequestSerializer

    @classmethod
    def _format(cls, time_shift: str, group_fields: list[str], records: list[dict[str, Any]]):
        group_key_result_map: dict[tuple, Any] = {}
        time_offset_sec: int = parse_time_compare_abbreviation(time_shift)
        for record in records:
            # 时间偏移场景，需要转为字符串时间
            record["time"] = datetime.datetime.fromtimestamp(record["_time_"] // 1000 + time_offset_sec).strftime(
                "%Y-%m-%d %H:%M:%S"
            )

            group_key: tuple = tuple((field, record.get(field)) for field in group_fields)
            group_key_result_map[group_key] = record["_result_"]

        processed_records: list[dict[str, Any]] = []
        for group_key, result in group_key_result_map.items():
            processed_records.append({"dimensions": dict(group_key), "result": result})
        return processed_records

    @classmethod
    def _display_format(
        cls, metric_cal_type: str, group_fields: list[str], records: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        total: float = 0
        processed_records: list[dict[str, Any]] = []
        for record in records:
            value: float = cls.format_value(metric_cal_type, record["result"])
            total += value

            group_values: list[str] = []
            processed_record: dict[str, Any] = {"value": value, "dimensions": {}}
            for field in group_fields:
                # 按 GroupBy 序处理
                processed_record["dimensions"][field] = record["dimensions"].get(field) or ""
                group_values.append(processed_record["dimensions"][field])

            processed_record["name"] = "|".join(group_values)
            processed_records.append(processed_record)

        for record in processed_records:
            # 分母为 0，占比也设置为 0
            if total == 0:
                record["proportion"] = 0
                continue

            record["proportion"] = format_percent(
                (record["value"] / total) * 100, precision=2, sig_fig_cnt=1, readable_precision=4
            )

        return processed_records

    @classmethod
    def _get_extra_filter_dict(cls, records: list[dict[str, Any]]) -> dict[str, Any]:
        q: Q = Q()
        for record in records:
            # 处理维度值为 None 的情况，改写为 xx=“”，避免忽略掉这条线
            kv: dict[str, Any] = {k: v or "" for k, v in record["dimensions"].items()}
            if kv:
                q = q | Q(**kv)
        return q_to_dict(q)

    def perform_request(self, validated_request_data):
        group_name: str = validated_request_data["metric_group_name"]
        metric_cal_type: str = validated_request_data["metric_cal_type"]
        time_shift: str = validated_request_data.get("time_shift") or "0s"
        group_fields: list[str] = validated_request_data.get("group_by") or []
        pre_calculate_helper: PreCalculateHelper | None = self.get_helper_or_none(
            validated_request_data["bk_biz_id"], validated_request_data["app_name"]
        )
        group: metric_group.BaseMetricGroup = metric_group.MetricGroupRegistry.get(
            group_name,
            validated_request_data["bk_biz_id"],
            validated_request_data["app_name"],
            time_shift=time_shift,
            group_by=group_fields,
            filter_dict=validated_request_data.get("filter_dict"),
            pre_calculate_helper=pre_calculate_helper,
            **(validated_request_data["options"].get(group_name) or {}),
        )
        records: list[dict[str, Any]] = group.handle(
            validated_request_data["method"],
            qs_type=metric_cal_type,
            limit=validated_request_data["limit"],
            start_time=validated_request_data.get("start_time"),
            end_time=validated_request_data.get("end_time"),
        )
        records = self._format(time_shift, group_fields, records)

        result: dict[str, Any] = {"data": self._display_format(metric_cal_type, group_fields, records)}
        if validated_request_data.get("with_filter_dict"):
            result["extra_filter_dict"] = self._get_extra_filter_dict(records)
        return result

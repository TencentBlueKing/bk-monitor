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
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from datetime import datetime
from itertools import chain, groupby
from operator import itemgetter
from typing import Any

import arrow
from bk_monitor_base.strategy import list_strategy
from bkm_space.api import SpaceApi
from bkm_space.define import SpaceTypeEnum
from bkm_space.utils import BKMS_SPACE_ID_PREFIX, is_disabled_bkms_space
from django.conf import settings

from alarm_backends.constants import CONST_ONE_DAY
from alarm_backends.service.detect.timestamp_batch import (
    DUPLICATE_ROUTE_FIELD,
    GROUP_PREFIX,
    access_group_key,
    duplicate_route_id,
    inherit_access_state,
    require_access_lock,
)
from alarm_backends.core.cache.action_config import ActionConfigCacheManager
from alarm_backends.core.cache.base import CacheManager
from alarm_backends.core.cache.cmdb import (
    BusinessManager,
    ServiceTemplateManager,
    SetTemplateManager,
)
from bkmonitor.commons.tools import is_ipv6_biz
from bkmonitor.data_source.data_source import LogSearchTimeSeriesDataSource
from bkmonitor.models import (
    AlgorithmModel,
    StrategyHistoryModel,
    StrategyModel,
)
from bkmonitor.utils.common_utils import chunks, count_md5
from bkmonitor.utils.kubernetes import is_k8s_target
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from bkmonitor.strategy.strict_kpi import KPI_STRICT_LEGACY_ROUTE_KEY, strict_kpi_access_delay
from constants.cmdb import TargetNodeType
from constants.data_source import DataSourceLabel, DataTypeLabel, UnifyQueryDataSources
from constants.strategy import (
    AGG_METHOD_REAL_TIME,
    OS_RESTART_METRIC_ID,
    SYSTEM_PROC_PORT_METRIC_ID,
    AdvanceConditionMethod,
    TargetFieldType,
)
from core.drf_resource import api
from core.prometheus import metrics
from metadata.models.space import Space
from metadata.models.space.constants import SpaceStatus

logger = logging.getLogger("cache")


class StrategyCacheManager(CacheManager):
    """
    告警策略缓存
    """

    CACHE_TIMEOUT = CONST_ONE_DAY
    # 策略详情的缓存key
    CACHE_KEY_TEMPLATE = CacheManager.CACHE_KEY_PREFIX + ".strategy_{strategy_id}"
    # 策略ID列表缓存key
    IDS_CACHE_KEY = CacheManager.CACHE_KEY_PREFIX + ".strategy_ids"
    # 业务ID列表缓存key
    BK_BIZ_IDS_CACHE_KEY = CacheManager.CACHE_KEY_PREFIX + ".bk_biz_ids"
    # real time 走实时数据相关的策略
    REAL_TIME_CACHE_KEY = CacheManager.CACHE_KEY_PREFIX + ".real_time_strategy_ids"
    # no data 策略
    NO_DATA_CACHE_KEY = CacheManager.CACHE_KEY_PREFIX + ".no_data_strategy_ids"
    # 启用 aiops sdk 策略
    AIOPS_SDK_CACHE_KEY = CacheManager.CACHE_KEY_PREFIX + ".aiops_sdk_strategy_ids"
    # gse事件
    GSE_ALARM_CACHE_KEY = CacheManager.CACHE_KEY_PREFIX + ".gse_alarm_strategy_ids"
    # 自愈关联告警策略
    FTA_ALERT_CACHE_KEY = CacheManager.CACHE_KEY_PREFIX + ".fta_alert_strategy_ids"
    # 策略分组
    STRATEGY_GROUP_CACHE_KEY = CacheManager.CACHE_KEY_PREFIX + ".strategy_group"
    # 最近增量更新时间
    LAST_UPDATED_CACHE_KEY = CacheManager.CACHE_KEY_PREFIX + ".last_updated"
    # 事件型时序检测周期(默认60s)
    fake_event_agg_interval = 60
    # 实例维度
    instance_dimensions = {"bk_target_ip", "bk_target_service_instance_id", "bk_host_id"}

    @classmethod
    def transform_template_to_topo_nodes(
        cls,
        bk_tenant_id: str,
        target: dict,
        template_node_type: str,
        cache_manager: type[SetTemplateManager | ServiceTemplateManager],
    ):
        """
        转化模板为节点
        :param target: 监控目标
        :param template_node_type: 模板类型，可选[SET_TEMPLATE, SERVICE_TEMPLATE]
        :param cache_manager: 模板缓存管理器
        :return: 修改target后的监控项
        """
        if template_node_type == TargetNodeType.SET_TEMPLATE:
            bk_obj_id = "set"
        else:
            bk_obj_id = "module"

        new_value = []
        for node in target["value"]:
            instances = cache_manager.get(bk_tenant_id=bk_tenant_id, id=node["bk_inst_id"]) or []
            for instance in instances:
                new_value.append(
                    {
                        "bk_obj_id": bk_obj_id,
                        "bk_inst_id": instance if isinstance(instance, int) else instance["bk_inst_id"],  # 新老缓存兼容
                    }
                )
        target["field"] = target["field"].replace(template_node_type.lower(), "topo_node")
        target["value"] = new_value
        return target

    @classmethod
    def transform_template_target(cls, bk_biz_id, target):
        # 转化集群/服务模板为拓扑节点
        target_field = target["field"].upper()
        if TargetNodeType.SET_TEMPLATE in target_field:
            cls.transform_template_to_topo_nodes(
                bk_biz_id_to_bk_tenant_id(bk_biz_id), target, TargetNodeType.SET_TEMPLATE, SetTemplateManager
            )
        elif TargetNodeType.SERVICE_TEMPLATE in target_field:
            cls.transform_template_to_topo_nodes(
                bk_biz_id_to_bk_tenant_id(bk_biz_id), target, TargetNodeType.SERVICE_TEMPLATE, ServiceTemplateManager
            )

    @classmethod
    def handle_special_query_config(cls, bk_biz_id: int, is_ip_target, item):
        """
        预处理特殊情况的查询配置
        1. 根据目标类型补全特殊维度
        2. 伪事件型策略的metric_id处理
        """
        for query_config in item["query_configs"]:
            # promql类型策略无需处理
            if query_config.get("promql"):
                continue

            data_source_label = query_config["data_source_label"]
            data_type_label = query_config["data_type_label"]

            # 伪事件型策略的metric_id需要调整为事件型metric_id
            fake_event_metric_id_mapping = {
                "bk_monitor.system.env.uptime": OS_RESTART_METRIC_ID,
                "bk_monitor.pingserver.base.loss_percent": "bk_monitor.ping-gse",
                "bk_monitor.system.proc_port.proc_exists": SYSTEM_PROC_PORT_METRIC_ID,
            }
            if query_config["metric_id"] in fake_event_metric_id_mapping:
                query_config["metric_id"] = fake_event_metric_id_mapping[query_config["metric_id"]]
            # hack agg_interval with fake_event
            if query_config["metric_id"] in fake_event_metric_id_mapping.values():
                query_config["agg_interval"] = query_config.get("agg_interval", cls.fake_event_agg_interval)

            if query_config["metric_id"] == OS_RESTART_METRIC_ID:
                # 主机重启优化
                # alarm_backends/service/detect/strategy/os_restart.py:32
                query_config["alias"] = "a"
                # 1h 内的都查上
                item["expression"] = "a <= 3600"
            # 指定业务进行事件优化，副作用: 优化后的策略触发的告警，无法基于数据正常进行恢复，只能变成无数据恢复
            if bk_biz_id in settings.OPTZ_FAKE_EVENT_BIZ_IDS:
                if query_config["metric_id"] == "bk_monitor.ping-gse":
                    # alarm_backends/service/detect/strategy/ping_unreachable.py:37
                    query_config["alias"] = "a"
                    item["expression"] = "a >= 1"
                if query_config["metric_id"] == SYSTEM_PROC_PORT_METRIC_ID:
                    # alarm_backends/service/detect/strategy/proc_port.py:32
                    query_config["alias"] = "a"
                    item["expression"] = "a != 1"

            query_config.setdefault("agg_dimension", [])
            is_instance_dimension = cls.instance_dimensions & set(query_config["agg_dimension"])

            # 如果是静态IP监控目标，需要补全维度，避免监控目标失效
            if is_ip_target:
                if data_source_label == DataSourceLabel.BK_FTA and data_type_label == DataTypeLabel.EVENT:
                    query_config["agg_dimension"].extend(["ip", "bk_cloud_id"])
                elif not is_instance_dimension:
                    if is_ipv6_biz(bk_biz_id):
                        query_config["agg_dimension"].extend(["bk_host_id"])
                    else:
                        query_config["agg_dimension"].extend(["bk_target_ip", "bk_target_cloud_id"])

                query_config["agg_dimension"] = sorted(set(query_config["agg_dimension"]))

            # 日志关键字告警按节点聚合需要使用bk_obj_id和bk_inst_id
            if data_source_label == DataSourceLabel.BK_MONITOR_COLLECTOR and data_type_label == DataTypeLabel.LOG:
                if not is_ip_target and not is_instance_dimension:
                    query_config["agg_dimension"].extend(["bk_obj_id", "bk_inst_id"])

    @classmethod
    def transform_targets(cls, item):
        """
        转换为ip的监控目标字段
        """
        for condition in chain(*item["target"]):
            if condition["field"] == "ip":
                condition["field"] = "bk_target_ip"

            for value in condition["value"]:
                if "ip" in value:
                    value["bk_target_ip"] = value["ip"]
                    del value["ip"]

                if "bk_cloud_id" in value:
                    value["bk_target_cloud_id"] = value["bk_cloud_id"]
                    del value["bk_cloud_id"]

    @classmethod
    def get_disabled_bkms_biz_ids(cls) -> set[int]:
        """每轮读取持久状态，策略执行资格不使用进程内空间缓存。"""
        spaces = Space.objects.filter(
            space_type_id=SpaceTypeEnum.BKCI.value,
            space_id__istartswith=BKMS_SPACE_ID_PREFIX,
            status=SpaceStatus.DISABLED.value,
        ).values("id", "space_type_id", "space_id", "status")
        return {-space["id"] for space in spaces if is_disabled_bkms_space(space)}

    @classmethod
    def get_strategies_map(cls, bk_biz_ids: set[int] | list[int] | None = None) -> dict:
        """
        获取全部策略配置, 返回字典格式
        """
        disabled_bkms_biz_ids = cls.get_disabled_bkms_biz_ids()
        list_kwargs: dict[str, Any] = {
            "apply_converters": False,
            "is_enabled": True,
        }
        if bk_biz_ids:
            list_kwargs["bk_biz_ids"] = sorted(set(bk_biz_ids))
        # 根据给定的过滤条件，从数据库中筛选出所有启用的策略模型，并将它们转换为字典形式
        # 这个映射的键是策略的唯一标识符，值是策略的内容，便于进一步处理和使用
        strategy_configs_map: dict[int, dict[str, Any]] = {
            strategy_config["id"]: strategy_config for strategy_config in list_strategy(**list_kwargs)["data"]
        }
        invalid_strategy_ids = [
            strategy_id
            for strategy_id, strategy_config in strategy_configs_map.items()
            if strategy_config.get("is_invalid")
        ]

        result_map = {}
        cls.fake_event_agg_interval = getattr(settings, "FAKE_EVENT_AGG_INTERVAL", 60)
        for strategy_id, strategy_config in strategy_configs_map.items():
            if strategy_config["bk_biz_id"] in disabled_bkms_biz_ids:
                continue
            # 过滤没有item的策略
            if not strategy_config["items"]:
                logger.warning(f"strategy({strategy_config['id']}) items is empty")
                continue

            # 过滤没有query_config的监控项
            if not all(item["query_configs"] for item in strategy_config["items"]):
                logger.warning(f"strategy({strategy_config['id']}) query_config is empty")
                continue

            try:
                is_aiops_algorithm = False
                items = strategy_config.get("items", [])
                if items:
                    is_aiops_list = [
                        algorithm["type"] in AlgorithmModel.AIOPS_ALGORITHMS
                        for item in items
                        for algorithm in item.get("algorithms") or []
                    ]
                    is_aiops_algorithm = all(is_aiops_list) and len(is_aiops_list) > 0

                if is_aiops_algorithm:
                    for detect in strategy_config.get("detects") or []:
                        detect["trigger_config"]["count"] = 1
                        detect["trigger_config"]["check_window"] = 5

                if cls.handle_strategy(strategy_config):
                    result_map[strategy_id] = strategy_config
            except Exception as e:
                logger.exception("refresh strategy error when handle_strategy[%s]: %s", strategy_id, e)
        # 分批清除已有的失效标记，单批失败不影响后续批次和策略缓存刷新。
        for strategy_ids in chunks(invalid_strategy_ids, 1000):
            try:
                StrategyModel.objects.filter(id__in=strategy_ids, is_invalid=True).update(
                    is_invalid=False, invalid_type=""
                )
            except Exception:
                logger.exception("reset invalid strategy status failed, batch_size=%s", len(strategy_ids))
        return result_map

    @classmethod
    def get_strategies(cls, bk_biz_ids: set[int] | list[int] | None = None) -> list[dict]:
        """
        获取全部策略配置
        """
        # 获取字典格式的全部策略配置
        result_map = cls.get_strategies_map(bk_biz_ids)

        # 提取所有的策略配置重新组成一个列表
        result = []
        for strategy_id, strategy_config in result_map.items():
            result.append(strategy_config)

        return result

    @classmethod
    def canonical_query_output_config(cls, config: dict) -> dict:
        if not isinstance(config, dict):
            raise ValueError("query_output_config must be an object")
        return {
            "response_contract": str(config.get("response_contract", "")).strip(),
            "legacy_output_ref": str(config.get("legacy_output_ref", "")).strip(),
            "output_list": sorted(
                [
                    {
                        "reference_name": str(output.get("reference_name", "")).strip(),
                        "expression": str(output.get("expression", "")).strip(),
                    }
                    for output in config.get("output_list") or []
                ],
                key=lambda output: output["reference_name"],
            ),
        }

    @staticmethod
    def _agg_condition_identity(conditions: list) -> str:
        """保留条件顺序，值列表顺序不参与分组。"""
        normalized = []
        for condition in conditions:
            item = dict(condition)
            value = item.get("value")
            if isinstance(value, list):
                item["value"] = sorted(value, key=lambda entry: json.dumps(entry, sort_keys=True, default=str))
            normalized.append(item)
        return count_md5(normalized, list_sort=False)

    @classmethod
    def get_query_md5(cls, bk_biz_id: int, item: dict) -> str:
        """
        生成监控项查询MD5
        """
        item = copy.deepcopy(item)

        promql_multi_expression = len(item["query_configs"]) > 1 and all(
            (config.get("data_source_label"), config.get("data_type_label"), config.get("expression_mode"))
            == (DataSourceLabel.PROMETHEUS, DataTypeLabel.TIME_SERIES, "promql")
            for config in item["query_configs"]
        )
        window_delay = strict_kpi_access_delay(item)
        configs = []
        for query_config in item["query_configs"]:
            params = {
                "bk_biz_id": int(bk_biz_id),
                "data_source_label": query_config["data_source_label"],
                "data_type_label": query_config["data_type_label"],
                "agg_method": query_config.get("agg_method"),
                "agg_interval": query_config.get("agg_interval"),
                "agg_dimension": query_config.get("agg_dimension"),
                "agg_condition": query_config.get("agg_condition"),
                "result_table_id": query_config.get("result_table_id"),
                "metric_field": query_config.get("metric_field"),
                "keywords_query_string": query_config.get("query_string"),
            }

            # The access worker uses the first item's window for the whole query group.
            if window_delay is not None:
                params["strict_kpi_access_delay"] = window_delay

            # 计算函数加入md5计算
            if query_config.get("functions"):
                params["functions"] = query_config["functions"]

            if query_config.get("promql"):
                params["promql"] = query_config["promql"]

            if promql_multi_expression:
                # 仅新执行模式扩展身份；别名与原始查询绑定，避免复用不同表达式的结果。
                params["expression_mode"] = query_config["expression_mode"]
                params["alias"] = query_config.get("alias")

            # 日志平台来源数据需要加上index_set_id作为查询条件
            if params["data_source_label"] == DataSourceLabel.BK_LOG_SEARCH:
                params["index_set_id"] = query_config["index_set_id"]
            elif (
                params["data_source_label"] == DataSourceLabel.CUSTOM
                and params["data_type_label"] == DataTypeLabel.EVENT
            ):
                # 存量配置可能缺失 custom_event_name（历史版本该字段允许缺省），为空时不过滤事件名
                if query_config.get("custom_event_name"):
                    params["custom_event_name"] = query_config["custom_event_name"]
            elif params["data_source_label"] == DataSourceLabel.BK_FTA:
                params["alert_name"] = query_config["alert_name"]
            elif (
                params["data_source_label"] == DataSourceLabel.BK_MONITOR_COLLECTOR
                and params["data_type_label"] == DataTypeLabel.ALERT
            ):
                params["bkmonitor_strategy_id"] = query_config["bkmonitor_strategy_id"]

            # 除了统一查询模块支持的数据源外，时序数据如果含有复杂查询条件，则查询时不添加该条件
            # 日志仅黑名单业务查询后过滤，其余经 UnifyQuery 下推条件，同组共用首个监控项的查询，条件必须参与分组
            if (
                (params["data_source_label"], params["data_type_label"]) not in UnifyQueryDataSources
                and params["data_type_label"] == DataTypeLabel.TIME_SERIES
                and params.get("agg_condition")
                and (
                    params["data_source_label"] != DataSourceLabel.BK_LOG_SEARCH
                    or LogSearchTimeSeriesDataSource.is_unify_query_black_biz(params["bk_biz_id"])
                )
            ):
                for condition in query_config["agg_condition"]:
                    if condition["method"] in AdvanceConditionMethod:
                        params["agg_condition"] = []
                        break

            # 条件顺序决定 AND/OR 分组。count_md5 默认排序列表，会把 (A AND B) OR C 与 A OR (C AND B) 收成同一查询。
            if (
                params["data_source_label"] == DataSourceLabel.BK_LOG_SEARCH
                and params.get("agg_condition")
                and not LogSearchTimeSeriesDataSource.is_unify_query_black_biz(params["bk_biz_id"])
            ):
                params["agg_condition"] = cls._agg_condition_identity(params["agg_condition"])

            configs.append(params)

        # 只有一个查询配置时与单指标时保持一致，避免策略大幅波动
        legacy_query_identity = (
            configs[0]
            if len(configs) == 1 and len(item.get("expression", "").strip(" ")) <= 1
            else {"expression": item["expression"], "query_configs": configs}
        )
        query_identity = legacy_query_identity
        if "query_output_config" in item:
            query_identity = {
                "legacy_query": legacy_query_identity,
                "query_output_config": cls.canonical_query_output_config(item["query_output_config"]),
            }
        # 未配置或清除覆盖时保留原有身份，不将全局默认值注入旧策略的分组。
        if item.get("access_lookback_periods") is not None:
            query_identity["access_lookback_periods"] = item["access_lookback_periods"]
        return count_md5(query_identity)

    @classmethod
    def handle_strategy(cls, strategy: dict) -> bool:
        """
        策略预处理
        """
        strategy["is_invalid"] = False
        strategy["invalid_type"] = ""
        strategy["update_time"] = arrow.get(strategy["update_time"]).timestamp
        strategy["create_time"] = arrow.get(strategy["create_time"]).timestamp

        if not strategy["items"]:
            return False

        for item in strategy["items"]:
            # 补充item的更新时间
            item["update_time"] = arrow.get(strategy["update_time"]).timestamp

            query_config = item["query_configs"][0]
            data_source_label = query_config["data_source_label"]
            data_type_label = query_config["data_type_label"]

            # 修改监控目标字段为ip的情况
            cls.transform_targets(item)

            # 保留计算平台时序查询的时间字段修正。
            for config in item["query_configs"]:
                if (
                    config["data_type_label"] == DataTypeLabel.TIME_SERIES
                    and config["data_source_label"] == DataSourceLabel.BK_DATA
                    and "time_field" in config
                    and config["time_field"] != "dtEventTimeStamp"
                ):
                    logger.warning(
                        f"strategy cache conflict: strategy: {strategy['id']}, source from bk_data"
                        f" but time_field is not [dtEventTimeStamp]"
                    )
                    config["time_field"] = "dtEventTimeStamp"

            # 监控目标预处理
            if item["target"] and item["target"][0]:
                target = item["target"][0][0]
                is_ip_target = target["field"] == "bk_target_ip"

                # 根据目标类型补全特殊维度
                cls.handle_special_query_config(strategy["bk_biz_id"], is_ip_target, item)

                cls.transform_template_target(strategy["bk_biz_id"], target)

                # 如果value为空，则说明模板下不存在节点，过滤掉
                if not target["value"]:
                    logger.info(f"skip strategy({strategy['id']}) because target is empty")
                    return False

            # 智能异常检测算法，结果表是存在intelligent_detect中，需要用这个配置
            if query_config.get("intelligent_detect") and not query_config["intelligent_detect"].get("use_sdk", False):
                raw_query_config = query_config.copy()
                raw_query_config.pop("intelligent_detect")
                query_config["raw_query_config"] = raw_query_config
                query_config.update(query_config["intelligent_detect"])

                if query_config.get("extend_fields") and isinstance(query_config["extend_fields"], dict):
                    query_config.update(query_config["extend_fields"])

            elif len(item.get("algorithms", [])) > 1 and strict_kpi_access_delay(item) is not None:
                # The old result table can override the aggregation period of the raw metric.
                # Keep the effective period for every algorithm sharing this query.
                legacy = (query_config["intelligent_detect"].get(KPI_STRICT_LEGACY_ROUTE_KEY) or {}).get(
                    "intelligent_detect", {}
                )
                interval = (legacy.get("extend_fields") or {}).get("agg_interval", legacy.get("agg_interval"))
                if interval is not None:
                    query_config["agg_interval"] = interval

            # 补充查询配置md5，后续进行分组查询
            is_series = data_type_label in [DataTypeLabel.TIME_SERIES, DataTypeLabel.LOG]
            is_custom_event = data_source_label == DataSourceLabel.CUSTOM and data_type_label == DataTypeLabel.EVENT
            is_fta_event = data_source_label == DataSourceLabel.BK_FTA and data_type_label == DataTypeLabel.EVENT
            if not any([is_series, is_custom_event, is_fta_event]):
                item["query_md5"] = ""
            else:
                item["query_md5"] = access_group_key(cls.get_query_md5(strategy["bk_biz_id"], item), strategy.get("id"))

            return True

        return True

    @classmethod
    def get_strategy_ids(cls):
        """
        从缓存获取策略ID列表
        :return: 策略ID列表
        :rtype: list[int]
        """
        return json.loads(cls.cache.get(cls.IDS_CACHE_KEY) or "[]")

    @classmethod
    def get_strategy_by_ids(cls, strategy_ids: list[int]) -> list[dict]:
        """
        从缓存中获取策略详情
        """
        if not strategy_ids:
            return []
        keys = [cls.CACHE_KEY_TEMPLATE.format(strategy_id=strategy_id) for strategy_id in strategy_ids]
        strategies = []
        for sub_keys in chunks(keys, 1000):
            strategies.extend(cls.cache.mget(sub_keys))
        return [json.loads(strategy) for strategy in strategies if strategy]

    @classmethod
    def get_strategy_by_id(cls, strategy_id: int) -> dict:
        """
        从缓存中获取策略详情
        """
        strategy = json.loads(cls.cache.get(cls.CACHE_KEY_TEMPLATE.format(strategy_id=strategy_id)) or "null")
        return strategy

    @classmethod
    def get_all_bk_biz_ids(cls) -> list:
        """
        获取有策略的全部业务ID
        """
        bk_biz_ids = json.loads(cls.cache.get(cls.BK_BIZ_IDS_CACHE_KEY) or "[]")
        if not bk_biz_ids:
            strategies = StrategyModel.objects.filter(is_enabled=True).only("bk_biz_id").distinct()
            bk_biz_ids = [strategy.bk_biz_id for strategy in strategies]
        return bk_biz_ids

    @classmethod
    def get_time_series_strategy_ids(cls) -> Iterable:
        """
        获取时序性策略ID列表
        """
        # 1. 所有的配置的策略
        all_strategy_ids = set(map(int, cls.get_strategy_ids()))

        # 2. 系统事件、自定义字符型、进程托管事件相关策略
        custom_event_strategy_ids = set(map(int, chain(*list(cls.get_gse_alarm_strategy_ids().values()))))

        # 3. 实时数据相关策略
        real_time = cls.get_real_time_data_strategy_ids()
        real_time_strategy_ids = set(map(int, chain(*[s for r in list(real_time.values()) for s in list(r.values())])))

        # 4. 自愈相关策略
        fta_alert = cls.get_fta_alert_strategy_ids()
        fta_alert_strategy_ids = set(map(int, chain(*[s for r in list(fta_alert.values()) for s in list(r.values())])))

        return all_strategy_ids - custom_event_strategy_ids - real_time_strategy_ids - fta_alert_strategy_ids

    @classmethod
    def get_real_time_data_strategy_ids(cls):
        """
        获取real time 走实时数据相关的策略

        type:dict(rt_id -> bk_biz_id -> strategy_ids)
        """
        return json.loads(cls.cache.get(cls.REAL_TIME_CACHE_KEY) or "{}")

    @classmethod
    def get_gse_alarm_strategy_ids(cls):
        """
        获取gse事件策略
        :return: 策略ID列表
        :rtype: dict
        """
        return json.loads(cls.cache.get(cls.GSE_ALARM_CACHE_KEY) or "{}")

    @classmethod
    def get_nodata_strategy_ids(cls) -> list[int]:
        """
        获取无数据策略ID列表
        """
        return json.loads(cls.cache.get(cls.NO_DATA_CACHE_KEY) or "[]")

    @classmethod
    def get_aiops_sdk_strategy_ids(cls) -> list[int]:
        """
        获取启用AIOPS SDK 相关策略
        """
        return json.loads(cls.cache.get(cls.AIOPS_SDK_CACHE_KEY) or "[]")

    @classmethod
    def get_fta_alert_strategy_ids(cls, strategy_id=None, alert_name=None) -> dict:
        """
        获取自愈关联告警策略
        :rtype: dict (bk_biz_id -> strategy_ids)
        """
        strategy_ids = None
        if strategy_id:
            strategy_ids = cls.cache.hget(cls.FTA_ALERT_CACHE_KEY, f"strategy|{strategy_id}")
        elif alert_name:
            strategy_ids = cls.cache.hget(cls.FTA_ALERT_CACHE_KEY, f"alert|{alert_name}")
        if not strategy_ids:
            return {}
        return json.loads(strategy_ids)

    @classmethod
    def get_all_groups(cls):
        """
        获取全部策略分组信息
        :return:
        """
        return cls.cache.hgetall(cls.STRATEGY_GROUP_CACHE_KEY)

    @classmethod
    def get_strategy_group_keys(cls):
        """
        获取全部策略分组key
        :return:
        """
        return cls.cache.hkeys(cls.STRATEGY_GROUP_CACHE_KEY)

    @classmethod
    def get_strategy_group_detail(cls, strategy_group_key):
        # 这个函数不要再调用了
        data = cls.cache.hget(cls.STRATEGY_GROUP_CACHE_KEY, strategy_group_key) or "{}"
        return json.loads(data)

    @classmethod
    def refresh_strategy_ids(cls, strategies: list[dict], to_be_deleted_strategy_ids=None):
        """
        刷新策略ID列表缓存

        该方法主要用于更新策略ID列表的缓存。它通过比较传入的策略ID列表与当前缓存中的ID列表，
        来更新缓存以反映最新的策略状态。如果指定了要删除的策略ID列表，则会相应地从当前缓存中
        移除这些ID，并根据新的策略列表更新缓存。

        :param strategies: 当前所有的策略信息列表，每条策略包含唯一的ID。
        :param to_be_deleted_strategy_ids: 可选参数，指定需要从缓存中删除的策略ID列表。
        """
        # 从传入的策略列表中提取所有策略的ID，形成一个新集合。
        updated_strategy_ids: set = {strategy["id"] for strategy in strategies}
        # 从缓存中获取当前保存的所有策略ID，形成一个集合。
        old_strategy_ids: set = set(cls.get_strategy_ids())
        # 获取当前存在的业务ID列表
        disabled_bkms_biz_ids = cls.get_disabled_bkms_biz_ids()
        existed_bk_biz_ids = set(BusinessManager.keys()) - disabled_bkms_biz_ids
        # 不存在的业务id的策略id集合
        invalid_strategy_ids = set()

        # 把不存在的业务id的策略id存到 invalid_strategy_ids 集合内
        for strategy in strategies:
            if strategy["bk_biz_id"] not in existed_bk_biz_ids:
                invalid_strategy_ids.add(strategy["id"])

        # 找出已经存在于缓存中，但是业务id已经失效的策略
        missing_strategy_ids = old_strategy_ids - updated_strategy_ids
        for strategy_ids in chunks(list(missing_strategy_ids), 1000):
            cache_keys = [cls.CACHE_KEY_TEMPLATE.format(strategy_id=strategy_id) for strategy_id in strategy_ids]
            for strategy_id, raw_detail in zip(strategy_ids, cls.cache.mget(cache_keys)):
                strategy_detail = json.loads(raw_detail or "null")
                if strategy_detail and strategy_detail["bk_biz_id"] not in existed_bk_biz_ids:
                    invalid_strategy_ids.add(strategy_id)

        # 如果指定了需要删除的策略ID列表，则进行增量更新。
        if to_be_deleted_strategy_ids is not None:
            invalid_strategy_ids.update(to_be_deleted_strategy_ids)
        else:
            # 全量构建可能跳过解析失败的策略，也可能落后于并发增量刷新。
            # 仅清理数据库中已停用或删除的旧策略，保留仍启用的缓存。
            if missing_strategy_ids:
                enabled_strategy_ids = set(
                    StrategyModel.objects.filter(id__in=missing_strategy_ids, is_enabled=True)
                    .exclude(bk_biz_id__in=disabled_bkms_biz_ids)
                    .values_list("id", flat=True)
                )
                invalid_strategy_ids.update(missing_strategy_ids - enabled_strategy_ids)
        # 增量更新
        # 原列表(old_strategy_ids) - 删除(invalid_strategy_ids) + 更新(updated_strategy_ids) -> 去重
        updated_strategy_ids |= old_strategy_ids - set(invalid_strategy_ids)

        # 更新缓存中的策略ID列表。
        cls.cache.set(cls.IDS_CACHE_KEY, json.dumps(list(updated_strategy_ids)), cls.CACHE_TIMEOUT)

        # 遍历旧的策略ID列表，检查是否有不在新策略列表中的ID。
        for strategy_id in old_strategy_ids:
            # 如果旧列表中的ID在新列表中找不到，则说明该策略已被删除或更改。
            if strategy_id not in updated_strategy_ids:
                logger.info(f"[smart_strategy_cache]: refresh_strategy_ids delete strategy: {strategy_id}")
                # 从缓存中删除该策略的相关信息。
                cls.cache.delete(cls.CACHE_KEY_TEMPLATE.format(strategy_id=strategy_id))

    @classmethod
    def refresh_bk_biz_ids(cls, strategies: list[dict], partial=None):
        """
        刷新配置了策略的业务ID列表
        """
        bk_biz_ids = {strategy["bk_biz_id"] for strategy in strategies}
        if partial is None:
            # 全量刷新
            return cls.cache.set(cls.BK_BIZ_IDS_CACHE_KEY, json.dumps(list(bk_biz_ids)), cls.CACHE_TIMEOUT)

        # 增量刷新
        old_bk_biz_ids = cls.get_all_bk_biz_ids()
        logger.info(f"[smart_strategy_cache]: refresh_bk_biz_ids old_bk_biz_ids: {len(old_bk_biz_ids)}")
        for biz_id in bk_biz_ids:
            # 发生变更的业务ID不在旧的业务ID列表中，则添加到旧的业务ID列表中
            if biz_id not in old_bk_biz_ids:
                old_bk_biz_ids.append(biz_id)
        logger.info(f"[smart_strategy_cache]: refresh_bk_biz_ids new_bk_biz_ids: {len(old_bk_biz_ids)}")
        return cls.cache.set(cls.BK_BIZ_IDS_CACHE_KEY, json.dumps(old_bk_biz_ids), cls.CACHE_TIMEOUT)

    @classmethod
    def refresh_real_time_strategy_ids(cls, strategies: list[dict]):
        """
        刷新实时数据的相关策略
        :param strategies: 策略列表
        :cache data: type:dict(rt_id -> bk_biz_id -> strategy_ids)
        """
        real_time_strategys = {}
        for strategy in strategies:
            try:
                bk_biz_id = strategy["bk_biz_id"]
                item = strategy["items"][0]
                query_config = item["query_configs"][0]
                data_type_label = query_config["data_type_label"]
                if (
                    data_type_label == DataTypeLabel.TIME_SERIES
                    and query_config.get("agg_method") == AGG_METHOD_REAL_TIME
                ):
                    real_time_strategys.setdefault(query_config["result_table_id"], {}).setdefault(
                        bk_biz_id, []
                    ).append(strategy["id"])
            except Exception as e:
                logger.exception("refresh strategy error when refresh_real_time_strategy_ids: %s", e)

        cls.cache.set(cls.REAL_TIME_CACHE_KEY, json.dumps(real_time_strategys), cls.CACHE_TIMEOUT)

    @classmethod
    def refresh_nodata_strategy_ids(cls, strategies: list[dict]):
        """
        刷新无数据策略ID列表缓存
        """
        nodata_strategy_ids = []
        for strategy in strategies:
            for item in strategy["items"]:
                no_data_config = item.get("no_data_config")
                if no_data_config and no_data_config.get("is_enabled"):
                    nodata_strategy_ids.append(strategy["id"])
                    continue

        cls.cache.set(cls.NO_DATA_CACHE_KEY, json.dumps(nodata_strategy_ids), cls.CACHE_TIMEOUT)

    @classmethod
    def refresh_aiops_sdk_strategy_ids(cls, strategies: list[dict]):
        """
        刷新启用了aiops sdk模块的策略ID列表缓存
        """
        aiops_sdk_strategy_ids = []
        for strategy in strategies:
            for item in strategy["items"]:
                query_config = item["query_configs"][0]
                intelligent_detect = query_config.get("intelligent_detect") or {}
                if intelligent_detect.get("use_sdk"):
                    aiops_sdk_strategy_ids.append(strategy["id"])

        cls.cache.set(cls.AIOPS_SDK_CACHE_KEY, json.dumps(aiops_sdk_strategy_ids), cls.CACHE_TIMEOUT)

    @classmethod
    def refresh_gse_alarm_strategy_ids(cls, strategies: list[dict]):
        """
        刷新gse事件策略ID列表缓存
        """
        gse_event_strategy_ids = defaultdict(list)
        for strategy in strategies:
            try:
                item = strategy["items"][0]
                query_config = item["query_configs"][0]
                data_source_label = query_config["data_source_label"]
                data_type_label = query_config["data_type_label"]
                if data_source_label == DataSourceLabel.BK_MONITOR_COLLECTOR and data_type_label == DataTypeLabel.EVENT:
                    gse_event_strategy_ids[strategy["bk_biz_id"]].append(strategy["id"])
            except Exception as e:
                logger.exception("refresh strategy error when refresh_gse_alarm_strategy_ids: %s", e)

        cls.cache.set(cls.GSE_ALARM_CACHE_KEY, json.dumps(gse_event_strategy_ids), cls.CACHE_TIMEOUT)

    @classmethod
    def refresh_fta_alert_strategy_ids(cls, strategies: list[dict]):
        """
        刷新自愈策略列表缓存
        """
        fta_alert_strategy_ids = {}
        for strategy in strategies:
            try:
                for item in strategy["items"]:
                    for query_config in item["query_configs"]:
                        data_source_label = query_config["data_source_label"]
                        data_type_label = query_config["data_type_label"]
                        if data_type_label != DataTypeLabel.ALERT:
                            continue

                        if data_source_label == DataSourceLabel.BK_MONITOR_COLLECTOR:
                            fta_alert_strategy_ids.setdefault(
                                f"strategy|{query_config['bkmonitor_strategy_id']}", {}
                            ).setdefault(strategy["bk_biz_id"], []).append(strategy["id"])
                        elif data_source_label == DataSourceLabel.BK_FTA:
                            fta_alert_strategy_ids.setdefault(f"alert|{query_config['alert_name']}", {}).setdefault(
                                strategy["bk_biz_id"], []
                            ).append(strategy["id"])

            except Exception as e:
                logger.exception("refresh strategy error when refresh_fta_alert_strategy_ids: %s", e)

        # 批量保存 Key
        if fta_alert_strategy_ids:
            cls.cache.hmset(
                cls.FTA_ALERT_CACHE_KEY, {key: json.dumps(value) for key, value in fta_alert_strategy_ids.items()}
            )

        # 差量删除多余的 Key
        old_keys = cls.cache.hkeys(cls.FTA_ALERT_CACHE_KEY)
        deleted_keys = set(old_keys) - set(fta_alert_strategy_ids.keys())
        if deleted_keys:
            cls.cache.hdel(cls.FTA_ALERT_CACHE_KEY, *deleted_keys)
        cls.cache.expire(cls.FTA_ALERT_CACHE_KEY, cls.CACHE_TIMEOUT)

    @classmethod
    def add_source_identity(cls, strategies: list[dict]):
        """
        从现有空间元数据批量冻结策略的租户和空间身份。

        身份不完整时保留策略其他配置，由下游按 SOURCE_INCOMPLETE 局部终结；
        这里不猜测默认租户或空间。
        """
        if not strategies:
            return

        for strategy in strategies:
            strategy.pop("bk_tenant_id", None)
            strategy.pop("space_uid", None)

        try:
            spaces = SpaceApi.list_spaces_dict()
        except Exception:
            logger.exception("refresh strategy source identity failed, reason=SPACE_LIST_FAILED")
            return
        if not isinstance(spaces, list):
            logger.error("refresh strategy source identity failed, reason=SPACE_LIST_INVALID")
            return

        identity_by_biz_id: dict[int, tuple[str, str]] = {}
        invalid_biz_ids: set[int] = set()
        for space in spaces:
            try:
                bk_biz_id = int(space["bk_biz_id"])
            except (KeyError, TypeError, ValueError):
                continue

            bk_tenant_id = space.get("bk_tenant_id")
            space_uid = space.get("space_uid")
            if not isinstance(bk_tenant_id, str) or not bk_tenant_id or not isinstance(space_uid, str) or not space_uid:
                invalid_biz_ids.add(bk_biz_id)
                identity_by_biz_id.pop(bk_biz_id, None)
                continue

            identity = (bk_tenant_id, space_uid)
            current_identity = identity_by_biz_id.get(bk_biz_id)
            if current_identity is not None and current_identity != identity:
                invalid_biz_ids.add(bk_biz_id)
                identity_by_biz_id.pop(bk_biz_id, None)
            elif bk_biz_id not in invalid_biz_ids:
                identity_by_biz_id[bk_biz_id] = identity

        reason_counts: dict[str, int] = defaultdict(int)
        for strategy in strategies:
            try:
                bk_biz_id = int(strategy["bk_biz_id"])
            except (KeyError, TypeError, ValueError):
                reason_counts["BUSINESS_ID_INVALID"] += 1
                continue

            if bk_biz_id in invalid_biz_ids:
                reason_counts["SPACE_IDENTITY_INVALID"] += 1
                continue

            identity = identity_by_biz_id.get(bk_biz_id)
            if identity is None:
                reason_counts["SPACE_NOT_FOUND"] += 1
                continue

            strategy["bk_tenant_id"], strategy["space_uid"] = identity

        for reason, affected in reason_counts.items():
            logger.warning(
                "refresh strategy source identity incomplete, reason=%s, affected=%s",
                reason,
                affected,
            )

    @classmethod
    def refresh_strategy(cls, strategies: list[dict], old_groups=None):
        """
        刷新策略缓存
        该方法用于更新策略的缓存，确保策略及其相关分组信息是最新的

        “策略详情信息”循环缓存，每个策略占用缓存中的一个key, 数据结构是string
        “策略分组信息”一次性缓存，含所有分组的信息占用缓存中的一个key, 数据结构是hash
        策略分组信息的结构为:
        {
        '623446abe6e6a4b6a9af6531bd45faeb': {1: [1], 'bk_biz_id': 2, 'interval_list': [60], 'default_factory': []},
        '623446abe6e6a4b6a9af6531bd45faec': {2: [2], 'bk_biz_id': 2, 'interval_list': [120], 'default_factory': []},
        }

        :param strategies: 新的策略列表，每个策略包含其详细信息
        :param old_groups: 旧的策略分组信息，如果为None，则进行全量更新。否则进行增量更新，删除不在新策略中的旧分组
        """
        cls.add_source_identity(strategies)
        with cls.cache.pipeline(transaction=True) as pipeline:
            # Do not overwrite an isolation committed after this refresh read the group snapshot.
            pipeline.watch(cls.STRATEGY_GROUP_CACHE_KEY)
            existing_groups = {
                k.decode() if isinstance(k, bytes) else k: json.loads(value)
                for k, value in pipeline.hgetall(cls.STRATEGY_GROUP_CACHE_KEY).items()
            }
            published_isolated_ids = {
                int(group.split(":", 2)[1]) for group in existing_groups if group.startswith(GROUP_PREFIX)
            }
            published_legacy_ids = {
                int(member)
                for group, members in existing_groups.items()
                if not group.startswith(GROUP_PREFIX)
                for member in members
                if member.isdigit()
            }
            pending = defaultdict(list)
            for strategy in strategies:
                for item in strategy["items"]:
                    group = item.get("query_md5", "")
                    base_group = group.split(":", 2)[2] if group.startswith(GROUP_PREFIX) else group
                    isolated_group = f"{GROUP_PREFIX}{strategy['id']}:{base_group}"
                    if isolated_group in existing_groups or strategy["id"] in published_isolated_ids:
                        # A query edit changes identity, not the already-published queue format.
                        # Publish its new private group atomically; never fall back to a shared legacy queue.
                        item["query_md5"] = isolated_group
                    elif (
                        group.startswith(GROUP_PREFIX) or access_group_key(base_group, strategy["id"]) != base_group
                    ) and (base_group in existing_groups or strategy["id"] in published_legacy_ids):
                        # Publish ordinary updates first. A deferred handoff must leave the legacy path usable.
                        item["query_md5"] = base_group
                        if len(strategy["items"]) == 1:
                            pending[base_group].append((strategy, isolated_group))

            # 初始化策略分组缓存结构
            strategy_groups = defaultdict(lambda: defaultdict(list))

            pipeline.multi()
            for strategy in strategies:
                pipeline.set(
                    cls.CACHE_KEY_TEMPLATE.format(strategy_id=strategy["id"]), json.dumps(strategy), cls.CACHE_TIMEOUT
                )
                # 默认周期 50s
                for item in strategy["items"]:
                    if item.get("query_md5"):
                        strategy_groups[item["query_md5"]][strategy["id"]].append(item["id"])
                        # 补充业务信息
                        strategy_groups[item["query_md5"]]["bk_biz_id"] = strategy["bk_biz_id"]
                        # interval
                        # 补充周期缓存
                        for config in item.get("query_configs", []):
                            interval = config.get("agg_interval")
                            if not interval:
                                continue
                            try:
                                interval = int(interval)
                                assert interval > 0, (
                                    f"strategy({strategy['id']}) item({item['id']}) interval config is invalid: {config}"
                                )
                                strategy_groups[item["query_md5"]].setdefault("interval_list", []).append(interval)
                                # 新增设置数据源类型
                                if (
                                    config.get("data_source_label")
                                    and "strategy_source" not in strategy_groups[item["query_md5"]]
                                ):
                                    strategy_groups[item["query_md5"]]["strategy_source"] = [
                                        (config.get("data_source_label"), config.get("data_type_label"))
                                    ]
                            except (TypeError, ValueError, AssertionError):
                                continue

            # 判断是否是全量更新
            refresh_all = old_groups is None
            if refresh_all:
                # 全量更新，获取旧的分组信息
                old_groups = existing_groups

            # 删除不在新策略中的旧分组
            for query_md5 in old_groups:
                if query_md5 not in strategy_groups:
                    if not refresh_all:
                        logger.info(f"[smart_strategy_cache]: refresh_strategy delete old group: {query_md5}")
                    pipeline.hdel(cls.STRATEGY_GROUP_CACHE_KEY, query_md5)
            # 更新新的分组信息到缓存中
            for query_md5 in strategy_groups:
                previous = existing_groups.get(query_md5, {})
                route = duplicate_route_id(previous) if query_md5 in pending else previous.get(DUPLICATE_ROUTE_FIELD)
                if route is not None:
                    strategy_groups[query_md5][DUPLICATE_ROUTE_FIELD] = route
                pipeline.hset(cls.STRATEGY_GROUP_CACHE_KEY, query_md5, json.dumps(strategy_groups[query_md5]))
            # 设置缓存过期时间
            pipeline.expire(cls.STRATEGY_GROUP_CACHE_KEY, cls.CACHE_TIMEOUT)

            pipeline.execute()
        cls._isolate_access_groups(pending)

    @classmethod
    def _isolate_access_groups(cls, pending):
        from alarm_backends.core.cache import key
        from alarm_backends.core.lock.service_lock import service_lock
        from alarm_backends.service.access.data.batch_state import require_drained

        for source_group, candidates in pending.items():
            try:
                with ExitStack() as locks, cls.cache.pipeline(transaction=True) as pipeline:
                    pipeline.watch(
                        cls.STRATEGY_GROUP_CACHE_KEY,
                        *(cls.CACHE_KEY_TEMPLATE.format(strategy_id=s["id"]) for s, _ in candidates),
                    )
                    source_lock = locks.enter_context(
                        service_lock(key.SERVICE_LOCK_ACCESS, strategy_group_key=source_group)
                    )
                    require_drained(source_group)
                    members = cls.get_strategy_group_detail(source_group)
                    source_id = duplicate_route_id(members)
                    if source_id is None:
                        continue
                    source_members = {str(k): v for k, v in members.items()}
                    source_members[DUPLICATE_ROUTE_FIELD] = source_id
                    migrated = []
                    detect_locks = []
                    for strategy, target_group in candidates:
                        current = pipeline.get(cls.CACHE_KEY_TEMPLATE.format(strategy_id=strategy["id"]))
                        if not current or json.loads(current) != json.loads(json.dumps(strategy)):
                            raise ValueError("Strategy changed after refresh; retry isolation from its published group")
                        detect_locks.append(
                            locks.enter_context(service_lock(key.SERVICE_LOCK_DETECT, strategy_id=strategy["id"]))
                        )
                        for held in [source_lock, *detect_locks]:
                            require_access_lock(held)
                        queue_key = key.DATA_LIST_KEY.get_key(
                            strategy_id=strategy["id"], item_id=strategy["items"][0]["id"]
                        )
                        if key.DATA_LIST_KEY.client.llen(queue_key):
                            raise ValueError("Legacy detection queue is not drained; defer collection handoff")
                        migrated.append((strategy, target_group))
                    # Check all queues before copying any dedupe state. Keep detectors excluded until publication.
                    for strategy, target_group in migrated:
                        item = strategy["items"][0]
                        interval = min(int(q.get("agg_interval") or 60) for q in item.get("query_configs") or [{}])
                        lookback = item.get("access_lookback_periods")
                        lookback = settings.NUM_OF_COUNT_FREQ_ACCESS if lookback is None else int(lookback)
                        if not inherit_access_state(
                            source_group,
                            target_group,
                            source_id,
                            strategy["id"],
                            interval,
                            lookback,
                            source_lock=source_lock,
                            replace_unpublished=True,
                            additional_locks=detect_locks,
                        ):
                            raise ValueError("Source progress unavailable; keep the original collection group")
                    pipeline.multi()
                    for strategy, target_group in migrated:
                        updated = copy.deepcopy(strategy)
                        updated["items"][0]["query_md5"] = target_group
                        target_members = {
                            k: v for k, v in source_members.items() if not k.isdigit() and k != DUPLICATE_ROUTE_FIELD
                        }
                        target_members[str(strategy["id"])] = [updated["items"][0]["id"]]
                        source_members.pop(str(strategy["id"]), None)
                        pipeline.set(
                            cls.CACHE_KEY_TEMPLATE.format(strategy_id=strategy["id"]),
                            json.dumps(updated),
                            cls.CACHE_TIMEOUT,
                        )
                        pipeline.hset(cls.STRATEGY_GROUP_CACHE_KEY, target_group, json.dumps(target_members))
                    if any(k.isdigit() for k in source_members):
                        pipeline.hset(cls.STRATEGY_GROUP_CACHE_KEY, source_group, json.dumps(source_members))
                    else:
                        pipeline.hdel(cls.STRATEGY_GROUP_CACHE_KEY, source_group)
                    pipeline.expire(cls.STRATEGY_GROUP_CACHE_KEY, cls.CACHE_TIMEOUT)
                    for lock in [source_lock, *detect_locks]:
                        require_access_lock(lock)
                    pipeline.execute()
                    for strategy, target_group in migrated:
                        strategy["items"][0]["query_md5"] = target_group
            except Exception:
                # Other groups and ordinary configuration updates must not depend on this cutover.
                logger.exception("Deferred collection isolation for source group(%s)", source_group)

    @classmethod
    def add_enabled_cluster_condition(cls, strategy_configs: list[dict]):
        """
        针对k8s策略添加启用集群范围生效条件
        """

        def add_condition(bcs_cluster_ids, strategy):
            """
            添加已启用bcs_cluster的过滤条件
            """
            # 启用集群id列表为空则不添加过滤条件
            if not bcs_cluster_ids:
                return

            for item in strategy["items"]:
                for query_config in item["query_configs"]:
                    if query_config.get("result_table_id", "not k8s"):
                        # 内置k8s采集的指标(result_table_id值为空字符串)
                        # 非内置的话，不需要限制 bcs_cluster_id 数据范围
                        return

                    query_config["agg_condition"] = query_config.get("agg_condition", [])
                    query_config["agg_condition"].append(
                        {"key": "bcs_cluster_id", "value": bcs_cluster_ids, "method": "eq", "condition": "and"}
                    )

        enabled_cluster_map = defaultdict(list)
        for strategy_config in strategy_configs:
            if is_k8s_target(strategy_config["scenario"]):
                bk_biz_id = strategy_config["bk_biz_id"]
                if bk_biz_id not in enabled_cluster_map:
                    try:
                        enabled_cluster_map[bk_biz_id] = api.kubernetes.fetch_bcs_cluster_alert_enabled_id_list(
                            {"bk_biz_id": bk_biz_id}
                        )
                    except Exception as e:
                        logger.exception("refresh strategy error when add_enabled_cluster_condition: %s", e)
                add_condition(enabled_cluster_map[bk_biz_id], strategy_config)

    @classmethod
    def add_target_shield_condition(cls, strategy_configs: list[dict]):
        """
        添加监控目标抑制条件
        1. 主机目标抑制拓扑目标
           如主机A属于模块B，同时配置两个查询条件相同的策略，模块B的策略不会产生主机A的告警
        2. 低层级拓扑目标抑制高层级拓扑目标
           如果模块A属于集群B，同时配置两个查询条件相同的策略，集群B不会产生模块A的告警
        """

        def get_query_sort_key(x):
            """
            获取查询配置排序字段
            """
            item = x["items"][0]
            if item["query_md5"]:
                query_key = item["query_md5"]
                # Access isolation must not change cross-strategy target suppression.
                if query_key.startswith(GROUP_PREFIX):
                    query_key = query_key.split(":", 2)[2]
                return f"query_md5:{query_key}"

            query_config = item["query_configs"][0]
            return f"system_event:{query_config['metric_id']}:{cls.get_query_md5(x['bk_biz_id'], item)}"

        # 过滤掉无目标，无查询分组的策略
        def is_valid_strategy_config(strategy_config):
            """
            判断是否是需要添加抑制条件的策略
            """
            item = strategy_config["items"][0]
            target = item["target"]
            query_config = item["query_configs"][0]

            is_system_event = (
                query_config["data_type_label"] == DataTypeLabel.EVENT
                and query_config["data_source_label"] == DataSourceLabel.BK_MONITOR_COLLECTOR
            )

            return (
                (item["query_md5"] or is_system_event) and target and target[0] and not strategy_config.get("priority")
            )

        strategy_configs = [
            strategy_config for strategy_config in strategy_configs if is_valid_strategy_config(strategy_config)
        ]

        cmdb_levels = [cmdb_level["bk_obj_id"] for cmdb_level in api.cmdb.get_mainline_object_topo()]

        # 按业务、查询配置md5分组添加抑制条件
        strategy_configs.sort(key=itemgetter("bk_biz_id"))
        for bk_biz_id, strategies_biz in groupby(strategy_configs, key=itemgetter("bk_biz_id")):
            try:
                strategies_biz = list(strategies_biz)
                strategies_biz.sort(key=get_query_sort_key)
                for query_md5, strategies_query in groupby(strategies_biz, get_query_sort_key):
                    strategies_query = list(strategies_query)

                    # 只有一条则不存抑制的可能
                    if len(strategies_query) <= 1:
                        continue

                    # 根据同组内的其他策略配置，在target中添加抑制条件
                    processor = TargetShieldProcessor(strategies_query, cmdb_levels)
                    for strategy in strategies_query:
                        processor.insert_target(strategy)
            except Exception as e:
                logger.exception("refresh strategy error when add_target_shield_condition: %s", e)

    @classmethod
    def refresh(cls):
        """
        全量更新策略缓存
        """
        start_time = time.time()
        exc = None

        # 获取策略列表并缓存
        try:
            strategies_map = cls.get_strategies_map()
        except Exception as e:
            logger.exception("refresh strategy error when get_strategies_map: %s", e)
            duration = time.time() - start_time
            metrics.ALARM_CACHE_TASK_TIME.labels("0", "strategy", str(e)).observe(duration)
            metrics.report_all()
            return

        # 获取策略历史数据
        process_time = time.time()
        histories = StrategyHistoryModel.objects.filter(create_time__gt=datetime.fromtimestamp(start_time))
        if not histories.exists():
            logger.info(
                f"[refresh_strategy_cache]: no changed strategy found in the past {time.time() - start_time} seconds"
            )
        else:
            target_biz_set, to_be_deleted_strategy_ids = cls.handle_history_strategies(histories, with_group_key=False)
            # 如果有策略待删除，则记录日志
            if to_be_deleted_strategy_ids:
                logger.info(f"[refresh_strategy_cache]: to_be_deleted_strategy_ids: {to_be_deleted_strategy_ids}")

                # 删除待删除的策略
                for strategy_id, _ in to_be_deleted_strategy_ids:
                    strategies_map.pop(strategy_id, None)
            try:
                changed_strategies_map = cls.get_strategies_map(target_biz_set) if target_biz_set else {}
                strategies_map.update(changed_strategies_map)
            except Exception as e:
                logger.exception(f"[refresh_strategy_cache]: get data of changed_strategies_map failed: {e}")
                exc = e

        processors: list[Callable[[list[dict]], None]] = [
            cls.add_target_shield_condition,
            cls.add_enabled_cluster_condition,
            cls.refresh_strategy_ids,  # 刷新缓存策略ID
            cls.refresh_bk_biz_ids,  # 刷新缓存业务ID
            cls.refresh_strategy,  # 刷新缓存策略详细信息和策略分组信息
            cls.refresh_real_time_strategy_ids,  # 刷新实时数据的相关策略
            cls.refresh_gse_alarm_strategy_ids,  # 刷新gse事件策略ID列表缓存
            cls.refresh_fta_alert_strategy_ids,  # 刷新自愈策略列表缓存
            cls.refresh_nodata_strategy_ids,  # 刷新无数据策略ID列表缓存
            cls.refresh_aiops_sdk_strategy_ids,  # 刷新AIOPS SDK策略ID列表缓存
        ]

        # 获取策略列表, 执行缓存策略刷新操作
        strategies = list(strategies_map.values())
        for processor in processors:
            try:
                start = time.time()
                processor(strategies)
                logger.info(f"refresh strategy {processor.__name__} cost: {time.time() - start}")
            except Exception as e:
                logger.exception(f"refresh strategy error when {processor.__name__}")
                exc = e

        # 策略处理期间删除的策略，直接清理
        histories = StrategyHistoryModel.objects.filter(create_time__gt=datetime.fromtimestamp(process_time))
        if histories.exists():
            target_biz_set, to_be_deleted_strategy_ids = cls.handle_history_strategies(histories, with_group_key=False)
            for strategy_id, _ in to_be_deleted_strategy_ids:
                cls.cache.delete(cls.CACHE_KEY_TEMPLATE.format(strategy_id=strategy_id))

        duration = time.time() - start_time
        metrics.ALARM_CACHE_TASK_TIME.labels("0", "strategy", str(exc)).observe(duration)
        metrics.report_all()

    @classmethod
    def handle_history_strategies(cls, histories: list[StrategyHistoryModel], with_group_key=True) -> tuple[set, set]:
        """
        处理策略历史，确定受影响的业务和待删除的策略。

        :param histories: List[StrategyHistoryModel]，策略历史记录列表。
        :param with_group_key: bool，是否要求获取group key(在smart_refresh中，需要获取group key)
        :returns: Tuple[Set, Set]，包含受影响的业务ID集合和待删除的策略ID集合的元组。
        """
        target_biz_set = set()
        # 初始化待删除的策略ID集合
        to_be_deleted_strategy_ids: set[tuple] = set()
        # 遍历变更策略以确定受影响的业务和待删除的策略
        for history in histories:
            # 变更的策略，需要判定is_enabled变化
            if history.operate != "delete":
                # 本次增量更新的业务列表
                target_biz_set.add(history.content["bk_biz_id"])
                # 判断策略是否启用
                is_enabled = history.content["is_enabled"]
                if is_enabled:
                    continue
            # 删除的策略，需要记录对应的策略id和对应的group key
            strategy_id = history.strategy_id
            query_md5 = ""
            # 从缓存中获取策略详情
            strategy = cls.get_strategy_by_id(strategy_id)
            if not strategy:
                # 详情可能已被前一轮删除，其他索引仍需要重试清理。
                to_be_deleted_strategy_ids.add((strategy_id, ""))
                continue
            target_biz_set.add(strategy["bk_biz_id"])
            if not with_group_key:
                to_be_deleted_strategy_ids.add((strategy_id, ""))
                continue
            # 根据策略内容生成对应的查询MD5
            for item in strategy["items"]:
                query_config = item["query_configs"][0]
                data_source_label = query_config["data_source_label"]
                data_type_label = query_config["data_type_label"]
                is_series = data_type_label in [DataTypeLabel.TIME_SERIES, DataTypeLabel.LOG]
                is_custom_event = data_source_label == DataSourceLabel.CUSTOM and data_type_label == DataTypeLabel.EVENT
                is_fta_event = data_source_label == DataSourceLabel.BK_FTA and data_type_label == DataTypeLabel.EVENT
                if any([is_series, is_custom_event, is_fta_event]):
                    query_md5 = item.get("query_md5") or access_group_key(
                        cls.get_query_md5(strategy["bk_biz_id"], item), strategy["id"]
                    )
            # 添加待删除的策略ID和查询MD5到集合中
            to_be_deleted_strategy_ids.add((strategy_id, query_md5))

        if to_be_deleted_strategy_ids:
            # 失败重试可能同时覆盖停用和重新启用历史，以当前数据库状态为准。
            enabled_strategy_ids = set(
                StrategyModel.objects.filter(
                    id__in={strategy_id for strategy_id, _ in to_be_deleted_strategy_ids}, is_enabled=True
                ).values_list("id", flat=True)
            )
            to_be_deleted_strategy_ids = {
                record for record in to_be_deleted_strategy_ids if record[0] not in enabled_strategy_ids
            }

        return target_biz_set, to_be_deleted_strategy_ids

    @classmethod
    def pin_initial_refresh_window(cls, start_time):
        return cls.cache.set(cls.LAST_UPDATED_CACHE_KEY, int(start_time) - 300, cls.CACHE_TIMEOUT, nx=True)

    @classmethod
    def smart_refresh(cls):
        """
        增量更新，默认300s内变更的业务将被更新。 更新后将设置最后更新时间。
        """
        start_time = time.time()
        exc = None
        # 拿最近更新成功时间
        last_updated = cls.cache.get(cls.LAST_UPDATED_CACHE_KEY)
        if not last_updated:
            # 首次执行也固定查询起点，失败重试不能随时间滑出默认窗口。
            last_updated = int(start_time) - 300
            if not cls.pin_initial_refresh_window(start_time):
                last_updated = cls.cache.get(cls.LAST_UPDATED_CACHE_KEY) or last_updated
        timeshift = start_time - int(last_updated)
        # 获取策略列表并缓存
        histories = StrategyHistoryModel.objects.filter(create_time__gt=datetime.fromtimestamp(int(last_updated)))
        # 若无变更策略，则记录日志并返回
        if not histories.exists():
            logger.info(f"[smart_strategy_cache]: no active strategy found in the past {timeshift} seconds, do nothing")
            # 记录执行时间并更新监控指标
            duration = time.time() - start_time
            metrics.ALARM_CACHE_TASK_TIME.labels("0", "smart_strategy", str(exc)).observe(duration)
            metrics.report_all()
            return
        logger.info(f"[smart_strategy_cache]: active strategy found in the past {timeshift} seconds")

        # 处理变更的策略
        target_biz_set, to_be_deleted_strategy_ids = cls.handle_history_strategies(histories)

        # 如果有策略待删除，则记录日志
        if to_be_deleted_strategy_ids:
            logger.info(f"[smart_strategy_cache]: to_be_deleted_strategy_ids: {to_be_deleted_strategy_ids}")

        deleted_strategy_ids = {strategy_id for strategy_id, _ in to_be_deleted_strategy_ids}
        # 从分组本身恢复旧成员，避免失败轮已覆盖详情后无法清理旧查询分组。
        old_groups = {}
        for query_md5, data in cls.get_all_groups().items():
            group = json.loads(data)
            group_strategy_ids = {int(key) for key in group if key.isdigit()}
            old_groups[query_md5] = group_strategy_ids
            if group_strategy_ids & deleted_strategy_ids:
                target_biz_set.add(group["bk_biz_id"])

        # 尝试获取目标业务的策略
        try:
            strategies = cls.get_strategies(target_biz_set) if target_biz_set else []
        except Exception as e:
            # 未获得完整业务配置时不能继续删除分组或推进游标。
            logger.exception(f"[smart_strategy_cache]: get target strategies error: {e}")
            metrics.ALARM_CACHE_TASK_TIME.labels("0", "smart_strategy", str(e)).observe(time.time() - start_time)
            metrics.report_all()
            return
        # 记录待处理的策略数量
        logger.info(f"[smart_strategy_cache]: {len(strategies)} strategy to be processed")
        refreshed_strategy_ids = {strategy["id"] for strategy in strategies}
        to_be_deleted_strategy_ids = {
            record for record in to_be_deleted_strategy_ids if record[0] not in refreshed_strategy_ids
        }
        deleted_strategy_ids -= refreshed_strategy_ids
        processed_strategy_ids = refreshed_strategy_ids | deleted_strategy_ids
        old_group_keys = [
            query_md5
            for query_md5, group_strategy_ids in old_groups.items()
            if group_strategy_ids and group_strategy_ids <= processed_strategy_ids
        ]

        # 定义更新策略的函数列表
        def refresh_strategy_ids(_strategies):
            return cls.refresh_strategy_ids(_strategies, [ids[0] for ids in to_be_deleted_strategy_ids])

        def refresh_bk_biz_ids(_strategies):
            return cls.refresh_bk_biz_ids(_strategies, partial=target_biz_set)

        def refresh_strategy(_strategies):
            return cls.refresh_strategy(_strategies, old_groups=old_group_keys)

        def refresh_aiops_sdk_strategy_ids(_strategies):
            aiops_sdk_ids, none_aiops_sdk_ids = set(), set()
            for strategy in strategies:
                for item in strategy["items"]:
                    intelligent_detect = item["query_configs"][0].get("intelligent_detect") or {}
                    if intelligent_detect.get("use_sdk"):
                        aiops_sdk_ids.add(strategy["id"])
                        break
                else:
                    none_aiops_sdk_ids.add(strategy["id"])
            old_aiops_sdk_ids = set(cls.get_aiops_sdk_strategy_ids())
            old_aiops_sdk_ids.update(aiops_sdk_ids)
            old_aiops_sdk_ids -= none_aiops_sdk_ids
            old_aiops_sdk_ids -= {ids[0] for ids in to_be_deleted_strategy_ids}

            cls.cache.set(cls.AIOPS_SDK_CACHE_KEY, json.dumps(list(old_aiops_sdk_ids)), cls.CACHE_TIMEOUT)

        def refresh_nodata_strategy_ids(_strategies):
            #
            nodata_strategy_ids, without_nodata_strategy_ids = set(), set()
            for s in strategies:
                for i in s["items"]:
                    no_data_config = i.get("no_data_config")
                    if no_data_config and no_data_config.get("is_enabled"):
                        nodata_strategy_ids.add(s["id"])
                        break
                else:
                    without_nodata_strategy_ids.add(s["id"])

            # 增量更新
            old_nodata_strategy_ids = set(cls.get_nodata_strategy_ids())
            old_nodata_strategy_ids.update(nodata_strategy_ids)
            old_nodata_strategy_ids -= without_nodata_strategy_ids
            old_nodata_strategy_ids -= {ids[0] for ids in to_be_deleted_strategy_ids}

            # 更新无数据策略的缓存
            cls.cache.set(cls.NO_DATA_CACHE_KEY, json.dumps(list(old_nodata_strategy_ids)), cls.CACHE_TIMEOUT)

        # 定义处理函数列表
        processors: list[Callable[[list[dict]], None]] = [
            cls.add_target_shield_condition,
            cls.add_enabled_cluster_condition,
            refresh_strategy_ids,
            refresh_bk_biz_ids,
            refresh_nodata_strategy_ids,
            refresh_aiops_sdk_strategy_ids,
            refresh_strategy,
        ]

        for processor in processors:
            try:
                processor(strategies)
            except Exception as e:
                # 若执行过程中出现异常，则记录日志
                logger.exception(f"[smart_strategy_cache]: refresh strategy error when {processor.__name__}")
                exc = e
        # 记录执行时间，失败时保留游标供下一轮重试。
        duration = time.time() - start_time
        logger.info(f"[smart_strategy_cache]: cache strategy done, cost: {duration}")
        # 更新监控指标
        metrics.ALARM_CACHE_TASK_TIME.labels("0", "strategy", str(exc)).observe(duration)
        metrics.report_all()
        if exc is not None:
            return

        # 推送aiops策略变更至 sdk 依赖的 历史数据维护服务
        change_records = histories.values("operate", "strategy_id", "content", "create_time")
        for change_record in change_records:
            changed_time = change_record["create_time"].timestamp()
            if change_record["operate"] == "delete":
                sync_aiops_strategy_signal("deleted", change_record["strategy_id"], changed_time)
            else:
                # check strategy use aiops
                intelligent_detect = change_record["content"]["items"][0]["query_configs"][0].get(
                    "intelligent_detect", {}
                )
                if intelligent_detect and intelligent_detect.get("use_sdk", False):
                    sync_aiops_strategy_signal("modify", change_record["strategy_id"], changed_time)

        cls.cache.set(cls.LAST_UPDATED_CACHE_KEY, int(start_time), cls.CACHE_TIMEOUT)


class TargetShieldProcessor:
    """
    策略目标抑制处理器
    """

    def __init__(self, strategies: list, cmdb_levels: list[str]):
        self.strategies = strategies
        self.static_nodes = self.get_static_nodes()
        self.dynamic_nodes = self.get_dynamic_nodes()
        self.cmdb_levels = cmdb_levels

    def get_static_nodes(self) -> list[dict]:
        """
        静态节点所属模块列表
        """
        nodes = set()
        for strategy in self.strategies:
            target = strategy["items"][0]["target"][0][0]

            if target["field"] not in [TargetFieldType.host_target_ip, TargetFieldType.host_ip]:
                continue

            for host in target["value"]:
                ip = host.get("bk_target_ip") or host.get("ip", "")
                bk_cloud_id = host.get("bk_target_cloud_id") or host.get("bk_cloud_id", 0)
                bk_host_id = host.get("bk_host_id")
                nodes.add((ip, bk_cloud_id, bk_host_id))

        records = []
        for node in nodes:
            record = {}
            if node[0]:
                record.update({"bk_target_ip": node[0], "bk_target_cloud_id": node[1]})
            if node[2]:
                record["bk_host_id"] = node[2]
            if record:
                records.append(record)
        return records

    def get_dynamic_nodes(self) -> set[tuple]:
        """
        动态节点列表
        """
        nodes = set()
        for strategy in self.strategies:
            target = strategy["items"][0]["target"][0][0]

            if target["field"] not in ["host_topo_node", "service_topo_node"]:
                continue

            for node in target["value"]:
                nodes.add((node["bk_obj_id"], node["bk_inst_id"]))
        return nodes

    def insert_target(self, strategy):
        """
        根据其他策略添加屏蔽条件
        """
        target = strategy["items"][0]["target"][0][0]

        # 静态目标直接跳过
        if target["field"] in [TargetFieldType.host_ip, TargetFieldType.host_target_ip]:
            return

        # 将监控目标按节点类型进行条件分组，比分组节点类型层级低的抑制条件会被加入
        # 如同时存在set和module两种节点，则分为两组条件，set分组条件内会加入module类型的抑制条件
        new_conditions: list[list[dict]] = []
        if self.dynamic_nodes and target["field"] != TargetFieldType.dynamic_group:
            # 将监控目标节点及抑制节点分别按节点类型分组
            eq_targets: dict[str, set] = defaultdict(set)
            neq_targets: dict[str, set] = defaultdict(set)
            for node in target["value"]:
                eq_targets[node["bk_obj_id"]].add(node["bk_inst_id"])
            for dynamic_node in self.dynamic_nodes:
                neq_targets[dynamic_node[0]].add(dynamic_node[1])

            if not eq_targets:
                # 如果监控目标添加则将抑制节点全部加入
                new_conditions.append(
                    [
                        {
                            "field": target["field"],
                            "method": "neq",
                            "value": [
                                {"bk_obj_id": bk_obj_id, "bk_inst_id": bk_inst_id}
                                for bk_obj_id, bk_inst_ids in neq_targets.items()
                                for bk_inst_id in bk_inst_ids
                            ],
                        }
                    ]
                )
            else:
                for bk_obj_id, bk_inst_ids in eq_targets.items():
                    new_condition = [
                        {
                            "field": target["field"],
                            "method": "eq",
                            "value": [{"bk_obj_id": bk_obj_id, "bk_inst_id": bk_inst_id} for bk_inst_id in bk_inst_ids],
                        }
                    ]

                    # 获取比该分组层级低的拓扑节点作为条件
                    neq_nodes = []
                    matched = False
                    for cmdb_level in self.cmdb_levels:
                        if cmdb_level == bk_obj_id:
                            matched = True
                            continue

                        if not matched or cmdb_level not in neq_targets:
                            continue

                        neq_nodes.extend(
                            [
                                {"bk_obj_id": cmdb_level, "bk_inst_id": bk_inst_id}
                                for bk_inst_id in neq_targets[cmdb_level]
                            ]
                        )

                    if neq_nodes:
                        new_condition.append({"field": target["field"], "method": "neq", "value": neq_nodes})

                    new_conditions.append(new_condition)

        # 动态分组处理
        if target["field"] == TargetFieldType.dynamic_group:
            new_conditions.append([target])

        # 静态节点直接抑制
        if not new_conditions:
            new_conditions = [[]]

        if self.static_nodes:
            for condition in new_conditions:
                condition.append({"field": "bk_target_ip", "method": "neq", "value": self.static_nodes})

        strategy["items"][0]["target"] = new_conditions


def smart_refresh():
    # 先刷新近期变更套餐，再发布增量策略，避免新策略先读到尚未更新的套餐缓存。
    start_time = time.time()
    if not ActionConfigCacheManager.refresh(minutes=5):
        # 即使首次遇到全量占锁，也保留本轮策略历史下界；已有游标和 TTL 不变。
        StrategyCacheManager.pin_initial_refresh_window(start_time)
        return
    StrategyCacheManager.smart_refresh()


def main():
    StrategyCacheManager.refresh()


def sync_aiops_strategy_signal(signal, strategy_id, update_time):
    """
    推送策略变更信号至rabbitmq
    {
        "sync_type": "modify", # "delete"
        "sync_time": 1700000000,
        "strategy_id": 1,
        "strategy_info": {}
    }
    signal: modify, delete

    delete: 已删除的策略（不论是否是aiops策略）, 修改后的策略不包含aiops算法
    modify: 新增的，修改后的 策略包含了aiops算法
    """
    from alarm_backends.service.preparation.tasks import refresh_aiops_sdk_depend_data

    logger.info(f"sync_aiops_strategy_signal: {strategy_id}, {signal}, {update_time}")
    if signal == "modify":
        refresh_aiops_sdk_depend_data.delay(strategy_id, update_time)

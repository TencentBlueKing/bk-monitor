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
import math
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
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
from redis.exceptions import NoPermissionError, OutOfMemoryError, ResponseError

from alarm_backends.constants import CONST_ONE_DAY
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
from bkmonitor.strategy.double_check import parse_strategy_ids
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


class StrategyPublicationConflict(Exception):
    """本轮开始以后，别的刷新已经发布了策略ID列表，或者本轮要标记的策略又被启用了：本轮的结果基于旧状态，不写。"""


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
    # 因停用、删除离开策略ID列表的策略留下的标记（hash，field 为策略号，值见 encode_departed_mark）。
    # 读策略ID列表的执行端据此区分「策略停用或删除」和「刷新时暂时缺席」，前者不必等缺席宽限。
    # 策略ID列表与这张表不会同时含有同一个策略号：离开列表时写标记，回到列表时删标记，两者在同一事务里。
    DEPARTED_CACHE_KEY = CacheManager.CACHE_KEY_PREFIX + ".departed_strategies"
    # 标记保留期：只防这张表一直增长（执行端整读它时有上限）。过期后执行端照旧按缺席宽限处理
    DEPARTED_RETENTION_SECONDS = 7 * CONST_ONE_DAY
    DEPARTED_SCHEMA_VERSION = 1
    # 发布代号：每次写策略ID列表加一。写方在读库之前读它，写入时在同一个 Lua 脚本里核对，期间别的刷新发布过就不写
    # （比较交换，不依赖连接状态：中途换了连接也不会失效）
    PUBLICATION_GENERATION_CACHE_KEY = CacheManager.CACHE_KEY_PREFIX + ".strategy_ids_generation"
    # 最近一轮成功完成的增量刷新的开始时刻（秒），没有变更的安静轮也写，冲突或出错的轮不写。不复用 last_updated：
    # 安静轮推进它会让读方每轮整读全部策略。读方据此确认「离场标记写下之后，又有一轮增量看过数据库」：
    # 每一轮在开始之后查一次近期有标记的策略在库里是否启用，启用的（以及本轮历史里最后一笔是启用的）都列回列表、
    # 删掉标记；写这个时刻之前再查一次，此刻已启用却不在本轮发布列表里的（本轮期间才启用），本轮也不写。
    # 有没列回去的（构建失败、启用的事务还没提交等），本轮不写
    REFRESHED_AT_CACHE_KEY = CacheManager.CACHE_KEY_PREFIX + ".strategy_refreshed_at"
    # 写完成时刻之前复查的标记范围：departed_at 在本轮开始前这么多秒以内。读方对缺席策略的宽限是 600 秒，
    # 更早离场的策略读方已按宽限移除，不再靠完成时刻确认
    DEPARTED_RECHECK_SECONDS = 15 * 60
    # 全量刷新被增量抢先发布时，按最新列表重算、再核对数据库之后再试的次数
    FULL_PUBLICATION_ATTEMPTS = 3
    # KEYS: 发布代号, 策略ID列表, 离场标记；ARGV: 期望的代号（空串为不存在）, 列表 JSON, TTL, 要删的标记数 n,
    # n 个要删的策略号, 之后成对的（策略号, 标记值）
    PUBLISH_SCRIPT = """
local current = redis.call('GET', KEYS[1])
if (current or '') ~= ARGV[1] then
    return 0
end
local drops = tonumber(ARGV[4])
for index = 5, 4 + drops do
    redis.call('HDEL', KEYS[3], ARGV[index])
end
for index = 5 + drops, #ARGV - 1, 2 do
    redis.call('HSET', KEYS[3], ARGV[index], ARGV[index + 1])
end
redis.call('EXPIRE', KEYS[3], ARGV[3])
redis.call('SET', KEYS[2], ARGV[2], 'EX', ARGV[3])
redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
"""
    # KEYS: 发布脚本用到的三个键。只读，探测这个部署能不能对这组键跑脚本（不认 EVAL、按槽分片报 CROSSSLOT、无权限等）
    PROBE_SCRIPT = """
return {redis.call('GET', KEYS[1]) or '', redis.call('GET', KEYS[2]) or '', tostring(redis.call('HLEN', KEYS[3]))}
"""
    # 探测时脚本里读到的三个键和脚本外直接读到的对不上，就是这几个键不在同一个节点上（按首键路由脚本的代理）；
    # 发布期间值可能正好变了，多比几次，都对不上才判定
    PROBE_COMPARISONS = 3
    # Redis 跑不了脚本的报错（能力问题，换一轮也一样）；超时、连接错误和 BUSY、LOADING、READONLY 之类不在此列，按本轮失败处理
    SCRIPT_UNSUPPORTED_ERRORS = (
        "unknown command",
        "noperm",
        "crossslot",
        "not allowed",
        "unsupported command",
        "not supported",
    )
    # 进程内记下探测结果：None 还没探测（或上次探测遇到瞬时错误、或全量刷新要求重探），True 能跑，False 跑不了、走退路。
    # 每次全量刷新开始时清掉重探，部署修好后不必重启进程；_scripts_last_known 是上一次的判定，用来记转入、恢复
    _scripts_supported = None
    _scripts_last_known = None
    # KEYS: 增量刷新完成时刻；ARGV: 本轮开始时刻, TTL。只经 Lua 写：跑不了脚本的环境写不上，也就不会让残留的标记生效
    RECORD_REFRESHED_SCRIPT = """
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
return 1
"""
    # KEYS: 离场标记；ARGV: 成对的（策略号, 读到的标记值）。值没变才删：读完之后被别的刷新重写的标记不删
    DROP_EXPIRED_MARKS_SCRIPT = """
local dropped = 0
for index = 1, #ARGV - 1, 2 do
    if redis.call('HGET', KEYS[1], ARGV[index]) == ARGV[index + 1] then
        redis.call('HDEL', KEYS[1], ARGV[index])
        dropped = dropped + 1
    end
end
return dropped
"""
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
        # 多租户下前缀因租户而异，数据库只粗筛，由 is_disabled_bkms_space 精确判定
        spaces = Space.objects.filter(
            space_type_id=SpaceTypeEnum.BKCI.value,
            space_id__icontains=BKMS_SPACE_ID_PREFIX,
            status=SpaceStatus.DISABLED.value,
        ).values("id", "bk_tenant_id", "space_type_id", "space_id", "status")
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
                only_intelligent_detect = False
                items = strategy_config.get("items", [])
                if items:
                    single_metric_flags = [
                        algorithm["type"] == AlgorithmModel.AlgorithmChoices.IntelligentDetect
                        for item in items
                        for algorithm in item.get("algorithms") or []
                    ]
                    only_intelligent_detect = all(single_metric_flags) and len(single_metric_flags) > 0

                if only_intelligent_detect:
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
        # 同组共用首个监控项的查询，聚类路由缺失时不能复用普通日志查询。
        if item.get("group_clustering_index_set_id"):
            query_identity["group_clustering_index_set_id"] = item["group_clustering_index_set_id"]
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

            if data_source_label == DataSourceLabel.BK_LOG_SEARCH:
                index_set_id = query_config.get("index_set_id")
                if index_set_id and f"LogClustering/Group/{index_set_id}" in (strategy.get("labels") or []):
                    item["group_clustering_index_set_id"] = str(index_set_id)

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
                item["query_md5"] = cls.get_query_md5(strategy["bk_biz_id"], item)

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
    def encode_departed_mark(
        cls, state: str, record_revision: int, departed_at: int, bk_tenant_id: str, changed_at: int
    ) -> str:
        """
        离场标记的值：state 为 disabled 或 deleted；record_revision 是离开时那笔策略变更的修订号，
        之后再停用或删除会更大；departed_at 是整理这一轮写入时的时刻，向上取整到秒（执行端拿它和最后一次
        在列表里读到该策略的时刻比，不能因为截断而早于那次读取）；changed_at 是那笔停用或删除写历史时 Django 进程的时间
        （create_time，秒），执行端拿它和最后一次列出该策略那一版的 update_time（同样是保存时 Django 进程的时间）比，
        列出的版本不早于它时不认这条标记。
        """
        return json.dumps(
            {
                "bk_tenant_id": bk_tenant_id,
                "changed_at": changed_at,
                "departed_at": departed_at,
                "record_revision": record_revision,
                "state": state,
                "version": cls.DEPARTED_SCHEMA_VERSION,
            },
            sort_keys=True,
            separators=(",", ":"),
        )

    @classmethod
    def read_publication_generation(cls) -> str:
        """当前的发布代号（空串为还没发布过）。写方在读库之前读它，交给 publish_strategy_ids 核对。"""
        value = cls.cache.get(cls.PUBLICATION_GENERATION_CACHE_KEY)
        if isinstance(value, bytes):
            value = value.decode()
        return value or ""

    @classmethod
    def _eval(cls, script: str, keys: list[str], args: list) -> Any:
        """在策略缓存上执行一段 Lua 脚本。"""
        return cls.cache.eval(script, len(keys), *keys, *args)

    @classmethod
    def _scripts_unsupported_by(cls, error: Exception) -> bool:
        """这个报错是不是「Redis 跑不了这个脚本」；是就记进进程，此后走退路。"""
        if not isinstance(error, ResponseError):
            return False
        # redis-py 认得的错误码会剥掉前缀、换成专门的异常类（OOM、NOPERM 等），先按类型判，文字只作兜底
        if isinstance(error, OutOfMemoryError):
            return False
        if isinstance(error, NoPermissionError):
            cls._set_scripts_supported(False, "SCRIPT_REFUSED", str(error))
            return True
        message = str(error).lower()
        # 内存满（OOM command not allowed ...，脚本里写入时也会包在脚本错误里）和脚本运行期错误是这一次的问题，不是能力问题
        if message.startswith("oom") or "oom command not allowed" in message:
            return False
        if "error running script" in message or "user_script" in message:
            return False
        if not any(marker in message for marker in cls.SCRIPT_UNSUPPORTED_ERRORS):
            return False
        cls._set_scripts_supported(False, "SCRIPT_REFUSED", str(error))
        return True

    @classmethod
    def _set_scripts_supported(cls, supported: bool, reason: str, detail: str = ""):
        """记下判定；从能跑到跑不了（或第一次就跑不了）、从跑不了恢复，都计数、记日志。"""
        previous = cls._scripts_last_known
        cls._scripts_supported = cls._scripts_last_known = supported
        if supported is False and previous is not False:
            metrics.ALARM_CACHE_STRATEGY_SCRIPTS_SUPPORT_CHANGE_COUNT.labels(state="unsupported", reason=reason).inc()
            logger.warning(
                "[smart_strategy_cache]: strategy publication scripts unsupported, reason=%s: %s", reason, detail
            )
        elif supported is True and previous is False:
            metrics.ALARM_CACHE_STRATEGY_SCRIPTS_SUPPORT_CHANGE_COUNT.labels(state="supported", reason=reason).inc()
            logger.warning("[smart_strategy_cache]: strategy publication scripts supported again, reason=%s", reason)

    @classmethod
    def _keys_as_read_outside_scripts(cls) -> list[str]:
        """三个键在脚本外直接读到的样子，和 PROBE_SCRIPT 返回的同一形状：两个字符串（不存在为空串）和标记数。"""
        values = [cls.cache.get(cls.PUBLICATION_GENERATION_CACHE_KEY), cls.cache.get(cls.IDS_CACHE_KEY)]
        texts = [value.decode() if isinstance(value, bytes) else str(value or "") for value in values]
        return texts + [str(int(cls.cache.hlen(cls.DEPARTED_CACHE_KEY) or 0))]

    @classmethod
    def scripts_supported(cls) -> bool:
        """
        这个部署能不能对发布用到的那组键跑 Lua 脚本。进程里第一次用到时拿同一组键做一次只读探测并记下；
        超时、连接错误等瞬时错误照常抛出（本轮失败），不记，下次再探。
        """
        if cls._scripts_supported is None:
            keys = [cls.PUBLICATION_GENERATION_CACHE_KEY, cls.IDS_CACHE_KEY, cls.DEPARTED_CACHE_KEY]
            try:
                for _ in range(cls.PROBE_COMPARISONS):
                    inside = [
                        value.decode() if isinstance(value, bytes) else str(value)
                        for value in cls._eval(cls.PROBE_SCRIPT, keys, [])
                    ]
                    if inside == cls._keys_as_read_outside_scripts():
                        cls._set_scripts_supported(True, "PROBE_PASSED")
                        break
                else:
                    cls._set_scripts_supported(False, "KEYS_ON_DIFFERENT_NODES", "script and direct reads disagree")
            except ResponseError as error:
                if not cls._scripts_unsupported_by(error):
                    raise
        return bool(cls._scripts_supported)

    @classmethod
    def reprobe_scripts(cls):
        """全量刷新开始时调用：忘掉上次的判定，下一次用到时重探（部署修好后回到比较交换，部署变了也能发现）。"""
        cls._scripts_supported = None

    @classmethod
    def _note_fallback(cls, step: str):
        """走退路：每次都计数、告警，运维看得到离场标记没在写。"""
        metrics.ALARM_CACHE_STRATEGY_PUBLICATION_FALLBACK_COUNT.labels(step=step).inc()
        logger.warning(
            "[smart_strategy_cache]: departed marks disabled, reason=SCRIPTS_UNSUPPORTED, step=%s: strategy ids are "
            "published without a generation check, no departed mark or refresh time is written",
            step,
        )

    @classmethod
    def record_refresh_completed(cls, start_time: float):
        """记下一轮成功完成的增量刷新（strategy_refreshed_at = 本轮开始时刻）；不提供 EVAL 的环境不写，并删掉旧值。"""
        if cls.scripts_supported():
            try:
                cls._eval(
                    cls.RECORD_REFRESHED_SCRIPT, [cls.REFRESHED_AT_CACHE_KEY], [int(start_time), cls.CACHE_TIMEOUT]
                )
                return
            except ResponseError as error:
                if not cls._scripts_unsupported_by(error):
                    raise
        cls._note_fallback("record_refresh_completed")
        cls.cache.delete(cls.REFRESHED_AT_CACHE_KEY)

    @classmethod
    def publish_strategy_ids(
        cls, generation: str, strategy_ids: set[int], dropped_marks: list[str], new_marks: dict[str, str]
    ) -> bool:
        """
        发布代号仍是 generation 时，一次写入策略ID列表、删掉 dropped_marks、写上 new_marks，代号加一，返回 True；
        期间别的刷新发布过（代号变了）就什么都不写，返回 False。全在一个 Lua 脚本里，不依赖连接状态。
        """
        args = [generation, json.dumps(list(strategy_ids)), cls.CACHE_TIMEOUT, len(dropped_marks), *dropped_marks]
        for field, value in new_marks.items():
            args.extend((field, value))
        keys = [cls.PUBLICATION_GENERATION_CACHE_KEY, cls.IDS_CACHE_KEY, cls.DEPARTED_CACHE_KEY]
        if cls.scripts_supported():
            try:
                applied = bool(cls._eval(cls.PUBLISH_SCRIPT, keys, args))
            except ResponseError as error:
                if not cls._scripts_unsupported_by(error):
                    raise
            else:
                # 写完从脚本外读回列表：三个键都还不存在时探测比不出按首键路由的代理，这里兜住；对不上不重写（可能是
                # 并发的新发布），判为跑不了、本轮按冲突放弃，下一轮走退路
                if applied and not cls._published_list_reads_back(generation, args[1]):
                    cls._set_scripts_supported(False, "PUBLISHED_LIST_NOT_READ_BACK", "list read back differs")
                    raise StrategyPublicationConflict(
                        "the published strategy ids were not read back outside the script"
                    )
                return applied
        cls._note_fallback("publish_strategy_ids")
        # 退回改动前的写法：列表照常写、在列表里的策略照常删标记，但不写新标记（没有比较交换，标记可能基于旧状态），
        # 也删掉增量刷新完成时刻，读方对缺席的策略一律走宽限
        pipeline = cls.cache.pipeline()
        if dropped_marks:
            pipeline.hdel(cls.DEPARTED_CACHE_KEY, *dropped_marks)
        pipeline.set(cls.IDS_CACHE_KEY, json.dumps(list(strategy_ids)), cls.CACHE_TIMEOUT)
        pipeline.incr(cls.PUBLICATION_GENERATION_CACHE_KEY)
        pipeline.expire(cls.PUBLICATION_GENERATION_CACHE_KEY, cls.CACHE_TIMEOUT)
        pipeline.delete(cls.REFRESHED_AT_CACHE_KEY)
        pipeline.execute()
        return True

    @classmethod
    def _published_list_reads_back(cls, generation: str, published: str) -> bool:
        """
        脚本发布之后从脚本外读回：先读列表、再读代号。代号正好是期望值加一（没人在我们之后发布）而列表不是我们写的，
        才是写到了别的节点（按首个键路由脚本时，脚本跑在代号所在的节点，代号写对了、列表写到了那里）；代号更大说明
        之后有人发布过，列表已不是我们的，不判；代号读不出来也不判。
        """
        listed = cls.cache.get(cls.IDS_CACHE_KEY)
        current = cls.cache.get(cls.PUBLICATION_GENERATION_CACHE_KEY)
        if isinstance(listed, bytes):
            listed = listed.decode()
        try:
            if int(current) != int(generation or 0) + 1:
                return True
        except (TypeError, ValueError):
            return True
        return listed == published

    @classmethod
    def drop_expired_marks(cls, expired: dict[str, str]) -> int:
        """删掉过了保留期、或解不开的标记，只删读到之后值没变的；与列表发布无关，每轮都做，不随发布失败而停。"""
        if not expired:
            return 0
        args = []
        for field, value in expired.items():
            args.extend((field, value))
        if cls.scripts_supported():
            try:
                return int(cls._eval(cls.DROP_EXPIRED_MARKS_SCRIPT, [cls.DEPARTED_CACHE_KEY], args) or 0)
            except ResponseError as error:
                if not cls._scripts_unsupported_by(error):
                    raise
        # 跑不了脚本时直接删：误删一条刚重写的标记，读方只是退回宽限
        return int(cls.cache.hdel(cls.DEPARTED_CACHE_KEY, *expired) or 0)

    @classmethod
    def clean_departed_marks(cls, marks: dict[str, str], published: set[str], log_when_idle: bool) -> None:
        """
        清掉过了保留期、或解不开的标记，写一行汇总。列表里的策略不算，它们的标记随发布删。
        dropped 小于 expired：有标记在读到之后被改写或已被删掉，下一轮再看。

        :param marks: 本轮读到的全部标记。
        :param published: 本轮要发布的策略号。
        :param log_when_idle: 没有要清的也写。全量刷新用，每 6 分钟一行，看得出清理跑过；增量每分钟一轮，只在有要清的时写。
        """
        now = math.ceil(time.time())
        expired = {
            field: value
            for field, value in marks.items()
            if field not in published and cls.is_departed_mark_expired(value, now)
        }
        try:
            dropped = cls.drop_expired_marks(expired)
        except Exception as error:
            logger.warning(
                "[smart_strategy_cache]: departed marks cleanup failed, reason=%s, scanned=%s, expired=%s: %s",
                type(error).__name__,
                len(marks),
                len(expired),
                error,
            )
            raise
        if expired or log_when_idle:
            logger.info(
                "[smart_strategy_cache]: departed marks cleanup done, scanned=%s, expired=%s, dropped=%s",
                len(marks),
                len(expired),
                dropped,
            )

    @classmethod
    def get_departed_marks(cls) -> dict[str, str]:
        """逐段扫出全部离场标记（field -> 值）。不整读：表的大小只靠保留期约束。"""
        return dict(cls.cache.hscan_iter(cls.DEPARTED_CACHE_KEY, count=1000))

    @classmethod
    def is_departed_mark_expired(cls, value: str, now: int) -> bool:
        """过了保留期的标记，以及解不开、缺 departed_at 的标记（drop_expired_marks 清掉）。"""
        try:
            departed_at = json.loads(value)["departed_at"]
        except (TypeError, ValueError, KeyError):
            return True
        if not isinstance(departed_at, int) or isinstance(departed_at, bool):
            return True
        return departed_at <= now - cls.DEPARTED_RETENTION_SECONDS

    @classmethod
    def get_recently_departed_ids(cls, start_time: float) -> set[int]:
        """departed_at 不早于本轮开始前 DEPARTED_RECHECK_SECONDS 的标记对应的策略号（解不开的标记不算，过期清理会删）。"""
        since = int(start_time) - cls.DEPARTED_RECHECK_SECONDS
        recent = set()
        for field, value in cls.get_departed_marks().items():
            if isinstance(field, bytes):
                field = field.decode()
            try:
                departed_at = json.loads(value)["departed_at"]
                strategy_id = int(field)
            except (TypeError, ValueError, KeyError):
                continue
            if isinstance(departed_at, int) and not isinstance(departed_at, bool) and departed_at >= since:
                recent.add(strategy_id)
        return recent

    @classmethod
    def get_enabled_strategy_biz(cls, strategy_ids: set[int]) -> dict[int, int]:
        """这些策略里库中启用、且不在停用空间里的：策略号 -> 业务（判据与全量刷新加回策略时相同）。"""
        if not strategy_ids:
            return {}
        disabled_bkms_biz_ids = cls.get_disabled_bkms_biz_ids()
        return {
            strategy_id: bk_biz_id
            for strategy_id, bk_biz_id in StrategyModel.objects.filter(id__in=strategy_ids, is_enabled=True)
            .exclude(bk_biz_id__in=disabled_bkms_biz_ids)
            .values_list("id", "bk_biz_id")
        }

    @classmethod
    def get_unlisted_enabled_departed_ids(cls, strategy_ids: set[int], published_ids: set[int]) -> set[int]:
        """写完成时刻之前再查一次：这些近期有标记的策略里，此刻库里已启用、却不在本轮发布列表里的。"""
        return set(cls.get_enabled_strategy_biz(strategy_ids - published_ids))

    @classmethod
    def withhold_refresh_time(cls, reason: str, strategy_ids: set[int]):
        """本轮不写完成时刻：读方对这些策略继续按宽限，下一轮再查。计数并记下原因。"""
        metrics.ALARM_CACHE_STRATEGY_REFRESH_TIME_WITHHELD_COUNT.labels(reason=reason).inc()
        logger.warning(
            "[smart_strategy_cache]: refresh time withheld, reason=%s, strategies=%s", reason, sorted(strategy_ids)
        )

    @classmethod
    def get_latest_histories(cls, histories, strategy_ids: set[int]) -> dict:
        """这些策略在本轮历史里的最后一笔（按写入时刻，同一时刻按自增 id）。"""
        latest = {}
        if not strategy_ids:
            return latest
        for history in histories:
            if history.strategy_id not in strategy_ids:
                continue
            current = latest.get(history.strategy_id)
            order = (history.create_time, getattr(history, "id", None) or 0)
            if current is None or order > (current.create_time, getattr(current, "id", None) or 0):
                latest[history.strategy_id] = history
        return latest

    @classmethod
    def get_announced_enables(cls, histories, strategy_ids: set[int]) -> set[int]:
        """
        这些策略里，本轮历史的最后一笔不是停用或删除（与 get_departures 的判法相反）。Strategy.save 先写历史、后提交事务，
        本轮读到这笔历史时库里可能还没启用：这种策略本轮列不回去，也就不能让读方按旧标记确认它停用了。
        """
        announced = set()
        for strategy_id, history in cls.get_latest_histories(histories, strategy_ids).items():
            content = history.content if isinstance(history.content, dict) else {}
            if history.operate != "delete" and content.get("is_enabled") is not False:
                announced.add(strategy_id)
        return announced

    @classmethod
    def get_departures(
        cls, histories, strategy_ids: set[int], biz_hints: dict[int, int] | None = None
    ) -> dict[int, tuple[str, int, str, int]]:
        """
        本轮因停用、删除离开策略ID列表的策略：策略号 -> (state, record_revision, bk_tenant_id, changed_at)。

        只看这些策略在本轮历史里的最后一笔：删除记 deleted，其余记 disabled。最后一笔是启用的
        （数据库已确认不再启用，但历史里没有对应的停用）、修订号或租户读不到的不写，执行端照旧按缺席宽限处理。

        record_revision 取那笔历史记录的自增 id：之后每次停用或删除都会新写一笔更大的历史，
        不依赖保存时 update_time 是否更新，同一秒内的两次变更也不相同。changed_at 取那笔历史的 create_time（秒）。
        租户先取缓存里的策略详情（与执行端读到的策略同一来源），再看历史内容；都没有时按业务换算（业务取详情、历史内容、
        或 biz_hints 里该策略所在查询分组的业务），全量刷新先删了详情的策略也能写上标记。换算不出就不猜。
        """
        latest = cls.get_latest_histories(histories, strategy_ids)

        departures = {}
        skipped = defaultdict(int)
        details = {}
        ordered_ids = sorted(latest)
        for chunk in chunks(ordered_ids, 1000):
            keys = [cls.CACHE_KEY_TEMPLATE.format(strategy_id=strategy_id) for strategy_id in chunk]
            for strategy_id, raw_detail in zip(chunk, cls.cache.mget(keys)):
                try:
                    details[strategy_id] = json.loads(raw_detail or "null") or {}
                except (TypeError, ValueError):
                    details[strategy_id] = {}

        for strategy_id in ordered_ids:
            history = latest[strategy_id]
            content = history.content if isinstance(history.content, dict) else {}
            if history.operate == "delete":
                state = "deleted"
            elif content.get("is_enabled") is False:
                state = "disabled"
            else:
                skipped["LAST_CHANGE_NOT_A_DEPARTURE"] += 1
                continue

            revision = getattr(history, "id", None)
            if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
                skipped["REVISION_UNKNOWN"] += 1
                continue
            create_time = getattr(history, "create_time", None)
            changed_at = int(create_time.timestamp()) if isinstance(create_time, datetime) else 0
            if changed_at <= 0:
                skipped["CHANGED_AT_UNKNOWN"] += 1
                continue

            detail = details.get(strategy_id) or {}
            if not isinstance(detail, dict):
                detail = {}
            bk_tenant_id = detail.get("bk_tenant_id")
            if not isinstance(bk_tenant_id, str) or not bk_tenant_id:
                bk_tenant_id = content.get("bk_tenant_id")
            if not isinstance(bk_tenant_id, str) or not bk_tenant_id:
                bk_biz_id = detail.get("bk_biz_id") or content.get("bk_biz_id") or (biz_hints or {}).get(strategy_id)
                try:
                    bk_tenant_id = bk_biz_id_to_bk_tenant_id(int(bk_biz_id)) if bk_biz_id else None
                except Exception:  # noqa: BLE001 换算不出只跳过这一条，不连累本轮其他标记
                    bk_tenant_id = None
            if not isinstance(bk_tenant_id, str) or not bk_tenant_id:
                skipped["TENANT_UNKNOWN"] += 1
                continue

            departures[strategy_id] = (state, revision, bk_tenant_id, changed_at)

        for reason, affected in skipped.items():
            logger.warning("[smart_strategy_cache]: departed mark skipped, reason=%s, affected=%s", reason, affected)
        return departures

    @classmethod
    def refresh_strategy_ids(
        cls, strategies: list[dict], to_be_deleted_strategy_ids=None, departures=None, generation=None
    ):
        """
        刷新策略ID列表缓存

        该方法主要用于更新策略ID列表的缓存。它通过比较传入的策略ID列表与当前缓存中的ID列表，
        来更新缓存以反映最新的策略状态。如果指定了要删除的策略ID列表，则会相应地从当前缓存中
        移除这些ID，并根据新的策略列表更新缓存。

        策略ID列表与离场标记由 publish_strategy_ids 一次写入（发布代号比较交换）：departures 中离开列表的策略写标记，
        列表里的策略删标记。过了保留期或解不开的标记每次都清（clean_departed_marks），不随发布成败。

        - 增量刷新（指定删除列表）：generation 是本轮读库之前读到的发布代号。写标记之前再查一次库，要标记的策略里有
          又被启用的，或者代号已经变了（别的刷新先发布了），抛 StrategyPublicationConflict，列表、标记和详情都不动。
        - 全量刷新（不指定删除列表）：快照读库在前，可能落后于并发的增量刷新。每次尝试都在读最新列表之前读代号，
          列表里没有、快照里有的策略加回之前再查一次是否启用；被抢先发布时按最新列表重算，最多 FULL_PUBLICATION_ATTEMPTS 次。

        :param strategies: 当前所有的策略信息列表，每条策略包含唯一的ID。
        :param to_be_deleted_strategy_ids: 可选参数，指定需要从缓存中删除的策略ID列表。
        :param departures: 可选参数，本轮因停用、删除离开的策略，见 get_departures。
        :param generation: 可选参数，增量刷新本轮读库之前读到的发布代号；不给时在读列表之前读。
        :return: 发布的策略ID集合。
        """
        full = to_be_deleted_strategy_ids is None
        # 获取当前存在的业务ID列表
        disabled_bkms_biz_ids = cls.get_disabled_bkms_biz_ids()
        existed_bk_biz_ids = set(BusinessManager.keys()) - disabled_bkms_biz_ids
        # 从传入的策略列表中提取所有策略的ID，形成一个新集合。
        snapshot_strategy_ids: set = {strategy["id"] for strategy in strategies}
        # 把不存在的业务id的策略id存到 invalid_strategy_ids 集合内
        snapshot_invalid_ids: set = {
            strategy["id"] for strategy in strategies if strategy["bk_biz_id"] not in existed_bk_biz_ids
        }
        expired_checked = False

        for attempt in range(cls.FULL_PUBLICATION_ATTEMPTS if full else 1):
            expected_generation = (
                generation if generation is not None and not full else cls.read_publication_generation()
            )
            updated_strategy_ids: set = set(snapshot_strategy_ids)
            # 从缓存中获取当前保存的所有策略ID，形成一个集合。
            old_strategy_ids: set = set(cls.get_strategy_ids())
            invalid_strategy_ids = set(snapshot_invalid_ids)

            # 找出已经存在于缓存中，但是业务id已经失效的策略
            missing_strategy_ids = old_strategy_ids - updated_strategy_ids
            for strategy_ids in chunks(list(missing_strategy_ids), 1000):
                cache_keys = [cls.CACHE_KEY_TEMPLATE.format(strategy_id=strategy_id) for strategy_id in strategy_ids]
                for strategy_id, raw_detail in zip(strategy_ids, cls.cache.mget(cache_keys)):
                    strategy_detail = json.loads(raw_detail or "null")
                    if strategy_detail and strategy_detail["bk_biz_id"] not in existed_bk_biz_ids:
                        invalid_strategy_ids.add(strategy_id)

            # 如果指定了需要删除的策略ID列表，则进行增量更新。
            if not full:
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
                # 快照里有、列表里没有的策略要加回；快照读库在前，加回之前再查一次是否仍启用
                added_strategy_ids = updated_strategy_ids - old_strategy_ids
                if added_strategy_ids:
                    still_enabled_ids = set(
                        StrategyModel.objects.filter(id__in=added_strategy_ids, is_enabled=True)
                        .exclude(bk_biz_id__in=disabled_bkms_biz_ids)
                        .values_list("id", flat=True)
                    )
                    updated_strategy_ids -= added_strategy_ids - still_enabled_ids
            # 增量更新
            # 原列表(old_strategy_ids) - 删除(invalid_strategy_ids) + 更新(updated_strategy_ids) -> 去重
            updated_strategy_ids |= old_strategy_ids - set(invalid_strategy_ids)

            # 离场标记：只对有变化的策略号写或删；读不到就不写，保留上一版列表和标记
            departed_marks = cls.get_departed_marks()
            published = {str(strategy_id) for strategy_id in updated_strategy_ids}
            if not expired_checked:
                expired_checked = True
                cls.clean_departed_marks(departed_marks, published, log_when_idle=full)
            dropped_marks = [field for field in departed_marks if field in published]
            departing_ids = [
                strategy_id for strategy_id in (departures or {}) if strategy_id not in updated_strategy_ids
            ]
            if departing_ids:
                # 写标记之前再查一次库：确认停用之后又被启用的，本轮不移除、不标记，留给下一轮。
                # 这次查库之后、脚本写入之前的重新启用若不写历史（API v4 开关、导入），标记照写；读方要等
                # departed_at + 2 之后开始的一轮写完成时刻才认它，那一轮在写之前会查库、把启用的列回去（smart_refresh）。
                # 读方移除一个策略，前提是作证的那一轮最后一次查库做在启用之前（之后的启用由下一次成功的刷新列回，
                # 这是写方作证、读方执行的异步传播本身的延迟）。例外：脚本写入比 departed_at 晚 2 秒以上、其间又有一轮
                # 开始并写完完成时刻，那一轮查库时还看不到这条标记；同样由下一次成功的刷新列回
                reenabled_ids = set(
                    StrategyModel.objects.filter(id__in=departing_ids, is_enabled=True).values_list("id", flat=True)
                )
                if reenabled_ids:
                    raise StrategyPublicationConflict(
                        f"strategies enabled again during the round: {sorted(reenabled_ids)}"
                    )
            # departed_at 在复查数据库之后取：到脚本写入只隔编码和一次往返，别的轮在它之后开始时已能读到这条标记
            now = math.ceil(time.time())
            new_marks = {
                str(strategy_id): cls.encode_departed_mark(state, revision, now, bk_tenant_id, changed_at)
                for strategy_id, (state, revision, bk_tenant_id, changed_at) in (departures or {}).items()
                if strategy_id not in updated_strategy_ids
            }

            if cls.publish_strategy_ids(expected_generation, updated_strategy_ids, dropped_marks, new_marks):
                break
            if not full:
                raise StrategyPublicationConflict(
                    "strategy ids were published by another refresh after this round began"
                )
            logger.info(
                "[refresh_strategy_cache]: strategy ids published by another refresh, attempt %s of %s",
                attempt + 1,
                cls.FULL_PUBLICATION_ATTEMPTS,
            )
        else:
            raise StrategyPublicationConflict(
                f"strategy ids published by other refreshes on all {cls.FULL_PUBLICATION_ATTEMPTS} attempts"
            )

        if dropped_marks or new_marks:
            logger.info(
                "[smart_strategy_cache]: departed marks written=%s, dropped=%s",
                sorted(new_marks, key=int),
                len(dropped_marks),
            )

        # 遍历旧的策略ID列表，检查是否有不在新策略列表中的ID。
        for strategy_id in old_strategy_ids:
            # 如果旧列表中的ID在新列表中找不到，则说明该策略已被删除或更改。
            if strategy_id not in updated_strategy_ids:
                logger.info(f"[smart_strategy_cache]: refresh_strategy_ids delete strategy: {strategy_id}")
                # 从缓存中删除该策略的相关信息。
                cls.cache.delete(cls.CACHE_KEY_TEMPLATE.format(strategy_id=strategy_id))
        return updated_strategy_ids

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
    def mark_double_check_sum(cls, strategies: list[dict]):
        """
        给求和二次确认名单（DOUBLE_CHECK_SUM_STRATEGY_IDS）里的策略带上 double_check_sum=True。

        检测端据此只用查询完整返回的数据检测这些策略；不在名单里的策略不带这个字段。
        名单改动随下一次全量刷新生效。
        """
        strategy_ids, unknown = parse_strategy_ids(settings.DOUBLE_CHECK_SUM_STRATEGY_IDS)
        if unknown:
            logger.warning("skip unknown strategy ids(%s) in DOUBLE_CHECK_SUM_STRATEGY_IDS", unknown)
        for strategy in strategies:
            if strategy["id"] in strategy_ids:
                strategy["double_check_sum"] = True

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
        cls.mark_double_check_sum(strategies)

        # 初始化策略分组缓存结构
        strategy_groups = defaultdict(lambda: defaultdict(list))

        # 开启缓存pipeline以优化写入性能
        pipeline = cls.cache.pipeline()
        for strategy in strategies:
            # 将策略信息存储到缓存中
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
            old_groups = cls.cache.hkeys(cls.STRATEGY_GROUP_CACHE_KEY)

        # 删除不在新策略中的旧分组
        for query_md5 in old_groups:
            if query_md5 not in strategy_groups:
                if not refresh_all:
                    logger.info(f"[smart_strategy_cache]: refresh_strategy delete old group: {query_md5}")
                pipeline.hdel(cls.STRATEGY_GROUP_CACHE_KEY, query_md5)
        # 更新新的分组信息到缓存中
        for query_md5 in strategy_groups:
            pipeline.hset(cls.STRATEGY_GROUP_CACHE_KEY, query_md5, json.dumps(strategy_groups[query_md5]))
        # 设置缓存过期时间
        pipeline.expire(cls.STRATEGY_GROUP_CACHE_KEY, cls.CACHE_TIMEOUT)

        # 执行pipeline中的所有操作
        pipeline.execute()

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
                return f"query_md5:{item['query_md5']}"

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
        cls.reprobe_scripts()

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
            except StrategyPublicationConflict as e:
                # 每次都按最新列表重算、核对数据库之后再试，几次都被增量抢先才放弃这一笔，留给下一轮全量。
                # 其余索引（实时、事件、自愈、业务、详情）只有全量会整份重写，照常写，否则会一直写不上、直到过期
                logger.info("[refresh_strategy_cache]: strategy ids skipped, reason=PUBLISHED_BY_ANOTHER_REFRESH")
                exc = e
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
                    query_md5 = cls.get_query_md5(strategy["bk_biz_id"], item)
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
        # 在本轮任何查库之前读发布代号：写入时核对，期间别的刷新发布过就整轮放弃（publish_strategy_ids）
        generation = cls.read_publication_generation()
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
        # 近期留下离场标记、库里又启用了的策略（不写历史的重新启用、上一轮读到启用历史时事务还没提交、上一轮没构建成）：
        # 历史游标已经过去，只能在这里按库补回。本轮把它们的业务一起重建、列回列表、删掉标记，才写完成时刻
        recently_departed_ids = cls.get_recently_departed_ids(start_time)
        relisted_biz = cls.get_enabled_strategy_biz(recently_departed_ids)
        # 若无变更策略，则记录日志并返回
        if not relisted_biz and not histories.exists():
            logger.info(f"[smart_strategy_cache]: no active strategy found in the past {timeshift} seconds, do nothing")
            # 没有变更的安静轮也是一轮成功完成的增量刷新（近期有标记的策略库里都没启用）；
            # 写之前再查一次，本轮期间才启用的，本轮不写，下一轮列回
            enabled_meanwhile = cls.get_unlisted_enabled_departed_ids(recently_departed_ids, set())
            if enabled_meanwhile:
                cls.withhold_refresh_time("DEPARTED_STRATEGY_ENABLED_DURING_ROUND", enabled_meanwhile)
            else:
                cls.record_refresh_completed(start_time)
            # 记录执行时间并更新监控指标
            duration = time.time() - start_time
            metrics.ALARM_CACHE_TASK_TIME.labels("0", "smart_strategy", str(exc)).observe(duration)
            metrics.report_all()
            return
        logger.info(f"[smart_strategy_cache]: active strategy found in the past {timeshift} seconds")
        if relisted_biz:
            logger.info(
                "[smart_strategy_cache]: departed strategies enabled again, relisting: %s", sorted(relisted_biz)
            )

        # 处理变更的策略
        target_biz_set, to_be_deleted_strategy_ids = cls.handle_history_strategies(histories)
        target_biz_set.update(relisted_biz.values())

        # 如果有策略待删除，则记录日志
        if to_be_deleted_strategy_ids:
            logger.info(f"[smart_strategy_cache]: to_be_deleted_strategy_ids: {to_be_deleted_strategy_ids}")

        deleted_strategy_ids = {strategy_id for strategy_id, _ in to_be_deleted_strategy_ids}
        # 从分组本身恢复旧成员，避免失败轮已覆盖详情后无法清理旧查询分组。
        old_groups = {}
        # 详情被删掉以后，离场标记靠所在分组的业务换算租户
        biz_hints = {}
        for query_md5, data in cls.get_all_groups().items():
            group = json.loads(data)
            group_strategy_ids = {int(key) for key in group if key.isdigit()}
            old_groups[query_md5] = group_strategy_ids
            for strategy_id in group_strategy_ids:
                biz_hints.setdefault(strategy_id, group.get("bk_biz_id"))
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
        # 详情删除之前取离场信息（租户从详情里读）；只给数据库已确认停用或删除的策略。
        # 取不到时本轮不写标记，执行端照旧按缺席宽限处理，不影响列表刷新
        try:
            departures = cls.get_departures(
                histories, {strategy_id for strategy_id, _ in to_be_deleted_strategy_ids}, biz_hints
            )
        except Exception:
            logger.exception("[smart_strategy_cache]: departed marks skipped, reason=DEPARTURES_READ_FAILED")
            departures = {}
        processed_strategy_ids = refreshed_strategy_ids | deleted_strategy_ids
        old_group_keys = [
            query_md5
            for query_md5, group_strategy_ids in old_groups.items()
            if group_strategy_ids and group_strategy_ids <= processed_strategy_ids
        ]

        # 本轮写完成时刻之前必须列回去的：近期有标记、库里启用的，和本轮历史最后一笔是启用的
        must_be_listed = set(relisted_biz) | cls.get_announced_enables(histories, recently_departed_ids)
        published = {}

        # 定义更新策略的函数列表
        def refresh_strategy_ids(_strategies):
            published["ids"] = cls.refresh_strategy_ids(
                _strategies,
                [ids[0] for ids in to_be_deleted_strategy_ids],
                departures=departures,
                generation=generation,
            )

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
            except StrategyPublicationConflict as e:
                # 别的刷新已经发布了更新的列表：本轮基于旧状态，后面的分组、详情都不写，游标不动，下一轮从同一个窗口重做
                logger.info("[smart_strategy_cache]: round dropped, reason=PUBLISHED_BY_ANOTHER_REFRESH")
                exc = e
                break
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
        # 本轮成功完成（列表已发布、索引都写完）：冲突、出错的轮在上面已经返回，不写。
        # 近期有标记、该列回去却没列回去的（构建失败、启用的事务还没提交），本轮也不写：读方继续按宽限，
        # 下一轮再查；这些标记离场超过 DEPARTED_RECHECK_SECONDS 后不再挡
        published_ids = set(published.get("ids") or ())
        unlisted = must_be_listed - published_ids
        if unlisted:
            cls.withhold_refresh_time("DEPARTED_STRATEGY_NOT_RELISTED", unlisted)
            return
        # 写之前再查一次库：本轮开头复查之后才启用、不在本轮发布列表里的，本轮不写，下一轮列回。
        # 剩下的窗口只有这次查库到脚本写入完成时刻之间
        enabled_meanwhile = cls.get_unlisted_enabled_departed_ids(recently_departed_ids, published_ids)
        if enabled_meanwhile:
            cls.withhold_refresh_time("DEPARTED_STRATEGY_ENABLED_DURING_ROUND", enabled_meanwhile)
            return
        cls.record_refresh_completed(start_time)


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

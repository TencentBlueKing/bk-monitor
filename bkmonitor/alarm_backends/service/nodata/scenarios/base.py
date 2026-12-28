# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2021 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
import itertools
from itertools import chain

from alarm_backends.constants import NO_DATA_TAG_DIMENSION
from alarm_backends.core.cache.cmdb import HostManager, ServiceInstanceManager
from alarm_backends.core.control.item import Item
from alarm_backends.core.detect_result import CheckResult
from alarm_backends.service.nodata.scenarios.filters import DimensionRangeFilter
from bkmonitor.utils.common_utils import count_md5
from constants.strategy import HOST_SCENARIO, SERVICE_SCENARIO

SCENARIO_CLS = {}


def register_scenario(cls):
    scenarios_type = cls.scenarios_type
    for sce_type in scenarios_type:
        SCENARIO_CLS[sce_type] = cls
    return cls


class BaseScenario(object):
    def __init__(self, item: Item):
        """
        :param Item 对象
        """
        self.item = item
        self.filter = DimensionRangeFilter()
        self.strategy = item.strategy
        self.no_data_config = item.no_data_config or {"is_enabled": False, "continuous": 5, "agg_dimension": []}

        agg_dimensions = set()
        for query_config in item.query_configs:
            agg_dimensions.update(query_config.get("agg_dimension", []))
        self.agg_dimensions = list(agg_dimensions)

    def get_no_data_dimensions(self):
        """
        :summary: 原始无数据维度，不包含无数据维度tag
        :return:
        """
        return self.no_data_config.get("agg_dimension", [])

    def filter_points(self, points):
        return points

    def can_merge_clouds(self, dimensions):
        return False

    def get_target_instances_dimensions(self):
        """
        :summary: 根据监控目标和历史维度获取无数据检测维度集合（包含无数据维度tag）
        :return:
        """
        target_instances = self.get_target_instances()
        history_dimensions = self.get_history_dimensions()
        missing_target_instances = []

        # 如果有监控目标，则需要根据监控目标过滤无数据维度
        if target_instances:
            no_data_dim_set = set(self.get_no_data_dimensions())
            # 如果无数据维度和监控目标维度一致，则使用监控目标作为无数据维度
            if all(no_data_dim_set == set(inst.keys()) for inst in target_instances):
                self.add_no_data_tag(target_instances)
                target_instance_dimensions = target_instances
            else:
                # 历史维度按照当前配置过滤，得到待检测的无数据维度（目的是在减少监控目标或者变更监控条件后，过滤掉历史维度数据中该部分数据）
                target_instance_dimensions = []
                target_instances_exist = set()
                for instance in target_instances:
                    for k in list(instance.keys()):
                        if k not in no_data_dim_set:
                            instance.pop(k)
                target_keys = set(target_instances[0].keys())

                def target_key(dimensions):
                    values = {k: v for k, v in dimensions.items() if k in target_keys}
                    if self.can_merge_clouds(values):
                        values["bk_target_cloud_id"] = "-1"
                    return tuple(sorted(values.items()))

                target_instances_map = {
                    target_key(instance): tuple(sorted(instance.items())) for instance in target_instances
                }
                seen_full_dims = set()
                for hist in history_dimensions:
                    hist_norm = target_key(hist)
                    # 按监控目标过滤，并将目标管控区维度对齐为当前最新目标值，避免切换后双份历史维度并存误报
                    if hist_norm in target_instances_map:
                        canonical_target_tuple = target_instances_map[hist_norm]
                        rewritten_hist = dict(hist)
                        rewritten_hist.update(dict(canonical_target_tuple))
                        if rewritten_hist != hist:
                            CheckResult.remove_dimension_by_key(
                                service_type="nodata",
                                strategy_id=self.strategy.id,
                                item_id=self.item.id,
                                dimensions_md5=count_md5(hist),
                            )
                        full_dim_key = tuple(sorted((k, str(v)) for k, v in rewritten_hist.items()))
                        if full_dim_key not in seen_full_dims:
                            seen_full_dims.add(full_dim_key)
                            target_instance_dimensions.append(rewritten_hist)
                        target_instances_exist.add(canonical_target_tuple)
                # 历史维度中不存在的目标实例
                missing_target_instances = [
                    dict(instance, **{NO_DATA_TAG_DIMENSION: True})
                    for instance in set(target_instances_map.values()) - target_instances_exist
                ]
        else:
            target_instance_dimensions = history_dimensions

        # 无数据维度按监控条件过滤
        target_instance_dimensions = [
            instance_dimensions
            for instance_dimensions in target_instance_dimensions
            if not self.filter.filter(instance_dimensions, self.item)
        ]

        return target_instance_dimensions, missing_target_instances

    @staticmethod
    def format_dicts_value_to_str(dimensions):
        if not isinstance(dimensions, list):
            return dimensions

        for dms in dimensions:
            for k in dms:
                dms[k] = str(dms[k])
        return dimensions

    @staticmethod
    def add_no_data_tag(dimensions):
        for dimension in dimensions:
            dimension.update({NO_DATA_TAG_DIMENSION: True})

    def get_target_instances(self):
        """
        :summary: 获取监控目标实例
        """
        raise NotImplementedError()

    def get_history_dimensions(self):
        no_data_dimensions = set(self.get_no_data_dimensions())
        no_data_dimensions.add(NO_DATA_TAG_DIMENSION)
        history_dimensions_keys = CheckResult.get_dimensions_keys(
            service_type="nodata", strategy_id=self.strategy.id, item_id=self.item.id
        )
        history_dimensions = []
        for dms_key in history_dimensions_keys:
            dimension = CheckResult.get_dimension_by_key(
                service_type="nodata",
                strategy_id=self.strategy.id,
                item_id=self.item.id,
                dimensions_md5=dms_key,
            )
            if dimension:
                if set(dimension.keys()) == no_data_dimensions:
                    history_dimensions.append(dimension)
                else:
                    # 清理旧维度数据
                    CheckResult.remove_dimension_by_key(
                        service_type="nodata",
                        strategy_id=self.strategy.id,
                        item_id=self.item.id,
                        dimensions_md5=dms_key,
                    )
        return history_dimensions


@register_scenario
class HostScenario(BaseScenario):
    scenarios_type = HOST_SCENARIO

    def filter_points(self, points):
        # 无数据队列也包含范围过滤未通过的上报，降维前先核对静态目标身份。
        target = self.item.target
        if not target or not target[0] or target[0][0]["field"] != "bk_target_ip":
            return points
        if not any(str(inst.get("bk_host_id") or 0) != "0" for inst in target[0][0]["value"]):
            return points
        condition = self.item.target_condition_obj
        return (
            point
            for point in points
            if str(point.dimensions.get("bk_host_id") or 0) == "0" or condition.is_match(point.dimensions)
        )

    def can_merge_clouds(self, dimensions):
        from api.cmdb.default import _canonical_host_ip

        if str(dimensions.get("bk_target_cloud_id")) not in ("90000001", "-1"):
            return False
        ip = _canonical_host_ip(dimensions.get("bk_target_ip"))
        return bool(self._alias_host_ids.get(ip))

    def get_target_instances(self):
        self._alias_host_ids = {}
        target = self.item.target
        if len(target[0]) == 0:
            return []
        # 这里只取原始配置的告警范围
        target_data = target[0][0]

        # 静态 IP
        if "bk_target_ip" not in self.get_no_data_dimensions():
            return None

        if target_data["field"] not in ("bk_target_ip", "host_topo_node"):
            return None
        from api.cmdb.default import (
            UNASSIGNED_CLOUD_IDS,
            _canonical_host_ip,
            host_inner_addresses,
        )

        hosts_map = HostManager.refresh_by_biz(self.strategy.bk_biz_id)
        # 同一主机在缓存中同时有地址键和 ID 键。按全业务判断地址是否唯一，不能只看策略选中的主机。
        hosts = {getattr(h, "bk_host_id", None) or key: h for key, h in hosts_map.items() if h}
        by_ip_cloud = {}
        for host in hosts.values():
            unassigned = host.bk_cloud_id in UNASSIGNED_CLOUD_IDS
            if not unassigned and target_data["field"] != "bk_target_ip":
                continue
            for ip in {_canonical_host_ip(addr) for addr in host_inner_addresses(host)}:
                if target_data["field"] == "bk_target_ip":
                    by_ip_cloud.setdefault((ip, str(host.bk_cloud_id)), []).append(host)
                if unassigned:
                    host_id = getattr(host, "bk_host_id", None)
                    previous = self._alias_host_ids.setdefault(ip, host_id)
                    if previous != host_id:
                        self._alias_host_ids[ip] = None

        if target_data["field"] == "bk_target_ip":
            target_instances = []
            for inst in target_data["value"]:
                host_obj = None
                inst_host_id = inst.get("bk_host_id")
                if inst_host_id and str(inst_host_id) != "0":
                    host_obj = hosts_map.get(str(inst_host_id))
                else:
                    canon_ip = _canonical_host_ip(inst["bk_target_ip"])
                    inst_cloud_str = str(inst["bk_target_cloud_id"]).strip()
                    exact_candidates = by_ip_cloud.get((canon_ip, inst_cloud_str), [])
                    if len(exact_candidates) == 1:
                        host_obj = exact_candidates[0]
                    elif (
                        not exact_candidates
                        and not isinstance(inst["bk_target_cloud_id"], bool)
                        and inst_cloud_str == "90000001"
                    ):
                        fb_candidates = by_ip_cloud.get((canon_ip, "-1"), [])
                        if len(fb_candidates) == 1:
                            host_obj = fb_candidates[0]
                if host_obj is not None:
                    inst_raw_ip = str(inst.get("bk_target_ip") or "").strip()
                    inst_canon_ip = _canonical_host_ip(inst_raw_ip)
                    host_single_ips = host_inner_addresses(host_obj)
                    host_canon_ips = {_canonical_host_ip(addr) for addr in host_single_ips}
                    if inst_raw_ip and inst_canon_ip in host_canon_ips:
                        resolved_ip = inst_raw_ip
                    elif host_single_ips:
                        resolved_ip = host_single_ips[0]
                    else:
                        resolved_ip = inst_raw_ip
                    resolved_cloud = host_obj.bk_cloud_id
                    target_instances.append({"bk_target_ip": resolved_ip, "bk_target_cloud_id": resolved_cloud})
        # 动态拓扑
        elif target_data["field"] == "host_topo_node":
            target_instances = []
            target_topo = {"{}|{}".format(inst["bk_obj_id"], inst["bk_inst_id"]) for inst in target_data["value"]}
            for host_info in hosts.values():
                host_topo = set({node.id for node in chain(*list(host_info.topo_link.values()))})
                if host_topo & target_topo:
                    target_instances.append(
                        {"bk_target_ip": host_info.bk_host_innerip, "bk_target_cloud_id": host_info.bk_cloud_id}
                    )
        else:
            target_instances = None
        return self.format_dicts_value_to_str(target_instances)


@register_scenario
class ServiceScenario(BaseScenario):
    scenarios_type = SERVICE_SCENARIO

    def get_target_instances(self):
        if not list(itertools.chain(*self.item.target)):
            return []
        target_data = self.item.target[0][0]

        if "bk_target_service_instance_id" in self.get_no_data_dimensions():
            target_topo = {"{}|{}".format(inst["bk_obj_id"], inst["bk_inst_id"]) for inst in target_data["value"]}
            all_services = ServiceInstanceManager.refresh_by_biz(self.strategy.bk_biz_id)
            ServiceInstanceManager.cache_by_biz(self.strategy.bk_biz_id, all_services)
            target_services = []
            for service in list(all_services.values()):
                service_topo = set({node.id for node in chain(*list(service.topo_link.values()))})
                if service_topo & target_topo:
                    target_services.append(service)
            target_instances = [
                {"bk_target_service_instance_id": service.service_instance_id} for service in target_services
            ]
        elif "bk_inst_id" in self.get_no_data_dimensions():
            target_instances = target_data["value"]
        else:
            target_instances = None
        return self.format_dicts_value_to_str(target_instances)


@register_scenario
class UptimeCheckScenario(BaseScenario):
    scenarios_type = ["uptimecheck"]

    def get_target_instances(self):
        return None


@register_scenario
class OtherScenario(BaseScenario):
    scenarios_type = ["other_rt", "application_check", "default"]

    def get_target_instances(self):
        return None


@register_scenario
class KubernetesScenario(BaseScenario):
    scenarios_type = ["kubernetes"]

    def get_target_instances(self):
        return None

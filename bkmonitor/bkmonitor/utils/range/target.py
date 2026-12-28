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
import logging
from typing import Dict, List, Set

logger = logging.getLogger("service")


class TargetCondition:
    """
    监控目标条件匹配
    """

    def __init__(self, target: List[List[Dict]], resolve_hosts=None):
        self.conditions_list = self.load_target_condition(target, resolve_hosts)

    @staticmethod
    def _addresses(value):
        from api.cmdb.default import _canonical_host_ip

        cloud = value.get("bk_target_cloud_id")
        if cloud in (None, ""):
            cloud = value.get("bk_cloud_id", 0)
        cloud = str(cloud if cloud not in (None, "") else 0).strip()
        raw_ip = value.get("bk_target_ip", value.get("ip"))
        for part in str(raw_ip or "").split(","):
            ip = _canonical_host_ip(part)
            if ip:
                yield ip, cloud

    @staticmethod
    def _host_keys(values, resolve_hosts):
        from api.cmdb.default import (
            LEGACY_UNASSIGNED_CLOUD_ID,
            UNASSIGNED_CLOUD_ID,
            UNASSIGNED_CLOUD_IDS,
            _canonical_host_ip,
        )

        target_keys, identity_keys = set(), set()
        unassigned = {}
        unassigned_clouds = {str(c) for c in UNASSIGNED_CLOUD_IDS}
        for value in values:
            host_id = str(value.get("bk_host_id") or 0)
            if host_id != "0":
                identity_keys.add(host_id)
            for ip, cloud in TargetCondition._addresses(value):
                if cloud in unassigned_clouds:
                    unassigned.setdefault((ip, cloud), set()).add(host_id)
                    continue
                key = f"{ip}|{cloud}"
                target_keys.add(key)
                if host_id == "0":
                    identity_keys.add(key)

        # 原区优先。未绑定目标仅在业务内解析唯一时才能匹配带 ID 的上报。
        resolved = resolve_hosts(set(unassigned)) if unassigned and resolve_hosts else {}
        pending_keys = set()
        for (ip, cloud), ids in unassigned.items():
            if (ip, cloud) in resolved and resolved[(ip, cloud)] is None:
                # 已绑定目标仍按 ID 判定。旧区地址只能单向回退到新区。
                if "0" in ids:
                    pending_keys.add(f"{ip}|{cloud}")
                    if cloud == str(LEGACY_UNASSIGNED_CLOUD_ID):
                        pending_keys.add(f"{ip}|{UNASSIGNED_CLOUD_ID}")
                continue
            host = resolved.get((ip, cloud))
            if not host:
                if not resolve_hosts:
                    target_keys.add(f"{ip}|{cloud}")
                continue
            host_id = str(host.bk_host_id)
            keys = {f"{ip}|{cloud}", f"{ip}|{host.bk_cloud_id}"}
            if "0" in ids:
                # 仅配置地址的目标仍要核对地址。补全阶段可能将副地址转换成同一台主机的主地址。
                primary = _canonical_host_ip(host.bk_host_innerip or host.bk_host_innerip_v6)
                if primary:
                    keys.add(f"{primary}|{host.bk_cloud_id}")
                identity_keys.update((host_id, key) for key in keys)
                identity_keys.add((host_id, None))
            elif host_id not in ids:
                continue
            target_keys.update((f"{ip}|{cloud}", f"{ip}|{host.bk_cloud_id}"))
        return target_keys, identity_keys, pending_keys

    @staticmethod
    def load_target_condition(target: List[List[Dict]], resolve_hosts=None):
        """
        加载监控目标条件
        """
        if not target:
            return []

        conditions_list = []
        for target_condition in target:
            conditions = []
            for condition in target_condition:
                field = condition["field"].lower()
                method = condition["method"].lower()
                values = condition["value"]

                target_keys = set()
                identity_keys = set()
                if field in ["ip", "bk_target_ip"]:
                    target_keys, identity_keys, pending_keys = TargetCondition._host_keys(values, resolve_hosts)
                elif field in ["service_instance_id", "bk_target_service_instance_id"]:
                    for value in values:
                        service_instance_id = value.get(
                            "bk_target_service_instance_id", value.get("service_instance_id")
                        )
                        if not service_instance_id:
                            continue
                        target_keys.add(str(service_instance_id))
                elif field.split("_", 1)[1] == "topo_node":
                    for value in values:
                        bk_obj_id = value.get("bk_obj_id")
                        bk_inst_id = value.get("bk_inst_id")

                        if not bk_obj_id or not bk_inst_id:
                            continue

                        target_keys.add(f"{bk_obj_id}|{bk_inst_id}")

                # 无唯一候选时保留空条件，eq 不命中而 neq 不排除任何主机。
                if not target_keys and field not in ("ip", "bk_target_ip"):
                    continue

                loaded = {"field": field, "method": method, "target_keys": target_keys}
                if field in ["ip", "bk_target_ip"]:
                    loaded["identity_keys"] = identity_keys
                    loaded["pending_keys"] = pending_keys
                conditions.append(loaded)

            if conditions:
                conditions_list.append(conditions)
        return conditions_list

    def is_match(self, data: Dict, *, closing_host=None):
        """
        判断数据是否匹配监控目标。仅关闭检查可以暂缓依赖未就绪索引的条件。
        """
        for conditions in self.conditions_list:
            for condition in conditions:
                field = condition["field"]
                method = condition["method"]
                values: Set = condition["target_keys"]

                target_keys = set()
                if field in ["ip", "bk_target_ip"]:
                    addresses = {f"{ip}|{cloud}" for ip, cloud in self._addresses(data)}
                    if closing_host is not None and condition["pending_keys"] and method == "eq":
                        from api.cmdb.default import (
                            _canonical_host_ip,
                            host_inner_addresses,
                        )

                        # 仅暂缓本机地址可能命中的条件，其他地址和拓扑仍须照常判断。
                        if any(
                            f"{_canonical_host_ip(ip)}|{closing_host.bk_cloud_id}" in condition["pending_keys"]
                            for ip in host_inner_addresses(closing_host)
                        ):
                            continue
                    target_keys = addresses.copy()
                    host_id = str(data.get("bk_host_id") or 0)
                    if host_id != "0":
                        # 绑定目标只核对 ID。地址目标有上报 ID 时同时核对解析结果和地址。
                        values = condition["identity_keys"]
                        target_keys.add(host_id)
                        target_keys.update((host_id, key) for key in addresses or {None})
                elif field in ["service_instance_id", "bk_target_service_instance_id"]:
                    service_instance_id = data.get("bk_target_service_instance_id", data.get("service_instance_id"))
                    if not service_instance_id:
                        continue
                    target_keys.add(str(service_instance_id))
                elif field.split("_", 1)[1] == "topo_node":
                    target_keys = set()
                    if "bk_topo_node" in data:
                        topo_nodes = data["bk_topo_node"]
                    elif "bk_obj_id" in data and "bk_inst_id" in data:
                        topo_nodes = [f'{data["bk_obj_id"]}|{data["bk_inst_id"]}']
                    else:
                        # 这里topo_node是基于主机信息full出来的，如果数据中不存在topo信息，则表示主机信息无效
                        # 可能原因：
                        #   1. 机器在cmdb已移除，但依然上报数据，此时该机器数据无效
                        #   2. 策略配置的数据字段不足以获取topo信息，但监控目标又是基于topo信息的匹配
                        # 此时数据均以无效处理
                        break

                    if not topo_nodes:
                        logger.info(f"data target topo_node is empty, {data}")
                        break

                    target_keys.update(topo_nodes)
                if method == "eq":
                    is_match = values & target_keys
                else:
                    is_match = not (values & target_keys)

                # 有一个条件不满足，则跳过
                if not is_match:
                    break
            else:
                # 所有条件都满足，则返回True
                return True
        return False

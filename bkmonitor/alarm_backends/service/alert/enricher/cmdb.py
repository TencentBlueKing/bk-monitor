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
import json
import logging
from itertools import chain
from typing import List

from alarm_backends.core.alert import Event
from alarm_backends.core.cache.cmdb import (
    HostIPManager,
    HostManager,
    ServiceInstanceManager,
)
from alarm_backends.service.alert.enricher.base import BaseEventEnricher
from constants.alert import EventTargetType

logger = logging.getLogger("alert.enricher")


class CMDBEnricher(BaseEventEnricher):
    def __init__(self, events: List[Event]):
        super(CMDBEnricher, self).__init__(events)

        # 缓存准备，批量查询避免重复请求redis
        ips = set()
        hosts = set()
        service_instance_ids = set()
        candidate_biz_ids = set()
        biz_ip_fields = set()
        unassigned_targets = set()

        for event in self.events:
            if not event.target:
                continue

            if event.target_type == EventTargetType.HOST:
                try:
                    host_id_target = int(event.target)
                except ValueError:
                    host_id_target = 0
                if host_id_target:
                    hosts.add(str(host_id_target))
                    continue

                ip_with_cloud_id = event.target.split("|")
                if not ip_with_cloud_id[0]:
                    continue
                if len(ip_with_cloud_id) == 1:
                    ips.add(HostIPManager.key_to_internal_value(ip_with_cloud_id[0]))
                    ev_biz = HostManager.positive_cmdb_biz_id(event.bk_biz_id)
                    if ev_biz:
                        candidate_biz_ids.add(str(ev_biz))
                        for cand_cloud in (0, -1, 90000001, "other"):
                            biz_ip_fields.add(HostManager.biz_ip_key(ev_biz, ip_with_cloud_id[0], cand_cloud))
                else:
                    if not HostManager.positive_cmdb_biz_id(event.bk_biz_id) and ip_with_cloud_id[1].strip() in (
                        "-1",
                        "90000001",
                    ):
                        unassigned_targets.add(tuple(ip_with_cloud_id))
                        continue
                    hosts.add(HostManager.key_to_internal_value(ip_with_cloud_id[0], ip_with_cloud_id[1]))
                    if str(ip_with_cloud_id[1]).strip() == "90000001":
                        hosts.add(HostManager.key_to_internal_value(ip_with_cloud_id[0], -1))
                    ev_biz = HostManager.positive_cmdb_biz_id(event.bk_biz_id)
                    if ev_biz:
                        candidate_biz_ids.add(str(ev_biz))
                        biz_ip_fields.add(HostManager.biz_ip_key(ev_biz, ip_with_cloud_id[0], ip_with_cloud_id[1]))
                        if str(ip_with_cloud_id[1]).strip() == "90000001":
                            biz_ip_fields.add(HostManager.biz_ip_key(ev_biz, ip_with_cloud_id[0], -1))
            elif event.target_type == EventTargetType.SERVICE:
                service_instance_ids.add(ServiceInstanceManager.key_to_internal_value(event.target))

        self.unassigned_hosts = HostManager.get_unassigned_snapshot(unassigned_targets)
        self.indexed_biz_ids = set()
        self.biz_ip_cache = {}
        if candidate_biz_ids:
            biz_list = list(candidate_biz_ids)
            pipeline = HostManager.cache.pipeline()
            for biz_id in biz_list:
                pipeline.hexists(HostManager.BIZ_IP_INDEX_KEY, biz_id)
            self.indexed_biz_ids = {biz_id for biz_id, exists in zip(biz_list, pipeline.execute()) if exists}
            if self.indexed_biz_ids and biz_ip_fields:
                field_list = list(biz_ip_fields)
                raw_id_lists = HostManager.cache.hmget(HostManager.BIZ_IP_CACHE_KEY, field_list)
                for idx, raw_val in enumerate(raw_id_lists):
                    if not raw_val:
                        continue
                    if isinstance(raw_val, bytes):
                        raw_val = raw_val.decode("utf-8")
                    try:
                        parsed_ids = json.loads(raw_val)
                    except Exception:
                        parsed_ids = []
                    self.biz_ip_cache[field_list[idx]] = parsed_ids
                    if len(parsed_ids) == 1:
                        hosts.add(str(parsed_ids[0]))

        self.ip_cache = HostIPManager.multi_get_with_dict(ips)
        self.service_instance_cache = ServiceInstanceManager.multi_get_with_dict(service_instance_ids)

        # 加上从 ip_cache 拿到的 IP 列表
        hosts |= {host for host in chain(*[ips for ips in self.ip_cache.values() if ips])}
        self.hosts_cache = HostManager.multi_get_with_dict(hosts)

    def get_host_by_ip(self, ip):
        keys = self.ip_cache.get(HostIPManager.key_to_internal_value(ip)) or []
        return list({self.hosts_cache[key] for key in keys if self.hosts_cache.get(key)})

    def get_host(self, ip, bk_cloud_id):
        key = HostManager.key_to_internal_value(ip, bk_cloud_id)
        return self.hosts_cache.get(key)

    def get_service_instance(self, service_instance_id):
        key = ServiceInstanceManager.key_to_internal_value(service_instance_id)
        return self.service_instance_cache.get(key)

    def enrich_event(self, event: Event):
        if event.is_dropped():
            return event

        target_type = event.target_type

        if target_type == EventTargetType.HOST:
            return self.enrich_host(event)

        if target_type == EventTargetType.SERVICE:
            return self.enrich_service(event)

        if target_type == EventTargetType.TOPO:
            return self.enrich_topo(event)

        if not event.bk_biz_id:
            event.drop()

        return event

    def enrich_host(self, event: Event):
        if not event.target:
            return event

        ip_with_cloud_id = []
        # 尝试解析bk_host_id
        try:
            bk_host_id = int(event.target)
        except ValueError:
            bk_host_id = 0
            ip_with_cloud_id = event.target.split("|")

        cm_biz_id = HostManager.positive_cmdb_biz_id(event.bk_biz_id)
        if bk_host_id:
            host = self.hosts_cache.get(str(bk_host_id)) or HostManager.get_by_id(bk_host_id)
            if host and cm_biz_id and getattr(host, "bk_biz_id", None) is not None and int(host.bk_biz_id) != cm_biz_id:
                host = None
            if not host:
                ip = ""
                bk_cloud_id = 0
            else:
                ip = host.bk_host_innerip
                bk_cloud_id = host.bk_cloud_id
        elif len(ip_with_cloud_id) == 1:
            # 没有提供云区域ID的情况下，使用 IP 进行模糊匹配
            ip = ip_with_cloud_id[0]
            bk_cloud_id = 0
            host = None
            matched_host_ids = set()
            for h in self.get_host_by_ip(ip):
                if cm_biz_id and getattr(h, "bk_biz_id", None) is not None and int(h.bk_biz_id) != cm_biz_id:
                    continue
                # 1. 如果提供了业务ID，且主机的业务ID跟事件提供的业务ID相同，则匹配成功
                # 2. 如果没有提供业务ID，则直接匹配成功
                h_id = getattr(h, "bk_host_id", None)
                if host and (h_id is None or h_id not in matched_host_ids):
                    # 如果已经有一台机器匹配过了，那么就发生冲突，清洗失败
                    logger.warning(
                        "[enrich_host] host(%s) conflict, multiple cloud regions exist for this IP", event.target
                    )
                    event.drop()
                    return event
                host = h
                if h_id is not None:
                    matched_host_ids.add(h_id)
            if cm_biz_id and str(cm_biz_id) in self.indexed_biz_ids:
                for cand_cloud in (0, -1, 90000001, "other"):
                    c_ids = self.biz_ip_cache.get(HostManager.biz_ip_key(cm_biz_id, ip, cand_cloud), [])
                    if len(c_ids) > 1:
                        logger.warning(
                            "[enrich_host] host(%s) conflict, multiple hosts exist in biz(%s)", event.target, cm_biz_id
                        )
                        event.drop()
                        return event
                    if len(c_ids) == 1:
                        cand_obj = self.hosts_cache.get(str(c_ids[0]))
                        cloud = cand_obj.bk_cloud_id if cand_cloud == "other" and cand_obj else cand_cloud
                        if HostManager.matches_biz_address(cand_obj, cm_biz_id, ip, cloud):
                            if host and c_ids[0] not in matched_host_ids:
                                logger.warning(
                                    "[enrich_host] host(%s) conflict, multiple cloud regions exist for this IP",
                                    event.target,
                                )
                                event.drop()
                                return event
                            host = cand_obj
                            matched_host_ids.add(c_ids[0])
            if host and getattr(host, "bk_cloud_id", None) is not None:
                bk_cloud_id = host.bk_cloud_id
            event.set("target", f"{ip}|{bk_cloud_id}")
        else:
            # 存在IP和云区域
            ip = ip_with_cloud_id[0]
            bk_cloud_id = ip_with_cloud_id[1]
            biz_id = cm_biz_id

            if not biz_id and bk_cloud_id.strip() in ("-1", "90000001"):
                host = self.unassigned_hosts.get((ip, bk_cloud_id))
            elif biz_id and str(biz_id) in self.indexed_biz_ids:
                host = None
                cloud = bk_cloud_id
                ids = self.biz_ip_cache.get(HostManager.biz_ip_key(biz_id, ip, cloud))
                if ids is None and str(cloud).strip() == "90000001":
                    cloud = -1
                    ids = self.biz_ip_cache.get(HostManager.biz_ip_key(biz_id, ip, cloud))
                if ids and len(ids) == 1:
                    candidate = self.hosts_cache.get(str(ids[0]))
                    if HostManager.matches_biz_address(candidate, biz_id, ip, cloud):
                        host = candidate
            else:
                host = self.get_host(ip, bk_cloud_id)
                if (
                    host
                    and biz_id
                    and biz_id > 0
                    and getattr(host, "bk_biz_id", None) is not None
                    and int(host.bk_biz_id) != biz_id
                ):
                    host = None
                if not host and biz_id and biz_id > 0 and str(bk_cloud_id).strip() == "90000001":
                    candidate = self.get_host(ip, -1)
                    if candidate and (
                        getattr(candidate, "bk_biz_id", None) is None or int(candidate.bk_biz_id) == biz_id
                    ):
                        host = candidate

        # 主机信息找不到
        if not host:
            if event.bk_biz_id is None:
                # 如果事件也没有提供业务，则丢弃
                logger.warning("[enrich_host] biz is empty for host target(%s)", event.target)
                event.drop()
                return event

            event.set("ip", ip)
            event.set("bk_cloud_id", bk_cloud_id)
            event.set("bk_host_id", bk_host_id)
            return event

        # 丰富主机信息
        if event.bk_biz_id is None:
            # 优先取事件提供的业务ID，没有才使用主机的
            event.set("bk_biz_id", host.bk_biz_id)

        event.set("bk_host_id", host.bk_host_id)
        event.set("ip", host.bk_host_innerip)
        event.set("ipv6", getattr(host, "bk_host_innerip_v6", ""))
        event.set("bk_cloud_id", host.bk_cloud_id)
        event.set("bk_topo_node", list({node.id for node in chain(*list(host.topo_link.values()))}))
        return event

    def enrich_service(self, event: Event):
        instance = self.get_service_instance(event.target)

        if not instance:
            if event.bk_biz_id is None:
                logger.warning("[enrich_service] biz is empty for service target(%s)", event.target)
                event.drop()
                return event

            event.set("bk_service_instance_id", event.target)
            return event

        if event.bk_biz_id is None:
            # 优先取事件提供的业务ID，没有才使用主机的
            event.set("bk_biz_id", instance.bk_biz_id)
        event.set("target", instance.service_instance_id)
        event.set("bk_service_instance_id", instance.service_instance_id)
        event.set("bk_host_id", instance.bk_host_id)
        event.set("ip", instance.ip)
        event.set("bk_cloud_id", instance.bk_cloud_id)
        event.set("bk_topo_node", list({node.id for node in chain(*list(instance.topo_link.values()))}))
        return event

    def enrich_topo(self, event: Event):
        bk_obj_and_inst = event.target.split("|")

        if len(bk_obj_and_inst) != 2:
            logger.warning("[enrich_topo] topo target(%s) is not a valid topo node", event.target)
            event.drop()
            return event

        # TODO: 补全完成拓扑链
        event.set("bk_topo_node", [event.target])

        if event.bk_biz_id is None:
            logger.warning("[enrich_topo] biz is empty for topo target(%s)", event.target)
            event.drop()
            return event

        return event

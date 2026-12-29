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
import uuid
from collections import defaultdict
from contextlib import contextmanager
from copy import copy
from typing import Dict, List, Optional, Set

from django.conf import settings

from alarm_backends.core.cache.cmdb.base import CMDBCacheManager, RefreshByBizMixin
from api.cmdb.define import Host, TopoTree
from bkmonitor.utils.local import local
from core.drf_resource import api

setattr(local, "host_cache", {})


class HostAgentIDManager(RefreshByBizMixin, CMDBCacheManager):
    """
    CMDB 主机Agent缓存
    """

    type = "agent_id"
    CACHE_KEY = "{prefix}.cmdb.agent_id".format(prefix=CMDBCacheManager.CACHE_KEY_PREFIX)

    @classmethod
    def key_to_internal_value(cls, bk_host_id):
        return "{}".format(bk_host_id)

    @classmethod
    def get(cls, bk_agent_id):
        """
        :rtype: str
        """
        return super(HostAgentIDManager, cls).get(bk_agent_id)

    @classmethod
    def deserialize(cls, string):
        if string and string[0] in "0123456789":
            return int(string)
        else:
            return super().deserialize(string)

    @classmethod
    def refresh_by_biz(cls, bk_biz_id):
        hosts: List[Host] = api.cmdb.get_host_by_topo_node(bk_biz_id=bk_biz_id)
        return {cls.key_to_internal_value(host.bk_agent_id): host.bk_host_id for host in hosts if host.bk_agent_id}


class HostIPManager(CMDBCacheManager):
    """
    CMDB 主机IP 缓存
    """

    type = "host_ip"
    CACHE_KEY = "{prefix}.cmdb.host_ip".format(prefix=CMDBCacheManager.CACHE_KEY_PREFIX)

    @classmethod
    def serialize(cls, obj):
        return json.dumps(obj or [])

    @classmethod
    def deserialize(cls, string):
        if not string:
            return []
        return json.loads(string)

    @classmethod
    def key_to_internal_value(cls, ip):
        return "{}".format(ip)

    @classmethod
    def get(cls, ip):
        return super(HostIPManager, cls).get(ip)

    @classmethod
    def to_kv(cls, host_keys: Optional[List[str]] = None) -> Dict[str, List[str]]:
        host_keys_gby_ip: Dict[str, Set[str]] = defaultdict(set)
        if host_keys is None:
            host_keys = HostManager.keys()

        for host_key in host_keys:
            if not host_key:
                continue

            ip_or_host_id = host_key.split("|")[0]

            if not ip_or_host_id:
                continue

            host_keys_gby_ip[ip_or_host_id].add(host_key)

        return {ip: list(partial_host_keys) for ip, partial_host_keys in host_keys_gby_ip.items()}

    @classmethod
    def refresh(cls, host_keys: List[str] = None):
        """
        刷新缓存
        """
        cls.logger.info("refresh host ip data started.")

        # IP对应的可选云区域列表
        # {
        #   "127.0.0.1": ["127.0.0.1|0", "127.0.0.1|1"],
        #   "127.0.0.2": ["127.0.0.2|0"]
        # }

        ip_mapping = cls.to_kv()

        old_keys = cls.cache.hkeys(cls.CACHE_KEY)
        deleted_keys = set(old_keys) - set(ip_mapping.keys())
        if deleted_keys:
            cls.cache.hdel(cls.CACHE_KEY, *deleted_keys)

        if ip_mapping:
            ip_result = {}
            for index, ip in enumerate(ip_mapping):
                ip_result[ip] = json.dumps(ip_mapping[ip])
                if index % 1000 == 0:
                    cls.cache.hmset(cls.CACHE_KEY, ip_result)
                    ip_result = {}

            if ip_result:
                cls.cache.hmset(cls.CACHE_KEY, ip_result)

        cls.cache.expire(cls.CACHE_KEY, cls.CACHE_TIMEOUT)

        cls.logger.info(
            "cache_key({}) refresh CMDB data finished, amount: updated: {}, removed: {}".format(
                cls.CACHE_KEY, len(ip_mapping), len(deleted_keys)
            )
        )


class HostManager(RefreshByBizMixin, CMDBCacheManager):
    """
    CMDB 主机缓存
    """

    type = "host"
    CACHE_KEY = "{prefix}.cmdb.host".format(prefix=CMDBCacheManager.CACHE_KEY_PREFIX)
    BIZ_IP_CACHE_KEY = "{}.biz_ip".format(CACHE_KEY)
    BIZ_IP_GENERATION = "__generation__"
    BIZ_IP_INDEX_KEY = "{}.biz_ip.biz".format(CACHE_KEY)
    ObjectClass = Host
    GLOBAL_IP_KEY = "{{{}}}.global_ip".format(CACHE_KEY)

    @staticmethod
    def positive_cmdb_biz_id(bk_biz_id):
        if bk_biz_id is None or isinstance(bk_biz_id, bool):
            return None
        try:
            biz_int = int(bk_biz_id)
        except (TypeError, ValueError):
            return None
        return biz_int if biz_int > 0 else None

    @classmethod
    def _chunked_hdel(cls, key_name, fields, chunk_size=1000):
        field_list = list(fields)
        for offset in range(0, len(field_list), chunk_size):
            batch = field_list[offset : offset + chunk_size]
            if batch:
                cls.cache.hdel(key_name, *batch)

    @classmethod
    def _get_local_host_cache(cls):
        cache_dict = getattr(local, "host_cache", None)
        if not isinstance(cache_dict, dict):
            cache_dict = {}
            setattr(local, "host_cache", cache_dict)
        return cache_dict

    @classmethod
    def key_to_internal_value(cls, ip, bk_cloud_id=0):
        return "{}|{}".format(ip, bk_cloud_id)

    @classmethod
    def biz_ip_key(cls, bk_biz_id, ip, bk_cloud_id=0):
        from api.cmdb.default import _canonical_host_ip

        canon_ip = _canonical_host_ip(ip)
        cloud_str = str(bk_cloud_id).strip() if bk_cloud_id is not None else "0"
        return "{}|{}|{}".format(int(bk_biz_id), canon_ip or str(ip or "").strip(), cloud_str)

    @classmethod
    def _get_global(cls, ip, bk_cloud_id=0, using_mem=False, using_api=False):
        if not (using_mem or using_api):
            return super(HostManager, cls).get(ip, bk_cloud_id)

        host_key = cls.key_to_internal_value(ip, bk_cloud_id)
        host_cache = cls._get_local_host_cache() if using_mem else None

        if using_mem:
            # 如果使用本地内存，那么在逻辑结束后，需要调用clear_mem_cache函数清理
            host = host_cache.get(host_key, None)
            if host is not None:
                return host

        host = super(HostManager, cls).get(ip, bk_cloud_id)
        if host is None and using_api:
            # 打印日志以便查看穿透请求情况
            cls.logger.info("[HostManager] get host(%s) by api start", host_key)
            try:
                host_page = api.cmdb.get_host_without_biz_v2(ips=[ip], bk_cloud_id=[bk_cloud_id], limit=1)
                host = Host(host_page["hosts"][0])
                cls.fill_attr_to_hosts(host.bk_biz_id, [host])
            except IndexError:
                cls.logger.info("[HostManager] get host(%s) by api failed: empty data", host_key)
            except Exception as e:  # noqa
                cls.logger.info("[HostManager] get host(%s) by api failed: err -> %s", host_key, str(e))

        if using_mem and host:
            host_cache[host_key] = host
        return host

    @classmethod
    def get(cls, ip, bk_cloud_id=0, using_mem=False, using_api=False, bk_biz_id=None, on_pending=None):
        """
        :rtype: Host
        """
        if bk_biz_id is not None:
            return cls.get_by_biz_ip(
                bk_biz_id=bk_biz_id,
                ip=ip,
                bk_cloud_id=bk_cloud_id,
                using_mem=using_mem,
                using_api=using_api,
                on_pending=on_pending,
            )
        return cls._get_global(ip=ip, bk_cloud_id=bk_cloud_id, using_mem=using_mem, using_api=using_api)

    @classmethod
    def matches_biz_address(cls, host, biz_id, ip, cloud_id):
        """主机对象先于地址索引刷新，使用索引命中结果前校验当前归属。"""
        from api.cmdb.default import _canonical_host_ip, host_inner_addresses

        if not host or cls.positive_cmdb_biz_id(host.bk_biz_id) != biz_id:
            return False
        if str(host.bk_cloud_id) != str(cloud_id).strip():
            return False
        canon_ip = _canonical_host_ip(ip)
        return bool(canon_ip) and any(_canonical_host_ip(addr) == canon_ip for addr in host_inner_addresses(host))

    @staticmethod
    @contextmanager
    def target_resolution_batch():
        """同批上报的静态策略与动态排除共享主机解析结果，包含未命中。"""
        previous = getattr(local, "target_hosts", None)
        previous_conditions = getattr(local, "target_conditions", None)
        local.target_hosts = {}
        local.target_conditions = {}
        try:
            yield
        finally:
            local.target_hosts = previous
            local.target_conditions = previous_conditions

    _PENDING = object()

    @staticmethod
    def _biz_ready_field(biz_id):
        return f"__complete__|{biz_id}"

    @classmethod
    def load_biz_ip_candidates(cls, fields):
        """批量返回已就绪业务、重建中业务、地址对应的主机 ID 列表。旧版业务仅允许原区精确匹配。"""
        from api.cmdb.default import is_unassigned_cloud_id

        if not fields:
            return set(), set(), {}
        fields = list(fields)
        addresses = [field.split("|", 2) for field in fields]
        businesses = list({biz for biz, _, _ in addresses})
        if len(businesses) == 1:
            biz = businesses[0]
            indexed = {biz} if cls.cache.hexists(cls.BIZ_IP_INDEX_KEY, biz) else set()
        else:
            pipeline = cls.cache.pipeline()
            for biz in businesses:
                pipeline.hexists(cls.BIZ_IP_INDEX_KEY, biz)
            indexed = {biz for biz, exists in zip(businesses, pipeline.execute()) if exists}

        # 地址表会独立过期。版本、业务完成标记和候选必须来自同一次读取。
        markers = [cls._biz_ready_field(biz) for biz in businesses]
        generation, *rows = cls.cache.hmget(cls.BIZ_IP_CACHE_KEY, [cls.BIZ_IP_GENERATION] + markers + fields)
        marks = dict(zip(businesses, rows))
        ready = {biz for biz in indexed if generation and marks[biz] == generation}
        # 索引清单也可能单独过期。只要还有新版标记，就不能退化为旧版单地址查询。
        values = rows[len(businesses) :]
        observed = {biz for (biz, _, _), raw in zip(addresses, values) if raw is not None}
        pending = (indexed | observed | {biz for biz, mark in marks.items() if mark is not None}) - ready
        candidates = {}
        legacy = {}
        for field, (biz, ip, cloud), raw in zip(fields, addresses, values):
            if biz in pending:
                continue
            # 回滚后各区都可能新增主机，未分配区还需防止同址替换或新增冲突被旧索引掩盖。
            if cloud != "other" and (raw is None or is_unassigned_cloud_id(cloud)):
                legacy[field] = (cls.key_to_internal_value(ip, cloud), biz, ip, cloud)
            if raw is not None:
                try:
                    ids = json.loads(raw)
                except (TypeError, ValueError):
                    ids = None
                # 保留损坏字段，阻止按缺失字段回退。
                candidates[field] = ids if isinstance(ids, list) else []

        if legacy:
            candidates.update(cls._legacy_address_candidates(legacy, candidates))
        return ready, pending, candidates

    @classmethod
    def _legacy_address_candidates(cls, legacy, indexed):
        hosts = cls.multi_get_with_dict({value[0] for value in legacy.values()})
        candidates = {}
        matches = defaultdict(list)
        for field, (key, biz, ip, cloud) in legacy.items():
            host = hosts.get(key)
            if field in indexed and (not indexed[field] or getattr(host, "_has_biz_ip_index", False)):
                continue
            if not host or not host.bk_host_id:
                continue
            if cls.matches_biz_address(host, int(biz), ip, cloud):
                matches[biz].append((field, key, host.bk_host_id))
            elif str(host.bk_biz_id) != biz and not getattr(host, "_has_biz_ip_index", False):
                # 全局原始键可能被其他业务最后写入。只查目标业务清单，绝不沿用外业务的 ID。
                matches[biz].append((field, key, None))

        if not matches:
            return candidates
        businesses = list(matches)
        memberships = cls.cache.hmget(cls.get_biz_cache_key(), businesses)
        for biz, raw in zip(businesses, memberships):
            try:
                members = json.loads(raw) if raw else None
            except (TypeError, ValueError):
                members = None
            candidates.update(cls._legacy_members(biz, members, matches[biz]))
        return candidates

    @classmethod
    def _legacy_members(cls, biz, members, matches):
        """旧版 to_kv 按地址、ID 顺序插入。重复地址覆盖原值，但不会移动原键。"""
        fields = {key: field for field, key, _ in matches}
        pending = dict.fromkeys(fields.values(), [])
        if not isinstance(members, list):
            return pending
        # X,11,Y,12,13 中，13 可能是 X 也可能是 Y 的同址主机。查 X 只需核实 11 和 13。
        first = {}
        extra = []
        address = None
        for key in members:
            if not isinstance(key, str):
                return pending
            if key.isdigit():
                if address is None:
                    extra.append(key)
                elif address in fields:
                    first[address] = key
                address = None
            elif address is not None or "|" not in key:
                return pending
            else:
                address = key
        if address is not None:
            return pending
        if not first:
            return {}
        if not extra:
            return {
                field: [int(first[key])] if hid is None or first[key] == str(hid) else []
                for field, key, hid in matches
                if key in first
            }

        candidates = defaultdict(list)
        ids = list(first.values()) + extra
        for offset in range(0, len(ids), 500):
            batch = ids[offset : offset + 500]
            for host_id, host in zip(batch, cls.multi_get(batch)):
                if not host or str(host.bk_biz_id) != biz or str(host.bk_host_id) != host_id:
                    return pending
                key = cls.key_to_internal_value(host.bk_host_innerip, host.bk_cloud_id)
                if key in first:
                    candidates[fields[key]].append(host.bk_host_id)
        return {fields[key]: candidates[fields[key]] for key in first}

    @classmethod
    def resolve_unassigned_targets(cls, bk_biz_id, addresses):
        """按地址返回唯一主机。未就绪的地址映射到 None，已确认无唯一候选的地址不返回。"""
        if not addresses:
            return {}
        try:
            biz_id = int(bk_biz_id)
        except (TypeError, ValueError):
            return {}
        if not biz_id or isinstance(bk_biz_id, bool):
            return {}
        batch = getattr(local, "target_hosts", None)
        cache = batch.setdefault(biz_id, {}) if batch is not None else {}
        if biz_id < 0:
            # 非业务空间没有独立的 CMDB 索引，只用完整全局快照中的唯一候选。
            missing = set(addresses) - cache.keys()
            if missing:
                resolved = cls.get_unassigned_snapshot(missing, pending=cls._PENDING)
                cache.update((key, resolved.get(key)) for key in missing)
        else:
            cls._resolve_biz_targets(biz_id, addresses, cache)
        return {key: None if cache[key] is cls._PENDING else cache[key] for key in addresses if cache.get(key)}

    @classmethod
    def _resolve_biz_targets(cls, biz_id, addresses, cache):
        from api.cmdb.default import LEGACY_UNASSIGNED_CLOUD_ID, UNASSIGNED_CLOUD_ID

        missing_ips = {ip for ip, cloud in addresses if (ip, cloud) not in cache}
        legacy, current = str(LEGACY_UNASSIGNED_CLOUD_ID), str(UNASSIGNED_CLOUD_ID)
        # 同一次 HMGET 读取新旧索引，避免原区和回退区来自不同刷新时刻。
        fields = [(ip, cloud) for ip in missing_ips for cloud in (legacy, current)]
        if not fields:
            return
        keys = [cls.biz_ip_key(biz_id, ip, cloud) for ip, cloud in fields]
        ready, _, rows = cls.load_biz_ip_candidates(keys)
        candidates = {}
        for address, key in zip(fields, keys):
            ids = rows.get(key)
            if ids is None:
                if str(biz_id) not in ready:
                    candidates[address] = cls._PENDING
            elif not ids:
                candidates[address] = cls._PENDING
            else:
                candidates[address] = str(ids[0]) if len(ids) == 1 else None
        hosts = cls.multi_get_with_dict({hid for hid in candidates.values() if isinstance(hid, str)})
        for ip, cloud in fields:
            hid = candidates.get((ip, cloud))
            host = hosts.get(hid)
            # 主机对象先于索引更新，回读不一致时仅暂缓该地址，仍禁止跨区回退。
            if hid and not cls.matches_biz_address(host, biz_id, ip, cloud):
                host = cls._PENDING
            cache[(ip, cloud)] = host
        for ip in missing_ips:
            if (ip, legacy) not in candidates:
                cache[(ip, legacy)] = cache[(ip, current)]

    @classmethod
    def get_by_biz_ip(cls, bk_biz_id, ip, bk_cloud_id=0, using_mem=False, using_api=False, on_pending=None):
        """
        按业务隔离查询主机。缓存回退到 -1 前，必须通过完整索引确认原区不存在。
        """
        from api.cmdb.default import (
            LEGACY_UNASSIGNED_CLOUD_ID,
            UNASSIGNED_CLOUD_ID,
            _canonical_host_ip,
            is_unassigned_cloud_id,
        )

        ip_str = str(ip or "").strip()
        canon_ip = _canonical_host_ip(ip_str)
        if not canon_ip or bk_biz_id is None:
            return None

        try:
            biz_id = int(bk_biz_id)
        except (TypeError, ValueError):
            return cls._get_global(ip=ip_str, bk_cloud_id=bk_cloud_id, using_mem=using_mem, using_api=using_api)

        if biz_id <= 0:
            if is_unassigned_cloud_id(bk_cloud_id):
                return cls.get_global_unique(ip_str, bk_cloud_id, using_mem=using_mem)
            return cls._get_global(ip=ip_str, bk_cloud_id=bk_cloud_id, using_mem=using_mem, using_api=using_api)

        cloud_norm = str(bk_cloud_id).strip() if bk_cloud_id is not None else "0"
        mem_key = "biz|{}|{}|{}".format(biz_id, canon_ip, cloud_norm)
        host_cache = cls._get_local_host_cache() if using_mem else None
        if using_mem:
            cached = host_cache.get(mem_key, None)
            if cached is not None:
                return cached

        key = cls.biz_ip_key(biz_id, canon_ip, cloud_norm)
        keys = [key]
        if cloud_norm == str(LEGACY_UNASSIGNED_CLOUD_ID):
            keys.append(cls.biz_ip_key(biz_id, canon_ip, UNASSIGNED_CLOUD_ID))
        ready, pending, candidates = cls.load_biz_ip_candidates(keys)
        if str(biz_id) in pending:
            return on_pending
        if key not in candidates and len(keys) == 2 and str(biz_id) in ready:
            key, cloud_norm = keys[1], str(UNASSIGNED_CLOUD_ID)
        ids = candidates.get(key)
        host = None
        if ids is not None:
            if not ids:
                return on_pending
            if len(ids) != 1:
                return None
            host = cls.get_by_id(ids[0], using_mem=using_mem)
            if not cls.matches_biz_address(host, biz_id, canon_ip, cloud_norm):
                return on_pending

        if host is None and using_api:
            from api.cmdb.default import get_host_by_ip_compat

            try:
                cloud_int = int(bk_cloud_id)
                hosts = get_host_by_ip_compat(
                    bk_biz_id=biz_id,
                    ips=[{"ip": ip_str, "bk_cloud_id": cloud_int}],
                )
                if len(hosts) == 1:
                    host = hosts[0]
                    cls.fill_attr_to_hosts(biz_id, [host])
            except Exception as e:  # noqa
                cls.logger.info(
                    "[HostManager] get host(%s|%s) in biz(%s) by api failed: err -> %s",
                    ip_str,
                    bk_cloud_id,
                    biz_id,
                    str(e),
                )

        if using_mem and host is not None:
            host_cache[mem_key] = host
        return host

    @classmethod
    def get_global_unique(cls, ip, bk_cloud_id=0, using_mem=False, allow_legacy=False):
        """未分配区通过单次 HMGET 读取同一轮完整快照，普通区按需查业务索引。"""
        from api.cmdb.default import _canonical_host_ip, is_unassigned_cloud_id

        canon_ip = _canonical_host_ip(ip)
        if not canon_ip:
            return None
        cloud = str(bk_cloud_id).strip() if bk_cloud_id is not None else "0"
        if not is_unassigned_cloud_id(cloud):
            # 普通区不复制全量快照，保留显式调用时的跨业务唯一性检查。
            biz_ids = cls.cache.hkeys(cls.BIZ_IP_INDEX_KEY)
            if not biz_ids or not cls.cache.exists(cls.GLOBAL_IP_KEY):
                return None
            fields = [cls.biz_ip_key(biz, canon_ip, cloud) for biz in biz_ids]
            ready, _, candidates = cls.load_biz_ip_candidates(fields)
            if len(ready) != len(biz_ids) or len(candidates) != 1:
                return None
            field, ids = next(iter(candidates.items()))
            if len(ids) != 1:
                return None
            biz_id = int(field.split("|", 1)[0])
            host = cls.get_by_id(ids[0], using_mem=using_mem)
            return host if cls.matches_biz_address(host, biz_id, canon_ip, cloud) else None

        target = (canon_ip, cloud)
        host = cls.get_unassigned_snapshot([target], pending=cls._PENDING).get(target)
        if not allow_legacy:
            return None if host is cls._PENDING else host
        return cls._legacy_event_host(canon_ip, cloud, host)

    @classmethod
    def _legacy_event_host(cls, ip, cloud, snapshot):
        """旧写端没有全局快照。仅对原区精确命中的 GSE 事件核验全平台唯一性。"""
        key = cls.key_to_internal_value(ip, cloud)
        raw = cls.cache.hget(cls.CACHE_KEY, key)
        host = cls.deserialize(raw) if raw else None
        fallback = None if snapshot is cls._PENDING else snapshot
        if not host or getattr(host, "_has_biz_ip_index", False):
            return fallback
        biz = cls.positive_cmdb_biz_id(host.bk_biz_id)
        if not biz or not host.bk_host_id or not cls.matches_biz_address(host, biz, ip, cloud):
            return fallback
        if snapshot is not cls._PENDING:
            # 已发布的空快照和明确歧义不能降级。仅兼容旧写端接管已建立索引的业务。
            if not cls.cache.hexists(cls.BIZ_IP_INDEX_KEY, str(biz)):
                return snapshot
            if snapshot is None and cls.cache.hexists(cls.GLOBAL_IP_KEY, key):
                return None
        page = api.cmdb.get_host_without_biz_v2(ips=[ip], bk_cloud_ids=[int(cloud)], limit=2)
        if page["count"] != 1 or len(page["hosts"]) != 1:
            return None
        current = page["hosts"][0]
        if (
            str(current["bk_host_id"]) != str(host.bk_host_id)
            or int(current["bk_biz_id"]) != biz
            or str(current["bk_cloud_id"]) != cloud
        ):
            return None
        bound = cls.get_by_id(host.bk_host_id)
        if cls.matches_biz_address(bound, biz, ip, cloud) and str(bound.bk_host_id) == str(host.bk_host_id):
            return bound
        return None

    @classmethod
    def get_unassigned_snapshot(cls, targets, pending=None):
        """同一批事件只读一次完整快照。原区有歧义（空串）时拒绝回退。"""
        from api.cmdb.default import (
            LEGACY_UNASSIGNED_CLOUD_ID,
            UNASSIGNED_CLOUD_ID,
            _canonical_host_ip,
        )

        lookups = {}
        fields = set()
        for ip, cloud in targets:
            canon = _canonical_host_ip(ip)
            if not canon:
                continue
            keys = [cls.key_to_internal_value(canon, str(cloud).strip())]
            if str(cloud).strip() == str(LEGACY_UNASSIGNED_CLOUD_ID):
                keys.append(cls.key_to_internal_value(canon, UNASSIGNED_CLOUD_ID))
            lookups[(ip, cloud)] = keys
            fields.update(keys)
        if not fields:
            return {}
        fields = list(fields)
        ready, *rows = cls.cache.hmget(cls.GLOBAL_IP_KEY, ["__complete__"] + fields)
        if not ready:
            return dict.fromkeys(lookups, pending) if pending is not None else {}
        values = dict(zip(fields, rows))
        result = {}
        for target, keys in lookups.items():
            raw = next((values[k] for k in keys if values[k] is not None), None)
            if raw:
                result[target] = cls.deserialize(raw)
        return result

    @classmethod
    def _publish_global_snapshot(cls, snapshot):
        # 临时键与正式键使用同一 Redis hash tag。空快照也要替换上一轮数据。
        staging_key = "{}.{}".format(cls.GLOBAL_IP_KEY, uuid.uuid4().hex)
        try:
            cls.cache.hset(staging_key, "__complete__", "1")
            cls.cache.expire(staging_key, cls.CACHE_TIMEOUT)
            batch = {}
            for field, value in snapshot.items():
                batch[field] = value
                if len(batch) == 1000:
                    cls.cache.hmset(staging_key, batch)
                    batch = {}
            if batch:
                cls.cache.hmset(staging_key, batch)
            cls.cache.rename(staging_key, cls.GLOBAL_IP_KEY)
        except Exception:
            cls.cache.delete(staging_key)
            raise

    @classmethod
    def _sync_biz_ip_cache(cls, bk_biz_id, objs_dict, snapshot=None):
        from api.cmdb.default import (
            _canonical_host_ip,
            host_inner_addresses,
            is_unassigned_cloud_id,
        )

        biz_str = str(int(bk_biz_id))
        grouped_ids: Dict[str, Set[int]] = defaultdict(set)
        seen_host_ids = set()
        for host in (objs_dict or {}).values():
            if not host or not host.bk_host_id or host.bk_host_id in seen_host_ids:
                continue
            seen_host_ids.add(host.bk_host_id)
            addresses = {_canonical_host_ip(addr) for addr in host_inner_addresses(host)}
            addresses.discard("")
            for canon in addresses:
                grouped_ids[cls.biz_ip_key(bk_biz_id, canon, host.bk_cloud_id)].add(int(host.bk_host_id))
                # 裸 IP 查询需要覆盖任意普通管控区的副地址，多区共用一个候选集合。
                if str(host.bk_cloud_id) not in ("0", "-1", "90000001"):
                    grouped_ids[cls.biz_ip_key(bk_biz_id, canon, "other")].add(int(host.bk_host_id))
            if snapshot is None or not addresses or not is_unassigned_cloud_id(host.bk_cloud_id):
                continue
            # 未分配区连同主机信息一起冻结，避免按 ID 读到刷新中的其他业务数据。
            value = cls.serialize(host)
            for canon in addresses:
                field = cls.key_to_internal_value(canon, host.bk_cloud_id)
                snapshot[field] = "" if field in snapshot else value

        old_raw = cls.cache.hget(cls.BIZ_IP_INDEX_KEY, biz_str)
        if isinstance(old_raw, bytes):
            old_raw = old_raw.decode("utf-8")
        old_fields = set(json.loads(old_raw)) if old_raw else set()
        stale_fields = old_fields - set(grouped_ids.keys())
        # 地址表被驱逐后重新生成版本。若写入中途整表丢失，旧版本的完成标记不能让空表生效。
        generation = cls.cache.hget(cls.BIZ_IP_CACHE_KEY, cls.BIZ_IP_GENERATION)
        if not generation:
            cls.cache.hsetnx(cls.BIZ_IP_CACHE_KEY, cls.BIZ_IP_GENERATION, uuid.uuid4().hex)
            generation = cls.cache.hget(cls.BIZ_IP_CACHE_KEY, cls.BIZ_IP_GENERATION)
            cls.cache.expire(cls.BIZ_IP_CACHE_KEY, cls.CACHE_TIMEOUT)
        if grouped_ids:
            batch = {}
            for index, (field, host_ids) in enumerate(grouped_ids.items()):
                batch[field] = json.dumps(sorted(host_ids))
                if (index + 1) % 1000 == 0:
                    cls.cache.hmset(cls.BIZ_IP_CACHE_KEY, batch)
                    batch = {}
            if batch:
                cls.cache.hmset(cls.BIZ_IP_CACHE_KEY, batch)

        # 先补齐所有新区候选再删旧区，否则中途失败会把旧区查询误导到新区同址主机。
        if stale_fields:
            cls._chunked_hdel(cls.BIZ_IP_CACHE_KEY, stale_fields)
        cls.cache.hset(cls.BIZ_IP_INDEX_KEY, biz_str, json.dumps(list(grouped_ids.keys())))
        cls.cache.expire(cls.BIZ_IP_INDEX_KEY, cls.CACHE_TIMEOUT)
        # 与地址字段同生存期，空业务也发布完成标记。
        cls.cache.hset(cls.BIZ_IP_CACHE_KEY, cls._biz_ready_field(biz_str), generation or "")
        cls.cache.expire(cls.BIZ_IP_CACHE_KEY, cls.CACHE_TIMEOUT)

    @classmethod
    def cache_by_biz(cls, bk_biz_id: str, objs_dict: dict, force: bool = False, snapshot=None) -> None:
        if not force and not cls.can_cache(bk_biz_id):
            return
        from api.cmdb.default import is_unassigned_cloud_id

        # 标记新版写入的原区地址对象。旧进程接管后会自然覆盖此标记，避免常态逐条读取大业务清单。
        primary = objs_dict.copy()
        for key, host in objs_dict.items():
            if "|" in key and is_unassigned_cloud_id(host.bk_cloud_id):
                primary[key] = copy(host)
                primary[key]._has_biz_ip_index = True
        super(HostManager, cls).cache_by_biz(bk_biz_id, primary, force=True)
        cls._sync_biz_ip_cache(bk_biz_id, objs_dict, snapshot)

    @classmethod
    def refresh(cls):
        snapshot = {}
        complete = super(HostManager, cls).refresh(snapshot=snapshot)
        active_biz_ids = {
            b.decode("utf-8") if isinstance(b, bytes) else str(b)
            for b in (cls.cache.hkeys(cls.get_biz_cache_key()) or [])
        }
        indexed_map = cls.cache.hgetall(cls.BIZ_IP_INDEX_KEY) or {}
        removed_biz_ids = []
        valid_fields = {cls.BIZ_IP_GENERATION}
        for raw_biz, raw_fields in indexed_map.items():
            biz_str = raw_biz.decode("utf-8") if isinstance(raw_biz, bytes) else str(raw_biz)
            if isinstance(raw_fields, bytes):
                raw_fields = raw_fields.decode("utf-8")
            try:
                parsed_fields = json.loads(raw_fields) if raw_fields else []
            except (TypeError, ValueError):
                complete = False
                parsed_fields = []
            if biz_str not in active_biz_ids:
                removed_biz_ids.append(biz_str)
            else:
                valid_fields.update(parsed_fields)
                valid_fields.add(cls._biz_ready_field(biz_str))
        if removed_biz_ids:
            cls._chunked_hdel(cls.BIZ_IP_INDEX_KEY, removed_biz_ids)
        existing_fields = {
            f.decode("utf-8") if isinstance(f, bytes) else str(f) for f in (cls.cache.hkeys(cls.BIZ_IP_CACHE_KEY) or [])
        }
        orphan_fields = existing_fields - valid_fields
        if orphan_fields:
            cls._chunked_hdel(cls.BIZ_IP_CACHE_KEY, orphan_fields)
        if (
            complete
            and valid_fields <= existing_fields
            and len(active_biz_ids) == len(indexed_map) - len(removed_biz_ids)
        ):
            cls._publish_global_snapshot(snapshot)

    @classmethod
    def clear(cls):
        super(HostManager, cls).clear()
        cls.cache.delete(cls.BIZ_IP_CACHE_KEY, cls.BIZ_IP_INDEX_KEY, cls.GLOBAL_IP_KEY)
        cls._get_local_host_cache().clear()

    @classmethod
    def get_by_agent_id(cls, bk_agent_id):
        bk_host_id = HostAgentIDManager.get(bk_agent_id)
        if not bk_host_id:
            return None
        return cls.get_by_id(bk_host_id)

    @classmethod
    def get_bound_host(cls, bk_host_id, bk_biz_id, fallback_ip=None, bk_cloud_id=0):
        """只认告警原主机。容器告警允许补查刚纳管的主机，仍须核对主机 ID 和业务。"""
        from api.cmdb.default import is_unassigned_cloud_id

        biz_id = cls.positive_cmdb_biz_id(bk_biz_id)
        host = cls.get_by_id(bk_host_id)
        if host is None and fallback_ip:
            host = cls.get(
                fallback_ip,
                bk_cloud_id,
                using_api=True,
                bk_biz_id=biz_id if is_unassigned_cloud_id(bk_cloud_id) else None,
            )
        if not isinstance(host, Host) or str(host.bk_host_id) != str(bk_host_id):
            return None
        if biz_id and cls.positive_cmdb_biz_id(host.bk_biz_id) != biz_id:
            return None
        return host

    @classmethod
    def get_by_id(cls, bk_host_id, using_mem=False):
        """
        :rtype: Host
        """
        bk_host_id = str(bk_host_id)
        host_cache = cls._get_local_host_cache() if using_mem else None

        # 尝试从本地缓存中获取
        if using_mem:
            host = host_cache.get(bk_host_id, None)
            if host:
                return host

        # 尝试使用bk_host_id获取主机信息
        host = cls.cache.hget(cls.CACHE_KEY, bk_host_id)
        if host:
            host = cls.deserialize(host)

        # 本地缓存主机信息
        if using_mem:
            host_cache[bk_host_id] = host

        return host

    @classmethod
    def fill_attr_to_hosts(cls, bk_biz_id: int, hosts: List[Host], with_world_ids: bool = False):
        topo_tree: TopoTree = api.cmdb.get_topo_tree(bk_biz_id=bk_biz_id)
        topo_link_dict: Dict[str, List] = topo_tree.convert_to_topo_link()
        biz_sets: List = []
        if with_world_ids:
            biz_sets: List = api.cmdb.get_set(bk_biz_id=bk_biz_id)

        for host in hosts:
            host.topo_link = {}
            for module_id in host.bk_module_ids:
                key = "module|{}".format(module_id)
                host.topo_link[key] = topo_link_dict.get(key, [])
            host.bk_world_ids = []

            for biz_set in biz_sets:
                if biz_set.bk_inst_id in host.bk_set_ids and hasattr(biz_set, "bk_world_id"):
                    host.bk_world_ids.append(biz_set.bk_world_id)
            host.bk_world_id = host.bk_world_ids[0] if host.bk_world_ids else ""

    @classmethod
    def to_kv(cls, hosts: List[Host], contains_host_id_key: bool = False) -> Dict[str, Host]:
        host_key__obj_map: Dict[str, Host] = {}
        for host in hosts:
            host_key__obj_map[cls.key_to_internal_value(host.bk_host_innerip, host.bk_cloud_id)] = host
            if contains_host_id_key:
                host_key__obj_map[str(host.bk_host_id)] = host
        return host_key__obj_map

    @classmethod
    def refresh_by_biz(cls, bk_biz_id):
        hosts: List[Host] = api.cmdb.get_host_by_topo_node(bk_biz_id=bk_biz_id)

        cls.fill_attr_to_hosts(bk_biz_id, hosts, with_world_ids=True)

        return cls.to_kv(hosts, contains_host_id_key=True)


def main():
    if "host" in settings.DISABLE_ALARM_CMDB_CACHE_REFRESH:
        return
    HostManager.refresh()
    HostIPManager.refresh()
    HostAgentIDManager.refresh()

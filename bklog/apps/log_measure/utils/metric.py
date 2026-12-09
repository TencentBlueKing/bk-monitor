# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""
from collections import namedtuple

import arrow

from apps.api import TransferApi
from apps.log_databus.constants import STORAGE_CLUSTER_TYPE
from apps.log_esquery.utils.es_client import es_socket_ping, get_es_client
from apps.log_measure.exceptions import EsConnectFailException
from apps.log_search.models import Space
from apps.utils.cache import cache_one_hour
from apps.utils.db import array_chunk
from bk_monitor.utils.metric import Metric

SpaceInfo = namedtuple("SpaceInfo", ["bk_biz_id", "space_uid", "space_name"])
SPACE_QUERY_BATCH_SIZE = 1000
_MISSING = object()


class MetricUtils(object):
    _instance = None

    def __init__(self, collect_interval=300):
        self._biz_info = None
        self._space_info = None
        self._biz_name_cache = {}
        self._space_info_cache = {}
        # 上报时间
        self.collect_interval = collect_interval
        timestamp = int(arrow.now().timestamp())
        self.report_ts = timestamp
        if collect_interval:
            self.report_ts = timestamp // self.collect_interval * self.collect_interval

        # 集群信息按需加载，避免仅使用 report_ts 等轻量属性时触发外部接口查询
        self._cluster_infos = None
        self._cluster_clients = {}

    @property
    def biz_info(self):
        if self._biz_info is None:
            # 需经由 objects.all() 触发 SoftDeleteModelManager 的 is_deleted=False 过滤
            spaces = Space.objects.all().values("bk_biz_id", "space_name")
            biz_info = {}
            biz_name_cache = {}
            for space in spaces:
                bk_biz_id = space["bk_biz_id"]
                space_name = space["space_name"]
                biz_info[bk_biz_id] = {"bk_biz_id": bk_biz_id, "bk_biz_name": space_name}
                biz_name_cache[bk_biz_id] = space_name
            self._biz_info = biz_info
            self._biz_name_cache.update(biz_name_cache)
        return self._biz_info

    @property
    def space_info(self):
        if self._space_info is None:
            spaces = Space.objects.all().values("bk_biz_id", "space_uid", "space_name")
            space_info = {}
            space_info_cache = {}
            biz_name_cache = {}
            for space in spaces:
                info = SpaceInfo(
                    bk_biz_id=space["bk_biz_id"],
                    space_uid=space["space_uid"],
                    space_name=space["space_name"],
                )
                space_info[info.space_uid] = info
                space_info_cache[info.space_uid] = info
                biz_name_cache[info.bk_biz_id] = info.space_name
            self._space_info = space_info
            self._space_info_cache.update(space_info_cache)
            self._biz_name_cache.update(biz_name_cache)
        return self._space_info

    @property
    def cluster_infos(self):
        if self._cluster_infos is None:
            self._cluster_infos = {
                cluster_info["cluster_config"]["cluster_id"]: cluster_info for cluster_info in self.list_cluster_info()
            }
        return self._cluster_infos

    @property
    def time_range(self):
        # 取整
        return arrow.get(self.report_ts - self.collect_interval).datetime, arrow.get(self.report_ts).datetime

    @staticmethod
    def _normalize_biz_ids(bk_biz_ids):
        normalized = []
        seen = set()
        for bk_biz_id in bk_biz_ids or []:
            if bk_biz_id is None or isinstance(bk_biz_id, bool):
                continue
            try:
                int_biz_id = int(bk_biz_id)
            except (TypeError, ValueError):
                continue
            if int_biz_id not in seen:
                seen.add(int_biz_id)
                normalized.append(int_biz_id)
        return normalized

    def prefetch_biz_names(self, bk_biz_ids):
        """
        按需批量加载业务名称到当前实例缓存
        """
        normalized_ids = self._normalize_biz_ids(bk_biz_ids)
        if not normalized_ids:
            return

        if self._biz_info is not None:
            for biz_id in normalized_ids:
                if biz_id not in self._biz_name_cache:
                    info = self._biz_info.get(biz_id)
                    self._biz_name_cache[biz_id] = info["bk_biz_name"] if info is not None else _MISSING
            return

        missing_ids = [biz_id for biz_id in normalized_ids if biz_id not in self._biz_name_cache]
        if not missing_ids:
            return

        for chunk in array_chunk(missing_ids, SPACE_QUERY_BATCH_SIZE):
            rows = Space.objects.filter(bk_biz_id__in=chunk).values("bk_biz_id", "space_name")
            chunk_cache = {}
            for row in rows:
                chunk_cache[row["bk_biz_id"]] = row["space_name"]
            for biz_id in chunk:
                if biz_id not in chunk_cache:
                    chunk_cache[biz_id] = _MISSING
            self._biz_name_cache.update(chunk_cache)

    def get_biz_names(self, bk_biz_ids) -> dict:
        """
        按需批量获取存在的业务 ID -> 业务名称映射
        """
        normalized_ids = self._normalize_biz_ids(bk_biz_ids)
        if not normalized_ids:
            return {}
        self.prefetch_biz_names(normalized_ids)
        return {
            biz_id: self._biz_name_cache[biz_id]
            for biz_id in normalized_ids
            if self._biz_name_cache.get(biz_id, _MISSING) is not _MISSING
        }

    def get_biz_name(self, bk_biz_id):
        """
        根据业务ID获取业务名称
        """
        if bk_biz_id is None or isinstance(bk_biz_id, bool):
            return bk_biz_id
        try:
            int_biz_id = int(bk_biz_id)
        except (TypeError, ValueError):
            return bk_biz_id

        if int_biz_id not in self._biz_name_cache:
            self.prefetch_biz_names([int_biz_id])
        biz_name = self._biz_name_cache.get(int_biz_id, _MISSING)
        return biz_name if biz_name is not _MISSING else bk_biz_id

    def get_space_info_by_uids(self, space_uids) -> dict:
        """
        按需批量获取 space_uid -> SpaceInfo(bk_biz_id, space_uid, space_name) 映射
        """
        normalized_uids = []
        seen = set()
        for uid in space_uids or []:
            if not uid or uid in seen:
                continue
            seen.add(uid)
            normalized_uids.append(uid)
        if not normalized_uids:
            return {}

        if self._space_info is not None:
            return {uid: self._space_info[uid] for uid in normalized_uids if uid in self._space_info}

        missing_uids = [uid for uid in normalized_uids if uid not in self._space_info_cache]
        for chunk in array_chunk(missing_uids, SPACE_QUERY_BATCH_SIZE):
            rows = Space.objects.filter(space_uid__in=chunk).values("bk_biz_id", "space_uid", "space_name")
            chunk_space_cache = {}
            chunk_biz_cache = {}
            for row in rows:
                info = SpaceInfo(
                    bk_biz_id=row["bk_biz_id"],
                    space_uid=row["space_uid"],
                    space_name=row["space_name"],
                )
                chunk_space_cache[info.space_uid] = info
                chunk_biz_cache[info.bk_biz_id] = info.space_name
            for uid in chunk:
                if uid not in chunk_space_cache:
                    chunk_space_cache[uid] = _MISSING
            self._space_info_cache.update(chunk_space_cache)
            self._biz_name_cache.update(chunk_biz_cache)

        return {
            uid: self._space_info_cache[uid]
            for uid in normalized_uids
            if self._space_info_cache.get(uid, _MISSING) is not _MISSING
        }

    # 将原本MetricCollector常用工具方法上移
    @staticmethod
    @cache_one_hour("cluster_info_es")
    def list_cluster_info(cluster_id=None):
        """
        获取集群列表
        """
        params = {"cluster_type": STORAGE_CLUSTER_TYPE, "no_request": True}
        if cluster_id:
            params.update({"cluster_id": cluster_id})
        return TransferApi.get_cluster_info(params)

    def get_es_client_by_id(self, cluster_id):
        """
        根据集群ID获取ES客户端
        """
        cluster_info = self.cluster_infos.get(cluster_id)
        if not cluster_info:
            return None
        return self.get_es_client(cluster_info)

    def get_es_client(self, cluster_info):
        """
        根据集群信息获取ES客户端
        """
        cluster_id = cluster_info["cluster_config"]["cluster_id"]
        if cluster_id in self._cluster_clients:
            return self._cluster_clients[cluster_id]

        self._cluster_clients[cluster_id] = None

        cluster_config = cluster_info["cluster_config"]
        domain_name = cluster_config["domain_name"]
        port = cluster_config["port"]
        auth_info = cluster_info.get("auth_info", {})
        username = auth_info.get("username")
        password = auth_info.get("password")

        es_socket_ping(host=domain_name, port=port)

        es_client = get_es_client(
            version=cluster_config.get("version", ""),
            hosts=[domain_name],
            username=username,
            password=password,
            port=port,
            scheme="http",
            verify_certs=False,
            timeout=10,
        )
        if not es_client.ping(params={"request_timeout": 10}):
            raise EsConnectFailException()

        self._cluster_clients[cluster_id] = es_client
        return es_client

    def append_total_metric(self, metrics):
        total = sum(metric.metric_value for metric in metrics)
        metrics.append(Metric(metric_name="total", metric_value=total, timestamp=self.report_ts))
        return metrics

    @classmethod
    def get_instance(cls, *args, **kwargs):
        if cls._instance:
            return cls._instance
        else:
            cls._instance = MetricUtils(*args, **kwargs)
            return cls._instance

    @classmethod
    def del_instance(cls):
        cls._instance = None


def get_metric_id_info(metric_id: str) -> dict:
    metric_list = metric_id.split("##")
    return {
        "data_name": metric_list[0],
        "namespace": metric_list[1],
        "prefix": metric_list[2],
        "sub_type": metric_list[3] if len(metric_list) == 4 else "",
    }

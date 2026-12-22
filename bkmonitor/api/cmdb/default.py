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
import logging
import typing
import uuid
from collections import Counter, defaultdict
from multiprocessing.pool import ApplyResult
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.utils.translation import gettext as _
from pypinyin import lazy_pinyin
from rest_framework import serializers

from api.cmdb.define import _split_member_list
from bkm_space.api import SpaceApi
from bkm_space.errors import NoRelatedResourceError
from bkm_space.validate import validate_bk_biz_id
from bkmonitor.commons.tools import batch_request
from bkmonitor.utils.cache import CacheType, mem_cache, using_cache
from bkmonitor.utils.common_utils import to_dict
from bkmonitor.utils.ip import exploded_ip, is_v6
from bkmonitor.utils.request import get_request_tenant_id
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from bkmonitor.utils.thread_backend import ThreadPool
from constants.cmdb import TargetNodeType
from core.drf_resource import CacheResource, api
from core.drf_resource.base import Resource
from core.errors.api import BKAPIError
from core.errors.common import CustomError
from . import client
from .define import Business, Host, Module, Process, ServiceInstance, Set, TopoTree

logger = logging.getLogger(__name__)


def split_inner_host(bk_host_innerip_str):
    bk_host_innerip = _split_member_list(bk_host_innerip_str)
    if not bk_host_innerip:
        return ""
    return bk_host_innerip[0]


_biz_host_cache = using_cache(CacheType.DEVOPS, is_cache_func=lambda res: res)


@_biz_host_cache
def get_host_dict_by_biz(bk_biz_id, fields):
    """
    按业务查询主机（未实例化）
    :param bk_biz_id: 业务ID
    :type bk_biz_id: int
    :param fields: 查询字段
    :type fields: list
    :return: 主机列表
    :rtype: list
    """
    records = batch_request(client.list_biz_hosts_topo, {"bk_biz_id": bk_biz_id, "fields": fields})

    hosts = []
    for record in records:
        host = _host_from_raw(record, bk_biz_id)
        if host is not None:
            hosts.append(host)
    return hosts


def get_cached_host_dict_by_biz(bk_biz_id: int, fields) -> list[dict] | None:
    """只读业务主机缓存，沿用 get_host_dict_by_biz 的位置参数和缓存策略。"""
    return _biz_host_cache.get_cached(get_host_dict_by_biz, (bk_biz_id, fields), {})


def _host_from_raw(record, bk_biz_id):
    host = record["host"]

    host["bk_host_innerip"] = split_inner_host(host["bk_host_innerip"])
    host["bk_host_innerip_v6"] = split_inner_host(host.get("bk_host_innerip_v6", ""))
    if not host["bk_host_innerip"] and not host["bk_host_innerip_v6"]:
        return None
    host["ip"] = host["bk_host_innerip"]
    topo = record["topo"]

    set_ids = []
    module_ids = []
    for set_info in topo:
        set_ids.append(set_info["bk_set_id"])
        for module_info in set_info["module"]:
            module_ids.append(module_info["bk_module_id"])

    host["bk_set_ids"] = set_ids
    host["bk_module_ids"] = module_ids

    host["operator"] = _split_member_list(host.get("operator", ""))
    host["bk_bak_operator"] = _split_member_list(host.get("bk_bak_operator", ""))
    host["bk_biz_id"] = bk_biz_id
    host["bk_state"] = host.get("srv_status") or host.get("bk_state") or ""
    return host


def _host_full_cloud(host, clouds=None, *, cloud_id_to_name=None):
    # 获取云区域信息
    if cloud_id_to_name is None:
        if clouds is None:
            clouds = api.cmdb.search_cloud_area()
        cloud_id_to_name = {cloud["bk_cloud_id"]: cloud["bk_cloud_name"] for cloud in clouds}
    host["bk_cloud_name"] = cloud_id_to_name.get(host["bk_cloud_id"], "")
    return host


def sort_topo_tree_by_pinyin(topo_trees):
    """
    利用深度优先遍历。将拓扑结构按拼音排序
    """
    if not topo_trees:
        return topo_trees
    topo_trees.sort(key=lambda topo: lazy_pinyin(topo["bk_inst_name"])[0] if topo["bk_inst_name"] else "")
    for topo_tree in topo_trees:
        sort_topo_tree_by_pinyin(topo_tree["child"])

    return topo_trees


def _get_topo_tree(bk_biz_id):
    """
    获取业务拓扑树（未实例化）
    :param bk_biz_id: 业务ID
    :type bk_biz_id: int
    :return: 拓扑树
    :rtype: Dict
    """
    bk_tenant_id = bk_biz_id_to_bk_tenant_id(bk_biz_id)
    response_data = client.search_biz_inst_topo(bk_biz_id=bk_biz_id)
    if response_data:
        response_data = response_data[0]
    else:
        response_biz_data = api.cmdb.get_business(bk_tenant_id=bk_tenant_id, bk_biz_ids=[bk_biz_id])
        if response_biz_data:
            biz_data = response_biz_data[0]
            bk_inst_name = biz_data.bk_biz_name
        else:
            bk_inst_name = _("未知")

        response_data = {
            "host_count": 0,
            "default": 0,
            "bk_obj_name": _("业务"),
            "bk_obj_id": "biz",
            "service_instance_count": 0,
            "child": [],
            "service_template_id": 0,
            "bk_inst_id": bk_biz_id,
            "bk_inst_name": bk_inst_name,
        }

    # 添加空闲集群/模块
    internal_module = client.get_biz_internal_module(bk_biz_id=bk_biz_id)
    if internal_module:
        # 仅支持cmdb空间获取该信息
        if not internal_module["module"]:
            internal_module["module"] = []

        internal_module = dict(
            bk_obj_id="set",
            bk_obj_name=_("集群"),
            bk_inst_id=internal_module["bk_set_id"],
            bk_inst_name=internal_module["bk_set_name"],
            child=[
                dict(
                    bk_obj_id="module",
                    bk_obj_name=_("模块"),
                    bk_inst_id=m["bk_module_id"],
                    bk_inst_name=m["bk_module_name"],
                    child=[],
                )
                for m in internal_module["module"] or []
            ],
        )

        response_data["child"] = [internal_module] + response_data["child"]
    return sort_topo_tree_by_pinyin([response_data])[0]


class ServiceInstanceModuleIndex:
    CACHE_KEY = "web_cache:cc_cache_always:service_instance_module_index:v2:{}:{}"
    WRITE_ID_FIELD = "write_id"
    INDEX_FIELD = "module_to_service_instance_ids"

    @classmethod
    def cache_key(cls, bk_biz_id: int) -> str:
        bk_tenant_id = bk_biz_id_to_bk_tenant_id(bk_biz_id)
        return cls.CACHE_KEY.format(bk_tenant_id, bk_biz_id)

    @classmethod
    def build(cls, service_instances: list[dict]) -> dict[str, list[int]]:
        module_to_service_instance_ids = defaultdict(list)
        for service_instance in service_instances:
            module_to_service_instance_ids[str(service_instance["bk_module_id"])].append(service_instance["id"])
        return dict(module_to_service_instance_ids)

    @classmethod
    def set(cls, bk_biz_id: int, service_instances: list[dict]) -> None:
        cache_key = cls.cache_key(bk_biz_id)
        cache_value = {
            cls.WRITE_ID_FIELD: uuid.uuid4().hex,
            cls.INDEX_FIELD: cls.build(service_instances),
        }
        cache.set(cache_key, cache_value, CacheType.CC_CACHE_ALWAYS.timeout)
        persisted_value = cache.get(cache_key)
        if (
            not isinstance(persisted_value, dict)
            or persisted_value.get(cls.WRITE_ID_FIELD) != cache_value[cls.WRITE_ID_FIELD]
        ):
            raise RuntimeError(_("服务实例拓扑索引写入校验失败"))

    @classmethod
    def get(cls, bk_biz_id: int) -> dict[str, list[int]] | None:
        cache_value = cache.get(cls.cache_key(bk_biz_id))
        if cache_value is None:
            return None
        return cache_value[cls.INDEX_FIELD]


@using_cache(CacheType.CC_CACHE_ALWAYS, is_cache_func=lambda res: res)
def get_service_instance_by_biz(bk_biz_id):
    """
    获取业务下所有服务实例
    :param bk_biz_id: 业务ID
    :type bk_biz_id: int
    :return: 服务实例列表
    :rtype: list
    """
    service_instances = batch_request(client.list_service_instance_detail, {"bk_biz_id": bk_biz_id})
    ServiceInstanceModuleIndex.set(bk_biz_id, service_instances)
    return service_instances


def _trans_topo_node_to_module_ids(bk_biz_id: int, topo_nodes: dict[str, typing.Iterable[int]]) -> set[int]:
    """
    将待查询的拓扑节点转为模块ID
    :param topo_nodes: 拓扑节点
    [
        "module": [1, 2],
        "set": [3, 4]
    ]
    :return: 模块ID列表
    :rtype: List[int]
    """

    # 不修改调用方的节点条件或缓存中的拓扑树。
    topo_nodes = {key: {int(node_id) for node_id in values} for key, values in topo_nodes.items()}
    module_ids = topo_nodes.pop("module", set())

    # 如果没有待查询节点，则直接返回
    if not topo_nodes:
        return module_ids

    # 查询拓扑树
    topo_tree: dict = _get_topo_tree(bk_biz_id)

    # 非业务空间使用自己的空间号作为业务根别名。
    if int(bk_biz_id) in topo_nodes.get("biz", set()):
        topo_nodes["biz"].add(int(topo_tree["bk_inst_id"]))

    # 广度优先遍历拓扑树，找到节点下所有的模块ID
    queue = [(topo_tree, False)]
    while queue:
        node, selected_parent = queue.pop()
        selected = selected_parent or int(node["bk_inst_id"]) in topo_nodes.get(node["bk_obj_id"], set())
        if node["bk_obj_id"] == "module" and selected:
            module_ids.add(int(node["bk_inst_id"]))
        elif node["child"]:
            queue.extend((child, selected) for child in node["child"])

    return module_ids


def get_host_query_fields(fields=Host.Fields) -> list[str]:
    """与按拓扑查询主机使用相同的字段集合，避免切换到其他刷新周期的缓存。"""
    return list(set(list(fields) + settings.HOST_DYNAMIC_FIELDS))


class HostRequestSerializer(serializers.Serializer):
    """
    主机查询公共参数
    """

    fields = serializers.ListField(label="查询字段", default=Host.Fields, allow_empty=True)

    def to_internal_value(self, data):
        params = super().to_internal_value(data)
        params["fields"] = get_host_query_fields(params["fields"])
        return params


def _is_biz_root_scope(bk_biz_id: int, topo_nodes: dict) -> bool:
    """业务根包含全业务主机，不依赖拓扑缓存中的模块全集。"""
    if not topo_nodes.get("biz"):
        return False
    try:
        cmdb_biz_id = validate_bk_biz_id(bk_biz_id)
    except NoRelatedResourceError:
        return False
    node_ids = {int(node_id) for node_id in topo_nodes["biz"]}
    return bool(node_ids & {int(bk_biz_id), cmdb_biz_id})


class GetHostByTopoNode(CacheResource):
    """
    根据拓扑节点批量查询主机
    """

    class RequestSerializer(HostRequestSerializer):
        class TopoNode(serializers.Serializer):
            bk_obj_id = serializers.CharField(label="模型ID", required=True)
            bk_inst_ids = serializers.ListField(label="实例ID列表", child=serializers.IntegerField(), default=dict)

        bk_biz_id = serializers.IntegerField(label="业务ID")
        topo_nodes = serializers.DictField(label="拓扑节点", child=serializers.ListField(), required=False)

    def perform_request(self, params):
        mem_cache.clear()
        hosts = get_host_dict_by_biz(params["bk_biz_id"], params["fields"])

        if params.get("topo_nodes") and not _is_biz_root_scope(params["bk_biz_id"], params["topo_nodes"]):
            # 将查询节点转换为模块ID
            module_ids = _trans_topo_node_to_module_ids(params["bk_biz_id"], params["topo_nodes"])

            # 按模块ID过滤主机
            hosts = [host for host in hosts if set(host["bk_module_ids"]) & module_ids]

        # 获取云区域信息
        clouds = api.cmdb.search_cloud_area()

        for host in hosts:
            _host_full_cloud(host, clouds)
        return [Host(host) for host in hosts]


class GetHostPage(Resource):
    """在 CMDB 端过滤和分页，仅实例化本页主机。"""

    class RequestSerializer(HostRequestSerializer):
        bk_biz_id = serializers.IntegerField()
        bk_host_id = serializers.IntegerField(required=False)
        topo_nodes = serializers.DictField(child=serializers.ListField(), required=False)
        page = serializers.IntegerField(min_value=1)
        page_size = serializers.IntegerField(min_value=1, max_value=500)

    def perform_request(self, params):
        request_params = {
            "bk_biz_id": params["bk_biz_id"],
            "fields": params["fields"],
            # CMDB 的默认顺序也是 bk_host_id；与原 batch_request 的分页顺序一致。
            "page": {"start": (params["page"] - 1) * params["page_size"], "limit": params["page_size"]},
            "host_property_filter": {
                "condition": "AND",
                "rules": [
                    {
                        "condition": "OR",
                        "rules": [
                            # CMDB contains 编译为正则；与 split_inner_host 一样要求
                            # 至少有一个非逗号字符，同时排除 null/缺失/空字符串。
                            {"field": "bk_host_innerip", "operator": "contains", "value": "[^,]"},
                            {"field": "bk_host_innerip_v6", "operator": "contains", "value": "[^,]"},
                        ],
                    }
                ],
            },
        }
        if params.get("bk_host_id") is not None:
            request_params["host_property_filter"]["rules"].append(
                {"field": "bk_host_id", "operator": "equal", "value": params["bk_host_id"]}
            )
        if params.get("topo_nodes") and not _is_biz_root_scope(params["bk_biz_id"], params["topo_nodes"]):
            module_ids = _trans_topo_node_to_module_ids(params["bk_biz_id"], copy.deepcopy(params["topo_nodes"]))
            if not module_ids:
                return {"items": [], "total": 0}
            request_params["module_property_filter"] = {
                "condition": "AND",
                "rules": [{"field": "bk_module_id", "operator": "in", "value": sorted(module_ids)}],
            }
        result = client.list_biz_hosts_topo(request_params)
        clouds = api.cmdb.search_cloud_area() if result["info"] else []
        cloud_id_to_name = {cloud["bk_cloud_id"]: cloud["bk_cloud_name"] for cloud in clouds}
        hosts = []
        for record in result["info"]:
            host = _host_from_raw(record, params["bk_biz_id"])
            if host is not None:
                hosts.append(Host(_host_full_cloud(host, cloud_id_to_name=cloud_id_to_name)))
        return {"items": hosts, "total": result["count"]}


class GetHostIdentities(Resource):
    """复用业务主机缓存，提供统计所需的当前 CMDB 身份白名单。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField()
        bk_host_id = serializers.IntegerField(required=False)
        topo_nodes = serializers.DictField(child=serializers.ListField(), required=False)
        bk_host_ids = serializers.ListField(child=serializers.IntegerField(), required=False)

        def validate(self, attrs):
            if "bk_host_ids" in attrs and ("bk_host_id" in attrs or "topo_nodes" in attrs):
                raise serializers.ValidationError("bk_host_ids cannot be combined with host or topology scope")
            return attrs

    def perform_request(self, params):
        fields = ["bk_host_id", "bk_host_innerip", "bk_host_innerip_v6", "bk_cloud_id"]
        if "bk_host_ids" in params:
            # 此分支仅供 ID 身份已确定无歧义的统计查询使用，不推断全业务 IP 重复标志。
            # 按候选分批查询，避免全业务缓存解码与 Host 对象构造。
            host_ids = list(dict.fromkeys(params["bk_host_ids"]))
            identities = []
            for offset in range(0, len(host_ids), 500):
                request_params = {
                    "bk_biz_id": params["bk_biz_id"],
                    "fields": fields,
                    "host_property_filter": {
                        "condition": "AND",
                        "rules": [{"field": "bk_host_id", "operator": "in", "value": host_ids[offset : offset + 500]}],
                    },
                }
                result = client.list_biz_hosts_topo({**request_params, "page": {"start": 0, "limit": 500}})
                records = result["info"] if result else []
                if result and result["count"] is not None and result["count"] > len(records):
                    records = batch_request(client.list_biz_hosts_topo, request_params)
                for record in records:
                    host = record["host"]
                    ip = split_inner_host(host.get("bk_host_innerip"))
                    ipv6 = split_inner_host(host.get("bk_host_innerip_v6"))
                    if ip or ipv6:
                        identities.append(
                            {
                                **{field: host.get(field) for field in fields},
                                "bk_host_innerip": ip,
                                "bk_host_innerip_v6": ipv6,
                            }
                        )
            return identities
        # 与 cmdb_api_list 的预热位置参数完全一致；缓存命中后仍需解码并遍历全业务主机。
        hosts = get_host_dict_by_biz(params["bk_biz_id"], Host.Fields)
        ip_counts = Counter((host["bk_host_innerip"], int(host.get("bk_cloud_id") or 0)) for host in hosts)
        if params.get("bk_host_id") is not None:
            hosts = [host for host in hosts if host["bk_host_id"] == params["bk_host_id"]]
        elif params.get("topo_nodes") and not _is_biz_root_scope(params["bk_biz_id"], params["topo_nodes"]):
            module_ids = _trans_topo_node_to_module_ids(params["bk_biz_id"], copy.deepcopy(params["topo_nodes"]))
            hosts = [host for host in hosts if set(host["bk_module_ids"]) & module_ids]
        return [
            {
                **{field: host.get(field) for field in fields},
                # 全业务列表先映射身份再按节点过滤。重复 IP 跨节点时，局部集合
                # 无法复现全量列表的后写覆盖，交给统计完整性检查处理。
                "has_duplicate_ip": ip_counts[(host["bk_host_innerip"], int(host.get("bk_cloud_id") or 0))] > 1,
            }
            for host in hosts
        ]


class GetHostByIP(CacheResource):
    class RequestSerializer(HostRequestSerializer):
        class HostSerializer(serializers.Serializer):
            ip = serializers.CharField()
            bk_cloud_id = serializers.IntegerField(required=False)

        ips = HostSerializer(many=True)
        bk_biz_id = serializers.IntegerField(label="业务ID")
        search_outer_ip = serializers.BooleanField(label="是否搜索外网IP", required=False, default=False)

    @staticmethod
    def process_params(params):
        cloud_dict = defaultdict(list)
        for host in params["ips"]:
            cloud_dict[host.get("bk_cloud_id", -1)].append(host["ip"])

        # 添加主机搜索条件
        conditions = []
        for bk_cloud_id, ips in cloud_dict.items():
            ipv6_ips = []
            ipv4_ips = []
            for ip in ips:
                if is_v6(ip):
                    ipv6_ips.append(ip)
                else:
                    ipv4_ips.append(ip)

            ipv4_condition = {
                "condition": "AND",
                "rules": [{"field": "bk_host_innerip", "operator": "in", "value": ipv4_ips}],
            }
            ipv6_condition = {
                "condition": "AND",
                "rules": [{"field": "bk_host_innerip_v6", "operator": "in", "value": ipv6_ips}],
            }
            if bk_cloud_id != -1:
                ipv4_condition["rules"].append({"field": "bk_cloud_id", "operator": "equal", "value": bk_cloud_id})
                ipv6_condition["rules"].append({"field": "bk_cloud_id", "operator": "equal", "value": bk_cloud_id})

            if params.get("search_outer_ip", False):
                if ipv4_ips:
                    conditions.append(
                        {
                            "condition": "AND",
                            "rules": [{"field": "bk_host_outerip", "operator": "in", "value": ipv4_ips}],
                        }
                    )
                if ipv6_ips:
                    conditions.append(
                        {
                            "condition": "AND",
                            "rules": [{"field": "bk_host_outerip_v6", "operator": "in", "value": ipv6_ips}],
                        }
                    )
            if ipv4_ips:
                conditions.append(ipv4_condition)
            if ipv6_ips:
                conditions.append(ipv6_condition)

        if len(conditions) == 1:
            conditions = conditions[0]
        else:
            conditions = {"condition": "OR", "rules": conditions}

        return {"bk_biz_id": params["bk_biz_id"], "host_property_filter": conditions, "fields": params["fields"]}

    def perform_request(self, params):
        if not params["ips"]:
            return []

        # 获取云区域信息
        clouds = api.cmdb.search_cloud_area()

        # 获取主机信息
        params = self.process_params(params)
        records = batch_request(client.list_biz_hosts_topo, params)

        hosts = []
        for record in records:
            host = _host_from_raw(record, params["bk_biz_id"])
            if host is None:
                continue
            host = _host_full_cloud(host, clouds)
            hosts.append(Host(host))

        return hosts


class GetHostById(Resource):
    class RequestSerializer(serializers.Serializer):
        bk_host_ids = serializers.ListField(child=serializers.IntegerField(), required=True)
        bk_biz_id = serializers.IntegerField(label="业务ID")
        fields = serializers.ListField(label="查询字段", allow_empty=True, default=Host.Fields)

    def perform_request(self, params):
        bk_host_ids = list(dict.fromkeys(params["bk_host_ids"]))
        if not bk_host_ids:
            return []

        # 按主机ID查询
        request_params = {
            "bk_biz_id": params["bk_biz_id"],
            "host_property_filter": {
                "condition": "AND",
                "rules": [{"field": "bk_host_id", "operator": "in", "value": bk_host_ids}],
            },
            "fields": params["fields"],
        }
        if len(bk_host_ids) <= 500:
            # 精确 ID 查询最多返回与 ID 数量相同的记录，无需额外发起计数请求。
            result = client.list_biz_hosts_topo({**request_params, "page": {"start": 0, "limit": 500}})
            records = result["info"] if result else []
            if result and result["count"] is not None and result["count"] > len(records):
                records = batch_request(client.list_biz_hosts_topo, request_params)
        else:
            records = batch_request(client.list_biz_hosts_topo, request_params)

        # 获取云区域信息
        clouds = api.cmdb.search_cloud_area()

        hosts = []
        for record in records:
            host = _host_from_raw(record, params["bk_biz_id"])
            if host is None:
                continue
            host = _host_full_cloud(host, clouds)
            hosts.append(Host(host))

        return hosts


class GetTopoTreeResource(Resource):
    """
    查询拓扑树接口
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        raw = serializers.BooleanField(default=False, label="仅返回原始拓扑")

    def perform_request(self, params):
        tree_data = _get_topo_tree(params["bk_biz_id"])
        return tree_data if params.get("raw") else TopoTree(tree_data)


class GetBusiness(Resource):
    """
    查询业务详情
    """

    class RequestSerializer(serializers.Serializer):
        bk_tenant_id = serializers.CharField(label="租户ID", required=False)
        bk_biz_ids = serializers.ListField(
            label="业务ID列表", child=serializers.IntegerField(), required=False, default=[]
        )
        all = serializers.BooleanField(default=False, help_text="return all space list in Business")
        is_archived = serializers.BooleanField(default=False, help_text="if True return archived Business")

        def validate(self, attrs):
            for bk_biz_id in attrs["bk_biz_ids"]:
                if bk_biz_id < 0:
                    attrs["all"] = True
                    break
            return attrs

    def perform_request(self, validated_request_data):
        # 获取租户ID
        bk_tenant_id = validated_request_data.get("bk_tenant_id")
        if not bk_tenant_id:
            bk_tenant_id = get_request_tenant_id()

        # 查询全部业务
        if validated_request_data["is_archived"]:
            response_data = client.search_business(bk_tenant_id=bk_tenant_id, condition={"bk_data_status": "disabled"})[
                "info"
            ]
        else:
            response_data = client.search_business(bk_tenant_id=bk_tenant_id)["info"]

        if validated_request_data["all"]:
            # 额外空间列表
            space_list = SpaceApi.list_spaces_dict(bk_tenant_id=bk_tenant_id)
            others = [s for s in space_list if s["bk_biz_id"] < 0]
            response_data += others
        # 按业务ID过滤出需要的业务信息
        if "bk_biz_ids" in validated_request_data:
            bk_biz_ids = set(validated_request_data["bk_biz_ids"])
            if bk_biz_ids:
                response_data = [topo for topo in response_data if topo["bk_biz_id"] in bk_biz_ids]

        # 查出业务中的用户字段，转换为列表
        member_fields = {
            attr["bk_property_id"]
            for attr in client.search_object_attribute(bk_tenant_id=bk_tenant_id, bk_obj_id="biz")
            if attr["bk_property_type"] == "objuser"
        }

        for item in response_data:
            for field in member_fields:
                item[field] = _split_member_list(item.get(field, ""))

        business_list = [Business(**biz) for biz in self.filter_biz(response_data)]
        return business_list

    @classmethod
    def filter_biz(cls, bk_biz_list):
        # 使用 set in 效率更高
        biz_blacklist = set(map(int, settings.DISABLE_BIZ_ID))
        if not biz_blacklist:
            return bk_biz_list
        return [biz for biz in bk_biz_list if biz["bk_biz_id"] not in biz_blacklist]


class GetModule(Resource):
    """
    查询模块详情
    """

    class RequestSerializer(serializers.Serializer):
        bk_module_ids = serializers.ListField(label="模块ID列表", child=serializers.IntegerField(), required=False)
        bk_biz_id = serializers.IntegerField(label="业务ID")
        service_template_ids = serializers.ListField(label="服务模板ID列表", required=False)
        fields = serializers.ListField(label="查询字段，字段来自于模块定义的属性字段", default=[])
        condition = serializers.DictField(label="查询条件，字段来自于模块定义的属性字段", required=False)

    def perform_request(self, validate_data):
        params = {"bk_biz_id": validate_data["bk_biz_id"]}
        if validate_data["fields"]:
            params["fields"] = validate_data["fields"]
        if validate_data.get("condition"):
            params["condition"] = validate_data["condition"]

        response_data = batch_request(client.search_module, params)

        # 按服务模版ID过滤
        if "service_template_ids" in validate_data:
            service_template_ids = set(validate_data["service_template_ids"])
            response_data = [topo for topo in response_data if topo.get("service_template_id") in service_template_ids]

        # 按模块ID过滤出需要的模块
        if "bk_module_ids" in validate_data:
            bk_module_ids = set(validate_data["bk_module_ids"])
            response_data = [topo for topo in response_data if topo["bk_module_id"] in bk_module_ids]

        for topo in response_data:
            topo["operator"] = _split_member_list(topo.get("operator", ""))
            topo["bk_bak_operator"] = _split_member_list(topo.get("bk_bak_operator", ""))

        return [Module(**topo) for topo in response_data]


class GetSet(Resource):
    """
    查询集群详情
    """

    class RequestSerializer(serializers.Serializer):
        bk_set_ids = serializers.ListField(label="集群ID列表", child=serializers.IntegerField(), required=False)
        set_template_ids = serializers.ListField(label="集群模板ID", required=False)
        bk_biz_id = serializers.IntegerField(label="业务ID")
        fields = serializers.ListField(label="查询字段，字段来自于集群定义的属性字段", default=[])
        condition = serializers.DictField(label="查询条件，字段来自于集群定义的属性字段", required=False)

    def perform_request(self, validate_data):
        params = {"bk_biz_id": validate_data["bk_biz_id"]}
        if validate_data["fields"]:
            params["fields"] = validate_data["fields"]
        if validate_data.get("condition"):
            params["condition"] = validate_data["condition"]

        response_data = batch_request(client.search_set, params)

        # 按集群模块ID过滤
        if "set_template_ids" in validate_data:
            set_template_ids = set(validate_data["set_template_ids"])
            response_data = [topo for topo in response_data if topo["set_template_id"] in set_template_ids]

        # 按集群ID过滤
        if "bk_set_ids" in validate_data:
            bk_set_ids = set(validate_data["bk_set_ids"])
            response_data = [topo for topo in response_data if topo["bk_set_id"] in bk_set_ids]

        return [Set(**topo) for topo in response_data]


class GetServiceInstanceByTopoNode(Resource):
    """
    根据拓扑节点获取服务实例
    """

    class RequestSerializer(serializers.Serializer):
        class TopoNode(serializers.Serializer):
            bk_obj_id = serializers.CharField(label="模型ID", required=True)
            bk_inst_ids = serializers.ListField(label="实例ID列表", child=serializers.IntegerField(), default=dict)

        bk_biz_id = serializers.IntegerField(label="业务ID")
        topo_nodes = serializers.DictField(label="拓扑节点", child=serializers.ListField(), required=False)

    def perform_request(self, params):
        service_instances = get_service_instance_by_biz(params["bk_biz_id"])

        if params.get("topo_nodes", {}):
            # 将查询节点转换为模块ID
            module_ids = _trans_topo_node_to_module_ids(params["bk_biz_id"], params["topo_nodes"])
            service_instances = [instance for instance in service_instances if instance["bk_module_id"] in module_ids]

        for instance in service_instances:
            instance["service_instance_id"] = instance["id"]
        return [ServiceInstance(**instance) for instance in service_instances]


class GetServiceInstanceIdsByTopoNode(Resource):
    """
    根据拓扑节点获取服务实例 ID，不加载服务实例完整明细
    """

    RequestSerializer = GetServiceInstanceByTopoNode.RequestSerializer

    def perform_request(self, params):
        module_index = ServiceInstanceModuleIndex.get(params["bk_biz_id"])
        if module_index is None:
            raise CustomError(message=_("服务实例拓扑索引尚未就绪，请稍后重试"))

        if params.get("topo_nodes", {}):
            module_ids = _trans_topo_node_to_module_ids(params["bk_biz_id"], params["topo_nodes"])
        else:
            module_ids = {int(module_id) for module_id in module_index}

        service_instance_ids = []
        for module_id in module_ids:
            service_instance_ids.extend(module_index.get(str(module_id), []))
        return service_instance_ids


class GetServiceInstanceByID(Resource):
    """
    根据服务实例ID获取服务实例
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        service_instance_ids = serializers.ListField(label="服务实例列表", child=serializers.IntegerField())

    def perform_request(self, validated_request_data):
        if not validated_request_data["service_instance_ids"]:
            return []
        params = {
            "bk_biz_id": validated_request_data["bk_biz_id"],
            "service_instance_ids": validated_request_data["service_instance_ids"],
        }
        service_instances = batch_request(client.list_service_instance_detail, params, limit=500)
        for instance in service_instances:
            instance["service_instance_id"] = instance["id"]
        return [ServiceInstance(**instance) for instance in service_instances]


class GetProcess(Resource):
    """
    根据服务实例ID获取服务实例
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        bk_host_id = serializers.IntegerField(label="主机ID", required=False, allow_null=True)
        bk_host_ids = serializers.ListField(label="主机ID列表", child=serializers.IntegerField(), required=False)
        include_multiple_bind_info = serializers.BooleanField(
            required=False, label="是否返回多个绑定信息", default=False
        )

    def perform_request(self, validated_request_data):
        include_multiple_bind_info = validated_request_data["include_multiple_bind_info"]
        host_ids = validated_request_data.get("bk_host_ids")
        if host_ids is not None:
            host_ids = set(host_ids)
            if not host_ids:
                return []
        params = {
            "bk_biz_id": validated_request_data["bk_biz_id"],
        }
        if validated_request_data.get("bk_host_id"):
            params["bk_host_id"] = validated_request_data["bk_host_id"]
            response_data = batch_request(client.list_service_instance_detail, params, limit=500)
        else:
            response_data = get_service_instance_by_biz(validated_request_data["bk_biz_id"])

        processes = []
        for service_instances in response_data:
            process_instances = service_instances["process_instances"] or []
            for process_instance in process_instances:
                if host_ids is not None and int(process_instance["relation"]["bk_host_id"]) not in host_ids:
                    continue
                process_params = {}
                # process info
                process_params.update(process_instance["process"])
                process_params.update(process_instance["relation"])

                bind_info = process_params.get("bind_info", [])
                if not process_params.get("bind_info"):
                    processes.append(Process(**process_params))
                else:
                    # 支持一个进程绑定多个服务
                    for bind_info_item in bind_info:
                        process_params_copy = copy.deepcopy(process_params)
                        process_params_copy.update(
                            {
                                "bind_ip": bind_info_item.get("ip", ""),
                                "port": bind_info_item.get("port", ""),
                                "bk_enable_port": bind_info_item.get("enable", True),
                                "protocol": bind_info_item.get("protocol", ""),
                            }
                        )
                        if not process_params_copy.get("bk_enable_port", True):
                            # 进程监控开关存在且状态为关闭，则不在监控平台展示和监控端口
                            process_params_copy["port"] = ""

                        processes.append(Process(**process_params_copy))
                        if not include_multiple_bind_info:
                            break
        return processes


class GetObjectAttribute(Resource):
    """
    查询对象属性
    """

    class RequestSerializer(serializers.Serializer):
        bk_obj_id = serializers.CharField(label="模型ID")

    def perform_request(self, validated_request_data):
        params = {"bk_obj_id": validated_request_data["bk_obj_id"]}
        return client.search_object_attribute(params)


class SearchServiceCategory(Resource):
    """
    查询服务分类列表
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")

    def perform_request(self, validated_request_data):
        return client.list_service_category(**validated_request_data)["info"]


class SearchCloudArea(CacheResource):
    """
    查询云区域信息
    """

    cache_type = CacheType.CC_CACHE_ALWAYS

    def perform_request(self, params):
        return batch_request(client.search_cloud_area, params, limit=200)


class GetDynamicQuery(CacheResource):
    r"""
    查询业务下 服务模板\集群模板 列表
    """

    cache_type = CacheType.CC_BACKEND

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        dynamic_type = serializers.ChoiceField(
            choices=[TargetNodeType.SERVICE_TEMPLATE, TargetNodeType.SET_TEMPLATE], label="动态类型", required=True
        )

    def perform_request(self, validated_request_data):
        bk_biz_id = validated_request_data["bk_biz_id"]
        dynamic_type = validated_request_data["dynamic_type"]

        # 获取动态查询的列表
        params = dict(bk_biz_id=bk_biz_id)
        response_data = []
        if dynamic_type == TargetNodeType.SERVICE_TEMPLATE:
            response_data = batch_request(client.list_service_template, params, limit=200)
        elif dynamic_type == TargetNodeType.SET_TEMPLATE:
            response_data = batch_request(client.list_set_template, params, limit=200)

        # 获取业务名称
        response_biz_data = api.cmdb.get_business(bk_biz_ids=[bk_biz_id])
        if response_biz_data:
            biz_data = response_biz_data[0]
            bk_inst_name = biz_data.bk_biz_name
        else:
            bk_inst_name = _("未知")

        # 结果保存变量
        result = {"bk_biz_id": bk_biz_id, "bk_biz_name": bk_inst_name, "children": []}

        # 获取id和名称
        for dynamic_query in response_data:
            result["children"].append(dict(id=dynamic_query["id"], name=dynamic_query["name"]))

        return result


class GetHostByTemplate(Resource):
    """
    获取模板下的主机
    """

    class RequestSerializer(HostRequestSerializer):
        bk_biz_id = serializers.IntegerField(label="业务ID", required=True)
        bk_obj_id = serializers.ChoiceField(
            required=True, choices=[TargetNodeType.SERVICE_TEMPLATE, TargetNodeType.SET_TEMPLATE], label="查询对象"
        )
        template_ids = serializers.ListField(label="模板ID", required=True)

    def perform_request(self, params):
        bk_biz_id = params["bk_biz_id"]
        bk_obj_id = params["bk_obj_id"]
        template_ids = params["template_ids"]

        # 按模板查询节点
        if bk_obj_id == TargetNodeType.SERVICE_TEMPLATE:
            modules = api.cmdb.get_module(bk_biz_id=bk_biz_id, service_template_ids=template_ids)
            topo_nodes = {"module": [m.bk_module_id for m in modules]}
        elif bk_obj_id == TargetNodeType.SET_TEMPLATE:
            sets = api.cmdb.get_set(bk_biz_id=bk_biz_id, set_template_ids=template_ids)
            topo_nodes = {"set": [s.bk_set_id for s in sets]}
        else:
            topo_nodes = []

        return api.cmdb.get_host_by_topo_node(bk_biz_id=bk_biz_id, topo_nodes=topo_nodes, fields=params["fields"])


class GetServiceInstanceByTemplate(Resource):
    """
    获取模板下的服务实例
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID", required=True)
        bk_obj_id = serializers.ChoiceField(
            required=True, choices=[TargetNodeType.SERVICE_TEMPLATE, TargetNodeType.SET_TEMPLATE], label="查询对象"
        )
        template_ids = serializers.ListField(label="模板ID", required=True)

    def perform_request(self, params):
        bk_biz_id = params["bk_biz_id"]
        bk_obj_id = params["bk_obj_id"]
        template_ids = params["template_ids"]

        # 按模板查询节点
        if bk_obj_id == TargetNodeType.SERVICE_TEMPLATE:
            modules = api.cmdb.get_module(bk_biz_id=bk_biz_id, service_template_ids=template_ids)
            topo_nodes = {"module": [m.bk_module_id for m in modules]}
        elif bk_obj_id == TargetNodeType.SET_TEMPLATE:
            sets = api.cmdb.get_set(bk_biz_id=bk_biz_id, set_template_ids=template_ids)
            topo_nodes = {"set": [s.bk_set_id for s in sets]}
        else:
            topo_nodes = []

        return api.cmdb.get_service_instance_by_topo_node(bk_biz_id=bk_biz_id, topo_nodes=topo_nodes)


class GetServiceInstanceIdsByTemplate(Resource):
    """
    获取模板下的服务实例 ID，不加载服务实例完整明细
    """

    RequestSerializer = GetServiceInstanceByTemplate.RequestSerializer

    def perform_request(self, params):
        bk_biz_id = params["bk_biz_id"]
        bk_obj_id = params["bk_obj_id"]
        template_ids = params["template_ids"]

        if bk_obj_id == TargetNodeType.SERVICE_TEMPLATE:
            modules = api.cmdb.get_module(bk_biz_id=bk_biz_id, service_template_ids=template_ids)
            topo_nodes = {"module": [m.bk_module_id for m in modules]}
        elif bk_obj_id == TargetNodeType.SET_TEMPLATE:
            sets = api.cmdb.get_set(bk_biz_id=bk_biz_id, set_template_ids=template_ids)
            topo_nodes = {"set": [s.bk_set_id for s in sets]}
        else:
            topo_nodes = []

        return api.cmdb.get_service_instance_ids_by_topo_node(bk_biz_id=bk_biz_id, topo_nodes=topo_nodes)


class GetMainlineObjectTopo(Resource):
    """
    获取主线模型的业务拓扑
    """

    def perform_request(self, params):
        return client.get_mainline_object_topo()


class FindHostByServiceTemplate(Resource):
    """
    获取服务模板下的主机
    """

    def perform_request(self, validated_request_data):
        return client.find_host_by_service_template(**validated_request_data)


def raw_hosts(cc_biz_id):
    """Do not use me，Please use `hosts` func"""

    hosts = get_host_dict_by_biz(cc_biz_id, Host.Fields)
    # 获取云区域信息
    clouds = api.cmdb.search_cloud_area()
    for host in hosts:
        _host_full_cloud(host, clouds)

    full_host_topo_inst(cc_biz_id, hosts)
    return hosts


# 获取主机所有拓扑信息
# to be legacy
def full_host_topo_inst(bk_biz_id, host_list):
    topo_tree_dict = to_dict(api.cmdb.get_topo_tree(bk_biz_id=bk_biz_id))
    if not topo_tree_dict:
        return

    queue = [copy.deepcopy(topo_tree_dict)]
    inst_obj_dict = {}
    topo_link_dict = {}

    while queue:
        node = queue.pop()
        inst_obj_dict["{}|{}".format(node["bk_obj_id"], node["bk_inst_id"])] = node
        if not node.get("topo_link"):
            node["topo_link"] = ["{}|{}".format(node["bk_obj_id"], node["bk_inst_id"])]
            node["topo_link_display"] = [node["bk_inst_name"]]
        topo_link_dict["{}|{}".format(node["bk_obj_id"], node["bk_inst_id"])] = node["topo_link"]
        for child in node["child"]:
            child["topo_link"] = node["topo_link"] + ["{}|{}".format(child["bk_obj_id"], child["bk_inst_id"])]
            child["topo_link_display"] = node["topo_link_display"] + [child["bk_inst_name"]]

        queue = queue + node["child"]
        del node["child"]

    for host in host_list:
        module_list = [f"module|{x}" for x in host["bk_module_ids"]]
        topo_dict = {"module": [], "set": []}
        for module_key in module_list:
            for inst_key in topo_link_dict.get(module_key, []):
                bk_obj_id, _ = inst_key.split("|")
                if bk_obj_id not in topo_dict:
                    topo_dict[bk_obj_id] = []
                if inst_key not in ["{}|{}".format(x["bk_obj_id"], x["bk_inst_id"]) for x in topo_dict[bk_obj_id]]:
                    topo_dict[bk_obj_id].append(inst_obj_dict[inst_key])
        for bk_obj_id in topo_dict:
            host[bk_obj_id] = topo_dict[bk_obj_id]


class GetHostWithoutBiz(Resource):
    class RequestSerializer(HostRequestSerializer):
        bk_tenant_id = serializers.CharField(label="租户ID")
        ips = serializers.ListField(label="IP组", required=False)
        bk_host_ids = serializers.ListField(label="主机ID组", required=False)
        ip = serializers.CharField(label="IP关键字", required=False)
        bk_cloud_ids = serializers.ListField(label="云区域ID组", required=False)
        limit = serializers.IntegerField(label="每页限制条数", max_value=500, default=500)
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False)

    @classmethod
    def convert_host(cls, host: dict[str, Any], **kwargs):
        return Host(host, **kwargs)

    def perform_request(self, params):
        # 如果查询条件存在但是为空，直接返回空数据
        if params.get("ips") == [] or params.get("bk_host_ids") == [] or params.get("ip") == "":
            return {"count": 0, "hosts": []}

        request_params = {
            "bk_tenant_id": params["bk_tenant_id"],
            "page": {"start": 0, "limit": params["limit"]},
            "fields": params["fields"],
        }
        filter_rules = []
        if params.get("ip"):
            if is_v6(params["ip"]):
                params["ip"] = exploded_ip(params["ip"])
                filter_rules.append({"field": "bk_host_innerip_v6", "operator": "contains", "value": params["ip"]})
            else:
                filter_rules.append({"field": "bk_host_innerip", "operator": "contains", "value": params["ip"]})
        if params.get("ips"):
            ipv4_list = []
            ipv6_list = []
            for ip in params["ips"]:
                if is_v6(ip):
                    ipv6_list.append(exploded_ip(ip))
                else:
                    ipv4_list.append(ip)
            if ipv4_list:
                filter_rules.append({"field": "bk_host_innerip", "operator": "in", "value": ipv4_list})
            if ipv6_list:
                filter_rules.append({"field": "bk_host_innerip_v6", "operator": "in", "value": ipv6_list})
        if params.get("bk_host_ids"):
            if params["bk_host_ids"]:
                filter_rules.append({"field": "bk_host_id", "operator": "in", "value": params["bk_host_ids"]})
            else:
                return {"count": 0, "hosts": []}

        if params.get("bk_cloud_ids"):
            filter_rules.append({"field": "bk_cloud_id", "operator": "in", "value": params["bk_cloud_ids"]})

        if filter_rules:
            request_params["host_property_filter"] = {"condition": "AND", "rules": filter_rules}

        if params.get("bk_biz_id"):
            request_params["bk_biz_id"] = params["bk_biz_id"]
            search_result = client.list_biz_hosts_topo(request_params)
            hosts = [
                self.convert_host(host["host"], bk_biz_id=request_params["bk_biz_id"], topo=host["topo"])
                for host in search_result["info"]
            ]
        else:
            search_result = client.list_hosts_without_biz(request_params)
            if search_result["info"]:
                relations = client.find_host_biz_relation(
                    bk_tenant_id=params["bk_tenant_id"],
                    bk_host_id=[host["bk_host_id"] for host in search_result["info"]],
                )
            else:
                relations = []
            biz_mapping = {r["bk_host_id"]: r["bk_biz_id"] for r in relations}
            hosts = []
            for host in search_result["info"]:
                if host["bk_host_id"] in biz_mapping:
                    host["bk_biz_id"] = biz_mapping[host["bk_host_id"]]
                    hosts.append(self.convert_host(host))

        return {
            "count": search_result["count"],
            "hosts": hosts,
        }


class GetHostWithoutBizV2(CacheResource, GetHostWithoutBiz):
    cache_type = CacheType.CC_BACKEND(timeout=60)

    @classmethod
    def convert_host(cls, host: dict[str, Any], **kwargs):
        host.update(kwargs)
        return host

    def perform_request(self, params):
        host_page = super().perform_request(params)
        if not host_page["hosts"]:
            return host_page

        clouds = api.cmdb.search_cloud_area()
        for host in host_page["hosts"]:
            _host_full_cloud(host, clouds)
        return host_page


class SearchObjectAttribute(Resource):
    bk_biz_id = serializers.IntegerField(label="业务ID")
    bk_obj_id = serializers.CharField(label="模型ID")
    include_custom_attr = serializers.BooleanField(label="是否包含业务自定义属性", default=False)

    HostFields = set(list(Host.Fields) + settings.HOST_DYNAMIC_FIELDS)

    def perform_request(self, params):
        include_custom_attr = params.pop("include_custom_attr", False)
        attrs = client.search_object_attribute(params)
        response_attrs = []
        for attr in attrs:
            if attr["bk_biz_id"] != 0 and not include_custom_attr:
                # 是否包含业务自定义属性，不包含的忽略
                continue
            if params["bk_obj_id"] == "host" and attr["bk_property_id"] not in self.HostFields:
                # 主机属性缓存仅缓存了一部分，不存在的暂时先不支持
                continue
            response_attrs.append(attr)
        return response_attrs


class SearchDynamicGroup(Resource):
    """
    查询动态分组
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        bk_obj_id = serializers.ChoiceField(label="模型ID", choices=["host", "set"])
        dynamic_group_ids = serializers.ListField(label="动态分组ID列表", required=False)
        with_count = serializers.BooleanField(label="是否返回分组数量", default=False)
        with_instance_id = serializers.BooleanField(label="是否返回分组实例ID", default=False)

    MAX_CONCURRENCY_NUMBER = 5

    def perform_request(self, params):
        query_params = {"bk_biz_id": params["bk_biz_id"], "condition": {"bk_obj_id": params["bk_obj_id"]}}

        # 分页查询动态分组
        dgs = batch_request(client.search_dynamic_group, params=query_params)
        dgs = [{"id": dg["id"], "name": dg["name"], "bk_obj_id": dg["bk_obj_id"]} for dg in dgs]

        if params.get("dynamic_group_ids") is not None:
            dgs = [dg for dg in dgs if dg["id"] in params["dynamic_group_ids"]]

        if params["bk_obj_id"] == "host":
            instance_field = "bk_host_id"
        else:
            instance_field = "bk_set_id"

        # 查询动态分组中的实例信息
        if params.get("with_count") or params.get("with_instance_id"):
            pool = ThreadPool(self.MAX_CONCURRENCY_NUMBER)
            tasks: dict[str, ApplyResult] = {}
            for dg in dgs:
                if params.get("with_instance_id"):
                    tasks[dg["id"]] = pool.apply_async(
                        batch_request,
                        args=(client.execute_dynamic_group,),
                        kwds={
                            "params": {
                                "bk_biz_id": params["bk_biz_id"],
                                "id": dg["id"],
                                "fields": [instance_field],
                                "page": {"sort": instance_field},
                            },
                        },
                    )
                else:
                    tasks[dg["id"]] = pool.apply_async(
                        client.execute_dynamic_group,
                        kwds={
                            "bk_biz_id": params["bk_biz_id"],
                            "id": dg["id"],
                            "fields": [instance_field],
                            "page": {"start": 0, "limit": 1},
                        },
                    )
            pool.close()
            pool.join()

            # 获取任务结果
            dg_counts = defaultdict(lambda: 0)
            dg_instance_ids = defaultdict(list)
            for dg_id, task in tasks.items():
                try:
                    result = task.get()
                except BKAPIError:
                    continue

                if params.get("with_instance_id"):
                    dg_counts[dg_id] = len(result)
                    for instance in result:
                        dg_instance_ids[dg_id].append(instance[instance_field])
                else:
                    dg_counts[dg_id] = result["count"]

            # 将分组实例数量添加到分组信息中
            if params.get("with_count"):
                for dg in dgs:
                    dg["count"] = dg_counts[dg["id"]]

            # 将分组实例ID添加到分组信息中
            if params.get("with_instance_id"):
                for dg in dgs:
                    dg["instance_ids"] = dg_instance_ids[dg["id"]]

        return dgs


class ExecuteDynamicGroup(Resource):
    """
    执行动态分组
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label=_("业务ID"))
        id = serializers.CharField(label=_("动态分组ID"))
        bk_obj_id = serializers.ChoiceField(label=_("对象ID"), choices=["host", "set"])

    def perform_request(self, params):
        fields = []
        if params["bk_obj_id"] == "host":
            fields = Host.Fields

        instances = batch_request(
            client.execute_dynamic_group,
            params={
                "bk_biz_id": params["bk_biz_id"],
                "id": params["id"],
                "fields": fields,
                "page": {"sort": "bk_host_id" if params["bk_obj_id"] == "host" else "bk_set_id"},
            },
        )

        if params["bk_obj_id"] == "host":
            return [Host(instance) for instance in instances]
        else:
            return [Set(**instance) for instance in instances]


class BatchExecuteDynamicGroup(Resource):
    """
    批量执行动态分组
    """

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label=_("业务ID"))
        ids = serializers.ListField(label=_("动态分组ID列表"), child=serializers.CharField(), allow_empty=False)
        bk_obj_id = serializers.ChoiceField(label=_("对象ID"), choices=["host", "set"])

    MAX_CONCURRENCY_NUMBER = 3

    def perform_request(self, params):
        pool = ThreadPool(self.MAX_CONCURRENCY_NUMBER)
        tasks: dict[str, ApplyResult] = {}
        for dg_id in params["ids"]:
            tasks[dg_id] = pool.apply_async(
                ExecuteDynamicGroup().request,
                kwds={"bk_biz_id": params["bk_biz_id"], "id": dg_id, "bk_obj_id": params["bk_obj_id"]},
            )
        pool.close()
        pool.join()

        results = {}
        for dg_id, task in tasks.items():
            try:
                results[task] = tasks[dg_id].get()
            except Exception as e:
                results[task] = []
                logging.exception(f"execute dynamic group({dg_id}) failed, error: {e}")
        return results

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import itertools
import json
import logging
import operator
import sys
from collections.abc import Callable
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import caches
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from opentelemetry.semconv.resource import ResourceAttributes
from opentelemetry.semconv.trace import SpanAttributes

from apm.constants import (
    GLOBAL_CONFIG_BK_BIZ_ID,
    PLATFORM_METRIC_DIMENSION_FILED,
    ConfigTypes,
    DiscoverRuleType,
)
from bkmonitor.utils.db import JsonField
from constants.apm import OtlpKey, SpanKindKey, TrpcAttributes

logger = logging.getLogger("apm")
mem_cache = caches["locmem"]


class ApmTopoDiscoverRule(models.Model):
    # topo发现类型 http rpc
    TOPO_SERVICE = "service"
    # db messaging
    TOPO_COMPONENT = "component"
    # remote_service
    TOPO_REMOTE_SERVICE = "remote_service"
    # instance_key
    DEFAULT_SERVICE_INSTANCE_KEY = OtlpKey.get_resource_key(ResourceAttributes.SERVICE_NAME)
    DEFAULT_COMPONENT_INSTANCE_KEY = (
        f"{OtlpKey.get_attributes_key(SpanAttributes.NET_PEER_NAME)},"
        f"{OtlpKey.get_attributes_key(SpanAttributes.NET_PEER_IP)},"
        f"{OtlpKey.get_attributes_key(SpanAttributes.NET_PEER_PORT)}"
    )

    DEFAULT_ENDPOINT_KEY = OtlpKey.SPAN_NAME

    # rule = category 枚举值 ↓
    APM_TOPO_CATEGORY_HTTP = "http"
    APM_TOPO_CATEGORY_RPC = "rpc"
    APM_TOPO_CATEGORY_DB = "db"
    APM_TOPO_CATEGORY_MESSAGING = "messaging"
    APM_TOPO_CATEGORY_ASYNC_BACKEND = "async_backend"
    APM_TOPO_CATEGORY_OTHER = "other"

    # rule = system 枚举值 ↓
    APM_TOPO_FRAMEWORK_TRPC = "trpc"
    APM_TOPO_FRAMEWORK_GRPC = "grpc"

    # rule = platform 枚举值 ↓
    APM_TOPO_PLATFORM_K8S = "k8s"
    APM_TOPO_PLATFORM_NODE = "node"

    # rule = sdk 枚举值 ↓
    APM_TOPO_SDK_SDK = "sdk"

    APM_TOPO_CATEGORY_CHOICES = (
        (APM_TOPO_CATEGORY_HTTP, "http"),
        (APM_TOPO_CATEGORY_RPC, _("远程过程调用")),
        (APM_TOPO_CATEGORY_DB, _("数据库")),
        (APM_TOPO_CATEGORY_MESSAGING, _("消息队列")),
        (APM_TOPO_CATEGORY_ASYNC_BACKEND, _("后台任务")),
        (APM_TOPO_CATEGORY_OTHER, _("其他")),
    )

    HTTP_PREDICATE_KEY = OtlpKey.get_attributes_key(SpanAttributes.HTTP_METHOD)
    RPC_PREDICATE_KEY = OtlpKey.get_attributes_key(SpanAttributes.RPC_SYSTEM)
    DB_PREDICATE_KEY = OtlpKey.get_attributes_key(SpanAttributes.DB_SYSTEM)
    MESSAGING_PREDICATE_KEY = OtlpKey.get_attributes_key(SpanAttributes.MESSAGING_SYSTEM)
    ASYNC_BACKEND_PREDICATE_KEY = OtlpKey.get_attributes_key(SpanAttributes.MESSAGING_DESTINATION)

    # key for framework = trpc
    TRPC_PREDICATE_KEY = OtlpKey.get_attributes_key(TrpcAttributes.TRPC_NAMESPACE)
    # key for platform = k8s (k8部署 判断 k8s 部署有多个字段)
    PLATFORM_K8S_CLUSTER_ID_KEY = OtlpKey.get_resource_key("k8s.bcs.cluster.id")
    PLATFORM_K8S_POD_NAME_KEY = OtlpKey.get_resource_key("k8s.pod.name")
    PLATFORM_K8S_NAMESPACE_KEY = OtlpKey.get_resource_key("k8s.namespace.name")
    PLATFORM_K8S_PREDICATE_KEY = ",".join(
        [PLATFORM_K8S_CLUSTER_ID_KEY, PLATFORM_K8S_POD_NAME_KEY, PLATFORM_K8S_NAMESPACE_KEY]
    )
    # key for platform = system (物理机部署)
    PLATFORM_NODE_PREDICATE_KEY = OtlpKey.get_resource_key("net.host.ip")
    # key for SDK
    SDK_PREDICATE_KEY = OtlpKey.get_resource_key(ResourceAttributes.TELEMETRY_SDK_NAME)

    COMMON_RULE = [
        {
            "category_id": APM_TOPO_CATEGORY_DB,
            "endpoint_key": DEFAULT_ENDPOINT_KEY,
            "instance_key": f"{DB_PREDICATE_KEY},{DEFAULT_COMPONENT_INSTANCE_KEY}",
            "topo_kind": TOPO_COMPONENT,
            "predicate_key": DB_PREDICATE_KEY,
            "sort": 0,
            "type": DiscoverRuleType.CATEGORY.value,
        },
        {
            # messaging 优先级比 异步任务高
            # 因为 messaging.destination 字段会存在于消息队列和异步任务中
            "category_id": APM_TOPO_CATEGORY_MESSAGING,
            "endpoint_key": DEFAULT_ENDPOINT_KEY,
            "instance_key": f"{MESSAGING_PREDICATE_KEY},{DEFAULT_COMPONENT_INSTANCE_KEY}",
            "topo_kind": TOPO_COMPONENT,
            "predicate_key": MESSAGING_PREDICATE_KEY,
            "sort": 1,
            "type": DiscoverRuleType.CATEGORY.value,
        },
        {
            "category_id": APM_TOPO_CATEGORY_ASYNC_BACKEND,
            "endpoint_key": DEFAULT_ENDPOINT_KEY,
            "instance_key": DEFAULT_SERVICE_INSTANCE_KEY,
            "topo_kind": TOPO_SERVICE,
            "predicate_key": ASYNC_BACKEND_PREDICATE_KEY,
            "sort": 2,
            "type": DiscoverRuleType.CATEGORY.value,
        },
        {
            "category_id": APM_TOPO_CATEGORY_RPC,
            "endpoint_key": DEFAULT_ENDPOINT_KEY,
            "instance_key": DEFAULT_SERVICE_INSTANCE_KEY,
            "topo_kind": TOPO_SERVICE,
            "predicate_key": TRPC_PREDICATE_KEY,
            "sort": 3,
            "type": DiscoverRuleType.CATEGORY.value,
        },
        {
            "category_id": APM_TOPO_CATEGORY_RPC,
            "endpoint_key": DEFAULT_ENDPOINT_KEY,
            "instance_key": DEFAULT_SERVICE_INSTANCE_KEY,
            "topo_kind": TOPO_SERVICE,
            "predicate_key": RPC_PREDICATE_KEY,
            "sort": 4,
            "type": DiscoverRuleType.CATEGORY.value,
        },
        {
            "category_id": APM_TOPO_CATEGORY_HTTP,
            "endpoint_key": DEFAULT_ENDPOINT_KEY,
            "instance_key": DEFAULT_SERVICE_INSTANCE_KEY,
            "topo_kind": TOPO_SERVICE,
            "predicate_key": HTTP_PREDICATE_KEY,
            "sort": 5,
            "type": DiscoverRuleType.CATEGORY.value,
        },
        {
            "category_id": APM_TOPO_CATEGORY_OTHER,
            "endpoint_key": DEFAULT_ENDPOINT_KEY,
            "instance_key": DEFAULT_SERVICE_INSTANCE_KEY,
            "topo_kind": TOPO_SERVICE,
            "predicate_key": "",
            "sort": 6,
            "type": DiscoverRuleType.CATEGORY.value,
        },
        {
            "category_id": APM_TOPO_FRAMEWORK_TRPC,
            "endpoint_key": "",
            "instance_key": TRPC_PREDICATE_KEY,
            "topo_kind": TOPO_SERVICE,
            "predicate_key": TRPC_PREDICATE_KEY,
            "sort": 0,
            "type": DiscoverRuleType.SYSTEM.value,
        },
        {
            "category_id": APM_TOPO_FRAMEWORK_GRPC,
            "endpoint_key": "",
            "instance_key": RPC_PREDICATE_KEY,
            "topo_kind": TOPO_SERVICE,
            "predicate_key": RPC_PREDICATE_KEY,
            "sort": 1,
            "type": DiscoverRuleType.SYSTEM.value,
        },
        {
            "category_id": APM_TOPO_PLATFORM_K8S,
            "endpoint_key": "",
            "instance_key": PLATFORM_K8S_PREDICATE_KEY,
            "topo_kind": TOPO_SERVICE,
            "predicate_key": PLATFORM_K8S_PREDICATE_KEY,
            "sort": 0,
            "type": DiscoverRuleType.PLATFORM.value,
        },
        {
            "category_id": APM_TOPO_PLATFORM_NODE,
            "endpoint_key": "",
            "instance_key": PLATFORM_NODE_PREDICATE_KEY,
            "topo_kind": TOPO_SERVICE,
            "predicate_key": PLATFORM_NODE_PREDICATE_KEY,
            "sort": 1,
            "type": DiscoverRuleType.PLATFORM.value,
        },
        {
            "category_id": "",
            "endpoint_key": "",
            "instance_key": OtlpKey.get_resource_key("target"),
            "topo_kind": TOPO_SERVICE,
            "predicate_key": SDK_PREDICATE_KEY,
            "sort": 0,
            "type": DiscoverRuleType.SDK.value,
        },
    ]
    PREDICATE_OP_EXISTS = "exists"
    PREDICATE_OP_EQ = "="
    PREDICATE_OP_NOT_EQ = "!="
    DEFAULT_PREDICATE_OP_VALUE = ""

    # 0 全平台通用规则
    bk_biz_id = models.IntegerField("业务id")
    app_name = models.CharField("应用名称", max_length=128)
    # http,rpc,db.messaging
    category_id = models.CharField("分类名称", max_length=128, null=True)
    # 接口字段，如果没有特殊要求统一为span_name
    endpoint_key = models.CharField("接口字段", max_length=255, null=True)
    instance_key = models.CharField("实例字段", max_length=255, null=True)
    topo_kind = models.CharField("topo发现类型", max_length=50, null=True)
    predicate_key = models.CharField("判断字段", max_length=128, null=True)
    sort = models.IntegerField("排序", default=0)
    type = models.CharField(
        "规则类型", max_length=32, choices=DiscoverRuleType.choices, default=DiscoverRuleType.CATEGORY.value
    )

    @classmethod
    def get_application_rule(cls, bk_biz_id, app_name, _type=DiscoverRuleType.CATEGORY.value):
        # 增加一层内存缓存，避免频繁请求DB
        cache_key = f"ApmTopoDiscoverRule::{bk_biz_id}::{app_name}::{_type}"
        rules = mem_cache.get(cache_key)
        if rules is not None:
            return rules

        filter_args = {}
        if _type != "all":
            filter_args["type"] = _type

        app_rules = cls.objects.filter(Q(bk_biz_id=bk_biz_id) & Q(app_name=app_name), **filter_args).order_by("sort")
        global_rules = cls.objects.filter(Q(bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID), **filter_args).order_by("sort")
        rules = list(app_rules) + list(global_rules)

        # 内存缓存可一直保留，直到进程退出，估这里保留默认的 timeout 过期即可
        mem_cache.set(cache_key, rules)
        return rules

    @classmethod
    def init_builtin_config(cls):
        create_instances = []
        update_instances = []

        exists_instances = {
            (i.category_id, i.predicate_key, i.type): i.id
            for i in cls.objects.filter(bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID)
        }

        for common_rule in cls.COMMON_RULE:
            key = (common_rule["category_id"], common_rule["predicate_key"], common_rule["type"])
            if key in exists_instances:
                update_instances.append(
                    cls(id=exists_instances[key], bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID, app_name="", **common_rule)
                )
                exists_instances.pop(key)
            else:
                create_instances.append(cls(bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID, app_name="", **common_rule))

        cls.objects.bulk_create(create_instances)
        cls.objects.bulk_update(
            update_instances, fields=["endpoint_key", "instance_key", "topo_kind", "predicate_key", "sort", "type"]
        )
        cls.objects.filter(id__in=[v for _, v in exists_instances.items()]).delete()


class ApmInstanceDiscover(models.Model):
    COMMON_DISCOVERY_KEYS = [
        OtlpKey.get_resource_key(ResourceAttributes.TELEMETRY_SDK_LANGUAGE),
        OtlpKey.get_resource_key(ResourceAttributes.SERVICE_NAME),
        OtlpKey.get_resource_key(SpanAttributes.NET_HOST_NAME),
        OtlpKey.get_resource_key(SpanAttributes.NET_HOST_IP),
        OtlpKey.get_resource_key(SpanAttributes.NET_HOST_PORT),
    ]

    # 0 为全局
    bk_biz_id = models.IntegerField("业务id")
    app_name = models.CharField("应用名称", max_length=255)
    discover_key = models.CharField("应用名称", max_length=255)
    # 同rank按字典序
    rank = models.IntegerField("rank")

    class Meta:
        ordering = ["rank", "discover_key"]

    @classmethod
    def init_builtin_config(cls):
        objs = []
        for rank, discover_key in enumerate(cls.COMMON_DISCOVERY_KEYS):
            qs = cls.objects.filter(discover_key=discover_key, bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID)
            if qs.exists():
                cls.objects.update(rank=rank)
            objs.append(cls(bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID, discover_key=discover_key, rank=rank, app_name=""))
        cls.objects.bulk_create(objs)

    @classmethod
    def refresh_config(cls, bk_biz_id, app_name, instance_name_config):
        configs = cls.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).order_by("rank")
        delete_configs = {
            key: [i.id for i in item] for key, item in itertools.groupby(configs, operator.attrgetter("discover_key"))
        }
        instances = []
        for rank, discover_key in enumerate(instance_name_config):
            qs = cls.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name, discover_key=discover_key)
            if qs.exists():
                qs.update(rank=rank)
                del delete_configs[discover_key]
            else:
                instances.append(cls(bk_biz_id=bk_biz_id, app_name=app_name, discover_key=discover_key, rank=rank))

        cls.objects.bulk_create(instances)
        cls.objects.filter(id__in=itertools.chain(*[ids for _, ids in delete_configs.items()])).delete()

    @classmethod
    def delete_config(cls, bk_biz_id, app_name):
        cls.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).delete()

    @classmethod
    def get_biz_config(cls, bk_biz_id):
        if cls.objects.filter(bk_biz_id=bk_biz_id).exists():
            return cls.objects.filter(bk_biz_id=bk_biz_id)
        return cls.objects.filter(bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID)

    def to_json(self):
        return {"discover_key": self.discover_key, "rank": self.rank}


class ApmMetricDimension(models.Model):
    SPAN_KIND_SERVER = "SPAN_KIND_SERVER"
    SPAN_KIND_CLIENT = "SPAN_KIND_CLIENT"
    SPAN_KIND_PRODUCER = "SPAN_KIND_PRODUCER"
    SPAN_KIND_CONSUMER = "SPAN_KIND_CONSUMER"

    DEFAULT_PREDICATE_KEY = ""

    COMMON_DIMENSION_KEYS = [
        OtlpKey.get_resource_key(OtlpKey.BK_INSTANCE_ID),
        OtlpKey.SPAN_NAME,
        OtlpKey.KIND,
        OtlpKey.STATUS_CODE,
        OtlpKey.get_resource_key(ResourceAttributes.SERVICE_NAME),
        OtlpKey.get_resource_key(ResourceAttributes.SERVICE_VERSION),
        OtlpKey.get_resource_key(ResourceAttributes.TELEMETRY_SDK_NAME),
        OtlpKey.get_resource_key(ResourceAttributes.TELEMETRY_SDK_VERSION),
        OtlpKey.get_resource_key(ResourceAttributes.TELEMETRY_SDK_LANGUAGE),
        OtlpKey.get_attributes_key(SpanAttributes.PEER_SERVICE),
        OtlpKey.get_attributes_key(OtlpKey.APDEX_TYPE),
    ]

    if settings.APM_IS_ADD_PLATFORM_METRIC_DIMENSION_CONFIG:
        COMMON_DIMENSION_KEYS.extend(PLATFORM_METRIC_DIMENSION_FILED)

    SERVER_DIMENSION_KEYS = [
        {"predicate_key": DEFAULT_PREDICATE_KEY, "dimensions": []},
        {
            "predicate_key": ApmTopoDiscoverRule.HTTP_PREDICATE_KEY,
            "dimensions": [
                OtlpKey.get_attributes_key(SpanAttributes.HTTP_SERVER_NAME),
                OtlpKey.get_attributes_key(SpanAttributes.HTTP_METHOD),
                OtlpKey.get_attributes_key(SpanAttributes.HTTP_SCHEME),
                OtlpKey.get_attributes_key(SpanAttributes.HTTP_FLAVOR),
                OtlpKey.get_attributes_key(SpanAttributes.HTTP_STATUS_CODE),
            ],
        },
        {
            "predicate_key": ApmTopoDiscoverRule.RPC_PREDICATE_KEY,
            "dimensions": [
                OtlpKey.get_attributes_key(SpanAttributes.RPC_METHOD),
                OtlpKey.get_attributes_key(SpanAttributes.RPC_SERVICE),
                OtlpKey.get_attributes_key(SpanAttributes.RPC_SYSTEM),
                OtlpKey.get_attributes_key(SpanAttributes.RPC_GRPC_STATUS_CODE),
            ],
        },
    ]

    CLIENT_DIMENSION_KEYS = [
        {"predicate_key": DEFAULT_PREDICATE_KEY, "dimensions": []},
        {
            "predicate_key": ApmTopoDiscoverRule.HTTP_PREDICATE_KEY,
            "dimensions": [
                OtlpKey.get_attributes_key(SpanAttributes.HTTP_METHOD),
                OtlpKey.get_attributes_key(SpanAttributes.HTTP_STATUS_CODE),
            ],
        },
        {
            "predicate_key": ApmTopoDiscoverRule.RPC_PREDICATE_KEY,
            "dimensions": [
                OtlpKey.get_attributes_key(SpanAttributes.RPC_METHOD),
                OtlpKey.get_attributes_key(SpanAttributes.RPC_SERVICE),
                OtlpKey.get_attributes_key(SpanAttributes.RPC_SYSTEM),
                OtlpKey.get_attributes_key(SpanAttributes.RPC_GRPC_STATUS_CODE),
            ],
        },
        {
            "predicate_key": ApmTopoDiscoverRule.DB_PREDICATE_KEY,
            "dimensions": [
                OtlpKey.get_attributes_key(SpanAttributes.DB_NAME),
                OtlpKey.get_attributes_key(SpanAttributes.DB_OPERATION),
                OtlpKey.get_attributes_key(SpanAttributes.DB_SYSTEM),
                OtlpKey.get_attributes_key(SpanAttributes.NET_PEER_NAME),
                OtlpKey.get_attributes_key(SpanAttributes.NET_PEER_IP),
                OtlpKey.get_attributes_key(SpanAttributes.NET_PEER_PORT),
            ],
        },
    ]

    if settings.APM_TRPC_ENABLED:
        trpc_metric_dimensions = {
            "predicate_key": ApmTopoDiscoverRule.TRPC_PREDICATE_KEY,
            "dimensions": [
                OtlpKey.get_attributes_key(TrpcAttributes.TRPC_NAMESPACE),
                OtlpKey.get_attributes_key(TrpcAttributes.TRPC_CALLER_SERVICE),
                OtlpKey.get_attributes_key(TrpcAttributes.TRPC_CALLEE_SERVICE),
                OtlpKey.get_attributes_key(TrpcAttributes.TRPC_CALLEE_METHOD),
                OtlpKey.get_attributes_key(TrpcAttributes.TRPC_STATUS_TYPE),
                OtlpKey.get_attributes_key(TrpcAttributes.TRPC_STATUS_CODE),
            ],
        }
        CLIENT_DIMENSION_KEYS.append(trpc_metric_dimensions)
        SERVER_DIMENSION_KEYS.append(trpc_metric_dimensions)

    PRODUCER_DIMENSION_KEYS = [
        {"predicate_key": DEFAULT_PREDICATE_KEY, "dimensions": []},
        {
            "predicate_key": ApmTopoDiscoverRule.MESSAGING_PREDICATE_KEY,
            "dimensions": [
                OtlpKey.get_attributes_key(SpanAttributes.MESSAGING_SYSTEM),
                OtlpKey.get_attributes_key(SpanAttributes.MESSAGING_DESTINATION),
                OtlpKey.get_attributes_key(SpanAttributes.MESSAGING_DESTINATION_KIND),
                OtlpKey.get_attributes_key(SpanAttributes.NET_PEER_NAME),
                OtlpKey.get_attributes_key(SpanAttributes.NET_PEER_IP),
                OtlpKey.get_attributes_key(SpanAttributes.NET_PEER_PORT),
                OtlpKey.get_attributes_key("celery.action"),
                OtlpKey.get_attributes_key("celery.task_name"),
            ],
        },
    ]

    CONSUMER_DIMENSION_KEYS = [
        {"predicate_key": DEFAULT_PREDICATE_KEY, "dimensions": []},
        {
            "predicate_key": ApmTopoDiscoverRule.MESSAGING_PREDICATE_KEY,
            "dimensions": [
                OtlpKey.get_attributes_key(SpanAttributes.NET_PEER_NAME),
                OtlpKey.get_attributes_key(SpanAttributes.NET_PEER_IP),
                OtlpKey.get_attributes_key(SpanAttributes.NET_PEER_PORT),
                OtlpKey.get_attributes_key(SpanAttributes.MESSAGING_SYSTEM),
                OtlpKey.get_attributes_key("celery.state"),
                OtlpKey.get_attributes_key("celery.action"),
            ],
        },
    ]

    PREDICATE_OP_EXISTS = "exists"
    PREDICATE_OP_EQ = "="
    DEFAULT_PREDICATE_OP_VALUE = ""

    # 0 全平台通用规则
    bk_biz_id = models.IntegerField("业务id")
    app_name = models.CharField("应用名称", max_length=128)
    span_kind = models.CharField("提取kind", max_length=50)
    predicate_key = models.CharField("判断字段", max_length=128)
    dimension_key = models.CharField("维度字段名称", max_length=128)

    @classmethod
    def init_builtin_config(cls):
        cls.init_metric_dimensions(cls.SPAN_KIND_SERVER, cls.SERVER_DIMENSION_KEYS, cls.COMMON_DIMENSION_KEYS)
        cls.init_metric_dimensions(cls.SPAN_KIND_CLIENT, cls.CLIENT_DIMENSION_KEYS, cls.COMMON_DIMENSION_KEYS)
        cls.init_metric_dimensions(cls.SPAN_KIND_PRODUCER, cls.PRODUCER_DIMENSION_KEYS, cls.COMMON_DIMENSION_KEYS)
        cls.init_metric_dimensions(cls.SPAN_KIND_CONSUMER, cls.CONSUMER_DIMENSION_KEYS, cls.COMMON_DIMENSION_KEYS)

    @classmethod
    def init_metric_dimensions(cls, kind, kind_items, common_dimensions):
        logger.info(f"[init metric dimensions] span_kind: {kind} ")
        objs = []
        bk_biz_id = GLOBAL_CONFIG_BK_BIZ_ID
        app_name = ""

        mapping = cls.list_exists_mappings(bk_biz_id, app_name, kind)

        for item in kind_items:
            for dimension in common_dimensions:
                instance = cls.objects.filter(
                    span_kind=kind,
                    bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID,
                    predicate_key=item["predicate_key"],
                    dimension_key=dimension,
                    app_name="",
                ).first()

                if instance:
                    mapping.pop((instance.predicate_key, instance.dimension_key), None)
                    continue

                objs.append(
                    cls(
                        span_kind=kind,
                        bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID,
                        predicate_key=item["predicate_key"],
                        dimension_key=dimension,
                        app_name="",
                    )
                )

            for dimension in item["dimensions"]:
                instance = cls.objects.filter(
                    span_kind=kind,
                    bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID,
                    predicate_key=item["predicate_key"],
                    dimension_key=dimension,
                    app_name="",
                ).first()

                if instance:
                    mapping.pop((instance.predicate_key, instance.dimension_key), None)
                    continue
                objs.append(
                    cls(
                        span_kind=kind,
                        bk_biz_id=GLOBAL_CONFIG_BK_BIZ_ID,
                        predicate_key=item["predicate_key"],
                        dimension_key=dimension,
                        app_name="",
                    )
                )

        cls.objects.bulk_create(objs)
        cls.objects.filter(id__in=list(itertools.chain(*mapping.values()))).delete()

        logger.info(f"[init metric dimensions] create dimensions: {len(objs)} ")
        logger.info(f"[init metric dimensions] delete dimensions keys: {list(mapping.keys())} ")

    @classmethod
    def list_exists_mappings(cls, bk_biz_id, app_name, kind):
        res = {}
        datas = cls.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name, span_kind=kind)
        for item in datas:
            res.setdefault((item.predicate_key, item.dimension_key), []).append(item.id)

        return res

    @classmethod
    def refresh_config(cls, bk_biz_id, app_name, dimension_configs):
        instances = []
        if not dimension_configs:
            return

        for item in dimension_configs:
            for dimension in item["dimensions"]:
                qs = cls.objects.filter(
                    bk_biz_id=bk_biz_id,
                    app_name=app_name,
                    span_kind=item["span_kind"],
                    predicate_key=item["predicate_key"],
                    dimension_key=dimension,
                )
                if qs.exists():
                    continue
                instances.append(
                    cls(
                        bk_biz_id=bk_biz_id,
                        app_name=app_name,
                        span_kind=item["span_kind"],
                        predicate_key=item["predicate_key"],
                        dimension_key=dimension,
                    )
                )

        cls.objects.bulk_create(instances)

    @classmethod
    def delete_config(cls, bk_biz_id, app_name):
        cls.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).delete()

    @classmethod
    def get_biz_config(cls, bk_biz_id):
        return cls.objects.filter(bk_biz_id__in=[bk_biz_id, GLOBAL_CONFIG_BK_BIZ_ID])

    def to_json(self):
        return {
            "bk_biz_id": self.bk_biz_id,
            "app_name": self.app_name,
            "span_kind": self.span_kind,
            "predicate_key": self.predicate_key,
            "dimension_key": self.dimension_key,
        }


class RemoteServiceDiscover(models.Model):
    # 0 全平台通用规则
    bk_biz_id = models.IntegerField("业务id")
    app_name = models.CharField("应用名称", max_length=128)
    span_kind = models.CharField("提取kind", max_length=50)
    predicate_key = models.CharField("判断字段", max_length=128)
    match_key = models.CharField("匹配key", max_length=128)
    match_op = models.CharField("匹配操作", max_length=20)
    match_value = models.CharField("匹配值", max_length=255)
    peer_service_name = models.CharField("远程服务名称", max_length=128)


class AppConfigBase(models.Model):
    APP_LEVEL = "app_level"
    SERVICE_LEVEL = "service_level"
    INSTANCE_LEVEL = "instance_level"

    REFRESH_CONFIG_KEYS = None
    UNIQUE_KEYS = None

    bk_biz_id = models.IntegerField("业务id")
    app_name = models.CharField("应用名称", max_length=128)
    config_level = models.CharField("配置级别", max_length=50)
    config_key = models.CharField("配置key", max_length=255)

    class Meta:
        abstract = True

    @classmethod
    def refresh_config(cls, bk_biz_id, app_name, config_level, config_key, refresh_configs, need_delete_config=True):
        create_objs = []
        exist_ids = []
        if need_delete_config:
            exist_ids = list(
                cls.objects.filter(
                    bk_biz_id=bk_biz_id, app_name=app_name, config_key=config_key, config_level=config_level
                ).values_list("id", flat=True)
            )
        for refresh_config in refresh_configs:
            unique_params = {
                "bk_biz_id": bk_biz_id,
                "app_name": app_name,
                "config_level": config_level,
                "config_key": config_key,
            }
            if cls.UNIQUE_KEYS:
                for unique_key in cls.UNIQUE_KEYS:
                    unique_params[unique_key] = refresh_config[unique_key]

            obj = cls.objects.filter(**unique_params)
            obj_ids = obj.values_list("id", flat=True)
            exist_ids = [i for i in exist_ids if i not in obj_ids]

            if obj.exists():
                obj = obj.first()
                for key in cls.REFRESH_CONFIG_KEYS:
                    setattr(obj, key, refresh_config[key])
                obj.save()
                repeat_ids = [i for i in obj_ids if i != obj.id]
                if repeat_ids:
                    cls.objects.filter(id__in=repeat_ids).delete()
                    logger.info(f"[AppConfigBase] delete repeat ids in {unique_params}")
                continue
            create_params = {
                "bk_biz_id": bk_biz_id,
                "app_name": app_name,
                "config_level": config_level,
                "config_key": config_key,
                **refresh_config,
            }
            create_objs.append(cls(**create_params))
        cls.objects.bulk_create(create_objs)
        cls.objects.filter(id__in=exist_ids).delete()
        logger.info(f"[AppConfigBase] {bk_biz_id} {app_name} create {len(create_objs)} delete: {len(exist_ids)}")

    @classmethod
    def delete_config(cls, bk_biz_id, app_name, delete_configs):
        delete_ids = []
        for delete_config in delete_configs:
            unique_params = {
                "bk_biz_id": bk_biz_id,
                "app_name": app_name,
                "config_level": delete_config["config_level"],
                "config_key": delete_config["config_key"],
            }
            if cls.UNIQUE_KEYS:
                for unique_key in cls.UNIQUE_KEYS:
                    unique_params[unique_key] = delete_config[unique_key]
            delete_ids.extend([obj.id for obj in cls.objects.filter(**unique_params)])
        cls.objects.filter(id__in=delete_ids).delete()

    @classmethod
    def configs(cls, bk_biz_id, app_name, config_level):
        return cls.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name, config_level=config_level)

    @classmethod
    def service_configs(cls, bk_biz_id, app_name):
        return cls.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name, config_level=cls.SERVICE_LEVEL)

    @classmethod
    def application_configs(cls, bk_biz_id, app_name):
        return cls.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name, config_level=cls.APP_LEVEL)

    @classmethod
    def instance_configs(cls, bk_biz_id, app_name):
        return cls.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name, config_level=cls.INSTANCE_LEVEL)

    def to_json(self):
        return {"config_level": self.config_level, "config_key": self.config_key, **self.to_config_json()}

    def to_config_json(self):
        return {}


class ApdexConfig(AppConfigBase):
    REFRESH_CONFIG_KEYS = ["span_kind", "predicate_key", "apdex_t"]
    UNIQUE_KEYS = ["span_kind", "predicate_key"]

    span_kind = models.CharField("提取kind", max_length=50)
    predicate_key = models.CharField("判断字段", max_length=128)
    apdex_t = models.IntegerField("apdex_t", default=100)

    def to_config_json(self):
        return {
            "kind": self.span_kind,
            "metric_name": "bk_apm_duration",
            "destination": "apdex_type",
            "predicate_key": self.predicate_key,
            "apdex_t": self.apdex_t,
        }


class SamplerConfig(AppConfigBase):
    REFRESH_CONFIG_KEYS = ["sampler_type", "sampling_percentage"]

    sampler_type = models.CharField("采样类型", default="random", max_length=64)
    sampling_percentage = models.IntegerField("采样百分比", default=100)

    def to_config_json(self):
        return {
            "name": f"sampler/{self.sampler_type}",
            "type": self.sampler_type,
            "sampling_percentage": self.sampling_percentage,
        }


class CustomServiceConfig(AppConfigBase):
    REFRESH_CONFIG_KEYS = ["name", "type", "rule", "match_type"]

    DISCOVER_KEYS = {
        "http": {
            # http类型的远程服务发现规则
            "predicate_key": OtlpKey.get_attributes_key(SpanAttributes.HTTP_METHOD),
            "span_kind": SpanKindKey.CLIENT,
            "match_key": OtlpKey.get_attributes_key(SpanAttributes.HTTP_URL),
        }
    }

    MATCH_GROUPS = {
        # 远程服务发现match_groups配置
        "auto": {"http": {"peer_service": {"destination": "peer.service"}, "span_name": {"destination": "span_name"}}},
        "manual": {"http": {"service": {"destination": "peer.service"}, "path": {"destination": "span_name"}}},
    }

    type = models.CharField(max_length=32, verbose_name="类型")
    name = models.CharField(max_length=258, verbose_name="名称", null=True)
    rule = JsonField(verbose_name="匹配规则")
    match_type = models.CharField(max_length=32, verbose_name="匹配类型")


def parse_rpc_histogram_buckets(value: str) -> list[dict]:
    """按监控项和基础指标名精确匹配，分桶边界沿用 SDK 单位。"""
    try:
        rules = json.loads(value)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValidationError(_("RPC 分桶配置必须是合法的 JSON 数组")) from exc
    if not isinstance(rules, list) or len(rules) > 50:
        raise ValidationError(_("RPC 分桶配置必须是最多 50 条规则的数组"))

    seen: set[tuple[str, str]] = set()
    for rule in rules:
        if not isinstance(rule, dict) or rule.keys() not in (
            {"metric_name", "buckets"},
            {"monitor_name", "metric_name", "buckets"},
        ):
            raise ValidationError(_("规则必须包含 metric_name 和 buckets，自定义指标还需 monitor_name"))
        for key in ("monitor_name", "metric_name"):
            if key not in rule:
                continue
            name = rule[key].strip() if isinstance(rule[key], str) else ""
            if not 1 <= len(name) <= 255:
                raise ValidationError(_("%s 必须是 1~255 个字符的字符串") % key)
            rule[key] = name
        if rule["metric_name"].endswith("_bucket"):
            raise ValidationError(_("metric_name 请填写不含 _bucket 后缀的基础指标名"))
        if "monitor_name" not in rule and rule["metric_name"] not in (
            "rpc_client_handled_seconds",
            "rpc_server_handled_seconds",
        ):
            raise ValidationError(_("自定义指标必须指定 monitor_name"))
        pair = (rule.get("monitor_name", ""), rule["metric_name"])
        if pair in seen:
            raise ValidationError(_("monitor_name 和 metric_name 组合不能重复"))
        seen.add(pair)

        buckets = rule["buckets"]
        if not isinstance(buckets, list) or not 1 <= len(buckets) <= 50:
            raise ValidationError(_("buckets 必须是包含 1~50 个边界值的数组"))
        previous: int | float = 0
        for boundary in buckets:
            if (
                type(boundary) not in (int, float)
                or not previous < boundary <= sys.float_info.max
                or float(boundary) <= float(previous)
            ):
                raise ValidationError(_("分桶边界必须是严格递增的有限正数"))
            previous = boundary
    return rules


@dataclass(frozen=True)
class SDKConfigItem:
    domain: str
    key: str
    levels: tuple[str, ...]
    parse: Callable[[str], object]


class NormalTypeValueConfig(AppConfigBase):
    """
    TYPE-VALUE配置
    """

    REFRESH_CONFIG_KEYS = ["value"]
    UNIQUE_KEYS = ["type"]

    type = models.CharField("配置类型", choices=ConfigTypes.choices(), max_length=32)
    value = models.TextField("配置值")

    # Admin 校验和快照发布共用配置项定义，SDK 协议名由 Collector 适配。
    SDK_CONFIG_ITEMS = {
        ConfigTypes.RPC_HISTOGRAM_BUCKETS: SDKConfigItem(
            domain="rpc",
            key="histogram_buckets",
            levels=(AppConfigBase.APP_LEVEL, AppConfigBase.SERVICE_LEVEL),
            parse=parse_rpc_histogram_buckets,
        ),
    }

    def clean(self) -> None:
        super().clean()
        item = self.SDK_CONFIG_ITEMS.get(self.type)
        if item is None:
            return

        from apm.models.application import ApmApplication

        if self.config_level not in item.levels:
            raise ValidationError(_("该配置项不支持当前配置级别"))
        if self.config_level == self.APP_LEVEL:
            if self.config_key != self.app_name:
                raise ValidationError(_("应用级配置 key 必须为应用名称"))
        elif self.config_level == self.SERVICE_LEVEL:
            if not self.config_key or not self.config_key.strip():
                raise ValidationError(_("服务级配置 key 必须为服务名"))
            self.config_key = self.config_key.strip()
        if not ApmApplication.objects.filter(bk_biz_id=self.bk_biz_id, app_name=self.app_name).exists():
            raise ValidationError(_("指定业务下的应用不存在"))
        configs = self.configs(self.bk_biz_id, self.app_name, self.config_level).filter(
            config_key=self.config_key, type=self.type
        )
        if configs.exclude(pk=self.pk).exists():
            raise ValidationError(_("该作用域已有同类型配置，请编辑原配置"))
        try:
            parsed = item.parse(self.value)
        except ValidationError as exc:
            raise ValidationError({"value": exc}) from exc
        self.value = json.dumps(parsed, ensure_ascii=False)

    @classmethod
    def get_app_value(cls, bk_biz_id, app_name, config_type):
        """获取应用维度下的配置值"""

        config = cls.objects.filter(
            bk_biz_id=bk_biz_id, app_name=app_name, config_level=cls.APP_LEVEL, config_key=app_name, type=config_type
        ).first()
        if not config:
            return None

        return config.value


class QpsConfig(AppConfigBase):
    REFRESH_CONFIG_KEYS = ["qps"]
    qps = models.IntegerField("QPS", default=settings.APM_APP_QPS)

    @classmethod
    def get_application_qps(cls, bk_biz_id, app_name):
        qps_config = cls.objects.filter(
            bk_biz_id=bk_biz_id, app_name=app_name, config_level=cls.APP_LEVEL, config_key=app_name
        ).first()

        if not qps_config:
            return None

        return qps_config.qps


class LicenseConfig(AppConfigBase):
    REFRESH_CONFIG_KEYS = ["enabled", "expire_time", "tolerable_expire", "number_nodes", "tolerable_num_ratio"]

    enabled = models.BooleanField("是否开启license检查", default=True)
    expire_time = models.BigIntegerField("license 过期时间")
    tolerable_expire = models.CharField("容忍过期时间", max_length=12)
    number_nodes = models.IntegerField("可接受探针实例数量")
    tolerable_num_ratio = models.FloatField("可接受探针实例数量倍率", default=1.0)

    @classmethod
    def get_application_license_config(cls, bk_biz_id, app_name):
        license_config = cls.objects.filter(
            bk_biz_id=bk_biz_id, app_name=app_name, config_level=cls.APP_LEVEL, config_key=app_name
        ).first()

        if not license_config:
            return None

        return license_config.to_config_json()

    def to_config_json(self):
        return {
            "name": "license_checker/common",
            "enabled": self.enabled,
            "expire_time": self.expire_time,
            "number_nodes": self.number_nodes,
            "tolerable_expire": self.tolerable_expire,
            "tolerable_num_ratio": self.tolerable_num_ratio,
        }


class DbConfig(AppConfigBase):
    UNIQUE_KEYS = ["db_system"]
    REFRESH_CONFIG_KEYS = ["trace_mode", "length", "predicate_key", "match", "cut_keys", "drop_keys", "threshold"]

    db_system = models.CharField("DB类型", max_length=32)
    trace_mode = models.CharField("追踪模式", max_length=32)
    length = models.IntegerField("保留长度")
    predicate_key = models.CharField("发现字段", max_length=32)
    match = JsonField(verbose_name="匹配字段")
    cut_keys = JsonField(verbose_name="剪辑字段")
    drop_keys = JsonField(verbose_name="丢弃字段")
    threshold = models.IntegerField("阈值", default=500)


class ProbeConfig(AppConfigBase):
    REFRESH_CONFIG_KEYS = ["sn", "rules"]

    sn = models.CharField("配置变更标识", max_length=255)
    rules = models.JSONField(verbose_name="配置")

    @classmethod
    def get_config(cls, bk_biz_id, app_name):
        config = cls.objects.filter(
            bk_biz_id=bk_biz_id, app_name=app_name, config_level=cls.APP_LEVEL, config_key=app_name
        ).first()

        if not config:
            return None

        return config


class FieldNormalizerConfig(models.Model):
    """
    字段标准化配置
    用于管理 field_normalizer 的配置规则
    """

    kind = models.CharField("Span类型", max_length=50, help_text="例如: SPAN_KIND_SERVER, SPAN_KIND_CLIENT 等")
    predicate_key = models.CharField(
        "判断字段", max_length=255, help_text="用于判断是否应用该规则的字段，多个字段用逗号分隔"
    )
    rules = JsonField(verbose_name="字段映射规则", help_text="字段标准化的具体规则配置")

    class Meta:
        verbose_name = "字段标准化配置"
        verbose_name_plural = "字段标准化配置"

    def to_json(self):
        """转换为JSON格式"""
        return {"kind": self.kind, "predicate_key": self.predicate_key, "rules": self.rules}

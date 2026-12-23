"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
from typing import Any

from opentelemetry.semconv.resource import ResourceAttributes

from apm.constants import ApmCacheType
from apm.core.discover.base import DiscoverBase, extract_field_value
from apm.core.discover.cached_mixin import CachedDiscoverMixin
from apm.core.discover.instance_data import RootEndpointInstanceData
from apm.models import RootEndpoint
from constants.apm import OtlpKey, SpanKind

logger = logging.getLogger("apm")


class RootEndpointDiscover(CachedDiscoverMixin, DiscoverBase):
    """
    RootEndpoint 发现类
    使用多继承: CachedDiscoverMixin 提供缓存功能, DiscoverBase 提供基础发现功能
    """

    DISCOVERY_ALL_SPANS = False
    DISCOVERY_REQUIRES_TRACE_CONTEXT: bool = True
    MAX_COUNT = 100000
    CACHE_KEY_SPLIT = ":"
    model = RootEndpoint

    @classmethod
    def _get_cache_type(cls) -> str:
        """获取缓存类型"""
        return ApmCacheType.ROOT_ENDPOINT

    @classmethod
    def to_cache_key(cls, instance: RootEndpointInstanceData) -> str:
        """从实例数据对象生成 root_endpoint 缓存 key"""
        return cls.CACHE_KEY_SPLIT.join(map(str, cls._to_found_key(instance)))

    @classmethod
    def build_instance_data(cls, root_endpoint_obj) -> RootEndpointInstanceData:
        return RootEndpointInstanceData(
            id=DiscoverBase.get_attr_value(root_endpoint_obj, "id"),
            endpoint_name=DiscoverBase.get_attr_value(root_endpoint_obj, "endpoint_name"),
            service_name=DiscoverBase.get_attr_value(root_endpoint_obj, "service_name"),
            category_id=DiscoverBase.get_attr_value(root_endpoint_obj, "category_id"),
            updated_at=DiscoverBase.get_attr_value(root_endpoint_obj, "updated_at"),
        )

    @classmethod
    def _to_found_key(cls, instance_data: RootEndpointInstanceData) -> tuple:
        """从实例数据对象生成业务唯一标识（不包含数据库ID）用于在 discover 过程中匹配已存在的实例"""
        return instance_data.endpoint_name, instance_data.service_name, instance_data.category_id

    def get_remain_data(self):
        instances = self.model.objects.filter(bk_biz_id=self.bk_biz_id, app_name=self.app_name)
        return self.process_duplicate_records(instances, True)

    def discover(self, origin_data, remain_data: dict[tuple, RootEndpointInstanceData]):
        """单次遍历按 (start_time, -elapsed_time, span_id) 选取每条 Trace 的入口 Span 并按业务键去重。"""
        rules, other_rule = self.get_rules()
        entry_spans: dict[str, tuple[tuple[int, int, str], dict[str, Any]]] = {}

        for span in origin_data:
            if span[OtlpKey.KIND] not in (SpanKind.SPAN_KIND_SERVER, SpanKind.SPAN_KIND_PRODUCER):
                continue
            trace_id: str | None = span.get(OtlpKey.TRACE_ID)
            if not trace_id:
                continue
            sort_key: tuple[int, int, str] = (
                span[OtlpKey.START_TIME],
                -span[OtlpKey.ELAPSED_TIME],
                span.get(OtlpKey.SPAN_ID) or "",
            )
            current = entry_spans.get(trace_id)
            if current is None or sort_key < current[0]:
                entry_spans[trace_id] = (sort_key, span)

        found_keys: set[tuple[Any, Any, str]] = set()
        for _, first_span in entry_spans.values():
            match_rule = self.get_match_rule(first_span, rules, other_rule)
            endpoint_name = extract_field_value(match_rule.endpoint_key, first_span)
            service_name = extract_field_value((OtlpKey.RESOURCE, ResourceAttributes.SERVICE_NAME), first_span)
            found_keys.add((endpoint_name, service_name, match_rule.category_id))

        need_create_instances: set[tuple[Any, Any, str]] = found_keys.difference(remain_data)
        need_update_instances: list[RootEndpointInstanceData] = [
            remain_data[key] for key in found_keys if key in remain_data
        ]

        created_instances = [
            RootEndpoint(
                bk_biz_id=self.bk_biz_id,
                app_name=self.app_name,
                endpoint_name=i[0],
                service_name=i[1],
                category_id=i[2],
            )
            for i in need_create_instances
        ]
        RootEndpoint.objects.bulk_create(created_instances)

        # 使用抽象方法处理缓存刷新
        self.handle_cache_refresh_after_create(
            existing_instances=list(remain_data.values()),
            remain_data=remain_data,
            created_db_instances=created_instances,
            updated_instances=need_update_instances,
        )

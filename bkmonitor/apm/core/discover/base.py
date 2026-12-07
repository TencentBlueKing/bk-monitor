"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import abc
import datetime
import itertools
import logging
import time
from abc import ABC
from collections import defaultdict
from collections.abc import Callable, Generator
from contextlib import closing
from dataclasses import dataclass
from functools import cached_property
from math import ceil
from typing import Any, NamedTuple

from django.conf import settings
from django.utils.translation import gettext_lazy as _
from elasticsearch.exceptions import ConnectionTimeout
from elasticsearch5.exceptions import ConnectionTimeout as ConnectionTimeout5
from elasticsearch6.exceptions import ConnectionTimeout as ConnectionTimeout6
from opentelemetry.semconv.resource import ResourceAttributes

from apm import constants
from apm.constants import ApmCacheConfig, ApmCacheType, DiscoverRuleType
from apm.core.discover.cached_mixin import CachedDiscoverMixin
from apm.core.discover.instance_data import BaseInstanceData
from apm.core.handlers.apm_cache_handler import ApmCacheHandler
from apm.core.handlers.query.span_query import SpanQuery
from apm.models import ApmApplication, ApmTopoDiscoverRule, TopoNode, TraceDataSource
from apm.utils.base import divide_biscuit
from apm.utils.es_search import limits
from bkmonitor.data_source.utils.apm import TraceDatasourceTarget, TraceQueryGuard
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from bkmonitor.utils.thread_backend import ThreadPool
from constants.apm import OtlpKey, SpanKind, TelemetryDataType
from core.drf_resource.exceptions import CustomException
from metadata.utils import es_tools

logger = logging.getLogger("apm")


def get_topo_instance_key(
    keys: list[tuple[str, str]],
    kind: str,
    category: str,
    item,
    simple_component_instance=True,
    component_predicate_key=None,
):
    """
    simple_component_instance / component_predicate_key
    对于组件类型 topo
    如果simple_component_instance为 True 则只会返回 predicate.value 的值 需要在外部进行额外处理(拼接服务名称)
    """
    if item is None:
        return OtlpKey.UNKNOWN_SERVICE

    if component_predicate_key and isinstance(component_predicate_key, list):
        # 忽略 predicate_key 为多个的情况 直接取第一个
        component_predicate_key = component_predicate_key[0]

    instance_keys = []
    if kind == ApmTopoDiscoverRule.TOPO_COMPONENT:
        if simple_component_instance and component_predicate_key:
            return item.get(component_predicate_key[0], item).get(component_predicate_key[1], OtlpKey.UNKNOWN_COMPONENT)
    elif kind == ApmTopoDiscoverRule.TOPO_REMOTE_SERVICE:
        instance_keys = [category]

    for first_key, second_key in keys:
        key = item.get(first_key, item).get(second_key, "")
        instance_keys.append(str(key))
    return ":".join(instance_keys)


def exists_field(predicate_key: tuple[str, str] | list[tuple[str, str]], item) -> bool:
    if item is None:
        return False

    if isinstance(predicate_key, tuple):
        predicate_key = [predicate_key]

    all_exists = []
    for i in predicate_key:
        first, second = i

        all_exists.append(bool(item.get(first, item).get(second)))

    return all(all_exists)


def extract_field_value(key: list[tuple[str, str]] | tuple[str, str], item):
    if key and isinstance(key, list):
        # 忽略 predicate_key 为多个的情况 直接取第一个
        key = key[0]

    first_key, second_key = key
    return item.get(first_key, item).get(second_key)


def combine_list(target, source):
    """
    合并两个列表
    相同 name 的进行 extra_data 合并
    不同 name 的追加在数组中
    """
    if not target and not source:
        return []
    if not target:
        return source
    if not source:
        return target

    merged_dict = {}

    for item in target:
        name = item["name"]
        extra_data = item["extra_data"]
        merged_dict[name] = extra_data

    for item in source:
        name = item["name"]
        extra_data = item["extra_data"]
        if name in merged_dict:
            merged_dict[name].update(extra_data)
        else:
            merged_dict[name] = extra_data

    return [{"name": name, "extra_data": data} for name, data in merged_dict.items()]


class ApmTopoDiscoverRuleCls(NamedTuple):
    instance_keys: list[tuple[str, str]]
    topo_kind: str
    category_id: str
    predicate_key: tuple[str, str] | list[tuple[str, str]]
    endpoint_key: tuple[str, str] | None
    type: str
    sort: int


class DiscoverContainer:
    _discover_mapping = defaultdict(list)

    @classmethod
    def register(cls, module, target):
        cls._discover_mapping[module].append(target)

    @classmethod
    def list_discovers(cls, module):
        if module not in cls._discover_mapping:
            raise ValueError(f"[DiscoverContainer] 未找到 discover 类型为: {module} ")
        return cls._discover_mapping[module]


# DiscoverBase: Trace 数据拓扑发现基类
class DiscoverBase(ABC):
    MAX_COUNT = None
    model = None
    # 定义此发现器根据 span 列表发现时 span 列表是否为过滤后的 span 列表
    DISCOVERY_ALL_SPANS = False
    # 依赖 Trace 上下文的发现器不能使用按服务折叠后的独立 Span。
    DISCOVERY_REQUIRES_TRACE_CONTEXT: bool = False

    def __init__(self, bk_biz_id, app_name):
        self.bk_biz_id = bk_biz_id
        self.bk_tenant_id = bk_biz_id_to_bk_tenant_id(bk_biz_id)
        self.app_name = app_name

    @property
    def application(self):
        app = ApmApplication.objects.filter(bk_biz_id=self.bk_biz_id, app_name=self.app_name).first()
        if not app:
            raise CustomException(_("业务下的应用: {} 不存在").format(self.app_name))
        return app

    def _get_key_pair(self, key: str):
        pair = key.split(".", 1)
        if len(pair) == 1:
            return "", pair[0]
        return pair[0], pair[1]

    @classmethod
    def join_keys(cls, keys):
        return ".".join(keys)

    def get_rules(self, _type=DiscoverRuleType.CATEGORY.value):
        rule_instances = ApmTopoDiscoverRule.get_application_rule(self.bk_biz_id, self.app_name, _type=_type)

        rules = []
        other_rules = []

        for rule in rule_instances:
            # [!!!] predicate_key 可能为单个也可能为多个
            # 注意这里类型可能是 string 或者 list
            # 目前只有 k8s 规则存在多个
            p_keys = rule.predicate_key.split(",")
            if len(p_keys) <= 1:
                p_keys = self._get_key_pair(p_keys[0]) if p_keys else ""
            else:
                p_keys = [self._get_key_pair(i) for i in p_keys]

            instance = ApmTopoDiscoverRuleCls(
                topo_kind=rule.topo_kind,
                category_id=rule.category_id,
                endpoint_key=self._get_key_pair(rule.endpoint_key) if rule.endpoint_key else None,
                instance_keys=[self._get_key_pair(i) for i in rule.instance_key.split(",")]
                if rule.instance_key
                else [],
                predicate_key=p_keys,
                type=rule.type,
                sort=rule.sort,
            )

            (rules, other_rules)[instance.category_id == ApmTopoDiscoverRule.APM_TOPO_CATEGORY_OTHER].append(instance)
        return rules, other_rules[0]

    def filter_rules(self, rule_kind):
        rules, other_rule = self.get_rules()
        return [r for r in rules + [other_rule] if r.topo_kind == rule_kind]

    def get_service_name(self, span):
        return extract_field_value((OtlpKey.RESOURCE, ResourceAttributes.SERVICE_NAME), span)

    def get_match_rule(
        self, span, rules, other_rule=None, extra_cond: Callable[[ApmTopoDiscoverRuleCls], bool] = lambda x: True
    ):
        res = next((rule for rule in rules if exists_field(rule.predicate_key, span) and extra_cond(rule)), None)

        return res if res else other_rule

    def clear_if_overflow(self):
        count = self.model.objects.filter(bk_biz_id=self.bk_biz_id, app_name=self.app_name).count()
        if count > self.MAX_COUNT:
            delete_count = count - self.MAX_COUNT
            delete_pks = self.model.objects.order_by("updated_at").values_list("pk", flat=True)[:delete_count]
            self.model.objects.filter(pk__in=list(delete_pks)).delete()

    def clear_expired(self):
        # clean expired topo data based on expiration
        boundary = datetime.datetime.now() - datetime.timedelta(self.application.trace_datasource.retention)
        filter_params = {"bk_biz_id": self.bk_biz_id, "app_name": self.app_name, "updated_at__lte": boundary}

        self.model.objects.filter(**filter_params).delete()

    def get_and_clear_if_repeat(self, exists_mapping):
        res = {}
        need_delete_ids = []

        for key, value in exists_mapping.items():
            if value and len(value) != 1:
                v = tuple(value)
                need_delete_ids += sorted(v, reverse=True)[1:]
                res[key] = {v[0]}
            else:
                res[key] = value

        if need_delete_ids:
            self.model.objects.filter(id__in=need_delete_ids).delete()

        return res

    @abc.abstractmethod
    def discover(self, origin_data, remain_data: dict[tuple, BaseInstanceData]):
        pass

    def get_remain_data(self):
        return None

    @classmethod
    def build_instance_data(cls, instance_obj) -> BaseInstanceData:
        raise NotImplementedError("Subclass must implement build_instance_data()")

    @classmethod
    def _to_found_key(cls, instance_data: BaseInstanceData) -> tuple:
        """
        从实例数据对象生成业务唯一标识（不包含数据库ID）用于在 discover 过程中匹配已存在的实例
        :param instance_data: 实例数据对象
        :return: 业务唯一标识元组
        """
        raise NotImplementedError("Subclass must implement _to_found_key()")

    @classmethod
    def get_attr_value(cls, obj, attr_name):
        if hasattr(obj, attr_name):
            return getattr(obj, attr_name)
        return obj.get(attr_name) if isinstance(obj, dict) else None

    def process_duplicate_records(
        self, db_instances, delete_duplicates: bool = False, keep_last: bool = False
    ) -> dict[tuple, BaseInstanceData]:
        """
        处理重复数据的通用方法
        :param db_instances: 数据库查询结果（QuerySet 或列表）
        :param delete_duplicates: 是否删除重复记录，默认为 False
        :param keep_last: 是否保留最后一条记录（ID 最大），False 则保留第一条（ID 最小），默认为 False
        :return: 去重后的字典映射，key 为实例 key，value 为 BaseInstanceData 实例
        """
        exists_mapping = {}
        for instance in db_instances:
            # 构建实例数据对象
            instance_data = self.build_instance_data(instance)
            # 获取唯一键
            key = self._to_found_key(instance_data)
            if key not in exists_mapping:
                exists_mapping[key] = []
            exists_mapping[key].append(instance_data)

        # 处理重复数据并构建最终结果
        res = {}
        need_delete_ids = []

        for key, records in exists_mapping.items():
            records.sort(key=lambda x: x.id)
            keep_record = records[-1] if keep_last else records[0]

            # 收集需要删除的重复记录ID（仅在 delete_duplicates=True 时）
            if len(records) > 1 and delete_duplicates:
                if keep_last:
                    need_delete_ids.extend([r.id for r in records[:-1]])
                else:
                    need_delete_ids.extend([r.id for r in records[1:]])

            # 保留的记录
            res[key] = keep_record

        # 执行数据库删除操作
        if need_delete_ids:
            # 注意：这里需要子类提供 model 属性
            self.model.objects.filter(id__in=need_delete_ids).delete()
            logger.info(
                f"[{self.__class__.__name__}] Deleted {len(need_delete_ids)} duplicate records: {need_delete_ids}"
            )

        return res


@dataclass
class TracePageStats:
    requests: int = 0
    query_duration_s: float = 0.0
    scanned_hits: int = 0
    budget_exhausted: bool = False
    limit_reached: bool = False
    slices_started: int = 0
    slices_at_limit: int = 0
    slices_timed_out: int = 0


class TraceQueryBudgetExpired(Exception):
    pass


@dataclass(frozen=True)
class TraceQueryBudget:
    deadline: float

    def remaining(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TraceQueryBudgetExpired
        return remaining

    def request(self, method, *, with_scroll=False, **kwargs):
        remaining = self.remaining()
        if with_scroll:
            kwargs["scroll"] = f"{ceil(remaining)}s"
        try:
            return method(request_timeout=min(60, remaining), **kwargs)
        except (ConnectionTimeout, ConnectionTimeout5, ConnectionTimeout6) as exc:
            if remaining <= 60:
                raise TraceQueryBudgetExpired from exc
            raise


class TraceIdBatch(NamedTuple):
    ids: list[str]
    budget: TraceQueryBudget


class TopoHandler:
    """编排常规 Trace 发现与按服务折叠的兜底发现，完成后维护服务 Trace 心跳。"""

    DISCOVERY_INTERVAL_MINUTES = 10
    TRACE_ID_LOOKBACK_MS = 10 * 60 * 1000
    TRACE_ID_SCAN_SLICES = 5
    TRACE_ID_SCAN_PAGE_SIZE = 1000
    SCROLL_CLEANUP_TIMEOUT = 1
    FALLBACK_MAX_LOOKBACK_SECONDS = 60 * 60
    # 最大发现的TraceId数量
    TRACE_ID_MAX_SIZE = 50000
    # 每一轮最多分析多少个TraceId
    PER_ROUND_TRACE_ID_MAX_SIZE = 100
    FILTER_KIND = [
        SpanKind.SPAN_KIND_SERVER,
        SpanKind.SPAN_KIND_CLIENT,
        SpanKind.SPAN_KIND_PRODUCER,
        SpanKind.SPAN_KIND_CONSUMER,
    ]

    _ES_MAX_RESULT_WINDOWS = 10000

    def __init__(self, bk_biz_id, app_name, task_id: str | None = None):
        self.bk_biz_id = bk_biz_id
        self.app_name = app_name
        self.task_id = task_id
        self.datasource = TraceDataSource.objects.filter(app_name=app_name, bk_biz_id=bk_biz_id).first()
        self.application = ApmApplication.get_application(self.bk_biz_id, self.app_name)

    def __str__(self):
        return f"bk_biz_id: {self.bk_biz_id} app_name: {self.app_name}"

    @property
    def _trace_target(self) -> TraceDatasourceTarget:
        """当前应用的 Trace 数据源查询目标，用于 TraceQueryGuard 识别共享表并追加隔离条件"""
        return TraceDatasourceTarget.build(self.bk_biz_id, self.app_name, self.datasource.result_table_id)

    @cached_property
    def _trace_es_client(self):
        # ES 5–7 的重试次数只能在客户端层设置。只对发现任务禁用重试，避免单次超时被放大。
        storage = self.datasource.storage
        return es_tools.get_client(
            bk_tenant_id=storage.bk_tenant_id, cluster_id=storage.storage_cluster_id, max_retries=0
        )

    def is_valid(self) -> bool:
        """Topo Instance validator"""
        if not self.datasource:
            logger.warning(f"[TopoHandler]validated fail {self} not init datasource, skip")
            return False

        return True

    def list_trace_ids(
        self, index_name: str, stats: TracePageStats, max_result_count: int, *, budget_s: float, rotation: int
    ) -> Generator[TraceIdBatch, None, None]:
        """按固定时间片分配扫描额度，避免大流量时间片占满整轮。"""
        deadline = time.monotonic() + budget_s
        window_end_ms = time.time_ns() // 1_000_000
        window_start_ms = window_end_ms - self.TRACE_ID_LOOKBACK_MS
        slice_count = self.TRACE_ID_SCAN_SLICES
        quota, extra = divmod(self.TRACE_ID_MAX_SIZE, slice_count)
        seen: set[str] = set()
        for offset in range(slice_count):
            now = time.monotonic()
            if now >= deadline:
                break
            slice_index = (rotation + offset) % slice_count
            start_ms = window_start_ms + self.TRACE_ID_LOOKBACK_MS * slice_index // slice_count
            end_ms = window_start_ms + self.TRACE_ID_LOOKBACK_MS * (slice_index + 1) // slice_count
            # 把剩余时间均分给未扫的片，前一片提前完成时可以释放预算。
            budget = TraceQueryBudget(now + (deadline - now) / (slice_count - offset))
            stats.slices_started += 1
            with closing(
                self._scan_trace_id_slice(
                    index_name, max_result_count, start_ms, end_ms, quota + (offset < extra), seen, budget, stats
                )
            ) as batches:
                for ids in batches:
                    yield TraceIdBatch(ids, budget)
        stats.budget_exhausted = time.monotonic() >= deadline
        stats.limit_reached = len(seen) == self.TRACE_ID_MAX_SIZE

    def _scan_trace_id_slice(
        self,
        index_name: str,
        max_result_count: int,
        start_ms: int,
        end_ms: int,
        quota: int,
        seen: set[str],
        budget: TraceQueryBudget,
        stats: TracePageStats,
    ) -> Generator[list[str], None, None]:
        time_range = {"gte": start_ms, "lt": end_ms, "format": "epoch_millis"}
        body = {
            "size": min(self.TRACE_ID_SCAN_PAGE_SIZE, max_result_count),
            "_source": [OtlpKey.TRACE_ID],
            "sort": ["_doc"],
            "query": {"bool": {"filter": [{"range": {"time": time_range}}]}},
        }
        query_body = TraceQueryGuard.build_dsl(body, self._trace_target)
        client = self._trace_es_client
        scroll_id: str | None = None
        limit = len(seen) + quota
        batch: list[str] = []
        yielded_batch = False
        try:
            while len(seen) < limit:
                budget.remaining()
                stats.requests += 1
                query_started = time.monotonic()
                try:
                    if scroll_id is None:
                        response = budget.request(client.search, with_scroll=True, index=index_name, body=query_body)
                    else:
                        response = budget.request(client.scroll, with_scroll=True, scroll_id=scroll_id)
                finally:
                    stats.query_duration_s += time.monotonic() - query_started
                scroll_id = response.get("_scroll_id") or scroll_id
                budget.remaining()
                hits = self._complete_hits(response)
                stats.scanned_hits += len(hits)
                if not hits:
                    break
                if scroll_id is None:
                    raise RuntimeError("TraceID scroll did not return a cursor")

                for hit in hits:
                    trace_id = hit["_source"].get(OtlpKey.TRACE_ID)
                    if not isinstance(trace_id, str) or not trace_id or trace_id in seen:
                        continue
                    seen.add(trace_id)
                    batch.append(trace_id)
                    if len(seen) == limit:
                        stats.slices_at_limit += 1
                        break
                    if len(batch) == self.PER_ROUND_TRACE_ID_MAX_SIZE:
                        yield batch
                        batch = []
                        yielded_batch = True
                        budget.remaining()
                # 重复 Span 多时可能始终攒不满一批，先处理每片已有的首批样本。
                if batch and not yielded_batch:
                    budget.remaining()
                    yield batch
                    batch = []
                    yielded_batch = True
            if batch:
                budget.remaining()
                yield batch
        except TraceQueryBudgetExpired:
            stats.slices_timed_out += 1
        finally:
            if scroll_id:
                try:
                    client.clear_scroll(scroll_id=scroll_id, request_timeout=self.SCROLL_CLEANUP_TIMEOUT)
                except Exception:
                    logger.exception("[TopoHandler] %s failed to clear TraceID scroll", self)

    @staticmethod
    def _complete_hits(response):
        if response.get("timed_out") or response.get("_shards", {}).get("failed"):
            raise RuntimeError("Trace query returned partial results")
        return response["hits"]["hits"]

    @limits(calls=100, period=1)
    def list_span_by_trace_ids(self, trace_ids, max_result_count, index_name, budget: TraceQueryBudget):
        direct_size = constants.DISCOVER_BATCH_SIZE * len(trace_ids)
        query = {
            "query": {"bool": {"must": [{"terms": {OtlpKey.TRACE_ID: trace_ids}}]}},
            "size": min(max_result_count, direct_size),
        }
        query = TraceQueryGuard.build_dsl(query, self._trace_target)
        client = self._trace_es_client
        result = []
        scroll_id = None
        query_succeeded = False
        try:
            response = budget.request(client.search, index=index_name, body=query)
            budget.remaining()
            hits = self._complete_hits(response)
            if direct_size < max_result_count or len(hits) < max_result_count:
                return [i["_source"] for i in hits]

            # 满页无法确认是否读全，从独立的 scroll 快照重新读取，避免拼接重复结果。
            response = budget.request(client.search, with_scroll=True, index=index_name, body=query)
            scroll_id = response["_scroll_id"]
            while True:
                budget.remaining()
                hits = self._complete_hits(response)
                if not hits:
                    break
                result.extend(i["_source"] for i in hits)
                response = budget.request(client.scroll, with_scroll=True, scroll_id=scroll_id)
                scroll_id = response.get("_scroll_id") or scroll_id
            query_succeeded = True
            return result
        except TraceQueryBudgetExpired:
            # 预算内未完整读到的 Trace 批次不交给关系发现。
            return None
        finally:
            if scroll_id:
                try:
                    client.clear_scroll(scroll_id=scroll_id, request_timeout=self.SCROLL_CLEANUP_TIMEOUT)
                except Exception:
                    if query_succeeded:
                        raise
                    logger.exception("[TopoHandler] %s failed to clear Span scroll", self)

    def _discover_handle(self, discover, spans, handle_type, remain_data) -> bool:
        def _topo_handle():
            instance = discover(self.bk_biz_id, self.app_name) if isinstance(discover, type) else discover
            instance.discover(spans, remain_data)

        def _pre_calculate_handle():
            discover.handle(spans)

        start: float = time.monotonic()
        discover_name: str = getattr(discover, "__name__", type(discover).__name__)
        try:
            {"topo": _topo_handle, "pre_calculate": _pre_calculate_handle}[handle_type]()
        except Exception:
            logger.exception(
                "[trace_discovery] event=discoverer_failed bk_biz_id=%s app_name=%s "
                "task_id=%s discoverer=%s span_count=%s duration_s=%.3f",
                self.bk_biz_id,
                self.app_name,
                self.task_id,
                discover_name,
                len(spans),
                time.monotonic() - start,
            )
            return False

        return True

    def _get_trace_task_splits(self):
        """根据此索引最大的结果返回数量判断每个子任务需要传递多少个traceId"""
        client = self._trace_es_client
        lastly_index_name = self.datasource.get_index_name(es_client=client).split(",")[0]
        index_settings = client.indices.get_settings(index=lastly_index_name)
        max_size_count = None
        if not index_settings:
            max_size_count = self._ES_MAX_RESULT_WINDOWS
        else:
            if lastly_index_name in index_settings:
                max_size_count = (
                    index_settings[lastly_index_name].get("settings", {}).get("index", {}).get("max_result_window")
                )
        # ES 1.x-7.x默认值为 10000
        max_size_count = int(max_size_count) if max_size_count else self._ES_MAX_RESULT_WINDOWS

        if max_size_count >= constants.DISCOVER_BATCH_SIZE:
            return max_size_count, max_size_count // constants.DISCOVER_BATCH_SIZE, lastly_index_name

        logger.info(f"[TopoHandler] found max_size_count: {max_size_count} < {constants.DISCOVER_BATCH_SIZE}")

        return max_size_count, 1, lastly_index_name

    @classmethod
    def calculate_round_count(cls, avg_group_span_count):
        # 最大分析 Span 的数量不能超过 1000，防止每轮 Trace 数量增多导致OOM
        if cls.PER_ROUND_TRACE_ID_MAX_SIZE * avg_group_span_count > settings.PER_ROUND_SPAN_MAX_SIZE:
            max_span_count = settings.PER_ROUND_SPAN_MAX_SIZE
        else:
            max_span_count = cls.PER_ROUND_TRACE_ID_MAX_SIZE * avg_group_span_count

        per_trace_size = int(max_span_count / avg_group_span_count)
        if per_trace_size > cls.PER_ROUND_TRACE_ID_MAX_SIZE:
            per_trace_size = cls.PER_ROUND_TRACE_ID_MAX_SIZE

        return 1 if not per_trace_size else per_trace_size

    def _discover_spans(
        self,
        spans: list[dict[str, Any]],
        template: list[tuple[DiscoverBase | type[DiscoverBase], Any]],
        is_fallback: bool = False,
    ) -> bool:
        """按 Span kind 分发；兜底轮重读已有对象，并跳过依赖 Trace 上下文的发现器。"""
        filter_spans: list[dict[str, Any]] = [span for span in spans if span[OtlpKey.KIND] in self.FILTER_KIND]
        topo_params: list[tuple[DiscoverBase | type[DiscoverBase], list[dict[str, Any]], str, Any]] = []
        for cls, remain_data in template:
            if is_fallback and cls.DISCOVERY_REQUIRES_TRACE_CONTEXT:
                continue
            if is_fallback:
                # 常规轮已完成写入，不能继续用轮次开始前的快照判断是否需要创建。
                cls = cls if isinstance(cls, type) else type(cls)
                remain_data = cls(self.bk_biz_id, self.app_name).get_remain_data()
            selected_spans = spans if cls.DISCOVERY_ALL_SPANS else filter_spans
            topo_params.append((cls, selected_spans, "topo", remain_data))
        pool = ThreadPool()
        results: list[bool] = pool.map_ignore_exception(self._discover_handle, topo_params)
        return len(results) == len(topo_params) and all(results)

    def discover(
        self, *, refresh_interval: int = DISCOVERY_INTERVAL_MINUTES, sample_round: int | None = None
    ) -> bool | None:
        """常规发现后按服务折叠补齐稀疏服务，并记录所选 Span 的 Trace 心跳。"""
        start = datetime.datetime.now()
        budget_s = refresh_interval * 60 / 3
        if sample_round is None:
            sample_round = int(start.timestamp()) // (refresh_interval * 60)
        success: bool = True
        trace_id_count = 0
        span_count = 0
        try:
            max_result_count, per_trace_size, index_name = self._get_trace_task_splits()
        except Exception:
            logger.exception(
                "[trace_discovery] event=prepare_failed bk_biz_id=%s app_name=%s task_id=%s",
                self.bk_biz_id,
                self.app_name,
                self.task_id,
            )
            return

        # 提前读取各发现器的已有对象。
        topo_params_template: list[tuple[DiscoverBase, Any]] = []
        for discover_cls in DiscoverContainer.list_discovers(TelemetryDataType.TRACE.value):
            discoverer = discover_cls(self.bk_biz_id, self.app_name)
            remain_data = discoverer.get_remain_data()
            if isinstance(discoverer, CachedDiscoverMixin):
                discoverer.begin_cache_batch()
            topo_params_template.append((discoverer, remain_data))

        cache_flush_success = True
        page_stats = TracePageStats()
        span_fetch_duration_s = 0.0
        span_fetch_budget_skips = 0
        discovery_duration_s = 0.0
        try:
            with closing(
                self.list_trace_ids(index_name, page_stats, max_result_count, budget_s=budget_s, rotation=sample_round)
            ) as trace_pages:
                for round_index, (trace_ids, budget) in enumerate(trace_pages):
                    if not trace_ids:
                        continue

                    trace_id_count += len(trace_ids)

                    pool = ThreadPool()
                    get_spans_params = [
                        (i, max_result_count, index_name, budget) for i in divide_biscuit(trace_ids, per_trace_size)
                    ]
                    span_fetch_started = time.monotonic()
                    results = pool.map_ignore_exception(self.list_span_by_trace_ids, get_spans_params)
                    span_fetch_duration_s += time.monotonic() - span_fetch_started
                    success = len(results) == len(get_spans_params) and success
                    timed_out = sum(result is None for result in results)
                    span_fetch_budget_skips += timed_out
                    if timed_out and timed_out == len(results):
                        continue
                    all_spans_group = [i for i in results if i]
                    all_spans = list(itertools.chain(*all_spans_group))
                    avg_group_span_count = len(all_spans) / len(get_spans_params)
                    if round_index == 0 and avg_group_span_count:
                        per_trace_size = self.calculate_round_count(avg_group_span_count)

                    span_count += len(all_spans)

                    discovery_started = time.monotonic()
                    success = self._discover_spans(all_spans, topo_params_template) and success
                    discovery_duration_s += time.monotonic() - discovery_started
        finally:
            # 一个发现器刷新失败时，其余发现器仍需发布已完成页面的心跳。
            for discoverer, _ in topo_params_template:
                if not isinstance(discoverer, CachedDiscoverMixin):
                    continue
                try:
                    discoverer.flush_cache_updates()
                except Exception:
                    cache_flush_success = False
                    logger.exception(
                        "[trace_discovery] event=cache_flush_failed bk_biz_id=%s app_name=%s discoverer=%s",
                        self.bk_biz_id,
                        self.app_name,
                        type(discoverer).__name__,
                    )

        # 只扩展按服务折叠的兜底窗口，不放大常规 Trace 上下文查询。
        end_time: int = int(start.timestamp())
        cache: ApmCacheHandler = ApmCacheHandler()
        check_key: str = cache.get_cache_key(ApmCacheType.TRACE_DISCOVERY_CHECK, self.bk_biz_id, self.app_name)
        last_check = cache.redis_client.get(check_key)
        start_time: int = (
            max(int(last_check), end_time - self.FALLBACK_MAX_LOOKBACK_SECONDS)
            if last_check
            else (end_time - self.FALLBACK_MAX_LOOKBACK_SECONDS)
        )
        # 时钟回拨时重新检查有界窗口，不能发布一个空窗口的成功位置。
        if start_time >= end_time:
            start_time = end_time - self.FALLBACK_MAX_LOOKBACK_SECONDS
        fallback_started: float = time.monotonic()
        logger.info(
            "[trace_discovery] event=fallback_started bk_biz_id=%s app_name=%s task_id=%s "
            "window_start=%s window_end=%s",
            self.bk_biz_id,
            self.app_name,
            self.task_id,
            start_time,
            end_time,
        )
        span_query: SpanQuery = SpanQuery([self._trace_target])
        last_spans: list[dict[str, Any]] = span_query.query_group_list(
            start_time,
            end_time,
            group_field=OtlpKey.get_resource_key(ResourceAttributes.SERVICE_NAME),
            limit=SpanQuery.QUERY_MAX_LIMIT,
            # 接受不同非 INTERNAL 类型间的优先级差异，只做一次普通字段排序与折叠。
            sort=[f"{OtlpKey.KIND} desc", f"{OtlpKey.END_TIME} desc"],
        )
        fallback_success: bool = self._discover_spans(last_spans, topo_params_template, is_fallback=True)
        observed: dict[str, int] = {}
        for span in last_spans:
            name = extract_field_value((OtlpKey.RESOURCE, ResourceAttributes.SERVICE_NAME), span)
            if name:
                observed[name] = int(span[OtlpKey.END_TIME]) // 1_000_000
        heartbeat_success: bool = TopoNode.touch_heartbeat(
            self.bk_biz_id,
            self.app_name,
            TelemetryDataType.TRACE.value,
            observed,
            int(datetime.datetime.now().timestamp()),
        )

        checkpoint_ready: bool = fallback_success and heartbeat_success and cache_flush_success
        if checkpoint_ready:
            # 保存本轮查询右边界，而非任务结束时间，避免丢失执行期间新到达的数据。
            cache.redis_client.set(
                check_key, end_time, ex=ApmCacheConfig.get_expire_time(ApmCacheType.TRACE_DISCOVERY_CHECK)
            )
        else:
            logger.warning(
                "[trace_discovery] event=checkpoint_retained bk_biz_id=%s app_name=%s task_id=%s "
                "fallback_success=%s heartbeat_success=%s",
                self.bk_biz_id,
                self.app_name,
                self.task_id,
                fallback_success,
                heartbeat_success,
            )

        logger.info(
            "[trace_discovery] event=summary bk_biz_id=%s app_name=%s task_id=%s "
            "trace_count=%s span_count=%s service_count=%s fallback_duration_s=%.3f "
            "trace_page_requests=%s trace_page_duration_s=%.3f span_fetch_duration_s=%.3f "
            "regular_discovery_duration_s=%.3f budget_exhausted=%s trace_scan_hits=%s trace_id_limit_reached=%s "
            "trace_scan_budget_s=%.1f trace_slices_started=%s trace_slices_at_limit=%s trace_slices_timed_out=%s "
            "span_fetch_budget_skips=%s",
            self.bk_biz_id,
            self.app_name,
            self.task_id,
            trace_id_count,
            span_count,
            len(last_spans),
            time.monotonic() - fallback_started,
            page_stats.requests,
            page_stats.query_duration_s,
            span_fetch_duration_s,
            discovery_duration_s,
            page_stats.budget_exhausted,
            page_stats.scanned_hits,
            page_stats.limit_reached,
            budget_s,
            page_stats.slices_started,
            page_stats.slices_at_limit,
            page_stats.slices_timed_out,
            span_fetch_budget_skips,
        )
        return (
            success
            and checkpoint_ready
            and not page_stats.budget_exhausted
            and not page_stats.slices_timed_out
            and not span_fetch_budget_skips
        )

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
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any, NamedTuple

import requests
from django.conf import settings
from django.utils.translation import gettext_lazy as _
from opentelemetry.semconv.resource import ResourceAttributes

from apm import constants
from apm.constants import ApmCacheConfig, ApmCacheType, DiscoverRuleType
from apm.core.discover.cached_mixin import CachedDiscoverMixin
from apm.core.discover.instance_data import BaseInstanceData
from apm.core.handlers.apm_cache_handler import ApmCacheHandler
from apm.core.handlers.query.builder import QueryConfigBuilder, UnifyQuerySet
from apm.core.handlers.query.span_query import SpanQuery
from apm.models import ApmApplication, ApmTopoDiscoverRule, TopoNode, TraceDataSource
from bkmonitor.data_source.utils.apm import TraceDatasourceTarget, TraceQueryGuard
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from bkmonitor.utils.thread_backend import ThreadPool
from constants.apm import OtlpKey, SpanKind, TelemetryDataType
from core.drf_resource.exceptions import CustomException
from core.errors.api import BKAPIError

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

    def __init__(
        self,
        bk_biz_id,
        app_name,
        rule_instances: list[ApmTopoDiscoverRule] | None = None,
        *,
        check_lease: Callable[[], None] | None = None,
    ):
        self.bk_biz_id = bk_biz_id
        self.bk_tenant_id = bk_biz_id_to_bk_tenant_id(bk_biz_id)
        self.app_name = app_name
        self._rule_instances: list[ApmTopoDiscoverRule] | None = rule_instances
        # 仅静默清理路径注入续期锁校验回调；常规活跃发现路径保持 None，不改变原有行为。
        self._check_lease: Callable[[], None] | None = check_lease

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

    def get_rules(
        self, _type: str = DiscoverRuleType.CATEGORY.value
    ) -> tuple[list[ApmTopoDiscoverRuleCls], ApmTopoDiscoverRuleCls]:
        if self._rule_instances is not None:
            rule_instances: list[ApmTopoDiscoverRule] = (
                self._rule_instances
                if _type == "all"
                else [rule for rule in self._rule_instances if rule.type == _type]
            )
        else:
            rule_instances = ApmTopoDiscoverRule.get_application_rule(self.bk_biz_id, self.app_name, _type=_type)

        rules: list[ApmTopoDiscoverRuleCls] = []
        other_rules: list[ApmTopoDiscoverRuleCls] = []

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

    def clear_if_overflow(self) -> None:
        # 必须限定当前 (bk_biz_id, app_name)，防止误统计并跨应用淘汰其他应用的旧拓扑记录。
        queryset = self.model.objects.filter(bk_biz_id=self.bk_biz_id, app_name=self.app_name)
        count: int = queryset.count()
        if count <= self.MAX_COUNT:
            return

        delete_count: int = count - self.MAX_COUNT
        # 先执行选主键 SQL 物化并完成删除 QuerySet 主键预处理，紧邻最终 DELETE 前验租防止失租后误删。
        delete_pks: list[Any] = list(queryset.order_by("updated_at").values_list("pk", flat=True)[:delete_count])
        if not delete_pks:
            return
        delete_queryset = self.model.objects.filter(pk__in=delete_pks)
        if self._check_lease is not None:
            self._check_lease()
        delete_queryset.delete()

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

        # 执行数据库删除操作（6 类缓存发现器的 get_remain_data 统一收敛于此，紧邻删除前验租防读表期间失租）
        if need_delete_ids:
            # 注意：这里需要子类提供 model 属性
            delete_queryset = self.model.objects.filter(id__in=need_delete_ids)
            if self._check_lease is not None:
                self._check_lease()
            delete_queryset.delete()
            logger.info(
                f"[{self.__class__.__name__}] Deleted {len(need_delete_ids)} duplicate records: {need_delete_ids}"
            )

        return res


def _is_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, requests.Timeout):
        return True
    exc_message: str = str(exc).lower()
    return any(token in exc_message for token in ("timeout", "timed out", "deadline exceeded"))


@dataclass
class TracePageStats:
    requests: int = 0
    query_duration_s: float = 0.0
    scanned_hits: int = 0
    budget_exhausted: bool = False
    limit_reached: bool = False


@dataclass
class SpanFetchStats:
    requests: int = 0
    partial_batches: int = 0
    skipped_trace_ids: int = 0
    budget_exhausted: bool = False


class TopoHandler:
    """编排常规 Trace 发现与按服务折叠的兜底发现，完成后维护服务 Trace 心跳。"""

    ROUND_BUDGET_SECONDS = 10 * 60
    TRACE_ID_LOOKBACK_SECONDS = 10 * 60
    TRACE_ID_SCAN_SLICES = 5
    TRACE_ID_SCAN_PAGE_SIZE = 1000
    TRACE_ID_SCAN_MAX_PAGES_PER_SLICE = 10
    FALLBACK_MAX_LOOKBACK_SECONDS = 60 * 60
    # 最大发现的TraceId数量
    TRACE_ID_MAX_SIZE = 50000
    # 每一轮最多分析多少个TraceId
    PER_ROUND_TRACE_ID_MAX_SIZE = 100
    SPAN_PAGE_SIZE = 2000
    SPAN_BATCH_MAX_SPANS = 10000
    SPAN_FETCH_MAX_LOOKBACK_DAYS = 1
    SPAN_FETCH_END_BUFFER_SECONDS = 300
    HEAVY_TRACE_MIN_RATIO = 0.2
    FILTER_KIND = (
        SpanKind.SPAN_KIND_SERVER,
        SpanKind.SPAN_KIND_CLIENT,
        SpanKind.SPAN_KIND_PRODUCER,
        SpanKind.SPAN_KIND_CONSUMER,
    )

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

    def is_valid(self) -> bool:
        """Topo Instance validator"""
        if not self.datasource or not self.datasource.result_table_id:
            logger.warning(f"[TopoHandler] validated fail {self} not init datasource, skip")
            return False

        return True

    def get_span_keep_columns(self, rule_instances: list[ApmTopoDiscoverRule] | None = None) -> list[str]:
        """构造常规 Span 回查的按需字段清单，合并固定字段、LLM 信号字段及当前应用生效规则引用字段。"""
        fields: list[str] = [
            *constants.TRACE_DISCOVER_BASE_FIELDS,
            *constants.TRACE_DISCOVER_ATTRIBUTE_FIELDS,
        ]
        if self.app_name.startswith(constants.AIDEV_APP_PREFIX):
            fields.extend(constants.TRACE_DISCOVER_AIDEV_ATTRIBUTE_FIELDS)

        resource_prefix: str = f"{OtlpKey.RESOURCE}."
        active_rules: list[ApmTopoDiscoverRule] = (
            rule_instances
            if rule_instances is not None
            else ApmTopoDiscoverRule.get_application_rule(self.bk_biz_id, self.app_name, _type="all")
        )
        rule_attrs = itertools.chain.from_iterable(
            (rule.predicate_key, rule.instance_key, rule.endpoint_key) for rule in active_rules
        )
        for raw_key in itertools.chain.from_iterable(keys.split(",") for keys in rule_attrs if keys):
            field_name: str = raw_key.strip()
            if field_name and not field_name.startswith(resource_prefix):
                fields.append(field_name)

        return list(dict.fromkeys(fields))

    def _get_span_retention_days(self) -> int:
        """获取 Span 查询保留天数，缺失或无效配置时回退默认保留期。"""
        default_days: int = settings.APM_APP_DEFAULT_ES_RETENTION
        try:
            retention: int | None = self.datasource.retention
        except IndexError:
            return default_days
        return retention if isinstance(retention, int) and retention > 0 else default_days

    def _build_query_set(
        self,
        query_builder: QueryConfigBuilder,
        start_time: int,
        end_time: int,
        offset: int,
        limit: int,
    ) -> UnifyQuerySet:
        return (
            UnifyQuerySet()
            .scope(self.bk_biz_id)
            .start_time(max(1, start_time) * 1000)
            .end_time(max(1, end_time) * 1000)
            .time_align(False)
            .offset(offset)
            .limit(limit)
            .add_query(query_builder)
        )

    def _scan_trace_slice(
        self,
        base_query: QueryConfigBuilder,
        slice_start: int,
        slice_end: int,
        slice_limit: int,
        slice_deadline: float,
        seen: set[str],
        page_stats: TracePageStats,
    ) -> Generator[list[str], None, None]:
        """在单个时间片内通过 QueryBuilder.is_scroll() 滚动扫描原始 Span，跨片去重并按批产出唯一 TraceID。"""
        queryset: UnifyQuerySet = self._build_query_set(
            query_builder=base_query,
            start_time=slice_start,
            end_time=slice_end,
            offset=0,
            limit=self.TRACE_ID_SCAN_PAGE_SIZE,
        ).is_scroll()
        batch_size: int = self.PER_ROUND_TRACE_ID_MAX_SIZE
        batch: list[str] = []
        sample_sent: bool = False

        # 首页、重复页和 done=False 的重试空页都计入本片请求上限。
        for page in range(1, self.TRACE_ID_SCAN_MAX_PAGES_PER_SLICE + 1):
            if queryset.done or len(seen) + len(batch) >= slice_limit:
                return
            query_started: float = time.monotonic()
            if query_started >= slice_deadline:
                page_stats.budget_exhausted = True
                return

            page_stats.requests += 1
            try:
                rows: list[dict[str, Any]] = list(queryset)
            except (requests.Timeout, BKAPIError) as exc:
                if time.monotonic() < slice_deadline or not _is_timeout_error(exc):
                    raise
                page_stats.budget_exhausted = True
                return
            finally:
                page_stats.query_duration_s += time.monotonic() - query_started

            page_stats.scanned_hits += len(rows)

            for row in rows:
                trace_id: Any = row.get(OtlpKey.TRACE_ID)
                if not isinstance(trace_id, str) or not trace_id or trace_id in seen or trace_id in batch:
                    continue
                batch.append(trace_id)
                if len(seen) + len(batch) >= slice_limit:
                    break

            # 首批不足 batch_size 也先发出样本；本片结束时清空尾批。
            slice_done = (
                queryset.done or len(seen) + len(batch) >= slice_limit or page == self.TRACE_ID_SCAN_MAX_PAGES_PER_SLICE
            )
            while len(batch) >= batch_size or (batch and (not sample_sent or slice_done)):
                if time.monotonic() >= slice_deadline:
                    page_stats.budget_exhausted = True
                    return
                chunk, batch = batch[:batch_size], batch[batch_size:]
                seen.update(chunk)
                if len(seen) >= slice_limit:
                    page_stats.limit_reached = True
                sample_sent = True
                yield chunk

    def list_trace_ids(
        self,
        stats: TracePageStats | None = None,
        end_time: int | None = None,
        round_deadline: float | None = None,
    ) -> Generator[list[str], None, None]:
        """分时间片通过 QueryBuilder.is_scroll() 滚动扫描 Span，跨片去重并按每片 1 万、整轮 5 万限流。"""
        page_stats: TracePageStats = stats if stats is not None else TracePageStats()
        deadline: float = round_deadline if round_deadline is not None else time.monotonic() + self.ROUND_BUDGET_SECONDS
        resolved_end_time: int = end_time if end_time is not None else int(time.time())
        window_start: int = resolved_end_time - self.TRACE_ID_LOOKBACK_SECONDS
        slice_count: int = self.TRACE_ID_SCAN_SLICES
        quota, extra = divmod(self.TRACE_ID_MAX_SIZE, slice_count)
        slot: int = resolved_end_time // (self.TRACE_ID_LOOKBACK_SECONDS // slice_count)
        # 额外加上窗口序号，窗口每次平移 10 分钟时也会轮换起始片。
        first_slice: int = (slot + slot // slice_count) % slice_count
        base_query: QueryConfigBuilder = (
            TraceQueryGuard.get_q([self._trace_target])
            .time_field(OtlpKey.END_TIME)
            .filter(**{f"{OtlpKey.TRACE_ID}__exists": ""})
            .order_by("_doc")
            .values(OtlpKey.TRACE_ID)
        )
        seen: set[str] = set()

        for step in range(slice_count):
            now: float = time.monotonic()
            if now >= deadline:
                page_stats.budget_exhausted = True
                break
            slice_index: int = (first_slice + step) % slice_count
            slice_start: int = window_start + self.TRACE_ID_LOOKBACK_SECONDS * slice_index // slice_count
            slice_end: int = window_start + self.TRACE_ID_LOOKBACK_SECONDS * (slice_index + 1) // slice_count
            slice_limit: int = len(seen) + quota + (step < extra)
            slice_deadline: float = now + (deadline - now) / (slice_count - step)
            yield from self._scan_trace_slice(
                base_query=base_query,
                slice_start=slice_start,
                slice_end=slice_end,
                slice_limit=slice_limit,
                slice_deadline=slice_deadline,
                seen=seen,
                page_stats=page_stats,
            )

    def _fetch_span_batch(
        self,
        trace_ids: list[str],
        retention_start_time: int,
        end_time: int,
        keep_columns: list[str],
        fetch_stats: SpanFetchStats,
        round_deadline: float | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """通过 QueryBuilder 常规分页按有界回看窗口拉取单批 TraceID 的全部 Span，超限或预算耗尽时返回熔断原因。"""
        query_builder: QueryConfigBuilder = (
            TraceQueryGuard.get_q([self._trace_target])
            .time_field(OtlpKey.END_TIME)
            .filter(**{f"{OtlpKey.TRACE_ID}__eq": trace_ids})
            .order_by(f"{OtlpKey.END_TIME} desc", OtlpKey.SPAN_ID)
            .values(*keep_columns)
        )
        spans: list[dict[str, Any]] = []

        for offset in range(0, self.SPAN_BATCH_MAX_SPANS, self.SPAN_PAGE_SIZE):
            if round_deadline is not None and time.monotonic() >= round_deadline:
                return spans, "round_budget"

            page_limit: int = min(self.SPAN_PAGE_SIZE, self.SPAN_BATCH_MAX_SPANS - offset)
            queryset: UnifyQuerySet = self._build_query_set(
                query_builder=query_builder,
                start_time=retention_start_time,
                end_time=end_time,
                offset=offset,
                limit=page_limit,
            )
            fetch_stats.requests += 1
            page_rows: list[dict[str, Any]] = list(queryset)
            spans.extend(page_rows)
            if len(page_rows) < page_limit:
                return spans, None

        return spans, "max_spans"

    def _isolate_tripped_batch(
        self,
        batch_trace_ids: list[str],
        batch_spans: list[dict[str, Any]],
        pending_batches: deque[list[str]],
    ) -> int:
        """处理单批熔断：单 ID 或已占满上限的重 Trace 直接跳过，其余高占比嫌疑 ID 拆单复验并优先重查正常 ID，无嫌疑重 Trace 时二分降批。"""
        if not batch_trace_ids:
            return 0

        suspect_ids: list[str]
        confirmed_skip: set[str]
        if len(batch_trace_ids) == 1:
            suspect_ids = list(batch_trace_ids)
            confirmed_skip = set(batch_trace_ids)
        else:
            trace_counts: Counter[str] = Counter(
                str(trace_id) for row in batch_spans if (trace_id := row.get(OtlpKey.TRACE_ID))
            )
            ratio_threshold: float = len(batch_spans) * self.HEAVY_TRACE_MIN_RATIO
            suspect_ids = [tid for tid in batch_trace_ids if trace_counts[tid] >= ratio_threshold]
            confirmed_skip = {tid for tid in suspect_ids if trace_counts[tid] >= self.SPAN_BATCH_MAX_SPANS}

        if suspect_ids:
            suspect_set: set[str] = set(suspect_ids)
            retry_singles: list[str] = [tid for tid in suspect_ids if tid not in confirmed_skip]
            remaining_trace_ids: list[str] = [tid for tid in batch_trace_ids if tid not in suspect_set]
            logger.warning(
                "[trace_discovery] event=span_batch_tripped bk_biz_id=%s app_name=%s task_id=%s "
                "reason=max_spans batch_trace_count=%s prefix_spans=%s "
                "skipped_trace_count=%s remaining_trace_count=%s retry_trace_count=%s",
                self.bk_biz_id,
                self.app_name,
                self.task_id,
                len(batch_trace_ids),
                len(batch_spans),
                len(confirmed_skip),
                len(remaining_trace_ids),
                len(retry_singles),
            )
            for tid in reversed(retry_singles):
                pending_batches.appendleft([tid])
            if remaining_trace_ids:
                pending_batches.appendleft(remaining_trace_ids)
            return len(confirmed_skip)

        mid: int = len(batch_trace_ids) // 2
        logger.warning(
            "[trace_discovery] event=span_batch_halved bk_biz_id=%s app_name=%s task_id=%s "
            "reason=max_spans batch_trace_count=%s prefix_spans=%s left_count=%s right_count=%s",
            self.bk_biz_id,
            self.app_name,
            self.task_id,
            len(batch_trace_ids),
            len(batch_spans),
            mid,
            len(batch_trace_ids) - mid,
        )
        pending_batches.appendleft(batch_trace_ids[mid:])
        pending_batches.appendleft(batch_trace_ids[:mid])
        return 0

    def list_span_by_trace_ids(
        self,
        trace_ids: list[str],
        stats: SpanFetchStats | None = None,
        end_time: int | None = None,
        keep_columns: list[str] | None = None,
        round_deadline: float | None = None,
    ) -> list[dict[str, Any]]:
        """整页合批常规分页回查 Span；超限时拆离高占比嫌疑重 Trace（单查确认超限才跳过）或二分降批，受整轮预算约束。"""
        fetch_stats: SpanFetchStats = stats if stats is not None else SpanFetchStats()
        normalized_trace_ids: list[str] = list(dict.fromkeys(str(tid) for tid in trace_ids if tid))
        if not normalized_trace_ids:
            return []

        now: int = int(time.time())
        base_end_time: int = end_time if end_time is not None else now
        lookback_days: int = min(self._get_span_retention_days(), self.SPAN_FETCH_MAX_LOOKBACK_DAYS)
        retention_start_time: int = base_end_time - lookback_days * 86_400
        fetch_end_time: int = max(base_end_time, now) + self.SPAN_FETCH_END_BUFFER_SECONDS
        resolved_keep_columns: list[str] = keep_columns if keep_columns is not None else self.get_span_keep_columns()

        recovered_spans: list[dict[str, Any]] = []
        pending_batches: deque[list[str]] = deque([normalized_trace_ids])
        skipped_count: int = 0

        while pending_batches:
            batch_trace_ids: list[str] = pending_batches.popleft()
            try:
                batch_spans, trip_reason = self._fetch_span_batch(
                    batch_trace_ids,
                    retention_start_time=retention_start_time,
                    end_time=fetch_end_time,
                    keep_columns=resolved_keep_columns,
                    fetch_stats=fetch_stats,
                    round_deadline=round_deadline,
                )
            except Exception:
                skipped_count += len(batch_trace_ids)
                logger.exception(
                    "[trace_discovery] event=span_fetch_failed bk_biz_id=%s app_name=%s task_id=%s trace_count=%s",
                    self.bk_biz_id,
                    self.app_name,
                    self.task_id,
                    len(batch_trace_ids),
                )
                continue

            if trip_reason is None:
                recovered_spans.extend(batch_spans)
                continue

            if trip_reason == "round_budget":
                fetch_stats.budget_exhausted = True
                unfinished_count: int = len(batch_trace_ids) + sum(len(batch) for batch in pending_batches)
                skipped_count += unfinished_count
                logger.warning(
                    "[trace_discovery] event=span_batch_budget_exhausted bk_biz_id=%s app_name=%s task_id=%s "
                    "remaining_trace_count=%s prefix_spans=%s",
                    self.bk_biz_id,
                    self.app_name,
                    self.task_id,
                    unfinished_count,
                    len(batch_spans),
                )
                break

            skipped_count += self._isolate_tripped_batch(batch_trace_ids, batch_spans, pending_batches)

        if skipped_count:
            fetch_stats.partial_batches += 1
            fetch_stats.skipped_trace_ids += skipped_count
        return recovered_spans

    def _discover_handle(self, discoverer: DiscoverBase, spans: list[dict[str, Any]], remain_data: Any) -> bool:
        start: float = time.monotonic()
        try:
            discoverer.discover(spans, remain_data)
        except Exception:
            logger.exception(
                "[trace_discovery] event=discoverer_failed bk_biz_id=%s app_name=%s "
                "task_id=%s discoverer=%s span_count=%s duration_s=%.3f",
                self.bk_biz_id,
                self.app_name,
                self.task_id,
                type(discoverer).__name__,
                len(spans),
                time.monotonic() - start,
            )
            return False

        return True

    def _discover_spans(
        self,
        spans: list[dict[str, Any]],
        template: list[tuple[DiscoverBase, Any]],
        is_fallback: bool = False,
    ) -> bool:
        """按 Span kind 分发；兜底轮重读已有对象，沿用同轮规则快照并跳过依赖 Trace 上下文的发现器。"""
        if not spans and not is_fallback:
            return True
        filter_spans: list[dict[str, Any]] = [span for span in spans if span[OtlpKey.KIND] in self.FILTER_KIND]
        topo_params: list[tuple[DiscoverBase, list[dict[str, Any]], Any]] = []
        for discoverer, remain_data in template:
            if is_fallback:
                if discoverer.DISCOVERY_REQUIRES_TRACE_CONTEXT:
                    continue
                # 常规轮已完成写入，不能继续用轮次开始前的快照判断是否需要创建。
                discoverer = type(discoverer)(self.bk_biz_id, self.app_name, discoverer._rule_instances)
                remain_data = discoverer.get_remain_data()
            selected_spans: list[dict[str, Any]] = spans if discoverer.DISCOVERY_ALL_SPANS else filter_spans
            topo_params.append((discoverer, selected_spans, remain_data))
        pool = ThreadPool()
        results: list[bool] = pool.map_ignore_exception(self._discover_handle, topo_params)
        return len(results) == len(topo_params) and all(results)

    @classmethod
    def calculate_fallback_start(cls, last_check: Any, end_time: int) -> int:
        """根据 Redis 检查点计算按服务折叠兜底查询左边界（秒），供单应用兜底发现与共享表探活共用。"""
        lower_bound: int = end_time - cls.FALLBACK_MAX_LOOKBACK_SECONDS
        if last_check is None or last_check == "":
            return lower_bound
        try:
            checkpoint: int = int(last_check)
        except (TypeError, ValueError):
            return lower_bound
        # 时钟回拨或异常未来时间戳时回看完整 1 h 有界窗口，防止用大于等于当前时间的左边界漏扫数据。
        if checkpoint >= end_time:
            return lower_bound
        return max(checkpoint, lower_bound)

    @classmethod
    def cleanup_idle(
        cls,
        bk_biz_id: int,
        app_name: str,
        retention_days: int,
        check_lease: Callable[[], None] | None = None,
    ) -> None:
        """对探活确认空闲的应用执行轻量拓扑过期与超量清理，不加载发现规则且不改动检查点。"""
        for discover_cls in DiscoverContainer.list_discovers(TelemetryDataType.TRACE.value):
            if check_lease is not None:
                check_lease()
            # 显式传入空规则列表规避 ApmTopoDiscoverRule 规则查库，并在实例级绑定续期锁校验回调。
            discoverer: DiscoverBase = discover_cls(
                bk_biz_id,
                app_name,
                rule_instances=[],
                check_lease=check_lease,
            )
            if isinstance(discoverer, CachedDiscoverMixin):
                discoverer.cleanup_idle(retention_days)
            elif discoverer.model is TopoNode:
                # Trace 静默期间 Log / Profile 仍可能持续写入 TopoNode，需保留 100,000 上限淘汰与 180 天过期清理。
                discoverer.clear_if_overflow()
                if check_lease is not None:
                    check_lease()
                discoverer.clear_expired()

    def discover(self) -> bool:
        """常规发现后按服务折叠补齐稀疏服务，并记录所选 Span 的 Trace 心跳。"""
        start = datetime.datetime.now()
        end_time: int = int(start.timestamp())
        round_deadline: float = time.monotonic() + self.ROUND_BUDGET_SECONDS
        success: bool = True
        trace_id_count = 0
        span_count = 0

        # 同一轮仅加载一次规则快照，字段投影、常规发现与兜底发现共用。
        rule_instances: list[ApmTopoDiscoverRule] = ApmTopoDiscoverRule.get_application_rule(
            self.bk_biz_id, self.app_name, _type="all"
        )
        keep_columns: list[str] = self.get_span_keep_columns(rule_instances)

        # 提前读取各发现器的已有对象。
        topo_params_template: list[tuple[DiscoverBase, Any]] = []
        for discover_cls in DiscoverContainer.list_discovers(TelemetryDataType.TRACE.value):
            discoverer = discover_cls(self.bk_biz_id, self.app_name, rule_instances)
            remain_data = discoverer.get_remain_data()
            if isinstance(discoverer, CachedDiscoverMixin):
                discoverer.begin_cache_batch()
            topo_params_template.append((discoverer, remain_data))

        cache_flush_success = True
        page_stats = TracePageStats()
        fetch_stats = SpanFetchStats()
        span_fetch_duration_s = 0.0
        discovery_duration_s = 0.0
        trace_pages = self.list_trace_ids(page_stats, end_time, round_deadline)
        try:
            for trace_ids in trace_pages:
                if not trace_ids:
                    continue

                trace_id_count += len(trace_ids)

                span_fetch_started = time.monotonic()
                all_spans: list[dict[str, Any]] = self.list_span_by_trace_ids(
                    trace_ids,
                    stats=fetch_stats,
                    end_time=end_time,
                    keep_columns=keep_columns,
                    round_deadline=round_deadline,
                )
                span_fetch_duration_s += time.monotonic() - span_fetch_started
                span_count += len(all_spans)
                discovery_started = time.monotonic()
                success = self._discover_spans(all_spans, topo_params_template) and success
                discovery_duration_s += time.monotonic() - discovery_started
                if fetch_stats.budget_exhausted:
                    break
        finally:
            trace_pages.close()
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
        cache: ApmCacheHandler = ApmCacheHandler()
        check_key: str = cache.get_cache_key(ApmCacheType.TRACE_DISCOVERY_CHECK, self.bk_biz_id, self.app_name)
        last_check = cache.redis_client.get(check_key)
        start_time: int = self.calculate_fallback_start(last_check, end_time)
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

        budget_exhausted: bool = page_stats.budget_exhausted or fetch_stats.budget_exhausted
        logger.info(
            "[trace_discovery] event=summary bk_biz_id=%s app_name=%s task_id=%s "
            "trace_count=%s span_count=%s service_count=%s fallback_duration_s=%.3f "
            "trace_page_requests=%s trace_page_duration_s=%.3f span_fetch_requests=%s "
            "span_fetch_duration_s=%.3f regular_discovery_duration_s=%.3f "
            "partial_batches=%s skipped_trace_ids=%s budget_exhausted=%s "
            "trace_scan_hits=%s trace_id_limit_reached=%s",
            self.bk_biz_id,
            self.app_name,
            self.task_id,
            trace_id_count,
            span_count,
            len(last_spans),
            time.monotonic() - fallback_started,
            page_stats.requests,
            page_stats.query_duration_s,
            fetch_stats.requests,
            span_fetch_duration_s,
            discovery_duration_s,
            fetch_stats.partial_batches,
            fetch_stats.skipped_trace_ids,
            budget_exhausted,
            page_stats.scanned_hits,
            page_stats.limit_reached,
        )
        regular_success: bool = success and fetch_stats.partial_batches == 0 and not budget_exhausted
        return regular_success and checkpoint_ready

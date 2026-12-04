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
import logging
import time
from abc import ABC
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from opentelemetry.semconv.resource import ResourceAttributes

from apm import constants
from apm.constants import ApmCacheConfig, ApmCacheType, DiscoverRuleType
from apm.core.discover.cached_mixin import CachedDiscoverMixin
from apm.core.discover.instance_data import BaseInstanceData
from apm.core.handlers.apm_cache_handler import ApmCacheHandler
from apm.core.handlers.query.span_query import SpanQuery
from apm.models import ApmApplication, ApmTopoDiscoverRule, TopoNode, TraceDataSource
from apm.utils.base import encoded_json_bytes
from bkm_space.utils import bk_biz_id_to_space_uid
from bkmonitor.data_source.data_source import BkApmTraceDataSource
from bkmonitor.data_source.unify_query.builder import QueryConfigBuilder, UnifyQueryCompiler, UnifyQuerySet
from bkmonitor.data_source.unify_query.query import UnifyQuery
from bkmonitor.data_source.utils.apm import TraceDatasourceTarget, TraceQueryGuard
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from bkmonitor.utils.thread_backend import ThreadPool
from constants.apm import OtlpKey, SpanKind, TelemetryDataType
from core.drf_resource import api
from core.drf_resource.exceptions import CustomException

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


@dataclass
class TracePageStats:
    requests: int = 0
    query_duration_s: float = 0.0
    budget_exhausted: bool = False


@dataclass
class SpanFetchStats:
    requests: int = 0
    partial_batches: int = 0
    skipped_trace_ids: int = 0
    budget_exhausted: bool = False


@dataclass
class _SpanScrollResult:
    spans: list[dict[str, Any]] = field(default_factory=list)
    trip_reason: str | None = None
    prefix_span_count: int = 0
    prefix_bytes: int = 0
    trace_counts: Counter[str] = field(default_factory=Counter)
    trace_bytes: Counter[str] = field(default_factory=Counter)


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
    ):
        self.bk_biz_id = bk_biz_id
        self.bk_tenant_id = bk_biz_id_to_bk_tenant_id(bk_biz_id)
        self.app_name = app_name
        self._rule_instances: list[ApmTopoDiscoverRule] | None = rule_instances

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


class TopoHandler:
    """编排常规 Trace 发现与按服务折叠的兜底发现，完成后维护服务 Trace 心跳。"""

    ROUND_BUDGET_SECONDS = 10 * 60
    TRACE_ID_LOOKBACK_US = 10 * 60 * 1_000_000
    FALLBACK_MAX_LOOKBACK_SECONDS = 60 * 60
    # 每一页最多枚举多少个 TraceID
    TRACE_ID_PAGE_SIZE = 100
    SPAN_SCROLL_PAGE_SIZE = 2000
    SPAN_SCROLL_TTL = "20s"
    SPAN_BATCH_MAX_SPANS = 20000
    SPAN_BATCH_MAX_BYTES = 32 * 1024 * 1024
    SPAN_BATCH_MAX_DURATION_SECONDS = 60.0
    HEAVY_TRACE_MIN_RATIO = 0.2
    HEAVY_TRACE_MIN_SPANS = 2000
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

        whole_object_prefixes: tuple[str, ...] = (f"{OtlpKey.RESOURCE}.", f"{OtlpKey.STATUS}.")
        active_rules: list[ApmTopoDiscoverRule] = (
            rule_instances
            if rule_instances is not None
            else ApmTopoDiscoverRule.get_application_rule(self.bk_biz_id, self.app_name, _type="all")
        )
        for rule in active_rules:
            for raw_keys in (rule.predicate_key, rule.instance_key, rule.endpoint_key):
                if not raw_keys:
                    continue
                for raw_key in raw_keys.split(","):
                    field_name: str = raw_key.strip()
                    if not field_name or field_name.startswith(whole_object_prefixes):
                        continue
                    fields.append(field_name)

        return list(dict.fromkeys(fields))

    def _get_span_retention_days(self) -> int:
        default_days: int = int(settings.APM_APP_DEFAULT_ES_RETENTION)
        datasource = getattr(self, "datasource", None)
        if not datasource:
            return default_days
        try:
            retention: Any = datasource.retention
        except (IndexError, AttributeError):
            return default_days
        return (
            retention
            if isinstance(retention, int) and not isinstance(retention, bool) and retention > 0
            else default_days
        )

    def _compile_raw_query(
        self, query_builder: QueryConfigBuilder
    ) -> tuple[BkApmTraceDataSource, list[dict[str, Any]]]:
        queryset: UnifyQuerySet = (
            UnifyQuerySet().scope(self.bk_biz_id).time_agg(False).time_align(False).add_query(query_builder)
        )
        _, query_body = UnifyQueryCompiler(queryset.query, using="unifyquery", connection=None).as_sql()
        query_config: dict[str, Any] = query_body["query_configs"][0]
        data_source: BkApmTraceDataSource = BkApmTraceDataSource(
            bk_biz_id=self.bk_biz_id,
            bk_tenant_id=bk_biz_id_to_bk_tenant_id(self.bk_biz_id),
            **query_config,
        )
        return data_source, data_source.to_unify_query_config()

    def _build_raw_request_params(
        self,
        query_list: list[dict[str, Any]],
        start_us: int,
        end_us: int,
        limit: int,
        order_by: list[str],
        *,
        scroll: str | None = None,
        is_search_after: bool = False,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "query_list": query_list,
            "metric_merge": query_list[0]["reference_name"],
            "start_time": str(start_us),
            "end_time": str(max(start_us, end_us - 1)),
            "step": "1m",
            "limit": limit,
            "_from": 0,
            "space_uid": bk_biz_id_to_space_uid(self.bk_biz_id),
            "timezone": timezone.get_current_timezone_name(),
            "order_by": order_by,
            "not_time_align": True,
        }
        if scroll:
            params["scroll"] = scroll
        if is_search_after:
            params["is_search_after"] = True
        return params

    @staticmethod
    def _request_raw_page(params: dict[str, Any]) -> dict[str, Any]:
        response: Any = api.unify_query.query_raw(**params)
        if not isinstance(response, dict):
            raise RuntimeError(f"unify-query raw response must be dict, got {type(response).__name__}")
        status: Any = response.get("status")
        if status:
            raise RuntimeError(f"unify-query raw query returned error status: {status}")
        rows: Any = response.get("list")
        if rows is not None and not isinstance(rows, list):
            raise RuntimeError(f"unify-query raw response list must be list, got {type(rows).__name__}")
        return response

    @staticmethod
    def _validate_raw_route(response: dict[str, Any]) -> dict[str, Any]:
        result_table_options: Any = response.get("result_table_options")
        if not isinstance(result_table_options, dict) or not result_table_options:
            raise RuntimeError("unify-query raw response missing valid result_table_options")
        if "result_table_id" in response and not response["result_table_id"]:
            raise RuntimeError("unify-query raw response returned empty result_table_id")
        return result_table_options

    def list_trace_ids(
        self,
        stats: TracePageStats,
        window_end_us: int | None = None,
        round_deadline: float | None = None,
    ) -> Iterator[list[str]]:
        """基于 UQ bkapm 路由按 end_time 折叠升序 + search_after 枚举近 10 min 的 TraceID。"""
        deadline: float = round_deadline if round_deadline is not None else time.monotonic() + self.ROUND_BUDGET_SECONDS

        def _mark_budget_exhausted() -> bool:
            if time.monotonic() < deadline:
                return False
            stats.budget_exhausted = True
            logger.warning(
                "[TopoHandler] bk_biz_id=%s app_name=%s list trace_ids over %s, break",
                self.bk_biz_id,
                self.app_name,
                constants.DISCOVER_TIME_RANGE,
            )
            return True

        if _mark_budget_exhausted():
            return

        end_us: int = window_end_us if window_end_us is not None else time.time_ns() // 1_000
        start_us: int = max(0, end_us - self.TRACE_ID_LOOKBACK_US)
        query_builder: QueryConfigBuilder = (
            TraceQueryGuard.get_q([self._trace_target])
            .time_field(OtlpKey.END_TIME)
            .filter(**{f"{OtlpKey.TRACE_ID}__exists": ""})
            .distinct(OtlpKey.TRACE_ID)
            .values(OtlpKey.TRACE_ID)
        )
        _, query_list = self._compile_raw_query(query_builder)
        request_params: dict[str, Any] = self._build_raw_request_params(
            query_list=query_list,
            start_us=start_us,
            end_us=end_us,
            limit=self.TRACE_ID_PAGE_SIZE,
            order_by=[OtlpKey.TRACE_ID],
            is_search_after=True,
        )
        prev_cursor: tuple[tuple[str, tuple[Any, ...]], ...] | None = None

        while not _mark_budget_exhausted():
            stats.requests += 1
            query_started: float = time.monotonic()
            response: dict[str, Any] = self._request_raw_page(request_params)
            stats.query_duration_s += time.monotonic() - query_started

            rows: list[dict[str, Any]] = response.get("list") or []
            if not rows:
                break

            result_table_options: dict[str, Any] = self._validate_raw_route(response)
            cursor: tuple[tuple[str, tuple[Any, ...]], ...] = tuple(
                (str(table_uuid), tuple(option["search_after"]))
                for table_uuid, option in sorted(result_table_options.items())
                if isinstance(option, dict) and isinstance(option.get("search_after"), list) and option["search_after"]
            )
            if not cursor or cursor == prev_cursor:
                raise RuntimeError("unify-query trace enumeration returned non-empty page without advancing cursor")

            page_trace_ids: list[str] = list(
                dict.fromkeys(str(row[OtlpKey.TRACE_ID]) for row in rows if row.get(OtlpKey.TRACE_ID))
            )

            if _mark_budget_exhausted():
                break
            yield page_trace_ids

            prev_cursor = cursor
            request_params["result_table_options"] = result_table_options

    def _scroll_span_batch(
        self,
        trace_ids: list[str],
        retention_start_us: int,
        window_end_us: int,
        keep_columns: list[str],
        stats: SpanFetchStats | None = None,
        round_deadline: float | None = None,
    ) -> _SpanScrollResult:
        """通过 UQ 原生 Scroll 按保留期拉取单批 TraceID 的全部 Span，超限或整轮预算耗尽时提前中止。"""
        now: float = time.monotonic()
        if round_deadline is not None and now >= round_deadline:
            return _SpanScrollResult(trip_reason="round_budget")
        batch_deadline: float = now + self.SPAN_BATCH_MAX_DURATION_SECONDS

        query_builder: QueryConfigBuilder = (
            TraceQueryGuard.get_q([self._trace_target])
            .time_field(OtlpKey.END_TIME)
            .filter(**{f"{OtlpKey.TRACE_ID}__eq": trace_ids})
            .values(*keep_columns)
        )
        data_source, query_list = self._compile_raw_query(query_builder)
        request_params: dict[str, Any] = self._build_raw_request_params(
            query_list=query_list,
            start_us=retention_start_us,
            end_us=window_end_us,
            limit=self.SPAN_SCROLL_PAGE_SIZE,
            order_by=[],
            scroll=self.SPAN_SCROLL_TTL,
        )
        spans: list[dict[str, Any]] = []
        trace_counts: Counter[str] = Counter()
        trace_bytes: Counter[str] = Counter()
        row_count: int = 0
        total_bytes: int = 0

        def _tripped(reason: str) -> _SpanScrollResult:
            return _SpanScrollResult(
                trip_reason=reason,
                prefix_span_count=row_count,
                prefix_bytes=total_bytes,
                trace_counts=trace_counts,
                trace_bytes=trace_bytes,
            )

        while True:
            now = time.monotonic()
            if round_deadline is not None and now >= round_deadline:
                return _tripped("round_budget")
            if now >= batch_deadline:
                return _tripped("max_duration")

            if stats is not None:
                stats.requests += 1
            response: dict[str, Any] = self._request_raw_page(request_params)
            result_table_options: dict[str, Any] = self._validate_raw_route(response)

            raw_rows: list[dict[str, Any]] = response.get("list") or []
            if not raw_rows:
                return _SpanScrollResult(spans=spans)

            row_count += len(raw_rows)
            for row in raw_rows:
                row_bytes: int = encoded_json_bytes(row)
                total_bytes += row_bytes
                trace_id: Any = row.get(OtlpKey.TRACE_ID)
                if trace_id:
                    trace_id_str: str = str(trace_id)
                    trace_counts[trace_id_str] += 1
                    trace_bytes[trace_id_str] += row_bytes

            now = time.monotonic()
            trip_reason: str | None = None
            if row_count >= self.SPAN_BATCH_MAX_SPANS:
                trip_reason = "max_spans"
            elif total_bytes >= self.SPAN_BATCH_MAX_BYTES:
                trip_reason = "max_bytes"
            elif round_deadline is not None and now >= round_deadline:
                trip_reason = "round_budget"
            elif now >= batch_deadline:
                trip_reason = "max_duration"

            if trip_reason is not None:
                return _tripped(trip_reason)

            if not any(
                isinstance(option, dict) and bool(option.get("scroll_id")) for option in result_table_options.values()
            ):
                raise RuntimeError("unify-query scroll returned non-empty page without scroll_id")

            processed_rows: list[dict[str, Any]] = UnifyQuery.process_unify_query_log(request_params, response)
            spans.extend(data_source.process_unify_query_log(processed_rows))
            request_params["result_table_options"] = result_table_options

    def list_span_by_trace_ids(
        self,
        trace_ids: list[str],
        window_end_us: int | None = None,
        keep_columns: list[str] | None = None,
        stats: SpanFetchStats | None = None,
        round_deadline: float | None = None,
    ) -> list[dict[str, Any]]:
        """整页合批 Scroll 回查 Span；超限时剔除高占比重 Trace 重查其余正常 ID 或二分降批，受整轮预算约束。"""
        normalized_trace_ids: list[str] = list(dict.fromkeys(str(tid) for tid in trace_ids if tid))
        if not normalized_trace_ids:
            return []

        end_us: int = window_end_us if window_end_us is not None else time.time_ns() // 1_000
        retention_days: int = self._get_span_retention_days()
        retention_start_us: int = max(0, end_us - retention_days * 86_400_000_000)
        resolved_keep_columns: list[str] = keep_columns if keep_columns is not None else self.get_span_keep_columns()

        recovered_spans: list[dict[str, Any]] = []
        pending_batches: deque[list[str]] = deque([normalized_trace_ids])
        batch_had_partial: bool = False
        skipped_count: int = 0
        budget_exhausted: bool = False

        while pending_batches:
            batch_trace_ids: list[str] = pending_batches.popleft()
            try:
                scroll_result: _SpanScrollResult = self._scroll_span_batch(
                    batch_trace_ids,
                    retention_start_us=retention_start_us,
                    window_end_us=end_us,
                    keep_columns=resolved_keep_columns,
                    stats=stats,
                    round_deadline=round_deadline,
                )
            except Exception:
                batch_had_partial = True
                skipped_count += len(batch_trace_ids)
                logger.exception(
                    "[trace_discovery] event=span_fetch_failed bk_biz_id=%s app_name=%s task_id=%s trace_count=%s",
                    self.bk_biz_id,
                    self.app_name,
                    self.task_id,
                    len(batch_trace_ids),
                )
                continue

            if scroll_result.trip_reason is None:
                recovered_spans.extend(scroll_result.spans)
                continue

            if scroll_result.trip_reason == "round_budget":
                budget_exhausted = True
                batch_had_partial = True
                unfinished_count: int = len(batch_trace_ids) + sum(len(batch) for batch in pending_batches)
                skipped_count += unfinished_count
                logger.warning(
                    "[trace_discovery] event=span_batch_budget_exhausted bk_biz_id=%s app_name=%s task_id=%s "
                    "remaining_trace_count=%s prefix_spans=%s prefix_bytes=%s",
                    self.bk_biz_id,
                    self.app_name,
                    self.task_id,
                    unfinished_count,
                    scroll_result.prefix_span_count,
                    scroll_result.prefix_bytes,
                )
                break

            if scroll_result.trip_reason == "max_bytes":
                metric_by_trace: Counter[str] = scroll_result.trace_bytes
                metric_total: int = scroll_result.prefix_bytes
            else:
                metric_by_trace = scroll_result.trace_counts
                metric_total = scroll_result.prefix_span_count
            heavy_ratio_threshold: float = metric_total * self.HEAVY_TRACE_MIN_RATIO

            heavy_trace_ids: set[str] = {
                tid
                for tid in batch_trace_ids
                if scroll_result.trace_counts[tid] >= self.HEAVY_TRACE_MIN_SPANS
                or (metric_total > 0 and metric_by_trace[tid] >= heavy_ratio_threshold)
            }
            if not heavy_trace_ids and len(batch_trace_ids) <= 1:
                heavy_trace_ids = set(batch_trace_ids)

            if heavy_trace_ids:
                remaining_trace_ids: list[str] = [tid for tid in batch_trace_ids if tid not in heavy_trace_ids]
                batch_had_partial = True
                skipped_count += len(heavy_trace_ids)
                logger.warning(
                    "[trace_discovery] event=span_batch_tripped bk_biz_id=%s app_name=%s task_id=%s "
                    "reason=%s batch_trace_count=%s prefix_spans=%s prefix_bytes=%s "
                    "skipped_trace_count=%s remaining_trace_count=%s",
                    self.bk_biz_id,
                    self.app_name,
                    self.task_id,
                    scroll_result.trip_reason,
                    len(batch_trace_ids),
                    scroll_result.prefix_span_count,
                    scroll_result.prefix_bytes,
                    len(heavy_trace_ids),
                    len(remaining_trace_ids),
                )
                if remaining_trace_ids:
                    pending_batches.appendleft(remaining_trace_ids)
                continue

            mid: int = len(batch_trace_ids) // 2
            logger.warning(
                "[trace_discovery] event=span_batch_halved bk_biz_id=%s app_name=%s task_id=%s "
                "reason=%s batch_trace_count=%s prefix_spans=%s prefix_bytes=%s left_count=%s right_count=%s",
                self.bk_biz_id,
                self.app_name,
                self.task_id,
                scroll_result.trip_reason,
                len(batch_trace_ids),
                scroll_result.prefix_span_count,
                scroll_result.prefix_bytes,
                mid,
                len(batch_trace_ids) - mid,
            )
            pending_batches.appendleft(batch_trace_ids[mid:])
            pending_batches.appendleft(batch_trace_ids[:mid])

        if stats is not None:
            if batch_had_partial:
                stats.partial_batches += 1
            stats.skipped_trace_ids += skipped_count
            if budget_exhausted:
                stats.budget_exhausted = True
        return recovered_spans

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

    def _discover_spans(
        self,
        spans: list[dict[str, Any]],
        template: list[tuple[DiscoverBase, Any]],
        is_fallback: bool = False,
    ) -> bool:
        """按 Span kind 分发；兜底轮重读已有对象，沿用同轮规则快照并跳过依赖 Trace 上下文的发现器。"""
        filter_spans: list[dict[str, Any]] = [span for span in spans if span[OtlpKey.KIND] in self.FILTER_KIND]
        topo_params: list[tuple[DiscoverBase, list[dict[str, Any]], str, Any]] = []
        for discoverer, remain_data in template:
            if is_fallback and discoverer.DISCOVERY_REQUIRES_TRACE_CONTEXT:
                continue
            if is_fallback:
                # 常规轮已完成写入，不能继续用轮次开始前的快照判断是否需要创建。
                discoverer = type(discoverer)(
                    self.bk_biz_id, self.app_name, getattr(discoverer, "_rule_instances", None)
                )
                remain_data = discoverer.get_remain_data()
            selected_spans = spans if discoverer.DISCOVERY_ALL_SPANS else filter_spans
            topo_params.append((discoverer, selected_spans, "topo", remain_data))
        pool = ThreadPool()
        results: list[bool] = pool.map_ignore_exception(self._discover_handle, topo_params)
        return len(results) == len(topo_params) and all(results)

    def discover(self) -> bool:
        """常规发现后按服务折叠补齐稀疏服务，并记录所选 Span 的 Trace 心跳。"""
        start: datetime.datetime = datetime.datetime.now()
        window_end_us: int = int(start.replace(microsecond=0).timestamp()) * 1_000_000 + start.microsecond
        round_deadline: float = time.monotonic() + self.ROUND_BUDGET_SECONDS
        success: bool = True
        trace_id_count: int = 0
        span_count: int = 0

        # 同一轮仅加载一次规则快照，字段投影、常规发现与兜底发现共用。
        discover_classes = DiscoverContainer.list_discovers(TelemetryDataType.TRACE.value)
        rule_instances: list[ApmTopoDiscoverRule] = ApmTopoDiscoverRule.get_application_rule(
            self.bk_biz_id, self.app_name, _type="all"
        )
        keep_columns: list[str] = self.get_span_keep_columns(rule_instances)

        # 提前读取各发现器的已有对象。
        topo_params_template: list[tuple[DiscoverBase, Any]] = []
        for discover_cls in discover_classes:
            discoverer = discover_cls(self.bk_biz_id, self.app_name, rule_instances)
            remain_data = discoverer.get_remain_data()
            if isinstance(discoverer, CachedDiscoverMixin):
                discoverer.begin_cache_batch()
            topo_params_template.append((discoverer, remain_data))

        cache_flush_success: bool = True
        page_stats: TracePageStats = TracePageStats()
        span_stats: SpanFetchStats = SpanFetchStats()
        span_fetch_duration_s: float = 0.0
        discovery_duration_s: float = 0.0
        try:
            for trace_ids in self.list_trace_ids(
                page_stats,
                window_end_us=window_end_us,
                round_deadline=round_deadline,
            ):
                if not trace_ids:
                    continue

                trace_id_count += len(trace_ids)

                span_fetch_started: float = time.monotonic()
                all_spans: list[dict[str, Any]] = self.list_span_by_trace_ids(
                    trace_ids,
                    window_end_us=window_end_us,
                    keep_columns=keep_columns,
                    stats=span_stats,
                    round_deadline=round_deadline,
                )
                span_fetch_duration_s += time.monotonic() - span_fetch_started
                if all_spans:
                    span_count += len(all_spans)
                    discovery_started: float = time.monotonic()
                    success = self._discover_spans(all_spans, topo_params_template) and success
                    discovery_duration_s += time.monotonic() - discovery_started
                if span_stats.budget_exhausted:
                    page_stats.budget_exhausted = True
                    break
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
            "trace_page_requests=%s trace_page_duration_s=%.3f span_fetch_requests=%s "
            "span_fetch_duration_s=%.3f regular_discovery_duration_s=%.3f "
            "partial_batches=%s skipped_trace_ids=%s budget_exhausted=%s",
            self.bk_biz_id,
            self.app_name,
            self.task_id,
            trace_id_count,
            span_count,
            len(last_spans),
            time.monotonic() - fallback_started,
            page_stats.requests,
            page_stats.query_duration_s,
            span_stats.requests,
            span_fetch_duration_s,
            discovery_duration_s,
            span_stats.partial_batches,
            span_stats.skipped_trace_ids,
            page_stats.budget_exhausted,
        )
        regular_success: bool = success and span_stats.partial_batches == 0 and not page_stats.budget_exhausted
        return regular_success and checkpoint_ready

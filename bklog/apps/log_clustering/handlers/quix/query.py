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

import logging
from collections import defaultdict
from copy import deepcopy
from datetime import timedelta

import arrow
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.api import TransferApi, UnifyQueryApi
from apps.api.constants import CACHE_TIME_FIVE_MINUTES
from apps.log_clustering.constants import (
    DEFAULT_TIME_FIELD,
    QUIX_SIGNATURE_FIELD,
    SIGNATURE_FIELD,
    ClusteringOperationStatusEnum,
    ClusteringOperationTypeEnum,
)
from apps.log_clustering.handlers.pattern import PatternHandler
from apps.log_clustering.handlers.quix.adapter import FILTER_OP_TO_METHOD, bkdata_pattern_label, clustering_table_id
from apps.log_clustering.handlers.quix.config import pattern_full_lookup_enabled
from apps.log_clustering.models import LogClusteringOperation, LogClusteringRuntime
from apps.log_clustering.utils.pattern import to_placeholder_pattern
from apps.log_search.handlers.index_set import BaseIndexSetHandler
from apps.log_search.metrics import GROUP_LOOKUP_INCOMPLETE
from apps.log_search.models import LogIndexSet
from apps.log_search.utils import get_search_request_scope
from apps.log_unifyquery.constants import BASE_OP_MAP
from apps.log_unifyquery.handler.base import UnifyQueryHandler
from apps.log_unifyquery.handler.pattern import UnifyQueryPatternHandler
from apps.log_unifyquery.partial import is_partial_result
from apps.utils.function import get_field_value
from apps.utils.local import get_local_param, get_request_tenant_id
from apps.utils.time_handler import generate_time_range


logger = logging.getLogger(__name__)
PATTERN_LOOKUP_GRACE = timedelta(hours=1)


def get_query_runtime(index_set_id):
    return LogClusteringRuntime.objects.filter(index_set_id=index_set_id, bk_tenant_id=get_request_tenant_id()).first()


def apply_query_scope(index_set, params, request):
    biz_id, space_uid = get_search_request_scope(request, params)
    biz_id, space_uid = LogIndexSet.resolve_search_scope(index_set, biz_id, space_uid)
    # C12 的两条路由只登记在源空间，不能把平台级索引的跨空间查询提升到归属空间。
    if space_uid != index_set.space_uid:
        raise PermissionDenied("聚类查询需要源索引集空间的访问权限")
    params["bk_biz_id"] = biz_id


class ClusteringPreviewQuery(UnifyQueryHandler):
    """趋势和样例使用相同的候选规则，直接查询原始日志。"""

    _LUCENE_LITERAL = str.maketrans({char: "\\" + char for char in r'\.?+*|{}[]()"#@&<>~^$'})

    def _transform_additions(self, index_info):
        fields, conditions = [], []
        for rule in self.search_params["addition"]:
            if not isinstance(rule, dict) or rule.get("operator") not in FILTER_OP_TO_METHOD:
                raise ValidationError("不支持的预览过滤条件")
            values = rule.get("value")
            field = rule.get("field")
            if not isinstance(field, str) or not field or not isinstance(values, list) or not values:
                raise ValidationError("预览过滤条件缺少字段或值")
            if fields:
                condition = str(rule.get("condition") or "and").lower()
                if condition not in ("and", "or"):
                    raise ValidationError("不支持的预览过滤条件连接符")
                conditions.append(condition)
            operator = rule["operator"]
            values = [str(value) for value in values]
            if operator in BASE_OP_MAP:
                op = BASE_OP_MAP[operator]
            else:
                # ES regexp 在整个索引词上匹配。转义 Lucene 保留字符，以锚点让 UnifyQuery 生成前缀或后缀表达式。
                op = "nreq" if operator.startswith("not_") else "req"
                values = [value.translate(self._LUCENE_LITERAL) for value in values]
                values = ["^" + value if operator.endswith("starts_with") else value + "$" for value in values]
            fields.append({"field_name": field, "op": op, "value": values})
        return {"field_list": fields, "condition_list": conditions}

    @staticmethod
    def query_ts_reference(search_dict, raise_exception=True):
        return UnifyQueryHandler.query_ts_reference(search_dict, raise_exception=raise_exception)


def signature_condition(field):
    return field in (SIGNATURE_FIELD, QUIX_SIGNATURE_FIELD) or field.startswith("__dist_")


def get_signature_fields(addition):
    fields = (item.get("field", "") for item in addition)
    return {field for field in fields if signature_condition(field)}


def result_query(index_set_id, config, params, *, allow_partial_results=False):
    threshold = config["distance_threshold"]
    params = deepcopy(params)
    params["addition"] = params.get("addition") or []
    for condition in params["addition"]:
        field = condition.get("field", "")
        if field.startswith("__dist_"):
            if field != f"__dist_{threshold.replace('.', '')}":
                raise ValidationError("签名过滤条件与生效的聚类档位不一致")
        if signature_condition(field):
            condition["field"] = SIGNATURE_FIELD
    return ClusteredLogQuery({**params, "index_set_ids": [index_set_id]}, allow_partial_results=allow_partial_results)


class ClusteredLogQuery(UnifyQueryPatternHandler):
    def _query_time_field(self, index_set_id):
        # 组聚类路由只包含自采表，普通组的首个成员可能使用其他时间字段。
        if self.index_set["index_set_obj"].is_group:
            return DEFAULT_TIME_FIELD
        return super()._query_time_field(index_set_id)

    def init_base_dict(self):
        query = super().init_base_dict()
        query["query_list"][0]["table_id"] = BaseIndexSetHandler.get_data_label(
            self.index_set_ids[0], clustered_rt=True
        )
        return query

    def query_pattern(self):
        # 请求不带排序，页面顺序在这里按计数补齐；terms 截断时默认也保留计数最高的签名。
        return sorted(super().query_pattern(), key=lambda row: row["doc_count"], reverse=True)

    @staticmethod
    def query_ts_reference(search_dict, raise_exception=True):
        # 签名聚合只读桶计数。-_value 会被转成按签名字段的文档排序，
        # 开启前已有的原表索引没有该字段 mapping 时会报错。
        return UnifyQueryPatternHandler.query_ts_reference(
            {**search_dict, "order_by": []}, raise_exception=raise_exception
        )


def _pattern_storage_policies(runtimes: list[LogClusteringRuntime]):
    tenant = runtimes[0].bk_tenant_id
    tables = [clustering_table_id(rt, "pattern") for rt in runtimes]
    keys = {table: f"log_clustering:pattern_storage:{tenant}:{table}" for table in tables}
    try:
        policies = cache.get_many(list(keys.values()))
    except Exception:
        logger.warning("读取聚类模板存储缓存失败，回源查询", exc_info=True)
        policies = {}

    missing = [table for table, key in keys.items() if key not in policies]
    if missing:
        storage = TransferApi.get_result_table_storage(
            {"result_table_list": ",".join(missing), "storage_type": "elasticsearch"},
            timeout=3,
            bk_tenant_id=tenant,
        )
        # 存储接口还包含集群认证信息，只缓存计算查询窗口所需的天数。
        fresh = {}
        for table in missing:
            config = storage[table]["storage_config"]
            days = int(config["retention"])
            warm_days = config["warm_phase_days"]
            if days <= 0 or not isinstance(warm_days, int) or warm_days < 0:
                raise ValueError(_("聚类模板保留期或转暖天数无效"))
            fresh[keys[table]] = (days, warm_days)
        policies.update(fresh)
        try:
            cache.set_many(fresh, timeout=CACHE_TIME_FIVE_MINUTES)
        except Exception:
            logger.warning("写入聚类模板存储缓存失败", exc_info=True)
    return policies.values()


def pattern_lookup_start(runtimes: list[LogClusteringRuntime], query: dict) -> arrow.Arrow:
    # 组路由共用一个时间窗口，只有全部模板表都已开启全周期反查且全热时才扩大范围。
    ids = [rt.index_set_id for rt in runtimes]
    if ids and not any(rt.active_config.get("pattern_rt") for rt in runtimes) and pattern_full_lookup_enabled(*ids):
        try:
            policies = _pattern_storage_policies(runtimes)
            if all(warm_days == 0 for _, warm_days in policies):
                return arrow.get(timezone.now()).shift(days=-max(days for days, _ in policies))
        except Exception:
            logger.warning("读取聚类模板保留期失败，沿用页面窗口 index_set_ids=%s", ids, exc_info=True)

    page_start, _ = generate_time_range(
        "customized",
        query["start_time"],
        query["end_time"],
        get_local_param("time_zone", settings.TIME_ZONE),
    )
    return page_start.shift(days=-1)


class QuixPatternHandler(PatternHandler):
    strict_query = True

    def __init__(self, runtime, query):
        super().__init__(runtime.index_set_id, query)
        self.runtime = runtime

    def pattern_search(self):
        config = self.runtime.active_config
        if not config or self._pattern_level != config["distance_threshold"].replace(".", ""):
            return []
        cutoff = self._reaccess_cutoff()
        if cutoff is not None:
            # 只影响本索引集的展示。备注仍留在业务维度，其他索引集继续按原记录继承
            self.remark_created_after = cutoff
        rows = super().pattern_search()
        if self._include_origin_log:
            self._fill_origin_logs(rows)
        return rows

    def _fill_origin_logs(self, rows):
        config = self.runtime.active_config
        fill_origin_logs(self, rows, config, lambda hit: get_field_value(hit, config["input_mapping"]["log"]))

    def _get_pattern_aggs_result(self, index_set_id, query):
        query = self._limit_to_current_access(query)
        if query is None:
            return []
        config = self.runtime.active_config
        return result_query(index_set_id, config, {**query, "agg_field": SIGNATURE_FIELD}).query_pattern()

    def _reaccess_cutoff(self):
        """第二次及以后成功开启的时刻。第一次开启不截断，恢复聚类也不会新增开启记录。"""
        if hasattr(self, "_cached_reaccess_cutoff"):
            return self._cached_reaccess_cutoff
        opened_at = list(
            LogClusteringOperation.objects.filter(
                index_set_id=self.runtime.index_set_id,
                operation_type=ClusteringOperationTypeEnum.ENABLE.value,
                status=ClusteringOperationStatusEnum.SUCCESS.value,
            )
            .order_by("-created_at")
            .values_list("created_at", flat=True)[:2]
        )
        self._cached_reaccess_cutoff = opened_at[0] if len(opened_at) == 2 else None
        return self._cached_reaccess_cutoff

    def _limit_to_current_access(self, query):
        cutoff = self._reaccess_cutoff()
        if cutoff is None:
            return query
        tz = get_local_param("time_zone", settings.TIME_ZONE)
        start, end = generate_time_range(
            query.get("time_range") or "customized", query.get("start_time"), query.get("end_time"), tz
        )
        cutoff_at = arrow.get(cutoff)
        if end <= cutoff_at:
            return None
        if start >= cutoff_at:
            return query
        limited = dict(query)
        limited["start_time"] = cutoff_at.to(tz).format("YYYY-MM-DD HH:mm:ss")
        limited["end_time"] = end.to(tz).format("YYYY-MM-DD HH:mm:ss")
        limited["time_range"] = "customized"
        return limited

    def _pattern_lookup_start(self):
        return pattern_lookup_start([self.runtime], self._query)

    def _signature_patterns(self, signatures):
        if not signatures:
            return []
        label = (
            bkdata_pattern_label(self._index_set_id)
            if self.runtime.active_config.get("pattern_rt")
            else f"{BaseIndexSetHandler.get_data_label(self._index_set_id)}_pattern"
        )
        lookup_start = self._pattern_lookup_start()
        cutoff = self._reaccess_cutoff()
        if cutoff is not None and lookup_start < arrow.get(cutoff):
            lookup_start = arrow.get(cutoff)
        return lookup_patterns(
            signatures,
            label,
            lookup_start,
            [str(self._index_set_id)],
            self._query["bk_biz_id"],
            self.runtime.bk_tenant_id,
        )


class GroupLookupBudget:
    """一次索引组查询内，模板和各分组样例共享反查次数上限。"""

    MAX_REQUESTS = 80
    MAX_ATTEMPTS = 4
    MAX_HITS = 2000

    def __init__(self, child_count):
        self.child_count = child_count
        # 同一签名在每个子集都命中时，一批也应能在允许的轮次内查完。
        self.batch_size = min(500, max(1, self.MAX_HITS // child_count) * self.MAX_ATTEMPTS)
        self.remaining = self.MAX_REQUESTS
        self.incomplete = set()

    def mark_incomplete(self, kind, reason):
        if (kind, reason) not in self.incomplete:
            self.incomplete.add((kind, reason))
            GROUP_LOOKUP_INCOMPLETE.labels(kind=kind, reason=reason).inc()
            logger.warning("索引组聚类反查不完整 kind=%s reason=%s", kind, reason)

    def take(self, kind, batch_size, attempt):
        if not self.remaining or attempt >= self.MAX_ATTEMPTS:
            self.mark_incomplete(kind, "request_limit" if not self.remaining else "batch_limit")
            return 0
        self.remaining -= 1
        # 各子表独立折叠后再合并裁剪，补查保持首轮窗口，避免重复签名持续挤占名额。
        return min(batch_size * self.child_count, self.MAX_HITS)


def lookup_patterns(signatures, label, lookup_start, child_ids, bk_biz_id, tenant_id, *, budget=None):
    start = str(int(lookup_start.timestamp() * 1000))
    records = {}
    for batch in PatternHandler._chunk_values(signatures, budget.batch_size if budget else 500):
        batch_size = len(batch)
        attempt = 0
        while batch:
            limit = budget.take("pattern", batch_size, attempt) if budget else len(batch)
            if not limit:
                break
            attempt += 1
            # 模板覆盖写会移动文档时间。每批刷新上界，覆盖查询期间更新的模板。
            end = str(int((timezone.now() + PATTERN_LOOKUP_GRACE).timestamp() * 1000))
            fields = [
                {"field_name": "index_set_id", "op": "eq", "value": child_ids},
                {"field_name": "signature", "op": "eq", "value": batch},
            ]
            result = UnifyQueryApi.query_ts_raw(
                {
                    "bk_biz_id": bk_biz_id,
                    "start_time": start,
                    "end_time": end,
                    "limit": limit,
                    "order_by": ["-dtEventTimeStamp"],
                    "metric_merge": "a",
                    "query_list": [
                        {
                            "table_id": label,
                            "data_source": settings.UNIFY_QUERY_DATA_SOURCE,
                            "field_name": "signature",
                            "reference_name": "a",
                            "conditions": {"field_list": fields, "condition_list": ["and"]},
                            "keep_columns": ["signature", "pattern", "dtEventTimeStamp"],
                            "collapse": {"field": "signature"},
                        }
                    ],
                },
                bk_tenant_id=tenant_id,
            )
            if budget and is_partial_result(result):
                budget.mark_incomplete("pattern", "partial")
            hits = result["list"]
            for hit in hits:
                # 跨集群可能分别折叠后返回同一签名，保留时间最新的一条。
                key = hit["signature"]
                if key not in records or int(hit.get("dtEventTimeStamp") or 0) > int(
                    records[key].get("dtEventTimeStamp") or 0
                ):
                    records[key] = {**hit, "pattern": to_placeholder_pattern(hit.get("pattern"))}
            found = {row["signature"] for row in hits}
            missing = [signature for signature in batch if signature not in found]
            # 跨历史集群的重复签名可能占满总条数，只补查被截断的签名。
            if len(hits) < limit:
                break
            if len(missing) == len(batch):
                if budget:
                    budget.mark_incomplete("pattern", "no_progress")
                break
            batch = missing
    return list(records.values())


def fill_origin_logs(handler, rows, config, extract, *, budget=None):
    # 同组内按签名折叠，避免每个 Pattern 都发一次原文请求。
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row["group"])].append(row)
    for group, group_rows in groups.items():
        filters = handler._query.get("addition", []) + [
            {"field": key, "operator": "is", "value": [value]} for key, value in zip(handler._group_by, group)
        ]
        for batch in handler._chunk_values(group_rows, budget.batch_size if budget else 500):
            samples = {}
            pending = [row["signature"] for row in batch]
            attempt = 0
            while pending:
                limit = budget.take("origin_log", len(batch), attempt) if budget else len(pending)
                if not limit:
                    break
                attempt += 1
                condition = {"field": SIGNATURE_FIELD, "operator": "is one of", "value": pending}
                params = {**handler._query, "addition": [*filters, condition]}
                query = result_query(handler._index_set_id, config, params)
                request = {**query.base_dict, "limit": limit}
                request["query_list"][0]["collapse"] = {"field": SIGNATURE_FIELD}
                result = query.query_ts_raw(request)
                if budget and is_partial_result(result):
                    budget.mark_incomplete("origin_log", "partial")
                hits = query._deal_query_result(result)["origin_log_list"]
                found = set()
                for hit in hits:
                    key = hit.get(QUIX_SIGNATURE_FIELD) or hit.get(SIGNATURE_FIELD)
                    found.add(key)
                    if key not in samples and (sample := extract(hit)):
                        samples[key] = sample
                # 各路分别折叠后，重复签名可能挤掉其他签名。仅补查本轮未返回的签名。
                missing = [key for key in pending if key not in found]
                if len(hits) < limit:
                    break
                if len(missing) == len(pending):
                    if budget:
                        budget.mark_incomplete("origin_log", "no_progress")
                    break
                pending = missing
            for row in batch:
                row["origin_log"] = samples.get(row["signature"], "")

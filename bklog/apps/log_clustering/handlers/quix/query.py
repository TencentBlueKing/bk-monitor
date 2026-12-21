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
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.api import TransferApi, UnifyQueryApi
from apps.api.constants import CACHE_TIME_FIVE_MINUTES
from apps.log_clustering.constants import (
    QUIX_SIGNATURE_FIELD,
    SIGNATURE_FIELD,
    ClusteringOperationStatusEnum,
    ClusteringOperationTypeEnum,
)
from apps.log_clustering.handlers.pattern import PatternHandler
from apps.log_clustering.handlers.quix.adapter import FILTER_OP_TO_METHOD, clustering_table_id
from apps.log_clustering.handlers.quix.config import pattern_full_lookup_enabled
from apps.log_clustering.models import LogClusteringOperation, LogClusteringRuntime
from apps.log_clustering.utils.pattern import to_placeholder_pattern
from apps.log_search.handlers.index_set import BaseIndexSetHandler
from apps.log_search.models import LogIndexSet
from apps.log_search.utils import get_search_request_scope
from apps.log_unifyquery.constants import BASE_OP_MAP
from apps.log_unifyquery.handler.base import UnifyQueryHandler
from apps.log_unifyquery.handler.pattern import UnifyQueryPatternHandler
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


def result_query(index_set_id, config, params):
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
    return ClusteredLogQuery({**params, "index_set_ids": [index_set_id]})


class ClusteredLogQuery(UnifyQueryPatternHandler):
    def init_base_dict(self):
        query = super().init_base_dict()
        query["query_list"][0]["table_id"] = BaseIndexSetHandler.get_data_label(
            self.index_set_ids[0], clustered_rt=True
        )
        return query

    def query_pattern(self):
        # 请求不带排序，页面顺序在这里按计数补齐；terms 截断时默认也保留计数最高的签名。
        return sorted(super().query_pattern(), key=lambda row: row["doc_count"], reverse=True)

    def query_pattern_with_meta(self, size: int | None = None, group_by: list | None = None):
        """返回保留分组值边界的候选桶及每批完整性、截断风险信息。"""
        from apps.log_clustering.constants import EX_MAX_SIZE, MIN_COUNT
        from apps.log_unifyquery.partial import is_partial_result

        size = int(size or self.search_params.get("size") or EX_MAX_SIZE)
        group_by = list(group_by if group_by is not None else (self.search_params.get("group_by") or []))
        query_condition = deepcopy(self.base_dict)
        dimensions = [SIGNATURE_FIELD, *group_by]
        for query in query_condition["query_list"]:
            query["limit"] = size
            query["function"] = [{"method": "count", "dimensions": dimensions}]
        query_condition["order_by"] = []
        result = self.query_ts_reference(query_condition, raise_exception=True) or {}
        series = result.get("series") or []
        partial = is_partial_result(result)
        reported_limit = result.get("limit") or result.get("agg_limit") or result.get("max_size")
        server_limit = getattr(settings, "GROUP_AGG_SERVER_MAX_SIZE", EX_MAX_SIZE)
        try:
            server_limit = int(server_limit)
        except (TypeError, ValueError):
            server_limit = EX_MAX_SIZE
        effective_limit = min(size, server_limit)
        if reported_limit:
            try:
                effective_limit = min(effective_limit, int(reported_limit))
            except (TypeError, ValueError):
                pass
        explicit_truncated = bool(
            result.get("is_truncated")
            or result.get("truncated")
            or (result.get("status") or {}).get("code") in {"QUERY_TS_TRUNCATED", "QUERY_AGG_TRUNCATED"}
        )
        truncated = explicit_truncated or len(series) >= effective_limit
        rows = []
        for item in series:
            values = item.get("values") or []
            if not values or len(values[0]) <= 1:
                continue
            group_keys = list(item.get("group_keys") or [])
            group_values = list(item.get("group_values") or [])
            value_map = dict(zip(group_keys, group_values)) if group_keys else {}
            if not value_map and group_values:
                value_map = dict(zip(dimensions, group_values))
            signature = value_map.get(SIGNATURE_FIELD, value_map.get("__log_signature", values[0][0]))
            groups = [value_map.get(field, "") for field in group_by]
            rows.append(
                {
                    "key": str(signature),
                    "doc_count": values[0][1],
                    "group_values": [str(value) for value in groups],
                    "group": "|".join(str(value) for value in groups),
                }
            )
        # 同批内保证键聚合不丢边界；占位零不使用。
        merged = {}
        for row in rows:
            merge_key = (row["key"], tuple(row["group_values"]))
            if merge_key not in merged:
                merged[merge_key] = row
            else:
                merged[merge_key]["doc_count"] += row["doc_count"]
        return {
            "rows": list(merged.values()),
            "is_partial": partial,
            "truncated": truncated,
            "raw_series_count": len(series),
            "effective_limit": effective_limit,
            "limit_known": True,
        }

    @staticmethod
    def query_ts_reference(search_dict, raise_exception=True):
        # 签名聚合只读桶计数。-_value 会被转成按签名字段的文档排序，
        # 开启前已有的原表索引没有该字段 mapping 时会报错。
        return UnifyQueryPatternHandler.query_ts_reference(
            {**search_dict, "order_by": []}, raise_exception=raise_exception
        )


class QuixPatternHandler(PatternHandler):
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
        # 同组内按签名折叠，避免每个 Pattern 都发一次原文请求。
        groups = defaultdict(list)
        for row in rows:
            groups[tuple(row["group"])].append(row)
        config = self.runtime.active_config
        for group, group_rows in groups.items():
            for batch in self._chunk_values(group_rows, 500):
                addition = [
                    {"field": key, "operator": "is", "value": [value]} for key, value in zip(self._group_by, group)
                ]
                addition.append(
                    {"field": SIGNATURE_FIELD, "operator": "is one of", "value": [r["signature"] for r in batch]}
                )
                params = {**self._query, "addition": self._query.get("addition", []) + addition}
                query = result_query(self._index_set_id, config, params)
                request = {**query.base_dict, "limit": len(batch)}
                request["query_list"][0]["collapse"] = {"field": SIGNATURE_FIELD}
                hits = query._deal_query_result(query.query_ts_raw(request))["origin_log_list"]
                samples = {}
                for hit in hits:
                    message = hit
                    for key in config["input_mapping"]["log"].split("."):
                        message = message.get(key, "") if isinstance(message, dict) else ""
                    samples[hit.get(SIGNATURE_FIELD)] = message
                for row in batch:
                    row["origin_log"] = samples.get(row["signature"], "")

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

    def _run_multi_execute(self, multi_execute_func):
        results = multi_execute_func.run(return_exception=True)
        for result in results.values():
            if isinstance(result, Exception):
                raise result
        return results

    def _pattern_storage_policy(self) -> tuple[int, int]:
        tenant = self.runtime.bk_tenant_id
        table_id = clustering_table_id(self.runtime, "pattern")
        key = f"log_clustering:pattern_storage:{tenant}:{table_id}"
        try:
            cached = cache.get(key)
            if cached is not None:
                return cached
        except Exception:
            logger.warning("读取聚类模板存储缓存失败，回源查询 index_set_id=%s", self._index_set_id, exc_info=True)

        # 存储接口还包含集群认证信息，只缓存计算查询窗口所需的天数。
        storage = TransferApi.get_result_table_storage(
            {"result_table_list": table_id, "storage_type": "elasticsearch"},
            timeout=3,
            bk_tenant_id=tenant,
        )[table_id]["storage_config"]
        days = int(storage["retention"])
        warm_days = storage["warm_phase_days"]
        if days <= 0 or not isinstance(warm_days, int) or warm_days < 0:
            raise ValueError("聚类模板保留期或转暖天数无效")

        policy = (days, warm_days)
        try:
            cache.set(key, policy, timeout=CACHE_TIME_FIVE_MINUTES)
        except Exception:
            logger.warning("写入聚类模板存储缓存失败 index_set_id=%s", self._index_set_id, exc_info=True)
        return policy

    def _pattern_lookup_start(self):
        if pattern_full_lookup_enabled(self._index_set_id):
            try:
                days, warm_days = self._pattern_storage_policy()
                if warm_days == 0:
                    return arrow.get(timezone.now()).shift(days=-days)
            except Exception:
                logger.warning(
                    "读取聚类模板保留期失败，沿用页面窗口 index_set_id=%s", self._index_set_id, exc_info=True
                )

        page_start, _ = generate_time_range(
            "customized",
            self._query["start_time"],
            self._query["end_time"],
            get_local_param("time_zone", settings.TIME_ZONE),
        )
        return page_start.shift(days=-1)

    def _signature_patterns(self, signatures):
        if not signatures:
            return []
        label = f"{BaseIndexSetHandler.get_data_label(self._index_set_id)}_pattern"
        lookup_start = self._pattern_lookup_start()
        cutoff = self._reaccess_cutoff()
        if cutoff is not None and lookup_start < arrow.get(cutoff):
            lookup_start = arrow.get(cutoff)
        start = str(int(lookup_start.timestamp() * 1000))
        records = {}
        for batch in self._chunk_values(signatures, 500):
            while batch:
                # 模板覆盖写会移动文档时间。每批刷新上界，覆盖查询期间更新的模板。
                end = str(int((timezone.now() + PATTERN_LOOKUP_GRACE).timestamp() * 1000))
                fields = [
                    {"field_name": "index_set_id", "op": "eq", "value": [str(self._index_set_id)]},
                    {"field_name": "signature", "op": "eq", "value": batch},
                ]
                result = UnifyQueryApi.query_ts_raw(
                    {
                        "bk_biz_id": self._query["bk_biz_id"],
                        "start_time": start,
                        "end_time": end,
                        "limit": len(batch),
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
                    bk_tenant_id=self.runtime.bk_tenant_id,
                )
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
                if len(hits) < len(batch) or len(missing) == len(batch):
                    break
                batch = missing
        return list(records.values())

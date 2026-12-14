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

from collections import defaultdict
from copy import deepcopy

import arrow
from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.api import UnifyQueryApi
from apps.log_clustering.constants import (
    QUIX_SIGNATURE_FIELD,
    SIGNATURE_FIELD,
    ClusteringOperationStatusEnum,
    ClusteringOperationTypeEnum,
)
from apps.log_clustering.handlers.pattern import PatternHandler
from apps.log_clustering.filter_rules import (
    NEGATIVE_OPS,
    UNARY_OPS,
    WILDCARD_OPS,
    match_missing,
    validate_filter_rule,
)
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

    def _wildcard_regex(self, pattern):
        escaped = False
        pieces = ["^"]
        for char in pattern:
            if not escaped and char == "\\":
                escaped = True
                continue
            if not escaped and char in "*?":
                pieces.append(".*" if char == "*" else ".")
            else:
                pieces.append(char.translate(self._LUCENE_LITERAL))
            escaped = False
        return "".join([*pieces, "$"])

    def _transform_additions(self, index_info):
        fields, conditions = [], []
        for rule in self.search_params["addition"]:
            if not isinstance(rule, dict):
                raise ValidationError("不支持的预览过滤条件")
            field = rule.get("field")
            value = rule.get("value")
            condition = rule.get("condition") or "and"
            config = {"fields_name": field, "op": rule.get("operator"), "value": value, "logic_operator": condition}
            if "match_missing" in rule:
                config["match_missing"] = rule["match_missing"]
            try:
                operator, values = validate_filter_rule(config)
            except ValueError as error:
                raise ValidationError(str(error)) from error
            if fields:
                conditions.append(condition.lower())
            if operator in {"exists", "not_exists"}:
                op = "existed" if operator == "exists" else "nexisted"
                values = [""]
            elif operator in UNARY_OPS:
                op = "eq"
                values = ["true" if operator == "is_true" else "false"]
            elif operator in BASE_OP_MAP:
                op = BASE_OP_MAP[operator]
            elif operator in WILDCARD_OPS:
                op = "nreq" if operator == "not_wildcard" else "req"
                values = [self._wildcard_regex(value) for value in values]
            elif operator in {"starts_with", "not_starts_with", "ends_with", "not_ends_with"}:
                # ES regexp matches an entire indexed term. Preserve literal prefix and suffix semantics.
                op = "nreq" if operator.startswith("not_") else "req"
                values = [value.translate(self._LUCENE_LITERAL) for value in values]
                values = ["^" + value if operator.endswith("starts_with") else value + "$" for value in values]
            else:
                raise ValidationError("不支持的预览过滤条件")
            if operator in NEGATIVE_OPS and not match_missing(config, operator, nested="." in field):
                fields.append({"field_name": field, "op": "existed", "value": [""]})
                conditions.append("and")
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

    def _signature_patterns(self, signatures):
        if not signatures:
            return []
        label = f"{BaseIndexSetHandler.get_data_label(self._index_set_id)}_pattern"
        # 从页面开始时间多看一天；历史日志命中的签名也能读到页面结束后刷新的模板。
        page_start, _ = generate_time_range(
            "customized",
            self._query["start_time"],
            self._query["end_time"],
            get_local_param("time_zone", settings.TIME_ZONE),
        )
        lookup_start = page_start.shift(days=-1)
        cutoff = self._reaccess_cutoff()
        if cutoff is not None and lookup_start < arrow.get(cutoff):
            lookup_start = arrow.get(cutoff)
        start = str(int(lookup_start.timestamp() * 1000))
        end = str(int(timezone.now().timestamp() * 1000))
        records = []
        for batch in self._chunk_values(signatures, 500):
            while batch:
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
                        "metric_merge": "a",
                        "query_list": [
                            {
                                "table_id": label,
                                "data_source": settings.UNIFY_QUERY_DATA_SOURCE,
                                "field_name": "signature",
                                "reference_name": "a",
                                "conditions": {"field_list": fields, "condition_list": ["and"]},
                                "keep_columns": ["signature", "pattern"],
                            }
                        ],
                    },
                    bk_tenant_id=self.runtime.bk_tenant_id,
                )
                hits = result["list"]
                for hit in hits:
                    hit["pattern"] = to_placeholder_pattern(hit.get("pattern"))
                records.extend(hits)
                found = {row["signature"] for row in hits}
                missing = [signature for signature in batch if signature not in found]
                # 跨历史集群的重复签名可能占满总条数，只补查被截断的签名。
                if len(hits) < len(batch) or len(missing) == len(batch):
                    break
                batch = missing
        return records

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

import copy
from itertools import chain

import arrow
from django.db import transaction
from django.db.transaction import atomic
from django.utils.functional import cached_property
from rest_framework.exceptions import PermissionDenied

from apps.api import MonitorApi
from apps.exceptions import ApiResultError
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.plugins.constants import BKDATA_CLUSTERING_TOGGLE
from apps.log_clustering.constants import (
    AGGS_FIELD_PREFIX,
    DEFAULT_LABEL,
    DOUBLE_PERCENTAGE,
    HOUR_MINUTES,
    IS_NEW_PATTERN_PREFIX,
    MIN_COUNT,
    NEW_CLASS_FIELD_PREFIX,
    NEW_CLASS_QUERY_FIELDS,
    NEW_CLASS_QUERY_TIME_RANGE,
    NEW_CLASS_ALERT_SEARCH_PAGE_SIZE,
    NEW_CLASS_SENSITIVITY_FIELD,
    NO_DATA_ALERT_DEDUPE_KEY,
    PERCENTAGE_RATE,
    OwnerConfigEnum,
    PatternEnum,
    RemarkConfigEnum,
    SIGNATURE_FIELD,
    StrategiesType,
)
from apps.log_clustering.exceptions import ClusteringOwnersNotExistException
from apps.log_clustering.models import (
    AiopsSignatureAndPattern,
    ClusteringConfig,
    ClusteringRemark,
    LogClusteringOperation,
    LogClusteringRuntime,
    SignatureStrategySettings,
)
from apps.log_clustering.utils.monitor import MonitorUtils
from apps.log_clustering.utils.pattern import (
    is_remark_group_inherit_allowed,
    parse_pattern_placeholders,
    to_placeholder_pattern,
)
from apps.log_unifyquery.handler.pattern import UnifyQueryPatternHandler
from apps.models import model_to_dict
from apps.utils.bkdata import BkData
from apps.utils.db import array_hash
from apps.utils.function import map_if
from apps.utils.local import (
    get_external_app_code,
    get_local_param,
    get_request_tenant_id,
    get_request_username,
)
from apps.utils.log import logger
from apps.utils.thread import MultiExecuteFunc
from apps.utils.time_handler import generate_time_range, generate_time_range_shift


NEW_CLASS_SIGNATURE_CHUNK_SIZE = 900
NEW_CLASS_SIGNATURE_QUERY_MAX_WORKERS = 3


class PatternHandler:
    def __init__(self, index_set_id, query):
        self._index_set_id = index_set_id
        self._pattern_level = query.get("pattern_level", PatternEnum.LEVEL_05.value)
        self._show_new_pattern = query.get("show_new_pattern", False)
        self._year_on_year_hour = query.get("year_on_year_hour", 0)
        self._group_by = query.get("group_by", [])
        self._include_origin_log = query.get("include_origin_log", False)
        self._clustering_config = ClusteringConfig.get_by_index_set_id(index_set_id=index_set_id)
        self._query = query

        self._remark_config = query.get("remark_config", RemarkConfigEnum.ALL.value)
        self._owner_config = query.get("owner_config", OwnerConfigEnum.ALL.value)
        self._owners = query.get("owners", [])

    @cached_property
    def remark_created_after(self):
        """Quix 第二次及以后成功开启时截断历史。普通写接口和 Quix 查询使用相同的范围。"""
        if (
            not getattr(self, "runtime", None)
            and not LogClusteringRuntime.objects.filter(
                index_set_id=self._index_set_id, bk_tenant_id=get_request_tenant_id()
            ).exists()
        ):
            return None
        return LogClusteringOperation.reaccess_cutoff(self._index_set_id)

    def pattern_search(self):
        """
        aggs_result
        {
            "aggs": {
                "log_signature_01": {
                    "doc_count_error_upper_bound": 0,
                    "sum_other_doc_count": 0,
                    "buckets": [
                        {
                            "key": "8d96a0935c848f8e9c876369d301d76e",
                            "doc_count": 10
                        },
                        {
                            "key": "43ba9231388c90ca3802e47f713a7a85",
                            "doc_count": 9
                        }
                    ]
                }
            }
        }
        """
        # 在分发并发查询前固定时间边界，聚合、同比、模板和备注共用同一次开启记录。
        remark_created_after = self.remark_created_after
        if self._show_new_pattern:
            result = self._new_class_multi_query()
        else:
            result = self._multi_query()
        pattern_aggs = result.get("pattern_aggs", [])
        year_on_year_result = result.get("year_on_year_result", {})
        new_class = result.get("new_class", set())
        new_class_visible_keys = self._build_new_class_visible_keys(new_class)
        pattern_map = self._signature_patterns(list({p["key"] for p in pattern_aggs}))
        signature_map_pattern = array_hash(pattern_map, "signature", "pattern")
        signature_map_origin_pattern = array_hash(pattern_map, "signature", "origin_pattern")
        signature_map_origin_log = array_hash(pattern_map, "signature", "origin_log")
        sum_count = sum([pattern.get("doc_count", MIN_COUNT) for pattern in pattern_aggs if pattern["key"]])

        # 业务下所有备注，signature 和 origin_pattern 可能不相同，按两者分别建索引后逐行挑候选。
        # 空记录也要保留：它可能是用户删光备注后的精确记录，丢掉会让该行重新继承祖先内容
        clustering_remarks = ClusteringRemark.visible_remarks(
            self._clustering_config.bk_biz_id, remark_created_after
        ).values(
            "id",
            "signature",
            "origin_pattern",
            "remark",
            "owners",
            "groups",
            "strategy_id",
            "strategy_enabled",
        )

        signature_map_remarks = {}
        origin_pattern_map_remarks = {}

        for remark in clustering_remarks:
            signature_map_remarks.setdefault(remark["signature"], []).append(remark)
            if remark["origin_pattern"]:
                origin_pattern_map_remarks.setdefault(remark["origin_pattern"], []).append(remark)

        group_fields = self._clustering_config.group_fields or []
        allow_remark_group_inherit = self._allow_remark_group_inherit

        result = []
        for pattern in pattern_aggs:
            count = pattern["doc_count"]
            signature = pattern["key"]
            if not signature:
                continue
            signature_pattern = signature_map_pattern.get(signature, "")
            signature_origin_pattern = signature_map_origin_pattern.get(signature) or signature_pattern
            signature_origin_log = signature_map_origin_log.get(signature) or ""
            group_key = self._bucket_key(pattern)
            year_on_year_compare = year_on_year_result.get(group_key, MIN_COUNT)

            group = self._group_values(pattern)

            group_dict = dict(zip(self._group_by, group))

            # 备注分组维度是当前分组组合子集时即可继承展示，空维度备注是其中的特例；黑名单业务只认精确分组。
            content = ClusteringRemark.resolve_inherited_content(
                chain(
                    signature_map_remarks.get(signature, []),
                    origin_pattern_map_remarks.get(signature_origin_pattern, []),
                ),
                signature=signature,
                origin_pattern=signature_origin_pattern,
                group_dict=group_dict,
                group_fields=group_fields,
                allow_inherit=allow_remark_group_inherit,
            )

            remark = content.remark_source["remark"] if content.remark_source else []
            owners = content.owner_source["owners"] if content.owner_source else []
            # 策略与告警组绑定在具体分组组合上，继承来的行不带出它们，否则会出现停不掉的假开关
            strategy_id = content.exact["strategy_id"] if content.exact else 0
            strategy_enabled = content.exact["strategy_enabled"] if content.exact else False

            result.append(
                {
                    "pattern": signature_pattern,
                    "placeholders": parse_pattern_placeholders(signature_pattern),
                    "origin_pattern": signature_origin_pattern,
                    "origin_log": signature_origin_log,
                    "remark": remark,
                    "owners": owners,
                    "count": count,
                    "signature": signature,
                    "percentage": self.percentage(count, sum_count),
                    "is_new_class": self._is_new_class(
                        signature=signature,
                        group_dict=group_dict,
                        new_class=new_class,
                        new_class_visible_keys=new_class_visible_keys,
                    ),
                    "year_on_year_count": year_on_year_compare,
                    "year_on_year_percentage": self._year_on_year_calculate_percentage(count, year_on_year_compare),
                    "group": group,
                    "groups": group_dict,
                    "strategy_id": strategy_id,
                    "strategy_enabled": strategy_enabled,
                }
            )
        if self._show_new_pattern:
            result = map_if(result, if_func=lambda x: x["is_new_class"])
        result = self._get_remark_and_owner(result)
        return result

    def _signature_patterns(self, signatures):
        # 同步的pattern保存信息
        if self._clustering_config.signature_pattern_rt:
            pattern_map = self._get_pattern_data(patterns=signatures)
        elif self._clustering_config.model_output_rt:
            # 在线训练逻辑适配
            fields = ["signature", "pattern", "origin_pattern"]
            if self._include_origin_log:
                fields.append("origin_log")
            pattern_map = AiopsSignatureAndPattern.objects.filter(
                model_id=self._clustering_config.model_output_rt
            ).values(*fields)
        else:
            fields = ["signature", "pattern", "origin_pattern"]
            if self._include_origin_log:
                fields.append("origin_log")
            pattern_map = AiopsSignatureAndPattern.objects.filter(model_id=self._clustering_config.model_id).values(
                *fields
            )
        return pattern_map

    def _build_new_class_visible_keys(self, new_class: set[tuple]) -> set[tuple]:
        group_fields = self._clustering_config.group_fields or []
        visible_group_fields = [field for field in group_fields if field in self._group_by]
        if len(visible_group_fields) == len(group_fields):
            return set()

        visible_group_field_indexes = [group_fields.index(field) + 1 for field in visible_group_fields]
        visible_keys = set()
        for new_class_item in new_class:
            if not new_class_item or len(new_class_item) == 1:
                continue
            visible_keys.add(
                tuple(
                    [new_class_item[0]]
                    + [
                        str(new_class_item[index]) if index < len(new_class_item) else ""
                        for index in visible_group_field_indexes
                    ]
                )
            )
        return visible_keys

    def _is_new_class(
        self, signature: str, group_dict: dict, new_class: set[tuple], new_class_visible_keys: set[tuple]
    ) -> bool:
        group_fields = self._clustering_config.group_fields or []
        exact_key = tuple([signature] + [str(group_dict.get(field, "")) for field in group_fields])
        if exact_key in new_class or (signature,) in new_class:
            return True

        visible_group_fields = [field for field in group_fields if field in self._group_by]
        if len(visible_group_fields) == len(group_fields):
            return False

        visible_key = tuple([signature] + [str(group_dict.get(field, "")) for field in visible_group_fields])
        return visible_key in new_class_visible_keys

    @cached_property
    def _allow_remark_group_inherit(self) -> bool:
        feature_toggle = FeatureToggleObject.toggle(BKDATA_CLUSTERING_TOGGLE)
        feature_config = feature_toggle.feature_config if feature_toggle else {}
        return is_remark_group_inherit_allowed(feature_config, self._clustering_config.bk_biz_id)

    def _get_remark_and_owner(self, result):
        if self._remark_config == RemarkConfigEnum.REMARKED.value:
            result = [pattern for pattern in result if pattern["remark"]]
        elif self._remark_config == RemarkConfigEnum.NO_REMARK.value:
            result = [pattern for pattern in result if not pattern["remark"]]

        result_list = []
        if self._owner_config == OwnerConfigEnum.NO_OWNER.value:
            for pattern in result:
                if not pattern["owners"]:
                    result_list.append(pattern)
                elif set(self._owners) & set(pattern["owners"]):
                    result_list.append(pattern)
            result = result_list
        elif self._owner_config == OwnerConfigEnum.OWNER.value:
            if not self._owners:
                return result
            result = [pattern for pattern in result if pattern["owners"] and set(self._owners) & set(pattern["owners"])]
        return result

    def _new_class_multi_query(self):
        new_class_query_result = self._get_new_class()
        new_class_signature_list = [
            new_class_tuple[0]
            for new_class_tuple in new_class_query_result
            if new_class_tuple and len(new_class_tuple) > 0
        ]
        new_class_signature_list = list(set(new_class_signature_list))

        if not new_class_signature_list:
            return {"pattern_aggs": [], "year_on_year_result": {}, "new_class": set()}

        chunked_queries = [
            self._build_new_class_query(signature_chunk)
            for signature_chunk in self._chunk_values(new_class_signature_list, NEW_CLASS_SIGNATURE_CHUNK_SIZE)
        ]

        multi_execute_func = MultiExecuteFunc()
        multi_execute_func.append(
            "pattern_aggs",
            lambda p: self._get_new_class_pattern_aggs_result(p["queries"]),
            {"queries": copy.deepcopy(chunked_queries)},
        )
        multi_execute_func.append(
            "year_on_year_result",
            lambda p: self._get_new_class_year_on_year_result(p["queries"]),
            {"queries": copy.deepcopy(chunked_queries)},
        )

        multi_result = self._run_multi_execute(multi_execute_func)

        multi_result["new_class"] = new_class_query_result

        return multi_result

    def _build_new_class_query(self, signatures):
        new_class_signature_query_condition = {
            "field": self.pattern_aggs_field,
            "operator": "is one of",
            "value": signatures,
            "condition": "and",
        }

        copy_query = copy.deepcopy(self._query)
        copy_query.setdefault("addition", []).append(new_class_signature_query_condition)
        return copy_query

    def _get_new_class_pattern_aggs_result(self, queries):
        if len(queries) == 1:
            return self._get_pattern_aggs_result(self._index_set_id, queries[0])

        task_keys = []
        multi_execute_func = MultiExecuteFunc(max_workers=min(len(queries), NEW_CLASS_SIGNATURE_QUERY_MAX_WORKERS))

        for index, query in enumerate(queries):
            task_key = f"pattern_aggs_{index}"
            task_keys.append(task_key)
            multi_execute_func.append(
                task_key,
                lambda p: self._get_pattern_aggs_result(p["index_set_id"], p["query"]),
                {"index_set_id": self._index_set_id, "query": query},
            )

        multi_result = self._run_multi_execute(multi_execute_func)
        return self._merge_pattern_aggs_results(
            [multi_result.get(task_key, []) for task_key in task_keys], self._query.get("size", 10000)
        )

    def _get_new_class_year_on_year_result(self, queries):
        if self._year_on_year_hour == MIN_COUNT:
            return {}

        if len(queries) == 1:
            return self._get_year_on_year_aggs_result(queries[0])

        task_keys = []
        multi_execute_func = MultiExecuteFunc(max_workers=min(len(queries), NEW_CLASS_SIGNATURE_QUERY_MAX_WORKERS))

        for index, query in enumerate(queries):
            task_key = f"year_on_year_result_{index}"
            task_keys.append(task_key)
            multi_execute_func.append(
                task_key,
                lambda p: self._get_year_on_year_aggs_result(p["query"]),
                {"query": query},
            )

        multi_result = self._run_multi_execute(multi_execute_func)
        return self._merge_year_on_year_results([multi_result.get(task_key, {}) for task_key in task_keys])

    @staticmethod
    def _chunk_values(values, chunk_size):
        for index in range(0, len(values), chunk_size):
            yield values[index : index + chunk_size]

    @staticmethod
    def _group_values(bucket):
        if "group_values" in bucket:
            return bucket["group_values"]
        # 兼容只有展示字符串的旧聚合桶。
        return str(bucket["group"]).split("|") if bucket.get("group") else []

    @classmethod
    def _bucket_key(cls, bucket):
        # 使用原始维度，避免跨批合并或同比时把含分隔符的不同分组归到一起。
        return bucket["key"], tuple(cls._group_values(bucket))

    @classmethod
    def _merge_pattern_aggs_results(cls, pattern_aggs_results, size):
        merged_pattern_aggs = {}

        for pattern_aggs in pattern_aggs_results:
            for pattern in pattern_aggs or []:
                merge_key = cls._bucket_key(pattern)
                if merge_key not in merged_pattern_aggs:
                    merged_pattern_aggs[merge_key] = {**pattern, "doc_count": 0}
                merged_pattern_aggs[merge_key]["doc_count"] += pattern.get("doc_count", MIN_COUNT)

        result = list(merged_pattern_aggs.values())
        result.sort(key=lambda pattern: pattern.get("doc_count", MIN_COUNT), reverse=True)
        return result[:size]

    @staticmethod
    def _merge_year_on_year_results(year_on_year_results):
        merged_year_on_year = {}

        for year_on_year_result in year_on_year_results:
            for key, count in (year_on_year_result or {}).items():
                merged_year_on_year[key] = merged_year_on_year.get(key, MIN_COUNT) + count

        return merged_year_on_year

    def _multi_query(self):
        multi_execute_func = MultiExecuteFunc()
        multi_execute_func.append(
            "pattern_aggs",
            lambda p: self._get_pattern_aggs_result(p["index_set_id"], p["query"]),
            {"index_set_id": self._index_set_id, "query": self._query},
        )
        multi_execute_func.append("year_on_year_result", lambda: self._get_year_on_year_aggs_result())
        multi_execute_func.append("new_class", lambda: self._get_new_class())
        return self._run_multi_execute(multi_execute_func)

    def _run_multi_execute(self, multi_execute_func):
        return multi_execute_func.run()

    def _get_pattern_aggs_result(self, index_set_id, query):
        pattern_aggs_field = self.pattern_aggs_field
        query["index_set_ids"] = [index_set_id]
        query["agg_field"] = pattern_aggs_field
        return UnifyQueryPatternHandler(query).query_pattern()

    def _get_year_on_year_aggs_result(self, query=None) -> dict:
        if self._year_on_year_hour == MIN_COUNT:
            return {}
        if query:
            new_query = copy.deepcopy(query)
        else:
            new_query = copy.deepcopy(self._query)
        start_time, end_time = generate_time_range_shift(
            new_query["start_time"], new_query["end_time"], self._year_on_year_hour * HOUR_MINUTES
        )
        new_query["start_time"] = start_time.strftime("%Y-%m-%d %H:%M:%S")
        new_query["end_time"] = end_time.strftime("%Y-%m-%d %H:%M:%S")
        new_query["time_range"] = "customized"
        buckets = self._get_pattern_aggs_result(self._index_set_id, new_query)
        return {self._bucket_key(bucket): bucket["doc_count"] for bucket in buckets}

    @staticmethod
    def _year_on_year_calculate_percentage(target, compare):
        if compare == MIN_COUNT:
            return DOUBLE_PERCENTAGE
        return ((target - compare) / compare) * PERCENTAGE_RATE

    @staticmethod
    def percentage(count, sum_count) -> int:
        # avoid division by zero
        if sum_count == 0:
            return MIN_COUNT
        return (count / sum_count) * PERCENTAGE_RATE

    @cached_property
    def pattern_aggs_field(self) -> str:
        return f"{AGGS_FIELD_PREFIX}_{self._pattern_level}"

    @cached_property
    def new_class_field(self) -> str:
        return f"{NEW_CLASS_FIELD_PREFIX}_{self._pattern_level}"

    @cached_property
    def _monitor_bk_biz_id(self) -> int:
        if self._clustering_config.related_space_pre_bk_biz_id:
            return self._clustering_config.related_space_pre_bk_biz_id
        return self._clustering_config.bk_biz_id

    def _get_new_class(self):
        start_time, end_time = generate_time_range(
            NEW_CLASS_QUERY_TIME_RANGE, self._query["start_time"], self._query["end_time"], get_local_param("time_zone")
        )
        if self._clustering_config.new_cls_strategy_output:
            return self._get_new_class_from_bkdata_strategy_output(start_time, end_time)
        if self._clustering_config.new_cls_pattern_rt:
            return self._get_new_class_from_bkdata_pattern_rt(start_time, end_time)
        return self._get_new_class_from_alerts(start_time, end_time)

    def _get_new_class_from_bkdata_strategy_output(self, start_time, end_time):
        # 存量 IntelligentDetect 策略输出 RT
        try:
            select_fields = NEW_CLASS_QUERY_FIELDS + self._clustering_config.group_fields
            new_classes = (
                BkData(self._clustering_config.new_cls_strategy_output)
                .select(*select_fields)
                .where(NEW_CLASS_SENSITIVITY_FIELD, "=", self.pattern_aggs_field)
                .where(IS_NEW_PATTERN_PREFIX, "=", 1)
                .time_range(int(start_time.timestamp()), int(end_time.timestamp()))
                .query()
            )
        except Exception:  # pylint: disable=broad-except
            # 分组字段不存在导致查询失败时，退化到不按分组聚合
            select_fields = NEW_CLASS_QUERY_FIELDS
            new_classes = (
                BkData(self._clustering_config.new_cls_strategy_output)
                .select(*select_fields)
                .where(NEW_CLASS_SENSITIVITY_FIELD, "=", self.pattern_aggs_field)
                .where(IS_NEW_PATTERN_PREFIX, "=", 1)
                .time_range(int(start_time.timestamp()), int(end_time.timestamp()))
                .query()
            )
        return {tuple(str(new_class[field]) for field in select_fields) for new_class in new_classes}

    def _get_new_class_from_bkdata_pattern_rt(self, start_time, end_time):
        select_fields = NEW_CLASS_QUERY_FIELDS
        new_classes = (
            BkData(self._clustering_config.new_cls_pattern_rt)
            .select(*select_fields)
            .where(NEW_CLASS_SENSITIVITY_FIELD, "=", self.new_class_field)
            .time_range(int(start_time.timestamp()), int(end_time.timestamp()))
            .query()
        )
        return {tuple(str(new_class[field]) for field in select_fields) for new_class in new_classes}

    def _get_new_class_strategy_id(self):
        strategy_settings = SignatureStrategySettings.objects.filter(
            index_set_id=self._index_set_id,
            strategy_type=StrategiesType.NEW_CLS_strategy,
            signature="",
            is_deleted=False,
        ).first()
        if not strategy_settings or not strategy_settings.strategy_id:
            return None
        return strategy_settings.strategy_id

    def _is_no_data_alert(self, alert):
        return NO_DATA_ALERT_DEDUPE_KEY in (alert.get("dedupe_keys") or [])

    @staticmethod
    def _normalize_alert_dimension_key(key):
        if isinstance(key, str) and key.startswith("tags."):
            return key[len("tags.") :]
        return key

    def _extract_signature_from_alert_dimensions(self, dimensions):
        signature_keys = {SIGNATURE_FIELD, self.pattern_aggs_field}
        for dimension in dimensions or []:
            key = self._normalize_alert_dimension_key(dimension.get("key"))
            if key not in signature_keys:
                continue
            value = dimension.get("value")
            if value not in (None, ""):
                return str(value)
        return None

    def _extract_new_class_tuple_from_alert(self, alert, select_fields):
        dimensions = alert.get("dimensions") or []
        signature = self._extract_signature_from_alert_dimensions(dimensions)
        if not signature:
            return None

        dimension_map = {
            self._normalize_alert_dimension_key(dimension.get("key")): dimension.get("value")
            for dimension in dimensions
            if dimension.get("key") is not None
        }
        return tuple(
            str(signature if field == SIGNATURE_FIELD else dimension_map.get(field, "")) for field in select_fields
        )

    def _get_new_class_from_alerts(self, start_time, end_time):
        strategy_id = self._get_new_class_strategy_id()
        if not strategy_id:
            return set()

        select_fields = NEW_CLASS_QUERY_FIELDS + list(self._clustering_config.group_fields or [])
        new_classes = set()
        page = 1

        while True:
            request_params = {
                "bk_biz_ids": [self._monitor_bk_biz_id],
                "conditions": [{"key": "strategy_id", "value": [strategy_id]}],
                "start_time": int(start_time.timestamp()),
                "end_time": int(end_time.timestamp()),
                "page": page,
                "page_size": NEW_CLASS_ALERT_SEARCH_PAGE_SIZE,
                "show_overview": False,
                "show_aggs": False,
            }
            alert_result = MonitorApi.search_alert(request_params) or {}
            alerts = alert_result.get("alerts") or []
            for alert in alerts:
                if self._is_no_data_alert(alert):
                    continue
                new_class_tuple = self._extract_new_class_tuple_from_alert(alert, select_fields)
                if new_class_tuple:
                    new_classes.add(new_class_tuple)

            total = alert_result.get("total", 0)
            if page * NEW_CLASS_ALERT_SEARCH_PAGE_SIZE >= total or not alerts:
                break
            page += 1

        return new_classes

    def _get_pattern_data(self, patterns):
        if not patterns:
            return []

        records = self._get_pattern_data_for_bkbase_link(patterns)
        for record in records:
            record["pattern"] = to_placeholder_pattern(record["pattern"])
        return records

    def _get_pattern_data_for_bkbase_link(self, patterns):
        """
        获取 bkbase 链路的 pattern 数据
        """
        start_time, end_time = generate_time_range(
            NEW_CLASS_QUERY_TIME_RANGE, self._query["start_time"], self._query["end_time"], get_local_param("time_zone")
        )
        fields = ["signature", "pattern"]
        if self._include_origin_log:
            fields.append("log as origin_log")
        try:
            records = (
                BkData(self._clustering_config.signature_pattern_rt)
                .select(*fields)
                .where("signature", "IN", patterns)
                .time_range(
                    start_time=int(start_time.shift(days=-1).timestamp())
                )  # 只查开始时间前1天的数据，避免历史数据膨胀
                .limit(50000)  # 最多只拉取 5w 条
                .query()
            )
        except Exception as e:  # pylint:disable=broad-except
            logger.exception(
                "IndexSet(%s) get pattern data error for RT(%s): {%s}",
                self._index_set_id,
                self._clustering_config.signature_pattern_rt,
                e,
            )
            records = []
        return records

    def _materialize_remark(self, params: dict):
        """写入前物化继承内容，避免新建的精确记录在展示端把继承来的备注挤掉。"""
        return ClusteringRemark.materialize_inherited_remark(
            bk_biz_id=self._clustering_config.bk_biz_id,
            signature=params["signature"],
            origin_pattern=params.get("origin_pattern") or "",
            groups=params["groups"],
            group_fields=self._clustering_config.group_fields or [],
            allow_inherit=self._allow_remark_group_inherit,
            remark_created_after=self.remark_created_after,
        )

    def set_clustering_owner(self, params: dict):
        """
        日志聚类-数据指纹 页面展示信息修改
        """
        owners = list(set(params.get("owners", [])))
        with ClusteringRemark.lock_strategy(self._clustering_config.bk_biz_id, params["groups"]) as strategy_lock:
            with ClusteringRemark.lock_group(self._clustering_config.bk_biz_id, params["groups"]):
                strategy_lock.ensure_owned()
                remark_obj = ClusteringRemark.get_exact_remark(
                    bk_biz_id=self._clustering_config.bk_biz_id,
                    signature=params["signature"],
                    origin_pattern=params.get("origin_pattern") or "",
                    groups=params["groups"],
                    remark_created_after=self.remark_created_after,
                )
                if remark_obj and remark_obj.strategy_id and remark_obj.strategy_enabled:
                    if not owners:
                        raise ClusteringOwnersNotExistException()
                    remark_id = remark_obj.id
                    notice_group_id = remark_obj.notice_group_id
                else:
                    if not remark_obj:
                        remark_obj = self._materialize_remark(params)
                    if not remark_obj:
                        remark_obj = ClusteringRemark(
                            bk_biz_id=self._clustering_config.bk_biz_id,
                            signature=params["signature"],
                            origin_pattern=params["origin_pattern"],
                            groups=params["groups"],
                            group_hash=ClusteringRemark.convert_groups_to_groups_hash(params["groups"]),
                            owners=owners,
                        )
                    else:
                        remark_obj.owners = owners
                    remark_obj.save()
                    return model_to_dict(remark_obj)

            # 已启用策略：先在策略锁内同步告警通知组，成功后再用短事务重读记录并仅更新 owners，
            # 既避免通知组同步失败时本地负责人已变更造成不一致，也保留同步期间并发追加的备注。
            monitor_bk_biz_id = self._monitor_bk_biz_id
            if not notice_group_id:
                raise ApiResultError("同步日志聚类告警通知组失败：当前策略缺少关联通知组。")
            user_groups = MonitorApi.search_user_groups({"bk_biz_ids": [monitor_bk_biz_id], "ids": [notice_group_id]})
            if not user_groups:
                raise ApiResultError(f"同步日志聚类告警通知组失败：未找到通知组({notice_group_id})。")
            strategy_lock.ensure_owned()
            MonitorUtils.sync_notice_group_owners(
                bk_biz_id=monitor_bk_biz_id,
                notice_group_id=notice_group_id,
                owners=owners,
                user_group=user_groups[0],
                monitor_api=MonitorApi,
            )

            with ClusteringRemark.lock_group(self._clustering_config.bk_biz_id, params["groups"]):
                strategy_lock.ensure_owned()
                current = ClusteringRemark.objects.select_for_update().filter(pk=remark_id).first()
                if not current:
                    raise ApiResultError("同步日志聚类告警通知组失败：未找到对应聚类备注记录。")
                current.owners = owners
                current.save(update_fields=["owners"])
                return model_to_dict(current)

    @atomic
    def update_group_fields(self, group_fields: list):
        """
        更新分组字段
        """
        self._clustering_config.group_fields = group_fields
        self._clustering_config.save(update_fields=["group_fields", "updated_by", "updated_at"])
        if self._clustering_config.new_cls_strategy_enable:
            from apps.log_clustering.handlers.clustering_monitor import ClusteringMonitorHandler

            monitor_handler = ClusteringMonitorHandler(self._clustering_config.index_set_id)
            if not monitor_handler.is_legacy_new_class_strategy():
                monitor_handler.resave_new_cls_clustering_strategy()
        return model_to_dict(self._clustering_config)

    def set_clustering_remark(self, params: dict, method: str = "create"):
        """编辑和删除只允许命中本人原文，未命中时保留前端依赖的 remark 列表。"""
        bk_biz_id = self._clustering_config.bk_biz_id
        if "bk_biz_id" in params and params["bk_biz_id"] != bk_biz_id:
            raise PermissionDenied("已授权业务与聚类备注归属业务不一致。")
        with ClusteringRemark.lock_group(bk_biz_id, params["groups"]):
            return self._write_remark(params, method)

    def _write_remark(self, params, method):
        username = get_request_username()
        now = int(arrow.now().timestamp() * 1000)
        if method == "create":
            remark_obj = self._materialize_remark(params)
            affected = {"username": username, "create_time": now, "remark": params["remark"]}
            if not remark_obj:
                remark_obj = ClusteringRemark.objects.create(
                    bk_biz_id=self._clustering_config.bk_biz_id,
                    signature=params["signature"],
                    origin_pattern=params.get("origin_pattern") or "",
                    groups=params["groups"],
                    group_hash=ClusteringRemark.convert_groups_to_groups_hash(params["groups"]),
                    remark=[affected],
                )
            else:
                remark_obj.remark = [*(remark_obj.remark or []), affected]
                remark_obj.save()
        elif method in ("update", "delete"):
            target = {
                "username": username,
                "create_time": params["create_time"],
                "remark": params["old_remark"] if method == "update" else params["remark"],
            }
            # 按展示规则只读定位，包括精确空记录对继承的阻断。未命中时前端仍能展示原列表。
            origin_pattern = params.get("origin_pattern") or ""
            bk_biz_id = self._clustering_config.bk_biz_id
            exact = ClusteringRemark.get_exact_remark(
                bk_biz_id, params["signature"], origin_pattern, params["groups"], self.remark_created_after
            )
            remark_obj = exact
            if not exact and self._allow_remark_group_inherit:
                candidates = ClusteringRemark.filter_matched_remarks(
                    bk_biz_id, params["signature"], origin_pattern, self.remark_created_after
                )
                remark_obj = ClusteringRemark.resolve_inherited_content(
                    candidates,
                    signature=params["signature"],
                    origin_pattern=origin_pattern,
                    group_dict=params["groups"],
                    group_fields=self._clustering_config.group_fields or [],
                ).remark_source
            affected = remark_obj.find_remark(target) if remark_obj else None
            if not affected or (method == "update" and params["new_remark"] == target["remark"]):
                return {"changed": False, "remark": (remark_obj.remark or []) if remark_obj else []}
            if not exact:
                # 物化与复核放进保存点：若父分组并发改动导致复核失败，回滚新建副本以保留继承关系。
                sid = transaction.savepoint()
                remark_obj = self._materialize_remark(params)
                affected = remark_obj.find_remark(target) if remark_obj else None
                if not affected:
                    remarks = list(remark_obj.remark or []) if remark_obj else []
                    transaction.savepoint_rollback(sid)
                    return {"changed": False, "remark": remarks}
                transaction.savepoint_commit(sid)
            if method == "update":
                affected.update(remark=params["new_remark"], create_time=now)
            else:
                remark_obj.remark.remove(affected)
            remark_obj.save()
        else:
            return
        return {**model_to_dict(remark_obj), "changed": True, "affected_remark": affected}

    @classmethod
    def _generate_strategy_result(cls, strategy_result):
        default_labels_set = set(DEFAULT_LABEL)
        result = []
        for strategy_obj in strategy_result:
            labels = map_if(strategy_obj["labels"], if_func=lambda x: x not in default_labels_set)
            result.append({"strategy_id": strategy_obj["id"], "labels": labels})
        return result

    def get_signature_owners(self) -> list:
        # 获取 AiopsSignatureAndPattern 表中的 signature 和 origin_pattern 字段的值
        owners = ClusteringRemark.objects.filter(
            bk_biz_id=self._clustering_config.bk_biz_id,
            source_app_code=get_external_app_code(),
        ).values_list("owners", flat=True)
        result = set()
        for owner in owners:
            result.update(owner)
        return list(result)

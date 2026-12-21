"""
索引组聚类 Pattern 查询：跨集群合并计数、截断治理、同比核实、反查与原文样例。
"""

import copy
import time
from datetime import timedelta
from collections import defaultdict
from functools import cached_property

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.api import MonitorApi, UnifyQueryApi
from apps.exceptions import ValidationError
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.plugins.constants import BKDATA_CLUSTERING_TOGGLE
from apps.log_clustering.constants import (
    AGGS_FIELD_PREFIX,
    DEFAULT_ACTION_NOTICE,
    DEFAULT_ALERT_NOTICE,
    DEFAULT_NOTICE_WAY,
    DOUBLE_PERCENTAGE,
    EX_MAX_SIZE,
    HOUR_MINUTES,
    MIN_COUNT,
    NEW_CLASS_ALERT_SEARCH_PAGE_SIZE,
    NEW_CLASS_QUERY_FIELDS,
    NEW_CLASS_QUERY_TIME_RANGE,
    NO_DATA_ALERT_DEDUPE_KEY,
    PERCENTAGE_RATE,
    QUIX_SIGNATURE_FIELD,
    SIGNATURE_FIELD,
    OwnerConfigEnum,
    PatternEnum,
    RemarkConfigEnum,
    StrategiesType,
)
from apps.log_clustering.exceptions import (
    ClusteringIndexSetNotExistException,
)
from apps.log_clustering.handlers.group import GroupClusteringContext
from apps.log_clustering.handlers.group_monitor import GroupClusteringConfigHandler
from apps.log_clustering.handlers.quix.query import ClusteredLogQuery
from apps.log_clustering.models import (
    ClusteringGroupConfig,
    ClusteringGroupPatternStrategy,
    ClusteringGroupStrategyOperation,
    ClusteringRemark,
    SignatureStrategySettings,
)
from apps.log_clustering.utils.monitor import MonitorUtils
from apps.log_clustering.utils.pattern import is_remark_group_inherit_allowed, parse_pattern_placeholders, to_placeholder_pattern
from apps.log_search.models import LogIndexSet
from apps.utils.local import get_external_app_code, get_local_param, get_request_username
from apps.utils.log import logger
from apps.utils.time_handler import generate_time_range, generate_time_range_shift
from bkm_space.utils import space_uid_to_bk_biz_id

GROUP_AGG_CANDIDATE_LIMIT_DEFAULT = 10000
PATTERN_LOOKUP_MAX_ROUNDS = 5
ORIGIN_LOG_MAX_ROUNDS = 3


def _row_key(row):
    return str(row["key"]), tuple(str(value) for value in row.get("group_values") or [])


def _bucket_map(rows):
    result = {}
    for row in rows or []:
        key = _row_key(row)
        result[key] = result.get(key, 0) + int(row.get("doc_count") or 0)
    return result


class _RefillBudget:
    def __init__(self):
        self.max_calls = int(getattr(settings, "GROUP_PATTERN_REFILL_MAX_CALLS", 12))
        self.timeout = float(getattr(settings, "GROUP_PATTERN_REFILL_TIMEOUT", 5))
        self.calls = 0
        self.deadline = time.monotonic() + self.timeout

    def consume(self):
        if self.calls >= self.max_calls or time.monotonic() > self.deadline:
            raise TimeoutError("group pattern refill budget exhausted")
        self.calls += 1


class GroupPatternHandler:
    def __init__(self, index_set_id: int, query: dict):
        self._index_set_id = int(index_set_id)
        self.group = LogIndexSet.objects.filter(index_set_id=self._index_set_id, is_group=True).first()
        if not self.group:
            raise ClusteringIndexSetNotExistException(
                ClusteringIndexSetNotExistException.MESSAGE.format(index_set_id=self._index_set_id)
            )
        self.context = GroupClusteringContext(self.group)
        self._config = ClusteringGroupConfig.objects.filter(index_set_id=self._index_set_id).first()
        self._group_fields = list(self._config.group_fields or []) if self._config else []
        self._bk_biz_id = (
            (self._config.bk_biz_id if self._config else None)
            or space_uid_to_bk_biz_id(self.group.space_uid)
            or 0
        )
        self._query = copy.deepcopy(query)
        self._pattern_level = self._query.get("pattern_level", PatternEnum.LEVEL_05.value)
        self._show_new_pattern = bool(self._query.get("show_new_pattern", False))
        self._year_on_year_hour = int(self._query.get("year_on_year_hour") or 0)
        self._group_by = list(self._query.get("group_by") or [])
        self._include_origin_log = bool(self._query.get("include_origin_log", False))
        self._size = max(1, int(self._query.get("size") or 1))
        self._remark_config = self._query.get("remark_config", RemarkConfigEnum.ALL.value)
        self._owner_config = self._query.get("owner_config", OwnerConfigEnum.ALL.value)
        self._owners = self._query.get("owners") or []

    @cached_property
    def _allow_remark_group_inherit(self):
        feature_toggle = FeatureToggleObject.toggle(BKDATA_CLUSTERING_TOGGLE)
        feature_config = feature_toggle.feature_config if feature_toggle else {}
        return is_remark_group_inherit_allowed(feature_config, self._bk_biz_id)

    @cached_property
    def _effective_levels(self):
        levels = set()
        for runtime in self.context.effective_runtimes.values():
            threshold = str((runtime.active_config or {}).get("distance_threshold", ""))
            if threshold:
                levels.add(threshold.replace(".", ""))
        return levels

    @cached_property
    def _candidate_limit(self):
        configured = int(getattr(settings, "GROUP_AGG_CANDIDATE_LIMIT", GROUP_AGG_CANDIDATE_LIMIT_DEFAULT))
        server_max = int(getattr(settings, "GROUP_AGG_SERVER_MAX_SIZE", EX_MAX_SIZE))
        return max(1, min(max(self._size, configured), server_max))

    def _prepare_query(self) -> dict | None:
        if self.context.M < 1:
            return None
        if self._pattern_level not in self._effective_levels:
            return None
        prepared = copy.deepcopy(self._query)
        additions = []
        expected_dist = f"{AGGS_FIELD_PREFIX}_{self._pattern_level}"
        for item in prepared.get("addition") or []:
            condition = copy.deepcopy(item)
            field = str(condition.get("field") or "")
            if field.startswith(f"{AGGS_FIELD_PREFIX}_"):
                if field != expected_dist:
                    raise ValidationError(_("签名过滤条件与生效的聚类档位不一致"))
                condition["field"] = SIGNATURE_FIELD
            elif field in (SIGNATURE_FIELD, QUIX_SIGNATURE_FIELD):
                condition["field"] = SIGNATURE_FIELD
            additions.append(condition)
        prepared["addition"] = additions
        prepared["group_by"] = list(dict.fromkeys(self._group_by))
        prepared.pop("agg_field", None)
        return prepared

    def _shift_query(self, query: dict, hours: int) -> dict:
        shifted = copy.deepcopy(query)
        start_time, end_time = generate_time_range_shift(
            shifted["start_time"], shifted["end_time"], hours * HOUR_MINUTES
        )
        shifted["start_time"] = start_time.strftime("%Y-%m-%d %H:%M:%S")
        shifted["end_time"] = end_time.strftime("%Y-%m-%d %H:%M:%S")
        shifted["time_range"] = "customized"
        return shifted

    def _execute_buckets(self, query: dict, agg_size: int):
        params = copy.deepcopy(query)
        params["index_set_ids"] = [self._index_set_id]
        params["agg_field"] = SIGNATURE_FIELD
        params["size"] = int(agg_size)
        params.setdefault("bk_biz_id", self._query.get("bk_biz_id") or self._bk_biz_id)
        params.setdefault("keyword", "*")
        params.setdefault("addition", [])
        params.setdefault("group_by", self._group_by)
        params.setdefault("time_range", "customized")
        params.setdefault("start_time", self._query.get("start_time"))
        params.setdefault("end_time", self._query.get("end_time"))
        query_handler = ClusteredLogQuery(params)
        return query_handler.query_pattern_with_meta(size=agg_size, group_by=params["group_by"])

    def _get_new_class(self) -> set[tuple]:
        binding = SignatureStrategySettings.objects.filter(
            index_set_id=self._index_set_id,
            strategy_type=StrategiesType.NEW_CLS_strategy,
            signature="",
            is_deleted=False,
        ).first()
        if not binding or not binding.strategy_id:
            return set()
        start_time, end_time = generate_time_range(
            NEW_CLASS_QUERY_TIME_RANGE,
            self._query.get("start_time"),
            self._query.get("end_time"),
            get_local_param("time_zone", settings.TIME_ZONE),
        )
        select_fields = NEW_CLASS_QUERY_FIELDS + self._group_fields
        new_classes = set()
        page = 1
        while page <= 50:
            request_params = {
                "bk_biz_ids": [self._bk_biz_id],
                "conditions": [{"key": "strategy_id", "value": [str(binding.strategy_id)]}],
                "start_time": int(start_time.timestamp()),
                "end_time": int(end_time.timestamp()),
                "page": page,
                "page_size": NEW_CLASS_ALERT_SEARCH_PAGE_SIZE,
                "show_overview": False,
                "show_aggs": False,
            }
            alert_result = MonitorApi.search_alert(request_params) or {}
            alerts = alert_result.get("alerts") or []
            if not alerts:
                break
            for alert in alerts:
                if NO_DATA_ALERT_DEDUPE_KEY in (alert.get("dedupe_keys") or []):
                    continue
                dimensions = alert.get("dimensions") or []
                dimension_map = {}
                for dimension in dimensions:
                    key = dimension.get("key")
                    if isinstance(key, str) and key.startswith("tags."):
                        key = key[len("tags.") :]
                    if key is not None:
                        dimension_map[key] = dimension.get("value")
                signature = dimension_map.get(SIGNATURE_FIELD) or dimension_map.get(self.pattern_aggs_field)
                if signature in (None, ""):
                    continue
                new_classes.add(
                    tuple(
                        str(signature if field == SIGNATURE_FIELD else dimension_map.get(field, ""))
                        for field in select_fields
                    )
                )
            if len(alerts) < NEW_CLASS_ALERT_SEARCH_PAGE_SIZE:
                break
            page += 1
        return new_classes

    def _build_new_class_visible_keys(self, new_class: set[tuple]) -> set[tuple]:
        visible_group_fields = [field for field in self._group_fields if field in self._group_by]
        if len(visible_group_fields) == len(self._group_fields):
            return set()
        indexes = [self._group_fields.index(field) + 1 for field in visible_group_fields]
        visible_keys = set()
        for item in new_class:
            if not item or len(item) == 1:
                continue
            visible_keys.add(tuple([item[0]] + [str(item[index]) if index < len(item) else "" for index in indexes]))
        return visible_keys

    def _is_new_class(self, signature, group_dict, new_class, visible_keys):
        exact_key = tuple([signature] + [str(group_dict.get(field, "")) for field in self._group_fields])
        if exact_key in new_class or (signature,) in new_class:
            return True
        visible_fields = [field for field in self._group_fields if field in self._group_by]
        if len(visible_fields) == len(self._group_fields):
            return False
        visible_key = tuple([signature] + [str(group_dict.get(field, "")) for field in visible_fields])
        return visible_key in visible_keys

    def _lookup_patterns(self, signatures: list[str]) -> dict[str, dict]:
        if not signatures:
            return {}
        label = f"bklog_index_set_{self._index_set_id}_pattern"
        active_child_ids = self.context.active_child_ids
        if not active_child_ids:
            return {}
        page_start, __ = generate_time_range(
            "customized",
            self._query["start_time"],
            self._query["end_time"],
            get_local_param("time_zone", settings.TIME_ZONE),
        )
        start = str(int((page_start.shift(days=-1)).timestamp() * 1000))
        records = {}
        for signature_batch in self._chunk_values(list(dict.fromkeys(signatures)), 500):
            batch = signature_batch
            rounds = 0
            while batch and rounds < PATTERN_LOOKUP_MAX_ROUNDS:
                rounds += 1
                end = str(int((timezone.now() + timedelta(hours=1)).timestamp() * 1000))
                fields = [
                    {"field_name": "index_set_id", "op": "eq", "value": [str(cid) for cid in active_child_ids]},
                    {"field_name": "signature", "op": "eq", "value": batch},
                ]
                result = UnifyQueryApi.query_ts_raw(
                    {
                        "bk_biz_id": self._query.get("bk_biz_id") or self._bk_biz_id,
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
                                "keep_columns": ["signature", "pattern", "dtEventTimeStamp", "__result_table"],
                                "collapse": {"field": "signature"},
                            }
                        ],
                    },
                    bk_tenant_id=self.context.bk_tenant_id,
                ) or {}
                hits = result.get("list") or []
                before = len(records)
                for hit in hits:
                    signature = hit.get("signature")
                    if signature not in batch:
                        continue
                    if signature not in records or int(hit.get("dtEventTimeStamp") or 0) > int(
                        records[signature].get("dtEventTimeStamp") or 0
                    ):
                        records[signature] = {
                            **hit,
                            "pattern": to_placeholder_pattern(hit.get("pattern") or ""),
                        }
                missing = [signature for signature in batch if signature not in records]
                if not missing:
                    break
                if len(records) == before and len(hits) < len(batch):
                    break
                batch = missing
        return records

    def _chunk_values(self, values, size):
        for index in range(0, len(values), size):
            yield values[index : index + size]

    def _remarks_context(self):
        remarks = list(
            ClusteringRemark.objects.filter(
                bk_biz_id=self._bk_biz_id, source_app_code=get_external_app_code()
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
        )
        signature_map = defaultdict(list)
        origin_map = defaultdict(list)
        for remark in remarks:
            signature_map[remark["signature"]].append(remark)
            if remark["origin_pattern"]:
                origin_map[remark["origin_pattern"]].append(remark)
        return signature_map, origin_map

    def _strategy_bindings(self, remark_ids: list[int]):
        if not remark_ids:
            return {}
        return {
            binding.remark_id: binding
            for binding in ClusteringGroupPatternStrategy.objects.filter(
                index_set_id=self._index_set_id, remark_id__in=remark_ids
            )
        }

    def _round_shift(self, query, hours):
        # 复用时间平移，确保同比窗口条件与当期一致
        return self._shift_query(query, hours)

    def _query_window(self, prepared_query, agg_size, shift_hours=0):
        query = self._round_shift(prepared_query, shift_hours) if shift_hours else prepared_query
        return self._execute_buckets(query, agg_size)

    def _refill_keys(self, prepared_query, display_keys: list[tuple], group_by: list[str], shift_hours: int, budget: _RefillBudget):
        """按分组值归批，批内签名集合过滤；返回每个精确键的核实计数，失败/预算耗尽为 None。"""
        results = {key: None for key in display_keys}
        grouped = defaultdict(list)
        for key in display_keys:
            grouped[key[1]].append(key)
        base_query = self._round_shift(prepared_query, shift_hours) if shift_hours else prepared_query
        server_max = int(getattr(settings, "GROUP_AGG_SERVER_MAX_SIZE", EX_MAX_SIZE))
        max_batch = max(1, min(500, server_max))

        def query_batch(group_values: tuple, keys: list[tuple]):
            group_dict = dict(zip(group_by, group_values))
            query = copy.deepcopy(base_query)
            addition = list(query.get("addition") or [])
            for field, value in group_dict.items():
                addition.append({"field": field, "operator": "is", "value": value})
            addition.append(
                {"field": SIGNATURE_FIELD, "operator": "is one of", "value": [key[0] for key in keys]}
            )
            query["addition"] = addition
            budget.consume()
            return self._execute_buckets(query, len(keys))

        def process_batch(group_values: tuple, keys: list[tuple]):
            if not keys:
                return
            if len(keys) > max_batch:
                for chunk in self._chunk_values(keys, max_batch):
                    process_batch(group_values, chunk)
                return
            meta = query_batch(group_values, keys)
            if meta["is_partial"]:
                return
            if meta["truncated"]:
                if len(keys) > 1:
                    middle = len(keys) // 2
                    process_batch(group_values, keys[:middle])
                    process_batch(group_values, keys[middle:])
                    return
                # 单个精确键使用不带分组维度的 COUNT 再多确认一次
                query = copy.deepcopy(base_query)
                addition = list(query.get("addition") or [])
                for field, value in zip(group_by, group_values):
                    addition.append({"field": field, "operator": "is", "value": value})
                addition.append({"field": SIGNATURE_FIELD, "operator": "is one of", "value": [keys[0][0]]})
                query["addition"] = addition
                query["group_by"] = []
                budget.consume()
                try:
                    fallback_meta = self._execute_buckets(query, 1)
                except Exception:
                    return
                if fallback_meta["is_partial"] or fallback_meta["truncated"]:
                    return
                matched = _bucket_map(fallback_meta["rows"])
                count = matched.get((keys[0][0], ()), 0)
                results[keys[0]] = count
                return
            returned = _bucket_map(meta["rows"])
            for key in keys:
                results[key] = returned.get((key[0], group_values), 0)

        for group_values, keys in grouped.items():
            for chunk in self._chunk_values(keys, max_batch):
                try:
                    process_batch(group_values, chunk)
                except TimeoutError:
                    break
                except Exception:
                    logger.exception("group pattern refill failed, group_id=%s", self._index_set_id)
        return results

    def _fill_origin_logs(self, rows: list[dict], prepared_query: dict):
        if not rows:
            return
        context = self.context
        child_paths = context.child_log_paths
        distinct_paths = {path for path in child_paths.values() if path}
        common_path = next(iter(distinct_paths)) if len(distinct_paths) == 1 else ""
        virtual_to_child = context.virtual_table_to_child
        grouped = defaultdict(list)
        for row in rows:
            grouped[tuple(str(value) for value in row["group"])].append(row)
        for group_values, group_rows in grouped.items():
            for batch in self._chunk_values(group_rows, 500):
                pending = list(batch)
                found_samples = {}
                rounds = 0
                while pending and rounds < ORIGIN_LOG_MAX_ROUNDS:
                    rounds += 1
                    query = copy.deepcopy(prepared_query)
                    query["addition"] = list(query.get("addition") or [])
                    for field, value in zip(self._group_by, group_values):
                        query["addition"].append({"field": field, "operator": "is", "value": value})
                    query["addition"].append(
                        {
                            "field": SIGNATURE_FIELD,
                            "operator": "is one of",
                            "value": [row["signature"] for row in pending],
                        }
                    )
                    params = copy.deepcopy(query)
                    params["index_set_ids"] = [self._index_set_id]
                    params["agg_field"] = ""
                    params["size"] = len(pending)
                    params.setdefault("bk_biz_id", self._query.get("bk_biz_id") or self._bk_biz_id)
                    params.setdefault("keyword", "*")
                    params.setdefault("time_range", "customized")
                    params.setdefault("start_time", self._query.get("start_time"))
                    params.setdefault("end_time", self._query.get("end_time"))
                    raw_query = ClusteredLogQuery(params)
                    request = copy.deepcopy(raw_query.base_dict)
                    request["limit"] = min(len(pending), EX_MAX_SIZE)
                    request["order_by"] = ["-dtEventTimeStamp"]
                    if request.get("query_list"):
                        request["query_list"][0]["collapse"] = {"field": SIGNATURE_FIELD}
                        request["query_list"][0].pop("field_name", None)
                    result = raw_query.query_ts_raw(request, raise_exception=True) or {}
                    raw_logs = result.get("list") or []
                    raw_tables = [log.get("__result_table") for log in raw_logs]
                    dealt = raw_query._deal_query_result({**copy.deepcopy(result), "list": raw_logs})
                    hits = dealt.get("origin_log_list") or []
                    progressed = False
                    for index, hit in enumerate(hits):
                        signature = hit.get(SIGNATURE_FIELD) or hit.get(QUIX_SIGNATURE_FIELD)
                        if not signature or signature in found_samples:
                            continue
                        table_id = raw_tables[index] if index < len(raw_tables) else hit.get("__result_table")
                        found_samples[signature] = (hit, table_id)
                        progressed = True
                    missing_rows = [row for row in pending if row["signature"] not in found_samples]
                    if not missing_rows or not progressed:
                        pending = missing_rows if progressed else []
                        break
                    pending = missing_rows
                for row in batch:
                    signature = row["signature"]
                    sample_info = found_samples.get(signature)
                    if not sample_info:
                        row["origin_log"] = ""
                        row["origin_log_resolved"] = False
                        continue
                    hit, table_id = sample_info
                    path = ""
                    if table_id and table_id in virtual_to_child:
                        child_id = virtual_to_child[table_id]
                        path = child_paths.get(child_id, "")
                    elif table_id and f"{table_id}.__default__" in virtual_to_child:
                        child_id = virtual_to_child[f"{table_id}.__default__"]
                        path = child_paths.get(child_id, "")
                    elif not table_id:
                        path = common_path
                    if not path:
                        row["origin_log"] = ""
                        row["origin_log_resolved"] = False
                        continue
                    value = hit
                    resolved = True
                    for key in path.split("."):
                        if isinstance(value, dict) and key in value:
                            value = value[key]
                        else:
                            resolved = False
                            break
                    if not resolved:
                        row["origin_log"] = ""
                        row["origin_log_resolved"] = False
                        continue
                    if isinstance(value, (dict, list)):
                        resolved = False
                        row["origin_log"] = ""
                        row["origin_log_resolved"] = False
                        continue
                    row["origin_log"] = "" if value is None else str(value)
                    row["origin_log_resolved"] = True

    def _rank_map(self, counts: dict, size: int):
        items = sorted(
            counts.items(),
            key=lambda item: (-int(item[1]), item[0][0], item[0][1]),
        )
        return [key for key, __ in items[:size]]

    def _format_rows(
        self,
        ranked_keys: list[tuple],
        counts: dict,
        sum_count: int,
        pattern_map: dict,
        signature_map_remarks,
        origin_map_remarks,
        new_class: set,
        new_class_visible_keys: set,
        binding_map: dict,
        yoy_requested: bool,
        yoy_counts: dict | None,
        yoy_unknown_keys: set,
    ):
        result = []
        for key in ranked_keys:
            signature, group_values = key
            count = counts.get(key, 0)
            pattern_record = pattern_map.get(signature) or {}
            signature_pattern = pattern_record.get("pattern") or ""
            signature_origin_pattern = pattern_record.get("origin_pattern") or signature_pattern
            group_dict = dict(zip(self._group_by, group_values))
            content = ClusteringRemark.resolve_inherited_content(
                chain_remarks(
                    signature_map_remarks.get(signature, []),
                    origin_map_remarks.get(signature_origin_pattern, []),
                ),
                signature=signature,
                origin_pattern=signature_origin_pattern,
                group_dict=group_dict,
                group_fields=self._group_fields,
                allow_inherit=self._allow_remark_group_inherit,
            )
            remark = content.remark_source["remark"] if content.remark_source else []
            owners = content.owner_source["owners"] if content.owner_source else []
            exact_id = content.exact["id"] if content.exact else None
            binding = binding_map.get(exact_id) if exact_id else None
            strategy_id = int(binding.strategy_id) if binding and binding.strategy_id else 0
            strategy_enabled = bool(binding.strategy_enabled) if binding else False
            if yoy_requested:
                if yoy_counts is None or key in yoy_unknown_keys:
                    yoy_count = None
                    yoy_percentage = None
                else:
                    yoy_count = int(yoy_counts.get(key, MIN_COUNT))
                    if yoy_count == MIN_COUNT:
                        yoy_percentage = DOUBLE_PERCENTAGE
                    else:
                        yoy_percentage = ((count - yoy_count) / yoy_count) * PERCENTAGE_RATE
            else:
                yoy_count = MIN_COUNT
                yoy_percentage = self._year_on_year_calculate_percentage(count, MIN_COUNT)
            result.append(
                {
                    "pattern": signature_pattern,
                    "placeholders": parse_pattern_placeholders(signature_pattern),
                    "origin_pattern": signature_origin_pattern,
                    "origin_log": "",
                    "origin_log_resolved": False,
                    "remark": remark,
                    "owners": owners,
                    "count": count,
                    "signature": signature,
                    "percentage": (count / sum_count) * PERCENTAGE_RATE if sum_count else MIN_COUNT,
                    "is_new_class": self._is_new_class(
                        signature, group_dict, new_class, new_class_visible_keys
                    ),
                    "year_on_year_count": yoy_count,
                    "year_on_year_percentage": yoy_percentage,
                    "group": list(group_values),
                    "strategy_id": strategy_id,
                    "strategy_enabled": strategy_enabled,
                    "is_group": True,
                }
            )
        return result

    @staticmethod
    def _year_on_year_calculate_percentage(target, compare):
        if compare == MIN_COUNT:
            return DOUBLE_PERCENTAGE
        return ((target - compare) / compare) * PERCENTAGE_RATE

    def _filter_remark_owner(self, rows):
        if self._remark_config == RemarkConfigEnum.REMARKED.value:
            rows = [row for row in rows if row["remark"]]
        elif self._remark_config == RemarkConfigEnum.NO_REMARK.value:
            rows = [row for row in rows if not row["remark"]]
        if self._owner_config == OwnerConfigEnum.NO_OWNER.value:
            rows = [
                row
                for row in rows
                if not row["owners"] or (set(self._owners) & set(row["owners"]))
            ]
        elif self._owner_config == OwnerConfigEnum.OWNER.value:
            if self._owners:
                rows = [row for row in rows if row["owners"] and set(self._owners) & set(row["owners"])]
        return rows

    def pattern_search_with_meta(self):
        empty_meta = {
            "partial": False,
            "truncated": False,
            "compare_unavailable": False,
        }
        prepared = self._prepare_query()
        if prepared is None:
            return [], empty_meta
        new_class = self._get_new_class()
        new_class_visible = self._build_new_class_visible_keys(new_class)
        allowed_signatures = {str(item[0]) for item in new_class if item}
        current_meta = self._query_window(prepared, self._candidate_limit)
        current_rows = current_meta["rows"]
        if self._show_new_pattern:
            current_rows = [row for row in current_rows if str(row["key"]) in allowed_signatures]
        candidate_counts = _bucket_map(current_rows)
        yoy_requested = self._year_on_year_hour > 0
        partial = bool(current_meta["is_partial"])
        truncated = bool(current_meta["truncated"])
        compare_unavailable = False
        yoy_counts = None
        yoy_available = False
        compare_meta = None
        compare_truncated = False
        if yoy_requested:
            if partial:
                compare_unavailable = True
            else:
                compare_meta = self._query_window(
                    prepared, self._candidate_limit, shift_hours=self._year_on_year_hour
                )
                if compare_meta["is_partial"]:
                    compare_unavailable = True
                else:
                    yoy_counts = _bucket_map(compare_meta["rows"])
                    yoy_available = True
                    compare_truncated = bool(compare_meta["truncated"])

        counts = dict(candidate_counts)
        budget = _RefillBudget()
        current_unknown_keys = set()
        compare_unknown_keys = set()
        current_refilled = set()
        compare_refilled = set()
        if truncated and not partial:
            for __round in range(3):
                ranked_keys = self._rank_map(counts, self._size)
                new_keys = [key for key in ranked_keys if key not in current_refilled and key not in current_unknown_keys]
                if not new_keys:
                    break
                refill_results = self._refill_keys(
                    prepared, new_keys, prepared.get("group_by") or [], 0, budget
                )
                changed = False
                for key, value in refill_results.items():
                    current_refilled.add(key)
                    if value is None:
                        current_unknown_keys.add(key)
                        continue
                    if counts.get(key, 0) != value:
                        changed = True
                    counts[key] = value
                if not changed:
                    # 仍需确认是否出现新进入展示范围的键
                    new_ranked = self._rank_map(counts, self._size)
                    if all(key in current_refilled or key in current_unknown_keys for key in new_ranked):
                        break
            # 对最终排序中后来进入展示范围的新键再补核
            for __round in range(2):
                ranked_keys = self._rank_map(counts, self._size)
                pending_keys = [
                    key for key in ranked_keys if key not in current_refilled and key not in current_unknown_keys
                ]
                if not pending_keys:
                    break
                refill_results = self._refill_keys(
                    prepared, pending_keys, prepared.get("group_by") or [], 0, budget
                )
                for key, value in refill_results.items():
                    current_refilled.add(key)
                    if value is None:
                        current_unknown_keys.add(key)
                    else:
                        counts[key] = value
        if partial:
            truncated = bool(current_meta["truncated"])

        if yoy_requested and yoy_counts is not None and not partial:
            final_keys = self._rank_map(counts, self._size)
            if compare_truncated:
                refill_results = self._refill_keys(
                    prepared, final_keys, prepared.get("group_by") or [], self._year_on_year_hour, budget
                )
                for key, value in refill_results.items():
                    compare_refilled.add(key)
                    if value is None:
                        compare_unknown_keys.add(key)
                    else:
                        yoy_counts[key] = value
            if partial or compare_unknown_keys:
                compare_unavailable = True
        elif yoy_requested and partial:
            compare_unavailable = True

        # 补核后的最终展示键；如果排序因补核变化，再保证新键已补核
        final_keys = self._rank_map(counts, self._size)
        if truncated and not partial:
            pending_keys = [
                key for key in final_keys if key not in current_refilled and key not in current_unknown_keys
            ]
            if pending_keys:
                refill_results = self._refill_keys(
                    prepared, pending_keys, prepared.get("group_by") or [], 0, budget
                )
                for key, value in refill_results.items():
                    current_refilled.add(key)
                    if value is None:
                        current_unknown_keys.add(key)
                    else:
                        counts[key] = value
                final_keys = self._rank_map(counts, self._size)
                if yoy_requested and not partial and yoy_counts is not None:
                    missing_compare = [
                        key
                        for key in final_keys
                        if key not in compare_refilled and key not in compare_unknown_keys
                    ]
                    if compare_truncated and missing_compare:
                        refill_results = self._refill_keys(
                            prepared,
                            missing_compare,
                            prepared.get("group_by") or [],
                            self._year_on_year_hour,
                            budget,
                        )
                        for key, value in refill_results.items():
                            compare_refilled.add(key)
                            if value is None:
                                compare_unknown_keys.add(key)
                            else:
                                yoy_counts[key] = value
                if compare_unknown_keys:
                    compare_unavailable = True

        if yoy_requested and (partial or not yoy_available or compare_meta is None or compare_meta["is_partial"]):
            compare_unavailable = True
            yoy_counts = None
        if yoy_requested and (current_unknown_keys & set(final_keys)):
            compare_unavailable = True
        if yoy_requested and (compare_unknown_keys & set(final_keys)):
            compare_unavailable = True
        yoy_unknown_keys = set()
        if yoy_requested and truncated:
            yoy_unknown_keys |= current_unknown_keys
        if yoy_requested:
            yoy_unknown_keys |= compare_unknown_keys

        sum_count = sum(int(counts.get(key, 0)) for key in counts)
        signature_map_remarks, origin_map_remarks = self._remarks_context()
        pattern_map = self._lookup_patterns([key[0] for key in final_keys])
        remark_ids = []
        for remark_lists in (signature_map_remarks, origin_map_remarks):
            for candidates in remark_lists.values():
                for candidate in candidates:
                    remark_ids.append(candidate["id"])
        binding_map = self._strategy_bindings(list(set(remark_ids)))
        rows = self._format_rows(
            final_keys,
            counts,
            sum_count,
            pattern_map,
            signature_map_remarks,
            origin_map_remarks,
            new_class,
            new_class_visible,
            binding_map,
            yoy_requested,
            yoy_counts,
            yoy_unknown_keys,
        )
        if self._show_new_pattern:
            rows = [row for row in rows if row["is_new_class"]]
        rows = self._filter_remark_owner(rows)
        if self._include_origin_log:
            self._fill_origin_logs(rows, prepared)
        meta = {
            "partial": partial,
            "truncated": truncated,
            "compare_unavailable": bool(yoy_requested and compare_unavailable),
        }
        return rows, meta

    def pattern_search(self):
        rows, __ = self.pattern_search_with_meta()
        return rows

    # 组配置与备注写入
    def update_group_fields(self, group_fields: list[str]):
        return GroupClusteringConfigHandler(self._index_set_id).update_group_fields(group_fields)

    def _materialize_remark(self, params):
        return ClusteringRemark.materialize_inherited_remark(
            bk_biz_id=self._bk_biz_id,
            signature=params["signature"],
            origin_pattern=params.get("origin_pattern") or "",
            groups=params.get("groups") or {},
            group_fields=self._group_fields,
            allow_inherit=self._allow_remark_group_inherit,
        )

    def _get_exact_remark(self, params):
        exact = ClusteringRemark.get_exact_remark(
            self._bk_biz_id,
            params["signature"],
            params.get("origin_pattern") or "",
            params.get("groups") or {},
        )
        if exact:
            return exact
        return self._materialize_remark(params)

    def set_clustering_owner(self, params):
        exact = self._get_exact_remark(params)
        owners = list(dict.fromkeys(params.get("owners") or []))
        if not exact:
            remark = ClusteringRemark(
                bk_biz_id=self._bk_biz_id,
                signature=params["signature"],
                origin_pattern=params.get("origin_pattern") or "",
                groups=params.get("groups") or {},
                group_hash=ClusteringRemark.convert_groups_to_groups_hash(params.get("groups") or {}),
                owners=owners,
            )
            with transaction.atomic():
                remark.save()
            return _remark_to_dict(remark)
        with transaction.atomic():
            locked = ClusteringRemark.objects.select_for_update().get(pk=exact.pk)
            if not owners:
                _ensure_remark_owner_can_clear(locked)
            locked.owners = owners
            locked.save(update_fields=["owners", "updated_at", "updated_by"])
            result = _remark_to_dict(locked)
            if owners:
                enabled_bindings = list(
                    ClusteringGroupPatternStrategy.objects.filter(remark_id=locked.pk, strategy_enabled=True)
                )
                from apps.log_clustering.tasks.group import sync_remark_owner_notice

                if result and (locked.strategy_id and locked.strategy_enabled):
                    transaction.on_commit(lambda remark_id=locked.pk: sync_remark_owner_notice.delay("single", remark_id))
                for binding in enabled_bindings:
                    transaction.on_commit(
                        lambda binding_id=binding.pk: sync_remark_owner_notice.delay("group", binding_id)
                    )
        return result

    def set_clustering_remark(self, params, method="create"):
        exact = self._get_exact_remark(params)
        now = int(timezone.now().timestamp() * 1000)
        with transaction.atomic():
            if method == "create":
                remark_obj = ClusteringRemark.objects.select_for_update().filter(pk=exact.pk).first() if exact else None
                remark_info = {"username": get_request_username(), "create_time": now, "remark": params["remark"]}
                if not remark_obj:
                    remark_obj = ClusteringRemark.objects.create(
                        bk_biz_id=self._bk_biz_id,
                        signature=params["signature"],
                        origin_pattern=params.get("origin_pattern") or "",
                        groups=params.get("groups") or {},
                        group_hash=ClusteringRemark.convert_groups_to_groups_hash(params.get("groups") or {}),
                        remark=[remark_info],
                    )
                else:
                    remark_obj.remark = [*(remark_obj.remark or []), remark_info]
                    remark_obj.save(update_fields=["remark", "updated_at", "updated_by"])
            elif method == "update":
                remark_obj = ClusteringRemark.objects.select_for_update().filter(pk=exact.pk).first() if exact else None
                if not remark_obj:
                    return
                for remark in remark_obj.remark or []:
                    if (
                        remark["create_time"] == params["create_time"]
                        and remark["username"] == get_request_username()
                        and remark["remark"] == params["old_remark"]
                    ):
                        remark["remark"] = params["new_remark"]
                        remark["create_time"] = now
                        break
                remark_obj.save(update_fields=["remark", "updated_at", "updated_by"])
            elif method == "delete":
                remark_obj = ClusteringRemark.objects.select_for_update().filter(pk=exact.pk).first() if exact else None
                if not remark_obj:
                    return
                for remark in remark_obj.remark or []:
                    if (
                        remark["create_time"] == params["create_time"]
                        and remark["username"] == get_request_username()
                        and remark["remark"] == params["remark"]
                    ):
                        remark_obj.remark.remove(remark)
                        break
                remark_obj.save(update_fields=["remark", "updated_at", "updated_by"])
            else:
                return
        return _remark_to_dict(remark_obj)

    def get_signature_owners(self):
        owners = ClusteringRemark.objects.filter(
            bk_biz_id=self._bk_biz_id, source_app_code=get_external_app_code()
        ).values_list("owners", flat=True)
        result = set()
        for owner in owners:
            result.update(owner or [])
        return list(result)


def chain_remarks(*iterables):
    from itertools import chain

    return chain(*iterables)


def _remark_to_dict(remark: ClusteringRemark) -> dict:
    from apps.models import model_to_dict

    return model_to_dict(remark)


def _ensure_remark_owner_can_clear(remark: ClusteringRemark):
    if remark.strategy_id and remark.strategy_enabled:
        raise ValidationError(_("存在启用中的告警策略，请先停用后再清空负责人"))
    enabled_bindings = list(
        ClusteringGroupPatternStrategy.objects.filter(remark_id=remark.pk, strategy_enabled=True)
    )
    if enabled_bindings:
        raise ValidationError(_("存在启用中的组级告警策略，请先停用后再清空负责人"))
    pending = ClusteringGroupStrategyOperation.objects.filter(
        remark_id=remark.pk,
        status__in=[
            ClusteringGroupStrategyOperation.Status.PENDING,
            ClusteringGroupStrategyOperation.Status.REMOTE_APPLIED,
        ],
    )
    if pending.exists():
        raise ValidationError(_("告警策略操作结果待核对，请稍后重试"))


def sync_group_binding_owner_notice(binding_id: int):
    """刷新单个启用组绑定的通知组接收人；重试前重读最新负责人与绑定状态。"""
    binding = ClusteringGroupPatternStrategy.objects.filter(pk=binding_id).first()
    if not binding or not binding.strategy_enabled or not binding.strategy_id:
        return
    remark = ClusteringRemark.objects.filter(pk=binding.remark_id).first()
    if not remark or not remark.owners:
        return
    group = LogIndexSet.objects.filter(index_set_id=binding.index_set_id, is_group=True).first()
    if not group:
        return
    config = ClusteringGroupConfig.objects.filter(index_set_id=binding.index_set_id).first()
    bk_biz_id = (
        (config.related_space_pre_bk_biz_id or config.bk_biz_id) if config else space_uid_to_bk_biz_id(group.space_uid)
    )
    owners = list(remark.owners or [])
    groups = MonitorApi.search_user_groups({"bk_biz_ids": [bk_biz_id], "ids": [binding.notice_group_id]}) or []
    if not groups:
        created = MonitorUtils.save_notice_group(
            bk_biz_id=bk_biz_id,
            name=f"{group.index_set_name}#{remark.id}_日志聚类告警组",
            message="",
            notice_receiver=[{"type": "user", "id": owner} for owner in owners],
            notice_way=DEFAULT_NOTICE_WAY,
        )
        binding.notice_group_id = int(created["id"])
        binding.save(update_fields=["notice_group_id", "updated_at", "updated_by"])
        return
    notice_group = groups[0]
    if settings.USE_NEW_MONITOR_APIGATEWAY:
        MonitorApi.save_notice_group(
            params={
                "id": binding.notice_group_id,
                "name": notice_group.get("name") or f"{group.index_set_name}#{remark.id}_日志聚类告警组",
                "bk_biz_id": bk_biz_id,
                "duty_arranges": [{"users": [{"type": "user", "id": owner} for owner in owners]}],
                "alert_notice": DEFAULT_ALERT_NOTICE,
                "action_notice": DEFAULT_ACTION_NOTICE,
            }
        )
    else:
        MonitorApi.save_notice_group(
            params={
                "id": binding.notice_group_id,
                "bk_biz_id": bk_biz_id,
                "notice_receiver": [{"type": "user", "id": owner} for owner in owners],
            }
        )


def sync_single_remark_owner_notice(remark_id: int):
    """单集策略通知组接收人同步；任务执行前重读最新负责人与启用状态避免旧任务覆盖。"""
    remark = ClusteringRemark.objects.filter(pk=remark_id).first()
    if not remark or not remark.owners or not remark.strategy_id or not remark.strategy_enabled:
        return
    # 单集监控业务沿用共享备注所属业务，接收人按最新 owners 更新
    bk_biz_id = remark.bk_biz_id
    if not remark.notice_group_id:
        return
    groups = MonitorApi.search_user_groups({"bk_biz_ids": [bk_biz_id], "ids": [remark.notice_group_id]}) or []
    if not groups:
        return
    owners = list(dict.fromkeys(remark.owners or []))
    if settings.USE_NEW_MONITOR_APIGATEWAY:
        MonitorApi.save_notice_group(
            params={
                "id": remark.notice_group_id,
                "name": groups[0].get("name") or f"{remark.signature}日志聚类告警组",
                "bk_biz_id": bk_biz_id,
                "duty_arranges": [{"users": [{"type": "user", "id": owner} for owner in owners]}],
                "alert_notice": DEFAULT_ALERT_NOTICE,
                "action_notice": DEFAULT_ACTION_NOTICE,
            }
        )
    else:
        MonitorApi.save_notice_group(
            params={
                "id": remark.notice_group_id,
                "bk_biz_id": bk_biz_id,
                "notice_receiver": [{"type": "user", "id": owner} for owner in owners],
            }
        )


def set_shared_remark_owner_for_single(handler, params):
    """单集负责人写入：共享备注锁、启用校验和组绑定通知同步。"""
    remark_obj = handler._materialize_remark(params)
    owners = list(dict.fromkeys(params.get("owners") or []))
    if not remark_obj:
        remark_obj = ClusteringRemark(
            bk_biz_id=handler._clustering_config.bk_biz_id,
            signature=params["signature"],
            origin_pattern=params["origin_pattern"],
            groups=params["groups"],
            group_hash=ClusteringRemark.convert_groups_to_groups_hash(params["groups"]),
            owners=owners,
        )
        with transaction.atomic():
            remark_obj.save()
        return _remark_to_dict(remark_obj)
    with transaction.atomic():
        locked = ClusteringRemark.objects.select_for_update().get(pk=remark_obj.pk)
        if not owners:
            _ensure_remark_owner_can_clear(locked)
        locked.owners = owners
        locked.save(update_fields=["owners", "updated_at", "updated_by"])
        result = _remark_to_dict(locked)
        single_enabled = bool(owners and locked.strategy_id and locked.strategy_enabled)
        enabled_bindings = []
        if owners:
            enabled_bindings = list(
                ClusteringGroupPatternStrategy.objects.filter(remark_id=locked.pk, strategy_enabled=True)
            )
            for binding in enabled_bindings:
                from apps.log_clustering.tasks.group import sync_remark_owner_notice

                transaction.on_commit(
                    lambda binding_id=binding.pk: sync_remark_owner_notice.delay("group", binding_id)
                )
    if single_enabled:
        # 保持单集负责人变更后同步刷新通知组接收人的既有语义
        sync_single_remark_owner_notice(locked.pk)
    return result

"""
索引组带签名条件时的聚类路由检索与直方图查询辅助。
"""

import copy

from apps.exceptions import ValidationError
from apps.log_clustering.constants import AGGS_FIELD_PREFIX, QUIX_SIGNATURE_FIELD, SIGNATURE_FIELD
from apps.log_clustering.handlers.group import GroupClusteringContext
from apps.log_clustering.handlers.group_monitor import check_group_routes_available
from apps.log_clustering.handlers.quix.query import ClusteredLogQuery
from apps.log_unifyquery.handler.field import UnifyQueryFieldHandler
from django.utils.translation import gettext as _


def has_signature_condition(additions) -> bool:
    for item in additions or []:
        field = str(item.get("field") or item.get("key") or "")
        if field in (SIGNATURE_FIELD, QUIX_SIGNATURE_FIELD) or field.startswith(f"{AGGS_FIELD_PREFIX}_"):
            return True
    return False


def normalize_group_query_params(index_set, data: dict) -> dict:
    context = GroupClusteringContext(index_set)
    if context.M < 1:
        check_group_routes_available(index_set, enforce_cache=False)
    levels = set()
    for runtime in context.effective_runtimes.values():
        threshold = str((runtime.active_config or {}).get("distance_threshold", ""))
        if threshold:
            levels.add(threshold.replace(".", ""))
    params = copy.deepcopy(data)
    additions = []
    for item in params.get("addition") or []:
        addition = copy.deepcopy(item)
        field = str(addition.get("field") or addition.get("key") or "")
        if field.startswith(f"{AGGS_FIELD_PREFIX}_"):
            level = field[len(AGGS_FIELD_PREFIX) + 1 :]
            if level not in levels:
                raise ValidationError(_("签名过滤条件与生效的聚类档位不一致"))
            if "field" in addition or "key" not in addition:
                addition["field"] = SIGNATURE_FIELD
            else:
                addition["key"] = SIGNATURE_FIELD
        elif field in (SIGNATURE_FIELD, QUIX_SIGNATURE_FIELD):
            if "field" in addition or "key" not in addition:
                addition["field"] = SIGNATURE_FIELD
            else:
                addition["key"] = SIGNATURE_FIELD
        additions.append(addition)
    params["addition"] = additions
    check_group_routes_available(index_set, enforce_cache=False)
    return params


class GroupClusteredLogQuery(ClusteredLogQuery):
    def __init__(self, params):
        super().__init__(params, allow_partial_results=True)


class GroupDateHistogramQuery(UnifyQueryFieldHandler):
    def init_base_dict(self):
        base_dict = super().init_base_dict()
        index_set_id = self.index_set_ids[0]
        label = f"bklog_index_set_{index_set_id}_clustered"
        for query in base_dict.get("query_list") or []:
            query["table_id"] = label
        return base_dict


def search_group_clustered(index_set, data: dict):
    params = normalize_group_query_params(index_set, data)
    index_set_id = index_set.index_set_id
    params["index_set_ids"] = [index_set_id]
    params.setdefault("bk_biz_id", 0)
    query_handler = GroupClusteredLogQuery(params)
    return query_handler.search()


def date_histogram_group_clustered(index_set, data: dict):
    params = normalize_group_query_params(index_set, data)
    index_set_id = index_set.index_set_id
    params["index_set_ids"] = [index_set_id]
    params.setdefault("bk_biz_id", 0)
    query_handler = GroupDateHistogramQuery(params, allow_partial_results=True)
    return query_handler.date_histogram()

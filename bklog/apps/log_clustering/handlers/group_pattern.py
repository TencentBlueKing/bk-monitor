from functools import cached_property

from django.conf import settings

from apps.log_clustering.constants import SIGNATURE_FIELD, StrategiesType
from apps.log_clustering.handlers.group import GROUP_QUERY_CONFIG, GroupClusteringContext, group_config
from apps.log_clustering.handlers.pattern import PatternHandler
from apps.log_clustering.handlers.quix.query import fill_origin_logs, lookup_patterns, result_query
from apps.log_clustering.models import SignatureStrategySettings
from apps.log_search.models import LogIndexSet
from apps.log_unifyquery.partial import is_partial_result
from apps.utils.function import get_field_value
from apps.utils.local import get_local_param
from apps.utils.time_handler import generate_time_range


class GroupPatternHandler(PatternHandler):
    strict_query = True

    def __init__(self, group: LogIndexSet, query):
        self.group = group
        super().__init__(group.index_set_id, query, group_config(group))

    @cached_property
    def context(self):
        return GroupClusteringContext(self.group)

    @cached_property
    def bindings(self):
        bindings = SignatureStrategySettings.objects.filter(
            index_set_id=self._index_set_id, strategy_type=StrategiesType.PATTERN_STRATEGY
        )
        return {item.remark_id: (item.strategy_id, item.enabled) for item in bindings}

    def _resolve_row_strategy(self, exact):
        return self.bindings.get(exact["id"], (0, False)) if exact else (0, False)

    def update_group_fields(self, group_fields):
        if not self._clustering_config.pk:
            self._clustering_config.group_fields = group_fields
            self._clustering_config.save()
            from apps.models import model_to_dict

            return model_to_dict(self._clustering_config)
        return super().update_group_fields(group_fields)

    def pattern_search(self):
        if (
            self._pattern_level != GROUP_QUERY_CONFIG["distance_threshold"].replace(".", "")
            or not self.context.runtimes
        ):
            return []
        rows = super().pattern_search()
        if self._include_origin_log:
            paths = {
                self.context.table_id(child_id, "clustered"): rt.active_config["input_mapping"]["log"]
                for child_id, rt in self.context.runtimes.items()
            }
            default = next(iter(paths.values())) if len(set(paths.values())) == 1 else None

            def extract(hit):
                path = paths.get(hit.get("__result_table"), default)
                return get_field_value(hit, path) if path else ""

            fill_origin_logs(self, rows, GROUP_QUERY_CONFIG, extract)
        return rows

    def _get_pattern_aggs_result(self, index_set_id, query, comparison=False):
        handler = result_query(index_set_id, GROUP_QUERY_CONFIG, {**query, "agg_field": SIGNATURE_FIELD})
        raw = handler._pattern_unify_query(handler.base_dict, query.get("size", 10000))
        if comparison and is_partial_result(raw):
            return None
        return sorted(handler.handle_result_formats(raw), key=lambda row: row["doc_count"], reverse=True)

    def _get_comparison_buckets(self, query):
        return self._get_pattern_aggs_result(self._index_set_id, query, comparison=True)

    def _signature_patterns(self, signatures):
        if not signatures:
            return []
        start, _ = generate_time_range(
            "customized",
            self._query["start_time"],
            self._query["end_time"],
            get_local_param("time_zone", settings.TIME_ZONE),
        )
        return lookup_patterns(
            signatures,
            f"bklog_index_set_{self._index_set_id}_pattern",
            start.shift(days=-1),
            [str(key) for key in self.context.runtimes],
            self._query["bk_biz_id"],
            self.context.tenant_id,
        )

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from bkmonitor.models.metric_list_cache import MetricListCache
from constants.data_source import DataSourceLabel, DataTypeLabel
from django.db.models import Q
from django.db.models.query import QuerySet
from monitor_web.strategies.resources.v2 import GetMetricListV2Resource


class FakeMetricQuerySet:
    """支持 Django Q 与常用 lookup 的极简内存 QuerySet，用于无 DB 单测验证过滤与回退行为。"""

    def __init__(self, rows: list[dict], stats: dict | None = None):
        self._rows = list(rows)
        self.stats = stats if stats is not None else {"filter": [], "exists": 0, "values_list": 0}

    @property
    def calls(self) -> list[dict]:
        return self.stats["filter"]

    @classmethod
    def _match_lookup(cls, row: dict, lookup: str, expected) -> bool:
        if lookup.endswith("__in"):
            field = lookup[: -len("__in")]
            return row.get(field) in expected
        if lookup.endswith("__icontains"):
            field = lookup[: -len("__icontains")]
            return str(expected).lower() in str(row.get(field, "")).lower()
        return row.get(lookup) == expected

    @classmethod
    def _match_q(cls, row: dict, query: Q) -> bool:
        results = []
        for child in query.children:
            if isinstance(child, Q):
                results.append(cls._match_q(row, child))
            else:
                lookup, expected = child
                results.append(cls._match_lookup(row, lookup, expected))
        matched = all(results) if query.connector == Q.AND else any(results)
        return not matched if query.negated else matched

    def filter(self, *args, **kwargs):
        self.stats["filter"].append({"args": args, "kwargs": kwargs})
        matched_rows = []
        for row in self._rows:
            if all(self._match_q(row, arg) for arg in args) and all(
                self._match_lookup(row, key, val) for key, val in kwargs.items()
            ):
                matched_rows.append(row)
        return FakeMetricQuerySet(matched_rows, self.stats)

    def exists(self) -> bool:
        self.stats["exists"] += 1
        return bool(self._rows)

    def none(self):
        return FakeMetricQuerySet([], self.stats)

    def values_list(self, *fields):
        self.stats["values_list"] += 1
        return [tuple(row.get(field) for field in fields) for row in self._rows]

    def __iter__(self):
        return iter(self._rows)

    def __len__(self):
        return len(self._rows)


class TestGetMetricListV2Resource:
    def test_serializer_accepts_zero_page_for_compatibility(self):
        serializer = GetMetricListV2Resource.RequestSerializer(
            data={
                "bk_biz_id": 2,
                "page": 0,
                "page_size": 100,
            }
        )

        assert serializer.is_valid()

    def test_page_filter_treats_zero_page_as_first_page_when_page_size_is_positive(self, mocker):
        mocker.patch.object(QuerySet, "count", return_value=2855)

        metrics, count = GetMetricListV2Resource.page_filter(
            MetricListCache.objects.all(),
            {
                "page": 0,
                "page_size": 100,
            },
        )

        assert count == 2855
        assert metrics.query.low_mark == 0
        assert metrics.query.high_mark == 100

    def test_page_filter_keeps_zero_page_size_unpaginated(self, mocker):
        mocker.patch.object(QuerySet, "count", return_value=2855)

        metrics, count = GetMetricListV2Resource.page_filter(
            MetricListCache.objects.all(),
            {
                "page": 0,
                "page_size": 0,
            },
        )

        assert count == 2855
        assert metrics.query.low_mark == 0
        assert metrics.query.high_mark is None

    def test_data_source_filter_orders_by_frequency_and_id(self):
        params = {
            "data_source_label": [],
            "data_source": [],
        }

        metrics = GetMetricListV2Resource.data_source_filter(MetricListCache.objects.all(), params)

        assert metrics.query.order_by == ("-use_frequency", "id")

    def test_filter_by_conditions_falls_back_to_default_table_with_data_label(self):
        rows = [
            {
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "plugin_demo.__default__",
                "metric_field": "sample_metric",
                "data_label": "plugin_demo",
            },
            {
                "data_source_label": DataSourceLabel.CUSTOM,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "other_db.__default__",
                "metric_field": "sample_metric",
                "data_label": "other_db",
            },
        ]
        qs = FakeMetricQuerySet(rows)

        result = GetMetricListV2Resource.filter_by_conditions(
            qs,
            {
                "conditions": [
                    {"key": "result_table_id", "value": "plugin_demo.sample_group"},
                    {"key": "metric_field", "value": "sample_metric"},
                    {"key": "data_label", "value": "plugin_demo"},
                ]
            },
        )

        assert list(result) == [rows[0]]

    def test_filter_by_conditions_falls_back_for_custom_time_series_default_table(self):
        rows = [
            {
                "data_source_label": DataSourceLabel.CUSTOM,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "custom_demo.__default__",
                "metric_field": "sample_metric",
                "data_label": "custom_demo",
            }
        ]
        qs = FakeMetricQuerySet(rows)

        result = GetMetricListV2Resource.filter_by_conditions(
            qs,
            {
                "conditions": [
                    {"key": "result_table_id", "value": "custom_demo.sample_group"},
                    {"key": "metric_field", "value": "sample_metric"},
                    {"key": "data_label", "value": "custom_demo"},
                ]
            },
        )

        assert list(result) == [rows[0]]

    def test_filter_by_conditions_falls_back_to_empty_data_label_on_default_table(self):
        rows = [
            {
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "plugin_demo.__default__",
                "metric_field": "sample_metric",
                "data_label": "",
            },
            {
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "other_db.__default__",
                "metric_field": "sample_metric",
                "data_label": "",
            },
        ]
        qs = FakeMetricQuerySet(rows)

        result = GetMetricListV2Resource.filter_by_conditions(
            qs,
            {
                "conditions": [
                    {"key": "result_table_id", "value": "plugin_demo.sample_group"},
                    {"key": "metric_field", "value": "sample_metric"},
                    {"key": "data_label", "value": "plugin_demo"},
                ]
            },
        )

        assert list(result) == [rows[0]]

    def test_filter_by_conditions_does_not_match_mismatched_non_empty_data_label(self):
        rows = [
            {
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "plugin_demo.__default__",
                "metric_field": "sample_metric",
                "data_label": "another_label",
            }
        ]
        qs = FakeMetricQuerySet(rows)

        result = GetMetricListV2Resource.filter_by_conditions(
            qs,
            {
                "conditions": [
                    {"key": "result_table_id", "value": "plugin_demo.sample_group"},
                    {"key": "metric_field", "value": "sample_metric"},
                    {"key": "data_label", "value": "plugin_demo"},
                ]
            },
        )

        assert list(result) == []

    def test_filter_by_conditions_prefers_exact_result_table_without_fallback(self):
        rows = [
            {
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "system.cpu_detail",
                "metric_field": "usage",
                "data_label": "system",
            },
            {
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "system.__default__",
                "metric_field": "usage",
                "data_label": "system",
            },
        ]
        qs = FakeMetricQuerySet(rows)

        result = GetMetricListV2Resource.filter_by_conditions(
            qs,
            {
                "conditions": [
                    {"key": "result_table_id", "value": "system.cpu_detail"},
                    {"key": "metric_field", "value": "usage"},
                ]
            },
        )

        assert list(result) == [rows[0]]
        assert len(qs.calls) == 1
        assert qs.stats["exists"] == 1

    def test_filter_by_conditions_skips_exists_and_fallback_for_non_fallback_tables_and_sources(self):
        qs_default = FakeMetricQuerySet([])
        GetMetricListV2Resource.filter_by_conditions(
            qs_default,
            {
                "conditions": [
                    {"key": "result_table_id", "value": "plugin_demo.__default__"},
                    {"key": "metric_field", "value": "sample_metric"},
                ]
            },
        )
        assert len(qs_default.calls) == 1
        assert qs_default.stats["exists"] == 0

        qs_single = FakeMetricQuerySet([])
        GetMetricListV2Resource.filter_by_conditions(
            qs_single,
            {
                "conditions": [
                    {"key": "result_table_id", "value": "plugin_demo"},
                    {"key": "metric_field", "value": "sample_metric"},
                ]
            },
        )
        assert len(qs_single.calls) == 1
        assert qs_single.stats["exists"] == 0

        qs_non_ts = FakeMetricQuerySet(
            [
                {
                    "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                    "data_type_label": DataTypeLabel.EVENT,
                    "result_table_id": "plugin_demo.__default__",
                    "metric_field": "sample_metric",
                    "data_label": "plugin_demo",
                }
            ]
        )
        result_non_ts = GetMetricListV2Resource.filter_by_conditions(
            qs_non_ts,
            {
                "data_type_label": DataTypeLabel.EVENT,
                "conditions": [
                    {"key": "result_table_id", "value": "plugin_demo.sample_group"},
                    {"key": "metric_field", "value": "sample_metric"},
                ],
            },
        )
        assert list(result_non_ts) == []
        assert qs_non_ts.stats["exists"] == 0

        qs_bkdata = FakeMetricQuerySet([])
        GetMetricListV2Resource.filter_by_conditions(
            qs_bkdata,
            {
                "data_source_label": [DataSourceLabel.BK_DATA],
                "conditions": [
                    {"key": "result_table_id", "value": "plugin_demo.sample_group"},
                    {"key": "metric_field", "value": "sample_metric"},
                ],
            },
        )
        assert qs_bkdata.stats["exists"] == 0

    def test_filter_by_conditions_metric_id_falls_back_to_default_table(self):
        rows = [
            {
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "plugin_demo.__default__",
                "metric_field": "sample_metric",
                "data_label": "plugin_demo",
            },
            {
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "other_db.__default__",
                "metric_field": "sample_metric",
                "data_label": "other_db",
            },
        ]
        qs = FakeMetricQuerySet(rows)

        result = GetMetricListV2Resource.filter_by_conditions(
            qs,
            {
                "conditions": [
                    {"key": "metric_id", "value": "bk_monitor.plugin_demo.sample_group.sample_metric"},
                ]
            },
        )

        assert list(result) == [rows[0]]

    def test_filter_by_conditions_batch_metric_id_falls_back_only_for_missing_items(self):
        rows = [
            {
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "system.cpu_detail",
                "metric_field": "usage",
                "data_label": "system",
            },
            {
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "system.__default__",
                "metric_field": "usage",
                "data_label": "system",
            },
            {
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "plugin_demo.__default__",
                "metric_field": "sample_metric",
                "data_label": "plugin_demo",
            },
        ]
        qs = FakeMetricQuerySet(rows)

        result = GetMetricListV2Resource.filter_by_conditions(
            qs,
            {
                "conditions": [
                    {
                        "key": "metric_id",
                        "value": [
                            "bk_monitor.system.cpu_detail.usage",
                            "bk_monitor.plugin_demo.sample_group.sample_metric",
                        ],
                    }
                ]
            },
        )

        assert list(result) == [rows[0], rows[2]]

    def test_filter_by_conditions_batch_metric_id_all_fallback_and_double_paragraph_fallback(self):
        rows = [
            {
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "plugin_a.__default__",
                "metric_field": "metric_a",
                "data_label": "plugin_a",
            },
            {
                "data_source_label": DataSourceLabel.CUSTOM,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "custom_b.__default__",
                "metric_field": "metric_b",
                "data_label": "custom_b",
            },
        ]
        qs = FakeMetricQuerySet(rows)

        result = GetMetricListV2Resource.filter_by_conditions(
            qs,
            {
                "conditions": [
                    {
                        "key": "metric_id",
                        "value": [
                            "bk_monitor.plugin_a.tbl_a.metric_a",
                            "custom.custom_b.tbl_b.metric_b",
                        ],
                    }
                ]
            },
        )
        assert list(result) == rows

        qs_double = FakeMetricQuerySet(rows)
        result_double = GetMetricListV2Resource.filter_by_conditions(
            qs_double,
            {
                "conditions": [
                    {
                        "key": "metric_id",
                        "value": ["plugin_a.metric_a", "custom_b.metric_b"],
                    }
                ]
            },
        )
        assert list(result_double) == rows
        assert qs_double.stats["values_list"] == 0

    def test_filter_by_conditions_batch_metric_id_without_fallback_candidates_skips_values_list(self):
        rows = [
            {
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "plugin_a.__default__",
                "metric_field": "metric_a",
                "data_label": "plugin_a",
            },
            {
                "data_source_label": DataSourceLabel.BK_LOG_SEARCH,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "related_id": "101",
                "result_table_id": "",
                "metric_field": "log_cnt",
                "data_label": "",
            },
        ]
        qs = FakeMetricQuerySet(rows)

        result = GetMetricListV2Resource.filter_by_conditions(
            qs,
            {
                "conditions": [
                    {
                        "key": "metric_id",
                        "value": [
                            "bk_monitor.plugin_a.__default__.metric_a",
                            "bk_log_search.index_set.101.log_cnt",
                        ],
                    }
                ]
            },
        )

        assert list(result) == rows
        assert qs.stats["values_list"] == 0

    def test_filter_by_conditions_builds_valid_django_queryset_on_fallback(self, mocker):
        exists_mock = mocker.patch.object(QuerySet, "exists", side_effect=[False, True])

        result = GetMetricListV2Resource.filter_by_conditions(
            MetricListCache.objects.all(),
            {
                "conditions": [
                    {"key": "result_table_id", "value": "plugin_demo.sample_group"},
                    {"key": "metric_field", "value": "sample_metric"},
                    {"key": "data_label", "value": "plugin_demo"},
                ]
            },
        )

        assert exists_mock.call_count == 2
        sql = str(result.query)
        assert "plugin_demo.__default__" in sql
        assert "sample_metric" in sql
        assert "plugin_demo" in sql

        exists_mock_metric_id = mocker.patch.object(QuerySet, "exists", side_effect=[False, True])
        metric_id_result = GetMetricListV2Resource.filter_by_conditions(
            MetricListCache.objects.all(),
            {
                "conditions": [
                    {"key": "metric_id", "value": "bk_monitor.plugin_demo.sample_group.sample_metric"},
                ]
            },
        )
        assert exists_mock_metric_id.call_count == 2
        metric_id_sql = str(metric_id_result.query)
        assert "plugin_demo.__default__" in metric_id_sql
        assert "sample_metric" in metric_id_sql

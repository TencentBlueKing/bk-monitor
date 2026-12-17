"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from contextlib import nullcontext
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from api.unify_query.default import (
    GetDimensionDataResource,
    QueryDataResource,
    QueryRawResource,
    QueryRawWithScrollResource,
)
from bkmonitor.data_source.data_source import BkApmTraceDataSource, LogSearchLogDataSource
from bkmonitor.data_source.unify_query.builder import QueryConfigBuilder, QueryHelper, UnifyQuerySet
from bkmonitor.data_source.unify_query.query import UnifyQuery
from constants.apm import OtlpKey
from constants.common import DEFAULT_TENANT_ID
from constants.data_source import DataSourceLabel, DataTypeLabel


@pytest.fixture
def mock_query_metrics(mocker):
    time_metric = mocker.patch("bkmonitor.data_source.unify_query.query.metrics.DATASOURCE_QUERY_TIME")
    time_metric.labels.return_value.time.return_value = nullcontext()

    count_metric = mocker.patch("bkmonitor.data_source.unify_query.query.metrics.DATASOURCE_QUERY_COUNT")
    count_metric.labels.return_value.inc.return_value = None

    report_all = mocker.patch("bkmonitor.data_source.unify_query.query.metrics.report_all")
    status_from_exc = mocker.patch(
        "bkmonitor.data_source.unify_query.query.metrics.StatusEnum.from_exc", return_value="success"
    )
    return {
        "time": time_metric,
        "count": count_metric,
        "report_all": report_all,
        "status_from_exc": status_from_exc,
    }


def build_unify_query(query_output_config=None) -> UnifyQuery:
    data_source = MagicMock()
    data_source.metrics = [{"field": "cpu_usage"}]
    data_source.data_source_label = "bk_monitor"
    data_source.data_type_label = "time_series"
    data_source.table = "system.cpu_summary"
    return UnifyQuery(
        bk_biz_id=2,
        data_sources=[data_source],
        expression="a",
        query_output_config=query_output_config,
    )


def build_dimension_unify_query(supports_unify_query_dimensions: bool = True) -> tuple[UnifyQuery, MagicMock]:
    data_source = MagicMock()
    data_source.metrics = [{"field": "event.count", "method": "COUNT"}]
    data_source.data_source_label = "bk_monitor"
    data_source.data_type_label = "log"
    data_source.table = "test_event_table"
    data_source.supports_unify_query_dimensions = supports_unify_query_dimensions
    query = UnifyQuery(
        bk_biz_id=999,
        bk_tenant_id="test-tenant",
        data_sources=[data_source],
        expression="",
    )
    return query, data_source


def build_dimension_config(**overrides: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "data_source": "bkmonitor",
        "table_id": "test_event_table",
        "field_name": "event.count",
        "dimensions": ["event_name"],
        "conditions": {},
        "query_string": "*",
    }
    config.update(overrides)
    return config


class TestUnifyQuery:
    @staticmethod
    def named_output_config():
        return {
            "response_contract": "named_outputs/v1",
            "legacy_output_ref": "C",
            "output_list": [
                {"reference_name": "A", "expression": "A"},
                {"reference_name": "B", "expression": "B"},
                {"reference_name": "C", "expression": "A / B * 100"},
            ],
        }

    def test_query_data_resource_accepts_named_output_request_fields(self):
        params = {
            "query_list": [],
            "metric_merge": "A / B * 100",
            "start_time": "1",
            "end_time": "2",
            "step": "60s",
            "space_uid": "bkcc__2",
            "down_sample_range": "",
            **self.named_output_config(),
        }

        serializer = QueryDataResource.RequestSerializer(data=params)

        assert serializer.is_valid(), serializer.errors
        assert serializer.validated_data["response_contract"] == "named_outputs/v1"
        assert serializer.validated_data["legacy_output_ref"] == "C"
        assert serializer.validated_data["output_list"] == self.named_output_config()["output_list"]

    def test_named_output_config_is_forwarded_without_changing_metric_merge(self):
        query = build_unify_query(self.named_output_config())
        query.data_sources[0].interval = 60
        query.data_sources[0].to_unify_query_config.return_value = [
            {"reference_name": "A"},
            {"reference_name": "B"},
        ]

        params = query.get_unify_query_params()

        assert params["metric_merge"] == "a"
        assert {key: params[key] for key in self.named_output_config()} == self.named_output_config()

    def test_named_outputs_align_snapshot_by_timestamp_and_complete_labels(self, mocker):
        query = build_unify_query(self.named_output_config())
        span = MagicMock()
        params = {
            "query_list": [{"reference_name": "A"}, {"reference_name": "B"}],
            "metric_merge": "A / B * 100",
            **self.named_output_config(),
        }
        mocker.patch.object(query, "get_unify_query_params", return_value=params)
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.tracer.start_as_current_span", return_value=nullcontext(span)
        )
        mocker.patch.object(query, "process_data_by_datasource", side_effect=lambda records: records)
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_data",
            return_value={
                "contract_version": "named_outputs/v1",
                "is_partial": True,
                "outputs": [
                    {
                        "reference_name": "A",
                        "state": "PARTIAL",
                        "is_partial": True,
                        "series": [
                            {
                                "columns": ["_time", "A"],
                                "types": ["time", "float"],
                                "group_keys": ["service"],
                                "group_values": ["order"],
                                "values": [[1774525980, 42]],
                            }
                        ],
                    },
                    {"reference_name": "B", "state": "ERROR", "is_partial": False, "series": []},
                    {
                        "reference_name": "C",
                        "state": "SUCCESS",
                        "is_partial": False,
                        "series": [
                            {
                                "columns": ["_time", "C"],
                                "types": ["time", "float"],
                                "group_keys": ["service"],
                                "group_values": ["order"],
                                "values": [[1774525980, 4.2]],
                            }
                        ],
                    },
                ],
            },
        )

        records, is_partial, _ = query._query_unify_query(
            start_time=1774525980000,
            end_time=1774526040000,
        )

        assert is_partial is False
        assert records == [
            {
                "service": "order",
                "_time_": 1774525980000,
                "_result_": 4.2,
                "_ref_values_": {
                    "A": {"value": 42, "state": "PARTIAL"},
                    "B": {"state": "ERROR"},
                    "C": {"value": 4.2, "state": "SUCCESS"},
                },
            }
        ]

    def test_named_outputs_reject_unknown_response_contract(self, mocker):
        query = build_unify_query(self.named_output_config())
        span = MagicMock()
        mocker.patch.object(
            query,
            "get_unify_query_params",
            return_value={"query_list": [{"reference_name": "A"}], **self.named_output_config()},
        )
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.tracer.start_as_current_span", return_value=nullcontext(span)
        )
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_data",
            return_value={"contract_version": "named_outputs/v2", "outputs": []},
        )

        with pytest.raises(ValueError, match="named_outputs/v2"):
            query._query_unify_query(start_time=1774525980000, end_time=1774526040000)

    def test_named_outputs_reject_present_but_empty_response_contract(self, mocker):
        query = build_unify_query(self.named_output_config())
        span = MagicMock()
        mocker.patch.object(
            query,
            "get_unify_query_params",
            return_value={"query_list": [{"reference_name": "A"}], **self.named_output_config()},
        )
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.tracer.start_as_current_span", return_value=nullcontext(span)
        )
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_data",
            return_value={"contract_version": "", "outputs": []},
        )

        with pytest.raises(ValueError, match="unsupported named outputs response contract"):
            query._query_unify_query(start_time=1774525980000, end_time=1774526040000)

    @pytest.mark.parametrize(
        ("outputs", "error"),
        [
            (
                [
                    {"reference_name": "A", "state": "SUCCESS", "series": []},
                    {"reference_name": "A", "state": "SUCCESS", "series": []},
                    {"reference_name": "C", "state": "SUCCESS", "series": []},
                ],
                "duplicate",
            ),
            ([{"reference_name": "A", "state": "SUCCESS", "series": []}], "legacy output"),
        ],
    )
    def test_named_outputs_reject_duplicate_or_missing_legacy_output(self, outputs, error):
        params = {"query_list": [{"reference_name": "A"}], **self.named_output_config()}

        with pytest.raises(ValueError, match=error):
            UnifyQuery.process_named_outputs_data(
                params,
                {"contract_version": "named_outputs/v1", "outputs": outputs},
            )

    def test_legacy_response_marks_non_legacy_outputs_unsupported(self, mocker):
        query = build_unify_query(self.named_output_config())
        span = MagicMock()
        mocker.patch.object(
            query,
            "get_unify_query_params",
            return_value={"query_list": [{"reference_name": "A"}], **self.named_output_config()},
        )
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.tracer.start_as_current_span", return_value=nullcontext(span)
        )
        mocker.patch.object(query, "process_data_by_datasource", side_effect=lambda records: records)
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_data",
            return_value={
                "is_partial": True,
                "series": [
                    {
                        "columns": ["_time", "_result"],
                        "types": ["time", "float"],
                        "group_keys": ["service"],
                        "group_values": ["order"],
                        "values": [[1774525980, 4.2]],
                    }
                ],
            },
        )

        records, is_partial, _ = query._query_unify_query(
            start_time=1774525980000,
            end_time=1774526040000,
        )

        assert is_partial is True
        assert records[0]["_ref_values_"] == {
            "A": {"state": "UNSUPPORTED"},
            "B": {"state": "UNSUPPORTED"},
            "C": {"value": 4.2, "state": "PARTIAL"},
        }

    def test_legacy_response_without_series_is_rejected(self, mocker):
        query = build_unify_query(self.named_output_config())
        span = MagicMock()
        mocker.patch.object(
            query,
            "get_unify_query_params",
            return_value={"query_list": [{"reference_name": "A"}], **self.named_output_config()},
        )
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.tracer.start_as_current_span", return_value=nullcontext(span)
        )
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_data",
            return_value={"is_partial": False},
        )

        with pytest.raises(ValueError, match="series"):
            query._query_unify_query(start_time=1774525980000, end_time=1774526040000)

    def test_query_helper_forwards_es_batch_opt_in(self):
        unify_query = MagicMock()
        unify_query.query_log.return_value = ([], 0)
        query_body = {
            "start_time": 100,
            "end_time": 200,
            "limit": 20,
            "order_by": ["-time"],
            "offset": 0,
            "search_after_key": None,
            "is_time_align": False,
            "is_es_batch": True,
        }

        assert QueryHelper._query_log(unify_query, query_body) == []
        unify_query.query_log.assert_called_once_with(
            start_time=100,
            end_time=200,
            limit=20,
            order_by=["-time"],
            offset=0,
            search_after_key=None,
            time_alignment=False,
            is_es_batch=True,
        )

    @pytest.mark.parametrize(
        ("is_es_batch", "expected_params"),
        [
            (False, {}),
            (True, {"is_es_batch": True}),
        ],
    )
    def test_query_log_only_sends_explicit_es_batch_opt_in(
        self, mocker, mock_query_metrics, is_es_batch, expected_params
    ):
        query = build_unify_query()
        span = MagicMock()
        mocker.patch.object(query, "get_observe_labels", return_value={"data_source_label": "bk_apm"})
        mocker.patch.object(query, "process_time_range", return_value=(100, 200))
        mocker.patch.object(query, "use_unify_query", return_value=True)
        mocker.patch.object(
            query,
            "get_unify_query_params",
            return_value={"query_list": [{"reference_name": "a"}]},
        )
        mocker.patch.object(query, "process_unify_query_log", return_value=[])
        mocker.patch.object(query, "process_log_by_datasource", return_value=[])
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.tracer.start_as_current_span", return_value=nullcontext(span)
        )
        query_raw = mocker.patch("bkmonitor.data_source.unify_query.query.api.unify_query.query_raw", return_value={})

        query.query_log(start_time=100, end_time=200, is_es_batch=is_es_batch)

        sent_params = query_raw.call_args.kwargs
        assert {key: sent_params[key] for key in expected_params} == expected_params
        if not is_es_batch:
            assert "is_es_batch" not in sent_params

    def test_query_unify_query_extracts_series_stat(self, mocker):
        query = build_unify_query()
        span = MagicMock()
        mocker.patch.object(query, "get_unify_query_params", return_value={"query_list": [{"reference_name": "a"}]})
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.tracer.start_as_current_span", return_value=nullcontext(span)
        )
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_data",
            return_value={
                "series": [
                    {
                        "columns": ["_time", "_value"],
                        "types": ["float", "float"],
                        "group_keys": ["bk_target_ip"],
                        "group_values": ["127.0.0.1"],
                        "values": [[1774525980000, 1]],
                        "stat": {"count": [0, 1]},
                    }
                ],
                "is_partial": False,
            },
        )
        mocker.patch.object(query, "process_data_by_datasource", side_effect=lambda records: records)

        records, is_partial, series_stat = query._query_unify_query(start_time=1774525980000, end_time=1774526040000)

        assert is_partial is False
        assert records == [{"bk_target_ip": "127.0.0.1", "_time_": 1774525980000, "_result_": 1}]
        assert series_stat == {((("bk_target_ip", "127.0.0.1"),), "_result_"): {"count": [0, 1]}}

    def test_query_unify_query_compatible_without_series_stat(self, mocker):
        query = build_unify_query()
        span = MagicMock()
        mocker.patch.object(query, "get_unify_query_params", return_value={"query_list": [{"reference_name": "a"}]})
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.tracer.start_as_current_span", return_value=nullcontext(span)
        )
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_data",
            return_value={
                "series": [
                    {
                        "columns": ["_time", "_value"],
                        "types": ["float", "float"],
                        "group_keys": [],
                        "group_values": [],
                        "values": [[1774525980000, 1]],
                    }
                ],
                "is_partial": False,
            },
        )
        mocker.patch.object(query, "process_data_by_datasource", side_effect=lambda records: records)

        _, _, series_stat = query._query_unify_query(start_time=1774525980000, end_time=1774526040000)

        assert series_stat == {(((), "_result_")): {}}

    def test_query_unify_query_maps_reference_name_stat_to_result_field(self, mocker):
        query = build_unify_query()
        span = MagicMock()
        mocker.patch.object(query, "get_unify_query_params", return_value={"query_list": [{"reference_name": "a"}]})
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.tracer.start_as_current_span", return_value=nullcontext(span)
        )
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_data",
            return_value={
                "series": [
                    {
                        "columns": ["_time", "a"],
                        "types": ["float", "float"],
                        "group_keys": [],
                        "group_values": [],
                        "values": [[1774525980000, 1]],
                        "stat": {"count": [0, 1]},
                    }
                ],
                "is_partial": False,
            },
        )
        mocker.patch.object(query, "process_data_by_datasource", side_effect=lambda records: records)

        _, _, series_stat = query._query_unify_query(start_time=1774525980000, end_time=1774526040000)

        assert series_stat == {(((), "_result_")): {"count": [0, 1]}}

    def test_query_data_with_stat_returns_series_stat_for_datasource_query(self, mocker, mock_query_metrics):
        query = build_unify_query()
        mocker.patch.object(query, "process_data_sources")
        mocker.patch.object(query, "get_observe_labels", return_value={"data_source_label": "bk_monitor"})
        mocker.patch.object(query, "use_unify_query", return_value=False)
        stat = {((("device_name", "/dev/vda1"),), "_result_"): {"count": [0, 1]}}
        mocker.patch.object(query, "_query_data_using_datasource", return_value=([{"_result_": 1}], stat))

        result = query.query_data_with_stat(start_time=1774525980000, end_time=1774526040000)

        assert result == {"series": [{"_result_": 1}], "series_stat": stat}

    def test_query_data_keeps_original_return_type(self, mocker, mock_query_metrics):
        query = build_unify_query()
        mocker.patch.object(query, "process_data_sources")
        mocker.patch.object(query, "get_observe_labels", return_value={"data_source_label": "bk_monitor"})
        mocker.patch.object(query, "use_unify_query", return_value=True)
        mocker.patch.object(
            query, "_query_unify_query", return_value=([{"_result_": 1}], False, {((), "_result_"): {}})
        )

        result = query.query_data(start_time=1774525980000, end_time=1774526040000)

        assert result == [{"_result_": 1}]

    def test_query_data_using_datasource_with_stat(self, mocker, mock_query_metrics):
        """当 datasource 提供 query_data_with_stat 时，_query_data_using_datasource 应提取 series_stat。"""
        query = build_unify_query()
        datasource = query.data_sources[0]
        stat = {((("device_name", "/dev/vda1"),), "_result_"): {"count": [0, 61]}}
        datasource.query_data_with_stat = MagicMock(return_value=([{"_result_": 1, "_time_": 100}], stat))
        datasource.metrics = []

        data, series_stat = query._query_data_using_datasource(
            start_time=1774525980000, end_time=1774526040000, with_series_stat=True
        )

        datasource.query_data_with_stat.assert_called_once()
        datasource.query_data.assert_not_called()
        assert series_stat == stat

    def test_query_data_using_datasource_without_stat_falls_back(self, mocker, mock_query_metrics):
        """当 with_series_stat=False 或 datasource 无 query_data_with_stat 时，走原有 query_data 路径。"""
        query = build_unify_query()
        datasource = query.data_sources[0]
        datasource.query_data = MagicMock(return_value=[{"_result_": 1, "_time_": 100}])
        datasource.metrics = []
        del datasource.query_data_with_stat

        data, series_stat = query._query_data_using_datasource(
            start_time=1774525980000, end_time=1774526040000, with_series_stat=True
        )

        datasource.query_data.assert_called_once()
        assert series_stat == {}

    @pytest.mark.parametrize(
        ("supports_unify_query_dimensions", "gray_switch_enabled"),
        [(False, True), (True, False)],
    )
    def test_query_dimensions_uses_datasource(
        self, mocker, mock_query_metrics, supports_unify_query_dimensions, gray_switch_enabled
    ):
        query, data_source = build_dimension_unify_query(supports_unify_query_dimensions)
        data_source.query_dimensions.return_value = ["login_count"]
        use_unify_query = mocker.patch.object(query, "use_unify_query", return_value=gray_switch_enabled)

        result = query.query_dimensions(
            dimension_field=["event_name"],
            limit=100,
            start_time=1_000,
            end_time=2_000,
            interval=60,
            space_uid=None,
        )

        assert result == ["login_count"]
        if supports_unify_query_dimensions:
            use_unify_query.assert_called_once_with()
        else:
            use_unify_query.assert_not_called()
        data_source.query_dimensions.assert_called_once_with(
            dimension_field=["event_name"],
            limit=100,
            start_time=1_000,
            end_time=2_000,
            interval=60,
            space_uid=None,
        )
        mock_query_metrics["time"].labels.assert_called_once_with(
            data_source_label="bk_monitor",
            data_type_label="log",
            role=mocker.ANY,
            result_table="test_event_table",
            api="query_api",
        )

    def test_query_dimensions_uses_unify_query(self, mocker, mock_query_metrics):
        query, data_source = build_dimension_unify_query()
        data_source.to_unify_query_config.return_value = [
            build_dimension_config(
                dimensions=["event_name", "dimensions.bk_target_ip"],
                conditions={
                    "field_list": [{"field_name": "event_name", "op": "eq", "value": ["login_count"]}],
                    "condition_list": [],
                },
                query_string="event.content:error",
            )
        ]
        mocker.patch.object(query, "use_unify_query", return_value=True)
        get_dimension_data = mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.get_dimension_data",
            return_value={"values": {"event_name": ["login_count"]}},
        )

        result = query.query_dimensions(
            dimension_field=["event_name", "dimensions.bk_target_ip"],
            limit=100,
            start_time=1_234_567,
            end_time=2_345_678,
            interval=60,
            space_uid="test-space",
        )

        assert result == ["login_count"]
        data_source.query_dimensions.assert_not_called()
        get_dimension_data.assert_called_once_with(
            info_type="tag_values",
            data_source="bkmonitor",
            table_id="test_event_table",
            metric_name="event.count",
            conditions={
                "field_list": [{"field_name": "event_name", "op": "eq", "value": ["login_count"]}],
                "condition_list": [],
            },
            keys=["event_name"],
            space_uid="test-space",
            bk_tenant_id="test-tenant",
            start_time="1234",
            end_time="2345",
            limit=100,
        )
        mock_query_metrics["time"].labels.assert_called_once_with(
            data_source_label="bk_monitor",
            data_type_label="log",
            role=mocker.ANY,
            result_table="test_event_table",
            api="unify_query",
        )

    def test_query_dimensions_omits_empty_optional_config(self, mocker, mock_query_metrics):
        query, data_source = build_dimension_unify_query()
        data_source.to_unify_query_config.return_value = [
            build_dimension_config(
                data_source="bklog",
                table_id="test_log_table",
                field_name="",
                dimensions=["path"],
            )
        ]
        mocker.patch.object(query, "use_unify_query", return_value=True)
        get_dimension_data = mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.get_dimension_data",
            return_value={"values": {"path": ["/var/log/messages"]}},
        )

        result = query.query_dimensions(
            dimension_field="path",
            limit=10,
            start_time=1_000,
            end_time=2_000,
            space_uid=None,
        )

        assert result == ["/var/log/messages"]
        get_dimension_data.assert_called_once_with(
            info_type="tag_values",
            data_source="bklog",
            table_id="test_log_table",
            keys=["path"],
            space_uid=None,
            bk_tenant_id="test-tenant",
            start_time="1",
            end_time="2",
            limit=10,
        )

    def test_query_dimensions_uses_requested_field_without_mutating_datasource(self, mocker, mock_query_metrics):
        data_source = LogSearchLogDataSource(
            bk_biz_id=999,
            bk_tenant_id="test-tenant",
            table="test_log_table",
            metrics=[{"field": "_index", "method": "COUNT"}],
            where=[],
            filter_dict={},
            group_by=["strategy_dimension"],
            index_set_id=999,
        )
        query = UnifyQuery(
            bk_biz_id=999,
            bk_tenant_id="test-tenant",
            data_sources=[data_source],
            expression="",
        )
        mocker.patch.object(query, "use_unify_query", return_value=True)
        mocker.patch("bkmonitor.data_source.data_source.has_log_clustered_route", return_value=False)
        get_dimension_data = mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.get_dimension_data",
            return_value={"values": {"signature": ["signature-1"]}},
        )

        result = query.query_dimensions(
            dimension_field="signature",
            limit=1,
            start_time=1_000,
            end_time=2_000,
        )

        assert result == ["signature-1"]
        assert data_source.group_by == ["strategy_dimension"]
        assert get_dimension_data.call_args.kwargs["keys"] == ["signature"]

    def test_query_dimensions_falls_back_when_unify_query_config_has_no_dimensions(self, mocker, mock_query_metrics):
        query, data_source = build_dimension_unify_query()
        data_source.to_unify_query_config.return_value = [build_dimension_config(dimensions=[])]
        data_source.query_dimensions.return_value = ["login_count"]
        mocker.patch.object(query, "use_unify_query", return_value=True)
        get_dimension_data = mocker.patch("bkmonitor.data_source.unify_query.query.api.unify_query.get_dimension_data")

        result = query.query_dimensions(
            dimension_field="event_name",
            limit=10,
            start_time=1_000,
            end_time=2_000,
            interval=60,
        )

        assert result == ["login_count"]
        get_dimension_data.assert_not_called()
        data_source.query_dimensions.assert_called_once_with(
            dimension_field="event_name",
            limit=10,
            start_time=1_000,
            end_time=2_000,
            interval=60,
        )

    def test_query_dimensions_reports_and_reraises_unify_query_error(self, mocker, mock_query_metrics):
        query, data_source = build_dimension_unify_query()
        data_source.to_unify_query_config.return_value = [build_dimension_config()]
        error = RuntimeError("unify-query failed")
        mock_query_metrics["status_from_exc"].return_value = "failed"
        mocker.patch.object(query, "use_unify_query", return_value=True)
        mocker.patch("bkmonitor.data_source.unify_query.query.api.unify_query.get_dimension_data", side_effect=error)

        with pytest.raises(RuntimeError, match="unify-query failed") as exc_info:
            query.query_dimensions(
                dimension_field="event_name",
                limit=10,
                start_time=1_000,
                end_time=2_000,
            )

        assert exc_info.value is error
        mock_query_metrics["status_from_exc"].assert_called_once_with(error)
        mock_query_metrics["count"].labels.assert_called_once_with(
            data_source_label="bk_monitor",
            data_type_label="log",
            role=mocker.ANY,
            result_table="test_event_table",
            api="unify_query",
            status="failed",
            exception=error,
        )
        mock_query_metrics["report_all"].assert_called_once_with()

    def test_query_dimensions_keeps_multi_source_behavior(self, mocker):
        first_query, first_data_source = build_dimension_unify_query()
        second_data_source = MagicMock()
        second_data_source.metrics = [{"field": "event.count", "method": "COUNT"}]
        first_query.data_sources.append(second_data_source)
        query_data = mocker.patch.object(
            first_query,
            "query_data",
            return_value=[{"event_name": "login"}, {"event_name": None}, {"event_name": "login"}],
        )

        result = first_query.query_dimensions(
            dimension_field=["event_name", "dimensions.bk_target_ip"],
            limit=10,
            start_time=1_000,
            end_time=2_000,
        )

        assert result == ["login"]
        query_data.assert_called_once_with(1_000, 2_000)
        first_data_source.query_dimensions.assert_not_called()

    def test_query_dimensions_returns_empty_for_no_data_sources(self):
        query = UnifyQuery(bk_biz_id=999, data_sources=[], expression="")

        assert query.query_dimensions("event_name", 10, 1_000, 2_000) == []


class TestQueryRawResource:
    def test_es_batch_is_optional_without_implicit_default(self):
        params = {
            "query_list": [],
            "metric_merge": "a",
            "start_time": "100",
            "end_time": "200",
            "step": "1m",
            "space_uid": None,
        }

        serializer = QueryRawResource.RequestSerializer(data=params)

        assert serializer.is_valid(), serializer.errors
        assert "is_es_batch" not in serializer.validated_data

    def test_es_batch_accepts_explicit_opt_in(self):
        params = {
            "query_list": [],
            "metric_merge": "a",
            "start_time": "100",
            "end_time": "200",
            "step": "1m",
            "space_uid": None,
            "is_es_batch": True,
        }

        serializer = QueryRawResource.RequestSerializer(data=params)

        assert serializer.is_valid(), serializer.errors
        assert serializer.validated_data["is_es_batch"] is True

    def test_scroll_resource_path_and_optional_clear_cache(self):
        assert QueryRawWithScrollResource.path == "/query/ts/raw_with_scroll"
        base_params = {
            "query_list": [],
            "metric_merge": "a",
            "start_time": "100",
            "end_time": "200",
            "step": "1m",
            "space_uid": None,
        }
        default_serializer = QueryRawWithScrollResource.RequestSerializer(data=base_params)
        assert default_serializer.is_valid(), default_serializer.errors
        assert "clear_cache" not in default_serializer.validated_data

        clear_serializer = QueryRawWithScrollResource.RequestSerializer(data={**base_params, "clear_cache": True})
        assert clear_serializer.is_valid(), clear_serializer.errors
        assert clear_serializer.validated_data["clear_cache"] is True


class TestUnifyQuerySetScroll:
    def test_is_scroll_self_manages_cache_and_clear_cache_across_iterations(self, mocker, mock_query_metrics):
        mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_bk_tenant_id", return_value="system")
        mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_space_uid", return_value="bkcc__2")
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.tracer.start_as_current_span",
            return_value=nullcontext(MagicMock()),
        )
        query_raw = mocker.patch("bkmonitor.data_source.unify_query.query.api.unify_query.query_raw")
        query_scroll = mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_raw_with_scroll",
            side_effect=[
                {"list": [], "done": False, "result_table_id": ["2_bkapm.trace_demo"]},
                {"list": [{"trace_id": "t-1"}], "done": False, "result_table_id": ["2_bkapm.trace_demo"]},
                {"list": [], "done": True, "result_table_id": ["2_bkapm.trace_demo"]},
                {"list": [{"trace_id": "t-2"}], "done": True, "result_table_id": ["2_bkapm.trace_demo"]},
            ],
        )

        query_builder = (
            QueryConfigBuilder((DataTypeLabel.LOG, DataSourceLabel.BK_APM))
            .table("2_bkapm.trace_demo")
            .order_by("_doc")
            .values("trace_id")
        )
        base_qs = (
            UnifyQuerySet()
            .scope(2)
            .start_time(100_000)
            .end_time(220_000)
            .time_align(False)
            .limit(1000)
            .add_query(query_builder)
        )
        assert base_qs.done is None

        scroll_qs = base_qs.is_scroll()
        assert scroll_qs.done is None

        assert list(scroll_qs) == []
        assert len(scroll_qs) == 0
        assert scroll_qs.done is False

        assert list(scroll_qs) == [{"trace_id": "t-1"}]
        assert len(scroll_qs) == 1
        assert scroll_qs.done is False

        assert list(scroll_qs) == []
        assert scroll_qs.done is True

        # 基于同一 base_qs 新开滚动会话时，首轮重新自动携带 clear_cache=True。
        next_scroll_qs = base_qs.is_scroll()
        assert next_scroll_qs.done is None
        assert list(next_scroll_qs) == [{"trace_id": "t-2"}]
        assert next_scroll_qs.done is True

        query_raw.assert_not_called()
        assert query_scroll.call_count == 4
        assert query_scroll.call_args_list[0].kwargs["clear_cache"] is True
        assert query_scroll.call_args_list[0].kwargs["order_by"] == ["_doc"]
        assert "clear_cache" not in query_scroll.call_args_list[1].kwargs
        assert "clear_cache" not in query_scroll.call_args_list[2].kwargs
        assert query_scroll.call_args_list[3].kwargs["clear_cache"] is True

    @pytest.mark.parametrize(
        "scroll_payload,expected_done",
        [
            (
                {
                    "list": [],
                    "done": False,
                    "result_table_id": [],
                    "status": {"code": "SPACE_TABLE_ID_FIELD_IS_NOT_EXISTS", "message": "empty"},
                },
                True,
            ),
            (
                {
                    "list": [],
                    "done": False,
                    "result_table_id": [],
                    "status": {"code": "SPACE_IS_NOT_EXISTS", "message": "space missing"},
                },
                True,
            ),
            ({"list": [], "done": False, "result_table_id": []}, True),
            ({"list": [], "done": False, "result_table_id": ["2_bkapm.trace_demo"]}, False),
            ({"list": [], "done": False}, False),
            ({"list": None, "done": False, "result_table_id": []}, False),
        ],
    )
    def test_is_scroll_terminates_zero_route_empty_response_and_preserves_routed_empty_page(
        self, mocker, mock_query_metrics, scroll_payload: dict[str, Any], expected_done: bool
    ):
        mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_bk_tenant_id", return_value="system")
        mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_space_uid", return_value="bkcc__2")
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.tracer.start_as_current_span",
            return_value=nullcontext(MagicMock()),
        )
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_raw_with_scroll",
            return_value=scroll_payload,
        )

        qs = (
            UnifyQuerySet()
            .scope(2)
            .start_time(100_000)
            .end_time(220_000)
            .time_align(False)
            .limit(1000)
            .add_query(
                QueryConfigBuilder((DataTypeLabel.LOG, DataSourceLabel.BK_APM))
                .table("2_bkapm.trace_demo")
                .values("trace_id")
            )
            .is_scroll()
        )

        records: list[dict[str, Any]] = list(qs)

        assert records == []
        assert qs.done is expected_done

    def test_query_log_with_total_rejects_is_scroll(self):
        query_builder = QueryConfigBuilder((DataTypeLabel.LOG, DataSourceLabel.BK_APM)).table("2_bkapm.trace_demo")
        qs = UnifyQuerySet().scope(2).start_time(100_000).end_time(220_000).add_query(query_builder).is_scroll()

        with pytest.raises(ValueError, match="exact total requires one plain raw query"):
            qs.query_log_with_total()

    def test_empty_query_and_datasource_fallback_mark_scroll_done(self, mocker, mock_query_metrics, settings):
        mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_bk_tenant_id", return_value="system")
        mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_space_uid", return_value="bkcc__2")

        # 1) 未添加子查询的空 UnifyQuerySet
        empty_qs = UnifyQuerySet().scope(2).is_scroll()
        assert list(empty_qs) == []
        assert empty_qs.done is True

        # 2) to_unify_query_config 返回空列表导致 query_list 为空
        settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
        with patch("bkmonitor.data_source.data_source.BkApmTraceDataSource.to_unify_query_config", return_value=[]):
            blank_table_qs = (
                UnifyQuerySet()
                .scope(2)
                .start_time(100_000)
                .end_time(220_000)
                .add_query(QueryConfigBuilder((DataTypeLabel.LOG, DataSourceLabel.BK_APM)).table(""))
                .is_scroll()
            )
            assert list(blank_table_qs) == []
            assert blank_table_qs.done is True

        # 3) 命中 APM_UNIFY_QUERY_BLACK_BIZ_LIST 回切 ES 数据源直查时单页后置 done=True
        settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = [2]
        mocker.patch(
            "bkmonitor.data_source.data_source.BkApmTraceDataSource.query_log",
            return_value=([{"trace_id": "es-fallback"}], 1),
        )
        fallback_qs = (
            UnifyQuerySet()
            .scope(2)
            .start_time(100_000)
            .end_time(220_000)
            .add_query(QueryConfigBuilder((DataTypeLabel.LOG, DataSourceLabel.BK_APM)).table("2_bkapm.trace_demo"))
            .is_scroll()
        )
        assert list(fallback_qs) == [{"trace_id": "es-fallback"}]
        assert fallback_qs.done is True


class TestGetDimensionDataResource:
    def test_accepts_unify_query_dimension_params(self):
        serializer = GetDimensionDataResource.RequestSerializer(
            data={
                "info_type": "tag_values",
                "data_source": "bklog",
                "table_id": "test_log_table",
                "keys": ["path"],
                "bk_tenant_id": "test-tenant",
            }
        )

        assert serializer.is_valid(), serializer.errors
        assert serializer.validated_data["data_source"] == "bklog"
        assert serializer.validated_data["bk_tenant_id"] == "test-tenant"

    def test_ignores_unsupported_query_string(self):
        serializer = GetDimensionDataResource.RequestSerializer(
            data={"info_type": "tag_values", "query_string": "log:error"}
        )

        assert serializer.is_valid(), serializer.errors
        assert "query_string" not in serializer.validated_data

    def test_keeps_optional_params_backward_compatible(self):
        serializer = GetDimensionDataResource.RequestSerializer(data={"info_type": "tag_values"})

        assert serializer.is_valid(), serializer.errors
        assert "data_source" not in serializer.validated_data
        assert "bk_tenant_id" not in serializer.validated_data


class TestQueryReferenceWithStatus:
    def test_returns_usable_when_mapped_table_matches_and_not_partial(
        self, mocker, mock_query_metrics, settings
    ) -> None:
        settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
        settings.UNIFY_QUERY_TABLE_MAPPING_CONFIG = {
            "apm_global.shared_trace_0002": "apm_global.mapped_shared_trace_0002"
        }
        raw_response: dict[str, Any] = {
            "result_table_id": ["apm_global.mapped_shared_trace_0002"],
            "is_partial": False,
            "status": None,
            "series": [
                {
                    "name": "_result0",
                    "columns": ["_time", "_value"],
                    "types": ["float", "float"],
                    "group_keys": ["app_name"],
                    "group_values": ["demo"],
                    "values": [[1797395377000, 1797395377000001.0]],
                }
            ],
        }
        mock_ref = mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_reference",
            return_value=raw_response,
        )

        datasource = BkApmTraceDataSource(
            bk_biz_id=None,
            bk_tenant_id=DEFAULT_TENANT_ID,
            table="apm_global.shared_trace_0002",
            time_field=OtlpKey.END_TIME,
            filter_dict={"app_name__eq": ["demo"]},
            metrics=[{"field": OtlpKey.END_TIME, "method": "MAX", "alias": "a"}],
            group_by=["app_name"],
            is_time_agg=False,
            time_alignment=False,
        )
        query = UnifyQuery(
            bk_biz_id=None,
            bk_tenant_id=DEFAULT_TENANT_ID,
            data_sources=[datasource],
            expression="a",
        )

        records, is_usable = query.query_reference_with_status(
            start_time=1797391777_000,
            end_time=1797395377_000,
            limit=1,
            time_alignment=False,
            instant=True,
        )

        assert is_usable is True
        assert records == [
            {
                "app_name": "demo",
                "_time_": 1797395377000,
                "_result_": 1797395377000001.0,
            }
        ]
        sent_params: dict[str, Any] = mock_ref.call_args.kwargs
        assert sent_params["instant"] is True
        assert sent_params["start_time"] == "1797391777"
        assert sent_params["end_time"] == "1797395377"
        assert sent_params["query_list"][0]["table_id"] == "apm_global.mapped_shared_trace_0002"
        assert sent_params["query_list"][0]["limit"] == 1

    @pytest.mark.parametrize(
        "raw_response",
        [
            {
                "result_table_id": [],
                "is_partial": False,
                "status": {"code": "SPACE_TABLE_ID_FIELD_IS_NOT_EXISTS", "message": "missing route"},
                "series": [],
            },
            {
                "result_table_id": ["apm_global.shared_trace_0001"],
                "is_partial": False,
                "status": None,
                "series": [],
            },
            {
                "result_table_id": "apm_global.shared_trace_00029",
                "is_partial": False,
                "status": None,
                "series": [],
            },
            {
                "result_table_id": ["apm_global.shared_trace_0002"],
                "is_partial": True,
                "status": None,
                "series": [],
            },
            {
                "result_table_id": ["apm_global.shared_trace_0002"],
                "is_partial": False,
                "status": {"code": "QUERY_TS_PARTIAL", "message": "one storage route failed"},
                "series": [],
            },
            {
                "result_table_id": ["apm_global.shared_trace_0002"],
                "is_partial": False,
                "status": "QUERY_TS_PARTIAL",
                "series": [],
            },
            {
                "result_table_id": ["apm_global.shared_trace_0002"],
                "status": None,
                "series": [],
            },
            {
                "result_table_id": ["apm_global.shared_trace_0002"],
                "is_partial": False,
                "status": None,
                "series": None,
            },
            {
                "result_table_id": ["apm_global.shared_trace_0002"],
                "is_partial": False,
                "status": None,
                "series": [{"values": []}],
            },
            {
                "result_table_id": ["apm_global.shared_trace_0002"],
                "is_partial": False,
                "status": None,
                "series": [{"columns": ["_time", "_value"], "types": ["float", "float"], "values": []}],
            },
        ],
    )
    def test_marks_unusable_for_zero_route_partial_or_invalid_envelope(
        self, mocker, mock_query_metrics, settings, raw_response: dict[str, Any]
    ) -> None:
        settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
        settings.UNIFY_QUERY_TABLE_MAPPING_CONFIG = {}
        mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_reference",
            return_value=raw_response,
        )

        datasource = BkApmTraceDataSource(
            bk_biz_id=None,
            bk_tenant_id=DEFAULT_TENANT_ID,
            table="apm_global.shared_trace_0002",
            time_field=OtlpKey.END_TIME,
            filter_dict={"app_name__eq": ["demo"]},
            metrics=[{"field": OtlpKey.END_TIME, "method": "MAX", "alias": "a"}],
            group_by=["app_name"],
            is_time_agg=False,
            time_alignment=False,
        )
        query = UnifyQuery(
            bk_biz_id=None,
            bk_tenant_id=DEFAULT_TENANT_ID,
            data_sources=[datasource],
            expression="a",
        )

        _, is_usable = query.query_reference_with_status(
            start_time=100_000,
            end_time=200_000,
            limit=1,
            time_alignment=False,
            instant=True,
        )

        assert is_usable is False

    def test_returns_unusable_without_datasource_query_when_unify_query_disabled(
        self, mocker, mock_query_metrics, settings
    ) -> None:
        empty_query = UnifyQuery(bk_biz_id=None, bk_tenant_id=DEFAULT_TENANT_ID, data_sources=[], expression="a")
        assert empty_query.query_reference_with_status(start_time=100_000, end_time=200_000) == ([], False)

        settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = ["*"]
        mock_ref = mocker.patch("bkmonitor.data_source.unify_query.query.api.unify_query.query_reference")
        datasource = BkApmTraceDataSource(
            bk_biz_id=None,
            bk_tenant_id=DEFAULT_TENANT_ID,
            table="apm_global.shared_trace_0002",
            time_field=OtlpKey.END_TIME,
            metrics=[{"field": OtlpKey.END_TIME, "method": "MAX", "alias": "a"}],
            group_by=["app_name"],
            is_time_agg=False,
        )
        disabled_query = UnifyQuery(
            bk_biz_id=None,
            bk_tenant_id=DEFAULT_TENANT_ID,
            data_sources=[datasource],
            expression="a",
        )

        assert disabled_query.query_reference_with_status(start_time=100_000, end_time=200_000) == ([], False)
        mock_ref.assert_not_called()

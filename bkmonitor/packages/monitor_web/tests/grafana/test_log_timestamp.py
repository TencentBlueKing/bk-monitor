"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from typing import Any
from unittest import mock

import arrow
import pytest

from monitor_web.grafana.resources.log import LogQueryResource


@pytest.mark.parametrize(
    ("time_value", "expected"),
    [
        pytest.param(0, 0, id="zero"),
        pytest.param(1791877020, 1791877020, id="seconds"),
        pytest.param("1791877020", 1791877020, id="seconds_string"),
        pytest.param("1791877020.128", 1791877020, id="fractional_seconds_string"),
        pytest.param(1791877020128, 1791877020, id="milliseconds"),
        pytest.param("1791877020128", 1791877020, id="milliseconds_string"),
        pytest.param("2026-10-13T07:37:00.128000000Z", 1791877020, id="iso_utc"),
        pytest.param(" 2026-10-13T07:37:00Z ", 1791877020, id="iso_surrounding_whitespace"),
        pytest.param("2026-10-13T15:37:00.128000000+08:00", 1791877020, id="iso_timezone_nanoseconds"),
        pytest.param("2026-10-13T07:37:00", 1791877020, id="iso_without_timezone"),
        pytest.param("2026-10-13", 1791849600, id="date_only"),
    ],
)
def test_log_time_parsing_preserves_other_record_fields(time_value: Any, expected: int) -> None:
    record = {"event_time": time_value, "message": "original log", "dimensions": {"service": "demo"}}
    with mock.patch("monitor_web.grafana.resources.log.arrow.now", return_value=arrow.get(1791877449)):
        timestamp = LogQueryResource.get_time(record, "event_time")

    assert type(timestamp) is int
    assert timestamp == expected
    assert record == {"message": "original log", "dimensions": {"service": "demo"}}


@pytest.mark.parametrize("time_value", ["invalid-time", {}])
def test_log_time_parsing_failure_falls_back_to_now(time_value: Any) -> None:
    record = {"event_time": time_value, "message": "original log"}
    with mock.patch("monitor_web.grafana.resources.log.arrow.now", return_value=arrow.get(1791877449)):
        timestamp = LogQueryResource.get_time(record, "event_time")

    assert timestamp == 1791877449
    assert record == {"message": "original log"}


@pytest.mark.parametrize("fallback_field", ["time", "_time", "dtEventTimeStamp", "@timestamp"])
def test_log_time_missing_configured_field_falls_back_to_common_time_field(fallback_field: str) -> None:
    record = {fallback_field: 1791877020128, "message": "original log"}
    with mock.patch("monitor_web.grafana.resources.log.arrow.now", return_value=arrow.get(1791877449)):
        timestamp = LogQueryResource.get_time(
            record, "dtEventTimeStamp" if fallback_field != "dtEventTimeStamp" else "ts"
        )

    assert timestamp == 1791877020
    assert record == {"message": "original log"}


def test_log_time_skips_empty_fallback_field_and_prefers_meta_fallback_time() -> None:
    record_with_empty = {"time": "", "_time": 1791877020128, "message": "ok"}
    assert LogQueryResource.get_time(record_with_empty, "dtEventTimeStamp") == 1791877020
    assert record_with_empty == {"time": "", "message": "ok"}

    record_with_meta = {"custom_ts": 1791877020128, "time": "elapsed-12ms", "message": "ok"}
    assert LogQueryResource.get_time(record_with_meta, "dtEventTimeStamp", fallback_time=1791877020128) == 1791877020
    assert record_with_meta == {"custom_ts": 1791877020128, "time": "elapsed-12ms", "message": "ok"}


@pytest.mark.parametrize("bad_value", [None, "", "invalid-time", True])
def test_log_time_invalid_configured_field_falls_back_to_meta_time(bad_value: Any) -> None:
    record = {"time": bad_value, "message": "old event"}
    with mock.patch("monitor_web.grafana.resources.log.arrow.now", return_value=arrow.get(1791877449)):
        timestamp = LogQueryResource.get_time(record, "time", fallback_time=1791877020128)

    assert timestamp == 1791877020
    assert record == {"message": "old event"}


def test_log_time_skips_unparseable_fallback_field_and_preserves_it() -> None:
    record = {"time": "elapsed-12ms", "@timestamp": "2026-10-13T07:37:00Z", "message": "ok"}
    with mock.patch("monitor_web.grafana.resources.log.arrow.now", return_value=arrow.get(1791877449)):
        timestamp = LogQueryResource.get_time(record, "dtEventTimeStamp", fallback_time="not-a-time")

    assert timestamp == 1791877020
    assert record == {"time": "elapsed-12ms", "message": "ok"}


def test_log_time_missing_all_time_fields_falls_back_to_now_without_key_error() -> None:
    record = {"message": "no timestamp"}
    with mock.patch("monitor_web.grafana.resources.log.arrow.now", return_value=arrow.get(1791877449)):
        timestamp = LogQueryResource.get_time(record, "dtEventTimeStamp")

    assert timestamp == 1791877449
    assert record == {"message": "no timestamp"}


def test_bk_log_search_perform_request_handles_mismatched_time_field(mocker) -> None:
    mocker.patch("monitor_web.grafana.resources.log.get_request_tenant_id", return_value="system")
    mocker.patch("bkmonitor.data_source.data_source.bk_biz_id_to_bk_tenant_id", return_value="system")
    mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_bk_tenant_id", return_value="system")
    mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_space_uid", return_value="bkcc__2")
    mocker.patch("bkmonitor.data_source.data_source.LogSearchLogDataSource.switch_unify_query", return_value=True)
    mocker.patch(
        "monitor_web.grafana.resources.log.resource.strategies.get_index_set_list",
        return_value={"metric_list": [{"extend_fields": {"time_field": "dtEventTimeStamp"}}]},
    )
    mocker.patch(
        "bkmonitor.data_source.unify_query.query.api.unify_query.query_raw",
        return_value={
            "list": [
                {
                    "__index": "demo_event_index",
                    "_time": 1791877020128,
                    "time": 1791877020128,
                    "event_name": "disk_full",
                    "dimensions.service": "demo-svc-1",
                }
            ]
        },
    )
    mocker.patch(
        "bkmonitor.data_source.unify_query.query.UnifyQuery.query_reference",
        return_value=[{"_result_": 1}],
    )

    serializer = LogQueryResource.RequestSerializer(
        data={
            "bk_biz_id": 2,
            "data_source_label": "bk_log_search",
            "data_type_label": "log",
            "index_set_id": "101",
            "result_table_id": "102,103",
            "query_string": "event_name:disk_full",
            "start_time": 1791876000,
            "end_time": 1791877200,
            "limit": 20,
        }
    )
    serializer.is_valid(raise_exception=True)

    result = LogQueryResource().perform_request(serializer.validated_data)

    assert result["result"] is True
    assert result["meta"]["total"] == 1
    assert len(result["data"]) == 1
    assert result["data"][0]["time"] == 1791877020
    assert "disk_full" in result["data"][0]["event.content"]

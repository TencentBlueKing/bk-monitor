import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from django.utils import timezone

from bkmonitor.utils.alert_drilling import (
    ClusteringType,
    build_log_search_condition,
    build_log_search_url,
    get_alert_dimensions,
    get_log_clustering_filter_dict,
    get_log_clustering_info,
)
from bkmonitor.utils.event_related_info import get_clustering_log
from monitor_adapter.home.alert_redirect import generate_log_search_url


def test_get_alert_dimensions_handles_missing_origin_alarm() -> None:
    assert get_alert_dimensions(SimpleNamespace(origin_alarm=None)) == {}


def test_notification_log_url_preserves_keyword_addition_and_time_window(settings, mocker) -> None:
    settings.BKLOGSEARCH_HOST = "https://logs.example/"
    keyword = 'message: "错误 & timeout"'
    redirect_info = SimpleNamespace(
        alert=SimpleNamespace(first_anomaly_time=3600, event=SimpleNamespace(bk_biz_id=2)),
        query_config={
            "data_source_label": "bk_log_search",
            "data_type_label": "log",
            "index_set_id": 7,
            "query_string": keyword,
        },
        dimensions={"service": "api+worker"},
    )
    mocker.patch("monitor_adapter.home.alert_redirect._get_alert_redirect_info", return_value=redirect_info)
    with timezone.override("UTC"):
        url = generate_log_search_url(bk_biz_id=1, collect_id="test-action")

    assert url.startswith("https://logs.example/#/retrieve/7?")
    assert parse_qs(urlsplit(urlsplit(url).fragment).query) == {
        "bizId": ["2"],
        "addition": [json.dumps([{"field": "service", "operator": "=", "value": ["api+worker"]}])],
        "start_time": ["1970-01-01 00:55:00"],
        "end_time": ["1970-01-01 01:55:00"],
        "keyword": [keyword],
    }


def test_build_log_search_url_supports_ui_index_filters(settings) -> None:
    settings.BKLOGSEARCH_HOST = "https://logs.example/"
    addition = [{"field": "signature", "operator": "=", "value": ["code=10001"]}]

    url = build_log_search_url(
        bk_biz_id=3, index_set_id=8, start_time=0, end_time=60, keyword="", addition=addition, search_mode="ui"
    )

    params = parse_qs(urlsplit(urlsplit(url).fragment).query, keep_blank_values=True)
    assert params["search_mode"] == ["ui"]
    assert params["keyword"] == [""]
    assert json.loads(params["addition"][0]) == addition


def _clustering_alert(agg_dimension, agg_condition, dimensions):
    query_config = {
        "data_source_label": "bk_log_search",
        "data_type_label": "log",
        "agg_dimension": agg_dimension,
        "agg_condition": agg_condition,
    }
    return SimpleNamespace(
        id="1",
        strategy={"items": [{"query_configs": [query_config]}]},
        origin_alarm={"data": {"dimensions": dimensions}},
        event=SimpleNamespace(bk_biz_id=2),
    )


@pytest.mark.parametrize("clustering_type", [ClusteringType.COUNT, ClusteringType.NEW_CLASS])
def test_get_log_clustering_filter_dict_uses_signature_for_signature_strategy(clustering_type) -> None:
    alert = _clustering_alert(
        ["signature"],
        [{"key": "signature", "method": "exists", "value": [""]}],
        {"signature": "abc"},
    )

    assert get_log_clustering_filter_dict(alert, clustering_type) == {"signature": ["abc"]}


def test_get_log_clustering_filter_dict_keeps_dist_field_for_legacy_strategy() -> None:
    alert = _clustering_alert(
        ["signature", "service"],
        [{"key": "__dist_05", "method": "neq", "value": [""]}],
        {"signature": "abc", "service": "api"},
    )

    assert get_log_clustering_filter_dict(alert, ClusteringType.NEW_CLASS) == {"__dist_09": ["abc"]}


def test_get_clustering_log_uses_signature_dimension_without_pattern_level() -> None:
    alert = _clustering_alert(["signature"], [], {})
    log_data_source = MagicMock(time_field="dtEventTimeStamp")
    record = {"log": "hello", "signature": "abc", "__log_signature": "abc", "__log_cluster_publish_revision": 3}
    uq = MagicMock()
    uq.query_log.return_value = ([record], 1)
    search_pattern = MagicMock(return_value=[{"pattern": "hello #NUMBER#", "owners": [], "remark": []}])

    with (
        patch("bkmonitor.utils.event_related_info.load_data_source") as load_data_source,
        patch("bkmonitor.utils.event_related_info.UnifyQuery", return_value=uq),
        patch(
            "bkmonitor.utils.event_related_info.api",
            new=SimpleNamespace(log_search=SimpleNamespace(search_pattern=search_pattern)),
        ),
    ):
        load_data_source.return_value.init_by_query_config.return_value = log_data_source
        content = get_clustering_log(alert, "1", 0, 60, {"signature": ["abc"]}, ["signature"], {"signature": "abc"})

    agg_condition = load_data_source.return_value.init_by_query_config.call_args.args[0]["agg_condition"]
    assert agg_condition == [{"key": "signature", "method": "eq", "value": ["abc"]}]
    pattern_params = search_pattern.call_args.args[0]
    assert "pattern_level" not in pattern_params
    assert pattern_params["addition"] == [{"field": "signature", "operator": "=", "value": "abc"}]
    record = json.loads(content)
    assert record["pattern"] == "hello #NUMBER#"
    assert not {"signature", "__log_signature", "__log_cluster_publish_revision"} & record.keys()


def test_get_clustering_log_skips_empty_dimension_values() -> None:
    alert = _clustering_alert(["signature", "server_cluster", "ServiceName"], [], {"signature": "abc"})
    log_data_source = MagicMock(time_field="dtEventTimeStamp")
    uq = MagicMock()
    uq.query_log.return_value = ([{"log": "hello", "signature": "abc"}], 1)
    search_pattern = MagicMock(return_value=[{"pattern": "hello", "owners": [], "remark": []}])

    with (
        patch("bkmonitor.utils.event_related_info.load_data_source") as load_data_source,
        patch("bkmonitor.utils.event_related_info.UnifyQuery", return_value=uq),
        patch(
            "bkmonitor.utils.event_related_info.api",
            new=SimpleNamespace(log_search=SimpleNamespace(search_pattern=search_pattern)),
        ),
    ):
        load_data_source.return_value.init_by_query_config.return_value = log_data_source
        content = get_clustering_log(
            alert,
            "1",
            0,
            60,
            {"signature": ["abc"]},
            ["signature"],
            {"signature": "abc", "server_cluster": "b", "ServiceName": "", "missing": None},
        )

    expected_filters = [
        {"field": "signature", "operator": "=", "value": "abc"},
        {"field": "server_cluster", "operator": "=", "value": "b"},
    ]
    agg_condition = load_data_source.return_value.init_by_query_config.call_args.args[0]["agg_condition"]
    assert agg_condition == [
        {"key": "signature", "method": "eq", "value": ["abc"]},
        {"key": "server_cluster", "method": "eq", "value": ["b"]},
    ]
    assert search_pattern.call_args.args[0]["addition"] == expected_filters
    record = json.loads(content)
    link_params = parse_qs(urlsplit(urlsplit(record["bklog_link"]).fragment).query)
    assert json.loads(link_params["addition"][0]) == expected_filters


def test_build_log_search_condition_merge_keyword_with_filters() -> None:
    result = build_log_search_condition(
        query_config={
            "query_string": 'message: "failed"',
            "agg_condition": [
                {"key": "level", "method": "neq", "value": ["debug"], "condition": "and"},
                {"key": "content", "method": "include", "value": ["timeout"], "condition": "and"},
            ],
        },
        dimensions={"service": "api"},
        is_merge2keyword=True,
    )

    assert result["keyword"] == (
        '(message: "failed") AND (service: "api" AND NOT level: "debug" AND content: *timeout*)'
    )
    assert result["addition"] == []


def test_build_log_search_condition_keep_ui_mode_without_effective_keyword() -> None:
    query_config = {
        "agg_condition": [{"key": "level", "method": "eq", "value": ["error"], "condition": "and"}],
    }

    empty_keyword_result = build_log_search_condition(
        query_config={**query_config, "query_string": ""},
        dimensions={},
        is_merge2keyword=True,
    )
    wildcard_keyword_result = build_log_search_condition(
        query_config={**query_config, "query_string": " * "},
        dimensions={},
        is_merge2keyword=True,
    )

    expected_addition = [{"field": "level", "operator": "=", "value": ["error"]}]
    assert empty_keyword_result == {"addition": expected_addition, "keyword": ""}
    assert wildcard_keyword_result == {"addition": expected_addition, "keyword": " * "}


def test_build_log_search_condition_skips_empty_dimension_values() -> None:
    result = build_log_search_condition(
        query_config={"query_string": 'message: "failed"'},
        dimensions={"service": "api", "ServiceName": "", "missing": None},
        is_merge2keyword=True,
    )

    assert result == {
        "addition": [],
        "keyword": '(message: "failed") AND (service: "api")',
    }


def test_build_log_search_condition_keeps_separate_filters_by_default() -> None:
    result = build_log_search_condition(
        query_config={
            "query_string": 'message: "failed"',
            "agg_condition": [{"key": "level", "method": "eq", "value": ["error"], "condition": "and"}],
        },
        dimensions={},
    )

    assert result == {
        "addition": [{"field": "level", "operator": "=", "value": ["error"]}],
        "keyword": 'message: "failed"',
    }


def test_build_log_search_condition_merge_scalar_values_and_skip_empty_values() -> None:
    result = build_log_search_condition(
        query_config={
            "query_string": 'message: "failed"',
            "agg_condition": [
                {"key": "level", "method": "eq", "value": "error", "condition": "and"},
                {"key": "status_code", "method": "eq", "value": 500, "condition": "and"},
                {"key": "service", "method": "eq", "value": [], "condition": "and"},
            ],
        },
        dimensions={},
        is_merge2keyword=True,
    )

    assert result == {
        "addition": [],
        "keyword": '(message: "failed") AND (level: "error" AND status_code: 500)',
    }


def test_get_log_clustering_info_returns_empty_strings_without_clustering_label() -> None:
    assert get_log_clustering_info({}) == ("", "")

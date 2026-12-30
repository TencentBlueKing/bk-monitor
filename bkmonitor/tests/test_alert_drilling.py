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
from bkmonitor.utils.event_related_info import (
    _clustering_conditions,
    get_alert_info_for_log_clustering_count,
    get_clustering_log,
)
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


@pytest.mark.parametrize(
    ("clustering_type", "label", "dimensions", "has_signature_route", "expected"),
    [
        (
            ClusteringType.COUNT,
            "LogClustering/Count/15",
            {"sensitivity": "__dist_05", "signature": "abc", "service": "api"},
            True,
            {"signature": ["abc"]},
        ),
        (
            ClusteringType.COUNT,
            "LogClustering/Count/15",
            {"__dist_05": "abc", "service": "api"},
            True,
            {"signature": ["abc"]},
        ),
        (
            ClusteringType.COUNT,
            "LogClustering/Count/15",
            {"sensitivity": "__dist_05", "signature": "abc", "service": "api"},
            False,
            {"__dist_05": ["abc"]},
        ),
        (
            ClusteringType.NEW_CLASS,
            "LogClustering/NewClass/15",
            {"sensitivity": "__dist_09", "signature": "abc", "service": "api"},
            True,
            {"signature": ["abc"]},
        ),
        (
            ClusteringType.NEW_CLASS,
            "LogClustering/NewClass/15",
            {"sensitivity": "__dist_09", "signature": "abc", "service": "api"},
            False,
            {"__dist_09": ["abc"]},
        ),
    ],
)
def test_get_log_clustering_filter_dict_adapts_legacy_bkdata_strategy_to_signature_route(
    clustering_type, label, dimensions, has_signature_route, expected, mocker
) -> None:
    query_config = {
        "data_source_label": "bk_data",
        "data_type_label": "time_series",
        "agg_dimension": list(dimensions),
        "agg_condition": [{"key": "sensitivity", "method": "eq", "value": ["__dist_05"]}],
    }
    alert = SimpleNamespace(
        id="1",
        strategy={"labels": [label], "items": [{"query_configs": [query_config]}]},
        origin_alarm={"data": {"dimensions": dimensions}},
        event=SimpleNamespace(bk_biz_id=2),
    )
    route_check = mocker.patch(
        "bkmonitor.utils.alert_drilling.has_signature_clustered_route",
        return_value=has_signature_route,
    )

    assert get_log_clustering_filter_dict(alert, clustering_type) == expected
    route_check.assert_called_once_with("15")


def test_get_log_clustering_filter_dict_adapts_new_class_query_dimensions_to_signature_route(mocker) -> None:
    query_config = {
        "data_source_label": "bk_data",
        "data_type_label": "time_series",
        "agg_dimension": ["sensitivity", "service"],
        "agg_condition": [{"key": "sensitivity", "method": "eq", "value": ["__dist_09"]}],
    }
    alert = SimpleNamespace(
        id="1",
        strategy={"labels": ["LogClustering/NewClass/15"], "items": [{"query_configs": [query_config]}]},
        origin_alarm={"data": {"dimensions": {"sensitivity": "__dist_09", "service": "api"}}},
        event=SimpleNamespace(bk_biz_id=2),
    )
    mocker.patch("bkmonitor.utils.alert_drilling.has_signature_clustered_route", return_value=True)
    mocker.patch(
        "bkmonitor.utils.alert_drilling.load_data_source"
    ).return_value.init_by_query_config.return_value = MagicMock()
    uq = mocker.patch("bkmonitor.utils.alert_drilling.UnifyQuery")
    uq.return_value.query_dimensions.return_value = ["abc", "def"]

    assert get_log_clustering_filter_dict(alert, ClusteringType.NEW_CLASS, 0, 60) == {"signature": ["abc", "def"]}


def test_get_alert_info_for_log_clustering_count_queries_signature_on_migrated_route(mocker) -> None:
    dimensions = {"sensitivity": "__dist_05", "signature": "abc", "service": "api", "cluster": "b"}
    query_config = {
        "data_source_label": "bk_data",
        "data_type_label": "time_series",
        "agg_interval": 60,
        "agg_dimension": ["sensitivity", "signature", "service", "cluster"],
        "agg_condition": [{"key": "sensitivity", "method": "eq", "value": ["__dist_05"]}],
    }
    alert = SimpleNamespace(
        id="1",
        begin_time=3600,
        latest_time=3660,
        strategy={"labels": ["LogClustering/Count/15"], "items": [{"query_configs": [query_config]}]},
        origin_alarm={"data": {"dimensions": dimensions}},
        event=SimpleNamespace(bk_biz_id=2),
    )
    mocker.patch("bkmonitor.utils.alert_drilling.has_signature_clustered_route", return_value=True)
    mocker.patch("bkmonitor.data_source.data_source.bk_biz_id_to_bk_tenant_id", return_value="default")
    mocker.patch("bkmonitor.data_source.data_source.has_log_clustered_route", return_value=True)
    uq = mocker.patch("bkmonitor.utils.event_related_info.UnifyQuery")
    uq.return_value.query_log.return_value = (
        [{"log": "hello", "signature": "abc", "__log_signature": "abc", "__log_cluster_publish_revision": 2}],
        1,
    )
    search_pattern = MagicMock(
        return_value=[{"group": ["api", "b"], "pattern": "hello #NUMBER#", "owners": ["owner"], "remark": []}]
    )
    mocker.patch(
        "bkmonitor.utils.event_related_info.api",
        SimpleNamespace(log_search=SimpleNamespace(search_pattern=search_pattern)),
    )

    content = get_alert_info_for_log_clustering_count(alert, "15")

    source = uq.call_args.kwargs["data_sources"][0]
    assert source._get_unify_query_table() == "bklog_index_set_15_clustered"
    assert source._get_conditions() == {
        "field_list": [
            {"field_name": "signature", "op": "eq", "value": ["abc"]},
            {"field_name": "service", "op": "eq", "value": ["api"]},
            {"field_name": "cluster", "op": "eq", "value": ["b"]},
        ],
        "condition_list": ["and", "and"],
    }
    pattern_params = search_pattern.call_args.args[0]
    assert "pattern_level" not in pattern_params
    assert pattern_params["addition"] == [
        {"field": "signature", "operator": "=", "value": "abc"},
        {"field": "service", "operator": "=", "value": "api"},
        {"field": "cluster", "operator": "=", "value": "b"},
    ]
    record = json.loads(content)
    assert record["log"] == "hello"
    assert record["pattern"] == "hello #NUMBER#"
    assert record["owners"] == "owner"
    assert not {"signature", "__log_signature", "__log_cluster_publish_revision"} & record.keys()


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


@pytest.mark.parametrize("sample", ["nested value", ""])
def test_group_clustering_notification_uses_child_sample(sample):
    alert = _clustering_alert(["signature"], [], {})
    alert.event.bk_biz_id = -2
    alert.strategy["labels"] = ["LogClustering/Count/1", "LogClustering/Group/1"]
    patterns = [{"pattern": "p", "owners": [], "remark": [], "origin_log": sample}] if sample else []
    with (
        patch("bkmonitor.utils.event_related_info.load_data_source"),
        patch("bkmonitor.utils.event_related_info.UnifyQuery") as uq,
        patch("bkmonitor.utils.event_related_info.api", new=MagicMock()) as api,
    ):
        uq.return_value.query_log.return_value = ([{"log": "unrelated"}], 1)
        api.log_search.search_pattern.return_value = patterns
        content = get_clustering_log(alert, "1", 0, 60, {"signature": ["s"]}, ["signature"], {"signature": "s"})
    params = api.log_search.search_pattern.call_args.args[0]
    assert params["include_origin_log"] is True
    assert params["bk_biz_id"] == -2
    assert "bizId" not in params
    assert "bizId=-2" in json.loads(content)["bklog_link"]
    assert json.loads(content)["log"] == sample


@pytest.mark.parametrize(
    ("dimension", "sample", "operator"),
    [
        ("", {}, "does not exists"),
        ("", {"service": {"name": None}}, "does not exists"),
        (None, {"service": {"name": ""}}, "="),
        ("", {"service.name": ""}, "="),
    ],
)
def test_clustering_empty_dimension_uses_latest_sample(dimension, sample, operator, mocker) -> None:
    dimensions = {"signature": "abc", "service.name": dimension, "cluster": "a"}
    alert = _clustering_alert(list(dimensions), [], dimensions)
    mocker.patch("bkmonitor.data_source.data_source.bk_biz_id_to_bk_tenant_id", return_value="default")
    mocker.patch("bkmonitor.data_source.data_source.has_log_clustered_route", return_value=True)
    uq = mocker.patch("bkmonitor.utils.event_related_info.UnifyQuery")
    uq.return_value.query_log.return_value = ([{"log": "hello", **sample}], 1)
    search_pattern = MagicMock(return_value=[])
    mocker.patch(
        "bkmonitor.utils.event_related_info.api",
        SimpleNamespace(log_search=SimpleNamespace(search_pattern=search_pattern)),
    )

    content = get_clustering_log(alert, "1", 0, 60, {"signature": ["abc"]}, list(dimensions), dimensions)

    source = uq.call_args.kwargs["data_sources"][0]
    signature = {"field_name": "signature", "op": "eq", "value": ["abc"]}
    cluster = {"field_name": "cluster", "op": "eq", "value": ["a"]}
    assert source._get_conditions() == {
        "field_list": [
            signature,
            cluster,
            {"field_name": "service.name", "op": "eq", "value": [""]},
            signature,
            cluster,
            {"field_name": "service.name", "op": "nexisted", "value": [""]},
        ],
        "condition_list": ["and", "and", "or", "and", "and"],
    }
    uq.return_value.query_log.assert_called_once_with(0, 60000, limit=1)
    record = json.loads(content)
    assert record["log"] == "hello"
    assert "pattern" not in record
    params = parse_qs(urlsplit(urlsplit(record["bklog_link"]).fragment).query)
    addition = [
        {"field": "signature", "operator": "=", "value": "abc"},
        {"field": "service.name", "operator": operator, "value": [""]},
        {"field": "cluster", "operator": "=", "value": "a"},
    ]
    assert json.loads(params["addition"][0]) == addition
    assert search_pattern.call_args.args[0]["addition"] == addition


def test_clustering_empty_dimension_without_sample_skips_empty_addition(mocker) -> None:
    dimensions = {
        "signature": "abc",
        "server_cluster": "b",
        "ServiceName": "",
        "missing": None,
        "code": 0,
        "active": False,
    }
    alert = _clustering_alert(list(dimensions), [], dimensions)
    log_data_source = MagicMock(time_field="dtEventTimeStamp")
    uq = MagicMock()
    uq.query_log.return_value = ([], 0)
    search_pattern = MagicMock(return_value=[{"pattern": "hello", "owners": [], "remark": []}])

    mocker.patch(
        "bkmonitor.utils.event_related_info.load_data_source"
    ).return_value.init_by_query_config.return_value = log_data_source
    mocker.patch("bkmonitor.utils.event_related_info.UnifyQuery", return_value=uq)
    mocker.patch(
        "bkmonitor.utils.event_related_info.api",
        SimpleNamespace(log_search=SimpleNamespace(search_pattern=search_pattern)),
    )

    content = get_clustering_log(alert, "1", 0, 60, {"signature": ["abc"]}, ["signature"], dimensions)

    expected_filters = [
        {"field": "signature", "operator": "=", "value": "abc"},
        {"field": "server_cluster", "operator": "=", "value": "b"},
        {"field": "code", "operator": "=", "value": ["0"]},
        {"field": "active", "operator": "=", "value": ["False"]},
    ]
    record = json.loads(content)
    link_params = parse_qs(urlsplit(urlsplit(record["bklog_link"]).fragment).query)
    assert json.loads(link_params["addition"][0]) == expected_filters
    assert search_pattern.call_args.args[0]["addition"] == expected_filters


def test_clustering_legacy_pattern_uses_sample_signature_and_missing_field(mocker) -> None:
    dimensions = {"sensitivity": "__dist_09", "service": "", "cluster": "a"}
    alert = _clustering_alert(list(dimensions), [], dimensions)
    mocker.patch("bkmonitor.data_source.data_source.bk_biz_id_to_bk_tenant_id", return_value="default")
    uq = mocker.patch("bkmonitor.utils.event_related_info.UnifyQuery")
    uq.return_value.query_log.return_value = ([{"log": "hello", "__dist_09": "def"}], 1)
    search_pattern = MagicMock(return_value=[{"pattern": "hello", "owners": ["owner"], "remark": []}])
    mocker.patch(
        "bkmonitor.utils.event_related_info.api",
        SimpleNamespace(log_search=SimpleNamespace(search_pattern=search_pattern)),
    )

    content = get_clustering_log(alert, "1", 0, 60, {"__dist_09": ["abc", "def"]}, list(dimensions), dimensions)

    record = json.loads(content)
    assert "__dist_09" not in record
    assert record["owners"] == "owner"
    params = parse_qs(urlsplit(urlsplit(record["bklog_link"]).fragment).query)
    addition = json.loads(params["addition"][0])
    assert addition == [
        {"field": "__dist_09", "operator": "=", "value": "abc,def"},
        {"field": "service", "operator": "does not exists", "value": [""]},
        {"field": "cluster", "operator": "=", "value": "a"},
    ]
    pattern = search_pattern.call_args.args[0]
    assert pattern["pattern_level"] == "09"
    assert pattern["group_by"] == ["service", "cluster"]
    assert pattern["addition"] == [{"field": "__dist_09", "operator": "=", "value": "def"}, *addition[1:]]


def test_clustering_conditions_keep_all_filters_for_mixed_empty_dimensions() -> None:
    dimensions = {"service": "", "zone": None, "code": 0, "active": False}
    conditions = _clustering_conditions("__dist_09", ["abc", "def"], dimensions)

    assert len(conditions) == 20
    for i, methods in enumerate([("eq", "eq"), ("eq", "nexists"), ("nexists", "eq"), ("nexists", "nexists")]):
        branch = conditions[i * 5 : (i + 1) * 5]
        signature = {"key": "__dist_09", "method": "eq", "value": ["abc", "def"]}
        if i:
            signature["condition"] = "or"
        assert branch == [
            signature,
            {"key": "code", "method": "eq", "value": [0]},
            {"key": "active", "method": "eq", "value": [False]},
            {"key": "service", "method": methods[0], "value": [""]},
            {"key": "zone", "method": methods[1], "value": [""]},
        ]


def test_clustering_conditions_fallback_to_non_empty_filters_when_too_many_empty_dimensions() -> None:
    dimensions = {"cluster": "a", "code": 0, **{f"label{i}": "" for i in range(4)}}
    conditions = _clustering_conditions("signature", ["abc"], dimensions)
    assert conditions == [
        {"key": "signature", "method": "eq", "value": ["abc"]},
        {"key": "cluster", "method": "eq", "value": ["a"]},
        {"key": "code", "method": "eq", "value": [0]},
    ]


def test_clustering_fallback_discards_mismatched_sample_from_other_group(mocker) -> None:
    dimensions = {"signature": "abc", "cluster": "a", **{f"label{i}": "" for i in range(4)}}
    alert = _clustering_alert(list(dimensions), [], dimensions)
    log_data_source = MagicMock(time_field="dtEventTimeStamp")
    uq = MagicMock()
    uq.query_log.return_value = ([{"log": "other-group-log", "signature": "abc", "label0": "non-empty"}], 1)
    search_pattern = MagicMock(return_value=[])

    mocker.patch(
        "bkmonitor.utils.event_related_info.load_data_source"
    ).return_value.init_by_query_config.return_value = log_data_source
    mocker.patch("bkmonitor.utils.event_related_info.UnifyQuery", return_value=uq)
    mocker.patch(
        "bkmonitor.utils.event_related_info.api",
        SimpleNamespace(log_search=SimpleNamespace(search_pattern=search_pattern)),
    )

    content = get_clustering_log(alert, "1", 0, 60, {"signature": ["abc"]}, list(dimensions), dimensions)

    expected_addition = [
        {"field": "signature", "operator": "=", "value": "abc"},
        {"field": "cluster", "operator": "=", "value": "a"},
    ]
    record = json.loads(content)
    assert "log" not in record
    link_params = parse_qs(urlsplit(urlsplit(record["bklog_link"]).fragment).query)
    assert json.loads(link_params["addition"][0]) == expected_addition
    assert search_pattern.call_args.args[0]["addition"] == expected_addition


def test_clustering_fallback_keeps_matching_sample_and_restores_addition(mocker) -> None:
    dimensions = {"signature": "abc", "cluster": "a", **{f"label{i}": "" for i in range(4)}}
    alert = _clustering_alert(list(dimensions), [], dimensions)
    log_data_source = MagicMock(time_field="dtEventTimeStamp")
    uq = MagicMock()
    uq.query_log.return_value = ([{"log": "empty-group-log", "signature": "abc", "label1": ""}], 1)
    search_pattern = MagicMock(return_value=[])

    mocker.patch(
        "bkmonitor.utils.event_related_info.load_data_source"
    ).return_value.init_by_query_config.return_value = log_data_source
    mocker.patch("bkmonitor.utils.event_related_info.UnifyQuery", return_value=uq)
    mocker.patch(
        "bkmonitor.utils.event_related_info.api",
        SimpleNamespace(log_search=SimpleNamespace(search_pattern=search_pattern)),
    )

    content = get_clustering_log(alert, "1", 0, 60, {"signature": ["abc"]}, ["signature"], dimensions)

    expected_addition = [
        {"field": "signature", "operator": "=", "value": "abc"},
        {"field": "cluster", "operator": "=", "value": "a"},
        {"field": "label0", "operator": "does not exists", "value": [""]},
        {"field": "label1", "operator": "=", "value": [""]},
        {"field": "label2", "operator": "does not exists", "value": [""]},
        {"field": "label3", "operator": "does not exists", "value": [""]},
    ]
    record = json.loads(content)
    assert record["log"] == "empty-group-log"
    link_params = parse_qs(urlsplit(urlsplit(record["bklog_link"]).fragment).query)
    assert json.loads(link_params["addition"][0]) == expected_addition
    assert search_pattern.call_args.args[0]["addition"] == expected_addition


@pytest.mark.parametrize("is_group", [False, True])
@pytest.mark.parametrize("reverse_order", [False, True])
@pytest.mark.parametrize(
    ("group_by", "dimensions", "matching_group", "other_group"),
    [
        (
            ["signature", "cluster", "service"],
            {"signature": "abc", "cluster": "a", "service": ""},
            ["a", ""],
            ["a", "api"],
        ),
        (["signature", "service"], {"signature": "abc", "service": ""}, [], ["api"]),
    ],
)
def test_clustering_search_pattern_matches_target_group_regardless_of_order(
    is_group, reverse_order, group_by, dimensions, matching_group, other_group, mocker
) -> None:
    alert = _clustering_alert(group_by, [], dimensions)
    if is_group:
        alert.strategy["labels"] = ["LogClustering/Group/1"]
    log_data_source = MagicMock(time_field="dtEventTimeStamp")
    uq = MagicMock()
    uq.query_log.return_value = ([], 0)
    patterns = [
        {
            "group": other_group,
            "pattern": "other pattern",
            "origin_log": "other log",
            "owners": ["other"],
            "remark": [],
        },
        {
            "group": matching_group,
            "pattern": "target pattern",
            "origin_log": "target log",
            "owners": ["target"],
            "remark": [],
        },
    ]
    if reverse_order:
        patterns.reverse()
    search_pattern = MagicMock(return_value=patterns)

    mocker.patch(
        "bkmonitor.utils.event_related_info.load_data_source"
    ).return_value.init_by_query_config.return_value = log_data_source
    mocker.patch("bkmonitor.utils.event_related_info.UnifyQuery", return_value=uq)
    mocker.patch(
        "bkmonitor.utils.event_related_info.api",
        SimpleNamespace(log_search=SimpleNamespace(search_pattern=search_pattern)),
    )

    content = get_clustering_log(alert, "1", 0, 60, {"signature": ["abc"]}, group_by, dimensions)

    record = json.loads(content)
    assert record["pattern"] == "target pattern"
    assert record["owners"] == "target"
    if is_group:
        assert record["log"] == "target log"
    else:
        assert "log" not in record


def test_clustering_search_pattern_skips_unmatched_group_without_dropping_record(mocker) -> None:
    dimensions = {"signature": "abc", "cluster": "a", "service": ""}
    alert = _clustering_alert(list(dimensions), [], dimensions)
    log_data_source = MagicMock(time_field="dtEventTimeStamp")
    uq = MagicMock()
    uq.query_log.return_value = ([], 0)
    search_pattern = MagicMock(
        return_value=[{"group": ["a", "api"], "pattern": "other pattern", "owners": ["other"], "remark": []}]
    )

    mocker.patch(
        "bkmonitor.utils.event_related_info.load_data_source"
    ).return_value.init_by_query_config.return_value = log_data_source
    mocker.patch("bkmonitor.utils.event_related_info.UnifyQuery", return_value=uq)
    mocker.patch(
        "bkmonitor.utils.event_related_info.api",
        SimpleNamespace(log_search=SimpleNamespace(search_pattern=search_pattern)),
    )

    content = get_clustering_log(alert, "1", 0, 60, {"signature": ["abc"]}, list(dimensions), dimensions)

    record = json.loads(content)
    assert "bklog_link" in record
    assert "pattern" not in record
    assert "owners" not in record


@pytest.mark.parametrize(
    ("service", "expected_pattern", "expected_owner"),
    [
        ("api", "api pattern", "api-owner"),
        ("api|prod", "pipe pattern", "pipe-owner"),
    ],
)
def test_clustering_search_pattern_handles_pipe_in_dimension_value(
    service, expected_pattern, expected_owner, mocker
) -> None:
    dimensions = {"signature": "abc", "service": service}
    alert = _clustering_alert(list(dimensions), [], dimensions)
    log_data_source = MagicMock(time_field="dtEventTimeStamp")
    uq = MagicMock()
    uq.query_log.return_value = ([{"log": "hello", "signature": "abc", "service": service}], 1)
    # 日志平台会将单维度值 "api|prod" 按 "|" 切分成 ["api", "prod"]。
    search_pattern = MagicMock(
        return_value=[
            {"group": ["api"], "pattern": "api pattern", "owners": ["api-owner"], "remark": []},
            {"group": ["api", "prod"], "pattern": "pipe pattern", "owners": ["pipe-owner"], "remark": []},
        ]
    )

    mocker.patch(
        "bkmonitor.utils.event_related_info.load_data_source"
    ).return_value.init_by_query_config.return_value = log_data_source
    mocker.patch("bkmonitor.utils.event_related_info.UnifyQuery", return_value=uq)
    mocker.patch(
        "bkmonitor.utils.event_related_info.api",
        SimpleNamespace(log_search=SimpleNamespace(search_pattern=search_pattern)),
    )

    content = get_clustering_log(alert, "1", 0, 60, {"signature": ["abc"]}, list(dimensions), dimensions)

    record = json.loads(content)
    assert record["pattern"] == expected_pattern
    assert record["owners"] == expected_owner


def test_clustering_search_pattern_keeps_only_pattern_on_ambiguous_pipe_collision(mocker) -> None:
    dimensions = {"signature": "abc", "a": "x|y", "b": "z"}
    alert = _clustering_alert(list(dimensions), [], dimensions)
    log_data_source = MagicMock(time_field="dtEventTimeStamp")
    uq = MagicMock()
    uq.query_log.return_value = ([], 0)
    search_pattern = MagicMock(
        return_value=[
            {"group": ["x", "y", "z"], "pattern": "shared pattern", "owners": ["owner1"], "remark": []},
            {"group": ["x", "y", "z"], "pattern": "shared pattern", "owners": ["owner2"], "remark": []},
        ]
    )

    mocker.patch(
        "bkmonitor.utils.event_related_info.load_data_source"
    ).return_value.init_by_query_config.return_value = log_data_source
    mocker.patch("bkmonitor.utils.event_related_info.UnifyQuery", return_value=uq)
    mocker.patch(
        "bkmonitor.utils.event_related_info.api",
        SimpleNamespace(log_search=SimpleNamespace(search_pattern=search_pattern)),
    )

    content = get_clustering_log(alert, "1", 0, 60, {"signature": ["abc"]}, list(dimensions), dimensions)

    record = json.loads(content)
    assert record["pattern"] == "shared pattern"
    assert "owners" not in record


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
        dimensions={
            "service": "api",
            "ServiceName": "",
            "missing": None,
            "empty_list": [],
            "blank_list": ["", None],
            "mixed_list": ["worker", ""],
            "code": 0,
            "active": False,
        },
        is_merge2keyword=True,
    )

    assert result == {
        "addition": [],
        "keyword": (
            '(message: "failed") AND (service: "api" AND mixed_list: "worker" AND code: 0 AND active: "false")'
        ),
    }

    separate_result = build_log_search_condition(
        query_config={"query_string": 'message: "failed"'},
        dimensions={"service": "api", "ServiceName": "", "missing": None, "empty_list": []},
        is_merge2keyword=False,
    )
    assert separate_result == {
        "addition": [{"field": "service", "operator": "=", "value": ["api"]}],
        "keyword": 'message: "failed"',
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

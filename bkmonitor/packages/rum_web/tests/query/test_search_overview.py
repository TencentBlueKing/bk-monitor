"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import datetime
from types import SimpleNamespace

import pytest

from bkmonitor.data_source.utils.apm import LevelTarget, TraceDatasourceTarget
from core.drf_resource.exceptions import CustomException
from rum_web.handlers.level.factory import RumLevelHandlerFactory
from rum_web.query.resources import (
    RumGenerateQueryStringResource,
    RumRecordsResource,
    RumTimeSeriesResource,
    RumTotalResource,
)


REQUEST = {"bk_biz_id": 2, "app_name": "test", "start_time": 1785999600, "end_time": 1786000200}
FILTERS = [{"key": "attributes.span_type", "operator": "equal", "value": ["resource", "error"]}]
UUID4 = "c8790a23-1ed7-4bfc-9fbb-e34107939767"
TRACE_ID = "0123456789abcdef" * 2
TRACE_EXPRESSION = f'(trace_id:"{TRACE_ID}" OR links.trace_id:"{TRACE_ID}")'


@pytest.mark.parametrize(
    "mode,precomputed", [("span", False), ("view", False), ("session", False), ("view", True), ("session", True)]
)
@pytest.mark.parametrize("count", [0, 12345])
def test_overview_uses_list_scope_and_storage_count(mocker, mode, precomputed, count):
    target = TraceDatasourceTarget.build(
        bk_biz_id=2,
        app_name="test",
        table_id="bk_rum.test.span",
        retention=3,
        levels=[LevelTarget(mode, [f"bk_rum.test.{mode}"])] if precomputed else [],
    )
    handler = RumLevelHandlerFactory.create(mode, [target])
    execute = mocker.patch("bkmonitor.data_source.unify_query.builder.QueryHelper.query", return_value=[])
    start, end = REQUEST["start_time"], REQUEST["end_time"]
    assert handler.list_records(start, end, filters=FILTERS, query_string="status.code:2") == []
    list_config = execute.call_args.kwargs["query_body"]["query_configs"][0]
    execute.reset_mock()
    execute.return_value = [{"_result_": count}]
    assert handler.total(start, end, FILTERS, "status.code:2") == {"total": count}
    execute.assert_called_once()
    total_config = execute.call_args.kwargs["query_body"]["query_configs"][0]

    graph = mocker.patch(
        "rum_web.handlers.level.base.resource.grafana.graph_unify_query", return_value={"series": [], "metrics": []}
    )
    group_by = ["attributes.span_type"] if mode == "span" else []
    assert handler.time_series(start, end, 30, group_by, FILTERS, "status.code:2") == {
        "series": [],
        "metrics": [],
        "query_config": {"interval": 30},
    }
    graph.assert_called_once()
    request = graph.call_args.args[0]
    trend_config = request["query_configs"][0]
    field, method = ("_index", "count") if mode == "span" else (f"attributes.{mode}.id", "distinct")
    for config in (total_config, trend_config):
        assert config["table"] == list_config["table"]
        assert config["filter_dict"] == list_config["filter_dict"]
        assert config["query_string"] == list_config["query_string"] == "status.code:2"
        assert config["time_field"] == list_config["time_field"] == ("start_time" if precomputed else "end_time")
        assert config["metrics"] == [{"field": field, "method": method, "alias": "a"}]
    assert trend_config["group_by"] == (["attributes.span_type"] if mode == "span" else [])
    assert trend_config["interval"] == 30
    assert request["start_time"] == start and request["end_time"] == end
    assert request["null_as_zero"] is True and request["time_alignment"] is False


@pytest.mark.parametrize(
    "mode,precomputed,query_string,id_fields",
    [
        ("span", False, UUID4, ("attributes.view.id", "attributes.session.id")),
        ("view", False, UUID4, ("attributes.view.id", "attributes.session.id")),
        ("view", True, UUID4, ("attributes.view.id", "attributes.session.id")),
        ("session", False, UUID4, ("attributes.session.id",)),
        ("session", True, UUID4, ("attributes.session.id",)),
        ("view", True, "view-1785999600000-", ("attributes.view.id",)),
        ("view", False, "session-1785999600000-abc", ("attributes.session.id",)),
        ("session", False, "view-1785999600000-abc", ()),
        ("span", False, " 0123456789abcdef ", ("span_id",)),
        ("view", False, "0123456789abcdef", ()),
        ("view", True, TRACE_ID, ()),
        ("session", False, TRACE_ID, ()),
        ("span", False, '"checkout"', ()),
        ("view", True, 'attributes.view.id:"x" OR span_name:"checkout"', ()),
    ],
)
def test_overview_uses_retention_for_bare_ids(mocker, mode, precomputed, query_string, id_fields):
    start, end = REQUEST["start_time"], REQUEST["end_time"]
    clock = mocker.patch("bkmonitor.data_source.utils.query.datetime", wraps=datetime)
    clock.datetime.now.return_value = datetime.datetime.fromtimestamp(end, tz=datetime.timezone.utc)
    target = TraceDatasourceTarget.build(
        bk_biz_id=2,
        app_name="test",
        table_id="bk_rum.test.span",
        retention=3,
        levels=[LevelTarget(mode, [f"bk_rum.test.{mode}"])] if precomputed else [],
    )
    handler = RumLevelHandlerFactory.create(mode, [target])
    execute = mocker.patch("bkmonitor.data_source.unify_query.builder.QueryHelper.query", return_value=[])
    graph = mocker.patch.object(handler, "_query_graph", return_value={"series": []})

    handler.list_records(start, end, query_string=query_string)
    execute.return_value = [{"_result_": 0}]
    handler.total(start, end, query_string=query_string)
    handler.time_series(start, end, 30, [], query_string=query_string)

    list_request, total_request = [call.kwargs["query_body"] for call in execute.call_args_list]
    trend_request = graph.call_args.args[0]
    if id_fields:
        terms = " OR ".join(f'{field}:"{query_string.strip()}"' for field in id_fields)
        expected_query = f"({terms})" if len(id_fields) > 1 else terms
        expected_start = (end - 3 * 86400) * 1000
        expected_end = (end + handler.query.TIME_PADDING) * 1000
    else:
        expected_query = query_string
        expected_start, expected_end = start * 1000, end * 1000

    for request in (list_request, total_request, trend_request):
        assert request["query_configs"][0]["query_string"] == expected_query
        assert (request["start_time"], request["end_time"]) == (expected_start, expected_end)
        # An older record within retention is covered only by the expanded window.
        assert (request["start_time"] <= (start - 86400) * 1000 < request["end_time"]) is bool(id_fields)


@pytest.fixture
def application(mocker):
    return mocker.patch(
        "rum_web.query.resources._get_application",
        return_value=SimpleNamespace(
            bk_biz_id=2, app_name="test", span_result_table_id="bk_rum.test.span", retention_days=3
        ),
    )


@pytest.mark.parametrize("mode", ["span", "view", "session"])
def test_full_text_preserves_field_filters_and_query_grouping(mocker, application, mode):
    execute = mocker.patch("bkmonitor.data_source.unify_query.builder.QueryHelper.query", return_value=[])
    field = {"key": "attributes.user.id", "operator": "equal", "value": ["u1"]}
    request = {**REQUEST, "mode": mode, "filters": [field]}
    assert RumRecordsResource().request(request) == {"list": []}
    original = execute.call_args.kwargs["query_body"]["query_configs"][0]

    request["filters"] = [
        {"key": "*", "operator": "like", "value": ["alpha", "beta"]},
        field,
        {"key": "*", "operator": "include", "value": ["gamma"]},
        {"key": "*", "operator": "like", "value": []},
    ]
    request["query_string"] = "x:1 OR y:2"
    assert RumRecordsResource().request(request) == {"list": []}
    config = execute.call_args.kwargs["query_body"]["query_configs"][0]
    assert config["filter_dict"] == original["filter_dict"]
    assert config["query_string"] == "(x:1 OR y:2) AND (*alpha* OR *beta*) AND *gamma*"
    assert RumGenerateQueryStringResource().request(request) == (
        '(*alpha* OR *beta*) AND attributes.user.id: "u1" AND *gamma*'
    )


@pytest.mark.parametrize(
    "operator,values,expected",
    [
        ("include", ['a[id="b"]:nth-child(1) > c\\'], r"*a\[id\=\"b\"\]\:nth\-child\(1\)\ \>\ c\\*"),
        ("not_like", ["a OR b", "*?"], r"(*a\ OR\ b* OR *\*\?*)"),
        ("equal", [True, 123], "(*true* OR *123*)"),
        ("contains match phrase", ["0123456789abcdef"], "*0123456789abcdef*"),
        ("like", [TRACE_ID], TRACE_EXPRESSION),
        ("like", [f" {TRACE_ID.upper()} ", "checkout"], f"({TRACE_EXPRESSION} OR *checkout*)"),
        ("like", [TRACE_ID + "x"], f"*{TRACE_ID}x*"),
        ("like", [f"trace_id:{TRACE_ID}"], rf"*trace_id\:{TRACE_ID}*"),
        ("like", [f'"{TRACE_ID}"'], rf"*\"{TRACE_ID}\"*"),
        ("like", ["div > " * 16 + "span"], "*" + r"div\ \>\ " * 16 + "span*"),
        ("like", ["/items?q=a&n=1"], r"*\/items\?q\=a&n\=1*"),
        ("like", [""], '""'),
    ],
)
def test_full_text_search_and_copy_use_same_patterns(mocker, application, operator, values, expected):
    execute = mocker.patch(
        "bkmonitor.data_source.unify_query.builder.QueryHelper.query", return_value=[{"_result_": 0}]
    )
    filters = [{"key": "*", "operator": operator, "value": values}]
    request = {**REQUEST, "filters": filters, "query_string": "*"}
    assert RumTotalResource().request(request) == {"total": 0}
    assert execute.call_args.kwargs["query_body"]["query_configs"][0]["query_string"] == expected
    assert RumGenerateQueryStringResource().request(request) == expected

    assert RumTotalResource().request({**REQUEST, "query_string": expected}) == {"total": 0}
    assert execute.call_args.kwargs["query_body"]["query_configs"][0]["query_string"] == expected


@pytest.mark.parametrize(
    "query_string,expected",
    [
        ("checkout", "*checkout*"),
        ("ERROR", "*ERROR*"),
        ("页面 加载", r"*页面\ 加载*"),
        ("404", "404"),
        (TRACE_ID, TRACE_EXPRESSION),
        (f" {TRACE_ID.upper()} ", TRACE_EXPRESSION),
        (f'trace_id:"{TRACE_ID}"', f'trace_id:"{TRACE_ID}"'),
        (f"trace_id: {TRACE_ID}", f"trace_id: {TRACE_ID}"),
        (f'links.trace_id:"{TRACE_ID}"', f'links.trace_id:"{TRACE_ID}"'),
        (f'"{TRACE_ID}"', f'"{TRACE_ID}"'),
        ('span_id:"0123456789abcdef"', 'span_id:"0123456789abcdef"'),
        ('"foo&amp;bar"', '"foo&amp;bar"'),
        ("checkout OR login", "checkout OR login"),
        ("span_name:checkout", "span_name:checkout"),
        ("checkout*", "checkout*"),
        ('"checkout"', '"checkout"'),
    ],
)
def test_query_string_only_expands_plain_keywords(mocker, application, query_string, expected):
    execute = mocker.patch("bkmonitor.data_source.unify_query.builder.QueryHelper.query", return_value=[])
    RumRecordsResource().request({**REQUEST, "query_string": query_string})
    assert execute.call_args.kwargs["query_body"]["query_configs"][0]["query_string"] == expected


@pytest.mark.parametrize("mode", ["span", "view", "session"])
def test_trace_id_full_text_respects_mode_and_time_range(mocker, mode):
    target = TraceDatasourceTarget.build(bk_biz_id=2, app_name="test", table_id="bk_rum.test.span")
    handler = RumLevelHandlerFactory.create(mode, [target])
    execute = mocker.patch("bkmonitor.data_source.unify_query.builder.QueryHelper.query", return_value=[])
    graph = mocker.patch.object(handler, "_query_graph", return_value={"series": []})
    start, end = REQUEST["start_time"], REQUEST["end_time"]
    filters = [{"key": "*", "operator": "like", "value": [TRACE_ID]}]
    expected = TRACE_EXPRESSION if mode == "span" else f"*{TRACE_ID}*"
    assert handler.generate_query_string(filters) == expected

    handler.list_records(start, end, filters=filters)
    execute.return_value = [{"_result_": 0}]
    handler.total(start, end, filters=filters)
    handler.time_series(start, end, 30, [], filters=filters)

    requests = [call.kwargs["query_body"] for call in execute.call_args_list]
    for request in [*requests, graph.call_args.args[0]]:
        assert request["query_configs"][0]["query_string"] == expected
        assert (request["start_time"], request["end_time"]) == (start * 1000, end * 1000)


@pytest.mark.parametrize("mode,group_by", [("span", ["attributes.span_type"]), ("view", []), ("session", [])])
@pytest.mark.parametrize("interval,expected_interval", [(None, 300), ("auto", 300), (30, 30)])
def test_time_series_response_and_defaults(mocker, application, mode, group_by, interval, expected_interval):
    graph = mocker.patch(
        "rum_web.handlers.level.base.resource.grafana.graph_unify_query",
        return_value={
            "metrics": [],
            "series": [
                {
                    "target": "count",
                    "dimensions": {"attributes.span_type": "resource"} if mode == "span" else {},
                    "datapoints": [[2, 1785999600000], [0, 1785999660000]],
                }
            ],
        },
    )
    request = {**REQUEST, "mode": mode, "end_time": REQUEST["start_time"] + 10 * 3600}
    if interval is not None:
        request["interval"] = interval
    result = RumTimeSeriesResource().request(request)
    assert result == {**graph.return_value, "query_config": {"interval": expected_interval}}
    assert result["series"][0]["target"] == "count"
    config = graph.call_args.args[0]["query_configs"][0]
    assert config["interval"] == expected_interval
    assert config["group_by"] == group_by
    application.assert_called_once_with(2, "test")


def test_total_request_defaults_and_error_propagation(mocker, application):
    execute = mocker.patch(
        "bkmonitor.data_source.unify_query.builder.QueryHelper.query", return_value=[{"_result_": 4}]
    )
    assert RumTotalResource().request(REQUEST) == {"total": 4}
    application.assert_called_once_with(2, "test")
    execute.side_effect = RuntimeError("query failed")
    with pytest.raises(RuntimeError, match="query failed"):
        RumTotalResource().request(REQUEST)


@pytest.mark.parametrize("resource", [RumTotalResource, RumTimeSeriesResource])
@pytest.mark.parametrize("overrides", [{"mode": "invalid"}, {"start_time": None}, {"end_time": None}])
def test_overview_validates_search_parameters(resource, overrides):
    with pytest.raises(CustomException):
        resource().request({**REQUEST, **overrides})


@pytest.mark.parametrize("interval", [0, -1, 1.5])
def test_time_series_rejects_invalid_interval(interval):
    with pytest.raises(CustomException):
        RumTimeSeriesResource().request({**REQUEST, "interval": interval})

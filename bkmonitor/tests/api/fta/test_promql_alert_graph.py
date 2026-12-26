"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import pytest

from fta_web.alert.promql import can_push_down_alert_labels, get_alert_graph_filter, is_single_series_promql


QUEUE_WAIT_RATIO = (
    'sum(rate(queue_wait_time_sum{module="file"}[1m])) by (instance,name)'
    '/sum(rate(queue_wait_time_count{module="file"}[1m])) by (instance,name)'
)
SINGLE_SERIES_TOTAL = 'sum(increase(request_errors_total{cluster="c1"}[2m]))'


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        (SINGLE_SERIES_TOTAL, True),
        ("sum by () (metric)", True),
        ("sum(rate(a[5m])) / sum(rate(b[5m])) * 100", True),
        ("round(avg(metric), 0.1) > 0", True),
        ("-quantile(0.9, metric)", True),
        ("sum(metric) or vector(0)", True),
        ("metric", False),
        ("rate(metric[5m])", False),
        ("sum by (pod)(metric)", False),
        ("sum without () (metric)", False),
        ("sum(a) / b", False),
        ("topk(1, metric)", False),
        ('count_values("value", sum(metric))', False),
        ('label_replace(sum(metric), "dst", "x", "", "")', False),
        ("sum_over_time(sum(metric)[5m:1m])", False),
        ("unsupported_extension(sum(metric))", False),
    ],
)
def test_single_series(expression, expected):
    assert is_single_series_promql(expression) is expected


@pytest.mark.parametrize(
    ("expression", "labels", "expected"),
    [
        ('metric{pod=~"api.*"} offset 1m', {"pod": "api1"}, True),
        ("(metric @ 123)", {"pod": "api1"}, True),
        ("sum by (pod)(rate(metric[5m])) > 0", {"pod": "api1"}, True),
        ("100 * sum without(instance)(metric)", {"pod": "api1"}, True),
        ("sum by (pod)(sum without(pod)(metric))", {"pod": "api1"}, True),
        ("sum(metric)", {"pod": "api1"}, True),
        ('sum by (pod)(label_join(m, "pod", ".", "a", "b"))', {"pod": "api1"}, False),
        ("topk(1, metric)", {"pod": "api1"}, False),
        ("topk by (cluster)(1, metric)", {"cluster": "east"}, True),
        ("topk by (cluster)(1, metric)", {"cluster": "east", "pod": "api1"}, False),
        ("bottomk without (pod)(1, metric)", {"cluster": "east"}, True),
        ("bottomk without (pod)(1, metric)", {"pod": "api1"}, False),
        ("bottomk by (pod)(scalar(n), metric)", {"pod": "api1"}, False),
        ('label_replace(metric, "dst", "$1", "pod", "(.*)")', {"pod": "api1"}, True),
        ('label_replace(metric, "dst", "$1", "pod", "(.*)")', {"dst": "api1"}, False),
        ('label_join(metric, "dst", ".", "pod", "ns")', {"dst": "api1"}, False),
        ('label_replace(metric, ("dst"), "$1", "pod", "(.*)")', {"pod": "api1"}, True),
        ("a + on(pod) group_left(version) b", {"pod": "api1"}, True),
        ("a unless b", {"pod": "api1"}, True),
        ("rate(metric[5m:1m])", {"pod": "api1"}, True),
        ("absent(metric)", {"pod": "api1"}, False),
        ("unsupported_extension(metric)", {"pod": "api1"}, True),
        ('{job="test"}', {"pod": "api1"}, True),
        ("metric", {"pod": ""}, False),
        ("metric", {"__name__": "metric"}, False),
        ("metric", {}, False),
        (QUEUE_WAIT_RATIO, {"instance": "host1", "name": "queue1"}, True),
        ("a / sum by (cluster)(b)", {"pod": "api1"}, True),
        ('a / label_replace(b, "pod", "$1", "src", "(.*)")', {"pod": "api1"}, False),
        ("a unless on(job) b", {"pod": "api1"}, False),
        ("a / ignoring(zone) b", {"pod": "api1"}, True),
        ("a / ignoring(pod) b", {"pod": "api1"}, False),
        ("a * on(pod) group_left(version) b", {"version": "v2"}, False),
        ("a * on(job) group_right b", {"pod": "api1"}, False),
        ("a / scalar(b)", {"pod": "api1"}, False),
        ("a / scalar(vector(2))", {"pod": "api1"}, True),
        ('count_values by (pod)("pod", m)', {"pod": "2"}, False),
        ('label_replace(m, ("pod"), "$1", "src", "(.*)")', {"pod": "api1"}, False),
    ],
)
def test_push_down(expression, labels, expected):
    assert can_push_down_alert_labels(expression, labels) is expected


@pytest.mark.parametrize("from_panel", [False, True])
@pytest.mark.parametrize(
    ("expr", "dimensions", "safe"),
    [
        (QUEUE_WAIT_RATIO, {"instance": "host1", "name": "queue1"}, True),
        # 两个 pod 的值随 time() 交叉，告警所在 pod 只在部分时刻排名第一。
        (
            'topk(1, (up{pod="a"} * 0 + time()) or (up{pod="b"} * 0 + (240 - time())))',
            {"pod": "a"},
            False,
        ),
        ('label_replace(m,"display","$1","version","(.*)")', {"version": "v2"}, True),
        ('label_replace(m,"version","$1","release","(.*)")', {"version": "v2"}, False),
    ],
)
def test_alert_graph_only_queries_when_labels_can_be_pushed_down(mocker, from_panel, expr, dimensions, safe):
    from bkmonitor.documents import AlertDocument
    from fta_web.alert.resources import AlertGraphQueryResource

    query = {
        "data_source_label": "prometheus",
        "data_type_label": "time_series",
        "promql": expr,
        "agg_interval": 60,
        "metric_id": "prometheus.m",
    }
    origin = {"data": {"dimension_fields": list(dimensions), "dimensions": dimensions, "value": 2}}
    snapshot = {"origin_alarm": origin, "strategy": {"items": [{"query_configs": [query], "algorithms": []}]}}
    alert = AlertDocument(extra_info=snapshot, first_anomaly_time=120, event={"bk_biz_id": 2, "extra_info": snapshot})
    mocker.patch.object(AlertDocument, "get", return_value=alert)
    graph = mocker.patch(
        "fta_web.alert.resources.resource.grafana.graph_unify_query",
        return_value={"series": [{"dimensions": dimensions, "datapoints": [[2, 120000]], "metric_field": "_result_"}]},
    )
    params = {"id": 42, "bk_biz_id": 2, "start_time": 60, "end_time": 180}
    if from_panel:
        params["query_configs"] = [{**query, "promql": expr.replace("$1", "null"), "filter_dict": dict(dimensions)}]
    result = AlertGraphQueryResource().perform_request(params)
    if not safe:
        graph.assert_not_called()
        assert result["series"] == []
        return
    sent = graph.call_args.args[0]["query_configs"][0]
    assert sent["promql"] == expr
    assert sent["filter_dict"] == dimensions
    assert [row["dimensions"] for row in result["series"]] == [dimensions]
    assert result["series"][0]["markPoints"] == [[2, 120000]]


@pytest.mark.parametrize("from_panel", [False, True])
@pytest.mark.parametrize(("expr", "safe"), [(SINGLE_SERIES_TOTAL, True), ("rate(m[1m])", False)])
def test_dimensionless_alert_graph_queries_snapshot_without_filter(mocker, from_panel, expr, safe):
    from bkmonitor.documents import AlertDocument
    from fta_web.alert.resources import AlertGraphQueryResource

    query = {
        "data_source_label": "prometheus",
        "data_type_label": "time_series",
        "promql": expr,
        "agg_interval": 60,
        "metric_id": expr,
    }
    origin = {"data": {"dimension_fields": [], "dimensions": {}, "value": 2}}
    snapshot = {"origin_alarm": origin, "strategy": {"items": [{"query_configs": [query], "algorithms": []}]}}
    alert = AlertDocument(extra_info=snapshot, first_anomaly_time=120, event={"bk_biz_id": 2, "extra_info": snapshot})
    mocker.patch.object(AlertDocument, "get", return_value=alert)
    graph = mocker.patch(
        "fta_web.alert.resources.resource.grafana.graph_unify_query",
        return_value={"series": [{"dimensions": {}, "datapoints": [[2, 120000]], "metric_field": "_result_"}]},
    )
    params = {"id": 42, "bk_biz_id": 2, "start_time": 60, "end_time": 180}
    if from_panel:
        # 旧面板的 PromQL 可能已被前端改写，查询仍以策略快照为准。
        params["query_configs"] = [{**query, "promql": "sum(other)", "filter_dict": {}}]
    result = AlertGraphQueryResource().perform_request(params)
    if not safe:
        graph.assert_not_called()
        assert result["series"] == []
        return
    sent = graph.call_args.args[0]["query_configs"][0]
    assert sent["promql"] == expr
    assert sent["filter_dict"] == {}
    assert result["series"][0]["markPoints"] == [[2, 120000]]


@pytest.mark.parametrize("include_trace", [None, False, True])
def test_non_promql_graph_keeps_filters_and_series(mocker, include_trace):
    from bkmonitor.documents import AlertDocument
    from fta_web.alert.resources import AlertGraphQueryResource

    config = {"data_source_label": "bk_monitor", "data_type_label": "time_series", "filter_dict": {"pod": "p"}}
    alert = AlertDocument(extra_info={"strategy": {"items": [{"query_configs": [config]}]}}, first_anomaly_time=120)
    mocker.patch.object(AlertDocument, "get", return_value=alert)
    graph = mocker.patch("fta_web.alert.resources.resource.grafana.graph_unify_query", return_value={"series": []})
    trace = mocker.patch("fta_web.alert.resources.resource.grafana.graph_trace_query", return_value={"series": []})
    params = {"id": 42, "bk_biz_id": 2, "start_time": 60, "end_time": 180, "query_configs": [config]}
    if include_trace is not None:
        params["include_trace"] = include_trace
    params["expression"] = "a"
    serializer = AlertGraphQueryResource.RequestSerializer(data=params)
    serializer.is_valid(raise_exception=True)
    result = AlertGraphQueryResource().perform_request(serializer.validated_data)
    assert trace.call_count == int(include_trace is not False)
    assert "include_trace" not in graph.call_args.args[0]
    assert graph.call_args.args[0]["query_configs"][0]["filter_dict"] == {"pod": "p"}
    assert result["series"] == []


@pytest.mark.parametrize(
    ("fields", "expression", "expected"),
    [
        (["pod", "version"], "sum by (pod, version)(metric)", {"pod": "p", "version": "v2"}),
        (["pod", "missing"], "metric", None),
        (["pod", "__NO_DATA_DIMENSION__"], "metric", None),
        ([], "metric", None),
        ([], SINGLE_SERIES_TOTAL, {}),
        (None, SINGLE_SERIES_TOTAL, {}),
        (["bk_task_index_1"], SINGLE_SERIES_TOTAL, {}),
        ([], "sum by (pod)(metric)", None),
        (["__NO_DATA_DIMENSION__"], "sum(metric)", None),
        (["pod", "version"], "topk by (pod)(1, metric)", None),
        (["pod", "version"], "bottomk(1, metric)", None),
    ],
)
def test_alert_detail_visibility(mocker, fields, expression, expected):
    from bkmonitor.documents import AlertDocument
    from fta_web.alert.resources import AlertDetailResource

    config = {"data_source_label": "prometheus", "promql": expression}
    origin = {"data": {"dimension_fields": fields, "dimensions": {"pod": "p"}}}
    alert = AlertDocument(
        extra_info={"strategy": {"items": [{"query_configs": [config]}]}},
        event={
            "bk_biz_id": 2,
            "target_type": "HOST",
            "extra_info": {"origin_alarm": origin},
            "tags": [{"key": "version", "value": "v2"}],
        },
    )
    assert get_alert_graph_filter(alert) == expected
    mocker.patch.object(AlertDocument, "get", return_value=alert)
    mocker.patch("fta_web.alert.resources.AIOPSManager.get_graph_panel", return_value={"targets": []})
    mocker.patch.object(AlertDetailResource, "get_relation_info", return_value="")
    mocker.patch(
        "fta_web.alert.resources.AlertQueryHandler.clean_document", return_value={"plugin_id": "test", "dimensions": []}
    )
    mocker.patch("fta_web.alert.resources.PluginTranslator.translate", return_value={"test": "test"})
    mocker.patch("fta_web.alert.resources.resource.alert.alert_related_info", return_value={})
    result = AlertDetailResource().perform_request({"id": "42", "bk_biz_id": 2})
    assert result["hide_graph"] is (expected is None)

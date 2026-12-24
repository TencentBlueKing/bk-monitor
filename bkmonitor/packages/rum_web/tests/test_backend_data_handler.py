"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2026 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from types import SimpleNamespace
from unittest import mock

from rum_web.handlers.backend_data_handler import RumBackendHandler


def build_handler():
    app = SimpleNamespace(
        app_name="example",
        bk_biz_id=2,
        metric_result_table_id="2_bkrum_metric_example.__default__",
        span_result_table_id="2_bkrum.rum_example",
    )
    return RumBackendHandler(app=app)


def test_data_view_uses_view_count():
    panels = build_handler().get_data_view_config()

    assert len(panels) == 2
    for panel in panels:
        metrics = panel["targets"][0]["data"]["query_configs"][0]["metrics"]
        assert metrics == [{"field": "view_count", "method": "SUM", "alias": "A"}]


def test_data_count_queries_view_count():
    handler = build_handler()
    response = {"series": [{"datapoints": [[2, 1], [3, 2]]}]}

    with mock.patch(
        "rum_web.handlers.backend_data_handler.resource.grafana.graph_unify_query", return_value=response
    ) as query:
        assert handler.get_data_count(1, 2) == 5

    query_config = query.call_args.args[0]["query_configs"][0]
    assert query_config["metrics"] == [{"field": "view_count", "method": "SUM", "alias": "A"}]


def test_no_data_strategy_uses_view_count():
    handler = build_handler()

    config = handler.get_no_data_strategy_config()

    expected_promql = (
        'sum(sum_over_time({__name__="custom:2_bkrum_metric_example.__default__:view_count"}[1m])) or vector(0)'
    )
    assert config["metric_field"] == "view_count"
    assert config["metric_id"] == expected_promql
    assert config["query_configs"][0]["promql"] == expected_promql

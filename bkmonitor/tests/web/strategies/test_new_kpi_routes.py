from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.conf import settings
from rest_framework.exceptions import ValidationError

from bkmonitor.models import AlgorithmModel, ItemModel, QueryConfigModel
from bkmonitor.strategy.new_strategy import Strategy
from constants.aiops import SDKDetectStatus
from constants.data_source import DataSourceLabel, DataTypeLabel


def make_query(**kwargs):
    return Mock(
        spec=["data_type_label", "data_source_label", "result_table_id", "agg_interval", *kwargs],
        data_type_label=DataTypeLabel.TIME_SERIES,
        data_source_label=DataSourceLabel.BK_MONITOR_COLLECTOR,
        result_table_id="test_metric",
        agg_interval=120,
        **kwargs,
    )


@pytest.mark.parametrize("query_routes", [
    [{"use_sdk": False}, {"use_sdk": True}],
    [{"use_sdk": True}, {"use_sdk": False}],
])
def test_serializer_rejects_mixed_sdk_routes_within_item(query_routes):
    with pytest.raises(ValidationError, match="不能混用"):
        Strategy.Serializer.validate_item_sdk_routes({
            "items": [{"query_configs": [{"intelligent_detect": route} for route in query_routes]}]
        })


def test_serializer_allows_independent_routes_across_items():
    Strategy.Serializer.validate_item_sdk_routes({
        "items": [
            {"query_configs": [{"intelligent_detect": {"use_sdk": False}}]},
            {"query_configs": [{"intelligent_detect": {"use_sdk": True}}]},
        ]
    })


@pytest.mark.parametrize("different_query_field", ["metric_field", "agg_condition"])
def test_serializer_rejects_legacy_flow_queries_sharing_result_table(different_query_field):
    first_query = {
        "data_type_label": DataTypeLabel.TIME_SERIES,
        "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
        "result_table_id": "synthetic_input",
        "metric_field": "cpu",
        "agg_condition": [],
        "intelligent_detect": {"use_sdk": False},
    }
    second_query = {**first_query, "metric_field": "memory", "agg_condition": [{"key": "host", "value": ["x"]}]}
    if different_query_field == "metric_field":
        second_query["agg_condition"] = first_query["agg_condition"]
    else:
        second_query["metric_field"] = first_query["metric_field"]
    attrs = {
        "items": [
            {
                "algorithms": [{"type": AlgorithmModel.AlgorithmChoices.IntelligentDetect}],
                "query_configs": [first_query, second_query],
            }
        ]
    }

    with pytest.raises(ValidationError, match="多个旧 Flow 查询不能使用同一结果表"):
        Strategy.Serializer.validate_legacy_flow_query_conflicts(attrs, explicit_only=True)

    assert first_query["intelligent_detect"] == {"use_sdk": False}
    assert second_query["intelligent_detect"] == {"use_sdk": False}


def test_serializer_rejects_same_table_legacy_flows_across_items():
    query = {
        "data_type_label": DataTypeLabel.TIME_SERIES,
        "data_source_label": DataSourceLabel.BK_DATA,
        "result_table_id": "synthetic_input",
        "intelligent_detect": {"use_sdk": False},
    }
    algorithm = {"type": AlgorithmModel.AlgorithmChoices.IntelligentDetect}
    attrs = {
        "items": [
            {"algorithms": [algorithm], "query_configs": [query]},
            {"algorithms": [algorithm], "query_configs": [{**query, "metric_field": "other"}]},
        ]
    }

    with pytest.raises(ValidationError, match="多个旧 Flow 查询不能使用同一结果表"):
        Strategy.Serializer.validate_legacy_flow_query_conflicts(attrs, explicit_only=True)


def test_serializer_defers_ambiguous_legacy_route_until_route_selection():
    attrs = {
        "items": [
            {
                "algorithms": [{"type": AlgorithmModel.AlgorithmChoices.IntelligentDetect}],
                "query_configs": [
                    {
                        "data_type_label": DataTypeLabel.TIME_SERIES,
                        "data_source_label": DataSourceLabel.BK_DATA,
                        "result_table_id": "synthetic_input",
                    },
                    {
                        "data_type_label": DataTypeLabel.TIME_SERIES,
                        "data_source_label": DataSourceLabel.BK_DATA,
                        "result_table_id": "synthetic_input",
                        "metric_field": "other_metric",
                    },
                ],
            }
        ]
    }

    Strategy.Serializer.validate_legacy_flow_query_conflicts(attrs, explicit_only=True)
    with pytest.raises(ValidationError, match="多个旧 Flow 查询不能使用同一结果表"):
        Strategy.Serializer.validate_legacy_flow_query_conflicts(attrs, explicit_only=False)


def test_serializer_allows_sdk_query_to_share_legacy_input_table():
    attrs = {
        "items": [
            {
                "algorithms": [{"type": AlgorithmModel.AlgorithmChoices.IntelligentDetect}],
                "query_configs": [{
                    "data_type_label": DataTypeLabel.TIME_SERIES,
                    "data_source_label": DataSourceLabel.BK_DATA,
                    "result_table_id": "synthetic_input",
                    "intelligent_detect": {"use_sdk": False},
                }],
            },
            {
                "algorithms": [{"type": AlgorithmModel.AlgorithmChoices.IntelligentDetect}],
                "query_configs": [{
                    "data_type_label": DataTypeLabel.TIME_SERIES,
                    "data_source_label": DataSourceLabel.BK_DATA,
                    "result_table_id": "synthetic_input",
                    "intelligent_detect": {"use_sdk": True},
                }],
            },
        ]
    }

    Strategy.Serializer.validate_legacy_flow_query_conflicts(attrs)


@pytest.mark.parametrize(
    "route",
    [
        None,
        {},
        {"use_sdk": False},
        {"use_sdk": True, "status": SDKDetectStatus.READY, "data_flow_id": 123},
    ],
)
@pytest.mark.parametrize("access_bk_data", [True, False])
def test_new_kpi_routes_prepare_history(monkeypatch, route, access_bk_data):
    monkeypatch.setattr(settings, "IS_ACCESS_BK_DATA", access_bk_data)
    choices = AlgorithmModel.AlgorithmChoices
    plan_config = {
        "plan_id": 5,
        "service_name": "custom",
        "args": {"$sensitivity": 4},
        "alert_level_mode": "manual",
        "enable_week_compare": True,
    }
    kpi = SimpleNamespace(
        id=0, level=2, type=choices.IntelligentDetect, config={**plan_config, "grey_to_bkfara": False}
    )
    first_algorithm = SimpleNamespace(id=0, type=choices.AbnormalCluster, config={})
    queries = [make_query() if route is None else make_query(intelligent_detect=route.copy()) for _ in range(2)]
    strategy = Strategy(bk_biz_id=1, name="new KPI", scenario="os")
    strategy.items = [
        SimpleNamespace(id=0, algorithms=[first_algorithm], query_configs=[], time_delay=0),
        SimpleNamespace(id=0, algorithms=[kpi], query_configs=queries, time_delay=0),
    ]

    new_queries = strategy._mark_new_kpi_routes()

    assert new_queries == set(queries)
    assert all(query.intelligent_detect["use_sdk"] is True for query in queries)
    assert kpi.config == {**plan_config, "grey_to_bkfara": True}
    assert first_algorithm.config == {}
    assert strategy.check_aiops_access(new_kpi_queries=new_queries) == (
        False,
        choices.AbnormalCluster if access_bk_data else "",
    )
    for query in queries:
        assert query.intelligent_detect == {"use_sdk": True, "status": SDKDetectStatus.PREPARING}
        assert query.agg_interval == 120


def test_edit_only_routes_new_kpi_items_and_checks_later_queries(monkeypatch):
    monkeypatch.setattr(settings, "IS_ACCESS_BK_DATA", True)
    monkeypatch.setattr(settings, "BK_DATA_PLAN_ID_INTELLIGENT_DETECTION", 87)
    choices = AlgorithmModel.AlgorithmChoices
    filter_items = Mock()
    filter_items.return_value.order_by.return_value.values_list.return_value = [10, 20]
    monkeypatch.setattr(ItemModel.objects, "filter", filter_items)
    filter_algorithms = Mock()
    filter_algorithms.return_value.order_by.return_value.values_list.return_value = [
        (10, 1, choices.IntelligentDetect),
        (20, 2, choices.Threshold),
    ]
    monkeypatch.setattr(AlgorithmModel.objects, "filter", filter_algorithms)
    legacy_query = make_query(intelligent_detect={"use_sdk": False, "data_flow_id": 123})
    later_sdk_query = make_query(intelligent_detect={"use_sdk": True})
    new_query = make_query(intelligent_detect={})
    legacy_kpi = SimpleNamespace(
        id=1, level=2, type=choices.IntelligentDetect, config={"plan_id": 23, "grey_to_bkfara": False}
    )
    new_kpi = SimpleNamespace(id=0, level=2, type=choices.IntelligentDetect, config={"plan_id": 5})
    strategy = Strategy(bk_biz_id=1, name="edited KPI", scenario="os", id=42)
    strategy.items = [
        SimpleNamespace(id=10, algorithms=[legacy_kpi], query_configs=[legacy_query, later_sdk_query], time_delay=0),
        SimpleNamespace(id=20, algorithms=[new_kpi], query_configs=[new_query], time_delay=0),
    ]

    new_queries = strategy._mark_new_kpi_routes()

    filter_algorithms.assert_called_once_with(strategy_id=42)
    assert new_queries == {new_query}
    assert strategy.check_aiops_access(new_kpi_queries=new_queries) == (True, choices.IntelligentDetect)
    assert legacy_kpi.config["grey_to_bkfara"] is False
    assert legacy_query.intelligent_detect == {"use_sdk": False, "data_flow_id": 123}
    assert later_sdk_query.intelligent_detect == {"use_sdk": True, "status": SDKDetectStatus.PREPARING}
    assert new_query.intelligent_detect == {"use_sdk": True, "status": SDKDetectStatus.PREPARING}
    assert new_kpi.config == {"plan_id": 5, "grey_to_bkfara": True}
    assert strategy.items[1].time_delay == 60

    access_query = Mock()
    monkeypatch.setattr(strategy, "access_algorithm_by_query_config", access_query)
    strategy.access_aiops()
    access_query.assert_called_once_with(legacy_query, legacy_kpi)


def test_mark_new_kpi_routes_uses_locked_previous_snapshot(monkeypatch):
    choices = AlgorithmModel.AlgorithmChoices
    persisted_algorithm = SimpleNamespace(id=7, type=choices.Threshold, config={})
    previous = SimpleNamespace(items=[SimpleNamespace(id=10, algorithms=[persisted_algorithm], query_configs=[])])
    existing_algorithm = SimpleNamespace(id=7, type=choices.Threshold, config={})
    new_kpi = SimpleNamespace(id=0, type=choices.IntelligentDetect, config={"plan_id": 5})
    query = make_query()
    item = SimpleNamespace(id=10, algorithms=[existing_algorithm, new_kpi], query_configs=[query], time_delay=0)
    strategy = Strategy(bk_biz_id=1, name="snapshot KPI", scenario="os", id=42)
    strategy.items = [item]
    monkeypatch.setattr(ItemModel.objects, "filter", Mock(side_effect=AssertionError("unexpected item query")))
    monkeypatch.setattr(AlgorithmModel.objects, "filter", Mock(side_effect=AssertionError("unexpected algorithm query")))

    assert strategy._mark_new_kpi_routes(previous, reuse_positionally=False) == {query}
    assert query.intelligent_detect == {"use_sdk": True, "status": SDKDetectStatus.PREPARING}
    assert item.time_delay == 60


@pytest.mark.parametrize("request_id", [0, 999, 11])
@pytest.mark.parametrize("stored_type", ["Threshold", "IntelligentDetect"])
def test_full_save_predicts_positional_identity(monkeypatch, request_id, stored_type):
    filter_items = Mock()
    filter_items.return_value.order_by.return_value.values_list.return_value = [10]
    monkeypatch.setattr(ItemModel.objects, "filter", filter_items)
    filter_algorithms = Mock()
    filter_algorithms.return_value.order_by.return_value.values_list.return_value = [(10, 11, stored_type)]
    monkeypatch.setattr(AlgorithmModel.objects, "filter", filter_algorithms)
    query = make_query(intelligent_detect={"use_sdk": False})
    kpi = SimpleNamespace(id=request_id, level=2, type="IntelligentDetect", config={"grey_to_bkfara": False})
    strategy = Strategy(bk_biz_id=1, name="positional KPI", scenario="os", id=42)
    strategy.items = [SimpleNamespace(id=0, algorithms=[kpi], query_configs=[query])]

    is_new = stored_type == "Threshold"
    assert strategy._mark_new_kpi_routes() == ({query} if is_new else set())
    assert kpi.config["grey_to_bkfara"] is is_new
    assert query.intelligent_detect["use_sdk"] is is_new


def test_r02_keeps_shared_legacy_flow_from_being_switched():
    query = make_query(intelligent_detect={"use_sdk": False, "data_flow_id": 123})
    old = SimpleNamespace(id=11, type="IntelligentDetect", config={"grey_to_bkfara": False})
    new = SimpleNamespace(id=0, type="IntelligentDetect", config={"grey_to_bkfara": False})
    previous = SimpleNamespace(items=[SimpleNamespace(id=10, algorithms=[old], query_configs=[query])])
    strategy = Strategy(bk_biz_id=1, name="shared KPI", scenario="os", id=42)
    strategy.items = [SimpleNamespace(id=10, algorithms=[old, new], query_configs=[query])]

    with pytest.raises(ValidationError, match=r"\[R02\]"):
        strategy._mark_new_kpi_routes(previous)

    assert new.config["grey_to_bkfara"] is False
    assert query.intelligent_detect == {"use_sdk": False, "data_flow_id": 123}


@pytest.mark.parametrize("route,expected", [
    ({"data_flow_id": 123}, {"data_flow_id": 123, "use_sdk": False}),
    ({"data_flow_id": 123, "use_sdk": True}, {"data_flow_id": 123, "use_sdk": True}),
])
def test_full_save_inherits_omitted_legacy_query_route(monkeypatch, route, expected):
    filter_algorithms = Mock()
    filter_algorithms.return_value.order_by.return_value.values_list.return_value = [
        (11, "IntelligentDetect", {"plan_id": 87})
    ]
    monkeypatch.setattr(AlgorithmModel.objects, "filter", filter_algorithms)
    filter_queries = Mock()
    filter_queries.return_value.order_by.return_value.values_list.return_value = [
        (12, DataSourceLabel.BK_MONITOR_COLLECTOR, DataTypeLabel.TIME_SERIES,
         {"result_table_id": "test_metric", "metric_field": "usage", "intelligent_detect": route})
    ]
    monkeypatch.setattr(QueryConfigModel.objects, "filter", filter_queries)
    query = make_query(id=12, metric_field="usage")
    strategy = Strategy(bk_biz_id=1, name="legacy KPI", scenario="os", id=42)

    algorithm = SimpleNamespace(id=11, type="IntelligentDetect", config={"plan_id": 87})
    strategy._inherit_legacy_kpi_routes(SimpleNamespace(algorithms=[algorithm], query_configs=[query]), 10)

    assert query.intelligent_detect == expected
    assert query.intelligent_detect is not route
    monkeypatch.setattr(settings, "BK_DATA_PLAN_ID_INTELLIGENT_DETECTION", 87)
    if not expected["use_sdk"]:
        strategy.check_aiops_query_config(query, "IntelligentDetect", 87)
        assert query.intelligent_detect == expected


def test_r02_rejects_a_new_shared_legacy_query():
    query = make_query(intelligent_detect={"use_sdk": False})
    legacy = SimpleNamespace(id=0, type="AbnormalCluster", config={"plan_id": 42})
    kpi = SimpleNamespace(id=0, type="IntelligentDetect", config={})
    strategy = Strategy(bk_biz_id=1, name="shared new KPI", scenario="os")
    strategy.items = [SimpleNamespace(id=0, algorithms=[legacy, kpi], query_configs=[query])]

    with pytest.raises(ValidationError, match=r"\[R02\]"):
        strategy._mark_new_kpi_routes()

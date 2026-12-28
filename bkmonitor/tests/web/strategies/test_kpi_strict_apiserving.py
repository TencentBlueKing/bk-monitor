from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.conf import settings
from django.db import connections
from django.test.utils import CaptureQueriesContext
from rest_framework.exceptions import ValidationError

from alarm_backends.core.cache.strategy import StrategyCacheManager
from alarm_backends.service.access.data.processor import AccessDataProcess
from bkmonitor.models.strategy import AlgorithmModel, ItemModel, QueryConfigModel, StrategyHistoryModel, StrategyModel
from bkmonitor.strategy.strict_kpi import BKFARA_RESOURCE, KPI_BKM
from bkmonitor.strategy.new_strategy import KPI_STRICT_LEGACY_ROUTE_KEY, Item, Strategy
from constants.aiops import SDKDetectStatus
from constants.data_source import DataSourceLabel, DataTypeLabel


@pytest.mark.parametrize("source", [DataSourceLabel.BK_DATA, DataSourceLabel.BK_MONITOR_COLLECTOR])
@pytest.mark.parametrize(
    ("strategy_id", "use_sdk", "grey_to_bkfara", "service_name", "expected_sdk"),
    [
        (1001, None, False, "default", True),
        (1001, None, True, "", True),
        (1001, None, True, "custom", True),
        (1001, False, False, "default", True),
        (1001, True, False, "default", True),
        (1002, None, False, "default", False),
        (0, None, False, "default", False),
    ],
)
def test_strict_kpi_save_preserves_service(
    monkeypatch, source, strategy_id, use_sdk, grey_to_bkfara, service_name, expected_sdk
):
    monkeypatch.setattr(settings, "IS_ACCESS_BK_DATA", True)
    monkeypatch.setattr(settings, "BK_DATA_PLAN_ID_INTELLIGENT_DETECTION", 87)
    monkeypatch.setattr(settings, "AIOPS_KPI_STRICT_SDK_STRATEGY_IDS", {"1001"})
    saved_route = {} if use_sdk is True else {"data_flow_id": 123}
    if use_sdk is not None:
        saved_route["use_sdk"] = use_sdk
    args = {"$alert_down": 1, "$alert_upward": 0, "$alert_slight_shake": 1, "$sensitivity": 4}
    algorithm = SimpleNamespace(
        type=AlgorithmModel.AlgorithmChoices.IntelligentDetect,
        config={"plan_id": 5, "args": args.copy(), "service_name": service_name, "grey_to_bkfara": grey_to_bkfara},
    )
    query = SimpleNamespace(
        data_type_label=DataTypeLabel.TIME_SERIES,
        data_source_label=source,
        result_table_id="synthetic_metric",
        intelligent_detect=saved_route.copy(),
    )
    item = SimpleNamespace(algorithms=[algorithm], query_configs=[query], time_delay=0)
    strategy = Strategy(bk_biz_id=1, name="synthetic strict KPI", scenario="os", id=strategy_id)
    strategy.items = [item]

    need_access, algorithm_type = strategy.check_aiops_access()

    assert algorithm_type == AlgorithmModel.AlgorithmChoices.IntelligentDetect
    assert algorithm.config == {
        "plan_id": 5,
        "args": args,
        "service_name": service_name,
        "grey_to_bkfara": grey_to_bkfara,
    }
    if expected_sdk:
        assert need_access is False
        expected_route = {"use_sdk": True, "status": SDKDetectStatus.PREPARING, "strict_mode": True}
        if "data_flow_id" in saved_route:
            expected_route[KPI_STRICT_LEGACY_ROUTE_KEY] = {
                "intelligent_detect": saved_route,
                "time_delay": 0,
                "service_name": service_name,
            }
        assert query.intelligent_detect == expected_route
        assert item.time_delay == 60
    else:
        assert need_access is True
        assert query.intelligent_detect == saved_route
        assert item.time_delay == 0


def test_strict_kpi_canary_restore_reuses_original_flow(monkeypatch):
    monkeypatch.setattr(settings, "IS_ACCESS_BK_DATA", True)
    monkeypatch.setattr(settings, "AIOPS_KPI_STRICT_SDK_STRATEGY_IDS", {"1001"})
    old_route = {"data_flow_id": 123, "result_table_id": "synthetic_legacy_output", "status": "running"}
    algorithm = SimpleNamespace(
        type=AlgorithmModel.AlgorithmChoices.IntelligentDetect,
        config={"plan_id": 5, "service_name": "default"},
    )
    query = SimpleNamespace(
        data_type_label=DataTypeLabel.TIME_SERIES,
        data_source_label=DataSourceLabel.BK_DATA,
        result_table_id="synthetic_metric",
        intelligent_detect=old_route.copy(),
    )
    item = SimpleNamespace(algorithms=[algorithm], query_configs=[query], time_delay=120)
    strategy = Strategy(bk_biz_id=1, name="synthetic strict KPI", scenario="os", id=1001)
    strategy.items = [item]

    assert strategy.check_aiops_access() == (False, algorithm.type)
    assert strategy.check_aiops_access() == (False, algorithm.type)
    assert query.intelligent_detect[KPI_STRICT_LEGACY_ROUTE_KEY]["intelligent_detect"] == old_route

    monkeypatch.setattr(settings, "AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS", {"1001"})
    assert strategy.check_aiops_access() == (False, algorithm.type)
    assert query.intelligent_detect == {**old_route, "use_sdk": False}
    assert item.time_delay == 120
    assert algorithm.config["service_name"] == "default"

    query.intelligent_detect = {"use_sdk": True, "status": SDKDetectStatus.READY}
    with pytest.raises(ValidationError):
        strategy.check_aiops_access()


@pytest.mark.parametrize("strategy_id", [0, 101], ids=["clone", "existing"])
@pytest.mark.parametrize(
    "algorithm_type",
    [AlgorithmModel.AlgorithmChoices.IntelligentDetect, AlgorithmModel.AlgorithmChoices.Threshold],
    ids=["non-strict-kpi", "threshold"],
)
def test_full_save_clears_stale_kpi_bkm_route(settings, monkeypatch, strategy_id, algorithm_type):
    settings.IS_ACCESS_BK_DATA = True
    settings.AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS = set()
    previous_route = {
        "use_sdk": True,
        "status": SDKDetectStatus.READY,
        "strict_mode": True,
        BKFARA_RESOURCE: KPI_BKM,
    }
    previous = None
    if strategy_id:
        previous_algorithm = SimpleNamespace(
            type=AlgorithmModel.AlgorithmChoices.IntelligentDetect, config={"plan_id": 5}
        )
        previous_query = SimpleNamespace(
            data_type_label=DataTypeLabel.TIME_SERIES,
            data_source_label=DataSourceLabel.BK_MONITOR_COLLECTOR,
            result_table_id="synthetic_metric",
            intelligent_detect=previous_route.copy(),
        )
        previous = Strategy(bk_biz_id=1, name="synthetic previous", scenario="os", id=strategy_id)
        previous.items = [SimpleNamespace(algorithms=[previous_algorithm], query_configs=[previous_query], time_delay=60)]

    algorithm = SimpleNamespace(type=algorithm_type, config={"plan_id": 87})
    query = SimpleNamespace(
        data_type_label=DataTypeLabel.TIME_SERIES,
        data_source_label=DataSourceLabel.BK_MONITOR_COLLECTOR,
        result_table_id="synthetic_metric",
        intelligent_detect={**previous_route, "status": SDKDetectStatus.PREPARING},
    )
    strategy = Strategy(bk_biz_id=1, name="synthetic non-strict", scenario="os", id=strategy_id)
    strategy.items = [SimpleNamespace(algorithms=[algorithm], query_configs=[query], time_delay=60)]
    monkeypatch.setattr(strategy, "check_aiops_query_config", lambda *_args, **_kwargs: False)

    strategy.check_aiops_access(previous, save_algorithm=True)

    assert BKFARA_RESOURCE not in query.intelligent_detect


@pytest.fixture
def strict_strategy(monkeypatch):
    monkeypatch.setattr(settings, "IS_ACCESS_BK_DATA", True)
    monkeypatch.setattr(settings, "AIOPS_KPI_STRICT_SDK_STRATEGY_IDS", {"101"})
    monkeypatch.setattr(settings, "AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS", set())
    strategy = Strategy(bk_biz_id=1, name="synthetic", scenario="os", id=101)
    algorithm = SimpleNamespace(type="IntelligentDetect", config={"plan_id": 5, "service_name": "default"})
    query = SimpleNamespace(
        data_type_label=DataTypeLabel.TIME_SERIES,
        data_source_label=DataSourceLabel.BK_MONITOR_COLLECTOR,
        result_table_id="synthetic_input",
        intelligent_detect={
            "use_sdk": False,
            "data_flow_id": 202,
            "result_table_id": "synthetic_output",
            "status": "running",
        },
        agg_interval=60,
    )
    strategy.items = [SimpleNamespace(algorithms=[algorithm], query_configs=[query], time_delay=0)]
    return strategy


@pytest.mark.parametrize("delay", [0, 60, 120])
def test_strict_kpi_explicit_false_round_trip(monkeypatch, strict_strategy, delay):
    persisted = strict_strategy
    original = persisted.items[0]
    original.time_delay = delay
    strategy = deepcopy(persisted)
    item = strategy.items[0]
    query = item.query_configs[0]
    # A save request can already contain the desired target and omit backend-owned fields.
    item.time_delay = 0
    item.algorithms[0].config["service_name"] = "strict_mode"
    query.intelligent_detect = {"use_sdk": True}

    assert strategy.check_aiops_access(persisted) == (False, "IntelligentDetect")
    assert query.intelligent_detect["use_sdk"]
    assert query.intelligent_detect[KPI_STRICT_LEGACY_ROUTE_KEY] == {
        "intelligent_detect": original.query_configs[0].intelligent_detect,
        "time_delay": delay,
        "service_name": "default",
    }
    switched = deepcopy(strategy)
    assert strategy.check_aiops_access(switched) == (False, "IntelligentDetect")
    assert query.intelligent_detect == switched.items[0].query_configs[0].intelligent_detect

    monkeypatch.setattr(settings, "AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS", {"101"})
    query.intelligent_detect = {"use_sdk": False}
    assert strategy.check_aiops_access(switched) == (False, "IntelligentDetect")
    assert query.intelligent_detect == original.query_configs[0].intelligent_detect
    assert item.time_delay == delay
    assert item.algorithms[0].config["service_name"] == "default"
    assert strategy.check_aiops_access(deepcopy(strategy)) == (False, "IntelligentDetect")


@pytest.mark.parametrize("with_snapshot", [True, False], ids=["legacy-snapshot", "strict-mode"])
@pytest.mark.parametrize("allowlist", [{"101"}, set()], ids=["listed", "unlisted"])
def test_strict_kpi_resave_preserves_ready_route(strict_strategy, monkeypatch, with_snapshot, allowlist):
    previous = deepcopy(strict_strategy)
    previous_item = previous.items[0]
    previous_query = previous_item.query_configs[0]
    ready_route = {"use_sdk": True, "status": SDKDetectStatus.READY, "extend_fields": {"agg_interval": 300}}
    if with_snapshot:
        ready_route[KPI_STRICT_LEGACY_ROUTE_KEY] = {
            "intelligent_detect": previous_query.intelligent_detect,
            "time_delay": previous_item.time_delay,
            "service_name": "default",
        }
    else:
        ready_route["strict_mode"] = True
    previous_query.intelligent_detect = ready_route
    query = strict_strategy.items[0].query_configs[0]
    query.intelligent_detect = {"use_sdk": True}
    monkeypatch.setattr(settings, "AIOPS_KPI_STRICT_SDK_STRATEGY_IDS", allowlist)

    assert strict_strategy.check_aiops_access(previous) == (False, "IntelligentDetect")
    assert query.intelligent_detect == {**ready_route, "strict_mode": True}


def access_window(item, checkpoint):
    query = item.query_configs[0]
    config = {
        "time_delay": item.time_delay,
        "query_configs": [deepcopy(vars(query))],
        "target": [],
        "algorithms": [vars(a) for a in item.algorithms],
    }
    strategy_config = {"bk_biz_id": 1, "update_time": checkpoint, "create_time": checkpoint, "items": [config]}
    assert StrategyCacheManager.handle_strategy(strategy_config)
    config["update_time"] = checkpoint
    worker_item = SimpleNamespace(
        item_config=config,
        access_lookback_periods=None,
        query_configs=config["query_configs"],
        time_delay=item.time_delay,
        data_source_labels={query.data_source_label},
        data_source_types={(query.data_source_label, query.data_type_label)},
        use_aiops_sdk=query.intelligent_detect.get("use_sdk", False),
    )
    group = config["query_md5"]
    process = SimpleNamespace(items=[worker_item], strategy_group_key=group)
    AccessDataProcess.get_query_time_range(process, 1800)
    return group, (process.from_timestamp, process.until_timestamp)


@pytest.mark.parametrize("delay", [0, 120])
def test_bkm_companion_without_legacy_flow_keeps_query_window(strict_strategy, monkeypatch, delay):
    monkeypatch.setattr(
        "alarm_backends.service.access.data.processor.Checkpoint", lambda *a: Mock(get=lambda *a, **k: 1200)
    )
    monkeypatch.setattr(settings, "ACCESS_DATA_TIME_DELAY", 0)
    item = strict_strategy.items[0]
    item.time_delay = delay
    item.algorithms.append(SimpleNamespace(type="Threshold", config={}))
    item.query_configs[0].intelligent_detect = {"use_sdk": True, "strict_mode": True, "bkfara_resource": "kpi-bkm"}
    assert access_window(item, 1200)[1][1] == 1800 - delay


@pytest.mark.parametrize("delay", [0, 120])
@pytest.mark.parametrize("legacy_interval", [None, 300])
@pytest.mark.parametrize(
    "companions", [("Threshold",), ("AdvancedYearRound", "AdvancedRingRatio"), ("Threshold", "Threshold")]
)
def test_combined_strategy_keeps_access_window(strict_strategy, monkeypatch, delay, companions, legacy_interval):
    checkpoint = 1200
    monkeypatch.setattr(
        "alarm_backends.service.access.data.processor.Checkpoint", lambda key: Mock(get=lambda *a, **kw: checkpoint)
    )
    monkeypatch.setattr(settings, "ACCESS_DATA_TIME_DELAY", 0)
    item = strict_strategy.items[0]
    item.time_delay = delay
    other_algorithms = [SimpleNamespace(type=name, config={"value": 1}) for name in companions]
    item.algorithms = [*other_algorithms, *item.algorithms]
    algorithms_before = deepcopy(other_algorithms)
    if legacy_interval:
        item.query_configs[0].intelligent_detect["extend_fields"] = {"agg_interval": legacy_interval}
    old_group, old_window = access_window(item, checkpoint)
    persisted = deepcopy(strict_strategy)
    item.time_delay = 0
    strict_strategy.check_aiops_access(persisted)
    assert item.query_configs[0].intelligent_detect["use_sdk"]
    assert item.time_delay == delay
    new_group, new_window = access_window(item, checkpoint)
    assert new_window == old_window
    interval = legacy_interval or 60
    assert new_window[1] == (1800 - delay) // interval * interval
    assert new_group != old_group
    assert other_algorithms == algorithms_before
    other = deepcopy(item)
    other.time_delay = delay + 60
    assert access_window(other, checkpoint)[0] != new_group
    monkeypatch.setattr(settings, "AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS", {"101"})
    strict_strategy.check_aiops_access(deepcopy(strict_strategy))
    assert access_window(item, checkpoint) == (old_group, old_window)


@pytest.mark.parametrize(
    "algorithm_type, plan",
    [
        ("IntelligentDetect", 6),
        ("Threshold", None),
        ("HostAnomalyDetection", 5),
        ("MultivariateAnomalyDetection", 5),
        ("TimeSeriesForecasting", 5),
        ("AbnormalCluster", 5),
    ],
)
def test_allowlist_does_not_override_other_algorithms(strict_strategy, algorithm_type, plan):
    item = strict_strategy.items[0]
    item.algorithms[0] = SimpleNamespace(type=algorithm_type, config={"plan_id": plan})
    previous = deepcopy(item)
    strict_strategy.check_aiops_access()
    assert item == previous


def test_unswitched_query_in_other_item_keeps_legacy_route(strict_strategy):
    item = strict_strategy.items[0]
    other = deepcopy(item)
    other.algorithms = [SimpleNamespace(type="Threshold", config={})]
    strict_strategy.items.append(other)
    before = deepcopy(strict_strategy.items)
    strict_strategy.check_aiops_access()
    assert strict_strategy.items == before


@pytest.mark.parametrize("reason", ["disabled", "shared", "multi_query", "missing_table", "other_source", "ordinary"])
def test_algorithm_save_leaves_ineligible_query_unchanged(strict_strategy, settings, reason):
    item = strict_strategy.items[0]
    query = item.query_configs[0]
    if reason == "disabled":
        settings.IS_ACCESS_BK_DATA = False
    elif reason == "shared":
        item.algorithms.append(SimpleNamespace(type="TimeSeriesForecasting", config={}))
    elif reason == "multi_query":
        item.query_configs.append(deepcopy(query))
    elif reason == "missing_table":
        query.result_table_id = ""
    elif reason == "other_source":
        query.data_source_label = DataSourceLabel.CUSTOM
    else:
        item.algorithms[0].config["plan_id"] = 1
    before = deepcopy(item)
    assert not strict_strategy.configure_saved_kpi_route(None)
    assert item == before


@pytest.mark.django_db
def test_strict_kpi_persisted_route_and_zero_delay_after_rollback(strict_strategy, monkeypatch):
    strategy = strict_strategy
    old_route = deepcopy(strategy.items[0].query_configs[0].intelligent_detect)
    item = Item(
        strategy.id,
        "synthetic",
        {},
        query_configs=[
            {
                "alias": "a",
                "metric_id": "synthetic.metric",
                "data_source_label": DataSourceLabel.BK_DATA,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "result_table_id": "synthetic_input",
                "agg_method": "AVG",
                "agg_interval": 60,
                "agg_dimension": [],
                "agg_condition": [],
                "metric_field": "metric",
                "intelligent_detect": old_route,
            }
        ],
        algorithms=[
            {"type": "IntelligentDetect", "level": 1, "config": {"plan_id": 5, "args": {}, "service_name": "default"}}
        ],
    )
    item.save()

    def read_item():
        return Item.from_models(
            [ItemModel.objects.get(pk=item.id)],
            {item.id: list(AlgorithmModel.objects.filter(item_id=item.id))},
            {item.id: list(QueryConfigModel.objects.filter(item_id=item.id))},
        )[0]

    for rollback in (False, True):
        persisted = deepcopy(strategy)
        persisted.items = [read_item()]
        serializer = Item.Serializer(data=persisted.items[0].to_dict())
        serializer.is_valid(raise_exception=True)
        assert "time_delay" not in serializer.validated_data
        incoming = Item(strategy.id, **serializer.validated_data)
        incoming.query_configs[0].intelligent_detect = {"use_sdk": not rollback}
        incoming.algorithms[0].config["service_name"] = "default" if rollback else "strict_mode"
        strategy.items = [incoming]
        if rollback:
            monkeypatch.setattr(settings, "AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS", {"101"})
        assert strategy.check_aiops_access(persisted) == (False, "IntelligentDetect")
        incoming.save()
        actual = read_item()
        route = actual.query_configs[0].intelligent_detect
        if rollback:
            assert route == old_route
            assert actual.time_delay == 0
            assert actual.algorithms[0].config["service_name"] == "default"
        else:
            assert route["use_sdk"]
            assert route[KPI_STRICT_LEGACY_ROUTE_KEY]["intelligent_detect"] == old_route
            assert actual.time_delay == 60
            assert actual.algorithms[0].config["service_name"] == "default"
            assert route["strict_mode"] is True


def test_prefilled_sdk_route_requires_matching_previous_metric(strict_strategy):
    previous = deepcopy(strict_strategy)
    previous.items[0].query_configs[0].metric_field = "other"
    strict_strategy.items[0].query_configs[0].intelligent_detect = {"use_sdk": True}
    with pytest.raises(ValidationError):
        strict_strategy.check_aiops_access(previous)


@pytest.mark.django_db(transaction=True, databases=["default", "monitor_api"])
def test_full_strict_save_on_routed_database(settings, monkeypatch):
    settings.DATABASE_ROUTERS = ["bkmonitor.db_routers.BackendRouter"]
    settings.IS_ACCESS_BK_DATA = False
    settings.AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS = set()
    legacy_route = {"use_sdk": False, "data_flow_id": 1}
    strategy = Strategy(
        bk_biz_id=1,
        name="synthetic routed strategy",
        scenario="os",
        items=[
            {
                "name": "synthetic metric",
                "no_data_config": {},
                "query_configs": [
                    {
                        "alias": "a",
                        "data_source_label": DataSourceLabel.BK_DATA,
                        "data_type_label": DataTypeLabel.TIME_SERIES,
                        "result_table_id": "synthetic_input",
                        "metric_field": "metric",
                        "agg_interval": 60,
                        "agg_method": "AVG",
                        "agg_dimension": [],
                        "agg_condition": [],
                        "intelligent_detect": legacy_route.copy(),
                    }
                ],
                "algorithms": [{"type": "IntelligentDetect", "level": 1, "config": {"plan_id": 5, "args": {}}}],
            }
        ],
        notice={"config": {"template": []}},
    )
    strategy.save(audit_operator="test")
    # Seed the persisted legacy route independently of new KPI routing.
    query = QueryConfigModel.objects.get(strategy_id=strategy.id)
    query.config["intelligent_detect"] = legacy_route.copy()
    query.save(update_fields=["config"])
    strategy = Strategy.from_models(StrategyModel.objects.filter(id=strategy.id))[0]
    settings.IS_ACCESS_BK_DATA = True
    settings.AIOPS_KPI_STRICT_SDK_STRATEGY_IDS = {str(strategy.id)}
    strategy.name = "updated synthetic strategy"
    connection = connections["monitor_api"]
    original_mark_new_kpi_routes = strategy._mark_new_kpi_routes
    route_mark_calls = []

    def mark_new_kpi_routes_with_lock_check(previous=None, **kwargs):
        route_mark_calls.append((previous, connection.in_atomic_block))
        return original_mark_new_kpi_routes(previous, **kwargs)

    monkeypatch.setattr(strategy, "_mark_new_kpi_routes", mark_new_kpi_routes_with_lock_check)
    with CaptureQueriesContext(connection) as queries:
        strategy.save(audit_operator="test")
    assert len(route_mark_calls) == 1
    assert route_mark_calls[0][0] is not None and route_mark_calls[0][1] is True
    if connection.features.has_select_for_update:
        assert any(StrategyModel._meta.db_table in q["sql"] and "FOR UPDATE" in q["sql"].upper() for q in queries)

    saved = StrategyModel.objects.get(pk=strategy.id)
    assert saved._state.db == "monitor_api"
    assert saved.name == strategy.name
    route = Strategy.from_models([saved])[0].items[0].query_configs[0].intelligent_detect
    assert route["use_sdk"] and route[KPI_STRICT_LEGACY_ROUTE_KEY]["intelligent_detect"] == legacy_route

    def fail_item_save():
        raise ValueError("synthetic child write failure")

    monkeypatch.setattr(strategy.items[0], "save", fail_item_save)
    strategy.name = "must roll back"
    with pytest.raises(ValueError, match="synthetic child write failure"):
        strategy.save(audit_operator="test")
    saved.refresh_from_db()
    assert saved.name == "updated synthetic strategy"
    history = StrategyHistoryModel.objects.filter(strategy_id=strategy.id).latest("id")
    assert not history.status and "synthetic child write failure" in history.message


@pytest.mark.parametrize(
    "algorithm_type,use_sdk",
    [("IntelligentDetect", False), ("TimeSeriesForecasting", True), ("HostAnomalyDetection", True)],
)
def test_model_selection_leaves_non_kpi_sdk_routes_unchanged(algorithm_type, use_sdk):
    from alarm_backends.core.control.mixins.detect import algorithm_extra_config

    config = {"plan_id": 5, "service_name": "custom", "grey_to_bkfara": True}
    route = {"use_sdk": use_sdk, "strict_mode": True, "bkfara_resource": "kpi-bkm"}
    item = SimpleNamespace(query_configs=[{"intelligent_detect": route}])
    assert algorithm_extra_config({"type": algorithm_type, "config": config}, item) == {
        "service_name": "custom",
        "grey_to_bkfara": True,
    }


@pytest.mark.parametrize(
    "plan,route,grey,expected",
    [
        (5, {"use_sdk": True, "strict_mode": True}, False, "strict_mode"),
        (5, {"use_sdk": True, "strict_mode": True}, True, "strict"),
        (5, {"use_sdk": True, KPI_STRICT_LEGACY_ROUTE_KEY: {"time_delay": 0}}, False, "strict_mode"),
        (5, {"use_sdk": True}, False, "strict_mode"),
        (1, {"use_sdk": True, "strict_mode": True}, False, "default"),
    ],
)
def test_init_and_predict_use_existing_kpi_endpoints(plan, route, grey, expected, monkeypatch):
    import time

    from alarm_backends.core.control.mixins.detect import algorithm_extra_config
    from alarm_backends.service.detect.strategy.intelligent_detect import IntelligentDetect
    from alarm_backends.service.preparation.aiops import processor
    from api.aiops_sdk.default import KpiInitDependResource, KpiPredictResource

    config = {
        "args": {},
        "plan_id": plan,
        "service_name": "custom",
        "grey_to_bkfara": grey,
        "enable_week_compare": True,
    }
    algo = {"type": "IntelligentDetect", "config": config}
    item = SimpleNamespace(
        query_configs=[{"intelligent_detect": route, "agg_dimension": []}],
        algorithms=[algo],
        query_record=lambda *args: [{"_time_": 60, "_result_": 1}],
    )
    strategy = SimpleNamespace(items=[item], id=1001, bk_tenant_id="tenant")
    init_api = Mock()
    proc = processor.TsDependPreparationProcess()
    now = int(time.time())
    monkeypatch.setitem(processor.INIT_DEPEND_MAPPINGS, "IntelligentDetect", init_api)
    monkeypatch.setattr(proc, "generate_depend_time_range", lambda *args: (now - 60, now))
    monkeypatch.setattr(processor, "check_lock_updated", lambda *args, **kwargs: False)
    proc.refresh_strategy_depend_data(strategy, set())
    init_args = init_api.call_args.kwargs
    detector = IntelligentDetect(config=config, extra_config=algorithm_extra_config(algo, item))
    predict_args = detector.generate_sdk_predict_params()
    assert (
        init_args["serving_config"]
        == predict_args["serving_config"]
        == {"service_name": expected, "grey_to_bkfara": grey, "enable_week_compare": True}
    )
    for resource, args in [(KpiInitDependResource(), init_args), (KpiPredictResource(), predict_args)]:
        assert resource.get_request_url(args) == resource.get_request_url({"serving_config": {"grey_to_bkfara": grey}})
    assert config["service_name"] == "custom"


@pytest.mark.parametrize("gateway", [False, True])
def test_grey_disabled_keeps_sdk_urls_with_deployment_marker(settings, monkeypatch, gateway):
    from api.aiops_sdk.default import KpiInitDependResource, KpiPredictResource

    settings.BKFARA_AIOPS_SERVICE_USE_APIGW = gateway
    for resource in (KpiInitDependResource(), KpiPredictResource()):
        monkeypatch.setattr(resource, "base_url", "https://legacy.invalid")
        request = {
            "serving_config": {"grey_to_bkfara": False, "bkfara_resource": "kpi-bkm", "service_name": "strict_mode"}
        }
        assert resource.get_request_url(request) == "https://legacy.invalid/" + resource.action.lstrip("/")


@pytest.mark.parametrize("gateway", [False, True])
@pytest.mark.parametrize("configured_resource", ["kpi-bkm", "synthetic-strict"])
@pytest.mark.parametrize(
    "plan,model,route,upstream,expected_model",
    [
        (1, "strict_mode", {"strict_mode": True, "bkfara_resource": "kpi-bkm"}, "kpi", "default"),
        (1, "strict", {KPI_STRICT_LEGACY_ROUTE_KEY: {"time_delay": 0}}, "kpi", "default"),
        (5, "default", {"strict_mode": False}, "kpi", "strict"),
        (5, "default", {"strict_mode": True, "bkfara_resource": "kpi-bkm"}, "kpi-bkm", "strict"),
        (5, "default", {"strict_mode": True}, "kpi", "strict"),
        (1, "strict_mode", {}, "kpi", "default"),
        (1, "default", {}, "kpi", "default"),
    ],
)
def test_kpi_request_target_model_and_tenant(
    monkeypatch, settings, gateway, configured_resource, plan, model, route, upstream, expected_model
):
    from alarm_backends.core.control.mixins.detect import algorithm_extra_config
    from alarm_backends.service.detect.strategy.intelligent_detect import IntelligentDetect
    from alarm_backends.service.preparation.aiops import processor
    from api.aiops_sdk.default import KpiInitDependResource, KpiPredictResource
    from core.drf_resource import APIResource

    settings.BKFARA_AIOPS_SERVICE_USE_APIGW = gateway
    settings.BKFARA_AIOPS_SERVICE_APIGW_HOST = "https://gateway.invalid"
    settings.BKFARA_AIOPS_SERVICE_HOST_PREFIX = "synthetic"
    settings.BKFARA_AIOPS_STRICT_KPI_RESOURCE = configured_resource
    if upstream == "kpi-bkm":
        upstream = configured_resource
    config = {"plan_id": plan, "args": {}, "service_name": model, "grey_to_bkfara": True}
    algorithm = {"type": "IntelligentDetect", "config": config}
    strategy = SimpleNamespace(id=1, name="synthetic", bk_biz_id=1, bk_tenant_id="tenant-a" if gateway else "tenant-b")
    axes = ["a", "b", "c"]
    item = SimpleNamespace(
        id=1,
        strategy=strategy,
        bk_tenant_id=strategy.bk_tenant_id,
        algorithms=[algorithm],
        query_configs=[
            {
                "agg_interval": 60,
                "agg_dimension": ["axis"],
                "intelligent_detect": {"use_sdk": True, "status": SDKDetectStatus.READY, **route},
            }
        ],
        query_record=lambda *args: [{"axis": axis, "_time_": 60, "_result_": 1} for axis in axes],
    )
    strategy.items = [item]
    batches, predictions = [], []

    def transport(resource, request):
        assert resource.get_headers()["X-Bk-Tenant-Id"] == strategy.bk_tenant_id
        prefix = (
            f"https://gateway.invalid/algorithm/serving/{upstream}"
            if gateway
            else f"http://synthetic-{upstream}:8000/aiops/serving"
        )
        init = isinstance(resource, KpiInitDependResource)
        assert resource.get_request_url(request) == f"{prefix}/{'init_depend' if init else 'default'}/"
        payload = resource.before_request({"json": request})["json"]
        assert payload["serving_config"] == {
            "service_name": expected_model,
            "grey_to_bkfara": True,
            "enable_week_compare": False,
        }
        if init:
            batches.append([series["dimensions"] for series in payload["dependency_data"]])
            return []
        predictions.append(payload["dimensions"])
        return [dict(point, is_anomaly=0) for point in payload["data"]]

    monkeypatch.setattr(APIResource, "perform_request", transport)
    monkeypatch.setitem(processor.INIT_DEPEND_MAPPINGS, "IntelligentDetect", KpiInitDependResource().request)
    monkeypatch.setattr(processor, "DEPEND_DATA_MAX_INIT_COUNT", 2)
    monkeypatch.setattr(processor, "check_lock_updated", lambda *args, **kwargs: False)
    proc = processor.TsDependPreparationProcess()
    now = int(processor.time.time())
    monkeypatch.setattr(proc, "generate_depend_time_range", lambda *args: (now - 60, now))
    proc.refresh_strategy_depend_data(strategy, set())
    detector = IntelligentDetect(config=config, extra_config=algorithm_extra_config(algorithm, item))
    monkeypatch.setattr(detector, "PREDICT_FUNC", KpiPredictResource().request)
    monkeypatch.setattr("alarm_backends.service.detect.strategy.metrics", Mock())
    points = [
        SimpleNamespace(item=item, dimensions={"axis": axis}, timestamp=120, value=2, record_id=axis) for axis in axes
    ]
    detector.pre_detect(points)
    assert sorted(map(len, batches)) == [1, 2]
    expected = [{"strategy_id": strategy.id, "axis": axis} for axis in axes]
    assert sorted((dims for batch in batches for dims in batch), key=lambda d: d["axis"]) == expected
    assert sorted(predictions, key=lambda d: d["axis"]) == expected

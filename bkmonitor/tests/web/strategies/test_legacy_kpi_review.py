import copy
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from rest_framework.exceptions import ValidationError

from bkmonitor.models import AlgorithmModel, ItemModel, QueryConfigModel, StrategyModel
from bkmonitor.dataflow.constant import AccessStatus
from bkmonitor.strategy.new_strategy import QueryConfig, Strategy
from bkmonitor.strategy.strict_kpi import BKFARA_RESOURCE, KPI_BKM
from constants.aiops import SDKDetectStatus
from constants.data_source import DataSourceLabel, DataTypeLabel


def query_config(metric="usage", source=DataSourceLabel.BK_DATA):
    return {
        "alias": "a",
        "data_source_label": source,
        "data_type_label": DataTypeLabel.TIME_SERIES,
        "result_table_id": "synthetic_input",
        "metric_field": metric,
        "agg_interval": 60,
        "agg_method": "AVG",
        "agg_dimension": [],
        "agg_condition": [],
    }


def make_strategy(name, plan=87, count=1, source=DataSourceLabel.BK_DATA):
    return Strategy(
        bk_biz_id=1,
        name=name,
        scenario="os",
        items=[
            {
                "name": f"synthetic item {i}",
                "no_data_config": {},
                "query_configs": [query_config(source=source)],
                "algorithms": [{"type": "IntelligentDetect", "level": 1, "config": {"plan_id": plan, "args": {}}}],
            }
            for i in range(count)
        ],
        detects=[
            {
                "level": 1,
                "expression": "",
                "connector": "and",
                "trigger_config": {"count": 1, "check_window": 5},
                "recovery_config": {"check_window": 3, "status_setter": "recovery"},
            }
        ],
        notice={"config": {"template": []}},
    )


def seed_legacy(settings, *, source=DataSourceLabel.BK_DATA, plan=87):
    settings.IS_ACCESS_BK_DATA = False
    settings.AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS = set()
    strategy = make_strategy("synthetic legacy", plan=plan, source=source)
    strategy.save(audit_operator="test")
    query = QueryConfigModel.objects.get(strategy_id=strategy.id)
    config = copy.deepcopy(query.config)
    config["intelligent_detect"] = {"data_flow_id": 123, "result_table_id": "synthetic_output", "metric_field": "value"}
    QueryConfigModel.objects.filter(id=query.id).update(config=config)
    AlgorithmModel.objects.filter(strategy_id=strategy.id).update(
        config={"plan_id": plan, "args": {}, "grey_to_bkfara": False}
    )
    return Strategy.from_models(StrategyModel.objects.filter(id=strategy.id))[0]


@pytest.mark.django_db
def test_legacy_worker_creates_and_accesses_flow(settings, monkeypatch):
    import monitor_web.tasks as tasks
    from bkmonitor.data_source import handler

    strategy = seed_legacy(settings, source=DataSourceLabel.BK_MONITOR_COLLECTOR, plan=23)
    settings.IS_MIGRATE_AIOPS_STRATEGY = False
    settings.BK_DATA_RAW_TABLE_SUFFIX = "raw"
    monkeypatch.setattr(tasks, "set_local_tenant_id", Mock())
    monkeypatch.setattr(tasks, "bk_biz_id_to_bk_tenant_id", Mock(return_value="synthetic"))
    monkeypatch.setattr(tasks, "to_bk_data_rt_id", Mock(return_value="synthetic_input"))
    monkeypatch.setattr(tasks, "sql_format_params", Mock(return_value="synthetic sql"))
    access = Mock()
    monkeypatch.setattr(tasks.api.metadata, "access_bk_data_by_result_table", access)
    query_handler = MagicMock()
    query = query_handler.return_value.table.return_value.filter.return_value.group_by.return_value
    query = query.agg_condition.return_value.values.return_value.query
    query.sql_with_params.return_value = ("synthetic sql", [])
    monkeypatch.setattr(handler, "DataQueryHandler", query_handler)
    flow = Mock()
    flow.data_flow.flow_id = 456
    flow.output_table_name = "synthetic_output"
    flow.start_flow.return_value = {}
    create_flow = Mock(return_value=flow)
    monkeypatch.setattr(tasks, "StrategyIntelligentModelDetectTask", create_flow)
    statuses = []
    original_save = QueryConfig.save

    def record_save(query, *args, **kwargs):
        statuses.append(query.intelligent_detect["status"])
        return original_save(query, *args, **kwargs)

    monkeypatch.setattr(QueryConfig, "save", record_save)
    tasks.access_aiops_by_strategy_id.run(strategy.id)
    assert statuses[:2] == [AccessStatus.CREATED, AccessStatus.RUNNING]
    access.assert_called_once()
    create_flow.assert_called_once()
    flow.create_flow.assert_called_once()
    flow.start_flow.assert_called_once()
    saved = QueryConfigModel.objects.get(strategy_id=strategy.id).config["intelligent_detect"]
    assert saved["data_flow_id"] == 456 and saved["result_table_id"] == "synthetic_output"


@pytest.mark.django_db
@pytest.mark.parametrize("change", ["threshold", "metric", "table", "source"])
def test_save_and_cache_do_not_reuse_legacy_result_for_changed_query(settings, monkeypatch, change):
    from alarm_backends.core.cache.strategy import StrategyCacheManager

    strategy = seed_legacy(settings)
    settings.IS_ACCESS_BK_DATA = False
    item = strategy.items[0]
    query = item.query_configs[0]
    query.intelligent_detect = {}
    query.intelligent_detect_in_request = False
    if change == "threshold":
        item.algorithms[0].type = AlgorithmModel.AlgorithmChoices.Threshold
        item.algorithms[0].config = []
    elif change == "metric":
        query.metric_field = "replacement"
    elif change == "table":
        query.result_table_id = "synthetic_replacement"
    else:
        query.data_source_label = DataSourceLabel.BK_MONITOR_COLLECTOR
    strategy.save(audit_operator="test")
    saved = Strategy.from_models(StrategyModel.objects.filter(id=strategy.id))[0]
    saved_query = saved.items[0].query_configs[0]
    assert not saved_query.intelligent_detect
    payload = saved.to_dict()
    # Also protect caches from stale routes already persisted by older versions.
    payload["items"][0]["query_configs"][0]["intelligent_detect"] = {
        "data_flow_id": 123, "result_table_id": "synthetic_output", "metric_field": "value"
    } if change == "threshold" else {}
    monkeypatch.setattr(StrategyCacheManager, "transform_targets", lambda item: None)
    monkeypatch.setattr(StrategyCacheManager, "get_query_md5", lambda *args: "synthetic")
    assert StrategyCacheManager.handle_strategy(payload)
    cached = payload["items"][0]["query_configs"][0]
    assert cached["result_table_id"] == saved_query.result_table_id
    assert cached["metric_field"] == saved_query.metric_field


@pytest.mark.django_db
@pytest.mark.parametrize("entry", ["clone", "import"])
def test_copy_legacy_flow_routes_to_bkfara_without_changing_source(settings, monkeypatch, entry):
    from monitor_web.strategies.resources.v2 import CloneStrategyV2Resource, SaveStrategyV2Resource

    original = seed_legacy(settings)
    original_query = copy.deepcopy(original.items[0].query_configs[0].intelligent_detect)
    settings.IS_ACCESS_BK_DATA = True
    settings.BK_DATA_PLAN_ID_INTELLIGENT_DETECTION = 87
    if entry == "clone":
        new_id = CloneStrategyV2Resource().perform_request({"bk_biz_id": 1, "ids": [original.id]})[0]
    else:
        from monitor_web.export_import import import_config

        payload = original.to_dict()
        empty_manager = MagicMock()
        empty_manager.filter.return_value.__iter__.return_value = iter([])
        empty_manager.filter.return_value.values_list.return_value = []
        for model in (import_config.ImportDetail, import_config.UserGroup, import_config.DutyRule):
            monkeypatch.setattr(model, "objects", empty_manager)
        parse = SimpleNamespace(config=payload)
        monkeypatch.setattr(import_config.ImportParse, "objects", Mock(get=Mock(return_value=parse)))
        monkeypatch.setattr(import_config, "check_and_change_bkdata_table_id", Mock())
        save = Mock(side_effect=lambda **kwargs: SaveStrategyV2Resource().perform_request(kwargs))
        resources = SimpleNamespace(strategies=SimpleNamespace(save_strategy_v2=save))
        monkeypatch.setattr(import_config, "resource", resources)
        record = SimpleNamespace(parse_id=1, save=Mock())
        import_config.import_strategy(1, SimpleNamespace(id=1), [record])
        assert record.save.called and getattr(record, "config_id", None), getattr(record, "error_msg", "")
        assert save.call_args.kwargs["id"] == 0
        new_id = record.config_id
    copied = Strategy.from_models(StrategyModel.objects.filter(id=new_id))[0]
    unchanged = Strategy.from_models(StrategyModel.objects.filter(id=original.id))[0]
    route = copied.items[0].query_configs[0].intelligent_detect
    assert new_id != original.id
    assert route["use_sdk"] is True and route["status"] == SDKDetectStatus.PREPARING
    assert "data_flow_id" not in route and route.get("result_table_id") != "synthetic_output"
    assert copied.items[0].algorithms[0].config["grey_to_bkfara"] is True
    assert unchanged.items[0].query_configs[0].intelligent_detect == original_query


@pytest.mark.django_db
def test_copy_with_shared_legacy_query_still_rejects(settings):
    original = seed_legacy(settings)
    payload = original.to_dict()
    payload.update(id=0, name="synthetic shared copy")
    payload["items"][0]["algorithms"].append({"type": "Threshold", "level": 2, "config": []})
    settings.IS_ACCESS_BK_DATA = True
    with pytest.raises(ValidationError, match=r"\[R02\]"):
        Strategy(**payload).save(audit_operator="test")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "request_route,explicit,expect_sdk,expect_flow",
    [
        ({}, False, False, True),
        ({"data_flow_id": 123}, True, False, True),
        ({"data_flow_id": 123, "use_sdk": False}, True, False, True),
        ({"use_sdk": True}, True, True, False),
    ],
)
def test_full_save_preserves_legacy_flow_with_sdk_default(
    settings, monkeypatch, request_route, explicit, expect_sdk, expect_flow
):
    strategy = seed_legacy(settings, plan=87)
    settings.IS_ACCESS_BK_DATA = True
    settings.BK_DATA_PLAN_ID_INTELLIGENT_DETECTION = 87
    query = strategy.items[0].query_configs[0]
    query.intelligent_detect = request_route.copy()
    query.intelligent_detect_in_request = explicit
    monkeypatch.setattr(strategy, "access_aiops", Mock())
    strategy.save(audit_operator="test")
    route = QueryConfigModel.objects.get(strategy_id=strategy.id).config["intelligent_detect"]
    assert route["use_sdk"] is expect_sdk
    if expect_flow:
        assert route["data_flow_id"] == 123 and route["use_sdk"] is False
    else:
        assert "data_flow_id" not in route


@pytest.mark.django_db
def test_removed_kpi_does_not_inherit_route_owned_by_it(settings):
    strategy = seed_legacy(settings, plan=87)
    query = QueryConfigModel.objects.get(strategy_id=strategy.id)
    query.config["intelligent_detect"]["plan_id"] = 87
    query.save(update_fields=["config"])
    AlgorithmModel.objects.create(
        strategy_id=strategy.id,
        item_id=strategy.items[0].id,
        type=AlgorithmModel.AlgorithmChoices.AbnormalCluster,
        level=2,
        config={"plan_id": 23},
    )
    strategy = Strategy.from_models(StrategyModel.objects.filter(id=strategy.id))[0]
    item = strategy.items[0]
    item.algorithms[0].type = AlgorithmModel.AlgorithmChoices.Threshold
    item.algorithms[0].config = []
    item.query_configs[0].intelligent_detect = {}
    item.query_configs[0].intelligent_detect_in_request = False
    settings.IS_ACCESS_BK_DATA = False
    strategy.save(audit_operator="test")
    assert not QueryConfigModel.objects.get(strategy_id=strategy.id).config.get("intelligent_detect")


@pytest.mark.django_db
@pytest.mark.parametrize("change", ["remove_kpi", "replace_metric"])
def test_full_save_and_cache_keep_raw_query_after_legacy_kpi_change(settings, monkeypatch, change):
    from alarm_backends.core.cache.strategy import StrategyCacheManager

    strategy = seed_legacy(settings, source=DataSourceLabel.BK_MONITOR_COLLECTOR)
    settings.IS_ACCESS_BK_DATA = False
    item = strategy.items[0]
    query = item.query_configs[0]
    query.intelligent_detect = {}
    query.intelligent_detect_in_request = False
    if change == "remove_kpi":
        item.algorithms[0].type = AlgorithmModel.AlgorithmChoices.Threshold
        item.algorithms[0].config = []
    else:
        query.metric_field = "replacement_metric"

    strategy.save(audit_operator="test")
    saved = Strategy.from_models(StrategyModel.objects.filter(id=strategy.id))[0]
    saved_query = saved.items[0].query_configs[0]
    assert not saved_query.intelligent_detect

    payload = saved.to_dict()
    if change == "remove_kpi":
        # Older cache payloads may still carry the Flow output route after the KPI is removed.
        payload["items"][0]["query_configs"][0]["intelligent_detect"] = {
            "data_flow_id": 123,
            "result_table_id": "synthetic_output",
            "metric_field": "value",
        }
    monkeypatch.setattr(StrategyCacheManager, "transform_targets", lambda item: None)
    monkeypatch.setattr(StrategyCacheManager, "get_query_md5", lambda *args: "synthetic")
    assert StrategyCacheManager.handle_strategy(payload)
    cached_query = payload["items"][0]["query_configs"][0]
    assert cached_query["result_table_id"] == saved_query.result_table_id
    assert cached_query["metric_field"] == saved_query.metric_field


@pytest.mark.django_db
@pytest.mark.parametrize("replace_metric", [False, True])
def test_partial_query_inherits_only_matching_legacy_route(settings, replace_metric):
    from bkmonitor.strategy.partial_update import StrategyConfigUpdater

    strategy = seed_legacy(settings)
    settings.IS_ACCESS_BK_DATA = True
    item = strategy.items[0]
    queries = item.to_dict()["query_configs"]
    queries[0].pop("intelligent_detect")
    if replace_metric:
        queries[0]["metric_field"] = "replacement"
    plan = StrategyConfigUpdater.prepare(strategy, {"items": [{"id": item.id, "query_configs": queries}]})
    route = getattr(plan.candidate.items[0].query_configs[0], "intelligent_detect", {})
    if replace_metric:
        assert not route
    else:
        assert route["data_flow_id"] == 123 and route["use_sdk"] is False


@pytest.mark.django_db
def test_partial_query_change_restarts_sdk_history(settings):
    from bkmonitor.strategy.partial_update import StrategyConfigUpdater

    strategy = seed_legacy(settings)
    query = QueryConfigModel.objects.get(strategy_id=strategy.id)
    query.config["intelligent_detect"] = {"use_sdk": True, "status": SDKDetectStatus.READY, "preparation_id": "old"}
    query.save(update_fields=["config"])
    strategy = Strategy.from_models(StrategyModel.objects.filter(id=strategy.id))[0]
    settings.IS_ACCESS_BK_DATA = True
    item = strategy.items[0]
    queries = item.to_dict()["query_configs"]
    queries[0].pop("intelligent_detect")
    queries[0]["metric_field"] = "replacement"
    plan = StrategyConfigUpdater.prepare(strategy, {"items": [{"id": item.id, "query_configs": queries}]})
    assert plan.candidate.items[0].query_configs[0].intelligent_detect == {
        "use_sdk": True, "status": SDKDetectStatus.PREPARING
    }


@pytest.mark.django_db
@pytest.mark.parametrize("access_bk_data", [True, False])
def test_multiple_strict_items_send_strict_model_to_init_and_predict(settings, monkeypatch, access_bk_data):
    import time

    from alarm_backends.core.control.mixins.detect import algorithm_extra_config
    from alarm_backends.service.detect.strategy.intelligent_detect import IntelligentDetect
    from alarm_backends.service.preparation.aiops import processor
    from api.aiops_sdk.default import KpiInitDependResource, KpiPredictResource
    from core.drf_resource import APIResource

    settings.IS_ACCESS_BK_DATA = access_bk_data
    settings.AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS = set()
    settings.AIOPS_SDK_INIT_CONCURRENCY = 2
    settings.AIOPS_SDK_PREDICT_CONCURRENCY = 2
    settings.BKFARA_AIOPS_SERVICE_USE_APIGW = False
    settings.BKFARA_AIOPS_SERVICE_HOST_PREFIX = "synthetic"
    settings.BKFARA_AIOPS_STRICT_KPI_RESOURCE = "kpi-bkm"
    strategy = make_strategy("synthetic strict", plan=5, count=2)
    strategy.save(audit_operator="test")
    saved = Strategy.from_models(StrategyModel.objects.filter(id=strategy.id))[0]
    assert len(saved.items) == 2
    requests = []

    def transport(resource, request):
        assert request["serving_config"]["service_name"] == "strict"
        assert request["serving_config"][BKFARA_RESOURCE] == KPI_BKM
        assert resource.get_request_url(request).startswith("http://synthetic-kpi-bkm:8000/")
        requests.append(type(resource))
        if isinstance(resource, KpiInitDependResource):
            return []
        assert isinstance(resource, KpiPredictResource)
        return [dict(point, is_anomaly=0) for point in request["data"]]

    monkeypatch.setattr(APIResource, "perform_request", transport)
    monkeypatch.setattr(processor, "check_lock_updated", lambda *args, **kwargs: False)
    monkeypatch.setitem(processor.INIT_DEPEND_MAPPINGS, "IntelligentDetect", KpiInitDependResource().request)
    monkeypatch.setattr("alarm_backends.service.detect.strategy.metrics", Mock())
    for item in saved.items:
        query = item.query_configs[0]
        algorithm = item.algorithms[0]
        assert query.intelligent_detect[BKFARA_RESOURCE] == KPI_BKM
        assert query.intelligent_detect["strict_mode"] is True
        assert algorithm.config["service_name"] == "strict"
        runtime_query = query.to_dict()
        runtime_query["intelligent_detect"] = {**query.intelligent_detect, "status": SDKDetectStatus.READY}
        runtime_item = SimpleNamespace(
            query_configs=[runtime_query],
            algorithms=[algorithm.to_dict()],
            query_record=lambda *args: [{"_time_": 60, "_result_": 1}],
        )
        runtime = SimpleNamespace(
            items=[runtime_item], id=saved.id, name="synthetic", bk_biz_id=1, bk_tenant_id="synthetic"
        )
        runtime_item.strategy = runtime
        runtime_item.bk_tenant_id = runtime.bk_tenant_id
        proc = processor.TsDependPreparationProcess()
        now = int(time.time())
        monkeypatch.setattr(proc, "generate_depend_time_range", lambda *args: (now - 60, now))
        proc.refresh_strategy_depend_data(runtime, set())
        detector = IntelligentDetect(
            config=algorithm.config, extra_config=algorithm_extra_config(algorithm.to_dict(), runtime_item)
        )
        monkeypatch.setattr(detector, "PREDICT_FUNC", KpiPredictResource().request)
        point = SimpleNamespace(item=runtime_item, dimensions={}, timestamp=120, value=2, record_id="1.1")
        detector.pre_detect([point])
    assert requests.count(KpiInitDependResource) == 2
    assert requests.count(KpiPredictResource) == 2


@pytest.mark.django_db
def test_strict_items_resave_preserves_only_matching_history(settings):
    settings.IS_ACCESS_BK_DATA = True
    settings.AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS = set()
    strategy = make_strategy("synthetic strict resave", plan=5, count=2)
    strategy.save(audit_operator="test")
    strategy = Strategy.from_models(StrategyModel.objects.filter(id=strategy.id))[0]
    for item in strategy.items:
        item.query_configs[0].intelligent_detect["status"] = SDKDetectStatus.READY
        item.query_configs[0].save()
    before = [copy.deepcopy(item.query_configs[0].intelligent_detect) for item in strategy.items]
    strategy.items[1].query_configs[0].metric_field = "replacement"
    strategy.save(audit_operator="test")
    saved = Strategy.from_models(StrategyModel.objects.filter(id=strategy.id))[0]
    assert saved.items[0].query_configs[0].intelligent_detect == before[0]
    changed = saved.items[1].query_configs[0].intelligent_detect
    assert changed[BKFARA_RESOURCE] == KPI_BKM
    assert changed["status"] == SDKDetectStatus.PREPARING
    assert changed["preparation_id"] != before[1]["preparation_id"]


@pytest.mark.django_db
def test_partial_strict_save_leaves_other_items_on_their_routes(settings):
    from bkmonitor.strategy.partial_update import StrategyConfigUpdater

    settings.IS_ACCESS_BK_DATA = True
    settings.AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS = set()
    strategy = make_strategy("synthetic strict patch", plan=5, count=2)
    strategy.save(audit_operator="test")
    second = QueryConfigModel.objects.filter(strategy_id=strategy.id).order_by("id")[1]
    second.config["intelligent_detect"] = {"use_sdk": False, "data_flow_id": 123}
    second.save(update_fields=["config"])
    current = Strategy.from_models(StrategyModel.objects.filter(id=strategy.id))[0]
    first = current.items[0]
    algorithms = first.to_dict()["algorithms"]
    algorithms[0]["config"]["enable_week_compare"] = True
    plan = StrategyConfigUpdater.prepare(current, {"items": [{"id": first.id, "algorithms": algorithms}]})
    assert plan.candidate.items[1].query_configs[0].intelligent_detect == {"use_sdk": False, "data_flow_id": 123}

    queries = first.to_dict()["query_configs"]
    queries.append({**queries[0], "id": 0, "alias": "b"})
    with pytest.raises(ValidationError, match="严格模式"):
        StrategyConfigUpdater.prepare(current, {"items": [{"id": first.id, "query_configs": queries}]})


@pytest.mark.django_db
def test_partial_algorithm_replacement_clears_only_unsupported_strict_route(settings):
    from bkmonitor.strategy.partial_update import StrategyConfigUpdater

    settings.IS_ACCESS_BK_DATA = True
    settings.AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS = set()
    strategy = make_strategy("synthetic strict algorithm replacement", plan=5, count=2)
    strategy.save(audit_operator="test")
    current = Strategy.from_models(StrategyModel.objects.filter(id=strategy.id))[0]
    changed_item = current.items[0]
    replacement = changed_item.to_dict()["algorithms"]
    replacement[0]["type"] = AlgorithmModel.AlgorithmChoices.Threshold
    replacement[0]["config"] = []

    plan = StrategyConfigUpdater.prepare(
        current, {"items": [{"id": changed_item.id, "algorithms": replacement}]}
    )

    assert not plan.candidate.items[0].query_configs[0].intelligent_detect
    assert plan.candidate.items[1].query_configs[0].intelligent_detect[BKFARA_RESOURCE] == KPI_BKM
    assert plan.candidate.items[1].algorithms[0].config["service_name"] == "strict"


@pytest.mark.django_db
def test_full_save_migrates_only_changed_strict_kpi_item(settings):
    settings.IS_ACCESS_BK_DATA = True
    settings.AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS = set()
    settings.BK_DATA_PLAN_ID_INTELLIGENT_DETECTION = 87
    strategy = make_strategy("synthetic strict selective migration", plan=5, count=2)
    strategy.items[1].algorithms[0].type = AlgorithmModel.AlgorithmChoices.Threshold
    strategy.items[1].algorithms[0].config = []
    strategy.save(audit_operator="test")

    item_models = list(ItemModel.objects.filter(strategy_id=strategy.id).order_by("id"))
    first_item = item_models[0]
    first_item.time_delay = 37
    first_item.save(update_fields=["time_delay"])
    first_query = QueryConfigModel.objects.filter(item_id=first_item.id).first()
    first_query.config["intelligent_detect"] = {
        "use_sdk": False,
        "data_flow_id": 123,
        "result_table_id": "synthetic_output",
    }
    first_query.save(update_fields=["config"])
    first_algorithm = AlgorithmModel.objects.filter(item_id=first_item.id).first()
    first_algorithm.config = {"plan_id": 5, "args": {}}
    first_algorithm.save(update_fields=["config"])

    current = Strategy.from_models(StrategyModel.objects.filter(id=strategy.id))[0]
    changed_item = current.items[1]
    changed_item.algorithms[0].type = AlgorithmModel.AlgorithmChoices.IntelligentDetect
    changed_item.algorithms[0].config = {"plan_id": 5, "args": {}}
    current.save(audit_operator="test")

    saved = Strategy.from_models(StrategyModel.objects.filter(id=strategy.id))[0]
    retained_route = saved.items[0].query_configs[0].intelligent_detect
    migrated_route = saved.items[1].query_configs[0].intelligent_detect
    assert retained_route["data_flow_id"] == 123
    assert retained_route["use_sdk"] is False
    assert BKFARA_RESOURCE not in retained_route
    assert saved.items[0].time_delay == 37
    assert migrated_route["use_sdk"] is True
    assert migrated_route[BKFARA_RESOURCE] == KPI_BKM
    assert migrated_route["status"] == SDKDetectStatus.PREPARING
    assert saved.items[1].algorithms[0].config["service_name"] == "strict"


@pytest.mark.django_db
def test_strict_shared_query_is_rejected_on_save(settings):
    settings.IS_ACCESS_BK_DATA = True
    settings.AIOPS_KPI_STRICT_SDK_ROLLBACK_IDS = set()
    strategy = make_strategy("synthetic unsupported", plan=5, count=2)
    strategy.items[0].query_configs.append(copy.copy(strategy.items[0].query_configs[0]))
    with pytest.raises(ValidationError, match="严格模式"):
        strategy.save(audit_operator="test")

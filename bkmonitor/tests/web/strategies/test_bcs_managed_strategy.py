import pytest
from rest_framework.exceptions import ValidationError

from bkmonitor.models import ItemModel, QueryConfigModel, StrategyHistoryModel, StrategyLabel, StrategyModel
from bkmonitor.strategy.new_strategy import Strategy
from constants.data_source import DataSourceLabel, DataTypeLabel
from monitor_web.strategies.resources.public import DeleteStrategyLabelResource, StrategyLabelResource
from monitor_web.strategies.resources.v1 import BulkEditStrategyResource, DeleteStrategyConfigResource
from monitor_web.strategies.resources.v2 import (
    CloneStrategyV2Resource,
    DeleteStrategyV2Resource,
    SaveStrategyV2Resource,
    UpdatePartialStrategyV2Resource,
)

pytestmark = pytest.mark.django_db(databases="__all__")


@pytest.fixture
def managed(mocker):
    mocker.patch("monitor_web.strategies.resources.v2.get_global_user", return_value="test")
    strategy = StrategyModel.objects.create(
        bk_biz_id=1,
        scenario="kubernetes",
        type=StrategyModel.StrategyType.Monitor,
        name="synthetic",
        bcs_rule_key="rule",
        app="bcs",
        path="example.yaml",
        hash="digest",
        snippet="fragment",
    )
    item = ItemModel.objects.create(strategy_id=strategy.id, name="test", expression="a")
    QueryConfigModel.objects.create(
        strategy_id=strategy.id,
        item_id=item.id,
        data_source_label=DataSourceLabel.BK_MONITOR_COLLECTOR,
        data_type_label=DataTypeLabel.TIME_SERIES,
        alias="a",
        config={
            "result_table_id": "example",
            "metric_field": "count",
            "agg_method": "SUM",
            "agg_interval": 60,
            "agg_condition": [],
            "agg_dimension": [],
        },
    )
    return strategy


@pytest.mark.parametrize("legacy", [False, True])
def test_switch_preserves_import_and_history(managed, legacy):
    resource = BulkEditStrategyResource() if legacy else UpdatePartialStrategyV2Resource()
    ids_field = "id_list" if legacy else "ids"
    params = {"bk_biz_id": managed.bk_biz_id, ids_field: [managed.id], "edit_data": {"is_enabled": False}}
    assert resource.perform_request(params) == [managed.id]
    managed.refresh_from_db()
    assert not managed.is_enabled
    assert (managed.hash, managed.snippet, managed.bcs_rule_key) == ("digest", "fragment", "rule")
    assert not StrategyHistoryModel.objects.get(strategy_id=managed.id).content["is_enabled"]


@pytest.mark.parametrize(
    "edit_data",
    [
        {},
        {"notice_group_list": []},
        {"no_data_config": {"is_enabled": False}},
        {"is_enabled": False, "actions": []},
        {"strategy_config": {"labels": ["new"]}},
    ],
)
def test_reject_mixed_batch_before_any_edit(managed, edit_data):
    other = StrategyModel.objects.create(bk_biz_id=managed.bk_biz_id, scenario="os", name="ordinary")
    ids = [other.id, managed.id]
    for resource, id_field in [(BulkEditStrategyResource(), "id_list"), (UpdatePartialStrategyV2Resource(), "ids")]:
        with pytest.raises(ValidationError):
            resource.perform_request({"bk_biz_id": managed.bk_biz_id, id_field: ids, "edit_data": edit_data})
    assert not StrategyHistoryModel.objects.filter(strategy_id__in=ids).exists()
    assert not StrategyLabel.objects.filter(strategy_id__in=ids).exists()


def test_independent_label_and_legacy_delete_are_guarded(managed, mocker):
    params = {"bk_biz_id": managed.bk_biz_id, "strategy_id": managed.id, "label_name": "/label/"}
    for resource in (StrategyLabelResource(), DeleteStrategyLabelResource()):
        with pytest.raises(ValidationError):
            resource.perform_request(params)
    shields = mocker.patch("bkmonitor.models.Shield.objects.filter")
    with pytest.raises(ValidationError):
        DeleteStrategyConfigResource().perform_request({"bk_biz_id": managed.bk_biz_id, "id": managed.id})
    shields.assert_not_called()


def test_full_save_and_delete_check_persisted_ownership(managed):
    payload = Strategy.from_models([managed])[0].to_dict()
    payload.update(name="renamed", app="", path="", is_bcs_managed=False, edit_allowed=True)
    with pytest.raises(ValidationError):
        SaveStrategyV2Resource().perform_request(payload)
    other = StrategyModel.objects.create(bk_biz_id=managed.bk_biz_id, scenario="os", name="ordinary")
    with pytest.raises(ValidationError):
        DeleteStrategyV2Resource().perform_request({"bk_biz_id": managed.bk_biz_id, "ids": [other.id, managed.id]})
    managed.refresh_from_db()
    assert managed.name == "synthetic"
    assert StrategyModel.objects.filter(id=other.id).exists()


def test_clone_becomes_independent_strategy(managed):
    [clone_id] = CloneStrategyV2Resource().perform_request({"bk_biz_id": managed.bk_biz_id, "ids": [managed.id]})
    clone = StrategyModel.objects.get(id=clone_id)
    assert clone.id != managed.id
    assert not clone.bcs_rule_key and not clone.app and not clone.path
    assert Strategy.from_models([clone])[0].to_dict()["edit_allowed"]
    UpdatePartialStrategyV2Resource().perform_request(
        {"bk_biz_id": managed.bk_biz_id, "ids": [clone.id], "edit_data": {"labels": {"labels": ["custom"]}}}
    )
    assert StrategyLabel.objects.filter(strategy_id=clone.id, label_name="/custom/").exists()
    managed.refresh_from_db()
    assert managed.bcs_rule_key == "rule"
    assert not StrategyLabel.objects.filter(strategy_id=managed.id).exists()
    assert not Strategy.from_models([managed])[0].to_dict()["edit_allowed"]

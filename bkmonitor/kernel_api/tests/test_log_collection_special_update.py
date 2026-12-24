from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rest_framework.exceptions import PermissionDenied, ValidationError

from core.errors.api import BKAPIError
from core.errors.collecting import CollectConfigVersionChanged
from kernel_api.resource import log_collection_special_update as special_update_module
from kernel_api.resource.log_collection_special_update import (
    UpdateBkDataResource,
    UpdateCustomReportResource,
    UpdateThirdPartyESResource,
)
from kernel_api.unified_mcp.errors import build_mcp_error


@pytest.fixture(autouse=True)
def target_cluster(monkeypatch):
    cluster = {"enable_hot_warm": True, "setup_config": {}}
    monkeypatch.setattr(special_update_module, "resolve_storage_cluster", Mock(return_value=cluster))
    return cluster


@pytest.fixture(autouse=True)
def mock_storage_cluster_visibility(monkeypatch):
    validator = Mock()
    monkeypatch.setattr(special_update_module, "ensure_storage_clusters_visible", validator)
    return validator


@pytest.mark.parametrize(
    "serializer_class",
    [
        UpdateCustomReportResource.RequestSerializer,
        UpdateThirdPartyESResource.RequestSerializer,
        UpdateBkDataResource.RequestSerializer,
    ],
)
def test_update_business_ids_allow_negative_business_ids(serializer_class):
    assert serializer_class().fields["bk_biz_id"].run_validation(-2) == -2


@pytest.mark.parametrize(
    "changes",
    [
        {"retention": 14},
        {"allocation_min_days": 0},
        {"storage_replies": 0},
        {"es_shards": 2},
        {"storage_cluster_type": "es"},
        {"etl_config": "sample"},
        {"etl_params": {}},
        {"fields": []},
        {"sort_fields": []},
        {"target_fields": []},
        {"is_display": True, "retention": 30},
    ],
)
def test_custom_report_rejects_changes_ignored_without_storage_cluster(monkeypatch, changes):
    client = Mock()
    monkeypatch.setattr(special_update_module, "api", SimpleNamespace(log_search=client))
    monkeypatch.setattr("kernel_api.resource.mcp_response.is_mcp_request", lambda: True)
    with pytest.raises(ValidationError) as error:
        UpdateCustomReportResource().request(
            bk_biz_id=2, collector_config_id=21, collector_config_name="custom", confirm=True, **changes
        )
    assert "storage_cluster_id" in error.value.detail
    client.data_bus_collectors.assert_not_called()
    client.update_custom_report.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"is_display": True},
        {"category_id": "other", "description": "edited"},
        {"category_id": "other", "description": "", "is_display": False},
        {"storage_cluster_id": 3, "retention": 14, "allocation_min_days": 0, "storage_replies": 0, "es_shards": 2},
    ],
)
def test_update_custom_report_forwards_parent_index_set_ids(monkeypatch, changes):
    current = {"category_id": "application", "description": "original", "is_display": False}
    update_custom_report = Mock(return_value=True)
    monkeypatch.setattr(
        special_update_module,
        "api",
        SimpleNamespace(
            log_search=SimpleNamespace(
                data_bus_collectors=Mock(
                    return_value={
                        "bk_biz_id": 2,
                        "collector_scenario_id": "custom",
                        "custom_type": "log",
                        "storage_cluster_id": 3,
                        **current,
                    }
                ),
                update_custom_report=update_custom_report,
            )
        ),
    )
    serializer = UpdateCustomReportResource.RequestSerializer(
        data={
            "bk_biz_id": 2,
            "collector_config_id": 21,
            "collector_config_name": "custom",
            "parent_index_set_ids": [11, 12],
            **changes,
            "confirm": True,
        }
    )
    assert serializer.is_valid(), serializer.errors

    result = UpdateCustomReportResource().perform_request(serializer.validated_data)

    assert result == {
        "collector_config_id": 21,
        "updated": True,
    }
    payload = update_custom_report.call_args.kwargs
    for key, value in changes.items():
        assert payload[key] == value
    omitted = current.keys() - changes.keys()
    assert omitted.isdisjoint(payload)
    assert set(payload.get("preserve_base_fields", [])) == omitted
    assert payload["parent_index_set_ids"] == [11, 12]
    assert payload["enforce_permission"] is True


@pytest.fixture
def custom_report(monkeypatch):
    client = Mock()
    client.data_bus_collectors.return_value = {
        "bk_biz_id": 2,
        "collector_scenario_id": "custom",
        "custom_type": "log",
        "category_id": "application",
        "description": "original",
        "is_display": False,
        "storage_cluster_id": 3,
        "storage_cluster_type": "elasticsearch",
        "retention": 30,
        "allocation_min_days": 4,
        "storage_replies": 2,
        "storage_shards_nums": 5,
        "target_fields": ["host"],
    }
    monkeypatch.setattr(special_update_module, "api", SimpleNamespace(log_search=client))
    monkeypatch.setattr("kernel_api.resource.mcp_response.is_mcp_request", lambda: True)
    return client


def update_custom_storage(**changes):
    return UpdateCustomReportResource().request(
        bk_biz_id=2,
        collector_config_id=21,
        collector_config_name="custom",
        storage_cluster_id=3,
        confirm=True,
        **changes,
    )


@pytest.mark.parametrize("code", ["3631214", 3631214])
def test_custom_report_storage_conflict_returns_refresh_hint(custom_report, code):
    custom_report.update_custom_report.side_effect = BKAPIError(result={"code": code, "message": "upstream detail"})
    with pytest.raises(CollectConfigVersionChanged) as error:
        update_custom_storage(retention=14)
    status, _, message, data = build_mcp_error(error.value)
    assert status == 409
    assert data["error_code"] == CollectConfigVersionChanged.code
    assert "刷新" in message and "重试" in message
    assert "upstream detail" not in message
    custom_report.update_custom_report.assert_called_once()


def test_custom_report_unrelated_upstream_error_is_not_a_storage_conflict(custom_report):
    failure = BKAPIError(result={"code": "3600400", "message": "invalid input"})
    custom_report.update_custom_report.side_effect = failure
    with pytest.raises(BKAPIError) as error:
        update_custom_storage(retention=14)
    assert error.value is failure


def test_custom_report_preserves_doris_retention_when_updating_sort_fields(custom_report):
    current = custom_report.data_bus_collectors.return_value
    current.update(
        storage_cluster_type="doris", allocation_min_days=None, storage_replies=None, storage_shards_nums=None
    )
    update_custom_storage(sort_fields=["time"])
    payload = custom_report.update_custom_report.call_args.kwargs
    assert payload["retention"] == 30
    assert payload["sort_fields"] == ["time"]
    assert "target_fields" not in payload
    assert "es_shards" not in payload
    assert "allocation_min_days" not in payload
    assert payload["preserve_storage_fields"] == ["retention"]


def test_custom_report_omits_unchanged_index_fields_and_keeps_explicit_empty_lists(custom_report):
    custom_report.data_bus_collectors.return_value.update(sort_fields=["time"], clean_template_id=9)
    update_custom_storage(retention=20)
    payload = custom_report.update_custom_report.call_args.kwargs
    assert "target_fields" not in payload
    assert "sort_fields" not in payload
    assert "require_unbound_template" not in payload
    update_custom_storage(sort_fields=[], target_fields=[])
    payload = custom_report.update_custom_report.call_args.kwargs
    assert payload["target_fields"] == payload["sort_fields"] == []
    assert payload["preserve_storage_fields"] == ["retention", "allocation_min_days", "storage_replies", "es_shards"]


def test_custom_report_rejects_clean_changes_on_bound_template(custom_report):
    custom_report.data_bus_collectors.return_value["clean_template_id"] = 9
    with pytest.raises(ValidationError, match="解除关联"):
        update_custom_storage(
            etl_config="bk_log_json",
            etl_params={"retain_original_text": True},
            fields=[{"field_name": "key", "field_type": "string", "is_delete": False}],
        )
    custom_report.update_custom_report.assert_not_called()


@pytest.mark.parametrize(
    ("current_id", "changes"),
    [(2, {}), (2, {"allocation_min_days": 2}), (3, {"allocation_min_days": 2})],
)
def test_custom_report_checks_target_tiering_before_any_write(monkeypatch, custom_report, current_id, changes):
    custom_report.data_bus_collectors.return_value["storage_cluster_id"] = current_id
    resolve = Mock(return_value={"enable_hot_warm": False})
    monkeypatch.setattr(special_update_module, "resolve_storage_cluster", resolve)
    with pytest.raises(ValidationError, match="allocation_min_days"):
        update_custom_storage(description="edited", **changes)
    resolve.assert_called_once_with(2, 3)
    custom_report.update_custom_report.assert_not_called()


def test_custom_report_allows_explicit_zero_when_switching_to_non_tiered_cluster(monkeypatch, custom_report):
    custom_report.data_bus_collectors.return_value["storage_cluster_id"] = 2
    monkeypatch.setattr(special_update_module, "resolve_storage_cluster", Mock(return_value={"enable_hot_warm": False}))
    update_custom_storage(allocation_min_days=0)
    assert custom_report.update_custom_report.call_args.kwargs["allocation_min_days"] == 0


def test_custom_report_checks_target_limits_before_switch(monkeypatch, custom_report):
    custom_report.data_bus_collectors.return_value["storage_cluster_id"] = 2
    cluster = {"enable_hot_warm": True, "setup_config": {"retention_days_max": 10}}
    monkeypatch.setattr(special_update_module, "resolve_storage_cluster", Mock(return_value=cluster))
    with pytest.raises(ValidationError, match="retention"):
        update_custom_storage()
    custom_report.update_custom_report.assert_not_called()


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"retention": 2}, "allocation_min_days"),
        ({"es_shards": 6}, "es_shards"),
        ({"storage_replies": 3}, "storage_replies"),
        ({"retention": 31}, "retention"),
    ],
)
def test_same_cluster_validates_merged_storage_before_write(custom_report, target_cluster, changes, field):
    target_cluster["setup_config"] = {"retention_days_max": 30, "number_of_replicas_max": 2, "es_shards_max": 5}
    with pytest.raises(ValidationError) as exc:
        update_custom_storage(**changes)
    assert field in exc.value.detail
    custom_report.update_custom_report.assert_not_called()


def test_custom_report_requires_retention_even_for_doris(custom_report):
    custom_report.data_bus_collectors.return_value.update(storage_cluster_type="doris", retention=None)
    with pytest.raises(ValidationError) as error:
        update_custom_storage(sort_fields=["time"])
    assert "retention" in error.value.detail
    custom_report.update_custom_report.assert_not_called()


@pytest.mark.parametrize(("cluster_id", "cluster_type"), [(3, "elasticsearch"), (4, "doris")])
def test_custom_report_only_skips_missing_es_settings_for_current_doris(custom_report, cluster_id, cluster_type):
    custom_report.data_bus_collectors.return_value.update(
        storage_cluster_id=cluster_id, storage_cluster_type=cluster_type, storage_shards_nums=None
    )
    with pytest.raises(ValidationError) as error:
        update_custom_storage(storage_cluster_type="doris")
    assert "es_shards" in error.value.detail
    custom_report.update_custom_report.assert_not_called()


@pytest.mark.parametrize("explicit", [True, False])
def test_custom_report_preserves_es_settings_and_zero_values(custom_report, explicit):
    changes = {"allocation_min_days": 0, "storage_replies": 0}
    if not explicit:
        custom_report.data_bus_collectors.return_value.update(changes)
    update_custom_storage(retention=14, **(changes if explicit else {}))
    payload = custom_report.update_custom_report.call_args.kwargs
    assert payload["retention"] == 14
    assert payload["allocation_min_days"] == payload["storage_replies"] == 0
    assert payload["es_shards"] == 5
    assert payload["preserve_storage_fields"] == (
        ["es_shards"] if explicit else ["allocation_min_days", "storage_replies", "es_shards"]
    )
    assert "storage_shards_nums" not in payload
    assert "etl_config" not in payload


def test_custom_report_only_marks_inherited_storage_values(custom_report):
    update_custom_storage(retention=14, allocation_min_days=0, es_shards=5, storage_replies=0)
    assert "preserve_storage_fields" not in custom_report.update_custom_report.call_args.kwargs
    with pytest.raises(ValidationError) as error:
        update_custom_storage(preserve_storage_fields=[])
    assert "preserve_storage_fields" in error.value.detail
    custom_report.update_custom_report.assert_called_once()


@pytest.mark.parametrize(
    ("field", "value", "error_key"),
    [
        ("retention", None, "retention"),
        ("retention", 0, "retention"),
        ("allocation_min_days", None, "allocation_min_days"),
        ("storage_replies", -1, "storage_replies"),
        ("storage_shards_nums", 0, "es_shards"),
    ],
)
def test_custom_report_rejects_unknown_storage_settings(custom_report, field, value, error_key):
    custom_report.data_bus_collectors.return_value[field] = value
    with pytest.raises(ValidationError) as error:
        update_custom_storage(sort_fields=["time"])
    assert error_key in error.value.detail
    custom_report.update_custom_report.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {"etl_config": "bk_log_json"},
        {"etl_params": {"retain_original_text": False}},
        {"fields": []},
        {"etl_config": "bk_log_json", "etl_params": {}, "fields": [{"field_name": "key"}]},
        {"etl_config": "bk_log_json", "etl_params": {"retain_original_text": False}, "fields": []},
        {"etl_params": {"retain_original_text": True}, "fields": [{"field_name": "key"}]},
    ],
)
def test_custom_report_rejects_incomplete_clean_config_before_write(custom_report, changes):
    with pytest.raises(ValidationError) as error:
        update_custom_storage(**changes)
    assert "etl_config" in error.value.detail
    custom_report.data_bus_collectors.assert_not_called()
    custom_report.update_custom_report.assert_not_called()


def test_custom_report_forwards_complete_clean_config(custom_report):
    changes = {
        "etl_config": "bk_log_json",
        "etl_params": {"retain_original_text": False},
        "fields": [{"field_name": "key", "field_type": "string", "is_delete": False}],
    }
    update_custom_storage(**changes)
    payload = custom_report.update_custom_report.call_args.kwargs
    assert payload["require_unbound_template"] is True
    assert all(payload[key] == value for key, value in changes.items())
    assert payload["retention"] == 30
    assert payload["allocation_min_days"] == 4
    assert payload["storage_replies"] == 2
    assert payload["es_shards"] == 5


@pytest.mark.parametrize("description", ["", None, "existing"])
def test_custom_report_leaves_omitted_fields_to_locked_update(custom_report, description):
    current = custom_report.data_bus_collectors.return_value
    current["description"] = description
    current.pop("is_display")
    UpdateCustomReportResource().request(
        bk_biz_id=2, collector_config_id=21, collector_config_name="custom", confirm=True
    )
    payload = custom_report.update_custom_report.call_args.kwargs
    assert set(payload["preserve_base_fields"]) == {"category_id", "description", "is_display"}
    assert set(payload["preserve_base_fields"]).isdisjoint(payload)


def test_custom_report_rejects_user_supplied_preservation_flags(custom_report):
    with pytest.raises(ValidationError) as error:
        update_custom_storage(preserve_base_fields=["description"])
    assert "preserve_base_fields" in error.value.detail
    custom_report.data_bus_collectors.assert_not_called()
    custom_report.update_custom_report.assert_not_called()


def test_update_third_party_es_forwards_space_and_parent_index_set_ids(monkeypatch):
    update_index_set = Mock(
        return_value={
            "index_set_id": 51,
            "index_set_name": "external-es-updated",
            "scenario_id": "es",
            "space_uid": "bkcc__2",
            "storage_cluster_id": 61,
        }
    )
    monkeypatch.setattr(
        special_update_module,
        "api",
        SimpleNamespace(
            log_search=SimpleNamespace(
                get_index_set=Mock(return_value={"index_set_id": 51, "scenario_id": "es", "space_uid": "bkcc__2"}),
                update_index_set=update_index_set,
            )
        ),
    )
    serializer = UpdateThirdPartyESResource.RequestSerializer(
        data={
            "bk_biz_id": 2,
            "index_set_id": 51,
            "index_set_name": "external-es-updated",
            "storage_cluster_id": 61,
            "indexes": [{"result_table_id": "logs-*"}],
            "time_field": "@timestamp",
            "time_field_type": "date",
            "time_field_unit": None,
            "category_id": "application",
            "is_trace_log": False,
            "target_fields": [],
            "sort_fields": [],
            "parent_index_set_ids": [11, 12],
            "confirm": True,
        }
    )
    assert serializer.is_valid(), serializer.errors

    result = UpdateThirdPartyESResource().perform_request(serializer.validated_data)

    assert result["index_set_id"] == 51
    assert update_index_set.call_args.kwargs["space_uid"] == "bkcc__2"
    assert update_index_set.call_args.kwargs["scenario_id"] == "es"
    assert update_index_set.call_args.kwargs["indexes"] == [{"result_table_id": "logs-*", "bk_biz_id": 2}]
    assert update_index_set.call_args.kwargs["parent_index_set_ids"] == [11, 12]
    assert update_index_set.call_args.kwargs["enforce_permission"] is True


def test_update_third_party_es_leaves_parent_index_set_ids_unchanged_when_omitted(monkeypatch):
    update_index_set = Mock(return_value={})
    monkeypatch.setattr(
        special_update_module,
        "api",
        SimpleNamespace(
            log_search=SimpleNamespace(
                get_index_set=Mock(return_value={"index_set_id": 51, "scenario_id": "es", "space_uid": "bkcc__2"}),
                update_index_set=update_index_set,
            )
        ),
    )
    serializer = UpdateThirdPartyESResource.RequestSerializer(
        data={
            "bk_biz_id": 2,
            "index_set_id": 51,
            "index_set_name": "external-es-updated",
            "storage_cluster_id": 61,
            "indexes": [{"result_table_id": "logs-*"}],
            "time_field": "@timestamp",
            "time_field_type": "date",
            "time_field_unit": None,
            "category_id": "application",
            "is_trace_log": False,
            "target_fields": [],
            "sort_fields": [],
            "confirm": True,
        }
    )
    assert serializer.is_valid(), serializer.errors

    UpdateThirdPartyESResource().perform_request(serializer.validated_data)

    assert "parent_index_set_ids" not in update_index_set.call_args.kwargs


def test_update_bkdata_forwards_space_and_result_tables(monkeypatch):
    update_index_set = Mock(
        return_value={
            "index_set_id": 61,
            "index_set_name": "bkdata-updated",
            "scenario_id": "bkdata",
            "space_uid": "bkcc__2",
        }
    )
    monkeypatch.setattr(
        special_update_module,
        "api",
        SimpleNamespace(
            log_search=SimpleNamespace(
                get_index_set=Mock(return_value={"index_set_id": 61, "scenario_id": "bkdata", "space_uid": "bkcc__2"}),
                update_index_set=update_index_set,
            )
        ),
    )
    serializer = UpdateBkDataResource.RequestSerializer(
        data={
            "bk_biz_id": 2,
            "index_set_id": 61,
            "index_set_name": "bkdata-updated",
            "indexes": [{"result_table_id": "2_rt_a"}],
            "time_field": "dtEventTime",
            "time_field_type": "date",
            "time_field_unit": None,
            "category_id": "application",
            "is_trace_log": True,
            "target_fields": ["host"],
            "sort_fields": ["dtEventTime"],
            "parent_index_set_ids": [11],
            "confirm": True,
        }
    )
    assert serializer.is_valid(), serializer.errors

    result = UpdateBkDataResource().perform_request(serializer.validated_data)

    assert result["index_set_id"] == 61
    assert update_index_set.call_args.kwargs["space_uid"] == "bkcc__2"
    assert update_index_set.call_args.kwargs["scenario_id"] == "bkdata"
    assert update_index_set.call_args.kwargs["indexes"] == [{"result_table_id": "2_rt_a", "bk_biz_id": 2}]
    assert update_index_set.call_args.kwargs["parent_index_set_ids"] == [11]
    assert update_index_set.call_args.kwargs["category_id"] == "application"
    assert update_index_set.call_args.kwargs["is_trace_log"] is True
    assert update_index_set.call_args.kwargs["time_field"] == "dtEventTime"
    assert update_index_set.call_args.kwargs["time_field_type"] == "date"
    assert update_index_set.call_args.kwargs["time_field_unit"] is None
    assert update_index_set.call_args.kwargs["target_fields"] == ["host"]
    assert update_index_set.call_args.kwargs["sort_fields"] == ["dtEventTime"]
    assert update_index_set.call_args.kwargs["enforce_permission"] is True


def test_update_index_set_rejects_cross_business_detail(monkeypatch):
    update_index_set = Mock()
    monkeypatch.setattr(
        special_update_module,
        "api",
        SimpleNamespace(
            log_search=SimpleNamespace(
                get_index_set=Mock(return_value={"index_set_id": 51, "scenario_id": "es", "space_uid": "bkcc__3"}),
                update_index_set=update_index_set,
            )
        ),
    )
    serializer = UpdateThirdPartyESResource.RequestSerializer(
        data={
            "bk_biz_id": 2,
            "index_set_id": 51,
            "index_set_name": "external-es",
            "storage_cluster_id": 61,
            "indexes": [{"result_table_id": "logs-*"}],
            "time_field": "@timestamp",
            "time_field_type": "date",
            "time_field_unit": None,
            "category_id": "application",
            "is_trace_log": False,
            "target_fields": [],
            "sort_fields": [],
            "confirm": True,
        }
    )
    assert serializer.is_valid(), serializer.errors

    with pytest.raises(PermissionDenied):
        UpdateThirdPartyESResource().perform_request(serializer.validated_data)

    update_index_set.assert_not_called()


def test_update_index_set_rejects_access_type_mismatch(monkeypatch):
    update_index_set = Mock()
    monkeypatch.setattr(
        special_update_module,
        "api",
        SimpleNamespace(
            log_search=SimpleNamespace(
                get_index_set=Mock(return_value={"index_set_id": 51, "scenario_id": "bkdata", "space_uid": "bkcc__2"}),
                update_index_set=update_index_set,
            )
        ),
    )
    serializer = UpdateThirdPartyESResource.RequestSerializer(
        data={
            "bk_biz_id": 2,
            "index_set_id": 51,
            "index_set_name": "not-es",
            "storage_cluster_id": 61,
            "indexes": [{"result_table_id": "logs-*"}],
            "time_field": "@timestamp",
            "time_field_type": "date",
            "time_field_unit": None,
            "category_id": "application",
            "is_trace_log": False,
            "target_fields": [],
            "sort_fields": [],
            "confirm": True,
        }
    )
    assert serializer.is_valid(), serializer.errors

    with pytest.raises(ValidationError):
        UpdateThirdPartyESResource().perform_request(serializer.validated_data)

    update_index_set.assert_not_called()


def test_update_bkdata_requires_time_field():
    serializer = UpdateBkDataResource.RequestSerializer(
        data={
            "bk_biz_id": 2,
            "index_set_id": 61,
            "index_set_name": "bkdata",
            "indexes": [{"result_table_id": "2_rt_a"}],
            "confirm": True,
        }
    )

    assert not serializer.is_valid()
    assert "time_field" in serializer.errors


def test_update_bkdata_rejects_cross_business_index(monkeypatch):
    serializer = UpdateBkDataResource.RequestSerializer(
        data={
            "bk_biz_id": 2,
            "index_set_id": 61,
            "index_set_name": "bkdata",
            "indexes": [{"result_table_id": "3_rt_a", "bk_biz_id": 3}],
            "time_field": "dtEventTime",
            "time_field_type": "date",
            "time_field_unit": None,
            "category_id": "application",
            "is_trace_log": False,
            "target_fields": [],
            "sort_fields": [],
            "confirm": True,
        }
    )

    assert not serializer.is_valid()
    assert "indexes" in serializer.errors

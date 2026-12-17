from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rest_framework.exceptions import PermissionDenied, ValidationError

from bkmonitor.iam import ActionEnum
from core.drf_resource import api
from kernel_api.resource.log_collection_clean_config import (
    SUPPORTED_ETL_CONFIGS,
    UpdateLogCollectorCleanConfigResource,
    UpdateLogCollectorStorageResource,
    build_clean_config_readback,
)
from kernel_api.views.v4.log_collection_clean_config import (
    CanonicalBusinessActionPermission,
    LogCollectionCleanConfigViewSet,
)


def build_request_data(**overrides):
    data = {
        "bk_biz_id": 7,
        "collector_config_id": 101,
        "table_id": "app_log",
        "etl_config": "bk_log_text",
        "etl_params": {},
        "fields": [],
        "storage_cluster_id": 501,
        "retention": 7,
        "allocation_min_days": 0,
        "storage_replies": 0,
        "es_shards": 1,
        "confirm": True,
    }
    data.update(overrides)
    return data


@pytest.mark.parametrize(
    "field",
    [
        "etl_config",
        "etl_params",
        "fields",
        "storage_cluster_id",
        "retention",
        "allocation_min_days",
        "storage_replies",
        "es_shards",
    ],
)
def test_request_serializer_rejects_missing_clean_or_storage_fields(field):
    data = build_request_data()
    data.pop(field)

    serializer = UpdateLogCollectorCleanConfigResource.RequestSerializer(data=data)

    assert not serializer.is_valid()
    assert field in serializer.errors


def test_request_serializer_requires_explicit_confirmation():
    serializer = UpdateLogCollectorCleanConfigResource.RequestSerializer(data=build_request_data(confirm=False))

    assert not serializer.is_valid()
    assert "confirm" in serializer.errors


def test_request_serializer_preserves_explicit_empty_zero_and_false_values():
    serializer = UpdateLogCollectorCleanConfigResource.RequestSerializer(
        data=build_request_data(
            etl_config="bk_log_delimiter",
            etl_params={"separator": "", "retain_original_text": False},
            fields=[
                {
                    "field_index": 0,
                    "field_name": "",
                    "field_type": "",
                    "is_analyzed": False,
                    "is_delete": True,
                    "value": 0,
                }
            ],
            allocation_min_days=0,
            storage_replies=0,
        )
    )

    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["etl_params"] == {
        "separator": "",
        "retain_original_text": False,
    }
    assert serializer.validated_data["fields"][0]["field_index"] == 0
    assert serializer.validated_data["fields"][0]["is_analyzed"] is False
    assert serializer.validated_data["fields"][0]["value"] == 0
    assert serializer.validated_data["allocation_min_days"] == 0
    assert serializer.validated_data["storage_replies"] == 0


def test_request_serializer_rejects_template_and_custom_clean_capabilities():
    template_serializer = UpdateLogCollectorCleanConfigResource.RequestSerializer(
        data=build_request_data(template_id=123)
    )
    custom_serializer = UpdateLogCollectorCleanConfigResource.RequestSerializer(
        data=build_request_data(etl_config="custom")
    )

    assert not template_serializer.is_valid()
    assert "template_id" in template_serializer.errors
    assert not custom_serializer.is_valid()
    assert "etl_config" in custom_serializer.errors
    assert "custom" not in SUPPORTED_ETL_CONFIGS


def test_update_clean_config_forwards_complete_payload_and_returns_readback(monkeypatch):
    before = {"collector_config_id": 101, "bk_biz_id": 7, "table_id": "app_log"}
    after = {
        "collector_config_id": 101,
        "bk_biz_id": 7,
        "etl_config": "bk_log_delimiter",
        "etl_params": '{"separator": "", "retain_original_text": false}',
        "fields": '[{"field_name": "message", "field_type": "string", "is_delete": false}]',
        "storage_cluster_id": 501,
        "storage_cluster_name": "es-log",
        "storage_display_name": "日志 ES",
        "storage_cluster_type": "elasticsearch",
        "retention": 7,
        "allocation_min_days": 0,
        "storage_replies": 0,
        "storage_shards_nums": 1,
        "index_set_id": 301,
        "table_id_prefix": "7_bklog_",
        "table_id": "app_log",
        "sort_fields": '["dtEventTimeStamp"]',
        "target_fields": [],
    }
    get_collector = Mock(side_effect=[before, after])
    update_clean_config = Mock(
        return_value={
            "etl_config": "bk_log_delimiter",
            "index_set_id": 301,
            "scenario_id": "log",
            "storage_cluster_id": 501,
            "retention": 7,
            "es_shards": 1,
        }
    )
    monkeypatch.setattr(api.log_search, "data_bus_collectors", get_collector)
    monkeypatch.setattr(api.log_search, "update_log_collector_clean_config", update_clean_config)
    monkeypatch.setattr(
        "kernel_api.resource.log_collection_clean_config.get_request_username",
        lambda: "alice",
    )
    serializer = UpdateLogCollectorCleanConfigResource.RequestSerializer(
        data=build_request_data(
            etl_config="bk_log_delimiter",
            etl_params={"separator": "", "retain_original_text": False},
            fields=[
                {
                    "field_name": "message",
                    "field_type": "string",
                    "is_delete": False,
                    "is_analyzed": False,
                }
            ],
        )
    )
    assert serializer.is_valid(), serializer.errors

    result = UpdateLogCollectorCleanConfigResource().perform_request(serializer.validated_data)

    update_clean_config.assert_called_once_with(
        collector_config_id=101,
        enforce_permission=True,
        require_unbound_template=True,
        sync_result_table=True,
        bk_username="alice",
        table_id="app_log",
        etl_config="bk_log_delimiter",
        etl_params={"separator": "", "retain_original_text": False},
        fields=[
            {
                "field_name": "message",
                "field_type": "string",
                "is_delete": False,
                "is_analyzed": False,
            }
        ],
        storage_cluster_id=501,
        retention=7,
        allocation_min_days=0,
        storage_replies=0,
        es_shards=1,
    )
    assert get_collector.call_count == 2
    assert result["requested_by"] == "alice"
    assert result["ignored_fields"] == []
    assert result["readback"]["clean_config"]["etl_params"]["retain_original_text"] is False
    assert result["readback"]["storage"]["allocation_min_days"] == 0
    assert result["readback"]["storage"]["storage_replies"] == 0
    assert result["readback"]["index_set"]["index_set_id"] == 301
    assert result["status_query"] == {
        "tool": "get_log_collector",
        "arguments": {"bk_biz_id": 7, "collector_config_id": 101},
        "retry_after_seconds": 5,
    }


def test_full_replacement_rejects_bound_template_but_storage_update_keeps_it(storage_backend):
    collector, _, _, write = storage_backend
    collector["clean_template_id"] = 9
    with pytest.raises(ValidationError, match="解除关联"):
        UpdateLogCollectorCleanConfigResource().perform_request(build_request_data())
    write.assert_not_called()
    update_storage(retention=6)
    assert write.call_args.kwargs["storage_only"] is True


def test_update_clean_config_rejects_cross_business_before_write(monkeypatch):
    monkeypatch.setattr(
        api.log_search,
        "data_bus_collectors",
        Mock(return_value={"collector_config_id": 101, "bk_biz_id": 8}),
    )
    update_clean_config = Mock()
    monkeypatch.setattr(api.log_search, "update_log_collector_clean_config", update_clean_config)
    monkeypatch.setattr(
        "kernel_api.resource.log_collection_clean_config.get_request_username",
        lambda: "alice",
    )

    with pytest.raises(PermissionDenied):
        UpdateLogCollectorCleanConfigResource().perform_request(build_request_data())

    update_clean_config.assert_not_called()


def test_update_clean_config_rejects_result_table_rename_before_write(monkeypatch):
    monkeypatch.setattr(
        api.log_search,
        "data_bus_collectors",
        Mock(return_value={"collector_config_id": 101, "bk_biz_id": 7, "table_id": "current_table"}),
    )
    update_clean_config = Mock()
    monkeypatch.setattr(api.log_search, "update_log_collector_clean_config", update_clean_config)
    monkeypatch.setattr(
        "kernel_api.resource.log_collection_clean_config.get_request_username",
        lambda: "alice",
    )

    with pytest.raises(ValidationError, match="cannot rename"):
        UpdateLogCollectorCleanConfigResource().perform_request(build_request_data(table_id="new_table"))

    update_clean_config.assert_not_called()


def test_update_clean_config_requires_resolved_request_user(monkeypatch):
    monkeypatch.setattr(
        "kernel_api.resource.log_collection_clean_config.get_request_username",
        lambda: "",
    )
    get_collector = Mock()
    monkeypatch.setattr(api.log_search, "data_bus_collectors", get_collector)

    with pytest.raises(PermissionDenied):
        UpdateLogCollectorCleanConfigResource().perform_request(build_request_data())

    get_collector.assert_not_called()


def test_clean_config_view_requires_manage_collection_permission():
    permissions = LogCollectionCleanConfigViewSet().get_permissions()

    assert len(permissions) == 1
    assert permissions[0].actions == [ActionEnum.MANAGE_COLLECTION]


def test_clean_config_permission_rejects_conflicting_business_context():
    permission = CanonicalBusinessActionPermission([ActionEnum.MANAGE_COLLECTION])
    request = SimpleNamespace(
        method="POST",
        data={"bk_biz_id": 7},
        query_params={},
        biz_id=8,
    )

    assert permission.has_permission(request, None) is False


def test_build_clean_config_readback_handles_non_json_values_without_leaking_unrelated_fields():
    result = build_clean_config_readback(
        {
            "collector_config_id": 101,
            "bk_biz_id": 7,
            "etl_params": "not-json",
            "fields": None,
            "raw_config": {"template_id": 1},
        }
    )

    assert result["clean_config"]["etl_params"] == {}
    assert result["clean_config"]["fields"] == []
    assert "raw_config" not in result


@pytest.mark.parametrize("etl_config", ["bk_log_text", "bk_log_json", "bk_log_regexp", "bk_log_delimiter"])
def test_clean_config_sanitizes_echoed_builtins_but_keeps_log_time_collisions(etl_config):
    collector = {
        "etl_config": etl_config,
        "fields": [{"field_name": name, "is_built_in": True} for name in ("path", "log", "time")],
    }
    fields = [
        {"field_name": "PATH", "is_built_in": False},
        {"alias_name": "__ext"},
        {"field_name": "serverIp"},
        {"field_name": "log", "is_built_in": True},
        {"field_name": "log"},
        {"field_name": "time"},
        {"field_name": "path", "alias_name": "user_path"},
    ]
    prepared, ignored = UpdateLogCollectorCleanConfigResource().prepare_write(
        collector, 7, build_request_data(etl_config=etl_config, fields=fields)
    )
    assert prepared["fields"] == ([] if etl_config == "bk_log_text" else fields[-3:])
    if etl_config == "bk_log_text":
        assert len(ignored) == len(fields)
        assert all(item["reason"] == "bk_log_text_ignores_fields" for item in ignored)
    else:
        assert ignored == [
            {"field_name": "PATH", "alias_name": "", "reason": "built_in_field"},
            {"field_name": "", "alias_name": "__ext", "reason": "built_in_field"},
            {"field_name": "serverIp", "alias_name": "", "reason": "built_in_field"},
            {"field_name": "log", "alias_name": "", "reason": "built_in_field"},
        ]
    assert build_clean_config_readback(collector)["clean_config"]["fields"] == []


@pytest.mark.parametrize(
    "options,invalid",
    [
        ({}, "non_field_errors"),
        ({"es_shards": 0}, "es_shards"),
        ({"fields": []}, "fields"),
        ({"storage_cluster_id": 501, "confirm": False}, "confirm"),
        ({"sync_result_table": False}, "sync_result_table"),
    ],
)
def test_storage_serializer_rejects_empty_or_out_of_scope_write(options, invalid):
    data = {"collector_config_id": 101, "bk_biz_id": 7, "confirm": True, **options}
    serializer = UpdateLogCollectorStorageResource.RequestSerializer(data=data)
    assert not serializer.is_valid()
    assert invalid in serializer.errors


@pytest.fixture
def storage_backend(monkeypatch):
    collector = {
        "bk_biz_id": 7,
        "collector_config_id": 101,
        "table_id": "app_log",
        "etl_config": "bk_log_json",
        "storage_cluster_id": "501",
        "retention": 5,
        "storage_shards_nums": 2,
        "storage_replies": 1,
        "allocation_min_days": 1,
        "etl_params": '{"retain_extra_json": true, "ext_json_config": {"expand_depth": 2, "other": 1},'
        '"metadata_fields": [{"field_name": "part", "value": "", "metadata_type": "path", "other": 1}],'
        '"other": 1}',
        "fields": '[{"field_name": "level", "option": {}, "other": 1}, {"field_name": "path", "is_built_in": true}]',
    }
    cluster = {
        "storage_cluster_id": 501,
        "enable_hot_warm": True,
        "setup_config": {
            "retention_days_default": 7,
            "number_of_replicas_default": 0,
            "es_shards_default": 1,
            "retention_days_max": 7,
            "number_of_replicas_max": 1,
            "es_shards_max": 2,
        },
    }
    read = Mock(return_value=collector)
    write = Mock(return_value={"retention": 7})
    monkeypatch.setattr("kernel_api.resource.log_collection_clean_config.get_request_username", lambda: "tester")
    monkeypatch.setattr(api.log_search, "bk_log_search_cluster_groups", Mock(return_value=[cluster]))
    monkeypatch.setattr(api.log_search, "data_bus_collectors", read)
    monkeypatch.setattr(api.log_search, "update_log_collector_clean_config", write)
    return collector, cluster, read, write


def update_storage(**options):
    serializer = UpdateLogCollectorStorageResource.RequestSerializer(
        data={"collector_config_id": 101, "bk_biz_id": 7, "confirm": True, **options}
    )
    assert serializer.is_valid(), serializer.errors
    return UpdateLogCollectorStorageResource().perform_request(serializer.validated_data)


@pytest.mark.parametrize(
    "switched,current_retention,expected_retention",
    [
        (False, 5, 5),
        (True, 5, 5),
        (True, None, 7),
    ],
)
def test_storage_write_sends_storage_only_without_overwriting_clean_config(
    storage_backend, switched, current_retention, expected_retention
):
    collector, _, read, write = storage_backend
    collector["retention"] = current_retention
    if switched:
        collector["storage_cluster_id"] = -1
    read.side_effect = [collector, {**collector, "storage_cluster_id": 501, "retention": expected_retention}]
    result = update_storage(storage_cluster_id=501)
    write.assert_called_once_with(
        collector_config_id=101,
        enforce_permission=True,
        bk_username="tester",
        sync_result_table=True,
        storage_only=True,
        storage_cluster_id=501,
        retention=expected_retention,
        allocation_min_days=0 if switched else 1,
        es_shards=1 if switched else 2,
        storage_replies=0 if switched else 1,
    )
    assert read.call_count == 2
    assert result["ignored_fields"] == []
    assert result["write_result"] == {"retention": 7}
    assert result["readback"]["storage"]["storage_cluster_id"] == 501
    assert result["status_query"]["arguments"] == {"bk_biz_id": 7, "collector_config_id": 101}


def test_storage_only_text_sends_explicit_zeroes_without_clean_snapshot(storage_backend):
    collector, _, _, write = storage_backend
    collector.update(
        table_id="",
        collector_config_name_en="app_log",
        etl_config="bk_log_text",
        etl_params='{"retain_original_text": true, "ext_json_config": null, "metadata_fields": null}',
    )
    update_storage(storage_replies=0, allocation_min_days=0)
    payload = write.call_args.kwargs
    assert payload["storage_only"] is True
    for clean_key in ("table_id", "etl_config", "etl_params", "fields"):
        assert clean_key not in payload
    assert payload["allocation_min_days"] == payload["storage_replies"] == 0
    assert payload["retention"] == 5


def test_downstream_clean_config_preserves_template_guard():
    payload = build_request_data(require_unbound_template=True)
    payload.pop("bk_biz_id")
    payload.pop("confirm")
    serializer = api.log_search.update_log_collector_clean_config.RequestSerializer(data=payload)
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["require_unbound_template"] is True


def test_downstream_log_search_clean_config_serializer_supports_storage_only():
    serializer_cls = api.log_search.update_log_collector_clean_config.RequestSerializer
    storage_only = serializer_cls(
        data={
            "collector_config_id": 101,
            "storage_only": True,
            "sync_result_table": True,
            "storage_cluster_id": 501,
            "retention": 7,
            "allocation_min_days": 0,
            "storage_replies": 0,
            "es_shards": 1,
        }
    )
    assert storage_only.is_valid(), storage_only.errors
    assert "require_unbound_template" not in storage_only.validated_data

    missing_clean = serializer_cls(
        data={
            "collector_config_id": 101,
            "storage_cluster_id": 501,
            "retention": 7,
            "allocation_min_days": 0,
            "storage_replies": 0,
            "es_shards": 1,
        }
    )
    assert not missing_clean.is_valid()
    for clean_key in ("table_id", "etl_config", "etl_params", "fields"):
        assert clean_key in missing_clean.errors


@pytest.mark.parametrize(
    "overrides,cluster_overrides,options,error",
    [
        ({"table_id": ""}, {}, {"retention": 7}, "not initialized"),
        ({"etl_config": "custom"}, {}, {"retention": 7}, "unsupported clean type"),
        ({"storage_cluster_id": -1}, {}, {"retention": 7}, "specify storage_cluster_id"),
        ({}, {}, {"storage_cluster_id": 502}, "not available"),
        ({}, {"enable_hot_warm": False}, {"allocation_min_days": 1}, "hot-warm"),
        ({}, {}, {"allocation_min_days": 6}, "cannot exceed retention"),
        ({}, {}, {"retention": 8}, "exceeds"),
        ({"storage_cluster_id": 500, "retention": 30}, {}, {"storage_cluster_id": 501}, "exceeds"),
        ({}, {}, {"storage_replies": 2}, "exceeds"),
        ({}, {}, {"es_shards": 3}, "exceeds"),
    ],
)
def test_invalid_storage_update_never_writes(storage_backend, overrides, cluster_overrides, options, error):
    collector, cluster, read, write = storage_backend
    collector.update(overrides)
    cluster.update(cluster_overrides)
    with pytest.raises(ValidationError, match=error):
        update_storage(**options)
    read.assert_called_once()
    write.assert_not_called()

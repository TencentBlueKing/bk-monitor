from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rest_framework.exceptions import PermissionDenied

from kernel_api.resource import log_collection_discovery as discovery_module
from kernel_api.resource.log_collection_discovery import (
    ListLogStorageClustersResource,
    ListResultTablesResource,
    ListThirdPartyESClustersResource,
)


def test_discovery_business_ids_allow_negative_business_ids():
    serializers = [ListThirdPartyESClustersResource.RequestSerializer(), ListResultTablesResource.RequestSerializer()]

    for serializer in serializers:
        assert serializer.fields["bk_biz_id"].run_validation(-2) == -2


@pytest.mark.parametrize(
    "requested,expected",
    [
        ({}, ["doris", "elasticsearch"]),
        ({"cluster_type": "elasticsearch"}, ["elasticsearch"]),
        ({"cluster_type": "doris"}, ["doris"]),
    ],
)
def test_log_storage_discovery_returns_only_safe_fields(monkeypatch, requested, expected):
    fetch = Mock(
        return_value=[
            {"storage_type": "doris"},
            {
                "storage_cluster_id": 501,
                "storage_cluster_name": "es-log",
                "storage_type": "elasticsearch",
                "setup_config": '{"es_shards_max": 3}',
                "auth_info": {},
                "admin": [],
            },
        ]
    )
    monkeypatch.setattr(discovery_module, "fetch_visible_storage_clusters", fetch)
    serializer = ListLogStorageClustersResource.RequestSerializer(data={"bk_biz_id": 7, **requested})
    assert serializer.is_valid(), serializer.errors
    result = ListLogStorageClustersResource().perform_request(serializer.validated_data)
    fetch.assert_called_once_with(7, cluster_type=requested.get("cluster_type", "all"))
    assert [item["storage_type"] for item in result] == expected
    if "elasticsearch" in expected:
        assert result[-1] == {
            "storage_cluster_id": 501,
            "storage_cluster_name": "es-log",
            "storage_display_name": "es-log",
            "storage_type": "elasticsearch",
            "storage_version": "",
            "is_platform": False,
            "enable_hot_warm": False,
            "setup_config": {"es_shards_max": 3},
            "description": "",
        }


def test_list_third_party_es_clusters_forwards_business(monkeypatch):
    list_log_cluster = Mock(return_value=[{"storage_cluster_id": 61, "storage_cluster_name": "external-es"}])
    monkeypatch.setattr(
        discovery_module,
        "api",
        SimpleNamespace(log_search=SimpleNamespace(list_log_cluster=list_log_cluster)),
    )

    result = ListThirdPartyESClustersResource().perform_request({"bk_biz_id": 2})

    assert result == [{"storage_cluster_id": 61, "storage_cluster_name": "external-es"}]
    list_log_cluster.assert_called_once_with(bk_biz_id=2)


def test_list_result_tables_requires_storage_cluster_for_es():
    serializer = ListResultTablesResource.RequestSerializer(data={"bk_biz_id": 2, "scenario_id": "es"})

    assert not serializer.is_valid()
    assert "storage_cluster_id" in serializer.errors


def test_list_result_tables_allows_bkdata_without_storage_cluster():
    serializer = ListResultTablesResource.RequestSerializer(data={"bk_biz_id": 2, "scenario_id": "bkdata"})

    assert serializer.is_valid(), serializer.errors


@pytest.mark.parametrize("index_expression", ["logs-*", "*", "logs-2026,logs-2025", "logs-alias"])
def test_list_result_tables_forwards_validated_filters(monkeypatch, index_expression):
    tables = [{"result_table_id": "logs-2026"}, {"result_table_id": "logs-2025"}]
    list_result_tables = Mock(return_value=tables)
    list_log_cluster = Mock(return_value=[{"storage_cluster_id": 61}])
    monkeypatch.setattr(
        discovery_module,
        "api",
        SimpleNamespace(
            log_search=SimpleNamespace(
                list_log_cluster=list_log_cluster,
                list_result_tables=list_result_tables,
            )
        ),
    )
    serializer = ListResultTablesResource.RequestSerializer(
        data={"bk_biz_id": 2, "scenario_id": "es", "storage_cluster_id": 61, "result_table_id": index_expression}
    )
    assert serializer.is_valid(), serializer.errors

    result = ListResultTablesResource().perform_request(serializer.validated_data)

    assert result is tables
    list_log_cluster.assert_called_once_with(bk_biz_id=2)
    list_result_tables.assert_called_once_with(
        bk_biz_id=2,
        scenario_id="es",
        storage_cluster_id=61,
        result_table_id=index_expression,
    )


def test_list_result_tables_filters_locally_when_bklog_ignores_keyword(monkeypatch):
    list_result_tables = Mock(return_value=[{"result_table_id": "2_bkop_test"}, {"result_table_id": "2_other"}])
    monkeypatch.setattr(
        discovery_module,
        "api",
        SimpleNamespace(log_search=SimpleNamespace(list_result_tables=list_result_tables)),
    )
    result = ListResultTablesResource().perform_request(
        {"bk_biz_id": 2, "scenario_id": "bkdata", "result_table_id": "BKOP"}
    )
    assert result == [{"result_table_id": "2_bkop_test"}]
    list_result_tables.assert_called_once_with(bk_biz_id=2, scenario_id="bkdata", result_table_id="BKOP")


def test_list_result_tables_rejects_invisible_storage_cluster(monkeypatch):
    list_result_tables = Mock()
    monkeypatch.setattr(
        discovery_module,
        "api",
        SimpleNamespace(
            log_search=SimpleNamespace(
                list_log_cluster=Mock(return_value=[{"storage_cluster_id": 62}]),
                list_result_tables=list_result_tables,
            )
        ),
    )

    with pytest.raises(PermissionDenied):
        ListResultTablesResource().perform_request({"bk_biz_id": 2, "scenario_id": "es", "storage_cluster_id": 61})

    list_result_tables.assert_not_called()

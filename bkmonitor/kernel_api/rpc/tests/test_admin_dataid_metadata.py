import json
from unittest.mock import Mock

import pytest
from django.db import connections, router
from django.db.utils import ConnectionHandler
from rest_framework.exceptions import ValidationError

from kernel_api.rpc.functions.admin import dataid_metadata as meta, user_query
from kernel_api.rpc.functions.admin.dataid_metadata.redaction import redact
from metadata import models
from kernel_api.rpc.functions.admin.dataid_metadata import related


@pytest.fixture
def registry(monkeypatch, django_db_blocker):
    local = ConnectionHandler({"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}})["default"]
    classes = [
        models.Space,
        models.SpaceDataSource,
        models.DataSource,
        models.ResultTable,
        models.DataSourceResultTable,
        models.DataLink,
        models.ClusterInfo,
        models.KafkaTopicInfo,
        models.ResultTableField,
        models.StorageClusterRecord,
        meta.VMShortLinkRecord,
        models.ResultTableFieldOption,
        models.ResultTableOption,
        models.DataSourceOption,
        *[binding[1] for binding in meta.STORAGES],
        *[
            meta.datalink.COMPONENT_CLASS_MAP[kind]
            for kind in (*meta.datalink.DATALINK_DETAIL_KIND_ORDER, "SurrealDBBinding")
            if kind in meta.datalink.COMPONENT_CLASS_MAP
        ],
    ]
    classes += [
        related.apm_models.ApmApplication,
        related.rum_models.RumApplication,
        related.rum_models.RumDataSource,
        related.rum_models.MetricDataSource,
        *(related.apm._datasource_model(kind) for kind in related.apm.DATASOURCE_TYPES),
        related.apm_models.SharedTraceDataSource,
        related.EventPluginInstance,
        models.BCSClusterInfo,
        models.TimeSeriesGroup,
        models.EventGroup,
        models.LogGroup,
        related.config_delivery.CustomReportSubscription,
        related.config_delivery.LogSubscriptionConfig,
    ]
    for alias in {"default", *(router.db_for_read(c) for c in classes), *(router.db_for_write(c) for c in classes)}:
        monkeypatch.setattr(connections._connections, alias, local, raising=False)
    with django_db_blocker.unblock():
        try:
            local.ensure_connection()
            local.connection.create_collation("utf8_bin", lambda a, b: (a > b) - (a < b))
            with local.schema_editor() as editor:
                for model in dict.fromkeys(classes):
                    editor.create_model(model)
            models.Space.objects.bulk_create(
                [
                    models.Space(id=i, space_type_id=kind, space_id=key, bk_tenant_id=tenant, space_name=key)
                    for i, kind, key, tenant in [
                        (1, "bkcc", "2", "ops"),
                        (12, "bkci", "foo", "ops"),
                        (13, "bkcc", "3", "other"),
                    ]
                ]
            )
            models.DataSource.objects.bulk_create(
                [
                    models.DataSource(
                        bk_data_id=i,
                        bk_tenant_id=t,
                        data_name=f"source{i}",
                        is_custom_source=True,
                        mq_cluster_id=8,
                        mq_config_id=1,
                        created_from="bkdata",
                        is_platform_data_id=g,
                        token="secret-canary",
                        etl_config="bk_exporter",
                    )
                    for i, t, g in [(10, "ops", True), (11, "ops", False), (12, "other", True)]
                ]
            )
            models.SpaceDataSource.objects.bulk_create(
                [
                    models.SpaceDataSource(
                        bk_tenant_id="ops", space_type_id="bkcc", space_id="2", bk_data_id=i, from_authorization=v
                    )
                    for i, v in [(10, False), (11, True)]
                ]
            )
            models.ResultTable.objects.bulk_create(
                [
                    models.ResultTable(
                        bk_tenant_id="ops", table_id=t, is_custom_table=True, bk_biz_id=2, default_storage="kafka"
                    )
                    for t in ("a", "b", "foreign")
                ]
            )
            models.DataSourceResultTable.objects.bulk_create(
                [
                    models.DataSourceResultTable(bk_tenant_id="ops", table_id=t, bk_data_id=i)
                    for t, i in [("a", 10), ("b", 10), ("a", 11), ("foreign", 11)]
                ]
            )
            models.KafkaStorage.objects.bulk_create(
                [
                    models.KafkaStorage(
                        bk_tenant_id="ops", storage_cluster_id=8, table_id=t, topic=t, partition=1, retention=24
                    )
                    for t in ("a", "foreign")
                ]
            )
            related.apm_models.ApmApplication.objects.bulk_create(
                [
                    related.apm_models.ApmApplication(
                        id=i, bk_tenant_id="ops", bk_biz_id=biz, app_name=f"app{i}", app_alias="app"
                    )
                    for i, biz in [(1, 2), (2, 2), (3, -12)]
                ]
            )
            related.apm_models.TraceDataSource.objects.bulk_create(
                [
                    related.apm_models.TraceDataSource(bk_biz_id=biz, app_name=f"app{i}", bk_data_id=10)
                    for i, biz in [(1, 2), (2, 2), (3, -12)]
                ]
            )
            models.ClusterInfo.objects.bulk_create(
                [
                    models.ClusterInfo(
                        cluster_id=i,
                        cluster_name=f"cluster{i}",
                        cluster_type="kafka",
                        bk_tenant_id="ops",
                        port=9092,
                        is_default_cluster=False,
                        password="secret-canary",
                    )
                    for i in (8, 9)
                ]
            )
            models.DataLink.objects.bulk_create(
                [
                    models.DataLink(
                        data_link_name="root-link",
                        bk_data_id=10,
                        bk_tenant_id="ops",
                        namespace="ns",
                        table_ids=["a", "b", "foreign"],
                    )
                ]
            )
            meta.datalink.COMPONENT_CLASS_MAP["Databus"].objects.bulk_create(
                [
                    meta.datalink.COMPONENT_CLASS_MAP["Databus"](
                        name=n,
                        namespace="ns",
                        data_link_name="root-link",
                        bk_tenant_id="ops",
                        bk_biz_id=2,
                        bk_data_id=i,
                    )
                    for n, i in [("bus-a", 10), ("bus-b", 10), ("other", 11)]
                ]
            )
            perm = Mock(username="alice", bk_tenant_id="ops")
            perm.is_allowed_by_biz.return_value = True
            perm.filter_visible_resource_ids.return_value = Mock(all_granted=False, visible_ids=["2"])
            monkeypatch.setattr(user_query, "Permission", lambda **kwargs: perm)
            yield perm
        finally:
            local.close()


def call(biz=2, data_id=10, **params):
    return user_query.user_query(
        {
            "username": "alice",
            "bk_tenant_id": "ops",
            "bk_biz_id": biz,
            "operation": "datasource.metadata",
            "query": {"bk_data_id": data_id, **params},
        }
    )["data"]


def test_core_root_scope_and_paging(registry, monkeypatch):
    sample = Mock(side_effect=AssertionError)
    monkeypatch.setattr(meta.kafka_sample, "kafka_sample", sample)
    for external in ("gse_routes", "probe_cluster", "runtime_targets"):
        monkeypatch.setattr(meta, external, sample)
    for biz, access in [(2, "owner"), (-12, "global")]:
        root = call(biz, page_size=1)["result"]
        assert root["datasource"]["access"] == access and root["datasource"]["has_token"] is True
        assert root["sections"] == {}
        assert root["result_tables"]["items"][0]["table_id"] == "a" and root["result_tables"]["has_more"]
        assert [r["table_id"] for r in root["storage_bindings"]["kafka"]["items"]] == ["a"]
        assert "secret-canary" not in json.dumps(root) and "foreign" not in json.dumps(root)
        assert call(biz, page=2, page_size=1)["result"]["result_tables"]["items"][0]["table_id"] == "b"
    assert call(2, 11)["result"]["datasource"]["access"] == "authorized"
    for biz, data_id in [(-12, 11), (3, 10), (2, 12), (2, 999)]:
        assert call(biz, data_id) == {"allowed": False, "result": None}
    registry.is_allowed_by_biz.return_value = False
    assert not call()["allowed"]
    sample.assert_not_called()


def test_expansions_and_sample_scope(registry, monkeypatch):
    sample = Mock(
        return_value={
            "data": {
                "items": [{"event": "ok", "token": "secret-canary"}] * 7,
                "status": "fresh",
                "has_data": True,
                "checked_at": "now",
                "latest_timestamp": None,
                "age_seconds": 3,
                "timestamp_field": "time",
                "freshness_threshold_seconds": 180,
            }
        }
    )
    monkeypatch.setattr(meta.kafka_sample, "kafka_sample", sample)
    monkeypatch.setattr(
        models.ClusterInfo,
        "health_check",
        lambda self, timeout: {"status": "available", "details": {"password": "secret-canary"}},
    )
    routes = Mock(side_effect=RuntimeError("password=secret-canary"))
    monkeypatch.setattr(meta, "gse_routes", routes)
    groups = [
        "kafka_sample",
        "kafka_freshness",
        "gse_routes",
        "components",
        "fields",
        "storage_details",
        "storage_history",
        "options",
        "runtime_metrics",
        "cluster_health",
    ]
    for biz, data_id in [(-12, 10), (2, 11)]:
        result = call(biz, data_id, include=groups)["result"]
        for k in ["kafka_sample", "kafka_freshness"]:
            assert result["sections"][k] == {"status": "forbidden"}
        assert result["sections"]["gse_routes"] == {"status": "unavailable"}
        for k in set(groups) - {"kafka_sample", "kafka_freshness", "gse_routes"}:
            assert result["sections"][k]["status"] == "ok", k
    sample.assert_not_called()
    for limit in (1, 5):
        result = call(include=groups, sample_size=limit, sections_only=True)["result"]
        assert "datasource" not in result
        sections = result["sections"]
        assert len(sections["kafka_sample"]["data"]["items"]) == limit
        assert sections["kafka_freshness"]["data"]["status"] == "fresh"
        assert "secret-canary" not in json.dumps(sections)
    assert sample.call_count == 2
    with pytest.raises(ValidationError):
        call(include=["kafka_sample"], sample_size=6)
    assert sample.call_count == 2


def test_credentials_in_nested_values_and_text():
    payload = {
        "data": [
            {"name": "private_key", "value": "secret-canary"},
            {"type": "encrypt", "name": "arbitrary", "default": "secret-canary"},
            {"endpoint": "https://user:secret-canary@example.org"},
            {"content": "Authorization: Bearer secret-canary"},
            {"message": '{"sasl_passwd":"secret-canary"}'},
            {
                "cert_content": "secret-canary",
                "decoded_iv": "secret-canary",
                "body": "ssl_key_store_password=secret-canary",
            },
        ],
        "value": 23,
        "has_token": True,
        "tokenizers": ["unicode"],
    }
    cleaned = redact(payload)
    assert "secret-canary" not in json.dumps(cleaned)
    assert cleaned["value"] == 23 and cleaned["has_token"] and cleaned["tokenizers"] == ["unicode"]


def test_related_application_is_filtered_by_tenant_business_and_instance(registry):
    products = call(include=["related_resources"], sections_only=True)["result"]["sections"]["related_resources"][
        "data"
    ]
    assert all(s["status"] == "ok" for s in products.values()), products
    apps = products["apm"]["data"]
    assert len(apps["items"]) == 1
    assert apps["items"][0]["id"] == 2
    assert apps["items"][0]["matches"] == [{"kind": "trace", "field": "bk_data_id", "value": 10}]
    assert (
        call(-12, include=["related_resources"], sections_only=True)["result"]["sections"]["related_resources"]["data"][
            "apm"
        ]["data"]["items"]
        == []
    )


def test_explicit_gse_routes_do_not_read_connection_credentials(registry, monkeypatch):
    query = Mock(
        return_value=[
            {
                "route": [
                    {
                        "name": name,
                        "stream_to": {"stream_to_id": 3, "kafka": {"topic_name": name, "sasl_passwd": "secret-canary"}},
                    }
                    for name in ("one", "two")
                ]
            }
        ]
    )
    monkeypatch.setattr(meta.datasource, "query_gse_routes", query)
    result = call(-12, include=["gse_routes"], sections_only=True)["result"]["sections"]["gse_routes"]
    assert [r["topic"] for r in result["data"]] == ["one", "two"]
    assert "secret-canary" not in json.dumps(result)
    query.assert_called_once_with(10)


def test_global_and_owner_use_same_scoped_diagnostics(registry, monkeypatch):
    seen = []

    def probe(cluster, timeout):
        seen.append(cluster.cluster_id)
        return {"status": "available", "details": {"nodes": ["secret-canary"]}}

    monkeypatch.setattr(models.ClusterInfo, "health_check", probe)
    for biz in (2, -12):
        sections = call(biz, include=["runtime_metrics", "cluster_health"], sections_only=True)["result"]["sections"]
        assert [r["name"] for r in sections["runtime_metrics"]["data"]["items"]] == ["bus-a", "bus-b"]
        assert [r["cluster_id"] for r in sections["cluster_health"]["data"]["items"]] == [8]
        assert "secret-canary" not in json.dumps(sections)
    assert seen == [8, 8]


def test_plugin_parameter_projection_uses_deployed_version_types():
    from types import SimpleNamespace

    definitions = [
        {"name": "custom_parameter", "mode": "collector", "type": "encrypt", "default": "private-default"},
        {"name": "port", "type": "password", "default": 912345},
        {"name": "interval", "type": "number", "default": 10},
    ]
    version = SimpleNamespace(config_version=3, info_version=4, config=SimpleNamespace(config_json=definitions))
    cfg = SimpleNamespace(
        id=3,
        name="plugin",
        plugin_id="plugin",
        deployment_config=SimpleNamespace(
            plugin_version=version,
            params={"collector": {"custom_parameter": "private-deployed"}, "plugin": {"port": 912345, "interval": 30}},
        ),
    )
    row = related.deployed_config_summary(cfg)
    assert row["config_version"] == 3 and row["info_version"] == 4
    assert row["parameters"][-1]["value"] == 30
    for token in ("private-default", "private-deployed", "912345"):
        assert token not in json.dumps(row)
    assert row["parameters"][0]["configured"]
    assert redact('{"name":"arbitrary","type":"encrypt","value":"private-deployed"}').find("private-deployed") == -1

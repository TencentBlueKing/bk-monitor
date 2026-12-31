"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
from datetime import datetime
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from rest_framework.exceptions import PermissionDenied, ValidationError

from metadata.operations import es_index, execute
from metadata.resources.operation import MetadataOperationResource
from metadata.task import operation as tasks


@pytest.fixture
def storage(monkeypatch):
    es = Mock(
        table_id="synthetic",
        origin_table_id=None,
        storage_cluster_id=1,
        slice_gap=5,
        index_settings='{"other": 1}',
        write_now=datetime(2020, 1, 1),
        date_format="%Y%m%d",
        index_name="synthetic",
    )
    es.current_index_info.return_value = {"datetime_object": es.write_now, "index": 1}
    es.make_index_name.return_value = "created"
    monkeypatch.setattr(es_index.ESStorage.objects, "filter", Mock(return_value=[es]))
    return es


def test_help_and_cli():
    out = StringIO()
    call_command("operation", "help.describe", bk_tenant_id="t", params='{"name":"es_index.rotate"}', stdout=out)
    detail = json.loads(out.getvalue())
    assert detail["execution"] == "async"
    assert "table_ids" in str(detail["params"])
    with pytest.raises(CommandError):
        call_command("operation", "es_index.rotate", bk_tenant_id="t", params='{"table_ids":[]}')


def test_batch(storage):
    result = execute("es_index.rotate", "t", {"table_ids": ["synthetic", "missing", "synthetic"]})
    es_index.ESStorage.objects.filter.assert_called_once_with(
        bk_tenant_id="t", table_id__in=["synthetic", "missing", "synthetic"]
    )
    storage.update_index_v2.assert_called_once_with(force_rotate=True)
    storage.create_or_update_aliases.assert_called_once_with(ahead_time=5, force_rotate=False, strict=True)
    assert [row["success"] for row in result["items"]] == [True, False]


def test_partial_rotation(storage):
    storage.create_or_update_aliases.side_effect = TimeoutError()
    row = execute("es_index.rotate", "t", {"table_ids": ["synthetic"], "force": True})["items"][0]
    assert not row["success"] and row["stage"] == "aliases" and row["new_index"] == "created"
    storage.update_index_v2.assert_called_once()


def test_settings(storage):
    for value in (2, None):
        item = {"table_id": "synthetic", "number_of_shards": value}
        row = execute("es_index.update_settings", "t", {"items": [item]})["items"][0]
        assert row["success"] and row["after"] == value
    assert json.loads(storage.index_settings) == {"other": 1}


def test_query_group(storage):
    other = Mock(
        table_id="other",
        origin_table_id=None,
        storage_cluster_id=1,
        index_settings="{}",
        write_now=storage.write_now,
        date_format=storage.date_format,
        index_name="other",
    )
    es_index.ESStorage.objects.filter.return_value = Mock(only=Mock(return_value=[storage, other]))
    client = storage.es_client
    client.cluster.health.return_value = {
        "status": "red",
        "indices": {"idx": {"status": "green", "number_of_shards": 2}},
    }
    client.cat.aliases.return_value = [{"alias": "write_20200101_synthetic", "index": "idx"}]
    data = execute("es_index.inspect", "t", {"table_ids": ["synthetic", "other"]})
    assert data["items"][0]["write_indices"][0]["physical_shards"] == 2
    assert data["items"][1]["write_indices"] == []
    client.cluster.health.assert_called_once()
    other.es_client.cluster.health.assert_not_called()


def test_gateway(settings, monkeypatch, storage):
    settings.METADATA_OPERATION_GRANTS = {"client": ["es_index.rotate"]}
    request = SimpleNamespace(jwt=SimpleNamespace(is_valid=True, app={"verified": True, "app_code": "client"}))
    monkeypatch.setattr("metadata.resources.operation.get_request", lambda: request)
    resource = MetadataOperationResource()
    assert len(resource.perform_request(dict(operation="help.list", bk_tenant_id="t"))["items"]) == 1
    with pytest.raises(ValidationError):
        execute("es_index.update_settings", "t", app_code="client")
    with pytest.raises(PermissionDenied):
        execute("help.list", "t", app_code="other")
    cache = {}
    monkeypatch.setattr(
        tasks,
        "caches",
        {"default": SimpleNamespace(set=lambda key, value, ttl: cache.update({key: value}), get=cache.get)},
    )
    send = Mock()
    monkeypatch.setattr(tasks.run_operation, "apply_async", send)
    result = resource.perform_request(
        dict(operation="es_index.rotate", bk_tenant_id="t", params={"table_ids": ["synthetic"]})
    )
    query = {"task_id": result["task_id"]}
    assert execute("task.get", "t", query, app_code="client")["status"] == "pending"
    with pytest.raises(ValidationError):
        execute("task.get", "another", query, app_code="client")
    tasks.run_operation.run(*send.call_args.kwargs["args"])
    assert execute("task.get", "t", query, app_code="client")["status"] == "success"


@pytest.mark.parametrize("verified", [True, False])
def test_operation_route(verified, settings, monkeypatch):
    from django.urls import include, path, resolve
    from rest_framework.test import APIRequestFactory

    from core.drf_resource.routers import ResourceRouter
    from kernel_api.views.v3 import meta

    settings.REST_FRAMEWORK = {
        **settings.REST_FRAMEWORK,
        "EXCEPTION_HANDLER": "kernel_api.exceptions.api_exception_handler",
    }
    settings.METADATA_OPERATION_GRANTS = {"client": ["es_index.inspect"]}
    router = ResourceRouter()
    router.register_module(meta)
    url = "/api/v3/meta/operation/"
    match = resolve(url, urlconf=(path("api/v3/meta/", include(router.urls)),))
    request = APIRequestFactory().post(url, {"operation": "help.list", "bk_tenant_id": "t"}, format="json")
    request.jwt = SimpleNamespace(is_valid=True, app={"verified": verified, "app_code": "client"})
    monkeypatch.setattr("metadata.resources.operation.get_request", lambda: request)
    response = match.func(request, **match.kwargs)
    if verified:
        assert response.data["items"][0]["name"] == "es_index.inspect"
    else:
        assert response.data["code"] == 403


def test_force_rotation_handles_unready_index():
    from tenacity import RetryError

    es = es_index.ESStorage(table_id="synthetic", date_format="%Y%m%d", time_zone=0)
    es.es_client = Mock()
    es.es_client.indices.get_alias.return_value = {}
    es.current_index_info = Mock(return_value={"datetime_object": datetime(2020, 1, 1), "index": 1})
    es.is_index_ready = Mock(side_effect=RetryError(Mock()))
    es._update_aliases_with_retry = Mock()
    es.create_or_update_aliases(ahead_time=0, force_rotate=True, strict=True)
    assert es._update_aliases_with_retry.called
    es._update_aliases_with_retry.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        es.create_or_update_aliases(ahead_time=0, force_rotate=True, strict=True)


@pytest.mark.parametrize("name", [item["name"] for item in execute("help.list", "t")["items"]])
def test_describe(name):
    detail = execute("help.describe", "t", {"name": name})
    assert detail["params"]


def test_cluster_and_move(monkeypatch, storage):
    client = Mock()
    monkeypatch.setattr(es_index.es_tools, "get_client", Mock(return_value=client))
    client.cluster.health.return_value = {"status": "red"}
    client.cat.nodes.return_value = []
    client.cat.nodeattrs.return_value = []
    assert execute("es_cluster.inspect", "t", {"storage_cluster_id": 1})["health"]["status"] == "red"
    es_index.es_tools.get_client.assert_called_once_with(bk_tenant_id="t", cluster_id=1)
    storage.get_index_names.return_value = []
    assert execute("es_index.move_write_alias", "t", {"table_ids": ["synthetic"]})["items"][0]["action"] == "skipped"


def test_async_error(monkeypatch):
    cache = {}
    monkeypatch.setattr(
        tasks, "caches", {"default": SimpleNamespace(set=lambda key, value, ttl: cache.update({key: value}))}
    )
    monkeypatch.setattr(es_index.es_tools, "get_client", Mock(side_effect=TimeoutError))
    with pytest.raises(TimeoutError):
        tasks.run_operation.run("key", "t", "es_cluster.inspect", {"storage_cluster_id": 1})
    assert cache["key"] == {"status": "failed", "error": "TimeoutError"}


def test_command_partial_failure(storage):
    out = StringIO()
    with pytest.raises(CommandError):
        call_command("operation", "es_index.rotate", bk_tenant_id="t", params='{"table_ids":["missing"]}', stdout=out)
    assert json.loads(out.getvalue())["items"][0]["success"] is False


@pytest.mark.django_db(databases="__all__")
def test_cluster_scope_and_settings(monkeypatch):
    tables = ["synthetic.a", "synthetic.b"]
    for tenant in ("first", "second"):
        es_index.ResultTable.objects.bulk_create(
            [
                es_index.ResultTable(
                    bk_tenant_id=tenant, table_id=tid, is_custom_table=False, default_storage="elasticsearch"
                )
                for tid in tables
            ]
        )
        es_index.ESStorage.objects.bulk_create(
            [
                es_index.ESStorage(bk_tenant_id=tenant, table_id=tid, storage_cluster_id=1, index_settings="{}")
                for tid in tables
            ]
        )
    client = Mock()
    monkeypatch.setattr(es_index.es_tools, "get_client", Mock(return_value=client))
    client.cluster.health.return_value = {"status": "green", "indices": {}}
    client.cat.aliases.return_value = []
    data = execute("es_index.inspect", "first", {"storage_cluster_id": 1})
    assert sorted(row["table_id"] for row in data["items"] if row["success"]) == tables
    client.cluster.health.assert_called_once()
    execute("es_index.update_settings", "first", {"items": [{"table_id": tables[0], "number_of_shards": 3}]})
    rows = es_index.ESStorage.objects.filter(table_id=tables[0])
    assert json.loads(rows.get(bk_tenant_id="first").index_settings) == {"number_of_shards": 3}
    assert json.loads(rows.get(bk_tenant_id="second").index_settings) == {}

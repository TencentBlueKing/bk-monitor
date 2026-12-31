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
from uuid import uuid4

import fakeredis
import pytest

from metadata.management.commands.sync_cluster_config import refresh_bkbase_cluster_info
from metadata.models import ClusterInfo
from metadata.models.data_link.constants import DataLinkResourceStatus
from metadata.models.data_link.data_link_configs import ClusterConfig
from metadata.models.data_link.vm_query_cluster import VmQueryClusterConfig
from metadata.task.bkbase import sync_all_bkbase_cluster_info
from metadata.task.constants import BKBASE_V4_KIND_STORAGE_CONFIGS
from metadata.task.tenant import _init_bkbase_cluster


@pytest.fixture
def consul_storage(mocker):
    values = {}
    consul = mocker.patch("metadata.models.storage.consul_tools.HashConsul").return_value
    consul.put.side_effect = lambda key, value: values.update({key: value})
    yield values
    consul.list_keys.assert_not_called()
    consul.delete.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_consul_refresh_preserves_historical_storage(consul_storage):
    key = f"{ClusterInfo.CONSUL_PREFIX_PATH}/999999999"
    consul_storage[key] = {"address": "http://historical.invalid:8480"}

    ClusterInfo.refresh_consul_storage_config()

    assert consul_storage[key] == {"address": "http://historical.invalid:8480"}
    assert ClusterInfo.CONSUL_VERSION_PATH in consul_storage


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("update", [False, True])
def test_vm_storage_refresh_and_removal(mocker, settings, update, consul_storage):
    settings.SYNC_BKBASE_CLUSTER_INFO_UPDATE = update
    vm = next(config for config in BKBASE_V4_KIND_STORAGE_CONFIGS if config["cluster_type"] == ClusterInfo.TYPE_VM)
    mocker.patch("metadata.task.bkbase.BKBASE_V4_KIND_STORAGE_CONFIGS", [vm])
    mocker.patch("metadata.task.bkbase.api.bk_login.list_tenant", return_value=[{"id": "a"}, {"id": "b"}])
    original = (uuid4().hex, uuid4().hex)
    spec = {
        "user": original[0],
        "password": original[1],
        "insertHost": "write.invalid",
        "insertPort": 8480,
        "selectHost": "read.invalid",
        "commonSelectHost": "common.invalid",
        "historySelectHost": "history.invalid",
        "strategySelectHost": "strategy.invalid",
        "selectPort": 8481,
        "bkBizId": 1,
    }
    metadata = {"name": "shared", "namespace": vm["namespace"]}
    resources = {
        "a": [{"metadata": metadata, "spec": spec}],
        "b": [
            {
                "metadata": metadata,
                "spec": {
                    "insertHost": "write.invalid",
                    "insertPort": 8480,
                    "selectHost": "other.invalid",
                    "selectPort": 8481,
                },
            }
        ],
    }
    mocker.patch(
        "metadata.task.bkbase.api.bkdata.list_data_link",
        side_effect=lambda **kw: resources[kw["bk_tenant_id"]] if kw["kind"] == vm["kind"] else [],
    )
    client = fakeredis.FakeRedis()
    mocker.patch("metadata.models.storage.RedisTools", return_value=mocker.Mock(client=client))

    def refresh():
        sync_all_bkbase_cluster_info.__wrapped__()
        ClusterInfo.refresh_redis_storage_config()
        ClusterInfo.refresh_consul_storage_config()

    def storage(tenant):
        cluster = ClusterInfo.objects.get(bk_tenant_id=tenant, cluster_type=ClusterInfo.TYPE_VM, cluster_name="shared")
        value = json.loads(client.get(f"{ClusterInfo.REDIS_PREFIX_KEY}:{cluster.pk}"))
        assert consul_storage[f"{ClusterInfo.CONSUL_PREFIX_PATH}/{cluster.pk}"] == value
        return value

    def check_auth(expected_write):
        published = storage("a")
        cluster = ClusterInfo.objects.get(bk_tenant_id="a", cluster_type=ClusterInfo.TYPE_VM, cluster_name="shared")
        assert (cluster.username, cluster.password) == expected_write
        assert (published["username"], published["password"]) == (spec["user"], spec["password"])
        assert set(cluster.default_settings) == {"retention_time", "bk_biz_id"}

    refresh()
    assert ClusterInfo.CONSUL_VERSION_PATH in consul_storage
    check_auth(original)
    first = storage("a")
    assert first["address"] == "http://write.invalid:8480"
    assert first["vm_query"] == {
        "bk_tenant_id": "a",
        "storage_name": "shared",
        "bk_biz_id": 1,
        "select_host": "read.invalid",
        "common_select_host": "common.invalid",
        "history_select_host": "history.invalid",
        "strategy_select_host": "strategy.invalid",
        "select_port": 8481,
    }
    other = storage("b")
    assert other["vm_query"]["bk_biz_id"] is None
    assert other["vm_query"]["bk_tenant_id"] == "b"
    assert other["vm_query"]["select_host"] == "other.invalid"

    rotated = (uuid4().hex, uuid4().hex)
    spec.update(user=rotated[0], password=rotated[1])
    refresh()
    check_auth(rotated if update else original)
    assert storage("a")["vm_query"] == first["vm_query"]
    assert storage("b") == other

    changed = (uuid4().hex, uuid4().hex)
    spec.update(user=changed[0], password=changed[1])
    spec.update(selectHost="new.invalid", selectPort=8482, bkBizId=2, insertPort=8483)
    del spec["historySelectHost"]
    refresh()
    write_auth = changed if update else original
    check_auth(write_auth)
    assert storage("a")["vm_query"] == {
        **first["vm_query"],
        "select_host": "new.invalid",
        "history_select_host": "",
        "select_port": 8482,
        "bk_biz_id": 2,
    }
    assert storage("a")["address"] == ("http://write.invalid:8483" if update else first["address"])

    assert storage("b") == other
    resources["b"].clear()
    refresh()
    assert "vm_query" not in storage("b")
    assert storage("b")["address"] == other["address"]
    assert storage("a")["vm_query"]["select_host"] == "new.invalid"

    spec.update(insertHost="moved.invalid", selectHost="moved-read.invalid", user=uuid4().hex, password=uuid4().hex)
    refresh()
    check_auth(write_auth)
    assert storage("a")["vm_query"]["select_host"] == "moved-read.invalid"

    spec.update(selectPort=None)
    refresh()
    assert "vm_query" not in storage("a")
    assert storage("a")["address"].startswith("http://write.invalid:")
    assert (storage("a")["username"], storage("a")["password"]) == write_auth


@pytest.mark.django_db(databases="__all__")
def test_optional_coverage_by_tenant_and_host(mocker, settings, consul_storage):
    settings.ENABLE_MULTI_TENANT_MODE = True
    vm = next(config for config in BKBASE_V4_KIND_STORAGE_CONFIGS if config["cluster_type"] == ClusterInfo.TYPE_VM)
    mocker.patch("metadata.task.bkbase.BKBASE_V4_KIND_STORAGE_CONFIGS", [vm])
    mocker.patch("metadata.task.bkbase.api.bk_login.list_tenant", return_value=[{"id": "a"}, {"id": "b"}])
    client = fakeredis.FakeRedis()
    mocker.patch("metadata.models.storage.RedisTools", return_value=mocker.Mock(client=client))

    def query(name, host, storages, tenant="a"):
        return {
            "metadata": {"name": name, "namespace": vm["namespace"], "tenant": tenant},
            "spec": {"clusterDomain": host, "monitorStorageClusters": storages},
        }

    queries = [
        query("first", "read.invalid", ["s1"]),
        query("second", "read.invalid", ["s2", "s1"]),
        query("common", "common.invalid", ["s3"]),
        query("empty", "history.invalid", []),
        query("other", "unused.invalid", ["s4"]),
        query("foreign", "read.invalid", ["s5"], tenant="b"),
    ]
    spec = {
        "insertHost": "write.invalid",
        "insertPort": 8480,
        "selectHost": "read.invalid",
        "commonSelectHost": "common.invalid",
        "historySelectHost": "history.invalid",
        "selectPort": 8481,
    }

    def list_resources(bk_tenant_id, namespace, kind):
        if kind == vm["kind"]:
            return [{"metadata": {"name": "s1", "namespace": namespace}, "spec": spec}]
        if bk_tenant_id == "b":
            return [query("first", "read.invalid", ["s5"], tenant="b")]
        if queries is None:
            raise RuntimeError
        return queries

    mocker.patch("metadata.task.bkbase.api.bkdata.list_data_link", side_effect=list_resources)

    def refresh():
        sync_all_bkbase_cluster_info.__wrapped__()
        ClusterInfo.refresh_redis_storage_config()
        ClusterInfo.refresh_consul_storage_config()
        configs = {
            c.bk_tenant_id: json.loads(client.get(f"{ClusterInfo.REDIS_PREFIX_KEY}:{c.pk}"))["vm_query"]
            for c in ClusterInfo.objects.filter(cluster_type=ClusterInfo.TYPE_VM, cluster_name="s1")
        }
        for cluster in ClusterInfo.objects.filter(cluster_type=ClusterInfo.TYPE_VM, cluster_name="s1"):
            assert (
                consul_storage[f"{ClusterInfo.CONSUL_PREFIX_PATH}/{cluster.pk}"]["vm_query"]
                == configs[cluster.bk_tenant_id]
            )
        assert configs["b"]["coverage_by_host"] == {"read.invalid": ["s5"]}
        return configs["a"]

    initial = refresh()
    assert initial.pop("coverage_by_host") == {"read.invalid": ["s1", "s2"], "common.invalid": ["s3"]}
    mirror = VmQueryClusterConfig.objects.get(bk_tenant_id="a", name="first")
    assert mirror.origin_config == queries[0]

    save = VmQueryClusterConfig.objects.update_or_create

    def fail_first_tenant(**kwargs):
        if kwargs["bk_tenant_id"] == "a":
            raise RuntimeError
        return save(**kwargs)

    failed = mocker.patch.object(VmQueryClusterConfig.objects, "update_or_create", side_effect=fail_first_tenant)
    assert refresh() == initial
    mocker.stop(failed)
    assert refresh()["coverage_by_host"]["read.invalid"] == ["s1", "s2"]

    queries = None
    spec["selectPort"] = 8482
    assert refresh() == {**initial, "select_port": 8482}
    mirror.refresh_from_db()
    assert mirror.monitor_storage_clusters == ["s1"]

    queries = []
    assert refresh() == {**initial, "select_port": 8482}
    mirror.refresh_from_db()
    assert mirror.status == DataLinkResourceStatus.TERMINATED.value


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("sync", [_init_bkbase_cluster, refresh_bkbase_cluster_info])
def test_single_tenant_vm_coverage(mocker, settings, sync):
    settings.ENABLE_MULTI_TENANT_MODE = False
    vm = next(config for config in BKBASE_V4_KIND_STORAGE_CONFIGS if config["cluster_type"] == ClusterInfo.TYPE_VM)
    mocker.patch(f"{sync.__module__}.BKBASE_V4_KIND_STORAGE_CONFIGS", [vm])

    def list_resources(bk_tenant_id, namespace, kind):
        if kind == "vmqueryclusters":
            return [
                {
                    "metadata": {"name": "query", "namespace": namespace, "tenant": "default"},
                    "spec": {"clusterDomain": "strategy.invalid", "monitorStorageClusters": ["s1"]},
                }
            ]
        return [
            {
                "metadata": {"name": "s1", "namespace": namespace},
                "spec": {
                    "insertHost": "write.invalid",
                    "insertPort": 8480,
                    "strategySelectHost": "strategy.invalid",
                    "selectPort": 8481,
                },
            }
        ]

    mocker.patch("metadata.task.bkbase.api.bkdata.list_data_link", side_effect=list_resources)
    sync(bk_tenant_id="a")
    config = ClusterConfig.objects.get(bk_tenant_id="a", name="s1")
    assert config.origin_config["vm_query"]["coverage_by_host"] == {"strategy.invalid": ["s1"]}


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("sync", [_init_bkbase_cluster, refresh_bkbase_cluster_info])
@pytest.mark.parametrize("scenario", ["refresh", "empty_query", "failed_query", "empty_storage", "failed_storage"])
def test_removed_vm_storage_coverage(mocker, settings, sync, scenario):
    settings.ENABLE_MULTI_TENANT_MODE = True
    vm = next(config for config in BKBASE_V4_KIND_STORAGE_CONFIGS if config["cluster_type"] == ClusterInfo.TYPE_VM)
    mocker.patch(f"{sync.__module__}.BKBASE_V4_KIND_STORAGE_CONFIGS", [vm])
    client = fakeredis.FakeRedis()
    mocker.patch("metadata.models.storage.RedisTools", return_value=mocker.Mock(client=client))
    spec = {
        "insertHost": "write.invalid",
        "insertPort": 8480,
        "selectHost": "read.invalid",
        "selectPort": 8481,
        "user": uuid4().hex,
        "password": uuid4().hex,
    }
    names = ["keep", "removed"]

    def list_resources(bk_tenant_id, namespace, kind):
        if kind == "vmqueryclusters":
            if second and scenario == "failed_query":
                raise RuntimeError
            if second and scenario == "empty_query":
                return []
            return [
                {
                    "metadata": {"name": "query", "namespace": namespace, "tenant": bk_tenant_id},
                    "spec": {"clusterDomain": "read.invalid", "monitorStorageClusters": names},
                }
            ]
        if second and scenario == "failed_storage":
            raise RuntimeError("storage unavailable")
        return [{"metadata": {"name": name, "namespace": namespace}, "spec": spec} for name in names]

    def publish():
        ClusterInfo.refresh_redis_storage_config()
        return {
            (c.bk_tenant_id, c.cluster_name): json.loads(client.get(f"{ClusterInfo.REDIS_PREFIX_KEY}:{c.pk}"))
            for c in ClusterInfo.objects.filter(cluster_type=ClusterInfo.TYPE_VM)
        }

    mocker.patch("metadata.task.bkbase.api.bkdata.list_data_link", side_effect=list_resources)
    second = False
    sync("a")
    sync("b")
    expected = publish()
    for tenant in ("a", "b"):
        for name in names:
            assert expected[tenant, name]["vm_query"]["coverage_by_host"] == {"read.invalid": names}

    second = True
    names = [] if scenario == "empty_storage" else ["keep"]
    if scenario == "failed_storage":
        with pytest.raises(RuntimeError, match="storage unavailable"):
            sync("a")
    else:
        sync("a")
        del expected["a", "removed"]["vm_query"]["coverage_by_host"]
        if scenario == "refresh":
            expected["a", "keep"]["vm_query"]["coverage_by_host"] = {"read.invalid": names}
        else:
            del expected["a", "keep"]["vm_query"]["coverage_by_host"]
    assert publish() == expected

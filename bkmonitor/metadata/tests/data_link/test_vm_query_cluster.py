"""VM Query 独立镜像的同步及 Admin 读取测试。"""

import pytest
from django.db import IntegrityError, transaction

from core.drf_resource import api
from core.drf_resource.exceptions import CustomException
from kernel_api.rpc.functions.admin.datalink import get_component_config, get_component_detail, list_components
from metadata import config
from metadata.models.data_link.constants import DataLinkKind
from metadata.models.data_link.vm_query_cluster import VmQueryClusterConfig
from metadata.task.bkbase import sync_all_bkbase_cluster_info, sync_bkbase_vm_query_clusters

pytestmark = pytest.mark.django_db(databases="__all__")


def remote_cluster(name="query-a", tenant="tenant-a", namespace="bkmonitor"):
    return {
        "kind": "VmQueryCluster",
        "metadata": {"tenant": tenant, "namespace": namespace, "name": name, "labels": {}, "annotations": {}},
        "spec": {
            "clusterName": f"logical-{name}",
            "clusterDomain": f"{name}.example.com",
            "monitorStorageClusters": ["monitor-0", "monitor-4"],
            "numReplicas": 3,
            "k8sCluster": "BCS-K8S-10000",
            "version": "1.115.0-2.0.0",
            "k8sNamespace": "vm-query",
        },
        "status": {"phase": "Ok", "message": "", "version": 1790051345649},
    }


@pytest.fixture(autouse=True)
def external_apis(mocker, settings):
    settings.ENABLE_MULTI_TENANT_MODE = True
    list_api = mocker.patch.object(api.bkdata, "list_data_link", return_value=[])
    get_api = mocker.patch.object(api.bkdata, "get_data_link")
    apply_api = mocker.patch.object(api.bkdata, "apply_data_link")
    delete_api = mocker.patch.object(api.bkdata, "delete_data_link")
    yield list_api, get_api
    apply_api.assert_not_called()
    delete_api.assert_not_called()


def test_identity_unique_constraint():
    values = {"bk_tenant_id": "tenant-a", "namespace": "bkmonitor", "name": "query-a", "num_replicas": 1}
    VmQueryClusterConfig.objects.create(**values)
    with pytest.raises(IntegrityError), transaction.atomic(using=config.DATABASE_CONNECTION_NAME):
        VmQueryClusterConfig.objects.create(**values)


def test_vm_query_kind_mapping():
    assert DataLinkKind.get_choice_value(DataLinkKind.VMQUERYCLUSTER.value) == "vmqueryclusters"


def test_admin_filters_name_and_vmstorage_before_pagination(external_apis):
    list_api, _ = external_apis
    primary = remote_cluster("query-primary")
    backup = remote_cluster("query-backup")
    prefix_only = remote_cluster("query-other")
    prefix_only["spec"]["monitorStorageClusters"] = ["monitor-40"]
    list_api.return_value = [primary, backup, prefix_only]
    assert sync_bkbase_vm_query_clusters("tenant-a")
    params = {
        "bk_tenant_id": "tenant-a",
        "namespace": "bkmonitor",
        "kind": "VmQueryCluster",
        "search": "query-",
        "vmstorage": " monitor-4 ",
        "page_size": 1,
    }
    first = list_components(params)["data"]
    second = list_components({**params, "page": 2})["data"]
    assert first["total"] == second["total"] == 2
    assert len(first["items"]) == len(second["items"]) == 1
    assert {first["items"][0]["name"], second["items"][0]["name"]} == {"query-primary", "query-backup"}
    assert list_components({**params, "search": "primary"})["data"]["total"] == 1
    assert list_components({**params, "vmstorage": "monitor-"})["data"]["total"] == 0
    assert list_components({**params, "vmstorage": " "})["data"]["total"] == 3
    assert list_components({**params, "bk_tenant_id": "other"})["data"]["total"] == 0
    assert list_components({**params, "namespace": "other"})["data"]["total"] == 0


def test_admin_reads_independent_model_and_live_config(external_apis):
    list_api, get_api = external_apis
    resource = remote_cluster()
    list_api.return_value = [resource, remote_cluster("query-b")]
    assert sync_bkbase_vm_query_clusters("tenant-a")
    list_api.return_value = [resource]
    assert sync_bkbase_vm_query_clusters("tenant-a")
    params = {"bk_tenant_id": "tenant-a", "namespace": "bkmonitor", "kind": "VmQueryCluster"}

    response = list_components({**params, "page_size": 1})["data"]
    assert response["total"] == 2
    assert len(response["items"]) == 1
    terminated = list_components({**params, "statuses": ["Terminated"]})["data"]["items"]
    assert [item["name"] for item in terminated] == ["query-b"]
    assert list_components({**params, "bk_tenant_id": "other"})["data"]["total"] == 0
    assert list_components({**params, "namespace": "other"})["data"]["total"] == 0

    detail = get_component_detail({**params, "name": "query-a"})["data"]
    assert detail["cluster_name"] == "logical-query-a"
    assert detail["monitor_storage_clusters"] == ["monitor-0", "monitor-4"]
    assert detail["origin_config"] == resource
    assert detail["last_synced_at"]
    assert "data_link_name" not in detail
    assert "bk_biz_id" not in detail
    get_api.assert_not_called()
    get_api.return_value = resource
    live = get_component_config({**params, "name": "query-a"})["data"]
    assert live["component_config"] == resource
    get_api.assert_called_once_with(
        bk_tenant_id="tenant-a", namespace="bkmonitor", kind="vmqueryclusters", name="query-a"
    )
    detail = get_component_detail({**params, "name": "query-a", "include": ["component_config"]})["data"]
    assert detail["component_config"] == resource
    with pytest.raises(CustomException):
        get_component_detail({**params, "bk_tenant_id": "other", "name": "query-a"})


def test_periodic_sync_continues_after_failed_vm_query_batch(external_apis, mocker):
    mocker.patch.object(api.bk_login, "list_tenant", return_value=[{"id": "tenant-a"}, {"id": "tenant-b"}])

    def list_resources(**kwargs):
        if kwargs["kind"] == "vmqueryclusters":
            if kwargs["bk_tenant_id"] == "tenant-a":
                raise RuntimeError("temporarily unavailable")
            return [remote_cluster(tenant="tenant-b")]
        return []

    external_apis[0].side_effect = list_resources
    sync_all_bkbase_cluster_info.__wrapped__()
    assert VmQueryClusterConfig.objects.get().bk_tenant_id == "tenant-b"
    assert any(
        call.kwargs["kind"] == "vmstorages" and call.kwargs["bk_tenant_id"] == "tenant-a"
        for call in external_apis[0].call_args_list
    )


def test_mirror_write_failure_rolls_back_only_query_clusters(external_apis, mocker):
    list_api, _ = external_apis
    list_api.return_value = [remote_cluster("previous")]
    sync_bkbase_vm_query_clusters("tenant-a")

    mocker.patch.object(api.bk_login, "list_tenant", return_value=[{"id": "tenant-a"}])
    list_api.side_effect = lambda **kw: [remote_cluster("new")] if kw["kind"] == "vmqueryclusters" else []
    mocker.patch.object(VmQueryClusterConfig.objects, "update_or_create", side_effect=IntegrityError)
    sync_all_bkbase_cluster_info.__wrapped__()

    assert VmQueryClusterConfig.objects.get().name == "previous"
    assert any(call.kwargs["kind"] == "vmstorages" for call in list_api.call_args_list)

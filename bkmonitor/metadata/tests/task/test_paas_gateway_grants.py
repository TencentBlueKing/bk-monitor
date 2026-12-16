"""PaaS 网关刷新应用空间时，校验监控 Worker 实际写入的资源和授权。"""

from unittest.mock import Mock

import pytest

from metadata.task import sync_space


@pytest.mark.django_db(databases="__all__")
def test_gateway_refresh_grants(monkeypatch):
    """重复刷新、扩容、换绑、失败与解绑都使用同一个空间，避免漏测唯一键冲突。"""
    monkeypatch.setattr(sync_space.settings, "ESB_DISABLED", True)
    monkeypatch.setattr(sync_space.settings, "BKPAAS_AUTHORIZED_DATA_ID_LIST", [3])
    monkeypatch.setattr(sync_space, "cached_cluster_k8s_data_id", lambda: {"a": 1, "b": 2})
    api = Mock()
    monkeypatch.setattr(sync_space, "api", api)
    space = {"space_type_id": "bksaas", "space_id": "app", "bk_tenant_id": "tenant-a"}
    sync_space.models.Space.objects.create(**space, space_name="app")
    a = {"bcs_cluster_id": "a", "namespace": "ns"}
    b = {"bcs_cluster_id": "b", "namespace": "ns"}

    for answer, clusters, expected in [
        ([a], ["a"], {1, 3}),
        ([a], ["a"], {1, 3}),
        ([a, b], ["a", "b"], {1, 2, 3}),
        ([b], ["b"], {2, 3}),
        (None, ["b"], {2, 3}),
        ([], [], {3}),
    ]:
        api.bk_paas.get_app_cluster_namespace.bulk_request.side_effect = lambda batch, result=answer, **kwargs: [
            result if item["app_code"] == space["space_id"] else None for item in batch
        ]
        sync_space.refresh_bksaas_space_resouce.__wrapped__()

        resource = sync_space.models.SpaceResource.objects.get(**space)
        assert [item["cluster_id"] for item in resource.dimension_values] == clusters
        sources = sync_space.models.SpaceDataSource.objects.filter(**space)
        assert set(sources.values_list("bk_data_id", flat=True)) == expected


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize("disabled", [False, True])
def test_paas_creation_and_repeated_refresh(monkeypatch, disabled):
    """从创建入口验证新资源，模拟旧资源只有租户错误，重复刷新后仍可组装集群路由。"""
    from metadata.models.space import utils
    from metadata.models.space.space_table_id_redis import SpaceTableIDRedis

    monkeypatch.setattr(sync_space.settings, "ESB_DISABLED", disabled)
    monkeypatch.setattr(sync_space.settings, "ENABLE_MULTI_TENANT_MODE", True)
    monkeypatch.setattr(sync_space.settings, "BKPAAS_AUTHORIZED_DATA_ID_LIST", [])
    monkeypatch.setattr(sync_space, "cached_cluster_k8s_data_id", lambda: {"a": 11})
    api = Mock()
    monkeypatch.setattr(utils, "api", api)
    monkeypatch.setattr(sync_space, "api", api)
    answer = [{"bcs_cluster_id": "a", "namespace": "ns"}]
    query = api.bk_paas.get_app_cluster_namespace
    query.return_value = answer
    query.bulk_request.side_effect = lambda batch, **kwargs: [
        answer if item["app_code"] == "tenant-app" else None for item in batch
    ]
    sync_space.models.BCSClusterInfo.objects.create(
        cluster_id="a", bk_tenant_id="tenant-a", bk_biz_id=1, port=1, K8sMetricDataID=11
    )
    sync_space.models.DataSourceResultTable.objects.create(
        bk_data_id=11, table_id="cluster.metric", bk_tenant_id="tenant-a"
    )

    utils.create_space("tenant-a", "creator", "tenant-app", "bksaas", "tenant-app")
    resource = sync_space.models.SpaceResource.objects.get(space_id="tenant-app")
    assert resource.bk_tenant_id == ("tenant-a" if disabled else "system")
    if disabled:
        resource.bk_tenant_id = "system"
        resource.save(update_fields=["bk_tenant_id"])

    for _ in range(2):
        sync_space.refresh_bksaas_space_resouce.__wrapped__()
        resource.refresh_from_db()
        assert resource.bk_tenant_id == ("tenant-a" if disabled else "system")
        routes = SpaceTableIDRedis()._compose_bksaas_space_cluster_table_ids(
            "bksaas", "tenant-app", bk_tenant_id="tenant-a"
        )
        assert set(routes) == ({"cluster.metric"} if disabled else set())

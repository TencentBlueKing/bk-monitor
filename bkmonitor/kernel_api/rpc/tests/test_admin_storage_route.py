import json
from unittest.mock import Mock

from kernel_api.rpc import KernelRPCRegistry
from kernel_api.rpc.functions.admin import query_route as route


def test_route_by_vm_address(monkeypatch):
    objects = Mock()
    clusters = objects.filter.return_value.values.return_value.order_by.return_value
    clusters.count.return_value = 2
    clusters.__getitem__ = Mock(return_value=[{"cluster_id": 1}, {"cluster_id": 2}])
    monkeypatch.setattr(route.models.ClusterInfo, "objects", objects)
    redis = Mock()
    monkeypatch.setattr(route, "RedisTools", redis)
    pipe = redis.return_value.client.pipeline.return_value
    vm = {"bk_tenant_id": "test", "history_select_host": "history.example.com", "select_port": 80}
    pipe.execute.return_value = [None, json.dumps({"vm_query": vm, "password": "synthetic"})]
    result = KernelRPCRegistry.execute(
        "admin.query_route.storage_list", {"bk_tenant_id": "test", "address": "history.example.com:80"}
    )["data"]
    objects.filter.assert_called_once_with(bk_tenant_id="test")
    assert result["total"] == 1
    assert result["items"][0]["cluster_id"] == 2
    assert "password" not in result["items"][0]


def test_missing_and_other_tenant():
    assert not route._storage_route({}, None, "test")["published"]
    assert "vm_query" not in route._storage_route({}, '{"vm_query":{"bk_tenant_id":"other"}}', "test")

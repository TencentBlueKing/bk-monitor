"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from types import SimpleNamespace

import pytest
import requests
from django.conf import settings
from django.core.cache.backends.locmem import LocMemCache

from alarm_backends.core.api_cache.library import cmdb_api_list
from alarm_backends.core.cache.assign import AssignCacheManager
from alarm_backends.service.nodata.scenarios.base import HostScenario
from api.cmdb import client
from bkmonitor.utils import cache
from core.drf_resource import api

IP = "192.0.2.1"


def _scenario(field, value, biz_id=1):
    return HostScenario(
        SimpleNamespace(
            strategy=SimpleNamespace(bk_biz_id=biz_id, bk_tenant_id="tenant"),
            query_configs=[],
            no_data_config={"agg_dimension": ["bk_target_ip", "bk_target_cloud_id"]},
            target=[[{"field": field, "value": value}]],
        )
    )


def _page(_params):
    return {
        "count": 2,
        "info": [
            {
                "host": {"bk_host_id": str(i), "bk_cloud_id": "0", "bk_host_innerip": IP},
                "topo": [{"bk_set_id": i, "module": [{"bk_module_id": i}]}],
            }
            for i in (1, 2)
        ],
    }


@pytest.fixture
def inventory(mocker, monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "testing")
    monkeypatch.setattr(settings, "HOST_DYNAMIC_FIELDS", ["extra"])
    # 隔离进程内和跨进程两层缓存，保留真实的序列化、缓存键和分页逻辑。
    for name in ("cache", "mem_cache"):
        backend = LocMemCache(f"nodata-{name}", {})
        backend.clear()
        monkeypatch.setattr(cache, name, backend)
    monkeypatch.setattr("alarm_backends.service.nodata.scenarios.base.mem_cache", cache.mem_cache)
    mocker.patch.object(api.cmdb, "get_set", side_effect=AssertionError("unexpected set lookup"))
    mocker.patch.object(api.cmdb, "search_cloud_area", side_effect=AssertionError("unexpected cloud lookup"))
    return mocker.patch.object(client, "list_biz_hosts_topo", side_effect=_page)


def test_topology_reuses_prewarmed_hosts_and_filters_after_duplicate_ip_resolution(inventory, mocker):
    task = next(t for t in cmdb_api_list(1) if t["api"] is api.cmdb.get_host_dict_by_biz)
    task["api"].request.refresh(*task["args"], **task["kwargs"])
    inventory.assert_called_once()
    cache.mem_cache.clear()
    topo = mocker.patch.object(api.cmdb, "get_topo_tree")
    topo.return_value.convert_to_topo_link.return_value = {
        f"module|{i}": [SimpleNamespace(id=f"set|{i}")] for i in (1, 2)
    }

    # 同 IP、同云区域取最后一条记录，两个策略各自按拓扑选取。
    assert _scenario("host_topo_node", [{"bk_obj_id": "set", "bk_inst_id": 1}]).get_target_instances() == []
    assert _scenario("host_topo_node", [{"bk_obj_id": "set", "bk_inst_id": 2}]).get_target_instances() == [
        {"bk_target_ip": IP, "bk_target_cloud_id": "0"}
    ]
    inventory.assert_called_once()


def test_static_and_dynamic_group_share_business_cache_without_topology(inventory, mocker):
    topo = mocker.patch.object(api.cmdb, "get_topo_tree")
    group = mocker.patch.object(AssignCacheManager, "parse_dynamic_group", return_value={"value": [2]})
    expected = [{"bk_target_ip": IP, "bk_target_cloud_id": "0"}]
    static = _scenario("bk_target_ip", [{"bk_target_ip": IP, "bk_target_cloud_id": i} for i in (0, 1)])
    cache.mem_cache.set("other", "kept")
    assert static.get_target_instances() == expected
    assert _scenario("dynamic_group", [{"id": "group"}]).get_target_instances() == expected
    group.assert_called_once_with(bk_tenant_id="tenant", condition={"field": "dynamic_group", "value": ["group"]})
    topo.assert_not_called()
    inventory.assert_called_once()
    assert cache.mem_cache.get("other") == "kept"

    _scenario("bk_target_ip", expected, biz_id=2).get_target_instances()
    assert [call.args[0]["bk_biz_id"] for call in inventory.call_args_list] == [1, 2]


def test_cold_cache_failure_is_not_cached_as_empty(inventory):
    scenario = _scenario("bk_target_ip", [{"bk_target_ip": IP, "bk_target_cloud_id": "0"}])
    inventory.side_effect = requests.Timeout()
    with pytest.raises(requests.Timeout):
        scenario.get_target_instances()

    inventory.side_effect = _page
    assert scenario.get_target_instances() == [{"bk_target_ip": IP, "bk_target_cloud_id": "0"}]
    assert inventory.call_count == 2


def test_expired_inventory_reloads_changed_membership(inventory):
    scenario = _scenario("bk_target_ip", [{"bk_target_ip": IP, "bk_target_cloud_id": "0"}])
    assert scenario.get_target_instances()
    cache.mem_cache.clear()
    cache.cache.clear()

    inventory.side_effect = None
    inventory.return_value = {"count": 0, "info": []}
    assert scenario.get_target_instances() == []
    assert inventory.call_count == 2

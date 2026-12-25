"""CMDB 主机查询中 IP 和管控区的组合过滤。"""

from unittest.mock import patch

import pytest

from bk_monitor_base.infras.third_party_api.cmdb import api


@pytest.mark.parametrize("cloud_id", [-1, 0, 3, 90000001, None])
@pytest.mark.parametrize("ip,field", [("127.0.0.1", "bk_host_innerip"), ("::1", "bk_host_innerip_v6")])
def test_cloud_filter(cloud_id: int | None, ip: str, field: str) -> None:
    """只有省略管控区时才不限制 IP 所属区域。"""
    target = api.HostIPParams(ip=ip)
    if cloud_id is not None:
        target["bk_cloud_id"] = cloud_id
    with patch.object(api, "list_biz_all_hosts_topo", return_value=(0, [])) as query:
        assert api.get_host_by_ip(bk_tenant_id="default", bk_biz_id=2, ips=[target]) == []

    rules = [{"field": field, "operator": "in", "value": [ip]}]
    if cloud_id is not None:
        rules.append({"field": "bk_cloud_id", "operator": "equal", "value": cloud_id})
    assert query.call_args.kwargs["host_property_filter"] == {"condition": "AND", "rules": rules}


def test_mixed_host_filters() -> None:
    """未分配管控区、缺省管控区和主机 ID 各自使用独立条件。"""
    ips = [api.HostIPParams(ip="::1", bk_cloud_id=-1), api.HostIPParams(ip="::2")]
    with patch.object(api, "list_biz_all_hosts_topo", return_value=(0, [])) as query:
        api.get_host_by_ip(bk_tenant_id="default", bk_biz_id=2, ips=ips, bk_host_ids=[7])

    filters = query.call_args.kwargs["host_property_filter"]
    assert filters["condition"] == "OR"
    assert [group["rules"] for group in filters["rules"]] == [
        [
            {"field": "bk_host_innerip_v6", "operator": "in", "value": ["::1"]},
            {"field": "bk_cloud_id", "operator": "equal", "value": -1},
        ],
        [{"field": "bk_host_innerip_v6", "operator": "in", "value": ["::2"]}],
        [{"field": "bk_host_id", "operator": "in", "value": [7]}],
    ]

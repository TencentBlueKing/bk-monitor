"""按 IP 反查时，只有缺省管控区才允许跨区匹配。"""

import pytest

from api.cmdb.default import GetHostByIP


@pytest.mark.parametrize("cloud_id", [-1, 0, 3, 90000001, None])
@pytest.mark.parametrize("search_outer_ip", [False, True])
def test_cloud_filter_per_address_family(cloud_id, search_outer_ip):
    ips = [{"ip": "127.0.0.1"}, {"ip": "::1"}]
    if cloud_id is not None:
        for host in ips:
            host["bk_cloud_id"] = cloud_id

    query = GetHostByIP.process_params({"bk_biz_id": 2, "ips": ips, "fields": [], "search_outer_ip": search_outer_ip})[
        "host_property_filter"
    ]

    assert query["condition"] == "OR"
    expected_fields = {"bk_host_innerip", "bk_host_innerip_v6"}
    if search_outer_ip:
        expected_fields.update({"bk_host_outerip", "bk_host_outerip_v6"})
    assert {group["rules"][0]["field"] for group in query["rules"]} == expected_fields
    for group in query["rules"]:
        assert group["condition"] == "AND"
        assert group["rules"][1:] == (
            [] if cloud_id is None else [{"field": "bk_cloud_id", "operator": "equal", "value": cloud_id}]
        )


def test_unassigned_and_unspecified_ips_have_separate_conditions():
    ips = [{"ip": "127.0.0.1", "bk_cloud_id": -1}, {"ip": "127.0.0.2"}]
    query = GetHostByIP.process_params({"bk_biz_id": 2, "ips": ips, "fields": []})["host_property_filter"]

    assert query["condition"] == "OR"
    assert [group["rules"] for group in query["rules"]] == [
        [
            {"field": "bk_host_innerip", "operator": "in", "value": ["127.0.0.1"]},
            {"field": "bk_cloud_id", "operator": "equal", "value": -1},
        ],
        [{"field": "bk_host_innerip", "operator": "in", "value": ["127.0.0.2"]}],
    ]

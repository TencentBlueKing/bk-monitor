# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2021 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
import sys
from types import SimpleNamespace
from unittest import TestCase, mock

from rest_framework.exceptions import ValidationError

from api.cmdb.default import (
    LEGACY_UNASSIGNED_CLOUD_ID,
    UNASSIGNED_CLOUD_ID,
    GetHostById,
    GetHostByIP,
    GetHostByTopoNode,
    GetHostWithoutBiz,
    _host_from_raw,
    get_host_by_ip_compat,
    is_unassigned_cloud_id,
)
from api.cmdb.define import Host, TopoNode
from api.node_man.default import PluginSearch
from bkmonitor.utils.range import load_agg_condition_instance, load_condition_instance
from bkmonitor.utils.range.target import TargetCondition
from core.drf_resource.exceptions import CustomException
from monitor.models import UptimeCheckNode, UptimeCheckTask
from monitor_web.collecting.resources.backend_resources import (
    CheckPluginVersionResource,
)
from monitor_web.commons.cc.resources.backend_resources import (
    GetHostInstanceByIpResource,
)
from monitor_web.commons.cc.utils.cmdb import CmdbUtil
from monitor_web.commons.job import JobTaskClient
from monitor_web.commons.job.resources import IPListResponseSerializer
from monitor_web.custom_report.resources import ProxyHostInfo
from monitor_web.models.uptime_check import UptimeCheckNode as WebUptimeCheckNode
from monitor_web.scene_view.resources.host import (
    GetHostInfoResource,
    GetHostProcessListResource,
)
from monitor_web.shield.utils import ShieldDetectManager
from monitor_web.uptime_check.resources import (
    GetBeatDataResource,
    ImportUptimeCheckNodeResource,
    NodeTargetConfSerializer,
    UptimeCheckBeatResource,
    get_node_host_dict,
)
from monitor_web.uptime_check.serializers import UptimeCheckNodeSerializer


def _make_host(
    bk_host_id,
    ip="127.0.0.1",
    bk_cloud_id=0,
    bk_biz_id=2,
    ipv6="",
    bk_os_type="1",
    bk_module_ids=None,
    bk_set_ids=None,
    topo_link=None,
    bk_state="",
):
    host = Host(
        {
            "bk_host_id": bk_host_id,
            "bk_host_innerip": ip,
            "bk_host_innerip_v6": ipv6,
            "bk_host_outerip": "",
            "bk_host_outerip_v6": "",
            "bk_cloud_id": bk_cloud_id,
            "bk_cloud_name": "area",
            "bk_biz_id": bk_biz_id,
            "bk_os_type": bk_os_type,
            "bk_module_ids": bk_module_ids or [10],
            "bk_set_ids": bk_set_ids or [20],
            "operator": ["admin"],
            "bk_bak_operator": [],
            "bk_state": bk_state,
        }
    )
    default_topo = {"module|10": [TopoNode("module", 10), TopoNode("set", 20)]}
    host.topo_link = topo_link if topo_link is not None else default_topo
    return host


class TestUnassignedCloudCMDBCompat(TestCase):
    def test_is_unassigned_cloud_id_boundaries(self):
        self.assertTrue(is_unassigned_cloud_id(-1))
        self.assertTrue(is_unassigned_cloud_id("-1"))
        self.assertTrue(is_unassigned_cloud_id(90000001))
        self.assertTrue(is_unassigned_cloud_id("90000001"))
        self.assertFalse(is_unassigned_cloud_id(0))
        self.assertFalse(is_unassigned_cloud_id("0"))
        self.assertFalse(is_unassigned_cloud_id(2))
        self.assertFalse(is_unassigned_cloud_id(False))
        self.assertFalse(is_unassigned_cloud_id(True))
        self.assertFalse(is_unassigned_cloud_id(None))

    def test_get_host_by_ip_process_params_distinguishes_omitted_minus_one_and_expands_ipv6(self):
        slz = GetHostByIP.RequestSerializer(
            data={
                "bk_biz_id": 2,
                "search_outer_ip": True,
                "ips": [
                    {"ip": "127.0.0.1"},
                    {"ip": "127.0.0.2", "bk_cloud_id": -1},
                    {"ip": "2001:db8::11", "bk_cloud_id": -1},
                ],
            }
        )
        self.assertTrue(slz.is_valid(), slz.errors)
        processed = GetHostByIP.process_params(slz.validated_data)
        or_branches = processed["host_property_filter"]["rules"]
        self.assertEqual(len(or_branches), 6)
        wildcard_branches = [b for b in or_branches if len(b["rules"]) == 1]
        exact_minus_one_branches = [
            b for b in or_branches if any(r["field"] == "bk_cloud_id" and r["value"] == -1 for r in b["rules"])
        ]
        v6_branches = [b for b in exact_minus_one_branches if any(r["field"].endswith("_v6") for r in b["rules"])]
        self.assertEqual(len(wildcard_branches), 2)
        self.assertEqual(len(exact_minus_one_branches), 4)
        self.assertEqual(len(v6_branches), 2)
        for branch in v6_branches:
            ip_rule = [r for r in branch["rules"] if r["field"].endswith("_v6")][0]
            self.assertEqual(ip_rule["value"], ["2001:0db8:0000:0000:0000:0000:0000:0011"])

    def test_get_host_by_ip_compat_exact_first_controlled_fallback_and_ambiguity_filter(self):
        host_old = _make_host(101, ip="127.0.0.1", bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        host_new = _make_host(101, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        host_direct = _make_host(102, ip="127.0.0.2", bk_cloud_id=0, bk_biz_id=2)
        host_v6_new = _make_host(
            103,
            ip="",
            ipv6="2001:0db8:0000:0000:0000:0000:0000:0011",
            bk_cloud_id=UNASSIGNED_CLOUD_ID,
            bk_biz_id=2,
        )

        with mock.patch("api.cmdb.default.api.cmdb.get_host_by_ip", return_value=[host_old]) as mocked_get:
            res = get_host_by_ip_compat(2, [{"ip": "127.0.0.1", "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}])
        self.assertEqual([h.bk_host_id for h in res], [101])
        self.assertEqual(mocked_get.call_count, 1)

        def _upgraded_side_effect(**kwargs):
            req_ips = kwargs["ips"]
            if len(req_ips) == 3:
                return [host_direct]
            self.assertEqual(kwargs["bk_biz_id"], 2)
            self.assertEqual(
                req_ips,
                [
                    {"ip": "127.0.0.1", "bk_cloud_id": UNASSIGNED_CLOUD_ID},
                    {"ip": "2001:db8::11", "bk_cloud_id": UNASSIGNED_CLOUD_ID},
                ],
            )
            return [host_new, host_v6_new]

        with mock.patch("api.cmdb.default.api.cmdb.get_host_by_ip", side_effect=_upgraded_side_effect) as mocked_get:
            res = get_host_by_ip_compat(
                2,
                [
                    {"ip": "127.0.0.1", "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID},
                    {"ip": "127.0.0.2", "bk_cloud_id": 0},
                    {"ip": "2001:db8::11", "bk_cloud_id": str(LEGACY_UNASSIGNED_CLOUD_ID)},
                ],
            )
        self.assertEqual([h.bk_host_id for h in res], [102, 101, 103])
        self.assertEqual(mocked_get.call_count, 2)

        # 同业务 -1 区若存在多台同 IP 候选，回退结果不得自动采纳
        dup_a = _make_host(111, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        dup_b = _make_host(112, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        with mock.patch("api.cmdb.default.api.cmdb.get_host_by_ip", side_effect=[[], [dup_a, dup_b]]):
            self.assertEqual(
                get_host_by_ip_compat(2, [{"ip": "127.0.0.1", "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}]),
                [],
            )


class TestUptimeCheckAndJobCompat(TestCase):
    def test_uptime_check_node_set_host_id_no_db_write_on_legacy_fallback_and_rejects_multi(self):
        node = UptimeCheckNode(
            id=11,
            bk_biz_id=2,
            name="legacy-node",
            ip="127.0.0.1",
            plat_id=LEGACY_UNASSIGNED_CLOUD_ID,
            bk_host_id=None,
            is_deleted=False,
        )
        upgraded_host = _make_host(501, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)

        def _cmdb_side_effect(params):
            cloud_id = params["ips"][0].get("bk_cloud_id")
            if cloud_id == LEGACY_UNASSIGNED_CLOUD_ID:
                return []
            if cloud_id == UNASSIGNED_CLOUD_ID:
                return [upgraded_host]
            return []

        with mock.patch.object(GetHostByIP, "perform_request", side_effect=_cmdb_side_effect), mock.patch.object(
            UptimeCheckNode.objects, "filter"
        ) as mocked_filter:
            resolved_id = node.set_host_id()

        self.assertEqual(resolved_id, 501)
        self.assertEqual(node.bk_host_id, 501)
        mocked_filter.assert_not_called()

        node_multi = UptimeCheckNode(
            id=12,
            bk_biz_id=2,
            name="multi-node",
            ip="127.0.0.1",
            plat_id=LEGACY_UNASSIGNED_CLOUD_ID,
            bk_host_id=None,
            is_deleted=False,
        )
        dup_a = _make_host(501, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        dup_b = _make_host(502, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)

        def _multi_side_effect(params):
            if params["ips"][0]["bk_cloud_id"] == LEGACY_UNASSIGNED_CLOUD_ID:
                return []
            return [dup_a, dup_b]

        with mock.patch.object(GetHostByIP, "perform_request", side_effect=_multi_side_effect):
            self.assertIsNone(node_multi.set_host_id())
            self.assertIsNone(node_multi.bk_host_id)

    def test_validate_data_blocks_duplicate_legacy_unassigned_node_and_generate_sub_configs(self):
        monitor_models_mod = sys.modules["monitor.models.models"]
        upgraded_host = _make_host(511, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        new_node = UptimeCheckNode(
            bk_biz_id=2,
            name="new-unassigned-node",
            ip="127.0.0.1",
            plat_id=UNASSIGNED_CLOUD_ID,
            bk_host_id=511,
        )
        dup_qs = mock.MagicMock()
        dup_qs.exists.return_value = True
        with mock.patch.object(GetHostById, "perform_request", return_value=[upgraded_host]), mock.patch.object(
            UptimeCheckNode.objects, "filter", return_value=dup_qs
        ) as mocked_filter:
            with self.assertRaises(CustomException):
                new_node.validate_data(update=False)
        q_repr = str(mocked_filter.call_args_list[0][0][0])
        self.assertIn("90000001", q_repr)
        self.assertIn("-1", q_repr)

        # UptimeCheckNodeSerializer.update 部分更新 (ip, plat_id) 时必须重置旧 bk_host_id，且不误拦截未改 is_common 的 PATCH
        inst = UptimeCheckNode(
            id=31, bk_biz_id=2, name="common-node", ip="127.0.0.1", plat_id=0, bk_host_id=511, is_common=True
        )
        slz_inst = UptimeCheckNodeSerializer()
        with mock.patch.object(slz_inst, "node_beat_check") as mocked_beat_chk, mock.patch.object(inst, "save"):
            slz_inst.update(inst, {"ip": "127.0.0.2", "plat_id": UNASSIGNED_CLOUD_ID})
        self.assertIsNone(mocked_beat_chk.call_args_list[0][0][0]["bk_host_id"])
        self.assertIsNone(inst.bk_host_id)

        # generate_subscription_configs 按节点业务分组并在内存中解析 legacy 节点 bk_host_id
        task = UptimeCheckTask(id=88, bk_biz_id=2, protocol="HTTP", config={"period": 60, "timeout": 3000})
        legacy_node = UptimeCheckNode(
            id=21, bk_biz_id=2, ip="127.0.0.1", plat_id=LEGACY_UNASSIGNED_CLOUD_ID, bk_host_id=None
        )
        common_node = UptimeCheckNode(id=22, bk_biz_id=3, ip="127.0.0.2", plat_id=0, bk_host_id=522, is_common=True)
        fake_nodes_mgr = mock.MagicMock()
        fake_nodes_mgr.all.return_value = [legacy_node, common_node]
        fake_gen_sub = mock.MagicMock(return_value=[])
        fake_gen_sub.encode_data_with_prefix.return_value = ""
        fake_res = SimpleNamespace(uptime_check=SimpleNamespace(generate_sub_config=fake_gen_sub))
        with mock.patch.object(
            UptimeCheckTask, "nodes", new_callable=mock.PropertyMock, return_value=fake_nodes_mgr
        ), mock.patch.object(
            legacy_node, "set_host_id", side_effect=lambda: setattr(legacy_node, "bk_host_id", 521) or 521
        ), mock.patch.object(
            monitor_models_mod, "resource", fake_res
        ):
            sub_configs = task.generate_subscription_configs()
        by_biz = {cfg["scope"]["bk_biz_id"]: cfg["scope"]["nodes"] for cfg in sub_configs}
        self.assertEqual(by_biz[2], [{"bk_host_id": 521}])
        self.assertEqual(by_biz[3], [{"bk_host_id": 522}])

    def test_job_client_separate_hosts_uses_host_id_for_unassigned_and_skips_empty_plugin_search(self):
        client = object.__new__(JobTaskClient)
        client.bk_biz_id = 2
        upgraded_host = _make_host(601, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2, bk_os_type="1")
        upgraded_host.bk_os_type_name = "linux"
        direct_host = _make_host(602, ip="127.0.0.2", bk_cloud_id=0, bk_biz_id=2, bk_os_type="1")
        direct_host.bk_os_type_name = "linux"
        sys_info_linux = SimpleNamespace(bk_os_type="linux")

        with mock.patch.object(
            client, "_get_system_info_dict", return_value={"linux": sys_info_linux}
        ), mock.patch.object(
            GetHostByTopoNode, "perform_request", return_value=[upgraded_host, direct_host]
        ), mock.patch.object(
            PluginSearch,
            "perform_request",
            return_value={
                "list": [
                    {"bk_host_id": 601, "setup_path": "/usr/local/gse"},
                    {"bk_host_id": 602, "setup_path": "/usr/local/gse"},
                ]
            },
        ) as mocked_plugin_search:
            hosts_info, err_hosts = client.separate_hosts_by_system_and_path(
                [
                    {"ip": "127.0.0.1", "plat_id": LEGACY_UNASSIGNED_CLOUD_ID},
                    {"ip": "127.0.0.2", "plat_id": 0},
                ]
            )

        self.assertEqual(err_hosts, [])
        self.assertEqual(
            hosts_info,
            [
                (
                    sys_info_linux,
                    "/usr/local/gse",
                    [{"bk_host_id": 601}, {"bk_host_id": 602}],
                )
            ],
        )
        self.assertEqual(mocked_plugin_search.call_count, 1)

        ip_resp_slz = IPListResponseSerializer(data={"bk_host_id": 601, "ip": "", "bk_cloud_id": -1})
        self.assertTrue(ip_resp_slz.is_valid(), ip_resp_slz.errors)
        node_target_slz = NodeTargetConfSerializer(
            data={"ip": "127.0.0.1", "bk_cloud_id": -1, "bk_biz_id": 2, "bk_host_id": 601}
        )
        self.assertTrue(node_target_slz.is_valid(), node_target_slz.errors)
        self.assertEqual(node_target_slz.validated_data["bk_host_id"], 601)

        dup_a = _make_host(601, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        dup_a.bk_os_type_name = "linux"
        dup_b = _make_host(602, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        dup_b.bk_os_type_name = "linux"
        with mock.patch.object(
            client, "_get_system_info_dict", return_value={"linux": sys_info_linux}
        ), mock.patch.object(GetHostByTopoNode, "perform_request", return_value=[dup_a, dup_b]), mock.patch.object(
            PluginSearch, "perform_request"
        ) as mocked_plugin_search:
            hosts_info, err_hosts = client.separate_hosts_by_system_and_path(
                [{"ip": "127.0.0.1", "plat_id": LEGACY_UNASSIGNED_CLOUD_ID}]
            )
        self.assertEqual(hosts_info, [])
        self.assertEqual(len(err_hosts), 1)
        mocked_plugin_search.assert_not_called()

    def test_import_node_exact_before_legacy_fallback_and_ambiguity(self):
        resource = ImportUptimeCheckNodeResource()
        legacy = SimpleNamespace(id=1, plat_id=LEGACY_UNASSIGNED_CLOUD_ID, bk_host_id=701, install_agent=mock.Mock())
        current = SimpleNamespace(id=2, plat_id=-1, bk_host_id=702, install_agent=mock.Mock())
        duplicate = SimpleNamespace(id=3, plat_id=-1, bk_host_id=703, install_agent=mock.Mock())

        def run(nodes, cloud, exact=None, host_id=None, created_host_id=None):
            def select(**filters):
                self.assertEqual(filters["bk_biz_id"], 2)
                if "bk_host_id" in filters:
                    match = next((n for n in nodes if n.bk_host_id == filters["bk_host_id"]), None)

                    class Matches(list):
                        def first(self):
                            return match

                    return Matches([match] if match else [])
                return [
                    n
                    for n in nodes
                    if n.plat_id == filters["plat_id"]
                    and (not filters.get("bk_host_id__isnull") or n.bk_host_id is None)
                ]

            def query(params):
                if params["ips"][0]["bk_cloud_id"] == LEGACY_UNASSIGNED_CLOUD_ID:
                    return [exact] if exact else []
                if host_id:
                    return [_make_host(host_id, bk_cloud_id=-1)]
                return [_make_host(n.bk_host_id or 702, bk_cloud_id=-1) for n in nodes if n.plat_id == -1]

            with mock.patch.object(
                GetHostById, "perform_request", return_value=[_make_host(702, bk_cloud_id=-1)]
            ), mock.patch.object(WebUptimeCheckNode.objects, "filter", side_effect=select), mock.patch.object(
                GetHostByIP, "perform_request", side_effect=query
            ), mock.patch.object(
                WebUptimeCheckNode.objects, "create", return_value=legacy
            ) as create:
                target = {"bk_biz_id": 2, "ip": "127.0.0.1", "bk_cloud_id": cloud}
                if host_id:
                    target["bk_host_id"] = host_id
                result = resource.import_node({"target_conf": target, "node_conf": {}}, 2)
                if created_host_id:
                    create.assert_called_once()
                    self.assertEqual(create.call_args[1]["bk_host_id"], created_host_id)
                elif host_id:
                    create.assert_not_called()
                elif exact and not any(n.bk_host_id == exact.bk_host_id for n in nodes):
                    create.assert_called_once()
                    self.assertEqual(create.call_args[1]["bk_host_id"], 701)
                return result

        exact = _make_host(701, bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID)
        self.assertEqual(run([current], LEGACY_UNASSIGNED_CLOUD_ID, exact)["detail"]["node_id"], 1)
        for nodes in ([legacy, current], [current, legacy]):
            self.assertEqual(run(nodes, -1)["detail"]["node_id"], 2)
            self.assertEqual(run(nodes, LEGACY_UNASSIGNED_CLOUD_ID, exact)["detail"]["node_id"], 1)
            # 旧节点仍在库，原区主机已迁走，此时只能匹配 CMDB 中的当前主机。
            self.assertEqual(run(nodes, LEGACY_UNASSIGNED_CLOUD_ID)["detail"]["node_id"], 2)
        self.assertFalse(run([legacy], LEGACY_UNASSIGNED_CLOUD_ID)["result"])
        with mock.patch("api.cmdb.default.get_host_by_ip_compat", return_value=[_make_host(703, bk_cloud_id=-1)]):
            current.install_agent.reset_mock()
            result = run([current], -1, created_host_id=703)
            self.assertTrue(result["result"])
            self.assertNotEqual(result["detail"]["node_id"], current.id)
            current.install_agent.assert_not_called()
        self.assertEqual(run([current], LEGACY_UNASSIGNED_CLOUD_ID)["detail"]["node_id"], 2)
        unbound = SimpleNamespace(id=4, plat_id=-1, bk_host_id=None, install_agent=mock.Mock())
        self.assertEqual(run([unbound], -1, host_id=702)["detail"]["node_id"], 4)
        self.assertEqual(run([unbound], LEGACY_UNASSIGNED_CLOUD_ID)["detail"]["node_id"], 4)
        old_unbound = SimpleNamespace(
            id=5, plat_id=LEGACY_UNASSIGNED_CLOUD_ID, bk_host_id=None, install_agent=mock.Mock()
        )
        self.assertEqual(run([old_unbound], -1, host_id=702)["detail"]["node_id"], 5)
        self.assertFalse(run([old_unbound], -1, exact=exact, host_id=702)["result"])
        old_unbound.install_agent.assert_called_once()
        for cloud in (-1, LEGACY_UNASSIGNED_CLOUD_ID):
            rejected = run([current, duplicate], cloud)
            self.assertFalse(rejected["result"])
            self.assertIn("bk_host_id", rejected["detail"]["error_mes"])
        duplicate.install_agent.assert_not_called()

    def test_heartbeat_uses_latest_per_business_and_secondary_address(self):
        raw = {"host": {"bk_host_id": 711, "bk_cloud_id": -1, "bk_host_innerip": "127.0.0.1,127.0.0.2"}, "topo": []}
        host = Host(_host_from_raw(raw, 2))
        other = _make_host(712, ip="127.0.0.1", bk_cloud_id=-1, bk_biz_id=3)
        old = {"ip": "127.0.0.2", "bk_cloud_id": "90000001", "_time_": 10, "version": "old", "status": 1}
        new = dict(old, bk_cloud_id="-1", _time_=20, version="new", status=0)
        service = UptimeCheckBeatResource()
        for rows in ([old, new], [new, old], [dict(old, bk_cloud_id="-1"), new]):

            def query(data):
                if int(data["bk_biz_id"]) == 3:
                    return [dict(old, ip="127.0.0.1", _time_=100)]
                return rows

            with mock.patch("monitor_web.uptime_check.resources.is_ipv6_biz", return_value=False), mock.patch.object(
                GetBeatDataResource, "perform_request", side_effect=query
            ), mock.patch.object(service, "get_bad_agent", return_value=[]), mock.patch.object(
                GetHostByIP, "perform_request", return_value=[host, other]
            ):
                status = service.return_with_dict(hosts=[host, other])
            self.assertEqual((status[711]["version"], status[711]["status"]), ("new", 0))
            self.assertEqual(status[712]["version"], "old")
            self.assertNotIn("127.0.0.1|-1", status)
            for cloud in ("-1", "90000001"):
                self.assertIs(status["127.0.0.2|" + cloud], status[711])

    def test_beat_does_not_borrow_an_unbound_hosts_signal(self):
        from monitor_web.uptime_check.constants import BEAT_STATUS

        node_host = _make_host(701, bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID)
        other = _make_host(702, bk_cloud_id=-1)
        beat = dict(ip=node_host.bk_host_innerip, bk_cloud_id=-1, bk_biz_id=2, status=0)
        service = UptimeCheckBeatResource()
        with mock.patch.object(service, "get_bad_agent", return_value=[]), mock.patch.object(
            service, "get_beat_data", side_effect=lambda **kw: kw["heartbeats"].append(beat)
        ), mock.patch.object(GetHostByIP, "perform_request") as query:
            query.return_value = [node_host, other]
            self.assertEqual(service.return_with_dict(hosts=[node_host])[701]["status"], BEAT_STATUS["DOWN"])
            query.return_value = [node_host]
            self.assertEqual(service.return_with_dict(hosts=[node_host])[701]["status"], 0)

    def test_get_node_host_dict_isolates_same_ip_and_excludes_unrelated_hosts(self):
        node_biz2 = SimpleNamespace(
            id=1, bk_biz_id=2, ip="127.0.0.1", plat_id=LEGACY_UNASSIGNED_CLOUD_ID, bk_host_id=None
        )
        node_biz3 = SimpleNamespace(
            id=2, bk_biz_id=3, ip="127.0.0.1", plat_id=LEGACY_UNASSIGNED_CLOUD_ID, bk_host_id=None
        )
        host_biz2 = _make_host(701, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        host_biz3 = _make_host(702, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=3)
        unrelated_other_biz = _make_host(799, ip="127.0.0.1", bk_cloud_id=0, bk_biz_id=99)

        with mock.patch.object(
            GetHostWithoutBiz,
            "perform_request",
            return_value={"hosts": [host_biz2, host_biz3, unrelated_other_biz]},
        ):
            mapping = get_node_host_dict([node_biz2, node_biz3])

        self.assertEqual(mapping[("node", 1)].bk_host_id, 701)
        self.assertEqual(mapping[("node", 2)].bk_host_id, 702)
        self.assertNotIn(799, mapping)

    def test_overview_heartbeat_uses_the_node_business_and_exact_cloud(self):
        from monitor_web.overview import tools

        node = SimpleNamespace(
            id=1,
            bk_biz_id=2,
            ip="127.0.0.1",
            plat_id=LEGACY_UNASSIGNED_CLOUD_ID,
            bk_host_id=None,
            name="node",
            carrieroperator="",
        )
        info = SimpleNamespace(bk_biz_id=2, alerts=[], SCENARIO=["uptimecheck"])
        other = _make_host(703, bk_cloud_id=-1, bk_biz_id=3)
        old = _make_host(701, bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID)
        new = _make_host(702, bk_cloud_id=-1)
        with mock.patch.object(tools.UptimeCheckNode.objects, "filter", return_value=[node]), mock.patch.object(
            tools.UptimeCheckTask.objects, "filter", return_value=[]
        ), mock.patch.object(tools.StrategyModel.objects, "filter", return_value=[]), mock.patch.object(
            GetHostWithoutBiz, "perform_request"
        ) as query, mock.patch.object(
            tools, "resource", mock.MagicMock()
        ) as resources:
            beat = resources.uptime_check.uptime_check_beat.return_with_dict
            beat.return_value = {701: {"status": 0}, 702: {"status": -1}, "127.0.0.1|90000001": {"status": 0}}

            def status(hosts):
                query.return_value = {"hosts": hosts}
                return tools.UptimeCheckMonitorInfo.abnormal_info(info)["node"]["abnormal_nodes"][0]["status"]

            self.assertEqual(status([other]), int(tools.BEAT_STATUS["INVALID"]))
            node.bk_host_id = other.bk_host_id
            self.assertEqual(status([other]), int(tools.BEAT_STATUS["INVALID"]))
            beat.assert_not_called()
            node.bk_host_id = None
            self.assertEqual(status([new, old]), 0)
            beat.assert_called_once_with(bk_biz_id=2, hosts=[old])
            self.assertEqual(status([new]), -1)

    def test_adapt_new_node_id_and_beat_queries_support_ipv6_and_dual_unassigned_cloud(self):
        empty_qs = mock.MagicMock()
        empty_qs.values.return_value = []
        empty_qs.filter.return_value = empty_qs
        hit_qs = mock.MagicMock()
        hit_qs.values.return_value = [{"id": 99, "name": "v6-node", "plat_id": -1, "ip": "2001:db8::11"}]
        root_qs = mock.MagicMock()
        own_qs = mock.MagicMock()
        own_qs.filter.side_effect = [empty_qs, hit_qs]
        root_qs.filter.return_value = own_qs

        with mock.patch.object(WebUptimeCheckNode.objects, "filter", return_value=root_qs):
            nodes = WebUptimeCheckNode.adapt_new_node_id(2, "{}:2001:db8::11".format(LEGACY_UNASSIGNED_CLOUD_ID))
        self.assertEqual(nodes[0]["id"], "{}:2001:db8::11".format(LEGACY_UNASSIGNED_CLOUD_ID))

        mock_ds_cls = mock.MagicMock(return_value="fake-ds")
        with mock.patch.object(
            GetHostByIP, "perform_request", return_value=[_make_host(11, bk_cloud_id=-1)]
        ), mock.patch("monitor_web.uptime_check.serializers.is_ipv6_biz", return_value=False), mock.patch(
            "monitor_web.uptime_check.serializers.load_data_source", return_value=mock_ds_cls
        ), mock.patch(
            "monitor_web.uptime_check.serializers.UnifyQuery"
        ) as mocked_uq:
            mocked_uq.return_value.query_data.return_value = [{"_result_": 1}]
            ok = UptimeCheckNodeSerializer().node_beat_check(
                {"bk_biz_id": 2, "ip": "127.0.0.1", "plat_id": LEGACY_UNASSIGNED_CLOUD_ID}
            )
        self.assertTrue(ok)
        promql = mock_ds_cls.call_args_list[0][1]["promql"]
        self.assertIn("bk_cloud_id=~'-1|90000001'", promql)

        mock_beat_ds_cls = mock.MagicMock(return_value="fake-beat-ds")
        with mock.patch(
            "monitor_web.uptime_check.resources.load_data_source", return_value=mock_beat_ds_cls
        ), mock.patch("monitor_web.uptime_check.resources.UnifyQuery") as mocked_beat_uq:
            mocked_beat_uq.return_value.query_data.return_value = []
            GetBeatDataResource().perform_request({"bk_biz_id": "2", "ips": [{"ip": "127.0.0.1", "bk_cloud_id": "-1"}]})
        beat_promql = mock_beat_ds_cls.call_args_list[0][1]["promql"]
        self.assertIn('bk_cloud_id=~"-1|90000001"', beat_promql)

        # UptimeCheckBeatResource.return_with_dict: 切换期旧 90000001 心跳 + bad_agent 不抛 KeyError，纯 IPv6 不抛 AssertionError
        host_unassigned = _make_host(711, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        host_pure_v6 = _make_host(
            712, ip="", ipv6="2001:0db8:0000:0000:0000:0000:0000:0011", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2
        )
        beat_res = UptimeCheckBeatResource()
        with mock.patch.object(
            beat_res,
            "get_beat_data",
            side_effect=lambda biz_hosts, bk_biz_id, heartbeats, lock: heartbeats.append(
                {"ip": "127.0.0.1", "bk_cloud_id": str(LEGACY_UNASSIGNED_CLOUD_ID), "status": 0, "version": "2.0"}
            ),
        ), mock.patch.object(beat_res, "get_bad_agent", return_value={711, 712}), mock.patch.object(
            GetHostByIP, "perform_request", return_value=[host_unassigned, host_pure_v6]
        ):
            status_map = beat_res.return_with_dict(bk_biz_id=2, hosts=[host_unassigned, host_pure_v6])
        self.assertEqual(status_map[711]["gse_status"], "-1")
        self.assertEqual(status_map["127.0.0.1|-1"]["gse_status"], "-1")
        self.assertEqual(status_map["127.0.0.1|90000001"]["gse_status"], "-1")
        self.assertEqual(status_map[712]["gse_status"], "-1")


class TestMonitorWebResourcesCompat(TestCase):
    def test_beat_does_not_use_other_hosts_heartbeat(self):
        from core.errors.uptime_check import UptimeCheckProcessError

        host = _make_host(11, bk_cloud_id=-1)
        other = _make_host(12, bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID)
        with mock.patch.object(GetHostByIP, "perform_request", return_value=[host, other]), mock.patch.object(
            GetHostById, "perform_request", return_value=[host]
        ), mock.patch("monitor_web.uptime_check.serializers.is_ipv6_biz", return_value=False), mock.patch(
            "monitor_web.uptime_check.serializers.load_data_source"
        ) as ds, mock.patch(
            "monitor_web.uptime_check.serializers.UnifyQuery"
        ) as uq:
            uq.return_value.query_data.return_value = []
            with self.assertRaises(UptimeCheckProcessError):
                UptimeCheckNodeSerializer().node_beat_check({"bk_biz_id": 2, "bk_host_id": 11})
            self.assertIn("bk_cloud_id='-1'", ds.return_value.call_args[1]["promql"])

    def test_plugin_check_refuses_out_of_business_id(self):
        with mock.patch.object(GetHostById, "perform_request", return_value=[]), mock.patch.object(
            PluginSearch, "perform_request"
        ) as search:
            with self.assertRaises(CustomException):
                CheckPluginVersionResource().perform_request(
                    {
                        "bk_biz_id": 2,
                        "collect_type": "Process",
                        "target_node_type": "INSTANCE",
                        "target_nodes": [{"bk_host_id": 11}, {"ip": "127.0.0.2"}],
                    }
                )
            search.assert_not_called()

    def test_plugin_version_checks_every_batch_for_direct_and_mixed_targets(self):
        ids = [{"bk_host_id": i} for i in range(1, 501)]
        for last in ({"bk_host_id": 501}, {"ip": "127.0.0.1", "bk_cloud_id": 0}):
            with self.subTest(last=last):
                batches = []

                def search(params):
                    batch = params["bk_host_id"]
                    self.assertEqual(params["bk_biz_id"], [2])
                    batches.append(batch)
                    self.assertEqual(params["pagesize"], len(batch))
                    return {
                        "list": [
                            {
                                "inner_ip": "127.0.0.1",
                                "bk_cloud_id": 0,
                                "plugin_status": [
                                    {"name": "bkmonitorbeat", "version": "0.0.1" if hid == 501 else "9.0.0"}
                                ],
                            }
                            for hid in batch
                        ]
                    }

                with mock.patch.object(
                    GetHostByIP, "perform_request", return_value=[_make_host(501)]
                ), mock.patch.object(
                    GetHostById, "perform_request", side_effect=lambda p: [_make_host(i) for i in p["bk_host_ids"]]
                ), mock.patch.object(
                    PluginSearch, "perform_request", side_effect=search
                ):
                    result = CheckPluginVersionResource().perform_request(
                        {
                            "bk_biz_id": 2,
                            "collect_type": "Process",
                            "target_node_type": "INSTANCE",
                            "target_nodes": ids + [last],
                        }
                    )
                self.assertEqual(batches, [list(range(1, 501)), [501]])
                self.assertFalse(result["result"])
                self.assertEqual(result["invalid_host"]["bkmonitorbeat"], [("127.0.0.1", 0)])

    def test_strategy_list_uses_host_id_for_bound_targets_and_all_addresses_for_others(self):
        from monitor_web.strategies.resources import v2

        raw = {"host": {"bk_host_id": 102, "bk_cloud_id": -1, "bk_host_innerip": "127.0.0.1,127.0.0.2"}, "topo": []}
        host = Host(_host_from_raw(raw, 2))
        address = {"bk_target_ip": "127.0.0.2", "bk_target_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}
        items = [
            SimpleNamespace(strategy_id=i, target=[[{"field": "bk_target_ip", "value": [target]}]])
            for i, target in enumerate([dict(address, bk_host_id=101), dict(address, bk_host_id=102), address], 1)
        ]
        strategies = mock.MagicMock()
        with mock.patch.object(v2.ItemModel.objects, "filter", return_value=items), mock.patch.object(
            v2.QueryConfigModel.objects, "filter"
        ), mock.patch("api.cmdb.default.get_host_by_ip_compat", return_value=[host]), mock.patch.object(
            v2, "api", mock.MagicMock()
        ), mock.patch.object(
            GetHostByIP, "perform_request", return_value=[host]
        ):
            v2.GetStrategyListV2Resource.filter_by_ip([{"ip": "127.0.0.2", "bk_cloud_id": -1}], strategies, 2)
        self.assertEqual(strategies.filter.call_args[1]["id__in"], {2, 3})

    def test_strategy_list_only_falls_back_from_legacy_when_exact_is_absent(self):
        from monitor_web.strategies.resources import v2

        old = _make_host(101, bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID)
        new = _make_host(102, bk_cloud_id=-1)
        ip = old.bk_host_innerip
        items = [
            SimpleNamespace(strategy_id=i, target=[[{"field": "ip", "value": [{"ip": ip, "bk_cloud_id": cloud}]}]])
            for i, cloud in enumerate((LEGACY_UNASSIGNED_CLOUD_ID, -1), 1)
        ]
        with mock.patch.object(v2.ItemModel.objects, "filter", return_value=items), mock.patch.object(
            v2.QueryConfigModel.objects, "filter"
        ), mock.patch("api.cmdb.default.get_host_by_ip_compat") as query, mock.patch.object(
            v2, "api", mock.MagicMock()
        ), mock.patch.object(
            GetHostByIP, "perform_request"
        ) as exact:
            for host, candidates, expected in (
                (old, [old], {1}),
                (new, [new], {1, 2}),
                (new, [new, old], {2}),
                (old, [new, old], {1}),
                (new, [new, _make_host(103, bk_cloud_id=-1)], set()),
            ):
                query.return_value = [host]
                exact.return_value = candidates
                strategies = mock.MagicMock()
                v2.GetStrategyListV2Resource.filter_by_ip([{"ip": ip, "bk_cloud_id": host.bk_cloud_id}], strategies, 2)
                self.assertEqual(strategies.filter.call_args[1]["id__in"], expected)

    def test_uptime_chart_exact_node_wins_over_alias(self):
        from monitor_web.scene_view.resources import uptime_check as scene

        task = mock.MagicMock(bk_biz_id=2)
        old = SimpleNamespace(id=1, ip="127.0.0.1", plat_id=LEGACY_UNASSIGNED_CLOUD_ID, bk_host_id=None)
        new = SimpleNamespace(id=2, ip=old.ip, plat_id=-1, bk_host_id=None)
        resource = object.__new__(scene.GetUptimeCheckTaskDataResource)
        params = {
            "bk_biz_id": 2,
            "task_id": 1,
            "metric_field": "available",
            "start_time": 0,
            "end_time": 60,
            "data_format": "time_series_chart",
        }
        with mock.patch.object(scene.UptimeCheckTask.objects, "get", return_value=task), mock.patch.object(
            scene.UptimeCheckNode.objects, "filter", return_value=[]
        ), mock.patch.object(scene, "is_ipv6_biz", return_value=False), mock.patch.object(
            scene, "load_data_source"
        ), mock.patch.object(
            scene, "UnifyQuery"
        ), mock.patch.object(
            resource, "get_time_series_chart"
        ) as chart:
            for nodes in ([old, new], [new, old]):
                task.nodes.all.return_value = nodes
                resource.perform_request(params)
                mapping = chart.call_args[0][2]
                self.assertIs(mapping[(old.ip, old.plat_id)], old)
                self.assertIs(mapping[(new.ip, new.plat_id)], new)

    def test_static_targets_keep_bound_and_unbound_addresses_separate(self):
        bound = {"bk_host_id": 101, "bk_target_ip": "127.0.0.1", "bk_target_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}
        unbound = {"bk_target_ip": "127.0.0.2", "bk_target_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}
        for method in ("eq", "neq"):
            resolved = {
                ("127.0.0.1", str(LEGACY_UNASSIGNED_CLOUD_ID)): _make_host(101, bk_cloud_id=-1),
                ("127.0.0.2", str(LEGACY_UNASSIGNED_CLOUD_ID)): _make_host(102, ip="127.0.0.2", bk_cloud_id=-1),
            }
            cond = TargetCondition(
                [[{"field": "bk_target_ip", "method": method, "value": [bound, unbound]}]],
                resolve_hosts=lambda addresses: resolved,
            )
            for cloud in (LEGACY_UNASSIGNED_CLOUD_ID, -1):
                event = {"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": cloud}
                self.assertEqual(cond.is_match(dict(event, bk_host_id=102)), method == "neq")
                self.assertEqual(cond.is_match(dict(event, bk_host_id="101")), method == "eq")
                self.assertEqual(cond.is_match(event), method == "eq")
                self.assertEqual(cond.is_match(dict(event, bk_target_ip="127.0.0.2", bk_host_id=102)), method == "eq")

    def test_target_condition_range_fields_and_shield_detect_match_legacy_and_new_unassigned(self):
        legacy_target = [
            [
                {
                    "field": "bk_target_ip",
                    "method": "eq",
                    "value": [{"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}],
                }
            ]
        ]
        self.assertFalse(
            TargetCondition(legacy_target).is_match({"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": "-1"})
        )
        cond = TargetCondition(
            legacy_target,
            resolve_hosts=lambda addresses: {
                ("127.0.0.1", str(LEGACY_UNASSIGNED_CLOUD_ID)): _make_host(101, bk_cloud_id=-1)
            },
        )
        self.assertTrue(cond.is_match({"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": "-1"}))
        self.assertTrue(cond.is_match({"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": "90000001"}))
        self.assertFalse(cond.is_match({"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": "0"}))

        agg_cond = load_agg_condition_instance(
            [
                {
                    "key": "bk_target_ip",
                    "method": "eq",
                    "value": [{"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": str(LEGACY_UNASSIGNED_CLOUD_ID)}],
                }
            ]
        )
        self.assertTrue(agg_cond.is_match({"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": "-1"}))
        self.assertFalse(agg_cond.is_match({"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": "0"}))

        # 单维度云区域匹配（告警分派 / 维度屏蔽 / agg_condition）
        for cloud_field in ("bk_cloud_id", "bk_target_cloud_id", "host.bk_cloud_id", "tags.bk_target_cloud_id"):
            cloud_cond = load_condition_instance(
                [[{"field": cloud_field, "method": "eq", "value": [str(LEGACY_UNASSIGNED_CLOUD_ID)]}]]
            )
            self.assertTrue(cloud_cond.is_match({cloud_field: "-1"}))
            self.assertFalse(cloud_cond.is_match({cloud_field: "0"}))

        str_ip_cond = load_condition_instance([[{"field": "ip", "method": "eq", "value": ["127.0.0.1|90000001"]}]])
        self.assertTrue(str_ip_cond.is_match({"ip": "127.0.0.1|-1"}))

        shield_mgr = object.__new__(ShieldDetectManager)
        shield_obj = SimpleNamespace(
            dimension_config={
                "bk_target_ip": [{"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}]
            }
        )
        self.assertTrue(shield_mgr.is_shielded(shield_obj, {"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": "-1"}))
        self.assertFalse(shield_mgr.is_shielded(shield_obj, {"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": "0"}))

    def test_get_host_instance_keeps_secondary_addresses_internal(self):
        raw = {
            "host": {
                "bk_host_id": 11,
                "bk_cloud_id": -1,
                "bk_host_innerip": "127.0.0.1,127.0.0.2",
                "bk_host_innerip_v6": "2001:db8::1,2001:db8::2",
                "bk_host_outerip": "",
                "bk_os_type": "1",
                "bk_cloud_name": "area",
            },
            "topo": [],
        }
        host = Host(_host_from_raw(raw, 2))
        for addresses in (["127.0.0.2"], ["2001:db8::2"], ["127.0.0.2", "2001:db8::2"]):
            with mock.patch.object(GetHostByIP, "perform_request", side_effect=[[], [host]]), mock.patch(
                "monitor_web.commons.cc.resources.backend_resources.resource",
                SimpleNamespace(cc=SimpleNamespace(get_agent_status=lambda *a, **k: {})),
            ):
                result = GetHostInstanceByIpResource().perform_request(
                    {
                        "bk_biz_id": 2,
                        "ip_list": [{"ip": ip, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID} for ip in addresses],
                        "with_external_ips": True,
                    }
                )
            self.assertEqual(
                [(h["bk_host_id"], h["ip"], h["is_external_ip"]) for h in result], [(11, addresses[0], False)]
            )

    def test_secondary_address_is_scoped_to_requested_cloud(self):
        first = _make_host(11, bk_cloud_id=0)
        first.inner_addresses = ["127.0.0.1", "127.0.0.2"]
        other = _make_host(12, bk_cloud_id=-1)
        with mock.patch.object(GetHostByIP, "perform_request", side_effect=[[first], [other]]), mock.patch(
            "monitor_web.commons.cc.resources.backend_resources.resource",
            SimpleNamespace(cc=SimpleNamespace(get_agent_status=lambda *args: {})),
        ):
            result = GetHostInstanceByIpResource().perform_request(
                {
                    "bk_biz_id": 2,
                    "ip_list": [
                        {"ip": "127.0.0.2", "bk_cloud_id": 0},
                        {"ip": "127.0.0.1", "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID},
                    ],
                    "with_external_ips": True,
                }
            )
            self.assertEqual({r["bk_host_id"]: r["ip"] for r in result}, {11: "127.0.0.2", 12: "127.0.0.1"})

    def test_get_host_instance_by_ip_handles_blank_ip_mixed_host_id_and_legacy_ip(self):
        host_by_id = _make_host(1001, ip="127.0.0.1", bk_cloud_id=0, bk_biz_id=2)
        host_by_legacy_ip = _make_host(1002, ip="127.0.0.2", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)

        fake_resource = SimpleNamespace(cc=SimpleNamespace(get_agent_status=lambda *a, **kw: {1001: 0, 1002: 0}))
        with mock.patch.object(
            GetHostById,
            "perform_request",
            return_value=[host_by_id],
        ) as mocked_by_id, mock.patch.object(
            GetHostByIP,
            "perform_request",
            side_effect=[[], [host_by_legacy_ip]],
        ) as mocked_by_ip, mock.patch(
            "monitor_web.commons.cc.resources.backend_resources.resource",
            fake_resource,
        ):
            res = GetHostInstanceByIpResource().perform_request(
                {
                    "bk_biz_id": 2,
                    "with_external_ips": True,
                    "ip_list": [
                        {"bk_host_id": 1001, "ip": ""},
                        {"ip": "127.0.0.2", "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID},
                    ],
                }
            )

        by_id_map = {item["bk_host_id"]: item for item in res}
        self.assertEqual(set(by_id_map.keys()), {1001, 1002})
        self.assertEqual(by_id_map[1001]["ip"], "127.0.0.1")
        self.assertTrue(by_id_map[1001]["is_innerip"])
        self.assertFalse(by_id_map[1001]["is_outerip"])
        mocked_by_id.assert_called_once()
        self.assertEqual(mocked_by_ip.call_count, 2)

    def test_get_host_info_process_list_and_proxy_host_info_unassigned_guards(self):
        slz = GetHostInfoResource.RequestSerializer(data={"bk_biz_id": 2, "ip": "127.0.0.1", "bk_cloud_id": 0})
        self.assertTrue(slz.is_valid(), slz.errors)
        bad_slz = GetHostInfoResource.RequestSerializer(data={"bk_biz_id": 2, "ip": "127.0.0.1"})
        with self.assertRaises(ValidationError):
            bad_slz.is_valid(raise_exception=True)

        dup_a = _make_host(1101, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        dup_b = _make_host(1102, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        for query_cloud, side_vals in (
            (LEGACY_UNASSIGNED_CLOUD_ID, [[], [dup_a, dup_b]]),
            (UNASSIGNED_CLOUD_ID, [[dup_a, dup_b]]),
        ):
            with mock.patch("api.cmdb.default.api.cmdb.get_host_by_ip", side_effect=list(side_vals)):
                self.assertIsNone(
                    GetHostInfoResource().request({"bk_biz_id": 2, "ip": "127.0.0.1", "bk_cloud_id": query_cloud})
                )
            with mock.patch("api.cmdb.default.api.cmdb.get_host_by_ip", side_effect=list(side_vals)):
                self.assertEqual(
                    GetHostProcessListResource().request(
                        {"bk_biz_id": 2, "bk_target_ip": "127.0.0.1", "bk_target_cloud_id": query_cloud}
                    ),
                    [],
                )

        blank_ip_slz = GetHostInfoResource.RequestSerializer(data={"bk_biz_id": 2, "bk_host_id": 1101, "ip": ""})
        self.assertTrue(blank_ip_slz.is_valid(), blank_ip_slz.errors)

        # CmdbUtil.get_target_hosts & CheckPluginVersionResource 支持混合 bk_host_id(ip="") 与存量 IP 节点
        host_1201 = _make_host(1201, ip="", ipv6="2001:db8::11", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        host_1202 = _make_host(1202, ip="127.0.0.2", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        with mock.patch.object(GetHostById, "perform_request", return_value=[host_1201]), mock.patch.object(
            GetHostByIP, "perform_request", side_effect=[[], [host_1202]]
        ):
            cmdb_hosts = CmdbUtil.get_target_hosts(
                2,
                [
                    [
                        {
                            "field": "ip",
                            "value": [
                                {"bk_host_id": 1201, "ip": "", "bk_cloud_id": -1},
                                {"ip": "127.0.0.2", "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID},
                            ],
                        }
                    ]
                ],
            )
        self.assertEqual([h.bk_host_id for h in cmdb_hosts], [1201, 1202])

        with mock.patch.object(GetHostById, "perform_request", return_value=[host_1201]), mock.patch.object(
            GetHostByIP, "perform_request", side_effect=[[], [host_1202]]
        ), mock.patch.object(PluginSearch, "perform_request", return_value={"list": []}):
            chk_res = CheckPluginVersionResource().perform_request(
                {
                    "bk_biz_id": 2,
                    "collect_type": "Process",
                    "target_node_type": "INSTANCE",
                    "target_nodes": [
                        {"bk_host_id": 1201, "ip": ""},
                        {"ip": "127.0.0.2", "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID},
                    ],
                }
            )
        self.assertTrue(chk_res["result"])

        fake_api = SimpleNamespace(
            node_man=SimpleNamespace(
                get_proxies_by_biz=lambda **kw: [
                    {"bk_cloud_id": -1, "inner_ip": "127.0.0.1"},
                    {"bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID, "inner_ip": "127.0.0.2"},
                    {"bk_cloud_id": 2, "inner_ip": "127.0.0.3"},
                ]
            )
        )
        with mock.patch.object(ProxyHostInfo, "get_listen_port", return_value=10205), mock.patch(
            "monitor_web.custom_report.resources.api", fake_api
        ):
            proxies = ProxyHostInfo().perform_request({"bk_biz_id": 2})
        non_zero_clouds = [p["bk_cloud_id"] for p in proxies if p["bk_cloud_id"] != 0]
        self.assertEqual(non_zero_clouds, [2])

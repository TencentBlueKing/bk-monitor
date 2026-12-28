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
import base64
from types import SimpleNamespace
from unittest import TestCase, mock

from django.test import override_settings

from alarm_backends.constants import NO_DATA_TAG_DIMENSION
from alarm_backends.core.cache import key as cache_key
from alarm_backends.core.cache.cmdb.base import mem_cache
from alarm_backends.core.cache.cmdb.host import HostManager
from alarm_backends.core.cache.strategy import TargetShieldProcessor
from alarm_backends.core.context.content import DefaultContent
from alarm_backends.core.control.item import Item
from alarm_backends.core.detect_result import ANOMALY_LABEL, CheckResult
from alarm_backends.service.access.data.filters import HostStatusFilter
from alarm_backends.service.access.data.fullers import TopoNodeFuller
from alarm_backends.service.access.event.records.custom_event import (
    GseCustomStrEventRecord,
)
from alarm_backends.service.access.event.records.ping import PingFilter
from alarm_backends.service.alert.enricher.cmdb import CMDBEnricher
from alarm_backends.service.alert.manager.checker.close import CloseStatusChecker
from alarm_backends.service.converge.shield.shielder.saas_config import HostShielder
from alarm_backends.service.nodata.scenarios.base import HostScenario
from api.cmdb.default import (
    LEGACY_UNASSIGNED_CLOUD_ID,
    UNASSIGNED_CLOUD_ID,
    _host_from_raw,
)
from api.cmdb.define import Business, Host, TopoNode
from bkmonitor.utils.common_utils import count_md5
from bkmonitor.utils.local import local
from bkmonitor.utils.range import load_condition_instance
from bkmonitor.utils.range.target import TargetCondition
from constants.alert import EventTargetType
from metadata.models.ping_server import PingServerSubscriptionConfig
from metadata.task.ping_server import refresh_ping_conf


def _make_host(
    bk_host_id,
    ip="127.0.0.1",
    bk_cloud_id=0,
    bk_biz_id=2,
    ipv6="",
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
            "bk_os_type": "1",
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


class TestAlarmBackendsUnassignedCloudCompat(TestCase):
    def setUp(self):
        HostManager.clear()
        local.host_cache = {}

    def tearDown(self):
        HostManager.clear()
        local.host_cache = {}

    def test_global_unique_requires_all_businesses_and_successful_refresh(self):
        raw = {
            "host": {
                "bk_host_id": 801,
                "bk_cloud_id": -1,
                "bk_host_innerip": "127.0.0.1,127.0.0.3",
                "bk_host_innerip_v6": "2001:db8::1,2001:db8::2",
            },
            "topo": [],
        }
        first = Host(_host_from_raw(raw, 2))
        second = _make_host(802, bk_cloud_id=-1, bk_biz_id=3)
        self.assertEqual(first.bk_host_innerip, "127.0.0.1")
        self.assertEqual(first.bk_host_innerip_v6, "2001:db8::1")
        self.assertIn(",", raw["host"]["bk_host_innerip"])

        def lookup(ip="127.0.0.1"):
            return HostManager.get_global_unique(ip, LEGACY_UNASSIGNED_CLOUD_ID, using_mem=True)

        intermediate = []

        def hosts(bk_biz_id):
            if bk_biz_id == 3:
                intermediate.append(lookup())
                return [second]
            return [first]

        HostManager.cache.hset(HostManager.CACHE_KEY, "127.0.0.1|-1", HostManager.serialize(first))
        self.assertIsNone(lookup())
        with mock.patch(
            "alarm_backends.core.cache.cmdb.base.api.cmdb.get_business",
            return_value=[Business(bk_biz_id=2), Business(bk_biz_id=3)],
        ), mock.patch(
            "alarm_backends.core.cache.cmdb.host.api.cmdb.get_host_by_topo_node", side_effect=hosts
        ) as fetch, mock.patch.object(
            HostManager, "fill_attr_to_hosts"
        ):
            HostManager.refresh()
            self.assertEqual(intermediate, [None])
            self.assertIsNone(lookup())
            self.assertEqual(lookup("127.0.0.3").bk_host_id, 801)
            with mock.patch.object(HostManager.cache, "hget", wraps=HostManager.cache.hget) as reads:
                for ip in ("127.0.0.3", "2001:db8::2"):
                    self.assertEqual(HostManager.get(ip, LEGACY_UNASSIGNED_CLOUD_ID, bk_biz_id=2).bk_host_id, 801)
                self.assertNotIn(HostManager.BIZ_IP_INDEX_KEY, [call[0][0] for call in reads.call_args_list])
            fetch.side_effect = [[first], RuntimeError("CMDB unavailable")]
            HostManager.refresh()
            self.assertIsNone(lookup("127.0.0.3"))

    def test_host_manager_biz_isolation_ipv6_multi_ip_and_global_unique(self):
        host_biz2 = _make_host(
            801,
            ip="127.0.0.1,127.0.0.3",
            ipv6="2001:0db8:0000:0000:0000:0000:0000:0011",
            bk_cloud_id=UNASSIGNED_CLOUD_ID,
            bk_biz_id=2,
        )
        host_biz3 = _make_host(802, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=3)
        host_direct = _make_host(803, ip="127.0.0.1", bk_cloud_id=0, bk_biz_id=3)

        def _topo_hosts(bk_biz_id, **kwargs):
            return [h for h in (host_biz2, host_biz3, host_direct) if h.bk_biz_id == bk_biz_id]

        with mock.patch(
            "alarm_backends.core.cache.cmdb.base.api.cmdb.get_business",
            return_value=[Business(bk_biz_id=2), Business(bk_biz_id=3)],
        ), mock.patch(
            "alarm_backends.core.cache.cmdb.host.api.cmdb.get_host_by_topo_node", side_effect=_topo_hosts
        ), mock.patch.object(
            HostManager, "fill_attr_to_hosts"
        ):
            HostManager.refresh()

        self.assertEqual(HostManager.get("127.0.0.1", LEGACY_UNASSIGNED_CLOUD_ID, bk_biz_id=2).bk_host_id, 801)
        self.assertEqual(HostManager.get("127.0.0.3", LEGACY_UNASSIGNED_CLOUD_ID, bk_biz_id=2).bk_host_id, 801)
        self.assertEqual(HostManager.get("2001:db8::11", LEGACY_UNASSIGNED_CLOUD_ID, bk_biz_id=2).bk_host_id, 801)
        self.assertEqual(HostManager.get("127.0.0.1", LEGACY_UNASSIGNED_CLOUD_ID, bk_biz_id=3).bk_host_id, 802)
        self.assertEqual(HostManager.get("127.0.0.1", 0, bk_biz_id=3).bk_host_id, 803)
        self.assertIsNone(HostManager.get("127.0.0.1", 0, bk_biz_id=2))

        # get_global_unique: 127.0.0.1|-1 跨业务重名拒绝串绑；127.0.0.3|-1 全业务唯一命中 801
        self.assertIsNone(HostManager.get_global_unique("127.0.0.1", LEGACY_UNASSIGNED_CLOUD_ID))
        self.assertEqual(HostManager.get_global_unique("127.0.0.3", LEGACY_UNASSIGNED_CLOUD_ID).bk_host_id, 801)

        dup1 = _make_host(811, ip="127.0.0.2", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        dup2 = _make_host(812, ip="127.0.0.2", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        HostManager.cache_by_biz(2, {"127.0.0.2|-1": dup2, "811": dup1, "812": dup2}, force=True)
        self.assertIsNone(HostManager.get("127.0.0.2", LEGACY_UNASSIGNED_CLOUD_ID, bk_biz_id=2))

        HostManager.clear()
        self.assertEqual(HostManager.cache.hkeys(HostManager.BIZ_IP_CACHE_KEY), [])
        self.assertEqual(HostManager.cache.hkeys(HostManager.BIZ_IP_INDEX_KEY), [])
        mem_cache.set("dummy_locmem_key", "val")
        HostManager.clear()
        self.assertIsNone(mem_cache.get("dummy_locmem_key"))

    def test_target_shield_processor_suppresses_legacy_and_new_unassigned_only(self):
        legacy_val = [{"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}]
        strategies = [{"items": [{"target": [[{"field": "bk_target_ip", "method": "eq", "value": legacy_val}]]}]}]
        dyn_target = [[{"field": "host_topo_node", "method": "eq", "value": [{"bk_obj_id": "set", "bk_inst_id": 20}]}]]
        dyn_strategy = {"items": [{"target": dyn_target}]}
        TargetShieldProcessor(strategies + [dyn_strategy], ["biz", "set", "module"]).insert_target(dyn_strategy)
        suppressed_cond = TargetCondition(dyn_strategy["items"][0]["target"])
        self.assertFalse(
            suppressed_cond.is_match(
                {"bk_topo_node": ["set|20"], "bk_target_ip": "127.0.0.1", "bk_target_cloud_id": "-1"}
            )
        )
        self.assertTrue(
            suppressed_cond.is_match(
                {"bk_topo_node": ["set|20"], "bk_target_ip": "127.0.0.1", "bk_target_cloud_id": "0"}
            )
        )

    def test_close_checker_keeps_upgraded_legacy_alert_open_and_closes_migrated_host_without_rebinding(self):
        upgraded_host = _make_host(901, ip="127.0.0.1,127.0.0.3", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        HostManager.cache_by_biz(2, HostManager.to_kv([upgraded_host], contains_host_id_key=True), force=True)

        target_cfg = [
            [{"field": "ip", "method": "eq", "value": [{"ip": "127.0.0.3", "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}]}]
        ]
        fake_item = SimpleNamespace(target=target_cfg, target_condition_obj=TargetCondition(target_cfg))
        fake_alert = SimpleNamespace(
            id="alert-1",
            strategy_id=10,
            bk_biz_id=2,
            top_event={
                "target_type": EventTargetType.HOST,
                "ip": "127.0.0.3",
                "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID,
            },
        )

        checker = CloseStatusChecker([fake_alert])
        with mock.patch.object(checker, "close") as mocked_close:
            is_closed = checker.check_target_not_included(fake_alert, [fake_item])
        self.assertFalse(is_closed)
        mocked_close.assert_not_called()

        # 主机 902 迁出到业务 3，业务 2 同 IP 新增主机 909：带 bk_host_id=902 的旧告警必须直接关闭，严禁重绑到 909
        migrated_902 = _make_host(902, ip="127.0.0.2", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=3)
        new_909_in_biz2 = _make_host(909, ip="127.0.0.2", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        HostManager.cache_by_biz(2, HostManager.to_kv([new_909_in_biz2], contains_host_id_key=True), force=True)
        HostManager.cache_by_biz(3, HostManager.to_kv([migrated_902], contains_host_id_key=True), force=True)
        topo_cfg = [[{"field": "host_topo_node", "method": "eq", "value": [{"bk_obj_id": "set", "bk_inst_id": 20}]}]]
        topo_item = SimpleNamespace(target=topo_cfg, target_condition_obj=TargetCondition(topo_cfg))
        migrated_alert = SimpleNamespace(
            id="alert-2",
            strategy_id=11,
            bk_biz_id=2,
            top_event={
                "target_type": EventTargetType.HOST,
                "bk_host_id": 902,
                "ip": "127.0.0.2",
                "bk_cloud_id": UNASSIGNED_CLOUD_ID,
            },
        )
        checker2 = CloseStatusChecker([migrated_alert])
        with mock.patch.object(checker2, "close") as mocked_close2:
            self.assertTrue(checker2.check_target_not_included(migrated_alert, [topo_item]))
        mocked_close2.assert_called_once()

    def test_fuller_filter_enricher_k8s_shield_and_gse_event_preserve_biz_isolation(self):
        host_biz2 = _make_host(
            911,
            ip="127.0.0.1",
            bk_cloud_id=UNASSIGNED_CLOUD_ID,
            bk_biz_id=2,
            topo_link={"module|10": [TopoNode("module", 10), TopoNode("set", 20)]},
        )
        host_biz3_shielded = _make_host(
            912,
            ip="127.0.0.1",
            bk_cloud_id=UNASSIGNED_CLOUD_ID,
            bk_biz_id=3,
            topo_link={"module|99": [TopoNode("module", 99), TopoNode("set", 98)]},
            bk_state="运营中[无告警]",
        )
        HostManager.cache_by_biz(2, HostManager.to_kv([host_biz2], contains_host_id_key=True), force=True)
        HostManager.cache_by_biz(3, HostManager.to_kv([host_biz3_shielded], contains_host_id_key=True), force=True)

        item_biz2 = SimpleNamespace(id=1, data_source_types=set(), strategy=SimpleNamespace(bk_biz_id=2))
        record = SimpleNamespace(
            dimensions={"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": str(LEGACY_UNASSIGNED_CLOUD_ID)},
            items=[item_biz2],
            is_retains={1: True},
            raw_data={},
        )
        TopoNodeFuller().full(record)
        self.assertEqual(record.dimensions["bk_host_id"], 911)
        self.assertSetEqual(set(record.dimensions["bk_topo_node"]), {"module|10", "set|20"})
        self.assertFalse(HostStatusFilter().filter(record))

        # CMDBEnricher: 批量预取无 N+1 HGET，且严格按业务隔离
        event_biz2 = SimpleNamespace(
            target="127.0.0.1|{}".format(LEGACY_UNASSIGNED_CLOUD_ID),
            target_type=EventTargetType.HOST,
            bk_biz_id=2,
            data={},
            is_dropped=lambda: False,
            drop=mock.MagicMock(),
            set=lambda k, v: event_biz2.data.__setitem__(k, v),
        )
        event_biz4 = SimpleNamespace(
            target="127.0.0.1|{}".format(LEGACY_UNASSIGNED_CLOUD_ID),
            target_type=EventTargetType.HOST,
            bk_biz_id=4,
            data={},
            is_dropped=lambda: False,
            drop=mock.MagicMock(),
            set=lambda k, v: event_biz4.data.__setitem__(k, v),
        )
        HostManager.cache_by_biz(4, {}, force=True)
        with mock.patch.object(HostManager.cache, "hmget", wraps=HostManager.cache.hmget) as reads:
            enricher = CMDBEnricher([event_biz2, event_biz4])
            self.assertNotIn(HostManager.BIZ_IP_INDEX_KEY, [call[0][0] for call in reads.call_args_list])
        with mock.patch.object(HostManager.cache, "hget", side_effect=AssertionError("unexpected per-event HGET")):
            enricher.enrich_event(event_biz2)
            enricher.enrich_event(event_biz4)
        self.assertEqual(event_biz2.data["bk_host_id"], 911)
        self.assertEqual(event_biz2.data["bk_cloud_id"], UNASSIGNED_CLOUD_ID)
        self.assertEqual(event_biz4.data["bk_host_id"], 0)

        # K8s 容器告警 HostShielder (using_api=True): 业务 3 同 IP 屏蔽主机不得误屏蔽业务 2 的 K8s 告警
        k8s_alert_biz2 = SimpleNamespace(
            id="k8s-1",
            strategy_id=12,
            bk_biz_id=2,
            event=SimpleNamespace(target_type="K8S"),
            extra_info=SimpleNamespace(agg_dimensions=["bcs_cluster_id"]),
            dimensions=[{"key": "ip", "value": "127.0.0.1"}, {"key": "bk_cloud_id", "value": -1}],
        )
        self.assertFalse(HostShielder(k8s_alert_biz2).is_matched())

        # 非 CMDB 负空间（如 bkci/bcs bk_biz_id=-100）：已关联 bk_host_id=912 的 K8s 告警不得因 3 != -100 误判迁出而丢失主机屏蔽
        k8s_alert_neg_space = SimpleNamespace(
            id="k8s-neg-1",
            strategy_id=13,
            bk_biz_id=-100,
            event=SimpleNamespace(target_type="K8S"),
            extra_info=SimpleNamespace(agg_dimensions=["bcs_cluster_id"]),
            dimensions=[
                {"key": "ip", "value": "127.0.0.1"},
                {"key": "bk_cloud_id", "value": -1},
                {"key": "bk_host_id", "value": 912},
            ],
        )
        self.assertTrue(HostShielder(k8s_alert_neg_space).is_matched())
        neg_item = SimpleNamespace(id=2, data_source_types=set(), strategy=SimpleNamespace(bk_biz_id=-100))
        neg_record = SimpleNamespace(
            dimensions={"bk_host_id": 911, "bk_target_ip": "127.0.0.1", "bk_target_cloud_id": "-1"},
            items=[neg_item],
            is_retains={2: True},
            raw_data={},
        )
        self.assertFalse(HostStatusFilter().filter(neg_record))
        self.assertTrue(neg_record.is_retains[2])

        cloud_cond = load_condition_instance(
            [[{"field": "bk_target_cloud_id", "method": "eq", "value": [str(LEGACY_UNASSIGNED_CLOUD_ID)]}]]
        )
        self.assertTrue(cloud_cond.is_match({"bk_target_cloud_id": "-1"}))

        # GSE 基础事件: 跨业务重名未分配 IP 拒绝串绑，仅在有唯一 agent_id 时精确归属
        gse_ambig = GseCustomStrEventRecord(
            {"_cloudid_": LEGACY_UNASSIGNED_CLOUD_ID, "_bizid_": 0, "_server_": "127.0.0.1"}, {}
        )
        self.assertEqual(gse_ambig.full(), [])

    @mock.patch(
        "alarm_backends.core.storage.redis_cluster.get_node_by_strategy_id",
        return_value=SimpleNamespace(id=1, cache_type="RedisCache", host="localhost", port=6379, password=None),
    )
    def test_nodata_transition_window_ambiguity_ping_filter_and_content_link(self, _router):
        upgraded_host = _make_host(921, ip="127.0.0.1,127.0.0.3", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        dup_a = _make_host(922, ip="127.0.0.2", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        dup_b = _make_host(923, ip="127.0.0.2", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        item_cfg = {
            "id": 1,
            "name": "item1",
            "target": [
                [
                    {
                        "field": "bk_target_ip",
                        "method": "eq",
                        "value": [
                            {"bk_target_ip": "127.0.0.3", "bk_target_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID},
                            {"bk_target_ip": "127.0.0.2", "bk_target_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID},
                        ],
                    }
                ]
            ],
            "no_data_config": {
                "is_enabled": True,
                "continuous": 5,
                "agg_dimension": ["bk_target_ip", "bk_target_cloud_id", "device_name"],
            },
            "query_configs": [],
            "algorithms": [],
        }
        strategy_stub = SimpleNamespace(id=1, bk_biz_id=2, scenario="os", config={"detects": []})
        item_obj = Item(item_cfg, strategy_stub)
        item_obj.query_configs = [{"agg_interval": 60}]
        item_obj.origin_agg_condition_obj = None
        kv_map = HostManager.to_kv([upgraded_host, dup_a, dup_b], contains_host_id_key=True)
        with mock.patch.object(HostManager, "refresh_by_biz", return_value=kv_map):
            scenario = HostScenario(item_obj)
            with mock.patch.dict(item_cfg["target"][0][0]["value"][0], bk_host_id=999):
                self.assertEqual(scenario.get_target_instances(), [])
            instances = scenario.get_target_instances()
            # 多 IP 主机保持策略原始单 IP 127.0.0.3，同业务歧义主机 127.0.0.2 被过滤
            self.assertEqual(instances, [{"bk_target_ip": "127.0.0.3", "bk_target_cloud_id": "-1"}])

            hist_old = {
                "bk_target_ip": "127.0.0.3",
                "bk_target_cloud_id": "90000001",
                "device_name": "/dev/vda1",
                NO_DATA_TAG_DIMENSION: True,
            }
            hist_new = {
                "bk_target_ip": "127.0.0.3",
                "bk_target_cloud_id": "-1",
                "device_name": "/dev/vda1",
                NO_DATA_TAG_DIMENSION: True,
            }
            with mock.patch.object(HostScenario, "get_history_dimensions", return_value=[hist_old, hist_new]):
                target_dms_list, missing_dms = scenario.get_target_instances_dimensions()
            # 历史双份维度收敛为唯一新目标维度，避免重复告警
            self.assertEqual(target_dms_list, [hist_new])
            self.assertEqual(missing_dms, [])

            # 过渡期采集侧仍上报 90000001 时，真实执行 _update_dimensions_checkpoint 必须写入正常值而非 ANOMALY
            legacy_point = SimpleNamespace(
                dimensions={
                    "bk_target_ip": "127.0.0.3",
                    "bk_target_cloud_id": "90000001",
                    "device_name": "/dev/vda1",
                },
                timestamp=1700000000,
            )
            with mock.patch.object(HostScenario, "get_history_dimensions", return_value=[hist_old]), mock.patch.object(
                item_obj, "recover"
            ) as mocked_recover:
                anomalies = item_obj.check([legacy_point], 1700000060)
            self.assertEqual(anomalies, [])
            self.assertGreaterEqual(mocked_recover.call_count, 2)
            new_md5 = count_md5(hist_new)
            chk_res = CheckResult(
                strategy_id=1, item_id=1, dimensions_md5=new_md5, level=item_obj.no_data_level, service_type="nodata"
            )
            zrange_vals = cache_key.CHECK_RESULT_CACHE_KEY.client.zrangebyscore(
                chk_res.check_result_cache_key, 1700000060, 1700000060
            )
            decoded_vals = [v.decode("utf-8") if isinstance(v, bytes) else str(v) for v in zrange_vals]
            self.assertTrue(len(decoded_vals) == 1 and ANOMALY_LABEL not in decoded_vals[0], decoded_vals)

        pa_host = _make_host(931, ip="127.0.0.1", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=2)
        agent_other_biz = _make_host(932, ip="127.0.0.2", bk_cloud_id=UNASSIGNED_CLOUD_ID, bk_biz_id=3)
        with mock.patch.object(HostManager, "get_global_unique", side_effect=[pa_host, agent_other_biz]):
            rec = SimpleNamespace(raw_data={"_server_": "127.0.0.1", "_host_": "127.0.0.2", "_cloudid_": -1})
            self.assertTrue(PingFilter().filter(rec))

        for cloud_val in (-1, LEGACY_UNASSIGNED_CLOUD_ID):
            alert = SimpleNamespace(
                severity=1,
                strategy_id=1,
                is_Variables=False,
                agg_dimensions=[],
                event=SimpleNamespace(bk_cloud_id=cloud_val, bk_host_id=951),
                target_dimensions=[{"key": "bk_target_ip", "value": "127.0.0.1", "display_value": "127.0.0.1"}],
            )
            parent = SimpleNamespace(alerts=[alert], business=SimpleNamespace(bk_biz_id=2))
            ctx = DefaultContent(parent)
            with mock.patch("alarm_backends.core.context.content.settings.BK_MONITOR_HOST", "https://example.invalid"):
                target_str = ctx.target_markdown
            expected_b64 = base64.b64encode(b"#/performance/detail/951").decode("utf8")
            self.assertIn(expected_b64, target_str)

    def test_ping_server_stops_stale_unassigned_subscriptions_per_row_and_skips_unassigned_areas(self):
        stale_row = SimpleNamespace(
            subscription_id=3001,
            bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID,
            config={"status": "RUNNING"},
            save=mock.MagicMock(),
        )
        empty_host_row = SimpleNamespace(
            subscription_id=0,
            bk_cloud_id=UNASSIGNED_CLOUD_ID,
            config={},
            save=mock.MagicMock(),
        )
        stopped_row = SimpleNamespace(
            subscription_id=3002,
            bk_cloud_id=UNASSIGNED_CLOUD_ID,
            config={"status": "STOP"},
            save=mock.MagicMock(),
        )

        mocked_switch = mock.MagicMock()
        mocked_run = mock.MagicMock()
        fake_ping_api = SimpleNamespace(
            node_man=SimpleNamespace(switch_subscription=mocked_switch, run_subscription=mocked_run),
            cmdb=SimpleNamespace(
                search_cloud_area=lambda: [
                    {"bk_cloud_id": UNASSIGNED_CLOUD_ID},
                    {"bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID},
                    {"bk_cloud_id": 2},
                ]
            ),
        )
        with override_settings(ENABLE_PING_ALARM=False), mock.patch.object(
            PingServerSubscriptionConfig.objects, "filter", return_value=[stale_row, empty_host_row, stopped_row]
        ), mock.patch("metadata.task.ping_server.api", fake_ping_api), mock.patch.object(
            PingServerSubscriptionConfig, "create_subscription"
        ) as mocked_create_sub:
            refresh_ping_conf("bkmonitorproxy")

        mocked_switch.assert_called_once()
        mocked_run.assert_called_once()
        self.assertEqual(stale_row.config["status"], "STOP")
        stale_row.save.assert_called_once_with(update_fields=["config"])
        self.assertEqual(empty_host_row.config["status"], "STOP")
        empty_host_row.save.assert_called_once_with(update_fields=["config"])
        stopped_row.save.assert_not_called()
        self.assertEqual([c[0][0] for c in mocked_create_sub.call_args_list], [2])

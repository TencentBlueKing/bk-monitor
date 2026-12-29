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
import json
import time
from types import SimpleNamespace
from unittest import TestCase, mock

from django.test import override_settings

from alarm_backends.constants import NO_DATA_TAG_DIMENSION
from alarm_backends.core.alert.adapter import MonitorEventAdapter
from alarm_backends.core.cache import key as cache_key
from alarm_backends.core.cache.cmdb.base import RefreshByBizMixin, mem_cache
from alarm_backends.core.cache.cmdb.host import HostManager
from alarm_backends.core.cache.strategy import TargetShieldProcessor
from alarm_backends.core.context.content import DefaultContent
from alarm_backends.core.control.item import Item
from alarm_backends.core.detect_result import ANOMALY_LABEL, CheckResult
from alarm_backends.service.access.data.filters import HostStatusFilter, RangeFilter
from alarm_backends.service.access.data.fullers import TopoNodeFuller
from alarm_backends.service.access.data.processor import AccessRealTimeDataProcess
from alarm_backends.service.access.event.processor import BaseAccessEventProcess
from alarm_backends.service.access.event.records import AgentEvent
from alarm_backends.service.access.event.records.custom_event import (
    GseCustomStrEventRecord,
)
from alarm_backends.service.access.event.records.ping import PingFilter
from alarm_backends.service.alert.enricher.cmdb import CMDBEnricher
from alarm_backends.service.alert.manager.checker.close import CloseStatusChecker
from alarm_backends.service.converge.shield.shielder.saas_config import HostShielder
from alarm_backends.service.nodata.scenarios.base import HostScenario
from alarm_backends.service.trigger.checker import AnomalyChecker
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

    def test_agent_identity_survives_filters_and_same_ip_host_changes(self):
        host_a = _make_host(11, bk_cloud_id=-1)
        host_b = _make_host(12, bk_cloud_id=-1)
        strategies = {}
        for host in [host_a, host_b]:
            target = {
                "bk_target_ip": "127.0.0.1",
                "bk_target_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID,
                "bk_host_id": host.bk_host_id,
            }
            condition = TargetCondition([[{"field": "bk_target_ip", "method": "eq", "value": [target]}]])
            strategy = SimpleNamespace(id=host.bk_host_id, bk_biz_id=2)
            strategy.items = [
                SimpleNamespace(
                    id=1,
                    strategy=strategy,
                    metric_ids=[GseCustomStrEventRecord.METRIC_ID],
                    is_range_match=condition.is_match,
                )
            ]
            strategies[strategy.id] = strategy

        for hosts in ([host_b], [host_a, host_b], [host_b]):
            HostManager.clear()
            HostManager.cache_by_biz(2, HostManager.to_kv(hosts, True), force=True)
            raw = {
                "_utctime_": 1700000000,
                "_value_": ["event"],
                "_bizid_": 0,
                "_server_": "127.0.0.1",
                "_agent_id_": "agent-b",
                "_cloudid_": -1,
            }
            with mock.patch.object(HostManager, "get_by_agent_id", return_value=host_b):
                events = GseCustomStrEventRecord(raw, {2: strategies}).flat()[0].full()
            self.assertEqual(len(events), 2)
            for event in events:
                expected_hash = count_md5(
                    dict(
                        bk_target_ip="127.0.0.1",
                        bk_target_cloud_id=-1,
                        bk_host_id=12,
                        bk_topo_node=["module|10", "set|20"],
                    )
                )
                self.assertFalse(HostStatusFilter().filter(event))
                RangeFilter().filter(event)
                self.assertEqual(event.is_retains[1], event.raw_data["strategy"].id == 12)
                self.assertEqual(event.md5_dimension, expected_hash)
                self.assertEqual(event.clean_dimensions()["bk_host_id"], 12)
                kind, target_id, _ = MonitorEventAdapter.extract_target(
                    {"items": [{}]}, event.clean_dimensions(), event.clean_dimension_fields()
                )
                self.assertEqual((kind, target_id), (EventTargetType.HOST, "12"))

    def test_biz_index_rejects_changed_address_and_cloud_during_refresh(self):
        old = _make_host(11, bk_cloud_id=-1)
        replacement = _make_host(12, bk_cloud_id=-1)
        sync = HostManager._sync_biz_ip_cache

        def during(*args):
            for cloud in [-1, LEGACY_UNASSIGNED_CLOUD_ID]:
                self.assertIsNone(HostManager.get("127.0.0.1", cloud, bk_biz_id=2))
                event = SimpleNamespace(
                    target=f"127.0.0.1|{cloud}",
                    target_type=EventTargetType.HOST,
                    bk_biz_id=2,
                    data={},
                    is_dropped=lambda: False,
                    drop=mock.Mock(),
                )
                event.set = event.data.__setitem__
                CMDBEnricher([event]).enrich_event(event)
                self.assertFalse(event.data.get("bk_host_id"))
            return sync(*args)

        for moved in [_make_host(11, ip="127.0.0.2", bk_cloud_id=-1), _make_host(11, bk_cloud_id=0)]:
            HostManager.clear()
            HostManager.cache_by_biz(2, HostManager.to_kv([old], True), force=True)
            with mock.patch.object(HostManager, "_sync_biz_ip_cache", side_effect=during):
                HostManager.cache_by_biz(2, HostManager.to_kv([moved, replacement], True), force=True)
            self.assertEqual(HostManager.get("127.0.0.1", -1, bk_biz_id=2).bk_host_id, 12)

    def test_refresh_never_exposes_incomplete_fallback_candidates(self):
        old = _make_host(11, bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID)
        current = _make_host(12, bk_cloud_id=-1)
        HostManager.cache_by_biz(2, HostManager.to_kv([old, current], True), force=True)
        moved = HostManager.to_kv([_make_host(11, bk_cloud_id=-1), current], True)
        write = HostManager.cache.hmset

        def fail(key, *args, **kwargs):
            if key == HostManager.BIZ_IP_CACHE_KEY:
                raise RuntimeError("write failed")
            return write(key, *args, **kwargs)

        with mock.patch.object(HostManager.cache, "hmset", side_effect=fail), self.assertRaises(RuntimeError):
            HostManager.cache_by_biz(2, moved, force=True)
        self.assertIsNone(HostManager.get("127.0.0.1", LEGACY_UNASSIGNED_CLOUD_ID, bk_biz_id=2))
        HostManager.cache_by_biz(2, moved, force=True)
        self.assertIsNone(HostManager.get("127.0.0.1", LEGACY_UNASSIGNED_CLOUD_ID, bk_biz_id=2))

    def test_enrich_unscoped_snapshot_and_bare_ip_conflict(self):
        def enrich(target, biz=None):
            event = SimpleNamespace(
                target=target,
                target_type=EventTargetType.HOST,
                bk_biz_id=biz,
                data={},
                is_dropped=lambda: False,
                drop=mock.Mock(),
            )
            event.set = event.data.__setitem__
            CMDBEnricher([event]).enrich_event(event)
            return event

        snapshot = {}
        host = _make_host(11, bk_cloud_id=-1)
        secondary = _make_host(12, ip="127.0.0.2", bk_cloud_id=5)
        secondary.inner_addresses = ["127.0.0.2", "127.0.0.1"]
        HostManager.cache_by_biz(2, HostManager.to_kv([host, secondary], True), force=True, snapshot=snapshot)
        HostManager._publish_global_snapshot(snapshot)
        self.assertEqual(enrich("127.0.0.1|90000001").data["bk_host_id"], 11)
        enrich("127.0.0.1", 2).drop.assert_called_once()
        other = _make_host(13, bk_biz_id=3, bk_cloud_id=-1)
        HostManager.cache_by_biz(3, HostManager.to_kv([other], True), force=True, snapshot=snapshot)
        HostManager._publish_global_snapshot(snapshot)
        enrich("127.0.0.1|-1").drop.assert_called_once()

    def test_snapshot_excludes_ordinary_clouds(self):
        hosts = [_make_host(11, bk_cloud_id=0), _make_host(12, bk_cloud_id=5)]
        with mock.patch(
            "alarm_backends.core.cache.cmdb.base.api.cmdb.get_business", return_value=[Business(bk_biz_id=2)]
        ), mock.patch.object(HostManager, "refresh_by_biz", return_value=HostManager.to_kv(hosts, True)):
            HostManager.refresh()
        self.assertEqual(HostManager.cache.hlen(HostManager.GLOBAL_IP_KEY), 1)
        for host in hosts:
            self.assertEqual(HostManager.get_global_unique("127.0.0.1", host.bk_cloud_id).bk_host_id, host.bk_host_id)

    @mock.patch(
        "alarm_backends.core.storage.redis_cluster.get_node_by_strategy_id",
        return_value=SimpleNamespace(id=1, cache_type="RedisCache", host="localhost", port=6379, password=None),
    )
    def test_nodata_does_not_recover_other_host_at_same_address(self, _router):
        hosts = [_make_host(11, bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID), _make_host(12, bk_cloud_id=-1)]
        targets = [
            dict(bk_target_ip=h.bk_host_innerip, bk_target_cloud_id=h.bk_cloud_id, bk_host_id=h.bk_host_id)
            for h in hosts
        ]
        cfg = dict(
            id=1,
            name="test",
            target=[[dict(field="bk_target_ip", method="eq", value=targets)]],
            no_data_config=dict(is_enabled=True, continuous=5, agg_dimension=["bk_target_ip", "bk_target_cloud_id"]),
            query_configs=[],
            algorithms=[],
        )
        strategy = SimpleNamespace(
            id=1, bk_biz_id=2, scenario="os", config={"detects": []}, gen_strategy_snapshot=lambda: "snapshot"
        )
        item = Item(cfg, strategy)
        item.query_configs = [{"agg_interval": 60}]
        item.origin_agg_condition_obj = None
        point = SimpleNamespace(
            dimensions=dict(bk_target_ip="127.0.0.1", bk_target_cloud_id="-1"), timestamp=1700000000
        )
        old = {"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": "90000001", NO_DATA_TAG_DIMENSION: True}
        with mock.patch.object(
            HostManager, "refresh_by_biz", return_value=HostManager.to_kv(hosts, True)
        ), mock.patch.object(HostScenario, "get_history_dimensions", return_value=[]) as history, mock.patch.object(
            item, "recover"
        ) as recover:
            anomalies = item.check([point], 1700000060)
            self.assertEqual(len(anomalies), 1)
            self.assertNotIn(mock.call(count_md5(old)), recover.call_args_list)
            item.no_data_config["agg_dimension"].append("device_name")
            history.return_value = [
                dict(old, device_name="disk"),
                dict(old, bk_target_cloud_id="-1", device_name="disk"),
            ]
            dims, missing = HostScenario(item).get_target_instances_dimensions()
            self.assertCountEqual(dims, history.return_value)
            self.assertEqual(missing, [])

        # 同管控区、同地址，但静态策略只绑定 11。12 的数据不能让 11 恢复。
        cfg["target"][0][0]["value"] = [targets[0]]
        cfg["no_data_config"]["agg_dimension"] = ["bk_target_ip", "bk_target_cloud_id"]
        item = Item(cfg, strategy)
        item.query_configs = [{"agg_interval": 60}]
        item.origin_agg_condition_obj = None
        current = dict(old, bk_target_cloud_id="-1")
        with mock.patch.object(
            HostManager, "refresh_by_biz", return_value=HostManager.to_kv([_make_host(11, bk_cloud_id=-1)], True)
        ), mock.patch.object(HostScenario, "get_history_dimensions", return_value=[]), mock.patch.object(
            item, "recover"
        ) as recover:
            point = SimpleNamespace(dimensions=dict(current, bk_host_id=12), timestamp=1700000060)
            self.assertTrue(item.check([point], 1700000120))
            self.assertNotIn(mock.call(count_md5(current)), recover.call_args_list)
            from alarm_backends.core.detect_result import CheckResult

            CheckResult.update_last_checkpoint_by_d_md5(
                strategy.id, item.id, count_md5(old), 1700000180, item.no_data_level
            )
            delayed = SimpleNamespace(dimensions=dict(current, bk_host_id=11), timestamp=1700000120)
            self.assertTrue(item.check([delayed], 1700000240))
            self.assertNotIn(mock.call(count_md5(current)), recover.call_args_list)
            self.assertNotIn(mock.call(count_md5(old)), recover.call_args_list)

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
            self.assertEqual(lookup("127.0.0.3").bk_host_id, 801)

    @staticmethod
    def _custom_events(agent_id=None, values=("one",)):
        raw = {
            "_utctime_": 1600000000,
            "_value_": list(values),
            "_bizid_": 0,
            "_cloudid_": LEGACY_UNASSIGNED_CLOUD_ID,
            "_server_": "127.0.0.1",
        }
        if agent_id is not None:
            raw["_agent_id_"] = agent_id
        strategy = SimpleNamespace(items=[SimpleNamespace(metric_ids=[GseCustomStrEventRecord.METRIC_ID])])
        record = GseCustomStrEventRecord(raw, {2: {1: strategy}, 3: {2: strategy}})
        return [event.raw_data for part in record.flat() for event in part.full()]

    def test_global_events_use_last_complete_snapshot_during_refresh_and_after_failure(self):
        first = _make_host(801, bk_cloud_id=-1)
        moved = _make_host(801, bk_biz_id=3, bk_cloud_id=-1)
        other = _make_host(802, bk_biz_id=2, bk_cloud_id=-1)
        during_refresh = []

        def event_businesses():
            return [event["_biz_id_"] for event in self._custom_events()]

        def fetch(bk_biz_id):
            if bk_biz_id == 3:
                during_refresh.append(event_businesses())
            return [first] if bk_biz_id == 2 else []

        with mock.patch(
            "alarm_backends.core.cache.cmdb.base.api.cmdb.get_business",
            return_value=[Business(bk_biz_id=2), Business(bk_biz_id=3)],
        ), mock.patch(
            "alarm_backends.core.cache.cmdb.host.api.cmdb.get_host_by_topo_node", side_effect=fetch
        ) as hosts, mock.patch.object(
            HostManager, "fill_attr_to_hosts"
        ):
            HostManager.refresh()
            self.assertEqual(event_businesses(), [2])
            HostManager.refresh()
            self.assertEqual(during_refresh, [[], [2]])
            self.assertEqual(event_businesses(), [2])

            hosts.side_effect = [[other], RuntimeError("CMDB unavailable")]
            HostManager.refresh()
            local.host_cache = {}
            self.assertEqual(event_businesses(), [2])
            self.assertEqual(HostManager.get_global_unique("127.0.0.1", -1).bk_host_id, 801)

            hosts.side_effect = [[], [moved]]
            HostManager.refresh()
            self.assertEqual(event_businesses(), [3])
            hosts.side_effect = [[other], [moved]]
            HostManager.refresh()
            self.assertEqual(event_businesses(), [])
            with mock.patch.object(HostManager, "get_by_agent_id", return_value=moved) as by_agent:
                events = self._custom_events("agent-801", ("one", "two"))
                self.assertEqual(by_agent.call_args_list, [mock.call("agent-801")] * 2)
                self.assertEqual([e["_title_"] for e in events], ["one", "two"])
                self.assertEqual([e["_biz_id_"] for e in events], [3, 3])
                self.assertTrue(all("agent_version" not in e["dimensions"] for e in events))
            hosts.side_effect = [[], []]
            HostManager.refresh()
            self.assertIsNone(HostManager.get_global_unique("127.0.0.1", -1))

    def test_global_snapshot_preserves_exact_ambiguity_and_survives_failed_switch(self):
        legacy = [_make_host(hid, bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID) for hid in [801, 802]]
        current = _make_host(803, bk_cloud_id=-1)
        with mock.patch(
            "alarm_backends.core.cache.cmdb.base.api.cmdb.get_business", return_value=[Business(bk_biz_id=2)]
        ), mock.patch(
            "alarm_backends.core.cache.cmdb.host.api.cmdb.get_host_by_topo_node",
            side_effect=[legacy + [current], [current], [current], []],
        ), mock.patch.object(
            HostManager, "fill_attr_to_hosts"
        ):
            HostManager.refresh()
            self.assertIsNone(HostManager.get_global_unique("127.0.0.1", LEGACY_UNASSIGNED_CLOUD_ID))
            self.assertEqual(HostManager.get_global_unique("127.0.0.1", -1).bk_host_id, 803)
            with mock.patch.object(HostManager.cache, "rename", side_effect=RuntimeError("switch failed")):
                with self.assertRaises(RuntimeError):
                    HostManager.refresh()
            self.assertIsNone(HostManager.get_global_unique("127.0.0.1", LEGACY_UNASSIGNED_CLOUD_ID))
            self.assertEqual(HostManager.get_global_unique("127.0.0.1", -1).bk_host_id, 803)
            HostManager.refresh()
            self.assertEqual(HostManager.get_global_unique("127.0.0.1", LEGACY_UNASSIGNED_CLOUD_ID).bk_host_id, 803)
            HostManager.refresh()
            self.assertIsNone(HostManager.get_global_unique("127.0.0.1", -1))

    def test_unbound_static_and_dynamic_targets_resolve_same_biz_candidates(self):
        old = LEGACY_UNASSIGNED_CLOUD_ID
        ip = "127.0.0.1"
        strategy = SimpleNamespace(bk_biz_id=2, config={})
        for configured, candidates, expected in (
            (old, [(11, old), (12, -1)], {11}),
            (old, [(12, -1)], {12}),
            (old, [(12, -1), (13, -1)], set()),
            (old, [(11, old), (12, old), (13, -1)], set()),
            (-1, [(11, old)], set()),
            (-1, [(11, old), (12, -1)], {12}),
        ):
            with self.subTest(configured=configured, candidates=candidates):
                HostManager.clear()
                hosts = [_make_host(hid, bk_cloud_id=cloud) for hid, cloud in candidates]
                HostManager.cache_by_biz(2, HostManager.to_kv(hosts, True), force=True)
                HostManager.cache_by_biz(
                    3, HostManager.to_kv([_make_host(14, bk_cloud_id=old, bk_biz_id=3)], True), force=True
                )
                addr = dict(bk_target_ip=ip, bk_target_cloud_id=str(configured))
                node = dict(bk_obj_id="set", bk_inst_id=20)
                static_target = [[dict(field="bk_target_ip", method="eq", value=[addr])]]
                topo = [[dict(field="host_topo_node", method="eq", value=[node])]]
                static, dynamic = [{"items": [{"target": target}]} for target in (static_target, topo)]
                TargetShieldProcessor([static, dynamic], ["biz", "set", "module"]).insert_target(dynamic)
                with HostManager.target_resolution_batch(), mock.patch.object(
                    HostManager.cache, "hmget", wraps=HostManager.cache.hmget
                ) as reads:
                    static_cond, dynamic_cond = [
                        Item(s["items"][0], strategy).target_condition_obj for s in [static, dynamic]
                    ]
                    self.assertEqual(
                        sum(call[0][0] == HostManager.BIZ_IP_CACHE_KEY for call in reads.call_args_list), 1
                    )
                for with_id in [True, False]:
                    static_hits, dynamic_hits = set(), set()
                    for hid, cloud in candidates:
                        data = dict(bk_target_ip=ip, bk_target_cloud_id=cloud, bk_topo_node=["set|20"])
                        if with_id:
                            data["bk_host_id"] = str(hid)
                        if static_cond.is_match(data):
                            static_hits.add(hid)
                        if dynamic_cond.is_match(data):
                            dynamic_hits.add(hid)
                    self.assertEqual(static_hits, expected)
                    self.assertEqual(dynamic_hits, {hid for hid, _ in candidates} - expected)

    def test_target_resolution_expires_after_batch_and_rejects_stale_exact(self):
        ip, legacy = "127.0.0.1", LEGACY_UNASSIGNED_CLOUD_ID
        address = (ip, str(legacy))
        old, current = _make_host(11, bk_cloud_id=legacy), _make_host(12, bk_cloud_id=-1)
        HostManager.cache_by_biz(2, HostManager.to_kv([old, current], True), force=True)
        with HostManager.target_resolution_batch():
            self.assertEqual(HostManager.resolve_unassigned_targets(2, {address})[address].bk_host_id, 11)
            HostManager.cache.hset(HostManager.CACHE_KEY, "11", HostManager.serialize(_make_host(11, bk_cloud_id=0)))
            self.assertEqual(HostManager.resolve_unassigned_targets(2, {address})[address].bk_host_id, 11)
        self.assertEqual(HostManager.resolve_unassigned_targets(2, {address}), {address: None})
        HostManager.cache_by_biz(2, HostManager.to_kv([current], True), force=True)
        self.assertEqual(HostManager.resolve_unassigned_targets(2, {address})[address].bk_host_id, 12)

        HostManager.cache.hdel(HostManager.BIZ_IP_INDEX_KEY, "2")
        self.assertEqual(HostManager.resolve_unassigned_targets(2, {address}), {address: None})

    def test_close_waits_for_address_index_but_still_checks_bound_identity(self):
        old = LEGACY_UNASSIGNED_CLOUD_ID
        host = _make_host(11, bk_cloud_id=-1)
        address = dict(bk_target_ip=host.bk_host_innerip, bk_target_cloud_id=old)
        alert = SimpleNamespace(
            id="cold",
            strategy_id=7,
            bk_biz_id=2,
            top_event=dict(target_type=EventTargetType.HOST, ip=host.bk_host_innerip, bk_cloud_id=old, bk_host_id=11),
        )
        checker = CloseStatusChecker([alert])
        strategy = SimpleNamespace(bk_biz_id=2, config={})

        def check(values, closed):
            item = Item(dict(target=[[dict(field="bk_target_ip", method="eq", value=values)]]), strategy)
            with mock.patch.object(checker, "close") as close:
                self.assertEqual(checker.check_target_not_included(alert, [item]), closed)
                self.assertEqual(close.call_count, int(closed))

        HostManager.cache_by_biz(2, HostManager.to_kv([host], True), force=True)
        HostManager.cache.hdel(HostManager.BIZ_IP_INDEX_KEY, "2")
        check([address], False)
        check([dict(address, bk_host_id=12)], True)
        check([dict(address, bk_host_id=12), dict(address, bk_target_ip="127.0.0.2")], True)
        check([dict(address, bk_host_id=11)], False)
        alert.top_event.pop("bk_host_id")
        check([address], False)
        alert.top_event["bk_host_id"] = 11
        HostManager.cache_by_biz(2, HostManager.to_kv([host], True), force=True)
        check([address], False)
        HostManager.cache.delete(HostManager.BIZ_IP_CACHE_KEY)
        check([address], False)
        # 共享地址表被逐业务恢复时，其他业务完成并不代表本业务可用。
        HostManager.cache_by_biz(3, HostManager.to_kv([_make_host(13, bk_biz_id=3)], True), force=True)
        check([address], False)
        alert.top_event.pop("bk_host_id")
        check([address], False)
        alert.top_event["bk_host_id"] = 11
        # 索引已就绪但同址有歧义，不能延用冷启动的暂缓逻辑。
        other = _make_host(12, bk_cloud_id=-1)
        HostManager.cache_by_biz(2, HostManager.to_kv([host, other], True), force=True)
        check([address], True)
        moved = _make_host(11, ip="127.0.0.2", bk_cloud_id=-1)
        HostManager.cache_by_biz(2, HostManager.to_kv([moved], True), force=True)
        check([address], True)

    def _read_legacy_address(self, ip, biz_id=2):
        old = LEGACY_UNASSIGNED_CLOUD_ID
        local.host_cache = {}
        event = SimpleNamespace(
            target=f"{ip}|{old}",
            target_type=EventTargetType.HOST,
            bk_biz_id=biz_id,
            data={},
            is_dropped=lambda: False,
            drop=mock.Mock(),
        )
        event.set = event.data.__setitem__
        CMDBEnricher([event]).enrich_event(event)
        address = dict(bk_target_ip=ip, bk_target_cloud_id=old)
        target = [[dict(field="bk_target_ip", method="eq", value=[address])]]
        item = Item(dict(id=1, target=target), SimpleNamespace(id=7, bk_biz_id=biz_id, config={}))
        item.data_source_types = set()
        item.query_configs = [{}]
        record = SimpleNamespace(dimensions=address.copy(), items=[item], is_retains={1: True}, raw_data={})
        TopoNodeFuller().full(record)
        RangeFilter().filter(record)
        return event.data.get("bk_host_id") or None, record.dimensions.get("bk_host_id"), record.is_retains[1]

    def test_legacy_writer_allows_exact_matches_only(self):
        ip = "127.0.0.1"
        old = _make_host(11, ip=ip, bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID)
        current = _make_host(12, ip=ip, bk_cloud_id=-1)
        # 旧版本只写原始地址和主机 ID，没有二级索引。
        objects = HostManager.to_kv([old, current], True)
        RefreshByBizMixin.cache_by_biz.__func__(HostManager, 2, objects, force=True)
        self.assertEqual(self._read_legacy_address(ip), (11, 11, True))
        self.assertEqual(self._read_legacy_address(ip, biz_id=3), (None, None, False))
        HostManager.cache.hdel(HostManager.CACHE_KEY, "11")
        self.assertEqual(self._read_legacy_address(ip), (None, None, False))
        HostManager.cache.hdel(HostManager.CACHE_KEY, HostManager.key_to_internal_value(ip, old.bk_cloud_id))
        self.assertEqual(self._read_legacy_address(ip), (None, None, False))
        HostManager.cache_by_biz(2, objects, force=True)
        self.assertEqual(self._read_legacy_address(ip), (11, 11, True))
        self.assertEqual(HostManager.get(ip, old.bk_cloud_id).bk_host_id, 11)

    def test_legacy_writer_never_selects_the_last_same_address_host(self):
        for ids in ((11, 12), (12, 11)):
            hosts = [_make_host(i, bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID) for i in ids]
            RefreshByBizMixin.cache_by_biz.__func__(HostManager, 2, HostManager.to_kv(hosts, True), force=True)
            self.assertEqual(self._read_legacy_address("127.0.0.1"), (None, None, False))

    def test_rollback_preserves_exact_addresses_added_by_legacy_writer(self):
        for cloud in (0, 5, -1, LEGACY_UNASSIGNED_CLOUD_ID):
            first = _make_host(11, ip="127.0.0.2", bk_cloud_id=cloud)
            second = _make_host(12, bk_cloud_id=cloud)
            HostManager.cache_by_biz(2, HostManager.to_kv([first], True), force=True)
            RefreshByBizMixin.cache_by_biz.__func__(
                HostManager, 2, HostManager.to_kv([first, second], True), force=True
            )
            self.assertEqual(HostManager.get(second.bk_host_innerip, cloud, bk_biz_id=2).bk_host_id, 12)
            self.assertIsNone(HostManager.get(second.bk_host_innerip, cloud, bk_biz_id=3))

    def test_legacy_writer_replaces_or_duplicates_an_indexed_address(self):
        old = LEGACY_UNASSIGNED_CLOUD_ID
        ip = "127.0.0.1"
        for cloud in (old, -1):
            a, b = (_make_host(hid, bk_cloud_id=cloud) for hid in (11, 12))
            other = _make_host(13, ip="127.0.0.2", bk_cloud_id=cloud)
            HostManager.clear()
            HostManager.cache_by_biz(2, HostManager.to_kv([a], True), force=True)
            for hosts in ([a, other, b], [b, other, a]):
                RefreshByBizMixin.cache_by_biz.__func__(HostManager, 2, HostManager.to_kv(hosts, True), force=True)
                self.assertIsNone(HostManager.get(ip, cloud, bk_biz_id=2))
                self.assertEqual(HostManager.get(other.bk_host_innerip, cloud, bk_biz_id=2).bk_host_id, 13)
                foreign = _make_host(14, bk_cloud_id=cloud, bk_biz_id=3)
                RefreshByBizMixin.cache_by_biz.__func__(HostManager, 3, HostManager.to_kv([foreign], True), force=True)
                self.assertIsNone(HostManager.get(ip, cloud, bk_biz_id=2))
                self.assertEqual(HostManager.get(ip, cloud, bk_biz_id=3).bk_host_id, 14)
            RefreshByBizMixin.cache_by_biz.__func__(HostManager, 2, HostManager.to_kv([b], True), force=True)
            self.assertEqual(HostManager.get(ip, cloud, bk_biz_id=2).bk_host_id, 12)

    def test_current_first_preserves_both_clouds_through_refresh_in_one_batch(self):
        address = ("127.0.0.1", "-1")
        old = (address[0], str(LEGACY_UNASSIGNED_CLOUD_ID))
        with HostManager.target_resolution_batch():
            HostManager.cache_by_biz(2, HostManager.to_kv([_make_host(11, bk_cloud_id=-1)], True), force=True)
            self.assertEqual(HostManager.resolve_unassigned_targets(2, {address})[address].bk_host_id, 11)
            HostManager.cache_by_biz(2, HostManager.to_kv([_make_host(12, bk_cloud_id=-1)], True), force=True)
            hosts = HostManager.resolve_unassigned_targets(2, {old, address})
            self.assertEqual([hosts[key].bk_host_id for key in (old, address)], [11, 11])

    @override_settings(ENVIRONMENT="development")
    def test_legacy_gse_requires_unique_exact_host_until_snapshot_published(self):
        from api.cmdb.default import GetHostWithoutBizV2

        def events(host):
            raw = dict(
                _utctime_=1600000000,
                _value_=["a"],
                _bizid_=0,
                _cloudid_=host.bk_cloud_id,
                _server_=host.bk_host_innerip,
            )
            strategy = SimpleNamespace(items=[SimpleNamespace(metric_ids=[GseCustomStrEventRecord.METRIC_ID])])
            record = GseCustomStrEventRecord(raw, {2: {1: strategy}})
            return [event for part in record.flat() for event in part.full()]

        for cloud in (LEGACY_UNASSIGNED_CLOUD_ID, -1):
            HostManager.clear()
            host = _make_host(11, bk_cloud_id=cloud)
            RefreshByBizMixin.cache_by_biz.__func__(HostManager, 2, HostManager.to_kv([host], True), force=True)
            with mock.patch.object(GetHostWithoutBizV2, "perform_request") as query:
                query.return_value = {"count": 1, "hosts": [dict(bk_host_id=11, bk_biz_id=2, bk_cloud_id=cloud)]}
                self.assertEqual(len(events(host)), 1)
                self.assertEqual(query.call_args[0][0]["bk_cloud_ids"], [cloud])
                query.return_value = {"count": 2, "hosts": [dict(bk_host_id=11, bk_biz_id=2, bk_cloud_id=cloud)]}
                self.assertFalse(events(host))
                query.return_value = {"count": 1, "hosts": [dict(bk_host_id=12, bk_biz_id=2, bk_cloud_id=cloud)]}
                self.assertFalse(events(host))
                HostManager._publish_global_snapshot({})
                query.reset_mock()
                self.assertFalse(events(host))
                query.assert_not_called()

                # 旧版接管已发布过全局快照的业务后，新增原区地址仍可按 CMDB 唯一身份处理。
                HostManager.cache_by_biz(2, {}, force=True)
                RefreshByBizMixin.cache_by_biz.__func__(HostManager, 2, HostManager.to_kv([host], True), force=True)
                query.return_value = {"count": 1, "hosts": [dict(bk_host_id=11, bk_biz_id=2, bk_cloud_id=cloud)]}
                self.assertEqual(len(events(host)), 1)
                HostManager._publish_global_snapshot(
                    {HostManager.key_to_internal_value(host.bk_host_innerip, cloud): ""}
                )
                self.assertFalse(events(host))

    def test_legacy_writer_can_restore_original_cloud_after_rollback(self):
        ip = "127.0.0.1"
        old = _make_host(11, ip=ip, bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID)
        current = _make_host(12, ip=ip, bk_cloud_id=-1)
        current_only = HostManager.to_kv([current], True)
        HostManager.cache_by_biz(2, current_only, force=True)
        self.assertEqual(self._read_legacy_address(ip), (12, 12, True))
        # 旧写端恢复原区，只更新原始主机表和业务清单，新索引中仍只有 12。
        RefreshByBizMixin.cache_by_biz.__func__(HostManager, 2, HostManager.to_kv([old, current], True), force=True)
        self.assertEqual(self._read_legacy_address(ip), (11, 11, True))
        # 清单损坏时不能认定原区不存在，也不能影响其他业务的批量查询。
        HostManager.cache.hset(HostManager.get_biz_cache_key(), "2", "{")
        self.assertEqual(self._read_legacy_address(ip), (None, None, False))
        # 新写端重新接管，原区键虽未清理，但已不在本业务的最新清单。
        HostManager.cache_by_biz(2, current_only, force=True)
        self.assertEqual(self._read_legacy_address(ip), (12, 12, True))
        HostManager.cache.hdel(HostManager.BIZ_IP_INDEX_KEY, "2")
        self.assertEqual(self._read_legacy_address(ip), (None, None, False))

    def test_partial_rebuild_never_binds_new_cloud_in_any_reader(self):
        ip = "127.0.0.1"
        old = _make_host(11, ip=ip, bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID)
        current = _make_host(12, ip=ip, bk_cloud_id=-1)
        objects = HostManager.to_kv([current, old], True)
        HostManager.cache_by_biz(2, objects, force=True)
        self.assertEqual(self._read_legacy_address(ip), (11, 11, True))
        HostManager.cache.delete(HostManager.BIZ_IP_CACHE_KEY)
        write = HostManager.cache.hmset
        partial = []

        def split_write(key, values):
            if key == HostManager.BIZ_IP_CACHE_KEY:
                first = HostManager.biz_ip_key(2, ip, -1)
                write(key, {first: values[first]})
                partial.append(self._read_legacy_address(ip))
            return write(key, values)

        with mock.patch.object(HostManager.cache, "hmset", side_effect=split_write):
            HostManager.cache_by_biz(2, objects, force=True)
        self.assertEqual(partial, [(None, None, False)])
        self.assertEqual(self._read_legacy_address(ip), (11, 11, True))

    def test_partial_address_rebuild_preserves_batch_hits_and_blocks_fallback(self):
        old = LEGACY_UNASSIGNED_CLOUD_ID
        ip = "127.0.0.1"
        x, y = (ip, str(old)), ("127.0.0.2", str(old))
        hosts = [_make_host(11, bk_cloud_id=old), _make_host(12, bk_cloud_id=-1)]
        HostManager.cache_by_biz(2, HostManager.to_kv(hosts, True), force=True)
        with HostManager.target_resolution_batch():
            self.assertEqual(HostManager.resolve_unassigned_targets(2, {x})[x].bk_host_id, 11)
            HostManager.cache.delete(HostManager.BIZ_IP_CACHE_KEY)
            resolved = HostManager.resolve_unassigned_targets(2, {x, y})
            self.assertIsNone(resolved[y])
            self.assertEqual(resolved[x].bk_host_id, 11)
        # 首批只写入新区的同址主机，不能提前选择 12。
        HostManager.cache.hset(HostManager.BIZ_IP_CACHE_KEY, HostManager.biz_ip_key(2, ip, -1), "[12]")
        self.assertEqual(HostManager.resolve_unassigned_targets(2, {x}), {x: None})
        HostManager.cache_by_biz(2, HostManager.to_kv(hosts, True), force=True)
        self.assertEqual(HostManager.resolve_unassigned_targets(2, {x})[x].bk_host_id, 11)

    def test_rebuilt_address_hash_does_not_reuse_previous_completion(self):
        host = _make_host(11, bk_cloud_id=-1)
        objs = HostManager.to_kv([host], True)
        address = (host.bk_host_innerip, str(LEGACY_UNASSIGNED_CLOUD_ID))
        hset = HostManager.cache.hset

        def evict_before_publish(key, field, *args, **kwargs):
            if key == HostManager.BIZ_IP_CACHE_KEY and field == HostManager._biz_ready_field(2):
                HostManager.cache.delete(key)
            return hset(key, field, *args, **kwargs)

        with mock.patch.object(HostManager.cache, "hset", side_effect=evict_before_publish):
            HostManager.cache_by_biz(2, objs, force=True)
        self.assertEqual(HostManager.resolve_unassigned_targets(2, {address}), {address: None})
        HostManager.cache_by_biz(3, {}, force=True)
        self.assertEqual(HostManager.resolve_unassigned_targets(2, {address}), {address: None})
        HostManager.cache_by_biz(2, objs, force=True)
        self.assertEqual(HostManager.resolve_unassigned_targets(2, {address})[address].bk_host_id, 11)

    def test_close_uses_exact_lookup_outside_legacy_cloud_pair(self):
        for cloud in (0, 5, -2):
            with self.subTest(cloud=cloud):
                host = _make_host(11, bk_cloud_id=cloud)
                HostManager.cache_by_biz(2, HostManager.to_kv([host], True), force=True)
                address = dict(ip=host.bk_host_innerip, bk_cloud_id=cloud)
                target = [[dict(field="ip", method="eq", value=[address])]]
                item = Item(dict(target=target), SimpleNamespace(bk_biz_id=2, config={}))
                event = dict(target_type=EventTargetType.HOST, **address)
                alert = SimpleNamespace(id="exact", strategy_id=7, bk_biz_id=2, top_event=event)
                checker = CloseStatusChecker([alert])
                with mock.patch.object(checker, "close") as close:
                    self.assertFalse(checker.check_target_not_included(alert, [item]))
                    close.assert_not_called()

                    HostManager.cache.delete(HostManager.BIZ_IP_CACHE_KEY)
                    self.assertFalse(checker.check_target_not_included(alert, [item]))
                    close.assert_not_called()
                    HostManager.cache_by_biz(2, {}, force=True)
                    self.assertTrue(checker.check_target_not_included(alert, [item]))
                    close.assert_called_once()

    def test_close_matches_secondary_ipv6_before_and_after_index_refresh(self):
        host = _make_host(11, ip="", ipv6="2001:db8::1", bk_cloud_id=-1)
        host.inner_addresses = [host.bk_host_innerip_v6, "2001:db8::2"]
        addr = dict(ip="2001:db8::2", bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID)
        target = [[dict(field="ip", method="eq", value=[addr])]]
        item = Item(dict(target=target), SimpleNamespace(bk_biz_id=2, config={}))
        event = dict(target_type=EventTargetType.HOST, ip="", bk_cloud_id=-1, bk_host_id=11)
        alert = SimpleNamespace(id="ipv6", strategy_id=7, bk_biz_id=2, top_event=event)
        checker = CloseStatusChecker([alert])
        HostManager.cache_by_biz(2, HostManager.to_kv([host], True), force=True)
        HostManager.cache.hdel(HostManager.BIZ_IP_INDEX_KEY, "2")
        with mock.patch.object(checker, "close") as close:
            self.assertFalse(item.target_condition_obj.is_match(event))
            self.assertFalse(checker.check_target_not_included(alert, [item]))
            HostManager.cache_by_biz(2, HostManager.to_kv([host], True), force=True)
            self.assertFalse(checker.check_target_not_included(alert, [item]))
            close.assert_not_called()

    def test_close_defers_unconfirmed_address_until_refresh_recovers(self):
        old = LEGACY_UNASSIGNED_CLOUD_ID
        ip = "127.0.0.1"
        target = [[dict(field="ip", method="eq", value=[dict(ip=ip, bk_cloud_id=old)])]]
        item = Item(dict(target=target), SimpleNamespace(bk_biz_id=2, config={}))
        event = dict(target_type=EventTargetType.HOST, ip=ip, bk_cloud_id=old)
        alert = SimpleNamespace(id="refresh", strategy_id=7, bk_biz_id=2, top_event=event)
        checker = CloseStatusChecker([alert])
        HostManager.cache_by_biz(2, HostManager.to_kv([_make_host(11, bk_cloud_id=old)], True), force=True)
        moved = HostManager.to_kv([_make_host(11, bk_cloud_id=-1)], True)
        with mock.patch.object(HostManager, "_sync_biz_ip_cache", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                HostManager.cache_by_biz(2, moved, force=True)
        with mock.patch.object(checker, "close") as close:
            for host_id in (11, None):
                event["bk_host_id"] = host_id
                self.assertFalse(checker.check_target_not_included(alert, [item]))
            HostManager.cache_by_biz(2, moved, force=True)
            self.assertFalse(checker.check_target_not_included(alert, [item]))
            close.assert_not_called()

    def test_realtime_strategy_resolves_again_after_host_change(self):
        legacy = LEGACY_UNASSIGNED_CLOUD_ID
        address = dict(bk_target_ip="127.0.0.1", bk_target_cloud_id=legacy)
        target = [[dict(field="bk_target_ip", method="eq", value=[address])]]
        strategy = SimpleNamespace(id=7, strategy_id=7, bk_biz_id=2, scenario="os", config={})
        item = Item(dict(id=1, target=target, no_data_config={"is_enabled": False}), strategy)
        fields = ["bk_host_id", "bk_target_ip", "bk_target_cloud_id"]
        item.query_configs = [dict(agg_interval=60)]
        item.data_sources = [SimpleNamespace(time_field="time")]
        item.query = SimpleNamespace(dimensions=fields, metrics=[dict(method="REAL_TIME", field="cpu")])
        strategy.items = [item]
        with mock.patch("alarm_backends.service.access.data.processor.Cache"):
            process = AccessRealTimeDataProcess(service=None)
        process.topics = {"server|topic": dict(strategy_ids=[7], dimensions=fields)}
        process.strategy_cache[7] = dict(time=time.time(), strategy=strategy)

        with mock.patch.object(process, "push") as push:
            for hid, cloud in [(11, legacy), (12, -1)]:
                host = _make_host(hid, bk_cloud_id=cloud)
                HostManager.cache_by_biz(2, HostManager.to_kv([host], True), force=True)
                dimensions = dict(address, bk_biz_id=2, bk_host_id=hid, bk_target_cloud_id=cloud)
                raw = dict(time=int(time.time()), metrics={"cpu": 1}, dimensions=dimensions)
                process.queue.put(("server", [SimpleNamespace(topic="topic", value=json.dumps(raw))]))
                process.run_handler(once=True)
                push.assert_called_once()
                (record,) = push.call_args[0][0]
                self.assertTrue(record.is_retains[item.id])
                self.assertEqual(record.dimensions["bk_host_id"], hid)
                push.reset_mock()

    def test_non_biz_target_requires_global_unique_snapshot(self):
        address = dict(bk_target_ip="127.0.0.1", bk_target_cloud_id=-1)
        target = [[dict(field="bk_target_ip", method="eq", value=[address])]]
        item = Item(dict(target=target), SimpleNamespace(bk_biz_id=-100, config={}))
        data = dict(address, bk_host_id=11)
        snapshot = {}
        host = _make_host(11, bk_cloud_id=-1)
        HostManager.cache_by_biz(2, HostManager.to_kv([host], True), force=True, snapshot=snapshot)
        self.assertFalse(item.target_condition_obj.is_match(data))
        HostManager._publish_global_snapshot(snapshot)
        self.assertTrue(item.target_condition_obj.is_match(data))
        self.assertFalse(item.target_condition_obj.is_match(dict(data, bk_host_id=12)))
        other = _make_host(12, bk_biz_id=3, bk_cloud_id=-1)
        HostManager.cache_by_biz(3, HostManager.to_kv([other], True), force=True, snapshot=snapshot)
        HostManager._publish_global_snapshot(snapshot)
        self.assertFalse(item.target_condition_obj.is_match(data))

    def test_heartbeat_without_ip_keeps_agent_after_cloud_move(self):
        host = _make_host(11, bk_cloud_id=0)
        host.bk_agent_id = "agent-a"
        other = _make_host(12, bk_biz_id=3, bk_cloud_id=0)
        HostManager.cache_by_biz(2, HostManager.to_kv([host], True), force=True)
        HostManager.cache_by_biz(3, HostManager.to_kv([other], True), force=True)
        strategy = SimpleNamespace(items=[SimpleNamespace(metric_ids=[AgentEvent.METRIC_ID])])
        alarm = dict(_cloudid_=-1, _host_="", _agent_id_=host.bk_agent_id)
        with mock.patch.object(HostManager, "get_by_agent_id", return_value=host) as lookup:
            (event,) = AgentEvent(alarm, {2: {7: strategy}, 3: {8: strategy}}).full()
            lookup.assert_called_once_with(host.bk_agent_id)
        self.assertEqual(event.raw_data["_biz_id_"], 2)
        self.assertEqual(event.clean_dimensions()["bk_host_id"], 11)
        self.assertEqual(event.resolved_host.bk_host_id, 11)

    def test_ipv4_heartbeat_preserves_ordinary_cloud_dimensions(self):
        for cloud in (0, 5):
            host = _make_host(11, bk_cloud_id=cloud)
            host.bk_agent_id = "agent-a"
            strategy = SimpleNamespace(items=[SimpleNamespace(metric_ids=[AgentEvent.METRIC_ID])])
            alarm = dict(_cloudid_=cloud, _host_="", _agent_id_=host.bk_agent_id)
            with mock.patch.object(HostManager, "get_by_agent_id", return_value=host):
                (event,) = AgentEvent(alarm, {2: {7: strategy}}).full()
            self.assertNotIn("bk_host_id", event.raw_data["dimensions"])
            self.assertEqual(event.raw_data["dimensions"]["bk_target_ip"], host.bk_host_innerip)

    def test_agent_lookup_miss_does_not_rebind_late_event(self):
        host = _make_host(12, bk_cloud_id=-1)
        host.bk_agent_id = "agent-b"
        with mock.patch.object(HostManager, "get_by_agent_id", return_value=None), mock.patch.object(
            HostManager, "get_global_unique", return_value=host
        ):
            self.assertEqual(self._custom_events("agent-a"), [])
            self.assertEqual(len(self._custom_events("agent-b")), 1)
            self.assertEqual(len(self._custom_events("90000001:127.0.0.1")), 1)
            self.assertEqual(len(self._custom_events()), 1)
            part = AgentEvent({"_host_": "", "_agent_id_": "-1:2001:db8::1"}, {})
            self.assertEqual(part.get_plat_info(part.raw_data), ("-1", 0, "2001:db8::1"))
            host.bk_agent_id = ""
            self.assertEqual(self._custom_events("agent-a"), [])

    @mock.patch(
        "alarm_backends.core.storage.redis_cluster.get_node_by_strategy_id",
        return_value=SimpleNamespace(id=1, cache_type="RedisCache", host="localhost", port=6379, password=None),
    )
    def test_heartbeat_identity_reaches_anomaly_and_checkpoint_keys(self, _router):
        for strategy_id, ip in enumerate(("", "127.0.0.1"), start=71):
            with self.subTest(ip=ip):
                HostManager.clear()
                hosts = [_make_host(hid, ip=ip, ipv6=f"2001:db8::{hid}", bk_cloud_id=-1) for hid in (11, 12)]
                for h in hosts:
                    h.bk_agent_id = f"agent-{h.bk_host_id}"
                strategy = SimpleNamespace(id=strategy_id, bk_biz_id=2, config={}, gen_strategy_snapshot=lambda: "test")
                item = Item(
                    dict(
                        id=1,
                        algorithms=[{"level": 1}],
                        target=[
                            [dict(field="host_topo_node", method="eq", value=[dict(bk_obj_id="set", bk_inst_id=20)])]
                        ],
                    ),
                    strategy,
                )
                item.query_configs = [{}]
                item.metric_ids = {AgentEvent.METRIC_ID}
                strategy.items = [item]
                events = []
                # 同一心跳在同址主机加入、退出后重放，异常和检查点必须稳定。
                for active in (hosts[:1], hosts, hosts[:1]):
                    HostManager.cache_by_biz(2, HostManager.to_kv(active, True), force=True)
                    payload = [dict(bizid=0, cloudid=-1, ip=ip, agent_id=h.bk_agent_id) for h in active]
                    raw = dict(
                        server="127.0.0.1",
                        utctime2=1700000000,
                        value=[dict(event_title="lost", extra=dict(type=2, host=payload))],
                    )
                    with mock.patch.object(
                        HostManager, "get_by_agent_id", side_effect={h.bk_agent_id: h for h in active}.get
                    ):
                        process = BaseAccessEventProcess()
                        process.record_list = AgentEvent(raw, {2: {strategy.id: strategy}}).flat()
                        process.filters = [HostStatusFilter(), RangeFilter()]
                        process.handle()
                        process.push_to_check_result()
                        events.extend(process.record_list)
                self.assertTrue(all(event.is_retains[1] for event in events))
                self.assertEqual([e.clean_dimensions()["bk_host_id"] for e in events], [11, 11, 12, 11])
                self.assertEqual(len({e.data["data"]["record_id"] for e in events}), 2)
                self.assertEqual(len({e.data["anomaly"][1]["anomaly_id"] for e in events}), 2)
                self.assertEqual(events[0].md5_dimension, events[-1].md5_dimension)
                checkpoints = cache_key.LAST_CHECKPOINTS_CACHE_KEY
                key = checkpoints.get_key(strategy_id=strategy.id, item_id=item.id)
                fields = {checkpoints.get_field(dimensions_md5=e.md5_dimension, level=e.level) for e in events}
                self.assertEqual(len(fields), 2)
                self.assertEqual(
                    {k: int(v) for k, v in checkpoints.client.hgetall(key).items()}, {f: 1700000000 for f in fields}
                )

    @mock.patch(
        "alarm_backends.core.storage.redis_cluster.get_node_by_strategy_id",
        return_value=SimpleNamespace(id=1, cache_type="RedisCache", host="localhost", port=6379, password=None),
    )
    def test_ipv6_heartbeats_trigger_per_agent_in_every_cloud(self, _router):
        for strategy_id, cloud in enumerate((0, 5, -1, LEGACY_UNASSIGNED_CLOUD_ID), start=81):
            with self.subTest(cloud=cloud):
                a, b = [_make_host(hid, ip="", ipv6=f"2001:db8::{hid}", bk_cloud_id=cloud) for hid in (11, 12)]
                a.bk_agent_id, b.bk_agent_id = "agent-a", "agent-b"
                config = dict(
                    id=strategy_id,
                    items=[dict(id=1)],
                    detects=[dict(level=1, trigger_config=dict(check_window=10, count=3))],
                )
                strategy = SimpleNamespace(id=strategy_id, bk_biz_id=2, config={}, gen_strategy_snapshot=lambda: "test")
                target = [[dict(field="host_topo_node", method="eq", value=[dict(bk_obj_id="set", bk_inst_id=20)])]]
                item = Item(dict(id=1, algorithms=[{"level": 1}], target=target), strategy)
                item.query_configs = [{}]
                item.metric_ids = {AgentEvent.METRIC_ID}
                strategy.items = [item]
                process = BaseAccessEventProcess()
                process.filters = [HostStatusFilter(), RangeFilter()]
                for minute, host in enumerate((a, a, b, a)):
                    payload = [dict(bizid=0, cloudid=cloud, agent_id=host.bk_agent_id)]
                    raw = dict(
                        server="127.0.0.1",
                        utctime2=1700000000 + minute * 60,
                        value=[dict(event_title="lost", extra=dict(type=2, host=payload))],
                    )
                    process.record_list.extend(AgentEvent(raw, {2: {strategy_id: strategy}}).flat())
                with mock.patch.object(HostManager, "get_by_agent_id", side_effect={"agent-a": a, "agent-b": b}.get):
                    process.handle()
                events = process.record_list
                self.assertEqual(len(events), 4)
                self.assertTrue(all(e.is_retains[1] for e in events))
                process.push_to_check_result()
                results = []
                for event in events:
                    point = json.loads(event.to_str())
                    data = point["data"]
                    self.assertIn("bk_host_id", data["dimension_fields"])
                    kind, target_id, _ = MonitorEventAdapter.extract_target(
                        config, data["dimensions"], data["dimension_fields"]
                    )
                    self.assertEqual((kind, target_id), (EventTargetType.HOST, str(event.resolved_host.bk_host_id)))
                    checker = AnomalyChecker(point, config, item.id)
                    level, timestamps = checker.check_anomaly()
                    alarm = checker.gen_event_record(level, timestamps)
                    results.append((len(timestamps), alarm["data"]["dimensions"]["bk_host_id"] if alarm else None))
                self.assertEqual(results, [(1, None), (2, None), (1, None), (3, 11)])
                self.assertEqual(len({e.md5_dimension for e in events}), 2)

    def test_static_target_only_suppresses_bound_host_after_ip_reuse(self):
        for configured, actual in [(0, 0), (5, 5), (LEGACY_UNASSIGNED_CLOUD_ID, -1)]:
            with self.subTest(cloud=configured):
                bound = {"bk_target_ip": "127.0.0.1", "bk_target_cloud_id": configured, "bk_host_id": 801}
                unbound = {"bk_target_ip": "127.0.0.2", "bk_target_cloud_id": configured}
                static_target = [[{"field": "bk_target_ip", "method": "eq", "value": [bound, unbound]}]]
                topo = [
                    [{"field": "host_topo_node", "method": "eq", "value": [{"bk_obj_id": "set", "bk_inst_id": 20}]}]
                ]
                dynamic = {"items": [{"target": topo}]}
                strategies = [{"items": [{"target": static_target}]}, dynamic]
                TargetShieldProcessor(strategies, ["biz", "set", "module"]).insert_target(dynamic)
                hosts = [_make_host(801, bk_cloud_id=actual), _make_host(802, ip="127.0.0.2", bk_cloud_id=actual)]
                HostManager.cache_by_biz(2, HostManager.to_kv(hosts, True), force=True)
                strategy = SimpleNamespace(bk_biz_id=2, config={})
                static_cond, dynamic_cond = [Item(s["items"][0], strategy).target_condition_obj for s in strategies]
                for host_id, ip, is_static in [
                    ("801", "127.0.0.1", True),
                    (801, "127.0.0.3", True),
                    (802, "127.0.0.1", False),
                    (802, "127.0.0.2", True),
                    (0, "127.0.0.1", True),
                ]:
                    data = {
                        "bk_host_id": host_id,
                        "bk_target_ip": ip,
                        "bk_target_cloud_id": actual,
                        "bk_topo_node": ["set|20"],
                    }
                    self.assertEqual(static_cond.is_match(data), is_static)
                    self.assertEqual(dynamic_cond.is_match(data), not is_static)

    def test_deleted_or_migrated_host_cannot_inherit_replacement_topology_or_shield(self):
        replacement = _make_host(909, bk_cloud_id=-1, bk_state="运营中[无告警]")
        migrated = _make_host(902, bk_cloud_id=-1, bk_biz_id=3)
        for host in [replacement, migrated]:
            HostManager.cache_by_biz(host.bk_biz_id, HostManager.to_kv([host], contains_host_id_key=True), force=True)
        topo = [[{"field": "host_topo_node", "method": "eq", "value": [{"bk_obj_id": "set", "bk_inst_id": 20}]}]]
        item = SimpleNamespace(target=topo, target_condition_obj=TargetCondition(topo))
        for host_id, closed in [(901, True), (902, True), (909, False), ("0", False), (None, False)]:
            with self.subTest(host_id=host_id):
                event = dict(
                    target_type=EventTargetType.HOST,
                    bk_host_id=host_id,
                    ip="127.0.0.1",
                    bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID,
                )
                alert = SimpleNamespace(
                    id="alert", strategy_id=1, bk_biz_id=2, top_event=event, event=SimpleNamespace(**event)
                )
                checker = CloseStatusChecker([alert])
                with mock.patch.object(checker, "close") as close:
                    self.assertEqual(checker.check_target_not_included(alert, [item]), closed)
                    self.assertEqual(close.called, closed)
                self.assertEqual(HostShielder(alert).is_matched(), not closed)

    def test_k8s_shield_only_accepts_matching_host_id_from_api(self):
        alert = SimpleNamespace(
            id="alert-1",
            strategy_id=1,
            bk_biz_id=2,
            event=SimpleNamespace(target_type="K8S"),
            extra_info=SimpleNamespace(agg_dimensions=["bcs_cluster_id"]),
            dimensions=[
                {"key": "ip", "value": "127.0.0.1"},
                {"key": "bk_cloud_id", "value": -1},
                {"key": "bk_host_id", "value": 901},
            ],
        )
        for host_id, biz_id, expected in [(909, 2, False), (901, 3, False), (901, 2, True)]:
            with self.subTest(host_id=host_id, biz_id=biz_id):
                host = _make_host(host_id, bk_cloud_id=-1, bk_biz_id=biz_id, bk_state="运营中[无告警]")
                with mock.patch.object(HostManager, "get", return_value=host) as lookup:
                    self.assertEqual(HostShielder(alert).is_matched(), expected)
                    lookup.assert_called_once_with("127.0.0.1", -1, using_api=True, bk_biz_id=2)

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
        HostManager.cache_by_biz(2, HostManager.to_kv([_make_host(11, bk_cloud_id=-1)], True), force=True)
        suppressed_cond = Item(dyn_strategy["items"][0], SimpleNamespace(bk_biz_id=2, config={})).target_condition_obj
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
        fake_item = Item({"target": target_cfg}, SimpleNamespace(bk_biz_id=2, config={}))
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

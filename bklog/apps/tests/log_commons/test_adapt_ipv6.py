# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
"""
import copy
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, TestCase, override_settings

from apps.log_commons.adapt_ipv6 import (
    LEGACY_UNASSIGNED_CLOUD_ID,
    UNASSIGNED_CLOUD_ID,
    adapt_legacy_unassigned_hosts,
    fill_bk_host_id,
    fill_ip_and_cloud_id,
)
from apps.log_commons.exceptions import SearchHostException
from apps.log_commons.job import JobHelper
from apps.log_databus.constants import TargetNodeTypeEnum
from apps.log_databus.handlers.collector import CollectorHandler
from apps.log_databus.handlers.collector_scenario.base import CollectorScenario
from apps.log_extract import exceptions as extract_exceptions
from apps.log_extract.components.collections.distribution_component import (
    FileDistributionService,
)
from apps.log_extract.constants import ExtractLinkType
from apps.log_extract.fileserver import FileServer
from apps.log_extract.handlers.explorer import ExplorerHandler
from apps.log_extract.handlers.tasks import TasksHandler
from apps.log_extract.tasks.extract import LogExtractUtils
from apps.log_extract.utils.transit_server import TransitServer

TEST_IPV4 = "127.0.0.1"
TEST_IPV4_OTHER = "127.0.0.2"
TEST_IPV6 = "2001:db8::11"
TEST_BIZ_ID = 2


def _make_host(cloud_id, host_id, ipv4=TEST_IPV4, ipv6=TEST_IPV6):
    return {
        "bk_cloud_id": cloud_id,
        "bk_host_id": host_id,
        "bk_host_innerip": ipv4,
        "bk_host_innerip_v6": ipv6,
    }


def _match_filter(rule, host):
    if "condition" in rule:
        if rule["condition"] == "AND":
            return all(_match_filter(sub, host) for sub in rule["rules"])
        return any(_match_filter(sub, host) for sub in rule["rules"])
    field = rule["field"]
    value = rule["value"]
    op = rule["operator"]
    host_val = host.get(field)
    if op == "equal":
        return host_val == value
    if op == "in":
        return host_val in value
    raise AssertionError(f"Unsupported operator: {op}")


def _fake_list_biz_hosts(rows, biz_id=TEST_BIZ_ID):
    def _inner(params):
        assert params["bk_biz_id"] == biz_id
        flt = params["host_property_filter"]
        matched = [copy.deepcopy(h) for h in rows if _match_filter(flt, h)]
        page = params.get("page") or {}
        start = page.get("start", 0)
        limit = page.get("limit", len(matched))
        return {"count": len(matched), "info": matched[start : start + limit]}

    return _inner


class LegacyUnassignedCloudCompatTest(SimpleTestCase):
    @override_settings(ENABLE_DHCP=True)
    def test_old_cmdb_with_old_config_hits_in_single_rpc(self):
        rows = [_make_host(0, 200), _make_host(LEGACY_UNASSIGNED_CLOUD_ID, 100)]
        original = [{"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}]
        snapshot = copy.deepcopy(original)

        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)) as mock:
            result = JobHelper.adapt_hosts_target_server(bk_biz_id=TEST_BIZ_ID, hosts=original)

        self.assertEqual(result, {"host_id_list": [100]})
        self.assertEqual(mock.call_count, 1)
        self.assertEqual(original, snapshot)

    @override_settings(ENABLE_DHCP=True)
    def test_new_cmdb_with_stale_ip_and_legacy_cloud_v4_and_v6(self):
        for order in (
            [_make_host(0, 200), _make_host(UNASSIGNED_CLOUD_ID, 100)],
            [_make_host(UNASSIGNED_CLOUD_ID, 100), _make_host(0, 200)],
        ):
            for addr in (TEST_IPV4, TEST_IPV6):
                original = [{"ip": addr, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}]
                snapshot = copy.deepcopy(original)
                with patch(
                    "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts",
                    side_effect=_fake_list_biz_hosts(order),
                ) as mock:
                    result = JobHelper.adapt_hosts_target_server(bk_biz_id=TEST_BIZ_ID, hosts=original)
                self.assertEqual(result, {"host_id_list": [100]})
                self.assertEqual(mock.call_count, 2)
                self.assertEqual(original, snapshot)

    @override_settings(ENABLE_DHCP=False)
    def test_dhcp_off_resolves_realtime_cloud_id_with_and_without_host_id(self):
        rows = [_make_host(0, 200), _make_host(UNASSIGNED_CLOUD_ID, 100)]
        for target in (
            {"bk_host_id": 100, "ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID},
            {"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID},
            {"bk_host_id": 100},
        ):
            original = [copy.deepcopy(target)]
            snapshot = copy.deepcopy(original)
            with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)):
                result = JobHelper.adapt_hosts_target_server(bk_biz_id=TEST_BIZ_ID, hosts=original)
            self.assertEqual(result, {"host_id_list": [100]})
            self.assertEqual(original, snapshot)

    @override_settings(ENABLE_DHCP=True)
    def test_new_config_direct_and_normal_cloud_no_fallback(self):
        rows = [_make_host(UNASSIGNED_CLOUD_ID, 100), _make_host(0, 200), _make_host(17, 300)]
        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)) as mock:
            self.assertEqual(
                JobHelper.adapt_hosts_target_server(
                    TEST_BIZ_ID, [{"ip": TEST_IPV4, "bk_cloud_id": UNASSIGNED_CLOUD_ID}]
                ),
                {"host_id_list": [100]},
            )
            self.assertEqual(
                JobHelper.adapt_hosts_target_server(TEST_BIZ_ID, [{"ip": TEST_IPV4, "bk_cloud_id": 0}]),
                {"host_id_list": [200]},
            )
            self.assertEqual(
                JobHelper.adapt_hosts_target_server(TEST_BIZ_ID, [{"ip": TEST_IPV4, "bk_cloud_id": 17}]),
                {"host_id_list": [300]},
            )
            self.assertEqual(mock.call_count, 3)

        # Normal cloud missing must NOT fall back to -1 even when -1 has the same IP
        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)) as mock:
            with self.assertRaises(SearchHostException):
                JobHelper.adapt_hosts_target_server(TEST_BIZ_ID, [{"ip": TEST_IPV4, "bk_cloud_id": 99}])
            self.assertEqual(mock.call_count, 1)

    @override_settings(ENABLE_DHCP=True)
    def test_cross_zone_isolation_rejects_direct_when_unassigned_missing(self):
        rows = [_make_host(0, 200)]
        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)):
            with self.assertRaises(SearchHostException):
                fill_bk_host_id([{"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}], TEST_BIZ_ID)

    @override_settings(ENABLE_DHCP=True)
    def test_duplicate_candidates_in_same_zone_rejected_regardless_of_order(self):
        for rows in (
            [_make_host(UNASSIGNED_CLOUD_ID, 101), _make_host(UNASSIGNED_CLOUD_ID, 102)],
            [_make_host(UNASSIGNED_CLOUD_ID, 102), _make_host(UNASSIGNED_CLOUD_ID, 101)],
        ):
            with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)):
                with self.assertRaises(SearchHostException):
                    fill_bk_host_id([{"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}], TEST_BIZ_ID)
                with self.assertRaises(SearchHostException):
                    fill_bk_host_id([{"ip": TEST_IPV4, "bk_cloud_id": UNASSIGNED_CLOUD_ID}], TEST_BIZ_ID)

    @override_settings(ENABLE_DHCP=False)
    def test_host_moved_or_replaced_rejected(self):
        # Host moved from unassigned to direct cloud 0
        rows_moved = [_make_host(0, 100)]
        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows_moved)):
            with self.assertRaises(SearchHostException):
                fill_ip_and_cloud_id(
                    [{"bk_host_id": 100, "ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}],
                    TEST_BIZ_ID,
                )

        # Host IP changed
        rows_replaced = [_make_host(UNASSIGNED_CLOUD_ID, 100, ipv4=TEST_IPV4_OTHER)]
        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows_replaced)):
            with self.assertRaises(SearchHostException):
                fill_ip_and_cloud_id(
                    [{"bk_host_id": 100, "ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}],
                    TEST_BIZ_ID,
                )

    @override_settings(ENABLE_DHCP=True)
    def test_mixed_batch_partial_missing_raises_search_host_exception_not_key_error(self):
        rows = [_make_host(0, 200, ipv4=TEST_IPV4_OTHER)]
        mixed = [
            {"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID},
            {"ip": TEST_IPV4_OTHER, "bk_cloud_id": 0},
        ]
        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)):
            with self.assertRaises(SearchHostException) as ctx:
                JobHelper.adapt_hosts_target_server(TEST_BIZ_ID, mixed)
        self.assertIn(f"{LEGACY_UNASSIGNED_CLOUD_ID}:{TEST_IPV4}", str(ctx.exception))

    @override_settings(ENABLE_DHCP=False)
    def test_cmdb_rollback_from_new_back_to_old(self):
        original = [{"bk_host_id": 100, "ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}]
        rows_new = [_make_host(UNASSIGNED_CLOUD_ID, 100)]
        rows_old = [_make_host(LEGACY_UNASSIGNED_CLOUD_ID, 100)]

        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows_new)):
            self.assertEqual(
                JobHelper.adapt_hosts_target_server(TEST_BIZ_ID, original),
                {"host_id_list": [100]},
            )

        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows_old)):
            self.assertEqual(
                JobHelper.adapt_hosts_target_server(TEST_BIZ_ID, original),
                {"host_id_list": [100]},
            )
        self.assertEqual(original[0]["bk_cloud_id"], LEGACY_UNASSIGNED_CLOUD_ID)

    @override_settings(BLUEKING_BK_BIZ_ID=TEST_BIZ_ID)
    def test_transit_server_and_file_distribution_both_dhcp_modes(self):
        rows = [_make_host(0, 200), _make_host(UNASSIGNED_CLOUD_ID, 100)]
        for dhcp_enabled in (True, False):
            with override_settings(ENABLE_DHCP=dhcp_enabled):
                with patch(
                    "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts",
                    side_effect=_fake_list_biz_hosts(rows),
                ), patch("apps.log_extract.fileserver.JobApi.fast_transfer_file") as mock_transfer:
                    mock_transfer.return_value = {"result": True, "data": {"job_instance_id": 999}}
                    transit = TransitServer(
                        ip=TEST_IPV4,
                        target_dir="/tmp/demo",
                        bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID,
                    )
                    self.assertEqual(transit.bk_host_id, 100)
                    self.assertEqual(transit.bk_cloud_id, UNASSIGNED_CLOUD_ID)

                    file_source_list = [
                        {
                            "account": {"alias": "root"},
                            "server": {
                                "ip_list": [
                                    {"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID},
                                ]
                            },
                            "file_list": ["/tmp/demo.tgz"],
                        }
                    ]
                    FileServer.file_distribution(
                        file_source_list=file_source_list,
                        file_target_path="/tmp/dst",
                        target_server=[transit],
                        bk_biz_id=TEST_BIZ_ID,
                        operator="admin",
                        account="root",
                        task_name="demo",
                    )
                    kwargs = mock_transfer.call_args[0][0]
                    self.assertEqual(kwargs["file_source_list"][0]["server"], {"host_id_list": [100]})
                    self.assertEqual(kwargs["target_server"], {"host_id_list": [100]})

    def test_explorer_get_module_by_ip_resolves_legacy_unassigned_host(self):
        rows = [_make_host(UNASSIGNED_CLOUD_ID, 100)]
        original = [{"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}]
        with patch(
            "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts",
            side_effect=_fake_list_biz_hosts(rows),
        ), patch("apps.log_extract.handlers.explorer.batch_request") as mock_batch:
            mock_batch.return_value = [{"host": rows[0], "topo": []}]
            res = ExplorerHandler.get_module_by_ip(TEST_BIZ_ID, original)
            self.assertEqual(len(res), 1)
            filter_rule = mock_batch.call_args[1]["params"]["host_property_filter"]
            self.assertEqual(
                filter_rule,
                {
                    "condition": "OR",
                    "rules": [
                        {
                            "condition": "AND",
                            "rules": [{"field": "bk_host_id", "operator": "equal", "value": 100}],
                        }
                    ],
                },
            )
            self.assertEqual(original[0]["bk_cloud_id"], LEGACY_UNASSIGNED_CLOUD_ID)

        with patch(
            "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts",
            side_effect=_fake_list_biz_hosts([]),
        ):
            with self.assertRaises(extract_exceptions.ExplorerStrategiesFailed):
                ExplorerHandler.get_module_by_ip(TEST_BIZ_ID, original)

    def test_collector_format_task_instance_status_keeps_legacy_unassigned_instance(self):
        handler = object.__new__(CollectorHandler)
        handler.data = SimpleNamespace(
            task_id_list=["1", "2"],
            bk_biz_id=TEST_BIZ_ID,
            target_node_type=TargetNodeTypeEnum.INSTANCE.value,
            target_nodes=[{"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}],
        )
        instance_data = [
            {
                "task_id": "1",
                "status": "SUCCESS",
                "instance_id": "host|instance|host|1",
                "create_time": "2026-12-25 10:00:00",
                "steps": [],
                "instance_info": {
                    "host": {
                        "bk_host_id": 100,
                        "bk_host_innerip": TEST_IPV4,
                        "bk_host_innerip_v6": "",
                        "bk_host_name": "demo-host",
                        "bk_cloud_id": UNASSIGNED_CLOUD_ID,
                        "bk_supplier_account": "0",
                    }
                },
            }
        ]
        replaced = copy.deepcopy(instance_data[0])
        replaced["instance_info"]["host"]["bk_host_id"] = 101
        rows = [_make_host(UNASSIGNED_CLOUD_ID, 100)]
        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)) as cc:
            result = handler.format_task_instance_status(instance_data + [replaced])
            self.assertEqual([item["host_id"] for item in result], [100])
            self.assertEqual(result[0]["cloud_id"], UNASSIGNED_CLOUD_ID)
            rows.append(_make_host(UNASSIGNED_CLOUD_ID, 101))
            self.assertEqual(handler.format_task_instance_status(instance_data + [replaced]), [])
            cc.reset_mock()
            replaced["task_id"] = "2"
            self.assertEqual(handler.format_task_instance_status([replaced])[0]["host_id"], 101)
            cc.assert_not_called()

    def test_collector_scenario_subscription_adapts_legacy_nodes_copy(self):
        rows = [_make_host(UNASSIGNED_CLOUD_ID, 100)]
        original_nodes = [{"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}]
        collector_config = SimpleNamespace(
            bk_biz_id=TEST_BIZ_ID,
            bk_data_id=1001,
            collector_config_id=1,
            data_link_id=None,
            collector_config_overlay=None,
            target_node_type=TargetNodeTypeEnum.INSTANCE.value,
            target_object_type="HOST",
            target_nodes=original_nodes,
            subscription_id=55,
        )
        scenario = object.__new__(CollectorScenario)
        scenario.get_subscription_steps = MagicMock(return_value=[])

        with patch(
            "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts",
            side_effect=_fake_list_biz_hosts(rows),
        ), patch("apps.log_databus.handlers.collector_scenario.base.NodeApi.update_subscription_info") as mock_update:
            scenario.update_or_create_subscription(collector_config, {})
            sent_nodes = mock_update.call_args[0][0]["scope"]["nodes"]
            self.assertEqual(
                sent_nodes,
                [{"ip": TEST_IPV4, "bk_cloud_id": UNASSIGNED_CLOUD_ID, "bk_host_id": 100}],
            )
            # Original DB field remains untouched
            self.assertEqual(original_nodes, [{"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}])

    def test_adapt_legacy_unassigned_hosts_skips_rpc_when_no_legacy_cloud(self):
        normal = [{"ip": TEST_IPV4, "bk_cloud_id": 0}]
        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts") as mock_cc:
            res = adapt_legacy_unassigned_hosts(normal, TEST_BIZ_ID)
        self.assertEqual(res, normal)
        self.assertIsNot(res[0], normal[0])
        mock_cc.assert_not_called()

    def test_authorized_identity_is_checked_again_before_job(self):
        original = [{"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}]
        handler = object.__new__(ExplorerHandler)
        handler.request_user = "demo"
        handler.external_user = None
        handler.get_user_strategies = MagicMock(return_value=[])
        handler.get_allowed_dir_file_list = MagicMock(return_value=[{"operator": "demo"}])
        for dhcp in (True, False):
            rows = [_make_host(-1, 101)]
            with override_settings(ENABLE_DHCP=dhcp), patch(
                "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)
            ), patch("apps.log_extract.handlers.explorer.batch_request") as topo, patch.object(
                JobHelper, "execute_script"
            ) as job:
                topo.return_value = [{"host": rows[0], "topo": []}]
                authorized = handler.get_strategies(TEST_BIZ_ID, original)["authorized_hosts"]
                self.assertEqual(authorized, [{"ip": TEST_IPV4, "bk_cloud_id": -1, "bk_host_id": 101}])
                rows[:] = [_make_host(-1, 102)]
                with self.assertRaises(SearchHostException):
                    FileServer.execute_script("", authorized, TEST_BIZ_ID, "demo", "demo", "demo")
                job.assert_not_called()
                with self.assertRaises(extract_exceptions.ExplorerStrategiesFailed):
                    handler.get_strategies(TEST_BIZ_ID, original)
        self.assertEqual(original, [{"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}])

    @override_settings(IS_K8S_DEPLOY_MODE=False)
    def test_task_uses_authorized_identity_but_preserves_history(self):
        legacy = [{"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}]
        authorized = [{"ip": TEST_IPV4, "bk_cloud_id": -1, "bk_host_id": 101}]
        handler = object.__new__(TasksHandler)
        handler.run_pipeline = MagicMock()
        path = "apps.log_extract.handlers.tasks."
        with patch(path + "Tasks") as tasks, patch(path + "ExtractLink") as links, patch(
            path + "ExplorerHandler"
        ) as explorer, patch(path + "log_extract_task.delay") as delay, patch(
            path + "get_request_username", return_value="demo"
        ), patch(
            path + "get_request_external_username", return_value=None
        ), patch(
            path + "user_operation_record.delay"
        ):
            explorer.return_value.get_strategies.return_value = {
                "allowed_dir_file_list": [],
                "authorized_hosts": authorized,
                "operator": "demo",
                "bk_os_type": "Linux",
            }
            for kind, invoke in [
                (ExtractLinkType.COMMON.value, handler.run_pipeline),
                (ExtractLinkType.BK_REPO.value, delay),
            ]:
                links.objects.filter.return_value.first.return_value.link_type = kind
                handler.create(
                    bk_biz_id=TEST_BIZ_ID,
                    ip_list=legacy,
                    request_file_list=[],
                    filter_type="",
                    remark="",
                    filter_content={},
                    preview_directory="",
                    preview_ip_list=[],
                    preview_time_range="",
                    preview_is_search_child=False,
                    preview_start_time="",
                    preview_end_time="",
                    link_id=1,
                )
                self.assertEqual(invoke.call_args[1]["ip_list"], authorized)
                self.assertEqual(
                    tasks.objects.create.call_args[1]["ip_list"], [f"{LEGACY_UNASSIGNED_CLOUD_ID}:{TEST_IPV4}"]
                )

    @override_settings(
        BLUEKING_BK_BIZ_ID=TEST_BIZ_ID,
        BKLOG_NODE_IP=TEST_IPV4,
        BKLOG_CLOUD_ID="90000001",
        BKLOG_STORAGE_ROOT_PATH="/tmp/demo",
    )
    def test_transit_server_uses_link_business_and_platform_business(self):
        host = SimpleNamespace(ip=TEST_IPV4, bk_cloud_id=LEGACY_UNASSIGNED_CLOUD_ID, target_dir="/tmp/demo")
        service = object.__new__(FileDistributionService)
        for lookup in (LogExtractUtils._get_transit_server, service._get_transit_server):
            for kind, op_biz, expected_biz in (
                (ExtractLinkType.COMMON.value, 8, 8),
                (ExtractLinkType.BK_REPO.value, 8, 8),
                (ExtractLinkType.BK_REPO.value, 0, TEST_BIZ_ID),
            ):
                link = SimpleNamespace(link_type=kind, op_bk_biz_id=op_biz, extractlinkhost_set=MagicMock())
                link.extractlinkhost_set.all.return_value = [host]
                for dhcp in (True, False):
                    with override_settings(ENABLE_DHCP=dhcp), patch(
                        "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts",
                        side_effect=_fake_list_biz_hosts([_make_host(-1, 101)], expected_biz),
                    ):
                        servers, _, _ = lookup(link, 1)
                        self.assertEqual((servers[0].bk_cloud_id, servers[0].bk_host_id), (-1, 101))

    def test_distribution_is_batched_and_retry_does_not_lose_sources(self):
        groups = [
            [{"ip": TEST_IPV4, "bk_cloud_id": "90000001"}, {"ip": TEST_IPV4_OTHER, "bk_cloud_id": 0}],
            [{"ip": TEST_IPV6, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}],
        ]
        sources = [{"server": {"ip_list": group}, "file_list": ["demo"]} for group in groups]
        snapshot = copy.deepcopy(sources)
        target = SimpleNamespace(ip=TEST_IPV4, bk_host_id=101, bk_cloud_id=-1)
        for dhcp in (True, False):
            rows = [_make_host(-1, 101, ipv6=""), _make_host(0, 102, ipv4=TEST_IPV4_OTHER, ipv6="")]
            with override_settings(ENABLE_DHCP=dhcp), patch(
                "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)
            ) as cc, patch("apps.log_extract.fileserver.JobApi.fast_transfer_file") as job:
                job.return_value = {"result": True, "data": {}}
                args = (sources, "/tmp/demo", [target], TEST_BIZ_ID, "demo", "demo", "demo")
                with self.assertRaises(SearchHostException):
                    FileServer.file_distribution(*args)
                job.assert_not_called()
                self.assertEqual(sources, snapshot)
                rows.append(_make_host(-1, 103, ipv4=""))
                cc.reset_mock()
                FileServer.file_distribution(*args)
                self.assertEqual(cc.call_count, 2)
                self.assertEqual(sources, snapshot)
                sent = [source["server"] for source in job.call_args[0][0]["file_source_list"]]
                self.assertEqual(sent, [{"host_id_list": [101, 102]}, {"host_id_list": [103]}])

    @override_settings(ENABLE_DHCP=True)
    def test_ambiguous_results_across_pages_rejected(self):
        rows = [_make_host(-1, 101), _make_host(-1, 102)]
        with patch("apps.log_commons.adapt_ipv6.CC_HOST_QUERY_PAGE_LIMIT", 1), patch(
            "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)
        ) as cc:
            with self.assertRaises(SearchHostException):
                fill_bk_host_id([{"ip": TEST_IPV4, "bk_cloud_id": "90000001"}], TEST_BIZ_ID)
            self.assertEqual(cc.call_count, 3)

    def test_ipv6_non_canonical_format_normalized(self):
        rows = [_make_host(UNASSIGNED_CLOUD_ID, 101, ipv6="2001:db8::11")]
        non_canonical = " 2001:0DB8::11 "

        with override_settings(ENABLE_DHCP=True), patch(
            "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)
        ):
            res = fill_bk_host_id([{"ip": non_canonical, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}], TEST_BIZ_ID)
            self.assertEqual(res[0]["bk_host_id"], 101)
            self.assertEqual(res[0]["bk_cloud_id"], UNASSIGNED_CLOUD_ID)

        with override_settings(ENABLE_DHCP=False), patch(
            "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)
        ):
            res = fill_ip_and_cloud_id(
                [{"bk_host_id": 101, "ip": non_canonical, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}],
                TEST_BIZ_ID,
            )
            self.assertEqual(res[0]["bk_cloud_id"], UNASSIGNED_CLOUD_ID)

    @override_settings(BLUEKING_BK_BIZ_ID=999, ENABLE_DHCP=True)
    def test_default_bk_biz_id_respects_override_settings(self):
        seen_biz_ids = []

        def _capture_biz(params):
            seen_biz_ids.append(params["bk_biz_id"])
            return {"count": 1, "info": [_make_host(UNASSIGNED_CLOUD_ID, 101)]}

        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_capture_biz):
            res = fill_bk_host_id([{"ip": TEST_IPV4, "bk_cloud_id": UNASSIGNED_CLOUD_ID}])
        self.assertEqual(res[0]["bk_host_id"], 101)
        self.assertEqual(seen_biz_ids, [999])

    def test_normal_cloud_tampered_host_id_and_ip_rejected_and_bound(self):
        rows = [_make_host(0, 101, ipv4=TEST_IPV4), _make_host(0, 102, ipv4=TEST_IPV4_OTHER)]
        handler = object.__new__(ExplorerHandler)
        handler.request_user = "demo"
        handler.external_user = None
        handler.get_user_strategies = MagicMock(return_value=[])
        handler.get_allowed_dir_file_list = MagicMock(return_value=[{"operator": "demo"}])

        # 篡改 {bk_host_id: 101, ip: 102_ip, bk_cloud_id: 0} 在鉴权与下发阶段均被拦截
        tampered = [{"bk_host_id": 101, "ip": TEST_IPV4_OTHER, "bk_cloud_id": 0}]
        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)):
            with self.assertRaises(extract_exceptions.ExplorerStrategiesFailed):
                handler.get_strategies(TEST_BIZ_ID, tampered)
            with override_settings(ENABLE_DHCP=False):
                with self.assertRaises(SearchHostException):
                    fill_ip_and_cloud_id(tampered, TEST_BIZ_ID)

        # 普通区仅传 {ip, bk_cloud_id=0} 鉴权后也会从拓扑返回绑定 bk_host_id，换机后下发被阻断
        normal_target = [{"ip": TEST_IPV4, "bk_cloud_id": 0}]
        with override_settings(ENABLE_DHCP=False), patch(
            "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)
        ), patch("apps.log_extract.handlers.explorer.batch_request") as topo, patch.object(
            JobHelper, "execute_script"
        ) as job:
            topo.return_value = [{"host": rows[0], "topo": []}]
            authorized = handler.get_strategies(TEST_BIZ_ID, normal_target)["authorized_hosts"]
            self.assertEqual(authorized, [{"ip": TEST_IPV4, "bk_cloud_id": 0, "bk_host_id": 101}])
            rows[:] = [_make_host(0, 999, ipv4=TEST_IPV4)]
            with self.assertRaises(SearchHostException):
                FileServer.execute_script("", authorized, TEST_BIZ_ID, "demo", "demo", "demo")
            job.assert_not_called()

    def test_host_id_with_none_cloud_id_and_host_id_list_retry_and_status_fallback(self):
        rows = [_make_host(0, 101)]
        with override_settings(ENABLE_DHCP=True):
            res = fill_bk_host_id([{"bk_host_id": 101, "bk_cloud_id": None}], TEST_BIZ_ID)
            self.assertEqual(res[0]["bk_host_id"], 101)
        with override_settings(ENABLE_DHCP=False), patch(
            "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)
        ), patch("apps.log_extract.fileserver.JobApi.fast_transfer_file") as job:
            job.return_value = {"result": True, "data": {}}
            res = fill_ip_and_cloud_id([{"bk_host_id": 101, "bk_cloud_id": None}], TEST_BIZ_ID)
            self.assertEqual(res[0], {"bk_host_id": 101, "ip": TEST_IPV4, "bk_cloud_id": 0})
            target = SimpleNamespace(ip=TEST_IPV4, bk_host_id=101, bk_cloud_id=0)
            sources = [{"server": {"host_id_list": [101]}, "file_list": ["demo"]}]
            FileServer.file_distribution(sources, "/tmp/demo", [target], TEST_BIZ_ID, "demo", "demo", "demo")
            self.assertEqual(
                job.call_args[0][0]["file_source_list"][0]["server"],
                {"ip_list": [{"ip": TEST_IPV4, "bk_cloud_id": 0}]},
            )

        # task_status 遇到 CMDB 异常时 fail-closed 不崩溃，仍正常返回最新任务实例
        handler = object.__new__(CollectorHandler)
        handler.data = SimpleNamespace(
            bk_biz_id=TEST_BIZ_ID,
            task_id_list=["1", "2"],
            target_node_type=TargetNodeTypeEnum.INSTANCE.value,
            target_nodes=[{"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}],
        )
        instance_data = [
            {
                "task_id": "2",
                "status": "SUCCESS",
                "instance_id": "host|instance|host|2",
                "create_time": "2026-12-25 10:00:00",
                "steps": [],
                "instance_info": {
                    "host": {
                        "bk_host_id": 101,
                        "bk_host_innerip": TEST_IPV4,
                        "bk_host_innerip_v6": "",
                        "bk_host_name": "demo-host",
                        "bk_cloud_id": UNASSIGNED_CLOUD_ID,
                        "bk_supplier_account": "0",
                    }
                },
            }
        ]
        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=RuntimeError("cmdb timeout")):
            status_list = handler.format_task_instance_status(instance_data + [{**instance_data[0], "task_id": "1"}])
        self.assertEqual(len(status_list), 1)
        self.assertEqual(status_list[0]["task_id"], "2")

    @override_settings(ENABLE_DHCP=False)
    def test_job_mixed_targets_and_log_lookup(self):
        hosts = [{"ip": TEST_IPV4, "bk_cloud_id": 0}, {"ip": TEST_IPV6, "bk_cloud_id": -1}]
        rows = [_make_host(0, 101), _make_host(-1, 102, ipv4="")]
        with patch("apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)):
            self.assertEqual(JobHelper.adapt_hosts_target_server(TEST_BIZ_ID, hosts), {"host_id_list": [101, 102]})
            self.assertEqual(
                JobHelper.adapt_hosts_target_server(TEST_BIZ_ID, [hosts[0], {"bk_host_id": 102}]),
                {"host_id_list": [101, 102]},
            )
            self.assertEqual(JobHelper.adapt_hosts_target_server(TEST_BIZ_ID, hosts[:1]), {"ip_list": hosts[:1]})
        status = [dict(hosts[0], bk_host_id=101), dict(hosts[1], bk_host_id=102)]
        with patch("apps.log_extract.fileserver.JobApi.batch_get_job_instance_ip_log") as logs:
            FileServer.get_host_list_log(status, 3, 4, TEST_BIZ_ID)
            params = logs.call_args[1]["params"]
            self.assertNotIn("ip_list", params)
            self.assertEqual(params["host_id_list"], [101, 102])

    @override_settings(ENABLE_DHCP=False)
    def test_agent_log_uses_job_identity_across_cloud_change(self):
        from apps.log_databus.handlers.check_collector.checker.agent_checker import (
            JOB_SUCCESS_STATUS,
            AgentChecker,
        )

        record = MagicMock()
        checker = AgentChecker(TEST_BIZ_ID, {}, 1, "", "", check_collector_record=record)
        checker.ip_status = [
            {
                "ip": TEST_IPV6,
                "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID,
                "bk_host_id": 101,
                "status": JOB_SUCCESS_STATUS,
            }
        ]
        with patch(
            "apps.log_databus.handlers.check_collector.checker.agent_checker.JobApi.batch_get_job_instance_ip_log"
        ) as fetch:
            fetch.return_value = {
                "script_task_logs": [
                    {"host_id": 101, "ip": TEST_IPV6, "bk_cloud_id": -1, "log_content": '{"status":true,"data":[]}'}
                ]
            }
            checker.get_job_ip_logs()
            checker.format_ip_logs()
            params = fetch.call_args[1]["params"]
            self.assertEqual(params["host_id_list"], [101])
            self.assertNotIn("ip_list", params)
            record.append_normal_info.assert_called_once()
            record.append_error_info.assert_not_called()

    @override_settings(ENABLE_DHCP=False)
    def test_ambiguous_collector_always_finishes(self):
        from apps.log_databus.handlers.check_collector import handler

        targets = [{"ip": TEST_IPV4, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}]
        rows = [_make_host(-1, 101), _make_host(-1, 102)]
        for hosts in (None, targets):
            with patch.object(handler, "CheckCollectorRecord") as records, patch.object(
                handler.CollectorConfig.objects, "get"
            ) as config, patch.object(handler.CheckCollectorHandler, "execute_check") as execute, patch(
                "apps.log_commons.adapt_ipv6.CCApi.list_biz_hosts", side_effect=_fake_list_biz_hosts(rows)
            ):
                config.return_value = MagicMock(
                    bk_biz_id=TEST_BIZ_ID, target_node_type=TargetNodeTypeEnum.INSTANCE.value, target_nodes=targets
                )
                record = records.return_value
                record.have_error = False
                record.append_error_info.side_effect = lambda *args: setattr(record, "have_error", True)
                handler.async_run_check(1, hosts=hosts)
                record.append_error_info.assert_called_once()
                self.assertIn(TEST_IPV4, record.append_error_info.call_args[0][0])
                self.assertEqual(
                    [c[0][0] for c in record.change_status.call_args_list],
                    [handler.CheckStatusEnum.STARTED.value, handler.CheckStatusEnum.FINISH.value],
                )
                execute.assert_not_called()

    def test_ipv6_clone_round_trip_and_legacy_ambiguity(self):
        addr = {"ip": TEST_IPV6, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID}
        bound = dict(addr, bk_host_id=101)
        for host in [addr, bound, dict(bound, ip=TEST_IPV4)]:
            key = TasksHandler._host_key(host)
            task = TasksHandler.format_task_ip_details({"ip_list": [key], "preview_ip": key, "preview_ip_list": "{}"})
            self.assertTrue(task["enable_clone"])
            self.assertEqual(task["ip_list"], [host])
            self.assertEqual(task["preview_ip_list"], [host])
        legacy = f"{LEGACY_UNASSIGNED_CLOUD_ID}:{TEST_IPV6}"
        self.assertEqual(TasksHandler.format_ip(legacy), addr)
        self.assertEqual(TasksHandler.format_ip(legacy + ":12345"), dict(bound, bk_host_id=12345))
        key = legacy + ":101"
        self.assertEqual(
            TasksHandler.format_task_ip_details({"ip_list": [key], "preview_ip_list": str([bound])})["ip_list"], [bound]
        )
        task = TasksHandler.format_task_ip_details({"ip_list": [legacy, key], "preview_ip_list": "{}"})
        self.assertFalse(task["enable_clone"])
        self.assertEqual(task["ip_list"], [legacy, key])

    def test_explorer_ipv6_resolves_before_authorization(self):
        host = {"ip": TEST_IPV6, "bk_cloud_id": 0}
        with patch("apps.log_extract.handlers.explorer.batch_request") as fetch:
            fetch.return_value = [{"host": _make_host(0, 101, ipv4=""), "topo": []}]
            ExplorerHandler.get_module_by_ip(TEST_BIZ_ID, [host], resolved=True)
            params = fetch.call_args[1]["params"]
            self.assertIn("bk_host_innerip_v6", params["fields"])
            self.assertEqual(params["host_property_filter"]["rules"][0]["rules"][0]["field"], "bk_host_innerip_v6")
            self.assertEqual(host["bk_host_id"], 101)


class ExtractCloneTest(TestCase):
    @override_settings(IS_K8S_DEPLOY_MODE=False)
    def test_persist_read_recreate_ipv6_rechecks_permissions(self):
        from apps.log_extract.models import ExtractLink, Tasks
        from apps.log_extract.serializers import TaskListSerializer

        link = ExtractLink.objects.create(
            name="demo", link_type=ExtractLinkType.COMMON.value, operator="demo", op_bk_biz_id=TEST_BIZ_ID
        )
        host = {"ip": TEST_IPV6, "bk_cloud_id": LEGACY_UNASSIGNED_CLOUD_ID, "bk_host_id": 101}
        current = dict(host, bk_cloud_id=-1)
        path = "apps.log_extract.handlers.tasks."
        with patch(path + "get_request_username", return_value="demo"), patch(
            path + "get_request_external_username", return_value=None
        ), patch(path + "user_operation_record.delay"), patch(path + "ExplorerHandler") as explorer, patch.object(
            TasksHandler, "run_pipeline"
        ) as run:
            handler = TasksHandler()
            authorize = explorer.return_value.get_strategies
            authorize.return_value = {
                "allowed_dir_file_list": [],
                "authorized_hosts": [current],
                "operator": "demo",
                "bk_os_type": "Linux",
            }
            created = handler.create(
                bk_biz_id=TEST_BIZ_ID,
                ip_list=[host],
                request_file_list=["/tmp/demo.log"],
                filter_type="",
                remark="",
                filter_content={},
                preview_directory="/tmp",
                preview_ip_list=[host],
                preview_time_range="",
                preview_is_search_child=False,
                preview_start_time="",
                preview_end_time="",
                link_id=link.link_id,
            )
            task = Tasks.objects.get(task_id=created["task_id"])
            self.assertEqual(TasksHandler.format_task_ip_details(TaskListSerializer(task).data)["ip_list"], [host])
            Tasks.objects.filter(task_id=task.task_id).update(ip_list=[f"{LEGACY_UNASSIGNED_CLOUD_ID}:{TEST_IPV6}:101"])
            authorize.reset_mock()
            run.reset_mock()
            handler.recreate(task.task_id)
            authorize.assert_called_once_with(TEST_BIZ_ID, [host])
            self.assertEqual(run.call_args[1]["ip_list"], [current])

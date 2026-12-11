"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""

import json
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

from apps.log_databus.constants import LogPluginInfo
from apps.log_databus.nodeman_v3 import migration_plan
from apps.log_databus.nodeman_v3.exceptions import NodeManV3TransportError
from apps.utils.local import del_local_param, get_local_param, set_local_param


COMMAND = "upgrade_bkunifylogbeat_nodeman_v3"
COMMAND_MODULE = f"apps.log_databus.management.commands.{COMMAND}"


def collector(scenario="row", **overrides):
    values = {
        "collector_config_id": 1,
        "collector_scenario_id": scenario,
        "subscription_id": 3,
        "bk_biz_id": 2,
        "bk_data_id": 4,
        "data_link_id": None,
        "data_encoding": "UTF-8",
        "collector_config_overlay": None,
        "is_active": True,
        "target_object_type": "HOST",
        "target_node_type": "INSTANCE",
        "target_nodes": [{"bk_host_id": 10}, {"bk_host_id": 11}],
        "params": {
            "paths": ["/var/log/example.log"],
            "conditions": {"type": "none"},
            "tail_files": True,
            "ignore_older": 3600,
            "max_bytes": 2048,
            "syslog_protocol": "UDP",
            "syslog_port": 514,
        },
    }
    return SimpleNamespace(**(values | overrides))


def subscription(bk_biz_id=2, enabled=True):
    item = collector()
    return {
        "id": item.subscription_id,
        "enable": enabled,
        "scope": {
            "bk_biz_id": bk_biz_id,
            "object_type": "HOST",
            "node_type": "INSTANCE",
            "nodes": list(reversed(item.target_nodes)),
        },
        "steps": migration_plan.NodeManV3CollectorInstaller(item).build_steps(
            {"encoding": item.data_encoding, **item.params}
        ),
    }


class BusinessMigrationPlanTest(SimpleTestCase):
    def test_inactive_collector_keeps_v2_and_builds_an_empty_candidate_scope(self):
        item = collector(is_active=False)
        with patch.object(migration_plan, "build_policy_payload", wraps=migration_plan.build_policy_payload) as build:
            row = migration_plan._collector_plan("test-tenant", item, None, subscription(enabled=False), False)
        self.assertEqual(row["issues"], [])
        self.assertEqual(row["current_backend"], "v2")
        self.assertEqual(row["expected_host_ids"], [10, 11])
        self.assertEqual(build.call_args.kwargs["target_nodes"], [])
        self.assertTrue(row["configured_scopes"])
        self.assertEqual(row["candidate_policy"]["scopes"], [])

    def test_reports_default_syslog_host_guard_without_stopping_other_planning(self):
        row = migration_plan._collector_plan("test-tenant", collector("syslog"), None, subscription(), False)
        self.assertNotIn("candidate_policy", row)
        self.assertTrue(any("context.local[0].host" in issue for issue in row["issues"]))
        self.assertEqual(row["expected_host_ids"], [10, 11])

    def test_reports_cross_business_scope_and_reordered_host_list_is_not_drift(self):
        item = collector()
        row = migration_plan._collector_plan("test-tenant", item, None, subscription(), False)
        self.assertNotIn("v2_subscription_scope_differs", row["issues"])
        row = migration_plan._collector_plan("test-tenant", item, None, subscription(bk_biz_id=9), False)
        self.assertIn("v2_subscription_crosses_business_boundary", row["issues"])

    def test_reports_subscription_config_drift_without_exposing_context(self):
        source = subscription()
        source["steps"][-1]["params"]["context"]["local"][0]["password"] = "not-in-command-output"
        row = migration_plan._collector_plan("test-tenant", collector(), None, source, False)
        self.assertIn("v2_subscription_config_differs_from_current_bklog_config", row["issues"])
        self.assertNotIn("not-in-command-output", json.dumps(row))

    def test_does_not_treat_failed_subscription_read_as_a_missing_subscription(self):
        row = migration_plan._collector_plan("test-tenant", collector(), None, None, True)
        self.assertIn("v2_subscription_query_failed", row["issues"])
        self.assertNotIn("v2_subscription_not_returned", row["issues"])

    def test_reads_process_pages_and_rejects_incomplete_pages(self):
        row = {
            "bk_biz_id": 2,
            "bk_host_id": 10,
            "plugin_name": LogPluginInfo.NAME,
            "process_info": {"status": "running"},
        }
        fetch = Mock(side_effect=[{"items": [row], "total": 2}, {"items": [{**row, "bk_host_id": 11}], "total": 2}])
        self.assertEqual([process["bk_host_id"] for process in migration_plan._read_processes(fetch, 2)], [10, 11])
        self.assertEqual(fetch.call_args.args[0]["page"]["offset"], 1)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            migration_plan._read_processes(Mock(return_value={"items": [], "total": 1}), 2)

    def test_business_inventory_keeps_v3_binding_and_reports_unavailable_v2_processes(self):
        existing = SimpleNamespace(collector_config_id=2, deploy_policy_id=21, bk_tenant_id="test-tenant")
        client = Mock()
        client.list_v2_processes.side_effect = NodeManV3TransportError()
        client.list_processes.return_value = {"total": 0, "items": []}
        client.list_release_plugin_brief.return_value = {"items": [{"version": "1.0.0"}]}
        with (
            patch.object(migration_plan.NodeManV3Binding.objects, "filter") as bindings,
            patch.object(migration_plan.CollectorConfig.objects, "filter") as configs,
            patch.object(migration_plan, "get_client", return_value=client),
            patch.object(migration_plan.NodeApi, "get_subscription_info", return_value=[subscription()]),
        ):
            bindings.return_value.order_by.return_value = [existing]
            configs.return_value.order_by.return_value = [
                collector(),
                collector(collector_config_id=2, subscription_id=None),
            ]
            set_local_param("bk_tenant_id", "caller-tenant")
            try:
                plan = migration_plan.build_business_migration_plan("test-tenant", 2)
                self.assertEqual(get_local_param("bk_tenant_id"), "caller-tenant")
            finally:
                del_local_param("bk_tenant_id")
        self.assertEqual([item["current_backend"] for item in plan["collectors"]], ["v2", "v3"])
        self.assertEqual(plan["collectors"][1]["existing_deploy_policy_id"], 21)
        self.assertEqual(plan["v3_default_plugin_version"], "1.0.0")
        self.assertIn("v2_process_inventory_unavailable", plan["issues"])
        self.assertNotIn("active_v2_hosts_without_process_records", plan)
        client.create_deploy_policy.assert_not_called()
        client.update_deploy_policy.assert_not_called()
        client.execute_deploy_policy.assert_not_called()

    def test_business_inventory_does_not_classify_hosts_outside_an_incomplete_scope(self):
        client = Mock()
        client.list_v2_processes.return_value = {
            "total": 1,
            "items": [{"bk_biz_id": 2, "bk_host_id": 10, "plugin_name": LogPluginInfo.NAME}],
        }
        client.list_processes.return_value = {"total": 0, "items": []}
        client.list_release_plugin_brief.return_value = {"items": [{"version": "1.0.0"}]}
        with (
            patch.object(migration_plan.NodeManV3Binding.objects, "filter") as bindings,
            patch.object(migration_plan.CollectorConfig.objects, "filter") as configs,
            patch.object(migration_plan, "get_client", return_value=client),
            patch.object(migration_plan.NodeApi, "get_subscription_info", return_value=[subscription()]),
        ):
            bindings.return_value.order_by.return_value = []
            configs.return_value.order_by.return_value = [collector(target_nodes=[{"ip": "example", "bk_cloud_id": 0}])]
            plan = migration_plan.build_business_migration_plan("test-tenant", 2)
        self.assertEqual(plan["active_v2_collectors_with_unresolved_targets"], [1])
        self.assertIn("active_v2_target_inventory_incomplete", plan["issues"])
        self.assertNotIn("v2_process_hosts_outside_active_targets", plan)
        self.assertEqual(plan["v2_process_records"][0]["bk_host_id"], 10)

    def test_business_inventory_continues_when_a_collector_lacks_its_edge_kafka_cluster(self):
        client = Mock()
        client.list_v2_processes.return_value = {
            "total": 1,
            "items": [{"bk_biz_id": 2, "bk_host_id": 12, "plugin_name": LogPluginInfo.NAME}],
        }
        client.list_processes.return_value = {"total": 0, "items": []}
        client.list_release_plugin_brief.return_value = {"items": [{"version": "1.0.0"}]}
        with (
            patch.object(migration_plan.NodeManV3Binding.objects, "filter") as bindings,
            patch.object(migration_plan.CollectorConfig.objects, "filter") as configs,
            patch.object(migration_plan, "get_client", return_value=client),
            patch.object(
                migration_plan.NodeApi,
                "get_subscription_info",
                return_value=[subscription(), {**subscription(), "id": 5}],
            ),
            patch("apps.log_databus.handlers.collector_scenario.base.DataLinkConfig.objects.filter") as data_links,
            patch("apps.log_databus.handlers.storage.TransferApi.get_cluster_info", return_value=[]),
        ):
            bindings.return_value.order_by.return_value = []
            configs.return_value.order_by.return_value = [
                collector(data_link_id=9),
                collector(collector_config_id=2, subscription_id=5),
            ]
            data_links.return_value.first.return_value = Mock(is_edge_transport=True, kafka_cluster_id=20)
            plan = migration_plan.build_business_migration_plan("test-tenant", 2)
        failed, unaffected = plan["collectors"]
        self.assertIn("edge_kafka_cluster_not_found", failed["issues"])
        self.assertNotIn("candidate_policy", failed)
        self.assertIn("candidate_policy", unaffected)
        self.assertEqual(plan["v2_process_hosts_outside_active_targets"], [12])


class MigrationCommandTest(SimpleTestCase):
    def test_plan_defaults_to_read_only_and_binds_tenant(self):
        output = StringIO()
        with (
            patch(f"{COMMAND_MODULE}.Space.get_tenant_id", return_value="test-tenant"),
            patch(f"{COMMAND_MODULE}.build_business_migration_plan", return_value={"mode": "read_only"}) as plan,
        ):
            call_command(COMMAND, "--bk_tenant_id", "test-tenant", "--bk_biz_id", "2", stdout=output)
        self.assertEqual(json.loads(output.getvalue()), {"mode": "read_only"})
        plan.assert_called_once_with("test-tenant", 2)

    def test_rejects_a_business_in_another_tenant(self):
        with (
            patch(f"{COMMAND_MODULE}.Space.get_tenant_id", return_value="other-tenant"),
            patch(f"{COMMAND_MODULE}.build_business_migration_plan") as plan,
        ):
            with self.assertRaisesRegex(CommandError, "not found in the specified BKLog tenant"):
                call_command(COMMAND, "--bk_tenant_id", "test-tenant", "--bk_biz_id", "2")
        plan.assert_not_called()

    def test_confirmed_execution_stops_before_dispatching_when_capabilities_are_pending(self):
        with (
            patch(f"{COMMAND_MODULE}.Space.get_tenant_id", return_value="test-tenant"),
            patch(f"{COMMAND_MODULE}.build_business_migration_plan") as plan,
        ):
            for phase, expected in (([], "Cutover"), (["--prepare_only"], "Preparation"), (["--rollback"], "Recovery")):
                with self.subTest(phase=phase), self.assertRaisesRegex(CommandError, expected):
                    call_command(COMMAND, "--bk_tenant_id", "test-tenant", "--bk_biz_id", "2", "--confirm", *phase)
        plan.assert_not_called()

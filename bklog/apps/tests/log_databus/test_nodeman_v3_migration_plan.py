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
from django.test import SimpleTestCase, TestCase

from apps.exceptions import ApiRequestError
from apps.log_databus.constants import LogPluginInfo
from apps.log_databus.nodeman_v3 import migration_execute, migration_plan
from apps.log_databus.nodeman_v3.exceptions import NodeManV3TransportError, NodeManV3UnknownResultError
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


def subscription(bk_biz_id=2, enabled=True, scenario="row"):
    item = collector(scenario)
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
        with patch.object(
            migration_plan,
            "build_policy_payload",
            wraps=migration_plan.build_policy_payload,
        ) as build:
            row = migration_plan._collector_plan("test-tenant", item, None, subscription(enabled=False), False)
        self.assertEqual(row["issues"], [])
        self.assertEqual(row["current_backend"], "v2")
        self.assertEqual(row["expected_host_ids"], [10, 11])
        self.assertEqual(build.call_args.kwargs["target_nodes"], [])
        self.assertTrue(row["configured_scopes"])
        self.assertEqual(row["candidate_policy"]["scopes"], [])

    def test_default_syslog_host_translates_both_source_and_candidate(self):
        source = subscription(scenario="syslog")
        row = migration_plan._collector_plan("test-tenant", collector("syslog"), None, source, False)
        self.assertEqual(row["issues"], [])
        self.assertEqual(row["candidate_policy"]["templates"], [f"{LogPluginInfo.NAME}_syslog.conf"])
        self.assertEqual(row["expected_host_ids"], [10, 11])

    def test_explicit_syslog_host_can_replace_default_in_old_subscription(self):
        item = collector("syslog")
        item.params["syslog_monitor_host"] = "localhost"
        row = migration_plan._collector_plan("test-tenant", item, None, subscription(scenario="syslog"), False)
        self.assertEqual(row["issues"], [migration_execute.CONFIG_DRIFT])
        self.assertIn("candidate_policy", row)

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
        fetch = Mock(
            side_effect=[
                {"items": [row], "total": 2},
                {"items": [{**row, "bk_host_id": 11}], "total": 2},
            ]
        )
        self.assertEqual(
            [process["bk_host_id"] for process in migration_plan._read_processes(fetch, 2)],
            [10, 11],
        )
        self.assertEqual(fetch.call_args.args[0]["page"]["offset"], 1)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            migration_plan._read_processes(Mock(return_value={"items": [], "total": 1}), 2)

    def test_business_inventory_keeps_v3_binding_and_reports_unavailable_v2_processes(
        self,
    ):
        existing = SimpleNamespace(collector_config_id=2, deploy_policy_id=21, bk_tenant_id="test-tenant")
        client = Mock()
        client.list_v2_processes.side_effect = NodeManV3TransportError()
        client.list_processes.return_value = {"total": 0, "items": []}
        client.list_release_plugin_brief.return_value = {"items": [{"version": "1.0.0"}]}
        with (
            patch.object(migration_plan.NodeManV3Binding.objects, "filter") as bindings,
            patch.object(migration_plan.CollectorConfig.objects, "filter") as configs,
            patch.object(migration_plan, "get_client", return_value=client),
            patch.object(
                migration_plan.NodeApi,
                "get_subscription_info",
                return_value=[subscription()],
            ),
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

    def test_business_inventory_does_not_classify_hosts_outside_an_incomplete_scope(
        self,
    ):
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
            patch.object(
                migration_plan.NodeApi,
                "get_subscription_info",
                return_value=[subscription()],
            ),
        ):
            bindings.return_value.order_by.return_value = []
            configs.return_value.order_by.return_value = [collector(target_nodes=[{"ip": "example", "bk_cloud_id": 0}])]
            plan = migration_plan.build_business_migration_plan("test-tenant", 2)
        self.assertEqual(plan["active_v2_collectors_with_unresolved_targets"], [1])
        self.assertIn("active_v2_target_inventory_incomplete", plan["issues"])
        self.assertNotIn("v2_process_hosts_outside_active_targets", plan)
        self.assertEqual(plan["v2_process_records"][0]["bk_host_id"], 10)

    def test_business_inventory_continues_when_a_collector_lacks_its_edge_kafka_cluster(
        self,
    ):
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
            patch(
                "apps.log_databus.handlers.storage.TransferApi.get_cluster_info",
                return_value=[],
            ),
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
            patch(
                f"{COMMAND_MODULE}.build_business_migration_plan",
                return_value={"mode": "read_only"},
            ) as plan,
        ):
            call_command(
                COMMAND,
                "--bk_tenant_id",
                "test-tenant",
                "--bk_biz_id",
                "2",
                stdout=output,
            )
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

    def test_full_cutover_requires_handoff_file_before_any_operation(self):
        with (
            patch(f"{COMMAND_MODULE}.Space.get_tenant_id", return_value="test-tenant"),
            patch(f"{COMMAND_MODULE}.execute_business_migration") as execute,
        ):
            with self.assertRaisesRegex(CommandError, "requires --state_handoff_file"):
                call_command(
                    COMMAND,
                    "--bk_tenant_id",
                    "test-tenant",
                    "--bk_biz_id",
                    "2",
                    "--confirm",
                )
        execute.assert_not_called()

    def test_confirm_dispatches_the_whole_business_and_supports_prepare_only(self):
        with (
            patch(f"{COMMAND_MODULE}.Space.get_tenant_id", return_value="test-tenant"),
            patch(f"{COMMAND_MODULE}.build_business_migration_plan") as preview,
            patch(
                f"{COMMAND_MODULE}.execute_business_migration",
                return_value={"completed": 1},
            ) as execute,
        ):
            out = StringIO()
            call_command(
                COMMAND,
                "--bk_tenant_id",
                "test-tenant",
                "--bk_biz_id",
                "2",
                "--confirm",
                "--prepare_only",
                "--host_batch_size",
                "5",
                stdout=out,
            )
        preview.assert_not_called()
        self.assertEqual(execute.call_args.args, ("test-tenant", 2))
        self.assertTrue(execute.call_args.kwargs["prepare_only"])
        self.assertEqual(execute.call_args.kwargs["batch_size"], 5)
        self.assertEqual(json.loads(out.getvalue()), {"completed": 1})


class BusinessCutoverTest(SimpleTestCase):
    def test_prepare_only_never_disables_a_subscription_or_stops_v2(self):
        with (
            patch.object(migration_execute, "get_client"),
            patch.object(
                migration_execute,
                "build_business_migration_plan",
                return_value={"collectors": [{"current_backend": "v2"}]},
            ),
            patch.object(
                migration_execute.NodeManV3Binding.objects,
                "get_or_create",
                return_value=(Mock(), True),
            ),
        ):
            executor = migration_execute.BusinessMigration("test-tenant", 2, 60, 5, Mock())
            item = {"hosts": {10}}
            with patch.multiple(
                executor,
                _load_items=Mock(return_value=[item]),
                _resume_workflows=Mock(),
                _prepare_hosts=Mock(),
                _prepare_policy=Mock(),
                _verify_configs=Mock(),
                _disable_subscription=Mock(),
                _host_batches=Mock(),
                _publish=Mock(),
            ):
                self.assertEqual(executor.run(prepare_only=True)["prepared"], 1)
                executor._verify_configs.assert_called_once_with([item])
                executor._disable_subscription.assert_not_called()
                executor._host_batches.assert_not_called()
                executor._publish.assert_not_called()

    def test_execution_excludes_completed_collectors_and_orders_shared_host_cutover(
        self,
    ):
        installed = {
            "current_backend": "v3",
            "collector_config_id": 6,
            "existing_deploy_policy_id": 71,
            "subscription_id": None,
        }
        v2_items = [
            {"current_backend": "v2", "collector_config_id": 7},
            {"current_backend": "v2", "collector_config_id": 8},
        ]
        plan = {
            "collectors": [installed, *v2_items],
            "v3_default_plugin_version": "1.0",
        }
        journal = Mock()
        journal.operations.order_by.return_value.values_list.return_value = [
            {"phase": "stop_v2", "workflow_id": "existing-stop", "succeeded_hosts": [10]},
            {"phase": "registry_handoff", "stop_workflows": {"10": "existing-stop"}},
            {"phase": "start_v3", "workflow_id": "existing-start", "succeeded_hosts": [10]},
        ]
        first = {
            "hosts": {10, 11},
            "collector": SimpleNamespace(collector_scenario_id="row"),
        }
        second = {
            "hosts": {10},
            "collector": SimpleNamespace(collector_scenario_id="row"),
        }
        refs = []
        with (
            patch.object(migration_execute, "get_client"),
            patch.object(
                migration_execute,
                "build_business_migration_plan",
                return_value=plan,
            ),
            patch.object(
                migration_execute.NodeManV3Binding.objects,
                "get_or_create",
                return_value=(journal, True),
            ),
        ):
            executor = migration_execute.BusinessMigration("test-tenant", 2, 60, 5, Mock())
            with patch.multiple(
                executor,
                _load_items=Mock(return_value=[first, second]),
                _resume_workflows=Mock(),
                _prepare_hosts=Mock(),
                _prepare_policy=Mock(),
                _verify_configs=Mock(side_effect=lambda items: refs.append("verify_configs")),
                _verify_inventory=Mock(),
                _disable_subscription=Mock(side_effect=lambda item: refs.append("disable")),
                _processes=Mock(
                    side_effect=[
                        {10: "stopped", 11: "running"},
                        {10: "running", 11: "stopped"},
                    ]
                ),
                _stop_workflow_ids=Mock(return_value={10: "existing-stop"}),
                _verify_registry_handoff=Mock(side_effect=lambda *args: refs.append("handoff")),
                _host_batches=Mock(side_effect=lambda journal, phase, submit, hosts: refs.append((phase, hosts))),
                _require_process_state=Mock(side_effect=lambda fetch, hosts, states, phase: refs.append(phase)),
                _publish=Mock(side_effect=lambda item: refs.append("publish")),
            ):
                result = executor.run(prepare_only=False)
                executor._load_items.assert_called_once_with(plan, v2_items)
                self.assertEqual(
                    result,
                    {"mode": "execute", "completed": 2, "skipped": 1, "hosts": 2},
                )
        self.assertEqual(
            refs,
            [
                "verify_configs",
                "disable",
                "disable",
                ("stop_v2", {11}),
                "V2 stop",
                "handoff",
                ("start_v3", {11}),
                "V3 start",
                "V2 final verification",
                "verify_configs",
                "publish",
                "publish",
            ],
        )

    def test_failed_v2_readback_blocks_v3_start_and_publication(self):
        with (
            patch.object(migration_execute, "get_client"),
            patch.object(
                migration_execute,
                "build_business_migration_plan",
                return_value={"collectors": [{"current_backend": "v2"}]},
            ),
            patch.object(
                migration_execute.NodeManV3Binding.objects,
                "get_or_create",
                return_value=(Mock(), True),
            ),
        ):
            executor = migration_execute.BusinessMigration("test-tenant", 2, 60, 5, Mock())
            with patch.multiple(
                executor,
                _load_items=Mock(
                    return_value=[
                        {
                            "hosts": {10},
                            "collector": SimpleNamespace(collector_scenario_id="row"),
                        }
                    ]
                ),
                _resume_workflows=Mock(),
                _prepare_hosts=Mock(),
                _prepare_policy=Mock(),
                _verify_configs=Mock(),
                _verify_inventory=Mock(),
                _disable_subscription=Mock(),
                _processes=Mock(return_value={10: "running"}),
                _stop_workflow_ids=Mock(return_value={}),
                _host_batches=Mock(),
                _require_process_state=Mock(side_effect=CommandError("V2 not stopped")),
                _publish=Mock(),
            ):
                with self.assertRaisesRegex(CommandError, "V2 not stopped"):
                    executor.run(prepare_only=False)
                self.assertEqual(
                    [call.args[1] for call in executor._host_batches.call_args_list],
                    ["stop_v2"],
                )
                executor._publish.assert_not_called()

    def test_resume_waits_for_saved_workflow_and_does_not_resubmit(self):
        with patch.object(migration_execute, "get_client"):
            executor = migration_execute.BusinessMigration("test-tenant", 2, 60, 5, Mock())
        journal, operation = Mock(), Mock()
        operation.request_summary = {"phase": "stop_v2", "hosts": [10]}
        operation.status = "running"
        operation.workflows.first.return_value.workflow_id = "stop-test-workflow"
        journal.operations.filter.return_value.order_by.return_value = [operation]
        with patch.object(executor, "_wait_host_workflow") as wait:
            executor._resume_workflows(journal)
        wait.assert_called_once_with(operation, "stop-test-workflow")

    def test_config_presence_is_insufficient_if_context_differs(self):
        with patch.object(migration_execute, "get_client"):
            executor = migration_execute.BusinessMigration("test-tenant", 2, 60, 5, Mock())
        item = {
            "binding": SimpleNamespace(deploy_policy_id=7, collector_config_id=2),
            "hosts": {10},
            "staged": {
                "specs": [
                    {
                        "param": {
                            "custom_config_context": {"dataid": 4},
                            "config_files_detail": [{"template_name": "collector.conf"}],
                        }
                    }
                ]
            },
        }
        executor.client.list_config_files.return_value = {
            "items": [
                {
                    "name": "collector_deploy_7.conf",
                    "md5": "recorded-md5",
                    "template_name": "collector.conf",
                    "custom_config_context": {"dataid": 5},
                }
            ]
        }
        with self.assertRaisesRegex(CommandError, "V3 configuration not verified"):
            executor._config_matches(item)
        executor.client.list_config_files.return_value["items"][0]["custom_config_context"] = {"dataid": 4}
        self.assertTrue(executor._config_matches(item))
        self.assertEqual(item["verified"], [(10, "collector_deploy_7.conf", "recorded-md5")])

        rows = executor.client.list_config_files.return_value["items"]
        legacy = rows[0]
        actual = {**legacy, "name": "collector_deploy_7_host_10.conf", "bk_host_id": 10}
        rows[:] = [
            {**actual, "name": "collector_deploy_7_host_11.conf"},
            {**actual, "name": "collector_deploy_8_host_10.conf"},
        ]
        self.assertFalse(executor._config_matches(item, strict=False))
        rows.append({**actual, "bk_host_id": 11})
        self.assertFalse(executor._config_matches(item, strict=False))
        rows[-1] = actual
        self.assertTrue(executor._config_matches(item))
        self.assertEqual(item["verified"], [(10, "collector_deploy_7.conf", "recorded-md5")])
        rows.append(legacy)
        with self.assertRaisesRegex(CommandError, "Ambiguous"):
            executor._config_matches(item, strict=False)


class MigrationSafetyTest(TestCase):
    def setUp(self):
        self.api = Mock(tenant_id="test-tenant")
        for target in ("migration_plan", "migration_execute", "reconciler"):
            client = patch(f"apps.log_databus.nodeman_v3.{target}.get_client", return_value=self.api)
            client.start()
            self.addCleanup(client.stop)
        self.executor = migration_execute.BusinessMigration("test-tenant", 2, 60, 5, Mock())
        self.api.list_deploy_policy_workflows.return_value = {
            "items": [{"workflow_id": "cleanup", "status": "success"}]
        }
        self.api.execute_deploy_policy.return_value = {"workflow_id": "cleanup"}

    @staticmethod
    def binding(collector_id, policy_id, tenant="test-tenant", resource_type=migration_execute.MIGRATION_RESOURCE):
        return migration_execute.NodeManV3Binding.objects.create(
            bk_tenant_id=tenant,
            bk_biz_id=2,
            collector_config_id=collector_id,
            resource_type=resource_type,
            resource_key=f"collector_config:{collector_id}",
            deploy_policy_id=policy_id,
            generation=1,
            desired_scopes=migration_execute.build_scopes(2, "INSTANCE", [{"bk_host_id": 10}]),
        )

    def inactive_collector(self):
        config = migration_plan.CollectorConfig.objects.create(
            **vars(collector(is_active=False)), collector_config_name="example"
        )
        binding = self.binding(config.pk, 71)
        self.api.list_v2_processes.return_value = self.api.list_processes.return_value = {"items": [], "total": 0}
        self.api.list_release_plugin_brief.return_value = {"items": [{"version": "1.0.0"}]}
        source = patch.object(
            migration_plan.NodeApi, "get_subscription_info", return_value=[subscription(enabled=False)]
        )
        source.start()
        self.addCleanup(source.stop)
        return config, binding

    def test_failed_deactivation_then_deletion_retries_cleanup_on_original_hosts(self):
        config, binding = self.inactive_collector()
        original = binding.desired_scopes
        self.api.update_deploy_policy.side_effect = [NodeManV3UnknownResultError(), None, None]
        with self.assertRaises(NodeManV3UnknownResultError):
            self.executor.run(True)
        binding.refresh_from_db()
        self.assertTrue(binding.is_enabled)
        self.assertEqual(binding.desired_scopes, original)

        config.is_deleted = True
        config.save()
        plan = migration_plan.build_business_migration_plan("test-tenant", 2)
        self.assertEqual(plan["stale_prepared_collector_ids"], [config.pk])
        self.api.list_config_files.side_effect = [{"items": [{"set": "deploy_policy_71"}]}, {"items": []}]
        with self.assertRaisesRegex(CommandError, "Cannot verify removal"):
            self.executor.run(False)
        binding.refresh_from_db()
        self.assertEqual(binding.desired_scopes, original)
        self.executor.run(False)
        self.executor.run(False)
        binding.refresh_from_db()
        self.assertFalse(binding.is_enabled)
        self.assertEqual(binding.desired_scopes, [])
        self.assertEqual(self.api.list_config_files.call_count, 2)
        self.api.list_config_files.assert_called_with(10, LogPluginInfo.NAME)
        self.assertEqual(self.api.update_deploy_policy.call_count, 3)

    def test_inactive_collector_verifies_removal_before_publish_and_reuses_cleanup(self):
        config, binding = self.inactive_collector()
        self.api.list_config_files.side_effect = [{"items": [{"set": "deploy_policy_71"}]}, {"items": []}]
        with self.assertRaisesRegex(CommandError, "Cannot verify removal"):
            self.executor.run(False)
        config.refresh_from_db()
        self.assertTrue(config.subscription_id)
        self.executor.run(True)
        self.assertEqual(self.executor.run(False)["completed"], 1)
        binding.refresh_from_db()
        self.assertFalse(binding.is_enabled)
        self.assertEqual(binding.desired_scopes, [])
        self.assertEqual(binding.resource_type, migration_execute.RESOURCE_TYPE_COLLECTOR_CONFIG)
        self.assertEqual(self.api.execute_deploy_policy.call_count, 2)
        self.api.start_plugin.assert_not_called()

    def test_legacy_failed_cleanup_with_lost_hosts_blocks_but_verified_empty_scope_does_not(self):
        for collector_id, status in [(7, "failed"), (8, "success")]:
            binding = self.binding(collector_id, collector_id * 10)
            binding.operations.create(
                operation_type="reconcile",
                generation=1,
                status="success",
                request_summary={"scope_types": ["instance"]},
            )
            binding.is_enabled = False
            binding.desired_scopes = []
            binding.generation = 2
            binding.save()
            binding.operations.create(
                operation_type="reconcile", generation=2, status=status, request_summary={"scope_types": []}
            )
        plan = migration_plan.build_business_migration_plan("test-tenant", 2)
        self.assertEqual(plan["missing_cleanup_snapshot_ids"], [7])
        with self.assertRaisesRegex(CommandError, "missing original hosts"):
            self.executor.run(False)
        self.api.update_deploy_policy.assert_not_called()

    def test_cleanup_last_deleted_collector_is_scoped_and_idempotent(self):
        stale = self.binding(7, 71)
        other = self.binding(8, 81, tenant="other")
        self.api.list_config_files.return_value = {"items": [{"set": "deploy_policy_81"}]}
        plan = migration_plan.build_business_migration_plan("test-tenant", 2)
        self.assertEqual(plan["stale_prepared_collector_ids"], [7])
        self.api.update_deploy_policy.assert_not_called()
        self.executor.run(True)
        self.executor.run(False)
        stale.refresh_from_db()
        other.refresh_from_db()
        self.assertFalse(stale.is_enabled)
        self.assertEqual(stale.desired_scopes, [])
        self.assertTrue(other.is_enabled)
        self.api.execute_deploy_policy.assert_called_once_with(71)
        self.api.list_config_files.assert_called_once_with(10, LogPluginInfo.NAME)
        update = self.api.update_deploy_policy.call_args.args[0]
        self.assertEqual(update["fields"], {"scopes": True, "specs": False})
        self.assertEqual(update["deploy_policies"][0]["scopes"], [])

    def test_cleanup_must_be_verified_before_shared_host_cutover(self):
        stale = self.binding(7, 71)
        plan = {"collectors": [{"current_backend": "v2"}], "stale_prepared_collector_ids": [7]}
        with (
            patch.object(migration_execute, "build_business_migration_plan", return_value=plan),
            patch.object(self.executor, "_load_items", return_value=[{"hosts": {10}}]),
            patch.object(self.executor, "_prepare_hosts") as prepare,
        ):
            for files in (
                {},
                {"items": [{"set": "deploy_policy_71"}]},
                {"items": [{"template_name": "example.conf", "name": "example_deploy_71_host_10.conf"}]},
            ):
                self.api.list_config_files.return_value = files
                with self.assertRaisesRegex(CommandError, "Cannot verify removal"):
                    self.executor.run(False)
                stale.refresh_from_db()
                self.assertTrue(stale.is_enabled)
                self.assertTrue(stale.desired_scopes)
            prepare.assert_not_called()
        self.api.list_config_files.return_value = {"items": []}
        self.executor.run(False)
        stale.refresh_from_db()
        self.assertFalse(stale.is_enabled)

    def test_inflight_cleanup_is_awaited_without_a_second_dispatch(self):
        stale = self.binding(7, 71)
        operation = stale.operations.create(operation_type="remove", status="running")
        operation.workflows.create(parent_workflow_id="cleanup")
        self.api.list_config_files.return_value = {"items": [{"name": "example_deploy_710.conf"}]}
        self.executor.run(False)
        stale.refresh_from_db()
        self.assertFalse(stale.is_enabled)
        self.api.list_deploy_policy_workflows.assert_called_once()
        self.api.update_deploy_policy.assert_not_called()
        self.api.execute_deploy_policy.assert_not_called()

    def test_resumed_running_host_can_only_reuse_the_verified_staged_policy(self):
        config = collector()
        policy = migration_execute.MigrationPolicy(config)
        binding = self.binding(1, 71)
        payload = {"scopes": binding.desired_scopes, "specs": []}
        binding.policy_fingerprint = migration_execute.calculate_fingerprint(payload)
        binding.save()
        operation = binding.operations.create(
            operation_type="reconcile",
            generation=1,
            status="success",
            request_summary={"fingerprint": binding.policy_fingerprint},
        )
        operation.workflows.create(parent_workflow_id="prepared")
        item = {
            "policy": policy,
            "collector": config,
            "staged": payload,
            "hosts": {10},
            "entry": {"v2_subscription_enabled": False},
        }
        self.executor.resumed_hosts = {10}
        with self.assertRaisesRegex(CommandError, "Cannot stage a new subscription"):
            self.executor._prepare_policy(item)
        binding.operations.create(
            operation_type="reconcile",
            status="success",
            request_summary={"phase": "disable_v2", "subscription_id": config.subscription_id},
        )
        with patch.object(self.executor, "_config_matches", side_effect=[True, False]):
            self.executor._prepare_policy(item)
            self.assertEqual(item["workflow_id"], "prepared")
            with self.assertRaisesRegex(CommandError, "Cannot restage"):
                self.executor._prepare_policy(item)
        self.api.execute_deploy_policy.assert_not_called()

    def test_stale_policy_shared_with_formal_binding_is_not_cleared(self):
        self.binding(7, 71)
        self.binding(8, 71, resource_type=migration_execute.RESOURCE_TYPE_COLLECTOR_CONFIG)
        self.api.list_v2_processes.return_value = self.api.list_processes.return_value = {"items": [], "total": 0}
        with self.assertRaisesRegex(CommandError, "conflicts with a V3 binding"):
            self.executor.run(True)
        self.api.update_deploy_policy.assert_not_called()

    def test_conflicted_v3_binding_blocks_even_if_no_v2_collectors_are_pending(self):
        binding = self.binding(1, 71, resource_type=migration_execute.RESOURCE_TYPE_COLLECTOR_CONFIG)
        for tenant, policy, source, failed, reason in [
            ("other", 71, subscription(enabled=False), False, "tenant_differs"),
            ("test-tenant", None, subscription(enabled=False), False, "missing_policy"),
            ("test-tenant", 71, subscription(), False, "still_enabled"),
            ("test-tenant", 71, None, True, "query_failed"),
            ("test-tenant", 71, None, False, "not_returned"),
            ("test-tenant", 71, subscription(enabled=None), False, "unknown_state"),
        ]:
            binding.bk_tenant_id, binding.deploy_policy_id = tenant, policy
            entry = migration_plan._collector_plan("test-tenant", collector(), binding, source, failed)
            for entries in ([entry], [entry, {"current_backend": "v2"}]):
                with (
                    patch.object(
                        migration_execute, "build_business_migration_plan", return_value={"collectors": entries}
                    ),
                    self.assertRaisesRegex(CommandError, reason),
                ):
                    self.executor.run(False)

    def test_duplicate_tenant_binding_cannot_be_hidden_by_query_order(self):
        migration_plan.CollectorConfig.objects.create(
            **vars(collector(subscription_id=None)), collector_config_name="example"
        )
        self.api.list_v2_processes.return_value = self.api.list_processes.return_value = {"items": [], "total": 0}
        self.binding(1, 42, tenant="other", resource_type=migration_execute.RESOURCE_TYPE_COLLECTOR_CONFIG)
        self.binding(1, 71, resource_type=migration_execute.RESOURCE_TYPE_COLLECTOR_CONFIG)
        with self.assertRaisesRegex(CommandError, "v3_binding_ambiguous"):
            self.executor.run(False)

    def test_running_v3_without_migration_history_blocks_preparation(self):
        migration_plan.CollectorConfig.objects.create(**vars(collector()), collector_config_name="example")
        for fetch, status in [(self.api.list_v2_processes, "stopped"), (self.api.list_processes, "running")]:
            fetch.return_value = {
                "total": 2,
                "items": [
                    {
                        "bk_host_id": host,
                        "bk_biz_id": 2,
                        "plugin_name": LogPluginInfo.NAME,
                        "process_info": {"status": status},
                    }
                    for host in [10, 11]
                ],
            }
        self.api.list_release_plugin_brief.return_value = {"items": [{"version": "1.0.0"}]}
        with patch.object(migration_plan.NodeApi, "get_subscription_info", return_value=[subscription()]):
            with self.assertRaisesRegex(CommandError, "Unverified running V3"):
                self.executor.run(True)
        self.api.create_deploy_policy.assert_not_called()
        self.api.execute_deploy_policy.assert_not_called()
        self.api.install_plugin_no_start.assert_not_called()

    def test_resume_requires_start_after_latest_stop_and_handoff_per_host(self):
        journal = self.binding(7, 71)

        def record(phase, **summary):
            journal.operations.create(operation_type="reconcile", request_summary={"phase": phase, **summary})

        def verify():
            return self.executor._verified_running_hosts(journal, {10}, {10: "running"})

        record("stop_v2", workflow_id="stop", succeeded_hosts=[10, 11])
        record("registry_handoff", stop_workflows={"10": "stop", "11": "stop"})
        with self.assertRaisesRegex(CommandError, "Unverified"):
            verify()
        record("start_v3", workflow_id="start", succeeded_hosts=[10])
        self.assertEqual(verify(), {10})
        with self.assertRaisesRegex(CommandError, "Unverified"):
            self.executor._verified_running_hosts(journal, {11}, {11: "running"})
        record("stop_v2", workflow_id="new-stop", succeeded_hosts=[10])
        record("registry_handoff", stop_workflows={"10": "stop"})
        record("start_v3", workflow_id="new-start", succeeded_hosts=[10])
        with self.assertRaisesRegex(CommandError, "Unverified"):
            verify()


class MigrationPublicationTest(TestCase):
    def test_handoff_writes_v3_binding_and_preserves_data_id_and_config(self):
        config = migration_execute.CollectorConfig.objects.create(
            bk_biz_id=2,
            collector_config_name="test collector",
            collector_scenario_id="row",
            bk_data_id=15,
            subscription_id=22,
            target_nodes=[{"bk_host_id": 41}],
            params={"tail_files": True},
        )
        binding = migration_execute.MigrationPolicy(config).get_or_create_binding()
        binding.deploy_policy_id = 7
        binding.generation = 1
        binding.save()
        self.assertEqual(binding.resource_type, migration_execute.MIGRATION_RESOURCE)
        payload = {
            "scopes": [{"type": "instance"}],
            "specs": [{"param": {"config_files_detail": [{"template_name": "collector.conf"}]}}],
        }
        with patch.object(migration_execute, "get_client"):
            executor = migration_execute.BusinessMigration("test-tenant", 2, 60, 5, Mock())
            executor._publish(
                {
                    "collector": config,
                    "binding": binding,
                    "desired": payload,
                    "staged": payload,
                    "workflow_id": "prepare-test-workflow",
                    "verified": [(41, "collector_deploy_7.conf", "test-md5")],
                }
            )
            config.refresh_from_db()
            binding.refresh_from_db()
            self.assertIsNone(config.subscription_id)
            self.assertEqual(config.bk_data_id, 15)
            self.assertEqual(config.params, {"tail_files": True})
            self.assertEqual(config.task_id_list, ["prepare-test-workflow"])
            self.assertEqual(binding.resource_type, migration_execute.RESOURCE_TYPE_COLLECTOR_CONFIG)
            self.assertEqual(binding.targets.get().applied_md5, "test-md5")

            with patch.object(
                migration_execute,
                "build_business_migration_plan",
                return_value={
                    "collectors": [
                        {
                            "current_backend": "v3",
                            "collector_config_id": config.pk,
                            "existing_deploy_policy_id": binding.deploy_policy_id,
                            "subscription_id": None,
                        }
                    ],
                    "issues": ["v2_process_inventory_unavailable"],
                },
            ):
                self.assertEqual(executor.run(False)["skipped"], 1)
                self.assertEqual(migration_execute.NodeManV3Binding.objects.count(), 1)

    def test_preparation_resumes_saved_policy_workflow_instead_of_dispatching_again(
        self,
    ):
        config = migration_execute.CollectorConfig.objects.create(
            bk_biz_id=2,
            collector_config_name="test collector",
            collector_scenario_id="row",
            bk_data_id=15,
            subscription_id=22,
        )
        policy = migration_execute.MigrationPolicy(config)
        saved_binding = policy.get_or_create_binding()
        payload = {"scopes": [], "specs": []}
        fingerprint = migration_execute.calculate_fingerprint(payload)
        saved_binding.deploy_policy_id = 7
        saved_binding.generation = 1
        saved_binding.policy_fingerprint = fingerprint
        saved_binding.save()
        operation = saved_binding.operations.create(
            operation_type="reconcile",
            generation=1,
            status="running",
            request_summary={"fingerprint": fingerprint},
        )
        operation.workflows.create(parent_workflow_id="previous-test-workflow")

        def acknowledge(saved_operation):
            self.assertEqual(saved_operation.pk, operation.pk)
            saved_operation.status = "success"

        with patch.object(migration_execute, "get_client"):
            executor = migration_execute.BusinessMigration("test-tenant", 2, 60, 5, Mock())
            with (
                patch.object(executor, "_wait_policy", side_effect=acknowledge),
                patch.object(policy, "dispatch") as dispatch,
            ):
                item = {"policy": policy, "staged": payload, "hosts": set()}
                executor._prepare_policy(item)
                dispatch.assert_not_called()
                self.assertEqual(item["workflow_id"], "previous-test-workflow")


class CutoverResumptionTest(SimpleTestCase):
    def setUp(self):
        with patch.object(migration_execute, "get_client"):
            self.executor = migration_execute.BusinessMigration("test-tenant", 2, 60, 5, Mock())

    def test_v2_disable_and_readback_use_tenant_backend_identity_without_a_web_request(self):
        binding = Mock()
        binding.operations.filter.return_value.order_by.return_value.first.return_value = Mock()
        item = {
            "collector": SimpleNamespace(subscription_id=5),
            "binding": binding,
            "entry": {"v2_subscription_enabled": True},
        }
        with (
            patch.object(migration_execute.NodeApi, "switch_subscription") as switch,
            patch.object(
                migration_plan.NodeApi, "get_subscription_info", return_value=[{"id": 5, "enable": False}]
            ) as read,
        ):
            self.executor._disable_subscription(item)
        for request in (switch, read):
            self.assertIs(request.call_args.args[0]["no_request"], True)
            self.assertEqual(request.call_args.kwargs["bk_tenant_id"], "test-tenant")
            self.assertIs(request.call_args.kwargs["request_cookies"], False)

    def test_stopped_v2_requires_matching_per_host_receipt_before_start(self):
        journal = Mock()
        digest = "a" * 64
        with (
            patch.object(self.executor, "_stop_workflow_ids", return_value={10: "stop-10"}),
            patch.object(self.executor, "_registered_handoffs", return_value={}),
        ):
            with self.assertRaisesRegex(CommandError, "V2 is stopped"):
                self.executor._verify_registry_handoff(journal, {10}, set())
            self.executor.handoff = {
                "10": {
                    "stop_workflow_id": "stop-10",
                    "artifacts": {
                        "registry": {"source_sha256": digest, "target_sha256": digest},
                    },
                }
            }
            with self.assertRaisesRegex(CommandError, "V2 is stopped"):
                self.executor._verify_registry_handoff(journal, {10}, {10})
            journal.operations.create.assert_not_called()
            self.executor._verify_registry_handoff(journal, {10}, set())
        self.assertEqual(
            journal.operations.create.call_args.kwargs["request_summary"]["stop_workflows"],
            {"10": "stop-10"},
        )

    def test_prepare_retries_init_only_for_own_terminal_failed_install(self):
        with (
            patch.object(self.executor, "_processes", return_value={10: "init", 11: "stopped"}),
            patch.object(self.executor, "_failed_install_hosts", return_value={10}),
            patch.object(self.executor, "_host_batches") as submit,
            patch.object(self.executor, "_require_process_state"),
        ):
            self.executor._prepare_hosts(Mock(), {10, 11}, "1.0.0")
        self.assertEqual(submit.call_args.args[1], "install_no_start")
        self.assertEqual(submit.call_args.args[3], {10})

    def test_gateway_rejection_is_definitely_unsubmitted_but_timeout_is_unknown(self):
        for http_status, status in ((403, "failed"), (None, "unknown")):
            with self.subTest(http_status=http_status):
                journal = Mock()
                rejected = journal.operations.create.return_value
                rejected.request_summary = {}

                def submit(*args):
                    cause = ApiRequestError()
                    cause.http_status = http_status
                    raise NodeManV3UnknownResultError("request failed") from cause

                with self.assertRaisesRegex(CommandError, "submission failed"):
                    self.executor._host_batches(journal, "start_v3", submit, {10})
                self.assertEqual(rejected.status, status)

    def test_resume_marks_pre_dispatch_checkpoint_retryable_without_querying_node_man(
        self,
    ):
        journal, operation = Mock(), Mock(status="pending")
        journal.operations.filter.return_value.order_by.return_value = [operation]
        with patch.object(self.executor, "_find_unrecorded_workflow") as find:
            self.executor._resume_workflows(journal)
        find.assert_not_called()
        self.assertEqual(operation.status, "failed")

    def test_resume_links_lost_workflow_id_and_never_resubmits(self):
        journal, operation = Mock(), Mock(status="dispatching")
        operation.workflows.first.return_value = None
        operation.request_summary = {"phase": "start_v3", "hosts": [10]}
        journal.operations.filter.return_value.order_by.return_value = [operation]
        with (
            patch.object(
                self.executor,
                "_find_unrecorded_workflow",
                return_value="already-submitted",
            ),
            patch.object(self.executor, "_record_workflow") as record,
            patch.object(self.executor, "_wait_host_workflow") as wait,
        ):
            self.executor._resume_workflows(journal)
        record.assert_called_once_with(operation, "already-submitted")
        wait.assert_called_once_with(operation, "already-submitted")

    def test_workflow_discovery_matches_hosts_plugin_and_submitted_version(self):
        stamp = int(migration_execute.timezone.now().timestamp()) - 180
        operation = Mock()
        operation.request_summary = {
            "phase": "install_no_start",
            "hosts": [10],
            "version": "1.0.0",
            "submitted_at": stamp,
        }
        self.executor.client.list_workflows.return_value = {
            "items": [
                {"workflow_id": "different-host", "bk_host_id": [11]},
                {"workflow_id": "different-version", "bk_host_id": [10]},
                {"workflow_id": "submitted", "bk_host_id": [10]},
            ],
            "total": 3,
        }
        rows = [
            {
                "plugin_deployment_info": {
                    "bk_biz_id": 2,
                    "bk_host_id": 10,
                    "plugin_name": "bkunifylogbeat",
                }
            }
        ]
        with (
            patch.object(migration_execute, "get_backend_username", return_value="test-user"),
            patch.object(
                self.executor,
                "_host_operations",
                side_effect=[
                    [
                        {
                            "plugin_deployment_info": {
                                **rows[0]["plugin_deployment_info"],
                                "plugin_version": version,
                            }
                        }
                    ]
                    for version in ("0.9.0", "1.0.0")
                ],
            ),
        ):
            self.assertEqual(self.executor._find_unrecorded_workflow(operation), "submitted")
        request = self.executor.client.list_workflows.call_args.args[0]
        self.assertEqual(request["exact_include_conditions"]["operator"], ["test-user"])
        self.assertEqual(request["operate_time_range"]["start_timestamp_sec"], stamp - 1)

    def test_unknown_without_candidate_requires_operator_confirmation_for_that_operation(
        self,
    ):
        journal, operation = Mock(), Mock(pk="lost-op", status="unknown")
        operation.workflows.first.return_value = None
        operation.request_summary = {"phase": "start_v3", "hosts": [10]}
        journal.operations.filter.return_value.order_by.return_value = [operation]
        with patch.object(self.executor, "_find_unrecorded_workflow", return_value=""):
            with self.assertRaisesRegex(CommandError, "--retry_unsubmitted"):
                self.executor._resume_workflows(journal)
            operation.save.assert_not_called()
            self.executor.retry_unsubmitted.add("lost-op")
            self.executor._resume_workflows(journal)
        self.assertEqual(operation.status, "failed")

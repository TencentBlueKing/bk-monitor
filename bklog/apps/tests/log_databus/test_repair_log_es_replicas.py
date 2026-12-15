from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock, mock_open, patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings

from apps.log_databus.management.commands import repair_log_es_replicas as repair


@override_settings(BK_APP_TENANT_ID="sample", BLUEKING_BK_BIZ_ID=101, APP_CODE="unit")
class RepairReplicaTests(SimpleTestCase):
    def mock(self, obj, name):
        patcher = patch.object(obj, name)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def setUp(self):
        self.out = StringIO()
        self.item = SimpleNamespace(
            pk=11,
            bk_biz_id=101,
            bk_app_code="unit",
            collector_config_name_en="sample",
            collector_scenario_id=repair.CollectorScenarioEnum.CUSTOM.value,
            get_bk_biz_id=lambda: 101,
            bk_data_id=repair.BUILT_IN_MIN_DATAID,
            is_active=True,
            storage_replies=1,
            index_set_id=13,
            etl_processor=repair.ETLProcessorChoices.TRANSFER.value,
            storage_cluster_type=repair.STORAGE_CLUSTER_TYPE,
            table_id="sample.logs",
            refresh_from_db=Mock(),
        )
        self.mock(repair, "get_scope").return_value = [self.item.pk]
        self.mock(repair, "get_request_for_collector")
        self.mock(repair, "temporary_request").return_value = nullcontext()
        self.mock(repair.transaction, "atomic").return_value = nullcontext()
        self.mock(repair, "builtin_collectors").return_value = {self.item.bk_data_id: "sample"}
        self.objects = self.mock(repair.CollectorConfig, "objects")
        self.objects.select_for_update.return_value = self.objects
        self.objects.get.return_value = self.item
        self.local = self.objects.filter.return_value.update
        self.local.side_effect = lambda storage_replies: setattr(self.item, "storage_replies", storage_replies)
        self.binding = self.mock(repair.LogIndexSet, "objects").filter.return_value.exists
        self.binding.return_value = True
        self.mock(repair.TransferApi, "get_result_table").return_value = {
            "table_id": self.item.table_id,
            "bk_data_id": self.item.bk_data_id,
            "is_enable": True,
            "default_storage": repair.STORAGE_CLUSTER_TYPE,
        }
        self.storage = {
            "cluster_config": {
                "cluster_id": 17,
                "is_default_cluster": True,
                "domain_name": "test.invalid",
                "port": 9200,
                "schema": "http",
            },
            "storage_config": {
                "retention": 9,
                "index_settings": {"number_of_replicas": 1, "number_of_shards": 1, "analysis": {}},
            },
        }
        self.read = self.mock(repair.TransferApi, "get_result_table_storage")
        self.read.side_effect = lambda params: {self.item.table_id: deepcopy(self.storage)}
        self.save = self.mock(repair, "modify_result_table_sync")
        self.save.side_effect = lambda params: self.storage["storage_config"].update(params["default_storage_config"])
        self.name = "v2_sample_logs_20300101_0"
        self.row = {"index": self.name, "uuid": "synthetic", "health": "yellow", "pri": "1", "rep": "1"}
        self.indices = self.mock(repair.StorageHandler, "get_result_table_indices")
        self.indices.side_effect = lambda table_id: [self.row.copy()]
        self.client = self.mock(repair, "client_for").return_value
        self.nodes = 1
        self.client.cluster.health.side_effect = self.health
        self.client.cluster.allocation_explain.return_value = {
            "index": self.name,
            "shard": 0,
            "primary": False,
            "current_state": "unassigned",
            "can_allocate": "no",
            "unassigned_info": {"reason": "INDEX_CREATED"},
            "node_allocation_decisions": [
                {"node_decision": "no", "deciders": [{"decision": "NO", "decider": "same_shard"}]}
            ],
        }
        self.client.indices.get_settings.side_effect = lambda index: {
            self.name: {
                "settings": {
                    "index": {"uuid": "synthetic", "number_of_replicas": self.row["rep"], "number_of_shards": "1"}
                }
            }
        }
        self.put = self.client.indices.put_settings
        self.put.side_effect = self.set_green

    def set_green(self, **kwargs):
        self.row.update(health="green", rep="0")
        return {"acknowledged": True}

    def health(self, **kwargs):
        return {
            "timed_out": False,
            "number_of_data_nodes": self.nodes,
            "status": self.row["health"],
            "indices": {
                self.name: {
                    "status": self.row["health"],
                    "number_of_replicas": int(self.row["rep"]),
                    "number_of_shards": 1,
                    "shards": {"0": {"primary_active": True, "unassigned_shards": 1}},
                }
            },
        }

    def run_command(self, *args):
        call_command("repair_log_es_replicas", "--bk_tenant_id", "sample", *args, stdout=self.out)
        return self.out.getvalue()

    def apply(self):
        return self.run_command("--all", "--builtin-only", "--builtin-es-cluster-id", "17", "--confirm")

    def assert_no_writes(self):
        self.put.assert_not_called()
        self.save.assert_not_called()
        self.local.assert_not_called()

    def test_preview_reads_all_managed_indices(self):
        self.indices.side_effect = None
        self.indices.return_value = [
            dict(self.row, index="v2_sample_logs_20300102_0", health="green", rep="0"),
            self.row,
        ]
        output = self.run_command("--all")
        self.assertIn("WOULD_REPAIR", output)
        self.assertIn(self.name, output)
        self.assert_no_writes()

    def test_repair_then_repeat(self):
        self.assertIn("REPAIRED", self.apply())
        self.assertIn("OK=1", self.apply())
        self.put.assert_called_once_with(index=self.name, body={"index": {"number_of_replicas": 0}})
        self.save.assert_called_once_with(
            {
                "table_id": self.item.table_id,
                "bk_biz_id": 101,
                "default_storage": repair.STORAGE_CLUSTER_TYPE,
                "default_storage_config": {
                    "index_settings": {"number_of_shards": 1, "analysis": {}, "number_of_replicas": 0}
                },
            }
        )
        self.local.assert_called_once_with(storage_replies=0)

    def test_config_only(self):
        self.set_green()
        self.assertIn("REPAIRED", self.apply())
        self.put.assert_not_called()
        self.save.assert_called_once()

    def test_physical_only(self):
        self.storage["storage_config"]["index_settings"]["number_of_replicas"] = 0
        self.item.storage_replies = 0
        self.assertIn("REPAIRED", self.apply())
        self.save.assert_not_called()
        self.local.assert_not_called()

    def test_unknown_collector_requires_explicit_business_and_id(self):
        self.item.collector_config_name_en = "custom"
        self.assertIn("REVIEW", self.run_command("--all"))
        self.assertIn("SKIP", self.apply())
        self.assert_no_writes()
        self.assertIn(
            "REPAIRED",
            self.run_command(
                "--bk_biz_id", "101", "--collector_config_ids", "11", "--builtin-es-cluster-id", "17", "--confirm"
            ),
        )

    def test_unbounded_writes_rejected(self):
        for args in (
            ["--all", "--confirm", "--builtin-es-cluster-id", "17"],
            ["--all", "--builtin-only", "--confirm"],
            ["--all", "--collector_config_ids", "11", "--confirm"],
        ):
            with self.assertRaises(CommandError):
                self.run_command(*args)
        self.assert_no_writes()

    def test_nodes_and_cluster_identity(self):
        self.nodes = 2
        with self.assertRaises(CommandError):
            self.apply()
        self.nodes = 1
        self.storage["cluster_config"]["is_default_cluster"] = False
        with self.assertRaises(CommandError):
            self.apply()
        self.storage["cluster_config"].update(is_default_cluster=True, cluster_id=99)
        with self.assertRaises(CommandError):
            self.apply()
        self.assert_no_writes()

    def test_mixed_causes_and_departed_node(self):
        explain = self.client.cluster.allocation_explain.return_value
        deciders = explain["node_allocation_decisions"][0]["deciders"]
        deciders.append({"decision": "NO", "decider": "disk_threshold"})
        with self.assertRaises(CommandError):
            self.apply()
        deciders.pop()
        explain["unassigned_info"]["reason"] = "NODE_LEFT"
        with self.assertRaises(CommandError):
            self.apply()
        self.assert_no_writes()

    def test_refuse_unsafe_indices_before_any_write(self):
        self.indices.side_effect = None
        for invalid in ({"index": "*"}, {"index": "other_20300101_0"}, {"health": "red"}, {"uuid": "replaced"}):
            self.indices.return_value = [self.row, dict(self.row, **invalid)]
            with self.assertRaises(CommandError):
                self.apply()
        self.assert_no_writes()

    def test_binding_mismatch(self):
        self.binding.return_value = False
        with self.assertRaises(CommandError):
            self.apply()
        self.assert_no_writes()

    def test_no_metadata_write_if_es_not_green(self):
        self.put.side_effect = None
        self.put.return_value = {"acknowledged": True}
        with self.assertRaises(CommandError):
            self.apply()
        self.save.assert_not_called()
        self.local.assert_not_called()

    def test_metadata_failure_retry_and_redaction(self):
        save = self.save.side_effect
        self.save.side_effect = RuntimeError("private detail")
        with self.assertRaises(CommandError):
            self.apply()
        self.assertNotIn("private detail", self.out.getvalue())
        self.local.assert_not_called()
        self.save.side_effect = save
        self.assertIn("REPAIRED", self.apply())
        self.put.assert_called_once()

    def test_readback_required(self):
        self.save.side_effect = None
        with self.assertRaises(CommandError):
            self.apply()
        self.local.assert_not_called()

    def test_changed_settings_cancel_write(self):
        changed = deepcopy(self.storage)
        changed["storage_config"]["retention"] = 8
        self.read.side_effect = [{self.item.table_id: self.storage}, {self.item.table_id: changed}]
        with self.assertRaises(CommandError):
            self.apply()
        self.assert_no_writes()

    def test_skipped_collectors(self):
        self.item.is_active = False
        self.assertIn("SKIP 停用", self.apply())
        self.item.is_active = True
        self.item.storage_cluster_type = "other"
        self.assertIn("SKIP 非 Transfer", self.apply())
        self.read.assert_not_called()
        self.assert_no_writes()

    def test_no_manifest_disallows_batch(self):
        repair.builtin_collectors.return_value = {}
        with self.assertRaises(CommandError):
            self.apply()
        self.assert_no_writes()

    def test_auto_expand_replicas(self):
        self.storage["storage_config"]["index_settings"]["auto_expand_replicas"] = "0-all"
        with self.assertRaises(CommandError):
            self.apply()
        self.assert_no_writes()


class RepairCommandTests(SimpleTestCase):
    def test_help(self):
        output = StringIO()
        with redirect_stdout(output):
            repair.Command().print_help("manage.py", "repair_log_es_replicas")
        self.assertIn("--builtin-es-cluster-id", output.getvalue())

    @patch.dict(repair.os.environ, {"BK_LOG_BUILTIN_COLLECT_CONFIG_PATH": "manifest"})
    def test_manifest_matches_builtin_importer(self):
        data_id = repair.BUILT_IN_MIN_DATAID
        entry = f"  - dataId: {data_id}\n    moduleName: unit-test\n"
        with patch("builtins.open", mock_open(read_data="builtin_collect:\n" + entry)):
            self.assertEqual(repair.builtin_collectors(), {data_id: "unit_test"})
        with (
            patch("builtins.open", mock_open(read_data="builtin_collect:\n" + entry * 2)),
            self.assertRaises(CommandError),
        ):
            repair.builtin_collectors()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False, BK_APP_TENANT_ID="sample")
    def test_reject_wrong_tenant(self):
        with self.assertRaisesMessage(CommandError, "租户不一致"):
            call_command("repair_log_es_replicas", "--bk_tenant_id", "another", "--all")

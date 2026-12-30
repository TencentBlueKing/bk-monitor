from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings

from apps.log_databus.management.commands import repair_log_es_replicas as repair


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
        self.get_indices = repair.StorageHandler.get_result_table_indices
        self.indices = self.mock(repair.StorageHandler, "get_result_table_indices")
        self.indices.side_effect = lambda table_id, *, strict_es: [self.row.copy()]
        self.client = self.mock(repair, "client_for").return_value
        self.nodes = 1
        self.cluster_status = None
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
            "status": self.cluster_status or self.row["health"],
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

    def apply(self, *args):
        return self.run_command("--all", "--builtin-only", "--confirm", *args)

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
        self.assertIn("SKIP", self.apply("--config-only"))
        self.assert_no_writes()
        self.set_green()
        self.assertIn("OK 无 yellow", self.apply())
        self.assert_no_writes()
        self.assertIn("REPAIRED", self.apply("--config-only"))
        self.put.assert_not_called()
        self.save.assert_called_once()

    def test_physical_only(self):
        self.storage["storage_config"]["index_settings"]["number_of_replicas"] = 0
        self.item.storage_replies = 0
        self.assertIn("REPAIRED", self.apply())
        self.save.assert_not_called()
        self.local.assert_not_called()

    def test_non_builtin_can_still_be_targeted_by_business_and_id(self):
        self.item.bk_data_id = repair.BUILT_IN_MAX_DATAID + 1
        repair.TransferApi.get_result_table.return_value["bk_data_id"] = self.item.bk_data_id
        preview = self.run_command("--bk_biz_id", "101", "--collector_config_ids", "11")
        self.assertIn("builtin=False", preview)
        self.assertIn("WOULD_REPAIR", preview)
        self.assertIn("SKIP", self.apply())
        self.assert_no_writes()
        self.assertIn(
            "REPAIRED",
            self.run_command("--bk_biz_id", "101", "--collector_config_ids", "11", "--confirm"),
        )

    def test_all_previews_and_repairs_builtin_and_custom_in_one_batch(self):
        custom = deepcopy(self.item)
        custom.pk = 12
        custom.bk_data_id = repair.BUILT_IN_MAX_DATAID + 1
        custom.table_id = "sample.custom"
        custom.index_set_id = 14
        stopped = deepcopy(custom)
        stopped.pk = 13
        stopped.is_active = False
        stopped.bk_data_id += 1
        stopped.table_id = "sample.stopped"
        stopped.index_set_id = 15
        items = {item.pk: item for item in (self.item, stopped, custom)}
        repair.get_scope.return_value = list(items)
        rows = {self.item.pk: self.row, custom.pk: dict(self.row, index="v2_sample_custom_20300101_0")}
        stores = {pk: deepcopy(self.storage) for pk in rows}

        def select_collector(pk):
            self.item = items[pk]
            if self.item.is_active:
                self.row, self.storage = rows[pk], stores[pk]
                self.name = self.row["index"]
                self.client.cluster.allocation_explain.return_value["index"] = self.name
                repair.TransferApi.get_result_table.return_value.update(
                    table_id=self.item.table_id, bk_data_id=self.item.bk_data_id
                )
            return self.item

        self.objects.get.side_effect = select_collector
        preview = self.run_command("--all")
        self.assertIn("collector_config_id=11 WOULD_REPAIR", preview)
        self.assertIn("collector_config_id=12 WOULD_REPAIR", preview)
        self.assertIn("collector_config_id=13 SKIP 停用", preview)
        self.assert_no_writes()
        self.out = StringIO()
        result = self.run_command("--all", "--confirm")
        self.assertIn("collector_config_id=11 REPAIRED", result)
        self.assertIn("collector_config_id=12 REPAIRED", result)
        self.assertIn("REPAIRED=2 SKIP=1", result)
        self.assertEqual([c.kwargs["index"] for c in self.put.call_args_list], [rows[11]["index"], rows[12]["index"]])
        self.assertEqual([c.args[0]["table_id"] for c in self.save.call_args_list], ["sample.logs", "sample.custom"])
        self.assertEqual({pk: item.storage_replies for pk, item in items.items()}, {11: 0, 12: 0, 13: 1})
        self.out = StringIO()
        self.assertIn("OK=2 SKIP=1", self.run_command("--all", "--confirm"))
        self.assertEqual(self.put.call_count, 2)
        self.assertEqual(self.save.call_count, 2)
        self.assertEqual(self.local.call_count, 2)

    def test_all_can_retry_custom_config_after_es_is_green(self):
        self.item.bk_data_id = repair.BUILT_IN_MAX_DATAID + 1
        repair.TransferApi.get_result_table.return_value["bk_data_id"] = self.item.bk_data_id
        self.set_green()
        flags = ("--all", "--config-only")
        self.assertIn("WOULD_REPAIR", self.run_command(*flags))
        self.assert_no_writes()
        self.assertIn("REPAIRED", self.run_command(*flags, "--confirm"))
        self.put.assert_not_called()
        self.save.assert_called_once()
        self.local.assert_called_once_with(storage_replies=0)

    def test_all_does_not_repair_ineligible_custom_collectors(self):
        self.item.bk_data_id = repair.BUILT_IN_MAX_DATAID + 1
        repair.TransferApi.get_result_table.return_value["bk_data_id"] = self.item.bk_data_id
        flags = ("--all", "--builtin-es-cluster-id", "17", "--confirm")
        self.storage["cluster_config"]["cluster_id"] = 99
        with self.assertRaises(CommandError):
            self.run_command(*flags)
        self.assertIn("BLOCKED 非目标默认集群", self.out.getvalue())
        self.storage["cluster_config"]["cluster_id"] = 17
        self.out = StringIO()
        self.client.cluster.allocation_explain.return_value["node_allocation_decisions"][0]["deciders"].append(
            {"decision": "NO", "decider": "disk_threshold"}
        )
        with self.assertRaises(CommandError):
            self.run_command(*flags)
        self.assertIn("disk_threshold", self.out.getvalue())
        self.assert_no_writes()

    def test_unbounded_writes_rejected(self):
        for args in (
            ["--all", "--builtin-es-cluster-id", "-1"],
            ["--all", "--confirm", "--builtin-es-cluster-id", "0"],
            ["--bk_biz_id", "101", "--confirm", "--builtin-es-cluster-id", "17"],
            ["--all", "--collector_config_ids", "11", "--confirm"],
        ):
            with self.assertRaises(CommandError):
                self.run_command(*args)
        self.assert_no_writes()

    def test_nodes_and_cluster_identity(self):
        self.nodes = 2
        with self.assertRaises(CommandError):
            self.apply()
        self.assertIn("BLOCKED 多数据节点集群", self.out.getvalue())
        self.nodes = 1
        self.storage["cluster_config"]["is_default_cluster"] = False
        with self.assertRaises(CommandError):
            self.apply()
        self.assertIn("BLOCKED 非目标默认集群", self.out.getvalue())
        self.set_green()
        self.assertIn("SKIP 非目标默认集群", self.apply("--config-only"))
        self.assert_no_writes()

    def test_optional_cluster_filter(self):
        for args in ((), ("--confirm",)):
            with self.assertRaises(CommandError):
                self.run_command("--all", "--builtin-es-cluster-id", "99", *args)
        self.assert_no_writes()
        flags = ("--all", "--builtin-es-cluster-id", "17")
        self.assertIn("WOULD_REPAIR", self.run_command(*flags))
        self.assert_no_writes()
        self.assertIn("REPAIRED", self.run_command(*flags, "--confirm"))
        self.put.assert_called_once()

    def test_healthy_targets_in_red_cluster(self):
        self.cluster_status = "red"
        self.set_green()
        for self.nodes, replicas in ((1, 0), (5, 0), (5, 1)):
            with self.subTest(nodes=self.nodes, replicas=replicas):
                self.out = StringIO()
                self.row["rep"] = str(replicas)
                self.storage["storage_config"]["index_settings"]["number_of_replicas"] = replicas
                self.item.storage_replies = replicas
                output = self.apply()
                self.assertIn("OK=1", output)
        self.client.cluster.health.assert_not_called()
        self.read.assert_not_called()
        self.assert_no_writes()

    def test_unrelated_red_does_not_block_yellow_repair(self):
        self.cluster_status = "red"
        other = dict(self.row, index="v2_sample_logs_20300102_0", uuid="other", health="red")
        self.indices.side_effect = lambda table_id, *, strict_es: [other, self.row.copy()]
        self.assertIn("WOULD_REPAIR", self.run_command("--all"))
        self.assert_no_writes()
        self.assertIn("REPAIRED", self.apply())
        self.put.assert_called_once_with(index=self.name, body={"index": {"number_of_replicas": 0}})
        self.save.assert_called_once()
        self.local.assert_called_once_with(storage_replies=0)
        for call in self.client.cluster.health.call_args_list:
            self.assertEqual(call.kwargs["index"], self.name)

    def test_target_turns_red_before_settings_write(self):
        def change_health(**kwargs):
            if self.client.cluster.allocation_explain.called:
                self.row["health"] = "red"
            return self.health(**kwargs)

        self.client.cluster.health.side_effect = change_health
        with self.assertRaises(CommandError):
            self.apply()
        self.assertIn("索引状态已变化", self.out.getvalue())
        self.assert_no_writes()

    def test_targets_missing_or_rebuilt_after_es_repair(self):
        self.indices.side_effect = [[self.row.copy()], [dict(self.row, uuid="different", health="green", rep="0")]]
        with self.assertRaises(CommandError):
            self.apply()
        self.put.assert_called_once()
        self.save.assert_not_called()
        self.local.assert_not_called()

    def test_no_yellow_skips_without_reading_storage(self):
        for health in ("red", "green"):
            self.row["health"] = health
            self.out = StringIO()
            self.assertIn("无 yellow", self.apply())
        self.indices.side_effect = None
        self.indices.return_value = []
        self.assertIn("SKIP 无受管索引", self.apply())
        self.read.assert_not_called()
        self.client.cluster.health.assert_not_called()
        self.assert_no_writes()

    def probe_response(self, **cluster):
        return {
            "items": [
                {
                    "table_id": self.item.table_id,
                    "data": {
                        "result_table": {"default_storage": repair.STORAGE_CLUSTER_TYPE},
                        "storage_configs": {repair.STORAGE_CLUSTER_TYPE: {"storage_cluster_id": 17}},
                        "cluster_results": {"17": cluster},
                    },
                }
            ]
        }

    def test_probe_timeout_fails_but_continues_to_next_collector(self):
        self.indices.side_effect = self.get_indices
        second = SimpleNamespace(**{**vars(self.item), "pk": 12, "table_id": "sample.other"})
        repair.get_scope.return_value = [self.item.pk, second.pk]
        self.objects.get.side_effect = [self.item, second]
        empty = self.probe_response(runtime={"indices": {"items": []}})
        empty["items"][0]["table_id"] = second.table_id
        probe = self.mock(repair.TransferApi, "get_result_table_storage_status")
        probe.side_effect = [TimeoutError("private detail"), empty]
        with self.assertRaises(CommandError):
            self.apply()
        output = self.out.getvalue()
        self.assertIn("collector_config_id=11 FAILED Metadata", output)
        self.assertIn("TimeoutError", output)
        self.assertNotIn("private detail", output)
        self.assertIn("collector_config_id=12 SKIP 无受管索引", output)
        self.assertIn("FAILED=1 SKIP=1", output)
        self.assert_no_writes()

    def test_incomplete_probe_never_counts_as_empty(self):
        self.indices.side_effect = self.get_indices
        probe = self.mock(repair.TransferApi, "get_result_table_storage_status")
        empty = {"indices": {"items": []}}
        for response in (
            {"items": []},
            {"items": [{"table_id": self.item.table_id, "data": {"errors": [{"code": "NO_STORAGE"}]}}]},
            {"items": [{"table_id": self.item.table_id, "error": {"message": "private detail"}}]},
            self.probe_response(runtime_skipped=True, runtime=empty),
            self.probe_response(errors=[{"code": "RUNTIME_QUERY_FAILED"}], runtime=empty),
            self.probe_response(runtime={"indices": None}),
            self.probe_response(warnings=[{"code": "INDEX_CAT_UNAVAILABLE"}], runtime=empty),
            self.probe_response(runtime={"indices": {"items": [{"index": self.name}]}}),
        ):
            with self.subTest(response=response):
                self.out = StringIO()
                probe.return_value = response
                with self.assertRaises(CommandError):
                    self.run_command("--all")
                self.assertIn("FAILED=1", self.out.getvalue())
                self.assertNotIn("private detail", self.out.getvalue())
        self.assert_no_writes()

    def test_confirmed_empty_probe_skips(self):
        self.indices.side_effect = self.get_indices
        probe = self.mock(repair.TransferApi, "get_result_table_storage_status")
        probe.return_value = self.probe_response(runtime={"indices": {"items": []}})
        self.assertIn("SKIP 无受管索引", self.apply("--config-only"))
        self.assert_no_writes()

    def test_strict_probe_keeps_yellow_target(self):
        self.indices.side_effect = self.get_indices
        probe = self.mock(repair.TransferApi, "get_result_table_storage_status")
        index = {"index": self.name, "uuid": "synthetic", "health": "yellow", "primary_shards": 1, "replica_factor": 1}
        probe.return_value = self.probe_response(runtime={"indices": {"items": [index]}})
        self.assertIn("WOULD_REPAIR", self.run_command("--all"))
        self.assert_no_writes()

    def test_multi_node_mismatch_requires_review(self):
        self.nodes = 5
        self.set_green()
        self.assertIn("REVIEW", self.apply("--config-only"))
        self.assert_no_writes()

    def test_excess_config_before_and_after_rotation(self):
        self.nodes = 5
        self.cluster_status = "red"
        self.item.storage_replies = 5
        self.storage["storage_config"]["index_settings"]["number_of_replicas"] = 5
        self.set_green()
        output = self.apply("--config-only")
        self.assertIn("REVIEW", output)
        self.assertIn("health=green pri=1 rep=0", output)
        for source in ("采集项", "Metadata"):
            self.assertIn(f"{source}副本数 5 超过 5 个数据节点的上限 4", output)
        self.out = StringIO()
        self.row.update(health="yellow", rep="5")
        with self.assertRaises(CommandError):
            self.apply()
        self.assertIn("health=yellow pri=1 rep=5", self.out.getvalue())
        self.assertIn("BLOCKED 多数据节点", self.out.getvalue())
        self.assert_no_writes()

    def test_single_node_multiple_replicas_repaired_once(self):
        self.item.storage_replies = 5
        self.storage["storage_config"]["index_settings"]["number_of_replicas"] = 5
        self.row["rep"] = "5"
        health = self.health()
        health["indices"][self.name]["shards"]["0"]["unassigned_shards"] = 5
        self.client.cluster.health.side_effect = lambda **kwargs: health if self.row["rep"] == "5" else self.health()
        self.assertIn("REPAIRED", self.apply())
        self.assertIn("OK=1", self.apply())
        self.put.assert_called_once()
        self.save.assert_called_once()
        self.local.assert_called_once_with(storage_replies=0)

    def test_excess_replicas_on_multi_node_cluster_are_diagnosed_only(self):
        self.nodes = 3
        self.cluster_status = "red"
        self.row["rep"] = "3"
        with self.assertRaises(CommandError):
            self.apply()
        self.assertIn("副本数 3 超过 3 个数据节点的上限 2", self.out.getvalue())
        self.assertIn("BLOCKED 多数据节点", self.out.getvalue())
        self.assert_no_writes()

    def test_multi_node_allocation_filter_below_node_limit(self):
        self.nodes = 3
        explain = self.client.cluster.allocation_explain.return_value
        explain["node_allocation_decisions"].append(
            {"node_decision": "no", "deciders": [{"decision": "NO", "decider": "filter"}]}
        )
        with self.assertRaises(CommandError):
            self.apply()
        self.assertIn("未分配副本数 1", self.out.getvalue())
        self.assertIn("['filter', 'same_shard']", self.out.getvalue())
        self.assertNotIn("超过", self.out.getvalue())
        self.assert_no_writes()

    def test_unknown_node_count_cannot_repair(self):
        self.nodes = 0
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
        for invalid in ({"index": "*"}, {"index": "other_20300101_0"}, {"uuid": "replaced"}):
            self.indices.return_value = [self.row, dict(self.row, **invalid)]
            with self.assertRaises(CommandError):
                self.apply()
        self.assert_no_writes()

    def test_binding_mismatch(self):
        self.binding.return_value = False
        with self.assertRaises(CommandError):
            self.apply()
        self.assert_no_writes()

    def test_missing_binding_only_blocks_selected_targets(self):
        self.item.index_set_id = None
        self.indices.side_effect = None
        self.indices.return_value = []
        self.assertIn("SKIP 无受管索引", self.apply())
        self.indices.return_value = [self.row]
        with self.assertRaises(CommandError):
            self.apply()
        self.assertIn("BLOCKED 缺少 DataID 或索引集", self.out.getvalue())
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
        self.assertIn("REPAIRED", self.apply("--config-only"))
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

    @override_settings(ENABLE_MULTI_TENANT_MODE=False, BK_APP_TENANT_ID="system")
    def test_default_tenant_matches_builtin_and_request(self):
        call_command("repair_log_es_replicas", "--bk_tenant_id", "default", "--all", "--builtin-only", stdout=self.out)
        repair.get_scope.assert_called_once_with("system", None, None)
        repair.get_request_for_collector.assert_called_once_with(self.item, "system")
        self.assertIn("WOULD_REPAIR", self.out.getvalue())
        self.assert_no_writes()

    def test_builtin_range_includes_both_endpoints(self):
        for data_id in (repair.BUILT_IN_MIN_DATAID, repair.BUILT_IN_MIN_DATAID + 1, repair.BUILT_IN_MAX_DATAID):
            with self.subTest(data_id=data_id):
                self.item.bk_data_id = data_id
                repair.TransferApi.get_result_table.return_value["bk_data_id"] = data_id
                self.out = StringIO()
                preview = self.run_command("--all", "--builtin-only")
                self.assertIn(f"data_id={data_id} builtin=True", preview)
                self.assertIn("WOULD_REPAIR", preview)
        self.assert_no_writes()

    def test_builtin_only_skips_missing_and_out_of_range_data_ids(self):
        for data_id in (None, repair.BUILT_IN_MIN_DATAID - 1, repair.BUILT_IN_MAX_DATAID + 1):
            with self.subTest(data_id=data_id):
                self.item.bk_data_id = data_id
                self.out = StringIO()
                self.assertIn("SKIP 非内置", self.apply())
        self.indices.assert_not_called()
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

    @override_settings(ENABLE_MULTI_TENANT_MODE=False, BK_APP_TENANT_ID="sample")
    def test_reject_wrong_tenant(self):
        with self.assertRaisesMessage(CommandError, "租户不一致"):
            call_command("repair_log_es_replicas", "--bk_tenant_id", "another", "--all")

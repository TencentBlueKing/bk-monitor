from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

from django.test import TestCase, override_settings

from apps.log_clustering.exceptions import QuixClusteringParamsInvalidException
from apps.log_clustering.handlers.dataflow.dataflow_handler import DataFlowHandler
from apps.log_clustering.handlers.quix.adoption import BKDataAdoption
from apps.log_clustering.handlers.quix.handler import QuixClusteringHandler
from apps.log_clustering.handlers.quix.operation import POLL_INTERVAL_SECONDS, QuixClusteringOperationRunner
from apps.log_clustering.models import ClusteringConfig, LogClusteringOperation, LogClusteringRuntime
from apps.log_search.handlers.index_set import BaseIndexSetHandler
from apps.log_search.models import LogIndexSet, Scenario

MODULE = "apps.log_clustering.handlers.quix."


@override_settings(ENABLE_MULTI_TENANT_MODE=True)
class TestBKDataAdoption(TestCase):
    def setUp(self):
        self.index = LogIndexSet.objects.create(
            index_set_id=1,
            scenario_id=Scenario.BKDATA,
            space_uid="bkcc__2",
            time_field="dtEventTimeStamp",
            time_field_type="long",
            time_field_unit="millisecond",
            fields_snapshot={"fields": [{"field_name": name} for name in ("log", "message", "level")]},
        )
        self.config = ClusteringConfig.objects.create(
            index_set_id=1,
            bk_biz_id=2,
            clustering_fields="log",
            filter_rules=[],
            min_members=1,
            max_dist_list="0.5",
            predefined_varibles="",
            delimeter="",
            max_log_length=1000,
            signature_enable=True,
            clustered_rt="old_result",
            signature_pattern_rt="old_patterns",
        )
        self.adopt = BKDataAdoption(1, "tenant", "source", "task", "sample", "bus", "sink", "result", "patterns", 1, 2)
        self.handler = QuixClusteringHandler(self.index)
        self.patch("apps.log_search.models.LogIndexSet.get_indexes", return_value=[{"result_table_id": "source"}])
        self.patch("apps.log_search.models.Space.get_tenant_id", return_value="tenant")
        self.delay = self.patch("apps.log_clustering.tasks.quix.run_quix_clustering_operation.delay")
        self.fara = self.patch(MODULE + "bkdata.BkFaraApi")
        self.patch(MODULE + "adoption.BkFaraApi", new=self.fara)
        self.patch(MODULE + "operation.BkFaraApi", new=self.fara)
        self.patch(MODULE + "handler.BkFaraApi", new=self.fara)
        self.api = self.patch(MODULE + "bkdata.BkDataAccessApi")
        self.transfer = self.patch(MODULE + "adoption.TransferApi")
        self.self_transfer = self.patch(MODULE + "operation.TransferApi")
        self.raw = self.patch(MODULE + "adoption.UnifyQueryApi.query_ts_raw")
        self.fara.get_task.return_value = {"current_generation": 1, "control_version": 3}
        self.fara.get_clustering.return_value = {
            "kafka": {"consumer_group": "group"},
            "runtime_status": {"ready": True},
            "input_revision": 2,
        }
        self.fara.get_task_parameters.return_value = {
            "control_version": 3,
            "training": {"parameters": DataFlowHandler.get_clustering_training_params(self.config)},
        }

        def ref(kind, name):
            return {"kind": kind, "name": name, "namespace": "sample", "tenant": "tenant"}

        def resource(kind, name, spec):
            return {
                "kind": kind,
                "metadata": {"name": name, "namespace": "sample", "tenant": "tenant"},
                "spec": spec,
                "status": {"phase": "Ok"},
            }

        self.binding = {
            "task_id": "task",
            "generation": 1,
            "config_revision": 2,
            "kafka": {"consumer_group": "group"},
            "index_id": "1",
            "distance_threshold": "0.5",
            "log_filter": [],
            "input_mapping": {"timestamp": "dtEventTimeStamp", "log": "log"},
        }
        self.sink = resource(
            "LogClusteringSink",
            "sink",
            {
                "clustering": {
                    "binding": self.binding,
                    "result": {"mode": "append", "result_table": ref("ResultTable", "result")},
                    "pattern_store": {"result_table": ref("ResultTable", "patterns")},
                }
            },
        )
        self.bus = resource(
            "Databus", "bus", {"sources": [ref("ResultTable", "source")], "sinks": [ref("LogClusteringSink", "sink")]}
        )
        self.api.get_datalink_resource.side_effect = lambda params, **kwargs: deepcopy(
            {"databuses": self.bus, "logclusteringsinks": self.sink}[params["kind"]]
        )

    def patch(self, target, **options):
        patcher = patch(target, **options)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def stage(self):
        plan = self.adopt.preview()
        self.adopt.stage(plan["revision"])
        self.assertFalse(LogClusteringRuntime.objects.exists())
        self.assertEqual(self.transfer.create_or_update_log_router.call_count, 2)
        self.transfer.get_result_table_storage_status.return_value = {
            "items": [
                {
                    "table_id": r["table_id"],
                    "data": {
                        "result_table": {
                            "data_label": r["data_label"],
                            "is_enable": True,
                            "is_deleted": False,
                            "bk_tenant_id": "tenant",
                            "bk_biz_id": 2,
                        },
                        "storage_configs": {
                            "elasticsearch": {
                                "source_type": "bkdata",
                                "index_set": r["index_set"],
                                "storage_cluster_id": r["cluster_id"],
                            }
                        },
                    },
                }
                for r in plan["routes"]
            ]
        }
        self.rows = [{"__log_signature": "a", "__log_cluster_publish_revision": 2, "log": "text"}]
        self.templates = [
            {"signature": "a", "pattern": "text", "task_id": "task", "publish_revision": "2", "index_set_id": "1"}
        ]
        self.raw.side_effect = [
            {"list": self.rows},
            {"list": self.templates},
            {"list": [{"__log_signature": "a"}]},
        ]
        return plan["revision"]

    def activate(self):
        self.adopt.activate(self.stage())
        return LogClusteringRuntime.objects.get()

    def test_switch_and_rollback_do_not_change_existing_resources(self):
        runtime = self.activate()
        self.assertIsNone(runtime.collector_config_id)
        self.assertIsNone(runtime.bk_data_id)
        self.assertEqual(runtime.source_type, Scenario.BKDATA)
        self.assertEqual(runtime.bkfara_task_id, "task")
        self.assertEqual(runtime.control_version, 3)
        self.assertIn("bklog_index_set_1_v4_pattern", BaseIndexSetHandler.get_clean_data_labels(1))
        status = self.handler.get_access_status()
        self.assertTrue(status["access_finished"])
        self.assertFalse(status["quix"]["can_reopen"])
        self.assertIsNone(self.handler.update({"clustering_fields": "log", "filter_rules": []}))
        self.adopt.rollback()
        self.config.refresh_from_db()
        self.assertEqual(self.config.clustered_rt, "old_result")
        self.assertFalse(LogClusteringRuntime.objects.exists())
        self.assertFalse(LogClusteringOperation.objects.exists())
        self.fara.create_task.assert_not_called()
        self.api.apply_datalink.assert_not_called()

    def test_wrong_identity_or_changed_plan_fails_closed(self):
        revision = self.adopt.preview()["revision"]
        self.sink["metadata"]["tenant"] = "another"
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.stage(revision)
        self.sink["metadata"]["tenant"] = "tenant"
        self.binding["task_id"] = "another"
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.stage(revision)
        self.binding["task_id"] = "task"
        self.config.clustered_rt = "changed"
        self.config.save()
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.stage(revision)
        self.transfer.create_or_update_log_router.assert_not_called()

    def test_unverified_routes_cannot_activate(self):
        revision = self.stage()
        self.templates.clear()
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.activate(revision)
        self.transfer.get_result_table_storage_status.return_value["items"].pop()
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.activate(revision)
        self.assertFalse(LogClusteringRuntime.objects.exists())

    def test_lifecycle_rejected_before_writes(self):
        self.activate()
        self.fara.reset_mock()
        for method in (
            self.handler.disable,
            self.handler.reopen,
            self.handler.get_disable_preview,
            lambda: self.handler.enable({}),
        ):
            with self.assertRaises(QuixClusteringParamsInvalidException):
                method()
        self.assertFalse(self.fara.mock_calls)
        self.assertFalse(LogClusteringOperation.objects.exists())
        self.delay.assert_not_called()

    def test_input_update_waits_for_readback_and_keeps_routes(self):
        runtime = self.activate()
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.handler.update({"clustering_fields": "unknown"})
        rules = [{"fields_name": "level", "op": "=", "value": ["A"]}]
        op = self.handler.update({"clustering_fields": "message", "filter_rules": rules})
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.rollback()
        self.assertEqual(QuixClusteringOperationRunner(op).run(), POLL_INTERVAL_SECONDS)
        self.config.refresh_from_db()
        self.assertEqual(self.config.clustering_fields, "log")
        submitted = self.api.apply_datalink.call_args.args[0]["config"][0]
        self.assertNotIn("status", submitted)
        self.sink["spec"] = submitted["spec"]
        self.assertIsNone(QuixClusteringOperationRunner(op).run())
        self.config.refresh_from_db()
        runtime.refresh_from_db()
        self.assertEqual(self.config.clustering_fields, "message")
        self.assertEqual(self.config.filter_rules, rules)
        self.assertEqual(runtime.active_config["pattern_rt"], "patterns")
        self.assertEqual(runtime.active_config["log_filter"][0]["value"], ["A"])
        self.assertEqual(self.api.apply_datalink.call_count, 1)
        self.assertFalse(self.self_transfer.mock_calls)
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.rollback()

    def test_unacknowledged_input_not_promoted_or_resubmitted(self):
        runtime = self.activate()
        op = self.handler.update({"clustering_fields": "message"})
        self.binding["input_mapping"]["log"] = "message"
        self.sink["status"]["message"] = '{"configuration_applied":false}'
        self.assertEqual(QuixClusteringOperationRunner(op).run(), POLL_INTERVAL_SECONDS)
        runtime.refresh_from_db()
        self.assertEqual(runtime.active_config["input_mapping"]["log"], "log")
        self.sink["status"]["message"] = '{"configuration_applied":true}'
        self.assertIsNone(QuixClusteringOperationRunner(op).run())
        self.api.apply_datalink.assert_not_called()

    def test_wrong_source_or_model_does_not_register_routes(self):
        self.bus["spec"]["sources"][0]["name"] = "other"
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.preview()
        self.bus["spec"]["sources"][0]["name"] = "source"
        self.fara.get_task_parameters.return_value["training"]["parameters"]["min_members"] = 99
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.preview()
        self.transfer.create_or_update_log_router.assert_not_called()

    def test_mixed_edit_waits_for_model_and_input(self):
        self.activate()
        op = self.handler.update({"min_members": 5, "clustering_fields": "message"})
        self.assertEqual(QuixClusteringOperationRunner(op).run(), POLL_INTERVAL_SECONDS)
        self.api.apply_datalink.assert_not_called()
        request = self.fara.update_task_parameters.call_args.args[0]
        self.fara.get_task.return_value["control_version"] = 4
        self.fara.get_task_parameters.return_value = {"control_version": 4, "training": request["training"]}
        self.assertEqual(QuixClusteringOperationRunner(op).run(), POLL_INTERVAL_SECONDS)
        self.sink["spec"] = self.api.apply_datalink.call_args.args[0]["config"][0]["spec"]
        self.assertIsNone(QuixClusteringOperationRunner(op).run())
        self.config.refresh_from_db()
        self.assertEqual((self.config.clustering_fields, self.config.min_members), ("message", 5))
        self.fara.update_task_parameters.assert_called_once()
        self.api.apply_datalink.assert_called_once()

    def test_model_only_uses_existing_task(self):
        self.activate()
        op = self.handler.update({"min_members": 5})
        runner = QuixClusteringOperationRunner(op)
        self.assertEqual(runner.run(), POLL_INTERVAL_SECONDS)
        request = self.fara.update_task_parameters.call_args.args[0]
        self.assertEqual(request["task_id"], "task")
        self.assertEqual(request["expected_control_version"], 3)
        self.fara.get_task_parameters.return_value = {"control_version": 4, "training": request["training"]}
        self.assertIsNone(QuixClusteringOperationRunner(op).run())
        self.config.refresh_from_db()
        self.assertEqual(self.config.min_members, 5)
        self.api.apply_datalink.assert_not_called()
        self.assertFalse(self.self_transfer.mock_calls)

    def test_external_change_blocks_write_and_can_retry(self):
        self.activate()
        op = self.handler.update({"clustering_fields": "message"})
        self.binding["generation"] = 2
        QuixClusteringOperationRunner(op).run()
        self.assertEqual(LogClusteringOperation.objects.get().status, "failed")
        self.api.apply_datalink.assert_not_called()
        self.binding["generation"] = 1
        self.assertEqual(self.handler.retry(op), op)
        self.assertEqual(QuixClusteringOperationRunner(op).run(), POLL_INTERVAL_SECONDS)
        self.api.apply_datalink.assert_called_once()

    def clean_link(self):
        name = "bklog_index_set_1_clustering"
        self.adopt = replace(
            self.adopt,
            sink=name,
            databus=name,
            source_data_id=3,
            clustered_rt="4_bklog_index_set_1_clustered",
            pattern_rt="4_bklog_index_set_1_pattern",
        )
        self.patch(MODULE + "bkdata.get_online_clustering_config", return_value={"bk_username": "service"})
        self.source = {"rt.id": "source", "bk_biz_id": 4, "data.id": 3}
        self.patch(MODULE + "bkdata.BkDataDatabusApi").get_result_table.return_value = self.source
        self.fara.get_task.return_value.update(
            runtime_key={"domain": "log-clustering", "business_key": "1"},
            tenant_id="default",
        )

        def ref(kind, name, namespace="sample"):
            return {"kind": kind, "name": name, "namespace": namespace, "tenant": "default"}

        self.resources = {}

        def register(kind, resource, identity):
            labels = {"clustering_migration": "test", "clustering_index_id": "1"}
            resource.update(
                kind=identity["kind"],
                metadata={k: identity[k] for k in ("name", "namespace", "tenant")} | {"labels": labels},
                status={"phase": "Ok"},
            )
            self.resources[kind, identity["namespace"], identity["name"]] = resource

        source = ref("DataId", "raw", "input")
        sink = ref("LogClusteringSink", name)
        self.bus["spec"].update(
            sources=[source], sinks=[sink], consumerGroup=name + "_source", transforms=[{"kind": "Clean"}]
        )
        register("databuses", self.bus, ref("Databus", name))
        register("logclusteringsinks", self.sink, sink)
        register("dataids", {"spec": {"predefined": {"dataId": 3}}}, source)
        clustering = self.sink["spec"]["clustering"]
        clustering["result"]["mode"] = "append_clustered_only"
        for suffix, key in (("clustered", "result"), ("pattern", "pattern_store")):
            rn = f"bklog_index_set_1_{suffix}"
            table = ref("ResultTable", rn)
            es = ref("ElasticSearchBinding", rn)
            clustering[key].update(result_table=table, es_binding=es)
            register("resulttables", {"spec": {"bizId": 4, "predefiendResultTableId": f"4_{rn}"}}, table)
            register("elasticsearchbindings", {"spec": {"data": table, "write_alias": {"Fixed": f"4_{rn}"}}}, es)
        self.api.get_datalink_resource.side_effect = lambda params, **kwargs: deepcopy(
            self.resources[params["kind"], params["namespace"], params["name"]]
        )

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_clean_link_activation_and_rollback(self):
        self.clean_link()
        revision = self.stage()
        self.rows[:0] = [
            {"__log_signature": "UNFORMATED", "__log_cluster_publish_revision": 2, "log": "text"},
            {"__log_signature": "b", "__log_cluster_publish_revision": 1, "log": "text"},
        ]
        self.adopt.activate(revision)
        runtime = LogClusteringRuntime.objects.get()
        self.assertIsNone(runtime.bk_data_id)
        self.assertEqual(runtime.sink["source_data_id"], 3)
        self.assertEqual(runtime.active_config["result_mode"], "append_clustered_only")
        result, template, drill = [call.args[0] for call in self.raw.call_args_list]
        self.assertGreater(int(template["end_time"]), int(result["end_time"]))
        self.assertEqual(template["query_list"][0]["conditions"]["field_list"][1]["value"], ["b", "a"])
        self.assertEqual(drill["query_list"][0]["conditions"]["field_list"][0]["value"], ["a"])
        self.adopt.rollback()
        self.assertFalse(LogClusteringRuntime.objects.exists())
        self.api.apply_datalink.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_clean_link_update_only_changes_existing_sink_inputs(self):
        self.clean_link()
        self.bus["spec"]["transforms"][0]["kind"] = "TransferAdaptor"
        runtime = self.activate()
        op = self.handler.update({"clustering_fields": "message"})
        runner = QuixClusteringOperationRunner(op)
        self.assertEqual(runner.run(), POLL_INTERVAL_SECONDS)
        expected = deepcopy(self.sink)
        expected.pop("status")
        expected["spec"]["clustering"]["binding"]["input_mapping"]["log"] = "message"
        self.assertEqual(self.api.apply_datalink.call_args.args[0]["config"], [expected])
        self.sink["spec"] = expected["spec"]
        with patch.dict(self.sink["status"], phase="Pending"):
            self.assertEqual(runner.run(), POLL_INTERVAL_SECONDS)
        self.assertIsNone(runner.run())
        runtime.refresh_from_db()
        self.assertEqual(runtime.active_config["result_mode"], "append_clustered_only")
        self.assertEqual(runtime.active_config["pattern_rt"], self.adopt.pattern_rt)
        self.api.apply_datalink.assert_called_once()
        self.assertFalse(self.self_transfer.mock_calls)

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_clean_link_rejects_inconsistent_resources(self):
        self.clean_link()
        revision = self.adopt.preview()["revision"]
        pattern = "bklog_index_set_1_pattern"
        table = self.resources["resulttables", "sample", pattern]
        es = self.resources["elasticsearchbindings", "sample", pattern]
        for target, changes in (
            (self.source, {"data.id": 5}),
            (self.source, {"rt.id": "other"}),
            (self.resources["dataids", "input", "raw"]["spec"], {"dataId": 5}),
            (self.bus["spec"], {"transforms": []}),
            (self.bus["spec"], {"consumerGroup": "shared"}),
            (self.bus["spec"]["sources"][0], {"tenant": "other"}),
            (self.sink["spec"], {"raw_sink": {}}),
            (self.sink["spec"]["clustering"]["result"], {"mode": "append"}),
            (self.sink["spec"]["clustering"]["pattern_store"]["es_binding"], {"namespace": "other"}),
            (table["metadata"]["labels"], {"clustering_index_id": "2"}),
            (table["metadata"], {"annotations": {"ResultTableId": "wrong"}}),
            (table["spec"], {"bizId": 2}),
            (es["spec"], {"write_alias": {"Fixed": "wrong"}}),
            (es["spec"], {"data": {}}),
            (es["status"], {"phase": "Pending"}),
            (self.fara.get_task.return_value["runtime_key"], {"business_key": "2"}),
        ):
            with (
                self.subTest(changes=changes),
                patch.dict(target, changes),
                self.assertRaises(QuixClusteringParamsInvalidException),
            ):
                self.adopt.stage(revision)
        self.transfer.create_or_update_log_router.assert_not_called()

    def test_explicit_default_reference_cannot_cross_tenants(self):
        self.bus["spec"]["sinks"][0]["tenant"] = "default"
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.preview()

    def test_unknown_readiness_can_be_rechecked(self):
        revision = self.stage()
        for status in (None, {}, {"ready": None}, {"ready": False}, {"ready": 1}):
            self.fara.get_clustering.return_value["runtime_status"] = status
            with self.assertRaises(QuixClusteringParamsInvalidException):
                self.adopt.activate(revision)
        self.assertFalse(LogClusteringRuntime.objects.exists())
        self.fara.get_clustering.return_value["runtime_status"] = {"ready": True}
        self.adopt.activate(revision)

    def test_activation_requires_matching_published_template_and_drilldown(self):
        revision = self.stage()
        for changes in (
            {"task_id": "other"},
            {"index_set_id": 2},
            {"signature": "b"},
            {"pattern": " "},
            {"publish_revision": None},
            {"publish_revision": 3, "generation": 1},
        ):
            self.raw.side_effect = [{"list": self.rows}, {"list": [{**self.templates[0], **changes}]}]
            with self.subTest(changes=changes), self.assertRaises(QuixClusteringParamsInvalidException):
                self.adopt.activate(revision)
        self.raw.side_effect = [{"list": self.rows}, {"list": self.templates}, {"list": [{"signature": "b"}]}]
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.activate(revision)
        self.assertFalse(LogClusteringRuntime.objects.exists())

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_model_retry_checks_existing_binding_before_replay(self):
        self.clean_link()
        self.activate()
        op = self.handler.update({"min_members": 5})
        runner = QuixClusteringOperationRunner(op)
        with patch.dict(self.fara.get_clustering.return_value, runtime_status=None):
            self.assertEqual(runner.run(), POLL_INTERVAL_SECONDS)
        self.fara.update_task_parameters.assert_not_called()
        self.fara.update_task_parameters.side_effect = [TimeoutError(), None]
        self.assertTrue(runner.run())
        self.fara.update_task_parameters.assert_called_once()
        self.fara.get_task.return_value["control_version"] = 4
        with patch.dict(self.source, {"data.id": 5}):
            self.assertIsNone(runner.run())
        self.assertEqual(LogClusteringOperation.objects.get().status, "failed")
        self.fara.update_task_parameters.assert_called_once()
        self.handler.retry(op)
        self.assertEqual(runner.run(), POLL_INTERVAL_SECONDS)
        first, retry = self.fara.update_task_parameters.call_args_list
        self.assertEqual(first, retry)
        self.assertEqual(retry.args[0]["expected_control_version"], 3)

    def test_legacy_generation_only_supported_on_original_append_path(self):
        revision = self.stage()
        self.rows[0].pop("__log_cluster_publish_revision")
        self.templates[0].pop("publish_revision")
        self.templates[0]["generation"] = 1
        self.adopt.activate(revision)
        self.adopt.rollback()
        with override_settings(ENABLE_MULTI_TENANT_MODE=False):
            self.clean_link()
            self.transfer.reset_mock()
            revision = self.stage()
            self.rows[0].pop("__log_cluster_publish_revision")
            self.templates[0].pop("publish_revision")
            self.templates[0]["generation"] = 1
            with self.assertRaises(QuixClusteringParamsInvalidException):
                self.adopt.activate(revision)
        self.assertFalse(LogClusteringRuntime.objects.exists())

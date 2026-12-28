from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings

from apps.log_clustering.exceptions import QuixClusteringParamsInvalidException
from apps.log_clustering.handlers.dataflow.dataflow_handler import DataFlowHandler
from apps.log_clustering.handlers.quix.adoption import BKDataAdoption
from apps.log_clustering.handlers.quix.handler import QuixClusteringHandler
from apps.log_clustering.handlers.quix.operation import POLL_INTERVAL_SECONDS, QuixClusteringOperationRunner
from apps.log_clustering.models import ClusteringConfig, LogClusteringOperation, LogClusteringRuntime
from apps.log_search.handlers.index_set import BaseIndexSetHandler
from apps.log_search.models import LogIndexSet, Scenario
from apps.log_search.views.index_set_views import IndexSetViewSet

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
        self.get_indexes = self.patch(
            "apps.log_search.models.LogIndexSet.get_indexes", return_value=[{"result_table_id": "source"}]
        )
        self.patch("apps.log_search.models.Space.get_tenant_id", return_value="tenant")
        self.delay = self.patch("apps.log_clustering.tasks.quix.run_quix_clustering_operation.delay")
        self.fara = self.patch(MODULE + "bkdata.BkFaraApi")
        self.patch(MODULE + "adoption.BkFaraApi", new=self.fara)
        self.patch(MODULE + "operation.BkFaraApi", new=self.fara)
        self.patch(MODULE + "handler.BkFaraApi", new=self.fara)
        self.api = self.patch(MODULE + "bkdata.BkDataAccessApi")
        self.patch(MODULE + "bkdata.get_online_clustering_config", return_value={"bk_username": "service"})
        self.source_fields = self.patch(MODULE + "bkdata.BkDataMetaApi").result_tables.fields
        self.source_fields.return_value = [{"field_name": name} for name in ("log", "message", "level")]
        self.transfer = self.patch(MODULE + "adoption.TransferApi")
        self.self_transfer = self.patch(MODULE + "operation.TransferApi")
        self.patch(MODULE + "adoption.SAMPLE_RETRY_DELAYS", new=())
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

        self.table_id = BaseIndexSetHandler.get_rt_id(1, "old_result")
        self.route_biz_id = 2
        self.routes = {
            self.table_id: {
                "table_id": self.table_id,
                "data_label": "bklog_index_set_1_clustered",
                "index_set": "old_result",
                "cluster_id": 8,
            }
        }
        self.transfer.bulk_create_or_update_log_router.side_effect = self.publish
        self.transfer.get_result_table_storage_status.side_effect = self.read_routes

    def publish(self, params, **kwargs):
        (route,) = params["table_info"]
        self.assertEqual(kwargs["bk_tenant_id"], "tenant")
        self.assertTrue(route["is_enable"])
        self.routes[route["table_id"]] = {**route, "data_label": params["data_label"]}

    def read_routes(self, params, **kwargs):
        return {
            "items": [
                {
                    "table_id": r["table_id"],
                    "data": {
                        "result_table": {
                            "data_label": r["data_label"],
                            "is_enable": True,
                            "is_deleted": False,
                            "bk_tenant_id": "tenant",
                            "bk_biz_id": self.route_biz_id,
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
                for table_id in params["table_ids"]
                if (r := self.routes.get(table_id))
            ]
        }

    def patch(self, target, **options):
        patcher = patch(target, **options)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def stage(self):
        plan = self.adopt.preview()
        self.adopt.stage(plan["revision"])
        self.assertFalse(LogClusteringRuntime.objects.exists())
        self.assertEqual(self.transfer.bulk_create_or_update_log_router.call_count, 1)
        self.assertEqual(self.routes[self.table_id]["index_set"], "old_result")
        self.rows = [{"__log_signature": "a", "__log_cluster_publish_revision": 2, "log": "text"}]
        self.templates = [
            {"signature": "a", "pattern": "text", "task_id": "task", "publish_revision": "2", "index_set_id": "1"}
        ]
        self.raw.side_effect = [
            {"list": self.rows},
            {"list": self.templates},
            {"list": [{"__log_signature": "a"}]},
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

    def assert_route(self, rt, cluster, aliases):
        route = self.routes[self.table_id]
        self.assertEqual(route["data_label"], "bklog_index_set_1_clustered")
        self.assertEqual((route["index_set"], route["cluster_id"]), (rt, cluster))
        self.assertEqual({item["query_alias"]: item["field_name"] for item in route["query_alias_settings"]}, aliases)

    def exported_route(self):
        view = IndexSetViewSet()
        with patch.object(view, "params_valid", return_value={"page": 1, "pagesize": 10}):
            data = view.list_es_router(Mock(app=Mock(verified=True))).data
        (route,) = [entry for entry in data["list"] if entry["data_label"] == "bklog_index_set_1_clustered"]
        self.assertEqual(route["table_id"], self.table_id)
        return route["index_set"], route["cluster_id"]

    def test_shared_table_and_aliases_follow_binding_on_resync_and_rollback(self):
        self.config.options = {"other": True}
        self.config.save()
        self.activate()
        aliases = {"signature": "__log_signature", "__dist_05": "__log_signature"}
        self.assert_route("result", 1, aliases)
        self.assertEqual(self.exported_route(), ("result", 1))
        self.routes.clear()
        settings = [{"field_name": "log", "query_alias": alias} for alias in ("signature", "__dist_05", "detail")]
        with patch.object(DataFlowHandler, "_get_clustered_es_field_names", return_value={"log"}) as mapping:
            DataFlowHandler.sync_clustered_route(1, raise_exception=True, query_alias_settings=settings)
            index, config = mapping.call_args.args
            self.assertEqual((index.storage_cluster_id, config.clustered_rt), (1, "result"))
        self.assert_route("result", 1, {**aliases, "detail": "log"})
        self.assertIn("bklog_index_set_1_v4_pattern.__default__", self.routes)
        self.adopt.rollback()
        self.assert_route("old_result", 8, {"signature": "__dist_05"})
        self.assertEqual(self.exported_route(), ("old_result", 8))
        self.config.refresh_from_db()
        self.assertTrue(self.config.options["other"])
        self.routes.clear()
        self.transfer.bulk_create_or_update_log_router.side_effect = self.publish
        DataFlowHandler.sync_clustered_route(1, raise_exception=True)
        self.assert_route("old_result", 8, {"signature": "__dist_05"})

    def test_reject_legacy_drift_before_switch_and_foreign_target_on_rollback(self):
        revision = self.stage()
        self.routes[self.table_id]["cluster_id"] = 9
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.activate(revision)
        self.routes[self.table_id]["cluster_id"] = 8
        self.adopt.activate(revision)
        self.routes[self.table_id]["index_set"] = "unrelated"
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.rollback()
        self.assertEqual(self.routes[self.table_id]["index_set"], "unrelated")
        self.assertTrue(LogClusteringRuntime.objects.exists())

    def timeout_once(self):
        def timeout(params, **kwargs):
            self.publish(params, **kwargs)
            self.transfer.bulk_create_or_update_log_router.side_effect = self.publish
            raise TimeoutError

        self.transfer.bulk_create_or_update_log_router.side_effect = timeout

    def test_compensate_timeout_even_if_metadata_already_applied_and_retry(self):
        revision = self.stage()
        self.timeout_once()
        with self.assertRaises(TimeoutError):
            self.adopt.activate(revision)
        self.assertFalse(LogClusteringRuntime.objects.exists())
        self.assert_route("old_result", 8, {"signature": "__dist_05"})
        self.adopt.activate(revision)
        self.timeout_once()
        with self.assertRaises(TimeoutError):
            self.adopt.rollback()
        self.assertTrue(LogClusteringRuntime.objects.exists())
        self.assert_route("result", 1, {"signature": "__log_signature", "__dist_05": "__log_signature"})
        self.adopt.rollback()
        self.assert_route("old_result", 8, {"signature": "__dist_05"})

    def test_resync_recovers_interrupted_activation_from_durable_legacy_target(self):
        revision = self.stage()

        def fail_restore(params, **kwargs):
            self.publish(params, **kwargs)
            self.transfer.bulk_create_or_update_log_router.side_effect = TimeoutError
            raise TimeoutError

        self.transfer.bulk_create_or_update_log_router.side_effect = fail_restore
        with self.assertRaisesRegex(RuntimeError, "重新同步"):
            self.adopt.activate(revision)
        self.assertEqual(self.routes[self.table_id]["index_set"], "result")
        self.assertFalse(LogClusteringRuntime.objects.exists())
        self.transfer.bulk_create_or_update_log_router.side_effect = self.publish
        DataFlowHandler.sync_clustered_route(1, raise_exception=True)
        self.assert_route("old_result", 8, {"signature": "__dist_05"})

    def test_index_set_resync_restores_adopted_routes_after_source_success(self):
        self.activate()
        self.routes.clear()
        with (
            patch.object(
                BaseIndexSetHandler, "get_index_set_table_info_list", side_effect=[[{"table_id": "source"}], []]
            ),
            patch("apps.log_search.handlers.index_set.TransferApi.bulk_create_or_update_log_router"),
        ):
            BaseIndexSetHandler.sync_router(self.index, raise_exception=True)
        self.assert_route("result", 1, {"signature": "__log_signature", "__dist_05": "__log_signature"})
        self.assertIn("bklog_index_set_1_v4_pattern.__default__", self.routes)

    def test_resync_requires_physical_target_readback(self):
        self.activate()
        self.routes[self.table_id]["index_set"] = "old_result"
        self.transfer.bulk_create_or_update_log_router.side_effect = None
        with self.assertRaises(QuixClusteringParamsInvalidException):
            DataFlowHandler.sync_clustered_route(1, raise_exception=True)
        self.assertTrue(LogClusteringRuntime.objects.exists())

    def test_wait_for_propagation_does_not_republish_result_route(self):
        revision = self.stage()
        self.raw.side_effect = [
            {"list": [{"signature": "a", "log": "text"}]},
            {"list": self.rows},
            {"list": self.templates},
            {"list": self.rows},
            {"list": self.rows},
        ]
        with patch(MODULE + "adoption.SAMPLE_RETRY_DELAYS", (0,)):
            self.adopt.activate(revision)
        self.assertEqual(self.transfer.bulk_create_or_update_log_router.call_count, 2)
        self.assertTrue(LogClusteringRuntime.objects.exists())

    def test_alert_drilldown_failure_restores_legacy_route(self):
        revision = self.stage()
        self.raw.side_effect = [{"list": self.rows}, {"list": self.templates}, {"list": self.rows}, {"list": []}]
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.activate(revision)
        self.assertFalse(LogClusteringRuntime.objects.exists())
        self.assert_route("old_result", 8, {"signature": "__dist_05"})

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
        self.transfer.bulk_create_or_update_log_router.assert_not_called()

    def test_unverified_routes_cannot_activate(self):
        revision = self.stage()
        self.templates.clear()
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.activate(revision)
        self.routes.pop("bklog_index_set_1_v4_pattern.__default__")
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
        self.transfer.bulk_create_or_update_log_router.assert_not_called()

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
        self.source_fields.assert_not_called()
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

    def clean_link(self, output_namespace="sample", source_namespace="input"):
        name = "bklog_index_set_1_clustering"
        self.adopt = replace(
            self.adopt,
            sink=name,
            databus=name,
            source_data_id=3,
            clustered_rt="4_bklog_index_set_1_clustered",
            pattern_rt="4_bklog_index_set_1_pattern",
        )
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

        source = ref("DataId", "raw", source_namespace)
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
            table = ref("ResultTable", rn, output_namespace)
            es = ref("ElasticSearchBinding", rn, output_namespace)
            clustering[key].update(result_table=table, es_binding=es)
            register("resulttables", {"spec": {"bizId": 4, "predefiendResultTableId": f"4_{rn}"}}, table)
            register("elasticsearchbindings", {"spec": {"data": table, "write_alias": {"Fixed": f"4_{rn}"}}}, es)
        self.api.get_datalink_resource.side_effect = lambda params, **kwargs: deepcopy(
            self.resources[params["kind"], params["namespace"], params["name"]]
        )

    def predefined_link(self):
        self.clean_link()
        self.adopt = replace(self.adopt, source_data_id=None, result_mode="append_clustered_only")
        self.source.pop("data.id")
        ref = {"kind": "ResultTable", "name": "derived", "namespace": "input", "tenant": "default"}
        self.bus["spec"].update(sources=[ref], transforms=[{"kind": "PreDefinedLogic"}])
        self.source_table = {
            "kind": "ResultTable",
            "metadata": {"name": "derived", "namespace": "input", "annotations": {"ResultTableId": "source"}},
            "spec": {"bizId": 4},
        }
        self.resources["resulttables", "input", "derived"] = self.source_table

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_predefined_result_table_without_data_id_can_adopt_sync_and_rollback(self):
        self.predefined_link()
        runtime = self.activate()
        self.assertNotIn("source_data_id", runtime.sink)
        self.assertEqual(runtime.active_config["result_mode"], "append_clustered_only")
        self.routes.clear()
        DataFlowHandler.sync_clustered_route(1, raise_exception=True)
        self.assertEqual(self.exported_route(), (self.adopt.clustered_rt, 1))
        self.adopt.rollback()
        self.assertEqual(self.exported_route(), ("old_result", 8))
        self.api.apply_datalink.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_explicit_result_mode_cannot_bypass_clean_link_data_id(self):
        self.clean_link()
        for params in (
            {"result_mode": "append"},
            {"result_mode": "append_clustered_only", "source_data_id": None},
        ):
            with self.subTest(params=params), self.assertRaises(QuixClusteringParamsInvalidException):
                replace(self.adopt, **params).preview()
        self.transfer.bulk_create_or_update_log_router.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_predefined_link_keeps_existing_data_id_checks_during_model_update(self):
        self.predefined_link()
        self.source["data.id"] = 3
        self.adopt = replace(self.adopt, source_data_id=3, result_mode=None)
        self.activate()
        op = self.handler.update({"min_members": 5})
        with patch.dict(self.source, {"data.id": 6}):
            self.assertIsNone(QuixClusteringOperationRunner(op).run())
        self.fara.update_task_parameters.assert_not_called()
        self.handler.retry(op)
        self.assertEqual(QuixClusteringOperationRunner(op).run(), POLL_INTERVAL_SECONDS)
        self.fara.update_task_parameters.assert_called_once()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_predefined_link_uses_qualified_table_name_without_explicit_id(self):
        self.predefined_link()
        self.source_table["metadata"].pop("annotations")
        self.adopt = replace(self.adopt, source_rt="4_derived")
        self.get_indexes.return_value = [{"result_table_id": "4_derived"}]
        self.assertEqual(self.activate().table_id, "4_derived")

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_predefined_link_accepts_equivalent_table_id_annotations(self):
        self.predefined_link()
        self.source_table["metadata"]["annotations"] = {"resultTableId": "source", "RESULT_TABLE_ID": "source"}
        self.assertEqual(self.activate().table_id, "source")

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_predefined_link_rejects_conflicting_ids_even_when_default_name_matches(self):
        self.predefined_link()
        self.adopt = replace(self.adopt, source_rt="4_derived")
        self.get_indexes.return_value = [{"result_table_id": "4_derived"}]
        for annotations, spec in (
            ({"resultTableId": "other"}, {}),
            ({"ResultTableId": "4_derived", "result_table_id": "other"}, {}),
            ({"resultTableId": "other"}, {"predefiendResultTableId": "4_derived"}),
        ):
            self.source_table["metadata"]["annotations"] = annotations
            with self.subTest(annotations=annotations), patch.dict(self.source_table["spec"], spec):
                with self.assertRaises(QuixClusteringParamsInvalidException):
                    self.adopt.preview()
        self.transfer.bulk_create_or_update_log_router.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_predefined_link_rejects_unrelated_source_and_task(self):
        self.predefined_link()
        revision = self.adopt.preview()["revision"]
        for target, changes in (
            (self.bus["spec"], {"transforms": [{"kind": "Clean"}]}),
            (self.bus["spec"]["sources"][0], {"kind": "DataId"}),
            (self.bus["spec"]["sources"][0], {"tenant": "other"}),
            (self.source_table["metadata"], {"annotations": {"ResultTableId": "other"}}),
            (self.source_table["spec"], {"predefinedResultTableId": "other"}),
            (self.source_table["spec"], {"bizId": 5}),
            (self.fara.get_task.return_value["runtime_key"], {"business_key": "2"}),
            (self.sink["spec"], {"raw_sink": {}}),
        ):
            with self.subTest(changes=changes), patch.dict(target, changes):
                with self.assertRaises(QuixClusteringParamsInvalidException):
                    self.adopt.stage(revision)
        self.transfer.bulk_create_or_update_log_router.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_multi_table_predefined_link_updates_only_bound_sink_and_model(self):
        self.predefined_link()
        self.get_indexes.return_value.insert(0, {"result_table_id": "other"})
        runtime = self.activate()
        self.source_fields.return_value = [{"field_name": "message"}]
        op = self.handler.update({"min_members": 5, "clustering_fields": "message"})
        self.assertEqual(self.source_fields.call_args.args[0]["result_table_id"], "source")
        self.assertEqual(self.source_fields.call_args.kwargs["bk_tenant_id"], "tenant")
        self.assertEqual(QuixClusteringOperationRunner(op).run(), POLL_INTERVAL_SECONDS)
        request = self.fara.update_task_parameters.call_args.args[0]
        self.assertEqual(request["task_id"], runtime.bkfara_task_id)
        self.fara.get_task.return_value["control_version"] = 4
        self.fara.get_task_parameters.return_value = {"control_version": 4, "training": request["training"]}
        self.assertEqual(QuixClusteringOperationRunner(op).run(), POLL_INTERVAL_SECONDS)
        (submitted,) = self.api.apply_datalink.call_args.args[0]["config"]
        self.assertEqual(submitted["metadata"], self.sink["metadata"])
        self.sink["spec"] = submitted["spec"]
        self.assertIsNone(QuixClusteringOperationRunner(op).run())
        runtime.refresh_from_db()
        self.assertEqual(runtime.table_id, "source")
        self.assertEqual(runtime.active_config["input_mapping"]["log"], "message")
        self.assertEqual(runtime.active_config["result_mode"], "append_clustered_only")
        self.api.apply_datalink.assert_called_once()
        self.fara.update_task_parameters.assert_called_once()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_multi_table_rejects_fields_only_in_index_snapshot_before_scheduling(self):
        self.predefined_link()
        self.get_indexes.return_value.append({"result_table_id": "other"})
        runtime = self.activate()
        rules = [{"fields_name": "level", "op": "=", "value": ["A"]}]
        for schema, params in (
            (["log"], {"clustering_fields": "message", "min_members": 5}),
            (["log"], {"filter_rules": rules}),
            ([], {"clustering_fields": "message"}),
        ):
            self.source_fields.return_value = [{"field_name": name} for name in schema]
            with self.subTest(schema=schema, params=params), self.assertRaises(QuixClusteringParamsInvalidException):
                self.handler.update(params)
        runtime.refresh_from_db()
        self.assertFalse(runtime.pending_config)
        self.assertFalse(LogClusteringOperation.objects.exists())
        self.delay.assert_not_called()
        self.fara.update_task_parameters.assert_not_called()
        self.api.apply_datalink.assert_not_called()

    def test_stale_snapshot_after_table_removal_cannot_authorize_model_and_input_update(self):
        self.get_indexes.return_value.append({"result_table_id": "other"})
        self.activate()
        params = {"clustering_fields": "message", "min_members": 5}
        op = self.handler.update(params)
        self.get_indexes.return_value.pop()
        self.source_fields.return_value = [{"field_name": "log"}]
        self.assertIsNone(QuixClusteringOperationRunner(op).run())
        self.assertEqual(LogClusteringOperation.objects.get().status, "failed")
        self.fara.update_task_parameters.assert_not_called()
        self.api.apply_datalink.assert_not_called()
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.handler.update(params)

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_multi_table_rechecks_fields_before_sink_write_and_retry(self):
        self.clean_link()
        self.get_indexes.return_value.append({"result_table_id": "other"})
        self.activate()
        self.source_fields.return_value = [{"field_name": "log"}, {"field_name": "level"}]
        op = self.handler.update({"filter_rules": [{"fields_name": "level", "op": "=", "value": ["A"]}]})
        self.source_fields.return_value = [{"field_name": "log"}]
        self.assertIsNone(QuixClusteringOperationRunner(op).run())
        self.assertEqual(LogClusteringOperation.objects.get().status, "failed")
        self.api.apply_datalink.assert_not_called()
        self.source_fields.return_value.append({"field_name": "level"})
        self.handler.retry(op)
        self.assertEqual(QuixClusteringOperationRunner(op).run(), POLL_INTERVAL_SECONDS)
        self.api.apply_datalink.assert_called_once()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_multi_table_uses_bound_source_on_resync_and_rejects_removal(self):
        self.clean_link()
        other = {"result_table_id": "other"}
        self.get_indexes.return_value.insert(0, other)
        runtime = self.activate()
        self.assertEqual(runtime.table_id, "source")
        self.get_indexes.return_value.reverse()
        self.routes.clear()
        DataFlowHandler.sync_clustered_route(1, raise_exception=True)
        self.assertEqual(self.exported_route(), (self.adopt.clustered_rt, 1))
        self.transfer.bulk_create_or_update_log_router.reset_mock()
        op = self.handler.update({"clustering_fields": "message"})
        self.get_indexes.return_value = [other, {"result_table_id": "another"}]
        with self.assertRaises(QuixClusteringParamsInvalidException):
            DataFlowHandler.sync_clustered_route(1, raise_exception=True)
        self.transfer.bulk_create_or_update_log_router.assert_not_called()
        self.get_indexes.assert_called_with(has_applied=True)
        self.assertIsNone(QuixClusteringOperationRunner(op).run())
        self.assertEqual(LogClusteringOperation.objects.get().status, "failed")
        self.api.apply_datalink.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_multi_table_rejects_duplicate_binding_and_multiple_bus_inputs(self):
        self.clean_link()
        self.get_indexes.return_value.append({"result_table_id": "source"})
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.preview()
        self.get_indexes.return_value[1] = {"result_table_id": "other"}
        self.bus["spec"]["sources"].append({"kind": "DataId", "name": "other"})
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.preview()
        self.transfer.bulk_create_or_update_log_router.assert_not_called()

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
        result, template, drill, alert = [call.args[0] for call in self.raw.call_args_list]
        self.assertEqual(alert["query_list"][0]["conditions"]["field_list"][0]["field_name"], "__dist_05")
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
        self.transfer.bulk_create_or_update_log_router.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_clean_link_allows_outputs_in_source_namespace(self):
        self.clean_link(output_namespace="input")
        self.activate()
        self.adopt.rollback()
        self.assertFalse(LogClusteringRuntime.objects.exists())

        self.transfer.reset_mock()
        runtime = self.activate()
        op = self.handler.update({"clustering_fields": "message"})
        runner = QuixClusteringOperationRunner(op)
        self.assertEqual(runner.run(), POLL_INTERVAL_SECONDS)
        expected = deepcopy(self.sink)
        expected.pop("status")
        expected["spec"]["clustering"]["binding"]["input_mapping"]["log"] = "message"
        self.assertEqual(self.api.apply_datalink.call_args.args[0]["config"], [expected])
        self.sink["spec"] = expected["spec"]
        self.assertIsNone(runner.run())
        runtime.refresh_from_db()
        self.assertEqual(runtime.active_config["result_mode"], "append_clustered_only")

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_clean_link_allows_outputs_in_business_namespace_when_source_in_sink_namespace(self):
        self.clean_link(output_namespace="biz_ns", source_namespace="sample")
        self.activate()
        self.adopt.rollback()
        self.assertFalse(LogClusteringRuntime.objects.exists())

        self.transfer.reset_mock()
        runtime = self.activate()
        op = self.handler.update({"clustering_fields": "message"})
        runner = QuixClusteringOperationRunner(op)
        self.assertEqual(runner.run(), POLL_INTERVAL_SECONDS)
        expected = deepcopy(self.sink)
        expected.pop("status")
        expected["spec"]["clustering"]["binding"]["input_mapping"]["log"] = "message"
        self.assertEqual(self.api.apply_datalink.call_args.args[0]["config"], [expected])
        self.sink["spec"] = expected["spec"]
        self.assertIsNone(runner.run())
        runtime.refresh_from_db()
        self.assertEqual(runtime.active_config["result_mode"], "append_clustered_only")

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_clean_link_rejects_invalid_output_namespaces(self):
        self.clean_link(output_namespace="biz_ns")
        for invalid in ("", None):
            with (
                self.subTest(invalid=invalid),
                patch.dict(self.sink["spec"]["clustering"]["result"]["result_table"], {"namespace": invalid}),
                self.assertRaises(QuixClusteringParamsInvalidException),
            ):
                self.adopt.preview()

        self.clean_link(output_namespace="input")
        revision = self.adopt.preview()["revision"]
        pattern = "bklog_index_set_1_pattern"
        es = self.resources["elasticsearchbindings", "input", pattern]
        for target, changes in (
            (self.sink["spec"]["clustering"]["pattern_store"]["result_table"], {"namespace": "sample"}),
            (self.sink["spec"]["clustering"]["pattern_store"]["es_binding"], {"namespace": "sample"}),
            (es["spec"]["data"], {"namespace": "sample"}),
        ):
            with (
                self.subTest(changes=changes),
                patch.dict(target, changes),
                self.assertRaises(QuixClusteringParamsInvalidException),
            ):
                self.adopt.stage(revision)
        # 即使 pattern 侧两项同时指向 sink 所在命名空间，也禁止与 clustered 跨命名空间混用。
        sample_table = deepcopy(self.resources["resulttables", "input", pattern])
        sample_table["metadata"]["namespace"] = "sample"
        sample_es = deepcopy(es)
        sample_es["metadata"]["namespace"] = "sample"
        sample_es["spec"]["data"]["namespace"] = "sample"
        self.resources["resulttables", "sample", pattern] = sample_table
        self.resources["elasticsearchbindings", "sample", pattern] = sample_es
        with (
            patch.dict(self.sink["spec"]["clustering"]["pattern_store"]["result_table"], {"namespace": "sample"}),
            patch.dict(self.sink["spec"]["clustering"]["pattern_store"]["es_binding"], {"namespace": "sample"}),
            self.assertRaises(QuixClusteringParamsInvalidException),
        ):
            self.adopt.stage(revision)

    def test_adoption_allows_empty_legacy_signature_pattern_rt(self):
        for legacy_pattern_rt in ("", None):
            with self.subTest(legacy_pattern_rt=legacy_pattern_rt):
                self.transfer.reset_mock()
                self.config.signature_pattern_rt = legacy_pattern_rt
                self.config.save(update_fields=["signature_pattern_rt"])
                self.activate()
                self.adopt.rollback()
                self.assertFalse(LogClusteringRuntime.objects.exists())

        self.config.signature_pattern_rt = "patterns"
        self.config.save(update_fields=["signature_pattern_rt"])
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.preview()

        self.config.signature_pattern_rt = ""
        self.config.clustered_rt = "result"
        self.config.save(update_fields=["signature_pattern_rt", "clustered_rt"])
        with self.assertRaises(QuixClusteringParamsInvalidException):
            self.adopt.preview()

    def test_adoption_uses_space_biz_id_for_routes_and_samples(self):
        for space_uid, expected_biz_id, config_biz_id in (
            ("bkcc__99", 99, 100),
            ("bkci__demo-space", -200, 101),
        ):
            with self.subTest(space_uid=space_uid):
                self.transfer.reset_mock()
                self.raw.reset_mock()
                self.index.space_uid = space_uid
                self.index.save(update_fields=["space_uid"])
                self.config.bk_biz_id = config_biz_id
                self.config.save(update_fields=["bk_biz_id"])
                self.route_biz_id = expected_biz_id
                with patch(MODULE + "adoption.space_uid_to_bk_biz_id", return_value=expected_biz_id):
                    self.activate()
                    self.assertTrue(
                        all(call.args[0]["bk_biz_id"] == expected_biz_id for call in self.raw.call_args_list)
                    )
                    DataFlowHandler.sync_clustered_route(1, raise_exception=True)
                    self.adopt.rollback()
                    self.assertFalse(LogClusteringRuntime.objects.exists())
                    DataFlowHandler.sync_clustered_route(1, raise_exception=True)

        with (
            patch(MODULE + "adoption.space_uid_to_bk_biz_id", return_value=0),
            self.assertRaises(QuixClusteringParamsInvalidException),
        ):
            self.adopt.preview()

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

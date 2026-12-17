import datetime
from copy import deepcopy
from unittest.mock import MagicMock, Mock, patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from apps.log_clustering.constants import (
    ClusteringOperationStatusEnum,
    ClusteringOperationTypeEnum,
    ClusteringRuntimePhaseEnum,
)
from apps.exceptions import ApiRequestError, ValidationError
from apps.log_clustering.exceptions import QuixClusteringConfigInvalidException
from apps.log_clustering.handlers.quix.adapter import build_clustering_config
from apps.log_clustering.handlers.quix.handler import QuixClusteringHandler
from apps.log_clustering.handlers.quix.operation import (
    POLL_INTERVAL_SECONDS,
    WAIT_TIMEOUT_SECONDS,
    QuixClusteringOperationRunner,
)
from apps.log_clustering.models import ClusteringConfig, LogClusteringOperation, LogClusteringRuntime
from apps.log_databus.constants import STORAGE_CLUSTER_TYPE
from apps.log_databus.exceptions import ClusteringSourceTimeMismatch
from apps.log_databus.handlers.collector_scenario import CollectorScenario
from apps.log_databus.handlers.etl_storage import EtlStorage
from apps.log_search.models import LogIndexSet

INDEX_SET_ID = 42
TASK_ID = "task-uuid"
KAFKA = {"cluster_ref": "quix-e2e", "input_topic": f"lc-{TASK_ID}-in", "partitions": 2}
QUIX_CONFIG = {
    "profile": "test-clustering-es",
    "recovery_resource": {"kind": "ElasticSearch", "namespace": "bklog", "name": "context_es"},
    "runtime_cluster": {"kind": "DatabusCluster", "namespace": "quix", "name": "quix-runtime"},
    "state_index": "log-clustering-42-state",
}
SET_RESULT = {
    "attached": True,
    "applied_scope": "datalink",
    "sink": {"tenant": "system", "namespace": "bklog", "name": "bkm_lcs_1001_abc"},
    "databus": {"tenant": "system", "namespace": "bklog", "name": "bklog_databus"},
}
ADOPTED_STATUS = {
    "ready": True,
    "enabled": True,
    "sink_phase": "Ok",
    "errors": [],
}
STORAGE_CLUSTER_ID = 3


def legacy_time_table():
    builtin = CollectorScenario.get_instance("row").get_built_in_config("7.10", "bk_log_text")
    primary_time = dict(builtin["time_field"], default_value=None, is_disabled=False)
    old_time = dict(deepcopy(primary_time), field_name="time", tag="timestamp", default_value="")
    return {
        "field_list": [*builtin["fields"], primary_time, old_time],
        "option": builtin["option"],
    }


class TestTransferAdaptorCleanMapping(TestCase):
    def setUp(self):
        from apps.log_databus.handlers.collector_scenario import CollectorScenario

        builtin = CollectorScenario.get_instance("row").get_built_in_config("7.10", "bk_log_text")
        self.time_field = builtin["time_field"]
        self.fields = [*builtin["fields"], self.time_field]
        self.source = {
            "result_table": {"field_list": self.fields, "option": builtin["option"]},
            "es_version": "7.10",
            "es_storage_config": {"unique_field_list": ["serverIp"], "timezone": 0, "json_field_list": []},
        }
        self.collector = Mock(collector_scenario_id="row", etl_config="bk_log_text")
        self.collector.get_bk_biz_id.return_value = 2

    def build_option(self, collector, source):
        from apps.log_databus.constants import STORAGE_CLUSTER_TYPE, MetadataTypeEnum
        from apps.log_databus.handlers.collector_scenario import CollectorScenario
        from apps.log_databus.handlers.etl_storage import EtlStorage

        table = source["result_table"]
        etl = EtlStorage.get_instance(collector.etl_config)
        form = etl.parse_result_table_config(deepcopy(table))
        fields = [
            f
            for f in form["fields"]
            if not f["is_built_in"] and f.get("option", {}).get("metadata_type") != MetadataTypeEnum.PATH.value
        ]
        if table["option"].get("separator_configs"):
            form["etl_params"]["path_regexp"] = table["option"]["separator_configs"][0]["separator_regexp"]
        builtin = CollectorScenario.get_instance("row").get_built_in_config("7.10", collector.etl_config)
        return etl._build_save_config(
            fields, form["etl_params"], builtin, "7.10", True, STORAGE_CLUSTER_TYPE, table, source
        )["option"]["log_v4_data_link"]

    def test_clean_reads_historical_source_keys(self):
        ip = next(field for field in self.fields if field["field_name"] == "serverIp")
        ip["alias_name"] = "legacy_ip"
        next(field for field in self.fields if field["field_name"] == "iterationIndex")["alias_name"] = ""
        self.time_field["alias_name"] = "legacy_time"
        self.fields.append(dict(ip, field_name="log", alias_name="legacy_text"))
        option = self.build_option(self.collector, self.source)
        assignments = {
            (rule["input_id"], rule["output_id"]): rule["operator"]["key_index"]
            for rule in option["clean_rules"]
            if rule["operator"]["type"] == "assign"
        }
        self.assertEqual(assignments["json_data", "serverIp"], "legacy_ip")
        self.assertEqual(assignments["iter_item", "iterationIndex"], "iterationIndex")
        self.assertEqual(assignments["json_data", "dtEventTimeStamp"], "legacy_time")
        self.assertEqual(assignments["iter_item", "log"], "legacy_text")
        self.assertEqual(option["es_storage_config"]["unique_field_list"], ["serverIp"])

    def test_clean_reads_active_parser_input_independently_of_retained_log(self):
        from apps.log_databus.handlers.collector_scenario import CollectorScenario
        from apps.log_databus.handlers.etl_storage import EtlStorage

        for config, params, operator, sample in (
            ("bk_log_json", {}, "json_de", '{"level":"warning"}'),
            ("bk_log_regexp", {"separator_regexp": "(?P<level>.+)"}, "regex", "warning"),
            ("bk_log_delimiter", {"separator": "|"}, "split_str", "warning|message"),
        ):
            self.collector.etl_config = config
            builtin = CollectorScenario.get_instance("row").get_built_in_config("7.10", config)
            table = EtlStorage.get_instance(config).get_result_table_config(
                [], dict(params, retain_original_text=True), builtin, es_version="7.10"
            )
            for source_key in ("payload", "body.raw", "data"):
                with self.subTest(config=config, source_key=source_key):
                    table["option"]["separator_node_source"] = source_key
                    rules = self.build_option(self.collector, dict(self.source, result_table=table))["clean_rules"]
                    parser = next(rule for rule in rules if rule["output_id"] == "bk_separator_object")
                    self.assertEqual(parser["operator"]["type"], operator)
                    read = next(rule for rule in rules if rule["output_id"] == parser["input_id"])
                    self.assertEqual((read["input_id"], read["operator"]["type"]), ("iter_item", "get"))
                    self.assertEqual(read["operator"]["key_index"], [{"type": "key", "value": source_key}])
                    item = {"data": "original log", source_key: sample}
                    self.assertEqual(item[read["operator"]["key_index"][0]["value"]], sample)
                    raw = next(rule for rule in rules if rule["output_id"] == "log")
                    self.assertEqual(raw["operator"]["key_index"], "data")
            for invalid in (None, "", ["payload"]):
                with self.subTest(config=config, invalid=invalid):
                    table["option"]["separator_node_source"] = invalid
                    with self.assertRaises(ValidationError):
                        self.build_option(self.collector, dict(self.source, result_table=table))

    def test_clean_restores_path_capture_rules_from_active_table(self):
        from apps.log_databus.handlers.collector_scenario import CollectorScenario
        from apps.log_databus.handlers.etl_storage import EtlStorage

        regex = r"/srv/(?P<service_name>[^/]+)/(?P<instance>[^/]+)\.log$"
        for config, params in (
            ("bk_log_text", {}),
            ("bk_log_json", {}),
            ("bk_log_regexp", {"separator_regexp": "(?P<level>.+)"}),
            ("bk_log_delimiter", {"separator": "|"}),
        ):
            with self.subTest(config=config):
                etl = EtlStorage.get_instance(config)
                builtin = CollectorScenario.get_instance("row").get_built_in_config("7.10", config)
                table = etl.get_result_table_config([], params, builtin, es_version="7.10")
                etl.add_metadata_path_configs(regex, table)
                self.collector.etl_config = config
                rules = self.build_option(self.collector, dict(self.source, result_table=table))["clean_rules"]
                path_rules = [rule for rule in rules if rule["output_id"] == etl.path_separator_node_name]
                self.assertEqual(len(path_rules), 1)
                self.assertEqual(path_rules[0]["operator"], {"type": "regex", "regex": regex})
                self.assertTrue(
                    any(
                        rule["input_id"] == "json_data"
                        and rule["output_id"] == path_rules[0]["input_id"]
                        and rule["operator"].get("key_index") == [{"type": "key", "value": "filename"}]
                        for rule in rules
                    )
                )
                for name in ("service_name", "instance"):
                    outputs = [rule for rule in rules if rule["output_id"] == name]
                    self.assertEqual(len(outputs), 1)
                    self.assertEqual(outputs[0]["input_id"], etl.path_separator_node_name)
                    self.assertEqual(outputs[0]["operator"]["type"], "assign")
                    self.assertEqual(outputs[0]["operator"]["key_index"], name)

    def test_conversion_rejects_unrepresented_path_separator(self):
        from apps.log_databus.handlers.etl_storage import EtlStorage

        table = self.source["result_table"]
        EtlStorage.get_instance("bk_log_text").add_metadata_path_configs(r"/(?P<service_name>[^/]+)/", table)
        separators = table["option"]["separator_configs"]
        separators.append(dict(separators[0], separator_node_source="another_path"))
        with self.assertRaises(ValidationError):
            self.build_option(self.collector, self.source)

    def test_default_time_unit_matches_metadata(self):
        baseline = self.build_option(self.collector, self.source)
        self.time_field["option"]["timestamp_unit"] = "s"
        self.assertEqual(self.build_option(self.collector, self.source), baseline)
        self.time_field["option"]["timestamp_unit"] = "ms"
        with self.assertRaises(ValidationError):
            self.build_option(self.collector, self.source)

    def test_explicit_legacy_time_uses_the_same_collection_time_after_resave(self):
        table = legacy_time_table()
        rules = self.build_option(self.collector, {"result_table": table})["clean_rules"]
        time_rules = {rule["output_id"]: rule for rule in rules if rule["output_id"] in {"time", "dtEventTimeStamp"}}
        for name in ("time", "dtEventTimeStamp"):
            rule = time_rules[name]
            self.assertEqual(rule["input_id"], "json_data")
            self.assertEqual(rule["operator"]["key_index"], "utctime")
            self.assertEqual(
                rule["operator"]["in_place_time_parsing"],
                {
                    "from": {"format": "%Y-%m-%d %H:%M:%S", "zone": 0},
                    "interval_format": None,
                    "to": "millis",
                    "now_if_parse_failed": True,
                },
            )

    def test_explicit_legacy_time_rejects_changed_input_or_parsing(self):
        for key, value in (
            ("alias_name", "other_timestamp"),
            ("time_zone", 8),
            ("time_format", "epoch_millis"),
            ("timestamp_unit", "ms"),
            ("real_path", "bk_separator_object.event_time"),
        ):
            with self.subTest(key=key):
                table = legacy_time_table()
                old_time = table["field_list"][-1]
                field_config = old_time if key == "alias_name" else old_time["option"]
                field_config[key] = value
                with self.assertRaisesRegex(ClusteringSourceTimeMismatch, "清洗字段 time"):
                    self.build_option(self.collector, {"result_table": table})

    def test_metadata_default_time_without_extraction_options_can_be_resaved(self):
        table = legacy_time_table()
        old_time = table["field_list"][-1]
        old_time.update(alias_name="", option={"es_type": "date", "es_format": "epoch_millis"})
        self.assertTrue(self.build_option(self.collector, {"result_table": table})["clean_rules"])


def create_enable_operation():
    _, operation = LogClusteringRuntime.start_operation(
        INDEX_SET_ID,
        ClusteringOperationTypeEnum.ENABLE.value,
        {},
        defaults={
            "bk_biz_id": 2,
            "collector_config_id": 10,
            "table_id": "2_bklog.demo",
            "bk_data_id": 1001,
            "phase": ClusteringRuntimePhaseEnum.ENABLING.value,
            "pending_config": build_clustering_config("log", []),
            "state_index": "log-clustering-42-state",
        },
    )
    return operation


class TestQuixWorkerRegistration(SimpleTestCase):
    def test_worker_loads_operation_and_recovery_tasks(self):
        from config import celery_app

        module = "apps.log_clustering.tasks.quix"
        self.assertIn(module, celery_app.loader.default_modules)
        celery_app.loader.import_default_modules()
        self.assertIn(f"{module}.run_quix_clustering_operation", celery_app.tasks)
        self.assertIn(f"{module}.resume_stale_quix_clustering_operations", celery_app.tasks)


class TestQuixEnableRunner(TestCase):
    def setUp(self):
        LogIndexSet.objects.create(
            index_set_id=INDEX_SET_ID, space_uid="bkcc__2", storage_cluster_id=STORAGE_CLUSTER_ID
        )
        self.operation = create_enable_operation()
        self.bkfara = MagicMock()
        self.bkfara.create_task.return_value = {"task_id": TASK_ID}
        self.bkfara.get_task.return_value = {
            "status": "READY",
            "trained_model_ref": {"uri": "model"},
            "control_version": 1,
            "current_generation": 1,
        }
        self.bkfara.get_clustering.return_value = {
            "runtime_status": {"ready": True},
            "state": "RUNNING",
            "target_model_ref": {"uri": "model"},
            "all_ready_model_ref": {"uri": "model"},
            "kafka": KAFKA,
            "input_revision": 1,
        }
        self.transfer = MagicMock()
        self.transfer.get_data_id.return_value = {"mq_config": {"cluster_config": {"cluster_id": 21}}}
        self.transfer.set_log_clustering_config.return_value = SET_RESULT
        self.transfer.get_log_clustering_status.return_value = ADOPTED_STATUS
        for target, value in (
            ("apps.log_clustering.handlers.quix.operation.BkFaraApi", self.bkfara),
            ("apps.log_clustering.handlers.quix.operation.get_quix_config", Mock(return_value=QUIX_CONFIG)),
            ("apps.log_clustering.handlers.quix.operation.TransferApi", self.transfer),
            ("apps.log_clustering.handlers.quix.operation.LogIndexSet.set_tag", Mock()),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_operation(self):
        return QuixClusteringOperationRunner(self.operation.operation_id).run()

    def test_source_not_ready_waits_before_creating_task(self):
        self.operation.request_snapshot["prepare_source"] = True
        self.operation.save()
        self.transfer.get_log_clustering_status.return_value = {"consumer": "v4", "ready": False}
        self.assertIsNotNone(self.run_operation())
        self.bkfara.create_task.assert_not_called()
        self.transfer.operate_log_clustering.assert_not_called()
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.step, "prepare_source")

    def test_source_metadata_error_keeps_retrying(self):
        self.operation.request_snapshot["prepare_source"] = True
        self.operation.save()
        self.transfer.get_log_clustering_status.side_effect = TimeoutError("metadata timed out")

        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS * 2)
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.status, ClusteringOperationStatusEnum.RUNNING.value)
        self.assertIsNotNone(self.operation.next_retry_at)
        self.bkfara.create_task.assert_not_called()

    @patch("apps.log_clustering.handlers.quix.operation.CollectorConfig.objects.get")
    @patch("apps.log_databus.handlers.collector.CollectorHandler.get_instance")
    def test_source_time_mismatch_fails_immediately_and_is_visible_in_access_status(self, handler_get, collector_get):
        table = legacy_time_table()
        table["field_list"][-1]["alias_name"] = "other_timestamp"
        collector_get.return_value.etl_config = "bk_log_text"
        handler = handler_get.return_value
        handler.get_fields_dict.return_value = {}

        def build_clean_config(*, is_update, params):
            builtin = CollectorScenario.get_instance("row").get_built_in_config("7.10", params["etl_config"])
            EtlStorage.get_instance(params["etl_config"])._build_save_config(
                params["fields"],
                params["etl_params"],
                builtin,
                "7.10",
                True,
                STORAGE_CLUSTER_TYPE,
                table,
                params["resave_v4_source"],
            )

        handler.create_or_update_clean_config.side_effect = build_clean_config
        self.transfer.get_log_clustering_status.return_value = {
            "consumer": "transfer",
            "ready": True,
            "result_table": table,
        }
        self.operation.request_snapshot["prepare_source"] = True
        self.operation.save()

        self.assertIsNone(self.run_operation())
        self.bkfara.create_task.assert_not_called()
        self.operation.refresh_from_db()
        self.assertIsNone(self.operation.next_retry_at)
        self.assertEqual(self.operation.retry_count, 1)
        self.assertEqual(self.operation.status, ClusteringOperationStatusEnum.FAILED.value)
        index_set = LogIndexSet.objects.get(index_set_id=INDEX_SET_ID)
        access = QuixClusteringHandler(index_set).get_access_status()
        self.assertEqual(access["flow_create"], {"status": "FAILED", "message": self.operation.last_error})
        self.assertIn("清洗字段 time 的取值或时间配置已变化", access["flow_create"]["message"])
        self.assertEqual(access["flow_run"]["status"], "PENDING")

    @patch("apps.log_clustering.handlers.quix.operation.CollectorConfig.objects.get")
    def test_first_enable_on_ordinary_cluster_sends_explicit_clustering_target(self, collector_get):
        collector_get.return_value.pk = 10
        self.create_clustering_config()
        self.operation.request_snapshot["prepare_source"] = True
        self.operation.save(update_fields=["request_snapshot"])
        self.transfer.get_log_clustering_status.side_effect = [
            {"consumer": "v4", "ready": True, "prepared": True},
            {"consumer": "v4", "databus_placement": "ordinary"},
            ADOPTED_STATUS,
        ]

        self.assertIsNone(self.run_operation())

        self.operation.refresh_from_db()
        self.assertEqual(self.operation.status, ClusteringOperationStatusEnum.SUCCESS.value)
        payload = self.transfer.set_log_clustering_config.call_args.args[0]
        self.assertEqual(payload["runtime_cluster"], QUIX_CONFIG["runtime_cluster"])
        self.assertEqual(
            {**self.operation.request_payloads["metadata_set"], "operation_seq": self.operation.pk}, payload
        )
        self.assertEqual(self.transfer.get_log_clustering_status.call_args_list[1].args[0]["source_data_id"], 1001)

    def test_first_enable_on_clustering_cluster_keeps_existing_assignment(self):
        self.operation.request_snapshot["prepare_source"] = True
        self.operation.save(update_fields=["request_snapshot"])
        self.transfer.get_log_clustering_status.return_value = {"consumer": "v4", "databus_placement": "clustering"}
        runner = QuixClusteringOperationRunner(self.operation.operation_id)
        runner._step_create_task()
        runner._step_metadata_set()

        self.assertNotIn("runtime_cluster", self.transfer.set_log_clustering_config.call_args.args[0])

    def test_first_enable_on_ordinary_cluster_requires_a_target(self):
        self.operation.request_snapshot["prepare_source"] = True
        self.operation.save(update_fields=["request_snapshot"])
        self.transfer.get_log_clustering_status.return_value = {"consumer": "v4", "databus_placement": "ordinary"}
        runner = QuixClusteringOperationRunner(self.operation.operation_id)
        runner.quix_config = {"profile": QUIX_CONFIG["profile"]}
        runner._step_create_task()

        with self.assertRaisesMessage(QuixClusteringConfigInvalidException, "runtime_cluster is required"):
            runner._step_metadata_set()

        self.transfer.set_log_clustering_config.assert_not_called()

    @patch("apps.log_clustering.handlers.quix.operation.CollectorConfig.objects.get")
    @patch("apps.log_databus.handlers.collector.CollectorHandler.get_instance")
    def test_prepare_transfer_adaptor_uses_existing_text_etl(self, handler_get, collector_get):
        from apps.log_databus.handlers.collector_scenario import CollectorScenario

        builtin = CollectorScenario.get_instance("row").get_built_in_config("7.10", "bk_log_text")
        collector_get.return_value.collector_scenario_id = "row"
        collector_get.return_value.etl_config = "bk_log_text"
        collector_get.return_value.get_bk_biz_id.return_value = 2
        store = {"unique_field_list": ["gseIndex"], "timezone": 0, "json_field_list": []}
        fields = [*builtin["fields"], builtin["time_field"]]
        self.transfer.get_log_clustering_status.return_value = {
            "consumer": "v4",
            "ready": True,
            "prepared": False,
            "es_version": "7.10",
            "source_revision": "snapshot",
            "es_storage_config": store,
            "result_table": {"field_list": fields, "option": builtin["option"]},
        }
        collector_get.return_value.pk = 17
        handler_get.return_value.get_fields_dict.return_value = {}
        runner = QuixClusteringOperationRunner(self.operation.operation_id)
        self.assertFalse(runner._step_prepare_source())
        handler = handler_get.return_value
        save = handler.create_or_update_clean_config
        self.assertTrue(save.call_args.kwargs["is_update"])
        self.assertEqual(save.call_args.kwargs["params"]["resave_v4_source"]["es_storage_config"], store)
        self.assertFalse(runner._step_prepare_source())
        save.assert_called_once()
        self.bkfara.create_task.assert_not_called()
        self.transfer.get_log_clustering_status.return_value = {"consumer": "v4", "ready": True, "prepared": True}
        self.assertTrue(runner._step_prepare_source())
        save.assert_called_once()

    @patch("apps.log_clustering.handlers.quix.operation.CollectorConfig.objects.get")
    @patch("apps.log_databus.handlers.collector.CollectorHandler.get_instance")
    def test_transfer_switch_precedes_task_creation(self, handler_get, collector_get):
        from apps.log_databus.handlers.collector_scenario import CollectorScenario

        collector_get.return_value.pk = 10
        collector_get.return_value.etl_config = "bk_log_text"
        handler_get.return_value.get_fields_dict.return_value = {}
        builtin = CollectorScenario.get_instance("row").get_built_in_config("7.10", "bk_log_text")
        transfer = {
            "consumer": "transfer",
            "ready": True,
            "prepared": False,
            "source_revision": "transfer-snapshot",
            "result_table": {"field_list": [*builtin["fields"], builtin["time_field"]], "option": builtin["option"]},
        }
        self.transfer.get_log_clustering_status.return_value = transfer
        self.operation.request_snapshot["prepare_source"] = True
        self.operation.save()
        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        save = handler_get.return_value.create_or_update_clean_config
        self.assertEqual(save.call_args.kwargs["params"]["resave_v4_source"], transfer)
        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.transfer.get_log_clustering_status.return_value = {"consumer": "v4", "ready": False}
        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.bkfara.create_task.assert_not_called()
        pending_cleanup = {
            "consumer": "v4",
            "ready": True,
            "prepared": True,
            "transfer_cleanup_pending": True,
            "source_revision": "ready-snapshot",
            "option": {},
        }
        self.transfer.get_log_clustering_status.return_value = pending_cleanup
        self.transfer.operate_log_clustering.return_value = {"prepared": False}
        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.bkfara.create_task.assert_not_called()
        self.transfer.get_log_clustering_status.side_effect = [
            pending_cleanup,
            {"consumer": "v4", "databus_placement": "ordinary"},
            ADOPTED_STATUS,
        ]
        self.transfer.operate_log_clustering.return_value = {"prepared": True}
        self.run_operation()
        self.bkfara.create_task.assert_called_once()
        self.assertEqual(
            self.transfer.set_log_clustering_config.call_args.args[0]["runtime_cluster"], QUIX_CONFIG["runtime_cluster"]
        )
        save.assert_called_once()

    @patch("apps.log_clustering.tasks.quix.run_quix_clustering_operation.delay")
    @patch("apps.log_clustering.handlers.quix.operation.CollectorConfig.objects.get")
    @patch("apps.log_databus.handlers.collector.CollectorHandler.get_instance")
    @patch("apps.log_clustering.handlers.quix.operation.BaseIndexSetHandler.sync_router")
    def test_retry_resumes_adopted_clean_and_publishes_routes(
        self, sync_router, collector_handler, collector_get, delay
    ):
        self.create_clustering_config()
        self.operation.request_snapshot.update(prepare_source=True, source_clean_saved=True)
        self.operation.status = ClusteringOperationStatusEnum.FAILED.value
        self.operation.step = "prepare_source"
        self.operation.save()
        collector_get.return_value.pk = self.operation.index_set_id
        readback = {
            "consumer": "v4",
            "ready": True,
            "prepared": True,
            "transfer_cleanup_pending": True,
            "source_revision": "adopted-clean",
            "option": {},
        }
        self.transfer.get_log_clustering_status.side_effect = [
            readback,
            {"consumer": "v4", "databus_placement": "ordinary"},
            {"ready": False},
            ADOPTED_STATUS,
        ]
        self.transfer.operate_log_clustering.return_value = {"prepared": True}

        index_set = LogIndexSet.objects.get(index_set_id=INDEX_SET_ID)
        with self.captureOnCommitCallbacks(execute=True):
            QuixClusteringHandler(index_set).retry(self.operation.operation_id)
        delay.assert_called_once_with(self.operation.operation_id)
        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.step, "register_query_routes")
        self.transfer.bulk_create_or_update_log_router.assert_not_called()
        collector_handler.assert_not_called()
        self.transfer.operate_log_clustering.assert_called_once()
        self.assertEqual(self.transfer.operate_log_clustering.call_args.args[0]["action"], "prepare_source")
        self.bkfara.create_task.assert_called_once()
        self.transfer.set_log_clustering_config.assert_called_once()
        self.assertEqual(
            self.transfer.set_log_clustering_config.call_args.args[0]["runtime_cluster"], QUIX_CONFIG["runtime_cluster"]
        )

        self.assertIsNone(self.run_operation())
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.status, ClusteringOperationStatusEnum.SUCCESS.value)
        self.assertEqual(LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID).phase, "running")
        self.assertTrue(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).access_finished)
        labels = [call.args[0]["data_label"] for call in self.transfer.bulk_create_or_update_log_router.call_args_list]
        self.assertEqual(labels, ["bklog_index_set_42_clustered", "bklog_index_set_42_pattern"])
        self.bkfara.create_task.assert_called_once()
        self.transfer.set_log_clustering_config.assert_called_once()
        sync_router.assert_called_once()

    def test_append_mode_is_forwarded_from_saved_config_on_retry(self):
        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        runtime.pending_config["result_mode"] = "append"
        runtime.save()
        runner = QuixClusteringOperationRunner(self.operation.operation_id)
        runner._step_create_task()
        runner._step_metadata_set()
        params = self.transfer.set_log_clustering_config.call_args.args[0]
        self.assertEqual(params["result_mode"], "append")
        self.assertNotIn("runtime_cluster", params)
        self.assertEqual(params["pattern_store"]["table_id"], "2_bklog.index_set_42_pattern")
        self.assertEqual(params["result_store"], {"table_id": "2_bklog.index_set_42_clustered"})
        runner._step_metadata_set()
        self.assertEqual(self.transfer.set_log_clustering_config.call_args.args[0], params)

    def test_metadata_retry_preserves_previously_saved_runtime_cluster(self):
        runner = QuixClusteringOperationRunner(self.operation.operation_id)
        runner._step_create_task()
        runner._step_metadata_set()
        operation = LogClusteringOperation.objects.get(pk=self.operation.pk)
        saved = operation.request_payloads["metadata_set"]
        saved["runtime_cluster"] = QUIX_CONFIG["runtime_cluster"]
        operation.save(update_fields=["request_payloads"])

        QuixClusteringOperationRunner(self.operation.operation_id)._step_metadata_set()

        self.assertEqual(
            self.transfer.set_log_clustering_config.call_args.args[0], {**saved, "operation_seq": operation.pk}
        )

    def test_old_metadata_and_route_retries_ignore_snapshot_cluster(self):
        runner = QuixClusteringOperationRunner(self.operation.operation_id)
        runner._step_create_task()
        runner._step_metadata_set()
        snapshot = runner.operation.request_payloads["metadata_set"]
        snapshot["pattern_store"]["cluster_id"] = STORAGE_CLUSTER_ID
        snapshot["result_mode"] = "append"
        snapshot["result_store"] = {"table_id": "2_bklog.index_set_42_clustered", "cluster_id": STORAGE_CLUSTER_ID}
        runner.operation.save(update_fields=["request_payloads"])
        LogIndexSet.objects.filter(index_set_id=INDEX_SET_ID).update(storage_cluster_id=STORAGE_CLUSTER_ID + 1)
        retry = QuixClusteringOperationRunner(self.operation.operation_id)
        retry._step_metadata_set()
        payload = self.transfer.set_log_clustering_config.call_args.args[0]
        self.assertEqual(payload["operation_seq"], self.operation.pk)
        for key in ("pattern_store", "result_store"):
            self.assertNotIn("cluster_id", payload[key])
        self.assertTrue(retry._step_register_query_routes())
        self.assertEqual(self.transfer.bulk_create_or_update_log_router.call_count, 2)
        for call in self.transfer.bulk_create_or_update_log_router.call_args_list:
            route = call.args[0]["table_info"][0]
            self.assertNotIn("cluster_id", route)
            self.assertTrue(route["follow_origin_storage"])
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.request_payloads["metadata_set"], snapshot)

    def test_store_tables_declare_names_only(self):
        runner = QuixClusteringOperationRunner(self.operation.operation_id)
        runner._step_create_task()
        runner._step_metadata_set()
        params = self.transfer.set_log_clustering_config.call_args.args[0]
        self.assertEqual(params["pattern_store"], {"table_id": "2_bklog.index_set_42_pattern"})
        self.assertNotIn("result_store", params)
        self.assertNotIn("recovery_resource", params)
        self.assertNotIn("state_index", params["binding"])

    def create_clustering_config(self):
        ClusteringConfig.objects.create(
            index_set_id=INDEX_SET_ID,
            bk_biz_id=2,
            min_members=1,
            max_dist_list="0.5",
            predefined_varibles="",
            delimeter="",
            max_log_length=1000,
            clustering_fields="log",
            access_finished=False,
        )

    def test_canceled_operation_is_not_restarted_by_stale_runner(self):
        runner = QuixClusteringOperationRunner(self.operation.operation_id)
        LogClusteringOperation.objects.filter(pk=self.operation.pk).update(
            status=ClusteringOperationStatusEnum.CANCELED.value
        )

        self.assertIsNone(runner.run())

        self.bkfara.create_task.assert_not_called()
        self.assertEqual(
            LogClusteringOperation.objects.get(pk=self.operation.pk).status,
            ClusteringOperationStatusEnum.CANCELED.value,
        )

    def test_binding_available_before_workers_ready(self):
        self.bkfara.get_task.return_value.update(status="TRAINING", trained_model_ref=None)
        self.bkfara.get_clustering.return_value.update(state="STARTING", all_ready_model_ref=None)
        self.assertIsNone(self.run_operation())
        self.transfer.set_log_clustering_config.assert_called_once()
        self.assertEqual(LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID).phase, "running")

    def test_source_kafka_is_pinned_across_create_retry_and_metadata_set(self):
        self.bkfara.create_task.side_effect = [ApiRequestError("timeout"), {"task_id": TASK_ID}]
        self.run_operation()
        self.transfer.get_data_id.return_value = {"mq_config": {"cluster_config": {"cluster_id": 22}}}
        self.bkfara.get_clustering.return_value["runtime_status"]["ready"] = False
        self.run_operation()
        self.transfer.set_log_clustering_config.assert_not_called()
        self.bkfara.get_clustering.return_value["runtime_status"]["ready"] = True
        self.run_operation()
        self.transfer.get_data_id.assert_called_once_with(
            {"bk_data_id": 1001, "no_request": True},
            bk_tenant_id=LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID).bk_tenant_id,
        )
        first, second = self.bkfara.create_task.call_args_list
        self.assertEqual(first, second)
        self.assertEqual(first.args[0]["kafka_cluster_id"], 21)
        params = self.transfer.set_log_clustering_config.call_args.args[0]
        self.assertEqual(params["kafka_cluster_id"], 21)
        self.assertNotIn("kafka_resource", params)
        self.assertEqual(params["binding"]["kafka"], KAFKA)

    def test_missing_source_kafka_blocks_creation(self):
        self.transfer.get_data_id.return_value = {"mq_config": {}}
        self.run_operation()
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.status, ClusteringOperationStatusEnum.FAILED.value)
        self.bkfara.create_task.assert_not_called()
        self.transfer.set_log_clustering_config.assert_not_called()

    def test_missing_input_revision_waits_without_submitting(self):
        self.bkfara.get_clustering.return_value["input_revision"] = None
        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.transfer.set_log_clustering_config.assert_not_called()

    def test_register_routes_records_metadata_errors_and_only_waits_when_pending(self):
        ready = self.transfer.get_log_clustering_status.return_value
        error = {"source": "sink_resource", "message": "resource unavailable"}
        self.transfer.get_log_clustering_status.side_effect = [{**ready, "ready": False}, {**ready, "errors": [error]}]
        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.step, "register_query_routes")
        self.assertEqual(self.operation.retry_count, 0)
        self.assertFalse(self.operation.last_error)

        self.assertGreater(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.operation.refresh_from_db()
        # metadata 返回的具体原因记入操作，按步骤重试上限结束。
        self.assertIn("sink_resource: resource unavailable", self.operation.last_error)
        self.assertEqual(self.operation.retry_count, 1)
        self.transfer.bulk_create_or_update_log_router.assert_not_called()

    def test_pattern_registration_retries_bulk_route_without_reapplying_binding(self):
        self.transfer.bulk_create_or_update_log_router.side_effect = [
            None,
            ApiRequestError("publish failed"),
            None,
            None,
        ]
        self.run_operation()
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.step, "register_query_routes")
        self.run_operation()
        first, failed, replay, retry = self.transfer.bulk_create_or_update_log_router.call_args_list
        self.assertEqual(first, replay)
        self.assertEqual(failed, retry)
        clustered, pattern = first.args[0], retry.args[0]
        self.assertEqual(clustered["data_label"], "bklog_index_set_42_clustered")
        self.assertEqual(clustered["table_info"][0]["source_type"], "log")
        self.assertEqual(clustered["table_info"][0]["index_set"], "2_bklog_demo")
        self.assertNotIn("cluster_id", clustered["table_info"][0])
        self.assertTrue(clustered["table_info"][0]["follow_origin_storage"])
        self.assertEqual(
            clustered["table_info"][0]["query_alias_settings"],
            [{"field_name": "__log_signature", "query_alias": "signature"}],
        )
        self.assertEqual(pattern["data_label"], "bklog_index_set_42_pattern")
        self.assertEqual((pattern["space_type"], pattern["space_id"]), ("bkcc", "2"))
        self.assertEqual(pattern["table_info"][0]["index_set"], "2_bklog_index_set_42_pattern")
        self.assertEqual(pattern["table_info"][0]["origin_table_id"], "2_bklog.index_set_42_pattern")
        self.assertNotIn("cluster_id", pattern["table_info"][0])
        self.assertTrue(pattern["table_info"][0]["follow_origin_storage"])
        self.assertEqual(pattern["table_info"][0]["options"][0]["value"], "true")
        self.transfer.set_log_clustering_config.assert_called_once()

    def test_append_routes_clustered_label_to_independent_result(self):
        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        runtime.pending_config["result_mode"] = "append"
        runtime.save()
        sync = Mock()
        with patch("apps.log_clustering.handlers.quix.operation.BaseIndexSetHandler.sync_router", sync):
            self.run_operation()
        clustered, pattern = [call.args[0] for call in self.transfer.bulk_create_or_update_log_router.call_args_list]
        self.assertEqual(clustered["data_label"], "bklog_index_set_42_clustered")
        table = clustered["table_info"][0]
        self.assertEqual(
            (table["origin_table_id"], table["index_set"], table["follow_origin_storage"]),
            ("2_bklog.index_set_42_clustered", "2_bklog_index_set_42_clustered", True),
        )
        self.assertEqual(table["query_alias_settings"], [{"field_name": "__log_signature", "query_alias": "signature"}])
        self.assertEqual(pattern["table_info"][0]["origin_table_id"], "2_bklog.index_set_42_pattern")
        # 独立结果表不改普通检索路由。
        sync.assert_not_called()

    def test_route_registration_syncs_normal_router_for_source_write(self):
        sync = Mock()
        with patch("apps.log_clustering.handlers.quix.operation.BaseIndexSetHandler.sync_router", sync):
            self.run_operation()
        sync.assert_called_once()
        self.assertTrue(sync.call_args.kwargs["raise_exception"])

    def test_enable_activates_config_after_route_registration(self):
        self.create_clustering_config()
        self.run_operation()

        self.assertIsNone(self.run_operation())

        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual(runtime.phase, ClusteringRuntimePhaseEnum.RUNNING.value)
        self.assertEqual((runtime.bkfara_task_id, runtime.control_version, runtime.input_revision), (TASK_ID, 1, 1))
        self.assertEqual(runtime.kafka_binding, KAFKA)
        self.assertEqual(runtime.sink, SET_RESULT["sink"])
        self.assertIsNone(runtime.pending_config)
        self.assertEqual(runtime.active_config["distance_threshold"], "0.5")
        self.assertTrue(ClusteringConfig.objects.get(index_set_id=INDEX_SET_ID).access_finished)
        self.assertEqual(
            LogClusteringOperation.objects.get(pk=self.operation.pk).status,
            ClusteringOperationStatusEnum.SUCCESS.value,
        )

        set_params = self.transfer.set_log_clustering_config.call_args.args[0]
        self.assertNotIn("operation_id", set_params)
        self.assertEqual(set_params["binding"]["task_id"], TASK_ID)
        self.assertEqual(set_params["binding"]["config_revision"], 1)
        self.bkfara.configure_clustering.assert_not_called()
        # 首次接入没有 Sink，不能对不存在的远端资源发 enable
        self.transfer.operate_log_clustering.assert_not_called()

    def test_reaccess_enables_existing_sink_before_rebinding(self):
        LogClusteringRuntime.objects.filter(index_set_id=INDEX_SET_ID).update(sink=SET_RESULT["sink"])
        self.create_clustering_config()
        order = []

        def operate(params):
            order.append(params["action"])
            return {}

        def set_config(params):
            order.append("metadata_set")
            return SET_RESULT

        self.transfer.operate_log_clustering.side_effect = operate
        self.transfer.set_log_clustering_config.side_effect = set_config

        self.assertIsNone(self.run_operation())

        self.assertEqual(order[:2], ["enable", "metadata_set"])
        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual(runtime.phase, ClusteringRuntimePhaseEnum.RUNNING.value)
        self.assertEqual(runtime.sink, SET_RESULT["sink"])

    def test_existing_stopped_task_without_sink_is_restarted(self):
        LogClusteringRuntime.objects.filter(index_set_id=INDEX_SET_ID).update(bkfara_task_id="old-task", sink={})
        self.bkfara.get_clustering.return_value["state"] = "STOPPED"
        self.bkfara.restart_clustering.return_value = {"state": "RUNNING", "control_version": 4}

        self.assertIsNone(self.run_operation())

        self.bkfara.create_task.assert_not_called()
        self.bkfara.restart_clustering.assert_called_once()
        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual(runtime.bkfara_task_id, "old-task")
        self.assertEqual(runtime.phase, ClusteringRuntimePhaseEnum.RUNNING.value)

    def test_waiting_step_reschedules_without_recreating_task(self):
        self.bkfara.get_task.return_value = {"status": "TRAINING"}

        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        operation = LogClusteringOperation.objects.get(pk=self.operation.pk)
        self.assertEqual(operation.step, "read_binding")
        self.assertIsNotNone(operation.next_retry_at)

        self.run_operation()

        self.bkfara.create_task.assert_called_once()
        operation.refresh_from_db()
        self.assertEqual([item["step"] for item in operation.steps], ["create_task", "read_binding"])

    def test_rejected_create_does_not_reschedule(self):
        error = ApiRequestError("ALGORITHM_MINIMUM_EXCEEDS_BUDGET")
        error.http_status = 422
        self.bkfara.create_task.side_effect = error

        self.assertIsNone(self.run_operation())
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.status, ClusteringOperationStatusEnum.FAILED.value)
        self.assertIsNone(self.operation.next_retry_at)
        self.assertIn("ALGORITHM_MINIMUM_EXCEEDS_BUDGET", self.operation.last_error)

    def test_wait_timeout_fails_operation(self):
        self.bkfara.get_task.return_value = {"status": "TRAINING"}
        self.run_operation()
        operation = LogClusteringOperation.objects.get(pk=self.operation.pk)
        expired = timezone.now() - datetime.timedelta(seconds=WAIT_TIMEOUT_SECONDS + 1)
        operation.steps[-1]["time"] = expired.strftime("%Y-%m-%d %H:%M:%S")
        operation.save()

        self.assertIsNone(self.run_operation())
        self.assertEqual(
            LogClusteringOperation.objects.get(pk=self.operation.pk).status,
            ClusteringOperationStatusEnum.FAILED.value,
        )

    def test_unknown_result_retries_with_same_idempotency_key(self):
        self.bkfara.create_task.side_effect = [ApiRequestError("request failed"), {"task_id": TASK_ID}]

        delay = self.run_operation()
        self.run_operation()

        self.assertGreater(delay, POLL_INTERVAL_SECONDS)
        first_key, second_key = (call.args[0]["Idempotency-Key"] for call in self.bkfara.create_task.call_args_list)
        self.assertEqual(first_key, second_key)
        self.assertEqual(LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID).bkfara_task_id, TASK_ID)

    def test_invalid_environment_fails_without_retry(self):
        with patch(
            "apps.log_clustering.handlers.quix.operation.get_quix_config",
            side_effect=QuixClusteringConfigInvalidException(),
        ):
            self.assertIsNone(self.run_operation())
        self.assertEqual(
            LogClusteringOperation.objects.get(pk=self.operation.pk).status, ClusteringOperationStatusEnum.FAILED.value
        )
        self.bkfara.create_task.assert_not_called()

    def test_model_parameters_are_sent_from_snapshot(self):
        parameters = {"delimeter": "encoded-delimiter", "predefined_variables": "encoded-regex"}
        self.operation.request_snapshot = {"model_parameters": parameters}
        self.operation.save()
        self.run_operation()
        request = self.bkfara.create_task.call_args.args[0]
        self.assertEqual(request["training"], {"parameters": parameters})
        self.assertEqual(request["profile"], QUIX_CONFIG["profile"])
        self.assertNotIn("kafka", request)

    def test_pending_databus_does_not_publish_routes(self):
        self.transfer.get_log_clustering_status.return_value = {**ADOPTED_STATUS, "ready": False}
        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.transfer.bulk_create_or_update_log_router.assert_not_called()

    def test_adoption_waits_until_databus_references_sink(self):
        self.transfer.get_log_clustering_status.return_value = {**ADOPTED_STATUS, "ready": False}

        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.assertEqual(
            LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID).phase,
            ClusteringRuntimePhaseEnum.ENABLING.value,
        )

    def test_adoption_waits_when_remote_status_query_failed(self):
        self.transfer.get_log_clustering_status.return_value = {
            **ADOPTED_STATUS,
            "errors": [{"source": "databus_resource", "message": "timeout"}],
        }

        self.assertGreater(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.assertEqual(LogClusteringOperation.objects.get(pk=self.operation.pk).step, "register_query_routes")

    def test_resumed_wait_after_timeout_restarts_wait_clock(self):
        self.bkfara.get_task.return_value = {"status": "TRAINING"}
        self.run_operation()
        operation = LogClusteringOperation.objects.get(pk=self.operation.pk)
        operation.steps[-1]["time"] = "2000-01-01 00:00:00"
        operation.save()
        self.run_operation()
        operation.refresh_from_db()
        self.assertEqual(operation.status, ClusteringOperationStatusEnum.FAILED.value)

        operation.status = ClusteringOperationStatusEnum.PENDING.value
        operation.save()

        self.assertEqual(self.run_operation(), POLL_INTERVAL_SECONDS)
        self.assertEqual(
            LogClusteringOperation.objects.get(pk=self.operation.pk).status,
            ClusteringOperationStatusEnum.RUNNING.value,
        )

    def test_retry_replays_first_request_payload_after_config_change(self):
        self.bkfara.create_task.side_effect = [ApiRequestError("request failed"), {"task_id": TASK_ID}]
        self.run_operation()
        changed_config = {**QUIX_CONFIG, "profile": "changed"}

        with patch("apps.log_clustering.handlers.quix.operation.get_quix_config", Mock(return_value=changed_config)):
            self.run_operation()

        first_payload, second_payload = (call.args[0] for call in self.bkfara.create_task.call_args_list)
        self.assertEqual(first_payload, second_payload)
        self.assertEqual(second_payload["profile"], QUIX_CONFIG["profile"])

    def test_finish_is_atomic_with_operation_success(self):
        self.create_clustering_config()

        with patch(
            "apps.log_clustering.handlers.quix.operation.LogIndexSet.set_tag", Mock(side_effect=RuntimeError("down"))
        ):
            self.run_operation()

        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        self.assertEqual(runtime.phase, ClusteringRuntimePhaseEnum.ENABLING.value)
        self.assertIsNotNone(runtime.pending_config)
        self.assertNotEqual(
            LogClusteringOperation.objects.get(pk=self.operation.pk).status,
            ClusteringOperationStatusEnum.SUCCESS.value,
        )

    def test_finish_rerun_does_not_promote_cleared_pending_config(self):
        self.create_clustering_config()
        self.run_operation()
        runtime = LogClusteringRuntime.objects.get(index_set_id=INDEX_SET_ID)
        active_config = runtime.active_config
        LogClusteringOperation.objects.filter(pk=self.operation.pk).update(
            status=ClusteringOperationStatusEnum.RUNNING.value
        )

        self.assertIsNone(self.run_operation())

        runtime.refresh_from_db()
        self.assertEqual(runtime.active_config, active_config)
        self.assertIsNone(runtime.pending_config)

from contextlib import nullcontext
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings

from apps.log_databus.management.commands import migrate_log_collectors_to_v4 as migration


class MigrateLogCollectorsToV4Tests(SimpleTestCase):
    def setUp(self):
        self.collector = SimpleNamespace(
            bk_biz_id=101,
            is_active=True,
            etl_processor="transfer",
            table_id="101_bklog.example",
            bk_data_id=1001,
            index_set_id=201,
            enable_v4=False,
        )
        self.table = {
            "table_id": self.collector.table_id,
            "bk_data_id": self.collector.bk_data_id,
            "is_enable": True,
            "default_storage": migration.STORAGE_CLUSTER_TYPE,
            "field_list": [{"field_name": "time"}],
            "option": {},
        }
        self.configs = self.start_patch(migration.CollectorConfig, "objects")
        self.configs.get.return_value = self.collector
        self.configs.select_for_update.return_value = self.configs
        self.start_patch(migration, "get_request_for_collector")
        self.start_patch(migration, "temporary_request").return_value = nullcontext()
        self.start_patch(migration.transaction, "atomic").return_value = nullcontext()
        self.start_patch(migration.TransferApi, "get_result_table").return_value = self.table
        clustering = self.start_patch(migration.ClusteringConfig, "objects").filter.return_value
        clustering.exclude.return_value = clustering
        clustering.exists.return_value = False
        self.start_patch(migration.LogIndexSet, "objects").get.return_value.storage_cluster_id = 301
        self.modify = self.start_patch(migration.collector_tasks, "modify_result_table_sync")
        self.health = self.start_patch(migration.StorageHandler, "get_result_table_indices")
        self.set_health("green")

    def start_patch(self, target, name):
        patcher = patch.object(target, name)
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def set_health(self, health, replicas=1):
        self.health.return_value = [
            {"index": "v2_101_bklog_example_20260101_0", "health": health, "pri": "3", "rep": str(replicas)}
        ]

    def test_preview_only_generates_payload_after_health_check(self):
        rules = [{"operator": "example"}]

        def preview_save():
            migration.collector_tasks.modify_result_table.delay(
                {
                    **self.table,
                    "default_storage_config": {"cluster_id": 301, "index_settings": {"number_of_replicas": 1}},
                    "option": {"enable_log_v4_data_link": True, "log_v4_data_link": {"clean_rules": rules}},
                }
            )

        self.start_patch(migration.transfer, "TransferEtlHandler").return_value = SimpleNamespace(
            data=Mock(), patch_update=preview_save
        )
        for replicas in (0, 1):
            with self.subTest(replicas=replicas):
                self.set_health("green", replicas=replicas)
                status, detail = migration.migrate_one(1, "system", 101, False, {})
                self.assertEqual(status, "WOULD_MIGRATE")
                self.assertIn("es_health=green", detail)
                self.assertIn("es_primary_shards=3", detail)
                self.assertIn(f"es_replicas={replicas} es_save_replicas=1", detail)
                self.assertEqual("副本数不一致" in detail, replicas != 1)
                self.assertIn("clean_rules=1", detail)
        self.configs.filter.assert_not_called()
        self.modify.assert_not_called()

    def test_confirm_blocks_unhealthy_or_unavailable_index_before_writing(self):
        handler = self.start_patch(migration.transfer, "TransferEtlHandler")
        for health in ("yellow", "red", "--", None):
            with self.subTest(health=health):
                self.set_health(health)
                with self.assertRaisesRegex(migration.MigrationBlocked, f"es_health={health or 'unknown'}") as blocked:
                    migration.migrate_one(1, "system", 101, True, {})
                self.assertIn("es_primary_shards=3 es_replicas=1", str(blocked.exception))
                if health == "yellow":
                    self.assertIn("请检查 ES 数据节点数量和目标索引的副本分配", str(blocked.exception))
        self.health.return_value = []
        with self.assertRaisesRegex(migration.MigrationBlocked, "无法确认当前 ES 物理索引"):
            migration.migrate_one(1, "system", 101, True, {})
        handler.assert_not_called()
        self.configs.filter.assert_not_called()
        self.modify.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False, BK_APP_TENANT_ID="system")
    def test_all_scope_includes_stopped_transfer_collectors(self):
        queryset = self.configs.all.return_value
        migration.get_scope("system", None, None)
        queryset.filter.assert_called_once_with(etl_processor=migration.ETLProcessorChoices.TRANSFER.value)

    @override_settings(BK_APP_TENANT_ID="system")
    def test_tenant_used_for_business_scope_and_migration(self):
        scoped = self.configs.all.return_value.filter.return_value
        scoped.filter.return_value.values_list.return_value = [1]
        for multi, tenant, expected in (
            (False, "default", "system"),
            (False, "system", "system"),
            (True, "default", "default"),
        ):
            with (
                self.subTest(multi=multi, tenant=tenant),
                override_settings(ENABLE_MULTI_TENANT_MODE=multi),
                patch.object(migration.Space, "get_tenant_id", return_value=expected),
                patch.object(migration, "migrate_one", return_value=("WOULD_MIGRATE", "")) as migrate,
            ):
                call_command(
                    "migrate_log_collectors_to_v4",
                    "--bk_tenant_id",
                    tenant,
                    "--bk_biz_id",
                    "101",
                    "--collector_config_ids",
                    "1",
                    stdout=StringIO(),
                )
                migrate.assert_called_once_with(1, expected, 101, False, {})

    @override_settings(ENABLE_MULTI_TENANT_MODE=True, BK_APP_TENANT_ID="system")
    def test_default_tenant_cannot_access_system_business(self):
        with (
            patch.object(migration.Space, "get_tenant_id", return_value="system"),
            self.assertRaisesMessage(CommandError, "指定业务不属于该租户"),
        ):
            call_command("migrate_log_collectors_to_v4", "--bk_tenant_id", "default", "--bk_biz_id", "101")

    def test_stopped_collector_prepares_v4_without_running_save_hooks(self):
        self.collector.is_active = False
        self.table["is_enable"] = False
        options = {"enable_log_v4_data_link": True, "log_v4_data_link": {"clean_rules": [{"rule": 1}]}}
        payload = {
            **self.table,
            "is_enable": True,
            "default_storage_config": {"cluster_id": 301},
            "option": options,
        }
        after_submit = Mock()

        def build_payload():
            migration.collector_tasks.modify_result_table_sync(payload)
            after_submit()

        handler = self.start_patch(migration.transfer, "TransferEtlHandler")
        handler.return_value = SimpleNamespace(data=Mock(), patch_update=build_payload)

        status, _ = migration.migrate_one(1, "system", 101, False, {})
        self.assertEqual(status, "WOULD_PREPARE_V4")
        self.configs.filter.assert_not_called()
        self.modify.assert_not_called()

        def save_stopped_result_table(params):
            self.assertIs(params["is_enable"], False)
            self.configs.filter.assert_not_called()
            self.table["option"] = params["option"]

        self.modify.side_effect = save_stopped_result_table
        status, _ = migration.migrate_one(1, "system", 101, True, {})
        self.assertEqual(status, "PREPARED_V4")
        self.modify.assert_called_once_with({**payload, "is_enable": False})
        self.configs.filter.return_value.update.assert_called_once_with(enable_v4=True)
        self.health.assert_not_called()
        after_submit.assert_not_called()

        self.collector.enable_v4 = True
        status, _ = migration.migrate_one(1, "system", 101, True, {})
        self.assertEqual(status, "ALREADY_PREPARED_V4")
        self.modify.assert_called_once()

    def test_blocks_when_collector_and_result_table_stop_state_differ(self):
        self.collector.is_active = False
        handler = self.start_patch(migration.transfer, "TransferEtlHandler")

        with self.assertRaisesRegex(migration.MigrationBlocked, "启停状态不一致"):
            migration.migrate_one(1, "system", 101, True, {})

        handler.assert_not_called()
        self.configs.filter.assert_not_called()
        self.modify.assert_not_called()

    def test_v4_metadata_skips_health_guard_and_resave(self):
        self.table["option"] = {"enable_log_v4_data_link": True, "log_v4_data_link": {"clean_rules": [{"rule": 1}]}}
        handler = self.start_patch(migration.transfer, "TransferEtlHandler")
        status, _ = migration.migrate_one(1, "system", 101, False, {})
        self.assertEqual(status, "WOULD_RECONCILE_V4")
        self.configs.filter.assert_not_called()

        status, _ = migration.migrate_one(1, "system", 101, True, {})
        self.assertEqual(status, "RECONCILED_V4")
        self.configs.filter.return_value.update.assert_called_once_with(enable_v4=True)

        self.collector.enable_v4 = True
        status, _ = migration.migrate_one(1, "system", 101, True, {})
        self.assertEqual(status, "ALREADY_V4")
        self.configs.filter.return_value.update.assert_called_once()
        self.health.assert_not_called()
        handler.assert_not_called()
        self.modify.assert_not_called()

    def test_command_lists_ready_and_blocked_and_confirm_exits_nonzero(self):
        def outcome(collector_id, tenant, biz_id, apply, state):
            state["table_id"] = f"101_bklog.example_{collector_id}"
            if collector_id == 2:
                raise migration.MigrationBlocked("es_health=yellow")
            return ("METADATA_V4" if apply else "WOULD_MIGRATE"), "es_health=green"

        flags = ["--bk_tenant_id", "system", "--bk_biz_id", "101"]
        stdout = StringIO()
        with (
            patch.object(migration, "get_scope", return_value=[1, 2]),
            patch.object(migration, "migrate_one", side_effect=outcome),
        ):
            call_command("migrate_log_collectors_to_v4", *flags, stdout=stdout, no_color=True)
            self.assertIn("[WOULD_MIGRATE] collector_config_id=1 table_id=101_bklog.example_1", stdout.getvalue())
            self.assertIn(
                "[BLOCKED] collector_config_id=2 table_id=101_bklog.example_2 es_health=yellow", stdout.getvalue()
            )
            self.assertIn("BLOCKED=1 WOULD_MIGRATE=1", stdout.getvalue())

            stdout = StringIO()
            with self.assertRaisesRegex(CommandError, "阻塞 1"):
                call_command("migrate_log_collectors_to_v4", *flags, "--confirm", stdout=stdout, no_color=True)
            self.assertIn("BLOCKED=1 METADATA_V4=1", stdout.getvalue())

"""自定义上报局部更新不应把预读到的定位、排序字段覆盖回索引集。"""

import json
from contextlib import contextmanager, nullcontext
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.db import transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps import generic
from apps.exceptions import ValidationError
from apps.api.modules.transfer import modify_result_table_after
from apps.log_databus.handlers.collector import base as collector
from apps.log_databus.handlers.collector.host import HostCollectorHandler
from apps.log_databus.handlers.collector_batch_operation import CollectorBatchHandler
from apps.log_databus.handlers.etl import base as etl
from apps.log_databus.handlers.etl import transfer
from apps.log_databus.handlers.etl_storage import base as storage_base
from apps.log_databus.handlers.itsm import ItsmHandler
from apps.log_databus.management.commands import migrate_log_collectors_to_v4 as migration
from apps.log_databus.models import CleanStash, CollectorConfig, CollectorStartRecovery, ItsmEtlConfig
from apps.log_databus.serializers import CollectorEtlStorageSerializer, CustomUpdateSerializer
from apps.log_databus.tasks import collector as collector_tasks
from apps.log_search.handlers import index_set
from apps.log_search.models import LogIndexSet, LogIndexSetData
from apps.utils import local


class TestCustomUpdateFields(SimpleTestCase):
    def test_otlp_defaults_only_apply_to_new_index_sets(self):
        for index_set_id, fields in ((None, None), (1, None), (1, [])):
            with self.subTest(index_set_id=index_set_id, fields=fields):
                data = Mock(
                    collector_config_id=1,
                    collector_config_name="sample",
                    custom_type="otlp_log",
                    index_set_id=index_set_id,
                    bk_data_id=None,
                    etl_config=None,
                    table_id=None,
                )
                handler = collector.CollectorHandler(data=data)
                with (
                    patch.object(handler, "build_bk_data_name"),
                    patch.object(handler, "build_scene_labels"),
                    patch.object(collector.CollectorHandler, "obtain_parent_index_set_ids"),
                    patch.object(collector, "IndexSetHandler"),
                    patch.object(etl.EtlHandler, "get_instance") as get_etl,
                ):
                    update = get_etl.return_value.update_or_create
                    update.side_effect = RuntimeError("stop at ETL")
                    with self.assertRaisesRegex(RuntimeError, "stop at ETL"):
                        handler.custom_update(
                            collector_config_name="sample",
                            storage_cluster_id=2,
                            sort_fields=fields,
                            target_fields=fields,
                        )
                for key in ("sort_fields", "target_fields"):
                    if index_set_id is None:
                        self.assertTrue(update.call_args.kwargs[key])
                    else:
                        self.assertEqual(update.call_args.kwargs[key], fields)


@override_settings(
    CACHES={
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "collector-update-guard-test",
        }
    }
)
class TestCollectorUpdateGuard(TestCase):
    def setUp(self):
        self.index = LogIndexSet.objects.create(
            index_set_name="sample",
            scenario_id="log",
            storage_cluster_id=2,
            target_fields=["old"],
            sort_fields=["sort_key"],
        )
        self.config = CollectorConfig.objects.create(
            collector_config_name="sample",
            collector_scenario_id="custom",
            custom_type="log",
            bk_biz_id=1,
            category_id="application",
            index_set_id=self.index.pk,
            table_id="sample.table",
            bk_data_id=3,
            storage_shards_size=1,
            enable_v4=True,
        )
        self.params = {
            "table_id": "table",
            "etl_config": "bk_log_text",
            "etl_params": {"retain_original_text": True},
            "fields": [],
            "storage_cluster_id": 2,
            "retention": 10,
            "allocation_min_days": 0,
            "storage_replies": 0,
        }

    def test_v4_preview_and_stopped_preparation_use_locked_custom_handler(self):
        table_id = self.config.table_id
        CollectorConfig.objects.filter(pk=self.config.pk).update(enable_v4=False)
        detail = {**self.params, "storage_shards_nums": 1}
        table = self._remote_table({"table_id": table_id}, {})

        def prepare_stopped(params):
            self.assertIs(params["is_enable"], False)
            self.assertTrue(migration.get_clean_rules(params))
            table["option"] = params["option"]

        with (
            patch.object(migration, "get_request_for_collector"),
            patch.object(migration, "temporary_request", return_value=nullcontext()),
            patch.object(migration, "check_es_index", return_value=("", None)),
            patch.object(transfer, "StorageHandler") as storage,
            patch.object(collector.CollectorHandler, "retrieve", return_value=detail),
            patch.object(collector.CollectorHandler, "get_clean_stash", return_value=None),
            patch.object(storage_base, "get_es_config", return_value={"ES_DATE_FORMAT": "%Y%m%d", "ES_SLICE_GAP": 1}),
            patch.object(transfer.TransferApi, "get_result_table", return_value=table),
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=table),
            patch.object(collector_tasks.reconcile_collector_etl_local_state, "delay") as enqueue,
            patch.object(migration.collector_tasks, "modify_result_table_sync", side_effect=prepare_stopped) as submit,
        ):
            storage.return_value.get_cluster_info_by_id.return_value = {"cluster_config": {"version": "7.x"}}
            # 用普通保存路径生成同一采集项的 V3 基线，迁移必须保留字段且增加 V4 规则。
            with (
                transaction.atomic(),
                self._index_services(),
                patch.object(migration.collector_tasks, "modify_result_table_sync") as baseline,
            ):
                transfer.TransferEtlHandler(self.config.pk).patch_update(sync_result_table=True)
                table.update(baseline.call_args.args[0])
                transaction.set_rollback(True)
            self.assertFalse(migration.get_clean_rules(table))
            for active, expected in ((True, "WOULD_MIGRATE"), (False, "WOULD_PREPARE_V4")):
                CollectorConfig.objects.filter(pk=self.config.pk).update(is_active=active)
                LogIndexSet.objects.filter(pk=self.index.pk).update(is_active=active)
                table["is_enable"] = active
                state = {}
                status, _ = migration.migrate_one(self.config.pk, "system", 1, False, state)
                self.assertEqual(status, expected)
                self.assertTrue(state["rules"])
                self.config.refresh_from_db()
                self.assertFalse(self.config.enable_v4)
                submit.assert_not_called()
            status, _ = migration.migrate_one(self.config.pk, "system", 1, True, {})
            self.assertEqual(status, "PREPARED_V4")
            enqueue.assert_not_called()
            self.assertFalse(CollectorStartRecovery.objects.exists())
            submit.assert_called_once()
        self.config.refresh_from_db()
        self.index.refresh_from_db()
        self.assertTrue(self.config.enable_v4)
        self.assertFalse(self.config.is_active)
        self.assertFalse(self.index.is_active)

    def test_stale_handlers_skip_deleted_or_rebound_collector_before_metadata_calls(self):
        custom = collector.CollectorHandler(data=self.config)
        handler = transfer.TransferEtlHandler(self.config.pk)
        state = {
            "table_id": self.config.table_id,
            "etl_config": "bk_log_text",
            "storage_cluster_id": 2,
            "storage_cluster_type": "elasticsearch",
        }
        with patch.object(transfer.TransferApi, "get_result_table_uncached") as read:
            CollectorConfig.objects.filter(pk=self.config.pk).update(table_id="sample.replacement")
            self.assertIsNone(handler.reconcile_local_state(**state))
            CollectorConfig.objects.filter(pk=self.config.pk).update(is_deleted=True)
            self.assertIsNone(handler.reconcile_local_state(**state))
            with self.assertRaises(collector.CollectorConfigNotExistException):
                custom.custom_update(collector_config_name="edited")
            CollectorConfig.origin_objects.filter(pk=self.config.pk).delete()
            self.assertIsNone(handler.reconcile_local_state(**state))
            read.assert_not_called()

    def test_reconciliation_does_not_reactivate_stopped_resources(self):
        handler = transfer.TransferEtlHandler(self.config.pk)
        table_id = self.config.table_id
        remote = {
            "table_id": table_id,
            "bk_data_id": self.config.bk_data_id,
            "default_storage": "elasticsearch",
            "option": {"bklog_etl_revision": "first"},
        }
        with (
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={table_id: {"cluster_config": {"cluster_id": 2}}},
            ),
            patch.object(handler, "_persist_local_state") as persist,
        ):
            for active, enabled, index_active in (
                (False, False, False),
                (False, True, True),
                (True, False, True),
                (True, True, False),
            ):
                with self.subTest(collector=active, result_table=enabled, index=index_active):
                    CollectorConfig.objects.filter(pk=self.config.pk).update(is_active=active)
                    LogIndexSet.objects.filter(pk=self.index.pk).update(is_active=index_active)
                    remote["is_enable"] = enabled
                    result = handler.reconcile_local_state(
                        table_id=table_id,
                        etl_revision="first",
                        etl_config="bk_log_text",
                        storage_cluster_id=2,
                        storage_cluster_type="elasticsearch",
                    )
                    self.assertIsNone(result)
                    persist.assert_not_called()
                    self.index.refresh_from_db()
                    self.assertEqual(self.index.is_active, index_active)

    def test_legacy_reconciliation_checks_storage_and_recovers_active_collector(self):
        CollectorConfig.objects.filter(pk=self.config.pk).update(
            collector_scenario_id="row", storage_cluster_type="doris"
        )
        handler = transfer.TransferEtlHandler(self.config.pk)
        state = {
            "etl_config": "bk_log_text",
            "storage_cluster_id": 2,
            "storage_cluster_type": "elasticsearch",
            "storage_switched": True,
        }
        remote = {"default_storage": "doris", "is_enable": True}
        with (
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={self.config.table_id: {"cluster_config": {"cluster_id": 2}}},
            ),
            patch.object(
                handler, "_update_or_create_index_set", return_value={"index_set_id": self.index.pk}
            ) as update_index,
            patch.object(collector.CollectorHandler, "create_clean_stash") as stash,
        ):
            self.assertIsNone(handler.reconcile_local_state(**state))
            update_index.assert_not_called()
            remote["default_storage"] = "elasticsearch"
            self.assertEqual(handler.reconcile_local_state(**state), {"index_set_id": self.index.pk})
            update_index.assert_called_once()
            stash.assert_called_once()
        self.config.refresh_from_db()
        self.assertEqual(self.config.storage_cluster_type, "elasticsearch")
        self.index.refresh_from_db()
        self.assertEqual(self.index.fields_snapshot, {})

    def test_bkbase_still_syncs_scene_tags_after_custom_update(self):
        CollectorConfig.objects.filter(pk=self.config.pk).update(etl_processor="bkbase", etl_config="bk_log_text")
        handler = collector.CollectorHandler(data=self.config)
        with (
            patch.object(handler, "build_bk_data_name", return_value=self.config.bk_data_name),
            patch.object(handler, "build_scene_labels", return_value={"scene": "sample"}),
            patch.object(handler, "retrieve", return_value=self.params),
            patch.object(collector.CollectorHandler, "obtain_parent_index_set_ids"),
            patch.object(collector, "IndexSetHandler"),
            patch.object(etl.EtlHandler, "get_instance") as get_etl,
        ):
            handler.custom_update(collector_config_name="sample", category_id="application", storage_cluster_id=2)
        self.assertNotIn("sync_scene_tags", get_etl.return_value.update_or_create.call_args.kwargs)
        self.index.refresh_from_db()
        self.assertEqual(
            self.index.tag_ids,
            [str(collector.IndexSetTag.get_tag_id("scene", value="sample", tag_type=collector.TAG_TYPE_SCENE))],
        )

    @contextmanager
    def _existing_custom_write(self):
        remote = self._remote_table({"table_id": self.config.table_id}, {"bklog_etl_revision": "previous"})
        handler = collector.CollectorHandler(data=self.config)
        with (
            self._index_services(),
            patch.object(handler, "build_bk_data_name", return_value=self.config.bk_data_name),
            patch.object(handler, "build_scene_labels", return_value={}),
            patch.object(handler, "obtain_parent_index_set_ids"),
            patch.object(collector, "IndexSetHandler"),
            patch.object(transfer, "StorageHandler") as storage,
            patch.object(storage_base, "get_es_config", return_value={"ES_DATE_FORMAT": "%Y%m%d", "ES_SLICE_GAP": 1}),
            patch.object(transfer.TransferApi, "get_result_table", return_value={**remote, "option": {}}),
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={self.config.table_id: {"cluster_config": {"cluster_id": 2}}},
            ),
            patch.object(collector_tasks, "modify_result_table_sync") as submit,
            patch.object(collector_tasks.reconcile_collector_etl_local_state, "delay") as enqueue,
            patch.object(transfer, "get_request_username", return_value="tester"),
        ):
            storage.return_value.get_cluster_info_by_id.return_value = {"cluster_config": {"version": "7.x"}}
            yield handler, remote, submit, enqueue

    @contextmanager
    def _pending_custom_write(self):
        with self._existing_custom_write() as (handler, remote, submit, enqueue):
            submit.side_effect = TimeoutError("lost response")
            enqueue.side_effect = RuntimeError("queue unavailable")
            field = {"field_name": "new", "alias_name": "", "field_type": "string", "option": {"es_type": "keyword"}}
            with self.assertRaises(TimeoutError):
                transfer.TransferEtlHandler(self.config.pk).update_or_create(
                    **{**self.params, "fields": [field]}, sort_fields=[], target_fields=["new"], labels={}
                )
            remote.update(submit.call_args.args[0])
            submit.side_effect = remote.update
            yield handler, remote, submit, enqueue.call_args.kwargs

    def test_pending_custom_recovery_preserves_stop_and_index_status(self):
        CollectorConfig.objects.filter(pk=self.config.pk).update(etl_config="bk_log_text")
        for stop_index in (True, False):
            with self.subTest(stop_index=stop_index), self._pending_custom_write() as (handler, remote, submit, task):
                with (
                    patch.object(collector, "IndexSetHandler", index_set.IndexSetHandler),
                    patch.object(handler, "_pre_stop"),
                    patch.object(handler, "_pre_start"),
                    patch.object(transfer.TransferApi, "switch_result_table", side_effect=remote.update) as switch,
                ):
                    handler.stop(is_stop_index_set=stop_index)
                    with self.captureOnCommitCallbacks(execute=True):
                        collector_tasks.reconcile_collector_etl_local_state.run(**task)
                    self.config.refresh_from_db()
                    self.index.refresh_from_db()
                    self.assertFalse(self.config.is_active)
                    self.assertEqual(self.index.is_active, not stop_index)
                    self.assertFalse(remote["is_enable"])
                    switch.assert_called_once()
                    self.assertEqual(self.index.target_fields, ["new"])
                    self.assertEqual(self.index.sort_fields, [])
                    self.assertFalse(CollectorStartRecovery.objects.exists())
                    handler.start()
                    self.index.refresh_from_db()
                    self.assertTrue(self.index.is_active)
                    self.assertEqual(self.index.target_fields, ["new"])
                    self.assertTrue(remote["is_enable"])
                    submit.assert_called_once()
                    LogIndexSet.objects.filter(pk=self.index.pk).update(target_fields=["old"], sort_fields=["sort_key"])

    def test_pending_custom_write_recovered_before_storage_only_update(self):
        with self._pending_custom_write() as (handler, remote, submit, task):
            with patch.object(handler, "retrieve", side_effect=AssertionError("stale detail")):
                handler.custom_update(
                    collector_config_name="sample", category_id="application", storage_cluster_id=2, retention=12
                )
            self.assertEqual(submit.call_count, 2)
            self.assertNotEqual(remote["option"]["bklog_etl_revision"], task["local_state"]["etl_revision"])
            keys = remote["option"]["log_v4_data_link"]["es_storage_config"]["unique_field_list"]
            self.assertIn("new", keys)
            self.assertNotIn("old", keys)
            self.assertNotIn("sort_key", keys)
            self.assertFalse(CollectorStartRecovery.objects.exists())
            collector_tasks.reconcile_collector_etl_local_state.run(**task)
            self.index.refresh_from_db()
            self.assertEqual(self.index.target_fields, ["new"])
            self.assertEqual(self.index.sort_fields, [])

    def test_initial_custom_update_applies_report_tags(self):
        CollectorConfig.objects.filter(pk=self.config.pk).update(index_set_id=None, table_id=None)
        self.config.refresh_from_db()
        handler = collector.CollectorHandler(data=self.config)
        with (
            patch.object(handler, "build_bk_data_name", return_value=self.config.bk_data_name),
            patch.object(handler, "build_scene_labels", return_value={}),
            patch.object(etl.EtlHandler, "get_instance") as get_etl,
        ):
            get_etl.return_value.update_or_create.return_value = {"index_set_id": self.index.pk}
            handler.custom_update(
                collector_config_name="sample", category_id="application", storage_cluster_id=2, tags=["trpc"]
            )

        self.index.refresh_from_db()
        self.assertTrue(
            collector.IndexSetTag.objects.filter(
                pk__in=self.index.tag_ids, name="trpc", value="report", space_uid=self.index.space_uid
            ).exists()
        )

    def test_invalid_report_tags_fail_before_remote_write(self):
        self.index.tag_ids = [str(10000000 + i) for i in range(28)]
        self.index.save(update_fields=["tag_ids"])
        with self._existing_custom_write() as (handler, _, submit, enqueue):
            with self.assertRaises(ValidationError):
                handler.custom_update(collector_config_name="sample", storage_cluster_id=2, tags=["a", "b", "c"])
            submit.assert_not_called()
            enqueue.assert_not_called()
        self.assertFalse(collector.IndexSetTag.objects.filter(value="report").exists())

    def test_custom_update_preserves_latest_omitted_fields_after_lock(self):
        # 请求校验后另一笔更新提交，处理器仍持有旧采集项对象。
        with self._existing_custom_write() as (handler, _, submit, _):
            data = CustomUpdateSerializer(
                data={
                    "collector_config_name": "sample",
                    "description": "edited",
                    "preserve_base_fields": ["category_id", "is_display"],
                }
            )
            self.assertTrue(data.is_valid(), data.errors)
            CollectorConfig.objects.filter(pk=self.config.pk).update(category_id="changed", is_display=False)
            handler.custom_update(**data.validated_data)
            self.config.refresh_from_db()
            self.assertEqual(self.config.category_id, "changed")
            self.assertFalse(self.config.is_display)
            self.assertEqual(self.config.description, "edited")
            submit.assert_not_called()

    def test_custom_update_keeps_blank_description_and_explicit_false(self):
        with self._existing_custom_write() as (handler, _, _, _):
            for description in ("latest", ""):
                with self.subTest(description=description):
                    data = CustomUpdateSerializer(
                        data={
                            "collector_config_name": "renamed",
                            "category_id": "edited",
                            "is_display": False,
                            "preserve_base_fields": ["description"],
                        }
                    )
                    self.assertTrue(data.is_valid(), data.errors)
                    CollectorConfig.objects.filter(pk=self.config.pk).update(description=description, is_display=True)
                    handler.custom_update(**data.validated_data)
                    self.config.refresh_from_db()
                    self.assertEqual(self.config.description, description)
                    self.assertEqual(self.config.category_id, "edited")
                    self.assertFalse(self.config.is_display)

    def test_custom_update_without_preservation_flags_keeps_legacy_defaults(self):
        data = CustomUpdateSerializer(data={"collector_config_name": "sample"})
        self.assertTrue(data.is_valid(), data.errors)
        CollectorConfig.objects.filter(pk=self.config.pk).update(description="previous", is_display=False)
        with self._existing_custom_write() as (handler, _, _, _):
            handler.custom_update(**data.validated_data)
        self.config.refresh_from_db()
        self.assertEqual(self.config.description, "sample")
        self.assertEqual(self.config.category_id, data.validated_data["category_id"])
        self.assertTrue(self.config.is_display)

    def test_stale_inherited_storage_values_commit_recovery_and_require_refresh(self):
        self.params["es_shards"] = 4
        with self._pending_custom_write() as (handler, _, submit, _):
            with patch.object(
                transfer.TransferApi, "get_cluster_info", return_value=[{"cluster_type": "elasticsearch"}]
            ):
                data = CustomUpdateSerializer(
                    data={
                        "collector_config_name": "edited",
                        "storage_cluster_id": 2,
                        "retention": 14,
                        "allocation_min_days": 0,
                        "es_shards": 3,
                        "storage_replies": 1,
                        "preserve_storage_fields": ["es_shards", "storage_replies"],
                    }
                )
                self.assertTrue(data.is_valid(), data.errors)
            with self.assertRaises(collector.StorageSnapshotChanged) as conflict:
                handler.custom_update(**data.validated_data)
            with patch.object(generic, "_notify"):
                response = generic.custom_exception_handler(conflict.exception, {"request": None})
            body = json.loads(response.content)
            self.assertFalse(body["result"])
            self.assertEqual(body["code"], "3631214")
            self.assertIn("刷新", body["message"])
            self.config.refresh_from_db()
            self.assertEqual(self.config.collector_config_name, "sample")
            self.assertEqual((self.config.storage_shards_nums, self.config.storage_replies), (4, 0))
            self.assertFalse(CollectorStartRecovery.objects.exists())
            data.validated_data["es_shards"] = 4
            with self.assertRaises(collector.StorageSnapshotChanged):
                handler.custom_update(**data.validated_data)
            submit.assert_called_once()
            # 刷新后仅副本数是显式修改，分片数仍按已核实的值保留。
            data.validated_data["preserve_storage_fields"] = ["es_shards"]
            handler.custom_update(**data.validated_data)
            self.config.refresh_from_db()
            self.assertEqual((self.config.storage_shards_nums, self.config.storage_replies), (4, 1))
            self.assertEqual(submit.call_count, 2)

    def test_sort_update_rechecks_inherited_storage_after_another_write(self):
        with self._existing_custom_write() as (handler, remote, submit, _):
            table = collector.TransferApi.get_result_table_storage.return_value[self.config.table_id]
            table["storage_config"] = {"retention": 30, "warm_phase_days": 0}
            with patch.object(
                transfer.TransferApi, "get_cluster_info", return_value=[{"cluster_type": "elasticsearch"}]
            ):
                data = CustomUpdateSerializer(
                    data={
                        "collector_config_name": "edited",
                        "storage_cluster_id": 2,
                        "sort_fields": [],
                        "retention": 30,
                        "allocation_min_days": 0,
                        "preserve_storage_fields": ["retention", "allocation_min_days"],
                    }
                )
                self.assertTrue(data.is_valid(), data.errors)

            # 排序请求已读取详情，另一个请求先把保留期改成 14 天。
            submit.side_effect = remote.update
            handler.custom_update(
                collector_config_name="sample", category_id="application", storage_cluster_id=2, retention=14
            )
            table["storage_config"] = remote["default_storage_config"]
            self.assertEqual(table["storage_config"]["retention"], 14)
            with self.assertRaises(collector.StorageSnapshotChanged):
                handler.custom_update(**data.validated_data)

            data.validated_data["retention"] = 14
            for storage in ({"retention": 14, "warm_phase_days": 3}, {}, {"retention": 14}):
                with self.subTest(storage=storage):
                    table["storage_config"] = storage
                    with self.assertRaises(collector.StorageSnapshotChanged):
                        handler.custom_update(**data.validated_data)
            submit.assert_called_once()
            self.config.refresh_from_db()
            self.index.refresh_from_db()
            self.assertEqual(self.config.collector_config_name, "sample")
            self.assertEqual(self.index.sort_fields, ["sort_key"])

            # 刷新后显式关闭冷热分层，不能把 0 当成缺省值。
            table["storage_config"] = {"retention": 14, "warm_phase_days": 3}
            data.validated_data["preserve_storage_fields"] = ["retention"]
            handler.custom_update(**data.validated_data)
            self.assertEqual(remote["default_storage_config"]["warm_phase_days"], 0)
            self.index.refresh_from_db()
            self.assertEqual(self.index.sort_fields, [])

    def test_storage_updates_read_clean_stash_after_recovery(self):
        for background in (False, True):
            with self.subTest(background=background), self._pending_custom_write() as (_, remote, submit, _):
                collector.CollectorHandler(self.config.pk).create_clean_stash(
                    {
                        "bk_biz_id": self.config.bk_biz_id,
                        "clean_type": self.params["etl_config"],
                        "etl_params": {"retain_original_text": False},
                        "etl_fields": [{"field_name": "old", "field_type": "string"}],
                    }
                )
                detail = {**self.params, "is_active": True, "storage_shards_nums": 1}
                with (
                    patch.object(collector.CollectorHandler, "retrieve", return_value=detail),
                    patch.object(collector_tasks.Space, "get_tenant_id", return_value=local.get_request_tenant_id()),
                ):
                    if background:
                        collector_tasks.update_collector_storage_config.run(2)
                    else:
                        batch = CollectorBatchHandler([self.config.pk], "modify_storage")
                        result = batch.modify_storage(
                            retention=14, storage_replies=0, es_shards=-1, allocation_min_days=-1
                        )
                        self.assertEqual(result[0]["status"], "SUCCESS", result)
                self.assertEqual(submit.call_count, 2)
                names = [field["field_name"] for field in remote["field_list"]]
                self.assertIn("new", names)
                self.assertNotIn("old", names)
                self.assertTrue(
                    CleanStash.objects.get(collector_config_id=self.config.pk).etl_params["retain_original_text"]
                )
                self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_storage_refresh_skips_rebound_cluster_and_batch_rechecks_active_state(self):
        batch = CollectorBatchHandler([self.config.pk], "modify_storage")
        with patch.object(transfer.TransferEtlHandler, "update_or_create") as write:
            with patch.object(collector.CollectorHandler, "retrieve", return_value={"storage_cluster_id": 3}):
                transfer.TransferEtlHandler(self.config.pk).patch_update(
                    require_active=True, expected_storage_cluster_id=2
                )
            CollectorConfig.objects.filter(pk=self.config.pk).update(is_active=False)
            result = batch.modify_storage(retention=-1, storage_replies=-1, es_shards=3, allocation_min_days=0)
            self.assertEqual(result[0]["status"], "FAILED")
            write.assert_not_called()

    def test_unconfirmed_custom_write_blocks_followup_without_losing_recovery(self):
        with self._pending_custom_write() as (_, remote, submit, task):
            with patch.dict(remote, option={"bklog_etl_revision": "previous"}):
                with self.assertRaises(collector.ValidationError):
                    transfer.TransferEtlHandler(self.config.pk).update_or_create(**self.params)
            submit.assert_called_once()
            self.assertTrue(CollectorStartRecovery.objects.filter(pk=task["recovery_id"]).exists())
            collector_tasks.reconcile_collector_etl_local_state.run(**task)
            self.index.refresh_from_db()
            self.assertEqual(self.index.target_fields, ["new"])

    def test_recovered_custom_storage_change_uses_fresh_cleaning_rules(self):
        with self._pending_custom_write() as (handler, remote, submit, task):
            cached = transfer.TransferApi.get_result_table
            collector_tasks.reconcile_collector_etl_local_state.run(**task)
            self.assertEqual(cached._delete_cache.call_count, 2)
            self.assertEqual(
                [call.args[0] for call in cached._build_cache_key.call_args_list],
                [{"table_id": self.config.table_id}, {"table_id": self.config.table_id, "no_request": True}],
            )
            with patch.object(handler, "retrieve", side_effect=AssertionError("stale detail")):
                handler.custom_update(
                    collector_config_name="sample", category_id="application", storage_cluster_id=2, retention=14
                )
            cached.assert_not_called()
            self.assertEqual(submit.call_count, 2)
            self.assertIn("new", [field["field_name"] for field in remote["field_list"]])
            stash = CleanStash.objects.get(collector_config_id=self.config.pk)
            self.assertIn("new", [field["field_name"] for field in stash.etl_fields])

    def test_successful_write_and_recovery_invalidate_the_same_detail_cache(self):
        response = {"data": {"table_id": self.config.table_id}}
        cached = transfer.TransferApi.get_result_table
        keys = [
            cached._build_cache_key(response["data"]),
            cached._build_cache_key({**response["data"], "no_request": True}),
        ]
        self.assertNotEqual(*keys)
        cache.set_many(dict.fromkeys(keys, "previous"))
        self.assertEqual(cache.get_many(keys), dict.fromkeys(keys, "previous"))
        self.assertIs(modify_result_table_after(response), response)
        self.assertEqual(cache.get_many(keys), {})
        cache.set_many(dict.fromkeys(keys, "previous"))
        transfer.TransferApi.invalidate_result_table_cache(self.config.table_id)
        self.assertEqual(cache.get_many(keys), {})

    def test_pending_custom_record_retry_keeps_original_write_error(self):
        with self._existing_custom_write() as (_, remote, submit, enqueue):
            submit.side_effect = TimeoutError("write timeout")
            with (
                patch.object(CollectorStartRecovery, "pending", side_effect=RuntimeError("insert failed")),
                self.assertRaisesRegex(TimeoutError, "write timeout"),
            ):
                transfer.TransferEtlHandler(self.config.pk).update_or_create(**self.params)
            enqueue.assert_called_once()
            self.assertNotIn("recovery_id", enqueue.call_args.kwargs)
            remote.update(submit.call_args.args[0])
            collector_tasks.reconcile_collector_etl_local_state.run(**enqueue.call_args.kwargs)
            self.assertTrue(CleanStash.objects.filter(collector_config_id=self.config.pk).exists())

    def test_custom_recovery_preflight_respects_migration_tenant_and_binding(self):
        with self._pending_custom_write() as (_, _, submit, task):
            with (
                patch.object(transfer.TransferEtlHandler, "reconcile_local_state") as restore,
                self.assertRaises(collector.ValidationError),
            ):
                transfer.TransferEtlHandler(self.config.pk).patch_update(prepare_v4=True)
            restore.assert_not_called()
            with patch.object(transfer.TransferEtlHandler, "reconcile_local_state") as restore:
                with patch.object(transfer, "get_request_tenant_id", return_value="different"):
                    transfer.TransferEtlHandler.reconcile_before_custom_write(self.config)
                self.config.index_set_id = None
                transfer.TransferEtlHandler.reconcile_before_custom_write(self.config)
                restore.assert_not_called()
            submit.assert_called_once()
            self.assertTrue(CollectorStartRecovery.objects.filter(pk=task["recovery_id"]).exists())

    def test_existing_custom_timeout_recovers_committed_fields_after_outer_rollback(self):
        with self._existing_custom_write() as (handler, remote, submit, enqueue):

            def commit_then_timeout(params):
                remote.update(params)
                raise TimeoutError("lost response")

            submit.side_effect = commit_then_timeout
            enqueue.side_effect = RuntimeError("queue unavailable")
            with self.assertRaisesRegex(TimeoutError, "lost response"):
                handler.custom_update(
                    collector_config_name="edited",
                    category_id="application",
                    storage_cluster_id=2,
                    sort_fields=[],
                    target_fields=["new"],
                )
            self.config.refresh_from_db()
            self.index.refresh_from_db()
            self.assertEqual(self.config.collector_config_name, "sample")
            self.assertEqual(self.index.target_fields, ["old"])
            self.assertEqual(self.index.sort_fields, ["sort_key"])
            enqueue.assert_called_once()
            pending = CollectorStartRecovery.objects.get()
            self.assertEqual(pending.payload["write_attempt"], {"creating": False, "previous_revision": "previous"})
            self.assertEqual(pending.payload["etl_revision"], remote["option"]["bklog_etl_revision"])
            keys = remote["option"]["log_v4_data_link"]["es_storage_config"]["unique_field_list"]
            self.assertIn("new", keys)
            self.assertNotIn("sort_key", keys)
            enqueue.side_effect = None
            self._retry_pending()
            self.assertEqual(enqueue.call_count, 2)
            collector_tasks.reconcile_collector_etl_local_state.run(**enqueue.call_args.kwargs)
            self.index.refresh_from_db()
            self.assertEqual(self.index.target_fields, ["new"])
            self.assertEqual(self.index.sort_fields, [])
            self.assertFalse(CollectorStartRecovery.objects.exists())
            submit.assert_called_once()

    def test_existing_custom_late_commit_waits_for_new_revision(self):
        with self._existing_custom_write() as (_, remote, submit, enqueue):
            submit.side_effect = TimeoutError("still writing")
            handler = transfer.TransferEtlHandler(self.config.pk)
            with self.assertRaises(TimeoutError):
                handler.update_or_create(**self.params, sort_fields=["new"])
            enqueue.assert_called_once()
            task = enqueue.call_args.kwargs
            collector_tasks.reconcile_collector_etl_local_state.run(**task)
            self.assertTrue(CollectorStartRecovery.objects.filter(pk=task["recovery_id"]).exists())
            self.index.refresh_from_db()
            self.assertEqual(self.index.sort_fields, ["sort_key"])
            remote.update(submit.call_args.args[0])
            collector_tasks.reconcile_collector_etl_local_state.run(**task)
            self.index.refresh_from_db()
            self.assertEqual(self.index.sort_fields, ["new"])
            self.assertEqual(self.index.target_fields, ["old"])
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_existing_custom_rejects_unknown_previous_table_before_writing(self):
        with (
            self._existing_custom_write() as (_, remote, submit, enqueue),
            patch.object(transfer.TransferApi, "create_result_table") as create,
        ):
            for invalid in ({"table_id": "other"}, {"bk_data_id": 4}, {"option": None}):
                with patch.dict(remote, invalid), self.assertRaises(storage_base.ValidationError):
                    transfer.TransferEtlHandler(self.config.pk).update_or_create(**self.params)
            create.assert_not_called()
            submit.assert_not_called()
            enqueue.assert_not_called()
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_existing_custom_outer_failure_keeps_only_the_original_binding(self):
        with self._existing_custom_write() as (handler, remote, submit, enqueue):
            submit.side_effect = remote.update
            with (
                patch.object(handler, "_authorization_owners", side_effect=RuntimeError("owner update failed")),
                self.assertRaisesRegex(RuntimeError, "owner update failed"),
            ):
                handler.custom_update(
                    collector_config_name="sample",
                    category_id="application",
                    storage_cluster_id=2,
                    target_fields=["new"],
                )
            enqueue.assert_called_once()
            task = enqueue.call_args.kwargs
            self.assertNotIn("write_attempt", task["local_state"])
            self.index.refresh_from_db()
            self.assertEqual(self.index.target_fields, ["old"])
            with patch.object(transfer.TransferEtlHandler, "_persist_local_state") as persist:
                for change in ({"index_set_id": None}, {"table_id": None}, {"bk_data_id": 4}):
                    CollectorConfig.objects.filter(pk=self.config.pk).update(
                        **{"index_set_id": self.index.pk, "table_id": self.config.table_id, "bk_data_id": 3, **change}
                    )
                    transfer.TransferEtlHandler(self.config.pk).reconcile_local_state(**task["local_state"])
                persist.assert_not_called()

    def test_scene_tag_failure_enqueues_recovery_and_restores_tags(self):
        labels = {"scene": "sample"}
        handler = collector.CollectorHandler(data=self.config)
        with (
            patch.object(handler, "build_bk_data_name", return_value=self.config.bk_data_name),
            patch.object(handler, "build_scene_labels", return_value=labels),
            patch.object(handler, "obtain_parent_index_set_ids"),
            patch.object(collector, "IndexSetHandler"),
            patch.object(transfer, "StorageHandler") as storage,
            patch.object(
                storage_base.TransferApi,
                "get_result_table_uncached",
                return_value=self._remote_table({"table_id": self.config.table_id}, {}),
            ),
            patch.object(storage_base, "get_es_config", return_value={"ES_DATE_FORMAT": "%Y%m%d", "ES_SLICE_GAP": 1}),
            patch("apps.log_databus.tasks.collector.modify_result_table_sync") as submit,
            patch("apps.log_databus.tasks.collector.reconcile_collector_etl_local_state.delay") as enqueue,
            patch.object(transfer, "get_request_username", return_value="tester"),
            patch.object(collector.CollectorHandler, "create_clean_stash"),
            patch.object(etl.IndexSetHandler, "update", return_value=self.index),
        ):
            storage.return_value.get_cluster_info_by_id.return_value = {"cluster_config": {"version": "7.x"}}
            with patch.object(collector.IndexSetTag, "get_tag_id", side_effect=RuntimeError("tag unavailable")):
                with self.assertRaisesRegex(RuntimeError, "tag unavailable"):
                    handler.custom_update(
                        collector_config_name="sample", category_id="application", storage_cluster_id=2
                    )
            enqueue.assert_called_once()
            state = enqueue.call_args.kwargs["local_state"]
            self.assertIs(state["sync_scene_tags"], True)
            self.assertNotIn("scene_labels", state)
            remote = {**submit.call_args.args[0], "is_enable": True, "labels": {"scene": "refreshed"}}
            with (
                patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote),
                patch.object(
                    transfer.TransferApi,
                    "get_result_table_storage",
                    return_value={self.config.table_id: {"cluster_config": {"cluster_id": 2}}},
                ),
            ):
                transfer.TransferEtlHandler(self.config.pk).reconcile_local_state(**state)
            submit.assert_called_once()
        self.index.refresh_from_db()
        self.assertEqual(
            self.index.tag_ids,
            [str(collector.IndexSetTag.get_tag_id("scene", value="refreshed", tag_type=collector.TAG_TYPE_SCENE))],
        )

    def test_recovery_uses_current_labels_even_when_etl_revision_is_unchanged(self):
        handler = transfer.TransferEtlHandler(self.config.pk)
        state = {
            "etl_config": "bk_log_text",
            "storage_cluster_id": 2,
            "storage_cluster_type": "elasticsearch",
            "etl_revision": "same",
            "scene_labels": {"stream": "old"},
        }
        remote = {
            "table_id": self.config.table_id,
            "bk_data_id": self.config.bk_data_id,
            "default_storage": "elasticsearch",
            "is_enable": True,
            "option": {"bklog_etl_revision": "same"},
            "labels": {"stream": "current"},
        }
        current = collector.IndexSetTag.get_tag_id("stream", value="current", tag_type=collector.TAG_TYPE_SCENE)
        other = collector.IndexSetTag.get_tag_id("other")
        LogIndexSet.objects.filter(pk=self.index.pk).update(tag_ids=[str(current), str(other)])
        with (
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote) as get_table,
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={self.config.table_id: {"cluster_config": {"cluster_id": 2}}},
            ),
            patch.object(etl.IndexSetHandler, "update", return_value=self.index) as update,
        ):
            handler.reconcile_local_state(**state)
            get_table.assert_called_once()
            self.index.refresh_from_db()
            self.assertCountEqual(self.index.tag_ids, [str(current), str(other)])
            # 缺失与显式清空不同。信息不完整时重试，不能用任务快照覆盖标签。
            del remote["labels"]
            with self.assertRaisesRegex(RuntimeError, "labels"):
                handler.reconcile_local_state(**state)
            update.assert_called_once()
            remote["labels"] = {}
            handler.reconcile_local_state(**state)
            self.index.refresh_from_db()
            self.assertEqual(self.index.tag_ids, [str(other)])

    @contextmanager
    def _initial_approval(self):
        ticket = {"sn": "sample-ticket", "current_status": "FINISHED"}
        self.config.collector_scenario_id = "row"
        self.config.table_id = self.config.index_set_id = None
        self.config.save()
        self.config.set_itsm_applying(ticket["sn"])
        ItsmEtlConfig.objects.create(ticket_sn=ticket["sn"], request_param=self.params)
        approval = ItsmHandler()
        host = HostCollectorHandler(self.config.pk)
        table_id = collector.CollectorHandler.build_result_table_id(1, self.params["table_id"])
        with (
            self._index_services(),
            patch.object(
                approval, "ticket_info", return_value={"fields": [{"key": "approval_result", "value": "true"}]}
            ),
            patch.object(collector.FeatureToggleObject, "switch", return_value=True),
            patch.object(transfer, "StorageHandler") as storage,
            patch.object(storage_base.TransferApi, "get_result_table_uncached", return_value={}),
            patch.object(storage_base, "get_es_config", return_value={"ES_DATE_FORMAT": "%Y%m%d", "ES_SLICE_GAP": 1}),
            patch.object(
                storage_base.TransferApi,
                "create_result_table",
                return_value={"table_id": table_id},
            ) as create,
            patch.object(transfer.TransferApi, "switch_result_table") as switch,
            patch("apps.log_databus.tasks.collector.reconcile_collector_etl_local_state.delay") as enqueue,
        ):
            storage.return_value.get_cluster_info_by_id.return_value = {"cluster_config": {"version": "7.x"}}
            yield host, approval, ticket, create, switch, enqueue

    def test_first_approval_while_stopped_waits_for_explicit_start_and_can_retry(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            table_id = create.return_value["table_id"]
            create.side_effect = [RuntimeError("offline"), {"table_id": table_id}]
            host.stop()
            with self.assertRaises(collector.CollectNotSuccessNotCanStart):
                host.start()
            approval.update_collect_itsm_status(ticket)
            approval.update_collect_itsm_status(ticket)
            self.config.refresh_from_db()
            self.assertTrue(self.config.itsm_has_success())
            self.assertFalse(self.config.is_active)
            create.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "offline"):
                host.start()
            self.config.refresh_from_db()
            self.assertTrue(self.config.itsm_has_success())
            self.assertFalse(self.config.is_active)
            host.start()
            self.config.refresh_from_db()
            self.assertTrue(self.config.is_active)
            self.assertEqual(self.config.table_id, table_id)
            self.assertIsNotNone(self.config.index_set_id)
            self.assertEqual(host.data.index_set_id, self.config.index_set_id)
            host.stop()
            host.start()
            self.assertEqual(create.call_count, 2)
            # 首次创建请求抛错，结果未知。再次启用已成功接管同一张表，旧任务不得补停。
            enqueue.assert_called_once()
            switch.reset_mock()
            collector_tasks.reconcile_collector_etl_local_state.run(**enqueue.call_args.kwargs)
            switch.assert_not_called()
            self.assertFalse(CollectorStartRecovery.objects.exists())

    @contextmanager
    def _approved_table_recovery(self, create, enqueue):
        enqueue.assert_called_once()
        state = enqueue.call_args.kwargs["local_state"]
        option = create.call_args.args[0]["option"]
        self.assertEqual(state["etl_revision"], option["bklog_etl_revision"])
        self.config.refresh_from_db()
        self.assertIsNone(self.config.table_id)
        self.assertIsNone(self.config.index_set_id)
        self.assertFalse(self.config.is_active)
        with (
            patch.object(
                transfer.TransferApi, "get_result_table_uncached", return_value=self._remote_table(state, option)
            ),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={state["table_id"]: {"cluster_config": {"cluster_id": 2}}},
            ),
        ):
            yield transfer.TransferEtlHandler(self.config.pk), state

    def test_approved_creation_recovers_when_v2_subscription_task_aborts_start(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            host.stop()
            approval.update_collect_itsm_status(ticket)
            CollectorConfig.objects.filter(pk=self.config.pk).update(subscription_id=1)
            with (
                patch.object(collector.NodeApi, "switch_subscription") as subscription,
                patch.object(collector.NodeApi, "run_subscription_task", return_value={"task_id": 1}) as stop_task,
                patch.object(host, "_run_subscription_task", side_effect=RuntimeError("subscription failed")),
                self.assertRaisesRegex(RuntimeError, "subscription failed"),
            ):
                host.start()
            self.assertEqual([call.args[0]["action"] for call in subscription.call_args_list], ["enable", "disable"])
            self.assertEqual(list(stop_task.call_args.args[0]["actions"].values()), ["STOP"])
            with self._approved_table_recovery(create, enqueue) as (handler, state):
                with self.captureOnCommitCallbacks(execute=True):
                    handler.reconcile_local_state(**state)
                self.config.refresh_from_db()
                self.assertEqual(self.config.table_id, state["table_id"])
                self.assertFalse(self.config.is_active)
                self.assertFalse(LogIndexSet.objects.get(pk=self.config.index_set_id).is_active)
                switch.assert_called_once()
                self.assertIs(switch.call_args.args[0]["is_enable"], False)

    def test_approved_creation_reconciles_ticket_before_stop_retry_and_callback_replay(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            with (
                patch.object(
                    transfer.TransferEtlHandler, "_persist_local_state", side_effect=RuntimeError("local error")
                ),
                self.assertRaisesRegex(RuntimeError, "local error"),
            ):
                approval.update_collect_itsm_status(ticket)
            host.stop()
            with self._approved_table_recovery(create, enqueue) as (handler, state):
                switch.side_effect = [RuntimeError("stop failed"), None]
                with self.assertRaisesRegex(RuntimeError, "stop failed"), self.captureOnCommitCallbacks(execute=True):
                    handler.reconcile_local_state(**state)
                self.config.refresh_from_db()
                self.assertTrue(self.config.itsm_has_success())
                with patch.object(approval, "apply_approved_config") as apply:
                    approval.update_collect_itsm_status(ticket)
                    apply.assert_not_called()
                handler.reconcile_local_state(**state)
                self.assertEqual([call.args[0]["is_enable"] for call in switch.call_args_list], [False, False])
                self.assertFalse(LogIndexSet.objects.get(pk=self.config.index_set_id).is_active)

    def test_late_approval_failure_does_not_complete_a_replacement_ticket(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            with (
                patch.object(CollectorConfig, "set_itsm_success", side_effect=RuntimeError("status failed")),
                self.assertRaisesRegex(RuntimeError, "status failed"),
            ):
                approval.update_collect_itsm_status(ticket)
            host.stop()
            self.config.set_itsm_applying("next-ticket")
            with self._approved_table_recovery(create, enqueue) as (handler, state):
                self.assertEqual(state["itsm_ticket_sn"], ticket["sn"])
                with self.captureOnCommitCallbacks(execute=True):
                    handler.reconcile_local_state(**state)
                self.config.refresh_from_db()
                self.assertTrue(self.config.itsm_has_appling())
                self.assertEqual(self.config.itsm_ticket_sn, "next-ticket")
                self.assertIsNone(self.config.table_id)
                self.assertFalse(CleanStash.objects.filter(collector_config_id=self.config.pk).exists())
                switch.assert_called_once()

    def test_old_ticket_stops_only_original_table_after_binding_changes_before_commit(self):
        state, option = self._fail_initial_write()
        state["itsm_ticket_sn"] = "old"
        handler = transfer.TransferEtlHandler(self.config.pk)
        self.config.set_itsm_applying("new")
        with (
            patch.object(
                transfer.TransferApi, "get_result_table_uncached", return_value=self._remote_table(state, option)
            ),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={state["table_id"]: {"cluster_config": {"cluster_id": 2}}},
            ),
            patch.object(transfer.TransferApi, "switch_result_table") as switch,
            patch.object(handler, "_persist_local_state") as persist,
        ):
            handler.reconcile_local_state(**state)
            CollectorConfig.objects.filter(pk=self.config.pk).update(is_active=False)
            with self.captureOnCommitCallbacks(execute=True):
                handler.reconcile_local_state(**state)
                CollectorConfig.objects.filter(pk=self.config.pk).update(table_id="sample.new", is_active=True)
            persist.assert_not_called()
            switch.assert_called_once()
            self.assertEqual(switch.call_args.args[0]["table_id"], state["table_id"])
            self.assertFalse(switch.call_args.args[0]["is_enable"])
            self.config.refresh_from_db()
            self.assertEqual(self.config.table_id, "sample.new")

    def test_superseded_recovery_cannot_install_old_rules_before_next_start(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            with (
                patch.object(CollectorConfig, "set_itsm_success", side_effect=RuntimeError("status failed")),
                self.assertRaisesRegex(RuntimeError, "status failed"),
            ):
                approval.update_collect_itsm_status(ticket)
            host.stop()
            new_ticket = {**ticket, "sn": "new-approved"}
            self.config.set_itsm_applying(new_ticket["sn"])
            ItsmEtlConfig.objects.create(ticket_sn=new_ticket["sn"], request_param={**self.params, "retention": 15})
            approval.update_collect_itsm_status(new_ticket)
            with self._approved_table_recovery(create, enqueue) as (handler, state):
                with self.captureOnCommitCallbacks(execute=True):
                    handler.reconcile_local_state(**state)
                self.config.refresh_from_db()
                self.assertIsNone(self.config.table_id)
                self.assertIsNone(self.config.index_set_id)
                self.assertTrue(self.config.itsm_has_success())
                switch.assert_called_once()
                self.assertFalse(switch.call_args.args[0]["is_enable"])
                remote = self._remote_table(state, create.call_args.args[0]["option"])
                remote["is_enable"] = False
                with (
                    patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote),
                    patch("apps.log_databus.tasks.collector.modify_result_table_sync") as modify,
                ):
                    with patch.dict(remote["option"], bklog_etl_revision="changed"):
                        with self.assertRaises(storage_base.ValidationError):
                            host.start()
                    modify.assert_not_called()
                    host.start()
                    modify.assert_called_once()
                    params = modify.call_args.args[0]
                    self.assertEqual(params["default_storage_config"]["retention"], 15)
                    self.assertTrue(params["is_enable"])
                    self.assertNotEqual(params["option"]["bklog_etl_revision"], state["etl_revision"])
                self.config.refresh_from_db()
                self.assertEqual(self.config.table_id, state["table_id"])
                self.assertTrue(self.config.is_active)
                self.assertFalse(
                    CollectorStartRecovery.objects.filter(action=CollectorStartRecovery.STOPPED_TABLE).exists()
                )

    @contextmanager
    def _supersede_while_active(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            with (
                patch.object(CollectorConfig, "set_itsm_success", side_effect=RuntimeError("status failed")),
                self.assertRaisesRegex(RuntimeError, "status failed"),
            ):
                approval.update_collect_itsm_status(ticket)
            new_ticket = {**ticket, "sn": "replacement"}
            self.config.set_itsm_applying(new_ticket["sn"])
            ItsmEtlConfig.objects.create(ticket_sn=new_ticket["sn"], request_param={**self.params, "retention": 15})
            task = enqueue.call_args.kwargs
            state = task["local_state"]
            remote = self._remote_table(state, create.call_args.args[0]["option"])
            switch.side_effect = lambda params: remote.update(is_enable=params["is_enable"])
            with (
                patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote),
                patch.object(
                    transfer.TransferApi,
                    "get_result_table_storage",
                    return_value={state["table_id"]: {"cluster_config": {"cluster_id": 2}}},
                ),
                patch("apps.log_databus.tasks.collector.modify_result_table_sync") as modify,
            ):
                # 用实际任务入口消费原记录，不能靠手工再次调用原对账方法补停。
                with self.captureOnCommitCallbacks(execute=True):
                    collector_tasks.reconcile_collector_etl_local_state.run(**task)
                switch.assert_not_called()
                self.config.refresh_from_db()
                self.assertTrue(self.config.is_active)
                self.assertIsNone(self.config.table_id)
                self.assertFalse(CleanStash.objects.filter(collector_config_id=self.config.pk).exists())
                enqueue.reset_mock()
                yield host, approval, new_ticket, remote, switch, modify, enqueue

    def _retry_pending(self):
        CollectorStartRecovery.objects.filter(collector_config_id=self.config.pk, retry_at__isnull=False).update(
            retry_at=timezone.now()
        )
        collector_tasks.retry_collector_start_recovery()

    def test_superseded_table_survives_task_consumption_until_later_stop(self):
        with self._supersede_while_active() as (host, _, _, remote, switch, _, _):
            self._retry_pending()
            switch.assert_not_called()
            with self.captureOnCommitCallbacks(execute=True):
                host.stop()
                switch.assert_not_called()
            switch.assert_called_once()
            self._retry_pending()
            self._retry_pending()
            switch.assert_called_once()
            self.assertFalse(remote["is_enable"])
            self.config.refresh_from_db()
            self.assertIsNone(self.config.table_id)
            self.assertTrue(self.config.itsm_has_appling())
            self.assertFalse(CollectorStartRecovery.objects.filter(retry_at__isnull=False).exists())

    def test_stop_response_lost_after_superseded_task_is_not_replayed(self):
        with self._supersede_while_active() as (host, _, _, remote, switch, _, _):
            pending = CollectorStartRecovery.objects.get(action=CollectorStartRecovery.STOPPED_TABLE)

            def stop_then_timeout(params):
                remote["is_enable"] = params["is_enable"]
                raise TimeoutError("lost stop response")

            switch.side_effect = stop_then_timeout
            with self.captureOnCommitCallbacks(execute=True):
                host.stop()
            self.assertFalse(remote["is_enable"])
            self._retry_pending()
            transfer.TransferEtlHandler.stop_superseded_table(pending)
            switch.assert_called_once()
            pending.refresh_from_db()
            self.assertIsNone(pending.retry_at)

    def test_superseded_table_is_forgotten_when_active_replacement_takes_over(self):
        with self._supersede_while_active() as (_, approval, ticket, remote, switch, modify, _):
            approval.update_collect_itsm_status(ticket)
            modify.assert_called_once()
            self.config.refresh_from_db()
            self.assertEqual(self.config.table_id, remote["table_id"])
            self.assertFalse(CollectorStartRecovery.objects.exists())
            self._retry_pending()
            switch.assert_not_called()

    def test_superseded_table_retry_never_stops_a_new_remote_revision(self):
        with self._supersede_while_active() as (host, _, _, remote, switch, _, _):
            host.stop()
            remote["option"]["bklog_etl_revision"] = "different"
            self._retry_pending()
            switch.assert_not_called()
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_destroy_after_supersession_stops_verified_table_without_restoring_collector(self):
        with self._supersede_while_active() as (host, _, _, remote, switch, _, _):
            with patch.object(collector.CollectorScenario, "get_instance"), self.captureOnCommitCallbacks(execute=True):
                host.destroy()
                switch.assert_not_called()
            switch.assert_called_once()
            self.assertFalse(remote["is_enable"])
            self.assertFalse(CollectorConfig.objects.filter(pk=self.config.pk).exists())
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_active_replacement_with_different_table_leaves_only_old_table_to_stop(self):
        with self._supersede_while_active() as (host, _, _, remote, switch, _, _):
            CollectorConfig.objects.filter(pk=self.config.pk).update(table_id="sample.other", bk_data_id=4)
            self._retry_pending()
            switch.assert_called_once()
            self.assertEqual(switch.call_args.args[0]["table_id"], remote["table_id"])
            self.assertEqual(switch.call_args.args[0]["bk_data_id"], remote["bk_data_id"])
            self.assertFalse(remote["is_enable"])
            self.config.refresh_from_db()
            self.assertTrue(self.config.is_active)
            self.assertEqual(self.config.table_id, "sample.other")
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_deleted_collector_never_stops_table_replaced_by_another_data_source(self):
        with self._supersede_while_active() as (host, _, _, remote, switch, _, _):
            remote["bk_data_id"] += 1
            with patch.object(collector.CollectorScenario, "get_instance"), self.captureOnCommitCallbacks(execute=True):
                host.destroy()
            switch.assert_not_called()
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_pending_stop_is_discarded_if_the_same_table_is_bound_before_retry(self):
        with self._supersede_while_active() as (_, _, _, remote, switch, _, _):
            CollectorConfig.objects.filter(pk=self.config.pk).update(table_id=remote["table_id"])
            self._retry_pending()
            switch.assert_not_called()
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_prior_table_adopted_by_another_collector_is_not_stopped(self):
        with self._supersede_while_active() as (host, _, _, remote, switch, _, _):
            host.stop()
            CollectorConfig.objects.create(
                collector_config_name="new-owner",
                collector_scenario_id="row",
                bk_biz_id=1,
                table_id=remote["table_id"],
                bk_data_id=remote["bk_data_id"],
            )
            self._retry_pending()
            switch.assert_not_called()
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_lost_create_response_before_remote_commit_recovers_only_after_table_appears(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            host.stop()
            approval.update_collect_itsm_status(ticket)
            create.side_effect = TimeoutError("lost creation response")
            with self.assertRaises(TimeoutError):
                host.start()
            enqueue.assert_called_once()
            task = enqueue.call_args.kwargs
            state = task["local_state"]
            self.assertEqual(state["table_id"], create.call_args.args[0]["table_id"].lower())
            collector_tasks.reconcile_collector_etl_local_state.run(**task)
            self.assertTrue(CollectorStartRecovery.objects.filter(pk=task["recovery_id"]).exists())
            switch.assert_not_called()
            with self._approved_table_recovery(create, enqueue):
                self._retry_pending()
                with self.captureOnCommitCallbacks(execute=True):
                    collector_tasks.reconcile_collector_etl_local_state.run(**enqueue.call_args.kwargs)
            self.config.refresh_from_db()
            self.assertFalse(self.config.is_active)
            self.assertEqual(self.config.table_id, state["table_id"])
            switch.assert_called_once()
            self.assertFalse(switch.call_args.args[0]["is_enable"])
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_missing_table_delays_create_check_but_lookup_error_does_not_expire_recovery(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            host.stop()
            approval.update_collect_itsm_status(ticket)
            create.side_effect = TimeoutError("lost response")
            with self.assertRaises(TimeoutError):
                host.start()
            task = enqueue.call_args.kwargs
            with patch.object(
                transfer.TransferApi,
                "get_result_table_uncached",
                side_effect=transfer.ApiResultError("ResultTable matching query does not exist"),
            ):
                collector_tasks.reconcile_collector_etl_local_state.run(**task)
            pending = CollectorStartRecovery.objects.get(pk=task["recovery_id"])
            with (
                patch.object(timezone, "now", return_value=pending.retry_at),
                patch.object(
                    transfer.TransferApi,
                    "get_result_table_uncached",
                    side_effect=transfer.ApiResultError("unavailable"),
                ),
                patch.object(
                    collector_tasks.reconcile_collector_etl_local_state, "retry", side_effect=RuntimeError("retry")
                ),
                self.assertRaisesRegex(RuntimeError, "retry"),
            ):
                collector_tasks.reconcile_collector_etl_local_state.run(**task)
            self.assertTrue(CollectorStartRecovery.objects.filter(pk=pending.pk).exists())
            switch.assert_not_called()

    def test_lost_create_response_without_durable_record_defers_queue_retry(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            host.stop()
            approval.update_collect_itsm_status(ticket)
            create.side_effect = TimeoutError("lost response")
            with patch.object(CollectorStartRecovery, "pending", side_effect=RuntimeError("offline")):
                with self.assertRaises(TimeoutError):
                    host.start()
            with (
                patch.object(
                    collector_tasks.reconcile_collector_etl_local_state, "retry", side_effect=RuntimeError("retry")
                ) as retry,
                self.assertRaisesRegex(RuntimeError, "retry"),
            ):
                collector_tasks.reconcile_collector_etl_local_state.run(**enqueue.call_args.kwargs)
            self.assertEqual(retry.call_args.kwargs["countdown"], CollectorStartRecovery.RETRY_INTERVAL.total_seconds())
            switch.assert_not_called()

    def test_destroy_before_first_recovery_closes_unbound_table_without_installing_rules(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            host.stop()
            approval.update_collect_itsm_status(ticket)
            create.side_effect = TimeoutError("lost creation response")
            with self.assertRaises(TimeoutError):
                host.start()
            with (
                self._approved_table_recovery(create, enqueue),
                patch.object(collector.CollectorScenario, "get_instance"),
            ):
                host.destroy()
                collector_tasks.reconcile_collector_etl_local_state.run(**enqueue.call_args.kwargs)
            switch.assert_called_once()
            self.assertFalse(switch.call_args.args[0]["is_enable"])
            self.assertFalse(CollectorConfig.objects.filter(pk=self.config.pk).exists())
            self.assertFalse(CleanStash.objects.filter(collector_config_id=self.config.pk).exists())
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_old_revision_before_late_commit_keeps_recovery_across_duplicate_delivery(self):
        with self._supersede_while_active() as (host, approval, ticket, remote, switch, modify, enqueue):
            host.stop()
            self._retry_pending()
            approval.update_collect_itsm_status(ticket)
            modify.side_effect = TimeoutError("write in progress")
            with self.assertRaises(TimeoutError):
                host.start()
            task = enqueue.call_args.kwargs
            for _ in range(2):
                collector_tasks.reconcile_collector_etl_local_state.run(**task)
                self.assertTrue(CollectorStartRecovery.objects.filter(pk=task["recovery_id"]).exists())
            self.config.refresh_from_db()
            self.assertIsNone(self.config.table_id)
            switch.assert_called_once()
            remote.update(modify.call_args.args[0])
            self._retry_pending()
            self.assertEqual(enqueue.call_count, 2)
            with self.captureOnCommitCallbacks(execute=True):
                collector_tasks.reconcile_collector_etl_local_state.run(**enqueue.call_args.kwargs)
            self.config.refresh_from_db()
            self.assertFalse(self.config.is_active)
            self.assertEqual(self.config.table_id, remote["table_id"])
            self.assertFalse(remote["is_enable"])
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_mixed_snapshot_after_late_commit_keeps_recovery_until_confirmed(self):
        with self._supersede_while_active() as (host, approval, ticket, remote, switch, modify, enqueue):
            host.stop()
            self._retry_pending()
            approval.update_collect_itsm_status(ticket)
            modify.side_effect = TimeoutError("write in progress")
            with self.assertRaises(TimeoutError):
                host.start()
            task = enqueue.call_args.kwargs
            collector_tasks.reconcile_collector_etl_local_state.run(**task)
            pending = CollectorStartRecovery.objects.get(pk=task["recovery_id"])

            # metadata 在读取主表和选项之间提交。延迟复核读到新版本和旧停用状态。
            remote.update(modify.call_args.args[0])
            mixed = {**remote, "is_enable": False}
            with (
                patch.object(timezone, "now", return_value=pending.retry_at),
                patch.object(transfer.TransferApi, "get_result_table_uncached", side_effect=[mixed, remote]) as read,
                patch.object(
                    collector_tasks.reconcile_collector_etl_local_state, "retry", side_effect=RuntimeError("retry")
                ),
                self.assertRaisesRegex(RuntimeError, "retry"),
            ):
                collector_tasks.reconcile_collector_etl_local_state.run(**task)
            self.assertEqual(read.call_count, 2)
            self.config.refresh_from_db()
            self.assertIsNone(self.config.table_id)
            self.assertTrue(CollectorStartRecovery.objects.filter(pk=pending.pk).exists())
            switch.assert_called_once()

            self._retry_pending()
            with self.captureOnCommitCallbacks(execute=True):
                collector_tasks.reconcile_collector_etl_local_state.run(**enqueue.call_args.kwargs)
            self.config.refresh_from_db()
            self.assertEqual(self.config.table_id, remote["table_id"])
            self.assertFalse(self.config.is_active)
            self.assertFalse(remote["is_enable"])
            self.assertEqual(switch.call_count, 2)
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_uncertain_write_checks_two_snapshots_and_uses_latest_labels(self):
        handler = transfer.TransferEtlHandler(self.config.pk)
        table_id = self.config.table_id
        first = self._remote_table({"table_id": table_id}, {"bklog_etl_revision": "new"})
        attempt = {"creating": False, "previous_revision": "old"}
        with (
            patch.object(transfer.TransferApi, "get_result_table_uncached") as read,
            patch.object(transfer.TransferApi, "get_result_table_storage") as storage,
        ):
            for changed in (
                {"option": {"bklog_etl_revision": "other"}},
                {"default_storage": "doris"},
                {"bk_data_id": 4},
                {"table_id": "sample.other"},
                {"is_enable": False},
            ):
                with self.subTest(changed=changed), self.assertRaises(RuntimeError):
                    read.side_effect = [first, {**first, **changed}]
                    handler._get_matching_result_table(self.config, table_id, "new", "elasticsearch", 2, attempt)
            storage.assert_not_called()
            latest = {**first, "labels": {"scene": "updated"}}
            read.side_effect = [first, latest, first, latest]
            storage.return_value = {table_id: {"cluster_config": {"cluster_id": 3}}}
            with self.assertRaises(RuntimeError):
                handler._get_matching_result_table(self.config, table_id, "new", "elasticsearch", 2, attempt)
            storage.return_value = {table_id: {"cluster_config": {"cluster_id": 2}}}
            result = handler._get_matching_result_table(self.config, table_id, "new", "elasticsearch", 2, attempt)
            self.assertEqual(result["labels"], latest["labels"])
            read.reset_mock()
            read.side_effect = [first]
            self.assertEqual(
                handler._get_matching_result_table(self.config, table_id, "new", "elasticsearch", 2), first
            )
            read.assert_called_once_with(params={"table_id": table_id})

    def test_lost_reenable_response_recovers_committed_revision_and_stops_table(self):
        with self._supersede_while_active() as (host, approval, ticket, remote, switch, modify, enqueue):
            host.stop()
            self._retry_pending()
            approval.update_collect_itsm_status(ticket)
            old_revision = remote["option"]["bklog_etl_revision"]

            def commit_then_timeout(params):
                remote.update(params)
                raise TimeoutError("response lost")

            modify.side_effect = commit_then_timeout
            with self.assertRaisesRegex(TimeoutError, "response lost"):
                host.start()
            self.assertTrue(remote["is_enable"])
            self.assertNotEqual(remote["option"]["bklog_etl_revision"], old_revision)
            self.config.refresh_from_db()
            self.assertFalse(self.config.is_active)
            self.assertIsNone(self.config.table_id)
            enqueue.assert_called_once()
            task = enqueue.call_args.kwargs
            self.assertEqual(task["local_state"]["etl_revision"], remote["option"]["bklog_etl_revision"])
            with self.captureOnCommitCallbacks(execute=True):
                collector_tasks.reconcile_collector_etl_local_state.run(**task)
            self.config.refresh_from_db()
            self.assertFalse(remote["is_enable"])
            self.assertEqual(self.config.table_id, remote["table_id"])
            self.assertFalse(self.config.is_active)
            self.assertFalse(CollectorStartRecovery.objects.exists())
            host.start()
            self.assertTrue(remote["is_enable"])
            modify.assert_called_once()

    def test_timeout_before_remote_commit_keeps_old_proof_and_allows_retry(self):
        with self._supersede_while_active() as (host, approval, ticket, remote, switch, modify, enqueue):
            host.stop()
            self._retry_pending()
            approval.update_collect_itsm_status(ticket)
            modify.side_effect = TimeoutError("no commit")
            with self.assertRaisesRegex(TimeoutError, "no commit"):
                host.start()
            collector_tasks.reconcile_collector_etl_local_state.run(**enqueue.call_args.kwargs)
            pending = CollectorStartRecovery.objects.get(pk=enqueue.call_args.kwargs["recovery_id"])
            self.assertGreater(pending.retry_at, timezone.now())
            with patch.object(timezone, "now", return_value=pending.retry_at):
                collector_tasks.retry_collector_start_recovery()
                collector_tasks.reconcile_collector_etl_local_state.run(**enqueue.call_args.kwargs)
            self.assertFalse(CollectorStartRecovery.objects.filter(pk=pending.pk).exists())
            self.config.refresh_from_db()
            self.assertIsNone(self.config.table_id)
            self.assertFalse(remote["is_enable"])
            switch.assert_called_once()
            modify.side_effect = lambda params: remote.update(params)
            host.start()
            self.assertTrue(remote["is_enable"])
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_assessed_write_reuses_only_its_own_successful_ticket_after_rejection(self):
        with self._supersede_while_active() as (host, approval, ticket, remote, switch, modify, enqueue):
            host.stop()
            self._retry_pending()
            approval.ticket_info.return_value = {"fields": [{"key": "approval_result", "value": "false"}]}
            approval.update_collect_itsm_status(ticket)
            host.start()
            handler = transfer.TransferEtlHandler(self.config.pk)
            data = {
                **self.params,
                "need_assessment": True,
                "assessment_config": {"need_approval": False, "approvals": [], "log_assessment": "sample"},
            }
            with (
                patch.object(ItsmHandler, "create_ticket", side_effect=["first", "second"]),
                patch.object(ItsmHandler, "generate_collector_detail_itsm_form", return_value="sample"),
                patch.object(CollectorConfig, "generate_itsm_title", return_value="sample"),
            ):
                self.assertTrue(handler.itsm_pre_hook(data, self.config.pk)[1])
                self.config.set_itsm_applying("replaced")
                self.config.set_itsm_success()
                with self.assertRaises(collector.ValidationError):
                    handler.update_or_create(**self.params)
                self.assertTrue(handler.itsm_pre_hook(data, self.config.pk)[1])
                with self.assertRaises(storage_base.ValidationError):
                    transfer.TransferEtlHandler(self.config.pk).update_or_create(
                        **self.params, approved_ticket_sn="second"
                    )
                modify.assert_not_called()
                handler.update_or_create(**self.params)
            modify.assert_called_once()
            self.assertTrue(modify.call_args.args[0]["is_enable"])
            self.config.refresh_from_db()
            self.assertEqual(self.config.table_id, remote["table_id"])
            self.assertFalse(CollectorStartRecovery.objects.exists())

    def test_failed_recovery_dispatch_is_retried_from_database_and_cleared_after_stop(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            host.stop()
            approval.update_collect_itsm_status(ticket)
            enqueue.side_effect = RuntimeError("queue unavailable")
            with patch.object(host, "_pre_start", side_effect=RuntimeError("start failed")):
                with self.assertRaisesRegex(RuntimeError, "start failed"):
                    host.start()
            pending = CollectorStartRecovery.objects.get(action=CollectorStartRecovery.TABLE)
            with self._approved_table_recovery(create, enqueue) as (_, state):
                self.assertEqual(pending.payload["etl_revision"], state["etl_revision"])
                enqueue.reset_mock(side_effect=True)
                CollectorStartRecovery.objects.filter(pk=pending.pk).update(retry_at=timezone.now())
                collector_tasks.retry_collector_start_recovery()
                collector_tasks.retry_collector_start_recovery()
                enqueue.assert_called_once()
                self.assertEqual(enqueue.call_args.kwargs["recovery_id"], pending.pk)
                kwargs = enqueue.call_args.kwargs
                collector_tasks.reconcile_collector_etl_local_state.run(**{**kwargs, "bk_tenant_id": "other"})
                self.assertTrue(CollectorStartRecovery.objects.filter(pk=pending.pk).exists())
                with self.captureOnCommitCallbacks(execute=True):
                    collector_tasks.reconcile_collector_etl_local_state.run(**kwargs)
                collector_tasks.reconcile_collector_etl_local_state.run(**kwargs)
                self.assertFalse(CollectorStartRecovery.objects.filter(pk=pending.pk).exists())
                switch.assert_called_once()
                self.assertFalse(switch.call_args.args[0]["is_enable"])

    def test_retry_skips_restarted_or_replaced_subscription(self):
        with patch.object(collector.NodeApi, "switch_subscription") as switch:
            for active, current in [(True, 1), (False, 2)]:
                with self.subTest(active=active, current=current):
                    CollectorConfig.objects.filter(pk=self.config.pk).update(is_active=active, subscription_id=current)
                    pending = CollectorStartRecovery.pending(
                        self.config.pk, CollectorStartRecovery.SUBSCRIPTION, {"subscription_id": 1}
                    )
                    CollectorStartRecovery.objects.filter(pk=pending.pk).update(retry_at=timezone.now())
                    collector_tasks.retry_collector_start_recovery()
                    switch.assert_not_called()
                    self.assertFalse(CollectorStartRecovery.objects.filter(pk=pending.pk).exists())

    def test_another_worker_already_claimed_the_next_recovery(self):
        for _ in range(2):
            CollectorStartRecovery.pending(self.config.pk, CollectorStartRecovery.TABLE, {})
        due = CollectorStartRecovery.objects.filter(collector_config_id=self.config.pk)
        due.update(retry_at=timezone.now())

        def competing_worker(**kwargs):
            claimed = due.get(pk=kwargs["recovery_id"])
            due.exclude(pk=claimed.pk).update(retry_at=claimed.retry_at)

        with patch.object(
            collector_tasks.reconcile_collector_etl_local_state, "delay", side_effect=competing_worker
        ) as send:
            collector_tasks.retry_collector_start_recovery()
            send.assert_called_once()

    def test_recovery_retries_one_failure_without_leaking_tenant_or_resurrecting_deleted_collector(self):
        pending = CollectorStartRecovery.pending(self.config.pk, CollectorStartRecovery.TABLE, {})
        with patch.object(local._local, "bk_tenant_id", "outer", create=True):
            CollectorStartRecovery.objects.filter(pk=pending.pk).update(retry_at=timezone.now())
            with patch.object(
                collector_tasks.reconcile_collector_etl_local_state, "delay", side_effect=RuntimeError("offline")
            ):
                collector_tasks.retry_collector_start_recovery()
            self.assertEqual(collector_tasks.get_local_param("bk_tenant_id"), "outer")
            pending.refresh_from_db()
            self.assertGreater(pending.retry_at, timezone.now())
            CollectorConfig.objects.filter(pk=self.config.pk).update(is_deleted=True)
            collector_tasks.reconcile_collector_etl_local_state.run(
                collector_config_id=self.config.pk,
                local_state={},
                bk_tenant_id=pending.bk_tenant_id,
                recovery_id=pending.pk,
            )
            self.assertEqual(collector_tasks.get_local_param("bk_tenant_id"), "outer")
            self.assertFalse(CollectorStartRecovery.objects.filter(pk=pending.pk).exists())

    def test_dispatch_survives_recovery_record_failure(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            host.stop()
            approval.update_collect_itsm_status(ticket)
            with (
                patch.object(CollectorStartRecovery, "pending", side_effect=RuntimeError("db unavailable")),
                patch.object(host, "_pre_start", side_effect=RuntimeError("start failed")),
                self.assertRaisesRegex(RuntimeError, "start failed"),
            ):
                host.start()
            enqueue.assert_called_once()
            self.assertNotIn("recovery_id", enqueue.call_args.kwargs)
            self.assertEqual(enqueue.call_args.kwargs["local_state"]["itsm_ticket_sn"], ticket["sn"])

    def test_rejected_approval_never_installs_its_rules(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            host.stop()
            approval.ticket_info.return_value = {"fields": [{"key": "approval_result", "value": "false"}]}
            approval.update_collect_itsm_status(ticket)
            host.start()
            self.config.refresh_from_db()
            self.assertFalse(self.config.itsm_has_success())
            create.assert_not_called()
            enqueue.assert_not_called()

    def test_subscription_compensation_failure_retries_without_masking_start_error(self):
        self.config.collector_scenario_id = "row"
        self.config.subscription_id = 1
        self.config.table_id = None
        self.config.is_active = False
        self.config.save()
        host = HostCollectorHandler(self.config.pk)
        with (
            self._index_services(),
            patch.object(host, "_run_subscription_task", side_effect=RuntimeError("dispatch failed")),
            patch.object(
                collector.NodeApi, "switch_subscription", side_effect=[None, RuntimeError("offline"), None]
            ) as switch,
            patch.object(collector.NodeApi, "run_subscription_task", return_value={"task_id": 1}) as stop_task,
        ):
            with self.assertRaisesRegex(RuntimeError, "dispatch failed"):
                host.start()
            pending = CollectorStartRecovery.objects.get(action=CollectorStartRecovery.SUBSCRIPTION)
            CollectorStartRecovery.objects.filter(pk=pending.pk).update(retry_at=timezone.now())
            collector_tasks.retry_collector_start_recovery()
            self.assertEqual(
                [call.args[0]["action"] for call in switch.call_args_list], ["enable", "disable", "disable"]
            )
            HostCollectorHandler.stop_rolled_back_subscription(pending)
            stop_task.assert_called_once()
            self.assertFalse(CollectorStartRecovery.objects.filter(pk=pending.pk).exists())

    def test_assessment_publishes_ticket_and_configuration_together(self):
        permit = {"need_approval": True, "approvals": ["reviewer"], "log_assessment": "sample"}
        data = {**self.params, "need_assessment": True, "assessment_config": permit}
        handler = transfer.TransferEtlHandler(self.config.pk)
        with (
            patch.object(etl.FeatureToggleObject, "switch", return_value=True),
            patch.object(ItsmHandler, "create_ticket", side_effect=["first", "second", "third"]),
            patch.object(ItsmHandler, "collect_itsm_status", return_value={"status": "applying"}),
            patch.object(ItsmHandler, "generate_collector_detail_itsm_form", return_value="sample"),
            patch.object(CollectorConfig, "generate_itsm_title", return_value="sample"),
        ):
            with patch.object(ItsmEtlConfig.objects, "create", side_effect=RuntimeError("unavailable")):
                with self.assertRaisesRegex(RuntimeError, "unavailable"):
                    handler.itsm_pre_hook(data, self.config.pk)
            self.config.refresh_from_db()
            self.assertFalse(self.config.itsm_has_appling())
            self.assertFalse(handler.itsm_pre_hook(data, self.config.pk)[1])
            self.assertTrue(ItsmEtlConfig.objects.filter(ticket_sn="second").exists())
            permit["need_approval"] = False
            self.assertTrue(handler.itsm_pre_hook(data, self.config.pk)[1])
            self.config.refresh_from_db()
            self.assertTrue(self.config.itsm_has_success())
            self.assertFalse(ItsmEtlConfig.objects.filter(ticket_sn="third").exists())

    def test_start_audit_queue_failure_does_not_rollback_approved_creation(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            host.stop()
            approval.update_collect_itsm_status(ticket)
            with patch.object(collector, "user_operation_record") as audit:
                audit.delay.side_effect = RuntimeError("queue unavailable")
                with self.captureOnCommitCallbacks(execute=True):
                    host.start()
                    audit.delay.assert_not_called()
                audit.delay.assert_called_once()
                audit.assert_called_once_with(audit.delay.call_args.args[0])
            self.config.refresh_from_db()
            self.assertTrue(self.config.is_active)
            self.assertEqual(self.config.table_id, create.return_value["table_id"])
            enqueue.assert_not_called()

    def test_start_stays_committed_if_both_audit_writes_fail(self):
        with (
            self._index_services(),
            patch.object(collector, "user_operation_record", side_effect=RuntimeError("audit unavailable")) as audit,
            patch.object(collector.logger, "exception") as log,
            patch.object(transfer.TransferApi, "switch_result_table"),
        ):
            audit.delay.side_effect = RuntimeError("queue unavailable")
            CollectorConfig.objects.filter(pk=self.config.pk).update(is_active=False, etl_config="bk_log_text")
            with self.captureOnCommitCallbacks(execute=True):
                HostCollectorHandler(self.config.pk).start()
            self.config.refresh_from_db()
            self.assertTrue(self.config.is_active)
            log.assert_called_once()

    def test_approved_table_recovers_after_start_hook_failure(self):
        with self._initial_approval() as (host, approval, ticket, create, switch, enqueue):
            host.stop()
            approval.update_collect_itsm_status(ticket)
            with (
                patch.object(host, "_pre_start", side_effect=RuntimeError("start failed")),
                self.assertRaisesRegex(RuntimeError, "start failed"),
            ):
                collector.CollectorHandler.start(host)
            with self._approved_table_recovery(create, enqueue) as (handler, state):
                with self.captureOnCommitCallbacks(execute=True):
                    handler.reconcile_local_state(**state)
                switch.assert_called_once()
                self.assertIs(switch.call_args.args[0]["is_enable"], False)

    def test_stop_retry_rechecks_index_ownership_and_table_binding(self):
        state, option = self._fail_initial_write(with_placeholder=True)
        handler = transfer.TransferEtlHandler(self.config.pk)
        CollectorConfig.objects.filter(pk=self.config.pk).update(is_active=False)
        with (
            self._index_services(),
            patch.object(
                transfer.TransferApi, "get_result_table_uncached", return_value=self._remote_table(state, option)
            ),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={state["table_id"]: {"cluster_config": {"cluster_id": 2}}},
            ),
            patch.object(transfer.TransferApi, "switch_result_table") as switch,
        ):
            for change in ({"collector_config_id": None}, {"is_deleted": True}):
                LogIndexSet.objects.filter(pk=self.index.pk).update(**change)
                self.assertIsNone(handler.reconcile_local_state(**state))
                self.index.save(update_fields=list(change))
            with self.captureOnCommitCallbacks(execute=True):
                handler.reconcile_local_state(**state)
                LogIndexSet.objects.filter(pk=self.index.pk).update(storage_cluster_id=3)
            CollectorConfig.objects.filter(pk=self.config.pk).update(table_id="sample.replaced")
            handler.reconcile_local_state(**state)
            switch.assert_not_called()

    def test_stop_preserving_placeholder_search_still_disables_recovered_table(self):
        state, option = self._fail_initial_write(with_placeholder=True, restart=True)
        host = HostCollectorHandler(self.config.pk)
        handler = transfer.TransferEtlHandler(self.config.pk)
        with (
            self._index_services(),
            patch.object(
                transfer.TransferApi, "get_result_table_uncached", return_value=self._remote_table(state, option)
            ),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={state["table_id"]: {"cluster_config": {"cluster_id": 2}}},
            ),
            patch.object(
                transfer.TransferApi, "switch_result_table", side_effect=[RuntimeError("stop failed"), None]
            ) as switch,
        ):
            host.stop(is_stop_index_set=False)
            with self.assertRaisesRegex(RuntimeError, "stop failed"), self.captureOnCommitCallbacks(execute=True):
                result = handler.reconcile_local_state(**state)
            self.assertTrue(result["is_active"])
            handler.reconcile_local_state(**state)
            self.assertEqual([call.args[0]["is_enable"] for call in switch.call_args_list], [False, False])
            self.index.refresh_from_db()
            self.assertTrue(self.index.is_active)
            self.assertEqual(LogIndexSetData.objects.get(index_set_id=self.index.pk).result_table_id, state["table_id"])

    def _fail_initial_write(self, *, fail_table_save=False, with_placeholder=False, restart=False):
        CollectorConfig.objects.filter(pk=self.config.pk).update(table_id=None, index_set_id=None, enable_v4=False)
        if with_placeholder:
            self.config.refresh_from_db()
            self.index = self.config.create_index_set()
            self.assertFalse(self.index.is_active)
            if restart:
                host = HostCollectorHandler(self.config.pk)
                with self._index_services():
                    host.stop()
                    host.start()
                self.index.refresh_from_db()
                self.assertTrue(self.index.is_active)
        handler = transfer.TransferEtlHandler(self.config.pk)
        table_id = collector.CollectorHandler.build_result_table_id(1, self.params["table_id"])
        failure = RuntimeError("local write failed")
        fail_write = (
            patch.object(CollectorConfig, "save", side_effect=failure)
            if fail_table_save
            else patch.object(handler, "_update_or_create_index_set", side_effect=failure)
        )
        with (
            patch.object(transfer, "StorageHandler") as storage,
            patch.object(storage_base.TransferApi, "get_result_table_uncached", return_value={}),
            patch.object(storage_base.FeatureToggleObject, "switch", return_value=not fail_table_save),
            patch.object(storage_base, "get_es_config", return_value={"ES_DATE_FORMAT": "%Y%m%d", "ES_SLICE_GAP": 1}),
            patch.object(
                storage_base.TransferApi, "create_result_table", return_value={"table_id": table_id}
            ) as create,
            fail_write,
            patch("apps.log_databus.tasks.collector.reconcile_collector_etl_local_state.delay") as enqueue,
        ):
            storage.return_value.get_cluster_info_by_id.return_value = {"cluster_config": {"version": "7.x"}}
            with self.assertRaisesRegex(RuntimeError, "local write failed"):
                handler.update_or_create(
                    **self.params, username="tester", labels={"scene": "initial"}, sync_scene_tags=True
                )
        self.config.refresh_from_db()
        self.assertIsNone(self.config.table_id)
        self.assertFalse(self.config.enable_v4)
        state = enqueue.call_args.kwargs["local_state"]
        self.assertEqual(state["table_id"], table_id)
        option = create.call_args.args[0]["option"]
        self.assertTrue(state["etl_revision"])
        self.assertEqual(option["bklog_etl_revision"], state["etl_revision"])
        return state, option

    def test_first_table_id_save_failure_is_recoverable(self):
        self._fail_initial_write(fail_table_save=True)

    def test_first_non_custom_write_rolls_back_table_id_with_placeholder(self):
        # 普通采集首次建表也不能单独提交 table_id。
        CollectorConfig.objects.filter(pk=self.config.pk).update(collector_scenario_id="row")
        state, _ = self._fail_initial_write(with_placeholder=True)
        self.assertEqual(state["placeholder_index_set_id"], self.index.pk)
        self.assertTrue(state["result_table_fields"]["enable_v4"])
        self.index.refresh_from_db()
        self.assertFalse(self.index.is_active)

    def _remote_table(self, state, option):
        return {
            "table_id": state["table_id"],
            "bk_data_id": self.config.bk_data_id,
            "default_storage": "elasticsearch",
            "option": option,
            "is_enable": True,
            "labels": {"scene": "initial"},
        }

    @contextmanager
    def _index_services(self):
        with (
            patch.object(index_set.LogIndexSetHandler, "sync_router"),
            patch.object(index_set.Permission, "grant_creator_action"),
            patch.object(index_set.sync_single_index_set_mapping_snapshot, "delay") as snapshot,
            patch.object(index_set.sync_index_set_archive, "delay") as archive,
            patch.object(index_set.user_operation_record, "delay"),
        ):
            yield snapshot, archive

    def test_initial_retry_preserves_remote_v4_and_commits_before_auxiliary_tasks(self):
        CollectorConfig.objects.filter(pk=self.config.pk).update(collector_scenario_id="row")
        state, option = self._fail_initial_write(with_placeholder=True)
        remote = self._remote_table(state, option)
        handler = transfer.TransferEtlHandler(self.config.pk)
        with (
            self._index_services() as (snapshot, archive),
            patch.object(transfer, "StorageHandler") as storage,
            patch.object(storage_base, "get_es_config", return_value={"ES_DATE_FORMAT": "%Y%m%d", "ES_SLICE_GAP": 1}),
            patch.object(storage_base.FeatureToggleObject, "switch", return_value=False),
            patch.object(transfer.TransferApi, "get_result_table", side_effect=AssertionError("cached table")),
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote),
            patch("apps.log_databus.tasks.collector.modify_result_table_sync") as submit,
            patch("apps.log_databus.tasks.collector.reconcile_collector_etl_local_state.delay") as enqueue,
            patch.object(index_set.logger, "exception") as log_error,
        ):
            storage.return_value.get_cluster_info_by_id.return_value = {"cluster_config": {"version": "7.x"}}
            snapshot.side_effect = archive.side_effect = RuntimeError("queue unavailable")
            with self.captureOnCommitCallbacks(execute=True):
                handler.update_or_create(**self.params, username="tester")
                snapshot.assert_not_called()
                archive.assert_not_called()
            snapshot.assert_called_once_with(self.index.pk)
            archive.assert_called_once_with(self.index.pk)
            self.assertEqual(log_error.call_count, 2)
            enqueue.assert_not_called()
            submit.assert_called_once()
            latest = submit.call_args.args[0]
            self.assertTrue(migration.get_clean_rules(latest))
            self.assertNotEqual(latest["option"]["bklog_etl_revision"], state["etl_revision"])
            with patch.object(
                transfer.TransferApi, "get_result_table_uncached", return_value={**latest, "is_enable": True}
            ):
                self.assertIsNone(handler.reconcile_local_state(**state))
        self.config.refresh_from_db()
        self.assertTrue(self.config.enable_v4)
        self.assertEqual(self.config.table_id, state["table_id"])
        self.assertTrue(CleanStash.objects.filter(collector_config_id=self.config.pk).exists())

    def test_initial_retry_checks_remote_identity_before_modifying(self):
        state, option = self._fail_initial_write()
        remote = self._remote_table(state, option)
        with (
            patch.object(transfer, "StorageHandler") as storage,
            patch.object(storage_base, "get_es_config", return_value={"ES_DATE_FORMAT": "%Y%m%d", "ES_SLICE_GAP": 1}),
            patch.object(transfer.TransferApi, "get_result_table", side_effect=AssertionError("cached table")),
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote),
            patch("apps.log_databus.tasks.collector.modify_result_table_sync") as submit,
        ):
            storage.return_value.get_cluster_info_by_id.return_value = {"cluster_config": {"version": "7.x"}}
            for key, value in (
                ("bk_data_id", 4),
                ("bk_data_id", None),
                ("table_id", "sample.other"),
                ("option", None),
                ("is_enable", None),
                ("is_enable", False),
            ):
                with self.subTest(key=key, value=value), patch.dict(remote, {key: value}):
                    with self.assertRaises(storage_base.ValidationError):
                        transfer.TransferEtlHandler(self.config.pk).update_or_create(**self.params, username="tester")
            submit.assert_not_called()

    def test_index_creation_discards_rolled_back_callbacks_and_isolates_queue_failure(self):
        def create():
            return index_set.IndexSetHandler.create(
                index_set_name="sample", space_uid="sample", scenario_id="log", view_roles=[], indexes=[]
            )

        with self._index_services() as (snapshot, archive), patch.object(index_set.logger, "exception") as log_error:
            snapshot.side_effect = RuntimeError("queue unavailable")
            with self.captureOnCommitCallbacks(execute=True):
                with self.assertRaisesRegex(RuntimeError, "rollback"), transfer.transaction.atomic():
                    create()
                    raise RuntimeError("rollback")
                index = create()
                snapshot.assert_not_called()
            snapshot.assert_called_once_with(index.pk)
            archive.assert_not_called()
            log_error.assert_called_once()
            self.assertTrue(LogIndexSet.objects.filter(pk=index.pk).exists())

    def test_stop_before_first_recovery_disables_only_verified_table_and_allows_restart(self):
        CollectorConfig.objects.filter(pk=self.config.pk).update(collector_scenario_id="row")
        state, option = self._fail_initial_write(with_placeholder=True, restart=True)
        self.assertEqual(state["placeholder_index_set_id"], self.index.pk)
        table_id = state["table_id"]
        remote = self._remote_table(state, option)
        handler = transfer.TransferEtlHandler(self.config.pk)
        host = HostCollectorHandler(self.config.pk)
        with (
            self._index_services(),
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={table_id: {"cluster_config": {"cluster_id": 2}}},
            ),
            patch.object(transfer.TransferApi, "switch_result_table") as switch,
        ):
            host.stop()
            with self.assertRaises(collector.CollectorActiveException):
                handler.update_or_create(**self.params, username="tester")
            for key, value in (("bk_data_id", 4), ("table_id", "sample.other"), ("option", {})):
                with self.subTest(key=key), patch.dict(remote, {key: value}):
                    self.assertIsNone(handler.reconcile_local_state(**state))
            switch.assert_not_called()
            with self.captureOnCommitCallbacks(execute=True):
                handler.reconcile_local_state(**state)
                switch.assert_not_called()
            switch.assert_called_once()
            self.assertEqual(switch.call_args.args[0]["table_id"], table_id)
            self.assertIs(switch.call_args.args[0]["is_enable"], False)
            self.config.refresh_from_db()
            self.index.refresh_from_db()
            self.assertFalse(self.config.is_active)
            self.assertFalse(self.index.is_active)
            self.assertEqual(self.config.table_id, table_id)
            self.assertEqual(LogIndexSetData.objects.get(index_set_id=self.index.pk).result_table_id, table_id)
            remote["is_enable"] = False
            self.assertIsNone(handler.reconcile_local_state(**state))
            switch.assert_called_once()
            host.start()
            self.assertIs(switch.call_args.args[0]["is_enable"], True)
            self.index.refresh_from_db()
            self.assertTrue(self.index.is_active)

    def test_recovery_handles_lost_stop_response_without_switching_twice(self):
        state, option = self._fail_initial_write()
        remote = self._remote_table(state, option)
        CollectorConfig.objects.filter(pk=self.config.pk).update(is_active=False)
        handler = transfer.TransferEtlHandler(self.config.pk)
        with (
            self._index_services(),
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={state["table_id"]: {"cluster_config": {"cluster_id": 2}}},
            ),
            patch.object(
                transfer.TransferApi, "switch_result_table", side_effect=RuntimeError("lost response")
            ) as switch,
        ):
            with self.assertRaisesRegex(RuntimeError, "lost response"), self.captureOnCommitCallbacks(execute=True):
                handler.reconcile_local_state(**state)
            self.config.refresh_from_db()
            self.assertEqual(self.config.table_id, state["table_id"])
            self.assertFalse(LogIndexSet.objects.get(pk=self.config.index_set_id).is_active)
            remote["is_enable"] = False
            handler.reconcile_local_state(**state)
            switch.assert_called_once()
            self.config.refresh_from_db()
            self.assertEqual(self.config.table_id, state["table_id"])
            self.assertFalse(self.config.is_active)
            self.assertFalse(LogIndexSet.objects.get(pk=self.config.index_set_id).is_active)

    def test_failed_stop_retries_only_for_matching_table_and_storage(self):
        state, option = self._fail_initial_write(with_placeholder=True)
        remote = self._remote_table(state, option)
        handler = transfer.TransferEtlHandler(self.config.pk)
        cluster = {"cluster_id": 2}
        with (
            self._index_services(),
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={state["table_id"]: {"cluster_config": cluster}},
            ),
            patch.object(
                transfer.TransferApi, "switch_result_table", side_effect=[RuntimeError("unavailable"), None]
            ) as switch,
        ):
            HostCollectorHandler(self.config.pk).stop()
            with self.assertRaisesRegex(RuntimeError, "unavailable"), self.captureOnCommitCallbacks(execute=True):
                handler.reconcile_local_state(**state)
            with patch.object(handler, "_persist_local_state") as persist:
                with patch.dict(remote, option={}):
                    handler.reconcile_local_state(**state)
                with patch.dict(cluster, cluster_id=3):
                    handler.reconcile_local_state(**state)
                switch.assert_called_once()
                handler.reconcile_local_state(**state)
                persist.assert_not_called()
            self.assertEqual([call.args[0]["is_enable"] for call in switch.call_args_list], [False, False])

    def test_restart_before_stop_retry_reenables_table_and_prevents_stale_write(self):
        state, option = self._fail_initial_write()
        remote = self._remote_table(state, option)
        handler = transfer.TransferEtlHandler(self.config.pk)
        host = HostCollectorHandler(self.config.pk)
        with (
            self._index_services(),
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={state["table_id"]: {"cluster_config": {"cluster_id": 2}}},
            ),
            patch.object(
                transfer.TransferApi, "switch_result_table", side_effect=[RuntimeError("lost response"), None]
            ) as switch,
        ):
            host.stop()
            with self.assertRaisesRegex(RuntimeError, "lost response"), self.captureOnCommitCallbacks(execute=True):
                handler.reconcile_local_state(**state)
            remote["is_enable"] = False
            host.start()
            self.assertEqual([call.args[0]["is_enable"] for call in switch.call_args_list], [False, True])
            remote["is_enable"] = True
            with patch.object(handler, "_persist_local_state") as persist:
                handler.reconcile_local_state(**state)
                persist.assert_not_called()
            self.assertEqual(switch.call_count, 2)

    def test_first_write_recovers_the_original_placeholder_but_not_a_stopped_index(self):
        state, option = self._fail_initial_write(with_placeholder=True)
        self.assertEqual(state["placeholder_index_set_id"], self.index.pk)
        table_id = state["table_id"]
        remote = self._remote_table(state, option)
        handler = transfer.TransferEtlHandler(self.config.pk)
        with (
            self._index_services(),
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={table_id: {"cluster_config": {"cluster_id": 2}}},
            ),
        ):
            for placeholder_id in (None, self.index.pk + 1):
                with self.subTest(placeholder_id=placeholder_id):
                    mismatched = {**state, "placeholder_index_set_id": placeholder_id}
                    self.assertIsNone(handler.reconcile_local_state(**mismatched))
            with patch.dict(remote, is_enable=False):
                self.assertIsNone(handler.reconcile_local_state(**state))
            self.index.refresh_from_db()
            self.assertFalse(self.index.is_active)
            handler.reconcile_local_state(**state)
            self.config.refresh_from_db()
            self.index.refresh_from_db()
            self.assertEqual(self.config.table_id, table_id)
            self.assertEqual(self.config.index_set_id, self.index.pk)
            self.assertTrue(self.index.is_active)
            self.assertEqual(self.index.storage_cluster_id, 2)
            self.assertEqual(LogIndexSetData.objects.get(index_set_id=self.index.pk).result_table_id, table_id)
            self.assertEqual(CleanStash.objects.get(collector_config_id=self.config.pk).clean_type, state["etl_config"])
            index_set.IndexSetHandler(self.index.pk).stop()
            self.assertIsNone(handler.reconcile_local_state(**state))
            self.index.refresh_from_db()
            self.assertFalse(self.index.is_active)

    def test_create_recovers_verified_table_before_creating_index(self):
        state, option = self._fail_initial_write()
        table_id = state["table_id"]

        def create_index(**kwargs):
            self.config.refresh_from_db()
            self.assertEqual(self.config.table_id, table_id)
            self.assertEqual(kwargs["indexes"][0]["result_table_id"], table_id)
            return self.index

        remote = {
            "table_id": table_id,
            "bk_data_id": 3,
            "default_storage": "elasticsearch",
            "option": option,
            "is_enable": True,
            "labels": {"scene": "initial"},
        }
        with (
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=remote) as get_table,
            patch.object(transfer.TransferApi, "get_result_table_storage") as get_storage,
            patch.object(transfer.CollectorHandler, "create_clean_stash"),
            patch.object(etl.IndexSetHandler, "create", side_effect=create_index) as index_create,
        ):
            recovery = transfer.TransferEtlHandler(self.config.pk)
            for key in ("default_storage", "is_enable", "bk_data_id", "table_id"):
                with self.subTest(key=key), patch.dict(remote, {key: None}):
                    with self.assertRaisesRegex(RuntimeError, "Missing result table"):
                        recovery.reconcile_local_state(**state)
            with patch.dict(remote, option={}):
                self.assertIsNone(recovery.reconcile_local_state(**{**state, "etl_revision": None}))
            get_storage.return_value = {}
            with self.assertRaisesRegex(RuntimeError, "Missing storage cluster"):
                recovery.reconcile_local_state(**state)
            get_storage.return_value = {table_id: {"cluster_config": {"cluster_id": 2}}}
            for key, value in (("bk_data_id", 4), ("table_id", "sample.other"), ("option", {})):
                with self.subTest(key=key), patch.dict(remote, {key: value}):
                    self.assertIsNone(recovery.reconcile_local_state(**state))
            self.config.refresh_from_db()
            self.assertIsNone(self.config.table_id)
            index_create.assert_not_called()
            recovery.reconcile_local_state(**state)
            get_table.assert_called_with(params={"table_id": table_id})
            index_create.assert_called_once()
        self.config.refresh_from_db()
        self.assertEqual(self.config.index_set_id, self.index.pk)
        self.assertTrue(self.config.enable_v4)
        self.assertEqual(self.config.storage_replies, 0)
        self.index.refresh_from_db()
        self.assertEqual(
            self.index.tag_ids,
            [str(collector.IndexSetTag.get_tag_id("scene", value="initial", tag_type=collector.TAG_TYPE_SCENE))],
        )

    def test_delayed_reconciliation_cannot_overwrite_newer_same_cluster_write(self):
        self.assertEqual(transfer.TransferApi.get_result_table_uncached.cache_time, 0)
        self.assertGreater(transfer.TransferApi.get_result_table.cache_time, 0)
        handler = transfer.TransferEtlHandler(self.config.pk)
        table_id = self.config.table_id
        remote = self._remote_table({"table_id": table_id}, {})

        def write_index(**kwargs):
            LogIndexSet.objects.filter(pk=self.index.pk).update(target_fields=kwargs["target_fields"])
            return self.index

        with (
            patch.object(transfer, "StorageHandler") as storage,
            patch.object(
                storage_base.TransferApi,
                "get_result_table_uncached",
                return_value=remote,
            ),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={table_id: {"cluster_config": {"cluster_id": 2}}},
            ),
            patch.object(storage_base, "get_es_config", return_value={"ES_DATE_FORMAT": "%Y%m%d", "ES_SLICE_GAP": 1}),
            patch("apps.log_databus.tasks.collector.modify_result_table_sync", side_effect=remote.update) as submit,
            patch("apps.log_databus.tasks.collector.reconcile_collector_etl_local_state.delay") as enqueue,
            patch.object(
                transfer.CollectorHandler, "create_clean_stash", side_effect=[RuntimeError("stash failed"), None, None]
            ) as stash,
            patch.object(transfer.user_operation_record, "delay"),
            patch.object(etl.IndexSetHandler, "update", side_effect=write_index) as update_index,
        ):
            storage.return_value.get_cluster_info_by_id.return_value = {"cluster_config": {"version": "7.x"}}
            with self.assertRaisesRegex(RuntimeError, "stash failed"):
                handler.update_or_create(**self.params, target_fields=["first"], username="tester")
            state = enqueue.call_args.kwargs["local_state"]
            first = submit.call_args.args[0]
            self.assertEqual(state["etl_revision"], first["option"]["bklog_etl_revision"])
            handler.update_or_create(**self.params, target_fields=["second"], username="tester")
            latest = {**submit.call_args.args[0], "is_enable": True}
            self.assertNotEqual(latest["option"]["bklog_etl_revision"], state["etl_revision"])
            with (
                patch.object(transfer.TransferApi, "get_result_table_uncached", return_value=latest),
                patch.object(
                    transfer.TransferApi,
                    "get_result_table_storage",
                    return_value={table_id: {"cluster_config": {"cluster_id": 2}}},
                ),
            ):
                self.assertIsNone(handler.reconcile_local_state(**state))
                self.assertIsNone(handler.reconcile_local_state(**{**state, "etl_revision": None}))
            # 首次失败，第二次写前先恢复，再应用显式提交的新字段。旧任务重放不再写入。
            self.assertEqual(stash.call_count, 3)
            self.assertEqual(update_index.call_count, 3)
        self.index.refresh_from_db()
        self.assertEqual(self.index.target_fields, ["second"])

    def test_audit_is_only_sent_after_commit_and_failure_does_not_undo_update(self):
        handler = collector.CollectorHandler(data=self.config)
        with (
            patch.object(handler, "build_bk_data_name", return_value=self.config.bk_data_name),
            patch.object(collector.CollectorHandler, "obtain_parent_index_set_ids"),
            patch.object(collector, "IndexSetHandler"),
            patch.object(collector, "get_request_username", return_value="tester"),
            patch.object(
                collector.user_operation_record, "delay", side_effect=RuntimeError("queue unavailable")
            ) as send,
            patch.object(collector.logger, "exception") as log_error,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                handler.custom_update(collector_config_name="sample", category_id="application", description="updated")
                send.assert_not_called()
            send.assert_called_once()
            log_error.assert_called_once()
        self.config.refresh_from_db()
        self.assertEqual(self.config.description, "updated")

    def test_template_bound_after_monitor_preflight_rejects_both_manual_writes(self):
        custom = collector.CollectorHandler(data=self.config)
        handler = transfer.TransferEtlHandler(self.config.pk)
        CollectorConfig.objects.filter(pk=self.config.pk).update(clean_template_id=9)
        for serializer, method, params in (
            (CollectorEtlStorageSerializer, handler.update_or_create, self.params),
            (CustomUpdateSerializer, custom.custom_update, {"collector_config_name": "edited"}),
        ):
            with self.subTest(serializer=serializer.__name__):
                data = serializer(data={**params, "require_unbound_template": True})
                self.assertTrue(data.is_valid(), data.errors)
                with self.assertRaisesRegex(collector.ValidationError, "clean_template_id"):
                    method(**data.validated_data)
        self.config.refresh_from_db()
        self.assertEqual(self.config.clean_template_id, 9)
        self.assertEqual(self.config.collector_config_name, "sample")

    def test_result_table_and_index_use_latest_fields_and_preserve_explicit_clear(self):
        handler = transfer.TransferEtlHandler(self.config.pk)
        LogIndexSet.objects.filter(pk=self.index.pk).update(target_fields=["latest"])
        with (
            patch.object(transfer, "StorageHandler") as storage,
            patch.object(
                storage_base.TransferApi,
                "get_result_table_uncached",
                return_value=self._remote_table({"table_id": self.config.table_id}, {}),
            ),
            patch.object(storage_base, "get_es_config", return_value={"ES_DATE_FORMAT": "%Y%m%d", "ES_SLICE_GAP": 1}),
            patch("apps.log_databus.tasks.collector.modify_result_table_sync") as submit,
            patch("apps.log_databus.tasks.collector.modify_result_table.delay") as enqueue,
            patch.object(transfer.CollectorHandler, "create_clean_stash"),
            patch.object(transfer.user_operation_record, "delay"),
            patch.object(etl.IndexSetHandler, "update", return_value=self.index) as update_index,
        ):
            storage.return_value.get_cluster_info_by_id.return_value = {"cluster_config": {"version": "7.x"}}
            handler.update_or_create(**self.params, sort_fields=[], username="tester")
        enqueue.assert_not_called()
        submit.assert_called_once()
        payload = submit.call_args.args[0]
        keys = payload["option"]["log_v4_data_link"]["es_storage_config"]["unique_field_list"]
        self.assertIn("latest", keys)
        self.assertNotIn("old", keys)
        self.assertNotIn("sort_key", keys)
        self.assertEqual(update_index.call_args.kwargs["target_fields"], ["latest"])
        self.assertEqual(update_index.call_args.kwargs["sort_fields"], [])
        self.assertEqual(payload["default_storage_config"]["warm_phase_days"], 0)
        self.assertEqual(payload["default_storage_config"]["warm_phase_settings"], {})


class TestIndexSetFieldPreservation(TestCase):
    def test_non_custom_partial_update_preserves_changes_made_during_metadata_write(self):
        index_set = LogIndexSet.objects.create(
            index_set_name="sample",
            scenario_id="log",
            storage_cluster_id=2,
            target_fields=["old"],
            sort_fields=["time"],
        )
        handler = transfer.TransferEtlHandler()
        handler.data = Mock(
            collector_scenario_id="row",
            index_set_id=index_set.pk,
            collector_config_name="sample",
            bk_biz_id=1,
            table_id="sample",
            clean_template_id=None,
            is_clustering=False,
        )

        def update_metadata(*args, **kwargs):
            self.assertEqual(kwargs["target_fields"], ["old"])
            self.assertEqual(kwargs["sort_fields"], [])
            LogIndexSet.objects.filter(pk=index_set.pk).update(target_fields=["new"])

        with (
            patch.object(transfer, "StorageHandler") as storage,
            patch.object(handler, "check_es_storage_capacity"),
            patch.object(transfer.EtlStorage, "get_instance") as etl_storage,
            patch.object(transfer, "CollectorConfig"),
            patch.object(transfer, "CollectorHandler"),
            patch.object(transfer.user_operation_record, "delay"),
            patch.object(etl.IndexSetHandler, "update", return_value=index_set) as update_index,
        ):
            storage.return_value.get_cluster_info_by_id.return_value = {"cluster_config": {"version": "7.x"}}
            etl_storage.return_value.update_or_create_result_table.side_effect = update_metadata
            handler.update_or_create(
                etl_config="bk_log_json",
                table_id="sample",
                storage_cluster_id=2,
                retention=10,
                allocation_min_days=0,
                storage_replies=0,
                sort_fields=[],
                username="tester",
            )
        self.assertEqual(update_index.call_args.kwargs["target_fields"], ["new"])
        self.assertEqual(update_index.call_args.kwargs["sort_fields"], [])

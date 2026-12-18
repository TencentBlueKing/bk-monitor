"""清洗配置 MCP 下游权限与复用边界测试。"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from apps.api.modules.transfer import modify_result_table_before
from apps.iam import ActionEnum
from apps.iam.handlers.drf import InstanceActionPermission
from apps.log_databus.handlers.collector.base import CollectorHandler
from apps.log_databus.handlers.etl import transfer
from apps.log_databus.handlers.etl_storage import base
from apps.log_databus.handlers.etl_storage.bk_log_text import BkLogTextEtlStorage
from apps.log_databus.handlers.itsm import ItsmHandler
from apps.log_databus.models import CollectorConfig
from apps.log_databus.serializers import CollectorEtlStorageSerializer
from apps.log_databus.tasks.collector import reconcile_collector_etl_local_state
from apps.log_databus.views.collector_views import CollectorViewSet
from apps.log_search.handlers.index_set import IndexSetHandler


class CleanConfigMcpPermissionTests(SimpleTestCase):
    @patch(
        "apps.log_databus.views.collector_views.Permission.get_auth_info",
        return_value={"bk_app_code": "__trusted_app__"},
    )
    @patch("apps.log_databus.views.collector_views.settings.ESQUERY_WHITE_LIST", ["__trusted_app__"])
    def test_clean_config_can_force_manage_permission_for_whitelisted_app(self, _mock_get_auth_info):
        view = CollectorViewSet()
        view.action = "update_or_create_clean_config"
        view.request = SimpleNamespace(query_params={}, data={"enforce_permission": True})

        permissions = view.get_permissions()

        self.assertEqual(len(permissions), 1)
        self.assertIsInstance(permissions[0], InstanceActionPermission)
        self.assertEqual(permissions[0].actions, [ActionEnum.MANAGE_COLLECTION])

    @patch(
        "apps.log_databus.views.collector_views.Permission.get_auth_info",
        return_value={"bk_app_code": "__trusted_app__"},
    )
    @patch("apps.log_databus.views.collector_views.settings.ESQUERY_WHITE_LIST", ["__trusted_app__"])
    def test_clean_config_requires_manage_permission_even_without_force_flag(self, _mock_get_auth_info):
        view = CollectorViewSet()
        view.action = "update_or_create_clean_config"
        view.request = SimpleNamespace(query_params={}, data={})

        permissions = view.get_permissions()

        self.assertEqual(len(permissions), 1)
        self.assertIsInstance(permissions[0], InstanceActionPermission)
        self.assertEqual(permissions[0].actions, [ActionEnum.MANAGE_COLLECTION])

    @patch("apps.log_databus.views.collector_views.CollectorHandler.sync_scene_tags_to_index_set")
    @patch("apps.log_databus.views.collector_views.CollectorHandler.get_instance")
    @patch("apps.log_databus.views.collector_views.EtlHandler.get_instance")
    def test_clean_config_forwards_and_syncs_scene_labels(
        self, mock_get_instance, mock_collector_handler, mock_sync_scene_tags
    ):
        request_data = {
            "table_id": "app_log",
            "etl_config": "bk_log_text",
            "etl_params": {"retain_original_text": False},
            "fields": [],
            "storage_cluster_id": 501,
            "retention": 7,
            "allocation_min_days": 0,
            "storage_replies": 0,
            "es_shards": 1,
            "need_assessment": False,
        }
        handler = MagicMock()
        handler.itsm_pre_hook.side_effect = lambda data, _: (data, True)
        handler.update_or_create.return_value = {"collector_config_id": 101, "index_set_id": 202}
        mock_get_instance.return_value = handler
        collector_handler = MagicMock()
        collector_handler.build_scene_labels.return_value = {"scene": "host"}
        mock_collector_handler.return_value = collector_handler
        view = CollectorViewSet()
        view.params_valid = MagicMock(return_value=request_data.copy())

        response = view.update_or_create_clean_config(SimpleNamespace(), collector_config_id=101)

        handler.update_or_create.assert_called_once_with(
            table_id="app_log",
            etl_config="bk_log_text",
            etl_params={"retain_original_text": False},
            fields=[],
            storage_cluster_id=501,
            retention=7,
            allocation_min_days=0,
            storage_replies=0,
            es_shards=1,
            labels={"scene": "host"},
        )
        mock_sync_scene_tags.assert_called_once_with(202, {"scene": "host"})
        self.assertEqual(response.data, {"collector_config_id": 101, "index_set_id": 202})

    @patch("apps.log_databus.handlers.collector.base.CollectorHandler.sync_scene_tags_to_index_set")
    @patch("apps.log_databus.handlers.collector.base.CollectorHandler.get_instance")
    @patch("apps.log_databus.handlers.etl.EtlHandler.get_instance")
    @patch("apps.log_databus.handlers.itsm.ItsmEtlConfig.objects.filter")
    def test_approved_itsm_task_syncs_current_scene_labels(
        self,
        mock_filter,
        mock_get_etl_handler,
        mock_get_collector_handler,
        mock_sync_scene_tags,
    ):
        itsm_config = MagicMock(
            request_param={
                "need_assessment": False,
                "assessment_config": {},
            }
        )
        mock_filter.return_value.first.return_value = itsm_config
        etl_handler = MagicMock()
        etl_handler.data.index_set_id = 101
        etl_handler.update_or_create.return_value = {"index_set_id": 202}
        mock_get_etl_handler.return_value = etl_handler
        collector_handler = MagicMock()
        collector_handler.build_scene_labels.return_value = {"scene": "k8s", "stream": "stdout"}
        mock_get_collector_handler.return_value = collector_handler

        ItsmHandler()._create_task(collect_id=1, sn="ticket-sn")

        etl_handler.update_or_create.assert_called_once_with(labels={"scene": "k8s", "stream": "stdout"})
        mock_sync_scene_tags.assert_called_once_with(202, {"scene": "k8s", "stream": "stdout"})


def clean_params():
    return {
        "table_id": "app_log",
        "etl_config": "bk_log_text",
        "storage_cluster_id": 501,
        "retention": 7,
        "allocation_min_days": 0,
        "storage_replies": 0,
        "es_shards": 1,
        "fields": [],
        "etl_params": {},
    }


class CleanConfigSyncResultTableTests(SimpleTestCase):
    def test_optional_sync_flag(self):
        for options in ({}, {"sync_result_table": True}, {"sync_result_table": False}):
            with self.subTest(options=options):
                serializer = CollectorEtlStorageSerializer(data={**clean_params(), **options})
                self.assertTrue(serializer.is_valid(), serializer.errors)
                actual = {k: v for k, v in serializer.validated_data.items() if k == "sync_result_table"}
                self.assertEqual(actual, options)

    def test_disabling_tiering_clears_both_fields_in_metadata_storage(self):
        params = {
            "default_storage": "elasticsearch",
            "default_storage_config": {
                "index_settings": {},
                "warm_phase_days": 4,
                "warm_phase_settings": {"old": True},
            },
        }
        BkLogTextEtlStorage._deal_hot_warm_config(0, None, params)
        with patch("apps.api.modules.transfer.add_esb_info_before_request", side_effect=lambda data: data):
            storage = modify_result_table_before(params)["external_storage"]["elasticsearch"]
        self.assertEqual(storage["warm_phase_days"], 0)
        self.assertEqual(storage["warm_phase_settings"], {})

    def test_unspecified_tiering_does_not_clear_es_settings(self):
        params = {"default_storage": "elasticsearch", "default_storage_config": {}}
        BkLogTextEtlStorage._deal_hot_warm_config(None, None, params)
        self.assertEqual(params["default_storage_config"], {})

    def test_doris_does_not_receive_es_tiering_parameters(self):
        params = {"default_storage": "doris", "default_storage_config": {"expire_days": 10}}
        BkLogTextEtlStorage._deal_hot_warm_config(0, None, params)
        self.assertEqual(params["default_storage_config"], {"expire_days": 10})

    def test_result_table_dispatch_without_resave(self):
        for sync in (False, True):
            with self.subTest(sync=sync):
                storage = BkLogTextEtlStorage()
                instance = SimpleNamespace(
                    bk_data_id=101,
                    storage_shards_size=1,
                    category_id="",
                    collector_scenario_id="row",
                    table_id="app_log",
                    get_bk_biz_id=lambda: 7,
                    get_name=lambda: "app_log",
                )
                with (
                    patch.object(
                        base,
                        "get_es_config",
                        return_value={"ES_DATE_FORMAT": "%Y%m%d", "ES_SLICE_GAP": 1},
                    ),
                    patch.object(base.TransferApi, "get_result_table", return_value={"table_id": "app_log"}),
                    patch.object(base.CollectorScenario, "get_instance"),
                    patch.object(storage, "_build_save_config", return_value={"field_list": [], "option": {}}),
                    patch("apps.log_databus.tasks.collector.modify_result_table.delay") as enqueue,
                    patch("apps.log_databus.tasks.collector.modify_result_table_sync") as modify,
                ):
                    options = clean_params()
                    options.pop("etl_config")
                    params = storage.update_or_create_result_table(instance, sync_result_table=sync, **options)[
                        "params"
                    ]
                    (modify if sync else enqueue).assert_called_once_with(params)
                    (enqueue if sync else modify).assert_not_called()
                    self.assertNotIn("clustering_source", params)

    def test_transfer_result_table_precedes_local_updates(self):
        cases = (
            (-1, {}, True, True),
            (501, {"sync_result_table": True}, True, True),
            (501, {}, False, True),
            (501, {"sync_result_table": True}, True, False),
        )
        for old_cluster, options, expected_sync, fail in cases:
            with self.subTest(old_cluster=old_cluster, options=options, expected_sync=expected_sync, fail=fail):
                handler = transfer.TransferEtlHandler()
                handler.collector_config_id = 101
                handler.data = SimpleNamespace(
                    bk_biz_id=7,
                    collector_config_id=101,
                    collector_config_name="app_log",
                    index_set_id=101,
                    table_id="app_log",
                    is_clustering=True,
                    clean_template_id=None,
                    collector_scenario_id="row",
                )
                with (
                    patch.object(transfer.ClusteringConfig.objects, "get") as mock_clustering_get,
                    patch.object(transfer.update_clustering_clean, "delay") as cluster_task,
                    patch.object(transfer.LogIndexSet.objects, "filter") as index_filter,
                    patch.object(transfer, "StorageHandler") as storage_handler_cls,
                    patch.object(handler, "check_es_storage_capacity"),
                    patch.object(transfer.EtlStorage, "get_instance") as etl_storage_get,
                    patch.object(handler, "_update_or_create_index_set") as update_index,
                    patch.object(transfer.CollectorConfig.objects, "filter") as collectors,
                    patch.object(transfer, "CollectorHandler") as stash,
                    patch.object(transfer.transaction, "on_commit") as on_commit,
                    patch.object(transfer.user_operation_record, "delay"),
                ):
                    mock_clustering_get.return_value.bkdata_data_id = None
                    index_filter.return_value.first.return_value = SimpleNamespace(
                        storage_cluster_id=old_cluster,
                        sort_fields=[],
                        target_fields=[],
                    )
                    storage_handler_cls.return_value.get_cluster_info_by_id.return_value = {
                        "cluster_config": {"version": "7.x"},
                    }
                    result_table = etl_storage_get.return_value.update_or_create_result_table
                    if fail:
                        result_table.side_effect = RuntimeError("metadata unavailable")
                        with self.assertRaisesRegex(RuntimeError, "metadata unavailable"):
                            handler.update_or_create(**clean_params(), **options)
                        self.assertEqual(cluster_task.call_count, 0 if expected_sync else 1)
                        update_index.assert_not_called()
                        collectors.assert_not_called()
                        stash.assert_not_called()
                    else:
                        # RT 组装会补充内部参数；后续聚类任务仍须使用用户的原始清洗参数。
                        result_table.side_effect = lambda *a, **kw: kw["etl_params"].update(bk_biz_id=7)
                        update_index.return_value = {"index_set_id": 101, "scenario_id": "log"}
                        handler.update_or_create(username="tester", **clean_params(), **options)
                        stash.return_value.create_clean_stash.assert_called_once()
                        cluster_task.assert_not_called()
                        on_commit.assert_called_once()
                        on_commit.call_args.args[0]()
                        cluster_task.assert_called_once_with(
                            collector_config_id=101,
                            etl_config="bk_log_text",
                            fields=[],
                            etl_params={},
                        )
                    self.assertIs(result_table.call_args.kwargs["sync_result_table"], expected_sync)

    def test_storage_patch_forwards_sync_only_if_requested(self):
        for options in ({}, {"sync_result_table": True}):
            with self.subTest(options=options):
                handler = transfer.TransferEtlHandler()
                handler.data = SimpleNamespace(collector_config_name_en="app_log")
                with (
                    patch("apps.log_databus.handlers.collector.CollectorHandler") as collector_cls,
                    patch.object(transfer, "StorageHandler") as storage_handler_cls,
                    patch.object(handler, "update_or_create") as update,
                ):
                    collector = collector_cls.return_value
                    collector.retrieve.return_value = {**clean_params(), "storage_shards_nums": 1}
                    collector.get_clean_stash.return_value = None
                    storage_handler_cls.return_value.get_cluster_info_by_id.return_value = {
                        "cluster_config": {},
                    }
                    handler.patch_update(**options)
                    update.assert_called_once_with(**clean_params(), **options)

    def test_local_persistence_failure_after_metadata_commit_enqueues_reconciliation(self):
        handler = transfer.TransferEtlHandler()
        handler.collector_config_id = 101
        handler.data = SimpleNamespace(
            bk_biz_id=7,
            collector_config_id=101,
            collector_config_name="app_log",
            index_set_id=101,
            table_id="7_bklog.app_log",
            is_clustering=False,
            clean_template_id=None,
            collector_scenario_id="row",
            storage_cluster_type="doris",
        )
        with (
            patch.object(transfer.LogIndexSet.objects, "filter") as index_filter,
            patch.object(transfer, "StorageHandler") as storage_handler_cls,
            patch.object(handler, "check_es_storage_capacity"),
            patch.object(transfer.EtlStorage, "get_instance") as etl_storage_get,
            patch.object(handler, "_update_or_create_index_set", side_effect=RuntimeError("db tx failed")),
            patch.object(transfer, "get_local_param", return_value="system"),
            patch("apps.log_databus.tasks.collector.reconcile_collector_etl_local_state.delay") as enqueue_reconcile,
        ):
            index_filter.return_value.first.return_value = SimpleNamespace(
                index_set_id=101,
                storage_cluster_id=401,
                sort_fields=[],
                target_fields=[],
            )
            storage_handler_cls.return_value.get_cluster_info_by_id.return_value = {
                "cluster_type": "elasticsearch",
                "cluster_config": {"version": "7.x"},
            }
            with self.assertRaisesRegex(RuntimeError, "db tx failed"):
                handler.update_or_create(username="tester", **clean_params(), sync_result_table=True)

            etl_storage_get.return_value.update_or_create_result_table.assert_called_once()
            enqueue_reconcile.assert_called_once()
            reconcile_kwargs = enqueue_reconcile.call_args.kwargs
            self.assertEqual(reconcile_kwargs["collector_config_id"], 101)
            self.assertEqual(reconcile_kwargs["bk_tenant_id"], "system")
            self.assertEqual(reconcile_kwargs["local_state"]["storage_cluster_id"], 501)
            self.assertEqual(reconcile_kwargs["local_state"]["storage_cluster_type"], "elasticsearch")
            self.assertNotIn("storage_switched", reconcile_kwargs["local_state"])

    def test_reconcile_local_state_recovers_and_skips_stale_metadata(self):
        handler = transfer.TransferEtlHandler()
        handler.collector_config_id = 101
        handler.data = SimpleNamespace(
            bk_biz_id=7,
            collector_config_id=101,
            collector_config_name="app_log",
            index_set_id=101,
            table_id="7_bklog.app_log",
            is_clustering=False,
            clean_template_id=None,
            collector_scenario_id="row",
            storage_cluster_type="doris",
        )
        local_state = {
            "etl_config": "bk_log_text",
            "storage_cluster_id": 501,
            "storage_cluster_type": "elasticsearch",
            "view_roles": [],
            "username": "tester",
            "sort_fields": [],
            "target_fields": [],
            "is_platform_index": None,
            "platform_index_visibility": None,
            "platform_index_filter": None,
            "etl_params": {},
            "user_fields": [],
            "clean_template_id": None,
            "clean_template_id_provided": False,
            "storage_switched": True,
        }

        # 1. metadata 与待恢复状态一致时，幂等补写索引集、存储类型与清洗缓存
        with (
            patch.object(
                transfer.TransferApi, "get_result_table_uncached", return_value={"default_storage": "elasticsearch"}
            ),
            patch.object(
                transfer.TransferApi,
                "get_result_table_storage",
                return_value={"7_bklog.app_log": {"cluster_config": {"cluster_id": 501}}},
            ),
            patch.object(handler, "_update_or_create_index_set", return_value={"index_set_id": 101}) as update_index,
            patch.object(transfer.LogIndexSet.objects, "filter") as index_filter,
            patch.object(transfer.CollectorConfig.objects, "filter") as collector_filter,
            patch.object(transfer, "CollectorHandler") as collector_handler_cls,
            patch.object(transfer.transaction, "on_commit"),
        ):
            collector_filter.return_value.values_list.return_value.first.return_value = None
            res = handler.reconcile_local_state(**local_state)
            self.assertEqual(res, {"index_set_id": 101})
            update_index.assert_called_once()
            index_filter.return_value.update.assert_called_once_with(fields_snapshot={})
            collector_filter.return_value.update.assert_called_once_with(storage_cluster_type="elasticsearch")
            collector_handler_cls.return_value.create_clean_stash.assert_called_once()

        # 2. metadata 已切到新集群时，跳过陈旧对账避免覆盖新状态
        with (
            patch.object(transfer.TransferApi, "get_result_table_uncached", return_value={"default_storage": "doris"}),
            patch.object(handler, "_persist_local_state") as persist_local,
        ):
            res = handler.reconcile_local_state(**local_state)
            self.assertIsNone(res)
            persist_local.assert_not_called()

    def test_reconcile_task_retries_on_transient_failure(self):
        with (
            patch("apps.log_databus.tasks.collector.set_local_param") as set_param,
            patch("apps.log_databus.tasks.collector.del_local_param") as del_param,
            patch("apps.log_databus.tasks.collector.EtlHandler.get_instance") as get_etl,
            patch.object(
                reconcile_collector_etl_local_state,
                "retry",
                side_effect=RuntimeError("scheduled-retry"),
            ) as mock_retry,
        ):
            get_etl.return_value.reconcile_local_state.side_effect = RuntimeError("db busy")
            with self.assertRaisesRegex(RuntimeError, "scheduled-retry"):
                reconcile_collector_etl_local_state.run(
                    collector_config_id=101,
                    local_state={"storage_cluster_id": 501},
                    bk_tenant_id="system",
                )
            set_param.assert_called_once_with("bk_tenant_id", "system")
            del_param.assert_called_once_with("bk_tenant_id")
            mock_retry.assert_called_once()

    def test_index_set_update_does_not_fail_when_audit_enqueue_raises(self):
        handler = IndexSetHandler()
        index_set_data = SimpleNamespace(space_uid="bkcc__7", scenario_id="log", index_set_id=202)
        updated_index_set = SimpleNamespace(index_set_id=202)
        scenario_cls = MagicMock()
        scenario_cls.return_value.update_index_set.return_value = updated_index_set
        with (
            patch.object(IndexSetHandler, "data", index_set_data),
            patch.object(handler, "get_index_set_handler", return_value=scenario_cls),
            patch("apps.log_search.handlers.index_set.get_request_username", return_value="tester"),
            patch(
                "apps.log_search.handlers.index_set.user_operation_record.delay",
                side_effect=RuntimeError("broker down"),
            ),
        ):
            # 绕过 @transaction.atomic 装饰器验证纯逻辑路径
            res = IndexSetHandler.update.__wrapped__(
                handler,
                index_set_name="test",
                view_roles=[],
                indexes=[],
                storage_cluster_id=501,
            )
            self.assertIs(res, updated_index_set)

    def test_collector_retrieve_falls_back_to_metadata_default_storage_type(self):
        handler = CollectorHandler()
        handler.collector_config_id = 101
        handler.storage_cluster_type = "doris"
        handler.data = SimpleNamespace(
            collector_config_id=101,
            bk_biz_id=7,
            table_id="7_bklog.app_log",
            etl_config="bk_log_text",
        )
        context = {
            "result_table_config": {"default_storage": "elasticsearch"},
            "result_table_storage": {},
        }
        fallback_storage = {"7_bklog.app_log": {"cluster_config": {"cluster_id": 501}}}
        mock_etl_storage = MagicMock()
        mock_etl_storage.parse_result_table_config.return_value = {"storage_cluster_id": 501, "retention": 7}
        with (
            patch(
                "apps.log_databus.handlers.collector.base.TransferApi.get_result_table_storage",
                return_value=fallback_storage,
            ) as mock_get_storage,
            patch("apps.log_databus.handlers.collector.base.EtlStorage.get_etl_config", return_value="bk_log_text"),
            patch("apps.log_databus.handlers.collector.base.EtlStorage.get_instance", return_value=mock_etl_storage),
            patch.object(handler, "get_fields_dict", return_value={}),
            patch("apps.log_databus.handlers.collector.base.IndexSetHandler.get_cluster_map", return_value={}),
        ):
            cfg = handler.complement_metadata_info({"storage_cluster_type": "doris"}, context)
            mock_get_storage.assert_called_once_with(
                params={"result_table_list": "7_bklog.app_log", "storage_type": "elasticsearch"}
            )
            self.assertEqual(cfg["storage_cluster_id"], 501)
            self.assertEqual(cfg["storage_cluster_type"], "elasticsearch")

    def test_itsm_callback_marks_success_only_after_apply_and_allows_replay(self):
        itsm_handler = ItsmHandler()
        status_box = {"status": "applying"}

        collector_process = MagicMock()
        collector_process.collector_config_id = 101
        collector_process.itsm_has_success.side_effect = lambda: status_box["status"] == "success_apply"
        collector_process.set_itsm_success.side_effect = lambda: status_box.update(status="success_apply")

        ticket_info = {"sn": "SN001", "current_status": "FINISHED"}
        ticket_detail = {"fields": [{"key": "approval_result", "value": "true"}]}

        with (
            patch("apps.log_databus.handlers.itsm.CollectorConfig.objects.get", return_value=collector_process),
            patch.object(itsm_handler, "ticket_info", return_value=ticket_detail),
            patch.object(
                itsm_handler, "_create_task", side_effect=[RuntimeError("metadata error"), None]
            ) as create_task,
        ):
            # 第一次回调应用配置失败：不得提前标记 SUCCESS_APPLY
            with self.assertRaisesRegex(RuntimeError, "metadata error"):
                itsm_handler.update_collect_itsm_status(ticket_info)
            collector_process.set_itsm_success.assert_not_called()
            self.assertEqual(status_box["status"], "applying")

            # 第二次重放回调：状态仍为 applying，能够重新执行 _create_task 并在成功后标 SUCCESS_APPLY
            itsm_handler.update_collect_itsm_status(ticket_info)
            self.assertEqual(create_task.call_count, 2)
            collector_process.set_itsm_success.assert_called_once()
            self.assertEqual(status_box["status"], "success_apply")

            # 第三次回调：已成功，直接幂等跳过
            itsm_handler.update_collect_itsm_status(ticket_info)
            self.assertEqual(create_task.call_count, 2)

    def test_itsm_status_setters_save_only_itsm_fields(self):
        collector = CollectorConfig()
        with patch.object(CollectorConfig, "save") as mock_save:
            collector.set_itsm_success()
            mock_save.assert_called_once_with(update_fields=["itsm_ticket_status", "updated_at", "updated_by"])

    def test_storage_only_serializer_and_view_dispatch_to_patch_update(self):
        # storage_only=True 仅需存储字段，无需传清洗规则
        storage_only_serializer = CollectorEtlStorageSerializer(
            data={
                "storage_only": True,
                "sync_result_table": True,
                "storage_cluster_id": 501,
                "retention": 14,
                "allocation_min_days": 0,
                "storage_replies": 1,
                "es_shards": 2,
            }
        )
        self.assertTrue(storage_only_serializer.is_valid(), storage_only_serializer.errors)

        # storage_only=False 仍强制要求 table_id 与 etl_config
        full_missing_serializer = CollectorEtlStorageSerializer(
            data={
                "storage_cluster_id": 501,
                "retention": 14,
                "allocation_min_days": 0,
            }
        )
        self.assertFalse(full_missing_serializer.is_valid())
        self.assertIn("table_id", full_missing_serializer.errors)
        self.assertIn("etl_config", full_missing_serializer.errors)

        # ViewSet 收到 storage_only=True 时走 patch_update，不走全量 update_or_create
        with (
            patch("apps.log_databus.views.collector_views.CollectorHandler.sync_scene_tags_to_index_set") as sync_tags,
            patch("apps.log_databus.views.collector_views.CollectorHandler.get_instance") as get_collector_handler,
            patch("apps.log_databus.views.collector_views.EtlHandler.get_instance") as get_etl_handler,
        ):
            etl_handler = MagicMock()
            etl_handler.itsm_pre_hook.side_effect = lambda data, _: (data, True)
            etl_handler.patch_update.return_value = {"collector_config_id": 101, "index_set_id": 202}
            get_etl_handler.return_value = etl_handler
            collector_handler = MagicMock()
            collector_handler.build_scene_labels.return_value = {"scene": "host"}
            get_collector_handler.return_value = collector_handler

            view = CollectorViewSet()
            view.params_valid = MagicMock(
                return_value={
                    "storage_only": True,
                    "sync_result_table": True,
                    "storage_cluster_id": 501,
                    "retention": 14,
                    "allocation_min_days": 0,
                    "storage_replies": 1,
                    "es_shards": 2,
                }
            )
            response = view.update_or_create_clean_config(SimpleNamespace(), collector_config_id=101)
            etl_handler.patch_update.assert_called_once_with(
                storage_cluster_id=501,
                retention=14,
                allocation_min_days=0,
                storage_replies=1,
                es_shards=2,
                sync_result_table=True,
                labels={"scene": "host"},
            )
            etl_handler.update_or_create.assert_not_called()
            sync_tags.assert_called_once_with(202, {"scene": "host"})
            self.assertEqual(response.data, {"collector_config_id": 101, "index_set_id": 202})

    def test_storage_patch_preserves_latest_clean_rules_and_ignores_mismatched_draft(self):
        handler = transfer.TransferEtlHandler()
        handler.collector_config_id = 101
        handler.data = SimpleNamespace(collector_config_name_en="app_log")

        # 1. 页面并发保存了新的 JSON 清洗规则，只改存储时自动合入最新规则
        with (
            patch("apps.log_databus.handlers.collector.CollectorHandler") as collector_cls,
            patch.object(transfer, "StorageHandler") as storage_handler_cls,
            patch.object(handler, "update_or_create") as update,
        ):
            collector = collector_cls.return_value
            collector.retrieve.return_value = {
                "table_id": "app_log",
                "etl_config": "bk_log_json",
                "etl_params": {"retain_original_text": True},
                "fields": [{"field_name": "trace_id", "field_type": "string", "is_built_in": False}],
                "storage_cluster_id": 501,
                "retention": 7,
                "allocation_min_days": 0,
                "storage_replies": 0,
                "storage_shards_nums": 1,
            }
            collector.get_clean_stash.return_value = {
                "clean_type": "bk_log_json",
                "etl_params": {"retain_original_text": True, "retain_extra_json": True},
                "etl_fields": [
                    {"field_name": "trace_id", "field_type": "string", "is_delete": False, "is_built_in": False},
                    {"field_name": "path", "field_type": "string", "is_delete": False, "is_built_in": True},
                ],
            }
            storage_handler_cls.return_value.get_cluster_info_by_id.return_value = {"cluster_config": {}}

            handler.patch_update(retention=14, sync_result_table=True, labels={"scene": "host"})
            update.assert_called_once_with(
                table_id="app_log",
                storage_cluster_id=501,
                retention=14,
                allocation_min_days=0,
                storage_replies=0,
                es_shards=1,
                etl_params={"retain_original_text": True, "retain_extra_json": True},
                etl_config="bk_log_json",
                fields=[{"field_name": "trace_id", "field_type": "string", "is_delete": False, "is_built_in": False}],
                labels={"scene": "host"},
                sync_result_table=True,
            )

        # 2. 若 CleanStash 是未提交的不同清洗模式草稿，不误用草稿覆盖当前生效的清洗配置
        with (
            patch("apps.log_databus.handlers.collector.CollectorHandler") as collector_cls,
            patch.object(transfer, "StorageHandler") as storage_handler_cls,
            patch.object(handler, "update_or_create") as update,
        ):
            collector = collector_cls.return_value
            collector.retrieve.return_value = {
                **clean_params(),
                "etl_config": "bk_log_text",
                "etl_params": {"retain_original_text": True},
                "storage_shards_nums": 1,
            }
            collector.get_clean_stash.return_value = {
                "clean_type": "bk_log_json",
                "etl_params": {"retain_extra_json": True},
                "etl_fields": [{"field_name": "draft_field", "is_delete": False}],
            }
            storage_handler_cls.return_value.get_cluster_info_by_id.return_value = {"cluster_config": {}}

            handler.patch_update(retention=14, sync_result_table=True)
            update.assert_called_once_with(
                table_id="app_log",
                storage_cluster_id=501,
                retention=14,
                allocation_min_days=0,
                storage_replies=0,
                es_shards=1,
                etl_params={"retain_original_text": True},
                etl_config="bk_log_text",
                fields=[],
                sync_result_table=True,
            )

"""清洗配置 MCP 下游权限与复用边界测试。"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from apps.iam import ActionEnum
from apps.iam.handlers.drf import InstanceActionPermission
from apps.log_databus.handlers.etl import transfer
from apps.log_databus.handlers.etl_storage import base
from apps.log_databus.handlers.etl_storage.bk_log_text import BkLogTextEtlStorage
from apps.log_databus.handlers.itsm import ItsmHandler
from apps.log_databus.serializers import CollectorEtlStorageSerializer
from apps.log_databus.views.collector_views import CollectorViewSet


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

"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company. All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
"""

from unittest.mock import patch

from django.test import TestCase

from apps.api import BkDataAccessApi, TransferApi
from apps.exceptions import ApiResultError
from apps.feature_toggle.handlers.toggle import FeatureToggleObject, Toggle
from apps.log_databus.constants import ETLProcessorChoices
from apps.log_databus.exceptions import CollectorBkDataNameDuplicateException
from apps.log_databus.handlers.collector.host import HostCollectorHandler
from apps.log_databus.handlers.collector_plugin.bkbase import BKBaseCollectorPluginHandler
from apps.log_databus.models import CollectorConfig, CollectorPlugin


class TestCollectorPluginDataId(TestCase):
    def setUp(self):
        self.get_data_id = self.enterContext(patch.object(TransferApi, "get_data_id", side_effect=ApiResultError))
        self.create_data_id = self.enterContext(
            patch.object(TransferApi, "create_data_id", return_value={"bk_data_id": 1001})
        )
        self.modify_data_id = self.enterContext(patch.object(TransferApi, "modify_data_id"))
        self.deploy_post = self.enterContext(
            patch.object(BkDataAccessApi, "deploy_plan_post", return_value={"raw_data_id": 1001})
        )
        self.deploy_put = self.enterContext(patch.object(BkDataAccessApi, "deploy_plan_put"))
        self.enterContext(patch("apps.models.get_request_username", return_value="test_operator"))
        self.get_toggle = self.enterContext(
            patch.object(
                FeatureToggleObject,
                "toggle",
                return_value=Toggle(name="log_v4_data_link", status="debug", biz_id_white_list=[1, -1]),
            )
        )
        self.params = {
            "bk_biz_id": 1,
            "collector_plugin_name": "审计日志",
            "collector_plugin_name_en": "audit_log",
            "description": "审计日志",
            "collector_scenario_id": "row",
            "category_id": "application",
            "etl_processor": ETLProcessorChoices.BKBASE.value,
            "is_display_collector": False,
            "is_allow_alone_data_id": True,
            "is_allow_alone_etl_config": True,
            "is_allow_alone_storage": True,
            "is_create_storage": False,
            "is_create_public_data_id": True,
        }

    def create_plugin(self, **params):
        handler = BKBaseCollectorPluginHandler()
        self.assertTrue(handler._update_or_create(dict(self.params, **params)))
        plugin = CollectorPlugin.objects.get(pk=handler.collector_plugin.pk)
        self.assertEqual(plugin.bk_data_id, 1001)
        return plugin

    def test_create_v4_public_data_id_uses_metadata_only(self):
        self.create_plugin()

        self.assertEqual(self.create_data_id.call_args.args[0]["created_from"], "bkdata")
        self.deploy_post.assert_not_called()
        self.deploy_put.assert_not_called()

    def test_create_non_v4_public_data_id_registers_v3_with_metadata_id(self):
        self.create_plugin(bk_biz_id=2)

        self.assertNotIn("created_from", self.create_data_id.call_args.args[0])
        self.assertEqual(self.deploy_post.call_args.args[0]["access_raw_data"]["preassigned_data_id"], 1001)
        self.deploy_put.assert_not_called()

    def test_create_and_update_use_data_business_for_v4_rollout(self):
        for index, (bk_biz_id, bkdata_biz_id, use_v4) in enumerate(
            [(2, 1, True), (1, 2, False), (0, 1, True), (-1, None, True)]
        ):
            with self.subTest(bk_biz_id=bk_biz_id, bkdata_biz_id=bkdata_biz_id):
                self.create_data_id.reset_mock()
                self.deploy_post.reset_mock()
                plugin = self.create_plugin(
                    bk_biz_id=bk_biz_id,
                    bkdata_biz_id=bkdata_biz_id,
                    collector_plugin_name_en=f"audit_log_{index}",
                )
                self.assertEqual("created_from" in self.create_data_id.call_args.args[0], use_v4)
                self.assertEqual(self.deploy_post.called, not use_v4)
                self.modify_data_id.reset_mock()
                self.deploy_put.reset_mock()

                self.assertFalse(BKBaseCollectorPluginHandler(plugin.pk)._update_or_create(self.params))

                self.assertEqual(self.modify_data_id.called, use_v4)
                self.assertEqual(self.deploy_put.called, not use_v4)

    def test_update_v4_public_data_id_updates_metadata(self):
        plugin = self.create_plugin()
        self.get_data_id.side_effect = None
        self.get_data_id.return_value = {"bk_data_id": 1001}
        self.create_data_id.reset_mock()

        self.assertFalse(BKBaseCollectorPluginHandler(plugin.pk)._update_or_create(self.params))

        plugin.refresh_from_db()
        self.assertEqual(plugin.bk_data_id, 1001)
        self.assertEqual(self.modify_data_id.call_args.args[0]["data_id"], 1001)
        self.create_data_id.assert_not_called()
        self.deploy_post.assert_not_called()
        self.deploy_put.assert_not_called()

    def test_update_non_v4_public_data_id_keeps_v3_put(self):
        plugin = self.create_plugin(bk_biz_id=2)
        self.modify_data_id.reset_mock()

        self.assertFalse(BKBaseCollectorPluginHandler(plugin.pk)._update_or_create(self.params))

        self.assertEqual(self.deploy_put.call_args.args[0]["raw_data_id"], 1001)
        self.modify_data_id.assert_not_called()

    def test_retry_after_v3_failure_reuses_metadata_id_on_v4(self):
        self.get_toggle.return_value.status = "off"
        self.deploy_post.side_effect = ApiResultError
        with self.assertRaises(ApiResultError):
            self.create_plugin()
        self.assertFalse(CollectorPlugin.objects.exists())
        self.get_toggle.return_value.status = "debug"
        self.get_data_id.side_effect = None
        self.get_data_id.return_value = {"bk_data_id": 1001}
        self.create_data_id.reset_mock()
        self.deploy_post.reset_mock()

        self.create_plugin()

        self.assertEqual(self.get_data_id.call_args.args[0]["data_name"], "1_bklog_audit_log")
        self.assertEqual(self.modify_data_id.call_args.args[0]["data_id"], 1001)
        self.create_data_id.assert_not_called()
        self.deploy_post.assert_not_called()
        self.deploy_put.assert_not_called()

    def test_metadata_failure_does_not_save_plugin_or_register_v3(self):
        self.create_data_id.side_effect = ApiResultError

        with self.assertRaises(ApiResultError):
            self.create_plugin()

        self.assertFalse(CollectorPlugin.objects.exists())
        self.deploy_post.assert_not_called()
        self.deploy_put.assert_not_called()

    def test_independent_data_id_without_public_id_does_not_register(self):
        handler = BKBaseCollectorPluginHandler()
        self.assertTrue(handler._update_or_create(dict(self.params, is_create_public_data_id=False)))
        self.assertIsNone(handler.collector_plugin.bk_data_id)
        self.create_data_id.assert_not_called()
        self.deploy_post.assert_not_called()

    def test_update_or_create_returns_data_id_for_create_and_update(self):
        with patch("apps.log_databus.handlers.collector_plugin.base.user_operation_record") as record:
            handler = BKBaseCollectorPluginHandler()
            created = handler.update_or_create(self.params)
            expected = {
                "collector_plugin_id": handler.collector_plugin.pk,
                "collector_plugin_name": "审计日志",
                "bk_data_id": 1001,
            }
            self.assertEqual(created, expected)
            updated = BKBaseCollectorPluginHandler(handler.collector_plugin.pk).update_or_create(self.params)
            self.assertEqual(updated, expected)
        self.assertEqual(record.delay.call_count, 2)

    def test_update_or_create_returns_null_without_data_id(self):
        with patch("apps.log_databus.handlers.collector_plugin.base.user_operation_record"):
            handler = BKBaseCollectorPluginHandler()
            result = handler.update_or_create(dict(self.params, is_create_public_data_id=False))
        self.assertEqual(
            result,
            {
                "collector_plugin_id": handler.collector_plugin.pk,
                "collector_plugin_name": "审计日志",
                "bk_data_id": None,
            },
        )
        self.create_data_id.assert_not_called()


class TestHostCollectorPluginInstanceDataId(TestCase):
    def setUp(self):
        self.get_data_id = self.enterContext(patch.object(TransferApi, "get_data_id", side_effect=ApiResultError))
        self.enterContext(patch.object(TransferApi, "get_result_table", side_effect=ApiResultError))
        self.create_data_id = self.enterContext(
            patch.object(TransferApi, "create_data_id", return_value={"bk_data_id": 2001})
        )
        self.modify_data_id = self.enterContext(patch.object(TransferApi, "modify_data_id"))
        self.deploy_post = self.enterContext(
            patch.object(BkDataAccessApi, "deploy_plan_post", return_value={"raw_data_id": 2001})
        )
        self.deploy_put = self.enterContext(patch.object(BkDataAccessApi, "deploy_plan_put"))
        self.enterContext(patch("apps.models.get_request_username", return_value="test_operator"))
        self.enterContext(
            patch("apps.log_databus.handlers.collector.host.get_request_username", return_value="test_operator")
        )
        self.enterContext(patch("apps.log_databus.handlers.collector.host.user_operation_record.delay"))
        self.async_create = self.enterContext(
            patch("apps.log_databus.handlers.collector.host.async_create_bkdata_data_id.delay")
        )
        self.enterContext(patch.object(HostCollectorHandler, "_cat_illegal_ips"))
        self.enterContext(patch.object(HostCollectorHandler, "get_data_link_id", return_value=0))
        self.enterContext(patch.object(HostCollectorHandler, "_authorization_collector"))
        self.enterContext(patch.object(HostCollectorHandler, "_send_create_notify"))
        self.enterContext(patch.object(HostCollectorHandler, "_update_or_create_subscription"))
        self.enterContext(patch.object(HostCollectorHandler, "diff_target_nodes", return_value={}))
        self.enterContext(patch.object(CollectorConfig, "create_index_set"))
        v4_toggle = Toggle(name="log_v4_data_link", status="debug", biz_id_white_list=[1])
        self.enterContext(
            patch.object(
                FeatureToggleObject, "toggle", side_effect=lambda name: v4_toggle if name == v4_toggle.name else None
            )
        )
        self.instance_params = {
            "bk_biz_id": 2,
            "bkdata_biz_id": 1,
            "collector_config_name": "主机审计采集",
            "collector_config_name_en": "host_audit_log",
            "collector_scenario_id": "row",
            "category_id": "application",
            "target_object_type": "HOST",
            "target_node_type": "INSTANCE",
            "target_nodes": [{"ip": "127.0.0.1", "bk_cloud_id": 0}],
            "data_encoding": "UTF-8",
            "description": "主机审计日志",
            "environment": "linux",
            "etl_processor": ETLProcessorChoices.BKBASE.value,
            "is_allow_alone_data_id": True,
            "params": {"paths": ["/var/log/audit.log"], "conditions": {"type": "none"}},
        }

    def create_host_instance(self, **overrides):
        params = dict(self.instance_params, **overrides)
        result = HostCollectorHandler().update_or_create(params)
        config = CollectorConfig.objects.get(pk=result["collector_config_id"])
        self.assertEqual(config.bk_data_id, 2001)
        return config

    def test_create_v4_host_instance_skips_v3_deploy_plan(self):
        config = self.create_host_instance()

        self.assertEqual(config.bk_biz_id, 2)
        self.assertEqual(config.bkdata_biz_id, 1)
        self.assertEqual(self.create_data_id.call_args.args[0]["created_from"], "bkdata")
        self.deploy_post.assert_not_called()
        self.deploy_put.assert_not_called()

    def test_create_non_v4_host_instance_keeps_v3_deploy_plan(self):
        self.create_host_instance(bk_biz_id=1, bkdata_biz_id=2, platform_username="test_platform")

        self.assertNotIn("created_from", self.create_data_id.call_args.args[0])
        self.assertEqual(self.deploy_post.call_args.args[0]["operator"], "test_platform")
        self.assertEqual(self.deploy_post.call_args.args[0]["access_raw_data"]["preassigned_data_id"], 2001)
        self.deploy_put.assert_not_called()

    def test_update_v4_host_instance_skips_v3_deploy_plan_put(self):
        config = self.create_host_instance()
        self.get_data_id.side_effect = None
        self.get_data_id.return_value = {"bk_data_id": 2001}
        self.create_data_id.reset_mock()
        self.modify_data_id.reset_mock()

        params = dict(self.instance_params, description="更新描述")
        for key in ("bkdata_biz_id", "etl_processor", "is_allow_alone_data_id"):
            params.pop(key)
        HostCollectorHandler(config.pk).update_or_create(params)

        self.assertEqual(self.modify_data_id.call_args.args[0]["data_id"], 2001)
        self.create_data_id.assert_not_called()
        self.deploy_post.assert_not_called()
        self.deploy_put.assert_not_called()
        self.async_create.assert_not_called()

    def test_v4_rename_checks_stored_data_business_before_modifying_metadata(self):
        config = self.create_host_instance()
        params = dict(self.instance_params, collector_config_name_en="another_log")
        params.pop("bkdata_biz_id")
        occupied_name = HostCollectorHandler.build_bk_data_name(config.get_bk_biz_id(), "another_log")

        def lookup(query):
            if query["data_name"] == occupied_name:
                return {"bk_data_id": 2002}
            raise ApiResultError

        self.get_data_id.side_effect = lookup
        for method in ("update_or_create", "only_create_or_update_model"):
            with self.subTest(method=method):
                with self.assertRaises(CollectorBkDataNameDuplicateException):
                    getattr(HostCollectorHandler(config.pk), method)(params)
                self.modify_data_id.assert_not_called()
                config.refresh_from_db()
                self.assertEqual(config.bk_data_id, 2001)

    def test_update_non_v4_host_instance_keeps_v3_deploy_plan_put(self):
        config = self.create_host_instance(bk_biz_id=1, bkdata_biz_id=2)
        self.get_data_id.side_effect = None
        self.get_data_id.return_value = {"bk_data_id": 2001}
        self.deploy_post.reset_mock()

        HostCollectorHandler(config.pk).update_or_create(
            dict(self.instance_params, bk_biz_id=1, bkdata_biz_id=2, description="更新描述")
        )

        self.assertEqual(self.deploy_put.call_args.args[0]["raw_data_id"], 2001)
        self.deploy_post.assert_not_called()

    def test_only_create_or_update_model_and_fast_update_honor_v4_toggle(self):
        plugin = CollectorPlugin.objects.create(bk_biz_id=1, etl_processor="bkbase", is_allow_alone_data_id=True)
        only_params = dict(self.instance_params, bk_biz_id=1, bkdata_biz_id=None, collector_plugin_id=plugin.pk)
        result = HostCollectorHandler().only_create_or_update_model(only_params)
        config = CollectorConfig.objects.get(pk=result["collector_config_id"])
        self.assertEqual(config.bk_data_id, 2001)
        self.assertEqual(self.create_data_id.call_args.args[0]["created_from"], "bkdata")
        self.deploy_post.assert_not_called()
        self.deploy_put.assert_not_called()

        self.get_data_id.side_effect = None
        self.get_data_id.return_value = {"bk_data_id": 2001}
        self.modify_data_id.reset_mock()
        HostCollectorHandler(config.pk).fast_update({"description": "更新描述", "update_clean_config": False})
        self.assertEqual(self.modify_data_id.call_args.args[0]["data_id"], 2001)
        self.deploy_post.assert_not_called()
        self.deploy_put.assert_not_called()
        self.async_create.assert_not_called()

    def test_fast_update_keeps_existing_path_for_shared_plugin_data_id(self):
        plugin = CollectorPlugin.objects.create(
            bk_biz_id=1, etl_processor="bkbase", is_allow_alone_data_id=False, bk_data_id=2001
        )
        config = self.create_host_instance(
            bk_biz_id=1,
            bkdata_biz_id=None,
            collector_plugin_id=plugin.pk,
            is_allow_alone_data_id=False,
            bk_data_id=2001,
        )
        self.create_data_id.assert_not_called()
        self.deploy_put.assert_not_called()
        self.async_create.assert_not_called()

        HostCollectorHandler(config.pk).fast_update({"description": "更新描述", "update_clean_config": False})

        self.deploy_put.assert_called_once()
        self.assertEqual(self.deploy_put.call_args.args[0]["raw_data_id"], plugin.bk_data_id)
        self.async_create.assert_called_once_with(config.pk)

    def test_transfer_keeps_async_registration(self):
        config = self.create_host_instance(etl_processor=ETLProcessorChoices.TRANSFER.value)

        self.deploy_post.assert_not_called()
        self.deploy_put.assert_not_called()
        self.async_create.assert_called_once_with(config.pk)

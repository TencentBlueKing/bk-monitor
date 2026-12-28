"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company. All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
"""

import json
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import resolve
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.api import BkDataAccessApi
from apps.exceptions import ApiResultError
from apps.iam import ActionEnum
from apps.iam.exceptions import PermissionDeniedError
from apps.log_databus.exceptions import CollectorPluginDataIdNotExistException, CollectorPluginNotExistException
from apps.log_databus.handlers.collector_plugin import base
from apps.log_databus.handlers.collector_plugin.base import CollectorPluginHandler
from apps.log_databus.models import CollectorPlugin
from apps.log_databus.permission import SuperuserWritePermission
from apps.log_databus.serializers import CollectorPluginNamespaceListSerializer, CollectorPluginNamespaceSerializer
from apps.log_databus.views.collector_plugin_views import CollectorPluginViewSet, RequireBizActionPermission
from apps.log_search.models import Space

TENANT = "example"
BIZ_ID = 2
DATA_ID = 1001
PROJECT = "example_project"
RESOURCE_NAME = "bkm_did_1001_abcdefghijkl"
APPLY_RESULT = {"bk_data_id": DATA_ID, "name": RESOURCE_NAME, "target_namespace": PROJECT}
REGISTERED = [
    {"namespace": PROJECT, "name": RESOURCE_NAME, "status": "ok"},
    {"namespace": "other_project", "name": RESOURCE_NAME, "status": ""},
]
EXPECTED_NAMESPACES = [
    {"namespace": PROJECT, "data_id_name": RESOURCE_NAME, "status": "ok"},
    {"namespace": "other_project", "data_id_name": RESOURCE_NAME, "status": ""},
]

# 下发接口对别名与描述的字段长度约束
MAX_ALIAS_LENGTH = 100
MAX_DESCRIPTION_LENGTH = 256


def create_plugin():
    Space.objects.update_or_create(
        bk_biz_id=BIZ_ID,
        defaults={
            "space_uid": f"bkcc__{BIZ_ID}",
            "space_type_id": "bkcc",
            "space_type_name": "业务",
            "space_id": str(BIZ_ID),
            "space_name": f"biz-{BIZ_ID}",
            "bk_tenant_id": TENANT,
        },
    )
    return CollectorPlugin.objects.create(
        bk_biz_id=BIZ_ID,
        bk_data_id=DATA_ID,
        collector_plugin_name="示例插件",
        collector_plugin_name_en="example_plugin",
        collector_scenario_id="row",
        description="示例插件",
        category_id="application",
    )


def expected_post(plugin_id):
    return {
        "collector_plugin_id": plugin_id,
        "bk_data_id": DATA_ID,
        "namespace": PROJECT,
        "data_id_name": RESOURCE_NAME,
        "is_authorized": True,
    }


def expected_apply_params(plugin_id):
    return {
        "bk_data_id": DATA_ID,
        "target_namespace": PROJECT,
        "alias": "示例插件",
        "description": f"来源于日志平台，采集插件：示例插件（example_plugin），采集插件 ID：{plugin_id}",
    }


def expected_list(plugin_id, namespaces):
    return {"collector_plugin_id": plugin_id, "bk_data_id": DATA_ID, "namespaces": namespaces}


class NamespaceFixtureMixin:
    def setUp(self):
        super().setUp()
        self.plugin = create_plugin()
        self.space = Space.objects.get(bk_biz_id=BIZ_ID)
        self.assertEqual(self.space.bk_tenant_id, TENANT)
        self.path = f"/api/v1/databus/collector_plugins/{self.plugin.pk}/authorized_namespaces/"
        self.apply_params = expected_apply_params(self.plugin.pk)
        self.enterContext(mock.patch.object(base, "get_request_tenant_id", return_value=TENANT))
        self.transfer = self.enterContext(mock.patch.object(base, "TransferApi"))
        self.list_namespaces = self.enterContext(mock.patch.object(BkDataAccessApi, "list_namespaces"))
        self.transfer.apply_data_source.return_value = APPLY_RESULT
        self.transfer.list_data_source_namespaces.return_value = REGISTERED

    def reload_handler(self):
        return CollectorPluginHandler(self.plugin.pk)


@override_settings(ENABLE_MULTI_TENANT_MODE=True)
class CollectorPluginNamespaceHandlerTests(NamespaceFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.handler = self.reload_handler()

    def test_authorize_includes_display_params(self):
        self.assertEqual(self.handler.authorize_namespace(BIZ_ID, PROJECT), expected_post(self.plugin.pk))
        self.transfer.apply_data_source.assert_called_once_with(
            self.apply_params, bk_tenant_id=TENANT, request_cookies=False
        )
        self.list_namespaces.assert_not_called()
        self.transfer.list_data_source_namespaces.assert_not_called()

    def test_repeated_authorize_is_idempotent(self):
        first = self.handler.authorize_namespace(BIZ_ID, PROJECT)
        second = self.handler.authorize_namespace(BIZ_ID, PROJECT)
        self.assertEqual(first, second)
        self.assertEqual(
            self.transfer.apply_data_source.call_args_list,
            [mock.call(self.apply_params, bk_tenant_id=TENANT, request_cookies=False)] * 2,
        )

    def test_authorize_strips_plugin_names(self):
        self.plugin.collector_plugin_name = "  示例插件  "
        self.plugin.collector_plugin_name_en = "  example_plugin  "
        self.plugin.save(update_fields=["collector_plugin_name", "collector_plugin_name_en"])
        handler = self.reload_handler()
        self.assertEqual(handler.authorize_namespace(BIZ_ID, PROJECT), expected_post(self.plugin.pk))
        self.transfer.apply_data_source.assert_called_once_with(
            self.apply_params, bk_tenant_id=TENANT, request_cookies=False
        )

    def test_authorize_omits_english_name_when_blank(self):
        for name_en in ("", "   "):
            with self.subTest(name_en=name_en):
                self.plugin.collector_plugin_name_en = name_en
                self.plugin.save(update_fields=["collector_plugin_name_en"])
                self.transfer.apply_data_source.reset_mock()
                expected = {
                    "bk_data_id": DATA_ID,
                    "target_namespace": PROJECT,
                    "alias": "示例插件",
                    "description": f"来源于日志平台，采集插件：示例插件，采集插件 ID：{self.plugin.pk}",
                }
                handler = self.reload_handler()
                self.assertEqual(handler.authorize_namespace(BIZ_ID, PROJECT), expected_post(self.plugin.pk))
                self.transfer.apply_data_source.assert_called_once_with(
                    expected, bk_tenant_id=TENANT, request_cookies=False
                )

    def test_authorize_omits_short_alias_but_keeps_description(self):
        self.plugin.collector_plugin_name = "日"
        self.plugin.save(update_fields=["collector_plugin_name"])
        expected = {
            "bk_data_id": DATA_ID,
            "target_namespace": PROJECT,
            "description": f"来源于日志平台，采集插件：日（example_plugin），采集插件 ID：{self.plugin.pk}",
        }
        handler = self.reload_handler()
        self.assertEqual(handler.authorize_namespace(BIZ_ID, PROJECT), expected_post(self.plugin.pk))
        self.transfer.apply_data_source.assert_called_once_with(
            expected, bk_tenant_id=TENANT, request_cookies=False
        )

    def test_authorize_omits_empty_name_segment(self):
        for name in ("", "   "):
            with self.subTest(name=name):
                self.plugin.collector_plugin_name = name
                self.plugin.save(update_fields=["collector_plugin_name"])
                self.transfer.apply_data_source.reset_mock()
                expected = {
                    "bk_data_id": DATA_ID,
                    "target_namespace": PROJECT,
                    "description": f"来源于日志平台，采集插件 ID：{self.plugin.pk}",
                }
                handler = self.reload_handler()
                self.assertEqual(handler.authorize_namespace(BIZ_ID, PROJECT), expected_post(self.plugin.pk))
                self.transfer.apply_data_source.assert_called_once_with(
                    expected, bk_tenant_id=TENANT, request_cookies=False
                )

    def test_authorize_with_max_length_names(self):
        name = "名" * 64
        name_en = "e" * 64
        self.plugin.collector_plugin_name = name
        self.plugin.collector_plugin_name_en = name_en
        self.plugin.save(update_fields=["collector_plugin_name", "collector_plugin_name_en"])
        expected = {
            "bk_data_id": DATA_ID,
            "target_namespace": PROJECT,
            "alias": name,
            "description": f"来源于日志平台，采集插件：{name}（{name_en}），采集插件 ID：{self.plugin.pk}",
        }
        handler = self.reload_handler()
        self.assertEqual(handler.authorize_namespace(BIZ_ID, PROJECT), expected_post(self.plugin.pk))
        self.transfer.apply_data_source.assert_called_once_with(
            expected, bk_tenant_id=TENANT, request_cookies=False
        )

    def test_metadata_failures_are_propagated(self):
        for message in ("受管项目", "项目不存在", "未配业务", "未登记 DataId", "下发失败"):
            with self.subTest(message=message):
                self.transfer.apply_data_source.reset_mock()
                error = ApiResultError(message)
                self.transfer.apply_data_source.side_effect = error
                with self.assertRaises(ApiResultError) as ctx:
                    self.handler.authorize_namespace(BIZ_ID, PROJECT)
                self.assertIs(ctx.exception, error)
                self.list_namespaces.assert_not_called()

    def test_plugin_without_data_id_is_rejected(self):
        self.plugin.bk_data_id = None
        self.plugin.save(update_fields=["bk_data_id"])
        with self.assertRaises(CollectorPluginDataIdNotExistException):
            self.reload_handler().authorize_namespace(BIZ_ID, PROJECT)
        self.assertEqual(self.transfer.mock_calls, [])

    def test_cross_tenant_plugin_is_not_visible(self):
        self.space.bk_tenant_id = "other"
        self.space.save(update_fields=["bk_tenant_id"])
        with self.assertRaises(CollectorPluginNotExistException):
            self.reload_handler().authorize_namespace(BIZ_ID, PROJECT)
        self.assertEqual(self.transfer.mock_calls, [])

    def test_plugin_without_space_record_is_not_visible(self):
        Space.objects.all().delete()
        with self.assertRaises(CollectorPluginNotExistException):
            self.reload_handler().authorize_namespace(BIZ_ID, PROJECT)
        self.assertEqual(self.transfer.mock_calls, [])

    def test_public_plugin_is_not_visible(self):
        self.plugin.bk_biz_id = 0
        self.plugin.save(update_fields=["bk_biz_id"])
        with self.assertRaises(CollectorPluginNotExistException):
            self.reload_handler().authorize_namespace(0, PROJECT)
        self.assertEqual(self.transfer.mock_calls, [])

    def test_request_biz_mismatch_is_denied(self):
        with self.assertRaises(PermissionDenied) as ctx:
            self.handler.authorize_namespace(3, PROJECT)
        self.assertEqual(str(ctx.exception.detail), "请求业务与采集插件所属业务不一致")
        self.assertEqual(self.transfer.mock_calls, [])

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_single_tenant_skips_tenant_comparison(self):
        self.space.bk_tenant_id = "other"
        self.space.save(update_fields=["bk_tenant_id"])
        self.assertEqual(self.handler.authorize_namespace(BIZ_ID, PROJECT), expected_post(self.plugin.pk))
        self.transfer.apply_data_source.assert_called_once_with(
            self.apply_params, bk_tenant_id=TENANT, request_cookies=False
        )

    def test_list_maps_upstream_fields(self):
        self.assertEqual(
            self.handler.list_authorized_namespaces(BIZ_ID), expected_list(self.plugin.pk, EXPECTED_NAMESPACES)
        )
        self.transfer.list_data_source_namespaces.assert_called_once_with({"bk_data_id": DATA_ID}, bk_tenant_id=TENANT)
        self.transfer.apply_data_source.assert_not_called()
        self.list_namespaces.assert_not_called()

    def test_list_without_registration_returns_empty(self):
        self.transfer.list_data_source_namespaces.return_value = []
        self.assertEqual(self.handler.list_authorized_namespaces(BIZ_ID), expected_list(self.plugin.pk, []))

    def test_list_propagates_upstream_failure(self):
        error = ApiResultError("registration unavailable")
        self.transfer.list_data_source_namespaces.side_effect = error
        with self.assertRaises(ApiResultError) as ctx:
            self.handler.list_authorized_namespaces(BIZ_ID)
        self.assertIs(ctx.exception, error)


@override_settings(
    ENABLE_MULTI_TENANT_MODE=True,
    IGNORE_IAM_PERMISSION=False,
    ESQUERY_WHITE_LIST=["example-app"],
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
)
class CollectorPluginNamespaceViewTests(NamespaceFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.get_auth_info = self.enterContext(
            mock.patch(
                "apps.log_search.permission.Permission.get_auth_info",
                return_value={"bk_app_code": "other-app", "bk_username": "admin"},
            )
        )
        self.is_allowed = self.enterContext(
            mock.patch("apps.iam.handlers.drf.Permission.is_allowed", return_value=True)
        )

    def use_whitelist(self):
        self.get_auth_info.return_value = {"bk_app_code": "example-app", "bk_username": "admin"}

    def call_view(self, method="GET", params=None, is_superuser=False, path=None):
        path = path or self.path
        match = resolve(path)
        factory = APIRequestFactory()
        if method == "POST":
            request = factory.post(path, params or {}, format="json")
        else:
            request = factory.get(path, params or {})
        user = SimpleNamespace(username="test_user", is_active=True, is_superuser=is_superuser)
        force_authenticate(request, user=user)
        return match.func(request, **match.kwargs)

    @staticmethod
    def payload(response):
        data = getattr(response, "data", None)
        return data if data is not None else json.loads(response.content)

    def test_whitelist_post_without_cookie(self):
        self.use_whitelist()
        payload = self.payload(self.call_view("POST", {"bk_biz_id": BIZ_ID, "namespace": PROJECT}))
        self.assertIs(payload["result"], True)
        self.assertEqual(payload["data"], expected_post(self.plugin.pk))
        self.is_allowed.assert_not_called()
        self.transfer.apply_data_source.assert_called_once_with(
            self.apply_params, bk_tenant_id=TENANT, request_cookies=False
        )

    def test_whitelist_post_rejects_biz_mismatch(self):
        self.use_whitelist()
        payload = self.payload(self.call_view("POST", {"bk_biz_id": 3, "namespace": PROJECT}))
        self.assertEqual(str(payload["code"]), "3600403")
        self.transfer.apply_data_source.assert_not_called()

    def test_regular_user_post_is_denied(self):
        payload = self.payload(self.call_view("POST", {"bk_biz_id": BIZ_ID, "namespace": PROJECT}))
        self.assertEqual(str(payload["code"]), "3600403")
        self.assertEqual(self.transfer.mock_calls, [])

    def test_superuser_post_succeeds(self):
        payload = self.payload(self.call_view("POST", {"bk_biz_id": BIZ_ID, "namespace": PROJECT}, is_superuser=True))
        self.assertIs(payload["result"], True)
        self.assertEqual(payload["data"], expected_post(self.plugin.pk))
        self.transfer.apply_data_source.assert_called_once_with(
            self.apply_params, bk_tenant_id=TENANT, request_cookies=False
        )

    def test_regular_user_get_checks_business_action(self):
        payload = self.payload(self.call_view("GET", {"bk_biz_id": BIZ_ID}))
        self.assertIs(payload["result"], True)
        self.assertEqual(payload["data"], expected_list(self.plugin.pk, EXPECTED_NAMESPACES))
        kwargs = self.is_allowed.call_args.kwargs
        self.assertEqual(kwargs["action"], ActionEnum.CREATE_COLLECTION)
        self.assertEqual(kwargs["resources"][0].id, str(BIZ_ID))

    def test_regular_user_get_denied_by_iam(self):
        self.is_allowed.side_effect = PermissionDeniedError("管理采集项", {})
        payload = self.payload(self.call_view("GET", {"bk_biz_id": BIZ_ID}))
        self.assertEqual(str(payload["code"]), "9900403")
        self.assertEqual(self.transfer.mock_calls, [])

    def test_regular_user_get_rejects_biz_mismatch(self):
        payload = self.payload(self.call_view("GET", {"bk_biz_id": 3}))
        self.assertEqual(str(payload["code"]), "3600403")
        self.assertEqual(self.transfer.mock_calls, [])

    def test_missing_plugin_returns_plugin_not_exist(self):
        path = "/api/v1/databus/collector_plugins/99999/authorized_namespaces/"
        payload = self.payload(self.call_view("GET", {"bk_biz_id": BIZ_ID}, path=path))
        self.assertEqual(str(payload["code"]), "3633003")
        self.assertEqual(self.transfer.mock_calls, [])

    def test_whitelist_post_without_namespace_is_invalid(self):
        self.use_whitelist()
        payload = self.payload(self.call_view("POST", {"bk_biz_id": BIZ_ID}))
        self.assertEqual(str(payload["code"]), "3600400")
        self.assertEqual(self.transfer.mock_calls, [])


class CollectorPluginNamespaceDisplayParamsTests(SimpleTestCase):
    @staticmethod
    def build_handler(name, name_en, plugin_id=42):
        handler = CollectorPluginHandler()
        handler.collector_plugin = SimpleNamespace(
            collector_plugin_name=name,
            collector_plugin_name_en=name_en,
            collector_plugin_id=plugin_id,
        )
        return handler

    def test_alias_length_boundaries(self):
        for length in (2, 100, 101):
            with self.subTest(length=length):
                name = "字" * length
                params = self.build_handler(name, "example_plugin")._namespace_display_params()
                self.assertEqual(
                    params,
                    {
                        "alias": "字" * min(length, MAX_ALIAS_LENGTH),
                        "description": f"来源于日志平台，采集插件：{name}（example_plugin），采集插件 ID：42",
                    },
                )

    def test_short_or_empty_name_omits_alias(self):
        cases = [
            (" 日 ", "来源于日志平台，采集插件：日（example_plugin），采集插件 ID：42"),
            ("", "来源于日志平台，采集插件 ID：42"),
            ("   ", "来源于日志平台，采集插件 ID：42"),
            (None, "来源于日志平台，采集插件 ID：42"),
        ]
        for name, description in cases:
            with self.subTest(name=name):
                params = self.build_handler(name, "example_plugin")._namespace_display_params()
                self.assertEqual(params, {"description": description})

    def test_blank_english_name_omits_brackets(self):
        for name_en in ("", "   ", None):
            with self.subTest(name_en=name_en):
                params = self.build_handler("示例插件", name_en)._namespace_display_params()
                self.assertEqual(
                    params,
                    {
                        "alias": "示例插件",
                        "description": "来源于日志平台，采集插件：示例插件，采集插件 ID：42",
                    },
                )

    def test_description_budget_and_bracket_boundaries(self):
        plugin_id = 42
        prefix = "来源于日志平台，采集插件："
        suffix = f"，采集插件 ID：{plugin_id}"
        budget = MAX_DESCRIPTION_LENGTH - len(prefix) - len(suffix)
        short_name = "字" * 10
        cases = [
            ("字" * budget, "e" * 200, "", 256),
            ("字" * (budget - 2), "e" * 200, "", 254),
            ("字" * (budget - 3), "e" * 200, "（e）", 256),
            (short_name, "e" * 300, "（" + "e" * (budget - len(short_name) - 2) + "）", 256),
            ("字" * (budget + 8), "example_plugin", "", 256),
            ("字" * (budget - 1), "e" * 200, "", 255),
        ]
        for name, name_en, bracket, expected_length in cases:
            with self.subTest(name_length=len(name), name_en_length=len(name_en)):
                display_name = name[:budget]
                params = self.build_handler(name, name_en, plugin_id=plugin_id)._namespace_display_params()
                expected_description = prefix + display_name + bracket + suffix
                self.assertEqual(
                    params,
                    {
                        "alias": name[:MAX_ALIAS_LENGTH],
                        "description": expected_description,
                    },
                )
                self.assertEqual(len(params["description"]), expected_length)

    def test_description_for_normal_plugin_fields(self):
        params = self.build_handler("示例插件", "example_plugin")._namespace_display_params()
        self.assertEqual(
            params,
            {
                "alias": "示例插件",
                "description": "来源于日志平台，采集插件：示例插件（example_plugin），采集插件 ID：42",
            },
        )


class CollectorPluginNamespaceSerializerTests(SimpleTestCase):
    def test_post_serializer_accepts_only_declared_fields(self):
        serializer = CollectorPluginNamespaceSerializer(
            data={"bk_biz_id": BIZ_ID, "namespace": PROJECT, "bk_data_id": DATA_ID}
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data, {"bk_biz_id": BIZ_ID, "namespace": PROJECT})
        for invalid in ("", "x" * 65):
            with self.subTest(invalid=invalid):
                self.assertFalse(
                    CollectorPluginNamespaceSerializer(data={"bk_biz_id": BIZ_ID, "namespace": invalid}).is_valid()
                )
        self.assertFalse(CollectorPluginNamespaceSerializer(data={"namespace": PROJECT}).is_valid())

    def test_list_serializer_requires_biz_id(self):
        serializer = CollectorPluginNamespaceListSerializer(data={"bk_biz_id": BIZ_ID})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data, {"bk_biz_id": BIZ_ID})
        self.assertFalse(CollectorPluginNamespaceListSerializer(data={}).is_valid())

    @mock.patch(
        "apps.log_search.permission.Permission.get_auth_info",
        return_value={"bk_app_code": "other-app", "bk_username": "admin"},
    )
    def test_permissions_by_method(self, _get_auth_info):
        view = CollectorPluginViewSet()
        view.action = "authorized_namespaces"
        view.request = SimpleNamespace(method="POST")
        post_permissions = view.get_permissions()
        self.assertEqual(len(post_permissions), 1)
        self.assertIsInstance(post_permissions[0], SuperuserWritePermission)

        view.request = SimpleNamespace(method="GET")
        get_permissions = view.get_permissions()
        self.assertEqual(len(get_permissions), 1)
        self.assertIsInstance(get_permissions[0], RequireBizActionPermission)
        self.assertEqual(get_permissions[0].actions, [ActionEnum.CREATE_COLLECTION])

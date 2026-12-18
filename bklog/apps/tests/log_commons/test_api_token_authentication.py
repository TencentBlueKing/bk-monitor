from datetime import timedelta
from runpy import run_path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import resolve
from django.utils import timezone

from apps.api.modules import utils as api_utils
from apps.constants import ApiTokenAuthType
from apps.iam.handlers.drf import PlatformAwareIndexSearchPermission
from apps.log_commons.models import ApiAuthToken
from apps.log_commons.share import ShareHandler
from apps.log_search.exceptions import BkJwtVerifyException
from apps.middleware.api_token_middleware import ApiTokenAuthenticationMiddleware
from apps.utils.local import get_request_tenant_id, temporary_request


class TestAPITokenAuthentication(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.middleware = ApiTokenAuthenticationMiddleware(lambda request: None)

    def test_grafana_uses_token_space_and_request_only_identity(self):
        view = resolve("/grafana/custom_es_datasource/12/_mapping").func
        request = self.factory.get("/grafana/custom_es_datasource/12/_mapping", HTTP_X_BKLOG_TOKEN="sample-token")
        request.session = {}
        token = ApiAuthToken(type=ApiTokenAuthType.GRAFANA.value, space_uid="bkcc__123")
        with (
            patch.object(ApiAuthToken.objects, "get", return_value=token),
            patch("apps.middleware.api_token_middleware.auth.authenticate") as authenticate,
        ):
            self.assertIsNone(self.middleware.process_view(request, view))
        self.assertIs(request.user, authenticate.return_value)
        self.assertEqual(request.grafana_token_space_uid, token.space_uid)
        self.assertEqual(request.session, {})

    @override_settings(BKAPP_IS_BKLOG_API=True, ESQUERY_WHITE_LIST=[], FEATURE_TOGGLE={"bkdata_token_auth": "on"})
    def test_grafana_bkdata_auth_requires_verified_token_space(self):
        # manage.py 默认加载后台任务分支，单独加载 Web 请求使用的鉴权函数。
        with patch("sys.argv", ["gunicorn"]):
            prepare = run_path(api_utils.__file__)["add_esb_info_before_request_for_bkdata_token"]

        path = "/grafana/custom_es_datasource/_msearch"
        request = self.factory.post(path, HTTP_X_BKLOG_TOKEN="sample-token")
        token = ApiAuthToken(type=ApiTokenAuthType.GRAFANA.value, space_uid="bkcc__123")
        with temporary_request(request):
            # 只有请求头时，仍然必须走网关鉴权。
            with self.assertRaises(BkJwtVerifyException):
                prepare({"no_request": True})
            with (
                patch.object(ApiAuthToken.objects, "get", return_value=token),
                patch("apps.middleware.api_token_middleware.auth.authenticate"),
            ):
                self.assertIsNone(self.middleware.process_view(request, resolve(path).func))
            params = prepare({"no_request": True, "bk_username": "system"})
            self.assertEqual(params["bkdata_authentication_method"], "token")

    def test_expired_token_is_rejected_before_authentication(self):
        view = resolve("/grafana/custom_es_datasource/12/_mapping").func
        request = self.factory.get("/grafana/custom_es_datasource/12/_mapping", HTTP_X_BKLOG_TOKEN="sample-token")
        token = ApiAuthToken(
            type=ApiTokenAuthType.GRAFANA.value,
            space_uid="bkcc__123",
            expire_time=timezone.now() - timedelta(minutes=1),
        )
        with (
            patch.object(ApiAuthToken.objects, "get", return_value=token),
            patch("apps.middleware.api_token_middleware.auth.authenticate") as authenticate,
        ):
            response = self.middleware.process_view(request, view)
        self.assertEqual(response.status_code, 403)
        authenticate.assert_not_called()

    def test_union_share_validates_selected_indexes(self):
        request = self.factory.get("/")
        selection = {"route": {"query": {"unionList": "[21, 22]"}}}
        with patch.object(PlatformAwareIndexSearchPermission, "has_index_permission", return_value=True) as check:
            ShareHandler._check_search_permission(request, "bkcc__123", selection)
        self.assertEqual({call.args[1] for call in check.call_args_list}, {21, 22})
        self.assertTrue(all(call.kwargs["scope"] == (None, "bkcc__123") for call in check.call_args_list))

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    def test_user_tenant_comes_from_authenticated_user(self):
        request = self.factory.get("/", HTTP_X_BK_TENANT_ID="tenant-other")
        request.user = SimpleNamespace(is_authenticated=True, tenant_id="tenant-user")
        with temporary_request(request):
            self.assertEqual(get_request_tenant_id(), "tenant-user")

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    def test_app_only_call_uses_verified_app_tenant(self):
        request = self.factory.get("/", HTTP_X_BK_TENANT_ID="tenant-other")
        request.user = SimpleNamespace(is_authenticated=True, tenant_id="tenant-user")
        request.app = SimpleNamespace(verified=True, tenant_mode="single", tenant_id="tenant-app")
        request.jwt = SimpleNamespace(payload={"user": {"verified": False}})
        with temporary_request(request):
            self.assertEqual(get_request_tenant_id(), "tenant-app")

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    def test_global_app_only_call_uses_gateway_tenant(self):
        request = self.factory.get("/", HTTP_X_BK_TENANT_ID="tenant-requested")
        request.app = SimpleNamespace(verified=True, tenant_mode="global", tenant_id="")
        request.jwt = SimpleNamespace(payload={"user": {"verified": False}})
        with temporary_request(request):
            self.assertEqual(get_request_tenant_id(), "tenant-requested")

    @override_settings(ENABLE_MULTI_TENANT_MODE=True, BK_APP_TENANT_ID="tenant-default")
    def test_unverified_global_app_cannot_select_request_tenant(self):
        request = self.factory.get("/", HTTP_X_BK_TENANT_ID="tenant-requested")
        request.app = SimpleNamespace(verified=False, tenant_mode="global", tenant_id="")
        request.jwt = SimpleNamespace(payload={})
        with temporary_request(request):
            self.assertEqual(get_request_tenant_id(), "tenant-default")

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    def test_verified_user_tenant_precedes_global_app_tenant_header(self):
        request = self.factory.get("/", HTTP_X_BK_TENANT_ID="tenant-other")
        request.app = SimpleNamespace(verified=True, tenant_mode="global", tenant_id="")
        request.jwt = SimpleNamespace(payload={"user": {"verified": True, "tenant_id": "tenant-user"}})
        with temporary_request(request):
            self.assertEqual(get_request_tenant_id(), "tenant-user")

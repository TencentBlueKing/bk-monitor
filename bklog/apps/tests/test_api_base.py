import json
import runpy
import sys
from threading import local
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import RequestFactory, SimpleTestCase, override_settings
from requests.structures import CaseInsensitiveDict

from apps.api.base import DataAPI, get_request_api_headers
from apps.api.modules import job, utils as api_utils
from apps.api.modules.bkdata_databus import _BkDataDatabusApi
from apps.exceptions import BaseTenantInfoException
from apps.log_extract.fileserver import FileServer
from apps.utils import local as request_local
from apps.utils.log_sanitization import REDACTED_HEADER_VALUE, sanitize_headers


class GetRequestApiHeadersTest(SimpleTestCase):
    @patch("apps.api.base.get_request_username")
    def test_explicit_username_skips_request_username_lookup(self, mock_get_request_username):
        headers = json.loads(get_request_api_headers({"bk_username": "admin"}))

        self.assertEqual(headers["bk_username"], "admin")
        mock_get_request_username.assert_not_called()

    @patch("apps.api.base.get_request_username", return_value="request-user")
    def test_missing_username_uses_request_username(self, mock_get_request_username):
        headers = json.loads(get_request_api_headers({}))

        self.assertEqual(headers["bk_username"], "request-user")
        mock_get_request_username.assert_called_once_with(default="")


class ApiLogHeaderSanitizationTest(SimpleTestCase):
    def test_sanitize_headers_redacts_credentials_without_mutating_request_headers(self):
        secret = "".join(["credential", "-", "value"])
        headers = CaseInsensitiveDict(
            {
                "Authorization": f"Bearer {secret}",
                "X-Bkapi-Authorization": json.dumps({"bk_app_code": "demo", "bk_app_secret": secret}),
                "Cookie": f"session={secret}",
                "X-Bkapi-Jwt": secret,
                "X-Api-Key": secret,
                "X-Request-Id": "request-1",
            }
        )

        sanitized = sanitize_headers(headers)

        self.assertEqual(sanitized["Authorization"], REDACTED_HEADER_VALUE)
        self.assertEqual(sanitized["X-Bkapi-Authorization"], REDACTED_HEADER_VALUE)
        self.assertEqual(sanitized["Cookie"], REDACTED_HEADER_VALUE)
        self.assertEqual(sanitized["X-Bkapi-Jwt"], REDACTED_HEADER_VALUE)
        self.assertEqual(sanitized["X-Api-Key"], REDACTED_HEADER_VALUE)
        self.assertEqual(sanitized["X-Request-Id"], "request-1")
        self.assertIn(secret, headers["X-Bkapi-Authorization"])

    @patch("apps.api.base.logger.info")
    def test_data_api_log_uses_sanitized_header_copy(self, mock_logger_info):
        secret = "".join(["credential", "-", "value"])
        api = DataAPI(method="GET", url="https://example.test/api", module="test")
        raw_response = Mock(status_code=200)
        raw_response.json.return_value = {"result": True, "data": {}, "message": "", "code": "0"}

        def fake_send(*args, **kwargs):
            api.headers = CaseInsensitiveDict(
                {
                    "X-Bkapi-Authorization": json.dumps(
                        {"bk_app_code": "demo", "bk_app_secret": secret, "bk_username": "admin"}
                    ),
                    "X-Request-Id": "request-1",
                }
            )
            return raw_response

        with patch.object(api, "_send", side_effect=fake_send):
            api._send_request({}, 10, "request-1", False, "tenant-1")

        log_message = mock_logger_info.call_args.args[0]
        self.assertNotIn(secret, log_message)
        self.assertIn(f"X-Bkapi-Authorization': '{REDACTED_HEADER_VALUE}", log_message)
        self.assertIn("X-Request-Id': 'request-1", log_message)


@override_settings(
    ENABLE_MULTI_TENANT_MODE=True,
    BK_APP_TENANT_ID="system",
    USE_APIGW=True,
    PAAS_API_HOST="https://gateway.example.test",
    OAUTH_COOKIES_PARAMS={"bk_token": "bk_token"},
    APP_CODE="test-app",
    SECRET_KEY="test-secret",
)
class WebGatewayAuthenticationTest(SimpleTestCase):
    def setUp(self):
        # manage.py test 选用后台鉴权实现，隔离加载模块以执行 Web 鉴权分支。
        with patch.object(sys, "argv", ["gunicorn"]):
            self.web_hooks = runpy.run_path(api_utils.__file__)

        self.request = RequestFactory().post("/", HTTP_COOKIE="bk_token=tenant-a-token")
        self.request.user = SimpleNamespace(username="web-user", tenant_id="tenant-a")
        self.enterContext(patch.object(request_local, "_local", local()))
        request_local.activate_request(self.request)

        response = Mock(status_code=200)
        response.json.return_value = {"result": True, "data": {"job_instance_id": 1}, "code": 0, "message": ""}
        self.send = self.enterContext(patch("requests.Session.send", autospec=True, return_value=response))

    def _call_clean_preview(self):
        api = _BkDataDatabusApi().databus_clean_debug
        with patch.object(api, "before_request", self.web_hooks["add_esb_info_before_request_for_bkdata_user"]):
            return api({"input": "sample", "rules": [], "filter_rules": []})

    def test_clean_preview_sends_the_current_user_tenant_and_token(self):
        for multi_tenant, user_tenant, request_tenant, expected_tenant in (
            (True, "tenant-a", "", "tenant-a"),
            (True, "tenant-a", "tenant-b", "tenant-a"),
            (False, "default", "", "default"),
            (False, "", "", "default"),
        ):
            with (
                self.subTest(multi_tenant=multi_tenant, user_tenant=user_tenant, request_tenant=request_tenant),
                self.settings(ENABLE_MULTI_TENANT_MODE=multi_tenant),
            ):
                self.send.reset_mock()
                self.request.user.tenant_id = user_tenant
                self.request.META["HTTP_X_BK_TENANT_ID"] = request_tenant
                self.request.COOKIES["bk_token"] = f"{expected_tenant}-token"
                self._call_clean_preview()

                self.send.assert_called_once()
                outgoing = self.send.call_args.args[1]
                self.assertIn("/v4/databus/clean/debug/", outgoing.url)
                self.assertEqual(outgoing.headers["X-Bk-Tenant-Id"], expected_tenant)
                auth = json.loads(outgoing.headers["X-Bkapi-Authorization"])
                self.assertEqual(auth["bk_token"], f"{expected_tenant}-token")
                self.assertEqual(auth["bk_username"], "web-user")

    def test_clean_preview_rejects_token_when_user_tenant_is_missing(self):
        self.request.user.tenant_id = ""
        self.request.META["HTTP_X_BK_TENANT_ID"] = "tenant-b"
        with self.assertRaisesMessage(BaseTenantInfoException, "无法获取当前用户的租户 ID"):
            self._call_clean_preview()
        self.send.assert_not_called()

    def test_clean_preview_without_browser_token_keeps_request_tenant(self):
        self.request.COOKIES.clear()
        self.request.META["HTTP_X_BK_TENANT_ID"] = "tenant-b"
        self._call_clean_preview()

        self.send.assert_called_once()
        outgoing = self.send.call_args.args[1]
        self.assertEqual(outgoing.headers["X-Bk-Tenant-Id"], "tenant-b")
        auth = json.loads(outgoing.headers["X-Bkapi-Authorization"])
        self.assertNotIn("bk_token", auth)

    def test_platform_job_requests_send_app_credentials_without_browser_token(self):
        with (
            patch("apps.log_extract.fileserver.JobApi", job._JobApi()),
            patch.object(job, "add_esb_info_before_request", self.web_hooks["add_esb_info_before_request"]),
        ):
            FileServer.file_distribution([], "/logs", [], 42, "operator", "account", "task")
            FileServer.query_task_result(1, "operator", 42, is_platform=True)

        self.assertEqual(self.send.call_count, 2)
        for call in self.send.call_args_list:
            outgoing = call.args[1]
            with self.subTest(method=outgoing.method):
                self.assertIn("/api/v3/system/", outgoing.url)
                self.assertEqual(outgoing.headers["X-Bk-Tenant-Id"], "system")
                self.assertNotIn("Cookie", outgoing.headers)
                self.assertEqual(
                    json.loads(outgoing.headers["X-Bkapi-Authorization"]),
                    {"bk_app_code": "test-app", "bk_app_secret": "test-secret", "bk_username": "operator"},
                )
                self.assertNotIn("tenant-a-token", outgoing.body or outgoing.url)

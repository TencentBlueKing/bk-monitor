import base64
import json
import runpy
import sys
from threading import local
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import RequestFactory, SimpleTestCase, override_settings
from requests.structures import CaseInsensitiveDict

from apps.api import TransferApi
from apps.api.base import DataAPI, get_request_api_headers
from apps.api.modules import job, utils as api_utils
from apps.api.modules.bkdata_databus import _BkDataDatabusApi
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


class StorageApiLogTest(SimpleTestCase):
    @patch("apps.api.base.logger.info")
    def test_storage_response_is_returned_but_not_logged(self, log_info):
        api = TransferApi.get_result_table_storage
        table = "example.pattern"
        auth = {"password": "synthetic-marker"}
        storage = {
            "cluster_config": {"custom_option": "{}"},
            "auth_info": base64.b64encode(json.dumps(auth).encode()).decode(),
            "storage_config": {"retention": 7},
        }
        response = Mock(status_code=200)
        response.json.return_value = {"result": True, "data": {table: storage}, "message": "", "code": 0}
        with patch.object(api, "_send", return_value=response), patch.object(api, "before_request", None):
            result = api({"result_table_list": table, "storage_type": "elasticsearch"}, bk_tenant_id="system")

        self.assertEqual(result[table]["auth_info"], auth)
        self.assertEqual(result[table]["storage_config"]["retention"], 7)
        message = log_info.call_args.args[0]
        self.assertIn("response_result=>True", message)
        self.assertNotIn(auth["password"], message)
        self.assertNotIn("storage_config", message)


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

        request = RequestFactory().post("/", HTTP_COOKIE="bk_token=tenant-a-token")
        request.user = SimpleNamespace(username="web-user", tenant_id="tenant-a", is_authenticated=True)
        self.enterContext(patch.object(request_local, "_local", local()))
        request_local.activate_request(request)

        response = Mock(status_code=200)
        response.json.return_value = {"result": True, "data": {"job_instance_id": 1}, "code": 0, "message": ""}
        self.send = self.enterContext(patch("requests.Session.send", autospec=True, return_value=response))

    def test_clean_preview_sends_the_current_user_tenant_and_token(self):
        api = _BkDataDatabusApi().databus_clean_debug
        with patch.object(api, "before_request", self.web_hooks["add_esb_info_before_request_for_bkdata_user"]):
            api({"input": "sample", "rules": [], "filter_rules": []})

        self.send.assert_called_once()
        outgoing = self.send.call_args.args[1]
        self.assertIn("/v4/databus/clean/debug/", outgoing.url)
        self.assertEqual(outgoing.headers["X-Bk-Tenant-Id"], "tenant-a")
        auth = json.loads(outgoing.headers["X-Bkapi-Authorization"])
        self.assertEqual(auth["bk_token"], "tenant-a-token")
        self.assertEqual(auth["bk_username"], "web-user")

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

    def test_non_platform_job_requests_use_operator_without_browser_token(self):
        job_api = job._JobApi()
        with (
            override_settings(ENABLE_MULTI_TENANT_MODE=False),
            patch("apps.log_extract.fileserver.JobApi", job_api),
            patch.object(job, "add_esb_info_before_request", self.web_hooks["add_esb_info_before_request"]),
            patch("apps.log_search.models.Space.get_tenant_id", return_value="tenant-b"),
        ):
            FileServer.query_task_result(1, "operator", 42, is_platform=False)
            FileServer.get_host_list_log(
                [{"ip": "127.0.0.1", "bk_cloud_id": 0, "bk_host_id": 100}], 1, 2, 42, operator="operator"
            )
            FileServer.file_distribution([], "/logs", [], 42, "operator", "account", "task")

        self.assertEqual(self.send.call_count, 3)
        expected_tenants = ["tenant-b", "tenant-b", "system"]
        for call, expected_tenant in zip(self.send.call_args_list, expected_tenants):
            outgoing = call.args[1]
            with self.subTest(url=outgoing.url):
                self.assertEqual(outgoing.headers["X-Bk-Tenant-Id"], expected_tenant)
                self.assertNotIn("Cookie", outgoing.headers)
                self.assertEqual(
                    json.loads(outgoing.headers["X-Bkapi-Authorization"]),
                    {"bk_app_code": "test-app", "bk_app_secret": "test-secret", "bk_username": "operator"},
                )
                payload = outgoing.body.decode("utf-8") if isinstance(outgoing.body, bytes) else (outgoing.body or "")
                combined = f"{outgoing.url} {payload}"
                self.assertNotIn("tenant-a-token", combined)
                self.assertNotIn("web-user", combined)
                self.assertIn("operator", combined)

    def test_explorer_list_files_uses_operator_across_all_job_calls(self):
        from apps.log_extract.handlers.explorer import ExplorerHandler

        exec_resp = Mock(status_code=200)
        exec_resp.json.return_value = {"result": True, "data": {"job_instance_id": 101}, "code": 0, "message": ""}
        status_resp = Mock(status_code=200)
        status_resp.json.return_value = {
            "result": True,
            "data": {
                "finished": True,
                "step_instance_list": [
                    {
                        "step_instance_id": 202,
                        "status": 3,
                        "step_ip_result_list": [{"ip": "127.0.0.1", "bk_cloud_id": 0, "bk_host_id": 100}],
                    }
                ],
            },
            "code": 0,
            "message": "",
        }
        log_resp = Mock(status_code=200)
        log_resp.json.return_value = {
            "result": True,
            "data": {
                "script_task_logs": [
                    {
                        "ip": "127.0.0.1",
                        "bk_cloud_id": 0,
                        "host_id": 100,
                        "log_content": "fname:/var/log/app.log size:1024 mtime:2026-12-09 10:00:00",
                    }
                ]
            },
            "code": 0,
            "message": "",
        }
        self.send.side_effect = [exec_resp, status_resp, log_resp]

        job_api = job._JobApi()
        original_request = request_local.get_request()
        handler = ExplorerHandler()
        with (
            patch("apps.log_commons.job.JobApi", job_api),
            patch("apps.log_extract.fileserver.JobApi", job_api),
            patch.object(job, "add_esb_info_before_request", self.web_hooks["add_esb_info_before_request"]),
            patch("apps.log_search.models.Space.get_tenant_id", return_value="tenant-b"),
            patch.object(
                handler,
                "get_strategies",
                return_value={
                    "allowed_dir_file_list": [
                        {
                            "file_path": "/var/log/",
                            "file_type": {".log"},
                            "operator": "operator",
                            "strategy_name": "demo",
                        }
                    ],
                    "bk_os_type": "1",
                    "operator": "operator",
                    "ip_list": [{"ip": "127.0.0.1", "bk_cloud_id": 0, "bk_host_id": 100}],
                },
            ),
        ):
            files = handler.list_files(
                bk_biz_id=42,
                ip=[{"ip": "127.0.0.1", "bk_cloud_id": 0, "bk_host_id": 100}],
                request_dir="/var/log/",
                is_search_child=False,
                time_range="1d",
                start_time="",
                end_time="",
            )

        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["path"], "/var/log/app.log")
        self.assertIs(request_local.get_request(), original_request)
        self.assertEqual(self.send.call_count, 3)
        for call in self.send.call_args_list:
            outgoing = call.args[1]
            with self.subTest(url=outgoing.url):
                self.assertEqual(outgoing.headers["X-Bk-Tenant-Id"], "tenant-b")
                self.assertNotIn("Cookie", outgoing.headers)
                self.assertEqual(
                    json.loads(outgoing.headers["X-Bkapi-Authorization"]),
                    {"bk_app_code": "test-app", "bk_app_secret": "test-secret", "bk_username": "operator"},
                )
                payload = outgoing.body.decode("utf-8") if isinstance(outgoing.body, bytes) else (outgoing.body or "")
                combined = f"{outgoing.url} {payload}"
                self.assertNotIn("tenant-a-token", combined)
                self.assertNotIn("operator=web-user", combined)
                self.assertNotIn('"operator": "web-user"', combined)

"""Tests for the Celery-based BKRepo log extraction flow."""

from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.log_extract import constants, exceptions
from apps.log_extract.fileserver import FileServer
from apps.log_extract.handlers.explorer import ExplorerHandler
from apps.log_extract.models import ExtractLink, Tasks
from apps.log_extract.tasks.extract import LogExtractUtils


@override_settings(ENABLE_MULTI_TENANT_MODE=True, BK_APP_TENANT_ID="system")
class TestPlatformJobAuthentication(SimpleTestCase):
    @patch("apps.log_extract.fileserver.JobApi.fast_transfer_file")
    def test_file_distribution_uses_application_credentials(self, fast_transfer_file):
        fast_transfer_file.return_value = {"result": True, "data": {"job_instance_id": 1}}

        FileServer.file_distribution([], "/logs", [], 42, "operator", "account", "task")

        params = fast_transfer_file.call_args.args[0]
        self.assertTrue(params["no_request"])
        self.assertEqual(params["bk_username"], "operator")
        self.assertEqual(params["bk_scope_type"], "tenant_set")
        self.assertFalse(fast_transfer_file.call_args.kwargs["request_cookies"])

        with override_settings(ENABLE_MULTI_TENANT_MODE=False):
            FileServer.file_distribution([], "/logs", [], 42, "operator", "account", "task")

        params = fast_transfer_file.call_args.args[0]
        self.assertTrue(params["no_request"])
        self.assertEqual(params["bk_username"], "operator")
        self.assertEqual(params["bk_biz_id"], 42)
        self.assertNotIn("bk_scope_type", params)
        self.assertFalse(fast_transfer_file.call_args.kwargs["request_cookies"])

    @patch("apps.log_extract.fileserver.JobApi.get_job_instance_status")
    def test_task_query_uses_application_credentials_for_platform_scope(self, get_job_instance_status):
        FileServer.query_task_result(1, "operator", 42, is_platform=True)

        params = get_job_instance_status.call_args.kwargs["params"]
        self.assertTrue(params["no_request"])
        self.assertEqual(params["bk_username"], "operator")
        self.assertEqual(get_job_instance_status.call_args.kwargs["bk_tenant_id"], "system")
        self.assertFalse(get_job_instance_status.call_args.kwargs["request_cookies"])

        FileServer.query_task_result(1, "operator", 42)

        params = get_job_instance_status.call_args.kwargs["params"]
        self.assertTrue(params["no_request"])
        self.assertEqual(params["bk_username"], "operator")
        self.assertEqual(params["bk_biz_id"], 42)
        self.assertNotIn("bk_tenant_id", get_job_instance_status.call_args.kwargs)
        self.assertFalse(get_job_instance_status.call_args.kwargs["request_cookies"])

    @patch("apps.log_extract.fileserver.JobApi.batch_get_job_instance_ip_log")
    def test_get_host_list_log_uses_operator_credentials_when_provided(self, batch_get_job_instance_ip_log):
        FileServer.get_host_list_log(
            [{"ip": "127.0.0.1", "bk_cloud_id": 0, "bk_host_id": 100}], 1, 2, 42, operator="operator"
        )

        params = batch_get_job_instance_ip_log.call_args.kwargs["params"]
        self.assertTrue(params["no_request"])
        self.assertEqual(params["bk_username"], "operator")
        self.assertEqual(params["bk_biz_id"], 42)
        self.assertEqual(params["host_id_list"], [100])
        self.assertFalse(batch_get_job_instance_ip_log.call_args.kwargs["request_cookies"])

        FileServer.get_host_list_log([{"ip": "127.0.0.1", "bk_cloud_id": 0, "bk_host_id": 100}], 1, 2, 42)

        params = batch_get_job_instance_ip_log.call_args.kwargs["params"]
        self.assertNotIn("no_request", params)
        self.assertNotIn("bk_username", params)


class TestBKRepoTransitServerAccount(TestCase):
    def setUp(self):
        self.link = ExtractLink.objects.create(
            name="bkrepo",
            link_type=constants.ExtractLinkType.BK_REPO.value,
            operator="admin",
            op_bk_biz_id=1,
        )
        self.task = Tasks.objects.create(
            bk_biz_id=1,
            ip_list=["1:127.0.0.1:100"],
            file_path=[r"c:\logs\app.log"],
            expiration_date=timezone.now(),
            link_id=self.link.link_id,
        )
        self.extract = LogExtractUtils(
            task_id=self.task.task_id,
            operator="admin",
            bk_biz_id=1,
            ip_list=[{"ip": "127.0.0.1", "bk_cloud_id": 1, "bk_host_id": 100}],
            file_path=[r"c:\logs\app.log"],
            filter_type="",
            filter_content={},
            account="system",
            os_type=constants.WINDOWS,
            username="admin",
        )
        self.extract.distribution_source_file_list = [
            {
                "account": {"alias": "system"},
                "server": {"ip_list": self.extract.ip_list},
                "file_list": [r"c:\tmp\bk_log_extract\packed.tgz"],
            }
        ]
        self.transit_server = SimpleNamespace(
            ip="127.0.0.2",
            bk_cloud_id=0,
            bk_host_id=200,
            target_dir="/data/bklog",
        )

    @patch("apps.log_extract.tasks.extract.FileServer.file_distribution")
    @patch.object(LogExtractUtils, "_get_transit_server")
    def test_distribution_separates_source_and_transit_accounts(self, get_transit_server, file_distribution):
        get_transit_server.return_value = (
            [self.transit_server],
            "/data/bk_log_extract/distribution_packing/",
            "/data/bklog/bk_log_extract/distribution/task/",
        )
        file_distribution.return_value = {"job_instance_id": 123}

        self.extract._distribution()

        self.assertEqual(file_distribution.call_args.kwargs["account"], constants.ACCOUNT["linux"])
        self.assertEqual(
            file_distribution.call_args.kwargs["file_source_list"][0]["account"]["alias"],
            "system",
        )

    @patch("apps.log_extract.tasks.extract.FileServer.execute_script")
    @patch("apps.log_extract.tasks.extract.FileServer.get_script_info")
    def test_cos_pack_runs_on_transit_server_with_linux_account(self, get_script_info, execute_script):
        self.extract.distribution_ip = [self.transit_server]
        self.extract.transit_server_file_path = ["/data/bklog/bk_log_extract/distribution/task/"]
        get_script_info.return_value = {"content": "script", "script_params": "params"}
        execute_script.return_value = {"job_instance_id": 456}

        self.extract._cos_upload()

        self.assertEqual(execute_script.call_args.kwargs["account"], constants.ACCOUNT["linux"])
        self.assertEqual(self.extract.account, "system")


class TestExplorerGetSuccessStep(SimpleTestCase):
    def test_get_success_step_returns_step_when_status_is_success(self):
        step = {
            "step_instance_id": 101,
            "status": constants.JOB_SUCCESS_STATUS,
            "step_ip_result_list": [{"ip": "127.0.0.1", "status": 9}],
        }
        result = ExplorerHandler.get_success_step({"step_instance_list": [step]})
        self.assertEqual(result, step)

    def test_get_success_step_raises_explorer_exception_with_ip_status_and_error_code(self):
        query_result = {
            "step_instance_list": [
                {
                    "step_instance_id": 102,
                    "status": 4,
                    "step_ip_result_list": [
                        {"ip": "127.0.0.1", "bk_host_id": 1001, "status": 310, "error_code": 117},
                        {"ip": "127.0.0.2", "bk_host_id": 1002, "status": 11, "error_code": 0},
                    ],
                }
            ]
        }
        with self.assertRaises(exceptions.ExplorerException) as ctx:
            ExplorerHandler.get_success_step(query_result)
        self.assertEqual(ctx.exception.message, "文件预览异常(127.0.0.1:310(error_code=117),127.0.0.2:11)")

    def test_get_success_step_falls_back_to_step_status_when_ip_result_missing(self):
        for step in (
            {"step_instance_id": 103, "status": 4},
            {"step_instance_id": 104, "status": 4, "step_ip_result_list": []},
            {"step_instance_id": 105, "status": 4, "step_ip_result_list": None},
        ):
            with self.subTest(step_instance_id=step["step_instance_id"]):
                with self.assertRaises(exceptions.ExplorerException) as ctx:
                    ExplorerHandler.get_success_step({"step_instance_list": [step]})
                self.assertEqual(ctx.exception.message, "文件预览异常(4)")

    def test_get_success_step_uses_host_id_or_status_when_ip_missing(self):
        query_result = {
            "step_instance_list": [
                {
                    "step_instance_id": 106,
                    "status": 4,
                    "step_ip_result_list": [
                        {"bk_host_id": 1001, "status": 310},
                        {"status": 311},
                    ],
                }
            ]
        }
        with self.assertRaises(exceptions.ExplorerException) as ctx:
            ExplorerHandler.get_success_step(query_result)
        self.assertEqual(ctx.exception.message, "文件预览异常(1001:310,311)")

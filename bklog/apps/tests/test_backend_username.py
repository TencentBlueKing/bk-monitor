from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from apps.api.modules.utils import update_bkdata_auth_info
from apps.utils import local


@override_settings(ENABLE_MULTI_TENANT_MODE=False, BK_ADMIN_USERNAME=" service-login ")
class BackendUsernameTest(SimpleTestCase):
    def setUp(self):
        local._single_tenant_admin_username.cache_clear()
        self.addCleanup(local._single_tenant_admin_username.cache_clear)

    @patch.object(local.BKLoginApi, "batch_lookup_virtual_user", return_value=[{"bk_username": "virtual-id"}])
    def test_background_identity(self, lookup):
        self.assertEqual(local.get_backend_username(bk_tenant_id="system"), "virtual-id")
        with override_settings(FEATURE_TOGGLE={}):
            params = update_bkdata_auth_info({})
        self.assertEqual(params["bk_username"], "virtual-id")
        self.assertEqual(params["operator"], "virtual-id")
        lookup.assert_called_once_with(
            {
                "lookup_field": "login_name",
                "lookups": "service-login",
            },
            bk_tenant_id="default",
        )

    @patch.object(local.BKLoginApi, "batch_lookup_virtual_user")
    def test_fallback_and_token(self, lookup):
        for login in (None, "", "  "):
            with override_settings(BK_ADMIN_USERNAME=login):
                self.assertEqual(local.get_backend_username(), "admin")
        with override_settings(FEATURE_TOGGLE={"bkdata_token_auth": "on"}, BKDATA_DATA_TOKEN="test-token"):
            params = update_bkdata_auth_info({"operator": "request-user"})
        self.assertEqual(params["operator"], "request-user")
        self.assertNotIn("bk_username", params)
        lookup.assert_not_called()

    @patch.object(local.BKLoginApi, "batch_lookup_virtual_user", side_effect=[[], [{"bk_username": "recovered"}]])
    def test_failed_lookup_is_retried(self, lookup):
        with self.assertRaises(local.BaseException):
            local.get_backend_username()
        self.assertEqual(local.get_backend_username(), "recovered")

    def test_lookup_sends_default_tenant_header_and_preserves_request_user(self):
        import json
        from unittest.mock import Mock

        from apps.api.base import get_request_api_headers

        response = Mock(status_code=200)
        response.json.return_value = {"code": 0, "result": True, "data": [{"bk_username": "virtual-id"}]}
        with (
            patch("requests.sessions.Session.request", return_value=response) as send,
            patch.object(local.sys, "argv", ["celery"]),
            patch("apps.api.base.get_request_username", side_effect=AssertionError("unexpected user lookup")),
        ):
            self.assertEqual(local.get_backend_username(bk_tenant_id="system"), "virtual-id")
            resource = local.BKLoginApi.batch_lookup_virtual_user
            self.assertEqual(resource.headers["X-Bk-Tenant-Id"], "default")
            self.assertEqual(
                json.loads(resource.headers["X-Bkapi-Authorization"]),
                {"bk_app_code": settings.APP_CODE, "bk_app_secret": settings.SECRET_KEY},
            )
            self.assertIn("/api/v3/open/tenant/virtual-users/-/lookup/", send.call_args.kwargs["url"])
            self.assertEqual(send.call_args.kwargs["params"]["lookups"], "service-login")
            self.assertNotIn("bk_username", send.call_args.kwargs["params"])
            headers = get_request_api_headers({"bk_username": "request-user"}, use_implicit_user_auth=False)
            self.assertEqual(json.loads(headers)["bk_username"], "request-user")
            send.assert_called_once()

    @override_settings(ENABLE_MULTI_TENANT_MODE=True, BK_ADMIN_USERNAME=None)
    @patch.object(local.BKLoginApi, "batch_lookup_virtual_user")
    def test_multi_tenant_refreshes_admin_on_each_request(self, lookup):
        lookup.side_effect = [[{"bk_username": "before"}], [{"bk_username": "after"}]]
        self.assertEqual(local.get_backend_username(bk_tenant_id="tenant-a"), "before")
        self.assertEqual(local.get_backend_username(bk_tenant_id="tenant-a"), "after")
        self.assertEqual(lookup.call_count, 2)
        self.assertEqual(lookup.call_args.args[0]["lookups"], "bk_admin")
        self.assertEqual(lookup.call_args.kwargs["bk_tenant_id"], "tenant-a")

    @patch.object(local.BKLoginApi, "batch_lookup_virtual_user", return_value=[{"bk_username": "virtual-id"}])
    def test_etl_uses_request_user_then_background_identity(self, lookup):
        from unittest.mock import Mock
        from apps.log_databus.handlers.etl import bkbase

        with (
            patch.object(bkbase.BkDataDatabusApi, "delete_tasks") as stop,
            patch.object(bkbase.BkDataDatabusApi, "post_tasks") as start,
            patch.object(local.sys, "argv", ["celery"]),
            patch.object(local, "get_request", return_value=Mock(user=Mock(username="request-user"))) as request,
        ):
            bkbase.BKBaseEtlHandler.start_bkdata_clean("sample")
            self.assertEqual(start.call_args.kwargs["params"]["bk_username"], "request-user")
            lookup.assert_not_called()
            request.return_value = None
            bkbase.BKBaseEtlHandler.restart_bkdata_clean("sample")
            self.assertEqual(stop.call_args.kwargs["params"]["bk_username"], "virtual-id")
            self.assertEqual(start.call_args.kwargs["params"]["bk_username"], "virtual-id")
            with override_settings(BK_ADMIN_USERNAME=" "):
                bkbase.BKBaseEtlHandler.start_bkdata_clean("sample")
                self.assertEqual(start.call_args.kwargs["params"]["bk_username"], "admin")
            lookup.assert_called_once()

    @patch.object(local.BKLoginApi, "batch_lookup_virtual_user", return_value=[{"bk_username": "virtual-id"}])
    def test_route_checker_sends_resolved_operator(self, lookup):
        from unittest.mock import Mock
        from apps.log_databus.handlers.check_collector.checker import route_checker

        checker = route_checker.RouteChecker(1, Mock())
        with (
            patch.object(route_checker.GseApi, "query_route", return_value=[]) as route,
            patch.object(route_checker.GseApi, "query_stream_to", return_value=[]) as stream,
        ):
            checker.query_route()
            checker.query_stream_to({"stream_to": {"stream_to_id": 1}})
        for call in (route, stream):
            self.assertEqual(call.call_args.args[0]["operation"]["operator_name"], "virtual-id")
        lookup.assert_called_once()

    @patch.object(local.BKLoginApi, "batch_lookup_virtual_user", return_value=[{"bk_username": "virtual-id"}])
    def test_agent_checker_job_identity(self, lookup):
        from unittest.mock import Mock
        from apps.log_databus.handlers.check_collector.checker import agent_checker

        checker = agent_checker.AgentChecker(1, {}, 1, "", "", Mock())
        with (
            patch.object(agent_checker.JobHelper, "execute_script", return_value={"job_instance_id": 1}) as execute,
            patch.object(agent_checker.JobApi, "get_job_instance_status", return_value={"finished": True}) as status,
            patch.object(agent_checker.time, "sleep"),
        ):
            checker.execute_script()
            checker.get_job_ip_status()
        self.assertEqual(execute.call_args.kwargs["bk_username"], "virtual-id")
        self.assertEqual(status.call_args.kwargs["params"]["bk_username"], "virtual-id")
        lookup.assert_called_once()

    @patch.object(local.BKLoginApi, "batch_lookup_virtual_user", return_value=[{"bk_username": "iam-user"}])
    def test_iam_model_and_worker_fallback(self, lookup):
        from apps.iam.backends.v4.model_migrator import V4ModelMigrator
        from apps.iam.handlers.permission import Permission

        with (
            patch.object(Permission, "get_iam_client"),
            patch("apps.iam.handlers.permission.get_request", return_value=None),
            patch("apps.iam.handlers.permission.get_local_username", return_value=None),
            patch.object(local, "get_request", return_value=None),
            patch.object(local.sys, "argv", ["celery"]),
        ):
            for login, expected in [(None, "admin"), ("", "admin"), ("  ", "admin"), ("iam-login", "iam-user")]:
                with self.subTest(login=login), override_settings(BK_ADMIN_USERNAME=login):
                    self.assertEqual(V4ModelMigrator.from_settings(bk_tenant_id="default").client.username, expected)
                    self.assertEqual(Permission().username, expected)
            explicit = V4ModelMigrator.from_settings(bk_tenant_id="default", username="caller")
            self.assertEqual(explicit.client.username, "caller")
            with patch.object(local.sys, "argv", ["web"]):
                self.assertEqual(Permission().username, "")
        lookup.assert_called_once()

    @patch.object(local.BKLoginApi, "batch_lookup_virtual_user", return_value=[{"bk_username": "probe-user"}])
    def test_paas_health_probe_resolves_identity_per_call(self, lookup):
        from unittest.mock import Mock

        from home_application.utils.third_party import THIRD_PARTY_CHECK_API, ThirdParty

        send = Mock()
        probe = {"method": send, "kwargs": {"bk_username": "admin"}}
        with (
            patch.dict(THIRD_PARTY_CHECK_API, paas=probe),
            patch("home_application.utils.third_party.activate_request"),
        ):
            self.assertTrue(ThirdParty.call_api("paas")["status"])
            send.assert_called_with({"bk_username": "probe-user"})
            with override_settings(BK_ADMIN_USERNAME=None):
                self.assertTrue(ThirdParty.call_api("paas")["status"])
                send.assert_called_with({"bk_username": "admin"})
        lookup.assert_called_once()

    @patch.object(local.BKLoginApi, "batch_lookup_virtual_user", return_value=[{"bk_username": "virtual-id"}])
    def test_worker_request_and_task_identities(self, lookup):
        from apps.iam.handlers.permission import Permission
        from apps.utils.thread import generate_request

        with patch.object(Permission, "get_iam_client"), patch.object(local, "_local", local.local()):
            for argv, legacy in ((["manage.py", "celery", "worker"], "admin"), (["/venv/bin/celery", "worker"], "")):
                for login in (None, "", "  ", "service-login"):
                    configured = bool(login and login.strip())
                    with (
                        self.subTest(argv=argv, login=login),
                        patch.object(local.sys, "argv", argv),
                        override_settings(BK_ADMIN_USERNAME=login),
                    ):
                        local.del_local_param("request")
                        self.assertEqual(Permission().username, "virtual-id" if configured else legacy)
                        local.set_request_username("task-user")
                        self.assertEqual(Permission().username, "task-user")
                        self.assertEqual(local.get_request_username(use_backend=True), "task-user")
                        self.assertEqual(Permission(username="caller").username, "caller")
                        local.activate_request(generate_request("request-user"))
                        self.assertEqual(Permission().username, "task-user")
                        self.assertEqual(local.get_request_username(use_backend=True), "task-user")
                        local.del_local_param("request.username")
                        local.activate_request(generate_request())
                        self.assertEqual(Permission().username, "virtual-id" if configured else "")
                        local.activate_request(generate_request("request-user"))
                        self.assertEqual(Permission().username, "request-user")
            with patch.object(local.sys, "argv", ["gunicorn"]):
                local.activate_request(generate_request())
                self.assertEqual(Permission().username, "")
        lookup.assert_called_once()

    def test_pipeline_username_scope(self):
        from unittest.mock import Mock

        from apps.utils.pipline import BaseService

        service, data = Mock(), Mock()
        inputs = {"username": "task-user"}
        data.get_one_of_inputs.side_effect = inputs.get
        observed = []

        def record_username(*args):
            observed.append(local.get_local_param("request.username"))
            return True

        service._execute.side_effect = service._schedule.side_effect = record_username
        with patch.object(local, "_local", local.local()):
            BaseService.execute(service, data, None)
            self.assertEqual(local.get_local_param("request.username", ""), "")
            inputs.clear()
            BaseService.execute(service, data, None)
            inputs["username"] = "poll-user"
            local.set_request_username("outer-user")
            BaseService.schedule(service, data, None)
            self.assertEqual(local.get_local_param("request.username"), "outer-user")
            service._execute.side_effect = ValueError("failed")
            with self.assertRaisesRegex(Exception, "failed"):
                BaseService.execute(service, data, None, is_raise_exception=True)
            self.assertEqual(local.get_local_param("request.username"), "outer-user")
        self.assertEqual(observed, ["task-user", None, "poll-user"])

    @override_settings(RUN_VER="open", IS_K8S_DEPLOY_MODE=True, MENUS=[], FEATURE_TOGGLE={})
    def test_k8s_startup_scopes_probe_request(self):
        from apps.api import BKPAASApi
        from apps.log_search.apps import ApiConfig
        from apps.utils.thread import generate_request

        with patch.object(BKPAASApi, "uni_apps_query_by_id", return_value=[{"id": "app"}]) as probe:
            previous = local.get_request(peaceful=True)
            ApiConfig.check_feature(None)
            self.assertIs(local.get_request(peaceful=True), previous)
            self.assertEqual(probe.call_count, 2)
            self.assertEqual(settings.FEATURE_TOGGLE["scenario_bkdata"], "on")

            outer = generate_request()
            with local.temporary_request(outer):
                request_id = outer.request_id
                probe.side_effect = TimeoutError()
                ApiConfig.check_feature(None)
                self.assertIs(local.get_request(), outer)
                self.assertEqual(outer.request_id, request_id)
                self.assertEqual(settings.FEATURE_TOGGLE["scenario_bkdata"], "off")

    @override_settings(
        RUN_VER="open",
        IS_K8S_DEPLOY_MODE=False,
        ESB_DISABLED=True,
        BK_API_URL_TMPL="https://{api_name}.gateway.example.test/custom/",
        ENVIRONMENT="stag",
        BK_ADMIN_USERNAME=None,
        MENUS=[],
        FEATURE_TOGGLE={},
    )
    def test_binary_startup_without_esb_probes_paas_gateway(self):
        from unittest.mock import Mock

        from apps.api.modules.bk_paas import _BKPAASApi
        from apps.log_search.apps import ApiConfig

        client = _BKPAASApi()
        client.uni_apps_query_by_id.cache_time = 0
        response = Mock(status_code=200)
        response.json.side_effect = [{"result": True, "data": [{"id": "app"}]}, {"result": True, "data": []}]
        with (
            patch("apps.log_search.apps.get_client_by_user", create=True) as legacy,
            patch("apps.api.BKPAASApi", client),
            patch("requests.sessions.Session.request", return_value=response) as send,
        ):
            ApiConfig.check_feature(None)
            legacy.assert_not_called()
            url = "https://bkpaas3.gateway.example.test/custom/stag/system/uni_applications/query/by_id/"
            self.assertEqual([call.kwargs["url"] for call in send.call_args_list], [url, url])
            self.assertEqual(settings.FEATURE_TOGGLE["monitor_report"], "on")
            self.assertEqual(settings.FEATURE_TOGGLE["scenario_bkdata"], "off")

    @override_settings(
        RUN_VER="open", IS_K8S_DEPLOY_MODE=False, ESB_DISABLED=False, MENUS=[{"id": "monitor"}], FEATURE_TOGGLE={}
    )
    def test_startup_can_continue_without_paas_discovery(self):
        from apps.exceptions import ApiResultError
        from apps.log_search.apps import ApiConfig

        with (
            patch("apps.log_search.apps.get_client_by_user", create=True) as client,
            patch.object(local.BKLoginApi, "batch_lookup_virtual_user", side_effect=ApiResultError("lookup failed")),
        ):
            ApiConfig.check_feature(None)
            client.assert_not_called()
            self.assertEqual(settings.MENUS[0]["feature"], "off")
            self.assertEqual(settings.FEATURE_TOGGLE["scenario_bkdata"], "off")
            with override_settings(BK_ADMIN_USERNAME=None):
                client.return_value.bk_paas.get_app_info.return_value = {
                    "result": True,
                    "data": [{"bk_app_code": settings.SAAS_MONITOR}],
                }
                ApiConfig.check_feature(None)
                client.assert_called_once_with(user_or_username=settings.SYSTEM_USE_API_ACCOUNT)
                self.assertEqual(settings.MENUS[0]["feature"], "on")

    def test_health_probe_requires_a_response_from_the_target(self):
        from unittest.mock import Mock

        from apps.exceptions import ApiResultError
        from home_application.utils.third_party import THIRD_PARTY_CHECK_API, ThirdParty

        target = Mock(side_effect=ApiResultError("target returned a business error"))
        with (
            patch.dict(THIRD_PARTY_CHECK_API, paas={"method": target, "kwargs": {"bk_username": "admin"}}),
            patch("home_application.utils.third_party.activate_request"),
            patch.object(local.BKLoginApi, "batch_lookup_virtual_user", side_effect=ApiResultError("lookup failed")),
        ):
            self.assertFalse(ThirdParty.call_api("paas")["status"])
            target.assert_not_called()
            with override_settings(BK_ADMIN_USERNAME=None):
                self.assertTrue(ThirdParty.call_api("paas")["status"])
                target.assert_called_once_with({"bk_username": "admin"})

    def test_reused_worker_keeps_task_audit_and_gateway_identity_together(self):
        import json
        from unittest.mock import Mock

        from django.db import models

        from apps.api import JobApi
        from apps.api.base import get_request_api_headers
        from apps.iam.handlers.permission import Permission
        from apps.log_commons.job import JobHelper
        from apps.log_extract.models import Tasks
        from apps.utils.pipline import BaseService
        from apps.utils.thread import generate_request

        data, service = Mock(), Mock()
        inputs = {"username": "first-user"}
        data.get_one_of_inputs.side_effect = inputs.get

        def send_job(params, **kwargs):
            self.assertEqual(params["bk_username"], "job-operator")
            self.assertEqual(local.get_request().user.username, "job-operator")
            return True

        def execute(*args):
            return JobHelper.execute_script("test", {}, 1, "job-operator", "test", "test")

        def poll(*args):
            record = Tasks(updated_by="previous-editor")
            record._state.adding = False
            with patch.object(models.Model, "save"):
                record.save()
            gateway_username = json.loads(get_request_api_headers({}))["bk_username"]
            return Permission().username, gateway_username, record.updated_by

        service._execute.side_effect = execute
        service._schedule.side_effect = poll
        with (
            patch.object(local.sys, "argv", ["manage.py", "celery", "worker"]),
            patch.object(Permission, "get_iam_client"),
            patch.object(JobApi, "fast_execute_script", side_effect=send_job),
            patch.object(local.BKLoginApi, "batch_lookup_virtual_user", return_value=[{"bk_username": "system-user"}]),
        ):
            for login in (None, "service-login"):
                for outer_username in (None, "outer-user"):
                    with (
                        self.subTest(login=login, outer_username=outer_username),
                        override_settings(BK_ADMIN_USERNAME=login),
                        patch.object(local, "_local", local.local()),
                    ):
                        outer = None
                        if outer_username:
                            outer = local.activate_request(generate_request(outer_username), request_id="outer-id")
                        inputs["username"] = "first-user"
                        self.assertTrue(BaseService.execute(service, data, None))
                        self.assertIs(local.get_request(peaceful=True), outer)
                        if outer:
                            self.assertEqual(outer.request_id, "outer-id")
                        inputs["username"] = "second-user"
                        self.assertEqual(BaseService.schedule(service, data, None), ("second-user",) * 3)
                        inputs.clear()
                        fallback = outer_username or ("system-user" if login else "admin")
                        self.assertEqual(
                            BaseService.schedule(service, data, None),
                            (fallback, fallback, outer_username or "previous-editor"),
                        )

    def test_extract_and_job_restore_requests_on_error(self):
        from apps.api import JobApi
        from apps.log_commons.job import JobHelper
        from apps.log_extract.tasks.extract import LogExtractUtils, log_extract_task

        def failed_job(*args, **kwargs):
            self.assertEqual(local.get_request().user.username, "operator")
            raise RuntimeError("job failed")

        def extract():
            request = local.get_request()
            self.assertEqual(request.user.username, "extract-user")
            try:
                JobHelper.execute_script("test", {}, 1, "operator", "test", "test")
            finally:
                self.assertIs(local.get_request(), request)

        with (
            patch.object(local, "_local", local.local()),
            patch.object(LogExtractUtils, "extract", side_effect=extract),
            patch.object(JobApi, "fast_execute_script", side_effect=failed_job),
        ):
            with self.assertRaisesRegex(RuntimeError, "job failed"):
                log_extract_task.run(1, "operator", 1, [], [], "", "", "test", "linux", "extract-user")
            self.assertIsNone(local.get_request(peaceful=True))

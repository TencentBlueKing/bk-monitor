import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

from django.test import RequestFactory, SimpleTestCase, override_settings

from apps.api.modules.bk_login import _BKLoginApi
from apps.api.modules.bk_node import _BKNodeApi
from apps.api.modules.bkdata_query import _BkDataQueryApi
from apps.api.modules.cc import _CCApi
from apps.api.modules.cmsi import _CmsiApi
from apps.api.modules.gse import _GseApi
from apps.api.modules.job import _JobApi
from apps.api.modules.monitor import _MonitorApi
from apps.api.modules.transfer import _TransferApi
from apps.exceptions import ApiRequestError
from apps.feature_toggle.plugins.base import get_feature_toggle
from apps.log_commons import views
from apps.log_databus.tasks.itsm import failed_ticket_clean


@override_settings(
    ESB_DISABLED=True,
    ENABLE_MULTI_TENANT_MODE=False,
    PAAS_API_HOST="https://gateway.example.com",
    BK_API_URL_TMPL="https://{api_name}.example.test/custom",
)
class EsbDisabledTest(SimpleTestCase):
    def setUp(self):
        self.users = _BKLoginApi()
        self.account = {"bk_username": "tenant-user-id", "login_name": "alice", "display_name": "Alice"}
        self.request = RequestFactory()

    def test_gateway_business_error_is_reported(self):
        response = self.users.user_departments.after_request({"code": 1, "result": True, "data": None})
        self.assertFalse(response["result"])

    def test_old_selector_preserves_saved_tenant_user_id(self):
        self.users.lookup_users = Mock(return_value=[self.account])
        with patch.object(views, "BKLoginApi", self.users):
            response = views.list_users(self.request.get("/", {"exact_lookups": "tenant-user-id", "callback": "cb"}))
        data = json.loads(response.content.decode().removeprefix("cb(").removesuffix(")"))["data"]
        self.assertEqual(
            data, {"count": 1, "results": [{"username": "tenant-user-id", "display_name": "Alice", "logo": ""}]}
        )
        self.users.lookup_users.assert_called_once_with({"lookup_field": "bk_username", "lookups": "tenant-user-id"})

    def test_selector_search_pages_tenant_openapi_then_paginates_matches(self):
        other = {"bk_username": "other", "login_name": "other", "display_name": "Other"}
        self.users.list_users = Mock(
            side_effect=[
                {"count": 1001, "results": [self.account] + [other] * 999},
                {"count": 1001, "results": [{**self.account, "bk_username": "second-id"}]},
            ]
        )
        with patch.object(views, "BKLoginApi", self.users):
            response = views.list_users(self.request.get("/", {"fuzzy_lookups": "ALI", "page": 2, "page_size": 1}))
        self.assertEqual(
            json.loads(response.content)["data"],
            {"count": 2, "results": [{"username": "second-id", "display_name": "Alice", "logo": ""}]},
        )
        self.assertEqual(
            [c.args[0] for c in self.users.list_users.call_args_list], [{"page": n, "page_size": 1000} for n in (1, 2)]
        )

    def test_gateway_profile_and_department_use_saved_id(self):
        self.users.user_detail = Mock(return_value={**self.account, "time_zone": "UTC"})
        result = self.users.get_user({"username": "tenant-user-id"})
        self.assertEqual(
            (result["username"], result["chname"], result["time_zone"]), ("tenant-user-id", "Alice", "UTC")
        )
        self.users.user_detail.assert_called_once_with({"user_id": "tenant-user-id"})
        self.users.user_departments = Mock(return_value=[{"name": "Team", "ancestors": [{"name": "Org"}]}])
        result = self.users.list_department_profiles({"id": "tenant-user-id", "with_family": True})
        self.users.user_departments.assert_called_once_with({"user_id": "tenant-user-id", "with_ancestors": "true"})
        self.assertEqual(result[0]["family"], [{"name": "Org"}])

    @override_settings(
        FRONTEND_REPORT_DATA_ID=1,
        FRONTEND_REPORT_DATA_TOKEN="fixture",
        FRONTEND_REPORT_DATA_URL="https://events.example.com",
    )
    def test_report_is_sent_with_missing_department_or_api_error(self):
        for username, departments, dims in [
            ("alice", [{"family": [{"name": "Org"}], "name": "Team"}], ["Org", "Team", "", "", ""]),
            ("alice", [], [""] * 5),
            ("alice", ApiRequestError("offline", "request"), []),
            ("", [], []),
        ]:
            with self.subTest(username=username, dims=dims):
                reporter = views.FrontendEventViewSet()
                reporter.params_valid = Mock(
                    return_value={"dimensions": {"user_name": username}, "event_name": "view", "event_content": ""}
                )
                with (
                    patch.object(views.BKLoginApi, "list_department_profiles") as lookup,
                    patch.object(views.requests, "post") as post,
                ):
                    if isinstance(departments, Exception):
                        lookup.side_effect = departments
                    else:
                        lookup.return_value = departments
                    reporter.report(self.request.post("/"))
                    actual = post.call_args.kwargs["json"]["data"][0]["dimension"]
                    self.assertEqual([actual[k] for k in sorted(actual) if k.startswith("department_")], dims)
                    self.assertEqual(lookup.call_count, int(bool(username)))

    def test_collection_diagnostics_and_itsm(self):
        gse = _GseApi()
        root = "https://bk-gse.example.test/custom/prod/api/v2/data/"
        self.assertEqual(gse.query_route.url, root + "query_route")
        self.assertEqual(gse.query_stream_to.url, root + "query_streamto")
        with patch("apps.log_databus.tasks.itsm.ItsmHandler") as handler:
            failed_ticket_clean()
            handler.assert_not_called()
        self.assertEqual(get_feature_toggle("collect_itsm")().set_status({"status": "on"})["status"], "off")

    @override_settings(USE_APIGW=True)
    def test_system_clients_use_their_gateway(self):
        for client, name in [
            (_CCApi().get_app_list, "bk-cmdb"),
            (_JobApi().fast_execute_script, "bk-job"),
            (_CmsiApi().send_mail, "bk-cmsi"),
            (_BKNodeApi().create_subscription, "bk-nodeman"),
            (_BkDataQueryApi().query, "bk-base"),
            (_MonitorApi().search_alarm_strategy_v3, "bk-monitor"),
            (_TransferApi().get_data_id, "bk-monitor"),
        ]:
            with self.subTest(client=client.description):
                self.assertIn(f"/api/{name}/", client.url)


class LoginSettingsCompatibilityTest(SimpleTestCase):
    @override_settings(BK_API_URL_TMPL="https://gateway.example.test/api/{api_name}")
    def test_paas_gateway_routes(self):
        from apps.api.modules.bk_paas import _BKPAASApi
        from config.domains import BK_PAAS_APIGATEWAY_ROOT, BK_PAAS_V3_APIGATEWAY_ROOT

        for multi in (False, True):
            for disabled in (False, True):
                for stage in ("dev", "stag", "prod"):
                    with (
                        self.subTest(multi=multi, disabled=disabled, stage=stage),
                        override_settings(ENABLE_MULTI_TENANT_MODE=multi, ESB_DISABLED=disabled, ENVIRONMENT=stage),
                    ):
                        client = _BKPAASApi()
                        if disabled:
                            root = f"https://gateway.example.test/api/bkpaas3/{stage}/"
                        else:
                            root = BK_PAAS_V3_APIGATEWAY_ROOT
                            self.assertEqual(client.get_app_info.url, BK_PAAS_APIGATEWAY_ROOT + "get_app_info/")
                        self.assertEqual(client.get_minimal_app_list.url, root + "bkapps/applications/lists/minimal/")
                        self.assertEqual(client.uni_apps_query_by_id.url, root + "system/uni_applications/query/by_id/")

    def test_gse_keeps_esb_routes_when_switch_is_unset(self):
        from config.domains import GSE_APIGATEWAY_ROOT_V2

        for multi in (False, True):
            with self.subTest(multi=multi), override_settings(ENABLE_MULTI_TENANT_MODE=multi, ESB_DISABLED=False):
                client = _GseApi()
                self.assertEqual(client.query_route.url, GSE_APIGATEWAY_ROOT_V2 + "config_query_route")
                self.assertEqual(client.query_stream_to.url, GSE_APIGATEWAY_ROOT_V2 + "config_query_streamto")

    @override_settings(
        PAAS_API_HOST="https://paas.example.test",
        BK_API_URL_TMPL="https://{api_name}.example.test/custom",
    )
    def test_user_management_gateway_addresses(self):
        for multi in (False, True):
            for disabled in (False, True):
                with (
                    self.subTest(multi=multi, disabled=disabled),
                    override_settings(ENABLE_MULTI_TENANT_MODE=multi, ESB_DISABLED=disabled),
                ):
                    client = _BKLoginApi()
                    root = (
                        "https://bk-user.example.test/custom" if disabled else "https://paas.example.test/api/bk-user"
                    )
                    open_api = root + "/prod/api/v3/open/"
                    self.assertEqual(client.batch_lookup_virtual_user.url, open_api + "tenant/virtual-users/-/lookup/")
                    if multi:
                        self.assertEqual(client.list_tenant.url, open_api + "tenants/")
                    if disabled:
                        users = open_api + "tenant/users/"
                        self.assertEqual(client.list_users.url, users)
                        self.assertEqual(client.lookup_users.url, users + "-/lookup/")
                        self.assertEqual(client.user_detail.url, users + "{user_id}/")
                        self.assertEqual(client.user_departments.url, users + "{user_id}/departments/")

    def test_login_strategy_and_final_gateway_template(self):
        # 设置在 Django 启动时解析，子进程避免复用当前测试进程已加载的配置。
        app_root = Path(__file__).resolve().parents[2]
        env = {
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "settings",
            "BK_API_URL_TMPL": "https://chart.example.test/{api_name}/",
        }
        script = """
import json
from unittest.mock import patch
from django.conf import settings
template = settings.BK_API_URL_TMPL
if settings.ESB_DISABLED:
    from blueapps.account.apps import AccountConfig
    with patch("blueapps.account.apps.cache") as cache, patch("blueapps.utils.get_client_by_user") as client:
        AccountConfig.get_api_public_key()
        cache.get.assert_not_called()
        client.assert_not_called()
from blueapps.account.components.bk_token.verification_strategy import is_esb_enabled, get_apigw_url
print(json.dumps([is_esb_enabled(), get_apigw_url("bk-login", "/verify/"), settings.APIGW_ENABLED]))
"""
        for switch, multi, custom, expected_esb, expected_url in [
            (None, False, True, True, "https://custom.example.test/bk-login//prod/verify/"),
            (None, True, True, False, "https://custom.example.test/bk-login//prod/verify/"),
            ("true", False, True, True, "https://custom.example.test/bk-login//prod/verify/"),
            ("false", True, True, False, "https://custom.example.test/bk-login/prod/verify/"),
            ("false", False, True, False, "https://custom.example.test/bk-login/prod/verify/"),
            ("false", False, False, False, "https://chart.example.test/bk-login/prod/verify/"),
        ]:
            with self.subTest(switch=switch, multi=multi, custom=custom):
                env["ENABLE_MULTI_TENANT_MODE"] = str(multi).lower()
                env["BKPAAS_MULTI_TENANT_MODE"] = str(not multi).lower()
                env.pop("BKPAAS_ESB_ENABLED", None)
                if switch is not None:
                    env["BKPAAS_ESB_ENABLED"] = switch
                env.pop("BKAPP_API_URL_TMPL", None)
                if custom:
                    env["BKAPP_API_URL_TMPL"] = "https://custom.example.test/{api_name}/"
                output = subprocess.check_output([sys.executable, "-c", script], cwd=app_root, env=env, text=True)
                self.assertEqual(
                    json.loads(output.splitlines()[-1]), [expected_esb, expected_url, not multi and switch != "false"]
                )


class IAMGatewayTest(SimpleTestCase):
    @override_settings(ESB_DISABLED=True, BK_IAM_APIGATEWAY_URL="https://iam.example.test/prod/")
    def test_v3_batch_grant_is_tenant_scoped_and_propagates_failure(self):
        from apps.api.modules.iam import _IAMApi
        from apps.iam.backends.v3.exceptions import V3GrantError
        from apps.iam.backends.v3.writer import V3AuthorizationWriter

        api = _IAMApi()
        writer = V3AuthorizationWriter(Mock(), bk_tenant_id="tenant-a", grant_path_api=api.batch_path)
        with patch("iam.api.client.http_post", autospec=True, return_value=(True, "", {"code": 0, "data": []})) as post:
            self.assertEqual(writer.grant_space_access(space_id="1", subject_id="owner"), [])
            url, payload = post.call_args.args
            self.assertEqual(url, "https://iam.example.test/prod/api/v1/open/authorization/batch_path/")
            self.assertEqual(payload["subject"], {"type": "user", "id": "owner"})
            self.assertEqual(payload["resources"][0]["paths"][0][0]["id"], "1")
            self.assertEqual(post.call_args.kwargs["headers"]["X-Bk-Tenant-Id"], "tenant-a")
            post.return_value = (True, "", {"code": 1, "message": "denied"})
            with self.assertRaisesRegex(V3GrantError, "denied"):
                api.batch_instance({}, bk_tenant_id="tenant-b")
            self.assertEqual(
                post.call_args.args[0], "https://iam.example.test/prod/api/v1/open/authorization/batch_instance/"
            )
            self.assertEqual(post.call_args.kwargs["headers"]["X-Bk-Tenant-Id"], "tenant-b")

    @override_settings(ESB_DISABLED=False)
    def test_v3_legacy_grants_keep_their_routes(self):
        from apps.api.modules.iam import _IAMApi
        from config.domains import IAM_APIGATEWAY_ROOT_V2

        api = _IAMApi()
        self.assertEqual(api.batch_path.url, IAM_APIGATEWAY_ROOT_V2 + "authorization/batch_path/")
        self.assertEqual(api.batch_instance.url, IAM_APIGATEWAY_ROOT_V2 + "authorization/batch_instance/")
        self.assertEqual(api.share_system_info.url, IAM_APIGATEWAY_ROOT_V2 + "share/systems/{system_id}/")

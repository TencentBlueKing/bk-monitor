import json
from importlib import import_module
from unittest.mock import Mock, patch

import jwt
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from django.apps import apps
from django.db.migrations.state import ProjectState
from django.dispatch import Signal
from django.test import RequestFactory, SimpleTestCase, override_settings

from apps.log_measure.apps import repair_monitor_configs
from apps.log_measure.constants import DATA_NAMES
from apps.middleware.apigw import ApiGatewayJWTProvider, JWTTokenInvalid
from bk_monitor.api.client import Client
from bk_monitor.exceptions import MonitorReportRequestException, MonitorReportResultException
from bk_monitor.handler.monitor import CustomReporter
from bk_monitor.models import MonitorReportConfig


@override_settings(ESB_DISABLED=True, BK_API_URL_TMPL="https://{api_name}.example.test/")
class MonitorGatewayTest(SimpleTestCase):
    def setUp(self):
        self.client_api = Client(
            "app", "fixture", "operator", "https://legacy.example.test/", "https://report.example.test/"
        )

    def test_gateway_routes_and_legacy_fallback(self):
        for method, legacy, gateway in [
            ("get_data_id", "metadata_get_data_id", "metadata/get_data_id"),
            ("create_data_id", "metadata_create_data_id", "metadata/create_data_id"),
            ("modify_data_id", "metadata_modify_data_id", "metadata/modify_data_id"),
            ("create_event_group", "metadata_create_event_group", "metadata/create_event_group"),
            ("create_time_series_group", "metadata_create_time_series_group", "metadata/create_time_series_group"),
            ("unify_query", "time_series/unify_query", "data_query/time_series_unify_query"),
            ("get_ts_data", "get_ts_data", "data_query/get_ts_data"),
            ("save_alarm_strategy", "save_alarm_strategy", "alarm_strategy/save"),
            ("delete_alarm_strategy", "delete_alarm_strategy", "alarm_strategy/delete"),
            ("save_notice_group", "save_notice_group", "legacy/save_notice_group"),
            ("delete_notice_group", "delete_notice_group", "legacy/delete_user_groups"),
        ]:
            for disabled in (True, False):
                for multi in (True, False):
                    verb = "get" if method == "get_data_id" else "post"
                    with (
                        self.subTest(method=method, disabled=disabled, multi=multi),
                        override_settings(ENABLE_MULTI_TENANT_MODE=multi, ESB_DISABLED=disabled),
                        patch("bk_monitor.api.client.get_request_tenant_id", return_value="tenant-a"),
                        patch(
                            "bk_monitor.api.client.http_" + verb,
                            autospec=True,
                            return_value={"result": True, "data": 1},
                        ) as send,
                    ):
                        self.assertEqual(getattr(self.client_api, method)({"name": "value"}), 1)
                        url, payload = send.call_args.args
                        self.assertEqual(payload, {"operator": "operator", "name": "value"})
                        headers = send.call_args.kwargs["headers"]
                        self.assertEqual(json.loads(headers["X-Bkapi-Authorization"])["bk_username"], "operator")
                        if disabled:
                            self.assertEqual(send.call_args.kwargs["timeout"], (5, 60))
                            self.assertEqual(url, f"https://bk-monitor.example.test/prod/app/{gateway}/")
                            self.assertEqual(headers["X-Bk-Tenant-Id"], "tenant-a")
                        else:
                            self.assertIsNone(send.call_args.kwargs["timeout"])
                            self.assertEqual(url, f"https://legacy.example.test/{legacy}/")
                            self.assertNotIn("X-Bk-Tenant-Id", headers)

    def test_gateway_read_timeout_aborts_repair_before_creating_data_source(self):
        row = MonitorReportConfig(data_name="metric", bk_biz_id=1)
        with (
            patch.object(MonitorReportConfig.objects, "get", return_value=row),
            patch("requests.get", side_effect=requests.ReadTimeout) as get,
            patch("requests.post") as post,
            self.assertRaises(MonitorReportRequestException),
        ):
            CustomReporter(self.client_api, 1, "app").migrate(DATA_NAMES[:1], sync_enabled=False)
        self.assertEqual(get.call_args.kwargs["timeout"], (5, 60))
        post.assert_not_called()

    def test_report_keeps_proxy(self):
        with patch("bk_monitor.api.client.http_post", autospec=True, return_value={"result": True}) as send:
            self.client_api.custom_report({"metrics": []})
        send.assert_called_once_with("https://report.example.test/v2/push/", {"metrics": []}, headers={}, timeout=None)

    @override_settings(BK_ADMIN_USERNAME=None)
    def test_diagnostics_and_metrics_consume_gateway_series(self):
        from apps.log_databus.handlers.check_collector.checker.metadata_checker import MetaDataChecker
        from apps.log_databus.handlers.check_collector.checker.transfer_checker import (
            CleanStash,
            FeatureToggleObject,
            TransferChecker,
        )
        from apps.log_measure.handlers.metric_collectors.log_databus import CollectMetricCollector

        series = [{"dimensions": {"task_data_id": "demo", "target": "host"}, "datapoints": [[2, 1]] * 60}]
        with (
            patch.object(CleanStash.objects, "get", side_effect=CleanStash.DoesNotExist),
            patch.object(FeatureToggleObject, "switch", return_value=False),
            patch(
                "bk_monitor.api.client.http_post",
                autospec=True,
                return_value={"result": True, "data": {"series": series}},
            ) as send,
        ):
            transfer = TransferChecker(
                collector_config=Mock(collector_config_id=1, bk_data_id=1),
                latest_log=None,
                check_collector_record=Mock(),
            )
            with patch.object(transfer, "append_normal_info") as normal:
                transfer.get_transfer_metric("received")
                normal.assert_called_once()
            metadata = MetaDataChecker(check_collector_record=Mock())
            with patch.object(metadata, "append_normal_info") as normal:
                metadata.check_cron_refresh_task()
                self.assertTrue(normal.called)
            self.assertEqual(CollectMetricCollector.get_crawler_metric_data("received"), {"demo": 120})
            self.assertEqual(CollectMetricCollector._get_unique_host_crawler("received"), {"host": 2})
            for call in send.call_args_list:
                self.assertEqual(
                    call.args[0], "https://bk-monitor.example.test/prod/app/data_query/time_series_unify_query/"
                )

    @override_settings(APIGW_ENABLED=False, APIGW_PUBLIC_KEY=None, APIGW_JWT_PUBLIC_KEY_CACHE_MINUTES=0)
    def test_gateway_jwt_still_requires_valid_signature(self):
        provider = ApiGatewayJWTProvider("HTTP_X_BKAPI_JWT", "demo", "RS256", False, Mock())
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        request = RequestFactory().get("/", HTTP_X_BKAPI_JWT=jwt.encode({"iss": "demo"}, key, algorithm="RS256"))
        with patch("apigw_manager.apigw.providers.make_default_public_key_manager") as manager:
            manager.return_value.get_best_matched.return_value = None
            self.assertIsNone(provider.provide(request))
            manager.return_value.get_best_matched.return_value = key.public_key()
            self.assertEqual(provider.provide(request).payload["iss"], "demo")
            other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            manager.return_value.get_best_matched.return_value = other.public_key()
            with self.assertRaises(JWTTokenInvalid):
                provider.provide(request)


@override_settings(ESB_DISABLED=True)
class ReportRepairTest(SimpleTestCase):
    @override_settings(DEBUG=True)
    @patch("apps.log_measure.apps.FeatureToggleObject.switch")
    def test_flush_signal_without_migration_state_is_ignored(self, switch):
        measure = apps.get_app_config("log_measure")
        with patch("apps.log_measure.apps.post_migrate", new_callable=Signal) as signal:
            measure.ready()
            with patch("sys.argv", ["manage.py", "flush"]):
                responses = signal.send(
                    sender=measure, app_config=measure, using="default", interactive=False, verbosity=0
                )
            self.assertEqual(responses, [(repair_monitor_configs, None)])
        switch.assert_not_called()

    @patch("sys.argv", ["manage.py", "migrate", "bk_monitor", "0001"])
    @patch("apps.log_measure.apps.FeatureToggleObject.switch", return_value=True)
    def test_initial_schema_skips_repair_until_report_type_exists(self, switch):
        initial = import_module("bk_monitor.migrations.0001_initial").Migration("0001_initial", "bk_monitor")
        state = initial.mutate_state(ProjectState())
        config = state.apps.get_model("bk_monitor", "MonitorReportConfig")
        with patch.object(config.objects, "filter") as query:
            repair_monitor_configs(None, "default", state.apps, plan=[(initial, False)])
            query.assert_not_called()

    @patch("sys.argv", ["manage.py", "migrate"])
    @patch("apps.log_measure.apps.FeatureToggleObject.switch", return_value=True)
    def test_rollback_skips_repair_even_with_current_schema(self, switch):
        repair_monitor_configs(None, "default", apps, plan=[(Mock(), True)])
        switch.assert_not_called()

    @patch("sys.argv", ["manage.py", "migrate"])
    @patch("apps.log_measure.apps.FeatureToggleObject.switch", return_value=True)
    @patch("apps.log_measure.constants.BK_MONITOR_CLIENT", new_callable=Mock)
    def test_only_incomplete_active_rows_are_repaired(self, client, switch):
        rows = [
            MonitorReportConfig(data_name=item["name"], data_id=1, table_id="table", access_token="fixture")
            for item in DATA_NAMES
        ]
        with patch.object(MonitorReportConfig.objects, "filter", return_value=rows):
            repair_monitor_configs(None, "default", apps)
            client.custom_metric.assert_not_called()
            rows[0].access_token = None
            rows[1].data_id = None
            rows[2].table_id = ""
            rows[3].is_enable = False
            rows[3].table_id = None
            rows.pop()
            repair_monitor_configs(None, "default", apps)
            client.custom_metric.return_value.migrate.assert_called_once_with(
                data_name_list=[*DATA_NAMES[:3], DATA_NAMES[-1]], sync_enabled=False
            )
            client.reset_mock()
            repair_monitor_configs(None, "other", apps)
            with override_settings(ESB_DISABLED=False):
                repair_monitor_configs(None, "default", apps)
            switch.return_value = False
            repair_monitor_configs(None, "default", apps)
            client.custom_metric.assert_not_called()

    def test_repair_rejects_missing_credentials_before_creating_groups(self):
        client = Mock()
        client.get_data_id.return_value = {"data_id": 1, "token": ""}
        row = MonitorReportConfig(data_name="metric", bk_biz_id=1)
        with (
            patch.object(MonitorReportConfig.objects, "get", return_value=row),
            patch.object(row, "save") as save,
            self.assertRaises(MonitorReportResultException),
        ):
            CustomReporter(client, 1, "app").migrate(DATA_NAMES[:1], sync_enabled=False)
        save.assert_not_called()
        client.create_time_series_group.assert_not_called()
        client.create_data_id.assert_not_called()

    def test_repair_reuses_existing_table_and_propagates_errors(self):
        client = Mock()
        reporter = CustomReporter(client, 1, "app")
        row = MonitorReportConfig(data_name="metric", bk_biz_id=1)
        result = {"data_id": 2, "token": "fixture", "result_table_list": [{"result_table": "existing"}]}
        client.get_data_id.side_effect = [MonitorReportResultException("error", "denied"), result]
        with patch.object(MonitorReportConfig.objects, "get", return_value=row), patch.object(row, "save") as save:
            with self.assertRaises(MonitorReportResultException):
                reporter.migrate(DATA_NAMES[:1], sync_enabled=False)
            save.assert_not_called()
            reporter.migrate(DATA_NAMES[:1], sync_enabled=False)
            reporter.migrate(DATA_NAMES[:1], sync_enabled=False)
            save.assert_called_once()
            self.assertEqual((row.data_id, row.table_id, row.access_token), (2, "existing", "fixture"))
        client.create_data_id.assert_not_called()
        client.create_time_series_group.assert_not_called()
        client.modify_data_id.assert_not_called()

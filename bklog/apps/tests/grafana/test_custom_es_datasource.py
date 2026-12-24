import copy
import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

from django.core.cache import cache
from django.http import Http404
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.exceptions import PermissionDenied

import bk_dataview.grafana  # noqa: F401
from apps.feature_toggle.models import FeatureToggle
from apps.feature_toggle.plugins.constants import GRAFANA_CUSTOM_ES_DATASOURCE
from apps.grafana.data_source import (
    BkDataCustomESDataSource,
    CustomESDataSourceHandler,
    ESCustomESDataSource,
    LogCustomESDataSource,
)
from apps.log_search.models import LogIndexSet, Scenario, Space


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class TestCustomESDataSource(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.index_set = SimpleNamespace(
            scenario_id=Scenario.BKDATA,
            storage_cluster_id=-1,
            space_uid="bkcc__99",
            indexes=[{"result_table_id": "2_first"}, {"result_table_id": "2_second"}],
        )
        model = self.enterContext(patch("apps.grafana.data_source.LogIndexSet"))
        model.objects.filter.return_value.first.return_value = self.index_set
        self.meta = self.enterContext(patch("apps.grafana.data_source.BkDataMetaApi.result_tables.storages"))
        self.meta.return_value = {"es": {"storage_cluster": {"version": "9.4.3"}}}
        self.query = self.enterContext(
            patch("apps.grafana.data_source.BkDataQueryApi.query", return_value={"list": {}})
        )
        self.route = self.enterContext(patch("apps.api.BkDataStorekitApi.storekit_es_route"))
        self.space = SimpleNamespace(bk_tenant_id="tenant-a")
        self.space_lookup = self.enterContext(patch("apps.log_search.models.Space.objects.filter"))
        self.space_lookup.return_value.first.return_value = self.space
        self.enterContext(patch("apps.grafana.data_source.update_bkdata_auth_info", side_effect=self.fill_auth))

    @staticmethod
    def fill_auth(params):
        params.update({"bkdata_authentication_method": "token", "bkdata_data_token": "test-token"})

    @staticmethod
    def body():
        return {
            "query": {"term": {"interval": "5m"}},
            "aggregations": {
                "group": {
                    "terms": {"field": "host", "order": [{"_key": "asc"}, {"_count": "desc"}]},
                    "aggs": {
                        "fixed": {"date_histogram": {"field": "ts", "fixed_interval": "1d"}},
                        "calendar": {"date_histogram": {"field": "ts", "calendar_interval": "1M"}},
                        "milliseconds": {"date_histogram": {"field": "ts", "interval": 60000}},
                    },
                }
            },
        }

    def sent_sql(self):
        return json.loads(self.query.call_args.args[0]["sql"])

    def test_log_and_es_keep_client_adaptation(self):
        body = self.body()
        for scenario, datasource_class in ((Scenario.LOG, LogCustomESDataSource), (Scenario.ES, ESCustomESDataSource)):
            with self.subTest(scenario=scenario), patch("apps.grafana.data_source.QueryClient") as client_factory:
                self.index_set.scenario_id = scenario
                self.index_set.storage_cluster_id = 77
                client = client_factory.return_value.get_instance.return_value
                client.query.return_value = {"hits": {"total": 0, "hits": []}}
                datasource = datasource_class(index_set_id=12)
                self.assertEqual(datasource.query(body), client.query.return_value)
                client.query.assert_called_once_with(index=datasource.index, body=body)
        self.meta.assert_not_called()
        self.query.assert_not_called()

    def test_bkdata_adapts_each_version_without_changing_input_or_authentication(self):
        body = self.body()
        original = copy.deepcopy(body)
        for version in ("5.6.16", "6.8.0", "7.1.0", "7.2.0", "7.10.2", "8.19.19", "9.4.3", None, "unknown"):
            with self.subTest(version=version):
                cache.clear()
                self.meta.return_value["es"]["storage_cluster"]["version"] = version
                datasource = BkDataCustomESDataSource(index_set_id=12)
                self.assertEqual(datasource.query(body), {})
                sql = self.sent_sql()
                self.assertEqual(sql["index"], "2_first_*,2_second_*")
                group = sql["body"]["aggregations"]["group"]
                modern = version in ("7.2.0", "7.10.2", "8.19.19", "9.4.3")
                order_key = "_term" if version in ("5.6.16", None, "unknown") else "_key"
                self.assertEqual(group["terms"]["order"], [{order_key: "asc"}, {"_count": "desc"}])
                if modern:
                    self.assertEqual(group["aggs"]["fixed"]["date_histogram"], {"field": "ts", "fixed_interval": "1d"})
                    self.assertEqual(
                        group["aggs"]["calendar"]["date_histogram"], {"field": "ts", "calendar_interval": "1M"}
                    )
                    self.assertEqual(
                        group["aggs"]["milliseconds"]["date_histogram"], {"field": "ts", "fixed_interval": "60000ms"}
                    )
                else:
                    self.assertEqual(group["aggs"]["fixed"]["date_histogram"], {"field": "ts", "interval": "1d"})
                    self.assertEqual(group["aggs"]["calendar"]["date_histogram"], {"field": "ts", "interval": "1M"})
                    self.assertEqual(
                        group["aggs"]["milliseconds"]["date_histogram"], {"field": "ts", "interval": 60000}
                    )
                self.assertEqual(sql["body"]["query"], body["query"])
                self.assertEqual(body, original)
                params = self.query.call_args.args[0]
                self.assertTrue(params["no_request"])
                self.assertEqual(params["bkdata_authentication_method"], "token")
                self.assertEqual(params["bkdata_data_token"], "test-token")
                self.assertEqual(self.query.call_args.kwargs, {"request_cookies": False})
        self.route.assert_not_called()

    def test_only_first_result_table_is_probed_and_cached_across_requests(self):
        self.index_set.indexes[0]["result_table_id"] = "2_first_123456"
        for second in ("2_second", "2_third"):
            self.index_set.indexes[1]["result_table_id"] = second
            BkDataCustomESDataSource(index_set_id=12).query(self.body())
            self.assertEqual(self.sent_sql()["index"], f"2_first_123456_*,{second}_*")
        self.meta.assert_called_once_with(
            {"result_table_id": "2_first_123456", "no_request": True}, bk_tenant_id="tenant-a"
        )
        self.route.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=True, BK_APP_TENANT_ID="system")
    def test_probe_uses_result_table_tenant_for_grafana_system_user(self):
        for user_tenant in ("", "system"):
            with self.subTest(user_tenant=user_tenant):
                request = SimpleNamespace(META={}, user=SimpleNamespace(username="system", tenant_id=user_tenant))
                with patch("apps.utils.local.get_request", return_value=request):
                    self.assertEqual(BkDataCustomESDataSource(index_set_id=12).get_es_version(), "9.4.3")
        self.space_lookup.assert_called_with(bk_biz_id=2)
        self.meta.assert_called_once_with({"result_table_id": "2_first", "no_request": True}, bk_tenant_id="tenant-a")

    def test_probe_uses_index_set_space_when_result_table_has_no_business_prefix(self):
        self.index_set.indexes[0]["result_table_id"] = "bcs_k8s_2_std"
        self.assertEqual(BkDataCustomESDataSource(index_set_id=12).get_es_version(), "9.4.3")
        self.space_lookup.assert_called_once_with(space_uid="bkcc__99")
        self.meta.assert_called_once_with(
            {"result_table_id": "bcs_k8s_2_std", "no_request": True}, bk_tenant_id="tenant-a"
        )

    def test_probe_uses_index_set_space_when_business_space_is_missing(self):
        self.space_lookup.side_effect = (
            SimpleNamespace(first=lambda: None),
            SimpleNamespace(first=lambda: self.space),
        )
        self.assertEqual(BkDataCustomESDataSource(index_set_id=12).get_es_version(), "9.4.3")
        self.assertEqual(self.space_lookup.call_args_list, [call(bk_biz_id=2), call(space_uid="bkcc__99")])
        self.assertEqual(self.meta.call_args.kwargs["bk_tenant_id"], "tenant-a")

    def test_cache_isolated_by_tenant_and_first_result_table(self):
        for tenant, result_table_id in (
            ("tenant-a", "2_first"),
            ("tenant-b", "2_first"),
            ("tenant-a", "2_other"),
            ("tenant-a", "2_first"),
        ):
            self.space.bk_tenant_id = tenant
            self.index_set.indexes[0]["result_table_id"] = result_table_id
            BkDataCustomESDataSource(index_set_id=12).query(self.body())
        self.assertEqual(self.meta.call_count, 3)
        self.assertEqual(
            [call.kwargs["bk_tenant_id"] for call in self.meta.call_args_list], ["tenant-a", "tenant-b", "tenant-a"]
        )

    def test_probe_failure_uses_legacy_syntax_and_caches_failure(self):
        self.meta.side_effect = RuntimeError("metadata unavailable")
        body = self.body()
        original = copy.deepcopy(body)
        for _ in range(2):
            BkDataCustomESDataSource(index_set_id=12).query(body)
            group = self.sent_sql()["body"]["aggregations"]["group"]
            self.assertEqual(group["terms"]["order"][0], {"_term": "asc"})
            self.assertEqual(group["aggs"]["fixed"]["date_histogram"], {"field": "ts", "interval": "1d"})
        self.meta.assert_called_once()
        self.assertEqual(body, original)
        self.route.assert_not_called()

    def test_empty_storage_metadata_is_cached_without_warning(self):
        for storages in (None, {}, {"es": None}, {"es": {"storage_cluster": None}}):
            with self.subTest(storages=storages), patch("apps.grafana.data_source.logger.warning") as warning:
                cache.clear()
                self.meta.reset_mock()
                self.meta.return_value = storages
                for _ in range(2):
                    self.assertIsNone(BkDataCustomESDataSource(index_set_id=12).get_es_version())
                self.meta.assert_called_once()
                warning.assert_not_called()

    def test_cache_failure_does_not_break_query(self):
        with patch.object(
            BkDataCustomESDataSource, "_get_cached_es_version", side_effect=RuntimeError("cache unavailable")
        ):
            BkDataCustomESDataSource(index_set_id=12).query(self.body())
            self.assertEqual(self.sent_sql()["body"]["aggregations"]["group"]["terms"]["order"][0], {"_term": "asc"})
        self.meta.assert_not_called()

    def test_unrelated_queries_skip_version_probe(self):
        for body in (
            {"query": {"term": {"interval": "5m"}}},
            {"aggs": {"group": {"terms": {"field": "host", "order": {"_count": "desc"}}}}},
            {"aggs": {"pages": {"composite": {"sources": [{"bytes": {"histogram": {"interval": 100}}}]}}}},
        ):
            with self.subTest(body=body), patch.object(BkDataCustomESDataSource, "get_es_version") as get_version:
                BkDataCustomESDataSource(index_set_id=12).query(body)
                self.assertEqual(self.sent_sql()["body"], body)
                get_version.assert_not_called()
        self.meta.assert_not_called()

    def test_composite_date_source_triggers_cached_version_probe(self):
        body = {
            "aggs": {
                "pages": {"composite": {"sources": [{"day": {"date_histogram": {"field": "ts", "interval": "1d"}}}]}}
            }
        }
        original = copy.deepcopy(body)
        for _ in range(2):
            BkDataCustomESDataSource(index_set_id=12).query(body)
            self.assertEqual(
                self.sent_sql()["body"]["aggs"]["pages"]["composite"]["sources"],
                [{"day": {"date_histogram": {"field": "ts", "calendar_interval": "1d"}}}],
            )
        self.meta.assert_called_once_with({"result_table_id": "2_first", "no_request": True}, bk_tenant_id="tenant-a")
        self.assertEqual(body, original)

    def test_mapping_preserves_existing_route_and_skips_probe(self):
        with patch.object(BkDataCustomESDataSource, "get_es_version") as get_version:
            self.assertEqual(BkDataCustomESDataSource(index_set_id=12).mapping(), {})
            get_version.assert_not_called()
        self.assertEqual(self.sent_sql(), {"index": "2_first_*,2_second_*", "mapping": True})
        self.assertTrue(self.query.call_args.args[0]["no_request"])
        self.assertEqual(self.query.call_args.args[0]["bkdata_data_token"], "test-token")
        self.assertEqual(self.query.call_args.kwargs, {"request_cookies": False})
        self.meta.assert_not_called()

    def test_calendar_only_fixed_interval_maps_to_calendar_through_clients_and_bkdata(self):
        body = {
            "aggs": {
                "monthly": {"date_histogram": {"field": "ts", "fixed_interval": "1M"}},
                "weekly": {"date_histogram": {"field": "ts", "fixed_interval": "1w"}},
                "yearly": {"date_histogram": {"field": "ts", "fixed_interval": "1y"}},
                "month_name": {"date_histogram": {"field": "ts", "fixed_interval": "month"}},
                "fixed_30d": {"date_histogram": {"field": "ts", "fixed_interval": "30d"}},
                "fixed_1d": {"date_histogram": {"field": "ts", "fixed_interval": "1d"}},
                "pages": {
                    "composite": {
                        "sources": [
                            {"month": {"date_histogram": {"field": "ts", "fixed_interval": "1M"}}},
                            {"thirty_days": {"date_histogram": {"field": "ts", "fixed_interval": "30d"}}},
                        ]
                    }
                },
            }
        }
        original = copy.deepcopy(body)

        def assert_sent_aggs(aggs, modern):
            if modern:
                self.assertEqual(aggs["monthly"]["date_histogram"], {"field": "ts", "calendar_interval": "1M"})
                self.assertEqual(aggs["weekly"]["date_histogram"], {"field": "ts", "calendar_interval": "1w"})
                self.assertEqual(aggs["yearly"]["date_histogram"], {"field": "ts", "calendar_interval": "1y"})
                self.assertEqual(aggs["month_name"]["date_histogram"], {"field": "ts", "calendar_interval": "month"})
                self.assertEqual(aggs["fixed_30d"]["date_histogram"], {"field": "ts", "fixed_interval": "30d"})
                self.assertEqual(aggs["fixed_1d"]["date_histogram"], {"field": "ts", "fixed_interval": "1d"})
                self.assertEqual(
                    aggs["pages"]["composite"]["sources"],
                    [
                        {"month": {"date_histogram": {"field": "ts", "calendar_interval": "1M"}}},
                        {"thirty_days": {"date_histogram": {"field": "ts", "fixed_interval": "30d"}}},
                    ],
                )
            else:
                self.assertEqual(aggs["monthly"]["date_histogram"], {"field": "ts", "interval": "1M"})
                self.assertEqual(aggs["weekly"]["date_histogram"], {"field": "ts", "interval": "1w"})
                self.assertEqual(aggs["yearly"]["date_histogram"], {"field": "ts", "interval": "1y"})
                self.assertEqual(aggs["month_name"]["date_histogram"], {"field": "ts", "interval": "month"})
                self.assertEqual(aggs["fixed_30d"]["date_histogram"], {"field": "ts", "interval": "30d"})
                self.assertEqual(aggs["fixed_1d"]["date_histogram"], {"field": "ts", "interval": "1d"})
                self.assertEqual(
                    aggs["pages"]["composite"]["sources"],
                    [
                        {"month": {"date_histogram": {"field": "ts", "interval": "1M"}}},
                        {"thirty_days": {"date_histogram": {"field": "ts", "interval": "30d"}}},
                    ],
                )

        versions = (
            ("6.8.0", False),
            ("7.1.0", False),
            (None, False),
            ("7.14.2", True),
            ("8.19.19", True),
            ("9.4.3", True),
        )
        client_cases = (
            (Scenario.LOG, LogCustomESDataSource, "QueryClientLog", "_connect_info_by_storage_cluster_id"),
            (Scenario.ES, ESCustomESDataSource, "QueryClientEs", "_connect_info"),
        )
        for scenario, datasource_class, client_name, connect_method in client_cases:
            module = import_module(f"apps.log_esquery.esquery.client.{client_name}")
            client_class = getattr(module, client_name)
            for version, modern in versions:
                with self.subTest(scenario=scenario, version=version):
                    self.index_set.scenario_id = scenario
                    self.index_set.storage_cluster_id = 77
                    es = MagicMock()
                    es.search.return_value = {"hits": {"total": 0, "hits": []}}
                    with (
                        patch.object(
                            client_class, connect_method, return_value=("localhost", 9200, "u", "p", version, "http")
                        ),
                        patch.object(module, "es_socket_ping"),
                        patch.object(module, "get_es_client", return_value=es),
                    ):
                        datasource_class(index_set_id=12).query(body)
                    assert_sent_aggs(es.search.call_args.kwargs["body"]["aggs"], modern)
                    self.assertEqual(body, original)

        self.index_set.scenario_id = Scenario.BKDATA
        self.index_set.storage_cluster_id = -1
        for version, modern in versions:
            with self.subTest(scenario=Scenario.BKDATA, version=version):
                cache.clear()
                self.meta.return_value["es"]["storage_cluster"]["version"] = version
                BkDataCustomESDataSource(index_set_id=12).query(body)
                assert_sent_aggs(self.sent_sql()["body"]["aggs"], modern)
                self.assertEqual(body, original)


class TestGrafanaSpaceAccess(TestCase):
    def setUp(self):
        self.project = "bkci__sample"
        self.biz = "bkcc__73"
        for uid, biz_id in [(self.project, -71), (self.biz, 73)]:
            kind, ident = uid.split("__")
            Space.objects.create(
                space_uid=uid,
                bk_biz_id=biz_id,
                space_type_id=kind,
                space_id=ident,
                space_name=ident,
                space_type_name=kind,
                bk_tenant_id="tenant-a",
            )
        self.index = LogIndexSet.objects.create(
            space_uid=self.biz, scenario_id=Scenario.BKDATA, index_set_name="sample"
        )
        self.toggle, _ = FeatureToggle.objects.update_or_create(
            name=GRAFANA_CUSTOM_ES_DATASOURCE, defaults={"status": "debug", "biz_id_white_list": [-71, 73]}
        )

    def test_both_directions_and_both_entry_points(self):
        handler = CustomESDataSourceHandler(self.project, sql_list=[{"index": str(self.index.pk)}, {"size": 0}])
        self.assertEqual(handler.data, self.index)
        other = LogIndexSet.objects.create(space_uid=self.project, scenario_id=Scenario.BKDATA, index_set_name="other")
        self.assertEqual(CustomESDataSourceHandler(self.biz, index_set_id=other.pk).data, other)

    def test_requires_explicit_membership_on_both_sides(self):
        for status, ids in [("debug", [-71]), ("debug", [73]), ("debug", []), ("off", [-71, 73]), ("on", [-71, 73])]:
            with self.subTest(status=status, ids=ids):
                FeatureToggle.objects.filter(pk=self.toggle.pk).update(status=status, biz_id_white_list=ids)
                with self.assertRaises(Http404):
                    CustomESDataSourceHandler(self.project, index_set_id=self.index.pk)

    def test_separate_tenants_are_denied(self):
        Space.objects.filter(space_uid=self.project).update(bk_tenant_id="tenant-b")
        with self.assertRaises(Http404):
            CustomESDataSourceHandler(self.project, index_set_id=self.index.pk)

    def test_same_space_and_missing_token(self):
        with patch("apps.grafana.data_source.FeatureToggleObject.toggle") as toggle:
            self.assertEqual(CustomESDataSourceHandler(self.biz, index_set_id=self.index.pk).data, self.index)
            with self.assertRaises(PermissionDenied):
                CustomESDataSourceHandler("", index_set_id=self.index.pk)
            toggle.assert_not_called()

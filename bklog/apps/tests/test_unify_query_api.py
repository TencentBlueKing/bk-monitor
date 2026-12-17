import json
import tempfile
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.apps import apps
from django.test import RequestFactory, TestCase

from apps.api.modules.unify_query import (
    DORIS_DIRECT_QUERY_FLAGS,
    QUERY_FLAGS_HEADER,
    _doris_direct_query_enabled,
    _UnifyQueryApi,
)
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.models import FeatureToggle
from apps.feature_toggle.plugins.constants import DORIS_DIRECT_QUERY
from apps.log_search.export.worker import _write_rows
from apps.log_search.models import Space
from apps.log_unifyquery.handler.base import UnifyQueryHandler
from bkm_space.middleware import ParamInjectMiddleware


class DorisDirectQueryToggleTests(TestCase):
    """Doris 物理表直查按业务灰度开关与 UnifyQuery Header 透传测试。"""

    def test_default_migration_record_is_off_and_backend_only(self):
        toggle = FeatureToggle.objects.get(name=DORIS_DIRECT_QUERY)

        self.assertEqual(toggle.status, "off")
        self.assertFalse(toggle.is_viewed)
        self.assertEqual(toggle.biz_id_white_list, [])
        self.assertEqual(toggle.biz_id_black_list, [])
        viewed_names = {item.name for item in FeatureToggleObject.toggle_list(is_viewed=True)}
        self.assertNotIn(DORIS_DIRECT_QUERY, viewed_names)
        self.assertFalse(FeatureToggleObject.switch(DORIS_DIRECT_QUERY, biz_id=2))

    def test_migration_preserves_preset_on_upgrade_and_rollback(self):
        migration = import_module("apps.feature_toggle.migrations.0015_init_doris_direct_query_toggle")
        preset = FeatureToggle.objects.get(name=DORIS_DIRECT_QUERY)
        preset.status = "debug"
        preset.biz_id_white_list = [2]
        preset.save()

        migration.forwards_func(apps, None)
        migration.backwards_func(apps, None)

        self.assertTrue(FeatureToggle.objects.filter(pk=preset.pk, status="debug", biz_id_white_list=[2]).exists())


class DorisDirectQueryTransportTests(TestCase):
    def setUp(self):
        self.toggle = FeatureToggle.objects.filter(name=DORIS_DIRECT_QUERY)
        self.toggle.update(status="debug", biz_id_white_list=[2])
        self.enterContext(patch("apps.api.modules.unify_query.get_request", return_value=None))
        self.enterContext(
            patch("apps.api.modules.unify_query.add_esb_info_before_request", side_effect=lambda data: data)
        )
        with patch("apps.api.modules.unify_query.UNIFYQUERY_APIGATEWAY_ROOT", "https://unify-query.example.test/"):
            self.api = _UnifyQueryApi()
        self.endpoints = (
            self.api.query_ts,
            self.api.query_ts_reference,
            self.api.query_ts_raw,
            self.api.query_ts_raw_with_scroll,
            self.api.query_field_map,
        )
        self.send = self.enterContext(patch("requests.Session.send", autospec=True))
        self.send.return_value = Mock(status_code=200)
        self.send.return_value.json.side_effect = lambda: {"result": True, "list": [{}]}

    def assert_query_flags(self, enabled):
        outgoing = self.send.call_args.args[1]
        self.assertEqual(outgoing.headers.get(QUERY_FLAGS_HEADER), DORIS_DIRECT_QUERY_FLAGS if enabled else None)
        self.assertNotIn(QUERY_FLAGS_HEADER, json.loads(outgoing.body))

    def test_all_unify_query_endpoints_send_header_and_strip_forged_payload(self):
        for endpoint in self.endpoints:
            endpoint({"bk_biz_id": 2}, bk_tenant_id="system")
            self.assert_query_flags(True)

        self.api.query_ts_raw({"bk_biz_id": 3, QUERY_FLAGS_HEADER: DORIS_DIRECT_QUERY_FLAGS}, bk_tenant_id="system")
        self.assert_query_flags(False)
        self.toggle.update(status="off")
        self.api.query_ts_raw({"bk_biz_id": 2}, bk_tenant_id="system")
        self.assert_query_flags(False)

    def test_rollout_uses_string_business_id(self):
        self.api.query_ts_raw({"bk_biz_id": "2", "space_uid": "bkcc__3"}, bk_tenant_id="system")
        self.assertEqual(self.send.call_args.args[1].headers[QUERY_FLAGS_HEADER], '{"doris_direct_query":true}')

    def test_field_map_uses_business_id_injected_by_middleware(self):
        Space.objects.create(space_uid="bkcc__2", bk_biz_id=2, space_type_id="bkcc", space_id="2", bk_tenant_id="t")
        request = RequestFactory().post(
            "/search/scene/fields/", {"space_uid": "bkcc__2"}, content_type="application/json"
        )
        ParamInjectMiddleware(lambda request: None).process_request(request)
        self.api.query_field_map(json.loads(request.body))
        self.assert_query_flags(True)
        headers = self.send.call_args.args[1].headers
        self.assertEqual(headers["X-Bk-Tenant-Id"], "t")
        self.assertEqual(headers["X-Bk-Scope-Space-Uid"], "bkcc__2")
        self.assertNotIn("X-Bk-Scope-Skip-Space", headers)

    def test_space_only_with_explicit_tenant_does_not_match_business_whitelist(self):
        for endpoint in self.endpoints:
            endpoint({"space_uid": "bkcc__2"}, bk_tenant_id="explicit")
            self.assert_query_flags(False)
            self.assertEqual(self.send.call_args.args[1].headers["X-Bk-Tenant-Id"], "explicit")

    def test_global_switch_without_business_id(self):
        for status in ("off", "on"):
            with self.subTest(status=status):
                self.toggle.update(status=status)
                self.api.query_ts_raw({"space_uid": "bkcc__2"}, bk_tenant_id="system")
                self.assert_query_flags(status == "on")

    def test_rollout_uses_negative_business_id_and_respects_explicit_tenant(self):
        Space.objects.create(id=2, space_uid="test__a", bk_biz_id=-2, space_type_id="test", space_id="a")
        self.toggle.update(biz_id_white_list=[-2])
        self.api.query_ts_raw({"bk_biz_id": -2}, bk_tenant_id="explicit")
        self.assertEqual(self.send.call_args.args[1].headers["X-Bk-Tenant-Id"], "explicit")
        self.assert_query_flags(True)

    def test_rollout_respects_business_blacklist(self):
        self.toggle.update(biz_id_white_list=[], biz_id_black_list=[2])
        for biz_id, enabled in ((2, False), (3, True)):
            with self.subTest(biz_id=biz_id):
                self.api.query_ts_raw({"bk_biz_id": biz_id}, bk_tenant_id="system")
                self.assert_query_flags(enabled)

    def test_zero_business_id_does_not_trigger_space_lookup_for_rollout(self):
        for whitelist, blacklist in (([2], []), ([], [2])):
            self.toggle.update(biz_id_white_list=whitelist, biz_id_black_list=blacklist)
            enabled = FeatureToggleObject.switch(DORIS_DIRECT_QUERY, biz_id=0)
            for biz_id in (None, 0, "0"):
                with self.subTest(whitelist=whitelist, biz_id=biz_id):
                    self.api.query_ts_raw({"space_uid": "bkcc__2", "bk_biz_id": biz_id})
                    self.assert_query_flags(enabled)

    def test_invalid_business_id_falls_back_without_raising(self):
        self.toggle.update(biz_id_white_list=[1, 2], biz_id_black_list=[])
        for biz_id in (True, "invalid", ["2"], {"id": 2}):
            with self.subTest(biz_id=biz_id):
                self.assertFalse(_doris_direct_query_enabled({"bk_biz_id": biz_id}))
        self.api.query_ts_raw({"bk_biz_id": ["2"]}, bk_tenant_id="system")
        self.assert_query_flags(False)

    def test_concurrent_exports_keep_their_initial_flags_across_pages(self):
        handler = SimpleNamespace(
            base_dict={"bk_biz_id": 2},
            index_info_list=[{"index_set_obj": SimpleNamespace(result_window=1, max_async_count=5)}],
            _deal_query_result=lambda result: result,
        )
        with patch("apps.log_unifyquery.handler.base.UnifyQueryApi", self.api):
            first = UnifyQueryHandler.export_data(handler)
            next(first)
            self.assert_query_flags(True)
            self.toggle.update(status="off")
            second = UnifyQueryHandler.export_data(handler)
            next(second)
            self.assert_query_flags(False)
            next(first)
            self.assert_query_flags(True)
            self.toggle.update(status="on")
            next(second)
            self.assert_query_flags(False)

    def test_sharded_export_keeps_flags_when_copying_each_batch(self):
        class Handler:
            base_dict = {"bk_biz_id": 2}
            export_result_window = 1
            export_scroll_batch = UnifyQueryHandler.export_scroll_batch

            def project_export_rows(self, result):
                return result["list"]

        def page():
            self.toggle.update(status="off")
            return {"result": True, "list": [{}], "done": self.send.call_count == 2}

        self.send.return_value.json.side_effect = page
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("apps.log_unifyquery.handler.base.UnifyQueryApi", self.api),
        ):
            _write_rows(Handler(), Path(directory) / "rows.jsonl", session_id="test")

        self.assertEqual(self.send.call_count, 2)
        for call in self.send.call_args_list:
            outgoing = call.args[1]
            self.assertEqual(outgoing.headers.get(QUERY_FLAGS_HEADER), DORIS_DIRECT_QUERY_FLAGS)
            self.assertNotIn("doris_direct_query", json.loads(outgoing.body))

import json
import tempfile
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.apps import apps
from django.test import TestCase

from apps.api.modules.unify_query import (
    DORIS_DIRECT_QUERY_FLAGS,
    QUERY_FLAGS_HEADER,
    _UnifyQueryApi,
    add_unify_query_header_before,
)
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.models import FeatureToggle
from apps.feature_toggle.plugins.constants import DORIS_DIRECT_QUERY
from apps.log_search.export.worker import _write_rows
from apps.log_search.models import Space
from apps.log_unifyquery.handler.base import UnifyQueryHandler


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

    @patch("apps.api.modules.unify_query.add_esb_info_before_request", side_effect=lambda data: data)
    @patch("apps.api.modules.unify_query.get_request", return_value=None)
    def test_before_request_resolves_str_biz_id_and_space_uid(self, _req, _esb):
        FeatureToggle.objects.filter(name=DORIS_DIRECT_QUERY).update(
            status="debug",
            biz_id_white_list=[2],
        )

        str_biz_params = add_unify_query_header_before({"bk_biz_id": "2"})
        self.assertEqual(str_biz_params[QUERY_FLAGS_HEADER], DORIS_DIRECT_QUERY_FLAGS)
        self.assertEqual(str_biz_params[QUERY_FLAGS_HEADER], '{"doris_direct_query":true}')

        space_uid_params = add_unify_query_header_before({"space_uid": "bkcc__2"})
        self.assertEqual(space_uid_params[QUERY_FLAGS_HEADER], DORIS_DIRECT_QUERY_FLAGS)

        miss_params = add_unify_query_header_before({"space_uid": "bkcc__3"})
        self.assertNotIn(QUERY_FLAGS_HEADER, miss_params)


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

    def test_space_only_queries_resolve_tenant_and_flags_without_changing_scope(self):
        Space.objects.create(space_uid="bkcc__2", bk_biz_id=2, space_type_id="bkcc", space_id="2", bk_tenant_id="t")
        for endpoint in self.endpoints:
            endpoint({"space_uid": "bkcc__2"})
            self.assert_query_flags(True)
            outgoing = self.send.call_args.args[1]
            self.assertEqual(outgoing.headers["X-Bk-Tenant-Id"], "t")
            self.assertEqual(outgoing.headers["X-Bk-Scope-Skip-Space"], "skip")
            self.assertNotIn("bk_biz_id", json.loads(outgoing.body))

    def test_global_switch_does_not_look_up_business_for_rollout(self):
        for status in ("off", "on"):
            self.toggle.update(status=status)
            with self.subTest(status=status), patch("apps.api.modules.unify_query.space_uid_to_bk_biz_id") as lookup:
                self.api.query_ts_raw({"bk_biz_id": 0, "space_uid": "test__a"})
                lookup.assert_not_called()
                self.assert_query_flags(status == "on")

    def test_business_id_takes_precedence_over_space_uid(self):
        with patch("apps.api.modules.unify_query.space_uid_to_bk_biz_id") as lookup:
            self.api.query_ts_raw({"bk_biz_id": "2", "space_uid": "bkcc__3"}, bk_tenant_id="system")
            lookup.assert_not_called()
        self.assert_query_flags(True)

    def test_space_rollout_uses_negative_business_id_and_respects_explicit_tenant(self):
        self.toggle.update(biz_id_white_list=[-2])
        with (
            patch("apps.api.modules.unify_query.space_uid_to_bk_biz_id", return_value=-2) as lookup,
            patch.object(Space, "get_tenant_id") as tenant,
        ):
            self.api.query_ts_raw({"space_uid": "test__a"}, bk_tenant_id="explicit")
            lookup.assert_called_once_with("test__a")
            tenant.assert_not_called()
        self.assertEqual(self.send.call_args.args[1].headers["X-Bk-Tenant-Id"], "explicit")
        self.assert_query_flags(True)

    def test_space_rollout_respects_business_blacklist(self):
        self.toggle.update(biz_id_white_list=[], biz_id_black_list=[-2])
        for biz_id, enabled in ((-2, False), (-3, True), (0, True)):
            with (
                self.subTest(biz_id=biz_id),
                patch("apps.api.modules.unify_query.space_uid_to_bk_biz_id", return_value=biz_id) as lookup,
            ):
                self.api.query_ts_raw({"bk_biz_id": 0, "space_uid": "test__a"})
                lookup.assert_called_once_with("test__a")
                self.assert_query_flags(enabled)

    def test_unknown_business_follows_feature_toggle(self):
        for whitelist, blacklist in (([-2], []), ([], [-2])):
            self.toggle.update(biz_id_white_list=whitelist, biz_id_black_list=blacklist)
            enabled = FeatureToggleObject.switch(DORIS_DIRECT_QUERY, biz_id=0)
            for uid in ("", "invalid", "bkcc__bad"):
                with self.subTest(whitelist=whitelist, space_uid=uid):
                    self.api.query_ts_raw({"bk_biz_id": 0, "space_uid": uid}, bk_tenant_id="system")
                    self.assert_query_flags(enabled)
            with patch("apps.api.modules.unify_query.space_uid_to_bk_biz_id", side_effect=RuntimeError):
                self.api.query_ts_raw({"bk_biz_id": 0, "space_uid": "test__a"})
                self.assert_query_flags(enabled)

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

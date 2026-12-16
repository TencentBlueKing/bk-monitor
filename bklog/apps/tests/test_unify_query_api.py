import json
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings

from apps.api.modules.unify_query import (
    DORIS_DIRECT_QUERY_FLAGS,
    QUERY_FLAGS_HEADER,
    _UnifyQueryApi,
    add_unify_query_header_before,
    is_doris_direct_query_enabled,
)
from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.feature_toggle.models import FeatureToggle
from apps.feature_toggle.plugins.constants import DORIS_DIRECT_QUERY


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
        self.assertFalse(is_doris_direct_query_enabled(2))

    def test_debug_white_list_enables_and_disables_by_biz_id(self):
        FeatureToggle.objects.filter(name=DORIS_DIRECT_QUERY).update(
            status="debug",
            biz_id_white_list=[2, "-10"],
            biz_id_black_list=[],
        )

        self.assertTrue(is_doris_direct_query_enabled(2))
        self.assertTrue(is_doris_direct_query_enabled(-10))
        self.assertFalse(is_doris_direct_query_enabled(3))
        self.assertFalse(is_doris_direct_query_enabled(None))

        # 关闭灰度：清空白名单或切为 off 后均不生效（即使在 dev/stag 环境）
        FeatureToggle.objects.filter(name=DORIS_DIRECT_QUERY).update(biz_id_white_list=[])
        with override_settings(ENVIRONMENT="stag"):
            self.assertFalse(is_doris_direct_query_enabled(2))

        FeatureToggle.objects.filter(name=DORIS_DIRECT_QUERY).update(status="off", biz_id_white_list=[2])
        self.assertFalse(is_doris_direct_query_enabled(2))

    def test_debug_black_list_and_on_and_unknown_status(self):
        FeatureToggle.objects.filter(name=DORIS_DIRECT_QUERY).update(
            status="debug",
            biz_id_white_list=[],
            biz_id_black_list=[3],
        )
        self.assertTrue(is_doris_direct_query_enabled(2))
        self.assertFalse(is_doris_direct_query_enabled(3))
        self.assertFalse(is_doris_direct_query_enabled(None))

        FeatureToggle.objects.filter(name=DORIS_DIRECT_QUERY).update(status="on")
        self.assertTrue(is_doris_direct_query_enabled(3))
        self.assertTrue(is_doris_direct_query_enabled(None))

        FeatureToggle.objects.filter(name=DORIS_DIRECT_QUERY).update(status="unexpected")
        self.assertFalse(is_doris_direct_query_enabled(2))

        FeatureToggle.origin_objects.filter(name=DORIS_DIRECT_QUERY).delete()
        self.assertFalse(is_doris_direct_query_enabled(2))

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

        with patch("apps.api.modules.unify_query.space_uid_to_bk_biz_id", side_effect=RuntimeError("lookup failed")):
            failed_space_params = add_unify_query_header_before({"space_uid": "bkci__demo"})
        self.assertNotIn(QUERY_FLAGS_HEADER, failed_space_params)

    def test_all_unify_query_endpoints_send_header_and_strip_forged_payload(self):
        FeatureToggle.objects.filter(name=DORIS_DIRECT_QUERY).update(
            status="debug",
            biz_id_white_list=[2],
        )
        with patch("apps.api.modules.unify_query.UNIFYQUERY_APIGATEWAY_ROOT", "https://unify-query.example.test/"):
            api = _UnifyQueryApi()
        endpoints = (
            api.query_ts,
            api.query_ts_reference,
            api.query_ts_raw,
            api.query_ts_raw_with_scroll,
            api.query_field_map,
        )
        response = Mock(status_code=200)
        response.json.return_value = {"result": True, "series": [], "list": []}

        with (
            patch("apps.api.modules.unify_query.get_request", return_value=None),
            patch("apps.api.modules.unify_query.add_esb_info_before_request", side_effect=lambda data: data),
            patch("requests.Session.send", autospec=True, return_value=response) as send,
        ):
            for endpoint in endpoints:
                endpoint({"bk_biz_id": 2}, bk_tenant_id="system")
                outgoing = send.call_args.args[1]
                self.assertEqual(outgoing.headers.get(QUERY_FLAGS_HEADER), '{"doris_direct_query":true}')
                body = json.loads(outgoing.body)
                self.assertNotIn(QUERY_FLAGS_HEADER, body)

            # 未命中灰度的业务，即便外部请求体伪造该字段也不得透传
            api.query_ts_raw(
                {"bk_biz_id": 3, QUERY_FLAGS_HEADER: '{"doris_direct_query":true}'},
                bk_tenant_id="system",
            )
            outgoing = send.call_args.args[1]
            self.assertNotIn(QUERY_FLAGS_HEADER, outgoing.headers)
            self.assertNotIn(QUERY_FLAGS_HEADER, json.loads(outgoing.body))

            # 关闭灰度后，原命中业务的新请求走原路径（不带 header）
            FeatureToggle.objects.filter(name=DORIS_DIRECT_QUERY).update(status="off")
            api.query_ts_raw({"bk_biz_id": 2}, bk_tenant_id="system")
            outgoing = send.call_args.args[1]
            self.assertNotIn(QUERY_FLAGS_HEADER, outgoing.headers)

# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIRequestFactory

from apps.log_desensitize.constants import DesensitizeOperator
from apps.log_desensitize.models import DesensitizeRule
from apps.log_desensitize.views.desensitize_rule_views import DesensitizeRuleViesSet

IP_PATTERN = r"\d{1,3}(?:\.\d{1,3}){3}"
SPACE_UID = "bkcc__2"
NESTED_LOG = {
    "log": "client ip 10.20.30.40",
    "__ext_json": {"http": {"client": {"ip": "10.20.30.40", "port": 12345}}},
}


class TestDesensitizeRuleApi(TestCase):
    """规则推荐与预览接口的端到端用例，使用真实规则记录"""

    def setUp(self):
        DesensitizeRule.origin_objects.all().delete()

    def tearDown(self):
        DesensitizeRule.origin_objects.all().delete()

    def _create_rule(self):
        return DesensitizeRule.objects.create(
            rule_name="api-parent-ip",
            operator=DesensitizeOperator.TEXT_REPLACE.value,
            params={"template_string": "[IP]"},
            match_pattern=IP_PATTERN,
            match_fields=["__ext_json.http.client"],
            space_uid=SPACE_UID,
            is_public=False,
            is_active=True,
        )

    def test_match_api_returns_recommendation_for_object_parent(self):
        rule = self._create_rule()
        request = APIRequestFactory().post(
            "/api/v1/desensitize/rule/match/",
            {
                "space_uid": SPACE_UID,
                "logs": [NESTED_LOG],
                "fields": ["__ext_json.http.client", "__ext_json.trace_id"],
            },
            format="json",
        )
        with patch.object(DesensitizeRuleViesSet, "get_permissions", return_value=[]):
            response = DesensitizeRuleViesSet.as_view({"post": "match_rule"})(request)

        self.assertEqual(response.status_code, 200)
        self.assertIs(response.data["result"], True)
        data = response.data["data"]
        self.assertEqual(set(data), {"__ext_json.http.client", "__ext_json.trace_id"})
        self.assertEqual(data["__ext_json.http.client"][0]["rule_id"], rule.id)
        self.assertEqual(data["__ext_json.trace_id"], [])

    def test_preview_api_returns_masked_value(self):
        rule = self._create_rule()
        request = APIRequestFactory().post(
            "/api/v1/desensitize/rule/preview/",
            {
                "logs": [{"__ext_json": {"http": {"client": {"ip": "10.20.30.40"}}}}],
                "field_configs": [
                    {"field_name": "__ext_json.http.client", "rules": [{"rule_id": rule.id}]}
                ],
                "text_fields": [],
            },
            format="json",
        )
        with patch.object(DesensitizeRuleViesSet, "get_permissions", return_value=[]):
            response = DesensitizeRuleViesSet.as_view({"post": "preview"})(request)

        self.assertEqual(response.status_code, 200)
        self.assertIs(response.data["result"], True)
        self.assertEqual(response.data["data"], {"__ext_json.http.client": ['{"ip": "[IP]"}']})

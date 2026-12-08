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

import json
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIRequestFactory

from apps.iam import ActionEnum
from apps.log_databus.exceptions import StorageUnKnowEsVersionException
from apps.log_databus.handlers.storage import StorageHandler
from apps.log_databus.views.storage_views import StorageViewSet


@override_settings(IGNORE_IAM_PERMISSION=False)
class TestNewEsProbe(TestCase):
    @staticmethod
    def request_probe(host):
        request = APIRequestFactory().post(
            "/",
            {"bk_biz_id": 42, "domain_name": host, "port": 9200, "schema": "https", "version_info": True},
            format="json",
        )
        return StorageViewSet.as_view({"post": "connectivity_detect"})(request)

    @patch("apps.iam.handlers.drf.Permission")
    @patch("apps.log_databus.handlers.storage.get_es_client")
    def test_probe_checks_the_es_response_and_keeps_supported_hosts(self, new_client, iam):
        transport = new_client.return_value.transport
        transport.perform_request.return_value = {"version": {"number": "7.17.0"}}
        for host, expected in (
            ("logs.internal", "logs.internal"),
            ("logs.example.com", "logs.example.com"),
            ("127.0.0.1", "127.0.0.1"),
            ("[2001:db8::20]", "2001:db8::20"),
        ):
            with self.subTest(host=host):
                response = self.request_probe(host)
                self.assertTrue(response.data["result"])
                self.assertEqual(response.data["data"], (True, "7.17.0"))
                self.assertEqual(iam.return_value.is_allowed.call_args.kwargs["action"], ActionEnum.CREATE_ES_SOURCE)
                self.assertEqual(new_client.call_args.kwargs["hosts"], [expected])
                self.assertEqual(new_client.call_args.kwargs["max_retries"], 0)
                self.assertIsNone(new_client.call_args.kwargs["sniffer_timeout"])
                transport.perform_request.assert_called_with("GET", "/", params=None)
        self.assertEqual(transport.close.call_count, 4)

    @patch("apps.iam.handlers.drf.Permission")
    @patch("apps.log_databus.handlers.storage.get_es_client")
    def test_probe_requires_create_permission_before_connecting(self, new_client, iam):
        def permit_view_only(*, action, **kwargs):
            if action == ActionEnum.CREATE_ES_SOURCE:
                raise PermissionDenied()

        iam.return_value.is_allowed.side_effect = permit_view_only
        response = self.request_probe("logs.internal")
        self.assertFalse(json.loads(response.content)["result"])
        new_client.assert_not_called()

    @patch("apps.iam.handlers.drf.Permission")
    @patch("apps.log_databus.handlers.storage.get_es_client")
    def test_probe_rejects_url_in_host_field_before_connecting(self, new_client, _iam):
        response = self.request_probe("https://logs.example.com/search")
        self.assertFalse(json.loads(response.content)["result"])
        new_client.assert_not_called()

    @patch("apps.log_databus.handlers.storage.get_es_client")
    def test_non_es_response_fails_cleanly_and_closes_the_connection(self, new_client):
        transport = new_client.return_value.transport
        transport.perform_request.return_value = {"version": ["example"]}
        with self.assertRaises(StorageUnKnowEsVersionException):
            StorageHandler().connectivity_detect(42, domain_name="logs.internal", port=9200)
        transport.close.assert_called_once()

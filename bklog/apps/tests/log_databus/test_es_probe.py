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

from django.test import SimpleTestCase

from apps.log_databus.handlers.storage import StorageHandler


class TestNewEsProbe(SimpleTestCase):
    @patch("apps.log_databus.handlers.storage.get_es_client")
    def test_probe_checks_the_es_response_and_keeps_supported_hosts(self, new_client):
        transport = new_client.return_value.transport
        transport.perform_request.return_value = {"version": {"number": "7.17.0"}}
        for host, expected in (
            ("logs.internal", "logs.internal"),
            ("logs.example.com", "logs.example.com"),
            ("127.0.0.1", "127.0.0.1"),
            ("[2001:db8::20]", "2001:db8::20"),
        ):
            with self.subTest(host=host):
                self.assertEqual(
                    StorageHandler().connectivity_detect(
                        42, domain_name=host, port=9200, schema="https", version_info=True
                    ),
                    (True, "7.17.0"),
                )
                self.assertEqual(new_client.call_args.kwargs["hosts"], [expected])
                self.assertEqual(new_client.call_args.kwargs["max_retries"], 0)
                self.assertIsNone(new_client.call_args.kwargs["sniffer_timeout"])
                transport.perform_request.assert_called_with("GET", "/", params=None)
        self.assertEqual(transport.close.call_count, 4)

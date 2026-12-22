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

from types import SimpleNamespace

from django.test import SimpleTestCase
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import StatusCode

from apps.log_trace.response_status import is_blueking_success, set_response_code
from apps.log_trace.trace import django_response_hook, requests_callback

CASES = [
    # 经 API 网关的监控接口、数据平台成功时 code 不为 0，以 result 为准
    ({"result": True, "code": 200}, True),
    ({"result": True, "code": "1500200"}, True),
    ({"result": False, "code": 0}, False),
    ({"result": False, "code": 3600404}, False),
    # 没有布尔 result 时按 code 判定
    ({"code": 0}, True),
    ({"code": "00"}, True),
    ({"code": 200}, True),
    ({"code": 91}, False),
    ({"result": "true", "code": 91}, False),
    ({}, True),
]

# trace 存储里 http.response.code 是 64 位整数，期望值按「能否不丢信息地按整数写入」给出
CODE_CASES = [
    (0, {"http.response.code": 0}),
    (1302100, {"http.response.code": 1302100}),
    (-1, {"http.response.code": -1}),
    ("1500200", {"http.response.code": 1500200}),
    ("00", {"http.response.code": 0}),
    ("success", {"http.response.code_text": "success"}),
    # 布尔、小数和超出 64 位范围的整数，按整数写入会丢信息或写不进
    (True, {"http.response.code_text": "True"}),
    ("4.04", {"http.response.code_text": "4.04"}),
    (10**20, {"http.response.code_text": "100000000000000000000"}),
    ("x" * 200, {"http.response.code_text": "x" * 128}),
    ("", {}),
    (None, {}),
]


class TestIsBluekingSuccess(SimpleTestCase):
    def test_is_blueking_success(self):
        for body, expected in CASES:
            with self.subTest(body=body):
                self.assertIs(is_blueking_success(body), expected)


class TestSetResponseCode(SimpleTestCase):
    def test_set_response_code(self):
        tracer = TracerProvider().get_tracer(__name__)
        for code, expected in CODE_CASES:
            with self.subTest(code=code):
                span = tracer.start_span("fixture")
                set_response_code(span, code)
                self.assertEqual(dict(span.attributes), expected)


class TestHooksRecordTextCode(SimpleTestCase):
    """AI 接口成功时 code 为 success，出站和入站两个埋点都不能把它写进整数类型的 http.response.code。"""

    body = {"result": True, "code": "success", "message": "OK"}

    def assert_text_code(self, record):
        span = TracerProvider().get_tracer(__name__).start_span("fixture")
        record(span)
        self.assertEqual(span.attributes["http.response.code_text"], "success")
        self.assertNotIn("http.response.code", span.attributes)
        self.assertEqual(span.status.status_code, StatusCode.OK)

    def test_unencodable_text(self):
        """错误信息在 emoji 中间被截断时只剩半个代理对，编码不了 UTF-8，导出时会丢掉这个属性。"""
        body = {"result": False, "code": "bad\ud83d", "message": "模型调用失败\ud83d", "errors": "\ud83d"}
        request = SimpleNamespace(body=b"", headers={})
        response = SimpleNamespace(headers={"Content-Type": "application/json"}, json=lambda: body)
        for record in (
            lambda span: requests_callback(span, request, response),
            lambda span: django_response_hook(span, None, SimpleNamespace(data=body)),
        ):
            span = TracerProvider().get_tracer(__name__).start_span("fixture")
            record(span)
            recorded = {key: span.attributes[f"http.response.{key}"] for key in ("code_text", "message", "errors")}
            self.assertEqual(recorded, {"code_text": "bad?", "message": "模型调用失败?", "errors": "?"})

    def test_outgoing_response(self):
        request = SimpleNamespace(body=b"", headers={})
        response = SimpleNamespace(headers={"Content-Type": "application/json"}, json=lambda: self.body)
        self.assert_text_code(lambda span: requests_callback(span, request, response))

    def test_incoming_response(self):
        self.assert_text_code(lambda span: django_response_hook(span, None, SimpleNamespace(data=self.body)))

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

from django.test import SimpleTestCase

from apps.log_trace.response_status import is_blueking_success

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


class TestIsBluekingSuccess(SimpleTestCase):
    def test_is_blueking_success(self):
        for body, expected in CASES:
            with self.subTest(body=body):
                self.assertIs(is_blueking_success(body), expected)

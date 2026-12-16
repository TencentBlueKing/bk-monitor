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
from rest_framework.exceptions import ValidationError
from apps.log_clustering.serializers import FilerRuleSerializer


FILTER_RULE_STR = {"fields_name": "log", "op": "LIKE", "value": "%ERROR%"}
FILTER_RULE_LIST = {"fields_name": "log", "op": "LIKE", "value": ["%ERROR%", "INFO"]}
FILTER_RULE_EMPTY_LIST = {"fields_name": "log", "op": "LIKE", "value": []}
FILTER_RULE_OTHER_TYPE = {"fields_name": "log", "op": "LIKE", "value": {}}


class TestFilerRuleSerializer(SimpleTestCase):
    def test_is_valid(self):
        self._serializer = FilerRuleSerializer(data=FILTER_RULE_STR)
        self._serializer.is_valid(raise_exception=True)

        self._serializer = FilerRuleSerializer(data=FILTER_RULE_LIST)
        self._serializer.is_valid(raise_exception=True)

        with self.assertRaises(ValidationError) as context:
            self._serializer = FilerRuleSerializer(data=FILTER_RULE_EMPTY_LIST)
            self._serializer.is_valid(raise_exception=True)
        self.assertTrue("The list cannot be empty." in str(context.exception))

        with self.assertRaises(ValidationError) as context:
            self._serializer = FilerRuleSerializer(data=FILTER_RULE_OTHER_TYPE)
            self._serializer.is_valid(raise_exception=True)
        self.assertTrue("Invalid data type. Must be a string or a list of strings." in str(context.exception))

    def test_new_operators_validate_value_by_kind(self):
        cases = (
            ({"op": "not exists"}, "not_exists"),
            ({"op": "is_false", "value": []}, "is_false"),
            ({"op": "<=", "value": "9007199254740993"}, "<="),
            ({"op": "wildcard", "value": ["prefix*??"]}, "wildcard"),
            ({"op": "!=", "value": "ignored", "match_missing": False}, "!="),
        )
        for config, expected in cases:
            with self.subTest(config=config):
                serializer = FilerRuleSerializer(data={"fields_name": "meta.category", **config})
                serializer.is_valid(raise_exception=True)
                self.assertEqual(serializer.validated_data["op"], expected)

        cases = (
            {"op": "exists", "value": ["unexpected"]},
            {"op": ">", "value": ["1", "2"]},
            {"op": ">", "value": "Infinity"},
            {"op": "is_true", "match_missing": True},
        )
        for config in cases:
            with self.subTest(config=config):
                serializer = FilerRuleSerializer(data={"fields_name": "entry", **config})
                self.assertFalse(serializer.is_valid())

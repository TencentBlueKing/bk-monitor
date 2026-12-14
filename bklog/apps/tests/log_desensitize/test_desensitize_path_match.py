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
from django.test import SimpleTestCase, TestCase

from apps.log_desensitize.constants import DesensitizeOperator
from apps.log_desensitize.handlers.desensitize import DesensitizeHandler, DesensitizeRuleHandler
from apps.log_desensitize.models import DesensitizeRule
from apps.log_desensitize.path_match import collect_field_texts_by_field, is_field_path_matched

IP_PATTERN = r"\d{1,3}(?:\.\d{1,3}){3}"
SPACE_UID = "bkcc__2"
OTHER_SPACE_UID = "bkcc__99"
NESTED_LOG = {
    "log": "client ip 10.20.30.40",
    "__ext_json": {"trace_id": "t-001", "http": {"client": {"ip": "10.20.30.40", "port": 12345}}},
}
FLAT_LOG = {
    "log": "client ip 10.20.30.40",
    "__ext_json.http.client.ip": "10.20.30.40",
    "__ext_json.http.client.port": 12345,
}


def build_rule_config(rule_id, field_name, sort_index=0):
    """
    构造一条绑定规则 ID 的字段脱敏配置
    """
    return {
        "field_name": field_name,
        "rule_id": rule_id,
        "operator": DesensitizeOperator.TEXT_REPLACE.value,
        "params": {"template_string": "[IP]"},
        "match_pattern": IP_PATTERN,
        "sort_index": sort_index,
    }


class TestFieldScopeMatch(SimpleTestCase):
    """规则声明字段范围的判定"""

    def test_is_field_path_matched_exact(self):
        self.assertIs(is_field_path_matched("serverIp", ["serverIp"]), True)
        self.assertIs(is_field_path_matched("__ext_json.http.client", ["__ext_json.http.client"]), True)

    def test_is_field_path_matched_rejects_ancestor_direction(self):
        self.assertIs(is_field_path_matched("__ext_json.http.client", ["__ext_json"]), False)
        self.assertIs(is_field_path_matched("__ext_json.http.client.ip", ["__ext_json.http.client"]), False)

    def test_is_field_path_matched_rejects_descendant_direction(self):
        self.assertIs(is_field_path_matched("__ext_json", ["__ext_json.http.client"]), False)
        self.assertIs(is_field_path_matched("a.b", ["a.b.c"]), False)

    def test_is_field_path_matched_rejects_bare_leaf(self):
        self.assertIs(is_field_path_matched("__ext_json.http.client.ip", ["ip"]), False)
        self.assertIs(is_field_path_matched("a.b", ["b"]), False)
        self.assertIs(is_field_path_matched("serverIp", ["serverIp"]), True)

    def test_is_field_path_matched_rejects_unrelated(self):
        self.assertIs(is_field_path_matched("__ext_json.http.client.port", ["ip"]), False)
        self.assertIs(is_field_path_matched("a.b", ["a.c"]), False)
        self.assertIs(is_field_path_matched("a.b", ["c.d"]), False)
        self.assertIs(is_field_path_matched("a.b", ["c"]), False)

    def test_is_field_path_matched_empty_candidates(self):
        self.assertIs(is_field_path_matched("a.b", None), False)
        self.assertIs(is_field_path_matched("a.b", []), False)
        self.assertIs(is_field_path_matched("a.b", ["", None]), False)

    def test_dotted_field_name_rejects_ancestor_rule(self):
        self.assertIs(is_field_path_matched("top.bottom", ["top"]), False)
        self.assertIs(is_field_path_matched("a.b.c", ["a"]), False)
        self.assertIs(is_field_path_matched("__ext_json.http.client", ["__ext_json"]), False)

    def test_dotted_field_name_matches_only_exact_rule(self):
        self.assertIs(is_field_path_matched("top.bottom", ["top.bottom"]), True)
        self.assertIs(is_field_path_matched("top.bottom", ["bottom"]), False)
        self.assertIs(is_field_path_matched("top.bottom", ["other"]), False)


class TestFieldTextsByField(SimpleTestCase):
    """按字段收集执行语料"""

    def test_nested_object_registers_leaf_on_self_and_ancestors(self):
        texts = collect_field_texts_by_field(
            {"__ext_json": {"http": {"client": {"ip": "10.20.30.40", "port": 12345}}}},
            {
                "__ext_json",
                "__ext_json.http",
                "__ext_json.http.client",
                "__ext_json.http.client.ip",
                "__ext_json.http.client.port",
                "not_exists",
            },
        )
        self.assertEqual(
            texts,
            {
                "__ext_json": ["10.20.30.40", "12345"],
                "__ext_json.http": ["10.20.30.40", "12345"],
                "__ext_json.http.client": ["10.20.30.40", "12345"],
                "__ext_json.http.client.ip": ["10.20.30.40"],
                "__ext_json.http.client.port": ["12345"],
                "not_exists": [],
            },
        )

    def test_dotted_key_registers_self_and_ancestors_only(self):
        texts = collect_field_texts_by_field(
            {"top.bottom": "secret-123"},
            {"top", "top.bottom", "top.other"},
        )
        self.assertEqual(
            texts,
            {"top": ["secret-123"], "top.bottom": ["secret-123"], "top.other": []},
        )

    def test_field_name_prefix_is_not_an_ancestor(self):
        texts = collect_field_texts_by_field(
            {"ab": "x", "a": {"c": "y"}},
            {"a", "ab"},
        )
        self.assertEqual(texts, {"a": ["y"], "ab": ["x"]})

    def test_values_use_execution_text(self):
        texts = collect_field_texts_by_field(
            {"list": ["x", "y"], "none": None, "empty": "", "num": 1, "flag": True, "empty_list": []},
            {"list", "none", "empty", "num", "flag", "empty_list"},
        )
        self.assertEqual(
            texts,
            {
                "list": ["['x', 'y']"],
                "none": [""],
                "empty": [""],
                "num": ["1"],
                "flag": ["True"],
                "empty_list": ["[]"],
            },
        )

    def test_json_string_container_is_not_expanded(self):
        log = {"__ext_json": '{"http":{"client":{"ip":"10.20.30.40"}}}'}
        texts = collect_field_texts_by_field(
            log,
            {"__ext_json", "__ext_json.http.client", "__ext_json.http.client.ip"},
        )
        self.assertEqual(
            texts,
            {
                "__ext_json": [log["__ext_json"]],
                "__ext_json.http.client": [],
                "__ext_json.http.client.ip": [],
            },
        )


class TestMatchRuleWithRealRecords(TestCase):
    """规则推荐链路用例"""

    def setUp(self):
        DesensitizeRule.origin_objects.all().delete()

    def tearDown(self):
        DesensitizeRule.origin_objects.all().delete()

    def _create_rule(
        self,
        rule_name,
        match_fields,
        match_pattern=IP_PATTERN,
        space_uid=SPACE_UID,
        is_public=False,
        is_active=True,
    ):
        return DesensitizeRule.objects.create(
            rule_name=rule_name,
            operator=DesensitizeOperator.TEXT_REPLACE.value,
            params={"template_string": "[IP]"},
            match_pattern=match_pattern,
            match_fields=match_fields,
            space_uid=space_uid,
            is_public=is_public,
            is_active=is_active,
        )

    def test_object_parent_field_gets_recommendation(self):
        rule = self._create_rule("parent-ip", ["__ext_json.http.client"])
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=["__ext_json.http.client", "__ext_json.trace_id", "log"],
        )
        self.assertEqual(set(result), {"__ext_json.http.client", "__ext_json.trace_id", "log"})
        self.assertEqual(len(result["__ext_json.http.client"]), 1)
        self.assertEqual(result["__ext_json.http.client"][0]["rule_id"], rule.id)
        self.assertEqual(result["__ext_json.trace_id"], [])
        self.assertEqual(result["log"], [])

    def test_bare_leaf_match_fields_gets_no_recommendation(self):
        self._create_rule("leaf-ip", ["ip"])
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=["__ext_json.http.client.ip"],
        )
        self.assertEqual(result, {"__ext_json.http.client.ip": []})

    def test_exact_match_regression(self):
        rule = self._create_rule("exact", ["serverIp"])
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[{"serverIp": "10.20.30.40"}],
            fields=["serverIp"],
        )
        self.assertEqual(len(result["serverIp"]), 1)
        self.assertEqual(result["serverIp"][0]["rule_id"], rule.id)

    def test_pattern_only_rule(self):
        rule = self._create_rule("pattern-only", [], match_pattern=IP_PATTERN)
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=["__ext_json.http.client.ip", "not_exists"],
        )
        self.assertEqual(result["__ext_json.http.client.ip"][0]["rule_id"], rule.id)
        self.assertEqual(result["not_exists"], [])

    def test_pattern_only_rule_matches_empty_text_field(self):
        rule = self._create_rule("pattern-only-empty", [], match_pattern=r".*")
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[{"serverIp": None}, {"serverIp": ""}],
            fields=["serverIp"],
        )
        self.assertEqual(set(result), {"serverIp"})
        self.assertEqual(len(result["serverIp"]), 1)
        self.assertEqual(result["serverIp"][0]["rule_id"], rule.id)

    def test_field_and_pattern_rule_skips_empty_text_field(self):
        self._create_rule("field-and-pattern-empty", ["serverIp"], match_pattern=r".*")
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[{"serverIp": None}, {"serverIp": ""}],
            fields=["serverIp"],
        )
        self.assertEqual(result, {"serverIp": []})

    def test_pattern_only_rule_matches_when_any_log_has_value(self):
        rule = self._create_rule("pattern-only-mixed", [], match_pattern=r".*")
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[{"serverIp": None}, {"serverIp": "10.20.30.40"}],
            fields=["serverIp"],
        )
        self.assertEqual(len(result["serverIp"]), 1)
        self.assertEqual(result["serverIp"][0]["rule_id"], rule.id)

    def test_field_only_rule_without_pattern(self):
        rule = self._create_rule("field-only", ["__ext_json.http.client"], match_pattern="")
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(result["__ext_json.http.client"][0]["rule_id"], rule.id)

    def test_invalid_regex_rule_is_skipped(self):
        self._create_rule("bad-regex", ["__ext_json.http.client"], match_pattern="([")
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(result, {"__ext_json.http.client": []})

    def test_rule_deduplicated_across_multiple_logs(self):
        rule = self._create_rule("dedup", ["__ext_json.http.client"])
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG, NESTED_LOG],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(len(result["__ext_json.http.client"]), 1)
        self.assertEqual(result["__ext_json.http.client"][0]["rule_id"], rule.id)

    def test_public_rule_applies_to_other_space(self):
        rule = self._create_rule("public-ip", ["__ext_json.http.client"], space_uid="", is_public=True)
        result = DesensitizeRuleHandler.match_rule(
            space_uid=OTHER_SPACE_UID,
            logs=[NESTED_LOG],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(result["__ext_json.http.client"][0]["rule_id"], rule.id)

    def test_rule_of_other_space_is_ignored(self):
        self._create_rule("other-space", ["__ext_json.http.client"], space_uid=OTHER_SPACE_UID)
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(result, {"__ext_json.http.client": []})

    def test_inactive_rule_is_ignored(self):
        self._create_rule("inactive", ["__ext_json.http.client"], is_active=False)
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(result, {"__ext_json.http.client": []})

    def test_empty_rule_library_keeps_all_fields(self):
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=["a", "b.c"],
        )
        self.assertEqual(result, {"a": [], "b.c": []})

    def test_empty_logs_returns_empty_lists(self):
        self._create_rule("empty-logs", ["__ext_json.http.client"])
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(result, {"__ext_json.http.client": []})

    def test_empty_fields_returns_empty_dict(self):
        self._create_rule("empty-fields", ["__ext_json.http.client"])
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=[],
        )
        self.assertEqual(result, {})

    def test_duplicate_fields_do_not_duplicate_rules(self):
        rule = self._create_rule("duplicate-fields", ["__ext_json.http.client"])
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=["__ext_json.http.client", "__ext_json.http.client"],
        )
        self.assertEqual(set(result), {"__ext_json.http.client"})
        self.assertEqual(len(result["__ext_json.http.client"]), 1)
        self.assertEqual(result["__ext_json.http.client"][0]["rule_id"], rule.id)

    def test_response_shape_unchanged(self):
        rule = self._create_rule("shape", ["__ext_json.http.client"])
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(set(result), {"__ext_json.http.client"})
        item = result["__ext_json.http.client"][0]
        self.assertEqual(
            set(item),
            {"rule_id", "rule_name", "operator", "params", "match_pattern", "match_fields"},
        )
        self.assertEqual(item["rule_id"], rule.id)
        self.assertEqual(item["rule_name"], "shape")
        self.assertEqual(item["operator"], DesensitizeOperator.TEXT_REPLACE.value)
        self.assertEqual(item["params"], {"template_string": "[IP]"})
        self.assertEqual(item["match_pattern"], IP_PATTERN)
        self.assertEqual(item["match_fields"], ["__ext_json.http.client"])

    def test_dotted_key_log_parent_field_gets_recommendation(self):
        rule = self._create_rule("flat-parent", ["__ext_json.http.client"])
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[FLAT_LOG],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(result["__ext_json.http.client"][0]["rule_id"], rule.id)

    def test_match_modes_after_precompute(self):
        self._create_rule("both", ["__ext_json.http.client"], match_pattern=IP_PATTERN)
        self._create_rule("field-only", ["__ext_json.http.client"], match_pattern="")
        self._create_rule("pattern-only", [], match_pattern=IP_PATTERN)
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG, NESTED_LOG],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(len(result["__ext_json.http.client"]), 3)
        self.assertEqual(
            {item["rule_id"] for item in result["__ext_json.http.client"]},
            {rule.id for rule in DesensitizeRule.objects.filter(is_active=True)},
        )

    def test_recommendation_and_execution_both_follow_match_fields(self):
        """推荐与执行阶段都遵守规则声明的字段范围。"""
        rule = self._create_rule("phone-rule", ["phone"])
        field_name = "__ext_json.http.client"
        recommendation = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=[field_name],
        )
        self.assertEqual(recommendation, {field_name: []})
        config = build_rule_config(rule.id, field_name)
        handler = DesensitizeHandler([config])
        self.assertEqual(handler.field_rule_mapping, {})
        result = handler.transform_dict({"__ext_json.http.client.ip": "10.20.30.40"})
        self.assertEqual(result, {"__ext_json.http.client.ip": "10.20.30.40"})

    def test_dotted_field_is_not_recommended_by_ancestor_rule(self):
        self._create_rule("ancestor-rule", ["top"], match_pattern="")
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[{"top.bottom": "secret-123"}],
            fields=["top.bottom"],
        )
        self.assertEqual(result, {"top.bottom": []})

    def test_dotted_field_matches_exact_rule(self):
        rule = self._create_rule("exact-rule", ["top.bottom"], match_pattern="")
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[{"top.bottom": "secret-123"}],
            fields=["top.bottom"],
        )
        self.assertEqual(len(result["top.bottom"]), 1)
        self.assertEqual(result["top.bottom"][0]["rule_id"], rule.id)

    def test_mixed_logs_reject_ancestor_direction(self):
        self._create_rule("mixed-rule", ["top"], match_pattern="")
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[{"top.bottom": "secret-123"}, {"top": {"bottom": "secret-123"}}],
            fields=["top.bottom"],
        )
        self.assertEqual(result, {"top.bottom": []})

    def test_anchored_pattern_still_recommends_parent_field(self):
        """锚点正则按叶子命中，不依赖聚合文本。"""
        rule = self._create_rule(
            "anchored", ["__ext_json.http.client"], match_pattern=r"^\d{1,3}(?:\.\d{1,3}){3}$"
        )
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(len(result["__ext_json.http.client"]), 1)
        self.assertEqual(result["__ext_json.http.client"][0]["rule_id"], rule.id)
        handler = DesensitizeHandler([build_rule_config(rule.id, "__ext_json.http.client")])
        self.assertEqual(
            handler.transform_dict({"__ext_json.http.client.ip": "10.20.30.40"}),
            {"__ext_json.http.client.ip": "[IP]"},
        )

    def test_cross_value_pattern_does_not_recommend_parent_field(self):
        """正则只在跨字段拼接文本上命中时不应推荐。"""
        self._create_rule("cross-value", ["__ext_json.http.client"], match_pattern=r"10\.20\.30\.40 12345")
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[NESTED_LOG],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(result, {"__ext_json.http.client": []})

    def test_anchored_pattern_recommendation_is_order_independent(self):
        """子字段顺序变化不影响锚点正则的推荐结果。"""
        rule = self._create_rule("anchored-order", ["__ext_json.http.client"], match_pattern=r"^10\.20\.30\.40")
        log = {"__ext_json": {"http": {"client": {"port": 12345, "ip": "10.20.30.40"}}}}
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[log],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(len(result["__ext_json.http.client"]), 1)
        self.assertEqual(result["__ext_json.http.client"][0]["rule_id"], rule.id)

    def test_field_only_rule_not_recommended_without_field_text(self):
        """纯字段规则只在字段存在且有叶子文本时推荐。"""
        self._create_rule("field-only-missing", ["not_exists"], match_pattern="")
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[{"a": "x"}],
            fields=["not_exists"],
        )
        self.assertEqual(result, {"not_exists": []})

        DesensitizeRule.origin_objects.all().delete()
        self._create_rule("field-only-empty", ["a.b"], match_pattern="")
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[{"a": {"b": {}}}],
            fields=["a.b"],
        )
        self.assertEqual(result, {"a.b": []})

    def test_json_string_container_anchored_pattern_not_recommended(self):
        """JSON 字符串容器不展开子路径，锚点正则不应推荐。"""
        self._create_rule(
            "json-string-anchored",
            ["__ext_json"],
            match_pattern=r"^\d{1,3}(?:\.\d{1,3}){3}$",
        )
        log = {"__ext_json": '{"http":{"client":{"ip":"10.20.30.40"}}}'}
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[log],
            fields=["__ext_json"],
        )
        self.assertEqual(result, {"__ext_json": []})

    def test_json_string_container_substring_pattern_recommended_and_masks(self):
        """JSON 字符串容器上的子串正则仍可推荐，且执行阶段能替换。"""
        rule = self._create_rule(
            "json-string-substr",
            ["__ext_json"],
            match_pattern=r"\d{1,3}(?:\.\d{1,3}){3}",
        )
        log = {"__ext_json": '{"http":{"client":{"ip":"10.20.30.40"}}}'}
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[log],
            fields=["__ext_json"],
        )
        self.assertEqual(len(result["__ext_json"]), 1)
        self.assertEqual(result["__ext_json"][0]["rule_id"], rule.id)
        handler = DesensitizeHandler([build_rule_config(rule.id, "__ext_json")])
        self.assertEqual(
            handler.transform_dict({"__ext_json": log["__ext_json"]}),
            {"__ext_json": '{"http":{"client":{"ip":"[IP]"}}}'},
        )

    def test_json_string_subpath_field_not_recommended(self):
        """JSON 字符串内部子路径在执行阶段不可寻址，不应推荐。"""
        self._create_rule(
            "json-string-subpath",
            ["__ext_json.http.client"],
            match_pattern=r"^\d{1,3}(?:\.\d{1,3}){3}$",
        )
        log = {"__ext_json": '{"http":{"client":{"ip":"10.20.30.40"}}}'}
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[log],
            fields=["__ext_json.http.client"],
        )
        self.assertEqual(result, {"__ext_json.http.client": []})

    def test_list_field_uses_execution_text(self):
        """列表字段按执行阶段的 str() 文本匹配，双引号 JSON 写法不应推荐。"""
        self._create_rule("list-json-quote", ["a"], match_pattern=r'"x"')
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[{"a": ["x", "y"]}],
            fields=["a"],
        )
        self.assertEqual(result, {"a": []})

        DesensitizeRule.origin_objects.all().delete()
        rule = self._create_rule("list-python-quote", ["a"], match_pattern=r"'x'")
        result = DesensitizeRuleHandler.match_rule(
            space_uid=SPACE_UID,
            logs=[{"a": ["x", "y"]}],
            fields=["a"],
        )
        self.assertEqual(len(result["a"]), 1)
        self.assertEqual(result["a"][0]["rule_id"], rule.id)


class TestSavedConfigEffectiveness(TestCase):
    """已保存配置的执行与预览用例"""

    def setUp(self):
        DesensitizeRule.origin_objects.all().delete()

    def tearDown(self):
        DesensitizeRule.origin_objects.all().delete()

    def _create_rule(self, is_active=True, match_fields=None):
        return DesensitizeRule.objects.create(
            rule_name="phone-rule",
            operator=DesensitizeOperator.TEXT_REPLACE.value,
            params={"template_string": "[IP]"},
            match_pattern=IP_PATTERN,
            match_fields=["phone"] if match_fields is None else match_fields,
            space_uid=SPACE_UID,
            is_public=False,
            is_active=is_active,
        )

    def test_bound_rule_config_dropped_when_match_fields_differ(self):
        """字段不在规则声明范围内时，已保存配置不进入执行阶段。"""
        rule = self._create_rule()
        handler = DesensitizeHandler([build_rule_config(rule.id, "__ext_json.http.client")])
        self.assertEqual(handler.field_rule_mapping, {})
        self.assertEqual(handler.rules, [])

    def test_inactive_rule_config_is_dropped(self):
        rule = self._create_rule(is_active=False)
        handler = DesensitizeHandler([build_rule_config(rule.id, "__ext_json.http.client")])
        self.assertEqual(handler.field_rule_mapping, {})
        self.assertEqual(handler.rules, [])

    def test_missing_rule_config_is_dropped(self):
        handler = DesensitizeHandler([build_rule_config(999999, "__ext_json.http.client")])
        self.assertEqual(handler.field_rule_mapping, {})
        self.assertEqual(handler.rules, [])

    def test_config_without_rule_id_unaffected(self):
        handler = DesensitizeHandler([build_rule_config(0, "serverIp")])
        self.assertEqual(set(handler.field_rule_mapping), {"serverIp"})
        self.assertEqual(handler.transform_dict({"serverIp": "10.20.30.40"}), {"serverIp": "[IP]"})

    def test_sort_index_order_preserved(self):
        configs = [
            build_rule_config(0, "serverIp", sort_index=2),
            build_rule_config(0, "serverIp", sort_index=0),
        ]
        handler = DesensitizeHandler(configs)
        self.assertEqual(
            [config["sort_index"] for config in handler.field_rule_mapping["serverIp"]],
            [0, 2],
        )

    def test_transform_dict_parent_rule_applies_to_child_path(self):
        rule = self._create_rule(match_fields=["__ext_json.http.client"])
        handler = DesensitizeHandler([build_rule_config(rule.id, "__ext_json.http.client")])
        result = handler.transform_dict({"__ext_json.http.client.ip": "10.20.30.40"})
        self.assertEqual(result, {"__ext_json.http.client.ip": "[IP]"})

    def test_preview_masks_object_parent_with_bound_rule(self):
        """预览链路按最新规则范围执行，父路径字段仍返回脱敏值。"""
        rule = self._create_rule(match_fields=["__ext_json.http.client"])
        result = DesensitizeRuleHandler.preview(
            logs=[{"__ext_json": {"http": {"client": {"ip": "10.20.30.40"}}}}],
            field_configs=[{"field_name": "__ext_json.http.client", "rules": [{"rule_id": rule.id}]}],
            text_fields=[],
        )
        self.assertEqual(result, {"__ext_json.http.client": ['{"ip": "[IP]"}']})

    def test_rule_scope_change_stops_existing_binding(self):
        """先绑定 A，再把规则范围改为 B：A 的历史绑定不再执行。"""
        rule = self._create_rule()
        config = build_rule_config(rule.id, "phone")
        handler = DesensitizeHandler([config])
        self.assertEqual(handler.transform_dict({"phone": "10.20.30.40"}), {"phone": "[IP]"})

        DesensitizeRule.objects.filter(id=rule.id).update(match_fields=["serverIp"])

        handler = DesensitizeHandler([config])
        self.assertEqual(handler.field_rule_mapping, {})
        self.assertEqual(handler.rules, [])
        self.assertEqual(handler.transform_dict({"phone": "10.20.30.40"}), {"phone": "10.20.30.40"})
        preview = DesensitizeRuleHandler.preview(
            [{"phone": "10.20.30.40"}],
            [{"field_name": "phone", "rules": [{"rule_id": rule.id}]}],
            [],
        )
        self.assertEqual(preview, {"phone": ["10.20.30.40"]})

    def test_pattern_only_rule_unaffected_by_scope_check(self):
        """规则未声明字段范围时，执行阶段不做范围校验。"""
        rule = self._create_rule(match_fields=[])
        handler = DesensitizeHandler([build_rule_config(rule.id, "phone")])
        self.assertEqual(set(handler.field_rule_mapping), {"phone"})
        self.assertEqual(handler.transform_dict({"phone": "10.20.30.40"}), {"phone": "[IP]"})

from django.test import SimpleTestCase

from apps.log_clustering.exceptions import QuixClusteringParamsInvalidException
from apps.log_clustering.handlers.quix.adapter import (
    build_binding,
    build_clustering_config,
    convert_filter_rules,
)
from apps.log_clustering.models import LogClusteringRuntime

KAFKA_BINDING = {
    "cluster_ref": "quix-e2e",
    "input_topic": "lc-task-in",
    "output_topic": "lc-task-out",
    "consumer_group": "lc-task-worker",
    "result_group": "lc-task-result",
    "partitions": 2,
    "retention_ms": 604800000,
    "recovery_window_ms": 86400000,
    "source_namespace": "test-namespace",
    "mapping_revision": "log-v1",
}


class TestConvertFilterRules(SimpleTestCase):
    def test_converts_all_supported_ops_and_conditions(self):
        rules = [
            {"fields_name": "level", "op": "=", "value": ["ERROR", "WARN"], "logic_operator": "and"},
            {"fields_name": "level", "op": "!=", "value": ["DEBUG"], "logic_operator": "AND"},
            {"fields_name": "log", "op": "contains", "value": ["timeout"], "logic_operator": "or"},
            {"fields_name": "log", "op": "not contains", "value": "retry", "logic_operator": None},
        ]

        self.assertEqual(
            convert_filter_rules(rules),
            [
                {"key": "level", "method": "eq", "value": ["ERROR", "WARN"], "condition": ""},
                {"key": "level", "method": "neq", "value": ["DEBUG"], "condition": "and"},
                {"key": "log", "method": "include", "value": ["timeout"], "condition": "or"},
                {"key": "log", "method": "exclude", "value": ["retry"], "condition": "and"},
            ],
        )

    def test_like_patterns_map_to_all_eight_methods(self):
        for op, positive in (("LIKE", True), ("NOT LIKE", False)):
            for pattern, expected in (
                ("error", "eq" if positive else "neq"),
                ("%error%", "include" if positive else "exclude"),
                ("error%", "starts_with" if positive else "not_starts_with"),
                ("%error", "ends_with" if positive else "not_ends_with"),
            ):
                with self.subTest(op=op, pattern=pattern):
                    result = convert_filter_rules([{"fields_name": "log", "op": op, "value": [pattern]}])
                    self.assertEqual(result, [{"key": "log", "method": expected, "value": ["error"], "condition": ""}])

    def test_prefix_suffix_operators(self):
        for op in ("starts_with", "not_starts_with", "ends_with", "not_ends_with"):
            with self.subTest(op=op):
                self.assertEqual(
                    convert_filter_rules([{"fields_name": "log", "op": op, "value": "x"}])[0]["method"], op
                )

    def test_like_values_preserve_literal_content_and_grouping(self):
        rules = [
            {"fields_name": "log", "op": "LIKE", "value": ["% error %", "%warn'%"]},
            {"fields_name": "log", "op": "NOT LIKE", "value": ["debug%", "trace%"], "logic_operator": "or"},
        ]
        result = convert_filter_rules(rules)
        self.assertEqual(result[0]["value"], [" error ", "warn'"])
        self.assertEqual(
            result[1], {"key": "log", "method": "not_starts_with", "value": ["debug", "trace"], "condition": "or"}
        )
        self.assertEqual(rules[0]["value"], ["% error %", "%warn'%"])

    def test_unsupported_like_patterns_are_rejected_without_reinterpretation(self):
        for values in (["er%ror"], ["err_r"], [r"error\%"], ["%"], ["%%error"], ["error%", "%warn"]):
            for op in ("LIKE", "NOT LIKE"):
                with self.subTest(values=values, op=op), self.assertRaises(QuixClusteringParamsInvalidException):
                    convert_filter_rules([{"fields_name": "log", "op": op, "value": values}])

    def test_empty_rules_mean_all_logs(self):
        self.assertEqual(convert_filter_rules([]), [])
        self.assertEqual(convert_filter_rules(None), [])

    def test_unsupported_rules_are_rejected(self):
        invalid_rules = [
            [{"fields_name": "log", "op": "LIKE", "value": ["er%ror"]}],
            [{"fields_name": "", "op": "=", "value": ["ERROR"]}],
            [{"fields_name": "level", "op": "=", "value": []}],
            [
                {"fields_name": "level", "op": "=", "value": ["ERROR"]},
                {"fields_name": "level", "op": "=", "value": ["WARN"], "logic_operator": "xor"},
            ],
        ]
        for rules in invalid_rules:
            with self.subTest(rules=rules), self.assertRaises(QuixClusteringParamsInvalidException):
                convert_filter_rules(rules)


class TestBuildBinding(SimpleTestCase):
    def test_clustering_config_uses_fixed_threshold_and_ms_timestamp(self):
        config = build_clustering_config("log", [{"fields_name": "level", "op": "=", "value": ["ERROR"]}])

        self.assertEqual(config["distance_threshold"], "0.5")
        self.assertEqual(config["input_mapping"], {"log": "log", "timestamp": "dtEventTimeStamp"})
        self.assertEqual(config["log_filter"][0]["method"], "eq")

    def test_clustering_field_is_required(self):
        with self.assertRaises(QuixClusteringParamsInvalidException):
            build_clustering_config("", [])

    def test_binding_comes_from_runtime_facts(self):
        state_index = "log-clustering-42-state"
        runtime = LogClusteringRuntime(
            index_set_id=42,
            bkfara_task_id="task-uuid",
            generation=1,
            input_revision=3,
            kafka_binding=KAFKA_BINDING,
            state_index=state_index,
        )
        config = build_clustering_config("log", [])

        binding = build_binding(runtime, config, max_message_bytes=1048576)

        self.assertEqual(
            binding,
            {
                "task_id": "task-uuid",
                "index_id": "42",
                "generation": 1,
                "config_revision": 3,
                "kafka": KAFKA_BINDING,
                "log_filter": [],
                "input_mapping": {"log": "log", "timestamp": "dtEventTimeStamp"},
                "distance_threshold": "0.5",
                "max_message_bytes": 1048576,
            },
        )

    def test_binding_omits_unset_message_limit(self):
        runtime = LogClusteringRuntime(index_set_id=1, kafka_binding=KAFKA_BINDING)

        self.assertNotIn("max_message_bytes", build_binding(runtime, build_clustering_config("log", [])))


class TestNestedNegativeFilterCompatibility(SimpleTestCase):
    def test_keeps_missing_field_branch_inside_its_original_condition(self):
        conditions = [
            {"fields_name": "category", "op": "=", "value": "wanted"},
            {"fields_name": "meta.disabled", "op": "!=", "value": ["yes", "unknown"], "logic_operator": "and"},
            {"fields_name": "labels.name", "op": "not contains", "value": "fixture", "logic_operator": "or"},
            {"fields_name": "info.partition", "op": "not_starts_with", "value": "tmp-", "logic_operator": "and"},
        ]

        converted = convert_filter_rules(conditions)

        self.assertEqual(converted[0], {"key": "category", "method": "eq", "value": ["wanted"], "condition": ""})
        for pos, method, values in (
            (1, "neq", ["yes", "unknown"]),
            (2, "exclude", ["fixture"]),
            (3, "not_starts_with", ["tmp-"]),
        ):
            condition = conditions[pos]
            key = condition["fields_name"]
            self.assertEqual(
                converted[pos],
                {
                    "condition": condition["logic_operator"],
                    "rules": [
                        {"key": key, "method": "not_exists", "value": [], "condition": ""},
                        {"key": key, "method": method, "value": values, "condition": "or"},
                    ],
                },
            )

    def test_legacy_not_like_is_grouped_using_the_resolved_method(self):
        for pattern, method in (
            ("token", "neq"),
            ("%token%", "exclude"),
            ("token%", "not_starts_with"),
            ("%token", "not_ends_with"),
        ):
            with self.subTest(pattern=pattern):
                key = "info.name"
                positive = convert_filter_rules([{"fields_name": key, "op": "LIKE", "value": pattern}])[0]
                negative = convert_filter_rules([{"fields_name": key, "op": "NOT LIKE", "value": pattern}])[0]
                self.assertNotIn("rules", positive)
                self.assertEqual(positive["value"], ["token"])
                self.assertEqual(negative["condition"], "")
                self.assertEqual(
                    negative["rules"],
                    [
                        {"key": key, "method": "not_exists", "value": [], "condition": ""},
                        {"key": key, "method": method, "value": ["token"], "condition": "or"},
                    ],
                )

    def test_top_level_is_strict_and_explicit_boolean_can_override_default(self):
        top = {"fields_name": "label", "op": "!=", "value": "discard"}
        nested = {**top, "fields_name": "meta.label", "match_missing": False}
        self.assertEqual(convert_filter_rules([top])[0]["method"], "neq")
        self.assertEqual(convert_filter_rules([nested])[0]["method"], "neq")
        self.assertEqual(convert_filter_rules([{**top, "match_missing": True}])[0]["rules"][0]["method"], "not_exists")
        for rule in ({**top, "match_missing": "false"}, {**top, "match_missing": True, "op": "="}):
            with self.subTest(rule=rule), self.assertRaises(QuixClusteringParamsInvalidException):
                convert_filter_rules([rule])

    def test_leaf_limit_accounts_for_expansion(self):
        negative = {"fields_name": "meta.label", "op": "not_ends_with", "value": "suffix"}
        positive = {"fields_name": "class", "op": "=", "value": "wanted"}
        self.assertEqual(len(convert_filter_rules([negative] * 25)), 25)
        with self.assertRaises(QuixClusteringParamsInvalidException):
            convert_filter_rules([negative] * 25 + [positive])
        self.assertEqual(len(convert_filter_rules([positive] * 50)), 50)
        with self.assertRaises(QuixClusteringParamsInvalidException):
            convert_filter_rules([positive] * 51)

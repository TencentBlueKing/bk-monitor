"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import re
from unittest import TestCase
from unittest.mock import patch

import promql_parser

from monitor_web.k8s.core.meta import load_resource_meta
from monitor_web.k8s.resources import ResourceTrendResource
from monitor_web.tests.k8s.test_promql_query_optimization import (
    BIZ_ID,
    CLUSTER_ID,
    END_TS,
    LAST_MINUTE_MS,
    SEVEN_DAYS,
    _raw_series,
)

CPU = "container_cpu_usage_seconds_total"
NETWORK = "nw_container_network_receive_bytes_total"


def selectors(promql):
    result = []

    def visit(node):
        if isinstance(node, promql_parser.VectorSelector):
            result.append({matcher.name: matcher.value for matcher in node.matchers.matchers})
        return True

    promql_parser.walk(promql_parser.parse(promql), visit)
    return result


class TestResourceTrendBatching(TestCase):
    def setUp(self):
        self.enterContext(patch("api.kubernetes.default.GetClusterInfoFromBcsSpaceResource.request", return_value={}))
        self.enterContext(
            patch("monitor_web.k8s.resources.GetScenarioMetric.request", return_value={"unit": "", "name": "Metric"})
        )
        self.uq = self.enterContext(
            patch("api.unify_query.default.QueryDataByPromqlResource.perform_request", return_value={"series": []})
        )

    def trend(self, resources, column=CPU, resource_type="workload", **kwargs):
        self.uq.reset_mock()
        return ResourceTrendResource().perform_request(
            {
                "bk_biz_id": BIZ_ID,
                "bcs_cluster_id": CLUSTER_ID,
                "resource_list": resources,
                "resource_type": resource_type,
                "column": column,
                "scenario": "performance",
                "start_time": END_TS - SEVEN_DAYS,
                "end_time": END_TS,
                "method": "max",
                "filter_dict": {},
                **kwargs,
            }
        )

    def test_workload_names_only_merge_inside_the_same_namespace_and_kind(self):
        names = [f"job-{i}.v1" for i in range(40)]
        resources = [f"first|Deployment:{name}" for name in names]
        self.trend(resources + resources)
        self.uq.assert_called_once()
        [matcher] = selectors(self.uq.call_args.args[0]["promql"])
        self.assertEqual((matcher["namespace"], matcher["workload_kind"]), ("first", "Deployment"))
        for name in names:
            self.assertRegex(name, matcher["workload_name"])
        self.assertIsNone(re.fullmatch(matcher["workload_name"], "job-0xv1"))

        self.trend(
            resources + ["first|StatefulSet:db", "second|Deployment:web"],
            filter_dict={"namespace": ["first", "second"]},
        )
        self.uq.assert_called_once()
        promql = self.uq.call_args.args[0]["promql"]
        self.assertEqual(promql.count('namespace=~"^(first|second)$"'), 3)
        self.assertEqual(
            [(s["namespace"], s["workload_kind"], s["workload_name"]) for s in selectors(promql)],
            [
                ("first", "Deployment", matcher["workload_name"]),
                ("first", "StatefulSet", "db"),
                ("second", "Deployment", "web"),
            ],
        )

    def test_grouped_workload_filters_only_apply_to_workload_sides_of_joins(self):
        for column in ("kube_pod_cpu_limits_ratio", "container_mem_utilization_percentage"):
            with self.subTest(column=column):
                self.trend(["ns|Deployment:app", "ns|Deployment:worker"], column)
                self.uq.assert_called_once()
                matchers = selectors(self.uq.call_args.args[0]["promql"])
                self.assertTrue(all(m["bcs_cluster_id"] == CLUSTER_ID for m in matchers))
                self.assertEqual(
                    [
                        (m["namespace"], m["workload_kind"], m["workload_name"])
                        for m in matchers
                        if "workload_name" in m
                    ],
                    [("ns", "Deployment", "^(app|worker)$")] * 2,
                )
                self.assertTrue(all(("workload_kind" in m) == ("workload_name" in m) for m in matchers))

    def test_workload_results_keep_one_namespace_prefix_across_batches(self):
        def row(index, value):
            dimensions = {"namespace": f"ns-{index}", "workload_kind": "Deployment", "workload_name": "app"}
            return _raw_series(dimensions, [[value, LAST_MINUTE_MS]])

        resources = [f"ns-{i}|Deployment:app" for i in range(21)]
        for scope in (None, object()):
            meta = load_resource_meta("workload", BIZ_ID, CLUSTER_ID)
            meta.federated_resource_filter = scope
            self.uq.side_effect = [{"series": [row(0, 1)]}, {"series": [row(20, 0)]}]
            with patch("monitor_web.k8s.resources.load_resource_meta", return_value=meta):
                result = self.trend(resources)
            self.assertEqual(
                [(r["resource_name"], r[CPU]["datapoints"]) for r in result],
                [(resources[0], [[1, LAST_MINUTE_MS]]), (resources[-1], [[0, LAST_MINUTE_MS]])],
            )

    def test_query_list_counts_every_metric_selector_and_preserves_inner_expressions(self):
        for column, size, expected in (
            (CPU, 40, [20, 20]),
            ("container_cpu_cfs_throttled_ratio", 11, [20, 2]),
            ("kube_pod_cpu_requests_ratio", 7, [18, 3]),
            ("kube_pod_memory_limits_ratio", 5, [20, 5]),
            ("container_mem_utilization_percentage", 3, [18, 9]),
        ):
            with self.subTest(column=column):
                resources = [f"ns-{i}|Deployment:app" for i in range(size)]
                self.assertEqual(self.trend(resources, column), [])
                queries = [call.args[0] for call in self.uq.call_args_list]
                self.assertEqual([len(selectors(q["promql"])) for q in queries], expected)
                for query in queries:
                    self.assertEqual(query["step"], "60s")
                    self.assertEqual(int(query["end"]), LAST_MINUTE_MS // 1000)
                    self.assertEqual(int(query["end"]) - int(query["start"]), 120)
                    if column == CPU:
                        self.assertIn("[1m])[7d:1m]", query["promql"])

    def test_related_resources_use_their_own_selector_cost_and_retain_empty_ids(self):
        for resource_type, column, size, expected in (
            ("pod", "container_memory_working_set_bytes", 11, [20, 2]),
            ("container", "kube_pod_cpu_limits_ratio", 5, [20, 5]),
            ("service", NETWORK, 11, [20, 2]),
            ("ingress", NETWORK, 7, [18, 3]),
        ):
            with self.subTest(resource_type=resource_type):
                resources = [f"ns|pod-{i}:app" if resource_type == "container" else f"ns-{i}|app" for i in range(size)]
                result = self.trend(resources, column, resource_type)
                self.assertEqual([r["resource_name"] for r in result], resources)
                self.assertTrue(all(r[column]["datapoints"] == [] for r in result))
                self.assertEqual([len(selectors(c.args[0]["promql"])) for c in self.uq.call_args_list], expected)

    def test_only_complete_batches_confirm_empty_ids_and_legacy_names_are_unique_across_batches(self):
        def row(index, value, offset=0):
            return _raw_series({"namespace": f"ns-{index}", "pod_name": "app"}, [[value, LAST_MINUTE_MS - offset]])

        self.uq.side_effect = [
            {"series": [row(0, 1)]},
            {"series": [row(20, 0), row(20, 9, 60000)], "is_partial": True},
        ]
        resources = [f"ns-{i}|app" for i in range(22)]
        result = self.trend([*resources, "app"], resource_type="pod")
        values = {r["resource_name"]: r[CPU]["datapoints"] for r in result}
        self.assertEqual(set(values), set(resources[:21]))
        self.assertEqual(values["ns-0|app"], [[1, LAST_MINUTE_MS]])
        self.assertEqual(values["ns-1|app"], [])
        self.assertEqual(values["ns-20|app"], [[0, LAST_MINUTE_MS]])

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import datetime
from types import SimpleNamespace
from unittest import mock

import pytest

from apm.constants import AIDEV_APP_PREFIX
from apm.core.discover.base import exists_field
from apm.core.discover.node import NodeDiscover
from apm.models import ApmTopoDiscoverRule, TopoNode
from constants.apm import TelemetryDataType

BK_BIZ_ID = 2
APP_NAME = "demo_app"
AIDEV_APP_NAME = f"{AIDEV_APP_PREFIX}_demo"
SERVICE_NAME = "demo-service"
BCS_CLUSTER_ID = "BCS-K8S-DEMO"
NAMESPACE = "demo-namespace"
POD_NAME = "demo-service-0"
WORKLOAD_TYPE = "StatefulSet"
WORKLOAD_NAME = "demo-service"


class FakeQuerySet:
    def __init__(self, items, manager=None):
        self.items = items
        self.manager = manager

    def values(self, *fields):
        return [
            {field: (item[field].copy() if isinstance(item[field], dict | list) else item[field]) for field in fields}
            for item in self.items
        ]

    def count(self):
        return len(self.items)

    def delete(self):
        self.items.clear()

    def update(self, **kwargs):
        if self.manager is not None:
            self.manager.update_calls.append(([item["id"] for item in self.items], kwargs))
        for item in self.items:
            item.update(kwargs)
        return len(self.items)

    def order_by(self, *_fields):
        return self

    def values_list(self, *fields, flat=False):
        if flat:
            field = fields[0]
            return [item[field] for item in self.items]
        return [tuple(item[field] for field in fields) for item in self.items]


class FakeTopoNode:
    EXPIRED_DAYS = NodeDiscover.model.EXPIRED_DAYS
    objects = None

    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class FakeTopoNodeManager:
    def __init__(self, nodes):
        self.nodes = {node["topo_key"]: node for node in nodes}
        self.bulk_update_calls = []
        self.update_calls = []

    def filter(self, **kwargs):
        if any(key.endswith("__lte") for key in kwargs):
            return FakeQuerySet([], manager=self)

        matched_nodes = []
        for node in self.nodes.values():
            matched = True
            for key, value in kwargs.items():
                if key.endswith("__in"):
                    field_name = key[:-4]
                    if node.get(field_name) not in value:
                        matched = False
                        break
                elif node.get(key) != value:
                    matched = False
                    break
            if matched:
                matched_nodes.append(node)
        return FakeQuerySet(matched_nodes, manager=self)

    def bulk_update(self, instances, fields, batch_size=None):
        self.bulk_update_calls.append(([instance.topo_key for instance in instances], list(fields)))
        for instance in instances:
            node = self.nodes[instance.topo_key]
            for field in fields:
                node[field] = getattr(instance, field)

    def bulk_create(self, instances, batch_size=None):
        for instance in instances:
            node = instance.__dict__.copy()
            node.setdefault("id", len(self.nodes) + 1)
            self.nodes[node["topo_key"]] = node


class FakeBCSPod:
    objects = None


class FakeBCSPodManager:
    def __init__(self, pods):
        self.pods = pods
        self.filter_calls = []

    def filter(self, **kwargs):
        self.filter_calls.append(kwargs)
        matched_pods = [
            pod
            for pod in self.pods
            if pod["bk_biz_id"] == kwargs["bk_biz_id"]
            and pod["bcs_cluster_id"] in kwargs["bcs_cluster_id__in"]
            and pod["namespace"] in kwargs["namespace__in"]
            and pod["name"] in kwargs["name__in"]
        ]
        return FakeQuerySet(matched_pods)


def build_rules():
    return [ApmTopoDiscoverRule(bk_biz_id=0, app_name="", **rule) for rule in ApmTopoDiscoverRule.COMMON_RULE]


def build_topo_node(extra_data, platform=None, source=None, app_name=APP_NAME):
    return {
        "id": 1,
        "bk_biz_id": BK_BIZ_ID,
        "app_name": app_name,
        "topo_key": SERVICE_NAME,
        "extra_data": extra_data,
        "platform": platform or {},
        "system": [],
        "sdk": [],
        "source": source or [TelemetryDataType.TRACE.value],
    }


def build_bcs_pod():
    return {
        "bk_biz_id": BK_BIZ_ID,
        "bcs_cluster_id": BCS_CLUSTER_ID,
        "namespace": NAMESPACE,
        "name": POD_NAME,
        "workload_type": WORKLOAD_TYPE,
        "workload_name": WORKLOAD_NAME,
    }


def build_k8s_other_span():
    return {
        "attributes": {
            "apdex_type": "satisfied",
            "rpc.namespace": NAMESPACE,
            "rpc.env_name": "demo_env",
            "tableName": "DemoTable",
        },
        "elapsed_time": 18342,
        "end_time": 1782385804631576,
        "kind": 3,
        "links": [],
        "parent_span_id": "",
        "resource": {
            "bk.instance.id": f"java:{SERVICE_NAME}:",
            "k8s.bcs.cluster.id": BCS_CLUSTER_ID,
            "k8s.namespace.name": NAMESPACE,
            "k8s.pod.ip": "127.0.0.1",
            "k8s.pod.name": POD_NAME,
            "net.host.ip": "127.0.0.1",
            "net.host.name": SERVICE_NAME,
            "net.host.port": "0",
            "service.name": SERVICE_NAME,
            "telemetry.sdk.language": "java",
            "telemetry.sdk.name": "opentelemetry",
            "telemetry.sdk.version": "1.24.0",
        },
        "span_id": "a7f15b24146d8c1c",
        "span_name": "tcaplus",
        "start_time": 1782385804613234,
        "status": {"code": 2, "message": ""},
        "time": "1782385808000",
        "trace_id": "4bc0c0a20ea0cd49a8ce239c9684553c",
        "trace_state": "",
    }


def build_other_span_without_platform():
    span = build_k8s_other_span()
    for key in ["k8s.bcs.cluster.id", "k8s.namespace.name", "k8s.pod.ip", "k8s.pod.name", "net.host.ip"]:
        span["resource"].pop(key)
    return span


def build_llm_span(attributes, sdk_name="opentelemetry"):
    span = build_other_span_without_platform()
    span["attributes"].update(attributes)
    span["resource"]["telemetry.sdk.name"] = sdk_name
    return span


def build_component_span():
    """DB 类 Span 归为组件，发现组件时会连带重写所在服务节点的 extra_data。"""
    span = build_other_span_without_platform()
    span["attributes"].update({"db.system": "redis", "db.operation": "GET"})
    return span


def run_discover(existing_node, spans, pods=None, discover_cls=NodeDiscover, app_name=APP_NAME, topo_manager=None):
    if isinstance(spans, dict):
        spans = [spans]

    nodes = [] if existing_node is None else [existing_node]
    topo_manager = topo_manager if topo_manager is not None else FakeTopoNodeManager(nodes)
    pod_manager = FakeBCSPodManager([build_bcs_pod()] if pods is None else pods)
    FakeTopoNode.objects = topo_manager
    FakeBCSPod.objects = pod_manager

    with (
        mock.patch("apm.core.discover.node.TopoNode", FakeTopoNode),
        mock.patch("apm.core.discover.node.BCSPod", FakeBCSPod),
        mock.patch.object(discover_cls, "model", FakeTopoNode),
        mock.patch.object(discover_cls, "_validate_bk_biz_id", return_value=BK_BIZ_ID),
        mock.patch.object(ApmTopoDiscoverRule, "get_application_rule", return_value=build_rules()),
    ):
        discover_cls(BK_BIZ_ID, app_name).discover(spans)

    return topo_manager.nodes[SERVICE_NAME], pod_manager


def assert_k8s_workload(platform):
    workload = platform["workloads"][0]
    assert platform["name"] == ApmTopoDiscoverRule.APM_TOPO_PLATFORM_K8S
    assert workload["bcs_cluster_id"] == BCS_CLUSTER_ID
    assert workload["namespace"] == NAMESPACE
    assert workload["kind"] == WORKLOAD_TYPE
    assert workload["name"] == WORKLOAD_NAME
    assert isinstance(workload["updated_at"], int)


def test_existing_other_topo_node_updates_k8s_workloads():
    existing_node = build_topo_node(
        {
            "category": ApmTopoDiscoverRule.APM_TOPO_CATEGORY_OTHER,
            "kind": ApmTopoDiscoverRule.TOPO_SERVICE,
            "predicate_value": None,
            "service_language": "java",
        }
    )

    topo_node, pod_manager = run_discover(existing_node, build_k8s_other_span())

    assert pod_manager.filter_calls[-1]["name__in"] == {POD_NAME}
    assert topo_node["extra_data"]["category"] == ApmTopoDiscoverRule.APM_TOPO_CATEGORY_OTHER
    assert topo_node["source"] == [TelemetryDataType.TRACE.value]
    assert topo_node["sdk"] == [
        {"name": "opentelemetry", "extra_data": {"resource.telemetry.sdk.name": "opentelemetry"}}
    ]
    assert_k8s_workload(topo_node["platform"])


def test_pending_other_topo_node_update_merges_later_k8s_platform():
    existing_node = build_topo_node(
        {
            "category": ApmTopoDiscoverRule.APM_TOPO_CATEGORY_OTHER,
            "kind": ApmTopoDiscoverRule.TOPO_SERVICE,
            "predicate_value": None,
            "service_language": "java",
        }
    )

    topo_node, _ = run_discover(
        existing_node,
        [build_other_span_without_platform(), build_k8s_other_span()],
    )

    assert_k8s_workload(topo_node["platform"])


def test_existing_non_other_topo_node_is_not_downgraded_by_other_span():
    rpc_extra_data = {
        "category": ApmTopoDiscoverRule.APM_TOPO_CATEGORY_RPC,
        "kind": ApmTopoDiscoverRule.TOPO_SERVICE,
        "predicate_value": "grpc",
        "service_language": "java",
    }
    existing_node = build_topo_node(rpc_extra_data, source=[TelemetryDataType.METRIC.value])

    topo_node, _ = run_discover(existing_node, build_k8s_other_span())

    assert topo_node["extra_data"] == rpc_extra_data
    assert topo_node["source"] == [TelemetryDataType.METRIC.value, TelemetryDataType.TRACE.value]
    assert_k8s_workload(topo_node["platform"])


def test_existing_non_other_topo_node_is_not_downgraded_by_incomplete_other_span():
    rpc_extra_data = {
        "category": ApmTopoDiscoverRule.APM_TOPO_CATEGORY_RPC,
        "kind": ApmTopoDiscoverRule.TOPO_SERVICE,
        "predicate_value": "grpc",
        "service_language": "java",
    }
    existing_platform = {
        "name": ApmTopoDiscoverRule.APM_TOPO_PLATFORM_K8S,
        "extra_data": {},
        "workloads": [
            {
                "bcs_cluster_id": BCS_CLUSTER_ID,
                "namespace": NAMESPACE,
                "kind": WORKLOAD_TYPE,
                "name": WORKLOAD_NAME,
                "updated_at": 1782385800,
            }
        ],
    }
    existing_node = build_topo_node(rpc_extra_data, platform=existing_platform, source=[TelemetryDataType.METRIC.value])

    topo_node, _ = run_discover(existing_node, build_other_span_without_platform())

    assert topo_node["extra_data"] == rpc_extra_data
    assert topo_node["source"] == [TelemetryDataType.METRIC.value, TelemetryDataType.TRACE.value]
    assert topo_node["platform"] == existing_platform


def test_existing_other_topo_node_keeps_platform_when_span_has_no_platform_fields():
    existing_platform = {
        "name": ApmTopoDiscoverRule.APM_TOPO_PLATFORM_K8S,
        "extra_data": {},
        "workloads": [
            {
                "bcs_cluster_id": BCS_CLUSTER_ID,
                "namespace": NAMESPACE,
                "kind": WORKLOAD_TYPE,
                "name": WORKLOAD_NAME,
                "updated_at": 1782385800,
            }
        ],
    }
    existing_node = build_topo_node(
        {
            "category": ApmTopoDiscoverRule.APM_TOPO_CATEGORY_OTHER,
            "kind": ApmTopoDiscoverRule.TOPO_SERVICE,
            "predicate_value": None,
            "service_language": "java",
        },
        platform=existing_platform,
    )

    topo_node, _ = run_discover(existing_node, build_other_span_without_platform())

    assert topo_node["platform"] == existing_platform


@pytest.mark.parametrize(
    ("app_name", "attributes", "product"),
    [
        (APP_NAME, {"gen_ai.operation.name": "chat"}, "default"),
        (APP_NAME, {"gen_ai.system": "trpc.go.agent"}, "default"),
        (APP_NAME, {"gen_ai.span.kind": "LLM"}, "agentlens"),
        (APP_NAME, {"langfuse.observation.type": "generation"}, "langfuse"),
        (AIDEV_APP_NAME, {"traceloop.span.kind": "workflow"}, "aidev"),
        (AIDEV_APP_NAME, {"langfuse.observation.type": "generation"}, "aidev"),
    ],
)
def test_discovers_llm_product(app_name, attributes, product):
    existing_node = build_topo_node(
        {
            "category": ApmTopoDiscoverRule.APM_TOPO_CATEGORY_OTHER,
            "kind": ApmTopoDiscoverRule.TOPO_SERVICE,
            "predicate_value": None,
            "service_language": "python",
        },
        app_name=app_name,
    )

    topo_node, _ = run_discover(existing_node, build_llm_span(attributes), app_name=app_name)

    assert topo_node["extra_data"]["llm"]["product"] == product
    assert isinstance(topo_node["extra_data"]["llm"]["updated_at"], int)


def test_galileo_reuses_existing_sdk_field():
    existing_node = build_topo_node(
        {
            "category": ApmTopoDiscoverRule.APM_TOPO_CATEGORY_OTHER,
            "kind": ApmTopoDiscoverRule.TOPO_SERVICE,
            "predicate_value": None,
            "service_language": "go",
        }
    )

    topo_node, _ = run_discover(
        existing_node,
        build_llm_span({"gen_ai.operation.name": "invoke_agent"}, sdk_name="galileo"),
    )

    assert topo_node["extra_data"]["llm"]["product"] == "default"
    assert topo_node["sdk"][0]["name"] == "galileo"


def test_existing_rpc_node_adds_llm_metadata_from_later_discovery():
    existing_node = build_topo_node(
        {
            "category": ApmTopoDiscoverRule.APM_TOPO_CATEGORY_RPC,
            "kind": ApmTopoDiscoverRule.TOPO_SERVICE,
            "predicate_value": "grpc",
            "service_language": "go",
        }
    )

    topo_node, _ = run_discover(
        existing_node,
        build_llm_span({"gen_ai.operation.name": "invoke_agent"}, sdk_name="galileo"),
    )

    assert topo_node["extra_data"]["category"] == ApmTopoDiscoverRule.APM_TOPO_CATEGORY_RPC
    assert topo_node["extra_data"]["llm"]["product"] == "default"


def test_llm_metadata_survives_discovery_batches():
    existing_node = build_topo_node(
        {
            "category": ApmTopoDiscoverRule.APM_TOPO_CATEGORY_RPC,
            "kind": ApmTopoDiscoverRule.TOPO_SERVICE,
            "predicate_value": "grpc",
            "service_language": "python",
        }
    )
    rpc_span = build_llm_span({"rpc.system": "grpc"})
    agentlens_span = build_llm_span({"gen_ai.span.kind": "AGENT"})

    for ordered_spans in ([agentlens_span, rpc_span], [rpc_span, agentlens_span]):
        topo_node, _ = run_discover(
            build_topo_node(existing_node["extra_data"].copy()),
            ordered_spans,
        )
        assert topo_node["extra_data"]["category"] == ApmTopoDiscoverRule.APM_TOPO_CATEGORY_RPC
        assert topo_node["extra_data"]["llm"]["product"] == "agentlens"


def test_unchanged_topo_node_metadata_only_refreshes_heartbeat():
    """节点元数据未发生变化时跳过全字段 bulk_update，仅通过 update 刷新 updated_at 心跳。"""
    existing_node = {
        **build_topo_node(
            {
                "category": ApmTopoDiscoverRule.APM_TOPO_CATEGORY_OTHER,
                "kind": ApmTopoDiscoverRule.TOPO_SERVICE,
                "predicate_value": None,
                "service_language": "java",
            }
        ),
        "sdk": [{"name": "opentelemetry", "extra_data": {"resource.telemetry.sdk.name": "opentelemetry"}}],
        "updated_at": datetime.datetime(2026, 1, 1, 0, 0, 0),
    }
    topo_manager = FakeTopoNodeManager([existing_node])
    run_discover(existing_node, [build_other_span_without_platform()], pods=[], topo_manager=topo_manager)

    assert topo_manager.bulk_update_calls == []
    assert len(topo_manager.update_calls) == 1
    updated_ids, updated_fields = topo_manager.update_calls[0]
    assert updated_ids == [1]
    assert set(updated_fields) == {"updated_at"}
    assert topo_manager.nodes[SERVICE_NAME]["updated_at"] > datetime.datetime(2026, 1, 1, 0, 0, 0)


def test_same_sdk_name_with_changed_extra_data_triggers_bulk_update():
    """同名 Galileo SDK 仅 resource.target 变化时不得因原地修改旧字典误走心跳分支。"""
    existing_node = {
        **build_topo_node(
            {
                "category": ApmTopoDiscoverRule.APM_TOPO_CATEGORY_OTHER,
                "kind": ApmTopoDiscoverRule.TOPO_SERVICE,
                "predicate_value": None,
                "service_language": "go",
            }
        ),
        "sdk": [
            {
                "name": "galileo",
                "extra_data": {
                    "resource.telemetry.sdk.name": "galileo",
                    "resource.target": "platform.module.old_server",
                },
            }
        ],
    }
    span = build_other_span_without_platform()
    span["resource"]["telemetry.sdk.language"] = "go"
    span["resource"]["telemetry.sdk.name"] = "galileo"
    span["resource"]["target"] = "platform.module.new_server"

    topo_manager = FakeTopoNodeManager([existing_node])
    run_discover(existing_node, [span], pods=[], topo_manager=topo_manager)

    assert len(topo_manager.bulk_update_calls) == 1
    assert topo_manager.update_calls == []
    assert topo_manager.nodes[SERVICE_NAME]["sdk"] == [
        {
            "name": "galileo",
            "extra_data": {
                "resource.telemetry.sdk.name": "galileo",
                "resource.target": "platform.module.new_server",
            },
        }
    ]


def test_existing_k8s_workload_without_new_pod_mapping_only_refreshes_heartbeat():
    """已有 K8s workload 且本轮未解析到新增 workload 时，不破坏旧快照 updated_at，仅刷新节点心跳。"""
    existing_platform = {
        "name": ApmTopoDiscoverRule.APM_TOPO_PLATFORM_K8S,
        "extra_data": {
            "resource.k8s.bcs.cluster.id": BCS_CLUSTER_ID,
            "resource.k8s.pod.name": POD_NAME,
            "resource.k8s.namespace.name": NAMESPACE,
        },
        "workloads": [
            {
                "bcs_cluster_id": BCS_CLUSTER_ID,
                "namespace": NAMESPACE,
                "kind": WORKLOAD_TYPE,
                "name": WORKLOAD_NAME,
                "updated_at": 1782385800,
            }
        ],
    }
    existing_node = {
        **build_topo_node(
            {
                "category": ApmTopoDiscoverRule.APM_TOPO_CATEGORY_OTHER,
                "kind": ApmTopoDiscoverRule.TOPO_SERVICE,
                "predicate_value": None,
                "service_language": "java",
            },
            platform=existing_platform,
        ),
        "sdk": [{"name": "opentelemetry", "extra_data": {"resource.telemetry.sdk.name": "opentelemetry"}}],
        "updated_at": datetime.datetime(2026, 1, 1, 0, 0, 0),
    }

    topo_manager = FakeTopoNodeManager([existing_node])
    run_discover(existing_node, [build_k8s_other_span()], pods=[], topo_manager=topo_manager)

    assert topo_manager.bulk_update_calls == []
    assert len(topo_manager.update_calls) == 1
    assert topo_manager.nodes[SERVICE_NAME]["platform"]["workloads"][0]["updated_at"] == 1782385800


def test_llm_metadata_survives_component_span_in_same_batch():
    """同批次里组件 Span 排在 LLM Span 之后时，服务节点上的 LLM 标记不能被一起带走。"""
    existing_node = build_topo_node(
        {
            "category": ApmTopoDiscoverRule.APM_TOPO_CATEGORY_OTHER,
            "kind": ApmTopoDiscoverRule.TOPO_SERVICE,
            "predicate_value": None,
            "service_language": "python",
        }
    )

    topo_node, _ = run_discover(existing_node, [build_llm_span({"gen_ai.span.kind": "AGENT"}), build_component_span()])

    assert topo_node["extra_data"]["llm"]["product"] == "agentlens"


def test_node_discover_tie_breaks_equal_end_time_by_span_id_without_mutating_input() -> None:
    """相同 end_time 时按 span_id 升序决胜（后聚合项覆盖前项），且不原地修改共享入参列表。"""
    rpc_later_id = {
        **build_other_span_without_platform(),
        "span_id": "span-z",
        "end_time": 150_000_000,
        "attributes": {"rpc.system": "grpc"},
    }
    http_earlier_id = {
        **build_other_span_without_platform(),
        "span_id": "span-a",
        "end_time": 150_000_000,
        "attributes": {"http.method": "GET"},
    }
    origin_data = [rpc_later_id, http_earlier_id]

    topo_node, _ = run_discover(None, origin_data, pods=[])

    assert origin_data == [rpc_later_id, http_earlier_id]
    assert topo_node["extra_data"]["category"] == ApmTopoDiscoverRule.APM_TOPO_CATEGORY_RPC
    assert topo_node["extra_data"]["predicate_value"] == "grpc"


def test_exists_field_and_get_match_rule_semantics() -> None:
    """exists_field 单键与多键真值判断，以及 get_match_rule 规则优先级/附加条件/兜底语义。"""
    span = {
        "attributes": {"http.method": "GET", "rpc.system": ""},
        "resource": {"k8s.bcs.cluster.id": BCS_CLUSTER_ID, "k8s.pod.name": POD_NAME},
    }
    assert exists_field(("attributes", "http.method"), None) is False
    assert exists_field(("attributes", "http.method"), span) is True
    assert exists_field(("attributes", "rpc.system"), span) is False
    assert exists_field([("resource", "k8s.bcs.cluster.id"), ("resource", "k8s.pod.name")], span) is True
    assert (
        exists_field(
            [("resource", "k8s.bcs.cluster.id"), ("resource", "k8s.namespace.name"), ("resource", "k8s.pod.name")],
            span,
        )
        is False
    )

    discoverer = NodeDiscover(BK_BIZ_ID, APP_NAME, build_rules())
    rules, other_rule = discoverer.get_rules()
    matched = discoverer.get_match_rule(span, rules, other_rule)
    assert matched.category_id == ApmTopoDiscoverRule.APM_TOPO_CATEGORY_HTTP
    skipped_http = discoverer.get_match_rule(
        span, rules, other_rule, extra_cond=lambda rule: rule.category_id != ApmTopoDiscoverRule.APM_TOPO_CATEGORY_HTTP
    )
    assert skipped_http == other_rule


@pytest.mark.django_db(databases="__all__")
def test_clear_if_overflow_only_deletes_current_app_nodes():
    """超量淘汰只删除当前应用最旧的节点，不影响其他应用更旧的节点。"""
    base_time = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    for offset, (app_name, topo_key) in enumerate(
        [("other_app", "other-oldest"), (APP_NAME, "current-old"), (APP_NAME, "current-new")]
    ):
        node = TopoNode.objects.create(bk_biz_id=BK_BIZ_ID, app_name=app_name, topo_key=topo_key)
        TopoNode.objects.filter(pk=node.pk).update(updated_at=base_time + datetime.timedelta(minutes=offset))

    discoverer = SimpleNamespace(model=TopoNode, bk_biz_id=BK_BIZ_ID, app_name=APP_NAME, MAX_COUNT=1)
    NodeDiscover.clear_if_overflow(discoverer)

    assert set(TopoNode.objects.values_list("app_name", "topo_key")) == {
        ("other_app", "other-oldest"),
        (APP_NAME, "current-new"),
    }

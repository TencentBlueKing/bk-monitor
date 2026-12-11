"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import copy
import json
from collections import defaultdict
from dataclasses import asdict, dataclass, field


from bkmonitor.aiops.incident.graph_snapshot import context_graph, edge_identity
from bkmonitor.documents.incident import IncidentDocument
from constants.incident import (
    IncidentGraphComponentType,
    IncidentGraphEdgeEventDirection,
    IncidentGraphEdgeEventType,
    IncidentGraphEdgeType,
)
from core.drf_resource import api
from core.errors.incident import IncidentEntityNotFoundError


def _module_display_name(entity):
    """Resolve the label from this snapshot only, never from current CMDB."""
    dimensions = entity.get("dimensions")
    if isinstance(dimensions, str):
        try:
            dimensions = json.loads(dimensions)
        except ValueError:
            dimensions = None
    sources = [s for s in (entity.get("properties"), entity, entity.get("tags"), dimensions) if isinstance(s, dict)]
    missing = {"unknown", "none", "null", "nan", "undefined"}

    def valid_name(value):
        if not isinstance(value, str):
            return False
        parts = [part.strip().lower() for part in value.split(":")]
        if len(parts) > 1 and parts[0] == "bkmodule":
            parts = parts[1:]
        # A missing ancestor in a qualified name does not invalidate the module label.
        return any(part and part not in missing for part in parts)

    for key in ("bk_module_name", "module_name"):
        for source in sources:
            if valid_name(value := source.get(key)):
                return value.strip()
    for key in ("entity_name", "name", "display_name"):
        if valid_name(value := entity.get(key)):
            return value.strip()
    for source in sources:
        value = source.get("bk_module_id")
        if type(value) in (str, int) and (text := str(value).strip()).isascii() and text.isdecimal():
            return text
    return entity.get("entity_name", "")


@dataclass
class IncidentGraphCategory:
    """
    "category_id": 2,
    "category_name": "data_center",
    "category_alias": "数据中心"
    """

    category_id: int
    category_name: str
    category_alias: str
    layer_name: str = None
    layer_alias: str = None

    def to_src_dict(self):
        return asdict(self)


@dataclass
class IncidentGraphRank:
    """
    "rank_id": 0,
    "rank_name": "service_module",
    "rank_alias": "服务模块",
    "rank_category": "service"
    """

    rank_id: int
    rank_name: str
    rank_alias: str
    rank_category: IncidentGraphCategory

    def to_src_dict(self):
        data = asdict(self)
        data["rank_category"] = data.pop("rank_category")["category_name"]
        return data


@dataclass
class IncidentGraphEntity:
    """
    "entity_id": "BCS-K8S-xxxx#k8s-idc-br#uid-0",
    "entity_name": "BCS-K8S-xxxx#k8s-idc-br#uid-0",
    "entity_type": "BcsPod",
    "is_anomaly": false,
    "anomaly_score": 0.3333333333333333,
    "anomaly_type": "死机/重启",
    "is_root": false,
    "is_on_alert": false,
    "bk_biz_id": None,
    "product_hierarchy_rank": "rank_0"
    "dimensions": {
        "node_type": "BcsPod",
        "cluster_id": "BCS-K8S-xxxx",
        "namespace": "k8s-xxxxx-trunk",
        "pod_name": "uid-0"
    },
    "tags": {},
    "properties": {},
    "observe_time_rage": {
        "start_at": 11111,
        "end_at": 1111,
    },
    "rca_trace_info": {}
    """

    entity_id: str
    entity_name: str
    entity_type: str
    is_anomaly: bool
    is_root: bool
    rank: IncidentGraphRank
    dimensions: dict
    anomaly_score: float = 0
    anomaly_type: str = ""
    is_on_alert: bool = False
    bk_biz_id: int = None
    tags: dict = field(default_factory=dict)
    aggregated_entities: list["IncidentGraphEntity"] = field(default_factory=list)
    component_type: IncidentGraphComponentType = IncidentGraphComponentType.PRIMARY
    properties: dict = field(default_factory=dict)
    observe_time_rage: dict = field(default_factory=dict)
    rca_trace_info: dict = field(default_factory=dict)

    def to_src_dict(self):
        data = asdict(self)
        data["rank_name"] = data["rank"]["rank_name"]
        data["component_type"] = self.component_type.value
        return data

    def logic_key(self):
        """用于块划分的逻辑Key."""
        return (self.tags.get("BcsService", {}) or self.tags.get("BcsWorkload", {})).get("name", "")

    def logic_dimensions(self):
        """用于块划分的逻辑Key的维度."""
        return self.tags.get("BcsService", {}) or self.tags.get("BcsWorkload", {})


@dataclass
class IncidentGraphEdgeEvent:
    """
    "event_type": "anomaly",
    "event_name": "从属关系异常",
    "event_time": 1713333333,
    "direction": "forward" // "reverse"
    "time_series": [[1713401520000, 0], [1713401520001, 1]]
    "metric_name": "condition.diskAlert"
    """

    event_type: IncidentGraphEdgeEventType
    event_name: str
    event_time: int
    direction: IncidentGraphEdgeEventDirection = IncidentGraphEdgeEventDirection.FORWARD
    time_series: list = field(default_factory=list)
    metric_name: str = ""

    def to_src_dict(self):
        return {
            "event_type": self.event_type.value,
            "event_name": self.event_name,
            "event_time": self.event_time,
            "direction": self.direction.value,
            "time_series": self.time_series,
            "metric_name": self.metric_name,
        }


@dataclass
class IncidentGraphEdge:
    """
    "source_type": "BkNodeHost",
    "target_type": "BcsPod",
    "source_id": "0#xx.xx.xx.xx",
    "target_id": "BCS-K8S-xxxxx#k8s-idc-br#uid-0"
    "events": [
        {
            "event_type": "anomaly",
            "event_name": "从属关系异常",
            "event_time": 1713333333,
            "direction": "forward" // "reverse",
            "time_series": [[1713401520000, 0], [1713401520001, 1]],
            "metric_name": "condition.diskAlert"
        }
    ],
    "is_anomaly": true,
    "anomaly_score": 0.8,
    "edge_cluster_id": "xxx"
    """

    source: IncidentGraphEntity
    target: IncidentGraphEntity
    edge_type: IncidentGraphEdgeType
    events: list[IncidentGraphEdgeEvent] = field(default_factory=list)
    is_anomaly: bool = False
    anomaly_score: float = 0
    edge_cluster_id: str = None
    aggregated_edges: list["IncidentGraphEdge"] = field(default_factory=list)
    component_type: IncidentGraphComponentType = IncidentGraphComponentType.PRIMARY
    properties: dict = field(default_factory=dict)

    def to_src_dict(self):
        return {
            "id": edge_identity(
                {
                    "source_id": self.source.entity_id,
                    "target_id": self.target.entity_id,
                    "edge_type": self.edge_type.value,
                    "properties": self.properties,
                }
            ),
            "source_type": self.source.entity_type,
            "source": self.source.entity_id,
            "source_name": self.source.entity_name,
            "source_is_anomaly": self.source.is_anomaly,
            "source_is_on_alert": self.source.is_on_alert,
            "count": len(self.aggregated_edges) + 1,
            "aggregated": len(self.aggregated_edges) > 0,
            "target_type": self.target.entity_type,
            "target": self.target.entity_id,
            "target_name": self.target.entity_name,
            "target_is_anomaly": self.target.is_anomaly,
            "target_is_on_alert": self.target.is_on_alert,
            "edge_type": self.edge_type.value,
            "is_anomaly": self.is_anomaly,
            "anomaly_score": self.anomaly_score,
            "edge_cluster_id": self.edge_cluster_id,
            "events": [event.to_src_dict() for event in self.events],
            "aggregated_edges": [edge.to_src_dict() for edge in self.aggregated_edges],
            "component_type": self.component_type.value,
            "properties": self.properties,
        }

    def __str__(self):
        return (
            f"{self.source.entity_name}[{self.source.entity_type}]--{self.edge_type.value}-->"
            f"{self.target.entity_name}[{self.target.entity_type}]"
        )


@dataclass
class IncidentAlert:
    """
    "id": "170191709725733",
    "strategy_id": "25",
    "entity_id": "BCS-K8S-xxxx#k8s-idc-br#uid-0"
    """

    id: int
    strategy_id: int
    entity: IncidentGraphEntity
    alert_status: str = ""
    alert_time: int = None

    def to_src_dict(self):
        data = asdict(self)
        data["entity_id"] = data.pop("entity")["entity_id"]
        return data


@dataclass
class IncidentSnapshot:
    """
    用于处理故障根因定位结果快照数据的类.
    """

    incident_snapshot_content: dict

    def __post_init__(self, prepare: bool = True):
        self.incident_graph_categories = {}
        self.incident_graph_ranks = {}
        self.incident_graph_entities = {}
        self.incident_graph_edges = {}
        self.alert_entity_mapping = {}
        self.bk_biz_id = None
        # 以source为key，将对应的targets聚合在一起
        self.entity_targets = defaultdict(lambda: defaultdict(set))
        # 以target为key，将对应的sources聚合在一起
        self.entity_sources = defaultdict(lambda: defaultdict(set))

        if prepare:
            self.prepare_graph()
            self.prepare_alerts()

    def prepare_graph(self):
        """根据故障分析结果快照实例化图结构."""
        for category_name, category_info in self.incident_snapshot_content.get(
            "product_hierarchy_category", {}
        ).items():
            self.incident_graph_categories[category_name] = IncidentGraphCategory(**category_info)

        for rank_name, rank_info in self.incident_snapshot_content.get("product_hierarchy_rank", {}).items():
            rank_info = copy.deepcopy(rank_info)
            rank_info["rank_category"] = self.incident_graph_categories[rank_info["rank_category"]]
            self.incident_graph_ranks[rank_name] = IncidentGraphRank(**rank_info)

        for entity_info in self.incident_snapshot_content.get("incident_propagation_graph", {}).get("entities", []):
            # Model aggregation must not mutate the frozen snapshot reused by resource expansion.
            entity_info = copy.deepcopy(entity_info)
            if entity_info.get("entity_type") == "BkModule":
                entity_info["entity_name"] = _module_display_name(entity_info)
                # The renderer's dataclass accepts the label, not optional top-level source columns.
                for key in ("bk_module_name", "module_name", "bk_module_id", "name", "display_name"):
                    entity_info.pop(key, None)
            entity_info["rank"] = self.incident_graph_ranks[entity_info.pop("rank_name")]
            entity_info["component_type"] = IncidentGraphComponentType(
                entity_info.pop("component_type", IncidentGraphComponentType.PRIMARY.value)
            )
            self.incident_graph_entities[entity_info["entity_id"]] = IncidentGraphEntity(**entity_info)

        for edge_info in self.incident_snapshot_content.get("incident_propagation_graph", {}).get("edges", []):
            edge_info = copy.deepcopy(edge_info)
            source = self.incident_graph_entities[edge_info["source_id"]]
            target = self.incident_graph_entities[edge_info["target_id"]]
            edge_type = IncidentGraphEdgeType(edge_info["edge_type"])
            self.entity_sources[target.entity_id][edge_type].add(source.entity_id)
            self.entity_targets[source.entity_id][edge_type].add(target.entity_id)
            events = []
            for event in edge_info.get("events", []):
                events.append(
                    IncidentGraphEdgeEvent(
                        event_type=IncidentGraphEdgeEventType(event["event_type"]),
                        event_name=event["event_name"],
                        event_time=event["event_time"],
                        direction=IncidentGraphEdgeEventDirection(event["direction"]),
                        time_series=event.get("time_series", []),
                        metric_name=event.get("metric_name", ""),
                    )
                )
            self.incident_graph_edges[(source.entity_id, target.entity_id, edge_identity(edge_info))] = (
                IncidentGraphEdge(
                    source=source,
                    target=target,
                    edge_type=edge_type,
                    is_anomaly=edge_info.get("is_anomaly", False),
                    events=events,
                    anomaly_score=edge_info.get("anomaly_score", 0),
                    edge_cluster_id=edge_info.get("edge_cluster_id", ""),
                    component_type=IncidentGraphComponentType(
                        edge_info.pop("component_type", IncidentGraphComponentType.PRIMARY.value)
                    ),
                    properties=edge_info.get("properties", {}),
                )
            )

        self.bk_biz_id = self.incident_snapshot_content["bk_biz_id"]

    def prepare_alerts(self):
        """根据故障分析结果快照构建告警所在实体的关系."""
        for alert_info in self.incident_snapshot_content["incident_alerts"]:
            incident_alert_info = copy.deepcopy(alert_info)
            entity_id = incident_alert_info.pop("entity_id", None)
            if entity_id:
                incident_alert_info["entity"] = self.incident_graph_entities[entity_id] if entity_id else None
                incident_alert = IncidentAlert(**incident_alert_info)
                self.alert_entity_mapping[incident_alert.id] = incident_alert

    def get_related_alert_ids(self) -> list[int]:
        """检索故障根因定位快照关联的告警详情列表.

        :return: 告警详情列表
        """
        return [str(item["id"]) for item in self.incident_snapshot_content["incident_alerts"]]

    def entity_alerts(self, entity_id) -> list[int]:
        """实体告警列表

        :param entity_id: 实体ID
        :return: 实体告警ID列表
        """
        return [
            str(item["id"])
            for item in self.incident_snapshot_content["incident_alerts"]
            if item["entity_id"] == entity_id
        ]

    def get_entity_alert_parent(self, entity_id: str, types: list) -> list[IncidentGraphEntity]:
        """获取实体父节点

        :param entity_id: 实体ID
        :param types: 按照指定的类型列表过滤
        :return: 实体父节点 (子(source) -> 父(target))
        """
        if len(self.entity_targets[entity_id][IncidentGraphEdgeType.DEPENDENCY]) == 0:
            return []

        parent_entities = []
        for parent_entity_id in self.entity_targets[entity_id][IncidentGraphEdgeType.DEPENDENCY]:
            parent_entity = self.incident_graph_entities[parent_entity_id]
            if parent_entity.entity_type not in types:
                continue
            parent_entities.append(parent_entity)

        return parent_entities

    def generate_entity_sub_graph(self, entity_id: str) -> "IncidentSnapshot":
        """生成资源子图

        :param entity_id: 实体ID
        :return: 资源上下游关系的资源子图
        """
        if entity_id not in self.incident_graph_entities:
            raise IncidentEntityNotFoundError({"entity_id": entity_id})
        entity = self.incident_graph_entities[entity_id]

        sub_incident_snapshot_content = copy.deepcopy(self.incident_snapshot_content)
        sub_incident_snapshot_content["incident_alerts"] = []
        sub_incident_snapshot_content["product_hierarchy_category"] = {}
        sub_incident_snapshot_content["product_hierarchy_rank"] = {}
        sub_incident_snapshot_content["incident_propagation_graph"] = {"entities": [], "edges": []}

        self.move_upstream_to_sub_graph_content(entity, "source", sub_incident_snapshot_content)
        self.move_upstream_to_sub_graph_content(entity, "target", sub_incident_snapshot_content)

        sub_incident_snapshot_content["alerts"] = len(sub_incident_snapshot_content["incident_alerts"])

        return IncidentSnapshot(sub_incident_snapshot_content)

    def generate_entity_sub_graph_from_api(
        self, incident_id: int, entity_id: str, snapshot_id: str
    ) -> "IncidentSnapshot":
        """通过图谱接口获取图谱实体的资源子图

        :param entity_id: 实体ID
        :return: 资源上下游关系的资源子图
        """
        if "graph_analysis" in self.incident_snapshot_content:
            # An expanded neighbor may exist only in frozen context, not in the primary graph.
            content = context_graph(self.incident_snapshot_content, entity_id)
            return IncidentSnapshot(content) if content is not None else None

        if entity_id not in self.incident_graph_entities:
            raise IncidentEntityNotFoundError({"entity_id": entity_id})

        sub_incident_snapshot_content = api.bkdata.get_incident_topo_by_entity(
            incident_id=incident_id,
            entity_id=entity_id,
            snapshot_id=snapshot_id,
        )
        sub_incident_snapshot_content["incident_propagation_graph"] = sub_incident_snapshot_content.pop("topo", {})
        sub_incident_snapshot_content["incident_alerts"] = []
        sub_incident_snapshot_content["bk_biz_id"] = self.incident_snapshot_content["bk_biz_id"]

        for entity in sub_incident_snapshot_content.get("incident_propagation_graph", {}).get("entities", []):
            entity["is_root"] = False
            entity["is_anomaly"] = False
            entity["dimensions"] = entity.get("dimensions", {})

            for incident_entity in self.incident_snapshot_content.get("incident_propagation_graph", {}).get(
                "entities", []
            ):
                if incident_entity["entity_id"] == entity["entity_id"]:
                    entity["is_root"] = incident_entity["is_root"]
                    entity["is_anomaly"] = incident_entity["is_anomaly"]
                    entity["dimensions"] = incident_entity["dimensions"]

            for incident_alert in self.incident_snapshot_content["incident_alerts"]:
                if incident_alert["entity_id"] == entity["entity_id"]:
                    sub_incident_snapshot_content["incident_alerts"].append(incident_alert)

        sub_incident_snapshot_content["alerts"] = len(sub_incident_snapshot_content["incident_alerts"])

        return IncidentSnapshot(sub_incident_snapshot_content)

    def move_upstream_to_sub_graph_content(
        self, entity: IncidentGraphEntity, direct_key: str, graph_content: dict
    ) -> None:
        """把节点关联的上游或下游加入到子图内容内容中

        :param entity: 故障实体
        :param direct_key: 上游或下游的方向key
        :param graph_content: 图内容
        """
        for edge in self.incident_graph_edges.values():
            if edge.edge_type != IncidentGraphEdgeType.DEPENDENCY:
                continue

            if direct_key == "source" and edge.target.entity_id == entity.entity_id:
                graph_content["incident_propagation_graph"]["edges"].append(edge.to_src_dict())
                self.move_upstream_to_sub_graph_content(edge.source, direct_key, graph_content)

            if direct_key == "target" and edge.source.entity_id == entity.entity_id:
                graph_content["incident_propagation_graph"]["edges"].append(edge.to_src_dict())
                self.move_upstream_to_sub_graph_content(edge.target, direct_key, graph_content)

        graph_content["incident_propagation_graph"]["entities"].append(entity.to_src_dict())
        if entity.rank.rank_name not in graph_content["product_hierarchy_rank"]:
            graph_content["product_hierarchy_rank"][entity.rank.rank_name] = entity.rank.to_src_dict()
        if entity.rank.rank_category.category_name not in graph_content["product_hierarchy_category"]:
            graph_content["product_hierarchy_category"][entity.rank.rank_category.category_name] = (
                entity.rank.rank_category.to_src_dict()
            )

        for incident_alert in self.alert_entity_mapping.values():
            if incident_alert.entity.entity_id == entity.entity_id:
                graph_content["incident_alerts"].append(incident_alert.to_src_dict())

    def group_by_rank(self) -> list[dict]:
        """根据实体ID找到所有上下游全链路，并按照rank维度分层

        :return: 按rank分层的上下游
        """
        ranks = {
            rank.rank_id: {
                **asdict(rank),
                "sub_ranks": {},
                "total": 0,
                "anomaly_count": 0,
            }
            for rank in self.incident_graph_ranks.values()
        }
        entity_type_depths = {}
        for entity in self.incident_graph_entities.values():
            if len(self.entity_sources[entity.entity_id][IncidentGraphEdgeType.DEPENDENCY]) == 0:
                entity_type_depths[entity.entity_type] = 0
                self.find_entity_type_depths(entity.entity_type, 0, entity_type_depths)

        for entity in self.incident_graph_entities.values():
            sub_rank_key = (entity.rank.rank_id, -entity_type_depths[entity.entity_type])
            if sub_rank_key not in ranks[entity.rank.rank_id]["sub_ranks"]:
                ranks[entity.rank.rank_id]["sub_ranks"][sub_rank_key] = []
            ranks[entity.rank.rank_id]["sub_ranks"][sub_rank_key].append(entity)

            if entity.is_anomaly:
                ranks[entity.rank.rank_id]["anomaly_count"] += 1
            ranks[entity.rank.rank_id]["total"] += 1

            for aggregated_entity in entity.aggregated_entities:
                if aggregated_entity.is_anomaly:
                    ranks[entity.rank.rank_id]["anomaly_count"] += 1
                ranks[entity.rank.rank_id]["total"] += 1

        final_ranks = []
        for rank_info in ranks.values():
            sorted_sub_rank_keys = sorted(rank_info["sub_ranks"].keys())
            for index, sub_rank_key in enumerate(sorted_sub_rank_keys):
                new_rank = {key: value for key, value in rank_info.items() if key != "sub_ranks"}
                new_rank["entities"] = rank_info["sub_ranks"][sub_rank_key]
                new_rank["is_sub_rank"] = True if index > 0 else False
                final_ranks.append(new_rank)

        return final_ranks

    def find_entity_type_depths(self, entity_type: str, current_depth: int, entity_type_depths: dict) -> None:
        """递归设置每种实体在拓扑图中的深度.

        :param entity_type: 实体类型
        :param current_depth: 当前深度
        :param entity_type_depths: 实体类型深度字典
        """
        next_entity_types = set()
        for entity in self.incident_graph_entities.values():
            if entity_type == entity.entity_type:
                for target_entity_id in self.entity_targets[entity.entity_id][IncidentGraphEdgeType.DEPENDENCY]:
                    target = self.incident_graph_entities[target_entity_id]
                    if target.entity_type not in entity_type_depths:
                        next_entity_types.add(target.entity_type)
                    entity_type_depths[target.entity_type] = current_depth + 1

        for next_entity_type in list(next_entity_types):
            self.find_entity_type_depths(next_entity_type, current_depth + 1, entity_type_depths)

    def aggregate_graph(
        self,
        incident: IncidentDocument,
        aggregate_config: dict = None,
        aggregate_dependency: bool = True,
        aggregate_version: bool = False,
        aggregate_cluster: bool = False,
        entities_orders: dict = None,
    ) -> None:
        """聚合图谱

        :param incident: 故障详情
        :param aggregate_config: 聚合配置，没有则按照是否有同质化边，且被聚合节点数大于等于3进行聚合
        :param entities_orders: 节点排序，默认用加入图谱的时间
        """
        entities_orders = entities_orders or {}

        if aggregate_dependency:
            # 根据从属关系进行聚合
            groups_by_configs = self.generate_groups_by_aggregate_configs(incident, aggregate_config)
            self.aggregate_by_groups(groups_by_configs, entities_orders)

        if aggregate_version:
            self.aggregate_by_resource_version(incident, entities_orders)

        if aggregate_cluster:
            # 根据调用关系聚类结果进行聚合
            groups_by_clusters = self.generate_groups_by_edge_clusters()
            groups_by_clusters = self.drop_groups_duplicates(groups_by_clusters)
            groups_by_clusters = self.drop_groups_interset(groups_by_clusters)
            groups_by_clusters = self.split_by_logic_key(groups_by_clusters)
            self.aggregate_by_groups(groups_by_clusters, entities_orders)

    def generate_groups_by_aggregate_configs(
        self, incident: IncidentDocument, aggregate_config: dict = None
    ) -> dict[tuple, set]:
        """根据从属关系的聚合配置生成需要聚合的分组.

        :param incident: 故障详情
        :param aggregate_config: 聚合配置，没有则按照是否有同质化边，且被聚合节点数大于等于3进行聚合
        """
        group_by_entities = {}

        for entity_id, entity in self.incident_graph_entities.items():
            if aggregate_config is None:
                # 如果没有聚合配置，则执行自动聚合的逻辑
                source_dependency = frozenset(self.entity_sources[entity_id][IncidentGraphEdgeType.DEPENDENCY])
                target_dependency = frozenset(self.entity_targets[entity_id][IncidentGraphEdgeType.DEPENDENCY])
                dependency_location = any([source_dependency, target_dependency])
                key = (
                    source_dependency,
                    target_dependency,
                    entity.entity_type,
                    entity.logic_key(),
                    entity_id
                    if entity.is_on_alert  # 告警中
                    or entity.is_root  # 根因
                    or getattr(incident.feedback, "incident_root", None) == entity.entity_id  # 反馈根因
                    or dependency_location is False  # 无法定位从属关系
                    else ("anomaly" if entity.is_anomaly else "normal"),  # 按照状态聚合
                )
            else:
                # 按照聚合配置进行聚合
                key = (
                    self.generate_aggregate_key(entity, aggregate_config),
                    entity.logic_key(),
                    entity_id
                    if entity.is_root or getattr(incident.feedback, "incident_root", None) == entity.entity_id
                    else "not_root",
                )
            if key not in group_by_entities:
                group_by_entities[key] = set()
            group_by_entities[key].add(entity.entity_id)

        return group_by_entities

    def generate_groups_by_edge_clusters(self) -> dict[tuple, set]:
        """根据调用关系聚类结果进行分组.

        :param incident: 故障详情
        """
        group_by_entities = {}

        for from_key, from_edge in self.incident_graph_edges.items():
            for to_key, to_edge in self.incident_graph_edges.items():
                if from_key == to_key:
                    continue

                # 如果两个边的源节点和目标节点都不相同，那么这两个边也不进行聚合
                if from_key[0] != to_key[0] and from_key[1] != to_key[1]:
                    continue

                # 如果聚类结果为空字符串（不进行聚类），或者两个边聚类结果不一致，则不进行聚合
                if (
                    from_edge.edge_cluster_id is None
                    or from_edge.edge_cluster_id == ""
                    or from_edge.edge_cluster_id != to_edge.edge_cluster_id
                ):
                    continue

                if from_edge.edge_cluster_id not in group_by_entities:
                    group_by_entities[from_edge.edge_cluster_id] = set()

                if from_key[0] != to_key[0] and not self.is_merge_conflict(from_key[0], to_key[0]):
                    group_by_entities[from_edge.edge_cluster_id].add(from_key[0])
                    group_by_entities[from_edge.edge_cluster_id].add(to_key[0])

                if from_key[1] != to_key[1] and not self.is_merge_conflict(from_key[1], to_key[1]):
                    group_by_entities[from_edge.edge_cluster_id].add(from_key[1])
                    group_by_entities[from_edge.edge_cluster_id].add(to_key[1])

        # 防止同一集合的节点，因为有多个关联的调用关系，且相似度都一样，会被聚合两次
        unique_node_sets = {}
        for edge_cluster_id, node_set in group_by_entities.items():
            frozen_node_set = frozenset(node_set)

            if frozen_node_set not in unique_node_sets:
                unique_node_sets[frozen_node_set] = edge_cluster_id

        return {edge_cluster_id: set(frozen_node_set) for frozen_node_set, edge_cluster_id in unique_node_sets.items()}

    def is_merge_conflict(self, entity_id1: str, entity_id2: str) -> bool:
        """检测两个即将通过调用关系相似度聚类结果进行聚合的实体，是否有其他边存在冲突

        :param entity_id1: 实体1的ID
        :param entity_id2: 实体2的ID
        :return: 是否有合并冲突
        """
        for entity_id in self.incident_graph_entities.keys():
            if entity_id == entity_id1 or entity_id == entity_id2:
                continue

            # 检查第三个节点作为判断中的两个节点作为出边终点的情况
            if (
                entity_id in self.entity_targets[entity_id1][IncidentGraphEdgeType.EBPF_CALL]
                and entity_id in self.entity_targets[entity_id2][IncidentGraphEdgeType.EBPF_CALL]
            ):
                edges1 = self.matching_edges(entity_id1, entity_id, IncidentGraphEdgeType.EBPF_CALL)
                edges2 = self.matching_edges(entity_id2, entity_id, IncidentGraphEdgeType.EBPF_CALL)
                if any(self.is_edge_conflict(edge1, edge2) for edge1 in edges1 for edge2 in edges2):
                    return True

            # 检查第三个节点作为判断中的两个节点作为入边起点的情况
            if (
                entity_id in self.entity_sources[entity_id1][IncidentGraphEdgeType.EBPF_CALL]
                and entity_id in self.entity_sources[entity_id2][IncidentGraphEdgeType.EBPF_CALL]
            ):
                edges1 = self.matching_edges(entity_id, entity_id1, IncidentGraphEdgeType.EBPF_CALL)
                edges2 = self.matching_edges(entity_id, entity_id2, IncidentGraphEdgeType.EBPF_CALL)
                if any(self.is_edge_conflict(edge1, edge2) for edge1 in edges1 for edge2 in edges2):
                    return True

        return False

    def matching_edges(self, source_id, target_id, edge_type):
        return [
            edge
            for key, edge in self.incident_graph_edges.items()
            if key[:2] == (source_id, target_id) and edge.edge_type == edge_type
        ]

    def merge_endpoint_edges(self, source, target, edge_type):
        for key, edge in list(self.incident_graph_edges.items()):
            if key[:2] != source or edge.edge_type != edge_type:
                continue
            candidates = [
                (other_key, other)
                for other_key, other in self.incident_graph_edges.items()
                if other_key[:2] == target
                and other.edge_type == edge_type
                and other.properties.get("relation") == edge.properties.get("relation")
            ]
            destination = candidates[0][0] if candidates else (*target, key[2])
            if destination != key:
                self.merge_edges(key, destination)

    def is_edge_conflict(self, edge1: IncidentGraphEdge, edge2: IncidentGraphEdge) -> bool:
        """判断两个边是否有冲突.

        :param edge1: 拓扑图边
        :param edge2: 拓扑图边
        """
        if bool(edge1.edge_cluster_id) ^ bool(edge2.edge_cluster_id):
            return True

        if edge1.edge_cluster_id and edge2.edge_cluster_id and edge1.edge_cluster_id != edge2.edge_cluster_id:
            return True

        return False

    def drop_groups_interset(self, groups_by_clusters: dict[tuple, set]) -> dict[tuple, set]:
        """清除存在交集但是不完全相同的任意两个分组

        :param groups_by_clusters: 按照边聚类结果的分组情况
        :return: 清理交集后的分组情况
        """
        tmp_groups_by_clusters = copy.deepcopy(groups_by_clusters)

        while True:
            removed = False
            for edge_cluster_id, groups in tmp_groups_by_clusters.items():
                intersection = set()

                for comp_edge_cluster_id, comp_groups in tmp_groups_by_clusters.items():
                    if edge_cluster_id != comp_edge_cluster_id:
                        intersection = groups & comp_groups
                        if groups != comp_groups and len(intersection) > 0:
                            tmp_groups_by_clusters[edge_cluster_id] -= intersection
                            tmp_groups_by_clusters[comp_edge_cluster_id] -= intersection
                            removed = True
                            break

                if len(intersection) > 0:
                    break

            if not removed:
                break

        result_groups = {}
        for cluster_id, groups in tmp_groups_by_clusters.items():
            if len(groups) >= 2:
                result_groups[cluster_id] = groups

        return result_groups

    def drop_groups_duplicates(self, groups_by_clusters: dict[tuple, set]) -> dict[tuple, set]:
        """分组去重，如果任意一个分组属于其中一个分组的子集，则去掉这个分组

        :param groups_by_clusters: 按照边聚类结果的分组情况
        :return: 去重后的分组
        """
        result_groups = {}

        for edge_cluster_id, groups in groups_by_clusters.items():
            is_subset = False

            for comp_edge_cluster_id, comp_groups in groups_by_clusters.items():
                if edge_cluster_id != comp_edge_cluster_id:
                    if groups.issubset(comp_groups):
                        is_subset = True
                        break

            # 如果当前集合不是任何集合的子集，则保留
            if not is_subset:
                result_groups[edge_cluster_id] = groups

        return result_groups

    def split_by_logic_key(self, groups_by_clusters: dict[tuple, set]) -> dict[tuple, set]:
        """分组去重，如果任意一个分组属于其中一个分组的子集，则去掉这个分组

        :param groups_by_clusters: 按照边聚类结果的分组情况
        :return: 去重后的分组
        """
        result_groups = {}

        for edge_cluster_id, groups in groups_by_clusters.items():
            for entity_id in groups:
                entity = self.incident_graph_entities[entity_id]
                if (entity.logic_key(), edge_cluster_id) not in result_groups:
                    result_groups[(entity.logic_key(), edge_cluster_id)] = set()

                result_groups[(entity.logic_key(), edge_cluster_id)].add(entity_id)

        return result_groups

    def aggregate_by_groups(self, groups_by_entities: dict[tuple, set], entities_orders: dict = None):
        """按照分组合并节点和边.

        :param groups_by_entities: 根据特定规则合并节点的分组
        :param entities_orders: 节点排序，默认用加入图谱的时间
        """
        for entity_ids in groups_by_entities.values():
            # 聚合相同维度超过两个的图谱实体
            if len(entity_ids) >= 2:
                # 默认用entity_id字典序进行排序
                sorted_entities = sorted(list(entity_ids), key=lambda x: (entities_orders.get(x, x), x))
                self.merge_entities(sorted_entities)

    def aggregate_by_resource_version(self, incident: IncidentDocument, entities_orders: dict = None):
        """按部署版本聚合 BcsPod 节点.

        说明：
        - 仅对 BcsPod 生效
        - resource_version 取自 entity.properties.resource_version
        - 版本缺失时不参与聚合
        - 保留根因节点与反馈根因节点，不参与版本聚合
        """
        entities_orders = entities_orders or {}
        groups_by_versions = defaultdict(set)

        for entity_id, entity in self.incident_graph_entities.items():
            if entity.entity_type != "BcsPod":
                continue

            resource_version = self.get_resource_version(entity)
            if resource_version is None:
                continue

            if entity.is_root or getattr(incident.feedback, "incident_root", None) == entity.entity_id:
                continue

            logic_dimensions = frozenset((entity.logic_dimensions() or {}).items())
            groups_by_versions[(logic_dimensions, resource_version)].add(entity_id)

        for (_, resource_version), entity_ids in groups_by_versions.items():
            if len(entity_ids) < 2:
                continue

            sorted_entities = sorted(list(entity_ids), key=lambda x: (entities_orders.get(x, x), x))
            self.merge_entities(sorted_entities)

            main_entity = self.incident_graph_entities[sorted_entities[0]]
            main_entity.properties["aggregate_type"] = "resource_version"
            main_entity.properties["resource_version"] = resource_version

    @staticmethod
    def get_resource_version(entity: IncidentGraphEntity):
        resource_version = entity.properties.get("resource_version")
        if resource_version in ("", None):
            return None
        return str(resource_version)

    def generate_aggregate_key(self, entity: IncidentGraphEntity, aggregate_config: dict) -> frozenset:
        """根据聚合配置生成用于聚合的key

        :param entity: 图谱试图
        :param aggregate_config: 聚合配置
        :return: 实体ID或者聚合key的frozenset
        """
        if entity.entity_type == "Unknown" and not (entity.is_anomaly or entity.is_on_alert):
            return entity.entity_type

        if entity.entity_type not in aggregate_config:
            return entity.entity_id

        aggregate_bys = defaultdict(list)
        for aggregate_key in aggregate_config[entity.entity_type]["aggregate_keys"]:
            for target_entity_id in self.entity_targets[entity.entity_id][IncidentGraphEdgeType.DEPENDENCY]:
                if self.incident_graph_entities[target_entity_id].entity_type == aggregate_key:
                    aggregate_bys[aggregate_key].append(target_entity_id)
            for source_entity_id in self.entity_sources[entity.entity_id][IncidentGraphEdgeType.DEPENDENCY]:
                if self.incident_graph_entities[source_entity_id].entity_type == aggregate_key:
                    aggregate_bys[aggregate_key].append(source_entity_id)
        for aggregate_by in aggregate_bys.keys():
            aggregate_bys[aggregate_by] = frozenset(aggregate_bys[aggregate_by])

        if not aggregate_config[entity.entity_type]["aggregate_anomaly"] and (entity.is_anomaly or entity.is_on_alert):
            aggregate_bys["anomaly_key"] = entity.entity_id

        return frozenset(aggregate_bys.items())

    def merge_entities(self, entity_ids: list[str]) -> None:
        """合并同类实体

        :param entity_ids: 待合并实体列表
        """
        # 取第一个实体作为聚合后的实体
        main_entity = self.incident_graph_entities[entity_ids[0]]
        merged_entities = [self.incident_graph_entities[entity_id] for entity_id in entity_ids[1:]]
        for entity in merged_entities:
            # The existing member picker is flat; retain prior members through repeated aggregation.
            members = [entity, *entity.aggregated_entities]
            entity.aggregated_entities = []
            for member in members:
                member.properties["aggregated_by"] = main_entity.entity_id
            main_entity.aggregated_entities.extend(members)

        # 遍历被聚合的实体，把他们的边归拢到主实体的边上
        for entity in merged_entities:
            # 被聚合的节点，标记上聚合它们的外层节点
            entity.properties["aggregated_by"] = main_entity.entity_id
            for edge_type in self.entity_targets[entity.entity_id].keys():
                # 遍历被聚合实体指向的目标实体ID
                for target_entity_id in self.entity_targets[entity.entity_id][edge_type]:
                    # 把被聚合实体从目标实体的源中删除，并把主实体加入到目标实体的源
                    if entity.entity_id in self.entity_sources[target_entity_id][edge_type]:
                        self.entity_sources[target_entity_id][edge_type].remove(entity.entity_id)
                    self.entity_sources[target_entity_id][edge_type].add(main_entity.entity_id)

                    # 聚合边的内容，如果主实体本身有一条指向到目标实体的边，则合并边上的内容，如果没有，则创建一条从主实体到被聚合目标实体的边
                    _from = (entity.entity_id, target_entity_id)
                    _to = (main_entity.entity_id, target_entity_id)

                    self.merge_endpoint_edges(_from, _to, edge_type)

            # 用相同的逻辑处理反向的边
            for edge_type in self.entity_sources[entity.entity_id].keys():
                for source_entity_id in self.entity_sources[entity.entity_id][edge_type]:
                    if entity.entity_id in self.entity_targets[source_entity_id][edge_type]:
                        self.entity_targets[source_entity_id][edge_type].remove(entity.entity_id)
                    self.entity_targets[source_entity_id][edge_type].add(main_entity.entity_id)

                    _from = (source_entity_id, entity.entity_id)
                    _to = (source_entity_id, main_entity.entity_id)

                    self.merge_endpoint_edges(_from, _to, edge_type)

            del self.entity_targets[entity.entity_id]
            del self.entity_sources[entity.entity_id]
            del self.incident_graph_entities[entity.entity_id]

    def merge_edges(self, _from: tuple[str, str, str], _to: tuple[str, str, str]):
        """合并两条边

        :param _from: 被合并的边
        :param _to: 合并后的边
        """
        if _to not in self.incident_graph_edges:
            self.incident_graph_edges[_to] = IncidentGraphEdge(
                source=self.incident_graph_entities[_to[0]],
                target=self.incident_graph_entities[_to[1]],
                edge_type=self.incident_graph_edges[_from].edge_type,
                is_anomaly=self.incident_graph_edges[_from].is_anomaly,
                edge_cluster_id=self.incident_graph_edges[_from].edge_cluster_id,
                anomaly_score=self.incident_graph_edges[_from].anomaly_score,
                events=self.incident_graph_edges[_from].events,
                aggregated_edges=list(self.incident_graph_edges[_from].aggregated_edges),
                component_type=self.incident_graph_edges[_from].component_type,
                properties=self.incident_graph_edges[_from].properties,
            )
        elif _from in self.incident_graph_edges:
            self.incident_graph_edges[_to].is_anomaly = (
                self.incident_graph_edges[_to].is_anomaly or self.incident_graph_edges[_from].is_anomaly
            )
            self.incident_graph_edges[_to].anomaly_score = max(
                self.incident_graph_edges[_to].anomaly_score, self.incident_graph_edges[_from].anomaly_score
            )
            aggregated_edge = self.incident_graph_edges[_from]
            members = [aggregated_edge, *aggregated_edge.aggregated_edges]
            aggregated_edge.aggregated_edges = []
            self.incident_graph_edges[_to].aggregated_edges.extend(members)
            if self.incident_graph_edges[_to].edge_cluster_id != self.incident_graph_edges[_from].edge_cluster_id:
                self.incident_graph_edges[_to].edge_cluster_id = None

        container_id = self.incident_graph_edges[_to].to_src_dict()["id"]
        for member in self.incident_graph_edges[_to].aggregated_edges:
            member.properties["aggregated_by"] = list(_to[:2])
            member.properties["aggregated_by_id"] = container_id

        del self.incident_graph_edges[_from]

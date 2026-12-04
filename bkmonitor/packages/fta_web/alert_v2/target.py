"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import abc
import copy
import logging
import time
from functools import cached_property
from typing import Any

from apm_web.handlers.host_handler import HostHandler
from apm_web.handlers.log_handler import ServiceLogHandler, get_biz_index_sets_with_cache
from apm_web.log.resources import log_relation_list
from apm_web.strategy.dispatch.entity import EntitySet
from apm_web.topo.handle.relation.define import (
    Relation,
    Source,
    SourceDatasource,
    SourceK8sDaemonSet,
    SourceK8sDeployment,
    SourceK8sNode,
    SourceK8sPod,
    SourceK8sStatefulSet,
    SourceService,
    SourceSystem,
)
from apm_web.topo.handle.relation.query import RelationQ
from bkmonitor.documents import AlertDocument
from bkmonitor.utils.alert_drilling import (
    build_log_search_condition,
    get_alert_dimensions,
    get_alert_query_config_or_none,
    get_log_clustering_filter_dict,
    get_log_clustering_info,
    get_log_clustering_time_range,
)
from bkmonitor.utils.thread_backend import ThreadPool
from constants.alert import APMTargetType, EventTargetType, K8S_RESOURCE_TYPE, K8STargetType
from constants.data_source import DataSourceLabel
from monitor_web.scene_view.resources.log import HostIndexQueryMixin


logger = logging.getLogger(__name__)


def merge_log_targets(*target_groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按来源优先级合并日志目标。

    :param target_groups: 日志目标分组，靠左分组优先级更高
    :return: 按索引集 ID 去重后的日志目标列表
    """
    merged_target_map: dict[str, dict[str, Any]] = {}
    for target_group in target_groups:
        for target in target_group:
            index_set_id: str = str(target["index_set_id"])
            if index_set_id in merged_target_map:
                continue

            merged_target_map[index_set_id] = target

    return list(merged_target_map.values())


class BaseTarget(abc.ABC):
    """告警目标对象基类

    为什么需要这个模块？
    告警目标以某一个具体的实体（例如容器、主机..）出现，然而实体之间存在多对多的关系，例如容器目标存在关联的主机、日志索引等信息，
    例如在关联容器、事件等接口，都需要基于告警目标，获取关联容器信息，因此需要统一的目标对象接口，来整体复用关联信息的获取逻辑。
    """

    TARGET_TYPE = ""

    # 通过 unifyquery 接口关联日志索引集的最大数量
    _MAX_LOG_RELATION_NUM: int = 5

    def __init__(self, alert: AlertDocument):
        self._alert: AlertDocument = alert

    @cached_property
    def dimensions(self) -> dict[str, int | str]:
        """获取告警的所有维度信息。

        从告警事件的 tags 中提取维度键值对。

        :return: 维度键值对字典
        :rtype: dict[str, int | str]
        """
        dimensions: dict[str, int | str] = {
            tag["key"]: tag["value"] for tag in self._alert.event.tags if hasattr(tag, "value")
        }

        # dimensions 有一些额外的关联信息，也需要补充进来。
        for d in self._alert.dimensions:
            if d["key"].startswith("tags."):
                # 忽略已经存在于 tags 中的维度。
                continue
            dimensions[d["key"]] = d["value"]
        return dimensions

    @cached_property
    def _biz_index_set_map(self) -> dict[str, dict[str, Any]]:
        """获取当前业务的日志索引集映射。"""
        return {
            str(index_set["index_set_id"]): index_set
            for index_set in get_biz_index_sets_with_cache(bk_biz_id=self._alert.event.bk_biz_id)
        }

    def _get_dimension_value(self, possible_keys: list[str], default: Any = None) -> Any:
        """获取可能存在的维度值
        :param possible_keys: 维度字段列表
        :param default: 默认值
        :return: 维度值
        """
        for key in possible_keys:
            if key in self.dimensions:
                return self.dimensions[key]
        return default

    def _get_time_range(
        self, left_shift: int = -5 * 60, right_shift: int = 5 * 60, max_duration: int = 30 * 60
    ) -> tuple[int, int]:
        """获取关联数据查询时间范围
        :param left_shift: 起始时间相对于「首次告警事件」的偏移，单位秒。
        :param right_shift: 结束时间相对于「告警结束时间」的偏移，单位秒。
        :param max_duration: 最大持续时间，单位秒。
        :return: 起始时间和结束时间的元组
        """
        # Q: 为什么不直接取首次告警事件到结束时间作为时间范围？
        # A: 告警可能持续较长时间，取告警持续时间范围会导致查询数据量过大，影响查询性能。
        # Q：为什么不基于告警结束时间计算时间范围？
        # A: 例如 Pod 持续 OOM 导致告警，Pod 被系统回收后，无法再查询到相关数据，因此基于首次告警时间计算时间范围更合理。
        start_time: int = self._alert.first_anomaly_time + left_shift
        if self._alert.end_time:
            end_time: int = self._alert.end_time + right_shift
        else:
            end_time: int = int(time.time())

        end_time: int = min(end_time, start_time + max_duration)

        return start_time, end_time

    @classmethod
    def _list_related_log_targets(
        cls,
        bk_biz_id: int,
        relation_qs: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        data_ids: set[int] = set()
        relations: list[Relation] = RelationQ.query(relation_qs, fill_with_empty=True)
        for r in relations:
            if not r:
                continue

            for n in r.nodes:
                source_info: dict[str, Any] = n.source_info.to_source_info()
                bk_data_id: str = str(source_info.get("bk_data_id"))
                if bk_data_id.isdigit() and len(data_ids) < cls._MAX_LOG_RELATION_NUM:
                    data_ids.add(int(bk_data_id))

        log_targets: list[dict[str, Any]] = []
        data_id_rt_map: dict[int, set[str]] = ServiceLogHandler.get_data_id_rt_map(list(data_ids))
        tables: set[str] = set().union(*data_id_rt_map.values())
        for index_set in get_biz_index_sets_with_cache(bk_biz_id=bk_biz_id):
            indices: list[dict[str, Any]] = index_set.get("indices") or []
            if indices and len(indices) == 1 and indices[0].get("result_table_id") in tables:
                log_target: dict[str, Any] = copy.deepcopy(index_set)
                log_target["addition"] = []
                log_targets.append(log_target)

        return log_targets

    def _list_related_apm_log_targets(
        self,
        apm_targets: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """获取 APM 服务关联的日志索引集列表。

        :param apm_targets: APM 目标列表，每个元素包含 app_name 和 service_name
        :return: APM 服务关联的日志索引集列表
        """
        if not apm_targets:
            return []

        start_time, end_time = self._get_time_range()
        apm_target: dict[str, Any] = apm_targets[0]

        return list(
            log_relation_list(
                bk_biz_id=self._alert.event.bk_biz_id,
                app_name=apm_target["app_name"],
                service_name=apm_target["service_name"],
                start_time=start_time,
                end_time=end_time,
            )
        )

    def _query_host_collector_log_targets(self, host_target: dict[str, Any]) -> list[dict[str, Any]]:
        """查询单台主机关联采集项的日志索引集。

        :param host_target: 主机目标信息
        :return: 主机关联采集项的日志目标列表
        """
        bk_host_id: int | str | None = host_target.get("bk_host_id")
        bk_target_ip: str | None = host_target.get("bk_target_ip")
        bk_cloud_id: int | None = host_target.get("bk_cloud_id")
        query_params: dict[str, Any] = {"bk_biz_id": self._alert.event.bk_biz_id}
        if bk_host_id:
            query_params["bk_host_id"] = bk_host_id
        elif bk_target_ip and bk_cloud_id is not None:
            query_params.update({"bk_host_innerip": bk_target_ip, "bk_cloud_id": bk_cloud_id})
        else:
            return []

        try:
            index_infos: list[dict[str, Any]] = HostIndexQueryMixin.query_indexes(query_params)
        except Exception:
            logger.exception(
                "Failed to query host collector indexes, bk_biz_id=%s, host_target=%s",
                self._alert.event.bk_biz_id,
                host_target,
            )
            return []

        if not index_infos:
            return []

        index_set_map: dict[str, dict[str, Any]] = self._biz_index_set_map

        log_targets: list[dict[str, Any]] = []
        for index_info in index_infos:
            index_set_id: int | str | None = index_info.get("index_set_id")
            if index_set_id is None:
                continue

            index_set_info: dict[str, Any] | None = index_set_map.get(str(index_set_id))
            if not index_set_info:
                continue

            log_target: dict[str, Any] = copy.deepcopy(index_set_info)
            log_target["addition"] = []
            if bk_target_ip:
                log_target["addition"].append({"field": "serverIp", "operator": "=", "value": [bk_target_ip]})
            log_targets.append(log_target)

        return log_targets

    def _list_related_host_collector_log_targets(
        self,
        host_targets: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """并发查询多台主机关联采集项的日志索引集。

        :param host_targets: 主机目标列表
        :return: 按主机输入顺序去重合并后的日志目标列表
        """
        if not host_targets:
            return []

        if len(host_targets) == 1:
            return merge_log_targets(self._query_host_collector_log_targets(host_targets[0]))

        with ThreadPool(min(len(host_targets), 8)) as pool:
            target_groups: list[list[dict[str, Any]]] = list(
                pool.imap(self._query_host_collector_log_targets, host_targets)
            )

        return merge_log_targets(*target_groups)

    @abc.abstractmethod
    def _get_k8s_resource_type(self) -> str:
        """获取 K8S 资源类型。

        :return: K8S 资源类型
        """
        raise NotImplementedError

    @abc.abstractmethod
    def _list_related_k8s_targets(self) -> list[dict[str, Any]]:
        """获取关联的 K8S 目标列表。

        :return: 关联 K8S 目标信息列表
        """
        raise NotImplementedError

    def _build_k8s_source_infos(self) -> list[dict[str, Any]]:
        """构建 K8S 资源关联关系查询所需的 source_info 列表。

        将 K8S 目标数据转换为关联关系查询所需的 source_info 格式。

        :return: source_info 字典列表，无可用数据时返回空列表
        """
        related_k8s_targets: list[dict[str, Any]] = self.list_related_k8s_targets().get("target_list", [])
        if not related_k8s_targets:
            return []

        source_info: dict[str, Any] = copy.deepcopy(related_k8s_targets[0])
        if not source_info.get("bcs_cluster_id"):
            return []

        resource_type: str = self._get_k8s_resource_type()
        is_workload: bool = resource_type == K8S_RESOURCE_TYPE[K8STargetType.WORKLOAD]

        workload: str = source_info.pop("workload", "")
        if workload and is_workload:
            kind, name = workload.split(":", 1)
            source_info[kind.lower()] = name
            source_info["name"] = kind.lower()
        else:
            source_info["name"] = resource_type

        return [source_info]

    def _build_relation_qs(
        self,
        source_infos: list[dict[str, Any]],
        target_type: type[Source],
    ) -> list[dict[str, Any]]:
        """构建 K8S 资源关联关系查询参数列表。

        基于 source_infos 和目标类型生成 RelationQ 查询参数。Node 类型会同时尝试 Pod 与 Node 两条路径。

        :param source_infos: 由 _build_k8s_source_infos 构建的 source_info 字典列表
        :param target_type: 关联目标类型（如 SourceService、SourceDatasource）
        :return: RelationQ 查询参数列表
        """
        source_info: dict[str, Any] = source_infos[0]
        start_time, end_time = self._get_time_range()

        paths: list[type[Source]] = [SourceK8sPod]
        if source_info["name"] == SourceK8sNode.name:
            # 关联关系默认按最短路返回，因此 Node 需要同时尝试 Pod 与 Node 路径，提升关联准确性。
            paths = [SourceK8sPod, SourceK8sNode]

        qs: list[dict[str, Any]] = []
        for path in paths:
            qs.extend(
                RelationQ.generate_q(
                    bk_biz_id=self._alert.event.bk_biz_id,
                    source_info=source_info,
                    target_type=target_type,
                    start_time=start_time,
                    end_time=end_time,
                    path_resource=[path],
                )
            )

        return qs

    def list_related_k8s_targets(self) -> dict[str, str | list]:
        """获取关联 K8S 目标信息。

        :return: 包含资源类型和目标列表的字典
        """
        resource_type: str = self._get_k8s_resource_type()
        target_list: list[dict[str, Any]] = self._list_related_k8s_targets()
        for target in target_list:
            # 若未设置资源类型字段，则进行补充
            target.setdefault(resource_type, self._alert.event.target)

        return {"resource_type": resource_type, "target_list": target_list}

    def list_related_host_targets(self) -> list[dict[str, Any]]:
        """获取关联主机目标信息。
        :return: 主机目标信息列表
        """
        ip: str | None = self._get_dimension_value(["ip", "bk_target_ip"])
        bk_cloud_id: int = self._get_dimension_value(["bk_cloud_id"], 0)
        bk_host_id: int | None = self._get_dimension_value(["bk_host_id", "host_id"])
        if not ip or bk_host_id is None:
            return []

        target: dict[str, Any] = {
            "bk_target_ip": ip,
            "bk_host_id": bk_host_id,
            "bk_cloud_id": bk_cloud_id,
            "display_name": ip,
            "bk_host_name": "",
        }
        return [target]

    def list_related_apm_targets(self) -> list[dict[str, Any]]:
        """获取关联 APM 目标信息。

        默认实现：基于关联关系从 K8S 资源反查 APM 服务。

        :return: APM 目标信息列表
        """
        source_infos: list[dict[str, Any]] = self._build_k8s_source_infos()
        if not source_infos:
            return []

        qs: list[dict[str, Any]] = self._build_relation_qs(source_infos, target_type=SourceService)
        if not qs:
            return []

        apm_target_set: set[frozenset] = set()
        for relation in RelationQ.query(qs, fill_with_empty=True):
            if not relation:
                continue

            for node in relation.nodes:
                node_source_info: dict[str, Any] = node.source_info.to_source_info()
                app_name: str = node_source_info.get("apm_application_name", "")
                service_name: str = node_source_info.get("apm_service_name", "")
                if not app_name or not service_name:
                    continue

                apm_target_set.add(frozenset({"app_name": app_name, "service_name": service_name}.items()))

        return [dict(target) for target in apm_target_set]

    @abc.abstractmethod
    def list_related_log_targets(self) -> list[dict[str, Any]]:
        """获取关联日志目标信息。

        :return: 日志目标信息列表
        """
        raise NotImplementedError


class DefaultTarget(BaseTarget):
    """默认目标对象。

    当告警目标类型为空或未知时使用的默认实现。
    """

    TARGET_TYPE = EventTargetType.EMPTY

    def _get_k8s_resource_type(self) -> str:
        return ""

    def _list_related_k8s_targets(self) -> list[dict[str, Any]]:
        return []

    def list_related_apm_targets(self) -> list[dict[str, Any]]:
        return []

    def list_related_log_targets(self) -> list[dict[str, Any]]:
        """获取日志类告警关联的日志目标信息。

        日志类告警直接使用策略配置中的索引集 ID，并根据告警维度和策略过滤条件生成日志查询的过滤条件（addition）。
        """
        query_config: dict[str, Any] | None = get_alert_query_config_or_none(self._alert)
        if not query_config:
            return []

        index_set_id: str
        clustering_type, clustering_index_set_id = get_log_clustering_info(self._alert.strategy or {})
        is_clustering: bool = bool(clustering_type and clustering_index_set_id)
        if is_clustering:
            index_set_id = clustering_index_set_id
        else:
            if query_config.get("data_source_label") != DataSourceLabel.BK_LOG_SEARCH:
                return []

            index_set_id = str(query_config.get("index_set_id", 0))

        # 获取完整的索引集信息
        index_sets: list[dict[str, Any]] = get_biz_index_sets_with_cache(bk_biz_id=self._alert.event.bk_biz_id)
        index_set_info: dict[str, Any] | None = next(
            (i for i in index_sets if str(i.get("index_set_id", 0)) == index_set_id),
            None,
        )
        if not index_set_info:
            return []

        extra_filter_dict: dict[str, list[str]] = {}
        exclude_fields: set[str] | None = None
        if is_clustering:
            time_range: tuple[int, int] | None = get_log_clustering_time_range(self._alert, clustering_type)
            if time_range:
                start_time, end_time = time_range
                extra_filter_dict = get_log_clustering_filter_dict(self._alert, clustering_type, start_time, end_time)
                exclude_fields = {"sensitivity", "signature", "__dist_05"}

        # 构造日志查询过滤条件
        log_search_condition: dict[str, Any] = build_log_search_condition(
            query_config=query_config,
            dimensions=get_alert_dimensions(self._alert),
            exclude_fields=exclude_fields,
            extra_filter_dict=extra_filter_dict,
            is_merge2keyword=not is_clustering,
        )
        if is_clustering:
            # 聚类告警依赖 addition 过滤，keyword 置空可让前端保持 UI 过滤模式。
            log_search_condition["keyword"] = ""

        # 返回完整的索引集信息，并补充 addition 和 keyword 字段
        log_target: dict[str, Any] = copy.deepcopy(index_set_info)
        log_target.update(log_search_condition)
        return [log_target]


class BaseK8STarget(BaseTarget):
    """K8S 目标对象基类。

    为所有 Kubernetes 相关的目标对象提供通用实现，例如根据 ``TARGET_TYPE`` 解析 K8S 资源类型，以及基于告警维度构造目标信息。

    子类通常只需设置 :attr:`TARGET_TYPE` 并复用本类实现的通用方法，例如
    :meth:`_get_k8s_resource_type` 和 :meth:`_list_related_k8s_targets`，即可完成针对
    Pod、Workload 等不同 K8S 实体的告警目标建模。
    """

    def _get_k8s_resource_type(self) -> str:
        return K8S_RESOURCE_TYPE[self.TARGET_TYPE]

    def _list_related_k8s_targets(self) -> list[dict[str, Any]]:
        alert_dimensions: dict[str, int | str] = self.dimensions
        target: dict[str, Any] = {"bcs_cluster_id": alert_dimensions.get("bcs_cluster_id", "")}
        if "namespace" in alert_dimensions:
            target["namespace"] = alert_dimensions["namespace"]
        if "workload_kind" in alert_dimensions and "workload_name" in alert_dimensions:
            # 如果存在工作负载信息，组合成 workload 字段
            target["workload"] = f"{alert_dimensions['workload_kind']}:{alert_dimensions['workload_name']}"

        return [target]

    def _k8s_related_log_targets(self) -> list[dict[str, Any]]:
        """获取 K8S 路径关联的日志索引集列表。

        通过关联关系查询日志索引集，并构建 Lucene keyword 语句（容器条件 OR serverIp）
        """
        source_infos: list[dict[str, Any]] = self._build_k8s_source_infos()
        if not source_infos:
            return []

        qs: list[dict[str, Any]] = self._build_relation_qs(source_infos, target_type=SourceDatasource)
        if not qs:
            return []

        # 构建容器信息相关查询条件
        source_info: dict[str, Any] = source_infos[0]
        k8s_query_strings: list[str] = []

        namespace: str | None = source_info.get("namespace")
        if namespace:
            k8s_query_strings.append(f'__ext.io_kubernetes_pod_namespace: "{namespace}"')

        pod: str | None = source_info.get(K8S_RESOURCE_TYPE[K8STargetType.POD]) or self._get_dimension_value(
            ["pod", "pod_name"]
        )
        if pod:
            k8s_query_strings.append(f'__ext.io_kubernetes_pod: "{pod}"')
        elif self._get_k8s_resource_type() == K8S_RESOURCE_TYPE[K8STargetType.WORKLOAD]:
            k8s_query_strings.append(f"__ext.io_kubernetes_pod: *{source_info[source_info['name']]}*")

        # 获取 serverIp
        host_targets: list[dict[str, Any]] = self.list_related_host_targets()
        server_ip: str = host_targets[0]["bk_target_ip"] if host_targets else ""

        # 组合容器条件和 serverIp 条件（OR 关系）
        container_clause: str = " AND ".join(k8s_query_strings)
        ip_clause: str = f'serverIp: "{server_ip}"' if server_ip else ""
        keyword: str = " OR ".join(f"({c})" if " AND " in c else c for c in (container_clause, ip_clause) if c)

        log_targets: list[dict[str, Any]] = self._list_related_log_targets(self._alert.event.bk_biz_id, qs)
        if keyword:
            for log_target in log_targets:
                log_target["keyword"] = keyword

        return log_targets

    def _apm_related_log_targets(self) -> list[dict[str, Any]]:
        return self._list_related_apm_log_targets(self.list_related_apm_targets())

    def list_related_log_targets(self) -> list[dict[str, Any]]:
        """获取容器类告警关联的日志目标信息。

        并发查询 K8S、APM 和主机关联采集项路径的日志索引集，并按来源优先级去重合并。
        """
        host_targets: list[dict[str, Any]] = self.list_related_host_targets()
        with ThreadPool(3) as pool:
            k8s_future = pool.apply_async(self._k8s_related_log_targets)
            apm_future = pool.apply_async(self._apm_related_log_targets)
            host_collector_future = pool.apply_async(
                self._list_related_host_collector_log_targets,
                args=(host_targets,),
            )

            k8s_log_targets: list[dict[str, Any]] = k8s_future.get() or []
            apm_log_targets: list[dict[str, Any]] = apm_future.get() or []
            host_collector_log_targets: list[dict[str, Any]] = host_collector_future.get() or []

        return merge_log_targets(k8s_log_targets, apm_log_targets, host_collector_log_targets)


class K8SPodTarget(BaseK8STarget):
    """K8S Pod 目标对象"""

    TARGET_TYPE = K8STargetType.POD


class K8SWorkloadTarget(BaseK8STarget):
    """K8S Workload 目标对象"""

    TARGET_TYPE = K8STargetType.WORKLOAD


class K8SServiceTarget(BaseK8STarget):
    """K8S Service 目标对象"""

    TARGET_TYPE = K8STargetType.SERVICE


class K8SNodeTarget(BaseK8STarget):
    """K8S Node 目标对象"""

    TARGET_TYPE = K8STargetType.NODE


class APMServiceTarget(DefaultTarget):
    """APM 服务目标对象"""

    TARGET_TYPE = APMTargetType.SERVICE

    def _get_k8s_resource_type(self) -> str:
        # APM 场景下资源类型都为 workload。
        return K8S_RESOURCE_TYPE[K8STargetType.WORKLOAD]

    def _list_related_k8s_targets(self) -> list[dict[str, Any]]:
        apm_target_list: list[dict[str, Any]] = self.list_related_apm_targets()
        if not apm_target_list:
            return []

        workloads: list[dict[str, Any]] = EntitySet.get_service_workloads(
            bk_biz_id=self._alert.event.bk_biz_id,
            app_name=apm_target_list[0]["app_name"],
            service_name=apm_target_list[0]["service_name"],
        )
        return [
            {
                "workload": f"{w['kind']}:{w['name']}",
                "bcs_cluster_id": w["bcs_cluster_id"],
                "namespace": w["namespace"],
            }
            for w in workloads
        ]

    def list_related_apm_targets(self) -> list[dict[str, Any]]:
        try:
            app_name, service_name = APMTargetType.parse_target(self._alert.event.target or "")
        except ValueError:
            return []
        if not app_name or not service_name:
            return []
        return [{"app_name": app_name, "service_name": service_name}]

    def list_related_host_targets(self) -> list[dict[str, Any]]:
        apm_target_list: list[dict[str, Any]] = self.list_related_apm_targets()
        if not apm_target_list:
            return []

        # 调用 HostHandler 获取 APM 应用关联的主机列表
        apm_target: dict[str, Any] = apm_target_list[0]
        host_list: list[dict] = HostHandler.list_application_hosts(
            bk_biz_id=self._alert.event.bk_biz_id,
            app_name=apm_target["app_name"],
            service_name=apm_target["service_name"],
        )

        # 若无关联的主机，则返回空列表
        if not host_list:
            return []

        # 提取主机 id 列表，将字符串格式的主机 id 转换为整数
        target_hosts: list[dict[str, str | int]] = []
        for host in host_list:
            bk_host_id: str | None = host.get("bk_host_id")
            if not bk_host_id or not str(bk_host_id).isdigit():
                continue

            target_hosts.append(
                {
                    "bk_host_id": int(bk_host_id),
                    "bk_target_ip": host["bk_host_innerip"],
                    "bk_cloud_id": int(host["bk_cloud_id"]),
                    "display_name": host["bk_host_innerip"],
                    "bk_host_name": "",
                }
            )

        return target_hosts

    def list_related_log_targets(self) -> list[dict[str, Any]]:
        origin_log_targets: list[dict[str, Any]] = super().list_related_log_targets()
        apm_log_targets: list[dict[str, Any]] = sorted(
            self._list_related_apm_log_targets(self.list_related_apm_targets()),
            key=lambda t: not t.get("is_app_datasource", False),
        )
        return merge_log_targets(origin_log_targets, apm_log_targets)


class HostTarget(DefaultTarget):
    """主机目标对象"""

    TARGET_TYPE = EventTargetType.HOST

    def _get_k8s_resource_type(self) -> str:
        return K8S_RESOURCE_TYPE[K8STargetType.WORKLOAD]

    # Source.name（小写）-> 标准 K8S workload kind（大写）的映射
    _SOURCE_TYPE_TO_K8S_KIND: dict[str, str] = {
        SourceK8sDeployment.name: "Deployment",
        SourceK8sDaemonSet.name: "DaemonSet",
        SourceK8sStatefulSet.name: "StatefulSet",
    }

    def _list_related_k8s_targets(self) -> list[dict[str, Any]]:
        if not self._alert.event.ip:
            return []

        start_time, end_time = self._get_time_range()
        workload_source_types: list[type[Source]] = [SourceK8sDeployment, SourceK8sDaemonSet, SourceK8sStatefulSet]
        qs: list[dict[str, Any]] = []
        for workload_source_type in workload_source_types:
            qs.extend(
                RelationQ.generate_q(
                    bk_biz_id=self._alert.event.bk_biz_id,
                    source_info=SourceSystem(bk_target_ip=self._alert.event.ip),
                    target_type=workload_source_type,
                    start_time=start_time,
                    end_time=end_time,
                )
            )

        k8s_target_set: set[frozenset] = set()
        for relation in RelationQ.query(qs, fill_with_empty=True):
            if not relation:
                continue

            for node in relation.nodes:
                info: dict[str, Any] = node.source_info.to_source_info()
                bcs_cluster_id: str = info.get("bcs_cluster_id", "")
                namespace: str = info.get("namespace", "")
                source_type: str = node.source_type
                workload_name: str = info.get(source_type, "")
                workload_kind: str = self._SOURCE_TYPE_TO_K8S_KIND.get(source_type, "")
                if not all([bcs_cluster_id, namespace, workload_kind, workload_name]):
                    continue

                k8s_target_set.add(
                    frozenset(
                        {
                            "workload": f"{workload_kind}:{workload_name}",
                            "bcs_cluster_id": bcs_cluster_id,
                            "namespace": namespace,
                        }.items()
                    )
                )

        return [dict(target) for target in k8s_target_set]

    def list_related_host_targets(self) -> list[dict[str, Any]]:
        return [
            {
                "bk_host_id": self._alert.event.bk_host_id,
                "bk_target_ip": self._alert.event.ip,
                "bk_cloud_id": self._alert.event.bk_cloud_id,
                "display_name": self._alert.event.ip,
                "bk_host_name": "",
            }
        ]

    def _host_relation_log_targets(self) -> list[dict[str, Any]]:
        """获取主机关系图关联的日志目标。"""
        start_time, end_time = self._get_time_range()
        qs: list[dict[str, Any]] = []
        for path in [SourceK8sPod, SourceK8sNode]:
            qs.extend(
                RelationQ.generate_q(
                    bk_biz_id=self._alert.event.bk_biz_id,
                    source_info=SourceSystem(
                        bk_target_ip=self._alert.event.ip,
                    ),
                    target_type=SourceDatasource,
                    start_time=start_time,
                    end_time=end_time,
                    path_resource=[path],
                )
            )

        related_log_targets: list[dict[str, Any]] = []
        addition: list[dict[str, Any]] = [{"field": "serverIp", "operator": "=", "value": [self._alert.event.ip]}]
        for related_log_target in self._list_related_log_targets(self._alert.event.bk_biz_id, qs):
            related_log_target.setdefault("addition", []).extend(addition)
            related_log_targets.append(related_log_target)
        return related_log_targets

    def list_related_log_targets(self) -> list[dict[str, Any]]:
        """获取主机告警关联的日志目标信息。

        日志类 HOST 告警优先使用原始日志策略配置；未命中时并发查询主机关系日志和主机关联采集项日志。
        """
        origin_log_targets: list[dict[str, Any]] = super().list_related_log_targets()
        if origin_log_targets:
            return origin_log_targets

        if not self._alert.event.ip:
            return []

        host_targets: list[dict[str, Any]] = self.list_related_host_targets()
        with ThreadPool(2) as pool:
            host_relation_future = pool.apply_async(self._host_relation_log_targets)
            host_collector_future = pool.apply_async(
                self._list_related_host_collector_log_targets,
                args=(host_targets,),
            )

            host_relation_log_targets: list[dict[str, Any]] = host_relation_future.get() or []
            host_collector_log_targets: list[dict[str, Any]] = host_collector_future.get() or []

        return merge_log_targets(host_relation_log_targets, host_collector_log_targets)


_TARGET_TYPE_MAP: dict[str, type[BaseTarget]] = {
    EventTargetType.EMPTY: DefaultTarget,
    EventTargetType.HOST: HostTarget,
    K8STargetType.POD: K8SPodTarget,
    K8STargetType.NODE: K8SNodeTarget,
    K8STargetType.SERVICE: K8SServiceTarget,
    K8STargetType.WORKLOAD: K8SWorkloadTarget,
    APMTargetType.SERVICE: APMServiceTarget,
}


def get_target_instance(alert: AlertDocument) -> BaseTarget:
    """获取目标对象实例。

    :param alert: 告警对象
    :return: 目标对象实例
    """
    target_type: str | None = alert.event.target_type
    target_cls: type[BaseTarget] = _TARGET_TYPE_MAP.get(target_type, DefaultTarget)
    return target_cls(alert)

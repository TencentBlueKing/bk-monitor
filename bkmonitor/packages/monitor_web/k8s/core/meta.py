"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
import time
from collections.abc import Iterable
from contextlib import contextmanager
from typing import Any

from django.conf import settings
from django.db.models import F, Max, Min, Value
from django.db.models.functions import Concat
from django.utils.functional import cached_property

from bkm_space.utils import bk_biz_id_to_space_uid
from bkmonitor.models import (
    BCSCluster,
    BCSContainer,
    BCSIngress,
    BCSNode,
    BCSPod,
    BCSService,
    BCSWorkload,
)
from bkmonitor.utils.time_tools import hms_string
from core.drf_resource import api
from monitor_web.k8s.core.filters import escape_promql_regex, load_resource_filter
from monitor_web.k8s.core.gpu_compat import gpu_or
from monitor_web.k8s.core.pod_memory import POD_MEMORY_METRICS, pod_memory_usage
from monitor_web.k8s.core.promql_query import (
    K8S_BASE_STEP_SECONDS,
    K8S_HISTORY_WINDOW_SECONDS,
    K8S_RECENT_WINDOW_SECONDS,
    empty_namespace_history_windows,
    get_k8s_query_bounds,
    get_k8s_recent_point,
    get_k8s_short_window,
    query_history_windows,
    query_k8s_promql_series,
)


logger = logging.getLogger(__name__)


class FilterCollection:
    """
    过滤查询集合

    内部过滤条件是一个字典， 可以通过 add、remove来添加过滤条件
    """

    def __init__(self, meta):
        self.filters = dict()
        self.meta = meta
        self.query_set = meta.resource_class.objects.all().order_by("id")
        if meta.only_fields:
            self.query_set = self.query_set.only(*self.meta.only_fields)

    def add(self, filter_obj):
        self.filters[filter_obj.filter_uid] = filter_obj
        return self

    def remove(self, filter_obj):
        self.filters.pop(filter_obj.filter_uid, None)
        return self

    @cached_property
    def filter_queryset(self):
        queryset = self.query_set
        scope = self.meta.federated_resource_filter
        if scope is not None:
            queryset = queryset.filter(scope)
        for filter_obj in self.filters.values():
            if scope is not None and filter_obj.filter_uid == self.meta.cluster_filter.filter_uid:
                continue
            queryset = queryset.filter(**self.transform_filter_dict(filter_obj))
        return queryset

    def transform_filter_dict(self, filter_obj) -> dict:
        """用于ORM的查询条件"""
        resource_type = filter_obj.resource_type
        resource_meta = load_resource_meta(resource_type, self.meta.bk_biz_id, self.meta.bcs_cluster_id)
        if not resource_meta:
            return filter_obj.filter_dict

        orm_filter_dict = {}
        for key, value in filter_obj.filter_dict.items():
            # 解析查询条件， 带双下划线表示特殊查询条件，不带表示等于
            parsed_token = key.split("__", 1)
            if parsed_token[0] == key:
                field_name = key
            else:
                field_name, condition = parsed_token
            # 字段映射， prometheus数据字段 映射到 ORM中的 模型字段
            field_name = self.meta.column_mapping.get(field_name, field_name)
            # 重新组装特殊查询条件
            new_key = field_name if len(parsed_token) == 1 else f"{field_name}__{condition}"
            orm_filter_dict[new_key] = value
        return orm_filter_dict

    def filter_string(self, exclude=""):
        where_string_list = []
        for filter_type, filter_obj in self.filters.items():
            if exclude and filter_type.startswith(exclude):
                continue

            if filter_type.startswith("workload") and len(filter_obj.value) > 1:
                # 多个 workload_id 查询支持
                filter_obj.value = filter_obj.value[:1]
                # workload_filters = [load_resource_filter("workload", value, fuzzy=filter_obj.fuzzy)
                #                     for value in filter_obj.value]
                # self.filters.pop(filter_type, None)
                # return list(self.make_multi_workload_filter_string(workload_filters))

            where_string_list.append(filter_obj.filter_string())
        return ",".join(where_string_list)

    def make_multi_workload_filter_string(self, workload_filters):
        for workload_filter in workload_filters:
            self.filters[workload_filter.filter_uid] = workload_filter
            yield self.filter_string()
            self.filters.pop(workload_filter.filter_uid, None)


class NetworkWithRelation:
    """网络场景，层级关联支持"""

    def label_join_service(self, filter_exclude=""):
        label_filters = FilterCollection(self)
        for filter_id, r_filter in self.filter.filters.items():
            if r_filter.resource_type == "ingress":
                return self.label_join_ingress(filter_exclude)
            if r_filter.resource_type != "pod":
                label_filters.add(r_filter)

        return (
            f"(count by (service, namespace, pod) "
            f"(pod_with_service_relation{{{label_filters.filter_string(exclude=filter_exclude)}}}) * 0 + 1)"
            f" * on (namespace, pod) group_left()"
        )

    def label_join_ingress(self, filter_exclude=""):
        return self.label_join(filter_exclude)

    def label_join_pod(self, filter_exclude=""):
        label_filters = FilterCollection(self)
        filter_service = False
        for filter_id, r_filter in self.filter.filters.items():
            if r_filter.resource_type == "ingress":
                return self.label_join(filter_exclude)
            if r_filter.resource_type == "service":
                filter_service = True
            if r_filter.resource_type != "pod":
                label_filters.add(r_filter)

        if filter_service:
            return self.label_join_service(filter_exclude)

        return ""

    def label_join(self, filter_exclude=""):
        label_filters = FilterCollection(self)
        for filter_id, r_filter in self.filter.filters.items():
            if r_filter.resource_type != "pod":
                label_filters.add(r_filter)

        return f"""(count by (bk_biz_id, bcs_cluster_id, namespace, ingress, service, pod)
            (ingress_with_service_relation{{{label_filters.filter_string(exclude=filter_exclude)}}}) * 0 + 1)
            * on (namespace, service) group_left(pod)
            (count by (service, namespace, pod) (pod_with_service_relation))
            * on (namespace, pod) group_left()"""

    def clean_metric_name(self, metric_name):
        if metric_name.startswith("nw_"):
            return metric_name[3:]
        return metric_name

    @property
    def pod_filters(self):
        pod_filters = FilterCollection(self)
        pod_filters.add(load_resource_filter("bcs_cluster_id", self.bcs_cluster_id))
        for filter_id, r_filter in self.filter.filters.items():
            if r_filter.resource_type in ["pod", "namespace", "workload"]:
                pod_filters.add(r_filter)
        return pod_filters


class K8sResourceMeta:
    """
    k8s资源基类
    """

    filter = None
    federated_resource_filter = None
    resource_field = ""
    resource_class = None
    column_mapping = {}
    only_fields = []
    method = ""
    agg_interval = ""

    # 只有整条表达式按所选窗口聚合时，末端结果才能覆盖历史资源。
    # 固定聚合、瞬时配额和依赖实时关联的指标都需要保留历史补查能力。
    window_metrics = {
        "container_cpu_usage_seconds_total",
        "container_cpu_cfs_throttled_ratio",
        "container_memory_working_set_bytes",
        "container_network_receive_bytes_total",
        "container_network_transmit_bytes_total",
        "node_boot_time_seconds",
        "node_cpu_seconds_total",
        "node_memory_working_set_bytes",
        "node_memory_usage_ratio",
        "node_pod_usage",
        "node_network_receive_bytes_total",
        "node_network_transmit_bytes_total",
        "node_network_receive_packets_total",
        "node_network_transmit_packets_total",
        "node_gpu_mem_used",
        "node_gpu_power_usage",
    }

    @property
    def resource_field_list(self):
        return [self.resource_field]

    def __init__(self, bk_biz_id, bcs_cluster_id):
        """
        初始化时还会实例化一个 FilterCollection()
        附带有 集群id和业务id信息
        """
        self.bk_biz_id = bk_biz_id
        self.bcs_cluster_id = bcs_cluster_id
        self.setup_filter()
        self.agg_interval = ""
        self.set_agg_method()

    @property
    def bcs_cluster_id_filter(self):
        for f_uid, f_obj in self.filter.filters.items():
            if f_uid.startswith("bcs_cluster_id"):
                filter_string = f"bcs_cluster_id={f_obj.filter_string().split('=')[1]}"
                return filter_string
        return ""

    def set_agg_interval(self, start_time, end_time):
        """只改变外层窗口，rate/increase 和子查询保持原有分钟精度。"""
        if self.method == "count":
            self.agg_interval = ""
        elif self.method == "sum":
            self.agg_interval = "1m"
        else:
            # 保留原有窗口取整规则，子查询至少覆盖一个分钟步长。
            duration = max(end_time - start_time, K8S_BASE_STEP_SECONDS)
            self.agg_interval = hms_string(duration, upper=True)

    def set_agg_method(self, method="sum"):
        self.method = method
        if method == "count":
            # 重置interval
            self.set_agg_interval(0, 1)

    @contextmanager
    def _fixed_agg(self, method: str):
        """固定聚合方式的列不能改变后续查询的聚合状态。"""
        previous = self.method, self.agg_interval
        try:
            self.method, self.agg_interval = method, ""
            yield
        finally:
            self.method, self.agg_interval = previous

    def setup_filter(self):
        """
        启动过滤查询条件
        默认添加 集群id 和业务id 两个过滤信息
        """
        if self.filter is not None:
            return
        self.filter = FilterCollection(self)
        # 默认范围，集群
        self.cluster_filter = load_resource_filter("bcs_cluster_id", self.bcs_cluster_id)
        self.filter.add(self.cluster_filter)

        """
        针对共享集群进行判断, 如果是共享集群，则需要获取集群下的所有命名空间
        cluster_info： { bcs_cluster_id: {"namespace_list": [], "cluster_type": BcsClusterType}}
        """
        space_uid = bk_biz_id_to_space_uid(self.bk_biz_id)
        cluster_info: dict[str, dict] = api.kubernetes.get_cluster_info_from_bcs_space(
            {"bk_biz_id": self.bk_biz_id, "space_uid": space_uid, "shard_only": True}
        )

        if self.bcs_cluster_id in cluster_info and not isinstance(
            self, K8sNodeMeta | K8sClusterMeta | K8sNamespaceMeta
        ):
            namespaces = cluster_info[self.bcs_cluster_id].get("namespace_list")
            self.filter.add(load_resource_filter("namespace", namespaces))
        # 不再添加业务id 过滤，有集群过滤即可。
        # else:
        #     self.filter.add(load_resource_filter("bk_biz_id", self.bk_biz_id))

        # 默认过滤 container_name!="POD"
        self.filter.add(load_resource_filter("container_exclude", ""))

    def get_from_meta(self):
        """
        数据获取来源

        从 meta 获取数据
        """
        return self.filter.filter_queryset

    def retry_get_from_meta(self):
        return []

    def distinct(self, queryset):
        if self.federated_resource_filter is None or isinstance(queryset, list):
            return queryset
        # The proxy lists one logical resource even when several members contain it.
        resource_ids = queryset.order_by().values("namespace", "name").annotate(first_id=Min("pk")).values("first_id")
        return queryset.filter(pk__in=resource_ids)

    def _classify_promql_series(
        self,
        batches: Iterable[list[dict[str, Any]]],
        page_size: int,
        count_mode: str,
    ) -> tuple[
        list[tuple[float | int, dict[str, Any]]],
        list[tuple[float | int, int, dict[str, Any]]],
        list[tuple[float | int, dict[str, Any]]],
    ]:
        """从新到旧按需读取。每条时序只保留最后有效点，再按资源去重。"""
        current, historical = [], []
        seen = set()
        empty = {}
        current_ids = set()
        limit = page_size + int(count_mode == "has_more")
        for batch in batches:
            points = []
            batch_keys = set()
            for line in batch:
                # 不同标签的时序可能映射到同一个资源，仍需参与本次排序。
                key = frozenset(line["dimensions"].items())
                if key in seen:
                    continue
                last = next((pt for pt in reversed(line.get("datapoints") or []) if pt[0] is not None), None)
                if last is None:
                    if len(batch) <= limit and key not in batch_keys:
                        empty[key] = line
                    continue
                batch_keys.add(key)
                empty.pop(key, None)
                points.append((last[0], last[1], line))

            # 只过滤较早区间的重复点。同一批的重复行仍参与排序，并阻止复用有歧义的值。
            seen.update(batch_keys)
            if not current and points:
                # 尾窗停报时，全范围最近上报的这一组仍优先于其他历史高低值。
                latest = max(timestamp for _, timestamp, _ in points)
                current = [(value, line) for value, timestamp, line in points if timestamp == latest]
                current_ids = set(self._resource_names(line for _, line in current))
                if count_mode != "total" and len(current_ids) >= limit:
                    break
                points = [entry for entry in points if entry[1] != latest]
            historical.extend(points)
            # 只差下一页的证据时可提前结束。展示缺行时更早的高低值仍可能改变排序。
            if count_mode == "has_more" and len(current_ids) == page_size:
                if any(name not in current_ids for name in self._resource_names(line for _, _, line in points)):
                    break

        # 沿用候选数不超过限制时才保留空时序的语义。空点不能遮住更早的有效值。
        empty_lines = [(float("-inf"), line) for line in empty.values()] if len(seen) + len(empty) <= limit else []
        return current, historical, empty_lines

    def _lines_to_resource_objs(
        self,
        lines: list[tuple[float | int, dict[str, Any]]],
        *,
        seen_resource_ids: set[str] | None = None,
    ) -> tuple[list[Any], set[str]]:
        obj_list = []
        resource_ids = set() if seen_resource_ids is None else seen_resource_ids
        for _, line in lines:
            try:
                resource_name = self.get_resource_name(line, include_namespace=True)
            except KeyError:
                # 如果没有维度字段，则当做无效数据
                continue

            if resource_name not in resource_ids:
                resource_obj = self.resource_class()
                obj_list.append(self.clean_resource_obj(resource_obj, line))
                resource_ids.add(resource_name)
        return obj_list, resource_ids

    def get_from_promql(
        self,
        start_time,
        end_time,
        order_by="",
        page_size=20,
        method="sum",
        *,
        count_mode="total",
        sort_series=None,
        chart_scenario=None,
    ):
        """按排序列取资源。滚动列表多取一个候选探测下一页，图表只取 TopK。"""
        try:
            self.set_agg_method(method)
            self.set_agg_interval(start_time, end_time)
            aggregate = method in {"avg", "max", "min"}
            covers_history = aggregate and order_by.lstrip("-") in self.window_metrics
            limit = page_size + int(count_mode == "has_more")
            # 需要总数时，纯窗口指标保留每个资源的聚合结果。其余列沿用范围 TopK。
            topk = None if covers_history and count_mode == "total" else limit
            recent_start, _ = get_k8s_short_window(start_time, end_time, K8S_RECENT_WINDOW_SECONDS)
            if aggregate:
                query_start = recent_start
            elif count_mode == "total":
                query_start, _ = get_k8s_short_window(start_time, end_time, K8S_HISTORY_WINDOW_SECONDS)
            else:
                query_start, _ = get_k8s_short_window(start_time, end_time)

            def query(start, end, size):
                return query_k8s_promql_series(
                    bk_biz_id=self.bk_biz_id,
                    promql=self.meta_prom_by_sort(order_by=order_by, page_size=size),
                    start_time=start,
                    end_time=end,
                )

            series = query(query_start, end_time, topk)
            if aggregate and topk and len(series) >= limit:
                # 多条时序可能映射到同一资源，不能把重复项算作下一页。
                identities = set(self._resource_names(series))
                if len(identities) < limit:
                    series = query(query_start, end_time, None)

            def batches():
                yield series
                if covers_history or query_start <= start_time:
                    return
                if aggregate:
                    # 关联列只按分钟找历史候选，避免每分钟重复计算完整聚合窗口。
                    self.set_agg_interval(start_time, start_time + K8S_BASE_STEP_SECONDS)
                # 按同一网格划分左闭右开区间，避免不足一分钟的尾差触发额外求值。
                first, _ = get_k8s_query_bounds(start_time, end_time)
                boundary, _ = get_k8s_query_bounds(query_start, end_time)
                day = K8S_HISTORY_WINDOW_SECONDS
                windows = range(boundary, first, -day)
                if not windows:
                    return
                lower = max(first, boundary - day)
                batch = query(lower, boundary, topk)
                yield batch

                # 消费方可在首日结束后停止。其余日期仅跳过已确认没有新资源的日段。
                skip = set()
                if isinstance(self, K8sNamespaceMeta) and len(series) < page_size and lower - first >= 2 * day:
                    skip = self._empty_namespace_windows(
                        order_by.lstrip("-"), series, batch, first, lower, chart_scenario, method, count_mode, topk
                    )

                remaining = (upper for upper in windows[1:] if upper not in skip)
                column = order_by.lstrip("-")
                workers = "1"
                if isinstance(self, K8sNamespaceMeta) and self._namespace_parallel_allowed(
                    column, method, count_mode, chart_scenario
                ):
                    configured = str(settings.K8S_NAMESPACE_HISTORY_WORKERS)
                    if configured in {"2", "3", "4"}:
                        workers = configured
                if workers == "1":
                    for upper in remaining:
                        yield query(max(first, upper - day), upper, topk)
                    return
                # 过滤器可能持有可变状态，在请求线程构造一次，工作线程只接收查询参数与惰性窗口生成器。
                promql = self.meta_prom_by_sort(order_by=order_by, page_size=topk)
                bounds = ((max(first, upper - day), upper) for upper in remaining)
                yield from query_history_windows(self.bk_biz_id, promql, bounds, int(workers))

            current, historical, empty = self._classify_promql_series(batches(), page_size, count_mode)
            reverse = order_by.startswith("-")
            if order_by:
                current.sort(key=lambda entry: entry[0], reverse=reverse)
            objects, seen = self._lines_to_resource_objs(current)
            enough = count_mode != "total" and len(objects) >= limit
            remaining = []
            if not enough:
                if order_by:
                    historical.sort(key=lambda entry: (entry[0], entry[1]), reverse=reverse)
                remaining = [(value, line) for value, _, line in historical] + empty

            if sort_series is not None and getattr(series, "complete", False) and len(current) == len(objects):
                candidates = current[:page_size]
                # 当各分钟的 TopK 发生轮换时，较早入榜的点未必是该资源的最新值。
                # 只在候选未被截断且资源身份无歧义时，复用不同分钟的值。
                if (
                    len(candidates) < page_size
                    and (topk is None or len(series) <= topk)
                    and len(series) == len(set(self._resource_names(series)))
                ):
                    candidates.extend(remaining[: page_size - len(candidates)])
                bounds = get_k8s_query_bounds(recent_start, end_time)
                for _, line in candidates:
                    point = get_k8s_recent_point(line.get("datapoints"), bounds)
                    if point is None:
                        break
                    sort_series.append({"dimensions": line["dimensions"], "datapoints": [point]})

            if enough:
                return objects[:limit]
            extra, _ = self._lines_to_resource_objs(remaining, seen_resource_ids=seen)
            return objects + extra if count_mode == "total" else (objects + extra)[:limit]
        finally:
            self.set_agg_method()
            self.agg_interval = ""

    def _resource_names(self, series):
        for line in series:
            try:
                yield self.get_resource_name(line, include_namespace=True)
            except KeyError:
                continue

    def get_resource_name(self, series, *, include_namespace=False):
        meta_field_list = [series["dimensions"][field] for field in self.resource_field_list]
        resource_name = ":".join(meta_field_list)
        if (self.federated_resource_filter is not None or include_namespace) and self.resource_field in {
            "pod_name",
            "container_name",
            "workload_name",
            "service",
            "ingress",
        }:
            namespace = series["dimensions"].get("namespace")
            if namespace:
                return f"{namespace}|{resource_name}"
            if self.federated_resource_filter is not None:
                raise KeyError("namespace")
        return resource_name

    def clean_resource_obj(self, obj, series):
        dimensions = dict(series["dimensions"])
        for origin, target in self.column_mapping.items():
            if origin in dimensions:
                dimensions[target] = dimensions.pop(origin, None)
        obj.__dict__.update(dimensions)
        obj.bk_biz_id = self.bk_biz_id
        obj.bcs_cluster_id = self.bcs_cluster_id
        return obj

    @property
    def meta_prom(self):
        """默认资源查询promql"""
        return self.meta_prom_with_container_cpu_usage_seconds_total

    def meta_prom_by_sort(self, order_by="", page_size=20):
        order_field = order_by.strip("-")

        expr = getattr(self, f"meta_prom_with_{order_field}", None)
        if expr is None:
            raise NotImplementedError(f"metric: {order_field} not supported")
        if page_size is None:
            return expr
        if order_by.startswith("-"):
            return f"topk({page_size}, {expr})"
        # 升序取反要覆盖整个表达式，包括节点内存等带减法的指标。
        return f"topk({page_size}, ({expr}) * -1) * -1"

    @property
    def meta_prom_with_node_boot_time_seconds(self):
        return self.tpl_prom_with_nothing("node_boot_time_seconds")

    @property
    def meta_prom_with_container_memory_working_set_bytes(self):
        return self.tpl_prom_with_nothing("container_memory_working_set_bytes")

    @property
    def meta_prom_with_container_cpu_usage_seconds_total(self):
        return self.tpl_prom_with_rate("container_cpu_usage_seconds_total")

    @property
    def meta_prom_with_kube_pod_cpu_requests_ratio(self):
        raise NotImplementedError("metric: [kube_pod_cpu_requests_ratio] not supported")

    @property
    def meta_prom_with_kube_pod_cpu_limits_ratio(self):
        raise NotImplementedError("metric: [kube_pod_cpu_limits_ratio] not supported")

    @property
    def meta_prom_with_kube_pod_memory_requests_ratio(self):
        raise NotImplementedError("metric: [kube_pod_memory_requests_ratio] not supported")

    @property
    def meta_prom_with_kube_pod_memory_limits_ratio(self):
        raise NotImplementedError("metric: [kube_pod_memory_limits_ratio] not supported")

    @property
    def meta_prom_with_container_network_receive_bytes_total(self):
        # 网络入流量（性能场景）维度层级: pod_name -> workload -> namespace -> cluster
        return self.tpl_prom_with_rate("container_network_receive_bytes_total", exclude="container_exclude")

    @property
    def meta_prom_with_container_network_transmit_bytes_total(self):
        # 网络出流量（性能场景）维度层级: pod_name -> workload -> namespace -> cluster
        return self.tpl_prom_with_rate("container_network_transmit_bytes_total", exclude="container_exclude")

    @property
    def meta_prom_with_nw_container_network_receive_bytes_total(self):
        # 网络入流量（网络场景）维度层级: pod_name -> service -> ingress -> namespace -> cluster
        return self.tpl_prom_with_rate("nw_container_network_receive_bytes_total", exclude="container_exclude")

    @property
    def meta_prom_with_nw_container_network_transmit_bytes_total(self):
        # 网络出流量（网络场景）维度层级: pod_name -> service -> ingress -> namespace -> cluster
        return self.tpl_prom_with_rate("nw_container_network_transmit_bytes_total", exclude="container_exclude")

    @property
    def meta_prom_with_nw_container_network_receive_packets_total(self):
        return self.tpl_prom_with_rate("nw_container_network_receive_packets_total", exclude="container_exclude")

    @property
    def meta_prom_with_nw_container_network_transmit_packets_total(self):
        return self.tpl_prom_with_rate("nw_container_network_transmit_packets_total", exclude="container_exclude")

    @property
    def meta_prom_with_nw_container_network_receive_errors_total(self):
        return self.tpl_prom_with_rate("nw_container_network_receive_errors_total", exclude="container_exclude")

    @property
    def meta_prom_with_nw_container_network_transmit_errors_total(self):
        return self.tpl_prom_with_rate("nw_container_network_transmit_errors_total", exclude="container_exclude")

    @property
    def meta_prom_with_nw_container_network_receive_errors_ratio(self):
        return f"""{self.meta_prom_with_nw_container_network_receive_errors_total}
        /
        {self.meta_prom_with_nw_container_network_receive_packets_total}"""

    @property
    def meta_prom_with_nw_container_network_transmit_errors_ratio(self):
        return f"""{self.meta_prom_with_nw_container_network_transmit_errors_total}
        /
        {self.meta_prom_with_nw_container_network_transmit_packets_total}"""

    @property
    def meta_prom_with_container_cpu_cfs_throttled_ratio(self):
        raise NotImplementedError("metric: [container_cpu_cfs_throttled_ratio] not supported")

    def tpl_prom_with_rate(self, metric_name, exclude=""):
        raise NotImplementedError(f"metric: [{metric_name}] not supported")

    def tpl_prom_with_nothing(self, metric_name, exclude=""):
        raise NotImplementedError(f"metric: [{metric_name}] not supported")

    @property
    def agg_method(self):
        return "last" if self.method == "sum" else self.method

    @property
    def subquery_range(self) -> str:
        return f"[{self.agg_interval}:1m]"

    def over_time_expr(self, expr: str) -> str:
        # 裸 gauge 也按分钟采样，避免直接对原始采样点计算造成权重及峰值变化。
        return f"{self.agg_method}_over_time({expr}{self.subquery_range})"

    def add_filter(self, filter_obj):
        self.filter.add(filter_obj)

    def workload_relation_filter_string(self, include_workload=True):
        relation_filters = FilterCollection(self)
        allowed_types = {"bcs_cluster_id", "namespace"}
        if include_workload:
            allowed_types.add("workload")
        for resource_filter in self.filter.filters.values():
            if resource_filter.resource_type in allowed_types:
                relation_filters.add(resource_filter)
        return relation_filters.filter_string()

    def gpu_workload_relation(self):
        dimensions = "bcs_cluster_id, workload_kind, workload_name, namespace, pod_name"

        def relation(include_workload):
            return f"""max by ({dimensions}) (
      label_replace(
        pod_with_workload_relation{{{self.workload_relation_filter_string(include_workload)}}},
        "pod_name", "$1", "pod", "(.+)"
      )
    )"""

        legacy = f"""count by ({dimensions}) (
      container_cpu_usage_seconds_total{{{self.filter.filter_string()}}}
    ) * 0 + 1"""
        return f"""(({relation(True)})
    or (({legacy})
      unless on(bcs_cluster_id, namespace, pod_name)
      ({relation(False)})
    ))"""

    def gpu_prom_with_workload_relation(self, metric_name, group_dimensions, include_container=False):
        gpu_dimensions = "bcs_cluster_id, pod_name, namespace"
        if include_container:
            gpu_dimensions += ", container_name"
        return f"""(sum by ({group_dimensions})
    ({self.gpu_workload_relation()}
    * on(bcs_cluster_id, pod_name, namespace)
    group_right(workload_kind, workload_name)
    sum by ({gpu_dimensions}) (
      {gpu_or(metric_name, self.filter.filter_string(exclude="workload"))}
    )))"""

    def pod_requests_with_sidecar_expr(self, filter_string):
        """容器 request 求和口径（含原生 sidecar），用于对齐调度器装箱口径。

        = 常规容器 request  or  运行中的 restartable-init(sidecar) request。
        sidecar 用 kube_pod_init_container_status_running == 1 近似识别：普通 init 跑完即停、
        running 置 0；只有常驻 sidecar 持续 running。不依赖 KSM / k8s 版本，也不从 pod spec
        精确判定（准确性与成本权衡）。用 or 取并集，保证无 sidecar 的 pod 不被丢弃。
        注意：仅在 node / cluster 维度精确，workload / namespace 维度 init 指标可能缺相应标签。
        """
        running_sidecar = (
            f"kube_pod_init_container_resource_requests{{{filter_string}}}"
            " * on(namespace,pod,container) group_left() "
            f"(kube_pod_init_container_status_running{{{self.bcs_cluster_id_filter}}} == 1)"
        )
        return f"(kube_pod_container_resource_requests{{{filter_string}}} or ({running_sidecar}))"

    def pod_limits_with_sidecar_expr(self, filter_string, resource):
        """容器 limit 求和口径（含运行中的 init / 原生 sidecar），用于使用率分母。"""
        unit = "core" if resource == "cpu" else "byte"
        resource_filter = f'resource="{resource}",unit="{unit}",{filter_string}'
        running_sidecar = (
            f"kube_pod_init_container_resource_limits{{{resource_filter}}}"
            " * on(namespace,pod,container) group_left() "
            f"(kube_pod_init_container_status_running{{{self.bcs_cluster_id_filter}}} == 1)"
        )
        return f"(kube_pod_container_resource_limits{{{resource_filter}}} or ({running_sidecar}))"


class K8sPodMeta(K8sResourceMeta, NetworkWithRelation):
    resource_field = "pod_name"
    resource_class = BCSPod
    column_mapping = {"workload_kind": "workload_type", "pod_name": "name"}
    only_fields = ["name", "namespace", "workload_type", "workload_name", "bk_biz_id", "bcs_cluster_id"]

    def pod_memory_quota_filters(self):
        empty_containers = tuple(
            filter_id
            for filter_id, resource_filter in self.filter.filters.items()
            if filter_id.startswith("container")
            and not filter_id.startswith("container_exclude")
            and not any(resource_filter.value)
        )
        return self.filter.filter_string(exclude=("workload", *empty_containers))

    def pod_memory_usage(self, metric_name, exclude=""):
        if any(
            filter_id.startswith("container")
            and not filter_id.startswith("container_exclude")
            and any(resource_filter.value)
            for filter_id, resource_filter in self.filter.filters.items()
        ):
            filters = self.filter.filter_string(exclude=exclude)
            child_filters = ",".join(filter(None, (filters, 'container_name!="",container_name!="POD"')))
            return (
                "sum by (bcs_cluster_id, workload_kind, workload_name, namespace, pod_name) "
                f"({metric_name}{{{child_filters}}})"
            )
        # Empty container filters carry no selection; the shared builder adds the
        # child-only exclusions while leaving the parent cgroup eligible.
        filters = self.filter.filter_string(exclude=(exclude, "container") if exclude else "container")
        return pod_memory_usage(metric_name, filters)

    def nw_tpl_prom_with_rate(self, metric_name, exclude=""):
        metric_name = self.clean_metric_name(metric_name)
        if self.agg_interval:
            return f"""label_replace(sum by (namespace, pod) ({self.label_join_pod(exclude)}
            sum by (namespace, pod)
            ({self.agg_method}_over_time(rate({metric_name}{{{self.pod_filters.filter_string()}}}[1m]){self.subquery_range}))),
            "pod_name", "$1", "pod", "(.*)")"""

        return f"""label_replace({self.agg_method} by (namespace, pod) ({self.label_join_pod(exclude)}
                    sum by (namespace, pod)
                    (rate({metric_name}{{{self.pod_filters.filter_string()}}}[1m]))),
            "pod_name", "$1", "pod", "(.*)")"""

    def tpl_prom_with_rate(self, metric_name, exclude=""):
        if metric_name.startswith("nw_"):
            # 网络场景下的pod数据，需要关联service 和 ingress
            # ingress_with_service_relation 指标忽略pod相关过滤， 因为该指标对应的pod为采集器所属pod，没意义。
            return self.nw_tpl_prom_with_rate(metric_name, exclude="pod")

        if self.agg_interval:
            return (
                f"sum by (workload_kind, workload_name, namespace, pod_name) "
                f"({self.agg_method}_over_time(rate("
                f"{metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[1m]){self.subquery_range}))"
            )
        return (
            f"{self.method} by (workload_kind, workload_name, namespace, pod_name) "
            f"(rate({metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[1m]))"
        )

    def tpl_prom_with_nothing(self, metric_name, exclude=""):
        if metric_name in POD_MEMORY_METRICS and self.method != "count":
            # Select the instantaneous Pod total before computing time statistics.
            usage = (
                "sum by (workload_kind, workload_name, namespace, pod_name) "
                f"({self.pod_memory_usage(metric_name, exclude)})"
            )
            if self.agg_interval:
                return self.over_time_expr(f"({usage})")
            return usage
        if self.agg_interval:
            selector = f"{metric_name}{{{self.filter.filter_string(exclude=exclude)}}}"
            return f"sum by (workload_kind, workload_name, namespace, pod_name) ({self.over_time_expr(selector)})"

        return (
            f"{self.method} by (workload_kind, workload_name, namespace, pod_name) "
            f"({metric_name}{{{self.filter.filter_string(exclude=exclude)}}})"
        )

    @property
    def meta_prom_with_container_cpu_cfs_throttled_ratio(self):
        if self.agg_interval:
            return (
                f"sum by (workload_kind, workload_name, namespace, pod_name) "
                f"({self.agg_method}_over_time((increase("
                f"container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[1m]) / increase("
                f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[1m])){self.subquery_range}))"
            )

        return (
            f"{self.method} by (workload_kind, workload_name, namespace, pod_name) "
            f"((increase(container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[1m]) / increase("
            f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[1m])))"
        )

    @property
    def meta_prom_with_kube_pod_cpu_requests_ratio(self):
        promql = (
            self.meta_prom_with_container_cpu_usage_seconds_total
            + "/ "
            + self.meta_prom_with_kube_pod_container_resource_requests_cpu_cores
        )
        return promql

    @property
    def meta_prom_with_kube_pod_cpu_limits_ratio(self):
        promql = (
            self.meta_prom_with_container_cpu_usage_seconds_total
            + "/ "
            + f"""(sum by (workload_kind, workload_name, namespace,pod_name)
    ((count by (workload_kind, workload_name, pod_name, namespace) (
        container_cpu_system_seconds_total{{{self.filter.filter_string()}}}
    ) * 0 + 1) *
    on(pod_name, namespace)
    group_right(workload_kind, workload_name)
    sum by (pod_name, namespace) (
      {self.pod_limits_with_sidecar_expr(self.filter.filter_string(exclude="workload"), "cpu")}
    )))"""
        )
        return promql

    @property
    def meta_prom_with_kube_pod_container_resource_requests_cpu_cores(self):
        promql = f"""(sum by (workload_kind, workload_name, namespace,pod_name)
    ((count by (workload_kind, workload_name, pod_name, namespace) (
        container_cpu_system_seconds_total{{{self.filter.filter_string()}}}
    ) * 0 + 1) *
    on(pod_name, namespace)
    group_right(workload_kind, workload_name)
    sum by (pod_name, namespace) (
      kube_pod_container_resource_requests_cpu_cores{{{self.filter.filter_string(exclude="workload")}}}
    )))"""
        return promql

    @property
    def meta_prom_with_kube_pod_memory_requests_ratio(self):
        promql = (
            self.meta_prom_with_container_memory_working_set_bytes
            + "/ "
            + self.meta_prom_with_kube_pod_container_resource_requests_memory_bytes
        )
        return promql

    @property
    def meta_prom_with_kube_pod_memory_limits_ratio(self):
        promql = (
            self.meta_prom_with_container_memory_working_set_bytes
            + "/ "
            + f"""(sum by (workload_kind, workload_name, namespace,pod_name)
    ((count by (workload_kind, workload_name, pod_name, namespace) (
        {self.pod_memory_usage("container_memory_working_set_bytes")}
    ) * 0 + 1) *
    on(pod_name, namespace)
    group_right(workload_kind, workload_name)
    sum by (pod_name, namespace) (
      {self.pod_limits_with_sidecar_expr(self.pod_memory_quota_filters(), "memory")}
    )))"""
        )
        return promql

    @property
    def meta_prom_with_kube_pod_container_resource_requests_memory_bytes(self):
        promql = f"""(sum by (workload_kind, workload_name, namespace,pod_name)
    ((count by (workload_kind, workload_name, pod_name, namespace) (
        {self.pod_memory_usage("container_memory_working_set_bytes")}
    ) * 0 + 1) *
    on(pod_name, namespace)
    group_right(workload_kind, workload_name)
    sum by (pod_name, namespace) (
      kube_pod_container_resource_requests_memory_bytes{{{self.pod_memory_quota_filters()}}}
    )))"""
        return promql

    # TKE GPU
    @property
    def meta_prom_with_container_gpu_utilization(self):
        """容器实际使用的算力"""
        return self.gpu_prom_with_workload_relation(
            "container_gpu_utilization", "workload_kind, workload_name, namespace, pod_name"
        )

    @property
    def meta_prom_with_container_gpu_memory_total(self):
        """容器实际使用的显存（原始数据为MB）"""
        return self.gpu_prom_with_workload_relation(
            "container_gpu_memory_total", "workload_kind, workload_name, namespace, pod_name"
        )

    @property
    def meta_prom_with_container_core_utilization_percentage(self):
        """容器实际使用的算力占申请算力的百分比"""
        return self.gpu_prom_with_workload_relation(
            "container_core_utilization_percentage", "workload_kind, workload_name, namespace, pod_name"
        )

    @property
    def meta_prom_with_container_mem_utilization_percentage(self):
        """容器实际使用的显存占申请显存的百分比"""
        return self.gpu_prom_with_workload_relation(
            "container_mem_utilization_percentage", "workload_kind, workload_name, namespace, pod_name"
        )

    @property
    def meta_prom_with_container_request_gpu_memory(self):
        """容器申请的显存（原始数据为MB）"""
        return self.gpu_prom_with_workload_relation(
            "container_request_gpu_memory", "workload_kind, workload_name, namespace, pod_name"
        )

    @property
    def meta_prom_with_container_request_gpu_utilization(self):
        """容器申请的算力"""
        return self.gpu_prom_with_workload_relation(
            "container_request_gpu_utilization", "workload_kind, workload_name, namespace, pod_name"
        )

    # taiji GPU
    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_cpu_core_used(self):
        """太极 GPU 容器 CPU 使用核心"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_cpu_core_used")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_resource_request_cpu(self):
        """太极 GPU 容器 CPU 申请核心"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_resource_request_cpu")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_mem_usage_bytes(self):
        """太极 GPU 容器内存使用量"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_mem_usage_bytes")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_resource_request_mem(self):
        """太极 GPU 容器内存申请量"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_resource_request_mem")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_gpu_used(self):
        """太极 GPU 容器使用算力（卡数）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_gpu_used")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_resource_request_gpu(self):
        """太极 GPU 容器申请算力（卡数）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_resource_request_gpu")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_vgpu_gpu_mem_usage(self):
        """太极 GPU 容器使用显存（GB）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_vgpu_gpu_mem_usage")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_vgpu_gpu_mem_total(self):
        """太极 GPU 容器总显存（GB）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_vgpu_gpu_mem_total")


class K8sClusterMeta(K8sResourceMeta):
    resource_field = "bcs_cluster_id"
    resource_class = BCSCluster
    column_mapping = {"cluster": "name"}
    only_fields = ["name", "bk_biz_id", "bcs_cluster_id"]

    @property
    def meta_prom_with_node_cpu_seconds_total(self):
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['mode!="idle"'])
        return self.tpl_prom_with_rate("node_cpu_seconds_total", filter_string)

    @property
    def meta_prom_with_node_cpu_capacity_ratio(self):
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['resource="cpu"'])
        if self.agg_method:
            # 分子固定取最近 1m 的 request 聚合，不随外层聚合窗口放大
            return (
                "sum by (bcs_cluster_id)(sum by (bcs_cluster_id,pod) "
                f"({self.agg_method}_over_time({self.pod_requests_with_sidecar_expr(filter_string)}[1m:1m]))"
                " / "
                f"on (pod) group_left() count (count by (pod)"
                f'(kube_pod_status_phase{{{self.bcs_cluster_id_filter},phase!="Evicted"}})) by (pod))'
                " / "
                f"{self.tpl_prom_with_nothing('kube_node_status_allocatable', filter_string=filter_string)}"
            )
        return (
            "sum by (bcs_cluster_id)(sum by (bcs_cluster_id,pod) "
            f"({self.pod_requests_with_sidecar_expr(filter_string)})"
            " / "
            f"on (pod) group_left() count (count by (pod)"
            f'(kube_pod_status_phase{{{self.bcs_cluster_id_filter},phase!="Evicted"}})) by (pod))'
            " / "
            f"{self.tpl_prom_with_nothing('kube_node_status_allocatable', filter_string=filter_string)}"
        )

    @property
    def meta_prom_with_node_cpu_usage_ratio(self):
        """
        指标聚合方法写死，使用 avg
        ```PromQL
        (
            1 - avg by(bcs_cluster) (
            rate(node_cpu_seconds_total{
                mode="idle",
                bk_biz_id="2",
                bcs_cluster_id="BCS-K8S-00000"
            }[1m]))
        ) * 100
        ```
        """
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['mode="idle"'])
        # 写死汇聚方法（临时覆盖后自动还原，不污染实例状态）
        with self._fixed_agg("avg"):
            return f"(1 - ({self.tpl_prom_with_rate('node_cpu_seconds_total', filter_string=filter_string)})) * 100"

    @property
    def meta_prom_with_node_memory_working_set_bytes(self):
        """sum by (bcs_cluster_id)(node_memory_MemTotal_bytes) - sum by (bcs_cluster_id) (node_memory_MemAvailable_bytes)"""
        filter_string = self.filter.filter_string()
        return (
            f"{self.tpl_prom_with_nothing('node_memory_MemTotal_bytes', filter_string=filter_string)}"
            f"-"
            f"{self.tpl_prom_with_nothing('node_memory_MemAvailable_bytes', filter_string=filter_string)}"
        )

    @property
    def meta_prom_with_node_memory_capacity_ratio(self):
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['resource="memory"'])
        if self.agg_method:
            # 分子固定取最近 1m 的 request 聚合，不随外层聚合窗口放大
            return (
                "sum by (bcs_cluster_id)(sum by (bcs_cluster_id,pod) "
                f"({self.agg_method}_over_time({self.pod_requests_with_sidecar_expr(filter_string)}[1m:1m]))"
                " / "
                f"on (pod) group_left() count (count by (pod)"
                f'(kube_pod_status_phase{{{self.bcs_cluster_id_filter},phase!="Evicted"}})) by (pod))'
                "/"
                f"{self.tpl_prom_with_nothing('kube_node_status_allocatable', filter_string=filter_string)}"
            )
        return (
            "sum by (bcs_cluster_id)(sum by (bcs_cluster_id,pod) "
            f"({self.pod_requests_with_sidecar_expr(filter_string)})"
            " / "
            f"on (pod) group_left() count (count by (pod)"
            f'(kube_pod_status_phase{{{self.bcs_cluster_id_filter},phase!="Evicted"}})) by (pod))'
            "/"
            f"{self.tpl_prom_with_nothing('kube_node_status_allocatable', filter_string=filter_string)}"
        )

    @property
    def meta_prom_with_node_memory_usage_ratio(self):
        """(1 - (sum by (bcs_cluster_id)(node_memory_MemAvailable_bytes) / sum by (bcs_cluster_id)(node_memory_MemTotal_bytes)))"""
        filter_string = self.filter.filter_string()
        return (
            f"(1 - ({self.tpl_prom_with_nothing('node_memory_MemAvailable_bytes', filter_string=filter_string)}"
            f"/"
            f"{self.tpl_prom_with_nothing('node_memory_MemTotal_bytes', filter_string=filter_string)}))"
        )

    @property
    def meta_prom_with_master_node_count(self):
        """count by (bcs_cluster_id)(sum by (bcs_cluster_id)(kube_node_role{role=~"master|control-plane"}))"""
        filter_string = self.filter.filter_string()
        filter_string += ","
        filter_string += 'role=~"master|control-plane"'
        return f"""count by (bcs_cluster_id)(sum by (pod, bcs_cluster_id)(kube_node_role{{{filter_string}}}))"""

    @property
    def meta_prom_with_worker_node_count(self):
        """count by(bcs_cluster_id)(kube_node_labels) - count(sum by (bcs_cluster_id, node)(kube_node_role{role=~"master|control-plane"}))"""
        filter_string = self.filter.filter_string()
        return f"""(count by(bcs_cluster_id)(kube_node_labels{{{filter_string}}})
         -
         count(sum by (node)(kube_node_role{{{filter_string}, role=~"master|control-plane"}})))"""

    @property
    def meta_prom_with_node_pod_usage(self):
        """sum by (bcs_cluster_id)(kubelet_running_pods) / sum by (bcs_cluster_id)(kube_node_status_capacity_pods)"""
        return (
            f"{self.tpl_prom_with_nothing('kubelet_running_pods')}"
            f"/"
            f"{self.tpl_prom_with_nothing('kube_node_status_capacity_pods')}"
        )

    @property
    def meta_prom_with_node_network_receive_bytes_total(self):
        """sum(rate(node_network_receive_bytes_total{device!~"lo|veth.*"}[1m])) by (bcs_cluster_id)"""
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['device!~"lo|veth.*"'])
        return self.tpl_prom_with_rate("node_network_receive_bytes_total", filter_string=filter_string)

    @property
    def meta_prom_with_node_network_transmit_bytes_total(self):
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['device!~"lo|veth.*"'])
        return self.tpl_prom_with_rate("node_network_transmit_bytes_total", filter_string=filter_string)

    @property
    def meta_prom_with_node_network_receive_packets_total(self):
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['device!~"lo|veth.*"'])
        return self.tpl_prom_with_rate("node_network_receive_packets_total", filter_string=filter_string)

    @property
    def meta_prom_with_node_network_transmit_packets_total(self):
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['device!~"lo|veth.*"'])
        return self.tpl_prom_with_rate("node_network_transmit_packets_total", filter_string=filter_string)

    # 容量场景 GPU（数据源为 TKE elastic-gpu-exporter 的卡级 gpu_* 指标，labels: node/card）
    @property
    def meta_prom_with_node_gpu_usage_ratio(self):
        """GPU使用率：卡级算力使用率按集群求均值；聚合方法写死 avg"""
        with self._fixed_agg("avg"):
            return self.tpl_prom_with_nothing("gpu_core_utilization_percentage")

    @property
    def meta_prom_with_node_gpu_mem_usage_ratio(self):
        """GPU显存使用率 = sum(已用显存)/sum(单卡总显存) * 100，加权口径；聚合方法写死 sum"""
        with self._fixed_agg("sum"):
            return f"({self.tpl_prom_with_nothing('gpu_mem_usage')} / {self.tpl_prom_with_nothing('gpu_mem_each_card')}) * 100"

    @property
    def meta_prom_with_node_gpu_mem_used(self):
        """GPU显存使用量（原始数据为MiB）"""
        return self.tpl_prom_with_nothing("gpu_mem_usage")

    @property
    def meta_prom_with_node_gpu_power_usage(self):
        """GPU功耗（单位W）"""
        return self.tpl_prom_with_nothing("gpu_power_usage")

    @property
    def meta_prom_with_node_gpu_temperature(self):
        """GPU温度：取集群内最高卡温；聚合方法写死 max。注意：指标名 gpu_temprature 为 exporter 原始拼写，不要改成 temperature"""
        with self._fixed_agg("max"):
            return self.tpl_prom_with_nothing("gpu_temprature")

    @property
    def meta_prom_with_node_gpu_anomaly_count(self):
        """GPU异常数 = ECC错误增量(counter_type="aggregate" 终身累计，单调) + 掉卡数(gpu_count 对 1d 基线的下降)

        掉卡按 (bcs_cluster_id, node) 粒度求差后再 sum，避免集群级 max 折叠节点导致掉卡被掩盖；
        以 1d 内出现过 gpu_count 的节点为基准并用 or 兜底：exporter 静默的 GPU 节点按全卡掉卡计入(可观测性丢失即异常)；
        合法摘卡/节点缩容在基线滚动过期(1d)前会被计为掉卡，属已知取舍。
        ECC 窗口后端写死 5m(此处无 $interval 可用)，前端图表用 $interval，大 interval 下两端会有差异(同既有 rate[1m] 惯例)。
        """
        filter_string = self.filter.filter_string()
        ecc_filter = ",".join([filter_string, 'counter_type="aggregate"'])
        # 掉卡半双源(见 K8sNodeMeta.meta_prom_with_node_gpu_anomaly_count 说明):gpu_count 走 gpu_or,
        # max_over_time 用子查询 [1d:1m];ECC 半暂维持原生(dcgm ECC 默认禁用,任务 #4)。
        gpu_count_leaf = gpu_or("gpu_count", filter_string)
        baseline = f"max by (bcs_cluster_id, node) (max_over_time({gpu_count_leaf}[1d:1m]))"
        current = f"max by (bcs_cluster_id, node) ({gpu_count_leaf})"
        return (
            "sum by (bcs_cluster_id) ("
            f"(sum by (bcs_cluster_id, node) (increase(gpu_ecc_error_count{{{ecc_filter}}}[5m])) or {baseline} * 0)"
            " + "
            f"clamp_min({baseline} - ({current} or {baseline} * 0), 0)"
            ")"
        )

    # TKE GPU
    @property
    def meta_prom_with_container_gpu_utilization(self):
        return self.tpl_prom_with_nothing("container_gpu_utilization")

    @property
    def meta_prom_with_container_gpu_memory_total(self):
        """容器实际使用的显存（原始数据为MB）"""
        return self.tpl_prom_with_nothing("container_gpu_memory_total")

    @property
    def meta_prom_with_container_core_utilization_percentage(self):
        return self.tpl_prom_with_nothing("container_core_utilization_percentage")

    @property
    def meta_prom_with_container_mem_utilization_percentage(self):
        return self.tpl_prom_with_nothing("container_mem_utilization_percentage")

    @property
    def meta_prom_with_container_request_gpu_memory(self):
        """容器申请的显存（原始数据为MB）"""
        return self.tpl_prom_with_nothing("container_request_gpu_memory")

    @property
    def meta_prom_with_container_request_gpu_utilization(self):
        return self.tpl_prom_with_nothing("container_request_gpu_utilization")

    # taiji GPU
    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_cpu_core_used(self):
        """太极 GPU 容器 CPU 使用核心"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_cpu_core_used")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_resource_request_cpu(self):
        """太极 GPU 容器 CPU 申请核心"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_resource_request_cpu")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_mem_usage_bytes(self):
        """太极 GPU 容器内存使用量"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_mem_usage_bytes")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_resource_request_mem(self):
        """太极 GPU 容器内存申请量"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_resource_request_mem")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_gpu_used(self):
        """太极 GPU 容器使用算力（卡数）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_gpu_used")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_resource_request_gpu(self):
        """太极 GPU 容器申请算力（卡数）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_resource_request_gpu")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_vgpu_gpu_mem_usage(self):
        """太极 GPU 容器使用显存（GB）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_vgpu_gpu_mem_usage")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_vgpu_gpu_mem_total(self):
        """太极 GPU 容器总显存（GB）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_vgpu_gpu_mem_total")

    def tpl_prom_with_nothing(self, metric_name, exclude="", filter_string=""):
        if not filter_string:
            filter_string = self.filter.filter_string(exclude=exclude)
        # GPU 指标叶子走双源:(原生 or dcgm 等价);非 GPU 指标原样返回(见 gpu_compat.gpu_or)
        leaf = gpu_or(metric_name, filter_string)
        if self.agg_interval:
            return f"sum by (bcs_cluster_id) ({self.over_time_expr(leaf)})"
        return f"{self.method} by (bcs_cluster_id) ({leaf})"

    def tpl_prom_with_rate(self, metric_name, exclude="", filter_string=""):
        if not filter_string:
            filter_string = self.filter.filter_string(exclude=exclude)
        if self.agg_interval:
            return (
                f"sum by (bcs_cluster_id) "
                f"({self.agg_method}_over_time(rate("
                f"{metric_name}{{{filter_string}}}[1m]){self.subquery_range}))"
            )
        return f"{self.method} by (bcs_cluster_id) (rate({metric_name}{{{filter_string}}}[1m]))"


class K8sNodeMeta(K8sResourceMeta):
    resource_field = "node"
    resource_class = BCSNode
    column_mapping = {"node": "name"}
    only_fields = ["name", "bk_biz_id", "bcs_cluster_id"]

    @property
    def meta_prom_with_node_cpu_seconds_total(self):
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['mode!="idle"'])
        return self.tpl_prom_with_rate("node_cpu_seconds_total", filter_string=filter_string)

    @property
    def meta_prom_with_node_cpu_capacity_ratio(self):
        # 过滤被标记为已驱逐的Pod
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['resource="cpu"'])
        if self.agg_method:
            # 分子固定取最近 1m 的 request 聚合，不随外层聚合窗口放大
            return (
                "sum by (node)(sum by (node,pod) "
                f"({self.agg_method}_over_time({self.pod_requests_with_sidecar_expr(filter_string)}[1m:1m]))"
                " / "
                f"on (pod) group_left() count (count by (pod)"
                f'(kube_pod_status_phase{{{self.bcs_cluster_id_filter},phase!="Evicted"}})) by (pod))'
                " / "
                f"{self.tpl_prom_with_nothing('kube_node_status_allocatable', filter_string=filter_string)}"
            )
        return (
            "sum by (node)(sum by (node,pod) "
            f"({self.pod_requests_with_sidecar_expr(filter_string)})"
            " / "
            f"on (pod) group_left() count (count by (pod)"
            f'(kube_pod_status_phase{{{self.bcs_cluster_id_filter},phase!="Evicted"}})) by (pod))'
            " / "
            f"{self.tpl_prom_with_nothing('kube_node_status_allocatable', filter_string=filter_string)}"
        )

    @property
    def meta_prom_with_node_cpu_usage_ratio(self):
        """
        指标聚合方法写死，使用 avg
        ```PromQL
        (
            1 - avg by(node) (
                rate(node_cpu_seconds_total{
                    mode="idle",
                    bk_biz_id="2",
                    bcs_cluster_id="BCS-K8S-00000",
                    node=~"^(node-127-0-0-1)$"
                }[1m]))
        ) * 100
        ```
        """
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['mode="idle"'])
        # 写死汇聚方法（临时覆盖后自动还原，不污染实例状态）
        with self._fixed_agg("avg"):
            return f"(1 - ({self.tpl_prom_with_rate('node_cpu_seconds_total', filter_string=filter_string)})) * 100"

    @property
    def meta_prom_with_node_memory_working_set_bytes(self):
        """sum by (node)(node_memory_MemTotal_bytes) - sum by (node) (node_memory_MemAvailable_bytes)"""
        filter_string = self.filter.filter_string()
        return (
            f"{self.tpl_prom_with_nothing('node_memory_MemTotal_bytes', filter_string=filter_string)}"
            f"-"
            f"{self.tpl_prom_with_nothing('node_memory_MemAvailable_bytes', filter_string=filter_string)}"
        )

    @property
    def meta_prom_with_node_memory_capacity_ratio(self):
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['resource="memory"'])
        if self.agg_method:
            # 分子固定取最近 1m 的 request 聚合，不随外层聚合窗口放大
            return (
                "sum by (node)(sum by (node,pod) "
                f"({self.agg_method}_over_time({self.pod_requests_with_sidecar_expr(filter_string)}[1m:1m]))"
                " / "
                f"on (pod) group_left() count (count by (pod)"
                f'(kube_pod_status_phase{{{self.bcs_cluster_id_filter},phase!="Evicted"}})) by (pod))'
                "/"
                f"{self.tpl_prom_with_nothing('kube_node_status_allocatable', filter_string=filter_string)}"
            )
        return (
            "sum by (node)(sum by (node,pod) "
            f"({self.pod_requests_with_sidecar_expr(filter_string)})"
            " / "
            f"on (pod) group_left() count (count by (pod)"
            f'(kube_pod_status_phase{{{self.bcs_cluster_id_filter},phase!="Evicted"}})) by (pod))'
            "/"
            f"{self.tpl_prom_with_nothing('kube_node_status_allocatable', filter_string=filter_string)}"
        )

    @property
    def meta_prom_with_node_memory_usage_ratio(self):
        """(1 - (sum by (node)(node_memory_MemAvailable_bytes) / sum by (node)(node_memory_MemTotal_bytes)))"""
        filter_string = self.filter.filter_string()
        return (
            f"(1 - ({self.tpl_prom_with_nothing('node_memory_MemAvailable_bytes', filter_string=filter_string)}"
            f"/"
            f"{self.tpl_prom_with_nothing('node_memory_MemTotal_bytes', filter_string=filter_string)}))"
        )

    @property
    def meta_prom_with_node_pod_usage(self):
        """sum by (node)(kubelet_running_pods) / sum by (node)(kube_node_status_capacity_pods)"""
        return (
            f"{self.tpl_prom_with_nothing('kubelet_running_pods')}"
            f"/"
            f"{self.tpl_prom_with_nothing('kube_node_status_capacity_pods')}"
        )

    @property
    def meta_prom_with_node_network_receive_bytes_total(self):
        """sum(rate(node_network_receive_bytes_total{device!~"lo|veth.*"}[1m])) by (node)"""
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['device!~"lo|veth.*"'])
        return self.tpl_prom_with_rate("node_network_receive_bytes_total", filter_string=filter_string)

    @property
    def meta_prom_with_node_network_transmit_bytes_total(self):
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['device!~"lo|veth.*"'])
        return self.tpl_prom_with_rate("node_network_transmit_bytes_total", filter_string=filter_string)

    @property
    def meta_prom_with_node_network_receive_packets_total(self):
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['device!~"lo|veth.*"'])
        return self.tpl_prom_with_rate("node_network_receive_packets_total", filter_string=filter_string)

    @property
    def meta_prom_with_node_network_transmit_packets_total(self):
        filter_string = self.filter.filter_string()
        filter_string = ",".join([filter_string] + ['device!~"lo|veth.*"'])
        return self.tpl_prom_with_rate("node_network_transmit_packets_total", filter_string=filter_string)

    # 容量场景 GPU（数据源为 TKE elastic-gpu-exporter 的卡级 gpu_* 指标，labels: node/card）
    @property
    def meta_prom_with_node_gpu_usage_ratio(self):
        """GPU使用率：卡级算力使用率按节点求均值；聚合方法写死 avg"""
        with self._fixed_agg("avg"):
            return self.tpl_prom_with_nothing("gpu_core_utilization_percentage")

    @property
    def meta_prom_with_node_gpu_mem_usage_ratio(self):
        """GPU显存使用率 = sum(已用显存)/sum(单卡总显存) * 100，加权口径；聚合方法写死 sum"""
        with self._fixed_agg("sum"):
            return f"({self.tpl_prom_with_nothing('gpu_mem_usage')} / {self.tpl_prom_with_nothing('gpu_mem_each_card')}) * 100"

    @property
    def meta_prom_with_node_gpu_mem_used(self):
        """GPU显存使用量（原始数据为MiB）"""
        return self.tpl_prom_with_nothing("gpu_mem_usage")

    @property
    def meta_prom_with_node_gpu_power_usage(self):
        """GPU功耗（单位W）"""
        return self.tpl_prom_with_nothing("gpu_power_usage")

    @property
    def meta_prom_with_node_gpu_temperature(self):
        """GPU温度：取节点内最高卡温；聚合方法写死 max。注意：指标名 gpu_temprature 为 exporter 原始拼写，不要改成 temperature"""
        with self._fixed_agg("max"):
            return self.tpl_prom_with_nothing("gpu_temprature")

    @property
    def meta_prom_with_node_gpu_anomaly_count(self):
        """GPU异常数 = ECC错误增量(counter_type="aggregate" 终身累计，单调) + 掉卡数(gpu_count 对 1d 基线的下降)

        以 1d 内出现过 gpu_count 的节点为基准并用 or 兜底：exporter 静默的 GPU 节点按全卡掉卡计入(可观测性丢失即异常)；
        合法摘卡/节点缩容在基线滚动过期(1d)前会被计为掉卡，属已知取舍。
        ECC 窗口后端写死 5m(此处无 $interval 可用)，前端图表用 $interval，大 interval 下两端会有差异(同既有 rate[1m] 惯例)。
        最外层括号不可省：meta_prom_by_sort 升序会拼接 " * -1"，裸 A + B 会因运算符优先级变成 A - B。
        """
        filter_string = self.filter.filter_string()
        ecc_filter = ",".join([filter_string, 'counter_type="aggregate"'])
        # 掉卡半双源:gpu_count 走 gpu_or(dcgm 用 count(DCGM_FI_DEV_GPU_UTIL) 合成,见 gpu_compat._card_count);
        # 因合成是复合表达式,max_over_time 用子查询 [1d:1m] 而非裸 [1d]。ECC 半暂维持原生(dcgm DCGM_FI_DEV_ECC_*
        # 默认 counters CSV 注释禁用,见任务 #4);dcgm-only 集群 ECC 半为空 -> baseline*0 = 0,掉卡半仍生效。
        gpu_count_leaf = gpu_or("gpu_count", filter_string)
        baseline = f"max by (node) (max_over_time({gpu_count_leaf}[1d:1m]))"
        current = f"max by (node) ({gpu_count_leaf})"
        return (
            f"((sum by (node) (increase(gpu_ecc_error_count{{{ecc_filter}}}[5m])) or {baseline} * 0)"
            " + "
            f"clamp_min({baseline} - ({current} or {baseline} * 0), 0))"
        )

    def tpl_prom_with_nothing(self, metric_name, exclude="", filter_string=""):
        if not filter_string:
            filter_string = self.filter.filter_string(exclude=exclude)
        # GPU 指标叶子走双源:(原生 or dcgm 等价);非 GPU 指标原样返回(见 gpu_compat.gpu_or)
        leaf = gpu_or(metric_name, filter_string)
        if self.agg_interval:
            return f"sum by (node) ({self.over_time_expr(leaf)})"
        return f"{self.method} by (node) ({leaf})"

    def tpl_prom_with_rate(self, metric_name, exclude="", filter_string=""):
        if not filter_string:
            filter_string = self.filter.filter_string(exclude=exclude)
        if self.agg_interval:
            return (
                f"sum by (node) "
                f"({self.agg_method}_over_time(rate("
                f"{metric_name}{{{filter_string}}}[1m]){self.subquery_range}))"
            )
        return f"{self.method} by (node) (rate({metric_name}{{{filter_string}}}[1m]))"


class NameSpaceQuerySet(list):
    def count(self):
        return len(self)

    def order_by(self, *field_names):
        # 如果没有提供字段名，则不进行排序
        if not field_names:
            return self

        def get_sort_key(item):
            key = []
            for field in field_names:
                # 检查是否为降序字段
                if field.startswith("-"):
                    field_name = field[1:]
                    # 使用负值来反转排序
                    key.append(-item.get(field_name, 0))
                else:
                    key.append(item.get(field, 0))
            return tuple(key)

        # 使用 sorted 函数进行排序
        sorted_data = sorted(self, key=get_sort_key)
        return NameSpaceQuerySet(sorted_data)


class NameSpace(dict):
    columns = ["bk_biz_id", "bcs_cluster_id", "namespace"]

    @property
    def __dict__(self):
        return self

    @property
    def objects(self):
        return BCSPod.objects.values(*self.columns)

    def __getattr__(self, item):
        if item in self:
            return self[item]
        return None

    def __setattr__(self, item, value):
        self[item] = value

    def __call__(self, **kwargs):
        ns = NameSpace.fromkeys(NameSpace.columns, None)
        ns.update(kwargs)
        return ns

    def to_meta_dict(self):
        return self


class K8sNamespaceMeta(K8sResourceMeta, NetworkWithRelation):
    resource_field = "namespace"
    resource_class = NameSpace.fromkeys(NameSpace.columns, None)
    column_mapping = {}

    def get_from_meta(self):
        queryset = self.filter.filter_queryset
        if self.federated_resource_filter is not None:
            namespaces = queryset.order_by("namespace").values_list("namespace", flat=True).distinct()
            return NameSpaceQuerySet(
                [
                    self.resource_class(bk_biz_id=self.bk_biz_id, bcs_cluster_id=self.bcs_cluster_id, namespace=ns)
                    for ns in namespaces
                ]
            )
        return self.distinct(queryset)

    def retry_get_from_meta(self):
        # 根据filter 类型进行重新查询
        for filter_id, r_filter in self.filter.filters.items():
            if r_filter.resource_type not in ["service", "ingress", "pod"]:
                continue
            else:
                filter_field = r_filter.resource_type
                break
        else:
            return []

        model = {
            "ingress": BCSIngress,
            "service": BCSService,
            "pod": BCSPod,
        }.get(filter_field)
        self.filter.query_set = model.objects.values(*NameSpace.columns)
        self.column_mapping = {"pod_name": "name", "service": "name", "ingress": "name"}
        return self.get_from_meta()

    @staticmethod
    def _namespace_network_columns() -> set[str]:
        return {
            "nw_container_network_receive_bytes_total",
            "nw_container_network_transmit_bytes_total",
            "nw_container_network_receive_packets_total",
            "nw_container_network_transmit_packets_total",
            "nw_container_network_receive_errors_total",
            "nw_container_network_transmit_errors_total",
        }

    def _namespace_probe_block_reason(self, column, method, count_mode, chart_scenario) -> str | None:
        """集中管理「场景 × 列 × 汇聚方法 × count_mode」的空窗探测支持范围，返回 None 表示允许。"""
        network_columns = self._namespace_network_columns()
        if chart_scenario and count_mode == "none":
            if chart_scenario not in settings.K8S_NAMESPACE_HISTORY_PROBE_SCENARIOS:
                return "scenario_disabled"
            if chart_scenario == "performance":
                if column != "container_cpu_usage_seconds_total":
                    return "unsupported_column"
            elif column not in network_columns:
                return "unsupported_column"
            if method != "sum":
                return "unsupported_method"
            return None
        # 非首屏图表路径保留原有 has_more + sum + 网络列契约（不受图表场景开关影响）。
        if count_mode != "has_more":
            return "count_mode"
        if method != "sum":
            return "unsupported_method"
        if column not in network_columns:
            return "unsupported_column"
        return None

    def _namespace_probe_allowed(self, column, method, count_mode, chart_scenario) -> bool:
        return self._namespace_probe_block_reason(column, method, count_mode, chart_scenario) is None

    def _namespace_parallel_allowed(self, column, method, count_mode, chart_scenario) -> bool:
        """并发仅覆盖探测可放行的轻量直接聚合（sum），排除重型极值均值与关联/联邦查询。"""
        if not (chart_scenario and method == "sum"):
            return False
        if not self._namespace_probe_allowed(column, method, count_mode, chart_scenario):
            return False
        return self.federated_resource_filter is None and not any(
            f.resource_type in {"service", "ingress"} for f in self.filter.filters.values()
        )

    def _empty_namespace_windows(
        self, column, tail, recent, first, upper, chart_scenario, method, count_mode, topk=None
    ) -> set[int]:
        log_probe = bool(chart_scenario and count_mode == "none")
        reason = self._namespace_probe_block_reason(column, method, count_mode, chart_scenario)
        if reason is None:
            reason = self._namespace_probe_data_block_reason(
                tail, recent, first, upper, topk, chart_scenario, count_mode
            )
        if reason is not None:
            if log_probe:
                logger.info(
                    "k8s namespace history probe bypassed bk_biz_id=%s cluster=%s scenario=%s method=%s reason=%s",
                    self.bk_biz_id,
                    self.bcs_cluster_id,
                    chart_scenario,
                    method,
                    reason,
                )
            return set()

        # 并集只包含短窗与首日实际返回的已知 namespace；首日即使达到或超过 TopK 被截断，
        # 未入榜的 namespace 也不在 known 中，仍会被探测到；已知 namespace 的重复点由 seen 去重。
        known = self._batch_namespaces(tail) | self._batch_namespaces(recent)  # has_more 两集合相等，取并集等价于原集合
        names = "|".join(escape_promql_regex(ns) for ns in sorted(known))
        # 与 tpl_prom_with_rate / nw_tpl_prom_with_rate 使用相同的原始选择器。
        filters = self.filter if chart_scenario == "performance" else self.pod_filters
        selector = f'{self.clean_metric_name(column)}{{{filters.filter_string()},namespace!~"^({names})$"}}'
        started = time.perf_counter()
        skip = empty_namespace_history_windows(self.bk_biz_id, selector, first, upper, tail.table_ids)
        elapsed_ms = (time.perf_counter() - started) * 1000
        if log_probe:
            total_days = len(range(upper, first, -K8S_HISTORY_WINDOW_SECONDS))
            logger.info(
                "k8s namespace history probe done bk_biz_id=%s cluster=%s scenario=%s method=%s "
                "known_ns=%s probe_ms=%.1f skip_days=%s remain_days=%s",
                self.bk_biz_id,
                self.bcs_cluster_id,
                chart_scenario,
                method,
                len(known),
                elapsed_ms,
                len(skip),
                total_days - len(skip),
            )
        return skip

    def _namespace_probe_data_block_reason(
        self, tail, recent, first, upper, topk, chart_scenario, count_mode
    ) -> str | None:
        chart_probe = bool(chart_scenario and count_mode == "none")
        if topk is None or not 0 < len(tail) < topk:
            return "tail_empty_or_truncated"
        if chart_probe:
            # 首屏短窗受调用方 len(series) < page_size 约束；首日允许达到或超过 topk，
            # 未入榜的 namespace 不在 known 中，仍会被探测覆盖。
            if not len(recent):
                return "recent_empty"
        elif not 0 < len(recent) < topk:
            return "recent_truncated_or_empty"
        if upper - first > 30 * K8S_HISTORY_WINDOW_SECONDS:
            return "span_too_large"
        if self.federated_resource_filter is not None:
            return "federated_filter"
        if any(f.resource_type in {"service", "ingress"} for f in self.filter.filters.values()):
            return "related_filter"
        if not (getattr(tail, "complete", False) and getattr(recent, "complete", False)):
            return "incomplete_batch"
        if not tail.table_ids or tail.table_ids != recent.table_ids:
            return "table_mismatch"

        tail_ns = self._batch_namespaces(tail)
        recent_ns = self._batch_namespaces(recent)
        if len(tail_ns) != len(tail) or len(recent_ns) != len(recent):
            return "ambiguous_dimensions"
        known = tail_ns | recent_ns
        if chart_probe:
            if not 0 < len(known) <= 20:
                return "too_many_namespaces"
            return None
        # has_more 保持原契约：两批 namespace 集合完全一致且不超过 20 个才探测。
        if not 0 < len(tail_ns) <= 20 or tail_ns != recent_ns:
            return "namespace_set_mismatch"
        return None

    @staticmethod
    def _batch_namespaces(batch) -> set[str]:
        return {
            line["dimensions"]["namespace"]
            for line in batch
            if line["dimensions"].keys() == {"namespace"}
            and isinstance(line["dimensions"]["namespace"], str)
            and line["dimensions"]["namespace"]
            and any(pt[0] is not None for pt in line["datapoints"])
        }

    def nw_tpl_prom_with_rate(self, metric_name, exclude="container_exclude"):
        metric_name = self.clean_metric_name(metric_name)
        if self.agg_interval:
            return f"""sum by (namespace) ({self.label_join_pod(exclude)}
            sum by (namespace, pod)
            ({self.agg_method}_over_time(
            rate({metric_name}{{{self.pod_filters.filter_string()}}}[1m]){self.subquery_range})))"""

        return f"""{self.agg_method} by (namespace) ({self.label_join_pod(exclude)}
                    sum by (namespace, pod)
                    (rate({metric_name}{{{self.pod_filters.filter_string()}}}[1m])))"""

    # TKE GPU
    @property
    def meta_prom_with_container_gpu_utilization(self):
        """容器实际使用的算力"""
        return self.tpl_prom_with_nothing("container_gpu_utilization")

    @property
    def meta_prom_with_container_gpu_memory_total(self):
        """容器实际使用的显存（原始数据为MB）"""
        return self.tpl_prom_with_nothing("container_gpu_memory_total")

    @property
    def meta_prom_with_container_core_utilization_percentage(self):
        """容器实际使用的算力占申请算力的百分比"""
        return self.tpl_prom_with_nothing("container_core_utilization_percentage")

    @property
    def meta_prom_with_container_mem_utilization_percentage(self):
        """容器实际使用的显存占申请显存的百分比"""
        return self.tpl_prom_with_nothing("container_mem_utilization_percentage")

    @property
    def meta_prom_with_container_request_gpu_memory(self):
        """容器申请的显存（原始数据为MB）"""
        return self.tpl_prom_with_nothing("container_request_gpu_memory")

    @property
    def meta_prom_with_container_request_gpu_utilization(self):
        """容器申请的算力"""
        return self.tpl_prom_with_nothing("container_request_gpu_utilization")

    # taiji GPU
    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_cpu_core_used(self):
        """太极 GPU 容器 CPU 使用核心"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_cpu_core_used")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_resource_request_cpu(self):
        """太极 GPU 容器 CPU 申请核心"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_resource_request_cpu")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_mem_usage_bytes(self):
        """太极 GPU 容器内存使用量"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_mem_usage_bytes")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_resource_request_mem(self):
        """太极 GPU 容器内存申请量"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_resource_request_mem")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_gpu_used(self):
        """太极 GPU 容器使用算力（卡数）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_gpu_used")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_resource_request_gpu(self):
        """太极 GPU 容器申请算力（卡数）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_resource_request_gpu")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_vgpu_gpu_mem_usage(self):
        """太极 GPU 容器使用显存（GB）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_vgpu_gpu_mem_usage")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_vgpu_gpu_mem_total(self):
        """太极 GPU 容器总显存（GB）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_vgpu_gpu_mem_total")

    def tpl_prom_with_rate(self, metric_name, exclude=""):
        # 网络场景下的网络指标，默认代了前缀，需要去掉
        if metric_name.startswith("nw_"):
            # namespace 层级统计流量， 需要制定container=POD, 因此不能使用container_exclude排除掉POD的container
            return self.nw_tpl_prom_with_rate(metric_name, exclude="container_exclude")

        if self.agg_interval:
            return (
                f"sum by (namespace) ({self.agg_method}_over_time(rate("
                f"{metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[1m]){self.subquery_range}))"
            )
        return f"{self.method} by (namespace) (rate({metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[1m]))"

    def tpl_prom_with_nothing(self, metric_name, exclude=""):
        """按内存排序的资源查询promql"""
        # GPU 指标叶子走双源:(原生 or dcgm 等价);非 GPU 指标原样返回(见 gpu_compat.gpu_or)
        leaf = gpu_or(metric_name, self.filter.filter_string(exclude=exclude))
        if self.agg_interval:
            return f"sum by (namespace) ({self.over_time_expr(leaf)})"
        return f"{self.method} by (namespace) ({leaf})"

    @property
    def meta_prom_with_container_cpu_cfs_throttled_ratio(self):
        if self.agg_interval:
            return (
                f"sum by (namespace) "
                f"({self.agg_method}_over_time((increase("
                f"container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[1m]) / increase("
                f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[1m])){self.subquery_range}))"
            )

        return (
            f"{self.method} by (namespace) "
            f"((increase(container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[1m]) / increase("
            f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[1m])))"
        )

    @classmethod
    def distinct(cls, objs):
        unique_ns_query_set = set()
        for ns in objs:
            row = tuple(ns[field] for field in NameSpace.columns)
            unique_ns_query_set.add(row)
        # 默认按照namespace(第三个字段)排序
        return NameSpaceQuerySet(
            [NameSpace(zip(NameSpace.columns, ns)) for ns in sorted(unique_ns_query_set, key=lambda x: x[2])]
        )


class K8sIngressMeta(K8sResourceMeta, NetworkWithRelation):
    resource_field = "ingress"
    resource_class = BCSIngress
    column_mapping = {"ingress": "name"}

    def tpl_prom_with_rate(self, metric_name, exclude=""):
        metric_name = self.clean_metric_name(metric_name)
        if self.agg_interval:
            return f"""sum by (ingress, namespace) ({self.label_join_ingress(exclude)}
            sum by (namespace, pod)
            ({self.agg_method}_over_time(
            rate({metric_name}{{{self.pod_filters.filter_string()}}}[1m]){self.subquery_range})))"""

        return f"""{self.agg_method} by (ingress, namespace) ({self.label_join_ingress(exclude)}
                    sum by (namespace, pod)
                    (rate({metric_name}{{{self.pod_filters.filter_string()}}}[1m])))"""


class K8sServiceMeta(K8sResourceMeta, NetworkWithRelation):
    resource_field = "service"
    resource_class = BCSService
    column_mapping = {"service": "name"}

    def tpl_prom_with_rate(self, metric_name, exclude=""):
        metric_name = self.clean_metric_name(metric_name)
        if self.agg_interval:
            return f"""sum by (namespace, service) ({self.label_join_service(exclude)}
            sum by (namespace, pod)
            ({self.agg_method}_over_time(
            rate({metric_name}{{{self.pod_filters.filter_string()}}}[1m]){self.subquery_range})))"""

        return f"""{self.agg_method} by (namespace, service) ({self.label_join_service(exclude)}
                    sum by (namespace, pod)
                    (rate({metric_name}{{{self.pod_filters.filter_string()}}}[1m])))"""


class K8sWorkloadMeta(K8sResourceMeta):
    # todo 支持多workload
    resource_field = "workload_name"
    resource_class = BCSWorkload
    column_mapping = {"workload_kind": "type", "workload_name": "name"}
    only_fields = ["type", "name", "namespace", "bk_biz_id", "bcs_cluster_id"]

    @property
    def resource_field_list(self):
        return ["workload_kind", self.resource_field]

    def tpl_prom_with_rate(self, metric_name, exclude=""):
        if self.agg_interval:
            return (
                f"sum by (workload_kind, workload_name, namespace) ({self.agg_method}_over_time(rate("
                f"{metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[1m]){self.subquery_range}))"
            )
        return (
            f"{self.method} by (workload_kind, workload_name, namespace) "
            f"(rate({metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[1m]))"
        )

    def tpl_prom_with_nothing(self, metric_name, exclude=""):
        if self.agg_interval:
            selector = f"{metric_name}{{{self.filter.filter_string(exclude=exclude)}}}"
            return f"sum by (workload_kind, workload_name, namespace) ({self.over_time_expr(selector)})"
        return (
            f"{self.method} by (workload_kind, workload_name, namespace) "
            f"({metric_name}{{{self.filter.filter_string(exclude=exclude)}}})"
        )

    @property
    def meta_prom_with_container_cpu_cfs_throttled_ratio(self):
        if self.agg_interval:
            return (
                f"sum by (workload_kind, workload_name, namespace) "
                f"({self.agg_method}_over_time((increase("
                f"container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[1m]) / increase("
                f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[1m])){self.subquery_range}))"
            )

        return (
            f"{self.method} by (workload_kind, workload_name, namespace) "
            f"((increase(container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[1m]) / increase("
            f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[1m])))"
        )

    @property
    def meta_prom_with_kube_pod_cpu_requests_ratio(self):
        promql = (
            self.meta_prom_with_container_cpu_usage_seconds_total
            + "/ "
            + self.meta_prom_with_kube_pod_container_resource_requests_cpu_cores
        )
        return promql

    @property
    def meta_prom_with_kube_pod_cpu_limits_ratio(self):
        promql = (
            self.meta_prom_with_container_cpu_usage_seconds_total
            + "/ "
            + f"""(sum by (workload_kind, workload_name, namespace)
    ((count by (workload_kind, workload_name, namespace, pod_name) (
        container_cpu_usage_seconds_total{{{self.filter.filter_string()}}}
    ) * 0 + 1) *
    on(pod_name, namespace)
    group_right(workload_kind, workload_name)
    sum by (pod_name, namespace) (
      {self.pod_limits_with_sidecar_expr(self.filter.filter_string(exclude="workload"), "cpu")}
    )))"""
        )
        return promql

    @property
    def meta_prom_with_kube_pod_container_resource_requests_cpu_cores(self):
        promql = f"""(sum by (workload_kind, workload_name, namespace)
    ((count by (workload_kind, workload_name, namespace, pod_name) (
        container_cpu_usage_seconds_total{{{self.filter.filter_string()}}}
    ) * 0 + 1) *
    on(pod_name, namespace)
    group_right(workload_kind, workload_name)
    sum by (pod_name, namespace) (
      kube_pod_container_resource_requests_cpu_cores{{{self.filter.filter_string(exclude="workload")}}}
    )))"""
        return promql

    @property
    def meta_prom_with_kube_pod_memory_requests_ratio(self):
        promql = (
            self.meta_prom_with_container_memory_working_set_bytes
            + "/ "
            + self.meta_prom_with_kube_pod_container_resource_requests_memory_bytes
        )
        return promql

    @property
    def meta_prom_with_kube_pod_memory_limits_ratio(self):
        promql = (
            self.meta_prom_with_container_memory_working_set_bytes
            + "/ "
            + f"""(sum by (workload_kind, workload_name, namespace)
    ((count by (workload_kind, workload_name, pod_name, namespace) (
        container_memory_working_set_bytes{{{self.filter.filter_string()}}}
    ) * 0 + 1) *
    on(pod_name, namespace)
    group_right(workload_kind, workload_name)
    sum by (pod_name, namespace) (
      {self.pod_limits_with_sidecar_expr(self.filter.filter_string(exclude="workload"), "memory")}
    )))"""
        )
        return promql

    @property
    def meta_prom_with_kube_pod_container_resource_requests_memory_bytes(self):
        promql = f"""(sum by (workload_kind, workload_name, namespace)
    ((count by (workload_kind, workload_name, pod_name, namespace) (
        container_memory_working_set_bytes{{{self.filter.filter_string()}}}
    ) * 0 + 1) *
    on(pod_name, namespace)
    group_right(workload_kind, workload_name)
    sum by (pod_name, namespace) (
      kube_pod_container_resource_requests_memory_bytes{{{self.filter.filter_string(exclude="workload")}}}
    )))"""
        return promql

    # TKE GPU
    @property
    def meta_prom_with_container_gpu_utilization(self):
        """容器实际使用的算力"""
        return self.gpu_prom_with_workload_relation(
            "container_gpu_utilization", "workload_kind, workload_name, namespace"
        )

    @property
    def meta_prom_with_container_gpu_memory_total(self):
        """容器实际使用的显存（原始数据为MB）"""
        return self.gpu_prom_with_workload_relation(
            "container_gpu_memory_total", "workload_kind, workload_name, namespace"
        )

    @property
    def meta_prom_with_container_core_utilization_percentage(self):
        """容器实际使用的算力占申请算力的百分比"""
        return self.gpu_prom_with_workload_relation(
            "container_core_utilization_percentage", "workload_kind, workload_name, namespace"
        )

    @property
    def meta_prom_with_container_mem_utilization_percentage(self):
        """容器实际使用的显存占申请显存的百分比"""
        return self.gpu_prom_with_workload_relation(
            "container_mem_utilization_percentage", "workload_kind, workload_name, namespace"
        )

    @property
    def meta_prom_with_container_request_gpu_memory(self):
        """容器申请的显存（原始数据为MB）"""
        return self.gpu_prom_with_workload_relation(
            "container_request_gpu_memory", "workload_kind, workload_name, namespace"
        )

    @property
    def meta_prom_with_container_request_gpu_utilization(self):
        """容器申请的算力"""
        return self.gpu_prom_with_workload_relation(
            "container_request_gpu_utilization", "workload_kind, workload_name, namespace"
        )

    # taiji GPU
    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_cpu_core_used(self):
        """太极 GPU 容器 CPU 使用核心"""
        promql = f"""(sum by (workload_kind, workload_name, namespace)
    ((count by (workload_kind, workload_name, namespace, pod_name) (
        container_cpu_usage_seconds_total{{{self.filter.filter_string()}}}
    ) * 0 + 1) *
    on(pod_name, namespace)
    group_right(workload_kind, workload_name)
    sum by (pod_name, namespace) (
      bcs_taiji_gpu:k8s_container_bs_cpu_core_used{{{self.filter.filter_string(exclude="workload")}}}
    )))"""
        return promql
        # return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_cpu_core_used")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_resource_request_cpu(self):
        """太极 GPU 容器 CPU 申请核心"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_resource_request_cpu")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_mem_usage_bytes(self):
        """太极 GPU 容器内存使用量"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_mem_usage_bytes")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_resource_request_mem(self):
        """太极 GPU 容器内存申请量"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_resource_request_mem")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_gpu_used(self):
        """太极 GPU 容器使用算力（卡数）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_gpu_used")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_resource_request_gpu(self):
        """太极 GPU 容器申请算力（卡数）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_resource_request_gpu")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_vgpu_gpu_mem_usage(self):
        """太极 GPU 容器使用显存（GB）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_vgpu_gpu_mem_usage")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_vgpu_gpu_mem_total(self):
        """太极 GPU 容器总显存（GB）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_vgpu_gpu_mem_total")

    @classmethod
    def distinct(cls, queryset):
        query_set = (
            queryset.values("type", "name")
            .order_by("name")
            .annotate(
                distinct_name=Max("id"),
                workload=Concat(F("type"), Value(":"), F("name")),
            )
            .values("workload")
        )
        return query_set


class K8sContainerMeta(K8sResourceMeta):
    resource_field = "container_name"
    resource_class = BCSContainer
    column_mapping = {"workload_kind": "workload_type", "container_name": "name"}
    only_fields = ["name", "namespace", "pod_name", "workload_type", "workload_name", "bk_biz_id", "bcs_cluster_id"]

    @property
    def resource_field_list(self):
        return ["pod_name", self.resource_field]

    @classmethod
    def distinct(cls, queryset):
        query_set = (
            queryset.values("name")
            .order_by("name")
            .annotate(distinct_name=Max("id"))
            .annotate(container=F("name"))
            .values("container")
        )
        return query_set

    def tpl_prom_with_rate(self, metric_name, exclude=""):
        if self.agg_interval:
            return (
                f"sum by (workload_kind, workload_name, namespace, container_name, pod_name) "
                f"({self.agg_method}_over_time"
                f"(rate({metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[1m]){self.subquery_range}))"
            )
        return (
            f"{self.method} by (workload_kind, workload_name, namespace, container_name, pod_name) "
            f"(rate({metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[1m]))"
        )

    def tpl_prom_with_nothing(self, metric_name, exclude=""):
        if self.agg_interval:
            selector = f"{metric_name}{{{self.filter.filter_string(exclude=exclude)}}}"
            return (
                f"sum by (workload_kind, workload_name, namespace, container_name, pod_name) "
                f"({self.over_time_expr(selector)})"
            )
        """按内存排序的资源查询promql"""
        return (
            f"{self.method} by (workload_kind, workload_name, namespace, container_name, pod_name)"
            f" ({metric_name}{{{self.filter.filter_string(exclude=exclude)}}})"
        )

    @property
    def meta_prom_with_container_cpu_cfs_throttled_ratio(self):
        if self.agg_interval:
            return (
                f"sum by (workload_kind, workload_name, namespace, pod_name, container_name) "
                f"({self.agg_method}_over_time((increase("
                f"container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[1m]) / increase("
                f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[1m])){self.subquery_range}))"
            )

        return (
            f"{self.method} by (workload_kind, workload_name, namespace, pod_name, container_name) "
            f"((increase(container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[1m]) / increase("
            f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[1m])))"
        )

    @property
    def meta_prom_with_kube_pod_cpu_requests_ratio(self):
        promql = (
            self.meta_prom_with_container_cpu_usage_seconds_total
            + "/ "
            + self.meta_prom_with_kube_pod_container_resource_requests_cpu_cores
        )
        return promql

    @property
    def meta_prom_with_kube_pod_cpu_limits_ratio(self):
        promql = (
            self.meta_prom_with_container_cpu_usage_seconds_total
            + "/ "
            + f"""(sum by (workload_kind, workload_name, namespace, pod_name, container_name)
    ((count by (workload_kind, workload_name, pod_name, namespace, container_name) (
        container_cpu_usage_seconds_total{{{self.filter.filter_string()}}}
    ) * 0 + 1) *
    on(pod_name, namespace, container_name)
    group_right(workload_kind, workload_name)
    sum by (pod_name, namespace, container_name) (
      {self.pod_limits_with_sidecar_expr(self.filter.filter_string(exclude="workload"), "cpu")}
    )))"""
        )
        return promql

    @property
    def meta_prom_with_kube_pod_container_resource_requests_cpu_cores(self):
        promql = f"""(sum by (workload_kind, workload_name, namespace, pod_name, container_name)
    ((count by (workload_kind, workload_name, pod_name, namespace, container_name) (
        container_cpu_usage_seconds_total{{{self.filter.filter_string()}}}
    ) * 0 + 1) *
    on(pod_name, namespace, container_name)
    group_right(workload_kind, workload_name)
    sum by (pod_name, namespace, container_name) (
      kube_pod_container_resource_requests_cpu_cores{{{self.filter.filter_string(exclude="workload")}}}
    )))"""
        return promql

    @property
    def meta_prom_with_kube_pod_memory_requests_ratio(self):
        promql = (
            self.meta_prom_with_container_memory_working_set_bytes
            + "/ "
            + self.meta_prom_with_kube_pod_container_resource_requests_memory_bytes
        )
        return promql

    @property
    def meta_prom_with_kube_pod_memory_limits_ratio(self):
        promql = (
            self.meta_prom_with_container_memory_working_set_bytes
            + "/ "
            + f"""(sum by (workload_kind, workload_name, namespace, pod_name, container_name)
    ((count by (workload_kind, workload_name, pod_name, namespace, container_name) (
        container_memory_working_set_bytes{{{self.filter.filter_string()}}}
    ) * 0 + 1) *
    on(pod_name, namespace, container_name)
    group_right(workload_kind, workload_name)
    sum by (pod_name, namespace, container_name) (
      {self.pod_limits_with_sidecar_expr(self.filter.filter_string(exclude="workload"), "memory")}
    )))"""
        )
        return promql

    @property
    def meta_prom_with_kube_pod_container_resource_requests_memory_bytes(self):
        promql = f"""(sum by (workload_kind, workload_name, namespace, pod_name, container_name)
    ((count by (workload_kind, workload_name, pod_name, namespace, container_name) (
        container_memory_working_set_bytes{{{self.filter.filter_string()}}}
    ) * 0 + 1) *
    on(pod_name, namespace, container_name)
    group_right(workload_kind, workload_name)
    sum by (pod_name, namespace, container_name) (
      kube_pod_container_resource_requests_memory_bytes{{{self.filter.filter_string(exclude="workload")}}}
    )))"""

        return promql

    # TKE GPU
    @property
    def meta_prom_with_container_gpu_utilization(self):
        """容器实际使用的算力"""
        return self.gpu_prom_with_workload_relation(
            "container_gpu_utilization",
            "workload_kind, workload_name, namespace, pod_name, container_name",
            include_container=True,
        )

    @property
    def meta_prom_with_container_gpu_memory_total(self):
        """容器实际使用的显存（原始数据为MB）"""
        return self.gpu_prom_with_workload_relation(
            "container_gpu_memory_total",
            "workload_kind, workload_name, namespace, pod_name, container_name",
            include_container=True,
        )

    @property
    def meta_prom_with_container_core_utilization_percentage(self):
        """容器实际使用的算力占申请算力的百分比"""
        return self.gpu_prom_with_workload_relation(
            "container_core_utilization_percentage",
            "workload_kind, workload_name, namespace, pod_name, container_name",
            include_container=True,
        )

    @property
    def meta_prom_with_container_mem_utilization_percentage(self):
        """容器实际使用的显存占申请显存的百分比"""
        return self.gpu_prom_with_workload_relation(
            "container_mem_utilization_percentage",
            "workload_kind, workload_name, namespace, pod_name, container_name",
            include_container=True,
        )

    @property
    def meta_prom_with_container_request_gpu_memory(self):
        """容器申请的显存（原始数据为MB）"""
        return self.gpu_prom_with_workload_relation(
            "container_request_gpu_memory",
            "workload_kind, workload_name, namespace, pod_name, container_name",
            include_container=True,
        )

    @property
    def meta_prom_with_container_request_gpu_utilization(self):
        """容器申请的算力"""
        return self.gpu_prom_with_workload_relation(
            "container_request_gpu_utilization",
            "workload_kind, workload_name, namespace, pod_name, container_name",
            include_container=True,
        )

    # taiji GPU
    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_cpu_core_used(self):
        """太极 GPU 容器 CPU 使用核心"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_cpu_core_used")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_resource_request_cpu(self):
        """太极 GPU 容器 CPU 申请核心"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_resource_request_cpu")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_mem_usage_bytes(self):
        """太极 GPU 容器内存使用量"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_mem_usage_bytes")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_bs_resource_request_mem(self):
        """太极 GPU 容器内存申请量"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_bs_resource_request_mem")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_gpu_used(self):
        """太极 GPU 容器使用算力（卡数）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_gpu_used")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_resource_request_gpu(self):
        """太极 GPU 容器申请算力（卡数）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_resource_request_gpu")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_vgpu_gpu_mem_usage(self):
        """太极 GPU 容器使用显存（GB）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_vgpu_gpu_mem_usage")

    @property
    def meta_prom_with_bcs_taiji_gpu_k8s_container_vgpu_gpu_mem_total(self):
        """太极 GPU 容器总显存（GB）"""
        return self.tpl_prom_with_nothing("bcs_taiji_gpu:k8s_container_vgpu_gpu_mem_total")


def load_resource_meta(resource_type: str, bk_biz_id: int, bcs_cluster_id: str) -> K8sResourceMeta | None:
    resource_meta_map = {
        "node": K8sNodeMeta,
        "container": K8sContainerMeta,
        "container_name": K8sContainerMeta,
        "pod": K8sPodMeta,
        "pod_name": K8sPodMeta,
        "workload": K8sWorkloadMeta,
        "namespace": K8sNamespaceMeta,
        "ingress": K8sIngressMeta,
        "service": K8sServiceMeta,
        "cluster": K8sClusterMeta,
    }
    if resource_type not in resource_meta_map:
        return None
    meta_class = resource_meta_map[resource_type]
    return meta_class(bk_biz_id, bcs_cluster_id)

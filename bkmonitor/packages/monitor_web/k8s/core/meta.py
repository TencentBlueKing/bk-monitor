"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from contextlib import contextmanager
from typing import Any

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
from monitor_web.k8s.core.filters import load_resource_filter
from monitor_web.k8s.core.gpu_compat import gpu_or
from monitor_web.k8s.core.pod_memory import POD_MEMORY_METRICS, pod_memory_usage
from monitor_web.k8s.core.promql_query import (
    K8S_BASE_STEP_SECONDS,
    format_promql_duration,
    get_k8s_adaptive_step,
    get_k8s_short_window,
    is_k8s_list_query_optimize_enabled,
    query_k8s_promql_legacy,
    query_k8s_promql_series,
)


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
    agg_step = ""
    rate_window = "1m"
    use_legacy_promql = True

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
        self.agg_step = ""
        self.rate_window = "1m"
        self.use_legacy_promql = True
        self.set_agg_method()

    @property
    def bcs_cluster_id_filter(self):
        for f_uid, f_obj in self.filter.filters.items():
            if f_uid.startswith("bcs_cluster_id"):
                filter_string = f"bcs_cluster_id={f_obj.filter_string().split('=')[1]}"
                return filter_string
        return ""

    def set_agg_interval(self, start_time, end_time, *, step: int | None = None):
        """设置聚合查询的间隔与子查询步长/rate窗口。"""
        if self.use_legacy_promql:
            # 与基线模板逐字兼容：不输出显式子查询步长，速率窗口固定 1m
            self.agg_step = ""
            self.rate_window = "1m"
            if self.method == "count":
                self.agg_interval = ""
            elif self.method == "sum":
                self.agg_interval = hms_string(K8S_BASE_STEP_SECONDS, upper=True)
            else:
                self.agg_interval = hms_string(end_time - start_time, upper=True)
            return

        if self.method == "count":
            # count表示数量 不用时间聚合；仍记录步长以供固定窗口子查询（如 node_gpu_anomaly_count）显式指定步长
            step_seconds = step if step is not None else get_k8s_adaptive_step(start_time, end_time)
            step_str = format_promql_duration(step_seconds)
            self.agg_interval = ""
            self.agg_step = step_str
            # rate/increase 窗口与求值步长对齐，避免长窗口只在网格点采样 1m 导致漏采
            self.rate_window = step_str
            return

        if self.method == "sum":
            # 默认sum表示当前最新值 sum ( last_over_time )
            step_seconds = step if step is not None else K8S_BASE_STEP_SECONDS
            duration = format_promql_duration(step_seconds)
            self.agg_interval = duration
            self.agg_step = duration
            # rate/increase 窗口与桶步长对齐：短窗 step=60s 仍为 1m，回退放大步长时覆盖整个桶
            self.rate_window = duration
            return

        # 其余方法表示时间范围内的聚合 avg_over_time / max_over_time / min_over_time
        time_passed = max(int(end_time) - int(start_time), K8S_BASE_STEP_SECONDS)
        step_seconds = step if step is not None else get_k8s_adaptive_step(start_time, end_time)
        step_seconds = min(step_seconds, time_passed)
        step_str = format_promql_duration(step_seconds)
        self.agg_interval = hms_string(time_passed, upper=True)
        self.agg_step = step_str
        # 内层 rate/increase 窗口与子查询步长对齐，避免只采样每个网格点前的 1m 窗口
        self.rate_window = step_str

    def set_agg_method(self, method="sum"):
        self.method = method
        if method == "count":
            # 重置interval
            self.set_agg_interval(0, 1)

    @contextmanager
    def _fixed_agg(self, method: str, agg_interval: str = "", rate_window: str = "1m"):
        """临时覆盖聚合状态并在退出时还原，防止硬编码聚合属性污染后续两阶段查询状态。"""
        prev_method = self.method
        prev_agg_interval = self.agg_interval
        prev_agg_step = self.agg_step
        prev_rate_window = self.rate_window
        try:
            self.method = method
            self.agg_interval = agg_interval
            self.rate_window = rate_window
            yield
        finally:
            self.method = prev_method
            self.agg_interval = prev_agg_interval
            self.agg_step = prev_agg_step
            self.rate_window = prev_rate_window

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

    @staticmethod
    def _classify_promql_series(
        series: list[dict[str, Any]],
        page_size: int,
    ) -> tuple[
        list[tuple[float | int, dict[str, Any]]],
        list[tuple[float | int, int, dict[str, Any]]],
        list[tuple[float | int, dict[str, Any]]],
    ]:
        # 找到有值数据点的最大时间戳。
        latest_point_time: int | None = max(
            (point[1] for line in series for point in line.get("datapoints") or [] if point[0] is not None),
            default=None,
        )
        if latest_point_time is None:
            # 如果所有数据点都是 None，使用最后一个数据点的时间戳作为 latest_point_time。
            latest_point_time = next((line["datapoints"][-1][1] for line in series if line.get("datapoints")), None)

        include_empty_series: bool = len(series) <= page_size
        empty_value_lines: list[tuple[float | int, dict[str, Any]]] = []
        current_value_lines: list[tuple[float | int, dict[str, Any]]] = []
        historical_value_lines: list[tuple[float | int, int, dict[str, Any]]] = []
        for line in series:
            if not line.get("datapoints"):
                # 如果 datapoints 为空，跳过或使用负无穷
                if include_empty_series:
                    empty_value_lines.append((float("-inf"), line))
                continue

            # 获取最后一个非空数据点
            last_non_null_point: tuple[float | int, int] | None = next(
                (point for point in reversed(line["datapoints"]) if point[0] is not None), None
            )
            last_non_null_value, last_non_null_time = last_non_null_point or (None, None)

            if latest_point_time is not None and last_non_null_time == latest_point_time:
                # 有数据的时序。
                current_value_lines.append((last_non_null_value, line))
            elif last_non_null_value is not None:
                # 历史有数据的时序。
                historical_value_lines.append((last_non_null_value, last_non_null_time or 0, line))
            else:
                # 没有任何有效值，只有候选数不超过 page_size 时才保留，沿用原有低优先级语义。
                if include_empty_series:
                    empty_value_lines.append((float("-inf"), line))
        return current_value_lines, historical_value_lines, empty_value_lines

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
                resource_name = self.get_resource_name(line)
            except KeyError:
                # 如果没有维度字段，则当做无效数据
                continue

            if resource_name not in resource_ids:
                resource_obj = self.resource_class()
                obj_list.append(self.clean_resource_obj(resource_obj, line))
                resource_ids.add(resource_name)
        return obj_list, resource_ids

    def _series_to_resource_objs(
        self,
        series: list[dict[str, Any]],
        *,
        order_by: str,
        page_size: int,
    ) -> list[Any]:
        current_value_lines, historical_value_lines, empty_value_lines = self._classify_promql_series(series, page_size)
        if order_by:
            reverse = order_by.startswith("-")
            current_value_lines.sort(key=lambda x: x[0], reverse=reverse)
            historical_value_lines.sort(key=lambda x: (x[0], x[1]), reverse=reverse)
        lines: list[tuple[float | int, dict[str, Any]]] = (
            current_value_lines
            + [(sort_value, line) for sort_value, _, line in historical_value_lines]
            + empty_value_lines
        )
        obj_list, _ = self._lines_to_resource_objs(lines)
        return obj_list

    def get_from_promql(self, start_time, end_time, order_by="", page_size=20, method="sum"):
        """
        数据获取来源
        """
        optimize_enabled = is_k8s_list_query_optimize_enabled(self.bk_biz_id)
        prev_legacy = getattr(self, "use_legacy_promql", True)
        self.use_legacy_promql = not optimize_enabled
        self.set_agg_method(method)
        try:
            if not optimize_enabled:
                self.set_agg_interval(start_time, end_time, step=K8S_BASE_STEP_SECONDS)
                series = query_k8s_promql_legacy(
                    bk_biz_id=self.bk_biz_id,
                    promql=self.meta_prom_by_sort(order_by=order_by, page_size=page_size),
                    start_time=start_time,
                    end_time=end_time,
                    interval=K8S_BASE_STEP_SECONDS,
                )
                return self._series_to_resource_objs(series, order_by=order_by, page_size=page_size)

            if method in {"avg", "max", "min"}:
                adaptive_step = get_k8s_adaptive_step(start_time, end_time)
                self.set_agg_interval(start_time, end_time, step=adaptive_step)
                series = query_k8s_promql_series(
                    bk_biz_id=self.bk_biz_id,
                    promql=self.meta_prom_by_sort(order_by=order_by, page_size=page_size),
                    start_time=start_time,
                    end_time=end_time,
                    step=adaptive_step,
                    instant=True,
                )
                return self._series_to_resource_objs(series, order_by=order_by, page_size=page_size)

            # sum / count：优先查短尾窗（覆盖采集抖动），有效当前活跃资源已满足 page_size 时直接返回；
            # 仅在不足 page_size 且总时间窗大于短尾窗时，按自适应步长回退查全窗口补充历史资源。
            short_start, short_end = get_k8s_short_window(start_time, end_time)
            self.set_agg_interval(short_start, short_end, step=K8S_BASE_STEP_SECONDS)
            short_series = query_k8s_promql_series(
                bk_biz_id=self.bk_biz_id,
                promql=self.meta_prom_by_sort(order_by=order_by, page_size=page_size),
                start_time=short_start,
                end_time=short_end,
                step=K8S_BASE_STEP_SECONDS,
                instant=False,
            )
            short_current, short_historical, short_empty = self._classify_promql_series(short_series, page_size)
            if order_by:
                reverse = order_by.startswith("-")
                short_current.sort(key=lambda x: x[0], reverse=reverse)
                short_historical.sort(key=lambda x: (x[0], x[1]), reverse=reverse)

            current_objs, seen_resource_ids = self._lines_to_resource_objs(short_current)
            if len(current_objs) >= page_size or short_start <= start_time:
                remaining_lines = [(sort_value, line) for sort_value, _, line in short_historical] + short_empty
                extra_objs, _ = self._lines_to_resource_objs(remaining_lines, seen_resource_ids=seen_resource_ids)
                return current_objs + extra_objs

            adaptive_step = get_k8s_adaptive_step(start_time, end_time)
            # 阶段 2 前显式重置聚合方法，与 _fixed_agg 构成双保险
            self.set_agg_method(method)
            self.set_agg_interval(start_time, end_time, step=adaptive_step)
            fallback_series = query_k8s_promql_series(
                bk_biz_id=self.bk_biz_id,
                promql=self.meta_prom_by_sort(order_by=order_by, page_size=page_size),
                start_time=start_time,
                end_time=end_time,
                step=adaptive_step,
                instant=False,
            )
            fb_current, fb_historical, fb_empty = self._classify_promql_series(fallback_series, page_size)
            # 阶段 1 已精确识别 current_objs；阶段 2 返回的所有序列（含宽桶末点命中的 fb_current）
            # 一律归入历史候选池，保留各自真实最后有效时间戳与 short_historical 统一排序去重，
            # 避免停报不足 1 个自适应步长的资源挤到刚停报数分钟的资源之前。
            fb_current_as_historical = [
                (
                    sort_value,
                    next((pt[1] for pt in reversed(line.get("datapoints") or []) if pt[0] is not None), 0),
                    line,
                )
                for sort_value, line in fb_current
            ]
            merged_historical = short_historical + fb_current_as_historical + fb_historical
            if order_by:
                reverse = order_by.startswith("-")
                merged_historical.sort(key=lambda x: (x[0], x[1]), reverse=reverse)

            merged_remaining = (
                [(sort_value, line) for sort_value, _, line in merged_historical] + short_empty + fb_empty
            )
            extra_objs, _ = self._lines_to_resource_objs(merged_remaining, seen_resource_ids=seen_resource_ids)
            return current_objs + extra_objs
        finally:
            self.set_agg_method()
            self.agg_interval = ""
            self.agg_step = ""
            self.rate_window = "1m"
            self.use_legacy_promql = prev_legacy

    def get_resource_name(self, series):
        meta_field_list = [series["dimensions"][field] for field in self.resource_field_list]
        resource_name = ":".join(meta_field_list)
        if self.federated_resource_filter is not None and self.resource_field in {
            "pod_name",
            "container_name",
            "workload_name",
            "service",
            "ingress",
        }:
            return f"{series['dimensions']['namespace']}|{resource_name}"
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

        meta_prom_func = f"meta_prom_with_{order_field}"
        if hasattr(self, meta_prom_func):
            if order_by.startswith("-"):
                # desc
                return f"topk({page_size}, {getattr(self, meta_prom_func)})"
            else:
                return f"topk({page_size}, {getattr(self, meta_prom_func)} * -1) * -1"
        raise NotImplementedError(f"metric: {order_field} not supported")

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
        """显式步长子查询区间，例如 [7d:1h] 或 [1m:1m]。"""
        if self.use_legacy_promql:
            return f"[{self.agg_interval}:]"
        step = self.agg_step or "1m"
        return f"[{self.agg_interval}:{step}]"

    def over_time_expr(self, expr: str, *, is_selector: bool = False) -> str:
        """按表达式形态生成 *_over_time 片段。

        裸 vector selector（如 metric{...}）使用 range vector `[agg_interval]`，避免无意义的子查询；
        复合表达式（如 gpu_or 的 `(a or b)`、pod_memory_usage、rate(...)）使用显式步长子查询 `[agg_interval:agg_step]`。
        旧模板模式下保持基线子查询 `[agg_interval:]`。
        """
        if self.use_legacy_promql:
            return f"{self.agg_method}_over_time({expr}[{self.agg_interval}:])"
        if is_selector:
            return f"{self.agg_method}_over_time({expr}[{self.agg_interval}])"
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
            ({self.agg_method}_over_time(rate({metric_name}{{{self.pod_filters.filter_string()}}}[{self.rate_window}]){self.subquery_range}))),
            "pod_name", "$1", "pod", "(.*)")"""

        return f"""label_replace({self.agg_method} by (namespace, pod) ({self.label_join_pod(exclude)}
                    sum by (namespace, pod)
                    (rate({metric_name}{{{self.pod_filters.filter_string()}}}[{self.rate_window}]))),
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
                f"{metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[{self.rate_window}]){self.subquery_range}))"
            )
        return (
            f"{self.method} by (workload_kind, workload_name, namespace, pod_name) "
            f"(rate({metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[{self.rate_window}]))"
        )

    def tpl_prom_with_nothing(self, metric_name, exclude=""):
        if metric_name in POD_MEMORY_METRICS and self.method != "count":
            # Select the instantaneous Pod total before computing time statistics.
            usage = (
                "sum by (workload_kind, workload_name, namespace, pod_name) "
                f"({self.pod_memory_usage(metric_name, exclude)})"
            )
            if self.agg_interval:
                return self.over_time_expr(f"({usage})", is_selector=False)
            return usage
        if self.agg_interval:
            selector = f"{metric_name}{{{self.filter.filter_string(exclude=exclude)}}}"
            return (
                f"sum by (workload_kind, workload_name, namespace, pod_name) "
                f"({self.over_time_expr(selector, is_selector=True)})"
            )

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
                f"container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}]) / increase("
                f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}])){self.subquery_range}))"
            )

        return (
            f"{self.method} by (workload_kind, workload_name, namespace, pod_name) "
            f"((increase(container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}]) / increase("
            f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}])))"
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
            subquery_range = "[1m:]" if self.use_legacy_promql else "[1m:1m]"
            return (
                "sum by (bcs_cluster_id)(sum by (bcs_cluster_id,pod) "
                f"({self.agg_method}_over_time({self.pod_requests_with_sidecar_expr(filter_string)}{subquery_range}))"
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
            subquery_range = "[1m:]" if self.use_legacy_promql else "[1m:1m]"
            return (
                "sum by (bcs_cluster_id)(sum by (bcs_cluster_id,pod) "
                f"({self.agg_method}_over_time({self.pod_requests_with_sidecar_expr(filter_string)}{subquery_range}))"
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
        # max_over_time 用子查询 [1d:];ECC 半暂维持原生(dcgm ECC 默认禁用,任务 #4)。
        gpu_count_leaf = gpu_or("gpu_count", filter_string)
        # 掉卡基线固定分辨率：旧模板保持 [1d:]；优化模板用 5m，避免跟随自适应步长变粗漏采短时掉卡
        baseline_range = "[1d:]" if self.use_legacy_promql else "[1d:5m]"
        baseline = f"max by (bcs_cluster_id, node) (max_over_time({gpu_count_leaf}{baseline_range}))"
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
            return f"sum by (bcs_cluster_id) ({self.over_time_expr(leaf, is_selector=not leaf.startswith('('))})"
        return f"{self.method} by (bcs_cluster_id) ({leaf})"

    def tpl_prom_with_rate(self, metric_name, exclude="", filter_string=""):
        if not filter_string:
            filter_string = self.filter.filter_string(exclude=exclude)
        if self.agg_interval:
            return (
                f"sum by (bcs_cluster_id) "
                f"({self.agg_method}_over_time(rate("
                f"{metric_name}{{{filter_string}}}[{self.rate_window}]){self.subquery_range}))"
            )
        return f"{self.method} by (bcs_cluster_id) (rate({metric_name}{{{filter_string}}}[{self.rate_window}]))"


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
            subquery_range = "[1m:]" if self.use_legacy_promql else "[1m:1m]"
            return (
                "sum by (node)(sum by (node,pod) "
                f"({self.agg_method}_over_time({self.pod_requests_with_sidecar_expr(filter_string)}{subquery_range}))"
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
            subquery_range = "[1m:]" if self.use_legacy_promql else "[1m:1m]"
            return (
                "sum by (node)(sum by (node,pod) "
                f"({self.agg_method}_over_time({self.pod_requests_with_sidecar_expr(filter_string)}{subquery_range}))"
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
        # 因合成是复合表达式,max_over_time 用子查询 [1d:] 而非裸 [1d]。ECC 半暂维持原生(dcgm DCGM_FI_DEV_ECC_*
        # 默认 counters CSV 注释禁用,见任务 #4);dcgm-only 集群 ECC 半为空 -> baseline*0 = 0,掉卡半仍生效。
        gpu_count_leaf = gpu_or("gpu_count", filter_string)
        # 掉卡基线固定分辨率：旧模板保持 [1d:]；优化模板用 5m，避免跟随自适应步长变粗漏采短时掉卡
        baseline_range = "[1d:]" if self.use_legacy_promql else "[1d:5m]"
        baseline = f"max by (node) (max_over_time({gpu_count_leaf}{baseline_range}))"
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
            return f"sum by (node) ({self.over_time_expr(leaf, is_selector=not leaf.startswith('('))})"
        return f"{self.method} by (node) ({leaf})"

    def tpl_prom_with_rate(self, metric_name, exclude="", filter_string=""):
        if not filter_string:
            filter_string = self.filter.filter_string(exclude=exclude)
        if self.agg_interval:
            return (
                f"sum by (node) "
                f"({self.agg_method}_over_time(rate("
                f"{metric_name}{{{filter_string}}}[{self.rate_window}]){self.subquery_range}))"
            )
        return f"{self.method} by (node) (rate({metric_name}{{{filter_string}}}[{self.rate_window}]))"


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

    def nw_tpl_prom_with_rate(self, metric_name, exclude="container_exclude"):
        metric_name = self.clean_metric_name(metric_name)
        if self.agg_interval:
            return f"""sum by (namespace) ({self.label_join_pod(exclude)}
            sum by (namespace, pod)
            ({self.agg_method}_over_time(
            rate({metric_name}{{{self.pod_filters.filter_string()}}}[{self.rate_window}]){self.subquery_range})))"""

        return f"""{self.agg_method} by (namespace) ({self.label_join_pod(exclude)}
                    sum by (namespace, pod)
                    (rate({metric_name}{{{self.pod_filters.filter_string()}}}[{self.rate_window}])))"""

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
                f"{metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[{self.rate_window}]){self.subquery_range}))"
            )
        return f"{self.method} by (namespace) (rate({metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[{self.rate_window}]))"

    def tpl_prom_with_nothing(self, metric_name, exclude=""):
        """按内存排序的资源查询promql"""
        # GPU 指标叶子走双源:(原生 or dcgm 等价);非 GPU 指标原样返回(见 gpu_compat.gpu_or)
        leaf = gpu_or(metric_name, self.filter.filter_string(exclude=exclude))
        if self.agg_interval:
            return f"sum by (namespace) ({self.over_time_expr(leaf, is_selector=not leaf.startswith('('))})"
        return f"{self.method} by (namespace) ({leaf})"

    @property
    def meta_prom_with_container_cpu_cfs_throttled_ratio(self):
        if self.agg_interval:
            return (
                f"sum by (namespace) "
                f"({self.agg_method}_over_time((increase("
                f"container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}]) / increase("
                f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}])){self.subquery_range}))"
            )

        return (
            f"{self.method} by (namespace) "
            f"((increase(container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}]) / increase("
            f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}])))"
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
            rate({metric_name}{{{self.pod_filters.filter_string()}}}[{self.rate_window}]){self.subquery_range})))"""

        return f"""{self.agg_method} by (ingress, namespace) ({self.label_join_ingress(exclude)}
                    sum by (namespace, pod)
                    (rate({metric_name}{{{self.pod_filters.filter_string()}}}[{self.rate_window}])))"""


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
            rate({metric_name}{{{self.pod_filters.filter_string()}}}[{self.rate_window}]){self.subquery_range})))"""

        return f"""{self.agg_method} by (namespace, service) ({self.label_join_service(exclude)}
                    sum by (namespace, pod)
                    (rate({metric_name}{{{self.pod_filters.filter_string()}}}[{self.rate_window}])))"""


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
                f"{metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[{self.rate_window}]){self.subquery_range}))"
            )
        return (
            f"{self.method} by (workload_kind, workload_name, namespace) "
            f"(rate({metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[{self.rate_window}]))"
        )

    def tpl_prom_with_nothing(self, metric_name, exclude=""):
        if self.agg_interval:
            selector = f"{metric_name}{{{self.filter.filter_string(exclude=exclude)}}}"
            return (
                f"sum by (workload_kind, workload_name, namespace) ({self.over_time_expr(selector, is_selector=True)})"
            )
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
                f"container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}]) / increase("
                f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}])){self.subquery_range}))"
            )

        return (
            f"{self.method} by (workload_kind, workload_name, namespace) "
            f"((increase(container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}]) / increase("
            f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}])))"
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
                f"(rate({metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[{self.rate_window}]){self.subquery_range}))"
            )
        return (
            f"{self.method} by (workload_kind, workload_name, namespace, container_name, pod_name) "
            f"(rate({metric_name}{{{self.filter.filter_string(exclude=exclude)}}}[{self.rate_window}]))"
        )

    def tpl_prom_with_nothing(self, metric_name, exclude=""):
        if self.agg_interval:
            selector = f"{metric_name}{{{self.filter.filter_string(exclude=exclude)}}}"
            if self.use_legacy_promql:
                return (
                    f"sum by (workload_kind, workload_name, namespace, container_name, pod_name) "
                    f"({self.agg_method}_over_time"
                    f" ({selector}[{self.agg_interval}:]))"
                )
            return (
                f"sum by (workload_kind, workload_name, namespace, container_name, pod_name) "
                f"({self.over_time_expr(selector, is_selector=True)})"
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
                f"container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}]) / increase("
                f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}])){self.subquery_range}))"
            )

        return (
            f"{self.method} by (workload_kind, workload_name, namespace, pod_name, container_name) "
            f"((increase(container_cpu_cfs_throttled_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}]) / increase("
            f"container_cpu_cfs_periods_total{{{self.filter.filter_string()}}}[{self.rate_window}])))"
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

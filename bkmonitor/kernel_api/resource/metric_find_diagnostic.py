"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from __future__ import annotations

import logging
import re
import time
from collections import defaultdict
from functools import reduce
from typing import Any

import promql_parser
from django.conf import settings
from django.db.models import Count, Min, Q
from rest_framework.exceptions import PermissionDenied, ValidationError

from bkmonitor.iam import ActionEnum, Permission, ResourceEnum
from bkmonitor.models.metric_list_cache import MetricListCache
from bkmonitor.strategy.new_strategy import get_metric_id, parse_metric_id
from bkmonitor.utils.request import get_request_tenant_id
from constants.alert import APMTargetType, EventTargetType, K8STargetType
from constants.data_source import DataSourceLabel, DataTypeLabel
from core.errors.iam import PermissionDeniedError
from kernel_api.resource.alert import ensure_alert_belongs_to_biz
from kernel_api.unified_mcp.permissions import AuthorizationUnavailable, log_mcp_event
from metadata.models import DataSource, TimeSeriesGroup
from monitor_web.strategies.resources.v2 import GetMetricListV2Resource

logger = logging.getLogger(__name__)

PROMQL_METRIC_NAME = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
PROMQL_LABEL_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")

ALERT_LOOKBACK_SECONDS = 1800
MAX_QUERY_SECONDS = 86400
PROBE_PRE_SECONDS = 300
PROBE_POST_SECONDS = 900

DEFAULT_CANDIDATE_LIMIT = 5
MAX_CANDIDATE_LIMIT = 20
MAX_KEYWORD_TERMS = 4
MAX_CATALOG_SCAN = 500
MAX_RELATED_TABLES_SCAN = 5
DEFAULT_WINDOW_PAGE_SIZE = 2
TARGET_POINTS_PER_SERIES = 120

SUPPORTED_STEP_GRANULARITIES: tuple[tuple[int, str], ...] = (
    (60, "1m"),
    (120, "2m"),
    (300, "5m"),
    (600, "10m"),
    (900, "15m"),
    (1800, "30m"),
    (3600, "1h"),
)

SUPPORTED_RATE_WINDOWS: tuple[tuple[int, str], ...] = (
    (300, "5m"),
    (600, "10m"),
    (900, "15m"),
    (1800, "30m"),
    (3600, "1h"),
    (7200, "2h"),
)

GROUP_BY_CANDIDATES = ("service_name", "bk_target_ip", "pod_name", "pod", "namespace", "instance")
ALERT_DIMENSION_ALIASES = {"ip": "bk_target_ip", "bk_cloud_id": "bk_target_cloud_id"}

METRIC_FIELDS = (
    "metric_id",
    "metric_field",
    "metric_field_name",
    "result_table_id",
    "result_table_name",
    "data_source_label",
    "data_label",
    "related_name",
    "unit",
    "description",
    "promql_metric",
)

SHORT_SEARCH_FIELDS = (
    "metric_field",
    "metric_field_name",
    "result_table_id",
    "result_table_name",
    "data_label",
    "related_name",
)

# 允许从原始告警提取的白名单键（用于实体身份与共享/资源维度；绝不从 FTA 补齐值推断身份）。
SHARED_DIMENSION_KEYS = frozenset(
    {
        "app_name",
        "apm_application_name",
        "service_name",
        "topic",
        "consumer_group",
        "group",
        "queue",
        "cluster",
        "bk_data_id",
    }
)

RESOURCE_QUALIFIER_KEYS = frozenset(
    {
        "container",
        "container_name",
        "mount_point",
        "device_name",
        "interface",
        "process",
        "process_name",
        "bk_data_id",
        "topic",
        "partition",
        "consumer_group",
        "service_name",
        "span_name",
    }
)

IDENTITY_KEYS = frozenset(
    {
        "bk_host_id",
        "host_id",
        "bk_target_ip",
        "ip",
        "ipv6",
        "bk_target_cloud_id",
        "bk_cloud_id",
        "bcs_cluster_id",
        "cluster_id",
        "namespace",
        "pod",
        "pod_name",
        "pod_uid",
        "uid",
        "node",
        "node_name",
        "workload_kind",
        "workload_name",
        "workload",
        "service",
        "apm_service_name",
    }
)

ALERT_LABEL_KEYS = IDENTITY_KEYS | SHARED_DIMENSION_KEYS | RESOURCE_QUALIFIER_KEYS

# 实体类型对应的内置诊断指标目录（Cost Tier 2：仅查 MetricListCache，默认不主动查曲线）。
BUILTIN_ENTITY_METRICS: dict[str, list[dict[str, Any]]] = {
    "host": [
        {"result_table_id": "system.cpu_summary", "metric_field": "usage", "category": "system"},
        {"result_table_id": "system.mem", "metric_field": "pct_used", "category": "system"},
        {"result_table_id": "system.mem", "metric_field": "psc_pct_used", "category": "system"},
        {"result_table_id": "system.load", "metric_field": "load5", "category": "system"},
        {"result_table_id": "system.disk", "metric_field": "in_use", "category": "system"},
        {"result_table_id": "system.io", "metric_field": "util", "category": "system"},
        {"result_table_id": "system.net", "metric_field": "speed_recv", "category": "system"},
        {"result_table_id": "system.net", "metric_field": "speed_sent", "category": "system"},
    ],
    "k8s_pod": [
        {"metric_field": "container_memory_working_set_bytes", "category": "k8s"},
        {"metric_field": "container_memory_usage_bytes", "category": "k8s"},
        {"metric_field": "container_cpu_usage_seconds_total", "category": "k8s"},
        {"metric_field": "container_cpu_cfs_throttled_seconds_total", "category": "k8s"},
        {"metric_field": "kube_pod_container_status_restarts_total", "category": "k8s"},
        {"metric_field": "kube_pod_status_phase", "category": "k8s"},
        {"metric_field": "container_network_receive_bytes_total", "category": "k8s"},
        {"metric_field": "container_network_transmit_bytes_total", "category": "k8s"},
    ],
    "k8s_node": [
        {"metric_field": "kube_node_status_condition", "category": "k8s"},
        {"metric_field": "node_cpu_seconds_total", "category": "k8s"},
        {"metric_field": "node_memory_MemAvailable_bytes", "category": "k8s"},
        {"result_table_id": "system.cpu_summary", "metric_field": "usage", "category": "system"},
        {"result_table_id": "system.mem", "metric_field": "pct_used", "category": "system"},
    ],
    "k8s_workload": [
        {"metric_field": "kube_deployment_status_replicas_available", "category": "k8s"},
        {"metric_field": "kube_deployment_spec_replicas", "category": "k8s"},
        {"metric_field": "container_memory_working_set_bytes", "category": "k8s"},
        {"metric_field": "container_cpu_usage_seconds_total", "category": "k8s"},
    ],
    "k8s_service": [
        {"metric_field": "kube_endpoint_address_available", "category": "k8s"},
        {"metric_field": "container_network_receive_bytes_total", "category": "k8s"},
    ],
    "apm_service": [
        {"metric_field": "bk_apm_count", "category": "apm"},
        {"metric_field": "bk_apm_duration_bucket", "category": "apm"},
        {"metric_field": "bk_apm_duration_sum", "category": "apm"},
        {"metric_field": "bk_apm_duration_count", "category": "apm"},
        {"metric_field": "bk_apm_total", "category": "apm"},
    ],
}

# 受控同义/关联词扩展表：独立排序并附带语义提示，绝不把 lag（消息数）混淆成 latency（时间延迟）。
SYNONYM_EXPANSIONS: dict[str, list[tuple[str, str]]] = {
    "latency": [
        ("duration", "同义扩展：耗时/延迟"),
        ("delay", "同义扩展：延迟"),
        ("rtt", "同义扩展：往返延迟"),
        ("lag", "关联提示：lag 表示消息积压条数而非时间延迟，须核对单位与语义"),
    ],
    "lag": [
        ("backlog", "同义扩展：队列积压"),
        ("queue_size", "同义扩展：队列长度"),
        ("pending", "同义扩展：待处理积压"),
        ("latency", "关联提示：latency 表示时间延迟而非消息积压数，须核对单位与语义"),
    ],
    "memory": [
        ("mem", "同义扩展：内存缩写"),
        ("working_set", "同义扩展：容器工作集内存"),
        ("rss", "同义扩展：常驻内存"),
    ],
    "mem": [
        ("memory", "同义扩展：内存全称"),
        ("working_set", "同义扩展：容器工作集内存"),
    ],
    "cpu": [
        ("throttled", "同义扩展：CPU 限流"),
        ("load", "关联提示：系统负载与 CPU 利用率含义不同"),
    ],
    "disk": [
        ("io", "关联提示：磁盘 IO 与磁盘空间使用率含义不同"),
        ("in_use", "同义扩展：磁盘使用率"),
    ],
    "error": [
        ("err", "同义扩展：错误缩写"),
        ("fail", "同义扩展：失败"),
        ("drop", "同义扩展：丢弃"),
    ],
}

MATCH_OP_STR = {
    "MatchOp.Equal": "=",
    "MatchOp.NotEqual": "!=",
    "MatchOp.Re": "=~",
    "MatchOp.NotRe": "!~",
}

APM_METRIC_TABLE_APP_RE = re.compile(r"bkapm_metric_([^.]+)")

# 瞬时状态聚合总和指标（如队列积压总和、容量/使用量总和）虽以 _sum 结尾，语义为 Gauge 而非单调 Counter。
GAUGE_SUM_SUFFIXES: tuple[str, ...] = (
    "_lag_sum",
    "_backlog_sum",
    "_pending_sum",
    "_queue_sum",
    "_queue_size_sum",
    "_depth_sum",
    "_usage_sum",
    "_used_sum",
    "_free_sum",
    "_available_sum",
    "_capacity_sum",
    "_utilization_sum",
)


def _extract_apm_table_app_name(table_id: str) -> str | None:
    match = APM_METRIC_TABLE_APP_RE.search(table_id or "")
    return match.group(1) if match else None


def escape_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def format_promql_selector(name: str, label_filters: dict[str, str]) -> str:
    labels = [f'{key}="{escape_label_value(value)}"' for key, value in label_filters.items()]
    if PROMQL_METRIC_NAME.fullmatch(name):
        return f"{name}{{{', '.join(labels)}}}" if labels else name
    return "{" + ", ".join([f'__name__="{escape_label_value(name)}"', *labels]) + "}"


def infer_metric_type_with_source(metric: dict[str, Any]) -> tuple[str, str]:
    """区分可信内置规则与后缀推断，避免将未确认的瞬时量伪装成确定元数据。"""
    source = metric.get("data_source_label") or ""
    table = metric.get("result_table_id") or ""
    field = metric.get("metric_field") or ""
    field_lower = field.lower()
    if source == "bk_monitor" and table.startswith(("system.", "uptimecheck.")):
        return "gauge", "builtin_datasource_rule"
    if field_lower.endswith("_bucket"):
        return "histogram", "suffix_inference"
    if field_lower.endswith(GAUGE_SUM_SUFFIXES):
        return "gauge", "gauge_sum_rule"
    if field_lower.endswith(("_total", "_count", "_sum")):
        return "counter", "suffix_inference"
    return "gauge", "default_unconfirmed"


def ensure_alert_access_strict(bk_biz_id: int, permission_cls=Permission) -> None:
    """严格检查告警读取权限：仅明确返回 False 时兜底 VIEW_EVENT；IAM 异常或非布尔判定一律失败关闭。"""
    resources = [ResourceEnum.BUSINESS.create_simple_instance(bk_biz_id)]
    try:
        permission = permission_cls()
        allowed = permission.is_allowed(ActionEnum.USING_ALARM_MCP, resources)
    except (PermissionError, PermissionDenied, PermissionDeniedError):
        raise
    except Exception as exc:
        log_mcp_event(
            "alert_permission_unavailable",
            level=logging.WARNING,
            bk_biz_id=str(bk_biz_id),
            action_id=ActionEnum.USING_ALARM_MCP.id,
            error_type=type(exc).__name__,
        )
        raise AuthorizationUnavailable("Permission service is unavailable. Alert access was not authorized.") from exc

    if allowed is True:
        return
    if allowed is not False:
        log_mcp_event(
            "alert_permission_invalid_decision",
            level=logging.WARNING,
            bk_biz_id=str(bk_biz_id),
            action_id=ActionEnum.USING_ALARM_MCP.id,
            error_type=type(allowed).__name__,
        )
        raise AuthorizationUnavailable("Permission service returned a non-boolean decision.")

    try:
        fallback_allowed = permission.is_allowed(ActionEnum.VIEW_EVENT, resources, raise_exception=True)
    except (PermissionError, PermissionDenied, PermissionDeniedError):
        raise
    except Exception as exc:
        log_mcp_event(
            "alert_permission_unavailable",
            level=logging.WARNING,
            bk_biz_id=str(bk_biz_id),
            action_id=ActionEnum.VIEW_EVENT.id,
            error_type=type(exc).__name__,
        )
        raise AuthorizationUnavailable("Permission service is unavailable. Alert access was not authorized.") from exc

    if fallback_allowed is True:
        return
    if fallback_allowed is False:
        raise PermissionDenied("Alert query permission denied.")
    log_mcp_event(
        "alert_permission_invalid_decision",
        level=logging.WARNING,
        bk_biz_id=str(bk_biz_id),
        action_id=ActionEnum.VIEW_EVENT.id,
        error_type=type(fallback_allowed).__name__,
    )
    raise AuthorizationUnavailable("Permission service returned a non-boolean decision.")


def recommend_step_and_rate_window(duration_seconds: int, collect_interval: int = 60) -> tuple[str, int, str]:
    """按每序列约 120 点推荐步长并向上取支持粒度；rate 窗口与步长分开计算。"""
    duration = max(int(duration_seconds), 60)
    raw_step = duration / TARGET_POINTS_PER_SERIES
    step_seconds, step_label = SUPPORTED_STEP_GRANULARITIES[-1]
    for sec, label in SUPPORTED_STEP_GRANULARITIES:
        if sec >= raw_step:
            step_seconds, step_label = sec, label
            break

    min_rate_seconds = max(step_seconds * 2, int(collect_interval or 60) * 2, 300)
    rate_window_label = SUPPORTED_RATE_WINDOWS[-1][1]
    for sec, label in SUPPORTED_RATE_WINDOWS:
        if sec >= min_rate_seconds:
            rate_window_label = label
            break
    return step_label, step_seconds, rate_window_label


def build_fault_window_plan(
    begin_time: int,
    end_time: int | None,
    *,
    now: int | None = None,
    window_page: int = 1,
    page_size: int = DEFAULT_WINDOW_PAGE_SIZE,
) -> dict[str, Any]:
    """构建完整逻辑故障窗、24h 分段计划（优先故障起点与最近时段）及探测短窗。"""
    start_base = int(begin_time)
    logical_start = start_base - ALERT_LOOKBACK_SECONDS
    is_ongoing = not bool(end_time)
    current_ts = int(now if now is not None else time.time())
    logical_end = int(end_time) if end_time else current_ts
    if logical_end <= logical_start:
        logical_end = logical_start + ALERT_LOOKBACK_SECONDS

    duration_seconds = logical_end - logical_start
    exceeds_limit = duration_seconds > MAX_QUERY_SECONDS

    total_segments = (duration_seconds + MAX_QUERY_SECONDS - 1) // MAX_QUERY_SECONDS
    total_pages = (total_segments + page_size - 1) // page_size
    offset = (window_page - 1) * page_size
    segments = []
    # Select only this page: onset, latest, then intermediate segments in time order.
    for position in range(offset, min(offset + page_size, total_segments)):
        if position == 0:
            seg_idx, priority = 1, "onset"
        elif position == 1:
            seg_idx, priority = total_segments, "latest"
        else:
            seg_idx, priority = position, "middle"
        seg_start = logical_start + (seg_idx - 1) * MAX_QUERY_SECONDS
        seg_end = min(seg_start + MAX_QUERY_SECONDS, logical_end)
        seg_duration = seg_end - seg_start
        step_label, step_seconds, rate_window = recommend_step_and_rate_window(seg_duration)
        segments.append(
            {
                "segment_index": seg_idx,
                "priority": priority,
                "start_time": seg_start,
                "end_time": seg_end,
                "duration_seconds": seg_duration,
                "recommended_step": step_label,
                "recommended_step_seconds": step_seconds,
                "recommended_rate_window": rate_window,
            }
        )

    has_more = offset + len(segments) < total_segments
    probe_start = max(logical_start, start_base - PROBE_PRE_SECONDS)
    probe_end = min(logical_end, start_base + PROBE_POST_SECONDS)
    if probe_end <= probe_start:
        probe_end = min(logical_end, probe_start + PROBE_POST_SECONDS)

    return {
        "analysis_window": {
            "start_time": logical_start,
            "end_time": logical_end,
            "duration_seconds": duration_seconds,
            "is_ongoing": is_ongoing,
            "exceeds_single_query_limit": exceeds_limit,
            "max_segment_seconds": MAX_QUERY_SECONDS,
            "total_segments": total_segments,
            "window_page": window_page,
            "total_window_pages": total_pages,
            "has_more": has_more,
            "next_window_page": window_page + 1 if has_more else None,
            "segments": segments,
            "merge_policy": "deduplicate_by_series_and_timestamp",
        },
        "probe_window": {
            "start_time": probe_start,
            "end_time": probe_end,
            "duration_seconds": probe_end - probe_start,
            "note": "短窗探测建议时间范围；当前诊断模式默认不主动执行曲线探测。",
        },
        "legacy_time_range": {
            "start_time": logical_start,
            "end_time": min(logical_end, logical_start + MAX_QUERY_SECONDS),
        },
    }


def _non_empty_str(value: Any) -> str | None:
    """保留 '0' 等有效值，仅把 None 和空白串视为缺失。"""
    if value is None:
        return None
    text = str(value).strip()
    return text if text != "" else None


def _collect_raw_alert_fields(alert) -> dict[str, Any]:
    """仅从 alert.event、event.tags、alert.dimensions 和原始告警维度提取白名单字段。"""
    event = getattr(alert, "event", None)
    key_values: dict[str, list[str]] = defaultdict(list)

    def add_val(raw_key: str, raw_val: Any) -> None:
        key = str(raw_key or "").strip()
        if key.startswith("tags."):
            key = key[len("tags.") :]
        if key not in ALERT_LABEL_KEYS or not isinstance(raw_val, str | int | float) or isinstance(raw_val, bool):
            return
        val = _non_empty_str(raw_val)
        if val is None:
            return
        if val not in key_values[key]:
            key_values[key].append(val)

    # 1. alert.event 顶层结构化字段
    if event is not None:
        for attr in ("bk_host_id", "ip", "ipv6", "bk_cloud_id", "bk_service_instance_id"):
            add_val(attr, getattr(event, attr, None))
        for tag in getattr(event, "tags", None) or []:
            item = tag.to_dict() if hasattr(tag, "to_dict") else (dict(tag) if isinstance(tag, dict) else {})
            add_val(item.get("key") or getattr(tag, "key", ""), item.get("value", getattr(tag, "value", None)))
        extra_info = getattr(event, "extra_info", None)
        if isinstance(extra_info, dict):
            origin_dims = ((extra_info.get("origin_alarm") or {}).get("data") or {}).get("dimensions") or {}
            if isinstance(origin_dims, dict):
                for k, v in origin_dims.items():
                    add_val(k, v)

    # 2. alert.dimensions
    for dim in getattr(alert, "dimensions", None) or []:
        item = dim.to_dict() if hasattr(dim, "to_dict") else (dict(dim) if isinstance(dim, dict) else {})
        add_val(item.get("key") or getattr(dim, "key", ""), item.get("value", getattr(dim, "value", None)))

    target_type = _non_empty_str(getattr(event, "target_type", None)) or ""
    target = _non_empty_str(getattr(event, "target", None)) or ""
    return {
        "target_type": target_type,
        "target": target,
        "key_values": dict(key_values),
    }


def _merged_values(key_values: dict[str, list[str]], keys: tuple[str, ...]) -> tuple[list[str], dict[str, list[str]]]:
    """按候选别名键收集唯一非空值，并保留每个原始键的值来源。"""
    ordered: list[str] = []
    by_key: dict[str, list[str]] = {}
    for key in keys:
        vals = key_values.get(key) or []
        if vals:
            by_key[key] = list(vals)
            for v in vals:
                if v not in ordered:
                    ordered.append(v)
    return ordered, by_key


def extract_alert_entities(alert) -> dict[str, Any]:
    """从原始告警白名单字段提取实体；绝不补 0 云区域、绝不接受空集群、绝不混淆类型。"""
    raw = _collect_raw_alert_fields(alert)
    target_type = raw["target_type"]
    target = raw["target"]
    kv = raw["key_values"]

    entities: list[dict[str, Any]] = []

    # 收集各类原始身份字段
    host_ids, _ = _merged_values(kv, ("bk_host_id", "host_id"))
    ips, _ = _merged_values(kv, ("bk_target_ip", "ip"))
    clouds, _ = _merged_values(kv, ("bk_target_cloud_id", "bk_cloud_id"))

    clusters, _ = _merged_values(kv, ("bcs_cluster_id", "cluster_id"))
    namespaces, _ = _merged_values(kv, ("namespace",))
    pods, pod_by_key = _merged_values(kv, ("pod", "pod_name"))
    pod_uids, _ = _merged_values(kv, ("pod_uid", "uid"))

    nodes, node_by_key = _merged_values(kv, ("node", "node_name"))
    workload_kinds, _ = _merged_values(kv, ("workload_kind",))
    workload_names, _ = _merged_values(kv, ("workload_name", "workload"))
    k8s_services, _ = _merged_values(kv, ("service", "service_name"))

    apm_apps, _ = _merged_values(kv, ("app_name", "apm_application_name"))
    apm_services, _ = _merged_values(kv, ("service_name", "apm_service_name"))
    if target_type == APMTargetType.SERVICE and target:
        try:
            parsed_app, parsed_svc = APMTargetType.parse_target(target)
            if parsed_app and parsed_app not in apm_apps:
                apm_apps.append(parsed_app)
            if parsed_svc and parsed_svc not in apm_services:
                apm_services.append(parsed_svc)
        except ValueError:
            pass

    def unpaired_identity(entity_type: str) -> list[dict[str, Any]]:
        # A flattened list of dimensions cannot establish which values belong to the same instance.
        return [
            {
                "entity_ref": f"{entity_type}:unpaired",
                "entity_type": entity_type,
                "identity_complete": False,
                "missing_keys": ["paired_identity"],
                "identity_labels": {},
                "preferred_pod_key": None,
                "identity_notes": ["身份标签存在多组取值，告警中缺少可核实的实例对应关系。"],
            }
        ]

    def build_host_entities() -> list[dict[str, Any]]:
        if not host_ids and len(ips) > 1 and len(clouds) > 1:
            return unpaired_identity("host")
        result = []
        if len(host_ids) > 1 or len(ips) > 1 or len(clouds) > 1:
            # 多主机或冲突身份：逐个列出候选，绝不默认猜第一个。
            if host_ids:
                for hid in host_ids:
                    labels = {"bk_host_id": hid}
                    if len(host_ids) == 1 and len(ips) == 1 and len(clouds) == 1:
                        labels["bk_target_ip"] = ips[0]
                        labels["bk_target_cloud_id"] = clouds[0]
                    result.append(
                        {
                            "entity_ref": f"host:bk_host_id={hid}",
                            "entity_type": "host",
                            "identity_complete": True,
                            "missing_keys": [],
                            "identity_labels": labels,
                            "preferred_pod_key": None,
                            "identity_notes": ["原始告警存在多个主机身份值，须由调用方显式指定 entity_ref。"],
                        }
                    )
            else:
                for ip_val in ips or [""]:
                    for cloud_val in clouds or [""]:
                        labels = {}
                        missing = []
                        if ip_val:
                            labels["bk_target_ip"] = ip_val
                        else:
                            missing.append("bk_target_ip")
                        if cloud_val:
                            labels["bk_target_cloud_id"] = cloud_val
                        else:
                            missing.append("bk_target_cloud_id")
                        ref = f"host:ip={ip_val or '?'},cloud={cloud_val or '?'}"
                        result.append(
                            {
                                "entity_ref": ref,
                                "entity_type": "host",
                                "identity_complete": not missing,
                                "missing_keys": missing,
                                "identity_labels": labels,
                                "preferred_pod_key": None,
                                "identity_notes": ["原始告警存在多个主机身份值，须由调用方显式指定 entity_ref。"],
                            }
                        )
            return result

        labels: dict[str, str] = {}
        if host_ids:
            labels["bk_host_id"] = host_ids[0]
        if ips:
            labels["bk_target_ip"] = ips[0]
        if clouds:
            labels["bk_target_cloud_id"] = clouds[0]

        has_host_id = "bk_host_id" in labels
        has_ip_cloud = "bk_target_ip" in labels and "bk_target_cloud_id" in labels
        complete = has_host_id or has_ip_cloud
        missing: list[str] = []
        notes: list[str] = []
        if not complete:
            if "bk_target_ip" in labels and "bk_target_cloud_id" not in labels:
                missing.append("bk_target_cloud_id")
                notes.append("缺少云区域 ID（bk_cloud_id/bk_target_cloud_id），禁止默认补 0。")
            elif "bk_target_cloud_id" in labels and "bk_target_ip" not in labels:
                missing.append("bk_target_ip")
            else:
                missing.extend(["bk_host_id|bk_target_ip", "bk_target_cloud_id"])

        if has_host_id:
            ref = f"host:bk_host_id={labels['bk_host_id']}"
        elif has_ip_cloud:
            ref = f"host:ip={labels['bk_target_ip']},cloud={labels['bk_target_cloud_id']}"
        else:
            ref = f"host:incomplete:{labels.get('bk_target_ip', 'unknown')}"

        return [
            {
                "entity_ref": ref,
                "entity_type": "host",
                "identity_complete": complete,
                "missing_keys": missing,
                "identity_labels": labels,
                "preferred_pod_key": None,
                "identity_notes": notes,
            }
        ]

    def build_pod_entities() -> list[dict[str, Any]]:
        pod_list = pods
        if not pod_list and target_type == K8STargetType.POD and target:
            pod_list = [target]
        if len(pod_uids) > 1 or sum(len(values) > 1 for values in (clusters, namespaces, pod_list)) > 1:
            return unpaired_identity("k8s_pod")
        preferred_key = "pod_name" if "pod_name" in pod_by_key and "pod" not in pod_by_key else "pod"

        if len(clusters) > 1 or len(namespaces) > 1 or len(pod_list) > 1 or len(pod_uids) > 1:
            result = []
            c_vals = clusters or [""]
            n_vals = namespaces or [""]
            p_vals = pod_list or [""]
            for c in c_vals:
                for n in n_vals:
                    for p in p_vals:
                        labels = {}
                        missing = []
                        if c:
                            labels["bcs_cluster_id"] = c
                        else:
                            missing.append("bcs_cluster_id")
                        if n:
                            labels["namespace"] = n
                        else:
                            missing.append("namespace")
                        if p:
                            labels["pod"] = p
                        else:
                            missing.append("pod")
                        notes = ["原始告警存在多个 Pod 身份值，须由调用方显式指定 entity_ref。"]
                        if not pod_uids:
                            notes.append("Pod 无 UID，同名重建时跨时段不保证为同一实例。")
                        result.append(
                            {
                                "entity_ref": f"k8s_pod:cluster={c or '?'},ns={n or '?'},pod={p or '?'}",
                                "entity_type": "k8s_pod",
                                "identity_complete": not missing,
                                "missing_keys": missing,
                                "identity_labels": labels,
                                "preferred_pod_key": preferred_key,
                                "identity_notes": notes,
                            }
                        )
            return result

        labels = {}
        missing = []
        notes = []
        if clusters:
            labels["bcs_cluster_id"] = clusters[0]
        else:
            missing.append("bcs_cluster_id")
        if namespaces:
            labels["namespace"] = namespaces[0]
        else:
            missing.append("namespace")
        if pod_list:
            labels["pod"] = pod_list[0]
        else:
            missing.append("pod")
        if pod_uids:
            labels["uid"] = pod_uids[0]
        else:
            notes.append("Pod 无 UID，同名重建时跨时段不保证为同一实例。")

        complete = not missing
        if complete:
            uid_part = f",uid={labels['uid']}" if "uid" in labels else ""
            ref = f"k8s_pod:cluster={labels['bcs_cluster_id']},ns={labels['namespace']},pod={labels['pod']}{uid_part}"
        else:
            ref = f"k8s_pod:incomplete:{labels.get('pod', 'unknown')}"
        return [
            {
                "entity_ref": ref,
                "entity_type": "k8s_pod",
                "identity_complete": complete,
                "missing_keys": missing,
                "identity_labels": labels,
                "preferred_pod_key": preferred_key,
                "identity_notes": notes,
            }
        ]

    def build_node_entities() -> list[dict[str, Any]]:
        node_list = nodes
        if not node_list and target_type == K8STargetType.NODE and target:
            node_list = [target]
        preferred_key = "node_name" if "node_name" in node_by_key and "node" not in node_by_key else "node"
        labels = {}
        missing = []
        if clusters:
            labels["bcs_cluster_id"] = clusters[0]
        else:
            missing.append("bcs_cluster_id")
        if node_list:
            labels["node"] = node_list[0]
        else:
            missing.append("node")
        complete = not missing and len(clusters) <= 1 and len(node_list) <= 1
        ref = (
            f"k8s_node:cluster={labels.get('bcs_cluster_id', '?')},node={labels.get('node', '?')}"
            if complete
            else f"k8s_node:incomplete:{labels.get('node', 'unknown')}"
        )
        return [
            {
                "entity_ref": ref,
                "entity_type": "k8s_node",
                "identity_complete": complete,
                "missing_keys": missing,
                "identity_labels": labels,
                "preferred_pod_key": None,
                "preferred_node_key": preferred_key,
                "identity_notes": [],
            }
        ]

    def build_workload_entities() -> list[dict[str, Any]]:
        wl_list = workload_names
        if not wl_list and target_type == K8STargetType.WORKLOAD and target:
            wl_list = [target]
        labels = {}
        missing = []
        if clusters:
            labels["bcs_cluster_id"] = clusters[0]
        else:
            missing.append("bcs_cluster_id")
        if namespaces:
            labels["namespace"] = namespaces[0]
        else:
            missing.append("namespace")
        if wl_list:
            labels["workload_name"] = wl_list[0]
        else:
            missing.append("workload_name")
        if workload_kinds:
            labels["workload_kind"] = workload_kinds[0]
        complete = not missing and len(clusters) <= 1 and len(namespaces) <= 1 and len(wl_list) <= 1
        ref = (
            f"k8s_workload:cluster={labels.get('bcs_cluster_id', '?')},ns={labels.get('namespace', '?')},"
            f"workload={labels.get('workload_name', '?')}"
            if complete
            else f"k8s_workload:incomplete:{labels.get('workload_name', 'unknown')}"
        )
        return [
            {
                "entity_ref": ref,
                "entity_type": "k8s_workload",
                "identity_complete": complete,
                "missing_keys": missing,
                "identity_labels": labels,
                "preferred_pod_key": None,
                "identity_notes": [],
            }
        ]

    def build_k8s_service_entities() -> list[dict[str, Any]]:
        svc_list = k8s_services
        if not svc_list and target_type == K8STargetType.SERVICE and target:
            svc_list = [target]
        labels = {}
        missing = []
        if clusters:
            labels["bcs_cluster_id"] = clusters[0]
        else:
            missing.append("bcs_cluster_id")
        if namespaces:
            labels["namespace"] = namespaces[0]
        else:
            missing.append("namespace")
        if svc_list:
            labels["service"] = svc_list[0]
        else:
            missing.append("service")
        complete = not missing and len(clusters) <= 1 and len(namespaces) <= 1 and len(svc_list) <= 1
        ref = (
            f"k8s_service:cluster={labels.get('bcs_cluster_id', '?')},ns={labels.get('namespace', '?')},"
            f"service={labels.get('service', '?')}"
            if complete
            else f"k8s_service:incomplete:{labels.get('service', 'unknown')}"
        )
        return [
            {
                "entity_ref": ref,
                "entity_type": "k8s_service",
                "identity_complete": complete,
                "missing_keys": missing,
                "identity_labels": labels,
                "preferred_pod_key": None,
                "identity_notes": [],
            }
        ]

    def build_apm_service_entities() -> list[dict[str, Any]]:
        labels = {}
        missing = []
        if apm_apps:
            labels["app_name"] = apm_apps[0]
        else:
            missing.append("app_name")
        if apm_services:
            labels["service_name"] = apm_services[0]
        else:
            missing.append("service_name")
        complete = not missing and len(apm_apps) <= 1 and len(apm_services) <= 1
        ref = (
            f"apm_service:app={labels.get('app_name', '?')},service={labels.get('service_name', '?')}"
            if complete
            else f"apm_service:incomplete:{labels.get('service_name', 'unknown')}"
        )
        return [
            {
                "entity_ref": ref,
                "entity_type": "apm_service",
                "identity_complete": complete,
                "missing_keys": missing,
                "identity_labels": labels,
                "preferred_pod_key": None,
                "identity_notes": ["APM 服务实体不等同于单个主机或 Pod。"],
            }
        ]

    # 按显式 target_type 分发；严格区分 Node / Workload / K8S-Service / APM-Service 与 Pod。
    if target_type == K8STargetType.POD:
        entities.extend(build_pod_entities())
    elif target_type == K8STargetType.NODE:
        entities.extend(build_node_entities())
    elif target_type == K8STargetType.WORKLOAD:
        entities.extend(build_workload_entities())
    elif target_type == K8STargetType.SERVICE:
        entities.extend(build_k8s_service_entities())
    elif target_type == APMTargetType.SERVICE:
        entities.extend(build_apm_service_entities())
    elif target_type == EventTargetType.HOST:
        entities.extend(build_host_entities())
    elif not target_type:
        # target_type 为空时，按原始白名单字段识别，若有多个不同实体类型则全部列出供调用方选定。
        if pods:
            entities.extend(build_pod_entities())
        elif nodes and not (host_ids or ips):
            entities.extend(build_node_entities())
        elif workload_names and not (host_ids or ips):
            entities.extend(build_workload_entities())
        if host_ids or ips:
            entities.extend(build_host_entities())
        if not entities and apm_apps and apm_services:
            entities.extend(build_apm_service_entities())

    # 共享维度与资源/原始告警标签单独记录（应用名、topic 等绝不冒充主机或 Pod 身份）。
    shared_dimensions = {
        k: kv[k][0]
        for k in sorted(SHARED_DIMENSION_KEYS)
        if k in kv and len(kv[k]) == 1 and PROMQL_LABEL_NAME.fullmatch(k)
    }
    extra_qualifiers = {
        k: kv[k][0]
        for k in sorted(kv)
        if len(kv[k]) == 1
        and k in RESOURCE_QUALIFIER_KEYS
        and PROMQL_LABEL_NAME.fullmatch(k)
        and not k.startswith("__")
        and k not in {"target", "target_type", "bk_biz_id", "bk_topo_node"}
    }
    # 兼容旧 label_filters（仍过滤合法标签名，不伪造默认值）
    raw_label_filters = {}
    for k, vals in kv.items():
        if len(vals) != 1:
            continue
        mapped_k = ALERT_DIMENSION_ALIASES.get(k, k)
        if PROMQL_LABEL_NAME.fullmatch(mapped_k) and not mapped_k.startswith("__"):
            raw_label_filters[mapped_k] = vals[0]

    return {
        "entities": entities,
        "shared_dimensions": shared_dimensions,
        "extra_qualifiers": extra_qualifiers,
        "label_filters": raw_label_filters,
        "raw_target_type": target_type,
    }


def resolve_selected_entity(
    extracted: dict[str, Any],
    requested_entity_ref: str = "",
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """决定当前激活的唯一实体；多实体或身份不完整时绝不猜第一个。"""
    entities = extracted["entities"]
    shared_dims = extracted["shared_dimensions"]

    if requested_entity_ref:
        matched = [e for e in entities if e["entity_ref"] == requested_entity_ref]
        if not matched:
            raise ValidationError({"entity_ref": f"未在告警候选实体中找到指定 entity_ref: {requested_entity_ref}"})
        chosen = matched[0]
        if not chosen["identity_complete"]:
            return None, {
                "status": "incomplete",
                "selected_entity_ref": None,
                "missing_keys": list(chosen["missing_keys"]),
                "candidate_count": len(entities),
            }
        return chosen, {
            "status": "resolved",
            "selected_entity_ref": chosen["entity_ref"],
            "missing_keys": [],
            "candidate_count": len(entities),
        }

    if not entities:
        if shared_dims:
            return None, {
                "status": "shared_dimensions_only",
                "selected_entity_ref": None,
                "missing_keys": ["bk_host_id|bk_target_ip+bk_target_cloud_id", "bcs_cluster_id+namespace+pod"],
                "candidate_count": 0,
            }
        return None, {
            "status": "unresolved",
            "selected_entity_ref": None,
            "missing_keys": ["bk_host_id|bk_target_ip+bk_target_cloud_id", "bcs_cluster_id+namespace+pod"],
            "candidate_count": 0,
        }

    if len(entities) > 1:
        return None, {
            "status": "ambiguous",
            "selected_entity_ref": None,
            "missing_keys": [],
            "candidate_count": len(entities),
        }

    only = entities[0]
    if not only["identity_complete"]:
        return None, {
            "status": "incomplete",
            "selected_entity_ref": None,
            "missing_keys": list(only["missing_keys"]),
            "candidate_count": 1,
        }

    return only, {
        "status": "resolved",
        "selected_entity_ref": only["entity_ref"],
        "missing_keys": [],
        "candidate_count": 1,
    }


def _parse_single_promql(raw_promql: str, item_index: int) -> dict[str, Any]:
    """用 promql_parser 解析策略 PromQL；遇到不支持的语法保留原文并标 unparsed，禁止正则猜表。"""
    try:
        ast = promql_parser.parse(raw_promql)
    except Exception:
        return {
            "raw_promql": raw_promql,
            "item_index": item_index,
            "parse_status": "unparsed",
            "selectors": [],
            "compound_semantics": {},
            "parse_reason": "unsupported_promql_syntax",
        }

    selectors: list[dict[str, Any]] = []
    functions: list[str] = []
    has_binary = False
    has_aggregation = False
    has_subquery = False

    def visitor(node) -> bool:
        nonlocal has_binary, has_aggregation, has_subquery
        if isinstance(node, promql_parser.VectorSelector):
            matchers_obj = getattr(node, "matchers", None)
            matcher_list = getattr(matchers_obj, "matchers", None) or []
            parsed_matchers = []
            metric_name = node.name
            for matcher in matcher_list:
                op_str = MATCH_OP_STR.get(str(matcher.op), str(matcher.op))
                if matcher.name == "__name__" and op_str == "=" and not metric_name:
                    metric_name = matcher.value
                else:
                    parsed_matchers.append({"name": matcher.name, "op": op_str, "value": matcher.value})
            selectors.append({"metric_name": metric_name or "", "matchers": parsed_matchers})
        elif isinstance(node, promql_parser.BinaryExpr):
            has_binary = True
        elif isinstance(node, promql_parser.AggregateExpr):
            has_aggregation = True
        elif isinstance(node, promql_parser.SubqueryExpr):
            has_subquery = True
        elif isinstance(node, promql_parser.Call):
            fname = getattr(getattr(node, "func", None), "name", "")
            if fname and fname not in functions:
                functions.append(fname)
        return True

    promql_parser.walk(ast, visitor)
    return {
        "raw_promql": raw_promql,
        "item_index": item_index,
        "parse_status": "parsed",
        "selectors": selectors,
        "compound_semantics": {
            "has_binary_expr": has_binary,
            "has_aggregation": has_aggregation,
            "has_subquery": has_subquery,
            "functions": functions,
        },
        "parse_reason": "",
    }


def _resolve_apm_metric_tables(
    bk_biz_id: int,
    trace_tables: list[str],
    app_names: list[str],
) -> list[dict[str, Any]]:
    """通过 APM Application 权威模型把 trace 表或应用名映射到 metric_result_table_id，绝不靠前缀改写。"""
    if not trace_tables and not app_names:
        return []
    try:
        from apm_web.models import Application
    except Exception:
        return []

    query = Q()
    if trace_tables:
        query |= Q(trace_result_table_id__in=trace_tables)
    if app_names:
        query |= Q(app_name__in=app_names)

    results = []
    try:
        apps = list(
            Application.objects.filter(bk_biz_id=bk_biz_id, bk_tenant_id=get_request_tenant_id())
            .filter(query)
            .values("app_name", "trace_result_table_id", "metric_result_table_id")[:10]
        )
    except Exception:
        return []

    for app in apps:
        metric_rt = _non_empty_str(app.get("metric_result_table_id"))
        if metric_rt:
            results.append(
                {
                    "table_id": metric_rt,
                    "data_source_label": DataSourceLabel.CUSTOM,
                    "source": "apm_authoritative_mapping",
                    "source_detail": f"app={app.get('app_name') or ''}",
                }
            )
    return results


def _base_time_series_queryset(bk_biz_id: int, data_source_label: list[str] | None = None):
    qs = MetricListCache.objects.filter(
        bk_tenant_id=get_request_tenant_id(),
        bk_biz_id__in=[0, bk_biz_id],
        data_type_label=DataTypeLabel.TIME_SERIES,
    )
    if data_source_label:
        qs = qs.filter(data_source_label__in=data_source_label)
    return qs


def extract_strategy_snapshot(
    bk_biz_id: int,
    alert,
    extracted_entities: dict[str, Any],
    data_source_label: list[str] | None = None,
) -> dict[str, Any]:
    """遍历告警策略快照的全部 items 与 query_configs，去重并做语法解析与权威表校验。"""
    trigger_metric_ids: list[str] = []
    seen_metric_ids: set[str] = set()
    strategy_promqls: list[dict[str, Any]] = []
    seen_promqls: set[str] = set()
    strategy_data_sources: list[str] = []
    table_sources: dict[str, dict[str, Any]] = {}
    apm_trace_tables: list[str] = []
    apm_app_names: list[str] = []

    def add_metric_id(mid: str) -> None:
        if mid and mid not in seen_metric_ids:
            seen_metric_ids.add(mid)
            trigger_metric_ids.append(mid)

    def register_table(table_id: str, *, source: str, source_detail: str, ds_label: str = "") -> None:
        if not table_id:
            return
        entry = table_sources.get(table_id)
        if entry is None:
            table_sources[table_id] = {
                "table_id": table_id,
                "data_source_label": ds_label,
                "source": source,
                "sources": [source],
                "source_details": [source_detail] if source_detail else [],
            }
        else:
            if source not in entry["sources"]:
                entry["sources"].append(source)
            if source_detail and source_detail not in entry["source_details"]:
                entry["source_details"].append(source_detail)
            if not entry["data_source_label"] and ds_label:
                entry["data_source_label"] = ds_label

    # 1. 遍历策略快照中的所有 items（而非仅 items[0]）
    strategy = getattr(alert, "strategy", None) or {}
    items = strategy.get("items") if isinstance(strategy, dict) else []
    for item_idx, item in enumerate(items or []):
        if not isinstance(item, dict):
            continue
        for qc in item.get("query_configs") or []:
            if not isinstance(qc, dict):
                continue
            ds_label = str(qc.get("data_source_label") or "")
            if ds_label and ds_label not in strategy_data_sources:
                strategy_data_sources.append(ds_label)
            dt_label = str(qc.get("data_type_label") or "")
            rt_id = str(qc.get("result_table_id") or "")
            field = str(qc.get("metric_field") or "")
            raw_promql = str(qc.get("promql") or "").strip()

            if raw_promql and raw_promql not in seen_promqls:
                seen_promqls.add(raw_promql)
                parsed_entry = _parse_single_promql(raw_promql, item_idx)
                strategy_promqls.append(parsed_entry)

            if ds_label == DataSourceLabel.BK_APM and rt_id:
                if dt_label == DataTypeLabel.TIME_SERIES:
                    register_table(
                        rt_id,
                        source="strategy_query_config",
                        source_detail=f"item[{item_idx}]",
                        ds_label=ds_label,
                    )
                else:
                    apm_trace_tables.append(rt_id)
            elif rt_id and dt_label == DataTypeLabel.TIME_SERIES:
                register_table(
                    rt_id,
                    source="strategy_query_config",
                    source_detail=f"item[{item_idx}]",
                    ds_label=ds_label,
                )

            qc_metric_id = str(qc.get("metric_id") or "")
            if not qc_metric_id and ds_label and dt_label == DataTypeLabel.TIME_SERIES and field:
                qc_metric_id = get_metric_id(
                    data_source_label=ds_label,
                    data_type_label=dt_label,
                    result_table_id=rt_id,
                    metric_field=field,
                )
            if qc_metric_id and dt_label in ("", DataTypeLabel.TIME_SERIES) and ds_label != DataSourceLabel.PROMETHEUS:
                try:
                    parsed = parse_metric_id(qc_metric_id)
                except (IndexError, ValueError):
                    parsed = {}
                if parsed.get("metric_field"):
                    add_metric_id(qc_metric_id)
                    if parsed.get("result_table_id"):
                        register_table(
                            parsed["result_table_id"],
                            source="strategy_query_config",
                            source_detail=qc_metric_id,
                            ds_label=parsed.get("data_source_label") or ds_label,
                        )

    # 2. event.metric 中的可解析 metric_id
    for raw_mid in getattr(getattr(alert, "event", None), "metric", None) or []:
        mid = str(raw_mid)
        try:
            parsed = parse_metric_id(mid)
        except (IndexError, ValueError):
            continue
        if parsed.get("metric_field"):
            add_metric_id(mid)
            if parsed.get("result_table_id"):
                register_table(
                    parsed["result_table_id"],
                    source="event_metric",
                    source_detail=mid,
                    ds_label=parsed.get("data_source_label") or "",
                )

    # 3. 已成功 AST 解析的 PromQL 选择器 -> 仅通过目录核验映射到表，未解析的严禁正则猜表
    promql_metric_names: list[str] = []
    for p_entry in strategy_promqls:
        if p_entry["parse_status"] != "parsed":
            continue
        for sel in p_entry["selectors"]:
            mname = sel.get("metric_name") or ""
            if mname and mname not in promql_metric_names:
                promql_metric_names.append(mname)

    if promql_metric_names:
        _resolve_promql_selectors_in_catalog(
            bk_biz_id,
            promql_metric_names,
            register_table,
            data_source_label=data_source_label,
        )

    # 4. APM 实体或 trace 表的权威映射
    for entity in extracted_entities.get("entities") or []:
        if entity.get("entity_type") == "apm_service":
            app_name = entity.get("identity_labels", {}).get("app_name")
            if app_name and app_name not in apm_app_names:
                apm_app_names.append(app_name)
    shared_app = (extracted_entities.get("shared_dimensions") or {}).get("app_name")
    if shared_app and shared_app not in apm_app_names:
        apm_app_names.append(shared_app)

    for apm_rt in _resolve_apm_metric_tables(bk_biz_id, apm_trace_tables, apm_app_names):
        register_table(
            apm_rt["table_id"],
            source=apm_rt["source"],
            source_detail=apm_rt["source_detail"],
            ds_label=apm_rt["data_source_label"],
        )

    # 5. 对全部 related_tables 做业务目录存在性校验
    related_tables = _verify_related_tables_in_catalog(
        bk_biz_id,
        list(table_sources.values()),
        data_source_label=data_source_label,
    )

    return {
        "trigger_metric_ids": trigger_metric_ids,
        "strategy_promqls": strategy_promqls,
        "strategy_data_sources": strategy_data_sources,
        "related_tables": related_tables,
    }


def _resolve_promql_selectors_in_catalog(
    bk_biz_id: int,
    metric_names: list[str],
    register_table,
    *,
    data_source_label: list[str] | None = None,
) -> None:
    """用 MetricListCache 核验已 AST 解析出的 PromQL 指标名对应的结果表。"""
    qs = _base_time_series_queryset(bk_biz_id, data_source_label)
    q_list: list[Q] = []
    for name in metric_names[:20]:
        if ":" in name:
            parts = name.split(":")
            if parts[0] in ("bkmonitor", "custom", "bkdata"):
                parts = parts[1:]
            if len(parts) == 3:
                q_list.append(Q(result_table_id=f"{parts[0]}.{parts[1]}", metric_field=parts[2]))
            elif len(parts) == 2:
                q_list.append(Q(data_label=parts[0], metric_field=parts[1]))
        else:
            q_list.append(Q(metric_field=name))

    if not q_list:
        return
    rows = list(
        qs.filter(reduce(lambda a, b: a | b, q_list)).values("result_table_id", "data_source_label", "metric_field")[
            :50
        ]
    )
    for row in rows:
        if row["result_table_id"]:
            register_table(
                row["result_table_id"],
                source="promql_ast",
                source_detail=row["metric_field"],
                ds_label=row["data_source_label"],
            )


def _verify_related_tables_in_catalog(
    bk_biz_id: int,
    entries: list[dict[str, Any]],
    *,
    data_source_label: list[str] | None = None,
) -> list[dict[str, Any]]:
    if not entries:
        return []
    table_ids = [e["table_id"] for e in entries]
    qs = _base_time_series_queryset(bk_biz_id, data_source_label).filter(result_table_id__in=table_ids)
    counts: dict[str, int] = defaultdict(int)
    sources_seen: dict[str, str] = {}
    for row in (
        qs.order_by().values("result_table_id").annotate(metric_count=Count("id"), source=Min("data_source_label"))
    ):
        tid = row["result_table_id"]
        counts[tid] = row["metric_count"]
        sources_seen[tid] = row["source"]

    verified = []
    for entry in sorted(entries, key=lambda x: x["table_id"]):
        tid = entry["table_id"]
        cnt = counts.get(tid, 0)
        verified.append(
            {
                "table_id": tid,
                "data_source_label": entry["data_source_label"] or sources_seen.get(tid, ""),
                "source": entry["source"],
                "sources": entry["sources"],
                "source_details": entry["source_details"],
                "catalog_exists": cnt > 0,
                "metric_count": cnt if cnt > 0 else 0,
            }
        )
    return verified


def bind_entity_to_metric(
    metric: dict[str, Any],
    selected_entity: dict[str, Any] | None,
    *,
    extra_qualifiers: dict[str, str] | None = None,
    shared_dimensions: dict[str, str] | None = None,
    has_alert: bool = False,
    entity_resolution_status: str = "not_applicable",
    allowed_tables: set[str] | None = None,
) -> dict[str, Any]:
    """核验指标目录维度是否支持完整、不可放宽的实体身份；绝不静默丢弃必需身份过滤。"""
    dims = [d["id"] for d in (metric.get("dimensions") or []) if isinstance(d, dict) and d.get("id")]
    dim_set = set(dims)
    qualifiers = extra_qualifiers or {}
    shared = shared_dimensions or {}

    if not has_alert:
        return {
            "entity_bound": False,
            "scope": "catalog",
            "entity_ref": None,
            "applied_labels": {},
            "identity_group_by": [],
            "missing_labels": [],
            "unapplied_alert_labels": {},
            "scope_note": "",
        }

    if selected_entity is None:
        # 告警实体不完整、多实体歧义或仅有共享维度 -> 绝不伪造实体绑定。
        if entity_resolution_status == "ambiguous":
            note = "告警存在多个候选实体，请先通过 entity_ref 指定目标实体后再生成实体 PromQL。"
        elif entity_resolution_status == "incomplete":
            note = "告警实体身份字段不完整，禁止放宽身份过滤生成实体 PromQL。"
        else:
            note = "未能从原始告警提取完整主机/Pod 实体身份，仅提供目录候选。"
        matched_shared = {k: v for k, v in shared.items() if k in dim_set and PROMQL_LABEL_NAME.fullmatch(k)}
        return {
            "entity_bound": False,
            "scope": "shared_dimension" if matched_shared else "business",
            "entity_ref": None,
            "applied_labels": {},
            "identity_group_by": [],
            "missing_labels": [],
            "unapplied_alert_labels": dict(qualifiers),
            "scope_note": note,
        }

    etype = selected_entity["entity_type"]
    id_labels = selected_entity["identity_labels"]
    applied: dict[str, str] = {}
    missing: list[str] = []
    identity_group_by: list[str] = []

    if etype == "host":
        bound_host_id = "bk_host_id" in id_labels and "bk_host_id" in dim_set
        bound_bk_target = (
            "bk_target_ip" in id_labels
            and "bk_target_cloud_id" in id_labels
            and "bk_target_ip" in dim_set
            and "bk_target_cloud_id" in dim_set
        )
        bound_raw_ip_cloud = (
            "bk_target_ip" in id_labels
            and "bk_target_cloud_id" in id_labels
            and "ip" in dim_set
            and "bk_cloud_id" in dim_set
        )
        if bound_host_id:
            applied["bk_host_id"] = id_labels["bk_host_id"]
            identity_group_by.append("bk_host_id")
            if bound_bk_target:
                applied["bk_target_ip"] = id_labels["bk_target_ip"]
                applied["bk_target_cloud_id"] = id_labels["bk_target_cloud_id"]
        elif bound_bk_target:
            applied["bk_target_ip"] = id_labels["bk_target_ip"]
            applied["bk_target_cloud_id"] = id_labels["bk_target_cloud_id"]
            identity_group_by.extend(["bk_target_ip", "bk_target_cloud_id"])
        elif bound_raw_ip_cloud:
            applied["ip"] = id_labels["bk_target_ip"]
            applied["bk_cloud_id"] = id_labels["bk_target_cloud_id"]
            identity_group_by.extend(["ip", "bk_cloud_id"])
        else:
            if "bk_host_id" in id_labels and "bk_host_id" not in dim_set:
                missing.append("bk_host_id")
            if "bk_target_ip" in id_labels:
                if "bk_target_ip" not in dim_set and "ip" not in dim_set:
                    missing.append("bk_target_ip")
                if "bk_target_cloud_id" not in dim_set and "bk_cloud_id" not in dim_set:
                    missing.append("bk_target_cloud_id")

    elif etype == "k8s_pod":
        if "bcs_cluster_id" in dim_set:
            applied["bcs_cluster_id"] = id_labels["bcs_cluster_id"]
            identity_group_by.append("bcs_cluster_id")
        else:
            missing.append("bcs_cluster_id")

        if "namespace" in dim_set:
            applied["namespace"] = id_labels["namespace"]
            identity_group_by.append("namespace")
        else:
            missing.append("namespace")

        preferred = selected_entity.get("preferred_pod_key") or "pod"
        pod_candidates = [preferred, "pod" if preferred == "pod_name" else "pod_name"]
        matched_pod_key = next((k for k in pod_candidates if k in dim_set), None)
        if matched_pod_key:
            applied[matched_pod_key] = id_labels["pod"]
            identity_group_by.append(matched_pod_key)
        else:
            missing.append("pod|pod_name")

        if "uid" in id_labels:
            for uid_key in ("uid", "pod_uid"):
                if uid_key in dim_set:
                    applied[uid_key] = id_labels["uid"]
                    identity_group_by.append(uid_key)
                    break

    elif etype == "k8s_node":
        if "bcs_cluster_id" in dim_set:
            applied["bcs_cluster_id"] = id_labels["bcs_cluster_id"]
            identity_group_by.append("bcs_cluster_id")
        else:
            missing.append("bcs_cluster_id")
        preferred_node = selected_entity.get("preferred_node_key") or "node"
        node_candidates = [preferred_node, "node" if preferred_node == "node_name" else "node_name"]
        matched_node_key = next((k for k in node_candidates if k in dim_set), None)
        if matched_node_key:
            applied[matched_node_key] = id_labels["node"]
            identity_group_by.append(matched_node_key)
        else:
            missing.append("node|node_name")

    elif etype == "k8s_workload":
        for key in ("bcs_cluster_id", "namespace"):
            if key in dim_set:
                applied[key] = id_labels[key]
                identity_group_by.append(key)
            else:
                missing.append(key)
        matched_wl_key = next((k for k in ("workload_name", "workload") if k in dim_set), None)
        if matched_wl_key:
            applied[matched_wl_key] = id_labels["workload_name"]
            identity_group_by.append(matched_wl_key)
        else:
            missing.append("workload_name")
        if "workload_kind" in id_labels and "workload_kind" in dim_set:
            applied["workload_kind"] = id_labels["workload_kind"]

    elif etype == "k8s_service":
        for key in ("bcs_cluster_id", "namespace"):
            if key in dim_set:
                applied[key] = id_labels[key]
                identity_group_by.append(key)
            else:
                missing.append(key)
        matched_svc = next((k for k in ("service", "service_name") if k in dim_set), None)
        if matched_svc:
            applied[matched_svc] = id_labels["service"]
            identity_group_by.append(matched_svc)
        else:
            missing.append("service|service_name")

    elif etype == "apm_service":
        # APM 指标表本身按应用隔离；既要校验 service_name 维度，也要防止跨应用串表绑定。
        if "service_name" in dim_set:
            applied["service_name"] = id_labels["service_name"]
            identity_group_by.append("service_name")
        else:
            missing.append("service_name")

        app_name = id_labels["app_name"]
        rt = metric.get("result_table_id") or ""
        table_app = _extract_apm_table_app_name(rt)
        in_allowed_tables = allowed_tables is not None and rt in allowed_tables

        # 若已解析出当前 APM 应用的权威结果表集合，但该指标不在其中，则禁止跨应用绑定；
        # 若表名本身归属其他 APM 应用（bkapm_metric_<other>），同样禁止绑定。
        if allowed_tables is not None and rt and not in_allowed_tables:
            missing.append("app_name")
        elif table_app is not None and table_app != app_name and not in_allowed_tables:
            missing.append("app_name")
        elif "app_name" in dim_set:
            applied["app_name"] = app_name
            identity_group_by.append("app_name")
        elif not in_allowed_tables and table_app != app_name:
            missing.append("app_name")

    if missing:
        matched_shared = {k: v for k, v in shared.items() if k in dim_set and PROMQL_LABEL_NAME.fullmatch(k)}
        return {
            "entity_bound": False,
            "scope": "shared_dimension" if matched_shared else "business",
            "entity_ref": None,
            "applied_labels": {},
            "identity_group_by": [],
            "missing_labels": missing,
            "unapplied_alert_labels": dict(qualifiers),
            "scope_note": (
                f"该指标缺少实体身份维度({', '.join(missing)})，仅代表业务或共享维度范围，不能直接归因到当前告警实体。"
            ),
        }

    # 实体身份已完整满足：附加兼容的资源/数据源限定维度，记录未应用的原始限定维度。
    unapplied: dict[str, str] = {}
    for k, v in qualifiers.items():
        if k in applied:
            continue
        if k in dim_set and PROMQL_LABEL_NAME.fullmatch(k):
            applied[k] = v
            if k == "bk_data_id" and k not in identity_group_by:
                identity_group_by.append(k)
        else:
            unapplied[k] = v

    return {
        "entity_bound": True,
        "scope": "entity",
        "entity_ref": selected_entity["entity_ref"],
        "applied_labels": applied,
        "identity_group_by": identity_group_by,
        "missing_labels": [],
        "unapplied_alert_labels": unapplied,
        "scope_note": "",
    }


def build_diagnostic_templates(
    metric: dict[str, Any],
    binding: dict[str, Any],
    *,
    step: str = "1m",
    rate_window: str = "5m",
    include_all_templates: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """构造合法的 PromQL 模板；告警模式下非实体绑定候选不输出可伪装成实体指标的模板。"""
    promql_name = metric.get("promql_metric") or ""
    if not promql_name:
        return [], 0

    scope = binding["scope"]
    entity_bound = binding["entity_bound"]

    # 告警诊断模式下，作用域不足（业务级/共享维度/实体未绑定）时不输出伪装成实体指标的可执行模板。
    if scope in ("business", "shared_dimension") and not entity_bound:
        return [], 0

    dimensions = [d["id"] for d in (metric.get("dimensions") or []) if isinstance(d, dict) and d.get("id")]
    applied_labels = binding["applied_labels"] if entity_bound else {}
    selector = format_promql_selector(promql_name, applied_labels)

    # 保留实体身份维度，绝不在默认聚合中丢失实体范围。
    if entity_bound:
        group_by = list(dict.fromkeys(binding["identity_group_by"]))
    else:
        group_by = [d for d in (metric.get("default_dimensions") or []) if d in dimensions and d != "le"][:2]
        group_by = group_by or [d for d in GROUP_BY_CANDIDATES if d in dimensions][:1]

    metric_type, _ = infer_metric_type_with_source(metric)

    def agg(op: str, expr: str, labels: list[str] = group_by) -> str:
        return f"{op} by ({', '.join(labels)}) ({expr})" if labels else f"{op}({expr})"

    all_templates: list[dict[str, Any]] = []
    # 无实体过滤且按维度分组时（scope=catalog），优先输出 topk(10, ...) 防止全业务大基数曲线撑爆调用方上下文。
    prefer_top10 = not entity_bound and bool(group_by)

    if metric_type == "histogram":
        if prefer_top10:
            p99_expr = f"histogram_quantile(0.99, {agg('sum', f'rate({selector}[{rate_window}])', ['le', *group_by])})"
            all_templates.append(
                {
                    "name": "top10",
                    "description": "P99 分位值最高的 10 个",
                    "promql": f"topk(10, {p99_expr})",
                    "scope": scope,
                    "entity_scoped": False,
                    "recommended_step": step,
                    "rate_window": rate_window,
                    "verification_selector": selector,
                }
            )
        for quantile in (99, 95):
            all_templates.append(
                {
                    "name": f"p{quantile}",
                    "description": f"P{quantile} 分位值",
                    "promql": (
                        f"histogram_quantile(0.{quantile}, "
                        f"{agg('sum', f'rate({selector}[{rate_window}])', ['le', *group_by])})"
                    ),
                    "scope": scope,
                    "entity_scoped": entity_bound,
                    "recommended_step": step,
                    "rate_window": rate_window,
                    "verification_selector": selector,
                }
            )
    elif metric_type == "counter":
        rate_expr = agg("sum", f"rate({selector}[{rate_window}])")
        if prefer_top10:
            all_templates.append(
                {
                    "name": "top10",
                    "description": "每秒速率最高的 10 个",
                    "promql": f"topk(10, {rate_expr})",
                    "scope": scope,
                    "entity_scoped": False,
                    "recommended_step": step,
                    "rate_window": rate_window,
                    "verification_selector": selector,
                }
            )
        all_templates.append(
            {
                "name": "rate",
                "description": "每秒速率",
                "promql": rate_expr,
                "scope": scope,
                "entity_scoped": entity_bound,
                "recommended_step": step,
                "rate_window": rate_window,
                "verification_selector": selector,
            }
        )
        all_templates.append(
            {
                "name": "increase",
                "description": f"{rate_window} 窗口增量",
                "promql": agg("sum", f"increase({selector}[{rate_window}])"),
                "scope": scope,
                "entity_scoped": entity_bound,
                "recommended_step": step,
                "rate_window": rate_window,
                "verification_selector": selector,
            }
        )
    else:
        if prefer_top10:
            all_templates.append(
                {
                    "name": "top10",
                    "description": "最高的 10 个",
                    "promql": f"topk(10, {agg('avg', selector)})",
                    "scope": scope,
                    "entity_scoped": False,
                    "recommended_step": step,
                    "rate_window": None,
                    "verification_selector": selector,
                }
            )
        all_templates.append(
            {
                "name": "avg",
                "description": "平均值",
                "promql": agg("avg", selector),
                "scope": scope,
                "entity_scoped": entity_bound,
                "recommended_step": step,
                "rate_window": None,
                "verification_selector": selector,
            }
        )
        all_templates.append(
            {
                "name": "max",
                "description": "最大值",
                "promql": agg("max", selector),
                "scope": scope,
                "entity_scoped": entity_bound,
                "recommended_step": step,
                "rate_window": None,
                "verification_selector": selector,
            }
        )
        if entity_bound:
            all_templates.append(
                {
                    "name": "raw",
                    "description": "实体原始序列（用于核验序列标签与身份）",
                    "promql": selector,
                    "scope": scope,
                    "entity_scoped": True,
                    "recommended_step": step,
                    "rate_window": None,
                    "verification_selector": selector,
                }
            )

    total_count = len(all_templates)
    if include_all_templates:
        return all_templates, total_count
    return all_templates[:1], total_count


def _format_candidate(
    item: dict[str, Any],
    *,
    source: str,
    category: str,
    binding: dict[str, Any],
    match_info: dict[str, Any],
    step: str,
    rate_window: str,
    include_all_templates: bool,
) -> dict[str, Any]:
    metric_type, type_source = infer_metric_type_with_source(item)
    templates, available_count = build_diagnostic_templates(
        item,
        binding,
        step=step,
        rate_window=rate_window,
        include_all_templates=include_all_templates,
    )
    candidate = {field: item.get(field, "") for field in METRIC_FIELDS}
    candidate.update(
        {
            "dimensions": [d["id"] for d in (item.get("dimensions") or []) if isinstance(d, dict) and d.get("id")],
            "metric_type": metric_type,
            "metric_type_source": type_source,
            "source": source,
            "category": category,
            "scope": binding["scope"],
            "entity_ref": binding["entity_ref"],
            "applied_labels": binding["applied_labels"],
            "missing_labels": binding["missing_labels"],
            "unapplied_alert_labels": binding["unapplied_alert_labels"],
            "match_info": match_info,
            "templates": templates,
            "available_template_count": available_count,
            "verification_status": "catalog_entity_bound" if binding["entity_bound"] else "catalog_only",
            "probe_status": "not_probed",
            "scope_note": binding["scope_note"],
        }
    )
    return candidate


def _group_envelope(
    items: list[dict[str, Any]],
    *,
    total: int | None,
    has_more: bool,
    truncated: bool,
    truncation_reason: str = "",
) -> dict[str, Any]:
    return {
        "items": items,
        "returned_count": len(items),
        "total": total,
        "has_more": has_more,
        "truncated": truncated,
        "truncation_reason": truncation_reason,
    }


def _fetch_metric_items(bk_biz_id: int, queryset) -> list[dict[str, Any]]:
    return GetMetricListV2Resource.get_metric_list(bk_biz_id, queryset)


def _fetch_trigger_metrics(
    bk_biz_id: int,
    trigger_metric_ids: list[str],
    data_source_label: list[str],
    limit: int,
) -> tuple[list[dict[str, Any]], int]:
    if not trigger_metric_ids:
        return [], 0
    selector = GetMetricListV2Resource
    query = selector().validate_request_data(
        {
            "bk_biz_id": bk_biz_id,
            "data_type_label": DataTypeLabel.TIME_SERIES,
            "data_source_label": data_source_label,
            "conditions": [{"key": "metric_id", "value": trigger_metric_ids}],
        }
    )
    qs = MetricListCache.objects.filter(bk_tenant_id=get_request_tenant_id(), bk_biz_id__in=[0, bk_biz_id])
    qs = selector.filter_by_conditions(qs, query)
    qs = selector.data_type_filter(qs, query)
    qs = selector.data_source_filter(qs, query)
    total = qs.count()
    items = _fetch_metric_items(bk_biz_id, qs[:limit])
    return items, total


def _fetch_alert_object_candidates(
    bk_biz_id: int,
    selected_entity: dict[str, Any] | None,
    *,
    trigger_metric_ids: set[str],
    related_tables: list[dict[str, Any]],
    data_source_label: list[str],
    extra_qualifiers: dict[str, str],
    shared_dimensions: dict[str, str],
    limit: int,
    step: str,
    rate_window: str,
    include_all_templates: bool,
) -> dict[str, Any]:
    """无关键词/无表时，按完整实体身份发现非触发的内置系统/K8s指标与关联表业务指标。"""
    if selected_entity is None:
        return _group_envelope([], total=0, has_more=False, truncated=False)

    etype = selected_entity["entity_type"]
    base_qs = _base_time_series_queryset(bk_biz_id, data_source_label)
    seen_metric_ids = set(trigger_metric_ids)
    candidates: list[dict[str, Any]] = []
    verified_tables = [t["table_id"] for t in related_tables if t.get("catalog_exists")][:MAX_RELATED_TABLES_SCAN]
    apm_allowed_tables = set(verified_tables) if etype == "apm_service" and verified_tables else None

    # 1. 内置实体诊断指标目录（Cost Tier 2）
    builtin_specs = BUILTIN_ENTITY_METRICS.get(etype) or []
    builtin_q_list: list[Q] = []
    builtin_category_map: dict[tuple[str, str], str] = {}
    builtin_field_category: dict[str, str] = {}
    for spec in builtin_specs:
        rt = spec.get("result_table_id")
        mf = spec["metric_field"]
        if rt:
            builtin_q_list.append(Q(result_table_id=rt, metric_field=mf))
            builtin_category_map[(rt, mf)] = spec["category"]
        else:
            builtin_q_list.append(Q(metric_field=mf))
            builtin_field_category[mf] = spec["category"]

    # APM 指标表按应用严格隔离：内置指标仅在当前应用的权威关联表内检索，无关联表时禁止扫同业务其他 APM 应用表。
    skip_unscoped_apm_builtin = etype == "apm_service" and not verified_tables
    if builtin_q_list and not skip_unscoped_apm_builtin:
        builtin_base_qs = base_qs.filter(result_table_id__in=verified_tables) if etype == "apm_service" else base_qs
        builtin_qs = builtin_base_qs.filter(reduce(lambda a, b: a | b, builtin_q_list)).order_by(
            "-use_frequency", "id"
        )[:MAX_CATALOG_SCAN]
        builtin_items = _fetch_metric_items(bk_biz_id, builtin_qs)
        for item in builtin_items:
            mid = item.get("metric_id") or ""
            if mid in seen_metric_ids:
                continue
            binding = bind_entity_to_metric(
                item,
                selected_entity,
                extra_qualifiers=extra_qualifiers,
                shared_dimensions=shared_dimensions,
                has_alert=True,
                entity_resolution_status="resolved",
                allowed_tables=apm_allowed_tables,
            )
            if not binding["entity_bound"]:
                continue
            seen_metric_ids.add(mid)
            cat = builtin_category_map.get(
                (item.get("result_table_id", ""), item.get("metric_field", "")),
                builtin_field_category.get(item.get("metric_field", ""), "system"),
            )
            candidates.append(
                _format_candidate(
                    item,
                    source="builtin_entity_catalog",
                    category=cat,
                    binding=binding,
                    match_info={"match_type": "entity_builtin_profile", "entity_type": etype},
                    step=step,
                    rate_window=rate_window,
                    include_all_templates=include_all_templates,
                )
            )

    # 2. 关联结果表中的其他非触发指标（Cost Tier 1：区分业务/自定义表与内置系统指标）
    if verified_tables:
        rt_qs = base_qs.filter(result_table_id__in=verified_tables).order_by("-use_frequency", "id")[:MAX_CATALOG_SCAN]
        rt_items = _fetch_metric_items(bk_biz_id, rt_qs)
        for item in rt_items:
            mid = item.get("metric_id") or ""
            if mid in seen_metric_ids:
                continue
            binding = bind_entity_to_metric(
                item,
                selected_entity,
                extra_qualifiers=extra_qualifiers,
                shared_dimensions=shared_dimensions,
                has_alert=True,
                entity_resolution_status="resolved",
                allowed_tables=apm_allowed_tables,
            )
            if not binding["entity_bound"]:
                continue
            seen_metric_ids.add(mid)
            cat = "system" if (item.get("result_table_id") or "").startswith("system.") else "business"
            candidates.append(
                _format_candidate(
                    item,
                    source="related_table_catalog",
                    category=cat,
                    binding=binding,
                    match_info={"match_type": "related_table_entity_metric", "table_id": item.get("result_table_id")},
                    step=step,
                    rate_window=rate_window,
                    include_all_templates=include_all_templates,
                )
            )

    # 稳定排序：内置系统/K8s指标优先，其次关联表业务指标，再按稳定 metric_id。
    source_rank = {"builtin_entity_catalog": 0, "related_table_catalog": 1}
    candidates.sort(key=lambda c: (source_rank.get(c["source"], 9), c["metric_id"], c["result_table_id"]))

    total = len(candidates)
    trimmed = candidates[:limit]
    has_more = total > limit
    return _group_envelope(
        trimmed,
        total=total,
        has_more=has_more,
        truncated=has_more,
        truncation_reason="candidate_limit" if has_more else "",
    )


def _split_keyword_terms(keyword: str) -> tuple[list[str], bool]:
    raw_terms = [t.strip() for t in re.split(r"\s+", keyword.strip()) if t.strip()]
    deduped: list[str] = []
    seen: set[str] = set()
    for term in raw_terms:
        low = term.lower()
        if low not in seen:
            seen.add(low)
            deduped.append(term)
    if len(deduped) > MAX_KEYWORD_TERMS:
        return deduped[:MAX_KEYWORD_TERMS], True
    return deduped, False


def _match_terms_against_item(
    item: dict[str, Any],
    raw_keyword: str,
    terms: list[str],
    *,
    allow_synonyms: bool = True,
) -> tuple[tuple[int, int, str, str] | None, dict[str, Any]]:
    """对单条指标执行精确、多词跨字段（含描述）和受控同义扩展打分，返回稳定排序键与匹配依据。"""
    kw_lower = raw_keyword.strip().lower()
    metric_id = str(item.get("metric_id") or "")
    promql_metric = str(item.get("promql_metric") or "")
    field_map = {
        "metric_field": str(item.get("metric_field") or ""),
        "metric_field_name": str(item.get("metric_field_name") or ""),
        "result_table_id": str(item.get("result_table_id") or ""),
        "result_table_name": str(item.get("result_table_name") or ""),
        "data_label": str(item.get("data_label") or ""),
        "related_name": str(item.get("related_name") or ""),
        "description": str(item.get("description") or ""),
    }
    lower_map = {k: v.lower() for k, v in field_map.items()}
    stable_id = metric_id or f"{field_map['result_table_id']}.{field_map['metric_field']}"

    # 精确通道优先：metric_id / promql_metric / metric_field
    if kw_lower and kw_lower == metric_id.lower():
        return (0, 0, stable_id, field_map["metric_field"]), {
            "match_type": "exact_id",
            "matched_terms": [raw_keyword.strip()],
            "matched_fields": {raw_keyword.strip(): ["metric_id"]},
            "synonym_expansions": [],
        }
    if kw_lower and kw_lower == promql_metric.lower():
        return (1, 0, stable_id, field_map["metric_field"]), {
            "match_type": "exact_promql",
            "matched_terms": [raw_keyword.strip()],
            "matched_fields": {raw_keyword.strip(): ["promql_metric"]},
            "synonym_expansions": [],
        }
    if kw_lower and kw_lower == lower_map["metric_field"]:
        return (2, 0, stable_id, field_map["metric_field"]), {
            "match_type": "exact_field",
            "matched_terms": [raw_keyword.strip()],
            "matched_fields": {raw_keyword.strip(): ["metric_field"]},
            "synonym_expansions": [],
        }

    # 多词跨字段 AND 匹配（含 description）
    matched_fields: dict[str, list[str]] = {}
    unmatched_terms: list[str] = []
    for term in terms:
        t_low = term.lower()
        hits = [fname for fname, text in lower_map.items() if t_low in text]
        if hits:
            matched_fields[term] = hits
        else:
            unmatched_terms.append(term)

    if not unmatched_terms:
        is_prefix = len(terms) == 1 and lower_map["metric_field"].startswith(terms[0].lower())
        tier = 3 if is_prefix else 4
        # 字段特异性：命中 metric_field 优于 metric_field_name / 表名 / 描述
        field_priority = (
            0
            if any("metric_field" in f for f in matched_fields.values())
            else (1 if any("metric_field_name" in f or "result_table_id" in f for f in matched_fields.values()) else 2)
        )
        return (tier, field_priority, stable_id, field_map["metric_field"]), {
            "match_type": "prefix" if is_prefix else "all_terms",
            "matched_terms": list(terms),
            "matched_fields": matched_fields,
            "synonym_expansions": [],
        }

    if not allow_synonyms:
        return None, {}

    # 同义/关联词扩展（仅填补未直接命中的词，且独立排序在直接命中之后）
    synonym_hits: list[dict[str, str]] = []
    for term in unmatched_terms:
        expansions = SYNONYM_EXPANSIONS.get(term.lower()) or []
        found_syn = False
        for syn_word, semantic_note in expansions:
            hits = [fname for fname, text in lower_map.items() if syn_word in text]
            if hits:
                matched_fields[syn_word] = hits
                synonym_hits.append(
                    {
                        "from_term": term,
                        "expanded_to": syn_word,
                        "semantic_note": semantic_note,
                    }
                )
                found_syn = True
                break
        if not found_syn:
            return None, {}

    return (5, 0, stable_id, field_map["metric_field"]), {
        "match_type": "synonym_expanded",
        "matched_terms": [t for t in terms if t not in unmatched_terms],
        "matched_fields": matched_fields,
        "synonym_expansions": synonym_hits,
    }


def _build_exact_channel_q(raw_keyword: str) -> Q | None:
    query = raw_keyword.strip()
    if not query:
        return None
    q_list: list[Q] = []
    if ":" in query:
        fields = [f.strip() for f in query.split(":") if f.strip()]
        if fields and fields[0] in ("custom", "bkmonitor", "bkdata"):
            fields = fields[1:]
        if len(fields) == 3:
            q_list.append(Q(result_table_id=f"{fields[0]}.{fields[1]}", metric_field__icontains=fields[2]))
        elif len(fields) == 2:
            q_list.append(Q(data_label=fields[0], metric_field__icontains=fields[1]))
    elif "." in query:
        parts = [p.strip() for p in query.split(".") if p.strip()]
        if len(parts) == 2:
            q_list.append(Q(data_label=parts[0], metric_field__icontains=parts[1]))
            q_list.append(Q(result_table_id=parts[0], metric_field__icontains=parts[1]))
        elif len(parts) >= 3:
            try:
                parsed = parse_metric_id(query)
            except (IndexError, ValueError):
                parsed = {}
            if parsed.get("result_table_id") and parsed.get("metric_field"):
                q_list.append(Q(result_table_id=parsed["result_table_id"], metric_field=parsed["metric_field"]))
            q_list.append(Q(result_table_id=".".join(parts[:2]), metric_field__icontains=".".join(parts[2:])))
    return reduce(lambda a, b: a | b, q_list) if q_list else None


def _search_keyword_candidates(
    bk_biz_id: int,
    *,
    keyword: str,
    terms: list[str],
    keyword_truncated: bool,
    data_source_label: list[str],
    selected_entity: dict[str, Any] | None,
    extra_qualifiers: dict[str, str],
    shared_dimensions: dict[str, str],
    has_alert: bool,
    entity_resolution_status: str,
    limit: int,
    step: str,
    rate_window: str,
    include_all_templates: bool,
    allowed_tables: set[str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """多词跨字段受控召回：SQL 只在短/索引字段上做有界预筛，绝不对 description 无条件全表扫描。"""
    base_qs = _base_time_series_queryset(bk_biz_id, data_source_label)

    # 收集 SQL 预筛词项（原始词 + 同义扩展词），仅查 SHORT_SEARCH_FIELDS 和精确通道。
    sql_terms = list(terms)
    for t in terms:
        for syn_word, _ in SYNONYM_EXPANSIONS.get(t.lower()) or []:
            if syn_word not in sql_terms:
                sql_terms.append(syn_word)

    short_q_list: list[Q] = []
    exact_q = _build_exact_channel_q(keyword)
    if exact_q is not None:
        short_q_list.append(exact_q)
    for term in sql_terms:
        for field in SHORT_SEARCH_FIELDS:
            short_q_list.append(Q(**{f"{field}__icontains": term}))

    if not short_q_list:
        return _group_envelope([], total=0, has_more=False, truncated=keyword_truncated), []

    filtered_qs = base_qs.filter(reduce(lambda a, b: a | b, short_q_list)).order_by("-use_frequency", "id")
    # 多取 1 条检测是否触及扫描预算上限，触及上限时不报伪精确总数。
    rows = list(filtered_qs[: MAX_CATALOG_SCAN + 1])
    scan_truncated = len(rows) > MAX_CATALOG_SCAN
    if scan_truncated:
        rows = rows[:MAX_CATALOG_SCAN]

    metric_items = _fetch_metric_items(bk_biz_id, rows) if rows else []

    scored: list[tuple[tuple, dict[str, Any]]] = []
    synonyms_used_map: dict[tuple[str, str], dict[str, str]] = {}

    for item in metric_items:
        score_key, match_info = _match_terms_against_item(item, keyword, terms, allow_synonyms=True)
        if score_key is None:
            continue
        binding = bind_entity_to_metric(
            item,
            selected_entity,
            extra_qualifiers=extra_qualifiers,
            shared_dimensions=shared_dimensions,
            has_alert=has_alert,
            entity_resolution_status=entity_resolution_status,
            allowed_tables=allowed_tables,
        )
        candidate = _format_candidate(
            item,
            source="keyword_catalog",
            category="system" if (item.get("result_table_id") or "").startswith("system.") else "business",
            binding=binding,
            match_info=match_info,
            step=step,
            rate_window=rate_window,
            include_all_templates=include_all_templates,
        )
        for syn in match_info.get("synonym_expansions") or []:
            synonyms_used_map[(syn["from_term"], syn["expanded_to"])] = syn

        # 排序：匹配档位（精确/多词 > 同义扩展） -> 实体可绑定优先 -> 字段特异性 -> 使用频次 -> 稳定 ID
        tier, field_prio, stable_id, mfield = score_key
        entity_rank = 0 if binding["entity_bound"] else 1
        use_freq = int(item.get("use_frequency") or 0)
        scored.append(((tier, entity_rank, field_prio, -use_freq, stable_id, mfield), candidate))

    scored.sort(key=lambda pair: pair[0])
    all_candidates = [pair[1] for pair in scored]
    trimmed = all_candidates[:limit]

    has_more = len(all_candidates) > limit or scan_truncated
    truncated = scan_truncated or len(all_candidates) > limit or keyword_truncated
    if scan_truncated:
        truncation_reason = "catalog_scan_limit"
        total: int | None = None
    elif len(all_candidates) > limit:
        truncation_reason = "candidate_limit"
        total = len(all_candidates)
    elif keyword_truncated:
        truncation_reason = "term_limit"
        total = len(all_candidates)
    else:
        truncation_reason = ""
        total = len(all_candidates)

    return (
        _group_envelope(
            trimmed,
            total=total,
            has_more=has_more,
            truncated=truncated,
            truncation_reason=truncation_reason,
        ),
        list(synonyms_used_map.values()),
    )


def _is_known_empty_table_in_biz(bk_biz_id: int, table_id: str) -> bool:
    """确认无缓存指标的结果表是否属于当前租户/业务或平台公开表；跨业务表一律视为未知。"""
    bk_tenant_id = get_request_tenant_id()
    group = TimeSeriesGroup.objects.filter(
        bk_tenant_id=bk_tenant_id,
        table_id=table_id,
        is_delete=False,
    ).first()
    if group is None:
        return False
    if int(group.bk_biz_id) == int(bk_biz_id):
        return True
    return DataSource.objects.filter(
        bk_tenant_id=bk_tenant_id,
        bk_data_id=group.bk_data_id,
        is_platform_data_id=True,
    ).exists()


def _search_table_candidates(
    bk_biz_id: int,
    *,
    table_id: str,
    keyword: str,
    terms: list[str],
    keyword_truncated: bool,
    data_source_label: list[str],
    selected_entity: dict[str, Any] | None,
    extra_qualifiers: dict[str, str],
    shared_dimensions: dict[str, str],
    has_alert: bool,
    entity_resolution_status: str,
    limit: int,
    step: str,
    rate_window: str,
    include_all_templates: bool,
    allowed_tables: set[str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """严格表内过滤：仅列当前空间可见表的真实指标字段，跨空间/未知表不返回任何结构。"""
    # 先核验该表在当前租户与业务空间是否可见（不带 keyword，但遵守 data_source_label）
    table_qs = _base_time_series_queryset(bk_biz_id, data_source_label).filter(result_table_id=table_id)
    rows = list(table_qs.order_by("-use_frequency", "id")[: MAX_CATALOG_SCAN + 1])
    scan_truncated = len(rows) > MAX_CATALOG_SCAN
    if scan_truncated:
        rows = rows[:MAX_CATALOG_SCAN]

    if not rows:
        # 若传了 data_source_label，再确认不带 data_source_label 时表本身是否属于本业务但被数据源过滤掉。
        if data_source_label and _base_time_series_queryset(bk_biz_id, None).filter(result_table_id=table_id).exists():
            table_status = "empty_for_data_source"
        elif _is_known_empty_table_in_biz(bk_biz_id, table_id):
            table_status = "known_empty_table"
        else:
            table_status = "unknown_or_inaccessible_table"
        envelope = _group_envelope([], total=0, has_more=False, truncated=False)
        envelope.update({"table_id": table_id, "table_status": table_status})
        return envelope, []

    metric_items = _fetch_metric_items(bk_biz_id, rows)
    scored: list[tuple[tuple, dict[str, Any]]] = []
    synonyms_used_map: dict[tuple[str, str], dict[str, str]] = {}

    for item in metric_items:
        if terms:
            score_key, match_info = _match_terms_against_item(item, keyword, terms, allow_synonyms=True)
            if score_key is None:
                continue
        else:
            stable_id = str(item.get("metric_id") or item.get("metric_field") or "")
            score_key = (0, 0, stable_id, str(item.get("metric_field") or ""))
            match_info = {"match_type": "table_member", "table_id": table_id}

        binding = bind_entity_to_metric(
            item,
            selected_entity,
            extra_qualifiers=extra_qualifiers,
            shared_dimensions=shared_dimensions,
            has_alert=has_alert,
            entity_resolution_status=entity_resolution_status,
            allowed_tables=allowed_tables,
        )
        candidate = _format_candidate(
            item,
            source="table_catalog",
            category="system" if table_id.startswith("system.") else "business",
            binding=binding,
            match_info=match_info,
            step=step,
            rate_window=rate_window,
            include_all_templates=include_all_templates,
        )
        for syn in match_info.get("synonym_expansions") or []:
            synonyms_used_map[(syn["from_term"], syn["expanded_to"])] = syn

        tier, field_prio, stable_id, mfield = score_key
        entity_rank = 0 if binding["entity_bound"] else 1
        use_freq = int(item.get("use_frequency") or 0)
        scored.append(((tier, entity_rank, field_prio, -use_freq, stable_id, mfield), candidate))

    scored.sort(key=lambda pair: pair[0])
    all_candidates = [pair[1] for pair in scored]
    trimmed = all_candidates[:limit]

    has_more = len(all_candidates) > limit or scan_truncated
    truncated = scan_truncated or len(all_candidates) > limit or keyword_truncated
    if not all_candidates and terms:
        table_status = "no_keyword_match_in_table"
    elif truncated:
        table_status = "partial"
    else:
        table_status = "ok"

    truncation_reason = (
        "catalog_scan_limit"
        if scan_truncated
        else ("candidate_limit" if len(all_candidates) > limit else ("term_limit" if keyword_truncated else ""))
    )
    envelope = _group_envelope(
        trimmed,
        total=None if scan_truncated else len(all_candidates),
        has_more=has_more,
        truncated=truncated,
        truncation_reason=truncation_reason,
    )
    envelope.update({"table_id": table_id, "table_status": table_status})
    return envelope, list(synonyms_used_map.values())


def execute_diagnostic_find_metrics(
    params: dict[str, Any],
    *,
    permission_cls=Permission,
    ensure_alert_fn=ensure_alert_belongs_to_biz,
    now_fn=time.time,
) -> dict[str, Any]:
    """执行 find_metrics(mode='diagnostic') 第一期只读诊断流程（默认不执行主动曲线探测）。"""
    bk_biz_id = params["bk_biz_id"]
    keyword = (params.get("keyword") or "").strip()
    table_id = (params.get("table_id") or "").strip()
    alert_id = (params.get("alert_id") or "").strip()
    data_source_label = list(params.get("data_source_label") or [])
    candidate_limit = int(params.get("candidate_limit") or DEFAULT_CANDIDATE_LIMIT)
    include_all_templates = bool(params.get("include_all_templates", False))
    window_page = int(params.get("window_page") or 1)
    requested_entity_ref = (params.get("entity_ref") or "").strip()

    if not any((alert_id, keyword, table_id)):
        raise ValidationError({"mode": "diagnostic 模式至少需要提供 alert_id、keyword 或 table_id 之一。"})

    # 决定三条原图路径（三参数同传仍为严格表内过滤，绝不并行扫三路）。
    if table_id:
        branch = "table_filter"
    elif keyword:
        branch = "keyword_search"
    else:
        branch = "alert_only"

    terms, keyword_truncated = _split_keyword_terms(keyword) if keyword else ([], False)

    alert_info = None
    entities: list[dict[str, Any]] = []
    entity_resolution: dict[str, Any] = {
        "status": "not_applicable",
        "selected_entity_ref": None,
        "missing_keys": [],
        "candidate_count": 0,
    }
    selected_entity: dict[str, Any] | None = None
    extra_qualifiers: dict[str, str] = {}
    shared_dimensions: dict[str, str] = {}
    strategy_promqls: list[dict[str, Any]] = []
    related_tables: list[dict[str, Any]] = []
    trigger_group = _group_envelope([], total=0, has_more=False, truncated=False)
    alert_object_group = _group_envelope([], total=0, has_more=False, truncated=False)
    keyword_group = _group_envelope([], total=0, has_more=False, truncated=False)
    table_group = {
        **_group_envelope([], total=0, has_more=False, truncated=False),
        "table_id": table_id,
        "table_status": "not_requested",
    }
    synonyms_used: list[dict[str, str]] = []

    default_step = "1m"
    default_rate_window = "5m"

    if alert_id:
        # 严格权限检查先于告警读取与任何目录探测，无权或 IAM 异常绝不泄露任何数据。
        ensure_alert_access_strict(bk_biz_id, permission_cls=permission_cls)
        alert_doc = ensure_alert_fn(bk_biz_id, alert_id)
        if settings.ENABLE_MULTI_TENANT_MODE:
            tenant = get_request_tenant_id()
            if not tenant or getattr(alert_doc, "bk_tenant_id", None) != tenant:
                raise PermissionDenied("无权读取该告警。")

        window_plan = build_fault_window_plan(
            begin_time=alert_doc.begin_time,
            end_time=getattr(alert_doc, "end_time", None),
            now=int(now_fn()),
            window_page=window_page,
        )
        first_seg = (window_plan["analysis_window"]["segments"] or [{}])[0]
        default_step = first_seg.get("recommended_step", "1m")
        default_rate_window = first_seg.get("recommended_rate_window", "5m")

        extracted = extract_alert_entities(alert_doc)
        selected_entity, entity_resolution = resolve_selected_entity(extracted, requested_entity_ref)
        extra_qualifiers = extracted["extra_qualifiers"]
        shared_dimensions = extracted["shared_dimensions"]
        entities = [
            {
                "entity_ref": e["entity_ref"],
                "entity_type": e["entity_type"],
                "identity_complete": e["identity_complete"],
                "missing_keys": e["missing_keys"],
                "identity_labels": e["identity_labels"],
                "identity_notes": e["identity_notes"],
                "selected": selected_entity is not None and e["entity_ref"] == selected_entity["entity_ref"],
            }
            for e in extracted["entities"]
        ]

        snapshot = extract_strategy_snapshot(
            bk_biz_id,
            alert_doc,
            extracted,
            data_source_label=data_source_label,
        )
        strategy_promqls = snapshot["strategy_promqls"]
        related_tables = snapshot["related_tables"]
        trigger_metric_ids = snapshot["trigger_metric_ids"]

        alert_info = {
            "alert_id": str(alert_doc.id),
            "alert_name": alert_doc.alert_name,
            "strategy_id": alert_doc.strategy_id,
            "metric_ids": trigger_metric_ids,
            "strategy_data_sources": snapshot["strategy_data_sources"],
            "related_tables": [t["table_id"] for t in related_tables],
            "label_filters": extracted["label_filters"],
            "shared_dimensions": shared_dimensions,
            "time_range": window_plan["legacy_time_range"],
            "analysis_window": window_plan["analysis_window"],
            "probe_window": window_plan["probe_window"],
        }

        apm_trigger_allowed_tables = (
            {t["table_id"] for t in related_tables if t.get("catalog_exists")}
            if selected_entity and selected_entity.get("entity_type") == "apm_service" and related_tables
            else None
        )

        # 触发指标在 alert_only 路径始终解析；有触发指标时也便于定位根因起点。
        if branch == "alert_only":
            trigger_items, trigger_total = _fetch_trigger_metrics(
                bk_biz_id,
                trigger_metric_ids,
                data_source_label,
                candidate_limit,
            )
            formatted_triggers = []
            for item in trigger_items:
                binding = bind_entity_to_metric(
                    item,
                    selected_entity,
                    extra_qualifiers=extra_qualifiers,
                    shared_dimensions=shared_dimensions,
                    has_alert=True,
                    entity_resolution_status=entity_resolution["status"],
                    allowed_tables=apm_trigger_allowed_tables,
                )
                formatted_triggers.append(
                    _format_candidate(
                        item,
                        source="trigger_metric",
                        category="trigger",
                        binding=binding,
                        match_info={"match_type": "alert_trigger_metric", "metric_id": item.get("metric_id", "")},
                        step=default_step,
                        rate_window=default_rate_window,
                        include_all_templates=include_all_templates,
                    )
                )
            trigger_has_more = trigger_total > len(formatted_triggers)
            trigger_group = _group_envelope(
                formatted_triggers,
                total=trigger_total,
                has_more=trigger_has_more,
                truncated=trigger_has_more,
                truncation_reason="candidate_limit" if trigger_has_more else "",
            )

            alert_object_group = _fetch_alert_object_candidates(
                bk_biz_id,
                selected_entity,
                trigger_metric_ids=set(trigger_metric_ids),
                related_tables=related_tables,
                data_source_label=data_source_label,
                extra_qualifiers=extra_qualifiers,
                shared_dimensions=shared_dimensions,
                limit=candidate_limit,
                step=default_step,
                rate_window=default_rate_window,
                include_all_templates=include_all_templates,
            )

    apm_allowed_tables = (
        {t["table_id"] for t in related_tables if t.get("catalog_exists")}
        if selected_entity and selected_entity.get("entity_type") == "apm_service" and related_tables
        else None
    )

    if branch == "keyword_search":
        keyword_group, synonyms_used = _search_keyword_candidates(
            bk_biz_id,
            keyword=keyword,
            terms=terms,
            keyword_truncated=keyword_truncated,
            data_source_label=data_source_label,
            selected_entity=selected_entity,
            extra_qualifiers=extra_qualifiers,
            shared_dimensions=shared_dimensions,
            has_alert=bool(alert_id),
            entity_resolution_status=entity_resolution["status"],
            limit=candidate_limit,
            step=default_step,
            rate_window=default_rate_window,
            include_all_templates=include_all_templates,
            allowed_tables=apm_allowed_tables,
        )
    elif branch == "table_filter":
        table_group, synonyms_used = _search_table_candidates(
            bk_biz_id,
            table_id=table_id,
            keyword=keyword,
            terms=terms,
            keyword_truncated=keyword_truncated,
            data_source_label=data_source_label,
            selected_entity=selected_entity,
            extra_qualifiers=extra_qualifiers,
            shared_dimensions=shared_dimensions,
            has_alert=bool(alert_id),
            entity_resolution_status=entity_resolution["status"],
            limit=candidate_limit,
            step=default_step,
            rate_window=default_rate_window,
            include_all_templates=include_all_templates,
            allowed_tables=apm_allowed_tables,
        )

    # 顶层状态判定
    if branch == "table_filter" and table_group["table_status"] == "unknown_or_inaccessible_table":
        top_status = "unknown_table"
    elif alert_id and entity_resolution["status"] == "ambiguous":
        top_status = "entity_selection_required"
    elif alert_id and entity_resolution["status"] == "incomplete":
        top_status = "incomplete_entity"
    elif any(group["truncated"] for group in (trigger_group, alert_object_group, keyword_group, table_group)):
        top_status = "partial"
    elif (
        (
            branch == "alert_only"
            and not trigger_group["items"]
            and not alert_object_group["items"]
            and not strategy_promqls
        )
        or (branch == "keyword_search" and not keyword_group["items"])
        or (branch == "table_filter" and not table_group["items"])
    ):
        top_status = "empty"
    else:
        top_status = "ok"

    next_steps = [
        {
            "tool": "execute_range_query",
            "purpose": "verify_selected_candidates",
            "notes": (
                "目录候选尚未经过时序实查。请按 analysis_window.segments 分段调用 execute_range_query，"
                "并核验非空有限数值点、序列身份标签及截断状态。"
            ),
        }
    ]
    if alert_id and entity_resolution["status"] == "ambiguous":
        next_steps.insert(
            0,
            {
                "tool": "find_metrics",
                "purpose": "select_entity",
                "notes": "请从 entities[] 中选择目标实体，并携带 entity_ref 重新调用 find_metrics(mode='diagnostic')。",
            },
        )

    return {
        "mode": "diagnostic",
        "branch": branch,
        "status": top_status,
        "bk_biz_id": bk_biz_id,
        "data_source_label": data_source_label,
        "probe_status": "not_probed",
        "active_probe_executed": False,
        "catalog_consistency_note": "目录查询基于缓存索引，更新期间为弱一致视图；候选尚未经过时序数据实查。",
        "alert": alert_info,
        "entities": entities,
        "entity_resolution": entity_resolution,
        "strategy_promqls": strategy_promqls,
        "related_tables": related_tables,
        "trigger_metrics": trigger_group,
        "alert_object_metrics": alert_object_group,
        "keyword_matches": keyword_group,
        "table_metrics": table_group,
        "query_meta": {
            "keyword": keyword,
            "terms": terms,
            "keyword_truncated": keyword_truncated,
            "table_id": table_id,
            "synonym_expansions_used": synonyms_used,
        },
        "budgets": {
            "candidate_limit": candidate_limit,
            "max_keyword_terms": MAX_KEYWORD_TERMS,
            "max_catalog_scan": MAX_CATALOG_SCAN,
            "max_related_tables_scan": MAX_RELATED_TABLES_SCAN,
            "max_segments_per_page": DEFAULT_WINDOW_PAGE_SIZE,
            "max_segment_seconds": MAX_QUERY_SECONDS,
            "active_probe_enabled": False,
            "templates_per_candidate": None if include_all_templates else 1,
        },
        "next_steps": next_steps,
    }

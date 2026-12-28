"""Unified MCP 的确定性工具目录。

工具名、请求 Schema 和后端路由以现有 APIGW MCP OpenAPI YAML 为真相源；本模块只补充
分类、能力、权限、风险和前置关系等产品元信息，并将两部分合成为 ToolDefinition。
"""

from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any

import yaml
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from rest_framework import serializers

CATEGORY_ACTIONS = {
    "metrics": "using_metrics_mcp",
    "log": "using_log_mcp",
    "alert": "using_alarm_mcp",
    "event": "using_log_mcp",
    "apm": "using_apm_mcp",
    "dashboard": "using_dashboard_mcp",
    "relation": "using_metrics_mcp",
    "alert_handling": "using_alarm_handling_mcp",
    "log_collection": "using_log_collection_mcp",
    "log_extract": "using_log_extract_mcp",
    "recording_rule": "view_recording_rule_v2",
    "uptime_check": "using_uptime_check_mcp",
    "metric_collection": "using_metric_collection_mcp",
    "metadata": "using_metadata_mcp",
}

# ops 没有登记 MCP Server 后缀权限；OpenClaw 自愈使用专用的用户身份隔离，
# 两者都不能套普通业务级 IAM Action。

# 同一领域内的写操作可使用独立的管理权限。
TOOL_ACTIONS = {
    "create_recording_rule": "manage_recording_rule_v2",
    "update_recording_rule": "manage_recording_rule_v2",
    "delete_recording_rule": "manage_recording_rule_v2",
    "apply_recording_rule": "manage_recording_rule_v2",
    "run_uptime_check_test": "using_uptime_check_edit_mcp",
    "add_uptime_check_task": "using_uptime_check_edit_mcp",
    "update_uptime_check_task": "using_uptime_check_edit_mcp",
    "apply_uptime_check_task": "using_uptime_check_edit_mcp",
    "toggle_uptime_check_task": "using_uptime_check_edit_mcp",
    "clone_uptime_check_task": "using_uptime_check_edit_mcp",
    "remove_uptime_check_task": "using_uptime_check_edit_mcp",
    "create_metric_collector": "using_metric_collection_edit_mcp",
    "update_metric_collector": "using_metric_collection_edit_mcp",
    "toggle_metric_collector": "using_metric_collection_edit_mcp",
    "retry_metric_collector": "using_metric_collection_edit_mcp",
    "clone_metric_collector": "using_metric_collection_edit_mcp",
    "delete_metric_collector": "using_metric_collection_edit_mcp",
    # Profiling 主动采集会在主机上执行作业或下发计划，使用独立的管理权限；查询与导出仍用 using_apm_mcp
    "preview_active_profiling_processes": "using_profiling_collect_mcp",
    "start_active_profiling": "using_profiling_collect_mcp",
    "create_active_profiling_plan": "using_profiling_collect_mcp",
    "update_active_profiling_plan": "using_profiling_collect_mcp",
    "switch_active_profiling_plan": "using_profiling_collect_mcp",
    "delete_active_profiling_plan": "using_profiling_collect_mcp",
    "cancel_active_profiling": "using_profiling_collect_mcp",
    "update_active_profiling_execution_name": "using_profiling_collect_mcp",
}

# 显式维护公开 Source：新增 APIGW MCP YAML 必须经过评审，不能因文件名匹配就自动进入目录。
SOURCE_FILES = {
    "metrics": ("metrics_mcp.yaml",),
    "log": ("log_mcp.yaml",),
    "alert": ("alert_mcp.yaml",),
    "event": ("event_mcp.yaml",),
    "apm": ("apm_mcp.yaml",),
    "dashboard": ("dashboard_mcp.yaml",),
    "relation": ("relation_mcp.yaml",),
    "alert_handling": ("alert_handling_mcp.yaml",),
    "log_collection": (
        "log_collection_mcp.yaml",
        "log_collection_clean_config_mcp.yaml",
        "log_collection_create_mcp.yaml",
        "log_collection_discovery_mcp.yaml",
        "log_collection_etl_preview_mcp.yaml",
        "log_collection_index_set_mcp.yaml",
        "log_collection_special_create_mcp.yaml",
        "log_collection_special_update_mcp.yaml",
        "log_collection_status_mcp.yaml",
        "log_collection_update_mcp.yaml",
    ),
    "log_extract": ("log_extract_mcp.yaml",),
    "recording_rule": ("recording_rule_mcp.yaml",),
    "uptime_check": ("uptime_check_mcp.yaml",),
    "metric_collection": ("metric_collector_mcp.yaml",),
    "rum": ("rum_mcp.yaml",),
    "metadata": ("metadata_mcp.yaml",),
}
# 私有／专用 MCP 保留原入口，不进入 Tool Search 和 Unified 执行。
# operation MCP 只服务内部运营场景，继续使用独立入口与 using_operation_mcp。
IGNORED_SOURCE_FILES = frozenset(
    {"ai_whale_mcp.yaml", "openclaw_recovering_mcp.yaml", "operation_mcp.yaml", "ops_mcp.yaml"}
)
CATEGORIES = tuple(SOURCE_FILES)

# Unified 门面诊断操作共用同一认证入口；它们不执行业务工具，不属于业务 ToolRegistry。
UNIFIED_DIAGNOSTIC_OPERATIONS = frozenset(
    {"lookup_tool", "lookup_tool_schema", "lookup_metadata", "lookup_permissions"}
)


def is_unified_diagnostic_route(method: str, path: str) -> bool:
    """仅识别已声明的诊断后端 POST 路由，不能用路径包含关系扩大认证范围。"""
    prefix = "/api/v4/unified_mcp/"
    path = path.rstrip("/").removesuffix(".json")
    return method == "POST" and path.startswith(prefix) and path[len(prefix) :] in UNIFIED_DIAGNOSTIC_OPERATIONS


# standalone、Unified 门面和权限探测共用同一份权限目录。
# 未声明原生映射的工具继续使用原 MCP Action；原生模式必须显式启用。
def _native_permission(
    action_id: str,
    *,
    system_id: str = "bk_monitorv3",
    resource_type: str = "space",
    resource_arg: str = "bk_biz_id",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "system_id": system_id,
        "action_id": action_id,
        "resource_type": resource_type,
        "resource_arg": resource_arg,
        **extra,
    }


LOG_CLUSTERING_REMARK_TOOLS = (
    "set_log_clustering_remark",
    "update_log_clustering_remark",
    "delete_log_clustering_remark",
)

NATIVE_PERMISSIONS: dict[str, dict[str, Any]] = {}

# 指标和资源关联均复用指标检索。SQL 与时序明细额外校验 table_id 归属，
# SQL 还必须只读取声明的单张结果表。
for _name in (
    "list_time_series_groups",
    "list_time_series_metrics",
    "find_metrics",
    "execute_range_query",
    "execute_sql_query",
    "find_relations",
    "find_relations_range",
):
    NATIVE_PERMISSIONS[_name] = _native_permission("explore_metric_v2")
NATIVE_PERMISSIONS["list_time_series_metrics"].update(target_kind="time_series_table", target_arg="table_id")
NATIVE_PERMISSIONS["execute_sql_query"].update(target_kind="bkbase_result_table", target_arg="table_id")

# 固定索引集使用日志检索实例权限；场景模式先检查日志业务访问，日志平台再按
# 动态命中的索引集执行原 search_log_v2 校验。
for _name in (
    "get_index_set_fields",
    "search_logs",
    "search_index_set_context",
    "analyze_field",
    "search_log_clustering_pattern",
    *LOG_CLUSTERING_REMARK_TOOLS,
):
    NATIVE_PERMISSIONS[_name] = _native_permission(
        "search_log_v2",
        system_id="bk_log_search",
        resource_type="indices",
        resource_arg="index_set_id",
    )
_log_scene_permission = _native_permission("view_business_v2", system_id="bk_log_search")
NATIVE_PERMISSIONS["search_logs"]["conditional"] = {
    "arg": "target_type",
    "equals": "scene",
    "permission": _log_scene_permission,
}
NATIVE_PERMISSIONS["analyze_field"]["conditional"] = {
    "arg": "target_type",
    "equals": "scene",
    "permission": _log_scene_permission,
}
for _name in (
    "list_index_sets",
    "find_index_sets",
    "list_log_scenes",
    "list_scene_dimension_values",
    "get_scene_log_fields",
):
    NATIVE_PERMISSIONS[_name] = deepcopy(_log_scene_permission)

# 告警查询复用事件查看权限，当前策略配置使用策略查看权限。
# target_arg 只用于校验目标归属业务，不代表新增了告警／策略实例级 IAM 资源。
for _name, _target_arg in {
    "list_alerts": "",
    "get_alert_top_n": "",
    "get_strategy_snapshot": "id",
    "get_strategy_detail": "id",
    "get_alert_info": "id",
    "get_alert_events": "alert_id",
    "get_alert_event_ts": "alert_id",
    "get_alert_event_tag_detail": "alert_id",
    "get_alert_k8s_target": "alert_id",
    "get_alert_host_target": "alert_id",
    "get_alert_traces": "alert_id",
    "get_alert_log_relations": "alert_id",
}.items():
    NATIVE_PERMISSIONS[_name] = _native_permission(
        "view_rule_v2" if _name == "get_strategy_detail" else "view_event_v2"
    )
    if _target_arg:
        NATIVE_PERMISSIONS[_name].update(
            target_kind="strategy" if _name == "get_strategy_detail" else "alert",
            target_arg=_target_arg,
        )

# 普通事件沿用数据检索权限；带 APM 应用和服务的事件查询改用应用实例权限。
NATIVE_PERMISSIONS["list_events"] = _native_permission("explore_metric_v2")
for _name in ("get_event_view_config", "search_event_log"):
    NATIVE_PERMISSIONS[_name] = _native_permission(
        "explore_metric_v2",
        target_kind="event_table",
        target_arg="table",
        conditional={
            "all_args": ("app_name", "service_name"),
            "permission": _native_permission(
                "view_apm_application_v2",
                resource_type="apm_application",
                resource_arg="app_name",
            ),
        },
    )

# APM 目录只要求业务访问；具体查询按 APM 应用实例授权。
for _name in ("list_apm_applications", "find_apm_applications", "get_profile_application_service"):
    NATIVE_PERMISSIONS[_name] = _native_permission("view_business_v2")
for _name in (
    "get_apm_filter_fields",
    "search_spans",
    "get_trace_detail",
    "get_span_detail",
    "get_profile_type",
    "get_profile_label",
    "query_graph_profile",
    "calculate_by_range",
    "list_apm_services",
    "llm_mcp_search_traces",
    "llm_mcp_search_flows",
    "llm_mcp_search_spans",
    "llm_mcp_calculate_by_range",
):
    NATIVE_PERMISSIONS[_name] = _native_permission(
        "view_apm_application_v2",
        resource_type="apm_application",
        resource_arg="app_name",
    )
NATIVE_PERMISSIONS["export_profile_pprof"] = _native_permission(
    "view_apm_application_v2",
    resource_type="apm_application",
    resource_arg="app_name",
    conditional={"arg": "global_query", "equals": True, "permission": _native_permission("view_business_v2")},
)

# Profiling 主动采集与检索页面一致，查询与采集都只要求业务访问；
# 指向计划、执行或目标主机的工具在 IAM 判定前校验这些资源属于请求的业务。
ACTIVE_PROFILING_TARGETS = {
    "get_active_profiling_config": None,
    "list_active_profiling_plans": None,
    "search_active_profiling_executions": None,
    "search_active_profiling_host_executions": None,
    "get_active_profiling_execution": ("active_profiling_execution", "scheduled_at"),
    "query_active_profiling_result": ("active_profiling_execution", "scheduled_at"),
    "export_active_profiling_result": ("active_profiling_execution", "scheduled_at"),
    "cancel_active_profiling": ("active_profiling_execution", "scheduled_at"),
    "update_active_profiling_execution_name": ("active_profiling_execution", "scheduled_at"),
    "preview_active_profiling_processes": ("active_profiling_hosts", "bk_host_ids"),
    "start_active_profiling": ("active_profiling_hosts", "bk_host_ids"),
    "create_active_profiling_plan": ("active_profiling_hosts", "bk_host_ids"),
    "update_active_profiling_plan": ("active_profiling_plan", "task_id"),
    "switch_active_profiling_plan": ("active_profiling_plan", "task_id"),
    "delete_active_profiling_plan": ("active_profiling_plan", "task_id"),
}
ACTIVE_PROFILING_TOOL_NAMES = tuple(ACTIVE_PROFILING_TARGETS)
for _name, _target in ACTIVE_PROFILING_TARGETS.items():
    NATIVE_PERMISSIONS[_name] = _native_permission("view_business_v2")
    if _target:
        NATIVE_PERMISSIONS[_name].update(target_kind=_target[0], target_arg=_target[1])

# 仪表盘目录按业务角色授权，详情按具体仪表盘实例授权，变量查询入口按业务角色授权（实际数据权限在执行层校验）。
NATIVE_PERMISSIONS["get_dashboard_tree_list"] = _native_permission("view_dashboard_v2")
NATIVE_PERMISSIONS["get_dashboard_detail_by_uid"] = _native_permission(
    "view_single_dashboard",
    resource_type="grafana_dashboard",
    resource_arg="dashboard_uid",
)
NATIVE_PERMISSIONS["get_dashboard_variable_value"] = _native_permission("view_dashboard_v2")

# 告警处置中的只读工具复用各自原页面的查看权限。
for _name in (
    "search_alarm_strategies",
    "get_alarm_strategy",
    "search_alarm_action_configs",
    "get_alarm_action_config",
    "search_alarm_assign_groups",
):
    NATIVE_PERMISSIONS[_name] = _native_permission("view_rule_v2")
for _name in ("search_alarm_shields", "get_alarm_shield"):
    NATIVE_PERMISSIONS[_name] = _native_permission("view_downtime_v2")
NATIVE_PERMISSIONS["search_alarm_notice_groups"] = _native_permission("view_notify_team_v2")

# 日志采集查询复用原 ViewSet 已有的业务访问或采集查看权限。
for _name in (
    "list_log_collectors",
    "find_log_collectors",
    "get_log_collector",
    "get_log_index_set",
    "list_log_storage_clusters",
    "list_third_party_es_clusters",
    "list_result_tables",
    "list_log_index_set_groups",
):
    NATIVE_PERMISSIONS[_name] = _native_permission("view_business_v2")
for _name in ("preview_log_etl", "get_log_collector_status"):
    NATIVE_PERMISSIONS[_name] = _native_permission("view_collection_v2")

# 日志提取仍由日志平台继续收敛用户策略、目录和任务归属；IAM 前置复用日志业务访问。
for _name in (
    "list_log_extract_topology",
    "search_log_extract_hosts",
    "list_log_extract_allowed_paths",
    "get_log_extract_task",
):
    NATIVE_PERMISSIONS[_name] = _native_permission("view_business_v2", system_id="bk_log_search")

NATIVE_PERMISSIONS["list_bcs_clusters"] = _native_permission("view_business_v2")

# 告警处置写工具复用各自页面的管理权限；Resource 继续校验目标业务、对象归属和并发版本。
for _name in (
    "create_alarm_strategy",
    "update_alarm_strategy",
    "update_alarm_action_config",
    "save_alarm_assign_group",
    "delete_alarm_assign_group",
):
    NATIVE_PERMISSIONS[_name] = _native_permission("manage_rule_v2")
for _name in ("create_alarm_shield", "update_alarm_shield", "disable_alarm_shield"):
    NATIVE_PERMISSIONS[_name] = _native_permission("manage_downtime_v2")
for _name in ("create_alarm_notice_group", "update_alarm_notice_group"):
    NATIVE_PERMISSIONS[_name] = _native_permission("manage_notify_team_v2")

# Dashboard as Code 可一次导入多个配置，当前无法收敛为单一仪表盘实例；先复用业务级仪表盘管理权限。
for _name in ("create_dashboard", "update_dashboard"):
    NATIVE_PERMISSIONS[_name] = _native_permission("manage_dashboard_v2")

# 日志采集写工具复用 Unified 旧路径已补回的采集管理权限。
for _name in (
    "update_log_collector_clean_config",
    "update_log_collector_storage",
    "fast_create_log_collector",
    "create_custom_report",
    "create_bkdata_index_set",
    "create_third_party_es",
    "update_custom_report",
    "update_third_party_es",
    "update_bkdata_index_set",
    "fast_update_log_collector",
):
    NATIVE_PERMISSIONS[_name] = _native_permission("manage_collection_v2")

# 日志文件发现保留业务访问和下载策略，创建任务、取得下载地址分别复用日志平台既有动作。
NATIVE_PERMISSIONS["search_log_extract_files"] = _native_permission("view_business_v2", system_id="bk_log_search")
NATIVE_PERMISSIONS["create_log_extract_task"] = _native_permission("create_client_log_task", system_id="bk_log_search")
NATIVE_PERMISSIONS["get_log_extract_download_url"] = _native_permission(
    "download_client_log", system_id="bk_log_search"
)

# 拨测只读与管理复用拨测页面权限；使用公共节点由后端继续执行公共节点使用权限校验。
for _name in (
    "list_uptime_check_nodes",
    "list_uptime_check_tasks",
    "get_uptime_check_task",
    "get_uptime_check_task_metrics",
    "get_uptime_check_task_status",
    "list_uptime_check_groups",
):
    NATIVE_PERMISSIONS[_name] = _native_permission("view_synthetic_v2")
for _name in (
    "run_uptime_check_test",
    "add_uptime_check_task",
    "update_uptime_check_task",
    "apply_uptime_check_task",
    "toggle_uptime_check_task",
    "clone_uptime_check_task",
    "remove_uptime_check_task",
):
    NATIVE_PERMISSIONS[_name] = _native_permission("manage_synthetic_v2")

# 指标采集插件与配置分别复用插件查看、采集查看和采集管理权限。
for _name in ("list_metric_collector_plugins", "get_metric_collector_plugin"):
    NATIVE_PERMISSIONS[_name] = _native_permission("view_plugin_v2")
for _name in (
    "list_metric_collectors",
    "get_metric_collector",
    "get_metric_collector_status",
    "get_metric_collector_log",
):
    NATIVE_PERMISSIONS[_name] = _native_permission("view_collection_v2")
for _name in (
    "create_metric_collector",
    "update_metric_collector",
    "toggle_metric_collector",
    "retry_metric_collector",
    "clone_metric_collector",
    "delete_metric_collector",
):
    NATIVE_PERMISSIONS[_name] = _native_permission("manage_collection_v2")

# RUM 应用目录只要求业务访问；单应用检索、时间线与聚合统计按 RUM 应用实例授权。
NATIVE_ONLY_PERMISSIONS = {"list_rum_applications": _native_permission("view_business_v2")}
for _name in (
    "list_rum_fields",
    "search_rum_records",
    "get_rum_record_detail",
    "get_rum_timeline",
    "get_rum_time_series",
    "get_rum_statistics",
    "get_rum_fields_topk",
):
    NATIVE_ONLY_PERMISSIONS[_name] = _native_permission(
        "view_rum_application_v2",
        resource_type="rum_application",
        resource_arg="app_name",
    )


# 这些工具始终复用原 API 鉴权，动态白名单只控制有独立 MCP 权限的工具。
NATIVE_PERMISSIONS.update(NATIVE_ONLY_PERMISSIONS)


def native_tool_names() -> tuple[str, ...]:
    """返回始终使用原生权限的工具和动态启用原生权限的工具。"""
    names = getattr(settings, "MCP_NATIVE_PERMISSION_TOOLS", [])
    if not isinstance(names, list | tuple) or any(not isinstance(name, str) for name in names):
        raise ImproperlyConfigured("MCP_NATIVE_PERMISSION_TOOLS must be a list of tool names")
    unknown = set(names) - NATIVE_PERMISSIONS.keys()
    if unknown:
        raise ImproperlyConfigured(f"Unsupported native MCP tools: {sorted(unknown)}")
    return tuple(sorted(set(names) | NATIVE_ONLY_PERMISSIONS.keys()))


# 公共 Schema 归一化规则变化时递增，确保客户端不会沿用旧目录版本缓存。
SCHEMA_NORMALIZATION_VERSION = 3

# 对外工具名与历史 operationId 不一致时，在这里做唯一别名归一。
PUBLIC_TOOL_NAMES = {"apm_mcp_calculate_by_range": "calculate_by_range"}

# 能力标签是人工评审的产品语义，不能根据 GET／POST 或函数名前缀猜测。
CAPABILITIES = {
    "preview_recording_rule": ("analysis",),
    "create_recording_rule": ("mutation",),
    "update_recording_rule": ("mutation",),
    "delete_recording_rule": ("mutation",),
    "get_recording_rule": ("detail",),
    "apply_recording_rule": ("mutation",),
    "list_recording_rules": ("discovery",),
    # 指标查询
    "list_time_series_groups": ("discovery",),
    "list_time_series_metrics": ("discovery",),
    "find_metrics": ("discovery",),
    "execute_range_query": ("query",),
    "execute_sql_query": ("query",),
    # 日志查询
    "list_index_sets": ("discovery",),
    "find_index_sets": ("discovery",),
    "get_index_set_fields": ("discovery",),
    "search_logs": ("query",),
    "search_index_set_context": ("detail",),
    "list_log_scenes": ("discovery",),
    "list_scene_dimension_values": ("discovery",),
    "get_scene_log_fields": ("discovery",),
    "analyze_field": ("analysis",),
    "search_log_clustering_pattern": ("analysis",),
    "set_log_clustering_remark": ("mutation",),
    "update_log_clustering_remark": ("mutation",),
    "delete_log_clustering_remark": ("mutation",),
    # 告警查询
    "list_alerts": ("query",),
    "get_alert_top_n": ("analysis",),
    "get_strategy_snapshot": ("detail",),
    "get_strategy_detail": ("detail",),
    "get_alert_info": ("detail",),
    "get_alert_events": ("detail",),
    "get_alert_event_ts": ("detail", "analysis"),
    "get_alert_event_tag_detail": ("detail",),
    "get_alert_k8s_target": ("relation",),
    "get_alert_host_target": ("relation",),
    "get_alert_traces": ("relation",),
    "get_alert_log_relations": ("relation",),
    # 事件查询
    "list_events": ("discovery",),
    "get_event_view_config": ("discovery",),
    "search_event_log": ("query",),
    # APM 链路与性能分析
    "list_apm_applications": ("discovery",),
    "find_apm_applications": ("discovery",),
    "get_apm_filter_fields": ("discovery",),
    "search_spans": ("query",),
    "get_trace_detail": ("detail",),
    "get_span_detail": ("detail",),
    "get_profile_application_service": ("discovery",),
    "get_profile_type": ("discovery",),
    "get_profile_label": ("discovery",),
    "query_graph_profile": ("query", "analysis"),
    "export_profile_pprof": ("export",),
    # Profiling 主动采集：预览通过作业平台在主机上执行脚本，与日志文件发现一样按任务确认
    "get_active_profiling_config": ("discovery",),
    "list_active_profiling_plans": ("discovery",),
    "search_active_profiling_executions": ("query",),
    "search_active_profiling_host_executions": ("query",),
    "get_active_profiling_execution": ("detail",),
    "query_active_profiling_result": ("query", "analysis"),
    "export_active_profiling_result": ("export",),
    "preview_active_profiling_processes": ("discovery", "mutation"),
    "start_active_profiling": ("mutation",),
    "create_active_profiling_plan": ("mutation",),
    "update_active_profiling_plan": ("mutation",),
    "switch_active_profiling_plan": ("mutation",),
    "delete_active_profiling_plan": ("mutation",),
    "cancel_active_profiling": ("mutation",),
    "update_active_profiling_execution_name": ("mutation",),
    "calculate_by_range": ("analysis",),
    "list_apm_services": ("discovery",),
    # LLM 观测
    "llm_mcp_search_traces": ("query",),
    "llm_mcp_search_flows": ("detail",),
    "llm_mcp_search_spans": ("detail",),
    "llm_mcp_calculate_by_range": ("analysis",),
    # 仪表盘
    "get_dashboard_tree_list": ("discovery",),
    "get_dashboard_detail_by_uid": ("detail",),
    "get_dashboard_variable_value": ("query",),
    # 资源关联
    "find_relations": ("relation",),
    "find_relations_range": ("relation",),
    # 拨测
    "list_uptime_check_nodes": ("discovery",),
    "list_uptime_check_tasks": ("discovery",),
    "get_uptime_check_task": ("detail",),
    "get_uptime_check_task_metrics": ("query",),
    "get_uptime_check_task_status": ("detail",),
    "list_uptime_check_groups": ("discovery",),
    "run_uptime_check_test": ("analysis", "mutation"),
    "add_uptime_check_task": ("mutation",),
    "update_uptime_check_task": ("mutation",),
    "apply_uptime_check_task": ("mutation",),
    "toggle_uptime_check_task": ("mutation",),
    "clone_uptime_check_task": ("mutation",),
    "remove_uptime_check_task": ("mutation",),
    # 指标采集
    "list_metric_collector_plugins": ("discovery",),
    "get_metric_collector_plugin": ("detail",),
    "list_metric_collectors": ("discovery",),
    "get_metric_collector": ("detail",),
    "get_metric_collector_status": ("detail",),
    "get_metric_collector_log": ("detail",),
    "create_metric_collector": ("mutation",),
    "update_metric_collector": ("mutation",),
    "toggle_metric_collector": ("mutation",),
    "retry_metric_collector": ("mutation",),
    "clone_metric_collector": ("mutation",),
    "delete_metric_collector": ("mutation",),
    # RUM 用户体验监控
    "list_rum_applications": ("discovery",),
    "list_rum_fields": ("discovery",),
    "search_rum_records": ("query",),
    "get_rum_record_detail": ("detail",),
    "get_rum_timeline": ("detail",),
    "get_rum_time_series": ("query", "analysis"),
    "get_rum_statistics": ("analysis",),
    "get_rum_fields_topk": ("analysis",),
}

CAPABILITIES.update(
    {
        # 仪表盘写入
        "create_dashboard": ("mutation",),
        "update_dashboard": ("mutation",),
        # 告警处理
        "search_alarm_strategies": ("discovery",),
        "get_alarm_strategy": ("detail",),
        "create_alarm_strategy": ("mutation",),
        "update_alarm_strategy": ("mutation",),
        "search_alarm_shields": ("discovery",),
        "get_alarm_shield": ("detail",),
        "create_alarm_shield": ("mutation",),
        "update_alarm_shield": ("mutation",),
        "disable_alarm_shield": ("mutation",),
        "search_alarm_notice_groups": ("discovery",),
        "create_alarm_notice_group": ("mutation",),
        "update_alarm_notice_group": ("mutation",),
        "search_alarm_action_configs": ("discovery",),
        "get_alarm_action_config": ("detail",),
        "update_alarm_action_config": ("mutation",),
        "search_alarm_assign_groups": ("discovery",),
        "save_alarm_assign_group": ("mutation",),
        "delete_alarm_assign_group": ("mutation",),
        # 日志采集
        "list_log_collectors": ("discovery",),
        "find_log_collectors": ("discovery",),
        "get_log_collector": ("detail",),
        "get_log_index_set": ("detail",),
        "update_log_collector_clean_config": ("mutation",),
        "update_log_collector_storage": ("mutation",),
        "list_log_storage_clusters": ("discovery",),
        "fast_create_log_collector": ("mutation",),
        "list_third_party_es_clusters": ("discovery",),
        "list_result_tables": ("discovery",),
        "preview_log_etl": ("analysis",),
        "list_log_index_set_groups": ("discovery",),
        "create_custom_report": ("mutation",),
        "create_bkdata_index_set": ("mutation",),
        "create_third_party_es": ("mutation",),
        "update_custom_report": ("mutation",),
        "update_third_party_es": ("mutation",),
        "update_bkdata_index_set": ("mutation",),
        "get_log_collector_status": ("detail",),
        "fast_update_log_collector": ("mutation",),
        # 日志提取
        "list_log_extract_topology": ("discovery",),
        "search_log_extract_hosts": ("discovery",),
        "list_log_extract_allowed_paths": ("discovery",),
        "search_log_extract_files": ("discovery", "mutation"),
        "create_log_extract_task": ("mutation", "export"),
        "get_log_extract_task": ("detail",),
        "get_log_extract_download_url": ("export",),
        # 元数据
        "list_bcs_clusters": ("discovery",),
        "search_spaces": ("discovery",),
    }
)

# 只有补齐能力 Metadata 的工具才允许进入 dispatcher。
EXECUTABLE_TOOL_NAMES = frozenset(CAPABILITIES)
# 空间目录沿用平台可见语义；这里只豁免发现，不授权后续业务数据访问。
PERMISSION_EXEMPT_TOOL_NAMES = frozenset({"search_spaces"})

# Unified 直调 Resource 时，显式补回原 ViewSet 上的附加 IAM Action。
ADDITIONAL_IAM_ACTIONS = {
    **{
        name: ("view_business_v2",)
        for name in (
            "list_log_collectors",
            "find_log_collectors",
            "get_log_collector",
            "get_log_index_set",
            "list_log_index_set_groups",
            "list_log_storage_clusters",
            "list_third_party_es_clusters",
            "list_result_tables",
        )
    },
    **{
        name: ("view_collection_v2",)
        for name in (
            "preview_log_etl",
            "get_log_collector_status",
        )
    },
    **{
        name: ("manage_collection_v2",)
        for name in (
            "update_log_collector_clean_config",
            "update_log_collector_storage",
            "fast_create_log_collector",
            "create_custom_report",
            "create_bkdata_index_set",
            "create_third_party_es",
            "update_custom_report",
            "update_third_party_es",
            "update_bkdata_index_set",
            "fast_update_log_collector",
        )
    },
}

# Tool Search 展示标题；工具描述本身仍来自 Source OpenAPI。
TITLES = {
    "preview_recording_rule": "预解析预计算规则",
    "create_recording_rule": "新建预计算规则",
    "update_recording_rule": "修改预计算规则",
    "delete_recording_rule": "删除预计算规则",
    "get_recording_rule": "查询预计算规则",
    "apply_recording_rule": "下发预计算规则",
    "list_recording_rules": "列出预计算规则",
    "list_time_series_groups": "列出时序分组",
    "list_time_series_metrics": "列出时序指标",
    "find_metrics": "查找指标与 PromQL 模板",
    "execute_range_query": "执行 PromQL 范围查询",
    "execute_sql_query": "执行 SQL 原始数据查询",
    "list_index_sets": "列出日志索引集",
    "find_index_sets": "查找日志索引集",
    "get_index_set_fields": "获取索引集字段",
    "search_logs": "查询日志",
    "search_index_set_context": "查询日志上下文",
    "list_log_scenes": "列出日志场景",
    "list_scene_dimension_values": "查询场景维度值",
    "get_scene_log_fields": "获取场景日志字段",
    "analyze_field": "分析日志字段",
    "search_log_clustering_pattern": "查询日志聚类模式",
    "set_log_clustering_remark": "新增日志聚类备注",
    "update_log_clustering_remark": "修改日志聚类备注",
    "delete_log_clustering_remark": "删除日志聚类备注",
    "list_alerts": "查询告警列表",
    "get_alert_top_n": "分析告警 Top N",
    "get_strategy_snapshot": "获取策略快照",
    "get_strategy_detail": "获取策略详情",
    "get_alert_info": "获取告警详情",
    "get_alert_events": "获取告警关联事件",
    "get_alert_event_ts": "获取告警事件时序",
    "get_alert_event_tag_detail": "获取告警事件标签详情",
    "get_alert_k8s_target": "获取告警 K8s 目标",
    "get_alert_host_target": "获取告警主机目标",
    "get_alert_traces": "获取告警关联 Trace",
    "get_alert_log_relations": "获取告警关联日志",
    "list_events": "列出事件源",
    "get_event_view_config": "获取事件视图配置",
    "search_event_log": "查询事件",
    "list_apm_applications": "列出 APM 应用",
    "find_apm_applications": "查找 APM 应用",
    "get_apm_filter_fields": "获取 APM 过滤字段",
    "search_spans": "查询 Span",
    "get_trace_detail": "获取 Trace 详情",
    "get_span_detail": "获取 Span 详情",
    "get_profile_application_service": "列出 Profile 应用与服务",
    "get_profile_type": "获取 Profile 数据类型",
    "get_profile_label": "获取 Profile 标签",
    "query_graph_profile": "查询 Profile 火焰图",
    "export_profile_pprof": "导出 Profile pprof 文件",
    "get_active_profiling_config": "获取主动采集配置",
    "list_active_profiling_plans": "列出主动采集计划",
    "search_active_profiling_executions": "查询主动采集任务历史",
    "search_active_profiling_host_executions": "查询主动采集已采数据",
    "get_active_profiling_execution": "获取主动采集执行详情",
    "query_active_profiling_result": "查询主动采集结果 TopN",
    "export_active_profiling_result": "导出主动采集结果 pprof 文件",
    "preview_active_profiling_processes": "预览主动采集目标进程",
    "start_active_profiling": "立即执行主动采集",
    "create_active_profiling_plan": "创建主动采集计划",
    "update_active_profiling_plan": "修改主动采集计划",
    "switch_active_profiling_plan": "启停主动采集计划",
    "delete_active_profiling_plan": "删除主动采集计划",
    "cancel_active_profiling": "取消主动采集执行",
    "update_active_profiling_execution_name": "修改主动采集执行的任务名",
    "calculate_by_range": "分析 APM 指标",
    "list_apm_services": "列出 APM 服务",
    "llm_mcp_search_traces": "查询 LLM 会话",
    "llm_mcp_search_flows": "获取 LLM 执行线",
    "llm_mcp_search_spans": "查询 LLM Span 详情",
    "llm_mcp_calculate_by_range": "分析 LLM 指标",
    "get_dashboard_tree_list": "获取仪表盘目录树",
    "get_dashboard_detail_by_uid": "获取仪表盘详情",
    "get_dashboard_variable_value": "获取仪表盘变量可选值",
    "find_relations": "查询资源关联",
    "find_relations_range": "查询资源关联变化",
}
TITLES.update(
    {
        "create_dashboard": "创建仪表盘",
        "update_dashboard": "更新仪表盘",
        "search_alarm_strategies": "查询告警策略",
        "get_alarm_strategy": "获取告警策略",
        "create_alarm_strategy": "创建告警策略",
        "update_alarm_strategy": "更新告警策略",
        "search_alarm_shields": "查询告警屏蔽",
        "get_alarm_shield": "获取告警屏蔽",
        "create_alarm_shield": "创建告警屏蔽",
        "update_alarm_shield": "更新告警屏蔽",
        "disable_alarm_shield": "解除告警屏蔽",
        "search_alarm_notice_groups": "查询告警组",
        "create_alarm_notice_group": "创建告警组",
        "update_alarm_notice_group": "更新告警组",
        "search_alarm_action_configs": "查询处理套餐",
        "get_alarm_action_config": "获取处理套餐",
        "update_alarm_action_config": "更新处理套餐",
        "search_alarm_assign_groups": "查询告警分派组",
        "save_alarm_assign_group": "保存告警分派组",
        "delete_alarm_assign_group": "删除告警分派组",
        "list_log_collectors": "列出日志采集项",
        "find_log_collectors": "查找日志采集项",
        "get_log_collector": "获取日志采集项",
        "get_log_index_set": "获取日志索引集",
        "update_log_collector_clean_config": "更新日志清洗配置",
        "update_log_collector_storage": "修改日志采集存储配置",
        "list_log_storage_clusters": "列出日志存储集群",
        "fast_create_log_collector": "快速创建日志采集项",
        "list_third_party_es_clusters": "列出第三方 ES 集群",
        "list_result_tables": "列出结果表",
        "preview_log_etl": "预览日志清洗",
        "list_log_index_set_groups": "列出日志索引集分组",
        "create_custom_report": "创建自定义上报",
        "create_bkdata_index_set": "创建计算平台索引集",
        "create_third_party_es": "创建第三方 ES 索引集",
        "update_custom_report": "更新自定义上报",
        "update_third_party_es": "更新第三方 ES 索引集",
        "update_bkdata_index_set": "更新计算平台索引集",
        "get_log_collector_status": "获取日志采集状态",
        "fast_update_log_collector": "快速更新日志采集项",
        "list_log_extract_topology": "列出日志提取拓扑",
        "search_log_extract_hosts": "查询日志提取主机",
        "list_log_extract_allowed_paths": "列出日志提取允许路径",
        "search_log_extract_files": "查询可提取日志文件",
        "create_log_extract_task": "创建日志提取任务",
        "get_log_extract_task": "获取日志提取任务",
        "get_log_extract_download_url": "获取日志提取下载地址",
        "list_bcs_clusters": "列出 BCS 集群",
        "search_spaces": "查询业务空间",
        # 拨测
        "list_uptime_check_nodes": "列出拨测节点",
        "list_uptime_check_tasks": "列出拨测任务",
        "get_uptime_check_task": "获取拨测任务详情",
        "get_uptime_check_task_metrics": "查询拨测任务指标",
        "get_uptime_check_task_status": "查询拨测任务下发状态",
        "list_uptime_check_groups": "列出拨测任务组",
        "run_uptime_check_test": "试探拨测连通性",
        "add_uptime_check_task": "新建拨测任务",
        "update_uptime_check_task": "更新拨测任务",
        "apply_uptime_check_task": "下发拨测任务",
        "toggle_uptime_check_task": "启停拨测任务",
        "clone_uptime_check_task": "克隆拨测任务",
        "remove_uptime_check_task": "删除拨测任务",
        # 指标采集
        "list_metric_collector_plugins": "列出指标采集插件",
        "get_metric_collector_plugin": "获取指标采集插件详情",
        "list_metric_collectors": "列出指标采集配置",
        "get_metric_collector": "获取指标采集配置详情",
        "get_metric_collector_status": "查询指标采集下发状态",
        "get_metric_collector_log": "查询指标采集下发日志",
        "create_metric_collector": "新建指标采集配置",
        "update_metric_collector": "更新指标采集配置",
        "toggle_metric_collector": "启停指标采集配置",
        "retry_metric_collector": "重试指标采集失败实例",
        "clone_metric_collector": "克隆指标采集配置",
        "delete_metric_collector": "删除指标采集配置",
        # RUM 用户体验监控
        "list_rum_applications": "列出 RUM 应用",
        "list_rum_fields": "列出 RUM 字段",
        "search_rum_records": "查询 RUM 记录",
        "get_rum_record_detail": "获取 RUM 记录详情",
        "get_rum_timeline": "获取 RUM 会话/视图时间线",
        "get_rum_time_series": "查询 RUM 趋势时序",
        "get_rum_statistics": "分析 RUM 聚合指标",
        "get_rum_fields_topk": "查询 RUM 字段 TopK",
    }
)

ANALYZE_FIELD_PREREQUISITES = {
    "index_set": ("list_index_sets", "get_index_set_fields"),
    "scene": ("list_log_scenes", "list_scene_dimension_values", "get_scene_log_fields"),
}

# 参数应从哪些前置工具取得；这是调用建议，不是绕过最终校验的凭据。
PREREQUISITES: dict[str, tuple[str, ...]] = {
    "preview_recording_rule": ("list_recording_rules",),
    "update_recording_rule": ("list_recording_rules",),
    "delete_recording_rule": ("list_recording_rules",),
    "get_recording_rule": ("list_recording_rules",),
    "apply_recording_rule": ("list_recording_rules",),
    "list_time_series_metrics": ("list_time_series_groups",),
    "execute_range_query": ("find_metrics", "list_time_series_groups", "list_time_series_metrics"),
    "execute_sql_query": ("list_result_tables",),
    "get_index_set_fields": ("list_index_sets",),
    "search_logs": ("list_index_sets", "get_index_set_fields"),
    "search_index_set_context": ("search_logs",),
    "list_scene_dimension_values": ("list_log_scenes",),
    "get_scene_log_fields": ("list_log_scenes", "list_scene_dimension_values"),
    "analyze_field": tuple(name for names in ANALYZE_FIELD_PREREQUISITES.values() for name in names),
    "search_log_clustering_pattern": ("list_index_sets",),
    "set_log_clustering_remark": ("search_log_clustering_pattern",),
    "update_log_clustering_remark": ("search_log_clustering_pattern",),
    "delete_log_clustering_remark": ("search_log_clustering_pattern",),
    "get_alert_top_n": ("list_alerts",),
    "get_strategy_snapshot": ("list_alerts",),
    "get_strategy_detail": ("list_alerts",),
    "get_alert_info": ("list_alerts",),
    "get_alert_events": ("list_alerts", "get_alert_info"),
    "get_alert_event_ts": ("list_alerts", "get_alert_info"),
    "get_alert_event_tag_detail": ("get_alert_event_ts",),
    "get_alert_k8s_target": ("list_alerts", "get_alert_info"),
    "get_alert_host_target": ("list_alerts", "get_alert_info"),
    "get_alert_traces": ("list_alerts", "get_alert_info"),
    "get_alert_log_relations": ("list_alerts", "get_alert_info"),
    "get_event_view_config": ("list_events",),
    "search_event_log": ("list_events", "get_event_view_config"),
    "get_apm_filter_fields": ("list_apm_applications",),
    "search_spans": ("list_apm_applications", "get_apm_filter_fields"),
    "get_trace_detail": ("search_spans",),
    "get_span_detail": ("search_spans",),
    "get_profile_type": ("get_profile_application_service",),
    "get_profile_label": ("get_profile_application_service",),
    "query_graph_profile": ("get_profile_application_service", "get_profile_type"),
    "get_active_profiling_execution": ("search_active_profiling_executions",),
    "query_active_profiling_result": ("search_active_profiling_host_executions", "get_active_profiling_execution"),
    "export_active_profiling_result": ("search_active_profiling_host_executions", "get_active_profiling_execution"),
    "preview_active_profiling_processes": ("get_active_profiling_config",),
    "start_active_profiling": ("get_active_profiling_config", "preview_active_profiling_processes"),
    "create_active_profiling_plan": ("get_active_profiling_config", "preview_active_profiling_processes"),
    "update_active_profiling_plan": ("list_active_profiling_plans",),
    "switch_active_profiling_plan": ("list_active_profiling_plans",),
    "delete_active_profiling_plan": ("list_active_profiling_plans",),
    "cancel_active_profiling": ("get_active_profiling_execution",),
    "update_active_profiling_execution_name": ("search_active_profiling_executions",),
    "calculate_by_range": ("list_apm_applications",),
    "list_apm_services": ("list_apm_applications",),
    "llm_mcp_search_traces": ("list_apm_services",),
    "llm_mcp_search_flows": ("llm_mcp_search_traces",),
    "llm_mcp_search_spans": ("llm_mcp_search_flows",),
    "llm_mcp_calculate_by_range": ("list_apm_services",),
    "get_dashboard_detail_by_uid": ("get_dashboard_tree_list",),
    "get_dashboard_variable_value": ("get_dashboard_detail_by_uid",),
}
PREREQUISITES.update(
    {
        "update_dashboard": ("get_dashboard_detail_by_uid",),
        "get_alarm_strategy": ("search_alarm_strategies",),
        "create_alarm_strategy": (
            "search_alarm_strategies",
            "search_alarm_notice_groups",
            "search_alarm_action_configs",
        ),
        "update_alarm_strategy": ("get_alarm_strategy",),
        "get_alarm_shield": ("search_alarm_shields",),
        "create_alarm_shield": ("search_alarm_shields",),
        "update_alarm_shield": ("get_alarm_shield",),
        "disable_alarm_shield": ("get_alarm_shield",),
        "create_alarm_notice_group": ("search_alarm_notice_groups",),
        "update_alarm_notice_group": ("search_alarm_notice_groups",),
        "get_alarm_action_config": ("search_alarm_action_configs",),
        "update_alarm_action_config": ("get_alarm_action_config",),
        "save_alarm_assign_group": ("search_alarm_assign_groups",),
        "delete_alarm_assign_group": ("search_alarm_assign_groups",),
        "get_log_collector": ("list_log_collectors",),
        "get_log_index_set": ("list_log_collectors",),
        "update_log_collector_clean_config": ("get_log_collector",),
        "update_log_collector_storage": ("get_log_collector",),
        "fast_create_log_collector": ("list_log_storage_clusters",),
        "create_bkdata_index_set": ("list_result_tables",),
        "create_third_party_es": ("list_third_party_es_clusters", "list_result_tables"),
        "update_custom_report": ("get_log_collector",),
        "update_third_party_es": ("get_log_index_set",),
        "update_bkdata_index_set": ("get_log_index_set",),
        "fast_update_log_collector": ("get_log_collector",),
        "search_log_extract_hosts": ("list_log_extract_topology",),
        "list_log_extract_allowed_paths": ("search_log_extract_hosts",),
        "search_log_extract_files": ("list_log_extract_allowed_paths",),
        "create_log_extract_task": ("search_log_extract_files",),
        "get_log_extract_task": ("create_log_extract_task",),
        "get_log_extract_download_url": ("get_log_extract_task",),
        "list_bcs_clusters": ("search_spaces",),
        # 拨测
        "get_uptime_check_task": ("list_uptime_check_tasks",),
        "get_uptime_check_task_metrics": ("list_uptime_check_tasks",),
        "get_uptime_check_task_status": ("list_uptime_check_tasks",),
        "run_uptime_check_test": ("list_uptime_check_nodes",),
        "add_uptime_check_task": ("list_uptime_check_nodes", "run_uptime_check_test"),
        "update_uptime_check_task": ("get_uptime_check_task", "list_uptime_check_nodes"),
        "apply_uptime_check_task": ("list_uptime_check_tasks",),
        "toggle_uptime_check_task": ("list_uptime_check_tasks",),
        "clone_uptime_check_task": ("get_uptime_check_task",),
        "remove_uptime_check_task": ("get_uptime_check_task",),
        # 指标采集
        "get_metric_collector_plugin": ("list_metric_collector_plugins",),
        "get_metric_collector": ("list_metric_collectors",),
        "get_metric_collector_status": ("list_metric_collectors",),
        "get_metric_collector_log": ("get_metric_collector_status",),
        "create_metric_collector": ("list_metric_collector_plugins", "get_metric_collector_plugin"),
        "update_metric_collector": ("get_metric_collector",),
        "toggle_metric_collector": ("list_metric_collectors",),
        "retry_metric_collector": ("get_metric_collector_status",),
        "clone_metric_collector": ("get_metric_collector",),
        "delete_metric_collector": ("get_metric_collector",),
        # RUM 用户体验监控
        "list_rum_fields": ("list_rum_applications",),
        "search_rum_records": ("list_rum_applications", "list_rum_fields"),
        "get_rum_record_detail": ("search_rum_records",),
        "get_rum_timeline": ("search_rum_records",),
        "get_rum_time_series": ("list_rum_applications", "list_rum_fields"),
        "get_rum_statistics": ("list_rum_applications", "list_rum_fields"),
        "get_rum_fields_topk": ("list_rum_applications", "list_rum_fields"),
    }
)

BACKEND_DERIVED_FIELDS = {
    "list_alerts": ("bk_biz_ids",),
    "get_alert_top_n": ("bk_biz_ids",),
}

UNIFIED_HIDDEN_FIELDS = {
    # ponytail: 全局标签缺少 profile_id 范围；APM Web 接管该校验后移除此覆盖。
    "get_profile_label": ("global_query",),
}


@dataclass(frozen=True)
class ToolDefinition:
    """模型可见工具的完整元信息和执行契约。"""

    name: str  # 对外工具名，默认取 OpenAPI operationId。
    title: str  # 便于模型和人工阅读的中文标题。
    category: str  # 工具所属 MCP Server／领域，用于检索和旧权限路由。
    capabilities: tuple[str, ...]  # discovery/query/mutation/export 等能力标签。
    description: str  # 来源 OpenAPI 的工具说明，原生模式可追加边界提示。
    input_schema: dict[str, Any]  # 提供给模型的归一化 JSON Schema。
    backend_method: str  # 原 APIGW 后端 HTTP 方法，仅用于路由和审计。
    backend_path: str  # 原 APIGW 后端路径，用于匹配 standalone 请求。
    iam_action: str  # 工具实际使用的 IAM 动作。
    prerequisites: tuple[str, ...] = ()  # 参数应从哪些前置工具取得。
    risk: str = "query"  # query、mutation 或 data_export。
    permission_exempt: bool = False  # 是否沿用平台可见目录等免业务权限语义。
    additional_iam_actions: tuple[str, ...] = ()  # Unified 直调时仍须保留的原路由权限。
    requires_confirmation: bool = False  # 是否必须先取得用户确认并传 confirm=true。
    forwards_confirmation: bool = False  # 原 Resource 是否原生接收 confirm 字段。
    resource_arg: str = "bk_biz_id"  # 默认从哪个参数取得业务／资源上下文。
    backend_derived_fields: tuple[str, ...] = ()  # 由服务端派生、模型无需传入的字段。
    native_permission: dict[str, Any] | None = None  # 可选的原生权限及资源映射。
    output_schema: dict[str, Any] | None = None  # OpenAPI 成功响应中 data 的 Schema。

    source_description: str = ""  # 原始接口说明，不含 MCP 权限回退提示。
    personal_enabled: bool = False
    config_only: bool = False  # 仅用户态配置路由设为 True，不使用宽泛的 MCP 查询权限。

    def standalone_query_args(self, query):
        """按 Schema 保留 query 数组，标量继续使用 QueryDict 的单值语义。"""
        args = query.dict()
        for name, schema in self.input_schema.get("properties", {}).items():
            field_type = schema.get("type")
            is_array = field_type == "array" or isinstance(field_type, list) and "array" in field_type
            if is_array and name in args:
                args[name] = query.getlist(name)
        return args

    def normalize_standalone_args(self, tool_args):
        """适配 standalone 历史标量字符串，Schema 和资源校验仍由执行器负责。

        不解析 JSON 容器、不丢弃未知字段，只转换整数文本和 true/false 文本，
        避免把 DRF 更宽松的隐式类型转换暴露成新的接口契约。
        """
        if self.name in LOG_CLUSTERING_REMARK_TOOLS or not isinstance(tool_args, dict):
            return tool_args
        args = dict(tool_args)
        for name, schema in self.input_schema.get("properties", {}).items():
            value = args.get(name)
            # 显式确认必须来自 JSON 布尔值，不能将字符串 "true" 转成授权。
            if name == "confirm" or not isinstance(value, str):
                continue
            if schema.get("type") == "integer" and re.fullmatch(r"[+-]?[0-9]+", value.strip()):
                args[name] = serializers.IntegerField().run_validation(value)
            elif schema.get("type") == "boolean" and value.lower() in {"true", "false"}:
                args[name] = value.lower() == "true"
        return args

    @property
    def dashboard_import(self) -> bool:
        return self.config_only and self.name in {"create_dashboard", "update_dashboard"}

    @property
    def native_only(self) -> bool:
        return self.config_only or self.name in NATIVE_ONLY_PERMISSIONS

    @property
    def legacy_action_ids(self) -> tuple[str, ...]:
        """返回执行时必须同时满足的旧 MCP 与原路由附加权限。"""
        if self.native_only or self.permission_exempt or not self.iam_action:
            return ()
        return (self.iam_action, *self.additional_iam_actions)

    def resolve_native_permission(self, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """按工具参数选择实际原生权限；只支持目录中显式声明的条件分支。"""
        if not self.native_permission:
            return None
        context = context or {}
        conditional = self.native_permission.get("conditional")
        selected = self.native_permission
        if conditional:
            arg = conditional.get("arg")
            all_args = conditional.get("all_args")
            if (arg and context.get(arg) == conditional.get("equals")) or (
                all_args and all(context.get(name) not in (None, "") for name in all_args)
            ):
                selected = conditional["permission"]
        return {key: value for key, value in selected.items() if key != "conditional"}

    def native_resource_context_keys(self, context: dict[str, Any] | None = None) -> set[str]:
        """返回权限探测可接受的资源上下文字段。"""
        if not self.native_permission:
            return set()
        context = context or {}
        spec = self.resolve_native_permission(context) or {}
        keys = set()
        resource_arg = spec.get("resource_arg")
        if resource_arg and resource_arg != "bk_biz_id":
            keys.add(resource_arg)
        if spec.get("target_arg"):
            keys.add(spec["target_arg"])
        conditional = self.native_permission.get("conditional") or {}
        if conditional.get("arg"):
            keys.add(conditional["arg"])
        keys.update(conditional.get("all_args") or ())
        if spec.get("resource_type") == "indices":
            keys.add("target_type")
        if (
            spec.get("resource_type") == "apm_application"
            and self.native_permission.get("target_kind") == "event_table"
        ):
            # APM 事件由后端按应用／服务派生表；table 是调用参数而非此分支的 IAM 资源。
            keys.add("table")
        return keys

    @staticmethod
    def _public_native_permission(spec: dict[str, Any]) -> dict[str, Any]:
        """生成不含运行时对象的原生权限说明，并归一化监控系统 ID。"""
        payload = deepcopy(spec)
        if payload["system_id"] == "bk_monitorv3":
            payload["system_id"] = settings.BK_IAM_SYSTEM_ID
        if payload["system_id"] == "bk_log_search":
            payload["iam_model"] = "v3-current"
            if payload["resource_type"] == "indices":
                payload["resource_scope"] = "ordinary_visible_in_space"
        conditional = payload.get("conditional")
        if conditional:
            conditional["permission"] = ToolDefinition._public_native_permission(conditional["permission"])
        return payload

    def permission_payload(self) -> dict[str, Any]:
        """生成模型可读的权限契约，不执行真实权限查询。"""
        if self.permission_exempt:
            return {"mode": "exempt", "reason": "platform-visible metadata discovery"}
        if self.native_only:
            mode = "management" if self.config_only else "native_only"
            payload = {**self._public_native_permission(self.native_permission), "mode": mode}
            if self.dashboard_import:
                # action_id 保留为 CLI 的稳定配置标识，实际授权取决于目标业务的权限模型。
                payload["authorization_options"] = [
                    {"minimum_grafana_role": "Editor"},
                    {"business_action": "new_dashboard", "all_dashboards_action": "edit_single_dashboard"},
                ]
            return payload
        if self.native_permission:
            return {
                "system_id": settings.BK_IAM_SYSTEM_ID,
                "action_id": self.iam_action,
                "resource_type": "space",
                "resource_arg": "bk_biz_id",
                "mode": "mcp_then_native",
                "fallback_permission": self._public_native_permission(self.native_permission),
                "fallback_on": "explicit_denial_only",
            }
        payload = {"action_id": self.iam_action, "resource_type": "space", "resource_arg": self.resource_arg}
        if self.additional_iam_actions:
            payload["additional_action_ids"] = list(self.additional_iam_actions)
        return payload

    def summary(self, permission_state: str = "unknown") -> dict[str, Any]:
        """生成 lookup_tool 使用的轻量工具卡片。"""
        properties = self.input_schema.get("properties", {})
        context_fields = [self.resource_arg]
        if self.native_permission:
            resource_arg = self.native_permission.get("resource_arg", "")
            conditional = self.native_permission.get("conditional")
            # 条件鉴权的可选资源不能提升为工具的全局必需上下文。
            if not conditional or resource_arg in self.input_schema.get("required", []):
                context_fields.append(resource_arg)
        required_context = list(dict.fromkeys(name for name in context_fields if name and name in properties))
        return {
            "name": self.name,
            "title": self.title,
            "category": self.category,
            "capabilities": list(self.capabilities),
            "description": self.description,
            "risk": self.risk,
            "execution_status": "executable",
            **(
                {"authorization_options": self.permission_payload()["authorization_options"]}
                if self.dashboard_import
                else {}
            ),
            **({"config_action": self.iam_action} if self.config_only else {}),
            "requires_confirmation": self.requires_confirmation,
            "required_context": required_context,
            "prerequisites": list(self.prerequisites),
            "permission_state": permission_state,
        }

    def schema_payload(self, catalog_version: str) -> dict[str, Any]:
        """生成 lookup_tool_schema 返回的完整调用契约。"""
        payload = {
            "catalog_version": catalog_version,
            "tool_name": self.name,
            "description": self.description,
            "input_schema": deepcopy(self.input_schema),
            "guidelines": _build_guidelines(self),
            "prerequisites": _build_prerequisites(self),
            "permission": self.permission_payload(),
            "execution": {
                "status": "executable",
                "requires_confirmation": self.requires_confirmation,
                "reason": "",
            },
            "limits": _extract_limits(self.input_schema),
            "returns": "返回结构沿用现有业务 API。",
            "backend_derived_fields": list(self.backend_derived_fields),
        }
        if self.output_schema is not None:
            payload["output_schema"] = deepcopy(self.output_schema)
            payload["returns"] = "业务返回字段见 output_schema。"
        return payload


class ToolRegistry:
    """按工具名或后端路由提供确定性查询的只读目录。"""

    def __init__(self, tools: dict[str, ToolDefinition], catalog_version: str):
        self._tools = tools
        self.catalog_version = catalog_version
        self._backend_tools = {}
        for tool in tools.values():
            key = (tool.backend_method, tool.backend_path.rstrip("/"))
            if key in self._backend_tools:
                raise RuntimeError(f"duplicate MCP backend route: {key}")
            self._backend_tools[key] = tool

    def get_by_backend(self, method: str, path: str) -> ToolDefinition | None:
        """供 standalone 请求按后端 method/path 找到同一个 ToolDefinition。"""
        # `.json` 后缀和隐式 HEAD 只做协议兼容，不能成为旧权限旁路。
        method = "GET" if method.upper() == "HEAD" else method.upper()
        return self._backend_tools.get((method, path.rstrip("/").removesuffix(".json")))

    def __len__(self) -> int:
        return len(self._tools)

    def get(self, tool_name: str) -> ToolDefinition:
        """按精确名称获取工具，未知名称明确失败。"""
        try:
            return self._tools[tool_name]
        except KeyError as exc:
            raise KeyError(f"unknown unified MCP tool: {tool_name}") from exc

    def list(
        self,
        *,
        tool_name: str | None = None,
        category: str | None = None,
        capability: str | None = None,
    ) -> list[ToolDefinition]:
        """按精确工具名、分类和能力做确定性过滤，不执行语义搜索。"""
        tools = list(self._tools.values())
        if tool_name:
            tools = [tool for tool in tools if tool.name == tool_name]
        if category:
            tools = [tool for tool in tools if tool.category == category]
        if capability:
            tools = [tool for tool in tools if capability in tool.capabilities]
        return sorted(tools, key=lambda tool: (tool.category, tool.name))

    @property
    def names(self) -> tuple[str, ...]:
        """返回稳定排序后的全部公开工具名。"""
        return tuple(sorted(self._tools))


def _extract_input_schema(operation: dict[str, Any]) -> dict[str, Any]:
    """把 OpenAPI requestBody 或 query parameters 统一转换成对象 Schema。"""
    request_body = operation.get("requestBody") or {}
    content = request_body.get("content") or {}
    body_schema = (content.get("application/json") or {}).get("schema")
    if body_schema:
        return deepcopy(body_schema)

    properties: dict[str, Any] = {}
    required: list[str] = []
    for parameter in operation.get("parameters") or []:
        name = parameter["name"]
        schema = deepcopy(parameter.get("schema") or {"type": "string"})
        if parameter.get("description"):
            schema["description"] = parameter["description"]
        properties[name] = schema
        if parameter.get("required"):
            required.append(name)
    result: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        result["required"] = required
    return result


def _extract_output_schema(operation: dict[str, Any]) -> dict[str, Any] | None:
    """从 OpenAPI 的成功响应信封提取业务数据 Schema。"""
    response = (operation.get("responses") or {}).get("200") or {}
    schema = (response.get("content") or {}).get("application/json", {}).get("schema") or {}
    return deepcopy((schema.get("properties") or {}).get("data"))


def _normalize_public_schema(tool_name: str, schema: dict[str, Any]) -> dict[str, Any]:
    """将原 MCP Schema 收敛为模型可直接使用的 Unified 公共契约。"""
    result = deepcopy(schema)
    result.setdefault("type", "object")
    properties = result.setdefault("properties", {})
    required = list(result.get("required") or [])

    # 统一数据工具必须显式携带业务上下文；兼容旧 OpenAPI 遗漏 required 的情况。
    if "bk_biz_id" in properties and "bk_biz_id" not in required:
        required.append("bk_biz_id")
    if "bk_biz_id" in properties:
        properties["bk_biz_id"]["type"] = "string"
    if tool_name in {"create_dashboard", "update_dashboard"}:
        # standalone 历史 wire-format 将 configs 描述为字符串；Unified 直接接收 JSON，
        # 而后端 Resource 实际需要字典，因此在公共 Schema 中修正类型。
        properties["configs"].update(
            type="object",
            minProperties=1,
            additionalProperties={"type": "string"},
        )

    # 后端兼容字段由 Unified 从 bk_biz_id 派生，模型只提交一个业务标识。
    for field_name in BACKEND_DERIVED_FIELDS.get(tool_name, ()):
        properties.pop(field_name, None)
        required = [name for name in required if name != field_name]
    for field_name in UNIFIED_HIDDEN_FIELDS.get(tool_name, ()):
        properties.pop(field_name, None)
        required = [name for name in required if name != field_name]

    if required:
        result["required"] = required
    else:
        result.pop("required", None)
    _normalize_nullable_schemas(result)
    _close_object_schemas(result)
    return result


def _normalize_nullable_schemas(schema: dict[str, Any]) -> None:
    """将 OpenAPI nullable 转为 Draft7 可执行的 null 类型约束。"""
    if schema.pop("nullable", False):
        schema_type = schema.get("type")
        if isinstance(schema_type, str):
            schema["type"] = [schema_type, "null"]
        elif isinstance(schema_type, list) and "null" not in schema_type:
            schema["type"] = [*schema_type, "null"]
        if "enum" in schema and None not in schema["enum"]:
            schema["enum"] = [*schema["enum"], None]

    for child in (schema.get("properties") or {}).values():
        if isinstance(child, dict):
            _normalize_nullable_schemas(child)
    if isinstance(schema.get("items"), dict):
        _normalize_nullable_schemas(schema["items"])
    for keyword in ("allOf", "anyOf", "oneOf"):
        for child in schema.get(keyword) or []:
            if isinstance(child, dict):
                _normalize_nullable_schemas(child)


def _close_object_schemas(schema: dict[str, Any]) -> None:
    """递归拒绝对象中的未声明字段，避免身份和权限参数被夹带。"""
    if schema.get("type") == "object" and "properties" in schema:
        schema.setdefault("additionalProperties", False)
    for child in (schema.get("properties") or {}).values():
        if isinstance(child, dict):
            _close_object_schemas(child)
    if isinstance(schema.get("items"), dict):
        _close_object_schemas(schema["items"])
    for keyword in ("allOf", "anyOf", "oneOf"):
        for child in schema.get(keyword) or []:
            if isinstance(child, dict):
                _close_object_schemas(child)


def _extract_limits(schema: dict[str, Any]) -> dict[str, Any]:
    """提取模型需要关注的结果数量和时间跨度限制。"""
    limits: dict[str, Any] = {}
    properties = schema.get("properties") or {}
    if "limit" in properties and properties["limit"].get("maximum") is not None:
        limits["max_results"] = properties["limit"]["maximum"]
    description = " ".join(
        str(value.get("description", "")) for value in properties.values() if isinstance(value, dict)
    )
    default_max_span = getattr(settings, "MCP_MAX_TIME_SPAN_SECONDS", 86400)
    if "86400" in description:
        limits["max_time_span_seconds"] = default_max_span
    if "1800" in description:
        profiling_max_span = getattr(settings, "APM_PROFILING_MCP_MAX_TIME_SPAN_SECONDS", 1800)
        limits["max_time_span_seconds"] = min(default_max_span, profiling_max_span)
    return limits


def _build_prerequisites(tool: ToolDefinition) -> list[dict[str, Any]]:
    if tool.name == "analyze_field":
        return [
            {
                "tool": tool_name,
                "kind": "conditional",
                "condition": f"target_type={target_type} 且缺少 {tool_name} 提供的参数时",
            }
            for target_type, tool_names in ANALYZE_FIELD_PREREQUISITES.items()
            for tool_name in tool_names
        ]
    if tool.name == "execute_sql_query":
        return [
            {
                "tool": "list_result_tables",
                "kind": "conditional",
                "condition": "查找带 ES 存储的 BkBase 结果表时传 scenario_id=bkdata",
            }
        ]
    if tool.name == "get_rum_time_series":
        return [
            {
                "tool": "list_rum_applications",
                "kind": "conditional",
                "condition": "缺少 list_rum_applications 提供的参数时",
            },
            {
                "tool": "list_rum_fields",
                "kind": "conditional",
                "condition": "仅在需要传 filters 过滤且尚未取得对应 mode 的字段信息时",
            },
        ]
    return [
        {"tool": tool_name, "kind": "conditional", "condition": f"缺少 {tool_name} 提供的参数时"}
        for tool_name in tool.prerequisites
    ]


def _build_guidelines(tool: ToolDefinition) -> list[str]:
    """根据风险、时间参数和资源类型生成模型执行提示。"""
    guidelines: list[str] = []
    if tool.requires_confirmation:
        guidelines.append("该工具会产生写入、任务或数据导出；必须在用户明确确认后传 confirm=true。")
    if tool.risk == "data_export":
        guidelines.append("返回内容或下载地址可能进入模型上下文，只返回用户明确要求的数据。")
    if tool.name in LOG_CLUSTERING_REMARK_TOOLS:
        guidelines.append("备注只能写入当前业务所属的普通索引集，不允许跨空间、平台级或分组索引集。")
    elif tool.native_permission and tool.native_permission["resource_type"] == "indices":
        if tool.native_permission.get("conditional"):
            guidelines.append(
                "固定索引集模式下，SaaS 兜底只支持业务目录中可见的普通、非分组索引集，按归属空间鉴权；"
                "场景模式由日志平台按动态命中资源继续鉴权。"
            )
        else:
            guidelines.append(
                "SaaS 兜底仅支持业务目录中可见的普通、非分组索引集，按归属空间鉴权；"
                "平台级或分组索引集需使用原 MCP 权限。"
            )
    properties = tool.input_schema.get("properties") or {}
    if "start_time" in properties or "end_time" in properties:
        guidelines.append("start_time 和 end_time 必须按当前时间动态计算，不能使用固定历史时间戳。")
    if tool.name == "analyze_field":
        guidelines.append(
            "target_type=index_set 时前置工具为 list_index_sets、get_index_set_fields；"
            "target_type=scene 时前置工具为 list_log_scenes、list_scene_dimension_values、get_scene_log_fields。"
        )
    if tool.name == "execute_sql_query":
        guidelines.append(
            "使用已确认的本业务 BkBase 结果表 ID。list_result_tables(scenario_id=bkdata) "
            "仅列出带 ES 存储的表，可能包含关联空间的表；执行 SQL 时会重新检查表归属。"
        )
    elif tool.prerequisites:
        guidelines.append("标识和字段必须来自前置工具返回，不能自行猜测。")
    if tool.backend_derived_fields:
        guidelines.append("后台兼容字段由统一 MCP Server 派生，Agent 不需要填写。")
    return guidelines


def _catalog_root() -> Path:
    """返回 APIGW MCP OpenAPI 的仓库目录。"""
    return Path(settings.BASE_DIR) / "support-files" / "apigw" / "resources" / "internal" / "user"


def load_tool_registry(root: Path | None = None, *, native_tools: tuple[str, ...] | None = None) -> ToolRegistry:
    """读取全部公开 Source，合成并校验唯一的 ToolRegistry。"""
    root = root or _catalog_root()
    enabled = native_tool_names() if native_tools is None else native_tools
    tools: dict[str, ToolDefinition] = {}
    discovered_operation_ids: set[str] = set()
    digest = hashlib.sha256()

    # Step 1: 校验公开 Source 白名单，新增文件必须先补齐元信息再进入目录。
    declared_files = {filename for filenames in SOURCE_FILES.values() for filename in filenames}
    repository_files = {path.name for path in root.glob("*mcp*.yaml")} - {"unified_mcp.yaml"} - IGNORED_SOURCE_FILES
    if repository_files != declared_files:
        raise RuntimeError(
            "unified MCP source-file drift: "
            f"unreviewed={sorted(repository_files - declared_files)}, "
            f"missing={sorted(declared_files - repository_files)}"
        )

    # Step 2: 从每个 OpenAPI operation 提取名称、Schema 和后端路由。
    for category, filenames in SOURCE_FILES.items():
        for filename in filenames:
            path = root / filename
            raw = path.read_bytes()
            digest.update(raw)
            # 保持 SafeLoader 的构造规则。纯 Python 安装仍使用原来的安全解析器。
            document = yaml.load(raw, Loader=yaml.CSafeLoader) if hasattr(yaml, "CSafeLoader") else yaml.safe_load(raw)
            document = document or {}
            for api_path, path_item in (document.get("paths") or {}).items():
                for method, operation in path_item.items():
                    if method.lower() not in {"get", "post", "put", "patch", "delete"}:
                        continue
                    operation_id = operation.get("operationId")
                    if not operation_id:
                        continue
                    tool_name = PUBLIC_TOOL_NAMES.get(operation_id, operation_id)
                    if tool_name in discovered_operation_ids:
                        raise RuntimeError(f"duplicate unified MCP tool name: {tool_name}")
                    discovered_operation_ids.add(tool_name)
                    if tool_name not in CAPABILITIES:
                        continue
                    backend = (operation.get("x-bk-apigateway-resource") or {}).get("backend") or {}

                    # Step 3: 注入人工评审过的能力标签，并据此计算风险等级。
                    capabilities = CAPABILITIES[tool_name]
                    risk = (
                        "data_export"
                        if "export" in capabilities
                        else "mutation"
                        if "mutation" in capabilities
                        else "query"
                    )
                    # Step 4: 归一化 Schema；写入、任务和导出工具统一要求显式确认。
                    source_schema = _extract_input_schema(operation)
                    # These resources require confirmation at the API boundary only.
                    forwards_confirmation = "confirm" in source_schema.get("properties", {}) and tool_name not in {
                        "create_dashboard",
                        "update_dashboard",
                        "fast_update_log_collector",
                    }
                    requires_confirmation = risk != "query"
                    schema = _normalize_public_schema(tool_name, source_schema)
                    if requires_confirmation:
                        schema.setdefault("properties", {})["confirm"] = {
                            "type": "boolean",
                            "enum": [True],
                            "description": "Must be true after explicit user confirmation. 用户明确确认后必须传 true。",
                        }
                        schema["required"] = list(dict.fromkeys([*schema.get("required", []), "confirm"]))
                    # Step 5: 只有动态配置显式启用的工具才注入 MCP 优先／SaaS 兜底权限契约。
                    description = operation.get("description", "")
                    native_spec = NATIVE_ONLY_PERMISSIONS.get(tool_name)
                    iam_action = TOOL_ACTIONS.get(tool_name, CATEGORY_ACTIONS.get(category, ""))
                    if native_spec:
                        iam_action = native_spec["action_id"]
                    elif tool_name in enabled:
                        native_spec = NATIVE_PERMISSIONS[tool_name]
                        description += (
                            " The original MCP permission is checked first; only its explicit denial falls back "
                            "to the SaaS permission. Errors and invalid resource scopes never trigger fallback. "
                            "原 MCP 权限优先；只有明确无权时才检查 SaaS 权限，异常或资源越界不回退。"
                        )
                        if native_spec["resource_type"] == "indices" and tool_name not in LOG_CLUSTERING_REMARK_TOOLS:
                            if NATIVE_PERMISSIONS[tool_name].get("conditional"):
                                description = (
                                    "In index-set mode the SaaS fallback only supports ordinary, non-grouped index "
                                    "sets visible in the requested space, authorized in their owner space; scene mode "
                                    "keeps the log platform's dynamic resource checks. "
                                    "固定索引集模式下，SaaS 兜底仅支持业务目录中可见的普通、非分组索引集，按归属空间鉴权；"
                                    "场景模式继续由日志平台按动态命中资源鉴权。以下为底层通用接口说明： " + description
                                )
                            else:
                                description = (
                                    "The SaaS fallback only supports ordinary, non-grouped index sets visible in the "
                                    "requested space, authorized in their owner space; platform and grouped index "
                                    "sets require the original MCP permission. "
                                    "SaaS 兜底仅支持业务目录中可见的普通、非分组索引集，按归属空间鉴权；"
                                    "平台或分组索引集需使用原 MCP 权限。以下为底层通用接口说明： " + description
                                )
                        if tool_name == "list_time_series_groups":
                            schema["properties"]["is_platform"]["enum"] = [False]
                    # Step 6: 将 YAML 契约和代码元信息合成为不可变 ToolDefinition。
                    tools[tool_name] = ToolDefinition(
                        name=tool_name,
                        title=TITLES[tool_name],
                        category=category,
                        capabilities=capabilities,
                        description=description,
                        source_description=operation.get("description", ""),
                        input_schema=schema,
                        backend_method=str(backend.get("method") or method).upper(),
                        backend_path=str(backend.get("path") or api_path),
                        iam_action=iam_action,
                        prerequisites=PREREQUISITES.get(tool_name, ()),
                        risk=risk,
                        permission_exempt=tool_name in PERMISSION_EXEMPT_TOOL_NAMES,
                        additional_iam_actions=ADDITIONAL_IAM_ACTIONS.get(tool_name, ()),
                        requires_confirmation=requires_confirmation,
                        forwards_confirmation=forwards_confirmation,
                        backend_derived_fields=BACKEND_DERIVED_FIELDS.get(tool_name, ()),
                        native_permission=deepcopy(native_spec),
                        output_schema=_extract_output_schema(operation),
                        personal_enabled=(operation.get("x-bk-apigateway-resource") or {})
                        .get("authConfig", {})
                        .get("oauth2PersonalClientEnabled")
                        is True,
                    )

    # Step 7: 校验工具、Metadata 和权限契约一一对应，避免静默漏注册或无权限开放。
    expected = set(CAPABILITIES)
    actual = set(tools)
    unprotected = sorted(
        tool.name
        for tool in tools.values()
        if not tool.native_permission and not tool.legacy_action_ids and not tool.permission_exempt
    )
    if unprotected:
        raise RuntimeError(f"executable Unified MCP tools require a permission contract: {unprotected}")
    if actual != expected or discovered_operation_ids != expected:
        raise RuntimeError(
            "unified MCP registry drift: "
            f"missing_metadata={sorted(discovered_operation_ids - expected)}, "
            f"missing_source={sorted(expected - discovered_operation_ids)}, "
            f"missing_tools={sorted(expected - actual)}, extra_tools={sorted(actual - expected)}"
        )
    # Step 8: YAML、Metadata 或启用配置任一变化都会生成新的目录版本。
    digest.update(
        yaml.safe_dump(
            {
                "category_actions": CATEGORY_ACTIONS,
                "additional_iam_actions": ADDITIONAL_IAM_ACTIONS,
                "tool_actions": TOOL_ACTIONS,
                "ignored_source_files": sorted(IGNORED_SOURCE_FILES),
                "permission_exempt_tools": sorted(PERMISSION_EXEMPT_TOOL_NAMES),
                "native_permissions": NATIVE_PERMISSIONS,
                "native_only_tools": sorted(NATIVE_ONLY_PERMISSIONS),
                "native_tools": enabled,
                "monitor_system_id": settings.BK_IAM_SYSTEM_ID,
                "source_files": SOURCE_FILES,
                "executable_tools": sorted(EXECUTABLE_TOOL_NAMES),
                "public_tool_names": PUBLIC_TOOL_NAMES,
                "schema_normalization_version": SCHEMA_NORMALIZATION_VERSION,
                "capabilities": CAPABILITIES,
                "titles": TITLES,
                "prerequisites": PREREQUISITES,
                "analyze_field_prerequisites": ANALYZE_FIELD_PREREQUISITES,
                "backend_derived_fields": BACKEND_DERIVED_FIELDS,
                "unified_hidden_fields": UNIFIED_HIDDEN_FIELDS,
            },
            allow_unicode=True,
            sort_keys=True,
        ).encode()
    )
    return ToolRegistry(tools, digest.hexdigest()[:12])


# lru_cache 不合并并发的首次加载。仅共享工具定义，不缓存用户权限判断。
_registry_lock = Lock()


@lru_cache(maxsize=1)
def _cached_tool_registry(enabled: tuple[str, ...], monitor_system_id: str) -> ToolRegistry:
    return load_tool_registry(native_tools=enabled)


def get_tool_registry() -> ToolRegistry:
    """按当前动态配置返回进程内缓存的工具目录。"""
    enabled = native_tool_names()
    with _registry_lock:
        return _cached_tool_registry(enabled, settings.BK_IAM_SYSTEM_ID)


@lru_cache(maxsize=1)
def _cached_route_registry(base_dir: str, monitor_system_id: str) -> ToolRegistry:
    # Route recognition must not depend on whether SaaS permission fallback is enabled.
    return load_tool_registry(native_tools=())


def get_route_tool(method: str, path: str) -> ToolDefinition | None:
    return _cached_route_registry(str(settings.BASE_DIR), settings.BK_IAM_SYSTEM_ID).get_by_backend(method, path)


def resolve_readonly_tool(method: str, path: str) -> ToolDefinition | None:
    """识别只读路由，以及同样需要校验网关用户身份的 pprof 导出和单次拨测。"""
    tool = get_route_tool(method, path)
    if tool is None or (tool.risk != "query" and tool.name not in {"export_profile_pprof", "run_uptime_check_test"}):
        return None
    return get_tool_registry().get(tool.name)

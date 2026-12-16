"""Agent 耗时查询的精简视图。只保留定位、调用计数和耗时所需字段。"""

import math

from ai_agent.services.trace_summary import span_status_name

DIRECTORY_TOOLS = {"list_apm_applications", "list_apm_services"}
TIMING_TOOLS = DIRECTORY_TOOLS | {"llm_mcp_search_traces", "llm_mcp_search_flows"}


def _fields(row, *names):
    return {k: row[k] for k in names if k in row and type(row[k]) in (int, float, str, bool)}


def _flow_timing(flow):
    # 只统计执行线真正返回的节点。多个调用可以并行，不能用分类耗时之和代替整轮耗时。
    totals = {}
    pending = list(flow)
    while pending:
        node = pending.pop()
        if not isinstance(node, dict):
            continue
        if isinstance(node.get("childs"), list):
            pending.extend(node["childs"])
        kind = node.get("span_type")
        if kind not in ("LLM", "TOOL", "AGENT"):
            continue
        group = totals.setdefault(kind, {"count": 0, "timed_count": 0, "sum_us": 0})
        group["count"] += 1
        status = span_status_name(node)
        counts = group.setdefault("status_counts", {})
        counts[status] = counts.get(status, 0) + 1
        if status == "ERROR" and counts[status] <= 3:
            group.setdefault("error_samples", []).append(_fields(node, "span_id", "span_name", "elapsed_time"))
        elapsed = node.get("elapsed_time")
        if type(elapsed) not in (float, int) or not math.isfinite(elapsed) or elapsed < 0:
            continue
        group["timed_count"] += 1
        group["sum_us"] += elapsed
        if elapsed > group.get("max_us", -1):
            group["max_us"] = elapsed
            group["slowest"] = _fields(node, "span_id", "span_name", "start_time")
    return totals


def project_timing(tool_name: str, data):
    """在截断前精简大目录和执行线，避免将输入输出、用户、原始属性带入模型与卡片证据。"""
    if tool_name in DIRECTORY_TOOLS and isinstance(data, list):
        rows = []
        for item in data:
            if not isinstance(item, dict):
                continue
            if tool_name == "list_apm_applications":
                rows.append(_fields(item, "app_name", "app_alias", "is_enabled_trace"))
            else:
                system = item.get("system")
                support = system.get("is_support_llm") if isinstance(system, dict) else None
                rows.append(
                    {**_fields(item, "service_name"), "is_support_llm": support if type(support) is bool else None}
                )
        if tool_name == "list_apm_services":
            rows.sort(key=lambda row: row["is_support_llm"] is not True)
        return rows

    if tool_name in DIRECTORY_TOOLS:
        raise ValueError("缺少预期的应用或服务列表")
    key = "items" if tool_name == "llm_mcp_search_traces" else "traces"
    if not isinstance(data, dict) or data.get("error") or data.get("isError") or not isinstance(data.get(key), list):
        raise ValueError("缺少预期的执行线或问答列表")
    result = _fields(data, "offset", "limit", "group_field", "group_id", "elapsed_time", "is_partial")
    result[key] = []
    for row in data[key]:
        if not isinstance(row, dict):
            continue
        record = _fields(
            row,
            "group_id",
            "trace_id",
            "status",
            "start_time",
            "end_time",
            "elapsed_time",
            "input_tokens",
            "output_tokens",
        )
        if key == "items":
            record["has_output"] = bool(row.get("output"))
        elif data.get("group_field") == "trace_id" and isinstance(row.get("flow"), list) and row["flow"]:
            record["span_timing"] = _flow_timing(row["flow"])
        else:
            record["timing_hint"] = "没有可统计的单轮执行线，不能据此推断调用次数为零。"
        result[key].append(record)
    return result

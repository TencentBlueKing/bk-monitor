"""在宿主和模型的两道体积限制前，优先保留可用于回答问题的字段。"""

from collections.abc import Callable
import json

from ai_agent.services.profile_summary import compact_profile


def _pick(data, *keys):
    return {k: data[k] for k in keys if k in data}


def _strategy(config):
    # 策略目标、仪表盘配置、通知模板常比触发条件本身大几个数量级。
    summary = _pick(config, "id", "name", "is_enabled", "scenario", "labels", "detects")
    notice = config.get("notice")
    if isinstance(notice, dict):
        summary["notice"] = _pick(notice, "config_id", "signal", "user_type", "user_groups", "options")
        if isinstance(notice.get("config"), dict):
            summary["notice"]["config"] = {k: v for k, v in notice["config"].items() if k != "template"}
    if isinstance(config.get("items"), list):
        summary["items"] = [
            _pick(item, "id", "name", "expression", "query_configs", "algorithms", "no_data_config")
            for item in config["items"]
            if isinstance(item, dict)
        ]
    return summary


def _panels(panels):
    # Grafana 折叠行内仍可能包含实际的时序面板。
    for panel in panels:
        if not isinstance(panel, dict):
            continue
        if isinstance(panel.get("targets"), list) and panel["targets"]:
            yield _pick(panel, "id", "title", "type", "targets")
        if isinstance(panel.get("panels"), list):
            yield from _panels(panel["panels"])


def _dashboard(detail):
    # 宿主已经裁减过一次，模型预算可能更小。
    if isinstance(detail.get("panels"), list):
        return _pick(detail, "title", "uid", "variables", "panels")
    config = detail.get("data")
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except (ValueError, RecursionError):
            return None
    if not isinstance(config, dict) or not isinstance(config.get("panels"), list):
        return None
    info = _pick(detail, "title", "uid")
    template = config.get("templating")
    if isinstance(template, dict) and isinstance(template.get("list"), list):
        info["variables"] = [
            _pick(v, "name", "label", "type", "hide", "refresh", "multi")
            for v in template["list"]
            if isinstance(v, dict)
        ]
    info["panels"] = list(_panels(config["panels"]))
    return info


def compact_query_result(result: dict, fits: Callable[[dict], bool]) -> dict | None:
    """只对超限的成功查询做投影。保留外层查询信息、证据引用和原始计数，不修改证据。"""
    data = result.get("data")
    if (
        not isinstance(data, dict)
        or result.get("isError")
        or result.get("error")
        or result.get("status", "success") != "success"
        or any(data.get(flag) for flag in ("error", "isError", "is_partial"))
    ):
        return None
    tool = result.get("tool_name")
    if tool == "query_graph_profile":
        summary = compact_profile(data)
        if not summary:
            return None
        view = {**result, "data": {"profile_summary": summary}, "truncated": True}
        return view if fits(view) else None

    if tool == "get_alarm_strategy" and data.get("id") is not None:
        view = {
            **result,
            "data": _strategy(data),
            "truncated": True,
            "truncation_hint": "仅保留策略基本信息和检测、通知配置。",
        }
        return view if fits(view) else None

    if tool == "search_alarm_strategies" and isinstance(data.get("strategy_config_list"), list):
        key = "strategy_config_list"
        rows = [_strategy(s) for s in data[key] if isinstance(s, dict)]
        info = _pick(data, "total")
        hint = "只展示当前页的策略要点，未展示的字段不能视为未配置。按 ID 查详情用 get_alarm_strategy。"
    elif tool == "get_dashboard_detail_by_uid":
        info = _dashboard(data)
        if info is None:
            return None
        key = "panels"
        rows = info.pop(key)
        hint = "仅展示有查询的面板和变量定义摘要；未列出的面板或字段不能视为不存在。"
    elif tool == "get_index_set_fields" and isinstance(data.get("fields"), list):
        fields = [_pick(f, "field_name", "field_type", "is_analyzed") for f in data["fields"] if isinstance(f, dict)]
        # 先保留级别字段，避免大索引的字段说明把精确筛选所需的信息挤掉。
        fields.sort(key=lambda f: not any(s in str(f.get("field_name", "")).lower() for s in ("level", "severity")))
        key, rows = "fields", fields
        info = _pick(data, "time_field")
        hint = "仅展示部分字段，优先展示级别字段。不能据此推断未列出的字段不存在。"
    else:
        return None

    # 以完整策略或面板为单位取样，不能把表达式截到一半。保留可继续查详情的定位信息。
    original_count = result.get("original_count", len(rows))
    view = {**result, "data": info, "truncated": True, "original_count": original_count, "truncation_hint": hint}
    for headings_only in (False, True):
        # 大面板可能只有一条查询就超过预算，此时仍应尝试后面较小的完整面板。
        info[key] = []
        view["returned"] = 0
        for row in rows[:100]:
            if headings_only:
                row = _pick(row, "id", "title", "name", "is_enabled", "field_name")
            if not row:
                continue
            if len(info[key]) >= 10 and key != "fields":
                break
            info[key].append(row)
            view["returned"] = len(info[key])
            if not fits(view):
                info[key].pop()
                view["returned"] -= 1
        if (info[key] or not rows) and fits(view):
            return view
    return None

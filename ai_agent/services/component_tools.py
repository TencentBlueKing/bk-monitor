"""Catalog-backed component discovery and validated publication."""

from collections.abc import Mapping
from functools import wraps
import json

from asgiref.sync import sync_to_async

from ai_agent.services.alert_diagnosis_cards import extract_observability_from_evidence
from ai_agent.services.card_interactions import decorate_trusted_card_data
from ai_agent.services.generative_ui import (
    CARD_COMPONENT_MAP,
    CONTRACT_VERSION,
    PublicationStorageError,
    _safe_close_old_connections,
    component_catalog,
    resolve_canonical_card_type,
    sdk_component_catalog,
)
from ai_agent.services.log_records import complete_log_trend, safe_log_query
from ai_agent.services.tool_presentation import _err, _ok_receipt

_OBSERVABILITY_CARDS = {"alert_list", "event_records", "log_records", "metric_series"}
_ACTION_FIELDS = frozenset(
    {
        "action",
        "actions",
        "addToChat",
        "addToChatPrompt",
        "blockId",
        "detailRef",
        "eventId",
        "requestMessageId",
        "fieldInteractions",
        "href",
        "interaction",
        "prompt",
        "promptAction",
        "prompts",
        "reference",
        "referenceIds",
        "showAddToChat",
        "target",
        "url",
    }
)
_CONTEXT_FIELDS = (
    "alert_id",
    "app_name",
    "trace_id",
    "span_id",
    "service_name",
    "index_set_id",
    "table_id",
    "table",
    "query_string",
    "data_source_label",
    "data_type_label",
)
_TRIMMED_CONTEXT_FIELDS = frozenset(
    {
        "alert_id",
        "app_name",
        "trace_id",
        "span_id",
        "service_name",
        "table_id",
        "table",
        "data_source_label",
        "data_type_label",
    }
)


def query_context_from_evidence(entry):
    arguments = {**(entry.get("arguments") or {}), **(entry.get("resource_scope") or {})}
    selected = {}
    for key in _CONTEXT_FIELDS:
        value = arguments.get(key)
        if key == "query_string" and entry.get("tool_name") == "search_logs":
            value = safe_log_query(value)
        if type(value) is int and len(str(value)) <= 1000:
            selected[key] = value
        elif isinstance(value, str) and value.strip() and len(value) <= 1000:
            selected[key] = value.strip() if key in _TRIMMED_CONTEXT_FIELDS else value
    if arguments.get("target_type") == "scene":
        selected.pop("index_set_id", None)
        selected.update(target_type="scene", index_set_ids=(entry.get("resource_scope") or {}).get("index_set_ids", []))
    if entry.get("tool_name") == "get_alert_info" and str(arguments.get("id", "")).isdigit():
        selected["alert_id"] = str(arguments["id"])
    tool_name = entry.get("tool_name")
    if isinstance(tool_name, str) and tool_name.strip():
        selected["source_tool"] = tool_name.strip()
    window = entry.get("time_window")
    if isinstance(window, dict):
        selected["time_window"] = window
    return selected


def _without_actions(value):
    if isinstance(value, Mapping):
        return {key: _without_actions(child) for key, child in value.items() if key not in _ACTION_FIELDS}
    if isinstance(value, list):
        return [_without_actions(child) for child in value]
    return value


def _trace_card(data: dict, *, app_name: str = "") -> dict | None:
    summary = data.get("trace_summary")
    if not isinstance(summary, dict):
        return None
    resolved_app = str(summary.get("app_name") or app_name or "").strip()
    error_samples = summary.get("error_samples") if isinstance(summary.get("error_samples"), list) else []
    slowest = summary.get("slowest_children") if isinstance(summary.get("slowest_children"), list) else []
    use_errors = bool(summary.get("error_count") and error_samples)
    rows = error_samples if use_errors else slowest
    if not rows:
        return None
    items = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        is_cross_app = row.get("cross_app") is True
        duration = row.get("duration_us")
        label = str(
            row.get("spanName") or ("跨应用 Span" if is_cross_app else ("错误 Span" if use_errors else "子调用"))
        )
        title = f"{label} · {duration / 1000:.2f} ms" if isinstance(duration, int | float) else label
        item = {
            "id": f"span-{i}",
            **{k: str(v) for k in ("spanId", "traceId", "serviceName", "spanName") if (v := row.get(k))},
            "title": title,
        }
        if resolved_app and not is_cross_app:
            item["appName"] = resolved_app
        if use_errors and not is_cross_app:
            err_msg = str(row.get("status_message") or "").strip()
            if not err_msg and isinstance(row.get("error_events"), list):
                for ev in row["error_events"]:
                    if isinstance(ev, dict):
                        err_msg = str(
                            ev.get("exception.message")
                            or ev.get("error.message")
                            or ev.get("exception.type")
                            or ev.get("error.type")
                            or ""
                        ).strip()
                        if err_msg:
                            break
            if err_msg:
                item["error"] = err_msg
        items.append(item)
    if not items:
        return None
    tail = "下方展示错误 Span 样本。" if use_errors else "下方展示最慢的子调用。"
    return {
        "data": {
            "items": items,
            "summary": f"详情返回 {summary['span_count']} 个 Span，{summary['error_count']} 个标记错误。{tail}",
        }
    }


def _run_component_handler(fn):
    @sync_to_async(thread_sensitive=False)
    @wraps(fn)
    def invoke(**kwargs):
        try:
            return fn(**kwargs)
        finally:
            _safe_close_old_connections()

    return invoke


def _create_component_turn(collector):
    try:
        from hermes_core.generative_ui import GenerativeUITurn
    except ModuleNotFoundError as error:
        if error.name != "hermes_core.generative_ui":
            raise
        # Older optional runtimes still expose HermesTool without the UI module.
        return None

    catalog = sdk_component_catalog()

    def resolve(component, evidence, hints):
        if evidence is None:
            return hints
        if evidence.source != component:
            raise ValueError("组件与查询投影不匹配。")
        return evidence.data if evidence.data is not None else hints

    return GenerativeUITurn(
        catalog,
        resolve=resolve,
        allow_without_evidence=[n for n in catalog.names if resolve_canonical_card_type(n) not in _OBSERVABILITY_CARDS],
        max_cards=collector.max_cards,
    )


def build_component_tools(collector, *, suggested_alert_id: str | None = None):
    from hermes_core import HermesTool

    from ai_agent.services.observability_tools import capture_user_context

    user = capture_user_context()
    if user is None or user.username != collector.username or collector.bk_biz_id in (None, 0, -1):
        return []

    if collector.component_turn is None:
        collector.component_turn = _create_component_turn(collector)
    turn = collector.component_turn

    def lookup_component(query="", component=""):
        if turn is not None:
            try:
                return json.dumps(turn.lookup_component(query=query, component=component), ensure_ascii=False)
            except ValueError as error:
                return _err(getattr(error, "code", "invalid_arguments"), "请检查组件名称和检索条件。")
        catalog = component_catalog()
        if component:
            if component not in catalog:
                return _err("unknown_component", "组件未注册。")
            return json.dumps(
                {"component": component, "version": CONTRACT_VERSION, **catalog[component]}, ensure_ascii=False
            )
        terms = query.lower().split()
        matches = []
        for name, meta in catalog.items():
            description = meta.get("description", "")
            canonical = resolve_canonical_card_type(name)
            title = CARD_COMPONENT_MAP.get(canonical, {}).get("title", "")
            if all(word in f"{name} {title} {description}".lower() for word in terms):
                matches.append({"component": name, "description": description})
        return json.dumps({"version": CONTRACT_VERSION, "components": matches}, ensure_ascii=False)

    @_run_component_handler
    def publish_component(component, version, result_ref="", props=None):
        if not isinstance(component, str) or version != CONTRACT_VERSION or component not in component_catalog():
            return _err("unsupported_component", "组件或版本不可用，请先查询当前组件目录。")
        if not isinstance(result_ref, str):
            return _err("invalid_evidence_ref", "请引用本轮成功的查询结果。")
        entry = collector.evidence_store.get(result_ref) if result_ref else None
        if result_ref and entry is None:
            return _err("invalid_evidence_ref", "请引用本轮成功的查询结果。")
        canonical = resolve_canonical_card_type(component)
        if canonical in _OBSERVABILITY_CARDS and entry is None:
            return _err("invalid_evidence_ref", "请引用本轮成功的查询结果。")
        if suggested_alert_id and canonical == "alert_conclusion":
            return _err(
                "alert_conclusion_requires_evidence", "告警追问请使用 publish_alert_conclusion_card 核验后发布。"
            )
        context = query_context_from_evidence(entry) if entry else {}
        receipt_extra = None
        try:
            trusted_evidence_card = False
            if entry and canonical in _OBSERVABILITY_CARDS:
                clean_caller = _without_actions(props) if isinstance(props, dict) else {}
                extra_kwargs = {}
                if canonical == "metric_series":
                    result_hint = (
                        clean_caller.get("data", {}).get("result")
                        if isinstance(clean_caller.get("data"), dict)
                        and isinstance(clean_caller["data"].get("result"), dict)
                        else {}
                    )
                    caller_title = result_hint.get("title") or clean_caller.get("title") or ""
                    if isinstance(caller_title, str) and caller_title.strip():
                        extra_kwargs["title"] = caller_title.strip()
                    if result_hint.get("dimensions") is not None:
                        extra_kwargs["dimensions"] = result_hint["dimensions"]
                data, _ = extract_observability_from_evidence(canonical, entry, **extra_kwargs)
                if canonical == "log_records":
                    complete_log_trend(data, entry, collector, user)
                    receipt_extra = {"match_count": data["result"]["matchCount"]}
                props = {"data": data}
                trusted_evidence_card = True
            if entry and canonical == "alert_trace" and entry["tool_name"] == "get_trace_detail":
                resolved_app = str(context.get("app_name") or "").strip()
                props = _trace_card(entry["data"], app_name=resolved_app)
                trusted_evidence_card = props is not None
                if trusted_evidence_card:
                    context["trusted_trace_source"] = "apm_trace_detail"
                    if resolved_app:
                        context["app_name"] = resolved_app
            if not isinstance(props, dict):
                return _err("component_props_required", "请查看组件参数契约并提供符合契约的数据。")
            sanitized_props = _without_actions(props)
            if trusted_evidence_card and isinstance(sanitized_props.get("data"), dict):
                merged_event_query = (
                    {**(entry.get("arguments") or {}), **(entry.get("resource_scope") or {})}
                    if entry and canonical == "event_records"
                    else None
                )
                sanitized_props["data"] = decorate_trusted_card_data(
                    canonical,
                    sanitized_props["data"],
                    bk_biz_id=collector.bk_biz_id,
                    event_query=merged_event_query,
                    time_window=entry.get("time_window") if entry else None,
                    query_context=context,
                )

            def stage_component(projected):
                # Only the server projection of an authorized query can supply interactions.
                # Keep references with different follow-up contexts distinct even for identical text.
                sdk_ref = ""
                if entry:
                    sdk_ref = turn.record_result(component, projected if trusted_evidence_card else None)
                hints = None if trusted_evidence_card else {k: v for k, v in projected.items() if k != "blockId"}
                receipt = turn.publish_component(component, version, result_ref=sdk_ref, props=hints)
                return receipt["publication_id"]

            ref = collector.publish(
                component,
                props=sanitized_props,
                source_alert_id=str(context.get("alert_id") or ""),
                query_context=context,
                stage_component=stage_component if turn is not None else None,
            )
        except PublicationStorageError as error:
            return _err("storage_error", str(error))
        except ValueError as error:
            return _err(getattr(error, "code", "validation_error"), str(error))
        return _ok_receipt(title=ref["title"], refs=[ref], extra=receipt_extra)

    return [
        HermesTool(
            name="lookup_component",
            description="召回可渲染的已注册组件。指定组件 ID 后返回版本和属性 Schema。空条件列出全部组件。",
            parameters={
                "type": "object",
                "properties": {"query": {"type": "string"}, "component": {"type": "string"}},
                "additionalProperties": False,
            },
            handler=lookup_component,
        ),
        HermesTool(
            name="publish_component",
            description="发布已注册的组件。指标趋势、告警列表、日志明细和事件列表必须原样传入本轮成功查询的 result_ref。",
            parameters={
                "type": "object",
                "properties": {
                    "component": {"type": "string"},
                    "version": {"type": "string"},
                    "result_ref": {"type": "string"},
                    "props": {"type": "object"},
                },
                "required": ["component", "version"],
                "additionalProperties": False,
            },
            handler=publish_component,
        ),
    ]

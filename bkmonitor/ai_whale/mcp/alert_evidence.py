"""One-hop first-party in-process alert evidence pack for Monitor XiaoJing MCP Anywhere."""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any

from django.conf import settings
from django.db import close_old_connections
from rest_framework.exceptions import PermissionDenied, ValidationError

from ai_agent.services.alert_diagnosis_cards import load_and_project_alert_diagnosis
from ai_agent.services.alert_instances import InstanceQuery
from ai_agent.services.alert_log_query import AlertLogScope, LogScopeError
from ai_agent.services.alert_timeline import alert_status, alert_timeline
from ai_agent.services.observability_tools import (
    AuthorizationUnavailable as ObsAuthorizationUnavailable,
    CapturedUserContext,
    InlineObservabilityError,
    InlineObservabilitySession,
    InlinePermissionDenied,
    inprocess_request_scope,
)
from ai_whale.mcp.alert_graph import authorize_graph_query, read_authorized_alert_graph, verify_query_alert
from ai_whale.mcp.contracts import (
    ALERT_ID_RE,
    SCHEMA_VERSION,
    build_web_url,
    format_shanghai_iso,
    parse_monitor_web_url,
    sanitize_untrusted_text,
)
from ai_whale.mcp.identity import (
    WhaleActor,
    authorize_business_id,
    authorize_observability_tool,
    resolve_authorized_business,
)
from ai_whale.mcp.settings import EVIDENCE_TIMEOUT_SECONDS, parse_strict_biz_id

logger = logging.getLogger("ai_whale")

_MAX_WORKERS = 4
_ALERT_DOC_FIELDS = [
    "id",
    "bk_tenant_id",
    "event.bk_biz_id",
    "event.target_type",
    "event.target",
    "alert_name",
    "severity",
    "status",
    "is_ack",
    "is_handled",
    "is_shielded",
    "strategy_id",
    "begin_time",
    "create_time",
    "first_anomaly_time",
    "end_time",
    "latest_time",
    "update_time",
    "ack_duration",
    "extra_info",
]


def _make_captured_user(actor: WhaleActor) -> CapturedUserContext:
    return CapturedUserContext(user=actor.user, username=actor.username, tenant_id=actor.tenant_id)


def _new_obs_session(captured: CapturedUserContext, bk_biz_id: int, alert_id: str) -> InlineObservabilitySession:
    return InlineObservabilitySession(
        user_ctx=captured,
        bk_biz_id=bk_biz_id,
        direct_alert_id=alert_id,
    )


def _invoke_tool(session: Any, payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """Execute a real single-dict InlineObservabilitySession.execute_tool call with normalized status."""
    try:
        res = session.execute_tool(payload)
    except InlinePermissionDenied:
        return "permission_denied", None
    except (ObsAuthorizationUnavailable, InlineObservabilityError) as exc:
        logger.info(
            "Whale evidence tool unavailable: tool=%s error_type=%s", payload.get("tool_name"), type(exc).__name__
        )
        return "unavailable", None
    except Exception as exc:
        logger.info("Whale evidence tool failed: tool=%s error_type=%s", payload.get("tool_name"), type(exc).__name__)
        return "unavailable", None

    if not isinstance(res, dict) or res.get("isError"):
        err = str(res.get("error") or "") if isinstance(res, dict) else ""
        return ("permission_denied" if "permission" in err.lower() else "unavailable"), None
    if res.get("status") in {"failed", "error", "unavailable", "permission_denied"} or res.get("result") is False:
        return ("permission_denied" if res.get("status") == "permission_denied" else "unavailable"), None
    if res.get("status") in {"partial", "partial_result"} or res.get("truncated") or res.get("is_partial"):
        return "partial", res
    return "ok", res


def _lookup_verified_alert_doc(actor: WhaleActor, alert_id: str, expected_biz_id: int | None) -> tuple[Any, int]:
    """Fetch minimal alert ownership fields and strictly verify tenant, business, and IAM access."""
    from bkmonitor.documents import AlertDocument

    docs = AlertDocument.mget(ids=[alert_id], fields=_ALERT_DOC_FIELDS)
    if not docs:
        raise PermissionDenied("无权访问该告警，或告警不存在")
    (doc,) = docs
    if str(getattr(doc, "id", "")) != alert_id:
        raise PermissionDenied("无权访问该告警，或告警不存在")

    doc_tenant = getattr(doc, "bk_tenant_id", None)
    if doc_tenant and str(doc_tenant) != actor.tenant_id:
        raise PermissionDenied("无权访问该告警，或告警不存在")
    if getattr(settings, "ENABLE_MULTI_TENANT_MODE", False) and not doc_tenant:
        raise PermissionDenied("无权访问该告警，或告警不存在")

    event = getattr(doc, "event", None)
    doc_biz = parse_strict_biz_id(getattr(event, "bk_biz_id", None))
    if doc_biz is None:
        raise PermissionDenied("无权访问该告警，或告警不存在")
    if expected_biz_id is not None and doc_biz != expected_biz_id:
        raise PermissionDenied("无权访问该告警，或告警不存在")

    authorize_business_id(actor, doc_biz)
    # Enforce exact alarm-detail IAM permission (`using_alarm_mcp` / native `view_event_v2`) before exposing facts!
    authorize_observability_tool(
        actor,
        doc_biz,
        "get_alert_info",
        resource_context={"bk_biz_id": doc_biz, "id": alert_id},
    )
    return doc, doc_biz


def _extract_alert_facts(
    alert_doc: Any, alert_info: dict[str, Any] | None, bk_biz_id: int, alert_id: str
) -> dict[str, Any]:
    raw = alert_info if isinstance(alert_info, dict) else {}
    extra = (
        raw.get("extra_info")
        if isinstance(raw.get("extra_info"), dict)
        else (getattr(alert_doc, "extra_info", None) or {})
    )
    begin_raw = (
        raw.get("first_anomaly_time")
        or raw.get("begin_time")
        or getattr(alert_doc, "first_anomaly_time", None)
        or getattr(alert_doc, "begin_time", None)
    )
    end_raw = raw.get("end_time") or getattr(alert_doc, "end_time", None)
    last_raw = (
        extra.get("latest_abnormal_event_time") or raw.get("latest_time") or getattr(alert_doc, "latest_time", None)
    )
    status_val = alert_status(raw) if raw else str(getattr(alert_doc, "status", "") or "UNKNOWN")

    begin_int = int(begin_raw) if isinstance(begin_raw, int | float) and not isinstance(begin_raw, bool) else None
    end_int = int(end_raw) if isinstance(end_raw, int | float) and not isinstance(end_raw, bool) else None
    last_int = int(last_raw) if isinstance(last_raw, int | float) and not isinstance(last_raw, bool) else None

    dimensions: dict[str, str] = {}
    for row in raw.get("dimensions") or []:
        if isinstance(row, dict) and row.get("key") is not None:
            dimensions[str(row["key"])[:64]] = sanitize_untrusted_text(row.get("value"), max_length=120)

    def _tri_bool(field: str) -> bool | None:
        val = raw.get(field, getattr(alert_doc, field, None))
        return val if isinstance(val, bool) else None

    return {
        "alert_id": alert_id,
        "bk_biz_id": bk_biz_id,
        "alert_name": sanitize_untrusted_text(
            raw.get("alert_name") or getattr(alert_doc, "alert_name", ""), max_length=160
        ),
        "status": status_val,
        "severity": raw.get("severity")
        if isinstance(raw.get("severity"), int)
        else getattr(alert_doc, "severity", None),
        "strategy_id": raw.get("strategy_id")
        if isinstance(raw.get("strategy_id"), int)
        else getattr(alert_doc, "strategy_id", None),
        "is_ack": _tri_bool("is_ack"),
        "is_handled": _tri_bool("is_handled"),
        "is_shielded": _tri_bool("is_shielded"),
        "first_anomaly": format_shanghai_iso(begin_int),
        "generated": format_shanghai_iso(raw.get("create_time") or getattr(alert_doc, "create_time", None)),
        "last_anomaly": format_shanghai_iso(last_int),
        "recovered": format_shanghai_iso(end_int) if status_val == "RECOVERED" and end_int else None,
        "anomaly_span_seconds": (last_int - begin_int) if begin_int and last_int and last_int >= begin_int else None,
        "to_recovery_seconds": (end_int - begin_int)
        if status_val == "RECOVERED" and begin_int and end_int and end_int >= begin_int
        else None,
        "dimensions": dimensions,
        "web_url": build_web_url(bk_biz_id, alert_id=alert_id),
    }


def _project_strategy_snapshot(raw: Any, severity: int | None) -> dict[str, Any]:
    if (
        not isinstance(raw, dict)
        or not raw
        or raw.get("is_partial")
        or raw.get("truncated")
        or raw.get("status") in {"failed", "error", "unavailable", "permission_denied"}
        or raw.get("result") is False
    ):
        return {"status": "unavailable"}
    result: dict[str, Any] = {
        "status": "ok",
        "strategy_id": raw.get("id"),
        "name": sanitize_untrusted_text(raw.get("name"), max_length=120),
        "version": str(raw.get("version") or ""),
    }
    for detect in raw.get("detects") or []:
        if isinstance(detect, dict) and detect.get("level") == severity:
            trigger = detect.get("trigger_config") or {}
            recovery = detect.get("recovery_config") or {}
            result["trigger_config"] = {
                "check_window": trigger.get("check_window"),
                "count": trigger.get("count"),
            }
            result["recovery_window"] = recovery.get("check_window")
            break
    return result


def _project_diagnosis(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"status": "unavailable"}
    status = str(raw.get("status") or "unavailable")
    mapped = {
        "ready": "available",
        "running": "running",
        "analysis_task_missing": "not_found",
        "no_precomputed_analysis": "not_found",
        "permission_denied": "forbidden",
    }.get(status, "unavailable")
    out: dict[str, Any] = {"status": mapped, "raw_status": status}
    if mapped == "available":
        cards = raw.get("cards") if isinstance(raw.get("cards"), list) else []
        out["card_types"] = [str(c.get("card_type") or "") for c in cards if isinstance(c, dict)]
        out["summary"] = sanitize_untrusted_text(raw.get("summary") or raw.get("hint") or "", max_length=400)
        summary = raw.get("alert_summary") if isinstance(raw.get("alert_summary"), dict) else {}
        if summary.get("report_note"):
            out["report_note"] = sanitize_untrusted_text(summary["report_note"], max_length=200)
    elif raw.get("hint"):
        out["message"] = sanitize_untrusted_text(raw["hint"], max_length=200)
    return out


def _read_authorized_traces(actor, bk_biz_id, alert_id):
    """Check the actual target chosen by the resource, before its first Span query."""
    from fta_web.alert_v2.resources import AlertTracesResource

    authorized_app = None
    no_target = False

    def authorize_traces(alert, target):
        nonlocal authorized_app, no_target
        verify_query_alert(alert, actor, alert_id, bk_biz_id)
        if target is None:
            no_target = True
            return
        name = target.get("app_name")
        if not isinstance(name, str) or not name.strip() or name != name.strip():
            raise PermissionDenied()
        authorize_observability_tool(
            actor, bk_biz_id, "search_spans", resource_context={"bk_biz_id": bk_biz_id, "app_name": name}
        )
        authorized_app = name

    authorize_observability_tool(
        actor, bk_biz_id, "get_alert_traces", resource_context={"bk_biz_id": bk_biz_id, "alert_id": alert_id}
    )
    data = AlertTracesResource(context={"authorize_traces": authorize_traces}).request(alert_id=alert_id)
    rows = data.get("list")
    if not isinstance(rows, list):
        raise ValueError("Invalid trace result")
    if no_target and not rows and not data.get("query_config"):
        return {"query_config": {}, "list": []}, {"no_apm_target": True}
    if not authorized_app or any(row.get("app_name") != authorized_app for row in rows):
        raise PermissionDenied()
    return data, {"app_name": authorized_app}


def read_inline_alert(actor, bk_biz_id, tool_name, alert_id, *, start_time=None, end_time=None):
    """Apply the same source checks to the synchronous evidence pack and MCP chat tools."""
    if tool_name == "get_alert_traces":
        return _read_authorized_traces(actor, bk_biz_id, alert_id)
    if tool_name != "alert_graph_query":
        raise PermissionDenied()
    from ai_agent.services.observability_tools import _read_alert_graph

    scope = {}

    def guard(alert, params):
        scope["index_set_ids"] = authorize_graph_query(actor, bk_biz_id, alert_id, alert, params)

    data = _read_alert_graph(
        alert_id=alert_id, bk_biz_id=bk_biz_id, start_time=start_time, end_time=end_time, authorize_graph=guard
    )
    if "index_set_ids" not in scope:
        raise PermissionDenied()
    return data, scope


def _fetch_authorized_traces(actor, bk_biz_id, alert_id):
    try:
        data, _ = _read_authorized_traces(actor, bk_biz_id, alert_id)
    except PermissionDenied:
        return _project_traces("permission_denied", None)
    return _project_traces("partial" if data.get("is_partial") else "ok", {"data": data})


def _project_traces(status: str, raw: dict[str, Any] | None) -> dict[str, Any]:
    if status in {"permission_denied", "unavailable"} or raw is None:
        return {"status": status, "items": []}
    data = raw.get("data")
    rows = data.get("list") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    if not isinstance(rows, list) or not rows:
        return {"status": "partial" if status == "partial" else "empty", "total": 0, "items": []}
    items = []
    for row in rows[:10]:
        if not isinstance(row, dict):
            continue
        items.append(
            {
                "trace_id": str(row.get("trace_id") or "")[:64],
                "app_name": sanitize_untrusted_text(row.get("app_name"), max_length=80),
                "root_service": sanitize_untrusted_text(row.get("root_service"), max_length=80),
                "root_span_name": sanitize_untrusted_text(row.get("root_span_name"), max_length=120),
                "error": bool(row.get("error")),
                "duration_ms": row.get("trace_duration") or row.get("duration_ms"),
            }
        )
    return {
        "status": "partial" if status == "partial" else "ok",
        "total": data.get("total", len(rows)) if isinstance(data, dict) else len(rows),
        "error_count": sum(1 for item in items if item["error"]),
        "items": items,
    }


def _fetch_logs_summary(
    session: InlineObservabilitySession, alert_info: dict[str, Any], alert_id: str, bk_biz_id: int
) -> dict[str, Any]:
    """Summarize correlated log hits using the real AlertLogScope metadata + trace_only protocol (no raw bodies)."""
    try:
        scope = AlertLogScope.from_alert(alert_info, alert_id, bk_biz_id)
    except LogScopeError:
        return {"status": "insufficient_correlation", "reason": "告警未携带唯一可关联的日志上下文"}

    rel_status, rel_res = _invoke_tool(
        session, {"tool_name": "get_alert_log_relations", "tool_args": {"alert_id": alert_id}}
    )
    if rel_status in {"permission_denied", "unavailable"} or rel_res is None:
        return {"status": rel_status, "reason": "无法读取告警关联日志关系"}

    rel_data = rel_res.get("data")
    relations = rel_data if isinstance(rel_data, list) else (rel_data.get("list") if isinstance(rel_data, dict) else [])
    if scope is None:
        if not relations:
            return {"status": "insufficient_correlation", "reason": "该告警未配置关联日志索引集"}
        return {
            "status": "linked_only",
            "index_set_count": len(relations),
            "reason": "已发现关联日志索引集，需通过深度提问按具体关键词检索",
        }

    try:
        index_id = scope.index_id(relations)
    except LogScopeError as exc:
        return {"status": "insufficient_correlation", "reason": sanitize_untrusted_text(str(exc), max_length=160)}

    meta_status, meta_res = _invoke_tool(
        session, {"tool_name": "get_index_set_fields", "tool_args": {"index_set_id": index_id}}
    )
    if meta_status == "permission_denied":
        return {"status": "permission_denied"}
    if meta_status == "unavailable" or meta_res is None:
        return {"status": meta_status, "index_set_id": index_id}

    try:
        # Use trace_only=True so raw log bodies are never pulled or returned by the fast path.
        query_payload = scope.query(index_id, meta_res.get("data") or {}, trace_only=True)
    except LogScopeError:
        # If index has no trace_id field, still report linked index cleanly without raw log bodies.
        return {
            "status": "linked_only",
            "index_set_id": index_id,
            "reason": "已定位唯一关联索引集，建议通过深度提问按字段筛选错误日志",
        }

    search_status, search_res = _invoke_tool(session, query_payload)
    if search_status == "permission_denied":
        return {"status": "permission_denied"}
    if search_status == "unavailable" or search_res is None:
        return {"status": search_status, "index_set_id": index_id}

    try:
        summary = scope.summarize(search_res.get("data") or {}, trace_only=True)
    except LogScopeError as exc:
        return {
            "status": "partial",
            "index_set_id": index_id,
            "reason": sanitize_untrusted_text(str(exc), max_length=160),
        }

    return {
        "status": "ok" if (summary.query_complete and search_status == "ok") else "partial",
        "index_set_id": index_id,
        "checked_samples": summary.size,
        "hit_samples": summary.size,
        "trace_ids_count": len(summary.trace_counts),
        "summary": sanitize_untrusted_text(summary.answer, max_length=320),
        "window": {
            "start": format_shanghai_iso(scope.start),
            "end": format_shanghai_iso(scope.end),
        },
    }


def _count_target_items(data: Any) -> int:
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        for key in ("target_list", "list", "items", "hosts", "pods"):
            val = data.get(key)
            if isinstance(val, list):
                return len(val)
        return 0
    return 0


def _fetch_instances_summary(
    session: InlineObservabilitySession, alert_info: dict[str, Any], alert_id: str, bk_biz_id: int
) -> dict[str, Any]:
    """Identify affected instances with explicit correlation strength."""
    try:
        inst_query = InstanceQuery.from_alert(alert_info, alert_id, bk_biz_id)
    except LogScopeError:
        inst_query = None

    span_summary = None
    if inst_query is not None:
        span_status, span_res = _invoke_tool(session, inst_query.query())
        if span_status == "ok" and span_res is not None:
            span_summary = inst_query.summarize_with_counts(span_res.get("data") or {})
            if span_summary and (span_summary.instance_count or span_summary.pod_count):
                return {
                    "status": "ok",
                    "correlation_strength": "observed_span_error",
                    "instance_count": span_summary.instance_count,
                    "pod_count": span_summary.pod_count,
                    "span_count": span_summary.span_count,
                    "summary": sanitize_untrusted_text(span_summary.answer, max_length=320),
                }

    # Fall back to alert target endpoints (K8s / Host) with explicit real target_list counting.
    for tool_name, kind in (("get_alert_k8s_target", "k8s_target"), ("get_alert_host_target", "host_target")):
        t_status, res = _invoke_tool(session, {"tool_name": tool_name, "tool_args": {"alert_id": alert_id}})
        if t_status in {"ok", "partial"} and res is not None:
            count = _count_target_items(res.get("data"))
            if count > 0:
                return {
                    "status": "partial" if t_status == "partial" else "ok",
                    "correlation_strength": "alert_target",
                    "target_kind": kind,
                    "target_count": count,
                }

    return {
        "status": "insufficient_correlation",
        "correlation_strength": "insufficient",
        "reason": "未从告警上下文与关联目标中定位到具体受影响实例",
        **({"summary": sanitize_untrusted_text(span_summary.answer, max_length=320)} if span_summary else {}),
    }


def _build_next_actions(
    *,
    alert_id: str,
    bk_biz_id: int,
    diagnosis: dict[str, Any] | None,
    traces: dict[str, Any] | None,
    logs: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    if diagnosis and diagnosis.get("status") == "running":
        actions.append(
            {
                "tool": "whale_get_alert_evidence",
                "arguments": {"alert_id": alert_id, "bk_biz_id": bk_biz_id},
                "reason": "独立分析任务仍在执行中，可稍后重新读取最新结论",
            }
        )
    if traces and traces.get("status") == "ok" and traces.get("error_count", 0) > 0:
        actions.append(
            {
                "tool": "whale_ask",
                "requires_new_idempotency_key": True,
                "arguments": {
                    "new_session": True,
                    "bk_biz_id": bk_biz_id,
                    "message": f"结合告警 {alert_id} 的异常调用链与耗时分布，分析首个报错节点及根因。",
                },
                "reason": "已命中异常 Trace，可由调用方生成新 idempotency_key 发起多轮链路深度归因",
            }
        )
    elif logs and logs.get("status") in {"ok", "partial", "linked_only"}:
        actions.append(
            {
                "tool": "whale_ask",
                "requires_new_idempotency_key": True,
                "arguments": {
                    "new_session": True,
                    "bk_biz_id": bk_biz_id,
                    "message": f"分析告警 {alert_id} 期间关联日志的主要报错模式与触发原因。",
                },
                "reason": "存在关联日志，可由调用方生成新 idempotency_key 发起聚类分析",
            }
        )
    return actions[:3]


def get_alert_evidence(
    actor: WhaleActor,
    *,
    alert_id: str = "",
    web_url: str = "",
    bk_biz_id: Any = None,
    bk_biz_name: str = "",
    include_metric: bool = True,
    include_diagnosis: bool = True,
    include_instances: bool = True,
    include_traces: bool = True,
    include_logs: bool = True,
    alert_lookup_fn=None,
    session_factory=None,
    diagnosis_fn=None,
) -> dict[str, Any]:
    """One-hop first-party in-process alert evidence pack (zero inner LLM, zero bkoauth cookie trap)."""
    url_biz_id = None
    if web_url:
        parsed = parse_monitor_web_url(web_url, field_name="web_url")
        if not parsed.get("alert_id"):
            raise ValidationError({"web_url": "链接未包含告警 ID"})
        if alert_id and alert_id != parsed["alert_id"]:
            raise ValidationError({"alert_id": "指定的告警 ID 与链接不一致"})
        alert_id = parsed["alert_id"]
        url_biz_id = parsed.get("bk_biz_id")

    if not isinstance(alert_id, str) or not ALERT_ID_RE.fullmatch(alert_id):
        raise ValidationError({"alert_id": "告警 ID 必须为 1–32 位纯数字字符串"})

    expected_biz: int | None = url_biz_id
    if bk_biz_id is not None or bk_biz_name:
        space, resolution_err = resolve_authorized_business(actor, bk_biz_id=bk_biz_id, bk_biz_name=bk_biz_name)
        if resolution_err is not None:
            return {"schema_version": SCHEMA_VERSION, **resolution_err}
        if expected_biz is not None and expected_biz != space["bk_biz_id"]:
            raise PermissionDenied("指定的业务与链接中的业务不一致")
        expected_biz = space["bk_biz_id"]

    lookup = alert_lookup_fn or _lookup_verified_alert_doc
    alert_doc, resolved_biz = lookup(actor, alert_id, expected_biz)
    captured = _make_captured_user(actor)
    mk_session = session_factory or _new_obs_session
    diag_loader = diagnosis_fn or load_and_project_alert_diagnosis

    deadline = time.monotonic() + EVIDENCE_TIMEOUT_SECONDS
    warnings: list[str] = []

    # Primary alert detail + strategy snapshot (single-dict real protocol; preserves `_authorized_graph`!).
    alert_info: dict[str, Any] | None = None
    strategy_raw: dict[str, Any] | None = None
    primary_session = mk_session(captured, resolved_biz, alert_id)
    with inprocess_request_scope(captured, resolved_biz):
        info_status, info_res = _invoke_tool(
            primary_session, {"tool_name": "get_alert_info", "tool_args": {"id": alert_id}}
        )
        if info_status == "permission_denied":
            raise PermissionDenied("当前账号无权查看该告警详情")
        if info_status in {"ok", "partial"} and info_res is not None and isinstance(info_res.get("data"), dict):
            alert_info = info_res["data"]
        else:
            warnings.append("告警详情补查未完全成功，已基于最小告警文档返回基础事实。")

        if time.monotonic() < deadline:
            snap_status, snap_res = _invoke_tool(
                primary_session, {"tool_name": "get_strategy_snapshot", "tool_args": {"id": alert_id}}
            )
            if snap_status == "ok" and snap_res is not None and isinstance(snap_res.get("data"), dict):
                strategy_raw = snap_res["data"]

    alert_facts = _extract_alert_facts(alert_doc, alert_info, resolved_biz, alert_id)
    timeline_input = alert_info or {
        "id": alert_id,
        "bk_biz_id": resolved_biz,
        "status": alert_facts["status"],
        "begin_time": getattr(alert_doc, "begin_time", None),
        "first_anomaly_time": getattr(alert_doc, "first_anomaly_time", None),
        "create_time": getattr(alert_doc, "create_time", None),
        "end_time": getattr(alert_doc, "end_time", None),
        "latest_time": getattr(alert_doc, "latest_time", None),
    }
    timeline_text = alert_timeline(timeline_input, alert_id=alert_id, bk_biz_id=resolved_biz) or ""
    strategy_summary = _project_strategy_snapshot(strategy_raw, alert_facts.get("severity"))

    # Determine interval_seconds from strategy/graph panel when available.
    interval_seconds = None
    if isinstance(alert_info, dict):
        try:
            interval_seconds = alert_info["graph_panel"]["targets"][0]["data"]["query_configs"][0].get("interval")
        except (KeyError, IndexError, TypeError):
            interval_seconds = None

    # Parallel bounded fan-out — each worker creates its own InlineObservabilitySession to avoid RLock serialization.
    results: dict[str, Any] = {
        "metrics": {"status": "not_requested"} if not include_metric else {"status": "timeout"},
        "diagnosis": {"status": "not_requested"} if not include_diagnosis else {"status": "timeout"},
        "instances": {"status": "not_requested"} if not include_instances else {"status": "timeout"},
        "traces": {"status": "not_requested"} if not include_traces else {"status": "timeout"},
        "logs": {"status": "not_requested"} if not include_logs else {"status": "timeout"},
    }

    def _run_branch(name: str, fn):
        try:
            with inprocess_request_scope(captured, resolved_biz):
                return name, fn()
        except Exception as exc:
            logger.info("Whale alert evidence branch %s failed: error_type=%s", name, type(exc).__name__)
            return name, {"status": "unavailable"}
        finally:
            close_old_connections()

    # Compute safe graph query window [begin - 30m, latest + 10m] for general alert graph fallback.
    raw_begin = (
        (alert_info or {}).get("first_anomaly_time")
        or (alert_info or {}).get("begin_time")
        or getattr(alert_doc, "begin_time", None)
    )
    raw_end = (
        (alert_info or {}).get("end_time")
        or (alert_info or {}).get("latest_time")
        or getattr(alert_doc, "latest_time", None)
    )
    graph_start = (
        int(raw_begin) - 1800
        if isinstance(raw_begin, int | float) and not isinstance(raw_begin, bool) and raw_begin > 0
        else None
    )
    graph_end = (
        int(raw_end) + 600
        if isinstance(raw_end, int | float) and not isinstance(raw_end, bool) and raw_end > 0
        else None
    )

    tasks: list[tuple[str, Any]] = []
    if include_metric:
        # Reuse `primary_session` so `_authorized_graph` established by `get_alert_info` is preserved!
        tasks.append(
            (
                "metrics",
                lambda: read_authorized_alert_graph(
                    session=primary_session,
                    alert_id=alert_id,
                    strategy_snapshot=strategy_raw,
                    severity=alert_facts.get("severity"),
                    interval_seconds=interval_seconds,
                    actor=actor,
                    bk_biz_id=resolved_biz,
                    start_time=graph_start,
                    end_time=graph_end,
                ),
            )
        )
    if include_diagnosis:
        tasks.append(
            (
                "diagnosis",
                lambda: _project_diagnosis(
                    diag_loader(
                        alert_id=alert_id,
                        bk_biz_id=resolved_biz,
                        components=["report"],
                        tenant_id=actor.tenant_id,
                        username=actor.username,
                    )
                ),
            )
        )
    if include_instances and alert_info is not None:
        tasks.append(
            (
                "instances",
                lambda: _fetch_instances_summary(
                    mk_session(captured, resolved_biz, alert_id), alert_info, alert_id, resolved_biz
                ),
            )
        )
    elif include_instances:
        results["instances"] = {"status": "insufficient_correlation", "correlation_strength": "insufficient"}

    if include_traces:
        tasks.append(
            (
                "traces",
                lambda: _fetch_authorized_traces(actor, resolved_biz, alert_id),
            )
        )
    if include_logs and alert_info is not None:
        tasks.append(
            (
                "logs",
                lambda: _fetch_logs_summary(
                    mk_session(captured, resolved_biz, alert_id), alert_info, alert_id, resolved_biz
                ),
            )
        )
    elif include_logs:
        results["logs"] = {"status": "insufficient_correlation", "reason": "缺少告警详情，无法定位日志关联范围"}

    if tasks:
        remaining = max(0.5, deadline - time.monotonic())
        pool = ThreadPoolExecutor(max_workers=min(_MAX_WORKERS, len(tasks)), thread_name_prefix="whale-evidence")
        futures = {pool.submit(_run_branch, name, fn): name for name, fn in tasks}
        done, not_done = wait(futures.keys(), timeout=remaining)
        for fut in done:
            try:
                name, payload = fut.result()
                results[name] = payload
            except Exception:
                results[futures[fut]] = {"status": "unavailable"}
        if not_done:
            for fut in not_done:
                fut.cancel()
                results[futures[fut]] = {"status": "timeout"}
            warnings.append("部分证据查询超过单次时间预算，已返回其余已核实证据。")
        # Non-blocking shutdown so timed-out threads never stall the API response past APIGW timeout.
        pool.shutdown(wait=False, cancel_futures=True)

    partial = (
        bool(warnings)
        or strategy_summary["status"] != "ok"
        or any(
            isinstance(results[k], dict)
            and results[k].get("status") in {"partial", "timeout", "unavailable", "permission_denied"}
            for k in ("metrics", "diagnosis", "instances", "traces", "logs")
        )
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "status": "partial" if partial else "ok",
        "alert": alert_facts,
        "timeline": timeline_text,
        "strategy": strategy_summary,
        "metrics": results["metrics"],
        "diagnosis": results["diagnosis"],
        "instances": results["instances"],
        "traces": results["traces"],
        "logs": results["logs"],
        "next_actions": _build_next_actions(
            alert_id=alert_id,
            bk_biz_id=resolved_biz,
            diagnosis=results["diagnosis"],
            traces=results["traces"],
            logs=results["logs"],
        ),
        "partial": partial,
        "warnings": list(dict.fromkeys(warnings)),
    }

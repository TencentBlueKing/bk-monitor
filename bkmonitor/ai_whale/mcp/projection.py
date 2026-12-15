"""Unified MCP result and session history projection (clean text + tools + authorized GenUI artifacts)."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ai_agent.services.generative_ui import (
    GENERATIVE_UI_EXTRA_KEY,
    GenerativeUIPublicationStore,
    strip_generative_ui_fences,
)
from ai_agent.services.tool_presentation import tool_display_name
from ai_whale.mcp.contracts import SCHEMA_VERSION, build_web_url, format_shanghai_iso, sanitize_untrusted_text
from ai_whale.mcp.coordination import WhaleRunState

_HIDDEN_ROLES = frozenset(
    {
        "system",
        "developer",
        "reasoning",
        "hidden",
        "hidden-role",
        "hidden-system",
        "hidden-user",
        "hidden-assistant",
        "hidden-guide",
        "template-system",
        "template-hidden",
        "placeholder",
        "loading",
    }
)
_TRACE_FOOTER_RE = re.compile(
    r"(?:\n{1,2}>?\s*Trace\s*ID\s*[:：]\s*`?[A-Za-z0-9_-]{8,128}`?[^\n]*|\n*<!--\s*trace_id\s*:\s*[^>]+-->)\s*$",
    re.IGNORECASE,
)
_EXTRA_UI_FENCE_RE = re.compile(r"```(?:bk-monitor-ui|generative-ui|agui-card|json-render)\b[\s\S]*?```", re.IGNORECASE)
_DEFAULT_POLL_AFTER_SECONDS = 3


def _clean_assistant_text(raw: Any) -> str:
    if not isinstance(raw, str) or not raw:
        return ""
    text = strip_generative_ui_fences(raw)
    text = _EXTRA_UI_FENCE_RE.sub("", text)
    text = _TRACE_FOOTER_RE.sub("", text).strip()
    return text


def _record_builtin(record: dict[str, Any]) -> dict[str, Any]:
    prop = record.get("property") or {}
    builtin = prop.get("builtin_property")
    return builtin if isinstance(builtin, dict) else {}


def _record_turn_id(record: dict[str, Any]) -> str:
    prop = record.get("property") or {}
    return str(prop.get("turn_id") or "")


def _record_message_id(record: dict[str, Any]) -> str:
    builtin = _record_builtin(record)
    return str(builtin.get("message_id") or record.get("message_id") or record.get("id") or "")


def _record_tool_calls(record: dict[str, Any]) -> list[dict[str, Any]]:
    builtin = _record_builtin(record)
    calls = builtin.get("tool_calls")
    if isinstance(calls, list):
        return [c for c in calls if isinstance(c, dict)]
    direct = record.get("tool_calls")
    if isinstance(direct, list):
        return [c for c in direct if isinstance(c, dict)]
    return []


def _summarize_tool_pair(call: dict[str, Any], result_record: dict[str, Any] | None) -> dict[str, Any]:
    fn = call.get("function") if isinstance(call.get("function"), dict) else {}
    raw_name = sanitize_untrusted_text(fn.get("name") or call.get("name") or "unknown", max_length=64) or "unknown"
    display = (
        sanitize_untrusted_text(fn.get("description") or tool_display_name(raw_name, None), max_length=80) or raw_name
    )
    if result_record is None:
        return {
            "name": raw_name,
            "display_name": display,
            "status": "interrupted",
            "duration_ms": None,
            "summary": f"{display}：未收到完整结果",
        }
    builtin = _record_builtin(result_record)
    raw_status = str(result_record.get("status") or "complete").lower()
    is_error = bool(builtin.get("error") or result_record.get("error") or raw_status == "error")
    additional = builtin.get("additional_kwargs") or result_record.get("additional_kwargs") or {}
    duration = additional.get("duration") if isinstance(additional, dict) else None
    duration_ms = int(duration) if isinstance(duration, int | float) and not isinstance(duration, bool) else None
    status = "failed" if is_error else "succeeded"
    return {
        "name": raw_name,
        "display_name": display,
        "status": status,
        "duration_ms": duration_ms,
        "summary": f"{display}：{'执行失败' if is_error else '已完成'}",
    }


def _strip_internal_artifact_fields(artifact: dict[str, Any]) -> dict[str, Any]:
    return {
        "publication_id": artifact["publication_id"],
        "turn_id": artifact["turn_id"],
        "assistant_message_id": artifact["assistant_message_id"],
        "sequence": artifact["sequence"],
        "contract_version": artifact["contract_version"],
        "card_type": artifact["card_type"],
        "component": artifact["component"],
        "block_id": artifact["block_id"],
        "title": artifact["title"],
        "spec": artifact["spec"],
        "fallback_text": artifact["fallback_text"],
    }


def project_session_turns(
    raw_records: list[dict[str, Any]],
    *,
    tenant_id: str,
    username: str,
    session_code: str,
    bk_biz_id: int,
    turn_id_filter: str = "",
    limit: int = 10,
    alert_access_checker: Callable[[str], bool] | None = None,
    artifact_access_checker: Callable[[dict[str, Any]], bool] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Project raw AIDEV session records into safe MCP turns with whitelisted tools and GenUI artifacts."""
    warnings: list[str] = []
    if not raw_records:
        return [], warnings

    # Group sequentially into turns keyed by turn_id (or synthetic index for legacy turns without turn_id).
    turns_order: list[str] = []
    grouped: dict[str, list[dict[str, Any]]] = {}
    synthetic_idx = 0
    current_synthetic = ""

    for row in raw_records:
        if not isinstance(row, dict):
            continue
        role = str(row.get("role") or "")
        if role in _HIDDEN_ROLES:
            continue
        tid = _record_turn_id(row)
        if not tid:
            if role == "user" or not current_synthetic:
                synthetic_idx += 1
                current_synthetic = f"legacy-{synthetic_idx}"
            tid = current_synthetic
        if turn_id_filter and tid != turn_id_filter:
            continue
        if tid not in grouped:
            turns_order.append(tid)
            grouped[tid] = []
        grouped[tid].append(row)

    selected_ids = turns_order[-max(1, limit) :]
    projected_turns: list[dict[str, Any]] = []

    for tid in selected_ids:
        rows = grouped[tid]
        question = ""
        answer_parts: list[str] = []
        calls_by_id: dict[str, dict[str, Any]] = {}
        call_order: list[str] = []
        tool_results: dict[str, dict[str, Any]] = {}
        pub_refs: list[dict[str, Any]] = []
        last_assistant_msg_id = ""
        created_at = None

        for row in rows:
            role = str(row.get("role") or "")
            if created_at is None:
                created_at = format_shanghai_iso(row.get("created_at") or row.get("create_time"))
            if role == "user":
                content = row.get("content")
                if isinstance(content, str) and content.strip():
                    question = content.strip()
            elif role in {"assistant", "ai"}:
                tool_calls = _record_tool_calls(row)
                if tool_calls:
                    for call in tool_calls:
                        cid = str(call.get("id") or "")
                        if cid and cid not in calls_by_id:
                            calls_by_id[cid] = call
                            call_order.append(cid)
                    continue
                cleaned = _clean_assistant_text(row.get("content"))
                if cleaned:
                    answer_parts.append(cleaned)
                msg_id = _record_message_id(row)
                if msg_id:
                    last_assistant_msg_id = msg_id
                extra = (row.get("property") or {}).get("extra") or {}
                refs = extra.get(GENERATIVE_UI_EXTRA_KEY)
                if isinstance(refs, list) and refs:
                    pub_refs.extend(r for r in refs if isinstance(r, dict))
            elif role == "tool":
                builtin = _record_builtin(row)
                cid = str(builtin.get("tool_call_id") or row.get("tool_call_id") or _record_message_id(row))
                if cid:
                    tool_results[cid] = row

        tools = [_summarize_tool_pair(calls_by_id[cid], tool_results.get(cid)) for cid in call_order]
        authorized_artifacts = GenerativeUIPublicationStore.list_authorized_for_mcp(
            pub_refs,
            tenant_id=tenant_id,
            session_code=session_code,
            username=username,
            bk_biz_id=bk_biz_id,
            turn_id="" if tid.startswith("legacy-") else tid,
            assistant_message_id=last_assistant_msg_id,
        )
        filtered_artifacts: list[dict[str, Any]] = []
        for artifact in authorized_artifacts:
            if artifact_access_checker is not None:
                try:
                    allowed = bool(artifact_access_checker(artifact))
                except Exception:
                    allowed = False
                if not allowed:
                    warnings.append("部分历史卡片因当前账号权限变化已隐藏")
                    continue
            else:
                source_alert_id = artifact.get("source_alert_id") or ""
                if source_alert_id and alert_access_checker is not None:
                    try:
                        allowed = bool(alert_access_checker(source_alert_id))
                    except Exception:
                        allowed = False
                    if not allowed:
                        warnings.append("部分历史卡片因当前账号权限变化已隐藏")
                        continue
            filtered_artifacts.append(_strip_internal_artifact_fields(artifact))

        if pub_refs and len(filtered_artifacts) < len(
            {r.get("publication_id") for r in pub_refs if r.get("publication_id")}
        ):
            if "部分历史卡片因校验或权限限制已隐藏" not in warnings:
                warnings.append("部分历史卡片因校验或权限限制已隐藏")

        projected_turns.append(
            {
                "turn_id": tid,
                "created_at": created_at,
                "question": question,
                "answer_text": "\n\n".join(answer_parts).strip() if answer_parts else None,
                "tools": tools,
                "artifacts": filtered_artifacts,
            }
        )

    return projected_turns, list(dict.fromkeys(warnings))


def project_run_progress(run: WhaleRunState) -> dict[str, Any]:
    """Project strictly structured run progress (never includes raw SSE assistant text)."""
    raw = run.progress if isinstance(run.progress, dict) else {}
    elapsed = 0
    anchor = run.started_at or run.created_at
    if anchor is not None:
        from django.utils import timezone

        end = run.finished_at or timezone.now()
        elapsed = max(0, int((end - anchor).total_seconds()))
    return {
        "stage": str(raw.get("stage") or run.status),
        "steps": int(raw.get("steps") or 0),
        "active_tool": sanitize_untrusted_text(raw.get("active_tool") or "", max_length=64),
        "tool_calls_started": int(raw.get("tool_calls_started") or 0),
        "tool_calls_completed": int(raw.get("tool_calls_completed") or raw.get("steps") or 0),
        "elapsed_seconds": elapsed,
    }


def build_run_result(
    *,
    run: WhaleRunState | None,
    session_code: str,
    bk_biz_id: int,
    turns: list[dict[str, Any]] | None = None,
    warnings: list[str] | None = None,
    session_name: str = "",
) -> dict[str, Any]:
    """Build the unified WhaleRunResult payload shared by whale_ask and whale_get_session."""
    turns = turns or []
    warnings = list(warnings or [])
    status = run.status if run is not None else "succeeded"
    is_active = status in WhaleRunState.ACTIVE_STATUSES
    latest_turn = turns[-1] if turns else None

    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "request_id": run.request_id if run is not None else None,
        "session_code": session_code,
        "session_name": sanitize_untrusted_text(session_name, max_length=64) if session_name else "",
        "bk_biz_id": bk_biz_id,
        "web_url": build_web_url(bk_biz_id, session_code=session_code),
        "status": status,
        "answer_text": None if is_active else (latest_turn.get("answer_text") if latest_turn else None),
        "tools": [] if is_active else (latest_turn.get("tools", []) if latest_turn else []),
        "artifacts": [] if is_active else (latest_turn.get("artifacts", []) if latest_turn else []),
        "turns": [] if is_active else turns,
        "partial": bool(warnings),
        "warnings": warnings,
        "poll_after_seconds": _DEFAULT_POLL_AFTER_SECONDS if is_active else None,
    }
    if run is not None:
        result["progress"] = project_run_progress(run)
        if run.error_code:
            result["error_code"] = run.error_code
    return result

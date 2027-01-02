"""Unified MCP result and session history projection (clean text + tools + authorized GenUI artifacts)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from ai_agent.services.agui_history import (
    EVIDENCE_SCOPES_KEY,
    HISTORY_SCOPE_KEY,
    NO_EVIDENCE_KEY,
    UNVERIFIED_EVIDENCE_KEY,
    WEB_STOPPED_KEY,
    EvidenceScopes,
    alert_context_ids,
    failed_without_evidence,
    history_list,
    is_manual_readonly_receipt,
)
from ai_agent.services.alert_questions import start_alert_id
from ai_agent.services.generative_ui import (
    GENERATIVE_UI_EXTRA_KEY,
    GenerativeUIPublicationStore,
    strip_generative_ui_fences,
)
from ai_agent.services.hermes_history import no_card_call_id
from ai_agent.services.tool_presentation import tool_display_name
from ai_whale.mcp.contracts import SCHEMA_VERSION, build_web_url, format_shanghai_iso, sanitize_untrusted_text
from ai_whale.mcp.coordination import WhaleRunState

_HIDDEN_ROLES = frozenset(
    {
        "system",
        "developer",
        "reasoning",
        "info",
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
        "interrupt",
    }
)
_TRACE_FOOTER_RE = re.compile(
    r"(?:\n{1,2}>?\s*Trace\s*ID\s*[:：]\s*`?[A-Za-z0-9_-]{8,128}`?[^\n]*|\n*<!--\s*trace_id\s*:\s*[^>]+-->)\s*$",
    re.IGNORECASE,
)
_EXTRA_UI_FENCE_RE = re.compile(r"```(?:bk-monitor-ui|generative-ui|agui-card|json-render)\b[\s\S]*?```", re.IGNORECASE)
_DEFAULT_POLL_AFTER_SECONDS = 3
_HIDDEN_EVIDENCE = "该轮包含已无权限查看的观测证据，已根据当前账号权限隐藏。"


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


def _parse_record_tool_calls(record: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    raw_builtin = _record_builtin(record).get("tool_calls")
    raw_top = record.get("tool_calls")
    builtin_calls = None
    if raw_builtin is not None:
        builtin_calls = history_list(raw_builtin)
        if builtin_calls is None:
            return [{}], False
    top_calls = None
    if raw_top is not None:
        top_calls = history_list(raw_top)
        if top_calls is None:
            return [{}], False
    if builtin_calls and top_calls and builtin_calls != top_calls:
        return [{}], False
    calls = builtin_calls or top_calls or []
    valid = all(isinstance(c, dict) for c in calls)
    return [c if isinstance(c, dict) else {} for c in calls], valid


def _record_tool_calls(record: dict[str, Any]) -> list[dict[str, Any]]:
    return _parse_record_tool_calls(record)[0]


def _tool_for_access(call: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """Keep raw arguments private and distinguish malformed arguments from an empty object."""
    fn = call.get("function") if isinstance(call.get("function"), dict) else call
    name = fn.get("name")
    args = fn.get("arguments", {})
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (ValueError, RecursionError):
            args = None
    return (name if isinstance(name, str) else "", args if isinstance(args, dict) else None)


def _bound_tool_arguments(name, args, scope):
    """Routing and the absence of an APM target can only be attested by the server."""
    supplied = args.get("tool_args") if name == "execute_tool" and isinstance(args, dict) else args
    scene = isinstance(supplied, dict) and supplied.get("target_type") == "scene"
    if scope is None:
        if scene or isinstance(supplied, dict) and "no_apm_target" in supplied:
            return None
        return args
    if (
        name != "execute_tool"
        or not isinstance(scope, dict)
        or not isinstance(args, dict)
        or args.get("tool_name") != scope.get("tool_name")
        or not isinstance(scope.get("tool_args"), dict)
    ):
        return None
    # Old scene receipts may contain only the caller's optional index.
    if scene and scope["tool_args"].get("target_type") != "scene":
        return None
    return scope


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
    if duration is None:
        duration = builtin.get("duration") if builtin.get("duration") is not None else result_record.get("duration")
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


def _bind_workspace_turn_tools(
    calls_by_id: dict[str, dict[str, Any]],
    call_order: list[str],
    tool_results: dict[str, dict[str, Any]],
    turn_tools: list[tuple[str, dict[str, Any] | None]],
) -> tuple[list[tuple[str, dict[str, Any] | None]], bool]:
    """Bind persisted Workspace receipts (explicit find/read and slow-path diagnosis prefetch) into turn_tools."""
    has_ws_call = any(name in {"find_analysis_evidence", "read_analysis_evidence"} for name, _ in turn_tools)
    has_diag_call = any(_tool_for_access(calls_by_id[cid])[0] == "publish_alert_diagnosis" for cid in call_order)
    if not has_ws_call and not has_diag_call:
        return turn_tools, True

    non_ws_tools = [
        (name, args) for name, args in turn_tools if name not in {"find_analysis_evidence", "read_analysis_evidence"}
    ]
    ws_checks: list[tuple[str, dict[str, Any] | None]] = []
    for cid in call_order:
        name, call_args = _tool_for_access(calls_by_id[cid])
        if name not in {"find_analysis_evidence", "read_analysis_evidence", "publish_alert_diagnosis"}:
            continue
        if call_args is None:
            return turn_tools, False
        result_row = tool_results.get(cid)
        if result_row is None:
            return turn_tools, False
        parsed = result_row.get("content")
        if isinstance(parsed, str):
            try:
                parsed = json.loads(parsed)
            except (TypeError, ValueError):
                parsed = None

        if name == "publish_alert_diagnosis":
            if not isinstance(parsed, dict):
                return turn_tools, False
            if "workspace_evidence" not in parsed:
                continue
            ws_ev = parsed.get("workspace_evidence")
            if not isinstance(ws_ev, dict) or ws_ev.get("truncated_refs") is True:
                return turn_tools, False
            refs = ws_ev.get("refs") or []
            rec_count = ws_ev.get("record_count", len(refs) if isinstance(refs, list) else -1)
            if not isinstance(refs, list) or rec_count != len(refs):
                return turn_tools, False
            if not refs:
                continue
            subj = ws_ev.get("subject") if isinstance(ws_ev.get("subject"), dict) else {}
            subj_alert = str(subj.get("alert_id") or call_args.get("alert_id") or "").strip()
            if not subj_alert:
                return turn_tools, False
            for ref in refs:
                if not (
                    isinstance(ref, dict)
                    and isinstance(ref.get("workspace_id"), str)
                    and isinstance(ref.get("record_id"), str)
                    and type(ref.get("record_version")) is int
                ):
                    return turn_tools, False
                ws_checks.append(
                    (
                        "read_analysis_evidence",
                        {
                            "alert_id": subj_alert,
                            "workspace_id": ref["workspace_id"],
                            "record_id": ref["record_id"],
                            "record_version": ref["record_version"],
                            "verify_workspace_ref": True,
                        },
                    )
                )
            continue

        if not isinstance(parsed, dict) or parsed.get("truncated_refs") is True:
            return turn_tools, False
        subj = parsed.get("subject") if isinstance(parsed.get("subject"), dict) else {}
        arg_alert = (
            str(call_args["alert_id"]).strip()
            if isinstance(call_args.get("alert_id"), str | int) and not isinstance(call_args.get("alert_id"), bool)
            else ""
        )
        arg_incident = (
            str(call_args["incident_id"]).strip()
            if isinstance(call_args.get("incident_id"), str | int)
            and not isinstance(call_args.get("incident_id"), bool)
            else ""
        )
        subj_alert = str(subj.get("alert_id") or arg_alert or "").strip()
        subj_incident = str(subj.get("incident_id") or arg_incident or "").strip()
        if (arg_alert and subj.get("alert_id") and arg_alert != str(subj.get("alert_id")).strip()) or (
            arg_incident and subj.get("incident_id") and arg_incident != str(subj.get("incident_id")).strip()
        ):
            return turn_tools, False

        builtin = _record_builtin(result_row)
        is_err_row = bool(
            builtin.get("error") or result_row.get("error") or str(result_row.get("status") or "").lower() == "error"
        )
        if is_err_row and parsed.get("isError") is True and "refs" not in parsed and "ref" not in parsed:
            err_args: dict[str, Any] = {"no_workspace_data": True}
            if subj_alert and not subj_incident:
                err_args["alert_id"] = subj_alert
            elif subj_incident and not subj_alert:
                err_args["incident_id"] = subj_incident
            ws_checks.append((name, err_args))
            continue

        if bool(subj_alert) == bool(subj_incident):
            return turn_tools, False
        subj_kwargs = {"alert_id": subj_alert} if subj_alert else {"incident_id": subj_incident}
        ws_checks.append(("find_analysis_evidence", subj_kwargs))
        if name == "find_analysis_evidence":
            refs = parsed.get("refs") or []
            rec_count = parsed.get("record_count", 0)
            if not isinstance(refs, list) or rec_count != len(refs):
                return turn_tools, False
            for ref in refs:
                if not (
                    isinstance(ref, dict)
                    and isinstance(ref.get("workspace_id"), str)
                    and isinstance(ref.get("record_id"), str)
                    and type(ref.get("record_version")) is int
                ):
                    return turn_tools, False
                ws_checks.append(
                    (
                        "read_analysis_evidence",
                        {
                            **subj_kwargs,
                            "workspace_id": ref["workspace_id"],
                            "record_id": ref["record_id"],
                            "record_version": ref["record_version"],
                            "verify_workspace_ref": True,
                        },
                    )
                )
        else:
            ref = parsed.get("ref")
            if not (
                isinstance(ref, dict)
                and isinstance(ref.get("workspace_id"), str)
                and isinstance(ref.get("record_id"), str)
                and type(ref.get("record_version")) is int
            ):
                return turn_tools, False
            if (
                call_args.get("workspace_id") != ref["workspace_id"]
                or call_args.get("record_id") != ref["record_id"]
                or call_args.get("record_version") != ref["record_version"]
            ):
                return turn_tools, False
            ws_checks.append(
                (
                    "read_analysis_evidence",
                    {
                        **subj_kwargs,
                        "workspace_id": ref["workspace_id"],
                        "record_id": ref["record_id"],
                        "record_version": ref["record_version"],
                        "verify_workspace_ref": True,
                    },
                )
            )
    ws_calls_in_turn_tools = sum(
        1 for name, _ in turn_tools if name in {"find_analysis_evidence", "read_analysis_evidence"}
    )
    ws_calls_by_id = sum(
        1
        for cid in call_order
        if _tool_for_access(calls_by_id[cid])[0] in {"find_analysis_evidence", "read_analysis_evidence"}
    )
    if ws_calls_in_turn_tools != ws_calls_by_id:
        # Duplicate or missing tool call IDs fail closed
        return turn_tools, False
    return [*non_ws_tools, *ws_checks], True


def project_session_turns(
    raw_records: list[dict[str, Any]],
    *,
    tenant_id: str,
    username: str,
    session_code: str,
    bk_biz_id: int,
    turn_id_filter: str = "",
    limit: int = 10,
    authorized_records: list[dict[str, Any]] | None = None,
    alert_access_checker: Callable[[str], bool] | None = None,
    artifact_access_checker: Callable[[dict[str, Any]], bool] | None = None,
    turn_access_checker: Callable[[list[tuple[str, dict[str, Any] | None]], list[dict[str, Any]]], bool] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Project raw AIDEV session records into safe MCP turns with whitelisted tools and GenUI artifacts."""
    warnings: list[str] = []
    if not raw_records:
        return [], warnings

    # Group sequentially into turns keyed by turn_id (or synthetic index for legacy turns without turn_id).
    turns_order: list[str] = []
    grouped: dict[str, list[dict[str, Any]]] = {}
    ordered_with_hidden_user: dict[str, list[dict[str, Any]]] = {}
    synthetic_idx = 0
    current_synthetic = ""

    for row in raw_records:
        if not isinstance(row, dict):
            continue
        role = str(row.get("role") or "")
        tid = _record_turn_id(row)
        if role == "hidden-user" and tid:
            if not turn_id_filter or tid == turn_id_filter:
                ordered_with_hidden_user.setdefault(tid, []).append(row)
            continue
        if role in _HIDDEN_ROLES:
            continue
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
        ordered_with_hidden_user.setdefault(tid, []).append(row)

    selected_ids = turns_order[-max(1, limit) :]
    projected_turns: list[dict[str, Any]] = []
    publications = {}

    for tid in selected_ids:
        rows = grouped[tid]
        question = ""
        answer_parts: list[str] = []
        calls_by_id: dict[str, dict[str, Any]] = {}
        raw_turn_calls: list[tuple[str, str, dict[str, Any] | None]] = []
        call_id_counts: dict[str, int] = {}
        call_order: list[str] = []
        tool_results: dict[str, dict[str, Any]] = {}
        empty_failures = set()
        pub_refs: list[dict[str, Any]] = []
        evidence_complete = True
        scopes = None
        seen_scope_keys: set[str] | None = None
        user_count = 0
        alert_ids = []
        has_assistant = False
        last_assistant_msg_id = ""
        created_at = None

        for row in rows:
            role = str(row.get("role") or "")
            if created_at is None:
                created_at = format_shanghai_iso(row.get("created_at") or row.get("create_time"))
            if role == "user":
                user_count += 1
                if user_count > 1:
                    evidence_complete = False
                content = row.get("content")
                if isinstance(content, str) and content.strip():
                    question = content.strip()
                extra = (row.get("property") or {}).get("extra") or {}
                if isinstance(extra, dict):
                    readonly = len(rows) == 2 and start_alert_id(question) and is_manual_readonly_receipt(tid, rows[1])
                    alert_ids.extend(alert_context_ids(extra.get("context"), "" if readonly else question))
                    if "alert_id" in extra:
                        alert_ids.append(extra["alert_id"])
            elif role in {"assistant", "ai"}:
                has_assistant = True
                extra = (row.get("property") or {}).get("extra") or {}
                if isinstance(extra, dict) and extra.get(UNVERIFIED_EVIDENCE_KEY):
                    evidence_complete = False
                raw_scopes = extra.get(EVIDENCE_SCOPES_KEY) if isinstance(extra, dict) else None
                row_scopes = history_list(raw_scopes) if raw_scopes is not None else None
                if raw_scopes is not None and row_scopes is None:
                    evidence_complete = False
                tool_calls, tool_calls_valid = _parse_record_tool_calls(row)
                if not tool_calls_valid:
                    evidence_complete = False
                if isinstance(row_scopes, list):
                    try:
                        curr_keys = {json.dumps(item, sort_keys=True) for item in row_scopes}
                    except TypeError:
                        evidence_complete = False
                        curr_keys = None
                    if curr_keys is not None:
                        if seen_scope_keys is not None and not seen_scope_keys <= curr_keys:
                            evidence_complete = False
                        seen_scope_keys = curr_keys if seen_scope_keys is None else (seen_scope_keys | curr_keys)
                elif seen_scope_keys is not None and not tool_calls:
                    evidence_complete = False
                scopes = row_scopes
                raw_refs = extra.get(GENERATIVE_UI_EXTRA_KEY, []) if isinstance(extra, dict) else None
                refs = history_list(raw_refs) if raw_refs is not None else None
                if refs is not None:
                    pub_refs.extend(r if isinstance(r, dict) else {"publication_id": r} for r in refs)
                else:
                    evidence_complete = False
                if tool_calls:
                    for call in tool_calls:
                        # Check even duplicate or missing call IDs. Display deduplication must not bypass IAM.
                        name, args = _tool_for_access(call)
                        if isinstance(args, dict) and "_no_card_receipt" in args:
                            args = {k: v for k, v in args.items() if k != "_no_card_receipt"}
                        scope = extra.get(HISTORY_SCOPE_KEY) if isinstance(extra, dict) else None
                        cid = str(call.get("id") or "")
                        if cid:
                            call_id_counts[cid] = call_id_counts.get(cid, 0) + 1
                        if isinstance(extra, dict) and extra.get(NO_EVIDENCE_KEY) is True:
                            if (
                                name != "execute_tool"
                                or scope is not None
                                or len(tool_calls) != 1
                                or not cid
                                or cid in calls_by_id
                            ):
                                evidence_complete = False
                            empty_failures.add(cid)
                        else:
                            args = _bound_tool_arguments(name, args, scope)
                            if args is None or cid in empty_failures or (scope is not None and len(tool_calls) != 1):
                                evidence_complete = False
                            raw_turn_calls.append((cid, name, args))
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
            elif role == "tool":
                builtin = _record_builtin(row)
                cid = str(builtin.get("tool_call_id") or row.get("tool_call_id") or _record_message_id(row))
                if cid and cid not in tool_results:
                    tool_results[cid] = row
                else:
                    evidence_complete = False

        turn_tools = []
        for cid, name, args in raw_turn_calls:
            if (
                name == "publish_alert_diagnosis"
                and isinstance(args, dict)
                and args.get("alert_id")
                and cid
                and call_id_counts.get(cid) == 1
                and (res_row := tool_results.get(cid)) is not None
                and no_card_call_id({**res_row, "tool_call_id": cid}) == cid
            ):
                turn_tools.append((name, {**args, "_no_card_receipt": True}))
            else:
                turn_tools.append((name, args))
        tools = [_summarize_tool_pair(calls_by_id[cid], tool_results.get(cid)) for cid in call_order]
        turn_tools, ws_bound_ok = _bind_workspace_turn_tools(calls_by_id, call_order, tool_results, turn_tools)
        if not ws_bound_ok:
            evidence_complete = False
        authorized_artifacts = GenerativeUIPublicationStore.list_authorized_for_mcp(
            pub_refs,
            tenant_id=tenant_id,
            session_code=session_code,
            username=username,
            bk_biz_id=bk_biz_id,
            turn_id="" if tid.startswith("legacy-") else tid,
            assistant_message_id=last_assistant_msg_id,
            include_resource_context=turn_access_checker is not None or artifact_access_checker is not None,
        )
        answer_text = "\n\n".join(answer_parts).strip() if answer_parts else None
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
            filtered_artifacts.append(artifact)

        # Expired, unbound or denied publications leave the associated answer unverifiable.
        verified_ids = {artifact["publication_id"] for artifact in filtered_artifacts}

        def _resolve_verified_pub_id(raw_pid: Any) -> str:
            if not isinstance(raw_pid, str) or not raw_pid:
                return ""
            if raw_pid in verified_ids:
                return raw_pid
            aliased = GenerativeUIPublicationStore.resolve_fork_alias(
                session_code=session_code,
                username=username,
                publication_id=raw_pid,
            )
            return aliased if aliased else raw_pid

        if any(
            not (resolved_pid := _resolve_verified_pub_id(ref.get("publication_id")))
            or resolved_pid not in verified_ids
            for ref in pub_refs
        ):
            evidence_complete = False
            warnings.append("部分历史卡片因校验或权限限制已隐藏")
        if turn_access_checker is not None:
            if pub_refs and (not last_assistant_msg_id or tid.startswith("legacy-")):
                evidence_complete = False
            try:
                if has_assistant:
                    for alert_id in alert_ids:
                        if type(alert_id) not in (int, str) or not str(alert_id).strip():
                            evidence_complete = False
                        turn_tools.append(("get_alert_info", {"id": str(alert_id)}))
                for artifact in authorized_artifacts:
                    publications[(tid, last_assistant_msg_id, artifact["publication_id"])] = artifact
                inherited = []
                for scope in scopes if isinstance(scopes, list) else ():
                    if not isinstance(scope, dict):
                        evidence_complete = False
                        break
                    if set(scope) == {"tool_name", "tool_args"}:
                        turn_tools.append((scope["tool_name"], scope["tool_args"]))
                        continue
                    raw_scope_pid = scope.get("publication_id")
                    resolved_scope_pid = (
                        _resolve_verified_pub_id(raw_scope_pid)
                        if isinstance(raw_scope_pid, str) and raw_scope_pid
                        else raw_scope_pid
                    )
                    binding = (scope.get("turn_id"), scope.get("assistant_message_id"), resolved_scope_pid)
                    if len(scope) != 3 or not all(isinstance(value, str) and value for value in binding):
                        evidence_complete = False
                        break
                    if binding not in publications:
                        fetched = GenerativeUIPublicationStore.get_authorized_for_mcp(
                            binding[2],
                            tenant_id=tenant_id,
                            username=username,
                            session_code=session_code,
                            bk_biz_id=bk_biz_id,
                            turn_id=binding[0],
                            assistant_message_id=binding[1],
                            include_resource_context=True,
                        )
                        if fetched and fetched.get("publication_id"):
                            binding = (binding[0], binding[1], fetched["publication_id"])
                        publications[binding] = fetched
                    if not publications[binding]:
                        evidence_complete = False
                        break
                    if binding[0] != tid:
                        inherited.append(publications[binding])
                    elif binding[1] != last_assistant_msg_id or binding[2] not in verified_ids:
                        evidence_complete = False
                allowed = (
                    evidence_complete
                    and (not has_assistant or isinstance(scopes, list))
                    and tool_results.keys() <= calls_by_id.keys()
                    and all(
                        (result := tool_results.get(cid))
                        and result.get("status") == "error"
                        and failed_without_evidence(result.get("content"))
                        for cid in empty_failures
                    )
                    and turn_access_checker(turn_tools, authorized_artifacts)
                    and (not inherited or turn_access_checker([], inherited))
                )
            except Exception:
                allowed = False
            if not allowed:
                answer_text = _HIDDEN_EVIDENCE
                tools = []
                filtered_artifacts = []
                warnings.append(_HIDDEN_EVIDENCE)
            elif authorized_records is not None:
                # Carry every checked resource forward, including a dependency
                # seen in a tool/card row but omitted by an older final writer.
                verified = EvidenceScopes()
                for name, args in turn_tools:
                    if name == "execute_tool":
                        name, args = args["tool_name"], args["tool_args"]
                    elif (
                        name == "publish_alert_diagnosis"
                        and isinstance(args, dict)
                        and args.get("_no_card_receipt") is True
                        and args.get("alert_id")
                    ):
                        verified.add_alert(args["alert_id"])
                        continue
                    verified.add_query(name, args)
                for artifact in [*authorized_artifacts, *inherited]:
                    verified.add({k: artifact[k] for k in ("publication_id", "turn_id", "assistant_message_id")})
                for row in ordered_with_hidden_user.get(tid, rows):
                    if row.get("role") in {"user", "hidden-user", "assistant", "ai", "tool"}:
                        # Hermes prefers top-level protocol fields. Use exactly the fields checked above.
                        if row.get("role") in {"assistant", "ai"}:
                            row = {**row, "tool_calls": _record_tool_calls(row)}
                            prop = row.get("property") or {}
                            extra = prop.get("extra") or {}
                            if EVIDENCE_SCOPES_KEY in extra:
                                extra = {**extra, EVIDENCE_SCOPES_KEY: verified.snapshot()}
                                row["property"] = {**prop, "extra": extra}
                        elif row.get("role") == "tool":
                            row = {
                                **row,
                                "tool_call_id": _record_builtin(row).get("tool_call_id") or row.get("tool_call_id"),
                            }
                        authorized_records.append(row)

        if not answer_text and filtered_artifacts:
            card = filtered_artifacts[0]
            answer_text = card.get("fallback_text") or card.get("title") or "本轮回复包含卡片。"
        last_row = rows[-1]
        last_extra = (last_row.get("property") or {}).get("extra") or {}
        turn_status = None
        if (
            last_row.get("role") in {"assistant", "ai"}
            and last_row.get("status") == "error"
            and isinstance(last_extra, dict)
            and last_extra.get(WEB_STOPPED_KEY) is True
        ):
            turn_status = WhaleRunState.STATUS_CANCELLED
        elif last_row.get("status") in {"error", "failed", "fail"}:
            turn_status = WhaleRunState.STATUS_FAILED
        projected_turns.append(
            {
                "turn_id": tid,
                **({"status": turn_status} if turn_status else {}),
                "created_at": created_at,
                "question": question,
                "answer_text": answer_text,
                "tools": tools,
                "artifacts": [_strip_internal_artifact_fields(artifact) for artifact in filtered_artifacts],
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
    latest_turn = turns[-1] if turns else None
    if run is not None:
        status = run.status
    elif latest_turn and latest_turn.get("status"):
        status = latest_turn["status"]
    else:
        status = (
            WhaleRunState.STATUS_SUCCEEDED
            if latest_turn and latest_turn.get("answer_text")
            else WhaleRunState.STATUS_NEEDS_WEB
        )
    is_active = status in WhaleRunState.ACTIVE_STATUSES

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

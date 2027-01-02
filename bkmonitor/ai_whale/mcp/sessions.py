"""Personal session listing, polling, async asking, and cancellation for AI Whale MCP."""

from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager
from typing import Any

from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError

from ai_agent.services.agui import ChatRun
from ai_agent.services.agui_history import EVIDENCE_SCOPES_KEY, WebHistory, history_list, record_has_tool_calls
from ai_agent.services.alert_questions import progress_alert_id
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, requires_incident_view
from ai_agent.services.manual_alert import manual_progress_id
from ai_agent.services.tool_presentation import GENERATIVE_UI_TOOL_NAMES
from ai_whale.mcp.contracts import (
    SCHEMA_VERSION,
    SESSION_CODE_RE,
    parse_monitor_session_biz_id,
    sanitize_untrusted_text,
    compute_input_digest,
    build_monitor_session_code,
    build_web_url,
    default_session_name,
    format_shanghai_iso,
    parse_monitor_web_url,
)
from ai_whale.mcp.coordination import (
    SessionWebRequired,
    WhaleRunState,
    WhaleUnavailable,
    WhaleSessionCoordinator,
)
from ai_whale.mcp.executor import (
    _get_aidev_interface,
    _RunHeartbeat,
    acquire_execution_slot,
    reconcile_run,
    require_hermes_agui,
    submit_run_in_background,
    user_write_confirmed,
)
from ai_whale.mcp.identity import (
    WhaleActor,
    authorize_business_id,
    authorize_incident_view,
    authorize_log_index_sets_batch,
    authorize_observability_tool,
    fetch_authorized_spaces,
    resolve_authorized_business,
)
from ai_whale.mcp.projection import build_run_result, project_session_turns
from ai_whale.mcp.settings import current_environment_summary, parse_strict_biz_id
from kernel_api.unified_mcp.permissions import log_catalog_read_scope

_DEFAULT_AUTHORIZE_OBSERVABILITY_TOOL = authorize_observability_tool

MAX_WAIT_SECONDS = 20
_WAIT_POLL_INTERVAL = 0.5
_USER_WRITE_TIMEOUT = 15


@contextmanager
def _aidev_errors():
    try:
        yield
    except APIException:
        raise
    except Exception as exc:
        raise WhaleUnavailable("小鲸会话服务暂不可用，请稍后重试。") from exc


def _ensure_ready_history(interface, run: WhaleRunState, *, records: list[dict[str, Any]] | None = None) -> None:
    """Reject incomplete Web turns left by a disconnected client or an expired reservation."""
    records = (
        list(records)
        if records is not None
        else list(interface.iter_chat_session_contents(run.session_code, username=run.username))
    )
    last_user = next((idx for idx in reversed(range(len(records))) if records[idx].get("role") == "user"), None)
    if last_user is None:
        return
    user = records[last_user]
    turn = str((user.get("property") or {}).get("turn_id") or "")
    if last_user == len(records) - 1 and ChatRun.pending_stopped(run.session_code, run.username, user):
        return
    if user.get("status") in {"loading", "pending", "streaming"}:
        raise SessionWebRequired()
    tail = next(
        (row for row in reversed(records[last_user + 1 :]) if row.get("role") in {"assistant", "ai", "tool"}), None
    )
    if tail and tail["role"] != "tool" and tail.get("status") == "error" and turn:
        # The new MCP reservation already owns the shared ChatRun key during initialization.
        if (tail.get("property") or {}).get("turn_id") == turn and (
            not ChatRun.is_active(run.session_code, run.username)
            or WhaleSessionCoordinator.is_initializing_lease_valid(run.request_id, run.lease_token, run.generation)
        ):
            return
    if tail and tail["role"] != "tool" and tail.get("status") in {"complete", "completed"}:
        prop = tail.get("property") or {}
        extra = prop.get("extra") if isinstance(prop.get("extra"), dict) else {}
        pubs = history_list(extra.get(GENERATIVE_UI_EXTRA_KEY, []))
        if (
            (not turn or prop.get("turn_id") == turn)
            and not record_has_tool_calls(tail)
            and pubs is not None
            and (str(tail.get("content") or "").strip() or bool(pubs))
        ):
            return

    if turn:
        try:
            previous = WhaleSessionCoordinator.get_owned_run(
                tenant_id=run.tenant_id, username=run.username, request_id=turn, session_code=run.session_code
            )
        except NotFound:
            raise SessionWebRequired() from None
        if previous.status in {run.STATUS_FAILED, run.STATUS_CANCELLED, run.STATUS_TIMED_OUT}:
            return
    raise SessionWebRequired()


def _create_or_confirm_user_message(interface, *, run: WhaleRunState, message: str) -> bool:
    """A timed-out POST may already be committed. Never POST the turn twice."""
    try:
        interface.create_chat_session_content(
            params={
                "session_code": run.session_code,
                "role": "user",
                "content": message,
                "status": "complete",
                "property": {"turn_id": run.turn_id, "builtin_property": {"message_id": run.user_message_id}},
            },
            username=run.username,
            timeout=_USER_WRITE_TIMEOUT,
        )
    except OSError:
        pass
    digest = compute_input_digest({"message": message})
    if user_write_confirmed(interface, run, digest):
        return True
    WhaleSessionCoordinator.defer_user_write(run, digest)
    return False


_CARD_TYPE_TOOL_MAP: dict[str, str] = {
    "alert_summary": "get_alert_info",
    "alert_detail": "get_alert_info",
    "alert_list": "list_alerts",
    "alert_diagnosis": "get_alert_info",
    "alert_conclusion": "get_alert_info",
    "alert_dimension": "get_alert_info",
    "alert_trace": "get_alert_traces",
    "alert_log": "get_alert_log_relations",
    "alert_event": "get_alert_events",
    "report": "get_alert_info",
    "diagnosis": "get_alert_info",
    "metric_series": "execute_range_query",
    "log_records": "search_logs",
    "event_records": "list_events",
    "trace_summary": "search_spans",
    "trace_detail": "get_trace_detail",
    "profile_summary": "query_graph_profile",
    "dashboard_summary": "get_dashboard_detail_by_uid",
    "relation_graph": "find_relations",
    "common.text": "",
}


# 诊断面板来自同一份报告，来源告警已按原生权限复核。日志和 Trace 还须复核对应的索引集和应用。
_DIAGNOSIS_CARD_TOOL_MAP = {
    "alert_conclusion": "get_alert_info",
    "alert_list": "get_alert_info",
    "alert_dimension": "get_alert_info",
    "alert_event": "get_alert_info",
    "alert_log": "search_logs",
    "alert_trace": "search_spans",
}
_RUM_APP_TOOLS = frozenset(
    {
        "list_rum_fields",
        "search_rum_records",
        "get_rum_record_detail",
        "get_rum_timeline",
        "get_rum_time_series",
        "get_rum_statistics",
        "get_rum_fields_topk",
    }
)


def _history_tool_access_checker(actor: WhaleActor, bk_biz_id: int):
    """Cache only identical tool/resource decisions within this read of the transcript."""
    decisions = {}

    def _check_tool(tool_name: str, args: dict[str, Any] | None) -> bool:
        if not isinstance(tool_name, str) or not tool_name or not isinstance(args, dict):
            return False
        if "bk_biz_id" in args and parse_strict_biz_id(args["bk_biz_id"]) != bk_biz_id:
            return False
        context = {"bk_biz_id": bk_biz_id}
        for key in (
            "index_set_id",
            "app_name",
            "service_name",
            "source_tool",
            "id",
            "alert_id",
            "uid",
            "dashboard_uid",
            "table_id",
            "table",
            "data_source_label",
            "data_type_label",
        ):
            if key in args:
                if type(args[key]) not in (str, int):
                    return False
                context[key] = args[key]
        if tool_name in {"search_event_log", "get_event_view_config"}:
            for field in ("app_name", "service_name"):
                val = context.get(field)
                if val is not None and (not isinstance(val, str) or (val and not val.strip()) or val != val.strip()):
                    return False
            if not (context.get("app_name") and context.get("service_name")):
                table = context.get("table")
                if not isinstance(table, str) or not table.strip() or table != table.strip():
                    return False
        if tool_name in {"search_logs", "analyze_field"}:
            mode = args.get("target_type", "index_set")
            if mode == "scene":
                indices = args.get("index_set_ids")
                if not isinstance(indices, list) or not indices or not all(type(i) is int and i > 0 for i in indices):
                    return False
                unique = list(dict.fromkeys(indices))
                unchecked = []
                for idx in unique:
                    item_ctx = {**context, "index_set_id": idx}
                    item_key = (tool_name, tuple(item_ctx.items()))
                    if item_key in decisions:
                        if not decisions[item_key]:
                            return False
                    else:
                        unchecked.append((idx, item_key))
                if len(unchecked) > 1 and authorize_observability_tool is _DEFAULT_AUTHORIZE_OBSERVABILITY_TOOL:
                    try:
                        authorize_log_index_sets_batch(actor, bk_biz_id, tool_name, [idx for idx, _ in unchecked])
                    except Exception:
                        return False
                    for _, item_key in unchecked:
                        decisions[item_key] = True
                    return True
                return all(_check_tool(tool_name, {**context, "index_set_id": index}) for index in unique)
            if mode != "index_set":
                return False
        if tool_name in {"search_logs", "analyze_field", "get_index_set_fields"}:
            index = context.get("index_set_id")
            if type(index) is not int or index <= 0:
                return False
        no_target = tool_name == "get_alert_traces" and args.get("no_apm_target") is True
        if no_target and (not context.get("alert_id") or "app_name" in context):
            return False
        if not no_target and (
            tool_name in {"get_alert_traces", "search_spans", "get_trace_detail"} or tool_name in _RUM_APP_TOOLS
        ):
            app = context.get("app_name")
            if not isinstance(app, str) or not app.strip() or app != app.strip():
                return False
        if tool_name != "get_alert_info" and "alert_id" in context:
            if not context["alert_id"] or not _check_tool("get_alert_info", {"id": str(context["alert_id"])}):
                return False
        if tool_name == "get_alert_traces" and not no_target and not _check_tool("search_spans", context):
            return False
        if tool_name == "alert_graph_query":
            if not context.get("id") or not _check_tool("get_alert_info", context):
                return False
            indices = args.get("index_set_ids")
            if not isinstance(indices, list) or not all(
                _check_tool("search_logs", {"index_set_id": index}) for index in indices
            ):
                return False
            tool_name = "execute_range_query"
        cache_key = (tool_name, tuple(context.items()))
        if cache_key in decisions:
            return decisions[cache_key]
        try:
            # The unified registry rejects unknown tools before checking resource permissions.
            authorize_observability_tool(actor, bk_biz_id, tool_name, resource_context=context)
        except Exception:
            decisions[cache_key] = False
        else:
            decisions[cache_key] = True
        return decisions[cache_key]

    return _check_tool


def _artifact_access_checker(actor: WhaleActor, bk_biz_id: int, *, check_tool=None):
    """Verify both the source alert and the card's underlying resource."""
    check_tool = check_tool or _history_tool_access_checker(actor, bk_biz_id)
    incident_allowed: list[bool] = []

    def _check(artifact: dict[str, Any]) -> bool:
        source_alert_id = str(artifact.get("source_alert_id") or "").strip()
        if source_alert_id:
            from bkmonitor.documents import AlertDocument

            docs = AlertDocument.mget(ids=[source_alert_id], fields=["id", "bk_tenant_id", "event.bk_biz_id"])
            if not docs:
                return False
            (doc,) = docs
            if str(getattr(doc, "id", "")) != source_alert_id:
                return False
            doc_tenant = getattr(doc, "bk_tenant_id", None)
            if doc_tenant and str(doc_tenant) != actor.tenant_id:
                return False
            if getattr(settings, "ENABLE_MULTI_TENANT_MODE", False) and not doc_tenant:
                return False
            ev = getattr(doc, "event", None)
            if parse_strict_biz_id(getattr(ev, "bk_biz_id", None)) != bk_biz_id:
                return False
            if not check_tool("get_alert_info", {"id": source_alert_id}):
                return False

        if requires_incident_view(artifact):
            if not incident_allowed:
                try:
                    authorize_incident_view(actor, bk_biz_id)
                except Exception:
                    incident_allowed.append(False)
                else:
                    incident_allowed.append(True)
            if not incident_allowed[0]:
                return False
            if not source_alert_id and not check_tool("get_alert_info", {}):
                return False

        card_type = str(artifact.get("card_type") or "").strip().lower()
        required_tool = _CARD_TYPE_TOOL_MAP.get(card_type)
        if required_tool is None:
            # Unknown card type fails closed unless explicitly mapped.
            return False
        if required_tool:
            context = artifact.get("query_context") or {}
            if not isinstance(context, dict):
                return False
            if card_type == "event_records" and (
                context.get("source_tool") == "search_event_log"
                or any(context.get(k) not in (None, "") for k in ("table", "app_name", "service_name"))
            ):
                required_tool = "search_event_log"
            if context.get("requires_alert_view") is True and card_type in _DIAGNOSIS_CARD_TOOL_MAP:
                if not source_alert_id:
                    return False
                required_tool = _DIAGNOSIS_CARD_TOOL_MAP[card_type]
            if source_alert_id:
                key = "id" if required_tool == "get_alert_info" else "alert_id"
                context = {**context, key: source_alert_id}
            if required_tool == "get_alert_log_relations" and not check_tool("search_logs", context):
                return False
            return check_tool(required_tool, context)
        return True

    return _check


def _matches_publication(name, args, artifacts):
    for artifact in artifacts:
        kind = artifact["card_type"]
        if args.get("alert_id") and str(args["alert_id"]) != artifact.get("source_alert_id"):
            continue
        if name == "publish_alert_diagnosis":
            if artifact.get("source_alert_id") and (kind.startswith("alert_") or kind in {"report", "diagnosis"}):
                return True
        elif name == "publish_component":
            if args.get("component") in (artifact.get("component"), kind):
                return True
        elif name == f"publish_{kind}_card":
            return True
    return False


def _turn_access_checker(actor: WhaleActor, bk_biz_id: int):
    check_tool = _history_tool_access_checker(actor, bk_biz_id)
    check_artifact = _artifact_access_checker(actor, bk_biz_id, check_tool=check_tool)
    probes = {}
    workspace_decisions: dict[str, bool] = {}

    def check_workspace_subject(args: dict[str, Any]) -> tuple[bool, str, str]:
        raw_alert = args.get("alert_id")
        raw_incident = args.get("incident_id")
        clean_alert = (
            str(raw_alert).strip() if isinstance(raw_alert, str | int) and not isinstance(raw_alert, bool) else ""
        )
        clean_incident = (
            str(raw_incident).strip()
            if isinstance(raw_incident, str | int) and not isinstance(raw_incident, bool)
            else ""
        )
        if bool(clean_alert) == bool(clean_incident):
            return False, "", ""
        if clean_alert:
            if not re.fullmatch(r"[0-9]{1,32}\Z", clean_alert):
                return False, "", ""
            if len(clean_alert) > 10 and not clean_alert.startswith("0"):
                from bkmonitor.documents import AlertDocument

                docs = AlertDocument.mget(ids=[clean_alert], fields=["id", "bk_tenant_id", "event.bk_biz_id"])
                if not docs or str(getattr(docs[0], "id", "")) != clean_alert:
                    return False, "", ""
                doc_tenant = getattr(docs[0], "bk_tenant_id", None)
                if doc_tenant and str(doc_tenant) != actor.tenant_id:
                    return False, "", ""
                if getattr(settings, "ENABLE_MULTI_TENANT_MODE", False) and not doc_tenant:
                    return False, "", ""
                ev = getattr(docs[0], "event", None)
                if parse_strict_biz_id(getattr(ev, "bk_biz_id", None)) != bk_biz_id:
                    return False, "", ""
            if not check_tool("get_alert_info", {"id": clean_alert}):
                return False, "", ""
            return True, clean_alert, ""
        if not re.fullmatch(r"[1-9][0-9]{0,18}\Z", clean_incident):
            return False, "", ""
        try:
            authorize_incident_view(actor, bk_biz_id)
        except Exception:
            return False, "", ""
        return True, "", clean_incident

    def check_workspace(name: str, args: Any) -> bool:
        if not isinstance(args, dict) or parse_strict_biz_id(args.get("bk_biz_id", bk_biz_id)) != bk_biz_id:
            return False
        if (getattr(actor.user, "username", None), getattr(actor.user, "tenant_id", None)) != (
            actor.username,
            actor.tenant_id,
        ):
            return False
        if args.get("no_workspace_data") is True:
            if args.get("alert_id") or args.get("incident_id"):
                ok_subj, _, _ = check_workspace_subject(args)
                return ok_subj
            try:
                authorize_business_id(actor, bk_biz_id)
            except Exception:
                return False
            return True

        ok_subj, clean_alert, clean_incident = check_workspace_subject(args)
        if not ok_subj:
            return False
        if name == "find_analysis_evidence" and not args.get("verify_workspace_ref"):
            return True

        ws_id = args.get("workspace_id")
        rec_id = args.get("record_id")
        rec_ver = args.get("record_version")
        cache_key = json.dumps(
            {
                "biz": bk_biz_id,
                "alert_id": clean_alert,
                "incident_id": clean_incident,
                "ws": ws_id,
                "rec": rec_id,
                "ver": rec_ver,
            },
            sort_keys=True,
        )
        if cache_key not in workspace_decisions:
            from ai_agent.services.observability_tools import capture_user_context
            from ai_agent.services.workspace_evidence import verify_workspace_record_ref_access

            captured = capture_user_context()
            if captured is None or (captured.username, captured.tenant_id) != (actor.username, actor.tenant_id):
                workspace_decisions[cache_key] = False
            else:
                workspace_decisions[cache_key] = verify_workspace_record_ref_access(
                    captured,
                    bk_biz_id=bk_biz_id,
                    workspace_id=ws_id,
                    record_id=rec_id,
                    record_version=rec_ver,
                    alert_id=clean_alert,
                    incident_id=clean_incident,
                )
        return workspace_decisions[cache_key]

    def check_probe(args):
        from ai_agent.services.observability_tools import CapturedUserContext, InlineObservabilitySession

        if not isinstance(args, dict) or parse_strict_biz_id(args.get("bk_biz_id", bk_biz_id)) != bk_biz_id:
            return False
        if (getattr(actor.user, "username", None), getattr(actor.user, "tenant_id", None)) != (
            actor.username,
            actor.tenant_id,
        ):
            return False
        probe = {key: value for key, value in args.items() if key != "bk_biz_id"}
        cache_key = json.dumps(probe, sort_keys=True)
        if cache_key not in probes:
            # A negative permission diagnosis is valid. Revalidate its subject and
            # targets through the same read-only operation, never execute the query.
            ctx = CapturedUserContext(actor.user, actor.username, actor.tenant_id)
            session = InlineObservabilitySession(user_ctx=ctx, bk_biz_id=bk_biz_id)
            result = session.call("lookup_permissions", probe)
            probes[cache_key] = bool(result["scopes"]) and all(
                state.get("state") in {"granted", "missing", "requires_resource"} for state in result["scopes"]
            )
        return probes[cache_key]

    def check_discovery(name, args):
        if not isinstance(args, dict) or parse_strict_biz_id(args.get("bk_biz_id", bk_biz_id)) != bk_biz_id:
            return False
        if (getattr(actor.user, "username", None), getattr(actor.user, "tenant_id", None)) != (
            actor.username,
            actor.tenant_id,
        ):
            return False
        if name == "lookup_tool_schema":
            tool_name = args.get("tool_name")
            return isinstance(tool_name, str) and bool(tool_name.strip())
        if name == "lookup_tool":
            return all(
                args.get(field) is None or isinstance(args.get(field), str)
                for field in ("category", "capability", "tool_name")
            )
        if name == "lookup_component":
            return all(
                args.get(field) is None or isinstance(args.get(field), str) for field in ("component", "card_type")
            )
        if name in {"ask_user", "save_session_artifact", "aidev_knowledge_query"}:
            return True
        return False

    def _check(turn_tools, raw_artifacts):
        has_query = False
        has_discovery = False
        for name, args in turn_tools:
            if name in GENERATIVE_UI_TOOL_NAMES or name == "publish_component":
                if not isinstance(args, dict):
                    return False
                if _matches_publication(name, args, raw_artifacts):
                    continue
                if (
                    name == "publish_alert_diagnosis"
                    and (not raw_artifacts or args.get("_no_card_receipt") is True)
                    and args.get("alert_id")
                ):
                    if not check_tool("get_alert_info", {"alert_id": args["alert_id"]}):
                        return False
                    has_query = True
                    continue
                return False
            if name in {
                "lookup_tool",
                "lookup_tool_schema",
                "lookup_component",
                "ask_user",
                "save_session_artifact",
                "aidev_knowledge_query",
            }:
                if not check_discovery(name, args):
                    return False
                has_discovery = True
                continue
            if name == "lookup_metadata":
                if not isinstance(args, dict) or parse_strict_biz_id(args.get("bk_biz_id", bk_biz_id)) != bk_biz_id:
                    return False
                if not check_tool("list_bcs_clusters", {"bk_biz_id": bk_biz_id}):
                    return False
                has_query = True
                continue
            if name == "lookup_permissions":
                if not check_probe(args):
                    return False
                has_query = True
                continue
            if name in {"find_analysis_evidence", "read_analysis_evidence"}:
                if not check_workspace(name, args):
                    return False
                has_query = True
                continue
            # AG-UI also persists the inline dispatcher with the actual tool nested in its arguments.
            if name == "execute_tool" and isinstance(args, dict):
                name, args = args.get("tool_name"), args.get("tool_args")
            if not check_tool(name, args):
                return False
            has_query = True
        if turn_tools and not has_query and not has_discovery and not raw_artifacts:
            return False
        return all(check_artifact(artifact) for artifact in raw_artifacts)

    return _check


def _authorized_records(actor, session_code, biz, records):
    """Use the same per-turn checks for short follow-ups and the complete Hermes context."""
    accepted = []
    with log_catalog_read_scope(actor.tenant_id, actor.username, biz):
        project_session_turns(
            records,
            tenant_id=actor.tenant_id,
            username=actor.username,
            session_code=session_code,
            bk_biz_id=biz,
            limit=len(records),
            turn_access_checker=_turn_access_checker(actor, biz),
            authorized_records=accepted,
        )
    return accepted


def authorized_model_history(actor, run, session, records):
    web_fork = _is_web_fork(run.session_code, records)
    _verify_session_scope(session, actor, run.session_code, run.bk_biz_id, web_fork=web_fork)
    if web_fork:
        records = _restore_fork_message_ids(records)
    if (
        not records
        or records[-1].get("role") != "user"
        or (records[-1].get("property") or {}).get("turn_id") != run.turn_id
    ):
        raise SessionWebRequired()
    accepted = _authorized_records(actor, run.session_code, run.bk_biz_id, records)
    if not accepted or accepted[-1] is not records[-1]:
        raise SessionWebRequired()
    return accepted


def _web_actor(session_code, username, bk_biz_id):
    from ai_agent.services.observability_tools import capture_user_context

    captured = capture_user_context()
    embedded = parse_monitor_session_biz_id(session_code)
    biz = parse_strict_biz_id(bk_biz_id) if bk_biz_id is not None else embedded
    if embedded is not None and embedded != biz:
        raise ValueError("会话业务与指定业务不一致")
    actor = None
    if captured and captured.username == username and biz is not None:
        actor = WhaleActor(username, captured.tenant_id, captured.user)
    return actor, biz


def _is_web_fork(code, records):
    # AIDEV creates a UUID and appends one notice per fork hop pointing to the parent.
    # Both Web paths already retrieved the current session with retrieve_owned_chat_session.
    if not re.fullmatch(r"[a-f0-9]{32}", code):
        return False
    notices = [row for row in records if (row.get("property") or {}).get("fork_info") is not None]
    if not notices:
        return False
    seen_sources = set()
    for notice in notices:
        if notice.get("role") != "info":
            return False
        info = (notice.get("property") or {}).get("fork_info")
        if not isinstance(info, dict):
            return False
        source = info.get("source_session_code")
        target, last = info.get("source_content_id"), info.get("last_copied_content_id")
        if not (
            isinstance(source, str)
            and source != code
            and source not in seen_sources
            and bool(SESSION_CODE_RE.fullmatch(source))
            and type(target) is int
            and type(last) is int
            and 0 < target <= last
        ):
            return False
        seen_sources.add(source)
    return True


def _restore_fork_message_ids(records):
    """旧分支回写曾丢失内置字段。仅为分叉前的卡片回复恢复候选 ID，后续仍须核验卡片绑定和权限。"""
    restored = list(records)
    for index, row in enumerate(records):
        prop = row.get("property") or {}
        if prop.get("fork_info") is not None:
            break
        if (
            row.get("role") not in {"assistant", "ai"}
            or "message_id" in row
            or prop.get("builtin_property") is not None
        ):
            continue
        extra = prop.get("extra") or {}
        tid = prop.get("turn_id")
        if not tid or not isinstance(extra, dict):
            continue
        refs = history_list(extra.get(GENERATIVE_UI_EXTRA_KEY)) or []
        scopes = history_list(extra.get(EVIDENCE_SCOPES_KEY)) or []
        if not refs or not scopes:
            continue
        ids = [ref.get("publication_id") if isinstance(ref, dict) else ref for ref in refs]
        current = [scope for scope in scopes if isinstance(scope, dict) and scope.get("turn_id") == tid]
        scoped_ids = [scope.get("publication_id") for scope in current]
        if not all(isinstance(pid, str) and pid for pid in ids + scoped_ids) or set(scoped_ids) != set(ids):
            continue
        message_id = current[0].get("assistant_message_id")
        if (
            isinstance(message_id, str)
            and message_id
            and all(s.get("assistant_message_id") == message_id for s in current)
        ):
            restored[index] = {**row, "message_id": message_id}
    return restored


def authorized_web_turns(session_code, username, bk_biz_id, session, records, protected):
    """Use the MCP evidence policy on Web reads, without requiring a new user message."""
    if not session_code or not username:
        return set()
    try:
        if bk_biz_id is None and isinstance(session, dict):
            bk_biz_id = (session.get("data") or {}).get("bk_biz_id")
        actor, biz = _web_actor(session_code, username, bk_biz_id)
        if not actor:
            return set()
        web_fork = _is_web_fork(session_code, records)
        if session is None and not web_fork:
            session = {"data": {}}
        _verify_session_scope(session, actor, session_code, biz, web_fork=web_fork)
        authorize_business_id(actor, biz)
        if web_fork:
            records = _restore_fork_message_ids(records)
        bound = [row for row in records if str((row.get("property") or {}).get("turn_id") or "") in protected]
        return {
            str(row["property"]["turn_id"])
            for row in _authorized_records(actor, session_code, biz, bound)
            if row.get("role") in {"assistant", "ai"} and (row.get("property") or {}).get("turn_id")
        }
    except Exception:
        return set()


def web_history_access(session_code, username, bk_biz_id):
    """Capture identity on the request thread, before the Web stream starts."""
    from functools import partial

    from ai_whale.mcp.alert_evidence import read_inline_alert

    actor, biz = _web_actor(session_code, username, bk_biz_id)
    embedded = parse_monitor_session_biz_id(session_code)

    def filter_records(session, records):
        web_fork = _is_web_fork(session_code, records)
        if not actor or (not web_fork and embedded is None and (session.get("data") or {}).get("bk_biz_id") is None):
            # Never use unverified history as context for a new, attested answer.
            return records[-1:] if records and records[-1].get("role") == "user" else []
        _verify_session_scope(session, actor, session_code, biz, web_fork=web_fork)
        if web_fork:
            records = _restore_fork_message_ids(records)
        accepted = _authorized_records(actor, session_code, biz, records)
        current = next((row for row in reversed(records) if row.get("role") == "user"), None)
        if current is None or not any(row is current for row in accepted):
            raise ValueError("当前会话轮次不可用")
        # 权限变化会隐藏上一轮。只携带当前已核验身份、业务、会话下的相邻任务号，不向模型暴露原记录。
        progress_id = ""
        if len(records) >= 3 and records[-1] is current and (alert_id := progress_alert_id(current.get("content"))):
            prior = next((r for r in reversed(records[:-1]) if r.get("role") == "user"), None)
            if prior:
                progress_id = manual_progress_id((prior, records[-2]), alert_id)
        return WebHistory(accepted, progress_id)

    return filter_records, partial(read_inline_alert, actor, biz) if actor else None


def _tenant_matches(data, actor):
    values = [data.get(key) for key in ("bk_tenant_id", "tenant_id") if data.get(key) not in (None, "")]
    return (bool(values) or not getattr(settings, "ENABLE_MULTI_TENANT_MODE", False)) and all(
        value == actor.tenant_id for value in values
    )


def _iter_sessions(interface, actor):
    """Use only AIDEV's per-user listing. Never follow a URL returned in the pagination metadata."""
    seen = set()
    scanned = 0
    deadline = time.monotonic() + 20
    for page in range(1, 1001):
        response = interface.list_chat_sessions(username=actor.username, page=page, page_size=100)
        if not isinstance(response, dict) or response.get("result") is False:
            raise WhaleUnavailable()
        data = response.get("data")
        rows = data.get("results") if isinstance(data, dict) else data
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise WhaleUnavailable()
        scanned += len(rows)
        before = len(seen)
        for row in rows:
            code = row.get("session_code")
            if not isinstance(code, str) or code in seen:
                continue
            seen.add(code)
            if row.get("is_temporary") or any(
                row.get(key) not in (None, "", actor.username) for key in ("username", "created_by", "bk_username")
            ):
                continue
            if not _tenant_matches(row, actor):
                continue
            if row.get("bk_biz_id") is not None and parse_strict_biz_id(
                row["bk_biz_id"]
            ) != parse_monitor_session_biz_id(code):
                continue
            yield row
        if not isinstance(data, dict):
            return
        count = data.get("count")
        more = bool(data.get("next")) or (isinstance(count, int) and scanned < count)
        if rows and len(seen) == before:
            break
        if not more:
            return
        if not rows or time.monotonic() >= deadline:
            break
    raise WhaleUnavailable("会话分页未完整返回，请稍后重试。")


def _session_state(actor, code, biz, interface, *, records=None):
    run, busy = WhaleSessionCoordinator.session_state(actor.tenant_id, actor.username, code)
    if run and run.bk_biz_id != biz:
        raise PermissionDenied("会话业务与指定业务不一致")
    if not run and busy:

        def read_records():
            if records is not None:
                return records
            return (interface or _get_aidev_interface()).iter_chat_session_contents(code, username=actor.username)

        with _aidev_errors():
            ChatRun.reconcile_web(code, actor.username, read_records)
        busy = ChatRun.is_active(code, actor.username)
    if run and (run.pending_user_digest or run.expired() or not busy):
        reconcile_run(run.request_id, interface=interface)
        run, busy = WhaleSessionCoordinator.session_state(actor.tenant_id, actor.username, code)
    return run, busy


def list_whale_sessions(
    actor: WhaleActor,
    *,
    bk_biz_id: Any = None,
    bk_biz_name: str = "",
    page: int = 1,
    page_size: int = 20,
    include_spaces: bool = False,
    interface=None,
) -> dict[str, Any]:
    parsed_id = None
    if bk_biz_id is not None:
        parsed_id = parse_strict_biz_id(bk_biz_id)
        if parsed_id is None:
            raise ValidationError({"bk_biz_id": "业务 ID 无效"})

    clean_name = (bk_biz_name or "").strip()
    spaces = fetch_authorized_spaces(actor)
    by_id = {row["bk_biz_id"]: row for row in spaces}
    scoped_space: dict[str, Any] | None = None

    if clean_name:
        folded = clean_name.casefold()
        matches = [
            row
            for row in spaces
            if (row.get("space_name") or "").casefold() == folded
            or (row.get("display_name") or "").casefold() == folded
        ]
        if parsed_id is not None:
            matches = [row for row in matches if row["bk_biz_id"] == parsed_id]
            if len(matches) != 1:
                raise PermissionDenied("指定的业务 ID 与业务名称不一致，或当前账号无权查看该业务的小鲸会话")
            scoped_space = matches[0]
            by_id = {parsed_id: scoped_space}
        elif len(matches) != 1:
            candidates = (
                matches[:10]
                if matches
                else [
                    row
                    for row in spaces
                    if folded in (row.get("space_name") or "").casefold()
                    or folded in (row.get("display_name") or "").casefold()
                ][:10]
            )
            needs_payload: dict[str, Any] = {
                "schema_version": SCHEMA_VERSION,
                "status": "needs_business",
                "resolution": "ambiguous" if len(matches) > 1 else "no_match",
                "candidates": candidates,
            }
            if include_spaces:
                needs_payload["authorized_spaces"] = spaces
            return needs_payload
        else:
            scoped_space = matches[0]
            by_id = {scoped_space["bk_biz_id"]: scoped_space}
    elif parsed_id is not None:
        if parsed_id not in by_id:
            raise PermissionDenied("当前账号无权查看该业务的小鲸会话")
        scoped_space = by_id[parsed_id]
        by_id = {parsed_id: scoped_space}

    start = (page - 1) * page_size
    total = 0
    items = []
    if by_id:
        with _aidev_errors():
            aidev = interface or _get_aidev_interface()
            for row in _iter_sessions(aidev, actor):
                code = row["session_code"]
                biz = parse_monitor_session_biz_id(code)
                if biz not in by_id:
                    continue
                total += 1
                if not start < total <= start + page_size:
                    continue
                run, busy = _session_state(actor, code, biz, aidev)
                items.append(
                    {
                        "session_code": code,
                        "session_name": sanitize_untrusted_text(row.get("session_name"), max_length=64),
                        "bk_biz_id": biz,
                        "space_name": by_id[biz].get("space_name", ""),
                        "state": run.status if run else ("running" if busy else "idle"),
                        "active_request_id": run.request_id if run else None,
                        "web_url": build_web_url(biz, session_code=code),
                        "updated_at": format_shanghai_iso(row.get("updated_at") or row.get("update_time")),
                        "created_at": format_shanghai_iso(row.get("created_at") or row.get("create_time")),
                    }
                )
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "account": {"username": actor.username, **current_environment_summary()},
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "has_more": start + len(items) < total,
    }
    if scoped_space is not None:
        payload["scope"] = {
            "bk_biz_id": scoped_space["bk_biz_id"],
            "space_uid": scoped_space.get("space_uid", ""),
            "space_name": scoped_space.get("space_name", ""),
            "display_name": scoped_space.get("display_name", ""),
        }
    if include_spaces:
        payload["authorized_spaces"] = spaces
    return payload


def _session_target(session_code, web_url, bk_biz_id):
    url_biz = None
    if web_url:
        parsed = parse_monitor_web_url(web_url)
        session_code, url_biz = parsed["session_code"], parsed["bk_biz_id"]
    if not session_code or not SESSION_CODE_RE.fullmatch(session_code):
        raise ValidationError({"session_code": "请提供有效的小鲸会话标识"})
    explicit = parse_strict_biz_id(bk_biz_id)
    if bk_biz_id is not None and explicit is None:
        raise ValidationError({"bk_biz_id": "业务 ID 无效"})
    biz = parse_monitor_session_biz_id(session_code)
    if biz is None:
        if session_code.startswith("monitor-"):
            raise ValidationError({"session_code": "无效的监控会话标识"})
        if explicit is None:
            raise ValidationError({"bk_biz_id": "旧格式会话需要显式指定业务或空间 ID"})
        biz = explicit
    if any(value is not None and value != biz for value in (url_biz, explicit)):
        raise PermissionDenied("指定的业务与会话或链接中的业务不一致")
    return session_code, biz


def _owned_run(actor, request_id, session_code=""):
    return WhaleSessionCoordinator.get_owned_run(
        tenant_id=actor.tenant_id, username=actor.username, request_id=request_id, session_code=session_code
    )


def _may_be_web_fork(response, code: str) -> bool:
    data = response.get("data") if isinstance(response, dict) and response.get("result") is not False else None
    return (
        isinstance(data, dict)
        and parse_monitor_session_biz_id(code) is None
        and data.get("bk_biz_id") is None
        and bool(re.fullmatch(r"[a-f0-9]{32}", code))
    )


def _owned_session(interface, actor, code, biz, *, access_only=False):
    response = interface.retrieve_owned_chat_session(code, username=actor.username, access_only=access_only)
    return _verify_session_scope(response, actor, code, biz)


def _verify_session_scope(response, actor, code, biz, *, web_fork=False):
    data = response.get("data") if isinstance(response, dict) and response.get("result") is not False else None
    if not isinstance(data, dict) or data.get("session_code") not in (None, "", code):
        raise NotFound("会话不存在或无权访问")
    if not _tenant_matches(data, actor):
        raise PermissionDenied("会话租户与当前租户不一致")
    if not web_fork and parse_monitor_session_biz_id(code) is None and data.get("bk_biz_id") is None:
        raise PermissionDenied("旧会话缺少可核实的业务归属")
    if data.get("bk_biz_id") is not None and parse_strict_biz_id(data["bk_biz_id"]) != biz:
        raise PermissionDenied("会话业务与指定业务不一致")
    return data


def _run_result(run):
    return build_run_result(run=run, session_code=run.session_code, bk_biz_id=run.bk_biz_id)


def _has_committed_answer(run, records, turns):
    if not turns or turns[-1]["turn_id"] != run.turn_id or not turns[-1]["answer_text"]:
        return False
    for row in reversed(records):
        prop = row.get("property") or {}
        if prop.get("turn_id") != run.turn_id or row.get("role") not in {"assistant", "ai", "tool"}:
            continue
        builtin = prop.get("builtin_property") or {}
        msg_id = builtin.get("message_id") or row.get("message_id")
        return (
            row.get("role") != "tool"
            and not record_has_tool_calls(row)
            and (not run.assistant_message_id or msg_id == run.assistant_message_id)
        )
    return False


def get_whale_session(
    actor: WhaleActor,
    *,
    request_id: str = "",
    session_code: str = "",
    web_url: str = "",
    bk_biz_id=None,
    limit: int = 10,
    interface=None,
) -> dict[str, Any]:
    if sum(bool(v) for v in (request_id, session_code, web_url)) != 1:
        raise ValidationError("请从 request_id、session_code、web_url 中精确提供一项")

    run = None
    if request_id:
        run = _owned_run(actor, request_id)
        session_code, biz = run.session_code, run.bk_biz_id
        if bk_biz_id is not None and parse_strict_biz_id(bk_biz_id) != biz:
            raise PermissionDenied("指定业务与运行记录不一致")
    else:
        session_code, biz = _session_target(session_code, web_url, bk_biz_id)
    authorize_business_id(actor, biz)
    if run and run.error_code == "capacity_full":
        # The reservation failed before AIDEV could create the session or persist a message.
        return _run_result(run)
    if run and run.active:
        reconcile_run(run.request_id, interface=interface)
        run = _owned_run(actor, request_id)
    if run and (run.active or run.status == run.STATUS_TIMED_OUT):
        return _run_result(run)

    active, busy = None, False
    with _aidev_errors():
        aidev = interface or _get_aidev_interface()
        session_response = aidev.retrieve_owned_chat_session(session_code, username=actor.username, access_only=False)
        fork_candidate = _may_be_web_fork(session_response, session_code)
        data = _verify_session_scope(session_response, actor, session_code, biz, web_fork=fork_candidate)
    before = None
    if run is None:
        before, _ = WhaleSessionCoordinator.session_state(actor.tenant_id, actor.username, session_code)

    def read_history():
        with _aidev_errors():
            records = list(aidev.iter_chat_session_contents(session_code, username=actor.username))
        if fork_candidate:
            web_fork = _is_web_fork(session_code, records)
            _verify_session_scope(session_response, actor, session_code, biz, web_fork=web_fork)
            records = _restore_fork_message_ids(records)
        with log_catalog_read_scope(actor.tenant_id, actor.username, biz):
            turns, warnings = project_session_turns(
                records,
                tenant_id=actor.tenant_id,
                username=actor.username,
                session_code=session_code,
                bk_biz_id=biz,
                turn_id_filter=run.turn_id if request_id else "",
                limit=limit,
                turn_access_checker=_turn_access_checker(actor, biz),
            )
        return records, turns, warnings

    records, turns, warnings = read_history()
    if run is None:
        # The user write and queue transition can both have happened during history pagination.
        active, busy = _session_state(actor, session_code, biz, aidev, records=records)
        if (
            turns
            and records[-1].get("role") == "user"
            and turns[-1]["turn_id"] == (records[-1].get("property") or {}).get("turn_id")
            and ChatRun.pending_stopped(session_code, actor.username, records[-1])
        ):
            turns[-1]["status"] = WhaleRunState.STATUS_CANCELLED
    if run is None and (turns or before) and not (active or busy):
        latest_id = turns[-1]["turn_id"] if turns else before.request_id
        if before and not any(turn["turn_id"] == before.turn_id for turn in turns):
            latest_id = before.request_id
        latest = WhaleSessionCoordinator.get_run(latest_id)
        if (
            latest
            and not latest.active
            and (latest.tenant_id, latest.username, latest.session_code, latest.bk_biz_id)
            == (actor.tenant_id, actor.username, session_code, biz)
        ):
            run = latest
    if run and run.status == run.STATUS_SUCCEEDED and not _has_committed_answer(run, records, turns):
        records, turns, warnings = read_history()
        if not _has_committed_answer(run, records, turns):
            raise WhaleUnavailable("最新回复尚未同步，请稍后重试。")
    result = build_run_result(
        run=run,
        session_code=session_code,
        bk_biz_id=biz,
        turns=turns,
        warnings=warnings,
        session_name=data.get("session_name") or "",
    )
    if active or busy:
        # A session lookup still returns its history. Only polling by request_id suppresses the transcript.
        result.update(
            status=active.status if active else "running",
            request_id=active.request_id if active else None,
            poll_after_seconds=3,
            answer_text=None,
            tools=[],
            artifacts=[],
        )
    return result


def _initialize_run(actor, run, interface, new_session, title, message):
    def valid():
        return WhaleSessionCoordinator.is_initializing_lease_valid(run.request_id, run.lease_token, run.generation)

    if not valid():
        return False
    with _aidev_errors(), _RunHeartbeat(run):
        aidev = interface or _get_aidev_interface()
        if new_session:
            response = aidev.create_chat_session(
                params={
                    "session_code": run.session_code,
                    "session_name": title,
                    "is_temporary": False,
                    "agent_code": settings.AIDEV_AGENT_APP_CODE,
                },
                username=actor.username,
            )
            if not isinstance(response, dict) or response.get("result") is False:
                raise WhaleUnavailable("创建小鲸会话失败。")
            data = response.get("data")
            if isinstance(data, dict) and data.get("session_code") not in (None, "", run.session_code):
                raise WhaleUnavailable("会话标识与创建请求不一致。")
            if getattr(settings, "ENABLE_MULTI_TENANT_MODE", False):
                _owned_session(aidev, actor, run.session_code, run.bk_biz_id)
        else:
            session_response = aidev.retrieve_owned_chat_session(
                run.session_code, username=actor.username, access_only=True
            )
            fork_candidate = _may_be_web_fork(session_response, run.session_code)
            _verify_session_scope(session_response, actor, run.session_code, run.bk_biz_id, web_fork=fork_candidate)
            records = None
            if fork_candidate:
                records = list(aidev.iter_chat_session_contents(run.session_code, username=run.username))
                _verify_session_scope(
                    session_response,
                    actor,
                    run.session_code,
                    run.bk_biz_id,
                    web_fork=_is_web_fork(run.session_code, records),
                )
                records = _restore_fork_message_ids(records)
            _ensure_ready_history(aidev, run, records=records)
        if not valid() or not WhaleSessionCoordinator.refresh_run_heartbeat(
            run.request_id, run.lease_token, run.generation
        ):
            return False
        if (run.deadline_at - timezone.now()).total_seconds() <= _USER_WRITE_TIMEOUT:
            raise WhaleUnavailable("提问写入超时，请稍后重试。")
        if not _create_or_confirm_user_message(aidev, run=run, message=message):
            return None
    return WhaleSessionCoordinator.mark_run_queued(run)


def _submit(actor, run, interface, new_session, title, message, submit_fn):
    fence = {"request_id": run.request_id, "lease_token": run.lease_token, "generation": run.generation}
    try:
        release = acquire_execution_slot()
    except BaseException as exc:
        error = "capacity_full" if isinstance(exc, WhaleUnavailable) else "submit_failed"
        WhaleSessionCoordinator.finish_run(**fence, status=run.STATUS_FAILED, error_code=error)
        raise
    try:
        try:
            queued = _initialize_run(actor, run, interface, new_session, title, message)
        except BaseException as exc:
            status = run.STATUS_NEEDS_WEB if isinstance(exc, SessionWebRequired) else run.STATUS_FAILED
            WhaleSessionCoordinator.finish_run(**fence, status=status, error_code=type(exc).__name__)
            raise
        if queued is None:
            return None
        if not queued:
            WhaleSessionCoordinator.finish_run(**fence, status=run.STATUS_CANCELLED)
            return None
        try:
            if submit_fn is not None and submit_fn is not submit_run_in_background:
                return submit_fn(run.request_id)
            done = submit_run_in_background(run.request_id, release=release)
            release = None
            return done
        except BaseException as exc:
            WhaleSessionCoordinator.finish_run(**fence, status=run.STATUS_FAILED, error_code="submit_failed")
            if not isinstance(exc, Exception):
                raise
            raise WhaleUnavailable("提交小鲸任务失败，请稍后重新提问。") from exc
    finally:
        if release is not None:
            release()


def ask_whale(
    actor: WhaleActor,
    *,
    message: str,
    idempotency_key: str,
    new_session: bool = False,
    bk_biz_id: Any = None,
    bk_biz_name: str = "",
    session_code: str = "",
    web_url: str = "",
    session_name: str = "",
    wait_seconds: int = 0,
    interface=None,
    submit_fn=None,
) -> dict[str, Any]:
    require_hermes_agui()
    if not isinstance(message, str) or not message.strip() or len(message) > 16384:
        raise ValidationError({"message": "请提供有效的提问内容"})
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 255:
        raise ValidationError({"idempotency_key": "请提供有效的幂等键"})
    if type(wait_seconds) is not int or not 0 <= wait_seconds <= MAX_WAIT_SECONDS:
        raise ValidationError({"wait_seconds": "等待时间必须是 0 至 20 秒的整数"})
    if (session_code and web_url) or ((session_code or web_url) and new_session):
        raise ValidationError("请从新建会话、session_code、web_url 中选择一项")

    new_session = not (session_code or web_url)
    if not new_session:
        session_code, bk_biz_id = _session_target(session_code, web_url, bk_biz_id)
    if bk_biz_name or bk_biz_id is None:
        space, error = resolve_authorized_business(actor, bk_biz_id=bk_biz_id, bk_biz_name=bk_biz_name)
        if error:
            return {"schema_version": SCHEMA_VERSION, **error}
        bk_biz_id = space["bk_biz_id"]
    biz = authorize_business_id(actor, bk_biz_id)["bk_biz_id"]
    if not new_session:
        _session_state(actor, session_code, biz, interface)
    title = default_session_name(message, session_name) if new_session else ""
    run, created = WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id=actor.tenant_id,
        username=actor.username,
        bk_biz_id=biz,
        session_code=build_monitor_session_code(biz) if new_session else session_code,
        idempotency_key=idempotency_key.strip(),
        normalized_input={
            "new_session": new_session,
            "bk_biz_id": biz,
            "session_code": session_code,
            "session_name": title,
            "message": message,
        },
    )
    done = None
    if created:
        done = _submit(actor, run, interface, new_session, title, message, submit_fn)
    elif run.active:
        reconcile_run(run.request_id, interface=interface)

    deadline = time.monotonic() + wait_seconds
    if done is not None and wait_seconds:
        done.wait(wait_seconds)
    run = _owned_run(actor, run.request_id)
    while not created and run.active and (remaining := deadline - time.monotonic()) > 0:
        time.sleep(min(_WAIT_POLL_INTERVAL, remaining))
        run = _owned_run(actor, run.request_id)
    if run.active or (run.status == run.STATUS_CANCELLED and run.started_at is None):
        return _run_result(run)
    return get_whale_session(actor, request_id=run.request_id, limit=1, interface=interface)


def cancel_whale_run(actor: WhaleActor, *, request_id: str, session_code: str = "", interface=None) -> dict[str, Any]:
    run = _owned_run(actor, request_id, session_code)
    authorize_business_id(actor, run.bk_biz_id)
    result = WhaleSessionCoordinator.cancel_run_by_id(
        tenant_id=actor.tenant_id, username=actor.username, request_id=run.request_id, session_code=session_code
    )
    return {"schema_version": SCHEMA_VERSION, **result}

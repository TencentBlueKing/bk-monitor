"""Personal session listing, polling, async asking, and cancellation for AI Whale MCP."""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from django.conf import settings
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError

from ai_agent.services import agui_api
from ai_whale.mcp.contracts import (
    SCHEMA_VERSION,
    build_monitor_session_code,
    build_web_url,
    default_session_name,
    format_shanghai_iso,
    parse_monitor_web_url,
)
from ai_whale.mcp.coordination import (
    SessionWebRequired,
    WhaleSessionCoordinator,
)
from ai_whale.mcp.dispatch import enqueue_run_on_scheduler
from ai_whale.mcp.executor import reconcile_run
from ai_whale.mcp.identity import (
    WhaleActor,
    authorize_business_id,
    authorize_observability_tool,
    fetch_authorized_spaces,
    resolve_authorized_business,
)
from ai_whale.mcp.projection import build_run_result, project_session_turns
from ai_whale.mcp.settings import current_environment_summary, parse_strict_biz_id
from ai_whale.models import WhaleMCPRun, WhaleSessionBinding

logger = logging.getLogger("ai_whale")

MAX_WAIT_SECONDS = 20
_WAIT_POLL_INTERVAL = 0.5
_monotonic = time.monotonic
_sleep = time.sleep


class WhaleUnavailable(APIException):
    status_code = 503
    default_detail = "监控小鲸服务暂不可用，请稍后使用同一个 idempotency_key 重试。"


def _get_aidev_interface():
    from ai_whale.resources.resources import aidev_interface

    return aidev_interface


def _ensure_ready_history(interface, *, session_code: str, username: str) -> None:
    """Refuse to append a new MCP turn after an unanswered or in-flight user turn."""
    try:
        records = list(interface.iter_chat_session_contents(session_code, username=username))
    except Exception as exc:
        raise WhaleUnavailable("暂时无法核对会话历史，请稍后重试。") from exc
    if not records:
        return
    last_user_idx = next((idx for idx in reversed(range(len(records))) if records[idx].get("role") == "user"), None)
    if last_user_idx is None:
        return
    latest_user = records[last_user_idx]
    latest_turn = str(((latest_user.get("property") or {}).get("turn_id")) or "")
    if str(latest_user.get("status") or "").lower() in {"loading", "pending", "streaming"}:
        raise SessionWebRequired()

    tail = records[last_user_idx + 1 :]
    has_terminal_answer = any(
        row.get("role") in {"assistant", "ai"}
        and str(row.get("status") or "").lower() not in {"loading", "pending", "streaming"}
        and (
            (isinstance(row.get("content"), str) and row["content"].strip())
            or ((row.get("property") or {}).get("extra") or {}).get("generative_ui_publications")
        )
        and (not latest_turn or str(((row.get("property") or {}).get("turn_id")) or "") == latest_turn)
        for row in tail
    )
    if has_terminal_answer:
        return

    # Allow continuing after a known terminal failed/cancelled/timed_out MCP run.
    if latest_turn:
        try:
            uid = uuid.UUID(latest_turn)
        except ValueError:
            raise SessionWebRequired() from None
        if WhaleMCPRun.objects.filter(
            pk=uid,
            session_code=session_code,
            status__in=(
                WhaleMCPRun.STATUS_FAILED,
                WhaleMCPRun.STATUS_CANCELLED,
                WhaleMCPRun.STATUS_TIMED_OUT,
            ),
        ).exists():
            return
    raise SessionWebRequired()


def _create_or_confirm_user_message(interface, *, run: WhaleMCPRun, message: str) -> None:
    """Write the user message with deterministic turn_id/message_id and verify it in history."""
    records = list(interface.iter_chat_session_contents(run.session_code, username=run.username))
    for row in reversed(records):
        prop = row.get("property") or {}
        builtin = prop.get("builtin_property") or {}
        if (
            str(prop.get("turn_id") or "") == run.turn_id
            and str(builtin.get("message_id") or "") == run.user_message_id
        ):
            return

    response = interface.create_chat_session_content(
        params={
            "session_code": run.session_code,
            "role": "user",
            "content": message,
            "status": "complete",
            "property": {
                "turn_id": run.turn_id,
                "builtin_property": {"message_id": run.user_message_id},
            },
        },
        username=run.username,
    )
    if not isinstance(response, dict) or response.get("result") is False:
        raise WhaleUnavailable("提交提问到会话历史失败，请使用同一幂等键重试。")

    # Confirm write via readback (AIDEV POST timeout may still commit remotely).
    confirmed = list(interface.iter_chat_session_contents(run.session_code, username=run.username))
    matched = any(
        row.get("role") == "user"
        and str(((row.get("property") or {}).get("turn_id")) or "") == run.turn_id
        and row.get("content") == message
        for row in reversed(confirmed)
    )
    if not matched:
        raise WhaleUnavailable("未能确认提问已写入会话历史，请稍后重试。")


def _wait_for_run_terminal(request_id: uuid.UUID, wait_seconds: int) -> str | None:
    """Poll run status by PK without holding any session lock."""
    deadline = _monotonic() + wait_seconds
    status = None
    while True:
        status = WhaleMCPRun.objects.filter(pk=request_id).values_list("status", flat=True).first()
        if status is None or status not in WhaleMCPRun.ACTIVE_STATUSES:
            return status
        remaining = deadline - _monotonic()
        if remaining <= 0:
            return status
        _sleep(min(_WAIT_POLL_INTERVAL, remaining))


_CARD_TYPE_TOOL_MAP: dict[str, str] = {
    "alert_summary": "get_alert_info",
    "alert_detail": "get_alert_info",
    "alert_list": "list_alerts",
    "alert_diagnosis": "get_alert_info",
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


def _artifact_access_checker(actor: WhaleActor, bk_biz_id: int):
    """Fail-closed re-authorization for EVERY historical Generative UI artifact (alert + non-alert)."""
    tool_decision_cache: dict[str, bool] = {}

    def _check_tool(tool_name: str, resource_context: dict[str, Any] | None = None) -> bool:
        cache_key = f"{tool_name}:{sorted((resource_context or {}).items())}"
        if cache_key in tool_decision_cache:
            return tool_decision_cache[cache_key]
        try:
            authorize_observability_tool(actor, bk_biz_id, tool_name, resource_context=resource_context)
            tool_decision_cache[cache_key] = True
            return True
        except Exception:
            tool_decision_cache[cache_key] = False
            return False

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
            if not _check_tool("get_alert_info", {"bk_biz_id": bk_biz_id, "id": source_alert_id}):
                return False

        card_type = str(artifact.get("card_type") or "").strip().lower()
        required_tool = _CARD_TYPE_TOOL_MAP.get(card_type)
        if required_tool is None:
            # Unknown card type fails closed unless explicitly mapped.
            return False
        if required_tool:
            return _check_tool(required_tool, {"bk_biz_id": bk_biz_id})
        return True

    return _check


def list_whale_sessions(
    actor: WhaleActor,
    *,
    bk_biz_id: Any = None,
    page: int = 1,
    page_size: int = 20,
    include_spaces: bool = False,
) -> dict[str, Any]:
    """List verified personal Monitor XiaoJing sessions filtered by currently authorized spaces."""
    authorized_spaces = fetch_authorized_spaces(actor)
    space_by_id = {row["bk_biz_id"]: row for row in authorized_spaces}

    filter_biz = None
    if bk_biz_id is not None:
        filter_biz = parse_strict_biz_id(bk_biz_id)
        if filter_biz is None:
            raise ValidationError({"bk_biz_id": "业务 ID 无效"})
        if filter_biz not in space_by_id:
            raise PermissionDenied("当前账号无权查看该业务的小鲸会话")

    qs = WhaleSessionBinding.objects.filter(
        tenant_id=actor.tenant_id,
        username=actor.username,
        bk_biz_id__in=([filter_biz] if filter_biz is not None else list(space_by_id.keys())),
    ).order_by("-updated_at")

    total = qs.count()
    start = (page - 1) * page_size
    bindings = list(qs[start : start + page_size])

    items = []
    for binding in bindings:
        sp = space_by_id.get(binding.bk_biz_id, {})
        items.append(
            {
                "session_code": binding.session_code,
                "bk_biz_id": binding.bk_biz_id,
                "space_name": sp.get("space_name", ""),
                "source": binding.source,
                "state": binding.state,
                "active_request_id": str(binding.active_request_id) if binding.active_request_id else None,
                "web_url": build_web_url(binding.bk_biz_id, session_code=binding.session_code),
                "updated_at": format_shanghai_iso(binding.updated_at),
                "created_at": format_shanghai_iso(binding.created_at),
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
    if include_spaces:
        payload["authorized_spaces"] = authorized_spaces
    return payload


def get_whale_session(
    actor: WhaleActor,
    *,
    request_id: str = "",
    session_code: str = "",
    web_url: str = "",
    limit: int = 10,
    interface=None,
) -> dict[str, Any]:
    """Poll an active run lightly or fetch verified session transcript + tools + structured artifacts."""
    provided = [k for k, v in (("request_id", request_id), ("session_code", session_code), ("web_url", web_url)) if v]
    if len(provided) != 1:
        raise ValidationError("请从 request_id、session_code、web_url 中精确提供一项")

    run: WhaleMCPRun | None = None
    expected_biz: int | None = None

    if request_id:
        try:
            uid = uuid.UUID(str(request_id))
        except (ValueError, TypeError) as exc:
            raise NotFound("找不到指定的运行记录") from exc
        run = WhaleMCPRun.objects.filter(pk=uid, tenant_id=actor.tenant_id, username=actor.username).first()
        if run is None:
            raise NotFound("找不到指定的运行记录")
        session_code = run.session_code
        expected_biz = run.bk_biz_id
    elif web_url:
        parsed = parse_monitor_web_url(web_url, field_name="web_url")
        if not parsed.get("session_code"):
            raise ValidationError({"web_url": "链接未包含小鲸 session_code"})
        session_code = parsed["session_code"]
        expected_biz = parsed.get("bk_biz_id")

    binding = WhaleSessionCoordinator.get_owned_binding(
        tenant_id=actor.tenant_id,
        username=actor.username,
        session_code=session_code,
        bk_biz_id=expected_biz,
    )
    if binding is None:
        raise PermissionDenied("无法确认该会话归属当前用户与业务空间，请先通过监控小鲸建立绑定会话")

    # Re-verify VIEW_BUSINESS permission on every read (handles dynamic revocation!).
    authorize_business_id(actor, binding.bk_biz_id)

    if run is not None:
        if run.status in WhaleMCPRun.ACTIVE_STATUSES:
            reconcile_run(str(run.pk))
            run.refresh_from_db()
        if run.status in WhaleMCPRun.ACTIVE_STATUSES:
            return build_run_result(
                run=run,
                session_code=session_code,
                bk_biz_id=binding.bk_biz_id,
            )

    aidev = interface or _get_aidev_interface()
    session_resp = aidev.retrieve_owned_chat_session(session_code, username=actor.username, access_only=False)
    session_data = session_resp.get("data") if isinstance(session_resp, dict) else {}
    raw_records = list(aidev.iter_chat_session_contents(session_code, username=actor.username))
    turns, warnings = project_session_turns(
        raw_records,
        tenant_id=actor.tenant_id,
        username=actor.username,
        session_code=session_code,
        bk_biz_id=binding.bk_biz_id,
        turn_id_filter=run.turn_id if run is not None else "",
        limit=limit,
        artifact_access_checker=_artifact_access_checker(actor, binding.bk_biz_id),
    )

    latest_run = run
    if latest_run is None:
        candidate_run = (
            WhaleMCPRun.objects.filter(
                tenant_id=actor.tenant_id,
                username=actor.username,
                session_code=session_code,
            )
            .order_by("-created_at")
            .first()
        )
        # Only pair candidate_run when it corresponds to the latest visible turn (avoid attaching
        # a stale failed MCP run status onto a newer Web turn!).
        if candidate_run is not None and (
            candidate_run.status in WhaleMCPRun.ACTIVE_STATUSES
            or not turns
            or turns[-1].get("turn_id") == candidate_run.turn_id
        ):
            latest_run = candidate_run

    return build_run_result(
        run=latest_run,
        session_code=session_code,
        bk_biz_id=binding.bk_biz_id,
        turns=turns,
        warnings=warnings,
        session_name=str((session_data or {}).get("session_name") or ""),
    )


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
    enqueue_fn=None,
) -> dict[str, Any]:
    """Submit an idempotent async question to Monitor XiaoJing (Hermes + AG-UI + 66 read-only tools)."""
    if getattr(settings, "AI_AGENT_BACKEND", "aidev") != "hermes" or not agui_api.enabled():
        raise WhaleUnavailable("当前环境未启用 Hermes + AG-UI 小鲸后端")

    has_existing_target = bool(session_code or web_url)
    if session_code and web_url:
        raise ValidationError("session_code 与 web_url 只能提供一项")
    if has_existing_target and new_session:
        raise ValidationError("续聊已有会话时不能同时设置 new_session=true")
    if not has_existing_target and not new_session:
        if bk_biz_id is not None or bk_biz_name:
            new_session = True
        else:
            raise ValidationError("新会话请提供 bk_biz_id 或 bk_biz_name，续聊请提供 session_code 或 web_url")

    target_biz: int
    resolved_session_code: str
    if new_session:
        space, resolution_err = resolve_authorized_business(actor, bk_biz_id=bk_biz_id, bk_biz_name=bk_biz_name)
        if resolution_err is not None:
            return {"schema_version": SCHEMA_VERSION, **resolution_err}
        target_biz = space["bk_biz_id"]
        resolved_session_code = build_monitor_session_code(target_biz)
    else:
        url_biz_id = None
        if web_url:
            parsed = parse_monitor_web_url(web_url, field_name="web_url")
            if not parsed.get("session_code"):
                raise ValidationError({"web_url": "链接未包含可续聊的 session_code"})
            resolved_session_code = parsed["session_code"]
            url_biz_id = parsed.get("bk_biz_id")
        else:
            resolved_session_code = session_code

        expected_biz = url_biz_id
        if bk_biz_id is not None or bk_biz_name:
            space, resolution_err = resolve_authorized_business(actor, bk_biz_id=bk_biz_id, bk_biz_name=bk_biz_name)
            if resolution_err is not None:
                return {"schema_version": SCHEMA_VERSION, **resolution_err}
            if expected_biz is not None and expected_biz != space["bk_biz_id"]:
                raise PermissionDenied("指定的业务与链接中的业务不一致")
            expected_biz = space["bk_biz_id"]

        binding = WhaleSessionCoordinator.get_owned_binding(
            tenant_id=actor.tenant_id,
            username=actor.username,
            session_code=resolved_session_code,
            bk_biz_id=expected_biz,
        )
        if binding is None:
            raise PermissionDenied("无法确认该会话属于当前用户和业务空间，请新建会话或核对 session_code")
        target_biz = binding.bk_biz_id
        authorize_business_id(actor, target_biz)

    clean_title = default_session_name(message, session_name)
    normalized_input = {
        "new_session": bool(new_session),
        "bk_biz_id": target_biz,
        "session_code": "" if new_session else resolved_session_code,
        "session_name": clean_title if new_session else "",
        "message": message,
    }

    run, created = WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id=actor.tenant_id,
        username=actor.username,
        bk_biz_id=target_biz,
        session_code=resolved_session_code,
        idempotency_key=idempotency_key,
        normalized_input=normalized_input,
    )

    aidev = interface or _get_aidev_interface()
    # ONLY the creator (`created=True`) performs remote AIDEV initialization — overlapping replays
    # sharing the same idempotency_key MUST NOT duplicate create_chat_session / user message writes!
    if created and run.status == WhaleMCPRun.STATUS_INITIALIZING:
        try:
            if not WhaleSessionCoordinator.is_initializing_lease_valid(run.pk, run.lease_token, run.generation):
                WhaleSessionCoordinator.finish_run(
                    request_id=run.pk,
                    lease_token=run.lease_token,
                    generation=run.generation,
                    status=WhaleMCPRun.STATUS_CANCELLED,
                )
                run.refresh_from_db()
                return build_run_result(run=run, session_code=run.session_code, bk_biz_id=run.bk_biz_id)

            if new_session:
                aidev.create_chat_session(
                    params={
                        "session_code": run.session_code,
                        "session_name": clean_title,
                        "is_temporary": False,
                        "agent_code": settings.AIDEV_AGENT_APP_CODE,
                    },
                    username=actor.username,
                )
            else:
                aidev.retrieve_owned_chat_session(run.session_code, username=actor.username, access_only=True)
                _ensure_ready_history(aidev, session_code=run.session_code, username=actor.username)

            if not WhaleSessionCoordinator.is_initializing_lease_valid(run.pk, run.lease_token, run.generation):
                WhaleSessionCoordinator.finish_run(
                    request_id=run.pk,
                    lease_token=run.lease_token,
                    generation=run.generation,
                    status=WhaleMCPRun.STATUS_CANCELLED,
                )
                run.refresh_from_db()
                return build_run_result(run=run, session_code=run.session_code, bk_biz_id=run.bk_biz_id)

            _create_or_confirm_user_message(aidev, run=run, message=message)
            queued = WhaleSessionCoordinator.mark_run_queued(run)
            if not queued:
                # Lease was cancelled/stopped mid-init; finish cleanly without enqueuing.
                WhaleSessionCoordinator.finish_run(
                    request_id=run.pk,
                    lease_token=run.lease_token,
                    generation=run.generation,
                    status=WhaleMCPRun.STATUS_CANCELLED,
                )
            run.refresh_from_db()
        except Exception as exc:
            WhaleSessionCoordinator.finish_run(
                request_id=run.pk,
                lease_token=run.lease_token,
                generation=run.generation,
                status=WhaleMCPRun.STATUS_NEEDS_WEB
                if isinstance(exc, SessionWebRequired)
                else WhaleMCPRun.STATUS_FAILED,
                error_code=type(exc).__name__[:64],
            )
            raise

    if created and run.status == WhaleMCPRun.STATUS_QUEUED:
        enqueuer = enqueue_fn or enqueue_run_on_scheduler
        try:
            enqueuer(str(run.pk))
        except Exception as exc:
            # Durable DB record remains queued for whale_mcp_dispatch recovery.
            logger.warning(
                "Whale MCP immediate enqueue failed (dispatcher will retry): request_id=%s error_type=%s",
                run.pk,
                type(exc).__name__,
            )

    if wait_seconds > 0 and run.status in WhaleMCPRun.ACTIVE_STATUSES:
        _wait_for_run_terminal(run.pk, min(wait_seconds, MAX_WAIT_SECONDS))
        run.refresh_from_db()

    if run.status not in WhaleMCPRun.ACTIVE_STATUSES:
        try:
            raw_records = list(aidev.iter_chat_session_contents(run.session_code, username=actor.username))
            turns, warnings = project_session_turns(
                raw_records,
                tenant_id=actor.tenant_id,
                username=actor.username,
                session_code=run.session_code,
                bk_biz_id=run.bk_biz_id,
                turn_id_filter=run.turn_id,
                limit=1,
                artifact_access_checker=_artifact_access_checker(actor, run.bk_biz_id),
            )
            return build_run_result(
                run=run,
                session_code=run.session_code,
                bk_biz_id=run.bk_biz_id,
                turns=turns,
                warnings=warnings,
                session_name=clean_title if new_session else "",
            )
        except Exception as exc:
            logger.warning(
                "Whale MCP short-wait readback failed: request_id=%s error_type=%s", run.pk, type(exc).__name__
            )
            return build_run_result(
                run=run,
                session_code=run.session_code,
                bk_biz_id=run.bk_biz_id,
                warnings=["本轮已结束，但结果回读暂不可用，请调用 whale_get_session 重读。"],
            )

    return build_run_result(
        run=run,
        session_code=run.session_code,
        bk_biz_id=run.bk_biz_id,
        session_name=clean_title if new_session else "",
    )


def cancel_whale_run(
    actor: WhaleActor,
    *,
    request_id: str,
    session_code: str = "",
) -> dict[str, Any]:
    """Precisely cancel one owned MCP run after verifying business access."""
    try:
        uid = uuid.UUID(str(request_id))
    except (ValueError, TypeError) as exc:
        raise NotFound("找不到指定的运行记录") from exc

    run = WhaleMCPRun.objects.filter(pk=uid, tenant_id=actor.tenant_id, username=actor.username).first()
    if run is None:
        raise NotFound("找不到指定的运行记录")
    if session_code and run.session_code != session_code:
        raise NotFound("该运行记录不属于指定会话")

    authorize_business_id(actor, run.bk_biz_id)
    result = WhaleSessionCoordinator.cancel_run_by_id(
        tenant_id=actor.tenant_id,
        username=actor.username,
        request_id=run.pk,
        session_code=session_code,
    )
    return {"schema_version": SCHEMA_VERSION, **result}

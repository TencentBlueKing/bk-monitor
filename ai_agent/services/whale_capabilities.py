"""Declarative AI Whale high-priority capability wiring for BlueKing Monitor."""

from __future__ import annotations

from copy import deepcopy
import logging
import re
from typing import Any
from collections.abc import Mapping, Sequence
from urllib.parse import urlencode

from blueapps.utils.request_provider import get_local_request
from django.conf import settings
from django.core.cache import cache
from rest_framework.exceptions import NotFound

from ai_agent.services.agui import ChatRun, cache_mutex, set_chat_cache
from ai_agent.services.agui_history import (
    EVIDENCE_SCOPES_KEY,
    history_list,
    record_has_tool_calls,
)
from ai_agent.services.generative_ui import (
    GENERATIVE_UI_EXTRA_KEY,
    GenerativeUIPublicationStore,
    normalize_bk_biz_id,
)

logger = logging.getLogger("ai_whale")

WHALE_CAPABILITIES: tuple[str, ...] = (
    "session_fork",
    "session_steer",
    "session_attach",
    "session_share",
)

_ATTACHMENT_STORE = None
_STEER_MAILBOX = None
_SESSION_PREF_STORE = None
_SHARE_SNAPSHOT_STORE = None
_INTERRUPT_STORE = None
_STREAM_HUB = None
_FLOW_BINDING_STORE = None


def _current_request():
    try:
        from bkmonitor.utils.request import get_request

        req = get_request(peaceful=True)
        if req is not None:
            return req
    except Exception:
        pass
    try:
        return get_local_request()
    except Exception:
        return None


def current_request_tenant_id() -> str:
    request = _current_request()
    tenant_id = getattr(getattr(request, "user", None), "tenant_id", "") if request is not None else ""
    return str(tenant_id or "")


def current_request_ticket() -> str:
    request = _current_request()
    if request is None:
        return ""
    ticket_key = getattr(settings, "BKAUTH_BACKEND_TYPE", "bk_ticket")
    cookies = getattr(request, "COOKIES", {}) or {}
    meta = getattr(request, "META", {}) or {}
    return str(cookies.get(ticket_key) or meta.get("HTTP_AIDEV_TICKET") or "")


def get_attachment_store():
    """Return a multi-pod session attachment store backed by Monitor's shared Django cache."""
    global _ATTACHMENT_STORE
    if _ATTACHMENT_STORE is None:
        from hermes_core.whale import KeyValueAttachmentStore

        _ATTACHMENT_STORE = KeyValueAttachmentStore(
            getter=lambda key: cache.get(key),
            setter=lambda key, value, ttl: cache.set(key, value, timeout=ttl),
            deleter=lambda key: cache.delete(key),
            prefix="ai_agent:whale:att",
            mutex=cache_mutex,
        )
    return _ATTACHMENT_STORE


def get_steer_mailbox():
    """Return a multi-pod atomic steering mailbox coordinated via Monitor's ``cache_mutex``."""
    global _STEER_MAILBOX
    if _STEER_MAILBOX is None:
        from hermes_core.whale import AtomicKeyValueSteerBackend, SteerMailbox

        _STEER_MAILBOX = SteerMailbox(
            AtomicKeyValueSteerBackend(
                getter=lambda key: cache.get(key),
                setter=lambda key, value, ttl: cache.set(key, value, timeout=ttl),
                deleter=lambda key: cache.delete(key),
                mutex=cache_mutex,
            )
        )
    return _STEER_MAILBOX


def attachment_scope_key(*, username: str, session_code: str, bk_biz_id=None, tenant_id: str | None = None) -> str:
    from hermes_core.whale import build_attachment_scope_key

    _ = bk_biz_id  # Multipart upload FormData may omit bk_biz_id; session_code + user + tenant uniquely scopes session.
    effective_tenant = current_request_tenant_id() if tenant_id is None else str(tenant_id or "")
    return build_attachment_scope_key(
        tenant_id=effective_tenant,
        username=username,
        session_code=session_code,
    )


def steer_scope_key(*, username: str, session_code: str, tenant_id: str | None = None) -> str:
    from hermes_core.whale import build_steer_scope_key

    effective_tenant = current_request_tenant_id() if tenant_id is None else str(tenant_id or "")
    return build_steer_scope_key(
        tenant_id=effective_tenant,
        username=username,
        session_code=session_code,
        prefix="ai_agent:whale:steer",
    )


def get_session_pref_store():
    """Return a multi-pod session model/effort preference overlay backed by Monitor's shared cache."""
    global _SESSION_PREF_STORE
    if _SESSION_PREF_STORE is None:
        from hermes_core.whale import SessionModelPreferenceStore

        _SESSION_PREF_STORE = SessionModelPreferenceStore(
            getter=lambda key: cache.get(key),
            setter=lambda key, value, ttl: cache.set(key, value, timeout=ttl),
            deleter=lambda key: cache.delete(key),
        )
    return _SESSION_PREF_STORE


def session_pref_scope_key(*, username: str, session_code: str, tenant_id: str | None = None) -> str:
    from hermes_core.whale import build_session_pref_scope_key

    effective_tenant = current_request_tenant_id() if tenant_id is None else str(tenant_id or "")
    return build_session_pref_scope_key(
        tenant_id=effective_tenant,
        username=username,
        session_code=session_code,
        prefix="ai_agent:whale:sess_pref",
    )


def get_share_snapshot_store():
    """Return a blind-indexed share snapshot store backed by Monitor's shared Django cache."""
    global _SHARE_SNAPSHOT_STORE
    if _SHARE_SNAPSHOT_STORE is None:
        from hermes_core.whale import ShareSnapshotStore

        _SHARE_SNAPSHOT_STORE = ShareSnapshotStore(
            getter=lambda key: cache.get(key),
            setter=lambda key, value, ttl: cache.set(key, value, timeout=ttl),
            deleter=lambda key: cache.delete(key),
            prefix="ai_agent:whale:share",
            mutex=cache_mutex,
        )
    return _SHARE_SNAPSHOT_STORE


def get_interrupt_store():
    """Return a multi-pod atomic HITL interrupt store backed by Monitor's shared cache."""
    global _INTERRUPT_STORE
    if _INTERRUPT_STORE is None:
        from hermes_core.whale import AtomicKeyValueSteerBackend, InterruptStateStore

        _INTERRUPT_STORE = InterruptStateStore(
            AtomicKeyValueSteerBackend(
                getter=lambda key: cache.get(key),
                setter=lambda key, value, ttl: set_chat_cache(key, value, ttl),
                deleter=lambda key: cache.delete(key),
                mutex=cache_mutex,
            )
        )
    return _INTERRUPT_STORE


def delete_interrupt_record(store, scope_key: str, interrupt_id: str) -> None:
    """Remove an unconfirmed interrupt entry so unpersisted writes leave no phantom cache state."""

    def _remove(state: dict[str, Any] | None) -> tuple[dict[str, Any] | None, None]:
        if not isinstance(state, dict):
            return state, None
        records = dict(state.get("records") or {})
        records.pop(interrupt_id, None)
        continuations = dict(state.get("continuations") or {})
        continuations.pop(interrupt_id, None)
        if not records and not continuations:
            return None, None
        updated = dict(state)
        updated["records"] = records
        if continuations:
            updated["continuations"] = continuations
        else:
            updated.pop("continuations", None)
        if updated.get("latest_interrupt_id") == interrupt_id:
            updated["latest_interrupt_id"] = next(reversed(records), "")
        return updated, None

    store.backend.mutate(scope_key, _remove, ttl_seconds=store.ttl_seconds)


def interrupt_scope_key(*, username: str, session_code: str, tenant_id: str | None = None) -> str:
    from hermes_core.whale import build_interrupt_scope_key

    effective_tenant = current_request_tenant_id() if tenant_id is None else str(tenant_id or "")
    return build_interrupt_scope_key(
        tenant_id=effective_tenant,
        username=username,
        session_code=session_code,
        prefix="ai_agent:whale:hitl",
    )


def get_stream_hub():
    """Return a multi-pod background stream hub for ``stream_mode=attach``."""
    global _STREAM_HUB
    if _STREAM_HUB is None:
        from hermes_core.whale import AtomicKeyValueStreamBackend, WhaleStreamHub

        _STREAM_HUB = WhaleStreamHub(
            AtomicKeyValueStreamBackend(
                getter=lambda key: cache.get(key),
                setter=lambda key, value, ttl: cache.set(key, value, timeout=ttl),
                deleter=lambda key: cache.delete(key),
                mutex=cache_mutex,
            )
        )
    return _STREAM_HUB


def stream_scope_key(*, username: str, session_code: str, tenant_id: str | None = None) -> str:
    from hermes_core.whale import build_stream_scope_key

    effective_tenant = current_request_tenant_id() if tenant_id is None else str(tenant_id or "")
    return build_stream_scope_key(
        tenant_id=effective_tenant,
        username=username,
        session_code=session_code,
        prefix="ai_agent:whale:stream",
    )


def get_flow_binding_store():
    """Return a multi-pod flow task ownership binding store."""
    global _FLOW_BINDING_STORE
    if _FLOW_BINDING_STORE is None:
        from hermes_core.whale import FlowTaskBindingStore

        _FLOW_BINDING_STORE = FlowTaskBindingStore(
            getter=lambda key: cache.get(key),
            setter=lambda key, value, ttl: cache.set(key, value, timeout=ttl),
            deleter=lambda key: cache.delete(key),
            prefix="ai_agent:whale:flow",
            mutex=cache_mutex,
        )
    return _FLOW_BINDING_STORE


def is_monitor_session_streaming(session_code: str, username: str, tenant_id: str | None = None) -> bool:
    """Return True only when an active background stream producer is running for this session."""
    if not session_code or not username:
        return False
    try:
        return get_stream_hub().is_running(
            stream_scope_key(username=username, session_code=session_code, tenant_id=tenant_id)
        )
    except Exception:
        return False


def cleanup_deleted_monitor_sessions(
    session_codes: Sequence[str],
    username: str,
    *,
    tenant_id: str | None = None,
) -> None:
    """Clean local preferences, attachments, interrupts, shares, flow bindings, and stream buffers after deletion."""
    effective_tenant = current_request_tenant_id() if tenant_id is None else str(tenant_id or "")
    for raw_code in session_codes:
        code = str(raw_code or "").strip()
        if not code:
            continue
        for cleanup_fn in (
            lambda c=code: get_session_pref_store().delete(
                session_pref_scope_key(username=username, session_code=c, tenant_id=effective_tenant)
            ),
            lambda c=code: get_attachment_store().clear_scope(
                scope_key=attachment_scope_key(username=username, session_code=c, tenant_id=effective_tenant)
            ),
            lambda c=code: get_interrupt_store().clear_scope(
                interrupt_scope_key(username=username, session_code=c, tenant_id=effective_tenant)
            ),
            lambda c=code: get_share_snapshot_store().revoke_session_shares(
                tenant_id=effective_tenant,
                session_code=c,
            ),
            lambda c=code: get_flow_binding_store().revoke_session_tasks(
                tenant_id=effective_tenant,
                session_code=c,
            ),
            lambda c=code: get_stream_hub().clear_scope(
                stream_scope_key(username=username, session_code=c, tenant_id=effective_tenant)
            ),
        ):
            try:
                cleanup_fn()
            except Exception as exc:
                logger.warning("Monitor post-delete cleanup partial warning: %s", type(exc).__name__)


def build_monitor_file_download_url(session_code: str, path: str, bk_biz_id=None) -> str:
    query: dict[str, Any] = {"path": path}
    biz = normalize_bk_biz_id(bk_biz_id)
    if biz is not None:
        query["bk_biz_id"] = biz
    return f"/ai_whale/chat/session/{session_code}/pv_files/content/?{urlencode(query)}"


def extract_plain_text(content: Any) -> str:
    """Extract human text safely whether ``content`` is ``str`` or multimodal ``list[dict]``."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if not isinstance(item, Mapping):
                continue
            if str(item.get("type") or "") in {"text", "input_text"}:
                text = item.get("text") if "text" in item else item.get("content")
                if isinstance(text, str) and text:
                    parts.append(text)
        return "\n".join(parts)
    return ""


def configured_direct_default_model() -> str:
    """Return the configured direct default LLM code when direct API key is enabled."""
    direct_key = str(getattr(settings, "AI_AGENT_HERMES_LLM_API_KEY", "") or "").strip()
    if not direct_key:
        return ""
    return str(getattr(settings, "AI_AGENT_HERMES_LLM_MODEL", "") or "").strip()


def direct_model_specs():
    from hermes_core.whale import DirectModelSpec, parse_direct_model_codes

    model_code = configured_direct_default_model()
    if not model_code:
        return ()
    default_effort = str(getattr(settings, "AI_AGENT_HERMES_LLM_REASONING_EFFORT", "") or "").strip() or None
    codes = parse_direct_model_codes(
        getattr(settings, "AI_AGENT_HERMES_LLM_DIRECT_MODELS", ""),
        direct_default_model=model_code,
        direct_provider=str(getattr(settings, "AI_AGENT_HERMES_LLM_PROVIDER", "") or ""),
    )
    return tuple(
        DirectModelSpec(
            llm_code=code,
            llm_name=code,
            support_vision=True,
            reasoning_options=("none", "low", "medium", "high"),
            default_reasoning_effort=default_effort,
        )
        for code in (codes or (model_code,))
    )


def list_monitor_llms(
    interface,
    *,
    username: str,
    llm_type: str = "",
    fuzzy: str = "",
    supports: str = "",
) -> list[dict[str, Any]]:
    from hermes_core.whale import list_available_llms

    direct_specs = direct_model_specs()
    fallback_model = configured_direct_default_model()
    if not fallback_model and not direct_specs:
        target_agent = str(getattr(settings, "AIDEV_AGENT_APP_CODE", "") or "").strip()
        if target_agent and hasattr(interface, "get_agent_info"):
            try:
                info = interface.get_agent_info(target_agent)
                data = info.get("data") if isinstance(info, Mapping) else {}
                prompt_setting = data.get("prompt_setting") if isinstance(data, Mapping) else {}
                if isinstance(prompt_setting, Mapping):
                    fallback_model = str(prompt_setting.get("llm_code") or "").strip()
            except Exception:
                fallback_model = ""

    return list_available_llms(
        interface.api_client,
        username=username,
        tenant_id=current_request_tenant_id(),
        llm_type=llm_type,
        fuzzy=fuzzy,
        supports=supports,
        direct_models=direct_specs,
        fallback_model=fallback_model,
        prefer_aidev=True,
    )


_WHALE_CONTEXT_REF_RE = re.compile(r"(#whale-context=)([0-9a-f]{32})(\.[0-9]{1,2})\b")
_BUILTIN_FIELDS = ("message_id", "tool_calls", "tool_call_id", "additional_kwargs", "error", "type", "duration")


def _fork_write_property(row: Mapping[str, Any]) -> dict:
    """平台读历史时将 builtin_property 展开到顶层，更新时却会整体替换 property。"""
    prop = deepcopy(row["property"]) if isinstance(row.get("property"), dict) else {}
    builtin = {key: deepcopy(row[key]) for key in _BUILTIN_FIELDS if key in row}
    if builtin:
        prop["builtin_property"] = {**builtin, **(prop.get("builtin_property") or {})}
    return prop


def _record_assistant_msg_id(row: Mapping[str, Any]) -> str:
    prop = row.get("property") if isinstance(row.get("property"), Mapping) else {}
    builtin = prop.get("builtin_property") if isinstance(prop.get("builtin_property"), Mapping) else {}
    return str(builtin.get("message_id") or row.get("message_id") or row.get("id") or "")


def _turn_bucket_keys_and_final_msg_ids(records: Sequence[Mapping[str, Any]]) -> tuple[list[str], dict[str, str]]:
    """Group copied session records into turns and resolve each turn's final assistant message ID."""
    keys: list[str] = []
    final_msg_ids: dict[str, str] = {}
    fallback_msg_ids: dict[str, str] = {}
    synthetic_idx = 0
    current_synthetic = ""
    for row in records:
        role = str(row.get("role") or "")
        prop = row.get("property") if isinstance(row.get("property"), Mapping) else {}
        tid = str(prop.get("turn_id") or "")
        if tid:
            key = tid
            current_synthetic = ""
        else:
            if role == "user" or not current_synthetic:
                synthetic_idx += 1
                current_synthetic = f"legacy-{synthetic_idx}"
            key = current_synthetic
        keys.append(key)
        if role in {"assistant", "ai"}:
            msg_id = _record_assistant_msg_id(row)
            if msg_id:
                fallback_msg_ids[key] = msg_id
                if not record_has_tool_calls(dict(row)):
                    final_msg_ids[key] = msg_id
    for key, msg_id in fallback_msg_ids.items():
        final_msg_ids.setdefault(key, msg_id)
    return keys, final_msg_ids


def _resolve_fork_turn_boundary_content_id(
    interface,
    *,
    session_code: str,
    norm_cid: int | str,
    username: str,
) -> int | str:
    """Verify source content ownership and align mid-turn tool/assistant IDs to the turn's final record."""
    interface.retrieve_owned_chat_session(session_code, username=username)
    src_records = list(interface.iter_chat_session_contents(session_code, username=username))
    target_str = str(norm_cid)
    hit_idx = next(
        (
            idx
            for idx, row in enumerate(src_records)
            if isinstance(row, Mapping) and row.get("id") is not None and str(row["id"]) == target_str
        ),
        None,
    )
    if hit_idx is None:
        raise NotFound("会话内容不存在或无权访问")

    target_row = src_records[hit_idx]
    role = str(target_row.get("role") or "")
    # AIDEV already advances role="user" to the end of its turn; only multi-row AG-UI
    # assistant/tool items (e.g. group[0] tool_calls row) would otherwise truncate before the card row.
    if role not in {"assistant", "ai", "tool"}:
        return norm_cid

    prop = target_row.get("property") if isinstance(target_row.get("property"), Mapping) else {}
    target_turn_id = str(prop.get("turn_id") or "")
    effective_cid: int | str = norm_cid
    for nxt in src_records[hit_idx + 1 :]:
        if not isinstance(nxt, Mapping):
            break
        nxt_role = str(nxt.get("role") or "")
        if nxt_role in {"user", "info"}:
            break
        nxt_prop = nxt.get("property") if isinstance(nxt.get("property"), Mapping) else {}
        nxt_turn_id = str(nxt_prop.get("turn_id") or "")
        if target_turn_id:
            if nxt_turn_id != target_turn_id:
                break
        elif nxt_turn_id or nxt_role not in {"assistant", "ai", "tool"}:
            break
        if nxt.get("id") is not None:
            raw_id = nxt["id"]
            effective_cid = raw_id if isinstance(raw_id, int) and not isinstance(raw_id, bool) else str(raw_id)
    return effective_cid


def fork_monitor_session(
    interface,
    *,
    session_code: str,
    content_id: Any,
    username: str,
    bk_biz_id=None,
) -> dict[str, Any]:
    """Authorize source session & content_id, fork on AIDEV, and clone card/file bindings."""
    from hermes_core.whale import fork_chat_session, normalize_fork_content_id

    from ai_agent.services.observability_tools import capture_user_context

    cleaned_src = str(session_code or "").strip()
    cleaned_user = str(username or "").strip()
    effective_content_id: Any = content_id
    already_authorized = False
    if cleaned_src and cleaned_user:
        norm_cid = normalize_fork_content_id(content_id)
        effective_content_id = _resolve_fork_turn_boundary_content_id(
            interface,
            session_code=cleaned_src,
            norm_cid=norm_cid,
            username=cleaned_user,
        )
        already_authorized = True

    def authorize_source(src_code: str, check_cid: int | str, actor: str) -> None:
        if already_authorized and src_code == cleaned_src and actor == cleaned_user:
            return
        interface._check_session_content_ids(src_code, [check_cid], actor)

    def on_forked(src_code: str, forked_session: Mapping[str, Any], actor: str) -> None:
        new_code = str(forked_session.get("session_code") or "").strip()
        if not new_code:
            return
        # 1. Clone session-scoped attachments & model/effort preferences
        try:
            store = get_attachment_store()
            store.clone_scope(
                source_scope_key=attachment_scope_key(username=actor, session_code=src_code, bk_biz_id=bk_biz_id),
                target_scope_key=attachment_scope_key(username=actor, session_code=new_code, bk_biz_id=bk_biz_id),
            )
        except Exception as exc:
            logger.warning("Monitor fork attachment clone skipped: %s", type(exc).__name__)

        try:
            get_session_pref_store().clone(
                source_scope_key=session_pref_scope_key(username=actor, session_code=src_code),
                target_scope_key=session_pref_scope_key(username=actor, session_code=new_code),
            )
        except Exception as exc:
            logger.warning("Monitor fork session preference clone skipped: %s", type(exc).__name__)

        # 2. Clone Generative UI publication bindings & rewrite evidence scopes across copied records
        try:
            copied_records = [
                row for row in interface.iter_chat_session_contents(new_code, username=actor) if isinstance(row, dict)
            ]
        except Exception as exc:
            logger.warning("Monitor fork unable to inspect copied records: %s", type(exc).__name__)
            return

        if not copied_records:
            return

        captured_ctx = capture_user_context()
        effective_tenant = (
            captured_ctx.tenant_id
            if captured_ctx is not None and captured_ctx.username == actor and captured_ctx.tenant_id
            else current_request_tenant_id()
        )
        biz = normalize_bk_biz_id(bk_biz_id)
        turn_keys, turn_final_msg_ids = _turn_bucket_keys_and_final_msg_ids(copied_records)
        # Map source publication_id -> (cloned_ref, bound_turn_id, bound_assistant_msg_id)
        cloned_map: dict[str, tuple[dict[str, Any], str, str]] = {}

        def _load_owned_source_pub(pub_id: str) -> dict[str, Any] | None:
            src_pub = GenerativeUIPublicationStore._load_record(pub_id)
            if not isinstance(src_pub, dict) or str(src_pub.get("session_code") or "") != src_code:
                aliased = GenerativeUIPublicationStore.resolve_fork_alias(
                    session_code=src_code,
                    username=actor,
                    publication_id=pub_id,
                )
                if aliased:
                    src_pub = GenerativeUIPublicationStore._load_record(aliased)
            if (
                not isinstance(src_pub, dict)
                or src_pub.get("status") != "bound"
                or str(src_pub.get("session_code") or "") != src_code
                or str(src_pub.get("username") or "") != actor
            ):
                return None
            return src_pub

        def _ensure_cloned(
            pub_id: str, *, default_turn_id: str, default_msg_id: str
        ) -> tuple[dict[str, Any], str, str] | None:
            if pub_id in cloned_map:
                return cloned_map[pub_id]
            src_pub = _load_owned_source_pub(pub_id)
            if src_pub is None:
                return None
            cloned_biz = src_pub.get("bk_biz_id") if src_pub.get("bk_biz_id") is not None else biz
            bound_turn_id = default_turn_id or str(src_pub.get("turn_id") or "")
            bound_msg_id = default_msg_id or str(src_pub.get("assistant_message_id") or "")
            cloned_ref = GenerativeUIPublicationStore.save(
                session_code=new_code,
                username=actor,
                bk_biz_id=cloned_biz,
                require_biz_id=cloned_biz is not None,
                tenant_id=str(src_pub.get("tenant_id") or effective_tenant),
                turn_id=bound_turn_id,
                assistant_message_id=bound_msg_id,
                sequence=int(src_pub.get("sequence") or 0),
                card_type=str(src_pub.get("card_type") or ""),
                block_id=str(src_pub.get("block_id") or ""),
                title=str(src_pub.get("title") or ""),
                spec=deepcopy(src_pub.get("spec") or {}),
                query_context=deepcopy(src_pub.get("query_context") or {}),
                fallback_text=str(src_pub.get("fallback_text") or ""),
                source_alert_id=str(src_pub.get("source_alert_id") or ""),
            )
            GenerativeUIPublicationStore.register_fork_alias(
                session_code=new_code,
                username=actor,
                source_publication_id=pub_id,
                cloned_publication_id=cloned_ref["publication_id"],
            )
            entry = (cloned_ref, bound_turn_id, bound_msg_id)
            cloned_map[pub_id] = entry
            return entry

        # Pass 1: clone every unique bound source publication referenced by assistant messages
        for row, t_key in zip(copied_records, turn_keys, strict=True):
            if row.get("role") not in {"assistant", "ai"}:
                continue
            prop = row.get("property") if isinstance(row.get("property"), dict) else None
            extra = prop.get("extra") if isinstance(prop, dict) and isinstance(prop.get("extra"), dict) else None
            if not extra:
                continue
            turn_id = str(prop.get("turn_id") or "")
            target_msg_id = turn_final_msg_ids.get(t_key) or _record_assistant_msg_id(row)
            refs = history_list(extra.get(GENERATIVE_UI_EXTRA_KEY)) if GENERATIVE_UI_EXTRA_KEY in extra else None
            for item in refs or ():
                pub_id = item.get("publication_id") if isinstance(item, dict) else item
                if isinstance(pub_id, str) and pub_id:
                    _ensure_cloned(pub_id, default_turn_id=turn_id, default_msg_id=target_msg_id)
            scopes = history_list(extra.get(EVIDENCE_SCOPES_KEY)) if EVIDENCE_SCOPES_KEY in extra else None
            for scope in scopes or ():
                if isinstance(scope, dict) and isinstance(scope.get("publication_id"), str) and scope["publication_id"]:
                    _ensure_cloned(
                        scope["publication_id"],
                        default_turn_id=str(scope.get("turn_id") or turn_id),
                        default_msg_id=str(scope.get("assistant_message_id") or target_msg_id),
                    )

        if not cloned_map:
            return

        # Pass 2: rewrite publication references, evidence_scopes, and #whale-context anchors across all copied rows
        updates: list[dict[str, Any]] = []
        for row in copied_records:
            if row.get("id") is None:
                continue
            role = row.get("role")
            if role == "user":
                raw_content = row.get("content")
                if isinstance(raw_content, str) and "#whale-context=" in raw_content:
                    new_content = _WHALE_CONTEXT_REF_RE.sub(
                        lambda m: (
                            f"{m.group(1)}{cloned_map[m.group(2)][0]['publication_id']}{m.group(3)}"
                            if m.group(2) in cloned_map
                            else m.group(0)
                        ),
                        raw_content,
                    )
                    if new_content != raw_content:
                        updates.append(
                            {
                                "id": row["id"],
                                "role": role,
                                "content": new_content,
                                "property": _fork_write_property(row),
                                **({"status": row["status"]} if row.get("status") else {}),
                            }
                        )
                continue

            if role not in {"assistant", "ai"}:
                continue
            prop = row.get("property") if isinstance(row.get("property"), dict) else None
            extra = prop.get("extra") if isinstance(prop, dict) and isinstance(prop.get("extra"), dict) else None
            if not extra:
                continue

            updated_extra = dict(extra)
            changed = False

            if GENERATIVE_UI_EXTRA_KEY in extra:
                refs = history_list(extra.get(GENERATIVE_UI_EXTRA_KEY))
                if refs:
                    new_refs: list[Any] = []
                    refs_changed = False
                    for item in refs:
                        pub_id = item.get("publication_id") if isinstance(item, dict) else item
                        if isinstance(pub_id, str) and pub_id in cloned_map:
                            new_pid = cloned_map[pub_id][0]["publication_id"]
                            new_refs.append({**item, "publication_id": new_pid} if isinstance(item, dict) else new_pid)
                            refs_changed = True
                        else:
                            new_refs.append(item)
                    if refs_changed:
                        updated_extra[GENERATIVE_UI_EXTRA_KEY] = new_refs
                        changed = True

            if EVIDENCE_SCOPES_KEY in extra:
                scopes = history_list(extra.get(EVIDENCE_SCOPES_KEY))
                if scopes:
                    new_scopes: list[Any] = []
                    scopes_changed = False
                    for scope in scopes:
                        if isinstance(scope, dict) and scope.get("publication_id") in cloned_map:
                            cloned_ref, _, bound_msg_id = cloned_map[scope["publication_id"]]
                            rewritten = {**scope, "publication_id": cloned_ref["publication_id"]}
                            if bound_msg_id and rewritten.get("assistant_message_id"):
                                rewritten["assistant_message_id"] = bound_msg_id
                            new_scopes.append(rewritten)
                            scopes_changed = True
                        else:
                            new_scopes.append(scope)
                    if scopes_changed:
                        updated_extra[EVIDENCE_SCOPES_KEY] = new_scopes
                        changed = True

            if changed:
                updated_prop = {**_fork_write_property(row), "extra": updated_extra}
                updates.append(
                    {
                        "id": row["id"],
                        "role": role,
                        "content": row.get("content", ""),
                        "property": updated_prop,
                        **({"status": row["status"]} if row.get("status") else {}),
                    }
                )
        if updates:
            interface.update_verified_session_contents(
                new_code,
                updates,
                username=actor,
                verified_records=copied_records,
            )

    return fork_chat_session(
        interface.api_client,
        session_code=session_code,
        content_id=effective_content_id,
        username=username,
        tenant_id=current_request_tenant_id(),
        bk_ticket=current_request_ticket(),
        authorize_source=authorize_source,
        on_forked=on_forked,
    )


def _convert_structured_tools_to_hermes(structured_tools: Sequence[Any]) -> list[Any]:
    import re
    from hermes_core import HermesTool

    invalid_re = re.compile(r"[^A-Za-z0-9_-]")
    used: set[str] = set()
    out: list[Any] = []
    for st in structured_tools:
        raw_name = str(getattr(st, "name", "") or "tool")
        candidate = invalid_re.sub("_", raw_name)
        if not re.match(r"^[A-Za-z_]", candidate):
            candidate = f"t_{candidate}"
        candidate = candidate[:120]
        base, seq = candidate, 1
        while candidate in used:
            seq += 1
            candidate = f"{base}_{seq}"
        used.add(candidate)

        args_schema = getattr(st, "args_schema", None)
        if isinstance(args_schema, dict):
            schema = args_schema
        elif hasattr(args_schema, "model_json_schema"):
            schema = args_schema.model_json_schema()
        elif hasattr(args_schema, "schema"):
            schema = args_schema.schema()
        else:
            schema = {"type": "object", "properties": {}}

        sync_fn = getattr(st, "func", None)
        async_fn = getattr(st, "coroutine", None)
        if sync_fn is not None:

            def _sh(_fn=sync_fn, **kw):
                return _fn(**kw)

            handler = _sh
        elif async_fn is not None:

            async def _ah(_afn=async_fn, **kw):
                return await _afn(**kw)

            handler = _ah
        else:

            def _rh(_st=st, **kw):
                return _st.run(kw)

            handler = _rh

        out.append(
            HermesTool(
                name=candidate,
                description=str(getattr(st, "description", "") or candidate),
                parameters=schema,
                handler=handler,
            )
        )
    return out


def prepare_monitor_doc_schema_runtime(
    interface,
    *,
    agent_code: str,
    username: str,
    session_records: Sequence[Mapping[str, Any]],
    host_tools: Sequence[Any],
    pinned_tool_names: Sequence[str] = (),
) -> tuple[Any, list[Any], str]:
    """Resolve ``property.docSchema`` into narrowed tools, knowledge query tool, and skill guidance."""
    from hermes_core import HermesTool
    from hermes_core.whale import (
        build_scoped_knowledge_tool,
        build_turn_resource_guidance,
        extract_turn_resource_selection,
        fetch_selected_skill_markdowns,
        filter_hermes_tools,
        narrow_agent_resources,
    )

    selection = extract_turn_resource_selection(session_records)
    has_non_file_selection = bool(
        selection.tool_codes or selection.mcp_codes or selection.knowledgebase_ids or selection.skill_codes
    )
    if not has_non_file_selection:
        return selection, list(host_tools), ""

    raw_info_resp = interface.api_client.api.retrieve_agent_config(path_params={"agent_code": agent_code})
    raw_info = (
        raw_info_resp.get("data")
        if isinstance(raw_info_resp, Mapping) and isinstance(raw_info_resp.get("data"), Mapping)
        else (raw_info_resp if isinstance(raw_info_resp, Mapping) else {})
    )
    related_skills = raw_info.get("related_skills") if isinstance(raw_info.get("related_skills"), list) else ()
    configured_tools = raw_info.get("related_tools") if isinstance(raw_info.get("related_tools"), list) else ()
    mcp_cfg_root = raw_info.get("mcp_server_config") if isinstance(raw_info.get("mcp_server_config"), Mapping) else {}
    configured_mcps = mcp_cfg_root.get("mcpServers") if isinstance(mcp_cfg_root.get("mcpServers"), Mapping) else {}
    kb_settings = (
        raw_info.get("knowledgebase_settings") if isinstance(raw_info.get("knowledgebase_settings"), Mapping) else {}
    )
    configured_kbs = kb_settings.get("knowledgebases") if isinstance(kb_settings.get("knowledgebases"), list) else ()

    host_names = [tool.name for tool in host_tools]
    # Also recognize registered read-only Monitor Unified MCP sub-tools when inline execute_tool is mounted.
    unified_subtools: set[str] = set()
    if "execute_tool" in host_names and selection.tool_codes:
        try:
            from ai_agent.services.observability_tools import READ_CAPABILITIES
            from kernel_api.unified_mcp.registry import get_tool_registry

            registry = get_tool_registry()
            for code in selection.tool_codes:
                tdef = registry.get(code)
                if tdef is not None and getattr(tdef, "capability", None) in READ_CAPABILITIES:
                    unified_subtools.add(code)
        except Exception:
            unified_subtools = set()

    narrowed = narrow_agent_resources(
        selection,
        configured_tool_codes=configured_tools,
        configured_mcp_config=configured_mcps,
        configured_knowledgebase_ids=configured_kbs,
        configured_skills=related_skills,
        available_host_tools=[*host_names, *sorted(unified_subtools)],
    )

    effective_pinned = list(pinned_tool_names)
    if unified_subtools:
        from ai_agent.services.observability_tools import INLINE_OBSERVABILITY_TOOL_NAMES

        effective_pinned.extend(INLINE_OBSERVABILITY_TOOL_NAMES)

    filtered_host_tools = filter_hermes_tools(
        list(host_tools),
        allowed_names=narrowed.host_tool_allowlist,
        pinned_names=effective_pinned,
    )
    if unified_subtools:
        allowed_subtools = frozenset(unified_subtools)
        wrapped_host_tools: list[Any] = []
        for tool in filtered_host_tools:
            if tool.name == "execute_tool":
                orig_handler = tool.handler

                def _scoped_execute(*, _orig=orig_handler, _allowed=allowed_subtools, **kw):
                    tname = str(kw.get("tool_name") or "").strip()
                    if tname not in _allowed:
                        return {
                            "isError": True,
                            "error": "tool_not_selected_in_turn",
                            "tool_name": tname,
                            "message": f"本轮用户仅授权使用指定工具: {', '.join(sorted(_allowed))}",
                        }
                    return _orig(**kw)

                wrapped_host_tools.append(
                    HermesTool(
                        name=tool.name,
                        description=tool.description,
                        parameters=tool.parameters,
                        handler=_scoped_execute,
                    )
                )
            else:
                wrapped_host_tools.append(tool)
        filtered_host_tools = wrapped_host_tools

    platform_structured: list[Any] = []
    if selection.has_tool_or_mcp_filter:
        for tool_code in narrowed.tool_codes:
            platform_structured.append(interface.api_client.construct_tool(tool_code))
        if narrowed.mcp_server_config:
            from aidev_agent.packages.langchain.tools.base import make_mcp_tools

            from ai_agent.core.custom_config_manager import CustomConfigManager

            mcp_runtime_cfg = dict(narrowed.mcp_server_config)
            try:
                cfg_mgr = CustomConfigManager.for_request(load_platform_tools=True)
                full_cfg = cfg_mgr.get_config(agent_code, interface.api_client)
                if full_cfg.mcp_server_config:
                    mcp_runtime_cfg = {
                        code: full_cfg.mcp_server_config[code]
                        for code in narrowed.mcp_server_config
                        if code in full_cfg.mcp_server_config
                    } or mcp_runtime_cfg
            except Exception as exc:
                logger.warning("Monitor docSchema MCP auth build fallback: %s", type(exc).__name__)
            platform_structured.extend(make_mcp_tools(mcp_runtime_cfg))
    platform_hermes_tools = _convert_structured_tools_to_hermes(platform_structured)

    kb_tool = None
    if selection.has_knowledge_filter and narrowed.knowledgebase_ids:
        kb_tool = build_scoped_knowledge_tool(
            interface.api_client.knowledge_query,
            knowledgebase_ids=narrowed.knowledgebase_ids,
        )

    skill_mds = fetch_selected_skill_markdowns(
        interface.api_client,
        narrowed.selected_skills,
        username=username,
        tenant_id=current_request_tenant_id(),
    )
    guidance_parts = []
    base_guidance = build_turn_resource_guidance(selection, skill_markdowns=skill_mds)
    if base_guidance:
        guidance_parts.append(base_guidance)
    if unified_subtools:
        guidance_parts.append(
            "## 本轮指定监控工具约束\n"
            f"- 用户在本轮显式指定了监控工具 `{', '.join(sorted(unified_subtools))}`，调用 `execute_tool` 时仅允许执行上述工具。"
        )
    guidance = "\n\n".join(guidance_parts)

    combined_tools = [*filtered_host_tools, *platform_hermes_tools]
    if kb_tool is not None:
        combined_tools.append(kb_tool)
    return selection, combined_tools, guidance


def batch_delete_monitor_sessions(
    interface,
    *,
    session_codes: Any,
    username: str,
) -> int:
    """Validate strict user ownership and active-run locks before deleting sessions in batch."""
    from hermes_core.whale import batch_delete_chat_sessions

    from ai_agent.services.agui import ChatRun

    tenant_id = current_request_tenant_id()

    def _authorize(code: str, actor: str) -> None:
        interface.retrieve_owned_chat_session(code, username=actor)

    def _is_active(code: str) -> bool:
        return ChatRun.is_active(code, username) or is_monitor_session_streaming(code, username, tenant_id=tenant_id)

    return batch_delete_chat_sessions(
        interface.api_client,
        session_codes=session_codes,
        username=username,
        tenant_id=tenant_id,
        bk_ticket=current_request_ticket(),
        authorize_session=_authorize,
        is_session_active=_is_active,
        on_deleted=lambda codes, actor: cleanup_deleted_monitor_sessions(codes, actor, tenant_id=tenant_id),
    )


def _resolve_monitor_share_page_base() -> str:
    configured = str(
        getattr(settings, "AI_WHALE_SHARE_PAGE_URL", "") or getattr(settings, "BK_MONITOR_HOST", "") or ""
    ).strip()
    if configured:
        return configured if configured.endswith("/") else f"{configured}/"
    req = _current_request()
    if req is not None:
        try:
            site_url = str(getattr(settings, "SITE_URL", "/") or "/")
            return req.build_absolute_uri(site_url)
        except Exception:
            pass
    return "/"


def build_monitor_shared_file_url(share_token: str, path: str) -> str:
    return f"/ai_whale/chat/share/{share_token}/pv_files/content/?{urlencode({'path': path})}"


def create_monitor_session_share(
    interface,
    *,
    session_code: str,
    content_ids: Any,
    username: str,
    expired_at: int | None = None,
) -> dict[str, Any]:
    """Create a user-scoped Monitor session share snapshot."""
    from hermes_core.whale import create_session_share

    tenant_id = current_request_tenant_id()
    source_records: list[dict[str, Any]] = []

    def _authorize_owner(code: str, norm_ids: list[int | str], actor: str) -> None:
        nonlocal source_records
        from hermes_core.whale import WhaleSharePermissionError

        from ai_agent.services.agui_api import denied_agui_turn_buckets, has_workspace_evidence_markers

        session_resp = interface.retrieve_owned_chat_session(code, username=actor)
        source_records = [
            row for row in interface.iter_chat_session_contents(code, username=actor) if isinstance(row, dict)
        ]
        by_id = {str(r["id"]): idx for idx, r in enumerate(source_records) if r.get("id") is not None}
        if any(str(cid) not in by_id for cid in norm_ids):
            raise NotFound("会话内容不存在或无权分享")

        req = _current_request()
        biz_id = getattr(req, "biz_id", None) if req is not None else None
        if biz_id is None and isinstance(session_resp, dict):
            biz_id = (session_resp.get("data") or {}).get("bk_biz_id")
        buckets, denied_buckets = denied_agui_turn_buckets(
            source_records,
            session_code=code,
            username=actor,
            bk_biz_id=biz_id,
            session=session_resp if isinstance(session_resp, dict) else None,
            require_full_agui=True,
        )
        if denied_buckets:
            bucket_rows: dict[str, list[dict[str, Any]]] = {}
            for row, b_id in zip(source_records, buckets):
                if b_id:
                    bucket_rows.setdefault(b_id, []).append(row)
            for cid in norm_ids:
                idx = by_id[str(cid)]
                row = source_records[idx]
                b_id = buckets[idx]
                if b_id in denied_buckets and (
                    row.get("role") != "user" or has_workspace_evidence_markers(bucket_rows.get(b_id, ()))
                ):
                    raise WhaleSharePermissionError("所选会话内容包含已撤回或无权访问的证据，无法创建分享")

    return create_session_share(
        interface.api_client,
        snapshot_store=get_share_snapshot_store(),
        session_code=session_code,
        content_ids=content_ids,
        username=username,
        tenant_id=tenant_id,
        bk_ticket=current_request_ticket(),
        expired_at=expired_at,
        share_page_url=_resolve_monitor_share_page_base(),
        attachment_store=get_attachment_store(),
        owner_scope_key=attachment_scope_key(
            username=username,
            session_code=session_code,
            tenant_id=tenant_id,
        ),
        source_contents=source_records,
        authorize_owner=_authorize_owner,
    )


def _transform_monitor_shared_contents(
    raw_contents: list[dict[str, Any]],
    snapshot,
    _viewer_username: str,
) -> list[dict[str, Any]]:
    """Hydrate owner-bound Generative UI cards for the shared snapshot in pure user mode."""
    from ai_agent.services.generative_ui import (
        append_fences_safely,
        format_generative_ui_fence,
        neutralize_generative_ui_fences,
        strip_generative_ui_fences,
    )

    transformed: list[dict[str, Any]] = []

    for row in raw_contents:
        role = str(row.get("role") or "")
        if role not in {"assistant", "ai"}:
            transformed.append(row)
            continue

        raw_text = row.get("content")
        safe_text = neutralize_generative_ui_fences(raw_text) if isinstance(raw_text, str) else raw_text
        prop = row.get("property") if isinstance(row.get("property"), Mapping) else {}
        extra = prop.get("extra") if isinstance(prop.get("extra"), Mapping) else {}
        pubs = history_list(extra.get(GENERATIVE_UI_EXTRA_KEY)) if GENERATIVE_UI_EXTRA_KEY in extra else None

        if not pubs:
            transformed.append({**row, "content": safe_text})
            continue

        visible_fences: list[str] = []
        for item in pubs:
            pub_id = item.get("publication_id") if isinstance(item, Mapping) else item
            if not isinstance(pub_id, str) or not pub_id:
                continue
            stored = GenerativeUIPublicationStore._load_record(pub_id)
            if (
                not isinstance(stored, dict)
                or stored.get("status") != "bound"
                or str(stored.get("session_code") or "") != snapshot.session_code
                or str(stored.get("username") or "") != snapshot.owner_username
                or (
                    snapshot.owner_tenant_id
                    and str(stored.get("tenant_id") or "")
                    and str(stored.get("tenant_id") or "") != snapshot.owner_tenant_id
                )
            ):
                continue
            if not (isinstance(item, Mapping) and item.get("text_only")):
                try:
                    visible_fences.append(format_generative_ui_fence(stored["spec"]))
                except Exception:
                    pass

        if visible_fences:
            base = strip_generative_ui_fences(raw_text) if isinstance(raw_text, str) else ""
            transformed.append({**row, "content": append_fences_safely(base, visible_fences)})
        else:
            transformed.append({**row, "content": safe_text})

    return transformed


def retrieve_monitor_shared_session(
    interface,
    *,
    share_token: str,
    viewer_username: str,
) -> dict[str, Any]:
    from hermes_core.whale import retrieve_shared_session

    return retrieve_shared_session(
        interface.api_client,
        snapshot_store=get_share_snapshot_store(),
        share_token=share_token,
        viewer_username=viewer_username,
        viewer_tenant_id=current_request_tenant_id(),
        bk_ticket=current_request_ticket(),
        authorize_and_transform_contents=_transform_monitor_shared_contents,
        share_content_url_builder=lambda norm_path: build_monitor_shared_file_url(share_token, norm_path),
    )


def get_monitor_shared_attachment(*, share_token: str, path: str, viewer_username: str):
    from hermes_core.whale import get_shared_attachment_content

    return get_shared_attachment_content(
        snapshot_store=get_share_snapshot_store(),
        attachment_store=get_attachment_store(),
        share_token=share_token,
        path=path,
        viewer_username=viewer_username,
        viewer_tenant_id=current_request_tenant_id(),
    )


def resolve_monitor_shared_download(
    *,
    share_token: str,
    path: str,
    viewer_username: str,
    expires_in: int = 600,
) -> dict[str, Any]:
    from hermes_core.whale import resolve_shared_attachment_download

    return resolve_shared_attachment_download(
        snapshot_store=get_share_snapshot_store(),
        attachment_store=get_attachment_store(),
        share_token=share_token,
        path=path,
        viewer_username=viewer_username,
        viewer_tenant_id=current_request_tenant_id(),
        download_url_builder=lambda ref: build_monitor_shared_file_url(share_token, ref.path),
        expires_in=expires_in,
    )


def monitor_chat_group_config(username: str = "") -> dict[str, Any] | None:
    enabled = bool(getattr(settings, "AI_WHALE_CHAT_GROUP_ENABLED", False))
    raw_staff = getattr(settings, "AI_WHALE_CHAT_GROUP_STAFF", "") or ()
    if isinstance(raw_staff, str):
        staff = [part.strip() for part in raw_staff.split(",") if part.strip()]
    elif isinstance(raw_staff, Sequence):
        staff = [str(part or "").strip() for part in raw_staff if str(part or "").strip()]
    else:
        staff = []
    if not enabled and not staff:
        return None
    return {
        "enabled": enabled,
        "staff": staff,
        "username": str(username or "").strip(),
    }


def create_monitor_chat_group(
    interface,
    *,
    username: str,
    data: Mapping[str, Any],
) -> dict[str, Any]:
    from hermes_core.whale import create_agent_chat_group

    enabled = bool(getattr(settings, "AI_WHALE_CHAT_GROUP_ENABLED", False))
    staff = getattr(settings, "AI_WHALE_CHAT_GROUP_STAFF", "") or ()
    session_code = str(data.get("session_code") or "").strip()
    return create_agent_chat_group(
        interface.api_client,
        enabled=enabled,
        staff=staff,
        username=username,
        session_code=session_code,
        chat_group_name=str(data.get("chat_group_name") or ""),
        chat_group_type=str(data.get("chat_group_type") or "qywx_chat_group"),
        messages=data.get("messages"),
        tenant_id=current_request_tenant_id(),
        bk_ticket=current_request_ticket(),
        authorize_session=lambda code, actor: interface.retrieve_owned_chat_session(code, username=actor),
    )


def get_monitor_agent_access_status(
    interface,
    *,
    username: str,
) -> dict[str, Any]:
    from hermes_core.whale import get_agent_access_status

    return get_agent_access_status(
        interface.api_client,
        username=username,
        tenant_id=current_request_tenant_id(),
        bk_ticket=current_request_ticket(),
        platform_access_enabled=bool(getattr(settings, "AI_WHALE_PLATFORM_ACCESS_ENABLED", True)),
        allow_missing_platform_route=True,
    )


def apply_monitor_agent_access(
    interface,
    *,
    username: str,
    reason: str = "",
) -> dict[str, Any]:
    from hermes_core.whale import apply_agent_access

    return apply_agent_access(
        interface.api_client,
        username=username,
        tenant_id=current_request_tenant_id(),
        bk_ticket=current_request_ticket(),
        reason=reason,
        platform_access_enabled=bool(getattr(settings, "AI_WHALE_PLATFORM_ACCESS_ENABLED", True)),
    )


def get_monitor_agent_version() -> dict[str, str]:
    from hermes_core.whale import get_agent_version_info

    return get_agent_version_info(
        host_version=str(getattr(settings, "VERSION", "") or ""),
    )


def _get_interrupt_continuation(store, scope_key: str, interrupt_id: str) -> dict[str, Any] | None:
    def _read(state: dict[str, Any] | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if not isinstance(state, Mapping):
            return state, None
        continuations = state.get("continuations")
        raw = continuations.get(interrupt_id) if isinstance(continuations, Mapping) else None
        return state, (deepcopy(dict(raw)) if isinstance(raw, Mapping) else None)

    return store.backend.mutate(scope_key, _read, ttl_seconds=store.ttl_seconds)


def _save_interrupt_continuation(
    store,
    scope_key: str,
    interrupt_id: str,
    continuation: Mapping[str, Any],
) -> dict[str, Any]:
    snapshot = deepcopy(dict(continuation))

    def _put(state: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any]]:
        current = dict(state or {})
        continuations = dict(current.get("continuations") or {})
        continuations[interrupt_id] = snapshot
        current["continuations"] = continuations
        return current, deepcopy(snapshot)

    return store.backend.mutate(scope_key, _put, ttl_seconds=store.ttl_seconds)


def _claim_interrupt_continuation_start(
    store,
    scope_key: str,
    interrupt_id: str,
    *,
    session_code: str,
    username: str,
    run_id: str = "",
) -> tuple[dict[str, Any], bool]:
    """Transition ``settled -> starting`` or return ``(_, True)`` when continuation already started/completed."""
    from hermes_core.whale import WhaleInterruptConflictError

    active_owner = cache.get(ChatRun.session_key(session_code, username))
    cleaned_run_id = str(run_id or "")

    def _cas(state: dict[str, Any] | None) -> tuple[dict[str, Any] | None, tuple[dict[str, Any], bool]]:
        current = dict(state or {})
        continuations = dict(current.get("continuations") or {})
        raw = continuations.get(interrupt_id)
        if not isinstance(raw, Mapping):
            return state, ({}, True)
        cont = deepcopy(dict(raw))
        phase = str(cont.get("phase") or "settled")
        cont_run_id = str(cont.get("run_id") or "")
        if phase in {"started", "completed"}:
            if cont_run_id and active_owner == cont_run_id and cont_run_id != cleaned_run_id:
                raise WhaleInterruptConflictError("当前中断续答正在执行中，请勿重复提交")
            return state, (cont, True)
        if phase == "starting" and cont_run_id and active_owner == cont_run_id and cont_run_id != cleaned_run_id:
            raise WhaleInterruptConflictError("当前中断续答正在启动中，请勿重复提交")
        cont["phase"] = "starting"
        cont["run_id"] = cleaned_run_id
        continuations[interrupt_id] = cont
        current["continuations"] = continuations
        return current, (deepcopy(cont), False)

    return store.backend.mutate(scope_key, _cas, ttl_seconds=store.ttl_seconds)


def confirm_monitor_interrupt_continuation_started(
    scope_key: str,
    interrupt_id: str,
    *,
    run_id: str = "",
) -> None:
    """Mark a settled interrupt's LLM continuation as launched so duplicate resumes become no-ops."""
    store = get_interrupt_store()
    cleaned_run_id = str(run_id or "")

    def _confirm(state: dict[str, Any] | None) -> tuple[dict[str, Any] | None, None]:
        if not isinstance(state, Mapping):
            return state, None
        continuations = dict(state.get("continuations") or {})
        raw = continuations.get(interrupt_id)
        if not isinstance(raw, Mapping):
            return state, None
        cont = dict(raw)
        if cont.get("phase") != "completed":
            cont["phase"] = "started"
            if cleaned_run_id:
                cont["run_id"] = cleaned_run_id
        continuations[interrupt_id] = cont
        return {**dict(state), "continuations": continuations}, None

    store.backend.mutate(scope_key, _confirm, ttl_seconds=store.ttl_seconds)


def complete_monitor_interrupt_continuation(
    scope_key: str,
    interrupt_id: str,
    *,
    run_id: str = "",
) -> None:
    """Mark a settled interrupt's LLM continuation as completed."""
    store = get_interrupt_store()
    cleaned_run_id = str(run_id or "")

    def _complete(state: dict[str, Any] | None) -> tuple[dict[str, Any] | None, None]:
        if not isinstance(state, Mapping):
            return state, None
        continuations = dict(state.get("continuations") or {})
        raw = continuations.get(interrupt_id)
        if not isinstance(raw, Mapping):
            return state, None
        cont = dict(raw)
        cont["phase"] = "completed"
        if cleaned_run_id:
            cont["run_id"] = cleaned_run_id
        continuations[interrupt_id] = cont
        return {**dict(state), "continuations": continuations}, None

    store.backend.mutate(scope_key, _complete, ttl_seconds=store.ttl_seconds)


def rollback_monitor_interrupt_continuation(
    scope_key: str,
    interrupt_id: str,
    *,
    run_id: str = "",
) -> None:
    """Revert ``starting/started -> settled`` when continuation setup aborts before streaming begins."""
    store = get_interrupt_store()
    cleaned_run_id = str(run_id or "")

    def _rollback(state: dict[str, Any] | None) -> tuple[dict[str, Any] | None, None]:
        if not isinstance(state, Mapping):
            return state, None
        continuations = dict(state.get("continuations") or {})
        raw = continuations.get(interrupt_id)
        if not isinstance(raw, Mapping):
            return state, None
        cont = dict(raw)
        cont_run_id = str(cont.get("run_id") or "")
        if cont.get("phase") in {"starting", "started"} and (
            not cleaned_run_id or not cont_run_id or cont_run_id == cleaned_run_id
        ):
            cont["phase"] = "settled"
            cont["run_id"] = ""
            continuations[interrupt_id] = cont
            return {**dict(state), "continuations": continuations}, None
        return state, None

    store.backend.mutate(scope_key, _rollback, ttl_seconds=store.ttl_seconds)


def settle_monitor_interrupt_resume(
    interface,
    *,
    session_code: str,
    username: str,
    resume_data: Mapping[str, Any],
    top_level_input: str = "",
    persist_input: bool = True,
    bk_biz_id=None,
    preclaimed_run_id: str = "",
    verified_records: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Settle a pending ``ask_user_question`` or ``tool_approval`` interrupt with two-phase continuation recovery."""
    from uuid import uuid4

    from hermes_core.whale import (
        WhaleInterruptConflictError,
        build_agui_interrupt_resumed_snapshot,
        build_settled_interrupt_content_update,
        resolve_user_question_resume,
        verify_and_execute_approved_tool,
    )

    from ai_agent.services import agui_api

    tenant_id = current_request_tenant_id()
    if verified_records is None:
        interface.retrieve_owned_chat_session(session_code, username=username, access_only=agui_api.enabled())
        records = [
            row
            for row in interface.iter_chat_session_contents(session_code, username=username)
            if isinstance(row, dict)
        ]
    else:
        records = [dict(row) for row in verified_records if isinstance(row, Mapping)]

    store = get_interrupt_store()
    s_key = interrupt_scope_key(username=username, session_code=session_code, tenant_id=tenant_id)

    req_int_id = str(
        resume_data.get("interrupt_id") or resume_data.get("interruptId") or resume_data.get("id") or ""
    ).strip()
    stored_rec = store.get(s_key, interrupt_id=req_int_id or None)

    def _latest_user_turn_id(fallback_turn_id: str = "") -> str:
        return fallback_turn_id or next(
            (
                str((r.get("property") or {}).get("turn_id") or "")
                for r in reversed(records)
                if r.get("role") == "user" and (r.get("property") or {}).get("turn_id")
            ),
            uuid4().hex,
        )

    def _has_persisted_message_id(target_msg_id: str) -> bool:
        if not target_msg_id:
            return False
        for row in reversed(records):
            prop = row.get("property") if isinstance(row.get("property"), Mapping) else {}
            b_prop = prop.get("builtin_property") if isinstance(prop.get("builtin_property"), Mapping) else {}
            if str(b_prop.get("message_id") or row.get("message_id") or "") == target_msg_id:
                return True
        return False

    def _sync_settled_interrupt_history(rec, cont: dict[str, Any]) -> dict[str, Any]:
        updated_cont = dict(cont)
        if not updated_cont.get("interrupt_row_upgraded"):
            target_row = None
            for row in reversed(records):
                if str(row.get("role") or "") != "interrupt":
                    continue
                b_prop = (row.get("property") or {}).get("builtin_property") or {}
                if rec.content_id is not None and str(row.get("id") or "") == str(rec.content_id):
                    target_row = row
                    break
                if str(b_prop.get("interrupt_id") or "") == rec.interrupt_id:
                    target_row = row
                    break
            if target_row is not None and target_row.get("id") is not None:
                if str(target_row.get("status") or "") != "complete":
                    upd = build_settled_interrupt_content_update(
                        target_row,
                        record=rec,
                        resolution=str(updated_cont.get("resolution") or rec.resolution or "resolved"),
                    )
                    responses = interface.update_verified_session_contents(
                        session_code,
                        [{"id": target_row["id"], **upd}],
                        username=username,
                        verified_records=records,
                    )
                    if (
                        not isinstance(responses, list)
                        or len(responses) != 1
                        or not isinstance(responses[0], dict)
                        or responses[0].get("result") is False
                    ):
                        raise RuntimeError("中断记录状态更新未确认")
            updated_cont["interrupt_row_upgraded"] = True
            updated_cont = _save_interrupt_continuation(store, s_key, rec.interrupt_id, updated_cont)

        persist_kind = str(updated_cont.get("persist_message_kind") or "none")
        target_msg_id = str(updated_cont.get("message_id") or "")
        msg_text = str(updated_cont.get("message_text") or "")
        if persist_kind in {"hidden_user", "top_level_user"} and not updated_cont.get("resume_message_persisted"):
            if not _has_persisted_message_id(target_msg_id):
                if persist_kind == "top_level_user":
                    msg_params, _ = agui_api.manual_message(
                        {
                            "session_code": session_code,
                            "role": "user",
                            "content": msg_text,
                            "status": "complete",
                            "property": {
                                "turn_id": str(updated_cont.get("turn_id") or uuid4().hex),
                                "builtin_property": {"message_id": target_msg_id},
                            },
                        },
                        session_code=session_code,
                        username=username,
                        bk_biz_id=bk_biz_id,
                    )
                else:
                    msg_params = {
                        "session_code": session_code,
                        "role": "hidden-user",
                        "status": "complete",
                        "content": msg_text,
                        "property": {
                            "turn_id": str(updated_cont.get("turn_id") or _latest_user_turn_id(rec.turn_id)),
                            "builtin_property": {"message_id": target_msg_id},
                        },
                    }
                resp = interface.create_chat_session_content(params=msg_params, username=username)
                resp_data = resp.get("data") if isinstance(resp, dict) else None
                if (
                    not isinstance(resp, dict)
                    or resp.get("result") is False
                    or not isinstance(resp_data, dict)
                    or not resp_data.get("id")
                ):
                    raise RuntimeError("续答消息写入未确认")
            updated_cont["resume_message_persisted"] = True
            updated_cont = _save_interrupt_continuation(store, s_key, rec.interrupt_id, updated_cont)
        return updated_cont

    rec = None
    cont: dict[str, Any] | None = None

    if stored_rec is not None and stored_rec.state == "complete":
        rec = stored_rec
        cont = _get_interrupt_continuation(store, s_key, rec.interrupt_id)
        if cont is None:
            return {
                "already_settled": True,
                "interrupt_id": rec.interrupt_id,
                "scope_key": s_key,
                "opening_events": [build_agui_interrupt_resumed_snapshot(rec.message_id)],
            }
        active_owner = cache.get(ChatRun.session_key(session_code, username))
        cont_run_id = str(cont.get("run_id") or "")
        if cont.get("phase") in {"started", "completed"}:
            if cont_run_id and active_owner == cont_run_id and cont_run_id != str(preclaimed_run_id or ""):
                raise WhaleInterruptConflictError("当前中断续答正在执行中，请勿重复提交")
            return {
                "already_settled": True,
                "interrupt_id": rec.interrupt_id,
                "scope_key": s_key,
                "opening_events": cont.get("opening_events") or [build_agui_interrupt_resumed_snapshot(rec.message_id)],
            }
        if (
            cont.get("phase") == "starting"
            and cont_run_id
            and active_owner == cont_run_id
            and cont_run_id != str(preclaimed_run_id or "")
        ):
            raise WhaleInterruptConflictError("当前中断续答正在启动中，请勿重复提交")

    if cont is None:
        if stored_rec is not None and stored_rec.kind == "tool_approval":
            approval_tools: dict[str, Any] = getattr(settings, "AI_WHALE_APPROVAL_TOOL_HANDLERS", {}) or {}
            outcome = verify_and_execute_approved_tool(
                store,
                scope_key=s_key,
                interrupt_id=stored_rec.interrupt_id,
                tool_registry=approval_tools,
            )
            rec = outcome.record
            opening_snapshot = build_agui_interrupt_resumed_snapshot(rec.message_id)
            if outcome.already_settled:
                cont = _get_interrupt_continuation(store, s_key, rec.interrupt_id)
                if cont is None or cont.get("phase") in {"started", "completed"}:
                    return {
                        "already_settled": True,
                        "interrupt_id": rec.interrupt_id,
                        "scope_key": s_key,
                        "opening_events": [opening_snapshot],
                    }
            else:
                turn_id = _latest_user_turn_id(rec.turn_id)
                cont = _save_interrupt_continuation(
                    store,
                    s_key,
                    rec.interrupt_id,
                    {
                        "phase": "settled",
                        "run_id": "",
                        "resolution": outcome.approval_status,
                        "continuation_prompt": outcome.continuation_prompt,
                        "opening_events": [opening_snapshot],
                        "persist_message_kind": "hidden_user",
                        "message_text": outcome.continuation_prompt,
                        "turn_id": turn_id,
                        "message_id": f"resume_{rec.interrupt_id}",
                        "interrupt_row_upgraded": False,
                        "resume_message_persisted": False,
                    },
                )
        else:
            decision = resolve_user_question_resume(
                store,
                scope_key=s_key,
                resume_data=resume_data,
                top_level_input=top_level_input,
                session_contents=records,
            )
            rec = decision.record
            opening_snapshot = build_agui_interrupt_resumed_snapshot(rec.message_id)
            if decision.already_settled:
                cont = _get_interrupt_continuation(store, s_key, rec.interrupt_id)
                if cont is None or cont.get("phase") in {"started", "completed"}:
                    return {
                        "already_settled": True,
                        "interrupt_id": rec.interrupt_id,
                        "scope_key": s_key,
                        "opening_events": [opening_snapshot],
                    }
            else:
                if decision.use_top_level_input and top_level_input.strip() and persist_input:
                    fresh_turn_id = uuid4().hex
                    persist_kind = "top_level_user"
                    msg_text = top_level_input.strip()
                    msg_id = f"user_{fresh_turn_id}"
                    turn_id = fresh_turn_id
                    continuation_prompt = ""
                elif decision.persist_hidden_user and decision.hidden_user_text:
                    turn_id = _latest_user_turn_id(rec.turn_id)
                    persist_kind = "hidden_user"
                    msg_text = decision.hidden_user_text
                    msg_id = f"resume_{rec.interrupt_id}"
                    continuation_prompt = decision.hidden_user_text
                else:
                    turn_id = rec.turn_id
                    persist_kind = "none"
                    msg_text = ""
                    msg_id = ""
                    continuation_prompt = decision.hidden_user_text
                cont = _save_interrupt_continuation(
                    store,
                    s_key,
                    rec.interrupt_id,
                    {
                        "phase": "settled",
                        "run_id": "",
                        "resolution": decision.resolution,
                        "continuation_prompt": continuation_prompt,
                        "opening_events": [opening_snapshot],
                        "persist_message_kind": persist_kind,
                        "message_text": msg_text,
                        "turn_id": turn_id,
                        "message_id": msg_id,
                        "interrupt_row_upgraded": False,
                        "resume_message_persisted": False,
                    },
                )

    cont = _sync_settled_interrupt_history(rec, cont)
    claimed_cont, already_started = _claim_interrupt_continuation_start(
        store,
        s_key,
        rec.interrupt_id,
        session_code=session_code,
        username=username,
        run_id=preclaimed_run_id,
    )
    if already_started:
        return {
            "already_settled": True,
            "interrupt_id": rec.interrupt_id,
            "scope_key": s_key,
            "opening_events": claimed_cont.get("opening_events")
            or [build_agui_interrupt_resumed_snapshot(rec.message_id)],
        }
    return {
        "already_settled": False,
        "interrupt_id": rec.interrupt_id,
        "scope_key": s_key,
        "opening_events": claimed_cont.get("opening_events") or [],
        "continuation_prompt": str(claimed_cont.get("continuation_prompt") or ""),
    }

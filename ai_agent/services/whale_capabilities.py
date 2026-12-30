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

from ai_agent.services.agui import cache_mutex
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

WHALE_CAPABILITIES: tuple[str, ...] = ("session_fork", "session_steer")

_ATTACHMENT_STORE = None
_STEER_MAILBOX = None
_SESSION_PREF_STORE = None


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
    from hermes_core.whale import DEFAULT_TOKENLINK_DIRECT_MODELS, list_available_llms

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

    items = list_available_llms(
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

    # SDK 追加的直连模型没有图标。只复用本次可见列表中同系列的图标，保留模型自己的配置。
    direct_codes = DEFAULT_TOKENLINK_DIRECT_MODELS.intersection(spec.llm_code for spec in direct_specs)
    if direct_codes:
        family = [item for item in items if item["llm_code"] in DEFAULT_TOKENLINK_DIRECT_MODELS]
        icon = next((item["icon"] for item in family if (item.get("icon") or "").strip()), None)
        if icon:
            for item in family:
                if item["llm_code"] in direct_codes and not (item.get("icon") or "").strip():
                    item["icon"] = icon
    return items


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

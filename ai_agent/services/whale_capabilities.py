"""Declarative AI Whale high-priority capability wiring for BlueKing Monitor."""

from __future__ import annotations

from copy import deepcopy
import logging
from typing import Any
from collections.abc import Mapping, Sequence
from urllib.parse import urlencode

from blueapps.utils.request_provider import get_local_request
from django.conf import settings
from django.core.cache import cache

from ai_agent.services.agui import cache_mutex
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


def fork_monitor_session(
    interface,
    *,
    session_code: str,
    content_id: Any,
    username: str,
    bk_biz_id=None,
) -> dict[str, Any]:
    """Authorize source session & content_id, fork on AIDEV, and clone card/file bindings."""
    from hermes_core.whale import fork_chat_session

    def authorize_source(src_code: str, norm_cid: int | str, actor: str) -> None:
        interface._check_session_content_ids(src_code, [norm_cid], actor)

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

        # 2. Clone Generative UI publication bindings for copied assistant records
        try:
            copied_records = list(interface.iter_chat_session_contents(new_code, username=actor))
        except Exception as exc:
            logger.warning("Monitor fork unable to inspect copied records: %s", type(exc).__name__)
            return

        updates: list[dict[str, Any]] = []
        biz = normalize_bk_biz_id(bk_biz_id)
        for row in copied_records:
            if not isinstance(row, dict) or row.get("role") not in {"assistant", "ai"}:
                continue
            prop = row.get("property") if isinstance(row.get("property"), dict) else None
            extra = prop.get("extra") if isinstance(prop, dict) and isinstance(prop.get("extra"), dict) else None
            refs = extra.get(GENERATIVE_UI_EXTRA_KEY) if extra else None
            if not isinstance(refs, list) or not refs:
                continue
            new_refs: list[Any] = []
            changed = False
            turn_id = str(prop.get("turn_id") or "")
            builtin = prop.get("builtin_property") if isinstance(prop.get("builtin_property"), dict) else {}
            assistant_msg_id = str(builtin.get("message_id") or row.get("id") or "")
            for item in refs:
                pub_id = item.get("publication_id") if isinstance(item, dict) else item
                if not isinstance(pub_id, str) or not pub_id:
                    new_refs.append(item)
                    continue
                src_pub = GenerativeUIPublicationStore._load_record(pub_id)
                if (
                    not isinstance(src_pub, dict)
                    or src_pub.get("status") != "bound"
                    or str(src_pub.get("session_code") or "") != src_code
                    or str(src_pub.get("username") or "") != actor
                ):
                    new_refs.append(item)
                    continue
                cloned_biz = src_pub.get("bk_biz_id") if src_pub.get("bk_biz_id") is not None else biz
                cloned_ref = GenerativeUIPublicationStore.save(
                    session_code=new_code,
                    username=actor,
                    bk_biz_id=cloned_biz,
                    require_biz_id=cloned_biz is not None,
                    tenant_id=str(src_pub.get("tenant_id") or current_request_tenant_id()),
                    turn_id=turn_id or str(src_pub.get("turn_id") or ""),
                    assistant_message_id=assistant_msg_id or str(src_pub.get("assistant_message_id") or ""),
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
                if isinstance(item, dict):
                    new_refs.append({**item, "publication_id": cloned_ref["publication_id"]})
                else:
                    new_refs.append(cloned_ref["publication_id"])
                changed = True
            if changed and row.get("id") is not None:
                updated_prop = {**prop, "extra": {**extra, GENERATIVE_UI_EXTRA_KEY: new_refs}}
                updates.append(
                    {
                        "id": row["id"],
                        "role": row["role"],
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
        content_id=content_id,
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

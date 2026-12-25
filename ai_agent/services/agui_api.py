"""Session and message contracts used by the AG-UI HTTP endpoints."""

from collections import deque
from copy import deepcopy
import hashlib
import logging
import time

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from rest_framework.exceptions import NotFound

from ai_agent.core.session_ownership import _conflicting_owner
from ai_agent.services.agui import ChatRun, normalize_duration_ms
from ai_agent.services.agui_history import (
    EVIDENCE_SCOPES_KEY,
    HISTORY_SCOPE_KEY,
    INTERMEDIATE_TEXT_KEY,
    NO_EVIDENCE_KEY,
    UNVERIFIED_EVIDENCE_KEY,
    WEB_STOPPED_KEY,
    AguiSessionHistory,
    EvidenceScopes,
    WebHistory,
    alert_context_ids,
    history_list,
    record_has_tool_calls,
)
from ai_agent.services.alert_questions import record_recent_question
from ai_agent.services.card_followup import (
    extract_explicit_alert_ids,
    extract_explicit_trace_ids,
    is_trace_drilldown_question,
    resolve_followup,
    resolve_recent_trace_targets,
    split_followup_input,
)
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, hydrate_history_records
from ai_agent.services.manual_alert import manual_message

logger = logging.getLogger("ai_whale")
_PRIVATE_FIELDS = {
    EVIDENCE_SCOPES_KEY,
    HISTORY_SCOPE_KEY,
    INTERMEDIATE_TEXT_KEY,
    NO_EVIDENCE_KEY,
    UNVERIFIED_EVIDENCE_KEY,
    WEB_STOPPED_KEY,
}
_CONTENT_SESSION_TTL = 14400


def enabled():
    protocol = getattr(settings, "AI_AGENT_STREAM_PROTOCOL", "legacy")
    if protocol not in {"legacy", "agui"}:
        raise ImproperlyConfigured("AI_AGENT_STREAM_PROTOCOL 必须是 legacy 或 agui")
    return protocol == "agui"


def platform_data(response):
    if not isinstance(response, dict) or response.get("result") is False or "data" not in response:
        raise RuntimeError("平台请求未成功，无法确认会话状态")
    return response["data"]


def response_data(response):
    # ResourceViewSet supplies the HTTP envelope. The new helper expects data
    # directly inside it, rather than another platform result/data envelope.
    return platform_data(response) if enabled() else response


def _content_session_key(username, content_id):
    digest = hashlib.sha256(f"{username}\0{content_id}".encode()).hexdigest()
    return f"ai_agent:agui:content_session:{digest}"


def remember_content_sessions(username, session_code, records):
    """Best-effort fast-path hint from content_id to session_code; never trusted without live verification."""
    if not enabled() or not username or not session_code or not records:
        return
    mapping = {
        _content_session_key(username, row["id"]): session_code
        for row in records
        if isinstance(row, dict) and row.get("id") is not None
    }
    if not mapping:
        return
    try:
        cache.set_many(mapping, timeout=_CONTENT_SESSION_TTL)
    except Exception:
        for key, value in mapping.items():
            try:
                cache.set(key, value, timeout=_CONTENT_SESSION_TTL)
            except Exception:
                break


def _is_alert_question(record):
    extra = (record.get("property") or {}).get("extra")
    context = extra if isinstance(extra, dict) else {}
    return "alert_id" in context or any(alert_context_ids(context.get("context"), record.get("content")))


def _classify_frontend_records(records, *, session_code=None, username=None):
    buckets = []
    protected = set()
    unsealed_followups = []
    has_evidence = False
    synthetic_idx = 0
    current_synthetic = ""
    for record in records:
        role = record.get("role")
        prop = record.get("property") or {}
        tid = str(prop.get("turn_id") or "")
        if tid:
            bucket = tid
            current_synthetic = ""
        else:
            if role == "user" or not current_synthetic:
                synthetic_idx += 1
                current_synthetic = f"\0legacy:{synthetic_idx}"
            bucket = current_synthetic
        buckets.append(bucket)
        extra = prop.get("extra")
        if role == "user":
            if _is_alert_question(record):
                has_evidence = True
                protected.add(bucket)
            continue
        if role not in {"assistant", "ai", "tool"}:
            continue
        has_pub_evidence = (
            isinstance(extra, dict)
            and GENERATIVE_UI_EXTRA_KEY in extra
            and history_list(extra.get(GENERATIVE_UI_EXTRA_KEY)) != []
        )
        self_marked = bool(
            (role == "tool" and (tid or session_code or username))
            or (isinstance(extra, dict) and _PRIVATE_FIELDS.intersection(extra))
            or has_pub_evidence
            or record_has_tool_calls(record)
        )
        if self_marked:
            has_evidence = True
            protected.add(bucket)
        elif has_evidence:
            protected.add(bucket)
            if role in {"assistant", "ai"} and record.get("id") is not None:
                unsealed_followups.append(record)
    return buckets, protected, unsealed_followups


def _intermediate_text_ids(records):
    # Older writers did not mark intermediate text covered by the final attestation. Sealing those
    # fragments as unattested on read would permanently invalidate the whole turn.
    covered = set()
    current = None
    attested = False
    for row in reversed(records):
        prop = row.get("property") or {}
        tid = prop.get("turn_id")
        if not tid or row.get("role") == "user":
            current = None
            continue
        if current == tid:
            if attested:
                covered.add(id(row))
            continue
        current = tid
        extra = prop.get("extra")
        scopes = history_list(extra.get(EVIDENCE_SCOPES_KEY)) if isinstance(extra, dict) else None
        attested = (
            row.get("role") in {"assistant", "ai"}
            and row.get("status") == "complete"
            and scopes is not None
            and all(isinstance(scope, dict) for scope in scopes)
            and not extra.get(UNVERIFIED_EVIDENCE_KEY)
        )
    return covered


def seal_unattested_followups(interface, session_code, username, records, *, strict=False, verified_records=False):
    """Persist an unverified marker on legacy follow-ups after an evidence turn so deleting
    the earlier evidence turn cannot re-expose unattested summaries on reload."""
    if not enabled() or not session_code or not username or not isinstance(records, list):
        return True
    _, _, unsealed = _classify_frontend_records(records, session_code=session_code, username=username)
    if not unsealed:
        return True
    # Before deletion the final attestation itself may be removed. Keep strict sealing.
    covered = set() if strict else _intermediate_text_ids(records)
    pending = []
    for record in unsealed:
        if id(record) in covered:
            continue
        prop = dict(record.get("property") or {})
        extra = dict(prop.get("extra") or {}) if isinstance(prop.get("extra"), dict) else {}
        extra[UNVERIFIED_EVIDENCE_KEY] = True
        prop["extra"] = extra
        params = {
            "id": record["id"],
            "session_code": session_code,
            "role": record["role"],
            "content": record.get("content", ""),
            "property": prop,
        }
        if record.get("status"):
            params["status"] = record["status"]
        pending.append((record, prop, params))

    if not pending:
        return True
    all_sealed = True
    if callable(getattr(type(interface), "update_verified_session_contents", None)):
        try:
            responses = interface.update_verified_session_contents(
                session_code,
                [params for _, _, params in pending],
                username=username,
                verified_records=records if verified_records else None,
            )
        except Exception as exc:
            logger.warning("AG-UI followup batch seal failed, error_type=%s", type(exc).__name__)
            responses = []
            all_sealed = False
        if not isinstance(responses, list) or len(responses) != len(pending):
            all_sealed = False
        else:
            for (record, prop, _), resp in zip(pending, responses):
                if isinstance(resp, dict) and resp.get("result") is not False:
                    record["property"] = prop
                else:
                    all_sealed = False
    else:
        for record, prop, params in pending:
            try:
                resp = interface.update_chat_session_content(params=params, username=username)
                ok = isinstance(resp, dict) and resp.get("result") is not False
            except Exception as exc:
                logger.warning("AG-UI followup seal failed, error_type=%s", type(exc).__name__)
                ok = False
            if ok:
                record["property"] = prop
            else:
                all_sealed = False

    if not all_sealed:
        remember_content_sessions(username, session_code, records)
        if strict:
            raise ValueError("无法保护后续历史记录，已中止删除，请稍后重试")
    return all_sealed


def _record_ids(records):
    return {str(row["id"]) for row in records if isinstance(row, dict) and row.get("id") is not None}


def _iter_owned_session_codes(interface, username, *, deadline):
    seen = set()
    scanned = 0
    for page in range(1, 1001):
        try:
            listing = interface.list_chat_sessions(username, page=page, page_size=100, filter_protocol=False)
        except Exception as exc:
            raise ValueError("无法确认待删除消息所属会话，已中止删除，请稍后重试") from exc
        if not isinstance(listing, dict) or listing.get("result") is False:
            raise ValueError("无法确认待删除消息所属会话，已中止删除，请稍后重试")
        data = listing.get("data")
        rows = data.get("results") if isinstance(data, dict) else data
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("无法确认待删除消息所属会话，已中止删除，请稍后重试")
        scanned += len(rows)
        before = len(seen)
        for row in rows:
            code = row.get("session_code")
            if not isinstance(code, str) or not code or code in seen or _conflicting_owner(row, username):
                continue
            seen.add(code)
            yield code
        if not isinstance(data, dict):
            return
        count = data.get("count")
        more = bool(data.get("next")) or (isinstance(count, int) and scanned < count)
        if not more:
            return
        if not rows or len(seen) == before or time.monotonic() >= deadline:
            return


def prepare_delete_session_contents(interface, content_ids, username, *, session_code=""):
    """Before deleting records, confirm every target ID's owning session from AIDEV and seal
    any surviving unattested follow-ups. Fail closed if ownership cannot be confirmed."""
    if not enabled() or not username:
        return
    raw_ids = list(content_ids or ())
    if not raw_ids:
        return
    if any(cid is None or str(cid) == "" for cid in raw_ids):
        raise ValueError("待删除的消息标识无效")
    target_ids = {str(cid) for cid in raw_ids}

    explicit_code = session_code.strip() if isinstance(session_code, str) and session_code.strip() else ""
    hint_codes = []
    if explicit_code:
        hint_codes.append(explicit_code)
    for cid in sorted(target_ids):
        cached = cache.get(_content_session_key(username, cid))
        if isinstance(cached, str) and cached and cached not in hint_codes:
            hint_codes.append(cached)

    checked_codes = set()
    verified_codes = set()
    matched_sessions = {}
    missing_ids = set(target_ids)

    for code in hint_codes:
        checked_codes.add(code)
        try:
            interface.retrieve_owned_chat_session(code, username=username, access_only=True)
        except NotFound:
            if code == explicit_code:
                raise
            continue
        except Exception as exc:
            raise ValueError("无法确认待删除消息所属会话，已中止删除，请稍后重试") from exc
        verified_codes.add(code)
        try:
            records = list(interface.iter_chat_session_contents(code, username=username))
        except Exception as exc:
            raise ValueError("无法读取会话历史以完成删除前保护，已中止删除，请稍后重试") from exc
        hits = missing_ids & _record_ids(records)
        if hits:
            matched_sessions[code] = records
            missing_ids -= hits
            if not missing_ids:
                break

    if missing_ids:
        deadline = time.monotonic() + 15.0
        for code in _iter_owned_session_codes(interface, username, deadline=deadline):
            if code in checked_codes:
                continue
            checked_codes.add(code)
            try:
                records = list(interface.iter_chat_session_contents(code, username=username))
            except Exception as exc:
                raise ValueError("无法读取会话历史以完成删除前保护，已中止删除，请稍后重试") from exc
            hits = missing_ids & _record_ids(records)
            if hits:
                matched_sessions[code] = records
                missing_ids -= hits
                if not missing_ids:
                    break
            if time.monotonic() >= deadline:
                break

    if missing_ids:
        raise ValueError("无法确认待删除消息所属会话，已中止删除，请刷新后重试")

    for code, records in sorted(matched_sessions.items()):
        if code not in verified_codes:
            interface.retrieve_owned_chat_session(code, username=username, access_only=True)
            verified_codes.add(code)
        seal_unattested_followups(interface, code, username, records, strict=True, verified_records=True)


def _hidden_legacy_answers(records, buckets, protected, cards_only):
    # Both legacy card answers and sealed text follow-ups can lack server proof.
    # Explain a hidden final answer once, without copying any private content.
    questions, visible, last = set(), set(), {}
    # A follow-up can refer to a previous alert without repeating its ID. Do not
    # change the presentation of unrelated tool calls or earlier questions.
    alert_turns = set()
    has_alert = False
    for row, bucket in zip(records, buckets):
        if row.get("role") == "user":
            has_alert = has_alert or _is_alert_question(row)
            questions.add(bucket)
            if has_alert:
                alert_turns.add(bucket)
        elif bucket not in protected:
            continue
        elif id(row) in cards_only:
            visible.add(bucket)
        else:
            last[bucket] = row
    notices = set()
    for bucket in questions.difference(visible).intersection(last, protected):
        row = last[bucket]
        extra = (row.get("property") or {}).get("extra")
        if (
            row.get("role") != "assistant"
            or row.get("status") != "complete"
            or not isinstance(extra, dict)
            or EVIDENCE_SCOPES_KEY in extra
            or extra.get(WEB_STOPPED_KEY)
            or extra.get(INTERMEDIATE_TEXT_KEY)
            or record_has_tool_calls(row)
        ):
            continue
        text = row.get("content")
        sealed_text = (
            bucket in alert_turns
            and extra.get(UNVERIFIED_EVIDENCE_KEY) is True
            and isinstance(text, str)
            and text.strip()
        )
        if history_list(extra.get(GENERATIVE_UI_EXTRA_KEY)) or sealed_text:
            notices.add(id(row))
    return notices


def frontend_history(response, *, session_code=None, username=None, bk_biz_id=None, session=None):
    if not enabled():
        return response
    records = platform_data(response)
    if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
        raise RuntimeError("平台返回了无效会话历史")
    # Keep ordinary legacy Web messages intact. Once a session has any evidence-bearing
    # turn (tools, cards, scopes, or alert context), check that turn and any subsequent
    # turn before stripping private metadata or hydrating any of its bound publications.
    buckets, protected, _ = _classify_frontend_records(records, session_code=session_code, username=username)
    cards_only = {}
    if protected:
        from ai_whale.mcp.sessions import authorized_web_turns

        protected -= authorized_web_turns(
            session_code, username, bk_biz_id, session, records, protected, cards_only=cards_only
        )
    roles = {
        "activity",
        "assistant",
        "developer",
        "guide",
        "hidden",
        "hidden-assistant",
        "hidden-guide",
        "hidden-system",
        "hidden-user",
        "info",
        "interrupt",
        "loading",
        "pause",
        "placeholder",
        "reasoning",
        "system",
        "template-assistant",
        "template-guide",
        "template-hidden",
        "template-system",
        "template-user",
        "tool",
        "user",
    }
    result = []
    notices = _hidden_legacy_answers(records, buckets, protected, cards_only) if protected else set()
    private = _PRIVATE_FIELDS | {"manual_alert_task"}
    for record, bucket in zip(records, buckets):
        if record.get("role") not in roles:
            continue
        prop = record.get("property") or {}
        if record["role"] != "user" and bucket in protected:
            if id(record) in cards_only:
                result.append({**cards_only[id(record)], "session_code": session_code})
                continue
            if record.get("id") is not None:
                tid = str(prop.get("turn_id") or "")
                placeholder = {
                    "id": record["id"],
                    "role": "hidden",
                    "content": "",
                    "status": "complete",
                    "property": {"turn_id": tid} if tid else {},
                }
                if record.get("session_code") is not None:
                    placeholder["session_code"] = record["session_code"]
                if id(record) in notices:
                    placeholder.update(
                        role="assistant", content="这条历史回答的证据无法核验，原文和卡片已隐藏。请重新查询已有报告。"
                    )
                result.append(placeholder)
            continue
        item = deepcopy(record)
        item_prop = item.get("property") if isinstance(item.get("property"), dict) else {}
        builtin = item_prop.get("builtin_property") if isinstance(item_prop.get("builtin_property"), dict) else {}
        extra = item_prop.get("extra")
        if isinstance(extra, dict) and private.intersection(extra):
            item_prop["extra"] = {key: value for key, value in extra.items() if key not in private}
        if item.get("role") == "user":
            item, _ = manual_message(item, session_code=session_code, username=username, bk_biz_id=bk_biz_id)
        merged = {**builtin, **item} if builtin else item
        for container in (builtin or None, merged):
            if not isinstance(container, dict):
                continue
            if "duration" in container:
                container["duration"] = normalize_duration_ms(container["duration"])
            additional = container.get("additional_kwargs")
            if isinstance(additional, dict) and "duration" in additional:
                additional["duration"] = normalize_duration_ms(additional["duration"])
            tool_calls = container.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    if isinstance(tc, dict) and "duration" in tc:
                        tc["duration"] = normalize_duration_ms(tc["duration"])
        result.append(merged)
    hydrated = hydrate_history_records(
        result,
        session_code=str(session_code or ""),
        username=str(username or ""),
        bk_biz_id=bk_biz_id,
    )
    if session_code and username:
        try:
            from hermes_core.whale import refresh_history_binary_urls

            from ai_agent.services.whale_capabilities import (
                attachment_scope_key,
                build_monitor_file_download_url,
                get_attachment_store,
            )

            hydrated = refresh_history_binary_urls(
                hydrated,
                store=get_attachment_store(),
                scope_key=attachment_scope_key(
                    username=str(username),
                    session_code=str(session_code),
                    bk_biz_id=bk_biz_id,
                ),
                download_url_builder=lambda item: build_monitor_file_download_url(
                    str(session_code), item.path, bk_biz_id=bk_biz_id
                ),
            )
        except ImportError:
            pass
    return hydrated


def _previous_turn_kept(original, filtered, previous_user):
    """The filter keeps user rows by identity and may normalize assistant/tool fields."""
    if original[-1] is not filtered[-1]:
        return False
    for size, row in enumerate(reversed(original), 1):
        if size > 1 and row.get("role") == "user":
            # Removing even one intermediate row changes the distance between the two questions.
            return row is previous_user and len(filtered) >= size and filtered[-size] is row
    return False


def prepare_history(
    interface,
    session_code,
    username,
    message_id=None,
    *,
    bk_biz_id=None,
    run=None,
    mark_final_answer=False,
    history_filter=None,
    alert_reader=None,
):
    if not username:
        raise ValueError("缺少登录用户身份")
    try:
        session = interface.retrieve_owned_chat_session(session_code, username=username, access_only=True)
    except NotFound as error:
        raise ValueError("会话不可用") from error
    # 遍历到最后一页确认当前轮次。只为短问保留相邻问答，另记近期短问题，避免长期会话累积大段工具结果。
    user = last = previous = prev_assistant = prev_user = None
    recent_questions = deque(maxlen=32)
    scopes = EvidenceScopes()
    records = interface.iter_chat_session_contents(session_code, username=username)
    web_progress_id = None
    if history_filter is not None:
        original = list(records)
        records = history_filter(session, original)
        if isinstance(records, WebHistory):
            web_progress_id = records.progress_id
            records = records.records
    for record in records:
        scopes.observe(record)
        record_recent_question(recent_questions, record)
        if record.get("role") == "user":
            previous = None
            prev_user = user
            prev_assistant = last if last and last.get("role") in ("assistant", "ai") else None
            # 动态推荐的问题没有固定句式。这里只保留相邻记录，是否属于本轮推荐由服务端校验。
            text = record.get("content")
            if (
                user
                and last
                and last.get("role") in ("assistant", "ai")
                and isinstance(text, str)
                and 0 < len(text) <= 60
                and "\n" not in text
                and "\r" not in text
            ):
                previous = (user, last)
            user = record
        last = record
    prop = (user or {}).get("property") or {}
    current_id = (prop.get("builtin_property") or {}).get("message_id") or (user or {}).get("message_id")
    if message_id and str(message_id) not in {str(current_id or ""), str((user or {}).get("id") or "")}:
        raise ValueError("用户消息与当前会话轮次不一致")
    if not prop.get("turn_id"):
        raise ValueError("会话缺少当前用户轮次，请先保存用户消息")
    history = AguiSessionHistory(
        interface.api_client.api,
        session_code,
        username=username,
        turn_id=prop["turn_id"],
        mark_final_answer=mark_final_answer,
    )
    history.evidence_scopes = scopes
    history.alert_reader = alert_reader
    if history_filter is not None:
        history.model_records = records
    # 使用平台保存的消息标识，避免同一条消息用不同请求参数重放时更换幂等键。
    _, origin = manual_message(user, session_code=session_code, username=username, bk_biz_id=bk_biz_id)
    history.user_message_id = str(origin)
    if isinstance(session, dict) and isinstance(session.get("data"), dict):
        history.session_data = session["data"]
        history.is_temporary = bool(session["data"].get("is_temporary", False))
    # 引用、指令及标签会改变完整提问。普通告警入口附带的业务和告警定位信息不影响问法。
    extra = prop.get("extra") or {}
    history.has_input_context = bool(
        prop.get("docSchema")
        or prop.get("doc_schema")
        or not isinstance(extra, dict)
        or any(extra.get(key) for key in ("cite", "command", "shortcut", "rendered_content", "renderedContent"))
    )
    raw_user_content = user.get("content")
    if isinstance(raw_user_content, str):
        history.user_input = raw_user_content
    elif isinstance(raw_user_content, list):
        from ai_agent.services.whale_capabilities import extract_plain_text

        history.user_input = extract_plain_text(raw_user_content)
        history.has_input_context = True
    else:
        history.user_input = ""
    if isinstance(extra, dict):
        history.alert_context = extra.get("context")
    if last is user and not history.has_input_context:
        if previous and history_filter is not None and not _previous_turn_kept(original, records, previous[0]):
            previous = None
        history.previous_exchange = previous
        history.manual_progress_id = web_progress_id
    history.recent_questions = frozenset(recent_questions)
    _, ref = split_followup_input(history.user_input)
    if ref:
        if history_filter is not None:
            authorized = {
                item.get("publication_id") if isinstance(item, dict) else item
                for row in records
                if row.get("role") in {"assistant", "ai"}
                for item in (
                    history_list(((row.get("property") or {}).get("extra") or {}).get(GENERATIVE_UI_EXTRA_KEY, []))
                    or ()
                )
            }
            if ref.split(".")[0] not in authorized:
                raise ValueError("卡片引用不可用")
        history.followup_context = resolve_followup(
            ref, session_code=session_code, username=username, bk_biz_id=bk_biz_id
        )
    elif last is user and is_trace_drilldown_question(history.user_input):
        history.trace_drilldown = True
        if (
            history_filter is not None
            and prev_user is not None
            and not _previous_turn_kept(original, records, prev_user)
        ):
            prev_assistant = None
        explicit_tids = extract_explicit_trace_ids(history.user_input)
        explicit_alerts = extract_explicit_alert_ids(history.user_input) | {
            str(aid).strip() for aid in alert_context_ids(None, history.user_input) if aid not in (None, "")
        }
        context_alerts = {
            str(aid).strip() for aid in alert_context_ids(history.alert_context, "") if aid not in (None, "")
        }
        expected_alerts = explicit_alerts or context_alerts
        targets_ctx = resolve_recent_trace_targets(
            prev_assistant,
            session_code=session_code,
            username=username,
            bk_biz_id=bk_biz_id,
            trace_ids=explicit_tids,
            expected_alert_ids=expected_alerts,
        )
        # 不提前写入 followup_context，避免屏蔽 plain_turn 与动态推荐追问的告警绑定校验。
        if explicit_tids:
            if isinstance(targets_ctx, dict) and targets_ctx.get("mode") in {"unique", "multiple", "permission_denied"}:
                history.trace_drilldown_context = targets_ctx
        elif targets_ctx is not None:
            history.trace_drilldown_context = targets_ctx
    if run is None:
        ChatRun.reconcile_web(session_code, username, lambda: (user, last))
        run = ChatRun(session_code, username, user_message=user)
    return history, run

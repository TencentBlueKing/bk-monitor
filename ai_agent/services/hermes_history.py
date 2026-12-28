"""将平台会话恢复为模型历史，保留工具证据及未确认状态。"""

import json
import re

from ai_agent.services.alert_questions import is_diagnosis_scope_reply
from ai_agent.services.agui_history import history_list
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, HistoryPublicationAccess

HISTORY_INSTRUCTION = (
    "历史消息用于理解对象、约束和进度，围绕最新输入回答或继续当前任务；历史未应答问题不自动成为本轮请求。"
)
_INTERNAL_HISTORY_URL_PARAM_RE = re.compile(r"\?workspace_version_id=[0-9]+(&)|[?&]workspace_version_id=[0-9]+\b")
_ENTITY_PLACEHOLDER_RE = re.compile(r"\$\{[A-Za-z0-9_]+:([^{}\r\n]+)\}")
_MD_LINK_RE = re.compile(r"\[([^\[\]\r\n]+)\]\([^()\s]+\)")
_MAX_SHOWN_EVIDENCE_CHARS = 1800
_MAX_SHOWN_EVIDENCE_TURNS = 3
_MAX_TOTAL_SHOWN_EVIDENCE_CHARS = 3600


def _scrub_assistant_history_text(content: str) -> str:
    """在发往模型的历史副本上剥离内部工作区版本参数，不影响存储记录与前端跳转链接。"""
    if not isinstance(content, str) or "workspace_version_id=" not in content:
        return content
    return _INTERNAL_HISTORY_URL_PARAM_RE.sub(lambda m: "?" if m.group(1) else "", content)


def _clean_digest_text(value, *, limit: int = 280) -> str:
    if isinstance(value, dict):
        value = value.get("content") or value.get("text") or value.get("value") or ""
    if not isinstance(value, str):
        return ""
    text = _ENTITY_PLACEHOLDER_RE.sub(r"\1", value)
    text = _scrub_assistant_history_text(text)
    text = _MD_LINK_RE.sub(r"\1", text)
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    compact = "\n".join(lines).strip()
    if len(compact) > limit:
        return compact[:limit] + "…"
    return compact


def _resolve_scope_check_target(scope_obj: dict) -> tuple[str, dict, str] | None:
    if not isinstance(scope_obj, dict):
        return None
    has_app = "app_name" in scope_obj
    has_log = "index_set_id" in scope_obj or "index_set_ids" in scope_obj
    if has_app and has_log:
        return None
    if has_app:
        app_name = str(scope_obj.get("app_name") or "").strip()
        if app_name:
            return "search_spans", {"app_name": app_name}, f"app:{app_name}"
        return None
    idx_ids = scope_obj.get("index_set_ids")
    idx_id = scope_obj.get("index_set_id")
    if isinstance(idx_ids, list) and idx_ids and all(type(i) is int and i > 0 for i in idx_ids):
        return (
            "search_logs",
            {"target_type": "scene", "index_set_ids": list(idx_ids)},
            f"scene:{','.join(map(str, idx_ids))}",
        )
    if type(idx_id) is int and idx_id > 0:
        return "search_logs", {"index_set_id": idx_id}, f"idx:{idx_id}"
    return None


def _verify_native_resource_scope(stored: dict, tool_name: str, scope: dict, scope_key: str, access) -> bool:
    if access is None:
        return False
    cache = getattr(access, "_panel_perm_cache", None)
    if cache is None:
        cache = {}
        setattr(access, "_panel_perm_cache", cache)
    biz_raw = stored.get("bk_biz_id")
    tenant_id = str(stored.get("tenant_id") or "")
    cache_key = (tool_name, str(biz_raw), tenant_id, scope_key)
    if cache_key in cache:
        return cache[cache_key]

    allowed = False
    try:
        from django.conf import settings

        from ai_agent.services.generative_ui import normalize_bk_biz_id
        from ai_agent.services.observability_tools import capture_user_context, inprocess_request_scope
        from kernel_api.unified_mcp.permissions import session_permission_state
        from kernel_api.unified_mcp.registry import get_tool_registry

        user = capture_user_context()
        biz_id = normalize_bk_biz_id(biz_raw)
        scope_user = str((getattr(access, "scope", None) or {}).get("username") or "")
        user_tenant = getattr(user, "tenant_id", "") or ""
        if (
            user is not None
            and user.username == scope_user
            and biz_id not in (None, 0, -1, -2)
            and not (getattr(settings, "ENABLE_MULTI_TENANT_MODE", False) and not tenant_id)
            and (not tenant_id or user_tenant == tenant_id)
        ):
            with inprocess_request_scope(user, biz_id) as request:
                tool_def = get_tool_registry().get(tool_name)
                if tool_def is not None:
                    perm = session_permission_state(tool_def, request, biz_id, scope, native_only=True)
                    if isinstance(perm, dict):
                        if "state" in perm:
                            allowed = perm.get("state") == "granted" and perm.get("authorization_source") == "native"
                        else:
                            allowed = perm.get("authorized") is True
    except Exception:
        allowed = False

    cache[cache_key] = allowed
    return allowed


def _check_panel_resource_permission(stored: dict, access) -> bool:
    """对历史摘要中的关联日志索引集与 Trace 应用做单面板级二次原生资源鉴权，撤权后自动省略样本。"""
    card_type = str(stored.get("card_type") or "").strip()
    qctx = stored.get("query_context") if isinstance(stored.get("query_context"), dict) else {}
    target: tuple[str, dict, str] | None = None
    if card_type == "alert_trace" and qctx.get("trusted_trace_source") != "apm_trace_detail":
        if isinstance(qctx.get("app_name"), str) and qctx["app_name"].strip():
            target = _resolve_scope_check_target({"app_name": qctx["app_name"]})
    elif card_type in ("alert_log", "log_records"):
        if "index_set_ids" in qctx or "index_set_id" in qctx:
            target = _resolve_scope_check_target({k: qctx[k] for k in ("index_set_ids", "index_set_id") if k in qctx})
            if target is None:
                return False
    if target is None:
        return True
    return _verify_native_resource_scope(stored, *target, access)


def _can_restore_derivation_notes(stored: dict, qctx: dict, access) -> bool:
    """推导长文必须绑定非空资源范围，且所有关联资源在当前请求均通过原生二次鉴权。"""
    if access is None:
        return False
    scopes = qctx.get("derivation_scopes")
    if not isinstance(scopes, list) or not scopes:
        return False
    for raw_scope in scopes:
        target = _resolve_scope_check_target(raw_scope)
        if target is None or not _verify_native_resource_scope(stored, *target, access):
            return False
    return True


def _extract_card_digest(stored: dict, *, access=None, allow_derivation: bool = True) -> dict | None:
    if not isinstance(stored, dict):
        return None
    card_type = str(stored.get("card_type") or "").strip()
    title = _clean_digest_text(stored.get("title"), limit=80)
    qctx = stored.get("query_context") if isinstance(stored.get("query_context"), dict) else {}
    if qctx.get("is_mock") is True:
        mock_out: dict = {
            "title": title or "联调测试数据",
            "is_mock": True,
            "notice": "该轮展示为联调测试数据，不能作为真实告警或故障的诊断依据。",
        }
        if alert_id := str(stored.get("source_alert_id") or "").strip():
            mock_out["alert_id"] = alert_id
        return mock_out
    if not _check_panel_resource_permission(stored, access):
        restricted_out: dict = {
            "title": title or ("Trace 分析" if card_type == "alert_trace" else "日志分析"),
            "restricted": True,
            "notice": "当前缺少该关联资源的查看权限，相关样本已省略。",
        }
        if alert_id := str(stored.get("source_alert_id") or "").strip():
            restricted_out["alert_id"] = alert_id
        return restricted_out

    spec = stored.get("spec") if isinstance(stored.get("spec"), dict) else {}
    root_key = spec.get("root") if isinstance(spec.get("root"), str) else "card"
    elements = spec.get("elements") if isinstance(spec.get("elements"), dict) else {}
    root_el = elements.get(root_key) if isinstance(elements.get(root_key), dict) else {}
    props = root_el.get("props") if isinstance(root_el.get("props"), dict) else {}
    data = props.get("data") if isinstance(props.get("data"), dict) else props
    if not isinstance(data, dict):
        return None

    out: dict = {}
    if title:
        out["title"] = title
    if alert_id := str(stored.get("source_alert_id") or "").strip():
        out["alert_id"] = alert_id
    if source_type := str(qctx.get("source_type") or "").strip():
        out["source_type"] = source_type
        if source_type == "incident_context":
            out["scope_limit"] = "clue_only"

    if card_type == "alert_conclusion":
        raw_fields = [f for f in (data.get("fields") or ()) if isinstance(f, dict)]
        selected_fields = list(raw_fields[:5])
        for extra_field in raw_fields[5:]:
            if _clean_digest_text(extra_field.get("label"), limit=32).rstrip(":：") == "受限证据":
                selected_fields.append(extra_field)
        fields_out = []
        for field in selected_fields:
            lbl = _clean_digest_text(field.get("label"), limit=32).rstrip(":：")
            val = _clean_digest_text(field.get("value"), limit=300)
            if lbl and val:
                fields_out.append({"label": lbl, "value": val})
        if fields_out:
            out["conclusion_fields"] = fields_out
        if allow_derivation and (derivation := _clean_digest_text(qctx.get("derivation_notes"), limit=650)):
            if _can_restore_derivation_notes(stored, qctx, access):
                out["derivation_basis"] = derivation
        if isinstance(data.get("suggestions"), list):
            suggs = [_clean_digest_text(s, limit=140) for s in data["suggestions"][:3] if _clean_digest_text(s)]
            if suggs:
                out["suggestions"] = suggs
    elif card_type == "alert_dimension":
        if summary := _clean_digest_text(data.get("summary"), limit=280):
            out["summary"] = summary
        dims_out = []
        for item in (data.get("items") or ())[:3]:
            if not isinstance(item, dict) or not isinstance(item.get("dimensions"), dict):
                continue
            entry = {
                "dimensions": {
                    str(k): _clean_digest_text(str(v), limit=80)
                    for k, v in list(item["dimensions"].items())[:4]
                    if str(k).strip() and v is not None
                }
            }
            if type(cnt := item.get("alertCount")) is int:
                entry["alert_count"] = cnt
            if isinstance(score := item.get("score"), int | float) and not isinstance(score, bool):
                entry["score"] = round(float(score), 3)
            if entry["dimensions"]:
                dims_out.append(entry)
        if dims_out:
            out["top_dimensions"] = dims_out
    elif card_type == "alert_trace":
        if summary := _clean_digest_text(data.get("summary"), limit=320):
            out["summary"] = summary
        if isinstance(app := qctx.get("app_name"), str) and app.strip():
            out["app_name"] = app.strip()
        samples = []
        for item in (data.get("items") or ())[:3]:
            if not isinstance(item, dict):
                continue
            sample = {
                dst: str(item[src]).strip()
                for src, dst in (
                    ("serviceName", "service"),
                    ("spanName", "span"),
                    ("traceId", "trace_id"),
                    ("spanId", "span_id"),
                )
                if isinstance(item.get(src), str) and item[src].strip()
            }
            if not out.get("app_name") and isinstance(item_app := item.get("appName"), str) and item_app.strip():
                sample["app_name"] = item_app.strip()
            if type(cnt := item.get("logCount")) is int:
                sample["count"] = cnt
            if err := _clean_digest_text(item.get("error"), limit=140):
                sample["error"] = err
            elif pat := _clean_digest_text(item.get("pattern"), limit=140):
                sample["pattern"] = pat
            if sample:
                samples.append(sample)
        if samples:
            out["trace_samples"] = samples
    elif card_type in ("alert_log", "log_records"):
        if summary := _clean_digest_text(data.get("summary"), limit=280):
            out["summary"] = summary
        if type(idx_id := qctx.get("index_set_id")) is int:
            out["index_set_id"] = idx_id
        elif isinstance(idx_ids := qctx.get("index_set_ids"), list) and idx_ids:
            out["index_set_ids"] = [i for i in idx_ids[:5] if type(i) is int]
        res = data.get("result") if isinstance(data.get("result"), dict) else data
        if type(mc := res.get("matchCount")) is int:
            out["match_count"] = mc
        samples = []
        raw_rows = data.get("items") if isinstance(data.get("items"), list) else res.get("samples")
        for item in (raw_rows or ())[:2]:
            if isinstance(item, str) and (txt := _clean_digest_text(item, limit=140)):
                samples.append({"sample": txt})
            elif isinstance(item, dict):
                row_out = {}
                if pat := _clean_digest_text(item.get("pattern"), limit=140):
                    row_out["pattern"] = pat
                elif smp := _clean_digest_text(item.get("sample") or item.get("content"), limit=140):
                    row_out["sample"] = smp
                if type(cnt := item.get("logCount")) is int:
                    row_out["count"] = cnt
                if row_out:
                    samples.append(row_out)
        if samples:
            out["log_samples"] = samples
    elif card_type in ("alert_event", "event_records"):
        if summary := _clean_digest_text(data.get("summary"), limit=220):
            out["summary"] = summary
        res = data.get("result") if isinstance(data.get("result"), dict) else data
        if type(tot := res.get("total")) is int:
            out["total"] = tot
        groups = []
        for grp in (data.get("groups") or ())[:2]:
            if isinstance(grp, dict) and (g_title := _clean_digest_text(grp.get("title"), limit=60)):
                g_entry: dict = {"group": g_title}
                if type(g_tot := grp.get("total")) is int:
                    g_entry["total"] = g_tot
                groups.append(g_entry)
        if groups:
            out["event_groups"] = groups
    elif card_type == "metric_series":
        res = data.get("result") if isinstance(data.get("result"), dict) else {}
        if m_title := _clean_digest_text(res.get("title"), limit=120):
            out["title"] = m_title
        aliases = [
            _clean_digest_text(s.get("alias"), limit=80)
            for s in (res.get("series") or ())[:4]
            if isinstance(s, dict) and _clean_digest_text(s.get("alias"), limit=80)
        ]
        if aliases:
            out["series"] = aliases
    elif card_type == "alert_list":
        res = data.get("result") if isinstance(data.get("result"), dict) else {}
        alerts = [
            {
                "id": str(a.get("id") or ""),
                "title": _clean_digest_text(a.get("title"), limit=80),
            }
            for a in (res.get("alerts") or ())[:5]
            if isinstance(a, dict) and a.get("id")
        ]
        if alerts:
            out["alerts"] = alerts

    payload_keys = set(out) - {"title", "alert_id", "source_type", "scope_limit"}
    return out if payload_keys else None


def summarize_authorized_publications(
    records: list[dict],
    *,
    access=None,
    max_chars: int = _MAX_SHOWN_EVIDENCE_CHARS,
    allow_derivation: bool = True,
) -> list[dict]:
    """将当轮已通过权限复核的展示内容提炼为紧凑证据摘要，消除后续追问时的模型上下文失忆。"""
    from ai_agent.services.tool_presentation import sanitize_value

    if max_chars <= 0:
        return []
    extracted: list[dict] = []
    seen_ids: set[str] = set()
    has_restricted_panel = not allow_derivation
    for stored in records or ():
        if not isinstance(stored, dict):
            continue
        pub_id = str(stored.get("publication_id") or "")
        if pub_id and pub_id in seen_ids:
            continue
        if pub_id:
            seen_ids.add(pub_id)
        item = _extract_card_digest(stored, access=access, allow_derivation=allow_derivation)
        if item is None:
            continue
        if item.get("restricted") is True:
            has_restricted_panel = True
        extracted.append(item)

    if has_restricted_panel:
        # 单面板撤权时同步剥离同轮结论摘要中的推导长文，保持与首轮 panel_errors 一致的最小权限隔离。
        for item in extracted:
            item.pop("derivation_basis", None)

    digests: list[dict] = []
    trunc_marker = {"truncated": True}
    marker_reserve = len(json.dumps([trunc_marker], ensure_ascii=False, separators=(",", ":")))
    for idx, item in enumerate(extracted):
        safe_item = sanitize_value(item, dotted_keys=True)
        has_more = idx < len(extracted) - 1
        candidate = [*digests, safe_item]
        limit = max(0, max_chars - marker_reserve) if has_more else max_chars
        if len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))) > limit:
            if digests:
                with_marker = [*digests, trunc_marker]
                if len(json.dumps(with_marker, ensure_ascii=False, separators=(",", ":"))) <= max_chars:
                    digests = with_marker
            break
        digests = candidate
    return digests


def protocol_field(record, name, default=None):
    if name in record:
        return record[name]
    return ((record.get("property") or {}).get("builtin_property") or {}).get(name, default)


def normalize_tool_calls(record):
    calls = []
    stored = protocol_field(record, "tool_calls", [])
    if not isinstance(stored, list):
        return calls
    for call in stored:
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        if not call.get("id") or not isinstance(function, dict) or not function.get("name"):
            continue
        arguments = function.get("arguments", "{}")
        if isinstance(arguments, dict):
            arguments = json.dumps(arguments, ensure_ascii=False)
        try:
            if not isinstance(arguments, str) or not isinstance(json.loads(arguments), dict):
                continue
        except ValueError:
            continue
        calls.append(
            {
                "id": str(call["id"]),
                "type": "function",
                "function": {"name": str(function["name"]), "arguments": arguments},
            }
        )
    return calls


def repair_tool_pairs(turns):
    result, pending, seen = [], {}, set()

    def close_pending():
        for call_id in pending:
            result.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": '{"status":"unconfirmed","message":"历史中缺少工具结果，不能判断执行成功。"}',
                }
            )
        pending.clear()

    for turn in turns:
        if turn["role"] == "tool":
            call_id = turn["tool_call_id"]
            if call_id in pending:
                result.append(turn)
                del pending[call_id]
            continue
        if turn.get("tool_calls"):
            calls = [call for call in turn["tool_calls"] if call["id"] not in seen]
            seen.update(call["id"] for call in calls)
            turn = {**turn, "tool_calls": calls}
            if not calls:
                turn.pop("tool_calls")
        if not turn.get("content") and not turn.get("tool_calls"):
            continue
        close_pending()
        pending.update((call["id"], call) for call in turn.get("tool_calls", []))
        result.append(turn)
    close_pending()
    return result


def diagnosis_call_ids(row):
    for call in history_list(protocol_field(row, "tool_calls")) or []:
        if (
            isinstance(call, dict)
            and isinstance(call.get("function"), dict)
            and call["function"].get("name") == "publish_alert_diagnosis"
        ):
            yield str(call.get("id") or "")


def no_card_call_id(row):
    """只为无卡片的监控回执放行正文。缺回执或无法解析时保留诊断保护。"""
    if row.get("role") != "tool" or not (call_id := protocol_field(row, "tool_call_id")):
        return None
    result = row.get("content")
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except (ValueError, RecursionError):
            return None
    if not isinstance(result, dict) or result.get("card_count") or result.get("components"):
        return None
    if result.get("error") or result.get("status") in (
        "running",
        "no_precomputed_analysis",
        "analysis_task_missing",
        "alert_analysis_failed",
        "alert_analysis_timeout",
        "alert_analysis_upstream_error",
        "incident_permission_denied",
        "incident_authorization_unavailable",
    ):
        return str(call_id)
    return None


def is_unreferenced_diagnosis(row):
    # 旧版固定回复可能没有任何工具或卡片引用。
    extra = (row.get("property") or {}).get("extra") or {}
    return not extra.get(GENERATIVE_UI_EXTRA_KEY) and is_diagnosis_scope_reply(row.get("content"))


def _authorize_model_turn(records, access, *, diagnosis_called=False) -> tuple[bool, list[dict]]:
    """整轮核验展示引用权限，并一并返回已授权的展示记录供模型历史恢复摘要（零额外查询开销）。"""
    verified = False
    pending = set()
    seen = set()
    authorized_pubs: list[dict] = []
    for row in records:
        role = str(row.get("role") or "").removeprefix("hidden-")
        if role not in ("assistant", "ai", "pause", "tool"):
            continue
        prop = row.get("property") or {}
        turn_id = str(prop.get("turn_id") or "")
        # 无卡回执只能解除同轮同一调用的保护。缺失、乱序和重复的回执不能作为凭证。
        if role == "tool":
            key = (turn_id, str(protocol_field(row, "tool_call_id") or ""))
            if key in pending and no_card_call_id(row) == key[1]:
                pending.remove(key)
            elif key in seen or row.get("name") == "publish_alert_diagnosis":
                diagnosis_called = True
        else:
            if row.get("name") == "publish_alert_diagnosis":
                diagnosis_called = True
            for call_id in diagnosis_call_ids(row):
                key = (turn_id, call_id)
                if not call_id or key in seen:
                    diagnosis_called = True
                pending.add(key)
                seen.add(key)
        extra = prop.get("extra") or {}
        refs = history_list(extra.get(GENERATIVE_UI_EXTRA_KEY))
        if GENERATIVE_UI_EXTRA_KEY in extra:
            if not isinstance(refs, list) or not refs:
                return False, []
            authorized, diagnosis = access.authorized(refs, turn_id=prop.get("turn_id"))
            if not authorized:
                return False, []
            verified |= diagnosis
            authorized_pubs.extend(authorized)
    ok = verified or not (diagnosis_called or pending)
    return ok, (authorized_pubs if ok else [])


def can_use_model_turn(records, access, *, diagnosis_called=False):
    """工具结果与自由表述可能先于卡片引用出现，必须整轮核验后才能交给模型。"""
    return _authorize_model_turn(records, access, diagnosis_called=diagnosis_called)[0]


def _parse_staged_tool_payload(row) -> dict | None:
    if str(row.get("role") or "").removeprefix("hidden-") != "tool":
        return None
    raw = row.get("content")
    parsed = None
    if isinstance(raw, dict):
        parsed = raw
    elif isinstance(raw, str) and raw.startswith("{"):
        try:
            candidate = json.loads(raw)
            if isinstance(candidate, dict):
                parsed = candidate
        except ValueError:
            parsed = None
    return parsed if isinstance(parsed, dict) and parsed.get("status") == "staged" else None


def _extract_receipt_publication_ids(parsed: dict) -> tuple[bool, list[str]]:
    has_id_field = "publication_ids" in parsed or "publication_id" in parsed
    if not has_id_field:
        return False, []
    raw_ids = parsed.get("publication_ids")
    if not isinstance(raw_ids, list):
        raw_ids = [parsed["publication_id"]] if isinstance(parsed.get("publication_id"), str) else []
    unique_ids: list[str] = []
    seen: set[str] = set()
    for item in raw_ids:
        if not isinstance(item, str):
            continue
        pid = item.strip()
        if pid and pid not in seen:
            seen.add(pid)
            unique_ids.append(pid)
    return True, unique_ids


def _strip_internal_staged_fields(parsed: dict) -> dict:
    return {k: v for k, v in parsed.items() if k not in ("publication_ids", "publication_id")}


def _attach_shown_evidence_to_turn(
    records,
    authorized_pubs: list[dict],
    access=None,
    *,
    budget: int = _MAX_SHOWN_EVIDENCE_CHARS,
) -> tuple[list, int]:
    if not authorized_pubs or budget <= 0:
        return list(records), 0
    staged_rows = [(idx, parsed) for idx, row in enumerate(records) if (parsed := _parse_staged_tool_payload(row))]
    if not staged_rows:
        return list(records), 0

    # 先对整轮全部已绑定展示记录做统一二次资源复核，避免跨回执或字符预算截断漏剥推导长文。
    turn_allow_derivation = not any(
        not _check_panel_resource_permission(pub, access) for pub in authorized_pubs if isinstance(pub, dict)
    )

    pub_by_id: dict[str, dict] = {}
    for pub in authorized_pubs:
        if not isinstance(pub, dict):
            continue
        pid = str(pub.get("publication_id") or "").strip()
        if pid and pid not in pub_by_id:
            pub_by_id[pid] = pub

    matched_by_row: dict[int, list[dict]] = {}
    claimed_ids: set[str] = set()
    legacy_rows: list[tuple[int, dict]] = []
    for idx, parsed in staged_rows:
        has_ids, pids = _extract_receipt_publication_ids(parsed)
        if has_ids:
            row_pubs = [pub_by_id[pid] for pid in pids if pid in pub_by_id]
            claimed_ids.update(pid for pid in pids if pid in pub_by_id)
            if row_pubs:
                matched_by_row[idx] = row_pubs
        else:
            legacy_rows.append((idx, parsed))

    if legacy_rows:
        remaining_pubs = [
            pub
            for pub in authorized_pubs
            if isinstance(pub, dict) and str(pub.get("publication_id") or "").strip() not in claimed_ids
        ]
        for idx, parsed in legacy_rows:
            if not remaining_pubs:
                break
            expected_count = max(1, int(parsed.get("card_count") or 1))
            comps = [str(c) for c in (parsed.get("components") or ()) if isinstance(c, str) and c]
            matched: list[dict] = []
            if comps:
                leftover: list[dict] = []
                for pub in remaining_pubs:
                    if len(matched) < expected_count and str(pub.get("component") or "") in comps:
                        matched.append(pub)
                    else:
                        leftover.append(pub)
                remaining_pubs = leftover
            else:
                matched = remaining_pubs[:expected_count]
                remaining_pubs = remaining_pubs[expected_count:]
            if matched:
                matched_by_row[idx] = matched

    # 优先保障包含尚未分配过的展示对象的回执获得预算，防止同轮重复发布 A 后挤占后续新对象 B 的摘要额度。
    emitted_pub_keys: set[str] = set()
    primary_order: list[tuple[int, dict]] = []
    duplicate_order: list[tuple[int, dict]] = []
    for idx, parsed in staged_rows:
        row_pubs = matched_by_row.get(idx)
        if not row_pubs:
            continue
        row_keys = [str(pub.get("publication_id") or "").strip() or f"anon:{id(pub)}" for pub in row_pubs]
        if any(k not in emitted_pub_keys for k in row_keys):
            primary_order.append((idx, parsed))
            emitted_pub_keys.update(row_keys)
        else:
            duplicate_order.append((idx, parsed))

    turn_limit = min(_MAX_SHOWN_EVIDENCE_CHARS, budget)
    updates: dict[int, str] = {}
    used_chars = 0
    for idx, parsed in [*primary_order, *duplicate_order]:
        if used_chars >= turn_limit:
            break
        digest = summarize_authorized_publications(
            matched_by_row[idx],
            access=access,
            max_chars=max(0, turn_limit - used_chars),
            allow_derivation=turn_allow_derivation,
        )
        if digest:
            used_chars += len(json.dumps(digest, ensure_ascii=False, separators=(",", ":")))
            updates[idx] = json.dumps(
                {**_strip_internal_staged_fields(parsed), "shown_evidence": digest},
                ensure_ascii=False,
            )

    if not updates:
        return list(records), 0
    return [
        ({**row, "content": updates[idx]} if idx in updates else row) for idx, row in enumerate(records)
    ], used_chars


def _model_history(records, access):
    segments: list[tuple[list, dict | None]] = []
    start = 0
    for index, row in enumerate(records):
        if row.get("role") not in ("user", "user-image", "hidden-user", "hidden"):
            continue
        segments.append((list(records[start:index]), row))
        start = index + 1
    segments.append((list(records[start:]), None))

    authorized_segments: list[tuple[bool, list[dict]]] = [
        _authorize_model_turn(seg_records, access) for seg_records, _ in segments
    ]

    # 仅向最近 _MAX_SHOWN_EVIDENCE_TURNS 轮注入已展示摘要，并遵守跨轮总字符上限（最新轮优先）。
    turn_budgets: dict[int, int] = {}
    remaining_total = _MAX_TOTAL_SHOWN_EVIDENCE_CHARS
    kept_turns = 0
    for seg_idx in range(len(segments) - 1, -1, -1):
        ok, pubs = authorized_segments[seg_idx]
        if not ok or not pubs:
            continue
        if kept_turns >= _MAX_SHOWN_EVIDENCE_TURNS or remaining_total <= 0:
            break
        turn_budgets[seg_idx] = min(_MAX_SHOWN_EVIDENCE_CHARS, remaining_total)
        kept_turns += 1

    enriched_by_idx: dict[int, list] = {}
    for seg_idx in sorted(turn_budgets.keys(), reverse=True):
        if remaining_total <= 0:
            break
        seg_records = segments[seg_idx][0]
        _, pubs = authorized_segments[seg_idx]
        enriched, spent = _attach_shown_evidence_to_turn(
            seg_records,
            pubs,
            access=access,
            budget=min(_MAX_SHOWN_EVIDENCE_CHARS, remaining_total),
        )
        enriched_by_idx[seg_idx] = enriched
        remaining_total -= spent

    for seg_idx, (seg_records, user_row) in enumerate(segments):
        ok, _ = authorized_segments[seg_idx]
        if ok:
            yield from enriched_by_idx.get(seg_idx, seg_records)
        else:
            # 一并丢弃调用参数与工具结果，避免 repair_tool_pairs 恢复未授权的调用。
            yield from (row for row in seg_records if row.get("role") in ("system", "hidden-system"))
            yield {"role": "assistant", "content": "请重新查询告警分析以确认关联范围。"}
        if user_row is not None:
            yield user_row


def _checked_turn(records, access):
    yield from _model_history(records, access)


def find_latest_user_record(records):
    for record in reversed(records or ()):
        if not isinstance(record, dict):
            continue
        role = str(record.get("role") or "").removeprefix("hidden-")
        if role in ("user", "user-image", "hidden"):
            return record
    return None


def convert_session_context(records, *, session_code="", username="", bk_biz_id=None):
    system_parts, turns, binary_flags = [], [], []
    access = HistoryPublicationAccess(session_code, username, bk_biz_id)
    for record in _model_history(records or [], access):
        role = str(record.get("role") or "").removeprefix("hidden-")
        role = {"ai": "assistant", "pause": "assistant", "hidden": "user", "user-image": "user"}.get(role, role)
        raw_content = record.get("content")
        if isinstance(raw_content, list):
            from ai_agent.services.whale_capabilities import extract_plain_text

            content = extract_plain_text(raw_content)
            has_binary = any(isinstance(b, dict) and b.get("type") != "text" for b in raw_content)
        else:
            content = raw_content or ""
            has_binary = False
        if role == "system":
            if content:
                system_parts.append(content)
        elif role in ("user", "assistant"):
            if role == "assistant" and is_unreferenced_diagnosis(record):
                content = "请重新查询告警分析以确认关联范围。"
            elif role == "assistant" and isinstance(content, str):
                content = _scrub_assistant_history_text(content)
            turn = {"role": role, "content": content}
            if role == "assistant" and (calls := normalize_tool_calls(record)):
                turn["tool_calls"] = calls
            if content or has_binary or turn.get("tool_calls"):
                turns.append(turn)
                binary_flags.append(bool(role == "user" and has_binary))
        elif role == "tool" and (call_id := protocol_field(record, "tool_call_id")):
            if isinstance(content, str) and (staged := _parse_staged_tool_payload(record)):
                content = json.dumps(_strip_internal_staged_fields(staged), ensure_ascii=False)
            turns.append({"role": "tool", "tool_call_id": str(call_id), "content": content})
            binary_flags.append(False)
    for index in range(len(turns) - 1, -1, -1):
        if turns[index]["role"] == "user":
            prior_turns = []
            for idx, item in enumerate(turns[:index]):
                if item["role"] == "user" and not item.get("content") and binary_flags[idx]:
                    prior_turns.append({**item, "content": "[用户在本轮上传了图片或附件]"})
                else:
                    prior_turns.append(item)
            return "\n".join(system_parts) or None, repair_tool_pairs(prior_turns), turns[index]["content"]
    raise ValueError("会话中没有用户消息")

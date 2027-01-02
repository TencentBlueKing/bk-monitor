"""One-hop first-party in-process alert evidence pack for Monitor XiaoJing MCP Anywhere."""

from __future__ import annotations

import inspect
import json
import logging
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any

import promql_parser
from django.conf import settings
from django.db import close_old_connections
from rest_framework.exceptions import PermissionDenied, ValidationError

from ai_agent.services.alert_diagnosis_cards import (
    MAX_JSON_DECODE_LEN,
    ROUTE_PARAMETER,
    decode_json_containers,
    load_and_project_alert_diagnosis,
    sanitize_apply_url,
)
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
from ai_agent.services.tool_presentation import is_sensitive_key, sanitize_value
from ai_whale.mcp.alert_graph import authorize_graph_query, read_authorized_alert_graph, verify_query_alert
from ai_whale.mcp.contracts import (
    ALERT_ID_RE,
    SCHEMA_VERSION,
    TRACE_ID_RE,
    build_trace_web_url,
    build_web_url,
    format_shanghai_iso,
    parse_monitor_web_url,
    sanitize_untrusted_text,
)
from ai_whale.mcp.identity import (
    AuthorizationUnavailable,
    WhaleActor,
    authorize_business_id,
    authorize_incident_view,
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
    "event.category",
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


_JSON_IN_TEXT = re.compile(r"""[\[{]\s*["'{\[]""")
# Allow colons inside cluster values (host:port) but not in bare bracketed key/value text.
_DESCRIPTION_CONTAINER = re.compile(r"\{|\[(?![-\w. /]*(?:\([-\w. :/]+\)[-\w. /]*)*\])")
_ENTITY_PLACEHOLDER_RE = re.compile(
    r"\$\{(?:APMService|BcsCluster|BcsNamespace|BcsWorkload|BcsService|BcsPod|K8sPod|BkNodeHost|Alert|Strategy):"
    r"([^{}\[\]\"'`<>=\r\n]{1,160})\}"
)
_WORKSPACE_VERSION_PARAM_RE = re.compile(r"\?workspace_version_id=\d+&|(?:\?|&)workspace_version_id=\d+\b")
_PAIRED_BOLD_OR_CODE_RE = re.compile(r"`[^`\r\n]+`|(?<![\\*a-zA-Z0-9_])\*\*(?!\s)([^*\r\n]+?)(?<![\\\s])\*\*(?!\*)")


def _unwrap_entity_placeholders(text: str) -> str:
    """Unwrap structured UI entity chips (`${APMService:foo}`) while leaving JSON/PromQL braces untouched."""
    if "workspace_version_id=" in text:
        text = _WORKSPACE_VERSION_PARAM_RE.sub(lambda m: "?" if m.group(0).endswith("&") else "", text)
    if "${" not in text:
        return text
    return _ENTITY_PLACEHOLDER_RE.sub(r"\1", text)


def _unwrap_card_markdown(text: str) -> str:
    text = _unwrap_entity_placeholders(text)
    if "**" not in text:
        return text
    return _PAIRED_BOLD_OR_CODE_RE.sub(lambda m: m.group(1) if m.group(1) is not None else m.group(0), text)


def _sanitize_alert_description(value: Any, *, max_length: int = 300) -> str:
    if not isinstance(value, str):
        return ""
    if len(value) > MAX_JSON_DECODE_LEN and ("{" in value or "[" in value):
        return ""
    # parse_cluster emits [key(value)-key(value)] without escaping the values. A closing
    # parenthesis can itself be part of the secret. Omit descriptions with sensitive keys
    # or embedded containers whose boundaries cannot be recovered from this format.
    if re.search(r"\([^()]*[\[{]", value):
        return ""
    for part in re.finditer(r"[^()\[\]]+", value):
        if not value.startswith("(", part.end()):
            continue
        key = part.group().strip()
        words = key.rsplit(maxsplit=1)
        if is_sensitive_key(key, dotted_keys=True) or (
            len(words) == 2 and is_sensitive_key(words[-1], dotted_keys=True)
        ):
            return ""
    return _sanitize_evidence_text(value, max_length=max_length, container_pattern=_DESCRIPTION_CONTAINER)


def _redacted_json(value: dict | list) -> str:
    return json.dumps(sanitize_value(value, dotted_keys=True), ensure_ascii=False, separators=(",", ":"))


def _sanitize_evidence_text(value: Any, *, max_length: int = 160, container_pattern: re.Pattern = _JSON_IN_TEXT) -> str:
    """Redact structured fields and free-text credentials before display filtering and truncation."""
    if value is None:
        return ""
    if isinstance(value, str):
        value = _unwrap_entity_placeholders(ROUTE_PARAMETER.sub(r":\1", value))
        # A diagnostic message can have a label before its JSON body. Never echo an
        # ambiguous fragment if the remaining text is not one complete document.
        if marker := container_pattern.search(value):
            if len(value) > MAX_JSON_DECODE_LEN:
                return ""
            decoded = decode_json_containers(value[marker.start() :])
            if not isinstance(decoded, dict | list):
                return ""
            value = value[: marker.start()] + _redacted_json(decoded)
    return sanitize_untrusted_text(sanitize_value(value, dotted_keys=True), max_length=max_length)


def _sanitize_dimensions_map(
    raw_map: dict[Any, Any], *, key_max_length: int = 64, value_max_length: int = 120
) -> dict[str, str]:
    """Preserve dimension key context and fail-closed redact JSON containers across all nesting levels."""
    decoded: dict[str, Any] = {}
    for raw_key, raw_val in raw_map.items():
        if raw_key is None:
            continue
        key_str = str(raw_key).strip()
        if not key_str:
            continue
        decoded[key_str] = decode_json_containers(raw_val)
    redacted = sanitize_value(decoded, dotted_keys=True)
    clean: dict[str, str] = {}
    for key_str, val in redacted.items():
        display_val = (
            json.dumps(val, ensure_ascii=False, separators=(",", ":")) if isinstance(val, dict | list) else val
        )
        clean_key = _sanitize_evidence_text(key_str, max_length=key_max_length)
        if clean_key:
            clean[clean_key] = sanitize_untrusted_text(display_val, max_length=value_max_length)
    return clean


def _translate_alert_category(raw_category: Any, raw_display: Any = None) -> str:
    if isinstance(raw_display, str) and raw_display.strip():
        return _sanitize_evidence_text(raw_display, max_length=64)
    code = str(raw_category or "").strip()
    if not code:
        return ""
    try:
        from django.utils.translation import gettext as _
        from fta_web.alert.handlers.translator import CategoryTranslator

        translated = CategoryTranslator().translate([code]).get(code)
        translated_text = str(translated or "").strip()
        fallback_other = str(_("其他-其他"))
        if translated_text and (translated_text not in {"其他-其他", fallback_other} or code == "other_rt"):
            return _sanitize_evidence_text(translated_text, max_length=64)
    except Exception:
        pass
    return _sanitize_evidence_text(code, max_length=64)


def _make_captured_user(actor: WhaleActor) -> CapturedUserContext:
    from api.bk_incident.user_auth import extract_gateway_user_auth
    from bkmonitor.utils.request import get_request

    req = get_request(peaceful=True)
    req_user = getattr(req, "user", None) if req is not None else None
    req_username = str(getattr(req_user, "username", "") or "").strip()
    auth_map = extract_gateway_user_auth(req) if (req is not None and req_username == actor.username) else {}
    return CapturedUserContext(
        user=actor.user,
        username=actor.username,
        tenant_id=actor.tenant_id,
        gateway_user_auth=auth_map or None,
    )


def _sanitize_workspace_evidence_pack(ws_ev: dict[str, Any]) -> dict[str, Any]:
    """Sanitize Workspace read-only records for safe MCP evidence-pack serialization."""
    clean_records: list[dict[str, Any]] = []
    for row in ws_ev.get("records") or ():
        if not isinstance(row, dict):
            continue
        item: dict[str, Any] = {
            k: row[k]
            for k in (
                "workspace_id",
                "record_id",
                "record_version",
                "reference_only",
                "links_complete",
                "clue_only",
                "links",
                "source",
            )
            if k in row
        }
        for text_key, limit in (
            ("kind", 32),
            ("schema_ref", 128),
            ("publication", 32),
            ("summary", 400),
            ("usage_constraint", 160),
        ):
            if isinstance(row.get(text_key), str) and row[text_key]:
                clean_val = _sanitize_evidence_text(row[text_key], max_length=limit)
                if clean_val:
                    item[text_key] = clean_val
        clean_records.append(item)
    out: dict[str, Any] = {
        "status": "ok" if clean_records else "empty",
        "records": clean_records,
        "next_before": ws_ev.get("next_before") if type(ws_ev.get("next_before")) is int else None,
    }
    if isinstance(ws_ev.get("subject"), dict):
        out["subject"] = dict(ws_ev["subject"])
    return out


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

    raw_dimensions: dict[str, Any] = {}
    for row in raw.get("dimensions") or []:
        if isinstance(row, dict) and row.get("key") is not None:
            raw_dimensions[str(row["key"])] = row.get("value")
    dimensions = _sanitize_dimensions_map(raw_dimensions, key_max_length=64, value_max_length=120)

    def _tri_bool(field: str) -> bool | None:
        val = raw.get(field, getattr(alert_doc, field, None))
        return val if isinstance(val, bool) else None

    description = _sanitize_alert_description(raw.get("description"))
    raw_event = getattr(alert_doc, "event", None)
    category_display = _translate_alert_category(
        raw.get("category") or getattr(raw_event, "category", None),
        raw.get("category_display"),
    )

    return {
        "alert_id": alert_id,
        "bk_biz_id": bk_biz_id,
        "alert_name": _sanitize_evidence_text(
            raw.get("alert_name") or getattr(alert_doc, "alert_name", ""), max_length=160
        ),
        **({"category": category_display} if category_display else {}),
        **({"description": description} if description else {}),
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
        "name": _sanitize_evidence_text(raw.get("name"), max_length=120),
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


_NUMBERED_PREFIX_RE = re.compile(r"^\s*\d+(?:\.(?!\d)|[、)）])\s*")
_SOURCE_LABELS = frozenset({"数据来源", "结论来源", "受限证据"})
_SUGGESTION_LABELS = frozenset({"处理建议"})
_CONCLUSION_LABELS = frozenset({"告警原因", "关联故障结论", "故障结论", "故障根因"})
_CONCLUSION_METADATA = frozenset({"告警问题", "分析范围", "数据范围", "分析方式", "已核验关联告警", "恢复中"})
_PROMQL_LABEL = re.compile(r'[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*(=~|!~|!=|=)[ \t]*("(?:[^"\\\r\n]|\\.)*")[ \t]*([,}])')
_PROMQL_QUOTED = r"""(?:"(?:[^"\\\r\n]|\\.)*"|(?<!\w)'(?:[^'\\\r\n]|\\.)*')"""
_PROMQL_ARGUMENT = re.compile(rf"(?:{_PROMQL_QUOTED}|`[^`\r\n]*`)")
_PROMQL_REGEX_TOKEN = re.compile(r"\||\[[\w^.:+ -]+\]|\{[0-9]+(?:,[0-9]*)?\}")
_PROMQL_LABEL_NAME = r"(?:label_replace|label_join|sort_by_label(?:_desc)?)"
_PROMQL_LABEL_CALL = rf"{_PROMQL_LABEL_NAME}[ \t]*\("
_PROMQL_LABEL_START = re.compile(rf"(?<![A-Za-z0-9_]){_PROMQL_LABEL_NAME}(?=[ \t\r\n]*\()")
_PROMQL_CALL_TOKEN = re.compile(
    rf"""(?P<quoted>{_PROMQL_ARGUMENT.pattern})|(?P<newline>(?:#[^\r\n]*)?[\r\n][ \t\r\n]*)|[()#'"`]"""
)
_PROMQL_ARGUMENTS = re.compile(
    rf"(?P<arguments>,[ \t]*{_PROMQL_ARGUMENT.pattern}(?:[ \t]*,[ \t]*{_PROMQL_ARGUMENT.pattern})*)(?=[ \t]*\))"
)
_SUGGESTION_BOUNDARY = re.compile(
    rf"[\r\n(),]|(?P<label_call>(?<![A-Za-z0-9_]){_PROMQL_LABEL_CALL})|"
    r"(?<=[\w:)}])[ \t]*(?P<window>\[[ \t]*[0-9][0-9.smhdwy \t]*(?::[a-zA-Z0-9.: \t-]*)?\])(?!\()|"
    + _DESCRIPTION_CONTAINER.pattern
)
_SUGGESTION_LIMIT = 600
_QUERY_SUGGESTION_LIMIT = 800
# Bound parser calls for ambiguous prose, even on lines containing many short words.
_MAX_QUERY_BOUNDARIES = 8
# A colon can introduce a function without whitespace, but can also be part of a metric name.
_PROSE_BOUNDARY = re.compile(rf"[^\x00-\x7f]+|[,;!?]+|[.:](?=\s|$)|:(?={_PROMQL_LABEL_CALL})|\s+")
# Match quoted query arguments as a unit so their contents never become step separators.
_STEP_TOKEN = re.compile(rf"(?P<quoted>{_PROMQL_QUOTED})|--?>|→")


def _safe_query_literal(value: str, *, regex: bool) -> bool:
    """Check display safety without rewriting the original literal."""
    plain = _PROMQL_REGEX_TOKEN.sub("", value) if regex else value
    # Ignore literal arrows and repeated spaces for the display check only.
    plain = re.sub(" +", " ", plain.replace("->", "→"))
    return "](" not in value and sanitize_untrusted_text(plain, max_length=len(plain)) == plain


def _safe_selector_value(key: str, op: str, value: str) -> str:
    """Preserve regex syntax only in validated matchers. Never rewrite a pattern silently."""
    assignment = f"{key}={value}"
    if is_sensitive_key(key) or sanitize_value(assignment) != assignment:
        return '"[REDACTED]"'
    if r"\"" in value or not _safe_query_literal(value, regex=op in {"=~", "!~"}):
        return '"[REDACTED]"'
    return value


def _suggestion_selector(text: str, start: int) -> tuple[str, int] | None:
    """Accept only a complete, single-line PromQL selector, never a partial JSON object."""
    if text[start] != "{":
        return None
    pos = start + 1
    labels = []
    while match := _PROMQL_LABEL.match(text, pos):
        key, op, value, end = match.groups()
        labels.append(f"{key}{op}{_safe_selector_value(key, op, value)}")
        pos = match.end()
        if end == "}":
            return "{" + ",".join(labels) + "}", pos
    return None


def _suggestion_text(chunk: str) -> str:
    if not chunk or chunk.isspace():
        return " " if chunk else ""
    # Apply the limit only after removing numbering and joining the full expression.
    clean = sanitize_untrusted_text(chunk, max_length=len(chunk))
    return (" " if chunk[0].isspace() else "") + clean + (" " if chunk[-1].isspace() else "")


def _valid_suggestion_comparison(line: str) -> bool:
    """Require one complete PromQL expression covering all angle brackets in this step."""
    operators = [i for i, char in enumerate(line) if char in "<>"]
    starts, ends = [], []
    for match in _PROSE_BOUNDARY.finditer(line):
        # Whitespace alone cannot terminate an expression before another operand or operator.
        if match.end() < operators[0] and (not match.group().isspace() or line[match.start() - 1].isalpha()):
            starts.append(match.end())
        elif match.start() > operators[-1] and (not match.group().isspace() or line[match.end()].isalpha()):
            ends.append(match.start())
    # Always try the entire line, then boundaries near the operators so long instructions
    # do not use up the budget. Use the parser only for validation to keep the query spelling.
    for start in [0, *starts[-_MAX_QUERY_BOUNDARIES:]]:
        for end in [len(line), *ends[:_MAX_QUERY_BOUNDARIES]]:
            try:
                promql_parser.parse(line[start:end])
            except ValueError:
                continue
            return True
    return False


def _suggestion_steps(text: str) -> list[str]:
    """Split only on normalized arrows, never on operators joined by display sanitization."""
    if "→" not in text:
        return [text]
    steps = []
    start = 0
    for match in _STEP_TOKEN.finditer(text):
        if match[0] == "→":
            steps.append(text[start : match.start()])
            start = match.end()
    steps.append(text[start:])
    return steps


def _suggestion_line(parts: list[str], has_query: bool) -> str:
    """Even positions are plain text, interleaved with checked query fragments or redacted JSON."""
    # Normalize step separators before detecting comparisons. In particular, '<-' can be
    # a real comparison against a negative operand and must not be rewritten.
    for index in range(0, len(parts), 2):
        if "->" in parts[index]:
            parts[index] = _STEP_TOKEN.sub(lambda match: match["quoted"] or "→", parts[index])
    # A comparison on a bare metric has neither a selector nor a window. Protect its operators
    # before the plain-text sanitizer strips them, and validate them after redaction.
    plain = "".join(parts[::2])
    comparison = "<" in plain or ">" in plain
    if comparison:
        # A comment can hide an operator in the same step. A previous step may contain a number like #2.
        for step in _suggestion_steps(plain):
            comment = step.lstrip(" #*").partition("#")[2]
            if "<" in comment or ">" in comment:
                return ""
        has_query = True
    for index in range(0, len(parts), 2):
        # Redact the whole fragment before separating operators from display text.
        # A '*' on either side of a selector is not a Markdown bullet.
        chunk = sanitize_value(parts[index])
        if has_query:
            parts[index] = re.sub(r"[^*<>]+", lambda m: _suggestion_text(m.group()), chunk)
        else:
            parts[index] = _suggestion_text(chunk)
    line = _NUMBERED_PREFIX_RE.sub("", "".join(parts).lstrip(" #*")).strip()
    if not comparison:
        line = line.rstrip(" #*")
    if has_query and len(line) > _QUERY_SUGGESTION_LIMIT:
        return "查询建议过长，已省略。"
    if not has_query and len(line) > _SUGGESTION_LIMIT:
        return line[: _SUGGESTION_LIMIT - 1] + "…"
    if "<" in line or ">" in line:
        # Tags can span step boundaries and can also parse as chained comparisons.
        if re.search(r"<[a-zA-Z!/][^<>]*>", line):
            return ""
        for step in _suggestion_steps(line):
            if ("<" in step or ">" in step) and not _valid_suggestion_comparison(step.strip()):
                return ""
    return line


def _multiline_label_call(text: str, start: int) -> tuple[str, int] | None:
    """Fold only layout whitespace in a complete call. A line comment ends at its newline."""
    depth = 0
    parts = []
    pos = start
    for token in _PROMQL_CALL_TOKEN.finditer(text, start, start + MAX_JSON_DECODE_LEN):
        if token["quoted"]:
            continue
        if token["newline"]:
            parts.append(text[pos : token.start()])
            pos = token.end()
        elif token[0] == "(":
            depth += 1
        elif token[0] == ")":
            depth -= 1
            if depth:
                continue
            if not parts:
                return None
            # Never join unrelated instructions just because their parentheses balance.
            try:
                promql_parser.parse(text[start : token.end()])
            except ValueError:
                return None
            parts.append(text[pos : token.end()])
            return " ".join(parts), token.end()
        else:
            return None  # Unclosed quote or comment.
    return None


def _join_multiline_label_calls(text: str) -> str:
    """Keep function arguments together for the normal selector, window and redaction checks."""
    if "\n" not in text and "\r" not in text:
        return text
    parts = []
    pos = 0
    for match in _PROMQL_LABEL_START.finditer(text):
        if match.start() < pos:
            continue
        if not (call := _multiline_label_call(text, match.start())):
            continue
        parts.append(text[pos : match.start()])
        folded, pos = call
        parts.append(folded)
    parts.append(text[pos:])
    return "".join(parts)


def _next_suggestion_boundary(text: str, pos: int, calls: list[bool]) -> re.Match[str] | None:
    """Protect quoted arguments only in the enclosing PromQL label function, never in prose lists."""
    for marker in _SUGGESTION_BOUNDARY.finditer(text, pos):
        if marker["label_call"] or marker[0] == "(":
            calls.append(bool(marker["label_call"]))
        elif marker[0] == ")":
            if calls:
                calls.pop()
        elif marker[0] == ",":
            # Consume the whole suffix before regex characters can be mistaken for windows or JSON.
            if calls and calls[-1] and (arguments := _PROMQL_ARGUMENTS.match(text, marker.start())):
                return arguments
        else:
            return marker
    return None


def _suggestion_lines(text: str) -> list[str]:
    """Sanitize prose and JSON separately from PromQL, including multiline JSON."""
    text = _unwrap_entity_placeholders(text)
    if len(text) > MAX_JSON_DECODE_LEN and _DESCRIPTION_CONTAINER.search(text):
        return []
    text = _join_multiline_label_calls(ROUTE_PARAMETER.sub(r":\1", text)) + "\n"
    lines = []
    parts = []
    has_query = False
    invalid_query = False
    pos = 0
    calls: list[bool] = []
    decoder = json.JSONDecoder()
    while marker := _next_suggestion_boundary(text, pos, calls):
        parts.append(text[pos : marker.start()])
        if marker.group() in ("\r", "\n"):
            if not invalid_query and (line := _suggestion_line(parts, has_query)):
                lines.append(line)
            parts.clear()
            calls.clear()
            has_query = invalid_query = False
            pos = marker.end()
            continue
        if marker.lastgroup == "arguments":
            arguments = marker[0]
            has_query = True
            # Keep raw string contents, but do not expose Markdown delimiters in tool output.
            if "`" in arguments:
                arguments = _PROMQL_ARGUMENT.sub(
                    lambda m: json.dumps(m[0][1:-1], ensure_ascii=False) if m[0].startswith("`") else m[0], arguments
                )
            if sanitize_value(arguments) != arguments or not _safe_query_literal(arguments, regex=True):
                invalid_query = True
            parts.append(arguments)
            pos = marker.end()
            continue
        if window := marker.group("window"):
            has_query = True
            try:
                promql_parser.parse("up" + window)
            except ValueError:
                invalid_query = True
            parts.append(marker.group())
            pos = marker.end()
            continue
        if selector := _suggestion_selector(text, marker.start()):
            labels, pos = selector
            has_query = True
            parts.append(labels)
            continue
        try:
            parsed, end = decoder.raw_decode(text, marker.start())
        except (ValueError, RecursionError):
            # A malformed fragment has no reliable end. Do not expose its inner lines.
            return []
        redacted = _redacted_json(decode_json_containers(parsed, _depth=1))
        parts.append(sanitize_untrusted_text(sanitize_value(redacted), max_length=_QUERY_SUGGESTION_LIMIT + 1))
        pos = end
    return lines


def _is_linked_diagnosis(raw: dict[str, Any], cards: list[Any]) -> bool:
    if str(raw.get("source_type") or "") in {"incident_context", "incident_analysis"}:
        return True
    for card in cards:
        if isinstance(card, dict) and isinstance(card.get("data"), dict) and card["data"].get("variant") == "linked":
            return True
    return False


_PANEL_TOOL_TO_CARD_TYPE = {
    "search_logs": "alert_log",
    "search_spans": "alert_trace",
}
_PANEL_NAME_TO_CARD_TYPE = {
    "log": "alert_log",
    "trace": "alert_trace",
}


def _accepts_keyword_arg(fn: Any, arg_name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == arg_name:
            return True
    return False


def _make_diagnosis_resource_permission(
    actor: WhaleActor | None,
    bk_biz_id: int | None,
    alert_id: str,
) -> tuple[Any, dict[str, tuple[str, dict[str, Any]]]]:
    """Build a `resource_permission` callback for `load_and_project_alert_diagnosis` sharing panel IAM results."""
    cache: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
    pre_omitted: dict[str, tuple[str, dict[str, Any]]] = {}

    def check_panel(card_type: str, scope: Any) -> tuple[str, dict[str, Any]]:
        ctx = scope if isinstance(scope, dict) else {}
        key = (card_type, json.dumps(ctx, sort_keys=True, ensure_ascii=False, default=str))
        if key not in cache:
            cache[key] = _authorize_diagnosis_panel_detail(actor, bk_biz_id, alert_id, card_type, ctx)
        return cache[key]

    def resource_permission(tool_name: str, scope: Any) -> Any:
        card_type = _PANEL_TOOL_TO_CARD_TYPE.get(str(tool_name or ""))
        if not card_type:
            return {"decision": "authorization_unavailable", "resource_verified": False}
        bucket, detail = check_panel(card_type, scope)
        if bucket == "allowed":
            return "granted"
        pre_omitted[card_type] = (bucket, detail)
        res = detail.get("resource") if isinstance(detail.get("resource"), dict) else {}
        raw_id = res.get("index_set_id") if card_type == "alert_log" else res.get("app_name")
        verified_id = "" if raw_id is None or isinstance(raw_id, bool) else str(raw_id).strip()
        decision_val = (
            "unsupported_log_index_set"
            if bucket == "unsupported"
            else ("permission_denied" if bucket == "denied" else "authorization_unavailable")
        )
        return {
            "decision": decision_val,
            "resource_verified": bool(verified_id),
            "resource_id": verified_id,
            "action_id": str(detail.get("action_id") or ""),
            "apply_url": str(detail.get("apply_url") or ""),
        }

    resource_permission.check_panel = check_panel  # type: ignore[attr-defined]
    return resource_permission, pre_omitted


def _authorize_diagnosis_panel_detail(
    actor: WhaleActor | None,
    bk_biz_id: int | None,
    alert_id: str,
    card_type: str,
    query_context: Any,
) -> tuple[str, dict[str, Any]]:
    """Return (decision_bucket, structured_detail) where bucket is allowed|denied|unsupported|unavailable|unscoped."""
    if card_type in {"alert_conclusion", "alert_dimension", "report", "diagnosis"}:
        return "allowed", {}
    unscoped_detail = {"reason": "unscoped", "action_id": "", "resource": {}, "apply_url": ""}
    if actor is None or bk_biz_id is None:
        return "unscoped", unscoped_detail
    ctx = query_context if isinstance(query_context, dict) else {}
    default_action = {
        "alert_log": "search_log_v2",
        "alert_trace": "view_apm_application_v2",
        "alert_event": "view_event_v2",
    }.get(card_type, "")
    try:
        if card_type == "alert_trace":
            app_name = ctx.get("app_name")
            if not isinstance(app_name, str) or not app_name.strip() or app_name != app_name.strip():
                return "unscoped", unscoped_detail
            trace_ctx: dict[str, Any] = {"bk_biz_id": bk_biz_id}
            if alert_id:
                trace_ctx["alert_id"] = alert_id
            authorize_observability_tool(actor, bk_biz_id, "get_alert_traces", resource_context=trace_ctx)
            authorize_observability_tool(
                actor, bk_biz_id, "search_spans", resource_context={"bk_biz_id": bk_biz_id, "app_name": app_name}
            )
            return "allowed", {}
        if card_type == "alert_log":
            index_set_id = ctx.get("index_set_id")
            if type(index_set_id) is not int or index_set_id <= 0:
                return "unscoped", unscoped_detail
            rel_ctx: dict[str, Any] = {"bk_biz_id": bk_biz_id}
            if alert_id:
                rel_ctx["alert_id"] = alert_id
            authorize_observability_tool(actor, bk_biz_id, "get_alert_log_relations", resource_context=rel_ctx)
            authorize_observability_tool(
                actor,
                bk_biz_id,
                "search_logs",
                resource_context={"bk_biz_id": bk_biz_id, "index_set_id": index_set_id},
            )
            return "allowed", {}
        if card_type == "alert_event":
            resource_ctx: dict[str, Any] = {"bk_biz_id": bk_biz_id}
            if alert_id:
                resource_ctx["alert_id"] = alert_id
            authorize_observability_tool(actor, bk_biz_id, "get_alert_events", resource_context=resource_ctx)
            return "allowed", {}
    except PermissionDenied as exc:
        reason = str(getattr(exc, "reason", "") or "permission_denied")
        raw_action = getattr(exc, "action_id", "")
        action_id = (
            raw_action.strip()
            if isinstance(raw_action, str) and raw_action.strip()
            else (default_action if reason == "permission_denied" else "")
        )
        raw_res = getattr(exc, "resource", None)
        res_dict = dict(raw_res) if isinstance(raw_res, dict) else {}
        apply_url = sanitize_apply_url(getattr(exc, "apply_url", "")) if reason == "permission_denied" else ""
        bucket = "unsupported" if reason == "unsupported_log_index_set" else "denied"
        return bucket, {
            "reason": reason,
            "action_id": action_id,
            "resource": res_dict,
            "apply_url": apply_url,
        }
    except (AuthorizationUnavailable, Exception):
        return "unavailable", {
            "reason": "authorization_unavailable",
            "action_id": "",
            "resource": {},
            "apply_url": "",
        }
    return "unscoped", unscoped_detail


def _authorize_diagnosis_panel(
    actor: WhaleActor | None,
    bk_biz_id: int | None,
    alert_id: str,
    card_type: str,
    query_context: Any,
) -> str:
    """Return one of 'allowed', 'denied', 'unsupported', 'unavailable', 'unscoped'."""
    return _authorize_diagnosis_panel_detail(actor, bk_biz_id, alert_id, card_type, query_context)[0]


def _card_text_content(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("content")
    return _unwrap_card_markdown(value).strip() if isinstance(value, str) else ""


def _extract_plain_diagnosis_summary(raw: dict[str, Any]) -> str:
    raw_summary = raw.get("summary")
    if isinstance(raw_summary, dict):
        candidate = raw_summary.get("conclusion")
        if isinstance(candidate, str) and candidate.strip():
            return _sanitize_evidence_text(candidate, max_length=500)
        return ""
    if isinstance(raw_summary, str) and raw_summary.strip():
        return _sanitize_evidence_text(raw_summary, max_length=500)
    raw_hint = raw.get("hint")
    if isinstance(raw_hint, str) and raw_hint.strip():
        return _sanitize_evidence_text(raw_hint, max_length=500)
    return ""


def _collect_loader_omitted_panels(
    raw: dict[str, Any],
    pre_omitted_panels: dict[str, tuple[str, dict[str, Any]]] | None,
    *,
    include_traces: bool,
    include_logs: bool,
) -> tuple[dict[str, tuple[str, dict[str, Any]]], bool]:
    """Recover subpanel omissions produced inside `load_and_project_alert_diagnosis(resource_permission=...)`."""
    collected: dict[str, tuple[str, dict[str, Any]]] = {}
    skipped = False
    if pre_omitted_panels:
        for card_type, entry in pre_omitted_panels.items():
            if card_type == "alert_trace" and not include_traces:
                skipped = True
                continue
            if card_type == "alert_log" and not include_logs:
                skipped = True
                continue
            collected[card_type] = entry

    panel_notices = raw.get("panel_notices") if isinstance(raw.get("panel_notices"), list) else []
    for notice in panel_notices:
        if not isinstance(notice, dict):
            continue
        card_type = _PANEL_NAME_TO_CARD_TYPE.get(str(notice.get("panel") or ""))
        if not card_type or card_type in collected:
            continue
        if card_type == "alert_trace" and not include_traces:
            skipped = True
            continue
        if card_type == "alert_log" and not include_logs:
            skipped = True
            continue
        reason = str(notice.get("reason") or "authorization_unavailable")
        bucket = (
            "unsupported"
            if reason == "unsupported_log_index_set"
            else ("denied" if reason == "permission_denied" else "unavailable")
        )
        collected[card_type] = (
            bucket,
            {
                "reason": reason,
                "action_id": str(notice.get("action_id") or "") if reason == "permission_denied" else "",
                "resource": {},
                "apply_url": sanitize_apply_url(notice.get("apply_url", "")) if reason == "permission_denied" else "",
            },
        )
    return collected, skipped


def _project_diagnosis(
    raw: dict[str, Any],
    *,
    actor: WhaleActor | None = None,
    bk_biz_id: int | None = None,
    alert_id: str = "",
    include_traces: bool = True,
    include_logs: bool = True,
    panel_authorizer: Any = None,
    pre_omitted_panels: dict[str, tuple[str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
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
    alert_summary = raw.get("alert_summary") if isinstance(raw.get("alert_summary"), dict) else {}

    cards = raw.get("cards") if isinstance(raw.get("cards"), list) else []
    raw_source = str(raw.get("source_type") or "")
    linked = _is_linked_diagnosis(raw, cards)
    linked_source_type = "incident_analysis" if raw_source == "incident_analysis" else "incident_context"
    if linked:
        if actor is None or bk_biz_id is None:
            return {
                "status": "forbidden",
                "raw_status": status,
                "source_type": linked_source_type,
                "message": "当前账号无权查看关联故障诊断。",
            }
        try:
            authorize_incident_view(actor, bk_biz_id)
        except PermissionDenied:
            return {
                "status": "forbidden",
                "raw_status": status,
                "source_type": linked_source_type,
                "message": "当前账号无权查看关联故障诊断。",
            }
        except (AuthorizationUnavailable, Exception):
            return {
                "status": "unavailable",
                "raw_status": status,
                "source_type": linked_source_type,
                "message": "权限服务暂不可用，暂时无法读取关联故障诊断。",
            }

    loader_omitted, loader_skipped = _collect_loader_omitted_panels(
        raw,
        pre_omitted_panels,
        include_traces=include_traces,
        include_logs=include_logs,
    )
    if mapped != "available" and status not in {
        "permission_denied",
        "unsupported_log_index_set",
        "authorization_unavailable",
    }:
        if raw.get("hint"):
            out["message"] = _sanitize_evidence_text(raw["hint"], max_length=200)
        if alert_summary.get("trigger_note"):
            out["trigger_note"] = _sanitize_evidence_text(alert_summary["trigger_note"], max_length=200)
        return out
    if mapped != "available" and not loader_omitted and not loader_skipped:
        if raw.get("hint"):
            out["message"] = _sanitize_evidence_text(raw["hint"], max_length=200)
        if alert_summary.get("trigger_note"):
            out["trigger_note"] = _sanitize_evidence_text(alert_summary["trigger_note"], max_length=200)
        return out

    source_type = (
        linked_source_type
        if linked
        else ("mock" if raw.get("is_mock") is True or raw_source == "mock" else "independent_report")
    )
    raw_summary_meta = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
    raw_incident_id = str(raw_summary_meta.get("incident_id") or "").strip()
    incident_id = (
        raw_incident_id
        if source_type == "incident_analysis" and re.fullmatch(r"[1-9][0-9]{0,19}", raw_incident_id)
        else ""
    )

    authorized_card_types: list[str] = []
    omitted_panels: list[str] = []
    omitted_panel_reasons: dict[str, str] = {}
    omitted_panel_details: dict[str, dict[str, Any]] = {}
    for omitted_card_type, (omitted_bucket, omitted_detail) in loader_omitted.items():
        omitted_panels.append(omitted_card_type)
        omitted_panel_reasons[omitted_card_type] = omitted_bucket
        omitted_panel_details[omitted_card_type] = omitted_detail

    has_conclusion_card = False
    skipped_by_caller = loader_skipped
    conclusion = ""
    summary_fallback = ""
    finding_fallback = ""
    findings: list[dict[str, str]] = []
    suggestions: list[str] = []
    dimension_findings: list[dict[str, Any]] = []
    trace_summary = ""
    trace_findings: list[dict[str, Any]] = []
    log_summary = ""
    log_findings: list[dict[str, Any]] = []
    event_summary = ""
    event_groups: list[dict[str, Any]] = []

    for card in cards:
        if not isinstance(card, dict):
            continue
        card_type = str(card.get("card_type") or "").strip().lower()
        if not card_type:
            continue
        if card_type == "alert_trace" and not include_traces:
            skipped_by_caller = True
            continue
        if card_type == "alert_log" and not include_logs:
            skipped_by_caller = True
            continue
        qctx = card.get("query_context") if isinstance(card.get("query_context"), dict) else {}
        if panel_authorizer is not None:
            decision, panel_detail = panel_authorizer(card_type, qctx)
        else:
            decision, panel_detail = _authorize_diagnosis_panel_detail(actor, bk_biz_id, alert_id, card_type, qctx)
        if decision != "allowed":
            if card_type not in omitted_panel_reasons:
                omitted_panels.append(card_type)
            omitted_panel_reasons[card_type] = decision
            omitted_panel_details[card_type] = panel_detail
            continue
        authorized_card_types.append(card_type)
        data = card.get("data") if isinstance(card.get("data"), dict) else {}

        if card_type == "alert_conclusion":
            has_conclusion_card = True
            for field in data.get("fields") or []:
                if not isinstance(field, dict):
                    continue
                label = _sanitize_evidence_text(field.get("label"), max_length=40).rstrip("：: ")
                raw_val = _card_text_content(field.get("value"))
                if not raw_val:
                    continue
                if label in _SOURCE_LABELS:
                    continue
                if field.get("panel") == "suggestion" or label in _SUGGESTION_LABELS:
                    for item in _suggestion_lines(raw_val):
                        if item and item not in suggestions and len(suggestions) < 6:
                            suggestions.append(item)
                    continue
                clean_val = _sanitize_evidence_text(raw_val, max_length=500)
                if not clean_val:
                    continue
                findings.append({"label": label or "结论", "value": clean_val})
                # Scope/metadata fields (and legacy prepended alert problem rows) never count as conclusions.
                if label in _CONCLUSION_METADATA:
                    continue
                if label in _CONCLUSION_LABELS:
                    conclusion = conclusion or clean_val
                elif field.get("panel") == "summary":
                    summary_fallback = summary_fallback or clean_val
                else:
                    finding_fallback = finding_fallback or clean_val

        elif card_type == "alert_dimension":
            for row in (data.get("items") or [])[:5]:
                if not isinstance(row, dict) or not isinstance(row.get("dimensions"), dict):
                    continue
                dims = _sanitize_dimensions_map(row["dimensions"], key_max_length=64, value_max_length=120)
                if not dims:
                    continue
                entry: dict[str, Any] = {"dimensions": dims}
                if isinstance(row.get("alertCount"), int) and not isinstance(row.get("alertCount"), bool):
                    entry["alert_count"] = row["alertCount"]
                if (
                    isinstance(row.get("score"), int | float)
                    and not isinstance(row.get("score"), bool)
                    and math.isfinite(row["score"])
                ):
                    entry["score"] = round(float(row["score"]), 4)
                dimension_findings.append(entry)

        elif card_type == "alert_trace":
            if raw_trace_summary := _card_text_content(data.get("summary")):
                trace_summary = _sanitize_evidence_text(raw_trace_summary, max_length=400)
            panel_app = str(qctx.get("app_name") or "").strip()
            for row in (data.get("items") or [])[:5]:
                if not isinstance(row, dict):
                    continue
                raw_row_app = str(row.get("appName") or "").strip()
                if raw_row_app and panel_app and raw_row_app != panel_app:
                    continue
                item_app = _sanitize_evidence_text(raw_row_app or panel_app, max_length=80)
                tid = str(row.get("traceId") or "").strip()[:64]
                entry = {}
                if item_app:
                    entry["app_name"] = item_app
                if row.get("serviceName"):
                    entry["service_name"] = _sanitize_evidence_text(row["serviceName"], max_length=80)
                if row.get("spanName"):
                    entry["span_name"] = _sanitize_evidence_text(row["spanName"], max_length=120)
                if tid:
                    entry["trace_id"] = tid
                    trace_link = build_trace_web_url(bk_biz_id, app_name=item_app, trace_id=tid)
                    if trace_link:
                        entry["web_url"] = trace_link
                if row.get("title"):
                    entry["title"] = _sanitize_evidence_text(row["title"], max_length=120)
                if row.get("pattern"):
                    entry["pattern"] = _sanitize_evidence_text(row["pattern"], max_length=200)
                if row.get("error"):
                    entry["error"] = _sanitize_evidence_text(row["error"], max_length=240)
                if isinstance(row.get("logCount"), int) and not isinstance(row.get("logCount"), bool):
                    entry["count"] = row["logCount"]
                if any(value != "" for value in entry.values()):
                    trace_findings.append(entry)

        elif card_type == "alert_log":
            if raw_log_summary := _card_text_content(data.get("summary")):
                log_summary = _sanitize_evidence_text(raw_log_summary, max_length=400)
            # Never project raw log sample bodies (`sample` / `demo_log`); keep only clustering pattern & count.
            for row in (data.get("items") or [])[:5]:
                if not isinstance(row, dict):
                    continue
                entry = {}
                if row.get("pattern"):
                    entry["pattern"] = _sanitize_evidence_text(row["pattern"], max_length=200)
                if isinstance(row.get("logCount"), int) and not isinstance(row.get("logCount"), bool):
                    entry["count"] = row["logCount"]
                if any(value != "" for value in entry.values()):
                    log_findings.append(entry)

        elif card_type == "alert_event":
            if raw_event_summary := _card_text_content(data.get("summary")):
                event_summary = _sanitize_evidence_text(raw_event_summary, max_length=400)
            for grp in (data.get("groups") or [])[:5]:
                if not isinstance(grp, dict):
                    continue
                grp_items = []
                for row in (grp.get("items") or [])[:3]:
                    if not isinstance(row, dict):
                        continue
                    evt = {}
                    for src_k, dst_k, limit in (
                        ("title", "title", 120),
                        ("eventName", "event_name", 120),
                        ("reason", "reason", 200),
                        ("time", "time", 40),
                    ):
                        # Event cards can copy the original description into reason.
                        sanitize = _sanitize_alert_description if src_k == "reason" else _sanitize_evidence_text
                        if row.get(src_k) and (clean := sanitize(row[src_k], max_length=limit)):
                            evt[dst_k] = clean
                    if evt:
                        grp_items.append(evt)
                if grp_items:
                    event_groups.append(
                        {
                            "title": _sanitize_evidence_text(grp.get("title") or grp.get("id"), max_length=80),
                            "total": grp.get("total") if isinstance(grp.get("total"), int) else len(grp_items),
                            "items": grp_items,
                        }
                    )

    conclusion = conclusion or summary_fallback or finding_fallback
    if not conclusion and not suggestions:
        findings.clear()  # Metadata alone does not constitute a diagnosis.
    if not conclusion and not has_conclusion_card and not skipped_by_caller:
        conclusion = _extract_plain_diagnosis_summary(raw)

    # Authorization alone does not make a card usable. Filtering can remove every row.
    content_by_type = {
        "alert_conclusion": findings or suggestions,
        "alert_dimension": dimension_findings,
        "alert_trace": trace_summary or trace_findings,
        "alert_log": log_summary or log_findings,
        "alert_event": event_summary or event_groups,
        "report": conclusion,
        "diagnosis": conclusion,
    }
    visible_card_types = [kind for kind in authorized_card_types if content_by_type.get(kind)]
    if omitted_panels and not visible_card_types and not conclusion:
        reasons = set(omitted_panel_reasons.values())
        if reasons == {"denied"}:
            return {
                "status": "forbidden",
                "raw_status": status,
                "source_type": source_type,
                "omitted_panels": omitted_panels,
                "omitted_panel_details": omitted_panel_details,
                "message": "当前账号缺少查看诊断面板所需的观测权限。",
            }
        if "unavailable" in reasons:
            msg = "权限服务暂不可用，暂时无法核验诊断面板权限。"
        elif "denied" in reasons:
            msg = "诊断面板因权限或资源范围不足已省略展示。"
        elif reasons == {"unsupported"}:
            msg = "当前不支持展示该类型日志索引集的分析数据。"
        elif "unsupported" in reasons:
            msg = "部分诊断面板暂不支持该类型日志索引集或缺少可核验的资源范围，已省略展示。"
        else:
            msg = "诊断面板缺少可核验的资源范围，已省略展示。"
        return {
            "status": "unavailable",
            "raw_status": status,
            "source_type": source_type,
            "omitted_panels": omitted_panels,
            "omitted_panel_details": omitted_panel_details,
            "message": msg,
        }

    if not visible_card_types and not conclusion:
        return {
            "status": "not_found",
            "raw_status": status,
            "source_type": source_type,
            "message": "当前选择范围内没有可展示的诊断内容。",
        }

    out["status"] = "available"
    out["source_type"] = source_type
    if incident_id:
        out["incident_id"] = incident_id
    out["card_types"] = visible_card_types
    out["summary"] = conclusion
    if conclusion:
        out["conclusion"] = conclusion
    if findings:
        out["findings"] = findings
    if suggestions:
        out["suggestions"] = suggestions
    if dimension_findings:
        out["dimension_findings"] = dimension_findings
    if trace_summary:
        out["trace_summary"] = trace_summary
    if trace_findings:
        out["trace_findings"] = trace_findings
    if log_summary:
        out["log_summary"] = log_summary
    if log_findings:
        out["log_findings"] = log_findings
    if event_summary:
        out["event_summary"] = event_summary
    if event_groups:
        out["event_groups"] = event_groups
    if omitted_panels:
        out["omitted_panels"] = omitted_panels
        out["omitted_panel_details"] = omitted_panel_details
    if alert_summary.get("report_note"):
        out["report_note"] = _sanitize_evidence_text(alert_summary["report_note"], max_length=240)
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
        return _project_traces("permission_denied", None, bk_biz_id=bk_biz_id)
    return _project_traces("partial" if data.get("is_partial") else "ok", {"data": data}, bk_biz_id=bk_biz_id)


def _normalize_trace_duration_ms(row: dict[str, Any]) -> float | None:
    """Convert APM trace_duration (microseconds) to milliseconds, or preserve explicit duration_ms."""
    raw_us = row.get("trace_duration")
    if isinstance(raw_us, int | float) and not isinstance(raw_us, bool) and math.isfinite(raw_us) and raw_us >= 0:
        return round(float(raw_us) / 1000.0, 2)
    raw_ms = row.get("duration_ms")
    if isinstance(raw_ms, int | float) and not isinstance(raw_ms, bool) and math.isfinite(raw_ms) and raw_ms >= 0:
        return round(float(raw_ms), 2)
    return None


def _project_traces(status: str, raw: dict[str, Any] | None, *, bk_biz_id: int | None = None) -> dict[str, Any]:
    if status in {"permission_denied", "unavailable"} or raw is None:
        return {"status": status, "items": []}
    data = raw.get("data")
    rows = data.get("list") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    if not isinstance(rows, list) or not rows:
        return {"status": "partial" if status == "partial" else "empty", "total": 0, "items": []}
    items = []
    error_count = 0
    endpoint_stats: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        is_error = bool(row.get("error"))
        if is_error:
            error_count += 1
        duration_ms = _normalize_trace_duration_ms(row)
        trace_id = str(row.get("trace_id") or "").strip()[:64]
        raw_root_service = str(row.get("root_service") or "").strip()
        raw_root_service_span = str(row.get("root_service_span_name") or "").strip()

        # Group by full raw (root_service, root_service_span_name) so display cleaning/truncation never merges distinct endpoints.
        if raw_root_service or raw_root_service_span:
            key = (raw_root_service, raw_root_service_span)
            bucket = endpoint_stats.setdefault(
                key,
                {
                    "_raw_service": raw_root_service,
                    "_raw_span": raw_root_service_span,
                    "_sample_trace_id": "",
                    "_sample_is_error": False,
                    "count": 0,
                    "error_count": 0,
                    "max_duration_ms": None,
                },
            )
            bucket["count"] += 1
            if is_error:
                bucket["error_count"] += 1
            if trace_id and (not bucket["_sample_trace_id"] or (is_error and not bucket["_sample_is_error"])):
                bucket["_sample_trace_id"] = trace_id
                bucket["_sample_is_error"] = is_error
            if duration_ms is not None and (
                bucket["max_duration_ms"] is None or duration_ms > bucket["max_duration_ms"]
            ):
                bucket["max_duration_ms"] = duration_ms

        if len(items) < 10:
            app_name = _sanitize_evidence_text(row.get("app_name"), max_length=80)
            root_service = _sanitize_evidence_text(raw_root_service, max_length=80)
            root_span_name = _sanitize_evidence_text(row.get("root_span_name"), max_length=120)
            root_service_span_name = _sanitize_evidence_text(raw_root_service_span, max_length=120)
            error_msg = _sanitize_evidence_text(row.get("error_msg"), max_length=240)
            start_time = format_shanghai_iso(row.get("min_start_time") or row.get("start_time"))
            item: dict[str, Any] = {
                "trace_id": trace_id,
                "app_name": app_name,
                "root_service": root_service,
                "root_span_name": root_span_name,
                "error": is_error,
                "duration_ms": duration_ms,
                "web_url": build_trace_web_url(bk_biz_id, app_name=app_name, trace_id=trace_id),
            }
            if root_service_span_name:
                item["root_service_span_name"] = root_service_span_name
            if error_msg:
                item["error_msg"] = error_msg
            if start_time:
                item["start_time"] = start_time
            items.append(item)

    top_endpoints = [
        {
            "root_service": _sanitize_evidence_text(b["_raw_service"], max_length=80),
            "root_service_span_name": _sanitize_evidence_text(b["_raw_span"], max_length=120),
            "count": b["count"],
            "error_count": b["error_count"],
            "max_duration_ms": b["max_duration_ms"],
            **({"sample_trace_id": b["_sample_trace_id"]} if b["_sample_trace_id"] else {}),
        }
        for b in sorted(
            endpoint_stats.values(),
            key=lambda e: (-e["error_count"], -e["count"], -(e["max_duration_ms"] or 0.0)),
        )[:5]
    ]
    return {
        "status": "partial" if status == "partial" else "ok",
        "total": data.get("total", len(rows)) if isinstance(data, dict) else len(rows),
        "error_count": error_count,
        **({"top_endpoints": top_endpoints} if top_endpoints else {}),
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
        if len(relations) == 1 and isinstance(relations[0], dict):
            row0 = relations[0]
            cand_id = row0.get("index_set_id")
            row_biz = row0.get("bk_biz_id")
            if (
                type(cand_id) is int
                and cand_id > 0
                and (row_biz in (None, "") or parse_strict_biz_id(row_biz) == bk_biz_id)
            ):
                meta_status, _ = _invoke_tool(
                    session, {"tool_name": "get_index_set_fields", "tool_args": {"index_set_id": cand_id}}
                )
                if meta_status == "permission_denied":
                    return {"status": "permission_denied"}
                if meta_status in {"ok", "partial"}:
                    linked_payload: dict[str, Any] = {
                        "status": "linked_only",
                        "index_set_id": cand_id,
                        "index_set_count": 1,
                        "reason": "已发现唯一关联日志索引集，需通过深度提问按具体关键词检索",
                    }
                    raw_kw = row0.get("keyword") or row0.get("query_string")
                    if isinstance(raw_kw, str) and raw_kw.strip():
                        clean_kw = _sanitize_evidence_text(raw_kw, max_length=160)
                        if clean_kw:
                            linked_payload["keyword"] = clean_kw
                    return linked_payload
        return {
            "status": "linked_only",
            "index_set_count": len(relations),
            "reason": "已发现关联日志索引集，需通过深度提问按具体关键词检索",
        }

    try:
        index_id = scope.index_id(relations)
    except LogScopeError as exc:
        return {"status": "insufficient_correlation", "reason": _sanitize_evidence_text(str(exc), max_length=160)}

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
            "reason": _sanitize_evidence_text(str(exc), max_length=160),
        }

    return {
        "status": "ok" if (summary.query_complete and search_status == "ok") else "partial",
        "index_set_id": index_id,
        "checked_samples": summary.size,
        "hit_samples": summary.size,
        "trace_ids_count": len(summary.trace_counts),
        "summary": _sanitize_evidence_text(summary.answer, max_length=320),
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
                    **({"item_kind": span_summary.item_kind} if span_summary.item_kind else {}),
                    **(
                        {
                            "top_items": [
                                {"name": _sanitize_evidence_text(name, max_length=128), "error_span_count": count}
                                for name, count in span_summary.top_items
                            ]
                        }
                        if span_summary.top_items
                        else {}
                    ),
                    "summary": _sanitize_evidence_text(span_summary.answer, max_length=700),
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
        **({"summary": _sanitize_evidence_text(span_summary.answer, max_length=320)} if span_summary else {}),
    }


def _pod_event_target(info: dict[str, Any]) -> dict[str, str] | None:
    """Use only unmodified, unambiguous alert dimensions in the event query."""
    aliases = {
        "bcs_cluster_id": "bcs_cluster_id",
        "cluster_id": "bcs_cluster_id",
        "pod": "name",
        "pod_name": "name",
        "namespace": "namespace",
    }
    target = {"kind": "Pod"}
    for row in info.get("dimensions") or []:
        if not isinstance(row, dict):
            continue
        raw_key = row.get("key")
        if not isinstance(raw_key, str) or not (key := aliases.get(raw_key.removeprefix("tags."))):
            continue
        value = row.get("value")
        if not isinstance(value, str) or (key in target and target[key] != value):
            return None
        if key == "bcs_cluster_id":
            if not re.fullmatch(r"BCS-K8S-[0-9]+", value):
                return None
        elif len(value) > 253 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", value):
            return None
        target[key] = value
    return target if "bcs_cluster_id" in target and "name" in target else None


def _normalize_epoch_seconds(value: Any) -> int | None:
    """Normalize positive second or millisecond epoch timestamps to integer seconds."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value <= 0:
        return None
    sec = int(value // 1000) if value > 10_000_000_000 else int(value)
    return sec if 0 < sec <= 10_000_000_000 else None


def _event_time_ms(value: Any) -> int | None:
    """Normalize positive integer second or millisecond event timestamps to epoch milliseconds."""
    if type(value) is not int or value <= 0:
        return None
    ms = value if value > 10_000_000_000 else value * 1000
    return ms if 0 < ms <= 10_000_000_000_000 else None


def _fetch_pod_events(session, actor, bk_biz_id, target, start, end, deadline):
    """Read one cluster's event table under the same user and deadline as the alert."""
    start_sec = _normalize_epoch_seconds(start)
    end_sec = _normalize_epoch_seconds(end)
    if start_sec is None or end_sec is None or start_sec > end_sec:
        return {"status": "insufficient_correlation"}
    if start_sec == end_sec:
        query_start, query_end = max(1, start_sec - 60), end_sec + 59
    else:
        query_start, query_end = start_sec, end_sec
    # Event storage queries [1000 * start_time, 1000 * end_time) with time_align=False;
    # advance the exclusive integer-second upper bound by 1s so sub-second events in query_end are fetched and counted.
    fetch_end = query_end + 1
    if fetch_end - query_start > 86400:
        return {"status": "insufficient_correlation"}
    source = {"data_source_label": "custom", "data_type_label": "event"}

    def read(tool, args, **kwargs):
        if time.monotonic() >= deadline:
            return "timeout", None
        context = {"bk_biz_id": bk_biz_id, **source}
        if "table" in args:
            context["table"] = args["table"]
        authorize_observability_tool(actor, bk_biz_id, tool, resource_context=context)
        if time.monotonic() >= deadline:
            return "timeout", None
        return _invoke_tool(session, {"tool_name": tool, "tool_args": args, **kwargs})

    try:
        status, catalog = read("list_events", {**source, "return_dimensions": False})
        if status != "ok":
            return {"status": status}
        if not isinstance(catalog, dict) or catalog.get("host_truncation") or not isinstance(catalog.get("data"), list):
            return {"status": "unavailable"}
        # The event catalog identifies cluster-specific tables by the exact trailing cluster ID.
        tables = [
            row["id"]
            for row in catalog["data"]
            if isinstance(row, dict)
            and not row.get("is_platform")
            and str(row.get("name")).endswith(f"({target['bcs_cluster_id']})")
            and isinstance(row.get("id"), str)
            and row["id"]
            and row["id"] == row["id"].strip()
        ]
        if len(tables) != 1:
            return {"status": "insufficient_correlation"}
        start_ms, end_ms = query_start * 1000, fetch_end * 1000
        # Non-* query_string routes through UnifyQuery raw ES search, whose RangeQuery defaults to Lte (<= end_ms).
        # Include an explicit Lucene `time:<end_ms` clause so events at exact end_ms are excluded before limit=3 and total.
        query = " AND ".join([*(f'dimensions.{key}:"{value}"' for key, value in target.items()), f"time:<{end_ms}"])
        status, response = read(
            "search_event_log",
            {**source, "table": tables[0], "query_string": query, "limit": 3},
            time_range={"start": format_shanghai_iso(query_start), "end": format_shanghai_iso(fetch_end)},
        )
    except PermissionDenied:
        return {"status": "permission_denied"}
    except AuthorizationUnavailable:
        return {"status": "unavailable"}
    if response is None:
        return {"status": status}
    return _project_pod_events(response, status, target, start_ms, end_ms, actor.tenant_id, bk_biz_id)


def _project_pod_events(response, status, target, start_ms, end_ms, tenant_id, bk_biz_id):
    """Recheck raw dimensions and half-open millisecond bounds [start_ms, end_ms) before showing event text."""
    if not isinstance(response, dict):
        return {"status": "unavailable"}
    data = response.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("list"), list):
        return {"status": "unavailable"}

    items = []
    raw_namespaces = []
    for row in data["list"][:3]:
        if not isinstance(row, dict):
            continue
        meta, raw = row.get("_meta"), row.get("origin_data")
        if not isinstance(meta, dict) or meta.get("__domain") != "K8S" or meta.get("__source") != "BCS":
            continue
        if not isinstance(raw, dict) or any(raw.get(f"dimensions.{k}") != v for k, v in target.items()):
            continue
        if (
            raw.get("bk_tenant_id", tenant_id) != tenant_id
            or raw.get("dimensions.bk_tenant_id", tenant_id) != tenant_id
            or parse_strict_biz_id(raw.get("bk_biz_id", bk_biz_id)) != bk_biz_id
            or parse_strict_biz_id(raw.get("dimensions.bk_biz_id", bk_biz_id)) != bk_biz_id
        ):
            return {"status": "permission_denied"}
        ts = raw.get("time")
        ts_ms = _event_time_ms(ts)
        if ts_ms is None or not (start_ms <= ts_ms < end_ms):
            continue
        raw_ns = raw.get("dimensions.namespace")
        raw_namespaces.append(
            raw_ns
            if isinstance(raw_ns, str)
            and len(raw_ns) <= 63
            and re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", raw_ns)
            else ""
        )
        items.append(
            {
                "time": format_shanghai_iso(ts),
                "event_name": _sanitize_evidence_text(raw.get("event_name"), max_length=80),
                "type": _sanitize_evidence_text(raw.get("dimensions.type"), max_length=24),
                "namespace": _sanitize_evidence_text(raw_ns, max_length=63),
                "content": _sanitize_evidence_text(raw.get("event.content")),
            }
        )
    total = data.get("total")
    is_partial = (
        bool(response.get("host_truncation"))
        or len(items) != len(data["list"])
        or type(total) is not int
        or total != len(items)
    )
    if "namespace" not in target and (
        is_partial or any(not ns for ns in raw_namespaces) or len(set(raw_namespaces)) > 1
    ):
        return {"status": "insufficient_correlation"}
    if is_partial:
        status = "partial"
    elif not items and status == "ok":
        status = "empty"
    return {"status": status, "items": items}


def _build_next_actions(
    *,
    alert_id: str,
    bk_biz_id: int,
    diagnosis: dict[str, Any] | None,
    traces: dict[str, Any] | None,
    logs: dict[str, Any] | None,
    metrics: dict[str, Any] | None = None,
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
    if traces and traces.get("status") in {"ok", "partial"} and traces.get("error_count", 0) > 0:
        top_tid = ""
        for item in traces.get("items") or []:
            if isinstance(item, dict) and item.get("error"):
                cand = str(item.get("trace_id") or "").strip()
                if TRACE_ID_RE.fullmatch(cand) and cand != "0" * 32:
                    top_tid = cand
                    break
        trace_hint = f"（优先核查异常 Trace {top_tid}）" if top_tid else ""
        actions.append(
            {
                "tool": "whale_ask",
                "requires_new_idempotency_key": True,
                "arguments": {
                    "new_session": True,
                    "bk_biz_id": bk_biz_id,
                    "message": f"结合告警 {alert_id} 的异常调用链与报错 Span{trace_hint}，下钻首个报错节点、具体错误原因及影响范围。",
                },
                "reason": "已命中异常 Trace，可由调用方生成新 idempotency_key 发起多轮链路深度归因",
            }
        )
    if logs and logs.get("status") in {"ok", "partial", "linked_only"}:
        idx = logs.get("index_set_id")
        idx_hint = f"（关联索引集 {idx}）" if type(idx) is int and idx > 0 else ""
        actions.append(
            {
                "tool": "whale_ask",
                "requires_new_idempotency_key": True,
                "arguments": {
                    "new_session": True,
                    "bk_biz_id": bk_biz_id,
                    "message": f"核查告警 {alert_id} 期间关联日志{idx_hint}的主要报错模式，并确认是否能与异常 Trace 对齐。",
                },
                "reason": "存在关联日志索引集，可由调用方生成新 idempotency_key 进一步检索报错模式",
            }
        )
    if (
        len(actions) < 3
        and diagnosis
        and diagnosis.get("status") in {"not_found", "unavailable"}
        and metrics
        and metrics.get("status") in {"ok", "partial"}
    ):
        actions.append(
            {
                "tool": "whale_ask",
                "requires_new_idempotency_key": True,
                "arguments": {
                    "new_session": True,
                    "bk_biz_id": bk_biz_id,
                    "message": f"基于告警 {alert_id} 的指标峰值变化与时间线，结合关联观测数据排查异常根因与影响范围。",
                },
                "reason": "尚无预计算诊断结论，可由调用方生成新 idempotency_key 发起小鲸实时多维排查",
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
        "k8s_events": {"status": "not_applicable"},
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
    begin_sec = _normalize_epoch_seconds(raw_begin)
    end_sec = _normalize_epoch_seconds(raw_end)
    graph_start = begin_sec - 1800 if begin_sec is not None else None
    graph_end = end_sec + 600 if end_sec is not None else None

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

        def _load_and_project_diagnosis() -> dict[str, Any]:
            res_perm, pre_omitted = _make_diagnosis_resource_permission(actor, resolved_biz, alert_id)
            loader_kwargs: dict[str, Any] = {
                "alert_id": alert_id,
                "bk_biz_id": resolved_biz,
                "components": ["report"],
                "tenant_id": actor.tenant_id,
                "username": actor.username,
            }
            if _accepts_keyword_arg(diag_loader, "resource_permission"):
                loader_kwargs["resource_permission"] = res_perm
            raw_diag = diag_loader(**loader_kwargs)
            projected_diag = _project_diagnosis(
                raw_diag,
                actor=actor,
                bk_biz_id=resolved_biz,
                alert_id=alert_id,
                include_traces=include_traces,
                include_logs=include_logs,
                panel_authorizer=res_perm.check_panel,
                pre_omitted_panels=pre_omitted,
            )
            if projected_diag.get("status") in {"not_found", "running", "unavailable"}:
                from ai_agent.services.workspace_evidence import (
                    prefetch_alert_workspace_evidence,
                    workspace_evidence_available,
                )

                remaining_ws = deadline - time.monotonic()
                if remaining_ws > 0.2 and workspace_evidence_available(captured, resolved_biz):
                    ws_ev = prefetch_alert_workspace_evidence(
                        captured,
                        bk_biz_id=resolved_biz,
                        alert_id=alert_id,
                        timeout_sec=min(2.5, remaining_ws),
                    )
                    if isinstance(ws_ev, dict):
                        projected_diag["workspace_checked"] = True
                        projected_diag["workspace_evidence"] = _sanitize_workspace_evidence_pack(ws_ev)
            return projected_diag

        tasks.append(("diagnosis", _load_and_project_diagnosis))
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

    if alert_info and (target := _pod_event_target(alert_info)):
        if info_status != "ok" or info_res.get("host_truncation") or alert_info.get("truncated"):
            results["k8s_events"] = {"status": "partial"}
        elif (
            str(alert_info.get("id")) != alert_id
            or parse_strict_biz_id(alert_info.get("bk_biz_id")) != resolved_biz
            or alert_info.get("bk_tenant_id", actor.tenant_id) != actor.tenant_id
        ):
            results["k8s_events"] = {"status": "permission_denied"}
        else:
            tasks.append(
                (
                    "k8s_events",
                    lambda: _fetch_pod_events(
                        mk_session(captured, resolved_biz, alert_id),
                        actor,
                        resolved_biz,
                        target,
                        raw_begin,
                        raw_end,
                        deadline,
                    ),
                )
            )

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

    diag_res = results["diagnosis"] if isinstance(results["diagnosis"], dict) else {}
    if diag_res.get("omitted_panels"):
        omitted_details = (
            diag_res.get("omitted_panel_details") if isinstance(diag_res.get("omitted_panel_details"), dict) else {}
        )
        if any(isinstance(d, dict) and d.get("reason") == "permission_denied" for d in omitted_details.values()):
            warnings.append("部分已有诊断信息因关联观测资源权限受限已省略，不等同于无异常数据。")
        else:
            warnings.append("部分已有诊断信息因索引类型暂不支持或权限核验暂不可用已省略。")

    partial = (
        bool(warnings)
        or strategy_summary["status"] != "ok"
        or bool(diag_res.get("omitted_panels"))
        or any(
            isinstance(branch, dict)
            and branch.get("status") in {"partial", "timeout", "unavailable", "permission_denied", "forbidden"}
            for branch in results.values()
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
        "k8s_events": results["k8s_events"],
        "next_actions": _build_next_actions(
            alert_id=alert_id,
            bk_biz_id=resolved_biz,
            diagnosis=results["diagnosis"],
            traces=results["traces"],
            logs=results["logs"],
            metrics=results["metrics"],
        ),
        "partial": partial,
        "warnings": list(dict.fromkeys(warnings)),
    }

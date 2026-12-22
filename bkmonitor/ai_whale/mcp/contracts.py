"""Shared contracts, strict URL parsing, digest helpers, and text sanitization for AI Whale MCP."""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from rest_framework.exceptions import ValidationError

from ai_whale.mcp.settings import parse_strict_biz_id, trusted_web_bases, web_base_url

SCHEMA_VERSION = "1.0"
AI_WHALE_MCP_SERVER_SUFFIX = "ai-whale"
AI_WHALE_MCP_PATH_PREFIX = "/api/v4/ai_whale_mcp/"

WHALE_MCP_TOOLS = frozenset(
    {
        "whale_list_spaces",
        "whale_get_duty_brief",
        "whale_get_alert_evidence",
        "whale_list_sessions",
        "whale_get_session",
        "whale_ask",
        "whale_cancel_run",
    }
)

ALERT_ID_RE = re.compile(r"^[1-9][0-9]{0,31}\Z")
TRACE_ID_RE = re.compile(r"^[0-9a-fA-F]{32}\Z")
APM_APP_NAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,128}\Z")
SESSION_CODE_RE = re.compile(r"^[A-Za-z0-9_:-]{1,128}\Z")
MONITOR_SESSION_CODE_RE = re.compile(r"^monitor-(-?[1-9][0-9]{0,18})-([a-f0-9]{32})\Z")
_AMBIGUOUS_ENCODED_PATH_RE = re.compile(r"%(?:2e|2f|5c|00)", re.IGNORECASE)
_ALARM_DETAIL_HASH_RE = re.compile(r"^(?:trace/alarm-center|event-center)/detail/([1-9][0-9]{0,31})/?$")
_LINK_SCHEME_RE = re.compile(r"(?:https?|file|javascript|data)://", re.IGNORECASE)
_SHANGHAI_TZ = timezone(timedelta(hours=8))


def build_monitor_session_code(bk_biz_id: int) -> str:
    """Build a Web-compatible Monitor XiaoJing personal session code."""
    return f"monitor-{bk_biz_id}-{uuid.uuid4().hex}"


def parse_monitor_session_biz_id(session_code: str) -> int | None:
    """Extract the signed space ID. AIDEV ownership and live IAM checks are still required."""
    match = MONITOR_SESSION_CODE_RE.fullmatch(str(session_code or ""))
    if not match:
        return None
    return parse_strict_biz_id(match.group(1))


def canonical_json_digest(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def compute_input_digest(payload: dict[str, Any]) -> str:
    normalized = {k: v for k, v in payload.items() if k not in {"idempotency_key", "wait_seconds"}}
    return canonical_json_digest(normalized)


def format_shanghai_iso(value: Any) -> str | None:
    """Normalize timestamps to Asia/Shanghai (+08:00) ISO-8601 strings."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        if value <= 0:
            return None
        if value >= 100_000_000_000_000_000:
            ts = value / 1_000_000_000.0
        elif value >= 100_000_000_000_000:
            ts = value / 1_000_000.0
        elif value > 10_000_000_000:
            ts = value / 1000.0
        else:
            ts = float(value)
        try:
            return datetime.fromtimestamp(ts, tz=_SHANGHAI_TZ).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(_SHANGHAI_TZ).isoformat()
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.isascii() and text.isdigit():
            return format_shanghai_iso(int(text))
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_SHANGHAI_TZ)
            return dt.astimezone(_SHANGHAI_TZ).isoformat()
        except ValueError:
            return None
    return None


def sanitize_untrusted_text(value: Any, *, max_length: int = 160) -> str:
    """Sanitize untrusted display text against control/BiDi/Markdown/URL injection."""
    if value is None:
        return ""
    text = str(value)
    # Strip Unicode control & format characters (including BiDi overrides U+202A..202E, U+2066..2069).
    cleaned = "".join(" " if ch in "\r\n\t" else ch for ch in text if unicodedata.category(ch) not in {"Cc", "Cf"})
    cleaned = _LINK_SCHEME_RE.sub("", cleaned)
    cleaned = re.sub(r"[`<>|{}\[\]]", "", cleaned)
    cleaned = " ".join(cleaned.split()).strip(" #*")
    if len(cleaned) <= max_length:
        return cleaned
    return cleaned[: max(1, max_length - 1)] + "…"


def _single_param(params: dict[str, list[str]], key: str, field_name: str) -> str | None:
    if key not in params:
        return None
    values = params[key]
    if len(values) != 1:
        raise ValidationError({field_name: f"链接包含重复参数 {key}"})
    value = values[0].strip()
    return value or None


def _validate_path_segments(path: str, field_name: str) -> None:
    if _AMBIGUOUS_ENCODED_PATH_RE.search(path) or "\\" in path:
        raise ValidationError({field_name: "链接路径包含非法编码或分隔符"})
    if any(seg in {".", ".."} for seg in path.split("/")):
        raise ValidationError({field_name: "链接路径不允许包含相对目录段"})


def parse_monitor_web_url(url: str, *, field_name: str = "web_url") -> dict[str, Any]:
    """Locally parse a trusted BlueKing Monitor web URL without making any network requests.

    Supports both query parameters and Vue hash-route parameters for `bk_biz_id`/`bizId`,
    `session_code`/`whale_session`, and alert detail routes `#/trace/alarm-center/detail/<id>` and `#/event-center/detail/<id>`.
    """
    if not isinstance(url, str) or not url.strip():
        raise ValidationError({field_name: "请提供有效的监控平台链接"})
    raw = url.strip()
    if len(raw) > 2048:
        raise ValidationError({field_name: "链接长度超出限制"})

    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        raise ValidationError({field_name: "链接格式无效"}) from exc
    if parts.username or parts.password:
        raise ValidationError({field_name: "链接禁止包含认证凭据"})
    if parts.scheme not in {"", "https"} or bool(parts.scheme) != bool(parts.netloc):
        raise ValidationError({field_name: "仅支持当前环境的 HTTPS 监控平台链接或站内相对路径"})
    _validate_path_segments(parts.path, field_name)

    if parts.scheme:
        bases = trusted_web_bases()
        if not bases:
            raise ValidationError({field_name: "当前环境未配置可信网页域名，请直接传入 session_code 或 alert_id"})
        host_matched = False
        path_matched = False
        for base in bases:
            expected = urlsplit(base)
            if expected.scheme != "https" or not expected.netloc:
                continue
            if parts.scheme == expected.scheme and parts.netloc.lower() == expected.netloc.lower():
                host_matched = True
                prefix = expected.path.rstrip("/")
                if not prefix or parts.path == prefix or parts.path.startswith(prefix + "/"):
                    path_matched = True
                    break
        if not host_matched:
            raise ValidationError({field_name: "链接域名与当前监控环境不匹配"})
        if not path_matched:
            raise ValidationError({field_name: "链接路径与当前监控部署前缀不匹配"})

    try:
        query_params = parse_qs(parts.query, keep_blank_values=True, max_num_fields=40)
    except ValueError as exc:
        raise ValidationError({field_name: "链接查询参数过多或格式无效"}) from exc
    hash_path = ""
    hash_params: dict[str, list[str]] = {}
    if parts.fragment:
        if "?" in parts.fragment:
            hash_path, hash_query = parts.fragment.split("?", 1)
            try:
                hash_params = parse_qs(hash_query, keep_blank_values=True, max_num_fields=40)
            except ValueError as exc:
                raise ValidationError({field_name: "链接哈希参数过多或格式无效"}) from exc
        else:
            hash_path = parts.fragment
        _validate_path_segments(hash_path, field_name)

    # Extract session_code (query or hash), rejecting conflicts.
    session_candidates: set[str] = set()
    for source in (query_params, hash_params):
        for key in ("session_code", "whale_session"):
            val = _single_param(source, key, field_name)
            if val is not None:
                if not SESSION_CODE_RE.fullmatch(val):
                    raise ValidationError({field_name: "链接中的会话标识格式无效"})
                session_candidates.add(val)
    if len(session_candidates) > 1:
        raise ValidationError({field_name: "链接包含冲突的会话标识"})
    session_code = next(iter(session_candidates), None)

    # Extract bk_biz_id (query or hash), rejecting conflicts.
    biz_candidates: set[int] = set()
    for source in (query_params, hash_params):
        for key in ("bk_biz_id", "bizId", "detailBizId"):
            val = _single_param(source, key, field_name)
            if val is not None:
                parsed_biz = parse_strict_biz_id(val)
                if parsed_biz is None:
                    raise ValidationError({field_name: "链接中的业务 ID 无效"})
                biz_candidates.add(parsed_biz)
    if len(biz_candidates) > 1:
        raise ValidationError({field_name: "链接包含冲突的业务 ID"})
    bk_biz_id = next(iter(biz_candidates), None)

    # Extract alert_id (hash route or detailId param), rejecting conflicts.
    alert_candidates: set[str] = set()
    if hash_path:
        match = _ALARM_DETAIL_HASH_RE.search(hash_path.lstrip("/"))
        if match:
            alert_candidates.add(match.group(1))
    for source in (query_params, hash_params):
        for key in ("alert_id", "detailId"):
            val = _single_param(source, key, field_name)
            if val is not None:
                if not ALERT_ID_RE.fullmatch(val):
                    raise ValidationError({field_name: "链接中的告警 ID 格式无效"})
                alert_candidates.add(val)
    if len(alert_candidates) > 1:
        raise ValidationError({field_name: "链接包含冲突的告警 ID"})
    alert_id = next(iter(alert_candidates), None)

    if not session_code and not alert_id:
        raise ValidationError({field_name: "链接未包含可识别的小鲸会话标识或告警详情路径"})

    return {
        "bk_biz_id": bk_biz_id,
        "session_code": session_code,
        "alert_id": alert_id,
    }


def build_web_url(bk_biz_id: int | None, *, session_code: str = "", alert_id: str = "") -> str | None:
    """Build a link only when the deployment has a trusted HTTPS base."""
    base = web_base_url()
    if not base:
        return None
    query = {}
    if bk_biz_id is not None:
        query["bizId"] = str(bk_biz_id)
    if session_code:
        query["session_code"] = session_code
    qs = f"?{urlencode(query)}" if query else ""
    if alert_id and ALERT_ID_RE.fullmatch(alert_id):
        return f"{base}/{qs}#/trace/alarm-center/detail/{alert_id}"
    return f"{base}/{qs}"


def build_trace_web_url(bk_biz_id: int | None, *, app_name: str = "", trace_id: str = "") -> str | None:
    """Build a Monitor APM trace detail link when the deployment has a trusted HTTPS base."""
    base = web_base_url()
    if not base or bk_biz_id is None:
        return None
    clean_app = str(app_name or "").strip()
    clean_tid = str(trace_id or "").strip()
    if not APM_APP_NAME_RE.fullmatch(clean_app) or not TRACE_ID_RE.fullmatch(clean_tid) or clean_tid == "0" * 32:
        return None
    qs = urlencode({"bizId": str(bk_biz_id)})
    trace_qs = urlencode(
        {
            "app_name": clean_app,
            "sceneMode": "trace",
            "search_type": "accurate",
            "trace_id": clean_tid,
            "incident_query": json.dumps({"trace_id": clean_tid, "span_id": ""}, separators=(",", ":")),
        }
    )
    return f"{base}/?{qs}#/trace/home?{trace_qs}"


def default_session_name(message: str, explicit: str = "") -> str:
    candidate = sanitize_untrusted_text(explicit, max_length=48)
    if not candidate:
        first_line = next((line.strip() for line in (message or "").splitlines() if line.strip()), "")
        candidate = sanitize_untrusted_text(first_line, max_length=32)
    return candidate or "小鲸排查"

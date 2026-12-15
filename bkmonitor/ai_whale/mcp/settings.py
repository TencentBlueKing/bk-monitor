"""Configuration and strict fail-closed parsing helpers for Monitor XiaoJing MCP Anywhere."""

from __future__ import annotations

import json
import os
import re
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings

from constants.common import DEFAULT_TENANT_ID

_STRICT_BIZ_ID_RE = re.compile(r"^-?[1-9][0-9]{0,18}\Z")
# Web query sentinel values that never represent a real Monitor business/space.
_SENTINEL_BIZ_IDS = frozenset({0, -1, -2})
_TRUE_STRINGS = frozenset({"true", "1", "yes", "on"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "off"})


def parse_strict_bool(value: Any, *, invalid_default: bool) -> bool:
    """Strictly parse a boolean setting without bool('false') == True pitfalls.

    Unrecognized values return `invalid_default` so security gates always fail closed.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in _TRUE_STRINGS:
            return True
        if lowered in _FALSE_STRINGS:
            return False
    return invalid_default


def anywhere_enabled() -> bool:
    return parse_strict_bool(getattr(settings, "AI_WHALE_ANYWHERE_ENABLED", False), invalid_default=False)


def _decode_pilot_users_setting(raw: Any) -> Any:
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except ValueError:
            return None
    return raw


def is_pilot_user(username: str, tenant_id: str) -> bool:
    """Fail-closed per-tenant pilot allowlist check (no implicit admin/wildcard bypass).

    Accepts either a Python dict (`{tenant_id: [username, ...]}`) or a JSON string encoding
    that exact mapping (compatible with env vars and `BKAPP_SETTINGS_*` overrides).
    """
    if not anywhere_enabled():
        return False
    clean_user = str(username or "").strip()
    clean_tenant = str(tenant_id or "").strip()
    if not clean_user or not clean_tenant:
        return False

    raw = _decode_pilot_users_setting(getattr(settings, "AI_WHALE_ANYWHERE_PILOT_USERS", None))
    if not raw:
        return False

    if isinstance(raw, dict):
        tenant_users = raw.get(clean_tenant)
        if not isinstance(tenant_users, list | tuple | set | frozenset):
            return False
        allowed = {str(item).strip() for item in tenant_users if isinstance(item, str) and item.strip()}
        if "*" in allowed:
            return False
        return clean_user in allowed

    # Flat list/set is only accepted in single-tenant mode for the default tenant.
    if isinstance(raw, list | tuple | set | frozenset):
        if getattr(settings, "ENABLE_MULTI_TENANT_MODE", False) or clean_tenant != DEFAULT_TENANT_ID:
            return False
        allowed = {str(item).strip() for item in raw if isinstance(item, str) and item.strip()}
        if "*" in allowed:
            return False
        return clean_user in allowed

    return False


def parse_strict_biz_id(value: Any) -> int | None:
    """Parse a signed business/space ID, rejecting bool, float, zero, and sentinel IDs."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return None if value in _SENTINEL_BIZ_IDS else value
    if isinstance(value, str):
        text = value.strip()
        if not _STRICT_BIZ_ID_RE.fullmatch(text):
            return None
        parsed = int(text)
        return None if parsed in _SENTINEL_BIZ_IDS else parsed
    return None


def web_base_url() -> str:
    """Return validated HTTPS Monitor web base URL (no credentials, query, or fragment), or ''."""
    raw = str(getattr(settings, "AI_WHALE_ANYWHERE_WEB_BASE_URL", "") or "").strip().rstrip("/")
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    if parts.scheme != "https" or not parts.netloc:
        return ""
    if parts.username or parts.password or parts.query or parts.fragment:
        return ""
    return raw


def dispatch_queue_name() -> str:
    return str(getattr(settings, "AI_WHALE_ANYWHERE_QUEUE", "celery_whale_mcp") or "celery_whale_mcp").strip()


def allow_local_execution() -> bool:
    return parse_strict_bool(
        getattr(settings, "AI_WHALE_ANYWHERE_ALLOW_LOCAL_EXECUTION", False),
        invalid_default=False,
    )


def max_concurrent_runs_per_user() -> int:
    raw = getattr(settings, "AI_WHALE_ANYWHERE_MAX_CONCURRENT_RUNS_PER_USER", 3)
    if isinstance(raw, bool):
        return 3
    try:
        value = int(raw)
        return max(1, min(value, 20))
    except (TypeError, ValueError):
        return 3


def rate_limit_enabled() -> bool:
    """Fail-closed boolean: malformed config keeps rate limiting ENABLED."""
    return parse_strict_bool(
        getattr(settings, "AI_WHALE_ANYWHERE_RATE_LIMIT_ENABLED", True),
        invalid_default=True,
    )


def rate_limit_per_minute() -> int:
    raw = getattr(settings, "AI_WHALE_ANYWHERE_RATE_LIMIT_PER_MINUTE", 60)
    if isinstance(raw, bool):
        return 0
    try:
        value = int(raw)
        return value if value > 0 else 0
    except (TypeError, ValueError):
        return 0


def duty_timeout_seconds() -> float:
    raw = getattr(settings, "AI_WHALE_ANYWHERE_DUTY_TIMEOUT_SECONDS", 8.0)
    if isinstance(raw, bool):
        return 8.0
    try:
        value = float(raw)
        return max(1.0, min(value, 25.0))
    except (TypeError, ValueError):
        return 8.0


def evidence_timeout_seconds() -> float:
    raw = getattr(settings, "AI_WHALE_ANYWHERE_EVIDENCE_TIMEOUT_SECONDS", 12.0)
    if isinstance(raw, bool):
        return 12.0
    try:
        value = float(raw)
        return max(1.0, min(value, 28.0))
    except (TypeError, ValueError):
        return 12.0


def current_environment_summary() -> dict[str, str]:
    stage = str(getattr(settings, "APIGW_STAGE", "") or os.getenv("APIGW_STAGE", "") or "").strip()
    return {"stage": stage, "web_base_configured": "true" if web_base_url() else "false"}

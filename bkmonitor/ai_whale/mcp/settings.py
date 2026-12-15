"""Configuration and strict fail-closed parsing helpers for Monitor XiaoJing MCP Anywhere."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings


_STRICT_BIZ_ID_RE = re.compile(r"^-?[1-9][0-9]{0,18}\Z")
# Web query sentinel values that never represent a real Monitor business/space.
_SENTINEL_BIZ_IDS = frozenset({0, -1, -2})
MAX_CONCURRENT_RUNS_PER_USER = 3
DUTY_TIMEOUT_SECONDS = 8.0
EVIDENCE_TIMEOUT_SECONDS = 12.0
RATE_LIMIT_PER_MINUTE = 60


def parse_strict_biz_id(value: Any) -> int | None:
    """Parse a signed business/space ID, rejecting bool, float, zero, and sentinel IDs."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return None if value in _SENTINEL_BIZ_IDS or abs(value) >= 10**19 else value
    if isinstance(value, str):
        text = value.strip()
        if not _STRICT_BIZ_ID_RE.fullmatch(text):
            return None
        parsed = int(text)
        return None if parsed in _SENTINEL_BIZ_IDS else parsed
    return None


def _https_base(value: Any) -> str:
    raw = str(value or "").strip().rstrip("/")
    if not raw or any(c.isspace() or ord(c) < 32 or c in "\\?#@" for c in raw):
        return ""
    try:
        parts = urlsplit(raw)
        if parts.scheme != "https" or not parts.hostname or parts.port == 0 or "%" in raw:
            return ""
    except ValueError:
        return ""
    if any(seg in {".", ".."} for seg in parts.path.split("/")):
        return ""
    return raw


def web_base_url() -> str:
    """Only fall back to the PaaS deployment path when the Monitor host is absent."""
    host = getattr(settings, "BK_MONITOR_HOST", "")
    if host:
        return _https_base(host)
    paas = _https_base(getattr(settings, "BK_PAAS_HOST", ""))
    return f"{paas}/o/bk_monitorv3" if paas else ""


def current_environment_summary() -> dict[str, str]:
    stage = str(getattr(settings, "APIGW_STAGE", "") or "").strip()
    return {"stage": stage, "web_base_configured": "true" if web_base_url() else "false"}

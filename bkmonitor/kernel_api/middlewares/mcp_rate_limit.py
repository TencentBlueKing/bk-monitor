"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from django.conf import settings
from django.core.cache import caches
from django.http import JsonResponse

from constants.common import DEFAULT_TENANT_ID
from kernel_api.unified_mcp.permissions import log_mcp_event

logger = logging.getLogger(__name__)

RATE_LIMIT_KEY_PREFIX = "bkmonitor:mcp:rl:v1"

DEFAULT_MCP_RATE_LIMIT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "dry_run": False,
    "window_seconds": 60,
    "default_tool_limit": 0,
    "user_limit": 0,
    "tool_limits": {},
    "user_overrides": {},
    "blocked_users": [],
    "whitelist_users": [],
    "exempt_tools": [],
}

# Atomically check all applicable buckets before incrementing any of them so
# rejected calls do not inflate counters or consume quota on sibling buckets.
# All KEYS share the same `{tenant:user}` Redis Cluster hash tag.
# KEYS = [key1, ...]
# ARGV = [window_seconds, limit1, ...]
# Returns: {allowed (1/0), breached_index (0-based -> 1-based), current, retry_after}
_RATE_LIMIT_LUA = """
local window = tonumber(ARGV[1])
for i = 1, #KEYS do
    local cur = tonumber(redis.call('GET', KEYS[i]) or '0')
    local lim = tonumber(ARGV[i + 1])
    if cur >= lim then
        local ttl = redis.call('TTL', KEYS[i])
        if ttl < 1 then
            ttl = window
        end
        return {0, i, cur, ttl}
    end
end
local max_cur = 0
for i = 1, #KEYS do
    local cur = redis.call('INCR', KEYS[i])
    if cur == 1 or redis.call('TTL', KEYS[i]) < 0 then
        redis.call('EXPIRE', KEYS[i], window)
    end
    if cur > max_cur then
        max_cur = cur
    end
end
return {1, 0, max_cur, 0}
"""


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    limited: bool = False
    dry_run: bool = False
    scope: str = ""
    limit: int = 0
    current: int = 0
    window_seconds: int = 60
    retry_after: int = 0
    reason: str = ""


def _parse_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off", ""}:
            return False
    return default


def _parse_int(value: Any, default: int) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_str_set(value: Any, default: list[str]) -> set[str]:
    if not isinstance(value, list | tuple | set):
        return set(default)
    return {item.strip() for item in value if isinstance(item, str) and item.strip()}


def _parse_int_map(value: Any, default: dict[str, int]) -> dict[str, int]:
    if not isinstance(value, dict):
        return dict(default)
    parsed: dict[str, int] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key.strip():
            continue
        if isinstance(raw, bool) or raw is None:
            continue
        try:
            parsed[key.strip()] = int(raw)
        except (TypeError, ValueError):
            continue
    return parsed


def _key_part(value: str) -> str:
    """Percent-encode key segments so separators and `{}` cluster hash tags cannot collide."""
    return quote(str(value), safe="")


def get_mcp_rate_limit_config() -> dict[str, Any]:
    """Read dynamic MCP_RATE_LIMIT_CONFIG without module-level caching."""
    raw = getattr(settings, "MCP_RATE_LIMIT_CONFIG", None)
    if not isinstance(raw, dict):
        raw = {}

    window_seconds = _parse_int(raw.get("window_seconds"), DEFAULT_MCP_RATE_LIMIT_CONFIG["window_seconds"])
    if window_seconds <= 0:
        window_seconds = DEFAULT_MCP_RATE_LIMIT_CONFIG["window_seconds"]

    tool_limits = (
        _parse_int_map(raw["tool_limits"], {})
        if "tool_limits" in raw
        else dict(DEFAULT_MCP_RATE_LIMIT_CONFIG["tool_limits"])
    )
    exempt_tools = (
        _parse_str_set(raw["exempt_tools"], [])
        if "exempt_tools" in raw
        else set(DEFAULT_MCP_RATE_LIMIT_CONFIG["exempt_tools"])
    )
    user_overrides = raw.get("user_overrides")
    if not isinstance(user_overrides, dict):
        user_overrides = {}

    return {
        "enabled": _parse_bool(raw.get("enabled"), DEFAULT_MCP_RATE_LIMIT_CONFIG["enabled"]),
        "dry_run": _parse_bool(raw.get("dry_run"), DEFAULT_MCP_RATE_LIMIT_CONFIG["dry_run"]),
        "window_seconds": window_seconds,
        "default_tool_limit": _parse_int(
            raw.get("default_tool_limit"), DEFAULT_MCP_RATE_LIMIT_CONFIG["default_tool_limit"]
        ),
        "user_limit": _parse_int(raw.get("user_limit"), DEFAULT_MCP_RATE_LIMIT_CONFIG["user_limit"]),
        "tool_limits": tool_limits,
        "user_overrides": user_overrides,
        "blocked_users": _parse_str_set(raw.get("blocked_users"), []),
        "whitelist_users": _parse_str_set(raw.get("whitelist_users"), []),
        "exempt_tools": exempt_tools,
    }


def _resolve_user_limits(config: dict[str, Any], username: str, tool_name: str) -> tuple[int, int]:
    """Resolve effective (tool_limit, user_limit) for a specific username and canonical tool_name."""
    default_tool_limit = config["default_tool_limit"]
    user_limit = config["user_limit"]
    tool_limits = config["tool_limits"]

    override = config["user_overrides"].get(username)
    if isinstance(override, int) and not isinstance(override, bool):
        return override, override
    if isinstance(override, dict):
        if "user_limit" in override:
            user_limit = _parse_int(override.get("user_limit"), user_limit)
        if "default_tool_limit" in override:
            default_tool_limit = _parse_int(override.get("default_tool_limit"), default_tool_limit)
        override_tool_limits = _parse_int_map(override.get("tool_limits"), {})
        if tool_name in override_tool_limits:
            return override_tool_limits[tool_name], user_limit
        if "default_tool_limit" in override and tool_name not in tool_limits:
            return default_tool_limit, user_limit
        # When user_overrides provides a per-user dict with default_tool_limit (e.g. raising quota),
        # keep explicit global tool_limits unless overridden in override.tool_limits.

    tool_limit = tool_limits.get(tool_name, default_tool_limit)
    return tool_limit, user_limit


def _get_redis_client():
    """Obtain a raw Redis client from Django's configured Redis cache, or None if unavailable."""
    configured_caches = getattr(settings, "CACHES", None) or {}
    for alias in ("redis", "default"):
        if alias not in configured_caches:
            continue
        try:
            cache_backend = caches[alias]
            client_wrapper = getattr(cache_backend, "client", None)
            get_client = getattr(client_wrapper, "get_client", None)
            if callable(get_client):
                raw_client = get_client(write=True)
                if hasattr(raw_client, "eval"):
                    return raw_client
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(
                "Failed to acquire Redis client from cache '%s' for MCP rate limit: error_type=%s",
                alias,
                type(exc).__name__,
            )
    return None


def _build_rate_limit_keys(tenant_id: str, username: str, tool_name: str) -> tuple[str, str]:
    """Build Redis Cluster safe keys sharing one `{tenant:user}` hash tag."""
    hash_tag = f"{{{_key_part(tenant_id)}:{_key_part(username)}}}"
    user_tool_key = f"{RATE_LIMIT_KEY_PREFIX}:{hash_tag}:ut:{_key_part(tool_name)}"
    user_key = f"{RATE_LIMIT_KEY_PREFIX}:{hash_tag}:u"
    return user_tool_key, user_key


def evaluate_mcp_rate_limit(
    username: str,
    tool_name: str,
    *,
    tenant_id: str = DEFAULT_TENANT_ID,
    config: dict[str, Any] | None = None,
    redis_client: Any = None,
) -> RateLimitDecision:
    """Evaluate per-(username, tool) and per-username MCP rate limits.

    Always fails open on missing Redis backend or Redis errors to protect the main query path.
    """
    cfg = config if config is not None else get_mcp_rate_limit_config()
    if not cfg["enabled"]:
        return RateLimitDecision(allowed=True, window_seconds=cfg["window_seconds"])

    normalized_user = (username or "").strip()
    normalized_tool = (tool_name or "").strip()
    if not normalized_user:
        return RateLimitDecision(allowed=True, window_seconds=cfg["window_seconds"])

    dry_run = cfg["dry_run"]
    window_seconds = cfg["window_seconds"]

    # Explicit emergency block takes precedence over dry_run, whitelist, and exempt tools.
    if normalized_user in cfg["blocked_users"]:
        return RateLimitDecision(
            allowed=False,
            limited=True,
            dry_run=False,
            scope="user_blocked",
            limit=0,
            current=0,
            window_seconds=window_seconds,
            retry_after=window_seconds,
            reason="user_blocked",
        )

    if normalized_user in cfg["whitelist_users"]:
        return RateLimitDecision(allowed=True, window_seconds=window_seconds)

    if normalized_tool and normalized_tool in cfg["exempt_tools"]:
        return RateLimitDecision(allowed=True, window_seconds=window_seconds)

    tool_limit, user_limit = _resolve_user_limits(cfg, normalized_user, normalized_tool)

    buckets: list[tuple[str, str, int]] = []
    user_tool_key, user_key = _build_rate_limit_keys(tenant_id or DEFAULT_TENANT_ID, normalized_user, normalized_tool)
    if normalized_tool and tool_limit > 0:
        buckets.append(("user_tool", user_tool_key, tool_limit))
    if user_limit > 0:
        buckets.append(("user", user_key, user_limit))

    if not buckets:
        return RateLimitDecision(allowed=True, window_seconds=window_seconds)

    client = redis_client if redis_client is not None else _get_redis_client()
    if client is None:
        return RateLimitDecision(allowed=True, window_seconds=window_seconds, reason="redis_unavailable")

    keys = [item[1] for item in buckets]
    argv = [window_seconds, *[item[2] for item in buckets]]
    try:
        result = client.eval(_RATE_LIMIT_LUA, len(keys), *keys, *argv)
        allowed_flag, breached_idx, current, retry_after = (
            int(result[0]),
            int(result[1]),
            int(result[2]),
            int(result[3]),
        )
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(
            "MCP rate limit Redis evaluation failed (fail-open), user=%s tool=%s error=%s",
            normalized_user,
            normalized_tool,
            type(exc).__name__,
        )
        return RateLimitDecision(allowed=True, window_seconds=window_seconds, reason="redis_error")

    if allowed_flag == 1:
        return RateLimitDecision(
            allowed=True,
            limited=False,
            dry_run=dry_run,
            current=current,
            window_seconds=window_seconds,
        )

    scope, _, breached_limit = buckets[max(0, min(breached_idx - 1, len(buckets) - 1))]
    return RateLimitDecision(
        allowed=dry_run,
        limited=True,
        dry_run=dry_run,
        scope=scope,
        limit=breached_limit,
        current=current,
        window_seconds=window_seconds,
        retry_after=max(1, retry_after),
        reason="rate_limited",
    )


def build_rate_limit_response(decision: RateLimitDecision, tool_name: str) -> JsonResponse:
    """Build a structured HTTP 429 response with clear guidance for Agents and programmatic callers."""
    if decision.reason == "user_blocked":
        message = (
            "当前账号的 MCP 访问已被临时限制，请联系平台管理员；"
            "若为程序化或定时轮询任务，请申请独立应用调用标准 OpenAPI，勿通过 MCP 高频轮询。"
        )
    else:
        scope_desc = f"工具 {tool_name}" if decision.scope == "user_tool" and tool_name else "MCP 总"
        message = (
            f"MCP 请求频率超限（{scope_desc}限额 {decision.limit} 次/{decision.window_seconds} 秒），"
            f"请在 {decision.retry_after} 秒后重试，请勿紧循环重试；"
            "程序化或定时轮询请改用标准 OpenAPI。"
        )

    response = JsonResponse(
        {
            "result": False,
            "code": 429,
            "message": message,
            "data": {
                "reason": decision.reason or "rate_limited",
                "scope": decision.scope,
                "tool": tool_name,
                "limit": decision.limit,
                "window_seconds": decision.window_seconds,
                "retry_after": decision.retry_after,
            },
        },
        status=429,
    )
    if decision.retry_after > 0:
        response["Retry-After"] = str(decision.retry_after)
    return response


def _resolve_tenant_id(request) -> str:
    """Resolve authenticated tenant_id without trusting spoofed headers in single-tenant mode."""
    if not getattr(settings, "ENABLE_MULTI_TENANT_MODE", False):
        return DEFAULT_TENANT_ID
    user_tenant = getattr(getattr(request, "user", None), "tenant_id", None)
    if user_tenant:
        return str(user_tenant)
    return request.META.get("HTTP_X_BK_TENANT_ID") or DEFAULT_TENANT_ID


def check_mcp_rate_limit(
    request,
    *,
    username: str | None,
    tool_name: str,
    mcp_server_name: str = "",
    permission_action: str = "",
    report_metric=None,
) -> JsonResponse | None:
    """Entry point invoked by AuthenticationMiddleware._handle_mcp_auth for every MCP call."""
    tenant_id = _resolve_tenant_id(request)
    effective_username = username or getattr(getattr(request, "user", None), "username", "") or ""
    decision = evaluate_mcp_rate_limit(effective_username, tool_name, tenant_id=tenant_id)
    if not decision.limited:
        if decision.reason in {"redis_unavailable", "redis_error"}:
            log_mcp_event(
                "rate_limit_skipped",
                request,
                level=logging.WARNING,
                reason=decision.reason,
                username=effective_username,
                tool=tool_name,
                mcp_server=mcp_server_name,
            )
        return None

    event_name = "rate_limit_dry_run_exceeded" if decision.dry_run else "rate_limited"
    log_mcp_event(
        event_name,
        request,
        level=logging.WARNING,
        username=effective_username,
        tool=tool_name,
        mcp_server=mcp_server_name,
        scope=decision.scope,
        reason=decision.reason,
        limit=decision.limit,
        current=decision.current,
        window_seconds=decision.window_seconds,
        retry_after=decision.retry_after,
        dry_run=decision.dry_run,
    )
    if callable(report_metric):
        report_metric(
            tool_name=tool_name,
            bk_biz_id=getattr(request, "biz_id", None),
            username=effective_username,
            status="rate_limited",
            permission_action=permission_action,
            mcp_server_name=mcp_server_name,
        )

    if decision.allowed:
        return None

    request.mcp_usage_tool = tool_name or getattr(request, "mcp_usage_tool", "")
    request.unified_mcp_result_code = 429
    return build_rate_limit_response(decision, tool_name)


AI_WHALE_RATE_LIMIT_KEY_PREFIX = "bkmonitor:ai_whale_mcp:rl:v1"


def evaluate_ai_whale_mcp_rate_limit(
    username: str,
    tool_name: str,
    *,
    tenant_id: str = DEFAULT_TENANT_ID,
    redis_client: Any = None,
) -> RateLimitDecision:
    """Fail-closed per-(tenant, username) rate limit dedicated to AI Whale MCP Anywhere.

    Unlike the general MCP rate limiter (which fails open), AI Whale MCP Anywhere runs
    expensive multi-source observability queries and LLM turns under personal tokens and
    MUST fail closed (503) when Redis is unavailable or misconfigured.
    """
    from ai_whale.mcp.settings import rate_limit_enabled, rate_limit_per_minute

    window_seconds = 60
    if not rate_limit_enabled():
        return RateLimitDecision(allowed=True, window_seconds=window_seconds)

    normalized_user = (username or "").strip()
    normalized_tool = (tool_name or "").strip()
    if not normalized_user:
        return RateLimitDecision(
            allowed=False,
            limited=True,
            scope="ai_whale_user",
            limit=0,
            window_seconds=window_seconds,
            retry_after=5,
            reason="missing_user",
        )

    limit = rate_limit_per_minute()
    if limit <= 0:
        return RateLimitDecision(
            allowed=False,
            limited=True,
            scope="ai_whale_config",
            limit=0,
            window_seconds=window_seconds,
            retry_after=5,
            reason="rate_limit_misconfigured",
        )

    client = redis_client if redis_client is not None else _get_redis_client()
    if client is None:
        return RateLimitDecision(
            allowed=False,
            limited=True,
            scope="ai_whale_backend",
            limit=limit,
            window_seconds=window_seconds,
            retry_after=5,
            reason="redis_unavailable",
        )

    hash_tag = f"{{{_key_part(tenant_id or DEFAULT_TENANT_ID)}:{_key_part(normalized_user)}}}"
    user_key = f"{AI_WHALE_RATE_LIMIT_KEY_PREFIX}:{hash_tag}:u"
    try:
        result = client.eval(_RATE_LIMIT_LUA, 1, user_key, window_seconds, limit)
        allowed_flag, _, current, retry_after = (
            int(result[0]),
            int(result[1]),
            int(result[2]),
            int(result[3]),
        )
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning(
            "AI Whale MCP rate limit Redis evaluation failed (fail-closed), user=%s tool=%s error=%s",
            normalized_user,
            normalized_tool,
            type(exc).__name__,
        )
        return RateLimitDecision(
            allowed=False,
            limited=True,
            scope="ai_whale_backend",
            limit=limit,
            window_seconds=window_seconds,
            retry_after=5,
            reason="redis_error",
        )

    if allowed_flag == 1:
        return RateLimitDecision(
            allowed=True,
            limited=False,
            current=current,
            limit=limit,
            window_seconds=window_seconds,
        )

    return RateLimitDecision(
        allowed=False,
        limited=True,
        scope="ai_whale_user",
        limit=limit,
        current=current,
        window_seconds=window_seconds,
        retry_after=max(1, retry_after),
        reason="rate_limited",
    )


def check_ai_whale_mcp_rate_limit(
    request,
    *,
    username: str | None,
    tool_name: str,
    mcp_server_name: str = "",
    permission_action: str = "view_business_v2",
    report_metric=None,
    redis_client: Any = None,
) -> JsonResponse | None:
    """Fail-closed rate limit entry point for AuthenticationMiddleware._handle_ai_whale_mcp_auth."""
    tenant_id = _resolve_tenant_id(request)
    effective_username = username or getattr(getattr(request, "user", None), "username", "") or ""
    decision = evaluate_ai_whale_mcp_rate_limit(
        effective_username,
        tool_name,
        tenant_id=tenant_id,
        redis_client=redis_client,
    )
    if decision.allowed:
        return None

    unavailable_reasons = {"redis_unavailable", "redis_error", "rate_limit_misconfigured", "missing_user"}
    if decision.reason in unavailable_reasons:
        log_mcp_event(
            "ai_whale_rate_limit_unavailable",
            request,
            level=logging.WARNING,
            username=effective_username,
            tool=tool_name,
            mcp_server=mcp_server_name,
            reason=decision.reason,
        )
        if callable(report_metric):
            report_metric(
                tool_name=tool_name,
                bk_biz_id=getattr(request, "biz_id", None),
                username=effective_username,
                status="rate_limit_unavailable",
                permission_action=permission_action,
                mcp_server_name=mcp_server_name,
            )
        request.mcp_usage_tool = tool_name or getattr(request, "mcp_usage_tool", "")
        request.unified_mcp_result_code = 503
        response = JsonResponse(
            {
                "result": False,
                "code": 503,
                "message": "监控小鲸限流服务暂不可用，请稍后重试。",
                "data": {
                    "reason": decision.reason,
                    "tool": tool_name,
                    "retry_after": decision.retry_after,
                },
            },
            status=503,
        )
        response["Retry-After"] = str(max(1, decision.retry_after))
        return response

    log_mcp_event(
        "rate_limited",
        request,
        level=logging.WARNING,
        username=effective_username,
        tool=tool_name,
        mcp_server=mcp_server_name,
        scope=decision.scope,
        reason=decision.reason,
        limit=decision.limit,
        current=decision.current,
        window_seconds=decision.window_seconds,
        retry_after=decision.retry_after,
        dry_run=False,
    )
    if callable(report_metric):
        report_metric(
            tool_name=tool_name,
            bk_biz_id=getattr(request, "biz_id", None),
            username=effective_username,
            status="rate_limited",
            permission_action=permission_action,
            mcp_server_name=mcp_server_name,
        )
    request.mcp_usage_tool = tool_name or getattr(request, "mcp_usage_tool", "")
    request.unified_mcp_result_code = 429
    return build_rate_limit_response(decision, tool_name)

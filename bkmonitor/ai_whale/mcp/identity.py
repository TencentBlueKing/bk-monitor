"""Verified gateway user identity and fail-closed IAM space & tool authorization for AI Whale MCP."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from ai_whale.mcp.contracts import sanitize_untrusted_text
from ai_whale.mcp.settings import parse_strict_biz_id
from bkmonitor.iam import ActionEnum, Permission
from bkmonitor.utils.request import get_request
from constants.common import DEFAULT_TENANT_ID

logger = logging.getLogger("ai_whale")


class AuthorizationUnavailable(APIException):
    status_code = 503
    default_detail = "权限服务暂不可用，本次请求未获授权，请稍后重试。"


class ObservabilityPermissionDenied(PermissionDenied):
    """PermissionDenied carrying verified resource scope and native IAM apply guide."""

    def __init__(
        self,
        detail: Any = None,
        *,
        reason: str = "permission_denied",
        action_id: str = "",
        resource: dict[str, Any] | None = None,
        apply_url: str = "",
    ):
        super().__init__(detail)
        self.reason = reason
        self.action_id = action_id
        self.resource = dict(resource) if isinstance(resource, dict) else {}
        self.apply_url = apply_url


@dataclass(frozen=True)
class WhaleActor:
    username: str
    tenant_id: str
    user: Any = None


def require_whale_actor(request: Any = None) -> WhaleActor:
    """Extract and validate the authenticated gateway user (never falls back to admin)."""
    req = request if request is not None else get_request(peaceful=True)
    if req is None:
        raise PermissionDenied("缺少已认证的用户请求上下文")
    user = getattr(req, "user", None)
    if getattr(user, "is_authenticated", False) is not True:
        raise PermissionDenied("此工具需要通过监控小鲸 MCP 使用个人身份认证")
    username = str(getattr(user, "username", "") or "").strip()
    if not username:
        raise PermissionDenied("缺少已认证的用户名")

    multi_tenant = bool(getattr(settings, "ENABLE_MULTI_TENANT_MODE", False))
    tenant_id = str(getattr(user, "tenant_id", "") or "").strip()
    if multi_tenant:
        if not tenant_id:
            raise PermissionDenied("多租户模式下缺少有效租户身份")
    else:
        tenant_id = tenant_id or DEFAULT_TENANT_ID

    return WhaleActor(username=username, tenant_id=tenant_id, user=user)


def get_strict_permission(actor: WhaleActor) -> Permission:
    """Create a Permission client with skip_check forcefully disabled (API/Worker default True!)."""
    permission = Permission(actor.username, bk_tenant_id=actor.tenant_id)
    permission.skip_check = False
    return permission


def _normalize_space_record(raw: dict[str, Any], *, tenant_id: str) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or raw.get("is_global"):
        return None
    row_tenant = raw.get("bk_tenant_id")
    if row_tenant and str(row_tenant) != tenant_id:
        return None
    if getattr(settings, "ENABLE_MULTI_TENANT_MODE", False) and not row_tenant:
        return None

    bk_biz_id = parse_strict_biz_id(raw.get("bk_biz_id"))
    if bk_biz_id is None:
        return None

    space_type_id = str(raw.get("space_type_id") or ("bkcc" if bk_biz_id > 0 else "")).strip()
    space_id = str(raw.get("space_id") or (str(bk_biz_id) if bk_biz_id > 0 else "")).strip()
    space_uid = str(raw.get("space_uid") or (f"{space_type_id}__{space_id}" if space_type_id and space_id else ""))
    space_name = sanitize_untrusted_text(raw.get("space_name") or raw.get("display_name") or "", max_length=128)
    display_name = sanitize_untrusted_text(raw.get("display_name") or space_name or str(bk_biz_id), max_length=128)
    return {
        "bk_biz_id": bk_biz_id,
        "space_uid": space_uid,
        "space_type_id": space_type_id,
        "space_id": space_id,
        "space_name": space_name,
        "display_name": display_name or str(bk_biz_id),
    }


def fetch_authorized_spaces(actor: WhaleActor) -> list[dict[str, Any]]:
    """Fetch complete list of VIEW_BUSINESS-authorized spaces; fail-closed on incomplete or errored IAM."""
    permission = get_strict_permission(actor)
    try:
        # Use list_authorized_space_records_with_status: returns (records, complete: bool)
        # and raises ProviderUnavailable on IAM failure (unlike filter_space_list_by_action_with_scope
        # whose second return value means is_all_granted and may swallow provider errors).
        raw_spaces, complete = permission.list_authorized_space_records_with_status(
            ActionEnum.VIEW_BUSINESS, using_cache=False
        )
        if complete is not True:
            raise AuthorizationUnavailable("空间权限目录返回不完整，请稍后重试。")
    except AuthorizationUnavailable:
        raise
    except Exception as exc:
        logger.warning(
            "Whale MCP authorized space lookup failed: username=%s tenant=%s error_type=%s",
            actor.username,
            actor.tenant_id,
            type(exc).__name__,
        )
        raise AuthorizationUnavailable() from exc

    if not isinstance(raw_spaces, list):
        raise AuthorizationUnavailable("空间权限目录格式无效，请稍后重试。")

    seen: set[int] = set()
    normalized: list[dict[str, Any]] = []
    for row in raw_spaces:
        item = _normalize_space_record(row, tenant_id=actor.tenant_id)
        if item is None or item["bk_biz_id"] in seen:
            continue
        seen.add(item["bk_biz_id"])
        normalized.append(item)
    normalized.sort(key=lambda r: (r["bk_biz_id"] < 0, abs(r["bk_biz_id"]), r["space_name"]))
    return normalized


def list_authorized_spaces(
    actor: WhaleActor,
    *,
    keyword: str = "",
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    spaces = fetch_authorized_spaces(actor)
    needle = (keyword or "").strip().casefold()
    if needle:
        spaces = [
            row
            for row in spaces
            if needle in row["space_name"].casefold()
            or needle in row["display_name"].casefold()
            or needle in str(row["bk_biz_id"])
            or needle in row["space_uid"].casefold()
        ]
    total = len(spaces)
    start = (page - 1) * page_size
    items = spaces[start : start + page_size]
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "has_more": start + len(items) < total,
    }


def resolve_authorized_business(
    actor: WhaleActor,
    *,
    bk_biz_id: Any = None,
    bk_biz_name: str = "",
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Resolve and strictly authorize a single target business/space."""
    parsed_id = None
    if bk_biz_id is not None:
        parsed_id = parse_strict_biz_id(bk_biz_id)
        if parsed_id is None:
            raise ValidationError({"bk_biz_id": "业务 ID 必须为有效的非零整数（不支持 -1/-2 哨兵值）"})

    clean_name = (bk_biz_name or "").strip()
    if parsed_id is None and not clean_name:
        raise ValidationError("请提供 bk_biz_id 或精确的业务全名 bk_biz_name")

    if clean_name:
        spaces = fetch_authorized_spaces(actor)
        matches = [
            row
            for row in spaces
            if row["space_name"].casefold() == clean_name.casefold()
            or row["display_name"].casefold() == clean_name.casefold()
        ]
        if parsed_id is not None:
            matches = [row for row in matches if row["bk_biz_id"] == parsed_id]
            if len(matches) != 1:
                raise PermissionDenied("指定的业务 ID 与业务名称不一致，或当前账号无权访问该业务")
            return _verify_single_biz_access(actor, matches[0]), None

        if len(matches) != 1:
            candidates = (
                matches[:10]
                if matches
                else [
                    row
                    for row in spaces
                    if clean_name.casefold() in row["space_name"].casefold()
                    or clean_name.casefold() in row["display_name"].casefold()
                ][:10]
            )
            return None, {
                "status": "needs_business",
                "resolution": "ambiguous" if len(matches) > 1 else "no_match",
                "candidates": candidates,
            }
        return _verify_single_biz_access(actor, matches[0]), None

    space = authorize_business_id(actor, parsed_id)
    return space, None


def _verify_single_biz_access(actor: WhaleActor, space: dict[str, Any]) -> dict[str, Any]:
    bk_biz_id = space["bk_biz_id"]
    permission = get_strict_permission(actor)
    try:
        allowed = permission.is_allowed_by_biz(bk_biz_id, ActionEnum.VIEW_BUSINESS)
    except Exception as exc:
        logger.warning(
            "Whale MCP VIEW_BUSINESS check failed: username=%s tenant=%s bk_biz_id=%s error_type=%s",
            actor.username,
            actor.tenant_id,
            bk_biz_id,
            type(exc).__name__,
        )
        raise AuthorizationUnavailable() from exc
    if allowed is not True:
        raise PermissionDenied("当前账号无权访问目标业务空间")
    return space


def authorize_business_id(actor: WhaleActor, bk_biz_id: int) -> dict[str, Any]:
    """Fail-closed authorization of a signed bk_biz_id within actor's tenant."""
    parsed = parse_strict_biz_id(bk_biz_id)
    if parsed is None:
        raise ValidationError({"bk_biz_id": "业务 ID 无效"})

    spaces = fetch_authorized_spaces(actor)
    matched = next((row for row in spaces if row["bk_biz_id"] == parsed), None)
    if matched is None:
        raise PermissionDenied("当前账号无权访问目标业务空间，或该业务不属于当前租户")
    return _verify_single_biz_access(actor, matched)


def authorize_observability_tool(
    actor: WhaleActor,
    bk_biz_id: int,
    tool_name: str,
    *,
    resource_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Recheck underlying resources, independently of standalone MCP business grants."""
    from ai_agent.services.alert_diagnosis_cards import sanitize_apply_url
    from ai_agent.services.observability_tools import CapturedUserContext, inprocess_request_scope
    from kernel_api.unified_mcp.permissions import AuthorizationUnavailable as UnifiedAuthUnavailable
    from kernel_api.unified_mcp.permissions import UnsupportedLogIndexSet, session_permission_state
    from kernel_api.unified_mcp.registry import NATIVE_PERMISSIONS, get_tool_registry

    try:
        tool = get_tool_registry().get(tool_name)
    except Exception as exc:
        logger.warning("Whale MCP tool registry lookup failed: tool=%s error_type=%s", tool_name, type(exc).__name__)
        raise AuthorizationUnavailable("权限目录暂不可用，本次请求未获授权，请稍后重试。") from exc

    ctx = dict(resource_context or {})
    ctx.setdefault("bk_biz_id", bk_biz_id)
    resource = NATIVE_PERMISSIONS.get(tool_name, {}).get("resource_type")
    default_action = (
        "search_log_v2"
        if resource == "indices"
        else (
            "view_apm_application_v2"
            if resource == "apm_application"
            else ("view_rum_application_v2" if resource == "rum_application" else "")
        )
    )
    if resource == "indices":
        index = ctx.get("index_set_id")
        if type(index) is not int or index <= 0 or ctx.get("target_type", "index_set") != "index_set":
            raise PermissionDenied()
    if resource in {"apm_application", "rum_application"}:
        app = ctx.get("app_name")
        if not isinstance(app, str) or not app.strip() or app != app.strip():
            raise PermissionDenied()
    native_only = resource in {"indices", "apm_application", "rum_application"} or tool_name == "get_alert_info"
    captured = CapturedUserContext(user=actor.user, username=actor.username, tenant_id=actor.tenant_id)
    try:
        with inprocess_request_scope(captured, bk_biz_id) as scoped_request:
            try:
                state = session_permission_state(
                    tool,
                    scoped_request,
                    bk_biz_id,
                    ctx,
                    include_apply_guide=True,
                    native_only=native_only,
                )
            except TypeError as type_err:
                if "include_apply_guide" not in str(type_err):
                    raise
                state = session_permission_state(
                    tool,
                    scoped_request,
                    bk_biz_id,
                    ctx,
                    native_only=native_only,
                )
    except UnsupportedLogIndexSet as exc:
        raise ObservabilityPermissionDenied(reason="unsupported_log_index_set", resource={}) from exc
    except (PermissionDenied, ValidationError) as exc:
        raise ObservabilityPermissionDenied(reason="permission_denied", action_id=default_action, resource={}) from exc
    except UnifiedAuthUnavailable as exc:
        raise AuthorizationUnavailable() from exc
    except Exception as exc:
        logger.warning(
            "Whale MCP tool IAM check failed: username=%s tenant=%s bk_biz_id=%s tool=%s error_type=%s",
            actor.username,
            actor.tenant_id,
            bk_biz_id,
            tool_name,
            type(exc).__name__,
        )
        raise AuthorizationUnavailable() from exc

    decision = state.get("state") if isinstance(state, dict) else None
    if decision == "granted" and (not native_only or state.get("authorization_source") == "native"):
        return state
    if decision in {"unavailable", "error"}:
        raise AuthorizationUnavailable()
    guide = (
        state if not native_only or getattr(tool, "native_only", False) else (state.get("fallback_permission") or {})
    )
    guide = guide if isinstance(guide, dict) else {}
    res_meta = state.get("resource") if isinstance(state, dict) and isinstance(state.get("resource"), dict) else {}
    verified_resource: dict[str, Any] = {}
    if resource == "indices":
        idx_str = str(res_meta.get("index_set_id") or "").strip()
        if idx_str:
            verified_resource["index_set_id"] = int(idx_str) if idx_str.isdigit() else idx_str
    elif resource in {"apm_application", "rum_application"}:
        verified_resource["app_name"] = app
    raise ObservabilityPermissionDenied(
        f"当前账号缺少访问该观测数据所需的权限（{tool_name}）",
        reason="permission_denied",
        action_id=str(guide.get("action_id") or default_action).strip(),
        resource=verified_resource,
        apply_url=sanitize_apply_url(guide.get("apply_url")),
    )


def authorize_log_index_sets_batch(
    actor: WhaleActor,
    bk_biz_id: int,
    tool_name: str,
    index_set_ids: list[int],
) -> None:
    """Batch-verify native IAM permissions across multiple log index sets sharing one catalog read."""
    from ai_agent.services.observability_tools import CapturedUserContext, inprocess_request_scope
    from kernel_api.unified_mcp.permissions import AuthorizationUnavailable as UnifiedAuthUnavailable
    from kernel_api.unified_mcp.permissions import batch_session_log_index_permissions
    from kernel_api.unified_mcp.registry import get_tool_registry

    try:
        tool = get_tool_registry().get(tool_name)
    except Exception as exc:
        logger.warning("Whale MCP tool registry lookup failed: tool=%s error_type=%s", tool_name, type(exc).__name__)
        raise AuthorizationUnavailable("权限目录暂不可用，本次请求未获授权，请稍后重试。") from exc

    captured = CapturedUserContext(user=actor.user, username=actor.username, tenant_id=actor.tenant_id)
    try:
        with inprocess_request_scope(captured, bk_biz_id) as scoped_request:
            allowed = batch_session_log_index_permissions(tool, scoped_request, bk_biz_id, index_set_ids)
    except (PermissionDenied, ValidationError) as exc:
        raise PermissionDenied() from exc
    except UnifiedAuthUnavailable as exc:
        raise AuthorizationUnavailable() from exc
    except Exception as exc:
        logger.warning(
            "Whale MCP batch log IAM check failed: username=%s tenant=%s bk_biz_id=%s tool=%s error_type=%s",
            actor.username,
            actor.tenant_id,
            bk_biz_id,
            tool_name,
            type(exc).__name__,
        )
        raise AuthorizationUnavailable() from exc

    if not allowed:
        raise PermissionDenied(f"当前账号缺少访问该观测数据所需的权限（{tool_name}）")


def authorize_incident_view(actor: WhaleActor, bk_biz_id: int) -> None:
    """Verify native VIEW_BUSINESS permission for replaying incident-linked evidence."""
    from ai_agent.services.observability_tools import CapturedUserContext, inprocess_request_scope
    from kernel_api.unified_mcp.permissions import ensure_session_monitor_business_permission

    captured = CapturedUserContext(user=actor.user, username=actor.username, tenant_id=actor.tenant_id)
    try:
        with inprocess_request_scope(captured, bk_biz_id) as scoped_request:
            ensure_session_monitor_business_permission(scoped_request, bk_biz_id, (ActionEnum.VIEW_BUSINESS.id,))
    except (PermissionDenied, ValidationError) as exc:
        raise PermissionDenied("当前账号缺少查看关联故障所需的权限") from exc
    except Exception as exc:
        logger.warning(
            "Whale MCP incident view IAM check failed: username=%s tenant=%s bk_biz_id=%s error_type=%s",
            actor.username,
            actor.tenant_id,
            bk_biz_id,
            type(exc).__name__,
        )
        raise AuthorizationUnavailable() from exc

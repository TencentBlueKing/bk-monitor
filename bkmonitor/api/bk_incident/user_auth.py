"""Lightweight gateway user-credential extraction without importing heavy DRF resource registries."""

from __future__ import annotations

from typing import Any

from bkmonitor.utils.request import get_request

_FORBIDDEN_GATEWAY_USER_AUTH_KEYS = frozenset({"bk_app_code", "bk_app_secret", "bk_username"})


def clean_gateway_user_auth(raw_auth: Any) -> dict[str, str]:
    if not isinstance(raw_auth, dict):
        return {}
    return {
        str(key): str(val).strip()
        for key, val in raw_auth.items()
        if str(key) not in _FORBIDDEN_GATEWAY_USER_AUTH_KEYS and isinstance(val, str) and val.strip()
    }


def _resolve_login_ticket(req: Any) -> Any:
    from core.drf_resource.contrib.api import get_bk_login_ticket

    return get_bk_login_ticket(req)


def _resolve_oauth_access_token(req: Any) -> str:
    from bkoauth.client import oauth_client

    token = oauth_client.get_access_token(req)
    return str(getattr(token, "access_token", "") or "").strip()


def extract_gateway_user_auth(request: Any = None) -> dict[str, str]:
    """Extract verifiable user credentials (bk_ticket/bk_token/access_token) for downstream APIGW calls."""
    req = request if request is not None else get_request(peaceful=True)
    if req is None or getattr(req, "external_user", None):
        return {}

    has_cookies = hasattr(req, "COOKIES") and bool(getattr(req, "COOKIES", None))
    has_query = hasattr(req, "GET") and bool(getattr(req, "GET", None))
    is_rio_fn = getattr(req, "is_rio", None)
    is_rio = bool(callable(is_rio_fn) and is_rio_fn())

    if (has_cookies or has_query or is_rio) and callable(is_rio_fn):
        try:
            cleaned = clean_gateway_user_auth(_resolve_login_ticket(req))
            if cleaned:
                return cleaned
        except Exception:  # pylint: disable=broad-except
            pass

    if has_cookies:
        try:
            access_token = _resolve_oauth_access_token(req)
            if access_token:
                return {"access_token": access_token}
        except Exception:  # pylint: disable=broad-except
            return {}

    meta = getattr(req, "META", None)
    jwt_obj = getattr(req, "jwt", None)
    jwt_user = getattr(jwt_obj, "user", None)
    req_user = getattr(req, "user", None)
    if (
        isinstance(meta, dict)
        and meta.get("HTTP_X_BKAPI_FROM") == "apigw"
        and getattr(jwt_obj, "is_valid", False) is True
        and isinstance(jwt_user, dict)
        and jwt_user.get("verified") is True
        and isinstance(jwt_user.get("username"), str)
        and jwt_user["username"].strip()
        and jwt_user["username"].strip() == str(getattr(req_user, "username", "") or "").strip()
    ):
        auth_header = meta.get("HTTP_AUTHORIZATION")
        if isinstance(auth_header, str) and auth_header.startswith("Bearer "):
            bearer = auth_header[7:].strip()
            if bearer and not any(ch.isspace() for ch in bearer):
                return {"access_token": bearer}

    return {}

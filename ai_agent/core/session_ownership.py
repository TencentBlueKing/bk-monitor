"""Session ownership checks shared by list and detail reads, independent of the AIDEV SDK."""

from rest_framework.exceptions import NotFound


def _conflicting_owner(row, username):
    return any(row.get(field) not in (None, "", username) for field in ("created_by", "username", "bk_username"))


def verify_owned_session_response(response, *, session_code, username):
    """Reject conflicting detail responses. Only sessions without an explicit owner need a list lookup."""
    session = response.get("data") if isinstance(response, dict) and response.get("result") is not False else None
    if (
        not username
        or not isinstance(session, dict)
        or _conflicting_owner(session, username)
        or session.get("session_code") not in (None, "", session_code)
    ):
        raise NotFound("会话不存在或无权访问")
    return bool(session.get("created_by") or session.get("username") or session.get("bk_username"))

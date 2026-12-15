"""Offline security, middleware gate, fail-closed rate limit, serializer, and renderer tests for AI Whale MCP."""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import django
import pytest
from django.apps import apps
from django.conf import settings
from django.http import HttpResponse
from django.test import RequestFactory
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response

_BKMONITOR_ROOT = Path(__file__).resolve().parents[2]
_REPO_ROOT = _BKMONITOR_ROOT.parent
for _p in (str(_BKMONITOR_ROOT), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ai_whale.tests.offline_settings")
if not apps.ready:
    django.setup()

from ai_whale.mcp.coordination import ConcurrentRunLimitExceeded, IdempotencyConflict
from ai_whale.mcp.identity import AuthorizationUnavailable
from kernel_api.middlewares.authentication import AuthenticationMiddleware
from kernel_api.middlewares.mcp_rate_limit import check_ai_whale_mcp_rate_limit, evaluate_ai_whale_mcp_rate_limit
from kernel_api.resource.ai_whale_mcp import (
    AIWhaleMCPRenderer,
    WhaleAskResource,
    WhaleCancelRunResource,
    WhaleGetAlertEvidenceResource,
    WhaleGetDutyBriefResource,
    WhaleGetSessionResource,
    WhaleListSessionsResource,
    WhaleListSpacesResource,
)
from kernel_api.unified_mcp import permissions as mcp_audit, registry as unified_registry

_VIEW_SPEC = importlib.util.spec_from_file_location(
    "kernel_api_v4_ai_whale_mcp_offline",
    _BKMONITOR_ROOT / "kernel_api" / "views" / "v4" / "ai_whale_mcp.py",
)
_VIEW_MOD = importlib.util.module_from_spec(_VIEW_SPEC)
_VIEW_SPEC.loader.exec_module(_VIEW_MOD)
AIWhaleMCPViewSet = _VIEW_MOD.AIWhaleMCPViewSet


class _FakeRedis:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.counts: dict[str, int] = {}

    def eval(self, _script, _numkeys, key, window, limit):
        if self.fail:
            raise RuntimeError("redis connection lost")
        cur = self.counts.get(key, 0)
        if cur >= int(limit):
            return [0, 1, cur, int(window)]
        cur += 1
        self.counts[key] = cur
        return [1, 0, cur, 0]


def _make_request(
    path="/api/v4/ai_whale_mcp/whale_list_spaces/",
    *,
    method="POST",
    body=None,
    query_string="",
    content_type="application/json",
    apigw=True,
    mcp_server="bk-monitor-prod-ai-whale",
    tenant_id="",
    extra_meta=None,
):
    factory = RequestFactory()
    full_path = f"{path}?{query_string}" if query_string else path
    if method == "POST":
        raw = json.dumps(body) if isinstance(body, dict) else (body or "{}")
        request = factory.post(full_path, data=raw, content_type=content_type)
    else:
        request = factory.generic(method, full_path)
    if apigw:
        request.META["HTTP_X_BKAPI_FROM"] = "apigw"
        request.META["HTTP_X_BKAPI_JWT"] = "synthetic-jwt-token-must-not-log"
    if mcp_server:
        request.META["HTTP_X_BKAPI_MCP_SERVER_NAME"] = mcp_server
    if tenant_id:
        request.META["HTTP_X_BK_TENANT_ID"] = tenant_id
    if extra_meta:
        request.META.update(extra_meta)
    return request


@pytest.fixture
def patched_middleware(monkeypatch):
    mw = AuthenticationMiddleware(get_response=lambda r: HttpResponse("ok"))
    monkeypatch.setattr(mw, "get_apigw_public_keys", lambda: {"default": "pub"})
    monkeypatch.setattr(mw, "_report_mcp_metric", Mock())
    monkeypatch.setattr(settings, "AI_WHALE_ANYWHERE_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "AI_WHALE_ANYWHERE_PILOT_USERS", {"system": ["alice"]}, raising=False)
    monkeypatch.setattr(settings, "AI_WHALE_ANYWHERE_RATE_LIMIT_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "AI_WHALE_ANYWHERE_RATE_LIMIT_PER_MINUTE", 2, raising=False)
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", False, raising=False)

    fake_redis = _FakeRedis()
    monkeypatch.setattr("kernel_api.middlewares.mcp_rate_limit._get_redis_client", lambda: fake_redis)

    def _install_jwt(*, valid=True, verified=True, username="alice", app_code="bk_monitorv3", user_tenant="system"):
        class _FakeBkJWTClient:
            JWT_KEY_NAME = "HTTP_X_BKAPI_JWT"

            def __init__(self, *_a, **_kw):
                self.is_valid = valid
                self.user = {"username": username, "verified": verified}
                self.app = {"app_code": app_code}

            def validate(self):
                return valid, "" if valid else "secret-jwt-failure-detail"

        monkeypatch.setattr("kernel_api.middlewares.authentication.BkJWTClient", _FakeBkJWTClient)
        monkeypatch.setattr(
            "kernel_api.middlewares.authentication.auth.authenticate",
            lambda username, bk_tenant_id="system": SimpleNamespace(
                username=username, tenant_id=user_tenant, is_authenticated=True
            ),
        )

    _install_jwt()
    return mw, fake_redis, _install_jwt


def test_middleware_dedicated_gate_enforces_all_security_invariants(patched_middleware, monkeypatch, caplog):
    mw, fake_redis, install_jwt = patched_middleware
    caplog.set_level(logging.INFO, logger=mcp_audit.__name__)
    login_exempt_view = SimpleNamespace(login_exempt=True)

    # 1. Invalid routes & format suffixes rejected before login_exempt.
    assert mw.process_view(_make_request("/api/v4/ai_whale_mcp/unknown_tool/"), login_exempt_view).status_code == 403
    assert mw.process_view(_make_request("/api/v4/ai_whale_mcp/whale_ask.json"), login_exempt_view).status_code == 403

    # 2. Non-POST, X-Async-Task, query params, non-JSON content type all rejected.
    assert mw.process_view(_make_request(method="GET"), login_exempt_view).status_code == 405
    assert mw.process_view(_make_request(extra_meta={"HTTP_X_ASYNC_TASK": "1"}), login_exempt_view).status_code == 403
    # Empty X-Async-Task header must ALSO be rejected (presence check, not truthiness!).
    assert mw.process_view(_make_request(extra_meta={"HTTP_X_ASYNC_TASK": ""}), login_exempt_view).status_code == 403
    assert mw.process_view(_make_request(query_string="bk_biz_id=2"), login_exempt_view).status_code == 400
    assert mw.process_view(_make_request(content_type="text/plain"), login_exempt_view).status_code == 415

    # 3. Missing APIGW JWT, invalid JWT, unverified user, or wrong MCP Server rejected (no ApiAuthToken fallback!).
    assert (
        mw.process_view(
            _make_request(apigw=False, extra_meta={"HTTP_AUTHORIZATION": "Bearer some-api-token"}),
            login_exempt_view,
        ).status_code
        == 403
    )
    install_jwt(valid=False)
    assert mw.process_view(_make_request(), login_exempt_view).status_code == 403
    assert "secret-jwt-failure-detail" not in caplog.text

    install_jwt(valid=True, verified=False)
    assert mw.process_view(_make_request(), login_exempt_view).status_code == 403

    install_jwt(valid=True, verified=True)
    assert mw.process_view(_make_request(mcp_server="bk-monitor-prod-alarm"), login_exempt_view).status_code == 403

    # 4. Multi-tenant enforcement: missing or mismatched tenant rejected.
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", True, raising=False)
    monkeypatch.setattr(settings, "AI_WHALE_ANYWHERE_PILOT_USERS", {"tenant-a": ["alice"]}, raising=False)
    assert mw.process_view(_make_request(tenant_id=""), login_exempt_view).status_code == 403
    install_jwt(user_tenant="tenant-b")
    assert mw.process_view(_make_request(tenant_id="tenant-a"), login_exempt_view).status_code == 403
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", False, raising=False)
    monkeypatch.setattr(settings, "AI_WHALE_ANYWHERE_PILOT_USERS", {"system": ["alice"]}, raising=False)

    # 5. Non-pilot user rejected with 403.
    install_jwt(username="charlie")
    assert mw.process_view(_make_request(), login_exempt_view).status_code == 403

    # 6. Valid pilot user passes, skip_check=False, biz_id=None, audit logs omit sensitive payload!
    install_jwt(username="alice")
    req = _make_request(
        "/api/v4/ai_whale_mcp/whale_ask/",
        body={"message": "SUPER_SECRET_USER_QUESTION_999", "idempotency_key": "IDEM_SECRET_888"},
    )
    assert mw.process_view(req, login_exempt_view) is None
    assert req.skip_check is False
    assert req.biz_id is None
    assert req.mcp_usage_entry_point == "ai_whale_mcp"
    mw.process_response(req, HttpResponse(status=200))
    for secret in ("SUPER_SECRET_USER_QUESTION_999", "IDEM_SECRET_888", "synthetic-jwt-token-must-not-log"):
        assert secret not in caplog.text


def test_fail_closed_rate_limiter_returns_429_and_503(patched_middleware, monkeypatch):
    mw, fake_redis, _ = patched_middleware
    view = SimpleNamespace()

    # Limit is 2/min: 1st and 2nd pass, 3rd returns 429 with Retry-After.
    assert mw.process_view(_make_request(), view) is None
    assert mw.process_view(_make_request(), view) is None
    resp_429 = mw.process_view(_make_request(), view)
    assert resp_429 is not None
    assert resp_429.status_code == 429
    assert int(resp_429["Retry-After"]) >= 1

    # Redis unavailable -> FAIL CLOSED 503 with Retry-After (never fail-open!).
    monkeypatch.setattr("kernel_api.middlewares.mcp_rate_limit._get_redis_client", lambda: None)
    resp_503_none = mw.process_view(_make_request(), view)
    assert resp_503_none.status_code == 503
    assert int(resp_503_none["Retry-After"]) >= 1

    # Redis eval error -> FAIL CLOSED 503 with Retry-After.
    monkeypatch.setattr("kernel_api.middlewares.mcp_rate_limit._get_redis_client", lambda: _FakeRedis(fail=True))
    resp_503_err = mw.process_view(_make_request(), view)
    assert resp_503_err.status_code == 503
    assert int(resp_503_err["Retry-After"]) >= 1

    # Misconfigured non-positive limit -> FAIL CLOSED 503.
    monkeypatch.setattr(settings, "AI_WHALE_ANYWHERE_RATE_LIMIT_PER_MINUTE", 0, raising=False)
    decision = evaluate_ai_whale_mcp_rate_limit("alice", "whale_ask", redis_client=fake_redis)
    assert decision.allowed is False
    assert decision.reason == "rate_limit_misconfigured"
    req = _make_request()
    req.user = SimpleNamespace(username="alice", tenant_id="system")
    resp_cfg = check_ai_whale_mcp_rate_limit(req, username="alice", tool_name="whale_ask", redis_client=fake_redis)
    assert resp_cfg.status_code == 503


def test_strict_serializers_and_renderer_preserve_artifact_spec():
    # Unknown keys rejected across resources.
    for res_cls, valid_payload in (
        (WhaleListSpacesResource, {"page": 1, "page_size": 10}),
        (WhaleGetDutyBriefResource, {"bk_biz_id": -100, "lookback_hours": 12}),
        (WhaleGetAlertEvidenceResource, {"alert_id": "123456"}),
        (WhaleListSessionsResource, {"page": 1, "include_spaces": True}),
        (WhaleGetSessionResource, {"request_id": str(uuid.uuid4())}),
        (WhaleAskResource, {"message": "hello", "idempotency_key": "k-1", "bk_biz_id": 2}),
        (WhaleCancelRunResource, {"request_id": str(uuid.uuid4())}),
    ):
        ser = res_cls.RequestSerializer(data=valid_payload)
        assert ser.is_valid(), ser.errors

        bad_ser = res_cls.RequestSerializer(data={**valid_payload, "unexpected_param": 1})
        with pytest.raises(ValidationError):
            bad_ser.is_valid(raise_exception=True)

    # Booleans must NOT coerce to integers; sentinels 0/-1/-2 rejected.
    with pytest.raises(ValidationError):
        WhaleAskResource.RequestSerializer(
            data={"message": "hi", "idempotency_key": "k1", "bk_biz_id": 2, "wait_seconds": True}
        ).is_valid(raise_exception=True)
    with pytest.raises(ValidationError):
        WhaleGetDutyBriefResource.RequestSerializer(data={"bk_biz_id": -1}).is_valid(raise_exception=True)

    # AIWhaleMCPRenderer MUST NOT rename nested artifact spec keys like app_id / biz_id / plat_id.
    payload = {
        "schema_version": "1.0",
        "artifacts": [
            {
                "publication_id": "pub-1",
                "component": "metric_series",
                "spec": {"app_id": "demo-app", "biz_id": 2, "plat_id": 0},
            }
        ],
    }
    rendered = AIWhaleMCPRenderer().get_result(payload, renderer_context={"response": Response(status=200)})
    assert rendered["result"] is True
    assert rendered["data"]["artifacts"][0]["spec"] == {"app_id": "demo-app", "biz_id": 2, "plat_id": 0}


def test_viewset_blocks_async_header_and_maps_exact_http_statuses():
    viewset = AIWhaleMCPViewSet()
    req_with_empty_async = _make_request(extra_meta={"HTTP_X_ASYNC_TASK": ""})
    with pytest.raises(PermissionDenied):
        viewset.initial(req_with_empty_async)

    for exc, expected_code, expect_retry in (
        (ValidationError({"bk_biz_id": "invalid"}), 400, False),
        (PermissionDenied("denied"), 403, False),
        (NotFound("missing"), 404, False),
        (IdempotencyConflict(), 409, False),
        (ConcurrentRunLimitExceeded(), 429, True),
        (AuthorizationUnavailable(), 503, True),
        (RuntimeError("SENSITIVE_DB_SQL_LEAK_XYZ"), 500, False),
    ):
        req = _make_request()
        viewset.request = req
        resp = viewset.handle_exception(exc)
        assert resp.status_code == expected_code
        assert resp.data["result"] is False
        assert resp.data["code"] == expected_code
        assert req.unified_mcp_response_failed is True
        assert req.unified_mcp_result_code == expected_code
        if expect_retry:
            assert int(resp["Retry-After"]) >= 1
        if expected_code == 500:
            assert "SENSITIVE_DB_SQL_LEAK_XYZ" not in str(resp.data)


def test_unified_mcp_never_discovers_whale_tools():
    root = _BKMONITOR_ROOT / "support-files" / "apigw" / "resources" / "internal" / "user"
    reg = unified_registry.load_tool_registry(root)
    for op in (
        "whale_list_spaces",
        "whale_get_duty_brief",
        "whale_get_alert_evidence",
        "whale_list_sessions",
        "whale_get_session",
        "whale_ask",
        "whale_cancel_run",
    ):
        assert op not in reg.names
        with pytest.raises(KeyError):
            reg.get(op)

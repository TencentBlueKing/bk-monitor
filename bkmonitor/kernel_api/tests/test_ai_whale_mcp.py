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
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404, HttpResponse
from django.test import RequestFactory
from rest_framework.exceptions import (
    APIException,
    AuthenticationFailed,
    NotAcceptable,
    NotFound,
    PermissionDenied,
    UnsupportedMediaType,
    ValidationError,
)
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
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", False, raising=False)

    fake_redis = _FakeRedis()
    monkeypatch.setattr("kernel_api.middlewares.mcp_rate_limit._get_redis_client", lambda: fake_redis)

    def _install_jwt(
        *,
        valid=True,
        verified=True,
        username="user-a",
        app_code="bk_monitorv3",
        user_tenant="system",
        signed_tenant=None,
    ):
        class _FakeBkJWTClient:
            JWT_KEY_NAME = "HTTP_X_BKAPI_JWT"

            def __init__(self, *_a, **_kw):
                self.is_valid = valid
                self.user = {"username": username, "verified": verified, "tenant_id": signed_tenant}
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
    assert mw.process_view(_make_request(tenant_id=""), login_exempt_view).status_code == 403
    install_jwt(user_tenant="tenant-a", signed_tenant="tenant-b")
    assert mw.process_view(_make_request(tenant_id="tenant-a"), login_exempt_view).status_code == 403
    install_jwt(user_tenant="tenant-b")
    local = Mock()
    local.return_value.values_list.return_value.first.return_value = "tenant-b"
    monkeypatch.setattr("kernel_api.middlewares.authentication.User.objects.filter", local)
    assert mw.process_view(_make_request(tenant_id="tenant-a"), login_exempt_view).status_code == 403
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", False, raising=False)

    # Any verified personal account can pass the gate. The server header is mandatory.
    install_jwt(username="user-b")
    assert mw.process_view(_make_request(mcp_server=""), login_exempt_view).status_code == 403
    assert mw.process_view(_make_request(), login_exempt_view) is None

    # Ensure no exemption survives and audit events omit the payload.
    install_jwt(username="user-a")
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

    # One shared bucket for all seven tools, even with the general MCP limiter disabled.
    for _ in range(60):
        assert mw.process_view(_make_request(), view) is None
    resp_429 = mw.process_view(_make_request("/api/v4/ai_whale_mcp/whale_ask/"), view)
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


def test_strict_serializers_and_renderer_preserve_artifact_spec():
    # Unknown keys rejected across resources.
    for res_cls, valid_payload in (
        (WhaleListSpacesResource, {"page": 1, "page_size": 10}),
        (WhaleGetDutyBriefResource, {"bk_biz_id": -100, "lookback_hours": 12}),
        (WhaleGetAlertEvidenceResource, {"alert_id": "123456"}),
        (WhaleListSessionsResource, {"page": 1, "bk_biz_name": "Demo Space", "include_spaces": True}),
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
        (AuthenticationFailed(), 401, False),
        (NotAcceptable(), 406, False),
        (UnsupportedMediaType("text/plain"), 415, False),
        (PermissionDenied("denied"), 403, False),
        (NotFound("missing"), 404, False),
        (IdempotencyConflict(), 409, False),
        (ConcurrentRunLimitExceeded(), 429, True),
        (AuthorizationUnavailable(), 503, True),
        (RuntimeError("SENSITIVE_DB_SQL_LEAK_XYZ"), 500, False),
        (APIException("SENSITIVE_DB_SQL_LEAK_XYZ"), 500, False),
    ):
        req = _make_request()
        viewset.request = req
        resp = viewset.handle_exception(exc)
        assert resp.status_code == expected_code
        assert resp.data["result"] is False
        assert resp.data["code"] == expected_code
        rendered = AIWhaleMCPRenderer().render(resp.data, renderer_context={"request": req, "response": resp})
        assert isinstance(rendered, bytes)
        envelope = json.loads(rendered)
        assert envelope == resp.data
        assert envelope["data"]["error_code"] == ("InternalServerError" if expected_code == 500 else type(exc).__name__)
        if expected_code == 400:
            assert envelope["data"]["errors"] == {"bk_biz_id": "invalid"}
        assert req.unified_mcp_response_failed is True
        assert req.unified_mcp_result_code == expected_code
        if expect_retry:
            assert int(resp["Retry-After"]) >= 1
        if expected_code == 500:
            assert "SENSITIVE_DB_SQL_LEAK_XYZ" not in str(resp.data)


@pytest.mark.parametrize(
    "exception,status,code", [(Http404, 404, "NotFound"), (DjangoPermissionDenied, 403, "PermissionDenied")]
)
def test_django_exceptions_use_mcp_envelope(exception, status, code):
    view = AIWhaleMCPViewSet()
    view.request = _make_request()
    response = view.handle_exception(exception("private detail"))
    assert response.status_code == response.data["code"] == status
    assert response.data["result"] is False and response.data["trace_id"]
    assert response.data["data"] == {"error_code": code}
    assert "private detail" not in str(response.data)
    assert view.request.unified_mcp_result_code == status


def test_renderer_adds_missing_trace_id_without_mutating_error_envelope(monkeypatch):
    monkeypatch.setattr("bkmonitor.utils.request.get_mcp_trace_id", lambda request: "new-trace")
    error = {"result": False, "code": 409, "message": "conflict", "data": {"error_code": "conflict"}}
    context = {"response": Response(status=409)}
    assert json.loads(AIWhaleMCPRenderer().render(error, renderer_context=context)) == {
        **error,
        "trace_id": "new-trace",
    }
    assert "trace_id" not in error
    error["trace_id"] = "original"
    assert json.loads(AIWhaleMCPRenderer().render(error, renderer_context=context)) == error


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


@pytest.mark.parametrize("local_tenant,expected", [(None, 403), ("", 403), ("other", 403), ("tenant-a", 200)])
def test_unsigned_header_cannot_provision_a_tenant(patched_middleware, monkeypatch, local_tenant, expected):
    mw, _, install = patched_middleware
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", True)
    install(user_tenant="tenant-a")
    local = Mock()
    local.return_value.values_list.return_value.first.return_value = local_tenant
    monkeypatch.setattr("kernel_api.middlewares.authentication.User.objects.filter", local)
    authenticate = Mock(return_value=SimpleNamespace(username="user-a", tenant_id="tenant-a", is_authenticated=True))
    monkeypatch.setattr("kernel_api.middlewares.authentication.auth.authenticate", authenticate)
    response = mw.process_view(_make_request(tenant_id="tenant-a"), SimpleNamespace())
    if expected == 403:
        assert response.status_code == expected
        authenticate.assert_not_called()
    else:
        assert response is None
        authenticate.assert_called_once_with(username="user-a", bk_tenant_id=local_tenant)
    local.reset_mock()
    install(signed_tenant="tenant-a", user_tenant="tenant-a")
    assert mw.process_view(_make_request(tenant_id="tenant-a"), SimpleNamespace()) is None
    local.assert_not_called()


def test_whale_middleware_errors_include_typed_code_and_trace(patched_middleware, monkeypatch):
    mw, _, install = patched_middleware
    view = SimpleNamespace()
    install(valid=False)
    denied = mw.process_view(_make_request(), view)
    missing_headers = mw.process_view(_make_request(apigw=False, mcp_server=""), view)
    install()
    limited_client = Mock()
    limited_client.eval.return_value = [0, 60, 61, 7]
    monkeypatch.setattr("kernel_api.middlewares.mcp_rate_limit._get_redis_client", lambda: limited_client)
    limited = mw.process_view(_make_request(), view)
    limited_client.eval.side_effect = TimeoutError()
    unavailable = mw.process_view(_make_request(), view)
    for response, code, error in [
        (denied, 403, "PermissionDenied"),
        (missing_headers, 403, "PermissionDenied"),
        (limited, 429, "Throttled"),
        (unavailable, 503, "RateLimitUnavailable"),
    ]:
        body = json.loads(response.content)
        assert set(body) == {"result", "code", "message", "data", "trace_id"}
        assert body["code"] == response.status_code == code and not body["result"]
        assert body["data"]["error_code"] == error and body["trace_id"]
    assert limited["Retry-After"] == "7" and unavailable["Retry-After"] == "5"


def test_list_sessions_resource_records_audit_biz_from_resolved_bk_biz_name(monkeypatch):
    req = _make_request("/api/v4/ai_whale_mcp/whale_list_sessions/", body={"bk_biz_name": "Order Core"})
    req.user = SimpleNamespace(username="user-a", tenant_id="system", is_authenticated=True)
    monkeypatch.setattr("kernel_api.resource.ai_whale_mcp.get_request", lambda peaceful=False: req)
    monkeypatch.setattr("ai_whale.mcp.identity.get_request", lambda peaceful=False: req)
    monkeypatch.setattr(
        "kernel_api.resource.ai_whale_mcp.list_whale_sessions",
        lambda actor, **kwargs: {
            "schema_version": "1.0",
            "scope": {
                "bk_biz_id": 300,
                "space_uid": "bkcc__300",
                "space_name": "Order Core",
                "display_name": "Order Core",
            },
            "items": [],
            "total": 0,
            "page": kwargs["page"],
            "page_size": kwargs["page_size"],
            "has_more": False,
        }
        if kwargs["bk_biz_name"] == "Order Core"
        else {"schema_version": "1.0", "status": "needs_business", "resolution": "ambiguous", "candidates": []},
    )

    res = WhaleListSessionsResource().perform_request(
        {"bk_biz_id": None, "bk_biz_name": "Order Core", "page": 1, "page_size": 20, "include_spaces": False}
    )
    assert res["scope"]["bk_biz_id"] == 300
    assert req.biz_id == 300

    req_ambig = _make_request("/api/v4/ai_whale_mcp/whale_list_sessions/", body={"bk_biz_name": "Dup"})
    req_ambig.user = req.user
    req_ambig.biz_id = None
    monkeypatch.setattr("kernel_api.resource.ai_whale_mcp.get_request", lambda peaceful=False: req_ambig)
    monkeypatch.setattr("ai_whale.mcp.identity.get_request", lambda peaceful=False: req_ambig)
    ambig = WhaleListSessionsResource().perform_request(
        {"bk_biz_id": None, "bk_biz_name": "Dup", "page": 1, "page_size": 20, "include_spaces": False}
    )
    assert ambig["status"] == "needs_business"
    assert req_ambig.biz_id is None

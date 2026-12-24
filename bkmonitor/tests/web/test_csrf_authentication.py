import json
import re
from base64 import b64encode
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from apigw_manager.apigw.providers import DecodedJWT
from corsheaders.middleware import CorsMiddleware
from django.http import HttpResponse
from django.middleware.csrf import CSRF_SESSION_KEY, get_token, rotate_token
from django.test import RequestFactory
from django.utils.module_loading import import_string
from rest_framework.authentication import BasicAuthentication
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from bkmonitor.middlewares import authentication
from bkmonitor.models import ApiAuthToken
from bkmonitor.utils.local import local
from bkmonitor.views.renderers import MonitorJSONRenderer
from config import default as default_config
from config.role.web import REST_FRAMEWORK
from core.drf_resource.exceptions import custom_exception_handler
from core.errors.common import DrfApiError
from monitor_adapter.home.views import external_callback, report_callback
from monitor_web.commons.context.resources import GetContextResource
from monitor_web.grafana.views import GrafanaViewSet


@pytest.fixture
def browser_request(settings):
    settings.CSRF_USE_SESSIONS = True
    raw = RequestFactory().post("/", {"name": "sample"})
    raw.user = SimpleNamespace(username="operator", is_authenticated=True, is_active=True)
    raw.biz_id = 1
    raw.session = {}
    return raw


def web_authentication_classes():
    return tuple(import_string(path) for path in REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"])


def web_request(raw):
    return Request(
        raw,
        parsers=[FormParser(), MultiPartParser()],
        authenticators=[auth_class() for auth_class in web_authentication_classes()],
    )


@pytest.mark.parametrize("with_token", [True, False])
def test_cookie_write_uses_session_csrf(browser_request, with_token):
    token = get_token(browser_request)
    browser_request.session[CSRF_SESSION_KEY] = browser_request.META["CSRF_COOKIE"]
    if with_token:
        browser_request.META["HTTP_X_CSRFTOKEN"] = token
        assert web_request(browser_request).user is browser_request.user
    else:
        with pytest.raises(PermissionDenied, match="CSRF"):
            web_request(browser_request).user


def test_session_rotation_rejects_before_save_and_refreshes_identity(browser_request, monkeypatch):
    save = Mock()

    class SaveView(APIView):
        authentication_classes = web_authentication_classes()
        permission_classes = []
        throttle_classes = []

        def post(self, request):
            save()
            return Response({"saved": True})

    stale = get_token(browser_request)
    current = RequestFactory().get("/")
    current.user = browser_request.user
    current.user.tenant_id = "tenant"
    rotate_token(current)
    browser_request.session[CSRF_SESSION_KEY] = current.META["CSRF_COOKIE"]
    browser_request.META["HTTP_X_CSRFTOKEN"] = stale
    response = SaveView.as_view()(browser_request)
    assert response.status_code == 403
    assert response.data["code"] == response.data["error_details"]["code"] == 3300008
    response.render()
    payload = json.loads(response.content)
    assert payload["result"] is False
    assert payload["code"] == payload["error_details"]["code"] == 3300008
    save.assert_not_called()

    monkeypatch.setattr(local, "current_request", current, raising=False)
    context = GetContextResource().perform_request({"context_name": "csrf_token"})
    assert context["uin"] == "operator"
    assert context["bk_tenant_id"] == "tenant"
    retry = RequestFactory().post("/", HTTP_X_CSRFTOKEN=context["csrf_token"])
    retry.user = current.user
    retry.session = browser_request.session
    assert SaveView.as_view()(retry).data == {"saved": True}
    save.assert_called_once_with()


@pytest.mark.parametrize("failure", ["missing", "malformed", "origin", "referer", "form"])
def test_other_csrf_rejections_keep_generic_code(browser_request, failure):
    rotate_token(browser_request)
    browser_request.session[CSRF_SESSION_KEY] = browser_request.META["CSRF_COOKIE"]
    stale = get_token(RequestFactory().get("/"))
    if failure != "missing":
        browser_request.META["HTTP_X_CSRFTOKEN"] = "invalid" if failure == "malformed" else stale
    if failure == "origin":
        browser_request.META["HTTP_ORIGIN"] = "https://other.invalid"
    elif failure == "referer":
        browser_request.META["wsgi.url_scheme"] = "https"
    elif failure == "form":
        form = RequestFactory().post("/", {"csrfmiddlewaretoken": stale})
        form.user = browser_request.user
        form.session = browser_request.session
        browser_request = form
    with pytest.raises(PermissionDenied) as exc:
        web_request(browser_request).user
    assert_generic_denial(exc.value)


def test_refresh_does_not_guess_missing_tenant(browser_request, settings, monkeypatch):
    settings.ENABLE_MULTI_TENANT_MODE = True
    monkeypatch.setattr(local, "current_request", browser_request, raising=False)
    monkeypatch.setattr(local, "bk_tenant_id", None, raising=False)
    context = GetContextResource().perform_request({"context_name": "csrf_token"})
    assert context["bk_tenant_id"] is None


def test_permission_denied_keeps_generic_code():
    assert_generic_denial(PermissionDenied())


def assert_generic_denial(exc):
    response = custom_exception_handler(exc, {})
    assert response.status_code == 403
    assert response.data["code"] == DrfApiError.code
    payload = json.loads(MonitorJSONRenderer().render(response.data, renderer_context={"response": response}))
    assert payload["result"] is False
    assert payload["code"] == 200  # 保留普通拒绝的历史响应格式
    assert payload["error_details"]["code"] == DrfApiError.code


@pytest.fixture(params=["bkop", "external"])
def dev_request(request, settings, browser_request):
    settings.ENVIRONMENT_CODE = request.param
    settings.WEB_SECURITY_MODE = "internal_dev"
    settings.INTERNAL_DEV_ORIGIN = "http://appdev.example.com|http://local.example.com"
    settings.CORS_ALLOWED_ORIGINS = settings.CSRF_TRUSTED_ORIGINS = ["http://local.example.com:7001"]
    settings.CORS_ALLOWED_ORIGIN_REGEXES = []
    browser_request.META["HTTP_ORIGIN"] = "http://local.example.com:8123"
    browser_request.META["HTTP_X_CSRFTOKEN"] = get_token(browser_request)
    browser_request.session[CSRF_SESSION_KEY] = browser_request.META["CSRF_COOKIE"]
    return browser_request


def cors_response(request):
    return CorsMiddleware(lambda request: HttpResponse())(request)


def assert_origin_rejected(request):
    assert "Access-Control-Allow-Origin" not in cors_response(request)
    with pytest.raises(PermissionDenied, match="Origin checking failed"):
        web_request(request).user


@pytest.mark.parametrize("host", ["appdev.example.com", "local.example.com"])
@pytest.mark.parametrize("suffix", ["", ":1", ":7002", ":8123", ":65535"])
def test_internal_dev_accepts_exact_origin_on_any_port(dev_request, settings, host, suffix):
    origin = f"http://{host}{suffix}"
    dev_request.META["HTTP_ORIGIN"] = origin
    preflight = RequestFactory().options("/", HTTP_ORIGIN=origin, HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST")
    for request in (preflight, dev_request):
        response = cors_response(request)
        assert response["Access-Control-Allow-Origin"] == origin
        assert response["Access-Control-Allow-Credentials"] == "true"
    assert web_request(dev_request).user is dev_request.user
    assert settings.CSRF_TRUSTED_ORIGINS == ["http://local.example.com:7001"]


@pytest.mark.parametrize(
    "origins",
    ["http://local.example.com", "https://other.example.com | http://local.example.com |"],
)
def test_internal_dev_single_origin_and_whitespace(dev_request, settings, origins):
    settings.INTERNAL_DEV_ORIGIN = origins
    assert cors_response(dev_request)["Access-Control-Allow-Origin"] == dev_request.META["HTTP_ORIGIN"]
    assert web_request(dev_request).user is dev_request.user


@pytest.mark.parametrize("missing", [True, False])
def test_internal_dev_still_checks_session_csrf_token(dev_request, missing):
    if missing:
        del dev_request.META["HTTP_X_CSRFTOKEN"]
    else:
        dev_request.META["HTTP_X_CSRFTOKEN"] = get_token(RequestFactory().get("/"))
    with pytest.raises(PermissionDenied, match="CSRF token"):
        web_request(dev_request).user


@pytest.mark.parametrize(
    "origin",
    [
        "http://other.example.com:8123",
        "http://appdev.example.co:8123",
        "https://local.example.com:8123",
        "http://sub.local.example.com:8123",
        "http://local.example.com.invalid:8123",
        "http://local.example.com@other.example.com:8123",
        "http://local.example.com:8123/path",
        "http://local.example.com:0",
        "http://local.example.com:65536",
        "http://local.example.com:*",
        "null",
    ],
)
def test_internal_dev_rejects_other_origins_even_with_valid_token(dev_request, origin):
    dev_request.META["HTTP_ORIGIN"] = origin
    assert_origin_rejected(dev_request)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("ROLE", "api"),
        ("WEB_SECURITY_MODE", "strict"),
        ("WEB_SECURITY_MODE", "unknown"),
        ("INTERNAL_DEV_ORIGIN", ""),
        ("INTERNAL_DEV_ORIGIN", "http://*.example.com"),
        ("INTERNAL_DEV_ORIGIN", "http://local.example.com:8123"),
        ("INTERNAL_DEV_ORIGIN", "http://appdev.example.com|http://*.example.com|"),
    ],
)
def test_internal_dev_fails_closed(dev_request, settings, key, value):
    setattr(settings, key, value)
    assert_origin_rejected(dev_request)


@pytest.mark.parametrize("mode", ["strict", "internal_dev"])
def test_explicit_origin_remains_trusted(dev_request, settings, mode):
    settings.WEB_SECURITY_MODE = mode
    dev_request.META["HTTP_ORIGIN"] = "http://local.example.com:7001"
    assert cors_response(dev_request)["Access-Control-Allow-Origin"] == "http://local.example.com:7001"
    assert web_request(dev_request).user is dev_request.user


def test_basic_auth_keeps_its_existing_authenticator(browser_request, monkeypatch):
    monkeypatch.setattr("rest_framework.authentication.authenticate", lambda **kwargs: browser_request.user)
    browser_request.META["HTTP_AUTHORIZATION"] = "Basic " + b64encode(b"demo:offline").decode("ascii")
    request = web_request(browser_request)
    assert request.user is browser_request.user
    assert isinstance(request.successful_authenticator, BasicAuthentication)


@pytest.mark.parametrize("token_type", ["user", "scene_alert"])
def test_only_identity_bearer_tokens_exempt_the_cookie_csrf_check(browser_request, monkeypatch, token_type):
    record = SimpleNamespace(
        is_expired=lambda: False,
        is_allowed_view=lambda view: True,
        is_allowed_namespace=lambda namespace: True,
        type=token_type,
        create_user="operator",
        bk_tenant_id="system",
    )
    monkeypatch.setattr(ApiAuthToken.objects, "get", lambda **kwargs: record)
    monkeypatch.setattr(authentication.auth, "authenticate", lambda **kwargs: browser_request.user)
    monkeypatch.setattr(authentication.auth, "login", Mock())
    browser_request.META["HTTP_AUTHORIZATION"] = "Bearer synthetic-token"
    middleware = authentication.ApiTokenAuthenticationMiddleware(lambda request: None)
    assert middleware.api_token_auth(browser_request, None) is None
    if token_type == "user":
        assert web_request(browser_request).user is browser_request.user
    else:
        with pytest.raises(PermissionDenied, match="CSRF"):
            web_request(browser_request).user


def test_validated_gateway_credentials_keep_their_csrf_contract(browser_request):
    def endpoint(raw):
        return web_request(raw).user

    middleware = object.__new__(authentication.ApiGatewayJWTExternalMiddleware)
    middleware.get_response = endpoint
    middleware.provider = Mock(
        **{"provide.return_value": DecodedJWT(gateway_name="demo", payload={"app": {"verified": True}})}
    )
    assert middleware(browser_request) is browser_request.user


@pytest.mark.parametrize("action", ["save_to_dashboard", "time_series/unify_query"])
def test_grafana_distinguishes_writes_from_legacy_queries(browser_request, monkeypatch, action):
    monkeypatch.setattr(GrafanaViewSet, "authentication_classes", web_authentication_classes())
    view = GrafanaViewSet()
    view.request = browser_request
    view.action_map = {"post": action}
    session_authenticator = view.get_authenticators()[-1]
    expected_class = (
        authentication.BrowserCsrfSessionAuthentication
        if action == "save_to_dashboard"
        else authentication.NoCsrfSessionAuthentication
    )
    assert isinstance(session_authenticator, expected_class)


@pytest.mark.parametrize("callback", [external_callback, report_callback])
def test_explicitly_token_authenticated_webhooks_keep_their_csrf_exemption(callback):
    assert callback.csrf_exempt


def test_default_cors_disables_wildcard_origins():
    assert default_config.CORS_ALLOW_ALL_ORIGINS is False
    assert isinstance(default_config.CORS_ALLOWED_ORIGINS, list)
    assert isinstance(default_config.CORS_ALLOWED_ORIGIN_REGEXES, list)


def test_build_cors_origin_settings_appends_and_normalizes():
    origins, regexes = default_config.build_cors_origin_settings(
        "https://paas.example.com/o/bk_paas/",
        "https://monitor.example.com/o/bk_monitorv3/?bizId=2",
        "https://bklog.example.com/",
        "https://paas.example.com|https://*.example.com|https://*.example.com:8443",
        "https://grafana.example.com/d/1|*|https://*|https://*.com|ftp://ftp.example.com|https://user:pwd@bad.example.com",
    )

    assert origins == [
        "https://paas.example.com",
        "https://monitor.example.com",
        "https://bklog.example.com",
        "https://grafana.example.com",
    ]
    assert len(regexes) == 2

    wildcard_pattern, port_pattern = (re.compile(pattern) for pattern in regexes)
    assert wildcard_pattern.match("https://sub.example.com")
    assert wildcard_pattern.match("https://a.b.example.com")
    assert not wildcard_pattern.match("https://evil-example.com")
    assert not wildcard_pattern.match("https://example.com.evil.com")
    assert not wildcard_pattern.match("http://sub.example.com")
    assert port_pattern.match("https://sub.example.com:8443")
    assert not port_pattern.match("https://sub.example.com")

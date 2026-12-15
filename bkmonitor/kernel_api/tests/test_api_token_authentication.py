from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bkmonitor.models import ApiAuthToken
from kernel_api.middlewares.authentication import AuthenticationMiddleware


TENANT_ID = "tenant-a"
TENANT_ADMIN = "tenant-admin"


def make_record(token_type, create_user=""):
    return SimpleNamespace(
        type=token_type,
        bk_tenant_id=TENANT_ID,
        create_user=create_user,
        namespaces=["biz#2"],
        is_expired=Mock(return_value=False),
        is_allowed_view=Mock(return_value=True),
        is_allowed_namespace=Mock(return_value=True),
    )


@pytest.mark.parametrize("token_type", ["as_code", "grafana"])
def test_privileged_token_uses_tenant_admin(mocker, token_type):
    record = make_record(token_type)
    request = SimpleNamespace(META={"HTTP_AUTHORIZATION": "Bearer token"}, biz_id=2)
    user = SimpleNamespace(tenant_id=TENANT_ID)
    mocker.patch.object(ApiAuthToken.objects, "get", return_value=record)
    get_admin = mocker.patch("kernel_api.middlewares.authentication.get_backend_username", return_value=TENANT_ADMIN)
    authenticate = mocker.patch("kernel_api.middlewares.authentication.auth.authenticate", return_value=user)
    login = mocker.patch("kernel_api.middlewares.authentication.auth.login")

    assert AuthenticationMiddleware(lambda _: None)._handle_api_token_auth(request, Mock()) is None
    assert request.skip_check is True
    get_admin.assert_called_once_with(bk_tenant_id=TENANT_ID)
    authenticate.assert_called_once_with(username=TENANT_ADMIN, bk_tenant_id=TENANT_ID)
    login.assert_called_once_with(request, user)
    assert getattr(request, "grafana_query_tenant_id", None) == (TENANT_ID if token_type == "grafana" else None)


def test_grafana_render_marks_backend_tenant_without_changing_login(mocker, rf):
    request = rf.post("/api/v4/grafana/time_series/unify_query/", HTTP_X_BK_TENANT_ID=TENANT_ID)
    middleware = AuthenticationMiddleware(lambda _: None)
    mocker.patch.object(middleware, "use_apigw_auth", return_value=False)
    authenticate = mocker.patch("kernel_api.middlewares.authentication.auth.authenticate")

    assert middleware.process_view(request, lambda: None) is None
    authenticate.assert_called_once_with(username="admin", bk_tenant_id=TENANT_ID)
    assert request.grafana_query_tenant_id == TENANT_ID


def test_direct_request_without_app_identity_does_not_authenticate_admin(mocker, rf):
    request = rf.get("/api/v4/example/")
    middleware = AuthenticationMiddleware(lambda _: None)
    authenticate = mocker.patch("kernel_api.middlewares.authentication.auth.authenticate")

    assert middleware.process_view(request, lambda: None).status_code == 403
    authenticate.assert_not_called()


def test_login_exempt_direct_request_does_not_require_app_identity(mocker, rf):
    request = rf.get("/ping")
    middleware = AuthenticationMiddleware(lambda _: None)
    view = Mock(login_exempt=True)
    authenticate = mocker.patch("kernel_api.middlewares.authentication.auth.authenticate")

    assert middleware.process_view(request, view) is None
    authenticate.assert_not_called()


@pytest.mark.parametrize("token_type", ["AS_CODE", "Grafana"])
def test_privileged_token_type_is_case_sensitive(mocker, token_type):
    record = make_record(token_type)
    request = SimpleNamespace(META={"HTTP_AUTHORIZATION": "Bearer token"}, biz_id=2)
    mocker.patch.object(ApiAuthToken.objects, "get", return_value=record)
    authenticate = mocker.patch("kernel_api.middlewares.authentication.auth.authenticate")

    assert AuthenticationMiddleware(lambda _: None)._handle_api_token_auth(request, Mock()) is None
    assert not hasattr(request, "skip_check")
    authenticate.assert_not_called()
    assert request.token == "token"


@pytest.mark.parametrize("create_user,expected", [("creator", "creator"), ("", TENANT_ADMIN)])
def test_entity_token_uses_creator_or_tenant_admin(mocker, create_user, expected):
    record = make_record("entity", create_user)
    request = SimpleNamespace(META={"HTTP_AUTHORIZATION": "Bearer token"}, biz_id=2)
    user = SimpleNamespace(tenant_id=TENANT_ID)
    mocker.patch.object(ApiAuthToken.objects, "get", return_value=record)
    mocker.patch("kernel_api.middlewares.authentication.get_backend_username", return_value=TENANT_ADMIN)
    authenticate = mocker.patch("kernel_api.middlewares.authentication.auth.authenticate", return_value=user)
    mocker.patch("kernel_api.middlewares.authentication.auth.login")

    assert AuthenticationMiddleware(lambda _: None)._handle_api_token_auth(request, Mock()) is None
    authenticate.assert_called_once_with(username=expected, bk_tenant_id=TENANT_ID)


@pytest.mark.parametrize(
    ("login", "username", "expected"),
    [
        (None, "", "legacy"),
        ("", "", "legacy"),
        ("  ", "", "legacy"),
        ("service-login", "", "resolved-user"),
        ("service-login", "caller", "caller"),
        (None, "admin", "legacy"),
        ("service-login", "admin", "legacy"),
    ],
)
def test_gateway_app_identity(settings, mocker, rf, login, username, expected):
    from bkmonitor.utils.user import _single_tenant_admin_username, get_admin_username

    settings.ENABLE_MULTI_TENANT_MODE = False
    settings.BK_ADMIN_USERNAME = login
    settings.COMMON_USERNAME = "legacy"
    get_admin_username.cache_clear()
    _single_tenant_admin_username.cache_clear()
    lookup = mocker.patch("bkmonitor.utils.user._lookup_admin_username", return_value="resolved-user")
    request = rf.post("/apm_api/v1/application/create_application_simple/")
    middleware = AuthenticationMiddleware(lambda _: None)
    mocker.patch.object(middleware, "use_apigw_auth", return_value=True)
    mocker.patch.object(middleware, "get_apigw_public_keys")
    jwt = mocker.patch("kernel_api.middlewares.authentication.BkJWTClient").return_value
    jwt.validate.return_value = (True, "")
    jwt.app = {"app_code": "service", "verified": True}
    jwt.user = {"username": username}
    mocker.patch("kernel_api.middlewares.authentication.is_match_api_token", return_value=True)
    authenticate = mocker.patch("kernel_api.middlewares.authentication.auth.authenticate")
    assert middleware.process_view(request, lambda: None) is None
    assert authenticate.call_args.kwargs["username"] == expected
    assert lookup.call_count == int(expected == "resolved-user")

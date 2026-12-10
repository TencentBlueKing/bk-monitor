"""AsCode 用户态接口的认证边界、业务隔离、细粒度 IAM 权限及真实路由测试。"""

import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.urls import include, path, resolve
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIRequestFactory

from bk_dataview.permissions import GrafanaPermission, GrafanaRole
from bkmonitor.iam import ActionEnum
from core.drf_resource.routers import ResourceRouter
from kernel_api.middlewares.authentication import AuthenticationMiddleware
from kernel_api.resource import user_as_code
from kernel_api.views.v4 import user_ascode as user_ascode_views
from monitor_web.as_code.resources import ExportConfigResource, ImportConfigResource


@pytest.fixture
def authenticated(mocker, settings):
    settings.ENABLE_MULTI_TENANT_MODE = True
    request = SimpleNamespace(
        user=SimpleNamespace(username="alice", tenant_id="tenant-a", is_authenticated=True),
        jwt=SimpleNamespace(
            is_valid=True,
            app={"app_code": "", "verified": False},
            user={"username": "alice", "verified": True},
        ),
        META={"HTTP_X_BK_TENANT_ID": "tenant-a", "HTTP_X_BKAPI_REQUEST_ID": "gw-req-1"},
        skip_check=True,
    )
    mocker.patch.object(user_as_code, "get_request", return_value=request)
    tenant_check = mocker.patch.object(user_as_code, "is_biz_in_tenant", return_value=True)
    mocker.patch.object(
        user_as_code,
        "bk_biz_id_to_space_uid",
        side_effect=lambda biz_id: f"bkcc__{biz_id}" if biz_id else "",
    )
    mocker.patch.object(
        user_as_code,
        "space_uid_to_bk_biz_id",
        side_effect=lambda uid: int(uid.split("__", 1)[1]) if uid.startswith("bkcc__") else 0,
    )
    # 同步 mock BkBizIdSerializer 内引用的 space_uid_to_bk_biz_id，避免触发 Space DB/缓存查询
    mocker.patch(
        "bkmonitor.utils.serializers.space_uid_to_bk_biz_id",
        side_effect=lambda uid: int(uid.split("__", 1)[1]) if uid.startswith("bkcc__") else 0,
    )
    permission = mocker.patch.object(user_as_code, "Permission")
    permission.return_value.is_allowed_by_biz.return_value = True
    permission.return_value.filter_visible_resource_ids.return_value = SimpleNamespace(
        all_granted=False, visible_ids=[]
    )
    dashboard_role = mocker.patch.object(
        user_as_code.DashboardPermission, "get_user_role", return_value=GrafanaRole.Editor
    )
    dashboard_visible = mocker.patch.object(
        user_as_code.DashboardPermission,
        "get_visible_dashboards",
        return_value=(GrafanaRole.Anonymous, {}),
    )
    org_id = mocker.patch.object(user_as_code, "get_org_id", return_value=101)
    return SimpleNamespace(
        request=request,
        permission=permission,
        tenant_check=tenant_check,
        dashboard_role=dashboard_role,
        dashboard_visible=dashboard_visible,
        org_id=org_id,
    )


def _checked_actions(permission_mock) -> list[str]:
    return [
        call.args[1]
        for call in permission_mock.return_value.is_allowed_by_biz.call_args_list
        if call.kwargs.get("raise_exception") is True
    ]


# ---------------------------------------------------------------------------
# 1. Middleware 认证边界（个人 access_token / 防降级 / 防伪造）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "endpoint",
    [
        "/api/v4/user_as_code/import_config/",
        "/api/v4/user_as_code/export_config/",
        "/api/v4/user_as_code/import_config.json",
    ],
)
def test_middleware_accepts_personal_token_with_bearer_header_and_no_app(mocker, settings, endpoint):
    settings.ENABLE_MULTI_TENANT_MODE = True
    request = APIRequestFactory().post(
        endpoint,
        {"bk_biz_id": 2},
        format="json",
        HTTP_X_BKAPI_FROM="apigw",
        HTTP_X_BKAPI_JWT="signed-jwt",
        HTTP_X_BK_TENANT_ID="tenant-a",
        HTTP_AUTHORIZATION="Bearer personal-access-token",
        HTTP_X_BKAPI_MCP_SERVER_NAME="bk-monitor-prod-alarm",
    )
    middleware = AuthenticationMiddleware(lambda _: None)
    mocker.patch.object(middleware, "get_apigw_public_keys", return_value={"bk-monitor": "pub"})
    jwt_cls = mocker.patch("kernel_api.middlewares.authentication.BkJWTClient")
    jwt_cls.JWT_KEY_NAME = "HTTP_X_BKAPI_JWT"
    jwt = jwt_cls.return_value
    jwt.validate.return_value = (True, "")
    jwt.is_valid = True
    jwt.app = {}
    jwt.user = {"username": "alice", "verified": True}

    user = SimpleNamespace(username="alice", tenant_id="tenant-a", is_authenticated=True)
    authenticate = mocker.patch("kernel_api.middlewares.authentication.auth.authenticate", return_value=user)
    api_token_handler = mocker.patch.object(middleware, "_handle_api_token_auth")
    mcp_handler = mocker.patch.object(middleware, "_handle_mcp_auth")
    match_app = mocker.patch("kernel_api.middlewares.authentication.is_match_api_token")

    response = middleware.process_view(request, lambda: None)

    assert response is None
    assert request.user is user
    assert request.skip_check is False
    authenticate.assert_called_once_with(username="alice", bk_tenant_id="tenant-a")
    api_token_handler.assert_not_called()
    mcp_handler.assert_not_called()
    match_app.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        "no_gateway",
        "login_exempt_without_gateway",
        "invalid_jwt",
        "missing_username_claim",
        "unverified_user",
        "empty_username",
        "missing_tenant_header",
        "tenant_mismatch",
        "auth_returns_none",
    ],
)
def test_middleware_rejects_unverified_or_non_gateway_user_as_code_requests(mocker, settings, case):
    settings.ENABLE_MULTI_TENANT_MODE = True
    headers = {
        "HTTP_X_BKAPI_FROM": "apigw",
        "HTTP_X_BKAPI_JWT": "signed-jwt",
        "HTTP_X_BK_TENANT_ID": "tenant-a",
        "HTTP_BK_USERNAME": "admin",
        "HTTP_AUTHORIZATION": "Bearer spoofed-token",
    }
    if case in {"no_gateway", "login_exempt_without_gateway"}:
        headers.pop("HTTP_X_BKAPI_FROM")
        headers.pop("HTTP_X_BKAPI_JWT")
    if case == "missing_tenant_header":
        headers.pop("HTTP_X_BK_TENANT_ID")

    request = APIRequestFactory().post("/api/v4/user_as_code/import_config/", {}, format="json", **headers)
    view = SimpleNamespace(login_exempt=(case == "login_exempt_without_gateway"))
    middleware = AuthenticationMiddleware(lambda _: None)
    mocker.patch.object(middleware, "get_apigw_public_keys", return_value={"bk-monitor": "pub"})
    jwt_cls = mocker.patch("kernel_api.middlewares.authentication.BkJWTClient")
    jwt_cls.JWT_KEY_NAME = "HTTP_X_BKAPI_JWT"
    jwt = jwt_cls.return_value
    jwt.validate.return_value = (case != "invalid_jwt", "bad jwt")
    jwt.is_valid = case != "invalid_jwt"
    jwt.app = {"app_code": "", "verified": False}
    if case == "missing_username_claim":
        jwt.user = {"verified": True}
    elif case == "unverified_user":
        jwt.user = {"username": "alice", "verified": False}
    elif case == "empty_username":
        jwt.user = {"username": "", "verified": True}
    else:
        jwt.user = {"username": "alice", "verified": True}

    auth_user = (
        None
        if case == "auth_returns_none"
        else SimpleNamespace(
            username="alice",
            tenant_id="tenant-b" if case == "tenant_mismatch" else "tenant-a",
            is_authenticated=True,
        )
    )
    mocker.patch("kernel_api.middlewares.authentication.auth.authenticate", return_value=auth_user)
    api_token_handler = mocker.patch.object(middleware, "_handle_api_token_auth")

    response = middleware.process_view(request, view)

    assert response is not None
    assert response.status_code == 403
    api_token_handler.assert_not_called()


def test_middleware_keeps_legacy_app_as_code_route_behavior(mocker, settings):
    settings.ENABLE_MULTI_TENANT_MODE = False
    request = APIRequestFactory().post(
        "/api/v4/as_code/import_config/",
        {},
        format="json",
        HTTP_X_BKAPI_FROM="apigw",
        HTTP_X_BKAPI_JWT="signed-jwt",
    )
    middleware = AuthenticationMiddleware(lambda _: None)
    mocker.patch.object(middleware, "get_apigw_public_keys", return_value={"bk-monitor": "pub"})
    jwt_cls = mocker.patch("kernel_api.middlewares.authentication.BkJWTClient")
    jwt_cls.JWT_KEY_NAME = "HTTP_X_BKAPI_JWT"
    jwt = jwt_cls.return_value
    jwt.validate.return_value = (True, "")
    jwt.is_valid = True
    jwt.app = {"app_code": "caller-app", "verified": True}
    jwt.user = {"username": "", "verified": False}
    mocker.patch("kernel_api.middlewares.authentication.is_match_api_token", return_value=True)
    mocker.patch("kernel_api.middlewares.authentication.get_backend_username", return_value="admin")
    authenticate = mocker.patch(
        "kernel_api.middlewares.authentication.auth.authenticate",
        return_value=SimpleNamespace(username="admin", tenant_id="system", is_authenticated=True),
    )

    assert middleware.process_view(request, lambda: None) is None
    authenticate.assert_called_once_with(username="admin", bk_tenant_id="system")


# ---------------------------------------------------------------------------
# 2. Resource 身份、租户与空间一致性边界
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("missing", ["request", "user", "authenticated", "jwt", "verified", "username", "tenant"])
def test_user_as_code_rejects_unverified_identity_before_execution(authenticated, mocker, missing):
    if missing == "request":
        mocker.patch.object(user_as_code, "get_request", return_value=None)
    elif missing == "user":
        authenticated.request.user = None
    elif missing == "authenticated":
        authenticated.request.user.is_authenticated = False
    elif missing == "jwt":
        authenticated.request.jwt.is_valid = False
    elif missing == "verified":
        authenticated.request.jwt.user["verified"] = False
    elif missing == "username":
        authenticated.request.jwt.user["username"] = "mallory"
    elif missing == "tenant":
        authenticated.request.META["HTTP_X_BK_TENANT_ID"] = "other-tenant"

    perform = mocker.patch.object(ExportConfigResource, "perform_request")
    with pytest.raises(PermissionDenied):
        user_as_code.UserExportConfigResource().request(bk_biz_id=2)
    authenticated.permission.assert_not_called()
    perform.assert_not_called()


def test_user_as_code_rejects_business_outside_user_tenant(authenticated, mocker):
    authenticated.tenant_check.return_value = False
    perform = mocker.patch.object(ImportConfigResource, "perform_request")
    with pytest.raises(PermissionDenied, match="tenant"):
        user_as_code.UserImportConfigResource().request(bk_biz_id=99, configs={"rule/a.yaml": "name: a"})
    authenticated.permission.assert_not_called()
    perform.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"bk_biz_id": True},
        {"bk_biz_id": 0},
        {"bk_biz_id": "2.5"},
        {"space_uid": "invalid_uid"},
        {"bk_biz_id": 2, "space_uid": "bkcc__3"},
    ],
)
def test_user_as_code_validates_business_and_space_consistency(authenticated, mocker, payload):
    perform = mocker.patch.object(ExportConfigResource, "perform_request")
    with pytest.raises(ValidationError):
        user_as_code.UserExportConfigResource().request(payload)
    authenticated.permission.assert_not_called()
    perform.assert_not_called()


def test_user_as_code_accepts_space_uid_only_and_clears_skip_check(authenticated, mocker):
    perform = mocker.patch.object(ExportConfigResource, "perform_request", return_value={"rule": {}})
    result = user_as_code.UserExportConfigResource().request(
        space_uid="bkcc__2",
        rule_ids=[1],
        action_ids=[],
        assign_group_ids=[],
        notice_group_ids=[],
        recording_rule_ids=[],
        dashboard_uids=[],
    )
    assert result == {"rule": {}}
    assert authenticated.request.biz_id == 2
    assert authenticated.request.skip_check is False
    assert authenticated.permission.return_value.skip_check is False
    assert _checked_actions(authenticated.permission) == [ActionEnum.VIEW_RULE.id]
    perform.assert_called_once()


# ---------------------------------------------------------------------------
# 3. 导入权限矩阵（方案 A：按涉及配置类型严格 AND 校验）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "configs,incremental,expected_actions,expect_dashboard",
    [
        (
            {"rule/a.yaml": "name: a"},
            False,
            [ActionEnum.MANAGE_RULE.id, ActionEnum.MANAGE_NOTIFY_TEAM.id],
            False,
        ),
        (
            {"rule/a.yaml": "name: a", "recording_rule/r.yaml": "groups: []"},
            False,
            [ActionEnum.MANAGE_RULE.id, ActionEnum.MANAGE_NOTIFY_TEAM.id, ActionEnum.MANAGE_RECORDING_RULE.id],
            False,
        ),
        (
            {"grafana/d.json": "{}"},
            False,
            [ActionEnum.MANAGE_RULE.id, ActionEnum.MANAGE_NOTIFY_TEAM.id],
            True,
        ),
        ({"rule/a.yaml": "name: a"}, True, [ActionEnum.MANAGE_RULE.id], False),
        ({"action/a.yaml": "name: a"}, True, [ActionEnum.MANAGE_RULE.id], False),
        ({"assign_group/a.yaml": "name: a"}, True, [ActionEnum.MANAGE_RULE.id], False),
        ({"notice/n.yaml": "name: n"}, True, [ActionEnum.MANAGE_NOTIFY_TEAM.id], False),
        ({"duty/d.yaml": "name: d"}, True, [ActionEnum.MANAGE_NOTIFY_TEAM.id], False),
        ({"recording_rule/r.yaml": "groups: []"}, True, [ActionEnum.MANAGE_RECORDING_RULE.id], False),
        ({"grafana/d.json": "{}"}, True, [], True),
        (
            {
                "rule/a.yaml": "name: a",
                "notice/n.yaml": "name: n",
                "recording_rule/r.yaml": "groups: []",
                "grafana/d.json": "{}",
            },
            True,
            [ActionEnum.MANAGE_RULE.id, ActionEnum.MANAGE_NOTIFY_TEAM.id, ActionEnum.MANAGE_RECORDING_RULE.id],
            True,
        ),
        ({}, True, [ActionEnum.VIEW_BUSINESS.id], False),
    ],
)
def test_import_checks_exact_required_permissions(
    authenticated, mocker, configs, incremental, expected_actions, expect_dashboard
):
    perform = mocker.patch.object(ImportConfigResource, "perform_request", return_value={"result": True})
    result = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs=configs,
        incremental=incremental,
    )
    assert result == {"result": True}
    assert _checked_actions(authenticated.permission) == expected_actions
    assert authenticated.dashboard_role.call_count == int(expect_dashboard)
    perform.assert_called_once()


def test_import_denies_when_any_required_permission_is_missing(authenticated, mocker):
    def is_allowed(bk_biz_id, action_id, raise_exception=True):
        if action_id == ActionEnum.MANAGE_RULE.id:
            return True
        if raise_exception:
            raise PermissionDenied(f"missing {action_id}")
        return False

    authenticated.permission.return_value.is_allowed_by_biz.side_effect = is_allowed
    perform = mocker.patch.object(ImportConfigResource, "perform_request")

    # 仅拥有 MANAGE_RULE 时，全量导入必须因缺少 MANAGE_NOTIFY_TEAM 被拒绝
    with pytest.raises(PermissionDenied, match="manage_notify_team_v2"):
        user_as_code.UserImportConfigResource().request(
            bk_biz_id=2,
            configs={"rule/a.yaml": "name: a"},
            incremental=False,
        )
    perform.assert_not_called()


def test_import_dashboard_supports_v4_new_and_all_edit_and_rejects_viewer(authenticated, mocker):
    authenticated.dashboard_role.return_value = GrafanaRole.Viewer
    perform = mocker.patch.object(ImportConfigResource, "perform_request", return_value={"result": True})

    # V4：仅有 NEW_DASHBOARD 但无全量 EDIT_SINGLE_DASHBOARD -> 拒绝
    authenticated.permission.return_value.is_allowed_by_biz.return_value = True
    authenticated.permission.return_value.filter_visible_resource_ids.return_value = SimpleNamespace(
        all_granted=False, visible_ids=["101|d1"]
    )
    with pytest.raises(PermissionDenied, match="dashboard manage"):
        user_as_code.UserImportConfigResource().request(
            bk_biz_id=2,
            configs={"grafana/d.json": "{}"},
            incremental=True,
        )
    perform.assert_not_called()

    # V4：同时具备 NEW_DASHBOARD 与全量 EDIT_SINGLE_DASHBOARD -> 放行
    authenticated.permission.return_value.filter_visible_resource_ids.return_value = SimpleNamespace(
        all_granted=True, visible_ids=[]
    )
    assert user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={"grafana/d.json": "{}"},
        incremental=True,
    ) == {"result": True}
    perform.assert_called_once()


# ---------------------------------------------------------------------------
# 4. 导出权限矩阵（方案 A：按导出类别严格 AND 校验）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "params,expected_actions,expect_dashboard",
    [
        (
            {"bk_biz_id": 2},
            [ActionEnum.VIEW_RULE.id, ActionEnum.VIEW_NOTIFY_TEAM.id, ActionEnum.VIEW_RECORDING_RULE.id],
            True,
        ),
        (
            {
                "bk_biz_id": 2,
                "rule_ids": [1],
                "action_ids": [],
                "assign_group_ids": [],
                "notice_group_ids": [],
                "recording_rule_ids": [],
                "dashboard_uids": [],
            },
            [ActionEnum.VIEW_RULE.id],
            False,
        ),
        (
            {
                "bk_biz_id": 2,
                "rule_ids": [],
                "action_ids": [],
                "assign_group_ids": [],
                "notice_group_ids": None,
                "recording_rule_ids": [],
                "dashboard_uids": [],
            },
            [ActionEnum.VIEW_NOTIFY_TEAM.id],
            False,
        ),
        (
            {
                "bk_biz_id": 2,
                "rule_ids": [],
                "action_ids": [],
                "assign_group_ids": [],
                "notice_group_ids": [],
                "recording_rule_ids": [10],
                "dashboard_uids": [],
            },
            [ActionEnum.VIEW_RECORDING_RULE.id],
            False,
        ),
        (
            {
                "bk_biz_id": 2,
                "rule_ids": [],
                "action_ids": [],
                "assign_group_ids": [],
                "notice_group_ids": [],
                "recording_rule_ids": [],
                "dashboard_uids": [],
            },
            [ActionEnum.VIEW_BUSINESS.id],
            False,
        ),
    ],
)
def test_export_checks_exact_required_permissions(authenticated, mocker, params, expected_actions, expect_dashboard):
    perform = mocker.patch.object(ExportConfigResource, "perform_request", return_value={"rule": {}})
    result = user_as_code.UserExportConfigResource().request(params)
    assert result == {"rule": {}}
    assert _checked_actions(authenticated.permission) == expected_actions
    assert authenticated.dashboard_role.call_count == int(expect_dashboard)
    perform.assert_called_once()


def test_export_specific_dashboards_enforces_instance_permissions(authenticated, mocker):
    authenticated.dashboard_role.return_value = GrafanaRole.Anonymous
    perform = mocker.patch.object(ExportConfigResource, "perform_request", return_value={"grafana": {}})
    base_params = {
        "bk_biz_id": 2,
        "rule_ids": [],
        "action_ids": [],
        "assign_group_ids": [],
        "notice_group_ids": [],
        "recording_rule_ids": [],
        "dashboard_uids": ["d1", "d2"],
    }

    # 仅对 d1 有权限 -> 拒绝
    authenticated.dashboard_visible.return_value = (GrafanaRole.Anonymous, {"d1": GrafanaPermission.View})
    with pytest.raises(PermissionDenied, match="requested dashboards"):
        user_as_code.UserExportConfigResource().request(base_params)
    perform.assert_not_called()

    # 对 d1 与 d2 均有权限 -> 放行
    authenticated.dashboard_visible.return_value = (
        GrafanaRole.Anonymous,
        {"d1": GrafanaPermission.View, "d2": GrafanaPermission.Edit},
    )
    assert user_as_code.UserExportConfigResource().request(base_params) == {"grafana": {}}
    perform.assert_called_once()


def test_export_all_dashboards_without_org_does_not_create_org_and_fails_closed(authenticated, mocker):
    authenticated.dashboard_role.return_value = GrafanaRole.Anonymous
    authenticated.org_id.return_value = None
    perform = mocker.patch.object(ExportConfigResource, "perform_request")
    base_params = {
        "bk_biz_id": 2,
        "rule_ids": [],
        "action_ids": [],
        "assign_group_ids": [],
        "notice_group_ids": [],
        "recording_rule_ids": [],
        "dashboard_uids": None,
    }

    with pytest.raises(PermissionDenied, match="dashboard view"):
        user_as_code.UserExportConfigResource().request(base_params)
    authenticated.dashboard_visible.assert_not_called()
    perform.assert_not_called()


def test_export_all_dashboards_checks_complete_coverage_when_not_all_granted(authenticated, mocker):
    authenticated.dashboard_role.return_value = GrafanaRole.Anonymous
    authenticated.dashboard_visible.return_value = (GrafanaRole.Anonymous, {"d1": GrafanaPermission.View})
    qs = Mock()
    qs.values_list.return_value = ["d1", "d2"]
    mocker.patch.object(user_as_code.Dashboard.objects, "filter", return_value=qs)
    perform = mocker.patch.object(ExportConfigResource, "perform_request")

    with pytest.raises(PermissionDenied, match="dashboard view"):
        user_as_code.UserExportConfigResource().request(
            bk_biz_id=2,
            rule_ids=[],
            action_ids=[],
            assign_group_ids=[],
            notice_group_ids=[],
            recording_rule_ids=[],
            dashboard_uids=None,
        )
    perform.assert_not_called()


def test_iam_error_fails_closed(authenticated, mocker):
    authenticated.permission.return_value.is_allowed_by_biz.side_effect = RuntimeError("iam timeout")
    perform = mocker.patch.object(ImportConfigResource, "perform_request")
    with pytest.raises(RuntimeError, match="iam timeout"):
        user_as_code.UserImportConfigResource().request(
            bk_biz_id=2, configs={"rule/a.yaml": "name: a"}, incremental=True
        )
    perform.assert_not_called()


# ---------------------------------------------------------------------------
# 5. 真实路由与审计日志验证
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "endpoint,target_cls,payload",
    [
        (
            "import_config",
            ImportConfigResource,
            {"bk_biz_id": 2, "configs": {"rule/a.yaml": "secret-config-body"}, "incremental": True},
        ),
        (
            "export_config",
            ExportConfigResource,
            {
                "bk_biz_id": 2,
                "rule_ids": [1],
                "action_ids": [],
                "assign_group_ids": [],
                "notice_group_ids": [],
                "recording_rule_ids": [],
                "dashboard_uids": [],
            },
        ),
    ],
)
def test_real_routes_dispatch_and_emit_safe_audit_log(authenticated, mocker, caplog, endpoint, target_cls, payload):
    caplog.set_level(logging.INFO, logger=user_as_code.__name__)
    perform = mocker.patch.object(target_cls, "perform_request", return_value={"ok": True})

    router = ResourceRouter()
    router.register_module(user_ascode_views)
    backend_path = f"/api/v4/user_as_code/{endpoint}/"
    match = resolve(backend_path, urlconf=(path("api/v4/", include(router.urls)),))
    response = match.func(APIRequestFactory().post(backend_path, payload, format="json"), **match.kwargs)

    assert response.status_code == 200
    assert perform.call_count == 1
    assert "USER_ASCODE_AUDIT:" in caplog.text
    assert f'"action": "{endpoint}"' in caplog.text
    assert '"decision": "allowed"' in caplog.text
    assert "secret-config-body" not in caplog.text

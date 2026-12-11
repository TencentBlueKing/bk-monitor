"""AsCode 用户态接口的认证边界、业务隔离、细粒度 IAM 权限及真实路由测试。"""

import json
import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.urls import include, path, resolve
from iam.exceptions import AuthAPIError
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIRequestFactory

from bk_dataview.permissions import GrafanaPermission, GrafanaRole
from bkm_space.utils import space_uid_to_bk_biz_id as real_space_uid_to_bk_biz_id
from bkmonitor.action.serializers import BatchSaveAssignRulesSlz
from bkmonitor.as_code import parse as as_code_parse
from bkmonitor.iam import ActionEnum
from bkmonitor.models import AlertAssignGroup, AlertAssignRule
from core.drf_resource.routers import ResourceRouter
from core.errors.iam import PermissionDeniedError
from iam_engine.exceptions import ProviderUnavailable
from kernel_api.middlewares.authentication import AuthenticationMiddleware
from kernel_api.resource import user_as_code
from kernel_api.views.v4 import user_ascode as user_ascode_views
from monitor_web.as_code import resources as as_code_resources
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


# ---------------------------------------------------------------------------
# 6. 交叉评审回归测试：真实读写边界、TOCTOU、误清理防护、Grafana 错误、参数校验、IAM 审计
# ---------------------------------------------------------------------------


def test_p1_assign_group_import_and_save_enforce_target_biz_isolation(authenticated, mocker):
    """异业务分派规则组 ID 不能被另一业务的导入或 BatchSaveAssignRulesSlz 写入修改。"""
    other_biz_group = SimpleNamespace(id=99, bk_biz_id=3, name="biz3-group", priority=10, app="other", path="p.yaml")
    other_biz_rule = SimpleNamespace(id=990, assign_group_id=99, bk_biz_id=3)
    groups = [other_biz_group]
    rules = [other_biz_rule]

    class FakeGroupQS:
        def __init__(self, items):
            self._items = list(items)

        def filter(self, **kwargs):
            matched = []
            for item in self._items:
                ok = True
                for key, val in kwargs.items():
                    if key.endswith("__in"):
                        ok = ok and getattr(item, key[:-4], None) in val
                    else:
                        ok = ok and getattr(item, key, None) == val
                if ok:
                    matched.append(item)
            return FakeGroupQS(matched)

        def exclude(self, **kwargs):
            matched = [item for item in self._items if not all(getattr(item, k, None) == v for k, v in kwargs.items())]
            return FakeGroupQS(matched)

        def only(self, *args):
            return self

        def all(self):
            return self

        def order_by(self, *args):
            return self

        def select_for_update(self):
            return self

        def exists(self):
            return bool(self._items)

        def get(self, **kwargs):
            filtered = self.filter(**kwargs)._items
            if not filtered:
                raise AlertAssignGroup.DoesNotExist()
            return filtered[0]

        def __iter__(self):
            return iter(self._items)

    class FakeRuleQS:
        def __init__(self, items):
            self._items = list(items)
            self.filter_calls = []

        def filter(self, **kwargs):
            self.filter_calls.append(kwargs)
            matched = []
            for item in self._items:
                ok = True
                for key, val in kwargs.items():
                    if key.endswith("__in"):
                        ok = ok and getattr(item, key[:-4], None) in val
                    else:
                        ok = ok and getattr(item, key, None) == val
                if ok:
                    matched.append(item)
            qs = FakeRuleQS(matched)
            qs.filter_calls = self.filter_calls
            return qs

        def order_by(self, *args):
            return self

        def select_for_update(self):
            return self

        def values_list(self, *args, flat=False):
            return []

        def exclude(self, **kwargs):
            return self

        def update(self, **kwargs):
            for item in self._items:
                if item.bk_biz_id != 2:
                    raise AssertionError("cross-business assign rule must not be updated")
                for k, v in kwargs.items():
                    setattr(item, k, v)
            return len(self._items)

        def delete(self):
            for item in self._items:
                if item.bk_biz_id != 2:
                    raise AssertionError("cross-business assign rule must not be deleted")
            return (len(self._items), {})

    group_manager = FakeGroupQS(groups)
    rule_manager = FakeRuleQS(rules)
    mocker.patch.object(AlertAssignGroup, "objects", group_manager)
    mocker.patch.object(AlertAssignRule, "objects", rule_manager)
    mocker.patch.object(as_code_parse.DutyRule, "objects", FakeGroupQS([]))
    mocker.patch.object(
        as_code_parse.UserGroup,
        "objects",
        FakeGroupQS([SimpleNamespace(id=1, bk_biz_id=2, name="ops", path="", app="")]),
    )
    mocker.patch.object(
        as_code_parse.ActionPlugin,
        "objects",
        SimpleNamespace(all=lambda: [], get=Mock(side_effect=as_code_parse.ActionPlugin.DoesNotExist)),
    )
    mocker.patch.object(as_code_parse.ActionConfig, "objects", FakeGroupQS([]))
    mocker.patch.object(as_code_parse.StrategyModel, "objects", FakeGroupQS([]))
    mocker.patch.object(as_code_resources, "send_frontend_report_event")

    yaml_content = """
name: tampered-name
priority: 1
assign_group_id: 99
rules:
  - user_groups:
      - ops
    conditions:
      - field: alert.metric
        method: eq
        value:
          - cpu
        condition: and
    actions: []
    enabled: true
"""
    result = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={"assign_group/cross_biz.yaml": yaml_content},
        incremental=True,
    )

    assert result["result"] is False
    assert "cross_biz.yaml" in result["errors"]
    assert "target business" in result["errors"]["cross_biz.yaml"]
    assert other_biz_group.name == "biz3-group"
    assert other_biz_group.priority == 10

    # 即使直接调用 BatchSaveAssignRulesSlz.save，也必须按 bk_biz_id 隔离并拒绝命中异业务组
    mocker.patch("bkmonitor.action.serializers.assign.transaction.atomic")
    with pytest.raises(AlertAssignGroup.DoesNotExist):
        BatchSaveAssignRulesSlz.save(
            {
                "bk_biz_id": 2,
                "assign_group_id": 99,
                "name": "tampered",
                "priority": 1,
                "rules": [],
            }
        )
    assert other_biz_group.name == "biz3-group"
    assert other_biz_rule.bk_biz_id == 3

    # 验证 save_rules 遇到不属于目标业务组的显式子规则 ID 时直接拒绝，且查询显式带入 bk_biz_id=group.bk_biz_id
    biz2_group = SimpleNamespace(id=50, bk_biz_id=2)
    biz2_rule = SimpleNamespace(
        id=501,
        bk_biz_id=2,
        assign_group_id=50,
        user_groups=[1],
        conditions=[],
        actions=[],
        is_enabled=True,
        alert_severity=0,
        additional_tags=[],
    )
    biz2_rule_manager = FakeRuleQS([other_biz_rule, biz2_rule])
    mocker.patch.object(AlertAssignRule, "objects", biz2_rule_manager)
    mocker.patch.object(AlertAssignRule.objects, "bulk_create", Mock(), create=True)
    with pytest.raises(ValidationError):
        BatchSaveAssignRulesSlz.save_rules(
            biz2_group,
            [{"id": 990, "user_groups": [1], "conditions": [], "actions": [], "is_enabled": True}],
        )
    assert any(
        call.get("assign_group_id") == 50 and call.get("bk_biz_id") == 2 and set(call.get("id__in") or ()) == {990}
        for call in biz2_rule_manager.filter_calls
    )
    assert other_biz_rule.bk_biz_id == 3

    # 正常更新本业务有效子规则时，update 与清理查询均带入 bk_biz_id=2 且不触碰异业务子规则
    original_filter = FakeRuleQS.filter

    class Biz2AwareRuleQS(FakeRuleQS):
        def values_list(self, *fields, flat=False):
            if flat:
                return [getattr(item, fields[0]) for item in self._items]
            return [tuple(getattr(item, field) for field in fields) for item in self._items]

        def exclude(self, **kwargs):
            excluded = set(kwargs.get("id__in", []))
            items = [item for item in self._items if item.id not in excluded]
            qs = Biz2AwareRuleQS(items)
            qs.filter_calls = self.filter_calls
            return qs

        def filter(self, **kwargs):
            qs = original_filter(self, **kwargs)
            wrapped = Biz2AwareRuleQS(qs._items)
            wrapped.filter_calls = self.filter_calls
            return wrapped

    aware_rule_manager = Biz2AwareRuleQS([other_biz_rule, biz2_rule])
    mocker.patch.object(AlertAssignRule, "objects", aware_rule_manager)
    mocker.patch.object(AlertAssignRule.objects, "bulk_create", Mock(), create=True)
    BatchSaveAssignRulesSlz.save_rules(
        biz2_group,
        [{"id": 501, "user_groups": [1], "conditions": [], "actions": [], "is_enabled": True}],
    )
    assert any(
        call.get("id") == 501 and call.get("assign_group_id") == 50 and call.get("bk_biz_id") == 2
        for call in aware_rule_manager.filter_calls
    )
    assert any(
        call.get("assign_group_id") == 50 and call.get("bk_biz_id") == 2 and "id" not in call and "id__in" not in call
        for call in aware_rule_manager.filter_calls
    )
    assert other_biz_rule.bk_biz_id == 3


def test_p1_export_all_dashboards_binds_authorized_uids_against_concurrent_creation(authenticated, mocker):
    """仅实例权限用户在全量导出仪表盘时，必须绑定鉴权瞬间核准的 UID 列表，不能越权导出并发新增仪表盘。"""
    authenticated.dashboard_role.return_value = GrafanaRole.Anonymous
    authenticated.dashboard_visible.return_value = (GrafanaRole.Anonymous, {"d1": GrafanaPermission.View})

    d1 = SimpleNamespace(uid="d1", slug="dash-1", folder_id=0, is_folder=False, data=json.dumps({"title": "D1"}))
    d2 = SimpleNamespace(uid="d2", slug="dash-2", folder_id=0, is_folder=False, data=json.dumps({"title": "D2"}))
    state = {"dashboards": [d1]}

    class FakeDashboardQS:
        def __init__(self, items):
            self._items = list(items)

        def filter(self, **kwargs):
            items = list(self._items)
            if "is_folder" in kwargs:
                items = [item for item in items if item.is_folder == kwargs["is_folder"]]
            if "uid__in" in kwargs:
                allowed = set(kwargs["uid__in"])
                items = [item for item in items if item.uid in allowed]
            return FakeDashboardQS(items)

        def values(self, *args):
            return []

        def values_list(self, field, flat=False):
            # 模拟鉴权查完当下全部 UID 后，并发新增了未授权仪表盘 d2
            uids = [getattr(item, field) for item in self._items]
            state["dashboards"].append(d2)
            return uids

        def __iter__(self):
            return iter(self._items)

    class FakeDashboardManager:
        def filter(self, **kwargs):
            return FakeDashboardQS(state["dashboards"]).filter(**kwargs)

    mocker.patch.object(user_as_code.Dashboard, "objects", FakeDashboardManager())
    mocker.patch.object(as_code_resources.Dashboard, "objects", FakeDashboardManager())
    mocker.patch("monitor_web.grafana.utils.get_org_id", return_value=101)

    result = user_as_code.UserExportConfigResource().request(
        bk_biz_id=2,
        rule_ids=[],
        action_ids=[],
        assign_group_ids=[],
        notice_group_ids=[],
        recording_rule_ids=[],
        dashboard_uids=None,
    )

    assert list(result["grafana"].keys()) == ["dash-1.json"]
    assert "dash-2.json" not in result["grafana"]


@pytest.mark.parametrize(
    "bad_configs",
    [
        {"rules/typo.yaml": "name: a"},
        {"unknown/a.yaml": "name: a"},
        {"rule/": "name: a"},
        {"rule/../notice/a.yaml": "name: a"},
    ],
)
def test_p1_full_import_rejects_unrecognized_paths_without_cleaning_existing_resources(
    authenticated, mocker, bad_configs
):
    """默认全量导入遇到无法识别或非法目录路径时必须在写入与清理前直接拒绝，保留已有配置。"""
    import_spy = mocker.patch.object(as_code_resources, "import_code_config")
    delete_spy = mocker.patch.object(as_code_parse.Strategy, "delete_by_strategy_ids")

    with pytest.raises(ValidationError) as exc_info:
        user_as_code.UserImportConfigResource().request(
            bk_biz_id=2,
            configs=bad_configs,
            incremental=False,
        )

    assert "configs" in exc_info.value.detail
    import_spy.assert_not_called()
    delete_spy.assert_not_called()


@pytest.mark.parametrize(
    "folder_res,import_res,expected_msg",
    [
        ({"result": True, "data": {"id": 7}}, {"result": False, "message": "grafana rejected"}, "grafana rejected"),
        ({"result": False, "message": "folder denied"}, {"result": True}, "create folder(team) failed: folder denied"),
    ],
)
def test_p2_grafana_import_failure_reported_in_errors(authenticated, mocker, folder_res, import_res, expected_msg):
    """Grafana 上游返回 result=False 时必须写入对应文件的 errors，禁止误报成功。"""
    mocker.patch.object(as_code_parse, "get_org_by_name", return_value={"id": 101})
    mocker.patch.object(as_code_parse.transaction, "atomic")
    mocker.patch.object(as_code_parse.api.grafana, "search_folder_or_dashboard", return_value={"data": []})
    mocker.patch.object(as_code_parse.api.grafana, "get_all_data_source", return_value={"data": []})
    mocker.patch.object(as_code_parse.api.grafana, "create_folder", return_value=folder_res)
    mocker.patch.object(as_code_parse.api.grafana, "import_dashboard", return_value=import_res)
    mocker.patch.object(as_code_parse, "convert_duty_rules", return_value=[])
    mocker.patch.object(as_code_parse, "convert_notices", return_value=[])
    mocker.patch.object(as_code_parse, "convert_actions", return_value=[])
    mocker.patch.object(as_code_parse, "convert_rules", return_value=[])
    mocker.patch.object(as_code_parse, "convert_assign_groups", return_value=[])
    mocker.patch.object(
        as_code_parse.DutyRule, "objects", Mock(filter=Mock(return_value=Mock(only=Mock(return_value=[]))))
    )
    mocker.patch.object(
        as_code_parse.UserGroup, "objects", Mock(filter=Mock(return_value=Mock(only=Mock(return_value=[]))))
    )
    mocker.patch.object(
        as_code_parse.ActionPlugin, "objects", Mock(get=Mock(side_effect=as_code_parse.ActionPlugin.DoesNotExist))
    )
    mocker.patch.object(
        as_code_parse.ActionConfig, "objects", Mock(filter=Mock(return_value=Mock(only=Mock(return_value=[]))))
    )
    mocker.patch.object(as_code_resources, "send_frontend_report_event")

    result = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={"grafana/team/overview.json": json.dumps({"title": "Overview"})},
        incremental=True,
    )

    assert result["result"] is False
    assert result["errors"] == {"grafana/team/overview.json": expected_msg}


def test_p2_non_integer_bkcc_space_uid_returns_field_validation_error(authenticated, mocker):
    """业务型 space_uid 后缀非整数时必须返回字段级 ValidationError，而不是落入 ValueError。"""
    mocker.patch.object(user_as_code, "space_uid_to_bk_biz_id", side_effect=real_space_uid_to_bk_biz_id)
    perform = mocker.patch.object(ExportConfigResource, "perform_request")

    with pytest.raises(ValidationError) as exc_info:
        user_as_code.UserExportConfigResource().request(space_uid="bkcc__not_an_int")

    assert "space_uid" in exc_info.value.detail
    perform.assert_not_called()


@pytest.mark.parametrize(
    "bad_configs",
    [
        {"rule/a.yaml": 123},
        {"rule/a.yaml": {"name": "a"}},
        {"rule/a.yaml": None},
        ["rule/a.yaml"],
    ],
)
def test_p2_non_string_config_values_return_field_validation_error(authenticated, mocker, bad_configs):
    """configs 中非字符串内容或非字典结构必须在导入前返回字段级 ValidationError。"""
    import_spy = mocker.patch.object(as_code_resources, "import_code_config")

    with pytest.raises(ValidationError) as exc_info:
        user_as_code.UserImportConfigResource().request(bk_biz_id=2, configs=bad_configs, incremental=True)

    assert "configs" in exc_info.value.detail
    import_spy.assert_not_called()


@pytest.mark.parametrize(
    "exc,expected_decision",
    [
        (PermissionDeniedError(context={"action_name": "策略管理"}), "denied"),
        (ProviderUnavailable("iam backend timeout"), "failed"),
    ],
)
def test_p2_audit_distinguishes_iam_permission_denied_error_from_dependency_failure(
    authenticated, mocker, caplog, exc, expected_decision
):
    """业务 IAM 拒绝（PermissionDeniedError）必须审计为 denied，依赖故障审计为 failed。"""
    caplog.set_level(logging.WARNING, logger=user_as_code.__name__)
    authenticated.permission.return_value.is_allowed_by_biz.side_effect = exc

    with pytest.raises(type(exc)):
        user_as_code.UserImportConfigResource().request(
            bk_biz_id=2,
            configs={"rule/a.yaml": "name: a"},
            incremental=True,
        )

    assert f'"decision": "{expected_decision}"' in caplog.text
    assert f'"error_type": "{type(exc).__name__}"' in caplog.text

    caplog.clear()
    with pytest.raises(type(exc)):
        user_as_code.UserExportConfigResource().request(
            bk_biz_id=2,
            rule_ids=[1],
            action_ids=[],
            assign_group_ids=[],
            notice_group_ids=[],
            recording_rule_ids=[],
            dashboard_uids=[],
        )

    assert f'"decision": "{expected_decision}"' in caplog.text
    assert f'"error_type": "{type(exc).__name__}"' in caplog.text


def test_p1_assign_rule_cleanup_and_export_preserve_and_hide_cross_biz_rows(authenticated, mocker):
    """分派子规则在导出与全量清理时均必须限定 bk_biz_id：异业务存量行不得进入导出，也不得在清理中被误删。"""
    group_biz2 = SimpleNamespace(
        id=10, bk_biz_id=2, name="biz2-group", priority=1, app="as_code", path="old.yaml", source=""
    )
    rule_biz2 = SimpleNamespace(id=101, assign_group_id=10, bk_biz_id=2, metric="biz2_metric")
    rule_biz3_dirty = SimpleNamespace(id=102, assign_group_id=10, bk_biz_id=3, metric="biz3_secret_metric")

    groups_store = [group_biz2]
    rules_store = [rule_biz2, rule_biz3_dirty]

    class StoreQS:
        def __init__(self, store, items=None):
            self._store = store
            self._items = list(store if items is None else items)

        def filter(self, **kwargs):
            matched = []
            for item in self._items:
                ok = True
                for key, val in kwargs.items():
                    if key.endswith("__in"):
                        ok = ok and getattr(item, key[:-4], None) in val
                    else:
                        ok = ok and getattr(item, key, None) == val
                if ok:
                    matched.append(item)
            return StoreQS(self._store, matched)

        def exclude(self, **kwargs):
            matched = []
            for item in self._items:
                excluded = True
                for key, val in kwargs.items():
                    if key.endswith("__in"):
                        excluded = excluded and getattr(item, key[:-4], None) in val
                    else:
                        excluded = excluded and getattr(item, key, None) == val
                if not excluded:
                    matched.append(item)
            return StoreQS(self._store, matched)

        def only(self, *args):
            return self

        def values_list(self, field, flat=False):
            return [getattr(item, field) for item in self._items]

        def delete(self):
            to_remove = set(id(item) for item in self._items)
            self._store[:] = [item for item in self._store if id(item) not in to_remove]
            return (len(to_remove), {})

        def update(self, **kwargs):
            return len(self._items)

        def __iter__(self):
            return iter(self._items)

    mocker.patch.object(as_code_resources.AlertAssignGroup, "objects", StoreQS(groups_store))
    mocker.patch.object(as_code_resources.AlertAssignRule, "objects", StoreQS(rules_store))
    mocker.patch.object(
        as_code_resources.UserGroup,
        "objects",
        StoreQS([SimpleNamespace(id=1, pk=1, bk_biz_id=2, name="ops", path="")]),
    )
    mocker.patch.object(as_code_resources.ActionConfig, "objects", StoreQS([]))

    def fake_assign_rule_slz(instance, many=False):
        return SimpleNamespace(
            data=[
                {
                    "id": item.id,
                    "assign_group_id": item.assign_group_id,
                    "bk_biz_id": item.bk_biz_id,
                    "user_groups": [1],
                    "is_enabled": True,
                    "conditions": [
                        {"field": item.metric, "method": "eq", "value": ["1"], "condition": "and"},
                    ],
                    "actions": [{"action_type": "notice", "is_enabled": True, "upgrade_config": {}}],
                }
                for item in instance
            ]
        )

    mocker.patch.object(as_code_resources, "AssignRuleSlz", side_effect=fake_assign_rule_slz)

    exported = user_as_code.UserExportConfigResource().request(
        bk_biz_id=2,
        rule_ids=[],
        action_ids=[],
        notice_group_ids=[],
        recording_rule_ids=[],
        dashboard_uids=[],
        assign_group_ids=[10],
    )
    exported_yaml = exported["assign_group"]["old.yaml"]
    assert "biz2_metric" in exported_yaml
    assert "biz3_secret_metric" not in exported_yaml

    # 全量导入清理旧分派组时，只能删除本业务子规则，异业务存量行必须保留
    mocker.patch.object(as_code_parse.AlertAssignGroup, "objects", StoreQS(groups_store))
    mocker.patch.object(as_code_parse.AlertAssignRule, "objects", StoreQS(rules_store))
    mocker.patch.object(as_code_parse.StrategyModel, "objects", StoreQS([]))
    mocker.patch.object(as_code_parse.UserGroup, "objects", StoreQS([]))
    mocker.patch.object(as_code_parse.ActionConfig, "objects", StoreQS([]))
    mocker.patch.object(as_code_parse.DutyRule, "objects", StoreQS([]))
    mocker.patch.object(
        as_code_parse.ActionPlugin,
        "objects",
        SimpleNamespace(all=lambda: [], get=Mock(side_effect=as_code_parse.ActionPlugin.DoesNotExist)),
    )
    mocker.patch.object(as_code_parse.Strategy, "delete_by_strategy_ids")
    mocker.patch.object(as_code_parse.transaction, "atomic")
    mocker.patch.object(as_code_parse, "convert_duty_rules", return_value=[])
    mocker.patch.object(as_code_parse, "convert_notices", return_value=[])
    mocker.patch.object(as_code_parse, "convert_actions", return_value=[])
    mocker.patch.object(as_code_parse, "convert_rules", return_value=[])
    mocker.patch.object(as_code_parse, "convert_assign_groups", return_value=[])
    mocker.patch.object(as_code_parse, "get_user_group_strategies", return_value={})
    mocker.patch.object(as_code_parse, "get_user_group_assign_rules", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_strategy_dict", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_rules", return_value={})
    mocker.patch.object(as_code_resources, "send_frontend_report_event")

    result = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={"rule/keep.yaml": "name: keep"},
        incremental=False,
    )
    assert result["result"] is True
    assert groups_store == []
    assert [rule.id for rule in rules_store] == [102]
    assert rules_store[0].bk_biz_id == 3


def test_p1_action_snippets_matches_full_directory_segment_without_dropping_prefixed_action(authenticated, mocker):
    """snippets 必须按完整目录段匹配：action/snippets_notify.yaml 属于普通套餐且全量同步不被误删，action/snippets/base.yaml 归入片段。"""
    existing_action = SimpleNamespace(
        id=201,
        bk_biz_id=2,
        name="notify",
        plugin_id="1",
        app="as_code",
        path="snippets_notify.yaml",
        hash="h1",
        snippet="",
    )
    actions_store = [existing_action]

    class StoreQS:
        def __init__(self, store, items=None):
            self._store = store
            self._items = list(store if items is None else items)

        def filter(self, **kwargs):
            matched = []
            for item in self._items:
                ok = True
                for key, val in kwargs.items():
                    if key.endswith("__in"):
                        ok = ok and getattr(item, key[:-4], None) in val
                    else:
                        ok = ok and getattr(item, key, None) == val
                if ok:
                    matched.append(item)
            return StoreQS(self._store, matched)

        def exclude(self, **kwargs):
            matched = []
            for item in self._items:
                excluded = True
                for key, val in kwargs.items():
                    if key.endswith("__in"):
                        excluded = excluded and getattr(item, key[:-4], None) in val
                    else:
                        excluded = excluded and getattr(item, key, None) == val
                if not excluded:
                    matched.append(item)
            return StoreQS(self._store, matched)

        def only(self, *args):
            return self

        def values_list(self, field, flat=False):
            return [getattr(item, field) for item in self._items]

        def delete(self):
            to_remove = set(id(item) for item in self._items)
            self._store[:] = [item for item in self._store if id(item) not in to_remove]
            return (len(to_remove), {})

        def update(self, **kwargs):
            for item in self._items:
                for key, val in kwargs.items():
                    setattr(item, key, val)
            return len(self._items)

        def __iter__(self):
            return iter(self._items)

    captured_actions = {}
    captured_assigns = {}

    def spy_convert_actions(**kwargs):
        captured_actions["configs"] = kwargs["configs"]
        captured_actions["snippets"] = kwargs["snippets"]
        # 模拟 hash 未变化跳过重建（全量清理阶段靠 action_configs.keys() 保护旧套餐不被删）
        return []

    def spy_convert_assigns(**kwargs):
        captured_assigns["configs"] = kwargs["configs"]
        captured_assigns["snippets"] = kwargs["snippets"]
        return []

    mocker.patch.object(as_code_parse, "convert_duty_rules", return_value=[])
    mocker.patch.object(as_code_parse, "convert_notices", return_value=[])
    mocker.patch.object(as_code_parse, "convert_actions", side_effect=spy_convert_actions)
    mocker.patch.object(as_code_parse, "convert_rules", return_value=[])
    mocker.patch.object(as_code_parse, "convert_assign_groups", side_effect=spy_convert_assigns)
    mocker.patch.object(as_code_parse.transaction, "atomic")
    mocker.patch.object(as_code_parse.Strategy, "delete_by_strategy_ids")
    mocker.patch.object(as_code_parse.StrategyModel, "objects", StoreQS([]))
    mocker.patch.object(as_code_parse.AlertAssignGroup, "objects", StoreQS([]))
    mocker.patch.object(as_code_parse.AlertAssignRule, "objects", StoreQS([]))
    mocker.patch.object(as_code_parse.UserGroup, "objects", StoreQS([]))
    mocker.patch.object(as_code_parse.ActionConfig, "objects", StoreQS(actions_store))
    mocker.patch.object(as_code_parse.DutyRule, "objects", StoreQS([]))
    mocker.patch.object(
        as_code_parse.ActionPlugin,
        "objects",
        SimpleNamespace(all=lambda: [], get=Mock(side_effect=as_code_parse.ActionPlugin.DoesNotExist)),
    )
    mocker.patch.object(as_code_parse, "get_user_group_strategies", return_value={})
    mocker.patch.object(as_code_parse, "get_user_group_assign_rules", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_strategy_dict", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_rules", return_value={})
    mocker.patch.object(as_code_resources, "send_frontend_report_event")

    result = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={
            "action/snippets_notify.yaml": "name: notify",
            "action/snippets/base.yaml": "timeout: 60",
            "assign_group/snippets_group.yaml": "name: grp",
            "assign_group/snippets/common.yaml": "priority: 1",
        },
        incremental=False,
    )

    assert result["result"] is True
    assert list(captured_actions["configs"].keys()) == ["snippets_notify.yaml"]
    assert list(captured_actions["snippets"].keys()) == ["base.yaml"]
    assert list(captured_assigns["configs"].keys()) == ["snippets_group.yaml"]
    assert list(captured_assigns["snippets"].keys()) == ["common.yaml"]
    assert len(actions_store) == 1
    assert existing_action.app == "as_code"
    assert existing_action.path == "snippets_notify.yaml"


@pytest.mark.parametrize(
    "folders_res,datasources_res,expected_msg",
    [
        (
            {"result": False, "data": None, "message": "grafana folder api 502"},
            {"result": True, "data": []},
            "grafana folder api 502",
        ),
        (
            {"result": True, "data": []},
            {"result": False, "data": None, "message": "grafana datasource api 503"},
            "grafana datasource api 503",
        ),
    ],
)
def test_p2_grafana_preflight_query_failure_returns_file_errors_instead_of_type_error(
    authenticated, mocker, folders_res, datasources_res, expected_msg
):
    """Grafana 前置目录/数据源查询返回 result=False, data=None 时，必须返回按文件定位的 errors 而非抛出 TypeError。"""
    mocker.patch.object(as_code_parse, "get_org_by_name", return_value={"id": 101})
    mocker.patch.object(as_code_parse.api.grafana, "search_folder_or_dashboard", return_value=folders_res)
    mocker.patch.object(as_code_parse.api.grafana, "get_all_data_source", return_value=datasources_res)
    mocker.patch.object(as_code_parse, "convert_duty_rules", return_value=[])
    mocker.patch.object(as_code_parse, "convert_notices", return_value=[])
    mocker.patch.object(as_code_parse, "convert_actions", return_value=[])
    mocker.patch.object(as_code_parse, "convert_rules", return_value=[])
    mocker.patch.object(as_code_parse, "convert_assign_groups", return_value=[])
    mocker.patch.object(
        as_code_parse.DutyRule, "objects", Mock(filter=Mock(return_value=Mock(only=Mock(return_value=[]))))
    )
    mocker.patch.object(
        as_code_parse.UserGroup, "objects", Mock(filter=Mock(return_value=Mock(only=Mock(return_value=[]))))
    )
    mocker.patch.object(
        as_code_parse.ActionPlugin, "objects", Mock(get=Mock(side_effect=as_code_parse.ActionPlugin.DoesNotExist))
    )
    mocker.patch.object(
        as_code_parse.ActionConfig, "objects", Mock(filter=Mock(return_value=Mock(only=Mock(return_value=[]))))
    )
    mocker.patch.object(as_code_resources, "send_frontend_report_event")

    result = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={
            "grafana/a.json": json.dumps({"title": "A"}),
            "grafana/dir/b.json": json.dumps({"title": "B"}),
        },
        incremental=True,
    )

    assert result["result"] is False
    assert result["errors"] == {
        "grafana/a.json": expected_msg,
        "grafana/dir/b.json": expected_msg,
    }


def test_p1_stale_explicit_assign_rule_id_rejected_without_deleting_existing_rules(authenticated, mocker):
    """分派配置携带失效/非本组显式子规则 ID 时，校验与保存阶段均必须拒绝且不得清空既有有效子规则。"""
    existing_group = SimpleNamespace(
        id=50,
        bk_biz_id=2,
        name="grp-existing",
        priority=10,
        source="",
        app="as_code",
        path="existing.yaml",
        hash="old-hash",
        snippet="",
        save=Mock(),
    )
    existing_rule = SimpleNamespace(
        id=501,
        bk_biz_id=2,
        assign_group_id=50,
        user_groups=[1],
        conditions=[],
        actions=[],
        is_enabled=True,
        alert_severity=0,
        additional_tags=[],
    )
    rules_store = [existing_rule]
    delete_calls = []

    class StoreQS:
        def __init__(self, backing, items=None):
            self._backing = backing
            self._items = list(backing if items is None else items)

        def filter(self, **kwargs):
            items = list(self._items)
            for key, val in kwargs.items():
                if key.endswith("__in"):
                    field = key[:-4]
                    allowed = set(val)
                    items = [item for item in items if getattr(item, field, None) in allowed]
                else:
                    items = [item for item in items if getattr(item, key, None) == val]
            return StoreQS(self._backing, items)

        def exclude(self, **kwargs):
            items = list(self._items)
            for key, val in kwargs.items():
                if key.endswith("__in"):
                    field = key[:-4]
                    excluded = set(val)
                    items = [item for item in items if getattr(item, field, None) not in excluded]
                else:
                    items = [item for item in items if getattr(item, key, None) != val]
            return StoreQS(self._backing, items)

        def only(self, *args):
            return self

        def order_by(self, *args):
            return self

        def select_for_update(self):
            return self

        def exists(self):
            return bool(self._items)

        def get(self, **kwargs):
            matched = self.filter(**kwargs)._items
            if not matched:
                raise AlertAssignGroup.DoesNotExist()
            return matched[0]

        def values_list(self, *fields, flat=False):
            if flat:
                return [getattr(item, fields[0]) for item in self._items]
            return [tuple(getattr(item, field) for field in fields) for item in self._items]

        def update(self, **kwargs):
            for item in self._items:
                for key, val in kwargs.items():
                    setattr(item, key, val)
            return len(self._items)

        def delete(self):
            delete_calls.append([item.id for item in self._items])
            for item in list(self._items):
                if item in self._backing:
                    self._backing.remove(item)
            return (len(self._items), {})

        def bulk_create(self, objs):
            self._backing.extend(objs)
            return objs

        def __iter__(self):
            return iter(self._items)

    mocker.patch.object(AlertAssignGroup, "objects", StoreQS([existing_group]))
    mocker.patch.object(AlertAssignRule, "objects", StoreQS(rules_store))
    mocker.patch.object(as_code_parse.DutyRule, "objects", StoreQS([]))
    mocker.patch.object(
        as_code_parse.UserGroup,
        "objects",
        StoreQS([SimpleNamespace(id=1, bk_biz_id=2, name="ops", path="", app="")]),
    )
    mocker.patch.object(
        as_code_parse.ActionPlugin,
        "objects",
        SimpleNamespace(all=lambda: [], get=Mock(side_effect=as_code_parse.ActionPlugin.DoesNotExist)),
    )
    mocker.patch.object(as_code_parse.ActionConfig, "objects", StoreQS([]))
    mocker.patch.object(as_code_parse.StrategyModel, "objects", StoreQS([]))
    mocker.patch.object(as_code_resources, "send_frontend_report_event")

    stale_rule_yaml = """
name: grp-existing
priority: 10
rules:
  - id: 999
    user_groups:
      - ops
    conditions:
      - field: alert.metric
        method: eq
        value:
          - cpu
        condition: and
    actions: []
    enabled: true
"""
    # 1. 增量导入携带失效子规则 ID，校验阶段即返回文件级错误且保留原规则 501
    result = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={"assign_group/existing.yaml": stale_rule_yaml},
        incremental=True,
    )
    assert result["result"] is False
    assert "existing.yaml" in result["errors"]
    assert "999" in result["errors"]["existing.yaml"]
    assert [rule.id for rule in rules_store] == [501]
    assert delete_calls == []

    # 2. 新建分派组时携带显式子规则 ID 也必须被校验拒绝
    new_group_slz = BatchSaveAssignRulesSlz(
        data={
            "bk_biz_id": 2,
            "name": "brand-new",
            "priority": 20,
            "rules": [
                {
                    "id": 501,
                    "user_groups": [1],
                    "conditions": [],
                    "actions": [{"action_type": "notice", "is_enabled": True}],
                    "is_enabled": True,
                }
            ],
        }
    )
    assert new_group_slz.is_valid() is False
    assert [rule.id for rule in rules_store] == [501]

    # 3. 即使绕过 validate 或校验与落库间发生并发删除，save_rules 仍拒绝失效 ID 且不得删除原规则 501
    with pytest.raises(ValidationError) as exc_info:
        BatchSaveAssignRulesSlz.save_rules(
            existing_group,
            [{"id": 999, "user_groups": [1], "conditions": [], "actions": [], "is_enabled": True}],
        )
    assert "999" in str(exc_info.value)
    assert [rule.id for rule in rules_store] == [501]
    assert delete_calls == []


def test_p2_grafana_invalid_datasources_and_inputs_shape_returns_file_errors(authenticated, mocker):
    """Grafana datasources.yaml 或 __inputs 结构类型异常时，必须返回文件级 errors 而非抛出 AttributeError/KeyError/TypeError。"""
    mocker.patch.object(as_code_parse, "get_org_by_name", return_value={"id": 101})
    mocker.patch.object(as_code_parse.transaction, "atomic")
    mocker.patch.object(
        as_code_parse.api.grafana, "search_folder_or_dashboard", return_value={"result": True, "data": []}
    )
    mocker.patch.object(as_code_parse.api.grafana, "get_all_data_source", return_value={"result": True, "data": []})
    import_spy = mocker.patch.object(as_code_parse.api.grafana, "import_dashboard", return_value={"result": True})
    mocker.patch.object(as_code_parse, "convert_duty_rules", return_value=[])
    mocker.patch.object(as_code_parse, "convert_notices", return_value=[])
    mocker.patch.object(as_code_parse, "convert_actions", return_value=[])
    mocker.patch.object(as_code_parse, "convert_rules", return_value=[])
    mocker.patch.object(as_code_parse, "convert_assign_groups", return_value=[])
    mocker.patch.object(
        as_code_parse.DutyRule, "objects", Mock(filter=Mock(return_value=Mock(only=Mock(return_value=[]))))
    )
    mocker.patch.object(
        as_code_parse.UserGroup, "objects", Mock(filter=Mock(return_value=Mock(only=Mock(return_value=[]))))
    )
    mocker.patch.object(
        as_code_parse.ActionPlugin, "objects", Mock(get=Mock(side_effect=as_code_parse.ActionPlugin.DoesNotExist))
    )
    mocker.patch.object(
        as_code_parse.ActionConfig, "objects", Mock(filter=Mock(return_value=Mock(only=Mock(return_value=[]))))
    )
    mocker.patch.object(as_code_resources, "send_frontend_report_event")

    # 1. datasources.yaml 顶层是列表而非对象
    res_list = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={
            "grafana/datasources.yaml": "- uid-1\n- uid-2\n",
            "grafana/ok.json": json.dumps({"title": "OK"}),
        },
        incremental=True,
    )
    assert res_list["result"] is False
    assert "grafana/datasources.yaml" in res_list["errors"]
    import_spy.assert_not_called()

    # 2. datasources.yaml 值包含非字符串（不可哈希列表）
    res_bad_val = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={
            "grafana/datasources.yaml": "DS_PROM:\n  - not-a-string\n",
            "grafana/ok.json": json.dumps({"title": "OK"}),
        },
        incremental=True,
    )
    assert res_bad_val["result"] is False
    assert "grafana/datasources.yaml" in res_bad_val["errors"]
    import_spy.assert_not_called()

    # 3. 仪表盘顶层非对象以及 __inputs 多种非法形态
    res_inputs = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={
            "grafana/non_dict.json": json.dumps(["not-a-dict"]),
            "grafana/inputs_not_list.json": json.dumps({"title": "T1", "__inputs": "bad"}),
            "grafana/input_item_not_dict.json": json.dumps({"title": "T2", "__inputs": ["bad"]}),
            "grafana/input_missing_name.json": json.dumps(
                {"title": "T3", "__inputs": [{"type": "datasource", "pluginId": "prometheus"}]}
            ),
            "grafana/input_bad_plugin.json": json.dumps(
                {"title": "T4", "__inputs": [{"type": "datasource", "name": "DS_X", "pluginId": ["bad"]}]}
            ),
        },
        incremental=True,
    )
    assert res_inputs["result"] is False
    assert set(res_inputs["errors"].keys()) == {
        "grafana/non_dict.json",
        "grafana/inputs_not_list.json",
        "grafana/input_item_not_dict.json",
        "grafana/input_missing_name.json",
        "grafana/input_bad_plugin.json",
    }
    import_spy.assert_not_called()


@pytest.mark.parametrize(
    "cause_exc",
    [
        ProviderUnavailable("iam unreachable"),
        AuthAPIError("iam api 500"),
    ],
)
def test_p2_wrapped_iam_provider_error_audits_as_failed_not_denied(authenticated, caplog, cause_exc):
    """Permission.is_allowed 将 ProviderError/AuthAPIError 包装成 PermissionDeniedError 抛出时，必须仍拒绝放行且审计为 failed。"""

    def raise_wrapped_provider_error(*args, **kwargs):
        try:
            raise cause_exc
        except Exception as err:
            raise PermissionDeniedError(context={"action_name": "manage_rule"}) from err

    authenticated.permission.return_value.is_allowed_by_biz.side_effect = raise_wrapped_provider_error

    with caplog.at_level(logging.INFO, logger=user_as_code.__name__):
        with pytest.raises(PermissionDeniedError):
            user_as_code.UserImportConfigResource().request(
                bk_biz_id=2,
                configs={"rule/a.yaml": "name: a"},
                incremental=True,
            )

    import_audits = [
        json.loads(record.getMessage().split("USER_ASCODE_AUDIT: ", 1)[1])
        for record in caplog.records
        if "USER_ASCODE_AUDIT: " in record.getMessage()
    ]
    assert len(import_audits) == 1
    assert import_audits[0]["action"] == "import_config"
    assert import_audits[0]["decision"] == "failed"
    assert import_audits[0]["error_type"] == "PermissionDeniedError"

    caplog.clear()
    with caplog.at_level(logging.INFO, logger=user_as_code.__name__):
        with pytest.raises(PermissionDeniedError):
            user_as_code.UserExportConfigResource().request(
                bk_biz_id=2,
                rule_ids=[1],
                action_ids=[],
                assign_group_ids=[],
                notice_group_ids=[],
                recording_rule_ids=[],
                dashboard_uids=[],
            )

    export_audits = [
        json.loads(record.getMessage().split("USER_ASCODE_AUDIT: ", 1)[1])
        for record in caplog.records
        if "USER_ASCODE_AUDIT: " in record.getMessage()
    ]
    assert len(export_audits) == 1
    assert export_audits[0]["action"] == "export_config"
    assert export_audits[0]["decision"] == "failed"
    assert export_audits[0]["error_type"] == "PermissionDeniedError"


@pytest.mark.parametrize("bad_biz_id", ["²", "-²", "١٢٣", "2.0", "abc", True, False, 0, "0"])
def test_p2_unicode_digit_bk_biz_id_returns_field_validation_error(authenticated, mocker, bad_biz_id):
    """Unicode 上标/非 ASCII 数字等非法 bk_biz_id 必须返回字段级 ValidationError，不得触发 ValueError。"""
    export_perform = mocker.patch.object(ExportConfigResource, "perform_request")
    import_perform = mocker.patch.object(ImportConfigResource, "perform_request")

    with pytest.raises(ValidationError) as export_exc:
        user_as_code.UserExportConfigResource().request(bk_biz_id=bad_biz_id)
    assert "bk_biz_id" in export_exc.value.detail
    export_perform.assert_not_called()

    with pytest.raises(ValidationError) as import_exc:
        user_as_code.UserImportConfigResource().request(
            bk_biz_id=bad_biz_id,
            configs={"rule/a.yaml": "name: a"},
            incremental=True,
        )
    assert "bk_biz_id" in import_exc.value.detail
    import_perform.assert_not_called()


def test_p1_full_import_grafana_and_shape_failure_preserves_all_existing_resources(authenticated, mocker):
    """全量导入遇到 Grafana 非法形状、前置/写入失败或非对象配置时，原有策略/分派/通知组/套餐必须完整保留。"""
    strategies_store = [SimpleNamespace(id=101, bk_biz_id=2, app="as_code", path="old_rule.yaml", hash="h1")]
    groups_store = [SimpleNamespace(id=201, bk_biz_id=2, app="as_code", path="old_group.yaml", hash="h2")]
    rules_store = [SimpleNamespace(id=301, bk_biz_id=2, assign_group_id=201)]
    notices_store = [SimpleNamespace(id=401, bk_biz_id=2, app="as_code", path="old_notice.yaml", name="ops", hash="h3")]
    actions_store = [
        SimpleNamespace(
            id=501, bk_biz_id=2, app="as_code", path="old_action.yaml", name="act", plugin_id="1", hash="h4"
        )
    ]

    class StoreQS:
        def __init__(self, backing, items=None):
            self._backing = backing
            self._items = list(backing if items is None else items)

        def filter(self, **kwargs):
            items = list(self._items)
            for key, val in kwargs.items():
                if key.endswith("__in"):
                    field = key[:-4]
                    allowed = set(val)
                    items = [item for item in items if getattr(item, field, None) in allowed]
                else:
                    items = [item for item in items if getattr(item, key, None) == val]
            return StoreQS(self._backing, items)

        def exclude(self, **kwargs):
            items = list(self._items)
            for key, val in kwargs.items():
                if key.endswith("__in"):
                    field = key[:-4]
                    excluded = set(val)
                    items = [item for item in items if getattr(item, field, None) not in excluded]
                else:
                    items = [item for item in items if getattr(item, key, None) != val]
            return StoreQS(self._backing, items)

        def only(self, *args):
            return self

        def values_list(self, field, flat=False):
            return [getattr(item, field) for item in self._items]

        def delete(self):
            for item in list(self._items):
                if item in self._backing:
                    self._backing.remove(item)
            return (len(self._items), {})

        def update(self, **kwargs):
            for item in self._items:
                for key, val in kwargs.items():
                    setattr(item, key, val)
            return len(self._items)

        def __iter__(self):
            return iter(self._items)

    delete_strategies_spy = mocker.patch.object(as_code_parse.Strategy, "delete_by_strategy_ids")
    mocker.patch.object(as_code_parse.StrategyModel, "objects", StoreQS(strategies_store))
    mocker.patch.object(as_code_parse.AlertAssignGroup, "objects", StoreQS(groups_store))
    mocker.patch.object(as_code_parse.AlertAssignRule, "objects", StoreQS(rules_store))
    mocker.patch.object(as_code_parse.UserGroup, "objects", StoreQS(notices_store))
    mocker.patch.object(as_code_parse.ActionConfig, "objects", StoreQS(actions_store))
    mocker.patch.object(as_code_parse.DutyRule, "objects", StoreQS([]))
    mocker.patch.object(
        as_code_parse.ActionPlugin,
        "objects",
        SimpleNamespace(all=lambda: [], get=Mock(side_effect=as_code_parse.ActionPlugin.DoesNotExist)),
    )
    mocker.patch.object(as_code_parse, "get_user_group_strategies", return_value={})
    mocker.patch.object(as_code_parse, "get_user_group_assign_rules", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_strategy_dict", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_rules", return_value={})
    mocker.patch.object(as_code_resources, "send_frontend_report_event")

    mocker.patch.object(as_code_parse, "get_org_by_name", return_value={"id": 101})
    mocker.patch.object(as_code_parse.transaction, "atomic")
    mocker.patch.object(
        as_code_parse.api.grafana, "search_folder_or_dashboard", return_value={"result": True, "data": []}
    )
    mocker.patch.object(as_code_parse.api.grafana, "get_all_data_source", return_value={"result": True, "data": []})
    mocker.patch.object(
        as_code_parse.api.grafana,
        "import_dashboard",
        return_value={"result": False, "message": "grafana 500"},
    )

    def assert_all_preserved():
        delete_strategies_spy.assert_not_called()
        assert [s.id for s in strategies_store] == [101]
        assert [g.id for g in groups_store] == [201]
        assert [r.id for r in rules_store] == [301]
        assert [(n.id, n.app, n.path) for n in notices_store] == [(401, "as_code", "old_notice.yaml")]
        assert [(a.id, a.app, a.path) for a in actions_store] == [(501, "as_code", "old_action.yaml")]

    # 1. Grafana datasources.yaml 顶层为列表（全量同步失败，不得触发前置清理）
    res1 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={"grafana/datasources.yaml": "- uid-1\n"},
        incremental=False,
    )
    assert res1["result"] is False
    assert "grafana/datasources.yaml" in res1["errors"]
    assert_all_preserved()

    # 2. Grafana datasources.yaml 引用不存在数据源（预检阶段失败，不得触发清理）
    res2 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={
            "grafana/datasources.yaml": "DS_PROM: missing-uid\n",
            "grafana/ok.json": json.dumps({"title": "OK"}),
        },
        incremental=False,
    )
    assert res2["result"] is False
    assert "grafana/datasources.yaml" in res2["errors"]
    assert_all_preserved()

    # 3. Grafana 运行期写入失败（在全量删除前返回错误，原有资源完整保留）
    res3 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={"grafana/ok.json": json.dumps({"title": "OK"})},
        incremental=False,
    )
    assert res3["result"] is False
    assert res3["errors"] == {"grafana/ok.json": "grafana 500"}
    assert_all_preserved()

    # 4. 非 Grafana 配置顶层非对象（在任何写入与全量清理前直接拦截）
    res4 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={"rule/bad.yaml": "- item-1\n"},
        incremental=False,
    )
    assert res4["result"] is False
    assert "rule/bad.yaml" in res4["errors"]
    assert_all_preserved()


@pytest.mark.parametrize(
    "bad_configs,expected_error_path",
    [
        ({"grafana/datasources.yaml": "null"}, "grafana/datasources.yaml"),
        ({"grafana/datasources.yaml": ""}, "grafana/datasources.yaml"),
        ({"grafana/datasources.yaml": "   \n# empty comment\n"}, "grafana/datasources.yaml"),
        ({"grafana/datasources.yaml": "~"}, "grafana/datasources.yaml"),
        ({"grafana/null_dash.json": "null"}, "grafana/null_dash.json"),
        (
            {"grafana/null_inputs.json": json.dumps({"title": "Bad", "__inputs": None})},
            "grafana/null_inputs.json",
        ),
    ],
)
def test_p1_full_import_grafana_null_or_empty_file_rejected_without_cleanup(
    authenticated, mocker, bad_configs, expected_error_path
):
    """全量导入显式传入内容为 null/空的 grafana/datasources.yaml 或非法仪表盘时，必须报错并保留全部既有资源。"""
    strategies_store = [SimpleNamespace(id=101, bk_biz_id=2, app="as_code", path="old_rule.yaml", hash="h1")]
    groups_store = [SimpleNamespace(id=201, bk_biz_id=2, app="as_code", path="old_group.yaml", hash="h2")]
    rules_store = [SimpleNamespace(id=301, bk_biz_id=2, assign_group_id=201)]
    notices_store = [SimpleNamespace(id=401, bk_biz_id=2, app="as_code", path="old_notice.yaml", name="ops", hash="h3")]
    actions_store = [
        SimpleNamespace(
            id=501, bk_biz_id=2, app="as_code", path="old_action.yaml", name="act", plugin_id="1", hash="h4"
        )
    ]

    class StoreQS:
        def __init__(self, backing, items=None):
            self._backing = backing
            self._items = list(backing if items is None else items)

        def filter(self, **kwargs):
            items = list(self._items)
            for key, val in kwargs.items():
                if key.endswith("__in"):
                    field = key[:-4]
                    allowed = set(val)
                    items = [item for item in items if getattr(item, field, None) in allowed]
                else:
                    items = [item for item in items if getattr(item, key, None) == val]
            return StoreQS(self._backing, items)

        def exclude(self, **kwargs):
            items = list(self._items)
            for key, val in kwargs.items():
                if key.endswith("__in"):
                    field = key[:-4]
                    excluded = set(val)
                    items = [item for item in items if getattr(item, field, None) not in excluded]
                else:
                    items = [item for item in items if getattr(item, key, None) != val]
            return StoreQS(self._backing, items)

        def only(self, *args):
            return self

        def values_list(self, field, flat=False):
            return [getattr(item, field) for item in self._items]

        def delete(self):
            for item in list(self._items):
                if item in self._backing:
                    self._backing.remove(item)
            return (len(self._items), {})

        def update(self, **kwargs):
            for item in self._items:
                for key, val in kwargs.items():
                    setattr(item, key, val)
            return len(self._items)

        def __iter__(self):
            return iter(self._items)

    delete_strategies_spy = mocker.patch.object(as_code_parse.Strategy, "delete_by_strategy_ids")
    get_org_spy = mocker.patch.object(as_code_parse, "get_or_create_org")
    mocker.patch.object(as_code_parse.StrategyModel, "objects", StoreQS(strategies_store))
    mocker.patch.object(as_code_parse.AlertAssignGroup, "objects", StoreQS(groups_store))
    mocker.patch.object(as_code_parse.AlertAssignRule, "objects", StoreQS(rules_store))
    mocker.patch.object(as_code_parse.UserGroup, "objects", StoreQS(notices_store))
    mocker.patch.object(as_code_parse.ActionConfig, "objects", StoreQS(actions_store))
    mocker.patch.object(as_code_parse.DutyRule, "objects", StoreQS([]))
    mocker.patch.object(
        as_code_parse.ActionPlugin,
        "objects",
        SimpleNamespace(all=lambda: [], get=Mock(side_effect=as_code_parse.ActionPlugin.DoesNotExist)),
    )
    mocker.patch.object(as_code_parse, "get_user_group_strategies", return_value={})
    mocker.patch.object(as_code_parse, "get_user_group_assign_rules", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_strategy_dict", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_rules", return_value={})
    mocker.patch.object(as_code_resources, "send_frontend_report_event")

    result = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs=bad_configs,
        incremental=False,
    )

    assert result["result"] is False
    assert expected_error_path in result["errors"]
    get_org_spy.assert_not_called()
    delete_strategies_spy.assert_not_called()
    assert [s.id for s in strategies_store] == [101]
    assert [g.id for g in groups_store] == [201]
    assert [r.id for r in rules_store] == [301]
    assert [(n.id, n.app, n.path) for n in notices_store] == [(401, "as_code", "old_notice.yaml")]
    assert [(a.id, a.app, a.path) for a in actions_store] == [(501, "as_code", "old_action.yaml")]


@pytest.mark.parametrize("incremental", [True, False])
def test_p1_mixed_import_failure_writes_no_partial_updates_across_all_types(authenticated, mocker, incremental):
    """混合导入在下游分派组校验失败时，上游策略/轮值/通知组/套餐/Grafana 均不得发生任何局部写入或全量清理。"""
    existing_strategy = SimpleNamespace(
        id=101, bk_biz_id=2, app="as_code", path="old_rule.yaml", name="old-rule", hash="h1", snippet=""
    )
    existing_group = SimpleNamespace(
        id=201, bk_biz_id=2, app="as_code", path="existing.yaml", name="grp-1", priority=10, hash="h2", snippet=""
    )
    existing_rule = SimpleNamespace(id=301, bk_biz_id=2, assign_group_id=201)
    existing_notice = SimpleNamespace(
        id=401, bk_biz_id=2, app="as_code", path="ops.yaml", name="ops", hash="h3", snippet=""
    )
    strategies_store = [existing_strategy]
    groups_store = [existing_group]
    rules_store = [existing_rule]
    notices_store = [existing_notice]

    class StoreQS:
        def __init__(self, backing, items=None):
            self._backing = backing
            self._items = list(backing if items is None else items)

        def filter(self, **kwargs):
            items = list(self._items)
            for key, val in kwargs.items():
                if key.endswith("__in"):
                    field = key[:-4]
                    allowed = set(val)
                    items = [item for item in items if getattr(item, field, None) in allowed]
                else:
                    items = [item for item in items if getattr(item, key, None) == val]
            return StoreQS(self._backing, items)

        def exclude(self, **kwargs):
            items = list(self._items)
            for key, val in kwargs.items():
                if key.endswith("__in"):
                    field = key[:-4]
                    excluded = set(val)
                    items = [item for item in items if getattr(item, field, None) not in excluded]
                else:
                    items = [item for item in items if getattr(item, key, None) != val]
            return StoreQS(self._backing, items)

        def only(self, *args):
            return self

        def exists(self):
            return bool(self._items)

        def values_list(self, field, flat=False):
            return [getattr(item, field) for item in self._items]

        def delete(self):
            for item in list(self._items):
                if item in self._backing:
                    self._backing.remove(item)
            return (len(self._items), {})

        def update(self, **kwargs):
            for item in self._items:
                for key, val in kwargs.items():
                    setattr(item, key, val)
            return len(self._items)

        def __iter__(self):
            return iter(self._items)

    # 1. 场景 A：合法 rule + 非法 assign_group（同层级混合导入），Strategy.save 与 StrategyModel.update 均不得触发
    strategy_obj = Mock(id=101)
    mocker.patch.object(
        as_code_parse,
        "convert_rules",
        return_value=[
            {
                "path": "old_rule.yaml",
                "obj": strategy_obj,
                "hash": "new-rule-hash",
                "snippet": "",
                "schema_error": None,
                "parse_error": None,
                "validate_error": None,
            }
        ],
    )
    mocker.patch.object(as_code_parse, "convert_duty_rules", return_value=[])
    mocker.patch.object(as_code_parse, "convert_notices", return_value=[])
    mocker.patch.object(as_code_parse, "convert_actions", return_value=[])
    delete_strategies_spy = mocker.patch.object(as_code_parse.Strategy, "delete_by_strategy_ids")
    grafana_import_spy = mocker.patch.object(as_code_parse.api.grafana, "import_dashboard")
    mocker.patch.object(as_code_parse, "get_org_by_name", return_value={"id": 101})
    mocker.patch.object(as_code_parse.transaction, "atomic")
    mocker.patch.object(
        as_code_parse.api.grafana, "search_folder_or_dashboard", return_value={"result": True, "data": []}
    )
    mocker.patch.object(as_code_parse.api.grafana, "get_all_data_source", return_value={"result": True, "data": []})
    mocker.patch.object(as_code_parse.StrategyModel, "objects", StoreQS(strategies_store))
    mocker.patch.object(as_code_parse.AlertAssignGroup, "objects", StoreQS(groups_store))
    mocker.patch.object(as_code_parse.AlertAssignRule, "objects", StoreQS(rules_store))
    mocker.patch.object(as_code_parse.UserGroup, "objects", StoreQS(notices_store))
    mocker.patch.object(as_code_parse.ActionConfig, "objects", StoreQS([]))
    mocker.patch.object(as_code_parse.DutyRule, "objects", StoreQS([]))
    mocker.patch.object(
        as_code_parse.ActionPlugin,
        "objects",
        SimpleNamespace(all=lambda: [], get=Mock(side_effect=as_code_parse.ActionPlugin.DoesNotExist)),
    )
    mocker.patch.object(as_code_parse, "get_user_group_strategies", return_value={})
    mocker.patch.object(as_code_parse, "get_user_group_assign_rules", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_strategy_dict", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_rules", return_value={})
    mocker.patch.object(as_code_resources, "send_frontend_report_event")

    bad_assign_yaml = """
name: grp-1
priority: 10
rules:
  - id: 999
    user_groups:
      - ops
    conditions:
      - field: alert.metric
        method: eq
        value:
          - cpu
        condition: and
    actions: []
    enabled: true
"""
    res_same_tier = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={
            "rule/old_rule.yaml": "name: updated-rule\n",
            "assign_group/existing.yaml": bad_assign_yaml,
            "grafana/ok.json": json.dumps({"title": "OK"}),
        },
        incremental=incremental,
    )

    assert res_same_tier["result"] is False
    assert "existing.yaml" in res_same_tier["errors"]
    strategy_obj.convert.assert_not_called()
    strategy_obj.save.assert_not_called()
    grafana_import_spy.assert_not_called()
    delete_strategies_spy.assert_not_called()
    assert existing_strategy.hash == "h1"
    assert [s.id for s in strategies_store] == [101]
    assert [g.id for g in groups_store] == [201]
    assert [r.id for r in rules_store] == [301]

    # 2. 场景 B：跨层级混合导入（待写入 duty + notice + action + rule + 非法 assign_group），上游全部不得落库
    duty_slz = Mock(validated_data={"name": "duty-new"})
    notice_slz = Mock(validated_data={"name": "notice-new"})
    action_slz = Mock(validated_data={"name": "action-new", "plugin_id": "1"})
    mocker.patch.object(
        as_code_parse,
        "convert_duty_rules",
        return_value=[
            {
                "path": "d1.yaml",
                "obj": duty_slz,
                "hash": "hd",
                "snippet": "",
                "schema_error": None,
                "parse_error": None,
                "validate_error": None,
            }
        ],
    )
    mocker.patch.object(
        as_code_parse,
        "convert_actions",
        return_value=[
            {
                "path": "a1.yaml",
                "obj": action_slz,
                "hash": "ha",
                "snippet": "",
                "schema_error": None,
                "parse_error": None,
                "validate_error": None,
            }
        ],
    )
    mocker.patch.object(as_code_parse, "_prevalidate_notices_with_pending_duties", return_value={})
    save_notice_action_spy = mocker.patch.object(as_code_parse, "save_notice_and_action_records")

    res_cross_tier = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={
            "duty/d1.yaml": "name: duty-new\n",
            "notice/n1.yaml": "name: notice-new\n",
            "action/a1.yaml": "name: action-new\n",
            "rule/old_rule.yaml": "name: updated-rule\n",
            "assign_group/existing.yaml": bad_assign_yaml,
            "grafana/ok.json": json.dumps({"title": "OK"}),
        },
        incremental=incremental,
    )

    assert res_cross_tier["result"] is False
    assert "existing.yaml" in res_cross_tier["errors"]
    duty_slz.save.assert_not_called()
    notice_slz.save.assert_not_called()
    action_slz.save.assert_not_called()
    save_notice_action_spy.assert_not_called()
    strategy_obj.save.assert_not_called()
    grafana_import_spy.assert_not_called()
    delete_strategies_spy.assert_not_called()
    assert existing_strategy.hash == "h1"
    assert [g.id for g in groups_store] == [201]
    assert [r.id for r in rules_store] == [301]


def test_p1_assign_save_transaction_preserves_group_and_rules_on_stale_rule_id(mocker, django_db_blocker):
    """使用真实 Django SQLite 数据库与真实 transaction.atomic，验证失效或并发消失的子规则 ID 触发事务回滚并保留整组与子规则原状。"""
    from django.db import connections, router
    from django.db.backends.sqlite3.base import DatabaseWrapper
    from django.db.models.query import QuerySet

    db_alias = router.db_for_write(AlertAssignGroup)
    assert db_alias == router.db_for_write(AlertAssignRule)

    sqlite_conn = DatabaseWrapper(
        {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:",
            "ATOMIC_REQUESTS": False,
            "AUTOCOMMIT": True,
            "CONN_MAX_AGE": 0,
            "CONN_HEALTH_CHECKS": False,
            "OPTIONS": {},
            "TIME_ZONE": "UTC",
            "TEST": {},
        },
        alias=db_alias,
    )
    had_prev = hasattr(connections._connections, db_alias)
    prev_conn = getattr(connections._connections, db_alias, None)

    with django_db_blocker.unblock():
        setattr(connections._connections, db_alias, sqlite_conn)
        try:
            with sqlite_conn.schema_editor() as editor:
                editor.create_model(AlertAssignGroup)
                editor.create_model(AlertAssignRule)

            group = AlertAssignGroup.objects.create(
                bk_biz_id=2, name="orig-group", priority=10, hash="h1", snippet="s1"
            )
            rule = AlertAssignRule.objects.create(
                bk_biz_id=2,
                assign_group_id=group.id,
                user_groups=[1],
                conditions=[],
                actions=[{"action_type": "notice", "is_enabled": True}],
                is_enabled=True,
            )

            # 1. 失效子规则 ID 在真实 transaction.atomic 下被拒绝，整组与子规则保持原状
            with pytest.raises(ValidationError):
                BatchSaveAssignRulesSlz.save(
                    {
                        "bk_biz_id": 2,
                        "assign_group_id": group.id,
                        "name": "renamed-group",
                        "priority": 1,
                        "rules": [
                            {
                                "id": rule.id + 999,
                                "user_groups": [2],
                                "conditions": [],
                                "actions": [],
                                "is_enabled": False,
                            }
                        ],
                    }
                )
            group.refresh_from_db()
            rule.refresh_from_db()
            assert (group.name, group.priority, group.hash, group.snippet) == ("orig-group", 10, "h1", "s1")
            assert (rule.is_enabled, rule.user_groups) == (True, [1])
            assert list(AlertAssignRule.objects.filter(assign_group_id=group.id).values_list("id", flat=True)) == [
                rule.id
            ]

            # 2. 新建分派组时携带显式子规则 ID 在真实事务下被拒绝，不产生残余组
            with pytest.raises(ValidationError):
                BatchSaveAssignRulesSlz.save(
                    {
                        "bk_biz_id": 2,
                        "name": "new-group",
                        "priority": 2,
                        "rules": [
                            {"id": rule.id, "user_groups": [1], "conditions": [], "actions": [], "is_enabled": True}
                        ],
                    }
                )
            assert list(AlertAssignGroup.objects.values_list("id", flat=True)) == [group.id]
            assert list(AlertAssignRule.objects.values_list("id", flat=True)) == [rule.id]

            # 3. 模拟 group.save() 已写入后 rule update 返回 0（并发消失）：真实 SQLite transaction.atomic 回滚整组与规则
            original_update = QuerySet.update

            def zero_update_for_assign_rule(self, **kwargs):
                if self.model is AlertAssignRule:
                    return 0
                return original_update(self, **kwargs)

            mocker.patch.object(QuerySet, "update", zero_update_for_assign_rule)
            with pytest.raises(ValidationError):
                BatchSaveAssignRulesSlz.save(
                    {
                        "bk_biz_id": 2,
                        "assign_group_id": group.id,
                        "name": "renamed-group",
                        "priority": 1,
                        "rules": [
                            {"id": rule.id, "user_groups": [2], "conditions": [], "actions": [], "is_enabled": False}
                        ],
                    }
                )
            group.refresh_from_db()
            rule.refresh_from_db()
            assert (group.name, group.priority, group.hash, group.snippet) == ("orig-group", 10, "h1", "s1")
            assert (rule.is_enabled, rule.user_groups) == (True, [1])
            assert list(AlertAssignRule.objects.filter(assign_group_id=group.id).values_list("id", flat=True)) == [
                rule.id
            ]
        finally:
            sqlite_conn.close()
            if had_prev:
                setattr(connections._connections, db_alias, prev_conn)
            else:
                delattr(connections._connections, db_alias)


@pytest.mark.parametrize(
    "configs,provider_behavior,expected_decision",
    [
        ({"grafana/d.json": "{}"}, "provider_unavailable", "failed"),
        ({"grafana/d.json": "{}"}, "deny", "denied"),
        ({"rule/a.yaml": "name: a"}, "provider_unavailable", "failed"),
        ({"rule/a.yaml": "name: a"}, "deny", "denied"),
    ],
)
def test_p2_real_permission_provider_error_on_new_dashboard_and_biz_action_audits_correctly(
    mocker, settings, caplog, configs, provider_behavior, expected_decision
):
    """不 mock Permission，直接从真实 Provider 层注入 ProviderUnavailable 与正常拒绝，验证 NEW_DASHBOARD 及业务动作审计准确分类。"""
    from bkmonitor.iam import permission as iam_permission_mod
    from iam_engine.core.config import AuthMode
    from iam_engine.core.types import AuthResult

    settings.ENABLE_MULTI_TENANT_MODE = True
    settings.SKIP_IAM_PERMISSION_CHECK = False
    request = SimpleNamespace(
        user=SimpleNamespace(username="alice", tenant_id="tenant-a", is_authenticated=True),
        jwt=SimpleNamespace(
            is_valid=True,
            app={"app_code": "", "verified": False},
            user={"username": "alice", "verified": True},
        ),
        META={"HTTP_X_BK_TENANT_ID": "tenant-a", "HTTP_X_BKAPI_REQUEST_ID": "gw-req-real-iam"},
        skip_check=False,
    )
    mocker.patch.object(user_as_code, "get_request", return_value=request)
    mocker.patch("bkmonitor.utils.request.get_request", return_value=request)
    mocker.patch("monitor_web.grafana.permissions.get_request_tenant_id", return_value="tenant-a")
    mocker.patch.object(user_as_code, "is_biz_in_tenant", return_value=True)
    mocker.patch.object(
        user_as_code,
        "bk_biz_id_to_space_uid",
        side_effect=lambda biz_id: f"bkcc__{biz_id}" if biz_id else "",
    )
    mocker.patch(
        "bkmonitor.utils.serializers.space_uid_to_bk_biz_id",
        side_effect=lambda uid: int(uid.split("__", 1)[1]) if uid.startswith("bkcc__") else 0,
    )
    mocker.patch.object(iam_permission_mod, "bk_biz_id_to_space_uid", side_effect=lambda biz_id: f"bkcc__{biz_id}")
    mocker.patch.object(iam_permission_mod, "is_bk_saas_space", return_value=False)

    class FakeAuthProvider:
        name = "v4"

        def is_allowed(self, req):
            if provider_behavior == "provider_unavailable":
                raise ProviderUnavailable("iam backend timeout")
            return AuthResult.deny(self.name)

        def get_apply_data(self, action_ids, resources):
            return {}, ""

    mocker.patch.object(
        iam_permission_mod,
        "get_mode_provider",
        return_value=SimpleNamespace(get_mode=lambda resources=(): AuthMode.V4),
    )
    mocker.patch.object(iam_permission_mod, "build_provider", return_value=FakeAuthProvider())
    perform_spy = mocker.patch.object(ImportConfigResource, "perform_request")

    with caplog.at_level(logging.INFO, logger=user_as_code.__name__):
        with pytest.raises(PermissionDeniedError) as exc_info:
            user_as_code.UserImportConfigResource().request(
                bk_biz_id=2,
                configs=configs,
                incremental=True,
            )

    perform_spy.assert_not_called()
    if provider_behavior == "provider_unavailable":
        assert isinstance(exc_info.value.__cause__, ProviderUnavailable)
    else:
        assert exc_info.value.__cause__ is None

    audits = [
        json.loads(record.getMessage().split("USER_ASCODE_AUDIT: ", 1)[1])
        for record in caplog.records
        if "USER_ASCODE_AUDIT: " in record.getMessage()
    ]
    assert len(audits) == 1
    assert audits[0]["action"] == "import_config"
    assert audits[0]["decision"] == expected_decision
    assert audits[0]["error_type"] == "PermissionDeniedError"


@pytest.fixture
def real_sqlite_db(django_db_blocker):
    """创建真实内存 SQLite 数据库并挂接到默认写库路由，支持真实 ORM 查询与 django.db.transaction.atomic 回滚。"""
    from django.db import connections, router
    from django.db.backends.sqlite3.base import DatabaseWrapper

    from bk_dataview import api as bk_dataview_api
    from bk_dataview.models import BuiltinRole, Org, OrgUser, Preferences, Role, User, UserRole
    from bk_dataview.models import Permission as GrafanaPermissionModel
    from bkmonitor.models import (
        ActionConfig,
        ActionPlugin,
        DutyArrange,
        DutyPlan,
        DutyRule,
        DutyRuleRelation,
        DutyRuleSnap,
        MetricListCache,
        StrategyModel,
        UserGroup,
    )

    db_alias = router.db_for_write(StrategyModel)
    metadata_alias = as_code_parse.recording_rule.metadata_config.DATABASE_CONNECTION_NAME
    grafana_alias = router.db_for_write(Org)
    aliases = []
    for alias in (db_alias, metadata_alias, grafana_alias):
        if alias not in aliases:
            aliases.append(alias)

    sqlite_conns = {}
    prev_conns = {}
    for alias in aliases:
        sqlite_conns[alias] = DatabaseWrapper(
            {
                "ENGINE": "django.db.backends.sqlite3",
                "NAME": ":memory:",
                "ATOMIC_REQUESTS": False,
                "AUTOCOMMIT": True,
                "CONN_MAX_AGE": 0,
                "CONN_HEALTH_CHECKS": False,
                "OPTIONS": {},
                "TIME_ZONE": "UTC",
                "TEST": {},
            },
            alias=alias,
        )
        prev_conns[alias] = (hasattr(connections._connections, alias), getattr(connections._connections, alias, None))

    bk_dataview_api._ORG_CACHE.clear()
    bk_dataview_api._USER_CACHE.clear()
    with django_db_blocker.unblock():
        for alias, conn in sqlite_conns.items():
            setattr(connections._connections, alias, conn)
        try:
            with sqlite_conns[db_alias].schema_editor() as editor:
                for model in (
                    DutyRule,
                    DutyArrange,
                    DutyRuleRelation,
                    DutyRuleSnap,
                    DutyPlan,
                    UserGroup,
                    ActionPlugin,
                    ActionConfig,
                    AlertAssignGroup,
                    AlertAssignRule,
                    MetricListCache,
                    StrategyModel,
                ):
                    editor.create_model(model)
            with sqlite_conns[grafana_alias].schema_editor() as editor:
                for model in (Org, Role, BuiltinRole, User, OrgUser, UserRole, Preferences, GrafanaPermissionModel):
                    editor.create_model(model)
            yield sqlite_conns[db_alias]
        finally:
            bk_dataview_api._ORG_CACHE.clear()
            bk_dataview_api._USER_CACHE.clear()
            for alias, conn in sqlite_conns.items():
                conn.close()
                had_prev, prev = prev_conns[alias]
                if had_prev:
                    setattr(connections._connections, alias, prev)
                elif hasattr(connections._connections, alias):
                    delattr(connections._connections, alias)


def test_p1_notice_prevalidation_enforces_duty_internal_channel_and_rejects_unknown_duty_without_writing_db(
    authenticated, real_sqlite_db, mocker
):
    """P1-1/P1-2: 预检必须保留 need_duty 校验内部通知渠道并拒绝含未知轮值名，失败时轮值与通知组均零落库。"""
    from bkmonitor.models import DutyRule, UserGroup

    mocker.patch.object(as_code_resources, "send_frontend_report_event")

    duty_yaml = """
name: oncall-rule
enabled: true
effective_time: "2026-01-01 00:00:00"
arranges:
  - time:
      - type: daily
        work:
          days: [1, 2, 3, 4, 5]
          date_range: []
          time_range: ["00:00--23:59"]
    users:
      - ["alice"]
    group:
      type: specified
"""
    # 1. 启用轮值但 channels 缺少内部渠道 "user"：必须在写库前拦截，DutyRule 零写入
    notice_missing_user_channel_yaml = """
version: "1.0"
name: grp-no-user-channel
channels:
  - wxwork-bot
duty_rules:
  - oncall.yaml
alert:
  "00:00--23:59":
    remind:
      notice_ways:
        - name: wxwork-bot
          receivers: ["chat-1"]
    warning:
      notice_ways:
        - name: wxwork-bot
          receivers: ["chat-1"]
    fatal:
      notice_ways:
        - name: wxwork-bot
          receivers: ["chat-1"]
action:
  "00:00--23:59":
    execute:
      notice_ways:
        - name: wxwork-bot
          receivers: ["chat-1"]
    execute_success:
      notice_ways:
        - name: wxwork-bot
          receivers: ["chat-1"]
    execute_failed:
      notice_ways:
        - name: wxwork-bot
          receivers: ["chat-1"]
"""
    res1 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={
            "duty/oncall.yaml": duty_yaml,
            "notice/bad_channel.yaml": notice_missing_user_channel_yaml,
        },
        incremental=True,
    )
    assert res1["result"] is False
    assert "bad_channel.yaml" in res1["errors"]
    assert DutyRule.objects.count() == 0
    assert UserGroup.objects.count() == 0

    # 2. duty_rules 同时包含合法名与未知名：禁止静默丢弃未知名，必须报错且 DB 零写入
    notice_mixed_unknown_duty_yaml = """
version: "1.0"
name: grp-unknown-duty
channels:
  - user
duty_rules:
  - oncall.yaml
  - nonexistent-duty
alert:
  "00:00--23:59":
    remind:
      notice_ways:
        - name: mail
    warning:
      notice_ways:
        - name: mail
    fatal:
      notice_ways:
        - name: mail
action:
  "00:00--23:59":
    execute:
      notice_ways:
        - name: mail
    execute_success:
      notice_ways:
        - name: mail
    execute_failed:
      notice_ways:
        - name: mail
"""
    res2 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={
            "duty/oncall.yaml": duty_yaml,
            "notice/unknown_duty.yaml": notice_mixed_unknown_duty_yaml,
        },
        incremental=True,
    )
    assert res2["result"] is False
    assert "unknown_duty.yaml" in res2["errors"]
    assert "nonexistent-duty" in res2["errors"]["unknown_duty.yaml"]
    assert DutyRule.objects.count() == 0
    assert UserGroup.objects.count() == 0


def test_p1_legacy_notice_duties_parse_writes_nothing_on_validation_failure(authenticated, real_sqlite_db, mocker):
    """P1-2: 旧版通知组 duties 在 parse() 阶段禁止直接写库，自身或同批次其他文件失败时 DutyRule 与 UserGroup 零落库。"""
    from bkmonitor.models import DutyRule, UserGroup

    mocker.patch.object(as_code_resources, "send_frontend_report_event")

    legacy_bad_channel_yaml = """
version: "1.0"
name: legacy-bad-channel
channels:
  - wxwork-bot
duties:
  - user_groups:
      - ["alice"]
    type: daily
    work:
      days: [1, 2, 3]
      time_range: "00:00--23:59"
    effective_time: "2026-01-01 00:00:00"
alert:
  "00:00--23:59":
    remind:
      notice_ways:
        - name: wxwork-bot
          receivers: ["chat-1"]
    warning:
      notice_ways:
        - name: wxwork-bot
          receivers: ["chat-1"]
    fatal:
      notice_ways:
        - name: wxwork-bot
          receivers: ["chat-1"]
action:
  "00:00--23:59":
    execute:
      notice_ways:
        - name: wxwork-bot
          receivers: ["chat-1"]
    execute_success:
      notice_ways:
        - name: wxwork-bot
          receivers: ["chat-1"]
    execute_failed:
      notice_ways:
        - name: wxwork-bot
          receivers: ["chat-1"]
"""
    res1 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={"notice/legacy_bad.yaml": legacy_bad_channel_yaml},
        incremental=True,
    )
    assert res1["result"] is False
    assert "legacy_bad.yaml" in res1["errors"]
    assert "need_duty" in res1["errors"]["legacy_bad.yaml"]
    assert DutyRule.objects.count() == 0
    assert UserGroup.objects.count() == 0

    legacy_valid_yaml = legacy_bad_channel_yaml.replace("legacy-bad-channel", "legacy-ok").replace(
        "  - wxwork-bot", "  - user\n  - wxwork-bot"
    )
    bad_assign_yaml = """
name: bad-assign
priority: 10
rules:
  - id: 9999
    user_groups:
      - legacy-ok
    conditions: []
    actions: []
    enabled: true
"""
    res2 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        configs={
            "notice/legacy_ok.yaml": legacy_valid_yaml,
            "assign_group/bad.yaml": bad_assign_yaml,
        },
        incremental=True,
    )
    assert res2["result"] is False
    assert "bad.yaml" in res2["errors"]
    assert DutyRule.objects.count() == 0
    assert UserGroup.objects.count() == 0


def test_p1_grafana_preflight_no_org_creation_and_apply_failure_rolls_back_all_db_writes(
    authenticated, real_sqlite_db, mocker
):
    """P1-1/P1-3: 业务校验失败不建组织；Grafana 建目录/多仪表盘部分失败或后续 DB 回滚时，bk_dataview 与 Grafana 变更均补偿为零残留。"""
    from bk_dataview import api as bk_dataview_api
    from bk_dataview.models import BuiltinRole, Org, OrgUser, Preferences, Role, UserRole
    from bkmonitor.models import UserGroup

    mocker.patch.object(as_code_resources, "send_frontend_report_event")
    mocker.patch.object(as_code_parse, "get_user_group_strategies", return_value={})
    mocker.patch.object(as_code_parse, "get_user_group_assign_rules", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_strategy_dict", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_rules", return_value={})

    def assert_grafana_db_clean():
        assert Org.objects.count() == 0
        assert Role.objects.count() == 0
        assert BuiltinRole.objects.count() == 0
        assert OrgUser.objects.count() == 0
        assert UserRole.objects.count() == 0
        assert Preferences.objects.count() == 0
        assert "2" not in bk_dataview_api._ORG_CACHE

    ops_group = UserGroup.objects.create(bk_biz_id=2, name="ops", app="as_code", path="ops.yaml", hash="h-ops")
    orig_assign = AlertAssignGroup.objects.create(
        bk_biz_id=2, name="orig-assign", priority=10, app="as_code", path="orig.yaml", hash="h-orig"
    )
    orig_rule = AlertAssignRule.objects.create(
        bk_biz_id=2,
        assign_group_id=orig_assign.id,
        user_groups=[ops_group.id],
        conditions=[],
        actions=[{"action_type": "notice", "is_enabled": True}],
        is_enabled=True,
    )

    # 1. 下游业务校验失败：Grafana 预检不得提前创建组织
    create_org_spy = mocker.spy(as_code_parse, "get_or_create_org")
    bad_assign_yaml = """
name: bad-assign
priority: 5
rules:
  - id: 8888
    user_groups:
      - ops
    conditions: []
    actions: []
    enabled: true
"""
    res1 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={
            "grafana/team/overview.json": json.dumps({"title": "Overview"}),
            "assign_group/bad.yaml": bad_assign_yaml,
        },
        incremental=False,
    )
    assert res1["result"] is False
    assert "bad.yaml" in res1["errors"]
    create_org_spy.assert_not_called()
    assert_grafana_db_clean()

    # 2. Grafana create_folder 抛异常：按路径汇总错误，未触碰 Monitor DB，且补偿删除新建的 bk_dataview 组织/角色/成员
    mocker.patch.object(as_code_parse.api.grafana, "create_folder", side_effect=RuntimeError("grafana folder timeout"))
    valid_assign_yaml = """
name: new-assign
priority: 5
rules:
  - user_groups:
      - ops
    conditions:
      - field: alert.metric
        method: eq
        value:
          - cpu
        condition: and
    actions: []
    enabled: true
"""
    res2 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={
            "assign_group/new_group.yaml": valid_assign_yaml,
            "grafana/team/overview.json": json.dumps({"title": "Overview"}),
        },
        incremental=False,
    )
    assert res2["result"] is False
    assert "grafana/team/overview.json" in res2["errors"]
    assert "grafana folder timeout" in res2["errors"]["grafana/team/overview.json"]
    assert list(AlertAssignGroup.objects.values_list("name", flat=True)) == ["orig-assign"]
    assert list(AlertAssignRule.objects.values_list("id", flat=True)) == [orig_rule.id]
    assert list(UserGroup.objects.values_list("name", flat=True)) == ["ops"]
    assert_grafana_db_clean()

    # 3. 多仪表盘部分成功/失败：第一个目录与仪表盘成功后第二个失败，必须补偿删除仪表盘、目录及新建 bk_dataview 组织
    mocker.patch.object(
        as_code_parse.api.grafana,
        "create_folder",
        return_value={"result": True, "data": {"id": 7, "uid": "f-team"}},
    )
    import_side_effects = [
        {"result": True, "data": {"uid": "d-first"}},
        {"result": False, "message": "second dashboard failed"},
    ]
    mocker.patch.object(as_code_parse.api.grafana, "import_dashboard", side_effect=import_side_effects)
    del_dash_spy = mocker.patch.object(
        as_code_parse.api.grafana, "delete_dashboard_by_uid", return_value={"result": True}
    )
    del_folder_spy = mocker.patch.object(as_code_parse.api.grafana, "delete_folder", return_value={"result": True})

    res3 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={
            "assign_group/new_group.yaml": valid_assign_yaml,
            "grafana/team/first.json": json.dumps({"title": "First", "uid": "d-first"}),
            "grafana/team/second.json": json.dumps({"title": "Second", "uid": "d-second"}),
        },
        incremental=False,
    )
    assert res3["result"] is False
    assert res3["errors"] == {"grafana/team/second.json": "second dashboard failed"}
    del_dash_spy.assert_called_once()
    assert del_dash_spy.call_args.kwargs["uid"] == "d-first"
    del_folder_spy.assert_called_once()
    assert del_folder_spy.call_args.kwargs["uid"] == "f-team"
    assert list(AlertAssignGroup.objects.values_list("name", flat=True)) == ["orig-assign"]
    assert_grafana_db_clean()

    # 4. Grafana 全部成功但随后 DB 事务保存分派组失败：DB 事务回滚，且同步触发 Grafana 与 bk_dataview 补偿清理
    del_dash_spy.reset_mock()
    del_folder_spy.reset_mock()
    mocker.patch.object(
        as_code_parse.api.grafana,
        "import_dashboard",
        return_value={"result": True, "data": {"uid": "d-only"}},
    )
    mocker.patch.object(BatchSaveAssignRulesSlz, "save", side_effect=ValidationError("db save race"))
    res4 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={
            "assign_group/new_group.yaml": valid_assign_yaml,
            "grafana/team/only.json": json.dumps({"title": "Only", "uid": "d-only"}),
        },
        incremental=False,
    )
    assert res4["result"] is False
    assert "new_group.yaml" in res4["errors"]
    del_dash_spy.assert_called_once()
    assert del_dash_spy.call_args.kwargs["uid"] == "d-only"
    del_folder_spy.assert_called_once()
    assert del_folder_spy.call_args.kwargs["uid"] == "f-team"
    assert list(AlertAssignGroup.objects.values_list("name", flat=True)) == ["orig-assign"]
    assert_grafana_db_clean()


def test_p1_uptimecheck_convert_and_mid_batch_failures_roll_back_entire_atomic_batch(
    authenticated, real_sqlite_db, mocker
):
    """P1-4 & 并发锁序: 真实拨测缺失 task_id 在只读转换预检即拦截；多组按主键升序加锁，中途失败整批 DB 原子回滚。"""
    from bkmonitor.models import UserGroup

    mocker.patch.object(as_code_resources, "send_frontend_report_event")
    mocker.patch("bkmonitor.as_code.parse_yaml.bk_biz_id_to_bk_tenant_id", return_value="tenant-a")
    mocker.patch.object(as_code_parse, "_load_cmdb_target_mappings", return_value=({}, {}, {}, {}))
    mocker.patch.object(as_code_parse, "get_user_group_strategies", return_value={})
    mocker.patch.object(as_code_parse, "get_user_group_assign_rules", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_strategy_dict", return_value={})
    mocker.patch.object(as_code_parse, "get_action_config_rules", return_value={})

    ops_group = UserGroup.objects.create(bk_biz_id=2, name="ops", app="as_code", path="ops.yaml", hash="h-ops")
    orig_assign = AlertAssignGroup.objects.create(
        bk_biz_id=2, name="orig-assign", priority=10, app="as_code", path="orig.yaml", hash="h-orig"
    )
    orig_rule = AlertAssignRule.objects.create(
        bk_biz_id=2,
        assign_group_id=orig_assign.id,
        user_groups=[ops_group.id],
        conditions=[],
        actions=[{"action_type": "notice", "is_enabled": True}],
        is_enabled=True,
    )

    valid_assign_yaml = """
name: new-assign-1
priority: 5
rules:
  - user_groups:
      - ops
    conditions:
      - field: alert.metric
        method: eq
        value:
          - cpu
        condition: and
    actions: []
    enabled: true
"""
    # 1. 合法 schema 的拨测策略缺少 task_id 维度，必须命中「监控维度请选择任务ID」（非 schema 假通过）
    bad_uptime_rule_yaml = """
name: uptime-missing-task-id
version: "1.0"
query:
  data_source: bk_monitor
  data_type: time_series
  query_configs:
    - metric: uptimecheck.http.response_code
      method: avg
      interval: 60
      group_by:
        - bk_cloud_id
detect:
  algorithm:
    fatal:
      - type: Threshold
        config: ">= 1"
  trigger: 1/5/2
notice:
  user_groups:
    - ops
"""
    res1 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={
            "assign_group/g1.yaml": valid_assign_yaml,
            "rule/uptime_bad.yaml": bad_uptime_rule_yaml,
        },
        incremental=True,
    )
    assert res1["result"] is False
    assert "uptime_bad.yaml" in res1["errors"]
    assert "监控维度请选择任务ID" in res1["errors"]["uptime_bad.yaml"]
    assert list(AlertAssignGroup.objects.values_list("name", flat=True)) == ["orig-assign"]
    assert list(AlertAssignRule.objects.values_list("id", flat=True)) == [orig_rule.id]

    # 2. 多组既有分派组以逆序提交时，必须按 assign_group_id 升序确定性加锁保存（防并发 AB-BA 死锁）
    second_existing = AlertAssignGroup.objects.create(
        bk_biz_id=2, name="second-assign", priority=20, app="as_code", path="second.yaml", hash="h-sec"
    )
    assert orig_assign.id < second_existing.id
    save_order = []
    real_save = BatchSaveAssignRulesSlz.save

    def record_save_order(validated_data):
        save_order.append(validated_data.get("assign_group_id"))
        return real_save(validated_data)

    mocker.patch.object(BatchSaveAssignRulesSlz, "save", side_effect=record_save_order)
    res_order = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={
            "assign_group/second.yaml": valid_assign_yaml.replace("new-assign-1", "second-assign-updated").replace(
                "priority: 5", "priority: 20"
            ),
            "assign_group/orig.yaml": valid_assign_yaml.replace("new-assign-1", "orig-assign-updated").replace(
                "priority: 5", "priority: 10"
            ),
        },
        incremental=True,
    )
    assert res_order["result"] is True
    assert save_order == [orig_assign.id, second_existing.id]

    # 3. 多组分派组中第一组已真实落库、第二组在保存期失败：真实 transaction.atomic 回滚第一组写入
    valid_assign_yaml_1 = valid_assign_yaml.replace("priority: 5", "priority: 30")
    valid_assign_yaml_2 = valid_assign_yaml.replace("new-assign-1", "new-assign-2").replace(
        "priority: 5", "priority: 31"
    )

    def fail_on_second_group(validated_data):
        if validated_data["name"] == "new-assign-2":
            raise ValidationError("concurrent stale rule on second group")
        return real_save(validated_data)

    mocker.patch.object(BatchSaveAssignRulesSlz, "save", side_effect=fail_on_second_group)
    res2 = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={
            "assign_group/g1.yaml": valid_assign_yaml_1,
            "assign_group/g2.yaml": valid_assign_yaml_2,
        },
        incremental=False,
    )
    assert res2["result"] is False
    assert "g2.yaml" in res2["errors"]
    assert sorted(AlertAssignGroup.objects.values_list("name", flat=True)) == [
        "orig-assign-updated",
        "second-assign-updated",
    ]


def test_p1_topo_agg_strategy_metadata_split_called_once_inside_atomic_transaction(
    authenticated, real_sqlite_db, mocker, settings
):
    """P1-2: 存在待写上游时，CMDB 拓扑聚合策略预检不得触发 metadata 写接口，正式写入事务内仅触发一次且 in_atomic_block=True。"""
    from django.db import connections, router

    from bkmonitor.models import StrategyModel, UserGroup
    from bkmonitor.strategy import convert as strategy_convert

    settings.IS_ALLOW_ALL_CMDB_LEVEL = True
    settings.IS_ACCESS_BK_DATA = False

    mocker.patch.object(as_code_resources, "send_frontend_report_event")
    mocker.patch("bkmonitor.as_code.parse_yaml.bk_biz_id_to_bk_tenant_id", return_value="tenant-a")
    mocker.patch.object(
        as_code_parse,
        "_load_cmdb_target_mappings",
        return_value=({"biz/set": {"bk_obj_id": "set", "bk_inst_id": 10}}, {}, {}, {}),
    )
    split_calls = []
    db_alias = router.db_for_write(StrategyModel)

    def spy_metric_split(**kwargs):
        split_calls.append({"kwargs": kwargs, "in_atomic_block": connections[db_alias].in_atomic_block})
        return {"table_id": "custom.my_table_cmdb_level"}

    mocker.patch.object(strategy_convert.api.metadata, "create_result_table_metric_split", side_effect=spy_metric_split)
    mocker.patch.object(as_code_parse.Strategy, "save", autospec=True, side_effect=lambda self: setattr(self, "id", 77))

    notice_yaml = """
version: "1.0"
name: ops-new
channels:
  - user
users:
  - alice
alert:
  "00:00--23:59":
    remind:
      notice_ways:
        - name: mail
    warning:
      notice_ways:
        - name: mail
    fatal:
      notice_ways:
        - name: mail
action:
  "00:00--23:59":
    execute:
      notice_ways:
        - name: mail
    execute_success:
      notice_ways:
        - name: mail
    execute_failed:
      notice_ways:
        - name: mail
"""
    topo_rule_yaml = """
name: topo-agg-rule
version: "1.0"
query:
  data_source: bk_monitor
  data_type: time_series
  query_configs:
    - metric: custom.my_table.cpu
      method: avg
      interval: 60
      group_by:
        - service_name
  target:
    type: topo
    nodes:
      - biz/set
detect:
  algorithm:
    fatal:
      - type: Threshold
        config: ">= 1"
  trigger: 1/5/2
notice:
  user_groups:
    - ops-new
"""
    bad_assign_yaml = """
name: bad-assign
priority: 5
rules:
  - id: 9999
    user_groups:
      - ops-new
    conditions: []
    actions: []
    enabled: true
"""
    # 1. 同批存在待写通知组 + 拓扑聚合策略 + 非法分派组：预检拦截，create_result_table_metric_split 零调用
    res_fail = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={
            "notice/ops_new.yaml": notice_yaml,
            "rule/topo.yaml": topo_rule_yaml,
            "assign_group/bad.yaml": bad_assign_yaml,
        },
        incremental=True,
    )
    assert res_fail["result"] is False
    assert "bad.yaml" in res_fail["errors"]
    assert split_calls == []
    assert UserGroup.objects.count() == 0

    # 2. 同批合法导入（含待写通知组 + 拓扑聚合策略）：create_result_table_metric_split 仅调用一次且在原子事务内
    res_ok = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={
            "notice/ops_new.yaml": notice_yaml,
            "rule/topo.yaml": topo_rule_yaml,
        },
        incremental=True,
    )
    assert res_ok["result"] is True
    assert len(split_calls) == 1
    assert split_calls[0]["in_atomic_block"] is True


def test_p1_recording_rule_post_commit_enqueue_failure_reported_without_mocking_import(
    authenticated, real_sqlite_db, mocker
):
    """P1-3: 不 mock import_recording_rules，真实走完事务提交后 on_commit 投递失败时必须回报「已保存、投递失败」。"""
    mocker.patch.object(as_code_resources, "send_frontend_report_event")
    mocker.patch.object(
        as_code_parse.recording_rule,
        "prepare_import",
        return_value=(
            SimpleNamespace(bk_tenant_id="tenant-a", space_type_id="bkcc", space_id="2"),
            [
                {
                    "key": "recording_rule/cpu.json.groups[0]",
                    "path": "cpu.json",
                    "declaration": {"name": "cpu"},
                    "rule": None,
                }
            ],
            {},
        ),
    )
    mocker.patch.object(
        as_code_parse.recording_rule,
        "save_declaration",
        return_value=(SimpleNamespace(pk=808), True),
    )
    mocker.patch.object(
        as_code_parse.recording_rule.api.metadata,
        "sync_as_code_recording_rules",
        side_effect=RuntimeError("broker unavailable"),
    )

    result = user_as_code.UserImportConfigResource().request(
        bk_biz_id=2,
        app="as_code",
        configs={"recording_rule/cpu.json": json.dumps({"groups": []})},
        incremental=True,
    )

    assert result["result"] is False
    assert "recording_rule" in result["errors"]
    assert "已保存" in result["errors"]["recording_rule"]
    assert "broker unavailable" in result["errors"]["recording_rule"]

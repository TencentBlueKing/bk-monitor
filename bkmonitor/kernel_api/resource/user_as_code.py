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

import json
import logging
import re
from typing import Any

from django.conf import settings
from iam.exceptions import AuthAPIError
from rest_framework.exceptions import PermissionDenied, ValidationError

from bk_dataview.models import Dashboard
from bk_dataview.permissions import GrafanaRole
from bkm_space.utils import bk_biz_id_to_space_uid, space_uid_to_bk_biz_id
from bkmonitor.iam import ActionEnum, Permission
from bkmonitor.iam.action import ActionMeta
from bkmonitor.utils.request import get_request
from bkmonitor.utils.tenant import is_biz_in_tenant
from core.errors.iam import PermissionDeniedError
from iam_engine.exceptions import ConfigError, ProviderError
from iam_engine.exceptions import PermissionDenied as IAMFrameworkPermissionDenied
from monitor_web.as_code.resources import ExportConfigResource, ImportConfigResource
from monitor_web.grafana.permissions import DashboardPermission
from monitor_web.grafana.utils import get_org_id

logger = logging.getLogger(__name__)

_STRICT_INT_RE = re.compile(r"^-?[0-9]+$")

SUPPORTED_IMPORT_PREFIXES = (
    "rule/",
    "duty/",
    "notice/",
    "action/",
    "grafana/",
    "assign_group/",
    "recording_rule/",
)


def _has_dependency_error_in_chain(exc: BaseException | None) -> bool:
    """检查异常链（__cause__ / __context__）中是否包含 IAM 后端依赖或配置故障。"""
    visited: set[int] = set()
    current = exc
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        if isinstance(current, ProviderError | ConfigError | AuthAPIError):
            return True
        current = current.__cause__ or current.__context__
    return False


def _is_permission_denied_error(exc: Exception) -> bool:
    """区分常规权限拒绝（DRF / 监控 IAM / IAM 框架拒绝）与被包装的 IAM 依赖故障。"""
    if _has_dependency_error_in_chain(exc):
        return False
    return isinstance(exc, PermissionDenied | PermissionDeniedError | IAMFrameworkPermissionDenied)


def _audit_user_as_code(
    action: str,
    decision: str,
    request: Any = None,
    *,
    level: int = logging.INFO,
    bk_biz_id: int | None = None,
    app: str | None = None,
    categories: list[str] | None = None,
    incremental: bool | None = None,
    error_type: str = "",
) -> None:
    """记录用户态 AsCode 结构化安全审计日志，不包含 Token 或配置正文。"""
    user = getattr(request, "user", None)
    fields: dict[str, Any] = {
        "action": action,
        "decision": decision,
        "username": getattr(user, "username", ""),
        "tenant_id": getattr(user, "tenant_id", ""),
        "bk_biz_id": str(bk_biz_id) if bk_biz_id is not None else "",
        "app": str(app)[:128] if app is not None else "",
        "categories": categories or [],
        "gateway_request_id": getattr(request, "META", {}).get("HTTP_X_BKAPI_REQUEST_ID", "")[:128],
    }
    if incremental is not None:
        fields["incremental"] = bool(incremental)
    if error_type:
        fields["error_type"] = error_type
    logger.log(level, "USER_ASCODE_AUDIT: %s", json.dumps(fields, ensure_ascii=True, sort_keys=True))


def _parse_strict_biz_id(value: Any) -> int:
    """严格解析业务 ID，拒绝 bool、浮点、非 ASCII 数字或非法字符串。"""
    if isinstance(value, bool):
        raise ValidationError({"bk_biz_id": "A valid integer is required."})
    if isinstance(value, int):
        if value == 0:
            raise ValidationError({"bk_biz_id": "bk_biz_id must not be 0."})
        return value
    if isinstance(value, str):
        text = value.strip()
        if _STRICT_INT_RE.fullmatch(text):
            try:
                parsed = int(text)
            except ValueError as exc:
                raise ValidationError({"bk_biz_id": "A valid integer is required."}) from exc
            if parsed == 0:
                raise ValidationError({"bk_biz_id": "bk_biz_id must not be 0."})
            return parsed
    raise ValidationError({"bk_biz_id": "A valid integer is required."})


def _resolve_and_validate_biz_id(request_data: dict[str, Any]) -> int:
    """严格解析并校验 bk_biz_id 与 space_uid 的一致性。"""
    raw_biz_id = request_data.get("bk_biz_id")
    raw_space_uid = request_data.get("space_uid")
    has_biz_id = raw_biz_id not in (None, "")
    has_space_uid = raw_space_uid not in (None, "")

    if not has_biz_id and not has_space_uid:
        raise ValidationError("bk_biz_id or space_uid must be provided")

    space_uid: str | None = None
    if has_space_uid:
        if not isinstance(raw_space_uid, str) or not raw_space_uid.strip():
            raise ValidationError({"space_uid": "space_uid is invalid"})
        space_uid = raw_space_uid.strip()

    if has_biz_id:
        bk_biz_id = _parse_strict_biz_id(raw_biz_id)
        canonical_uid = bk_biz_id_to_space_uid(bk_biz_id)
        if not canonical_uid:
            raise PermissionDenied("Target business has no resolvable space.")
        if space_uid is not None and space_uid != canonical_uid:
            raise ValidationError("bk_biz_id and space_uid do not match")
        return bk_biz_id

    try:
        bk_biz_id = space_uid_to_bk_biz_id(space_uid or "")
    except (ValueError, TypeError) as exc:
        raise ValidationError({"space_uid": "space_uid is invalid"}) from exc
    if not bk_biz_id:
        raise ValidationError({"space_uid": "space_uid is invalid"})
    if not bk_biz_id_to_space_uid(bk_biz_id):
        raise PermissionDenied("Target business has no resolvable space.")
    return int(bk_biz_id)


def _require_verified_gateway_user(request: Any, bk_biz_id: int) -> Any:
    """校验请求必须携带已验签的网关用户身份，且目标业务属于当前用户租户。"""
    user = getattr(request, "user", None)
    jwt_client = getattr(request, "jwt", None)
    claims = getattr(jwt_client, "user", {}) or {}
    if (
        not getattr(user, "is_authenticated", False)
        or not getattr(jwt_client, "is_valid", False)
        or claims.get("verified") is not True
        or claims.get("username") != getattr(user, "username", None)
        or not isinstance(getattr(user, "username", None), str)
        or not user.username
        or not isinstance(getattr(user, "tenant_id", None), str)
        or not user.tenant_id
    ):
        raise PermissionDenied("User AsCode API requires a verified gateway user and tenant.")

    if getattr(settings, "ENABLE_MULTI_TENANT_MODE", False):
        if request.META.get("HTTP_X_BK_TENANT_ID") != user.tenant_id:
            raise PermissionDenied("Request tenant does not match the authenticated user.")

    if not is_biz_in_tenant(bk_biz_id, user.tenant_id):
        raise PermissionDenied("Target business does not belong to the authenticated tenant.")

    return user


def _check_biz_actions(user: Any, bk_biz_id: int, actions: list[ActionMeta]) -> None:
    """以严格 AND 语义校验业务级 IAM 动作，显式关闭 skip_check。"""
    if not actions:
        return
    permission = Permission(user.username, bk_tenant_id=user.tenant_id)
    permission.skip_check = False
    seen: set[str] = set()
    for action in actions:
        if action.id in seen:
            continue
        seen.add(action.id)
        permission.is_allowed_by_biz(bk_biz_id, action.id, raise_exception=True)


def _check_dashboard_view_permission(user: Any, bk_biz_id: int, dashboard_uids: list[str] | None) -> list[str] | None:
    """校验用户对目标仪表盘（或全量仪表盘）的查看权限，兼容 V3 空间动作与 V4 实例授权。

    对于仅凭实例权限覆盖全量仪表盘的场景，返回鉴权瞬间已核准的 UID 快照列表，
    避免鉴权与导出查询之间新增的仪表盘被越权导出。
    """
    role = DashboardPermission.get_user_role(user.username, str(bk_biz_id), force_check=True)
    if role >= GrafanaRole.Viewer:
        return dashboard_uids

    org_id = get_org_id(bk_biz_id)
    if not org_id:
        permission = Permission(user.username, bk_tenant_id=user.tenant_id)
        permission.skip_check = False
        view_result = permission.filter_visible_resource_ids(
            ActionEnum.VIEW_SINGLE_DASHBOARD, "grafana_dashboard", ("0|",), bk_biz_id=bk_biz_id
        )
        if view_result.all_granted:
            return dashboard_uids
        raise PermissionDenied("Permission denied: missing dashboard view permission.")

    if dashboard_uids is not None:
        resource_ids = [f"{org_id}|{uid}" for uid in dashboard_uids]
        visible_role, dashboard_permissions = DashboardPermission.get_visible_dashboards(
            user.username,
            str(bk_biz_id),
            resource_ids=resource_ids,
            force_check=True,
            bk_tenant_id=user.tenant_id,
        )
        if visible_role >= GrafanaRole.Viewer:
            return dashboard_uids
        if set(dashboard_uids).issubset(dashboard_permissions):
            return dashboard_uids
        raise PermissionDenied("Permission denied: missing view permission for requested dashboards.")

    visible_role, dashboard_permissions = DashboardPermission.get_visible_dashboards(
        user.username,
        str(bk_biz_id),
        resource_ids=None,
        force_check=True,
        bk_tenant_id=user.tenant_id,
    )
    if visible_role >= GrafanaRole.Viewer:
        return None

    all_uids = set(Dashboard.objects.filter(org_id=org_id, is_folder=False).values_list("uid", flat=True))
    if all_uids and all_uids.issubset(dashboard_permissions):
        return sorted(all_uids)
    raise PermissionDenied("Permission denied: missing dashboard view permission.")


def get_dashboard_import_operator(user: Any, bk_biz_id: int) -> tuple[str, str]:
    """校验用户对目标业务的仪表盘管理权限，兼容 V3 空间动作与 V4 角色授权。"""
    role = DashboardPermission.get_user_role(user.username, str(bk_biz_id), force_check=True)
    if role >= GrafanaRole.Editor:
        return user.username, role.name

    permission = Permission(user.username, bk_tenant_id=user.tenant_id)
    permission.skip_check = False
    can_create = permission.is_allowed_by_biz(bk_biz_id, ActionEnum.NEW_DASHBOARD.id, raise_exception=True)
    if can_create:
        org_id = get_org_id(bk_biz_id)
        probe_id = f"{org_id or 0}|"
        edit_result = permission.filter_visible_resource_ids(
            ActionEnum.EDIT_SINGLE_DASHBOARD, "grafana_dashboard", (probe_id,), bk_biz_id=bk_biz_id
        )
        if edit_result.all_granted:
            return user.username, GrafanaRole.Editor.name

    raise PermissionDenied("Permission denied: missing dashboard manage permission.")


def can_import_dashboards(user: Any, bk_biz_id: int) -> bool:
    """权限探测和导入执行共用同一判定。依赖错误不能解释为缺权。"""
    try:
        get_dashboard_import_operator(user, bk_biz_id)
    except Exception as exc:
        if _is_permission_denied_error(exc):
            return False
        raise
    return True


def _validate_import_configs(configs: Any) -> None:
    """校验导入 configs 字典的键路径与值类型，阻断未识别目录误触发全量清理及非法值导致内部错误。"""
    if not isinstance(configs, dict):
        raise ValidationError({"configs": "configs must be a JSON object mapping file paths to string contents."})

    invalid_paths: list[str] = []
    non_string_value_paths: list[str] = []
    for path, content in configs.items():
        if not isinstance(path, str) or not path.strip():
            invalid_paths.append(repr(path))
            continue
        matched_prefix = next((prefix for prefix in SUPPORTED_IMPORT_PREFIXES if path.startswith(prefix)), None)
        if matched_prefix is None:
            invalid_paths.append(path)
            continue
        relative = path[len(matched_prefix) :]
        if not relative or relative.endswith("/") or ".." in relative.split("/"):
            invalid_paths.append(path)
            continue
        if not isinstance(content, str):
            non_string_value_paths.append(path)

    if invalid_paths:
        supported = ", ".join(SUPPORTED_IMPORT_PREFIXES)
        raise ValidationError(
            {
                "configs": (
                    f"Unsupported or invalid config path(s): {', '.join(invalid_paths)}. "
                    f"Supported prefixes: {supported}"
                )
            }
        )
    if non_string_value_paths:
        raise ValidationError(
            {"configs": (f"Config content must be a string for path(s): {', '.join(non_string_value_paths)}.")}
        )


def resolve_import_permission_requirements(
    configs: dict[str, Any], incremental: bool
) -> tuple[list[ActionMeta], bool, list[str]]:
    """按导入内容与导入模式推导需要校验的写权限（AND 语义）。"""
    actions: list[ActionMeta] = []
    categories: list[str] = []
    require_dashboard_manage = False

    def add_action(action: ActionMeta) -> None:
        if action not in actions:
            actions.append(action)

    def add_category(name: str) -> None:
        if name not in categories:
            categories.append(name)

    if not incremental:
        # 全量导入会清理当前 app 下未传入的策略、告警分派、处理套餐和告警组
        add_action(ActionEnum.MANAGE_RULE)
        add_action(ActionEnum.MANAGE_NOTIFY_TEAM)
        add_category("full_sync")

    for path in configs.keys():
        if not isinstance(path, str):
            continue
        if path.startswith("rule/"):
            add_action(ActionEnum.MANAGE_RULE)
            add_category("rule")
        elif path.startswith("action/"):
            add_action(ActionEnum.MANAGE_RULE)
            add_category("action")
        elif path.startswith("assign_group/"):
            add_action(ActionEnum.MANAGE_RULE)
            add_category("assign_group")
        elif path.startswith("notice/"):
            add_action(ActionEnum.MANAGE_NOTIFY_TEAM)
            add_category("notice")
        elif path.startswith("duty/"):
            add_action(ActionEnum.MANAGE_NOTIFY_TEAM)
            add_category("duty")
        elif path.startswith("recording_rule/"):
            add_action(ActionEnum.MANAGE_RECORDING_RULE)
            add_category("recording_rule")
        elif path.startswith("grafana/"):
            require_dashboard_manage = True
            add_category("grafana")

    if not actions and not require_dashboard_manage:
        add_action(ActionEnum.VIEW_BUSINESS)

    return actions, require_dashboard_manage, categories


def resolve_export_permission_requirements(
    validated_data: dict[str, Any],
) -> tuple[list[ActionMeta], bool, list[str]]:
    """按导出参数推导需要校验的读权限（AND 语义；空列表表示显式跳过该类别）。"""
    actions: list[ActionMeta] = []
    categories: list[str] = []

    def add_action(action: ActionMeta) -> None:
        if action not in actions:
            actions.append(action)

    if validated_data.get("rule_ids") != []:
        add_action(ActionEnum.VIEW_RULE)
        categories.append("rule")
    if validated_data.get("action_ids") != []:
        add_action(ActionEnum.VIEW_RULE)
        categories.append("action")
    if validated_data.get("assign_group_ids") != []:
        add_action(ActionEnum.VIEW_RULE)
        categories.append("assign_group")
    if validated_data.get("notice_group_ids") != []:
        add_action(ActionEnum.VIEW_NOTIFY_TEAM)
        categories.append("notice")
    if validated_data.get("recording_rule_ids") != []:
        add_action(ActionEnum.VIEW_RECORDING_RULE)
        categories.append("recording_rule")

    check_dashboard = validated_data.get("dashboard_uids") != []
    if check_dashboard:
        categories.append("grafana")

    if not actions and not check_dashboard:
        add_action(ActionEnum.VIEW_BUSINESS)

    return actions, check_dashboard, categories


class UserAsCodeAuthMixin:
    """用户态 AsCode 公共鉴权 Mixin：强制网关用户校验、空间一致性校验与业务权限隔离。"""

    audit_action_name = ""

    def _validate_identity_and_scope(self, request_data: dict[str, Any]) -> tuple[Any, Any, int]:
        request = get_request(peaceful=True)
        bk_biz_id = _resolve_and_validate_biz_id(request_data)
        user = _require_verified_gateway_user(request, bk_biz_id)
        request.biz_id = bk_biz_id
        request.skip_check = False
        return request, user, bk_biz_id


class UserImportConfigResource(UserAsCodeAuthMixin, ImportConfigResource):
    """用户态导入 AsCode 配置（支持个人 access_token，按涉及配置类型执行严格 AND 鉴权）。"""

    audit_action_name = "import_config"

    def validate_request_data(self, request_data):
        if not isinstance(request_data, dict):
            raise ValidationError("Request payload must be a JSON object.")
        request = get_request(peaceful=True)
        bk_biz_id: int | None = None
        categories: list[str] = []
        app: str | None = None
        incremental: bool | None = None
        try:
            request, user, bk_biz_id = self._validate_identity_and_scope(request_data)
            if "configs" in request_data:
                _validate_import_configs(request_data["configs"])
            validated = super().validate_request_data(request_data)
            _validate_import_configs(validated["configs"])
            app = validated.get("app")
            incremental = bool(validated.get("incremental", False))
            actions, require_dashboard_manage, categories = resolve_import_permission_requirements(
                validated["configs"], incremental
            )
            _check_biz_actions(user, bk_biz_id, actions)
            if require_dashboard_manage:
                validated["dashboard_operator"] = get_dashboard_import_operator(user, bk_biz_id)
            _audit_user_as_code(
                self.audit_action_name,
                "allowed",
                request,
                bk_biz_id=bk_biz_id,
                app=app,
                categories=categories,
                incremental=incremental,
            )
            return validated
        except Exception as exc:
            _audit_user_as_code(
                self.audit_action_name,
                "denied" if _is_permission_denied_error(exc) else "failed",
                request,
                level=logging.WARNING,
                bk_biz_id=bk_biz_id,
                app=app,
                categories=categories,
                incremental=incremental,
                error_type=type(exc).__name__,
            )
            raise


class UserExportConfigResource(UserAsCodeAuthMixin, ExportConfigResource):
    """用户态导出 AsCode 配置（支持个人 access_token，按导出配置类型执行严格 AND 鉴权）。"""

    audit_action_name = "export_config"

    def validate_request_data(self, request_data):
        if not isinstance(request_data, dict):
            raise ValidationError("Request payload must be a JSON object.")
        request = get_request(peaceful=True)
        bk_biz_id: int | None = None
        categories: list[str] = []
        app: str | None = None
        try:
            request, user, bk_biz_id = self._validate_identity_and_scope(request_data)
            validated = super().validate_request_data(request_data)
            app = validated.get("app")
            actions, check_dashboard, categories = resolve_export_permission_requirements(validated)
            _check_biz_actions(user, bk_biz_id, actions)
            if check_dashboard:
                validated["dashboard_uids"] = _check_dashboard_view_permission(
                    user, bk_biz_id, validated.get("dashboard_uids")
                )
            _audit_user_as_code(
                self.audit_action_name,
                "allowed",
                request,
                bk_biz_id=bk_biz_id,
                app=app,
                categories=categories,
            )
            return validated
        except Exception as exc:
            _audit_user_as_code(
                self.audit_action_name,
                "denied" if _is_permission_denied_error(exc) else "failed",
                request,
                level=logging.WARNING,
                bk_biz_id=bk_biz_id,
                app=app,
                categories=categories,
                error_type=type(exc).__name__,
            )
            raise

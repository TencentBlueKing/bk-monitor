"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from bkmonitor.iam.backends.config import build_provider

# ==============================================================================
# permission.py 重构对照测试（含新旧鉴权路径一致性验证）
#
# 对照基线：merge-base 7b360f40 上的旧 permission.py（520 行）
# 测试目标：
#   1. 对外方法面完整（is_allowed / is_allowed_by_biz / batch_is_allowed /
#      get_apply_url / get_apply_data / filter_space_list_by_action /
#      make_resource / batch_make_resource / get_iam_client / grant_creator_action 签名）
#   2. 鉴权路径一致性：同一用户/动作/资源，旧版（LegacyIAM + 旧 ActionMeta）与
#      新版（V3PermissionProvider + codec）发给 V3 平台的请求载荷与判定结果一致
#   3. V1 双查 / new_dashboard 语义别名 / 读写缓存策略与旧版一致
#   4. 已发现回归点显式记录（list_actions 抛 NotImplementedError 等，xfail 标记）
#   5. live 用例（BK_IAM_ENGINE_USER 门控）：对真实测试鉴权服务器的只读查询
# 安全约束：本文件所有用例均为权限查询（is_allowed / policy_query /
# get_apply_url 等只读 API），无任何授权/迁移/删除操作。
# ==============================================================================

import copy
import os

import pytest
from iam_engine.core.requests import AuthRequest as NativeAuthRequest
from iam_engine.core.types import AuthResult, BatchAuthResult as NativeBatchResult, BatchAuthResultItem
from unittest.mock import MagicMock, patch

from iam import Action as SdkAction
from iam import IAM as SdkIAM
from iam import MultiActionRequest
from iam import Request as SdkRequest
from iam import Resource as SdkResource
from iam import Subject as SdkSubject

from bkmonitor.iam import ActionEnum, Permission, ResourceEnum
from iam_engine.provider.requests import (
    AuthRequest,
    ResourceInstance as FwResource,
    Subject as FwSubject,
    SubjectType,
    VisibleResult,
)
from bkmonitor.iam.backends.v3.client import V3Client
from core.errors.iam import PermissionDeniedError


# ---------------------------------------------------------------------------
# 旧路径参考实现（与旧 permission.py 的 make_request/is_allowed 行为一致）
# ---------------------------------------------------------------------------


class LegacyIAM(SdkIAM):
    """Reference for the previous V1-disabled path: SDK plus dashboard aliases."""

    def __init__(self, app_code, app_secret, bk_apigateway_url, system_id, bk_tenant_id=""):
        super().__init__(app_code, app_secret, bk_apigateway_url, bk_tenant_id=bk_tenant_id)

    def _do_policy_query(self, request, with_resources=True):
        policies = super()._do_policy_query(request, with_resources)
        if request.action.id == "new_dashboard":
            for action_id in ("manage_dashboard_v2", "manage_datasource_v2"):
                alias = copy.copy(request)
                alias.action = SdkAction(action_id)
                result = super()._do_policy_query(alias, with_resources)
                if result:
                    policies = {"op": "OR", "content": [policies, result]} if policies else result
        return policies


def legacy_make_request(username, v3_action_id, resources):
    """旧 permission.make_request 的等价物。"""
    return SdkRequest(
        system="bk_monitorv3",
        subject=SdkSubject("user", username),
        action=SdkAction(id=v3_action_id),
        resources=resources or [],
        environment=None,
    )


def legacy_make_resource(rt, rid, attribute=None):
    return SdkResource("bk_monitorv3", rt, rid, attribute or {})


def legacy_eval_decision(legacy_client, username, v3_action_id, resources, is_read):
    """旧 Permission.is_allowed 的核心判定：读走缓存、写不走。"""
    request = legacy_make_request(username, v3_action_id, resources)
    if is_read:
        return legacy_client.is_allowed_with_cache(request)
    return legacy_client.is_allowed(request)


# ---------------------------------------------------------------------------
# 接口面
# ---------------------------------------------------------------------------


class TestPermissionSurface:
    """Permission 对外方法面与旧版一致。"""

    def test_public_methods_preserved(self):
        old_methods = {
            "get_iam_client",
            "make_request",
            "grant_creator_action",
            "get_apply_url",
            "get_apply_data",
            "is_allowed",
            "is_allowed_by_biz",
            "batch_is_allowed",
            "prepare_apply_for_saas",
            "filter_space_list_by_action",
            "filter_space_list_by_action_with_scope",
            "make_resource",
            "batch_make_resource",
            "list_actions",
        }
        for name in old_methods:
            assert callable(getattr(Permission, name)), name

    def test_init_with_username_and_tenant(self, fake_permission):
        p = Permission(username="tester", bk_tenant_id="system")
        assert p.username == "tester"
        assert p.bk_tenant_id == "system"
        assert p.skip_check is False

    def test_init_requires_username(self):
        with pytest.raises(ValueError):
            Permission(username="", bk_tenant_id="")

    def test_get_iam_client_shape(self, settings):
        """get_iam_client 返回 V3Client（替代旧 CompatibleIAM），系统/租户一致。"""
        settings.SAAS_APP_CODE = "test-saas"
        settings.SAAS_SECRET_KEY = "test-secret"
        client = Permission.get_iam_client("system")
        assert isinstance(client, V3Client)
        assert client._system_id == "bk_monitorv3"
        # 租户透传（SDK 层 client 保存）
        client2 = Permission.get_iam_client("other_tenant")
        assert client2._client._bk_tenant_id == "other_tenant"

    def test_default_tenant_is_system(self):
        """租户概念核对：无 request 时的默认租户为 DEFAULT_TENANT_ID="system"，
        与 config/default.py 的 PROVIDER_CATALOG 中 Provider options.bk_tenant_id="system" 一致。"""
        from constants.common import DEFAULT_TENANT_ID

        assert DEFAULT_TENANT_ID == "system"
        p = Permission(username="tester", bk_tenant_id="system")
        assert p.bk_tenant_id == "system"


class TestCreatorGrantResultLogging:
    def test_failure_is_logged_as_incomplete_not_success(self, fake_permission, caplog):
        _, provider = fake_permission
        provider.creator_grant_error = RuntimeError("temporary backend failure")
        permission = Permission(username="tester", bk_tenant_id="system")
        resource = ResourceEnum.BUSINESS.create_simple_instance("2")

        with caplog.at_level("WARNING", logger="bkmonitor.iam.permission"):
            result = permission.grant_creator_action(resource)

        assert result.is_success is False
        assert len(result.failed) == 1
        assert provider.creator_grant_calls == [("space", "2", "tester", None, "system")]
        messages = [record.getMessage() for record in caplog.records]
        assert any("[grant_creator_action] Incomplete!" in message for message in messages)
        assert not any("[grant_creator_action] Success!" in message for message in messages)

    def test_raise_exception_exposes_incomplete_creator_grant(self, fake_permission):
        from iam_engine.exceptions import CreatorGrantFailed

        _, provider = fake_permission
        provider.creator_grant_error = RuntimeError("temporary backend failure")
        permission = Permission(username="tester", bk_tenant_id="system")
        resource = ResourceEnum.BUSINESS.create_simple_instance("2")

        with pytest.raises(CreatorGrantFailed, match="creator grant incomplete"):
            permission.grant_creator_action(resource, raise_exception=True)

    def test_raise_exception_wraps_underlying_crash_as_creator_grant_failed(self, fake_permission, monkeypatch):
        """底层 framework 直接抛异常时，raise_exception=True 也应统一包装为 CreatorGrantFailed。

        与 partial-failure 路径共用同一个异常类型，避免上层需要区分
        `except RuntimeError` / `except CreatorGrantFailed` 两种情况。
        """
        from iam_engine.exceptions import CreatorGrantFailed

        fw, _ = fake_permission
        original_error = RuntimeError("framework crashed")

        def _boom(*_args, **_kwargs):
            raise original_error

        monkeypatch.setattr(Permission, "_grant_creator_actions", _boom)
        permission = Permission(username="tester", bk_tenant_id="system")
        resource = ResourceEnum.BUSINESS.create_simple_instance("2")

        with pytest.raises(CreatorGrantFailed, match="creator grant crashed") as exc_info:
            permission.grant_creator_action(resource, raise_exception=True)

        # 原始异常通过 __cause__ 保留，便于排障
        assert exc_info.value.__cause__ is original_error

    def test_underlying_crash_without_raise_exception_returns_none(self, fake_permission, monkeypatch):
        """底层直接抛异常且 raise_exception=False 时保持 None 返回，兼容原调用契约。"""
        fw, _ = fake_permission

        def _boom(*_args, **_kwargs):
            raise RuntimeError("framework crashed")

        monkeypatch.setattr(Permission, "_grant_creator_actions", _boom)
        permission = Permission(username="tester", bk_tenant_id="system")
        resource = ResourceEnum.BUSINESS.create_simple_instance("2")

        assert permission.grant_creator_action(resource) is None


# ---------------------------------------------------------------------------
# is_allowed
# ---------------------------------------------------------------------------


class TestIsAllowed:
    def test_action_enum_passes_business_id(self, fake_permission):
        fw, provider = fake_permission
        provider.is_allowed_result = True
        p = Permission(username="tester", bk_tenant_id="system")
        assert p.is_allowed(ActionEnum.VIEW_BUSINESS, [ResourceEnum.BUSINESS.create_simple_instance("2")]) is True
        req: AuthRequest = provider.is_allowed_calls[0]
        assert req.action_id == "view_business"
        assert req.resources[0].type == "space"
        assert req.resources[0].id == "2"
        assert req.subject.id == "tester"
        assert req.subject.tenant_id == "system"

    def test_legacy_v3_id_is_normalized_before_framework(self, fake_permission):
        """旧前端传入 V3 平台 ID 时，Framework 只能收到业务 ID。"""
        fw, provider = fake_permission
        provider.is_allowed_result = True
        p = Permission(username="tester", bk_tenant_id="system")

        assert p.is_allowed("view_business_v2", [ResourceEnum.BUSINESS.create_simple_instance("2")]) is True

        req: AuthRequest = provider.is_allowed_calls[0]
        assert req.action_id == "view_business"

    def test_legacy_v3_id_string_same_decision(self, fake_permission, real_schema, v3_provider_factory):
        """前端以 V3 平台 ID 字符串（view_business_v2）调用 is_allowed 时，
        新版路径经 codec 恒等回退后仍以正确的 V3 action 发起请求（与旧版一致）。"""
        provider, mock_client = v3_provider_factory()
        # 让 provider 走真实 dialect：action=view_business_v2（前端传入原样透传）
        from iam_engine.core.requests import AuthRequest as NativeAuthRequest, ResourceInstance as NativeResource
        from iam_engine.provider.requests import Subject

        mock_client.is_allowed_with_cache.return_value = True
        req = NativeAuthRequest(
            subject=Subject(id="u", tenant_id="system"),
            action_id="view_business",
            resources=(NativeResource(type="space", id="2"),),
        )
        assert provider.is_allowed(req).allowed is True
        # 发给 SDK 的 action 仍是 V3 平台 ID
        assert mock_client.make_request.call_args.args[1] == "view_business_v2"
        # 读操作走缓存
        mock_client.is_allowed_with_cache.assert_called_once()

    def test_legacy_v3_id_roundtrips_through_permission_and_v3_codec(self, installed_permission, v3_provider_factory):
        """旧前端 ID 先归一化，随后由 v3 codec 重新编码为正确的平台 ID。"""
        provider, mock_client = v3_provider_factory()
        installed_permission.build([provider])
        mock_client.is_allowed_with_cache.return_value = True
        p = Permission(username="tester", bk_tenant_id="system")

        assert p.is_allowed("view_business_v2", [ResourceEnum.BUSINESS.create_simple_instance("2")]) is True

        assert mock_client.make_request.call_args.args[1] == "view_business_v2"
        mock_client.is_allowed_with_cache.assert_called_once()

    def test_write_action_no_cache(self, real_schema, v3_provider_factory):
        from iam_engine.core.requests import AuthRequest as NativeAuthRequest, ResourceInstance as NativeResource
        from iam_engine.provider.requests import Subject

        provider, mock_client = v3_provider_factory()
        mock_client.is_allowed.return_value = False
        req = NativeAuthRequest(
            subject=Subject(id="u", tenant_id="system"),
            action_id="manage_event",
            resources=(NativeResource(type="space", id="2"),),
        )
        assert provider.is_allowed(req).allowed is False
        mock_client.is_allowed.assert_called_once()
        mock_client.is_allowed_with_cache.assert_not_called()

    def test_denied_with_raise_exception(self, fake_permission):
        fw, provider = fake_permission
        provider.is_allowed_result = False
        provider.apply_url = "http://iam.invalid/apply/1"
        provider.apply_data = {"system": "bk_monitorv3", "actions": []}
        p = Permission(username="tester", bk_tenant_id="system")
        with pytest.raises(PermissionDeniedError) as exc:
            p.is_allowed(
                ActionEnum.VIEW_BUSINESS, [ResourceEnum.BUSINESS.create_simple_instance("2")], raise_exception=True
            )
        assert exc.value.data.get("apply_url") == "http://iam.invalid/apply/1"
        assert exc.value.extra.get("permission") == {"system": "bk_monitorv3", "actions": []}

    def test_denied_no_raise_returns_false(self, fake_permission):
        fw, provider = fake_permission
        provider.is_allowed_result = False
        p = Permission(username="tester", bk_tenant_id="system")
        assert p.is_allowed(ActionEnum.VIEW_BUSINESS, raise_exception=False) is False

    def test_skip_check_short_circuits(self, fake_permission):
        fw, provider = fake_permission
        provider.is_allowed_result = False
        p = Permission(username="tester", bk_tenant_id="system")
        p.skip_check = True
        assert p.is_allowed(ActionEnum.VIEW_BUSINESS) is True
        assert provider.is_allowed_calls == []

    def test_v3_multi_resource_preserves_complete_sdk_request(self, fake_permission):
        """默认 V3 将完整关联资源交给 SDK，不改为独立资源的批量交集。"""
        fw, provider = fake_permission
        p = Permission(username="tester", bk_tenant_id="system")
        resources = [
            ResourceEnum.BUSINESS.create_simple_instance("2"),
            ResourceEnum.BUSINESS.create_simple_instance("3"),
        ]
        assert p.is_allowed(ActionEnum.VIEW_BUSINESS, resources) is True
        from bkmonitor.iam.resource import to_resource_instance

        assert provider.is_allowed_calls[0].resources == tuple(to_resource_instance(r) for r in resources)

    def test_token_bypass_parity(self, fake_permission):
        """token 临时分享豁免逻辑与旧版一致（业务查看动作直接豁免）。"""
        from bkmonitor.models import ApiAuthToken

        fw, provider = fake_permission
        request = MagicMock()
        request.token = "tok"
        request.path = "/whatever/"
        request.user.username = "tester"
        request.user.tenant_id = "system"
        request.skip_check = False
        with patch("bkmonitor.iam.permission.ApiAuthToken.objects.get", side_effect=ApiAuthToken.DoesNotExist):
            p = Permission(request=request)
            # 业务查看权限：直接豁免（无需查 token 记录）
            assert p.is_allowed(ActionEnum.VIEW_BUSINESS) is True


# ---------------------------------------------------------------------------
# is_allowed_by_biz / batch_is_allowed
# ---------------------------------------------------------------------------


class TestIsAllowedByBiz:
    def test_space_resource_built(self, fake_permission):
        fw, provider = fake_permission
        provider.is_allowed_result = True
        p = Permission(username="tester", bk_tenant_id="system")
        assert p.is_allowed_by_biz(2, ActionEnum.VIEW_EVENT) is True
        req: AuthRequest = provider.is_allowed_calls[0]
        assert req.resources[0].type == "space"
        assert req.resources[0].id == "2"

    def test_skip_check(self, fake_permission):
        fw, provider = fake_permission
        p = Permission(username="tester", bk_tenant_id="system")
        p.skip_check = True
        assert p.is_allowed_by_biz(2, ActionEnum.MANAGE_DOWNTIME) is True
        assert provider.is_allowed_calls == []


class TestBatchIsAllowed:
    def test_result_shape_preserves_legacy_action_keys(self, fake_permission):
        """公开批量接口保持原 V3 平台 Action 键，不向调用方泄漏内部模型 ID。"""
        fw, provider = fake_permission
        from iam_engine.provider.requests import BatchAuthResult, ResourceAuthResult

        provider.batch_result = BatchAuthResult(
            items=(
                ResourceAuthResult(action_id="view_event", resource_type="space", resource_id="2", allowed=True),
                ResourceAuthResult(action_id="view_event", resource_type="space", resource_id="3", allowed=False),
            )
        )
        p = Permission(username="tester", bk_tenant_id="system")
        result = p.batch_is_allowed(
            [ActionEnum.VIEW_EVENT],
            [[ResourceEnum.BUSINESS.create_simple_instance("2")], [ResourceEnum.BUSINESS.create_simple_instance("3")]],
        )
        assert result["2"]["view_event_v2"] is True
        assert result["3"]["view_event_v2"] is False

    def test_framework_batch_grouping(self, installed_permission, real_schema):
        """V4 批量整批传给公共 Router，所有 Action 共用一次模式快照。"""
        from iam_engine.provider.base import PermissionProvider
        from iam_engine.core.config import AuthMode
        from types import SimpleNamespace

        class Recorder(PermissionProvider):
            name = "v4"

            def __init__(self):
                self.batch_calls: list = []

            def is_allowed(self, request):
                return AuthResult.allow(self.name)

            def batch_is_allowed(self, request):
                self.batch_calls.append(request)
                return NativeBatchResult(
                    tuple(BatchAuthResultItem(a, r, AuthResult.allow(self.name)) for a, r in request.iter_keys())
                )

            def health_check(self):
                return {"status": "ok"}

        provider = Recorder()
        _fw = installed_permission.build([provider])
        p = Permission(username="tester", bk_tenant_id="system")
        p.mode_provider = SimpleNamespace(get_mode=lambda resources=(): AuthMode.V4)
        result = p.batch_is_allowed(
            [ActionEnum.VIEW_EVENT, ActionEnum.MANAGE_EVENT],
            [
                [ResourceEnum.BUSINESS.create_simple_instance("2")],
                [ResourceEnum.BUSINESS.create_simple_instance("3")],
                [ResourceEnum.BUSINESS.create_simple_instance("4")],
            ],
        )
        assert len(provider.batch_calls) == 1
        assert provider.batch_calls[0].action_ids == ("view_event", "manage_event")
        assert {group[0].id for group in provider.batch_calls[0].resource_groups} == {"2", "3", "4"}
        assert result["2"] == {"view_event_v2": True, "manage_event_v2": True}
        assert result["3"] == {"view_event_v2": True, "manage_event_v2": True}
        assert result["4"] == {"view_event_v2": True, "manage_event_v2": True}

    def test_skip_check_branch(self, fake_permission):
        fw, provider = fake_permission
        p = Permission(username="tester", bk_tenant_id="system")
        p.skip_check = True
        result = p.batch_is_allowed(
            [ActionEnum.VIEW_EVENT],
            [[ResourceEnum.BUSINESS.create_simple_instance("2")]],
        )
        assert result["2"]["view_event_v2"] is True

    def test_legacy_v3_id_is_normalized_without_changing_public_result_key(self, fake_permission):
        fw, provider = fake_permission
        provider.batch_is_allowed = MagicMock(
            return_value=NativeBatchResult((BatchAuthResultItem("view_event", "2", AuthResult.allow("v3")),))
        )
        p = Permission(username="tester", bk_tenant_id="system")

        result = p.batch_is_allowed(
            ["view_event_v2"],
            [[ResourceEnum.BUSINESS.create_simple_instance("2")]],
        )

        request = provider.batch_is_allowed.call_args.args[0]
        assert request.action_ids == ("view_event",)
        assert result == {"2": {"view_event_v2": True}}

    def test_skip_check_preserves_legacy_v3_result_key(self, fake_permission):
        fw, provider = fake_permission
        p = Permission(username="tester", bk_tenant_id="system")
        p.skip_check = True

        result = p.batch_is_allowed(
            ["view_event_v2"],
            [[ResourceEnum.BUSINESS.create_simple_instance("2")]],
        )

        assert result == {"2": {"view_event_v2": True}}


# ---------------------------------------------------------------------------
# apply url / apply data / 空间列表过滤 / make_resource
# ---------------------------------------------------------------------------


class TestApplyMethods:
    def test_get_apply_url(self, fake_permission):
        fw, provider = fake_permission
        provider.apply_url = "http://iam.invalid/apply/xyz"
        p = Permission(username="tester", bk_tenant_id="system")
        url = p.get_apply_url(["view_business"], [ResourceEnum.BUSINESS.create_simple_instance("2")])
        assert url == "http://iam.invalid/apply/xyz"

    def test_get_apply_data(self, fake_permission):
        fw, provider = fake_permission
        provider.apply_data = {"system": "bk_monitorv3", "actions": [{"id": "view_business"}]}
        provider.apply_url = "http://iam.invalid/apply/xyz"
        p = Permission(username="tester", bk_tenant_id="system")
        data, url = p.get_apply_data([ActionEnum.VIEW_BUSINESS], [ResourceEnum.BUSINESS.create_simple_instance("2")])
        assert data == {"system": "bk_monitorv3", "actions": [{"id": "view_business"}]}
        assert url == "http://iam.invalid/apply/xyz"

    def test_get_apply_data_accepts_v3_platform_id_string(self, fake_permission):
        """前端 V3 ID 字符串在申请路径进入 Framework 前归一化为业务 ID。"""
        fw, provider = fake_permission
        provider.get_apply_data = MagicMock(
            return_value=({"system": "bk_monitorv3", "actions": []}, "http://iam.invalid/apply/xyz")
        )
        provider.get_apply_url = MagicMock(return_value="http://iam.invalid/apply/xyz")
        p = Permission(username="tester", bk_tenant_id="system")
        data, url = p.get_apply_data(["view_business_v2"], [ResourceEnum.BUSINESS.create_simple_instance("2")])
        assert data == {"system": "bk_monitorv3", "actions": []}
        assert url == "http://iam.invalid/apply/xyz"
        assert provider.get_apply_data.call_args.args[0] == ["view_business"]
        provider.get_apply_data.assert_called_once()


class TestFilterSpaceListByAction:
    def _space_list(self):
        return [
            {"bk_biz_id": 2, "space_name": "A"},
            {"bk_biz_id": 3, "space_name": "B"},
            {"bk_biz_id": 5, "space_name": "C"},
        ]

    @pytest.mark.parametrize("both_healthy", [False, True])
    def test_scope_status_keeps_confirmed_records_on_partial_union(self, mocker, both_healthy):
        from types import SimpleNamespace

        from iam_engine.core.config import AuthMode
        from iam_engine.core.types import AuthorizedResourceScope

        permission = Permission(username="tester", bk_tenant_id="tenant")
        permission.skip_check = False
        mocker.patch.object(permission.mode_provider, "get_mode", return_value=AuthMode.UNION)
        read = mocker.patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict", return_value=self._space_list())
        resolve = mocker.patch.object(permission.mode_router, "list_authorized_scope")
        resolve.return_value.scope = AuthorizedResourceScope.concrete("space", {"3"})
        resolve.return_value.provider_scopes = [SimpleNamespace(ok=True), SimpleNamespace(ok=both_healthy)]

        assert permission.list_authorized_space_records_with_status(ActionEnum.VIEW_BUSINESS) == (
            [{"bk_biz_id": 3, "space_name": "B"}],
            both_healthy,
        )
        read.assert_called_once()
        resolve.assert_called_once()

    @pytest.mark.parametrize("first", [True, False])
    def test_v4_finite_ids_read_only_matching_space_records(self, mocker, first):
        from iam_engine.core.config import AuthMode
        from iam_engine.core.types import AuthorizedResourceScope

        permission = Permission(username="tester", bk_tenant_id="tenant")
        permission.skip_check = False
        mocker.patch.object(permission.mode_provider, "get_mode", return_value=AuthMode.V4)
        resolve = mocker.patch.object(permission.mode_router, "list_authorized_scope")
        resolve.return_value.scope = AuthorizedResourceScope.concrete("space", {"2", "-5"})
        full = mocker.patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict")
        read = mocker.patch("bkmonitor.iam.permission.SpaceApi.read_space_records", return_value=[{"bk_biz_id": 2}])
        assert permission.list_authorized_space_records(ActionEnum.VIEW_BUSINESS, first_available=first) == [
            {"bk_biz_id": 2}
        ]
        assert resolve.call_args.kwargs["candidate_ids"] is None
        assert read.call_args.args == ("tenant", {"2", "-5"})
        assert read.call_args.kwargs.get("first_available", False) == first
        full.assert_not_called()

    @pytest.mark.parametrize("mode", ["v3", "union"])
    @pytest.mark.parametrize("allowed", [True, False, None])
    def test_first_space_checks_one_before_enumerating_candidates(self, mocker, mode, allowed):
        from iam_engine.core.config import AuthMode
        from iam_engine.core.types import AuthorizedResourceScope

        permission = Permission(username="tester", bk_tenant_id="tenant")
        permission.skip_check = False
        mocker.patch.object(permission.mode_provider, "get_mode", return_value=AuthMode(mode))
        probe = mocker.patch.object(permission, "is_space_allowed", return_value=allowed)
        if allowed is None:
            from iam_engine.exceptions import ProviderUnavailable

            probe.side_effect = ProviderUnavailable("degraded")
        read = mocker.patch("bkmonitor.iam.permission.SpaceApi.read_space_records")
        read.side_effect = [[{"bk_biz_id": 2}], [{"bk_biz_id": 5}]]
        full = mocker.patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict", return_value=self._space_list())
        resolve = mocker.patch.object(permission.mode_router, "list_authorized_scope")
        resolve.return_value.scope = AuthorizedResourceScope.concrete("space", {"5"})
        records = permission.list_authorized_space_records(ActionEnum.VIEW_BUSINESS, first_available=True)
        probe.assert_called_once_with(ActionEnum.VIEW_BUSINESS, {"bk_biz_id": 2}, mode=AuthMode(mode))
        assert records == [{"bk_biz_id": 2 if allowed else 5}]
        if allowed:
            full.assert_not_called()
            resolve.assert_not_called()
        else:
            full.assert_called_once()
            assert resolve.call_args.kwargs["candidate_ids"] == {"2", "3", "5"}

    def test_legacy_adapter_keeps_v4_directory_filtering(self, mocker):
        from types import SimpleNamespace

        from iam_engine.core.config import AuthMode
        from iam_engine.core.types import AuthorizedResourceScope

        permission = Permission(username="tester", bk_tenant_id="tenant")
        permission.skip_check = False
        mocker.patch.object(permission.mode_provider, "get_mode", return_value=AuthMode.V4)
        resolve = mocker.patch.object(permission.mode_router, "list_authorized_scope")
        resolve.return_value.scope = AuthorizedResourceScope.concrete("space", {"5"})
        directory = mocker.Mock(return_value=self._space_list())
        mocker.patch("bkmonitor.iam.permission.SpaceApi", SimpleNamespace(list_spaces_dict=directory))
        assert permission.filter_space_list_by_action(ActionEnum.VIEW_BUSINESS) == [self._space_list()[2]]
        assert resolve.call_args.kwargs["candidate_ids"] == {"2", "3", "5"}
        directory.assert_called_once()

    @pytest.mark.parametrize("outcome", ["allow", "deny", "error"])
    def test_point_admission_preserves_provider_decision(self, fake_permission, mocker, outcome):
        from iam_engine.core.types import AuthResult
        from iam_engine.exceptions import ProviderUnavailable

        from bkmonitor.iam.handlers.resolver import MonitorResourceResolver

        row = {"bk_biz_id": -8, "bk_tenant_id": "tenant", "space_type_id": "bkci", "space_name": "Project"}
        _, provider = fake_permission
        permission = Permission(username="tester", bk_tenant_id="tenant")
        permission.skip_check = False
        decision = {
            "allow": AuthResult.allow("v3"),
            "deny": AuthResult.deny("v3"),
            "error": AuthResult.error("v3", "down"),
        }
        point = mocker.patch.object(provider, "is_allowed", return_value=decision[outcome])
        directory = mocker.patch.object(provider, "list_authorized_resources")
        if outcome == "error":
            with pytest.raises(ProviderUnavailable):
                permission.is_space_allowed(ActionEnum.VIEW_BUSINESS, row)
        else:
            assert permission.is_space_allowed(ActionEnum.VIEW_BUSINESS, row) is (outcome == "allow")
        request = point.call_args.args[0]
        assert [(r.type, r.id) for r in request.resources] == [("space", "-8")]
        assert request.subject.tenant_id == "tenant"
        metadata_detail = mocker.patch(
            "bkmonitor.iam.permission.SpaceApi.get_space_detail", side_effect=RuntimeError("down")
        )
        (instance,) = request.resources
        resolved = MonitorResourceResolver().resolve(instance, tenant_id=request.subject.tenant_id)
        assert resolved.name == "[bkci] Project"
        metadata_detail.assert_not_called()
        assert not permission.is_space_allowed(ActionEnum.VIEW_BUSINESS, {**row, "bk_tenant_id": "other"})
        point.assert_called_once()
        directory.assert_not_called()

    def test_all_granted(self, fake_permission):
        fw, provider = fake_permission
        provider.visible = VisibleResult(all_granted=True, visible_ids=("2", "3", "5"))
        p = Permission(username="tester", bk_tenant_id="system")
        with patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict", return_value=self._space_list()):
            result = p.filter_space_list_by_action(ActionEnum.VIEW_BUSINESS)
        assert len(result) == 3

    def test_with_scope_reports_all_granted(self, fake_permission):
        fw, provider = fake_permission
        provider.visible = VisibleResult(all_granted=True, visible_ids=("2", "3", "5"))
        p = Permission(username="tester", bk_tenant_id="system")
        with patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict", return_value=self._space_list()):
            spaces, tenant_wide_authorized = p.filter_space_list_by_action_with_scope(ActionEnum.VIEW_BUSINESS)

        assert [space["bk_biz_id"] for space in spaces] == [2, 3, 5]
        assert tenant_wide_authorized is True

    def test_visible_ids_filter(self, fake_permission):
        fw, provider = fake_permission
        provider.visible = VisibleResult(all_granted=False, visible_ids=("2", "5"))
        p = Permission(username="tester", bk_tenant_id="system")
        with patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict", return_value=self._space_list()):
            result = p.filter_space_list_by_action(ActionEnum.VIEW_BUSINESS)
        assert [s["bk_biz_id"] for s in result] == [2, 5]

    def test_with_scope_reports_partial_authorization(self, fake_permission):
        fw, provider = fake_permission
        provider.visible = VisibleResult(all_granted=False, visible_ids=("2", "5"))
        p = Permission(username="tester", bk_tenant_id="system")
        with patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict", return_value=self._space_list()):
            spaces, tenant_wide_authorized = p.filter_space_list_by_action_with_scope(ActionEnum.VIEW_BUSINESS)

        assert [space["bk_biz_id"] for space in spaces] == [2, 5]
        assert tenant_wide_authorized is False

    def test_legacy_v3_id_is_normalized_before_visible_resource_query(self, fake_permission):
        fw, provider = fake_permission
        provider.filter_visible_resources = MagicMock(
            return_value=VisibleResult(all_granted=False, visible_ids=("2", "5"))
        )
        p = Permission(username="tester", bk_tenant_id="system")

        with patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict", return_value=self._space_list()):
            result = p.filter_space_list_by_action("view_business_v2")

        assert [space["bk_biz_id"] for space in result] == [2, 5]
        assert provider.filter_visible_resources.call_args.args[1] == "view_business"

    def test_provider_error_returns_empty(self, fake_permission):
        fw, provider = fake_permission
        from iam_engine.exceptions import ProviderError

        def _boom(subject, action_id, candidates):
            raise ProviderError("backend down")

        provider.filter_visible_resources = _boom
        p = Permission(username="tester", bk_tenant_id="system")
        with patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict", return_value=self._space_list()):
            result = p.filter_space_list_by_action(ActionEnum.VIEW_BUSINESS)
        assert result == []

    def test_with_scope_provider_error_is_not_tenant_wide(self, fake_permission):
        fw, provider = fake_permission
        from iam_engine.exceptions import ProviderError

        def _boom(subject, action_id, candidates):
            raise ProviderError("backend down")

        provider.filter_visible_resources = _boom
        p = Permission(username="tester", bk_tenant_id="system")
        with patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict", return_value=self._space_list()):
            spaces, tenant_wide_authorized = p.filter_space_list_by_action_with_scope(ActionEnum.VIEW_BUSINESS)

        assert spaces == []
        assert tenant_wide_authorized is False

    def test_skip_check(self, fake_permission):
        fw, provider = fake_permission
        p = Permission(username="tester", bk_tenant_id="system")
        p.skip_check = True
        with patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict", return_value=self._space_list()):
            result = p.filter_space_list_by_action(ActionEnum.VIEW_BUSINESS)
        assert len(result) == 3

    def test_with_scope_skip_check_is_tenant_wide(self, fake_permission):
        fw, provider = fake_permission
        p = Permission(username="tester", bk_tenant_id="system")
        p.skip_check = True
        with patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict", return_value=self._space_list()):
            spaces, tenant_wide_authorized = p.filter_space_list_by_action_with_scope(ActionEnum.VIEW_BUSINESS)

        assert [space["bk_biz_id"] for space in spaces] == [2, 3, 5]
        assert tenant_wide_authorized is True


class TestAuthorizedSpaceRecordsCandidateNarrowing:
    def _permission(self, mocker, mode):
        from iam_engine.core.config import AuthMode

        permission = Permission(username="tester", bk_tenant_id="tenant")
        permission.skip_check = False
        mocker.patch.object(permission.mode_provider, "get_mode", return_value=AuthMode(mode))
        return permission

    def test_v4_concrete_intersects_scope_with_candidates(self, mocker):
        from types import SimpleNamespace

        from iam_engine.core.types import AuthorizedResourceScope

        permission = self._permission(mocker, "v4")
        resolve = mocker.patch.object(permission.mode_router, "list_authorized_scope")
        resolve.return_value.scope = AuthorizedResourceScope.concrete("space", {"2", "3", "5"})
        resolve.return_value.provider_scopes = [SimpleNamespace(ok=True)]
        read = mocker.patch(
            "bkmonitor.iam.permission.SpaceApi.read_space_records",
            return_value=[{"bk_biz_id": 2}],
        )
        full = mocker.patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict")

        records, complete = permission.list_authorized_space_records_with_status(
            ActionEnum.VIEW_BUSINESS, candidate_biz_ids=[2, 4]
        )

        assert records == [{"bk_biz_id": 2}]
        assert complete is True
        full.assert_not_called()
        read.assert_called_once()
        assert read.call_args.args[0] == "tenant"
        assert set(read.call_args.args[1]) == {"2"}
        assert resolve.call_args.kwargs["candidate_ids"] is None

    def test_v4_concrete_candidate_outside_scope_returns_empty_without_read(self, mocker):
        from types import SimpleNamespace

        from iam_engine.core.types import AuthorizedResourceScope

        permission = self._permission(mocker, "v4")
        resolve = mocker.patch.object(permission.mode_router, "list_authorized_scope")
        resolve.return_value.scope = AuthorizedResourceScope.concrete("space", {"2"})
        resolve.return_value.provider_scopes = [SimpleNamespace(ok=True)]
        read = mocker.patch("bkmonitor.iam.permission.SpaceApi.read_space_records")
        full = mocker.patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict")

        records, complete = permission.list_authorized_space_records_with_status(
            ActionEnum.VIEW_BUSINESS, candidate_biz_ids=[4]
        )

        assert records == []
        assert complete is True
        read.assert_not_called()
        full.assert_not_called()

    def test_v4_empty_candidate_list_does_not_fall_back_to_directory(self, mocker):
        from types import SimpleNamespace

        from iam_engine.core.types import AuthorizedResourceScope

        permission = self._permission(mocker, "v4")
        resolve = mocker.patch.object(permission.mode_router, "list_authorized_scope")
        resolve.return_value.scope = AuthorizedResourceScope.concrete("space", {"2"})
        resolve.return_value.provider_scopes = [SimpleNamespace(ok=True)]
        read = mocker.patch("bkmonitor.iam.permission.SpaceApi.read_space_records")
        full = mocker.patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict")

        records, complete = permission.list_authorized_space_records_with_status(
            ActionEnum.VIEW_BUSINESS, candidate_biz_ids=[]
        )

        assert records == []
        assert complete is True
        read.assert_not_called()
        full.assert_not_called()

    def test_v4_wildcard_reads_only_candidate_records(self, mocker):
        from types import SimpleNamespace

        from iam_engine.core.types import AuthorizedResourceScope

        permission = self._permission(mocker, "v4")
        resolve = mocker.patch.object(permission.mode_router, "list_authorized_scope")
        resolve.return_value.scope = AuthorizedResourceScope.wildcard("space")
        resolve.return_value.provider_scopes = [SimpleNamespace(ok=True)]
        read = mocker.patch(
            "bkmonitor.iam.permission.SpaceApi.read_space_records",
            return_value=[{"bk_biz_id": 2}],
        )
        full = mocker.patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict")

        records, complete = permission.list_authorized_space_records_with_status(
            ActionEnum.VIEW_BUSINESS, candidate_biz_ids=[2]
        )

        assert records == [{"bk_biz_id": 2}]
        assert complete is True
        full.assert_not_called()
        read.assert_called_once()
        assert read.call_args.args[0] == "tenant"
        assert set(read.call_args.args[1]) == {"2"}

    def test_v3_candidate_reads_candidate_directory_not_full_space_list(self, mocker):
        from types import SimpleNamespace

        from iam_engine.core.types import AuthorizedResourceScope

        permission = self._permission(mocker, "v3")
        resolve = mocker.patch.object(permission.mode_router, "list_authorized_scope")
        resolve.return_value.scope = AuthorizedResourceScope.concrete("space", {"2"})
        resolve.return_value.provider_scopes = [SimpleNamespace(ok=True)]
        read = mocker.patch(
            "bkmonitor.iam.permission.SpaceApi.read_space_records",
            return_value=[{"bk_biz_id": 2}, {"bk_biz_id": 4}],
        )
        full = mocker.patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict")

        records, complete = permission.list_authorized_space_records_with_status(
            ActionEnum.VIEW_BUSINESS, candidate_biz_ids=[2, 4]
        )

        assert records == [{"bk_biz_id": 2}]
        assert complete is True
        full.assert_not_called()
        read.assert_called_once()
        assert set(read.call_args.args[1]) == {"2", "4"}
        assert set(resolve.call_args.kwargs["candidate_ids"]) == {"2", "4"}

    def test_v3_empty_candidate_list_returns_empty_without_full_fallback(self, mocker):
        from types import SimpleNamespace

        from iam_engine.core.types import AuthorizedResourceScope

        permission = self._permission(mocker, "v3")
        resolve = mocker.patch.object(permission.mode_router, "list_authorized_scope")
        resolve.return_value.scope = AuthorizedResourceScope.empty("space")
        resolve.return_value.provider_scopes = [SimpleNamespace(ok=True)]
        read = mocker.patch("bkmonitor.iam.permission.SpaceApi.read_space_records")
        full = mocker.patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict")

        records, complete = permission.list_authorized_space_records_with_status(
            ActionEnum.VIEW_BUSINESS, candidate_biz_ids=[]
        )

        assert records == []
        assert complete is True
        read.assert_not_called()
        full.assert_not_called()
        assert resolve.call_args.kwargs["candidate_ids"] == frozenset()

    def test_v3_first_available_with_candidates_skips_tenant_probe(self, mocker):
        from types import SimpleNamespace

        from iam_engine.core.types import AuthorizedResourceScope

        permission = self._permission(mocker, "v3")
        resolve = mocker.patch.object(permission.mode_router, "list_authorized_scope")
        resolve.return_value.scope = AuthorizedResourceScope.concrete("space", {"2"})
        resolve.return_value.provider_scopes = [SimpleNamespace(ok=True)]
        probe = mocker.patch.object(permission, "is_space_allowed")
        read = mocker.patch(
            "bkmonitor.iam.permission.SpaceApi.read_space_records",
            side_effect=[[{"bk_biz_id": 2}, {"bk_biz_id": 4}], [{"bk_biz_id": 2}]],
        )
        full = mocker.patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict")

        records, complete = permission.list_authorized_space_records_with_status(
            ActionEnum.VIEW_BUSINESS, first_available=True, candidate_biz_ids=[2, 4]
        )

        assert records == [{"bk_biz_id": 2}]
        assert complete is True
        probe.assert_not_called()
        full.assert_not_called()
        assert read.call_count == 2
        assert set(read.call_args_list[0].args[1]) == {"2", "4"}
        assert set(read.call_args_list[1].args[1]) == {"2"}
        assert read.call_args_list[1].kwargs["first_available"] is True

    def test_skip_check_with_candidates_reads_only_candidate_records(self, mocker):
        permission = Permission(username="tester", bk_tenant_id="tenant")
        permission.skip_check = True
        read = mocker.patch(
            "bkmonitor.iam.permission.SpaceApi.read_space_records",
            return_value=[{"bk_biz_id": 2}],
        )
        full = mocker.patch("bkmonitor.iam.permission.SpaceApi.list_spaces_dict")

        records, complete = permission.list_authorized_space_records_with_status(
            ActionEnum.VIEW_BUSINESS, candidate_biz_ids=[2, 4]
        )

        assert records == [{"bk_biz_id": 2}]
        assert complete is True
        full.assert_not_called()
        assert set(read.call_args.args[1]) == {"2", "4"}

    def test_skip_check_legacy_space_api_still_returns_only_candidate_subset(self, mocker):
        from types import SimpleNamespace

        permission = Permission(username="tester", bk_tenant_id="tenant")
        permission.skip_check = True
        directory = mocker.patch(
            "bkmonitor.iam.permission.SpaceApi",
            SimpleNamespace(
                list_spaces_dict=mocker.Mock(return_value=[{"bk_biz_id": 2}, {"bk_biz_id": 4}, {"bk_biz_id": 5}])
            ),
        )

        records, complete = permission.list_authorized_space_records_with_status(
            ActionEnum.VIEW_BUSINESS, candidate_biz_ids=[2, 5]
        )

        assert records == [{"bk_biz_id": 2}, {"bk_biz_id": 5}]
        assert complete is True
        directory.list_spaces_dict.assert_called_once()


class TestLegacyFrontendResourceCompatibility:
    def test_check_allowed_by_action_ids_echoes_original_legacy_id(self):
        """内部归一化不能改变前端按原请求 ID 匹配响应的既有契约。"""
        from monitor_web.iam.resources import CheckAllowedByActionIdsResource

        permission = MagicMock()
        permission.is_allowed_by_biz.return_value = True
        with patch("monitor_web.iam.resources.Permission", return_value=permission):
            result = CheckAllowedByActionIdsResource().perform_request(
                {"bk_biz_id": 2, "action_ids": ["view_business_v2"]}
            )

        permission.is_allowed_by_biz.assert_called_once_with(2, "view_business_v2", raise_exception=False)
        assert result == [{"action_id": "view_business_v2", "is_allowed": True}]


class TestMakeResource:
    def test_make_resource(self):
        r = Permission.make_resource("space", "2")
        assert isinstance(r, FwResource)
        assert r.type == "space"
        assert r.id == "2"

    def test_batch_make_resource(self):
        resources = Permission.batch_make_resource(
            [{"type": "space", "id": "2"}, {"type": "apm_application", "id": "app-1"}]
        )
        assert [r.type for r in resources] == ["space", "apm_application"]
        assert [r.id for r in resources] == ["2", "app-1"]

    def test_unknown_type_no_longer_validated(self):
        """已知行为差异：旧版 make_resource 对未知资源类型抛 ResourceNotExistError；
        新版不再校验（直接构造 FwResource）。全仓调用方均为已知类型，无实际影响。"""
        r = Permission.make_resource("no_such_type", "1")
        assert r.type == "no_such_type"


# ---------------------------------------------------------------------------
# 已发现回归点（xfail 记录，测试结果即为证据）
#
# 注：DRF 权限类 request.skip_check 回归点已按方案 A 修复（共享前置豁免 helper），
# 对应验证用例移入 test_drf_parity.py::TestDrfPreflight。
# ---------------------------------------------------------------------------


class TestPreflightHelpers:
    """check_iam_preflight / check_iam_batch_preflight 的兼容豁免与安全修复。"""

    def test_preflight_none_request_uses_settings(self):
        from bkmonitor.iam.permission import check_iam_preflight

        with patch("bkmonitor.iam.permission.settings.SKIP_IAM_PERMISSION_CHECK", True):
            assert check_iam_preflight(None, ActionEnum.VIEW_BUSINESS) is True
        with patch("bkmonitor.iam.permission.settings.SKIP_IAM_PERMISSION_CHECK", False):
            assert check_iam_preflight(None, ActionEnum.VIEW_BUSINESS) is False

    def test_preflight_request_skip_check_true(self):
        from bkmonitor.iam.permission import check_iam_preflight

        request = MagicMock()
        request.skip_check = True
        request.token = None  # 显式置 None：MagicMock 自动属性会误入 token 分支
        request.path = "/whatever/"
        assert check_iam_preflight(request, ActionEnum.VIEW_BUSINESS) is True

    def test_preflight_request_skip_check_false_overrides_settings(self):
        """request.skip_check=False 显式强制校验时覆盖 settings 级（与 Permission.__init__ 一致）。"""
        from bkmonitor.iam.permission import check_iam_preflight

        request = MagicMock()
        request.skip_check = False
        request.token = None  # 显式置 None：MagicMock 自动属性会误入 token 分支
        request.path = "/whatever/"
        with patch("bkmonitor.iam.permission.settings.SKIP_IAM_PERMISSION_CHECK", True):
            assert check_iam_preflight(request, ActionEnum.VIEW_BUSINESS) is False

    def test_preflight_skip_check_param_passthrough(self):
        """Permission.is_allowed 传入实例值 self.skip_check（兼容调用方构造后修改实例属性）。"""
        from bkmonitor.iam.permission import check_iam_preflight

        assert check_iam_preflight(None, ActionEnum.VIEW_BUSINESS, skip_check=True) is True
        assert check_iam_preflight(None, ActionEnum.VIEW_BUSINESS, skip_check=False) is False

    def test_preflight_token_no_record_is_not_bypassed(self):
        """Token 记录不存在时不再因旧 generator 恒真问题被放行。"""
        from bkmonitor.models import ApiAuthToken
        from bkmonitor.iam.permission import check_iam_preflight

        request = MagicMock()
        request.token = "tok"
        request.path = "/any/path/"
        request.skip_check = False
        request.user.tenant_id = "system"
        with patch("bkmonitor.iam.permission.ApiAuthToken.objects.get", side_effect=ApiAuthToken.DoesNotExist):
            assert check_iam_preflight(request, ActionEnum.VIEW_EVENT) is False

    def test_preflight_token_action_id_map_accepts_string_action(self):
        """Token 动作匹配按 action ID 执行，ActionEnum 与字符串调用语义一致。"""
        from bkmonitor.iam.permission import check_iam_preflight

        request = MagicMock()
        request.token = "tok"
        request.path = "/any/path/"
        request.skip_check = False
        request.user.tenant_id = "system"
        record = MagicMock()
        record.type = "host"
        with patch("bkmonitor.iam.permission.ApiAuthToken.objects.get", return_value=record):
            assert check_iam_preflight(request, "view_host") is True

    def test_preflight_token_action_id_map_accepts_legacy_alias(self):
        from bkmonitor.iam.permission import check_iam_preflight

        request = MagicMock()
        request.token = "tok"
        request.path = "/any/path/"
        request.skip_check = False
        request.user.tenant_id = "system"
        record = MagicMock()
        record.type = "host"
        with patch("bkmonitor.iam.permission.ApiAuthToken.objects.get", return_value=record):
            assert check_iam_preflight(request, "view_host_v2") is True

    def test_preflight_no_exemption_goes_to_framework(self):
        from bkmonitor.iam.permission import check_iam_preflight

        request = MagicMock()
        request.skip_check = False
        request.token = None  # 显式置 None：MagicMock 自动属性会误入 token 分支
        request.path = "/whatever/"
        assert check_iam_preflight(request, ActionEnum.VIEW_EVENT) is False

    def test_batch_preflight_skip_all_true(self):
        from bkmonitor.iam.permission import check_iam_batch_preflight

        request = MagicMock()
        request.skip_check = True
        request.token = None  # 显式置 None：MagicMock 自动属性会误入 token 分支
        result = check_iam_batch_preflight(request, [ActionEnum.VIEW_EVENT, ActionEnum.MANAGE_EVENT])
        assert result == {"view_event": True, "manage_event": True}

    def test_batch_preflight_skip_legacy_alias_uses_business_key(self):
        from bkmonitor.iam.permission import check_iam_batch_preflight

        request = MagicMock()
        request.skip_check = True
        request.token = None
        result = check_iam_batch_preflight(request, ["view_event_v2"])
        assert result == {"view_event": True}

    def test_batch_preflight_none(self):
        from bkmonitor.iam.permission import check_iam_batch_preflight

        request = MagicMock()
        request.skip_check = False
        request.token = None  # 显式置 None：MagicMock 自动属性会误入 token 分支
        assert check_iam_batch_preflight(request, [ActionEnum.VIEW_EVENT]) is None

    def test_batch_preflight_token_no_record_raises(self):
        """batch 语义：token 记录不存在 → 抛 TokenValidatedError（与旧版 batch_is_allowed 一致）。"""
        from bkmonitor.models import ApiAuthToken
        from bkmonitor.iam.permission import check_iam_batch_preflight
        from core.errors.share import TokenValidatedError

        request = MagicMock()
        request.token = "tok"
        request.user.tenant_id = "system"
        with patch("bkmonitor.iam.permission.ApiAuthToken.objects.get", side_effect=ApiAuthToken.DoesNotExist):
            with pytest.raises(TokenValidatedError):
                check_iam_batch_preflight(request, [ActionEnum.VIEW_EVENT])

    def test_batch_preflight_token_action_id_map(self):
        from bkmonitor.iam.permission import check_iam_batch_preflight

        request = MagicMock()
        request.token = "tok"
        request.user.tenant_id = "system"
        record = MagicMock()
        record.type = "host"  # ActionIdMap["host"] = [ActionEnum.VIEW_HOST]
        with patch("bkmonitor.iam.permission.ApiAuthToken.objects.get", return_value=record):
            result = check_iam_batch_preflight(request, ["view_host", "view_event"])
        assert result == {"view_host": True, "view_event": False}

    def test_batch_preflight_token_action_id_map_accepts_legacy_alias(self):
        from bkmonitor.iam.permission import check_iam_batch_preflight

        request = MagicMock()
        request.token = "tok"
        request.user.tenant_id = "system"
        record = MagicMock()
        record.type = "host"
        with patch("bkmonitor.iam.permission.ApiAuthToken.objects.get", return_value=record):
            result = check_iam_batch_preflight(request, ["view_host_v2", "view_event_v2"])
        assert result == {"view_host": True, "view_event": False}


class TestKnownRegressions:
    """产品元数据与默认 V3 关联资源请求的兼容性。"""

    def test_list_actions_returns_action_list(self, installed_permission):
        """list_actions 应从 产品静态定义 生成动作列表（含旧版兼容字段）。

        与旧版 IAM V3 model.actions 契约对齐：每项含 id / name / name_en / type /
        version / related_resource_types / related_actions / description。
        """
        from iam_engine.core.config import AuthMode
        from types import SimpleNamespace

        permission = Permission(username="tester", bk_tenant_id="system")
        permission.mode_provider = SimpleNamespace(get_mode=lambda resources=(): AuthMode.V4)
        result = permission.list_actions()
        assert isinstance(result, list)
        assert len(result) > 0

        first = result[0]
        for key in ("id", "name", "name_en", "type", "version", "related_resource_types", "related_actions"):
            assert key in first, f"list_actions 缺少兼容字段 {key!r}: {first}"

        # 抽样断言：view_business 的 v3 兼容字段来自 extensions.v3
        view_business = next((a for a in result if a["id"] == "view_business_v2"), None)
        assert view_business is not None, "产品静态定义 应包含 view_business"
        assert view_business["type"] == "view"
        assert view_business["version"] == 1
        assert view_business["related_resource_types"], "view_business 关联 space，应有一条 related_resource_types"

    def test_is_allowed_multi_resource_partial_deny(self, fake_permission):
        """完整 V3 关联资源请求被 SDK 拒绝时，保留 False/异常契约。"""
        fw, provider = fake_permission
        provider.is_allowed_result = False
        p = Permission(username="tester", bk_tenant_id="system")

        resources = [
            ResourceEnum.BUSINESS.create_simple_instance("2"),
            ResourceEnum.BUSINESS.create_simple_instance("3"),
        ]
        # raise_exception=False：不抛错但必须返回 False
        assert p.is_allowed(ActionEnum.VIEW_BUSINESS, resources) is False

        # raise_exception=True：抛 PermissionDeniedError，且 context 归属被拒的动作
        with pytest.raises(PermissionDeniedError):
            p.is_allowed(ActionEnum.VIEW_BUSINESS, resources, raise_exception=True)

    def test_is_allowed_multi_resource_all_hit(self, fake_permission):
        """完整 V3 关联资源请求被 SDK 允许时，返回 True。"""
        fw, provider = fake_permission
        p = Permission(username="tester", bk_tenant_id="system")

        resources = [
            ResourceEnum.BUSINESS.create_simple_instance("2"),
            ResourceEnum.BUSINESS.create_simple_instance("3"),
        ]
        assert p.is_allowed(ActionEnum.VIEW_BUSINESS, resources) is True

    def test_v3_is_allowed_mixed_resource_types_reach_sdk(self, fake_permission, monkeypatch):
        """默认 V3 沿用原 SDK 的关联资源协议，不额外增加混合类型限制。"""
        _, provider = fake_permission
        p = Permission(username="tester", bk_tenant_id="system")

        monkeypatch.setattr(
            ResourceEnum.APM_APPLICATION, "create_simple_instance", lambda id: FwResource("apm_application", id)
        )
        resources = [
            ResourceEnum.BUSINESS.create_simple_instance("2"),
            ResourceEnum.APM_APPLICATION.create_simple_instance("app-1"),
        ]
        assert p.is_allowed(ActionEnum.VIEW_BUSINESS, resources) is True
        from bkmonitor.iam.resource import to_resource_instance

        assert provider.is_allowed_calls[0].resources == tuple(to_resource_instance(r) for r in resources)


# ---------------------------------------------------------------------------
# 新旧鉴权路径一致性（核心对照）
# ---------------------------------------------------------------------------


def _mock_http(policy_map, batch_map=None):
    """构造 IAM SDK 层 mock http 客户端。

    policy_map: dict action_id -> policy dict（None 表示无策略）
    精确按当前 action_id 返回策略，不模拟旧 Action 回退。
    """
    http = MagicMock()

    def _policy_query(system, data):
        action_id = data.get("action", {}).get("id", "")
        if action_id in policy_map:
            return True, "", copy.deepcopy(policy_map[action_id])
        return True, "", {}

    def _policy_query_by_actions(system, data):
        items = []
        for act in data.get("actions", []):
            aid = act["id"]
            if aid in policy_map:
                items.append({"action": {"id": aid}, "condition": copy.deepcopy(policy_map[aid])})
            else:
                items.append({"action": {"id": aid}, "condition": {}})
        return True, "", items

    http.v2_policy_query.side_effect = _policy_query
    http.v2_policy_query_by_actions.side_effect = _policy_query_by_actions
    return http


def _new_provider_with_http(real_schema, http, codec_kwargs=None):
    from .conftest import build_v3_options

    options = build_v3_options()
    # 对照用例禁用 resolver：避免 DB/API 补全干扰载荷对照
    # （resolver 行为由 test_resource_interface 单独覆盖）
    options.pop("resolver_class", None)
    if codec_kwargs:
        options["codec_kwargs"] = codec_kwargs
    provider = build_provider("v3", schema=real_schema, options={**options})
    client = V3Client(
        "test_app",
        "test_secret",
        "https://iam.invalid/",
        system_id="bk_monitorv3",
        codec=provider.codec,
        bk_tenant_id="system",
    )
    client._client = http
    provider._get_client = MagicMock(return_value=client)  # type: ignore[method-assign]
    return provider, client


def _new_auth_request(username, action_ref, resource_type, resource_id, tenant="system"):
    resource = None
    if resource_type is not None:
        resource = FwResource(type=resource_type, id=resource_id)
    return NativeAuthRequest(
        subject=FwSubject(id=username, type=SubjectType.USER, tenant_id=tenant),
        action_id=action_ref,
        resources=(resource,) if resource else (),
    )


def _normalize_payload(data: dict) -> dict:
    """归一化 SDK policy_query 载荷：去掉 attribute（名称补全属实现细节）。"""
    out = copy.deepcopy(data)
    for r in out.get("resources", []):
        r.pop("attribute", None)
    return out


class TestAuthPathParity:
    """同一 mock 服务器下，旧路径与新增路径的请求载荷与判定结果一致性。"""

    # (action_business_id, v3_action_id, resource_type, resource_id, is_read)
    CASES = [
        ("view_business", "view_business_v2", "space", "2", True),
        ("view_event", "view_event_v2", "space", "2", True),
        ("manage_event", "manage_event_v2", "space", "2", False),
        ("view_incident", "view_incident", "space", "2", True),  # 恒等 ID
        ("manage_global_setting", "manage_global_setting", None, None, False),  # 无资源
        ("view_apm_application", "view_apm_application_v2", "apm_application", "app-1", True),
    ]

    @pytest.mark.parametrize("biz_action,v3_action,rt,rid,is_read", CASES)
    def test_single_is_allowed_parity(self, real_schema, biz_action, v3_action, rt, rid, is_read):
        policy = {"op": "eq", "field": "space.id", "value": rid} if rt else {"op": "any", "field": "", "value": []}
        http = _mock_http({v3_action: policy})
        legacy_client = LegacyIAM("a", "s", "https://iam.invalid/", "bk_monitorv3", bk_tenant_id="system")
        legacy_client._client = http

        resources = [legacy_make_resource(rt, rid)] if rt else []
        legacy_allowed = legacy_eval_decision(legacy_client, "tester", v3_action, resources, is_read)

        provider, client = _new_provider_with_http(real_schema, http)
        new_allowed = provider.is_allowed(_new_auth_request("tester", biz_action, rt, rid)).allowed

        assert new_allowed == legacy_allowed, (biz_action, legacy_allowed, new_allowed)

        # 载荷一致性：主查询（第一次 policy_query）action/资源/主体一致。
        # 注意1：SDK is_allowed_with_cache 是类级 TTL 缓存，载荷抓取必须用
        #       不同用户名避免命中同一缓存条目。
        # 调用记录在 SDK HTTP mock 的 v2_policy_query 子方法上。
        legacy_payload = _normalize_payload(http.v2_policy_query.call_args_list[0].args[1])
        http2 = _mock_http({v3_action: policy})
        _provider2, client2 = _new_provider_with_http(real_schema, http2)
        _provider2.is_allowed(_new_auth_request("tester_payload", biz_action, rt, rid))
        new_payload = _normalize_payload(http2.v2_policy_query.call_args_list[0].args[1])

        assert new_payload["action"]["id"] == legacy_payload["action"]["id"] == v3_action
        # subject 抓取用了独立用户名（避开 is_allowed_with_cache 的类级 TTL 缓存）
        assert legacy_payload["subject"]["id"] == "tester"
        assert new_payload["subject"]["id"] == "tester_payload"
        new_res = new_payload.get("resources", [])
        legacy_res = legacy_payload.get("resources", [])
        assert len(new_res) == len(legacy_res)
        for nr, lr in zip(new_res, legacy_res):
            assert nr["system"] == lr["system"] == "bk_monitorv3"
            assert nr["type"] == lr["type"]
            assert nr["id"] == lr["id"]

    def test_alias_parity_new_dashboard(self, real_schema):
        """new_dashboard 语义别名：新旧都 OR 合并 manage_dashboard_v2 / manage_datasource_v2 策略。"""
        http = _mock_http(
            {
                "new_dashboard": {"op": "eq", "field": "space.id", "value": "999"},  # 主查询拒绝
                "manage_dashboard_v2": {"op": "any", "field": "", "value": []},  # 别名放行（平台 any 格式）
                "manage_datasource_v2": {},
            }
        )
        legacy_client = LegacyIAM("a", "s", "https://iam.invalid/", "bk_monitorv3", bk_tenant_id="system")
        legacy_client._client = http
        legacy_allowed = legacy_client.is_allowed(
            legacy_make_request("tester", "new_dashboard", [legacy_make_resource("space", "2")])
        )

        http2 = _mock_http(
            {
                "new_dashboard": {"op": "eq", "field": "space.id", "value": "999"},
                "manage_dashboard_v2": {"op": "any", "field": "", "value": []},
                "manage_datasource_v2": {},
            }
        )
        provider, client = _new_provider_with_http(real_schema, http2)
        new_allowed = provider.is_allowed(_new_auth_request("tester", "new_dashboard", "space", "2")).allowed

        assert legacy_allowed is True  # OR 合并后放行
        assert new_allowed == legacy_allowed
        # 调用次数一致（主查询 + 两个管理动作别名）
        assert len(http2.v2_policy_query.call_args_list) == len(http.v2_policy_query.call_args_list)
        assert len(http2.v2_policy_query.call_args_list) == 3

    def test_batch_policy_query_parity(self, real_schema):
        """批量策略查询（_do_policy_query_by_actions）：旧版关闭兼容时与新版的 SDK 查询一致。"""
        http = _mock_http({"view_business_v2": {"op": "eq", "field": "space.id", "value": "2"}})
        legacy_client = LegacyIAM("a", "s", "https://iam.invalid/", "bk_monitorv3", bk_tenant_id="system")
        legacy_client._client = http
        legacy_req = MultiActionRequest(
            system="bk_monitorv3",
            subject=SdkSubject("user", "tester"),
            actions=[SdkAction(id="view_business_v2")],
            resources=[],
            environment=None,
        )
        legacy_result = legacy_client._do_policy_query_by_actions(legacy_req, with_resources=False)
        legacy_condition = legacy_result[0]["condition"]

        http2 = _mock_http({"view_business_v2": {"op": "eq", "field": "space.id", "value": "2"}})
        provider, client = _new_provider_with_http(real_schema, http2)
        new_req = client.make_multi_action_request("tester", ["view_business_v2"])
        new_result = client._do_policy_query_by_actions(new_req, with_resources=False)
        new_condition = new_result[0]["condition"]

        assert new_condition == legacy_condition

    def test_filter_visible_resources_parity(self, real_schema):
        """空间列表过滤：新旧对同一策略表达式的过滤结果一致。"""
        from iam_engine.provider.requests import VisibleResult as VR

        for policy, expected in [
            ({"op": "any"}, {"all": True}),
            ({"op": "in", "field": "space.id", "value": ["2", "5"]}, {"visible": ["2", "5"]}),
            ({"op": "eq", "field": "space.id", "value": "2"}, {"visible": ["2"]}),
            ({"op": "in", "field": "biz.id", "value": ["2"]}, {"visible": []}),  # V1 表达式未 patch 时不可见
        ]:
            http = _mock_http({"view_business_v2": policy})
            provider, client = _new_provider_with_http(real_schema, http)
            result: VR = provider.filter_visible_resources(
                FwSubject(id="tester", tenant_id="system"),
                "view_business",
                tuple(FwResource(type="space", id=i) for i in ("2", "3", "5")),
            )
            if "all" in expected:
                assert result.all_granted is True
            else:
                assert result.all_granted is False
                assert list(result.visible_ids) == expected["visible"]


# ---------------------------------------------------------------------------
# live 用例（BK_IAM_ENGINE_USER 门控；只读权限查询）
# ---------------------------------------------------------------------------


@pytest.fixture
def live_permission(live_framework, iam_user):
    """真实框架 + 真实用户（bk_tenant_id 默认 system）。

    注意 scope 必须是 function：iam_user（function scope）的 pytest.skip 门控需要
    逐用例生效；此前 module scope 依赖 function scope 触发 ScopeMismatch。
    """
    return Permission(username=iam_user, bk_tenant_id="system")


def _live_biz_id() -> str:
    return os.getenv("BK_IAM_ENGINE_BIZ_ID", "2").strip()


class TestLiveQueries:
    """真实测试鉴权服务器只读查询（无任何写操作）。"""

    pytestmark = [pytest.mark.live, pytest.mark.django_db(databases=["default", "monitor_api"])]

    def test_live_is_allowed_business(self, live_permission):
        biz_id = _live_biz_id()
        is_allow = live_permission.is_allowed_by_biz(int(biz_id), ActionEnum.VIEW_BUSINESS)
        print(f"biz_id: {biz_id}, is_allow: {is_allow}")
        assert isinstance(is_allow, bool)

    def test_live_is_allowed_with_resource(self, live_permission):
        biz_id = _live_biz_id()
        result = live_permission.is_allowed(
            ActionEnum.VIEW_BUSINESS,
            [ResourceEnum.BUSINESS.create_simple_instance(biz_id)],
        )
        assert isinstance(result, bool)

    def test_live_legacy_vs_new_decision_parity(self, live_permission, live_framework):
        """真实服务器上：旧 SDK 路径（LegacyIAM + V3 ID）与新框架路径判定一致。"""
        from django.conf import settings

        username = live_permission.username
        biz_id = _live_biz_id()
        v3_action_id = "view_business_v2"

        legacy_client = LegacyIAM(
            settings.APP_CODE,
            settings.SECRET_KEY,
            settings.BK_IAM_APIGATEWAY_URL,
            "bk_monitorv3",
            bk_tenant_id="system",
        )
        legacy_allowed = legacy_client.is_allowed_with_cache(
            legacy_make_request(username, v3_action_id, [legacy_make_resource("space", biz_id)])
        )

        new_allowed = live_permission.is_allowed(
            ActionEnum.VIEW_BUSINESS,
            [ResourceEnum.BUSINESS.create_simple_instance(biz_id)],
        )
        assert new_allowed == legacy_allowed

    def test_live_batch_is_allowed(self, live_permission):
        biz_id = _live_biz_id()
        result = live_permission.batch_is_allowed(
            [ActionEnum.VIEW_BUSINESS, ActionEnum.VIEW_EVENT, ActionEnum.MANAGE_EVENT],
            [[ResourceEnum.BUSINESS.create_simple_instance(biz_id)]],
        )
        assert set(result[biz_id]) == {"view_business", "view_event", "manage_event"}

    def test_live_apply_url_and_data(self, live_permission):
        biz_id = _live_biz_id()
        data, url = live_permission.get_apply_data(
            [ActionEnum.VIEW_BUSINESS], [ResourceEnum.BUSINESS.create_instance(biz_id)]
        )
        assert isinstance(url, str) and url
        assert isinstance(data, dict)

    def test_live_filter_space_list(self, live_permission):
        result = live_permission.filter_space_list_by_action(ActionEnum.VIEW_BUSINESS)
        assert isinstance(result, list)

    def test_live_legacy_alias_new_dashboard(self, live_permission, live_framework):
        """真实服务器：new_dashboard 别名（OR 合并）在新旧路径下判定一致。"""
        from django.conf import settings

        username = live_permission.username
        biz_id = _live_biz_id()

        legacy_client = LegacyIAM(
            settings.APP_CODE,
            settings.SECRET_KEY,
            settings.BK_IAM_APIGATEWAY_URL,
            "bk_monitorv3",
            bk_tenant_id="system",
        )
        legacy_allowed = legacy_client.is_allowed(
            legacy_make_request(username, "new_dashboard", [legacy_make_resource("space", biz_id)])
        )
        new_allowed = live_permission.is_allowed(
            ActionEnum.NEW_DASHBOARD,
            [ResourceEnum.BUSINESS.create_simple_instance(biz_id)],
        )
        assert new_allowed == legacy_allowed

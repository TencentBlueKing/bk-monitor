"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from types import SimpleNamespace

import pytest
from django.urls import include, path, resolve
from rest_framework.test import APIRequestFactory

from core.drf_resource.exceptions import CustomException
from kernel_api.resource.bkm_cli import BkmCliOpCallResource
from kernel_api.rpc.bkm_cli_registry import BkmCliOpNotFound, BkmCliOpRegistry
from kernel_api.rpc.registry import KernelRPCRegistry


@pytest.fixture(autouse=True)
def _cleanup_registries():
    """每个测试结束后清理测试注册的函数和 op，避免污染全局注册表。"""
    KernelRPCRegistry.ensure_loaded()
    _original_functions = dict(KernelRPCRegistry._functions)
    _original_ops = dict(BkmCliOpRegistry._ops)
    _original_loaded = KernelRPCRegistry._loaded
    yield
    KernelRPCRegistry._functions = _original_functions
    BkmCliOpRegistry._ops = _original_ops
    KernelRPCRegistry._loaded = _original_loaded


@pytest.mark.parametrize(
    ("jwt", "op_id", "allowed"),
    [
        (None, "list-db-models", False),
        ((False, True, "bkm-cli"), "list-db-models", False),
        ((True, False, "bkm-cli"), "list-db-models", False),
        ((True, True, "demo-unapproved"), "list-db-models", False),
        ((True, True, "bkm-cli"), "list-db-models", True),
        ((True, True, "bkm-cli"), "django-readonly-command", True),
        ((True, True, "bkm-cli"), "demo-change", False),
        ((True, True, "demo-admin"), "demo-change", True),
        ((True, True, "demo-web"), "read-redis-strategy-cost-snapshots", True),
        ((True, True, "demo-web"), "list-db-models", False),
    ],
)
def test_cli_bridge_checks_app_policy_before_execution(mocker, settings, jwt, op_id, allowed):
    from core.drf_resource.routers import ResourceRouter
    from kernel_api.views.v4 import bkm_cli

    settings.REST_FRAMEWORK = {
        **settings.REST_FRAMEWORK,
        "EXCEPTION_HANDLER": "kernel_api.exceptions.api_exception_handler",
    }
    settings.BKM_CLI_ADMIN_APP_CODES = {"demo-admin"}
    settings.SAAS_APP_CODE = "demo-web"
    BkmCliOpRegistry.register(
        op_id="demo-change", func_name="bkm_cli.demo_change", risk_level="mutation", requires_confirmation=True
    )
    execute = mocker.patch.object(KernelRPCRegistry, "execute", return_value={"ok": True})
    router = ResourceRouter()
    router.register_module(bkm_cli)
    url = "/api/v4/bkm_cli/op/call/"
    match = resolve(url, urlconf=(path("api/v4/", include(router.urls)),))
    request = APIRequestFactory().post(url, {"op_id": op_id}, format="json")
    if jwt is not None:
        is_valid, verified, app_code = jwt
        request.jwt = SimpleNamespace(is_valid=is_valid, app={"verified": verified, "app_code": app_code})
    response = match.func(request, **match.kwargs)
    if not allowed:
        assert response.status_code == 403
        assert response.data["result"] is False
        assert response.data["code"] == 403
        execute.assert_not_called()
        return
    assert response.status_code == 200
    assert response.data["result"] == {"ok": True}
    execute.assert_called_once_with(BkmCliOpRegistry.resolve(op_id).func_name, {})


def test_bkm_cli_op_call_resolves_op_id_to_whitelisted_registered_function():
    KernelRPCRegistry.register_function(
        func_name="bkm_cli.phase1_echo",
        summary="phase1 echo",
        description="phase1 echo",
        handler=lambda params: {"echo": params["value"]},
    )
    BkmCliOpRegistry.register(
        op_id="phase1-echo",
        func_name="bkm_cli.phase1_echo",
        capability_level="readonly",
        risk_level="low",
        requires_confirmation=False,
        audit_tags=["phase1"],
        params_schema={"type": "object", "required": ["value"]},
        example_params={"value": "ok"},
    )

    result = BkmCliOpCallResource().perform_request({"op_id": "phase1-echo", "params": {"value": "ok"}})

    assert result["op_id"] == "phase1-echo"
    assert result["func_name"] == "bkm_cli.phase1_echo"
    assert result["protocol"] == "bkm_cli_op_call"
    assert result["result"] == {"echo": "ok"}
    assert result["audit"]["capability_level"] == "readonly"
    assert result["audit"]["risk_level"] == "low"
    assert result["audit"]["audit_tags"] == ["phase1"]


def test_bkm_cli_mutation_audit_reports_declared_operator_and_trusted_caller(mocker):
    request_username = mocker.patch("bkmonitor.utils.request.get_request_username", return_value="trusted-caller")
    KernelRPCRegistry.register_function(
        func_name="bkm_cli.test_manage",
        summary="test manage",
        description="test manage",
        handler=lambda params: {"requested_operator": params["operator"]},
    )
    BkmCliOpRegistry.register(
        op_id="test-manage",
        func_name="bkm_cli.test_manage",
        capability_level="admin",
        risk_level="mutation",
        requires_confirmation=True,
        audit_tags=["admin", "mutation"],
        params_schema={"operator": "实际执行人", "confirmed": "必须为 true"},
        example_params={"operator": "alice", "confirmed": False},
    )

    result = BkmCliOpCallResource().perform_request(
        {"op_id": "test-manage", "params": {"operator": "alice", "confirmed": True}}
    )

    assert result["audit"]["declared_operator"] == "alice"
    assert result["audit"]["request_caller"] == "trusted-caller"
    request_username.assert_called_once_with()


def test_bkm_cli_readonly_audit_does_not_claim_declared_operator(mocker):
    request_username = mocker.patch("bkmonitor.utils.request.get_request_username")
    KernelRPCRegistry.register_function(
        func_name="bkm_cli.test_query",
        summary="test query",
        description="test query",
        handler=lambda params: {"ok": True},
    )
    BkmCliOpRegistry.register(
        op_id="test-query",
        func_name="bkm_cli.test_query",
        capability_level="admin",
        risk_level="readonly",
        requires_confirmation=False,
        audit_tags=["admin", "readonly"],
        params_schema={},
        example_params={},
    )

    result = BkmCliOpCallResource().perform_request({"op_id": "test-query", "params": {}})

    assert "declared_operator" not in result["audit"]
    assert "request_caller" not in result["audit"]
    request_username.assert_not_called()


def test_bkm_cli_mutation_audit_rejects_non_string_declared_operator(mocker):
    mocker.patch("bkmonitor.utils.request.get_request_username", return_value="")
    KernelRPCRegistry.register_function(
        func_name="bkm_cli.test_malformed_manage",
        summary="test malformed manage",
        description="test malformed manage",
        handler=lambda params: {"requested_operator": {"unexpected": "value"}},
    )
    BkmCliOpRegistry.register(
        op_id="test-malformed-manage",
        func_name="bkm_cli.test_malformed_manage",
        capability_level="admin",
        risk_level="mutation",
        requires_confirmation=True,
        audit_tags=["admin", "mutation"],
        params_schema={"operator": "实际执行人", "confirmed": "必须为 true"},
        example_params={"operator": "alice", "confirmed": False},
    )

    result = BkmCliOpCallResource().perform_request(
        {"op_id": "test-malformed-manage", "params": {"operator": "alice", "confirmed": True}}
    )

    assert "declared_operator" not in result["audit"]


def test_bkm_cli_op_call_rejects_unknown_op_id():
    with pytest.raises(CustomException) as exc:
        BkmCliOpCallResource().perform_request({"op_id": "missing-op", "params": {}})

    assert "未找到 bkm-cli op" in str(exc.value)


def test_resolve_unknown_op_raises_op_not_found_with_code_404():
    """未注册 op 抛 BkmCliOpNotFound，且 .code == 404（让 CLI 映射为 target_not_found，
    而非误落 invalid_argument 兜底导致 agent 徒劳改 schema）。"""
    KernelRPCRegistry.ensure_loaded()
    with pytest.raises(BkmCliOpNotFound) as exc:
        BkmCliOpRegistry.resolve("不存在的op")

    assert exc.value.code == 404
    assert exc.value.status_code == 404
    # 子类仍是 CustomException，沿用既有异常处理链
    assert isinstance(exc.value, CustomException)
    assert "未找到 bkm-cli op" in str(exc.value)


def test_op_not_found_code_survives_into_envelope():
    """custom_exception_handler 末尾 result.update(exc.extra) 不会把 envelope 的 code 冲掉，
    最终 envelope 里 code 仍为 404（子类 __init__ 已把 code=404 注入 extra）。"""
    from core.drf_resource.exceptions import custom_exception_handler

    exc = BkmCliOpNotFound(message="未找到 bkm-cli op: x")
    response = custom_exception_handler(exc, context={})
    assert response.status_code == 404
    assert response.data["code"] == 404


def test_bkm_cli_op_call_does_not_accept_raw_func_name():
    KernelRPCRegistry.register_function(
        func_name="bkm_cli.raw_func_should_not_be_called",
        summary="raw function",
        description="raw function",
        handler=lambda params: {"called": True},
    )

    with pytest.raises(CustomException) as exc:
        BkmCliOpCallResource().perform_request(
            {
                "op_id": "bkm_cli.raw_func_should_not_be_called",
                "params": {"func_name": "bkm_cli.raw_func_should_not_be_called"},
            }
        )

    assert "未找到 bkm-cli op" in str(exc.value)


def test_kernel_rpc_resource_normalizes_non_json_native_values_for_response_serializer():
    from datetime import datetime
    from decimal import Decimal

    from kernel_api.resource.kernel_rpc import KernelRPCResource

    KernelRPCRegistry.register_function(
        func_name="bkm_cli.test_non_json_return",
        summary="test non-json return",
        description="test non-json return",
        handler=lambda params: {
            "updated_at": datetime(2026, 1, 2, 3, 4, 5),
            "ratio": Decimal("0.75"),
        },
    )

    payload = KernelRPCResource().perform_request(
        {
            "func_name": "bkm_cli.test_non_json_return",
            "params": {"bk_tenant_id": "system"},
        }
    )

    serializer = KernelRPCResource.ResponseSerializer(data=payload)
    assert serializer.is_valid(), serializer.errors
    assert payload["result"]["updated_at"] == "2026-01-02 03:04:05"
    assert payload["result"]["ratio"] == "0.75"

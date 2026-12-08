"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from unittest.mock import Mock

import pytest

from core.drf_resource.exceptions import CustomException
from iam_engine.exceptions import ProviderUnavailable
from kernel_api.rpc.bkm_cli_registry import BkmCliOpRegistry
from kernel_api.rpc.functions.bkm_cli import user_business_scope as rpc
from kernel_api.rpc.registry import KernelRPCRegistry

OWN = {"bk_biz_id": 2, "space_name": "蓝鲸", "space_type_id": "bkcc", "space_id": "2", "status": "normal"}
DISABLED_BKMS = {
    "bk_biz_id": -9,
    "space_name": "停用 bkms",
    "space_type_id": "bkci",
    "space_id": "bkms-x",
    "status": "disabled",
}
OTHER = {"bk_biz_id": 3, "space_name": "其他业务", "space_type_id": "bkcc", "space_id": "3", "status": "normal"}


@pytest.fixture
def perm(monkeypatch):
    calls = []

    def build(username, bk_tenant_id):
        calls.append((username, bk_tenant_id))
        return client

    client = Mock()
    client.skip_check = True
    client.list_authorized_space_records_with_status.return_value = ([OWN, DISABLED_BKMS], True)
    monkeypatch.setattr(rpc, "Permission", build)
    client.calls = calls
    return client


def test_registered_as_readonly_op_without_whitelisted_prefix():
    op = BkmCliOpRegistry.resolve("user-business-scope")
    assert op.func_name == "bkm_cli.user_business_scope"
    assert (op.capability_level, op.risk_level, op.requires_confirmation) == ("readonly", "low", False)
    assert not op.op_id.startswith(("read-", "query-", "list-", "inspect-"))
    assert KernelRPCRegistry.get_function_detail("bkm_cli.user_business_scope") is not None


def test_scope_for_named_user_with_default_tenant(perm):
    result = rpc.user_business_scope({"username": " alice "})
    assert perm.calls == [("alice", "system")]
    perm.list_authorized_space_records_with_status.assert_called_once_with(rpc.ActionEnum.VIEW_BUSINESS)
    assert perm.skip_check is False, "api 角色全局跳过 IAM，op 必须强制按 IAM 计算"
    assert result == {
        "username": "alice",
        "bk_tenant_id": "system",
        "spaces": [{"bk_biz_id": 2, "space_name": "蓝鲸", "space_type_id": "bkcc"}],
    }


def test_no_permission_returns_empty_spaces(perm):
    perm.list_authorized_space_records_with_status.return_value = ([], True)
    assert rpc.user_business_scope({"username": "bob"})["spaces"] == []


def test_incomplete_scope_raises_instead_of_partial(perm):
    perm.list_authorized_space_records_with_status.return_value = ([], False)
    with pytest.raises(CustomException, match="不完整"):
        rpc.user_business_scope({"username": "bob"})


def test_iam_unavailable_raises_instead_of_empty(perm):
    perm.list_authorized_space_records_with_status.side_effect = ProviderUnavailable("down")
    with pytest.raises(CustomException, match="IAM 不可用"):
        rpc.user_business_scope({"username": "alice"})


def test_username_required(perm):
    with pytest.raises(CustomException, match="username"):
        rpc.user_business_scope({"username": "  "})


def test_include_directory(perm, monkeypatch):
    monkeypatch.setattr(rpc.SpaceApi, "list_spaces_dict", Mock(return_value=[OWN, OTHER]))
    result = rpc.user_business_scope({"username": "alice", "bk_tenant_id": "t1", "include_directory": True})
    assert perm.calls == [("alice", "t1")]
    rpc.SpaceApi.list_spaces_dict.assert_called_once_with(bk_tenant_id="t1", using_cache=True)
    assert result["directory"] == [{"bk_biz_id": 2, "space_name": "蓝鲸"}, {"bk_biz_id": 3, "space_name": "其他业务"}]


def test_empty_directory_raises(perm, monkeypatch):
    monkeypatch.setattr(rpc.SpaceApi, "list_spaces_dict", Mock(return_value=[]))
    with pytest.raises(CustomException, match="空间目录"):
        rpc.user_business_scope({"username": "alice", "include_directory": True})

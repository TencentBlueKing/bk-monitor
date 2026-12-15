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

from typing import Any

from bkm_space.api import SpaceApi
from bkm_space.utils import is_disabled_bkms_space
from bkmonitor.iam import ActionEnum, Permission
from core.drf_resource.exceptions import CustomException
from iam_engine.exceptions import ProviderError
from kernel_api.rpc import KernelRPCRegistry
from kernel_api.rpc.bkm_cli_registry import BkmCliOpRegistry
from kernel_api.rpc.functions.admin.common import get_bk_tenant_id

FIELDS = ("bk_biz_id", "space_name", "space_type_id")


def _brief(space: dict, fields=FIELDS) -> dict:
    return {key: space.get(key) for key in fields}


def user_business_scope(params: dict[str, Any]) -> dict[str, Any]:
    username = str(params.get("username") or "").strip()
    if not username:
        raise CustomException(message="username 为必填项")
    # Permission 只有 username 与 bk_tenant_id 都非空时才按指定用户计算，租户必须显式给出
    bk_tenant_id = get_bk_tenant_id(params)
    permission = Permission(username=username, bk_tenant_id=bk_tenant_id)
    # api 角色全局 SKIP_IAM_PERMISSION_CHECK=True，不关掉会对任何用户返回全部空间
    permission.skip_check = False
    try:
        spaces, complete = permission.list_authorized_space_records_with_status(ActionEnum.VIEW_BUSINESS)
    except ProviderError as error:
        raise CustomException(message=f"IAM 不可用，无法确认业务范围：{error}") from error
    # union 模式单侧失败时仍返回存活侧结果，空或偏小的列表会被调用方当成无权限
    if not complete:
        raise CustomException(message="IAM 授权范围不完整，无法确认业务范围")
    result: dict[str, Any] = {
        "username": username,
        "bk_tenant_id": bk_tenant_id,
        "spaces": [_brief(space) for space in spaces if not is_disabled_bkms_space(space)],
    }
    if params.get("include_directory"):
        directory = SpaceApi.list_spaces_dict(bk_tenant_id=bk_tenant_id, using_cache=True)
        if not directory:
            raise CustomException(message="空间目录为空，无法计算范围外业务")
        result["directory"] = [_brief(space, ("bk_biz_id", "space_name")) for space in directory]
    return result


KernelRPCRegistry.register_function(
    func_name="bkm_cli.user_business_scope",
    summary="代查指定用户按 IAM 业务查看权限（view_business）可访问的空间",
    description=(
        "与网页空间列表同一套 IAM 计算：Permission(username, bk_tenant_id).list_authorized_space_records_with_status，"
        "滤掉禁用的 bkms 空间；IAM 不可用时报错而不是返回空列表。始终按 IAM 计算，不受 api 角色 SKIP_IAM_PERMISSION_CHECK 影响。"
        "include_directory=true 时附全量空间目录（bk_biz_id、space_name），供调用方计算范围外业务。"
    ),
    handler=user_business_scope,
    params_schema={
        "username": "必填，蓝鲸用户名",
        "bk_tenant_id": "可选，租户 ID（默认 system）",
        "include_directory": "可选，是否附全量空间目录（默认 false）",
    },
    example_params={"username": "admin", "bk_tenant_id": "system", "include_directory": False},
)

BkmCliOpRegistry.register(
    op_id="user-business-scope",
    func_name="bkm_cli.user_business_scope",
    summary="代查指定用户可访问的业务空间（IAM view_business）",
    description=(
        "供 WTB 按提问人确定业务范围。IAM 不可用时报错，调用方应视为无法确认而不是无权限。"
        "op_id 不带 read-/query-/list-/inspect- 前缀，避免被只读 agent 的命令白名单放行后代查任意用户。"
    ),
    capability_level="readonly",
    risk_level="low",
    requires_confirmation=False,
    audit_tags=["iam", "readonly", "space"],
    params_schema={"username": "string", "bk_tenant_id": "string", "include_directory": "boolean"},
    example_params={"username": "admin", "bk_tenant_id": "system", "include_directory": False},
)

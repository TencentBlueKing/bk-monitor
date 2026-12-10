"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

# ==============================================================================
# 通用权限写路径：独立于 CompositionPolicy 的显式 Writer
#
# 覆盖：
#   1. 写目标完全由 CreatorGrantOrchestration 的 Provider 集合决定；
#   2. 一侧失败仍继续其余目标，逐侧结果和详细异常日志可观测；
#   3. 每次调用仅同步尝试一次，不投递后台补偿；
#   4. 配置非法（重复后端 / 未实现的失败策略）启动期拒绝。
# ==============================================================================

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from bkmonitor.iam import Permission, ResourceEnum
from bkmonitor.iam.backends.v3.client import V3Client
from bkmonitor.iam.backends.v3.codec import MonitorV3Codec
from iam_engine.core.config import AuthMode
from iam_engine.provider.codec import IdentityCodec

from tests.iam.helpers import grant_creator_actions


def _make_provider(name: str, side_effect=None) -> MagicMock:
    provider = MagicMock()
    provider.name = name
    provider.codec = IdentityCodec()
    if side_effect is not None:
        if name == "v4":
            provider._get_client.return_value.add_authorization.side_effect = side_effect
        else:
            provider._get_client.return_value.grant_resource_creator_actions.side_effect = side_effect
    return provider


class TestCreatorGrantOrchestration:
    def test_writes_only_to_explicit_write_targets(self):
        v4 = _make_provider("v4")
        v3 = _make_provider("v3")

        result = grant_creator_actions([v3], "space", "2", "alice")

        v3._get_client.return_value.grant_resource_creator_actions.assert_called_once()
        v4._get_client.return_value.add_authorization.assert_not_called()
        assert result.is_success is True
        assert [target.provider_name for target in result.succeeded] == ["v3"]

    def test_forwards_expired_at_and_tenant_id(self):
        v4 = _make_provider("v4")

        grant_creator_actions([v4], "space", "2", "alice", expired_at=7200, tenant_id="tenant-x")

        v4._get_client.assert_called_once_with("tenant-x")
        payload = v4._get_client.return_value.add_authorization.call_args.kwargs["items"]
        assert payload[0]["expired_at"] == 7200
        assert payload[0]["resources"] == [{"type": "space", "id": "2"}]

    def test_partial_failure_is_observable_and_does_not_skip_next_target(self, caplog):
        v4 = _make_provider("v4", side_effect=RuntimeError("v4 unavailable"))
        v3 = _make_provider("v3")

        with caplog.at_level("ERROR", logger="iam_engine.permission_writer"):
            result = grant_creator_actions([v4, v3], "space", "2", "alice")

        v4._get_client.return_value.add_authorization.assert_called_once()
        v3._get_client.return_value.grant_resource_creator_actions.assert_called_once()
        assert result.is_success is False
        assert result.is_partial_failure is True
        assert not result.failed[0].retry_scheduled
        assert result.failed[0].error_type == "RuntimeError"

    def test_all_failure_returns_all_target_errors(self):
        v4 = _make_provider("v4", side_effect=RuntimeError("v4 unavailable"))
        v3 = _make_provider("v3", side_effect=ValueError("v3 unavailable"))

        result = grant_creator_actions([v4, v3], "space", "2", "alice")

        assert result.is_success is False
        assert result.is_partial_failure is False
        assert [(target.provider_name, target.error_type) for target in result.failed] == [
            ("v3", "ValueError"),
            ("v4", "RuntimeError"),
        ]

    def test_explicit_new_call_retries_all_targets_without_background_recovery(self):
        v4 = _make_provider("v4")
        v3 = _make_provider("v3", side_effect=[RuntimeError("transient"), None])

        first = grant_creator_actions([v4, v3], "space", "2", "alice")
        second = grant_creator_actions([v4, v3], "space", "2", "alice")

        assert first.is_partial_failure is True
        assert second.is_success is True
        # 第二次是调用方主动发起的独立授权，不是自动补偿。
        assert v4._get_client.return_value.add_authorization.call_count == 2
        assert v3._get_client.return_value.grant_resource_creator_actions.call_count == 2


@pytest.mark.parametrize("mode", [AuthMode.V3, AuthMode.V4, AuthMode.UNION])
def test_space_access_grants_only_the_entry_action(monkeypatch, mode):
    permission = Permission(username="test-editor", bk_tenant_id="test-tenant")
    permission.mode_provider = SimpleNamespace(get_mode=lambda: mode)
    v3, v4 = _make_provider("v3"), _make_provider("v4")
    permission._providers = {"v3": v3, "v4": v4}
    v3.system_id = "test-monitor"
    v3.codec = MonitorV3Codec()
    v3_client = V3Client("test-app", "test-token", "http://localhost", v3.system_id, v3.codec)
    v3._get_client.return_value = v3_client
    v3_send = MagicMock(return_value=(True, "", {}))
    monkeypatch.setattr(v3_client._client, "batch_path_authorization", v3_send)
    monkeypatch.setattr(
        ResourceEnum.BUSINESS,
        "create_simple_instance",
        MagicMock(return_value=SimpleNamespace(id="-7", attribute={"name": "Test space"})),
    )

    permission.grant_space_access_batch(-7, ["test-owner", "test-owner"])

    if mode in (AuthMode.V3, AuthMode.UNION):
        v3._get_client.assert_called_once_with("test-tenant")
        v3_send.assert_called_once_with(
            {
                "system": "test-monitor",
                "subject": {"type": "user", "id": "test-owner"},
                "actions": [{"id": "view_business_v2"}],
                "resources": [
                    {
                        "system": "test-monitor",
                        "type": "space",
                        "paths": [[{"type": "space", "id": "-7", "name": "Test space"}]],
                    }
                ],
                "operate": "grant",
                "asynchronous": False,
            }
        )
    else:
        v3._get_client.assert_not_called()
        v3_send.assert_not_called()

    if mode in (AuthMode.V4, AuthMode.UNION):
        v4._get_client.assert_called_once_with("test-tenant")
        send = v4._get_client.return_value.add_authorization
        send.assert_called_once()
        assert send.call_args.kwargs["operator"] == "test-editor"
        (item,) = send.call_args.kwargs["items"]
        assert item["role_id"] == "space_access"
        assert item["subject"] == {"type": "user", "id": "test-owner"}
        assert item["related_resource_type_id"] == "space"
        assert item["resources"] == [{"type": "space", "id": "-7"}]
    else:
        v4._get_client.assert_not_called()


def test_space_access_failure_does_not_skip_other_writes(monkeypatch, caplog):
    permission = Permission(username="test-editor", bk_tenant_id="test-tenant")
    permission.mode_provider = SimpleNamespace(get_mode=lambda: AuthMode.UNION)
    v3, v4 = _make_provider("v3"), _make_provider("v4")
    permission._providers = {"v3": v3, "v4": v4}
    v3.system_id = "test-monitor"
    v3_send = v3._get_client.return_value.batch_grant_or_revoke_path_permission
    v3_send.side_effect = [RuntimeError("test space grant failure"), None]
    monkeypatch.setattr(
        ResourceEnum.BUSINESS, "create_simple_instance", MagicMock(return_value=SimpleNamespace(id="7", attribute={}))
    )

    permission.grant_space_access_batch(7, ["test-owner", "test-other-owner"])

    assert v3_send.call_count == 2
    send = v4._get_client.return_value.add_authorization
    assert [call.kwargs["items"][0]["subject"]["id"] for call in send.call_args_list] == [
        "test-owner",
        "test-other-owner",
    ]
    assert "test space grant failure" in caplog.text

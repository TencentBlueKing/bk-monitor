"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from contextlib import ExitStack
from types import SimpleNamespace
from unittest import mock

import pytest
from django.test import override_settings

from apm.core.application_config import ApplicationConfig
from apm.core.platform_config import PlatformConfig
from bkmonitor.utils import nodeman
from core.drf_resource import api
from metadata.models.bk_collector import BkCollectorDeployPolicy, BkCollectorDeployScene
from metadata.models.custom_report.subscription_config import CustomReportSubscription, LogSubscriptionConfig
from metadata.models.ping_server import PingServerSubscriptionConfig

pytestmark = pytest.mark.django_db(databases="__all__")

TENANT = "system"
HOST_BIZ = {101: 2, 102: 2, 201: 3}


def _list_hosts(**kwargs):
    host_ids = kwargs["exact_include_conditions"]["bk_host_id"]
    items = [{"bk_host_id": h, "info": {"bk_biz_id": HOST_BIZ[h]}} for h in host_ids if h in HOST_BIZ]
    return {"total": len(items), "items": items}


@pytest.fixture
def nodeman_v3():
    BkCollectorDeployPolicy._host_biz_cache.clear()
    with ExitStack() as stack:
        mocks = {
            "list_hosts": stack.enter_context(
                mock.patch.object(api.node_man_v3, "list_hosts", side_effect=_list_hosts)
            ),
            "list_deploy_policies": stack.enter_context(
                mock.patch.object(api.node_man_v3, "list_deploy_policies", return_value={"total": 0, "items": []})
            ),
            "create_deploy_policy": stack.enter_context(
                mock.patch.object(api.node_man_v3, "create_deploy_policy", return_value={"deploy_policy_id": 9001})
            ),
            "update_deploy_policy": stack.enter_context(
                mock.patch.object(api.node_man_v3, "update_deploy_policy", return_value={})
            ),
            "execute_deploy_policy": stack.enter_context(
                mock.patch.object(api.node_man_v3, "execute_deploy_policy", return_value={"workflow_id": "wf-1"})
            ),
            "v2_create": stack.enter_context(mock.patch.object(api.node_man, "create_subscription")),
            "v2_update": stack.enter_context(mock.patch.object(api.node_man, "update_subscription")),
            "v2_run": stack.enter_context(mock.patch.object(api.node_man, "run_subscription")),
            "v2_switch": stack.enter_context(mock.patch.object(api.node_man, "switch_subscription")),
        }
        with override_settings(ENABLE_BK_COLLECTOR_NODEMAN_V3=True):
            yield mocks


def _deploy(context=None, host_ids=(101, 102, 201)):
    return BkCollectorDeployPolicy.deploy(
        bk_tenant_id=TENANT,
        scene=BkCollectorDeployScene.APM_PLATFORM,
        resource_key="platform",
        template_name="bk-collector-platform.conf",
        context=context or {"token": "x"},
        bk_host_ids=list(host_ids),
    )


def test_deploy_creates_policy_with_biz_grouped_scopes(nodeman_v3):
    assert _deploy() == 9001

    kwargs = nodeman_v3["create_deploy_policy"].call_args.kwargs
    assert kwargs["bk_tenant_id"] == TENANT
    assert kwargs["name"] == "bkmonitor-collector-apm_platform-platform"
    assert kwargs["specs"] == [
        {
            "type": "specify_plugin_sub_config_template",
            "param": {
                "plugin_name": "bk-collector",
                "config_files_detail": [{"template_name": "bk-collector-platform.conf", "is_main_config": False}],
                "custom_config_context": {"token": "x"},
            },
        }
    ]
    assert kwargs["scopes"] == [
        {"type": "instance", "scope": {"granularity": "host", "bk_biz_id": 2, "instance_ids": [101, 102]}},
        {"type": "instance", "scope": {"granularity": "host", "bk_biz_id": 3, "instance_ids": [201]}},
    ]
    nodeman_v3["execute_deploy_policy"].assert_called_once_with(bk_tenant_id=TENANT, deploy_policy_id=9001)
    nodeman_v3["v2_create"].assert_not_called()

    record = BkCollectorDeployPolicy.objects.get(scene=BkCollectorDeployScene.APM_PLATFORM)
    assert record.deploy_policy_id == 9001
    assert record.bk_host_ids == [101, 102, 201]
    assert record.last_workflow_id == "wf-1"
    assert record.fingerprint


def test_deploy_unchanged_does_not_call_nodeman_again(nodeman_v3):
    _deploy()
    _deploy()

    assert nodeman_v3["create_deploy_policy"].call_count == 1
    nodeman_v3["update_deploy_policy"].assert_not_called()
    assert nodeman_v3["execute_deploy_policy"].call_count == 1
    # 主机所属业务命中缓存
    assert nodeman_v3["list_hosts"].call_count == 1


def test_deploy_updates_when_context_or_hosts_change(nodeman_v3):
    _deploy()
    _deploy(context={"token": "y"})
    _deploy(context={"token": "y"}, host_ids=(101,))

    assert nodeman_v3["update_deploy_policy"].call_count == 2
    last = nodeman_v3["update_deploy_policy"].call_args.kwargs
    assert last["fields"] == {"meta": True, "scopes": True, "enabled": True, "specs": True}
    policy = last["deploy_policies"][0]
    assert policy["deploy_policy_id"] == 9001
    assert policy["specs"][0]["param"]["custom_config_context"] == {"token": "y"}
    assert policy["scopes"] == [
        {"type": "instance", "scope": {"granularity": "host", "bk_biz_id": 2, "instance_ids": [101]}}
    ]
    assert nodeman_v3["execute_deploy_policy"].call_count == 3


def test_deploy_keeps_last_scopes_when_deployed_host_temporarily_missing(nodeman_v3):
    """期望仍是两台，但节点管理暂时只查到一台：保留上次范围，不能让节点管理删掉缺失主机上的子配置"""
    _deploy(host_ids=(101, 102))

    BkCollectorDeployPolicy._host_biz_cache.clear()
    with mock.patch.dict(HOST_BIZ):
        del HOST_BIZ[102]
        assert _deploy(context={"token": "y"}, host_ids=(101, 102)) == 9001

    nodeman_v3["update_deploy_policy"].assert_not_called()
    assert nodeman_v3["execute_deploy_policy"].call_count == 1
    record = BkCollectorDeployPolicy.objects.get(scene=BkCollectorDeployScene.APM_PLATFORM)
    assert record.bk_host_ids == [101, 102]

    # 主机重新查到后，本轮变更正常下发
    BkCollectorDeployPolicy._host_biz_cache.clear()
    _deploy(context={"token": "y"}, host_ids=(101, 102))
    policy = nodeman_v3["update_deploy_policy"].call_args.kwargs["deploy_policies"][0]
    assert policy["scopes"] == [
        {"type": "instance", "scope": {"granularity": "host", "bk_biz_id": 2, "instance_ids": [101, 102]}}
    ]
    assert policy["specs"][0]["param"]["custom_config_context"] == {"token": "y"}


def _remote_policy(deploy_policy_id, instance_ids):
    return {
        "total": 1,
        "items": [
            {
                "deploy_policy_id": deploy_policy_id,
                "meta": {"name": "bkmonitor-collector-apm_platform-platform"},
                "scopes": [
                    {
                        "type": "instance",
                        "scope": {"granularity": "host", "bk_biz_id": 2, "instance_ids": list(instance_ids)},
                    }
                ],
            }
        ],
    }


def test_deploy_keeps_remote_scopes_when_binding_lost_and_host_missing(nodeman_v3):
    """本地绑定丢失、按名称找回既有策略时，本轮目标未解析完整也不能缩小远端范围"""
    nodeman_v3["list_deploy_policies"].return_value = _remote_policy(7, [101, 102])

    with mock.patch.dict(HOST_BIZ):
        del HOST_BIZ[102]
        assert _deploy(host_ids=(101, 102)) == 7

    nodeman_v3["update_deploy_policy"].assert_not_called()
    nodeman_v3["create_deploy_policy"].assert_not_called()
    nodeman_v3["execute_deploy_policy"].assert_not_called()
    record = BkCollectorDeployPolicy.objects.get(scene=BkCollectorDeployScene.APM_PLATFORM)
    assert record.deploy_policy_id == 7  # 找回的策略 ID 写回本地绑定

    # 下一轮两台都可解析：复用同一策略 ID 正常同步
    BkCollectorDeployPolicy._host_biz_cache.clear()
    assert _deploy(host_ids=(101, 102)) == 7
    nodeman_v3["create_deploy_policy"].assert_not_called()
    policy = nodeman_v3["update_deploy_policy"].call_args.kwargs["deploy_policies"][0]
    assert policy["deploy_policy_id"] == 7
    assert policy["scopes"] == [
        {"type": "instance", "scope": {"granularity": "host", "bk_biz_id": 2, "instance_ids": [101, 102]}}
    ]
    nodeman_v3["execute_deploy_policy"].assert_called_once_with(bk_tenant_id=TENANT, deploy_policy_id=7)
    record.refresh_from_db()
    assert record.bk_host_ids == [101, 102]


def test_deploy_keeps_remote_scopes_after_previous_execute_failed(nodeman_v3):
    """上次更新范围后执行失败、本地 bk_host_ids 未记录新范围时，以远端范围判断已下发主机"""
    nodeman_v3["execute_deploy_policy"].side_effect = ValueError("boom")
    with pytest.raises(ValueError):
        _deploy(host_ids=(101, 102))
    nodeman_v3["execute_deploy_policy"].side_effect = None
    record = BkCollectorDeployPolicy.objects.get(scene=BkCollectorDeployScene.APM_PLATFORM)
    assert record.bk_host_ids == []

    # 远端策略已是 [101, 102]（节点管理每小时自动执行可能已按此范围下发）
    nodeman_v3["list_deploy_policies"].return_value = _remote_policy(9001, [101, 102])
    BkCollectorDeployPolicy._host_biz_cache.clear()
    with mock.patch.dict(HOST_BIZ):
        del HOST_BIZ[102]
        assert _deploy(host_ids=(101, 102)) == 9001

    nodeman_v3["update_deploy_policy"].assert_not_called()


def test_deploy_shrinks_when_target_hosts_explicitly_reduced(nodeman_v3):
    """业务明确把目标从两台减为一台：正常收缩范围"""
    _deploy(host_ids=(101, 102))

    BkCollectorDeployPolicy._host_biz_cache.clear()
    _deploy(host_ids=(101,))

    policy = nodeman_v3["update_deploy_policy"].call_args.kwargs["deploy_policies"][0]
    assert policy["scopes"] == [
        {"type": "instance", "scope": {"granularity": "host", "bk_biz_id": 2, "instance_ids": [101]}}
    ]
    record = BkCollectorDeployPolicy.objects.get(scene=BkCollectorDeployScene.APM_PLATFORM)
    assert record.bk_host_ids == [101]


def test_deploy_records_only_resolved_hosts_for_new_unresolved_host(nodeman_v3):
    """从未下发过的主机查不到时先下发可解析主机，本地只记录实际下发的主机"""
    assert _deploy(host_ids=(101, 999)) == 9001

    assert nodeman_v3["create_deploy_policy"].call_args.kwargs["scopes"] == [
        {"type": "instance", "scope": {"granularity": "host", "bk_biz_id": 2, "instance_ids": [101]}}
    ]
    record = BkCollectorDeployPolicy.objects.get(scene=BkCollectorDeployScene.APM_PLATFORM)
    assert record.bk_host_ids == [101]

    # 999 仍查不到，不会被当作已下发主机丢失而阻塞，也不会重复变更
    _deploy(host_ids=(101, 999))
    nodeman_v3["update_deploy_policy"].assert_not_called()


def test_deploy_recovers_existing_policy_by_name(nodeman_v3):
    nodeman_v3["list_deploy_policies"].return_value = {
        "total": 1,
        "items": [{"deploy_policy_id": 7, "meta": {"name": "bkmonitor-collector-apm_platform-platform"}}],
    }
    assert _deploy() == 7

    nodeman_v3["create_deploy_policy"].assert_not_called()
    assert nodeman_v3["update_deploy_policy"].call_args.kwargs["deploy_policies"][0]["deploy_policy_id"] == 7


def test_deploy_skips_without_target_hosts(nodeman_v3):
    assert _deploy(host_ids=()) is None
    assert _deploy(host_ids=(999,)) is None  # 节点管理里查不到的主机

    nodeman_v3["create_deploy_policy"].assert_not_called()
    nodeman_v3["execute_deploy_policy"].assert_not_called()


def test_execute_failure_keeps_policy_id_and_retries(nodeman_v3):
    nodeman_v3["execute_deploy_policy"].side_effect = ValueError("boom")
    with pytest.raises(ValueError):
        _deploy()

    record = BkCollectorDeployPolicy.objects.get(scene=BkCollectorDeployScene.APM_PLATFORM)
    assert record.deploy_policy_id == 9001
    assert record.fingerprint == ""

    nodeman_v3["execute_deploy_policy"].side_effect = None
    _deploy()
    assert nodeman_v3["create_deploy_policy"].call_count == 1
    assert nodeman_v3["update_deploy_policy"].call_count == 1


def test_execute_failure_after_update_clears_fingerprint(nodeman_v3):
    _deploy()
    record = BkCollectorDeployPolicy.objects.get(scene=BkCollectorDeployScene.APM_PLATFORM)
    last_workflow_id = record.last_workflow_id
    assert record.fingerprint

    nodeman_v3["execute_deploy_policy"].side_effect = ValueError("boom")
    with pytest.raises(ValueError):
        _deploy(context={"token": "changed"})

    # 节点管理中的策略已更新但执行提交失败：指纹置空，任务 ID 仍是上一轮的
    record.refresh_from_db()
    assert nodeman_v3["update_deploy_policy"].call_count == 1
    assert record.fingerprint == ""
    assert record.last_workflow_id == last_workflow_id

    # 下一轮刷新按指纹不一致重试
    nodeman_v3["execute_deploy_policy"].side_effect = None
    _deploy(context={"token": "changed"})
    record.refresh_from_db()
    assert record.fingerprint
    assert nodeman_v3["update_deploy_policy"].call_count == 2


def test_withdraw_clears_scopes_and_keeps_specs(nodeman_v3):
    _deploy()
    record = BkCollectorDeployPolicy.objects.get(scene=BkCollectorDeployScene.APM_PLATFORM)
    record.withdraw()
    record.withdraw()

    assert nodeman_v3["update_deploy_policy"].call_count == 1
    kwargs = nodeman_v3["update_deploy_policy"].call_args.kwargs
    assert kwargs["fields"]["specs"] is False
    assert "specs" not in kwargs["deploy_policies"][0]
    assert kwargs["deploy_policies"][0]["scopes"] == []
    record.refresh_from_db()
    assert record.bk_host_ids == []


def test_custom_report_uses_v3_per_data_id(nodeman_v3):
    with mock.patch.object(BkCollectorDeployPolicy, "deploy") as deploy:
        CustomReportSubscription.create_subscription(
            bk_tenant_id=TENANT,
            bk_biz_id=2,
            data_id_configs=[({"bk_data_id": 1001, "token": "a"}, "json"), ({"bk_data_id": 1002}, "prometheus")],
            bk_host_ids=[101],
        )

    assert [call.kwargs["resource_key"] for call in deploy.call_args_list] == ["2-1001", "2-1002"]
    assert [call.kwargs["template_name"] for call in deploy.call_args_list] == [
        "bk-collector-report-v2.conf",
        "bk-collector-application.conf",
    ]
    assert deploy.call_args_list[0].kwargs["context"] == {"bk_biz_id": 2, "bk_data_id": 1001, "token": "a"}
    nodeman_v3["v2_create"].assert_not_called()
    assert not CustomReportSubscription.objects.exists()


def test_ping_server_v3_deploys_per_proxy_and_withdraws_unused(nodeman_v3):
    target_hosts = [{"bk_host_id": 101, "bk_biz_id": 2, "ip": "127.0.0.1", "ipv6": ""}]
    items = {101: [{"target_ip": "127.0.0.1", "target_cloud_id": 0}]}
    PingServerSubscriptionConfig.create_subscription(TENANT, 0, items, target_hosts, "bk-collector")

    kwargs = nodeman_v3["create_deploy_policy"].call_args.kwargs
    assert kwargs["name"] == "bkmonitor-collector-ping_server-cloud0-host101"
    param = kwargs["specs"][0]["param"]
    assert param["config_files_detail"] == [{"template_name": "bkmonitorproxy_ping.conf", "is_main_config": False}]
    context = param["custom_config_context"]
    assert context["server_host_id"] == "{{ cmdb_instance.host.bk_host_id }}"
    assert context["ip_to_items"] == {"101": items[101]}
    assert not PingServerSubscriptionConfig.objects.exists()

    # Proxy 下线后清空该策略范围
    PingServerSubscriptionConfig.create_subscription(TENANT, 0, {}, [], "bk-collector")
    withdraw = nodeman_v3["update_deploy_policy"].call_args.kwargs["deploy_policies"][0]
    assert withdraw["scopes"] == []
    nodeman_v3["v2_create"].assert_not_called()
    nodeman_v3["v2_run"].assert_not_called()


def test_v2_chain_untouched_when_disabled(nodeman_v3):
    nodeman_v3["v2_create"].return_value = {"subscription_id": 1}
    with override_settings(ENABLE_BK_COLLECTOR_NODEMAN_V3=False):
        CustomReportSubscription.create_subscription(
            bk_tenant_id=TENANT, bk_biz_id=2, data_id_configs=[({"bk_data_id": 1001}, "json")], bk_host_ids=[101]
        )

    nodeman_v3["v2_create"].assert_called_once()
    nodeman_v3["create_deploy_policy"].assert_not_called()
    assert not BkCollectorDeployPolicy.objects.exists()


def test_custom_report_task_skips_v2_version_gate(nodeman_v3):
    from metadata.task import custom_report

    with (
        mock.patch.object(api.node_man, "plugin_info") as plugin_info,
        mock.patch.object(api.bk_login, "list_tenant", return_value=[{"id": TENANT}]),
        mock.patch.object(CustomReportSubscription, "refresh_collector_custom_conf") as refresh,
    ):
        custom_report.refresh_custom_report_2_node_man()

    plugin_info.assert_not_called()
    refresh.assert_called_once_with(bk_tenant_id=TENANT, bk_biz_id=None, check_lease=None)


def test_host_queries_follow_collector_switch(nodeman_v3):
    with override_settings(ENABLE_NODEMAN_V3=False, ENABLE_BK_COLLECTOR_NODEMAN_V3=True):
        assert nodeman.get_host_queries() is nodeman._v3_hosts
    with override_settings(ENABLE_NODEMAN_V3=False, ENABLE_BK_COLLECTOR_NODEMAN_V3=False):
        assert nodeman.get_host_queries() is nodeman._v2_hosts


class _V2NodeManCalled(BaseException):
    """继承 BaseException，避免被业务代码里的 except Exception 吞掉"""


class _ForbiddenV2NodeMan:
    def __getattr__(self, name):
        raise _V2NodeManCalled(f"api.node_man.{name} (NodeMan V2) must not be used when bk-collector V3 is enabled")


def test_v3_delivery_never_touches_v2_nodeman_api(nodeman_v3):
    """开启 V3 后，五个下发场景都不能再访问节点管理 V2 接口（含查询类接口）"""
    with mock.patch.object(api, "node_man", new=_ForbiddenV2NodeMan()):
        PlatformConfig.deploy_to_nodeman(TENANT, {"token": "x"}, [101])

        application = ApplicationConfig.__new__(ApplicationConfig)
        application._application = SimpleNamespace(bk_biz_id=2, app_name="app")
        application.deploy(TENANT, {"token": "x"}, [101])

        CustomReportSubscription.create_subscription(
            bk_tenant_id=TENANT, bk_biz_id=2, data_id_configs=[({"bk_data_id": 1001}, "json")], bk_host_ids=[101]
        )
        LogSubscriptionConfig.deploy(
            TENANT, SimpleNamespace(bk_biz_id=2, log_group_name="log_group"), {"log_data_id": 1}, [101]
        )
        PingServerSubscriptionConfig.create_subscription(
            TENANT,
            0,
            {101: [{"target_ip": "127.0.0.1", "target_cloud_id": 0}]},
            [{"bk_host_id": 101, "bk_biz_id": 2, "ip": "127.0.0.1", "ipv6": ""}],
            "bk-collector",
        )

    scenes = set(BkCollectorDeployPolicy.objects.values_list("scene", flat=True))
    assert scenes == {
        BkCollectorDeployScene.APM_PLATFORM,
        BkCollectorDeployScene.APM_APPLICATION,
        BkCollectorDeployScene.CUSTOM_REPORT,
        BkCollectorDeployScene.CUSTOM_LOG,
        BkCollectorDeployScene.PING_SERVER,
    }


def _policy(scene, resource_key, deploy_policy_id, last_workflow_id="", host_ids=(), fingerprint="applied"):
    # 默认模拟已成功执行过的策略（执行成功后才写入指纹）
    return BkCollectorDeployPolicy.objects.create(
        bk_tenant_id=TENANT,
        scene=scene,
        resource_key=resource_key,
        policy_name=BkCollectorDeployPolicy.build_policy_name(scene, resource_key),
        deploy_policy_id=deploy_policy_id,
        last_workflow_id=last_workflow_id,
        bk_host_ids=list(host_ids),
        fingerprint=fingerprint,
    )


def test_execute_in_batches_waits_between_batches(nodeman_v3):
    policies = [_policy(BkCollectorDeployScene.CUSTOM_REPORT, f"0-{i}", 100 + i) for i in range(5)]
    waits = []

    with mock.patch("metadata.models.bk_collector.time.sleep") as sleep:
        with BkCollectorDeployPolicy.execute_in_batches(2, 5, on_wait=lambda n, s: waits.append((n, s))):
            for policy in policies:
                policy.execute()
        # 上下文外不分批
        policies[0].execute()

    # 5 条分 3 批：第 3、5 条执行前各等待一次，最后一批之后不再等待
    assert sleep.call_args_list == [mock.call(5), mock.call(5)]
    assert waits == [(2, 5), (4, 5)]
    assert nodeman_v3["execute_deploy_policy"].call_count == 6


def test_execute_in_batches_disabled_when_batch_size_zero(nodeman_v3):
    policies = [_policy(BkCollectorDeployScene.CUSTOM_REPORT, f"0-{i}", 100 + i) for i in range(3)]

    with mock.patch("metadata.models.bk_collector.time.sleep") as sleep:
        with BkCollectorDeployPolicy.execute_in_batches(0, 5):
            for policy in policies:
                policy.execute()

    sleep.assert_not_called()
    assert nodeman_v3["execute_deploy_policy"].call_count == 3


class FakeNodemgr:
    """内存中的节点管理：任务提交后立即结束，子配置只写入有 V3 进程且缺失该子配置的主机"""

    def __init__(self):
        self.v2: dict[int, str] = {}
        self.v3: dict[int, str] = {}
        self.configs: dict[int, set[int]] = {}
        # (步骤, 主机) -> 操作最终状态，未设置时操作成功
        self.failures: dict[tuple[str, int], str] = {}
        self.workflows: dict[str, dict] = {}
        self.calls: list[tuple[str, list[int]]] = []

    @staticmethod
    def _page(items, key="items"):
        return {"total": len(items), key: items}

    def _processes(self, statuses, exact_include_conditions):
        host_ids = exact_include_conditions.get("bk_host_id") or list(statuses)
        return self._page(
            [
                {
                    "bk_host_id": host_id,
                    "bk_biz_id": 2,
                    "process_info": {"status": statuses[host_id], "auto_start": statuses[host_id] == "running"},
                }
                for host_id in host_ids
                if host_id in statuses
            ]
        )

    def list_v2_processes(self, bk_tenant_id, page, exact_include_conditions):
        return self._processes(self.v2, exact_include_conditions)

    def list_processes(self, bk_tenant_id, page, exact_include_conditions):
        return self._processes(self.v3, exact_include_conditions)

    def _plugin_workflow(self, step, host_ids, apply, action_name=None):
        workflow_id = f"wf-{len(self.workflows) + 1}"
        operations = []
        for host_id in host_ids:
            state = self.failures.get((step, host_id), "success")
            # 操作结束时停在的动作名，默认与步骤同名
            action = action_name(host_id) if action_name else step
            if state == "success":
                apply(host_id)
            operations.append(
                {
                    "plugin_deployment_info": {"bk_host_id": host_id},
                    "latest_oper_inst_brief_data": {
                        "life_cycle": {"state": state},
                        "latest_action_inst_brief_data": {"name": action},
                    },
                }
            )
        success = all(op["latest_oper_inst_brief_data"]["life_cycle"]["state"] == "success" for op in operations)
        self.workflows[workflow_id] = {
            "workflow_id": workflow_id,
            "status": "success" if success else "failed",
            "operations": operations,
        }
        self.calls.append((step, list(host_ids)))
        return {"workflow_id": workflow_id}

    def install_plugin_no_start(self, bk_tenant_id, plugin):
        return self._plugin_workflow("install", [p["bk_host_id"] for p in plugin], self._set_v3("stopped"))

    def stop_plugin_v2(self, bk_tenant_id, plugin):
        # 与节点管理一致：GSE 上 V2 未运行时直接结束任务，操作停在提前结束的动作上
        return self._plugin_workflow(
            "stop_v2",
            [p["bk_host_id"] for p in plugin],
            self._set_v2("stopped"),
            action_name=lambda host_id: (
                "stop_v2" if self.v2.get(host_id) == "running" else "finish_if_plugin_process_not_alive_v2"
            ),
        )

    def start_plugin(self, bk_tenant_id, plugin):
        return self._plugin_workflow("start", [p["bk_host_id"] for p in plugin], self._set_v3("running"))

    def _set_v2(self, status):
        # 节点管理按 GSE 实际状态停止 V2，只更新已有记录，不会新建记录
        return lambda host_id: host_id in self.v2 and self.v2.__setitem__(host_id, status)

    def _set_v3(self, status):
        return lambda host_id: self.v3.__setitem__(host_id, status)

    def execute_deploy_policy(self, bk_tenant_id, deploy_policy_id):
        policy = BkCollectorDeployPolicy.objects.get(deploy_policy_id=deploy_policy_id)
        # 与节点管理一致：只给有 V3 进程且子配置缺失的主机下发，已存在且无变化的不重复下发
        host_ids = [
            host_id
            for host_id in policy.bk_host_ids
            if host_id in self.v3 and deploy_policy_id not in self.configs.get(host_id, set())
        ]
        child = self._plugin_workflow(
            "sub_config", host_ids, lambda host_id: self.configs.setdefault(host_id, set()).add(deploy_policy_id)
        )
        parent_id = f"dp-{len(self.workflows) + 1}"
        self.workflows[parent_id] = {
            "workflow_id": parent_id,
            "status": "success",
            "children": [{"type": "plugin", "workflow_id": child["workflow_id"]}],
        }
        return {"workflow_id": parent_id}

    def list_workflows(self, bk_tenant_id, page, exact_include_conditions):
        return self._page([self.workflows[w] for w in exact_include_conditions["workflow_id"] if w in self.workflows])

    def list_plugin_workflow_operations(self, bk_tenant_id, page, workflow_id, exact_include_conditions):
        host_ids = exact_include_conditions["bk_host_id"]
        operations = self.workflows[workflow_id]["operations"]
        return self._page(
            [op for op in operations if op["plugin_deployment_info"]["bk_host_id"] in host_ids], key="operations"
        )

    def list_plugin_config_files(self, bk_tenant_id, bk_host_id, plugin_name):
        items = [{"name": "bk-collector.conf", "set": "default", "is_main_config": True}]
        # 文件名格式随节点管理版本不同，策略以 set 字段为准
        items += [
            {
                "name": f"bk-collector-platform_deploy_{policy_id}"
                + (f"_host_{bk_host_id}" if policy_id % 2 else "")
                + ".conf",
                "set": f"deploy_policy_{policy_id}",
                "is_main_config": False,
            }
            for policy_id in sorted(self.configs.get(bk_host_id, set()))
        ]
        return {"items": items}


@pytest.fixture
def nodemgr(nodeman_v3):
    fake = FakeNodemgr()
    apis = {
        "list_v2_processes": fake.list_v2_processes,
        "list_processes": fake.list_processes,
        "install_plugin_no_start": fake.install_plugin_no_start,
        "stop_plugin_v2": fake.stop_plugin_v2,
        "start_plugin": fake.start_plugin,
        "list_plugin_workflows": fake.list_workflows,
        "list_deploy_policy_workflows": fake.list_workflows,
        "list_plugin_workflow_operations": fake.list_plugin_workflow_operations,
        "list_plugin_config_files": fake.list_plugin_config_files,
    }
    with ExitStack() as stack:
        for name, side_effect in apis.items():
            stack.enter_context(mock.patch.object(api.node_man_v3, name, side_effect=side_effect))
        nodeman_v3["execute_deploy_policy"].side_effect = fake.execute_deploy_policy
        yield fake


@pytest.fixture
def refresh_entries():
    with ExitStack() as stack:
        yield {
            "list_tenant": stack.enter_context(
                mock.patch.object(api.bk_login, "list_tenant", return_value=[{"id": TENANT}])
            ),
            "platform": stack.enter_context(mock.patch.object(PlatformConfig, "refresh")),
            "custom_report": stack.enter_context(
                mock.patch.object(CustomReportSubscription, "refresh_collector_custom_conf")
            ),
            "ping_server": stack.enter_context(mock.patch("metadata.task.ping_server.refresh_ping_conf")),
        }


def _upgrade(*args, tenant=TENANT):
    from io import StringIO

    from django.core.management import call_command

    out = StringIO()
    tenant_args = ["--bk_tenant_id", tenant] if tenant else []
    call_command("upgrade_bk_collector_nodeman_v3", *tenant_args, *args, stdout=out, stderr=out)
    return out.getvalue()


def test_upgrade_dry_run_only_prints_plan(nodeman_v3, nodemgr, refresh_entries):
    _policy(BkCollectorDeployScene.APM_PLATFORM, "platform", 1, host_ids=[101, 201])
    nodemgr.v2.update({101: "running", 102: "running"})
    nodemgr.v3[201] = "running"

    out = _upgrade("--refresh")

    assert nodemgr.calls == []
    nodeman_v3["execute_deploy_policy"].assert_not_called()
    refresh_entries["platform"].assert_not_called()
    assert "host=101 biz=2 v2=running v3=- policies={'apm_platform': 1} action=upgrade" in out
    assert "host=102 biz=2 v2=running v3=- policies={} action=skip no deploy policy covers this host" in out
    assert "host=201 biz=2 v2=- v3=running policies={'apm_platform': 1} action=sub_config" in out
    assert "dry run only" in out


def test_upgrade_delivers_sub_configs_before_switching_v2_to_v3(nodeman_v3, nodemgr):
    _policy(BkCollectorDeployScene.APM_PLATFORM, "platform", 1, host_ids=[101, 201])
    _policy(BkCollectorDeployScene.CUSTOM_REPORT, "2-1001", 2, host_ids=[101])
    nodemgr.v2.update({101: "running", 102: "running"})
    nodemgr.v3[201] = "running"

    out = _upgrade("--confirm")

    # 先装 V3 不启动，子配置写入后才停 V2、拉起 V3；不在任何策略内的 102 不动
    assert nodemgr.calls == [
        ("install", [101]),
        ("sub_config", [101, 201]),
        ("sub_config", [101]),
        ("stop_v2", [101]),
        ("start", [101]),
    ]
    assert nodemgr.v2 == {101: "stopped", 102: "running"}
    assert nodemgr.v3 == {101: "running", 201: "running"}
    assert nodemgr.configs == {101: {1, 2}, 201: {1}}
    assert "host=101 biz=2 v2=stopped v3=running" in out
    assert "upgraded: V2 stopped, V3 started" in out
    assert "sub configs ensured" in out


def test_upgrade_prepare_only_keeps_v2_running_then_resumes(nodeman_v3, nodemgr):
    _policy(BkCollectorDeployScene.APM_PLATFORM, "platform", 1, host_ids=[101])
    nodemgr.v2[101] = "running"

    out = _upgrade("--confirm", "--prepare_only", "--bk_host_ids", "101")

    # 只装 V3 不启动并写入子配置，V2 不动
    assert nodemgr.calls == [("install", [101]), ("sub_config", [101])]
    assert nodemgr.v2 == {101: "running"}
    assert nodemgr.v3 == {101: "stopped"}
    assert nodemgr.configs == {101: {1}}
    assert "prepared: V3 stopped with sub configs, V2 not touched" in out

    # 对比完成后去掉 --prepare_only 重跑：不重装，子配置已齐不再执行策略，直接切换
    nodemgr.calls.clear()
    nodeman_v3["execute_deploy_policy"].reset_mock()
    out = _upgrade("--confirm", "--bk_host_ids", "101")
    assert nodeman_v3["execute_deploy_policy"].call_count == 0
    assert nodemgr.calls == [("stop_v2", [101]), ("start", [101])]
    assert nodemgr.v2 == {101: "stopped"}
    assert nodemgr.v3 == {101: "running"}
    assert "upgraded: V2 stopped, V3 started" in out


def test_upgrade_keeps_v2_running_until_sub_configs_ready(nodeman_v3, nodemgr):
    from django.core.management import CommandError

    _policy(BkCollectorDeployScene.APM_PLATFORM, "platform", 1, host_ids=[101])
    nodemgr.v2[101] = "running"
    nodemgr.failures[("sub_config", 101)] = "failed"

    with pytest.raises(CommandError):
        _upgrade("--confirm")
    assert nodemgr.calls == [("install", [101]), ("sub_config", [101])]
    assert nodemgr.v2 == {101: "running"}
    assert nodemgr.v3 == {101: "stopped"}

    # 重跑时不重装 V3，从子配置继续
    nodemgr.failures.clear()
    nodemgr.calls.clear()
    _upgrade("--confirm")
    assert nodemgr.calls == [("sub_config", [101]), ("stop_v2", [101]), ("start", [101])]
    assert nodemgr.v3 == {101: "running"}


def test_upgrade_only_executes_policies_missing_on_hosts(nodeman_v3, nodemgr):
    for deploy_policy_id in (1, 2, 3):
        _policy(BkCollectorDeployScene.APM_APPLICATION, f"2-app{deploy_policy_id}", deploy_policy_id, host_ids=[101])
    nodemgr.v2[101] = "running"
    nodemgr.v3[101] = "stopped"
    nodemgr.configs[101] = {1, 2}

    out = _upgrade("--confirm", "--prepare_only")

    # 已有子配置的策略不重复执行，只补齐缺失的
    assert [c.kwargs["deploy_policy_id"] for c in nodeman_v3["execute_deploy_policy"].call_args_list] == [3]
    assert nodemgr.configs == {101: {1, 2, 3}}
    assert "[sub_config] 2/3 sub configs already delivered" in out


def test_upgrade_retries_transient_query_errors(nodeman_v3, nodemgr):
    _policy(BkCollectorDeployScene.APM_PLATFORM, "platform", 1, host_ids=[101])
    nodemgr.v2[101] = "running"
    list_operations = api.node_man_v3.list_plugin_workflow_operations.side_effect
    errors = iter([RuntimeError("502 Bad Gateway"), RuntimeError("504 Gateway Timeout")])

    def flaky(**kwargs):
        error = next(errors, None)
        if error:
            raise error
        return list_operations(**kwargs)

    api.node_man_v3.list_plugin_workflow_operations.side_effect = flaky
    with mock.patch("apm.management.commands.upgrade_bk_collector_nodeman_v3.time.sleep") as sleep:
        out = _upgrade("--confirm", "--prepare_only")

    # 只读查询临时失败后重试成功，不中断升级
    assert [c.args[0] for c in sleep.call_args_list if c.args[0] != 5] == [10, 20]
    assert nodemgr.v3 == {101: "stopped"}
    assert nodemgr.configs == {101: {1}}
    assert "prepared: V3 stopped with sub configs, V2 not touched" in out


def test_upgrade_resumes_start_after_v2_stopped(nodeman_v3, nodemgr):
    from django.core.management import CommandError

    _policy(BkCollectorDeployScene.APM_PLATFORM, "platform", 1, host_ids=[101])
    nodemgr.v2[101] = "running"
    nodemgr.failures[("start", 101)] = "failed"

    with pytest.raises(CommandError):
        _upgrade("--confirm")
    nodemgr.failures.clear()
    nodemgr.calls.clear()

    out = _upgrade("--confirm")
    assert nodemgr.calls == [("stop_v2", [101]), ("start", [101])]
    assert nodemgr.v3 == {101: "running"}
    assert "upgraded: V2 stopped, V3 started" in out


def test_upgrade_stops_next_host_batches_after_failure_then_resumes(nodeman_v3, nodemgr):
    from django.core.management import CommandError

    _policy(BkCollectorDeployScene.APM_PLATFORM, "platform", 1, host_ids=[101, 102, 103])
    nodemgr.v2.update({101: "running", 102: "running", 103: "running"})
    nodemgr.failures[("stop_v2", 102)] = "failed"

    with pytest.raises(CommandError):
        _upgrade("--confirm", "--host_batch_size", "2")

    # 第一批 101 成功、102 失败，第二批 103 不执行，V2 保持运行
    assert nodemgr.v2 == {101: "stopped", 102: "running", 103: "running"}
    assert nodemgr.v3 == {101: "running", 102: "stopped"}
    assert nodemgr.configs == {101: {1}, 102: {1}}

    # 修复后重跑：101 已完成只核对子配置，102 从 stop_v2 续跑，103 从安装开始
    nodemgr.failures.clear()
    nodemgr.calls.clear()
    nodeman_v3["execute_deploy_policy"].reset_mock()
    out = _upgrade("--confirm", "--host_batch_size", "2")
    assert nodemgr.calls == [
        ("stop_v2", [102]),
        ("start", [102]),
        ("install", [103]),
        ("sub_config", [103]),
        ("stop_v2", [103]),
        ("start", [103]),
    ]
    assert nodemgr.v3 == {101: "running", 102: "running", 103: "running"}
    assert "[host batch 2/2] hosts: [103]" in out


def test_upgrade_reexecutes_policy_when_latest_execution_failed_on_host(nodeman_v3, nodemgr):
    # 策略刚被刷新，最近一次执行在 101 上失败：主机上已有的同名子配置可能还是旧内容
    _policy(BkCollectorDeployScene.APM_PLATFORM, "platform", 1, last_workflow_id="dp-latest", host_ids=[101])
    nodemgr.workflows["wf-latest"] = {
        "workflow_id": "wf-latest",
        "status": "partial_failed",
        "operations": [
            {
                "plugin_deployment_info": {"bk_host_id": 101},
                "latest_oper_inst_brief_data": {
                    "life_cycle": {"state": "failed"},
                    "latest_action_inst_brief_data": {"name": "sub_config"},
                },
            }
        ],
    }
    nodemgr.workflows["dp-latest"] = {
        "workflow_id": "dp-latest",
        "status": "success",
        "children": [{"type": "plugin", "workflow_id": "wf-latest"}],
    }
    nodemgr.v2[101] = "running"
    nodemgr.v3[101] = "stopped"
    nodemgr.configs[101] = {1}

    out = _upgrade("--confirm")

    # 停 V2 之前重新执行该策略并核对
    assert [c.kwargs["deploy_policy_id"] for c in nodeman_v3["execute_deploy_policy"].call_args_list] == [1]
    assert "1/1 sub configs already delivered, 1 need re-execution" in out
    assert [step for step, _ in nodemgr.calls] == ["sub_config", "stop_v2", "start"]
    assert nodemgr.v3 == {101: "running"}


def test_upgrade_keeps_v2_until_updated_policy_executed(nodeman_v3, nodemgr):
    from django.core.management import CommandError

    # 策略在节点管理已更新但执行提交失败：上一轮执行成功、主机上的同名子配置都是旧内容
    _policy(
        BkCollectorDeployScene.APM_PLATFORM, "platform", 1, last_workflow_id="dp-old", host_ids=[101], fingerprint=""
    )
    nodemgr.workflows["wf-old"] = {
        "workflow_id": "wf-old",
        "status": "success",
        "operations": [
            {
                "plugin_deployment_info": {"bk_host_id": 101},
                "latest_oper_inst_brief_data": {
                    "life_cycle": {"state": "success"},
                    "latest_action_inst_brief_data": {"name": "sub_config"},
                },
            }
        ],
    }
    nodemgr.workflows["dp-old"] = {
        "workflow_id": "dp-old",
        "status": "success",
        "children": [{"type": "plugin", "workflow_id": "wf-old"}],
    }
    nodemgr.v2[101] = "running"
    nodemgr.v3[101] = "stopped"
    nodemgr.configs[101] = {1}

    # 本轮重新执行仍提交失败：不停 V2
    nodeman_v3["execute_deploy_policy"].side_effect = ValueError("boom")
    with pytest.raises(CommandError):
        _upgrade("--confirm")
    assert [step for step, _ in nodemgr.calls] == []
    assert nodemgr.v2 == {101: "running"}

    # 重新执行成功并核对后才切换
    nodeman_v3["execute_deploy_policy"].side_effect = nodemgr.execute_deploy_policy
    out = _upgrade("--confirm")
    assert "1/1 sub configs already delivered, 1 need re-execution" in out
    assert [step for step, _ in nodemgr.calls] == ["sub_config", "stop_v2", "start"]
    assert nodemgr.v3 == {101: "running"}


def test_upgrade_warns_when_stop_v2_skipped_as_v2_not_running(nodeman_v3, nodemgr):
    # GSE 上 V2 未运行时节点管理直接结束 stop_v2，未托管的遗留进程也会如此，需提示上机确认
    _policy(BkCollectorDeployScene.APM_PLATFORM, "platform", 1, host_ids=[101])

    out = _upgrade("--confirm")

    assert nodemgr.v3 == {101: "running"}
    assert "upgraded: V2 stopped, V3 started WARN: GSE reported V2 not running" in out


def test_upgrade_keeps_recovery_info_when_interrupted_after_stop_v2(nodeman_v3, nodemgr):
    from io import StringIO

    from django.core.management import CommandError, call_command

    _policy(BkCollectorDeployScene.APM_PLATFORM, "platform", 1, host_ids=[101, 102])
    nodemgr.v2.update({101: "running", 102: "running"})
    list_v2_processes = api.node_man_v3.list_v2_processes.side_effect

    def list_v2_after_stop(**kwargs):
        # stop_v2 成功后核对 V2 状态的查询持续失败
        if any(step == "stop_v2" for step, _ in nodemgr.calls):
            raise RuntimeError("502 Bad Gateway")
        return list_v2_processes(**kwargs)

    api.node_man_v3.list_v2_processes.side_effect = list_v2_after_stop
    out = StringIO()
    with mock.patch("apm.management.commands.upgrade_bk_collector_nodeman_v3.time.sleep"):
        with pytest.raises(CommandError):
            call_command(
                "upgrade_bk_collector_nodeman_v3",
                "--bk_tenant_id",
                TENANT,
                "--confirm",
                "--host_batch_size",
                "1",
                stdout=out,
                stderr=out,
            )

    # 不中断结果输出：标出断数主机、最后确认的步骤和任务 ID，后续批次不执行
    output = out.getvalue()
    assert nodemgr.v2 == {101: "stopped", 102: "running"}
    assert "host=101" in output and "FAILED: V2 STOPPED BUT V3 NOT RUNNING, interrupted after stop_v2" in output
    assert "[last confirmed: stop_v2; workflows: install_no_start=wf-1, stop_v2=wf-4]" in output
    assert "not executed: previous host batch failed" in output


def test_upgrade_reports_data_gap_when_v3_start_fails(nodeman_v3, nodemgr):
    from io import StringIO

    from django.core.management import CommandError, call_command

    _policy(BkCollectorDeployScene.APM_PLATFORM, "platform", 1, host_ids=[101])
    nodemgr.v2[101] = "running"
    nodemgr.failures[("start", 101)] = "failed"

    out = StringIO()
    with pytest.raises(CommandError):
        call_command("upgrade_bk_collector_nodeman_v3", "--bk_tenant_id", TENANT, "--confirm", stdout=out)
    assert "FAILED: V2 STOPPED BUT V3 NOT RUNNING, start workflow" in out.getvalue()


def test_upgrade_hosts_of_policies_without_v2_process_records(nodeman_v3, nodemgr):
    """目标主机以监控策略为准，节点管理没有 V2 进程记录（数据未迁移）时照常升级"""
    _policy(BkCollectorDeployScene.CUSTOM_REPORT, "2-1001", 1, host_ids=[101])

    out = _upgrade("--confirm", "--bk_host_ids", "101")

    assert nodemgr.calls == [("install", [101]), ("sub_config", [101]), ("stop_v2", [101]), ("start", [101])]
    assert nodemgr.v2 == {}
    assert nodemgr.v3 == {101: "running"}
    assert "upgraded: V2 stopped, V3 started" in out


def test_command_refresh_runs_scenes_of_each_tenant(nodeman_v3, nodemgr, refresh_entries):
    _upgrade("--refresh", "--confirm", tenant=None)

    refresh_entries["list_tenant"].assert_called_once()
    refresh_entries["platform"].assert_called_once_with(TENANT)
    refresh_entries["custom_report"].assert_called_once_with(bk_tenant_id=TENANT, deploy_targets=("node_man",))
    refresh_entries["ping_server"].assert_called_once_with("bk-collector", bk_tenant_id=TENANT)


@pytest.mark.parametrize(
    "multi_tenant,expected,unexpected",
    [
        (True, ["===== tenant system", "[refresh] apm_platform system done"], []),
        (False, ["[refresh] apm_platform done", "[refresh] ping_server done"], ["===== tenant", "system"]),
    ],
)
def test_command_shows_tenant_only_in_multi_tenant_mode(
    nodeman_v3, nodemgr, refresh_entries, multi_tenant, expected, unexpected
):
    with override_settings(ENABLE_MULTI_TENANT_MODE=multi_tenant):
        out = _upgrade("--refresh", "--confirm", tenant=None)

    # 只影响输出，单租户内部仍按默认租户执行
    refresh_entries["platform"].assert_called_once_with(TENANT)
    for text in expected:
        assert text in out
    for text in unexpected:
        assert text not in out


def test_command_refuses_when_v3_disabled(nodeman_v3):
    from django.core.management import CommandError, call_command

    with override_settings(ENABLE_BK_COLLECTOR_NODEMAN_V3=False), pytest.raises(CommandError):
        call_command("upgrade_bk_collector_nodeman_v3", "--refresh", "--confirm")
    nodeman_v3["execute_deploy_policy"].assert_not_called()


@pytest.mark.parametrize(
    "args",
    [
        ["--batch_size", "-1"],
        ["--host_batch_size", "-1"],
        ["--timeout", "0"],
        ["--bk_host_ids", "101"],
        ["--bk_host_ids", "a"],
    ],
)
def test_command_rejects_invalid_args(nodeman_v3, args):
    from django.core.management import CommandError, call_command

    with pytest.raises(CommandError):
        call_command("upgrade_bk_collector_nodeman_v3", *args)
    nodeman_v3["execute_deploy_policy"].assert_not_called()


def test_command_refresh_ping_server_only_touches_given_tenant(nodeman_v3, nodemgr):
    """指定租户 A 刷新 PingServer 时，不能创建、更新或撤回租户 B 的策略"""
    from api.cmdb.define import Host
    from metadata.task.ping_server import refresh_ping_conf

    def host(bk_host_id, bk_biz_id, ip):
        return Host({"bk_host_id": bk_host_id, "bk_biz_id": bk_biz_id, "bk_cloud_id": 0, "bk_host_innerip": ip})

    tenant_hosts = {"tenant_a": [host(1, 2, "127.0.0.1")], "tenant_b": [host(2, 3, "127.0.0.2")]}
    # 租户 B 已有一条策略，刷新 A 时不能被改动
    tenant_b_policy = BkCollectorDeployPolicy.objects.create(
        bk_tenant_id="tenant_b",
        scene=BkCollectorDeployScene.PING_SERVER,
        resource_key="biz3-cloud0-host2",
        policy_name="bkmonitor-collector-ping_server-biz3-cloud0-host2",
        deploy_policy_id=88,
        last_workflow_id="wf-b",
    )

    def refresh_by_cloud(bk_tenant_id, bk_cloud_id, plugin_name, target_ips):
        # 模拟按云区域下发：为传入租户写一条策略
        BkCollectorDeployPolicy.objects.update_or_create(
            bk_tenant_id=bk_tenant_id,
            scene=BkCollectorDeployScene.PING_SERVER,
            resource_key=f"cloud{bk_cloud_id}-{bk_tenant_id}",
            defaults={"policy_name": f"ping-{bk_tenant_id}", "deploy_policy_id": 99, "last_workflow_id": "wf-new"},
        )

    with (
        override_settings(ENABLE_PING_ALARM=True),
        mock.patch.object(
            api.bk_login, "list_tenant", return_value=[{"id": "tenant_a"}, {"id": "tenant_b"}]
        ) as list_tenant,
        mock.patch.object(PlatformConfig, "refresh"),
        mock.patch.object(CustomReportSubscription, "refresh_collector_custom_conf"),
        mock.patch(
            "alarm_backends.core.cache.cmdb.host.HostManager.all",
            side_effect=lambda bk_tenant_id: tenant_hosts[bk_tenant_id],
        ) as all_hosts,
        mock.patch("metadata.task.ping_server._refresh_ping_conf_by_cloud_id", side_effect=refresh_by_cloud),
    ):
        _upgrade("--refresh", "--confirm", tenant="tenant_a")

        list_tenant.assert_not_called()
        assert [c.kwargs["bk_tenant_id"] for c in all_hosts.call_args_list] == ["tenant_a"]
        assert set(BkCollectorDeployPolicy.objects.values_list("bk_tenant_id", flat=True)) == {"tenant_a", "tenant_b"}
        assert BkCollectorDeployPolicy.objects.filter(bk_tenant_id="tenant_b").count() == 1
        tenant_b_policy.refresh_from_db()
        assert tenant_b_policy.last_workflow_id == "wf-b"
        nodeman_v3["execute_deploy_policy"].assert_not_called()

        # 定时任务不传租户，仍遍历全部租户
        all_hosts.reset_mock()
        refresh_ping_conf("bk-collector")
        assert [c.kwargs["bk_tenant_id"] for c in all_hosts.call_args_list] == ["tenant_a", "tenant_b"]


def test_command_batches_refresh_and_sub_config_executions(nodeman_v3, nodemgr, refresh_entries):
    for i in range(3):
        _policy(BkCollectorDeployScene.APM_APPLICATION, f"2-app{i}", 10 + i, f"wf-{i}", host_ids=[101])
    nodemgr.v3[101] = "running"

    def refresh_platform(bk_tenant_id):
        # 刷新中新建策略的立即执行同样计入分批
        _deploy()

    refresh_entries["platform"].side_effect = refresh_platform

    with mock.patch("metadata.models.bk_collector.time.sleep") as sleep:
        _upgrade("--refresh", "--confirm", "--batch_size", "2", "--batch_interval", "3")

    # 刷新中新建 1 条 + 补齐 101 子配置执行覆盖它的 4 条，共 5 次执行分 3 批
    assert nodeman_v3["execute_deploy_policy"].call_count == 5
    assert sleep.call_args_list == [mock.call(3), mock.call(3)]

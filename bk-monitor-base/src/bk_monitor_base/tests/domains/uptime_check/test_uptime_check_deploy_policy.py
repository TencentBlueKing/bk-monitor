"""拨测任务走节点管理 V3 部署策略的测试。

覆盖范围:
- 路由：已有绑定 / 已有 V2 订阅 / 新任务按开关
- 下发：上下文与 V2 订阅步骤一致，一个任务一条策略，策略 ID 与执行记录落库
- 启停删除：停止、删除切换为反相，启动恢复正向并重新下发
- 状态刷新：按最近一次执行汇总，失败记录节点日志且只记录一次，反相后不改状态

部署策略能力用 Mock 替换，不访问节点管理。
"""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest

from bk_monitor_base.domains.uptime_check.define import UptimeCheckTaskStatus
from bk_monitor_base.domains.uptime_check.models import (
    UptimeCheckNodeModel,
    UptimeCheckTaskCollectorLog,
    UptimeCheckTaskDeployPolicy,
    UptimeCheckTaskModel,
    UptimeCheckTaskSubscription,
)
from bk_monitor_base.domains.uptime_check.operation import refresh_task_status
from bk_monitor_base.domains.uptime_check.services.deploy_policy import use_deploy_policy
from bk_monitor_base.domains.uptime_check.services.subscription import SubscriptionService
from bk_monitor_base.domains.uptime_check.services.task_manager import DeployTaskError, TaskManager
from bk_monitor_base.domains.uptime_check.tasks import update_task_running_status
from bk_monitor_base.infras.constant import DEFAULT_TENANT_ID
from bk_monitor_base.infras.nodeman_control import (
    DeployState,
    ExecutionState,
    HostDeployState,
    SubConfigDeclaration,
    SubConfigPolicies,
)

MODULE = "bk_monitor_base.domains.uptime_check.services.deploy_policy"
DATA_ID = 1011


@pytest.fixture
def policies() -> Iterator[Mock]:
    """替换部署策略能力，默认最近一次执行已成功。"""
    fake = Mock(spec=SubConfigPolicies)
    fake.save.return_value = 88
    fake.execute.side_effect = [f"wf-{index}" for index in range(1, 10)]
    fake.execution_state.return_value = ExecutionState(DeployState.SUCCESS)
    fake.failure_logs.return_value = []
    fake.hosts_without_plugin.return_value = []
    fake.find_policy_id.return_value = None
    with patch(f"{MODULE}.sub_config_policies", fake):
        yield fake


@pytest.fixture
def v3_enabled() -> Iterator[None]:
    """开启节点管理 V3。"""
    with patch(f"{MODULE}.nodeman_v3_enabled", return_value=True):
        yield


@pytest.fixture(autouse=True)
def common_mocks() -> Iterator[None]:
    """数据接入、配置读取与租户校验与本测试无关，统一 mock。"""
    config = MagicMock()
    config.domains.uptime_check.base64_encode_trigger_chars = []
    with (
        patch("bk_monitor_base.domains.uptime_check.services.config_generator.get_config", return_value=config),
        patch(
            "bk_monitor_base.domains.uptime_check.services.data_access.DataAccessService.get_or_create_data_id",
            return_value=(False, DATA_ID),
        ),
        patch("bk_monitor_base.domains.uptime_check.operation.bk_biz_id_to_bk_tenant_id", return_value="default"),
        patch("bk_monitor_base.domains.uptime_check.tasks.bk_biz_id_to_bk_tenant_id", return_value=DEFAULT_TENANT_ID),
    ):
        yield


@pytest.fixture
def task(db: Any) -> UptimeCheckTaskModel:
    """一个 HTTP 拨测任务，含本业务节点和公共业务节点。"""
    task = UptimeCheckTaskModel.objects.create(
        bk_biz_id=2,
        name="V3 拨测任务",
        protocol=UptimeCheckTaskModel.Protocol.HTTP,
        status=UptimeCheckTaskStatus.NEW_DRAFT.value,
        labels={"env": "prod"},
        config={"url_list": ["https://www.example.com"], "method": "GET", "timeout": 3000, "period": 60},
    )
    nodes = [
        UptimeCheckNodeModel.objects.create(
            bk_tenant_id=DEFAULT_TENANT_ID, bk_biz_id=2, name="本业务节点", ip="127.0.0.1", bk_host_id=101, plat_id=0
        ),
        UptimeCheckNodeModel.objects.create(
            bk_tenant_id=DEFAULT_TENANT_ID,
            bk_biz_id=3,
            name="公共节点",
            ip="127.0.0.2",
            bk_host_id=202,
            plat_id=0,
            is_common=True,
        ),
    ]
    task.nodes.add(*nodes)  # pyright: ignore[reportAttributeAccessIssue]
    return task


def _reload(task: UptimeCheckTaskModel) -> UptimeCheckTaskModel:
    return UptimeCheckTaskModel.objects.get(pk=task.pk)


@pytest.mark.parametrize(
    "binding_policy_id,has_subscription,switch,expected",
    [
        (88, False, False, True),  # 已创建部署策略：始终走部署策略，关闭开关也不回退
        (88, True, False, True),
        (None, False, False, False),  # 只有空绑定（首次下发在创建策略前失败）：按开关
        (None, False, True, True),
        ("", True, True, False),  # 已有 V2 订阅的存量任务：继续走订阅，不在这里迁移
        ("", False, True, True),  # 新任务：按开关
        ("", False, False, False),
    ],
)
def test_use_deploy_policy_routing(task, binding_policy_id, has_subscription, switch, expected):
    """路由规则：已创建的部署策略优先，其次存量订阅，最后看 V3 开关。

    binding_policy_id 为空字符串表示没有绑定记录，None 表示有绑定但尚未拿到策略 ID。
    """
    if binding_policy_id != "":
        UptimeCheckTaskDeployPolicy.objects.create(
            uptimecheck_id=task.pk, policy_name="p", deploy_policy_id=binding_policy_id
        )
    if has_subscription:
        UptimeCheckTaskSubscription.objects.create(uptimecheck_id=task.pk, subscription_id=1, bk_biz_id=2)

    with patch(f"{MODULE}.nodeman_v3_enabled", return_value=switch):
        assert use_deploy_policy(task.pk) is expected


@patch("bk_monitor_base.domains.uptime_check.services.task_manager.create_subscription")
def test_deploy_declares_one_policy_with_subscription_context(
    mock_create_subscription: Mock, task, policies, v3_enabled
):
    """下发：一个任务一条策略，模板名与上下文和 V2 订阅步骤一致，跨业务节点交给策略按业务拆分。"""
    result = TaskManager(task=task).deploy()

    assert result == "success"
    mock_create_subscription.assert_not_called()

    declaration: SubConfigDeclaration = policies.save.call_args.args[1]
    assert policies.save.call_args.args[0] == DEFAULT_TENANT_ID
    assert policies.save.call_args.args[2] is None  # 首次下发没有已绑定的策略
    assert declaration.name == f"bkmonitor-uptimecheck-{task.pk}"
    assert declaration.plugin_name == "bkmonitorbeat"
    assert declaration.template_name == "bkmonitorbeat_http.conf"
    assert sorted(declaration.bk_host_ids) == [101, 202]

    # 与 V2 订阅步骤的 context 逐字段一致
    expected_step = SubscriptionService(bk_biz_id=task.bk_biz_id).generate_subscription_config(
        task_id=task.pk,
        protocol=task.protocol,
        config=task.config,
        nodes=[{"bk_biz_id": 2, "bk_host_id": 101}],
        data_id=DATA_ID,
        labels=task.labels,
        task_group_id="0",
        use_custom_report=False,
    )[0]["steps"][0]
    assert declaration.context == expected_step["params"]["context"]
    assert declaration.template_name == expected_step["config"]["config_templates"][0]["name"]

    policies.execute.assert_called_once_with(DEFAULT_TENANT_ID, 88)
    binding = UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk)
    assert binding.deploy_policy_id == 88
    assert binding.last_workflow_id == "wf-1"
    assert binding.bk_host_ids == [101, 202]
    assert binding.ensure_absent is False
    assert _reload(task).status == UptimeCheckTaskStatus.STARTING.value


def test_deploy_fails_when_node_host_id_missing(task, policies, v3_enabled):
    """只有 IP 的节点回填不到主机 ID 时不下发，任务标记为启动失败。"""
    UptimeCheckNodeModel.objects.filter(bk_host_id=202).update(bk_host_id=None)

    with patch.object(UptimeCheckNodeModel, "set_host_id", return_value=None):
        with pytest.raises(DeployTaskError):
            TaskManager(task=_reload(task)).deploy()

    policies.save.assert_not_called()
    assert _reload(task).status == UptimeCheckTaskStatus.START_FAILED.value


def test_stop_start_delete_by_policy(task, policies, v3_enabled):
    """停止、删除切换为反相并执行；启动恢复正向并按当前配置重新下发。"""
    TaskManager(task=task).deploy()

    # 停止
    TaskManager(task=_reload(task)).stop(operator="admin")
    policies.ensure_absent.assert_called_once_with(DEFAULT_TENANT_ID, 88)
    binding = UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk)
    assert binding.ensure_absent is True
    assert binding.last_workflow_id == "wf-2"
    assert _reload(task).status == UptimeCheckTaskStatus.STOPED.value

    # 启动：复用已绑定的策略
    TaskManager(task=_reload(task)).start(operator="admin")
    assert policies.save.call_args.args[2] == 88
    binding.refresh_from_db()
    assert binding.ensure_absent is False
    assert binding.last_workflow_id == "wf-3"
    assert _reload(task).status == UptimeCheckTaskStatus.STARTING.value

    # 删除：策略保留为反相
    TaskManager(task=_reload(task)).delete(operator="admin")
    assert policies.ensure_absent.call_count == 2
    binding.refresh_from_db()
    assert binding.ensure_absent is True
    assert binding.last_workflow_id == "wf-4"


@pytest.mark.parametrize("state", [DeployState.DISPATCHING, DeployState.RUNNING])
def test_stop_blocked_while_last_execution_running(task, policies, v3_enabled, state):
    """最近一次执行未结束时不允许启停，与订阅的前置检查一致。"""
    TaskManager(task=task).deploy()
    policies.execution_state.return_value = ExecutionState(state)

    with pytest.raises(DeployTaskError):
        TaskManager(task=_reload(task)).stop(operator="admin")

    policies.ensure_absent.assert_not_called()
    assert _reload(task).status == UptimeCheckTaskStatus.STARTING.value


@pytest.mark.parametrize(
    "state,expected_status",
    [
        (ExecutionState(DeployState.DISPATCHING), UptimeCheckTaskStatus.STARTING.value),
        (ExecutionState(DeployState.RUNNING), UptimeCheckTaskStatus.STARTING.value),
        (ExecutionState(DeployState.SUCCESS), UptimeCheckTaskStatus.RUNNING.value),
        (
            ExecutionState(
                DeployState.FAILED,
                [
                    HostDeployState(101, DeployState.FAILED, "inst-101"),
                    HostDeployState(202, DeployState.SUCCESS, "inst-202"),
                ],
            ),
            UptimeCheckTaskStatus.START_FAILED.value,
        ),
    ],
)
def test_refresh_task_status_by_policy(task, policies, v3_enabled, state, expected_status):
    """状态刷新按最近一次执行汇总，执行记录取自绑定。"""
    TaskManager(task=task).deploy()
    policies.execution_state.return_value = state
    policies.failure_logs.return_value = ["[渲染配置] 模板渲染失败"]

    result = refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk])

    assert result == {task.pk: expected_status}
    assert _reload(task).status == expected_status
    policies.execution_state.assert_called_with(
        DEFAULT_TENANT_ID, "wf-1", [101, 202], plugin_name="bkmonitorbeat", removed_host_ids=[]
    )


def test_refresh_records_failure_logs_once(task, policies, v3_enabled):
    """失败时按节点记录日志；重复刷新不重复记录，重新下发后清空旧日志。"""
    TaskManager(task=task).deploy()
    policies.execution_state.return_value = ExecutionState(
        DeployState.FAILED, [HostDeployState(101, DeployState.FAILED, "inst-101")]
    )
    policies.failure_logs.return_value = ["[渲染配置] 模板渲染失败"]

    refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk])
    refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk])

    logs = list(UptimeCheckTaskCollectorLog.objects.filter(task_id=task.pk, is_deleted=False))
    assert [log.error_log for log in logs] == ["本业务节点: [渲染配置] 模板渲染失败"]
    policies.failure_logs.assert_called_once_with(DEFAULT_TENANT_ID, "inst-101")

    TaskManager(task=_reload(task)).deploy()
    assert not UptimeCheckTaskCollectorLog.objects.filter(task_id=task.pk, is_deleted=False).exists()


def test_refresh_ignores_absent_policy(task, policies, v3_enabled):
    """停止后最近一次执行是反相，不据此改任务状态。"""
    TaskManager(task=task).deploy()
    TaskManager(task=_reload(task)).stop(operator="admin")
    policies.execution_state.reset_mock()

    assert refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk]) == {}
    policies.execution_state.assert_not_called()
    assert _reload(task).status == UptimeCheckTaskStatus.STOPED.value


@patch("bk_monitor_base.domains.uptime_check.operation.batch_get_subscription_task_result")
def test_refresh_keeps_subscription_tasks_on_v2(mock_batch_result: Mock, task, policies, v3_enabled):
    """同一批刷新里，存量订阅任务继续按订阅查询，部署策略任务不查订阅。"""
    v2_task = UptimeCheckTaskModel.objects.create(
        bk_biz_id=2,
        name="V2 任务",
        protocol=UptimeCheckTaskModel.Protocol.HTTP,
        status=UptimeCheckTaskStatus.STARTING.value,
    )
    UptimeCheckTaskSubscription.objects.create(uptimecheck_id=v2_task.pk, subscription_id=9527, bk_biz_id=2)
    mock_batch_result.return_value = ([{"status": "SUCCESS"}], None)
    TaskManager(task=task).deploy()

    result = refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk, v2_task.pk])

    assert result == {task.pk: UptimeCheckTaskStatus.RUNNING.value, v2_task.pk: UptimeCheckTaskStatus.RUNNING.value}
    assert [call.kwargs["params"]["subscription_id"] for call in mock_batch_result.call_args_list] == [9527]


@pytest.mark.parametrize("failing_call", ["save", "execute"])
@pytest.mark.parametrize("stop_first", [True, False], ids=["restart_after_stop", "redeploy_while_running"])
def test_refresh_ignores_previous_workflow_after_redeploy_fails(task, policies, v3_enabled, stop_first, failing_call):
    """重新下发时保存声明或执行超时：上一次执行（停用的反相或旧配置的下发）不能确认本次启用成功。

    保存超时也可能已在节点管理侧生效，所以开始声明前就作废上一次的执行记录。
    """
    TaskManager(task=task).deploy()
    if stop_first:
        TaskManager(task=_reload(task)).stop(operator="admin")
    getattr(policies, failing_call).side_effect = TimeoutError(f"{failing_call} timeout")

    with pytest.raises(TimeoutError):
        if stop_first:
            TaskManager(task=_reload(task)).start(operator="admin")
        else:
            TaskManager(task=_reload(task)).deploy()

    assert UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk).last_workflow_id == ""
    assert _reload(task).status == UptimeCheckTaskStatus.START_FAILED.value

    policies.execution_state.reset_mock()
    assert refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk]) == {}
    update_task_running_status(task.pk)
    policies.execution_state.assert_not_called()
    assert _reload(task).status == UptimeCheckTaskStatus.START_FAILED.value


def test_refresh_during_redeploy_keeps_starting(task, policies, v3_enabled):
    """运行中的任务重新下发，保存声明期间发生轮询：不能用上一轮的成功结果把「启动中」刷成「运行中」，
    否则只轮询「启动中」任务的定时任务不会再确认本次执行。"""
    TaskManager(task=task).deploy()
    refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk])
    assert _reload(task).status == UptimeCheckTaskStatus.RUNNING.value

    polled: dict[str, Any] = {}

    def save_while_polling(*args: Any) -> int:
        polled["batch"] = refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk])
        update_task_running_status(task.pk)
        polled["status"] = _reload(task).status
        return 88

    policies.save.side_effect = save_while_polling
    policies.execution_state.reset_mock()
    TaskManager(task=_reload(task)).deploy()

    assert polled == {"batch": {}, "status": UptimeCheckTaskStatus.STARTING.value}
    policies.execution_state.assert_not_called()
    assert _reload(task).status == UptimeCheckTaskStatus.STARTING.value


def test_refresh_discards_result_when_new_round_starts_during_query(task, policies, v3_enabled):
    """轮询读到上一轮的工作流后、查询执行状态期间开始了新一轮声明：不采信这次查询结果。"""
    TaskManager(task=task).deploy()

    def new_round_during_query(*args: Any, **kwargs: Any) -> ExecutionState:
        UptimeCheckTaskDeployPolicy.objects.filter(uptimecheck_id=task.pk).update(last_workflow_id="")
        return ExecutionState(DeployState.SUCCESS)

    policies.execution_state.side_effect = new_round_during_query

    assert refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk]) == {}
    update_task_running_status(task.pk)
    assert _reload(task).status == UptimeCheckTaskStatus.STARTING.value


def test_refresh_ignores_previous_workflow_when_data_access_fails(task, policies, v3_enabled):
    """运行中的任务重新下发、数据接入就失败了：上一轮的成功结果不能把「启动失败」刷回「运行中」。"""
    TaskManager(task=task).deploy()
    refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk])
    assert _reload(task).status == UptimeCheckTaskStatus.RUNNING.value

    with patch(
        "bk_monitor_base.domains.uptime_check.services.data_access.DataAccessService.get_or_create_data_id",
        side_effect=RuntimeError("data access failed"),
    ):
        with pytest.raises(RuntimeError):
            TaskManager(task=_reload(task)).deploy()
    assert _reload(task).status == UptimeCheckTaskStatus.START_FAILED.value

    policies.execution_state.reset_mock()
    assert refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk]) == {}
    update_task_running_status(task.pk)
    policies.execution_state.assert_not_called()
    assert _reload(task).status == UptimeCheckTaskStatus.START_FAILED.value


def test_refresh_while_backfilling_host_ids_keeps_starting(task, policies, v3_enabled):
    """重新下发时回填拨测节点的主机 ID 期间发生轮询：不能用上一轮的结果把本轮提前刷成「运行中」。"""
    TaskManager(task=task).deploy()
    refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk])
    UptimeCheckNodeModel.objects.filter(bk_host_id=202).update(bk_host_id=None)
    polled: dict[str, Any] = {}

    def backfill_while_polling() -> int:
        polled["batch"] = refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk])
        update_task_running_status(task.pk)
        polled["status"] = _reload(task).status
        return 202

    policies.execution_state.reset_mock()
    with patch.object(UptimeCheckNodeModel, "set_host_id", side_effect=backfill_while_polling):
        TaskManager(task=_reload(task)).deploy()

    assert polled == {"batch": {}, "status": UptimeCheckTaskStatus.STARTING.value}
    policies.execution_state.assert_not_called()
    assert _reload(task).status == UptimeCheckTaskStatus.STARTING.value


@pytest.mark.parametrize("entry", ["batch", "single"])
def test_refresh_discards_failure_when_new_round_finishes_during_log_query(task, policies, v3_enabled, entry):
    """查询失败日志期间完成了一次新下发：旧一轮的失败日志和「启动失败」都不能写到新一轮上。"""
    TaskManager(task=task).deploy()
    policies.execution_state.return_value = ExecutionState(
        DeployState.FAILED, [HostDeployState(101, DeployState.FAILED, "inst-101")]
    )

    def redeploy_during_log_query(*args: Any) -> list[str]:
        TaskManager(task=_reload(task)).deploy()
        return ["[渲染配置] 模板渲染失败"]

    policies.failure_logs.side_effect = redeploy_during_log_query

    if entry == "batch":
        assert refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk]) == {}
    else:
        update_task_running_status(task.pk)

    assert UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk).last_workflow_id == "wf-2"
    assert not UptimeCheckTaskCollectorLog.objects.filter(task_id=task.pk, is_deleted=False).exists()
    assert _reload(task).status == UptimeCheckTaskStatus.STARTING.value


@patch("bk_monitor_base.domains.uptime_check.tasks.check_single_task_status")
def test_single_refresh_without_subscription_unchanged_for_v2_tasks(mock_check_single: Mock, task):
    """没有部署策略绑定的 V2 任务，单任务刷新保持原有行为（这里只锁定现状，不在本次改动）。"""
    UptimeCheckTaskModel.objects.filter(pk=task.pk).update(status=UptimeCheckTaskStatus.STARTING.value)

    update_task_running_status(task.pk)

    mock_check_single.assert_not_called()
    assert _reload(task).status == UptimeCheckTaskStatus.RUNNING.value


def test_single_refresh_keeps_failed_task_without_policy_or_subscription(task, policies, v3_enabled):
    """首次 V3 下发在拿到策略 ID 前失败、也没有 V2 订阅：单任务刷新不能把没有结果当成成功。"""
    policies.save.side_effect = TimeoutError("save timeout")
    with pytest.raises(TimeoutError):
        TaskManager(task=task).deploy()
    assert _reload(task).status == UptimeCheckTaskStatus.START_FAILED.value

    update_task_running_status(task.pk)
    assert refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk]) == {}
    assert _reload(task).status == UptimeCheckTaskStatus.START_FAILED.value


@patch("bk_monitor_base.domains.uptime_check.tasks.check_single_task_status")
@patch("bk_monitor_base.domains.uptime_check.operation.batch_get_subscription_task_result")
@patch("bk_monitor_base.domains.uptime_check.services.task_manager.switch_subscription")
@patch("bk_monitor_base.domains.uptime_check.services.task_manager.create_subscription")
def test_refresh_falls_back_to_v2_after_policy_never_created(
    mock_create_subscription: Mock,
    mock_switch_subscription: Mock,
    mock_batch_result: Mock,
    mock_check_single: Mock,
    task,
    policies,
):
    """首次 V3 下发在拿到策略 ID 前失败只留下空绑定；关闭开关后按 V2 建了订阅，状态刷新要按订阅走。"""
    policies.save.side_effect = TimeoutError("save timeout")
    with patch(f"{MODULE}.nodeman_v3_enabled", return_value=True), pytest.raises(TimeoutError):
        TaskManager(task=task).deploy()
    assert UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk).deploy_policy_id is None

    mock_create_subscription.side_effect = [{"subscription_id": 9527}, {"subscription_id": 9528}]
    with patch(f"{MODULE}.nodeman_v3_enabled", return_value=False):
        TaskManager(task=_reload(task)).deploy()
    assert _reload(task).status == UptimeCheckTaskStatus.STARTING.value

    mock_batch_result.return_value = ([{"status": "SUCCESS"}], None)
    result = refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk])
    assert result == {task.pk: UptimeCheckTaskStatus.RUNNING.value}
    assert sorted(call.kwargs["params"]["subscription_id"] for call in mock_batch_result.call_args_list) == [
        9527,
        9528,
    ]

    UptimeCheckTaskModel.objects.filter(pk=task.pk).update(status=UptimeCheckTaskStatus.STARTING.value)
    mock_check_single.return_value = (UptimeCheckTaskStatus.RUNNING.value, [], 0)
    update_task_running_status(task.pk)
    assert sorted(call.kwargs["subscription_id"] for call in mock_check_single.call_args_list) == [9527, 9528]
    assert _reload(task).status == UptimeCheckTaskStatus.RUNNING.value
    policies.execution_state.assert_not_called()


def test_deploy_blocked_when_node_lacks_v3_beat(task, policies, v3_enabled):
    """节点在节点管理 V3 中没有 bkmonitorbeat 进程记录时不下发，报出缺失的节点，任务标记为启动失败。"""
    policies.hosts_without_plugin.return_value = [202]

    with pytest.raises(DeployTaskError, match=r"公共节点\(127\.0\.0\.2\)"):
        TaskManager(task=task).deploy()

    policies.hosts_without_plugin.assert_called_once_with(DEFAULT_TENANT_ID, "bkmonitorbeat", [101, 202])
    policies.save.assert_not_called()
    policies.execute.assert_not_called()
    assert _reload(task).status == UptimeCheckTaskStatus.START_FAILED.value


def test_refresh_records_reason_for_host_skipped_without_beat(task, policies, v3_enabled):
    """状态汇总发现节点被跳过（缺少 bkmonitorbeat 进程记录）：启动失败，日志直接记录原因，不查操作日志。"""
    TaskManager(task=task).deploy()
    reason = "节点管理 V3 中没有 bkmonitorbeat 进程记录，未下发子配置"
    policies.execution_state.return_value = ExecutionState(
        DeployState.FAILED,
        [
            HostDeployState(101, DeployState.SUCCESS, "inst-101"),
            HostDeployState(202, DeployState.FAILED, reason=reason),
        ],
    )

    result = refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk])

    assert result == {task.pk: UptimeCheckTaskStatus.START_FAILED.value}
    logs = UptimeCheckTaskCollectorLog.objects.filter(task_id=task.pk, is_deleted=False)
    assert [log.error_log for log in logs] == [f"公共节点: {reason}"]
    policies.failure_logs.assert_not_called()


def test_redeploy_reports_cleanup_failure_of_removed_node(task, policies, v3_enabled):
    """编辑移除节点后重新下发：移出范围的主机记入本次执行，清理失败时任务启动失败并记录该节点日志。"""
    TaskManager(task=task).deploy()
    task.nodes.remove(UptimeCheckNodeModel.objects.get(bk_host_id=202))  # pyright: ignore[reportAttributeAccessIssue]

    TaskManager(task=_reload(task)).deploy()

    binding = UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk)
    assert (binding.bk_host_ids, binding.removed_host_ids) == ([101], [202])
    policies.execution_state.return_value = ExecutionState(
        DeployState.FAILED,
        [HostDeployState(101, DeployState.SUCCESS, "inst-101"), HostDeployState(202, DeployState.FAILED, "inst-202")],
    )
    policies.failure_logs.return_value = ["[删除配置] 删除失败"]

    result = refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk])

    assert result == {task.pk: UptimeCheckTaskStatus.START_FAILED.value}
    policies.execution_state.assert_called_with(
        DEFAULT_TENANT_ID, "wf-2", [101], plugin_name="bkmonitorbeat", removed_host_ids=[202]
    )
    logs = UptimeCheckTaskCollectorLog.objects.filter(task_id=task.pk, is_deleted=False)
    assert [log.error_log for log in logs] == ["已移除的节点(主机 202): [删除配置] 删除失败"]
    policies.failure_logs.assert_called_once_with(DEFAULT_TENANT_ID, "inst-202")

    # 以相同范围重新下发：A 尚未确认清理完成，继续统计；再次失败仍判启动失败
    TaskManager(task=_reload(task)).deploy()
    binding.refresh_from_db()
    assert (binding.bk_host_ids, binding.removed_host_ids) == ([101], [202])
    refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk])
    policies.execution_state.assert_called_with(
        DEFAULT_TENANT_ID, "wf-3", [101], plugin_name="bkmonitorbeat", removed_host_ids=[202]
    )
    assert _reload(task).status == UptimeCheckTaskStatus.START_FAILED.value
    binding.refresh_from_db()
    assert binding.removed_host_ids == [202]

    # 节点管理这次删除成功：任务恢复运行中，A 确认清理完成后不再统计
    policies.execution_state.return_value = ExecutionState(
        DeployState.SUCCESS,
        [HostDeployState(101, DeployState.SUCCESS, "inst-101"), HostDeployState(202, DeployState.SUCCESS, "inst-202")],
    )
    assert refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk]) == {
        task.pk: UptimeCheckTaskStatus.RUNNING.value
    }
    binding.refresh_from_db()
    assert binding.removed_host_ids == []
    TaskManager(task=_reload(task)).deploy()
    binding.refresh_from_db()
    assert binding.removed_host_ids == []


def test_deploy_blocked_names_node_without_ip_by_host_id(task, policies, v3_enabled):
    """只按主机 ID 添加、没有记录 IP 的节点，报错里用主机 ID 标识。"""
    UptimeCheckNodeModel.objects.filter(bk_host_id=202).update(ip="")
    policies.hosts_without_plugin.return_value = [202]

    with pytest.raises(DeployTaskError, match=r"公共节点\(主机 202\)"):
        TaskManager(task=_reload(task)).deploy()


@pytest.mark.parametrize(
    "case,state,expected_pending",
    [
        ("删除成功", ExecutionState(DeployState.SUCCESS, [HostDeployState(202, DeployState.SUCCESS)]), []),
        ("执行成功结束且没有操作：没有需要删除的配置", ExecutionState(DeployState.SUCCESS), []),
        ("删除失败", ExecutionState(DeployState.FAILED, [HostDeployState(202, DeployState.FAILED)]), [202]),
        ("仍在执行", ExecutionState(DeployState.RUNNING, [HostDeployState(202, DeployState.RUNNING)]), [202]),
        ("派发中还没有操作", ExecutionState(DeployState.DISPATCHING), [202]),
        (
            "其他主机失败、本主机没有操作：无法判断，继续统计",
            ExecutionState(DeployState.FAILED, [HostDeployState(101, DeployState.FAILED)]),
            [202],
        ),
        ("派发失败", ExecutionState(DeployState.FAILED, message="deploy policy dispatch failed"), [202]),
    ],
)
def test_refresh_keeps_removed_host_until_cleanup_confirmed(task, policies, v3_enabled, case, state, expected_pending):
    """移出范围的主机在确认清理完成前一直统计：删除成功或执行成功结束且没有操作才移出。"""
    TaskManager(task=task).deploy()
    task.nodes.remove(UptimeCheckNodeModel.objects.get(bk_host_id=202))  # pyright: ignore[reportAttributeAccessIssue]
    TaskManager(task=_reload(task)).deploy()
    policies.execution_state.return_value = state

    refresh_task_status(bk_tenant_id="default", bk_biz_id=2, task_ids=[task.pk])

    assert UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk).removed_host_ids == expected_pending, case


def test_readded_node_leaves_removed_hosts(task, policies, v3_enabled):
    """移出范围的主机重新加回任务后作为目标主机下发，不再按移出统计。"""
    TaskManager(task=task).deploy()
    node = UptimeCheckNodeModel.objects.get(bk_host_id=202)
    task.nodes.remove(node)  # pyright: ignore[reportAttributeAccessIssue]
    TaskManager(task=_reload(task)).deploy()
    assert UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk).removed_host_ids == [202]

    task.nodes.add(node)  # pyright: ignore[reportAttributeAccessIssue]
    TaskManager(task=_reload(task)).deploy()

    binding = UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk)
    assert (binding.bk_host_ids, binding.removed_host_ids) == ([101, 202], [])


@patch("bk_monitor_base.domains.uptime_check.services.task_manager.create_subscription")
def test_empty_binding_recovers_policy_created_remotely(mock_create_subscription: Mock, task, policies):
    """首次创建策略时响应超时、远端已创建：删除时按策略名找回并切换为反相；关闭开关后也继续走部署策略。"""
    policies.save.side_effect = TimeoutError("create timeout")
    with patch(f"{MODULE}.nodeman_v3_enabled", return_value=True), pytest.raises(TimeoutError):
        TaskManager(task=task).deploy()
    assert UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk).deploy_policy_id is None
    policies.find_policy_id.return_value = 77
    policies.save.side_effect = None
    policies.save.return_value = 77

    # 关闭开关后重新下发：找回策略，仍走部署策略，不创建订阅
    with patch(f"{MODULE}.nodeman_v3_enabled", return_value=False):
        TaskManager(task=_reload(task)).deploy()
    mock_create_subscription.assert_not_called()
    policies.find_policy_id.assert_called_with(DEFAULT_TENANT_ID, f"bkmonitor-uptimecheck-{task.pk}")
    assert policies.save.call_args.args[2] == 77


def test_delete_with_empty_binding_withdraws_recovered_policy(task, policies, v3_enabled):
    """首次创建超时后直接删除任务：找回远端策略并执行反相，避免节点管理的定时任务继续下发。"""
    policies.save.side_effect = TimeoutError("create timeout")
    with pytest.raises(TimeoutError):
        TaskManager(task=task).deploy()
    policies.find_policy_id.return_value = 77

    TaskManager(task=_reload(task)).delete(operator="admin")

    policies.ensure_absent.assert_called_once_with(DEFAULT_TENANT_ID, 77)
    policies.execute.assert_called_once_with(DEFAULT_TENANT_ID, 77)
    binding = UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk)
    assert (binding.deploy_policy_id, binding.ensure_absent) == (77, True)


def test_recover_policy_failure_does_not_block(task, policies, v3_enabled):
    """按名称找回失败（节点管理不可用）时不阻断操作，空绑定按原规则处理。"""
    policies.save.side_effect = TimeoutError("create timeout")
    with pytest.raises(TimeoutError):
        TaskManager(task=task).deploy()
    policies.find_policy_id.side_effect = TimeoutError("list timeout")

    TaskManager(task=_reload(task)).delete(operator="admin")

    policies.ensure_absent.assert_not_called()


def test_execute_timeout_after_expansion_keeps_new_host_tracked(task, policies, v3_enabled):
    """原来只有 A，扩容为 A、B 时执行超时（节点管理可能已向 B 下发），之后缩回 A：B 的清理结果要统计。"""
    node_b = UptimeCheckNodeModel.objects.get(bk_host_id=202)
    task.nodes.remove(node_b)  # pyright: ignore[reportAttributeAccessIssue]
    policies.execute.side_effect = ["wf-1", TimeoutError("execute timeout"), "wf-3"]
    TaskManager(task=_reload(task)).deploy()

    task.nodes.add(node_b)  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(TimeoutError):
        TaskManager(task=_reload(task)).deploy()
    binding = UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk)
    assert (binding.last_workflow_id, binding.bk_host_ids) == ("", [101, 202])

    task.nodes.remove(node_b)  # pyright: ignore[reportAttributeAccessIssue]
    TaskManager(task=_reload(task)).deploy()
    binding.refresh_from_db()
    assert (binding.last_workflow_id, binding.bk_host_ids, binding.removed_host_ids) == ("wf-3", [101], [202])


@pytest.mark.parametrize("action", ["stop", "start"])
def test_start_stop_blocked_while_any_host_running(task, policies, v3_enabled, action):
    """一台失败、另一台仍在执行时汇总为失败，但不能放行新的启停。"""
    TaskManager(task=task).deploy()
    if action == "start":
        TaskManager(task=_reload(task)).stop(operator="admin")
    policies.execution_state.return_value = ExecutionState(
        DeployState.FAILED,
        [HostDeployState(101, DeployState.FAILED, "inst-101"), HostDeployState(202, DeployState.RUNNING, "inst-202")],
    )
    ensure_absent_calls, execute_calls = policies.ensure_absent.call_count, policies.execute.call_count

    with pytest.raises(DeployTaskError):
        getattr(TaskManager(task=_reload(task)), action)(operator="admin")

    assert (policies.ensure_absent.call_count, policies.execute.call_count) == (ensure_absent_calls, execute_calls)


def test_page_delete_of_running_task_withdraws_once(task, policies, v3_enabled):
    """页面删除运行中的任务先停用再删除：停用提交的反相执行还在进行，删除不再叠加一次。"""
    TaskManager(task=task).deploy()
    TaskManager(task=_reload(task)).stop(operator="admin")
    policies.execution_state.return_value = ExecutionState(
        DeployState.RUNNING, [HostDeployState(101, DeployState.RUNNING)]
    )

    TaskManager(task=_reload(task)).delete(operator="admin")

    policies.ensure_absent.assert_called_once_with(DEFAULT_TENANT_ID, 88)
    assert policies.execute.call_count == 2  # 下发一次、反相一次
    assert UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk).last_workflow_id == "wf-2"


@pytest.mark.parametrize(
    "case,state",
    [
        ("反相已成功结束", ExecutionState(DeployState.SUCCESS)),
        ("反相执行失败", ExecutionState(DeployState.FAILED, [HostDeployState(101, DeployState.FAILED, "inst-101")])),
        ("查询反相状态失败", TimeoutError("state timeout")),
    ],
)
def test_delete_retries_withdraw_after_previous_one_finished(task, policies, v3_enabled, case, state):
    """停用的反相执行已结束（包括失败）或状态查不到时，删除照常再执行一次反相，保留重试清理的路径。"""
    TaskManager(task=task).deploy()
    TaskManager(task=_reload(task)).stop(operator="admin")
    if isinstance(state, Exception):
        policies.execution_state.side_effect = state
    else:
        policies.execution_state.return_value = state

    TaskManager(task=_reload(task)).delete(operator="admin")

    assert policies.ensure_absent.call_count == 2, case
    assert UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk).last_workflow_id == "wf-3", case


def test_delete_retries_withdraw_when_stop_failed_before_submit(task, policies, v3_enabled):
    """停用在提交反相执行前失败：删除时照常执行反相。"""
    TaskManager(task=task).deploy()
    policies.execute.side_effect = [TimeoutError("execute timeout"), "wf-3"]
    with pytest.raises(TimeoutError):
        TaskManager(task=_reload(task)).stop(operator="admin")
    assert _reload(task).status == UptimeCheckTaskStatus.STOP_FAILED.value

    TaskManager(task=_reload(task)).delete(operator="admin")

    assert policies.ensure_absent.call_count == 2
    assert UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk).last_workflow_id == "wf-3"


@patch("bk_monitor_base.domains.uptime_check.services.task_manager.update_subscription")
@patch("bk_monitor_base.domains.uptime_check.services.task_manager.switch_subscription")
@patch("bk_monitor_base.domains.uptime_check.services.task_manager.create_subscription")
def test_task_on_subscriptions_withdraws_recovered_orphan_policy(
    mock_create_subscription: Mock, mock_switch_subscription: Mock, mock_update_subscription: Mock, task, policies
):
    """创建策略超时（远端已建）后，因节点管理不可用回退为 V2 订阅；之后找回遗留策略时不改路由，直接切为反相清理。"""
    policies.save.side_effect = TimeoutError("create timeout")
    with patch(f"{MODULE}.nodeman_v3_enabled", return_value=True), pytest.raises(TimeoutError):
        TaskManager(task=task).deploy()
    policies.find_policy_id.side_effect = TimeoutError("nodeman unavailable")
    mock_create_subscription.side_effect = [{"subscription_id": 9527}, {"subscription_id": 9528}]
    with patch(f"{MODULE}.nodeman_v3_enabled", return_value=False):
        TaskManager(task=_reload(task)).deploy()
    policies.save.reset_mock()

    # 节点管理恢复后编辑任务：继续走订阅，遗留策略被切为反相
    policies.find_policy_id.side_effect = None
    policies.find_policy_id.return_value = 77
    with patch(f"{MODULE}.nodeman_v3_enabled", return_value=False):
        TaskManager(task=_reload(task)).deploy()

    policies.save.assert_not_called()
    assert mock_update_subscription.call_count == 2
    policies.ensure_absent.assert_called_once_with(DEFAULT_TENANT_ID, 77)
    policies.execute.assert_called_once_with(DEFAULT_TENANT_ID, 77)
    assert UptimeCheckTaskDeployPolicy.objects.get(uptimecheck_id=task.pk).deploy_policy_id is None

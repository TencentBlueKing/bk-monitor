"""
拨测任务的节点管理 V3 部署策略

一个拨测任务对应一条 bkmonitorbeat 子配置部署策略：
- 下发、编辑、启动：正向声明（模板名与上下文与 V2 订阅一致）并执行；
- 停止、删除：切换为反相并执行，策略保留；
- 状态：按最近一次执行的子插件任务汇总任务节点的结果。

已有该绑定的任务始终走部署策略；已有 V2 订阅的存量任务继续走订阅；新任务在 V3 开启时走部署策略。
"""

import logging
from typing import Any, final

from django.db import transaction
from django.db.models import QuerySet

from bk_monitor_base.domains.uptime_check.constants import UPTIME_CHECK_BEAT_PLUGIN_NAME
from bk_monitor_base.domains.uptime_check.define import UptimeCheckTaskStatus
from bk_monitor_base.domains.uptime_check.models import (
    UptimeCheckTaskCollectorLog,
    UptimeCheckTaskDeployPolicy,
    UptimeCheckTaskModel,
    UptimeCheckTaskSubscription,
)
from bk_monitor_base.infras.nodeman_control import (
    DeployState,
    ExecutionState,
    SubConfigDeclaration,
    SubConfigPolicies,
    nodeman_v3_enabled,
    sub_config_policies,
)

logger = logging.getLogger(__name__)

POLICY_NAME_PREFIX = "bkmonitor-uptimecheck"

# 状态刷新只改启动相关的状态；停用中、已停用等状态由启停流程维护，不被执行结果覆盖
_REFRESHABLE_STATUSES = (
    UptimeCheckTaskStatus.STARTING.value,
    UptimeCheckTaskStatus.RUNNING.value,
    UptimeCheckTaskStatus.START_FAILED.value,
)


def created_policy_bindings() -> QuerySet[UptimeCheckTaskDeployPolicy]:
    """已创建部署策略的绑定。

    首次下发在拿到策略 ID 前失败只留下空绑定，这类任务可能在关闭开关后回退为 V2 订阅。
    下发、启停的路由和状态刷新都按这里判断是否为部署策略任务，口径保持一致。
    """
    return UptimeCheckTaskDeployPolicy.objects.filter(deploy_policy_id__isnull=False)


def use_deploy_policy(task_id: int) -> bool:
    """判断拨测任务是否走部署策略。

    已创建过部署策略的任务始终走部署策略；已有 V2 订阅的存量任务继续走订阅，不在这里迁移；
    其余任务按 V3 开关决定（首次下发在创建策略前失败、只留下空绑定的任务也按开关决定）。
    """
    if created_policy_bindings().filter(uptimecheck_id=task_id).exists():
        return True
    if UptimeCheckTaskSubscription.objects.filter(uptimecheck_id=task_id, is_deleted=False).exists():
        return False
    return nodeman_v3_enabled()


@final
class UptimeCheckDeployPolicy:
    """拨测任务与部署策略的绑定及操作。"""

    def __init__(
        self, task: UptimeCheckTaskModel, bk_tenant_id: str, policies: SubConfigPolicies | None = None
    ) -> None:
        """
        Args:
            task: 拨测任务
            bk_tenant_id: 租户ID
            policies: 部署策略能力；默认使用节点管理 V3 实现
        """
        self.task = task
        self.bk_tenant_id = bk_tenant_id
        self.policies = policies or sub_config_policies

    @staticmethod
    def policy_name(task_id: int) -> str:
        """部署策略名称，同一租户内按任务唯一，用于绑定丢失时找回策略。"""
        return f"{POLICY_NAME_PREFIX}-{task_id}"

    def binding(self) -> UptimeCheckTaskDeployPolicy | None:
        """当前任务的部署策略绑定。"""
        return UptimeCheckTaskDeployPolicy.objects.filter(uptimecheck_id=self.task.pk).first()

    def recover_policy_id(self) -> None:
        """空绑定按策略名找回远端策略。

        首次创建策略的请求超时也可能已在节点管理侧生效，远端是一条启用的正向策略，节点管理的定时任务
        会继续执行它。找回后写入绑定，任务按部署策略停用、删除和下发，避免任务删除或回退订阅后远端策略
        仍在下发。只对空绑定查询；查询失败不阻断操作（关闭开关回退订阅时节点管理 V3 可能不可用）。

        任务已经回退为 V2 订阅时不改路由，直接把找回的策略切为反相并执行，避免 V2、V3 重复采集。
        """
        record = self.binding()
        if not record or record.deploy_policy_id:
            return
        try:
            policy_id = self.policies.find_policy_id(record.bk_tenant_id, record.policy_name)
        except Exception as e:  # noqa: BLE001
            logger.warning("uptime check task(%s) recover deploy policy failed: %s", self.task.pk, e)
            return
        if not policy_id:
            return
        if UptimeCheckTaskSubscription.objects.filter(uptimecheck_id=self.task.pk, is_deleted=False).exists():
            try:
                self.policies.ensure_absent(record.bk_tenant_id, policy_id)
                self.policies.execute(record.bk_tenant_id, policy_id)
            except Exception as e:  # noqa: BLE001
                # 下次操作还会找回并再次清理
                logger.warning(
                    "uptime check task(%s) withdraw orphan deploy policy(%s) failed: %s", self.task.pk, policy_id, e
                )
                return
            logger.info(
                "uptime check task(%s) already on subscriptions, withdrew orphan deploy policy(%s)",
                self.task.pk,
                policy_id,
            )
            return
        record.deploy_policy_id = policy_id
        record.save(update_fields=["deploy_policy_id", "update_time"])
        logger.info("uptime check task(%s) recovered deploy policy(%s) by name", self.task.pk, policy_id)

    def deploy(self, template_name: str, context: dict[str, Any], bk_host_ids: list[int]) -> str:
        """正向声明并执行。

        策略 ID 在执行前落库，执行失败时下次操作复用同一条策略。移出范围主机上的子配置由节点管理删除，
        监控只观察删除结果：上一次执行的下发主机，加上之前移出范围、尚未确认清理完成的主机，不在本次范围
        内的都记为本次移出范围的主机，状态汇总时一并统计，直到确认清理完成（见 ``refresh_status``）。

        Args:
            template_name: 子配置模板名
            context: 渲染上下文
            bk_host_ids: 拨测节点主机

        Returns:
            本次执行的 workflow_id

        Raises:
            SubConfigPolicyError: 声明或执行失败
        """
        record, _ = UptimeCheckTaskDeployPolicy.objects.get_or_create(
            uptimecheck_id=self.task.pk,
            defaults={"bk_tenant_id": self.bk_tenant_id, "policy_name": self.policy_name(self.task.pk)},
        )
        self._discard_last_execution(record)
        target_host_ids = set(bk_host_ids)
        # 声明前先记下可能留有本策略子配置的主机：声明、执行请求超时也可能已在节点管理侧生效，
        # 下一轮据此统计移出范围主机的清理结果。执行提交后下发主机再改为本轮目标
        record.removed_host_ids = sorted(
            (set(record.bk_host_ids or []) | set(record.removed_host_ids or [])) - target_host_ids
        )
        record.bk_host_ids = sorted(set(record.bk_host_ids or []) | target_host_ids)
        record.save(update_fields=["bk_host_ids", "removed_host_ids", "update_time"])
        declaration = SubConfigDeclaration(
            name=record.policy_name,
            description=f"bkmonitor uptime check task {self.task.pk} ({self.task.protocol})",
            plugin_name=UPTIME_CHECK_BEAT_PLUGIN_NAME,
            template_name=template_name,
            context=context,
            bk_host_ids=bk_host_ids,
        )
        deploy_policy_id = self.policies.save(self.bk_tenant_id, declaration, record.deploy_policy_id)
        record.deploy_policy_id = deploy_policy_id
        record.ensure_absent = False
        record.save(update_fields=["deploy_policy_id", "ensure_absent", "update_time"])

        workflow_id = self.policies.execute(self.bk_tenant_id, deploy_policy_id)
        record.last_workflow_id = workflow_id
        record.bk_host_ids = sorted(target_host_ids)
        record.save(update_fields=["last_workflow_id", "bk_host_ids", "update_time"])
        logger.info(
            "uptime check task(%s) deploy policy(%s) executed, workflow_id=%s, hosts=%s, removed_hosts=%s",
            self.task.pk,
            deploy_policy_id,
            workflow_id,
            record.bk_host_ids,
            record.removed_host_ids,
        )
        return workflow_id

    def withdraw(self) -> str:
        """切换为反相并执行，确保各节点上的子配置被删除；从未创建过策略时无需处理。

        Returns:
            本次执行的 workflow_id；没有策略时为空字符串
        """
        record = self.binding()
        if not record or not record.deploy_policy_id:
            return ""
        self._discard_last_execution(record)
        self.policies.ensure_absent(self.bk_tenant_id, record.deploy_policy_id)
        record.ensure_absent = True
        record.save(update_fields=["ensure_absent", "update_time"])

        workflow_id = self.policies.execute(self.bk_tenant_id, record.deploy_policy_id)
        record.last_workflow_id = workflow_id
        record.save(update_fields=["last_workflow_id", "update_time"])
        logger.info(
            "uptime check task(%s) deploy policy(%s) withdrawn, workflow_id=%s",
            self.task.pk,
            record.deploy_policy_id,
            workflow_id,
        )
        return workflow_id

    def discard_last_execution(self) -> None:
        """开始新一轮下发前作废上一次的执行记录。

        上一次执行对应旧声明（停用时的反相或旧配置）。本轮数据接入、回填主机 ID、声明或执行请求失败
        （超时也可能已在节点管理侧生效），或者这期间发生轮询，都不能用它确认本轮结果；本轮执行提交后
        再记下新的执行记录。
        """
        record = self.binding()
        if record:
            self._discard_last_execution(record)

    @staticmethod
    def _discard_last_execution(record: UptimeCheckTaskDeployPolicy) -> None:
        """作废执行记录；状态刷新写入时锁定了绑定，这里会等进行中的写入完成。"""
        if not record.last_workflow_id:
            return
        record.last_workflow_id = ""
        record.save(update_fields=["last_workflow_id", "update_time"])

    def execution_state(self) -> ExecutionState | None:
        """最近一次执行的状态；没有执行记录时返回 None。"""
        record = self.binding()
        if not record or not record.last_workflow_id:
            return None
        return self.policies.execution_state(
            self.bk_tenant_id,
            record.last_workflow_id,
            record.bk_host_ids,
            plugin_name=UPTIME_CHECK_BEAT_PLUGIN_NAME,
            removed_host_ids=record.removed_host_ids,
        )

    def hosts_without_beat(self, bk_host_ids: list[int]) -> list[int]:
        """没有节点管理 V3 bkmonitorbeat 进程记录的主机；节点管理不会给这些主机生成子配置。"""
        return self.policies.hosts_without_plugin(self.bk_tenant_id, UPTIME_CHECK_BEAT_PLUGIN_NAME, bk_host_ids)

    def refresh_status(self) -> str | None:
        """按最近一次正向执行的结果刷新任务状态，失败时记录节点日志。

        反相（停止、删除）后的执行不改变任务状态；本轮还没有提交执行（下发中，或下发失败）时也不更新，
        保留下发时记下的状态。查询节点管理时不持锁，写入前锁定绑定并确认执行记录仍属于当前轮次：
        查询期间开始或完成了新一轮下发时放弃本次结果，状态和失败日志都不写。写入状态时一并去掉已确认
        清理完成的移出范围主机。

        Returns:
            写入的任务状态；未更新时返回 None
        """
        record = self.binding()
        if not record or record.ensure_absent or not record.last_workflow_id:
            return None
        state = self.policies.execution_state(
            self.bk_tenant_id,
            record.last_workflow_id,
            record.bk_host_ids,
            plugin_name=UPTIME_CHECK_BEAT_PLUGIN_NAME,
            removed_host_ids=record.removed_host_ids,
        )
        failure_messages: list[str] = []
        if state.state in (DeployState.DISPATCHING, DeployState.RUNNING):
            status = UptimeCheckTaskStatus.STARTING.value
        elif state.state is DeployState.SUCCESS:
            status = UptimeCheckTaskStatus.RUNNING.value
        else:
            status = UptimeCheckTaskStatus.START_FAILED.value
            failure_messages = self._collect_failure_messages(state)

        current_round = UptimeCheckTaskDeployPolicy.objects.select_for_update().filter(
            pk=record.pk, ensure_absent=False, last_workflow_id=record.last_workflow_id
        )
        # 事务、加锁重查和写入使用同一个连接
        db_alias = current_round.db
        with transaction.atomic(using=db_alias):
            if current_round.using(db_alias).first() is None:
                return None
            updated = (
                UptimeCheckTaskModel.objects.using(db_alias)
                .filter(pk=self.task.pk, is_deleted=False, status__in=_REFRESHABLE_STATUSES)
                .update(status=status)
            )
            if not updated:
                return None
            logs = UptimeCheckTaskCollectorLog.objects.using(db_alias)
            if failure_messages and not logs.filter(task_id=self.task.pk, is_deleted=False).exists():
                logs.bulk_create(
                    [
                        UptimeCheckTaskCollectorLog(task_id=self.task.pk, error_log=message)
                        for message in failure_messages
                    ]
                )
            pending = self._pending_removed_hosts(record.removed_host_ids or [], state)
            if pending != sorted(record.removed_host_ids or []):
                UptimeCheckTaskDeployPolicy.objects.using(db_alias).filter(pk=record.pk).update(
                    removed_host_ids=pending
                )
        return status

    @staticmethod
    def _pending_removed_hosts(removed_host_ids: list[int], state: ExecutionState) -> list[int]:
        """尚未确认清理完成的移出范围主机，下一轮继续统计。

        删除操作成功的主机已清理；本次执行成功结束时仍没有操作的主机，说明上面已没有本策略的子配置
        （节点管理每次执行都会删除管理集合中不在范围内的配置）。删除失败、仍在执行，或本次执行因其他
        原因未成功结束而无法判断的主机保留。
        """
        host_states = {host.bk_host_id: host.state for host in state.hosts}
        pending: list[int] = []
        for host_id in sorted(set(removed_host_ids)):
            host_state = host_states.get(host_id)
            if host_state is DeployState.SUCCESS:
                continue
            if host_state is None and state.state is DeployState.SUCCESS:
                continue
            pending.append(host_id)
        return pending

    def _collect_failure_messages(self, state: ExecutionState) -> list[str]:
        """查询失败节点的日志；同一次下发只记录一次（下发时会清空旧日志），已记录过就不再查询。"""
        if UptimeCheckTaskCollectorLog.objects.filter(task_id=self.task.pk, is_deleted=False).exists():
            return []

        node_names = {node.bk_host_id: node.name for node in self.task.nodes.all() if node.bk_host_id}
        messages: list[str] = []
        if state.message:
            messages.append(state.message)
        for host in state.hosts:
            if host.state is not DeployState.FAILED:
                continue
            # 移出范围的主机已不在任务节点中
            node = node_names.get(host.bk_host_id) or f"已移除的节点(主机 {host.bk_host_id})"
            if host.reason:
                # 没有操作实例（如缺少 bkmonitorbeat 进程记录被跳过），直接记录原因
                messages.append(f"{node}: {host.reason}")
                continue
            try:
                lines = self.policies.failure_logs(self.bk_tenant_id, host.oper_inst_id)
            except Exception as e:  # 日志查询失败不影响状态更新
                logger.warning("uptime check task(%s) fetch failure logs failed: %s", self.task.pk, e)
                lines = []
            messages.extend(f"{node}: {line}" for line in lines or ["deploy failed"])
        return messages

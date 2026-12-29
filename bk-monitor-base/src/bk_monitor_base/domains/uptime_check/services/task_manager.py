"""
拨测任务管理器

提供任务的完整生命周期管理
"""

import json
import logging
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from typing import Any, final

from django.conf import settings
from django.db.models import Q
from django.utils.translation import gettext as _
from packaging.version import InvalidVersion, Version

from bk_monitor_base.config import get_config
from bk_monitor_base.domains.space.cache import bk_biz_id_to_bk_tenant_id
from bk_monitor_base.domains.uptime_check.collector import UptimeCheckCollector
from bk_monitor_base.domains.uptime_check.constants import (
    RESULT_MSG,
    UDP_RESULT_MSG,
    UPTIME_CHECK_BEAT_MIN_VERSION,
    UPTIME_CHECK_BEAT_PLUGIN_NAME,
    BeatVersionCheckState,
)
from bk_monitor_base.domains.uptime_check.define import UptimeCheckTaskStatus
from bk_monitor_base.domains.uptime_check.models import (
    UptimeCheckNodeModel,
    UptimeCheckTaskCollectorLog,
    UptimeCheckTaskModel,
    UptimeCheckTaskSubscription,
)
from bk_monitor_base.domains.uptime_check.services.data_access import DataAccessService
from bk_monitor_base.domains.uptime_check.services.deploy_policy import UptimeCheckDeployPolicy, use_deploy_policy
from bk_monitor_base.domains.uptime_check.services.subscription import SubscriptionService
from bk_monitor_base.infras.conversion import safe_int
from bk_monitor_base.infras.exception.base_error import BaseError
from bk_monitor_base.infras.nodeman_control import DeployState, host_queries
from bk_monitor_base.infras.third_party_api.nodeman.api import (
    CreateSubscriptionParams,
    UpdateSubscriptionParams,
    batch_get_subscription_task_result,
    create_subscription,
    run_subscription,
    switch_subscription,
    update_subscription,
)

logger = logging.getLogger(__name__)


def independent_dataid_enabled() -> bool:
    """监控 SaaS 使用生效的 Django 配置，底座独立运行时沿用自身配置。"""
    if hasattr(settings, "ENABLE_UPTIMECHECK_BKDATA"):
        return settings.ENABLE_UPTIMECHECK_BKDATA
    return get_config().metadata.enable_uptimecheck_bkdata


class TestTaskError(BaseError):
    """拨测任务测试异常。"""


class DeployTaskError(BaseError):
    """拨测任务通过节点管理部署策略下发的异常。"""


def _parse_beat_version(version: Any) -> Version | None:
    """
    解析 bkmonitorbeat 版本号。

    节点管理返回的版本可能带前后空白、换行或不符合 PEP 440 规范，
    这类值无法可靠比较，返回 None 交由调用方按 UNKNOWN 处理。

    Args:
        version: 节点管理返回的原始版本值，可能是字符串、数字或 None。

    Returns:
        解析成功返回 Version 对象，无法解析返回 None。
    """
    version_str = ".".join(str(version or "").strip().split(".")[:3])
    if not version_str:
        return None
    try:
        return Version(version_str)
    except InvalidVersion:
        return None


def _check_beat_version(plugin_status: Any) -> tuple[BeatVersionCheckState, str]:
    """
    判定单台主机的 bkmonitorbeat 版本是否满足拨测要求。

    区分三种状态：有记录且版本达标（PASS）、有记录但版本过低（TOO_OLD）、
    无记录或版本无法解析（UNKNOWN）。后者无法据此判定采集器不可用，
    由调用方放行并依赖后续测试下发实测兜底。

    Args:
        plugin_status: host_queries.beat_plugin_status 返回的单主机 plugin_status 字段。

    Returns:
        (校验状态, 解析后的规范版本号)；无记录或无法解析时版本为空字符串。
        版本号只返回校验过的规范值，不透传原始内容——该值会拼进提示文案并由前端
        以 HTML 渲染，原始串第 4 段起不受 PEP 440 约束，透传会把任意内容带进 DOM。
    """
    if not isinstance(plugin_status, list):
        return BeatVersionCheckState.UNKNOWN, ""

    beat_plugins: list[dict[str, Any]] = [
        item for item in plugin_status if isinstance(item, dict) and item.get("name") == UPTIME_CHECK_BEAT_PLUGIN_NAME
    ]
    if not beat_plugins:
        return BeatVersionCheckState.UNKNOWN, ""

    # 同一主机可能存在多条记录，取解析成功的最高版本，避免 [0] 恰好拿到旧版本
    parsed_versions: list[Version] = []
    for item in beat_plugins:
        parsed_version = _parse_beat_version(item.get("version"))
        if parsed_version is not None:
            parsed_versions.append(parsed_version)

    if not parsed_versions:
        return BeatVersionCheckState.UNKNOWN, ""

    latest_version = max(parsed_versions)
    if latest_version >= Version(UPTIME_CHECK_BEAT_MIN_VERSION):
        return BeatVersionCheckState.PASS, str(latest_version)
    return BeatVersionCheckState.TOO_OLD, str(latest_version)


@final
class TaskManager:
    """
    拨测任务管理器

    封装任务部署、启动、停止等完整流程
    """

    def __init__(
        self,
        task: UptimeCheckTaskModel,
        on_deploy_success: Callable[[UptimeCheckTaskModel], None] | None = None,
    ):
        """
        初始化任务管理器

        Args:
            task: 拨测任务模型实例
            on_deploy_success: 部署成功后的回调钩子函数，接收 task 作为参数
        """
        self.task = task
        self.bk_tenant_id = bk_biz_id_to_bk_tenant_id(task.bk_biz_id)
        self.on_deploy_success = on_deploy_success

        # 初始化服务
        self.subscription_service = SubscriptionService(bk_biz_id=task.bk_biz_id)

        self.data_access_service = DataAccessService(
            bk_tenant_id=self.bk_tenant_id, bk_biz_id=task.bk_biz_id, protocol=task.protocol
        )
        self.deploy_policy = UptimeCheckDeployPolicy(task=task, bk_tenant_id=self.bk_tenant_id)

    def test(self, node_id_list: list[int] | None = None) -> str:
        """
        测试拨测任务配置。

        下发测试配置，采集器只执行一次数据采集，直接返回采集结果，不经过计算平台。

        Args:
            node_id_list: 节点ID列表；为空时使用任务关联的所有节点。

        Returns:
            测试结果消息。

        Raises:
            TestTaskError: 测试失败时抛出异常。

        Note:
            权限检查（如公共节点权限）应由调用方在上层实现，底座不负责权限校验。
        """
        config = self.task.config or {}
        protocol = self.task.protocol

        # 1) 获取节点信息：如果传入 node_id_list 则按ID筛选，否则用任务关联节点
        if node_id_list is None:
            all_nodes = self.task.nodes.all()
        else:
            # 兼容历史数据：部分节点可能未回填 bk_tenant_id（为空），此时允许走测试流程
            all_nodes = UptimeCheckNodeModel.objects.filter(id__in=node_id_list).filter(
                Q(bk_tenant_id=self.bk_tenant_id) | Q(bk_tenant_id="")
            )

        biz_nodes: list[UptimeCheckNodeModel] = []
        common_nodes: list[UptimeCheckNodeModel] = []
        for node in all_nodes:
            # 测试前回填 host_id（如果无法回填，也允许走 ip + plat_id 测试）
            node.set_host_id()
            if node.is_common:
                common_nodes.append(node)
            else:
                biz_nodes.append(node)

        # 2) 版本校验：仅拦截「有记录但版本过低」的节点
        # 无记录（未经节点管理订阅安装）或版本无法解析时无法判定采集器不可用，
        # 放行并交由第 3 步的测试下发实测兜底，避免把登记缺失误报成版本过低。
        bk_host_ids = list(dict.fromkeys(node.bk_host_id for node in all_nodes if node.bk_host_id))
        # 不传节点的 bk_biz_id：公共节点的主机属于其他业务，节点也可能挂在负数空间下。
        # 业务交给 V3 按 CMDB 中主机实际所属业务推导（推导为空即主机已不在 CMDB 时报错）；
        # V2 只按主机查询，不访问 CMDB。
        all_plugin = host_queries.beat_plugin_status(
            bk_tenant_id=self.bk_tenant_id, bk_biz_ids=None, bk_host_ids=bk_host_ids
        )
        if not all_plugin:
            # 未查到任何主机插件记录：可能是任务没有节点，也可能是节点管理里这些主机
            # 从未安装过该插件。接口异常会抛 BkApiError。V3 下账号只有部分业务的 plugin_view，
            # 且请求的业务都不在授权范围内时，节点管理返回空列表而不是无权限错误。
            # 空列表无法判定版本，不按接口故障处理，只记录以便排查校验被整体跳过。
            logger.warning(
                "skip bkmonitorbeat version check due to empty plugin list, bk_host_ids=%s",
                bk_host_ids,
            )
        too_old_nodes: list[str] = []
        for plugin in all_plugin:
            node_display = f"{plugin.get('inner_ip') or plugin.get('inner_ipv6')}-{plugin.get('bk_cloud_id')}"
            state, beat_version = _check_beat_version(plugin.get("plugin_status"))
            if state is BeatVersionCheckState.PASS:
                continue
            if state is BeatVersionCheckState.TOO_OLD:
                too_old_nodes.append(f"{node_display}({beat_version})")
                continue
            # 无记录 / 版本字段为空 / 版本无法解析：无法据此判定采集器不可用，
            # 放行并由第 3 步测试下发实测兜底，此处留痕便于回溯放行了哪些主机。
            logger.warning(
                "skip bkmonitorbeat version check due to unknown state, "
                "bk_host_id=%s, node=%s, plugin_status=%s, total=%s",
                plugin.get("bk_host_id"),
                node_display,
                plugin.get("plugin_status"),
                len(all_plugin),
            )
        if too_old_nodes:
            raise TestTaskError(
                _("部分节点 %(plugin)s 版本过低，要求 %(min_version)s 及以上，当前版本：%(nodes)s")
                % {
                    "plugin": UPTIME_CHECK_BEAT_PLUGIN_NAME,
                    "min_version": UPTIME_CHECK_BEAT_MIN_VERSION,
                    "nodes": ",".join(too_old_nodes),
                }
            )

        # 回填、版本校验和下发使用同一批节点。等待外部接口期间若目标发生变化，禁止按旧 IP 兜底。
        target_fields = ("pk", "bk_tenant_id", "bk_biz_id", "is_common", "ip", "plat_id", "bk_host_id", "is_deleted")
        expected_targets = {tuple(getattr(node, field) for field in target_fields) for node in all_nodes}
        if expected_targets != set(all_nodes.values_list(*target_fields)):
            raise TestTaskError(_("拨测节点目标已变更，请重新测试"))

        # 3) 下发测试并收集结果
        success: list[dict[str, Any]] = []

        # 3.1) 非公共业务节点：可一次性按 host 列表下发
        if biz_nodes:
            collector = UptimeCheckCollector(bk_biz_id=biz_nodes[0].bk_biz_id)

            node_list: list[dict[str, Any]] = []
            for node in biz_nodes:
                if node.bk_host_id:
                    node_list.append({"bk_host_id": node.bk_host_id})
                else:
                    node_list.append({"ip": node.ip, "plat_id": node.plat_id})

            biz_result = collector.test(
                task={"config": config, "protocol": protocol, "bk_biz_id": self.task.bk_biz_id},
                hosts=node_list,
                bk_tenant_id=self.bk_tenant_id,
            )

            if len(biz_result["failed"]):
                err_msg = ""
                for err_obj in biz_result["failed"]:
                    err_msg += (
                        _(" 节点:") + f"{err_obj['bk_host_id']}|{err_obj.get('ip', '')}" + " - " + err_obj["errmsg"]
                    )
                raise TestTaskError(_("部分节点测试失败:%s") % err_msg, data=biz_result["failed"])
            success = success + biz_result["success"]

        # 3.2) 公共业务节点：可能遇到业务权限问题，逐个节点下发
        if common_nodes:
            common_result: list[dict[str, Any]] = []
            for node in common_nodes:
                collector = UptimeCheckCollector(bk_biz_id=node.bk_biz_id)
                node_list = (
                    [{"bk_host_id": node.bk_host_id}] if node.bk_host_id else [{"ip": node.ip, "plat_id": node.plat_id}]
                )
                result = collector.test(
                    bk_tenant_id=self.bk_tenant_id,
                    task={"config": config, "protocol": protocol, "bk_biz_id": self.task.bk_biz_id},
                    hosts=node_list,
                )
                common_result.append(result)

            common_failed = [r["failed"][0] for r in common_result if len(r["failed"])]
            common_success = [r["success"][0] for r in common_result if len(r["success"])]

            if len(common_failed):
                err_msg = ""
                for err_obj in common_failed:
                    err_msg += (
                        _(" 节点:") + f"{err_obj['bk_host_id']}|{err_obj.get('ip', '')}" + " - " + err_obj["errmsg"]
                    )
                raise TestTaskError(_("部分节点测试失败:%s") % err_msg, data=common_failed)
            success = success + common_success

        # 4) 解析结果：从 log_content 提取 error_code 并映射为错误信息
        try:
            if not success:
                raise TestTaskError(_("采集器无返回"))

            # 对照下发时的节点定位失败结果，避免同 IP 跨区误报或逐条回查数据库。
            names_by_host: defaultdict[int, list[str]] = defaultdict(list)
            names_by_address: defaultdict[tuple[str | None, int | None], list[str]] = defaultdict(list)
            for node in all_nodes:
                if node.bk_host_id:
                    names_by_host[node.bk_host_id].append(node.name)
                names_by_address[node.ip, node.plat_id].append(node.name)

            ok_result: list[str] = []
            fail_result: list[str] = []
            for success_info in success:
                log_content = success_info.get("log_content")
                assert isinstance(log_content, str)
                content_list = [line for line in log_content.split("\n") if line.startswith("{")]
                if protocol == UptimeCheckTaskModel.Protocol.ICMP:
                    failed_content_list = [
                        content
                        for content in content_list
                        if int(json.loads(content).get("dimensions")["error_code"]) != 0
                    ]
                else:
                    failed_content_list = [
                        content for content in content_list if json.loads(content).get("error_code") != 0
                    ]
                result_msg_map = (
                    RESULT_MSG | UDP_RESULT_MSG if protocol == UptimeCheckTaskModel.Protocol.UDP else RESULT_MSG
                )
                error_message: list[str] = []
                for failed_content in failed_content_list:
                    failed_content_dict = json.loads(failed_content)
                    error_code = str(
                        failed_content_dict["dimensions"]["error_code"]
                        if protocol == UptimeCheckTaskModel.Protocol.ICMP
                        else failed_content_dict["error_code"]
                    )
                    msg = result_msg_map.get(error_code, _("采集器返回未知错误码（%s）") % error_code)

                    error_message.append(
                        "{} {} {}".format(
                            failed_content_dict.get("target_host", ""),
                            failed_content_dict.get("message", ""),
                            msg,
                        )
                    )

                if not failed_content_list:
                    ok_result.append(RESULT_MSG["0"])
                else:
                    host_id = success_info.get("bk_host_id")
                    if host_id:
                        names = names_by_host.get(host_id, [])
                        fallback = f"bk_host_id:{host_id}"
                    else:
                        ip, cloud_id = success_info.get("ip"), success_info.get("bk_cloud_id")
                        names = names_by_address.get((ip, cloud_id), []) if ip and cloud_id is not None else []
                        fallback = f"{ip}|{cloud_id}" if cloud_id is not None else str(ip or "-")
                    label = names[0] if len(names) == 1 else fallback
                    fail_result.append("node:{node}, log:{log}".format(node=label, log=" | ".join(error_message)))

            if len(fail_result):
                raise TestTaskError("\n".join(fail_result))
            if not ok_result:
                raise TestTaskError(_("采集器无返回"))
            return ok_result[0]

        except KeyError:
            err_msg = ""
            if success:
                err_msg = str(success[0].get("log_content", ""))
            raise TestTaskError(err_msg if err_msg else _("采集器无返回"))
        except ValueError:
            raise TestTaskError(_("采集器返回结果校验失败，请重试"))
        except TestTaskError:
            raise
        except Exception as e:
            logger.exception(e)
            raise TestTaskError(_("校验测试结果时发生异常，请联系系统管理员"))

    def deploy(self) -> str:
        """部署任务

        完整的部署流程:
        1. 数据接入(申请DataID)
        2. 更新任务状态为启动中
        3. 判断是新增还是更新
        4. 创建/更新订阅
        5. 启用订阅
        6. 更新任务状态

        Returns:
            "success" 表示成功

        Raises:
            Exception: 部署失败时抛出异常
        """
        logger.info(f"开始部署拨测任务: task_id={self.task.pk}, protocol={self.task.protocol}")

        try:
            by_policy = self._use_deploy_policy()
            if by_policy:
                # 本轮下发的任何步骤之前先作废上一轮的执行记录：数据接入、回填主机 ID 失败或期间发生
                # 轮询时，都不能用上一轮的结果确认本轮
                self.deploy_policy.discard_last_execution()

            # 数据接入(获取或创建DataID)
            use_custom, data_id = self.data_access_service.get_or_create_data_id(
                independent=self.task.indepentent_dataid or independent_dataid_enabled()
            )

            # 更新任务状态
            self.task.status = UptimeCheckTaskStatus.STARTING.value
            self.task.save()

            # 修改节点管理日志

            UptimeCheckTaskCollectorLog.objects.filter(task_id=self.task.pk).update(is_deleted=True)

            if by_policy:
                # 节点管理 V3：声明部署策略并执行，结果由状态刷新按执行记录汇总
                self._deploy_by_policy(data_id=data_id, use_custom_report=use_custom)
            else:
                self._deploy_by_subscription(data_id=data_id, use_custom_report=use_custom)

            # 下发请求被受理后才记录独立接入，节点管理 V3 的执行结果由后续轮询确认。
            if use_custom and not self.task.indepentent_dataid:
                self.task.indepentent_dataid = True
                self.task.save(update_fields=["indepentent_dataid"])

            # 执行部署成功回调钩子(如:追加指标缓存)
            if self.on_deploy_success:
                try:
                    self.on_deploy_success(self.task)
                except Exception as hook_error:
                    logger.warning(f"部署成功回调执行失败: task_id={self.task.pk}, error={hook_error}")

            logger.info(f"拨测任务部署成功: task_id={self.task.pk}")
            return "success"

        except Exception as e:
            logger.error(f"拨测任务部署失败: task_id={self.task.pk}, error={e}")
            self.task.status = UptimeCheckTaskStatus.START_FAILED.value
            self.task.save()
            raise

    def start(self, operator: str) -> str:
        """
        启动任务

        完整流程:
        1. 前置检查是否有运行中的启停任务
        2. 如果没有订阅则执行deploy
        3. 如果有订阅则更新状态,启用订阅并执行START操作
        4. 更新任务状态为运行中

        Returns:
            "success" 表示成功

        Raises:
            Exception: 启动失败时抛出异常
        """
        logger.info(f"启动拨测任务: task_id={self.task.pk}")

        if self._use_deploy_policy():
            return self._start_by_policy(operator)

        # 步骤1: 前置检查是否有运行中的启停任务
        try:
            subscriptions = self._get_existing_subscriptions()
            if subscriptions:
                subscription_id = subscriptions[0]
                instance_list, _ = batch_get_subscription_task_result(
                    bk_tenant_id=self.bk_tenant_id,
                    params={"subscription_id": safe_int(subscription_id)},
                )
                for instance in instance_list:
                    status = instance.get("status")
                    if status in ["PENDING", "RUNNING"]:
                        raise Exception(f"存在运行中的启停任务(status={status}),请稍后再试")
        except Exception as e:
            logger.error(f"拨测任务启停前置检查失败: {e}")
            raise

        try:
            # 步骤2: 判断是否需要deploy
            if not subscriptions:
                # 没有订阅,执行完整部署
                return self.deploy()

            # 步骤3: 更新状态为启动中
            self.task.status = UptimeCheckTaskStatus.STARTING.value
            self.task.update_user = operator
            self.task.save(update_fields=["status", "update_user", "update_time"])

            # 步骤4: 启用订阅
            for subscription in subscriptions:
                switch_subscription(
                    bk_tenant_id=self.bk_tenant_id,
                    subscription_id=safe_int(subscription),
                    action="enable",
                )

            # 步骤5: 执行START操作
            action_name = f"bkmonitorbeat_{self.task.protocol.lower()}"
            for subscription in subscriptions:
                run_subscription(
                    bk_tenant_id=self.bk_tenant_id,
                    subscription_id=safe_int(subscription),
                    actions={action_name: "START"},
                )

            # 步骤6: 更新状态为运行中
            self.task.status = UptimeCheckTaskStatus.RUNNING.value
            self.task.update_user = operator
            self.task.save(update_fields=["status", "update_user", "update_time"])

            logger.info(f"拨测任务启动成功: task_id={self.task.pk}")
            return "success"

        except Exception as e:
            logger.error(f"拨测任务启动失败: task_id={self.task.pk}, error={e}")
            self.task.status = UptimeCheckTaskStatus.START_FAILED.value
            self.task.update_user = operator
            self.task.save(update_fields=["status", "update_user", "update_time"])
            raise

    def stop(self, operator: str) -> str:
        """
        停止任务

        完整流程:
        1. 前置检查是否有运行中的启停任务
        2. 检查订阅是否存在
        3. 更新状态为停止中,关闭订阅并执行STOP操作
        4. 更新任务状态为已停止

        Returns:
            "success" 表示成功

        Raises:
            Exception: 停止失败时抛出异常
        """
        logger.info(f"停止拨测任务: task_id={self.task.pk}")

        if self._use_deploy_policy():
            return self._stop_by_policy(operator)

        # 步骤1: 前置检查是否有运行中的启停任务
        try:
            subscriptions = self._get_existing_subscriptions()
            if not subscriptions:
                raise Exception("拨测任务对应订阅信息不存在")

            subscription_id = subscriptions[0]
            instance_list, _ = batch_get_subscription_task_result(
                bk_tenant_id=self.bk_tenant_id,
                params={"subscription_id": safe_int(subscription_id)},
            )
            for instance in instance_list:
                status = instance["status"]
                if status in ["PENDING", "RUNNING"]:
                    raise Exception(f"存在运行中的启停任务(status={status}),请稍后再试")
        except Exception as e:
            logger.error(f"拨测任务启停前置检查失败: {e}")
            raise

        # 步骤2: 更新状态为停止中
        self.task.status = UptimeCheckTaskStatus.STOPING.value
        self.task.update_user = operator
        self.task.save(update_fields=["status", "update_user", "update_time"])

        try:
            # 步骤3: 关闭订阅
            for subscription in subscriptions:
                switch_subscription(
                    bk_tenant_id=self.bk_tenant_id,
                    subscription_id=safe_int(subscription),
                    action="disable",
                )

            # 步骤4: 执行STOP操作
            action_name = f"bkmonitorbeat_{self.task.protocol.lower()}"
            for subscription in subscriptions:
                run_subscription(
                    bk_tenant_id=self.bk_tenant_id,
                    subscription_id=safe_int(subscription),
                    actions={action_name: "STOP"},
                )

            # 步骤5: 更新状态为已停止
            self.task.status = UptimeCheckTaskStatus.STOPED.value
            self.task.update_user = operator
            self.task.save(update_fields=["status", "update_user", "update_time"])

            logger.info(f"拨测任务停止成功: task_id={self.task.pk}")
            return "success"

        except Exception as e:
            logger.error(f"拨测任务停止失败: task_id={self.task.pk}, error={e}")
            self.task.status = UptimeCheckTaskStatus.STOP_FAILED.value
            self.task.update_user = operator
            self.task.save(update_fields=["status", "update_user", "update_time"])
            raise

    def delete(self, operator: str) -> None:
        """
        删除任务

        删除所有关联的订阅
        """
        logger.info(f"删除拨测任务: task_id={self.task.pk}")

        if self._use_deploy_policy():
            # 部署策略没有删除接口，切换为反相后保留，由节点管理持续确保子配置不存在
            record = self.deploy_policy.binding()
            if record and record.ensure_absent and record.last_workflow_id and self._withdraw_in_progress():
                # 反相执行还在进行（页面删除运行中的任务会先停用再删除），不再叠加一次；
                # 已结束（包括失败）或停用在提交前失败时照常执行反相，保留重试清理的路径
                logger.info(f"拨测任务的反相执行仍在进行，删除时不再重复: task_id={self.task.pk}")
                return
            self.deploy_policy.withdraw()
            return

        action_name = f"bkmonitorbeat_{self.task.protocol.lower()}"
        subscriptions = self._get_existing_subscriptions()

        # 先关闭订阅
        for subscription_id in subscriptions:
            switch_subscription(
                bk_tenant_id=self.bk_tenant_id,
                subscription_id=safe_int(subscription_id),
                action="disable",
            )

        # 再删除订阅
        for subscription_id in subscriptions:
            run_subscription(
                bk_tenant_id=self.bk_tenant_id,
                subscription_id=safe_int(subscription_id),
                actions={action_name: "UNINSTALL_AND_DELETE"},
            )

        # 标记订阅为已删除
        UptimeCheckTaskSubscription.objects.filter(uptimecheck_id=self.task.pk).update(
            is_deleted=True, update_user=operator, update_time=datetime.now()
        )

    def _deploy_by_subscription(self, data_id: int, use_custom_report: bool) -> None:
        """V2：按节点业务生成订阅配置并创建/更新订阅。"""
        # 准备节点数据
        nodes: list[dict[str, Any]] = []
        for node in self.task.nodes.all():
            nodes.append(
                {"bk_biz_id": node.bk_biz_id, "bk_host_id": node.bk_host_id, "ip": node.ip, "plat_id": node.plat_id}
            )

        # 生成订阅配置
        task_group_id = self._get_task_group_id()
        subscription_configs = self.subscription_service.generate_subscription_config(
            task_id=self.task.pk,
            protocol=self.task.protocol,
            config=self.task.config or {},
            nodes=nodes,
            data_id=data_id,
            labels=self.task.labels or {},
            task_group_id=task_group_id,
            use_custom_report=use_custom_report,
        )

        existing_subscriptions = self._get_existing_subscriptions()

        # 判断是新增还是更新
        if not existing_subscriptions:
            # 新增流程
            self._handle_create_subscriptions(subscription_configs)
        else:
            # 更新流程
            self._handle_update_subscriptions(subscription_configs, existing_subscriptions)

    def _deploy_by_policy(self, data_id: int, use_custom_report: bool) -> None:
        """V3：一个任务一条部署策略，上下文与订阅步骤一致，跨业务节点由策略按主机所属业务拆分范围。"""
        template_name, context = self.subscription_service.generate_sub_config_context(
            task_id=self.task.pk,
            protocol=self.task.protocol,
            config=self.task.config or {},
            data_id=data_id,
            labels=self.task.labels or {},
            task_group_id=self._get_task_group_id(),
            use_custom_report=use_custom_report,
        )
        host_ids = self._get_node_host_ids()
        self._check_beat_installed(host_ids)
        self.deploy_policy.deploy(template_name, context, host_ids)

    def _check_beat_installed(self, host_ids: list[int]) -> None:
        """节点管理 V3 只给有 bkmonitorbeat 进程记录的主机生成子配置，缺失的节点不下发，直接报出。"""
        missing = set(self.deploy_policy.hosts_without_beat(host_ids))
        if not missing:
            return
        # 只按主机 ID 添加的节点没有记录 IP，用主机 ID 标识
        labels = {
            int(node.bk_host_id): f"{node.name}({node.ip or f'主机 {node.bk_host_id}'})"
            for node in self.task.nodes.all()
            if node.bk_host_id
        }
        raise DeployTaskError(
            _("以下拨测节点未在节点管理 V3 中安装 bkmonitorbeat，无法下发：%s")
            % ",".join(labels.get(host_id, str(host_id)) for host_id in sorted(missing))
        )

    def _get_node_host_ids(self) -> list[int]:
        """拨测节点对应的主机ID；只有 IP + 云区域的节点先回填主机ID，仍查不到则不下发。"""
        host_ids: list[int] = []
        missing_nodes: list[str] = []
        for node in self.task.nodes.all():
            bk_host_id = node.bk_host_id or node.set_host_id()
            if bk_host_id:
                host_ids.append(int(bk_host_id))
            else:
                missing_nodes.append(f"{node.name}({node.ip})")
        if missing_nodes:
            raise DeployTaskError(_("以下拨测节点未查到主机ID，无法下发：%s") % ",".join(missing_nodes))
        if not host_ids:
            raise DeployTaskError(_("拨测任务没有可下发的节点"))
        return host_ids

    def _use_deploy_policy(self) -> bool:
        """判断是否走部署策略；空绑定先按策略名找回远端策略，再按绑定、订阅和开关判断。"""
        self.deploy_policy.recover_policy_id()
        return use_deploy_policy(self.task.pk)

    def _policy_execution_running(self) -> bool:
        """部署策略最近一次执行是否还在进行。

        汇总状态失败优先于执行中，部分主机失败时其他主机可能仍在执行，需要逐台判断。
        """
        state = self.deploy_policy.execution_state()
        return bool(
            state
            and (
                state.state in (DeployState.DISPATCHING, DeployState.RUNNING)
                or any(host.state is DeployState.RUNNING for host in state.hosts)
            )
        )

    def _withdraw_in_progress(self) -> bool:
        """删除前判断已提交的反相执行是否还在进行；查询失败时按已结束处理，宁可再执行一次反相。"""
        try:
            return self._policy_execution_running()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"查询拨测任务反相执行状态失败，删除时重新执行反相: task_id={self.task.pk}, error={e}")
            return False

    def _check_policy_not_running(self) -> None:
        """部署策略最近一次执行未结束时不允许启停，与订阅的前置检查一致。"""
        if self._policy_execution_running():
            raise DeployTaskError(_("存在运行中的启停任务，请稍后再试"))

    def _start_by_policy(self, operator: str) -> str:
        """V3 启动：恢复正向声明并按当前配置重新下发，结果由状态刷新确认。"""
        self._check_policy_not_running()
        self.task.update_user = operator
        self.task.save(update_fields=["update_user", "update_time"])
        return self.deploy()

    def _stop_by_policy(self, operator: str) -> str:
        """V3 停止：切换为反相并执行，节点管理删除各节点上的子配置，不卸载 bkmonitorbeat。"""
        if not self.deploy_policy.binding():
            raise DeployTaskError(_("拨测任务对应部署策略不存在"))
        self._check_policy_not_running()

        self.task.status = UptimeCheckTaskStatus.STOPING.value
        self.task.update_user = operator
        self.task.save(update_fields=["status", "update_user", "update_time"])
        try:
            self.deploy_policy.withdraw()
        except Exception as e:
            logger.error(f"拨测任务停止失败: task_id={self.task.pk}, error={e}")
            self.task.status = UptimeCheckTaskStatus.STOP_FAILED.value
            self.task.save(update_fields=["status", "update_time"])
            raise

        self.task.status = UptimeCheckTaskStatus.STOPED.value
        self.task.save(update_fields=["status", "update_time"])
        logger.info(f"拨测任务停止成功: task_id={self.task.pk}")
        return "success"

    def _get_task_group_id(self) -> str:
        """获取任务分组ID"""
        try:
            # groups是通过related_name获取的
            task_group_ids: list[int] = list(self.task.groups.values_list("id", flat=True))
            task_group_ids.sort()
            if not task_group_ids:
                return "0"
            return ",".join(map(str, task_group_ids))
        except Exception:
            return "0"

    def _get_existing_subscriptions(self) -> list[int]:
        """获取已存在的订阅"""
        subscriptions = UptimeCheckTaskSubscription.objects.filter(
            uptimecheck_id=self.task.pk,
            is_deleted=False,  # 添加is_deleted过滤
        ).values_list("subscription_id", flat=True)

        return list(subscriptions)

    def _handle_create_subscriptions(self, subscription_configs: list[dict[str, Any]]) -> None:
        """处理创建订阅"""
        logger.info(f"创建新订阅: task_id={self.task.pk}, count={len(subscription_configs)}")

        for config in subscription_configs:
            subscription_params = CreateSubscriptionParams(
                steps=config["steps"],
                run_immediately=config["run_immediately"],
                scope=config["scope"],
            )

            if "target_hosts" in config:
                subscription_params["target_hosts"] = config["target_hosts"]

            # 向节点管理创建订阅（关键操作：保留少量日志）
            result = create_subscription(bk_tenant_id=self.bk_tenant_id, params=subscription_params)
            logger.info(
                "订阅创建成功: task_id=%s, subscription_id=%s, bk_biz_id=%s",
                self.task.pk,
                result.get("subscription_id"),
                config.get("scope", {}).get("bk_biz_id"),
            )

            # 保存订阅关系
            UptimeCheckTaskSubscription.objects.create(
                uptimecheck_id=self.task.pk,
                subscription_id=result["subscription_id"],
                bk_biz_id=config["scope"]["bk_biz_id"],
            )

        # 启用订阅
        subscriptions = self._get_existing_subscriptions()
        for subscription_id in subscriptions:
            switch_subscription(
                bk_tenant_id=self.bk_tenant_id,
                subscription_id=safe_int(subscription_id),
                action="enable",
            )

    def _handle_update_subscriptions(
        self, subscription_configs: list[dict[str, Any]], existing_subscriptions: list[int]
    ) -> None:
        """处理更新订阅"""
        logger.info(f"更新订阅: task_id={self.task.pk}")

        # 先关闭所有订阅
        for subscription_id in existing_subscriptions:
            switch_subscription(
                bk_tenant_id=self.bk_tenant_id,
                subscription_id=safe_int(subscription_id),
                action="disable",
            )

        # 获取现有订阅的详细信息
        existing_sub_details = list(
            UptimeCheckTaskSubscription.objects.filter(
                subscription_id__in=existing_subscriptions,
                is_deleted=False,
            ).values("subscription_id", "bk_biz_id")
        )

        # 构建业务ID到订阅ID的映射
        biz_to_sub = {sub["bk_biz_id"]: sub["subscription_id"] for sub in existing_sub_details}

        # 分类处理: 更新/新增/删除
        create_configs: list[dict[str, Any]] = []
        delete_sub_ids = list(biz_to_sub.keys())

        for config in subscription_configs:
            bk_biz_id = config["scope"]["bk_biz_id"]

            if bk_biz_id in biz_to_sub:
                # 更新
                subscription_id = biz_to_sub[bk_biz_id]
                update_params = UpdateSubscriptionParams(
                    subscription_id=subscription_id,
                    steps=config["steps"],
                    run_immediately=True,
                    scope=config.get("scope"),
                )
                update_subscription(
                    bk_tenant_id=self.bk_tenant_id,
                    params=update_params,
                )
                logger.info(
                    "订阅更新成功: task_id=%s, subscription_id=%s, bk_biz_id=%s",
                    self.task.pk,
                    subscription_id,
                    bk_biz_id,
                )
                delete_sub_ids.remove(bk_biz_id)
            else:
                # 新增
                create_configs.append(config)

        # 删除不再需要的订阅
        if delete_sub_ids:
            action_name = f"bkmonitorbeat_{self.task.protocol.lower()}"
            for bk_biz_id in delete_sub_ids:
                subscription_id = biz_to_sub[bk_biz_id]
                run_subscription(
                    bk_tenant_id=self.bk_tenant_id,
                    subscription_id=safe_int(subscription_id),
                    actions={action_name: "UNINSTALL_AND_DELETE"},
                )
                logger.info(
                    "订阅删除成功: task_id=%s, subscription_id=%s, bk_biz_id=%s",
                    self.task.pk,
                    subscription_id,
                    bk_biz_id,
                )
                UptimeCheckTaskSubscription.objects.filter(subscription_id=subscription_id).update(is_deleted=True)

        # 创建新订阅
        for config in create_configs:
            subscription_params = CreateSubscriptionParams(
                steps=config["steps"],
                run_immediately=config["run_immediately"],
                scope=config["scope"],
            )
            if "target_hosts" in config:
                subscription_params["target_hosts"] = config["target_hosts"]

            result = create_subscription(bk_tenant_id=self.bk_tenant_id, params=subscription_params)
            logger.info(
                "订阅创建成功: task_id=%s, subscription_id=%s, bk_biz_id=%s",
                self.task.pk,
                result.get("subscription_id"),
                config.get("scope", {}).get("bk_biz_id"),
            )
            UptimeCheckTaskSubscription.objects.create(
                uptimecheck_id=self.task.pk,
                subscription_id=result["subscription_id"],
                bk_biz_id=config["scope"]["bk_biz_id"],
            )

        # 重新启用所有订阅
        subscriptions = self._get_existing_subscriptions()
        for subscription_id in subscriptions:
            switch_subscription(
                bk_tenant_id=self.bk_tenant_id,
                subscription_id=safe_int(subscription_id),
                action="enable",
            )

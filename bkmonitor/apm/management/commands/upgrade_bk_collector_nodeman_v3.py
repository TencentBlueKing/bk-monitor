"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import re
import sys
import time
from collections import Counter, defaultdict
from itertools import chain
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

from django.conf import settings
from django.core.management import BaseCommand, CommandError

from bkmonitor.utils.tenant import get_local_tenant_id, set_local_tenant_id
from core.drf_resource import api
from metadata.models.bk_collector import BkCollectorDeployPolicy

PLUGIN_NAME = BkCollectorDeployPolicy.PLUGIN_NAME
PAGE_SIZE = 500
WORKFLOW_TERMINAL_STATUSES = {"success", "failed", "partial_failed"}
WORKFLOW_NOT_FOUND = "not_found"
# V2 进程只有这两种状态可视为已停止，unknown 等状态不能当作已停止
V2_STOPPED_STATUSES = {"stopped", "unregister"}
# 节点管理子配置的 set 字段：deploy_policy_<部署策略ID>；文件名格式随节点管理版本变化（如追加 _host_<主机ID>），不用于识别
SUB_CONFIG_SET_PATTERN = re.compile(r"^deploy_policy_(\d+)$")

ACTION_UPGRADE = "upgrade"
ACTION_SUB_CONFIG = "sub_config"
ACTION_SKIP = "skip"

# stop_v2 中 GSE 报告 V2 未运行时节点管理直接结束任务的动作：未托管的遗留进程也会走到这里，需上机确认
ACTION_V2_NOT_ALIVE = "finish_if_plugin_process_not_alive_v2"

# 只读查询的重试：网关 502/504、节点管理滚动重启等临时错误，按次数线性退避，最多等待约 100 秒
QUERY_RETRY_TIMES = 5
QUERY_RETRY_INTERVAL = 10


def _chunks(values: list, size: int) -> Iterator[list]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _query(func: Callable, **kwargs):
    """调用节点管理只读查询接口，临时错误时重试；安装、启停、执行策略等提交类接口不能重试"""
    for attempt in range(1, QUERY_RETRY_TIMES + 1):
        try:
            return func(**kwargs)
        except Exception as e:  # noqa
            if attempt == QUERY_RETRY_TIMES:
                raise
            interval = QUERY_RETRY_INTERVAL * attempt
            sys.stderr.write(f"[retry {attempt}/{QUERY_RETRY_TIMES - 1}] query failed, retry in {interval}s: {e}\n")
            time.sleep(interval)


def _list_all(func: Callable, bk_tenant_id: str, items_key: str = "items", **kwargs) -> list[dict]:
    """拉取节点管理分页列表接口的全部数据"""
    items, offset = [], 0
    while True:
        data = _query(func, bk_tenant_id=bk_tenant_id, page={"offset": offset, "limit": PAGE_SIZE}, **kwargs) or {}
        batch = data.get(items_key) or []
        items.extend(batch)
        offset += len(batch)
        if not batch or offset >= int(data.get("total") or 0):
            return items


def _process_info(process: dict | None) -> dict:
    return (process or {}).get("process_info") or {}


def _v2_alive(v2_status: str) -> bool:
    """有 V2 进程记录且不是已停止状态"""
    return bool(v2_status) and v2_status not in V2_STOPPED_STATUSES


@dataclass
class HostState:
    """单台主机的升级状态，任一步骤失败后记录 error，不再进入后续步骤"""

    bk_host_id: int
    bk_biz_id: int = 0
    # 节点管理中的 V2 进程记录状态，只用于展示；空字符串表示没有记录（V2 数据未迁移时均为空）
    v2_status: str = ""
    v3_status: str = ""  # 空字符串表示没有 V3 进程
    policy_ids: set[int] = field(default_factory=set)
    action: str = ""
    result: str = ""
    error: str = ""
    warnings: list[str] = field(default_factory=list)
    v2_stopped: bool = False  # 本次 stop_v2 任务成功，且未确认 V2 仍在运行
    stage: str = ""  # 最后确认完成的步骤，中断时用于判断主机实际状态
    workflows: dict[str, str] = field(default_factory=dict)  # 步骤 -> 节点管理任务 ID，供人工核实

    def plan(self):
        # 目标主机以监控部署策略为准（Proxy 与 CUSTOM_REPORT_DEFAULT_PROXY_IP），不依赖节点管理的 V2 记录
        if not self.policy_ids:
            self._skip("no deploy policy covers this host, V3 would run without any sub config")
        elif self.v3_status == "running":
            self.action = ACTION_SUB_CONFIG
        else:
            # 无 V3 或 V3 未运行：装 V3（已装则跳过）、补子配置、停 V2（GSE 上 V2 未运行时直接跳过）、拉起 V3
            self.action = ACTION_UPGRADE

    def fail(self, error: str):
        if not self.error:
            self.error = error

    def _skip(self, reason: str):
        self.action = ACTION_SKIP
        self.result = reason


class Command(BaseCommand):
    """bk-collector 节点管理 V3 平滑升级：V2 机器上先装 V3 不启动，下发全部子配置后再切换进程

    主线（每个租户依次执行）：
    1. --refresh 时先同步执行各场景的定时下发逻辑，按当前 Proxy 与 CUSTOM_REPORT_DEFAULT_PROXY_IP 新建或更新策略。
       打开开关后立即迁移时定时任务可能尚未建全策略，需带上该参数
    2. 盘点主机：以监控部署策略覆盖的主机为准，按 V3 进程状态生成计划；节点管理中 V2 运行但不在任何策略内的主机
       只列出不处理。默认只打印计划（dry run），加 --confirm 才执行后续步骤
    3. 无 V3 进程的主机调用 install_no_start 安装 V3（不启动，进程记录为 stopped）
    4. 下发主机应有的全部子配置：先等覆盖它的策略最近一次执行结束，再执行主机上还没有、最近一次执行未成功
       下发到该主机、或已更新但执行未成功的策略（重跑时已下发的跳过）；节点管理对未运行的 V3 进程用 NoReload 流程写入子配置，
       对运行中的进程写入并 reload。等待子任务结束后按主机核对每条策略的子配置都已存在
    5. stop_v2 停止 V2 进程：节点管理直接查询 GSE 上的 V2 进程，未运行时跳过，不依赖 V2 进程数据迁移；
       GSE 报告未运行而跳过停止时在结果中提示上机确认（未托管的遗留进程也会如此）
    6. start 拉起 V3 进程，确认节点管理记录为 running 且 auto_start=true

    主机按 --host_batch_size 分批执行第 3~6 步，某批有失败主机时停止后续批次。
    任一步骤失败的主机不进入后续步骤；查询接口重试耗尽等异常不中断命令，结果中给出每台主机最后确认的步骤
    与节点管理任务 ID。重复执行会按当前状态续跑：已装 V3 不重装、已下发的策略不重复执行、
    V2 已停止时 stop_v2 直接结束，V3 已运行的主机只下发子配置，可用于 collector 后装或重装后立即下发。
    节点管理的进程状态是同步快照，切换后需在主机上确认端口已由 V3 进程监听。
    第 5、6 步之间该主机不上报数据，属于预期停机窗口。
    --prepare_only 只执行到第 4 步，V2 保持运行、V3 保持停止，便于先在机器上对比两边配置；
    之后去掉该参数重跑即从第 4 步续跑（已装的 V3 不重装）。

    策略执行分批进行（含刷新中新建、更新策略后的立即执行）：每执行 --batch_size 条等待 --batch_interval 秒。
    节点管理按主机逐个渲染子配置，单步超时 60 秒，短时间触发大量策略会导致渲染超时、子配置未下发。
    """

    help = "upgrade bk-collector from nodeman V2 to V3 smoothly, and ensure V3 sub configs of deploy policies"

    DEFAULT_BATCH_SIZE = 10
    DEFAULT_HOST_BATCH_SIZE = 1000
    DEFAULT_BATCH_INTERVAL = 30
    DEFAULT_TIMEOUT = 900
    POLL_INTERVAL = 5

    def add_arguments(self, parser):
        parser.add_argument("--bk_tenant_id", type=str, default=None, help="only handle this tenant")
        parser.add_argument(
            "--bk_host_ids",
            type=str,
            default="",
            help="comma separated host ids, only handle these hosts (requires --bk_tenant_id)",
        )
        parser.add_argument(
            "--refresh",
            action="store_true",
            help="recalculate target hosts and create/update policies of all scenes before upgrading",
        )
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="execute the plan, otherwise only print it",
        )
        parser.add_argument(
            "--prepare_only",
            action="store_true",
            help="only install V3 without starting it and deliver sub configs, keep V2 running",
        )
        parser.add_argument(
            "--batch_size",
            type=int,
            default=self.DEFAULT_BATCH_SIZE,
            help=f"execute policies in batches of this size, 0 means no batching (default {self.DEFAULT_BATCH_SIZE})",
        )
        parser.add_argument(
            "--batch_interval",
            type=float,
            default=self.DEFAULT_BATCH_INTERVAL,
            help=f"seconds to wait between batches (default {self.DEFAULT_BATCH_INTERVAL})",
        )
        parser.add_argument(
            "--host_batch_size",
            type=int,
            default=self.DEFAULT_HOST_BATCH_SIZE,
            help="upgrade hosts in batches of this size, the next batch starts only when the previous one has "
            f"no failure, 0 means all hosts in one batch (default {self.DEFAULT_HOST_BATCH_SIZE})",
        )
        parser.add_argument(
            "--timeout",
            type=int,
            default=self.DEFAULT_TIMEOUT,
            help=f"seconds to wait for nodeman workflows of each step (default {self.DEFAULT_TIMEOUT})",
        )

    def handle(self, *args, **options):
        if not BkCollectorDeployPolicy.is_enabled():
            raise CommandError(
                "ENABLE_BK_COLLECTOR_NODEMAN_V3 is disabled, bk-collector is still delivered by NodeMan V2"
            )

        bk_tenant_id = options.get("bk_tenant_id")
        host_ids = self._parse_host_ids(options.get("bk_host_ids"))
        if host_ids and not bk_tenant_id:
            raise CommandError("--bk_host_ids requires --bk_tenant_id")
        batch_size = options.get("batch_size")
        batch_interval = options.get("batch_interval")
        if batch_size < 0 or batch_interval < 0:
            raise CommandError("--batch_size and --batch_interval must not be negative")
        self.host_batch_size = options.get("host_batch_size")
        if self.host_batch_size < 0:
            raise CommandError("--host_batch_size must not be negative")
        self.timeout = options.get("timeout")
        if self.timeout <= 0:
            raise CommandError("--timeout must be positive")
        self.confirm = options.get("confirm")
        self.prepare_only = options.get("prepare_only")

        tenant_ids = [bk_tenant_id] if bk_tenant_id else [tenant["id"] for tenant in api.bk_login.list_tenant()]
        failed = 0
        origin_tenant_id = get_local_tenant_id()
        try:
            with BkCollectorDeployPolicy.execute_in_batches(batch_size, batch_interval, on_wait=self._on_batch_wait):
                for index, tenant_id in enumerate(tenant_ids):
                    # 刷新与策略执行依赖线程内租户
                    set_local_tenant_id(tenant_id)
                    failed += self._handle_tenant(tenant_id, host_ids, refresh=options.get("refresh"))
                    if failed and tenant_ids[index + 1 :]:
                        # 与主机分批一致：出现失败即停止，避免同一问题扩散到其他租户
                        self.stdout.write(f"skip remaining tenants {tenant_ids[index + 1 :]} after failures")
                        break
        finally:
            # 结束后恢复线程内租户，避免影响同进程后续逻辑
            set_local_tenant_id(origin_tenant_id)

        if not self.confirm:
            self.stdout.write("dry run only, add --confirm to execute")
        elif failed:
            raise CommandError(f"{failed} hosts failed, fix the errors above and run again to resume")

    @staticmethod
    def _parse_host_ids(value: str | None) -> set[int]:
        try:
            return {int(host_id) for host_id in (value or "").split(",") if host_id.strip()}
        except ValueError:
            raise CommandError(f"invalid --bk_host_ids: {value}")

    def _on_batch_wait(self, executed: int, interval: float):
        self.stdout.write(f"[batch] {executed} policies executed, wait {interval:g}s before next batch")

    @staticmethod
    def _tenant_label(bk_tenant_id: str) -> str:
        """输出中的租户标识：单租户环境内部固定使用默认租户，不展示，避免与其他平台的单租户 ID 混淆"""
        return f" {bk_tenant_id}" if settings.ENABLE_MULTI_TENANT_MODE else ""

    def _handle_tenant(self, bk_tenant_id: str, host_ids: set[int], refresh: bool) -> int:
        if settings.ENABLE_MULTI_TENANT_MODE:
            self.stdout.write(f"===== tenant {bk_tenant_id}")
        if refresh and self.confirm:
            self._refresh(bk_tenant_id)
        elif refresh:
            self.stdout.write("[refresh] skipped in dry run, the plan is based on current policies")

        hosts, policies = self._collect_hosts(bk_tenant_id, host_ids)
        self._print_hosts("plan", hosts, policies)
        if not self.confirm:
            return 0

        self._upgrade_in_batches(bk_tenant_id, hosts, policies)
        self._print_hosts("result", hosts, policies)
        return sum(1 for host in hosts if host.error)

    def _upgrade_in_batches(
        self, bk_tenant_id: str, hosts: list[HostState], policies: dict[int, BkCollectorDeployPolicy]
    ):
        """按主机分批升级，某批有失败时不再处理后续批次，避免同一问题扩散到全部主机"""
        active = [host for host in hosts if host.action != ACTION_SKIP]
        batches = list(_chunks(active, self.host_batch_size or len(active) or 1))
        for index, batch in enumerate(batches, start=1):
            self.stdout.write(f"[host batch {index}/{len(batches)}] hosts: {[host.bk_host_id for host in batch]}")
            self._upgrade(bk_tenant_id, batch, policies)
            if any(host.error for host in batch):
                for host in chain.from_iterable(batches[index:]):
                    host.result = "not executed: previous host batch failed, run again to resume"
                return

    def _refresh(self, bk_tenant_id: str):
        """同步执行各场景的定时下发逻辑，与 celery 定时任务走同一套代码"""
        from apm.core.platform_config import PlatformConfig
        from apm.models import ApmApplication
        from apm.task.tasks import refresh_apm_application_config
        from metadata.models import CustomReportSubscription, LogGroup, LogSubscriptionConfig
        from metadata.task.ping_server import refresh_ping_conf

        tenant = self._tenant_label(bk_tenant_id)
        self._run(f"apm_platform{tenant}", PlatformConfig.refresh, bk_tenant_id)

        applications = ApmApplication.objects.filter(bk_tenant_id=bk_tenant_id, is_enabled=True)
        for bk_biz_id, app_name in applications.values_list("bk_biz_id", "app_name"):
            self._run(
                f"apm_application{tenant} {bk_biz_id}-{app_name}",
                refresh_apm_application_config,
                bk_biz_id,
                app_name,
                skip_k8s=True,
            )

        log_groups = LogGroup.objects.filter(
            bk_tenant_id=bk_tenant_id, is_enable=True, is_need_deploy_collector_config=True
        )
        for log_group in log_groups:
            self._run(
                f"custom_log{tenant} {log_group.bk_biz_id}-{log_group.log_group_name}",
                LogSubscriptionConfig.refresh,
                log_group,
            )

        self._run(
            f"custom_report{tenant}",
            CustomReportSubscription.refresh_collector_custom_conf,
            bk_tenant_id=bk_tenant_id,
            deploy_targets=("node_man",),
        )

        # 只遍历该租户的主机，避免改动其他租户的 PingServer 策略
        self._run(
            f"ping_server{tenant}",
            refresh_ping_conf,
            PLUGIN_NAME,
            bk_tenant_id=bk_tenant_id,
        )

    def _run(self, name: str, func: Callable, *args, **kwargs):
        # 各场景内部会自行记录单个资源的异常，这里只兜底整体失败，最终结果以策略记录为准
        try:
            func(*args, **kwargs)
            self.stdout.write(f"[refresh] {name} done")
        except Exception as e:  # noqa
            self.stderr.write(f"[refresh failed] {name}: {e}")

    def _collect_hosts(
        self, bk_tenant_id: str, host_ids: set[int]
    ) -> tuple[list[HostState], dict[int, BkCollectorDeployPolicy]]:
        """盘点主机：未指定主机时取 V2 运行中的主机与策略覆盖的主机"""
        policies: dict[int, BkCollectorDeployPolicy] = {}
        host_policy_ids: dict[int, set[int]] = defaultdict(set)
        for policy in BkCollectorDeployPolicy.objects.filter(bk_tenant_id=bk_tenant_id).order_by("id"):
            if not policy.deploy_policy_id:
                self.stderr.write(
                    f"[missing] {policy.scene} {policy.resource_key}: no deploy policy, check worker logs"
                )
                continue
            policies[policy.deploy_policy_id] = policy
            for host_id in policy.bk_host_ids or []:
                host_policy_ids[int(host_id)].add(policy.deploy_policy_id)

        v2_processes = self._list_processes(api.node_man_v3.list_v2_processes, bk_tenant_id, host_ids or None)
        v3_processes = self._list_processes(api.node_man_v3.list_processes, bk_tenant_id, host_ids or None)
        if not host_ids:
            v2_alive = {
                host_id for host_id, process in v2_processes.items() if _v2_alive(_process_info(process).get("status"))
            }
            host_ids = v2_alive | set(host_policy_ids)

        hosts = []
        for host_id in sorted(host_ids):
            v2_process, v3_process = v2_processes.get(host_id), v3_processes.get(host_id)
            host = HostState(
                bk_host_id=host_id,
                bk_biz_id=int((v3_process or v2_process or {}).get("bk_biz_id") or 0),
                v2_status=_process_info(v2_process).get("status") or "",
                v3_status=_process_info(v3_process).get("status") or "",
                policy_ids=host_policy_ids.get(host_id, set()),
            )
            host.plan()
            hosts.append(host)
        return hosts, policies

    @staticmethod
    def _list_processes(func: Callable, bk_tenant_id: str, host_ids: Iterable[int] | None) -> dict[int, dict]:
        """按主机查询 bk-collector 进程，host_ids 为 None 时查询租户下全部主机"""
        conditions = {"plugin_name": [PLUGIN_NAME]}
        if host_ids is None:
            batches = [conditions]
        else:
            batches = [{**conditions, "bk_host_id": chunk} for chunk in _chunks(sorted(host_ids), PAGE_SIZE)]
        processes = {}
        for exact_include_conditions in batches:
            for process in _list_all(func, bk_tenant_id, exact_include_conditions=exact_include_conditions):
                processes[int(process["bk_host_id"])] = process
        return processes

    def _upgrade(self, bk_tenant_id: str, hosts: list[HostState], policies: dict[int, BkCollectorDeployPolicy]):
        try:
            self._upgrade_steps(bk_tenant_id, hosts, policies)
        except Exception as e:  # noqa
            # 查询重试耗尽等异常不中断命令：按主机记录最后确认的步骤与任务 ID，输出结果供运维核实与恢复
            for host in hosts:
                if host.action != ACTION_SKIP:
                    host.fail(f"interrupted after {host.stage or 'plan'}: {e}")

        for host in hosts:
            if host.action == ACTION_SKIP:
                continue
            if host.error and host.v2_stopped:
                # V2 已停而 V3 未拉起时该主机不上报数据，需尽快处理后重跑
                host.error = f"V2 STOPPED BUT V3 NOT RUNNING, {host.error}"
            elif not host.error:
                host.result = self._success_result(host.action)

    def _upgrade_steps(self, bk_tenant_id: str, hosts: list[HostState], policies: dict[int, BkCollectorDeployPolicy]):
        to_install = [host for host in hosts if host.action == ACTION_UPGRADE and not host.v3_status]
        installed = self._run_plugin_workflow(
            bk_tenant_id, "install_no_start", api.node_man_v3.install_plugin_no_start, to_install
        )
        self._verify_v3(bk_tenant_id, installed, expect_running=False)

        active = [host for host in hosts if host.action != ACTION_SKIP and not host.error]
        self._ensure_sub_configs(bk_tenant_id, active, policies)
        for host in active:
            if not host.error:
                host.stage = "sub_config"
        if not self.prepare_only:
            self._switch(bk_tenant_id, active)

    def _switch(self, bk_tenant_id: str, hosts: list[HostState]):
        """停止 V2 后拉起 V3，V2 未确认停止的主机不拉起 V3"""
        to_stop = [host for host in hosts if host.action == ACTION_UPGRADE and not host.error]
        stopped = self._run_plugin_workflow(bk_tenant_id, "stop_v2", api.node_man_v3.stop_plugin_v2, to_stop)
        for host in stopped:
            # 先标记，后续核对查询失败中断时也能识别出 V2 已停、需尽快处理的主机
            host.v2_stopped = True
        self._verify_v2_stopped(bk_tenant_id, stopped)

        to_start = [host for host in hosts if host.action == ACTION_UPGRADE and not host.error]
        started = self._run_plugin_workflow(bk_tenant_id, "start", api.node_man_v3.start_plugin, to_start)
        self._verify_v3(bk_tenant_id, started, expect_running=True)

    def _success_result(self, action: str) -> str:
        if action == ACTION_SUB_CONFIG:
            return "sub configs ensured"
        if self.prepare_only:
            return "prepared: V3 stopped with sub configs, V2 not touched"
        return "upgraded: V2 stopped, V3 started"

    def _run_plugin_workflow(
        self, bk_tenant_id: str, name: str, func: Callable, hosts: list[HostState]
    ) -> list[HostState]:
        """提交一个批量插件任务并等待结束，返回任务中执行成功的主机"""
        if not hosts:
            return []
        host_ids = [host.bk_host_id for host in hosts]
        try:
            result = func(
                bk_tenant_id=bk_tenant_id,
                plugin=[{"bk_host_id": host_id, "plugin_name": PLUGIN_NAME} for host_id in host_ids],
            )
            workflow_id = (result or {}).get("workflow_id") or ""
            if not workflow_id:
                raise ValueError("no workflow_id returned")
        except Exception as e:  # noqa
            for host in hosts:
                host.fail(f"{name} submit failed: {e}")
            return []

        self.stdout.write(f"[{name}] workflow {workflow_id}, hosts: {host_ids}")
        for host in hosts:
            host.workflows[name] = workflow_id
        workflow = self._wait_workflows(name, api.node_man_v3.list_plugin_workflows, bk_tenant_id, [workflow_id])
        workflow_status = (workflow.get(workflow_id) or {}).get("status") or "unfinished"
        operations = self._host_operations(bk_tenant_id, workflow_id, host_ids)

        succeeded = []
        for host in hosts:
            states = operations.get(host.bk_host_id) or []
            if states and all(state == "success" for _, state in states):
                host.stage = name
                if any(action == ACTION_V2_NOT_ALIVE for action, _ in states):
                    host.warnings.append(
                        "GSE reported V2 not running and stop_v2 skipped stopping, "
                        "check on the host that no unmanaged V2 process holds the ports"
                    )
                succeeded.append(host)
                continue
            detail = ", ".join(f"{action}={state}" for action, state in states) or "no operation"
            host.fail(f"{name} workflow {workflow_id} {workflow_status}: {detail}")
        self.stdout.write(f"[{name}] {workflow_status}, succeeded {len(succeeded)}/{len(hosts)}")
        return succeeded

    def _verify_v3(self, bk_tenant_id: str, hosts: list[HostState], expect_running: bool):
        host_ids = [host.bk_host_id for host in hosts]
        processes = self._list_processes(api.node_man_v3.list_processes, bk_tenant_id, host_ids) if hosts else {}
        for host in hosts:
            process_info = _process_info(processes.get(host.bk_host_id))
            host.v3_status = process_info.get("status") or ""
            if not host.v3_status:
                host.fail("V3 process not found")
            elif expect_running and (host.v3_status != "running" or not process_info.get("auto_start")):
                host.fail(
                    f"V3 process is {host.v3_status}, auto_start={process_info.get('auto_start')} after start, "
                    "check whether V2 process still holds the ports on the host"
                )

    def _verify_v2_stopped(self, bk_tenant_id: str, hosts: list[HostState]):
        """stop_v2 成功表示 GSE 上 V2 已停止或 GSE 报告其未运行；有 V2 记录时再核对一次记录状态"""
        host_ids = [host.bk_host_id for host in hosts]
        processes = self._list_processes(api.node_man_v3.list_v2_processes, bk_tenant_id, host_ids) if hosts else {}
        for host in hosts:
            host.v2_status = _process_info(processes.get(host.bk_host_id)).get("status") or ""
            if _v2_alive(host.v2_status):
                host.v2_stopped = False
                host.fail(f"V2 process is still {host.v2_status} after stop_v2, V3 not started")

    def _ensure_sub_configs(
        self, bk_tenant_id: str, hosts: list[HostState], policies: dict[int, BkCollectorDeployPolicy]
    ):
        """下发主机应有的全部子配置，等待子任务结束后核对每台主机的子配置

        首次执行时主机上没有子配置，覆盖它的策略全部执行；重跑时跳过已下发的策略。
        策略刚被 --refresh 或定时任务更新时新内容仍在异步下发，已有的同名子配置可能是旧内容：
        先等这些策略最近一次执行结束，未成功下发到主机、或已更新但本轮未成功执行的策略同样重新执行。
        """
        if not hosts:
            return
        failed_latest = self._latest_execution_failures(bk_tenant_id, hosts)
        missing = {
            host.bk_host_id: host.policy_ids - self._deployed_policy_ids(bk_tenant_id, host.bk_host_id)
            for host in hosts
        }
        total = sum(len(host.policy_ids) for host in hosts)
        self.stdout.write(
            f"[sub_config] {total - sum(len(ids) for ids in missing.values())}/{total} sub configs already delivered, "
            f"{sum(len(ids) for ids in failed_latest.values())} need re-execution as latest execution not succeeded"
        )
        for host in hosts:
            missing[host.bk_host_id] |= failed_latest.get(host.bk_host_id, set())
        policy_ids = sorted(set().union(*missing.values()))
        if not policy_ids:
            return
        hosts = [host for host in hosts if missing[host.bk_host_id]]

        self.stdout.write(f"[sub_config] execute {len(policy_ids)} deploy policies for {len(hosts)} hosts")
        policy_errors: dict[int, str] = {}
        executions: dict[str, int] = {}
        for policy_id in policy_ids:
            try:
                executions[policies[policy_id].execute()] = policy_id
            except Exception as e:  # noqa
                policy_errors[policy_id] = f"execute failed: {e}"

        # 父流程只代表派发，子配置写入在其关联的插件子任务中
        parents = self._wait_workflows(
            "sub_config dispatch", api.node_man_v3.list_deploy_policy_workflows, bk_tenant_id, list(executions)
        )
        child_ids = set()
        for workflow_id, policy_id in executions.items():
            parent = parents.get(workflow_id) or {}
            if parent.get("status") != "success":
                policy_errors[policy_id] = f"dispatch {workflow_id} {parent.get('status') or 'unfinished'}"
            child_ids.update(
                child["workflow_id"] for child in parent.get("children") or [] if child.get("type") == "plugin"
            )
        self._wait_workflows("sub_config", api.node_man_v3.list_plugin_workflows, bk_tenant_id, list(child_ids))

        host_errors: dict[int, list[str]] = defaultdict(list)
        host_ids = [host.bk_host_id for host in hosts]
        for child_id in sorted(child_ids):
            for host_id, states in self._host_operations(bk_tenant_id, child_id, host_ids).items():
                host_errors[host_id].extend(
                    f"{child_id} {action}={state}" for action, state in states if state != "success"
                )

        for host in hosts:
            errors = host_errors.get(host.bk_host_id, [])
            errors += [
                f"policy {policy_id} {policy_errors[policy_id]}"
                for policy_id in sorted(host.policy_ids & set(policy_errors))
            ]
            if not errors:
                not_found = sorted(host.policy_ids - self._deployed_policy_ids(bk_tenant_id, host.bk_host_id))
                if not_found:
                    errors.append(f"sub configs of policies {not_found} not found")
            if errors:
                host.fail(f"sub config not ready: {'; '.join(errors[:5])}" + (" ..." if len(errors) > 5 else ""))

    def _latest_execution_failures(self, bk_tenant_id: str, hosts: list[HostState]) -> dict[int, set[int]]:
        """等待覆盖这些主机的策略最近一次执行结束，返回 主机 -> 最近一次执行未成功下发到该主机的策略

        最近一次执行的任务 ID 由策略执行时写入；节点管理已清理的任务不再等待。
        派发失败或等待超时的策略按未成功处理，由调用方重新执行并核对。
        指纹为空的策略在节点管理中已更新但本轮执行未成功（如执行提交失败，任务 ID 仍是上一轮的），
        主机上的同名子配置是旧内容，同样按未成功处理。
        """
        policy_ids = {policy_id for host in hosts for policy_id in host.policy_ids}
        records = BkCollectorDeployPolicy.objects.filter(bk_tenant_id=bk_tenant_id, deploy_policy_id__in=policy_ids)
        unsettled: set[int] = set(records.filter(fingerprint="").values_list("deploy_policy_id", flat=True))
        latest = dict(
            records.exclude(fingerprint="")
            .exclude(last_workflow_id="")
            .values_list("last_workflow_id", "deploy_policy_id")
        )
        parents = self._wait_workflows(
            "latest execution dispatch",
            api.node_man_v3.list_deploy_policy_workflows,
            bk_tenant_id,
            list(latest),
            skip_not_found=True,
        )
        child_policies: dict[str, int] = {}
        for workflow_id, policy_id in latest.items():
            parent = parents.get(workflow_id)
            if parent is None:
                # 等待超时仍未结束
                unsettled.add(policy_id)
                continue
            if parent.get("status") == WORKFLOW_NOT_FOUND:
                continue
            if parent.get("status") != "success":
                unsettled.add(policy_id)
            for child in parent.get("children") or []:
                if child.get("type") == "plugin":
                    child_policies[child["workflow_id"]] = policy_id
        children = self._wait_workflows(
            "latest execution",
            api.node_man_v3.list_plugin_workflows,
            bk_tenant_id,
            list(child_policies),
            skip_not_found=True,
        )

        failures: dict[int, set[int]] = defaultdict(set)
        host_ids = [host.bk_host_id for host in hosts]
        for child_id, policy_id in child_policies.items():
            child = children.get(child_id)
            if child is None:
                unsettled.add(policy_id)
                continue
            if child.get("status") in ("success", WORKFLOW_NOT_FOUND):
                continue
            for host_id, states in self._host_operations(bk_tenant_id, child_id, host_ids).items():
                if any(state != "success" for _, state in states):
                    failures[host_id].add(policy_id)
        for host in hosts:
            failures[host.bk_host_id] |= host.policy_ids & unsettled
        return {host_id: policy_ids for host_id, policy_ids in failures.items() if policy_ids}

    @staticmethod
    def _deployed_policy_ids(bk_tenant_id: str, host_id: int) -> set[int]:
        data = _query(
            api.node_man_v3.list_plugin_config_files,
            bk_tenant_id=bk_tenant_id,
            bk_host_id=host_id,
            plugin_name=PLUGIN_NAME,
        )
        policy_ids = set()
        for item in (data or {}).get("items") or []:
            match = SUB_CONFIG_SET_PATTERN.match(item.get("set") or "")
            if match and not item.get("is_main_config"):
                policy_ids.add(int(match.group(1)))
        return policy_ids

    @staticmethod
    def _host_operations(bk_tenant_id: str, workflow_id: str, host_ids: list[int]) -> dict[int, list[tuple[str, str]]]:
        """查询插件任务中各主机操作的最新状态，返回 主机 -> [(当前步骤, 状态)]"""
        result: dict[int, list[tuple[str, str]]] = defaultdict(list)
        for chunk in _chunks(sorted(host_ids), PAGE_SIZE):
            operations = _list_all(
                api.node_man_v3.list_plugin_workflow_operations,
                bk_tenant_id,
                items_key="operations",
                workflow_id=workflow_id,
                exact_include_conditions={"bk_host_id": chunk},
            )
            for operation in operations:
                brief = operation.get("latest_oper_inst_brief_data") or {}
                state = (brief.get("life_cycle") or {}).get("state") or "unknown"
                action = (brief.get("latest_action_inst_brief_data") or {}).get("name") or "-"
                result[int(operation["plugin_deployment_info"]["bk_host_id"])].append((action, state))
        return result

    def _wait_workflows(
        self, name: str, func: Callable, bk_tenant_id: str, workflow_ids: list[str], skip_not_found: bool = False
    ) -> dict[str, dict]:
        """轮询任务流直到全部结束或超时，返回已结束的任务流；超时只停止等待，不终止任务

        skip_not_found 时节点管理查不到的任务（已清理）不再等待，以 not_found 状态返回，用于历史任务；
        本次提交的任务一律等待
        """
        pending = set(filter(None, workflow_ids))
        if not pending:
            return {}
        self.stdout.write(f"[{name}] waiting {len(pending)} workflows, timeout {self.timeout}s")
        finished: dict[str, dict] = {}
        deadline = time.monotonic() + self.timeout
        while True:
            found = set()
            for chunk in _chunks(sorted(pending), PAGE_SIZE):
                for workflow in _list_all(func, bk_tenant_id, exact_include_conditions={"workflow_id": chunk}):
                    found.add(workflow["workflow_id"])
                    if workflow.get("status") in WORKFLOW_TERMINAL_STATUSES:
                        finished[workflow["workflow_id"]] = workflow
                        pending.discard(workflow["workflow_id"])
            if skip_not_found:
                for workflow_id in pending - found:
                    finished[workflow_id] = {"workflow_id": workflow_id, "status": WORKFLOW_NOT_FOUND}
                pending &= found
            if not pending:
                return finished
            if time.monotonic() >= deadline:
                self.stderr.write(f"[{name}] timeout, unfinished workflows: {sorted(pending)}")
                return finished
            time.sleep(self.POLL_INTERVAL)

    def _print_hosts(self, title: str, hosts: list[HostState], policies: dict[int, BkCollectorDeployPolicy]):
        mode = " (prepare only: keep V2 running, V3 stopped)" if self.prepare_only else ""
        self.stdout.write(f"[{title}] {len(hosts)} hosts, {dict(Counter(host.action for host in hosts))}{mode}")
        for host in hosts:
            scenes = Counter(policies[policy_id].scene for policy_id in host.policy_ids)
            if host.error:
                workflows = ", ".join(f"{step}={workflow_id}" for step, workflow_id in host.workflows.items())
                outcome = f"FAILED: {host.error} [last confirmed: {host.stage or '-'}; workflows: {workflows or '-'}]"
            else:
                outcome = " ".join([host.result, *(f"WARN: {warning}" for warning in host.warnings)])
            self.stdout.write(
                f"  host={host.bk_host_id} biz={host.bk_biz_id} v2={host.v2_status or '-'} "
                f"v3={host.v3_status or '-'} policies={dict(scenes)} action={host.action} {outcome}".rstrip()
            )

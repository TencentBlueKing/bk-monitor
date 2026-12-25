"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
import time

from django.conf import settings
from django.core.cache import caches
from django.utils.translation import gettext_lazy as _

from apm.constants import (
    ACTIVE_PROFILING_PLUGIN_NAME,
    ACTIVE_PROFILING_UPGRADE_JOB_TYPE,
    ACTIVE_PROFILING_UPGRADE_PROCESSING_STATUSES,
    ACTIVE_PROFILING_UPGRADE_SUCCESS_STATUS,
    ACTIVE_PROFILING_UPGRADE_TIMEOUT_SEC,
)
from apm.core.handlers.apm_cache_handler import ApmCacheHandler
from bkmonitor.utils.request import get_request_username
from core.drf_resource import api

logger = logging.getLogger("apm")


class ActiveProfilingBeatUpgrader:
    """采集前经节点管理把主机上的 bkmonitorbeat 升级到 ACTIVE_PROFILING_PLUGIN_VERSION，与下发子配置所用的模板同版本。
    submit 只提交不等待，返回 {节点管理任务 ID: 主机 ID 列表}；结果由异步任务用 poll 逐台查询"""

    def __init__(self, bk_tenant_id):
        self.bk_tenant_id = bk_tenant_id

    def submit(self, bk_host_ids):
        """节点管理不比较版本，传入的主机都会重装并重启，调用方只传版本过低的主机。
        主机正在升级时沿用那次任务：两次安装写同一个安装包路径，同时进行会互相破坏。
        查询与登记之间隔着一次节点管理调用，加锁避免同时提交的请求各升级一次"""
        with ApmCacheHandler().distributed_lock(
            "active_profiling_beat_upgrade", ttl=60, wait_time=10, bk_tenant_id=self.bk_tenant_id
        ):
            jobs = self._submit(bk_host_ids)
        return jobs

    def _submit(self, bk_host_ids):
        running_jobs = caches["default"].get_many([self._job_cache_key(bk_host_id) for bk_host_id in bk_host_ids])
        jobs, new_host_ids = {}, []
        for bk_host_id in bk_host_ids:
            job_id = running_jobs.get(self._job_cache_key(bk_host_id))
            if job_id is None:
                new_host_ids.append(bk_host_id)
            else:
                jobs.setdefault(job_id, []).append(bk_host_id)

        if new_host_ids:
            job_id = api.node_man.plugin_operate(
                bk_tenant_id=self.bk_tenant_id,
                job_type=ACTIVE_PROFILING_UPGRADE_JOB_TYPE,
                plugin_params={
                    "name": ACTIVE_PROFILING_PLUGIN_NAME,
                    "version": settings.ACTIVE_PROFILING_PLUGIN_VERSION,
                },
                bk_host_id=new_host_ids,
            )["job_id"]
            jobs[job_id] = new_host_ids
            caches["default"].set_many(
                {self._job_cache_key(bk_host_id): job_id for bk_host_id in new_host_ids},
                ACTIVE_PROFILING_UPGRADE_TIMEOUT_SEC,
            )
        # 节点管理的任务都以管理员身份提交，触发升级的用户只有这里有记录
        logger.info(
            "[ActiveProfiling] beat upgrade submitted, operator->[%s], version->[%s], new_host_ids->[%s], jobs->[%s]",
            get_request_username(),
            settings.ACTIVE_PROFILING_PLUGIN_VERSION,
            new_host_ids,
            jobs,
        )
        return jobs

    def poll(self, jobs, deadline):
        """查询一次升级结果，返回 (升级完成的主机, {失败主机: 原因}, 还有主机在升级的任务)，任务结构与 submit 一致。
        过了 deadline 仍未完成的按失败处理。
        逐台判断而不看任务状态：被部署策略管控的主机会被节点管理忽略，全部忽略时任务状态仍是成功"""
        upgraded_host_ids, failures, pending_jobs = [], {}, {}
        failed_jobs = {}
        timed_out = time.time() > deadline
        for job_id, bk_host_ids in jobs.items():
            hosts, finished = self._query_job(job_id)
            for bk_host_id in bk_host_ids:
                host = hosts.get(bk_host_id)
                if host and host["status"] == ACTIVE_PROFILING_UPGRADE_SUCCESS_STATUS:
                    upgraded_host_ids.append(bk_host_id)
                    continue
                if host and host["status"] not in ACTIVE_PROFILING_UPGRADE_PROCESSING_STATUSES:
                    reason = host["status_display"]
                elif not host and finished:
                    # 任务刚提交时结果里还没有主机，任务结束了仍没有才是没执行
                    reason = _("节点管理没有执行该主机的升级")
                elif timed_out:
                    reason = _("等待超时")
                else:
                    pending_jobs.setdefault(job_id, []).append(bk_host_id)
                    continue
                failures[bk_host_id] = _("bkmonitorbeat 升级失败（节点管理任务 {}）：{}").format(job_id, reason)
                failed_jobs[self._job_cache_key(bk_host_id)] = job_id

        if failures:
            logger.warning("[ActiveProfiling] beat upgrade failed, failures->[%s]", failures)
            # 失败后再次提交要重新升级，不能沿用已失败的任务。同一任务的失败会被查到多次，
            # 期间主机可能已重新提交升级，只清理仍指向失败任务的登记
            current_jobs = caches["default"].get_many(list(failed_jobs))
            caches["default"].delete_many([key for key, job_id in current_jobs.items() if job_id == failed_jobs[key]])
        return upgraded_host_ids, failures, pending_jobs

    def _query_job(self, job_id):
        """返回 ({主机 ID: 该主机的结果}, 任务是否结束)；查询失败时按还没有结果处理，下次再查"""
        try:
            job = api.node_man.job_detail(bk_tenant_id=self.bk_tenant_id, id=job_id, page=1, pagesize=-1)
        except Exception:  # pylint: disable=broad-except
            logger.exception("[ActiveProfiling] query beat upgrade job failed, job_id->[%s]", job_id)
            return {}, False
        hosts = {host["bk_host_id"]: host for host in job["list"]}
        return hosts, job["status"] not in ACTIVE_PROFILING_UPGRADE_PROCESSING_STATUSES

    def _job_cache_key(self, bk_host_id):
        return f"active_profiling:beat_upgrade_job:{self.bk_tenant_id}:{bk_host_id}"

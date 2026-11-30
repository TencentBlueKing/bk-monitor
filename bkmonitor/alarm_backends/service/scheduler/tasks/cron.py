"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import datetime
import functools
import logging
import time

from celery.schedules import crontab
from celery.signals import before_task_publish
from django.conf import settings
from django.utils.module_loading import import_string

from alarm_backends.core.cluster import get_cluster
from alarm_backends.service.scheduler.app import periodic_task
from apm.task import DISCOVERY_SCHEDULED_AT, TOPO_DISCOVER_CRON, TOPO_DISCOVER_TASK_NAME
from core.prometheus import metrics

logger = logging.getLogger("cron")


@before_task_publish.connect(sender=TOPO_DISCOVER_TASK_NAME)
def stamp_discovery_schedule(headers, **kwargs):
    # Keep the original tick across broker retries and worker redelivery. Older workers ignore the header.
    headers.setdefault(DISCOVERY_SCHEDULED_AT, time.time())


@before_task_publish.connect(sender=__name__ + ".metadata_task_refresh_data_link_refresh_data_link_status")
def stamp_data_link_schedule(headers, **kwargs):
    headers.setdefault("data_link_refresh_scheduled_at", time.time())


def task_duration(task_name, queue_name=None):
    def wrapper(_func):
        @functools.wraps(_func)
        def _inner(*args, **kwargs):
            start = time.time()
            logger.info(f"^[Cron Task]({task_name})")
            exception = None
            try:
                return _func(*args, **kwargs)
            except Exception as e:
                logger.exception(f"![Cron Task]({task_name}) error: {e}")
                exception = e
                if task_name == TOPO_DISCOVER_CRON:
                    raise
            finally:
                time_cost = time.time() - start
                logger.info(f"$[Cron Task]({task_name}) cost: {time_cost}")
                metrics.CRON_TASK_EXECUTE_TIME.labels(task_name=task_name, queue=queue_name).observe(time_cost)
                metrics.CRON_TASK_EXECUTE_COUNT.labels(
                    task_name=task_name,
                    exception=exception,
                    status=metrics.StatusEnum.from_exc(exception),
                    queue=queue_name,
                ).inc()
                metrics.report_all()

        return _inner

    return wrapper


def _get_func(module_path, queue=None):
    def _inner_func(*args, **kwargs):
        try:
            process_func = import_string(module_path)
            process_func = getattr(process_func, "main", process_func)
        except ImportError:
            process_func = import_string(f"{module_path}.main")

        return task_duration(module_path, queue)(process_func)(*args, **kwargs)

    return _inner_func


def get_interval(cron_obj):
    # 获取当前时间
    now = cron_obj.now()
    # 下次执行需等待时间
    next_delta = cron_obj.remaining_estimate(now)
    # 下下次执行需等待时间
    next_next_delta = cron_obj.remaining_estimate(now + next_delta + datetime.timedelta(minutes=1))
    # 计算周期
    interval = (next_next_delta - next_delta).seconds
    return interval


queue_define = {
    # 默认周期任务
    "celery_cron": settings.DEFAULT_CRONTAB,
    "celery_action_cron": settings.ACTION_TASK_CRONTAB,
    # 耗时过大的任务单独队列
    "celery_long_task_cron": settings.LONG_TASK_CRONTAB,
}

for queue, crontab_tasks in queue_define.items():
    for module_name, cron_expr, run_type in crontab_tasks:
        # 仅在进程启动注册 beat 任务时生效；修改配置后需重启调度进程
        if module_name in settings.EXCLUDE_WORKER_TASKS:
            continue

        # 全局任务在非默认集群不执行
        if run_type == "global" and not get_cluster().is_default():
            continue

        func_name = str(module_name.replace(".", "_"))
        cron_list = cron_expr.split()
        func = _get_func(module_name, queue=queue)
        func.__name__ = func_name
        run_every = crontab(*cron_list)
        locals()[func_name] = periodic_task(
            run_every=run_every,
            ignore_result=True,
            queue=queue,
            # 超时范围: 5m-1h
            expires=min(3600, max(get_interval(run_every), 300)),
        )(func)

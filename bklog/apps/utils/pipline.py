"""
Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
License for BK-LOG 蓝鲸日志平台:
--------------------------------------------------------------------
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
We undertake not to change the open source license (MIT license) applicable to the current version of
the project delivered to anyone in the future.
"""

import datetime
import traceback
from functools import wraps

from django.utils.translation import gettext_lazy as _
from pipeline.builder import ServiceActivity, Var
from pipeline.component_framework.component import Component
from pipeline.core.flow import StaticIntervalGenerator
from pipeline.core.flow.activity import Service

from apps.log_clustering.models import ClusteringConfig
from apps.log_measure.events import PIPELINE_MONITOR_EVENT
from apps.utils.local import del_local_param, get_local_param, set_request_username
from apps.utils.log import logger


def _with_task_username(method):
    @wraps(method)
    def wrapped(self, data, *args, **kwargs):
        username = data.get_one_of_inputs("username")
        if not username:
            return method(self, data, *args, **kwargs)
        previous = get_local_param("request.username")
        set_request_username(username)
        try:
            return method(self, data, *args, **kwargs)
        finally:
            if previous is None:
                del_local_param("request.username")
            else:
                set_request_username(previous)

    return wrapped


class BaseService(Service):
    """
    服务基类
    """

    TASK_POLLING_INTERVAL = 2
    name = None

    class NodeStatus:
        RUNNING = "RUNNING"
        SUCCESS = "SUCCESS"
        FAILED = "FAILED"

    def __init__(self):
        if not self.name:
            raise Exception(_("service name 不能为None"))
        super().__init__(name=self.name)

    @_with_task_username
    def execute(self, data, parent_data, is_raise_exception=False):
        reason = ""
        root_pipeline_id = getattr(self, "root_pipeline_id", "")
        node_id = getattr(self, "id", "")
        exc_info = ""
        logger.info(
            _("开始{name} pipeline_id=>{pipeline_id} node_id=>{node_id} ").format(
                name=self.name, pipeline_id=root_pipeline_id, node_id=node_id
            )
        )

        index_set_id = data.get_one_of_inputs("index_set_id")
        common_params = {
            "index_set_id": index_set_id,
            "pipline_id": root_pipeline_id,
            "node_id": node_id,
            "node_name": self.__class__.__name__,
        }

        if index_set_id:
            ClusteringConfig.update_task_details(
                **common_params,
                status=self.NodeStatus.RUNNING,
            )

        try:
            result = self._execute(data, parent_data)
            if not result:
                logger.info(_("{name}失败").format(name=self.name))
        except Exception as err:  # pylint:disable=broad-except
            logger.exception(f"[{self.name}]pipeline_id=>{self.root_pipeline_id} node_id=>{self.id} {err}")
            reason = _("[{name}] {reason}").format(name=self.name, reason=str(err))
            data.outputs.ex_data = reason
            logger.error(_("{name}失败: {reason}").format(name=self.name, reason=reason))

            if is_raise_exception:
                raise Exception(reason)
            result = False
            exc_info = traceback.format_exc()

        if result:
            if index_set_id:
                if not self.need_schedule():
                    ClusteringConfig.update_task_details(
                        **common_params,
                        status=self.NodeStatus.SUCCESS,
                        message="node execute success",
                    )
                else:
                    ClusteringConfig.update_task_details(
                        **common_params,
                        status=self.NodeStatus.RUNNING,
                        message="waiting for schedule",
                    )

        if not result:
            content = f"{exc_info} => {reason}"
            if index_set_id:
                ClusteringConfig.update_task_details(
                    **common_params,
                    status=self.NodeStatus.FAILED,
                    message=reason,
                    exc_info=f"execute failed: {exc_info}",
                )
                content = f"{content} (index_set_id: {index_set_id})"

            PIPELINE_MONITOR_EVENT(
                content=content,
                dimensions={"pipeline_id": root_pipeline_id, "node_id": node_id, "pipeline_name": str(self.name)},
            )
        return result

    @_with_task_username
    def schedule(self, data, parent_data, callback_data=None):
        root_pipeline_id = getattr(self, "root_pipeline_id", "")
        node_id = getattr(self, "id", "")
        exec_info = ""
        logger.info(
            _("开始轮询结果：{name} pipeline_id=>{pipeline_id} node_id=>{node_id} ").format(
                name=self.name, pipeline_id=root_pipeline_id, node_id=node_id
            )
        )
        reason = ""

        index_set_id = data.get_one_of_inputs("index_set_id")
        common_params = {
            "index_set_id": index_set_id,
            "pipline_id": root_pipeline_id,
            "node_id": node_id,
            "node_name": self.__class__.__name__,
        }

        if index_set_id:
            ClusteringConfig.update_task_details(
                **common_params,
                status=self.NodeStatus.RUNNING,
                message="doing schedule",
            )

        try:
            result = self._schedule(data, parent_data, callback_data)
            if not result:
                logger.info(_("{name}失败").format(name=self.name))
        except Exception as err:  # pylint:disable=broad-except
            logger.exception(f"[{self.name}]pipeline_id=>{self.root_pipeline_id} node_id=>{self.id} {err}")
            reason = _("[{name}] {reason}").format(name=self.name, reason=str(err))
            logger.error(_("{name}失败: {reason}").format(name=self.name, reason=reason))
            exec_info = traceback.format_exc()
            result = False

        if result:
            if index_set_id and self.is_schedule_finished():
                ClusteringConfig.update_task_details(
                    **common_params,
                    status=self.NodeStatus.SUCCESS,
                    message="node schedule success",
                )

        if not result:
            content = f"{exec_info} => {reason}"
            if index_set_id:
                ClusteringConfig.update_task_details(
                    **common_params,
                    status=self.NodeStatus.FAILED,
                    message=reason,
                    exc_info=f"schedule failed: {exec_info}",
                )
                content = f"{content} (index_set_id: {index_set_id})"

            PIPELINE_MONITOR_EVENT(
                content=content,
                dimensions={"pipeline_id": root_pipeline_id, "node_id": node_id, "pipeline_name": str(self.name)},
            )
        return result

    def _execute(self, data, parent_data):
        raise NotImplementedError

    def _schedule(self, data, parent_data, callback_data=None):
        raise NotImplementedError


class SleepTimerService(BaseService):
    __need_schedule__ = True
    interval = StaticIntervalGenerator(0)
    BK_TIMEMING_TICK_INTERVAL = int(60 * 60 * 24)
    name = "sleep_timer"

    def inputs_format(self):
        return [
            self.InputItem(
                name=_("定时时间"),
                key="bk_timing",
                type="int",
            ),
            self.InputItem(
                name=_("是否强制晚于当前时间"),
                key="force_check",
                type="bool",
            ),
        ]

    def outputs_format(self):
        return []

    def _execute(self, data, parent_data):
        timing = data.get_one_of_inputs("bk_timing")

        now = datetime.datetime.now()
        eta = now + datetime.timedelta(seconds=int(timing))
        self.logger.info(f"planning time: {eta}")
        data.outputs.timing_time = eta
        return True

    def _schedule(self, data, parent_data, callback_data=None):
        timing_time = data.outputs.timing_time

        now = datetime.datetime.now()
        t_delta = timing_time - now
        if t_delta.total_seconds() < 1:
            self.finish_schedule()

        # 如果定时时间距离当前时间的时长大于唤醒消息的有效期，则设置下一次唤醒时间为消息有效期之内的时长
        # 避免唤醒消息超过消息的有效期被清除，导致定时节点永远不会被唤醒
        if t_delta.total_seconds() > self.BK_TIMEMING_TICK_INTERVAL > 60 * 5:
            self.interval.interval = self.BK_TIMEMING_TICK_INTERVAL - 60 * 5
            wake_time = now + datetime.timedelta(seconds=self.interval.interval)
            self.logger.info(f"wake time: {wake_time}")
            return True

        # 这里减去 0.5s 的目的是尽可能的减去 execute 执行带来的误差
        self.interval.interval = t_delta.total_seconds() - 0.5
        self.logger.info(f"wake time: {timing_time}")
        return True


class SleepTimerComponent(Component):
    name = _("定时")
    code = "sleep_timer"
    bound_service = SleepTimerService


class SleepTimer:
    def __init__(self, bk_timing: int):
        self.sleep_timer = ServiceActivity(component_code="sleep_timer", name="sleep_timer")
        self.sleep_timer.component.inputs.bk_timing = Var(type=Var.SPLICE, value=bk_timing)

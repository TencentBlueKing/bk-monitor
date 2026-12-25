"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import traceback
from typing import Literal

from django.conf import settings
from django.db.transaction import on_commit
from django.utils import timezone
from django.utils.translation import gettext as _
from opentelemetry.trace import get_current_span

from alarm_backends.service.scheduler.app import app
from bkmonitor.utils.common_utils import get_local_ip
from bkmonitor.utils.custom_report_tools import custom_report_tool
from bkmonitor.utils.time_tools import strftime_local
from bkmonitor.utils.user import get_user_display_name
from common.log import logger
from rum.constants import DATABASE_CONNECTION_NAME
from rum.core.application_config import RumApplicationConfig
from rum.models import RumAppConfig, RumApplication


def _report_task_result(
    application: RumApplication, action: Literal["创建", "删除"], operator: str | None, result: str
) -> None:
    """复用 RUM 后台事件通道，上报异常不影响原任务。"""
    try:
        config = settings.APM_CUSTOM_EVENT_REPORT_CONFIG
        if not config.get("data_id") or not config.get("token"):
            return

        now = timezone.now()
        display_name = get_user_display_name(operator, bk_tenant_id=application.bk_tenant_id) if operator else "未知"
        trace_id = format(get_current_span().get_span_context().trace_id, "032x")
        content = (
            f"[RUM] [异步{action}任务] 业务：{application.bk_biz_id}，应用：{application.app_name}，"
            f"应用 ID：{application.id}，{action}人：{display_name}，{result}"
        )
        if action == "删除":
            content += f"，操作时间：{strftime_local(now)}"
        content += f"  TraceId: {trace_id}"
        event = {
            "event_name": _("监控平台 RUM 后台"),
            "target": get_local_ip(),
            "timestamp": int(now.timestamp() * 1000),
            "dimension": {"bk_biz_id": application.bk_biz_id},
            "event": {"content": content},
        }
        custom_report_tool(config["data_id"]).send_data_by_http([event], config["token"])
    except Exception:
        logger.exception(f"RUM 应用{action}事件上报失败，应用 ID：{application.id}")


def _report_create_result(application: RumApplication, retry_count: int, error: Exception | None = None) -> None:
    result = "数据源创建成功"
    if error is not None:
        # 异常原文可能含下游请求参数，按 TraceId 关联后台日志查看详情。
        result = f"数据源创建失败，当前重试次数({retry_count})，异常类型：{type(error).__name__}"
    _report_task_result(application, "创建", application.create_user, result)


@app.task(ignore_result=True, queue="celery_cron")
def create_application_async(application_id, es_storage_config, cur_retry_times=0):
    """
    异步创建 RUM 应用数据源
    """
    try:
        application = RumApplication.objects.get(id=application_id)
    except RumApplication.DoesNotExist:
        logger.error(f"[create_application_async] RumApplication(id={application_id}) not found")
        return

    try:
        application.apply_datasource(es_storage_config)
        logger.info(
            f"[create_application_async] application: {application.bk_biz_id}-{application.app_name} "
            f"datasource created successfully"
        )
    except Exception as e:
        logger.error(f"[create_application_async] app_id:{application_id} error: {e}\n{traceback.format_exc()}")
        _report_create_result(application, cur_retry_times, error=e)
        next_retry_times = cur_retry_times + 1
        if next_retry_times <= 2:
            create_application_async.apply_async(
                args=(application_id, es_storage_config, next_retry_times),
                countdown=next_retry_times * 60,
            )
        return

    _report_create_result(application, cur_retry_times)
    RumApplicationConfig.refresh_k8s([application])


@app.task(ignore_result=True, queue="celery_cron")
def delete_application_async(bk_biz_id, app_name, operator=None):
    """
    异步删除 RUM 应用
    """
    application = RumApplication.objects.filter(bk_biz_id=bk_biz_id, app_name=app_name).first()
    if not application:
        logger.info(f"[DeleteRumApplication] application: {bk_biz_id}-{app_name} not found")
        return

    try:
        warnings: list[str] = _delete_application(application)
    except Exception as exc:
        _report_task_result(application, "删除", operator, f"应用删除失败，异常类型：{type(exc).__name__}")
        raise

    result = f"应用已删除，但{'、'.join(warnings)}" if warnings else "应用删除成功"
    on_commit(
        lambda: _report_task_result(application, "删除", operator, result),
        using=DATABASE_CONNECTION_NAME,
        robust=True,
    )
    logger.info(f"[DeleteRumApplication] operator: {operator} deleted application: ({bk_biz_id}){app_name}")


def _delete_application(application: RumApplication) -> list[str]:
    """保留原有清理顺序，记录不阻断应用删除的清理异常。"""
    bk_biz_id, app_name = application.bk_biz_id, application.app_name
    warnings: list[str] = []
    # QPS 清理：将 qps 配置设为 -1（RUM 的 QPS/Apdex 统一在 RumAppConfig 中）
    try:
        qps_configs = RumAppConfig.get_configs_by_category(bk_biz_id, app_name, "qps")
        if qps_configs:
            RumAppConfig.refresh_config(
                bk_biz_id=bk_biz_id,
                app_name=app_name,
                scope_type=RumAppConfig.APPLICATION_LEVEL,
                scope_key="",
                refresh_configs=[{"config_type": "qps:default", "config_value": -1}],
            )
    except Exception as e:
        warnings.append(f"QPS 配置清理失败（{type(e).__name__}）")
        logger.warning(f"[DeleteRumApplication] clear qps config failed: {e}")

    refresh_rum_application_config(bk_biz_id, app_name)

    try:
        application.stop_rum()
    except Exception as e:
        warnings.append(f"数据源停用失败（{type(e).__name__}）")
        logger.exception(
            f"[DeleteRumApplication] stop app: {bk_biz_id}-{app_name} failed {e}\n{traceback.format_exc()}"
        )
        get_current_span().record_exception(e)

    application.delete()
    return warnings


def refresh_rum_config_to_k8s():
    """
    刷新所有 RUM 应用的 K8s 配置（获取全部数据进行批量调度）
    """
    # 获取所有启用的应用
    applications = list(RumApplication.objects.filter(is_enabled=True))
    if not applications:
        return

    try:
        RumApplicationConfig.refresh_k8s(applications)
        logger.info(f"[refresh_rum_config_to_k8s]: batch publish k8s config for {len(applications)} applications")
    except Exception as e:  # pylint: disable=broad-except
        logger.exception(f"[RefreshRumApplicationK8sConfigFailed] Err => {str(e)}; Applications => {applications}")


@app.task(ignore_result=True, queue="celery_cron")
def refresh_rum_application_config(bk_biz_id, app_name):
    _app = RumApplication.objects.get(bk_biz_id=bk_biz_id, app_name=app_name)
    RumApplicationConfig.refresh_k8s([_app])

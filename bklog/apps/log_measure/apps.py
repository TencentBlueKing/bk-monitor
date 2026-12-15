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

import sys

from bk_monitor_report import MonitorReporter
from django.apps import AppConfig
from django.conf import settings
from django.db.models.signals import post_migrate

from apps.feature_toggle.handlers.toggle import FeatureToggleObject
from apps.utils.function import ignored
from apps.utils.log import logger
from apps.utils.prometheus import REGISTRY


def repair_monitor_configs(sender, using, apps=None, plan=(), **kwargs):
    """旧迁移会吞掉初始化错误。每次部署补齐缺项，网关异常交给 migrate 报错并允许重试。"""
    if not settings.ESB_DISABLED or using != "default" or "migrate" not in sys.argv:
        return
    # flush 也会发出 post_migrate，但没有迁移状态。回退时不应重新创建上报配置。
    if apps is None or any(backwards for _, backwards in plan):
        return
    if not FeatureToggleObject.switch("monitor_report"):
        return

    from apps.log_measure.constants import BK_MONITOR_CLIENT, DATA_NAMES
    from bk_monitor.models import MonitorReportConfig

    try:
        config = apps.get_model("bk_monitor", "MonitorReportConfig")
    except LookupError:
        # 单独迁移其他应用或回退到建表之前。
        return
    # 补偿逻辑用当前模型读写，部分迁移的历史表可能还缺列（如 0001 缺 custom_report_type）。
    columns = {field.column for field in config._meta.concrete_fields}
    if any(field.column not in columns for field in MonitorReportConfig._meta.concrete_fields):
        return
    names = [item["name"] for item in DATA_NAMES]
    rows = config.objects.filter(data_name__in=names)
    # 仅补缺失或未完成的启用项，保留人工停用和列表之外的数据源。
    skip = {row.data_name for row in rows if not row.is_enable or (row.data_id and row.table_id and row.access_token)}
    pending = [item for item in DATA_NAMES if item["name"] not in skip]
    if pending:
        BK_MONITOR_CLIENT.custom_metric().migrate(data_name_list=pending, sync_enabled=False)


class MeasureConfig(AppConfig):
    name = "apps.log_measure"
    verbose_name = "measure"

    def ready(self):
        if settings.ESB_DISABLED:
            post_migrate.connect(repair_monitor_configs, sender=self, dispatch_uid="bklog repair monitor configs")
        if settings.DEBUG or not FeatureToggleObject.switch("monitor_report"):
            return
        with ignored(Exception):
            from apps.log_measure.constants import DJANGO_MONITOR_DATA_NAME
            from bk_monitor.models import MonitorReportConfig

            monitor_report_config = None
            try:
                monitor_report_config = MonitorReportConfig.objects.get(
                    data_name=DJANGO_MONITOR_DATA_NAME, is_enable=True
                )
            except MonitorReportConfig.DoesNotExist:
                logger.info(f"{DJANGO_MONITOR_DATA_NAME} data_name init failed")
                return

            if not settings.BKMONITOR_CUSTOM_PROXY_IP:
                logger.info("BKMONITOR_CUSTOM_PROXY_IP is empty, skip create reporter")
                return

            reporter = MonitorReporter(
                data_id=monitor_report_config.data_id,
                access_token=monitor_report_config.access_token,
                target=settings.APP_CODE,
                url=f"{settings.BKMONITOR_CUSTOM_PROXY_IP}/v2/push/",
                registry=REGISTRY,
            )
            reporter.start()

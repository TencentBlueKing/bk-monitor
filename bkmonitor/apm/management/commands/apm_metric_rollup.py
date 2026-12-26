"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json

from django.core.management.base import BaseCommand, CommandError

from apm.core.metric_rollup import calculation_options, describe_metric_rollup, sync_metric_rollup
from apm.models import ApmApplication


class Command(BaseCommand):
    help = "开启、关闭或查询指标预计算。首次 request 默认按累计值计算，再次执行不指定口径时沿用已有配置。"

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("request", "cancel", "status"))
        parser.add_argument("--bk-biz-id", type=int, required=True)
        parser.add_argument("--app-name", required=True)
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument(
            "--cumulative", nargs="*", metavar="SERVICE", help="全应用按累计值计算，指定服务时其余按区间值计算"
        )
        mode.add_argument(
            "--delta", nargs="*", metavar="SERVICE", help="全应用按区间值计算，指定服务时其余按累计值计算"
        )

    def handle(self, action, bk_biz_id, app_name, cumulative, delta, **options):
        services = cumulative if cumulative is not None else delta
        calculation = None
        if services is not None:
            if action != "request":
                raise CommandError("仅 request 支持指定计算方式")
            calculation = calculation_options(cumulative=cumulative is not None, services=services)
        try:
            application = ApmApplication.get_application(bk_biz_id, app_name)
            if action != "status":
                sync_metric_rollup(application.pk, enabled=action == "request", calculation=calculation)
                application.refresh_from_db()
            return json.dumps(describe_metric_rollup(application))
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

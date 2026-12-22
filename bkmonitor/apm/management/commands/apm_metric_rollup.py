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

from apm.core.metric_rollup import describe_metric_rollup
from apm.models import ApmApplication


class Command(BaseCommand):
    help = "登记、撤销或查看应用的指标预计算申请。仅修改 APM 配置，尚未下发到 Metadata。"

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("request", "cancel", "status"))
        parser.add_argument("--bk-biz-id", type=int, required=True)
        parser.add_argument("--app-name", required=True)

    def handle(self, action, bk_biz_id, app_name, **options):
        try:
            application = ApmApplication.get_application(bk_biz_id, app_name)
            previous = application.metric_rollup_requested
            if action != "status":
                application.metric_rollup_requested = action == "request"
            declaration = describe_metric_rollup(application)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        if application.metric_rollup_requested != previous:
            application.save(update_fields=["metric_rollup_requested", "update_user", "update_time"])
        return json.dumps(declaration, ensure_ascii=False, indent=2)

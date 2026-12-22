"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.core.management.base import BaseCommand, CommandError

from apm.core.metric_rollup.service import configure
from apm.models import ApmApplication, MetricRollupBinding


class Command(BaseCommand):
    help = "按应用启停指标预计算，使用 status 查看接入配置进度。"

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("start", "stop", "status"))
        parser.add_argument("--bk-biz-id", type=int, required=True)
        parser.add_argument("--app-name", required=True)
        parser.add_argument("--cluster-id", type=int)

    def handle(self, action, bk_biz_id, app_name, cluster_id, **options):
        if action != "start" and cluster_id is not None:
            raise CommandError("只有 start 可以指定 --cluster-id")
        try:
            application = ApmApplication.get_application(bk_biz_id, app_name)
            if action == "status":
                binding = MetricRollupBinding.objects.filter(pk=application.pk).first()
            else:
                binding = configure(application, action == "start", cluster_id)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        if not binding:
            return "未接入"
        return (
            f"enabled={binding.enabled} metric_enabled={application.is_enabled_metric} "
            f"cluster_id={binding.cluster_id} status={binding.status} "
            f"next_check={binding.next_check} raw={binding.raw_table_id} aggregate={binding.aggregate_table_id}"
        )

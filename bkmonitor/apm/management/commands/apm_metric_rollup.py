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

from apm.core.metric_rollup import rpc
from apm.core.metric_rollup.service import configure, route
from apm.models import ApmApplication, MetricRollupBinding


class Command(BaseCommand):
    help = "按应用启停指标预计算。mapping 仅输出对账配置，route-on 和 route-off 分别发布和撤回汇总候选。"

    def add_arguments(self, parser):
        parser.add_argument("action", choices=("start", "stop", "status", "mapping", "route-on", "route-off"))
        parser.add_argument("--bk-biz-id", type=int, required=True)
        parser.add_argument("--app-name", required=True)
        parser.add_argument("--cluster-id", type=int)
        parser.add_argument("--available-from", type=int, help="首次可用分钟终点（Unix 秒）")

    def handle(self, action, bk_biz_id, app_name, cluster_id, available_from, **options):
        if (action == "route-on") != (available_from is not None):
            raise CommandError("仅 route-on 需要 --available-from")
        if action != "start" and cluster_id is not None:
            raise CommandError("只有 start 可以指定 --cluster-id")
        try:
            application = ApmApplication.get_application(bk_biz_id, app_name)
            if action in ("route-on", "route-off"):
                binding = route(application, available_from)
            elif action in ("start", "stop"):
                binding = configure(application, action == "start", cluster_id)
            else:
                binding = MetricRollupBinding.objects.filter(pk=application.pk).first()
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        if action == "mapping":
            if not binding or not binding.aggregate_table_id:
                raise CommandError("尚未分配汇总逻辑表")
            patch = {f"{bk_biz_id}-{app_name}": {"pre_calculate": rpc.query_config(binding.aggregate_table_id)}}
            return json.dumps(patch, ensure_ascii=False, indent=2)
        if not binding:
            return "未接入"
        return (
            f"enabled={binding.enabled} metric_enabled={application.is_enabled_metric} "
            f"cluster_id={binding.cluster_id} status={binding.status} "
            f"available_from={binding.available_from} publish_pending={binding.publish_pending} "
            f"next_check={binding.next_check} raw={binding.raw_table_id} aggregate={binding.aggregate_table_id}"
        )

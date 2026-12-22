"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from apm.models import ApmApplication, MetricDataSource
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id

RPC_METRICS = tuple(
    f"rpc_{side}_handled_{suffix}"
    for side in ("client", "server")
    for suffix in ("total", "seconds_sum", "seconds_count", "seconds_bucket")
)
RPC_DIMENSIONS = """
    app_name scope_name service_name city region canary version sdk_name env_name namespace
    user_ext1 user_ext2 user_ext3 code code_type instance container_name caller_server
    caller_service caller_method caller_ip caller_container caller_con_setid caller_group
    callee_server callee_service callee_method callee_ip callee_container callee_con_setid
    le monitor_name node max_field _group target 11
""".split()


def describe_metric_rollup(application: ApmApplication) -> dict:
    """按应用当前的指标源生成接入声明。Metadata 尚未提供下发接口。"""
    if bk_biz_id_to_bk_tenant_id(application.bk_biz_id) != application.bk_tenant_id:
        raise ValueError("应用与业务租户不匹配")

    result = {
        "bk_tenant_id": application.bk_tenant_id,
        "bk_biz_id": application.bk_biz_id,
        "application_id": application.pk,
        "app_name": application.app_name,
        "requested": application.metric_rollup_requested,
    }
    if not application.metric_rollup_requested:
        return {**result, "status": "disabled"}
    if not application.is_enabled or not application.is_enabled_metric:
        return {**result, "status": "waiting_for_metric"}

    source = application.metric_datasource
    if not source or not source.is_ready() or source.bk_data_id <= 0 or source.time_series_group_id <= 0:
        return {**result, "status": "waiting_for_metric"}
    if (
        MetricDataSource.objects.filter(bk_data_id=source.bk_data_id, app_name=source.app_name)
        .exclude(pk=source.pk)
        .exists()
    ):
        raise ValueError("共享 DataID 下应用名重复，无法隔离指标")

    return {
        **result,
        "status": "pending_metadata",
        "source": source.to_json(),
        "dimension_filters": {"app_name": application.app_name},
        "metrics": RPC_METRICS,
        "dimensions": RPC_DIMENSIONS,
        "aggregation": {
            "function": "sum",
            "without": ["callee_ip", "caller_ip", "instance"],
            "window_minutes": 1,
        },
    }

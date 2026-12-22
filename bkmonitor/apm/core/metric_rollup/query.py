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

from django.conf import settings
from django.utils import timezone

from api.unify_query.query_user import backend_query_batch
from apm.core.metric_rollup import rpc
from apm.models import MetricRollupBinding
from bkm_space.utils import bk_biz_id_to_space_uid
from bkmonitor.utils.user import get_global_user
from core.drf_resource import api
from metadata.models import ResultTable, ResultTableOption
from metadata.models.space.space_table_id_redis import SpaceTableIDRedis


def check_query_disabled(binding: MetricRollupBinding) -> None:
    key = f"{binding.bk_biz_id}-{binding.app_name}"
    config = settings.APM_CUSTOM_METRIC_SDK_MAPPING_CONFIG.get(key, {}).get("pre_calculate", {})
    if not config.get("enabled", True):
        return
    tables = {binding.raw_table_id, binding.aggregate_table_id} - {""}
    if config.get("table_id") in tables or any(
        item.get("table_id") in tables for rules in config.get("metrics", {}).values() for item in rules
    ):
        raise ValueError("请先关闭该应用指向预计算表的 pre_calculate 查询")


@backend_query_batch()
def has_samples(binding: MetricRollupBinding, table_id: str) -> bool:
    """只读逻辑表。零值是样本，补点、部分响应和恢复前的数据不能放行。"""
    end = int(timezone.now().timestamp())
    start = max(int(binding.started_at.timestamp()) + 1, end - 600)
    space = bk_biz_id_to_space_uid(binding.bk_biz_id)
    if not space or end <= start:
        return False
    result = api.unify_query.query_data(
        bk_tenant_id=binding.bk_tenant_id,
        space_uid=space,
        start_time=str(start),
        end_time=str(end),
        step="60s",
        not_time_align=True,
        down_sample_range="",
        metric_merge="a",
        query_list=[
            {
                "data_source": "bkmonitor",
                "table_id": table_id,
                "field_name": "metric_value",
                "reference_name": "a",
                "function": [{"method": "sum", "dimensions": []}],
                "time_aggregation": {"function": "sum_over_time", "window": "1m"},
                "conditions": {
                    "field_list": [{"field_name": "app_name", "op": "eq", "value": [binding.app_name]}],
                    "condition_list": [],
                },
            }
        ],
    )
    status = result.get("status") or {}
    if status.get("code") or status.get("is_partial") or result.get("is_partial"):
        return False
    for series in result["series"]:
        index = series["columns"].index("_value")
        if any(row[index] is not None for row in series["values"]):
            return True
    return False


def history_start() -> int:
    now = int(timezone.now().timestamp())
    return now - now % 60 - 48 * 3600


def set_rollup(binding: MetricRollupBinding, available_from: int | None) -> None:
    """仅维护本应用的候选，保留其他规则顺序。调用方已锁定接入记录。"""
    tenant, source = binding.bk_tenant_id, binding.source_table_id
    rt = ResultTable.objects.select_for_update().get(bk_tenant_id=tenant, table_id=source)
    if rt.get_related_datasource().bk_data_id != binding.bk_data_id:
        raise ValueError("原表与应用 DataID 不匹配")
    name = ResultTableOption.OPTION_METRIC_ROLLUP_QUERY
    option = (
        ResultTableOption.objects.select_for_update().filter(bk_tenant_id=tenant, table_id=source, name=name).first()
    )
    candidates = option.get_value() if option else []
    if not isinstance(candidates, list) or not all(isinstance(item, dict) for item in candidates):
        raise ValueError("原表 metric_rollup_query 配置无效")
    rules = [item for item in candidates if item.get("target_table_id") != binding.aggregate_table_id]
    if available_from:
        if not rt.is_enable or rt.is_deleted:
            raise ValueError("原指标表已停用")
        if any(set(item.get("metrics", [])) & set(rpc.METRICS) for item in rules):
            raise ValueError("已有其他规则覆盖目标指标")
        rules.append(rpc.rollup(binding.aggregate_table_id, available_from))
    if option and candidates != rules:
        option.value = json.dumps(rules)
        option.save(update_fields=["value"])
    elif not option and rules:
        ResultTableOption.create_option(source, name, rules, get_global_user(bk_tenant_id=tenant), tenant)
    binding.available_from = available_from
    binding.publish_pending = True
    binding.next_check = timezone.now()


def publish(binding: MetricRollupBinding) -> None:
    # 等候选事务提交后再通知 BMW，避免外部读取者看到旧配置。
    SpaceTableIDRedis().push_table_id_detail(
        bk_tenant_id=binding.bk_tenant_id, table_id_list=[binding.source_table_id], is_publish=True
    )
    binding.publish_pending = False

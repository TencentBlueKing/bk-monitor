"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction

from apm.constants import DATABASE_CONNECTION_NAME
from apm.models import ApmApplication, MetricDataSource
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from bkmonitor.utils.user import get_global_user
from core.drf_resource import resource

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
WITHOUT = ["callee_ip", "caller_ip", "instance"]


def _data_id(application: ApmApplication) -> int | None:
    if bk_biz_id_to_bk_tenant_id(application.bk_biz_id) != application.bk_tenant_id:
        raise ValueError("应用与业务租户不匹配")
    if not (application.metric_precalculation_requested and application.is_enabled and application.is_enabled_metric):
        return None
    source = application.metric_datasource
    if not source or source.bk_data_id <= 0:
        return None
    if (
        MetricDataSource.objects.filter(bk_data_id=source.bk_data_id, app_name=source.app_name)
        .exclude(pk=source.pk)
        .exists()
    ):
        raise ValueError("共享 DataID 下应用名重复，无法隔离指标")
    return source.bk_data_id


def _table_ids(application_id: int, data_id: int) -> tuple[str, str]:
    suffix = f"apm_rpc_{data_id}_{application_id}"
    return f"timeseries_raw_{suffix}.__default__", f"timeseries_agg_{suffix}_swip1m.__default__"


def _table_options(application: ApmApplication, data_id: int) -> list[tuple[str, str, str, dict]]:
    raw_id, aggregate_id = _table_ids(application.pk, data_id)
    dimensions = {key: key for key in RPC_DIMENSIONS}
    dimensions.update({"target": "dimension_target", "11": "dimension_11"})
    ingest = {
        "metrics": list(RPC_METRICS),
        "dimensions": dimensions,
        "dimension_filters": {"app_name": application.app_name},
    }
    aggregate = {
        "source_table_id": raw_id,
        "without": WITHOUT,
        "window_minutes": 1,
        "output_prefix": "sum_without_ip_",
    }
    return [
        (raw_id, "APM 指标明细", "metric_ingest", ingest),
        (aggregate_id, "APM 指标分钟汇总", "metric_aggregate", aggregate),
    ]


def _set_tables(application: ApmApplication, data_id: int, enabled: bool) -> None:
    tenant = application.bk_tenant_id
    operator = get_global_user(bk_tenant_id=tenant)
    tables = _table_options(application, data_id)
    # 先停汇总，再判断明细表是否仍被其他汇总使用。
    if not enabled:
        tables.reverse()
    for table_id, name, key, option in tables:
        identity = {"bk_tenant_id": tenant, "table_id": table_id}
        try:
            table = resource.metadata.query_result_table_source(**identity)
        except ObjectDoesNotExist:
            if enabled:
                resource.metadata.create_result_table(
                    **identity,
                    bk_biz_id=application.bk_biz_id,
                    bk_data_id=data_id,
                    operator=operator,
                    table_name_zh=name,
                    data_label=table_id.split(".")[0],
                    schema_type="free",
                    is_custom_table=True,
                    is_time_field_only=True,
                    default_storage="doris",
                    option={key: option},
                )
            continue
        # 只操作本应用的表，启停不覆盖链路侧的调度配置。
        stored = table["option"].get(key, {})
        if (
            table["table_id"] != table_id
            or table["bk_biz_id"] != application.bk_biz_id
            or table["bk_data_id"] != data_id
            or any(stored.get(k) != v for k, v in option.items())
        ):
            raise ValueError(f"预计算表归属或用途不匹配 {table_id}")
        if table["is_enable"] == enabled:
            continue
        if not enabled and key == "metric_ingest":
            source = resource.metadata.query_data_source(bk_tenant_id=tenant, bk_data_id=data_id)
            if any(
                rt["option"].get("metric_aggregate", {}).get("source_table_id") == table_id
                for rt in source["result_table_list"]
            ):
                continue
        resource.metadata.modify_result_table(**identity, operator=operator, is_enable=enabled)


def describe_metric_precalculation(application: ApmApplication) -> dict[str, bool]:
    """仅当 Metadata 确认当前两张表的链路均已启用并发布时返回成功。"""
    enabled = application.metric_precalculation_requested
    data_id = _data_id(application) if enabled else None
    if not data_id or data_id != application.metric_precalculation_data_id:
        return {"enabled": enabled, "success": False}

    for table_id in _table_ids(application.pk, data_id):
        rows = resource.metadata.query_data_link_metadata(
            bk_tenant_id=application.bk_tenant_id, result_table_id=table_id
        )
        if not any(
            row.get("bk_tenant_id") == application.bk_tenant_id
            and row.get("data_id") == data_id
            and row.get("result_table_id") == table_id
            and row.get("is_result_table_enabled")
            and row.get("bkbase_status") == "Ok"
            and row.get("bkbase_table_id")
            for row in rows
        ):
            return {"enabled": enabled, "success": False}
    return {"enabled": enabled, "success": True}


@transaction.atomic(using=DATABASE_CONNECTION_NAME)
def sync_metric_precalculation(application_id: int, requested: bool | None = None) -> None:
    """串行处理同一应用的申请和指标变更，换源时在同一事务中停旧表、声明新表。"""
    application = ApmApplication.objects.select_for_update().filter(pk=application_id).first()
    if not application:
        if requested is None:
            return
        raise ValueError("应用不存在")
    previous = application.metric_precalculation_requested
    old_id = application.metric_precalculation_data_id
    if not requested and not previous and not old_id:
        return
    if requested is not None:
        application.metric_precalculation_requested = requested
    new_id = _data_id(application)
    if old_id and old_id != new_id:
        _set_tables(application, old_id, False)
    if new_id:
        _set_tables(application, new_id, True)
    if previous != application.metric_precalculation_requested or old_id != new_id:
        application.metric_precalculation_data_id = new_id
        application.save(
            update_fields=[
                "metric_precalculation_requested",
                "metric_precalculation_data_id",
                "update_user",
                "update_time",
            ]
        )

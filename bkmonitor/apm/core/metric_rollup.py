"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.db import transaction

from apm.constants import DATABASE_CONNECTION_NAME
from apm.models import ApmApplication, MetricDataSource
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from bkmonitor.utils.user import get_global_user
from core.drf_resource import resource
from metadata.models import DataSourceResultTable, ResultTable, ResultTableOption, TimeSeriesGroup
from metadata.models.data_link.metric_options import MetricAggregateOption, MetricIngestOption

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


def _source(application: ApmApplication) -> MetricDataSource | None:
    if bk_biz_id_to_bk_tenant_id(application.bk_biz_id) != application.bk_tenant_id:
        raise ValueError("应用与业务租户不匹配")
    if not (application.metric_rollup_requested and application.is_enabled and application.is_enabled_metric):
        return None
    source = application.metric_datasource
    if not source or not source.is_ready() or source.bk_data_id <= 0 or source.time_series_group_id <= 0:
        return None
    if (
        MetricDataSource.objects.filter(bk_data_id=source.bk_data_id, app_name=source.app_name)
        .exclude(pk=source.pk)
        .exists()
    ):
        raise ValueError("共享 DataID 下应用名重复，无法隔离指标")
    if not TimeSeriesGroup.objects.filter(
        pk=source.time_series_group_id,
        bk_tenant_id=application.bk_tenant_id,
        bk_biz_id__in=(0, application.bk_biz_id),
        bk_data_id=source.bk_data_id,
        table_id=source.result_table_id,
        is_delete=False,
    ).exists():
        raise ValueError("原指标时序组与应用或数据源不匹配")
    if not DataSourceResultTable.get_primary_relations(
        bk_tenant_id=application.bk_tenant_id, table_id=source.result_table_id, bk_data_id=source.bk_data_id
    ).exists():
        raise ValueError("原指标表与数据源不匹配")
    return source


def _table_ids(application_id: int, data_id: int) -> tuple[str, str]:
    suffix = f"apm_rpc_{data_id}_{application_id}"
    return f"timeseries_raw_{suffix}.__default__", f"timeseries_agg_{suffix}_swip1m.__default__"


def _table_options(application: ApmApplication, data_id: int) -> list[tuple[str, str, str, dict]]:
    raw_id, aggregate_id = _table_ids(application.pk, data_id)
    dimensions = {key: key for key in RPC_DIMENSIONS}
    dimensions.update({"target": "dimension_target", "11": "dimension_11"})
    ingest = MetricIngestOption(
        metrics=list(RPC_METRICS), dimensions=dimensions, dimension_filters={"app_name": application.app_name}
    )
    aggregate = MetricAggregateOption(
        source_table_id=raw_id,
        without=WITHOUT,
        window_minutes=1,
        output_prefix="sum_without_ip_",
    )
    return [
        (raw_id, "APM 指标明细", ResultTableOption.OPTION_METRIC_INGEST, ingest.model_dump(exclude_unset=True)),
        (
            aggregate_id,
            "APM 指标分钟汇总",
            ResultTableOption.OPTION_METRIC_AGGREGATE,
            aggregate.model_dump(exclude_unset=True),
        ),
    ]


def _set_tables(application: ApmApplication, data_id: int, enabled: bool) -> None:
    tables = _table_options(application, data_id)
    tenant = application.bk_tenant_id
    operator = get_global_user(bk_tenant_id=tenant)
    # Metadata 在事务提交后执行任务。启用时先声明来源，停用时先撤销汇总。
    if not enabled:
        tables.reverse()
    for table_id, name, key, option in tables:
        rt = ResultTable.objects.select_for_update().filter(bk_tenant_id=tenant, table_id=table_id).first()
        if not rt:
            if enabled:
                resource.metadata.create_result_table(
                    bk_tenant_id=tenant,
                    bk_biz_id=application.bk_biz_id,
                    bk_data_id=data_id,
                    operator=operator,
                    table_id=table_id,
                    table_name_zh=name,
                    data_label=table_id.split(".")[0],
                    schema_type="free",
                    is_custom_table=True,
                    is_time_field_only=True,
                    default_storage="doris",
                    option={key: option},
                )
            continue
        # 不接管同名表，也不覆盖链路侧单独调整的并发、调度和回看参数。
        stored = ResultTableOption.batch_result_table_option([table_id], bk_tenant_id=tenant)[table_id].get(key)
        if (
            rt.is_deleted
            or rt.bk_biz_id != application.bk_biz_id
            or rt.default_storage != "doris"
            or not stored
            or rt.get_related_datasource().bk_data_id != data_id
            or any(stored.get(k) != v for k, v in option.items())
        ):
            raise ValueError(f"预计算表归属或规则不匹配 {table_id}")
        if rt.is_enable == enabled:
            continue
        if (
            not enabled
            and key == ResultTableOption.OPTION_METRIC_INGEST
            and rt.metric_aggregates.filter(result_table__is_enable=True).exists()
        ):
            continue
        resource.metadata.modify_result_table(
            bk_tenant_id=tenant, table_id=table_id, operator=operator, is_enable=enabled
        )


def _status(application: ApmApplication, source: MetricDataSource | None) -> dict:
    """仅展示接入配置，任务运行和数据可用性由 Metadata 判断。"""
    submitted = application.metric_rollup_data_id
    if submitted != (source.bk_data_id if source else None):
        status = "pending_sync"
    elif submitted:
        status = "submitted"
    else:
        status = "waiting_for_metric" if application.metric_rollup_requested else "disabled"
    result = {
        "bk_tenant_id": application.bk_tenant_id,
        "bk_biz_id": application.bk_biz_id,
        "application_id": application.pk,
        "app_name": application.app_name,
        "requested": application.metric_rollup_requested,
        "status": status,
        "source": source.to_json() if source else None,
    }
    if source:
        result.update(
            metrics=RPC_METRICS,
            dimensions=RPC_DIMENSIONS,
            dimension_filters={"app_name": application.app_name},
            aggregation={"function": "sum", "without": WITHOUT, "window_minutes": 1},
        )
    if submitted:
        result["raw_table_id"], result["aggregate_table_id"] = _table_ids(application.pk, submitted)
    return result


def describe_metric_rollup(application: ApmApplication) -> dict:
    return _status(application, _source(application))


@transaction.atomic(using=DATABASE_CONNECTION_NAME)
def sync_metric_rollup(application_id: int, requested: bool | None = None) -> dict | None:
    """串行处理同一应用的申请和指标变更，换源时在同一事务中停旧表、声明新表。"""
    application = ApmApplication.objects.select_for_update().filter(pk=application_id).first()
    if not application:
        if requested is None:
            return None
        raise ValueError("应用不存在")
    previous = application.metric_rollup_requested
    old_id = application.metric_rollup_data_id
    if not requested and not previous and not old_id:
        return _status(application, None)
    if requested is not None:
        application.metric_rollup_requested = requested
    source = _source(application)
    new_id = source.bk_data_id if source else None
    if old_id and old_id != new_id:
        _set_tables(application, old_id, False)
    if new_id:
        _set_tables(application, new_id, True)
    if previous != application.metric_rollup_requested or old_id != new_id:
        application.metric_rollup_data_id = new_id
        application.save(
            update_fields=["metric_rollup_requested", "metric_rollup_data_id", "update_user", "update_time"]
        )
    return _status(application, source)

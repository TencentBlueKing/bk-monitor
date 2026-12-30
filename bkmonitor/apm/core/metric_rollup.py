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
from apm.models import ApmApplication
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
    le target
""".split()
# 汇总去掉采集器的顶层 target，业务上报的 target 保留在 dimension_target。
WITHOUT = ["callee_ip", "caller_ip", "instance", "target"]
AUTO_ROUTE = {"query_table_id": "auto"}
INCREASE = {"time_function": "increase"}


def calculation_options(*, cumulative: bool, services: list[str]) -> dict:
    """未指定服务时整表使用同一口径，否则首条规则匹配指定服务，末条覆盖其余服务。"""
    selected, fallback = (INCREASE, {}) if cumulative else ({}, INCREASE)
    if not services:
        return selected
    condition = {"field": "service_name", "operator": "in", "value": sorted(set(services))}
    return {"rules": [{"filters": [condition], **selected}, {"filters": [], **fallback}]}


def _should_enable(application: ApmApplication) -> bool:
    return application.is_enabled_metric_rollup and application.is_enabled and application.is_enabled_metric


def _data_id(application: ApmApplication) -> int | None:
    source = application.metric_datasource
    return source.bk_data_id if source and source.bk_data_id > 0 else None


def _table_ids(application_id: int, data_id: int) -> tuple[str, str]:
    suffix = f"apm_rpc_{data_id}_{application_id}"
    return f"timeseries_raw_{suffix}.__default__", f"timeseries_agg_{suffix}_swip1m.__default__"


def _table_options(application: ApmApplication, data_id: int) -> list[tuple[str, str, str, dict]]:
    raw_id, aggregate_id = _table_ids(application.pk, data_id)
    dimensions = {key: key for key in RPC_DIMENSIONS}
    dimensions["target"] = "dimension_target"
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


def _set_tables(application: ApmApplication, data_id: int, enabled: bool, calculation: dict | None) -> None:
    tenant = bk_biz_id_to_bk_tenant_id(application.bk_biz_id)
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
                if key == "metric_aggregate":
                    # None 表示沿用默认口径，空字典表示显式按区间值求和。
                    option = {**option, **AUTO_ROUTE, **(INCREASE if calculation is None else calculation)}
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
                    default_storage_config={"expire_days": 1} if key == "metric_ingest" else {},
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
        changes = {}
        if enabled and key == "metric_aggregate":
            # Metadata 全量替换 option，存量表切换到自动识别时保留调度参数和未指定的计算规则。
            updated = {**stored, **AUTO_ROUTE}
            if calculation is not None:
                updated.pop("time_function", None)
                updated.pop("rules", None)
                updated.update(calculation)
            if updated != stored:
                changes["option"] = {**table["option"], key: updated}
        if table["is_enable"] == enabled and not changes:
            continue
        if not enabled and key == "metric_ingest":
            source = resource.metadata.query_data_source(bk_tenant_id=tenant, bk_data_id=data_id)
            if any(
                rt["option"].get("metric_aggregate", {}).get("source_table_id") == table_id
                for rt in source["result_table_list"]
            ):
                continue
        resource.metadata.modify_result_table(**identity, operator=operator, is_enable=enabled, **changes)


def describe_metric_rollup(application: ApmApplication) -> dict[str, bool]:
    """APM 保存应用开关，Metadata 返回明细和汇总的整体接入结果。"""
    enabled = application.is_enabled_metric_rollup
    data_id = _data_id(application) if _should_enable(application) else None
    if not data_id:
        return {"enabled": enabled, "success": False}

    _, aggregate_id = _table_ids(application.pk, data_id)
    result = resource.metadata.query_metric_rollup(
        bk_tenant_id=bk_biz_id_to_bk_tenant_id(application.bk_biz_id), table_id=aggregate_id
    )
    return {"enabled": enabled, "success": result["success"]}


@transaction.atomic(using=DATABASE_CONNECTION_NAME)
def sync_metric_rollup(application_id: int, enabled: bool | None = None, *, calculation: dict | None = None) -> None:
    """按应用开关和指标启停状态，同步当前指标数据源的预计算配置。"""
    application = ApmApplication.objects.select_for_update().filter(pk=application_id).first()
    if not application:
        if enabled is None:
            return
        raise ValueError("应用不存在")
    if not enabled and not application.is_enabled_metric_rollup:
        return
    if enabled is not None and enabled != application.is_enabled_metric_rollup:
        application.is_enabled_metric_rollup = enabled
        application.save(update_fields=["is_enabled_metric_rollup", "update_user", "update_time"])

    data_id = _data_id(application)
    should_enable = _should_enable(application)
    if calculation is not None and not (data_id and should_enable):
        raise ValueError("请在应用和指标已开启且指标数据源就绪后指定计算方式")
    if data_id:
        _set_tables(application, data_id, enabled=should_enable, calculation=calculation)

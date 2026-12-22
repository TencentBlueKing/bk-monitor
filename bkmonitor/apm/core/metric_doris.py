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
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from api.unify_query.query_user import backend_query_batch
from apm.constants import DATABASE_CONNECTION_NAME
from apm.core.metric_rollup import RPC_RULE, MetricRule
from apm.models import ApmApplication, MetricDataSource, MetricDorisBinding
from bkm_space.utils import bk_biz_id_to_space_uid
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from bkmonitor.utils.user import get_global_user
from core.drf_resource import api, resource
from metadata.models import ClusterInfo, ResultTable, ResultTableOption, TimeSeriesGroup
from metadata.models.space.space_table_id_redis import SpaceTableIDRedis
from metadata.models.data_link import MetricDorisPipeline
from metadata.models.data_link.metric_options import MetricAggregateOption, MetricIngestOption
from metadata.service.metric_doris import AGGREGATE, INGEST, options_for


def check_query_disabled(binding: MetricDorisBinding) -> None:
    key = f"{binding.bk_biz_id}-{binding.app_name}"
    config = settings.APM_CUSTOM_METRIC_SDK_MAPPING_CONFIG.get(key, {}).get("pre_calculate", {})
    if not config.get("enabled", True):
        return
    tables = {binding.raw_table_id, binding.aggregate_table_id} - {""}
    if config.get("table_id") in tables or any(
        item.get("table_id") in tables for rules in config.get("metrics", {}).values() for item in rules
    ):
        raise ValueError("请先关闭该应用指向 Doris 指标表的 pre_calculate 查询")


def validate_source(application: ApmApplication, cluster_id: int) -> int:
    tenant = bk_biz_id_to_bk_tenant_id(application.bk_biz_id)
    if (
        tenant != application.bk_tenant_id
        or not ClusterInfo.objects.filter(
            pk=cluster_id, bk_tenant_id=tenant, cluster_type=ClusterInfo.TYPE_DORIS
        ).exists()
    ):
        raise ValueError("应用租户或 Doris 集群归属不匹配")
    ds: MetricDataSource | None = application.metric_datasource
    if (
        not ds
        or not ds.is_ready()
        or ds.bk_data_id <= 0
        or not TimeSeriesGroup.objects.filter(
            pk=ds.time_series_group_id,
            bk_tenant_id=tenant,
            bk_biz_id=application.bk_biz_id,
            bk_data_id=ds.bk_data_id,
            table_id=ds.result_table_id,
            is_delete=False,
        ).exists()
    ):
        raise ValueError("原指标时序组、结果表或 DataID 未就绪")
    original = ResultTable.objects.filter(
        bk_tenant_id=tenant, table_id=ds.result_table_id, is_deleted=False, is_enable=True
    ).first()
    if (
        not original
        or original.bk_biz_id not in (0, application.bk_biz_id)
        or original.get_related_datasource().bk_data_id != ds.bk_data_id
    ):
        raise ValueError("原指标表归属不匹配或已停用")
    if MetricDataSource.objects.filter(bk_data_id=ds.bk_data_id, app_name=ds.app_name).exclude(pk=ds.pk).exists():
        raise ValueError("共享 DataID 下应用名重复，无法隔离指标")
    return ds.bk_data_id


@transaction.atomic(using=DATABASE_CONNECTION_NAME)
def configure(application: ApmApplication, enabled: bool, cluster_id: int | None) -> MetricDorisBinding | None:
    """与 Worker 串行更新同一份意愿，重复请求不会重置样本起点。"""
    application = ApmApplication.objects.select_for_update().get(pk=application.pk)
    binding = MetricDorisBinding.objects.select_for_update().filter(pk=application.pk).first()
    if enabled:
        if not application.is_enabled_metric or not application.is_enabled:
            raise ValueError("请先开启应用指标")
        if binding and cluster_id is not None and cluster_id != binding.cluster_id:
            if binding.bk_data_id or cluster_id < 1:
                raise ValueError("启停命令不支持迁移集群")
            # 新应用的默认集群配置有误时，允许在首次建表之前纠正。
            binding.cluster_id = cluster_id
        if binding is None:
            if not cluster_id or cluster_id < 1:
                raise ValueError("首次启用需要 --cluster-id")
            binding = MetricDorisBinding(
                application_id=application.pk,
                bk_tenant_id=application.bk_tenant_id,
                bk_biz_id=application.bk_biz_id,
                app_name=application.app_name,
                cluster_id=cluster_id,
            )
        bind_source(binding, application)
    elif not binding:
        return None
    else:
        check_query_disabled(binding)
    binding.enabled = enabled
    binding.next_check = timezone.now()
    binding.save()
    return binding


def bind_source(binding: MetricDorisBinding, application: ApmApplication) -> None:
    if (binding.bk_tenant_id, binding.bk_biz_id, binding.app_name) != (
        application.bk_tenant_id,
        application.bk_biz_id,
        application.app_name,
    ):
        raise ValueError("应用身份发生变化")
    data_id = validate_source(application, binding.cluster_id)
    if binding.bk_data_id and binding.bk_data_id != data_id:
        raise ValueError("指标 DataID 已变化，请先处理原链路")
    source = application.metric_datasource.result_table_id
    if binding.source_table_id and binding.source_table_id != source:
        raise ValueError("原指标表已变化，请先处理原链路")
    binding.source_table_id = source
    binding.bk_data_id = data_id
    binding.raw_table_id, binding.aggregate_table_id = RPC_RULE.table_ids(data_id, application.pk)


@backend_query_batch()
def has_samples(binding: MetricDorisBinding, table_id: str) -> bool:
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


class MetricDorisPipelineManager:
    def __init__(self, binding: MetricDorisBinding, rule: MetricRule):
        self.binding = binding
        self.rule = rule
        self.tenant = binding.bk_tenant_id
        self.operator = get_global_user(bk_tenant_id=self.tenant)

    def get_pipeline(
        self, table_id: str, option: MetricIngestOption | MetricAggregateOption
    ) -> MetricDorisPipeline | None:
        rt = ResultTable.objects.filter(bk_tenant_id=self.tenant, table_id=table_id).first()
        if not rt:
            return None
        pipeline = MetricDorisPipeline.objects.select_related("source").filter(result_table=rt).first()
        if (
            not pipeline
            or rt.is_deleted
            or rt.default_storage != "doris"
            or rt.bk_biz_id != self.binding.bk_biz_id
            or rt.get_related_datasource().bk_data_id != self.binding.bk_data_id
            or pipeline.layout.get("cluster_id") != self.binding.cluster_id
        ):
            raise ValueError(f"结果表归属或用途不匹配 {table_id}")
        options = options_for(rt)
        # 运维可独立调整清洗并发和 Job 调度周期，仍需校验输入、分组和窗口。
        if isinstance(option, MetricIngestOption):
            valid = (
                not pipeline.source_id
                and INGEST in options
                and MetricIngestOption.model_validate(options[INGEST]).model_copy(update={"task_num": option.task_num})
                == option
            )
        else:
            valid = (
                pipeline.source_id
                and pipeline.source.table_id == self.binding.raw_table_id
                and AGGREGATE in options
                and MetricAggregateOption.model_validate(options[AGGREGATE]).model_copy(
                    update={"interval_minutes": option.interval_minutes, "lookback_minutes": option.lookback_minutes}
                )
                == option
            )
        if not valid:
            raise ValueError(f"结果表声明不匹配 {table_id}")
        return pipeline

    def create(self, table_id: str, option: MetricIngestOption | MetricAggregateOption) -> None:
        raw = isinstance(option, MetricIngestOption)
        resource.metadata.create_result_table(
            bk_tenant_id=self.tenant,
            bk_biz_id=self.binding.bk_biz_id,
            bk_data_id=self.binding.bk_data_id,
            operator=self.operator,
            schema_type="free",
            is_custom_table=True,
            is_time_field_only=True,
            table_id=table_id,
            table_name_zh="APM 指标明细" if raw else "APM 指标分钟汇总",
            data_label=table_id.split(".")[0],
            default_storage="doris",
            default_storage_config={
                "storage_cluster_id": self.binding.cluster_id,
                "expire_days": 1 if raw else 3,
                "doris_storage_config": {"flush_timeout": 30} if raw else {"buckets": 4},
            },
            option={
                "time_field": {"name": "dtEventTimeStamp", "type": "date", "unit": "millisecond"},
                "need_add_time": False,
                (INGEST if raw else AGGREGATE): option.model_dump(),
            },
        )

    def toggle(self, table_id: str, enabled: bool) -> None:
        resource.metadata.modify_result_table(
            bk_tenant_id=self.tenant, operator=self.operator, table_id=table_id, is_enable=enabled
        )

    def advance(self, enabled: bool, sampled_table: str | None) -> str:
        """每次最多发起一次变更。Metadata 在汇总 Job 确认暂停并撤回路由后清空 phase。"""
        binding = self.binding
        raw_id, agg_id = binding.raw_table_id, binding.aggregate_table_id
        ingest = self.rule.ingest(binding.app_name)
        aggregate = self.rule.aggregate(raw_id)
        raw = self.get_pipeline(raw_id, ingest)
        agg = self.get_pipeline(agg_id, aggregate)
        if not enabled:
            check_query_disabled(binding)
            if agg and agg.result_table.is_enable:
                self.toggle(agg_id, False)
                return "stopping_aggregate"
            if agg and agg.phase:
                return "stopping_aggregate"
            if raw and raw.result_table.is_enable:
                if raw.result_table.metric_aggregates.filter(result_table__is_enable=True).exists() or (
                    raw.result_table.metric_aggregates.exclude(phase="").exists()
                ):
                    return "waiting_for_dependents"
                self.toggle(raw_id, False)
                return "stopping_raw"
            return "stopping_raw" if raw and raw.phase else "stopped"

        if not raw or not raw.result_table.is_enable:
            binding.started_at = timezone.now()
            if not raw:
                self.create(raw_id, ingest)
            else:
                self.toggle(raw_id, True)
            return "starting_raw"
        if raw.phase:
            return "starting_raw"
        if not binding.started_at:
            binding.started_at = timezone.now()
        if not agg or not agg.result_table.is_enable:
            if sampled_table != raw_id:
                return "waiting_for_raw_samples"
            if not agg:
                self.create(agg_id, aggregate)
            else:
                self.toggle(agg_id, True)
            return "starting_aggregate"
        if agg.phase:
            return "starting_aggregate"
        return "ready" if sampled_table == agg_id else "waiting_for_aggregate_samples"


def reconcile(application_id: int) -> None:
    snapshot = MetricDorisBinding.objects.filter(pk=application_id, next_check__lte=timezone.now()).first()
    if not snapshot:
        return
    # 在事务外探测样本，避免慢查询阻塞应用启停。采样期间出现新请求时丢弃旧结果。
    sampled_table: str | None = None
    if (
        snapshot.enabled
        and snapshot.started_at
        and not snapshot.publish_pending
        and ApmApplication.objects.filter(pk=application_id, is_enabled=True, is_enabled_metric=True).exists()
    ):
        phases = dict(
            MetricDorisPipeline.objects.filter(
                result_table__bk_tenant_id=snapshot.bk_tenant_id,
                result_table__table_id__in=[snapshot.raw_table_id, snapshot.aggregate_table_id],
                result_table__is_enable=True,
            ).values_list("result_table__table_id", "phase")
        )
        target = snapshot.aggregate_table_id if snapshot.aggregate_table_id in phases else snapshot.raw_table_id
        if phases.get(snapshot.raw_table_id) == phases.get(target) == "" and has_samples(snapshot, target):
            sampled_table = target
    advance_binding(snapshot, sampled_table)


@transaction.atomic(using=DATABASE_CONNECTION_NAME)
def advance_binding(snapshot: MetricDorisBinding, sampled_table: str | None) -> None:
    application_id = snapshot.application_id
    binding = (
        MetricDorisBinding.objects.select_for_update().filter(pk=application_id, next_check=snapshot.next_check).first()
    )
    if not binding:
        return
    application = ApmApplication.objects.filter(pk=application_id).first()
    enabled = bool(binding.enabled and application and application.is_enabled_metric and application.is_enabled)
    if binding.available_from and not enabled:
        set_rollup(binding, None)
        binding.save()
        return
    if binding.publish_pending:
        # 独立轮次发布，保证 BMW 等外部读取者已经能看到提交后的 option。
        SpaceTableIDRedis().push_table_id_detail(
            bk_tenant_id=binding.bk_tenant_id, table_id_list=[binding.source_table_id], is_publish=True
        )
        binding.publish_pending = False
        binding.next_check = None if enabled and binding.status == "ready" else timezone.now() + timedelta(seconds=45)
        if binding.available_from:
            binding.status = "ready"
            binding.next_check = timezone.now() + timedelta(hours=6)
        binding.save()
        return
    if enabled:
        bind_source(binding, application)
    if binding.bk_data_id:
        binding.status = MetricDorisPipelineManager(binding, RPC_RULE).advance(enabled, sampled_table)
    else:
        binding.status = "stopped"
    binding.next_check = None if binding.status in ("ready", "stopped") else timezone.now() + timedelta(seconds=45)
    if binding.available_from:
        # 汇总保留 3 天，按 48 小时滚动收窄历史范围，给调度与路由刷新留余量。
        if binding.status != "ready":
            set_rollup(binding, None)
        else:
            set_rollup(binding, max(binding.available_from, history_start()))
    binding.save()


def history_start() -> int:
    now = int(timezone.now().timestamp())
    return now - now % 60 - 48 * 3600


def set_rollup(binding: MetricDorisBinding, available_from: int | None) -> None:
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
        if any(set(item.get("metrics", [])) & set(RPC_RULE.metrics) for item in rules):
            raise ValueError("已有其他规则覆盖目标指标")
        rules.append(RPC_RULE.rollup(binding.aggregate_table_id, available_from))
    if option and candidates != rules:
        option.value = json.dumps(rules)
        option.save(update_fields=["value"])
    elif not option and rules:
        ResultTableOption.create_option(source, name, rules, get_global_user(bk_tenant_id=tenant), tenant)
    binding.available_from = available_from
    binding.publish_pending = True
    binding.next_check = timezone.now()


@transaction.atomic(using=DATABASE_CONNECTION_NAME)
def route(application: ApmApplication, available_from: int | None) -> MetricDorisBinding:
    binding = MetricDorisBinding.objects.select_for_update().filter(pk=application.pk).first()
    if not binding or not binding.source_table_id:
        raise ValueError("尚未接入 Doris 指标表")
    if available_from is not None:
        if (
            not application.is_enabled
            or not binding.enabled
            or binding.status != "ready"
            or not application.is_enabled_metric
        ):
            raise ValueError("请等待预计算链路就绪")
        bind_source(binding, application)
        check_query_disabled(binding)
        if (
            MetricDorisPipeline.objects.filter(
                result_table__bk_tenant_id=binding.bk_tenant_id,
                result_table__is_enable=True,
                result_table__table_id__in=[binding.raw_table_id, binding.aggregate_table_id],
                phase="",
            ).count()
            != 2
        ):
            raise ValueError("指标表尚未就绪")
        if (
            MetricDataSource.objects.filter(result_table_id=binding.source_table_id)
            .exclude(pk=application.metric_datasource.pk)
            .exists()
        ):
            raise ValueError("共享原指标表无法按应用独立切换查询")
        if (
            not binding.started_at
            or available_from % 60
            or available_from <= binding.started_at.timestamp()
            or available_from < history_start()
            or available_from > timezone.now().timestamp() - 180
        ):
            raise ValueError("请指定启动后已对账的完整分钟终点，限最近 48 小时且至少延迟 3 分钟")
    set_rollup(binding, available_from)
    binding.save()
    return binding

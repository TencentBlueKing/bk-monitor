"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apm.constants import DATABASE_CONNECTION_NAME
from apm.core.metric_rollup import query, rpc, tables
from apm.models import ApmApplication, MetricDataSource, MetricRollupBinding
from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
from metadata.models import ResultTable, TimeSeriesGroup


def bind_source(binding: MetricRollupBinding, application: ApmApplication) -> None:
    tenant = bk_biz_id_to_bk_tenant_id(application.bk_biz_id)
    identity = (application.bk_tenant_id, application.bk_biz_id, application.app_name)
    if tenant != binding.bk_tenant_id or identity != (binding.bk_tenant_id, binding.bk_biz_id, binding.app_name):
        raise ValueError("应用身份或租户不匹配")
    tables.validate_cluster(tenant, binding.cluster_id)
    ds: MetricDataSource | None = application.metric_datasource
    if not ds or not ds.is_ready() or ds.bk_data_id <= 0:
        raise ValueError("原指标数据源未就绪")
    if not TimeSeriesGroup.objects.filter(
        pk=ds.time_series_group_id,
        bk_tenant_id=tenant,
        bk_biz_id=application.bk_biz_id,
        bk_data_id=ds.bk_data_id,
        table_id=ds.result_table_id,
        is_delete=False,
    ).exists():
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
    if binding.bk_data_id and (binding.bk_data_id, binding.source_table_id) != (ds.bk_data_id, ds.result_table_id):
        raise ValueError("指标 DataID 或原指标表已变化，请先处理原链路")
    binding.source_table_id = ds.result_table_id
    binding.bk_data_id = ds.bk_data_id
    binding.raw_table_id, binding.aggregate_table_id = rpc.table_ids(ds.bk_data_id, application.pk)


@transaction.atomic(using=DATABASE_CONNECTION_NAME)
def configure(application: ApmApplication, enabled: bool, cluster_id: int | None) -> MetricRollupBinding | None:
    """与 Worker 串行更新同一份意愿，重复请求不会重置样本起点。"""
    application = ApmApplication.objects.select_for_update().get(pk=application.pk)
    binding = MetricRollupBinding.objects.select_for_update().filter(pk=application.pk).first()
    if enabled:
        if not application.is_enabled_metric or not application.is_enabled:
            raise ValueError("请先开启应用指标")
        if cluster_id is None:
            cluster_id = binding.cluster_id if binding else None
        if not cluster_id or cluster_id < 1:
            raise ValueError("首次启用需要 --cluster-id")
        if not binding:
            binding = MetricRollupBinding.for_application(application, cluster_id)
        elif binding.bk_data_id and binding.cluster_id != cluster_id:
            raise ValueError("启停命令不支持迁移集群")
        # 默认集群有误时，允许在首次绑定数据源前纠正。
        binding.cluster_id = cluster_id
        bind_source(binding, application)
    elif not binding:
        return None
    else:
        query.check_query_disabled(binding)
    binding.enabled = enabled
    binding.next_check = timezone.now()
    binding.save()
    return binding


def reconcile(snapshot: MetricRollupBinding) -> None:
    # 在锁外探测样本，按同一版 next_check 提交结果或安排失败重试。
    target = None
    if snapshot.enabled and snapshot.started_at and not snapshot.publish_pending:
        if ApmApplication.objects.filter(pk=snapshot.pk, is_enabled=True, is_enabled_metric=True).exists():
            target = tables.RollupTables(snapshot).sample_target()
    sampled = target if target and query.has_samples(snapshot, target) else None
    with transaction.atomic(using=DATABASE_CONNECTION_NAME):
        binding = (
            MetricRollupBinding.objects.select_for_update()
            .filter(pk=snapshot.pk, next_check=snapshot.next_check)
            .first()
        )
        if binding:
            advance_binding(binding, sampled)
            binding.save()


def advance_binding(binding: MetricRollupBinding, sampled_table: str | None) -> None:
    application = ApmApplication.objects.filter(pk=binding.pk, is_enabled=True, is_enabled_metric=True).first()
    enabled = binding.enabled and application is not None
    binding.next_check = timezone.now() + timedelta(seconds=45)
    if binding.available_from and not enabled:
        query.set_rollup(binding, None)
        return
    if binding.publish_pending:
        query.publish(binding)
        if binding.available_from:
            binding.status = "ready"
            binding.next_check = timezone.now() + timedelta(hours=6)
        elif enabled and binding.status == "ready":
            binding.next_check = None
        return

    if enabled:
        bind_source(binding, application)
    else:
        query.check_query_disabled(binding)
    binding.status = tables.RollupTables(binding).advance(enabled, sampled_table) if binding.bk_data_id else "stopped"
    if binding.status in ("ready", "stopped"):
        binding.next_check = None
    if binding.available_from:
        # 汇总保留 3 天，滚动限制候选的历史范围，为路由刷新留出余量。
        start = max(binding.available_from, query.history_start()) if binding.status == "ready" else None
        query.set_rollup(binding, start)


@transaction.atomic(using=DATABASE_CONNECTION_NAME)
def route(application: ApmApplication, available_from: int | None) -> MetricRollupBinding:
    application = ApmApplication.objects.select_for_update().get(pk=application.pk)
    binding = MetricRollupBinding.objects.select_for_update().filter(pk=application.pk).first()
    if not binding or not binding.source_table_id:
        raise ValueError("尚未接入指标预计算")
    if available_from is not None:
        enabled = application.is_enabled and application.is_enabled_metric and binding.enabled
        if not enabled or binding.status != "ready":
            raise ValueError("请等待预计算链路就绪")
        bind_source(binding, application)
        query.check_query_disabled(binding)
        current = tables.RollupTables(binding)
        current.validate()
        if current.sample_target() != binding.aggregate_table_id:
            raise ValueError("指标表尚未就绪")
        sources = MetricDataSource.objects.filter(result_table_id=binding.source_table_id)
        if sources.exclude(pk=application.metric_datasource.pk).exists():
            raise ValueError("共享原指标表无法按应用独立切换查询")
        if (
            not binding.started_at
            or available_from % 60
            or available_from <= binding.started_at.timestamp()
            or available_from < query.history_start()
            or available_from > timezone.now().timestamp() - 180
        ):
            raise ValueError("请指定启动后已对账的完整分钟终点，限最近 48 小时且至少延迟 3 分钟")
    query.set_rollup(binding, available_from)
    binding.save()
    return binding

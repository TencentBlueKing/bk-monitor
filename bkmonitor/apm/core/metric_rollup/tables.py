"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.db.models import Q
from django.utils import timezone

from apm.core.metric_rollup import rpc
from apm.models import MetricRollupBinding
from bkmonitor.utils.user import get_global_user
from core.drf_resource import resource
from metadata.models import ClusterInfo, ResultTable
from metadata.models.data_link.metric_options import MetricAggregateOption, MetricIngestOption
from metadata.service.metric_doris import AGGREGATE, INGEST, options_for


def validate_cluster(tenant: str, cluster_id: int) -> None:
    if not ClusterInfo.objects.filter(pk=cluster_id, bk_tenant_id=tenant, cluster_type=ClusterInfo.TYPE_DORIS).exists():
        raise ValueError("预计算集群类型或租户不匹配")


class RollupTables:
    """通过 Metadata 管理明细和汇总逻辑表，当前存储使用 Doris。"""

    def __init__(self, binding: MetricRollupBinding):
        self.binding = binding
        self.tenant = binding.bk_tenant_id
        rows = ResultTable.objects.select_related("metricdorispipeline__source").filter(
            bk_tenant_id=self.tenant, table_id__in=[binding.raw_table_id, binding.aggregate_table_id]
        )
        self.ingest = rpc.ingest(binding.app_name)
        self.aggregate_option = rpc.aggregate(binding.raw_table_id)
        self.tables: dict[str, ResultTable] = {rt.table_id: rt for rt in rows}
        self.raw = self.tables.get(binding.raw_table_id)
        self.aggregate = self.tables.get(binding.aggregate_table_id)

    def sample_target(self) -> str | None:
        """明细就绪后才能探测，汇总启动期间无需继续查明细。"""
        if not self.raw or not self.raw.is_enable:
            return None
        target = self.aggregate if self.aggregate and self.aggregate.is_enable else self.raw
        for rt in (self.raw, target):
            pipeline = getattr(rt, "metricdorispipeline", None)
            if rt.is_deleted or not pipeline or pipeline.phase:
                return None
        return target.table_id

    def validate(self) -> None:
        for rt in self.tables.values():
            self._validate_table(rt, self.ingest if rt == self.raw else self.aggregate_option)

    def _validate_table(self, rt: ResultTable, option: MetricIngestOption | MetricAggregateOption) -> None:
        pipeline = getattr(rt, "metricdorispipeline", None)
        if (
            not pipeline
            or rt.is_deleted
            or rt.default_storage != "doris"
            or rt.bk_biz_id != self.binding.bk_biz_id
            or rt.get_related_datasource().bk_data_id != self.binding.bk_data_id
            or pipeline.layout.get("cluster_id") != self.binding.cluster_id
        ):
            raise ValueError(f"结果表归属或用途不匹配 {rt.table_id}")
        # 并发、调度和回看允许独立调整，输入、分组和窗口必须一致。
        raw = isinstance(option, MetricIngestOption)
        key = INGEST if raw else AGGREGATE
        tuning = {"task_num"} if raw else {"interval_minutes", "lookback_minutes"}
        source = pipeline.source.table_id if pipeline.source_id else None
        options = options_for(rt)
        if source != (None if raw else self.binding.raw_table_id) or key not in options:
            raise ValueError(f"结果表来源不匹配 {rt.table_id}")
        actual = type(option).model_validate(options[key])
        if actual.model_dump(exclude=tuning) != option.model_dump(exclude=tuning):
            raise ValueError(f"结果表声明不匹配 {rt.table_id}")

    def _start(self, table_id: str, option: MetricIngestOption | MetricAggregateOption) -> None:
        if table_id in self.tables:
            self._toggle(table_id, True)
            return
        raw = isinstance(option, MetricIngestOption)
        resource.metadata.create_result_table(
            bk_tenant_id=self.tenant,
            bk_biz_id=self.binding.bk_biz_id,
            bk_data_id=self.binding.bk_data_id,
            operator=get_global_user(bk_tenant_id=self.tenant),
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

    def _toggle(self, table_id: str, enabled: bool) -> None:
        resource.metadata.modify_result_table(
            bk_tenant_id=self.tenant,
            operator=get_global_user(bk_tenant_id=self.tenant),
            table_id=table_id,
            is_enable=enabled,
        )

    def advance(self, enabled: bool, sampled_table: str | None) -> str:
        """先启明细再启汇总，停用顺序相反。每轮最多变更一张表。"""
        self.validate()
        if not enabled:
            return self._stop()
        start_raw = not self.raw or not self.raw.is_enable
        if start_raw or not self.binding.started_at:
            self.binding.started_at = timezone.now()
        if start_raw:
            self._start(self.binding.raw_table_id, self.ingest)
            return "starting_raw"
        if self.raw.metricdorispipeline.phase:
            return "starting_raw"
        if not self.aggregate or not self.aggregate.is_enable:
            if sampled_table != self.binding.raw_table_id:
                return "waiting_for_raw_samples"
            self._start(self.binding.aggregate_table_id, self.aggregate_option)
            return "starting_aggregate"
        if self.aggregate.metricdorispipeline.phase:
            return "starting_aggregate"
        return "ready" if sampled_table == self.binding.aggregate_table_id else "waiting_for_aggregate_samples"

    def _stop(self) -> str:
        for stage, rt in (("aggregate", self.aggregate), ("raw", self.raw)):
            if not rt:
                continue
            if rt.is_enable:
                if rt.metric_aggregates.filter(Q(result_table__is_enable=True) | ~Q(phase="")).exists():
                    return "waiting_for_dependents"
                self._toggle(rt.table_id, False)
                return f"stopping_{stage}"
            if rt.metricdorispipeline.phase:
                return f"stopping_{stage}"
        return "stopped"

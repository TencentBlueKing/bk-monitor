"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from dataclasses import dataclass
from typing import Any

from metadata.models.data_link.metric_options import MetricAggregateOption, MetricIngestOption


@dataclass(frozen=True)
class MetricRule:
    """场景只提供输入投影和聚合规则，表生命周期复用 Metadata 协议。"""

    name: str
    aggregate_suffix: str
    metrics: tuple[str, ...]
    dimensions: dict[str, str]
    without: tuple[str, ...]
    output_prefix: str

    def table_ids(self, data_id: int, application_id: int) -> tuple[str, str]:
        suffix = f"apm_{self.name}_{data_id}_{application_id}"
        return f"timeseries_raw_{suffix}.__default__", f"timeseries_agg_{suffix}_{self.aggregate_suffix}.__default__"

    def ingest(self, app_name: str) -> MetricIngestOption:
        return MetricIngestOption(
            metrics=list(self.metrics), dimensions=self.dimensions, dimension_filters={"app_name": app_name}
        )

    def aggregate(self, source_table_id: str) -> MetricAggregateOption:
        return MetricAggregateOption(
            source_table_id=source_table_id,
            template_key="sum_without",
            without=list(self.without),
            window_minutes=1,
            interval_minutes=1,
            lookback_minutes=10,
            output_prefix=self.output_prefix,
        )

    def rollup(self, table_id: str, available_from: int) -> dict[str, Any]:
        # UQ 对未列入 mapping 的维度回退原表，避免新标签在汇总中静默丢失。
        return {
            "target_table_id": table_id,
            "metrics": list(self.metrics),
            "exclude_dimensions": list(self.without),
            "window": "1m",
            "data_delay": "3m",
            "available_from": available_from,
            "rewrite": {
                "time_shift": "-1m",
                "metrics": {
                    name: {
                        "field": "metric_value",
                        "filters": {"metric_name": self.output_prefix + name},
                        "aggregate_method": "sum",
                    }
                    for name in self.metrics
                },
                "dimensions": {"mapping": {k: v for k, v in self.dimensions.items() if v not in self.without}},
            },
        }

    def query_config(self, table_id: str) -> dict[str, Any]:
        """供人工对账后按应用合并，禁止随建表自动切换读路径。"""
        return {
            "enabled": False,
            "table_id": table_id,
            "time_shift": "-1m",
            "data_delay": "3m",
            "metrics": {
                name: [
                    {
                        "metric": "metric_value",
                        "filter_dict": {"metric_name__eq": [self.output_prefix + name]},
                        "drop_labels": list(self.without),
                    }
                ]
                for name in self.metrics
            },
        }


RPC_RULE = MetricRule(
    name="rpc",
    aggregate_suffix="swip1m",
    metrics=tuple(
        f"rpc_{side}_handled_{suffix}"
        for side in ("client", "server")
        for suffix in ("total", "seconds_sum", "seconds_count", "seconds_bucket")
    ),
    dimensions={
        **{
            key: key
            for key in """
            app_name scope_name service_name city region canary version sdk_name env_name namespace
            user_ext1 user_ext2 user_ext3 code code_type instance container_name caller_server
            caller_service caller_method caller_ip caller_container caller_con_setid caller_group
            callee_server callee_service callee_method callee_ip callee_container callee_con_setid
            le monitor_name node max_field _group
        """.split()
        },
        "target": "dimension_target",
        "11": "dimension_11",
    },
    without=("callee_ip", "caller_ip", "instance"),
    output_prefix="sum_without_ip_",
)

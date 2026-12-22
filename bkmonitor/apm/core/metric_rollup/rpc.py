"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from metadata.models.data_link.metric_options import MetricAggregateOption, MetricIngestOption

METRICS = tuple(
    f"rpc_{side}_handled_{suffix}"
    for side in ("client", "server")
    for suffix in ("total", "seconds_sum", "seconds_count", "seconds_bucket")
)
DIMENSIONS = {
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
}
WITHOUT = ("callee_ip", "caller_ip", "instance")
OUTPUT_PREFIX = "sum_without_ip_"


def table_ids(data_id: int, application_id: int) -> tuple[str, str]:
    suffix = f"apm_rpc_{data_id}_{application_id}"
    return f"timeseries_raw_{suffix}.__default__", f"timeseries_agg_{suffix}_swip1m.__default__"


def ingest(app_name: str) -> MetricIngestOption:
    return MetricIngestOption(metrics=list(METRICS), dimensions=DIMENSIONS, dimension_filters={"app_name": app_name})


def aggregate(source_table_id: str) -> MetricAggregateOption:
    return MetricAggregateOption(
        source_table_id=source_table_id,
        without=list(WITHOUT),
        window_minutes=1,
        output_prefix=OUTPUT_PREFIX,
    )

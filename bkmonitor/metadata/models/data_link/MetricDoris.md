# 用两个结果表配置指标入库和 Doris 窗口汇总

在 Metadata Django shell 使用下面两个示例。每个示例可以独立复制。首次接入传入所在业务的 `biz_id`（非 BKCC 空间传对应的负业务 ID）和同租户 Doris `cluster_id`。示例用的 `data_id` 必须已经配置原 Kafka 通道。先运行明细示例，再运行引用它的汇总示例。

部署时先执行 Metadata 迁移，再滚动更新服务和 Worker。全部实例更新后再启用新的指标链路，避免旧实例把新增的 log DataId 当作原注册资源。

示例在同一事务内创建 RT 并配置链路，提交后 Worker 才开始下发。跨请求调用时，首次创建可直接传入完整的 `option` 并使用默认的 `is_sync_db=True`，后续用 `modify_result_table` 调整。单独创建空表再提交配置时，两次调用之间的 RT 尚未登记为独立指标表。

明细输入采用标准指标上报结构，每个 `data[]` 项含毫秒级 `timestamp`、`metrics` 键值对象，以及可选的 `dimension` 和 `target`。一条上报中命中白名单的每个指标各写一行。

## 明细 RT

Metadata 为指标明细表下发的 Doris 批量提交间隔默认为 10 秒。创建时可通过 `default_storage_config.doris_storage_config.flush_timeout` 指定秒数，修改时通过 `external_storage.doris.doris_storage_config` 提交完整存储配置。汇总表不使用该默认值。

```python
from django.db import transaction
from core.drf_resource import resource
from metadata.config import DATABASE_CONNECTION_NAME

@transaction.atomic(using=DATABASE_CONNECTION_NAME)
def configure_raw(tenant, data_id, biz_id, cluster_id, operator, data_label, *, table_id=None, create=False, tasks=4, days=7, flush_timeout=10):
    table_id = table_id or f"timeseries_raw_apm_rpc_{data_id}.__default__"
    identity = dict(bk_tenant_id=tenant, table_id=table_id, operator=operator)
    storage = dict(storage_cluster_id=cluster_id, expire_days=days, doris_storage_config={"flush_timeout": flush_timeout})
    if create:
        resource.metadata.create_result_table(
            **identity, bk_data_id=data_id, bk_biz_id=biz_id, table_name_zh="APM RPC 明细",
            schema_type="free", is_custom_table=True, is_time_field_only=True,
            default_storage="doris", default_storage_config=storage, data_label=data_label, is_sync_db=False,
        )
    labels = """
        app_name scope_name service_name city region canary version sdk_name env_name namespace
        user_ext1 user_ext2 user_ext3 code code_type instance container_name caller_server caller_service
        caller_method caller_ip caller_container caller_con_setid caller_group callee_server callee_service
        callee_method callee_ip callee_container callee_con_setid le monitor_name node max_field _group
    """.split()
    dimensions = {name: name for name in labels}
    dimensions.update({"target": "dimension_target", "11": "dimension_11"})
    option = {
        "metric_ingest": {
            "metrics": [
                "rpc_server_handled_total", "rpc_server_handled_seconds_bucket",
                "rpc_server_handled_seconds_sum", "rpc_server_handled_seconds_count",
                "rpc_client_handled_total", "rpc_client_handled_seconds_bucket",
                "rpc_client_handled_seconds_sum", "rpc_client_handled_seconds_count",
            ],
            "dimensions": dimensions, "task_num": tasks,
            # 共享 DataID 时可在此按已展开的列筛选。
            "dimension_filters": {},
        },
        "time_field": {"name": "dtEventTimeStamp", "type": "date", "unit": "millisecond"},
        "need_add_time": False,
    }
    resource.metadata.modify_result_table(**identity, option=option, external_storage={"doris": storage})
    return table_id

# 首次配置，替换为实际值。重复修改时省略 create=True。
# raw = configure_raw(tenant, data_id, biz_id, cluster_id, operator, raw_label, create=True)
# configure_raw(tenant, data_id, biz_id, cluster_id, operator, raw_label, tasks=8, flush_timeout=5)
# resource.metadata.modify_result_table(bk_tenant_id=tenant, table_id=raw, operator=operator, is_enable=False)
# resource.metadata.modify_result_table(bk_tenant_id=tenant, table_id=raw, operator=operator, is_enable=True)
```

## 汇总 RT

```python
from django.db import transaction
from core.drf_resource import resource
from metadata.config import DATABASE_CONNECTION_NAME

@transaction.atomic(using=DATABASE_CONNECTION_NAME)
def configure_aggregate(tenant, data_id, biz_id, cluster_id, operator, source_table_id, data_label, *,
                        table_id=None, create=False, lookback=5, schedule_offset_seconds=20, days=30, callee_method_index=""):
    table_id = table_id or f"timeseries_agg_apm_rpc_{data_id}_swip1m.__default__"
    identity = dict(bk_tenant_id=tenant, table_id=table_id, operator=operator)
    storage = dict(storage_cluster_id=cluster_id, expire_days=days, doris_storage_config={"buckets": 16})
    if create:
        resource.metadata.create_result_table(
            **identity, bk_data_id=data_id, bk_biz_id=biz_id, table_name_zh="APM RPC 分钟汇总",
            schema_type="free", is_custom_table=True, is_time_field_only=True,
            default_storage="doris", default_storage_config=storage, data_label=data_label, is_sync_db=False,
        )
    option = {
        "metric_aggregate": {
            "source_table_id": source_table_id, "template_key": "sum_without",
            "without": ["callee_ip", "caller_ip", "instance"],
            "window_minutes": 1, "interval_minutes": 1, "lookback_minutes": lookback,
            "schedule_offset_seconds": schedule_offset_seconds,
            "output_prefix": "sum_without_ip_", "normalize_callee_method": bool(callee_method_index),
            "callee_method_index": callee_method_index,
        },
        "time_field": {"name": "dtEventTimeStamp", "type": "date", "unit": "millisecond"},
        "need_add_time": False,
    }
    resource.metadata.modify_result_table(**identity, option=option, external_storage={"doris": storage})
    return table_id

# raw 是前一示例返回的完整逻辑 table_id。
# agg = configure_aggregate(tenant, data_id, biz_id, cluster_id, operator, raw, aggregate_label, create=True)
# configure_aggregate(tenant, data_id, biz_id, cluster_id, operator, raw, aggregate_label, lookback=20)
# resource.metadata.modify_result_table(bk_tenant_id=tenant, table_id=agg, operator=operator, is_enable=False)
# resource.metadata.modify_result_table(bk_tenant_id=tenant, table_id=agg, operator=operator, is_enable=True)
```

`without` 使用明细的输出列名。新建汇总表按 `[T, T+window)` 对区间值求和并标记为 `T`，空维度按空字符串分组。`le` 是字符串，可保留 `+Inf`。设置 `normalize_callee_method=True` 时，通过 `callee_method_index` 指定索引。完整匹配 `/<索引>/_doc/<id>` 的方法归入 `/<索引>/_doc/:id`，其他路径保留原值。汇总表默认 16 桶，副本沿用 Doris 默认值。单副本测试集群可在汇总表的 `doris_storage_config` 显式传 `replication_num=1`。

`table_id` 和 `data_label` 由调用方选择。传入 `option` 时按 RT 的完整清洗配置提交。省略 `option` 可以只调整保留期或启停。传入空对象会停止该 RT 的任务。已配置的源 RT 和汇总 RT 各自维护启用状态。

## 查看执行和换表情况

```python
from metadata.models.data_link import MetricDorisPipeline

p = MetricDorisPipeline.objects.get(result_table__bk_tenant_id=tenant, result_table__table_id=agg)
print(p.phase, p.status_reason, p.output.name)
print(list(p.data_link.doris_jobs.values("name", "remote_id", "reconcile_status", "status_reason")))
```

`phase` 为空表示本次配置动作已收敛。用实际集群的 `tasks("type"="insert")` 按已登记的 `JobId` 查看执行结果。查询物理表时使用 `DorisStorage.physical_tables["main"]`。按相同事件窗口、输出维度比对明细的 `SUM(metric_value)`、`COUNT(*)` 与汇总的 `metric_value`、`source_sample_count`。

`schedule_offset_seconds` 指定窗口结束后等待的秒数（0～59，默认 20）。首次调度对齐窗口结束时间加该偏移，之后每隔 `interval_minutes` 分钟执行。默认每分钟调度，窗口 `[12:00:00, 12:01:00)` 计划在 12:01:20 开始预计算，结果标记为 12:00:00。若希望每个窗口结束后只触发一次，将调度周期设为窗口长度。实际启动时间受 Doris 调度影响，延后启动不能保证明细全部到齐。

`lookback_minutes` 默认 5，每轮重新计算最近 5 分钟，覆盖迟到样本。回看时长必须是窗口长度的整数倍，且不小于调度周期。例如窗口为 2 分钟时，可显式设置回看 6 分钟。累计指标还会多读 5 分钟前驱。回看越长，每轮扫描、聚合和写回的数据通常越多。

调整回看、调度周期或秒数会自动替换同名 Job。调整分类规则、分组、归一化或窗口粒度会准备新的物理表和 Job。成功任务覆盖切换窗口后发布历史路由，旧表按原保留期提供原口径的数据。使用逻辑 RT 跨切点查询时只选取各自生效的时间段。

## 累计指标与查询分流

创建汇总 RT 时，在 `metric_aggregate` 中指定 `query_table_id` 即可登记汇总候选。省略该字段时仅生产数据。

```json
{
  "source_table_id": "example_raw.__default__",
  "time_function": "increase",
  "without": ["instance"],
  "window_minutes": 1,
  "interval_minutes": 1,
  "lookback_minutes": 5,
  "output_prefix": "inc_",
  "query_table_id": "example_vm.__default__"
}
```

- `source_table_id` 指向 Doris 明细，`query_table_id` 指向同租户、同数据源的原指标表。只有明细覆盖原表所选指标的全部序列时才开启分流。不同应用共享同一原表且仅清洗其中部分应用时，请保留原查询。
- 未指定 `rules` 时，整张表使用顶层 `time_function`。省略 `time_function` 时按样本求和。增量模式使用顶层 target、指标名和明细声明的全部维度区分序列，同一时刻的重复值取最大值。先计算增量，再丢弃指定维度。窗口左侧额外读取 5 分钟前驱。没有样本的窗口不写入汇总行，有样本且计数器未增长的窗口仍输出 0。跨空窗口的后续采样沿用有效前驱计算增量。稀疏序列、冲突采样、迟到超过回看期或 VM 参数不同均需单独对账。
- Metadata 在启用、改配和停用时维护原表候选。规则中的 `retention_days` 取自 Doris 表的保留天数，UQ 根据 UTC+8 日分区计算历史边界。任务就绪后不会为更新路由而轮询 Doris。
- 使用 `resource.metadata.query_metric_rollup(bk_tenant_id=tenant, table_id=agg)` 查看接入状态。`success` 表示链路已就绪，实际数据完整性由调用方对账确认。

以 APM 为例，预计算启动后继续查原表，显式传 `X-Bk-Query-Flags: {"metric_rollup_query":false}`。运行一周并完成对账后，由 APM 将该请求头中的开关改为 `true`，查询仍使用原指标。切流不需要修改 RTOption，Metadata 不计时、不自动开启。命中 Doris 后，空结果或报错均不会触发 VM 重查。

### 同一指标按服务分类计算

例如明细已展开 `service_name`，两个服务上报累计值，其他服务上报区间值。可使用以下 `metric_aggregate` 配置，保留服务维度，跨实例汇总。

```json
{
  "source_table_id": "example_raw.__default__",
  "query_table_id": "example_vm.__default__",
  "without": ["instance"],
  "rules": [
    {
      "filters": [
        {"field": "service_name", "operator": "in", "value": ["service_a", "service_b"]}
      ],
      "time_function": "increase"
    },
    {"filters": []}
  ]
}
```

- 使用分类规则时省略顶层 `time_function`。按顺序匹配首条规则，单条规则内所有条件同时满足才命中。过滤字段使用明细展开后的列名，支持 `in` 和 `not_in`，空值按空字符串匹配。末尾空条件覆盖剩余服务。没有匹配规则的样本不参与汇总。
- 一个 Job 使用同一个窗口边界。累计分支在去重及计算增量前过滤，普通分支直接取样本值。两个分支通过 `UNION ALL` 合并后按最终维度求和，一次写入。即使 `without` 去掉分类维度，同一分组也只写一行。
- 同时声明两种口径且指定 `query_table_id` 时，Metadata 为同一目标登记两条查询候选。开启分流后，符合窗口和维度要求的 `sum(increase(...))` 和 `sum(sum_over_time(...))` 都读取该表，保留原查询的服务过滤条件。跨服务对账时应分别计算累计增量和普通样本和，再相加。规则未覆盖全部服务时请勿开启自动分流。

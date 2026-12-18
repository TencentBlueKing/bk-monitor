### 功能描述

保存日志 V4 链路的聚类绑定，并下发 LogClusteringSink。

Databus 尚未引用聚类 Sink 时按日志链路完整下发（Databus.spec.sinks 改为引用聚类 Sink，原存储绑定作为 raw_sink）；
已引用时下发 Pattern、可选独立结果表的 ResultTable／ES Binding 和聚类 Sink，默认回写时同步源 ResultTable 字段声明，不重复下发 Databus，raw_sink 取本链路当前唯一的 ES 存储绑定，无法唯一确定时仍按日志链路完整下发。
首次接入时，`runtime_cluster` 设置 Databus 的 `spec.preferCluster`。如果重试时 Sink 已挂载，但 Databus 仍在普通集群，完整下发以补齐首次选群。已在聚类集群的任务沿用 BKBase 当前的调度配置。切换 Databus 运行集群使用 BKBase 运维入口，切换 ES 存储集群无需修改 `runtime_cluster`。
省略 `runtime_cluster` 时由 BKBase 沿用已有分配，尚无分配时由 BKBase 自动选群。
接口不等待 BKBase 排空，也不代表 Runtime 已采用新配置。

同一索引集的聚类操作由调用方串行发起。若下发失败且该操作仍有效，可重试同一请求。Metadata 根据远端 Databus 的 Sink 引用及集群分配重新判断下发范围。向 BKBase 重试时，若聚类已解绑、绑定配置或源表 ES 集群已变化，Metadata 会停止重放旧配置。

### 请求参数

| 字段                | 类型     | 必选 | 描述                                                                       |
|-------------------|--------|----|--------------------------------------------------------------------------|
| bk_tenant_id      | string | 否  | 租户ID，缺省时取请求租户                                                            |
| table_id          | string | 是  | 日志采集项对应的监控结果表ID                                                          |
| binding           | dict   | 是  | 聚类绑定配置                                                                   |
| kafka_cluster_id | int | 是 | 与创建 BKFara 任务相同的源 Kafka 集群 ID。metadata 按租户和源链路命名空间解析 KafkaChannel。 |
| runtime_cluster | dict | 否 | 已登记的 DatabusCluster 引用，用于首次接入时设置 Databus.spec.preferCluster，重试时可补齐首次选群 |
| recovery_resource | dict | 否 | 已登记的 ElasticSearch 引用，用于结果关联上下文存储 |
| result_mode | string | 否 | update_original（默认）或 append；省略时沿用已登记模式，是否允许切换由调用方决定 |
| pattern_store | dict | 是 | Pattern 表，必填字段为 `table_id`。可省略 `cluster_id`，传入时也不参与选群。 |
| result_store | dict | 否 | 独立结果表，字段同 `pattern_store`。显式指定 `result_mode=append` 时必填。省略写入模式且沿用已有独立结果表时可省略。 |

环境资源引用包含 kind、namespace、name，可选 tenant；所有引用必须属于请求租户。默认下发 `clustering.result.mode=update_original` 回写原表。

#### ES 存储与查询路由

调用方指定 Pattern 表和独立结果表的 `table_id`。完整下发日志链路或单独更新聚类 Sink 时，Metadata 都从源日志表的 ESStorage 读取当前集群。过滤规则更新期间可以直接切换源表的 ES 集群，无需等待聚类进入 `running`。Sink 解绑期间跳过派生表，重新挂接时使用源表当时的集群。

metadata 按 `pattern_store`（及 `append` 时的 `result_store`）登记实体 ResultTable，复用已有 ResultTableConfig、ESStorageBindingConfig、ESStorage 与 StorageClusterRecord。物理索引名由 `table_id` 推导（`.` 替换为 `_`），通过 Binding 注解 `physical_table_name` 指定给 BKBase；不同集群使用同一物理名。BKBase 资源名为 `bklog_<binding.index_id>_pattern` 或 `bklog_<binding.index_id>_clustered`，租户通过资源 tenant 隔离。两张表均不新增 DataID 或 Databus，写入仅来自聚类算子。

Pattern 字段为 index_set_id、distance_threshold、signature、pattern、pattern_hash、task_id（string），generation、publish_revision、dtEventTimeStamp（V4 long）；前三个字段支持精确检索。`dtEventTimeStamp` 单位为毫秒，ES mapping 为 `date`、`format=epoch_millis`。Pattern 固定按日轮转；保留天数、索引设置沿用源日志 ESStorage，由 metadata 负责建索引、日期写别名和过期清理。跨日重复映射由应用查询侧去重。

独立结果表保留原日志字段，并追加 `__log_signature`（string）和 `__log_cluster_publish_revision`（long）；字段分词配置、轮转和保留设置沿用源日志。默认回写时，metadata 为源日志表登记这两个字段，在首次接入及重新下发时准备索引和写别名。关闭、重开不删除字段。

切换 ES 集群时，Metadata 保留实体表、物理索引名和原 Binding 名称，更新存储目标并记录新的 StorageClusterRecord。历史分段继续用于查询，不迁移历史数据。

调用方通过 `metadata_bulk_create_or_update_log_router` 首次注册聚类查询路由和 `signature` 别名。后续下发时，Metadata 更新当前聚类中与实体表匹配的已有路由，并在事务提交后投递异步刷新任务。切群接口返回时，派生路由可能仍在刷新。任务按租户和路由加锁，再读取最新配置并发布。锁被占用或发布失败时自动重试。若任务入队失败或重试耗尽，重新下发到同一集群也会补发。

#### binding

`binding` 为 BKBase `LogClusteringSink.spec.clustering.binding`，由调用方按 BKBase 协议组装。metadata 只校验必须提供 `index_id`（用于 BKBase 资源命名），其余字段原样保存和下发；过滤规则、距离档位、版本号和消息大小由调用方与 BKBase 校验。

新建链路可同时省略 `binding.state_index` 和 `recovery_resource`。

### 请求参数示例

```json
{
    "table_id": "2_bklog.demo",
    "binding": {
        "task_id": "0f1d2c3b-4a59-4e6f-8a7b-9c0d1e2f3a4b",
        "index_id": "42",
        "generation": 1,
        "config_revision": 1,
        "kafka": {
            "cluster_ref": "quix-e2e",
            "input_topic": "lc-0f1d2c3b-in",
            "output_topic": "lc-0f1d2c3b-out",
            "consumer_group": "lc-0f1d2c3b-worker",
            "result_group": "lc-0f1d2c3b-result",
            "partitions": 2,
            "retention_ms": 604800000,
            "recovery_window_ms": 86400000,
            "source_namespace": "bklog",
            "mapping_revision": "log-v1"
        },
        "log_filter": [{"key": "level", "method": "eq", "value": ["ERROR"], "condition": ""}],
        "input_mapping": {"log": "log", "timestamp": "dtEventTimeStamp"},
        "distance_threshold": "0.5"
    },
    "kafka_cluster_id": 12345,
    "pattern_store": {"table_id": "2_bklog.index_set_42_pattern"}
}
```

### 响应参数

| 字段             | 类型     | 描述                                         |
|----------------|--------|--------------------------------------------|
| attached       | bool   | Databus 是否引用聚类 Sink                         |
| applied_scope  | string | 本次下发范围：datalink（完整链路）或 sink_only（结果表资源与聚类 Sink，不含 Databus） |
| sink           | dict   | 聚类 Sink 身份：tenant、namespace、name            |
| databus        | dict   | Databus 身份：tenant、namespace、name            |

### 响应参数示例

```json
{
    "result": true,
    "code": 200,
    "message": "OK",
    "data": {
        "attached": true,
        "applied_scope": "datalink",
        "sink": {"tenant": "system", "namespace": "bklog", "name": "bkm_lcs_50010_a1b2c3d4e5f6"},
        "databus": {"tenant": "system", "namespace": "bklog", "name": "bklog_2_abcdefghijklmnop"}
    }
}
```

# Metadata 运维操作

网关、管理命令和 Python 调用共享 `metadata.operations`。运维操作负责一次独立的查询或变更，调用方负责故障判断、分批、恢复策略和通知。

## 入口与授权

内部 APIGW 资源 `metadata_operation` 使用 `POST /app/metadata/operation/`。发布网关资源并为调用应用授权后，在 API 服务配置环境变量 `BKAPP_METADATA_OPERATION_GRANTS`。值为应用标识到操作名称列表的 JSON 映射，默认空。只读应用示例

```json
{"example_reader":["es_cluster.inspect","es_index.inspect"]}
```

写操作需逐项列入对应应用的列表。租户优先取网关请求上下文。API 和 Metadata Worker 需要部署同一版本、共享 Django 默认缓存，Worker 需消费已有的 `celery_metadata_task_worker` 队列。

查询请求示例

```json
{
  "operation": "es_index.inspect",
  "bk_tenant_id": "example",
  "params": {"table_ids": ["example.logs"]}
}
```

使用 `help.list` 查询可用操作及默认执行模式，使用 `help.describe` 和 `params.name` 查看参数。可在请求顶层设置 `execution` 为 `sync` 或 `async`。耗时操作按异步提交，避免受网关响应时间限制。帮助和任务查询始终同步。

## 本地执行

管理命令同步执行，输出 JSON。存在失败项时仍输出整批结果并以非零状态退出。

```sh
python manage.py operation help.list --bk_tenant_id example
python manage.py operation help.describe --bk_tenant_id example --params '{"name":"es_index.rotate"}'
python manage.py operation es_index.inspect --bk_tenant_id example --params '{"table_ids":["example.logs"]}'
```

Python 调用默认同步，例如 `execute("es_index.inspect", "example", {"storage_cluster_id": 1})`，其中 `execute` 从 `metadata.operations` 导入。

## ES 操作

| 操作 | 网关默认 | 参数和结果 |
| --- | --- | --- |
| es_cluster.inspect | 异步 | 按 storage_cluster_id 返回 health、nodes 和 attributes |
| es_index.inspect | 异步 | 指定 table_ids 或 storage_cluster_id。集群查询限启用的实体表。按集群读取健康与别名，按写入时间返回 write_alias、write_indices 和 configured_shards。无绑定时列表为空 |
| es_index.rotate | 异步 | 指定 table_ids。每次创建新物理索引并更新别名。force 默认 false，设为 true 允许在索引尚未完全就绪时切换别名 |
| es_index.move_write_alias | 异步 | 指定 table_ids，默认仅处理前一天写别名指向异常 red 索引的情况。可选 force_move 和 dry_run，action 为 moved、planned 或 skipped |
| es_index.update_settings | 同步 | items 中每项包含 table_id 和 number_of_shards，设为 null 移除显式配置。返回 before、after。仅修改 Metadata，既有索引和上游采集配置保持不变 |

批量写入按表串行处理，重复表只执行一次。配置变更同表取最后一项。按集群规模分批，避免长任务占用 Worker。调用方应读取每一项的 success 和 error，单项失败不会回滚其他表。

## 任务与中断

异步提交返回 task_id 和 pending。原应用在相同租户通过以下请求查询状态。

```json
{"operation":"task.get","bk_tenant_id":"example","params":{"task_id":"<提交返回的任务 ID>"}}
```

状态为 pending、running、success 或 failed。success 表示任务已返回，批量操作还需检查 result.items。缓存从最近一次状态更新起保留一小时。缓存过期、进程中断或请求超时后，操作结果可能未知。

滚动操作跨请求不保证幂等。若在 aliases 阶段失败，返回已定位的 new_index。先用 es_index.inspect 查看写别名指向，并核对新物理索引是否已创建。超时或状态不明时不要直接再次滚动。框架不自动重试写操作，也不阻止其他请求同时操作同一结果表。

## 扩展

在 metadata/operations 中用 DRF Serializer 定义参数，用 @operation 注册函数，并从包入口导入对应模块。函数首参为租户，其他参数来自 Serializer，返回可 JSON 序列化的字典。声明 write 和 asynchronous 标记，并用函数说明记录语义。新操作沿用原有网关路由和命令，按应用配置授权。

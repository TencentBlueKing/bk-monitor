# BKLog 4.7 升级到 4.9 的存量采集项迁移

升级到包含迁移命令的 BKLog 4.9 镜像并完成 Django 数据库迁移后，在 BKLog 应用目录运行。命令沿用采集项已有的清洗配置，在原结果表上打开 V4。按照租户和业务分批执行，保留每批输出，先用单条测试采集项完成入库验收。

## 预演

将示例租户、业务和采集项 ID 替换为现场值。租户取业务实际归属的 BKLog 租户。

```bash
# 查看整个租户的迁移清单
python manage.py migrate_log_collectors_to_v4 --bk_tenant_id system --all

# 查看单个业务里的指定采集项，多个 ID 用空格分隔
python manage.py migrate_log_collectors_to_v4 \
  --bk_tenant_id system --bk_biz_id 123 --collector_config_ids 456 789
```

| 输出 | 运维处理 |
| --- | --- |
| `WOULD_MIGRATE` | 清洗载荷通过预演。ES 表同时显示 Metadata 返回的最新物理索引和健康状态。 |
| `BLOCKED` | 核对该行的结果表和原因。ES 为 `yellow`、`red` 或状态无法确认时，先恢复或核实目标物理索引，再重新预演。重点查看当前写入目标的副本分配和写别名。 |
| `ALREADY_V4` | BKLog 与 Metadata 均已启用 V4，执行模式也会跳过。 |
| `WOULD_RECONCILE_V4` | Metadata 已是 V4，执行时仅对齐 BKLog 本地标记。 |
| `SKIP` | 该项已停用、缺少迁移所需配置，或由旧聚类链路接管，按该行原因处理。 |

预演按采集项输出结果和汇总。预演出现 `BLOCKED` 时仍返回完整清单。ES 检查针对最新的物理索引，历史索引或整个集群的颜色与本次判断可能不同。正式下发仍由 Metadata 检查实际写别名所指向的索引。

## 执行

把这一批的 `WOULD_MIGRATE` 和需要对齐标记的采集项 ID 填入命令，追加 `--confirm`。

```bash
python manage.py migrate_log_collectors_to_v4 \
  --bk_tenant_id system --bk_biz_id 123 --collector_config_ids 456 --confirm
```

执行会重新检查当前状态。 `METADATA_V4` 表示已提交并回读清洗配置，`RECONCILED_V4` 表示仅更新了本地标记。同一采集项重复执行会显示 `ALREADY_V4`。各采集项独立处理，执行结果包含 `BLOCKED` 或 `FAILED` 时命令返回非零，按行核对哪些已成功。正式迁移遇到 Metadata 错误或超时，先回读 BKLog 和 Metadata 状态，再决定是否重试。BKBase 已接管的数据源不能仅靠关闭 BKLog 标记来恢复 V3。

## 验收

1. 回读 BKLog `enable_v4`、Metadata `enable_log_v4_data_link` 和清洗规则，核对迁移前后的 Data ID、结果表、索引集、字段、存储集群及保留期。
2. 回读目标 BKBase Databus 和 ES Binding 状态，检查写别名指向的物理索引及其健康状态。
3. 记录切换时刻，在原索引集中按采集主机和事件时间核对切换前后各 5 分钟的分钟桶。记录最近的切换前日志、最早的切换后日志，并结合源端产生日志的频率判断是否有异常空档。
4. 从原有采集源生成一条符合过滤条件的唯一测试标记。在原索引集精准检索该标记，并在底层 ES 回读。两处均应命中一条。自然日志稀疏时，以测试标记确认新链路可用，数据连续性另按源端留存或序列对账。
5. 重新执行同一条测试采集项并确认返回 `ALREADY_V4`，Metadata 修改时间保持一致，再进入下一批。

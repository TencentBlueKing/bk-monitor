# V4 迁移前修复日志 ES 副本

监控和日志平台升级后，在 **BKLog SaaS 容器的 `manage.py` 所在目录**执行。请在同一个 Bash 终端操作。

## 1. 检查 yellow 索引

单租户填 `default`，也兼容原来的 `system`。多租户填业务实际所属的租户 ID。

```bash
read -rp '租户 ID ' TENANT
python manage.py repair_log_es_replicas --bk_tenant_id "$TENANT" --all
```

默认只检查 yellow 索引。核对 `WOULD_REPAIR` 的集群 ID、索引和原副本数。集群整体 red 不影响检查。多节点和外部 ES 仅诊断。

命令仅按 DataID 识别内置采集项，无需挂载 YAML 清单。DataID 在 `1110001` 至 `1119999` 之间（含两端）的采集项显示 `builtin=True`。区间外的采集项符合修复条件时，全量预检会提示 `REVIEW`，请按下文指定业务和采集项 ID 预演。

## 2. 修复内置采集项

仅适用于确认长期只有一个数据节点的蓝鲸自带默认 ES。**降至 0 后没有副本冗余**，请先确认备份可用。

`--builtin-only` 跳过 DataID 为空或不在保留区间的采集项。逐项核对预检结果中的 `data_id`、`builtin=True` 和 `WOULD_REPAIR`，确认目标范围后再执行。

```bash
read -rp '蓝鲸自带 ES 集群 ID ' CLUSTER
python manage.py repair_log_es_replicas --bk_tenant_id "$TENANT" --all --builtin-only \
  --builtin-es-cluster-id "$CLUSTER" --confirm
```

命令将仅因 `same_shard` 无法分配的副本降至 0，目标索引转绿后同步 Metadata 和采集项配置。

## 3. 复查

```bash
python manage.py repair_log_es_replicas --bk_tenant_id "$TENANT" --all
```

核对 `SKIP` 和剩余异常，确认日志相关索引全部为 green 后再执行 [V4 迁移](migrate_log_collectors_to_v4.md)。

## 指定范围与重试

- **非内置采集项**。将第 2 步的 `--all --builtin-only` 换成 `--bk_biz_id 123 --collector_config_ids 456 789`，替换为实际 ID，先去掉 `--confirm` 预演。
- **索引已绿但配置未同步**。在第 2 步加 `--config-only`，先预演再执行。
- **FAILED / BLOCKED**。命令继续检查其他采集项，结束时返回非零。已完成的修改不自动回滚，按提示排查后重试。

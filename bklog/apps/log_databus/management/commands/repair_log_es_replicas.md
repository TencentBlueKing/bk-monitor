# V4 迁移前修复日志 ES 副本

监控和日志平台升级后，在 **BKLog SaaS 容器的 `manage.py` 所在目录**执行。请在同一个 Bash 终端操作。

## 1. 预演批量修复

单租户填 `default`，也兼容原来的 `system`。多租户填业务实际所属的租户 ID。命令从采集项的存储配置读取集群 ID，并核对索引集绑定。

```bash
read -rp '租户 ID ' TENANT
REPAIR=(python manage.py repair_log_es_replicas --bk_tenant_id "$TENANT")
SCOPE=(--all)
"${REPAIR[@]}" "${SCOPE[@]}"
```

**`--all` 同时覆盖该租户下符合条件的内置和自建采集项**，无需填写集群 ID 或采集项 ID。默认只预演 yellow 索引，集群整体 red 不影响检查。核对每条 `WOULD_REPAIR` 的业务、DataID、集群、物理索引和原副本数。

## 2. 执行修复

自行接入的 ES 如果被设为默认集群，也会纳入检查。请确认待修复的集群长期只有一个数据节点。**降至 0 后没有副本冗余**，请先确认备份可用。执行时会重新筛选和校验，预演结果不会锁定名单。

```bash
"${REPAIR[@]}" "${SCOPE[@]}" --confirm
```

命令仅对因 `same_shard` 无法分配副本的 yellow 索引降至 0，目标索引转绿后同步 Metadata 和采集项配置。多节点和非目标集群不会写入。

## 3. 复查

```bash
"${REPAIR[@]}" "${SCOPE[@]}"
```

核对 `SKIP` 和剩余异常，确认日志相关索引全部为 green 后再执行 [V4 迁移](migrate_log_collectors_to_v4.md)。

## 限定范围与重试

如需缩小范围，在第 1 步替换 `SCOPE=(--all)`，预演和执行使用相同范围。

- **限定集群**。用 `SCOPE=(--all --builtin-es-cluster-id 17)`，将 `17` 替换为目标默认集群 ID。其他集群的 yellow 索引只诊断，标记为 `BLOCKED`，不会写入。
- **仅内置项**。用 `SCOPE=(--all --builtin-only)`。仅按 DataID 保留区间 `1110001` 至 `1119999`（含两端）识别，无需 YAML 清单。跳过 DataID 为空或区间外的采集项。
- **指定业务和采集项**。用 `SCOPE=(--bk_biz_id 123 --collector_config_ids 456 789)`，替换为实际 ID。
- **索引已绿但配置未同步**。在选定范围后执行 `SCOPE+=(--config-only)`，先预演再执行。受管索引全部转绿后，仅同步副本配置，不直接修改已有物理索引的副本数。Metadata 可能触发索引轮转及别名更新。
- **FAILED / BLOCKED**。命令继续检查其他采集项，结束时返回非零。已完成的修改不自动回滚，按提示排查后重试。

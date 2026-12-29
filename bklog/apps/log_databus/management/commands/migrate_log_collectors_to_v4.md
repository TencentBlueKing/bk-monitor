# 将存量 Transfer 采集项迁移到 V4

升级到 BKLog 4.9 并完成数据库迁移后，确认数据源的 Kafka 集群已注册到 BKBase。在 **BKLog SaaS 容器的 `manage.py` 所在目录**，用同一个 Bash 终端分步执行。迁移期间不要编辑或启停采集项，也不要发布关联清洗模板。

## 1. 预演一条采集项

单租户填 `default`，也兼容原来的 `system`。两者均按应用租户筛选和迁移。多租户填业务实际所属的租户 ID。

先选一条持续有日志的 ES 采集项，记录 DataID、结果表、索引集、清洗规则和最近上报时间。

```bash
read -rp '租户 ID ' TENANT
read -rp '业务 ID ' BIZ
read -rp '采集项 ID ' ID
V4=(python manage.py migrate_log_collectors_to_v4 --bk_tenant_id "$TENANT")
SCOPE=(--bk_biz_id "$BIZ" --collector_config_ids "$ID")
"${V4[@]}" "${SCOPE[@]}"
```

单条试迁时核对 `selected=1`、`WOULD_MIGRATE` 和 `es_health=green`。比较 `es_replicas` 与 `es_save_replicas`，两者不一致时命令只提示，不会阻止迁移。索引为 yellow 或副本异常时先做 [ES 副本检查](repair_log_es_replicas.md)。

**预演退出码为 0 也可能有 `BLOCKED`**。逐项检查阻塞和跳过原因，旧聚类接管的采集项走旧聚类迁移流程。

## 2. 执行迁移

```bash
"${V4[@]}" "${SCOPE[@]}" --confirm
```

`METADATA_V4` 表示已提交并回读 V4 配置。停用项只预置规则，返回 `PREPARED_V4` 并保持停用。远端已有 V4 规则时只补齐本地标记，返回 `RECONCILED_V4`。

## 3. 复查并验证入库

```bash
"${V4[@]}" "${SCOPE[@]}"
```

运行项应为 `ALREADY_V4`。确认 DataID、结果表和索引集不变，核对 BKBase 链路和 ES 写别名，在原索引集确认切换后有新日志，切换前后无异常断档或重复。停用项应为 `ALREADY_PREPARED_V4`，无需临时启用。

## 扩大范围与重试

- **分批迁移**。单条验收通过后，按下表重设 `SCOPE`，只重跑第 1 步的最后一行预演，再执行第 2、3 步。全量执行会重新筛选名单。
- **失败或超时**。已完成项不会自动回滚。先回读 Metadata 规则和 BKLog 启停状态，再按未完成的采集项 ID 重试。已切换但无新日志时暂停扩批，仅关闭本地 V4 标记无法恢复旧链路。

| 范围 | 在原终端执行，示例 ID 换成实际值 |
| --- | --- |
| 同业务多条 | `SCOPE=(--bk_biz_id "$BIZ" --collector_config_ids 456 789)` |
| 整个业务 | `SCOPE=(--bk_biz_id "$BIZ")` |
| 整个租户 | `SCOPE=(--all)` |

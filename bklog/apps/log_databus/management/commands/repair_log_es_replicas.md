# V4 迁移前检查与修复 ES 副本

监控和日志平台升级并完成数据库迁移后，在 BKLog SaaS 容器的 `manage.py` 目录运行。此命令独立于 [V4 迁移](migrate_log_collectors_to_v4.md)，不会开启 V4。先检查一条，再扩大范围。

## 1. 只读预演

使用 Bash，将租户、业务、采集项替换为实际值。保存输出到受限目录，报告含采集项和物理索引信息。

```bash
umask 077
set -o pipefail
python manage.py repair_log_es_replicas --help
read -r -p '租户 ID ' TENANT
read -r -p '业务 ID ' BIZ
read -r -p '采集项 ID ' ID
WORK=$(mktemp -d)
CHECK=(python manage.py repair_log_es_replicas --bk_tenant_id "$TENANT")
SCOPE=(--bk_biz_id "$BIZ" --collector_config_ids "$ID")
"${CHECK[@]}" "${SCOPE[@]}" | tee "$WORK/preview.txt"
```

同业务可在 `--collector_config_ids` 后用空格列出多个 ID。省略此参数可检查整个业务。用 `--all` 替换整个 SCOPE 可检查整个租户。

默认按运行中 Transfer 采集项查询 Metadata 返回的受管物理索引，只对 yellow 索引核对结果表、DataID、索引集、存储集群和分配原因。没有 yellow 时不修改任何配置。集群整体 red 或其他索引 red 不影响目标索引的诊断和修复。请另行核查 red、状态未知及未纳入 Metadata 管理的历史索引。

| 输出 | 处理方式 |
| --- | --- |
| OK | 默认模式表示受管索引均为 green，未核对配置。配置模式下表示配置也一致 |
| WOULD_REPAIR | 核对 cluster、原副本数、物理索引名单和拟修改项 |
| REVIEW | 自建或来源未核实的单节点采集项需按业务和 ID 单独确认。多节点集群配置差异需人工核对 |
| SKIP | 查看跳过原因，不能据此判定索引已绿 |
| BLOCKED / FAILED | 返回非零退出码。检查分配原因、权限及数据绑定，回读已执行的部分后重试 |

多节点集群仅诊断。数据节点数减一是副本数的理论上限，实际可用节点还受分配规则限制。命令对每个 yellow 索引抽查一个未分配副本。若同时出现 `filter` 和 `same_shard`，请检查索引及集群的节点过滤条件，再判断副本数。

## 2. 确认单节点部署后修复

写入前复查目标索引的 UUID、主分片、数据节点数和未分配原因。目标索引自身变为 red、主分片异常或分配受其他因素限制时停止该项修复。

**降至 0 后没有副本冗余。** 仅适用于部署方确认长期只有一个数据节点的蓝鲸自带默认 ES。默认集群标记和在线节点数无法证明部署规格。需保留冗余、节点临时离线或用户外接的集群应恢复节点或联系管理员。确认备份可用、无并发编辑或集群变更，具备 Metadata 读写、ES 健康和分配查询、修改索引设置权限后再操作。

```bash
read -r -p '核实过的蓝鲸自带 ES 集群 ID ' CLUSTER
"${CHECK[@]}" "${SCOPE[@]}" --builtin-es-cluster-id "$CLUSTER" --confirm | tee "$WORK/apply.txt"
```

首条验证通过后，批量修复内置采集项可将 SCOPE 改为 `SCOPE=(--all --builtin-only)`，重新预演并核对后再执行，另存报告。`--builtin-only` 依据 `BK_LOG_BUILTIN_COLLECT_CONFIG_PATH` 内的 dataId、moduleName 和采集项来源判断。清单缺失时禁止批量修复，可逐项确认。

只对分配解释仅为 `same_shard` 的目标黄灯索引逐个调整副本，等待转绿并核对主分片数。随后同步 Metadata 的索引设置及采集项副本数。ES 和 Metadata 写入无法通过本地事务撤销，某项失败不回滚已完成项。保留报告中的原值，恢复冗余前先补齐节点，再按原值恢复采集项存储配置及对应物理索引设置。

## 3. 可选的配置补刷

已有索引全部为 green，但采集项或 Metadata 仍保留过高的副本数时，用 `--config-only` 单独检查和校正，避免新索引再次变黄。物理索引修复成功、配置同步失败时也使用此模式重试。该模式不修改物理索引的副本数，跳过仍有非绿色索引的采集项。

```bash
"${CHECK[@]}" "${SCOPE[@]}" --config-only | tee "$WORK/config-preview.txt"
# 核对配置预演结果后执行
"${CHECK[@]}" "${SCOPE[@]}" --config-only --builtin-es-cluster-id "$CLUSTER" --confirm | tee "$WORK/config-apply.txt"
```

## 4. 复查

```bash
"${CHECK[@]}" "${SCOPE[@]}" | tee "$WORK/verify.txt"
"${CHECK[@]}" "${SCOPE[@]}" --config-only | tee "$WORK/config-verify.txt"
"${CHECK[@]}" --all | tee "$WORK/tenant.txt"
```

没有 yellow 不能证明所有日志索引均已转绿。另行检查红灯、未覆盖项及查询失败项，确认日志相关索引全部为 green 后，重新预演 V4 迁移，核对实际写别名、目标索引健康、拟提交的副本数及新日志入库。

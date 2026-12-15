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

命令核对运行中 Transfer 采集项的结果表、DataID、索引集、存储集群及 Metadata 返回的全部受管物理索引。停用项、其他存储和未纳入 Metadata 当前管理版本的历史索引不在修复范围内。请另行核查历史索引。

| 输出 | 处理方式 |
| --- | --- |
| OK | 内置单节点候选集群的受管索引已绿，存储配置和本地副本数均为零 |
| WOULD_REPAIR | 核对 cluster、原副本数、物理索引名单和拟修改项。物理索引已绿时也可能只需校正配置 |
| REVIEW | 自建或来源未核实。由用户决定是否按业务和采集项 ID 单独确认 |
| SKIP | 查看跳过原因，不能据此判定索引已绿 |
| BLOCKED / FAILED | 返回非零退出码。检查分配原因、权限及数据绑定，回读已执行的部分后重试 |

## 2. 确认单节点部署后修复

**降至 0 后没有副本冗余。** 仅适用于部署方确认长期只有一个数据节点的蓝鲸自带默认 ES。默认集群标记和在线节点数无法证明部署规格。需保留冗余、节点临时离线或用户外接的集群应恢复节点或联系管理员。确认备份可用、无并发编辑或集群变更，具备 Metadata 读写、ES 健康和分配查询、修改索引设置权限后再操作。

```bash
read -r -p '核实过的蓝鲸自带 ES 集群 ID ' CLUSTER
"${CHECK[@]}" "${SCOPE[@]}" --builtin-es-cluster-id "$CLUSTER" --confirm | tee "$WORK/apply.txt"
```

首条验证通过后，批量修复内置采集项可将 SCOPE 改为 `SCOPE=(--all --builtin-only)`，重新预演并核对后再执行，另存报告。`--builtin-only` 依据 `BK_LOG_BUILTIN_COLLECT_CONFIG_PATH` 内的 dataId、moduleName 和采集项来源判断。清单缺失时禁止批量修复，可逐项确认。

只对分配解释仅为 `same_shard` 的目标黄灯索引逐个调整副本，等待转绿并核对主分片数。随后同步 Metadata 的索引设置及采集项副本数。ES 和 Metadata 写入无法通过本地事务撤销，某项失败不回滚已完成项。保留报告中的原值，恢复冗余前先补齐节点，再按原值恢复采集项存储配置及对应物理索引设置。

## 3. 复查

```bash
"${CHECK[@]}" "${SCOPE[@]}" | tee "$WORK/verify.txt"
"${CHECK[@]}" --all | tee "$WORK/tenant.txt"
```

检查剩余黄灯、红灯和未覆盖项。处理完本批异常后，重新预演 V4 迁移，核对实际写别名、目标索引健康、拟提交的副本数及新日志入库。

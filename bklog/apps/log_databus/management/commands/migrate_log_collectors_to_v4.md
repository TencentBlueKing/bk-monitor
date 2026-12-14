# BKLog 存量采集项 V4 迁移操作手册

**Transfer 清洗链路 · BKLog 4.7 → 4.9**　｜　关联变更 [BKLog #13812](https://github.com/TencentBlueKing/bk-monitor/pull/13812)、[#13813](https://github.com/TencentBlueKing/bk-monitor/pull/13813)、[#13814](https://github.com/TencentBlueKing/bk-monitor/pull/13814)　｜　2026-12-14

在原结果表上重存 Transfer 清洗配置，保留采集项、DataID 和索引集。运行中的采集项切换到 V4，停用项只预置规则，保持停用。一次处理一个租户，可选单条采集项、同业务多条、整个业务或整个租户。

> **先迁一条持续有日志的采集项，确认新日志入库后再扩大范围。** 预演出现 `BLOCKED` 时退出码仍可能为 0。正式执行逐项处理，部分失败不会回滚已完成项。命令不提供反向迁移。

## 操作速查

| 阶段 | 追加参数 | 影响与成功标志 |
|---|---|---|
| 1　前置检查 | `--help` | 确认部署包包含命令，核对租户、业务、数据源和存储 |
| 2　迁移预演 | 不加 `--confirm` | 输出 `mode=PREVIEW`。核对名单、规则数、索引状态和阻塞项 |
| 3　正式迁移 | `--confirm` | **有写入**。运行项返回 `METADATA_V4`，停用项返回 `PREPARED_V4`，仅补本地标记返回 `RECONCILED_V4` |
| 4　状态与验收 | 重跑预演命令 | 核对 `ALREADY_V4` 或 `ALREADY_PREPARED_V4`，运行项还要验证新日志入库 |
| 5　扩大范围 | 更换范围参数 | 按批、业务或租户重复第 2 至 4 步 |
| 6　异常处理 | 指定未完成的采集项 ID | 先回读远端状态，排除原因后再预演和执行 |

## 1　前置检查

### 1.1 确认执行环境

升级到包含迁移命令的 BKLog 4.9 镜像并完成 Django 数据库迁移。在目标环境的 **BKLog SaaS 容器**中，进入包含 `manage.py` 的目录，使用应用的 Python 环境和 Bash。先确认帮助中包含 `--collector_config_ids`、`--all` 和 `--confirm`。下列命令分步执行，不要整篇连续粘贴运行。

```bash
python manage.py migrate_log_collectors_to_v4 --help
```

在同一个 Bash 会话设置变量。租户 ID 取自 BKLog 业务空间。首次选择一条运行中、有稳定流量的 ES 采集项。工作目录使用本次试迁专用、可持久化且仅操作人可读写的绝对路径。

```bash
read -r -p "租户 ID： " TENANT
read -r -p "业务 ID： " BIZ
read -r -p "试迁采集项 ID： " ID
read -r -p "本次变更工作目录： " WORK
umask 077
set -o pipefail
mkdir -p -- "${WORK:?请填写工作目录}"
SCOPE=(--bk_biz_id "$BIZ" --collector_config_ids "$ID")
printf 'tenant=%s  scope=%s  work=%s\n' "$TENANT" "${SCOPE[*]}" "$WORK"
```

### 1.2 迁移前逐项确认

- **业务范围**　核对环境、租户、业务、采集项及启停状态。迁移窗口内避免并发编辑、启停采集项或发布关联清洗模板。
- **数据基线**　记录 DataID、结果表、索引集、字段、清洗规则、存储集群、保留期和最近上报时间。绑定模板的采集项会应用当前已发布的配置，先核对模板差异。
- **BKBase**　确认本批数据源用于 V4 DataID 的 Kafka 集群已注册到 BKBase。
- **新建采集项**　核对 `log_v4_data_link` 开关，数据库已有显式配置时以该配置为准。存量迁移范围由命令参数指定。

## 2　迁移预演

```bash
python manage.py migrate_log_collectors_to_v4 \
  --bk_tenant_id "$TENANT" "${SCOPE[@]}" \
  2>&1 | tee "$WORK/before.log"
```

预演生成并校验拟提交的配置，不向 Metadata 提交迁移。保留第一次的 `before.log`，复查时改用新文件名。先核对 `mode=PREVIEW` 和 `selected` 数量。若为 0，先排查租户、业务及筛选条件。再按 `collector_config_id` 和 `table_id` 逐项核对，`clean_rules` 表示规则条数。

| 预演输出 | 加 `--confirm` 后的预期结果 | 执行前判断 |
|---|---|---|
| `WOULD_MIGRATE` | `METADATA_V4` | 运行中，准备重存并回读 V4 配置。ES 表先核对索引健康及副本数。 |
| `WOULD_PREPARE_V4` | `PREPARED_V4` | 采集项和结果表均停用，只预置规则。 |
| `WOULD_RECONCILE_V4` | `RECONCILED_V4` | Metadata 已开启 V4 且有清洗规则，仅补齐 BKLog 的 `enable_v4`。 |
| `ALREADY_V4` | 原状态，跳过 | 运行中，两侧标记已开启且 Metadata 有规则，仍需独立确认入库。 |
| `ALREADY_PREPARED_V4` | 原状态，跳过 | 停用项已预置规则，无需为验收临时启用。 |
| `SKIP` | 跳过 | 逐条确认原因。非 Transfer、缺少结果表、DataID 或索引集的项需单独核实。旧聚类接管的项走旧聚类迁移流程。 |
| `BLOCKED` | 该项不迁移 | 先排查该行原因，再预演。要先迁其他项，可明确指定已通过的 ID。 |

**ES 采集项**　需要重存的运行项应返回 `es_index` 和 `es_health=green`。核对 `es_primary_shards`、`es_replicas` 与拟提交的 `es_save_replicas`。副本数不一致只提示，不会自动阻塞。存在差异时先查第 6.2 节。

## 3　正式迁移

> **从本步起会写入。** 执行时会重新筛选范围，预演不会锁定名单。先核对下方打印的租户、范围和工作目录，确认与刚才预演的一致。若必须严格限定名单，按业务显式传入采集项 ID。

```bash
printf 'tenant=%s  scope=%s  work=%s\n' "$TENANT" "${SCOPE[*]}" "$WORK"
```

确认范围后执行，保留命令输出和退出码。

```bash
python manage.py migrate_log_collectors_to_v4 \
  --bk_tenant_id "$TENANT" "${SCOPE[@]}" --confirm \
  2>&1 | tee "$WORK/apply.log"
printf 'exit=%s\n' "$?" | tee -a "$WORK/apply.log"
```

- 核对 `mode=APPLY`、`selected`、每项结果和末尾汇总。`METADATA_V4` 只表示已提交并回读配置，仍需验收入库。
- 出现 `BLOCKED` 或 `FAILED` 时，命令继续处理其余项，最后返回非零。`SKIP` 本身不会触发非零退出。按实际结果分别记录已完成、跳过和待处理项。

## 4　状态核验与业务验收

对同一范围再次预演，保留原始输出。

```bash
python manage.py migrate_log_collectors_to_v4 \
  --bk_tenant_id "$TENANT" "${SCOPE[@]}" \
  2>&1 | tee "$WORK/after.log"
```

| 验收对象 | 通过标准 |
|---|---|
| 采集项与结果表 | BKLog 的 `enable_v4` 和 Metadata 的 `option.enable_log_v4_data_link` 均为真，`option.log_v4_data_link.clean_rules` 符合预期。DataID、结果表、索引集、字段、存储集群及保留期与迁移前一致 |
| 运行项 | 复查为 `ALREADY_V4`。BKBase Databus 和对应存储绑定正常。ES 场景核对 ES Binding、写别名实际指向、目标索引健康、主分片和副本配置 |
| 停用项 | 复查为 `ALREADY_PREPARED_V4`。采集项和 Metadata 结果表仍停用，规则已预置。无需为验收临时启用 |
| 数据连续性 | 在原索引集按采集主机和事件时间，对比切换前后各 5 分钟的分钟桶。核对切换前最后一条和切换后第一条日志，结合源端频率判断空档。需逐条核验时用源端留存或序列号对账 |
| 新日志 | 在获准写入的采集源生成一条符合过滤条件的唯一标记。确认源端写入后，同一采集项在底层 ES 和原索引集各命中一次。无样本时区分源端无流量和链路异常，待验证项单列 |
| 重复执行与留档 | 如需验证正式重跑，限定相同 ID，确认跳过且 Metadata 修改时间未变。保存版本、切换时间、前后清单、执行结果和入库证据 |

**停用项后续启用**　有恢复需求时走正常启用入口。Metadata 会在启用时检查或准备 ES 写入索引与写别名，并按预置规则下发 V4。启用后再补做链路和入库验收。

## 5　扩大迁移范围

单条验收通过后，**每次只选下列一种范围**，新建本批专用工作目录，复核 `TENANT`、`BIZ` 和 `SCOPE`，再重复第 2 至 4 步。每批保留独立的 `before.log`、`apply.log` 和 `after.log`。

```bash
read -r -p "本批变更工作目录： " WORK
mkdir -p -- "${WORK:?请填写工作目录}"
```

### 5.1 同一业务按采集项 ID 分批

多个 ID 用空格分隔。若有 ID 不存在或不属于该业务和租户，整批会在处理前报错。

```bash
read -r -a IDS -p "本批采集项 ID（空格分隔）： "
SCOPE=(--bk_biz_id "$BIZ" --collector_config_ids "${IDS[@]}")
```

### 5.2 单业务全量

```bash
SCOPE=(--bk_biz_id "$BIZ")
```

### 5.3 单租户全量

```bash
SCOPE=(--all)
```

业务和租户全量都会预筛已有结果表的 Transfer 采集项，包含启用和停用项。全量重跑会重新纳入符合条件的新增项或已解除阻塞的项。更换租户时重新设置 `TENANT`，切回单业务时重新核对 `BIZ`。

## 6　异常处理

### 6.1 失败重试

| 现象 | 处理方式 |
|---|---|
| 采集项与结果表启停状态不一致 | 核实两侧真实状态和在途操作，待状态一致后再预演。 |
| 结果表、DataID、字段或存储校验失败 | 对照基线、清洗模板和当前配置查明差异。若重存期间 Metadata 已变化，待并发操作结束后重新预演。 |
| ES 为 `yellow`、`red` 或无法确认 | 按下节排查目标物理索引。无法获取状态时，先恢复 Metadata 对 ES 的探测。 |
| `FAILED`、写入超时或提交后进程中断 | Metadata 可能已收到写入。先回读两侧开关、规则、启停状态和实际链路，再对受影响 ID 预演。若显示 `WOULD_RECONCILE_V4`，确认远端规则正确后再执行标记对齐。 |

重试优先按第 5.1 节指定同一业务下未完成的 ID，先预演再执行。已完成项会按当前状态跳过。**BKBase 已接管的数据源无法仅靠关闭 BKLog 标记恢复旧链路。** 若配置已迁但入库异常，暂停扩大批次，保留逐项输出并排查链路。

### 6.2 ES 索引健康与副本排查

命令对需要重存的运行中 ES 表检查 Metadata 列出的最新物理索引。集群整体为 `yellow` 时，该索引仍可能为 `green`。最新索引也可能还未绑定当前时段的写别名，正式保存后需重新核实实际写入目标。

- `es_index`、`es_health` 标明本次检查的物理索引和健康状态，只有 `green` 通过健康检查。
- `es_primary_shards` 为主分片数，`es_replicas` 为每个主分片的副本数。生成配置且包含副本设置时，`es_save_replicas` 为本次重存拟提交的副本数。**副本数不一致只提示，不会自动阻塞**，请先核对 ES 和 BKLog 存储配置。

用预演输出的精确物理索引名替换占位符，在 ES Dev Tools 中查询。结合分片分配解释确认未分配的是主分片还是副本，并核对符合分配条件的数据节点数。

```http
GET /<物理索引>/_settings?flat_settings=true
GET /_cluster/health/<物理索引>
GET /_cat/shards/<物理索引>?v
GET /<物理索引>/_alias
```

需要保留副本冗余时，优先恢复或增加符合分配条件的数据节点。**仅限已批准放弃副本冗余的单数据节点测试环境**，确认黄灯由副本无法分配引起后，才可单独执行以下变更。记录原设置，逐个指定物理索引，禁止使用通配符，保持主分片数不变。

```http
PUT /<物理索引>/_settings
{"index":{"number_of_replicas":0}}
```

重新执行上面的查询，确认目标索引变绿。同步保存对应的 BKLog 存储副本配置并从 Metadata 回读，避免后续新索引沿用旧副本数。对受影响的采集项重新预演，确认主分片数未变、物理索引和拟提交的副本数一致，再按原范围执行。

## 附录　命令参数

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--bk_tenant_id` | 必填 | 单租户部署须与应用租户一致，多租户部署逐租户执行 |
| `--bk_biz_id` | 与 `--all` 二选一 | 指定租户下的业务 ID，不能为 0 |
| `--collector_config_ids` | 不限 ID | 只能配合 `--bk_biz_id` 使用，多个采集项 ID 用空格分隔 |
| `--all` | 关闭 | 指定租户下全部符合条件的采集项 |
| `--confirm` | 关闭 | 省略时仅预演，指定后正式写入 |

[命令入口](https://github.com/TencentBlueKing/bk-monitor/blob/master/bklog/apps/log_databus/management/commands/migrate_log_collectors_to_v4.py) · [迁移测试](https://github.com/TencentBlueKing/bk-monitor/blob/master/bklog/apps/tests/log_databus/test_migrate_log_collectors_to_v4.py)

# 监控平台 3.9.x 单租户原地升级操作手册

**什么时候用这份手册？** 监控平台已经从 3.9.x 升级到新版，采集的数据还由旧服务 Transfer 处理。现在需要把这部分工作交给新服务 BKBase V4。

切换后，新指标写入 VictoriaMetrics（简称 VM），事件和普通 APM 调用链记录仍写入原来的 Elasticsearch（ES）。历史指标留在 InfluxDB，本次不搬迁。升级后查询旧时间段可能看不到原来的曲线。

**第一次操作**，先按第 1～3 步检查环境、准备存储、保存升级前的清单。第 4 步先选一个正在上报的自定义指标，确认页面持续出现新数据，再分批处理其他来源。

| 你要做什么 | 从哪里开始 |
| --- | --- |
| 只做升级前检查，不改配置 | 运行第 1 步和第 3 步。第 2 步只用 `storage-status` 查看现状 |
| 第一次切换一个数据源 | [开始前的准备](#开始前的准备)，然后按顺序执行第 1～4 步 |
| 已经试过一个，准备批量切换 | [按业务或场景分批](#按业务或场景分批) |
| 有拨测任务 | [拨测任务怎么切换](#拨测任务怎么切换)，需要多做一次任务下发 |
| 执行中断、报错或查不到数据 | [出错后从哪里继续](#出错后从哪里继续) |
| 只负责业务验收，没有后台权限 | [在页面上确认数据](#在页面上确认数据) |

> **先看清哪些操作会影响现网。** 第 2 步会更新存储配置。第 4 步执行 `migrate` 后，新服务就可能开始接收数据，和旧服务 Transfer 分担处理任务。请在安排好的变更时间内执行。脚本不会自动回退，也不保证新旧两边都收到完整数据。

## 开始前的准备

- 请部署人员确认这是**单租户**环境，已部署完整升级版本和 BKBase V4，已准备好 VM，原来使用的消息队列 Kafka 和 ES 仍可用。
- 运维人员进入目标环境的监控 API 容器，在有 `manage.py` 的目录执行命令。使用容器原有的 Python 和配置。需要进入容器时可参考[如何进入执行环境](#如何进入执行环境)。先确认目标集群、备份和故障联系人。
- 业务人员选好一个近期持续出数、影响范围小的指标，记下所在空间、指标名、常用筛选条件、上报间隔和最近一次数据时间。稍后用同样的条件复查。

先确认能看到升级命令，再建立本次报告目录。除备份外，请在同一个终端操作。**每次只执行一个代码块**，核对结果后再往下做。

```bash
python manage.py upgrade_v4 --help
```

看到 `check`、`prepare-storage`、`inventory`、`migrate` 和 `verify` 后继续。如果提示找不到命令，请部署人员确认容器和版本。

```bash
REPORTS=$(mktemp -d /tmp/upgrade-v4.XXXXXX)
echo "$REPORTS"
```

记下打印的目录。它位于容器临时目录，请在第 3 步完成后和每批操作后[备份报告](#备份报告和恢复终端)。已有持久目录时可以直接把 `REPORTS` 设为其中一个新的空目录。

**怎么看命令结果**　命令会在屏幕显示结果，同时把报告写入 `--output` 指定的文件。先看最外层的 `success`，再按每一步的提示核对。最外层 `success` 为 `false` 或出现 `CommandError` 时先停下来，已经成功的项目仍然生效。**同名文件会覆盖，重试请换文件名。**

## 第 1 步　检查监控服务能否正常访问

只读。检查升级程序是否完整、单租户配置、BKBase V4 接口和监控页面使用的统一查询服务（unify-query）。

```bash
python manage.py upgrade_v4 check --output "$REPORTS/check.json"
```

**可以继续**　最外层 `success: true`。这里用一个固定算式测试查询服务是否响应，所以 `sample_query_verified: false` 是正常的。真正的数据在第 4 步检查。

**检查失败**　找到失败项，修复后重新执行本步。

| 失败项 | 请谁检查什么 |
| --- | --- |
| `config` | 部署人员确认单租户、V4 开关和默认计算平台业务配置 |
| `runtime` | 部署人员检查是否完整发布了升级版本，单独复制命令文件会缺少配套代码 |
| `bkbase_api` | 计算平台管理员检查报告中失败的接口、网络和权限 |
| `unify_query_api` | 监控管理员检查统一查询服务、访问地址和超时原因 |

## 第 2 步　让新服务识别原有存储

> **只做检查的人员请跳过注册命令**，直接运行本节的 `storage-status`。

**注册会修改配置。** 不需要手工整理集群编号。脚本根据监控中已有的引用找出 Kafka 和 ES，按需先把 Kafka 登记到采集服务 GSE，再将 Kafka 和 ES 注册到 BKBase，并检查默认 VM。

执行前确认两项自动调整适用于本环境。

- 已有默认 VM 时保持原样。没有默认 VM 时，脚本会选用已存在的 `vm_default`。两者都没有时，请部署人员先完成 VM 初始化。
- Kafka 地址恰好为 `bk-kafka` 时，会改为 `bk-kafka.blueking.svc.cluster.local` 并重新注册。如果使用其他命名空间或集群域名，先让部署人员确认这个地址可用。其他地址保持原样。

```bash
python manage.py upgrade_v4 prepare-storage --output "$REPORTS/storage.json"
```

**可以继续**　最外层 `success: true`，`status.problems` 为空。自动调整的内容记录在对应集群的 `changes` 中。

**还在等待**　默认每 5 秒重查一次，等待时间设为 60 秒。如果注册已成功，只是状态为 `Pending`，稍后执行下面的只读命令。无需再次注册。

```bash
python manage.py upgrade_v4 storage-status --output "$REPORTS/storage-status.json"
```

**仍未就绪**　将 `status.problems` 里的集群名称、类型、`namespace`、`phase` 和 `message` 交给存储或计算平台管理员。若 `results` 中有注册失败项，修复后再重试注册。可以先做第 3 步盘点，依赖异常集群的数据源先不要切换。

## 第 3 步　保存升级前的清单和数据情况

只读。**在第一次切换前执行并保存好 `before.json`**。这份清单记录每个数据源的编号（DataID）、谁在使用它、升级前是否有上报，以及当时能否查到事件等数据。后面每批都引用这份文件。

```bash
python manage.py upgrade_v4 inventory --capture-baseline --output "$REPORTS/before.json"
```

**先看清单。** `success: true` 表示盘点完成。查看 `summary.states`，按下表处理。报告太长时可用[清单摘要命令](#快速查看大报告)，直接列出试切候选和需处理的来源。

| 清单状态 | 怎么处理 |
| --- | --- |
| `pending` | 可以纳入本次计划。重复盘点时，已切换的来源也可能显示这个状态，请用迁移和收尾报告核对进度 |
| `blocked` | 查看 `reasons`，交给监控管理员处理。其他互不影响的来源可以单独切换 |
| `skipped` | 已停用、没有启用的表或没有活跃使用方，先保留 |
| `excluded` | 例如日志平台负责的来源、APM 自行写入 ES 的数据，跟随原流程 |
| `retired` | 废弃内置组件，单独核准后才能停用，见[旧组件处理](#旧组件处理) |

**再选一个试切对象。** 优先选 `scene` 为 `custom-metric`、`shared` 为 `false`，且业务人员能在页面找到的来源。没有候选时，从 `items` 里选其他有持续上报、影响范围明确的普通指标。用 `data_id` 对照 `baseline.results` 中的 `kafka.state`，`has_data` 表示近期有上报。找不到合适对象时先确认采集是否正常，不要直接扩大到全量。

- 旧 InfluxDB 显示 `unavailable` 属于预期，表示没有检查旧指标样本。ES 默认检查最近 5 分钟。遇到 `error` 是检查失败，不能据此认定原来没有数据。
- 查看 `missing_data_ids` 和 `tasks_without_source`，记录未找到的来源和拨测任务。`shared: true` 表示存在多个表或使用方，先确认全部影响范围。
- 备份 `before.json`。再次盘点请另存文件，切换后生成的清单无法还原切换前的情况。

## 第 4 步　先切换一个数据源

下面用一个持续上报的普通指标走完一轮。每一批都依次做**下发配置、检查状态、更新查询、核对数据、交接和复查**。拨测在检查状态后有额外操作。

### 4.1 确认编号并下发配置

把引号内的中文替换为上一步选定的数字编号。这里要填**数据源编号**，不要填业务编号。先查看它关联的表（`tables`）、使用方（`consumers`）和目标存储（`target_storage`）。

```bash
DATA_ID='填写数据源编号'
BATCH="$REPORTS/batch-01"
mkdir "$BATCH"
python manage.py upgrade_v4 inventory --data-ids "$DATA_ID"
```

确认只有一项、状态为 `pending`、名称和业务正确，指标目标为 `vm`。下面的命令开始实际切换，默认使用第 2 步确认的 VM。

```bash
python manage.py upgrade_v4 migrate --from-inventory "$REPORTS/before.json" \
  --data-ids "$DATA_ID" --output "$BATCH/migrate.json"
```

**可以继续**　试切时 `matched_count` 为 1，`configuration_success` 为 `true`，`results` 中该编号成功且没有 `skipped`。默认不等待服务就绪，`ready_checked: false` 正常。保留 `migrate.json`，后续命令会用它确定本批范围。

**有失败或跳过**　查看该项的 `error` 或 `skipped`。后面按迁移报告检查时只会选中成功且未跳过的项目，务必单独记下遗漏项。

### 4.2 检查新服务是否就绪

```bash
python manage.py upgrade_v4 status --from-report "$BATCH/migrate.json" \
  --output "$BATCH/status.json"
```

**可以继续**　每个目标的 `components_ok` 都为 `true`。普通数据源继续 4.3。拨测先去[切换任务并下发](#拨测任务怎么切换)。

**还没就绪**　这条命令只查一次。看到 `Pending`，稍后只重查 `status`。持续失败时查看该项 `result` 中的 `missing`、`error` 和 `components` 中的失败原因。先不要重复执行 `migrate`。

### 4.3 让监控页面查到新的数据

更新查询服务记录的表、标签和可见空间。单批试切执行一次即可。`--mode all` 只刷新报告关联的对象。多批操作按[批量刷新方法](#按业务或场景分批)合并，避免反复刷新同一空间。

```bash
python manage.py upgrade_v4 routes --from-report "$BATCH/migrate.json" \
  --mode all --output "$BATCH/routes.json"
```

**可以继续**　`success: true`，`targets.table_ids` 中有预期的表。新增表还要核对 `targets.spaces` 是否覆盖使用方。刷新失败只重试本步。

### 4.4 核对上报和查询结果

等至少一个上报周期，再运行以下命令。它会检查服务状态、Kafka 中的上报，以及通过统一查询服务能否查到新数据。默认查最近 5 分钟，起点最早到本批迁移开始时间。

```bash
python manage.py upgrade_v4 verify --from-inventory "$REPORTS/before.json" \
  --from-migration "$BATCH/migrate.json" --wait-timeout 60 \
  --output "$BATCH/verify.json"
```

**看 `summary` 和每个来源的 `assessment.state`。** 多个来源可用[验收摘要命令](#快速查看大报告)。即便命令成功，以下几种情况也要分开记录。

| 看到的结果 | 是否可以交接 |
| --- | --- |
| `has_output` | 目标表有数据。继续在页面核对新数据的时间、对象和数值 |
| `no_input_before_and_after`、`no_data_before_and_after` | 前后都为空，暂记「待样本」。等真实上报或事件发生后复查 |
| `skipped`、`not_checked` | 本次没有完整检查，查明原因后补验 |
| 其他结果或命令失败 | 暂停该来源的交接，按[报错处理表](#出错后从哪里继续)排查 |

### 在页面上确认数据

请业务人员进入原来的业务或空间，把时间范围调到切换之后，按升级前记录的条件查询。**重点看最新时间是否继续往前走**，避免把旧曲线当成新数据。

| 采集内容 | 请业务人员确认 |
| --- | --- |
| 主机、进程、插件、自定义指标 | 同一台主机、进程或实例的曲线仍在更新，数值和单位合理，常用筛选条件仍有效 |
| 系统事件、自定义事件 | 新发生的事件可以找到，时间、对象和内容正确。期间没有事件就登记待验 |
| 容器 | 选择原集群和命名空间，指标和事件分开检查 |
| APM | 同一应用有新的指标点，能检索到新请求对应的调用链 |
| 拨测 | 任务仍在运行，每种使用中的协议都能看到新的探测结果 |

抽查常用 Grafana 面板和告警策略的查询结果。只有发现表名、指标名、字段或维度确实变化时，才调整受影响的配置。无需统一改写仪表盘和告警策略。

### 4.5 交接给新服务并复查

> **这一步会删除所选数据源的旧 Transfer 配置。** 只填写已核对通过、全部使用方都可以交接的编号。待样本、已跳过、失败和旧共享拨测来源先保留。命令会检查服务状态，但不会替你判断数据是否正常。

重新填写本批通过验收的编号。多项交接时，将下面命令中的中文连同引号一起换成空格分隔的数字列表。此命令不会停止整个 Transfer 服务，也不会删除历史数据。

```bash
python manage.py upgrade_v4 finalize --data-ids '填写已验收的数据源编号' \
  --output "$BATCH/finalize.json"
```

**逐项核对**　`results` 中的 `item` 是交接的编号，`success: true` 表示该项已完成。记下完成时间。只对本次实际交接成功的编号复查。

持续上报的指标可在交接完成 **3 分钟后**查最近 **2 分钟**，让查询范围完全落在交接之后。低频数据要等新的上报，并相应增大 `--window`（秒），避免包含交接前的数据。

```bash
python manage.py upgrade_v4 verify --from-inventory "$REPORTS/before.json" \
  --from-migration "$BATCH/migrate.json" --data-ids '填写本批交接成功的编号' \
  --window 120 --output "$BATCH/after.json"
```

**本批完成**　确认交接成功的编号和复查结果逐个对应，`has_output` 且页面仍有新数据，再扩大范围。出现断流时停止下一批，保留报告，联系监控管理员按现场恢复方案处理。

每批交接时留下这份记录，方便下一位值班人员接手。

| 批次和时间 | 已交接并复查通过的编号 | 已下发但待验的编号和原因 | 跳过或失败项、跟进人 | 报告位置 |
| --- | --- | --- | --- | --- |
|  |  |  |  |  |

## 按业务或场景分批

试切通过后，沿用第 3 步的 `before.json`。每一批用一个新目录，以下从第 2 批开始。**这里只替换 4.1 的选取范围**，每批仍需检查、刷新、验收和交接。

```bash
BATCH="$REPORTS/batch-02"
mkdir "$BATCH"
```

例如，只迁移一个业务下的自定义指标。先预览当前关联的来源，再与原清单核对。注意盘点用单数 `--scene`，迁移用复数 `--scenes`。

```bash
BIZ_ID='填写业务编号'
python manage.py upgrade_v4 inventory --scene custom-metric --biz-ids "$BIZ_ID"
```

```bash
python manage.py upgrade_v4 migrate --from-inventory "$REPORTS/before.json" \
  --scenes custom-metric --biz-ids "$BIZ_ID" --output "$BATCH/migrate.json"
```

需要换范围时，替换上例的 `--scenes custom-metric --biz-ids "$BIZ_ID"`。同时指定多个条件时，来源必须全部满足。**选中的是整个数据源**，按业务筛选也会影响同一个数据源下的其他使用方。

| 想处理的范围 | 迁移时用的参数 |
| --- | --- |
| 指定几个数据源 | `--data-ids` 后依次填写数字，空格分隔 |
| 主机系统指标、系统进程、系统事件 | 分别用 `--scenes host`、`--scenes system-process`、`--scenes system-event`。共享来源先确认全部使用方 |
| 采集插件、平台内置指标 | 分别用 `--scenes plugin`、`--scenes builtin-metric` |
| 自定义指标、事件、格式 | 分别用 `--scenes custom-metric`、`--scenes custom-event`、`--scenes custom-format`。自定义格式沿用已有清洗配置 |
| 容器指标和事件 | `--scenes container`，只做其中一种时按清单挑选对应的 `data_id` |
| APM 指标和普通调用链 | `--scenes apm`，指标去 VM，调用链沿用原 ES。专用采样链路单独处理 |
| 拨测 | `--scenes uptimecheck`，随后按下节切换任务 |
| 为部分指标指定其他 VM | 在本批范围参数后加 `--vm-cluster-name` 和已注册、已就绪的集群名称。第 2 步默认只检查默认 VM |

**一次下发整份清单**也是独立选择。仅在整份清单都允许重新下发时，把范围参数换成 `--all`，不要同时传业务、场景或编号。此前试切成功的来源也会再次处理，已按不同 VM 分配的来源请继续分批执行。旧组件不会自动停用，阻塞项会报错，其余项仍可能成功。

以下命令与上面的分批操作二选一。它只下发配置，之后仍要从 4.2 开始检查。

```bash
BATCH="$REPORTS/batch-all"
mkdir "$BATCH" && python manage.py upgrade_v4 migrate --all \
  --from-inventory "$REPORTS/before.json" --output "$BATCH/migrate.json"
```

### 多批怎样减少等待和刷新次数

- 存储较多时，`prepare-storage` 可加 `--skip-status`，之后用 `storage-status` 集中确认。只查一次可加 `--wait-timeout 0`。
- `migrate` 默认只下发配置。需要等待时加 `--check-status --wait-timeout 60 --poll-interval 5`。多批可以按下面的方式统一检查。
- 以下示例假设第 2、3 批都已下发。把路径换成本次**尚未刷新**的批次，不要把已经验收的试切批次再加进来。

```bash
python manage.py upgrade_v4 status --from-report \
  "$REPORTS/batch-02/migrate.json" "$REPORTS/batch-03/migrate.json" \
  --output "$REPORTS/status-02-03.json"
```

确认就绪后，合在一起刷新一次。相同表和空间会自动去重。

```bash
python manage.py upgrade_v4 routes --mode all --from-report \
  "$REPORTS/batch-02/migrate.json" "$REPORTS/batch-03/migrate.json" \
  --output "$REPORTS/routes-02-03.json"
```

若每批已用 `--mode rt_and_data_label` 刷新表和标签，上例只用 `--mode space` 补刷空间。单独刷新表或标签可选 `rt` 或 `data_label`。无需逐个来源刷新空间。

回到 4.4，**每次将 `BATCH` 指向一个批次**，逐批运行 `verify`。它一次接受一份 `--from-migration` 报告，检查其中所有成功且未跳过的目标。大批量可调整 `--workers`（默认 4）和 `--window`（默认 300 秒）。`--skip-components`、`--skip-kafka`、`--skip-output` 可用于单项排查，正式验收时请做完整检查。

## 拨测任务怎么切换

拨测多了一步。系统会按业务和协议准备独立的数据源，还需要让运行中的任务改用新编号上报。

1. 在第 3 步清单里找到 `scene` 为 `uptimecheck` 的来源，从 `consumers` 里核对任务编号 `task_id`、业务和协议。共享来源可能关联多个业务。
2. 完成 4.1 和 4.2。用迁移报告里的 `target_data_ids` 确认新编号，`status --from-report` 会自动检查这些目标。**此时任务尚未切换，新编号可能还没有数据。**
3. 从本批迁移报告的内层 `results` 中核对 `task_ids`，只选本次确认要切换且正在运行的任务。下列命令使用**任务编号**。

```bash
python manage.py upgrade_v4 switch-uptime --task-ids '填写运行中的任务编号' \
  --deploy-running --output "$BATCH/uptime-switch.json"
```

检查 `deploy_requested` 和 `response`。前者为 `true` 表示已申请下发。确认节点管理中的部署任务执行成功、拨测任务恢复运行。若一直在启动或没有实例，先检查节点管理中的部署任务。只有确认部署失败并修好原因后，才对该任务重试。

> **谨慎重试。** `deploy-uptime` 可能启动已停用的任务。切换标志可能在下发失败前已经生效，请先核对实际状态。

```bash
python manage.py upgrade_v4 deploy-uptime --task-ids '填写需要重新下发的任务编号' \
  --output "$BATCH/uptime-retry.json"
```

任务正常运行后，等待一个上报周期。新编号缺少指标字段时，按下节同步。接着执行 4.3、4.4，用原迁移报告检查新编号。**保留旧共享来源**，单个业务完成后不要用旧编号执行 4.5。全部任务退出旧来源后再单独评估清理。

## 已有上报但找不到指标字段

新建拨测等指标组首次上报后，页面可能暂时找不到字段。需要确认上报时可以执行下面的只读检查，看对应编号的 `kafka.state` 是否为 `has_data`。这次跳过了查询，之后仍要完整验收。

```bash
python manage.py upgrade_v4 verify --from-inventory "$REPORTS/before.json" \
  --from-migration "$BATCH/migrate.json" --skip-output --output "$BATCH/input.json"
```

已有上报时，用本批迁移报告同步指标列表。

```bash
python manage.py upgrade_v4 sync-metrics --from-report "$BATCH/migrate.json" \
  --output "$BATCH/metrics.json"
```

查看对应的 `metric_count`。为 0 时请先检查采集和指标发现。同步到字段后，再刷新表和标签并复验。如果还没执行过 4.3，直接按 4.3 刷新一次即可。已经刷新过空间且关联没变时，仅补刷表和标签。

```bash
python manage.py upgrade_v4 routes --from-report "$BATCH/migrate.json" \
  --mode rt_and_data_label --output "$BATCH/routes-metrics.json"
```

## 出错后从哪里继续

先保留报告，找出失败的编号。**只重试失败的那一步**。重试写操作时保持原来的编号、目标 VM 和选项，给新报告另取文件名。若重新下发了迁移配置，后续 `--from-report` 和 `--from-migration` 都改用新报告。

| 现象或验收结果 | 先做什么 | 修复后从哪里继续 |
| --- | --- | --- |
| 存储持续 `Pending` | 查看 `status.problems`，确认是否有集群异常 | 只查 `storage-status` |
| 注册确实失败 | 查看 `results` 中的错误，修复权限或配置 | `prepare-storage --storage-cluster-ids` 后填失败的 Kafka 或 ES 编号 |
| `matched_count` 为 0 或全是 `skipped` | 对照原清单的编号、主场景和启停状态 | 重新选择范围，不要直接改用全量 |
| 配置部分失败 | 已成功项保留原报告，失败项单独成批 | 用原清单和失败的 `--data-ids` 重做 4.1 |
| `not_ready` 或组件 `Pending` | 查 4.2 的缺失项和错误信息，持续异常联系计算平台管理员 | 先重查 `status`，就绪后继续 |
| 路由刷新失败 | 核对迁移报告中成功项的表和空间 | 只重做 4.3 |
| `query_error` | 分别看 `kafka.error` 和 `outputs` 中的 `error`。前者查上报读取，后者查统一查询和表、空间是否已刷新 | 修好后重做 4.4，查询报错不能算没有数据 |
| `input_without_output` | 有近期上报，目标没有完整输出。等一个采集周期，核对路由和指标字段 | 重做 4.4，仍异常则停止扩大范围 |
| `output_lost` | 升级前有数据，新窗口缺少输出。核对上报周期和目标存储 | 暂停交接，请监控管理员排查后再验 |
| `no_records_observed` | 收到了进程消息，但消息里没有实际进程记录 | 确认进程采集对象和上报内容后再验 |
| `input_time_invalid` | 核对上报机器的时间和时区 | 恢复后等新样本再验 |
| `no_targets`、`inconclusive` | 检查是否有启用的目标表、是否拿错报告或缺少样本 | 补齐检查条件后再验 |
| 交接部分失败 | 核对 `finalize.json` 中的失败编号 | 仅对失败项重做 4.5，已改归属的也会继续清理 |
| 命令中断或报告不完整 | 恢复原范围及参数，不用残缺报告判断进度 | 迁移可按原范围重新下发。拨测部署先查实际任务状态 |

反复执行 `migrate` 会复用原来的配置身份，也会再次下发，组件可能重新进入等待状态。原本没有上报、只看到旧消息（`stale`）或时间无法判断（`unknown_time`）的对象，单独登记待复核，不据此停用。

需要协助时，提供步骤名、时间、受影响的编号、错误字段和最后一次正常出数时间。报告时间使用 UTC，北京时间需加 8 小时。环境修复另记操作时间、修改前后内容和恢复办法。不要公开原始报告、凭据或完整配置。

## 旧组件处理

仅针对最早期内置 MySQL、Redis、Apache、Nginx、Tomcat。先用以下只读命令核对 `etl_config` 和编号。新版采集插件和旧共享拨测都不在这份名单中。

```bash
python manage.py upgrade_v4 inventory --scene legacy-component \
  --output "$REPORTS/legacy-list.json"
```

只有在确认不再使用后，才执行下列独立操作。它会停用选中的来源并删除其旧 Transfer 配置，保留表和存储。不要按名称相似或最近无数据来选取对象。

```bash
python manage.py upgrade_v4 prepare legacy-component --data-ids '填写已核准的旧组件编号' \
  --output "$REPORTS/legacy-disable.json"
```

核对 `success: true` 和 `action: disabled_legacy_component`。这里的 `skipped` 表示无需创建新链路，停用动作已执行。

## 快速查看大报告

下面两段只读取已保存的文件，不会调用升级接口。选择需要查看的报告，整段复制到执行命令的终端即可。

**第 3 步的清单摘要**　列出各类数量、有近期上报的非共享自定义指标，以及暂时不能处理的来源。

```bash
python - "$REPORTS/before.json" <<'PY'
import json, sys
with open(sys.argv[1]) as f:
    report = json.load(f)
print("按状态统计", report["summary"]["states"])
inputs = {r["data_id"]: r.get("kafka", {}).get("state") for r in report["baseline"]["results"]}
for row in report["items"]:
    if row["state"] == "blocked":
        print("需处理", row["data_id"], row["scene"], *row["reasons"])
    if (row["state"] == "pending" and row["scene"] == "custom-metric"
            and not row["shared"] and inputs.get(row["data_id"]) == "has_data"):
        print("试切候选", row["data_id"], row["data_name"], "业务编号", [t["biz_id"] for t in row["tables"] if t["enabled"]])
PY
```

**第 4 步的验收摘要**　按编号列出上报、查询和验收结果。复查交接结果时，把 `verify.json` 改成 `after.json`。还需对照迁移清单，确认哪些来源没有进入验收。

```bash
python - "$BATCH/verify.json" <<'PY'
import json, sys
with open(sys.argv[1]) as f:
    report = json.load(f)
print("验收统计", report["summary"])
for row in report["results"]:
    print("编号", row["data_id"], "上报", row.get("kafka", {}).get("state", "未检查"),
          "查询", [t["state"] for t in row.get("outputs", [])], "结果", row["assessment"]["state"])
PY
```

## 如何进入执行环境

使用 Kubernetes 时，请在已授权的运维终端确认目标集群和命名空间。下面的中文均需替换为实际值。

```bash
kubectl --context '目标集群上下文' -n '监控所在命名空间' get pods
```

选择正在运行的监控 API Pod，进入其中的 API 容器。无法确定 Pod 或容器名时，请部署人员确认。

```bash
kubectl --context '目标集群上下文' -n '监控所在命名空间' exec -it \
  '监控API的Pod名' -c '监控API容器名' -- sh
```

进入后用 `ls manage.py` 确认工作目录，再回到[开始前的准备](#开始前的准备)。

## 备份报告和恢复终端

在执行容器里用 `echo "$REPORTS"` 查看本次目录。将整个目录复制到受控的持久位置，保留 `before.json` 和每一批的子目录。不要把报告放入代码仓库。

使用 Kubernetes 时，可在**有该环境访问权限的运维终端**执行以下示例，替换所有中文内容。目标用新的本地目录。容器中需要有 `tar`。

```bash
kubectl --context '目标集群上下文' -n '监控所在命名空间' cp -c '监控API容器名' \
  '监控API的Pod名:容器内报告目录绝对路径' '本地备份目录'
```

换终端后，若原目录仍在，重新设置以下两个变量。Pod 已重建时，先将备份目录复制回新容器，使用实际恢复路径。

```bash
REPORTS='填写容器内本次报告目录的绝对路径'
BATCH="$REPORTS/batch-01"
ls "$REPORTS" "$BATCH"
```

把 `batch-01` 换成要继续的批次。确认文件齐全并核对报告里的 `step`、`parameters` 和已完成项。不要重新生成 `before.json` 覆盖原始清单。

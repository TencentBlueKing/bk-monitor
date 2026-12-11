# 单租户原地升级：分步骤执行手册

本文配套 `python manage.py upgrade_v4`。命令每次只执行一个步骤，没有自动串跑、自动回滚或“执行全部步骤”的选项。适用于本模块覆盖的 3.9.x → V4 单租户链路升级，不搬迁历史样本。

## 1. 使用前提与参数约定

在已部署本模块的 Metadata Django 环境执行，使用该环境原有的数据库、GSE、BKBase 和 Redis 配置。准备好目标 VM、原 Kafka/ES、对应 API 权限和单租户默认业务；不需要为运行本命令重新初始化租户。

```bash
python manage.py upgrade_v4 --help
python manage.py upgrade_v4 prepare --help
mkdir -p ./upgrade-reports
```

示例中的 DataID `123/124`、存储集群 ID `1/2/3`、业务 `2`、BCS 集群和任务 ID 均应替换为本次实际对象。

- `prepare` 按 DataID、表、BCS 集群、任务或业务选择对象；`--all` 只指当前场景，不指全部场景或全部步骤。大批次建议保存明确 ID 清单，避免重跑 `--all` 时将后来新增的对象纳入范围。
- `prepare` **默认不查 status、不刷新路由、不清理 Transfer**。只有显式加 `--check-status` 才查询组件；只有显式加 `--route-refresh` 才刷新路由。
- `finalize` 默认检查 status；仅已另行验收的批次可显式加 `--skip-status-check` 跳过远端检查，组件未就绪的对象会失败并保留 Transfer，其余项继续。
- JSON 报告包含本次参数、时间（UTC）、逐项结果、路由目标。`--output` 建议每次使用新文件名；它保存记录，不根据历史结果跳过操作，也不证明数据已正常入库。
- 批次某项异常不会阻止其他项执行；报告落盘后命令返回非零退出码。不要因为收到非零退出码就认为整个批次没有执行。
- 没有匹配对象时 `matched_count=0`；停用对象可能被场景筛选排除或标记 skipped，不能将其当成迁移完成。
- 全部步骤均可单独调用。`prepare` 重跑会按已有身份重新 apply，可能再次进入 Pending；只是等待就绪时应重跑 `status`，不要反复执行 `prepare`。

> 建链会下发 Databus 并可能立即消费。保留 `created_from` 和 Transfer 配置不代表旧链路完全不受影响；复用同一消费组时，新旧消费者会分摊分区。消费交接窗口由操作人安排，`prepare` 不是 dry-run。

## 2. 步骤和默认副作用

| 步骤 | 行为 | status | 路由 |
|---|---|---|---|
| `check` | 第一步：基础配置、BKBase V4 及 unify-query 连通性 | 实际调用组件查询及 vector(1) 常量探测 | 不刷新 |
| `prepare-storage` | 第二步：注册使用中的 Kafka/ES，缺默认 VM 时选用 vm_default | 默认有限等待，可 `--skip-status` | 不刷新 |
| `storage-status` | 只读重查第二步的存储状态 | 默认有限等待，不重新注册 | 不刷新 |
| `inventory` | 第三步：全量或局部迁移前盘点 | 不查远端就绪，不建链 | 不刷新 |
| `register-kafka` | 选定 Kafka 注册到 GSE | 不额外检查 BKBase status | 不刷新 |
| `register-clusters` | 选定存储注册到 BKBase | 不轮询就绪；需要时另跑 check | 不刷新 |
| `prepare <scene>` | 当前场景建链/更新 | 默认不查，`--check-status` 可选 | 默认 none，可按参数刷新 |
| `status` | 读取选定 DataID 已登记组件状态 | 只查一次，不等待/重建 | 不刷新 |
| `routes` | 选定 RT、标签、空间刷新 | 不查 | `--mode` 显式指定 |
| `finalize` | 选定 DataID 改为 BKDATA 并清理 Transfer | 默认检查，`--skip-status-check` 可跳过远端检查 | 不刷新 |
| `switch-uptime` | 切换指定拨测任务独立 DataID 标志 | 强制检查本地 DataLink/VM 接入记录，不查远端 | 不刷新 |
| `deploy-uptime` | 请求部署指定拨测任务 | 返回接口响应，不等待部署完成 | 不刷新 |

以下每个代码块是独立步骤示例，不应直接拼接成一次性脚本。

## 3. 第一步：检查基础环境

```bash
python manage.py upgrade_v4 check --output ./upgrade-reports/01-check.json
```

检查升级依赖方法签名（需完整部署 DataSource 与 task 配套改动）、单租户模式、V4 开关、默认计算平台业务配置，并实际调用 BKBase V4 的 Kafka/VM/ES 查询接口，覆盖注册所需 namespace；另通过 unify-query 的 `vector(1)` 常量查询检查统一查询服务可达性，结果单列在 `unify_query_api`；超时、接口错误、响应错误状态或部分结果均使 check 失败并返回非零。常量查询不验证存储样本，报告保留 `sample_query_verified=false`，真实存储路由与样本由第四步 verify 验收。逐项输出成功或异常，失败返回非零；不注册任何资源。接口可查询不代表存储就绪，也不证明拥有写权限，写权限由第二步真实注册验证。

保留高级用法 `check --all` 或 `--storage-cluster-ids` / `--data-ids`，额外读取已有注册和来源；注册存在性不代替第二步就绪判定。

## 4. 第二步：准备存储集群

```bash
python manage.py upgrade_v4 prepare-storage --output ./upgrade-reports/02-storage.json
```

无需手工列集群：从全部 DataSource 的 Kafka 引用和 ESStorage 的 ES 引用去重选取，不按 created_from 或停用状态排除引用。Kafka 只在缺少有效 GSE streamToId 时先注册 GSE，然后将 Kafka/ES 注册到 BKBase 所需 namespace。VM 必须已由新环境初始化：若没有默认 VM，则将同租户、VM 类型、名称为 `vm_default` 的已有集群设为默认；已有默认 VM 时不覆盖，也不任意选择其他 VM。找不到默认 VM 和 `vm_default` 时明确失败，不创建或重新注册 VM。

对本批选中的 Kafka，若 `domain_name` 恰为 `bk-kafka`，自动修正为标准部署地址 `bk-kafka.blueking.svc.cluster.local`，保存后重新注册到 BKBase 所需 namespace；其他主机名不改。已标记注册成功的集群仍会重新 apply，因此地址修正后注册失败可原命令重跑恢复。默认 VM 和地址修正在逐项 `changes` 中记录。

同名注册可重复执行；只在缺少默认 VM 时补默认标记。一项失败继续其他集群，报告保留逐项结果；整体失败返回非零。可通过 `--storage-cluster-ids` 指定 Kafka/ES 局部重试，默认 VM 仍检查。

默认等待 60 秒，每 5 秒查询一次状态；参数可调：

```bash
python manage.py upgrade_v4 prepare-storage --wait-timeout 30 --poll-interval 5
```

超时仍 Pending 或缺失时，`status.problems` 列出集群 ID、名称、类型、namespace、状态和远端原因，提示检查后重跑 `storage-status`，返回非零。超时控制重查等待，不中断一次正在进行的 HTTP 请求；单次请求超时由已有 API 客户端控制。

大规模注册可 `--skip-status`，报告明确标记未验证就绪；之后单独查状态，不再次注册：

```bash
python manage.py upgrade_v4 prepare-storage --skip-status
python manage.py upgrade_v4 storage-status --wait-timeout 60 --poll-interval 5
```

`--wait-timeout 0` 表示只查一次。`storage-status` 是只读命令，可反复执行，不补默认 VM、不修地址、不重新注册。

只读盘点可在人工明确接受某个存储 Pending 时继续，但这不使该存储通过，也不授权开始依赖它的建链。本工具不自动跳过失败继续下一步骤。

低层 `register-kafka`、`register-clusters` 仍保留供单项排障，不要求普通执行者逐条调用。

## 5. 第三步：迁移前盘点

```bash
python manage.py upgrade_v4 inventory --output ./upgrade-reports/03-inventory.json
```

默认按 BKBase V4 新部署、存量尚未迁移的前提，只读遍历 DataSource，关联 RT、指标/事件组、容器集群及拨测任务。不因 `created_from=bkdata` 就跳过，也不把默认集群已注册当成数据链路已迁移。

每个 DataID 只输出一项，保留多场景和全部已发现使用方，标注共享来源。展示当前 ETL、业务、Kafka、表与现有存储、目标默认 VM/事件 ES。状态为 pending（待迁移）、skipped（停用/无启用表或使用方）、blocked（缺配置或不支持）、excluded（不在本次范围），并列出原因。日志按来源名/表名的明确 bklog 前缀识别，交由日志平台正常变更流程处理，本脚本暂时跳过；不单凭 bk_flat_batch ETL 判断日志。APM 普通 Trace 沿用已有清洗声明迁往原 ES，直接写 ES 的预计算来源排除；其他专用入口单独标注，不混同日志。自定义格式目标沿用既有配置，不推测清洗规则。

```bash
python manage.py upgrade_v4 inventory --scene plugin
python manage.py upgrade_v4 inventory --data-ids 123 124
```

两种筛选同时提供时取交集，但不截断选中 DataID 的其他表或使用方。来源不存在时列在 `missing_data_ids`；拨测未找到来源的任务列在 `tasks_without_source`。`success` 只表示盘点读取成功，不代表所有对象可迁移或已存在有效样本；必须阅读 summary 和各项原因。本步骤不发起注册、建链、采集部署或路由刷新，重复执行读取最新状态。

## 6. 第四步：按基线分批迁移与独立验收

第三步先保存可复用的基线，报告放在仓库外、容器重建后仍可找回的执行目录：

```bash
python manage.py upgrade_v4 inventory --capture-baseline --workers 4 \
  --output /path/outside-repo/before.json
```

默认依据 GSE 实际路由读取 Kafka 每个非空分区的末尾一条样本，并检查近 5 分钟 ES 样本；可用 `--window`、`--workers` 控制窗口/并发，`--skip-kafka`、`--skip-output` 单独跳过。Kafka 使用手动分区分配，不加入业务消费组、不保存或提交 offset；路由缺失、非空分区读取超时或消息解码失败均报告 error，不能当成 no_data。stale 仅说明抽到的业务时间较旧，不能证明来源已经停止。报告仅保存状态、时间和计数，不保存消息或文档正文。InfluxDB 记录 unavailable/has_data=null，不把无法查询当作无数据。按需加 `--data-ids`、`--biz-ids`、`--scene` 限定第三步范围。

每个代码块均独立执行，不自动串到后续步骤。以下 DataID 和业务数字均为合成示例，替换为实际基线对象：

```bash
python manage.py upgrade_v4 migrate --from-inventory /path/outside-repo/before.json \
  --scenes custom-metric --biz-ids 2 --output /path/outside-repo/metric-batch.json
```

默认使用默认 VM，不等待 Ready、不刷新路由、不清理 Transfer。不传筛选条件时必须显式加 `--all` 才按基线全部适用来源逐项执行；`--all` 与筛选条件互斥。旧组件不随全量迁移自动停用。默认 VM 应在第二步确认。全量配置迁移命令：

```bash
python manage.py upgrade_v4 migrate --all --from-inventory /path/outside-repo/before.json \
  --output /path/outside-repo/all-migration.json
```

给其他已登记 VM 分配部分来源时，显式选择对象并指定名称：

```bash
python manage.py upgrade_v4 migrate --from-inventory /path/outside-repo/before.json \
  --data-ids 123 124 --vm-cluster-name another_vm \
  --output /path/outside-repo/other-vm-batch.json
```

`--data-ids`、`--biz-ids`、`--scenes` 同时给出时取交集。业务筛选按来源关联表/使用方判断，选中共享 DataID 后保留其全部表；固定共享系统来源不应拆成某个业务的部分表。日志 excluded 与停用 skipped 明确跳过；不支持或缺配置的 blocked 明确失败，不用其他场景静默绕过。

旧标准事件缺少 `es_unique_field_list` 时，迁移仅补空列表，沿用旧 Transfer 的语义；已有配置原样保留。

默认每个 DataID 只执行一次。容器优先使用其集群关联；APM 指标走标准时序到 VM，Trace 复用页面生成的清洗声明并走独立日志型 DataLink 到原 ES，保留 Transfer 到显式收尾。APM 预计算来源不等同于应用 Trace：已在 APM pre_calculate_config 中登记且仅对应这些表的来源，由应用直接写 ES，不经过 Transfer，盘点标为 excluded/unchanged；其余非 Trace 来源仍明确阻塞，不能按名称猜测清洗规则。

选定批次可显式等待组件：

```bash
python manage.py upgrade_v4 migrate --from-inventory /path/outside-repo/before.json \
  --data-ids 123 --check-status --wait-timeout 60 --poll-interval 5 \
  --output /path/outside-repo/checked-batch.json
```

不等待时先让各批配置到位，可单独检查组件。尚未刷新查询路由时，可用 `verify --skip-output` 检查组件和 Kafka，但不能据此宣称样本验收通过。

```bash
python manage.py upgrade_v4 status --from-report /path/outside-repo/metric-batch.json
```

新建拨测等时序组在首批上报后可能尚无指标字段，统一查询会报告选表/字段路由错误。使用独立步骤同步指标发现结果，此步骤只同步元数据，下一步统一刷新路由：

```bash
python manage.py upgrade_v4 sync-metrics --from-report /path/outside-repo/metric-batch.json \
  --output /path/outside-repo/metric-metadata.json
```

也可使用 `--data-ids` 只同步部分来源，或显式 `--route-refresh rt` 合并本批 RT 刷新。默认不刷新空间、不等待 Ready、不切归属；重复执行更新同一指标记录。该步骤调用 BKBase 指标发现元数据接口，不作为样本验收；`metric_count=0` 不表示已有数据，仍需 verify。无启用时序组的来源跳过，未接 VM 或接口失败逐项报错。创建新 DataID 时可能已按当前版本归属 BKData，不能用归属判断是否已下发采集或通过验收。

平台共享来源没有显式 SpaceDataSource 关联时，迁移报告也会收集适用空间；空间仅在 `space/all` 模式按批次去重刷新，不逐个来源刷新。

在样本验收前刷新本批 RT/标签，再按需合并多个批次刷新空间。每个代码块是独立步骤：

```bash
python manage.py upgrade_v4 routes --from-report /path/outside-repo/metric-batch.json \
  --mode rt_and_data_label
```

合并多个批次后统一刷新空间：

```bash
python manage.py upgrade_v4 routes --from-report /path/outside-repo/metric-batch.json \
  /path/outside-repo/other-vm-batch.json --mode space
```

完成所需指标同步和路由刷新后，再独立验收：

```bash
python manage.py upgrade_v4 verify --from-inventory /path/outside-repo/before.json \
  --from-migration /path/outside-repo/metric-batch.json \
  --wait-timeout 60 --poll-interval 5 --workers 4 \
  --output /path/outside-repo/metric-verification.json
```

`verify` 不建链、不重新注册、不刷新路由。默认检查组件记录及状态、Kafka 尾部、目标 ES/VM 输出；支持 `--skip-components`、`--skip-kafka`、`--skip-output`。`--wait-timeout 0` 只查一次；超时后明确未就绪/查询失败对象。`--from-migration` 只取成功且未跳过对象，并使用迁移开始时间限定输出窗口；也可不传迁移报告，按第三步范围或局部筛选批量检查。

验收结果含义：

| 结果 | 含义 |
| --- | --- |
| has_output | 选定窗口内目标有样本，不等于全部字段/策略已验收 |
| no_data_before_and_after / no_input_before_and_after | 基线和当前均无数据/输入，空输出合理；不宣称真实写入已验证 |
| not_ready | 组件缺失或非 Ok |
| query_error | 查询失败；不能当成空结果 |
| input_without_output | Kafka 有近期输入但目标无输出，需排查 |
| output_lost | 基线有输出，当前无输出 |
| inconclusive | 基线未知或缺少检查，不能宣告数据验收通过 |
| no_records_observed | Kafka 收到进程消息，但抽样中的实际记录为空；不宣称已验证真实写入 |
| input_time_invalid | 样本业务时间超前超过一分钟，需核对上报时区或时钟，不能据此判定链路丢数 |

组件就绪后，Kafka 消费分配及存储出数仍可能需要时间；出现 input_without_output 时，先保留报告并只读复验，可增大 --wait-timeout，不要直接重复建链。

配置失败与组件未就绪分别记录。重复运行原迁移命令会复用来源及组件身份再次 apply；一项失败不阻断其余项。只等待组件时重跑 verify，路由失败只重跑 routes。进程被终止时，报告可能不完整；以原第三步范围重跑该批，而不是依赖残缺报告猜测已完成对象。

### 原散件入口 prepare

以下保留按场景直接调用的低层入口，适合精确排障；常规流程优先使用引用基线的 migrate/verify。


| scene | 局部范围 | 全部范围 | VM 参数 |
|---|---|---|---|
| `host` | 固定共享基础采集 DataID，不拆其中某张表 | 不需要 `--all` | 必须 |
| `system-process` | `--data-ids`（性能/端口内置 ID） | `--all` | 必须 |
| `system-event` | 固定共享系统事件 DataID | 不需要 `--all` | 不需要，沿用原 ES |
| `plugin` | `--data-ids` | `--all` | 必须 |
| `custom-metric` | `--data-ids`、`--biz-ids`，同时提供时取交集 | `--all` | 必须 |
| `custom-event` | `--data-ids`、`--biz-ids` | `--all` | 不需要 |
| `custom-format` | `--table-ids` | `--all` | 使用既有清洗配置中的目标 |
| `container` | `--bcs-cluster-ids`、`--biz-ids` | `--all` | 包含指标时必须 |
| `uptimecheck` | `--task-ids`、`--biz-ids` | `--all` | 必须 |
| `builtin-metric` | 显式 `--data-ids` 清单 | 不支持无清单全量 | 必须 |

系统场景可加 `--data-bk-biz-id` 指定计算平台业务。容器可用 `--kind metrics/events/both` 选择类型；仅事件不需要 VM。

```bash
python manage.py upgrade_v4 prepare plugin --data-ids 123 124 --vm-cluster-name vm_default \
  --output ./upgrade-reports/plugin-batch01.json
```

这是大规模执行的默认模式：不追加 status 和路由请求。另一个业务的事件批次可独立执行：

```bash
python manage.py upgrade_v4 prepare custom-event --biz-ids 2 \
  --output ./upgrade-reports/event-biz2.json
```

需要当前批次就绪状态和 RT/标签刷新时显式选择：

```bash
python manage.py upgrade_v4 prepare container --bcs-cluster-ids BCS-K8S-00001 \
  --kind metrics --vm-cluster-name vm_default --check-status --route-refresh rt_and_data_label \
  --output ./upgrade-reports/container-batch01.json
```

`--check-status` 只查询本批成功且未跳过的 DataID；Pending 返回非零，但已完成建链的 `results` 保留。路由是独立选项，即使部分对象失败，也只刷新成功对象的目标。如果路由异常，报告保留 `route_error`、已完成 `results` 和 `targets`，后续只执行 routes。

固定 schema 默认表、联邦拓扑等不支持按普通链路处理的对象沿用散件的范围限制；不要用其他 scene 绕过。自定义格式必须事先具备清洗配置，本命令不猜测规则。

## 7. 可选的独立状态检查与数据验收

可检查明确 ID，或读取一个/多个建链报告的成功对象：

```bash
python manage.py upgrade_v4 status --data-ids 123 124 --output ./upgrade-reports/status-batch01.json
```

```bash
python manage.py upgrade_v4 status --from-report ./upgrade-reports/plugin-batch01.json \
  --output ./upgrade-reports/status-batch01-retry.json
```

只有本次读取到的链路和组件非空、各组件 status 都为 Ok 时，`components_ok=true`。它只描述**已登记组件**，不证明组件清单完整、Kafka 消费连续、VM/ES 已入库或告警正常。规模较大时按 DataID 抽查/分批检查，不需要每次建链都调用。

对新数据进行查询、维度及告警验收后，再决定路由发布和旧链路收尾。DataID 共用多个表/使用方时必须整体核对；不要仅凭某个表完成就清理该 DataID 的 Transfer。

## 8. 路由刷新独立执行

| mode | 刷新内容 |
|---|---|
| `none` | 不刷新 |
| `rt` | 指定 RT 详情 |
| `data_label` | 指定 RT 关联的 data_label |
| `rt_and_data_label` | RT 及标签 |
| `space` | **仅指定/报告关联的空间**，不重复刷 RT/标签 |
| `all` | 指定 RT、标签及关联空间；不是全租户 |

多个建链报告可以合并，自动去重 RT 和空间；仅取成功且未跳过的对象。空结果不会触发底层全量刷新。

```bash
python manage.py upgrade_v4 routes --from-report ./upgrade-reports/plugin-batch01.json \
  --mode rt_and_data_label --output ./upgrade-reports/routes-batch01.json
```

完成多个批次后，仅统一刷 space：

```bash
python manage.py upgrade_v4 routes \
  --from-report ./upgrade-reports/plugin-batch01.json ./upgrade-reports/event-biz2.json \
  --mode space --output ./upgrade-reports/routes-spaces.json
```

也可以明确指定目标，不依赖结果文件：

```bash
python manage.py upgrade_v4 routes --table-ids plugin_name.__default__ --mode rt
python manage.py upgrade_v4 routes --spaces bkcc__2 bkcc__3 --mode space
```

空间参数使用实际 `type__id`。共享系统数据源或历史数据缺少空间关联时，需显式提供实际受影响空间；命令不会为此扫描全租户。插件的公共采集空间沿用散件已有发现逻辑。

`--no-publish` 透传原路由接口的 `is_publish=False`，不改变 BMW 模式下原接口的发布语义。不要将本次 `--output` 指向输入的 `--from-report` 文件；命令会拒绝覆盖输入。

## 8.1 废弃的最早期内置组件

以下五种精确 ETL 已确认废弃：`bk_component_mysql`、`bk_component_redis`、`bk_component_apache`、`bk_component_nginx`、`bk_component_tomcat`。盘点显示 `scene=legacy-component`、`state=retired`、当前 `enabled` 和目标 `disabled`；不会按 MySQL/Redis 等名字模糊匹配新版 plugin。

第四步整批 `migrate --all` 跳过这些来源。仅显式 `migrate --scenes legacy-component` 或以下独立步骤才执行停用，不创建 VM 链路：

```bash
python manage.py upgrade_v4 inventory --scene legacy-component \
  --output /path/outside-repo/legacy-inventory.json
python manage.py upgrade_v4 prepare legacy-component --all \
  --output /path/outside-repo/legacy-disable.json
```

支持 `--data-ids` 局部执行；显式传入非名单来源会报错。动作先保存 `is_enable=False`，再删除该来源 Transfer 配置；即使上次清理失败、标志已停用，重跑仍继续清理。保留结果表、历史存储、样本和来源归属，不刷新路由。报告用 `action=disabled_legacy_component` 记录实际动作，`skipped` 只表示不建 V4 链路。可选组件检查对此类对象不适用，不调用 BKBase 状态接口。

旧共享拨测、GSE 自定义字符串及其他暂无输入来源不属于这份停用名单，先保留供复核，不因无样本自动停用。

## 9. Transfer 显式收尾

没有 `--all`、不会自动读取成功报告决定收尾对象。必须明确传入已经完成交接与验收的 DataID。

```bash
python manage.py upgrade_v4 finalize --data-ids 123 124 \
  --output ./upgrade-reports/finalize-batch01.json
```

默认在收尾前检查组件完整性与就绪状态。检查与 `verify` 共用入口：除已存在组件全部 Ok 外，还要求 DataLink、DataId、ResultTable、Databus 和存储绑定存在，缺失时不收尾。已完成独立验收的大批次可以显式 `--skip-status-check` 跳过远端检查；内部仅允许盘点状态为 pending 的启用来源收尾；blocked、日志及其他排除场景、缺少本地 DataLink/DataId 登记的来源均拒绝。

```bash
python manage.py upgrade_v4 finalize --data-ids 123 124 --skip-status-check \
  --output ./upgrade-reports/finalize-batch01-skip-status.json
```

收尾逐 DataID 执行。一项失败会继续下一项；已经变成 BKDATA 但 Consul 清理失败时，重跑仍会执行清理，不会跳过。此步骤不刷新路由、不停止整个 Transfer 服务，也不删除 InfluxDB 历史数据。

收尾后还需再次验收新输入和输出，不能只看收尾前报告。记录 finalize 完成时间，待查询窗口完全落在收尾之后再执行 verify，例如持续上报场景使用 `--window 120`，至少经过两分钟再查；低频事件应按实际周期延长。统一查询可能存在采样回看；用于证明完全收尾后的指标写入时，查询窗口外再留出一分钟边界。若重跑 migrate 验证重入，继续使用新的迁移报告验收，同时回查归属仍为 BKData、Transfer 配置未恢复。

## 10. 拨测分别切换与部署

`prepare uptimecheck` 只准备独立链路，不修改任务标志或部署任务。验收后切换选定任务：

```bash
python manage.py upgrade_v4 switch-uptime --task-ids 11 12 \
  --output ./upgrade-reports/uptime-switch.json
```

可加 `--deploy-running`，仅请求部署当前仍为 running 的任务。下发失败后状态可能已变化，需对确定需要重新下发的任务显式重试：

```bash
python manage.py upgrade_v4 deploy-uptime --task-ids 11 \
  --output ./upgrade-reports/uptime-deploy-retry.json
```

下发后若新 RT 尚无指标字段，按第六节执行 `sync-metrics`、RT 路由刷新及 verify。指标同步读取发现元数据，不代表样本验收通过。

显式部署可能启动选定的停用任务，因此不要将全部停用任务纳入该清单。返回的是接口响应和请求结果，不是部署完成状态；需要另行检查实际任务运行。starting/PENDING 且实例列表为空时，应进一步检查节点管理订阅任务的错误和流水线状态；不能据此持续重复下发。现场曾出现 PolicyStepAdapter 缺少 plugin_name、任务无流水线的依赖错误，应先修复节点管理侧，再继续采集链路验收。旧共享拨测 DataID 只有在所有使用任务都退出后才可收尾，不能用单个业务完成作为清理依据。

## 11. 失败与重入速查

| 情况 | 下一次执行 |
|---|---|
| 前置集群未注册 | 按缺失项执行注册，再单独 check |
| 注册或建链中途失败 | 用原对象清单重跑该步，或仅传报告中的失败 ID；同名/已登记身份复用 |
| 建链成功，组件 Pending | 仅重跑 status；无需重新 apply |
| 建链成功，路由失败 | 用原 prepare 报告或明确 RT/空间重跑 routes |
| 大量批次 RT/标签已刷，space 未刷 | 合并多个报告，执行 routes --mode space |
| Transfer 清理部分失败 | 仅传失败 DataID 重跑 finalize，已切归属也会继续清理 |
| 拨测部署失败 | 显式 deploy-uptime 选定任务，不靠当前 running 状态自动筛选 |
| 命令被终止、报告不完整 | 不将残缺报告作为完成依据；用记录的原对象范围重新执行该步，再读最新状态 |

报告是结果记录，**不会隐式校验后执行其他步骤，也不会通过 hash、锁或历史完成标志决定跳过**。失败/重入可能重复请求远端 apply，但复用现有资源身份；不保证消费无间断，不自动撤销部分成功的远端操作。

只在确有表、指标、维度或字段语义变化时调整相关 Grafana/告警配置；单纯替换清洗或存储不要求批量修改配置。

## 12. 验证边界

按显式要求先完成配置交接的来源，仍需保留以下数据验收缺口；“缺少样本”不等于“尚未切换”。常规流程的默认步骤和状态检查不因此自动跳过。

当前升级模块 215 项测试通过；此前 438 项关联 metadata 回归是另一轮验证范围，不应相加或理解为最新完整回归。

隔离测试覆盖命令解析、可选状态检查、局部失败与重试、路由聚合、基础接口失败、存储重复注册、Pending 超时、场景筛选、未知基线和输出故障。测试使用从零构造的合成对象和外部接口替身，不替代真实环境验证。合入最新主干后，API 角色下使用独立命名的本地临时 MySQL 库，438 项 upgrade_v4 及受影响 metadata 测试通过（含 48 项真实 DB 集成用例），包含数据库筛选、注册重入、日志/事件链路、聚类、自定义格式和 ES/Doris 绑定回归。测试使用 --nomigrations 按模型建表并隔离无关的应用启动钩子；不代表完整数据库迁移或全仓测试通过。

| 场景 / 能力 | 已有真实验证证据 | 尚未完成 |
| --- | --- | --- |
| 前三步 | 查询接口、存储重复注册、Pending 非零退出、只读状态重查、基线保存 | 无法检查旧 InfluxDB 样本，只记录 unavailable |
| 自定义指标与事件 | 两类空间迁移与输出、整批重跑、Transfer 收尾及重复收尾；已收尾后重跑迁移未恢复旧配置 | 持续观察与其他来源覆盖 |
| APM Trace / Metric | 两类空间迁移；Ready 超时后独立 verify 通过；Transfer 收尾及重复执行成功 | 特殊尾采及预计算来源不按普通 Trace 自动处理 |
| 中断重入 | 远端 apply 后 / VM 映射前、归属保存后 / Transfer 清理前两处注入异常，均可原范围重跑恢复 | 其他失败位置仍需继续覆盖 |
| 主机指标 | 完成收尾，旧配置不存在，收尾后新窗口有输出 | 更长周期稳定性观察 |
| 系统事件 | 组件就绪；当前验证窗口与基线均无事件 | 已按显式要求先完成配置交接，但缺少真实新事件样本，不能把交接当作完整数据验收 |
| 平台内置指标及自监控 | 活跃来源完成收尾，公共表按精确 RT 跨业务查询，收尾后新窗口有输出；进程事件来源也已验收 | 无输入或陈旧样本来源单列保留；进程事件不替代进程性能/端口验收 |
| 系统进程 | 组件 Ok | Kafka 有近期消息，但实际进程记录为空、目标无输出，真实写入验收未完成 |
| 容器指标 / 事件 | 三来源完成收尾，旧配置不存在；收尾后新窗口 Kafka 有输入、VM/ES 有输出 | 另一集群存在非预期格式输入及无指标字段来源，未验收；先前环境的 OOM/扩容记录不代表当前环境状态 |
| 拨测 | HTTP/TCP/UDP/ICMP 按业务准备独立来源；分步切换与部署流水线成功，指标元数据同步后，四种协议 Kafka 与统一查询均有实时数据 | 旧共享来源按存量清单保留，不随单业务完成自动清理 |
| 插件 | 多表转换、选项保留与重入有真实 DB 测试；现场存量配置和重跑复用身份 | 专项插件安装因节点管理业务集定位失败受阻；存量来源缺新样本，均不能宣称真实写入通过 |
| 批量路由 | 合并测试批次，定向刷新 RT/标签及去重后的相关空间 | 平台来源适用空间已纳入迁移报告，仍需显式执行 space/all 刷新 |

组件 Ok 只证明控制面状态，不能代替写入及查询检查。VM/ES 查询失败应保留 query_error；旧基线为空也不能把当前 unavailable/unsupported 当作验收成功。

如出现存储 OOM、组件持续崩溃、网络或 Databus 执行故障，应停止扩大该链路迁移范围和 Transfer 收尾，单独记录环境问题及已执行操作。恢复后先只读 verify，确认新数据连续输出，再继续收尾；无需因环境查询失败重做已成功配置。环境修复操作记录与通用手册分开保存，真实标识和原始报告不得进入代码仓库。

### 评审修复后的执行边界

所有升级写入口只允许单租户；storage-status 与其底层存储检查函数同样限定单租户。prepare/routes 未匹配到对象返回失败，不作为成功批次。status --from-report 使用实际 target_data_ids，适用于拨测拆分后的目标。拨测 switch-uptime 在切任务前要求目标 DataLink 和 AccessVMRecord 均存在。

插件 verify --from-migration 仅检查迁移报告目标表；未提供迁移报告时只检查已接 VM 的插件表，保留的旧分表不计入新链路验收。APM Trace 使用原 ES，不依赖默认 VM；共享 Trace 来源同样适用，升级保留已有链路 JSON 配置字段。

集成用例位于 `metadata/tests/service/upgrade_v4/test_db_integration.py`：直接创建 Django 模型记录，真实执行注册、组件组装、元数据回填和重试；只隔离 BKBase/Consul 等外部 I/O，不替换 ORM、迁移函数或 DataLink 组装方法。覆盖单租户写保护、收尾范围与默认状态检查、显式全量范围、旧组件独立停用、插件准备中断/重复执行、空间保留、APM ES/共享配置、拨测切换前置链路、真实目标表验收、空对象/时间窗边界和 Topic 缺失。

### 统一查询入口与临时环境配置

指标、事件及 Trace 样本均通过 unify-query 查询，不直调 BKBase QueryEngine 或 ES 客户端；BKBase 用于组件/集群注册、状态查询和显式指标发现元数据同步。指标按目标逻辑 RT 查询并在存储端 count 聚合，只取有无样本，避免大表返回全部维度，事件按精确 RT 查询（无点 RT 使用路由标准后缀 `.__default__`，避免共享 data_label 混入其他来源），始终绑定所属业务/非业务空间；公共表仅在单租户模式下使用统一查询的全局空间入口，仍以精确 RT 限定范围，避免把业务 0 或其他业务的数据过滤掉。0 值算有效指标点，null 补点不算；统一查询报错、响应 status 携带错误码或返回部分结果按 query_error 处理。

样本验收前先让查询路由生效：migrate 默认不刷新时，可先用 verify --skip-output 检查组件和 Kafka，再运行 routes --from-report <迁移报告> --mode rt_and_data_label。新增插件 default 表或空间关联还需统一刷新相关 space，可在整批完成后执行一次 --mode all。未刷新路由时的查询失败不能据此断言存储没有写入。

BKBase V4 的 query_sync 地址由运行中的 unify-query 配置决定。例如网关只发布 V4 路径时，将 ConfigMap 中 runcfg 的 bk_data.uri_path 从 api/bk-base/prod/v3/queryengine 改为 api/bk-base/prod/v4，再滚动重启对应 unify-query Deployment；服务会追加 query_sync/。只改该字段，记录原值用于回退。临时 ConfigMap 修改不等于更新 Helm 发布配置，后续发布应同步保留；包含凭据的完整配置不得进入仓库。

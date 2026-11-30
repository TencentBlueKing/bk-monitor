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
- `finalize` 默认不查 status。需要先检查再收尾时加 `--check-status`，组件未就绪的对象会失败并保留 Transfer，其余项继续。
- JSON 报告包含本次参数、时间（UTC）、逐项结果、路由目标。`--output` 建议每次使用新文件名；它保存记录，不根据历史结果跳过操作，也不证明数据已正常入库。
- 批次某项异常不会阻止其他项执行；报告落盘后命令返回非零退出码。不要因为收到非零退出码就认为整个批次没有执行。
- 没有匹配对象时 `matched_count=0`；停用对象可能被场景筛选排除或标记 skipped，不能将其当成迁移完成。
- 全部步骤均可单独调用。`prepare` 重跑会按已有身份重新 apply，可能再次进入 Pending；只是等待就绪时应重跑 `status`，不要反复执行 `prepare`。

> 建链会下发 Databus 并可能立即消费。保留 `created_from` 和 Transfer 配置不代表旧链路完全不受影响；复用同一消费组时，新旧消费者会分摊分区。消费交接窗口由操作人安排，`prepare` 不是 dry-run。

## 2. 步骤和默认副作用

| 步骤 | 行为 | status | 路由 |
|---|---|---|---|
| `check` | 只读检查配置；指定范围后检查注册和来源 | 此步骤本身是显式检查，不隐式注册 | 不刷新 |
| `register-kafka` | 选定 Kafka 注册到 GSE | 不额外检查 BKBase status | 不刷新 |
| `register-clusters` | 选定存储注册到 BKBase | 不轮询就绪；需要时另跑 check | 不刷新 |
| `prepare <scene>` | 当前场景建链/更新 | 默认不查，`--check-status` 可选 | 默认 none，可按参数刷新 |
| `status` | 读取选定 DataID 已登记组件状态 | 只查一次，不等待/重建 | 不刷新 |
| `routes` | 选定 RT、标签、空间刷新 | 不查 | `--mode` 显式指定 |
| `finalize` | 选定 DataID 改为 BKDATA 并清理 Transfer | 默认不查，`--check-status` 可选 | 不刷新 |
| `switch-uptime` | 切换指定拨测任务独立 DataID 标志 | 不查组件 | 不刷新 |
| `deploy-uptime` | 请求部署指定拨测任务 | 返回接口响应，不等待部署完成 | 不刷新 |

以下每个代码块是独立步骤示例，不应直接拼接成一次性脚本。

## 3. 配置与注册检查

只查基础开关：

```bash
python manage.py upgrade_v4 check --output ./upgrade-reports/check-settings.json
```

检查选定集群和来源：

```bash
python manage.py upgrade_v4 check --storage-cluster-ids 1 2 3 --data-ids 123 124 \
  --output ./upgrade-reports/check-batch01.json
```

`check --all` 显式检查全部支持的集群与数据源，规模较大时优先按 ID 分批。基础单租户/V4 开关不符合、指定对象缺失、集群有 namespace 未注册时返回非零。集群注册检查确认资源存在，保留其远端 status，不替代物理存储健康和写入验收。

## 4. 按需补集群注册

Kafka 注册到 BKBase 前必须有有效 `gse_stream_to_id`。原 Kafka 已正确登记到 GSE 时，无需重复执行 GSE 注册。

```bash
python manage.py upgrade_v4 register-kafka --storage-cluster-ids 1 \
  --output ./upgrade-reports/register-gse.json
```

Kafka 同时登记到两个 namespace：

```bash
python manage.py upgrade_v4 register-clusters --storage-cluster-ids 1 --namespaces bkmonitor bklog \
  --output ./upgrade-reports/register-kafka-bkbase.json
```

其他存储按实际类型登记，默认沿用原注册函数的 namespace 映射：

```bash
python manage.py upgrade_v4 register-clusters --storage-cluster-ids 2 3 \
  --output ./upgrade-reports/register-storage.json
```

注册按集群独立记录，失败后可只传失败 ID 重跑；重复注册使用同名资源，不自动选择或修改默认存储集群。

## 5. 分场景建链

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

## 6. 可选的独立状态检查与数据验收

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

## 7. 路由刷新独立执行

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

## 8. Transfer 显式收尾

没有 `--all`、不会自动读取成功报告决定收尾对象。必须明确传入已经完成交接与验收的 DataID。

```bash
python manage.py upgrade_v4 finalize --data-ids 123 124 \
  --output ./upgrade-reports/finalize-batch01.json
```

需要收尾前再次查已登记组件就绪状态时加 `--check-status`。默认关闭，方便大批次复用之前的人工验收结果。

```bash
python manage.py upgrade_v4 finalize --data-ids 123 124 --check-status \
  --output ./upgrade-reports/finalize-batch01-checked.json
```

收尾逐 DataID 执行。一项失败会继续下一项；已经变成 BKDATA 但 Consul 清理失败时，重跑仍会执行清理，不会跳过。此步骤不刷新路由、不停止整个 Transfer 服务，也不删除 InfluxDB 历史数据。

## 9. 拨测分别切换与部署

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

显式部署可能启动选定的停用任务，因此不要将全部停用任务纳入该清单。返回的是接口响应和请求结果，不是部署完成状态；需要另行检查实际任务运行。旧共享拨测 DataID 只有在所有使用任务都退出后才可收尾，不能用单个业务完成作为清理依据。

## 10. 失败与重入速查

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

## 11. 验证边界

命令解析、可选状态检查、默认无后续动作、局部失败报告、独立重试和路由聚合由隔离测试覆盖。测试使用 mock 外部接口，不代表目标环境 BKBase/GSE/Kafka/VM/ES 的真实执行结果；本手册没有执行任何线上迁移。

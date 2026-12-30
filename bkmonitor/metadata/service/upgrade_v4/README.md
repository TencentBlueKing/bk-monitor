# 单租户 V4 升级工具

**运维人员和业务验收人员请先看[升级操作手册](RUNBOOK.md)。** 按手册使用 `python manage.py upgrade_v4` 即可，无需调用下面的 Python 函数。

本文供开发和排障使用。工具面向 3.9.x 单租户原地升级，逐步替换 Transfer，指标切到 VM，事件和普通 APM Trace 沿用原 ES。不搬迁历史样本，不创建旧查询别名，不改写 Grafana 或策略。

## 命令与报告

常规升级按 `preflight` → `apply` → `results` 执行，三个命令使用同一个报告目录。常规步骤会在 JSON 旁生成同名 Markdown 报告，解压后按 preflight.md、migrate.md 和 verify.md 的顺序阅读。

| 命令 | 行为和报告 |
| --- | --- |
| `preflight` | 检查基础环境，注册 Kafka 和 ES，缺默认 VM 时先选用已有 vm_default，仍缺失则执行 sync_cluster_config 并重新检查，列出其他已就绪 VM。写入 `preflight.json`，首次通过后保存基线到 `inventory.json`。会修改存储配置，纯检查使用 `check` |
| `apply` | `--all` 或按场景、业务、DataID 选择，重读实时配置，排除项不参与迁移，范围内有阻塞项时整批停止。批量迁移、按原 DataID 迁移拨测、同步指标、按批去重刷新路由，写入 `migrate.json`。使用 `--preview` 仅写 `preview.json` |
| `results` | 根据实际目标编号和表批量检查组件、输入和输出，写入 `verify.json`。仅显式 `--finalize` 且整批成功时交接有输出的原地迁移来源，不重复逐个查询组件 |

`apply` 只给指标分配 VM。按 `--vm-for-data-id`、`--vm-for-biz`、`--vm-for-scene`、`--vm-cluster-name`、环境默认 VM 的顺序选取。重试需保留相同的范围和分配参数。每次实际迁移会更新本目录的 `migrate.json`，每次验收会更新 `verify.json`。大批次可通过 `--route-refresh` 分开刷新表与空间。前置检查和结果检查支持 `--wait-timeout`、`--poll-interval`、`--workers` 及 `--window`。

### 独立排障命令

以下入口仍可单独执行。

| 入口 | 选择范围与默认行为 |
| --- | --- |
| `check` | 检查运行依赖、基本配置、BKBase V4 和 unify-query。可用 `--all` 或指定 `--storage-cluster-ids`、`--data-ids` 追加注册与来源检查 |
| `prepare-storage`、`storage-status` | 所有被引用的 Kafka/ES 和默认 VM。前者可写入配置，后者只读。单次 HTTP 请求的超时仍由 API 客户端控制 |
| `register-kafka`、`register-clusters` | 单独排障用。前者向 GSE 注册 Kafka，后者向 BKBase 注册集群。都要求 `--storage-cluster-ids`，后者可指定 `--namespaces` |
| `inventory` | `--scene` 按主场景筛选，可与 `--data-ids`、`--biz-ids` 组合。基线采集可用 `--skip-kafka`、`--skip-output`、`--window`、`--workers` |
| `migrate` | 要求 `--from-inventory` 和 `--output`。明确指定筛选条件或 `--all`，执行时重读来源。按需选择 VM，支持 `--check-status` 和 `--route-refresh` |
| `prepare` | 不经基线直接处理一个场景，适合定向排障。与 `migrate` 一样，默认不查状态、不刷新路由。`--check-status` 只查一次 |
| `status`、`sync-metrics`、`routes` | `--from-report` 可读多份 `prepare` 或 `migrate` 报告，仅取成功且未跳过项。前两者按 `target_data_ids` 或原编号选取，后者按表和空间去重 |
| `verify` | 要求 `--from-inventory`。可按范围检查，也可以加一份 `--from-migration` 限定成功目标和查询起点，仅接受 `migrate` 报告 |
| `finalize` | 只接受显式 `--data-ids`，默认查组件状态，不刷新路由。仅在已独立核验时考虑 `--skip-status-check`，本地检查仍生效 |

### 直接使用 prepare

`prepare <scene>` 的 `--all` 仅作用于当前场景，不能和范围参数混用。以下 VM 参数指 `--vm-cluster-name`。普通 APM Trace 使用 `migrate --scenes apm`。

| 场景 | 可选范围 | 需要 VM 参数 |
| --- | --- | --- |
| `host`、`system-event` | 固定共享 DataID，无需范围参数 | 仅主机指标需要 |
| `system-process`、`plugin` | `--data-ids` 或 `--all` | 是 |
| `custom-metric`、`custom-event` | `--data-ids`、`--biz-ids` 或 `--all` | 仅指标需要 |
| `custom-format` | `--table-ids` 或 `--all` | 否，沿用清洗配置 |
| `container` | `--bcs-cluster-ids`、`--biz-ids` 或 `--all`，可指定 `--kind metrics/events/both` | 包含指标时需要 |
| `uptimecheck` | `--task-ids`、`--biz-ids` 或 `--all`，按当前 DataID 原地建链。选中共享来源会作用于使用它的全部任务，不创建独立来源或重下发 | 是 |
| `builtin-metric` | 只接受明确的 `--data-ids` | 是 |
| `legacy-component` | `--data-ids` 或 `--all`，执行停用并清理旧配置 | 否 |

系统内置场景可用 `--data-bk-biz-id` 指定计算平台业务。空对象、错误范围或无适用目标的路由刷新会报错。刷新失败时优先重试 `routes`，可以显式指定 `--table-ids` 或 `--spaces`（格式为 `type__id`）。`--no-publish` 透传 `is_publish=False`，BMW 模式仍遵循原发布逻辑。

## 调用约定

在 Metadata Django 环境中导入 `metadata.service.upgrade_v4`。

- 批量场景的 ID 参数 `None` 表示该场景范围内全部对象，`[]` 表示不执行；传列表表示局部执行。平台内置指标、集群注册、Transfer 收尾和拨测部署要求显式列表。
- `migrate_*` 申请/更新 V4 组件，复用已保存身份，失败后可以用原参数重跑。不以本地已有记录作为远端申请成功的证明。
- 不修改旧 DataID 的 Kafka/Topic，不重置采集订阅，不启用停用数据源/结果表。批量迁移按原 DataID 建链，HTTP、TCP、UDP 复用共享拨测清洗配置，ICMP 使用标准时序。启用独立接入时，新建或重新下发任务使用业务和协议对应的独立 DataID。
- 建链不会主动改变原数据源 `created_from`，也不会清理 Transfer；`finalize_transfer()` 是独立函数，必须由调用者在核查与消费交接后显式调用。已经是 BKDATA 的来源不会被改回 BKGSE。
- 建链会下发 Databus，**并非无副作用的 dry-run**。沿用 Transfer 消费组时会与运行中的 Transfer 分摊消费，消费交接必须由调用者安排。此模块不实现双写、停流或自动回滚。
- 批量返回 `results`（每项成功/失败/跳过）和 `routes`。一项失败继续处理其他项，失败项可能已有部分本地或远端变更；重跑原参数恢复。`success=True` 表示函数执行成功，不等于入库或连续性验收通过。
- 停用对象返回跳过或不纳入自动选择，不应将其纳入 `finalize_transfer` 清单。
- `bk_tenant_id` 默认 `system`，模块只用于单租户；系统内置和拨测入口固定使用 `system`。

## 前置检查与注册（各自独立）

| 函数 | 行为 |
|---|---|
| `check_bkbase_api()` | 实际调用 Kafka/VM/ES 所需 namespace 查询接口，逐项报告失败 |
| `check_unify_query_api()` | 通过 vector(1) 检查统一查询服务，失败影响第一步结果；不验证样本 |
| `prepare_storage()` | 自动发现引用的 Kafka/ES 并注册；缺默认 VM 时选用已有 vm_default；修正 bk-kafka 短地址后重注册；可选有限等待或只读重查 |
| `inventory()` | 按来源合并使用方的迁移前盘点；支持场景/DataID，明确日志跳过 |
| `check_settings()` | 只读返回单租户、V4 开关和默认计算平台业务 |
| `check_cluster_registration(cluster_ids=None)` | 从 BKBase 查询选中集群实际注册状态；Kafka 检查 `bkmonitor`、`bklog`，同 kind/namespace 只查询一次；不会读取或返回集群凭据 |
| `check_data_sources(data_ids=None)` | 只读列出 ETL、启用状态、归属、Kafka 和 Topic；缺失 KafkaTopicInfo 时返回 `topic_config_missing=True` |
| `register_kafka_to_gse(cluster_ids)` | 显式注册选定 Kafka 到 GSE；不串联 BKBase 注册 |
| `register_clusters(cluster_ids, namespaces=None)` | 将选定集群重复 apply 到 BKBase；不改变默认集群；可选择 namespace，空列表不执行 |
| `check_data_link(data_id)` | 查询已登记 DataId 和该 DataID 下各链路组件的远端状态；不等待、不做数据验收或收尾 |

Kafka 必须先有有效 GSE streamToId，再向 BKBase 注册。VM/ES 也需事先部署并登记到监控元数据；此模块不创建物理存储集群，不代替存储连通性/容量检查。注册函数保留已有 `ClusterConfig` 行为和字段语义。

```python
from metadata.service import upgrade_v4 as upgrade

upgrade.check_settings()
upgrade.check_cluster_registration(cluster_ids=[1, 2])
# 下列均为独立操作，不要求连续调用；ID 替换为目标环境实际清单。
upgrade.register_kafka_to_gse(cluster_ids=[1])
upgrade.register_clusters(cluster_ids=[1], namespaces=["bkmonitor", "bklog"])
```

## 各场景入口

| 函数 | 范围与参数 |
|---|---|
| `migrate_host_metrics(vm_cluster_name=...)` | settings 指定的共享基础采集 DataID；保持 `system.*` 及单租户 VMRT 映射 |
| `migrate_system_processes(data_ids=None, vm_cluster_name=...)` | 全部或选定的性能/端口系统 DataID，保持原系统表 |
| `migrate_system_events()` | settings 指定的系统事件 DataID，使用原 ES 集群和表 |
| `migrate_plugins(data_ids=None, vm_cluster_name=...)` | `bk_exporter` / `bk_standard` 普通插件；支持默认表和旧多表字段准备；复用原命令字段整理，不执行其兼容别名、路由和清理流程 |
| `prepare_plugin(data_id, vm_cluster_name=...)` | 仅准备默认表/TimeSeriesGroup/指标维度，返回准备上下文；不申请 Databus |
| `sync_metric_metadata(data_ids, ...)` | 同步已接 VM 时序组的指标发现元数据，默认不刷新路由。指标数量不代表样本验收结果 |
| `migrate_metric(data_id, vm_cluster_name=...)` | 单个标准时序/插件 DataID 接入；不刷新路由，供调用者组合 |
| `migrate_custom_metrics(data_ids=None, bk_biz_ids=None, vm_cluster_name=...)` | 选中 TimeSeriesGroup 的标准时序接入；也可用于业务进程指标组；不支持的 ETL 逐项报错 |
| `migrate_builtin_metrics(data_ids, vm_cluster_name=...)` | 按明确的环境 DataID 清单接入平台自监控/统计指标 |
| `migrate_custom_formats(table_ids=None)` | 使用已配置的 `custom_format_v4_data_link`，只开启原有选项并应用；不推测清洗规则或目标存储 |
| `migrate_event(data_id)` | 单个标准事件组接入，不刷新路由，保留原存储 |
| `migrate_custom_events(data_ids=None, bk_biz_ids=None)` | 选中 EventGroup 接入，包含符合标准事件 ETL 的事件插件 |
| `migrate_containers(cluster_ids=None, bk_biz_ids=None, vm_cluster_name=..., metrics=True, events=True)` | 非删除集群的 K8s/Custom Metric 和 K8s/Custom Event；按 DataID 去重，可仅执行指标或事件 |
| `migrate_uptimechecks(task_ids=None, bk_biz_ids=None, vm_cluster_name=...)` | 仅供计划显式切换时按业务/协议去重准备独立数据链路，不修改任务标志或部署任务 |
| `switch_uptimecheck_tasks(task_ids, deploy=False)` | 验收后切换指定任务的独立 DataID 标志；`deploy=True` 仅请求重下发当前运行中的任务，返回 `deploy_requested` 和原始接口响应 |
| `deploy_uptimecheck_tasks(task_ids)` | 显式部署指定任务（可能启动停用任务），供选定对象下发或失败重试；不自动枚举其他任务 |
| `finalize_transfer(data_ids)` | 调用者确认后切为 BKDATA 并删 Transfer 配置；清理失败可重入，已为 BKDATA 时仍重试清理 |

主机、系统进程、系统事件可通过 `data_bk_biz_id` 指定计算平台业务，默认沿用配置。指标入口要求显式 `vm_cluster_name`，不隐式重选默认 VM。

插件准备对不支持的固定 schema 默认表等情况报错，不自动改写旧表结构。普通时序多结果表应先使用对应准备入口，不能用多个同组 Databus 各自写单表。本模块不删除旧表，不提供联邦拓扑升级编排；联邦资源需要按现有专用入口处理，不能将其当作普通采集链路强制重建。

`prepare uptimecheck` 与 `apply`、`migrate` 均使用当前来源。仅在计划使用 `switch-uptime` 主动切换时，才单独调用 Python 函数 `migrate_uptimechecks()` 准备独立链路。该函数通过既有 DataID 申请接口创建缺失来源，结果表和组使用无异步建链/路由的准备路径。`switch_uptimecheck_tasks` 不确认远端入库成功；先核查链路与目标任务，再选择下发。下发异常时可使用 `deploy_uptimecheck_tasks` 显式重试，不能仅用当前任务状态推断之前是否已经下发。

## 废弃内置组件

`disable_legacy_components(data_ids=None)` 仅停用五种旧 ETL 来源并清理对应 Transfer 配置，保留结果表和存储。精确名单为 `bk_component_mysql`、`bk_component_redis`、`bk_component_apache`、`bk_component_nginx`、`bk_component_tomcat`。第四步 `migrate --all` 跳过这份名单。仅显式 `--scenes legacy-component` 处理。独立命令为 `prepare legacy-component --all` 或 `--data-ids`。已停用来源仍可重试清理；新版 plugin 和其他无输入来源不在名单中。

## 路由刷新

批量入口接受 `route_refresh` 和 `is_publish`，每个批次在末尾合并成功对象的 RT/space；单 DataID 的 `migrate_metric`、`migrate_event` 和 `prepare_plugin` 不刷新。

| `route_refresh` | 行为 |
|---|---|
| `none` | 不刷新，返回待刷新的 RT/空间，供多批合并 |
| `rt` | 仅指定 RT 详情 |
| `data_label` | 仅指定 RT 对应的标签路由 |
| `rt_and_data_label`（默认） | 指定 RT 详情和标签，不刷新 space |
| `space` | 只刷新本批关联空间，适合跨批合并后补刷 |
| `all` | RT/标签和本批关联空间；每个空间去重后只刷新一次，不表示全租户 |

`is_publish=True` 默认传给原路由接口。BMW 开关开启时仍遵循既有接口行为；这里不改写 worker 的发布语义。空 RT 列表不会传给底层“空列表即全量”的接口。RT 刷新不附带整个租户的预计算规则。

```python
from metadata.service import upgrade_v4 as upgrade

# 场景局部执行，只发布 RT 与标签。
report = upgrade.migrate_plugins(data_ids=[123], vm_cluster_name="vm_default")

# 同场景整体执行，暂不刷路由。注意 None 与 [] 的区别。
report = upgrade.migrate_custom_events(data_ids=None, bk_biz_ids=[2], route_refresh="none")

# 可跨批累计成功记录，由调用者在选定时点发布；空间在此统一去重。
successes = [item for item in report["results"] if item["success"] and not item.get("skipped")]
upgrade.refresh_routes(
    table_ids=[table for item in successes for table in item["table_ids"]],
    spaces=[space for item in successes for space in item["spaces"]],
    mode="all",
)

# 若已逐批发布 RT/标签，只补空间即可，不再次刷 RT。
upgrade.refresh_routes(spaces=[("bkcc", "2")], mode="all")
```

以上片段展示独立函数用法，不是建议直接串跑的整体升级脚本。`finalize_transfer` 强制校验启用状态、适用场景和本地 V4 登记；CLI 默认还检查远端组件，只有显式 `--skip-status-check` 才跳过。函数不自动等待就绪或校验样本，需核对同 DataID 的全部目标；不能只迁完其中一个使用方便删除整条 Transfer 配置。路由刷新异常向调用者抛出，不代表之前的组件申请未执行；可单独重试 `refresh_routes`。

## 验证边界

- `inventory` 以 DataID 为单位，按 `primary_scene` 筛选，不依据 `created_from` 判断迁移进度。排除 FTA 告警、GSE 内置事件、明确的 bklog 命名和 APM 预计算直写 ES 来源。旧标准事件缺少 `es_unique_field_list` 时补空列表，保留已有选项。
- Kafka 按 GSE 实际路由手动分配分区，抽取每个非空分区末条消息，不加入业务消费组、不提交 offset。最近 180 秒内的业务时间视为近期，时间超前超过 60 秒报错。`--window` 调整输出查询窗口，不改变 Kafka 判定范围。
- `status`、`verify` 和默认 `finalize` 共用组件检查。要求 DataLink、DataId、ResultTable、Databus 及存储绑定存在且已登记组件全部 Ok。收尾还要求当前盘点为 `pending`、来源启用、本地 DataLink 和 DataIdConfig 存在。归属已保存而 Consul 清理失败时，可再次执行清理。
- 插件按迁移报告目标表验收，未传报告时仅检查已接 VM 的表。普通和共享 APM Trace 复用原 ES，保留既有 JSON 配置。拨测切换前检查本地 DataLink 和 AccessVMRecord。
- 样本通过 unify-query 按目标表和对应空间查询。公共表用单租户全局空间，事件使用标准化表名，指标聚合后只检查样本存在性，零值有效，null 补点无效。响应错误或部分结果按查询失败处理。常量探测通过后实际查询仍报错时，检查运行中的 unify-query 到 BKBase 的 `query_sync` 路径和网关版本。临时配置变更需另行记录和纳入发布配置。

定向测试位于 `metadata/tests/service/upgrade_v4/`。命令测试覆盖选取范围、部分失败、独立重试和报告引用。真实数据库集成用例 `test_db_integration.py` 使用合成模型记录，覆盖单租户保护、组件组装、插件重入和收尾检查，隔离外部 I/O。现场仍需独立验证上报、查询和采集部署。

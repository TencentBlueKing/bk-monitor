# 监控 API 网关与 MCP Server 同步

`definition.yaml` 维护 `bk-monitor` 网关、发布环境和 MCP Server；`resources/` 维护工具对应的 OpenAPI 资源。
部署使用现有的 `python manage.py sync_apigw`：合并资源、同步网关与环境、同步资源与文档、发布资源版本，随后执行
`sync_apigw_stage_mcp_servers`，最后同步应用授权与网关公钥。发布或 MCP 同步失败会使命令失败。

配置采用 `spec_version: 2`，每次只声明 `APIGW_STAGE` 对应的 `prod` 或 `stage`。后端地址、60 秒超时和
`x-bkapi-from: apigw` 沿用已有配置。`SYNC_APIGATEWAY_ENABLED=False` 时跳过整个同步流程。

## Server 与权限

共声明 24 个 Server，包括监控小鲸 `ai-whale`。`prod` 在 MCP 市场公开，`stage` 同步为非公开并保持启用。
`name` 使用现有名称的后缀，例如 `alarm`，网关生成
`bk-monitor-prod-alarm`；监控小鲸生成 `bk-monitor-{stage}-ai-whale`。同名 Server 原位更新，既有访问地址保持有效；未声明的 Server 不由此接口删除。

全部声明的 Server 使用 Streamable HTTP，开启 OAuth2 公开客户端模式和个人令牌，关闭原始响应。
监控小鲸的 7 个工具要求网关验证个人身份，后端按租户、业务和工具实时校验权限。每位用户每分钟最多请求 60 次，限流服务不可用时返回 503。Unified MCP 不收录这些工具，以免递归调用。
内部运营入口 `operation-data-query` 不再使用，不纳入注册。线上既有入口不由本次同步停用或删除。
声明不配置额外的 `target_app_codes`；普通应用的已有 Server 授权由网关保留。
Server 的个人令牌开关与每个 API 资源的 `oauth2PersonalClientEnabled` 是两层控制；本次不修改资源级鉴权设置。

工具以 `resource_names` 显式列出，工具名沿用资源的 `operationId`，包括 `apm_mcp_calculate_by_range`。
新增工具时应同时更新资源声明、对应 Server 清单及 `release.version`。
Profiling 主动采集的 15 个工具与其他 APM 工具一样定义在 `apm_mcp.yaml`：6 个查询工具和结果导出
`export_active_profiling_result` 并入 `profiling-query`（导出与 `export_profile_pprof` 一样需要 `confirm`，资源级不开启个人令牌）；
预览进程、立即采集、取消执行、执行改名和计划增删改启停共 8 个写操作工具单独放在 `profiling-collect`（前三个会在主机上执行作业，计划类会下发配置），
使用独立的管理权限 `using_profiling_collect_mcp`（IAM 迁移 `0020_profiling_collect_mcp`），请求 Schema 必填 `confirm=true`，
资源级不开启个人令牌；查询与导出仍使用 `using_apm_mcp`，SaaS 权限回退均为 `view_business_v2`。`operation_mcp.yaml` 不纳入 Server 注册，
`ops_mcp.yaml` 和 `openclaw_recovering_mcp.yaml` 属于专用入口，本次不注册成通用业务 Server。

## Server 清单

下表的工具数来自 `definition.yaml` 中各 Server 的 `resource_names`。

| Server 后缀 | 声明工具数 |
| --- | ---: |
| metadata-query | 2 |
| metrics-query | 5 |
| log-query | 7 |
| log-clustering-edit | 3 |
| log-scene-search | 4 |
| event-query | 3 |
| alarm | 12 |
| alarm-handling | 18 |
| dashboard-query | 3 |
| dashboard-edit | 2 |
| tracing | 12 |
| profiling-query | 12 |
| profiling-collect | 8 |
| relation-query | 2 |
| log-collector | 20 |
| log-extract | 7 |
| recording-rule | 7 |
| uptime-check-query | 6 |
| uptime-check-edit | 7 |
| metric-collector-query | 6 |
| metric-collector-edit | 6 |
| rum-query | 8 |
| unified | 5 |
| ai-whale | 7 |

## 写入日志聚类备注

先在 `log-query` 调用 `search_log_clustering_pattern`，沿用目标行的 `signature`、`origin_pattern` 和 `groups`（无分组传 `{}`）。
备注在业务内共享，子分组可能继承上级备注。写入继承的备注会在当前分组创建独立记录。修改和删除只允许本人操作，需提供最新的毫秒时间戳 `create_time` 和原文。
用户确认后，通过 `log-clustering-edit` 或 `unified` 传 `confirm=true`。三个工具复用 `using_log_mcp`，原生权限为索引集 `search_log_v2`，资源级不开启个人令牌。
写入请求发生客户端超时、连接中断、网关 504 或返回结果不明时，先按原 `bk_biz_id`、`index_set_id` 和目标 `groups` 调用 `search_log_clustering_pattern` 回读本人备注核实是否已生效；仍无法确认结果时停止自动重发，避免重复追加。
发布时先同步日志平台的三个内部备注接口。

## 从告警找指标

在 `metrics-query` 中调用 `find_metrics`，设置 `mode=diagnostic` 并传入 `bk_biz_id` 和 `alert_id`。仅提供告警时，`trigger_metrics` 是触发指标，`alert_object_metrics` 是可按同一实体查询的其他候选。加 `keyword` 可检索任务相关的指标，加 `table_id` 可列出表内指标，两者同传时在指定表内匹配。

从候选的 `templates` 选择语句，交给 `execute_range_query` 核验故障窗口内有无样本。实体身份缺失时检查 `entity_resolution`，跨天告警可用 `window_page` 获取后续分段。省略 `mode` 时沿用原有返回结构。Unified 可通过 `lookup_tool_schema` 获取相同的入参。

## 按关键词查找日志采集配置

在 `log-collector` 中调用 `find_log_collectors`，传入 `bk_biz_id` 和 `keyword`。结果只包含当前用户在该业务可查看的采集配置，按可见实例计算 `total` 和分页。可以将条目里的 `next_tool.arguments` 交给 `get_log_collector` 查看详情。索引集使用 `log-query` 中的 `find_index_sets` 单独查询。

日志平台需要先支持按可见采集实例过滤，再启用监控侧的新工具。旧日志平台返回的列表缺少可见性确认标志时，工具会报告上游不可用。

## 查询仪表盘变量可选值

在 `dashboard-query` 中调用 `get_dashboard_variable_value`，先从 `get_dashboard_detail_by_uid` 读取 `templating.list` 变量定义，再传入 `bk_biz_id`、`scenario`、`type` 和 `params`（级联变量通过 `params.where` 传入上游已选值）。工具在 `using_dashboard_mcp`（或原生 `view_dashboard_v2`）入口校验之外，按变量实际访问的数据源校验对应的业务数据权限与资源归属（CMDB 主机/拓扑、采集配置、指标/事件结果表、日志索引集、PromQL、Kubernetes 集群资源）。

## 验证与发布验收

安装项目锁定的依赖后，可在 `bkmonitor/` 执行独立测试，无需网关凭据或业务数据库：

```bash
python -m pytest -c /dev/null -p no:cacheprovider \
  support-files/apigw/scripts/test_merge_resources.py \
  support-files/apigw/scripts/test_mcp_servers.py -q
```

测试验证 prod/stage 模板渲染、后端配置兼容、工具存在及请求 Schema、查询/写入分组、Server 名称与认证开关、真实 SDK
命令加载和发布顺序，并覆盖资源合并、资源发布及 MCP 同步失败场景。测试通过仅表示本地验证通过。

线上验收需在每个环境发布后单独完成：

1. 确认当前声明的资源版本已在目标 stage 生效，MCP 同步日志中的 Server 名称和数量与声明一致。
2. 若网关返回 `pending`，等待网关异步同步完成，回读 Server 清单；命令退出成功不等于异步同步已经完成。
3. 对照声明检查 `tools/list`，确认补充工具可见、现有应用授权保留，且内部运营入口未被新增注册。
4. 使用当前用户凭据执行指标、日志、告警等只读查询，分别验证业务成功与权限不足时的响应。

资源同步沿用原有 `--delete` 行为，执行真实命令会修改网关资源并发布版本；上述测试不执行真实同步。

参考：[apigw-manager 同步文档](https://github.com/TencentBlueKing/bkpaas-python-sdk/blob/master/sdks/apigw-manager/docs/sync_apigateway.md)、
[API 网关 MCP 保存逻辑](https://github.com/TencentBlueKing/blueking-apigateway/blob/master/src/dashboard/apigateway/apigateway/biz/mcp_server/mcp_server.py)。

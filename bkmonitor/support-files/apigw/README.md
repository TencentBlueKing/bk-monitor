# 监控平台网关管理规范

## 网关名称: 
bk_monitor

## 概念说明

### 内部接口与外部接口

#### 内部接口
监控的模块间存在使用网关互相调用的情况，内部的蓝鲸应用比如说日志平台/容器管理平台等也存在需要使用网关调用监控平台的情况，我们称这些接口为`内部接口`。这些接口一般只给内部使用，不允许进行权限申请，只能由网关管理员主动授权，或是配置文件中进行授权。

#### 外部接口
监控平台对外提供的接口，一般通过网关暴露给外部使用，我们称这些接口为`外部接口`。这些接口允许主动进行权限申请，由网关管理员进行审批。


#### 注意事项
1. 为了尽可能减少未来的兼容性压力和管理成本，我们只开放必要的接口给外部使用。
2. 内部接口的 isPublic 属性为 false，外部接口的 isPublic 属性为 true。例外：显式开启 `oauth2PersonalClientEnabled` 的内部接口会被设为公开，否则用户无法在个人令牌授权范围中选择。
3. 内部接口的 allowApplyPermission 属性为 false，外部接口的 allowApplyPermission 属性为 true。
4. 内部接口的定义在 `/resources/internal` 目录下，外部接口的定义在 `/resources/external` 目录下。

### 应用态与用户态

#### 应用态
应用态接口是指可以不进行用户认证的接口，我们称这些接口为应用态接口。

#### 用户态
用户态接口是指需要进行用户认证的接口，我们称这些接口为用户态接口。

#### 注意事项
1. 应用态接口的 userVerifiedRequired 属性为 false，用户态接口的 userVerifiedRequired 属性为 true。
2. 应用态接口的定义在 `/resources/{public_dir}/app` 目录下，用户态接口的定义在 `/resources/{public_dir}/user` 目录下。
3. 为了区分应用态和用户态，一般情况下，应用态接口路径以 `/app/` 开头，用户态接口路径以 `/user/` 开头。

## 接口定义

### 接口定义

1. 在 `/resources` 目录下，根据接口的是内部还是外部接口，是应用态还是用户态，将接口定义在对应的目录下。
2. 每一个 yaml 文件都包含多个接口定义，yaml 的文件名将会作为接口的分类，比如说 apm 的接口，文件名就为 apm.yaml。
3. old 目录下为从 esb 自动转换过来的旧接口，仅作参考。

### 接口路径

为了让接口路径格式更加清晰规范，我们希望接口的路径遵守以下格式：

```
格式:
/{app|user}/{module}/{action}/
/{app|user}/{module}/{action}/{version}/

示例:
/app/as_code/import_config/
/app/as_code/import_config/v1/
```

1. app 为应用态，user 为用户态。
2. module 为模块名/接口分类，action 为接口名。
3. 接口名使用小写字母，多个单词之间使用下划线分隔。
4. 如果接口希望区分版本，可以添加版本号，版本号格式为 `vX`。

### 接口名称

1. 接口名称使用小写字母，多个单词之间使用下划线分隔。
2. 接口的名称可以以动词开头，具有一定的可读性，能够体现出接口的功能，比如 import_as_code_config。
3. 名称中需要体现接口所属模块，避免产生歧义，比如说叫 import_config 就不合适，因为不知道是导入什么配置，而且容易和其他模块冲突。

### 目录结构

```
resources/
├── internal/
│   ├── app/
│   └── user/
├── external/
│   ├── app/
│   └── user/
```

### 接口合并

在注册网关接口前，脚本 `scripts/merge_resources.py` 会自动合并 `/resources` 目录下的所有 yaml 文件，生成一个 `resources.yaml` 文件，用于注册网关接口。
在合并过程中，会自动设置以下字段

1. 根据接口是内部还是外部，设置 `isPublic` 和 `allowApplyPermission` 字段
2. 根据接口是应用态还是用户态，设置 `userVerifiedRequired` 和 `appVerifiedRequired` 字段
3. 如果 yaml 文件中没有 `tags` 字段，则将 yaml 文件名补充到 `tags` 字段；开启个人令牌的内部接口统一使用 `用户态接口`。

## 文档管理

1. 网关的文档在 `/docs` 目录下，en 为英文文档，zh 为中文文档。
2. 文档的文件名与资源名(operationId)一致，例如 `as_code_import_config.md`。
3. 开启个人令牌而公开的接口没有同名中文文档时，合并脚本按 OpenAPI 定义生成，包括功能描述、请求参数表和返回结果说明。生成的文档不要提交；需要补充示例等内容时，手写同名文档即可，合并脚本不会覆盖已有文档。


## 网关同步

### 同步命令

使用 django manage.py 命令进行网关同步，可以加到 migrate 流程中。

```bash
python manage.py sync_apigw
```

### 注意事项

1. 网关进行全量同步，会删除不存在于 `resources.yaml` 的接口。尽量不要在网关页面上手动添加接口，否则会被删除。
2. grant_permissions进行授权是增量的，如果不是需要在蓝鲸部署时就进行授权，不需要加到这里，直接在网页上授权即可。
3. `resources.yaml` 按 OpenAPI 3.0.1 校验，Schema 的 `type` 必须是字符串，可空字段使用 `nullable: true`，不能写成 `["string", "null"]`。合并脚本会提前拦截，否则网关返回 `40002 校验失败`，migrate Job 的 init 容器会失败。

## 用户态配置接口

配置命令直调原有的 `POST /mcp/<操作名>/`。仅在经过审核的写操作上启用 `oauth2PersonalClientEnabled: true`，保留原有 operationId、后端路径和资源授权。通用执行接口不开放个人令牌。

- 这些路径使用同一套写权限校验，携带 MCP 来源标记也必须通过。网关验证用户和租户后，服务端检查业务、配置参数、目标资源归属及对应管理权限。主动采集计划要求 `using_profiling_collect_mcp`。所有操作都必须明确传入布尔值 `confirm=true`。
- 在 `lookup_tool` 传 `for_cli=true` 可筛选用户态查询和已登记的配置操作。在 `lookup_tool_schema` 或 `lookup_permissions` 传 `for_config=true` 可查询单个配置契约或检查指定业务的管理权限。预检不执行变更，写入时再次鉴权。
- 接入新操作时，同步核对管理动作、业务归属校验、确认字段转发及 CLI 命令目录。先部署包含权限及确认校验的服务端，再同步并发布网关资源，最后按需要给个人令牌添加对应资源范围。服务端和网关版本不匹配时应停止调用。

## 用户态只读工具的认证与权限

只读观测接口可在 `x-bk-apigateway-resource.authConfig` 中显式配置
`oauth2PersonalClientEnabled: true`（API 网关 1.24 支持，未配置默认为 false），同时保留
`userVerifiedRequired: true`。合并脚本保留该字段；修改后需要同步资源、生成版本并发布，
本地 YAML 变化不代表线上已经生效。个人令牌只提供身份，不授予工具或资源权限。
开启后合并脚本会把该接口设为公开（`isPublic: true`）并统一归入文档分组“用户态接口”，用户可在文档中心查看并在个人令牌授权范围中选择；
运维诊断、运营数据等不应对外的接口不要开启该字段。

监控 middleware 使用现有 `ToolRegistry` 的后端方法与路径识别只读工具，不要求客户端添加
MCP 来源 Header。命中工具必须具有已验证的网关用户与租户，再进入与 Unified 共用的执行逻辑。
启用 `MCP_NATIVE_PERMISSION_TOOLS` 的工具先检查 MCP 权限，只有明确拒绝才检查 SaaS 权限；
未启用时仍检查完整的 MCP 权限及附加动作。目录、身份、资源或 IAM 错误均拒绝请求。
写入、导出、专用 MCP 和未登记路由不通过这一只读自动入口扩展访问能力。

### MCP 与应用共用接口的后端隔离

以下工具改用 `/api/v4/mcp/<工具名>/`。网关 `/mcp/...` 路径、operationId、
参数和个人令牌配置保持不变；应用资源的网关路径及后端路径均保持原样。
`calculate_by_range` 的网关 operationId 仍为 `apm_mcp_calculate_by_range`；三个 LLM 工具的网关路径不带 `mcp`，
operationId 与后端路由统一为 `llm_mcp_*`，挂载在 `tracing` Server。

| MCP 工具 | 保留的应用后端路径 |
| --- | --- |
| `get_alert_info` | `/api/v4/alert/alert/detail/` |
| `list_time_series_metrics` | `/api/v3/meta/get_time_series_metrics/` |
| `search_spaces` | `/api/v3/meta/list_spaces/` |
| `get_dashboard_tree_list` | `/api/v4/grafana/get_directory_tree/` |
| `get_dashboard_detail_by_uid` | `/api/v4/grafana/get_dashboard_detail/` |
| `get_dashboard_variable_value` | `/api/v4/grafana/get_variable_value/` |
| `list_apm_services` | `/api/v4/service_web/service_list/` |
| `calculate_by_range` | `/api/v4/apm_metric_web/calculate_by_range/` |
| `llm_mcp_search_traces`（`/mcp/llm_search_traces/`） | `/api/v4/apm_llm_web/list_traces/` |
| `llm_mcp_search_flows`（`/mcp/llm_search_flows/`） | `/api/v4/apm_llm_web/list_flows/` |
| `llm_mcp_search_spans`（`/mcp/llm_search_spans/`） | `/api/v4/apm_llm_web/list_spans/` |
| `llm_mcp_calculate_by_range`（`/mcp/llm_calculate_by_range/`） | `/api/v4/apm_llm_web/calculate_by_range/` |

新 MCP 路径复用原业务 Resource，并由目录强制验证网关用户、租户和工具权限；删除 MCP
Header 不能跳过检查。`search_spaces` 保留现有发现工具的权限豁免，但仍须验证用户，
其结果不授权后续数据查询。原应用路径要求签名 JWT 中的已验证应用身份，继续执行原有
应用范围检查和业务 Resource；用户凭证不能借旧路径退回应用授权。
网关仍须验证应用的资源调用授权，应用身份签名本身不证明资源授权。

直接调用旧后端路径的个人令牌客户端须迁至新 MCP 路径；通过 `/mcp/...` 调用的客户端
地址无需修改。发布时须确保所有 API 实例已支持新路由，再发布网关资源映射；两者需配套。
本地修改与测试不代表线上已切换。`ops_mcp.yaml` 的专用运维认证和后端不在本次迁移范围。

`lookup_permissions` 是预检，不是后续请求的授权凭据。实际执行的 `MCP_USAGE` 日志包含
工具、入口、权限来源、权限动作和网关请求 ID；不得记录 Token、请求正文或业务结果。

## MCP Server 自动同步

MCP Server 已纳入 `sync_apigw`，在资源版本发布后按声明同步。Server 清单、三环境核对记录和发布验收方式见 [MCP Server 同步说明](mcp-servers.md)。

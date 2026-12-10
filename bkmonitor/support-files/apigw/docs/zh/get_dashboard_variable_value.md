### 功能描述

获取 Grafana 仪表盘模板变量的实时可选值（与页面下拉框一致），供独立 `dashboard-query` MCP 与 Unified MCP 调用。

建议先调用 `get_dashboard_detail_by_uid` 获取 `templating.list` 中的变量定义，再按 `scenario`、`type` 与 `params` 查询实际可选值；存在级联变量时，可通过 `params.where` 传入上游已选值。

`POST /mcp/get_dashboard_variable_value/`

### 请求参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| bk_biz_id | integer | 是 | 具体的蓝鲸监控业务或空间 ID（不能为 0 或全局查询空间，支持负数 BCS 空间 ID） |
| type | string | 是 | 变量查询类型 |
| scenario | string | 否 | 查询场景，可选值：`os`、`kubernetes`，默认值：`os` |
| params | object | 是 | 与 `scenario`、`type` 对应的查询参数 |

#### `scenario` 与 `type` 对应关系

| `scenario` | `type` | 说明 | 所需数据权限 |
|---|---|---|---|
| `os` | `dimension` | 指标、事件、日志、计算平台维度值查询 | 指标/事件：`explore_metric_v2`（或对应 MCP 权限）+ 结果表归属校验；日志：目录可见 + `using_log_mcp` / `search_log_v2` |
| `os` | `host` / `module` / `set` / `service_instance` | CMDB 主机、模块、集群、服务实例查询 | `view_host_v2` |
| `os` | `collect` | 采集配置查询 | `view_collection_v2` |
| `os` | `prometheus` | PromQL 变量查询（`label_values` / `label_names` / `query_result`） | `explore_metric_v2`（或 `using_metrics_mcp`） |
| `kubernetes` | `cluster` / `namespace` / `pod` / `container` / `node` / `service` | Kubernetes 资源变量查询 | `view_business_v2` |

#### `params` 条件必填说明

- `scenario=os` 且 `type=dimension`：
  - 必填：`data_source_label`、`data_type_label`、`field`、`metric_field`、`result_table_id`
  - 可选：`data_label`（若传入须与已授权的 `result_table_id` 匹配）、`where`（默认 `[]`，结构化过滤条件）、`start_time` 与 `end_time`（Unix 秒，须成对传入、`end_time > start_time` 且跨度不超过 `86400` 秒，默认最近 30 分钟）、`interval`（正整数秒）、`index_set_id`（日志索引集正整数 ID）
  - 注意：`data_source_label=prometheus` 请改用 `type=prometheus`；维度查询仅支持结构化 `where` 过滤，不支持自由文本 `query_string`
- `scenario=os` 且 `type=host|module|set|service_instance`，或 `scenario=kubernetes`：
  - 必填：`label_field`（可为空字符串，空时回退使用 `value_field`）、`value_field`（非空，支持 `|` 拼接）
  - 可选：`where`（默认 `[]`）
  - 字段须属于对应 CMDB 对象属性或 `KUBERNETES_VARIABLE_FIELDS`
- `scenario=os` 且 `type=prometheus`：
  - 必填：`promql`、`start_time`（Unix 秒）、`end_time`（Unix 秒，须大于 `start_time` 且跨度不超过 `86400` 秒）
  - 注意：`query_result` 分支固定查询最近 15 分钟
- `scenario=os` 且 `type=collect`：
  - 传 `{}`

#### `params.where` 元素格式

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| key | string | 是 | 过滤字段名 |
| method | string | 是 | 匹配操作符（如 `eq`、`neq`、`reg`、`nreg`、`include`、`exclude`、`gt`、`gte`、`lt`、`lte`） |
| value | array | 是 | 过滤值列表（元素为字符串、数字或布尔值） |
| condition | string | 否 | 与前一条条件的逻辑关系，可选 `and` / `or` |

### 请求示例

```json
{
  "bk_biz_id": 2,
  "scenario": "os",
  "type": "dimension",
  "params": {
    "data_source_label": "bk_monitor",
    "data_type_label": "time_series",
    "field": "device_name",
    "metric_field": "usage",
    "result_table_id": "system.cpu_summary",
    "where": []
  }
}
```

### 返回结果

沿用网关标准的 `result`、`code`、`message`、`data` 响应结构，`data` 为 `[{"label": "...", "value": "..."}]` 列表。

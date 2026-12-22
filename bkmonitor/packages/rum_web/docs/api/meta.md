# RUM 元信息接口协议

## 1 公共约定与数据结构

### 1.1 Endpoint

上报地址，用于 `access_info` 的 `endpoints` 列表。管理员在全局配置 `RUM_REPORT_ENDPOINTS` 中按优先级填写 Endpoint 数组。

| 参数名称 | 类型   | 必填 | 描述                                                      |
|----------|--------|------|-----------------------------------------------------------|
| endpoint | String | 是   | 浏览器可访问的 HTTP 或 HTTPS 根地址，可包含端口和网关前缀 |
| alias    | String | 是   | 地址别名，用于区分不同的上报入口                          |

```json
[
  {
    "endpoint": "https://collector.example.org/gateway",
    "alias": "主入口"
  },
  {
    "endpoint": "https://backup.example.org",
    "alias": "备用入口"
  }
]
```

后端跳过字段缺失、字段为空或地址无效的条目。地址不能包含用户信息、查询参数或片段。去掉末尾的斜杠和 `/v1/rum` 后，相同根地址只保留第一项及其别名，不同网关前缀分别保留。

### 1.2 GuideUrl

接入文档链接，`access_info` 的 `guide_url` 与 `meta_config_info` 的 `setup.guide_url` 使用相同配置。未配置的链接返回空字符串，前端隐藏对应入口。

| 参数名称           | 类型   | 描述                                        |
|--------------------|--------|---------------------------------------------|
| access_url         | String | 接入指引，对应 `RUM_ACCESS_URL`             |
| best_practice      | String | 最佳实践，对应 `RUM_BEST_PRACTICE_URL`      |
| metric_description | String | 指标说明，对应 `RUM_METRIC_DESCRIPTION_URL` |

### 1.3 调用约定

- `access_info` 和 `setup` 均通过 `bk_biz_id` 和 `app_name` 定位应用，调用者需具备该应用的管理权限。
- 前端从 `monitor-api/modules/rum_meta` 导入 `getAccessInfo` 和 `setupApplication`，响应示例仅展示 `data` 部分。
- 上报地址由环境配置统一提供，`setup` 只更新应用配置。写入 Token 通过 `query_rum_token` 单独获取，接入提示词中不包含 Token。

---

## 2 RUM 接口

### 2.1 access_info - 查询应用接入信息

POST /rum/meta/application/access_info/

#### 2.1.1 Request

| 参数名称  | 类型    | 必填 | 描述                     |
|-----------|---------|------|--------------------------|
| bk_biz_id | Integer | 是   | 业务 ID                  |
| app_name  | String  | 是   | 应用名称，最长 50 个字符 |

```json
{
  "bk_biz_id": 7,
  "app_name": "sample"
}
```

#### 2.1.2 Response

返回当前环境的候选上报地址和接入文档链接。地址列表按配置顺序排列，无有效地址时返回 `[]`，不自动补充 APM 集群内地址或业务 Proxy。

| 参数名称  | 类型            | 描述                                          |
|-----------|-----------------|-----------------------------------------------|
| endpoints | Array[Endpoint] | 候选上报地址，见 [1.1 Endpoint](#11-endpoint) |
| guide_url | GuideUrl        | 接入文档链接，见 [1.2 GuideUrl](#12-guideurl) |

```json
{
  "endpoints": [
    {
      "endpoint": "https://collector.example.org/gateway",
      "alias": "主入口"
    },
    {
      "endpoint": "https://backup.example.org",
      "alias": "备用入口"
    }
  ],
  "guide_url": {
    "access_url": "https://docs.example.org/start",
    "best_practice": "",
    "metric_description": ""
  }
}
```

前端按 `alias` 和 `endpoint` 展示候选项，默认选中第一项。切换地址时，示例代码和接入提示词中的 `transport.endpoint` 使用当前选中项的 `endpoint`。SDK 自动追加 `/v1/rum`，选中主入口时实际请求路径为 `/gateway/v1/rum`。

地址列表为空时，提示管理员配置上报地址，仍可展示已配置的文档链接。

### 2.2 setup - 更新应用配置

POST /rum/meta/application/setup/

#### 2.2.1 Request

| 参数名称                 | 类型          | 必填 | 描述                                      |
|--------------------------|---------------|------|-------------------------------------------|
| bk_biz_id                | Integer       | 是   | 业务 ID                                   |
| app_name                 | String        | 是   | 应用名称                                  |
| app_alias                | String        | 否   | 应用别名，传 `""` 清空                    |
| description              | String        | 否   | 应用描述，传 `""` 清空                    |
| owners                   | Array[String] | 否   | 负责人账号列表，传 `[]` 清空              |
| span_datasource_config   | Object        | 否   | 原始日志存储配置，见 SpanDatasourceConfig |
| application_apdex_config | Object        | 否   | Apdex 阈值配置，见 ApplicationApdexConfig |
| application_qps_config   | Integer       | 否   | 应用上报 QPS 限制（次/秒）                |

未传的顶层配置保持不变。`span_datasource_config` 和 `application_apdex_config` 传 `{}` 时跳过更新，传非空对象时按整组保存。修改单个字段时应带上组内其他需要保留的值。

- SpanDatasourceConfig

| 参数名称              | 类型    | 必填 | 描述                                             |
|-----------------------|---------|------|--------------------------------------------------|
| es_storage_cluster    | Integer | 是   | ES 存储集群 ID，提交非空存储配置时数据源接口必填 |
| es_retention          | Integer | 否   | 数据保留天数，最小 1                             |
| es_number_of_replicas | Integer | 否   | 索引副本数，最小 0                               |
| es_shards             | Integer | 否   | 索引分片数，最小 1                               |
| es_slice_size         | Integer | 否   | 索引切分大小（GB），数据源接口默认 100           |

- ApplicationApdexConfig

| 参数名称          | 类型    | 必填 | 描述                   |
|-------------------|---------|------|------------------------|
| apdex_view_load   | Integer | 否   | 页面加载耗时阈值（ms） |
| apdex_api_request | Integer | 否   | 接口请求耗时阈值（ms） |

`owners` 按提交的完整列表更新，去除账号首尾空格、重复项和 `unknown`。事务提交后，后端尝试为新增负责人授予应用权限和业务入口权限。移除负责人不会回收已授予的 IAM 权限。

```json
{
  "bk_biz_id": 7,
  "app_name": "sample",
  "app_alias": "示例应用",
  "description": "",
  "owners": [
    "sample-owner"
  ],
  "span_datasource_config": {
    "es_storage_cluster": 3,
    "es_retention": 7,
    "es_number_of_replicas": 1,
    "es_shards": 2,
    "es_slice_size": 100
  },
  "application_apdex_config": {
    "apdex_view_load": 800,
    "apdex_api_request": 500
  },
  "application_qps_config": 500
}
```

#### 2.2.2 Response

返回更新后的应用信息。响应不包含存储、Apdex 和 QPS 配置。使用相同的 `bk_biz_id` 和 `app_name` 调用 `POST /rum/meta/application/application_info_by_app_name/`，分别读取 `application_datasource_config`、`application_apdex_config` 和 `application_qps_config`。

- Application

| 参数名称               | 类型          | 描述                                                                             |
|------------------------|---------------|----------------------------------------------------------------------------------|
| application_id         | Integer       | 应用 ID                                                                          |
| bk_tenant_id           | String        | 租户 ID                                                                          |
| bk_biz_id              | Integer       | 业务 ID                                                                          |
| app_name               | String        | 应用名称                                                                         |
| app_alias              | String        | 应用别名                                                                         |
| description            | String        | 应用描述                                                                         |
| owners                 | Array[String] | 负责人账号列表                                                                   |
| client_type            | String        | 前端类型（如 `web`）                                                             |
| is_enabled             | Boolean       | 是否启用                                                                         |
| is_deleted             | Boolean       | 是否删除                                                                         |
| data_status            | String        | 数据状态，枚举值为 `normal`（有数据）/ `no_data`（无数据）/ `disabled`（已停用） |
| span_result_table_id   | String        | 原始日志结果表 ID                                                                |
| metric_result_table_id | String        | 聚合指标结果表 ID                                                                |
| time_series_group_id   | Integer       | 时序分组 ID                                                                      |
| source                 | String        | 来源系统                                                                         |
| apm_application_id     | Integer       | 关联的 APM 应用 ID，未关联时为 `null`                                            |
| create_time            | String        | 创建时间                                                                         |
| update_time            | String        | 更新时间                                                                         |
| create_user            | String        | 创建人                                                                           |
| update_user            | String        | 更新人                                                                           |

```json
{
  "application_id": 42,
  "bk_tenant_id": "sample-tenant",
  "bk_biz_id": 7,
  "app_name": "sample",
  "app_alias": "示例应用",
  "description": "",
  "owners": [
    "sample-owner"
  ],
  "client_type": "web",
  "is_enabled": true,
  "is_deleted": false,
  "data_status": "no_data",
  "span_result_table_id": "",
  "metric_result_table_id": "",
  "time_series_group_id": 0,
  "source": "sample-source",
  "apm_application_id": null,
  "create_time": "2026-01-01 10:00:00+0800",
  "update_time": "2026-01-01 11:00:00+0800",
  "create_user": "sample-creator",
  "update_user": "sample-editor"
}
```

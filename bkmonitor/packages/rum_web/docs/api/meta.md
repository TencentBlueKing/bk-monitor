# RUM 元信息接口协议

以下接口均需目标应用的管理权限。响应示例仅展示 `data` 部分。

## 1 access_info - 查询应用接入信息

POST /rum/meta/application/access_info/

### 1.1 Request

| 参数名称    | 类型    | 必填 | 描述                       |
|-------------|---------|------|----------------------------|
| `bk_biz_id` | Integer | 是   | 业务 ID                    |
| `app_name`  | String  | 是   | 应用名称，最长 `50` 个字符 |

```json
{
  "bk_biz_id": 7,
  "app_name": "sample"
}
```

### 1.2 Response

| 参数名称    | 类型            | 描述                                                              |
|-------------|-----------------|-------------------------------------------------------------------|
| `endpoints` | Array[Endpoint] | 按配置顺序返回有效上报地址，首项为默认地址，无有效地址时返回 `[]` |
| `guide_url` | GuideUrl        | 接入文档链接，未配置的链接返回 `""`                               |

- Endpoint

| 参数名称   | 类型   | 描述                                                                      |
|------------|--------|---------------------------------------------------------------------------|
| `endpoint` | String | 浏览器可访问的 HTTP 或 HTTPS 根地址，直接用于 SDK 的 `transport.endpoint` |
| `alias`    | String | 地址别名                                                                  |

全局配置 `RUM_REPORT_ENDPOINTS` 与下方 `endpoints` 数组格式相同，地址和别名均必填。后端保留网关前缀，去掉末尾的斜杠和 `/v1/rum`，相同根地址只保留首项。SDK 上报时自动追加 `/v1/rum`。

- GuideUrl

| 参数名称             | 类型   | 描述                                        |
|----------------------|--------|---------------------------------------------|
| `access_url`         | String | 接入指引，对应 `RUM_ACCESS_URL`             |
| `best_practice`      | String | 最佳实践，对应 `RUM_BEST_PRACTICE_URL`      |
| `metric_description` | String | 指标说明，对应 `RUM_METRIC_DESCRIPTION_URL` |

```json
{
  "endpoints": [
    {"endpoint": "https://collector.example.org/gateway", "alias": "主入口"},
    {"endpoint": "https://backup.example.org", "alias": "备用入口"}
  ],
  "guide_url": {
    "access_url": "https://docs.example.org/start",
    "best_practice": "",
    "metric_description": ""
  }
}
```

写入 Token 通过 `POST /rum/meta/application/query_rum_token/` 单独获取。

## 2 setup - 更新应用配置

POST /rum/meta/application/setup/

### 2.1 Request

未传的顶层字段保持不变。存储和 Apdex 配置各自整组替换，传 `{}` 时跳过该组。

| 参数名称                   | 类型          | 必填 | 描述                                   |
|----------------------------|---------------|------|----------------------------------------|
| `bk_biz_id`                | Integer       | 是   | 业务 ID                                |
| `app_name`                 | String        | 是   | 应用名称                               |
| `app_alias`                | String        | 否   | 应用别名，传 `""` 清空                 |
| `description`              | String        | 否   | 应用描述，传 `""` 清空                 |
| `owners`                   | Array[String] | 否   | 负责人账号列表，整组替换，传 `[]` 清空 |
| `span_datasource_config`   | Object        | 否   | 原始日志存储配置                       |
| `application_apdex_config` | Object        | 否   | Apdex 耗时阈值（ms）                   |
| `application_qps_config`   | Integer       | 否   | 上报限制（次/秒）                      |

保存后，系统尝试向新增负责人授予应用和业务入口权限。移除负责人不会回收已有的 IAM 权限。

- `span_datasource_config`

| 参数名称                | 类型    | 必填 | 描述                                  |
|-------------------------|---------|------|---------------------------------------|
| `es_storage_cluster`    | Integer | 是   | ES 存储集群 ID                        |
| `es_retention`          | Integer | 否   | 保留天数，最小 `1`                    |
| `es_number_of_replicas` | Integer | 否   | 副本数，最小 `0`                      |
| `es_shards`             | Integer | 否   | 分片数，最小 `1`                      |
| `es_slice_size`         | Integer | 否   | 索引切分大小，数据源接口默认 `100 GB` |

- `application_apdex_config`

| 参数名称            | 类型    | 必填 | 描述             |
|---------------------|---------|------|------------------|
| `apdex_view_load`   | Integer | 否   | 页面加载耗时阈值 |
| `apdex_api_request` | Integer | 否   | 接口请求耗时阈值 |

```json
{
  "bk_biz_id": 7,
  "app_name": "sample",
  "app_alias": "示例应用",
  "description": "",
  "owners": ["sample-owner"],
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

### 2.2 Response

返回更新后的应用信息。`data_status` 可取 `normal`（有数据）、`no_data`（无数据）或 `disabled`（已停用）。

通过 `POST /rum/meta/application/application_info_by_app_name/` 查询保存后的配置。存储配置的字段名为 `application_datasource_config`，Apdex 和 QPS 字段与请求同名。

```json
{
  "application_id": 42,
  "bk_tenant_id": "sample-tenant",
  "bk_biz_id": 7,
  "app_name": "sample",
  "app_alias": "示例应用",
  "description": "",
  "owners": ["sample-owner"],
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

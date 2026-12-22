# RUM SDK 接入信息

接入页调用 `POST /rum/meta/application/access_info/`，一次获取当前环境的候选上报地址和文档链接。调用者需要目标应用的 RUM 应用管理权限。接口不返回写入 Token。

## 1 查询接入信息

前端可从 `monitor-api/modules/rum_meta` 导入 `getAccessInfo`。两个参数都必填，后端通过业务和应用名定位鉴权对象。

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `bk_biz_id` | Integer | 应用所属业务 ID |
| `app_name` | String | 应用名，最长 `50` 个字符，使用应用名而非展示别名 |

```json
{
  "bk_biz_id": 7,
  "app_name": "sample"
}
```

成功时，`getAccessInfo` 返回响应中的 `data` 对象。下面的示例包含两个候选地址和一个已配置的文档链接。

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

## 2 配置上报地址和文档

管理员在全局配置 `RUM_REPORT_ENDPOINTS` 中按优先级填写 JSON 数组。每项都要提供非空的 `endpoint` 和 `alias`。请填写用户浏览器可访问的 HTTP 或 HTTPS 根地址，可包含端口和网关前缀。

```json
[
  {"endpoint": "https://collector.example.org/gateway", "alias": "主入口"},
  {"endpoint": "https://backup.example.org", "alias": "备用入口"}
]
```

后端跳过缺少字段、格式无效或含用户信息、查询参数、片段的地址。去掉末尾的斜杠和 `/v1/rum` 后，相同根地址只保留第一项及其别名。不同网关前缀分别保留。

文档链接沿用 `meta_config_info` 的 `setup.guide_url` 配置。上报地址仅由接入信息接口提供。

| 响应字段 | 配置项 | 用途 |
| --- | --- | --- |
| `guide_url.access_url` | `RUM_ACCESS_URL` | 接入指引 |
| `guide_url.best_practice` | `RUM_BEST_PRACTICE_URL` | 最佳实践 |
| `guide_url.metric_description` | `RUM_METRIC_DESCRIPTION_URL` | 指标说明 |

## 3 接入页如何使用

1. 按返回顺序展示别名和地址，默认选中第一项。切换地址时，用选中项的 `endpoint` 更新示例代码和接入提示词中的 `transport.endpoint`。
2. SDK 会自动追加 `/v1/rum`。例如选中主入口后，实际请求路径为 `/gateway/v1/rum`。
3. 若 `endpoints` 为 `[]`，提示管理员配置地址，仍可展示文档。请勿回退到 APM 的集群内地址或业务 Proxy。文档链接为空字符串时隐藏对应入口。
4. 如需写入 Token，使用同一业务和应用名单独调用 `POST /rum/meta/application/query_rum_token/`，避免将 Token 写入接入提示词。

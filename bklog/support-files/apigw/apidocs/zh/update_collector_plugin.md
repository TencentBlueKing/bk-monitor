## 功能描述

更新采集插件配置，返回插件 ID、插件名称与插件当前的 Data ID。接口请求方法为 PUT。

## 请求参数

### 鉴权头

| 参数名称         | 参数类型 | 必须           | 参数说明                    |
| ---------------- | -------- | -------------- | --------------------------- |
| bk_app_code      | string   | 是             | 蓝鲸应用ID                  |
| bk_app_secret    | string   | 是             | 蓝鲸应用秘钥                |
| bk_username      | string   | 是             | 用户名称                    |
| X-Bk-Tenant-Id   | string   | 全租户应用必填 | 凭据所代表的用户所属租户 ID |

鉴权信息通过请求头 `X-Bkapi-Authorization` 传递，取值为 `bk_app_code`、`bk_app_secret`、`bk_username` 构成的 JSON 字符串。

全租户应用必须显式传入 `X-Bk-Tenant-Id`。已通过应用认证的单租户应用省略时，网关会用应用租户补齐，补齐后的值也必须与用户租户一致。

### 路径参数

| 字段                | 类型 | 必选 | 描述        |
| ------------------- | ---- | ---- | ----------- |
| collector_plugin_id | int  | 是   | 采集插件 ID |

### 请求体参数

| 字段                       | 类型   | 必选   | 描述                                                  |
| -------------------------- | ------ | ------ | ----------------------------------------------------- |
| collector_plugin_name      | string | 是     | 采集插件名称                                          |
| description                | string | 可选   | 插件描述                                              |
| data_encoding              | string | 可选   | 日志字符集                                            |
| is_display_collector       | bool   | 可选   | 采集项是否对用户可见                                  |
| is_allow_alone_data_id     | bool   | 可选   | 是否允许独立 Data ID                                  |
| is_allow_alone_etl_config  | bool   | 可选   | 是否允许独立清洗配置                                  |
| is_allow_alone_storage     | bool   | 可选   | 是否允许独立存储                                      |
| etl_config                 | string | 可选   | 清洗配置，不允许独立清洗规则或有 Data ID 时一同校验    |
| etl_params                 | object | 可选   | 清洗模板参数，校验条件同 `etl_config`                  |
| fields                     | array  | 可选   | 清洗字段，校验条件同 `etl_config`                      |
| params                     | array  | 可选   | 采集插件参数                                          |
| index_settings             | object | 可选   | 索引配置                                              |
| storage_cluster_id         | int    | 可选   | 存储集群ID，不允许独立存储或有 Data ID 时一同校验      |
| retention                  | int    | 可选   | 数据有效时间，与其余存储参数一同校验                   |

## 调用示例

```python
import json
import requests

url = "https://example.com/databus_collector_plugins/1/"
headers = {
    "X-Bkapi-Authorization": json.dumps({
        "bk_app_code": "your app code",
        "bk_app_secret": "your app secret",
        "bk_username": "your name",
    }),
    "X-Bk-Tenant-Id": "example",
}
data = {
    "collector_plugin_name": "Example Plugin",
    "description": "Example Plugin",
}
response = requests.put(url, headers=headers, json=data)
print(response.json())
```

## 返回结果示例

`bk_data_id` 的返回形态分为两类，具体由更新参数与插件当前状态决定：

| 场景 | 参数条件 | `bk_data_id` |
| ---- | -------- | ------------ |
| 更新触发刷新 | `is_allow_alone_data_id` 为 false | 数字 |
| 未触发刷新且插件已有 Data ID | 上述条件不成立，原值保留 | 数字 |
| 插件没有 Data ID | 未触发刷新且插件本来没有 Data ID | `null` |

有 Data ID 时：

```json
{
  "result": true,
  "code": 0,
  "message": "",
  "data": {
    "collector_plugin_id": 1,
    "collector_plugin_name": "Example Plugin",
    "bk_data_id": 1001
  }
}
```

没有 Data ID 时：

```json
{
  "result": true,
  "code": 0,
  "message": "",
  "data": {
    "collector_plugin_id": 1,
    "collector_plugin_name": "Example Plugin",
    "bk_data_id": null
  }
}
```

## 失败响应示例

```json
{
  "result": false,
  "code": "3600400",
  "message": "参数校验失败（3600400）",
  "data": null,
  "errors": null
}
```

## 返回字段

| 字段                | 类型 | 描述                                       |
| ------------------- | ---- | ------------------------------------------ |
| collector_plugin_id | int  | 采集插件 ID                                |
| collector_plugin_name | string | 采集插件名称                             |
| bk_data_id          | int  | 插件的 Data ID，插件没有 Data ID 时为 `null` |

## 注意事项

- 接口使用 PUT，路径中包含 `collector_plugin_id`。
- 更新接口只通过 `is_allow_alone_data_id` 判断是否刷新 Data ID；`is_create_public_data_id` 仅创建接口支持，更新接口不接收该字段。
- 更新接口返回插件当前的 `bk_data_id`，并不只在创建插件时返回。
- 插件没有 Data ID 时返回 `null`，调用方不要假设一定存在。
- 该资源为私有资源，调用前需要应用授权。

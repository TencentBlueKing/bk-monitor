## 功能描述

创建采集插件，返回插件 ID、插件名称与插件的 Data ID。创建与 Data ID 申请在同一事务内完成。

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

### 请求体参数

| 字段                       | 类型   | 必选   | 描述                                                     |
| -------------------------- | ------ | ------ | -------------------------------------------------------- |
| collector_plugin_name      | string | 是     | 采集插件名称                                             |
| collector_plugin_name_en   | string | 是     | 采集插件英文名称，5–50 个字符                            |
| collector_scenario_id      | string | 是     | 采集场景ID                                               |
| category_id                | string | 是     | 数据分类                                                 |
| etl_processor              | string | 是     | 数据处理器                                               |
| bk_biz_id                  | int    | 可选   | 插件所属业务，不传时默认 0                               |
| is_create_public_data_id   | bool   | 可选   | 是否创建插件公共 Data ID，默认 false                     |
| is_display_collector       | bool   | 可选   | 采集项是否对用户可见                                     |
| is_allow_alone_data_id     | bool   | 可选   | 是否允许独立 Data ID                                     |
| is_allow_alone_etl_config  | bool   | 可选   | 是否允许独立清洗配置                                     |
| is_allow_alone_storage     | bool   | 可选   | 是否允许独立存储                                         |
| is_create_storage          | bool   | 可选   | 是否创建存储                                             |
| description                | string | 可选   | 插件描述                                                 |
| data_encoding              | string | 可选   | 日志字符集                                               |
| storage_cluster_id         | int    | 可选   | 存储集群ID，不允许独立存储或需要创建 Data ID 时必填      |
| etl_config                 | string | 可选   | 清洗配置，不允许独立清洗规则或需要创建 Data ID 时必填    |
| etl_params                 | object | 可选   | 清洗模板参数，校验条件同 `etl_config`                     |
| fields                     | array  | 可选   | 清洗字段，校验条件同 `etl_config`                         |
| retention                  | int    | 可选   | 数据有效时间，创建存储时与其余存储参数一同校验            |

## 调用示例

```python
import json
import requests

url = "https://example.com/databus_collector_plugins/"
headers = {
    "X-Bkapi-Authorization": json.dumps({
        "bk_app_code": "your app code",
        "bk_app_secret": "your app secret",
        "bk_username": "your name",
    }),
    "X-Bk-Tenant-Id": "example",
}
data = {
    "bk_biz_id": 2,
    "collector_plugin_name": "Example Plugin",
    "collector_plugin_name_en": "example_plugin",
    "collector_scenario_id": "row",
    "category_id": "application",
    "etl_processor": "bkbase",
    "is_create_public_data_id": True,
}
response = requests.post(url, headers=headers, json=data)
print(response.json())
```

## 返回结果示例

`bk_data_id` 的返回形态分为两类，具体由创建参数决定：

| 场景 | 参数条件 | `bk_data_id` |
| ---- | -------- | ------------ |
| 创建插件公共 Data ID | `is_create_public_data_id` 为 true | 数字 |
| 独立配置不适用 | `is_allow_alone_data_id`、`is_allow_alone_etl_config`、`is_allow_alone_storage` 任一为 false | 数字 |
| 没有 Data ID | `is_create_public_data_id` 为 false，且三个 `is_allow_alone_*` 均为 true | `null` |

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

- 创建插件与 Data ID 申请在同一事务内完成，返回的是插件自身的 Data ID。
- 插件创建公共 Data ID 是主要场景；独立 Data ID 相关的三个开关同样会让插件持有 Data ID。
- `bk_data_id` 可能为 `null`，调用方不要假设一定存在。
- 该资源为私有资源，调用前需要应用授权。

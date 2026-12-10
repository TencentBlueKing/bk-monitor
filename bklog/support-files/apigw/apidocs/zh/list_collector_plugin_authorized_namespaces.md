## 功能描述

查询采集插件的公共 Data ID 已登记到哪些 BKBase 项目，没有登记时返回空数组。

## 请求参数

### 鉴权头

| 参数名称         | 参数类型 | 必须           | 参数说明                                       |
| ---------------- | -------- | -------------- | ---------------------------------------------- |
| bk_app_code      | string   | 是             | 蓝鲸应用ID                                     |
| bk_app_secret    | string   | 是             | 蓝鲸应用秘钥                                   |
| bk_username      | string   | 是             | 用户名称                                       |
| X-Bk-Tenant-Id   | string   | 全租户应用必填 | 凭据所代表的用户所属租户 ID                    |

鉴权信息通过请求头 `X-Bkapi-Authorization` 传递，取值为 `bk_app_code`、`bk_app_secret`、`bk_username` 构成的 JSON 字符串。

全租户应用必须显式传入 `X-Bk-Tenant-Id`。已通过应用认证的单租户应用省略时，网关会用应用租户补齐，补齐后的值也必须与用户租户一致。

### 路径参数

| 字段                | 类型 | 必选 | 描述        |
| ------------------- | ---- | ---- | ----------- |
| collector_plugin_id | int  | 是   | 采集插件 ID |

### 查询参数

| 字段      | 类型 | 必选 | 描述                             |
| --------- | ---- | ---- | -------------------------------- |
| bk_biz_id | int  | 是   | 插件所属业务，必须等于插件的业务 |

## 调用示例

```python
import json
import requests

url = "https://example.com/databus_collector_plugins/1/authorized_namespaces/"
headers = {
    "X-Bkapi-Authorization": json.dumps({
        "bk_app_code": "your app code",
        "bk_app_secret": "your app secret",
        "bk_username": "your name",
    }),
    "X-Bk-Tenant-Id": "example",
}
response = requests.get(url, headers=headers, params={"bk_biz_id": 2})
print(response.json())
```

## 返回结果示例

```json
{
  "result": true,
  "code": 0,
  "message": "",
  "data": {
    "collector_plugin_id": 1,
    "bk_data_id": 1001,
    "namespaces": [
      {
        "namespace": "example_project",
        "data_id_name": "bkm_did_1001_abcdefghijkl",
        "status": "ok"
      }
    ]
  }
}
```

## 失败响应示例

```json
{
  "result": false,
  "code": "3633121",
  "message": "采集插件没有 Data ID（3633121）",
  "data": null,
  "errors": null
}
```

## 返回字段

| 字段                | 类型   | 描述                                      |
| ------------------- | ------ | ----------------------------------------- |
| collector_plugin_id | int    | 采集插件 ID                               |
| bk_data_id          | int    | 插件的公共 Data ID                        |
| namespaces          | array  | 已登记的项目列表，无登记时为空数组        |
| namespaces.namespace | string | 项目英文名                                |
| namespaces.data_id_name | string | 该项目中 DataId 资源的名称             |
| namespaces.status   | string | 下游登记状态，原样返回                    |

## 注意事项

- 非白名单应用调用时按业务进行权限校验，并校验请求业务与插件业务一致。
- 白名单应用与超级管理员调用时，公共插件、跨租户插件按插件不存在处理（`3633003`）；普通用户 GET 公共插件返回 `3600403`。
- 请求业务与插件业务不一致返回 `3600403`；插件没有 Data ID 返回 `3633121`；参数缺失返回 `3600400`。
- 失败响应结构见失败响应示例；查询失败时原样透传下游错误原因。

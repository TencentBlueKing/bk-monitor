## 功能描述

把采集插件的公共 Data ID 下发到指定的 BKBase 项目。接口幂等，成功表示请求已被下游受理，资源是否就绪由下游异步更新。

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

### 请求体参数

| 字段      | 类型   | 必选 | 描述                                    |
| --------- | ------ | ---- | --------------------------------------- |
| bk_biz_id | int    | 是   | 插件所属业务，必须等于插件的业务        |
| namespace | string | 是   | 目标项目英文名，最长 64 个字符          |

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
response = requests.post(url, headers=headers, json={"bk_biz_id": 2, "namespace": "example_project"})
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
    "namespace": "example_project",
    "data_id_name": "bkm_did_1001_abcdefghijkl",
    "is_authorized": true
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

| 字段                | 类型   | 描述                                        |
| ------------------- | ------ | ------------------------------------------- |
| collector_plugin_id | int    | 采集插件 ID                                 |
| bk_data_id          | int    | 插件的公共 Data ID                          |
| namespace           | string | 已下发的目标项目英文名                      |
| data_id_name        | string | 目标项目中 DataId 资源的名称                |
| is_authorized       | bool   | 下发是否被下游受理                          |

## 注意事项

- 调用时机：插件创建接口返回且带有 `bk_data_id` 之后；存量插件随时可调用。
- 插件不存在、跨租户或公共插件（白名单应用与超级管理员调用时）返回 `3633003`。
- 请求业务与插件业务不一致、普通用户调用 POST 返回 `3600403`；插件没有 Data ID 返回 `3633121`。
- 参数缺失或 `namespace` 超长返回 `3600400`；失败响应结构见失败响应示例。
- POST 只对白名单应用和超级管理员开放，不校验目标项目对当前用户是否可见；目标项目的存在性、所属业务与受管项目由下游校验。
- 返回"尚未在 bkmonitor 或 bklog 登记 DataId"时，说明公共 Data ID 的登记未完成或失败，可退避重试。
- 项目不存在、项目未配置所属业务、受管项目、Data ID 未登记、下发失败等错误原样透传下游原因。

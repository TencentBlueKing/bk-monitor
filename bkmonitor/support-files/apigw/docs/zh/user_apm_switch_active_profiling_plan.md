### 功能描述

启用或停用主动 Profiling 计划，变更会重新下发到目标主机。

停用后不再触发新的执行。是否下发成功看 `user_apm_list_active_profiling_plans` 的 `deployment_status`。

用个人 token 调用，参数与返回同应用态接口，认证与权限校验见 `user_apm_start_active_profiling`。

### 请求参数

| 字段名       | 类型  | 是否必选 | 描述    |
|-----------|-----|------|-------|
| bk_biz_id | int | 是    | 业务ID  |
| task_id   | int | 是    | 计划 ID |
| enabled   | bool | 是    | true 为启用，false 为停用 |

### 请求参数示例

```json
{
  "bk_biz_id": 2,
  "task_id": 7,
  "enabled": false
}
```

### 响应参数

| 字段      | 类型   | 描述     |
|---------|------|--------|
| result  | bool | 请求是否成功 |
| code    | int  | 返回的状态码 |
| message | str  | 描述信息   |
| data    | dict | 数据     |

#### data

| 字段      | 类型   | 描述     |
|---------|------|--------|
| task_id | int  | 计划 ID  |
| enabled | bool | 是否启用   |

### 响应参数示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "task_id": 7,
    "enabled": false
  }
}
```

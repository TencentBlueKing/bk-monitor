### 功能描述

删除主动 Profiling 计划，并移除目标主机上的采集配置。

删除前必须先用 `user_apm_switch_active_profiling_plan` 停用，计划仍在启用时返回 400。删除后不能恢复，历史执行与采集结果仍可查询。

用个人 token 调用，参数与返回同应用态接口，认证与权限校验见 `user_apm_start_active_profiling`。

### 请求参数

| 字段名       | 类型  | 是否必选 | 描述    |
|-----------|-----|------|-------|
| bk_biz_id | int | 是    | 业务ID  |
| task_id   | int | 是    | 计划 ID |

### 请求参数示例

```json
{
  "bk_biz_id": 2,
  "task_id": 7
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

| 字段      | 类型   | 描述            |
|---------|------|---------------|
| task_id | int  | 计划 ID         |
| deleted | bool | 固定为 true，表示已删除 |

### 响应参数示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "task_id": 7,
    "deleted": true
  }
}
```

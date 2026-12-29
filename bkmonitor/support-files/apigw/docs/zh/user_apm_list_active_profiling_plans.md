### 功能描述

查询业务的主动 Profiling 计划，按更新时间倒序分页，返回完整采集配置、启停状态与部署状态。

包含在监控页面上创建的计划。立即执行不是计划，不在列表里，用 `user_apm_list_active_profiling_executions` 查询。

用个人 token 调用，参数与返回同应用态接口，认证与权限校验见 `user_apm_start_active_profiling`。

### 请求参数

| 字段名       | 类型  | 是否必选 | 描述                |
|-----------|-----|------|-------------------|
| bk_biz_id | int | 是    | 业务ID              |
| page      | int | 否    | 页码，从 1 开始，默认 1    |
| page_size | int | 否    | 每页数量，最大 100，默认 20 |

### 请求参数示例

```json
{
  "bk_biz_id": 2,
  "page": 1,
  "page_size": 20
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

| 字段        | 类型         | 描述          |
|-----------|------------|-------------|
| data      | list[dict] | 计划列表，见下方说明  |
| page      | int        | 页码          |
| page_size | int        | 每页数量        |
| total     | int        | 计划总数        |

#### data[]

| 字段                    | 类型   | 描述                                           |
|-----------------------|------|----------------------------------------------|
| task_id               | int  | 计划 ID                                        |
| name                  | str  | 计划名称                                         |
| task_status           | str  | 启停状态：`enabled`、`disabled`                       |
| deployment_status     | str  | 部署状态：`deploying` 下发中，`success` 成功，`failed` 失败，`outdate` 执行时间已过 |
| creator               | str  | 创建人                                          |
| updated_at            | int  | 更新时间(毫秒)                                     |
| collection_method     | str  | 采集方式                                         |
| collection_type       | str  | 采集类型                                         |
| target_config         | dict | 目标主机，`nodes` 的元素为 `{"bk_host_id": int}`        |
| process_selector      | dict | 进程选择器，不需要选择进程的采集类型没有这个字段或为空                 |
| schedule              | dict | 调度配置，时间均为毫秒时间戳                               |
| collector_config      | dict | 实际生效的采集参数                                    |
| resource_guard_config | dict | 实际生效的资源保护参数                                  |

### 响应参数示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "data": [
      {
        "task_id": 7,
        "task_status": "enabled",
        "deployment_status": "success",
        "creator": "admin",
        "updated_at": 1700000000000,
        "name": "demo-server-nightly",
        "collection_method": "perf",
        "collection_type": "native_cpu",
        "target_config": {
          "node_type": "INSTANCE",
          "nodes": [
            {
              "bk_host_id": 1
            }
          ]
        },
        "schedule": {
          "type": "cron",
          "timezone": "Asia/Shanghai",
          "cron_expression": "0 2 * * *"
        },
        "collector_config": {
          "duration_sec": 30,
          "frequency_hz": 99,
          "stack_unwind": "fp"
        },
        "resource_guard_config": {
          "auto_stop_on_resource_pressure": true,
          "max_disk_usage": 1024,
          "min_mem_level": 100
        },
        "process_selector": {
          "type": "command",
          "config": {
            "match_pattern": "demo-server",
            "enable_dynamic_collection": true
          }
        }
      }
    ],
    "page": 1,
    "page_size": 20,
    "total": 1
  }
}
```

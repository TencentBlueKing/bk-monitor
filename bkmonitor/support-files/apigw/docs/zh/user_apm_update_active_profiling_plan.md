### 功能描述

修改主动 Profiling 计划并重新下发到目标主机。只传要修改的字段，未传的字段保持不变。

`collector_config` 与 `resource_guard_config` 按字段合并到原配置；更换 `collection_type` 时，未传的采集参数使用新类型的默认值。`ips` / `bk_host_ids`、`process_selector`、`schedule` 传入时整体替换。是否下发成功看 `user_apm_list_active_profiling_plans` 的 `deployment_status`。

用个人 token 调用，参数与返回同应用态接口，认证与权限校验见 `user_apm_start_active_profiling`。

### 请求参数

| 字段名                   | 类型        | 是否必选 | 描述 |
|-----------------------|-----------|------|----|
| bk_biz_id             | int       | 是    | 业务ID |
| task_id               | int       | 是    | 计划 ID |
| name                  | str       | 否    | 计划名称，业务内唯一，最长 128 字符 |
| collection_type       | str       | 否    | 采集类型，取值见 `user_apm_start_active_profiling` |
| schedule              | dict      | 否    | 调度配置，见下方说明 |
| ips                   | list[str] | 否    | 目标主机内网 IP，要求同 `user_apm_start_active_profiling` |
| bk_host_ids           | list[int] | 否    | 业务内的目标主机 ID |
| process_selector      | dict      | 否    | 进程选择器，哪些采集类型必传以及字段说明见 `user_apm_start_active_profiling` |
| collector_config      | dict      | 否    | 采集参数，未传字段保持不变，字段说明见 `user_apm_start_active_profiling` |
| resource_guard_config | dict      | 否    | 资源保护参数，未传字段保持不变，字段说明见 `user_apm_start_active_profiling` |

#### schedule

| 字段名                | 类型  | 是否必选 | 描述                                          |
|--------------------|-----|------|---------------------------------------------|
| type               | str | 是    | `once_at` 在指定时间执行一次，`cron` 按周期执行            |
| execute_at         | int | 否    | 执行时间，`once_at` 必传，须晚于当前时间，秒或毫秒时间戳          |
| cron_expression    | str | 否    | 5 段 Cron 表达式，`cron` 必传，如 `0 2 * * *`          |
| effective_start_at | int | 否    | 周期计划的生效开始时间，秒或毫秒时间戳，不传为立即生效                |
| effective_end_at   | int | 否    | 周期计划的生效结束时间，秒或毫秒时间戳，不传为一直有效                |
| timezone           | str | 否    | 执行时间与 Cron 表达式使用的时区，如 `Asia/Shanghai`，默认为平台时区 |

### 请求参数示例

```json
{
  "bk_biz_id": 2,
  "task_id": 7,
  "collector_config": {
    "duration_sec": 60
  }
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

| 字段                    | 类型   | 描述                                           |
|-----------------------|------|----------------------------------------------|
| task_id               | int  | 计划 ID                                        |
| name                  | str  | 计划名称                                         |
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
    "task_id": 7,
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
      "duration_sec": 60,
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
}
```

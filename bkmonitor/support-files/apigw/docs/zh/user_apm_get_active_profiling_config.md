### 功能描述

查询业务是否已开通主动 Profiling，以及各采集类型的默认参数与可选值，用于生成参数表单或在下发前校验参数。

未开通主动采集的业务也可以调用，此时 `enabled` 为 false，要先在 Profiling 页面开通才能采集。采集类型等取值会随平台能力增加，请以返回为准。

用个人 token 调用，参数与返回同应用态接口，认证与权限校验见 `user_apm_start_active_profiling`。

### 请求参数

| 字段名       | 类型  | 是否必选 | 描述   |
|-----------|-----|------|------|
| bk_biz_id | int | 是    | 业务ID |

### 请求参数示例

```json
{
  "bk_biz_id": 2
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

| 字段                         | 类型        | 描述                                              |
|----------------------------|-----------|-------------------------------------------------|
| enabled                    | bool      | 业务是否已开通主动采集                                     |
| collector_config           | dict      | 各采集类型的默认采集参数，键为采集类型                             |
| resource_guard_config      | dict      | 资源保护参数的默认值                                      |
| schedule                   | dict      | 页面新建周期计划时预填的调度配置                                |
| collection_methods         | list[str] | 采集方式                                            |
| collection_types_by_method | dict      | 各采集方式支持的采集类型                                    |
| schedule_types             | list[str] | 执行方式                                            |
| process_selector_types     | list[str] | 进程选择类型                                          |
| stack_unwinds              | list[str] | 栈回溯方式                                           |
| task_statuses              | list[str] | 计划的启停状态                                         |
| deployment_statuses        | list[str] | 计划的部署状态                                         |
| execution_statuses         | list[str] | 执行与主机的状态                                        |
| execution_status_filters   | list[str] | 页面可用于筛选的执行状态                                    |
| diagram_types              | list[str] | 监控页面支持的图表类型。本组接口不返回图表，请用其他接口返回的 `report_url` 打开页面查看 |

### 响应参数示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "collector_config": {
      "native_cpu": {
        "duration_sec": 30,
        "frequency_hz": 99,
        "stack_unwind": "fp"
      },
      "go_cpu": {
        "ip_address": "127.0.0.1",
        "port": 6060,
        "duration_sec": 30
      },
      "go_heap": {
        "ip_address": "127.0.0.1",
        "port": 6060
      }
    },
    "resource_guard_config": {
      "auto_stop_on_resource_pressure": true,
      "max_disk_usage": 1024,
      "min_mem_level": 100
    },
    "schedule": {
      "cron": {
        "cron_expression": "0 * * * *"
      }
    },
    "collection_methods": [
      "perf",
      "golang"
    ],
    "collection_types_by_method": {
      "perf": [
        "native_cpu"
      ],
      "golang": [
        "go_cpu",
        "go_heap"
      ]
    },
    "schedule_types": [
      "immediate",
      "once_at",
      "cron"
    ],
    "process_selector_types": [
      "command",
      "pid_file",
      "pid"
    ],
    "stack_unwinds": [
      "fp",
      "dwarf"
    ],
    "task_statuses": [
      "enabled",
      "disabled"
    ],
    "deployment_statuses": [
      "deploying",
      "success",
      "failed",
      "outdate"
    ],
    "execution_statuses": [
      "running",
      "succeed",
      "partial_succeed",
      "failed",
      "timeout",
      "cancelled",
      "unknown",
      "outdate",
      "parsing"
    ],
    "execution_status_filters": [
      "running",
      "succeed",
      "partial_succeed",
      "failed",
      "timeout",
      "cancelled",
      "unknown",
      "outdate"
    ],
    "diagram_types": [
      "flamegraph",
      "table",
      "callgraph"
    ],
    "enabled": true
  }
}
```

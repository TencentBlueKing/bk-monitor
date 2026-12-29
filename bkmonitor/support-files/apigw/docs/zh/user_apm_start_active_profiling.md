### 功能描述

用个人 token 立即执行一次主动 Profiling 采集，供流水线等外部系统调用，参数与返回同应用态接口 `apm_start_active_profiling`。

调用前业务须已在 Profiling 页面开通主动采集。接口返回执行定位键（`schedule_type`、`scheduled_at`、`task_id`）与目标主机，后续用 `user_apm_query_active_profiling_result` 轮询状态和查看结果，用 `user_apm_export_active_profiling_result` 导出 pprof。

**后续查询与导出必须原样带上返回的 `task_id`**：同一业务可能在同一毫秒下发多次立即执行（如多条流水线并发触发），只按 `scheduled_at` 定位可能查到另一次执行的状态或结果。

推荐只保存 `execution_id`：它就是这次执行的 `task_id`，查询与导出传 `bk_biz_id` 和 `execution_id` 即可定位，不用再传 `schedule_type`、`scheduled_at`、`task_id`。`report_url` 是监控页面上这次采集的结果链接，下发后就能打开，查看时要登录并有该业务的「业务访问」权限；采集数据超过 Profiling 数据保留期后，页面会提示结果已过期。

#### 认证与权限

- 必须通过 API 网关的用户认证，支持个人 token：请求头带 `Authorization: Bearer <个人 token>`，不要同时带 `X-Bkapi-Authorization`。申请 token 时授权范围要包含本接口；多租户环境还要带 `X-Bk-Tenant-Id`，与 token 所属租户一致。
- token 所属用户须有该业务的「业务访问」权限，与 Profiling 页面一致，没有权限时返回错误码 `9900403`；采集记录的创建人为该用户。
- token 过期或撤销后调用会失败，由使用方自行续期。在流水线中使用时放进凭据，不要写在脚本或普通变量里。

### 请求参数

| 字段名                   | 类型        | 是否必选 | 描述                                                                                         |
|-----------------------|-----------|------|--------------------------------------------------------------------------------------------|
| bk_biz_id             | int       | 是    | 业务ID                                                                                       |
| collection_type       | str       | 是    | 采集类型：`native_cpu` 为 Perf 采集原生进程 CPU，须传 `process_selector`；`go_cpu` / `go_heap` 拉取 Go pprof 的 CPU / Heap，不传 `process_selector` |
| name                  | str       | 否    | 任务名称，最长 128 字符，默认为 `{采集类型}_{当前时间}`                                                         |
| ips                   | list[str] | 否    | 目标主机内网 IP，在业务内解析；同一 IP 对应多台主机时报错，需改用 `bk_host_ids`。与 `bk_host_ids` 至少传一个                     |
| bk_host_ids           | list[int] | 否    | 业务内的目标主机 ID                                                                                |
| process_selector      | dict      | 否    | 进程选择器，`native_cpu` 必传，见下方说明                                                                 |
| collector_config      | dict      | 否    | 采集参数，未传字段使用默认值，见下方说明                                                                       |
| resource_guard_config | dict      | 否    | 资源保护参数，未传字段使用默认值，见下方说明                                                                     |

#### process_selector

| 字段名    | 类型   | 是否必选 | 描述                                                   |
|--------|------|------|------------------------------------------------------|
| type   | str  | 是    | `command` 按命令行匹配，`pid_file` 读取 PID 文件，`pid` 使用固定 PID |
| config | dict | 是    | 对应类型的配置字段                                            |

config 字段：

| 字段名                       | 类型         | 适用类型     | 描述                                                         |
|---------------------------|------------|----------|------------------------------------------------------------|
| match_pattern             | str        | command  | 进程命令行包含的字符串                                                |
| exclude_pattern           | str        | command  | 排除进程的 RE2 正则（可选）                                           |
| enable_dynamic_collection | bool       | command  | 是否每次执行时重新匹配进程；未传时没有 `host_pids` 即为 true                     |
| host_pids                 | list[dict] | command  | 只采集这些进程，元素为 `{"bk_host_id": int, "pid": int}`，不能与动态匹配同时使用 |
| pid_path                  | str        | pid_file | PID 文件路径，多个用 `;` 分隔                                        |
| pids                      | str        | pid      | 进程 PID，多个用 `;` 分隔                                          |

#### collector_config

| 字段名          | 类型  | 适用类型                | 描述                            |
|--------------|-----|---------------------|-------------------------------|
| duration_sec | int | native_cpu / go_cpu | 采集时长(秒)，最大 300，默认 30          |
| frequency_hz | int | native_cpu          | 采样频率(Hz)，默认 99                |
| stack_unwind | str | native_cpu          | 栈回溯方式，`fp` 或 `dwarf`，默认 `fp`  |
| ip_address   | str | go_cpu / go_heap    | 目标主机上的 pprof 地址，默认 127.0.0.1 |
| port         | int | go_cpu / go_heap    | pprof 端口，默认 6060              |

#### resource_guard_config

| 字段名                            | 类型   | 描述                       |
|--------------------------------|------|--------------------------|
| auto_stop_on_resource_pressure | bool | 资源压力下自动停止，默认 true        |
| max_disk_usage                 | int  | 采集临时文件最大占用(MB)，默认 1024   |
| min_mem_level                  | int  | 可用内存低于该值(MB)时停止，默认 100    |

### 请求参数示例

```json
{
  "bk_biz_id": 2,
  "collection_type": "native_cpu",
  "ips": ["127.0.0.1"],
  "process_selector": {
    "type": "command",
    "config": {
      "match_pattern": "demo-server"
    }
  },
  "collector_config": {
    "duration_sec": 30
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

| 字段               | 类型         | 描述                                         |
|------------------|------------|--------------------------------------------|
| execution_id     | int        | 执行 ID，后续查询与导出只传它和 `bk_biz_id` 即可。下发时已同步写入执行记录，正常情况下必有值；只有监控后台滚动升级期间可能为 null，此时采集已下发，不要重新下发，改用 `schedule_type` 与 `scheduled_at` 查询 |
| report_url       | str        | 监控页面上这次采集的结果链接，列出全部目标主机                   |
| schedule_type    | str        | 执行方式，固定为 `immediate`                       |
| scheduled_at     | int        | 计划执行时间(毫秒)；不用 `execution_id` 定位时，后续查询与导出须原样传入 |
| task_id          | int        | 与 `execution_id` 相同；不用 `execution_id` 定位时，后续查询与导出必须原样传入，用于区分同一毫秒的多次执行 |
| name             | str        | 任务名称                                       |
| collection_type  | str        | 采集类型                                       |
| collector_config | dict       | 实际生效的采集参数                                  |
| hosts            | list[dict] | 目标主机，元素为 `{"bk_host_id": int, "ip": str}`，ip 为执行记录使用的主内网 IP |

### 响应参数示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "execution_id": 31,
    "report_url": "https://bkmonitor.example.com/?bizId=2#/trace/profiling-explore?profiling=...",
    "schedule_type": "immediate",
    "scheduled_at": 1700000000000,
    "task_id": 31,
    "name": "native_cpu_20231115063320",
    "collection_type": "native_cpu",
    "collector_config": {
      "duration_sec": 30,
      "frequency_hz": 99,
      "stack_unwind": "fp"
    },
    "hosts": [
      {"bk_host_id": 1, "ip": "127.0.0.1"}
    ]
  }
}
```

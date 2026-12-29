### 功能描述

查询业务在一段时间内的主动 Profiling 执行，按计划执行时间倒序，一次执行一行。

用返回的 `execution_id` 调用 `user_apm_query_active_profiling_result` 查看状态与结果，或调用 `user_apm_export_active_profiling_result` 导出 pprof。传 `task_id` 时只返回该计划的执行，包含在监控页面上从该计划点「立即执行」触发的执行；不传时返回全部执行，包含立即执行。

用个人 token 调用，参数与返回同应用态接口，认证与权限校验见 `user_apm_start_active_profiling`。

### 请求参数

| 字段名        | 类型  | 是否必选 | 描述                     |
|------------|-----|------|------------------------|
| bk_biz_id  | int | 是    | 业务ID                   |
| start_time | int | 是    | 计划执行时间的开始，秒或毫秒时间戳      |
| end_time   | int | 是    | 计划执行时间的结束，秒或毫秒时间戳      |
| task_id    | int | 否    | 计划 ID，只看该计划的执行          |
| offset     | int | 否    | 偏移，默认 0                |
| limit      | int | 否    | 每页数量，最大 100，默认 20      |

### 请求参数示例

```json
{
  "bk_biz_id": 2,
  "task_id": 7,
  "start_time": 1700000000000,
  "end_time": 1700086400000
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

| 字段     | 类型         | 描述                                  |
|--------|------------|-------------------------------------|
| data   | list[dict] | 执行列表，见下方说明                          |
| offset | int        | 偏移                                  |
| limit  | int        | 每页数量                                |
| total  | int        | 执行总数；后台汇总落后时可能为 null，此时按本页是否取满判断有没有下一页 |

#### data[]

| 字段                | 类型         | 描述                                                       |
|-------------------|------------|----------------------------------------------------------|
| execution_id      | int        | 执行 ID；计划执行的记录由后台按上报的 Event 生成，还没生成时为 null，稍后再查           |
| id                | int        | 与 `execution_id` 相同                                        |
| task_id           | int        | 计划 ID，立即执行没有这个字段                                         |
| task_name         | str        | 任务名称                                                     |
| schedule_type     | str        | 执行方式：`immediate`、`once_at`、`cron`                           |
| scheduled_at      | int        | 计划执行时间(毫秒)                                               |
| collection_method | str        | 采集方式                                                     |
| collection_type   | str        | 采集类型                                                     |
| creator           | str        | 创建人                                                      |
| started_at        | int        | 开始时间(毫秒)，未开始时为 null                                     |
| finished_at       | int        | 结束时间(毫秒)，未结束时为 null                                     |
| duration_ms       | int        | 采集时长(毫秒)，Go Heap 等即时快照为 null                             |
| execution_status  | str        | 执行状态，取值见 `user_apm_query_active_profiling_result`                |
| status_summary    | dict       | 各状态的主机数                                                  |
| target_count      | int        | 主机数                                                      |
| hosts             | list[dict] | 目标主机，元素为 `{"bk_host_id": int, "ip": str}`                  |

### 响应参数示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "offset": 0,
    "limit": 20,
    "total": 1,
    "data": [
      {
        "execution_id": 40,
        "id": 40,
        "task_id": 7,
        "task_name": "demo-server-nightly",
        "schedule_type": "cron",
        "scheduled_at": 1700000000000,
        "collection_method": "perf",
        "collection_type": "native_cpu",
        "creator": "admin",
        "started_at": 1700000001000,
        "finished_at": 1700000031000,
        "duration_ms": 30000,
        "execution_status": "succeed",
        "status_summary": {
          "succeed": 1
        },
        "target_count": 1,
        "hosts": [
          {
            "bk_host_id": 1,
            "ip": "127.0.0.1"
          }
        ]
      }
    ]
  }
}
```

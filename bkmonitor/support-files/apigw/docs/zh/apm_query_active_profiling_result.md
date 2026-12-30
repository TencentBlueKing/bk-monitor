### 功能描述

查询主动 Profiling 单次执行，可直接用于轮询。

- 返回执行状态 `execution_status` 与全部主机的状态、失败原因。
- 传 `bk_host_id` 或 `ip` 且该主机成功结束采集、数据已入库时，`result` 为该主机采集结果的函数 TopN；其余情况 `result` 为 null。
- **必须带上 `apm_start_active_profiling` 返回的 `task_id`**：同一业务同一毫秒可能有多次立即执行，不带 `task_id` 时只按 `scheduled_at` 定位，并发下发时可能查到另一次执行。
- 操作人与权限校验同 `apm_start_active_profiling`，应用由多人共用时必须带操作人。
- 本 API 只下发立即执行；`once_at` / `cron` 执行由计划触发（本 API 不创建计划），查询时需要计划的执行方式、计划执行时间与计划 ID。

#### 轮询方式

按指定主机的 `hosts[].status` 判断下一步：

| 主机状态                           | 含义                         | 下一步                                       |
|--------------------------------|----------------------------|-------------------------------------------|
| `running`                      | 采集中，或采集前正在升级 bkmonitorbeat    | 继续轮询                                      |
| `parsing`                      | 采集已结束，处于入库等待窗口（结束后 30 秒内显示该状态），此时查不到结果 | 继续轮询，`result` 为 null                      |
| `succeed` / `partial_succeed`  | 采集成功                       | `result.data_types` 非空时读取 `result`，或调用 `apm_export_active_profiling_result` 导出；为空时见下方说明 |
| `failed` / `timeout` / `cancelled` / `unknown` | 采集未成功                | 终止轮询，原因见 `error_type` 与 `message`               |
| `outdate`                      | 结果已超过 Profiling 数据保留期       | 终止轮询，数据已不可查                               |

建议轮询间隔不小于 5 秒，并按采集时长设置整体超时。主机需要先升级 bkmonitorbeat 时，升级最多等待 10 分钟，整体超时要相应加长。

`parsing` 只是采集结束后 30 秒内的展示状态，不保证此后数据一定已入库。主机状态已是 `succeed` / `partial_succeed`、但数据仍未入库时，`result` 只有以下三个字段：

```text
{"host": {...}, "data_types": [], "items": []}
```

此时请继续轮询，直到 `result.data_types` 非空或达到整体超时；不要立即导出，也不要立即判定本次没有采到样本。达到整体超时仍为空，只能说明截止时还没有查到结果，可能是没有采到样本，也可能是入库延迟，由调用方决定如何处理。

#### 返回「执行记录不存在」时

- 立即执行：执行记录在 `apm_start_active_profiling` 返回前已同步写入，带着它返回的 `task_id` 仍查不到，说明请求参数有误，不要重试。
- `once_at` / `cron` 执行：执行记录由后台按上报的 Event 异步生成，生成落后或 Event 查询失败时可能暂时查不到，可在整体超时内重试。

#### 已知限制

采集样本按计划执行时间、主机与 `task_id` 定位，不区分执行方式。同一毫秒、同一主机上，计划 ID 与某次立即执行的 ID 恰好相同时，两次采集的样本无法区分（极少见）。

### 请求参数

| 字段名           | 类型  | 是否必选 | 描述                                                                 |
|---------------|-----|------|--------------------------------------------------------------------|
| bk_biz_id     | int | 是    | 业务ID                                                               |
| schedule_type | str | 是    | 执行方式：`immediate`、`once_at`、`cron`；立即执行原样取自 `apm_start_active_profiling` 的返回 |
| scheduled_at  | int | 是    | 执行定位键，即计划执行时间(毫秒)；立即执行原样取自 `apm_start_active_profiling` 的返回       |
| task_id       | int | 否    | 立即执行为 `apm_start_active_profiling` 返回的 `task_id`，API 调用必须传入以避免并发下发时定位错误；`once_at` / `cron` 执行为计划 ID，必传 |
| bk_host_id    | int | 否    | 要查看结果的主机 ID                                                        |
| ip            | str | 否    | 要查看结果的主机 IP，取返回的 `hosts[].ip`                                       |
| data_type     | str | 否    | 采样类型，如 `cpu/nanoseconds`、`inuse_space/bytes`，默认取第一个可用类型                |
| pid           | int | 否    | 进程 PID，取自 `hosts[].processes`，只看该进程；多进程的 Perf 采集默认合并全部进程                 |
| sort_by       | str | 否    | 排序字段：`self` 为函数自身耗用，`total` 含被调用函数，默认 `self`                          |
| limit         | int | 否    | 返回的函数数，最大 500，默认 50                                                 |

`data_type`、`pid`、`sort_by`、`limit` 只在指定主机时生效。

### 请求参数示例

```json
{
  "bk_biz_id": 2,
  "schedule_type": "immediate",
  "scheduled_at": 1700000000000,
  "task_id": 31,
  "ip": "127.0.0.1"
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

| 字段               | 类型         | 描述                                                                               |
|------------------|------------|----------------------------------------------------------------------------------|
| id               | int        | 执行记录 ID，立即执行时与 `task_id` 相同；执行记录尚未生成、按上报的 Event 回查时为 null              |
| task_id          | int        | 计划执行时为计划 ID；立即执行只在按 Event 回查时返回（即传入的 `task_id`）                          |
| source_task_id   | int        | 从页面计划「立即执行」时的触发计划 ID，其余情况不返回                                              |
| task_name        | str        | 任务名称                                                                             |
| schedule_type    | str        | 执行方式                                                                             |
| scheduled_at     | int        | 计划执行时间(毫秒)                                                                       |
| collection_method | str       | 采集方式                                                                             |
| collection_type  | str        | 采集类型                                                                             |
| creator          | str        | 创建人                                                                              |
| started_at       | int        | 开始时间(毫秒)，未开始时为 null                                                             |
| finished_at      | int        | 结束时间(毫秒)，未结束时为 null                                                             |
| duration_ms      | int        | 采集时长(毫秒)                                                                         |
| execution_status | str        | 执行状态：`running`、`succeed`、`partial_succeed`、`failed`、`timeout`、`cancelled`、`unknown`、`outdate` |
| status_summary   | dict       | 各状态的主机数                                                                          |
| total_hosts      | int        | 主机数                                                                              |
| config           | dict       | 本次执行的采集配置                                                                        |
| hosts            | list[dict] | 全部主机，见下方说明                                                                       |
| result           | dict       | 指定主机的采集结果，见下方说明；未指定主机或主机不是 `succeed` / `partial_succeed` 时为 null                     |

#### hosts

| 字段          | 类型         | 描述                                                     |
|-------------|------------|--------------------------------------------------------|
| bk_host_id  | int        | 主机 ID                                                  |
| ip          | str        | 主内网 IP                                                 |
| status      | str        | 主机状态，取值与含义见上方「轮询方式」                                    |
| error_type  | str        | 失败类型，如 `dispatch_failed`（采集作业下发失败）、`upgrade_failed`（采集前升级 bkmonitorbeat 失败，原因见 `message`） |
| message     | str        | 执行信息或失败原因                                              |
| processes   | list[dict] | 本次采集到的进程，元素含 `process_name`、`pid`                      |
| started_at  | int        | 开始时间(毫秒)                                               |
| finished_at | int        | 结束时间(毫秒)                                               |
| duration_ms | int        | 采集时长(毫秒)，Go Heap 等即时快照为 null                             |

#### result

| 字段             | 类型         | 描述                                                         |
|----------------|------------|------------------------------------------------------------|
| host           | dict       | 主机摘要：`bk_host_id`、`ip`、`status`、`started_at`、`finished_at`、`processes` |
| data_types     | list[str]  | 本次采集包含的全部采样类型；为空表示暂未查到样本，可能仍在入库，处理方式见「轮询方式」              |
| data_type      | str        | 本次返回的采样类型                                                  |
| unit           | str        | 数值单位                                                       |
| total          | int        | 全部样本的总量                                                    |
| sort_by        | str        | 排序字段                                                       |
| function_count | int        | 函数总数                                                       |
| truncated      | bool       | 是否因 `limit` 截断                                             |
| items          | list[dict] | 函数 TopN，元素含 `name`、`self`、`self_percent`、`total`、`total_percent`；同名函数来自不同文件时带 `id` |
| pid            | int        | 传了 `pid` 时返回                                               |

### 响应参数示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "id": 31,
    "task_name": "native_cpu_20231115063320",
    "schedule_type": "immediate",
    "scheduled_at": 1700000000000,
    "collection_method": "perf",
    "collection_type": "native_cpu",
    "creator": "admin",
    "started_at": 1700000001000,
    "finished_at": 1700000031000,
    "duration_ms": 30000,
    "execution_status": "succeed",
    "status_summary": {"succeed": 1},
    "total_hosts": 1,
    "config": {},
    "hosts": [
      {
        "bk_host_id": 1,
        "ip": "127.0.0.1",
        "status": "succeed",
        "error_type": "",
        "message": "采集成功",
        "processes": [{"process_name": "demo-server", "pid": 1234}],
        "started_at": 1700000001000,
        "finished_at": 1700000031000,
        "duration_ms": 30000
      }
    ],
    "result": {
      "host": {
        "bk_host_id": 1,
        "ip": "127.0.0.1",
        "status": "succeed",
        "started_at": 1700000001000,
        "finished_at": 1700000031000,
        "processes": [{"process_name": "demo-server", "pid": 1234}]
      },
      "data_types": ["cpu/nanoseconds"],
      "data_type": "cpu/nanoseconds",
      "unit": "nanoseconds",
      "total": 1000,
      "sort_by": "self",
      "function_count": 2,
      "truncated": false,
      "items": [
        {"name": "main.work", "self": 800, "self_percent": 80.0, "total": 900, "total_percent": 90.0},
        {"name": "main.main", "self": 200, "self_percent": 20.0, "total": 1000, "total_percent": 100.0}
      ]
    }
  }
}
```

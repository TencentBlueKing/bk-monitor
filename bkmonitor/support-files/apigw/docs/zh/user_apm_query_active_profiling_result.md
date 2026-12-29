### 功能描述

用个人 token 查询主动 Profiling 单次执行，可直接用于轮询，参数与返回同应用态接口 `apm_query_active_profiling_result`。

- 返回执行状态 `execution_status` 与全部主机的状态、失败原因。
- 传 `bk_host_id` 或 `ip` 且该主机成功结束采集、数据已入库时，`result` 为该主机采集结果的函数 TopN；其余情况 `result` 为 null。
- 推荐传 `bk_biz_id` 和 `execution_id` 定位一次执行。原来的定位键（`schedule_type`、`scheduled_at`、`task_id`）仍可用，**此时必须带上 `task_id`**：同一业务同一毫秒可能有多次立即执行，不带 `task_id` 时只按 `scheduled_at` 定位，并发下发时可能查到另一次执行。
- 返回 `ready`、`terminal`，直接告诉调用方数据能不能取、还要不要等，见「轮询方式」。
- 认证与权限校验同 `user_apm_start_active_profiling`。
- `once_at` / `cron` 执行由计划触发，用 `user_apm_list_active_profiling_executions` 按计划查到 `execution_id` 后再查询。

#### 轮询方式

轮询到 `terminal` 为 true 时停止，再对 `hosts[].ready` 为 true 的主机取结果或导出 pprof。两个字段在每台主机和整次执行上各有一份：

| 字段         | `hosts[]` 中的含义                                             | 整次执行的含义                              |
|------------|------------------------------------------------------------|--------------------------------------|
| `ready`    | 该主机的数据已入库，可以查结果和导出                                         | 全部主机都已 `ready`；有主机失败时一直为 false      |
| `terminal` | 不用再等该主机：已 `ready`、采集未成功，或采集成功后 5 分钟仍查不到数据                  | 全部主机都已 `terminal`                      |

`hosts[].status` 说明主机处于哪个阶段：

| 主机状态                           | 含义                         | 下一步                                       |
|--------------------------------|----------------------------|-------------------------------------------|
| `running`                      | 采集中                        | 继续轮询                                      |
| `parsing`                      | 采集已结束，处于入库等待窗口（结束后 30 秒内显示该状态），此时查不到结果 | 继续轮询，`result` 为 null                      |
| `succeed` / `partial_succeed`  | 采集成功                       | `result.data_types` 非空时读取 `result`，或调用 `user_apm_export_active_profiling_result` 导出；为空时见下方说明 |
| `failed` / `timeout` / `cancelled` / `unknown` | 采集未成功                | 终止轮询，原因见 `error_type` 与 `message`               |
| `outdate`                      | 结果已超过 Profiling 数据保留期       | 终止轮询，数据已不可查                               |

建议轮询间隔不小于 5 秒，并按采集时长设置整体超时。

`parsing` 只是采集结束后 30 秒内的展示状态，不保证此后数据一定已入库。主机状态已是 `succeed` / `partial_succeed`、但数据仍未入库时，`result` 只有以下三个字段：

```text
{"host": {...}, "data_types": [], "items": []}
```

此时该主机的 `ready` 为 false，请继续轮询，不要立即导出。采集结束后 5 分钟仍查不到数据，`terminal` 会变为 true，不用再等。采集端没有采到样本时上报的是 `failed`（`error_type` 为 `empty_profile`），所以这种情况是数据没有入库，不是没有采到样本。

#### 返回「执行记录不存在」时

- 立即执行：执行记录在 `user_apm_start_active_profiling` 返回前已同步写入，带着它返回的 `execution_id` 或 `task_id` 仍查不到，说明请求参数有误，不要重试。
- `once_at` / `cron` 执行：执行记录由后台按上报的 Event 异步生成，生成落后或 Event 查询失败时可能暂时查不到，可在整体超时内重试。传 `execution_id` 时执行记录已经生成，仍查不到说明参数有误。

#### 已知限制

采集样本按计划执行时间、主机与 `task_id` 定位，不区分执行方式。同一毫秒、同一主机上，计划 ID 与某次立即执行的 ID 恰好相同时，两次采集的样本无法区分（极少见）。

### 请求参数

| 字段名           | 类型  | 是否必选 | 描述                                                                 |
|---------------|-----|------|--------------------------------------------------------------------|
| bk_biz_id     | int | 是    | 业务ID                                                               |
| execution_id  | int | 否    | 执行 ID，由 `user_apm_start_active_profiling` 或 `user_apm_list_active_profiling_executions` 返回；传入后不用再传下面三个定位字段，同时传了则须与这次执行一致 |
| schedule_type | str | 否    | 不传 `execution_id` 时必传。执行方式：`immediate`、`once_at`、`cron`；立即执行原样取自 `user_apm_start_active_profiling` 的返回 |
| scheduled_at  | int | 否    | 不传 `execution_id` 时必传。执行定位键，即计划执行时间(毫秒)；立即执行原样取自 `user_apm_start_active_profiling` 的返回       |
| task_id       | int | 否    | 不传 `execution_id` 时使用：立即执行为 `user_apm_start_active_profiling` 返回的 `task_id`，必须传入，否则并发下发时可能定位到另一次执行；`once_at` / `cron` 执行为计划 ID，必传 |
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
  "execution_id": 31,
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
| execution_id     | int        | 执行 ID，与 `id` 相同；计划执行的执行记录尚未生成时为 null                                             |
| report_url       | str        | 监控页面上的结果链接：未指定主机时列出这次执行的全部主机，指定主机时直接打开该主机的结果。查看要登录并有该业务的「业务访问」权限，数据超过保留期后提示已过期 |
| ready            | bool       | 全部主机的数据都已入库，见「轮询方式」                                                             |
| terminal         | bool       | 全部主机都不用再等，见「轮询方式」                                                               |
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
| ready       | bool       | 该主机的数据已入库，可以查结果和导出                                     |
| terminal    | bool       | 不用再等该主机                                                |
| status      | str        | 主机状态，取值与含义见上方「轮询方式」                                    |
| error_type  | str        | 失败类型，如 `dispatch_failed`（采集作业下发失败）                         |
| message     | str        | 执行信息或失败原因                                              |
| suggestion  | dict       | 调整采集参数的建议，只在没有采到样本且能估算时返回，见下方说明                         |
| processes   | list[dict] | 本次采集到的进程，元素含 `process_name`、`pid`                      |
| started_at  | int        | 开始时间(毫秒)                                               |
| finished_at | int        | 结束时间(毫秒)                                               |
| duration_ms | int        | 采集时长(毫秒)，Go Heap 等即时快照为 null                             |

#### error_type

程序请按 `error_type` 分类处理，`message` 是给人看的原始信息，文本可能变化。成功、超时与取消的主机 `error_type` 为空。取值会随采集能力增加，遇到表中没有的值按 `collect_failed` 处理。

| 取值                    | 含义                             | 处理建议                         |
|-----------------------|--------------------------------|------------------------------|
| `process_not_found`   | 没有匹配到目标进程，或采集开始前目标进程已全部退出      | 检查进程选择条件和进程是否存活，修正后再下发       |
| `empty_profile`       | 采集正常结束但没有采到样本，多为目标进程太闲         | 有 `suggestion` 时按它调整参数后再下发    |
| `perf_unavailable`    | 主机没有可用的 perf，或权限不足             | 检查 perf 安装与内核权限配置，不要直接重试      |
| `go_endpoint_failed`  | 无法从 Go pprof 端点取到数据            | 检查地址、端口以及 pprof 是否开启，修正后再下发   |
| `memory_limit`        | 主机可用内存低于设定阈值，已停止采集             | 等主机空闲后重试，或调整资源保护参数           |
| `disk_limit`          | 采集临时文件超过设定上限，已停止采集             | 缩短时长、降低频率，或调整资源保护参数          |
| `config_invalid`      | 采集参数取值不合法，如采样频率超过 999          | 修正参数后再下发                     |
| `version_unsupported` | 主机上的采集器版本过低，不支持本次配置            | 升级主机上的 bkmonitorbeat 后再下发     |
| `dispatch_failed`     | 采集作业下发失败                       | 检查主机的 Agent 状态，可以重试          |
| `report_failed`       | 采集结果上报失败                       | 检查主机的 Agent 状态，可以重试          |
| `task_busy`           | 同一计划的上一轮采集仍在进行，本轮已跳过           | 不用处理，或调大计划间隔                 |
| `schedule_expired`    | 计划到达主机时已过执行时间，未采集              | 重新创建执行时间更晚的计划                |
| `processes_exited`    | 只随 `partial_succeed` 出现：部分目标进程在采集前退出 | 已采到的数据可以正常使用                 |
| `collect_failed`      | 其他采集失败                         | 查看 `message`                 |

#### suggestion

目前只有 `native_cpu`（Perf）没有采到样本时返回。

| 字段               | 类型   | 描述                                                         |
|------------------|------|------------------------------------------------------------|
| message          | str  | 估算依据与建议                                                    |
| collector_config | dict | 建议的 `frequency_hz` 与 `duration_sec`，可以直接合并进下一次下发的 `collector_config`；进程太闲、调到上限也采不到时不返回 |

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
    "execution_id": 31,
    "report_url": "https://bkmonitor.example.com/?bizId=2#/trace/profiling-explore?profiling=...",
    "ready": true,
    "terminal": true,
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
        "ready": true,
        "terminal": true,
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

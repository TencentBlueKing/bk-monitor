### 功能描述

用个人 token 将主动 Profiling 单台主机一次采集的结果导出为 gzip 压缩的 pprof 文件，用于流水线归档或 `go tool pprof` 等离线分析，参数与返回同应用态接口 `apm_export_active_profiling_result`。

接口返回限时下载链接，请在 15 分钟内下载并按 `filename` 保存。主机须已成功结束采集且数据已入库：请先用 `user_apm_query_active_profiling_result` 轮询到主机状态为 `succeed` / `partial_succeed` 且 `result.data_types` 非空，再调用导出。主机状态为 `parsing` 时导出会提示数据仍在入库；状态成功但数据尚未入库时导出会提示没有可导出的 Profiling 数据，请继续轮询后重试。

**必须带上 `user_apm_start_active_profiling` 返回的 `task_id`**，否则并发下发时可能导出另一次执行的结果。返回「执行记录不存在」时的重试边界与已知限制，见 `user_apm_query_active_profiling_result` 文档。

认证与权限校验同 `user_apm_start_active_profiling`。

### 请求参数

| 字段名           | 类型  | 是否必选 | 描述                                                                 |
|---------------|-----|------|--------------------------------------------------------------------|
| bk_biz_id     | int | 是    | 业务ID                                                               |
| schedule_type | str | 是    | 执行方式：`immediate`、`once_at`、`cron`；立即执行原样取自 `user_apm_start_active_profiling` 的返回 |
| scheduled_at  | int | 是    | 执行定位键，即计划执行时间(毫秒)；立即执行原样取自 `user_apm_start_active_profiling` 的返回       |
| task_id       | int | 否    | 立即执行为 `user_apm_start_active_profiling` 返回的 `task_id`，API 调用必须传入以避免并发下发时定位错误；`once_at` / `cron` 执行为计划 ID，必传 |
| bk_host_id    | int | 否    | 主机 ID，与 `ip` 至少传一个                                                  |
| ip            | str | 否    | 主机 IP，取 `user_apm_query_active_profiling_result` 返回的 `hosts[].ip`，与 `bk_host_id` 至少传一个 |
| data_type     | str | 否    | 采样类型，如 `cpu/nanoseconds`、`inuse_space/bytes`，默认导出第一个可用类型               |
| pid           | int | 否    | 进程 PID，只导出该进程；多进程的 Perf 采集默认合并全部进程                                  |

### 请求参数示例

```json
{
  "bk_biz_id": 2,
  "schedule_type": "immediate",
  "scheduled_at": 1700000000000,
  "task_id": 31,
  "ip": "127.0.0.1",
  "data_type": "cpu/nanoseconds"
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

| 字段                 | 类型        | 描述                                               |
|--------------------|-----------|--------------------------------------------------|
| download_url       | str       | 限时下载链接，链接本身即访问凭证，请勿外传                            |
| filename           | str       | 文件名                                              |
| size_bytes         | int       | 文件大小(字节)                                         |
| expires_in_seconds | int       | 链接有效秒数                                           |
| data_type          | str       | 本次导出的采样类型                                        |
| data_types         | list[str] | 本次采集包含的全部采样类型                                    |
| host               | dict      | 主机摘要：`bk_host_id`、`ip`、`status`、`started_at`、`finished_at`、`processes` |
| pid                | int       | 传了 `pid` 时返回                                     |

### 响应参数示例

```json
{
  "result": true,
  "code": 200,
  "message": "OK",
  "data": {
    "download_url": "https://bkrepo.example.com/generic/temporary/download/demo/profile-demo.pprof?token=REDACTED",
    "filename": "profile-demo.pprof",
    "size_bytes": 2048,
    "expires_in_seconds": 900,
    "data_type": "cpu/nanoseconds",
    "data_types": ["cpu/nanoseconds"],
    "host": {
      "bk_host_id": 1,
      "ip": "127.0.0.1",
      "status": "succeed",
      "started_at": 1700000001000,
      "finished_at": 1700000031000,
      "processes": [{"process_name": "demo-server", "pid": 1234}]
    }
  }
}
```

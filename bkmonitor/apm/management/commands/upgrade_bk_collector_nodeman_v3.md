# 将 bk-collector 从 NodeMan V2 迁移到 V3

在 **监控 API 容器的 `manage.py` 所在目录**，用同一个 Bash 终端逐步执行。一次处理一个租户，目标为部署策略覆盖的 Proxy 和自定义上报默认主机。不要并发执行。

确认节点管理已设置 V3 默认插件包，支持安装不启动、停机下发配置和 `stop_v2`。在变更窗口内开启并发布 `ENABLE_BK_COLLECTOR_NODEMAN_V3`。开关生效后 V2 订阅不再更新，迁移期间暂停变更上报配置。

## 1. 预演

```bash
read -rp '租户 ID ' TENANT
WORK=$(mktemp -d)
set -o pipefail
COLLECTOR=(python -u manage.py upgrade_bk_collector_nodeman_v3 --bk_tenant_id "${TENANT:?请填写租户 ID}")
"${COLLECTOR[@]}" 2>&1 | tee "$WORK/before.log"
```

核对 `[plan]` 的主机和各场景策略数。`upgrade` 表示待切换，`sub_config` 表示 V3 已运行，只补子配置。`skip` 表示没有策略覆盖，若 V2 仍在运行，先核实主机是否遗漏。

## 2. 预安装并核对配置

```bash
"${COLLECTOR[@]}" --refresh --confirm --prepare_only 2>&1 | tee -a "$WORK/prepare.log"
```

此步刷新策略、安装缺失的 V3 并下发子配置，保留 V2 运行。确认待切换主机均为 `prepared`。清单为空、有 `[missing]`、`[refresh failed]` 或 `FAILED` 时先排查，再重跑本步。

按操作系统、网络单元和安装目录分类抽查主机。**以下检查通过后再停 V2**。

- V2 的 `v2RunDir`、`v2DataDir` 与实际目录一致，`bk-collector.pid` 中的 PID 与监听端口的进程一致。
- 对比两版 `bk-collector.conf`，确认 `output.bkpipe.endpoint` 和 `host_id_path` 一致，GSE 数据通道可用、主机身份文件可读。V3 子配置文件数应与该主机的策略数一致。

## 3. 先切换一台主机

**切换会先停 V2 再启动 V3，期间该主机暂停上报。命令不会自动回退。** 选择已核对配置的待切换主机。

```bash
read -rp '灰度主机 ID（单个正整数） ' HOST_ID
if [[ $HOST_ID =~ ^[1-9][0-9]*$ ]]; then
  "${COLLECTOR[@]}" --bk_host_ids "$HOST_ID" --confirm 2>&1 | tee -a "$WORK/gray.log"
else
  echo '主机 ID 无效，未执行切换'
fi
```

确认 `[result]` 中该主机为 `upgraded`，再登录主机核对。Linux 主机可执行以下命令。

```bash
for pid in $(pgrep -x bk-collector); do readlink -f "/proc/$pid/exe"; done
ss -ltnp | grep bk-collector
curl -fsS 127.0.0.1:4310/metrics | grep -E '^bk_collector_(uptime|receiver_handled_total|exporter_sent_total|exporter_send_failures_total)'
```

确认只有 V3 进程监听上报端口且没有反复重启。有流量时多次查看指标，接收和发送计数应持续增加，发送失败计数不增加。抽查 APM、自定义上报、自定义日志和 PingServer 的新数据。

## 4. 全量切换并复查

灰度验收通过后，切换该租户剩余目标主机。默认每批 1000 台，可用 `--host_batch_size` 调小批次。某批失败后，后续批次暂停。

```bash
"${COLLECTOR[@]}" --confirm 2>&1 | tee -a "$WORK/cutover.log"
"${COLLECTOR[@]}" 2>&1 | tee "$WORK/after.log"
```

对照刷新策略后的 `prepare.log`，确认目标主机均为 `action=sub_config`、`v3=running`，各场景策略数未减少。按第 3 步复核进程、端口和业务数据，将 `$WORK` 下的日志保存到容器外。

## 失败续跑

- **`V2 STOPPED BUT V3 NOT RUNNING`** 表示主机正在断数。立即检查 V3 日志、主机身份文件和端口占用。出现 GSE 跳过停止的警告时，上机确认没有遗留 V2 进程。
- **超时或任务失败**时，按 `workflows` 中的任务 ID 到节点管理核对执行状态。确认任务结束并排除原因后，用原租户、主机范围和批次参数重跑失败步骤。

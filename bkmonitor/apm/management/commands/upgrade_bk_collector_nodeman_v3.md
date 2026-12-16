# BKMonitor bk-collector 迁移操作手册

**bk-collector · NodeMan V2 → V3**　｜　2026-12-14

一次迁移一个租户下 bk-collector 的**全部目标主机**，即 Proxy 与自定义上报默认主机（`CUSTOM_REPORT_DEFAULT_PROXY_IP`）。先安装 V3 但不启动，预下发全部子配置，再停止 V2、拉起 V3。覆盖 APM 平台配置、APM 应用、自定义上报、自定义日志和 PingServer 五类子配置。迁移范围以监控部署策略覆盖的主机为准，节点管理中 V2 在运行但不在任何策略内的主机只列出，不处理。

> **先核对主配置路径，再停 V2。** 正式切换会先停 V2 再拉起 V3，期间该主机不上报数据。V3 主配置中的 GSE 数据通道和主机身份文件由节点管理按部署配置渲染，和 V2 的来源不同。路径不对时 V3 起不来或数据发不出去，命令仍可能报告成功。脚本不会自动回退，切换后的回退流程尚未验证。未完成第 3.2 节的主机核对前，最多做到第 3 步。

## 操作速查

| 阶段 | 追加参数 | 影响与成功标志 |
|---|---|---|
| 1　前置检查 | `--help` | 确认部署包包含命令，核对开关、节点管理能力和部署配置 |
| 2　只读预演 | 不加 `--confirm` | 输出 `[plan]` 和 `dry run only`。核对主机清单、动作和各场景策略数 |
| 3　预安装和预下发 | `--confirm --prepare_only` | **有写入**。安装缺失的 V3 但不启动，下发并核对子配置，原 V2 继续工作。结果为 `prepared` |
| 4　正式切换 | `--confirm` | **会短暂停采**。按主机批次停 V2、拉起 V3，结果为 `upgraded` |
| 5　失败续跑 | 原命令 | 按节点管理中的实际状态续跑，已完成的步骤不重复执行 |
| 6　状态与验收 | 重跑只读命令 | 目标主机均为 `action=sub_config`、`v3=running`，再上机核对端口和收发 |

阶段名只用于阅读，命令不接收位置参数。不加 `--confirm` 时，单独加 `--prepare_only` 或 `--refresh` 仍是只读预演。

## 1　前置检查

### 1.1 确认执行环境

在目标环境的**监控 api 容器**中，进入包含 `manage.py` 的目录（通常是 `/app/code`），使用应用的 Python 环境和 Bash。先确认帮助中包含 `--prepare_only` 和 `--host_batch_size`。如果命令缺失或参数不一致，先核对镜像版本。下列命令分步执行，出现非零退出码时先看报错，不要整篇连续粘贴运行。

```bash
python manage.py upgrade_bk_collector_nodeman_v3 --help
```

在同一个 Bash 会话设置变量。租户 ID 取自监控的租户列表。工作目录用于保存本次变更的输出，容器重建后会丢失，结束后及时转存。重新进入容器时恢复相同变量，续用原目录。

```bash
read -r -p "租户 ID： " TENANT
read -r -p "本次变更工作目录： " WORK
umask 077
mkdir -p -- "$WORK"
printf 'tenant=%s  work=%s\n' "$TENANT" "$WORK"
```

第 3、4 步可能持续较长时间，用 `nohup` 放到后台执行，`-u` 让日志实时写入。日志末尾出现 `[result]` 段即执行结束，`tail` 按 Ctrl-C 退出不影响命令。不指定 `--bk_tenant_id` 时会依次处理全部租户，建议逐个租户执行。

### 1.2 切换前逐项确认

- **开关与变更窗口**　`ENABLE_BK_COLLECTOR_NODEMAN_V3` 已开启并发布。开关打开后 V2 订阅不再更新，切换前新增或修改的配置（新 APM 应用、新自定义上报等）任何主机都收不到。打开开关和执行迁移放在同一个变更窗口。
- **部署策略**　开关打开后，各场景的定时任务约 30 分钟建全 V3 策略。开关打开后立即迁移，或目标主机刚变化时，第 3 步必须带 `--refresh`。不带时命令只按已有策略下发，缺的部分看不出来。
- **NodeMan**　使用监控服务身份核对网关授权。确认节点管理支持 `install_no_start` 和 `stop_v2`，未运行的进程也能下发子配置，`stop_v2` 查不到 V2 运行版本的插件包时回退到默认版本。bk-collector 的 V3 插件包已上传，并设为目标平台的默认版本。权限清单见附录。
- **V2 目录**　节点管理部署配置 `gseDeployConfs[].pluginCustom.v2RunDir`、`v2DataDir` 与主机上 V2 的 run、data 目录一致。在任一 V2 主机上，`<v2RunDir>/bk-collector.pid` 的内容应等于正在运行的 V2 进程 pid。不一致时 `stop_v2` 只取消托管、不停止进程，V3 因端口被占反复重启，再执行 `stop_v2` 也停不掉，只能上机手动停。
- **V3 路径**　V3 主配置中的 GSE 数据通道和主机身份文件路径，由节点管理按 `gseDeployConfs` 和网络单元配置渲染。V2 的路径取自接入点，两者来源不同。旧环境中不同接入点使用不同安装目录时，主机身份文件路径无法按网络单元覆盖。按操作系统、网络单元以及非默认目录安装的主机分类，每类选一台抽查主机，第 3 步后逐台核对。
- **并发**　同一时间只运行一个迁移命令。命令没有迁移锁，并行执行会重复提交节点管理任务。

## 2　只读预演

```bash
python manage.py upgrade_bk_collector_nodeman_v3 --bk_tenant_id "$TENANT" \
  2>&1 | tee "$WORK/before.log"
```

保留第一次的 `before.log`，复查时改用新文件名。`[plan]` 段中每台主机一行，示例中的主机、业务和数量均为示意值。

```text
===== tenant example-tenant
[plan] 3 hosts, {'upgrade': 2, 'skip': 1}
  host=10001 biz=12345 v2=running v3=- policies={'apm_platform': 1, 'apm_application': 40, 'custom_report': 12, 'custom_log': 3, 'ping_server': 1} action=upgrade
  host=10002 biz=12345 v2=- v3=- policies={'apm_platform': 1, 'apm_application': 40, 'custom_report': 12, 'custom_log': 3, 'ping_server': 1} action=upgrade
  host=10003 biz=12345 v2=running v3=- policies={} action=skip no deploy policy covers this host, V3 would run without any sub config
dry run only, add --confirm to execute
```

| 检查字段 | 如何判断 |
|---|---|
| `[plan]` 汇总 | 主机总数和动作分布符合预期。空清单不能当作已完成 |
| `action` | `upgrade` 表示 V3 未运行，将安装、下发、停 V2、拉起 V3。`sub_config` 表示 V3 已运行，只补子配置。`skip` 表示没有策略覆盖，不处理 |
| `policies` | 每台主机各场景的策略数。同类主机（如全部默认上报主机）应一致。数量偏少时检查 `[missing]` 输出，第 3 步加 `--refresh` |
| `v2`、`v3` | 节点管理中的进程记录状态，`-` 表示没有记录。V2 数据未迁移到节点管理时 `v2=-` 不影响迁移。记录是同步快照，与主机实际状态可能有分钟级延迟 |
| `[missing]` | 该场景资源没有建出 V3 策略。先查 worker 日志，或第 3 步加 `--refresh` 重新生成 |
| `action=skip` 且 `v2=running` | V2 在运行但不在任何策略内。确认主机是否仍承担上报，需要时调整 Proxy 或默认上报主机，再加 `--refresh` 重跑 |

## 3　预安装和预下发

> **从本步起会写入。** 此阶段会安装缺失的 V3 但不启动，执行部署策略，把子配置写到停止中的 V3。带 `--refresh` 时还会新建或更新 V3 部署策略。不会停止 V2 或启动 V3。

### 3.1 执行

开关刚打开，或目标主机刚变化时带上 `--refresh`。开关已打开 30 分钟以上且目标主机没有变化时，去掉 `--refresh`。

```bash
nohup python -u manage.py upgrade_bk_collector_nodeman_v3 \
  --bk_tenant_id "$TENANT" --refresh \
  --confirm --prepare_only \
  > "$WORK/prepare.log" 2>&1 &
tail -f "$WORK/prepare.log"
```

- `--refresh` 同步执行各场景的定时下发逻辑，只新建或更新 V3 策略，不更新 V2 订阅。逐条查看 `[refresh failed]` 行，生成失败的资源没有策略，切换后在主机上不再有配置。
- 全新安装 V3 的主机要执行覆盖它的全部策略。策略逐条串行提交，每 `--batch_size` 条暂停 `--batch_interval` 秒，默认耗时约为策略数 ÷ 10 × 30 秒。只处理少量主机时可加大到 `--batch_size 100 --batch_interval 10`。节点管理逐台渲染子配置，单步超时 60 秒，提交过快会导致渲染超时。超时会在核对时发现，重跑只补未下发的部分。
- 核对 `[sub_config] X/Y sub configs already delivered, Z need re-execution ...`。前者是主机上已有的子配置数，后者是最近一次执行未成功下发、或已更新但未成功执行的策略数，这两类都会重新执行。
- 成功时 `[result]` 中每台为 `prepared: V3 stopped with sub configs, V2 not touched`。
- **停在本阶段可以继续保留 V2 运行。** 已安装的 V3 和子配置会保留，正式切换时复用，只补缺失或未成功下发的策略。

### 3.2 在抽查主机核对主配置路径

bk-collector 的子配置模板不含路径变量，路径差异只会出现在主配置。按第 1.2 节列出的抽查主机逐台执行。V2 主配置通常在 `<gse_home>/plugins/etc/bk-collector.conf`，V3 主配置在 V3 插件目录的 `etc/bk-collector.conf`，以主机实际路径为准。

Linux 主机示例。

```bash
read -r -p "V2 主配置绝对路径： " V2_CONF
read -r -p "V3 主配置绝对路径： " V3_CONF
for f in "$V2_CONF" "$V3_CONF"; do
  ep=$(awk '/^output\.bkpipe:/{o=1} o && /^[[:space:]]+endpoint:/{print $2; exit}' "$f")
  hid=$(awk '/^[[:space:]]+host_id_path:/{print $2; exit}' "$f")
  printf '%s\n  endpoint=%s socket=%s\n  host_id_path=%s file=%s\n' "$f" \
    "$ep" "$([ -S "$ep" ] && echo ok || echo MISSING)" \
    "$hid" "$([ -f "$hid" ] && echo ok || echo MISSING)"
done
grep -oE '"[^"]+\*\.conf"' "$V3_CONF" | tr -d '"' | while read -r p; do
  printf '%s  files=%s\n' "$p" "$(ls $p 2>/dev/null | wc -l)"
done
```

| 检查项 | 通过标准 | 不通过的后果 |
|---|---|---|
| `endpoint` | V2、V3 相同，均为 `socket=ok` | V3 正常运行，但数据发不到 GSE。命令结果和进程状态都看不出来 |
| `host_id_path` | V2、V3 相同，均为 `file=ok` | V3 启动即失败，停 V2 后该主机断数 |
| 子配置目录 | 两个目录的 `files` 之和等于该主机 `policies` 的合计 | 子配置未加载，对应的应用和上报在该主机没有配置 |
| 日志、data、pid 目录 | 改为 V3 插件目录，属于预期 | 切换后到 V3 日志目录查看日志 |

前两项不通过时，先由节点管理修正部署配置并重新渲染 V3 主配置，复核通过后再进入第 4 步。

同时检查遗留进程。此时 V3 尚未启动，应只有一个 V2 进程，且监听端口的进程 pid 等于 `<v2RunDir>/bk-collector.pid` 的内容。

```bash
for p in $(pgrep -x bk-collector); do echo "pid=$p exe=$(readlink -f /proc/$p/exe)"; done
ss -ltnp | grep bk-collector
```

有多个 V2 进程，或监听端口的进程不是 pid 文件中的进程，说明存在不受托管的遗留进程。V2 的 `stop.sh` 只匹配 `plugins/bin/` 下的进程，停不掉它。人工确认后处理，再进入第 4 步。

需要核对子配置内容时，按策略对比 V2、V3 的子配置。两侧文件名格式不同，按 token 或数据 ID 对应，不按文件名。开关打开后 V2 订阅不再更新，V2 文件可能是旧的，差异要结合配置变更时间判断。

## 4　正式切换

> **确认变更窗口已开始。** 每批主机从 `stop_v2` 完成到 `start` 完成之间不上报数据。`--host_batch_size` 控制每批主机数，同时也是失败时的影响范围。某批有失败时，后续批次和后续租户都不再执行。

### 4.1 灰度

先选一台已完成第 3.2 节核对的主机切换，按第 6 节上机核对。通过后再用 `--bk_host_ids` 指定少量主机，逐台核对。

```bash
read -r -p "灰度主机 ID（逗号分隔）： " HOSTS
nohup python -u manage.py upgrade_bk_collector_nodeman_v3 \
  --bk_tenant_id "$TENANT" --bk_host_ids "$HOSTS" \
  --confirm > "$WORK/cutover-gray.log" 2>&1 &
tail -f "$WORK/cutover-gray.log"
```

### 4.2 全量

```bash
nohup python -u manage.py upgrade_bk_collector_nodeman_v3 \
  --bk_tenant_id "$TENANT" --confirm \
  > "$WORK/cutover.log" 2>&1 &
tail -f "$WORK/cutover.log"
```

默认每批 1000 台，目标主机通常在一批内完成，覆盖同一部署策略的主机不会被拆到不同批次。该数量已与节点管理确认。每批依次执行以下步骤，每步输出提交的任务 ID 和成功台数，如 `[stop_v2] workflow <任务 ID>, hosts: [...]`、`[stop_v2] success, succeeded n/n`。

1. 没有 V3 进程的主机调用 `install_no_start`，安装 V3 但不启动。
2. 核对子配置，只执行缺失或未成功下发的策略。
3. `stop_v2` 停止 V2。节点管理直接向 GSE 查询 V2 进程，GSE 报告未运行时直接结束。
4. `start` 拉起 V3，确认节点管理记录为 `running` 且 `auto_start=true`。

`[result]` 中每台主机一行，示例值均为示意。

```text
[result] 2 hosts, {'upgrade': 2}
  host=10001 biz=12345 v2=stopped v3=running policies={...} action=upgrade upgraded: V2 stopped, V3 started
  host=10002 biz=12345 v2=- v3=running policies={...} action=upgrade upgraded: V2 stopped, V3 started WARN: GSE reported V2 not running and stop_v2 skipped stopping, check on the host that no unmanaged V2 process holds the ports
```

| 结果 | 含义与处理 |
|---|---|
| `upgraded: V2 stopped, V3 started` | 切换完成，按第 6 节上机核对 |
| `... WARN: GSE reported V2 not running ...` | `stop_v2` 因 GSE 报告 V2 未运行而跳过停止。V2 确实已停（如重跑）时可忽略，否则可能是不受托管的遗留进程占着端口，上机确认 |
| `sub configs ensured` | V3 已运行，子配置齐全 |
| `FAILED: ...` | 该步骤失败，按第 7 节处理后用原命令重跑 |
| `FAILED: V2 STOPPED BUT V3 NOT RUNNING, ...` | **该主机正在断数**，尽快处理后重跑 |
| `not executed: previous host batch failed ...` | 前一批有失败，本批未执行，重跑时继续 |

失败主机在行末附 `[last confirmed: <步骤>; workflows: <步骤>=<任务 ID>, ...]`，用于在节点管理页面核实实际状态。有失败时最后一行是 `CommandError: N hosts failed, fix the errors above and run again to resume`。

## 5　失败续跑

处理失败原因后，**原样重跑失败时的命令**，保留原租户、主机和分批参数。所有步骤都按节点管理中的实际状态续跑，已完成的部分不会重复执行。

| 失败位置 | 重跑时的行为 |
|---|---|
| 查询接口临时报错（502、504、节点管理重启） | 查询类接口自动重试 4 次，约 100 秒，日志以 `[retry n/4]` 开头。仍失败时当前批次中断并输出结果，后续批次不执行 |
| `install_no_start` | 只安装仍没有 V3 进程的主机 |
| 子配置未就绪 | 只执行主机上仍缺少、最近一次执行未成功下发，或已更新但未成功执行的策略 |
| `stop_v2` | V2 保持运行，重新停止。V2 已停时节点管理直接结束 |
| `start`（V2 已停） | 断数状态。`stop_v2` 直接结束，再次拉起 V3 |
| 等待任务超时 | 超时只停止等待，节点管理任务仍在执行。先在节点管理页面确认任务结束，再重跑 |
| 某批失败、后续批次未执行 | 已完成的主机只核对子配置，失败主机从失败步骤续跑，未执行的主机从头开始 |

## 6　状态核验与业务验收

正式切换结束后，再做一次只读预演。使用新文件名，保留迁移前的输出。

```bash
python manage.py upgrade_bk_collector_nodeman_v3 --bk_tenant_id "$TENANT" \
  2>&1 | tee "$WORK/after.log"
```

目标主机应均为 `action=sub_config`、`v3=running`，`v2` 为 `stopped`、`unregister` 或 `-`。节点管理中的进程状态是同步快照，V3 反复重启时命令仍可能报告成功。**切换后以主机上的检查为准。**

```bash
# 进程：应只剩 V3 进程，可执行文件在 V3 插件目录的 bin/ 下
for p in $(pgrep -x bk-collector); do echo "pid=$p start=$(ps -o lstart= -p $p) exe=$(readlink -f /proc/$p/exe)"; done

# 端口：4317、4318、10205 等端口应由 V3 进程监听
ss -ltnp | grep bk-collector

# 重启：同一分钟内反复出现启动日志说明在反复重启，日志目录取 V3 主配置的 path.logs
grep -a "register 'skywalking' component" <V3 日志目录>/bk-collector.log | tail -5

# 收发：receiver、exporter 计数持续增长，发送失败为 0
curl -s 127.0.0.1:4310/metrics | grep -E "^bk_collector_(uptime|receiver_handled_total|exporter_sent_total|exporter_send_failures_total)"
```

| 验收对象 | 通过标准 |
|---|---|
| 主机清单 | `after.log` 与 `before.log` 的目标主机一致，各场景策略数不减少，没有 `FAILED` 和 `[missing]` |
| 进程与端口 | 只剩 V3 进程，端口由 V3 监听，启动日志没有反复出现 |
| 收发 | `receiver_handled_total`、`exporter_sent_total` 持续增长，`exporter_send_failures_total` 不增长 |
| 业务数据 | 抽查 APM 应用、自定义上报、自定义日志和 PingServer 拨测，切换后持续有数据 |
| 留档 | 保存命令版本、时间窗口、前后输出、各步骤任务 ID 和核对结论。未验证项明确标出 |

## 7　异常处理

| 现象 | 操作 |
|---|---|
| `ENABLE_BK_COLLECTOR_NODEMAN_V3 is disabled` | 开关未开启，bk-collector 仍由 V2 下发。按第 1.2 节开启并发布后再执行 |
| `V2 STOPPED BUT V3 NOT RUNNING` | 该主机正在断数。上机查看 V3 日志和端口占用，排除原因后原命令重跑。`stop_v2` 会直接结束，再次拉起 V3 |
| `V3 process is ... after start, check whether V2 process still holds the ports` | V2 或遗留进程仍占端口。上机核对 `v2RunDir` 和遗留进程，手动停掉后重跑 |
| `V2 process is still ... after stop_v2, V3 not started` | V2 未停止，未拉起 V3。核对 `v2RunDir` 和停止任务，处理后重跑 |
| `sub config not ready: ...` | 策略渲染失败或超时。在节点管理查看对应策略任务，排除原因后重跑，只补未下发的策略 |
| `<步骤> submit failed`、`<步骤> workflow ... failed` | 查看节点管理中对应任务和主机的失败原因。`install_no_start` 报参数错误时，多为节点管理中主机信息不完整（节点代际或操作系统为空） |
| `[missing] ...` | 该资源没有 V3 策略。查 worker 日志，或加 `--refresh` 重新生成 |
| `[refresh failed] ...` | 该资源配置生成失败。修复数据后再加 `--refresh` 执行 |
| `[retry n/4]` 后退出、`interrupted after <步骤>` | 节点管理接口不可用。等节点管理恢复后原命令重跑 |
| `[<步骤>] timeout, unfinished workflows` | 超时不代表任务已停止。先在节点管理确认任务结束，再重跑 |
| 命令报成功但 V3 反复重启 | 按第 6 节上机核对。常见原因是遗留进程占端口，或 `host_id_path` 指向的文件不存在 |
| V3 运行正常但没有数据 | 核对 V3 主配置的 `endpoint` 是否为 GSE 实际的数据通道 |

## 附录　参数与接口权限

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--bk_tenant_id` | 全部租户 | 只处理该租户 |
| `--bk_host_ids` | 策略覆盖的全部主机 | 逗号分隔的主机 ID，用于灰度，需同时指定 `--bk_tenant_id` |
| `--confirm` | 关闭 | 打开后才执行，否则只打印计划 |
| `--prepare_only` | 关闭 | 配合 `--confirm`，只安装 V3 并下发子配置，V2 保持运行、V3 保持停止 |
| `--refresh` | 关闭 | 执行前同步执行各场景的下发逻辑，新建或更新 V3 策略。只读预演时跳过 |
| `--host_batch_size` | 1000 | 每批切换的主机数，0 表示全部主机一批 |
| `--batch_size` | 10 | 每执行多少条部署策略暂停一次，0 表示不暂停 |
| `--batch_interval` | 30 | 部署策略每批之间暂停的秒数 |
| `--timeout` | 900 | 每一步等待节点管理任务结束的最长秒数 |

以下请求由监控应用身份发起。核对网关资源授权，预演通过不能证明写接口已获授权。

| 用途 | 接口 |
|---|---|
| V3 进程 | `/api/v3/process/list`、`/api/v3/process/list_v2` |
| V3 插件操作 | `/api/v3/plugin/install_no_start`、`/api/v3/plugin/stop_v2`、`/api/v3/plugin/start` |
| V3 部署策略 | `/api/v3/deploy_policy/list`、`/api/v3/deploy_policy/create`、`/api/v3/deploy_policy/update`、`/api/v3/deploy_policy/execute`、`/api/v3/topo/host/list` |
| V3 任务和配置回读 | `/api/v3/deploy_policy/workflow/list`、`/api/v3/plugin/workflow/list`、`/api/v3/plugin/workflow/operation/list`、`/api/v3/plugin/list_config_files` |

[命令入口](./upgrade_bk_collector_nodeman_v3.py) · [部署策略](../../../metadata/models/bk_collector.py) · [节点管理接口](../../../api/node_man_v3/default.py)

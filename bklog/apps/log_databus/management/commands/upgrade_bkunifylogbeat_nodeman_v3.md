# BKLog 日志采集器迁移操作手册

**bkunifylogbeat · NodeMan V2 → V3**　｜　关联变更 [BKLog #13804](https://github.com/TencentBlueKing/bk-monitor/pull/13804)　｜　2026-12-14

一次迁移一个租户下的**整个业务**。保留原采集项和 DataID，将 V2 订阅管理的采集配置交给 V3 部署策略。覆盖行日志、段日志、Windows 事件日志、Redis 慢日志、Syslog 和 Kafka。以实际查到的 V2 订阅和 V3 绑定为准，不按 DataID、采集项或单台主机选择迁移范围。

> **先确认进度文件，再停 V2。** 正式切换会停用本次待切换的 V2 订阅，再分批停止主机上的 V2 进程。等待人工交接期间，已停的主机会暂停采集。脚本不会复制进度文件，也不会自动回退。未确认 V2 和 V3 实际读取的文件、交接方式和负责人员前，最多做到第 3 步。

## 操作速查

| 阶段 | 追加参数 | 影响与成功标志 |
|---|---|---|
| 1　前置检查 | `--help` | 确认部署包包含命令，核对业务和依赖 |
| 2　只读预演 | 不加 `--confirm` | 输出 `mode=read_only`。检查业务与每个采集项的问题清单 |
| 3　预安装和预下发 | `--confirm --prepare_only` | **有写入**。安装缺失的 V3 插件但不启动，预下发并核对子配置，原 V2 继续工作 |
| 4　正式切换 | `--confirm --state_handoff_file "$HANDOFF"` | **会停采**。打印停止任务及待交接主机，按批次补充凭据 |
| 5　失败续跑 | 原切换命令 | 校验当前批次后启动 V3，继续下一批，最终输出 `mode=execute` |
| 6　状态与验收 | 重跑只读命令 | 对比迁移前后清单，再验证各类日志持续入库 |

阶段名只用于阅读。BKLog 命令不接收 `precheck`、`pre-run`、`execute`、`status` 位置参数。单独加 `--prepare_only` 仍是只读预演。

## 1　前置检查

### 1.1 确认执行环境

在目标环境的 **BKLog SaaS 容器**中，进入包含 `manage.py` 的目录，使用应用的 Python 环境和 Bash。先确认帮助中包含 `--state_handoff_file` 和 `--retry_unsubmitted`。如果命令缺失或参数不一致，先核对镜像版本。下列命令分步执行，出现非零退出码时先看报错，不要整篇连续粘贴运行。

```bash
python manage.py upgrade_bkunifylogbeat_nodeman_v3 --help
```

在同一个 Bash 会话设置变量。租户 ID 取自 BKLog 业务空间，业务 ID 填正整数。工作目录使用本次变更专用、可持久化、仅操作人可读写的绝对路径。重新进入容器时恢复相同变量，续用原目录。

```bash
read -r -p "租户 ID： " TENANT
read -r -p "业务 ID： " BIZ
read -r -p "本次变更工作目录： " WORK
umask 077
set -o pipefail
mkdir -p -- "$WORK"
HANDOFF="$WORK/handoff.json"
printf 'tenant=%s  biz=%s  handoff=%s\n' "$TENANT" "$BIZ" "$HANDOFF"
```

### 1.2 切换前逐项确认

- **业务范围**　核对环境、租户、业务、采集项、DataID、旧订阅和目标主机。冻结采集配置、拓扑及动态分组变更，尤其不要在分批切换时增加 Windows 事件日志。一个业务同一时间只运行一个迁移进程。
- **数据基线**　记录各启用采集项的最近上报时间、主机、日志量及可定位的事件标识。停用项单独列出。给切换留出可接受的停采窗口，核对日志轮转和上游保留时间。
- **NodeMan**　使用 BKLog 服务身份核对网关授权、租户及业务可见范围。确认 V3 插件包、模板、安装不启动及停止状态下的配置下发能力可用。权限清单见附录。
- **进度交接**　向节点管理确认每台主机 V2 和 V3 的生效配置、数据目录、实际进度文件和运行账号。记录是否为同一文件。Windows 事件日志还要核对独立进度文件。准备可恢复的备份方式，明确谁负责主机操作。
- **新建采集项**　命令只切换本次盘点到的存量采集项，不调整 `BKAPP_ENABLE_NODEMAN_V3` 或业务灰度。若切换后新建采集项也必须走 V3，单独核对业务准入。

## 2　只读预演

```bash
python manage.py upgrade_bkunifylogbeat_nodeman_v3 \
  --bk_tenant_id "$TENANT" --bk_biz_id "$BIZ" \
  | tee "$WORK/before.json"
```

保留第一次的 `before.json`。复查时改用新文件名。命令返回成功只代表读到了计划，仍需检查下表。若标准输出混有启动日志，保留原始输出，单独提取完整 JSON 后再用工具解析。

| 检查字段 | 如何判断 |
|---|---|
| `bk_tenant_id`、`bk_biz_id`、`collectors` | 对照业务清单。`current_backend=v2` 是待迁移项，健康的 `v3` 项会跳过。空清单不能当作已完成 |
| `issues`、`collectors[].issues` | 逐条核对。租户、订阅归属、跨业务范围、策略缺失、无法解析目标等异常须先解决 |
| `candidate_policy`、`v3_default_plugin_version` | 检查模板、范围、配置指纹和可用版本。默认版本跨平台不一致时先联系节点管理 |
| `v2_subscription_config_differs_from_current_bklog_config` | 仅配置内容有差异时，脚本按当前 BKLog 配置生成 V3 策略。确认差异符合预期再继续 |
| `active_v2_hosts_without_process_records` | 首次切换应为空。接口漏回主机时，核对 V2 记录、实际进程和可见范围，不把空结果当作已停 |
| `active_v2_hosts_with_running_v3_records` | 首次切换应为空。续跑时只接受本次迁移可追溯的停止、交接和启动记录 |
| `v2_process_hosts_outside_active_targets` | 核实这些主机是否还有其他用途。脚本按启用项的目标并集切换，不会自动停止范围外的进程 |
| `stale_prepared_collector_ids`、`missing_cleanup_snapshot_ids` | 前者在确认执行时会清理，先核对归属。后者表示缺少历史目标，暂停并人工核查 |

可选检查。安装了 `jq` 时，以下命令只提取需要重点核对的内容。保留原始计划用于验收。

```bash
jq '{mode,bk_tenant_id,bk_biz_id,issues,v3_default_plugin_version,
  active_v2_hosts_without_process_records,active_v2_hosts_with_running_v3_records,
  stale_prepared_collector_ids,missing_cleanup_snapshot_ids,
  collectors:[.collectors[] | {collector_config_id,bk_data_id,scenario,is_active,
    current_backend,subscription_id,expected_host_ids,issues}]}' "$WORK/before.json"
```

如果旧版脚本曾经清理失败，采集项仅停用、尚未删除，也要按原主机清单核对残留。即使 `missing_cleanup_snapshot_ids` 为空，仍可能缺失这类采集项的历史快照。

## 3　预安装和预下发

> **从本步起会写入。** 此阶段会记录迁移进度、安装缺失的 V3 采集器、创建或更新暂存策略，并清理已失效的暂存配置。不会主动停用 V2 订阅、停止 V2 进程或启动 V3 进程。

```bash
python manage.py upgrade_bkunifylogbeat_nodeman_v3 \
  --bk_tenant_id "$TENANT" --bk_biz_id "$BIZ" \
  --confirm --prepare_only \
  --host_batch_size 20 --timeout 1800 \
  2> >(tee -a "$WORK/prepare.log" >&2) | tee "$WORK/prepare.json"
```

- 核对 `mode=prepare`、`prepared`、`skipped`、`hosts`。`prepared` 包含停用项，`hosts` 是启用项去重后的目标主机数。没有待迁移项时可能返回 `completed=0`。
- 对照原清单，确认启用项子配置已就绪，原 V2 上报没有中断。策略父任务成功仍需看子任务和配置回读。
- **停在预安装阶段可以继续保留 V2 运行。** 已安装的 V3 插件、暂存配置和迁移记录会保留。正式切换会再次检查并复用可用结果。

## 4　正式切换与进度交接

### 4.1 首次创建交接文件

交接文件是 BKLog 命令读取的 JSON 凭据，和主机上的采集进度 DB 是两种不同的文件。以下命令只在执行端新建 JSON，使用独占创建防止覆盖。若文件已存在，先核对内容，续跑不要重新初始化。

```bash
python -c 'import json,sys
tenant,biz,path=sys.argv[1:]
if not tenant.strip() or not biz.isdecimal() or int(biz)<=0:
    raise SystemExit("请核对租户和业务 ID")
with open(path,"x",encoding="utf-8") as f:
    json.dump(dict(bk_tenant_id=tenant.strip(),bk_biz_id=int(biz),hosts={}),f,indent=2)
' "$TENANT" "$BIZ" "$HANDOFF" &&
python -m json.tool "$HANDOFF"
```

### 4.2 启动切换

> **确认变更窗口已开始，主机操作人员已就位。** 脚本会先停用全部待迁移项关联的启用中 V2 订阅，再按主机 ID 排序分批停进程。`--host_batch_size 20` 限制每批主机数，不能把迁移范围缩小到 20 台。切换开始后，不要把只改开关或回滚镜像当成恢复手段。

```bash
python manage.py upgrade_bkunifylogbeat_nodeman_v3 \
  --bk_tenant_id "$TENANT" --bk_biz_id "$BIZ" \
  --confirm --state_handoff_file "$HANDOFF" \
  --host_batch_size 20 --timeout 1800 \
  2> >(tee -a "$WORK/cutover.log" >&2) | tee -a "$WORK/cutover.out"
```

首次使用空 `hosts`，且本批存在需要交接的主机时，通常会收到如下提示并以非零状态退出。

```text
CommandError: V2 is stopped. Verify the source and destination registry for hosts and stop workflows {10001: 'stop-example-a', 10002: 'stop-example-a'}, then rerun with --state_handoff_file to start V3
```

这是**等待人工交接**的暂停点。示例中的 `10001` 和 `10002` 是主机 ID，`stop-example-a` 是停止 V2 的工作流 ID。以实际输出中每台主机对应的值为准。此时本批已停 V2，尚未由本次命令启动 V3。只对这条明确提示按下节操作，其他报错先查第 7 节。

### 4.3 在目标主机核对进度文件

1. 确认本批 V2 已停止，V3 尚未启动，文件没有进程继续写入。保存停机后的源文件备份和路径记录。
2. **共用同一文件**时，核实两个生效路径指向同一文件，确认运行账号能访问，无需复制。**使用不同文件**时，先由节点管理确认路径并按批准的主机操作方案完成交接。路径未确认、文件缺失或校验失败时暂停，禁止用空文件或占位值放行。
3. 获取源、目标文件的 SHA-256。两侧都要实际读取。普通采集使用 `registry`，存在 `wineventlog` 的主机还要对 `windows_event_registry` 单独做一遍。
4. 保留每台主机对应的停止工作流 ID、实际文件路径、停机时间和校验结果。首次交接前就要识别 Windows 事件日志，避免复用旧凭据时漏检。

Linux 主机示例。输入该主机的两个实际文件路径，同一文件时也分别核对。

```bash
read -r -p "V2 进度文件绝对路径： " SRC
read -r -p "V3 进度文件绝对路径： " DST
stat -Lc '%d:%i %s %n' -- "$SRC" "$DST"
sha256sum -- "$SRC" "$DST"
```

Windows 主机示例。在 PowerShell 中运行，涉及事件日志时，再输入事件日志进度文件路径重复执行。

```powershell
$src = Read-Host 'V2 进度文件绝对路径'
$dst = Read-Host 'V3 进度文件绝对路径'
(Get-FileHash -LiteralPath $src -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
(Get-FileHash -LiteralPath $dst -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
```

### 4.4 在 BKLog 执行端补充交接文件

保留文件顶层的真实租户和业务，在 `hosts` 中逐台补充。下例展示一台普通日志主机和一台含 Windows 事件日志的主机。示例值均需替换，尖括号内容故意无法通过校验。

```json
{
  "bk_tenant_id": "example-tenant",
  "bk_biz_id": 12345,
  "hosts": {
    "10001": {
      "stop_workflow_id": "stop-example-a",
      "artifacts": {
        "registry": {
          "source_sha256": "<主机10001的V2进度文件摘要>",
          "target_sha256": "<主机10001的V3进度文件摘要>"
        }
      }
    },
    "10002": {
      "stop_workflow_id": "stop-example-a",
      "artifacts": {
        "registry": {
          "source_sha256": "<主机10002的V2进度文件摘要>",
          "target_sha256": "<主机10002的V3进度文件摘要>"
        },
        "windows_event_registry": {
          "source_sha256": "<主机10002的V2事件日志进度摘要>",
          "target_sha256": "<主机10002的V3事件日志进度摘要>"
        }
      }
    }
  }
}
```

**填写规则**　业务 ID 为整数，主机 ID 作为 JSON 键写成十进制字符串。每台主机使用最近一次成功的 V2 停止工作流 ID。每对摘要均为 64 位小写十六进制且完全相同。脚本只检查提交的凭据，不会登录主机确认实际路径或读取文件。`python -m json.tool "$HANDOFF"` 只能检查 JSON 语法。

## 5　续跑与批次推进

补完当前批次后，**原样重跑第 4.2 节命令**。保留原租户、业务、批大小和交接文件。不要删除前一批凭据，也不要改成 `--prepare_only`。

1. 脚本检查本批交接记录，启动未启动的 V3 进程，回读 V3 为 `running`、V2 为 `stopped` 或 `unregister`。
2. 若还有下一批，脚本会在同一次运行中继续停止下一批 V2。再次收到等待交接提示时，重复第 4.3、4.4 节并续跑。
3. 所有批次完成后，脚本复核配置和业务清单，恢复动态策略范围，逐项发布 V3 绑定并清空旧订阅关联。中断后重跑会跳过已完成且归属正常的采集项。

例如，45 台启用目标按每批 20 台切换，首次停止 20 台，首次续跑启动这 20 台并停止下一批 20 台，第二次续跑启动第二批并停止最后 5 台，第三次续跑完成最后一批。实际以输出为准。

成功时检查 `mode=execute`、`completed`、`skipped`、`hosts`。`completed` 只统计本次完成的采集项，`skipped` 包括此前已在 V3 的采集项。不要把各次重跑的计数相加。

## 6　状态核验与业务验收

正式切换结束后，再做一次只读盘点。使用新文件名，保留迁移前的数据。

```bash
python manage.py upgrade_bkunifylogbeat_nodeman_v3 \
  --bk_tenant_id "$TENANT" --bk_biz_id "$BIZ" \
  | tee "$WORK/after.json"
```

**按迁移前清单逐项对账。** 完成后的 `active_v2_expected_host_ids` 可能为空。用 `before.json` 中的原主机集合核对进程，避免把“没有 V2 待迁移项”误判成“主机均已恢复”。以下可选命令输出仍需人工确认的记录。若进程清单缺失，先解决查询问题。

```bash
jq -s '
  .[0] as $old | .[1] as $new |
  {scope_ok: ($old.bk_tenant_id == $new.bk_tenant_id and $old.bk_biz_id == $new.bk_biz_id),
   issues: $new.issues,
   collector_exceptions: [
     $old.collectors[] as $c |
     [$new.collectors[] | select(.collector_config_id == $c.collector_config_id)] as $now |
     select(($now|length) != 1 or $now[0].current_backend != "v3" or
            (($now[0].existing_deploy_policy_id // 0) <= 0) or $now[0].bk_data_id != $c.bk_data_id or
            $now[0].is_active != $c.is_active or
            ($c.current_backend == "v2" and $now[0].subscription_id != null) or
            (($now[0].issues // [])|length) > 0) |
     $c.collector_config_id],
   process_exceptions: [
     $old.active_v2_expected_host_ids[] as $h |
     [$new.v2_process_records[]? | select(.bk_host_id == $h) | .status] as $v2 |
     [$new.v3_process_records[]? | select(.bk_host_id == $h) | .status] as $v3 |
     select(($v2 != ["stopped"] and $v2 != ["unregister"]) or $v3 != ["running"]) |
     {host:$h,v2:$v2,v3:$v3}]}
' "$WORK/before.json" "$WORK/after.json"
```

| 验收对象 | 通过标准 |
|---|---|
| 采集项 | 两份清单同租户、同业务。原采集项和 DataID 未丢失，启停态不变，已迁移项有正式 V3 策略且旧订阅关联为空 |
| 主机与配置 | 对原启用目标核对 V3 运行、V2 停止。按策略和主机核对子配置，停用和已删除项无残留。同机多项分别确认 |
| 日志检索 | 在原业务、原索引集中按主机和采集项检索切换前后的日志，确认有切换后新事件、时间连续、无异常重采。低频源要等到可确认的新事件 |
| 场景抽查 | 行日志和段日志核对文件进度、多行边界。Windows 核对事件记录。Syslog 核对监听和接收。Redis 慢日志、Kafka 核对各自源端与入库结果 |
| 留档 | 保存版本、时间窗口、前后清单、各批停止与启动工作流、交接记录和检索结论。未验证项明确标出，确认结果后再解除冻结 |

## 7　异常处理

| 现象 | 操作 |
|---|---|
| `V2 is stopped...` | 等待交接。核对本批主机和最新停止工作流，补齐凭据后原命令续跑。出现 `unverified` 时先查停止任务 |
| `unverified V2 hosts`、进程查询失败或空结果 | 核对服务身份、租户、业务权限、V2 数据同步和主机实际状态。不能仅凭查询为空启动 V3 |
| `Unverified running V3` 或 V2/V3 同时运行 | 暂停并核对进程来源、停止与启动记录、交接凭据。禁止直接再拉起一份采集器 |
| `Cannot verify removal` | 按策略 ID 和原主机查残留配置及清理任务，修复后重跑。旧脚本丢失原主机快照时先人工核查，不得直接清库或改成功状态 |
| `Cannot restage`、目标变化、采集项变化 | 保持现场，核对本次冻结清单及已切批次。部分主机已启动时，先协调恢复一致的范围或制定单独处理方案 |
| `Migration timed out`、子任务失败 | 检查失败主机、工作流和当前 V2/V3 状态，排除原因后用原阶段命令续跑。超时不代表远端任务已停止 |
| `Wait for NodeMan submission visibility` | 距原操作提交满 120 秒后先正常续跑。找不到唯一匹配时，请节点管理按时间、操作人、主机集合、插件和版本核对 |
| `A NodeMan migration is already running` | 检查同业务进程，避免并发。不要直接删除迁移锁 |
| 已停 V2 但短期无法恢复采集 | 停止继续推进，记录每批主机、两侧进程和订阅状态。由 BKLog、节点管理及运维共同确认恢复方案，避免双进程写同一份进度文件 |

**特殊重试**　仅在脚本提示缺少可识别工作流，且节点管理明确确认原请求未受理后使用。传报错里的 BKLog 操作 UUID，每个操作单独传一次。以下是正式切换阶段示例。预安装阶段应保留 `--prepare_only`，不要切换阶段。

```bash
read -r -p "已确认未提交的操作 UUID： " OPERATION_ID
python manage.py upgrade_bkunifylogbeat_nodeman_v3 \
  --bk_tenant_id "$TENANT" --bk_biz_id "$BIZ" \
  --confirm --state_handoff_file "$HANDOFF" \
  --host_batch_size 20 --timeout 1800 \
  --retry_unsubmitted "$OPERATION_ID"
```

## 附录　参数与接口权限

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--bk_tenant_id` | 必填 | BKLog 租户 ID，与业务空间归属一致 |
| `--bk_biz_id` | 必填 | 单个业务的正整数 ID |
| `--confirm` | 关闭 | 打开后允许写入，未指定准备模式时执行正式切换 |
| `--prepare_only` | 关闭 | 配合 `--confirm` 做预安装和预下发 |
| `--state_handoff_file` | 无 | 正式切换必填。由操作人维护、命令读取的 UTF-8 JSON 文件 |
| `--host_batch_size` | 20 | 每批处理的主机数量，正整数 |
| `--timeout` | 1800 | 单次命令执行的超时预算，单位秒，正整数 |
| `--retry_unsubmitted` | 无 | 确认未受理的操作 UUID，可重复指定 |

以下请求由 BKLog 应用身份发起。核对网关资源授权和业务权限，预演通过不能证明写接口已获授权。

| 用途 | 接口 |
|---|---|
| V2 订阅读取与停用 | `get_subscription_info`、`switch_subscription` |
| V3 进程与版本 | `/api/v3/process/list_v2`、`/api/v3/process/list`、`/api/v3/package/release/plugin/list/brief` |
| V3 插件操作 | `/api/v3/plugin/install_no_start`、`/api/v3/plugin/stop_v2`、`/api/v3/plugin/start` |
| V3 部署策略 | `/api/v3/deploy_policy/list`、`/api/v3/deploy_policy/create`、`/api/v3/deploy_policy/update`、`/api/v3/deploy_policy/execute` |
| V3 任务和配置回读 | `/api/v3/deploy_policy/workflow/list`、`/api/v3/plugin/workflow/list`、`/api/v3/plugin/workflow/operation/list`、`/api/v3/plugin/list_config_files` |

[命令入口](./upgrade_bkunifylogbeat_nodeman_v3.py) · [只读计划](../../nodeman_v3/migration_plan.py) · [执行与续跑](../../nodeman_v3/migration_execute.py)

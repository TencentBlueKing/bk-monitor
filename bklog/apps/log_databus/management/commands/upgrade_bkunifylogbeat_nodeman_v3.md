# 将 bkunifylogbeat 从 NodeMan V2 迁移到 V3

在 **BKLog SaaS 容器的 `manage.py` 所在目录**，用同一个 Bash 终端分步执行。一次切换**整个业务**，保留原采集项和 DataID。迁移期间冻结采集配置和目标，同一业务只运行一个迁移进程。

## 1. 预演并保存清单

```bash
read -rp '租户 ID ' TENANT
read -rp '业务 ID ' BIZ
read -rp '本次迁移专用的持久化目录（绝对路径） ' WORK
umask 077
set -o pipefail
mkdir -p -- "${WORK:?请填写工作目录}"
HANDOFF="$WORK/handoff.json"
V3=(python manage.py upgrade_bkunifylogbeat_nodeman_v3 --bk_tenant_id "$TENANT" --bk_biz_id "$BIZ")
"${V3[@]}" | tee "$WORK/before.json"
```

核对业务和各采集项的 `issues`、V2 订阅、目标主机、进程及 V3 插件版本。清单为空、进程缺失或双进程运行时先排查。记录各启用项的最近上报时间和日志量。

## 2. 预安装并下发配置

```bash
"${V3[@]}" --confirm --prepare_only
```

此步安装缺失的 V3 插件并预下发配置，V2 继续采集。核对 `mode=prepare`、`prepared`、`hosts` 和主机子配置。未确认停采窗口、两端进度文件路径和交接人前，停在这一步。

## 3. 分批切换并交接进度

**本步会停采，无法自动回退。** 命令先停用全部待迁移的 V2 订阅，再分批停止 V2 进程，默认每批 20 台。脚本不复制进度文件。

首次切换前创建交接记录。续跑时沿用原目录和交接文件，保留首次清单 `before.json`。

```bash
python -c 'import json, sys
tenant, biz, path = sys.argv[1:]
with open(path, "x", encoding="utf-8") as f:
    json.dump(dict(bk_tenant_id=tenant, bk_biz_id=int(biz), hosts={}), f, indent=2)' "$TENANT" "$BIZ" "$HANDOFF"
```

进入停采窗口后执行。后续每批交接完成，原样重跑这条命令。

```bash
"${V3[@]}" --confirm --state_handoff_file "$HANDOFF" 2>&1 | tee -a "$WORK/cutover.log"
```

出现 `V2 is stopped` 并返回非零时，按提示交接本批主机。其他报错先排查，不要直接启动 V3。

1. 在本批主机确认 V2 已停、V3 未启动，备份进度文件。两端共用文件时核实路径和权限，使用不同文件时按节点管理确认的路径复制。
2. 分别读取源和目标的 SHA-256，Linux 用 `sha256sum`，Windows 用 `Get-FileHash -Algorithm SHA256`。两值须相同，均填 64 位小写十六进制。文件缺失、摘要不符或工作流为 `unverified` 时暂停。
3. 在 `$HANDOFF` 的 `hosts` 里逐台追加记录，保留前批记录。下例为 `hosts` 的内容，请替换主机 ID、最新停止工作流 ID 和摘要。

```json
{
  "10001": {
    "stop_workflow_id": "<停止工作流 ID>",
    "artifacts": {
      "registry": {"source_sha256": "<源摘要>", "target_sha256": "<目标摘要>"}
    }
  }
}
```

**Windows 事件日志**还需单独校验事件进度文件，在 `artifacts` 中与 `registry` 并列填写同结构的 `windows_event_registry`。

续跑会启动本批 V3，并继续停止下一批 V2。重复交接，直至返回 `mode=execute`。

## 4. 复查

```bash
"${V3[@]}" | tee "$WORK/after.json"
```

对照 `before.json`，确认原采集项已绑定 V3 策略，旧订阅关联已清空，DataID 和启停状态不变。按**原启用主机清单**核对 V3 为 `running`、V2 为 `stopped` 或 `unregister`。在原索引集确认切换后有新日志、无异常断档或重采。

## 中断与重试

- 超时或任务失败时，先核对工作流、主机进程和配置，再用原目录、原阶段命令续跑。已停采且无法恢复时，暂停推进并联系节点管理，避免两套进程同时写进度文件。
- 提交状态不明时，提交满 120 秒后先正常续跑。仅在节点管理确认原请求未受理后，才追加 `--retry_unsubmitted <操作 UUID>`。

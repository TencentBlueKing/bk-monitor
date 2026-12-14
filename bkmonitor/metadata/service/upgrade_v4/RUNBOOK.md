# 监控平台 3.9.x 单租户原地升级操作手册

## 全量升级

监控应用和 BKBase V4 部署完成后，进入**监控 API 容器**，在 `manage.py` 所在目录**整段复制执行**。无需填写编号或逐步确认。

脚本会检查环境、注册存储、保存升级前清单，再一次性下发全部可迁移的数据源。**整批只刷新一次路由，最后统一检查状态和数据。** 指标使用默认 VM，事件和普通 APM 调用链沿用原 ES，不迁移历史数据。

> 请在变更窗口执行。运行中的拨测任务会切换到新编号。只有整批验收成功后，才会清理查到输出的普通来源的旧 Transfer 配置。旧共享拨测和没有输出的来源保留旧配置。

```bash
python - <<'PY'
import json, subprocess, sys, tempfile
from pathlib import Path

scope = ["--all"]
d = Path(tempfile.mkdtemp(prefix="upgrade-v4-"))
print("报告目录", d, flush=True)

def run(step, *args):
    path = d / (step + ".json")
    print("正在执行", step, flush=True)
    cmd = [sys.executable, "manage.py", "upgrade_v4", step, *args, "--output", path]
    if subprocess.call(cmd, stdout=subprocess.DEVNULL):
        sys.exit(f"已停止，请查看 {path}")
    return json.loads(path.read_text())

run("check")
run("prepare-storage", "--wait-timeout", "300")
before = run("inventory", "--capture-baseline")
blocked = [r["data_id"] for r in before["items"] if r["state"] == "blocked"] if scope == ["--all"] else []
if blocked:
    ready = [str(r["data_id"]) for r in before["items"] if r["state"] == "pending"]
    if not ready:
        sys.exit(f"没有可迁移的数据源，请查看 {d / 'inventory.json'}")
    scope = ["--data-ids", *ready]

base = d / "inventory.json"
batch = d / "migrate.json"
rows = run("migrate", "--from-inventory", base, *scope)["results"]
active = [r for r in rows if r["success"] and not r.get("skipped")]
if not active:
    sys.exit("本批没有需要切换的数据源")
tasks = [str(t) for r in active if "uptimecheck" in r["scenes"] for item in r["results"]
         if item.get("data_id") != r["data_id"] for t in item.get("task_ids", [])]
if tasks:
    run("switch-uptime", "--task-ids", *tasks, "--deploy-running")
run("sync-metrics", "--from-report", batch)
run("routes", "--from-report", batch, "--mode", "all")
check = run("verify", "--from-inventory", base, "--from-migration", batch, "--wait-timeout", "300")
passed = {r["data_id"] for r in check["results"] if r["assessment"]["state"] == "has_output"}
ids = [str(r["data_id"]) for r in active if r["data_id"] in passed and "uptimecheck" not in r["scenes"]]
if ids:
    run("finalize", "--data-ids", *ids, "--skip-status-check")
print("本批执行结束，验收结果", check["summary"], "已清理旧配置", len(ids), "个")
print("需单独处理的编号", blocked, "报告目录", d)
PY
```

**只看最后的结果。** `has_output` 是已查到数据的数量。其他状态和需单独处理的编号留待复查。把报告目录备份到容器外，尤其保留首次升级的 `inventory.json`。日志、已停用来源和废弃内置组件不自动处理。

## 补充一　分场景执行

只改上面代码中的 `scope` 一行，再整段执行。数字和集群名称请换成实际值。共享数据源会整体切换。

| 范围 | 替换为 |
| --- | --- |
| 按场景 | `scope = ["--scenes", "host", "system-process"]` |
| 按业务 | `scope = ["--biz-ids", "123"]` |
| 按数据源编号 | `scope = ["--data-ids", "123", "456"]` |
| 指定其他已注册的 VM | `scope = ["--scenes", "plugin", "--vm-cluster-name", "目标集群名称"]` |

其他场景有系统事件 `system-event`、拨测 `uptimecheck`、容器 `container`、自定义指标 `custom-metric`、自定义事件 `custom-event`、自定义格式 `custom-format`、内置指标 `builtin-metric`、应用监控 `apm`。

## 补充二　异常处理

失败会停在报错步骤，已完成的操作不会自动撤销。先将 `D` 设为屏幕上打印的报告目录。

```bash
D='填写报告目录'
```

| 停在哪一步 | 怎么处理 |
| --- | --- |
| `check` | 检查单租户配置、BKBase V4、统一查询服务，修复后重跑 |
| `prepare-storage` | 在 `prepare-storage.json` 查看 `status.problems`。仅等待就绪时执行 `python manage.py upgrade_v4 storage-status` |
| `inventory` | 检查报告目录、数据库访问和上报读取情况。不能迁移的来源见 `inventory.json` 中的 `reasons` |
| `migrate` | 查看 `migrate.json` 的失败编号。按上表单独重试失败项，成功项可用下方命令继续 |
| `switch-uptime` | 先看拨测任务和节点管理部署结果，不要重复启动已停用任务 |
| `sync-metrics`、`routes` | 确认已有上报，补做指标同步和路由刷新 |
| `verify` | 先重查。持续有上报却没输出时检查采集、存储和统一查询。无上报时等新数据 |
| `finalize` | 只对报告中失败的编号重试，保留默认就绪检查 |

存储注册时，缺少默认 VM 会选用已有的 `vm_default`，Kafka 短地址 `bk-kafka` 会改为 `bk-kafka.blueking.svc.cluster.local` 并重新注册。变更记录在 `prepare-storage.json` 中。

**只重新验收**，不会重新下发配置。交接后复查时，等待至少 3 分钟再加上 `--window 120`，只查交接后的数据。

```bash
python manage.py upgrade_v4 verify --from-inventory "$D/inventory.json" \
  --from-migration "$D/migrate.json" --wait-timeout 300 --output "$D/recheck.json"
```

**补做同步和刷新**，完成后重新验收。

```bash
python manage.py upgrade_v4 sync-metrics --from-report "$D/migrate.json" &&
python manage.py upgrade_v4 routes --from-report "$D/migrate.json" --mode all
```

**补做交接**，只填本批验收结果为 `has_output` 且使用方均可交接的编号。不要填旧共享拨测编号。

```bash
python manage.py upgrade_v4 finalize --data-ids '填写已验收的数据源编号'
```

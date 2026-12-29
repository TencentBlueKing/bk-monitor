"""三步升级的 Markdown 报告。机器处理和重试仍使用同目录 JSON。"""

import json
import shlex
from html import escape

from metadata.service.upgrade_v4.verification import input_issue

STEPS = {"preflight": "前置检查", "preview": "迁移预览", "migrate": "迁移配置", "verify": "迁移验收"}
STATES = {
    "pending": "待迁移",
    "blocked": "需单独处理",
    "skipped": "跳过",
    "retired": "已废弃",
    "has_output": "已查到输出",
    "existing_input_issue": "迁移成功，未验证写入，保留旧链路",
    "input_time_invalid": "输入时间异常",
    "no_records_observed": "未发现有效记录",
    "no_input_before_and_after": "前后均无输入，保留旧链路",
    "no_data_before_and_after": "前后均无输出，保留旧链路",
    "not_ready": "组件未就绪，请检查组件后重试验收",
    "query_error": "查询失败，请检查路由、Kafka 或目标存储",
    "no_targets": "无验收目标，请核对结果表",
    "input_without_output": "有输入无输出，请检查 Databus 和存储绑定",
    "output_lost": "迁移前有输出，当前输出缺失，请检查写入链路",
    "inconclusive": "证据不足，需复查",
    "not_checked": "未检查输出",
}


def cell(value):
    return escape(" ".join(str(value).split()), quote=False).replace("|", "&#124;")


def verification_detail(row):
    assessment = row["assessment"]
    state = assessment["state"]
    parts = [STATES.get(state, state)]
    if state not in {"existing_input_issue", "no_input_before_and_after"}:
        parts.append(assessment.get("reason"))
    components = row.get("components", {})
    if state == "not_ready":
        parts.extend([components.get("error"), *components.get("missing", [])])
        parts.extend(
            f"{c['kind']} {c['name']} {c['status']} {c.get('message', '')}"
            for c in components.get("components", [])
            if c["status"] != "Ok"
        )
    if state == "query_error":
        parts.append(row.get("kafka", {}).get("error"))
        parts.extend(f"{o['table_id']} {o['error']}" for o in row.get("outputs", []) if o.get("error"))
    return "，".join(str(p) for p in parts if p)


def render(report, inventory, migration):
    step = report["step"]
    ok = report["success"]
    summary = report.get("display", report.get("summary", {}))
    conclusion = {
        "preflight": "可以继续迁移" if summary.get("可迁移") else "检查通过，暂无可迁移来源",
        "preview": "仅预览，尚未执行迁移",
        "migrate": "本批配置成功，仍需验收",
        "verify": "本批验收通过" + ("，已执行交接检查" if "finalize" in report else "，未执行交接"),
    }
    lines = [
        f"# 监控 V4 升级 · {STEPS[step]}",
        "",
        "**" + (conclusion[step] if ok else f"{STEPS[step]}未完成，请先处理以下问题") + "**",
        "",
    ]
    if report.get("error"):
        lines.extend([cell(report["error"]), ""])
    if step == "verify" and migration.get("error"):
        lines.extend([f"迁移阶段　{cell(migration['error'])}", ""])
    if report.get("finished_at"):
        lines.extend([f"完成时间　{report['finished_at']}", ""])
    for title, value in summary.items():
        if title in {"升级前清单", "来源与 VM"} or value == []:
            continue
        if isinstance(value, list):
            value = "、".join(map(str, value))
        elif isinstance(value, dict):
            value = "、".join(f"{key}（{count} 个）" for key, count in value.items()) or "无"
        lines.append(f"- {title}　{cell(value)}")
    for name, check in report.get("check", {}).items():
        if name == "config":
            if not check.get("v4_enabled"):
                lines.append("- 未启用 V4 链路，请检查 ENABLE_V2_VM_DATA_LINK")
            if not check.get("data_bk_biz_id"):
                lines.append("- 请配置 DEFAULT_BKDATA_BIZ_ID")
        if isinstance(check, dict) and not check.get("success", True):
            lines.append(f"- {name}　{cell(check.get('error') or check.get('message') or '检查失败')}")
            lines.extend(f"  - {cell(r['error'])}" for r in check.get("results", []) if r.get("error"))
    for problem in report.get("storage", {}).get("status", {}).get("problems", []):
        lines.append(
            f"- 集群 {cell(problem.get('cluster_name') or problem['cluster_id'])} "
            f"{cell(problem.get('namespace', ''))} {cell(problem['phase'])}　{cell(problem['message'])}"
        )

    rows = source_rows(report, inventory, migration)
    for title, batch in (
        ("指标同步", migration.get("metrics")),
        ("拨测任务切换", migration.get("uptime")),
        ("旧链路交接", report.get("finalize")),
    ):
        for item in (batch or {}).get("results", []):
            if not item["success"]:
                lines.append(f"- {title}失败　{item['item']}　{cell(item.get('error', '请检查详细报告'))}")
    if rows:
        lines.extend(
            [
                "",
                "## 数据源明细",
                "",
                "最后一列仅记录迁移前已观察到的问题，不能据此认定迁移失败。",
                "",
                "| DataID | 数据源 | 状态 | 原因或目标 | 迁移前提示 |",
                "|---|---|---|---|---|",
                *rows,
            ]
        )
    lines.extend(next_steps(report, migration))
    return "\n".join(lines) + "\n"


def source_rows(report, inventory, migration):
    step = report["step"]
    sources = {r["data_id"]: r for r in report.get("sources", inventory.get("items", []))}
    before = {r["data_id"]: r for r in inventory.get("baseline", {}).get("results", [])}
    rows = []

    def add(data_id, status, reason):
        source = sources.get(data_id, {})
        kafka = before.get(data_id, {}).get("kafka", {})
        note = input_issue(kafka) or kafka.get("error", "")
        name = report.get("source_names", {}).get(str(data_id), source.get("data_name", ""))
        values = [data_id, name, status, reason or "—", note or "—"]
        rows.append("| " + " | ".join(map(cell, values)) + " |")

    if step == "preflight" and report["success"]:
        for key, source in sources.items():
            if source["state"] != "excluded":
                add(key, STATES[source["state"]], "，".join(source["reasons"]))
    else:
        for key, reasons in migration.get("blocked", {}).items():
            add(int(key), "需单独处理", "，".join(reasons))
        for key, reasons in migration.get("skipped", {}).items():
            add(int(key), "跳过", "，".join(reasons))
    metric_errors = {
        r["item"]: r.get("error") for r in migration.get("metrics", {}).get("results", []) if not r["success"]
    }
    for row in migration.get("results", []):
        key = row["data_id"]
        if not row["success"]:
            reasons = [row.get("error"), *(r.get("error") for r in row.get("results", []) if not r.get("success"))]
            add(key, "配置失败", "，".join(filter(None, reasons)))
        elif row.get("skipped"):
            add(key, "跳过", row["skipped"])
        elif step == "migrate":
            targets = row.get("target_data_ids", [key])
            errors = [metric_errors[t] for t in targets if t in metric_errors]
            if errors:
                add(key, "建链成功，指标同步失败", "，".join(filter(None, errors)))
            else:
                target = (
                    "目标 DataID " + "、".join(map(str, targets)) if targets != [key] else row.get("vm_cluster_name")
                )
                add(key, "配置成功，待验收", target)
    if step == "preview":
        assigned = report.get("vm_by_data_id", {})
        for key in report.get("planned", []):
            add(key, "待迁移", assigned.get(key, assigned.get(str(key), "沿用 ES")))
    if step == "verify":
        parents = {
            target: r["data_id"] for r in migration.get("results", []) for target in r.get("target_data_ids", [])
        }
        for row in report.get("results", []):
            key = row["data_id"]
            parent = parents.get(key, key)
            status = "通过" if row["assessment"]["success"] else "验收失败"
            detail = verification_detail(row)
            add(parent, status, f"目标 DataID {key}，{detail}" if parent != key else detail)
    return rows


def next_steps(report, migration):
    step, ok = report["step"], report["success"]
    lines = ["", "## 下一步", ""]
    failures = [r["data_id"] for r in migration.get("results", []) if not r["success"]]
    commands = ["D=" + shlex.quote(report["parameters"]["directory"])]
    if step == "preflight" and not ok:
        lines.append("修复上述问题后重新检查，暂不执行迁移。")
        commands.append('python manage.py upgrade_v4 preflight "$D"')
    elif step in {"preflight", "preview"} and ok:
        if step == "preflight" and report["summary"].get("可迁移"):
            lines.append("确认范围后执行全量迁移。仅迁移部分来源时，将 --all 换成 --data-ids 和对应编号。")
            commands.append('python manage.py upgrade_v4 apply "$D" --all')
        elif step == "preview":
            lines.append("确认计划后，去掉原命令的 --preview 再执行。")
        else:
            lines.append("当前没有待迁移的数据源，无需执行迁移。")
    elif step in {"preview", "migrate"} and migration.get("blocked") and not migration.get("results"):
        lines.append("本批未执行迁移。处理阻塞项后重新预检，通过后再用原范围和 VM 参数重试。")
        commands.append('python manage.py upgrade_v4 preflight "$D"')
    elif failures:
        lines.append(
            "排除配置失败原因后，可在独立目录重试失败来源，保留原批报告。单独重试仅验收这些来源，原批其他来源仍需验收。"
        )
        ids = " ".join(map(str, failures))
        overrides = []
        for key, name in migration.get("vm_by_data_id", {}).items():
            if int(key) in failures:
                overrides.append(f"--vm-for-data-id {key} {shlex.quote(name)}")
        commands.extend(
            [
                "R=$(mktemp -d /tmp/upgrade-retry.XXXXXX)",
                'cp "$D"/preflight.json "$D"/inventory.json "$R/"',
                " ".join([f'python manage.py upgrade_v4 apply "$R" --data-ids {ids}', *overrides]),
                'python manage.py upgrade_v4 results "$R"',
            ]
        )
    elif step == "verify" and ok:
        lines.append(
            "保留报告。仅在确认交接范围后，使用 results 并加 --finalize。无输出来源继续保留旧链路。"
            if "finalize" not in report
            else "保留报告，核对交接数量和未交接来源。"
        )
    elif step == "verify" and "results" not in report:
        lines.append("验收尚未生成明细，请根据上述错误检查报告目录及前置条件，修复后重试验收。")
        commands.append('python manage.py upgrade_v4 results "$D"')
    elif not migration.get("success"):
        lines.append(
            "核对上述错误及同名 JSON，修复后使用原范围和 VM 参数重试。"
            "如需单独迁移，另建报告目录并复制原 preflight.json 和 inventory.json，"
            "运行 python manage.py upgrade_v4 apply 新目录 --data-ids 来源编号，沿用原 VM 分配。"
        )
    elif "finalize" in report:
        lines.append("修复交接失败项后，使用原参数重跑 results --finalize。")
        commands.append('python manage.py upgrade_v4 results "$D" --finalize')
    else:
        lines.append("检查组件、输入和输出。验收失败时修复后重跑本步，无需重复建链。")
        commands.append('python manage.py upgrade_v4 results "$D"')
    if len(commands) > 1:
        lines.extend(["", "在监控 API 容器的 manage.py 所在目录执行。", "", "~~~bash", *commands, "~~~"])
    return lines


def write_report(path, report):
    def read(name):
        source = path.with_name(name)
        return json.loads(source.read_text()) if source.exists() else {}

    inventory = read("inventory.json") if report["success"] or "results" in report or "blocked" in report else {}
    migration = report
    if report["step"] == "verify":
        migration = read("migrate.json") if "results" in report else {}
    path.write_text(render(report, inventory, migration), encoding="utf-8")

"""单租户升级分步入口：一次只执行一个步骤，结果文件不作为跳过执行的状态库。"""

import json
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from metadata.service import upgrade_v4 as upgrade
from metadata.service.upgrade_v4 import workflow
from metadata.service.upgrade_v4.report import write_report
from metadata.service.upgrade_v4.routes import ROUTE_MODES
from metadata.service.upgrade_v4.common import require_single_tenant
from metadata.service.upgrade_v4.migration import migrate_items, select_items
from metadata.service.upgrade_v4.inventory import primary_scene
from metadata.service.upgrade_v4.verification import assess, component_status, input_issue, inspect_items

# 函数、对象筛选参数、是否支持业务筛选、是否需要 VM。
SCENES = {
    "legacy-component": ("disable_legacy_components", "data_ids", False, False),
    "host": ("migrate_host_metrics", None, False, True),
    "system-process": ("migrate_system_processes", "data_ids", False, True),
    "system-event": ("migrate_system_events", None, False, False),
    "plugin": ("migrate_plugins", "data_ids", False, True),
    "custom-metric": ("migrate_custom_metrics", "data_ids", True, True),
    "custom-event": ("migrate_custom_events", "data_ids", True, False),
    "custom-format": ("migrate_custom_formats", "table_ids", False, False),
    "container": ("migrate_containers", "cluster_ids", True, True),
    "uptimecheck": ("migrate_uptimechecks", "task_ids", True, True),
    "builtin-metric": ("migrate_builtin_metrics", "data_ids", False, True),
}


def successful_items(report):
    return [item for item in report.get("results", []) if item.get("success") and not item.get("skipped")]


def read_reports(paths):
    """只读取本命令输出的建链结果用于选取对象，不隐式执行任何后续步骤。"""
    reports = []
    for path in paths:
        report = json.loads(Path(path).read_text())
        if report.get("step") not in {"prepare", "migrate"}:
            raise CommandError(f"{path} 不是 prepare/migrate 报告，请传建链步骤的结果文件")
        reports.append(report)
    return reports


def route_targets(items):
    return {
        "table_ids": list(dict.fromkeys(table for item in items for table in item.get("table_ids", []))),
        "spaces": list(dict.fromkeys(tuple(space) for item in items for space in item.get("spaces", []))),
    }


def run_items(ids, function):
    """每项单独记录结果；重试时可继续指定原清单或仅失败对象。"""
    results = []
    for item in dict.fromkeys(ids):
        try:
            results.append({"item": item, "success": True, "result": function(item)})
        except Exception as error:
            results.append({"item": item, "success": False, "error": str(error)})
    return {"results": results, "success": all(item["success"] for item in results)}


def check_status(ids):
    result = run_items(ids, component_status)
    for item in result["results"]:
        if item["success"]:
            state = item["result"]
            item["components_ok"] = state["ready"]
    result["success"] = bool(result["results"]) and all(item.get("components_ok", False) for item in result["results"])
    return result


class Command(BaseCommand):
    help = "单租户 V4 升级：preflight 前置检查与存储准备 → apply 批量迁移 → results 验收"

    def add_arguments(self, parser):
        steps = parser.add_subparsers(dest="step", required=True)

        def step(name, help):
            child = steps.add_parser(name, help=help)
            child.add_argument("--output", help="保存本次 JSON 结果；建议每次使用新文件名")
            return child

        def scope(child):
            child.add_argument("--data-ids", nargs="+", type=int)
            child.add_argument("--biz-ids", nargs="+", type=int)
            child.add_argument("--scenes", nargs="+", choices=[*SCENES, "apm"])

        for name, description in (
            ("preflight", "检查环境、注册存储、列出可选 VM 并保存迁移前清单"),
            ("apply", "按清单批量迁移，整批只刷新一次路由，不等待单个来源"),
            ("results", "统一检查本批组件和输入输出，可显式交接旧配置"),
        ):
            phase = steps.add_parser(name, help=description, description=description)
            phase.add_argument("directory", help="本次升级专用报告目录，三个步骤使用同一路径")
            if name == "apply":
                scope(phase)
                phase.add_argument("--all", action="store_true", help="迁移全部适用来源，不停用旧组件")
                phase.add_argument("--preview", action="store_true", help="只预览本批范围和存储分配")
                phase.add_argument("--vm-cluster-name", help="本批指标统一使用的 VM 名称，默认使用环境默认 VM")
                for selector in ("scene", "biz", "data-id"):
                    phase.add_argument(
                        f"--vm-for-{selector}",
                        nargs=2,
                        action="append",
                        default=[],
                        metavar=(selector.upper(), "VM"),
                        help="为指定范围分配 VM，可重复传入",
                    )
                phase.add_argument("--route-refresh", choices=sorted(ROUTE_MODES), default="all")
            else:
                phase.add_argument("--workers", type=int, default=4)
                phase.add_argument("--window", type=int, default=300)
                phase.add_argument("--wait-timeout", type=float, default=300, help="批量等待秒数，0 只查一次")
                phase.add_argument("--poll-interval", type=float, default=5)
            if name == "results":
                phase.add_argument("--finalize", action="store_true", help="验收成功后清理有输出的非拨测来源旧配置")

        check = step("check", "第一步：只读检查基础配置、BKBase V4 及 unify-query 连通性")
        check.add_argument("--storage-cluster-ids", nargs="+", type=int)
        check.add_argument("--data-ids", nargs="+", type=int)
        check.add_argument("--all", action="store_true", help="显式检查全部支持集群及数据源")

        for name, description in (
            ("prepare-storage", "第二步：注册引用的 Kafka/ES，检查默认 VM 和就绪状态"),
            ("storage-status", "只读重查存储就绪状态，不重复注册"),
        ):
            storage = step(name, description)
            storage.add_argument(
                "--storage-cluster-ids", nargs="+", type=int, help="只处理指定 Kafka/ES；默认 VM 始终检查"
            )
            storage.add_argument("--wait-timeout", type=float, default=60, help="状态等待秒数，0 表示只查一次")
            storage.add_argument("--poll-interval", type=float, default=5, help="状态重查间隔秒数")
            if name == "prepare-storage":
                storage.add_argument("--skip-status", action="store_true", help="只注册，之后单独查状态")

        inventory = step("inventory", "第三步：只读迁移前盘点，不按 created_from 跳过")
        inventory.add_argument("--scene", choices=[*SCENES, "log", "apm"])
        inventory.add_argument("--data-ids", nargs="+", type=int)
        inventory.add_argument("--biz-ids", nargs="+", type=int)
        inventory.add_argument(
            "--capture-baseline", action="store_true", help="检查 Kafka 与 ES 样本并保存基线，须指定 --output"
        )
        inventory.add_argument("--skip-kafka", action="store_true")
        inventory.add_argument("--skip-output", action="store_true")
        inventory.add_argument("--window", type=int, default=300)
        inventory.add_argument("--workers", type=int, default=4)

        for name, description in (
            ("migrate", "第四步：按第三步清单逐场景迁移，默认不等待、不刷新路由"),
            ("verify", "独立验收组件、Kafka 与目标输出，引用迁移前基线"),
        ):
            phase = step(name, description)
            phase.add_argument("--from-inventory", required=True)
            scope(phase)
            phase.add_argument("--wait-timeout", type=float, default=0)
            phase.add_argument("--poll-interval", type=float, default=5)
            if name == "migrate":
                phase.add_argument("--all", action="store_true", help="显式迁移清单内全部适用来源，不自动停用旧组件")
                phase.add_argument("--vm-cluster-name", help="默认使用默认 VM；配合筛选条件给不同批次指定不同 VM")
                phase.add_argument("--check-status", action="store_true")
                phase.add_argument("--route-refresh", choices=sorted(ROUTE_MODES), default="none")
                phase.add_argument("--no-publish", action="store_true")
            else:
                phase.add_argument("--from-migration", help="只检查迁移报告中的成功对象及实际目标 DataID")
                phase.add_argument("--skip-components", action="store_true")
                phase.add_argument("--skip-kafka", action="store_true")
                phase.add_argument("--skip-output", action="store_true")
                phase.add_argument("--window", type=int, default=300)
                phase.add_argument("--workers", type=int, default=4)

        kafka = step("register-kafka", "将选定 Kafka 注册到 GSE")
        kafka.add_argument("--storage-cluster-ids", nargs="+", type=int, required=True)
        clusters = step("register-clusters", "将选定存储集群注册到 BKBase")
        clusters.add_argument("--storage-cluster-ids", nargs="+", type=int, required=True)
        clusters.add_argument("--namespaces", nargs="+", choices=["bkmonitor", "bklog"])

        prepare = step("prepare", "按单个场景申请或更新链路，不自动收尾")
        prepare.add_argument("scene", choices=SCENES)
        prepare.add_argument("--data-ids", nargs="+", type=int)
        prepare.add_argument("--table-ids", nargs="+")
        prepare.add_argument("--bcs-cluster-ids", dest="cluster_ids", nargs="+")
        prepare.add_argument("--task-ids", nargs="+", type=int)
        prepare.add_argument("--biz-ids", dest="bk_biz_ids", nargs="+", type=int)
        prepare.add_argument("--all", action="store_true", help="只执行当前场景的全部适用对象")
        prepare.add_argument("--vm-cluster-name")
        prepare.add_argument("--data-bk-biz-id", type=int)
        prepare.add_argument("--kind", choices=["metrics", "events", "both"], default="both", help="仅适用于 container")
        prepare.add_argument("--route-refresh", choices=sorted(ROUTE_MODES), default="none")
        prepare.add_argument("--no-publish", action="store_true")
        prepare.add_argument("--check-status", action="store_true", help="可选：建链后查询本批已登记组件状态，不等待")

        for name, description in (
            ("status", "查询指定 DataID 的已登记组件状态，不重新 apply"),
            ("sync-metrics", "同步已接 VM 时序组的指标元数据，不查询样本或切归属"),
        ):
            child = step(name, description)
            selection = child.add_mutually_exclusive_group(required=True)
            selection.add_argument("--data-ids", nargs="+", type=int)
            selection.add_argument("--from-report", nargs="+", help="读取迁移报告的成功目标 DataID")
            if name == "sync-metrics":
                child.add_argument("--route-refresh", choices=sorted(ROUTE_MODES), default="none")
                child.add_argument("--no-publish", action="store_true")

        routes = step("routes", "独立刷新指定对象，支持合并多个 prepare 报告")
        routes.add_argument("--from-report", nargs="+")
        routes.add_argument("--table-ids", nargs="+")
        routes.add_argument("--spaces", nargs="+", help="例如 bkcc__2 bkcc__3")
        routes.add_argument("--mode", choices=sorted(ROUTE_MODES), required=True)
        routes.add_argument("--no-publish", action="store_true")

        finalize = step("finalize", "验收后显式切换 DataID 归属并清理 Transfer")
        finalize.add_argument("--data-ids", nargs="+", type=int, required=True)
        status_check = finalize.add_mutually_exclusive_group()
        status_check.add_argument("--check-status", dest="check_status", action="store_true", default=True)
        status_check.add_argument(
            "--skip-status-check",
            dest="check_status",
            action="store_false",
            help="显式跳过远端就绪检查；本地范围和链路检查仍强制执行",
        )
        switch = step("switch-uptime", "显式切换拨测任务到独立 DataID，默认不部署")
        switch.add_argument("--task-ids", nargs="+", type=int, required=True)
        switch.add_argument("--deploy-running", action="store_true")
        deploy = step("deploy-uptime", "显式部署指定拨测任务，可用于失败重试")
        deploy.add_argument("--task-ids", nargs="+", type=int, required=True)

    def handle(self, *args, **options):
        step = options["step"]
        if options.get("directory"):
            directory = Path(options["directory"])
            try:
                require_single_tenant()
                if step == "preflight":
                    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            except (ValueError, OSError) as error:
                raise CommandError(str(error)) from error
            if step in {"apply", "results"}:
                options["from_inventory"] = str(directory / "inventory.json")
            if step == "apply":
                preflight = directory / "preflight.json"
                if not preflight.exists() or not json.loads(preflight.read_text()).get("success"):
                    raise CommandError(f"请先在同一目录完成 preflight：{directory}")
                step = "preview" if options["preview"] else "migrate"
            elif step == "results":
                options["from_migration"] = str(directory / "migrate.json")
                step = "verify"
            options["output"] = str(directory / (step + ".json"))
        report = {
            "step": step,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "parameters": {
                key: value
                for key, value in options.items()
                if key not in {"stdout", "stderr", "output", "skip_checks", "pythonpath"}
            },
        }
        # 在任何写动作前打开结果文件，避免操作完才发现输出目录不可写。
        output = None
        if options.get("output"):
            path = Path(options["output"])
            inputs = list(options.get("from_report") or []) + [
                options.get("from_inventory"),
                options.get("from_migration"),
            ]
            if path.resolve() in {Path(value).resolve() for value in inputs if value}:
                raise CommandError("--output 不能覆盖本次 --from-report 输入文件")
            try:
                output = path.open("w")
            except OSError as error:
                raise CommandError(f"无法打开结果文件，未执行操作：{error}") from error
        try:
            try:
                report.update(self.execute_step(options))
            except Exception as error:
                report.update(success=False, error=str(error))
            if options.get("directory") and not report["success"]:
                report["next_step"] = {
                    "preflight": "按 error 修复问题，使用同一目录重跑 preflight，成功后再执行 apply。",
                    "preview": "按 preview.md 修复问题后，使用原范围和 VM 参数重跑 apply --preview。",
                    "migrate": "按 migrate.md 检查失败项，修复后用原参数重试 apply，或按 DataID 单独重试。",
                    "verify": "查看 verify.md，按失败项修复后重试 results。仅交接失败时保留 --finalize 参数。",
                }[step]
                if report.get("blocked") and not report.get("results"):
                    report["next_step"] = "按 blocked 中的 DataID 修复问题，同目录重跑 preflight，成功后再执行 apply。"
            report["finished_at"] = datetime.now(timezone.utc).isoformat()
            encoded = json.dumps(report, ensure_ascii=False, indent=2, cls=DjangoJSONEncoder)
            if output:
                output.write(encoded + "\n")
                output.flush()
            if options.get("directory"):
                markdown = path.with_suffix(".md")
                try:
                    write_report(markdown, report)
                except (OSError, json.JSONDecodeError) as error:
                    self.stderr.write(f"无法生成 Markdown，请查看 {path}。{error}")
                else:
                    self.stdout.write(f"升级报告：{markdown}")
                for key, value in report.get("display", report.get("summary", {})).items():
                    self.stdout.write(f"{key}：{value}")
                self.stdout.write("执行成功" if report.get("success") else "执行未完成")
                self.stdout.write(f"详细报告：{options['output']}")
                if report.get("error"):
                    self.stderr.write(str(report["error"]))
            else:
                self.stdout.write(encoded)
        finally:
            if output:
                output.close()
        if not report.get("success", False):
            raise CommandError("本步骤未全部完成，请查看 JSON 报告；不自动执行下一步")

    def execute_step(self, options):
        step = options["step"]
        if step not in {"check", "inventory", "status", "verify"}:
            require_single_tenant()
        if step == "preflight":
            return self.preflight(options)
        if step == "check":
            return self.check_prerequisites(options)
        if step in {"prepare-storage", "storage-status"}:
            if options["wait_timeout"] < 0 or options["poll_interval"] <= 0:
                raise CommandError("--wait-timeout 必须 >= 0，--poll-interval 必须 > 0")
            return upgrade.prepare_storage(
                options.get("storage_cluster_ids"),
                register=step == "prepare-storage",
                check_status=not options.get("skip_status", False),
                wait_timeout=options["wait_timeout"],
                poll_interval=options["poll_interval"],
            )
        if step == "inventory":
            if options["capture_baseline"] and not options.get("output"):
                raise CommandError("采集迁移前基线必须指定 --output，供第四步引用")
            self.validate_inspection(options)
            report = upgrade.inventory(options.get("data_ids"), scene=options.get("scene"))
            report["items"] = select_items(report["items"], biz_ids=options.get("biz_ids"))
            if "summary" in report:
                report["summary"] = {
                    "total": len(report["items"]),
                    "states": dict(Counter(item["state"] for item in report["items"])),
                    "scenes": {
                        **dict.fromkeys(report["summary"]["scenes"], 0),
                        **Counter(primary_scene(item["scenes"]) for item in report["items"]),
                    },
                }
            if options["capture_baseline"]:
                report["baseline"] = inspect_items(
                    report["items"],
                    before_migration=True,
                    check_kafka=not options["skip_kafka"],
                    check_output=not options["skip_output"],
                    window=options["window"],
                    workers=options["workers"],
                )
            return report
        if step in {"migrate", "verify", "apply", "results"}:
            return self.migrate_or_verify(options)
        if step == "prepare":
            return self.prepare(options)
        if step in {"status", "sync-metrics"}:
            ids = options.get("data_ids")
            if ids is None:
                ids = [
                    target
                    for report in read_reports(options["from_report"])
                    for item in successful_items(report)
                    for target in item.get("target_data_ids", [item["data_id"]] if "data_id" in item else [])
                ]
            if step == "sync-metrics":
                return upgrade.sync_metric_metadata(
                    ids, route_refresh=options["route_refresh"], is_publish=not options["no_publish"]
                )
            return check_status(ids)
        if step == "routes":
            items = [
                item for report in read_reports(options.get("from_report") or []) for item in successful_items(report)
            ]
            spaces = []
            for space in options.get("spaces") or []:
                space_type, sep, space_id = space.partition("__")
                if not sep or not space_type or not space_id:
                    raise CommandError(f"空间格式应为 type__id：{space}")
                spaces.append((space_type, space_id))
            items.append({"table_ids": options.get("table_ids") or [], "spaces": spaces})
            targets = route_targets(items)
            if not targets["table_ids"] and not targets["spaces"]:
                raise CommandError("未匹配到路由对象")
            if options["mode"] == "space" and not targets["spaces"]:
                raise CommandError("未匹配到空间路由对象")
            if options["mode"] in {"rt", "data_label", "rt_and_data_label"} and not targets["table_ids"]:
                raise CommandError("未匹配到结果表路由对象")
            result = {"targets": targets}
            try:
                result["routes"] = upgrade.refresh_routes(
                    **targets, mode=options["mode"], is_publish=not options["no_publish"]
                )
                result["success"] = True
            except Exception as error:
                result.update(success=False, error=str(error))
            return result
        if step == "register-kafka":
            return run_items(options["storage_cluster_ids"], lambda value: upgrade.register_kafka_to_gse([value]))
        if step == "register-clusters":
            return run_items(
                options["storage_cluster_ids"],
                lambda value: upgrade.register_clusters([value], namespaces=options.get("namespaces")),
            )
        if step == "finalize":

            def finalize(value):
                if options["check_status"] and not check_status([value])["success"]:
                    raise CommandError(f"DataID {value} 已登记组件未全部就绪，本项未收尾")
                return upgrade.finalize_transfer([value])

            return run_items(options["data_ids"], finalize)
        if step == "switch-uptime":
            return run_items(
                options["task_ids"],
                lambda value: upgrade.switch_uptimecheck_tasks([value], deploy=options["deploy_running"]),
            )
        if step == "deploy-uptime":
            return run_items(options["task_ids"], lambda value: upgrade.deploy_uptimecheck_tasks([value]))
        raise CommandError(f"未知步骤：{step}")

    @staticmethod
    def validate_inspection(options):
        if options.get("window", 1) <= 0 or options.get("workers", 1) <= 0:
            raise CommandError("--window 和 --workers 必须大于 0")
        if options.get("wait_timeout", 0) < 0 or options.get("poll_interval", 1) <= 0:
            raise CommandError("--wait-timeout 必须 >= 0，--poll-interval 必须 > 0")

    def preflight(self, options):
        self.validate_inspection(options)
        check = self.check_prerequisites({"all": False})
        if not check["success"]:
            return {"success": False, "check": check, "error": "基础环境检查失败，请查看报告中的 check"}
        storage = upgrade.prepare_storage(
            sync_missing_vm=True, wait_timeout=options["wait_timeout"], poll_interval=options["poll_interval"]
        )
        if not storage["success"]:
            errors = [r["error"] for r in storage["results"] if r.get("error")]
            return {
                "success": False,
                "storage": storage,
                "error": "存储准备失败：" + ("；".join(errors) or "请查看 storage.status.problems"),
            }
        choices = workflow.vm_choices()
        if choices["default"] not in choices["available"]:
            return {
                "success": False,
                "vm_choices": choices,
                "error": "默认 VM 不存在或未就绪，请检查 BKBase 集群状态后重跑 preflight",
            }
        baseline = Path(options["directory"]) / "inventory.json"
        first_run = not baseline.exists()
        if first_run:
            inventory = upgrade.inventory()
            if not inventory["success"]:
                return {"success": False, "error": inventory.get("error") or "盘点失败", "inventory": inventory}
            items = inventory["items"]
        else:
            # 重试时复查原范围的现状，首次通过的迁移前样本仍供 results 对照。
            inventory = json.loads(baseline.read_text())
            items = workflow.batch_sources(inventory["items"])
        inspection = inspect_items(items, before_migration=True, window=options["window"], workers=options["workers"])
        blocked = {item["data_id"]: item["reasons"] for item in items if item["state"] == "blocked"}
        for row in inspection["results"]:
            kafka = row.get("kafka", {})
            if kafka.get("state") == "error" and not input_issue(kafka):
                blocked.setdefault(row["data_id"], []).append(f"Kafka 输入检查失败：{kafka['error']}")
            if kafka.get("state") == "future_time":
                blocked.setdefault(row["data_id"], []).append("输入业务时间超前超过一分钟，请核对上报时区和时钟")
            for output in row.get("outputs", []):
                if output["state"] == "error":
                    blocked.setdefault(row["data_id"], []).append(
                        f"结果表 {output['table_id']} 查询失败：{output['error']}"
                    )
        if blocked:
            return {
                "success": False,
                "blocked": blocked,
                "error": "数据源预检未通过，请按 blocked 中的 DataID 和原因处理",
                "source_names": {
                    str(item["data_id"]): item["data_name"] for item in items if item["data_id"] in blocked
                },
                "summary": {"需单独处理": list(blocked)},
            }
        save_baseline = first_run
        pending = {item["data_id"] for item in items if item["state"] == "pending"}
        if first_run:
            inventory.update(step="inventory", baseline=inspection)
        else:
            # 只补录首次跳过、本次启用的来源，保留其他来源的原始样本。
            samples = inventory["baseline"]["results"]
            current = {row["data_id"]: row for row in inspection["results"]}
            for index, row in enumerate(samples):
                if row.get("skipped") == "skipped" and row["data_id"] in pending:
                    samples[index] = current[row["data_id"]]
                    save_baseline = True
        if save_baseline:
            baseline.write_text(json.dumps(inventory, ensure_ascii=False, indent=2, cls=DjangoJSONEncoder))
        return {
            "success": True,
            "check": check,
            "storage": storage,
            "vm_choices": choices,
            "sources": [
                {key: item[key] for key in ("data_id", "data_name", "state", "reasons")}
                for item in items
                if item["state"] != "excluded"
            ],
            "summary": {
                "默认 VM": choices["default"],
                "可用 VM": choices["available"],
                "未就绪 VM": choices["unavailable"],
                "升级前清单": str(baseline),
                "可迁移": len(pending),
            },
        }

    def apply_batch(self, live, options):
        pending, plan = workflow.plan_batch(live, options)
        if plan["blocked"]:
            return {**plan, "success": False, "error": "本批存在阻塞项，未执行迁移。请修复后重新预检"}
        if not pending:
            return {**plan, "success": False, "error": "本批没有可迁移的来源"}
        if options["preview"]:
            plan["planned"] = [item["data_id"] for item in pending]
            plan["summary"]["来源与 VM"] = plan["vm_by_data_id"]
            return {**plan, "success": True}

        report = migrate_items(pending, vm_by_data_id=plan["vm_by_data_id"])
        report.update(plan, matched_count=len(live), configuration_success=report["success"], ready_checked=False)
        active = successful_items(report)
        report["targets"] = route_targets(active)
        report["summary"].update(
            {
                "配置成功": len(active),
                "配置失败": [r["data_id"] for r in report["results"] if not r["success"]],
            }
        )
        if not active:
            return {**report, "success": False, "error": "没有成功迁移的来源，请查看 results"}
        try:
            tasks = workflow.uptime_tasks(active, pending)
            if tasks:
                switched = run_items(tasks, lambda task_id: upgrade.switch_uptimecheck_tasks([task_id], deploy=True))
                report["uptime"] = switched
                report["success"] &= switched["success"]
                report["summary"]["拨测切换失败"] = [r["item"] for r in switched["results"] if not r["success"]]
            ids = [target for r in active for target in r.get("target_data_ids", [r["data_id"]])]
            report["metrics"] = upgrade.sync_metric_metadata(ids)
            report["success"] &= report["metrics"]["success"]
            report["summary"]["指标同步失败"] = [r["item"] for r in report["metrics"]["results"] if not r["success"]]
            if options["route_refresh"] != "none":
                report["routes"] = upgrade.refresh_routes(**report["targets"], mode=options["route_refresh"])
        except Exception as error:
            report.update(success=False, error=str(error))
        return report

    def migrate_or_verify(self, options):
        self.validate_inspection(options)
        if options["step"] in {"migrate", "apply"}:
            selected = any(options.get(key) for key in ("data_ids", "biz_ids", "scenes"))
            if bool(options.get("all")) == selected:
                raise CommandError(f"{options['step']} 必须指定筛选条件或 --all，二者不能同时使用")
        baseline = json.loads(Path(options["from_inventory"]).read_text())
        if options.get("directory") and not baseline.get("success"):
            raise CommandError("请先完成 preflight")
        if baseline.get("step") != "inventory":
            raise CommandError("--from-inventory 必须是第三步 inventory 报告")
        selected = select_items(
            baseline["items"],
            data_ids=options.get("data_ids"),
            biz_ids=options.get("biz_ids"),
            scenes=options.get("scenes"),
        )
        requested = set(options.get("data_ids") or [])
        missing = requested - {item["data_id"] for item in baseline["items"]}
        if missing:
            raise CommandError(f"DataID 不在基线中，请重新盘点：{sorted(missing)}")
        # 基线限定范围，执行时重读启停、表与使用方；基线不是跳过操作的完成标记。
        if options["step"] == "apply":
            return self.apply_batch(workflow.batch_sources(selected), options)
        if not options.get("from_migration"):
            live = upgrade.inventory([item["data_id"] for item in selected])["items"]
        since = None
        if options["step"] == "migrate":
            if not options.get("output"):
                raise CommandError("迁移必须指定 --output，保留部分成功与失败结果")
            result = migrate_items(
                live,
                vm_cluster_name=options.get("vm_cluster_name"),
                include_legacy="legacy-component" in (options.get("scenes") or []),
            )
            result["matched_count"] = len(live)
            result["success"] &= bool(live)
            result["configuration_success"] = result["success"]
            result["ready_checked"] = options["check_status"]
            targets = route_targets(successful_items(result))
            result["targets"] = targets
            if options["route_refresh"] != "none":
                try:
                    result["routes"] = upgrade.refresh_routes(
                        **targets, mode=options["route_refresh"], is_publish=not options["no_publish"]
                    )
                except Exception as error:
                    result.update(success=False, route_error=str(error))
            if options["check_status"]:
                ids = {
                    target
                    for item in successful_items(result)
                    for target in item.get("target_data_ids", [item["data_id"]])
                }
                live = upgrade.inventory(sorted(ids))["items"]
                result["verification"] = (
                    self.verify_wait(live, baseline, options, components_only=True)
                    if ids
                    else {"success": True, "results": [], "skipped": "本批没有需要检查 V4 组件的对象"}
                )
                result["success"] &= result["verification"]["success"]
            if not result["configuration_success"]:
                result["message"] = "配置未全部完成，请按 results 中的失败项重试"
            elif result.get("route_error"):
                result["message"] = "配置已完成，路由刷新失败；请单独重试 routes"
            elif options["check_status"] and not result["verification"]["success"]:
                result["message"] = "配置已完成，但组件尚未全部 Ready；请检查原因并单独运行 verify，无需再次注册或建链"
            else:
                result["message"] = "配置步骤已完成；实际输入与目标输出请使用独立 verify 验收"
            return result
        if options.get("from_migration"):
            migration = json.loads(Path(options["from_migration"]).read_text())
            if migration.get("step") != "migrate":
                raise CommandError("--from-migration 必须是 migrate 报告")
            selected_ids = {item["data_id"] for item in selected}
            ids = {
                target
                for item in successful_items(migration)
                if item["data_id"] in selected_ids
                for target in item.get("target_data_ids", [item["data_id"]])
            }
            live = upgrade.inventory(sorted(ids))["items"]
            targets_by_id = {
                target: item.get("table_ids", [])
                for item in successful_items(migration)
                for target in item.get("target_data_ids", [item["data_id"]])
            }
            for item in live:
                if "plugin" in item["scenes"]:
                    item["verification_table_ids"] = targets_by_id[item["data_id"]]
            since = datetime.fromisoformat(migration["started_at"]).timestamp()
        result = self.verify_wait(live, baseline, options, since=since)
        if options["step"] == "results":
            if not migration.get("success"):
                result.update(success=False, error="本批迁移未全部成功，已检查成功项，请先修复迁移失败项")
            if options["finalize"] and result["success"]:
                ids = workflow.verified_sources(successful_items(migration), result)
                finalized = run_items(ids, lambda data_id: upgrade.finalize_transfer([data_id]))
                result["finalize"] = finalized
                result["success"] &= finalized["success"]
            result["display"] = {
                "已查到数据": result["summary"].get("has_output", 0),
                "待复查编号": [
                    r["data_id"]
                    for r in result["results"]
                    if r["assessment"]["state"] not in {"has_output", "existing_input_issue"}
                ],
                "需单独处理": list(migration.get("blocked", {})),
            }
            if "finalize" in result:
                rows = result["finalize"]["results"]
                result["display"]["已交接"] = sum(row["success"] for row in rows)
                result["display"]["交接失败编号"] = [row["item"] for row in rows if not row["success"]]
        return result

    def verify_wait(self, items, baseline, options, *, components_only=False, since=None):
        previous = {item["data_id"]: item for item in baseline.get("baseline", {}).get("results", [])}
        deadline = time.monotonic() + options["wait_timeout"]
        while True:
            report = inspect_items(
                items,
                check_components=not options.get("skip_components", False),
                check_kafka=not components_only and not options.get("skip_kafka", False),
                check_output=not components_only and not options.get("skip_output", False),
                window=options.get("window", 300),
                workers=options.get("workers", 4),
                since=since,
            )
            for item in report["results"]:
                item["assessment"] = assess(item, previous.get(item["data_id"]))
            report["summary"] = dict(Counter(item["assessment"]["state"] for item in report["results"]))
            report["success"] = bool(items) and all(item["assessment"]["success"] for item in report["results"])
            if report["success"] or time.monotonic() >= deadline:
                return report
            time.sleep(min(options["poll_interval"], max(0, deadline - time.monotonic())))

    def check_prerequisites(self, options):
        config = upgrade.check_settings()
        connection = upgrade.check_bkbase_api()
        query = upgrade.check_unify_query_api()
        runtime = upgrade.check_runtime()
        result = {
            "config": config,
            "bkbase_api": connection,
            "unify_query_api": query,
            "runtime": runtime,
            "success": bool(
                config["single_tenant"]
                and config["v4_enabled"]
                and config.get("data_bk_biz_id")
                and connection["success"]
                and query["success"]
                and runtime["success"]
            ),
        }
        for flag, function, key, id_key in (
            ("storage_cluster_ids", upgrade.check_cluster_registration, "clusters", "cluster_id"),
            ("data_ids", upgrade.check_data_sources, "data_sources", "data_id"),
        ):
            ids = options.get(flag)
            if ids is not None or options["all"]:
                values = function(None if options["all"] else ids)
                result[key] = values
                missing = sorted(set(ids or []) - {value[id_key] for value in values})
                result[f"missing_{key}"] = missing
                if missing:
                    result["success"] = False
        if "clusters" in result:
            result["success"] &= all(
                namespace["registered"]
                for cluster in result["clusters"]
                for namespace in cluster["namespaces"].values()
            )
        return result

    def prepare(self, options):
        scene = options["scene"]
        function, selector, supports_biz, needs_vm = SCENES[scene]
        selectors = ("data_ids", "table_ids", "cluster_ids", "task_ids", "bk_biz_ids")
        for key in selectors:
            if options.get(key) is not None and key != selector and not (key == "bk_biz_ids" and supports_biz):
                raise CommandError(f"{scene} 不支持筛选参数 {key}")
        selected = any(options.get(key) is not None for key in selectors)
        if options["all"] and selected:
            raise CommandError("--all 与局部筛选参数不能同时使用")
        if selector and not selected and not options["all"]:
            raise CommandError(f"{scene} 需要明确指定对象/业务或 --all")
        if scene == "builtin-metric" and options.get("data_ids") is None:
            raise CommandError("平台内置指标需要显式 --data-ids")
        if scene != "container" and options["kind"] != "both":
            raise CommandError("--kind 仅适用于 container")
        needs_vm = needs_vm and not (scene == "container" and options["kind"] == "events")
        if needs_vm and not options.get("vm_cluster_name"):
            raise CommandError(f"{scene} 需要 --vm-cluster-name")
        kwargs = {"route_refresh": "none"}
        if selector:
            kwargs[selector] = options.get(selector)
        if supports_biz:
            kwargs["bk_biz_ids"] = options.get("bk_biz_ids")
        if needs_vm:
            kwargs["vm_cluster_name"] = options["vm_cluster_name"]
        if options.get("data_bk_biz_id") is not None:
            if scene not in {"host", "system-process", "system-event"}:
                raise CommandError("--data-bk-biz-id 仅适用于系统内置场景")
            kwargs["data_bk_biz_id"] = options["data_bk_biz_id"]
        if scene == "container":
            kwargs.update(metrics=options["kind"] != "events", events=options["kind"] != "metrics")
        result = getattr(upgrade, function)(**kwargs)
        result["success"] = bool(result["results"]) and all(item["success"] for item in result["results"])
        result["matched_count"] = len(result["results"])
        if not result["results"]:
            result["error"] = "未匹配到可执行对象"
        if options["check_status"]:
            ids = [item["data_id"] for item in successful_items(result) if "data_id" in item]
            result["status"] = (
                check_status(ids)
                if ids
                else {"success": True, "results": [], "skipped": "本批没有需要检查 V4 组件的对象"}
            )
            result["success"] &= result["status"]["success"]
        # 即使部分对象失败，也保留已成功对象的路由目标；刷新失败只重跑 routes。
        result["targets"] = route_targets(successful_items(result))
        if options["route_refresh"] != "none":
            try:
                result["routes"] = upgrade.refresh_routes(
                    **result["targets"], mode=options["route_refresh"], is_publish=not options["no_publish"]
                )
            except Exception as error:
                result.update(success=False, route_error=str(error))
        return result

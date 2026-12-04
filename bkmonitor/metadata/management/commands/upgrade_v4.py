"""单租户升级分步入口：一次只执行一个步骤，结果文件不作为跳过执行的状态库。"""

import json
from datetime import datetime, timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from metadata.service import upgrade_v4 as upgrade
from metadata.service.upgrade_v4.routes import ROUTE_MODES

# 函数、对象筛选参数、是否支持业务筛选、是否需要 VM。
SCENES = {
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
        if report.get("step") != "prepare":
            raise CommandError(f"{path} 不是 prepare 报告，请传建链步骤的结果文件")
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
    result = run_items(ids, upgrade.check_data_link)
    for item in result["results"]:
        if item["success"]:
            state = item["result"]
            item["components_ok"] = bool(state["links"] and state["components"]) and all(
                component["status"] == "Ok" for component in state["components"]
            )
    result["success"] = bool(result["results"]) and all(item.get("components_ok", False) for item in result["results"])
    return result


class Command(BaseCommand):
    help = "单租户 V4 升级：检查/注册/建链/状态/路由/收尾分别执行，不提供一键全跑"

    def add_arguments(self, parser):
        steps = parser.add_subparsers(dest="step", required=True)

        def step(name, help):
            child = steps.add_parser(name, help=help)
            child.add_argument("--output", help="保存本次 JSON 结果；建议每次使用新文件名")
            return child

        check = step("check", "只读检查配置、选定集群注册和数据源")
        check.add_argument("--storage-cluster-ids", nargs="+", type=int)
        check.add_argument("--data-ids", nargs="+", type=int)
        check.add_argument("--all", action="store_true", help="显式检查全部支持集群及数据源")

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

        status = step("status", "查询指定 DataID 的已登记组件状态，不重新 apply")
        selection = status.add_mutually_exclusive_group(required=True)
        selection.add_argument("--data-ids", nargs="+", type=int)
        selection.add_argument("--from-report", nargs="+", help="读取 prepare 报告中成功且未跳过的 DataID")

        routes = step("routes", "独立刷新指定对象，支持合并多个 prepare 报告")
        routes.add_argument("--from-report", nargs="+")
        routes.add_argument("--table-ids", nargs="+")
        routes.add_argument("--spaces", nargs="+", help="例如 bkcc__2 bkcc__3")
        routes.add_argument("--mode", choices=sorted(ROUTE_MODES), required=True)
        routes.add_argument("--no-publish", action="store_true")

        finalize = step("finalize", "验收后显式切换 DataID 归属并清理 Transfer")
        finalize.add_argument("--data-ids", nargs="+", type=int, required=True)
        finalize.add_argument(
            "--check-status", action="store_true", help="可选：清理前检查组件状态，未就绪的对象不收尾"
        )
        switch = step("switch-uptime", "显式切换拨测任务到独立 DataID，默认不部署")
        switch.add_argument("--task-ids", nargs="+", type=int, required=True)
        switch.add_argument("--deploy-running", action="store_true")
        deploy = step("deploy-uptime", "显式部署指定拨测任务，可用于失败重试")
        deploy.add_argument("--task-ids", nargs="+", type=int, required=True)

    def handle(self, *args, **options):
        report = {
            "step": options["step"],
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
            if path.resolve() in {Path(value).resolve() for value in options.get("from_report") or []}:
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
            report["finished_at"] = datetime.now(timezone.utc).isoformat()
            encoded = json.dumps(report, ensure_ascii=False, indent=2, cls=DjangoJSONEncoder)
            if output:
                output.write(encoded + "\n")
                output.flush()
            self.stdout.write(encoded)
        finally:
            if output:
                output.close()
        if not report.get("success", False):
            raise CommandError("本步骤未全部完成，请查看 JSON 报告；不自动执行下一步")

    def execute_step(self, options):
        step = options["step"]
        if step == "check":
            return self.check_prerequisites(options)
        if step == "prepare":
            return self.prepare(options)
        if step == "status":
            ids = options.get("data_ids")
            if ids is None:
                ids = [
                    item["data_id"]
                    for report in read_reports(options["from_report"])
                    for item in successful_items(report)
                    if "data_id" in item
                ]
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

    def check_prerequisites(self, options):
        config = upgrade.check_settings()
        result = {"config": config, "success": config["single_tenant"] and config["v4_enabled"]}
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
        result["success"] = all(item["success"] for item in result["results"])
        result["matched_count"] = len(result["results"])
        if options["check_status"]:
            ids = [item["data_id"] for item in successful_items(result) if "data_id" in item]
            result["status"] = check_status(ids)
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

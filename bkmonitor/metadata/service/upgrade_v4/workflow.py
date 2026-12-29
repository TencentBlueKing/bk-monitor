"""面向运维的分批升级。预览和执行共用同一份存储分配逻辑。"""

from collections import Counter

from metadata import models
from metadata.service.upgrade_v4.inventory import inventory
from metadata.service.upgrade_v4.migration import select_items
from metadata.service.upgrade_v4.prerequisites import wait_storage_status


def vm_choices():
    """一次查询所有已登记 VM 的状态，未选用的非默认 VM 不阻塞升级。"""
    clusters = list(
        models.ClusterInfo.objects.filter(bk_tenant_id="system", cluster_type=models.ClusterInfo.TYPE_VM)
        .order_by("cluster_id")
        .values_list("cluster_id", "cluster_name", "is_default_cluster")
    )
    status = wait_storage_status([pk for pk, _, _ in clusters], wait_timeout=0)
    unavailable = {item["cluster_id"] for item in status["problems"]}
    return {
        "default": next((name for _, name, default in clusters if default), None),
        "available": [name for pk, name, _ in clusters if pk not in unavailable],
        "unavailable": [name for pk, name, _ in clusters if pk in unavailable],
    }


def allocate_vms(items, choices, *, vm_cluster_name=None, by_scene=(), by_biz=(), by_data_id=()):
    """按来源整体分配。更具体的范围覆盖前面的分配，事件和 Trace 不进入 VM 分配。"""
    metrics = [item for item in items if item["target_storage"]["type"] == "vm"]
    default = vm_cluster_name or choices["default"]
    assigned = {item["data_id"]: default for item in metrics}
    for key, rules in (("scenes", by_scene), ("biz_ids", by_biz), ("data_ids", by_data_id)):
        for value, name in rules:
            selected = select_items(metrics, **{key: [value if key == "scenes" else int(value)]})
            if not selected:
                raise ValueError(f"VM 分配条件 {key}={value} 未匹配本批指标来源")
            for item in selected:
                assigned[item["data_id"]] = name

    for name in set(assigned.values()):
        if name not in choices["available"]:
            raise ValueError(f"VM {name} 不存在或未就绪，可选 VM：{choices['available']}")
    return assigned


def plan_batch(items, options):
    blocked = {item["data_id"]: item["reasons"] for item in items if item["state"] == "blocked"}
    skipped = {i["data_id"]: i["reasons"] for i in items if i["state"] in {"skipped", "retired"}}
    pending = [item for item in items if item["state"] == "pending"]
    # 有阻塞项时整批停止，避免 VM 分配条件掩盖来源的阻塞原因。
    choices, assigned = {}, {}
    if not blocked:
        choices = vm_choices()
        assigned = allocate_vms(
            pending,
            choices,
            vm_cluster_name=options["vm_cluster_name"],
            by_scene=options["vm_for_scene"],
            by_biz=options["vm_for_biz"],
            by_data_id=options["vm_for_data_id"],
        )
    summary = {
        "待迁移": len(pending),
        "指标分配": dict(Counter(assigned.values())),
        "需单独处理": list(blocked),
        "跳过": len(skipped),
    }
    return pending, {
        "summary": summary,
        "vm_choices": choices,
        "vm_by_data_id": assigned,
        "blocked": blocked,
        "skipped": skipped,
    }


def batch_sources(selected):
    uptime_sources = {
        use["task_id"]: item["data_id"]
        for item in selected
        for use in item["consumers"]
        if use["scene"] == "uptimecheck"
    }
    return inventory([item["data_id"] for item in selected], uptime_sources=uptime_sources)["items"]


def uptime_tasks(active, pending):
    """只给本次已成功建链且尚未切换的运行中任务下发。"""
    running = {
        use["task_id"]
        for item in pending
        for use in item["consumers"]
        if use["scene"] == "uptimecheck" and use["enabled"] and not use["independent"]
    }
    return [
        task
        for row in active
        if "uptimecheck" in row["scenes"]
        for target in row.get("results", [])
        if not target.get("skipped")
        for task in target.get("task_ids", [])
        if task in running
    ]


def verified_sources(active, verification):
    """仅从本次验收通过且有输出的原始来源中选取，不清理拨测共享来源。"""
    passed = {row["data_id"] for row in verification["results"] if row["assessment"]["state"] == "has_output"}
    return [row["data_id"] for row in active if row["data_id"] in passed and "uptimecheck" not in row["scenes"]]

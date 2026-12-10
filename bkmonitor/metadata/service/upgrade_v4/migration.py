"""按基线清单选择来源并逐项迁移；不根据历史成功结果跳过 apply。"""

from metadata import models
from metadata.service.upgrade_v4 import builtin, events, metrics, plugins, uptimecheck
from metadata.service.upgrade_v4.common import changed, require_single_tenant, set_option
from metadata.service.upgrade_v4.inventory import primary_scene
from metadata.service.upgrade_v4.legacy import LEGACY_COMPONENT_ETLS, disable_legacy_component


def select_items(items, *, data_ids=None, biz_ids=None, scenes=None):
    selected = []
    for item in items:
        if data_ids is not None and item["data_id"] not in data_ids:
            continue
        if scenes is not None and primary_scene(item["scenes"]) not in scenes:
            continue
        businesses = {t["biz_id"] for t in item["tables"]} | {c["biz_id"] for c in item["consumers"] if "biz_id" in c}
        if biz_ids is not None and not businesses.intersection(biz_ids):
            continue
        selected.append(item)
    return selected


def resolve_vm(name=None, *, bk_tenant_id="system"):
    clusters = models.ClusterInfo.objects.filter(bk_tenant_id=bk_tenant_id, cluster_type=models.ClusterInfo.TYPE_VM)
    cluster = clusters.get(cluster_name=name) if name else clusters.get(is_default_cluster=True)
    return cluster.cluster_name


def migrate_apm_trace(data_id, *, bk_tenant_id="system"):
    from apm.models import TraceDataSource
    from metadata.task.datalink import apply_log_datalink

    source = models.DataSource.objects.get(bk_tenant_id=bk_tenant_id, bk_data_id=data_id)
    traces = list(TraceDataSource.objects.filter(bk_data_id=data_id))
    if not traces:
        raise ValueError("未找到该来源关联的 APM Trace 配置")
    options = traces[0]._build_result_table_option(use_bkbase_v4_link=True)
    if any(
        not trace._build_result_table_option(use_bkbase_v4_link=True).get(
            models.ResultTableOption.OPTION_ENABLE_V4_LOG_DATA_LINK, False
        )
        for trace in traces
    ):
        raise ValueError("该 APM 来源使用尾部采样专用链路，不能按普通 Trace 入口迁移")
    tables = list(
        models.DataSourceResultTable.objects.filter(bk_tenant_id=bk_tenant_id, bk_data_id=data_id).values_list(
            "table_id", flat=True
        )
    )
    for table_id in tables:
        for name, value in options.items():
            set_option(table_id, name, value, bk_tenant_id=bk_tenant_id)
        apply_log_datalink(bk_tenant_id=bk_tenant_id, table_id=table_id, finalize=False)
    TraceDataSource.objects.filter(bk_data_id=data_id).update(bkdata_datalink_config={"version": 4})
    return changed(source, tables)


def migrate_item(item, vm_name):
    data_id = item["data_id"]
    scenes = item["scenes"]
    quiet = {"route_refresh": "none"}
    if item["etl_config"] in LEGACY_COMPONENT_ETLS:
        return disable_legacy_component(data_id)
    if item["state"] in {"excluded", "skipped"}:
        return {"skipped": item["reasons"], "table_ids": [], "spaces": []}
    if item["state"] == "blocked":
        raise ValueError("；".join(item["reasons"]))
    if "host" in scenes:
        result = builtin.migrate_host_metrics(vm_cluster_name=vm_name, **quiet)
    elif "system-process" in scenes:
        result = builtin.migrate_system_processes([data_id], vm_cluster_name=vm_name, **quiet)
    elif "system-event" in scenes:
        result = builtin.migrate_system_events(**quiet)
    elif "plugin" in scenes:
        result = plugins.migrate_plugins([data_id], vm_cluster_name=vm_name, **quiet)
    elif "uptimecheck" in scenes:
        task_ids = [c["task_id"] for c in item["consumers"] if c["scene"] == "uptimecheck" and c["enabled"]]
        if not task_ids:
            return {"skipped": "未关联运行中拨测任务，不创建新任务", "table_ids": [], "spaces": []}
        result = uptimecheck.migrate_uptimechecks(task_ids, vm_cluster_name=vm_name, **quiet)
    elif "custom-format" in scenes:
        result = metrics.migrate_custom_formats([t["table_id"] for t in item["tables"] if t["enabled"]], **quiet)
    elif "apm" in scenes and item["etl_config"] == "bk_flat_batch":
        return migrate_apm_trace(data_id)
    elif item["etl_config"] == "bk_standard_v2_event":
        return events.migrate_event(data_id)
    else:
        cluster_ids = {c["cluster_id"] for c in item["consumers"] if c["scene"] == "container"}
        if len(cluster_ids) > 1:
            raise ValueError("同一来源关联多个容器集群，需要单独确认集群维度语义")
        return metrics.migrate_metric(data_id, vm_cluster_name=vm_name, bcs_cluster_id=next(iter(cluster_ids), None))
    failures = [r for r in result["results"] if not r["success"]]
    if failures:
        # 保留内部部分成功，重试仍按同一来源范围执行。
        return {"success": False, "error": "场景内部分对象失败", "results": result["results"]}
    successes = [r for r in result["results"] if not r.get("skipped")]
    if not successes:
        return {"skipped": "场景未匹配到可执行对象", "results": result["results"], "table_ids": [], "spaces": []}
    return {
        "results": result["results"],
        "table_ids": list(dict.fromkeys(t for r in successes for t in r.get("table_ids", []))),
        "spaces": list(dict.fromkeys(tuple(s) for r in successes for s in r.get("spaces", []))),
        "target_data_ids": list(dict.fromkeys(r.get("data_id", data_id) for r in successes)),
    }


def migrate_items(items, *, vm_cluster_name=None):
    require_single_tenant()
    vm_name = resolve_vm(vm_cluster_name)
    results = []
    for item in items:
        result = {"data_id": item["data_id"], "scenes": item["scenes"], "vm_cluster_name": vm_name}
        try:
            result.update({"success": True, **migrate_item(item, vm_name)})
        except Exception as error:
            result.update(success=False, error=str(error))
        results.append(result)
    return {"results": results, "success": all(r["success"] for r in results), "vm_cluster_name": vm_name}

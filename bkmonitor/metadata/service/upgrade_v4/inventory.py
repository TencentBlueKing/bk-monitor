"""迁移前只读盘点：以 DataSource 为单位保留所有使用方，不以 created_from 判断已迁移。"""

import re
from collections import Counter, defaultdict

from django.conf import settings

from metadata import models
from metadata.management.commands.migrate_default_plugin_v4 import PLUGIN_PREFIXES, STRATEGIES
from metadata.models.space.constants import EtlConfigs
from metadata.service.upgrade_v4.legacy import LEGACY_COMPONENT_ETLS


def is_log_source(data_name, table_ids):
    """仅按明确的日志命名识别，不把所有 bk_flat_batch 都当成日志。"""
    return any(re.match(r"^(?:(?:space_)?[0-9]+_)?bklog[_.]", name) for name in [data_name, *table_ids])


def primary_scene(scenes):
    for name in (
        "log",
        "legacy-component",
        "host",
        "system-process",
        "system-event",
        "plugin",
        "container",
        "uptimecheck",
        "custom-format",
        "apm",
        "custom-metric",
        "custom-event",
        "builtin-metric",
    ):
        if name in scenes:
            return name
    return "unsupported"


def source_scene(source):
    if source.etl_config in LEGACY_COMPONENT_ETLS:
        return "legacy-component"
    builtin = {
        settings.SNAPSHOT_DATAID: "host",
        settings.PROCESS_PERF_DATAID: "system-process",
        settings.PROCESS_PORT_DATAID: "system-process",
        settings.GSE_BASE_ALARM_DATAID: "system-event",
    }
    if source.bk_data_id in builtin:
        return builtin[source.bk_data_id]
    from monitor_web.commons.data_access import UptimecheckDataAccessor

    if source.bk_data_id in UptimecheckDataAccessor.DATAID_MAP.values():
        return "uptimecheck"
    if re.match(r"^(?:(?:space_)?[0-9]+_bkapm[_.]|apm_global[.]|bkapm_shared_trace_)", source.data_name):
        return "apm"
    if source.data_name.startswith(PLUGIN_PREFIXES):
        return "plugin"
    if source.etl_config.startswith("bk_uptimecheck_"):
        return "uptimecheck"
    return {
        "bk_custom_format": "custom-format",
        "bk_standard_v2_time_series": "builtin-metric",
        "bk_standard": "builtin-metric",
        "bk_exporter": "builtin-metric",
    }.get(source.etl_config, "unsupported")


def inventory(data_ids=None, *, scene=None, bk_tenant_id="system"):
    sources = models.DataSource.objects.filter(bk_tenant_id=bk_tenant_id).order_by("bk_data_id")
    if data_ids is not None:
        sources = sources.filter(bk_data_id__in=data_ids)
    sources = list(sources)
    ids = [source.bk_data_id for source in sources]
    uses = defaultdict(list)
    apm_trace_ids = set()
    apm_direct_write_tables = set()
    if any(source_scene(source) == "apm" for source in sources):
        from apm.models import DataLink as ApmDataLink
        from apm.models import MetricDataSource, TraceDataSource
        from apm.models.shared_datasource import SharedTraceDataSource

        # PrecalculateStorage.save 直接 bulk 写 ES；仅按已登记配置识别，不根据名称猜测。
        apm_direct_write_tables = {
            entry["table_name"]
            for config in ApmDataLink.objects.values_list("pre_calculate_config", flat=True)
            for entry in (config or {}).get("cluster", [])
            if entry.get("table_name")
        }

        for shared in SharedTraceDataSource.objects.filter(bk_data_id__in=ids):
            apm_trace_ids.add(shared.bk_data_id)
            uses[shared.bk_data_id].append({"scene": "apm", "kind": "traces", "enabled": shared.is_enabled})

        for model, kind in ((TraceDataSource, "traces"), (MetricDataSource, "metrics")):
            for row in model.objects.filter(bk_data_id__in=ids).values("bk_data_id", "bk_biz_id", "app_name"):
                uses[row["bk_data_id"]].append(
                    {
                        "scene": "apm",
                        "kind": kind,
                        "biz_id": row["bk_biz_id"],
                        "app_name": row["app_name"],
                        "enabled": True,
                    }
                )
                if kind == "traces":
                    apm_trace_ids.add(row["bk_data_id"])
    for model, name in ((models.TimeSeriesGroup, "custom-metric"), (models.EventGroup, "custom-event")):
        for group in model.objects.filter(bk_tenant_id=bk_tenant_id, bk_data_id__in=ids):
            uses[group.bk_data_id].append(
                {
                    "scene": name,
                    "biz_id": group.bk_biz_id,
                    "table_id": group.table_id,
                    "enabled": group.is_enable and not group.is_delete,
                }
            )
    for cluster in models.BCSClusterInfo.objects.filter(bk_tenant_id=bk_tenant_id).exclude(
        status=models.BCSClusterInfo.CLUSTER_STATUS_DELETED
    ):
        for field, kind in (
            ("K8sMetricDataID", "metrics"),
            ("CustomMetricDataID", "metrics"),
            ("K8sEventDataID", "events"),
            ("CustomEventDataID", "events"),
        ):
            data_id = getattr(cluster, field)
            if data_id in ids:
                uses[data_id].append(
                    {
                        "scene": "container",
                        "kind": kind,
                        "cluster_id": cluster.cluster_id,
                        "biz_id": cluster.bk_biz_id,
                        "enabled": True,
                    }
                )

    # 拨测按任务关联旧共享来源/已有独立来源，只读，不调用 accessor.create/access。
    from monitor_web.commons.data_access import UptimecheckDataAccessor
    from monitor_web.models.uptime_check import UptimeCheckTask

    names = {source.data_name: source.bk_data_id for source in sources}
    tasks_without_source = []
    for task in UptimeCheckTask.objects.all().order_by("id"):
        data_id = (
            names.get(f"uptimecheck_{task.protocol.lower()}_{task.bk_biz_id}")
            if task.indepentent_dataid
            else UptimecheckDataAccessor.DATAID_MAP.get(task.protocol.upper())
        )
        usage = {
            "scene": "uptimecheck",
            "independent": task.indepentent_dataid,
            "task_id": task.pk,
            "biz_id": task.bk_biz_id,
            "protocol": task.protocol,
            "status": task.status,
            "enabled": task.status == task.Status.RUNNING,
        }
        if data_id in ids:
            uses[data_id].append(usage)
        elif data_ids is None and scene in (None, "uptimecheck"):
            tasks_without_source.append(usage)

    relations = defaultdict(list)
    for data_id, table_id in models.DataSourceResultTable.get_primary_relations(
        bk_tenant_id=bk_tenant_id, bk_data_id__in=ids
    ).values_list("bk_data_id", "table_id"):
        relations[data_id].append(table_id)
    table_ids = {t for tables in relations.values() for t in tables}
    tables = {
        t.table_id: t for t in models.ResultTable.objects.filter(bk_tenant_id=bk_tenant_id, table_id__in=table_ids)
    }
    es = dict(
        models.ESStorage.objects.filter(bk_tenant_id=bk_tenant_id, table_id__in=table_ids).values_list(
            "table_id", "storage_cluster_id"
        )
    )
    options = defaultdict(set)
    for table_id, name in models.ResultTableOption.objects.filter(
        bk_tenant_id=bk_tenant_id,
        table_id__in=table_ids,
        name__in=["custom_format_v4_data_link", "graph_relation_v4_data_link"],
    ).values_list("table_id", "name"):
        options[table_id].add(name)
    clusters = {c.cluster_id: c for c in models.ClusterInfo.objects.filter(bk_tenant_id=bk_tenant_id)}
    vm = next(
        (c for c in clusters.values() if c.cluster_type == models.ClusterInfo.TYPE_VM and c.is_default_cluster), None
    )
    items = []
    for source in sources:
        consumers = uses[source.bk_data_id]
        scenes = {u["scene"] for u in consumers}
        base = source_scene(source)
        if base not in ("unsupported", "builtin-metric") or not scenes:
            scenes.add(base)
        log_source = is_log_source(source.data_name, relations[source.bk_data_id])
        if log_source:
            scenes = {"log"}
        if scene is not None and scene != primary_scene(scenes):
            continue
        active = [
            tables[t]
            for t in relations[source.bk_data_id]
            if t in tables and tables[t].is_enable and not tables[t].is_deleted
        ]
        reasons = []
        state = "pending"
        if (
            not source.is_enable
            or not active
            or (base != "uptimecheck" and consumers and not any(u["enabled"] for u in consumers))
        ):
            state = "skipped"
            reasons.append("来源停用、无启用结果表或使用方均停用；保留清单，不自动启用")
        else:
            if source.mq_cluster_id not in clusters:
                reasons.append("引用的 Kafka 集群不存在")
            if "apm" in scenes and source.etl_config == "bk_flat_batch" and source.bk_data_id not in apm_trace_ids:
                reasons.append("APM 预计算等非 Trace 来源未匹配到应用 Trace 数据源，不使用普通 Trace 迁移入口")
            if scenes == {"unsupported"}:
                reasons.append("当前升级脚本没有该 ETL 的迁移入口")
            if "plugin" in scenes:
                if source.etl_config not in STRATEGIES:
                    reasons.append("插件 ETL 暂不支持")
                if any(
                    t.table_id.endswith(".__default__") and t.schema_type != models.ResultTable.SCHEMA_TYPE_FREE
                    for t in active
                ):
                    reasons.append("插件默认表为固定 schema，需先处理表结构")
            if "custom-format" in scenes:
                if any("custom_format_v4_data_link" not in options[t.table_id] for t in active):
                    reasons.append("缺少自定义格式清洗配置")
            if any("graph_relation_v4_data_link" in options[t.table_id] for t in active):
                reasons.append("图谱指标使用专用链路，不属于普通时序迁移")
            if "container" in scenes:
                for cluster_id in {
                    u["cluster_id"] for u in consumers if u["scene"] == "container" and u["kind"] == "metrics"
                }:
                    if models.BcsFederalClusterInfo.is_federal_cluster(cluster_id, bk_tenant_id=bk_tenant_id):
                        reasons.append("联邦入口集群使用专用拓扑链路")
            standard = source.etl_config in {"bk_standard_v2_time_series", "bk_standard", "bk_exporter"}
            if standard and "plugin" not in scenes and len(active) > 1:
                reasons.append("普通时序来源关联多个启用表，需要明确多表迁移入口")
            if reasons:
                state = "blocked"
        event = (
            source.etl_config in {"bk_standard_v2_event", "bk_gse_system_event"} or source.bk_data_id in apm_trace_ids
        )
        target = {
            "type": "existing-es" if event else "configured" if "custom-format" in scenes else "vm",
            "cluster_ids": sorted({es[t.table_id] for t in active if t.table_id in es})
            if event
            else [vm.cluster_id]
            if vm and "custom-format" not in scenes
            else [],
        }
        if state == "pending":
            if event and any(t.table_id not in es or t.default_storage != models.ClusterInfo.TYPE_ES for t in active):
                reasons.append("事件/Trace 当前存储不适用 ES 迁移入口，需单独确认")
            elif target["type"] == "vm" and vm is None:
                reasons.append("默认 VM 不存在")
            if reasons:
                state = "blocked"
        if (
            source.etl_config in {"bk_fta_event", "bk_fta_alert"}
            or source.bk_data_id == settings.GSE_CUSTOM_EVENT_DATAID
        ):
            state = "excluded"
            reasons = ["第三方告警和 GSE 内置事件不参与本次迁移"]
            target = {"type": "unchanged", "cluster_ids": []}
        elif source.etl_config == EtlConfigs.BK_UPTIMECHECK_HEARTBEAT.value:
            state = "excluded"
            reasons = ["拨测心跳不属于拨测任务指标，保留原链路"]
            target = {"type": "unchanged", "cluster_ids": []}
        elif source.etl_config in LEGACY_COMPONENT_ETLS:
            state = "retired"
            reasons = ["已确认废弃的最早期内置组件；仅显式 legacy-component 步骤停用来源并清理 Transfer，保留表和存储"]
            target = {"type": "disabled", "cluster_ids": []}
        elif log_source:
            state = "excluded"
            reasons = ["日志场景，本次监控链路迁移不处理"]
            target = {"type": "unchanged", "cluster_ids": sorted({es[t.table_id] for t in active if t.table_id in es})}
        elif (
            "apm" in scenes
            and source.bk_data_id not in apm_trace_ids
            and active
            and all(t.table_id in apm_direct_write_tables for t in active)
        ):
            state = "excluded"
            reasons = ["APM 预计算配置直接写入 ES，不经过 Transfer，无需切换数据链路"]
            target = {"type": "unchanged", "cluster_ids": sorted({es[t.table_id] for t in active if t.table_id in es})}
        items.append(
            {
                "data_id": source.bk_data_id,
                "data_name": source.data_name,
                "etl_config": source.etl_config,
                "created_from": source.created_from,
                "enabled": source.is_enable,
                "scenes": sorted(scenes),
                "scene": primary_scene(scenes),
                "state": state,
                "reasons": reasons,
                "consumers": consumers,
                "mq_cluster_id": source.mq_cluster_id,
                "target_storage": target,
                "tables": [
                    {
                        "table_id": t,
                        "enabled": tables[t].is_enable and not tables[t].is_deleted,
                        "biz_id": tables[t].bk_biz_id,
                        "storage_type": tables[t].default_storage,
                        "es_cluster_id": es.get(t),
                    }
                    for t in relations[source.bk_data_id]
                    if t in tables
                ],
                "shared": len(active) > 1 or len(consumers) > 1,
            }
        )
    scene_counts = dict.fromkeys(
        [
            "host",
            "legacy-component",
            "system-process",
            "system-event",
            "plugin",
            "custom-metric",
            "custom-event",
            "custom-format",
            "container",
            "uptimecheck",
            "builtin-metric",
            "unsupported",
            "log",
            "apm",
        ],
        0,
    )
    scene_counts.update(Counter(i["scene"] for i in items))
    return {
        "success": True,
        "mode": "pre-migration",
        "items": items,
        "summary": {
            "total": len(items),
            "states": dict(Counter(i["state"] for i in items)),
            "scenes": scene_counts,
        },
        "missing_data_ids": sorted(set(data_ids or []) - set(ids)),
        "tasks_without_source": tasks_without_source,
        "message": "盘点完成不代表可执行迁移；blocked/skipped 需单独处理；未验证样本或远端链路就绪",
    }

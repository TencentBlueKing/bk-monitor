"""从汇总声明维护原指标表的查询候选，发布只读取已提交的 option。"""

import json

from metadata.models import BkBaseResultTable, DataSourceResultTable, ResultTable, ResultTableOption
from metadata.models.data_link import MetricDorisPipeline
from metadata.models.data_link.metric_options import MetricAggregateOption
from metadata.models.space.space_table_id_redis import SpaceTableIDRedis
from metadata.service.metric_doris import AGGREGATE, get_source_option, options_for


def build_rules(pipeline, option):
    ingest = get_source_option(pipeline.source)
    dimensions = {
        key: col
        for key, col in ingest.dimensions.items()
        if col in pipeline.layout["labels"] and not (option.normalize_callee_method and col == "callee_method")
    }
    retention = pipeline.result_table.get_storage("doris").expire_days
    for function in option.time_functions:
        metrics = {
            name: {
                "field": "metric_value",
                "filters": {"metric_name": option.output_prefix + name},
                "aggregate_method": "sum",
                **({"time_function": function} if function else {}),
            }
            for name in ingest.metrics
        }
        yield {
            "target_table_id": pipeline.result_table.table_id,
            "metrics": ingest.metrics,
            "window": f"{option.window_minutes}m",
            **({"window_alignment": "start"} if pipeline.layout.get("window_alignment") == "start" else {}),
            "retention_days": retention,
            "exclude_dimensions": [key for key in ingest.dimensions if key not in dimensions],
            "rewrite": {"metrics": metrics, "dimensions": {"mapping": dimensions}},
        }


def primary_tables(pipeline):
    # 旧声明可能已被替换或删除。只在本租户、同 DataID 的原表中查找候选。
    tenant = pipeline.result_table.bk_tenant_id
    return DataSourceResultTable.get_primary_relations(
        bk_tenant_id=tenant, bk_data_id=pipeline.data_link.bk_data_id
    ).values("table_id")


def source_options(pipeline):
    return ResultTableOption.objects.filter(
        bk_tenant_id=pipeline.result_table.bk_tenant_id,
        table_id__in=primary_tables(pipeline),
        name=ResultTableOption.OPTION_METRIC_ROLLUP_QUERY,
    )


def withdraw(pipeline):
    changed = False
    for option in source_options(pipeline).select_for_update():
        rules = option.get_value()
        remaining = [r for r in rules if r.get("target_table_id") != pipeline.result_table.table_id]
        if len(remaining) != len(rules):
            option.value = json.dumps(remaining)
            option.save(update_fields=["value"])
            changed = True
    return changed


def register(pipeline) -> str:
    """返回下一阶段。只有未配置查询入口时才跳过注册并结束。"""
    option = MetricAggregateOption.model_validate(options_for(pipeline.result_table)[AGGREGATE])
    tenant = pipeline.result_table.bk_tenant_id
    if not option.query_table_id:
        return ""
    source_pipeline = getattr(pipeline.source, "metricdorispipeline", None)
    if source_pipeline is None or not _stage_ready(source_pipeline, tenant):
        return "retire"
    originals = ResultTable.objects.select_for_update().filter(bk_tenant_id=tenant)
    if option.query_table_id == "auto":
        candidates = list(
            originals.filter(
                table_id__in=primary_tables(pipeline),
                bk_biz_id__in=(0, pipeline.result_table.bk_biz_id),
                is_deleted=False,
                is_enable=True,
            ).exclude(default_storage="doris")[:2]
        )
        if len(candidates) != 1:
            return "retire"
        original = candidates[0]
    else:
        original = originals.get(table_id=option.query_table_id)
    name = ResultTableOption.OPTION_METRIC_ROLLUP_QUERY
    stored = (
        ResultTableOption.objects.select_for_update()
        .filter(bk_tenant_id=tenant, table_id=original.table_id, name=name)
        .first()
    )
    candidates = list(build_rules(pipeline, option))
    if stored:
        rules = stored.get_value()
        target = pipeline.result_table.table_id
        index = next((i for i, item in enumerate(rules) if item.get("target_table_id") == target), len(rules))
        rules = [item for item in rules if item.get("target_table_id") != target]
        rules[index:index] = candidates
        stored.value = json.dumps(rules)
        stored.save(update_fields=["value"])
    else:
        ResultTableOption.create_option(original.table_id, name, candidates, original.creator, tenant)
    return "publish"


def publish(pipeline):
    # 在下一阶段刷新，确保 BMW 能读到已提交的 option，包括撤销后的空列表。
    ids = list(source_options(pipeline).values_list("table_id", flat=True))
    if ids:
        SpaceTableIDRedis().push_table_id_detail(
            bk_tenant_id=pipeline.result_table.bk_tenant_id, table_id_list=ids, is_publish=True
        )


def _stage_ready(stage, bk_tenant_id):
    return (
        stage.result_table.is_enable
        and not stage.phase
        and bool(stage.output_id and stage.output.bkbase_table_id)
        and BkBaseResultTable.objects.filter(
            bk_tenant_id=bk_tenant_id,
            data_link_name=stage.data_link_id,
            bkbase_table_id=stage.output.bkbase_table_id,
            status="Ok",
        ).exists()
    )


def describe_rollup(bk_tenant_id, table_id):
    pipeline = (
        MetricDorisPipeline.objects.select_related("result_table", "source", "output")
        .filter(result_table__bk_tenant_id=bk_tenant_id, result_table__table_id=table_id)
        .first()
    )
    if not pipeline:
        return {"table_id": table_id, "enabled": False, "success": False, "status": "not_configured"}
    stages = [pipeline.source.metricdorispipeline, pipeline] if pipeline.source_id else [pipeline]
    result = {"table_id": table_id, "enabled": pipeline.result_table.is_enable}
    for stage in stages:
        result["aggregate" if stage.source_id else "ingest"] = {
            "ready": _stage_ready(stage, bk_tenant_id),
            "phase": stage.phase,
            "status_reason": stage.status_reason,
        }
    result["success"] = all(result[key]["ready"] for key in ("ingest", "aggregate") if key in result)
    result["status"] = "ready" if result["success"] else "pending" if result["enabled"] else "disabled"
    return result

"""从汇总声明维护原指标表的查询候选，发布只读取已提交的 option。"""

import json
from contextlib import closing
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

from metadata.models import BkBaseResultTable, ResultTable, ResultTableOption
from metadata.models.data_link import MetricDorisPipeline
from metadata.models.data_link.metric_options import MetricAggregateOption
from metadata.models.space.space_table_id_redis import SpaceTableIDRedis
from metadata.service import doris_job
from metadata.service.metric_aggregate import _completed_windows
from metadata.service.metric_doris import AGGREGATE, get_source_option, options_for


def build_rule(pipeline, option, start, end):
    ingest = get_source_option(pipeline.source)
    dimensions = {
        key: col
        for key, col in ingest.dimensions.items()
        if col in pipeline.layout["labels"] and not (option.normalize_callee_method and col == "callee_method")
    }
    metrics = {
        name: {
            "field": "metric_value",
            "filters": {"metric_name": option.output_prefix + name},
            "aggregate_method": "sum",
            **({"time_function": option.time_function} if option.time_function else {}),
        }
        for name in ingest.metrics
    }
    return {
        "target_table_id": pipeline.result_table.table_id,
        "metrics": ingest.metrics,
        "window": f"{option.window_minutes}m",
        "data_delay": option.query.data_delay,
        "available_from": start,
        "available_until": end,
        "exclude_dimensions": [key for key in ingest.dimensions if key not in dimensions],
        "rewrite": {"metrics": metrics, "dimensions": {"mapping": dimensions}},
    }


def update_candidate(pipeline, rule=None, *, retained_from=None):
    rt = pipeline.result_table
    source = pipeline.query_route["source_table_id"]
    original = ResultTable.objects.select_for_update().get(bk_tenant_id=rt.bk_tenant_id, table_id=source)
    name = ResultTableOption.OPTION_METRIC_ROLLUP_QUERY
    option = (
        ResultTableOption.objects.select_for_update()
        .filter(bk_tenant_id=rt.bk_tenant_id, table_id=source, name=name)
        .first()
    )
    rules = option.get_value() if option else []
    for index, item in enumerate(rules):
        if item["target_table_id"] == rt.table_id:
            if retained_from is not None:
                item["available_from"] = retained_from
            elif rule:
                rules[index] = rule
            else:
                rules.pop(index)
            break
    else:
        if not rule:
            return
        rules.append(rule)
    if option:
        option.value = json.dumps(rules)
        option.save(update_fields=["value"])
    else:
        ResultTableOption.create_option(source, name, rules, original.creator, rt.bk_tenant_id)


def begin_route(pipeline):
    option = MetricAggregateOption.model_validate(options_for(pipeline.result_table)[AGGREGATE])
    if option.query:
        # 启用、恢复或换代后只接受从下一完整窗口开始的新数据。
        pipeline.query_route = {
            "source_table_id": option.query.source_table_id,
            "since": int(timezone.now().timestamp()),
        }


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


def reconcile_route(pipeline):
    """在 RT 行锁内推进一次。option 提交后另起事务通知 BMW，失败保留 pending。"""
    route = pipeline.query_route
    if pipeline.phase and not route.get("removing"):
        update_candidate(pipeline, None)
        route.update(removing=True, pending=True)
        return
    # 与 Doris dynamic_partition.start 对齐，按东八区的窗口终点日期保留分区。
    days = pipeline.result_table.get_storage("doris").expire_days
    today = timezone.now().astimezone(ZoneInfo("Asia/Shanghai")).replace(hour=0, minute=0, second=0, microsecond=0)
    retained_from = int((today - timedelta(days=days)).timestamp())
    if not route.get("removing") and route.get("available_from", retained_from) < retained_from:
        # 即使任务停产或明细未就绪也要收窄旧候选，不读取尚未生效的明细声明。
        if route["available_until"] < retained_from:
            update_candidate(pipeline, None)
            route.pop("available_from")
            route.pop("available_until")
        else:
            update_candidate(pipeline, retained_from=retained_from)
            route["available_from"] = retained_from
        route["pending"] = True
        return
    if route.get("pending"):
        SpaceTableIDRedis().push_table_id_detail(
            bk_tenant_id=pipeline.result_table.bk_tenant_id, table_id_list=[route["source_table_id"]], is_publish=True
        )
        route.pop("pending")
        if route.get("removing"):
            pipeline.query_route = None
        return

    # 明细停用或改配期间，汇总任务即使成功也不能证明新窗口已有完整输入。
    source_pipeline = getattr(pipeline.source, "metricdorispipeline", None)
    if source_pipeline is None or not _stage_ready(source_pipeline, pipeline.result_table.bk_tenant_id):
        return

    job = pipeline.data_link.doris_jobs.get(name=pipeline.output.name, cluster_id=pipeline.layout["cluster_id"])
    if job.reconcile_status != "ready" or not job.remote_id:
        return
    with closing(doris_job.connect(job)) as conn, conn.cursor() as cur:
        cur.execute("SET time_zone = @@system_time_zone")
        coverage = _completed_windows(cur, job)
    if not coverage:
        return
    left, end = coverage
    if end <= route.get("available_until", 0) or end < retained_from:
        return
    option = MetricAggregateOption.model_validate(options_for(pipeline.result_table)[AGGREGATE])
    window = option.window_minutes * 60
    # 同一代只延伸连续区间，停产超过回看期后跳过中间的缺口。
    start = left + window
    if route.get("available_until", 0) >= left:
        start = route["available_from"]
    start = max(start, (route["since"] + window - 1) // window * window + window, retained_from)
    if start > end:
        return
    update_candidate(pipeline, build_rule(pipeline, option, start, end))
    route.update(available_from=start, available_until=end, pending=True)


def describe_rollup(bk_tenant_id, table_id):
    pipeline = (
        MetricDorisPipeline.objects.select_related("result_table", "source", "output")
        .filter(result_table__bk_tenant_id=bk_tenant_id, result_table__table_id=table_id)
        .first()
    )
    if not pipeline:
        return {"table_id": table_id, "enabled": False, "success": False, "status": "not_configured"}
    route = pipeline.query_route or {}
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
    result["query"] = {
        "enabled": bool(options_for(pipeline.result_table).get(AGGREGATE, {}).get("query")),
        "published": bool(route.get("available_until") and not route.get("pending")),
        "available_from": route.get("available_from"),
        "available_until": route.get("available_until"),
    }
    return result

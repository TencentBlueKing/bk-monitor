"""独立验收：只保存状态与计数，不保存 Kafka 消息或业务样本。"""

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from django.conf import settings
from django.db import close_old_connections

from core.drf_resource import api
from bkm_space.utils import bk_biz_id_to_space_uid
from metadata import models
from metadata.models.space.utils import reformat_table_id
from metadata.service.upgrade_v4.common import check_data_link, require_single_tenant
from metadata.service.upgrade_v4.kafka_probe import tail_partitions


def payload_times(value):
    """Kafka Tail 已解码消息中的常见业务时间，不把队列里历史消息当成实时输入。"""
    if isinstance(value, list):
        return [t for item in value for t in payload_times(item)]
    if not isinstance(value, dict):
        return []
    times = []
    for key in ("timestamp", "time", "end_time", "dtEventTimeStamp", "utctime"):
        raw = value.get(key)
        if raw is None:
            continue
        try:
            number = float(raw)
            if number >= 1e18:
                number /= 1e9
            elif number >= 1e15:
                number /= 1e6
            elif number >= 1e12:
                number /= 1e3
            times.append(number)
        except (TypeError, ValueError):
            try:
                parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                if key == "utctime" and parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                times.append(parsed.timestamp())
            except ValueError:
                pass
    times.extend(payload_times(value.get("data")))
    return times


def kafka_status(data_id, *, bk_tenant_id="system"):
    try:
        samples = tail_partitions(data_id)
        times = payload_times(samples)
        latest = max(times) if times else None
        state = (
            "no_data"
            if not samples
            else "unknown_time"
            if latest is None
            else "future_time"
            if latest > time.time() + 60
            else ("has_data" if time.time() - latest <= 180 else "stale")
        )
        result = {"state": state, "has_data": bool(samples), "sample_count": len(samples), "latest_timestamp": latest}
        process_field = {
            getattr(settings, "PROCESS_PERF_DATAID", None): "perf",
            getattr(settings, "PROCESS_PORT_DATAID", None): "processes",
        }.get(data_id)
        if process_field and samples and all(process_field in sample.get("data", {}) for sample in samples):
            records = [sample.get("data", {}).get(process_field) for sample in samples]
            if all(value is None or isinstance(value, list) for value in records):
                result["sample_record_count"] = sum(len(value or []) for value in records)
        return result
    except Exception as error:
        return {"state": "error", "has_data": None, "error": str(error)}


def query_space(table):
    # 单租户公共表跨业务验收，仍按精确 RT 限定；不能强加默认业务过滤。
    if table.bk_biz_id == 0:
        require_single_tenant()
        return None
    if table.bk_biz_id < 0:
        space = models.Space.objects.get(bk_tenant_id=table.bk_tenant_id, id=-table.bk_biz_id)
        return f"{space.space_type_id}__{space.space_id}"
    space_uid = bk_biz_id_to_space_uid(table.bk_biz_id)
    if not space_uid:
        raise ValueError("结果表没有可用查询空间")
    return space_uid


def require_complete_query(response):
    status = response.get("status") or {}
    if status.get("code"):
        raise ValueError(f"unify-query 查询失败: {status['code']}: {status.get('message', '')}")
    if response.get("is_partial") or status.get("is_partial"):
        raise ValueError("unify-query 返回部分结果，不能作为数据验收成功或无数据")


def es_status(table, start, end):
    # 与 ES 路由使用同一规范化规则，避免共享 data_label 混入其他来源。
    query_table = reformat_table_id(table.table_id)
    space_uid = query_space(table)
    response = api.unify_query.query_raw(
        query_list=[{"data_source": "bkmonitor", "table_id": query_table, "field_name": "*", "reference_name": "a"}],
        metric_merge="a",
        start_time=str(int(start)),
        end_time=str(int(end)),
        step="30s",
        space_uid=space_uid,
        limit=1,
    )
    require_complete_query(response)
    count = response["total"]
    has_data = bool(response["list"])
    return {
        "state": "has_data" if has_data else "no_data",
        "has_data": has_data,
        "count": count,
        "storage": "elasticsearch",
        "via": "unify-query",
        "space_uid": space_uid,
    }


def vm_status(table, record, start, end):
    cluster = models.ClusterInfo.objects.get(
        bk_tenant_id=table.bk_tenant_id, cluster_id=record.vm_cluster_id or record.storage_cluster_id
    )
    space_uid = query_space(table)
    response = api.unify_query.query_data(
        query_list=[
            {
                "data_source": "bkmonitor",
                "table_id": table.table_id,
                "field_name": ".*",
                "is_regexp": True,
                "reference_name": "a",
                # 在存储端聚合，避免容器大表返回全部指标维度超过响应上限。
                "function": [{"method": "count", "dimensions": []}],
            }
        ],
        metric_merge="a",
        start_time=str(int(start)),
        end_time=str(int(end)),
        step="30s",
        space_uid=space_uid,
        down_sample_range="",
        not_time_align=True,
    )
    require_complete_query(response)
    series = response["series"]
    has_data = False
    for item in series:
        value_index = item["columns"].index("_value")
        # 0 也是有效样本；null 补点不算实际输出。
        has_data |= any(row[value_index] is not None for row in item["values"])
    return {
        "state": "has_data" if has_data else "no_data",
        "has_data": has_data,
        "series_count": len(series),
        "storage": "victoria_metrics",
        "cluster_name": cluster.cluster_name,
        "via": "unify-query",
        "space_uid": space_uid,
    }


def output_status(table_id, *, start, end, bk_tenant_id="system", before_migration=False):
    try:
        table = models.ResultTable.objects.get(bk_tenant_id=bk_tenant_id, table_id=table_id)
        record = models.AccessVMRecord.objects.filter(bk_tenant_id=bk_tenant_id, result_table_id=table_id).last()
        if table.default_storage == models.ClusterInfo.TYPE_ES:
            return es_status(table, start, end)
        if record and not before_migration:
            return vm_status(table, record, start, end)
        if table.default_storage == models.ClusterInfo.TYPE_INFLUXDB:
            return {
                "state": "unavailable",
                "has_data": None,
                "storage": "influxdb",
                "reason": "迁移前 InfluxDB 不做可用性假设，未检查实际样本；不等于无数据",
            }
        return {"state": "unsupported", "has_data": None, "reason": "当前存储未提供样本检查入口"}
    except Exception as error:
        return {"state": "error", "has_data": None, "error": str(error)}


def component_status(data_id, *, bk_tenant_id="system"):
    try:
        report = check_data_link(data_id, bk_tenant_id=bk_tenant_id)
        kinds = {item["kind"] for item in report["components"]}
        missing = []
        if not report["links"]:
            missing.append("DataLink")
        for kind in ("DataIdConfig", "ResultTableConfig", "DataBusConfig"):
            if kind not in kinds:
                missing.append(kind)
        if not kinds.intersection({"VMStorageBindingConfig", "ESStorageBindingConfig", "DorisStorageBindingConfig"}):
            missing.append("StorageBinding")
        report["missing"] = missing
        report["ready"] = not missing and all(item["status"] == "Ok" for item in report["components"])
        return report
    except Exception as error:
        return {"ready": False, "error": str(error)}


def inspect_items(
    items,
    *,
    check_components=False,
    check_kafka=True,
    check_output=True,
    before_migration=False,
    window=300,
    since=None,
    workers=4,
    bk_tenant_id="system",
):
    end = time.time()
    start = max(end - window, since or 0)
    if start >= end:
        raise ValueError("检查时间窗必须满足 start < end；请检查迁移报告时间和本机时钟")

    def inspect(item):
        close_old_connections()
        try:
            result = {"data_id": item["data_id"]}
            if item.get("state") in {"excluded", "skipped", "retired"}:
                return {**result, "skipped": item["state"]}
            if check_components:
                result["components"] = component_status(item["data_id"], bk_tenant_id=bk_tenant_id)
            if check_kafka:
                result["kafka"] = kafka_status(item["data_id"], bk_tenant_id=bk_tenant_id)
            if check_output:
                table_ids = None
                if not before_migration and "plugin" in item.get("scenes", []):
                    table_ids = item.get("verification_table_ids")
                    if table_ids is None:
                        table_ids = set(
                            models.AccessVMRecord.objects.filter(
                                bk_tenant_id=bk_tenant_id, result_table_id__in=[t["table_id"] for t in item["tables"]]
                            ).values_list("result_table_id", flat=True)
                        )
                result["outputs"] = [
                    {
                        "table_id": table["table_id"],
                        **output_status(
                            table["table_id"],
                            start=start,
                            end=end,
                            bk_tenant_id=bk_tenant_id,
                            before_migration=before_migration,
                        ),
                    }
                    for table in item["tables"]
                    if table["enabled"] and (table_ids is None or table["table_id"] in table_ids)
                ]
            return result
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = list(executor.map(inspect, items))
    return {"checked_at": datetime.now(timezone.utc).isoformat(), "start": start, "end": end, "results": results}


def input_issue(kafka):
    """只归类有明确来源的缺失错误，其他异常保留原判定。"""
    if kafka.get("state") != "error":
        return ""
    error = kafka.get("error", "")
    if "data/query_route" in error and "not found" in error:
        return "GSE 路由不存在"
    if error == "Kafka topic 元数据不可用":
        return error
    return ""


def existing_input_issue(issue):
    return {
        "state": "existing_input_issue",
        "success": True,
        "reason": f"迁移前已有{issue}，未验证写入，保留旧链路",
    }


def assess(result, baseline=None):
    """查询失败、未就绪和断流分别呈现；基线未知不会被冒充成基线无数据。"""
    if result.get("skipped"):
        return {"state": "skipped", "success": True}
    if "components" in result and not result["components"]["ready"]:
        return {"state": "not_ready", "success": False}
    outputs = result.get("outputs", [])
    kafka = result.get("kafka", {})
    issue = input_issue(kafka)
    existing = issue and issue == input_issue((baseline or {}).get("kafka", {}))
    if (kafka.get("state") == "error" and not existing) or any(x["state"] == "error" for x in outputs):
        return {"state": "query_error", "success": False}
    if result.get("kafka", {}).get("state") == "future_time":
        return {
            "state": "input_time_invalid",
            "success": False,
            "reason": "输入业务时间超前超过一分钟，需核对上报时区/时钟，不能据此认定近期输入或链路丢数",
        }
    if not outputs:
        if "outputs" in result:
            return {"state": "no_targets", "success": False}
        return {"state": "not_checked", "success": bool(result.get("components") or result.get("kafka"))}
    if all(x.get("has_data") is True for x in outputs):
        # 复用的 ES 表可能仍由旧 Transfer 写入，历史输入异常时不能凭输出交接。
        if existing:
            return existing_input_issue(issue)
        return {"state": "has_output", "success": True}
    if result.get("kafka", {}).get("sample_record_count") == 0 and all(x["state"] == "no_data" for x in outputs):
        return {
            "state": "no_records_observed",
            "success": False,
            "reason": "Kafka 抽样消息中的进程记录为空，暂不能验证真实写入；收到消息不等于有指标记录",
        }
    if result.get("kafka", {}).get("state") == "has_data":
        return {"state": "input_without_output", "success": False}
    previous = (baseline or {}).get("outputs", [])
    if any(x.get("has_data") is True for x in previous):
        return {"state": "output_lost", "success": False}
    if existing and all(x["state"] == "no_data" for x in outputs):
        return existing_input_issue(issue)
    if (
        (baseline or {}).get("kafka", {}).get("state") == "no_data"
        and result.get("kafka", {}).get("state") == "no_data"
        and all(x["state"] == "no_data" for x in outputs)
    ):
        return {
            "state": "no_input_before_and_after",
            "success": True,
            "reason": "迁移前后 Kafka 均无数据，目标为空符合基线；不代表已验证真实写入",
        }
    if previous and all(x.get("has_data") is False for x in previous) and all(x["state"] == "no_data" for x in outputs):
        return {"state": "no_data_before_and_after", "success": True}
    return {"state": "inconclusive", "success": False, "reason": "基线未知或未检查，不能宣告数据验收通过"}

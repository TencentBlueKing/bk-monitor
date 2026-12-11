"""独立验收：只保存状态与计数，不保存 Kafka 消息或业务样本。"""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from django.conf import settings
from django.db import close_old_connections

from core.drf_resource import api
from metadata import models
from metadata.service.upgrade_v4.common import check_data_link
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


def es_status(table, start, end):
    storage = models.ESStorage.objects.get(bk_tenant_id=table.bk_tenant_id, table_id=table.table_id)
    option = models.ResultTableOption.objects.filter(
        bk_tenant_id=table.bk_tenant_id, table_id=table.table_id, name="time_field"
    ).first()
    field = option.get_value() if option else {"name": "time", "unit": "millisecond"}
    scale = {"second": 1, "millisecond": 1000, "microsecond": 1000000, "nanosecond": 1000000000}[field["unit"]]
    response = storage.get_client().search(
        index=f"{storage.index_name}_*_read",
        ignore_unavailable=True,
        allow_no_indices=True,
        body={
            "size": 1,
            "track_total_hits": True,
            "_source": [field["name"]],
            "sort": [{field["name"]: {"order": "desc", "unmapped_type": "long"}}],
            "query": {"range": {field["name"]: {"gte": int(start * scale), "lte": int(end * scale)}}},
        },
    )
    if response.get("timed_out") or response.get("_shards", {}).get("failed"):
        raise ValueError("ES 查询超时或分片失败，不能当作无数据")
    total = response["hits"]["total"]
    count = total["value"] if isinstance(total, dict) else total
    return {
        "state": "has_data" if count else "no_data",
        "has_data": bool(count),
        "count": count,
        "storage": "elasticsearch",
    }


def vm_status(table, record, start, end):
    cluster = models.ClusterInfo.objects.get(
        bk_tenant_id=table.bk_tenant_id, cluster_id=record.vm_cluster_id or record.storage_cluster_id
    )
    # 与 unify-query 使用同一 BKBase 查询协议；原生查询必须显式带 RT 标签过滤。
    query = {
        "api_type": "query_range",
        "influx_compatible": False,
        "use_native_or": False,
        "cluster_name": cluster.cluster_name,
        "result_table_list": [record.vm_result_table_id],
        "api_params": {
            "query": "count(count_over_time({result_table_id=" + json.dumps(record.vm_result_table_id) + "}[60s]))",
            "start": int(start),
            "end": int(end),
            "step": 30,
            "nocache": 1,
        },
    }
    response = api.bkdata.query_v4_data(sql=json.dumps(query), prefer_storage="vm")
    if response.get("result_table_error_map"):
        raise ValueError("VM 查询部分失败，不能当作无数据")
    series = []
    for row in response["list"]:
        if row.get("status") != "success" or row.get("isPartial"):
            raise ValueError("VM 查询返回失败或部分结果")
        series.extend(row["data"]["result"])
    has_data = any(float(value[1]) > 0 for item in series for value in item.get("values", []))
    return {
        "state": "has_data" if has_data else "no_data",
        "has_data": has_data,
        "series_count": len(series),
        "storage": "victoria_metrics",
        "cluster_name": cluster.cluster_name,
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


def assess(result, baseline=None):
    """查询失败、未就绪和断流分别呈现；基线未知不会被冒充成基线无数据。"""
    if result.get("skipped"):
        return {"state": "skipped", "success": True}
    if "components" in result and not result["components"]["ready"]:
        return {"state": "not_ready", "success": False}
    outputs = result.get("outputs", [])
    if result.get("kafka", {}).get("state") == "error" or any(x["state"] == "error" for x in outputs):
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

"""共享拨测原始报文到旧 VM 时序的字段映射。"""

from django.conf import settings

from core.drf_resource import api
from metadata.models.space.constants import EtlConfigs

METRICS = {
    EtlConfigs.BK_UPTIMECHECK_HTTP.value: ("available", "content_length", "steps", "task_duration"),
    EtlConfigs.BK_UPTIMECHECK_TCP.value: ("available", "task_duration"),
    EtlConfigs.BK_UPTIMECHECK_UDP.value: ("available", "task_duration", "times"),
}
TARGET_HOST_ID = "bk_target_host_id"


def resolve_inner_kafka_channel(bk_tenant_id: str, namespace: str) -> str:
    mapping = settings.BKBASE_INNER_KAFKA_CHANNEL_MAP
    tenant_mapping = mapping.get(bk_tenant_id)
    channel = mapping.get(f"{bk_tenant_id}:{namespace}")
    if channel is None and isinstance(tenant_mapping, dict):
        channel = tenant_mapping.get(namespace)
    if channel:
        return channel

    channels = api.bkdata.list_data_link(bk_tenant_id=bk_tenant_id, namespace=namespace, kind="kafkachannels")
    inner_channels = [
        config["metadata"]["name"]
        for config in channels
        if config.get("spec", {}).get("role") == "inner" and config.get("status", {}).get("phase") == "Ok"
    ]
    if len(inner_channels) != 1:
        raise ValueError(f"{bk_tenant_id}:{namespace} 有 {len(inner_channels)} 个可用 inner KafkaChannel，请配置映射")
    return inner_channels[0]


def _target_host_id_rules() -> list[dict]:
    reported = "_target_host_reported"
    branch = "_target_host_branch"
    normalized = "_target_host_normalized"
    # 旧 VM 将 JSON 空值写成字符串 "null"。读取缺失值时也进入同一分支。
    return [
        {
            "input_id": "raw",
            "output_id": reported,
            "operator": {
                "type": "get",
                "key_index": [{"type": "key", "value": TARGET_HOST_ID}],
                "missing_strategy": "default",
            },
        },
        {
            "input_id": reported,
            "output_id": branch,
            "operator": {
                "type": "branch",
                "branches": [
                    {"condition": {"op": "is_null"}, "branch_id": "null"},
                    {"condition": {"op": "is_not_null"}, "branch_id": "target_host_present"},
                ],
            },
        },
        {
            "input_id": branch,
            "output_id": normalized,
            "branch_id": "null",
            "operator": {"type": "get", "key_index": []},
        },
        {
            "input_id": reported,
            "output_id": normalized,
            "branch_id": "target_host_present",
            "operator": {"type": "get", "key_index": []},
        },
        {
            "input_id": normalized,
            "output_id": TARGET_HOST_ID,
            "operator": {"type": "assign", "output_type": "string"},
        },
    ]


def compose_transforms(
    etl_config: str, charset_fields: tuple[str, ...] = ("charset",)
) -> tuple[list[dict], dict, dict]:
    metrics = METRICS[etl_config]
    dimensions = [
        "ip",
        "bk_biz_id",
        "bk_cloud_id",
        "bk_supplier_id",
        "bk_agent_id",
        "bk_host_id",
        TARGET_HOST_ID,
        "bk_cmdb_level",
        "task_id",
        "node_id",
        "task_type",
        "status",
        "error_code",
        "resolved_ip",
    ]
    if etl_config == EtlConfigs.BK_UPTIMECHECK_HTTP.value:
        dimensions.extend([*charset_fields, "media_type", "message", "method", "response_code", "url"])
    else:
        dimensions.extend(["target_host", "target_port"])

    raw_fields = {"bk_cloud_id": "cloudid", "bk_supplier_id": "bizid", "time": "timestamp"}
    numeric_dimensions = {"bk_biz_id", "bk_cloud_id", "bk_supplier_id", "response_code"}
    rules = [{"input_id": "__raw_data", "output_id": "raw", "operator": {"type": "json_de", "error_strategy": "drop"}}]
    fields = []
    for name in [*dimensions, *metrics, "time"]:
        if name in dimensions and name not in numeric_dimensions:
            field_type = "string"
        else:
            field_type = "double" if name == "available" else "long"
        fields.append(
            {
                "field_name": name,
                "field_alias": name,
                "field_type": field_type,
                "is_dimension": name in dimensions,
                "field_index": len(fields),
            }
        )
        if name == TARGET_HOST_ID:
            rules.extend(_target_host_id_rules())
            continue
        operator = {"type": "assign", "key_index": raw_fields.get(name, name), "output_type": field_type}
        if name == "time":
            operator.update(is_time_field=True, time_format={"format": "Unix Time Stamp(seconds)", "zone": None})
        elif name == "chartset":
            # 旧安装的维度名存在历史拼写，缺字段时沿用旧 VM 的空值标签。
            operator["default_value"] = "null"
        else:
            operator["default_value"] = 0 if name == "bk_supplier_id" else None
        rules.append({"input_id": "raw", "output_id": name, "operator": operator})

    clean = {"kind": "Clean", "rules": rules, "filter_rules": "True"}
    shipper = {
        "kind": "PreDefinedLogic",
        "name": "avro_to_metric",
        "schemaless": False,
        "tags": [name for name in dimensions if name != "bk_cmdb_level"],
        "fields": list(metrics),
    }
    return fields, clean, shipper

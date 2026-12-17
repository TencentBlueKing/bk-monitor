"""日志采集 MCP 资源共享的校验和响应处理。"""

import json
from collections.abc import Mapping
from typing import Any

from rest_framework import serializers

from bkmonitor.utils.user import get_backend_username
from core.drf_resource import api

STORAGE_PARAM_FIELDS = ("storage_cluster_id", "retention", "es_shards", "storage_replies")
STORAGE_LIMIT_KEYS = {
    "retention": "retention_days_max",
    "es_shards": "es_shards_max",
    "storage_replies": "number_of_replicas_max",
}
STORAGE_DEFAULT_KEYS = {
    "retention": "retention_days_default",
    "es_shards": "es_shards_default",
    "storage_replies": "number_of_replicas_default",
}


class StrictMCPSerializer(serializers.Serializer):
    """拒绝 MCP 未声明字段，避免参数被下游静默忽略。"""

    unsupported_api_name = "MCP API"
    unsupported_field_message = "This field is not supported by this {api_name}."

    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            unknown_fields = set(data) - set(self.fields)
            if unknown_fields:
                raise serializers.ValidationError(
                    {
                        field: [self.unsupported_field_message.format(api_name=self.unsupported_api_name)]
                        for field in sorted(unknown_fields)
                    }
                )
        return super().to_internal_value(data)


def normalize_task_ids(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        values = value.split(",")
    elif isinstance(value, list | tuple | set):
        values = value
    else:
        values = [value]
    return [str(item).strip() for item in values if str(item).strip()]


def normalize_json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def normalize_json_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def ensure_clean_config_editable(collector: Mapping) -> None:
    # 日志端默认沿用当前模板，用模板内容覆盖手动提交的清洗参数。
    if collector.get("clean_template_id") is not None:
        raise serializers.ValidationError(
            {"clean_template_id": "该采集项已关联清洗模板，请修改模板，或先解除关联再修改清洗配置。"}
        )


def strip_builtin_clean_fields(fields: list[Any]) -> list[dict[str, Any]]:
    return [field for field in fields if isinstance(field, dict) and not field.get("is_built_in")]


def collector_clean_fields(collector: Mapping) -> list[dict[str, Any]]:
    if collector.get("etl_config") == "bk_log_text":
        return []
    return strip_builtin_clean_fields(normalize_json_list(collector.get("fields")))


def fetch_visible_storage_clusters(bk_biz_id: int, cluster_type: str | None = None, *, client=api) -> list[dict]:
    """缺省类型时与 BKLOG 默认选集群一致，只查询公共 ES。"""
    params = {"bk_biz_id": bk_biz_id, "bk_username": get_backend_username()}
    if cluster_type:
        params["cluster_type"] = cluster_type
    return client.log_search.bk_log_search_cluster_groups(**params) or []


def resolve_storage_cluster(bk_biz_id: int, storage_cluster_id: int | None, *, fetch=fetch_visible_storage_clusters):
    if storage_cluster_id is None:
        clusters = fetch(bk_biz_id)
        return clusters[0] if clusters else None
    for cluster in fetch(bk_biz_id, cluster_type="all"):
        if str(cluster.get("storage_cluster_id")) == str(storage_cluster_id):
            return cluster
    raise serializers.ValidationError({"storage_cluster_id": ["Storage cluster is not available for this business."]})


def validate_storage_limits(request_data: dict, setup_config: dict) -> None:
    errors = {}
    for field, limit_key in STORAGE_LIMIT_KEYS.items():
        value, limit = request_data.get(field), setup_config.get(limit_key)
        if value is not None and limit is not None and value > limit:
            errors[field] = [f"{field} exceeds the selected storage cluster limit ({limit})."]
    if errors:
        raise serializers.ValidationError(errors)


def validate_storage_update(storage: dict, cluster: dict) -> None:
    """按目标集群能力校验最终要写入的参数，避免部分配置已保存才发现不兼容。"""
    # Doris 可以没有 ES 专用的冷热分层参数，不向下游补写缺省值。
    allocation_min_days = storage.get("allocation_min_days", 0)
    if allocation_min_days > 0 and not cluster.get("enable_hot_warm"):
        raise serializers.ValidationError(
            {
                "allocation_min_days": [
                    "Target cluster does not enable hot-warm tiering. "
                    "Confirm the change and explicitly set allocation_min_days=0."
                ]
            }
        )
    if allocation_min_days > storage["retention"]:
        raise serializers.ValidationError({"allocation_min_days": ["allocation_min_days cannot exceed retention."]})
    validate_storage_limits(storage, normalize_json_object(cluster.get("setup_config")))


def validate_storage_settings(bk_biz_id: int, request_data: dict, *, resolve=resolve_storage_cluster) -> None:
    if all(request_data.get(field) is None for field in STORAGE_PARAM_FIELDS):
        return
    cluster = resolve(bk_biz_id, request_data.get("storage_cluster_id"))
    if not cluster:
        return
    setup_config = normalize_json_object(cluster.get("setup_config"))
    if request_data.get("storage_cluster_id") is not None:
        for field, key in STORAGE_DEFAULT_KEYS.items():
            if setup_config.get(key) is not None:
                request_data.setdefault(field, setup_config[key])
    validate_storage_limits(request_data, setup_config)

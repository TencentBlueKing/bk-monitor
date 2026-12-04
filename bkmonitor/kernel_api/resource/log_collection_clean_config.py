"""日志采集清洗配置修改 MCP 资源。"""

from collections.abc import Mapping
from typing import Any

from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError

from bkmonitor.utils.request import get_request_username
from core.drf_resource import api
from kernel_api.resource.mcp_response import MCPResource as Resource
from kernel_api.resource.log_collection_common import (
    STORAGE_PARAM_FIELDS,
    StrictMCPSerializer,
    collector_clean_fields,
    normalize_json_list,
    normalize_json_object,
    resolve_storage_cluster,
    validate_storage_limits,
)

SUPPORTED_ETL_CONFIGS = (
    "bk_log_text",
    "bk_log_json",
    "bk_log_delimiter",
    "bk_log_regexp",
)
SYSTEM_INTERNAL_NAMES = {
    "__ext",
    "__ext_json",
    "__parse_failure",
    "bk_host_id",
    "cloudid",
    "serverip",
    "gseindex",
    "iterationindex",
    "dteventtimestamp",
    "dteventtimestampnanos",
    "utctime",
    "_iteration_idx",
}


class StrictSerializer(StrictMCPSerializer):
    """拒绝未声明字段，避免 MCP 把模板或其它配置静默传入底层。"""

    unsupported_api_name = "clean config MCP"
    unsupported_field_message = "This field is not supported by {api_name}."


class CleanMetadataSerializer(StrictSerializer):
    field_name = serializers.CharField(required=True, label="元数据字段名")
    value = serializers.CharField(required=True, allow_blank=True, allow_null=True, label="元数据字段值")
    metadata_type = serializers.ChoiceField(required=True, choices=["path"], label="元数据类型")


class ExtJsonConfigSerializer(StrictSerializer):
    expand_depth = serializers.ChoiceField(required=False, allow_null=True, choices=[1, 2, 3], label="动态解析层级")


class CleanEtlParamsSerializer(StrictSerializer):
    separator_regexp = serializers.CharField(required=False, allow_blank=True, allow_null=True, label="正则表达式")
    is_grok = serializers.BooleanField(required=False, label="是否使用 Grok")
    separator = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        trim_whitespace=False,
        label="分隔符",
    )
    retain_original_text = serializers.BooleanField(required=False, label="是否保留原文")
    original_text_is_case_sensitive = serializers.BooleanField(required=False, label="原文是否大小写敏感")
    original_text_tokenize_on_chars = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        trim_whitespace=False,
        label="原文自定义分词符",
    )
    retain_extra_json = serializers.BooleanField(required=False, label="是否保留未定义 JSON 字段")
    ext_json_config = ExtJsonConfigSerializer(required=False, label="未定义 JSON 字段解析配置")
    enable_retain_content = serializers.BooleanField(required=False, label="是否保留清洗失败日志")
    record_parse_failure = serializers.BooleanField(required=False, label="是否记录清洗失败标记")
    path_regexp = serializers.CharField(required=False, allow_blank=True, allow_null=True, label="路径分割正则")
    metadata_fields = CleanMetadataSerializer(many=True, required=False, label="元数据字段")


class CleanFieldSerializer(StrictSerializer):
    field_index = serializers.IntegerField(required=False, allow_null=True, label="字段顺序")
    field_name = serializers.CharField(required=False, allow_blank=True, allow_null=True, label="字段名")
    alias_name = serializers.CharField(required=False, allow_blank=True, allow_null=True, label="字段别名")
    field_type = serializers.CharField(required=False, allow_blank=True, allow_null=True, label="字段类型")
    description = serializers.CharField(required=False, allow_blank=True, allow_null=True, label="字段说明")
    is_analyzed = serializers.BooleanField(required=False, label="是否分词")
    is_dimension = serializers.BooleanField(required=False, label="是否维度")
    is_time = serializers.BooleanField(required=False, label="是否时间字段")
    is_delete = serializers.BooleanField(required=True, label="是否删除")
    is_built_in = serializers.BooleanField(required=False, label="是否内置字段")
    option = serializers.DictField(required=False, label="字段选项")
    is_case_sensitive = serializers.BooleanField(required=False, label="是否大小写敏感")
    tokenize_on_chars = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        trim_whitespace=False,
        label="自定义分词符",
    )
    value = serializers.JSONField(required=False, allow_null=True, label="字段样例值")


def build_clean_config_readback(collector: dict[str, Any]) -> dict[str, Any]:
    return {
        "collector_config_id": collector.get("collector_config_id"),
        "bk_biz_id": collector.get("bk_biz_id"),
        "clean_config": {
            "etl_config": collector.get("etl_config") or "",
            "etl_params": normalize_json_object(collector.get("etl_params")),
            "fields": collector_clean_fields(collector),
        },
        "storage": {
            "storage_cluster_id": collector.get("storage_cluster_id"),
            "storage_cluster_name": collector.get("storage_cluster_name") or "",
            "storage_display_name": collector.get("storage_display_name") or "",
            "storage_cluster_type": collector.get("storage_cluster_type") or "",
            "retention": collector.get("retention"),
            "allocation_min_days": collector.get("allocation_min_days"),
            "storage_replies": collector.get("storage_replies"),
            "es_shards": collector.get("storage_shards_nums"),
        },
        "index_set": {
            "index_set_id": collector.get("index_set_id"),
            "table_id_prefix": collector.get("table_id_prefix") or "",
            "table_id": collector.get("table_id") or "",
            "sort_fields": normalize_json_list(collector.get("sort_fields")),
            "target_fields": normalize_json_list(collector.get("target_fields")),
        },
    }


class UpdateLogCollectorCleanConfigResource(Resource):
    """完整更新单个采集项的清洗、存储与索引集配置。"""

    class RequestSerializer(StrictSerializer):
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        collector_config_id = serializers.IntegerField(required=True, min_value=1, label="采集项ID")
        table_id = serializers.CharField(required=True, allow_blank=False, max_length=128, label="结果表ID")
        etl_config = serializers.ChoiceField(required=True, choices=SUPPORTED_ETL_CONFIGS, label="清洗类型")
        etl_params = CleanEtlParamsSerializer(required=True, label="清洗参数")
        fields = CleanFieldSerializer(many=True, required=True, allow_empty=True, label="清洗字段完整列表")
        storage_cluster_id = serializers.IntegerField(required=True, min_value=1, label="存储集群ID")
        retention = serializers.IntegerField(required=True, min_value=1, label="保留天数")
        allocation_min_days = serializers.IntegerField(required=True, min_value=0, label="冷热数据生效天数")
        storage_replies = serializers.IntegerField(required=True, min_value=0, label="ES副本数量")
        es_shards = serializers.IntegerField(required=True, min_value=1, label="ES分片数量")
        confirm = serializers.BooleanField(required=True, label="确认执行高风险写操作")

        def validate_confirm(self, value: bool) -> bool:
            if not value:
                raise serializers.ValidationError("Clean config write requires explicit confirm=true.")
            return value

    @staticmethod
    def ensure_collector_belongs_to_biz(collector: dict[str, Any], bk_biz_id: int) -> None:
        if str(collector.get("bk_biz_id")) != str(bk_biz_id):
            raise PermissionDenied("Collector config does not belong to the requested business.")

    @staticmethod
    def ensure_table_id_matches_collector(collector: dict[str, Any], table_id: str) -> None:
        expected_table_id = collector.get("table_id") or collector.get("collector_config_name_en")
        if expected_table_id and str(expected_table_id) != table_id:
            raise ValidationError(
                {"table_id": "table_id must match the collector result table; this tool cannot rename it."}
            )

    def prepare_write(self, collector, bk_biz_id, request_data):
        self.ensure_table_id_matches_collector(collector, request_data["table_id"])
        if request_data["etl_config"] == "bk_log_text":
            ignored_fields = [
                {
                    "field_name": field.get("field_name") or "",
                    "alias_name": field.get("alias_name") or "",
                    "reason": "bk_log_text_ignores_fields",
                }
                for field in request_data["fields"]
            ]
            request_data["fields"] = []
            return request_data, ignored_fields

        def signature(field):
            return (field.get("field_name") or "").lower(), (field.get("alias_name") or "").lower()

        builtin_pairs = {
            signature(field)
            for field in normalize_json_list(collector.get("fields"))
            if isinstance(field, Mapping) and field.get("is_built_in")
        }
        fields = []
        ignored_fields = []
        for field in request_data["fields"]:
            name, alias = signature(field)
            output_name = alias or name
            if field.get("is_built_in") or (
                output_name not in {"log", "time"}
                and ((name, alias) in builtin_pairs or output_name in SYSTEM_INTERNAL_NAMES)
            ):
                ignored_fields.append(
                    {
                        "field_name": field.get("field_name") or "",
                        "alias_name": field.get("alias_name") or "",
                        "reason": "built_in_field",
                    }
                )
                continue
            fields.append(field)
        request_data["fields"] = fields
        return request_data, ignored_fields

    def perform_request(self, validated_request_data):
        request_data = dict(validated_request_data)
        request_data.pop("confirm")
        bk_biz_id = request_data.pop("bk_biz_id")
        collector_config_id = request_data.pop("collector_config_id")

        username = get_request_username()
        if not username:
            raise PermissionDenied("Cannot resolve request username.")

        collector = api.log_search.data_bus_collectors(
            collector_config_id=collector_config_id,
            enforce_permission=True,
            bk_username=username,
        )
        self.ensure_collector_belongs_to_biz(collector, bk_biz_id)
        request_data, ignored_fields = self.prepare_write(collector, bk_biz_id, request_data)

        write_result = (
            api.log_search.update_log_collector_clean_config(
                collector_config_id=collector_config_id,
                enforce_permission=True,
                bk_username=username,
                sync_result_table=True,
                **request_data,
            )
            or {}
        )
        latest_collector = api.log_search.data_bus_collectors(
            collector_config_id=collector_config_id,
            enforce_permission=True,
            bk_username=username,
        )
        self.ensure_collector_belongs_to_biz(latest_collector, bk_biz_id)

        return {
            "collector_config_id": collector_config_id,
            "bk_biz_id": bk_biz_id,
            "requested_by": username,
            "ignored_fields": ignored_fields,
            "write_result": {
                key: write_result.get(key)
                for key in (
                    "etl_config",
                    "index_set_id",
                    "scenario_id",
                    "storage_cluster_id",
                    "retention",
                    "es_shards",
                )
                if key in write_result
            },
            "readback": build_clean_config_readback(latest_collector),
            "status_query": {
                "tool": "get_log_collector",
                "arguments": {
                    "bk_biz_id": bk_biz_id,
                    "collector_config_id": collector_config_id,
                },
                "retry_after_seconds": 5,
            },
        }


class UpdateLogCollectorStorageResource(UpdateLogCollectorCleanConfigResource):
    """只修改存储，沿用同一采集项的清洗配置、权限校验和同步写后回读。"""

    class RequestSerializer(StrictSerializer):
        unsupported_api_name = "storage config MCP"
        bk_biz_id = serializers.IntegerField(required=True, label="业务ID")
        collector_config_id = serializers.IntegerField(required=True, min_value=1, label="采集项ID")
        storage_cluster_id = serializers.IntegerField(required=False, min_value=1, label="存储集群ID")
        retention = serializers.IntegerField(required=False, min_value=1, label="保留天数")
        allocation_min_days = serializers.IntegerField(required=False, min_value=0, label="冷热数据生效天数")
        storage_replies = serializers.IntegerField(required=False, min_value=0, label="ES副本数量")
        es_shards = serializers.IntegerField(required=False, min_value=1, label="ES分片数量")
        confirm = serializers.BooleanField(required=True, label="确认执行高风险写操作")

        def validate_confirm(self, value):
            if not value:
                raise serializers.ValidationError("Storage config write requires explicit confirm=true.")
            return value

        def validate(self, attrs):
            if not any(key in attrs for key in (*STORAGE_PARAM_FIELDS, "allocation_min_days")):
                raise serializers.ValidationError("At least one storage parameter must be provided.")
            return attrs

    def prepare_write(self, collector, bk_biz_id, request_data):
        table_id = collector.get("table_id") or collector.get("collector_config_name_en")
        if not table_id:
            raise ValidationError({"collector_config_id": "Collector result table is not initialized yet."})
        etl_config = collector.get("etl_config") or "bk_log_text"
        if etl_config not in SUPPORTED_ETL_CONFIGS:
            raise ValidationError(
                {"etl_config": f"Collector uses unsupported clean type '{etl_config}'; update storage in UI."}
            )

        current_id = collector.get("storage_cluster_id")
        try:
            target_id = int(request_data.get("storage_cluster_id", current_id))
        except (TypeError, ValueError):
            target_id = 0
        if target_id < 1:
            raise ValidationError(
                {
                    "storage_cluster_id": "Collector has no valid storage_cluster_id; specify storage_cluster_id explicitly."
                }
            )
        cluster = resolve_storage_cluster(bk_biz_id, target_id)
        switched = str(current_id) != str(target_id)
        setup = normalize_json_object(cluster.get("setup_config"))
        hot_warm = cluster.get("enable_hot_warm", False)
        raw_retention = collector.get("retention")
        try:
            current_retention = int(raw_retention) if raw_retention is not None else 0
        except (TypeError, ValueError):
            current_retention = 0
        retention = current_retention if current_retention >= 1 else (setup.get("retention_days_default") or 7)
        shards = collector.get("storage_shards_nums") or setup.get("es_shards_default") or 1
        replicas = collector.get("storage_replies")
        if switched:
            shards = setup.get("es_shards_default") or shards
            replicas = setup.get("number_of_replicas_default")
        storage = {
            "storage_cluster_id": target_id,
            "retention": retention,
            "es_shards": max(1, shards),
            "storage_replies": replicas or 0,
            "allocation_min_days": (collector.get("allocation_min_days") or 0) if hot_warm and not switched else 0,
            **request_data,
        }
        if storage["allocation_min_days"] > 0 and not hot_warm:
            raise ValidationError(
                {
                    "allocation_min_days": [
                        "Selected storage cluster does not enable hot-warm tiering; allocation_min_days must be 0."
                    ]
                }
            )
        if storage["allocation_min_days"] > storage["retention"]:
            raise ValidationError({"allocation_min_days": ["allocation_min_days cannot exceed retention."]})
        validate_storage_limits(storage, setup)

        def declared_values(data, serializer_fields):
            return {key: value for key, value in data.items() if key in serializer_fields}

        params = declared_values(normalize_json_object(collector.get("etl_params")), CleanEtlParamsSerializer().fields)
        if (
            etl_config == "bk_log_json"
            and params.get("retain_extra_json")
            and isinstance(params.get("ext_json_config"), Mapping)
        ):
            params["ext_json_config"] = declared_values(params["ext_json_config"], ExtJsonConfigSerializer().fields)
        else:
            params.pop("ext_json_config", None)
        if "metadata_fields" in params:
            if params["metadata_fields"] is None:
                params.pop("metadata_fields", None)
            else:
                metadata_keys = CleanMetadataSerializer().fields
                params["metadata_fields"] = [
                    declared_values(item, metadata_keys)
                    for item in normalize_json_list(params["metadata_fields"])
                    if isinstance(item, Mapping)
                ]
        field_keys = CleanFieldSerializer().fields
        fields = (
            [
                {**declared_values(item, field_keys), "is_delete": bool(item.get("is_delete"))}
                for item in collector_clean_fields(collector)
            ]
            if etl_config != "bk_log_text"
            else []
        )
        return (
            {**storage, "table_id": table_id, "etl_config": etl_config, "etl_params": params, "fields": fields},
            [],
        )

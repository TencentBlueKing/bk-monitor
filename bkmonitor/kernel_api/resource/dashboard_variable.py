"""Dashboard variable value query facade for standalone and Unified MCP."""

import math
import re
from typing import Any

from django.conf import settings
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from bkm_space.api import SpaceApi
from bkm_space.utils import bk_biz_id_to_space_uid
from bkmonitor.models import MetricListCache
from bkmonitor.utils.range import CONDITION_CLASS_MAP
from bkmonitor.utils.request import get_request, get_request_tenant_id
from constants.data_source import DataSourceLabel, DataTypeLabel
from constants.mcp import MCP_SERVER_SUFFIX_TO_PERMISSION_ACTION
from constants.strategy import SYSTEM_EVENT_RT_TABLE_ID
from core.drf_resource import api
from core.errors.api import BKAPIError
from kernel_api.resource.mcp_response import MCPResource as Resource
from kernel_api.resource.metrics import ensure_bkbase_result_table_belongs_to_biz
from kernel_api.unified_mcp.permissions import (
    AuthorizationUnavailable,
    _parse_strict_biz_id,
    ensure_log_index_set_permission,
    ensure_monitor_business_permission,
)
from metadata.models import DataSource, DataSourceResultTable, ResultTable, TimeSeriesGroup
from monitor_web.grafana.resources.time_series import (
    KUBERNETES_VARIABLE_FIELDS,
    GetVariableField,
    GetVariableValue,
)

OS_SCENARIO = "os"
KUBERNETES_SCENARIO = "kubernetes"

CMDB_TYPES = frozenset({"host", "module", "set", "service_instance"})
KUBERNETES_TYPES = frozenset(KUBERNETES_VARIABLE_FIELDS.keys())
SCENARIO_TYPES = {
    OS_SCENARIO: CMDB_TYPES | frozenset({"dimension", "collect", "prometheus"}),
    KUBERNETES_SCENARIO: KUBERNETES_TYPES,
}

BKDATA_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
NUMERIC_WHERE_METHODS = frozenset({"gt", "gte", "lt", "lte"})
REGEX_WHERE_METHODS = frozenset({"reg", "nreg"})
KUBERNETES_WHERE_METHODS = frozenset({"eq", "neq", "include", "exclude", "reg", "nreg"})
WHERE_METHODS = frozenset(CONDITION_CLASS_MAP.keys()) | frozenset(
    {"is", "is not", "is one of", "is not one of", "exists", "does not exist"}
)
WHERE_CONDITIONS = frozenset({"and", "or"})

METRICS_MCP_ACTION = MCP_SERVER_SUFFIX_TO_PERMISSION_ACTION["metrics-query"]
EVENT_MCP_ACTION = MCP_SERVER_SUFFIX_TO_PERMISSION_ACTION["event-query"]

CMDB_ALLOWED_PARAM_KEYS = frozenset({"label_field", "value_field", "where"})
KUBERNETES_ALLOWED_PARAM_KEYS = frozenset({"label_field", "value_field", "where"})
PROMETHEUS_ALLOWED_PARAM_KEYS = frozenset({"promql", "start_time", "end_time"})
DIMENSION_ALLOWED_PARAM_KEYS = frozenset(
    {
        "data_source_label",
        "data_type_label",
        "field",
        "metric_field",
        "result_table_id",
        "data_label",
        "where",
        "start_time",
        "end_time",
        "interval",
        "index_set_id",
    }
)


def _require_strict_int(value: Any, field_name: str, *, min_value: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError({field_name: f"{field_name} must be an integer."})
    if min_value is not None and value < min_value:
        raise ValidationError({field_name: f"{field_name} must be >= {min_value}."})
    return value


def _validate_time_range(start_time: int, end_time: int) -> None:
    if end_time <= start_time:
        raise ValidationError({"params": {"end_time": "end_time must be greater than start_time."}})
    max_time_span = getattr(settings, "MCP_MAX_TIME_SPAN_SECONDS", 86400)
    if end_time - start_time > max_time_span:
        raise ValidationError(
            {
                "params": {
                    "time_span": (
                        "Query time span exceeds the limit. To avoid LLM context overflow, "
                        f"please split into batch queries. The limit is {max_time_span} seconds."
                    )
                }
            }
        )


def _require_string(value: Any, field_name: str, *, allow_blank: bool = False) -> str:
    if not isinstance(value, str):
        raise ValidationError({field_name: f"{field_name} must be a string."})
    if not allow_blank and not value.strip():
        raise ValidationError({field_name: f"{field_name} must be a non-empty string."})
    return value


def _reject_unknown_keys(params: dict[str, Any], allowed_keys: frozenset[str]) -> None:
    if "filter_dict" in params:
        raise ValidationError({"params": "filter_dict is not supported in MCP variable queries."})
    unknown = sorted(set(params.keys()) - allowed_keys)
    if unknown:
        raise ValidationError({"params": f"Unsupported parameter keys: {', '.join(unknown)}."})


def _validate_where(
    raw_where: Any,
    *,
    strict_methods: frozenset[str],
    allowed_keys: set[str] | None = None,
) -> list[dict[str, Any]]:
    if raw_where is None:
        return []
    if not isinstance(raw_where, list):
        raise ValidationError({"params": {"where": "where must be a list of condition objects."}})
    validated: list[dict[str, Any]] = []
    for index, item in enumerate(raw_where):
        if not isinstance(item, dict):
            raise ValidationError({"params": {"where": f"where[{index}] must be an object."}})
        key = _require_string(item.get("key"), f"where[{index}].key")
        if allowed_keys is not None and key not in allowed_keys:
            raise ValidationError({"params": {"where": f"Unsupported where[{index}].key '{key}'."}})
        method = _require_string(item.get("method"), f"where[{index}].method")
        if method not in strict_methods:
            raise ValidationError({"params": {"where": f"where[{index}].method '{method}' is not supported."}})
        if "value" not in item:
            raise ValidationError({"params": {"where": f"where[{index}].value is required."}})
        value = item["value"]
        if not isinstance(value, list):
            raise ValidationError({"params": {"where": f"where[{index}].value must be a list."}})
        for v_index, elem in enumerate(value):
            if not isinstance(elem, str | int | float | bool):
                raise ValidationError({"params": {"where": f"where[{index}].value[{v_index}] must be a scalar value."}})
        if method in NUMERIC_WHERE_METHODS:
            if not value:
                raise ValidationError(
                    {"params": {"where": f"where[{index}].value must be non-empty for method '{method}'."}}
                )
            for v_index, elem in enumerate(value):
                if isinstance(elem, bool):
                    raise ValidationError(
                        {"params": {"where": f"where[{index}].value[{v_index}] must be numeric for '{method}'."}}
                    )
                try:
                    num = float(elem)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValidationError(
                        {"params": {"where": f"where[{index}].value[{v_index}] must be numeric for '{method}'."}}
                    ) from exc
                if not math.isfinite(num):
                    raise ValidationError(
                        {"params": {"where": f"where[{index}].value[{v_index}] must be finite for '{method}'."}}
                    )
        if method in REGEX_WHERE_METHODS:
            for v_index, elem in enumerate(value):
                if not isinstance(elem, str):
                    raise ValidationError(
                        {"params": {"where": f"where[{index}].value[{v_index}] must be a regex string."}}
                    )
                try:
                    re.compile(elem)
                except re.error as exc:
                    raise ValidationError(
                        {"params": {"where": f"where[{index}].value[{v_index}] is not a valid regex."}}
                    ) from exc
        condition = item.get("condition")
        entry: dict[str, Any] = {"key": key, "method": method, "value": value}
        if condition is not None:
            if not isinstance(condition, str) or condition.lower() not in WHERE_CONDITIONS:
                raise ValidationError({"params": {"where": f"where[{index}].condition must be 'and' or 'or'."}})
            entry["condition"] = condition.lower()
        validated.append(entry)
    return validated


def _validate_pipe_fields(
    raw_value: Any,
    field_name: str,
    *,
    allow_empty: bool,
    allowed_fields: set[str] | None = None,
) -> str:
    text = _require_string(raw_value, field_name, allow_blank=allow_empty)
    tokens = [token for token in text.split("|") if token]
    if not allow_empty and not tokens:
        raise ValidationError({"params": {field_name: f"{field_name} must contain at least one field."}})
    if allowed_fields is not None:
        invalid = [token for token in tokens if token not in allowed_fields]
        if invalid:
            raise ValidationError({"params": {field_name: f"Unsupported {field_name} field(s): {', '.join(invalid)}."}})
    return "|".join(tokens)


def _get_allowed_cmdb_fields(scope_type: str) -> set[str]:
    allowed = {item["bk_property_id"] for item in GetVariableField.extend_fields.get(scope_type, [])}
    if scope_type != "service_instance":
        try:
            properties = api.cmdb.get_object_attribute(bk_obj_id=scope_type) or []
        except BKAPIError as exc:
            raise AuthorizationUnavailable("CMDB variable field metadata is unavailable.") from exc
        allowed.update(
            item["bk_property_id"] for item in properties if isinstance(item, dict) and item.get("bk_property_id")
        )
    return allowed


def _ensure_concrete_non_global_space(bk_biz_id: int) -> str:
    if bk_biz_id == 0:
        raise ValidationError({"bk_biz_id": "A concrete business ID is required; 0 is not allowed."})
    space_uid = bk_biz_id_to_space_uid(bk_biz_id)
    if not space_uid:
        raise ValidationError({"bk_biz_id": "Unable to resolve a valid query space from bk_biz_id."})
    space = SpaceApi.get_space_detail(space_uid=space_uid)
    if not space:
        raise ValidationError({"bk_biz_id": "The target space does not exist."})
    if getattr(space, "is_global", False):
        raise ValidationError({"bk_biz_id": "Global query spaces are not allowed for MCP variable queries."})
    return space_uid


def _all_data_sources_are_platform(bk_tenant_id: str, data_ids: list[int]) -> bool:
    unique_ids = list(dict.fromkeys(data_ids))
    if not unique_ids:
        return False
    platform_ids = set(
        DataSource.objects.filter(
            bk_tenant_id=bk_tenant_id,
            bk_data_id__in=unique_ids,
            is_platform_data_id=True,
        ).values_list("bk_data_id", flat=True)
    )
    return len(platform_ids) == len(unique_ids)


def _ensure_metric_result_table_belongs_to_biz(
    bk_biz_id: int,
    result_table_id: str,
    *,
    data_source_label: str,
    data_type_label: str,
    data_label: str = "",
) -> None:
    """确认监控/自定义时序结果表及可选 data_label 属于当前租户的目标业务，或为平台内置/全局表。"""
    bk_tenant_id = get_request_tenant_id()
    normalized_data_label = (data_label or "").strip()

    result_table = ResultTable.objects.filter(
        bk_tenant_id=bk_tenant_id,
        table_id=result_table_id,
        is_deleted=False,
    ).first()
    if result_table is not None:
        if normalized_data_label and (getattr(result_table, "data_label", None) or "") != normalized_data_label:
            raise ValidationError(
                {"params": {"data_label": "data_label does not match the authorized result_table_id."}}
            )
        if int(result_table.bk_biz_id) in (0, int(bk_biz_id)):
            return
        data_ids = list(
            DataSourceResultTable.objects.filter(bk_tenant_id=bk_tenant_id, table_id=result_table_id).values_list(
                "bk_data_id", flat=True
            )
        )
        if _all_data_sources_are_platform(bk_tenant_id, data_ids):
            return
        raise ValidationError({"params": {"result_table_id": "The result table does not belong to the target space."}})

    group = TimeSeriesGroup.objects.filter(
        bk_tenant_id=bk_tenant_id,
        table_id=result_table_id,
        is_delete=False,
    ).first()
    if group is not None:
        if normalized_data_label and (getattr(group, "data_label", None) or "") != normalized_data_label:
            raise ValidationError(
                {"params": {"data_label": "data_label does not match the authorized result_table_id."}}
            )
        if int(group.bk_biz_id) in (0, int(bk_biz_id)):
            return
        if _all_data_sources_are_platform(bk_tenant_id, [group.bk_data_id]):
            return
        raise ValidationError({"params": {"result_table_id": "The result table does not belong to the target space."}})

    cache_filters: dict[str, Any] = {
        "bk_tenant_id": bk_tenant_id,
        "data_source_label": data_source_label,
        "data_type_label": data_type_label,
        "result_table_id": result_table_id,
        "bk_biz_id__in": [0, bk_biz_id],
    }
    if normalized_data_label:
        cache_filters["data_label"] = normalized_data_label
    if MetricListCache.objects.filter(**cache_filters).exists():
        return

    raise ValidationError({"params": {"result_table_id": "The result table does not exist in the target space."}})


def _format_options(raw_items: Any) -> list[dict[str, str]]:
    if not raw_items:
        return []
    formatted: list[dict[str, str]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        label = item.get("label", "")
        value = item.get("value", "")
        formatted.append(
            {
                "label": "" if label is None else str(label),
                "value": "" if value is None else str(value),
            }
        )
    return formatted


class GetDashboardVariableValueResource(Resource):
    """MCP 仪表盘变量可选值查询。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        type = serializers.CharField(label="查询类型", allow_blank=False)
        scenario = serializers.ChoiceField(
            choices=(OS_SCENARIO, KUBERNETES_SCENARIO),
            required=False,
            default=OS_SCENARIO,
            label="场景",
        )
        params = serializers.DictField(label="查询参数")

        def to_internal_value(self, data):
            if isinstance(data, dict) and "bk_biz_id" in data:
                _parse_strict_biz_id(data["bk_biz_id"])
            return super().to_internal_value(data)

        def validate_bk_biz_id(self, value: int) -> int:
            if value == 0:
                raise ValidationError("A concrete business ID is required; 0 is not allowed.")
            return value

        def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
            scenario = attrs["scenario"]
            scope_type = attrs["type"]
            allowed_types = SCENARIO_TYPES.get(scenario, frozenset())
            if scope_type not in allowed_types:
                raise ValidationError({"type": f"Unsupported variable type '{scope_type}' for scenario '{scenario}'."})
            return attrs

    def _validate_branch_params(self, scenario: str, scope_type: str, raw_params: dict[str, Any]) -> dict[str, Any]:
        params = dict(raw_params)

        if scenario == OS_SCENARIO and scope_type in CMDB_TYPES:
            _reject_unknown_keys(params, CMDB_ALLOWED_PARAM_KEYS)
            if "label_field" not in params or "value_field" not in params:
                raise ValidationError({"params": "label_field and value_field are required for CMDB variable queries."})
            return {
                "label_field": _validate_pipe_fields(params["label_field"], "label_field", allow_empty=True),
                "value_field": _validate_pipe_fields(params["value_field"], "value_field", allow_empty=False),
                "where": _validate_where(params.get("where"), strict_methods=frozenset(CONDITION_CLASS_MAP.keys())),
            }

        if scenario == KUBERNETES_SCENARIO:
            _reject_unknown_keys(params, KUBERNETES_ALLOWED_PARAM_KEYS)
            if "label_field" not in params or "value_field" not in params:
                raise ValidationError(
                    {"params": "label_field and value_field are required for Kubernetes variable queries."}
                )
            allowed_fields = {item["bk_property_id"] for item in KUBERNETES_VARIABLE_FIELDS[scope_type]}
            return {
                "label_field": _validate_pipe_fields(
                    params["label_field"], "label_field", allow_empty=True, allowed_fields=allowed_fields
                ),
                "value_field": _validate_pipe_fields(
                    params["value_field"], "value_field", allow_empty=False, allowed_fields=allowed_fields
                ),
                "where": _validate_where(
                    params.get("where"),
                    strict_methods=KUBERNETES_WHERE_METHODS,
                    allowed_keys=allowed_fields,
                ),
            }

        if scenario == OS_SCENARIO and scope_type == "collect":
            _reject_unknown_keys(params, frozenset())
            return {}

        if scenario == OS_SCENARIO and scope_type == "prometheus":
            _reject_unknown_keys(params, PROMETHEUS_ALLOWED_PARAM_KEYS)
            promql = _require_string(params.get("promql"), "promql")
            start_time = _require_strict_int(params.get("start_time"), "start_time", min_value=1)
            end_time = _require_strict_int(params.get("end_time"), "end_time", min_value=1)
            _validate_time_range(start_time, end_time)
            return {"promql": promql, "start_time": start_time, "end_time": end_time}

        if scenario == OS_SCENARIO and scope_type == "dimension":
            _reject_unknown_keys(params, DIMENSION_ALLOWED_PARAM_KEYS)
            raw_source = _require_string(params.get("data_source_label"), "data_source_label").strip()
            if raw_source == "prometheus":
                raise ValidationError(
                    {"params": {"data_source_label": "For prometheus variables, use type='prometheus' instead."}}
                )
            if "data_type_label" not in params or not isinstance(params.get("data_type_label"), str):
                raise ValidationError({"params": {"data_type_label": "data_type_label must be a string."}})
            field = _require_string(params.get("field"), "field").replace("tags.", "")
            _validate_pipe_fields(field, "field", allow_empty=False)
            metric_field = _require_string(params.get("metric_field"), "metric_field")
            result_table_id = _require_string(params.get("result_table_id"), "result_table_id")
            validated: dict[str, Any] = {
                "data_source_label": raw_source,
                "data_type_label": params["data_type_label"].strip(),
                "field": field,
                "metric_field": metric_field,
                "result_table_id": result_table_id,
                "where": _validate_where(params.get("where"), strict_methods=WHERE_METHODS),
            }
            if "data_label" in params and params["data_label"] is not None:
                validated["data_label"] = _require_string(params["data_label"], "data_label", allow_blank=True).strip()
            if "index_set_id" in params and params["index_set_id"] is not None:
                validated["index_set_id"] = _require_strict_int(params["index_set_id"], "index_set_id", min_value=1)
            has_start = "start_time" in params and params["start_time"] is not None
            has_end = "end_time" in params and params["end_time"] is not None
            if has_start != has_end:
                raise ValidationError({"params": "start_time and end_time must be provided together."})
            if has_start and has_end:
                start_time = _require_strict_int(params["start_time"], "start_time", min_value=1)
                end_time = _require_strict_int(params["end_time"], "end_time", min_value=1)
                _validate_time_range(start_time, end_time)
                validated["start_time"] = start_time
                validated["end_time"] = end_time
            if "interval" in params and params["interval"] is not None:
                validated["interval"] = _require_strict_int(params["interval"], "interval", min_value=1)
            return validated

        raise ValidationError({"type": f"Unsupported variable type '{scope_type}' for scenario '{scenario}'."})

    def _authorize_and_execute_dimension(
        self, request, bk_biz_id: int, space_uid: str, validated_params: dict[str, Any]
    ):
        from kernel_api.unified_mcp.dispatcher import _ensure_event_table_belongs_to_biz

        resolved = GetVariableValue.resolve_dimension_target(bk_biz_id, validated_params)
        data_source_label = resolved["data_source_label"]
        data_type_label = resolved["data_type_label"]
        resolved_params = resolved["params"]

        if data_source_label == DataSourceLabel.BK_LOG_SEARCH and data_type_label in (
            DataTypeLabel.LOG,
            DataTypeLabel.TIME_SERIES,
        ):
            index_set_id = resolved["index_set_id"]
            if index_set_id is None or str(index_set_id).strip() == "":
                raise ValidationError({"params": {"index_set_id": "A resolvable log index_set_id is required."}})
            index_set_id_int = _parse_strict_biz_id(index_set_id)
            if index_set_id_int < 1:
                raise ValidationError({"params": {"index_set_id": "index_set_id must be a positive integer."}})
            ensure_log_index_set_permission(request, bk_biz_id, index_set_id_int)
            resolved["index_set_id"] = index_set_id_int
        elif data_source_label == DataSourceLabel.BK_DATA and data_type_label == DataTypeLabel.TIME_SERIES:
            ensure_monitor_business_permission(request, bk_biz_id, ("explore_metric_v2", METRICS_MCP_ACTION))
            ensure_bkbase_result_table_belongs_to_biz(bk_biz_id, resolved_params["result_table_id"])
            # BkBase 维度查询会拼入 SQL，严格限制列名为合法标识符，禁止表达式或子查询注入。
            for field_token in resolved["fields"]:
                if not BKDATA_IDENTIFIER_RE.fullmatch(field_token):
                    raise ValidationError(
                        {"params": {"field": f"Invalid BkBase dimension identifier '{field_token}'."}}
                    )
            if not BKDATA_IDENTIFIER_RE.fullmatch(resolved_params["metric_field"]):
                raise ValidationError(
                    {
                        "params": {
                            "metric_field": f"Invalid BkBase metric identifier '{resolved_params['metric_field']}'."
                        }
                    }
                )
            for idx, cond in enumerate(resolved_params.get("where", [])):
                if not BKDATA_IDENTIFIER_RE.fullmatch(cond["key"]):
                    raise ValidationError(
                        {"params": {"where": f"Invalid BkBase where[{idx}].key identifier '{cond['key']}'."}}
                    )
        elif (data_source_label, data_type_label) in (
            (DataSourceLabel.CUSTOM, DataTypeLabel.EVENT),
            (DataSourceLabel.BK_MONITOR_COLLECTOR, DataTypeLabel.LOG),
        ):
            ensure_monitor_business_permission(request, bk_biz_id, ("explore_metric_v2", EVENT_MCP_ACTION))
            _ensure_event_table_belongs_to_biz(
                {
                    "bk_biz_id": bk_biz_id,
                    "table": resolved_params["result_table_id"],
                    "data_source_label": data_source_label,
                    "data_type_label": data_type_label,
                }
            )
        elif (
            data_source_label == DataSourceLabel.BK_MONITOR_COLLECTOR
            and data_type_label == DataTypeLabel.EVENT
            and resolved_params["result_table_id"] == SYSTEM_EVENT_RT_TABLE_ID
        ):
            ensure_monitor_business_permission(request, bk_biz_id, ("explore_metric_v2", EVENT_MCP_ACTION))
        elif (data_source_label, data_type_label) in (
            (DataSourceLabel.BK_MONITOR_COLLECTOR, DataTypeLabel.TIME_SERIES),
            (DataSourceLabel.CUSTOM, DataTypeLabel.TIME_SERIES),
        ):
            ensure_monitor_business_permission(request, bk_biz_id, ("explore_metric_v2", METRICS_MCP_ACTION))
            _ensure_metric_result_table_belongs_to_biz(
                bk_biz_id,
                resolved_params["result_table_id"],
                data_source_label=data_source_label,
                data_type_label=data_type_label,
                data_label=resolved_params.get("data_label", ""),
            )
        else:
            raise ValidationError(
                {
                    "params": (
                        f"Unsupported dimension data source: "
                        f"data_source_label='{data_source_label}', data_type_label='{data_type_label}'."
                    )
                }
            )

        return GetVariableValue().query_dimension_from_resolved(
            bk_biz_id,
            resolved,
            allow_cookies_filter=False,
            restrict_translation_to_biz=True,
            space_uid=space_uid,
        )

    def perform_request(self, validated_request_data: dict[str, Any]) -> list[dict[str, str]]:
        bk_biz_id = validated_request_data["bk_biz_id"]
        scenario = validated_request_data["scenario"]
        scope_type = validated_request_data["type"]

        space_uid = _ensure_concrete_non_global_space(bk_biz_id)
        validated_params = self._validate_branch_params(scenario, scope_type, validated_request_data["params"])

        request = get_request(peaceful=True)
        backend = GetVariableValue()

        if scenario == OS_SCENARIO and scope_type in CMDB_TYPES:
            ensure_monitor_business_permission(request, bk_biz_id, ("view_host_v2",))
            allowed_fields = _get_allowed_cmdb_fields(scope_type)
            validated_params["label_field"] = _validate_pipe_fields(
                validated_params["label_field"], "label_field", allow_empty=True, allowed_fields=allowed_fields
            )
            validated_params["value_field"] = _validate_pipe_fields(
                validated_params["value_field"], "value_field", allow_empty=False, allowed_fields=allowed_fields
            )
            validated_params["where"] = _validate_where(
                validated_params["where"],
                strict_methods=frozenset(CONDITION_CLASS_MAP.keys()),
                allowed_keys=allowed_fields,
            )
            raw = backend.query_cmdb(scope_type, bk_biz_id, validated_params)
        elif scenario == KUBERNETES_SCENARIO:
            ensure_monitor_business_permission(request, bk_biz_id, ("view_business_v2",))
            raw = backend.query_kubernetes(scope_type, bk_biz_id, validated_params)
        elif scenario == OS_SCENARIO and scope_type == "collect":
            ensure_monitor_business_permission(request, bk_biz_id, ("view_collection_v2",))
            raw = backend.query_collect(bk_biz_id, validated_params)
        elif scenario == OS_SCENARIO and scope_type == "prometheus":
            ensure_monitor_business_permission(request, bk_biz_id, ("explore_metric_v2", METRICS_MCP_ACTION))
            raw = backend.query_promql(bk_biz_id, validated_params, allow_cookies_filter=False)
        elif scenario == OS_SCENARIO and scope_type == "dimension":
            raw = self._authorize_and_execute_dimension(request, bk_biz_id, space_uid, validated_params)
        else:
            raise ValidationError({"type": f"Unsupported variable type '{scope_type}' for scenario '{scenario}'."})

        return _format_options(raw)

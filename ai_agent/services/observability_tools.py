"""In-process read-only observability tools backed by Unified MCP with strict user IAM."""

from __future__ import annotations

from contextlib import contextmanager
from copy import copy, deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
import json
import logging
import math
import re
import threading
import time
from typing import Any

from django.conf import settings
from django.db import close_old_connections
from django.http import HttpRequest
from jsonschema import Draft7Validator, Draft202012Validator, ValidationError as JsonSchemaValidationError
from rest_framework.exceptions import PermissionDenied, ValidationError

from ai_agent.services.agent_timing import DIRECTORY_TOOLS, TIMING_TOOLS, project_timing
from ai_agent.services.log_records import log_total_may_be_capped
from ai_agent.services.metric_series import normalize_metric_series
from ai_agent.services.query_summary import compact_query_result, enrich_strategy_result
from ai_agent.services.trace_summary import annotate_trace_result, trace_detail_summary
from bkmonitor.utils.local import local
from bkmonitor.utils.request import get_request, set_request
from constants.common import DEFAULT_TENANT_ID
from kernel_api.unified_mcp.permissions import (
    _INLINE_SESSION_ATTESTATION,
    INTERNAL_FIELDS,
    AuthorizationUnavailable,
    authenticated_session_user,
    log_index_sets,
    log_mcp_event,
    normalize_biz_id_arg,
    session_permission_state,
)
from kernel_api.unified_mcp.registry import ToolDefinition, get_tool_registry

logger = logging.getLogger("ai_whale")

READ_CAPABILITIES = frozenset({"discovery", "query", "analysis", "detail", "relation"})
# 按 Unified MCP 领域划分：开放观测数据、状态查询与元数据领域；
# 涉及采集清洗配置、预计算规则配置及主机文件提取操作的领域暂不纳入。
READ_CATEGORIES = (
    "metrics",
    "log",
    "alert",
    "event",
    "apm",
    "rum",
    "uptime_check",
    "dashboard",
    "relation",
    "alert_handling",
    "metadata",
)
DEFERRED_CONFIG_OPERATION_CATEGORIES = frozenset(
    {
        "log_collection",
        "metric_collection",
        "recording_rule",
        "log_extract",
    }
)
DEFAULT_LOOKUP_PAGE_SIZE = 25
MAX_LOOKUP_PAGE_SIZE = 50
OPTIONAL_TIME_RANGE_TOOLS = frozenset({"get_alert_event_ts", "list_rum_fields", "get_rum_statistics"})
MAX_RESPONSE_BYTES = 240_000
MAX_PAGE_SIZE = 100
MAX_TIME_SPAN_SECONDS = 86_400
_SHANGHAI_TZ = timezone(timedelta(hours=8))
_STRICT_INT_RE = re.compile(r"^-?[0-9]+$")
_LOCAL_SENTINEL = object()

INLINE_OBSERVABILITY_TOOL_NAMES = frozenset(
    {
        "lookup_tool",
        "lookup_tool_schema",
        "lookup_metadata",
        "lookup_permissions",
        "execute_tool",
    }
)


def _schema(properties: dict[str, Any] | None = None, required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties or {},
        "required": list(required),
        "additionalProperties": False,
    }


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))


def _result_rows(result: Any):
    """Locate the primary row list of a query result: `data` itself or the largest list inside `data`."""
    data = result.get("data") if isinstance(result, dict) else None
    if isinstance(data, list):
        return data, lambda rows: {**result, "data": rows}
    if isinstance(data, dict):
        # 策略列表还包含通知组、标签等筛选项，不能把这些目录当作策略行。
        primary = {
            "search_alarm_strategies": "strategy_config_list",
            "get_index_set_fields": "fields",
            "get_trace_detail": "trace_data",
            "search_spans": "data",
        }.get(result.get("tool_name"))
        if primary and isinstance(data.get(primary), list):
            return data[primary], lambda rows: {**result, "data": {**data, primary: rows}}
        lists = [(key, value) for key, value in data.items() if isinstance(value, list) and value]
        if lists:
            key = max(lists, key=lambda item: _json_size(item[1]))[0]
            return data[key], lambda rows: {**result, "data": {**data, key: rows}}
    return None, None


def _scene_index_set_ids(route, user, biz):
    """Resolve the complete server routing result, never infer sources from sampled rows."""
    if not isinstance(route, dict) or route.get("is_partial"):
        return []
    explicit = route.get("index_set_ids")
    if explicit is not None and (
        not isinstance(explicit, list) or not explicit or not all(type(i) is int and i > 0 for i in explicit)
    ):
        return []
    indices = set(explicit or [])
    tables = route.get("result_table_id")
    if tables is None:
        return sorted(indices)
    if not isinstance(tables, list) or not tables or not all(isinstance(t, str) and t for t in tables):
        return []
    physical = set()
    for table in tables:
        if match := re.fullmatch(r"bklog_index_set_([1-9][0-9]{0,18})(?:_.+)?", table):
            indices.add(int(match[1]))
        else:
            physical.add(table)
    if physical:
        try:
            catalog = log_index_sets(user, biz)
        except AuthorizationUnavailable:
            return []
        matched = set()
        for item in catalog:
            if not isinstance(item, dict) or not isinstance(item.get("indices"), list):
                continue
            for source in item["indices"]:
                table = source.get("result_table_id") if isinstance(source, dict) else None
                if isinstance(table, str) and table in physical:
                    index = item.get("index_set_id")
                    if type(index) is not int or index <= 0:
                        return []
                    indices.add(index)
                    matched.add(table)
        if physical != matched:
            return []
    return sorted(indices)


def _complete_alert_result(result: dict) -> bool:
    """告警详情只有在宿主未裁剪、关键词过滤未丢行时，才能作为完整证据。"""
    if result.get("status") != "success" or result.get("host_truncation"):
        return False
    filtered = result.get("host_filter")
    if filtered is None:
        return True
    return (
        isinstance(filtered, dict)
        and type(filtered.get("matched_rows")) is int
        and type(filtered.get("upstream_rows")) is int
        and 0 <= filtered["matched_rows"] == filtered["upstream_rows"]
    )


def _dashboard_rows(folders):
    """先展开已授权的仪表盘，再按条目过滤与截断，避免首个目录过大导致整页为空。"""
    return [
        {"folder": folder.get("title"), "title": item["title"], "uid": item.get("uid")}
        for folder in folders
        if isinstance(folder, dict) and isinstance(folder.get("dashboards"), list)
        for item in folder["dashboards"]
        if isinstance(item, dict) and item.get("has_permission") is True and item.get("title")
    ]


def _valid_event_total(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    total = int(value)
    return total if total >= 0 and float(value) == total else None


def _event_samples(data: dict[str, Any], *, host_filtered: bool = False) -> dict[str, Any]:
    """裁剪事件检索的模型展示字段；无可靠命中总数或经过本地二次过滤时禁止推断总数发卡。"""

    def display(field):
        if isinstance(field, dict):
            return field.get("alias") or field.get("value")
        return field

    keys = ("time", "source", "event_name", "type", "target", "event.content")
    items = [{key: display(row[key]) for key in keys if key in row} for row in data["list"] if isinstance(row, dict)]
    upstream_total = _valid_event_total(data.get("total"))
    if not host_filtered and upstream_total is not None:
        return {
            "list": items,
            "sample_count": len(items),
            "total": upstream_total,
        }
    out: dict[str, Any] = {
        "list": items,
        "sample_count": len(items),
        "total": None,
        "display_hint": (
            "row_keyword 仅过滤当前页样本，无法代表全量命中事件总数。直接用文字列出匹配样本，不要调用结构化展示工具。"
            if host_filtered
            else "仅有本页样本，未返回命中总数。直接用文字列出时间、事件和目标，不要调用结构化展示工具。"
        ),
    }
    if host_filtered and upstream_total is not None:
        out["upstream_total"] = upstream_total
    return out


def schema_outline(schema: dict[str, Any], *, limit: int = 3000) -> dict[str, Any]:
    """Compact parameter outline excluding host-managed fields (bk_biz_id, start_time, end_time)."""
    host_fields = {"bk_biz_id", "start_time", "end_time"}

    def shape(field: dict[str, Any], depth: int, describe: bool, skip: set[str] | tuple[str, ...] = ()):
        item = {key: field[key] for key in ("type", "default", "minimum", "maximum", "minItems") if key in field}
        if isinstance(field.get("enum"), list):
            item["enum"] = field["enum"][:20]
        if describe and isinstance(field.get("description"), str):
            item["description"] = field["description"][:160]
        if depth < 4 and isinstance(field.get("properties"), dict):
            item["required"] = [name for name in field.get("required") or [] if name not in skip]
            item["properties"] = {
                name: shape(child, depth + 1, describe)
                for name, child in field["properties"].items()
                if name not in skip and isinstance(child, dict)
            }
        if depth < 4 and isinstance(field.get("items"), dict):
            item["items"] = shape(field["items"], depth + 1, describe)
        return item

    outline = shape(schema, 0, True, host_fields)
    return outline if _json_size(outline) <= limit else shape(schema, 0, False, host_fields)


TIME_RANGE_SCHEMA: dict[str, Any] = {
    **_schema(
        {
            "lookback": {"type": "integer", "minimum": 1, "maximum": 86400},
            "unit": {"type": "string", "enum": ["seconds", "minutes", "hours", "days"]},
            "start": {"type": "string", "maxLength": 40, "description": "带时区偏移的 ISO 8601 起点"},
            "end": {"type": "string", "maxLength": 40, "description": "带时区偏移的 ISO 8601 终点"},
            "format": {
                "type": "string",
                "enum": ["unix_seconds", "unix_milliseconds", "iso8601", "datetime"],
                "default": "unix_seconds",
                "description": "按底层 schema 选择；datetime 为业务时区 Asia/Shanghai 的年月日时分秒",
            },
        }
    ),
    "oneOf": [
        {"required": ["lookback", "unit"], "not": {"anyOf": [{"required": ["start"]}, {"required": ["end"]}]}},
        {"required": ["start", "end"], "not": {"anyOf": [{"required": ["lookback"]}, {"required": ["unit"]}]}},
    ],
}


INLINE_OBSERVABILITY_TOOL_SPECS: dict[str, dict[str, Any]] = {
    "lookup_tool": {
        "description": (
            "[只读发现] 在当前业务检索可用的监控只读查询工具。按 category/capability 筛选，tool_name 只接收精确工具名。"
            "查看 prerequisites 后调用 lookup_tool_schema 读取完整参数契约；不支持写入、导出或需确认操作。"
        ),
        "parameters": _schema(
            {
                "category": {"type": "string", "enum": list(READ_CATEGORIES)},
                "capability": {"type": "string", "enum": sorted(READ_CAPABILITIES)},
                "tool_name": {"type": "string", "maxLength": 128},
                "page": {"type": "integer", "minimum": 1, "maximum": 100},
                "page_size": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_LOOKUP_PAGE_SIZE,
                    "default": DEFAULT_LOOKUP_PAGE_SIZE,
                },
            }
        ),
    },
    "lookup_tool_schema": {
        "description": (
            "[只读契约] 读取精确工具的 input_schema、prerequisites、permission、limits 和 host_time_input。"
            "bk_biz_id 由宿主绑定；不要猜测索引集、表、指标、应用或仪表盘 ID，应先调用前置工具获取。"
        ),
        "parameters": _schema({"tool_name": {"type": "string", "maxLength": 128}}, ("tool_name",)),
    },
    "lookup_metadata": {
        "description": "[只读元数据] 查询当前业务的 BCS 集群列表。当前会话业务已绑定，不能搜索或切换其他业务。",
        "parameters": _schema(),
    },
    "lookup_permissions": {
        "description": (
            "[只读权限] 用户询问权限或某次查询被拒时核验当前用户在当前业务的真实权限，不必每次查询前调用。"
            "实例标识须来自前置工具结果；本工具只探测权限并返回申请链接，不授予权限，也不替代执行时鉴权。"
        ),
        "parameters": _schema(
            {
                "category": {"type": "string", "enum": list(READ_CATEGORIES)},
                "tool_name": {"type": "string", "maxLength": 128},
                "resource_context": _schema(
                    {
                        name: {"type": kind}
                        for name, kind in (
                            ("alert_id", "string"),
                            ("app_name", "string"),
                            ("dashboard_uid", "string"),
                            ("id", "string"),
                            ("index_set_id", "integer"),
                            ("service_name", "string"),
                            ("table", "string"),
                            ("table_id", "string"),
                            ("target_type", "string"),
                            ("task_id", "integer"),
                        )
                    }
                ),
            }
        ),
    },
    "execute_tool": {
        "description": (
            "[只读执行] 按契约在进程内以当前登录用户身份执行监控只读查询工具；先满足 prerequisites。"
            "已有明确参数契约可直接执行，否则先调 lookup_tool_schema；不要在同一批并行调用读取契约与执行。"
            "参数不符时按返回的 mcp_error_hint 与 expected_input 一次修正。"
            "tool_args 只传业务参数，bk_biz_id 由宿主强制绑定当前业务。"
            "工具需要指定时间时传顶层 time_range，并从 tool_args 省略 start_time/end_time，"
            '例如最近 15 分钟传 time_range={"lookback":15,"unit":"minutes"}，由宿主生成准确时间戳。'
            "目录型结果较大时可传 row_keyword 在宿主侧过滤匹配行；时间跨度最多 24 小时，分页最多 100 条。"
            "成功返回的 result_ref 可直接传给 publish_*_card 发布结构化卡片。"
        ),
        "parameters": _schema(
            {
                "tool_name": {"type": "string", "maxLength": 128},
                "tool_args": {"type": "object"},
                "time_range": TIME_RANGE_SCHEMA,
                "timing_only": {
                    "type": "boolean",
                    "description": "仅查 Agent 耗时时用于 APM 应用、服务、问答列表和执行线，精简目录并省略消息正文。",
                },
                "row_keyword": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 80,
                    "description": "宿主侧过滤列表结果：只保留任一字段文本包含该关键词的行（不区分大小写）",
                },
            },
            ("tool_name", "tool_args"),
        ),
    },
}


class InlineObservabilityError(ValueError):
    """Structured contract/validation error returned safely to the model."""

    def __init__(self, code: str, message: str = "", *, hint: str = "", expected_input: dict | None = None):
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.hint = hint
        self.expected_input = expected_input


class InlinePermissionDenied(PermissionError):
    """Structured strict user-IAM denial carrying action & apply_url guidance."""

    def __init__(
        self,
        message: str,
        *,
        tool_name: str = "",
        action_id: str = "",
        action_name: str = "",
        apply_url: str = "",
        missing_permissions: list[dict[str, Any]] | None = None,
    ):
        super().__init__(message)
        self.tool_name = tool_name
        self.action_id = action_id
        self.action_name = action_name
        self.apply_url = apply_url
        self.missing_permissions = list(missing_permissions or [])


@dataclass(frozen=True)
class CapturedUserContext:
    """Immutable snapshot of the authenticated SaaS user captured on the HTTP request thread."""

    user: Any
    username: str
    tenant_id: str
    gateway_user_auth: dict[str, str] | None = None


def _parse_strict_biz_id(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        raise InlineObservabilityError("invalid_bk_biz_id", "当前会话缺少有效的整数业务 ID")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and _STRICT_INT_RE.fullmatch(value.strip()):
        return int(value.strip())
    raise InlineObservabilityError("invalid_bk_biz_id", "当前会话缺少有效的整数业务 ID")


def _capture_gateway_user_auth(request: Any) -> dict[str, str] | None:
    try:
        from api.bk_incident.user_auth import extract_gateway_user_auth
    except Exception:  # pylint: disable=broad-except
        return None
    auth_map = extract_gateway_user_auth(request)
    return dict(auth_map) if auth_map else None


def capture_user_context(*, request: Any = None) -> CapturedUserContext | None:
    """Capture the authenticated Django request user strictly (no admin fallback)."""
    req = request if request is not None else get_request(peaceful=True)
    if req is None:
        return None
    user = getattr(req, "user", None)
    if getattr(user, "is_authenticated", False) is not True:
        return None
    username = getattr(user, "username", None)
    if not isinstance(username, str) or not username.strip():
        return None
    tenant_id = getattr(user, "tenant_id", None)
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        if getattr(settings, "ENABLE_MULTI_TENANT_MODE", False):
            return None
        tenant_id = DEFAULT_TENANT_ID
    captured = copy(user)
    captured.username = username.strip()
    captured.tenant_id = tenant_id.strip()
    return CapturedUserContext(
        user=captured,
        username=captured.username,
        tenant_id=captured.tenant_id,
        gateway_user_auth=_capture_gateway_user_auth(req),
    )


@contextmanager
def inprocess_request_scope(user_ctx: CapturedUserContext, bk_biz_id: int):
    """Bind the authenticated user and business to an isolated request for this tool call."""
    previous = {attr: getattr(local, attr, _LOCAL_SENTINEL) for attr in ("current_request", "username", "bk_tenant_id")}
    request = HttpRequest()
    request.method = "POST"
    request.content_type = "application/json"
    request.path = "/ai_whale/inline_observability/"
    request.META["HTTP_X_BK_TENANT_ID"] = user_ctx.tenant_id
    request.user = copy(user_ctx.user)
    request.biz_id = bk_biz_id
    request.skip_check = False
    request._inline_session_attestation = _INLINE_SESSION_ATTESTATION
    try:
        set_request(request)
        yield request
    finally:
        for attr, value in previous.items():
            if value is _LOCAL_SENTINEL:
                if hasattr(local, attr):
                    delattr(local, attr)
            else:
                setattr(local, attr, value)
        close_old_connections()


def _action_display_name(action_id: str) -> str:
    if not action_id:
        return ""
    try:
        from bkmonitor.iam.action import get_action_by_id

        return str(get_action_by_id(action_id).name)
    except Exception:
        return action_id


def is_readonly_observability_tool(tool: ToolDefinition) -> bool:
    """Strict read-only, business-scoped catalog filter for inline chat observability tools."""
    properties = tool.input_schema.get("properties", {}) if isinstance(tool.input_schema, dict) else {}
    return (
        tool.risk == "query"
        and tool.requires_confirmation is False
        and tool.category in READ_CATEGORIES
        and bool(tool.capabilities)
        and set(tool.capabilities).issubset(READ_CAPABILITIES)
        and isinstance(properties, dict)
        and "bk_biz_id" in properties
    )


class InlineObservabilitySession:
    """Per-turn in-process read-only observability session bound to one user and one bk_biz_id."""

    def __init__(
        self,
        *,
        user_ctx: CapturedUserContext,
        bk_biz_id: Any,
        time_anchor: datetime | None = None,
        followup_context: dict | None = None,
        direct_alert_id: str = "",
        alert_reader=None,
    ):
        self._alert_reader = alert_reader
        self.user_ctx = user_ctx
        self.biz_id_int = _parse_strict_biz_id(bk_biz_id)
        self.biz_id = str(self.biz_id_int)
        # 每轮创建独立会话。固定相对时间的终点，让关键词查询、结构化过滤和聚类可比较。
        self.time_anchor = time_anchor or datetime.now(timezone.utc)
        self.followup_context = followup_context or {}
        self._lock = threading.RLock()
        self._unavailable_tools: dict[str, str] = {}
        self._timing_directories: dict[tuple, list] = {}
        self._direct_alert_id = direct_alert_id
        self._authorized_graph = None

    def _time_values(
        self,
        time_range: dict[str, Any] | None,
        properties: dict[str, Any],
        limits: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if not time_range:
            raise InlineObservabilityError(
                "time_range_required",
                '该工具需要时间范围，请传顶层 time_range（例如 {"lookback": 15, "unit": "minutes"}）。',
            )
        try:
            if "lookback" in time_range:
                end = self.time_anchor
                seconds = (
                    int(time_range["lookback"])
                    * {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}[time_range["unit"]]
                )
                start = end - timedelta(seconds=seconds)
            else:
                start = datetime.fromisoformat(str(time_range["start"]).replace("Z", "+00:00"))
                end = datetime.fromisoformat(str(time_range["end"]).replace("Z", "+00:00"))
            if start.utcoffset() is None or end.utcoffset() is None:
                raise InlineObservabilityError(
                    "time_range_timezone_required", "time_range 的 start/end 必须带时区偏移。"
                )
            start = start.astimezone(timezone.utc)
            end = end.astimezone(timezone.utc)
        except InlineObservabilityError:
            raise
        except (ValueError, TypeError, OverflowError, KeyError):
            raise InlineObservabilityError("invalid_query_time", "time_range 时间参数格式无效。") from None

        native_format = time_range.get("format", "unix_seconds")
        precision = 1000 if native_format == "unix_milliseconds" else 1_000_000
        start = start.replace(microsecond=(start.microsecond // precision) * precision)
        end = end.replace(microsecond=(end.microsecond // precision) * precision)
        span = (end - start).total_seconds()
        max_span = min(MAX_TIME_SPAN_SECONDS, float(limits.get("max_time_span_seconds") or MAX_TIME_SPAN_SECONDS))
        if not (0 < span <= max_span):
            raise InlineObservabilityError(
                "query_time_span_exceeded",
                f"单次查询时间跨度需大于 0 且不超过 {int(max_span)} 秒（最多 24 小时）。",
            )

        values: dict[str, Any] = {}
        for key, instant in (("start_time", start), ("end_time", end)):
            if native_format.startswith("unix_"):
                ts = int(instant.timestamp() * (1000 if native_format == "unix_milliseconds" else 1))
                kind = (properties.get(key) or {}).get("type")
                is_numeric = kind in ("integer", "number") or (
                    isinstance(kind, list) and any(k in ("integer", "number") for k in kind)
                )
                values[key] = ts if is_numeric else str(ts)
            elif native_format == "iso8601":
                values[key] = instant.isoformat()
            else:
                values[key] = instant.astimezone(_SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S")
        return values, {
            "start_utc": start.isoformat(),
            "end_utc": end.isoformat(),
            "start_local": start.astimezone(_SHANGHAI_TZ).isoformat(),
            "end_local": end.astimezone(_SHANGHAI_TZ).isoformat(),
            "duration_seconds": span,
            "native_format": native_format,
        }

    def _get_readonly_tool(self, tool_name: str) -> ToolDefinition:
        registry = get_tool_registry()
        try:
            tool = registry.get(tool_name)
        except KeyError:
            raise InlineObservabilityError(
                "unknown_tool", f"未找到工具 {tool_name}，请先调用 lookup_tool 获取精确工具名。"
            ) from None
        if not is_readonly_observability_tool(tool):
            raise InlineObservabilityError(
                "tool_not_available_as_readonly",
                f"工具 {tool_name} 不在当前只读观测目录内（写操作、导出或需确认工具禁止在对话中执行）。",
            )
        return tool

    def lookup_tool(self, args: dict[str, Any]) -> dict[str, Any]:
        registry = get_tool_registry()
        tool_name = args.get("tool_name")
        category = args.get("category")
        capability = args.get("capability")
        page = int(args.get("page") or 1)
        page_size = min(int(args.get("page_size") or DEFAULT_LOOKUP_PAGE_SIZE), MAX_LOOKUP_PAGE_SIZE)

        with inprocess_request_scope(self.user_ctx, self.biz_id_int) as scoped_request:
            authenticated_session_user(scoped_request, self.biz_id_int)
            candidates = [
                tool
                for tool in registry.list(tool_name=tool_name, category=category, capability=capability)
                if is_readonly_observability_tool(tool)
            ]
            if tool_name and not candidates:
                raise InlineObservabilityError(
                    "tool_not_available_as_readonly",
                    f"工具 {tool_name} 不存在或不属于当前只读观测目录。",
                )

            available: list[dict[str, Any]] = []
            # Legacy tools that share all of their actions share the same space-level decision.
            legacy_states: dict[tuple[str, ...], str] = {}
            for tool in candidates:
                actions = tool.legacy_action_ids
                if tool.permission_exempt:
                    state = "exempt"
                elif not tool.native_permission and actions in legacy_states:
                    state = legacy_states[actions]
                else:
                    state = session_permission_state(tool, scoped_request, self.biz_id_int)["state"]
                    if not tool.native_permission:
                        legacy_states[actions] = state
                if state == "missing":
                    continue
                item = tool.summary(state)
                available.append(
                    {
                        "name": item["name"],
                        "title": item["title"],
                        "category": item["category"],
                        "capabilities": item["capabilities"],
                        "required_context": item.get("required_context", []),
                        "prerequisites": item.get("prerequisites", []),
                        "permission_state": item["permission_state"],
                        "description": str(item.get("description") or "")[:800],
                    }
                )

            total = len(available)
            start = (page - 1) * page_size
            log_mcp_event(
                "inline_lookup_tool",
                scoped_request,
                bk_biz_id=self.biz_id,
                category=category or "",
                total=total,
            )
            return {
                "catalog_version": registry.catalog_version,
                "tools": available[start : start + page_size],
                "pagination": {"page": page, "page_size": page_size, "total": total},
                "scope": f"当前业务(bk_biz_id={self.biz_id})",
                "readonly_filter_applied": True,
            }

    def lookup_tool_schema(self, args: dict[str, Any]) -> dict[str, Any]:
        tool_name = str(args.get("tool_name") or "").strip()
        registry = get_tool_registry()
        with inprocess_request_scope(self.user_ctx, self.biz_id_int) as scoped_request:
            authenticated_session_user(scoped_request, self.biz_id_int)
            tool = self._get_readonly_tool(tool_name)
            contract = tool.schema_payload(registry.catalog_version)
            properties = (contract.get("input_schema") or {}).get("properties", {})
            if {"start_time", "end_time"}.issubset(properties):
                time_required = tool_name not in OPTIONAL_TIME_RANGE_TOOLS
                host_time_input = {
                    "required": time_required,
                    "parameter": "execute_tool.time_range",
                    "relative_example": {"lookback": 15, "unit": "minutes"},
                    "omit_tool_args": ["start_time", "end_time"],
                    "instruction": (
                        "宿主生成真实时间戳；绝对窗口使用带时区偏移的 ISO 8601 start/end。format 依据本契约选择。"
                        if time_required
                        else "可选时间窗口：不传时使用后端默认窗口；需指定窗口时传顶层 time_range（禁止手传 start_time/end_time）。"
                    ),
                }
            else:
                host_time_input = {"required": False, "instruction": "该工具不使用 time_range。"}
            return {
                "host_time_input": host_time_input,
                **contract,
                "host_binding": {"bk_biz_id": self.biz_id},
                "host_limits": {
                    "max_rows": MAX_PAGE_SIZE,
                    "max_time_span_seconds": MAX_TIME_SPAN_SECONDS,
                    "read_only": True,
                },
            }

    def lookup_metadata(self, _args: dict[str, Any]) -> dict[str, Any]:
        result = self.execute_tool({"tool_name": "list_bcs_clusters", "tool_args": {}})
        return {
            "metadata_type": "bcs_clusters",
            "bk_biz_id": self.biz_id,
            "bcs_clusters": result.get("data"),
        }

    def lookup_permissions(self, args: dict[str, Any]) -> dict[str, Any]:
        registry = get_tool_registry()
        tool_name = args.get("tool_name")
        category = args.get("category")
        resource_context = dict(args.get("resource_context") or {})
        if resource_context and not tool_name:
            raise InlineObservabilityError(
                "resource_context_requires_tool_name", "传 resource_context 时必须指定精确 tool_name。"
            )

        with inprocess_request_scope(self.user_ctx, self.biz_id_int) as scoped_request:
            authenticated_session_user(scoped_request, self.biz_id_int)
            if tool_name:
                tools = [self._get_readonly_tool(tool_name)]
            else:
                tools = [t for t in registry.list(category=category) if is_readonly_observability_tool(t)][:20]

            scopes = []
            missing = []
            for tool in tools:
                state = session_permission_state(
                    tool, scoped_request, self.biz_id_int, resource_context, include_apply_guide=True
                )
                scopes.append({**state, "category": tool.category})
                if state["state"] == "missing":
                    action_id = state.get("action_id") or tool.iam_action
                    missing.append(
                        {
                            "tool_name": tool.name,
                            "category": tool.category,
                            "action_id": action_id,
                            "action_name": _action_display_name(action_id),
                            "apply_url": state.get("apply_url", ""),
                            "resource": state.get("resource", {}),
                        }
                    )
            return {
                "bk_biz_id": self.biz_id,
                "authorized": bool(scopes) and all(s["authorized"] for s in scopes),
                "scopes": scopes,
                "missing_permissions": missing,
                "next_step": "请用户按 apply_url 申请权限后重试" if missing else "",
            }

    def _apply_row_keyword_and_cap(
        self, result: dict[str, Any], row_keyword: str | None, *, app_name: str = ""
    ) -> dict[str, Any]:
        if row_keyword:
            rows, rebuild = _result_rows(result)
            if rows is None:
                raise InlineObservabilityError(
                    "row_keyword_requires_list_result",
                    "当前工具返回不是列表结构，无法使用 row_keyword 过滤，请去掉 row_keyword 重试。",
                )
            needle = row_keyword.casefold()
            matched = [row for row in rows if needle in json.dumps(row, ensure_ascii=False, default=str).casefold()]
            result = {
                **rebuild(matched),
                "host_filter": {
                    "row_keyword": row_keyword,
                    "matched_rows": len(matched),
                    "upstream_rows": len(rows),
                },
            }
        # 限定在已授权且匹配的行内统计，避免摘要包含被过滤掉的 Span。
        if result.get("status", "success") == "success" and result.get("tool_name") in {
            "get_trace_detail",
            "search_spans",
            "get_span_detail",
        }:
            result = {
                **result,
                "data": annotate_trace_result(result["tool_name"], result.get("data"), app_name=app_name),
            }
        if _json_size(result) <= MAX_RESPONSE_BYTES:
            return result
        if view := compact_query_result(result, lambda candidate: _json_size(candidate) <= MAX_RESPONSE_BYTES):
            return view
        rows, rebuild = _result_rows(result)
        if rows is None:
            raise InlineObservabilityError(
                "result_too_large_reduce_query",
                "查询结果体积超出单次上下文上限，请缩小时间范围、补充过滤条件或传 row_keyword 后重查。",
            )
        lo, hi = 0, len(rows)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _json_size(rebuild(rows[:mid])) <= MAX_RESPONSE_BYTES - 1024:
                lo = mid
            else:
                hi = mid - 1
        if not lo:
            raise InlineObservabilityError(
                "result_too_large_reduce_query",
                "单条查询结果过大，请缩小返回字段或查询条件后重试。",
            )
        return {
            **rebuild(rows[:lo]),
            "host_truncation": {
                "returned_rows": lo,
                "upstream_rows": len(rows),
                "instruction": (
                    "结果超出单次返回上限，仅保留前若干条且顺序沿用上游；"
                    "严禁将展示条数当作总数，请传 row_keyword 或补充过滤条件重查。"
                ),
            },
        }

    def _query_timing(self, tool_name: str, values: dict, state: dict):
        # 每次都先完成当前用户、资源及权限校验。只在同一轮复用小目录，按权限来源隔离。
        key = None
        if tool_name in DIRECTORY_TOOLS:
            key = (
                tool_name,
                state["authorization_source"],
                state["matched_action_id"],
                json.dumps(values, sort_keys=True),
            )
            if key in self._timing_directories:
                return deepcopy(self._timing_directories[key])

        raw = dispatch_tool(tool_name, dict(values))
        try:
            data = project_timing(tool_name, raw)
        except ValueError as exc:
            raise InlineObservabilityError("invalid_timing_result", "未取得有效的 Agent 耗时数据。") from exc
        if key and data and len(self._timing_directories) < 8 and _json_size(data) <= MAX_RESPONSE_BYTES:
            self._timing_directories[key] = deepcopy(data)
        return data

    def execute_tool(self, args: dict[str, Any], *, graph_access_checker=None) -> dict[str, Any]:
        # 只有标准趋势追问的宿主能绑定原图。沿用指标范围查询的目录、参数、时间及权限检查，
        # 但以告警详情页的图表服务读取样本，避免 PromQL 计算时刻与原图桶起点错位。
        graph = args.get("tool_name") == "alert_graph_query"
        if graph:
            if not self._authorized_graph or args != {
                "tool_name": "alert_graph_query",
                "tool_args": {"id": self._direct_alert_id},
            }:
                raise InlineObservabilityError("invalid_alert_graph", "请先核对本轮告警详情。")
            args = self._authorized_graph
        tool_name = str(args.get("tool_name") or "").strip()
        if tool_name == "get_alert_info":
            # 后续查询只能使用最近一次完整详情生成的原图参数。
            self._authorized_graph = None
        raw_tool_args = args.get("tool_args")
        if not isinstance(raw_tool_args, dict):
            raise InlineObservabilityError("invalid_tool_args", "tool_args 必须是 JSON 对象。")

        registry = get_tool_registry()
        tool = self._get_readonly_tool(tool_name)
        if tool_name in self._unavailable_tools:
            raise AuthorizationUnavailable(code=self._unavailable_tools[tool_name])
        values = deepcopy(raw_tool_args)

        if INTERNAL_FIELDS.intersection(values):
            raise InlineObservabilityError(
                "internal_fields_forbidden",
                "身份与权限控制字段由宿主注入，禁止在 tool_args 中传入。",
            )
        if "confirm" in values:
            raise InlineObservabilityError(
                "confirmation_not_allowed_by_readonly_schema",
                "只读查询工具不接受 confirm 参数。",
            )
        if "bk_biz_id" in values and str(values["bk_biz_id"]).strip() != self.biz_id:
            raise InlineObservabilityError(
                "cross_business_query_rejected",
                f"当前会话已限定在业务 bk_biz_id={self.biz_id}，不允许跨业务查询。",
            )
        if values.get("is_platform"):
            raise InlineObservabilityError(
                "platform_wide_query_rejected",
                "当前会话不支持跨业务平台级全量查询。",
            )

        schema = tool.input_schema
        properties = schema.get("properties") or {}
        # 快照与告警详情的 id 都是告警 ID，当前策略详情的 id 则是策略 ID。
        id_is_alert = tool_name in {"get_alert_info", "get_strategy_snapshot"}
        if self.followup_context.get("dynamic_alert"):
            # 动态推荐只继承服务端确认的告警，不能让模型提供的参数替换查询目标。
            fields = ("alert_id", "id") if id_is_alert else ("alert_id",)
            if any(key in values and values[key] != self.followup_context["alert_id"] for key in fields):
                raise InlineObservabilityError("alert_target_mismatch", "追问目标与上一轮已确认的告警不一致。")
        for key in ("alert_id", "app_name", "trace_id", "span_id", "index_set_id"):
            if key in properties and key in self.followup_context:
                values.setdefault(key, self.followup_context[key])
        if id_is_alert and self.followup_context.get("alert_id"):
            values.setdefault("id", str(self.followup_context["alert_id"]))
        biz_type = (properties.get("bk_biz_id") or {}).get("type")
        if biz_type == "integer":
            values["bk_biz_id"] = self.biz_id_int
        else:
            values["bk_biz_id"] = self.biz_id

        if tool_name == "list_alerts":
            if "show_aggs" in properties:
                values.setdefault("show_aggs", False)
            if isinstance(values.get("status"), list):
                values["status"] = [
                    upper
                    if isinstance(item, str) and (upper := item.strip().upper()) in {"ABNORMAL", "RECOVERED", "CLOSED"}
                    else item
                    for item in values["status"]
                ]

        # Enforce pagination bounds <= 100
        for key in ("page_size", "limit", "size", "per_page"):
            field = properties.get(key)
            if not isinstance(field, dict):
                continue
            if key not in values and field.get("type") in ("integer", "string"):
                try:
                    default_val = min(max(int(field.get("default") or MAX_PAGE_SIZE), 1), MAX_PAGE_SIZE)
                    if "maximum" in field:
                        default_val = min(default_val, int(field["maximum"]))
                except (TypeError, ValueError):
                    default_val = MAX_PAGE_SIZE
                values[key] = str(default_val) if field["type"] == "string" else default_val
            if key in values:
                if isinstance(values[key], bool):
                    raise InlineObservabilityError("invalid_query_limit", f"分页参数 {key} 必须是 1~100 的整数。")
                try:
                    count = int(values[key])
                except (TypeError, ValueError):
                    raise InlineObservabilityError(
                        "invalid_query_limit", f"分页参数 {key} 必须是 1~100 的整数。"
                    ) from None
                if not (1 <= count <= MAX_PAGE_SIZE):
                    raise InlineObservabilityError(
                        "query_limit_exceeds_100",
                        f"分页参数 {key} 不能超过 {MAX_PAGE_SIZE}。",
                    )
                if field.get("type") == "string" and type(values[key]) is int:
                    values[key] = str(count)
        if (
            (properties.get("page") or {}).get("type") == "string"
            and type(values.get("page")) is int
            and values["page"] >= 1
        ):
            values["page"] = str(values["page"])

        # Host-managed time_range generation
        time_window = None
        if "start_time" in properties and "end_time" in properties:
            if "start_time" in values or "end_time" in values:
                raise InlineObservabilityError(
                    "use_time_range_instead_of_manual_timestamps",
                    "请勿在 tool_args 中手算 start_time/end_time，请改为传顶层 time_range 参数。",
                )
            contract = tool.schema_payload(registry.catalog_version)
            from ai_agent.services.card_followup import followup_time_range

            effective_range = args.get("time_range") or followup_time_range(self.followup_context)
            # Tools whose backend resource supplies a default window (e.g. alert event ts, RUM field discovery/stats) may omit time_range.
            if effective_range or tool_name not in OPTIONAL_TIME_RANGE_TOOLS:
                generated, time_window = self._time_values(effective_range, properties, contract.get("limits") or {})
                values.update(generated)
        elif args.get("time_range"):
            raise InlineObservabilityError(
                "tool_does_not_accept_time_range",
                f"工具 {tool_name} 不接收时间窗口参数，请去掉 time_range 后重试。",
            )

        timing_only = args.get("timing_only", False)
        if timing_only:
            if tool_name not in TIMING_TOOLS:
                raise InlineObservabilityError("unsupported_timing_query", "此工具不支持 timing_only，请移除该参数。")
            if tool_name not in DIRECTORY_TOOLS and values.setdefault("group_field", "trace_id") != "trace_id":
                raise InlineObservabilityError("unsupported_timing_query", "耗时统计请按 trace_id 查询单轮执行线。")
            if tool_name == "llm_mcp_search_flows":
                values["include_input_output"] = False

        # Validate tool_args against Draft7 JSON Schema
        normalize_biz_id_arg(values)
        schema_errors = sorted(
            Draft7Validator(schema).iter_errors(values),
            key=lambda err: ".".join(str(p) for p in err.absolute_path),
        )
        if schema_errors:
            first = schema_errors[0]
            field_path = "/".join(str(p) for p in first.absolute_path) or "(root)"
            raise InlineObservabilityError(
                "arguments_do_not_match_tool_schema",
                f"工具 {tool_name} 参数不符合 Schema 规范。",
                hint=f"{field_path}: {first.message}"[:240],
                expected_input=schema_outline(schema),
            )

        if tool.name in {"search_logs", "analyze_field"}:
            target_type = values.get("target_type", "index_set")
            required_arg = "table_id_conditions" if target_type == "scene" else "index_set_id"
            if not values.get(required_arg):
                raise InlineObservabilityError(
                    "arguments_do_not_match_tool_schema",
                    f"{required_arg} is required for {target_type} mode.",
                    hint=f"{required_arg}: required for target_type={target_type}",
                    expected_input=schema_outline(schema),
                )
            if target_type == "scene":
                # The caller's optional index (including a card default) does not select the tables.
                values.pop("index_set_id", None)

        # Strict user-level IAM authorization + isolated request execution
        with inprocess_request_scope(self.user_ctx, self.biz_id_int) as scoped_request:
            strict = (self._alert_reader or self._direct_alert_id) and tool_name in {
                "get_alert_info",
                "search_spans",
                "get_trace_detail",
                "get_span_detail",
                "search_logs",
                "get_index_set_fields",
            }
            state = session_permission_state(
                tool,
                scoped_request,
                self.biz_id_int,
                values,
                include_apply_guide=True,
                **({"native_only": True} if strict else {}),
            )
            if state["state"] != "granted":
                action_id = state.get("action_id") or tool.iam_action
                action_name = _action_display_name(action_id)
                raise InlinePermissionDenied(
                    f"当前用户缺少执行 {tool_name} 所需的权限（{action_name or action_id}）。",
                    tool_name=tool_name,
                    action_id=action_id,
                    action_name=action_name,
                    apply_url=state.get("apply_url", ""),
                )

            scoped_request.mcp_permission_source = state["authorization_source"]
            scoped_request.mcp_permission_action = state["matched_action_id"]
            if tool.native_permission:
                scoped_request.native_mcp_tool = tool.name
            if tool_name == "get_trace_detail" and not args.get("row_keyword"):
                # 仅本次进程内查询可在 MCP 超限时改为同一批 Span 的摘要，不能跳过本地行过滤。
                scoped_request.inline_trace_summary = partial(
                    trace_detail_summary, app_name=str(values.get("app_name") or "")
                )
            # Follow-ups may inherit the actual resource from a server-bound card.
            resource_scope = {
                key: values[key]
                for key in (
                    "index_set_id",
                    "app_name",
                    "service_name",
                    "alert_id",
                    "id",
                    "dashboard_uid",
                    "table_id",
                    "table",
                    "data_source_label",
                    "data_type_label",
                )
                if type(values.get(key)) is int or (isinstance(values.get(key), str) and values[key].strip())
            }
            if tool_name in {"search_logs", "analyze_field"}:
                resource_scope["target_type"] = target_type
                if target_type == "scene":
                    scoped_request.inline_scene_route = None
            if self._alert_reader and (graph or tool_name == "get_alert_traces"):
                if graph:
                    tool_name = "alert_graph_query"
                    data, resource_scope = self._alert_reader(
                        tool_name,
                        self._direct_alert_id,
                        start_time=int(values["start_time"]),
                        end_time=int(values["end_time"]),
                    )
                else:
                    data, resource_scope = self._alert_reader(tool_name, values["alert_id"])
                    resource_scope = {**resource_scope, "alert_id": values["alert_id"]}
            elif graph:
                data = _read_alert_graph(
                    alert_id=self._direct_alert_id,
                    bk_biz_id=self.biz_id_int,
                    start_time=int(values["start_time"]),
                    end_time=int(values["end_time"]),
                    **({"authorize_graph": graph_access_checker} if graph_access_checker else {}),
                )
                tool_name = "alert_graph_query"
            elif timing_only:
                data = self._query_timing(tool_name, values, state)
            else:
                data = dispatch_tool(tool_name, dict(values))
            if resource_scope.get("target_type") == "scene":
                route = scoped_request.inline_scene_route or data
                resource_scope["index_set_ids"] = _scene_index_set_ids(route, scoped_request.user, self.biz_id_int)

        if tool_name == "search_spans" and self._direct_alert_id:
            from ai_agent.services.alert_instances import project_spans

            data = project_spans(data)
        if tool_name == "get_dashboard_tree_list" and isinstance(data, list):
            data = _dashboard_rows(data)
        raw_result: dict[str, Any] = {
            "status": "success",
            "tool_name": tool_name,
            "data": data,
            "meta": {"truncated": False},
        }
        if tool_name == "get_trace_detail" and isinstance(data, dict) and data.get("summary_only") is True:
            raw_result["truncated"] = True
            raw_result["data"] = {"trace_summary": {**data["trace_summary"], "app_name": values.get("app_name", "")}}
        if isinstance(data, dict) and data.get("is_partial") is True:
            raw_result["status"] = "partial_result"
            reasons = data.get("partial_reasons")
            if isinstance(reasons, list):
                raw_result["partial_scopes"] = sorted(
                    {
                        scope
                        for reason in reasons
                        if isinstance(reason, dict) and isinstance(reason.get("scopes"), list)
                        for scope in reason["scopes"]
                        if isinstance(scope, str)
                    }
                )
        elif tool_name == "execute_range_query":
            raw_result["data"] = normalize_metric_series(data)
        raw_result = enrich_strategy_result(raw_result, values)
        bounded = self._apply_row_keyword_and_cap(
            raw_result, args.get("row_keyword"), app_name=values.get("app_name", "")
        )

        facts: dict[str, Any] = {}
        if timing_only and tool_name not in DIRECTORY_TOOLS:
            facts["timing_scope"] = (
                "elapsed_time 单位为微秒。has_output 仅表示有输出预览。span_timing 只统计返回的节点，"
                "sum_us 仅含 timed_count 个有耗时的节点，可能并行或嵌套，不能相加当作整轮耗时。"
            )
        final_data = bounded.get("data")
        if tool_name == "get_span_detail":
            # 在结果压缩为 trace_summary 之前，优先从原始 Span 响应提取真实 trace_id。
            actual_trace = ""
            if isinstance(data, dict):
                actual_trace = str(data.get("trace_id") or data.get("traceId") or "").strip().lower()
            if not actual_trace and isinstance(final_data, dict):
                actual_trace = str(final_data.get("trace_id") or final_data.get("traceId") or "").strip().lower()
                if not actual_trace:
                    summary_span = (
                        final_data.get("trace_summary", {}).get("span")
                        if isinstance(final_data.get("trace_summary"), dict)
                        else None
                    )
                    if isinstance(summary_span, dict):
                        actual_trace = (
                            str(summary_span.get("traceId") or summary_span.get("trace_id") or "").strip().lower()
                        )
            req_app = str(values.get("app_name") or "").strip()
            req_span = str(values.get("span_id") or "").strip().lower()
            span_trace_map = self.followup_context.get("span_trace_map")
            mapped_expected = (
                str(span_trace_map.get(f"{req_app}:{req_span}") or "").strip().lower()
                if isinstance(span_trace_map, dict) and req_app and req_span
                else ""
            )
            if mapped_expected:
                expected_traces = [mapped_expected]
            else:
                expected_traces = [
                    str(tid).strip().lower()
                    for tid in (self.followup_context.get("trace_ids") or ())
                    if str(tid or "").strip()
                ]
                single_expected = str(self.followup_context.get("trace_id") or "").strip().lower()
                if single_expected and single_expected not in expected_traces:
                    expected_traces.append(single_expected)
            if expected_traces and actual_trace and actual_trace not in expected_traces:
                facts["trace_id_mismatch"] = True
                if len(expected_traces) == 1:
                    facts["expected_trace_id"] = expected_traces[0]
                else:
                    facts["expected_trace_ids"] = expected_traces
                facts["actual_trace_id"] = actual_trace
                facts["mismatch_hint"] = (
                    "单 Span 查询按 span_id 返回最新记录，其所属 trace_id 与当前追问的目标 Trace 不一致，"
                    "不能把该 Span 当作目标 Trace 的证据。"
                )
        if tool_name == "get_index_set_fields" and isinstance(data, dict) and isinstance(data.get("config"), list):
            for item in data["config"]:
                if (
                    isinstance(item, dict)
                    and item.get("name") == "clustering_config"
                    and type(item.get("is_active")) is bool
                ):
                    facts["clustering_enabled"] = item["is_active"]
                    break
        if tool_name == "get_alert_info" and _complete_alert_result(bounded):
            from ai_agent.services.alert_metric_query import alert_metric_query

            query = alert_metric_query(final_data, alert_id=values.get("id"), bk_biz_id=self.biz_id)
            if query:
                if self._direct_alert_id and self._direct_alert_id == str(values.get("id")):
                    self._authorized_graph = query
                facts["alert_metric_query"] = query
        if tool_name == "search_logs" and isinstance(final_data, dict) and isinstance(final_data.get("list"), list):
            rows = final_data["list"]
            conditions = values.get("conditions")
            filters = conditions.get("field_list") if isinstance(conditions, dict) else None
            facts = {
                "structured_filter_fields": [
                    rule["field_name"]
                    for rule in (filters if isinstance(filters, list) else [])
                    if isinstance(rule, dict) and isinstance(rule.get("field_name"), str)
                ],
                "total_scope": "上游查询命中数，不包含 row_keyword 对当前页样本的二次过滤。",
                "returned_rows": len(rows),
                "reported_total": final_data.get("total"),
                "independent_event_count": "unknown",
                "interpretation_limit": (
                    "total 是上游命中数，去重口径未验证；相同时间戳和正文只是相同样本，"
                    "不能据此推断真实独立事件数或断言业务无异常。"
                ),
            }
            if resource_scope.get("target_type") == "index_set" and log_total_may_be_capped(final_data):
                facts["total_scope"] += (
                    "明细计数可能已达上限，不能视为精确总数。若日志卡回执给出更大的 match_count，以聚合计数为准。"
                )
            if all(isinstance(row, dict) and "dtEventTimeStamp" in row and "log" in row for row in rows):
                facts["distinct_timestamp_content_pairs"] = len(
                    {
                        json.dumps([row["dtEventTimeStamp"], row["log"]], ensure_ascii=False, sort_keys=True)
                        for row in rows
                    }
                )

        return {
            "host_query": {
                **({"time_window": time_window} if time_window else {}),
                "catalog_version": registry.catalog_version,
                "bk_biz_id": self.biz_id,
                "tool_name": tool_name,
            },
            **({"host_evidence": facts} if facts else {}),
            **({"_resource_scope": resource_scope} if resource_scope else {}),
            **bounded,
        }

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in INLINE_OBSERVABILITY_TOOL_SPECS:
            raise InlineObservabilityError("unsupported_observability_tool", f"不支持的观测工具：{name}")
        params = dict(arguments or {})
        try:
            Draft202012Validator(INLINE_OBSERVABILITY_TOOL_SPECS[name]["parameters"]).validate(params)
        except JsonSchemaValidationError as err:
            field_path = "/".join(str(p) for p in err.absolute_path) or "(root)"
            raise InlineObservabilityError(
                "invalid_observability_arguments",
                f"工具 {name} 参数格式不合法。",
                hint=f"{field_path}: {err.message}"[:240],
            ) from None
        with self._lock:
            try:
                return getattr(self, name)(params)
            except AuthorizationUnavailable as error:
                # 仅在本轮阻止同一工具重复访问失败的鉴权服务，不跨用户或跨会话缓存。
                if name == "execute_tool":
                    self._unavailable_tools[params["tool_name"].strip()] = error.get_codes()
                raise


def _read_alert_graph(*, alert_id, bk_biz_id, start_time, end_time, authorize_graph=None):
    """不接收客户端查询配置。由告警服务从原策略重建，去掉对照曲线和无关的 Trace。"""
    from core.drf_resource import resource

    if authorize_graph is not None:
        from fta_web.alert_v2.resources import AlertGraphQueryResource

        reader = AlertGraphQueryResource(context={"authorize_graph": authorize_graph})
    else:
        reader = resource.alert_v2.alert_graph_query
    result = reader.request(
        id=alert_id, bk_biz_id=bk_biz_id, start_time=start_time, end_time=end_time, expression="a", include_trace=False
    )
    if not isinstance(result, dict) or not isinstance(result.get("series"), list):
        raise InlineObservabilityError("invalid_alert_graph", "未取得有效告警原图。")
    return {
        "series": [row for row in result["series"] if row.get("time_offset", "current") == "current"],
        "is_partial": result.get("is_partial", False),
        "truncated": result.get("truncated", False),
    }


def dispatch_tool(tool_name: str, tool_args: dict[str, Any]):
    """Lazy wrapper around kernel_api.unified_mcp.dispatcher.dispatch_tool (avoids worker-only imports at module load)."""
    from kernel_api.unified_mcp.dispatcher import dispatch_tool as _dispatch

    return _dispatch(tool_name, tool_args)


def _format_inline_error(error: Exception, tool_name: str) -> dict[str, Any]:
    if isinstance(error, InlinePermissionDenied):
        payload: dict[str, Any] = {
            "error": "permission_denied",
            "isError": True,
            "tool_name": error.tool_name or tool_name,
            "action_id": error.action_id,
            "action_name": error.action_name,
            "message": str(error),
            "hint": "当前用户权限不足。请将所需权限和申请链接告知用户，不要改用其他业务或重复尝试。",
        }
        if error.apply_url:
            payload["apply_url"] = error.apply_url
        return payload
    if isinstance(error, PermissionDenied):
        return {
            "error": "permission_denied",
            "isError": True,
            "tool_name": tool_name,
            "message": str(error.detail) if hasattr(error, "detail") else str(error),
            "hint": "当前用户无权访问目标业务或资源。请告知用户并停止读取该对象，不要重试。",
        }
    if isinstance(error, AuthorizationUnavailable):
        if error.get_codes() == "bkbase_metadata_unavailable":
            return {
                "error": "bkbase_metadata_unavailable",
                "isError": True,
                "tool_name": tool_name,
                "message": "无法从 BkBase 核实结果表归属，未执行 SQL。请核对表来源，本轮不要重试 SQL。监控时序请按告警图查询。",
            }
        return {
            "error": "authorization_unavailable",
            "isError": True,
            "tool_name": tool_name,
            "message": "权限服务暂时不可用，已按安全策略拒绝访问。本轮请停止重试该工具，说明缺少的证据。",
        }
    if isinstance(error, InlineObservabilityError):
        payload = {
            "error": error.code,
            "isError": True,
            "tool_name": tool_name,
            "message": error.message,
        }
        if error.hint:
            payload["mcp_error_hint"] = error.hint
        if error.expected_input is not None:
            payload["expected_input"] = error.expected_input
        return payload
    if isinstance(error, ValidationError):
        if isinstance(error.detail, dict) and error.detail.get("reason") == "result_too_large":
            if tool_name == "get_trace_detail":
                return {
                    "error": "result_too_large",
                    "isError": True,
                    "tool_name": tool_name,
                    "message": "未取得整条 Trace。按 trace_id 用 search_spans 查询样本，不能据此推断整条链的状态或根因。",
                }
            return {
                "error": "result_too_large",
                "isError": True,
                "tool_name": tool_name,
                "message": "上游结果超过返回上限，未收到数据。优先按对象或字段过滤，不要原样重试。"
                "若只能查询更短的时段，必须列明实际窗口，不能推断原时段的整体结果。",
            }
        return {
            "error": "validation_error",
            "isError": True,
            "tool_name": tool_name,
            "message": str(error.detail) if hasattr(error, "detail") else str(error),
            "hint": "请检查参数是否符合工具 Schema 要求后修正重试一次。",
        }
    # 日志平台已明确返回聚类未开放或配置不存在。不要回显原异常中的请求详情。
    if tool_name == "search_log_clustering_pattern":
        response = getattr(error, "data", None)
        if isinstance(response, dict) and str(response.get("code")) in {"36102001", "36102005"}:
            return {
                "error": "log_clustering_unavailable",
                "isError": True,
                "tool_name": tool_name,
                "message": "该索引的聚类未开放或未配置。不要重试聚类，按原条件查询日志并标明仅按样本归纳。",
            }
    logger.warning(
        "Inline observability tool [%s] failed (%s)",
        tool_name,
        type(error).__name__,
    )
    return {
        "error": "tool_execution_failed",
        "isError": True,
        "tool_name": tool_name,
        "message": f"监控查询工具执行失败（{type(error).__name__}），请缩小范围或基于已有信息回答。",
    }


def _project_log_columns(result, tool_args):
    """在完整证据登记后再裁剪模型上下文，避免内部索引列占满样本预算。"""
    columns = tool_args.get("keep_columns")
    data = result.get("data")
    if not isinstance(columns, list) or not columns or not isinstance(data, dict):
        return result
    rows = data.get("list")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return result
    projected = [{key: val for key, val in row.items() if key in columns} or row for row in rows]
    return {**result, "data": {**data, "list": projected}}


def build_inline_observability_tools(
    *,
    bk_biz_id: Any,
    evidence_store=None,
    request: Any = None,
    time_anchor: datetime | None = None,
    followup_context: dict | None = None,
    direct_alert_id: str = "",
    captured_user: CapturedUserContext | None = None,
    deadline: float | None = None,
    alert_reader=None,
) -> list[Any]:
    """Build the 5 in-process Unified MCP read-only HermesTool instances for the current user & biz."""
    from hermes_core import HermesTool
    from opentelemetry import trace

    from ai_agent.services.hermes_executor import _tool_timeout_seconds, run_sync_with_timeout
    from ai_agent.services.tool_presentation import bound_tool_result_for_model

    user_ctx = captured_user or capture_user_context(request=request)
    if user_ctx is None:
        logger.warning("build_inline_observability_tools: unauthenticated request; skipping inline tools")
        return []
    try:
        session = InlineObservabilitySession(
            user_ctx=user_ctx,
            bk_biz_id=bk_biz_id,
            time_anchor=time_anchor,
            followup_context=followup_context,
            direct_alert_id=direct_alert_id,
            alert_reader=alert_reader,
        )
    except InlineObservabilityError as error:
        logger.info("build_inline_observability_tools: invalid bk_biz_id (%s); skipping inline tools", error.code)
        return []

    tools: list[Any] = []

    for tool_name, spec in INLINE_OBSERVABILITY_TOOL_SPECS.items():

        def _make_handler(name: str):
            def _handler(**arguments):
                timeout_sec = _tool_timeout_seconds()
                # 首答补查共用一个截止时间，不能给每次读取重新分配完整预算。
                if deadline is not None:
                    timeout_sec = min(timeout_sec, deadline - time.monotonic())
                    if timeout_sec <= 0:
                        return {"isError": True, "error": "timeout", "tool_name": name}

                def _invoke():
                    try:
                        return session.call(name, arguments)
                    except Exception as error:  # pylint: disable=broad-except
                        target = arguments.get("tool_name") if name == "execute_tool" else None
                        return _format_inline_error(error, target if isinstance(target, str) and target else name)

                tracer = trace.get_tracer("bkmonitor.ai_whale")
                with tracer.start_as_current_span(
                    "ai_whale.observability.invoke",
                    attributes={"bk.observability.operation": name},
                    record_exception=False,
                    set_status_on_exception=False,
                ) as span:
                    timed_out, res = run_sync_with_timeout(_invoke, timeout=timeout_sec)
                    if timed_out:
                        logger.warning("Inline observability tool timeout: %s (>%ss)", name, timeout_sec)
                        res = {
                            "error": "timeout",
                            "isError": True,
                            "tool_name": name,
                            "message": f"工具 {name} 执行超时（>{timeout_sec:g}s），请缩小查询范围或基于已有信息回答。",
                        }
                    is_error = res.get("isError") is True or res.get("error") not in (None, False, "")
                    if is_error:
                        span.set_attribute("error.type", res.get("error") or "tool_execution_failed")
                        span.set_status(trace.StatusCode.ERROR)
                    else:
                        span.set_attribute("bk.observability.outcome", res.get("status", "success"))
                        if tool := (res.get("host_query") or {}).get("tool_name"):
                            span.set_attribute("bk.observability.query", tool)

                resource_scope = res.pop("_resource_scope", None)
                ref_id = ""
                underlying_name = str(arguments.get("tool_name") or name).strip()
                if (
                    evidence_store is not None
                    and name == "execute_tool"
                    and underlying_name == "get_alert_info"
                    and (is_error or not _complete_alert_result(res))
                ):
                    # 不保留失败内容，也不让先前的成功详情替代最近一次被拒、超时或不完整的读取。
                    evidence_store.record(underlying_name, None, is_error=True)
                elif evidence_store is not None and not is_error and name == "execute_tool":
                    # Record full data payload so publish_*_card(result_ref=...) can project without truncation.
                    evidence_payload = res.get("data") if isinstance(res, dict) and "data" in res else res
                    if (
                        underlying_name == "search_event_log"
                        and isinstance(evidence_payload, dict)
                        and res.get("host_filter")
                    ):
                        evidence_payload = {**evidence_payload, "total": None, "host_filtered": True}
                    ref_id = evidence_store.record(
                        underlying_name,
                        evidence_payload,
                        arguments=arguments.get("tool_args")
                        if isinstance(arguments.get("tool_args"), dict)
                        else arguments,
                        time_window=(res.get("host_query") or {}).get("time_window"),
                        resource_scope=resource_scope,
                        is_error=False,
                    )
                    # 直接查询只消费本轮证据，跳过给模型用的深拷贝、序列化和长序列摘要。
                    if direct_alert_id and ref_id:
                        return {
                            "result_ref": ref_id,
                            "status": res.get("status"),
                            "host_truncation": res.get("host_truncation"),
                        }
                    if ref_id and underlying_name == "search_logs":
                        res = _project_log_columns(res, arguments.get("tool_args") or {})
                # 保留本轮原始证据；只给模型发送展示字段，避免重复的原始事件和查询配置挤占预算。
                if not is_error and res.get("tool_name") == "search_event_log":
                    data = res.get("data")
                    if isinstance(data, dict) and isinstance(data.get("list"), list):
                        res = {**res, "data": _event_samples(data, host_filtered=bool(res.get("host_filter")))}
                bounded = (
                    bound_tool_result_for_model(res)
                    if is_error
                    else bound_tool_result_for_model(res, result_ref=ref_id)
                )
                return bounded

            return _handler

        tools.append(
            HermesTool(
                name=tool_name,
                description=spec["description"],
                parameters=spec["parameters"],
                handler=_make_handler(tool_name),
            )
        )
    return tools

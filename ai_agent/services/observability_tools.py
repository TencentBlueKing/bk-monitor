"""In-process read-only observability tools backed by Unified MCP with strict user IAM."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
import re
import threading
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import close_old_connections
from django.http import HttpRequest
from jsonschema import Draft7Validator, Draft202012Validator, ValidationError as JsonSchemaValidationError
from rest_framework.exceptions import PermissionDenied, ValidationError

from bkmonitor.utils.local import local
from bkmonitor.utils.request import get_request, get_request_tenant_id, set_request
from constants.common import DEFAULT_TENANT_ID
from kernel_api.unified_mcp.permissions import (
    INTERNAL_FIELDS,
    AuthorizationUnavailable,
    _apm_application_resource,
    _apply_guide,
    _business_resource,
    _dashboard_resource,
    _iam_allowed,
    _log_iam,
    _log_resource,
    _monitor_permission,
    _validate_native_target,
    _visible_log_index_set,
    log_mcp_event,
    normalize_biz_id_arg,
)
from kernel_api.unified_mcp.registry import NATIVE_PERMISSIONS, ToolDefinition, get_tool_registry

logger = logging.getLogger("ai_whale")

READ_CAPABILITIES = frozenset({"discovery", "query", "analysis", "detail", "relation"})
READ_CATEGORIES = (
    "metrics",
    "log",
    "alert",
    "event",
    "apm",
    "dashboard",
    "relation",
    "alert_handling",
    "metadata",
)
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
        lists = [(key, value) for key, value in data.items() if isinstance(value, list) and value]
        if lists:
            key = max(lists, key=lambda item: _json_size(item[1]))[0]
            return data[key], lambda rows: {**result, "data": {**data, key: rows}}
    return None, None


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
                "page_size": {"type": "integer", "minimum": 1, "maximum": 10, "default": 10},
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
                        )
                    }
                ),
            }
        ),
    },
    "execute_tool": {
        "description": (
            "[只读执行] 按契约在进程内以当前登录用户身份执行监控只读查询工具；先满足 prerequisites。"
            "首次使用某工具应先调 lookup_tool_schema 再生成参数，不要在同一批并行调用读取契约与执行；"
            "参数不符时按返回的 mcp_error_hint 与 expected_input 一次修正。"
            "tool_args 只传业务参数，bk_biz_id 由宿主强制绑定当前业务。"
            "含 start_time/end_time 的工具必须传顶层 time_range，并从 tool_args 省略这两个字段，"
            '例如最近 15 分钟传 time_range={"lookback":15,"unit":"minutes"}，由宿主生成准确时间戳。'
            "目录型结果较大时可传 row_keyword 在宿主侧过滤匹配行；时间跨度最多 24 小时，分页最多 100 条。"
            "成功返回的 result_ref 可直接传给 publish_*_card 发布结构化卡片。"
        ),
        "parameters": _schema(
            {
                "tool_name": {"type": "string", "maxLength": 128},
                "tool_args": {"type": "object"},
                "time_range": TIME_RANGE_SCHEMA,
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


def _parse_strict_biz_id(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        raise InlineObservabilityError("invalid_bk_biz_id", "当前会话缺少有效的整数业务 ID")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and _STRICT_INT_RE.fullmatch(value.strip()):
        return int(value.strip())
    raise InlineObservabilityError("invalid_bk_biz_id", "当前会话缺少有效的整数业务 ID")


def capture_user_context(*, request: Any = None) -> CapturedUserContext | None:
    """Capture the authenticated Django request user strictly (no admin fallback)."""
    req = request if request is not None else get_request(peaceful=True)
    if req is None:
        return None
    user = getattr(req, "user", None)
    if not getattr(user, "is_authenticated", False):
        return None
    username = getattr(user, "username", None)
    if not isinstance(username, str) or not username.strip():
        return None
    tenant_id = getattr(user, "tenant_id", None)
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        if getattr(settings, "ENABLE_MULTI_TENANT_MODE", False):
            return None
        tenant_id = get_request_tenant_id(peaceful=True) or DEFAULT_TENANT_ID
    return CapturedUserContext(user=user, username=username.strip(), tenant_id=str(tenant_id).strip())


def _build_scoped_request(
    user_ctx: CapturedUserContext,
    bk_biz_id: int,
    *,
    tool_name: str | None = None,
    permission_source: str = "none",
    permission_action: str = "",
) -> HttpRequest:
    """Create an isolated in-process Django HttpRequest bound to the authenticated user & biz."""
    req = HttpRequest()
    req.method = "POST"
    req.content_type = "application/json"
    req.path = "/ai_whale/inline_observability/"
    req.META["CONTENT_TYPE"] = "application/json"
    req.META["HTTP_X_BK_TENANT_ID"] = user_ctx.tenant_id
    req.user = user_ctx.user
    req.biz_id = bk_biz_id
    req.skip_check = False
    req.mcp_permission_source = permission_source
    req.mcp_permission_action = permission_action
    if tool_name:
        req.native_mcp_tool = tool_name
    return req


@contextmanager
def _inprocess_request_scope(
    user_ctx: CapturedUserContext,
    bk_biz_id: int,
    *,
    tool_name: str | None = None,
    permission_source: str = "none",
    permission_action: str = "",
):
    """Bind isolated thread-local request/user/tenant for an in-process tool call and always clean up."""
    prev_request = getattr(local, "current_request", _LOCAL_SENTINEL)
    prev_username = getattr(local, "username", _LOCAL_SENTINEL)
    prev_tenant = getattr(local, "bk_tenant_id", _LOCAL_SENTINEL)

    scoped_request = _build_scoped_request(
        user_ctx,
        bk_biz_id,
        tool_name=tool_name,
        permission_source=permission_source,
        permission_action=permission_action,
    )
    set_request(scoped_request)
    try:
        yield scoped_request
    finally:
        for attr, prev in (
            ("current_request", prev_request),
            ("username", prev_username),
            ("bk_tenant_id", prev_tenant),
        ):
            if prev is _LOCAL_SENTINEL:
                if hasattr(local, attr):
                    delattr(local, attr)
            else:
                setattr(local, attr, prev)
        try:
            close_old_connections()
        except Exception:
            pass


def _resolve_inline_native_spec(tool: ToolDefinition, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Resolve the tool's SaaS native IAM spec from NATIVE_PERMISSIONS regardless of APIGW rollout flags."""
    raw_spec = tool.native_permission or NATIVE_PERMISSIONS.get(tool.name)
    if not raw_spec:
        return None
    context = context or {}
    conditional = raw_spec.get("conditional")
    selected = raw_spec
    if conditional:
        arg = conditional.get("arg")
        all_args = conditional.get("all_args")
        if (arg and context.get(arg) == conditional.get("equals")) or (
            all_args and all(context.get(name) not in (None, "") for name in all_args)
        ):
            selected = conditional["permission"]
    return {key: value for key, value in selected.items() if key != "conditional"}


def _log_iam_available() -> bool:
    profile = getattr(settings, "MCP_LOG_IAM_PROFILE", {})
    return isinstance(profile, dict) and profile.get("mode") == "v3-current" and bool(profile.get("gateway_url"))


def _validate_tenant_and_space(user_ctx: CapturedUserContext, bk_biz_id: int) -> None:
    from bkm_space.utils import bk_biz_id_to_space_uid
    from bkmonitor.utils.tenant import is_biz_in_tenant

    if not is_biz_in_tenant(bk_biz_id, user_ctx.tenant_id):
        raise InlinePermissionDenied("当前业务不属于已登录用户的租户空间。")
    if not bk_biz_id_to_space_uid(bk_biz_id):
        raise InlinePermissionDenied("当前业务未解析到有效的查询空间。")


def _action_display_name(action_id: str) -> str:
    if not action_id:
        return ""
    try:
        from bkmonitor.iam.action import get_action_by_id

        return str(get_action_by_id(action_id).name)
    except Exception:
        return action_id


def check_inprocess_tool_permission(
    tool: ToolDefinition,
    user_ctx: CapturedUserContext,
    bk_biz_id: int,
    *,
    context: dict[str, Any] | None = None,
    include_apply_guide: bool = False,
    scoped_request: HttpRequest | None = None,
) -> dict[str, Any]:
    """Strict user-level IAM authorization for in-process SaaS tool execution (skip_check=False).

    Authorization order:
    1. Fail-closed tenant & business space boundary verification.
    2. Target resource ownership verification (alert/strategy/table/index_set/apm_app/dashboard).
    3. SaaS native IAM permission check (preferred for logged-in SaaS users).
    4. Only on explicit False from native check, fallback to legacy MCP action(s).
    IAM errors or resource ownership violations ALWAYS fail closed.
    """
    from iam import Action, Request, Subject

    context = context or {}
    _validate_tenant_and_space(user_ctx, bk_biz_id)

    if tool.permission_exempt:
        return {
            "tool_name": tool.name,
            "category": tool.category,
            "state": "exempt",
            "authorized": True,
            "authorization_source": "exempt",
            "matched_action_id": "",
            "resource": {"bk_biz_id": str(bk_biz_id)},
        }

    spec = _resolve_inline_native_spec(tool, context)
    monitor = _monitor_permission(user_ctx.user)
    business_resource = _business_resource(bk_biz_id)

    result: dict[str, Any] = {
        "tool_name": tool.name,
        "category": tool.category,
        "state": "missing",
        "authorized": False,
        "authorization_source": "none",
        "matched_action_id": "",
        "resource": {"bk_biz_id": str(bk_biz_id)},
    }

    if spec:
        resource_arg = spec.get("resource_arg")
        if spec["resource_type"] in {"indices", "apm_application", "grafana_dashboard"} and context.get(
            resource_arg
        ) in (None, ""):
            return {**result, "state": "requires_resource", "authorized": False}

        native_resource = None
        native_query = None
        native_client = None
        log_item = None

        if spec["system_id"] == "bk_monitorv3":
            if spec["resource_type"] == "space":
                _validate_native_target(tool, spec, bk_biz_id, context)
                native_resource = business_resource
            elif spec["resource_type"] == "apm_application":
                native_resource = _apm_application_resource(bk_biz_id, context)
            elif spec["resource_type"] == "grafana_dashboard":
                native_resource = _dashboard_resource(bk_biz_id, context)
            else:
                raise ImproperlyConfigured(f"Unsupported monitor IAM resource type: {spec['resource_type']}")
            native_query = monitor.make_request(spec["action_id"], [native_resource])
            native_client = monitor.iam_client
        elif spec["system_id"] == "bk_log_search":
            log_item = _visible_log_index_set(spec, user_ctx.user, bk_biz_id, context)
            if log_item is not None:
                result["resource"]["index_set_id"] = str(log_item.get("index_set_id"))
            if _log_iam_available():
                native_resource = _log_resource(spec, bk_biz_id, log_item)
                native_query = Request(
                    spec["system_id"],
                    Subject("user", user_ctx.username),
                    Action(spec["action_id"]),
                    [native_resource],
                    None,
                )
                native_client = _log_iam(user_ctx.user)
        else:
            raise ImproperlyConfigured(f"Unsupported native IAM system: {spec['system_id']}")

        # 1) Check SaaS native IAM permission first (strict boolean, fail-closed on IAM errors).
        if native_client is not None and native_query is not None:
            native_allowed = _iam_allowed(native_client, native_query)
            if native_allowed:
                log_mcp_event(
                    "permission_check",
                    scoped_request,
                    channel="ai_whale_inline",
                    tool=tool.name,
                    phase="final",
                    decision="allowed",
                    source="native",
                    bk_biz_id=str(bk_biz_id),
                    system_id=spec["system_id"],
                    action_id=spec["action_id"],
                )
                return {
                    **result,
                    "state": "granted",
                    "authorized": True,
                    "authorization_source": "native",
                    "matched_action_id": spec["action_id"],
                }

        # 2) Explicit denial (or unconfigured log IAM profile): fallback to legacy MCP actions.
        if tool.legacy_action_ids:
            legacy_allowed = all(
                _iam_allowed(monitor.iam_client, monitor.make_request(action_id, [business_resource]))
                for action_id in tool.legacy_action_ids
            )
            if legacy_allowed:
                log_mcp_event(
                    "permission_check",
                    scoped_request,
                    channel="ai_whale_inline",
                    tool=tool.name,
                    phase="final",
                    decision="allowed",
                    source="legacy",
                    bk_biz_id=str(bk_biz_id),
                    system_id="bk_monitorv3",
                    action_id=tool.iam_action,
                )
                return {
                    **result,
                    "state": "granted",
                    "authorized": True,
                    "authorization_source": "legacy",
                    "matched_action_id": tool.iam_action,
                }

        # 3) Denied: attach actionable apply_url guide when requested.
        denied_action_id = spec["action_id"] if native_client is not None else tool.iam_action
        log_mcp_event(
            "permission_check",
            scoped_request,
            channel="ai_whale_inline",
            tool=tool.name,
            phase="final",
            decision="denied",
            source="none",
            bk_biz_id=str(bk_biz_id),
            system_id=spec["system_id"] if native_client is not None else "bk_monitorv3",
            action_id=denied_action_id,
        )
        result["action_id"] = denied_action_id
        result["action_name"] = _action_display_name(denied_action_id)
        if include_apply_guide:
            if native_client is not None and native_resource is not None:
                guide = _apply_guide(native_client, spec, native_resource, scoped_request)
                if guide.get("apply_url"):
                    result["apply_url"] = guide["apply_url"]
            elif tool.iam_action:
                try:
                    apply_url = monitor.get_apply_url([tool.iam_action], [business_resource])
                    if apply_url:
                        result["apply_url"] = apply_url
                except Exception:
                    pass
        return result

    # Tools without NATIVE_PERMISSIONS entry: require ALL legacy MCP actions strictly.
    if not tool.legacy_action_ids:
        return result
    denied_actions = []
    for action_id in tool.legacy_action_ids:
        query = monitor.make_request(action_id, [business_resource])
        if not _iam_allowed(monitor.iam_client, query):
            denied_actions.append(action_id)
    if not denied_actions:
        return {
            **result,
            "state": "granted",
            "authorized": True,
            "authorization_source": "legacy",
            "matched_action_id": tool.iam_action,
        }
    denied_action = denied_actions[0]
    result["action_id"] = denied_action
    result["action_name"] = _action_display_name(denied_action)
    if include_apply_guide:
        try:
            apply_url = monitor.get_apply_url(denied_actions, [business_resource])
            if apply_url:
                result["apply_url"] = apply_url
        except Exception:
            pass
    return result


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
    ):
        self.user_ctx = user_ctx
        self.biz_id_int = _parse_strict_biz_id(bk_biz_id)
        self.biz_id = str(self.biz_id_int)
        self.time_anchor = time_anchor
        self._lock = threading.RLock()

    def _now(self) -> datetime:
        return self.time_anchor or datetime.now(timezone.utc)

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
                end = self._now()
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
        page_size = min(int(args.get("page_size") or 10), 10)

        with _inprocess_request_scope(self.user_ctx, self.biz_id_int) as scoped_request:
            _validate_tenant_and_space(self.user_ctx, self.biz_id_int)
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
            # Cache space-level permission results within this single lookup_tool call to cut IAM RTTs.
            action_cache: dict[tuple[str, str], bool] = {}
            monitor = _monitor_permission(self.user_ctx.user)
            biz_res = _business_resource(self.biz_id_int)

            def _check_space_action(system_id: str, action_id: str) -> bool:
                cache_key = (system_id, action_id)
                if cache_key in action_cache:
                    return action_cache[cache_key]
                if system_id == "bk_monitorv3":
                    allowed = _iam_allowed(monitor.iam_client, monitor.make_request(action_id, [biz_res]))
                elif system_id == "bk_log_search" and _log_iam_available():
                    from iam import Action, Request, Subject

                    log_res = _log_resource({"resource_type": "space"}, self.biz_id_int, None)
                    query = Request(
                        "bk_log_search",
                        Subject("user", self.user_ctx.username),
                        Action(action_id),
                        [log_res],
                        None,
                    )
                    allowed = _iam_allowed(_log_iam(self.user_ctx.user), query)
                else:
                    allowed = False
                action_cache[cache_key] = allowed
                return allowed

            for tool in candidates:
                if tool.permission_exempt:
                    state = "exempt"
                else:
                    spec = _resolve_inline_native_spec(tool)
                    if spec and spec["resource_type"] in {"indices", "apm_application", "grafana_dashboard"}:
                        # Resource-instance tools require instance ID from prerequisites; keep visible as requires_resource.
                        state = "requires_resource"
                    elif spec and _check_space_action(spec["system_id"], spec["action_id"]):
                        state = "granted"
                    elif tool.legacy_action_ids and all(
                        _check_space_action("bk_monitorv3", aid) for aid in tool.legacy_action_ids
                    ):
                        state = "granted"
                    else:
                        state = "missing"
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
        with _inprocess_request_scope(self.user_ctx, self.biz_id_int):
            _validate_tenant_and_space(self.user_ctx, self.biz_id_int)
            tool = self._get_readonly_tool(tool_name)
            contract = tool.schema_payload(registry.catalog_version)
            properties = (contract.get("input_schema") or {}).get("properties", {})
            if {"start_time", "end_time"}.issubset(properties):
                host_time_input = {
                    "required": True,
                    "parameter": "execute_tool.time_range",
                    "relative_example": {"lookback": 15, "unit": "minutes"},
                    "omit_tool_args": ["start_time", "end_time"],
                    "instruction": "宿主生成真实时间戳；绝对窗口使用带时区偏移的 ISO 8601 start/end。format 依据本契约选择。",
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

        with _inprocess_request_scope(self.user_ctx, self.biz_id_int) as scoped_request:
            _validate_tenant_and_space(self.user_ctx, self.biz_id_int)
            if tool_name:
                tools = [self._get_readonly_tool(tool_name)]
            else:
                tools = [t for t in registry.list(category=category) if is_readonly_observability_tool(t)][:20]

            scopes = []
            missing = []
            for tool in tools:
                state = check_inprocess_tool_permission(
                    tool,
                    self.user_ctx,
                    self.biz_id_int,
                    context=resource_context,
                    include_apply_guide=True,
                    scoped_request=scoped_request,
                )
                scopes.append(state)
                if state["state"] == "missing":
                    missing.append(
                        {
                            "tool_name": tool.name,
                            "category": tool.category,
                            "action_id": state.get("action_id", ""),
                            "action_name": state.get("action_name", ""),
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

    def _apply_row_keyword_and_cap(self, result: dict[str, Any], row_keyword: str | None) -> dict[str, Any]:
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
        if _json_size(result) <= MAX_RESPONSE_BYTES:
            return result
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

    def execute_tool(self, args: dict[str, Any]) -> dict[str, Any]:
        tool_name = str(args.get("tool_name") or "").strip()
        raw_tool_args = args.get("tool_args")
        if not isinstance(raw_tool_args, dict):
            raise InlineObservabilityError("invalid_tool_args", "tool_args 必须是 JSON 对象。")

        registry = get_tool_registry()
        tool = self._get_readonly_tool(tool_name)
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
        biz_type = (properties.get("bk_biz_id") or {}).get("type")
        if biz_type == "integer":
            values["bk_biz_id"] = self.biz_id_int
        else:
            values["bk_biz_id"] = self.biz_id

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

        # Host-managed time_range generation
        time_window = None
        if "start_time" in properties and "end_time" in properties:
            if "start_time" in values or "end_time" in values:
                raise InlineObservabilityError(
                    "use_time_range_instead_of_manual_timestamps",
                    "请勿在 tool_args 中手算 start_time/end_time，请改为传顶层 time_range 参数。",
                )
            contract = tool.schema_payload(registry.catalog_version)
            generated, time_window = self._time_values(
                args.get("time_range"),
                properties,
                contract.get("limits") or {},
            )
            values.update(generated)
        elif args.get("time_range"):
            raise InlineObservabilityError(
                "tool_does_not_accept_time_range",
                f"工具 {tool_name} 不接收时间窗口参数，请去掉 time_range 后重试。",
            )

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

        # Strict user-level IAM authorization + isolated request execution
        with _inprocess_request_scope(self.user_ctx, self.biz_id_int) as scoped_request:
            state = check_inprocess_tool_permission(
                tool,
                self.user_ctx,
                self.biz_id_int,
                context=values,
                include_apply_guide=True,
                scoped_request=scoped_request,
            )
            if state["state"] != "granted":
                action_id = state.get("action_id") or tool.iam_action
                action_name = state.get("action_name") or _action_display_name(action_id)
                raise InlinePermissionDenied(
                    f"当前用户缺少执行 {tool_name} 所需的权限（{action_name or action_id}）。",
                    tool_name=tool_name,
                    action_id=action_id,
                    action_name=action_name,
                    apply_url=state.get("apply_url", ""),
                )

            scoped_request.mcp_permission_source = state["authorization_source"]
            scoped_request.mcp_permission_action = state["matched_action_id"]
            scoped_request.native_mcp_tool = tool.name
            scoped_request.skip_check = False
            scoped_request.biz_id = self.biz_id_int
            try:
                data = dispatch_tool(tool_name, dict(values))
            finally:
                scoped_request.native_mcp_tool = None

        raw_result: dict[str, Any] = {
            "status": "success",
            "tool_name": tool_name,
            "data": data,
            "meta": {"truncated": False},
        }
        bounded = self._apply_row_keyword_and_cap(raw_result, args.get("row_keyword"))

        facts: dict[str, Any] = {}
        final_data = bounded.get("data")
        if tool_name == "search_logs" and isinstance(final_data, dict) and isinstance(final_data.get("list"), list):
            rows = final_data["list"]
            facts = {
                "returned_rows": len(rows),
                "reported_total": final_data.get("total"),
                "independent_event_count": "unknown",
                "interpretation_limit": (
                    "total 是上游命中数，去重口径未验证；相同时间戳和正文只是相同样本，"
                    "不能据此推断真实独立事件数或断言业务无异常。"
                ),
            }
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
            return getattr(self, name)(params)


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
        return {
            "error": "authorization_unavailable",
            "isError": True,
            "tool_name": tool_name,
            "message": "权限服务暂时不可用，已按安全策略拒绝访问，请稍后重试。",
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
        return {
            "error": "validation_error",
            "isError": True,
            "tool_name": tool_name,
            "message": str(error.detail) if hasattr(error, "detail") else str(error),
            "hint": "请检查参数是否符合工具 Schema 要求后修正重试一次。",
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


def build_inline_observability_tools(
    *,
    bk_biz_id: Any,
    evidence_store=None,
    request: Any = None,
    time_anchor: datetime | None = None,
) -> list[Any]:
    """Build the 5 in-process Unified MCP read-only HermesTool instances for the current user & biz."""
    from hermes_core import HermesTool

    from ai_agent.services.hermes_executor import _dedup_cache_key, _tool_timeout_seconds, run_sync_with_timeout
    from ai_agent.services.tool_presentation import bound_tool_result_for_model

    user_ctx = capture_user_context(request=request)
    if user_ctx is None:
        logger.warning("build_inline_observability_tools: unauthenticated request; skipping inline tools")
        return []
    try:
        session = InlineObservabilitySession(user_ctx=user_ctx, bk_biz_id=bk_biz_id, time_anchor=time_anchor)
    except InlineObservabilityError as error:
        logger.info("build_inline_observability_tools: invalid bk_biz_id (%s); skipping inline tools", error.code)
        return []

    dedup_cache: dict[str, Any] = {}
    dedup_lock = threading.Lock()
    tools: list[Any] = []

    for tool_name, spec in INLINE_OBSERVABILITY_TOOL_SPECS.items():

        def _make_handler(name: str):
            def _handler(**arguments):
                cache_key = _dedup_cache_key(name, arguments) if name != "lookup_permissions" else ""
                if cache_key:
                    with dedup_lock:
                        if cache_key in dedup_cache:
                            return dedup_cache[cache_key]

                timeout_sec = _tool_timeout_seconds()

                def _invoke():
                    try:
                        return session.call(name, arguments)
                    except Exception as error:  # pylint: disable=broad-except
                        return _format_inline_error(error, name)

                timed_out, res = run_sync_with_timeout(_invoke, timeout=timeout_sec)
                if timed_out:
                    logger.warning("Inline observability tool timeout: %s (>%ss)", name, timeout_sec)
                    return {
                        "error": "timeout",
                        "isError": True,
                        "tool_name": name,
                        "message": f"工具 {name} 执行超时（>{timeout_sec:g}s），请缩小查询范围或基于已有信息回答。",
                    }

                is_error = isinstance(res, dict) and (
                    res.get("isError") is True or res.get("error") not in (None, False, "")
                )
                ref_id = ""
                if evidence_store is not None and not is_error and name == "execute_tool":
                    underlying_name = str(arguments.get("tool_name") or name)
                    # Record full data payload so publish_*_card(result_ref=...) can project without truncation.
                    evidence_payload = res.get("data") if isinstance(res, dict) and "data" in res else res
                    ref_id = evidence_store.record(
                        underlying_name,
                        evidence_payload,
                        arguments=arguments.get("tool_args")
                        if isinstance(arguments.get("tool_args"), dict)
                        else arguments,
                        is_error=False,
                    )
                bounded = (
                    bound_tool_result_for_model(res)
                    if is_error
                    else bound_tool_result_for_model(res, result_ref=ref_id)
                )
                if cache_key and not is_error:
                    with dedup_lock:
                        dedup_cache[cache_key] = bounded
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

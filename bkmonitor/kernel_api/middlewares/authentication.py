"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import functools
import json
import logging
import random
import secrets
import time

import jwt
from blueapps.account.models import User
from django.conf import settings
from django.contrib import auth
from django.contrib.auth.backends import ModelBackend
from django.core.cache import caches
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden, JsonResponse
from django.utils.deprecation import MiddlewareMixin
from rest_framework.authentication import SessionAuthentication

from bkmonitor.models import ApiAuthToken, AuthType
from bkmonitor.utils.user import get_admin_username, get_backend_username
from constants.common import DEFAULT_TENANT_ID
from core.drf_resource import api
from core.errors.api import BKAPIError
from core.prometheus import metrics
from kernel_api.unified_mcp.permissions import log_mcp_event, log_mcp_tool_event, log_mcp_usage_event

logger = logging.getLogger(__name__)

APP_CODE_TOKENS: dict[str, dict[str, list[str]]] = {}
APP_CODE_UPDATE_TIME: dict[str, float] = {}
APP_CODE_TOKEN_CACHE_TIME = 300 + random.randint(0, 100)
MCP_USAGE_SCHEMA_VERSION = 1

OPENCLAW_RECOVERING_MCP_TOOLS = {
    "search_openclaw_spans",
    "get_openclaw_trace_detail",
    "search_openclaw_logs",
}


def is_match_api_token(request, bk_tenant_id: str, app_code: str) -> bool:
    """
    校验API鉴权
    """
    # 如果没有biz_id，直接放行
    if not getattr(request, "biz_id") and not app_code == settings.AIDEV_AGENT_MCP_REQUEST_AGENT_CODE:
        return True

    global APP_CODE_TOKENS
    global APP_CODE_UPDATE_TIME

    tenant_update_time = APP_CODE_UPDATE_TIME.get(bk_tenant_id)

    # 按租户更新缓存，避免一个租户的应用授权被其他租户复用。
    if (
        bk_tenant_id not in APP_CODE_TOKENS
        or tenant_update_time is None
        or time.time() - tenant_update_time > APP_CODE_TOKEN_CACHE_TIME
    ):
        result = {}
        records = ApiAuthToken.objects.filter(type=AuthType.API, bk_tenant_id=bk_tenant_id)
        for record in records:
            params = record.params if isinstance(record.params, dict) else {}
            record_app_code = params.get("app_code")
            if not isinstance(record_app_code, str) or not record_app_code:
                continue
            result[record_app_code] = record.namespaces
        APP_CODE_UPDATE_TIME[bk_tenant_id] = time.time()
        APP_CODE_TOKENS[bk_tenant_id] = result

    tenant_tokens = APP_CODE_TOKENS[bk_tenant_id]

    # 如果app_code没有对应的token，直接放行
    if app_code not in tenant_tokens:
        return True

    namespaces = tenant_tokens[app_code]

    # 校验命名空间
    if "biz#all" in namespaces or f"biz#{request.biz_id}" in namespaces:
        return True

    return False


class BkJWTClient:
    """
    jwt鉴权客户端
    """

    JWT_KEY_NAME = "HTTP_X_BKAPI_JWT"
    ALGORITHM = "RS512"

    class AttrDict(dict):
        def __getattr__(self, item):
            return self[item]

    def __init__(self, request: HttpRequest, public_keys: dict[str, str]):
        self.request = request
        self.public_keys = public_keys

        self.is_valid = False
        self.app = None
        self.user = None

    def validate(self) -> tuple[bool, str]:
        # jwt内容
        raw_content = self.request.META.get(self.JWT_KEY_NAME, "")
        if not raw_content:
            return False, "request headers jwt content is empty"

        # jwt headers解析
        try:
            headers: dict[str, str] = jwt.get_unverified_header(raw_content)
        except Exception as e:  # pylint: disable=broad-except
            return False, f"jwt content parse header error: {e}"

        # 根据app_code获取公钥
        public_key = self.public_keys.get(headers.get("kid", ""))
        if not public_key:
            return False, f"public key of {headers.get('kid')} not found"

        # jwt内容解析
        try:
            result = jwt.decode(raw_content, public_key, algorithms=[self.ALGORITHM])
        except Exception as e:  # pylint: disable=broad-except
            return False, f"jwt content decode error: {e}"

        self.is_valid = True
        self.app = self.AttrDict(result.get("app", {}))

        # 版本兼容
        if self.app.get("bk_app_code"):
            self.app["app_code"] = self.app["bk_app_code"]

        # # 验证app是否经过验证
        # if self.app.get("verified") is not True:
        #     return False, "app_code not verified"

        self.user = self.AttrDict(result.get("user", {}))

        return True, ""


class KernelSessionAuthentication(SessionAuthentication):
    def enforce_csrf(self, request):
        request.csrf_processing_done = True


class AppWhiteListModelBackend(ModelBackend):
    # 经过esb 鉴权， bktoken已经丢失，因此不再对用户名进行校验。
    def authenticate(self, request=None, username=None, bk_tenant_id: str = DEFAULT_TENANT_ID, **kwargs):  # pyright: ignore[reportIncompatibleMethodOverride]
        if username is None:
            return None

        try:
            user, _ = User.objects.get_or_create(
                username=username, defaults={"nickname": username, "tenant_id": bk_tenant_id}
            )

            # 如果未开启多租户，默认使用system租户
            if not settings.ENABLE_MULTI_TENANT_MODE and user.tenant_id != DEFAULT_TENANT_ID:
                user.tenant_id = DEFAULT_TENANT_ID
                user.save()

            # 如果开启了多租户，且用户租户id不匹配，则尝试更新用户租户id
            # NOTE: apigw在应用态下不会校验用户名与租户ID是否对应，因此需要通过查询api确认用户属于当前租户
            # 如果确认用户属于当前租户下的虚拟管理用户或从当前租户下查询到了用户，则更新用户租户id为当前租户id
            if settings.ENABLE_MULTI_TENANT_MODE and user.tenant_id != bk_tenant_id:
                # 用批量的鉴权专用资源（保持 60s 默认超时）：这里抛异常即认证失败，
                # 不能与告警文案共用 10s 短超时，否则响应在 10~60s 之间时会改变认证结果。
                if user.username == get_admin_username(
                    bk_tenant_id
                ) or api.bk_login.batch_query_user_display_info_for_auth(
                    bk_usernames=[user.username], bk_tenant_id=bk_tenant_id
                ):
                    user.tenant_id = bk_tenant_id
                    user.save()

        except Exception as e:
            logger.error(f"Auto create & update UserModel fail, username: {username}, error: {e}")
            return None

        if self.user_can_authenticate(user):
            return user

    def user_can_authenticate(self, user):
        is_active = getattr(user, "is_active", None)
        return is_active or is_active is None


class AuthenticationMiddleware(MiddlewareMixin):
    @staticmethod
    @functools.lru_cache(maxsize=1)
    def get_apigw_public_keys() -> dict[str, str]:
        cache = caches["login_db"]

        api_names = settings.FROM_APIGW_NAME.split(",")
        if not api_names:
            return {}

        # 获取API公钥
        public_keys = {}
        for api_name in api_names:
            cache_key = f"apigw_public_key:{api_name}"
            public_key = cache.get(cache_key)
            if public_key is None:
                try:
                    public_key = api.bk_apigateway.get_public_key(api_name=api_name, bk_tenant_id=DEFAULT_TENANT_ID)[
                        "public_key"
                    ]
                except BKAPIError as e:
                    logger.error(f"获取{api_name} apigw public_key失败，%s" % e)
                    public_key = ""

            # 如果预期的公钥为空，则设置2分钟，防止频繁请求
            if public_key:
                public_keys[api_name] = public_key
                cache.set(cache_key, public_key, timeout=None)
            else:
                cache.set(cache_key, public_key, timeout=120)

        return public_keys

    @staticmethod
    def use_apigw_auth(request) -> bool:
        """
        使用apigw鉴权
        """
        # 如果请求来自apigw，并且携带了jwt，则使用apigw鉴权
        return request.META.get("HTTP_X_BKAPI_FROM") == "apigw" and request.META.get(BkJWTClient.JWT_KEY_NAME)

    @staticmethod
    def use_mcp_auth(request, app_code):
        """
        是否是MCP请求
        通过检查请求头中是否包含 HTTP_X_BKAPI_MCP_SERVER_NAME 来判断
        兼容旧的判断方式：
        1. 请求头中包含X-BK-REQUEST-SOURCE,且为对应MCP的配置头
        2. app_code为对应MCP的应用
        """
        # 新的判断方式：检查是否包含 MCP Server Name 请求头
        if request.META.get("HTTP_X_BKAPI_MCP_SERVER_NAME"):
            return True

        # 兼容旧的判断方式
        return (
            request.META.get("HTTP_X_BK_REQUEST_SOURCE") == settings.AIDEV_AGENT_MCP_REQUEST_HEADER_VALUE
            or app_code == settings.AIDEV_AGENT_MCP_REQUEST_AGENT_CODE
        )

    @staticmethod
    def use_api_token_auth(request):
        return "HTTP_AUTHORIZATION" in request.META and request.META["HTTP_AUTHORIZATION"].startswith("Bearer ")

    @staticmethod
    def extract_tool_name_from_path(path: str) -> str:
        """
        从请求路径中提取工具名称
        路径格式: /xxx/xx/xxx/tool_name/ -> 提取 tool_name
        """
        if not path:
            return ""
        # 防御 nginx rewrite 等场景下 path 携带 query string / fragment 的情况
        path = path.split("?", 1)[0].split("#", 1)[0]
        # 去除末尾的斜杠，然后按斜杠分割，取最后一个非空部分
        path = path.rstrip("/")
        parts = path.split("/")
        return parts[-1].removesuffix(".json") if parts else ""

    def process_response(self, request, response):
        """闭合 MCP Trace，并输出一条不含业务正文的运营审计日志。"""
        operation = getattr(request, "unified_mcp_operation", "")
        usage_started_at = getattr(request, "mcp_usage_started_at", None)
        if not operation and usage_started_at is None:
            return response

        status_code = getattr(response, "status_code", 0)
        response_data = getattr(response, "data", None)
        # API 异常由 exception handler 在 request 上留下服务端状态；兼容仍保留 data 的响应，
        # 但不解析已渲染正文，避免为了审计复制或记录业务响应。
        application_failed = getattr(request, "unified_mcp_response_failed", False) or (
            isinstance(response_data, dict) and response_data.get("result") is False
        )
        failed = status_code >= 400 or application_failed
        result_code = getattr(request, "unified_mcp_result_code", None)
        if result_code is None and isinstance(response_data, dict) and response_data.get("result") is False:
            result_code = response_data.get("code")

        if operation:
            started_at = getattr(request, "unified_mcp_started_at", None)
            fields = {
                "operation": operation,
                "tool": getattr(request, "unified_mcp_tool", ""),
                "decision": "failed" if failed else "succeeded",
                "status_code": status_code,
                "duration_ms": round((time.monotonic() - started_at) * 1000) if started_at is not None else None,
            }
            if type(result_code) is int:
                fields["result_code"] = result_code
            log_mcp_tool_event(
                "response_finished",
                request,
                level=logging.WARNING if failed else logging.INFO,
                **fields,
            )

        if usage_started_at is not None:
            authorization_source = getattr(request, "mcp_permission_source", "none")
            checked_action_id = (
                "" if authorization_source == "exempt" else getattr(request, "mcp_permission_action", "")
            )
            action_id = checked_action_id if authorization_source in {"native", "legacy", "identity_scoped"} else ""
            bk_biz_id = getattr(request, "biz_id", None)
            fields = {
                "usage_schema_version": MCP_USAGE_SCHEMA_VERSION,
                "request_event_id": getattr(request, "mcp_usage_event_id", ""),
                "username": getattr(
                    request,
                    "mcp_usage_username",
                    getattr(getattr(request, "user", None), "username", ""),
                ),
                "request_from": request.META.get("HTTP_X_BK_REQUEST_FROM", ""),
                "request_source": request.META.get("HTTP_X_BK_REQUEST_SOURCE", ""),
                "app_code": getattr(request, "mcp_usage_app_code", ""),
                "mcp_server_name": request.META.get("HTTP_X_BKAPI_MCP_SERVER_NAME", ""),
                "entry_point": getattr(request, "mcp_usage_entry_point", ""),
                "operation": getattr(request, "mcp_usage_operation", ""),
                "tool": getattr(request, "mcp_usage_tool", ""),
                "target_tool": getattr(request, "mcp_usage_target_tool", ""),
                "action_id": action_id,
                "checked_action_id": checked_action_id,
                "authorization_source": authorization_source,
                "bk_biz_id": str(bk_biz_id) if bk_biz_id not in (None, "") else None,
                "x_request_id": request.META.get("HTTP_X_REQUEST_ID", ""),
                "gateway_request_id": request.META.get("HTTP_X_BKAPI_REQUEST_ID", ""),
                "decision": "failed" if failed else "succeeded",
                "status_code": status_code,
                "duration_ms": round((time.monotonic() - usage_started_at) * 1000),
            }
            if type(result_code) is int:
                fields["result_code"] = result_code
            log_mcp_usage_event(
                "request_finished",
                request,
                level=logging.WARNING if failed else logging.INFO,
                **fields,
            )
        return response

    def _report_mcp_metric(self, tool_name, bk_biz_id, username, status, permission_action, mcp_server_name):
        """
        上报MCP调用指标
        @param tool_name: 工具名称
        @param bk_biz_id: 业务ID
        @param username: 用户名
        @param status: 调用状态 (accessed/permission_denied/invalid_params/error/exempt)
        @param permission_action: 权限动作ID
        @param mcp_server_name: MCP服务名称
        """
        try:
            # 标签值处理，避免空值
            labels = {
                "tool_name": tool_name or "unknown",
                "bk_biz_id": str(bk_biz_id) if bk_biz_id else "unknown",
                "username": username or "unknown",
                "status": status,
                "permission_action": permission_action or "unknown",
                "mcp_server_name": mcp_server_name or "unknown",
            }

            # 上报请求计数
            metrics.MCP_REQUESTS_TOTAL.labels(**labels).inc()

            # 立即推送指标
            metrics.report_all()
        except Exception as err:  # pylint: disable=broad-except
            log_mcp_event("metrics_report_failed", level=logging.WARNING, error_type=type(err).__name__)

    def _handle_native_mcp(self, request, tool, tool_args, unified=False):
        """复用目录工具的执行逻辑，并按 standalone／Unified 入口渲染响应。"""
        request.mcp_usage_tool = tool.name
        from rest_framework.response import Response

        from bkmonitor.utils.request import get_mcp_trace_id
        from bkmonitor.views.renderers import MonitorJSONRenderer
        from kernel_api.adapters import ApiRenderer
        from kernel_api.unified_mcp.errors import build_mcp_error
        from kernel_api.unified_mcp.permissions import _principal, execute_native_tool
        from kernel_api.unified_mcp.registry import LOG_CLUSTERING_REMARK_TOOLS

        status, status_code, error_type = "error", 503, ""
        try:
            if tool.name in LOG_CLUSTERING_REMARK_TOOLS:
                from rest_framework.exceptions import ValidationError

                if request.method != "POST" or request.GET or request.content_type != "application/json":
                    raise ValidationError("Clustering remark writes require a JSON POST without query parameters.")
                if not isinstance(tool_args, dict) or "HTTP_X_ASYNC_TASK" in request.META:
                    raise ValidationError("Clustering remark writes require synchronous object arguments.")
            if not unified and not tool.config_only:
                tool_args = tool.normalize_standalone_args(tool_args)
            if tool.native_permission:
                data = execute_native_tool(tool, tool_args, request)
                if unified:
                    data = {"status": "success", "tool_name": tool.name, "data": data, "meta": {"truncated": False}}
            else:
                # Reuse Unified's schema and complete MCP action checks when SaaS fallback is disabled.
                from kernel_api.resource.unified_mcp import ExecuteToolResource

                _principal(request, tool_args.get(tool.resource_arg))
                request.unified_mcp_permission_checked = False
                request.skip_check = False
                executor = ExecuteToolResource()
                payload = {"tool_name": tool.name, "tool_args": tool_args}
                # Unified 需校验带外层字段的完整响应，独立入口只返回内层结果。
                data = executor.request(payload) if unified else executor.perform_request(payload)["data"]
                request.mcp_permission_source = "exempt" if tool.permission_exempt else "legacy"
                request.mcp_permission_action = "" if tool.permission_exempt else tool.iam_action
            renderer = (
                MonitorJSONRenderer()
                if not unified and tool.backend_path.startswith("/api/v3/meta/")
                else ApiRenderer()
            )
            content = renderer.render(data, renderer_context={"request": request, "response": Response()})
            status, status_code = "accessed", 200
            return HttpResponse(content, content_type="application/json")
        except Exception as exc:
            # 所有失败都必须带可读原因：校验、权限、平台业务异常透传自身消息，未知异常至少返回类型和 trace_id。
            error_type = type(exc).__name__
            if not unified and tool.name == "preview_recording_rule":
                from core.errors.recording_rule import RecordingRulePreviewError
                from kernel_api.exceptions import api_exception_handler

                if isinstance(exc, RecordingRulePreviewError):
                    # 预解析业务错误按原接口约定返回 200 和结构化 errors，其余异常沿用 MCP 转换。
                    response = api_exception_handler(exc, {"request": request})
                    status_code, status = response.status_code, "invalid_params"
                    return JsonResponse(response.data, status=status_code)
            status_code, status, message, data = build_mcp_error(
                exc, get_mcp_trace_id(request), request.META.get("HTTP_X_BKAPI_REQUEST_ID", "")
            )
            return JsonResponse(
                {"result": False, "code": status_code, "message": message, "data": data},
                status=status_code,
            )
        finally:
            log_mcp_event(
                "response_finished",
                request,
                level=logging.INFO if status_code < 400 else logging.WARNING,
                tool=tool.name,
                entry_point="unified" if unified else "standalone",
                status_code=status_code,
                error_type=error_type,
                bk_biz_id=getattr(request, "biz_id", None),
                authorization_source=getattr(request, "mcp_permission_source", "none"),
                action_id=getattr(request, "mcp_permission_action", ""),
            )
            resolved_permission = tool.resolve_native_permission(tool_args if isinstance(tool_args, dict) else {}) or {}
            self._report_mcp_metric(
                tool.name,
                getattr(request, "biz_id", None),
                getattr(getattr(request, "user", None), "username", ""),
                status,
                getattr(request, "mcp_permission_action", "") or resolved_permission.get("action_id", tool.iam_action),
                request.META.get("HTTP_X_BKAPI_MCP_SERVER_NAME", ""),
            )

    def _handle_mcp_auth(self, request, username=None, resolved_tool=None):
        """
        处理MCP权限校验
        MCP请求已经通过API网关认证，这里只需要额外的MCP权限校验
        """
        # 导入放在这里避免循环依赖
        from bkmonitor.iam.action import get_action_by_id
        from bkmonitor.iam.drf import MCPPermission
        from constants.mcp import get_mcp_permission_action_by_server_name
        from kernel_api.middlewares.mcp_rate_limit import check_mcp_rate_limit
        from kernel_api.unified_mcp.registry import (
            LOG_CLUSTERING_REMARK_TOOLS,
            is_unified_diagnostic_route,
            native_tool_names,
        )

        report_metric = getattr(self, "_report_mcp_metric", None)

        # 提取MCP服务名称（用于指标上报）
        if not getattr(request, "mcp_usage_event_id", ""):
            request.mcp_usage_event_id = secrets.token_hex(16)
        mcp_server_name = request.META.get("HTTP_X_BKAPI_MCP_SERVER_NAME", "")
        tool_name = self.extract_tool_name_from_path(request.path)
        is_unified_mcp_path = "/unified_mcp/" in request.path
        request.mcp_usage_started_at = time.monotonic()
        request.mcp_usage_entry_point = "unified" if is_unified_mcp_path else "standalone"
        request.mcp_usage_operation = tool_name
        request.mcp_usage_tool = tool_name
        request.mcp_usage_target_tool = ""
        request.mcp_permission_action = ""
        request.mcp_permission_source = "none"
        is_unified_execute_tool = tool_name == "execute_tool" and is_unified_mcp_path
        if is_unified_mcp_path:
            # 只在 request 对象上保存 operation、tool 和起始时间，供最终响应日志闭环。
            request.unified_mcp_operation = tool_name
            request.unified_mcp_tool = ""
            request.unified_mcp_started_at = time.monotonic()
        is_unified_facade_tool = is_unified_diagnostic_route(request.method, request.path)
        log_mcp_event("auth_begin", request, tool=tool_name, mcp_server=mcp_server_name, username=username)

        openclaw_mcp_server_name = getattr(settings, "OPENCLAW_RECOVERING_MCP_SERVER_NAME", "")
        if openclaw_mcp_server_name and mcp_server_name == openclaw_mcp_server_name:
            if not username:
                log_mcp_event(
                    "openclaw_denied",
                    request,
                    level=logging.WARNING,
                    reason="missing_username",
                    mcp_server=mcp_server_name,
                )
                return HttpResponseForbidden("Missing username in request")

            if tool_name not in OPENCLAW_RECOVERING_MCP_TOOLS:
                log_mcp_event(
                    "openclaw_denied",
                    request,
                    level=logging.WARNING,
                    reason="invalid_tool",
                    tool=tool_name,
                    mcp_server=mcp_server_name,
                    username=username,
                )
                return HttpResponseForbidden("Invalid OpenClaw MCP tool")

            # OpenClaw 数据统一上报到一个业务，入口只固定业务上下文；
            # 用户级数据边界由 OpenClaw Resource 基于 username 继续收敛。
            request.biz_id = int(getattr(settings, "OPENCLAW_RECOVERING_BK_BIZ_ID", 0) or 0)
            request.skip_check = True
            request.openclaw_identity_scoped = True
            request.mcp_permission_action = "identity_scoped"
            request.mcp_permission_source = "identity_scoped"
            rate_limit_response = check_mcp_rate_limit(
                request,
                username=username,
                tool_name=tool_name,
                mcp_server_name=mcp_server_name,
                permission_action="identity_scoped",
                report_metric=report_metric,
            )
            if rate_limit_response is not None:
                return rate_limit_response
            log_mcp_event(
                "openclaw_allowed",
                request,
                tool=tool_name,
                mcp_server=mcp_server_name,
                username=username,
                bk_biz_id=request.biz_id,
            )
            self._report_mcp_metric(
                tool_name=tool_name,
                bk_biz_id=request.biz_id,
                username=username,
                status="accessed",
                permission_action="identity_scoped",
                mcp_server_name=mcp_server_name,
            )
            return None

        # 获取权限动作ID
        # 普通 MCP 仍按 Server Name 映射；统一 MCP 的 execute_tool 按内层工具目录动态路由。
        permission_action_id = ""
        permission_action_source = ""
        mcp_request_data = {}
        if request.method == "POST":
            try:
                body = request.body.decode("utf-8")
                if body:
                    parsed_data = json.loads(body)
                    if isinstance(parsed_data, dict):
                        mcp_request_data = parsed_data
                    else:
                        log_mcp_event(
                            "mcp_json_body_invalid",
                            request,
                            level=logging.WARNING,
                            expected="object",
                            actual=type(parsed_data).__name__,
                        )
            except Exception as e:  # pylint: disable=broad-except
                log_mcp_event("mcp_json_body_parse_failed", request, level=logging.WARNING, error_type=type(e).__name__)

        if is_unified_mcp_path:
            # 仅记录内层工具名，禁止把 tool_args 写入统一日志。
            nested_tool_name = mcp_request_data.get("tool_name", "")
            request.unified_mcp_tool = nested_tool_name if isinstance(nested_tool_name, str) else ""
            if is_unified_execute_tool:
                request.mcp_usage_tool = request.unified_mcp_tool or tool_name
            else:
                request.mcp_usage_tool = tool_name
                request.mcp_usage_target_tool = request.unified_mcp_tool
            log_mcp_tool_event(
                "request_received",
                request,
                operation=tool_name,
                tool=request.unified_mcp_tool,
                mcp_server=mcp_server_name,
                content_type=request.content_type,
            )

        if resolved_tool is not None:
            # The middleware resolved this server-owned ToolDefinition after gateway authentication.
            rate_limit_response = check_mcp_rate_limit(
                request,
                username=username,
                tool_name=resolved_tool.name,
                mcp_server_name=mcp_server_name,
                permission_action=resolved_tool.iam_action,
                report_metric=report_metric,
            )
            if rate_limit_response is not None:
                return rate_limit_response
            tool_args = (
                resolved_tool.standalone_query_args(request.GET)
                if request.method in {"GET", "HEAD"}
                else mcp_request_data
            )
            return self._handle_native_mcp(request, resolved_tool, tool_args)

        if is_unified_execute_tool:
            from kernel_api.unified_mcp.registry import get_tool_registry

            nested_tool_name = request.unified_mcp_tool
            try:
                unified_tool = get_tool_registry().get(nested_tool_name)
            except KeyError:
                log_mcp_event(
                    "unified_tool_denied",
                    request,
                    level=logging.WARNING,
                    reason="unknown_tool",
                    tool=nested_tool_name,
                    username=username,
                )
                return HttpResponseForbidden("Invalid unified MCP tool")
            except Exception as exc:
                log_mcp_event("routing_failed", request, level=logging.WARNING, error_type=type(exc).__name__)
                return JsonResponse({"result": False, "message": "MCP routing is unavailable"}, status=503)
            rate_limit_response = check_mcp_rate_limit(
                request,
                username=username,
                tool_name=unified_tool.name,
                mcp_server_name=mcp_server_name,
                permission_action=unified_tool.iam_action,
                report_metric=report_metric,
            )
            if rate_limit_response is not None:
                return rate_limit_response
            if unified_tool.name in LOG_CLUSTERING_REMARK_TOOLS:
                # 即使关闭原生权限，也用 JSON 正文中的业务做授权，禁止 query 参数覆盖。
                return self._handle_native_mcp(request, unified_tool, mcp_request_data.get("tool_args"), unified=True)
            if unified_tool.permission_exempt:
                log_mcp_event("tool_exempt", request, tool=nested_tool_name, permission_action="")
                request.skip_check = True
                request.mcp_permission_source = "exempt"
                request.unified_mcp_permission_checked = True
                self._report_mcp_metric(
                    tool_name=nested_tool_name,
                    bk_biz_id=None,
                    username=username,
                    status="exempt",
                    permission_action="",
                    mcp_server_name=mcp_server_name,
                )
                return None
            permission_action_id = unified_tool.iam_action
            permission_action_source = "unified_tool_registry"
        else:
            from kernel_api.unified_mcp.registry import get_tool_registry

            try:
                standalone_tool = get_tool_registry().get_by_backend(request.method, request.path)
            except Exception as exc:
                log_mcp_event("routing_failed", request, level=logging.WARNING, error_type=type(exc).__name__)
                return JsonResponse({"result": False, "message": "MCP routing is unavailable"}, status=503)
            if standalone_tool is not None:
                permission_action_id = standalone_tool.iam_action
                permission_action_source = "tool_registry"
            rate_limit_tool_name = standalone_tool.name if standalone_tool is not None else tool_name
            rate_limit_action = permission_action_id or (
                get_mcp_permission_action_by_server_name(mcp_server_name) if mcp_server_name else ""
            )
            rate_limit_response = check_mcp_rate_limit(
                request,
                username=username,
                tool_name=rate_limit_tool_name,
                mcp_server_name=mcp_server_name,
                permission_action=rate_limit_action,
                report_metric=report_metric,
            )
            if rate_limit_response is not None:
                return rate_limit_response

        if not permission_action_id and mcp_server_name:
            permission_action_id = get_mcp_permission_action_by_server_name(mcp_server_name)
            if permission_action_id:
                permission_action_source = "server_name_map"

        # 原生 standalone 与 Unified 共用同一个 ToolDefinition 和执行器；
        # 此处直接返回已渲染响应，禁止旧 View 再执行一次。
        native_tool = None
        try:
            if native_tool_names():
                from kernel_api.unified_mcp.registry import get_tool_registry

                native_tool = (
                    unified_tool
                    if is_unified_execute_tool
                    else get_tool_registry().get_by_backend(request.method, request.path)
                )
        except Exception as exc:
            log_mcp_event("routing_failed", request, level=logging.WARNING, error_type=type(exc).__name__)
            return JsonResponse({"result": False, "message": "MCP routing is unavailable"}, status=503)
        if native_tool and native_tool.native_permission:
            tool_args = (
                mcp_request_data.get("tool_args")
                if is_unified_execute_tool
                else native_tool.standalone_query_args(request.GET)
                if request.method in {"GET", "HEAD"}
                else mcp_request_data
            )
            return self._handle_native_mcp(request, native_tool, tool_args, unified=is_unified_execute_tool)

        # 如果没有从 MCP Server Name / 统一工具目录获取到，则尝试旧请求头。
        if not permission_action_id:
            permission_action_id = request.META.get("HTTP_X_BKAPI_PERMISSION_ACTION", "")
            if permission_action_id:
                permission_action_source = "permission_action_header"

        request.mcp_permission_action = permission_action_id
        log_mcp_event(
            "permission_action_resolved",
            request,
            mcp_server=mcp_server_name,
            permission_action=permission_action_id,
            source=permission_action_source or "none",
        )

        if is_unified_facade_tool:
            from rest_framework.exceptions import PermissionDenied

            from kernel_api.unified_mcp.permissions import _principal

            # 诊断免除的是单一业务 Action 的前置检查，不免除网关用户和租户认证。
            # Resource 内仍强制检查权限，预检结果不能授权后续业务请求。
            try:
                _principal(request)
            except PermissionDenied as exc:
                log_mcp_event("gateway_auth_denied", request, level=logging.WARNING, reason="invalid_principal")
                return JsonResponse({"result": False, "message": str(exc.detail)}, status=403)

        if is_unified_facade_tool or (tool_name and tool_name in settings.MCP_PERMISSION_EXEMPT_TOOLS):
            log_mcp_event("tool_exempt", request, tool=tool_name, permission_action=permission_action_id)
            request.skip_check = True
            request.mcp_permission_source = "exempt"
            # 上报豁免工具的调用指标
            self._report_mcp_metric(
                tool_name=tool_name,
                bk_biz_id=None,
                username=username,
                status="exempt",
                permission_action=permission_action_id,
                mcp_server_name=mcp_server_name,
            )
            return None

        # 获取业务ID（从GET或POST参数中获取）
        bk_biz_id = request.GET.get("bk_biz_id")
        request.skip_check = False  # 手动设置需要进行权限校验

        if not bk_biz_id and request.method == "POST":
            # 尝试从POST表单数据中获取
            try:
                bk_biz_id = request.POST.get("bk_biz_id")
            except Exception as e:  # pylint: disable=broad-except
                log_mcp_event(
                    "bk_biz_id_parse_failed",
                    request,
                    level=logging.WARNING,
                    source="post_form",
                    error_type=type(e).__name__,
                )

            # 如果表单数据中没有，尝试从 JSON body 中获取。
            if not bk_biz_id:
                if is_unified_execute_tool:
                    tool_args = mcp_request_data.get("tool_args") or {}
                    if not isinstance(tool_args, dict):
                        log_mcp_event(
                            "unified_tool_denied",
                            request,
                            level=logging.WARNING,
                            reason="invalid_tool_args",
                            username=username,
                        )
                        return HttpResponseForbidden("Invalid unified MCP tool_args")
                    bk_biz_id = tool_args.get(getattr(unified_tool, "resource_arg", "bk_biz_id"))
                    source = "unified_tool_args"
                else:
                    bk_biz_id = mcp_request_data.get("bk_biz_id")
                    source = "json_body"
                if bk_biz_id:
                    log_mcp_event("bk_biz_id_resolved", request, source=source, bk_biz_id=bk_biz_id)

        if not bk_biz_id:
            log_mcp_event("bk_biz_id_missing", request, level=logging.ERROR, tool=tool_name, username=username)
            # 上报参数缺失的调用指标
            self._report_mcp_metric(
                tool_name=tool_name,
                bk_biz_id=None,
                username=username,
                status="invalid_params",
                permission_action=permission_action_id,
                mcp_server_name=mcp_server_name,
            )
            return HttpResponseForbidden("Missing bk_biz_id in request parameters")

        try:
            request.biz_id = int(bk_biz_id)
        except (ValueError, TypeError):
            log_mcp_event("bk_biz_id_invalid", request, level=logging.ERROR, bk_biz_id=bk_biz_id, username=username)
            # 上报参数格式错误的调用指标
            self._report_mcp_metric(
                tool_name=tool_name,
                bk_biz_id=bk_biz_id,
                username=username,
                status="invalid_params",
                permission_action=permission_action_id,
                mcp_server_name=mcp_server_name,
            )
            return HttpResponseForbidden(f"Invalid bk_biz_id format: {bk_biz_id}")

        # 使用 MCPPermission 进行权限校验
        try:
            # 根据请求头动态获取权限动作
            action = None
            if permission_action_id:
                try:
                    action = get_action_by_id(permission_action_id)
                    log_mcp_event("iam_action_resolved", request, permission_action=action.id)
                except Exception as e:
                    log_mcp_event(
                        "iam_action_resolve_failed",
                        request,
                        level=logging.WARNING,
                        permission_action=permission_action_id,
                        error_type=type(e).__name__,
                    )
                    # 如果找不到对应的权限，使用默认权限

            permission = MCPPermission(action=action)
            request.mcp_permission_action = permission.actions[0].id if permission.actions else ""
            # 创建一个简单的 mock view 对象
            mock_view = type("MockView", (), {"kwargs": {}})()

            if not permission.has_permission(request, mock_view):
                log_mcp_event(
                    "permission_denied",
                    request,
                    level=logging.WARNING,
                    username=username,
                    bk_biz_id=request.biz_id,
                    permission_action=permission_action_id,
                    tool=tool_name,
                    mcp_server=mcp_server_name,
                )
                # 上报权限拒绝的调用指标
                self._report_mcp_metric(
                    tool_name=tool_name,
                    bk_biz_id=request.biz_id,
                    username=username,
                    status="permission_denied",
                    permission_action=permission_action_id,
                    mcp_server_name=mcp_server_name,
                )
                return HttpResponseForbidden("Permission denied: insufficient MCP permissions")
        except Exception as e:
            log_mcp_event("permission_check_failed", request, level=logging.WARNING, error_type=type(e).__name__)
            # 上报异常的调用指标
            self._report_mcp_metric(
                tool_name=tool_name,
                bk_biz_id=request.biz_id,
                username=username,
                status="error",
                permission_action=permission_action_id,
                mcp_server_name=mcp_server_name,
            )
            return HttpResponseForbidden(f"Permission denied: {e}")

        request.mcp_permission_source = "legacy"
        log_mcp_event(
            "auth_success",
            request,
            username=username,
            bk_biz_id=request.biz_id,
            permission_action=permission_action_id,
            tool=tool_name,
            mcp_server=mcp_server_name,
        )
        # 上报成功的调用指标
        self._report_mcp_metric(
            tool_name=tool_name,
            bk_biz_id=request.biz_id,
            username=username,
            status="accessed",
            permission_action=permission_action_id,
            mcp_server_name=mcp_server_name,
        )
        if is_unified_execute_tool:
            request.unified_mcp_permission_checked = True
        return None

    def _handle_api_token_auth(self, request, view):
        token = request.META["HTTP_AUTHORIZATION"][7:]
        try:
            record = ApiAuthToken.objects.get(token=token)
        except ApiAuthToken.DoesNotExist:
            record = None

        if not record:
            return HttpResponseForbidden("API Token is invalid")

        if record.is_expired():
            return HttpResponseForbidden("API Token has expired")

        if not record.is_allowed_view(view):
            return HttpResponseForbidden("API Token is not allowed")

        if not record.is_allowed_namespace(f"biz#{request.biz_id}"):
            if not request.biz_id:
                return HttpResponseForbidden("params `bk_biz_id` is required")
            return HttpResponseForbidden(
                f"namespace biz#{request.biz_id} is not allowed in [{','.join(record.namespaces)}]"
            )

        # 与 ApiAuthToken.is_allowed_view 保持一致，按精确类型判断
        token_type = record.type
        # grafana、as_code场景权限模式：使用当前租户的管理员用户
        if token_type in ["as_code", "grafana"]:
            username = get_backend_username(bk_tenant_id=record.bk_tenant_id)
            user = auth.authenticate(username=username, bk_tenant_id=record.bk_tenant_id)
            auth.login(request, user)
            if token_type == "grafana":
                request.grafana_query_tenant_id = record.bk_tenant_id
            request.skip_check = True
        elif token_type == "entity":
            # 实体关系权限模式：替换请求用户为令牌创建者
            username = record.create_user or get_backend_username(bk_tenant_id=record.bk_tenant_id)
            user = auth.authenticate(username=username, bk_tenant_id=record.bk_tenant_id)
            auth.login(request, user)
            request.token = token
            request.skip_check = True
        else:
            # 观测场景、告警事件场景权限模式：保留原用户信息,判定action是否符合token鉴权场景
            request.token = token
        return

    def _handle_ai_whale_mcp_auth(self, request, backend_path: str):
        """Dedicated fail-closed gateway user authentication gate for Monitor XiaoJing MCP Anywhere.

        Runs before login_exempt, application auth, ApiAuthToken fallback, and OpenClaw routing so
        requests to `/api/v4/ai_whale_mcp/*` can never downgrade to app-level or admin credentials.
        """
        from ai_whale.mcp.contracts import AI_WHALE_MCP_PATH_PREFIX, AI_WHALE_MCP_SERVER_SUFFIX, WHALE_MCP_TOOLS
        from ai_whale.mcp.errors import whale_error
        from constants.mcp import extract_mcp_server_suffix
        from kernel_api.middlewares.mcp_rate_limit import check_ai_whale_mcp_rate_limit

        raw_tail = backend_path[len(AI_WHALE_MCP_PATH_PREFIX) :]
        tool_name = raw_tail[:-1] if raw_tail.endswith("/") else raw_tail
        if not tool_name or "/" in tool_name or "." in tool_name or tool_name not in WHALE_MCP_TOOLS:
            return whale_error(request, 403, "PermissionDenied", "Invalid AI Whale MCP route")

        if request.method != "POST":
            return whale_error(request, 405, "MethodNotAllowed", "Method Not Allowed")

        if "HTTP_X_ASYNC_TASK" in request.META:
            return whale_error(request, 403, "PermissionDenied", "Async task header is not permitted for AI Whale MCP")

        if request.GET or request.META.get("QUERY_STRING"):
            return whale_error(request, 400, "ValidationError", "Query parameters are not allowed; send a JSON body")

        content_type = (request.content_type or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            return whale_error(request, 415, "UnsupportedMediaType", "Content-Type must be application/json")

        if not self.use_apigw_auth(request):
            log_mcp_event("gateway_auth_denied", request, level=logging.WARNING, reason="missing_apigw_jwt")
            return whale_error(request, 403, "PermissionDenied", "AI Whale MCP requires an authenticated gateway user")

        request.jwt = BkJWTClient(request, self.get_apigw_public_keys())
        jwt_ok, _ = request.jwt.validate()
        if not jwt_ok:
            log_mcp_event("gateway_auth_denied", request, level=logging.WARNING, reason="invalid_jwt")
            return whale_error(request, 403, "PermissionDenied", "Invalid gateway JWT")

        jwt_user = request.jwt.user if isinstance(getattr(request.jwt, "user", None), dict) else {}
        jwt_app = request.jwt.app if isinstance(getattr(request.jwt, "app", None), dict) else {}
        username = jwt_user.get("username")
        if jwt_user.get("verified") is not True or not isinstance(username, str) or not username.strip():
            log_mcp_event("gateway_auth_denied", request, level=logging.WARNING, reason="unverified_user")
            return whale_error(request, 403, "PermissionDenied", "AI Whale MCP requires a verified gateway user")

        username = username.strip()
        mcp_server_name = request.META.get("HTTP_X_BKAPI_MCP_SERVER_NAME", "")
        if extract_mcp_server_suffix(mcp_server_name) != AI_WHALE_MCP_SERVER_SUFFIX:
            log_mcp_event(
                "gateway_auth_denied",
                request,
                level=logging.WARNING,
                reason="unexpected_mcp_server",
                mcp_server=mcp_server_name,
            )
            return whale_error(request, 403, "PermissionDenied", "Unexpected MCP server for AI Whale endpoint")

        bk_tenant_id = DEFAULT_TENANT_ID
        if settings.ENABLE_MULTI_TENANT_MODE:
            # Never call the auto-provisioning backend with an unsigned tenant supplied by the caller.
            header = str(request.META.get("HTTP_X_BK_TENANT_ID") or "").strip()
            claims = [jwt_user.get(key) for key in ("tenant_id", "bk_tenant_id") if jwt_user.get(key) not in (None, "")]
            if not header or any(not isinstance(value, str) or value != header for value in claims):
                return whale_error(request, 403, "PermissionDenied", "Missing or inconsistent tenant")
            if claims:
                bk_tenant_id = claims[0]
            else:
                try:
                    bk_tenant_id = User.objects.filter(username=username).values_list("tenant_id", flat=True).first()
                except Exception:
                    return whale_error(request, 503, "AuthenticationUnavailable", "Unable to verify tenant")
                if not bk_tenant_id or bk_tenant_id != header:
                    return whale_error(request, 403, "PermissionDenied", "Unverified gateway tenant")
        user = auth.authenticate(username=username, bk_tenant_id=bk_tenant_id)
        if (
            not user
            or getattr(user, "is_authenticated", False) is not True
            or getattr(user, "username", None) != username
        ):
            return whale_error(request, 403, "PermissionDenied", "Failed to authenticate gateway user")
        if settings.ENABLE_MULTI_TENANT_MODE and getattr(user, "tenant_id", None) != bk_tenant_id:
            log_mcp_event("gateway_auth_denied", request, level=logging.WARNING, reason="tenant_mismatch")
            return whale_error(
                request, 403, "PermissionDenied", "Authenticated user tenant does not match gateway tenant"
            )

        request.user = user
        request.skip_check = False
        request.biz_id = None

        app_code = str(jwt_app.get("app_code") or "")
        request.mcp_usage_event_id = secrets.token_hex(16)
        request.mcp_usage_started_at = time.monotonic()
        request.mcp_usage_username = username
        request.mcp_usage_app_code = app_code
        request.mcp_usage_entry_point = "ai_whale_mcp"
        request.mcp_usage_operation = tool_name
        request.mcp_usage_tool = tool_name
        request.mcp_usage_target_tool = ""
        request.mcp_permission_action = "view_business_v2"
        request.mcp_permission_source = "identity_scoped"

        log_mcp_event(
            "request_received",
            request,
            app_code=app_code,
            username=username,
            tenant_id=bk_tenant_id,
            mcp_server=mcp_server_name,
            gateway_source=request.META.get("HTTP_X_BKAPI_FROM", ""),
            request_event_id=request.mcp_usage_event_id,
            tool=tool_name,
        )

        return check_ai_whale_mcp_rate_limit(
            request,
            username=username,
            tool_name=tool_name,
            mcp_server_name=mcp_server_name,
            report_metric=self._report_mcp_metric,
        )

    def process_view(self, request, view, *args, **kwargs):
        from kernel_api.mcp_read_routes import MCP_READ_PREFIX, is_application_read_route, is_user_gateway_route

        # Django resolves path_info after stripping SCRIPT_NAME on mounted deployments.
        backend_path = getattr(request, "path_info", request.path)
        if backend_path.startswith("/api/v4/ai_whale_mcp/"):
            return self._handle_ai_whale_mcp_auth(request, backend_path)

        from kernel_api.unified_mcp.config import resolve_config_tool

        # Match the registered backend path before login exemptions or alternate auth flows.
        try:
            config = resolve_config_tool(backend_path)
        except Exception as exc:
            log_mcp_event("routing_failed", request, level=logging.WARNING, error_type=type(exc).__name__)
            return JsonResponse({"result": False, "message": "MCP routing is unavailable"}, status=503)
        is_config = config is not None
        if is_config and request.method != "POST":
            return HttpResponseForbidden("Configuration operations require POST")
        is_application = is_application_read_route(request.method, backend_path)
        is_mcp_read = backend_path.startswith(MCP_READ_PREFIX)
        is_user_gateway = is_user_gateway_route(backend_path)
        use_apigw_auth = self.use_apigw_auth(request)
        if is_application and not use_apigw_auth:
            return HttpResponseForbidden("Application read APIs require an authenticated gateway application")
        if (is_user_gateway or is_config) and not use_apigw_auth:
            return HttpResponseForbidden("User gateway APIs require an authenticated gateway user")

        # 登录豁免
        if not (is_application or is_mcp_read or is_user_gateway or is_config) and getattr(view, "login_exempt", False):
            return None

        if use_apigw_auth:
            request.jwt = BkJWTClient(request, self.get_apigw_public_keys())
            result, error_message = request.jwt.validate()
            if not result:
                if self.use_mcp_auth(request, ""):
                    log_mcp_event("gateway_auth_denied", request, level=logging.WARNING, reason="invalid_jwt")
                return HttpResponseForbidden(error_message)

            if is_user_gateway or is_config:
                if "username" not in request.jwt.user:
                    return HttpResponseForbidden("Gateway user claims are incomplete")
            elif not is_application and ("app_code" not in request.jwt.app or "username" not in request.jwt.user):
                return HttpResponseForbidden("Gateway identity claims are incomplete")
            app_code = request.jwt.app.get("app_code")
            username = request.jwt.user.get("username")
            if is_application and (
                request.jwt.app.get("verified") is not True
                or not app_code
                or self.use_mcp_auth(request, app_code)
                or self.use_api_token_auth(request)
            ):
                return HttpResponseForbidden("Application read APIs require a verified gateway application")
            if settings.ENABLE_MULTI_TENANT_MODE:
                bk_tenant_id = request.META.get("HTTP_X_BK_TENANT_ID")
                if not bk_tenant_id:
                    if self.use_mcp_auth(request, app_code):
                        log_mcp_event("gateway_auth_denied", request, level=logging.WARNING, reason="missing_tenant")
                    return HttpResponseForbidden("lack of tenant_id")
            else:
                bk_tenant_id = DEFAULT_TENANT_ID
        else:
            app_code = request.META.get("HTTP_BK_APP_CODE")
            username = request.META.get("HTTP_BK_USERNAME")
            bk_tenant_id = DEFAULT_TENANT_ID

        if is_user_gateway:
            jwt_client = getattr(request, "jwt", None)
            if not (getattr(jwt_client, "is_valid", False) and jwt_client.user.get("verified") is True and username):
                return HttpResponseForbidden("User gateway APIs require a verified gateway user")
            request.user = auth.authenticate(username=username, bk_tenant_id=bk_tenant_id)
            user = request.user
            if not user or not getattr(user, "is_authenticated", False):
                return HttpResponseForbidden("Failed to authenticate gateway user")
            if settings.ENABLE_MULTI_TENANT_MODE and user.tenant_id != bk_tenant_id:
                logger.error(f"user({user.username}) tenant_id is {user.tenant_id} not match {bk_tenant_id}")
                return HttpResponseForbidden(
                    f"user({user.username}) tenant_id is {user.tenant_id} not match {bk_tenant_id}"
                )
            # 网关已验证个人用户身份（含个人 access_token 透传的 Bearer Header），
            # 禁止落入 ApiAuthToken 或应用态放行，交由用户态 Resource 执行业务 IAM 校验。
            request.skip_check = False
            return None

        # Resolve standalone read-only tools independently of transport markers/app identity.
        # Registry/configuration errors fail closed instead of silently using the ordinary API path.
        import re

        from kernel_api.unified_mcp.registry import (
            LOG_CLUSTERING_REMARK_TOOLS,
            get_tool_registry,
            is_unified_diagnostic_route,
            resolve_readonly_tool,
        )

        is_diagnostic = is_unified_diagnostic_route(request.method, request.path)
        try:
            resolved_tool = config or (None if is_application else resolve_readonly_tool(request.method, backend_path))
            # 备注写接口也必须绑定网关用户；没有 MCP Server 请求头时不能退回普通应用鉴权。
            endpoint = re.sub(r"\.[a-z0-9]+$", "", backend_path.rstrip("/"))
            if (
                endpoint.startswith("/api/v4/log_search/")
                and endpoint.removeprefix("/api/v4/log_search/") in LOG_CLUSTERING_REMARK_TOOLS
            ):
                resolved_tool = get_tool_registry().get_by_backend(request.method, backend_path)
                if resolved_tool is None:
                    return HttpResponseForbidden("Invalid clustering remark route")
        except Exception as exc:
            log_mcp_event("routing_failed", request, level=logging.WARNING, error_type=type(exc).__name__)
            return JsonResponse({"result": False, "message": "MCP routing is unavailable"}, status=503)
        if is_mcp_read and resolved_tool is None:
            return HttpResponseForbidden("Invalid MCP read route")
        if resolved_tool is not None or is_diagnostic:
            jwt_client = getattr(request, "jwt", None)
            if not (getattr(jwt_client, "is_valid", False) and jwt_client.user.get("verified") is True and username):
                return HttpResponseForbidden("Monitor tools require a verified gateway user")

        # MCP权限校验（在用户认证完成后）
        if resolved_tool is not None or is_diagnostic or self.use_mcp_auth(request, app_code):
            request.user = auth.authenticate(username=username, bk_tenant_id=bk_tenant_id)
            request.mcp_usage_event_id = secrets.token_hex(16)
            request.mcp_usage_username = username or ""
            request.mcp_usage_app_code = app_code or ""
            log_mcp_event(
                "request_received",
                request,
                app_code=app_code,
                username=username,
                tenant_id=bk_tenant_id,
                mcp_server=request.META.get("HTTP_X_BKAPI_MCP_SERVER_NAME", ""),
                gateway_source=request.META.get("HTTP_X_BKAPI_FROM", ""),
                request_event_id=request.mcp_usage_event_id,
                content_type=request.content_type,
            )
            if resolved_tool is not None:
                return self._handle_mcp_auth(request, username=username, resolved_tool=resolved_tool)
            return self._handle_mcp_auth(request, username=username)

        if self.use_api_token_auth(request):
            return self._handle_api_token_auth(request, view)

        # 后台仪表盘渲染豁免
        # TODO: 多租户支持验证
        if "/grafana/" in request.path and not app_code:
            bk_tenant_id = request.META.get("HTTP_X_BK_TENANT_ID") or DEFAULT_TENANT_ID
            request.user = auth.authenticate(username="admin", bk_tenant_id=bk_tenant_id)
            request.grafana_query_tenant_id = bk_tenant_id
            return

        if not use_apigw_auth and not app_code:
            return HttpResponseForbidden()

        # 校验app_code权限范围
        if not app_code or is_match_api_token(request, bk_tenant_id, app_code):
            if app_code and not username:
                username = get_backend_username(bk_tenant_id=bk_tenant_id)
            elif not username or username == "admin":
                username = get_admin_username(bk_tenant_id)
            request.user = auth.authenticate(username=username, bk_tenant_id=bk_tenant_id)
            user = request.user
            if settings.ENABLE_MULTI_TENANT_MODE and user and user.tenant_id != bk_tenant_id:
                logger.error(f"user({user.username}) tenant_id is {user.tenant_id} not match {bk_tenant_id}")
                return HttpResponseForbidden(
                    f"user({user.username}) tenant_id is {user.tenant_id} not match {bk_tenant_id}"
                )
            return

        return HttpResponseForbidden()

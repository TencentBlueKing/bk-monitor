"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from __future__ import annotations

import logging

from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.response import Response

from bkmonitor.utils.request import get_mcp_trace_id
from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet
from kernel_api.resource.ai_whale_mcp import (
    AIWhaleMCPRenderer,
    WhaleAskResource,
    WhaleCancelRunResource,
    WhaleGetAlertEvidenceResource,
    WhaleGetDutyBriefResource,
    WhaleGetSessionResource,
    WhaleListSessionsResource,
    WhaleListSpacesResource,
)

logger = logging.getLogger("ai_whale")


def _safe_error_message(exc: APIException) -> str:
    detail = getattr(exc, "detail", None)
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list) and detail:
        return str(detail[0])
    if isinstance(detail, dict) and detail:
        first_key, first_val = next(iter(detail.items()))
        if isinstance(first_val, list) and first_val:
            return f"{first_key}: {first_val[0]}"
        return f"{first_key}: {first_val}"
    return str(getattr(exc, "default_detail", "请求处理失败"))


class AIWhaleMCPViewSet(ResourceViewSet):
    """Monitor XiaoJing MCP Anywhere endpoints (`/api/v4/ai_whale_mcp/<tool>/`).

    Enforces exact HTTP status codes (400/403/404/409/429/503/500), never leaks raw internal
    exception strings, adds `Retry-After` on 429/503, and blocks `HTTP_X_ASYNC_TASK`.
    """

    renderer_classes = [AIWhaleMCPRenderer]

    resource_routes = [
        ResourceRoute("POST", WhaleListSpacesResource, endpoint="whale_list_spaces"),
        ResourceRoute("POST", WhaleGetDutyBriefResource, endpoint="whale_get_duty_brief"),
        ResourceRoute("POST", WhaleGetAlertEvidenceResource, endpoint="whale_get_alert_evidence"),
        ResourceRoute("POST", WhaleListSessionsResource, endpoint="whale_list_sessions"),
        ResourceRoute("POST", WhaleGetSessionResource, endpoint="whale_get_session"),
        ResourceRoute("POST", WhaleAskResource, endpoint="whale_ask"),
        ResourceRoute("POST", WhaleCancelRunResource, endpoint="whale_cancel_run"),
    ]

    def initial(self, request, *args, **kwargs):
        if "HTTP_X_ASYNC_TASK" in request.META:
            raise PermissionDenied("Async task header is not permitted for AI Whale MCP")
        super().initial(request, *args, **kwargs)

    def handle_exception(self, exc):
        raw_request = getattr(self.request, "_request", self.request)
        trace_id = get_mcp_trace_id(raw_request)

        if isinstance(exc, APIException) and exc.status_code in {400, 403, 404, 409, 429, 503}:
            status_code = int(getattr(exc, "status_code", 500))
            error_code = type(exc).__name__
            message = _safe_error_message(exc)
            payload: dict = {
                "result": False,
                "code": status_code,
                "message": message,
                "data": {"error_code": error_code},
            }
            if isinstance(exc, ValidationError) and isinstance(exc.detail, dict):
                payload["data"]["errors"] = exc.detail
            if trace_id:
                payload["trace_id"] = trace_id
            if status_code >= 500:
                logger.warning(
                    "AI Whale MCP APIException: status=%s error_type=%s trace_id=%s",
                    status_code,
                    error_code,
                    trace_id or "",
                )
        else:
            status_code = 500
            error_code = "InternalServerError"
            logger.warning(
                "AI Whale MCP unexpected error: error_type=%s trace_id=%s",
                type(exc).__name__,
                trace_id or "",
            )
            payload = {
                "result": False,
                "code": 500,
                "message": "监控小鲸服务内部异常，请稍后重试。",
                "data": {"error_code": error_code},
            }
            if trace_id:
                payload["trace_id"] = trace_id

        if raw_request is not None:
            raw_request.unified_mcp_response_failed = True
            raw_request.unified_mcp_result_code = status_code

        response = Response(payload, status=status_code)
        if status_code in {429, 503}:
            retry_after = getattr(exc, "wait", None) or 5
            response["Retry-After"] = str(max(1, int(retry_after)))
        return response

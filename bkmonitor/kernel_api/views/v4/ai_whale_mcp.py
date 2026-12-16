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

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError

from ai_whale.mcp.errors import whale_error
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
        if isinstance(exc, Http404):
            exc = NotFound()
        elif isinstance(exc, DjangoPermissionDenied):
            exc = PermissionDenied()
        if isinstance(exc, APIException) and exc.status_code != 500:
            status = exc.status_code
            code = type(exc).__name__
            message = _safe_error_message(exc) if status < 500 else str(exc.default_detail)
            data = {"errors": exc.detail} if isinstance(exc, ValidationError) and isinstance(exc.detail, dict) else {}
        else:
            status, code, message, data = 500, "InternalServerError", "监控小鲸服务内部异常，请稍后重试。", {}
        response = whale_error(
            self.request, status, code, message, data=data, retry_after=getattr(exc, "wait", None), drf=True
        )
        if status >= 500:
            logger.warning(
                "AI Whale MCP error: status=%s error_type=%s trace_id=%s",
                status,
                type(exc).__name__,
                response.data["trace_id"],
            )
        return response

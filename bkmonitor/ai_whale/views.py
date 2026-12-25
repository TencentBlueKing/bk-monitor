# Create your views here.
"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from collections.abc import Mapping
from urllib.parse import quote

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.parsers import BaseParser, FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from ai_agent.services import agui_api
from ai_agent.services.agui import ChatRun
from ai_agent.utils import get_request_username
from ai_whale.resources.resources import (
    BatchDeleteSessionContentResource,
    CreateChatCompletionResource,
    CreateChatSessionContentResource,
    CreateChatSessionResource,
    CreateFeedbackResource,
    CreatePromptSuggestionsResource,
    DestroyChatSessionContentResource,
    DestroyChatSessionResource,
    ForkChatSessionResource,
    GetAgentInfoResource,
    GetChatSessionContentsResource,
    GetFeedbackReasonsResource,
    GetMCPAccessTokenResource,
    ListLLMsResource,
    RenameChatSessionResource,
    RetrieveChatSessionResource,
    StopSessionContentResource,
    UpdateChatSessionContentResource,
    UpdateChatSessionResource,
    aidev_interface,
)
from bkmonitor.iam import ActionEnum
from bkmonitor.iam.drf import BusinessActionPermission
from bkmonitor.views.renderers import MonitorJSONRenderer
from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet

_INLINE_SAFE_IMAGE_MIMES = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif"})


class AIWhaleJSONRenderer(MonitorJSONRenderer):
    def get_result(self, data, renderer_context=None):
        result = super().get_result(data, renderer_context)
        if result["result"] is True:
            return {**result, "code": "success"}
        return result


class AIWhaleViewMixin:
    renderer_classes = (AIWhaleJSONRenderer,)

    def get_permissions(self):
        return [BusinessActionPermission([ActionEnum.VIEW_BUSINESS])]


class AgentViewSet(AIWhaleViewMixin, ResourceViewSet):
    resource_routes = [ResourceRoute("GET", GetAgentInfoResource, endpoint="info")]


class SessionViewSet(AIWhaleViewMixin, ResourceViewSet):
    resource_routes = [
        ResourceRoute("POST", CreateChatSessionResource),
        ResourceRoute("GET", RetrieveChatSessionResource),
        ResourceRoute("GET", RetrieveChatSessionResource, pk_field="session_code"),
        ResourceRoute("PUT", UpdateChatSessionResource, pk_field="session_code"),
        ResourceRoute("DELETE", DestroyChatSessionResource, pk_field="session_code"),
        ResourceRoute("POST", RenameChatSessionResource, pk_field="session_code", endpoint="ai_rename"),
        ResourceRoute("POST", ForkChatSessionResource, pk_field="session_code", endpoint="fork"),
    ]


class LlmsViewSet(AIWhaleViewMixin, ResourceViewSet):
    resource_routes = [
        ResourceRoute("GET", ListLLMsResource),
    ]


class SessionContentViewSet(AIWhaleViewMixin, ResourceViewSet):
    resource_routes = [
        ResourceRoute("POST", CreateChatSessionContentResource),
        ResourceRoute("GET", GetChatSessionContentsResource, endpoint="content"),
        ResourceRoute("PUT", UpdateChatSessionContentResource, pk_field="id"),
        ResourceRoute("DELETE", DestroyChatSessionContentResource, pk_field="id"),
        ResourceRoute("POST", BatchDeleteSessionContentResource, endpoint="batch_delete"),
        ResourceRoute("POST", StopSessionContentResource, endpoint="stop"),
    ]

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        if request.method == "PUT" and "HTTP_X_ASYNC_TASK" not in request.META and 200 <= response.status_code < 300:
            envelope = AIWhaleJSONRenderer().get_result(response.data, {"response": response})
            if envelope["result"] is True:
                response["X-AI-Whale-Content-Saved"] = "1"
        return response


class ChatCompletionViewSet(AIWhaleViewMixin, ResourceViewSet):
    resource_routes = [ResourceRoute("POST", CreateChatCompletionResource)]


class PromptSuggestionViewSet(AIWhaleViewMixin, ResourceViewSet):
    resource_routes = [ResourceRoute("POST", CreatePromptSuggestionsResource)]


class SessionFeedbackViewSet(AIWhaleViewMixin, ResourceViewSet):
    resource_routes = [
        ResourceRoute("POST", CreateFeedbackResource),
        ResourceRoute("GET", GetFeedbackReasonsResource, endpoint="reasons"),
    ]


class MCPTokenViewSet(AIWhaleViewMixin, ResourceViewSet):
    resource_routes = [
        ResourceRoute("GET", GetMCPAccessTokenResource, pk_field="access_token"),
    ]


def _extract_view_bk_biz_id(request):
    for candidate in (
        getattr(request, "biz_id", None),
        request.query_params.get("bk_biz_id") if hasattr(request, "query_params") else None,
        request.GET.get("bk_biz_id") if hasattr(request, "GET") else None,
        request.data.get("bk_biz_id") if isinstance(getattr(request, "data", None), Mapping) else None,
    ):
        if candidate is not None and str(candidate) != "":
            return candidate
    return None


def _authorize_session_for_view(request, session_code: str) -> tuple[str, object, str]:
    username = get_request_username()
    bk_biz_id = _extract_view_bk_biz_id(request)
    tenant_id = str(getattr(getattr(request, "user", None), "tenant_id", "") or "")
    aidev_interface.retrieve_owned_chat_session(session_code, username=username, access_only=agui_api.enabled())
    return username, bk_biz_id, tenant_id


class _RawBinaryUploadParser(BaseParser):
    """Fallback DRF parser accepting raw binary bodies (application/octet-stream, image/*) on legacy upload."""

    media_type = "*/*"

    def parse(self, stream, media_type=None, parser_context=None):
        return {"_raw_bytes": bytes(stream.read() or b""), "_raw_mime_type": str(media_type or "")}


class SessionPvFileUploadView(AIWhaleViewMixin, APIView):
    parser_classes = (MultiPartParser, FormParser)

    def post(self, request, session_code: str):
        try:
            from hermes_core.whale import AttachmentValidationError, UploadFileInput, upload_pv_files

            from ai_agent.services.whale_capabilities import (
                attachment_scope_key,
                build_monitor_file_download_url,
                get_attachment_store,
            )
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持会话文件能力") from None

        username, bk_biz_id, tenant_id = _authorize_session_for_view(request, session_code)
        raw_files = request.FILES.getlist("files") or request.FILES.getlist("file")
        uploads = [
            UploadFileInput(
                name=str(getattr(item, "name", "") or "upload"),
                content=item.read(),
                mime_type=str(getattr(item, "content_type", "") or ""),
            )
            for item in raw_files
        ]
        try:
            payload = upload_pv_files(
                get_attachment_store(),
                scope_key=attachment_scope_key(
                    username=username, session_code=session_code, bk_biz_id=bk_biz_id, tenant_id=tenant_id
                ),
                files=uploads,
                download_url_builder=lambda stored: build_monitor_file_download_url(
                    session_code, stored.path, bk_biz_id=bk_biz_id
                ),
            )
        except AttachmentValidationError as exc:
            raise serializers.ValidationError(str(exc)) from None
        # Pre-wrap envelope so MonitorJSONRenderer does not treat {count, results} as DRF list pagination.
        return Response({"result": True, "code": "success", "message": "OK", "data": payload})


class SessionPvFilesView(AIWhaleViewMixin, APIView):
    def delete(self, request, session_code: str):
        try:
            from hermes_core.whale import AttachmentValidationError, normalize_attachment_relpath

            from ai_agent.services.whale_capabilities import attachment_scope_key, get_attachment_store
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持会话文件能力") from None

        username, bk_biz_id, tenant_id = _authorize_session_for_view(request, session_code)
        raw_path = request.query_params.get("path") or (
            request.data.get("path") if isinstance(request.data, Mapping) else ""
        )
        try:
            norm_path = normalize_attachment_relpath(str(raw_path or ""))
            deleted = get_attachment_store().delete(
                scope_key=attachment_scope_key(
                    username=username, session_code=session_code, bk_biz_id=bk_biz_id, tenant_id=tenant_id
                ),
                path=norm_path,
            )
        except AttachmentValidationError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response({"deleted": deleted, "path": norm_path})


class SessionPvFileDownloadUrlView(AIWhaleViewMixin, APIView):
    def get(self, request, session_code: str):
        try:
            from hermes_core.whale import (
                AttachmentNotFoundError,
                AttachmentValidationError,
                resolve_attachment_download_info,
            )

            from ai_agent.services.whale_capabilities import (
                attachment_scope_key,
                build_monitor_file_download_url,
                get_attachment_store,
            )
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持会话文件能力") from None

        username, bk_biz_id, tenant_id = _authorize_session_for_view(request, session_code)
        raw_path = str(request.query_params.get("path") or "")
        raw_expires = request.query_params.get("expires_in", 600)
        try:
            expires_in = int(raw_expires)
        except (TypeError, ValueError):
            raise serializers.ValidationError("expires_in 必须是整数") from None
        try:
            info = resolve_attachment_download_info(
                get_attachment_store(),
                scope_key=attachment_scope_key(
                    username=username, session_code=session_code, bk_biz_id=bk_biz_id, tenant_id=tenant_id
                ),
                path=raw_path,
                expires_in=expires_in,
                download_url_builder=lambda stored: build_monitor_file_download_url(
                    session_code, stored.path, bk_biz_id=bk_biz_id
                ),
            )
        except AttachmentNotFoundError as exc:
            raise NotFound(str(exc)) from None
        except AttachmentValidationError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(info)


class SessionPvFileContentView(AIWhaleViewMixin, APIView):
    def get(self, request, session_code: str):
        try:
            from hermes_core.whale import AttachmentValidationError

            from ai_agent.services.whale_capabilities import attachment_scope_key, get_attachment_store
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持会话文件能力") from None

        username, bk_biz_id, tenant_id = _authorize_session_for_view(request, session_code)
        raw_path = str(request.query_params.get("path") or "")
        try:
            stored = get_attachment_store().get(
                scope_key=attachment_scope_key(
                    username=username, session_code=session_code, bk_biz_id=bk_biz_id, tenant_id=tenant_id
                ),
                path=raw_path,
                include_content=True,
            )
        except AttachmentValidationError as exc:
            raise serializers.ValidationError(str(exc)) from None
        if stored is None:
            raise NotFound("请求的会话文件不存在或无权访问")

        is_safe_image = stored.mime_type in _INLINE_SAFE_IMAGE_MIMES
        content_type = stored.mime_type if is_safe_image else "application/octet-stream"
        disposition = "inline" if is_safe_image else "attachment"
        encoded_name = quote(stored.name)
        resp = HttpResponse(stored.content, content_type=content_type)
        resp["X-Content-Type-Options"] = "nosniff"
        resp["Cache-Control"] = "private, max-age=300"
        resp["Content-Disposition"] = f"{disposition}; filename*=UTF-8''{encoded_name}"
        return resp


class SessionLegacyUploadView(AIWhaleViewMixin, APIView):
    parser_classes = (MultiPartParser, FormParser, _RawBinaryUploadParser)

    def post(self, request, session_code: str, file_name: str):
        try:
            from hermes_core.whale import AttachmentValidationError, upload_legacy_session_file

            from ai_agent.services.whale_capabilities import (
                attachment_scope_key,
                build_monitor_file_download_url,
                get_attachment_store,
            )
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持会话文件能力") from None

        username, bk_biz_id, tenant_id = _authorize_session_for_view(request, session_code)
        if request.FILES:
            file_obj = request.FILES.get("file") or next(iter(request.FILES.values()))
            content = file_obj.read()
            mime_type = str(getattr(file_obj, "content_type", "") or "")
        elif isinstance(request.data, Mapping) and "_raw_bytes" in request.data:
            content = bytes(request.data.get("_raw_bytes") or b"")
            mime_type = str(request.data.get("_raw_mime_type") or request.META.get("CONTENT_TYPE", "") or "")
        else:
            content = bytes(request.body or b"")
            mime_type = str(request.META.get("CONTENT_TYPE", "") or "")
        try:
            payload = upload_legacy_session_file(
                get_attachment_store(),
                scope_key=attachment_scope_key(
                    username=username, session_code=session_code, bk_biz_id=bk_biz_id, tenant_id=tenant_id
                ),
                session_code=session_code,
                file_name=file_name,
                content=content,
                mime_type=mime_type,
                download_url_builder=lambda stored: build_monitor_file_download_url(
                    session_code, stored.path, bk_biz_id=bk_biz_id
                ),
            )
        except AttachmentValidationError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(payload)


class ChatSteerView(AIWhaleViewMixin, APIView):
    def post(self, request):
        if not agui_api.enabled() or getattr(settings, "AI_AGENT_BACKEND", "aidev") != "hermes":
            return JsonResponse(
                {
                    "result": False,
                    "code": "STEER_UNSUPPORTED",
                    "message": "当前环境未启用流式会话引导能力",
                    "data": None,
                },
                status=409,
            )
        try:
            from hermes_core.whale import (
                UNSET,
                SteerError,
                SteerRunEndedError,
                SteerValidationError,
                WhaleModelError,
                build_steer_http_accepted_envelope,
                build_steer_http_error_envelope,
                validate_requested_model,
                validate_steer_item,
            )

            from ai_agent.services.whale_capabilities import (
                get_steer_mailbox,
                list_monitor_llms,
                steer_scope_key,
            )
        except ImportError:
            return JsonResponse(
                {
                    "result": False,
                    "code": "STEER_UNSUPPORTED",
                    "message": "当前环境未启用流式会话引导能力",
                    "data": None,
                },
                status=409,
            )

        try:
            data = request.data if isinstance(request.data, Mapping) else {}
            session_code = str(data.get("session_code") or "").strip()
            if not session_code:
                raise SteerValidationError("session_code 不能为空")
            username, _, tenant_id = _authorize_session_for_view(request, session_code)
            effort = data.get("reasoning_effort") if "reasoning_effort" in data else UNSET
            steer_item = validate_steer_item(
                message_id=data.get("message_id"),
                content=data.get("input"),
                model=data.get("model", ""),
                reasoning_effort=effort,
                property_data=data.get("property"),
            )
            if steer_item.model:
                llms = list_monitor_llms(aidev_interface, username=username)
                try:
                    validate_requested_model(steer_item.model, available_llms=llms)
                except WhaleModelError as exc:
                    raise SteerValidationError(str(exc)) from exc
            if not ChatRun.is_active(session_code, username):
                raise SteerRunEndedError("当前运行已结束，无法接收引导消息")
            pub_status = get_steer_mailbox().publish(
                steer_scope_key(username=username, session_code=session_code, tenant_id=tenant_id),
                steer_item,
            )
            status_code, envelope = build_steer_http_accepted_envelope(
                session_code=session_code,
                message_id=steer_item.message_id,
                status=pub_status,
            )
            return JsonResponse(envelope, status=status_code)
        except SteerError as exc:
            status_code, envelope = build_steer_http_error_envelope(exc)
            return JsonResponse(envelope, status=status_code)

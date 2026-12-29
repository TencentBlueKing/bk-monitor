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
from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.parsers import BaseParser, FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from ai_agent.services import agui_api
from ai_agent.services.agui import ChatRun
from ai_agent.utils import get_request_username
from ai_whale.resources.resources import (
    BatchDeleteChatSessionResource,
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
    PingResource,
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


class AIWhaleLoginOnlyViewMixin:
    """Authenticated Whale endpoints that perform their own tenant/IAM/share authorization."""

    renderer_classes = (AIWhaleJSONRenderer,)

    def get_permissions(self):
        return []


class AgentViewSet(AIWhaleViewMixin, ResourceViewSet):
    resource_routes = [
        ResourceRoute("GET", GetAgentInfoResource, endpoint="info"),
        ResourceRoute("GET", PingResource, endpoint="ping"),
    ]


class SessionViewSet(AIWhaleViewMixin, ResourceViewSet):
    resource_routes = [
        ResourceRoute("POST", CreateChatSessionResource),
        ResourceRoute("GET", RetrieveChatSessionResource),
        ResourceRoute("GET", RetrieveChatSessionResource, pk_field="session_code"),
        ResourceRoute("PUT", UpdateChatSessionResource, pk_field="session_code"),
        ResourceRoute("DELETE", DestroyChatSessionResource, pk_field="session_code"),
        ResourceRoute("POST", RenameChatSessionResource, pk_field="session_code", endpoint="ai_rename"),
        ResourceRoute("POST", ForkChatSessionResource, pk_field="session_code", endpoint="fork"),
        ResourceRoute("POST", BatchDeleteChatSessionResource, endpoint="batch_delete"),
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
    def get(self, request, session_code: str):
        try:
            from hermes_core.whale import AttachmentValidationError, list_pv_files

            from ai_agent.services.whale_capabilities import (
                attachment_scope_key,
                build_monitor_file_download_url,
                get_attachment_store,
            )
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持会话文件能力") from None

        username, bk_biz_id, tenant_id = _authorize_session_for_view(request, session_code)
        raw_prefix = str(request.query_params.get("path") or request.query_params.get("prefix") or "")
        since = request.query_params.get("since") or None
        until = request.query_params.get("until") or None
        try:
            payload = list_pv_files(
                get_attachment_store(),
                scope_key=attachment_scope_key(
                    username=username, session_code=session_code, bk_biz_id=bk_biz_id, tenant_id=tenant_id
                ),
                path_prefix=raw_prefix,
                since=since,
                until=until,
                download_url_builder=lambda stored: build_monitor_file_download_url(
                    session_code, stored.path, bk_biz_id=bk_biz_id
                ),
            )
        except AttachmentValidationError as exc:
            raise serializers.ValidationError(str(exc)) from None
        # Pre-wrap envelope so MonitorJSONRenderer does not treat {count, results} as DRF list pagination.
        return Response({"result": True, "code": "success", "message": "OK", "data": payload})

    def delete(self, request, session_code: str):
        try:
            from hermes_core.whale import AttachmentValidationError, delete_pv_file

            from ai_agent.services.whale_capabilities import attachment_scope_key, get_attachment_store
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持会话文件能力") from None

        username, bk_biz_id, tenant_id = _authorize_session_for_view(request, session_code)
        raw_path = request.query_params.get("path") or (
            request.data.get("path") if isinstance(request.data, Mapping) else ""
        )
        try:
            result = delete_pv_file(
                get_attachment_store(),
                scope_key=attachment_scope_key(
                    username=username, session_code=session_code, bk_biz_id=bk_biz_id, tenant_id=tenant_id
                ),
                path=str(raw_path or ""),
            )
        except AttachmentValidationError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(result)


class SessionPvFileStatView(AIWhaleViewMixin, APIView):
    def get(self, request, session_code: str):
        try:
            from hermes_core.whale import AttachmentValidationError, stat_pv_file

            from ai_agent.services.whale_capabilities import (
                attachment_scope_key,
                build_monitor_file_download_url,
                get_attachment_store,
            )
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持会话文件能力") from None

        username, bk_biz_id, tenant_id = _authorize_session_for_view(request, session_code)
        raw_path = str(request.query_params.get("path") or "")
        try:
            payload = stat_pv_file(
                get_attachment_store(),
                scope_key=attachment_scope_key(
                    username=username, session_code=session_code, bk_biz_id=bk_biz_id, tenant_id=tenant_id
                ),
                path=raw_path,
                download_url_builder=lambda stored: build_monitor_file_download_url(
                    session_code, stored.path, bk_biz_id=bk_biz_id
                ),
            )
        except AttachmentValidationError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(payload)


class SessionPvFilePreviewView(AIWhaleViewMixin, APIView):
    def get(self, request, session_code: str):
        try:
            from hermes_core.whale import (
                DEFAULT_PREVIEW_MAX_BYTES,
                AttachmentNotFoundError,
                AttachmentNotPreviewableError,
                AttachmentValidationError,
                preview_pv_file,
            )

            from ai_agent.services.whale_capabilities import attachment_scope_key, get_attachment_store
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持会话文件能力") from None

        username, bk_biz_id, tenant_id = _authorize_session_for_view(request, session_code)
        raw_path = str(request.query_params.get("path") or "")
        raw_max = request.query_params.get("max_bytes", DEFAULT_PREVIEW_MAX_BYTES)
        try:
            preview = preview_pv_file(
                get_attachment_store(),
                scope_key=attachment_scope_key(
                    username=username, session_code=session_code, bk_biz_id=bk_biz_id, tenant_id=tenant_id
                ),
                path=raw_path,
                max_bytes=raw_max,
            )
        except AttachmentNotFoundError as exc:
            raise NotFound(str(exc)) from None
        except AttachmentNotPreviewableError as exc:
            return JsonResponse(
                {"result": False, "code": "UNSUPPORTED_MEDIA_TYPE", "message": str(exc), "data": None},
                status=415,
            )
        except AttachmentValidationError as exc:
            raise serializers.ValidationError(str(exc)) from None

        resp = HttpResponse(preview.text, content_type=preview.mime_type)
        resp["X-Truncated"] = "true" if preview.truncated else "false"
        resp["X-Content-Type-Options"] = "nosniff"
        resp["Cache-Control"] = "private, max-age=60"
        return resp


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


class SessionIsResumeView(AIWhaleViewMixin, APIView):
    def get(self, request, session_code: str):
        try:
            from hermes_core.whale import poll_is_resume_session

            from ai_agent.services.whale_capabilities import (
                current_request_ticket,
                get_interrupt_store,
                interrupt_scope_key,
            )
        except ImportError:
            return Response(False)

        username, _, tenant_id = _authorize_session_for_view(request, session_code)
        int_id = str(request.query_params.get("interrupt_id") or "").strip() or None
        ready = poll_is_resume_session(
            aidev_interface.api_client,
            store=get_interrupt_store(),
            scope_key=interrupt_scope_key(username=username, session_code=session_code, tenant_id=tenant_id),
            session_code=session_code,
            username=username,
            tenant_id=tenant_id,
            bk_ticket=current_request_ticket(),
            interrupt_id=int_id,
            platform_polling_enabled=bool(getattr(settings, "AI_WHALE_PLATFORM_APPROVAL_ENABLED", False)),
        )
        return Response(bool(ready))


class ShareSessionCreateView(AIWhaleViewMixin, APIView):
    def post(self, request):
        try:
            from hermes_core.whale import WhaleShareError, WhaleSharePermissionError

            from ai_agent.services.whale_capabilities import create_monitor_session_share
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持会话分享能力") from None

        data = request.data if isinstance(request.data, Mapping) else {}
        username = get_request_username()
        try:
            created = create_monitor_session_share(
                aidev_interface,
                session_code=str(data.get("session_code") or ""),
                content_ids=data.get("content_ids"),
                username=username,
                expired_at=data.get("expired_at"),
            )
        except WhaleSharePermissionError as exc:
            raise PermissionDenied(str(exc)) from None
        except WhaleShareError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(created)


class ShareSessionRetrieveView(AIWhaleLoginOnlyViewMixin, APIView):
    def get(self, request, share_token: str):
        try:
            from hermes_core.whale import (
                WhaleShareError,
                WhaleShareExpiredError,
                WhaleShareNotFoundError,
                WhaleSharePermissionError,
            )

            from ai_agent.services.whale_capabilities import retrieve_monitor_shared_session
        except ImportError:
            raise NotFound("当前环境不支持会话分享访问") from None

        username = get_request_username()
        try:
            payload = retrieve_monitor_shared_session(
                aidev_interface,
                share_token=share_token,
                viewer_username=username,
            )
        except WhaleSharePermissionError as exc:
            raise PermissionDenied(str(exc)) from None
        except WhaleShareExpiredError as exc:
            return JsonResponse(
                {"result": False, "code": "SHARE_EXPIRED", "message": str(exc), "data": None},
                status=410,
            )
        except (WhaleShareNotFoundError, WhaleShareError) as exc:
            raise NotFound(str(exc)) from None
        return Response(payload)


class ShareSessionPvFileDownloadUrlView(AIWhaleLoginOnlyViewMixin, APIView):
    def get(self, request, share_token: str):
        try:
            from hermes_core.whale import (
                AttachmentNotFoundError,
                AttachmentValidationError,
                WhaleShareExpiredError,
                WhaleShareNotFoundError,
                WhaleSharePermissionError,
            )

            from ai_agent.services.whale_capabilities import resolve_monitor_shared_download
        except ImportError:
            raise NotFound("当前环境不支持分享附件访问") from None

        username = get_request_username()
        raw_path = str(request.query_params.get("path") or "")
        raw_expires = request.query_params.get("expires_in", 600)
        try:
            expires_in = int(raw_expires)
        except (TypeError, ValueError):
            raise serializers.ValidationError("expires_in 必须是整数") from None
        try:
            info = resolve_monitor_shared_download(
                share_token=share_token,
                path=raw_path,
                viewer_username=username,
                expires_in=expires_in,
            )
        except WhaleSharePermissionError as exc:
            raise PermissionDenied(str(exc)) from None
        except WhaleShareExpiredError as exc:
            return JsonResponse(
                {"result": False, "code": "SHARE_ASSETS_EXPIRED", "message": str(exc), "data": None},
                status=410,
            )
        except (WhaleShareNotFoundError, AttachmentNotFoundError) as exc:
            raise NotFound(str(exc)) from None
        except AttachmentValidationError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(info)


class ShareSessionPvFileContentView(AIWhaleLoginOnlyViewMixin, APIView):
    def get(self, request, share_token: str):
        try:
            from hermes_core.whale import (
                AttachmentNotFoundError,
                AttachmentValidationError,
                WhaleShareExpiredError,
                WhaleShareNotFoundError,
                WhaleSharePermissionError,
            )

            from ai_agent.services.whale_capabilities import get_monitor_shared_attachment
        except ImportError:
            raise NotFound("当前环境不支持分享附件下载") from None

        username = get_request_username()
        raw_path = str(request.query_params.get("path") or "")
        try:
            stored = get_monitor_shared_attachment(
                share_token=share_token,
                path=raw_path,
                viewer_username=username,
            )
        except WhaleSharePermissionError as exc:
            raise PermissionDenied(str(exc)) from None
        except WhaleShareExpiredError as exc:
            return JsonResponse(
                {"result": False, "code": "SHARE_ASSETS_EXPIRED", "message": str(exc), "data": None},
                status=410,
            )
        except (WhaleShareNotFoundError, AttachmentNotFoundError) as exc:
            raise NotFound(str(exc)) from None
        except AttachmentValidationError as exc:
            raise serializers.ValidationError(str(exc)) from None

        is_safe_image = stored.mime_type in _INLINE_SAFE_IMAGE_MIMES
        content_type = stored.mime_type if is_safe_image else "application/octet-stream"
        disposition = "inline" if is_safe_image else "attachment"
        encoded_name = quote(stored.name)
        resp = HttpResponse(stored.content, content_type=content_type)
        resp["X-Content-Type-Options"] = "nosniff"
        resp["Cache-Control"] = "private, max-age=300"
        resp["Content-Disposition"] = f"{disposition}; filename*=UTF-8''{encoded_name}"
        return resp


class UserOperationView(AIWhaleViewMixin, APIView):
    def post(self, request):
        try:
            from hermes_core.whale import (
                WhaleFlowError,
                WhaleFlowNotFoundError,
                WhaleFlowPermissionError,
                WhaleInterruptError,
                WhaleInterruptPermissionError,
                dispatch_user_operation,
            )

            from ai_agent.services.whale_capabilities import (
                current_request_ticket,
                get_flow_binding_store,
                get_interrupt_store,
                interrupt_scope_key,
            )
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持 user_operation") from None

        data = request.data if isinstance(request.data, Mapping) else {}
        session_code = str(data.get("session_code") or "").strip()
        if not session_code:
            raise serializers.ValidationError("session_code 不能为空")
        username, _, tenant_id = _authorize_session_for_view(request, session_code)
        operation = str(data.get("operation") or "").strip()
        payload = data.get("payload")
        flow_store = get_flow_binding_store()

        try:
            res = dispatch_user_operation(
                aidev_interface.api_client,
                session_code=session_code,
                operation=operation,
                payload=payload,
                username=username,
                tenant_id=tenant_id,
                bk_ticket=current_request_ticket(),
                request_id=str(data.get("request_id") or ""),
                verify_flow_task=lambda s_code, t_id, actor: flow_store.verify_task_access(
                    task_id=t_id,
                    username=actor,
                    tenant_id=tenant_id,
                    expected_session_code=s_code,
                ),
                interrupt_store=get_interrupt_store(),
                interrupt_scope_key=interrupt_scope_key(
                    username=username, session_code=session_code, tenant_id=tenant_id
                ),
                forward_to_platform=bool(getattr(settings, "AI_WHALE_PLATFORM_USER_OPERATION_ENABLED", True)),
            )
            if operation in {"flow_node_retry", "flow_node_skip"} and isinstance(payload, Mapping):
                flow_store.mark_resume_pending(
                    tenant_id=tenant_id,
                    session_code=session_code,
                    task_id=str(payload.get("task_id") or ""),
                    resume_action=operation,
                    node_id=str(payload.get("node_id") or ""),
                )
        except (WhaleInterruptPermissionError, WhaleFlowPermissionError) as exc:
            raise PermissionDenied(str(exc)) from None
        except WhaleFlowNotFoundError as exc:
            raise NotFound(str(exc)) from None
        except (WhaleInterruptError, WhaleFlowError) as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(res)


class FlowAgentStartView(AIWhaleViewMixin, APIView):
    def post(self, request):
        try:
            from hermes_core.whale import WhaleFlowError, WhaleFlowPermissionError, start_flow_agent_task

            from ai_agent.services.whale_capabilities import current_request_ticket, get_flow_binding_store
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持流程智能体") from None

        data = request.data if isinstance(request.data, Mapping) else {}
        session_code = str(data.get("session_code") or "").strip()
        if not session_code:
            raise serializers.ValidationError("session_code 不能为空")
        username, _, tenant_id = _authorize_session_for_view(request, session_code)
        try:
            started = start_flow_agent_task(
                aidev_interface.api_client,
                binding_store=get_flow_binding_store(),
                session_code=session_code,
                username=username,
                tenant_id=tenant_id,
                bk_ticket=current_request_ticket(),
                params=data,
            )
        except WhaleFlowPermissionError as exc:
            raise PermissionDenied(str(exc)) from None
        except WhaleFlowError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(started)


class FlowAgentTaskInfoView(AIWhaleViewMixin, APIView):
    def get(self, request, task_id: str):
        try:
            from hermes_core.whale import (
                WhaleFlowError,
                WhaleFlowNotFoundError,
                WhaleFlowPermissionError,
                get_flow_agent_task_info,
            )

            from ai_agent.services.whale_capabilities import (
                current_request_tenant_id,
                current_request_ticket,
                get_flow_binding_store,
            )
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持流程智能体") from None

        username = get_request_username()
        tenant_id = current_request_tenant_id()
        try:
            info = get_flow_agent_task_info(
                aidev_interface.api_client,
                binding_store=get_flow_binding_store(),
                task_id=task_id,
                username=username,
                tenant_id=tenant_id,
                bk_ticket=current_request_ticket(),
                authorize_session=lambda code, actor: aidev_interface.retrieve_owned_chat_session(
                    code, username=actor, access_only=agui_api.enabled()
                ),
            )
        except WhaleFlowPermissionError as exc:
            raise PermissionDenied(str(exc)) from None
        except WhaleFlowNotFoundError as exc:
            raise NotFound(str(exc)) from None
        except WhaleFlowError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(info)


class FlowAgentTaskNodeInfoView(AIWhaleViewMixin, APIView):
    def get(self, request, task_id: str, node_id: str):
        try:
            from hermes_core.whale import (
                WhaleFlowError,
                WhaleFlowNotFoundError,
                WhaleFlowPermissionError,
                get_flow_agent_task_node_info,
            )

            from ai_agent.services.whale_capabilities import (
                current_request_tenant_id,
                current_request_ticket,
                get_flow_binding_store,
            )
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持流程智能体") from None

        username = get_request_username()
        tenant_id = current_request_tenant_id()
        try:
            info = get_flow_agent_task_node_info(
                aidev_interface.api_client,
                binding_store=get_flow_binding_store(),
                task_id=task_id,
                node_id=node_id,
                username=username,
                tenant_id=tenant_id,
                bk_ticket=current_request_ticket(),
                authorize_session=lambda code, actor: aidev_interface.retrieve_owned_chat_session(
                    code, username=actor, access_only=agui_api.enabled()
                ),
            )
        except WhaleFlowPermissionError as exc:
            raise PermissionDenied(str(exc)) from None
        except WhaleFlowNotFoundError as exc:
            raise NotFound(str(exc)) from None
        except WhaleFlowError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(info)


class FlowAgentControlView(AIWhaleViewMixin, APIView):
    action_name: str = ""

    def post(self, request):
        try:
            from hermes_core.whale import (
                WhaleFlowError,
                WhaleFlowNotFoundError,
                WhaleFlowPermissionError,
                control_flow_agent_task,
            )

            from ai_agent.services.whale_capabilities import (
                current_request_tenant_id,
                current_request_ticket,
                get_flow_binding_store,
            )
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持流程智能体") from None

        data = request.data if isinstance(request.data, Mapping) else {}
        task_id = str(data.get("task_id") or "").strip()
        session_code = str(data.get("session_code") or "").strip()
        username = get_request_username()
        tenant_id = current_request_tenant_id()
        try:
            res = control_flow_agent_task(
                aidev_interface.api_client,
                binding_store=get_flow_binding_store(),
                action=self.action_name,
                task_id=task_id,
                session_code=session_code,
                username=username,
                tenant_id=tenant_id,
                bk_ticket=current_request_ticket(),
                extra_params=data,
                authorize_session=lambda code, actor: aidev_interface.retrieve_owned_chat_session(
                    code, username=actor, access_only=agui_api.enabled()
                ),
            )
        except WhaleFlowPermissionError as exc:
            raise PermissionDenied(str(exc)) from None
        except WhaleFlowNotFoundError as exc:
            raise NotFound(str(exc)) from None
        except WhaleFlowError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(res)


class FlowAgentStopView(FlowAgentControlView):
    action_name = "stop"


class FlowAgentPauseView(FlowAgentControlView):
    action_name = "pause"


class FlowAgentResumeView(FlowAgentControlView):
    action_name = "resume"


class FlowAgentNodeActionStreamView(AIWhaleViewMixin, APIView):
    action_name: str = ""

    def post(self, request, session_code: str, node_id: str):
        try:
            from hermes_core.whale import (
                WhaleFlowError,
                WhaleFlowNotFoundError,
                WhaleFlowPermissionError,
                trigger_and_stream_flow_node_action,
            )

            from ai_agent.services.whale_capabilities import current_request_ticket, get_flow_binding_store
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持流程智能体") from None

        username, _, tenant_id = _authorize_session_for_view(request, session_code)
        data = request.data if isinstance(request.data, Mapping) else {}
        try:
            gen = trigger_and_stream_flow_node_action(
                aidev_interface.api_client,
                binding_store=get_flow_binding_store(),
                session_code=session_code,
                node_id=node_id,
                action=self.action_name,
                username=username,
                tenant_id=tenant_id,
                bk_ticket=current_request_ticket(),
                payload=data,
            )
        except WhaleFlowPermissionError as exc:
            raise PermissionDenied(str(exc)) from None
        except WhaleFlowNotFoundError as exc:
            raise NotFound(str(exc)) from None
        except WhaleFlowError as exc:
            raise serializers.ValidationError(str(exc)) from None

        resp = StreamingHttpResponse(gen, content_type="text/event-stream")
        resp["Cache-Control"] = "no-cache"
        resp["X-Accel-Buffering"] = "no"
        return resp


class FlowAgentNodeRetryView(FlowAgentNodeActionStreamView):
    action_name = "retry"


class FlowAgentNodeSkipView(FlowAgentNodeActionStreamView):
    action_name = "skip"


class AgentAccessStatusView(AIWhaleLoginOnlyViewMixin, APIView):
    def get(self, request):
        try:
            from hermes_core.whale import WhaleAccessError

            from ai_agent.services.whale_capabilities import get_monitor_agent_access_status
        except ImportError:
            return Response({"status": "authorized", "apply_url": None, "reject_reason": ""})

        username = get_request_username()
        try:
            payload = get_monitor_agent_access_status(
                aidev_interface,
                username=username,
            )
        except WhaleAccessError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(payload)


class AgentAccessApplyView(AIWhaleLoginOnlyViewMixin, APIView):
    def post(self, request):
        try:
            from hermes_core.whale import WhaleAccessError

            from ai_agent.services.whale_capabilities import apply_monitor_agent_access
        except ImportError:
            raise serializers.ValidationError("当前环境不支持自助权限申请") from None

        data = request.data if isinstance(request.data, Mapping) else {}
        username = get_request_username()
        try:
            payload = apply_monitor_agent_access(
                aidev_interface,
                username=username,
                reason=str(data.get("reason") or ""),
            )
        except WhaleAccessError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(payload)


class AgentVersionView(AIWhaleLoginOnlyViewMixin, APIView):
    def get(self, request):
        try:
            from ai_agent.services.whale_capabilities import get_monitor_agent_version

            return Response(get_monitor_agent_version())
        except ImportError:
            return Response({"version": str(getattr(settings, "VERSION", "") or "")})


class ChatGroupView(AIWhaleViewMixin, APIView):
    def post(self, request):
        try:
            from hermes_core.whale import WhaleChatGroupError

            from ai_agent.services.whale_capabilities import create_monitor_chat_group
        except ImportError:
            raise serializers.ValidationError("当前环境不支持一键拉群能力") from None

        data = request.data if isinstance(request.data, Mapping) else {}
        username = get_request_username()
        try:
            created = create_monitor_chat_group(
                aidev_interface,
                username=username,
                data=data,
            )
        except WhaleChatGroupError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response(created)

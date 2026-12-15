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

from ai_whale.resources.resources import (
    GetAgentInfoResource,
    CreateChatSessionResource,
    RetrieveChatSessionResource,
    DestroyChatSessionResource,
    UpdateChatSessionContentResource,
    CreateChatSessionContentResource,
    GetChatSessionContentsResource,
    DestroyChatSessionContentResource,
    CreateChatCompletionResource,
    CreatePromptSuggestionsResource,
    BatchDeleteSessionContentResource,
    UpdateChatSessionResource,
    RenameChatSessionResource,
    CreateFeedbackResource,
    GetFeedbackReasonsResource,
    GetMCPAccessTokenResource,
    StopSessionContentResource,
)
from bkmonitor.iam import ActionEnum
from bkmonitor.iam.drf import BusinessActionPermission
from bkmonitor.views.renderers import MonitorJSONRenderer
from core.drf_resource.viewsets import ResourceRoute, ResourceViewSet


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

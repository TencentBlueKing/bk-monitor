"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from ai_whale.utils import get_agent_code_by_scenario_route
from core.drf_resource import Resource
from rest_framework import serializers
import logging
from django.conf import settings
from ai_agent.utils import get_request_username
from ai_agent.core.aidev_interface import AIDevInterface
from ai_agent.services.metrics_reporter import (
    ai_metrics_decorator,
    AIMetricsReporter,
    extract_command_from_request,
    extract_agent_code_from_request,
    ai_enhanced_streaming_metrics,
)
from ai_agent.core.custom_config_manager import get_mcp_access_token
from ai_agent.services import agui_api
from ai_agent.services.agui import ChatRun
from ai_whale.resources.session_serializers import SessionContentSerializer, UpdateSessionContentSerializer
from core.prometheus import metrics
from blueapps.utils.request_provider import get_local_request

logger = logging.getLogger("ai_whale")

metrics_reporter = AIMetricsReporter(
    requests_total=metrics.AI_AGENTS_REQUESTS_TOTAL, requests_cost=metrics.AI_AGENTS_REQUESTS_COST_SECONDS
)
aidev_interface = AIDevInterface(
    app_code=settings.AIDEV_AGENT_APP_CODE,
    app_secret=settings.AIDEV_AGENT_APP_SECRET,
    metrics_reporter=metrics_reporter,
)


# -------------------- 会话管理 -------------------- #


class CreateChatSessionResource(Resource):
    """
    创建会话
    """

    class RequestSerializer(serializers.Serializer):
        session_code = serializers.CharField(label="会话代码", required=True)
        session_name = serializers.CharField(label="会话名称", required=True)
        is_temporary = serializers.BooleanField(label="是否是临时会话", required=False, default=False)
        agent_code = serializers.CharField(label="Agent代码", required=False, default=settings.AIDEV_AGENT_APP_CODE)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        session_code = validated_request_data.get("session_code")
        session_name = validated_request_data.get("session_name")
        is_temporary = validated_request_data.get("is_temporary", False)
        username = get_request_username()
        logger.info(
            "CreateChatSessionResource: try to create session with session_code->[%s], session_name->[%s], "
            "is_temporary->[%s]",
            session_code,
            session_name,
            is_temporary,
        )
        session_res = aidev_interface.create_chat_session(params=validated_request_data, username=username)
        result = agui_api.response_data(session_res)
        _register_web_session_binding(session_code, username=username, validated_request_data=validated_request_data)
        return result


class RetrieveChatSessionResource(Resource):
    """
    获取会话详情
    """

    class RequestSerializer(serializers.Serializer):
        session_code = serializers.CharField(label="会话代码", required=False, default=None)
        page = serializers.IntegerField(required=False, min_value=1)
        page_size = serializers.IntegerField(required=False, min_value=1, max_value=100)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        session_code = validated_request_data.get("session_code", None)
        username = get_request_username()

        logger.info("RetrieveChatSessionResource: try to retrieve session with session_code->[%s]", session_code)

        if session_code:  # 若指定session_code,则拉取单个会话详情
            logger.info("RetrieveChatSessionResource: try to retrieve session with session_code->[%s]", session_code)
            res = aidev_interface.retrieve_owned_chat_session(session_code=session_code, username=username)
        else:  # 当前仅支持拉取主Agent的历史会话
            logger.info("RetrieveChatSessionResource: try to list user sessions,username->[%s]", username)
            pagination = {
                key: validated_request_data[key] for key in ("page", "page_size") if key in validated_request_data
            }
            res = aidev_interface.list_chat_sessions(username=username, **pagination)
        result = agui_api.response_data(res)
        if agui_api.enabled() and not session_code:
            if isinstance(result, dict) and isinstance(result.get("results"), list):
                if not pagination:
                    return result["results"]
            elif not isinstance(result, list):
                raise RuntimeError("平台返回了无效会话列表")
        return result


class DestroyChatSessionResource(Resource):
    """
    删除会话
    """

    class RequestSerializer(serializers.Serializer):
        session_code = serializers.CharField(label="会话代码", required=True)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        session_code = validated_request_data.get("session_code")
        logger.info("DestroyChatSessionResource: try to destroy session with session_code->[%s]", session_code)
        return agui_api.response_data(
            aidev_interface.destroy_chat_session(session_code=session_code, username=get_request_username())
        )


class UpdateChatSessionResource(Resource):
    """
    修改会话
    """

    class RequestSerializer(serializers.Serializer):
        session_code = serializers.CharField(label="会话代码", required=True)
        session_name = serializers.CharField(label="会话名称", required=False)
        model = serializers.CharField(label="模型名称", required=False)
        role_info = serializers.DictField(label="角色信息", required=False)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        session_code = validated_request_data.get("session_code")
        logger.info("UpdateChatSessionResource: try to modify session with session_code->[%s]", session_code)
        return agui_api.response_data(
            aidev_interface.update_chat_session(
                session_code=session_code, params=validated_request_data, username=get_request_username()
            )
        )


class RenameChatSessionResource(Resource):
    """
    AI智能总结会话标题
    """

    class RequestSerializer(serializers.Serializer):
        session_code = serializers.CharField(label="会话代码", required=True)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        session_code = validated_request_data.get("session_code")
        logger.info("RenameChatSessionResource: try to rename session->[%s]", session_code)

        username = get_request_username()
        if settings.ENABLE_AI_RENAME:
            return agui_api.response_data(
                aidev_interface.rename_chat_session(session_code=session_code, username=username)
            )
        return agui_api.response_data(
            aidev_interface.rename_chat_session_by_user_question(session_code=session_code, username=username)
        )


class GetFeedbackReasonsResource(Resource):
    """
    获取反馈原因列表
    """

    class RequestSerializer(serializers.Serializer):
        rate = serializers.IntegerField(label="评分", required=True)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        return agui_api.response_data(aidev_interface.get_feedback_reasons(params=validated_request_data))


class CreateFeedbackResource(Resource):
    """
    创建会话内容反馈
    """

    class RequestSerializer(serializers.Serializer):
        comment = serializers.CharField(label="评论内容", required=False, allow_blank=True, default="")
        labels = serializers.ListField(label="标签", required=False, allow_empty=True, default=[])
        rate = serializers.IntegerField(label="评分", required=True)
        session_code = serializers.CharField(label="会话代码", required=True)
        session_content_ids = serializers.ListField(label="会话内容ID", required=False)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        session_code = validated_request_data.get("session_code")
        rate = validated_request_data.get("rate")
        username = get_request_username()
        logger.info(
            "CreateFeedbackResource: try to create feedback with session_code->[%s], rate->[%s], username->[%s]",
            session_code,
            rate,
            username,
        )
        return agui_api.response_data(
            aidev_interface.create_chat_session_feedback(params=validated_request_data, username=username)
        )


# -------------------- 会话内容管理 -------------------- #
class CreateChatSessionContentResource(Resource):
    """
    创建会话内容
    """

    class RequestSerializer(SessionContentSerializer):
        pass

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter, extract_command_func=extract_command_from_request)
    def perform_request(self, validated_request_data):
        session_code = validated_request_data.get("session_code")
        role = validated_request_data.get("role")
        if role == "hidden-role":  # TODO: 避免前端二次插入,临时逻辑
            logger.info(
                "CreateChatSessionContentResource: trying to add system prompt,nothing will do,session_code->[%s]",
                session_code,
            )
            return True

        username = get_request_username()
        session_resp = aidev_interface.retrieve_owned_chat_session(session_code, username=username, access_only=False)
        is_temp = bool(((session_resp or {}).get("data") or {}).get("is_temporary", False))
        web_pending = _claim_web_pending_for_user_message(
            session_code,
            role=role,
            username=username,
            validated_request_data=validated_request_data,
            is_temporary=is_temp,
        )
        try:
            response = aidev_interface.create_chat_session_content(params=validated_request_data, username=username)
            data = agui_api.response_data(response)
            if web_pending is not None:
                _bind_web_pending_from_response(session_code, web_pending, data, validated_request_data)
            return data
        except Exception:
            if web_pending is not None:
                _release_web_pending(session_code, web_pending)
            raise


def _request_bk_biz_id(validated_request_data=None):
    if isinstance(validated_request_data, dict) and validated_request_data.get("bk_biz_id") is not None:
        return validated_request_data.get("bk_biz_id")
    request = get_local_request()
    if request is None:
        return None
    for candidate in (
        getattr(request, "biz_id", None),
        request.GET.get("bk_biz_id") if hasattr(request, "GET") else None,
        request.data.get("bk_biz_id") if isinstance(getattr(request, "data", None), dict) else None,
    ):
        if candidate is not None and str(candidate) != "":
            return candidate
    return None


def _request_tenant_id() -> str:
    from constants.common import DEFAULT_TENANT_ID

    request = get_local_request()
    user = getattr(request, "user", None) if request is not None else None
    tenant = str(getattr(user, "tenant_id", "") or "").strip()
    if tenant:
        return tenant
    if request is not None and getattr(settings, "ENABLE_MULTI_TENANT_MODE", False):
        return str(request.META.get("HTTP_X_BK_TENANT_ID") or "").strip()
    return DEFAULT_TENANT_ID


def _coordination_biz_id(session_code: str, validated_request_data=None) -> int | None:
    from ai_whale.mcp.contracts import extract_biz_id_from_session_code
    from ai_whale.mcp.settings import parse_strict_biz_id

    parsed = parse_strict_biz_id(_request_bk_biz_id(validated_request_data))
    if parsed is not None:
        return parsed
    return extract_biz_id_from_session_code(session_code)


def _should_coordinate_web(session_code: str, username: str, tenant_id: str) -> bool:
    from ai_whale.mcp.coordination import WhaleSessionCoordinator
    from ai_whale.mcp.settings import anywhere_enabled, is_pilot_user

    if not anywhere_enabled() or not username or not tenant_id:
        return False
    if is_pilot_user(username, tenant_id):
        return True
    return WhaleSessionCoordinator.has_binding(session_code)


def _register_web_session_binding(session_code: str, *, username: str, validated_request_data=None) -> None:
    from ai_whale.mcp.coordination import WhaleSessionCoordinator
    from ai_whale.mcp.settings import anywhere_enabled, is_pilot_user
    from ai_whale.models import WhaleSessionBinding

    if not anywhere_enabled() or (validated_request_data or {}).get("is_temporary", False):
        return
    bk_biz_id = _coordination_biz_id(session_code, validated_request_data)
    tenant_id = _request_tenant_id()
    if bk_biz_id is None or not tenant_id or not username:
        return
    if not is_pilot_user(username, tenant_id):
        return
    WhaleSessionCoordinator.register_session_binding(
        tenant_id=tenant_id,
        username=username,
        bk_biz_id=bk_biz_id,
        session_code=session_code,
        source=WhaleSessionBinding.SOURCE_WEB,
    )


def _claim_web_pending_for_user_message(
    session_code: str,
    *,
    role: str,
    username: str,
    validated_request_data=None,
    is_temporary: bool = False,
):
    from ai_whale.mcp.coordination import WhaleSessionCoordinator
    from ai_whale.mcp.settings import is_pilot_user

    tenant_id = _request_tenant_id()
    if not _should_coordinate_web(session_code, username, tenant_id):
        return None
    if is_temporary:
        return None
    if role != "user" or not agui_api.enabled():
        WhaleSessionCoordinator.assert_session_writable(
            tenant_id=tenant_id, username=username, session_code=session_code
        )
        return None

    bk_biz_id = _coordination_biz_id(session_code, validated_request_data)
    if bk_biz_id is None:
        WhaleSessionCoordinator.assert_session_writable(
            tenant_id=tenant_id, username=username, session_code=session_code
        )
        return None
    prop = validated_request_data.get("property") if isinstance(validated_request_data, dict) else {}
    prop = prop if isinstance(prop, dict) else {}
    builtin = prop.get("builtin_property") if isinstance(prop.get("builtin_property"), dict) else {}
    turn_id = str(prop.get("turn_id") or "")
    message_id = str(builtin.get("message_id") or "")
    return WhaleSessionCoordinator.claim_web_pending(
        tenant_id=tenant_id,
        username=username,
        bk_biz_id=bk_biz_id,
        session_code=session_code,
        turn_id=turn_id,
        message_id=message_id,
        allow_create_binding=is_pilot_user(username, tenant_id),
    )


def _bind_web_pending_from_response(session_code: str, lease_info, response_data, validated_request_data) -> None:
    from ai_whale.mcp.coordination import WhaleSessionCoordinator

    lease_token, generation = lease_info
    req_prop = (validated_request_data.get("property") or {}) if isinstance(validated_request_data, dict) else {}
    req_builtin = (req_prop.get("builtin_property") or {}) if isinstance(req_prop, dict) else {}
    resp_prop = (response_data.get("property") or {}) if isinstance(response_data, dict) else {}
    resp_builtin = (resp_prop.get("builtin_property") or {}) if isinstance(resp_prop, dict) else {}
    turn_id = str(resp_prop.get("turn_id") or req_prop.get("turn_id") or "")
    client_msg_id = str(req_builtin.get("message_id") or resp_builtin.get("message_id") or "")
    db_msg_id = str(response_data.get("id") or "") if isinstance(response_data, dict) else ""
    combined_id = "|".join(dict.fromkeys(mid for mid in (client_msg_id, db_msg_id) if mid))
    WhaleSessionCoordinator.bind_web_pending_message(
        session_code=session_code,
        lease_token=lease_token,
        generation=generation,
        turn_id=turn_id,
        message_id=combined_id,
    )


def _release_web_pending(session_code: str, lease_info) -> None:
    from ai_whale.mcp.coordination import WhaleSessionCoordinator

    lease_token, generation = lease_info
    WhaleSessionCoordinator.release_web_turn(
        session_code=session_code,
        lease_token=lease_token,
        generation=generation,
    )


def _upgrade_web_completion_run(
    session_code: str,
    *,
    username: str,
    message_id=None,
    validated_request_data=None,
    is_temporary: bool = False,
):
    from ai_whale.mcp.coordination import WhaleSessionCoordinator
    from ai_whale.mcp.settings import is_pilot_user

    tenant_id = _request_tenant_id()
    if is_temporary or not _should_coordinate_web(session_code, username, tenant_id):
        return None
    bk_biz_id = _coordination_biz_id(session_code, validated_request_data)
    if bk_biz_id is None:
        return None
    return WhaleSessionCoordinator.upgrade_web_running(
        tenant_id=tenant_id,
        username=username,
        bk_biz_id=bk_biz_id,
        session_code=session_code,
        message_id=str(message_id or ""),
        allow_create_binding=is_pilot_user(username, tenant_id),
    )


class GetChatSessionContentsResource(Resource):
    """
    查询会话内容列表
    """

    class RequestSerializer(serializers.Serializer):
        session_code = serializers.CharField(label="会话代码", required=True)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        session_code = validated_request_data.get("session_code")
        username = get_request_username()
        bk_biz_id = _request_bk_biz_id(validated_request_data)
        logger.info("GetChatSessionContentResource: try to get content with session_code->[%s]", session_code)
        aidev_interface.retrieve_owned_chat_session(session_code, username=username, access_only=agui_api.enabled())
        if agui_api.enabled():
            records = list(aidev_interface.iter_chat_session_contents(session_code, username=username))
            return agui_api.frontend_history(
                {"data": records},
                session_code=session_code,
                username=username,
                bk_biz_id=bk_biz_id,
            )
        return aidev_interface.get_chat_session_contents(session_code=session_code, username=username)


class CreatePromptSuggestionsResource(Resource):
    """Generate suggestions from a completed, owned session."""

    class RequestSerializer(serializers.Serializer):
        session_code = serializers.CharField(label="会话代码", max_length=255)

    def perform_request(self, validated_request_data):
        from ai_agent.services.prompt_suggestions import suggest_for_session

        username = get_request_username()
        session_code = validated_request_data["session_code"]
        aidev_interface.retrieve_owned_chat_session(session_code, username=username, access_only=agui_api.enabled())
        if getattr(settings, "AI_AGENT_BACKEND", "aidev") != "hermes":
            return {"suggestions": []}
        return {
            "suggestions": suggest_for_session(
                aidev_interface,
                session_code=session_code,
                username=username,
                agent_code=get_agent_code_by_scenario_route(),
            )
        }


class DestroyChatSessionContentResource(Resource):
    """
    删除单条会话内容(根据id)
    """

    class RequestSerializer(serializers.Serializer):
        id = serializers.CharField(label="内容ID", required=True)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        id = validated_request_data.get("id")
        logger.info("DestroyChatSessionContentResource: try to delete content,id->[%s]", id)
        return agui_api.response_data(
            aidev_interface.destroy_chat_session_content(id=id, username=get_request_username())
        )


class BatchDeleteSessionContentResource(Resource):
    """
    批量删除对话(根据id列表)
    """

    class RequestSerializer(serializers.Serializer):
        ids = serializers.ListField(label="内容ID列表", required=True)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        logger.info(
            "BatchDeleteSessionContentResource: try to batch delete content with params->[%s]", validated_request_data
        )
        return agui_api.response_data(
            aidev_interface.batch_delete_session_contents(
                params=validated_request_data, username=get_request_username()
            )
        )


class UpdateChatSessionContentResource(Resource):
    """
    更新单条会话内容(根据id)
    """

    class RequestSerializer(UpdateSessionContentSerializer):
        pass

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        session_code = validated_request_data.get("session_code")
        username = get_request_username()
        logger.info("UpdateChatSessionContentResource: try to update content with session_code->[%s]", session_code)
        tenant_id = _request_tenant_id()
        if session_code and _should_coordinate_web(session_code, username, tenant_id):
            from ai_whale.mcp.coordination import WhaleSessionCoordinator

            WhaleSessionCoordinator.assert_session_writable(
                tenant_id=tenant_id, username=username, session_code=session_code
            )
        return agui_api.response_data(
            aidev_interface.update_chat_session_content(params=validated_request_data, username=username)
        )


# -------------------- Agent管理 -------------------- #


class GetAgentInfoResource(Resource):
    """
    获取Agent信息
    """

    class RequestSerializer(serializers.Serializer):
        agent_code = serializers.CharField(label="Agent代码", required=False, default=settings.AIDEV_AGENT_APP_CODE)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter, extract_agent_code_func=extract_agent_code_from_request)
    def perform_request(self, validated_request_data):
        agent_code = validated_request_data.get("agent_code")
        logger.info("GetAgentInfoResource: try to get agent info with agent_code->[%s]", agent_code)
        return agui_api.response_data(aidev_interface.get_agent_info(agent_code=agent_code))


# -------------------- 对话交互 -------------------- #


class CreateChatCompletionResource(Resource):
    """
    创建模型对话 流式
    """

    class RequestSerializer(serializers.Serializer):
        session_code = serializers.CharField(label="会话代码", required=True)
        execute_kwargs = serializers.DictField(label="执行参数", required=True)
        agent_code = serializers.CharField(label="Agent代码", required=False, default=settings.AIDEV_AGENT_APP_CODE)
        messageId = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=255)

    @ai_enhanced_streaming_metrics(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        session_code = validated_request_data.get("session_code")
        execute_kwargs = validated_request_data["execute_kwargs"]
        username = get_request_username()

        agent_code = get_agent_code_by_scenario_route()
        switch_agent_by_scene = False
        if (
            agent_code != settings.AIDEV_AGENT_APP_CODE
        ):  # 若根据请求场景获取到的Agent Code与默认Agent Code不一致,则切换Agent
            logger.info("CreateChatCompletionResource: scenario route agent code->[%s],switch it", agent_code)
            switch_agent_by_scene = True

        logger.info(
            "CreateChatCompletionResource: try to create chat completion with session_code->[%s], agent_code->[%s]",
            session_code,
            agent_code,
        )
        history, run = None, None
        bk_biz_id = _request_bk_biz_id(validated_request_data)
        if agui_api.enabled() and execute_kwargs.get("stream", False):
            if getattr(settings, "AI_AGENT_BACKEND", "aidev") != "hermes":
                raise serializers.ValidationError("AG-UI 会话模式需要选择 Hermes 执行内核")
            session_resp = aidev_interface.retrieve_owned_chat_session(
                session_code, username=username, access_only=False
            )
            is_temp = bool(((session_resp or {}).get("data") or {}).get("is_temporary", False))
            coordinated_run = _upgrade_web_completion_run(
                session_code,
                username=username,
                message_id=validated_request_data.get("messageId"),
                validated_request_data=validated_request_data,
                is_temporary=is_temp,
            )
            try:
                history, run = agui_api.prepare_history(
                    aidev_interface,
                    session_code,
                    username,
                    validated_request_data.get("messageId"),
                    bk_biz_id=bk_biz_id,
                    run=coordinated_run,
                )
            except Exception as error:
                if coordinated_run is not None:
                    coordinated_run.close()
                if isinstance(error, ValueError):
                    raise serializers.ValidationError(str(error)) from None
                raise
        elif _should_coordinate_web(session_code, username, _request_tenant_id()):
            from ai_whale.mcp.coordination import WhaleSessionCoordinator

            WhaleSessionCoordinator.assert_session_writable(
                tenant_id=_request_tenant_id(), username=username, session_code=session_code
            )
        try:
            return aidev_interface.create_chat_completion(
                session_code=session_code,
                execute_kwargs=execute_kwargs,
                agent_code=agent_code,
                username=username,
                temperature=settings.AIDEV_AGENT_LLM_DEFAULT_TEMPERATURE,
                switch_agent_by_scene=switch_agent_by_scene,
                agui_history=history,
                agui_run=run,
                bk_biz_id=bk_biz_id,
            )
        except Exception:
            if run is not None:
                run.close()
            raise


class StopSessionContentResource(Resource):
    class RequestSerializer(serializers.Serializer):
        session_code = serializers.CharField(max_length=64)

    def perform_request(self, validated_request_data):
        if not agui_api.enabled():
            raise serializers.ValidationError("当前未启用 AG-UI 会话模式")
        session_code, username = validated_request_data["session_code"], get_request_username()
        # The cache key includes the authenticated user. Other users cannot stop
        # this run by supplying its session code or a username in the request.
        stopped = ChatRun.stop(session_code, username)
        from ai_whale.mcp.settings import anywhere_enabled

        if anywhere_enabled():
            from ai_whale.mcp.coordination import WhaleSessionCoordinator

            tenant_id = _request_tenant_id()
            if tenant_id:
                stopped = (
                    WhaleSessionCoordinator.stop_session_turn(
                        tenant_id=tenant_id,
                        username=username,
                        session_code=session_code,
                        web_only=True,
                    )
                    or stopped
                )
        return {"stopped": stopped}


# -------------------- 凭证管理 -------------------- #
class GetMCPAccessTokenResource(Resource):
    """
    获取MCP AccessToken
    """

    def perform_request(self, validated_request_data):
        request = get_local_request()
        username = get_request_username()
        logger.info("GetMCPAccessTokenResource: try to get mcp access token, username->[%s]", username)
        return {"access_token": get_mcp_access_token(request=request)}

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
from uuid import uuid4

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
        return agui_api.response_data(session_res)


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
        if session_code and isinstance(result, dict):
            try:
                from ai_agent.services.whale_capabilities import get_session_pref_store, session_pref_scope_key

                result = get_session_pref_store().overlay_session(
                    session_pref_scope_key(username=username, session_code=session_code),
                    result,
                )
            except Exception:
                pass
        try:
            from hermes_core.whale import overlay_session_running_status

            from ai_agent.services.whale_capabilities import is_monitor_session_streaming

            result = overlay_session_running_status(
                result,
                is_session_running=lambda code: is_monitor_session_streaming(code, username),
            )
        except Exception:
            pass
        if agui_api.enabled() and not session_code:
            if isinstance(result, dict) and isinstance(result.get("results"), list):
                try:
                    from hermes_core.whale import overlay_session_running_status

                    from ai_agent.services.whale_capabilities import is_monitor_session_streaming

                    result["results"] = overlay_session_running_status(
                        result["results"],
                        is_session_running=lambda code: is_monitor_session_streaming(code, username),
                    )
                except Exception:
                    pass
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
        username = get_request_username()
        logger.info("DestroyChatSessionResource: try to destroy session with session_code->[%s]", session_code)
        result = agui_api.response_data(
            aidev_interface.destroy_chat_session(session_code=session_code, username=username)
        )
        try:
            from ai_agent.services.whale_capabilities import cleanup_deleted_monitor_sessions

            cleanup_deleted_monitor_sessions([session_code], username)
        except Exception:
            pass
        return result


class BatchDeleteChatSessionResource(Resource):
    """
    批量删除历史会话
    """

    class RequestSerializer(serializers.Serializer):
        session_codes = serializers.ListField(
            label="会话代码列表",
            child=serializers.CharField(max_length=255),
            required=True,
            allow_empty=True,
        )
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False, allow_null=True)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        from django.http import JsonResponse

        try:
            from hermes_core.whale import WhaleSessionConflictError, WhaleSessionError

            from ai_agent.services.whale_capabilities import batch_delete_monitor_sessions
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持批量删除历史会话") from None

        username = get_request_username()
        try:
            return batch_delete_monitor_sessions(
                aidev_interface,
                session_codes=validated_request_data.get("session_codes") or [],
                username=username,
            )
        except WhaleSessionConflictError as exc:
            return JsonResponse(
                {"result": False, "code": "SESSION_RUNNING_CONFLICT", "message": str(exc), "data": None},
                status=409,
            )
        except WhaleSessionError as exc:
            raise serializers.ValidationError(str(exc)) from None


_FALLBACK_REASONING_EFFORT_VALUES = frozenset({"none", "minimal", "low", "medium", "high", "xhigh"})


def _validate_reasoning_effort_field(value):
    try:
        from hermes_core.whale import WhaleModelError, validate_session_reasoning_effort
    except ImportError:
        if value is None:
            return None
        if not isinstance(value, str):
            raise serializers.ValidationError("reasoning_effort 必须是字符串或 null")
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        if cleaned == "default" or cleaned in _FALLBACK_REASONING_EFFORT_VALUES:
            return cleaned
        raise serializers.ValidationError(f"不支持的思考深度档位: {value!r}")
    try:
        return validate_session_reasoning_effort(value, allow_default=True)
    except WhaleModelError as exc:
        raise serializers.ValidationError(str(exc)) from None


class UpdateChatSessionResource(Resource):
    """
    修改会话
    """

    class RequestSerializer(serializers.Serializer):
        session_code = serializers.CharField(label="会话代码", required=True)
        session_name = serializers.CharField(label="会话名称", required=False)
        model = serializers.CharField(label="模型名称", required=False)
        reasoning_effort = serializers.CharField(
            label="思考深度", required=False, allow_null=True, allow_blank=True, max_length=64
        )
        role_info = serializers.DictField(label="角色信息", required=False)

        def validate_reasoning_effort(self, value):
            return _validate_reasoning_effort_field(value)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        session_code = validated_request_data.get("session_code")
        username = get_request_username()
        is_hermes = getattr(settings, "AI_AGENT_BACKEND", "aidev") == "hermes"
        if validated_request_data.get("model") and is_hermes:
            try:
                from hermes_core.whale import WhaleModelError, validate_requested_model

                from ai_agent.services.whale_capabilities import list_monitor_llms
            except ImportError:
                pass
            else:
                llms = list_monitor_llms(aidev_interface, username=username)
                if llms:
                    try:
                        validate_requested_model(validated_request_data["model"], available_llms=llms)
                    except WhaleModelError as exc:
                        raise serializers.ValidationError({"model": str(exc)}) from None
        logger.info("UpdateChatSessionResource: try to modify session with session_code->[%s]", session_code)
        if not is_hermes:
            return agui_api.response_data(
                aidev_interface.update_chat_session(
                    session_code=session_code, params=validated_request_data, username=username
                )
            )
        try:
            from ai_agent.services.whale_capabilities import get_session_pref_store, session_pref_scope_key

            pref_key = session_pref_scope_key(username=username, session_code=session_code)
            updated = get_session_pref_store().update_session_with_fallback(
                pref_key,
                validated_request_data,
                upstream_updater=lambda params: aidev_interface.update_chat_session(
                    session_code=session_code, params=params, username=username
                ),
                upstream_retriever=lambda: aidev_interface.retrieve_owned_chat_session(
                    session_code=session_code, username=username
                ),
            )
        except ImportError:
            updated = aidev_interface.update_chat_session(
                session_code=session_code, params=validated_request_data, username=username
            )
        return agui_api.response_data(updated)


class ForkChatSessionResource(Resource):
    """
    从指定消息分支创建新会话
    """

    class RequestSerializer(serializers.Serializer):
        session_code = serializers.CharField(label="源会话代码", required=True)
        content_id = serializers.JSONField(label="分支起点内容ID", required=True)
        bk_biz_id = serializers.IntegerField(label="业务ID", required=False, allow_null=True)

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        try:
            from hermes_core.whale import WhaleForkError

            from ai_agent.services.whale_capabilities import fork_monitor_session
        except ImportError:
            raise serializers.ValidationError("当前环境未安装可选 Hermes SDK，不支持分支会话能力") from None

        username = get_request_username()
        session_code = validated_request_data["session_code"]
        content_id = validated_request_data["content_id"]
        bk_biz_id = _request_bk_biz_id(validated_request_data)
        try:
            return fork_monitor_session(
                aidev_interface,
                session_code=session_code,
                content_id=content_id,
                username=username,
                bk_biz_id=bk_biz_id,
            )
        except WhaleForkError as exc:
            raise serializers.ValidationError(str(exc)) from None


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
        aidev_interface.retrieve_owned_chat_session(session_code, username=username, access_only=agui_api.enabled())
        if role == "user" and agui_api.enabled():
            ChatRun.reconcile_web(
                session_code,
                username,
                lambda: aidev_interface.iter_chat_session_contents(session_code, username=username),
            )
            try:
                reservation = ChatRun(session_code, username, writing=True)
            except ValueError as exc:
                raise serializers.ValidationError("当前会话正在生成回复，请等待完成或先停止后再发送") from exc
            try:
                prop = dict(validated_request_data.get("property") or {})
                # Always issue a fresh server-owned turn_id so callers cannot collide with an earlier turn.
                prop["turn_id"] = uuid4().hex
                params, _ = agui_api.manual_message(
                    {**validated_request_data, "property": prop},
                    session_code=session_code,
                    username=username,
                    bk_biz_id=_request_bk_biz_id(validated_request_data),
                )
                try:
                    response = aidev_interface.create_chat_session_content(params=params, username=username, timeout=15)
                except OSError:
                    reservation.pending(params, uncertain=True)
                    raise
                if isinstance(response, dict) and response.get("result") is False:
                    raise serializers.ValidationError("会话消息保存失败")
                data = response.get("data") if isinstance(response, dict) else None
                if not isinstance(data, dict) or not data.get("id"):
                    reservation.pending(params, uncertain=True)
                    raise serializers.ValidationError("未能确认会话消息已保存")
                try:
                    reservation.pending({**params, **data})
                except ValueError as error:
                    raise serializers.ValidationError(str(error)) from None
                agui_api.remember_content_sessions(username, session_code, [data])
                # 平台可能只返回写入回执，重发和历史回放必须拿到相同的签名。
                prop = params["property"]
                extra = prop.get("extra") or {}
                if isinstance(extra, dict) and extra.get("manual_alert_origin"):
                    stored = data.get("property") or {}
                    merged = {
                        **extra,
                        **(stored.get("extra") or {}),
                        "manual_alert_origin": extra["manual_alert_origin"],
                    }
                    return {**data, "property": {**prop, **stored, "extra": merged}}
                return data
            finally:
                reservation.close()
        return agui_api.response_data(
            aidev_interface.create_chat_session_content(params=validated_request_data, username=username)
        )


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
        session = aidev_interface.retrieve_owned_chat_session(
            session_code, username=username, access_only=agui_api.enabled()
        )
        if agui_api.enabled():
            records = list(aidev_interface.iter_chat_session_contents(session_code, username=username))
            ChatRun.reconcile_web(session_code, username, lambda: records)
            agui_api.remember_content_sessions(username, session_code, records)
            agui_api.seal_unattested_followups(aidev_interface, session_code, username, records, verified_records=True)
            return agui_api.frontend_history(
                {"data": records},
                session=session,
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
                bk_biz_id=_request_bk_biz_id(validated_request_data),
            )
        }


class DestroyChatSessionContentResource(Resource):
    """
    删除单条会话内容(根据id)
    """

    class RequestSerializer(serializers.Serializer):
        id = serializers.CharField(label="内容ID", required=True)
        session_code = serializers.CharField(label="会话代码", required=False, allow_blank=True, default="")

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        id = validated_request_data.get("id")
        username = get_request_username()
        logger.info("DestroyChatSessionContentResource: try to delete content,id->[%s]", id)
        try:
            agui_api.prepare_delete_session_contents(
                aidev_interface,
                [id],
                username,
                session_code=validated_request_data.get("session_code", ""),
            )
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return agui_api.response_data(aidev_interface.destroy_chat_session_content(id=id, username=username))


class BatchDeleteSessionContentResource(Resource):
    """
    批量删除对话(根据id列表)
    """

    class RequestSerializer(serializers.Serializer):
        ids = serializers.ListField(label="内容ID列表", required=True)
        session_code = serializers.CharField(label="会话代码", required=False, allow_blank=True, default="")

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        username = get_request_username()
        logger.info(
            "BatchDeleteSessionContentResource: try to batch delete content with params->[%s]", validated_request_data
        )
        try:
            agui_api.prepare_delete_session_contents(
                aidev_interface,
                validated_request_data.get("ids"),
                username,
                session_code=validated_request_data.get("session_code", ""),
            )
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from None
        params = {key: value for key, value in validated_request_data.items() if key != "session_code"}
        return agui_api.response_data(aidev_interface.batch_delete_session_contents(params=params, username=username))


class UpdateChatSessionContentResource(Resource):
    """
    更新单条会话内容(根据id)
    """

    class RequestSerializer(UpdateSessionContentSerializer):
        pass

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        session_code = validated_request_data.get("session_code")
        logger.info("UpdateChatSessionContentResource: try to update content with session_code->[%s]", session_code)
        return agui_api.response_data(
            aidev_interface.update_chat_session_content(params=validated_request_data, username=get_request_username())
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


class ListLLMsResource(Resource):
    """
    获取当前空间与用户可用的模型列表
    """

    class RequestSerializer(serializers.Serializer):
        llm_type = serializers.CharField(label="模型类型", required=False, allow_blank=True, default="")
        fuzzy = serializers.CharField(label="模糊搜索", required=False, allow_blank=True, default="")
        supports = serializers.CharField(label="能力过滤", required=False, allow_blank=True, default="")

    @ai_metrics_decorator(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        try:
            from ai_agent.services.whale_capabilities import list_monitor_llms

            return list_monitor_llms(
                aidev_interface,
                username=get_request_username(),
                llm_type=validated_request_data.get("llm_type", ""),
                fuzzy=validated_request_data.get("fuzzy", ""),
                supports=validated_request_data.get("supports", ""),
            )
        except ImportError:
            params = {
                k: validated_request_data[k] for k in ("llm_type", "fuzzy", "supports") if validated_request_data.get(k)
            }
            res = aidev_interface.api_client.api.list_agents_v1_llms(
                headers={"X-BKAIDEV-USER": get_request_username()},
                **({"params": params} if params else {}),
            )
            data = agui_api.response_data(res)
            return data if isinstance(data, list) else []


# -------------------- 对话交互 -------------------- #


class CreateChatCompletionResource(Resource):
    """
    创建模型对话 流式
    """

    class RequestSerializer(serializers.Serializer):
        session_code = serializers.CharField(label="会话代码", required=True)
        execute_kwargs = serializers.DictField(label="执行参数", required=True)
        agent_code = serializers.CharField(label="Agent代码", required=False, default=settings.AIDEV_AGENT_APP_CODE)
        input = serializers.CharField(
            label="用户输入", required=False, allow_blank=True, allow_null=True, trim_whitespace=False
        )
        messageId = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=255)
        message_id = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=255)
        model = serializers.CharField(
            label="模型名称", required=False, allow_blank=True, allow_null=True, max_length=255
        )
        reasoning_effort = serializers.CharField(
            label="思考深度", required=False, allow_blank=True, allow_null=True, max_length=64
        )

        def validate_reasoning_effort(self, value):
            return _validate_reasoning_effort_field(value)

        def validate(self, attrs):
            attrs = dict(attrs)
            initial = self.initial_data if isinstance(self.initial_data, Mapping) else {}
            if "reasoning_effort" not in initial:
                attrs.pop("reasoning_effort", None)
            return attrs

    @ai_enhanced_streaming_metrics(ai_metrics_reporter=metrics_reporter)
    def perform_request(self, validated_request_data):
        session_code = validated_request_data.get("session_code")
        execute_kwargs = validated_request_data["execute_kwargs"]
        username = get_request_username()
        requested_model = str(validated_request_data.get("model") or "").strip() or None
        has_effort = "reasoning_effort" in validated_request_data
        requested_effort = validated_request_data["reasoning_effort"] if has_effort else ...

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
        streaming = execute_kwargs.get("stream", False)
        hermes = getattr(settings, "AI_AGENT_BACKEND", "aidev") == "hermes"
        effective_msg_id = validated_request_data.get("messageId") or validated_request_data.get("message_id")
        top_level_input = str(validated_request_data.get("input") or "")

        # 1. stream_mode=attach MUST bypass prepare_history so it never acquires a new turn lock or re-invokes LLM.
        if str(execute_kwargs.get("stream_mode") or "").strip().lower() == "attach":
            from django.http import JsonResponse, StreamingHttpResponse

            try:
                from hermes_core.whale import (
                    StreamAttachUnavailableError,
                    build_attach_unavailable_http_envelope,
                )

                from ai_agent.services.whale_capabilities import (
                    current_request_tenant_id,
                    get_stream_hub,
                    stream_scope_key,
                )
            except ImportError:
                return JsonResponse(
                    {
                        "result": False,
                        "code": "409",
                        "message": "No active or replayable stream",
                        "data": None,
                    },
                    status=409,
                )

            aidev_interface.retrieve_owned_chat_session(session_code, username=username, access_only=agui_api.enabled())
            s_key = stream_scope_key(
                username=username,
                session_code=session_code,
                tenant_id=current_request_tenant_id(),
            )
            try:
                attached_iter = get_stream_hub().attach(s_key)
            except StreamAttachUnavailableError as exc:
                status_code, envelope = build_attach_unavailable_http_envelope(str(exc))
                return JsonResponse(envelope, status=status_code)
            resp = StreamingHttpResponse(attached_iter, content_type="text/event-stream")
            resp["Cache-Control"] = "no-cache"
            resp["X-Accel-Buffering"] = "no"
            return resp

        opening_agui_events = None
        resumed_prompt = None
        resumed_interrupt_id = None
        resumed_interrupt_scope_key = None
        preclaimed_run = None
        try:
            if agui_api.enabled():
                from ai_whale.mcp.sessions import web_history_access

                if streaming and not hermes:
                    raise serializers.ValidationError("AG-UI 会话模式需要选择 Hermes 执行内核")

                # 2. Check pending flow_agent resume marker (from POST user_operation flow_node_retry / flow_node_skip).
                if streaming and hermes:
                    try:
                        from hermes_core.whale import WhaleFlowError, stream_flow_task_events

                        from ai_agent.services.whale_capabilities import (
                            current_request_tenant_id,
                            current_request_ticket,
                            get_flow_binding_store,
                        )

                        flow_store = get_flow_binding_store()
                        flow_resume = flow_store.consume_resume_pending(
                            tenant_id=current_request_tenant_id(),
                            session_code=session_code,
                        )
                        if flow_resume is not None:
                            from django.http import StreamingHttpResponse

                            aidev_interface.retrieve_owned_chat_session(
                                session_code, username=username, access_only=True
                            )
                            flow_gen = stream_flow_task_events(
                                aidev_interface.api_client,
                                binding_store=flow_store,
                                task_id=flow_resume.task_id,
                                session_code=session_code,
                                username=username,
                                tenant_id=current_request_tenant_id(),
                                bk_ticket=current_request_ticket(),
                                is_resume=True,
                                resume_action=flow_resume.resume_action,
                            )
                            resp = StreamingHttpResponse(flow_gen, content_type="text/event-stream")
                            resp["Cache-Control"] = "no-cache"
                            resp["X-Accel-Buffering"] = "no"
                            return resp
                    except ImportError:
                        pass
                    except WhaleFlowError as exc:
                        raise serializers.ValidationError(str(exc)) from None

                # 3. Pre-claim ChatRun execution lock BEFORE settling HITL interrupt resume.
                raw_resume = execute_kwargs.get("resume")
                if streaming and hermes and isinstance(raw_resume, Mapping):
                    from django.http import JsonResponse, StreamingHttpResponse
                    from rest_framework.exceptions import NotFound

                    from hermes_core.whale import WhaleInterruptConflictError, WhaleInterruptError

                    from ai_agent.services.agui import encode_event
                    from ai_agent.services.whale_capabilities import (
                        confirm_monitor_interrupt_continuation_started,
                        rollback_monitor_interrupt_continuation,
                        settle_monitor_interrupt_resume,
                    )

                    try:
                        aidev_interface.retrieve_owned_chat_session(
                            session_code, username=username, access_only=agui_api.enabled()
                        )
                    except NotFound as exc:
                        raise serializers.ValidationError("会话不可用") from exc

                    initial_records = [
                        row
                        for row in aidev_interface.iter_chat_session_contents(session_code, username=username)
                        if isinstance(row, dict)
                    ]
                    latest_user = next((row for row in reversed(initial_records) if row.get("role") == "user"), None)
                    last_row = initial_records[-1] if initial_records else None
                    ChatRun.reconcile_web(
                        session_code,
                        username,
                        lambda: [r for r in (latest_user, last_row) if r is not None],
                    )
                    try:
                        preclaimed_run = ChatRun(session_code, username, user_message=latest_user)
                    except ValueError as error:
                        raise serializers.ValidationError(str(error)) from None

                    try:
                        settled = settle_monitor_interrupt_resume(
                            aidev_interface,
                            session_code=session_code,
                            username=username,
                            resume_data=raw_resume,
                            top_level_input=top_level_input,
                            persist_input=bool(execute_kwargs.get("persist_input", True)),
                            bk_biz_id=bk_biz_id,
                            preclaimed_run_id=preclaimed_run.run_id,
                            verified_records=initial_records,
                        )
                    except WhaleInterruptConflictError as exc:
                        return JsonResponse(
                            {"result": False, "code": "INTERRUPT_CONFLICT", "message": str(exc), "data": None},
                            status=409,
                        )
                    except WhaleInterruptError as exc:
                        raise serializers.ValidationError(str(exc)) from None

                    if settled.get("already_settled"):
                        rid = uuid4().hex

                        def _noop_settled_stream():
                            yield encode_event({"type": "RUN_STARTED", "threadId": session_code, "runId": rid})
                            for ev in settled.get("opening_events") or ():
                                yield encode_event(ev)
                            yield encode_event(
                                {
                                    "type": "RUN_FINISHED",
                                    "threadId": session_code,
                                    "runId": rid,
                                    "outcome": {"type": "success"},
                                }
                            )
                            yield "data: [DONE]\n\n"

                        resp = StreamingHttpResponse(_noop_settled_stream(), content_type="text/event-stream")
                        resp["Cache-Control"] = "no-cache"
                        return resp

                    opening_agui_events = settled.get("opening_events")
                    resumed_prompt = settled.get("continuation_prompt") or None
                    resumed_interrupt_id = settled.get("interrupt_id") or None
                    resumed_interrupt_scope_key = settled.get("scope_key") or None
                    effective_msg_id = None

                try:
                    history_filter, alert_reader = (
                        web_history_access(session_code, username, bk_biz_id) if hermes else (None, None)
                    )
                    history, run = agui_api.prepare_history(
                        aidev_interface,
                        session_code,
                        username,
                        effective_msg_id,
                        bk_biz_id=bk_biz_id,
                        run=preclaimed_run,
                        history_filter=history_filter,
                        alert_reader=alert_reader,
                    )
                    preclaimed_run = None  # `run` now owns the reservation handle.
                    if history is not None and resumed_interrupt_id and resumed_interrupt_scope_key:
                        history.resumed_interrupt_id = resumed_interrupt_id
                        history.resumed_interrupt_scope_key = resumed_interrupt_scope_key
                except ValueError as error:
                    raise serializers.ValidationError(str(error)) from None
            completion_extra = {}
            if requested_model is not None:
                completion_extra["model"] = requested_model
            if requested_effort is not ...:
                completion_extra["reasoning_effort"] = requested_effort
            if opening_agui_events is not None:
                completion_extra["opening_agui_events"] = opening_agui_events
            if resumed_prompt is not None:
                completion_extra["resumed_prompt"] = resumed_prompt
            try:
                active_run_id = getattr(run, "run_id", "") if run is not None else ""
                response = aidev_interface.create_chat_completion(
                    session_code=session_code,
                    execute_kwargs=execute_kwargs,
                    agent_code=agent_code,
                    username=username,
                    temperature=settings.AIDEV_AGENT_LLM_DEFAULT_TEMPERATURE,
                    switch_agent_by_scene=switch_agent_by_scene,
                    agui_history=history if hermes else None,
                    agui_run=run if streaming else None,
                    bk_biz_id=bk_biz_id,
                    allow_manual_alert_submission=True,
                    **completion_extra,
                )
                if resumed_interrupt_id and resumed_interrupt_scope_key:
                    confirm_monitor_interrupt_continuation_started(
                        resumed_interrupt_scope_key,
                        resumed_interrupt_id,
                        run_id=active_run_id,
                    )
                    resumed_interrupt_id = None
                if streaming:
                    run = None  # The response iterator now owns cleanup.
                return response
            except ValueError as error:
                raise serializers.ValidationError(str(error)) from None
        finally:
            if resumed_interrupt_id and resumed_interrupt_scope_key:
                from ai_agent.services.whale_capabilities import rollback_monitor_interrupt_continuation

                rollback_id = getattr(run, "run_id", "") if run is not None else getattr(preclaimed_run, "run_id", "")
                try:
                    rollback_monitor_interrupt_continuation(
                        resumed_interrupt_scope_key,
                        resumed_interrupt_id,
                        run_id=rollback_id,
                    )
                except Exception:
                    pass
            if preclaimed_run is not None:
                preclaimed_run.close()
            if run is not None:
                run.close()


class StopSessionContentResource(Resource):
    class RequestSerializer(serializers.Serializer):
        session_code = serializers.CharField(max_length=64)

    def perform_request(self, validated_request_data):
        if not agui_api.enabled():
            raise serializers.ValidationError("当前未启用 AG-UI 会话模式")
        session_code, username = validated_request_data["session_code"], get_request_username()
        # The cache key includes the authenticated user. Other users cannot stop
        # this run by supplying its session code or a username in the request.
        return {"stopped": ChatRun.stop(session_code, username, interface=aidev_interface)}


class PingResource(Resource):
    def perform_request(self, validated_request_data):
        return "pong"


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

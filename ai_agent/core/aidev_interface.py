"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2021 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
import re
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from requests.exceptions import RequestException
from rest_framework.exceptions import NotFound
from aidev_agent.services.chat import ExecuteKwargs
from aidev_agent.api.bk_aidev import BKAidevApi

from aidev_agent.services.agent import AgentInstanceFactory
from aidev_agent.enums import AgentBuildType
from ai_agent.utils import get_langfuse_callback, handle_streaming_response_with_metrics
from ai_agent.services.local_command_handler import LocalCommandProcessor
from aidev_agent.core.extend.agent.qa import CommonQAAgent
from ai_agent.core.custom_config_manager import CustomConfigManager
from ai_agent.core.session_ownership import _conflicting_owner, verify_owned_session_response

logger = logging.getLogger("ai_whale")

_LEGACY_CALLER = object()


def _chat_user_headers(username):
    # The two host applications can adopt the user-scoped calls independently.
    if username is _LEGACY_CALLER:
        return {}
    if not username:
        raise NotFound("会话不存在或无权访问")
    return {"headers": {"X-BKAIDEV-USER": username}}


class AIDevInterface:
    def __init__(self, app_code, app_secret, metrics_reporter=None):
        self.app_code = app_code
        self.app_secret = app_secret
        self.api_client = BKAidevApi.get_client(app_code=app_code, app_secret=app_secret)
        self.local_command_processor = LocalCommandProcessor()  # 本地指令处理器
        self.metrics_reporter = metrics_reporter  # 指标上报器

    # -------------------- Agent管理 -------------------- #
    def get_agent_info(self, agent_code):
        """获取Agent配置信息；剥离系统提示词但保留前端能力探测所需字段。"""
        res = self.api_client.api.retrieve_agent_config(path_params={"agent_code": agent_code})
        try:
            from hermes_core.whale import sanitize_agent_info

            from ai_agent.services import agui_api
            from ai_agent.services.whale_capabilities import (
                WHALE_CAPABILITIES,
                configured_direct_default_model,
                monitor_chat_group_config,
            )
            from ai_agent.utils import get_request_username

            hermes_agui = agui_api.enabled() and getattr(settings, "AI_AGENT_BACKEND", "aidev") == "hermes"
            capabilities = WHALE_CAPABILITIES if hermes_agui else ("session_fork",)
            try:
                req_user = get_request_username()
            except Exception:
                req_user = ""
            return sanitize_agent_info(
                res,
                capabilities=capabilities,
                strip_saas_url=True,
                support_upload=getattr(settings, "AI_WHALE_SUPPORT_UPLOAD", None),
                default_llm_code=configured_direct_default_model() if hermes_agui else "",
                chat_group=monitor_chat_group_config(req_user) if hermes_agui else None,
            )
        except ImportError:
            try:
                data = res.get("data", {}) if isinstance(res, dict) else None
                if isinstance(data, dict) and "prompt_setting" in data:
                    del data["prompt_setting"]
                del data["saas_url"]
            except Exception as e:
                logger.warning("get_agent_info: failed to strip prompt_setting: %s", e)
            return res

    # -------------------- 会话管理 -------------------- #

    def create_chat_session(self, params, username):
        """创建会话"""
        from ai_agent.services.agui_api import enabled

        params = dict(params)
        if enabled():
            params.update(channel_type="popup", protocol_version="v2", session_type="agent")
        session_code = params["session_code"]
        session_res = self.api_client.api.create_chat_session(json=params, headers={"X-BKAIDEV-USER": username})

        # System Prompt 的插入交由后端完成,在创建Session时完成；自定义 Prompt 智能体不返回 role_content 时跳过。
        role_info = (session_res.get("data") or {}).get("role_info") or {}
        role_content = role_info.get("role_content") if isinstance(role_info, dict) else None
        system_prompt = ""
        if isinstance(role_content, list) and role_content and isinstance(role_content[0], dict):
            system_prompt = role_content[0].get("content") or ""
        if system_prompt:
            try:
                self.create_chat_session_content(
                    params={
                        "session_code": session_code,
                        "role": "hidden-role",
                        "content": system_prompt,
                    },
                    username=username,
                )
            except Exception as e:
                logger.error(
                    "create_chat_session: failed to add system prompt for session_code->[%s]: %s", session_code, e
                )
                raise e
        else:
            logger.info(
                "create_chat_session: no role_content returned, skip hidden-role insert, session_code->[%s]",
                session_code,
            )

        logger.info(
            "create_chat_session: create session and add system prompt successfully,session_code->[%s]", session_code
        )
        return session_res

    def create_chat_session_feedback(self, params, username):
        """
        会话反馈（点赞/点踩）
        """
        self._check_session_content_ids(params["session_code"], params.get("session_content_ids") or [], username)
        return self.api_client.api.create_feedback(json=params, headers={"X-BKAIDEV-USER": username})

    def get_feedback_reasons(self, params):
        """
        获取反馈原因
        """
        res = self.api_client.api.get_feedback_reasons(params=params)
        return res

    def retrieve_chat_session(self, session_code, username=None):
        """获取单个会话"""
        return self.api_client.api.retrieve_chat_session(
            path_params={"session_code": session_code},
            **({"headers": {"X-BKAIDEV-USER": username}} if username else {}),
        )

    def _find_session_on_page(self, session_code, username, page):
        # 与历史归属检查共用未按协议过滤的用户列表，避免漏掉旧版会话。
        page_size = 100
        listing = self.list_chat_sessions(username, page=page, page_size=page_size, filter_protocol=False)
        data = listing.get("data") if isinstance(listing, dict) and listing.get("result", True) is True else None
        records = data.get("results") if isinstance(data, dict) else data
        if not isinstance(records, list):
            return None, False
        matches = [row for row in records if isinstance(row, dict) and row.get("session_code") == session_code]
        if matches:
            if len(matches) != 1 or _conflicting_owner(matches[0], username):
                raise NotFound("会话不存在或无权访问")
            return matches[0], False
        count = data.get("count") if isinstance(data, dict) else None
        return None, bool(records and isinstance(count, int) and page * page_size < count)

    @staticmethod
    def _overlay_session_prefs(payload, *, session_code, username):
        try:
            from ai_agent.services.whale_capabilities import get_session_pref_store, session_pref_scope_key

            return get_session_pref_store().overlay_session(
                session_pref_scope_key(username=username, session_code=session_code),
                payload,
            )
        except Exception:
            return payload

    def retrieve_owned_chat_session(self, session_code, *, username, access_only=False):
        """仅校验归属时可返回会话摘要。读取详情和管理操作仍使用详情接口。"""
        if not username:
            raise NotFound("会话不存在或无权访问")
        page, match, more = 0, None, True
        if access_only and re.fullmatch(r"monitor--?[0-9]+-[a-f0-9]{32}", session_code):
            # 平台按应用、租户、空间和当前用户过滤，列表只包含非临时会话。
            # 每次重新查，不能只凭会话编号或上次请求的鉴权结果放行。
            page = 1
            try:
                match, more = self._find_session_on_page(session_code, username, page)
            except RequestException:
                # 列表探测失败时不重试，只接受详情中明确匹配的归属。
                match, more = None, False
            if (
                match
                and match.get("protocol_version") == "v2"
                and match.get("created_by") == username
                and match.get("is_temporary", False) is False
            ):
                return self._overlay_session_prefs({"data": match}, session_code=session_code, username=username)

        response = self.retrieve_chat_session(session_code, username=username)
        if verify_owned_session_response(response, session_code=session_code, username=username):
            return self._overlay_session_prefs(response, session_code=session_code, username=username)

        # 旧协议没有明确的归属字段，按用户列表确认。已查过的第一页无需重复读取。
        while more:
            page += 1
            match, more = self._find_session_on_page(session_code, username, page)
        if match:
            return self._overlay_session_prefs(response, session_code=session_code, username=username)
        raise NotFound("会话不存在或无权访问")

    def list_chat_sessions(self, username, page=None, page_size=None, *, filter_protocol=True):
        """按「用户」粒度拉取会话列表"""
        from ai_agent.services.agui_api import enabled

        params = {key: value for key, value in (("page", page), ("page_size", page_size)) if value is not None}
        if filter_protocol and enabled():
            params.update(protocol_version="v2", session_type="agent")
        return self.api_client.api.list_chat_session(
            headers={"X-BKAIDEV-USER": username}, **({"params": params} if params else {})
        )

    def _owned_session_headers(self, session_code, username):
        headers = _chat_user_headers(username)
        if headers:
            self.retrieve_owned_chat_session(session_code, username=username)
        return headers

    def destroy_chat_session(self, session_code, *, username=_LEGACY_CALLER):
        """删除会话"""
        return self.api_client.api.destroy_chat_session(
            path_params={"session_code": session_code}, **self._owned_session_headers(session_code, username)
        )

    def update_chat_session(self, session_code, params, *, username=_LEGACY_CALLER):
        """更新会话"""
        headers = self._owned_session_headers(session_code, username)
        if headers and "session_code" in params:
            params = {**params, "session_code": session_code}
        return self.api_client.api.update_chat_session(
            path_params={"session_code": session_code}, json=params, **headers
        )

    def rename_chat_session(self, session_code, *, username=_LEGACY_CALLER):
        """AI 智能总结会话标题"""
        return self.api_client.api.rename_chat_session(
            path_params={"session_code": session_code}, **self._owned_session_headers(session_code, username)
        )

    def rename_chat_session_by_user_question(self, session_code, *, username=_LEGACY_CALLER):
        """
        根据用户输入的第一句问题作为会话标题
        """
        headers = self._owned_session_headers(session_code, username)
        context = self.get_chat_session_contents(session_code=session_code, username=username if headers else None)

        # 检查返回结果是否成功
        if not context.get("result", False) or not context.get("data"):
            logger.warning(
                "rename_chat_session_by_user_question: failed to get session contents for session_code->[%s]",
                session_code,
            )
            return None

        # 查找第一条role为'user'的记录
        user_message = None
        for item in context["data"]:
            if item.get("role") == "user":
                user_message = item.get("content", "")
                break

        if not user_message:
            logger.warning(
                "rename_chat_session_by_user_question: no user message found for session_code->[%s]", session_code
            )
            return None

        session_title = user_message

        # 调用更新会话API
        try:
            update_params = {"session_name": session_title}
            update_result = self.api_client.api.update_chat_session(
                path_params={"session_code": session_code}, json=update_params, **headers
            )

            if update_result.get("result", False):
                logger.info(
                    "rename_chat_session_by_user_question: successfully updated session title to->[%s] for "
                    "session_code->[%s]",
                    session_title,
                    session_code,
                )
                return {
                    "result": True,
                    "code": "success",
                    "data": {"session_name": session_title, "session_code": session_code},
                    "message": "ok",
                    "request_id": update_result.get("request_id"),
                    "trace_id": update_result.get("trace_id"),
                }
            else:
                logger.warning(
                    "rename_chat_session_by_user_question: failed to update session title for "
                    "session_code->[%s], result: %s",
                    session_code,
                    update_result,
                )
                return None
        except Exception as e:
            logger.error(
                "rename_chat_session_by_user_question: exception occurred while updating session title for "
                "session_code->[%s]: %s",
                session_code,
                e,
            )
            return None

    # ==================== 会话内容管理 ====================
    def create_chat_session_content(self, params, username=None, *, timeout=None):
        """创建会话内容"""
        property_data = params.get("property", {})

        # 快捷指令
        try:  # 本地处理（若有处理器）> 平台处理
            command_data = property_data.get("extra", {})
            command = command_data.get("command")
            # 若存在注册的LocalHandler，则使用本地处理逻辑用于渲染会话内容
            if command and self.local_command_processor.has_local_handler(command):
                logger.info("create_chat_session_content: try to process command->[%s]", command_data)
                processed_content = self.local_command_processor.process_command(command_data)
                if processed_content:  # 若处理成功,将渲染后的内容写入到property中,平台不会进行覆盖
                    params["property"]["extra"]["rendered_content"] = processed_content
        except Exception as e:  # pylint: disable=broad-except
            logger.error("create_chat_session_content: process command error->[%s]", e)

        res = self.api_client.api.create_chat_session_content(
            json=params,
            **({"headers": {"X-BKAIDEV-USER": username}} if username else {}),
            **({"timeout": timeout} if timeout is not None else {}),
        )
        return res

    def get_chat_session_contents(self, session_code, username=None, *, page=None):
        """获取会话内容列表"""
        params = {"session_code": session_code}
        if page is not None:
            params["page"] = page
        return self.api_client.api.get_chat_session_contents(
            params=params, **({"headers": {"X-BKAIDEV-USER": username}} if username else {})
        )

    def iter_chat_session_contents(self, session_code, *, username):
        from ai_agent.services.agui_api import platform_data

        page = None
        seen = 0
        next_pages = set()
        while True:
            request_params = {"page": page} if page is not None else {}
            data = platform_data(self.get_chat_session_contents(session_code, username=username, **request_params))
            records = data.get("results") if isinstance(data, dict) else data
            if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
                raise RuntimeError("平台返回了无效会话历史")
            yield from records
            if not isinstance(data, dict):
                return

            seen += len(records)
            next_page = data.get("next")
            count = data.get("count")
            has_more = bool(next_page) if "next" in data else isinstance(count, int) and seen < count
            if not has_more:
                return
            if not records or (next_page and next_page in next_pages):
                raise RuntimeError("平台返回了不完整的会话历史")
            if next_page:
                next_pages.add(next_page)
            page = (page or 1) + 1

    def destroy_chat_session_content(self, id, *, username=_LEGACY_CALLER):
        """删除单条会话内容"""
        return self.api_client.api.destroy_chat_session_content(path_params={"id": id}, **_chat_user_headers(username))

    def batch_delete_session_contents(self, params, *, username=_LEGACY_CALLER):
        """批量删除会话内容"""
        return self.api_client.api.batch_delete_chat_session_content(json=params, **_chat_user_headers(username))

    def _check_session_content_ids(self, session_code, content_ids, username):
        self.retrieve_owned_chat_session(session_code, username=username)
        missing = {str(content_id) for content_id in content_ids}
        if not missing:
            return
        for record in self.iter_chat_session_contents(session_code, username=username):
            if record.get("id") is not None:
                missing.discard(str(record["id"]))
                if not missing:
                    return
        raise NotFound("会话内容不存在或无权访问")

    def update_chat_session_content(self, params, *, username=_LEGACY_CALLER):
        """更新单条会话内容"""
        id = params.get("id")
        headers = _chat_user_headers(username)
        if headers and (session_code := params.get("session_code")):
            self._check_session_content_ids(session_code, [id], username)
        return self.api_client.api.update_chat_session_content(path_params={"id": id}, json=params, **headers)

    def update_verified_session_contents(self, session_code, updates, *, username, verified_records=None):
        """批量更新同一归属会话的多条内容，复用已核验快照避免逐条重读会话与分页历史。"""
        headers = _chat_user_headers(username)
        if not updates:
            return []
        update_ids = [item.get("id") for item in updates]
        if any(item_id is None for item_id in update_ids):
            raise NotFound("会话内容不存在或无权访问")
        if verified_records is not None:
            known_ids = {
                str(record["id"])
                for record in verified_records
                if isinstance(record, dict) and record.get("id") is not None
            }
            if any(str(item_id) not in known_ids for item_id in update_ids):
                raise NotFound("会话内容不存在或无权访问")
        else:
            self._check_session_content_ids(session_code, update_ids, username)
        results = []
        for params in updates:
            item_params = {**params, "session_code": session_code}
            try:
                resp = self.api_client.api.update_chat_session_content(
                    path_params={"id": item_params["id"]}, json=item_params, **headers
                )
            except Exception as exc:
                logger.warning("AG-UI session content batch update failed, error_type=%s", type(exc).__name__)
                resp = None
            results.append(resp)
        return results

    # ==================== 发起对话 ====================
    def create_chat_completion(
        self,
        session_code,
        execute_kwargs,
        agent_code,
        username,
        temperature=0.3,
        switch_agent_by_scene=False,
        agui_history=None,
        agui_run=None,
        bk_biz_id=None,
        *,
        allow_manual_alert_submission=False,
        model=None,
        reasoning_effort=...,
        opening_agui_events=None,
        resumed_prompt=None,
    ):
        """发起流式/非流式会话"""
        backend = getattr(settings, "AI_AGENT_BACKEND", "aidev")
        if backend not in {"aidev", "hermes"}:
            raise ImproperlyConfigured("AI_AGENT_BACKEND 配置无效")
        if backend == "hermes":
            from ai_agent.services.hermes_executor import create_chat_completion

            extra_completion_kwargs = {}
            if model is not None:
                extra_completion_kwargs["requested_model"] = model
            if reasoning_effort is not ...:
                extra_completion_kwargs["requested_reasoning_effort"] = reasoning_effort
            if opening_agui_events is not None:
                extra_completion_kwargs["opening_agui_events"] = opening_agui_events
            if resumed_prompt is not None:
                extra_completion_kwargs["resumed_prompt"] = resumed_prompt
            return create_chat_completion(
                self,
                session_code=session_code,
                execute_kwargs=execute_kwargs,
                agent_code=agent_code,
                username=username,
                temperature=temperature,
                switch_agent_by_scene=switch_agent_by_scene,
                agui_history=agui_history,
                agui_run=agui_run,
                bk_biz_id=bk_biz_id,
                allow_manual_alert_submission=allow_manual_alert_submission,
                **extra_completion_kwargs,
            )
        if agui_history is not None:
            raise ImproperlyConfigured("AG-UI 会话模式需要选择 Hermes 执行内核")
        callbacks = [get_langfuse_callback()]  # 添加Langfuse回调
        session_info = self.retrieve_owned_chat_session(session_code, username=username)
        is_temporary = session_info.get("data", {}).get("is_temporary", False)
        agent_instance = AgentInstanceFactory.build_agent(
            agent_code=agent_code,
            build_type=AgentBuildType.SESSION,
            session_code=session_code,
            resource_manager=self.api_client,
            callbacks=callbacks,
            temperature=temperature,
            switch_agent_by_scene=switch_agent_by_scene,
            is_temporary=is_temporary,
            agent_cls=CommonQAAgent,  # 显式传入正确的类
            config_manager_class=CustomConfigManager.for_request(),
        )  # 工厂方法构建Agent实例
        if execute_kwargs.get("stream", False):
            # 使用增强的流式处理函数
            streaming_wrapper = handle_streaming_response_with_metrics(
                agent_instance=agent_instance,
                execute_kwargs=execute_kwargs,
                resource_name="CreateChatCompletionResource",  # 显示指定资源名称
                agent_code=agent_code,
                username=username,
                metrics_reporter=self.metrics_reporter,
            )
            return streaming_wrapper.as_streaming_response()
        else:  # 非流式
            execute_kwargs = ExecuteKwargs.model_validate(execute_kwargs)
            result = agent_instance.execute(execute_kwargs)
            return result

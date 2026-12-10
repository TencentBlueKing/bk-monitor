"""嵌入式 Hermes 执行适配：平台继续负责资源、会话和请求级工具授权。"""

import asyncio
import contextvars
import hashlib
import json
import logging
import queue
import re
import threading
from threading import Lock
import time
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import close_old_connections

from ai_agent.services.hermes_history import HISTORY_INSTRUCTION, convert_session_context
from ai_agent.services.hermes_runtime import prepare_home, require_runtime

logger = logging.getLogger("ai_whale")


def run_sync_with_timeout(fn, *, timeout: float) -> tuple[bool, object]:
    """Run a synchronous callable in an isolated daemon thread so hangs never starve a shared pool."""
    ctx = contextvars.copy_context()
    result_queue: queue.Queue[tuple[bool, object]] = queue.Queue(maxsize=1)

    def _worker():
        try:
            close_old_connections()
        except Exception:
            pass
        try:
            value = ctx.run(fn)
            result_queue.put((True, value))
        except BaseException as error:  # pylint: disable=broad-except
            result_queue.put((False, error))
        finally:
            try:
                close_old_connections()
            except Exception:
                pass

    worker = threading.Thread(target=_worker, name="hermes-tool-worker", daemon=True)
    worker.start()
    try:
        ok, payload = result_queue.get(timeout=timeout)
    except queue.Empty:
        return True, None
    if ok:
        return False, payload
    raise payload


def _sse(event, **data):
    return f"data: {json.dumps({'event': event, **data}, ensure_ascii=False, default=str)}\n\n"


def _error():
    # 提供方异常可能含认证头、请求地址或工具凭据，不能原样返回浏览器。
    return _sse("error", code=500, message="智能体执行失败，请稍后重试或联系管理员查看 Trace")


class ContextIterator:
    def __init__(self, iterator, context, on_unstarted_close=None):
        self.iterator = iterator
        self.context = context
        self.on_unstarted_close = on_unstarted_close
        self.started = False
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self.closed:
            raise StopIteration
        self.started = True
        try:
            return self.context.run(next, self.iterator)
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            close = getattr(self.iterator, "close", None)
            if callable(close):
                self.context.run(close)
        finally:
            if not self.started and self.on_unstarted_close is not None:
                self.context.run(self.on_unstarted_close)


def iterate_in_context(iterator, context, on_unstarted_close=None):
    return ContextIterator(iterator, context, on_unstarted_close)


def tools_to_hermes(tools, *, evidence_store=None, dedup_cache=None):
    from hermes_core import HermesTool

    cache_store = dedup_cache if dedup_cache is not None else {}
    cache_lock = Lock()
    converted, used = [], set()
    for tool in tools:
        base = re.sub(r"[^A-Za-z0-9_-]", "_", str(tool.name or "tool"))[:110]
        if not re.match(r"^[A-Za-z_]", base):
            base = f"t_{base}"
        name, index = base, 1
        while name in used:
            name, index = f"{base}_{index}", index + 1
        used.add(name)
        schema = getattr(tool, "args_schema", None)
        if isinstance(schema, dict):
            parameters = schema
        elif hasattr(schema, "model_json_schema"):
            parameters = schema.model_json_schema()
        elif hasattr(schema, "schema"):
            parameters = schema.schema()
        else:
            parameters = {"type": "object", "properties": {}}
        converted.append(
            HermesTool(
                name=name,
                description=str(tool.description or name),
                parameters=parameters,
                handler=tool_handler(
                    tool,
                    tool_name=name,
                    evidence_store=evidence_store,
                    dedup_cache=cache_store,
                    dedup_lock=cache_lock,
                ),
            )
        )
    return converted


def _tool_timeout_seconds() -> float:
    try:
        return max(1.0, float(getattr(settings, "AI_AGENT_TOOL_TIMEOUT_SECONDS", 30)))
    except (TypeError, ValueError):
        return 30.0


def _finalize_tool_result(result, tool_name: str, arguments: dict, evidence_store):
    from ai_agent.services.tool_presentation import bound_tool_result_for_model

    is_error = isinstance(result, dict) and (
        result.get("isError") is True or result.get("error") not in (None, False, "") or result.get("result") is False
    )
    ref_id = ""
    if evidence_store is not None:
        ref_id = evidence_store.record(tool_name, result, arguments=arguments, is_error=is_error)
    if is_error:
        return bound_tool_result_for_model(result)
    return bound_tool_result_for_model(result, result_ref=ref_id)


def _dedup_cache_key(tool_name: str, arguments: dict) -> str:
    try:
        return f"{tool_name}:{json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str)}"
    except (TypeError, ValueError):
        return ""


def tool_handler(tool, *, tool_name: str = "", evidence_store=None, dedup_cache=None, dedup_lock=None):
    from ai_agent.services.tool_presentation import is_read_only_tool

    resolved_name = tool_name or str(getattr(tool, "name", "") or "tool")
    read_only = is_read_only_tool(resolved_name)

    def _timeout_payload(timeout_sec: float) -> dict:
        return {
            "error": "timeout",
            "isError": True,
            "message": f"工具 {resolved_name} 执行超时（>{timeout_sec:g}s），请缩小查询范围或直接基于已有信息回答。",
        }

    if getattr(tool, "coroutine", None) is not None and getattr(tool, "func", None) is None:

        async def invoke_async(**arguments):
            key = _dedup_cache_key(resolved_name, arguments) if (read_only and dedup_cache is not None) else ""
            if key:
                with dedup_lock if dedup_lock is not None else Lock():
                    if key in dedup_cache:
                        return dedup_cache[key]
            timeout_sec = _tool_timeout_seconds()
            try:
                res = await asyncio.wait_for(tool.ainvoke(arguments), timeout=timeout_sec)
            except asyncio.TimeoutError:
                logger.warning("Hermes async tool timeout: %s (>%ss)", resolved_name, timeout_sec)
                return _timeout_payload(timeout_sec)
            bounded = _finalize_tool_result(res, resolved_name, arguments, evidence_store)
            if key and not (isinstance(bounded, dict) and bounded.get("isError") is True):
                with dedup_lock if dedup_lock is not None else Lock():
                    dedup_cache[key] = bounded
            return bounded

        return invoke_async

    def invoke(**arguments):
        key = _dedup_cache_key(resolved_name, arguments) if (read_only and dedup_cache is not None) else ""
        if key:
            with dedup_lock if dedup_lock is not None else Lock():
                if key in dedup_cache:
                    return dedup_cache[key]
        timeout_sec = _tool_timeout_seconds()
        timed_out, res = run_sync_with_timeout(lambda: tool.invoke(arguments), timeout=timeout_sec)
        if timed_out:
            logger.warning("Hermes sync tool timeout: %s (>%ss)", resolved_name, timeout_sec)
            return _timeout_payload(timeout_sec)
        bounded = _finalize_tool_result(res, resolved_name, arguments, evidence_store)
        if key and not (isinstance(bounded, dict) and bounded.get("isError") is True):
            with dedup_lock if dedup_lock is not None else Lock():
                dedup_cache[key] = bounded
        return bounded

    return invoke


def merge_system_prompt(*parts) -> str | None:
    """Join non-empty system prompt fragments with blank lines."""
    cleaned = [str(part).strip() for part in parts if part and str(part).strip()]
    return "\n\n".join(cleaned) if cleaned else None


def resolve_hermes_provider_name() -> str:
    """Resolve telemetry/runtime provider name consistently across config & OTel."""
    direct_key = str(getattr(settings, "AI_AGENT_HERMES_LLM_API_KEY", "") or "").strip()
    if direct_key:
        provider = str(getattr(settings, "AI_AGENT_HERMES_LLM_PROVIDER", "") or "").strip()
        if not provider:
            raise ImproperlyConfigured("Hermes 直连模型已启用，但未配置 AI_AGENT_HERMES_LLM_PROVIDER")
        return provider
    return "bkaidev"


def _resolve_direct_temperature(default_temperature):
    raw = str(getattr(settings, "AI_AGENT_HERMES_LLM_TEMPERATURE", "") or "").strip()
    if not raw:
        return default_temperature
    if raw.lower() in {"none", "auto", "unset"}:
        return None
    try:
        return float(raw)
    except ValueError as error:
        raise ImproperlyConfigured("AI_AGENT_HERMES_LLM_TEMPERATURE 必须是合法浮点数或 none") from error


def build_model_config(session_id, model, app_code, app_secret, temperature, ephemeral_system_prompt=None):
    from hermes_core import AgentConfig

    direct_key = str(getattr(settings, "AI_AGENT_HERMES_LLM_API_KEY", "") or "").strip()
    if direct_key:
        endpoint = str(getattr(settings, "AI_AGENT_HERMES_LLM_BASE_URL", "") or "").strip()
        model = str(getattr(settings, "AI_AGENT_HERMES_LLM_MODEL", "") or "").strip()
        provider = resolve_hermes_provider_name()
        if not all((endpoint, model, provider)):
            raise ImproperlyConfigured("Hermes 直连模型必须配置 BASE_URL、MODEL 和 PROVIDER")
        overrides = {}
        resolved_temp = _resolve_direct_temperature(temperature)
        if resolved_temp is not None:
            overrides["temperature"] = resolved_temp
        api_key = direct_key
    else:
        from aidev_agent.config import settings as aidev_settings

        endpoint = str(
            getattr(settings, "AIDEV_AGENT_LLM_GW_ENDPOINT", "") or aidev_settings.LLM_GW_ENDPOINT or ""
        ).strip()
        if not endpoint or not model:
            raise ImproperlyConfigured("Hermes 缺少模型网关地址或模型名称")
        api_key = getattr(settings, "AI_AGENT_HERMES_ACCESS_TOKEN", "") or "empty"
        overrides = {
            "temperature": temperature,
            "extra_headers": {
                "X-Bkapi-Authorization": json.dumps({"bk_app_code": app_code, "bk_app_secret": app_secret}),
                "X-Model-Name": model,
            },
        }
    reasoning_effort = str(getattr(settings, "AI_AGENT_HERMES_LLM_REASONING_EFFORT", "") or "").strip()
    if reasoning_effort:
        overrides["reasoning_effort"] = reasoning_effort
    extra_agent_kwargs = {
        "session_db": None,
        "skip_context_files": True,
        "load_soul_identity": True,
    }
    if ephemeral_system_prompt:
        extra_agent_kwargs["ephemeral_system_prompt"] = ephemeral_system_prompt
    return AgentConfig(
        base_url=endpoint,
        api_key=api_key,
        model=model,
        session_id=session_id,
        home=prepare_home(),
        enabled_toolsets=(),
        max_iterations=int(getattr(settings, "AI_AGENT_HERMES_MAX_ITERATIONS", 15)),
        request_overrides=overrides,
        extra_agent_kwargs=extra_agent_kwargs,
    )


def build_telemetry(agent_config, agent_code, username):
    from hermes_core import TelemetryConfig

    enabled = bool(getattr(settings, "AI_AGENT_OTEL_ENABLED", False))
    if enabled:
        from bkai_otel_hermes import instrument_sdk
        from opentelemetry import trace

        if not instrument_sdk(tracer_provider=trace.get_tracer_provider()):
            raise ImproperlyConfigured("Hermes 观测初始化失败，请检查宿主 TracerProvider 或 OTLP 配置")
    return TelemetryConfig(
        enabled=enabled,
        agent_id=agent_code,
        agent_name=str(getattr(agent_config, "agent_name", "") or agent_code),
        agent_version=str(getattr(settings, "VERSION", "") or ""),
        provider_name=resolve_hermes_provider_name(),
        user_id=username,
        user_name=username,
        capture_content=bool(getattr(settings, "AI_AGENT_OTEL_CAPTURE_CONTENT", False)),
    )


class HermesChatExecutor:
    def __init__(
        self,
        interface,
        session_code,
        agent_code,
        username,
        context,
        config_manager,
        temperature=0.3,
        extra_tools=None,
        extra_system_prompt=None,
        evidence_store=None,
        host_tools_only: bool | None = None,
    ):
        self.interface = interface
        self.session_code = session_code
        self.agent_code = agent_code
        self.username = username
        self.context = context
        self.config_manager = config_manager
        self.temperature = temperature
        self.extra_tools = list(extra_tools or [])
        self.extra_system_prompt = extra_system_prompt or ""
        self.evidence_store = evidence_store
        self.host_tools_only = (
            bool(getattr(settings, "AI_AGENT_HERMES_HOST_TOOLS_ONLY", True))
            if host_tools_only is None
            else bool(host_tools_only)
        )
        self.on_error = None

    def prepare(self):
        from hermes_core import HermesAgent, HermesTool

        config = self.config_manager.get_config(self.agent_code, self.interface.api_client)
        prompt, history, message = convert_session_context(self.context)
        structured = []
        if not self.host_tools_only:
            from aidev_agent.packages.langchain.tools.base import make_mcp_tools

            structured = [self.interface.api_client.construct_tool(code) for code in config.tool_codes or []]
            if config.mcp_server_config:
                from ai_agent.core.custom_config_manager import MCP_CONNECTION_ALLOWED_KEYS

                selected_map = getattr(config, "mcp_server_selected_tools", None) or {}
                for server_name, raw_server_cfg in config.mcp_server_config.items():
                    if not isinstance(raw_server_cfg, dict):
                        continue
                    selected_tools = selected_map.get(server_name)
                    if selected_tools is None:
                        selected_tools = raw_server_cfg.get("selected_tools")
                    sanitized_cfg = {k: v for k, v in raw_server_cfg.items() if k in MCP_CONNECTION_ALLOWED_KEYS}
                    try:
                        loaded_tools = make_mcp_tools({server_name: sanitized_cfg})
                    except Exception as error:
                        logger.warning(
                            "HermesChatExecutor: failed to load MCP server [%s] (%s), skipping remote MCP tools",
                            server_name,
                            type(error).__name__,
                        )
                        continue
                    if isinstance(selected_tools, list) and selected_tools:
                        allowed = {str(item) for item in selected_tools if item}
                        loaded_tools = [tool for tool in loaded_tools if getattr(tool, "name", "") in allowed]
                    structured.extend(loaded_tools)
        tools = tools_to_hermes(structured, evidence_store=self.evidence_store)
        knowledgebases = list(getattr(config, "knowledgebase_ids", None) or [])
        knowledge_ids = list(getattr(config, "knowledge_ids", None) or [])
        if knowledgebases or knowledge_ids:

            def knowledge_query(query):
                return self.interface.api_client.knowledge_query(
                    {
                        "knowledgebase_ids": knowledgebases,
                        "knowledge_ids": knowledge_ids,
                        "query": query,
                        "type": "knowledge",
                    }
                )

            name, index = "aidev_knowledge_query", 1
            while any(tool.name == name for tool in tools):
                name, index = f"aidev_knowledge_query_{index}", index + 1
            tools.append(
                HermesTool(
                    name=name,
                    description="查询当前智能体已挂载的知识库，返回相关知识片段。",
                    parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
                    handler=knowledge_query,
                )
            )
        if self.extra_tools:
            # Trusted local publishing tools reserve their names over conflicting remote MCP tools.
            reserved_names = {tool.name for tool in self.extra_tools}
            tools = [tool for tool in tools if tool.name not in reserved_names]
            tools.extend(self.extra_tools)
        # SDK 会话与插件内部状态也按当前身份隔离；业务历史只从平台恢复。
        sdk_session = hashlib.sha256(f"{self.username}\0{self.session_code}".encode()).hexdigest()
        # 稳定 system_prompt 仅承载静态角色设定以保护 Prefix Cache；动态上下文通过 SDK ephemeral_system_prompt 每轮注入。
        use_aidev_role = bool(getattr(settings, "AI_AGENT_USE_AIDEV_ROLE_PROMPT", True))
        if use_aidev_role:
            static_prompt = prompt or config.role_prompt or None
        else:
            static_prompt = prompt if (prompt and prompt != config.role_prompt) else None
        ephemeral_prompt = merge_system_prompt(HISTORY_INSTRUCTION, self.extra_system_prompt)
        model_config = build_model_config(
            sdk_session,
            config.llm_model_name,
            self.interface.app_code,
            self.interface.app_secret,
            self.temperature,
            ephemeral_system_prompt=ephemeral_prompt,
        )
        agent = HermesAgent(
            model_config, tools=tools, telemetry=build_telemetry(config, self.agent_code, self.username)
        )
        return agent, static_prompt, history, message

    def execute_invoke(self):
        agent = None
        try:
            agent, prompt, history, message = self.prepare()
            result = agent.run(message, history=history, system_prompt=prompt)
            # 会话内容仍由现有调用方创建和更新，执行接口不能重复写入 AI 消息。
            return {
                "choices": [{"delta": {"role": "assistant", "content": result.text}}],
                "model": agent.config.model,
                "id": uuid4().hex,
                "usage": dict(result.usage or {}),
            }
        except Exception as error:
            logger.error("Hermes completion failed (%s)", type(error).__name__)
            raise RuntimeError("智能体执行失败，请稍后重试或联系管理员查看 Trace") from None
        finally:
            if agent is not None:
                agent.close()

    def execute_stream(self):
        request_context = contextvars.copy_context()
        # 配置和工具在请求阶段装配，避免延迟生成器丢失请求身份。
        try:
            prepared = self.prepare()
        except Exception as error:
            logger.error("Hermes preparation failed (%s)", type(error).__name__)
            raise RuntimeError("智能体初始化失败，请联系管理员查看运行配置") from None
        return iterate_in_context(self._stream(*prepared), request_context, prepared[0].close)

    def _stream(self, agent, prompt, history, message):
        from ai_agent.services.agui import public_tool_call

        parts, completed = [], False
        started = time.monotonic()
        events = None
        try:
            events = agent.stream(
                message,
                history=history,
                system_prompt=prompt,
                heartbeat_interval_seconds=float(getattr(settings, "AI_AGENT_STREAM_HEARTBEAT_INTERVAL_SECONDS", 10)),
            )
            for event in events:
                if event.type == "text_delta":
                    parts.append(event.delta)
                    yield _sse("text", content=event.delta, cover=False)
                elif event.type in ("tool_start", "tool_end"):
                    call = event.tool_call
                    tool_call = public_tool_call(call, "start" if event.type == "tool_start" else "end")
                    if event.type == "tool_start":
                        text = json.dumps(
                            {"action": call.name, "action_input": json.loads(tool_call["arguments"])},
                            ensure_ascii=False,
                        )
                    else:
                        text = "工具执行结束；回答将引用本轮结果。"
                    yield _sse("think", content=f"\n```json\n{text}\n```\n", cover=False, tool_call=tool_call)
                elif event.type == "heartbeat":
                    yield ": heartbeat\n\n"
                elif event.type == "error":
                    raise RuntimeError("SDK 返回执行失败")
                elif event.type == "done":
                    if not parts and event.result is not None and event.result.text:
                        parts.append(event.result.text)
                        yield _sse("text", content=event.result.text, cover=False)
                    content = "".join(parts)
                    completed = True
                    yield _sse("think", content="\n", cover=False, elapsed_time=(time.monotonic() - started) * 1000)
                    yield _sse("done", content=content, cover=False)
            if not completed:
                raise RuntimeError("SDK 流缺少完成事件")
        except GeneratorExit:
            agent.interrupt()
            raise
        except Exception as error:
            logger.error("Hermes completion failed (%s)", type(error).__name__)
            if self.on_error is not None:
                self.on_error(RuntimeError("智能体执行失败"))
            yield _error()
        finally:
            try:
                close = getattr(events, "close", None)
                if callable(close):
                    close()
            finally:
                agent.close()
        yield "data: [DONE]\n\n"


def create_chat_completion(
    interface,
    *,
    session_code,
    execute_kwargs,
    agent_code,
    username,
    temperature,
    switch_agent_by_scene,
    agui_history=None,
    agui_run=None,
    bk_biz_id=None,
):
    from aidev_agent.services.agent import AgentInstanceFactory

    from ai_agent.core.custom_config_manager import CustomConfigManager
    from ai_agent.services.generative_ui import TurnEvidenceStore, TurnPublicationCollector, generative_ui_enabled
    from ai_agent.services.metrics_reporter import EnhancedStreamingResponseWrapper, StreamingMetricsTracker
    from ai_agent.services.tool_presentation import build_generative_ui_tools, build_runtime_system_prompt

    require_runtime()

    config_manager = CustomConfigManager.for_request()
    session = interface.retrieve_chat_session(session_code)
    factory = AgentInstanceFactory(
        agent_code=agent_code,
        session_code=session_code,
        resource_manager=interface.api_client,
        config_manager_class=config_manager,
        switch_agent_by_scene=switch_agent_by_scene,
        is_temporary=bool((session.get("data") or {}).get("is_temporary", False)),
    )
    prepared = factory._build_from_session()
    factory.handle_agent_switch(prepared["session_context_data"], prepared["agent_code"], prepared["switch_agent"])

    collector = None
    genui_tools = []
    if agui_history is not None and execute_kwargs.get("stream", False) and generative_ui_enabled():
        collector = TurnPublicationCollector(
            session_code=session_code,
            username=username,
            bk_biz_id=bk_biz_id,
            turn_id=getattr(agui_history, "turn_id", ""),
        )
        genui_tools = build_generative_ui_tools(collector)

    evidence_store = (
        collector.evidence_store
        if collector is not None
        else TurnEvidenceStore(session_code=session_code, username=username, bk_biz_id=bk_biz_id)
    )
    inline_obs_tools = []
    if getattr(settings, "AI_AGENT_INLINE_OBSERVABILITY_TOOLS_ENABLED", True) and bk_biz_id is not None:
        from ai_agent.services.observability_tools import build_inline_observability_tools

        inline_obs_tools = build_inline_observability_tools(
            bk_biz_id=bk_biz_id,
            evidence_store=evidence_store,
        )
    extra_tools = [*inline_obs_tools, *genui_tools]
    extra_system_prompt = build_runtime_system_prompt(
        bk_biz_id=bk_biz_id,
        mounted_tool_names=[tool.name for tool in extra_tools],
        include_generative_ui=bool(genui_tools),
    )

    executor = HermesChatExecutor(
        interface,
        session_code,
        prepared["agent_code"],
        username,
        prepared["session_context_data"],
        config_manager,
        temperature,
        extra_tools=extra_tools,
        extra_system_prompt=extra_system_prompt,
        evidence_store=evidence_store,
    )
    if not execute_kwargs.get("stream", False):
        return executor.execute_invoke()
    tracker = StreamingMetricsTracker(
        ai_metrics_reporter=interface.metrics_reporter,
        resource_name="CreateChatCompletionResource",
        agent_code=prepared["agent_code"],
        username=username,
    )
    executor.on_error = tracker.on_streaming_error
    try:
        stream = executor.execute_stream()
        if agui_history is not None:
            from ai_agent.services.agui import stream_events

            def on_agui_error(error):
                if not tracker.error_occurred:
                    tracker.on_streaming_error(error)

            stream = stream_events(
                session_code,
                stream,
                agui_history,
                agui_run,
                on_agui_error,
                generative_ui_collector=collector,
            )
        return EnhancedStreamingResponseWrapper(stream, tracker).as_streaming_response()
    except Exception:
        if agui_run is not None:
            agui_run.close()
        raise

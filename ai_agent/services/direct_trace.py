"""直达查询绕过 Hermes 的模型循环，只为实际执行的工具补充 GenAI Span。"""

from contextlib import contextmanager
from contextvars import ContextVar
import logging

from django.conf import settings
from opentelemetry import trace

logger = logging.getLogger("ai_whale")
_turn = ContextVar("direct_turn", default=None)
_PENDING = {"analysis_task_missing", "no_precomputed_analysis", "running"}
_EXECUTION_FAILED = "tool_execution_failed"
_ERRORS = {
    "permission_denied",
    "authorization_unavailable",
    "incident_permission_denied",
    "incident_authorization_unavailable",
    "timeout",
    "alert_analysis_timeout",
    "alert_analysis_upstream_error",
    "alert_analysis_failed",
    "alert_analysis_subject_mismatch",
    "unexpected_mock_result",
    "alert_lookup_failed",
    "storage_error",
    "validation_error",
    "not_found",
}


@contextmanager
def direct_turn(span, agent_code, session_code):
    span.set_attribute("gen_ai.operation.name", "invoke_agent")
    span.set_attribute("gen_ai.agent.id", agent_code)
    span.set_attribute("gen_ai.agent.name", agent_code)
    span.set_attribute("gen_ai.agent.description", "按固定问法直接查询告警数据，本轮未调用模型。")
    if version := getattr(settings, "VERSION", ""):
        span.set_attribute("gen_ai.agent.version", str(version))
    span.set_attribute("bk.turn.route", "direct_diagnosis")
    token = _turn.set((session_code, span) if span.is_recording() else None)
    try:
        yield span
    except GeneratorExit:
        span.set_attribute("bk.turn.outcome", "cancelled")
        raise
    except Exception:
        span.set_attribute("bk.turn.outcome", "error")
        span.set_status(trace.StatusCode.ERROR)
        raise
    finally:
        _turn.reset(token)


def alert_timing_span():
    """保留已有轮次耗时字段的归属，即使当前执行上下文已进入工具子节点。"""
    turn = _turn.get()
    return turn[1] if turn else trace.get_current_span()


def _capture(span, tool, name, arguments, result):
    from bkai_otel_hermes.bootstrap import get_content_policy
    from bkai_otel_hermes.content import captured_array, captured_json

    policy = get_content_policy()
    if policy.tool_content:
        # 仅展示入参结构和查询结果摘要，不采集告警标识、查询条件、日志、卡片或权限链接。
        args = {key: "[REDACTED]" for key in arguments}
        if "components" in arguments:
            args["components"] = arguments["components"]
        span.set_attribute("gen_ai.tool.call.arguments", captured_json(args, policy.max_length))
        span.set_attribute("gen_ai.tool.call.result", captured_json(result, policy.max_length))
    if not policy.tool_definitions or name == "alert_graph_query":
        # 告警原图是宿主内部查询，没有独立的工具定义。
        return
    if name == tool.name:
        description, parameters = tool.description, tool.parameters
    else:
        from kernel_api.unified_mcp.registry import get_tool_registry

        target = get_tool_registry().get(name)
        description, parameters = target.description, target.input_schema
    definition = {"type": "function", "name": name, "description": description, "parameters": parameters}
    span.set_attribute("gen_ai.tool.definitions", captured_array([definition], policy.max_length))


@contextmanager
def direct_tool_span(tool, call, arguments):
    """调用 ID 与 AG-UI 共用。作用域只包住处理函数，不跨流式事件或历史写入。"""
    turn = _turn.get()
    if turn is None:
        yield
        return
    from ai_agent.services.tool_presentation import tool_display_name

    name = call.arguments["tool_name"] if call.name == "execute_tool" else call.name
    title = "查询告警原图" if name == "alert_graph_query" else tool_display_name(call.name, call.arguments)
    tracer = trace.get_tracer("bkmonitor.ai_whale")
    with tracer.start_as_current_span(
        f"execute_tool {name}",
        attributes={
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.conversation.id": turn[0],
            "gen_ai.tool.name": name,
            "gen_ai.tool.type": "function",
            "gen_ai.tool.description": title,
            "gen_ai.tool.call.id": call.id,
        },
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield
        except Exception:
            span.set_attribute("error.type", _EXECUTION_FAILED)
            span.set_attribute("bk.observability.outcome", _EXECUTION_FAILED)
            span.set_status(trace.StatusCode.ERROR)
            raise
        if not span.is_recording():
            return
        receipt = call.result
        error = receipt.get("error")
        if isinstance(error, str) and error in _PENDING:
            status = error
        elif error or receipt.get("isError"):
            status = error if isinstance(error, str) and error in _ERRORS else _EXECUTION_FAILED
            span.set_attribute("error.type", status)
            span.set_status(trace.StatusCode.ERROR)
        elif receipt.get("host_truncation") or receipt.get("status") == "partial_result":
            status = "partial_result"
        else:
            status = "staged" if receipt.get("status") == "staged" else "success"
        span.set_attribute("bk.observability.outcome", status)
        result = {"status": status}
        if type(receipt.get("card_count")) is int:
            result["card_count"] = receipt["card_count"]
        try:
            _capture(span, tool, name, arguments, result)
        except Exception as exc:
            logger.warning("Direct tool telemetry unavailable (%s)", type(exc).__name__)

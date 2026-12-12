"""只对完整匹配的诊断请求直接执行已挂载的只读工具，其他请求保留模型推理。"""

import json
import logging
import re
import time
from types import SimpleNamespace
from uuid import uuid4

from asgiref.sync import async_to_sync

from ai_agent.services.agui import public_tool_call
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, GENERATIVE_UI_PUBLICATION_MARKER

logger = logging.getLogger("ai_whale")
_REPORT = re.compile(r"帮我分析(?:一下)?告警ID为([0-9]{1,32})的告警事件[。？]?")
_PANEL = re.compile(r"查看告警 ([0-9]{1,32}) 的 (Trace|日志|异常维度|事件) 分析")
_PANELS = {"Trace": "trace", "日志": "log", "异常维度": "dimension", "事件": "event"}
REPORT_REPLY = "已读取这条告警的独立分析，详情见下方卡片。"


def diagnosis_arguments(question):
    if not isinstance(question, str):
        return None
    if match := _REPORT.fullmatch(question.strip()):
        return {"alert_id": match[1], "components": ["report"]}
    if match := _PANEL.fullmatch(question.strip()):
        return {"alert_id": match[1], "components": [_PANELS[match[2]]]}
    return None


def report_suggestions(exchange, last_record):
    """仅对真实、成功且已落库的整份报告推荐已展示的面板。"""
    args = diagnosis_arguments(exchange["question"])
    if not args or args["components"] != ["report"] or exchange["answer"] != REPORT_REPLY:
        return None
    extra = (last_record.get("property") or {}).get("extra") or {}
    refs = extra.get(GENERATIVE_UI_EXTRA_KEY) or []
    cards = {ref.get("card_type") for ref in refs if isinstance(ref, dict)}
    if not cards:
        return None
    alert_id = args["alert_id"]
    # 留一个快速查看入口，其余问题引导查证或对比，避免三个按钮都只重复已有卡片。
    questions = []
    for label, name in _PANELS.items():
        if f"alert_{name}" in cards:
            questions.append(f"查看告警 {alert_id} 的 {label} 分析")
            break
    if {"alert_trace", "alert_log"} <= cards:
        questions.append("报错日志和异常 Trace 能通过 trace_id 对应上吗？")
    elif "alert_trace" in cards:
        questions.append("哪一段调用最先报错？有对应的 Span 证据吗？")
    elif "alert_log" in cards:
        questions.append("哪些错误日志只在告警时段出现？")
    elif "alert_dimension" in cards:
        questions.append("异常集中在哪些实例？其他实例同期表现如何？")
    questions.extend(
        ["这条告警的触发和状态变化时间线是怎样的？", "能查一下告警时段的指标趋势吗？", "如何验证这条告警的原因？"]
    )
    return questions[:3]


def _reply(receipt, component):
    if receipt.get(GENERATIVE_UI_PUBLICATION_MARKER) and receipt.get("card_count"):
        if receipt.get("is_mock") or receipt.get("source_type") == "mock":
            return "下方是测试数据，不能作为真实告警的诊断依据。"
        if component == "report":
            return REPORT_REPLY
        return "以下是这条告警已有的分析明细。"
    return {
        "permission_denied": "当前用户无权查看该告警，请核对所属空间和告警查看权限。",
        "authorization_unavailable": "权限服务暂时不可用，请稍后重试。",
        "running": "这条告警仍在分析中，请稍后再查看。",
        "not_found": "未找到这条告警，请核对告警 ID。",
        "analysis_task_missing": "这条告警还没有独立分析任务，可先查询告警详情。",
        "no_precomputed_analysis": "暂无对应的分析结果，可继续查询这条告警的原始观测数据。",
        "unexpected_mock_result": "分析服务返回了测试数据或无效来源，已停止展示，请检查数据源配置。",
        "alert_analysis_timeout": "读取独立分析超时，请稍后重试，或先查看告警详情。",
        "alert_lookup_failed": "暂时无法读取告警详情，请稍后重试。",
        "alert_analysis_failed": "这条告警的独立分析失败，可继续查询原始观测数据。",
    }.get(receipt.get("error"), "暂时无法读取告警分析，请稍后重试。")


def _record_messages(span, question, answer):
    # 复用 SDK 采集开关、脱敏和长度限制。直接查询不产生模型调用或 Token。
    if span is None or not span.is_recording():
        return
    try:
        from bkai_otel_hermes.bootstrap import get_content_policy
        from bkai_otel_hermes.content import captured_messages

        policy = get_content_policy()
        if policy.messages:
            for key, role, value in (("input", "user", question), ("output", "assistant", answer)):
                messages = [{"role": role, "parts": [{"type": "text", "content": value}]}]
                span.set_attribute(f"gen_ai.{key}.messages", captured_messages(messages, policy.max_length))
    except Exception as error:
        logger.warning("Direct diagnosis telemetry unavailable (%s)", type(error).__name__)


def diagnosis_events(tool, arguments, question, span):
    call = SimpleNamespace(id=uuid4().hex, name=tool.name, arguments=arguments)
    yield {"event": "think", "tool_call": public_tool_call(call, "start")}
    started = time.monotonic()
    call.result = async_to_sync(tool.handler)(**arguments)
    call.elapsed_ms = round((time.monotonic() - started) * 1000)
    receipt = json.loads(call.result)
    # A failed multi-card write may have staged only part of the report. Never commit that turn.
    if receipt.get("error") in {"storage_error", "validation_error"}:
        raise RuntimeError("告警分析卡片登记失败")
    yield {"event": "think", "tool_call": public_tool_call(call, "end")}
    answer = _reply(receipt, arguments["components"][0])
    _record_messages(span, question, answer)
    if span is not None:
        span.set_attribute("bk.turn.outcome", "error" if receipt.get("isError") else "complete")
    yield {"event": "text", "content": answer, "cover": False}
    yield {"event": "done", "content": answer, "cover": False}

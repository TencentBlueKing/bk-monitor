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
    return report_questions(args["alert_id"], refs)


def report_questions(alert_id, refs):
    """实时回复和历史会话共用同一组基于已保存卡片的追问。"""
    cards = {ref.get("card_type") for ref in refs if isinstance(ref, dict)}
    if not cards:
        return None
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
        [f"查看告警 {alert_id} 的指标趋势", "这条告警的触发和状态变化时间线是怎样的？", "如何验证这条告警的原因？"]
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
    report_alert_id = arguments["alert_id"] if answer == REPORT_REPLY else None
    yield from _finish(question, answer, span, receipt.get("isError"), report_alert_id=report_alert_id)


def _finish(question, answer, span, failed=False, *, report_alert_id=None):
    _record_messages(span, question, answer)
    if span is not None:
        span.set_attribute("bk.turn.outcome", "error" if failed else "complete")
    yield {"event": "text", "content": answer, "cover": False}
    yield {"event": "done", "content": answer, "cover": False, "report_alert_id": report_alert_id}


def prepare_trend(alert_id, tools, collector):
    """用真实详情确定能否还原告警主曲线，复杂告警交回原模型流程。"""
    from ai_agent.services.alert_metric_query import alert_metric_query

    mounted = {tool.name: tool for tool in tools}
    execute, publish = mounted.get("execute_tool"), mounted.get("publish_metric_series_card")
    if not execute or not publish:
        return None
    info = execute.handler(tool_name="get_alert_info", tool_args={"id": alert_id})
    if info.get("isError"):
        return {"error": info.get("error")}
    if info.get("status") != "success" or info.get("host_truncation"):
        return None
    # 不用可能被模型上下文长度限制截断的表达式。
    entry = collector.evidence_store.get(info.get("result_ref"))
    if not entry or entry["tool_name"] != "get_alert_info":
        return None
    query = alert_metric_query(entry["data"], alert_id=alert_id, bk_biz_id=collector.bk_biz_id)
    if not query:
        return None
    return {"execute": execute, "publish": publish, "query": query, "store": collector.evidence_store}


def trend_events(plan, question, span):
    from ai_agent.services.alert_diagnosis_cards import summarize_metric_series

    if span is not None:
        span.set_attribute("bk.turn.route", "direct_alert_trend")
    if "error" in plan:
        yield from _finish(question, _reply(plan, "report"), span, True)
        return
    query = plan["query"]
    call = SimpleNamespace(
        id=uuid4().hex,
        name="execute_tool",
        arguments={"tool_name": query["tool_name"], "time_range": query["time_range"]},
    )
    yield {"event": "think", "tool_call": public_tool_call(call, "start")}
    started = time.monotonic()
    result = plan["execute"].handler(**query)
    call.elapsed_ms = round((time.monotonic() - started) * 1000)
    ref = result.get("result_ref")
    # 工具历史仅保存查询状态，不写入原始点列、表达式和维度值。
    call.result = {k: result[k] for k in ("status", "result_ref", "error", "isError") if k in result}
    yield {"event": "think", "tool_call": public_tool_call(call, "end")}
    if result.get("isError"):
        answer = {
            "permission_denied": "当前用户没有查看该指标的权限。",
            "authorization_unavailable": "暂时无法核实指标查看权限，请稍后重试。",
        }.get(result.get("error"), "暂时无法查询告警原图，请稍后重试。")
        yield from _finish(question, answer, span, True)
        return
    entry = plan["store"].get(ref)
    data = entry["data"] if entry and entry["tool_name"] == "execute_range_query" else None
    if (
        result.get("status") != "success"
        or result.get("host_truncation")
        or not isinstance(data, dict)
        or data.get("truncated")
        or data.get("is_partial")
    ):
        yield from _finish(question, "未取得完整的指标查询结果，暂时无法确认峰值。", span, True)
        return
    series = data.get("series")
    if not isinstance(series, list) or not series:
        yield from _finish(question, "告警时段按原图条件未查到曲线，无法确认峰值。", span)
        return
    summaries = summarize_metric_series(series)
    if any(s.get("invalid") for s in summaries) or not any(s.get("valid_count") for s in summaries):
        yield from _finish(question, "告警时段缺少可用的指标采样点，无法确认峰值。", span)
        return
    args = {"result_ref": ref, "title": "告警时段指标趋势"}
    publish = plan["publish"]
    call = SimpleNamespace(id=uuid4().hex, name=publish.name, arguments=args)
    yield {"event": "think", "tool_call": public_tool_call(call, "start")}
    started = time.monotonic()
    call.result = async_to_sync(publish.handler)(**args)
    call.elapsed_ms = round((time.monotonic() - started) * 1000)
    receipt = json.loads(call.result)
    yield {"event": "think", "tool_call": public_tool_call(call, "end")}
    if not receipt.get(GENERATIVE_UI_PUBLICATION_MARKER):
        yield from _finish(question, "已查到指标，但趋势图保存失败，请稍后重试。", span, True)
        return
    answer = "已按告警原图的条件和聚合方式查询，分组曲线见下方。"
    if len(summaries) == 1:
        row = summaries[0]
        answer = f"按告警原图查询，{row['valid_count']} 个有效采样点的峰值为 {row['max'][0]}，最后一个有效值为 {row['last_valid'][0]}。"
    yield from _finish(question, answer, span)

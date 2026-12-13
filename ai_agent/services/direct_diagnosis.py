"""只对完整匹配的诊断请求直接执行已挂载的只读工具，其他请求保留模型推理。"""

from datetime import datetime, timedelta, timezone
import json
import logging
import re
import time
from types import SimpleNamespace
from uuid import uuid4

from asgiref.sync import async_to_sync

from ai_agent.services.agui import public_tool_call
from ai_agent.services.alert_instances import InstanceQuery, instance_alert_id
from ai_agent.services.alert_log_query import AlertLogScope, LogScopeError, log_alert_id, trace_log_alert_id
from ai_agent.services.alert_metric_query import graph_unit, threshold_alert_id, threshold_comparison, trend_alert_id
from ai_agent.services.alert_questions import alert_question_key, suggestion_question
from ai_agent.services.alert_timeline import alert_timeline, timeline_alert_id
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, GENERATIVE_UI_PUBLICATION_MARKER

logger = logging.getLogger("ai_whale")
_REPORT = re.compile(r"(?:帮我)?分析(?:一下)?告警([0-9]{1,32})(?:的告警事件)?")
_PANEL = re.compile(r"查看告警([0-9]{1,32})的(trace|日志|异常维度|事件)分析")
_PANELS = {"trace": "trace", "日志": "log", "异常维度": "dimension", "事件": "event"}
PANEL_REPLY = "以下是这条告警已有的分析明细。"
_TIMELINE_INTRO = "以下是监控记录的时间线。\n\n"
_TIMELINE_NOTES = {
    "analysis_task_missing": "这条告警还没有独立分析任务。",
    "no_precomputed_analysis": "暂时没有可展示的独立分析结论。",
    "running": "这条告警仍在分析中。",
    "alert_analysis_timeout": "读取独立分析超时，暂时无法确认原因。",
    "alert_analysis_upstream_error": "独立分析服务暂时不可用，暂时无法确认原因。",
}
REPORT_REPLY = "已读取这条告警的独立分析，详情见下方卡片。"


def diagnosis_arguments(question):
    key = alert_question_key(question)
    if match := _REPORT.fullmatch(key):
        return {"alert_id": match[1], "components": ["report"]}
    if match := _PANEL.fullmatch(key):
        return {"alert_id": match[1], "components": [_PANELS[match[2]]]}
    return None


def report_suggestions(exchange, last_record, recent_questions=()):
    extra = (last_record.get("property") or {}).get("extra") or {}
    return direct_questions(
        exchange["question"], exchange["answer"], extra.get(GENERATIVE_UI_EXTRA_KEY) or [], recent_questions
    )


def direct_questions(question, answer, refs, recent_questions=()):
    """实时与历史回复使用相同的告警 ID。不要向用户重复推荐刚看的内容。"""
    cards = {ref.get("card_type") for ref in refs if isinstance(ref, dict)}
    question = suggestion_question(question, answer)
    if args := diagnosis_arguments(question):
        view = args["components"][0]
        expected = REPORT_REPLY if view == "report" else PANEL_REPLY
        alert_id = args["alert_id"]
        if (
            view == "report"
            and not cards
            and any(answer.startswith(f"{note}{_TIMELINE_INTRO}告警 {alert_id} ") for note in _TIMELINE_NOTES.values())
        ):
            view = "timeline"
        elif not cards or answer != expected:
            return None
    elif alert_id := instance_alert_id(question):
        if not answer.startswith(f"告警 {alert_id} 的服务 "):
            return None
        view = "instances"
    elif alert_id := trace_log_alert_id(question):
        if not answer.startswith(f"告警 {alert_id} 的日志与 Trace"):
            return None
        view = "trace_match"
    elif alert_id := log_alert_id(question):
        if not answer.startswith(f"告警 {alert_id} 期间（北京时间"):
            return None
        view = "logs"
    elif alert_id := trend_alert_id(question):
        if "metric_series" not in cards:
            return None
        view = "trend"
    elif alert_id := threshold_alert_id(question):
        if not answer.startswith(f"告警 {alert_id} 的有效采样峰值为"):
            return None
        view = "threshold"
    elif alert_id := timeline_alert_id(question):
        if not answer.startswith(f"告警 {alert_id} "):
            return None
        view = "timeline"
    else:
        return None

    target = f"告警 {alert_id}"
    timeline = f"查看{target} 的时间线"
    trend = f"查看{target} 的指标趋势"
    logs = f"{target} 期间有哪些异常日志？"
    affected = f"{target} 影响了哪些实例？"
    changes = f"{target} 发生前后有哪些变更？"
    if view == "instances":
        candidates = [timeline, trend, logs, changes]
    elif view in ("logs", "trace_match"):
        candidates = [timeline, trend, affected, changes]
        if view == "logs" and "log_records" in cards and "个不同的 Trace ID" in answer:
            candidates.insert(0, f"{target} 的错误日志能和 Trace 对上吗？")
    elif view == "trend":
        candidates = [timeline, logs, affected, changes]
    elif view == "threshold":
        candidates = [trend, timeline, logs, affected, changes]
    elif view == "timeline":
        candidates = [trend, logs, affected, changes]
    else:
        candidates = [timeline, _evidence_question(cards, target), trend, logs, affected]
    recent = {alert_question_key(item) for item in recent_questions}
    return [item for item in candidates if alert_question_key(item) not in recent][:3]


def _evidence_question(cards, target):
    if {"alert_trace", "alert_log"} <= cards:
        return f"{target} 的日志能按 trace_id 关联吗？"
    if "alert_trace" in cards:
        return f"{target} 哪个 Span 最先报错？有何证据？"
    if "alert_log" in cards:
        return f"哪些错误日志只在{target} 期间出现？"
    if "alert_dimension" in cards:
        return f"{target} 集中在哪些实例？其他实例同期表现如何？"
    return f"如何验证{target} 的原因？"


def _reply(receipt, component):
    if receipt.get(GENERATIVE_UI_PUBLICATION_MARKER) and receipt.get("card_count"):
        if receipt.get("is_mock") or receipt.get("source_type") == "mock":
            return "下方是测试数据，不能作为真实告警的诊断依据。"
        if component == "report":
            return REPORT_REPLY
        return PANEL_REPLY
    return {
        "permission_denied": "当前用户无权查看该告警，请核对所属空间和告警查看权限。",
        "authorization_unavailable": "权限服务暂时不可用，请稍后重试。",
        "running": "这条告警仍在分析中，请稍后再查看。",
        "not_found": "未找到这条告警，请核对告警 ID。",
        "analysis_task_missing": "这条告警还没有独立分析任务，可先查询告警详情。",
        "no_precomputed_analysis": "暂无对应的分析结果，可继续查询这条告警的原始观测数据。",
        "alert_analysis_subject_mismatch": "无法确认分析结果属于这条告警，已停止展示。请核对告警 ID 后重试。",
        "unexpected_mock_result": "分析服务返回了测试数据或无效来源，已停止展示，请检查数据源配置。",
        "alert_analysis_timeout": "读取独立分析超时，请稍后重试，或先查看告警详情。",
        "timeout": "读取告警详情超时，请稍后重试。",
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
    component = arguments["components"][0]
    summary = receipt.get("alert_summary") or {}
    note = _TIMELINE_NOTES.get(receipt.get("error"))
    timeline = summary.get("timeline") if summary.get("alert_id") == arguments["alert_id"] else None
    if component == "report" and note and timeline:
        # The user sees the timeline in the reply. Keep the tool summary free of duplicate data and model instructions.
        call.result = {"status": receipt["error"], "message": note}
        if receipt["error"] in {"alert_analysis_timeout", "alert_analysis_upstream_error"}:
            # 时间线来自监控，不能把分析服务失败记录成发卡成功。
            call.result["isError"] = True
            if code := receipt.get("upstream_http_status"):
                call.result["upstream_http_status"] = code
        if span is not None:
            span.set_attribute("bk.turn.route", "direct_alert_report_timeline")
        answer = f"{note}{_TIMELINE_INTRO}{timeline}"
        failed = False
    else:
        answer = _reply(receipt, component)
        failed = receipt.get("isError")
    yield {"event": "think", "tool_call": public_tool_call(call, "end")}
    yield from _finish(question, answer, span, failed)


def _finish(question, answer, span, failed=False):
    _record_messages(span, question, answer)
    if span is not None:
        span.set_attribute("bk.turn.outcome", "error" if failed else "complete")
    yield {"event": "text", "content": answer, "cover": False}
    yield {"event": "done", "content": answer, "cover": False, "direct_answer": not failed}


def _read(execute, query):
    call = SimpleNamespace(
        id=uuid4().hex,
        name="execute_tool",
        arguments={k: query[k] for k in ("tool_name", "time_range") if k in query},
    )
    yield {"event": "think", "tool_call": public_tool_call(call, "start")}
    started = time.monotonic()
    result = execute.handler(**query)
    call.elapsed_ms = round((time.monotonic() - started) * 1000)
    # 工具历史仅保存查询状态，不写入原始点列、表达式和维度值。
    call.result = {k: result[k] for k in ("status", "result_ref", "error", "isError") if k in result}
    yield {"event": "think", "tool_call": public_tool_call(call, "end")}
    return result


def timeline_events(execute, alert_id, collector, question, span):
    if span is not None:
        span.set_attribute("bk.turn.route", "direct_alert_timeline")
    result = yield from _read(execute, {"tool_name": "get_alert_info", "tool_args": {"id": alert_id}})
    if result.get("isError"):
        yield from _finish(question, _reply(result, "report"), span, True)
        return
    entry = collector.evidence_store.get(result.get("result_ref"))
    answer = None
    if (
        result.get("status") == "success"
        and not result.get("host_truncation")
        and entry
        and entry["tool_name"] == "get_alert_info"
    ):
        answer = alert_timeline(entry["data"], alert_id=alert_id, bk_biz_id=collector.bk_biz_id)
    yield from _finish(question, answer or "未取得完整的告警时间线，请核对告警详情。", span, not answer)


def _prepare_observation(alert_id, tools, collector, publisher=None):
    mounted = {tool.name: tool for tool in tools}
    execute, publish = mounted.get("execute_tool"), mounted.get(publisher)
    if not execute or (publisher and not publish):
        return None
    info = execute.handler(tool_name="get_alert_info", tool_args={"id": alert_id})
    if info.get("isError"):
        return {"error": info.get("error")}
    if info.get("status") != "success" or info.get("host_truncation"):
        return {"error": "alert_lookup_failed"}
    entry = collector.evidence_store.get(info.get("result_ref"))
    if not entry or entry["tool_name"] != "get_alert_info":
        return {"error": "alert_lookup_failed"}
    return {"execute": execute, "publish": publish, "store": collector.evidence_store, "alert": entry["data"]}


def _publish(publish, ref, title):
    args = {"result_ref": ref, "title": title}
    call = SimpleNamespace(id=uuid4().hex, name=publish.name, arguments=args)
    yield {"event": "think", "tool_call": public_tool_call(call, "start")}
    started = time.monotonic()
    call.result = async_to_sync(publish.handler)(**args)
    call.elapsed_ms = round((time.monotonic() - started) * 1000)
    receipt = json.loads(call.result)
    yield {"event": "think", "tool_call": public_tool_call(call, "end")}
    return receipt.get(GENERATIVE_UI_PUBLICATION_MARKER)


def prepare_instances(alert_id, tools, collector):
    plan = _prepare_observation(alert_id, tools, collector)
    if not plan or "error" in plan:
        return plan
    try:
        query = InstanceQuery.from_alert(plan.pop("alert"), alert_id, collector.bk_biz_id)
    except LogScopeError:
        return {"error": "alert_lookup_failed"}
    return {**plan, "instances": query} if query else None


def instance_events(plan, question, span):
    if span is not None:
        span.set_attribute("bk.turn.route", "direct_alert_instances")
    if "error" in plan:
        yield from _finish(question, _reply(plan, "report"), span, True)
        return
    query = plan["instances"]
    result = yield from _read(plan["execute"], query.query())
    if result.get("isError"):
        message = {
            "permission_denied": "当前用户没有查询该应用 Span 的权限，请核对应用权限。",
            "authorization_unavailable": "暂时无法核实应用权限，请稍后重试。",
            "timeout": "查询告警时段的错误 Span 超时，请稍后重试。",
        }.get(result.get("error"), "暂时无法读取错误 Span，请稍后重试。")
        yield from _finish(question, message, span, True)
        return
    entry = plan["store"].get(result.get("result_ref"))
    answer = None
    if (
        result.get("status") == "success"
        and not result.get("host_truncation")
        and entry
        and entry["tool_name"] == "search_spans"
    ):
        answer = query.summarize(entry["data"])
    yield from _finish(question, answer or "未能核实错误 Span 的范围，请核对告警时段和服务。", span, not answer)


def prepare_logs(alert_id, tools, collector):
    plan = _prepare_observation(alert_id, tools, collector, "publish_log_records_card")
    if not plan or "error" in plan:
        return plan
    try:
        scope = AlertLogScope.from_alert(plan.pop("alert"), alert_id, collector.bk_biz_id)
    except LogScopeError:
        return {"error": "alert_lookup_failed"}
    return {**plan, "scope": scope} if scope else None


def _log_read(plan, query):
    result = yield from _read(plan["execute"], query)
    if result.get("isError"):
        if query["tool_name"] == "get_alert_traces":
            if result.get("error") == "permission_denied":
                raise LogScopeError("当前用户没有查看告警关联 Trace 的权限，请核对告警权限。")
            raise LogScopeError("无法读取告警关联 Trace，请稍后重试。")
        raise LogScopeError(
            {
                "permission_denied": "当前用户没有查看告警关联日志的权限，请核对告警和索引集权限。",
                "authorization_unavailable": "暂时无法核实关联日志权限，请稍后重试。",
                "timeout": "查询告警关联日志超时，请稍后重试。",
            }.get(result.get("error"), "暂时无法查询告警关联日志，请稍后重试。")
        )
    entry = plan["store"].get(result.get("result_ref"))
    data = entry["data"] if entry and entry["tool_name"] == query["tool_name"] else None
    if (
        result.get("status") != "success"
        or result.get("host_truncation")
        or not isinstance(data, list if query["tool_name"] == "get_alert_log_relations" else dict)
        or isinstance(data, dict)
        and (data.get("truncated") or data.get("is_partial"))
    ):
        raise LogScopeError("关联查询结果不完整，请核对告警和时间范围。")
    return entry


def log_events(plan, question, span, *, match_traces):
    if span is not None:
        span.set_attribute("bk.turn.route", "direct_alert_log_traces" if match_traces else "direct_alert_logs")
    if "error" in plan:
        yield from _finish(question, _reply(plan, "report"), span, True)
        return
    scope = plan["scope"]
    try:
        relations = yield from _log_read(
            plan, {"tool_name": "get_alert_log_relations", "tool_args": {"alert_id": scope.alert_id}}
        )
        index_id = scope.index_id(relations["data"])
        fields = yield from _log_read(
            plan, {"tool_name": "get_index_set_fields", "tool_args": {"index_set_id": index_id}}
        )
        entry = yield from _log_read(plan, scope.query(index_id, fields["data"], trace_only=match_traces))
        summary = scope.summarize(entry["data"], trace_only=match_traces)
        if match_traces:
            if summary.trace_counts:
                traces = yield from _log_read(
                    plan, {"tool_name": "get_alert_traces", "tool_args": {"alert_id": scope.alert_id, "limit": "20"}}
                )
                answer = scope.match_traces(summary, traces["data"])
            else:
                answer = f"告警 {scope.alert_id} 的日志与 Trace 暂时无法核对，本次没有带有效 Trace ID 的错误日志样本。"
                if not summary.query_complete:
                    answer += "上游未确认日志查询完成。"
            yield from _finish(question, answer, span)
            return
    except LogScopeError as error:
        yield from _finish(question, str(error), span, True)
        return
    if summary.samples:
        ref = plan["store"].record(
            entry["tool_name"],
            {"total": entry["data"]["total"], "samples": summary.samples},
            arguments=entry["arguments"],
            time_window=entry["time_window"],
        )
        if not (yield from _publish(plan["publish"], ref, "告警时段异常日志")):
            yield from _finish(question, "已查到日志，但样本保存失败，请稍后重试。", span, True)
            return
    yield from _finish(question, summary.answer, span)


def prepare_trend(alert_id, tools, collector):
    """用真实详情确定能否还原告警主曲线，复杂告警交回原模型流程。"""
    from ai_agent.services.alert_metric_query import alert_metric_query

    plan = _prepare_observation(alert_id, tools, collector, "publish_metric_series_card")
    if not plan or "error" in plan:
        return plan
    alert = plan.pop("alert")
    if not alert_metric_query(alert, alert_id=alert_id, bk_biz_id=collector.bk_biz_id):
        return None
    return {
        **plan,
        "query": {"tool_name": "alert_graph_query", "tool_args": {"id": alert_id}},
        "interval": alert["graph_panel"]["targets"][0]["data"]["query_configs"][0]["interval"],
        "start": alert["begin_time"],
        "end": alert["end_time"],
        "latest": alert.get("latest_time"),
    }


def trend_events(plan, question, span, *, comparison_id):
    from ai_agent.services.alert_diagnosis_cards import alert_window_series, summarize_metric_series

    if span is not None:
        span.set_attribute("bk.turn.route", "direct_alert_threshold" if comparison_id else "direct_alert_trend")
    if "error" in plan:
        yield from _finish(question, _reply(plan, "report"), span, True)
        return
    query = plan["query"]
    result = yield from _read(plan["execute"], query)
    ref = result.get("result_ref")
    if result.get("isError"):
        answer = {
            "permission_denied": "当前用户没有查看该指标的权限。",
            "authorization_unavailable": "暂时无法核实指标查看权限，请稍后重试。",
        }.get(result.get("error"), "暂时无法查询告警原图，请稍后重试。")
        yield from _finish(question, answer, span, True)
        return
    entry = plan["store"].get(ref)
    data = entry["data"] if entry and entry["tool_name"] == "alert_graph_query" else None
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
    try:
        projected, excluded = alert_window_series(series, plan["start"], plan["end"])
    except (ValueError, OverflowError, OSError):
        yield from _finish(question, "指标采样时间或数据有冲突，无法确认峰值。请核对原图。", span, True)
        return
    summaries = summarize_metric_series(projected, interval=plan["interval"])
    if any(s.get("invalid") for s in summaries) or not any(s.get("valid_count") for s in summaries):
        yield from _finish(question, "告警时段缺少可用的指标采样点，无法确认峰值。", span)
        return
    comparison = None
    unit = ""
    if len(summaries) == 1:
        unit = graph_unit(projected[0])
        peak = summaries[0]["max"]
        comparison = threshold_comparison(projected[0], peak[0], plan["interval"])
    unit_label = f"（单位 {unit}）" if unit else ""
    notes = ""
    missing = sum(row["missing_count"] for row in summaries)
    if missing:
        notes += f"曲线有缺测（{missing} 个点），未按零补齐。"
    if excluded:
        notes += "已排除告警时段外的采样点。"
    # 兼容历史会话中的阈值追问。重新查证，但不再发布相同的图。
    if comparison_id:
        if len(summaries) != 1:
            yield from _finish(question, "原图含多条曲线，请指定需要对比的分组。", span)
            return
        answer = (
            f"告警 {comparison_id} 的有效采样峰值为 {peak[0]}{unit_label}，采样时间为北京时间 {_sample_time(peak)}。"
        )
        answer += comparison or "原图没有唯一可用的静态阈值，无法计算差值。请核对告警策略。"
        yield from _finish(question, answer + notes, span)
        return
    if projected != series or missing:
        # 保留原始证据。图表与回答共用过滤后的采样和原图周期。
        ref = plan["store"].record(
            entry["tool_name"],
            {
                "series": projected,
                "unit": data.get("unit", ""),
                "dimensions": data.get("dimensions"),
                "interval": plan["interval"],
            },
            arguments=entry["arguments"],
            time_window=entry["time_window"],
        )
    if not (yield from _publish(plan["publish"], ref, f"告警时段指标趋势{unit_label}")):
        yield from _finish(question, "已查到指标，但趋势图保存失败，请稍后重试。", span, True)
        return
    answer = "已按告警原图查询，各分组的曲线见下方。"
    if len(summaries) == 1:
        row = summaries[0]
        last = row["last_valid"]
        latest = plan["latest"]
        event_point = next(
            (
                point
                for point in projected[0]["datapoints"]
                if type(latest) is int and point[1] == latest * 1000 and point[0] is not None
            ),
            None,
        )
        answer = (
            f"按告警原图查询{unit_label}，{row['valid_count']} 个有效采样点的峰值为 {peak[0]}（{_sample_time(peak)}），"
            f"最后一个有效值为 {last[0]}（{_sample_time(last)}），均为北京时间。"
        )
        if event_point and event_point[1] != last[1]:
            answer += f"最近一次告警事件（{_sample_time(event_point)}）对应的采样值为 {event_point[0]}。"
        if comparison:
            answer += "\n\n" + comparison
    alert_id = query["tool_args"]["id"]
    yield from _finish(question, f"告警 {alert_id} · {answer}{notes}", span)


def _sample_time(point):
    return datetime.fromtimestamp(point[1] / 1000, timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")

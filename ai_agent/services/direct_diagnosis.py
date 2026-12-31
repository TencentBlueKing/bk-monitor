"""完整匹配的告警诊断请求直接路由。仅明确的手动分析指令可以提交任务。"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
import re
import time
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

from asgiref.sync import async_to_sync
from django.conf import settings

from ai_agent.services.agui import public_tool_call
from ai_agent.services.agui_history import MANUAL_READONLY_REPLY, history_list
from ai_agent.services.alert_instances import InstanceQuery, instance_alert_id
from ai_agent.services.alert_log_query import AlertLogScope, LogScopeError, log_alert_id, trace_log_alert_id
from ai_agent.services.alert_metric_query import graph_unit, threshold_alert_id, threshold_comparison, trend_alert_id
from ai_agent.services.alert_questions import alert_question_key, progress_alert_id, start_alert_id, suggestion_question
from ai_agent.services.alert_timeline import alert_status, alert_timeline, timeline_alert_id
from ai_agent.services.direct_trace import direct_tool_span
from ai_agent.services.manual_alert import ManualAlertSubmission, manual_progress_id
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, GENERATIVE_UI_PUBLICATION_MARKER

logger = logging.getLogger("ai_whale")
_REPORT = re.compile(r"(?:帮我)?分析(?:一下)?告警([0-9]{1,32})(?:的告警事件)?")
_PANEL = re.compile(r"查看告警([0-9]{1,32})的(trace|日志|异常维度|事件)分析")
_PANELS = {"trace": "trace", "日志": "log", "异常维度": "dimension", "事件": "event"}
PANEL_REPLY = "以下是相关分析明细。"
_MOCK_REPLY = "下方是测试数据，不能作为真实告警的诊断依据。"
_TIMELINE_INTRO = "以下是监控记录的时间线。\n\n"
_LEGACY_MISSING_NOTE = "这条告警还没有独立分析任务。"
_SUPPLEMENT_SECONDS = 2.0
_FIRST_ANSWER_SECONDS = 4.0
_SUPPLEMENT_KIND = {
    "verified": "metric",
    "logs": "logs",
    "log_trace": "log_trace",
    "metric_logs": "metric_logs",
    "metric_log_trace": "metric_log_trace",
}
_TIMELINE_NOTES = {
    "analysis_task_missing": "暂未查到这条告警的预置分析报告。",
    "no_precomputed_analysis": "暂时没有可展示的自动分析结论。",
    "running": "这条告警仍在分析中。",
    "alert_analysis_failed": "这条告警的独立分析执行失败，暂时无法确认原因。",
    "alert_analysis_timeout": "读取独立分析超时，暂时无法确认原因。",
    "alert_analysis_upstream_error": "独立分析服务暂时不可用，暂时无法确认原因。",
    "incident_permission_denied": "当前账号无权查看关联故障诊断。",
    "incident_authorization_unavailable": "暂时无法核实关联故障查看权限。",
}
REPORT_REPLY = "以下是这条告警的分析结果。"
_LEGACY_REPORT_PREFIXES = (REPORT_REPLY, "已读取这条告警的独立分析，详情见下方卡片。", "独立报告中展示了")
_REPORT_QUERIES = {
    "progress": "查看告警 {} 的分析进度",
    "start": "重新分析告警 {}",
    "timeline": "查看告警 {} 的时间线",
    "trend": "查看告警 {} 的指标趋势",
    "instances": "告警 {} 影响了哪些实例？",
    "logs": "告警 {} 期间有哪些异常日志？",
    "trace_match": "告警 {} 的错误日志能和 Trace 对上吗？",
    "trace_samples": "告警 {} 的错误 Span 有哪些共同点？",
    "log_samples": "告警 {} 的日志样本能说明哪些问题？",
    "dimensions": "告警 {} 的异常集中在哪些维度？",
}


def diagnosis_arguments(question):
    key = alert_question_key(question)
    if alert_id := progress_alert_id(question) or start_alert_id(question):
        return {"alert_id": alert_id, "components": ["report"]}
    if match := _REPORT.fullmatch(key):
        return {"alert_id": match[1], "components": ["report"]}
    if match := _PANEL.fullmatch(key):
        return {"alert_id": match[1], "components": [_PANELS[match[2]]]}
    return None


def manual_readonly_events(question, span):
    yield from _finish(question, MANUAL_READONLY_REPLY, span)


def manual_diagnosis_request(history, alert_id):
    """只有显式提交指令可写。提交结果未知时，下一次同告警重试沿用原幂等键。"""
    if target := start_alert_id(history.user_input):
        if target != alert_id or not history.session_code:
            return ("start", "")
        history.manual_submission = ManualAlertSubmission(history.session_code, history.user_message_id)
        return history.manual_submission
    if progress_alert_id(history.user_input) == alert_id:
        task_id = getattr(history, "manual_progress_id", None)
        if task_id is None:
            task_id = manual_progress_id(history.previous_exchange, alert_id)
        return ("progress", task_id)
    return None


def report_suggestions(exchange, last_record, recent_questions=()):
    options = report_options(exchange, last_record, recent_questions)
    return None if options is None else list(options.values())[:3]


def report_options(exchange, last_record, recent_questions=()):
    extra = (last_record.get("property") or {}).get("extra") or {}
    kinds = None
    if "alert_queries" in extra:
        kinds = history_list(extra["alert_queries"])
        # 只有缺少字段的旧记录才走原识别规则，显式空列表或异常值均不可回退。
        if not kinds or not all(isinstance(kind, str) for kind in kinds):
            return {}
        if not diagnosis_arguments(exchange["question"]):
            # 自然语言追问的目标由会话绑定校验，不能从模型答复恢复。
            return {kind: template for kind, template in _REPORT_QUERIES.items() if kind in kinds}
    return _direct_options(
        exchange["question"],
        exchange["answer"],
        history_list(extra.get(GENERATIVE_UI_EXTRA_KEY)) or [],
        recent_questions,
        alert_queries=kinds,
    )


def direct_questions(question, answer, refs, recent_questions=(), *, alert_queries=None):
    """兼容直接消费流事件的客户端，主回答流不等待推荐模型。"""
    options = _direct_options(question, answer, refs, recent_questions, alert_queries=alert_queries)
    return None if options is None else list(options.values())[:3]


def _direct_options(question, answer, refs, recent_questions, *, alert_queries):
    """共享可查范围。保留所有可选方向供模型排序，旧版流事件仍使用带编号的问法。"""
    cards = {ref.get("card_type") for ref in refs if isinstance(ref, dict)}
    question = suggestion_question(question, answer)
    recent = {alert_question_key(item) for item in recent_questions}
    if args := diagnosis_arguments(question):
        view = args["components"][0]
        alert_id = args["alert_id"]
        if alert_queries is not None:
            # 仅复用服务端判定的查询类型，目标始终来自用户问题。旧记录继续按原协议识别。
            if not isinstance(alert_queries, list) or view != "report":
                return {}
            if "progress" in alert_queries:
                return {"progress": _REPORT_QUERIES["progress"].format(alert_id)}
            return {
                kind: template.format(alert_id)
                for kind, template in _REPORT_QUERIES.items()
                if kind in alert_queries and alert_question_key(template.format(alert_id)) not in recent
            }
        if (
            view == "report"
            and not cards
            and any(
                answer.startswith(f"{note}{_TIMELINE_INTRO}告警 {alert_id} ")
                for note in (*_TIMELINE_NOTES.values(), _LEGACY_MISSING_NOTE)
            )
        ):
            view = "timeline"
        elif view == "report":
            if not cards or not answer.startswith(_LEGACY_REPORT_PREFIXES):
                return None
        elif f"alert_{view}" not in cards or answer.startswith(_MOCK_REPLY):
            # 聚合与独立分析的范围说明不同，以实际发布的同类型面板确认单项查询成功。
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

    if view == "instances":
        candidates = ["timeline", "trend", "logs", "changes"]
    elif view in ("logs", "trace_match"):
        candidates = ["timeline", "trend", "instances", "changes"]
        if view == "logs" and "log_records" in cards and "个不同的 Trace ID" in answer:
            candidates.insert(0, "trace_match")
    elif view == "trend":
        candidates = ["timeline", "logs", "instances", "changes"]
    elif view == "threshold":
        candidates = ["trend", "timeline", "logs", "instances", "changes"]
    elif view == "timeline":
        candidates = ["trend", "logs", "instances", "changes"]
    else:
        candidates = ["timeline", _evidence_kind(cards), "trend", "logs", "instances"]
    templates = {
        **_REPORT_QUERIES,
        "changes": "告警 {} 发生前后有哪些变更？",
        "log_samples": "哪些错误日志只在告警 {} 期间出现？",
        "dimensions": "告警 {} 集中在哪些实例？其他实例同期表现如何？",
        "verify": "如何验证告警 {} 的原因？",
    }
    options = {kind: templates[kind].format(alert_id) for kind in candidates}
    return {kind: text for kind, text in options.items() if alert_question_key(text) not in recent}


def _evidence_kind(cards):
    if {"alert_trace", "alert_log"} <= cards:
        return "trace_match"
    if "alert_trace" in cards:
        return "trace_samples"
    if "alert_log" in cards:
        return "log_samples"
    if "alert_dimension" in cards:
        return "dimensions"
    return "verify"


def _scope_reply(receipt):
    """链接仅使用宿主配置和已验证的数字 ID，避免直接渲染算法返回的 URL。"""
    summary = receipt.get("evidence_summary") or {}
    biz = receipt.get("bk_biz_id")
    if receipt.get("source_type") == "incident_analysis":
        incident = summary["incident_id"]
        version = summary["workspace_version_id"]
        host = getattr(settings, "BK_INCIDENT_SAAS_HOST", "").rstrip("/")
        label = f"关联故障 #{incident}"
        if host and type(biz) is int and biz:
            from bkm_space.scope import bk_biz_id_to_scope_id

            try:
                scope = bk_biz_id_to_scope_id(biz)
            except ValueError:
                scope = ""
            if scope:
                label = (
                    f"[{label}]({host}/{quote(scope, safe='')}/record/fault/{incident}?workspace_version_id={version})"
                )
        return f"已复用{label}的分析结果，下面适用于整个故障。"
    if count := summary.get("alert_group_count"):
        members = summary.get("related_alert_ids") or []
        host = getattr(settings, "BK_MONITOR_HOST", "").rstrip("/")
        links = [
            f"[{item}]({host}/?bizId={biz}#/trace/alarm-center/detail/{item})"
            if host and type(biz) is int and biz not in (0, -1, -2)
            else item
            for item in members[:5]
        ]
        scope = (
            f"本次为聚合分析，已核验 {count} 条告警"
            if summary.get("group_incomplete")
            else f"本次共分析 {count} 条告警"
        )
        text = f"{scope}，当前告警 {receipt['alert_id']}。下面覆盖整组告警。"
        if links:
            text += "\n\n关联告警 " + "、".join(links) + "。"
        if recovering := summary.get("recovering_alert_ids"):
            text += "恢复中的告警有 " + "、".join(recovering) + "。"
        return text
    return ""


def _reply(receipt, component):
    if receipt.get(GENERATIVE_UI_PUBLICATION_MARKER) and receipt.get("card_count"):
        if receipt.get("is_mock") or receipt.get("source_type") == "mock":
            return _MOCK_REPLY
        if scope := _scope_reply(receipt):
            base = scope + (receipt.get("report_note") or "")
        elif receipt.get("source_type") == "incident_context":
            base = "这条告警暂无单独分析，先参考关联故障的排查线索；具体原因还要结合实时监控数据核实。"
        else:
            result = REPORT_REPLY if component == "report" else PANEL_REPLY
            base = result + (receipt.get("report_note") or "")
        if receipt.get("panel_notices") or receipt.get("panel_errors"):
            from ai_agent.services.alert_diagnosis_cards import format_panel_permission_reply

            if notice := format_panel_permission_reply(receipt.get("panel_notices"), receipt.get("panel_errors")):
                return f"{base}\n\n{notice}"
        return base
    if (receipt.get("panel_notices") or receipt.get("panel_errors")) and receipt.get("error") in {
        "permission_denied",
        "authorization_unavailable",
        "unsupported_log_index_set",
    }:
        from ai_agent.services.alert_diagnosis_cards import format_panel_permission_reply

        return format_panel_permission_reply(receipt.get("panel_notices"), receipt.get("panel_errors"))
    return {
        "permission_denied": "当前用户无权查看该告警，请核对所属空间和告警查看权限。",
        "incident_permission_denied": _TIMELINE_NOTES["incident_permission_denied"],
        "incident_authorization_unavailable": _TIMELINE_NOTES["incident_authorization_unavailable"],
        "authorization_unavailable": "权限服务暂时不可用，请稍后重试。",
        "running": "这条告警仍在分析中，请稍后再查看。",
        "manual_unavailable": "无法确认手动分析任务，请回到发起分析的会话查看进度。",
        "manual_submission_unavailable": "暂时无法保存分析请求，本次未提交，请稍后重试。",
        "not_found": "未找到这条告警，请核对告警 ID。",
        "analysis_task_missing": "暂未查到这条告警的预置分析报告，可继续查看告警详情与实时监控数据。",
        "no_precomputed_analysis": "暂无现成的自动分析结论，可继续查看这条告警的实时指标、日志或调用链。",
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


@dataclass
class _EvidenceTiming:
    """从首答开始计时，取首份有效报告、指标或日志的返回时间，排除结束事件的消费耗时。"""

    started: float
    ready_at: float


SLOW_PATH_FALLTHROUGH_ERRORS = frozenset(
    {
        "analysis_task_missing",
        "no_precomputed_analysis",
        "running",
        "alert_analysis_failed",
    }
)


def probe_report_diagnosis(tool, arguments):
    """Run `publish_alert_diagnosis` once up front so web report requests can fall through
    to the Hermes slow-path on missing preset reports without double-fetching ready reports.
    """
    started = time.monotonic()
    call = SimpleNamespace(id=uuid4().hex, name=tool.name, arguments=arguments)
    tool_started = time.monotonic()
    raw = async_to_sync(tool.handler)(**arguments)
    timing = _EvidenceTiming(started, time.monotonic())
    call.elapsed_ms = round((timing.ready_at - tool_started) * 1000)
    receipt = json.loads(raw)
    return call, receipt, timing


def should_fallthrough_to_slow_path(receipt: dict) -> bool:
    """Return True when `publish_alert_diagnosis` found no ready report and no manual task ID."""
    if not isinstance(receipt, dict):
        return False
    if receipt.get(GENERATIVE_UI_PUBLICATION_MARKER) and receipt.get("card_count"):
        return False
    if receipt.get("status") == "running" and receipt.get("analysis_id"):
        return False
    return receipt.get("error") in SLOW_PATH_FALLTHROUGH_ERRORS


def build_fallthrough_diagnosis_call(call, receipt: dict):
    """Sanitize a missing-report `publish_alert_diagnosis` call for AG-UI slow-path persistence."""
    err_code = str(receipt.get("error") or "analysis_task_missing")
    note = _TIMELINE_NOTES.get(err_code, "暂未查到这条告警的预置分析报告。")
    result: dict = {"status": err_code, "message": note}
    if code := receipt.get("upstream_http_status"):
        result["upstream_http_status"] = code
    call.result = result
    return call


def diagnosis_events(
    tool, arguments, question, span, *, observations=None, collector=None, manual=None, precomputed=None
):
    if precomputed is not None:
        call, receipt, timing = precomputed
        yield {"event": "think", "tool_call": public_tool_call(call, "start")}
        with direct_tool_span(tool, call, arguments):
            call.result = {k: v for k, v in receipt.items() if k != "analysis_id"}
    else:
        started = time.monotonic()
        call = SimpleNamespace(id=uuid4().hex, name=tool.name, arguments=arguments)
        yield {"event": "think", "tool_call": public_tool_call(call, "start")}
        with direct_tool_span(tool, call, arguments):
            tool_started = time.monotonic()
            raw = async_to_sync(tool.handler)(**arguments)
            timing = _EvidenceTiming(started, time.monotonic())
            call.elapsed_ms = round((timing.ready_at - tool_started) * 1000)
            receipt = json.loads(raw)
            call.result = {k: v for k, v in receipt.items() if k != "analysis_id"}
    # A failed multi-card write may have staged only part of the report. Never commit that turn.
    if receipt.get("error") in {"storage_error", "validation_error"}:
        raise RuntimeError("告警分析卡片登记失败")
    component = arguments["components"][0]
    summary = receipt.get("alert_summary") or {}
    note = _TIMELINE_NOTES.get(receipt.get("error"))
    timeline = summary.get("timeline") if summary.get("alert_id") == arguments["alert_id"] else None
    fallback = component == "report" and note and timeline
    if fallback:
        # The user sees the timeline in the reply. Keep the tool summary free of duplicate data and model instructions.
        call.result = {"status": receipt["error"], "message": note}
        if receipt["error"] in {
            "alert_analysis_timeout",
            "alert_analysis_upstream_error",
            "alert_analysis_failed",
            "incident_permission_denied",
            "incident_authorization_unavailable",
        }:
            # 时间线来自监控，不能把分析服务失败记录成发卡成功。
            call.result["isError"] = True
            if code := receipt.get("upstream_http_status"):
                call.result["upstream_http_status"] = code
    yield {"event": "think", "tool_call": public_tool_call(call, "end")}
    queries = None
    alert_id = arguments["alert_id"]
    pending = None
    progress_read_failed = receipt.get("error") in {
        "authorization_unavailable",
        "alert_lookup_failed",
        "permission_denied",
    }
    retryable = receipt.get("error") == "alert_analysis_timeout" or (
        receipt.get("error") == "alert_analysis_upstream_error"
        and receipt.get("upstream_http_status") in (None, 408, 429, 500, 502, 503, 504)
    )
    if receipt.get("status") == "running" and receipt.get("analysis_id"):
        answer = f"告警 {alert_id} 的手动分析正在进行中。可点击下方问题查看分析进度。"
        pending = {"analysis_id": receipt["analysis_id"]}
    elif isinstance(manual, ManualAlertSubmission):
        if receipt.get("panel_errors") and manual.confirmed_analysis_id:
            answer = _reply(receipt, component)
            pending = {"analysis_id": manual.confirmed_analysis_id}
        elif retryable and manual.request_key:
            answer = f"暂时无法确认告警 {alert_id} 的分析任务是否提交成功。"
            if manual.retry_from_original:
                answer += "本会话还有另一笔待确认的请求。请刷新会话后，在原消息上点击“重新生成”重试本次分析。"
            else:
                answer += f"请在本会话再次发送“重新分析告警 {alert_id}”，将沿用本次请求。"
            yield from _finish(question, answer, span, False, alert_queries=[])
            return
    elif manual and manual[0] == "progress" and manual[1] and (retryable or progress_read_failed):
        if receipt.get("panel_errors") or receipt.get("error") == "permission_denied":
            answer = _reply(receipt, component)
        else:
            answer = f"暂时无法查询告警 {alert_id} 的分析进度，请稍后重试。"
        pending = {"analysis_id": manual[1]}
    if pending:
        for event in _finish(question, answer, span, False, alert_queries=["progress"]):
            if event["event"] == "done":
                event["manual_alert_task"] = {"alert_id": alert_id, **pending}
            yield event
        return
    if fallback:
        facts, queries, outcome = "", [], "not_attempted"
        if observations and receipt["error"] in {"analysis_task_missing", "no_precomputed_analysis", "running"}:
            # 详情、原图、日志和 Trace 共用截止时间，首个事件的消费耗时也计入首答预算。
            deadline = min(timing.started + _FIRST_ANSWER_SECONDS, time.monotonic() + _SUPPLEMENT_SECONDS)
            if time.monotonic() < deadline:
                facts, queries, outcome = yield from _supplement(
                    summary,
                    collector,
                    observations(deadline=deadline),
                    timing,
                    deadline=deadline,
                    include_logs=receipt["error"] in {"analysis_task_missing", "no_precomputed_analysis"},
                )
            else:
                outcome = "timeout"
        if outcome == "changed":
            # 两次读取不能混用，旧的触发对象和时间线都不代表补查时的状态。
            if facts:
                answer = f"{note}补查时告警状态或时间范围已变化，以下是最新时间线。\n\n{facts}"
            else:
                answer = f"{note}补查未能核实最新状态，以下是首次读取的时间线。\n\n{timeline}"
        elif facts or summary.get("trigger_note"):
            answer = "\n\n".join(filter(None, (facts, note + summary.get("trigger_note", ""), timeline)))
        else:
            answer = f"{note}{_TIMELINE_INTRO}{timeline}"
        failed = False
        kind = _SUPPLEMENT_KIND.get(outcome, "timeline_only")
        if span is not None:
            span.set_attribute("bk.alert_analysis.supplement", outcome)
            route = "direct_alert_report_timeline" if kind == "timeline_only" else f"direct_alert_report_{kind}"
            span.set_attribute("bk.turn.route", route)
    else:
        answer = _reply(receipt, component)
        failed = receipt.get("isError")
        kind = "unavailable"
        if receipt.get(GENERATIVE_UI_PUBLICATION_MARKER) and receipt.get("card_count"):
            kind = "mock" if receipt.get("is_mock") or receipt.get("source_type") == "mock" else "report"
        if kind == "report" and receipt.get("source_type") == "incident_context":
            kind = "incident_context"
            if span is not None:
                span.set_attribute("bk.turn.route", "direct_alert_report_incident")
        if component == "report" and kind in {"report", "incident_context"}:
            panels = set(receipt.get("shown_panels") or [])
            queries = ["timeline"] if observations else []
            if observations and {"alert_trace", "alert_log"} <= panels:
                queries.append("trace_match")
            elif "alert_trace" in panels:
                queries.append("trace_samples")
            elif "alert_log" in panels:
                queries.append("log_samples")
            if "alert_dimension" in panels:
                queries.append("dimensions")
    if component == "report" and (
        kind == "report"
        or receipt.get("error") in {"analysis_task_missing", "no_precomputed_analysis", "alert_analysis_failed"}
    ):
        queries = ["start", *(queries or [])]
    if span is not None and component == "report":
        span.set_attribute("bk.alert_analysis.answer_kind", kind)
        if kind in {"report", "incident_context"} or kind in _SUPPLEMENT_KIND.values():
            span.set_attribute("bk.alert_analysis.first_evidence_seconds", timing.ready_at - timing.started)
    yield from _finish(question, answer, span, failed, alert_queries=queries)


def _finish(question, answer, span, failed=False, *, alert_queries=None):
    _record_messages(span, question, answer)
    if span is not None:
        span.set_attribute("bk.turn.outcome", "error" if failed else "complete")
    yield {"event": "text", "content": answer, "cover": False}
    done = {"event": "done", "content": answer, "cover": False, "direct_answer": not failed}
    if alert_queries is not None:
        done["alert_queries"] = alert_queries
    yield done


def _read(execute, query, *, timing=None):
    call = SimpleNamespace(
        id=uuid4().hex,
        name="execute_tool",
        arguments={k: query[k] for k in ("tool_name", "time_range") if k in query},
    )
    yield {"event": "think", "tool_call": public_tool_call(call, "start")}
    with direct_tool_span(execute, call, query["tool_args"]):
        started = time.monotonic()
        call.result = result = execute.handler(**query)
        finished = time.monotonic()
        call.elapsed_ms = round((finished - started) * 1000)
        if timing is not None:
            timing.ready_at = finished
    # 工具历史仅保存查询状态，不写入原始点列、表达式和维度值。
    call.result = {k: result[k] for k in ("status", "result_ref", "error", "isError") if k in result}
    yield {"event": "think", "tool_call": public_tool_call(call, "end")}
    return result


def _supplement(summary, collector, tools, timing, *, deadline, include_logs):
    """同一份授权详情决定可查询的指标、日志及追问。任何补查都不能覆盖已验证的事实。"""
    execute = next((tool for tool in tools if tool.name == "execute_tool"), None)
    if not execute:
        return "", [], "disabled"
    alert_id = summary["alert_id"]
    biz = collector.bk_biz_id
    args = {"id": alert_id}
    result = yield from _read(execute, {"tool_name": "get_alert_info", "tool_args": args})
    alert = _verified_data(result, collector, "get_alert_info", args)
    if not alert:
        return _supplement_failure(result)
    # 两次读取期间可能发生恢复或重开，不能把另一时间窗的曲线拼到先前的时间线上。
    if alert_status(alert) != summary.get("status") or any(
        alert.get(key) != summary.get(key) for key in ("begin_time", "end_time")
    ):
        return alert_timeline(alert, alert_id=alert_id, bk_biz_id=biz), [], "changed"
    try:
        scope = AlertLogScope.from_alert(alert, alert_id, biz)
        instance = InstanceQuery.from_alert(alert, alert_id, biz) if scope else None
    except LogScopeError:
        return "", [], "invalid"
    queries = []
    if instance:
        queries.append("instances")
    if scope:
        queries.append("logs")
    if time.monotonic() >= deadline:
        return "", queries, "timeout"
    metric = yield from _supplement_metric(collector, execute, alert_id, alert, instance, queries, timing)
    facts, queries, outcome = metric
    if not include_logs or not scope or outcome not in {"verified", "unsupported", "empty", "ambiguous"}:
        return metric
    plan = {"execute": execute, "store": collector.evidence_store, "scope": scope, "deadline": deadline}
    try:
        # 只有原图未给出有效指标时，日志才可能是首份证据。Trace 核对不改写取证时间。
        _, logs = yield from _read_log_samples(plan, trace_only=True, timing=None if outcome == "verified" else timing)
    except LogScopeError:
        return metric
    if not logs.size:
        return metric
    note = f"告警时段内核实了 {logs.size} 条该服务的错误日志样本。"
    evidence = "logs"
    if not logs.query_complete:
        note += "日志查询尚未确认完成。"
    if logs.trace_counts:
        try:
            note = yield from _match_log_traces(plan, logs, compact=True)
        except LogScopeError:
            note += "暂未核实与 Trace 的关联。"
        else:
            evidence = "log_trace"
            queries = [*queries, "trace_match"]
    else:
        note += "样本缺少有效 Trace ID，暂时无法核对链路。"
    kind = f"metric_{evidence}" if outcome == "verified" else evidence
    return "\n\n".join(filter(None, (facts, note))), queries, kind


def _supplement_metric(collector, execute, alert_id, alert, instance, queries, timing):
    from ai_agent.services.alert_metric_query import alert_metric_query

    biz = collector.bk_biz_id
    args = {"id": alert_id}
    if not instance and not alert_metric_query(alert, alert_id=alert_id, bk_biz_id=biz):
        return "", queries, "unsupported"
    result = yield from _read(execute, {"tool_name": "alert_graph_query", "tool_args": args}, timing=timing)
    data = _verified_data(result, collector, "alert_graph_query", args)
    if not data:
        return _supplement_failure(result)
    series = data.get("series")
    if not isinstance(series, list) or not series:
        return "告警原图未返回可用曲线，无法确认峰值。", queries, "empty"
    if len(series) != 1:
        return "告警原图包含多个分组，需先确定对比的分组。", ["trend", *queries], "ambiguous"
    interval = alert["graph_panel"]["targets"][0]["data"]["query_configs"][0]["interval"]
    from ai_agent.services.alert_diagnosis_cards import alert_window_series, summarize_metric_series

    try:
        projected, _ = alert_window_series(series, alert["begin_time"], alert["end_time"])
        (row,) = summarize_metric_series(projected, interval=interval)
        if row.get("invalid") or not row.get("valid_count"):
            return "告警时段内缺少有效采样点，无法确认峰值。", queries, "empty"
        peak = row["max"]
        unit = graph_unit(projected[0])
        comparison = threshold_comparison(projected[0], peak[0], interval)
    except (ValueError, OverflowError, OSError):
        return "原图采样数据有冲突，暂时无法确认峰值。", queries, "invalid"
    label = f"（单位 {unit}）" if unit else ""
    subject = "告警原图"
    if instance:
        role = "主调" if instance.kind == "3" else "被调"
        subject = f"服务 `{instance.scope.service}` 的{role}错误请求数"
    fact = (
        f"{subject}{label}在告警时段内有 {row['valid_count']} 个有效采样点，"
        f"峰值为 {peak[0]}（北京时间 {_sample_time(peak)}），最后一个有效值为 {row['last_valid'][0]}。"
    )
    if row["missing_count"]:
        fact += f"另有 {row['missing_count']} 个缺测点，未按零计算。"
    return fact + (comparison or ""), ["trend", *queries], "verified"


def _verified_data(result, collector, name, args):
    if result.get("isError") or result.get("status") != "success" or result.get("host_truncation"):
        return None
    entry = collector.evidence_store.get(result.get("result_ref"))
    if (
        not entry
        or entry["tool_name"] != name
        or entry["arguments"] != args
        or entry["bk_biz_id"] != collector.bk_biz_id
    ):
        return None
    data = entry["data"]
    if isinstance(data, dict) and not data.get("is_partial") and not data.get("truncated"):
        return data
    return None


def _supplement_failure(result):
    if result.get("error") == "permission_denied":
        return "当前账号无权查询补充数据，已停止补查。", [], "unauthorized"
    if result.get("error") == "authorization_unavailable":
        return "当前无法核实补充数据的查看权限，已停止补查。", [], "unauthorized"
    if result.get("error") == "timeout":
        return "补查监控数据超时，暂时无法核实指标变化。", [], "timeout"
    return "补查未取得完整的监控数据。", [], "incomplete"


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
    with direct_tool_span(publish, call, args):
        started = time.monotonic()
        raw = async_to_sync(publish.handler)(**args)
        call.elapsed_ms = round((time.monotonic() - started) * 1000)
        call.result = receipt = json.loads(raw)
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


def _log_read(plan, query, *, timing=None):
    if "deadline" in plan:
        from ai_agent.services.observability_tools import get_tool_registry, is_readonly_observability_tool

        if time.monotonic() >= plan["deadline"]:
            raise LogScopeError("补查时间已用完。")
        # 自动补查不向用户展示当前目录不存在或不可只读调用的工具。
        try:
            tool = get_tool_registry().get(query["tool_name"])
        except KeyError:
            raise LogScopeError("当前目录未启用关联查询。") from None
        if not is_readonly_observability_tool(tool):
            raise LogScopeError("关联查询只允许使用只读工具。")
    result = yield from _read(plan["execute"], query, timing=timing)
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
    if (
        not entry
        or entry["tool_name"] != query["tool_name"]
        or entry["bk_biz_id"] != plan["scope"].biz_id
        or entry["arguments"] != query["tool_args"]
    ):
        raise LogScopeError("无法核实关联查询的业务与条件。")
    data = entry["data"]
    if (
        result.get("status") != "success"
        or result.get("host_truncation")
        or not isinstance(data, list if query["tool_name"] == "get_alert_log_relations" else dict)
        or isinstance(data, dict)
        and (data.get("truncated") or data.get("is_partial"))
    ):
        raise LogScopeError("关联查询结果不完整，请核对告警和时间范围。")
    return entry


def _read_log_samples(plan, *, trace_only, timing=None):
    scope = plan["scope"]
    relations = yield from _log_read(
        plan, {"tool_name": "get_alert_log_relations", "tool_args": {"alert_id": scope.alert_id}}
    )
    index_id = scope.index_id(relations["data"])
    fields = yield from _log_read(plan, {"tool_name": "get_index_set_fields", "tool_args": {"index_set_id": index_id}})
    entry = yield from _log_read(plan, scope.query(index_id, fields["data"], trace_only=trace_only), timing=timing)
    return entry, scope.summarize(entry["data"], trace_only=trace_only)


def _match_log_traces(plan, logs, *, compact=False):
    scope = plan["scope"]
    traces = yield from _log_read(
        plan, {"tool_name": "get_alert_traces", "tool_args": {"alert_id": scope.alert_id, "limit": "20"}}
    )
    return scope.match_traces(logs, traces["data"], compact=compact)


def log_events(plan, question, span, *, match_traces):
    if span is not None:
        span.set_attribute("bk.turn.route", "direct_alert_log_traces" if match_traces else "direct_alert_logs")
    if "error" in plan:
        yield from _finish(question, _reply(plan, "report"), span, True)
        return
    scope = plan["scope"]
    try:
        entry, summary = yield from _read_log_samples(plan, trace_only=match_traces)
        if match_traces:
            if summary.trace_counts:
                answer = yield from _match_log_traces(plan, summary)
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
        fields = ("total", "series", "pattern", "is_partial", "truncated")
        card_data = {key: entry["data"][key] for key in fields if key in entry["data"]}
        ref = plan["store"].record(
            entry["tool_name"],
            {**card_data, "samples": summary.samples},
            arguments=entry["arguments"],
            time_window=entry["time_window"],
            resource_scope=entry.get("resource_scope"),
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

"""AG-UI events and request-scoped cancellation for the chat HTTP adapter."""

import hashlib
import json
import logging
import math
import re
import time
from uuid import uuid4

from django.conf import settings
from django.core.cache import cache

from ai_agent.services.agent_trace import trace_footer
from ai_agent.services.generative_ui import GenerativeFenceStreamFilter, generative_ui_enabled
from ai_agent.services.tool_presentation import (
    GENERATIVE_UI_TOOL_NAMES,
    format_public_tool_arguments,
    format_public_tool_result,
    sanitize_value,
    tool_display_name,
)

logger = logging.getLogger("ai_whale")
_RUN_TTL = 14400


def _sanitize(value):
    return sanitize_value(value)


def normalize_duration_ms(value) -> int:
    """统一工具耗时为非负整数毫秒，避免前端对浮点毫秒取模时产生 IEEE 754 尾数。"""
    if isinstance(value, bool) or value is None:
        return 0
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(numeric) or numeric <= 0:
        return 0
    try:
        return int(round(numeric))
    except (ValueError, OverflowError):
        return 0


def public_tool_call(call, phase):
    raw_name = str(getattr(call, "name", "") or "")
    arguments = format_public_tool_arguments(raw_name, getattr(call, "arguments", None))
    content, is_error = format_public_tool_result(raw_name, getattr(call, "result", None))
    return {
        "id": call.id,
        "name": raw_name,
        "display_name": tool_display_name(raw_name, getattr(call, "arguments", None)),
        "phase": phase,
        "arguments": arguments,
        "result": content,
        "is_error": is_error,
        "duration": normalize_duration_ms(getattr(call, "elapsed_ms", None)),
    }


def encode_event(event):
    return f"data: {json.dumps({'timestamp': int(time.time() * 1000), **event}, ensure_ascii=False)}\n\n"


class ChatRun:
    """The shared cache lets a stop request reach a stream in another worker."""

    def __init__(self, session_code, username):
        self.key = self.session_key(session_code, username)
        self.run_id = uuid4().hex
        self.cancel_key = f"{self.key}:{self.run_id}:stop"
        self.closed = False
        if not cache.add(self.key, self.run_id, timeout=_RUN_TTL):
            raise ValueError("当前会话仍有正在执行的请求，请先停止或等待完成")

    def cancelled(self):
        return bool(cache.get(self.cancel_key))

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                if cache.get(self.key) == self.run_id:
                    cache.delete(self.key)
                cache.delete(self.cancel_key)
            except Exception as error:
                logger.error("AG-UI run cleanup failed, error_type=%s", type(error).__name__)

    @staticmethod
    def session_key(session_code, username):
        digest = hashlib.sha256(f"{username}\0{session_code}".encode()).hexdigest()
        return f"ai_agent:agui:{digest}"

    @classmethod
    def is_active(cls, session_code, username):
        return bool(cache.get(cls.session_key(session_code, username)))

    @classmethod
    def stop(cls, session_code, username):
        key = cls.session_key(session_code, username)
        run_id = cache.get(key)
        if not run_id:
            return False
        cache.set(f"{key}:{run_id}:stop", True, timeout=_RUN_TTL)
        return True


def _card_chunk_delay() -> float:
    try:
        return max(0.0, min(0.5, float(getattr(settings, "AI_WHALE_GENERATIVE_UI_STREAM_CHUNK_DELAY", 0.0))))
    except (TypeError, ValueError):
        return 0.0


_CARD_CLAIM = re.compile(
    r"(?:卡片|图表)(?:\*\*)?\s*已(?:经)?(?:成功)?(?:展示|显示|生成|发布|渲染)"
    r"|已(?:经)?(?:成功)?(?:为你|为您)?(?:展示|显示|生成|发布|渲染)了?[^，。！？\n]{0,12}(?:卡片|图表)"
    r"|(?:请查看|请看|详见|见|查看)(?:上方|下方|下面|以下)(?:的)?[^，。！？\n]{0,8}(?:卡片|图表)"
)


def _events(session_code, chunks, history, run, on_error, *, generative_ui_collector=None):
    message_id = uuid4().hex
    text_started = False
    completed = False
    direct_answer = None
    followup_answer = None
    failed_tool = False
    failed = False
    closing = False
    seen_calls, seen_results = set(), set()
    publication_failed = False
    has_tool_calls = False
    has_visible_tail_text = False
    finish_reason = None
    suppress_publications = False
    trace_drilldown = bool(getattr(history, "trace_drilldown", False))
    pending_text = []
    use_fence_filter = generative_ui_collector is not None or generative_ui_enabled()
    fence_filter = GenerativeFenceStreamFilter() if use_fence_filter else None
    error_event = {
        "type": "RUN_ERROR",
        "runId": run.run_id,
        "message": "本轮执行或会话保存未完成，请刷新历史确认后再试。",
    }

    def emit(event):
        history.record(event)
        return encode_event(event)

    def checked_text(delta, *, final=False):
        # 只在发卡失败且没有已登记卡片时暂存未结束的句子，避免半句先写入历史。
        if not publication_failed or (generative_ui_collector and generative_ui_collector.has_publications()):
            text = "".join(pending_text) + delta
            pending_text.clear()
            return text
        end = len(delta) if final else max(delta.rfind(mark) for mark in "。！？\n") + 1
        if not end and not final:
            pending_text.append(delta)
            return ""
        text = "".join(pending_text) + delta[:end]
        pending_text.clear()
        if delta[end:]:
            pending_text.append(delta[end:])
        return _CARD_CLAIM.sub("卡片未能展示", text)

    def flush_filtered_text():
        nonlocal text_started, has_visible_tail_text
        tail = checked_text(fence_filter.flush() if fence_filter is not None else "", final=True)
        if not tail:
            return None
        if tail.strip():
            has_visible_tail_text = True
        events_out = []
        if not text_started:
            text_started = True
            events_out.append(emit({"type": "TEXT_MESSAGE_START", "messageId": message_id, "role": "assistant"}))
        events_out.append(emit({"type": "TEXT_MESSAGE_CONTENT", "messageId": message_id, "delta": tail}))
        return events_out

    try:
        yield encode_event({"type": "RUN_STARTED", "threadId": session_code, "runId": run.run_id})
        failed = run.cancelled()
        for chunk in () if failed else chunks:
            if run.cancelled():
                failed = True
                break
            text = chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk
            if text.startswith(":"):
                yield encode_event({"type": "RAW"})
                continue
            if not text.startswith("data:"):
                continue
            raw = text[5:].strip()
            if raw == "[DONE]":
                break
            payload = json.loads(raw)
            kind = payload.get("event")
            if kind == "error":
                failed = True
                break
            if kind == "done":
                for frame in flush_filtered_text() or ():
                    yield frame
                finish_reason = payload.get("finish_reason")
                if not has_visible_tail_text and (
                    trace_drilldown or (has_tool_calls and finish_reason == "max_iterations")
                ):
                    suppress_publications = True
                    fallback_text = (
                        "本次未能从实时 Span 查询中取得更多可核实的明细，暂时无法继续下探确认具体原因，"
                        "请提供更精确的 Trace/Span 或缩小查询范围后重试。"
                        if trace_drilldown
                        else "本轮工具调用次数已达上限且未生成最终结论，请缩小查询范围或指定具体对象后重试。"
                    )
                    if not text_started:
                        text_started = True
                        yield emit({"type": "TEXT_MESSAGE_START", "messageId": message_id, "role": "assistant"})
                    yield emit({"type": "TEXT_MESSAGE_CONTENT", "messageId": message_id, "delta": fallback_text})
                    has_visible_tail_text = True
                    direct_answer = None
                else:
                    direct_answer = payload.get("content") if payload.get("direct_answer") else None
                completed = True
                continue  # Its full text has already been emitted as deltas.
            call = payload.get("tool_call")
            if call:
                call_id, phase = call["id"], call["phase"]
                if (phase == "start" and call_id in seen_calls) or (phase == "end" and call_id in seen_results):
                    continue
                for frame in flush_filtered_text() or ():
                    yield frame
                has_tool_calls = True
                has_visible_tail_text = False
                if text_started:
                    yield emit({"type": "TEXT_MESSAGE_END", "messageId": message_id})
                    message_id, text_started = uuid4().hex, False
                    if use_fence_filter:
                        fence_filter = GenerativeFenceStreamFilter()
                if call_id not in seen_calls:
                    seen_calls.add(call_id)
                    start = {"type": "TOOL_CALL_START", "toolCallId": call_id, "toolCallName": call["name"]}
                    if call.get("display_name") and call["display_name"] != call["name"]:
                        start["description"] = call["display_name"]
                    yield emit(start)
                    yield emit({"type": "TOOL_CALL_ARGS", "toolCallId": call_id, "delta": call["arguments"]})
                if phase == "end":
                    failed_tool = failed_tool or call["is_error"]
                    seen_results.add(call_id)
                    if call["name"] in GENERATIVE_UI_TOOL_NAMES or call["name"] == "publish_component":
                        publication_failed = call["is_error"]
                    yield emit({"type": "TOOL_CALL_END", "toolCallId": call_id})
                    yield emit(
                        {
                            "type": "TOOL_CALL_RESULT",
                            "toolCallId": call_id,
                            "messageId": call_id,
                            "content": call["result"],
                            "isError": call["is_error"],
                            "duration": call["duration"],
                        }
                    )
                continue
            if kind != "text" or not payload.get("content"):
                continue
            delta = fence_filter.feed(payload["content"]) if fence_filter is not None else payload["content"]
            if not delta:
                continue
            if publication_failed:
                delta = checked_text(delta)
                if not delta:
                    continue
            if delta.strip():
                has_visible_tail_text = True
            if not text_started:
                text_started = True
                yield emit({"type": "TEXT_MESSAGE_START", "messageId": message_id, "role": "assistant"})
            yield emit({"type": "TEXT_MESSAGE_CONTENT", "messageId": message_id, "delta": delta})
    except GeneratorExit:
        closing = True
        raise
    except Exception as error:
        failed = True
        logger.error("AG-UI stream failed, error_type=%s", type(error).__name__)
    finally:
        try:
            close = getattr(chunks, "close", None)
            if callable(close):
                close()
        finally:
            try:
                if not closing and not failed:
                    for frame in flush_filtered_text() or ():
                        # Best-effort buffer flush into history before finalization.
                        _ = frame
                interrupted = closing or failed or not completed or bool(history.tools) or run.cancelled()
                if (
                    not interrupted
                    and not history.failed
                    and not suppress_publications
                    and generative_ui_collector is not None
                    and generative_ui_collector.has_publications()
                ):
                    history.set_publications(generative_ui_collector.refs)
                if not interrupted and not history.failed and getattr(history, "suggested_alert_id", None):
                    from ai_agent.services.alert_recommendations import verified_queries

                    # 不沿用上轮权限或能力。只有本轮重新核对了目标，才允许下一次无编号追问。
                    history.alert_queries = []
                    if (
                        not failed_tool
                        and not suppress_publications
                        and history.text
                        and generative_ui_collector is not None
                    ):
                        history.alert_queries = verified_queries(generative_ui_collector, history.suggested_alert_id)
                        if history.alert_queries:
                            followup_answer = "".join(history.text[1])
                history.finish(interrupted=interrupted, publication_message_id=message_id)
                if (
                    not interrupted
                    and not history.failed
                    and not suppress_publications
                    and generative_ui_collector is not None
                    and generative_ui_collector.has_publications()
                ):
                    generative_ui_collector.bind(
                        assistant_message_id=getattr(history, "last_assistant_message_id", "") or message_id
                    )
                if interrupted and not closing and not history.failed:
                    history.record(error_event)
            except Exception as error:
                interrupted, history.failed = True, True
                logger.error("AG-UI history cleanup failed, error_type=%s", type(error).__name__)
            finally:
                run.close()
    blocks = []
    if not interrupted and not history.failed:
        if not suppress_publications and generative_ui_collector is not None:
            blocks.extend(generative_ui_collector.fences)
        if footer := trace_footer(getattr(history, "agent_trace_id", None)):
            blocks.append(footer)
    if blocks:
        chunk_delay = _card_chunk_delay()
        if not text_started:
            text_started = True
            yield encode_event({"type": "TEXT_MESSAGE_START", "messageId": message_id, "role": "assistant"})
            first_prefix = ""
        else:
            first_prefix = (
                f"\n{fence_filter.closing_fence}\n\n" if (fence_filter and fence_filter.closing_fence) else "\n\n"
            )
        for idx, block in enumerate(blocks):
            prefix = first_prefix if idx == 0 else "\n\n"
            yield encode_event({"type": "TEXT_MESSAGE_CONTENT", "messageId": message_id, "delta": prefix + block})
            if chunk_delay > 0 and idx < len(blocks) - 1:
                time.sleep(chunk_delay)
    if text_started:
        yield encode_event({"type": "TEXT_MESSAGE_END", "messageId": message_id})
    if interrupted or history.failed:
        try:
            on_error(RuntimeError("AG-UI 执行或会话保存未确认"))
        except Exception as error:
            logger.error("AG-UI error reporting failed, error_type=%s", type(error).__name__)
        yield encode_event(error_event)
    else:
        if followup_answer:
            from ai_agent.services.alert_followup import remember_alert

            remember_alert(history, generative_ui_collector, followup_answer)
        # 只在文字落库、卡片绑定完成后发送本轮追问。旧版客户端忽略此扩展事件。
        if direct_answer and generative_ui_collector is not None:
            from ai_agent.services.alert_followup import remember_alert
            from ai_agent.services.direct_diagnosis import direct_questions

            questions = direct_questions(
                history.user_input,
                direct_answer,
                generative_ui_collector.refs,
                history.recent_questions,
                alert_queries=getattr(history, "alert_queries", None),
            )
            if questions is not None:
                remember_alert(history, generative_ui_collector, direct_answer)
                yield encode_event(
                    {
                        "type": "CUSTOM",
                        "name": "monitor.report_suggestions",
                        "value": {"threadId": session_code, "messageId": message_id, "questions": questions},
                    }
                )
        yield encode_event(
            {"type": "RUN_FINISHED", "threadId": session_code, "runId": run.run_id, "outcome": {"type": "success"}}
        )


def stream_events(session_code, chunks, history, run, on_error, *, generative_ui_collector=None):
    import contextvars

    from ai_agent.services.hermes_executor import iterate_in_context

    def close_unstarted():
        try:
            chunks.close()
        finally:
            run.close()

    return iterate_in_context(
        _events(session_code, chunks, history, run, on_error, generative_ui_collector=generative_ui_collector),
        contextvars.copy_context(),
        close_unstarted,
    )

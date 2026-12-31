"""AG-UI events and request-scoped cancellation for the chat HTTP adapter."""

import hashlib
import json
import logging
import math
import re
import time
import threading
from contextlib import contextmanager
from uuid import uuid4

from django.conf import settings
from django.core.cache import cache, caches
from django.core.cache.backends.db import DatabaseCache
from django.core.cache.backends.locmem import LocMemCache

from ai_agent.services.agent_trace import trace_footer
from ai_agent.services.agui_history import record_has_tool_calls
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
_WEB_PENDING_TTL = 60
_LOCAL_OWNER_LOCK = threading.RLock()
_UPDATE_OWNER = """
if redis.call('get', KEYS[1]) ~= ARGV[1] then return 0 end
if tonumber(ARGV[2]) == 0 then return redis.call('del', KEYS[1]) end
redis.call('set', KEYS[1], ARGV[3], 'EX', ARGV[2])
return 1
"""


@contextmanager
def cache_mutex(key):
    """Serialize short cache mutations across workers, without holding a lock during HTTP calls."""
    backend = caches["default"]
    if isinstance(backend, DatabaseCache):
        from django.db import connections, router, transaction

        alias = router.db_for_write(backend.cache_model_class)
        connection = connections[alias]
        table = connection.ops.quote_name(backend._table)
        # Use a bounded set of rows. UPDATE acquires the write lock on SQLite as well
        # as on databases where SELECT FOR UPDATE is available.
        # Separate lock levels so nested owner swaps cannot contend with an outer mutex.
        level = "cas" if key.endswith(":cas") else "transition" if key.endswith(":transition") else "user"
        marker = f"ai_agent:lock:{level}:" + hashlib.sha256(key.encode()).hexdigest()[:1]
        if cache.get(marker) is None:
            cache.add(marker, True, timeout=60)
        with transaction.atomic(using=alias), connection.cursor() as cursor:
            cursor.execute(f"UPDATE {table} SET value = value WHERE cache_key = %s", [backend.make_key(marker)])
            if not cursor.rowcount:
                raise RuntimeError("Unable to lock chat cache")
            yield
    elif callable(getattr(backend, "lock", None)):
        with backend.lock(key, timeout=15, blocking_timeout=2, sleep=0.02):
            yield
    else:
        with _LOCAL_OWNER_LOCK:
            yield


def set_chat_cache(key, value, ttl):
    result = cache.set(key, value, timeout=ttl)
    if result is False or (
        result is None and not isinstance(caches["default"], LocMemCache) and cache.get(key) != value
    ):
        raise RuntimeError("Chat cache write was not confirmed")


def update_chat_owner(key, owner, ttl=0, *, replacement=None):
    """Compare and swap one ChatRun lease, including handover, renewal and deletion."""
    value = owner if replacement is None else replacement
    client = getattr(cache, "client", None)
    if callable(getattr(client, "get_client", None)):
        redis = client.get_client(write=True)
        if callable(getattr(redis, "eval", None)):
            return bool(
                redis.eval(_UPDATE_OWNER, 1, client.make_key(key), client.encode(owner), ttl, client.encode(value))
            )
    with cache_mutex(f"{key}:cas"):
        if cache.get(key) != owner:
            return False
        if not ttl:
            return cache.delete(key)
        set_chat_cache(key, value, ttl)
        return True


def _pending_prefix(record):
    prop = record.get("property") or {}
    builtin = prop.get("builtin_property") if isinstance(prop.get("builtin_property"), dict) else {}
    identity = prop.get("turn_id") or builtin.get("message_id") or record.get("message_id") or record.get("id")
    if not identity:
        return ""
    return "web-pending:" + hashlib.sha256(str(identity).encode()).hexdigest() + ":"


def _user_digest(record):
    content = json.dumps(record.get("content"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(content.encode()).hexdigest()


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
    receipt = getattr(call, "result", None)
    parsed_receipt = receipt
    if (
        phase == "end"
        and isinstance(receipt, str)
        and (
            raw_name in {"execute_tool", "find_analysis_evidence", "read_analysis_evidence", "publish_alert_diagnosis"}
        )
    ):
        try:
            parsed_receipt = json.loads(receipt)
        except ValueError:
            parsed_receipt = receipt
    if raw_name == "execute_tool" and phase == "end":
        receipt = parsed_receipt
    # Retain handles and Workspace RecordRef triples before the public result is clipped.
    ref = parsed_receipt.get("result_ref") if raw_name == "execute_tool" and isinstance(parsed_receipt, dict) else None
    ws_receipt = None
    if phase == "end":
        from ai_agent.services.workspace_evidence import (
            WORKSPACE_EVIDENCE_TOOL_NAMES,
            strip_workspace_summaries_for_storage,
        )

        if raw_name in WORKSPACE_EVIDENCE_TOOL_NAMES and isinstance(parsed_receipt, dict):
            ws_receipt = strip_workspace_summaries_for_storage(parsed_receipt)
        elif (
            raw_name == "publish_alert_diagnosis"
            and isinstance(parsed_receipt, dict)
            and "workspace_evidence" in parsed_receipt
        ):
            raw_ws = parsed_receipt.get("workspace_evidence")
            ws_receipt = {
                "workspace_evidence": strip_workspace_summaries_for_storage(raw_ws)
                if isinstance(raw_ws, dict)
                else {"status": "invalid", "truncated_refs": True}
            }
    content, is_error = format_public_tool_result(raw_name, receipt)
    return {
        **({"_result_ref": ref} if phase == "end" and isinstance(ref, str) and not is_error else {}),
        **({"_workspace_receipt": ws_receipt} if phase == "end" and ws_receipt is not None else {}),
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

    def __init__(self, session_code, username, *, writing=False, user_message=None):
        self.key = self.session_key(session_code, username)
        self.run_id = uuid4().hex
        self.cancel_key = f"{self.key}:{self.run_id}:stop"
        self.closed = False
        prefix = _pending_prefix(user_message) if user_message else ""
        try:
            with cache_mutex(f"{self.key}:transition"):
                if prefix and cache.get(f"{self.key}:{prefix}stop"):
                    raise ValueError("本轮会话已停止，请重新提问")
                acquired = cache.add(self.key, self.run_id, timeout=_WEB_PENDING_TTL)
                if not acquired and prefix:
                    owner = cache.get(self.key)
                    if isinstance(owner, str) and owner.startswith(prefix):
                        acquired = update_chat_owner(self.key, owner, _WEB_PENDING_TTL, replacement=self.run_id)
                if not acquired:
                    raise ValueError("当前会话仍有正在执行的请求，请先停止或等待完成")
                # An ambiguous handover must never create a four-hour reservation.
                if not writing and not update_chat_owner(self.key, self.run_id, _RUN_TTL):
                    raise ValueError("当前会话预占已过期，请刷新后重试")
        except BaseException:
            self.close()
            raise

    def pending(self, record, *, uncertain=False):
        """Only generation for this persisted user turn may take over a Web reservation."""
        prefix = _pending_prefix(record)
        if not prefix:
            raise ValueError("无法确认当前会话轮次，请刷新后重试")
        owner = prefix + self.run_id
        if uncertain:
            owner = f"web-uncertain:{_user_digest(record)}:{owner}"
        turn_id = (record.get("property") or {}).get("turn_id")
        with cache_mutex(f"{self.key}:transition"):
            stopped = self.cancelled()
            if stopped:
                set_chat_cache(f"{self.key}:{prefix}stop", True, _RUN_TTL)
            if not stopped or uncertain:
                if turn_id:
                    set_chat_cache(f"{self.key}:{prefix}turn", str(turn_id), _WEB_PENDING_TTL)
                if not update_chat_owner(self.key, self.run_id, _WEB_PENDING_TTL, replacement=owner):
                    raise ValueError("当前会话预占已过期，请刷新后重试")
                self.closed = True
        # Commit the cancellation marker even on a transactional database cache.
        if stopped and not uncertain:
            raise ValueError("本轮会话已停止，请重新提问")

    @classmethod
    def reconcile_web(cls, session_code, username, read_records):
        """A missing row is not proof a timed-out POST failed. Keep its short lease."""
        key = cls.session_key(session_code, username)
        owner = cache.get(key)
        if not isinstance(owner, str):
            return
        if owner.startswith("web-stopping:"):
            parts = owner.split(":", 2)
            turn_id = parts[1] if len(parts) >= 2 else ""
            if not turn_id:
                return
            last_for_turn = None
            for row in read_records():
                if str((row.get("property") or {}).get("turn_id") or "") == turn_id and row.get("role") in {
                    "user",
                    "assistant",
                    "ai",
                    "tool",
                }:
                    last_for_turn = row
            if (
                last_for_turn is not None
                and last_for_turn.get("role") in {"assistant", "ai"}
                and last_for_turn.get("status") == "error"
                and not record_has_tool_calls(last_for_turn)
            ):
                with cache_mutex(f"{key}:transition"):
                    update_chat_owner(key, owner)
            return
        if not owner.startswith("web-uncertain:"):
            return
        _, digest, pending = owner.split(":", 2)
        user = last = None
        for last in read_records():
            if last.get("role") == "user":
                user = last
        prefix = _pending_prefix(user) if user else ""
        if not prefix or not pending.startswith(prefix) or digest != _user_digest(user):
            return
        with cache_mutex(f"{key}:transition"):
            if cache.get(f"{key}:{prefix}stop") or (
                last.get("role") in {"assistant", "ai"}
                and last.get("status") in {"complete", "completed", "error"}
                and _pending_prefix(last) == prefix
                and not record_has_tool_calls(last)
            ):
                update_chat_owner(key, owner)
            elif last is user:
                update_chat_owner(key, owner, _WEB_PENDING_TTL, replacement=pending)

    def cancelled(self):
        return bool(cache.get(self.cancel_key))

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                update_chat_owner(self.key, self.run_id)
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
    def pending_stopped(cls, session_code, username, user_message):
        """Only a stop for this persisted Web turn can close a user-only transcript."""
        prefix = _pending_prefix(user_message)
        return bool(prefix and cache.get(f"{cls.session_key(session_code, username)}:{prefix}stop"))

    @classmethod
    def stop(cls, session_code, username, *, interface=None):
        try:
            from ai_agent.services.whale_capabilities import get_stream_hub, stream_scope_key

            hub_stopped = get_stream_hub().request_cancel(
                stream_scope_key(username=username, session_code=session_code)
            )
        except Exception:
            hub_stopped = False
        key = cls.session_key(session_code, username)
        stopped_pending_turn = None
        stopping_owner = None
        with cache_mutex(f"{key}:transition"):
            run_id = cache.get(key)
            if not run_id:
                return bool(hub_stopped)
            if str(run_id).startswith("web-stopping:"):
                return True
            pending = str(run_id).split(":", 2)[-1] if str(run_id).startswith("web-uncertain:") else str(run_id)
            if pending.startswith("web-pending:"):
                prefix = pending.rsplit(":", 1)[0] + ":"
                turn_id = cache.get(f"{key}:{prefix}turn")
                set_chat_cache(f"{key}:{prefix}stop", True, _RUN_TTL)
                if pending != run_id:
                    stopped = True
                elif turn_id and interface is not None:
                    # Keep a bounded stopping lease until the terminal stop record is confirmed in AIDEV,
                    # preventing MCP continuation from writing a new turn before the stop record lands.
                    stopping_owner = f"web-stopping:{turn_id}:{uuid4().hex}"
                    stopped = update_chat_owner(key, run_id, _WEB_PENDING_TTL, replacement=stopping_owner)
                    if stopped:
                        stopped_pending_turn = str(turn_id)
                    else:
                        stopping_owner = None
                else:
                    stopped = update_chat_owner(key, run_id)
            else:
                set_chat_cache(f"{key}:{run_id}:stop", True, _RUN_TTL)
                return True
        if stopped_pending_turn and interface is not None and stopping_owner is not None:
            # Persist a closed terminal record so MCP continuation still works after cache TTL expires.
            release_lease = False
            try:
                from ai_agent.services.agui_history import EVIDENCE_SCOPES_KEY, WEB_STOPPED_KEY

                resp = interface.create_chat_session_content(
                    params={
                        "session_code": session_code,
                        "role": "assistant",
                        "content": "对话已停止",
                        "status": "error",
                        "property": {
                            "turn_id": stopped_pending_turn,
                            "builtin_property": {"message_id": f"{stopped_pending_turn}:stopped", "tool_calls": []},
                            "extra": {EVIDENCE_SCOPES_KEY: [], WEB_STOPPED_KEY: True},
                        },
                    },
                    username=username,
                    timeout=5,
                )
                if not isinstance(resp, dict) or resp.get("result") is not False:
                    data = resp.get("data") if isinstance(resp, dict) else None
                    if not isinstance(resp, dict) or (isinstance(data, dict) and data.get("id")) or "data" not in resp:
                        release_lease = True
                else:
                    # Explicit rejection means AIDEV did not commit the record; safe to release lease.
                    release_lease = True
            except OSError as error:
                # Uncertain whether AIDEV committed the stop record; keep the bounded stopping lease
                # so reconcile_web can observe it before a new turn is written.
                logger.warning("AG-UI pending stop record write uncertain, error_type=%s", type(error).__name__)
            except Exception as error:
                logger.warning("AG-UI pending stop record write failed, error_type=%s", type(error).__name__)
                release_lease = True
            if release_lease:
                with cache_mutex(f"{key}:transition"):
                    update_chat_owner(key, stopping_owner)
        return stopped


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


def _events(
    session_code,
    chunks,
    history,
    run,
    on_error,
    *,
    generative_ui_collector=None,
    artifact_collector=None,
    opening_events=None,
    captured_steer_key=None,
    captured_interrupt_key=None,
    stream_run_handle=None,
):
    message_id = uuid4().hex
    if generative_ui_collector is not None:
        history.evidence_store = generative_ui_collector.evidence_store
    text_started = False
    completed = False
    hitl_interrupt_record = None
    interrupt_persisted = False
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

    def emit(event, *, result_ref=None, workspace_receipt=None):
        if event["type"] == "TEXT_MESSAGE_START" and generative_ui_collector is not None:
            # 正文可能早于 done 中断，先登记待绑定卡片，只有完整结束才允许写入引用。
            history.set_publications([] if suppress_publications else generative_ui_collector.refs)
        internal_event = dict(event)
        if result_ref:
            internal_event["_result_ref"] = result_ref
        if workspace_receipt is not None:
            internal_event["_workspace_receipt"] = workspace_receipt
        history.record(internal_event)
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

    def _is_cancelled() -> bool:
        return run.cancelled() or bool(stream_run_handle is not None and stream_run_handle.is_cancelled())

    try:
        yield encode_event({"type": "RUN_STARTED", "threadId": session_code, "runId": run.run_id})
        for open_ev in opening_events or ():
            if isinstance(open_ev, dict):
                yield encode_event(open_ev)
        failed = _is_cancelled()
        for chunk in () if failed else chunks:
            if _is_cancelled():
                failed = True
                break
            text = chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk
            if text.startswith(":"):
                yield encode_event({"type": "RAW", "event": {"type": "heartbeat"}})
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
            if kind == "interrupt" and isinstance(payload.get("record"), dict):
                from hermes_core.whale import InterruptRecord

                for frame in flush_filtered_text() or ():
                    yield frame
                if text_started:
                    yield emit({"type": "TEXT_MESSAGE_END", "messageId": message_id})
                    message_id, text_started = uuid4().hex, False
                hitl_interrupt_record = InterruptRecord.from_dict(payload["record"])
                hitl_interrupt_record.turn_id = str(getattr(history, "turn_id", "") or hitl_interrupt_record.turn_id)
                completed = True
                break
            if kind == "steer":
                from hermes_core.whale import build_agui_user_steer_events

                for frame in flush_filtered_text() or ():
                    yield frame
                if text_started:
                    yield emit({"type": "TEXT_MESSAGE_END", "messageId": message_id})
                    message_id, text_started = uuid4().hex, False
                    if use_fence_filter:
                        fence_filter = GenerativeFenceStreamFilter()
                has_visible_tail_text = False
                steer_input_id = str(payload.get("input_id") or uuid4().hex)
                steer_content = str(payload.get("content") or "")
                steer_prop = payload.get("property") if isinstance(payload.get("property"), dict) else None
                persisted_id = history.write_steered_user_message(steer_input_id, steer_content, steer_prop)
                for user_event in build_agui_user_steer_events(
                    run_id=run.run_id,
                    input_id=steer_input_id,
                    persisted_message_id=persisted_id,
                    content=steer_content,
                ):
                    yield encode_event(user_event)
                continue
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
                        },
                        result_ref=call.get("_result_ref"),
                        workspace_receipt=call.get("_workspace_receipt"),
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
                if (
                    hitl_interrupt_record is None
                    and not closing
                    and not failed
                    and artifact_collector is not None
                    and artifact_collector.items()
                ):
                    history.set_artifacts(artifact_collector.manifest())
                interrupted = (
                    closing
                    or failed
                    or not completed
                    or (hitl_interrupt_record is None and bool(history.tools))
                    or _is_cancelled()
                )
                if hitl_interrupt_record is not None and not interrupted:
                    # Drop any sibling uncompleted tool calls captured before interrupt suspension.
                    history.tools.clear()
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
                if hitl_interrupt_record is not None and not interrupted and not history.failed:
                    from hermes_core.whale import build_persisted_interrupt_session_content

                    from ai_agent.services.whale_capabilities import (
                        delete_interrupt_record,
                        get_interrupt_store,
                        interrupt_scope_key,
                    )

                    store = get_interrupt_store()
                    eff_int_key = captured_interrupt_key or interrupt_scope_key(
                        username=history.username,
                        session_code=session_code,
                    )
                    cache_saved = False
                    try:
                        store.save(eff_int_key, hitl_interrupt_record)
                        cache_saved = True
                    except Exception as error:
                        interrupted = True
                        logger.error("AG-UI interrupt cache persistence failed, error_type=%s", type(error).__name__)

                    if cache_saved:
                        int_payload = build_persisted_interrupt_session_content(
                            hitl_interrupt_record,
                            session_code=session_code,
                        )
                        int_payload["property"]["turn_id"] = str(getattr(history, "turn_id", "") or "")
                        write_status, persisted_id = history.write_interrupt_record(int_payload)
                        if write_status == "persisted":
                            hitl_interrupt_record.content_id = persisted_id
                            try:
                                store.save(eff_int_key, hitl_interrupt_record)
                                interrupt_persisted = True
                            except Exception as error:
                                if hitl_interrupt_record.kind == "user_question":
                                    # Session row is durably persisted and recoverable from history.
                                    interrupt_persisted = True
                                    logger.warning(
                                        "AG-UI interrupt content_id cache refresh warning: %s",
                                        type(error).__name__,
                                    )
                                else:
                                    interrupted = True
                                    history.failed = True
                                    logger.error(
                                        "AG-UI approval interrupt cache refresh failed, error_type=%s",
                                        type(error).__name__,
                                    )
                        else:
                            interrupted = True
                            try:
                                delete_interrupt_record(store, eff_int_key, hitl_interrupt_record.interrupt_id)
                            except Exception as cleanup_error:
                                logger.warning(
                                    "AG-UI unconfirmed interrupt cache rollback warning: %s",
                                    type(cleanup_error).__name__,
                                )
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
                # 只有任务已确认且对话已完整落库，下一次显式提交才可以使用新键。
                if (
                    not interrupted
                    and not history.failed
                    and (submission := getattr(history, "manual_submission", None))
                ):
                    submission.acknowledge()
                if interrupted and not closing and not history.failed:
                    history.record(error_event)
            except Exception as error:
                interrupted, history.failed = True, True
                logger.error("AG-UI history cleanup failed, error_type=%s", type(error).__name__)
            finally:
                if generative_ui_collector is not None:
                    generative_ui_collector.discard_components()
                try:
                    if getattr(history, "username", None) and session_code:
                        from ai_agent.services.whale_capabilities import get_steer_mailbox, steer_scope_key

                        eff_steer_key = captured_steer_key or steer_scope_key(
                            username=history.username, session_code=session_code
                        )
                        get_steer_mailbox().close_run(eff_steer_key, run.run_id)
                except Exception:
                    pass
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
        if getattr(history, "resumed_interrupt_id", "") and getattr(history, "resumed_interrupt_scope_key", ""):
            try:
                from ai_agent.services.whale_capabilities import complete_monitor_interrupt_continuation

                complete_monitor_interrupt_continuation(
                    history.resumed_interrupt_scope_key,
                    history.resumed_interrupt_id,
                    run_id=run.run_id,
                )
            except Exception as error:
                logger.warning("AG-UI resumed continuation completion mark warning: %s", type(error).__name__)
        if hitl_interrupt_record is not None:
            if not interrupt_persisted:
                yield encode_event(error_event)
                return
            from hermes_core.whale import build_agui_interrupt_events

            for int_ev in build_agui_interrupt_events(
                thread_id=session_code,
                run_id=run.run_id,
                record=hitl_interrupt_record,
            ):
                yield encode_event(int_ev)
            yield "data: [DONE]\n\n"
            return

        if artifact_collector is not None and artifact_collector.items():
            from hermes_core.whale import build_agui_artifacts_generated_event

            yield encode_event(
                build_agui_artifacts_generated_event(
                    run_id=run.run_id,
                    artifacts=artifact_collector.items(),
                )
            )
        yield encode_event(
            {"type": "RUN_FINISHED", "threadId": session_code, "runId": run.run_id, "outcome": {"type": "success"}}
        )


def stream_events(
    session_code,
    chunks,
    history,
    run,
    on_error,
    *,
    generative_ui_collector=None,
    artifact_collector=None,
    opening_events=None,
    captured_steer_key=None,
    captured_interrupt_key=None,
    stream_run_handle=None,
):
    import contextvars

    from ai_agent.services.hermes_executor import iterate_in_context

    def close_unstarted():
        try:
            chunks.close()
        finally:
            if getattr(history, "resumed_interrupt_id", "") and getattr(history, "resumed_interrupt_scope_key", ""):
                try:
                    from ai_agent.services.whale_capabilities import rollback_monitor_interrupt_continuation

                    rollback_monitor_interrupt_continuation(
                        history.resumed_interrupt_scope_key,
                        history.resumed_interrupt_id,
                        run_id=run.run_id,
                    )
                except Exception:
                    pass
            run.close()

    return iterate_in_context(
        _events(
            session_code,
            chunks,
            history,
            run,
            on_error,
            generative_ui_collector=generative_ui_collector,
            artifact_collector=artifact_collector,
            opening_events=opening_events,
            captured_steer_key=captured_steer_key,
            captured_interrupt_key=captured_interrupt_key,
            stream_run_handle=stream_run_handle,
        ),
        contextvars.copy_context(),
        close_unstarted,
    )

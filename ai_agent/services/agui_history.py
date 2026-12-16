"""Save public AG-UI events using the platform session-content write contract."""

import json
import logging

from ai_agent.services.agent_trace import AGENT_TRACE_ID_KEY, valid_trace_id
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, UNAUTHORIZED_PLACEHOLDER, has_diagnosis_publication

logger = logging.getLogger("ai_whale")


def history_list(value) -> list | None:
    """历史中的列表字段可能是平台原样保留的 JSON 文本，只解码一层。"""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return None
    return value if isinstance(value, list) else None


def has_tool_calls(record) -> bool:
    """只有未设置或显式空列表才是无工具调用的回复，格式异常时不用于推荐。"""
    calls = record.get("tool_calls")
    return calls is not None and history_list(calls) != []


def _strict_equal(left, right) -> bool:
    """Strict structural equality distinguishing bool from int."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_strict_equal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_strict_equal(a, b) for a, b in zip(left, right))
    return left == right


def _value_matches_stored(expected, actual) -> bool:
    """Accept both raw JSON strings and auto-deserialized JSON objects returned by AIDEV POST."""
    if _strict_equal(expected, actual):
        return True
    if isinstance(expected, str) and isinstance(actual, dict | list):
        try:
            return _strict_equal(json.loads(expected), actual)
        except (ValueError, TypeError):
            return False
    if isinstance(actual, str) and isinstance(expected, dict | list):
        try:
            return _strict_equal(expected, json.loads(actual))
        except (ValueError, TypeError):
            return False
    return False


class AguiSessionHistory:
    def __init__(self, api, session_code, *, username, turn_id):
        self.api = api
        self.session_code = session_code
        self.username = username
        self.turn_id = turn_id
        self.user_message_id = turn_id
        self.text = None
        self.tools = {}
        self.written = set()
        self.failed = False
        self.pending_publications: list[dict] = []
        self.last_assistant_message_id = ""
        self.followup_context = None
        self.has_input_context = False
        self.is_temporary: bool | None = None
        self.user_input = ""
        self.previous_exchange = None
        self.alert_context = None
        self.direct_alert_id = None
        self.suggested_alert_id = None
        self.alert_queries = None
        self.manual_alert_task = None
        self.manual_submission = None
        self.recent_questions = frozenset()
        self.agent_trace_id = ""

    def set_agent_trace_id(self, trace_id):
        if valid_trace_id(trace_id):
            self.agent_trace_id = trace_id

    def set_publications(self, publications: list[dict]):
        self.pending_publications = list(publications or [])

    def _write(self, role, content, message_id, *, status="complete", extra=None, **builtin):
        if message_id in self.written:
            return False
        # A timeout can occur after commit. Do not retry and duplicate a message.
        self.written.add(message_id)
        prop = {
            "turn_id": self.turn_id,
            "builtin_property": {"message_id": message_id, **builtin},
        }
        if extra:
            prop["extra"] = extra
        payload = {
            "session_code": self.session_code,
            "role": role,
            "content": content,
            "status": status,
            "property": prop,
        }
        try:
            response = self.api.create_chat_session_content(json=payload, headers={"X-BKAIDEV-USER": self.username})
            data = response.get("data") if isinstance(response, dict) else None
            if (
                not isinstance(response, dict)
                or response.get("result") is False
                or not isinstance(data, dict)
                or not data.get("id")
            ):
                raise ValueError("Session-content creation was not confirmed")
            stored = (data.get("property") or {}).get("builtin_property") or data
            if any(
                not _value_matches_stored(value, stored.get(key))
                for key, value in payload["property"]["builtin_property"].items()
            ):
                raise ValueError("Session-content protocol fields were not retained")
            if "content" in data and not _value_matches_stored(content, data.get("content")):
                raise ValueError("Session-content body was not retained")
            if extra is not None:
                stored_extra = (data.get("property") or {}).get("extra")
                if not isinstance(stored_extra, dict) or any(
                    not _value_matches_stored(val, stored_extra.get(key)) for key, val in extra.items()
                ):
                    raise ValueError("Session-content extra fields were not retained")
            if role == "assistant":
                self.last_assistant_message_id = message_id
            return True
        except Exception as error:
            self.failed = True
            logger.error("AG-UI history write unconfirmed, error_type=%s", type(error).__name__)
            return False

    def _flush_text(self, status="complete", *, include_publications=False):
        if self.text is None:
            return False
        message_id, parts = self.text
        self.text = None
        extra = {}
        if not include_publications and parts and has_diagnosis_publication(self.pending_publications):
            if status == "error" or self.failed:
                parts = [UNAUTHORIZED_PLACEHOLDER]
            else:
                # 下一次工具调用会结束当前文字段。回放时仍须鉴权，卡片只在最终消息渲染一次。
                extra[GENERATIVE_UI_EXTRA_KEY] = [
                    {**ref, "text_only": True}
                    for ref in self.pending_publications
                    if str(ref.get("card_type")).startswith("alert_")
                ]
        if include_publications and self.pending_publications:
            extra[GENERATIVE_UI_EXTRA_KEY] = list(self.pending_publications)
            self.pending_publications = []
        if include_publications and self.agent_trace_id:
            extra[AGENT_TRACE_ID_KEY] = self.agent_trace_id
        if include_publications and self.manual_alert_task:
            extra["manual_alert_task"] = self.manual_alert_task
        if include_publications and self.alert_queries is not None:
            # 只保存推荐问题的种类。点击后必须重新鉴权和查询，不能复用上次权限。
            extra["alert_queries"] = self.alert_queries
        if parts or extra:
            return self._write(
                "assistant", "".join(parts), message_id, status=status, extra=extra or None, tool_calls=[]
            )
        return False

    def _finish_tool(self, call_id, result, *, status="complete", duration=0):
        call = self.tools.pop(call_id, None)
        if call is None:
            return
        if not self._write("assistant", "", f"{call_id}:call", tool_calls=[call]):
            return
        self._write(
            "tool",
            result,
            call_id,
            status=status,
            tool_call_id=call_id,
            error=status == "error",
            additional_kwargs={"duration": duration},
        )

    def record(self, event):
        kind = event["type"]
        if kind == "TEXT_MESSAGE_START":
            self._flush_text()
            self.text = (event["messageId"], [])
        elif kind == "TEXT_MESSAGE_CONTENT" and self.text is not None:
            self.text[1].append(event["delta"])
        elif kind == "TEXT_MESSAGE_END":
            self._flush_text()
        elif kind == "TOOL_CALL_START":
            self._flush_text()
            call_id = event["toolCallId"]
            if call_id not in self.tools and call_id not in self.written:
                function = {"name": event["toolCallName"], "arguments": ""}
                if event.get("description"):
                    function["description"] = event["description"]
                self.tools[call_id] = {"id": call_id, "type": "function", "function": function}
        elif kind == "TOOL_CALL_ARGS" and event["toolCallId"] in self.tools:
            self.tools[event["toolCallId"]]["function"]["arguments"] += event["delta"]
        elif kind == "TOOL_CALL_RESULT":
            self._finish_tool(
                event["toolCallId"],
                event["content"],
                status="error" if event.get("isError") else "complete",
                duration=event.get("duration", 0),
            )
        elif kind == "RUN_ERROR":
            self.finish(interrupted=True)
            self._write("assistant", event["message"], event["runId"], status="error", tool_calls=[])

    def finish(self, *, interrupted=False, publication_message_id=None):
        attach_metadata = not interrupted and not self.failed
        flushed = self._flush_text("error" if interrupted else "complete", include_publications=attach_metadata)
        if attach_metadata and (self.pending_publications or self.agent_trace_id) and not flushed:
            pubs = list(self.pending_publications)
            self.pending_publications = []
            msg_id = publication_message_id or f"{self.turn_id}:assistant"
            extra = {}
            if pubs:
                extra[GENERATIVE_UI_EXTRA_KEY] = pubs
            if self.agent_trace_id:
                extra[AGENT_TRACE_ID_KEY] = self.agent_trace_id
            self._write(
                "assistant",
                "",
                msg_id,
                status="complete",
                extra=extra,
                tool_calls=[],
            )
        elif interrupted or self.failed:
            self.pending_publications = []
        for call_id in list(self.tools):
            self._finish_tool(call_id, "工具执行结果未确认，请勿据此判断成功。", status="error")

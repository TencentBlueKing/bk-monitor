"""Save public AG-UI events using the platform session-content write contract."""

import json
import logging
import re

from ai_agent.services.alert_questions import alert_question_key
from ai_agent.services.agent_trace import AGENT_TRACE_ID_KEY, valid_trace_id
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY
from ai_agent.services.tool_presentation import GENERATIVE_UI_TOOL_NAMES

logger = logging.getLogger("ai_whale")
HISTORY_SCOPE_KEY = "whale_iam_scope"
NO_EVIDENCE_KEY = "whale_no_evidence"
EVIDENCE_SCOPES_KEY = "evidence_scopes"
_SCOPE_FIELDS = (
    "bk_biz_id",
    "index_set_id",
    "index_set_ids",
    "target_type",
    "no_apm_target",
    "app_name",
    "service_name",
    "source_tool",
    "alert_id",
    "id",
    "uid",
    "dashboard_uid",
    "table_id",
)
_DISCOVERY_TOOLS = {"lookup_tool", "lookup_tool_schema", "lookup_component", "lookup_metadata"}


def alert_context_ids(context, question=""):
    """Context can add a required permission, never replace a server-selected target."""
    items = context if isinstance(context, list) else [context]
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("__key") == "alert_id":
            yield item.get("__value")
        if "alert_id" in item:
            yield item["alert_id"]
    if match := re.search(r"告警([0-9]{1,32})(?![0-9])", alert_question_key(question)):
        yield match[1]


class EvidenceScopes:
    """Deduplicated resource identifiers and bound card references, never raw query results."""

    def __init__(self):
        self._items = {}
        self._unverified = set()

    def add(self, scope):
        self._items[json.dumps(scope, sort_keys=True)] = scope

    def add_alert(self, alert_id):
        if type(alert_id) not in (int, str) or not str(alert_id).strip():
            self._unverified.add(None)
            return
        self.add({"tool_name": "get_alert_info", "tool_args": {"id": str(alert_id)}})

    def observe(self, row):
        prop = row.get("property") or {}
        extra = prop.get("extra") if isinstance(prop.get("extra"), dict) else {}
        if row.get("role") == "user":
            if "alert_id" in extra:
                self.add_alert(extra["alert_id"])
            for alert_id in alert_context_ids(extra.get("context"), row.get("content")):
                self.add_alert(alert_id)
            return
        if row.get("role") not in {"assistant", "ai", "tool"}:
            return
        turn_id = prop.get("turn_id")
        # Intermediate text and tool rows are covered by the final server attestation.
        self._unverified.add(turn_id)
        scopes = extra.get(EVIDENCE_SCOPES_KEY)
        if turn_id and row["role"] != "tool" and isinstance(scopes, list):
            for scope in scopes:
                self.add(scope)
            self._unverified.discard(turn_id)

    def add_query(self, name, args):
        if name in GENERATIVE_UI_TOOL_NAMES or name == "publish_component" or name in _DISCOVERY_TOOLS:
            return
        fields = (
            ("category", "tool_name", "resource_context", "bk_biz_id")
            if name == "lookup_permissions"
            else _SCOPE_FIELDS
        )
        self.add({"tool_name": name, "tool_args": {k: args[k] for k in fields if k in args}})
        if "alert_id" in args:
            self.add_alert(args["alert_id"])

    def record_tool(self, call, scope):
        name = call["function"]["name"]
        if name in GENERATIVE_UI_TOOL_NAMES or name == "publish_component" or name in _DISCOVERY_TOOLS:
            return
        if scope is None and name != "execute_tool":
            try:
                args = json.loads(call["function"]["arguments"])
            except (TypeError, ValueError):
                args = None
            if isinstance(args, dict):
                self.add_query(name, args)
                return
        if scope is None:
            self._unverified.add(None)
            return
        self.add_query(scope["tool_name"], scope["tool_args"])

    def snapshot(self):
        return None if self._unverified else list(self._items.values())


def failed_without_evidence(result):
    """Only a structured inline failure receipt can attest that no evidence was returned."""
    try:
        receipt = json.loads(result) if isinstance(result, str) else result
    except ValueError:
        return False
    return (
        isinstance(receipt, dict)
        and receipt.get("isError") is True
        and isinstance(receipt.get("error"), str)
        and bool(receipt["error"])
        and receipt.keys()
        <= {
            "isError",
            "error",
            "tool_name",
            "message",
            "hint",
            "action_id",
            "action_name",
            "apply_url",
            "mcp_error_hint",
            "expected_input",
        }
    )


def _query_scope(call, result, store, result_ref=None):
    """Resolve the private result reference, never trust model-supplied IAM fields."""
    if store is None or call["function"]["name"] != "execute_tool":
        return None
    try:
        entry = store.get(result_ref or json.loads(result).get("result_ref"))
        args = json.loads(call["function"]["arguments"])
    except (AttributeError, TypeError, ValueError):
        return None
    if not entry or not isinstance(args, dict) or args.get("tool_name") != entry["tool_name"]:
        return None
    context = {k: v for k in _SCOPE_FIELDS if type(v := entry["arguments"].get(k)) in (str, int)}
    context.pop("no_apm_target", None)
    context.update(entry.get("resource_scope") or {})
    if context.get("target_type") == "scene":
        context.pop("index_set_id", None)
    if entry["tool_name"] == "get_alert_traces" and "app_name" not in context:
        data = entry.get("data") or {}
        rows = data.get("list", []) if isinstance(data, dict) else []
        apps = {row.get("app_name") for row in rows if isinstance(row, dict)}
        if len(apps) == 1 and all(isinstance(app, str) and app for app in apps):
            context["app_name"] = apps.pop()
    return {"tool_name": entry["tool_name"], "tool_args": {**context, "bk_biz_id": entry["bk_biz_id"]}}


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
    def __init__(self, api, session_code, *, username, turn_id, mark_final_answer=False):
        self.api = api
        self.session_code = session_code
        self.username = username
        self.turn_id = turn_id
        self.mark_final_answer = mark_final_answer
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
        self.alert_queries = None
        self.recent_questions = frozenset()
        self.agent_trace_id = ""
        self.write_guard = None
        self.evidence_store = None
        self.model_records = None
        self.alert_reader = None
        self.evidence_scopes = EvidenceScopes()

    def set_agent_trace_id(self, trace_id):
        if valid_trace_id(trace_id):
            self.agent_trace_id = trace_id

    def set_publications(self, publications: list[dict]):
        self.pending_publications = list(publications or [])

    def _write(self, role, content, message_id, *, status="complete", extra=None, **builtin):
        if callable(self.write_guard) and not self.write_guard():
            self.failed = True
            logger.warning(
                "AG-UI history write blocked after losing run ownership: session_code=%s turn_id=%s",
                self.session_code,
                self.turn_id,
            )
            return False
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

    def _attach_evidence_scopes(self, extra, message_id=None):
        if self.direct_alert_id:
            self.evidence_scopes.add_alert(self.direct_alert_id)
        for alert_id in alert_context_ids(self.alert_context, self.user_input):
            self.evidence_scopes.add_alert(alert_id)
        for ref in extra.get(GENERATIVE_UI_EXTRA_KEY, []):
            self.evidence_scopes.add(
                {
                    "publication_id": ref["publication_id"],
                    "turn_id": self.turn_id,
                    "assistant_message_id": message_id,
                }
            )
        scopes = self.evidence_scopes.snapshot()
        extra[EVIDENCE_SCOPES_KEY] = scopes

    def _final_metadata(self, extra, message_id):
        if self.mark_final_answer:
            extra["final_answer"] = True
        self._attach_evidence_scopes(extra, message_id)
        if extra.get(EVIDENCE_SCOPES_KEY) is None:
            extra.pop(EVIDENCE_SCOPES_KEY, None)

    def _flush_text(self, status="complete", *, include_publications=False):
        if self.text is None:
            return False
        message_id, parts = self.text
        self.text = None
        extra = {}
        if include_publications and self.pending_publications:
            extra[GENERATIVE_UI_EXTRA_KEY] = list(self.pending_publications)
            self.pending_publications = []
        if include_publications and self.agent_trace_id:
            extra[AGENT_TRACE_ID_KEY] = self.agent_trace_id
        if include_publications and self.alert_queries is not None:
            # 只保存推荐问题的种类。点击后必须重新鉴权和查询，不能复用上次权限。
            extra["alert_queries"] = self.alert_queries
        if parts or extra:
            if include_publications:
                self._final_metadata(extra, message_id)
            elif status == "error":
                # Interrupted turns can still quote earlier turns' observations, so persist
                # evidence scopes without setting final_answer so both MCP and Web re-check IAM.
                self._attach_evidence_scopes(extra, message_id)
                if extra.get(EVIDENCE_SCOPES_KEY) is None:
                    extra.pop(EVIDENCE_SCOPES_KEY, None)
            return self._write(
                "assistant", "".join(parts), message_id, status=status, extra=extra or None, tool_calls=[]
            )
        return False

    def _finish_tool(self, call_id, result, *, status="complete", duration=0, result_ref=None):
        call = self.tools.pop(call_id, None)
        if call is None:
            return
        if status == "error" and call["function"]["name"] == "execute_tool" and failed_without_evidence(result):
            extra = {NO_EVIDENCE_KEY: True}
        else:
            scope = _query_scope(call, result, self.evidence_store, result_ref) if status == "complete" else None
            self.evidence_scopes.record_tool(call, scope)
            extra = {HISTORY_SCOPE_KEY: scope} if scope else None
        if not self._write("assistant", "", f"{call_id}:call", tool_calls=[call], extra=extra):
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
                result_ref=event.get("_result_ref"),
            )
        elif kind == "RUN_ERROR":
            self.finish(interrupted=True)
            extra = {}
            self._attach_evidence_scopes(extra, event["runId"])
            if extra.get(EVIDENCE_SCOPES_KEY) is None:
                extra.pop(EVIDENCE_SCOPES_KEY, None)
            self._write(
                "assistant", event["message"], event["runId"], status="error", extra=extra or None, tool_calls=[]
            )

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
            self._final_metadata(extra, msg_id)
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

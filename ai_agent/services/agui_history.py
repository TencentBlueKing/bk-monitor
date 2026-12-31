"""Save public AG-UI events using the platform session-content write contract."""

from dataclasses import dataclass
import json
import logging
import re

from ai_agent.services.alert_questions import alert_question_key, start_alert_id
from ai_agent.services.agent_trace import AGENT_TRACE_ID_KEY, valid_trace_id
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, UNAUTHORIZED_PLACEHOLDER, has_diagnosis_publication

logger = logging.getLogger("ai_whale")
HISTORY_SCOPE_KEY = "whale_iam_scope"
NO_EVIDENCE_KEY = "whale_no_evidence"
MANUAL_READONLY_REPLY = "当前入口仅支持查询，未发起分析。请在监控告警详情页发起手动分析。"
EVIDENCE_SCOPES_KEY = "evidence_scopes"
UNVERIFIED_EVIDENCE_KEY = "whale_unverified_evidence"
WEB_STOPPED_KEY = "whale_web_stopped"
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
    "table",
    "data_source_label",
    "data_type_label",
)
_DISCOVERY_TOOLS = {
    "lookup_tool",
    "lookup_tool_schema",
    "lookup_component",
    "ask_user",
    "save_session_artifact",
    "aidev_knowledge_query",
}
_EXPLICIT_ALERT_ID_RE = re.compile(
    r"(?:告警\s*id\s*(?:为|[:：=])|alert_id\s*[:=：])\s*([0-9]{1,32})(?![0-9])",
    re.IGNORECASE,
)
_DIRECT_ALERT_QUESTION_PATTERNS = (
    re.compile(r"(?:帮我)?分析(?:一下)?告警([0-9]{1,32})(?:的告警事件)?"),
    re.compile(r"查看告警([0-9]{1,32})的(?:trace|日志|异常维度|事件)分析"),
    re.compile(r"查看告警([0-9]{1,32})的时间线"),
    re.compile(r"查看告警([0-9]{1,32})的指标趋势"),
    re.compile(r"告警([0-9]{1,32})的峰值和触发阈值相差多少"),
    re.compile(r"告警([0-9]{1,32})影响了哪些实例"),
    re.compile(r"告警([0-9]{1,32})期间有哪些异常日志"),
    re.compile(r"告警([0-9]{1,32})的错误日志能和trace对上吗"),
    re.compile(r"告警([0-9]{1,32})的错误span有哪些共同点"),
    re.compile(r"告警([0-9]{1,32})的日志样本能说明哪些问题"),
    re.compile(r"告警([0-9]{1,32})的异常集中在哪些维度"),
)


def alert_context_ids(context, question=""):
    """Context can add a required permission, never replace a server-selected target."""
    decoded = history_list(context)
    items = decoded if decoded is not None else [context]
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("__key") == "alert_id":
            yield item.get("__value")
        if "alert_id" in item:
            yield item["alert_id"]
    if isinstance(question, str) and question:
        for match in _EXPLICIT_ALERT_ID_RE.finditer(question):
            yield match[1]
        key = alert_question_key(question)
        if key:
            for pattern in _DIRECT_ALERT_QUESTION_PATTERNS:
                if match := pattern.fullmatch(key):
                    yield match[1]
                    break


def is_manual_readonly_receipt(turn_id, row):
    """Only the fixed, server-attested refusal has no alert lookup to authorize."""
    prop = row.get("property") or {}
    if not isinstance(prop, dict) or not isinstance(prop.get("builtin_property") or {}, dict):
        return False
    extra = prop.get("extra")
    return bool(
        turn_id
        and prop.get("turn_id") == turn_id
        and row.get("role") in {"assistant", "ai"}
        and row.get("status") == "complete"
        and row.get("content") == MANUAL_READONLY_REPLY
        and isinstance(extra, dict)
        and extra.get(NO_EVIDENCE_KEY) is True
        and history_list(extra.get(EVIDENCE_SCOPES_KEY)) == []
        and not extra.get(GENERATIVE_UI_EXTRA_KEY)
        and not extra.get(UNVERIFIED_EVIDENCE_KEY)
        and not record_has_tool_calls(row)
    )


class EvidenceScopes:
    """Deduplicated resource identifiers and bound card references, never raw query results."""

    def __init__(self):
        self._items = {}
        self._unverified = set()
        self._manual_question = None

    def add(self, scope):
        self._items[json.dumps(scope, sort_keys=True)] = scope

    def add_alert(self, alert_id):
        if type(alert_id) not in (int, str) or not str(alert_id).strip():
            self._unverified.add(None)
            return
        self.add({"tool_name": "get_alert_info", "tool_args": {"id": str(alert_id)}})

    def _flush_manual_question(self, reply=None):
        if self._manual_question is not None:
            turn_id, question = self._manual_question
            self._manual_question = None
            if reply is None or not is_manual_readonly_receipt(turn_id, reply):
                for alert_id in alert_context_ids(None, question):
                    self.add_alert(alert_id)

    def observe(self, row):
        self._flush_manual_question(row)
        prop = row.get("property") or {}
        extra = prop.get("extra") if isinstance(prop.get("extra"), dict) else {}
        if row.get("role") == "user":
            if "alert_id" in extra:
                self.add_alert(extra["alert_id"])
            # 仅延后固定手动指令的文本推断，显式上下文和真实工具证据始终单独校验。
            question = row.get("content")
            if start_alert_id(question):
                self._manual_question = (prop.get("turn_id"), question)
                question = ""
            for alert_id in alert_context_ids(extra.get("context"), question):
                self.add_alert(alert_id)
            return
        if row.get("role") not in {"assistant", "ai", "tool"}:
            return
        turn_id = prop.get("turn_id")
        # Intermediate text and tool rows are covered by the final server attestation.
        self._unverified.add(turn_id)
        scopes = history_list(extra.get(EVIDENCE_SCOPES_KEY)) if EVIDENCE_SCOPES_KEY in extra else None
        if turn_id and row["role"] != "tool" and scopes is not None:
            if all(isinstance(scope, dict) for scope in scopes):
                for scope in scopes:
                    self.add(scope)
                self._unverified.discard(turn_id)

    def _skip_scope_tool(name):
        from ai_agent.services.tool_presentation import GENERATIVE_UI_TOOL_NAMES

        return name in GENERATIVE_UI_TOOL_NAMES or name == "publish_component" or name in _DISCOVERY_TOOLS

    def add_query(self, name, args):
        if EvidenceScopes._skip_scope_tool(name):
            return
        if name in {"find_analysis_evidence", "read_analysis_evidence"}:
            ws_fields = (
                "bk_biz_id",
                "alert_id",
                "incident_id",
                "workspace_id",
                "record_id",
                "record_version",
                "verify_workspace_ref",
                "no_workspace_data",
            )
            self.add({"tool_name": name, "tool_args": {k: args[k] for k in ws_fields if k in args}})
            if "alert_id" in args:
                self.add_alert(args["alert_id"])
            return
        if name == "lookup_metadata":
            self.add({"tool_name": "list_bcs_clusters", "tool_args": {k: args[k] for k in ("bk_biz_id",) if k in args}})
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
        if EvidenceScopes._skip_scope_tool(name):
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
        self._flush_manual_question()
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


def _record_workspace_tool_scopes(evidence_scopes: EvidenceScopes, call: dict, result) -> bool:
    """Record subject & exact RecordRef scopes for explicit Workspace tools and slow-path diagnosis prefetch."""
    fn = call.get("function") if isinstance(call.get("function"), dict) else {}
    name = fn.get("name")
    if name not in {"find_analysis_evidence", "read_analysis_evidence", "publish_alert_diagnosis"}:
        return False
    try:
        call_args = json.loads(fn.get("arguments") or "{}")
    except (TypeError, ValueError):
        call_args = None
    if not isinstance(call_args, dict):
        evidence_scopes._unverified.add(None)
        return True
    parsed = result
    if isinstance(parsed, str):
        try:
            parsed = json.loads(parsed)
        except (TypeError, ValueError):
            parsed = None

    if name == "publish_alert_diagnosis":
        if not isinstance(parsed, dict):
            evidence_scopes._unverified.add(None)
            return True
        if "workspace_evidence" not in parsed:
            return False
        ws_ev = parsed.get("workspace_evidence")
        if not isinstance(ws_ev, dict) or ws_ev.get("truncated_refs") is True:
            evidence_scopes._unverified.add(None)
            return True
        refs = ws_ev.get("refs") or []
        rec_count = ws_ev.get("record_count", len(refs) if isinstance(refs, list) else -1)
        if not isinstance(refs, list) or rec_count != len(refs):
            evidence_scopes._unverified.add(None)
            return True
        if not refs:
            return False
        subj = ws_ev.get("subject") if isinstance(ws_ev.get("subject"), dict) else {}
        subj_alert = str(subj.get("alert_id") or call_args.get("alert_id") or "").strip()
        if not subj_alert:
            evidence_scopes._unverified.add(None)
            return True
        evidence_scopes.add_alert(subj_alert)
        for ref in refs:
            if not (
                isinstance(ref, dict)
                and isinstance(ref.get("workspace_id"), str)
                and isinstance(ref.get("record_id"), str)
                and type(ref.get("record_version")) is int
            ):
                evidence_scopes._unverified.add(None)
                return True
            evidence_scopes.add_query(
                "read_analysis_evidence",
                {
                    "alert_id": subj_alert,
                    "workspace_id": ref["workspace_id"],
                    "record_id": ref["record_id"],
                    "record_version": ref["record_version"],
                    "verify_workspace_ref": True,
                },
            )
        return True

    if not isinstance(parsed, dict) or parsed.get("truncated_refs") is True:
        evidence_scopes._unverified.add(None)
        return True
    subj = parsed.get("subject") if isinstance(parsed.get("subject"), dict) else {}
    arg_alert = (
        str(call_args["alert_id"]).strip()
        if isinstance(call_args.get("alert_id"), str | int) and not isinstance(call_args.get("alert_id"), bool)
        else ""
    )
    arg_incident = (
        str(call_args["incident_id"]).strip()
        if isinstance(call_args.get("incident_id"), str | int) and not isinstance(call_args.get("incident_id"), bool)
        else ""
    )
    subj_alert = str(subj.get("alert_id") or arg_alert or "").strip()
    subj_incident = str(subj.get("incident_id") or arg_incident or "").strip()
    if (arg_alert and subj.get("alert_id") and arg_alert != str(subj.get("alert_id")).strip()) or (
        arg_incident and subj.get("incident_id") and arg_incident != str(subj.get("incident_id")).strip()
    ):
        evidence_scopes._unverified.add(None)
        return True

    if parsed.get("isError") is True and "refs" not in parsed and "ref" not in parsed:
        err_args: dict = {"no_workspace_data": True}
        if subj_alert and not subj_incident:
            err_args["alert_id"] = subj_alert
        elif subj_incident and not subj_alert:
            err_args["incident_id"] = subj_incident
        evidence_scopes.add_query(name, err_args)
        return True

    if bool(subj_alert) == bool(subj_incident):
        evidence_scopes._unverified.add(None)
        return True
    subj_kwargs = {"alert_id": subj_alert} if subj_alert else {"incident_id": subj_incident}
    evidence_scopes.add_query("find_analysis_evidence", subj_kwargs)

    if name == "find_analysis_evidence":
        refs = parsed.get("refs") or []
        rec_count = parsed.get("record_count", 0)
        if not isinstance(refs, list) or rec_count != len(refs):
            evidence_scopes._unverified.add(None)
            return True
        for ref in refs:
            if not (
                isinstance(ref, dict)
                and isinstance(ref.get("workspace_id"), str)
                and isinstance(ref.get("record_id"), str)
                and type(ref.get("record_version")) is int
            ):
                evidence_scopes._unverified.add(None)
                return True
            evidence_scopes.add_query(
                "read_analysis_evidence",
                {
                    **subj_kwargs,
                    "workspace_id": ref["workspace_id"],
                    "record_id": ref["record_id"],
                    "record_version": ref["record_version"],
                    "verify_workspace_ref": True,
                },
            )
        return True

    ref = parsed.get("ref")
    if not (
        isinstance(ref, dict)
        and isinstance(ref.get("workspace_id"), str)
        and isinstance(ref.get("record_id"), str)
        and type(ref.get("record_version")) is int
    ):
        evidence_scopes._unverified.add(None)
        return True
    evidence_scopes.add_query(
        "read_analysis_evidence",
        {
            **subj_kwargs,
            "workspace_id": ref["workspace_id"],
            "record_id": ref["record_id"],
            "record_version": ref["record_version"],
            "verify_workspace_ref": True,
        },
    )
    return True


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


def record_has_tool_calls(record) -> bool:
    """同时检查 builtin_property 和顶层 tool_calls，空数组或 JSON 空数组视为无工具调用，异常值按有工具处理。"""
    if not isinstance(record, dict):
        return False
    prop = record.get("property")
    builtin = prop.get("builtin_property") if isinstance(prop, dict) else None
    return (isinstance(builtin, dict) and has_tool_calls(builtin)) or has_tool_calls(record)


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


@dataclass(frozen=True)
class WebHistory:
    """Web 会话归属已核实。仅 records 可用于模型上下文，进度定位符只供服务端重新鉴权后查询。"""

    records: list
    progress_id: str


class AguiSessionHistory:
    def __init__(self, api, session_code, *, username, turn_id, mark_final_answer=False):
        self.api = api
        self.session_code = session_code
        self.username = username
        self.turn_id = turn_id
        self.user_message_id = turn_id
        self.mark_final_answer = mark_final_answer
        self.text = None
        self.tools = {}
        self.written = set()
        self.failed = False
        self.pending_publications: list[dict] = []
        self.pending_artifacts: list[dict] = []
        self.last_assistant_message_id = ""
        self.followup_context = None
        self.has_input_context = False
        self.is_temporary: bool | None = None
        self.session_data: dict | None = None
        self.user_input = ""
        self.previous_exchange = None
        self.alert_context = None
        self.direct_alert_id = None
        self.suggested_alert_id = None
        self.alert_queries = None
        self.manual_alert_task = None
        self.manual_progress_id = None
        self.manual_readonly = False
        self.manual_submission = None
        self.recent_questions = frozenset()
        self.agent_trace_id = ""
        self.trace_drilldown = False
        self.trace_drilldown_context = None
        self.write_guard = None
        self.evidence_store = None
        self.model_records = None
        self.alert_reader = None
        self.evidence_scopes = EvidenceScopes()
        self.resumed_interrupt_id = ""
        self.resumed_interrupt_scope_key = ""

    def set_agent_trace_id(self, trace_id):
        if valid_trace_id(trace_id):
            self.agent_trace_id = trace_id

    def set_publications(self, publications: list[dict]):
        self.pending_publications = list(publications or [])

    def set_artifacts(self, artifacts: list[dict]):
        self.pending_artifacts = list(artifacts or [])

    def write_interrupt_record(self, payload: dict) -> tuple[str, int | str | None]:
        """Persist a pending ``role='interrupt'`` row and distinguish confirmed, rejected, and unknown writes."""
        if callable(self.write_guard) and not self.write_guard():
            self.failed = True
            logger.warning(
                "AG-UI interrupt write blocked after losing run ownership: session_code=%s turn_id=%s",
                self.session_code,
                self.turn_id,
            )
            return "rejected", None
        prop = payload.get("property") if isinstance(payload, dict) else None
        builtin = prop.get("builtin_property") if isinstance(prop, dict) else None
        if not isinstance(payload, dict) or payload.get("role") != "interrupt" or not isinstance(builtin, dict):
            self.failed = True
            logger.error("AG-UI interrupt payload invalid before write")
            return "rejected", None
        try:
            response = self.api.create_chat_session_content(json=payload, headers={"X-BKAIDEV-USER": self.username})
        except Exception as error:
            self.failed = True
            logger.error("AG-UI interrupt history write unconfirmed, error_type=%s", type(error).__name__)
            return "unknown", None
        if not isinstance(response, dict):
            self.failed = True
            logger.error("AG-UI interrupt history write returned non-dict response")
            return "unknown", None
        if response.get("result") is False:
            self.failed = True
            logger.error("AG-UI interrupt history write rejected by platform")
            return "rejected", None
        data = response.get("data")
        if not isinstance(data, dict) or not data.get("id"):
            self.failed = True
            logger.error("AG-UI interrupt history write missing confirmed id")
            return "unknown", None
        stored = (data.get("property") or {}).get("builtin_property") or data
        if any(not _value_matches_stored(value, stored.get(key)) for key, value in builtin.items()):
            self.failed = True
            logger.error("AG-UI interrupt protocol fields were not retained")
            return "unknown", None
        if "role" in data and str(data.get("role") or "") != "interrupt":
            self.failed = True
            logger.error("AG-UI interrupt role was not retained")
            return "unknown", None
        if "content" in data and not _value_matches_stored(payload.get("content"), data.get("content")):
            self.failed = True
            logger.error("AG-UI interrupt content was not retained")
            return "unknown", None
        return "persisted", data["id"]

    def _write(self, role, content, message_id, *, status="complete", extra=None, artifacts=None, **builtin):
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
        if artifacts:
            prop["artifacts"] = list(artifacts)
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
        if self.failed or scopes is None:
            extra.pop(EVIDENCE_SCOPES_KEY, None)
            extra[UNVERIFIED_EVIDENCE_KEY] = True
            return
        extra[EVIDENCE_SCOPES_KEY] = scopes

    def _final_metadata(self, extra, message_id, text=""):
        if self.mark_final_answer:
            extra["final_answer"] = True
        # 只读入口直接返回固定提示，未使用会话中任何告警数据。
        if (
            self.manual_readonly
            and not self.failed
            and text == MANUAL_READONLY_REPLY
            and start_alert_id(self.user_input)
            and not self.tools
            and not extra.get(GENERATIVE_UI_EXTRA_KEY)
        ):
            extra[NO_EVIDENCE_KEY] = True
            extra[EVIDENCE_SCOPES_KEY] = []
            return
        self._attach_evidence_scopes(extra, message_id)

    def _flush_text(self, status="complete", *, include_publications=False, final=False):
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
        artifacts = None
        if include_publications and self.pending_artifacts:
            artifacts = list(self.pending_artifacts)
            self.pending_artifacts = []
        if include_publications and self.agent_trace_id:
            extra[AGENT_TRACE_ID_KEY] = self.agent_trace_id
        if include_publications and self.manual_alert_task:
            extra["manual_alert_task"] = self.manual_alert_task
        if include_publications and self.alert_queries is not None:
            # 只保存推荐问题的种类。点击后必须重新鉴权和查询，不能复用上次权限。
            extra["alert_queries"] = self.alert_queries
        if parts or extra or artifacts:
            text = "".join(parts)
            if include_publications:
                self._final_metadata(extra, message_id, text)
            elif final or status == "error":
                # Interrupted or write-failed turns can still quote observed evidence, so persist
                # either verified evidence scopes or an explicit unverified marker without final_answer.
                self._attach_evidence_scopes(extra, message_id)
            elif self.failed:
                extra[UNVERIFIED_EVIDENCE_KEY] = True
            return self._write(
                "assistant",
                text,
                message_id,
                status=status,
                extra=extra or None,
                artifacts=artifacts,
                tool_calls=[],
            )
        return False

    def _finish_tool(self, call_id, result, *, status="complete", duration=0, result_ref=None, workspace_receipt=None):
        call = self.tools.pop(call_id, None)
        if call is None:
            return
        ws_source = workspace_receipt if workspace_receipt is not None else result
        if status == "error" and call["function"]["name"] == "execute_tool" and failed_without_evidence(result):
            extra = {NO_EVIDENCE_KEY: True}
        elif call["function"]["name"] == "ask_user" and status == "complete":
            snap = self.evidence_scopes.snapshot()
            extra = {EVIDENCE_SCOPES_KEY: snap} if snap is not None else {UNVERIFIED_EVIDENCE_KEY: True}
        elif _record_workspace_tool_scopes(self.evidence_scopes, call, ws_source):
            extra = None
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

    def write_steered_user_message(self, input_id: str, content: str, property_data: dict | None = None) -> str:
        """Persist a mid-run steered user message independently of assistant text buffers."""
        if callable(self.write_guard) and not self.write_guard():
            self.failed = True
            return str(input_id)
        dedup_key = f"steer-user:{input_id}"
        if dedup_key in self.written:
            return str(input_id)
        self.written.add(dedup_key)
        prop: dict = {
            "turn_id": self.turn_id,
            "builtin_property": {"message_id": str(input_id)},
        }
        if isinstance(property_data, dict):
            if "docSchema" in property_data:
                prop["docSchema"] = property_data["docSchema"]
            if isinstance(property_data.get("extra"), dict):
                prop["extra"] = dict(property_data["extra"])
        payload = {
            "session_code": self.session_code,
            "role": "user",
            "content": content,
            "status": "complete",
            "property": prop,
        }
        try:
            response = self.api.create_chat_session_content(json=payload, headers={"X-BKAIDEV-USER": self.username})
            data = response.get("data") if isinstance(response, dict) else None
            if isinstance(data, dict) and data.get("id") is not None:
                return str(data["id"])
        except Exception as error:
            logger.warning("AG-UI steered user message write unconfirmed, error_type=%s", type(error).__name__)
        return str(input_id)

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
                workspace_receipt=event.get("_workspace_receipt"),
            )
        elif kind == "RUN_ERROR":
            self.finish(interrupted=True)
            extra = {}
            self._attach_evidence_scopes(extra, event["runId"])
            self._write(
                "assistant", event["message"], event["runId"], status="error", extra=extra or None, tool_calls=[]
            )

    def finish(self, *, interrupted=False, publication_message_id=None):
        attach_metadata = not interrupted and not self.failed
        flushed = self._flush_text(
            "error" if interrupted else "complete", include_publications=attach_metadata, final=True
        )
        if (
            attach_metadata
            and (self.pending_publications or self.pending_artifacts or self.agent_trace_id)
            and not flushed
        ):
            pubs = list(self.pending_publications)
            self.pending_publications = []
            arts = list(self.pending_artifacts)
            self.pending_artifacts = []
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
                artifacts=arts or None,
                tool_calls=[],
            )
        elif interrupted or self.failed:
            self.pending_publications = []
            self.pending_artifacts = []
        for call_id in list(self.tools):
            self._finish_tool(call_id, "工具执行结果未确认，请勿据此判断成功。", status="error")

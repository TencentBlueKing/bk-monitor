"""将平台会话恢复为模型历史，保留工具证据及未确认状态。"""

import json

from ai_agent.services.alert_questions import is_diagnosis_scope_reply
from ai_agent.services.agui_history import history_list
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, HistoryPublicationAccess

HISTORY_INSTRUCTION = (
    "历史消息用于理解对象、约束和进度，围绕最新输入回答或继续当前任务；历史未应答问题不自动成为本轮请求。"
)


def protocol_field(record, name, default=None):
    if name in record:
        return record[name]
    return ((record.get("property") or {}).get("builtin_property") or {}).get(name, default)


def normalize_tool_calls(record):
    calls = []
    stored = protocol_field(record, "tool_calls", [])
    if not isinstance(stored, list):
        return calls
    for call in stored:
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        if not call.get("id") or not isinstance(function, dict) or not function.get("name"):
            continue
        arguments = function.get("arguments", "{}")
        if isinstance(arguments, dict):
            arguments = json.dumps(arguments, ensure_ascii=False)
        try:
            if not isinstance(arguments, str) or not isinstance(json.loads(arguments), dict):
                continue
        except ValueError:
            continue
        calls.append(
            {
                "id": str(call["id"]),
                "type": "function",
                "function": {"name": str(function["name"]), "arguments": arguments},
            }
        )
    return calls


def repair_tool_pairs(turns):
    result, pending, seen = [], {}, set()

    def close_pending():
        for call_id in pending:
            result.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": '{"status":"unconfirmed","message":"历史中缺少工具结果，不能判断执行成功。"}',
                }
            )
        pending.clear()

    for turn in turns:
        if turn["role"] == "tool":
            call_id = turn["tool_call_id"]
            if call_id in pending:
                result.append(turn)
                del pending[call_id]
            continue
        if turn.get("tool_calls"):
            calls = [call for call in turn["tool_calls"] if call["id"] not in seen]
            seen.update(call["id"] for call in calls)
            turn = {**turn, "tool_calls": calls}
            if not calls:
                turn.pop("tool_calls")
        if not turn.get("content") and not turn.get("tool_calls"):
            continue
        close_pending()
        pending.update((call["id"], call) for call in turn.get("tool_calls", []))
        result.append(turn)
    close_pending()
    return result


def diagnosis_call_ids(row):
    for call in history_list(protocol_field(row, "tool_calls")) or []:
        if (
            isinstance(call, dict)
            and isinstance(call.get("function"), dict)
            and call["function"].get("name") == "publish_alert_diagnosis"
        ):
            yield str(call.get("id") or "")


def no_card_call_id(row):
    """只为无卡片的监控回执放行正文。缺回执或无法解析时保留诊断保护。"""
    if row.get("role") != "tool" or not (call_id := protocol_field(row, "tool_call_id")):
        return None
    result = row.get("content")
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except (ValueError, RecursionError):
            return None
    if not isinstance(result, dict) or result.get("card_count") or result.get("components"):
        return None
    if result.get("error") or result.get("status") in (
        "running",
        "no_precomputed_analysis",
        "analysis_task_missing",
        "alert_analysis_failed",
        "alert_analysis_timeout",
        "alert_analysis_upstream_error",
        "incident_permission_denied",
        "incident_authorization_unavailable",
    ):
        return str(call_id)
    return None


def is_unreferenced_diagnosis(row):
    # 旧版固定回复可能没有任何工具或卡片引用。
    extra = (row.get("property") or {}).get("extra") or {}
    return not extra.get(GENERATIVE_UI_EXTRA_KEY) and is_diagnosis_scope_reply(row.get("content"))


def can_use_model_turn(records, access, *, diagnosis_called=False):
    """工具结果与自由表述可能先于卡片引用出现，必须整轮核验后才能交给模型。"""
    verified = False
    pending = set()
    seen = set()
    for row in records:
        role = str(row.get("role") or "").removeprefix("hidden-")
        if role not in ("assistant", "ai", "pause", "tool"):
            continue
        prop = row.get("property") or {}
        turn_id = str(prop.get("turn_id") or "")
        # 无卡回执只能解除同轮同一调用的保护。缺失、乱序和重复的回执不能作为凭证。
        if role == "tool":
            key = (turn_id, str(protocol_field(row, "tool_call_id") or ""))
            if key in pending and no_card_call_id(row) == key[1]:
                pending.remove(key)
            elif key in seen or row.get("name") == "publish_alert_diagnosis":
                diagnosis_called = True
        else:
            if row.get("name") == "publish_alert_diagnosis":
                diagnosis_called = True
            for call_id in diagnosis_call_ids(row):
                key = (turn_id, call_id)
                if not call_id or key in seen:
                    diagnosis_called = True
                pending.add(key)
                seen.add(key)
        extra = prop.get("extra") or {}
        refs = history_list(extra.get(GENERATIVE_UI_EXTRA_KEY))
        if GENERATIVE_UI_EXTRA_KEY in extra:
            if not isinstance(refs, list) or not refs:
                return False
            authorized, diagnosis = access.authorized(refs, turn_id=prop.get("turn_id"))
            if not authorized:
                return False
            verified |= diagnosis
    return verified or not (diagnosis_called or pending)


def _model_history(records, access):
    start = 0
    for index, row in enumerate(records):
        if row.get("role") not in ("user", "user-image", "hidden-user", "hidden"):
            continue
        yield from _checked_turn(records[start:index], access)
        yield row
        start = index + 1
    yield from _checked_turn(records[start:], access)


def _checked_turn(records, access):
    if can_use_model_turn(records, access):
        yield from records
        return
    # 一并丢弃调用参数与工具结果，避免 repair_tool_pairs 恢复未授权的调用。
    yield from (row for row in records if row.get("role") in ("system", "hidden-system"))
    yield {"role": "assistant", "content": "请重新查询告警分析以确认关联范围。"}


def find_latest_user_record(records):
    for record in reversed(records or ()):
        if not isinstance(record, dict):
            continue
        role = str(record.get("role") or "").removeprefix("hidden-")
        if role in ("user", "user-image", "hidden"):
            return record
    return None


def convert_session_context(records, *, session_code="", username="", bk_biz_id=None):
    system_parts, turns, binary_flags = [], [], []
    access = HistoryPublicationAccess(session_code, username, bk_biz_id)
    for record in _model_history(records or [], access):
        role = str(record.get("role") or "").removeprefix("hidden-")
        role = {"ai": "assistant", "pause": "assistant", "hidden": "user", "user-image": "user"}.get(role, role)
        raw_content = record.get("content")
        if isinstance(raw_content, list):
            from ai_agent.services.whale_capabilities import extract_plain_text

            content = extract_plain_text(raw_content)
            has_binary = any(isinstance(b, dict) and b.get("type") != "text" for b in raw_content)
        else:
            content = raw_content or ""
            has_binary = False
        if role == "system":
            if content:
                system_parts.append(content)
        elif role in ("user", "assistant"):
            if role == "assistant" and is_unreferenced_diagnosis(record):
                content = "请重新查询告警分析以确认关联范围。"
            turn = {"role": role, "content": content}
            if role == "assistant" and (calls := normalize_tool_calls(record)):
                turn["tool_calls"] = calls
            if content or has_binary or turn.get("tool_calls"):
                turns.append(turn)
                binary_flags.append(bool(role == "user" and has_binary))
        elif role == "tool" and (call_id := protocol_field(record, "tool_call_id")):
            turns.append({"role": "tool", "tool_call_id": str(call_id), "content": content})
            binary_flags.append(False)
    for index in range(len(turns) - 1, -1, -1):
        if turns[index]["role"] == "user":
            prior_turns = []
            for idx, item in enumerate(turns[:index]):
                if item["role"] == "user" and not item.get("content") and binary_flags[idx]:
                    prior_turns.append({**item, "content": "[用户在本轮上传了图片或附件]"})
                else:
                    prior_turns.append(item)
            return "\n".join(system_parts) or None, repair_tool_pairs(prior_turns), turns[index]["content"]
    raise ValueError("会话中没有用户消息")

"""追问从助手答复写入到下一轮点击的历史协议。"""

from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ai_agent.services import agui_api, alert_followup, observability_tools, prompt_suggestions
from ai_agent.services.agui_history import has_tool_calls
from ai_agent.services.direct_diagnosis import REPORT_REPLY, report_options
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY


def _stored(row, encode):
    row = deepcopy(row)
    if encode:
        prop = row["property"]
        builtin = prop["builtin_property"]
        builtin["tool_calls"] = json.dumps(builtin["tool_calls"])
        for key in ("alert_queries", GENERATIVE_UI_EXTRA_KEY):
            prop["extra"][key] = json.dumps(prop["extra"][key])
    return row


@pytest.mark.parametrize("encoded_post", [False, True])
@pytest.mark.parametrize("encoded_get", [False, True])
@pytest.mark.parametrize("dynamic", [False, True])
def test_history_round_trip_keeps_only_unasked_directions_for_bound_alert(
    monkeypatch, settings, encoded_post, encoded_get, dynamic
):
    scope = SimpleNamespace(tenant_id="sample", username="reader", session_code="session", bk_biz_id=7)
    monkeypatch.setattr(observability_tools, "capture_user_context", lambda: scope)
    question = "错误是否集中在同一个实例？" if dynamic else "分析告警 0042"
    rows = [
        {"role": "user", "content": "查看告警 42 的时间线"},
        {"role": "user", "content": "看看指标趋势"},
        {"role": "assistant", "content": "告警 0042 的指标趋势", "status": "complete"},
        {"role": "user", "content": question, "property": {"turn_id": "current"}},
    ]

    def write(*, json, headers):
        row = {**json, "id": "record"}
        stored = _stored(row, encoded_get)
        stored["tool_calls"] = stored["property"]["builtin_property"]["tool_calls"]
        rows.append(stored)
        return {"result": True, "data": _stored(row, encoded_post)}

    interface = Mock()
    interface.iter_chat_session_contents.return_value = rows
    interface.api_client.api.create_chat_session_content = write
    history, run = agui_api.prepare_history(interface, "session", "reader", bk_biz_id=7)
    if dynamic:
        history.suggested_alert_id = "0042"
    else:
        history.direct_alert_id = "0042"
    history.alert_queries = ["timeline", "trend"]
    from ai_agent.tests.test_generative_ui import bound_trace_refs

    history.set_publications(bound_trace_refs(monkeypatch, settings, "reader", "sample", "0042"))
    history.record({"type": "TEXT_MESSAGE_START", "messageId": "reply"})
    history.record({"type": "TEXT_MESSAGE_CONTENT", "delta": "有异常调用。"})
    history.finish()
    run.close()
    assert not history.failed
    alert_followup.remember_alert(history, scope, rows[-1]["content"])

    follow = "异常从什么时候开始？"
    model = Mock(return_value=json.dumps([{"intent": "timeline", "question": follow}]))
    monkeypatch.setattr(prompt_suggestions, "_call_model", model)
    assert prompt_suggestions.suggest_for_session(
        interface, session_code="session", username="reader", agent_code="agent", bk_biz_id=7
    ) == [follow]
    payload = model.call_args.args[2]
    assert set(payload["capabilities"]) == {"timeline"}
    assert payload["panels"] == ["alert_trace"]
    rows.append({"role": "user", "content": follow, "property": {"turn_id": "next"}})
    next_history, run = agui_api.prepare_history(interface, "session", "reader", bk_biz_id=7)
    run.close()
    assert alert_followup.resolve_suggested_alert(next_history, scope) == "0042"


def test_invalid_or_empty_queries_never_enable_legacy_fallback():
    extra = {GENERATIVE_UI_EXTRA_KEY: '[{"card_type":"alert_trace"}]'}
    record = {"property": {"extra": extra}}
    exchange = {"question": "分析告警 42", "answer": REPORT_REPLY}
    assert "trace_samples" in report_options(exchange, record)
    for value in (None, "null", "[]", "{}", "[", '"[]"', '["unknown"]', '["logs", false]', ["logs", {}]):
        extra["alert_queries"] = value
        assert report_options(exchange, record) == {}
        assert report_options({**exchange, "question": "异常何时开始？"}, record) == {}


def test_malformed_tool_calls_are_not_an_empty_list():
    for value in ('[{"id":"call"}]', "null", "{}", '"[]"', "[", False):
        assert has_tool_calls({"tool_calls": value})

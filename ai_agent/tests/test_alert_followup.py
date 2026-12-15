"""告警短问只复用确认过的目标，每轮重新取数和鉴权。"""

import json
from unittest.mock import Mock

import pytest

from ai_agent.services import agui_api, alert_followup, hermes_executor, prompt_suggestions
from ai_agent.services import observability_tools as obs
from ai_agent.services.alert_questions import short_question_template
from ai_agent.services.generative_ui import TurnPublicationCollector
from ai_agent.tests.test_generative_ui import _fake_api, _install_fake_hermes
from ai_agent.tests.test_inline_observability_tools import _FakeRegistry, _fake_request, _sample_readonly_tool


def _user(turn, text, **extra):
    return {"role": "user", "content": text, "property": {"turn_id": turn, "extra": extra}}


def test_short_questions_recheck_permissions_and_keep_raw_input(settings, monkeypatch):
    _install_fake_hermes(monkeypatch)
    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    settings.BK_IAM_SYSTEM_ID = "sample"
    monkeypatch.setattr(hermes_executor, "require_runtime", lambda: None)
    monkeypatch.setattr(hermes_executor.HermesChatExecutor, "prepare", lambda self: pytest.fail("unexpected model"))
    monkeypatch.setattr(prompt_suggestions, "_call_model", lambda *args: pytest.fail("unexpected model"))
    user = obs.capture_user_context(request=_fake_request())
    monkeypatch.setattr(obs, "capture_user_context", lambda **kwargs: user)
    tool = _sample_readonly_tool("get_alert_info", with_time_range=False, extra_props={"id": {"type": "string"}})
    monkeypatch.setattr(obs, "get_tool_registry", lambda: _FakeRegistry([tool]))
    monkeypatch.setattr(obs, "_action_display_name", lambda action: action)
    permission = Mock(return_value={"state": "granted", "authorization_source": "native", "matched_action_id": "read"})
    monkeypatch.setattr(obs, "session_permission_state", permission)
    alert = {"id": "42", "bk_biz_id": 7, "status": "ABNORMAL", "begin_time": 1700000000}
    dispatch = Mock(return_value=alert)
    monkeypatch.setattr(obs, "dispatch_tool", dispatch)
    rows = []
    interface = Mock()
    interface.iter_chat_session_contents.return_value = rows
    interface.api_client.api = _fake_api(rows)

    def ask(text):
        rows.append(_user(str(len(rows)), text, context=[{"__key": "alert_id", "__value": "42"}]))
        history, run = agui_api.prepare_history(interface, "sample", "alice", bk_biz_id=7)
        response = hermes_executor.create_chat_completion(
            interface,
            session_code="sample",
            execute_kwargs={"stream": True},
            agent_code="agent",
            username="alice",
            temperature=0,
            switch_agent_by_scene=False,
            agui_history=history,
            agui_run=run,
            bk_biz_id=7,
        )
        frames = [json.loads(line[6:]) for line in response.streaming_content if line.startswith(b"data: ")]
        assert frames[-1]["type"] == "RUN_FINISHED"
        assert history.user_input == text
        if frames[-2]["type"] == "CUSTOM":
            assert frames[-2]["value"]["questions"] == prompt_suggestions.suggest_for_session(
                interface, session_code="sample", username="alice", agent_code="agent"
            )
        return rows[-1]["content"]

    assert "未恢复" in ask("查看告警 42 的时间线")
    alert.update(status="RECOVERED", end_time=1700000120)
    assert "从告警开始到恢复用时 2m" in ask("什么时候恢复的？")
    rows[-1].update(rows[-1]["property"].pop("builtin_property"))
    permission.return_value["state"] = "missing"
    assert "无权" in ask("这条告警持续了多久？")
    assert permission.call_count == 3 and dispatch.call_count == 2
    assert all(call.args[1]["id"] == "42" for call in dispatch.call_args_list)


def test_only_adjacent_confirmed_turn_in_scope_can_supply_target(monkeypatch):
    scope = dict(session_code="sample", username="alice", tenant_id="demo", bk_biz_id=7)
    collector = TurnPublicationCollector(**scope)
    interface = Mock()
    original = _user("first", "分析告警 42")
    reply = {
        "role": "assistant",
        "content": "完成",
        "status": "complete",
        "property": {"turn_id": "first"},
        "message_id": "reply",
    }
    follow = _user("second", "看看日志")
    interface.iter_chat_session_contents.return_value = [original]
    history, run = agui_api.prepare_history(interface, "sample", "alice")
    run.close()
    history.direct_alert_id, history.last_assistant_message_id = "42", "reply"
    cache = Mock()
    monkeypatch.setattr(alert_followup, "cache", cache)
    alert_followup.remember_alert(history, collector, reply["content"])
    key, value = cache.set.call_args.args
    assert value == "42" and original["content"] not in key and cache.set.call_args.kwargs["timeout"] == 900
    cache.get.side_effect = {key: value}.get

    def resolve(*rows, **changes):
        interface.iter_chat_session_contents.return_value = rows
        current, run = agui_api.prepare_history(interface, "sample", "alice")
        run.close()
        return alert_followup.resolve_short_question(current, TurnPublicationCollector(**{**scope, **changes}))

    assert resolve(original, reply, follow) == "告警 42 期间有哪些异常日志？"
    for change in (dict(username="bob"), dict(tenant_id="other"), dict(bk_biz_id=8), dict(session_code="other")):
        assert resolve(original, reply, follow, **change) is None
    for bad in (
        dict(status="error"),
        dict(content="其他"),
        dict(message_id="other"),
        dict(property={"turn_id": "other"}),
    ):
        assert resolve(original, {**reply, **bad}, follow) is None
    assert resolve(original, reply, _user("other", "你好"), follow) is None
    assert resolve(original, reply, follow, reply) is None
    assert resolve(_user("first", "分析告警 43"), reply, follow) is None
    for extra in (
        {"cite": "引用"},
        {"command": "other"},
        {"context": [{"__key": "alert_id", "__value": "43"}]},
        {"context": [{"__key": "bk_biz_id", "__value": "8"}]},
        {"context": [{"__key": "other"}]},
    ):
        assert resolve(original, reply, _user("second", "看看日志", **extra)) is None
    cache.get.side_effect = None
    cache.get.return_value = None
    assert resolve(original, reply, follow) is None
    cache.get.side_effect = TimeoutError
    assert resolve(original, reply, follow) is None


def test_only_full_short_phrases_are_eligible():
    for question in (
        "不要看看日志",
        "看看日志并总结",
        "看看昨天的日志",
        "看看日志\n查看时间线",
        "告警 43 恢复了吗",
        "上一条恢复了吗",
    ):
        assert short_question_template(question) is None
    assert short_question_template("请问这条告警恢复了吗？").format("42") == "查看告警 42 的时间线"
    assert (
        short_question_template("错误日志能和 Trace 对上吗？").format("42") == "告警 42 的错误日志能和 Trace 对上吗？"
    )

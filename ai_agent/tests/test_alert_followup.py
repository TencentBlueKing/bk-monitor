"""告警短问只复用确认过的目标，每轮重新取数和鉴权。"""

import asyncio
import json
from types import SimpleNamespace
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
            # 旧流式事件不变，追问接口缺少业务时不能复用会话里的告警。
            assert not prompt_suggestions.suggest_for_session(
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
    stored = {key: value}
    cache.get.side_effect = stored.get

    def resolve(*rows, **changes):
        interface.iter_chat_session_contents.return_value = rows
        current, run = agui_api.prepare_history(interface, "sample", "alice")
        run.close()
        return alert_followup.resolve_suggested_alert(current, TurnPublicationCollector(**{**scope, **changes}))

    assert resolve(original, reply, follow) == "42"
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
    text = "哪些异常出现在恢复之前？"
    suggested = _user("second", text)
    assert resolve(original, reply, suggested) is None
    assert alert_followup.remember_suggestions(key, [text, "看看日志"])
    hash_key, hashes = cache.set.call_args.args
    assert hash_key != key and text not in str(hashes) and cache.set.call_args.kwargs["timeout"] <= 600
    stored[hash_key] = hashes
    cache.get.reset_mock()
    assert resolve(original, reply, follow) == "42"
    cache.get.assert_called_once_with(key)
    assert resolve(original, reply, suggested) == "42"
    for change in (dict(username="bob"), dict(tenant_id="other"), dict(bk_biz_id=8), dict(session_code="other")):
        assert resolve(original, reply, suggested, **change) is None
    for other in (
        _user("first", text),
        _user("second", text + "再对比其他告警"),
        _user("second", text, context=[{"__key": "alert_id", "__value": "43"}]),
        _user("second", text, command="other"),
    ):
        assert resolve(original, reply, other) is None
    assert resolve(original, {**reply, "content": "其他"}, suggested) is None
    del stored[key]
    assert resolve(original, reply, suggested) is None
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


@pytest.mark.parametrize("question", ["哪些调用在恢复前出现了错误？", "看看日志"])
def test_suggested_alert_preserves_model_question_and_limits_tools_to_verified_target(settings, monkeypatch, question):
    from aidev_agent.services import agent
    from kernel_api.unified_mcp import permissions, registry

    from ai_agent.core.custom_config_manager import CustomConfigManager
    from ai_agent.services import tool_presentation

    _install_fake_hermes(monkeypatch)
    import hermes_core

    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    settings.AI_AGENT_INLINE_OBSERVABILITY_TOOLS_ENABLED = True
    settings.BK_IAM_SYSTEM_ID = "sample"
    user = obs.capture_user_context(request=_fake_request())
    monkeypatch.setattr(obs, "capture_user_context", lambda **kwargs: user)
    original = _user("start", "分析告警 42")
    answer = {
        "role": "assistant",
        "content": "合成摘要" * 400,
        "status": "complete",
        "property": {"turn_id": "start", "builtin_property": {"message_id": "message"}},
    }
    rows = [original, answer, _user("next", question)]
    interface = Mock()
    interface.iter_chat_session_contents.return_value = rows
    interface.api_client.api = _fake_api(rows)
    scope = TurnPublicationCollector(session_code="dynamic", username="alice", tenant_id=user.tenant_id, bk_biz_id=7)
    previous = SimpleNamespace(
        direct_alert_id="42",
        last_assistant_message_id="message",
        turn_id="start",
        alert_context=None,
        user_input=original["content"],
    )
    alert_followup.remember_alert(previous, scope, answer["content"])
    key, alert_id = alert_followup.confirmed_alert(original, answer, scope)
    assert alert_id == "42" and alert_followup.remember_suggestions(key, [question])

    factory = Mock()
    factory.return_value._build_from_session.return_value = {
        "session_context_data": rows,
        "agent_code": "agent",
        "switch_agent": False,
    }
    monkeypatch.setattr(agent, "AgentInstanceFactory", factory)
    monkeypatch.setattr(hermes_executor, "require_runtime", lambda: None)
    monkeypatch.setattr(CustomConfigManager, "for_request", Mock())
    model = Mock()
    model.return_value.stream.return_value = [SimpleNamespace(type="done", result=SimpleNamespace(text="已回答"))]
    monkeypatch.setattr(hermes_core, "HermesAgent", model, raising=False)
    config = Mock()
    monkeypatch.setattr(hermes_executor, "build_model_config", config)
    monkeypatch.setattr(hermes_executor, "build_telemetry", Mock())
    info = _sample_readonly_tool("get_alert_info", with_time_range=False, extra_props={"id": {"type": "string"}})
    relations = _sample_readonly_tool(
        "get_alert_log_relations", with_time_range=False, extra_props={"alert_id": {"type": "string"}}
    )
    catalog = _FakeRegistry([info, relations])
    monkeypatch.setattr(obs, "get_tool_registry", lambda: catalog)
    monkeypatch.setattr(registry, "get_tool_registry", lambda: catalog)
    monkeypatch.setattr(obs, "_action_display_name", lambda action: action)
    auth = Mock(return_value={"state": "granted", "authorization_source": "native", "matched_action_id": "read"})
    monkeypatch.setattr(obs, "session_permission_state", auth)
    dispatch = Mock(return_value={"id": "42", "bk_biz_id": 7, "status": "ABNORMAL", "begin_time": 1700000000})
    monkeypatch.setattr(obs, "dispatch_tool", dispatch)
    monkeypatch.setattr(permissions, "session_permission_state", Mock(return_value={"authorized": True}))
    history, run = agui_api.prepare_history(interface, "dynamic", "alice", bk_biz_id=7)
    response = hermes_executor.create_chat_completion(
        interface,
        session_code="dynamic",
        execute_kwargs={"stream": True},
        agent_code="agent",
        username="alice",
        temperature=0,
        switch_agent_by_scene=False,
        agui_history=history,
        agui_run=run,
        bk_biz_id=7,
    )
    assert b"RUN_FINISHED" in b"".join(response.streaming_content)
    assert model.return_value.stream.call_args.args[0] == question
    prompt = config.call_args.kwargs["ephemeral_system_prompt"]
    assert "alert_id=42" in prompt and "本轮来自已授权的卡片选区" not in prompt

    if question == "看看日志":
        # 非 APM 告警不能直查日志，交给模型时仍须使用相同目标和用户原话。
        assert dispatch.call_count == 1 and dispatch.call_args.args[1]["id"] == "42"
        dispatch.reset_mock()
        auth.reset_mock()
    else:
        dispatch.assert_not_called()
    tools = {t.name: t.handler for t in model.call_args.kwargs["tools"]}
    for name, field in (("get_alert_info", "id"), ("get_alert_log_relations", "alert_id")):
        result = tools["execute_tool"](tool_name=name, tool_args={field: "43"})
        assert result["error"] == "alert_target_mismatch"
    dispatch.assert_not_called()
    detail = tools["execute_tool"](tool_name="get_alert_info", tool_args={})
    auth.assert_called_once()
    assert dispatch.call_args.args[1]["id"] == "42"

    conclude = tools["publish_alert_conclusion_card"]
    assert json.loads(asyncio.run(conclude(assessment="说明", alert_id="43")))["error"] == "alert_target_mismatch"
    publish_card = Mock(return_value={"title": "结论", "publication_id": "item", "component": "alert.conclusion"})
    monkeypatch.setattr(TurnPublicationCollector, "publish", publish_card)
    receipt = json.loads(asyncio.run(conclude(assessment="说明")))
    assert receipt["evidence_refs"] == [detail["result_ref"]]
    assert publish_card.call_args.kwargs["source_alert_id"] == "42"

    # 新一次鉴权失败后，之前的成功引用不能代替本次失败。
    auth.return_value["state"] = "missing"
    denied = tools["execute_tool"](tool_name="get_alert_info", tool_args={})
    assert denied["error"] == "permission_denied" and "result_ref" not in denied
    result = json.loads(asyncio.run(conclude(assessment="说明", evidence_refs=receipt["evidence_refs"])))
    assert result["error"] == "unverified_alert"
    publish_card.assert_called_once()

    loader = Mock(return_value={"status": "not_found"})
    monkeypatch.setattr(tool_presentation, "load_and_project_alert_diagnosis", loader)
    publish = tools["publish_alert_diagnosis"]
    assert json.loads(asyncio.run(publish(alert_id="43")))["error"] == "alert_target_mismatch"
    loader.assert_not_called()
    assert json.loads(asyncio.run(publish()))["error"] == "not_found"
    assert loader.call_args.kwargs["alert_id"] == "42"


@pytest.mark.parametrize("case", ["ok", "denied", "different", "incomplete", "no_read"])
def test_dynamic_second_turn_requires_fresh_verified_evidence(monkeypatch, case):
    from ai_agent.services.agui import stream_events

    scope = TurnPublicationCollector(session_code="session", username="alice", tenant_id="tenant", bk_biz_id=7)
    rows = [_user("next", "错误是否集中在同一个实例？")]
    interface = Mock()
    interface.iter_chat_session_contents.return_value = rows
    interface.api_client.api = _fake_api(rows)
    history, run = agui_api.prepare_history(interface, "session", "alice", bk_biz_id=7)
    history.suggested_alert_id = "42"
    if case != "no_read":
        scope.evidence_store.record(
            "get_alert_info",
            {
                "id": "43" if case == "different" else "42",
                "bk_biz_id": 7,
                "begin_time": 1700000000,
                "status": "ABNORMAL",
                "is_partial": case == "incomplete",
            },
        )

    def frame(event, **kwargs):
        return "data: " + json.dumps({"event": event, **kwargs})

    chunks = []
    if case == "denied":
        tool = {"id": "call", "name": "read", "arguments": "{}", "is_error": True, "result": "{}", "duration": 1}
        chunks = [frame("think", tool_call={**tool, "phase": phase}) for phase in ("start", "end")]
    chunks.extend([frame("text", content="本轮摘要"), frame("done", content="本轮摘要")])
    events = stream_events("session", iter(chunks), history, run, pytest.fail, generative_ui_collector=scope)
    assert "RUN_FINISHED" in list(events)[-1]
    assert rows[-1]["property"]["extra"]["alert_queries"] == (["timeline"] if case == "ok" else [])
    monkeypatch.setattr(obs, "capture_user_context", lambda: scope)
    model = Mock(return_value='[{"intent":"timeline","question":"异常是从什么时候开始的？"}]')
    monkeypatch.setattr(prompt_suggestions, "_call_model", model)
    result = prompt_suggestions.suggest_for_session(
        interface, session_code="session", username="alice", agent_code="agent", bk_biz_id=7
    )
    if case == "ok":
        assert result == ["异常是从什么时候开始的？"]
        rows.append(_user("third", result[0]))
        history, run = agui_api.prepare_history(interface, "session", "alice", bk_biz_id=7)
        run.close()
        assert alert_followup.resolve_suggested_alert(history, scope) == "42"
    else:
        assert result == []
        model.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        "no_read",
        "wrong_alert",
        "wrong_biz",
        "wrong_turn",
        "partial",
        "truncated",
        "missing_time",
        "bad_status",
        "error",
    ],
)
def test_dynamic_conclusion_needs_complete_matching_detail(monkeypatch, case):
    from ai_agent.services.tool_presentation import build_generative_ui_tools

    _install_fake_hermes(monkeypatch)
    collector = TurnPublicationCollector(session_code="sample", username="alice", bk_biz_id=7, turn_id="current")
    store = collector.evidence_store
    unrelated = store.record("search_logs", {"list": []})
    detail = {"id": "42", "bk_biz_id": 7, "status": "ABNORMAL", "begin_time": 1700000000}
    changes = {
        "wrong_alert": {"id": "43"},
        "wrong_biz": {"bk_biz_id": 8},
        "partial": {"is_partial": True},
        "truncated": {"truncated": True},
        "missing_time": {"begin_time": None},
        "bad_status": {"status": "unknown"},
    }
    if case == "wrong_turn":
        store.turn_id = "previous"
    if case != "no_read":
        store.record(
            "get_alert_info", {**detail, **changes.get(case, {})}, arguments={"id": "42"}, is_error=case == "error"
        )
    tools = {tool.name: tool.handler for tool in build_generative_ui_tools(collector, suggested_alert_id="42")}
    for refs in ([], [unrelated]):
        result = json.loads(
            asyncio.run(tools["publish_alert_conclusion_card"](assessment="待核实", evidence_refs=refs))
        )
        assert result["error"] == "unverified_alert"
    assert not collector.has_publications()


def test_dynamic_conclusion_binds_latest_detail_and_rejects_generic_publication(monkeypatch):
    from ai_agent.services.component_tools import build_component_tools
    from ai_agent.services.generative_ui import CONTRACT_VERSION
    from ai_agent.services.tool_presentation import build_generative_ui_tools

    _install_fake_hermes(monkeypatch)
    collector = TurnPublicationCollector(session_code="sample", username="alice", bk_biz_id=7, turn_id="current")
    monkeypatch.setattr(obs, "capture_user_context", lambda: collector)
    tools = {tool.name: tool.handler for tool in build_component_tools(collector, suggested_alert_id="42")}
    generic = tools["publish_component"](component="alert.conclusion", version=CONTRACT_VERSION, props={})
    assert json.loads(asyncio.run(generic))["error"] == "alert_conclusion_requires_evidence"

    store = collector.evidence_store
    detail = {"id": "42", "bk_biz_id": 7, "status": "ABNORMAL", "begin_time": 1700000000}
    stale = store.record("get_alert_info", {**detail, "id": "43"})
    current = store.record("get_alert_info", detail)
    logs = store.record("search_logs", {"list": []})
    tools = {tool.name: tool.handler for tool in build_generative_ui_tools(collector, suggested_alert_id="42")}

    def conclude(refs):
        call = tools["publish_alert_conclusion_card"](assessment="异常原因待确认", evidence_refs=refs)
        return json.loads(asyncio.run(call))

    assert conclude([stale])["error"] == "validation_error"
    assert not collector.has_publications()
    assert conclude([logs])["evidence_refs"] == [logs, current]
    assert conclude([current])["evidence_refs"] == [current]
    assert len(collector.refs) == 1


@pytest.mark.parametrize("failure", [{"status": "partial_result"}, {"host_truncation": {"returned_rows": 1}}])
def test_incomplete_host_result_invalidates_previously_verified_detail(monkeypatch, failure):
    _install_fake_hermes(monkeypatch)
    collector = TurnPublicationCollector(session_code="sample", username="alice", bk_biz_id=7, turn_id="current")
    detail = {"id": "42", "bk_biz_id": 7, "status": "ABNORMAL", "begin_time": 1700000000}
    collector.evidence_store.record("get_alert_info", detail)
    assert alert_followup.verified_alert_detail(collector, "42")
    result = {"status": "success", "data": detail, **failure}
    monkeypatch.setattr(obs.InlineObservabilitySession, "call", Mock(return_value=result))
    tools = obs.build_inline_observability_tools(
        bk_biz_id=7, evidence_store=collector.evidence_store, request=_fake_request()
    )
    execute = next(t.handler for t in tools if t.name == "execute_tool")
    assert "result_ref" not in execute(tool_name="get_alert_info", tool_args={"id": "42"})
    assert alert_followup.verified_alert_detail(collector, "42") is None


@pytest.mark.parametrize(("keyword", "matches"), [("absent", 0), ("east", 1), ("zone", 2)])
def test_alert_detail_keyword_filter_requires_all_rows_for_conclusion_and_suggestions(
    monkeypatch, settings, keyword, matches
):
    from ai_agent.services.alert_recommendations import verified_queries
    from ai_agent.services.tool_presentation import build_generative_ui_tools

    _install_fake_hermes(monkeypatch)
    settings.BK_IAM_SYSTEM_ID = "sample"
    collector = TurnPublicationCollector(session_code="sample", username="alice", bk_biz_id=7, turn_id="current")
    info = _sample_readonly_tool("get_alert_info", with_time_range=False, extra_props={"id": {"type": "string"}})
    monkeypatch.setattr(obs, "get_tool_registry", lambda: _FakeRegistry([info]))
    monkeypatch.setattr(
        obs,
        "session_permission_state",
        Mock(return_value={"state": "granted", "authorization_source": "native", "matched_action_id": "read"}),
    )
    detail = {
        "id": "42",
        "bk_biz_id": 7,
        "status": "ABNORMAL",
        "begin_time": 1700000000,
        "dimensions": [{"key": "zone", "value": "east"}, {"key": "zone", "value": "west"}],
    }
    monkeypatch.setattr(obs, "dispatch_tool", Mock(return_value=detail))
    tools = obs.build_inline_observability_tools(
        bk_biz_id=7,
        evidence_store=collector.evidence_store,
        request=_fake_request(),
        followup_context={"dynamic_alert": True, "alert_id": "42"},
    )
    execute = next(t.handler for t in tools if t.name == "execute_tool")
    cards = build_generative_ui_tools(collector, suggested_alert_id="42")
    conclude = next(t.handler for t in cards if t.name == "publish_alert_conclusion_card")

    # 同一轮先取到完整详情，再通过宿主过滤维度，不能让旧的成功结果掩盖本次删减。
    initial = execute(tool_name="get_alert_info", tool_args={})
    assert verified_queries(collector, "42") == ["timeline"]
    result = execute(tool_name="get_alert_info", tool_args={}, row_keyword=keyword)
    assert result["host_filter"] == {"row_keyword": keyword, "matched_rows": matches, "upstream_rows": 2}
    assert len(result["data"]["dimensions"]) == matches
    receipt = json.loads(asyncio.run(conclude(assessment="异常原因待确认")))
    if matches == 2:
        assert receipt["evidence_refs"] == [result["result_ref"]]
        assert result["result_ref"] != initial["result_ref"]
        assert verified_queries(collector, "42") == ["timeline"]
    else:
        assert receipt["error"] == "unverified_alert"
        assert not collector.has_publications()
        assert "result_ref" not in result
        assert verified_queries(collector, "42") == []

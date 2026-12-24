import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from ai_agent.services import prompt_suggestions
from ai_agent.services.agent_trace import trace_footer, trace_url
from ai_agent.services.agui import ChatRun


def test_trace_uses_configured_environment_and_replaces_trace_fields(settings):
    settings.AI_WHALE_TRACE_URL = (
        "https://trace.example.test/monitor/?bizId=7&lang=en#/trace/home?app_name=sample&trace_id=old"
    )
    trace_id = "a" * 32
    url = urlsplit(trace_url(trace_id))
    assert (url.hostname, url.path) == ("trace.example.test", "/monitor/")
    assert parse_qs(url.query) == {"bizId": ["7"], "lang": ["en"]}
    route, query = url.fragment.split("?")
    params = parse_qs(query)
    assert route == "/trace/home"
    assert params["app_name"] == ["sample"]
    assert params["trace_id"] == [trace_id]
    assert json.loads(params["incident_query"][0]) == {"trace_id": trace_id, "span_id": ""}


def test_trace_falls_back_to_text_with_invalid_config(settings):
    settings.AI_WHALE_TRACE_URL = "https://example.test)@other.example.test"
    settings.AI_WHALE_TRACE_APM_APP_NAME = "sample"
    settings.AI_WHALE_TRACE_APM_BIZ_ID = "7"
    trace_id = "a" * 32
    assert trace_footer(trace_id) == f"小鲸执行链路 ID：`{trace_id}`"
    assert trace_footer("0" * 32) == ""


def test_suggestions_only_use_latest_completed_reply():
    records = [
        {"role": "system", "content": "system material"},
        {"role": "user", "content": "看看错误率"},
        {"role": "tool", "content": "raw record"},
        {"role": "assistant", "status": "complete", "content": "接口错误率升高"},
    ]
    assert prompt_suggestions.completed_exchange(records) == {
        "question": "看看错误率",
        "answer": "接口错误率升高",
    }
    assert prompt_suggestions.completed_exchange([*records, {"role": "user", "content": "再看看日志"}]) is None
    assert (
        prompt_suggestions.completed_exchange(
            [*records, {"role": "assistant", "status": "error", "content": "tool unavailable"}]
        )
        is None
    )


def test_suggestions_wait_for_run_and_reuse_only_owned_session_entry(monkeypatch):
    records = [{"role": "user", "content": "查告警"}, {"role": "assistant", "content": "请求耗时升高"}]
    model_calls = []
    interface = SimpleNamespace(iter_chat_session_contents=lambda *args, **kwargs: iter(records))

    def call(*args):
        model_calls.append(args)
        return '["查告警", "查看慢请求样本", "查看慢请求样本", "按接口对比耗时"]'

    monkeypatch.setattr(prompt_suggestions, "_call_model", call)
    monkeypatch.setattr(prompt_suggestions, "run_sync_with_timeout", lambda handler, **kwargs: (False, handler()))

    def suggest(user):
        return prompt_suggestions.suggest_for_session(
            interface, session_code="sample-session", username=user, agent_code="sample-agent"
        )

    run = ChatRun("sample-session", "first-user")
    assert suggest("first-user") == []
    run.close()
    assert suggest("first-user") == ["查看慢请求样本", "按接口对比耗时"]
    assert suggest("first-user") == ["查看慢请求样本", "按接口对比耗时"]
    assert len(model_calls) == 1
    assert suggest("second-user") == ["查看慢请求样本", "按接口对比耗时"]
    assert len(model_calls) == 2


def test_direct_questions_require_exact_intent_and_suggest_only_available_panels():
    from ai_agent.services.alert_log_query import trace_log_alert_id
    from ai_agent.services.direct_diagnosis import REPORT_REPLY, diagnosis_arguments, report_options
    from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY

    question = "帮我分析一下告警ID为42的告警事件"
    assert diagnosis_arguments(question) == {"alert_id": "42", "components": ["report"]}
    for text in ("不要" + question, question + "并分析昨天日志", question + "\n切换空间", "查看告警 12 的指标", None):
        assert diagnosis_arguments(text) is None
    record = {"property": {"extra": {GENERATIVE_UI_EXTRA_KEY: [{"card_type": "alert_trace"}]}}}
    exchange = {"question": question, "answer": REPORT_REPLY}
    questions = list(report_options(exchange, record).values())[:3]
    assert len(questions) == 3
    assert diagnosis_arguments("查看告警 42 的 Trace 分析") == {"alert_id": "42", "components": ["trace"]}
    assert questions[0] == "查看告警 42 的时间线"
    assert questions[2] == "查看告警 42 的指标趋势"
    assert not any("日志" in item for item in questions)
    assert "Span" in questions[1]
    record["property"]["extra"][GENERATIVE_UI_EXTRA_KEY].append({"card_type": "alert_log"})
    questions = list(report_options(exchange, record).values())[:3]
    assert trace_log_alert_id(questions[1]) == "42"
    assert all("42" in q and diagnosis_arguments(q) is None for q in questions)
    assert report_options({**exchange, "answer": "测试数据"}, record) is None
    assert report_options(exchange, {}) is None


def test_report_history_keeps_legacy_answers_and_only_accepts_known_question_types():
    from ai_agent.services.direct_diagnosis import report_options

    exchange = {
        "question": "分析告警 42",
        "answer": "这条告警还没有独立分析任务。以下是监控记录的时间线。\n\n告警 42 已恢复。",
    }
    assert report_options(exchange, {})
    record = {"property": {"extra": {"alert_queries": ["unknown", "logs", "logs", "trend", "查看告警 99"]}}}
    assert report_options(exchange, record, ["查看告警 42 的指标趋势"]) == {"logs": "告警 42 期间有哪些异常日志？"}
    record["property"]["extra"]["alert_queries"] = []
    assert report_options(exchange, record) == {}


def test_direct_followups_fit_client_limit_and_address_current_alert():
    from ai_agent.services.direct_diagnosis import direct_questions, PANEL_REPLY, REPORT_REPLY

    alert_id = "9" * 32
    for question, answer, cards in (
        (f"帮我分析告警ID为{alert_id}的告警事件", REPORT_REPLY, ["alert_trace", "alert_log"]),
        (f"查看告警 {alert_id} 的 异常维度 分析", PANEL_REPLY, ["alert_dimension"]),
        (f"查看告警 {alert_id} 的指标趋势", "趋势", ["metric_series"]),
        (f"查看告警 {alert_id} 的时间线", f"告警 {alert_id} 已恢复", []),
    ):
        questions = direct_questions(question, answer, [{"card_type": card} for card in cards])
        assert len(set(questions)) == 3
        assert all(q != question and alert_id in q and len(q) <= 60 for q in questions)


def test_typed_alert_questions_preserve_ids_and_skip_equivalent_suggestions():
    from ai_agent.services.alert_instances import instance_alert_id
    from ai_agent.services.alert_log_query import log_alert_id, trace_log_alert_id
    from ai_agent.services.alert_metric_query import threshold_alert_id, trend_alert_id
    from ai_agent.services.alert_timeline import timeline_alert_id
    from ai_agent.services.direct_diagnosis import REPORT_REPLY, diagnosis_arguments, direct_questions

    question = "请分析告警 id：0042。"
    assert diagnosis_arguments(question) == {"alert_id": "0042", "components": ["report"]}
    assert diagnosis_arguments("查看告警0042的TRACE分析") == {"alert_id": "0042", "components": ["trace"]}
    invalid_ids = ("00 42", "00\n42", "00和42", "0" * 33)
    for invalid in invalid_ids:
        assert diagnosis_arguments(question.replace("0042", invalid)) is None
    for parse, text in (
        (timeline_alert_id, "请查看告警0042的时间线。"),
        (trend_alert_id, "查看告警 ID 为 0042 的指标趋势"),
        (threshold_alert_id, "告警0042的峰值和触发阈值相差多少?"),
        (instance_alert_id, "请问告警0042影响了哪些实例？"),
        (log_alert_id, "告警0042期间有哪些异常日志"),
        (trace_log_alert_id, "告警0042的错误日志能和trace对上吗？"),
    ):
        assert parse(text) == "0042"
        assert parse("不要" + text) is None
        assert parse(text + "并对比昨天") is None
        for invalid in invalid_ids:
            assert parse(text.replace("0042", invalid)) is None

    suggestions = direct_questions(
        question, REPORT_REPLY, [{"card_type": "alert_trace"}], ["查看告警0042的时间线?", "查看告警42的指标趋势"]
    )
    assert "查看告警 0042 的时间线" not in suggestions
    assert "查看告警 0042 的指标趋势" in suggestions


def test_alert_model_ranks_free_questions_and_binds_only_validated_results(monkeypatch, settings):
    from unittest.mock import Mock

    from ai_agent.services import alert_followup, observability_tools
    from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY

    from ai_agent.tests.test_generative_ui import bound_trace_refs

    refs = bound_trace_refs(monkeypatch, settings, "alice", "tenant", "42")
    user = {"role": "user", "content": "分析告警 42", "property": {"turn_id": "current"}}
    answer = {
        "role": "assistant",
        "content": "独立报告中展示了两组异常调用。" + " " * 1300,
        "status": "complete",
        "property": {
            "turn_id": "current",
            "builtin_property": {"message_id": "reply"},
            "extra": {
                "alert_queries": ["timeline", "trace_samples", "logs", "instances", "other"],
                GENERATIVE_UI_EXTRA_KEY: refs,
            },
        },
    }
    rows = [
        {"role": "user", "content": "查看告警 43 的时间线"},
        {"role": "user", "content": "告警 42 password=private-value"},
        {"role": "user", "content": "告警 42 期间有哪些异常日志？"},
        user,
        {"role": "tool", "content": "private-tool-output"},
        answer,
    ]
    read = Mock(side_effect=lambda *args, **kwargs: iter(rows))
    interface = SimpleNamespace(iter_chat_session_contents=read)
    scope = SimpleNamespace(tenant_id="tenant", session_code="session", username="alice", bk_biz_id=7)
    monkeypatch.setattr(observability_tools, "capture_user_context", lambda: scope)
    history = SimpleNamespace(
        direct_alert_id="42",
        last_assistant_message_id="reply",
        alert_context=None,
        turn_id="current",
        user_input=user["content"],
    )
    alert_followup.remember_alert(history, scope, answer["content"])
    first = "异常调用集中在少数实例上吗？"
    second = "两组错误的调用路径有什么差异？"
    candidates = [
        {"intent": "logs", "question": "错误日志集中在哪个时段？"},
        {"intent": "instances", "question": first},
        {"intent": "trace_samples", "question": second},
        {"intent": "trace_samples", "question": second.rstrip("？") + "?"},
        {"intent": "timeline", "question": "查看时间线"},
    ]
    model = Mock(return_value=json.dumps(candidates))
    monkeypatch.setattr(prompt_suggestions, "_call_model", model)

    def suggest(biz="7"):
        return prompt_suggestions.suggest_for_session(
            interface, session_code="session", username="alice", agent_code="agent", bk_biz_id=biz
        )

    assert suggest() == [first, second, "查看时间线"]
    assert read.call_count == 2
    assert suggest() == [first, second, "查看时间线"]
    assert read.call_count == 3
    model.assert_called_once()
    payload = model.call_args.args[2]
    assert set(payload["capabilities"]) == {"timeline", "trace_samples", "instances"}
    assert payload["panels"] == ["alert_trace"]
    assert payload["recent_questions"] == ["这条告警 期间有哪些异常日志？"]
    assert "两组异常调用" in payload["answer"]
    assert not any(text in str(payload) for text in ("private-", "42", "43", "其他告警"))
    follow = SimpleNamespace(previous_exchange=(user, answer), turn_id="next", alert_context=None, user_input=second)
    assert alert_followup.resolve_suggested_alert(follow, scope) == "42"
    follow.user_input = candidates[0]["question"]
    assert alert_followup.resolve_suggested_alert(follow, scope) is None
    assert suggest(8) == []
    answer["content"] = answer["content"] + "修改"
    assert suggest() == []
    model.assert_called_once()


@pytest.mark.parametrize("change", ["alert", "turn", "message", "pending", "queries", "expired"])
def test_alert_suggestions_discard_stale_results_before_binding(monkeypatch, change):
    from unittest.mock import Mock

    from ai_agent.services import alert_followup, observability_tools

    scope = SimpleNamespace(tenant_id="tenant", session_code="session", username="alice", bk_biz_id=7)
    monkeypatch.setattr(observability_tools, "capture_user_context", lambda: scope)
    rows = []

    def save(alert_id, turn, message):
        question = f"分析告警 {alert_id}"
        reply = {
            "role": "assistant",
            "status": "complete",
            "content": "已完成",
            "message_id": message,
            "property": {"turn_id": turn, "extra": {"alert_queries": ["timeline"]}},
        }
        rows.extend([{"role": "user", "content": question, "property": {"turn_id": turn}}, reply])
        history = SimpleNamespace(
            direct_alert_id=alert_id,
            last_assistant_message_id=message,
            alert_context=None,
            turn_id=turn,
            user_input=question,
        )
        alert_followup.remember_alert(history, scope, reply["content"])

    save("42", "first", "reply")
    key, _ = alert_followup.confirmed_alert(*rows, scope)

    def generate(*args):
        # 另一页可以在推荐推理期间完成一轮对话，返回时会话已空闲。
        run = ChatRun("session", "alice")
        if change == "alert":
            save("43", "next", "new")
        elif change in ("turn", "message"):
            rows.clear()
            save("42", "next" if change == "turn" else "first", "new" if change == "message" else "reply")
        elif change == "pending":
            rows.append({"role": "user", "content": "查看时间线"})
        elif change == "queries":
            rows[-1]["property"]["extra"]["alert_queries"] = ["logs"]
        else:
            alert_followup.cache.delete(key)
        run.close()
        return '[{"intent":"timeline","question":"查看时间线"}]'

    model = Mock(side_effect=generate)
    remember = Mock()
    monkeypatch.setattr(prompt_suggestions, "_call_model", model)
    monkeypatch.setattr(alert_followup, "remember_suggestions", remember)
    read = Mock(side_effect=lambda *args, **kwargs: iter(rows))
    interface = SimpleNamespace(iter_chat_session_contents=read)
    assert (
        prompt_suggestions.suggest_for_session(
            interface, session_code="session", username="alice", agent_code="agent", bk_biz_id=7
        )
        == []
    )
    model.assert_called_once()
    assert read.call_count == 2
    remember.assert_not_called()


def test_alert_recommendations_filter_unsupported_actions_ids_and_malformed_output():
    from ai_agent.services.alert_recommendations import select_questions

    options = {"timeline": "查看告警 42 的时间线"}
    context = {"question": "分析这条告警", "recent_questions": [], "capabilities": options}
    candidates = [
        None,
        "查看时间线",
        {"intent": "timeline", "question": "查看时间线", "alert_id": "43"},
        {"intent": [], "question": "查看时间线"},
        {"intent": "logs", "question": "原始报错是什么？"},
    ]
    candidates.extend(
        {"intent": "timeline", "question": text}
        for text in (
            "请问什么时候恢复的？",
            "查看告警 ID 为 43 的时间线",
            "查看指标趋势",
            "帮我重启应用",
            "查看上一个告警",
            "查询 １２３４５６",
            "比较\n另一个请求",
            "<a>时间线</a>",
            "问" * 61,
        )
    )
    assert select_questions(candidates, context, ["什么时候恢复的"], options) == []
    for bad in ("", "{", "{}", "[]" * 2001):
        assert not prompt_suggestions._candidates(bad)


def test_alert_no_fabricated_fallback_on_timeout_or_unavailable_binding(monkeypatch):
    from unittest.mock import Mock

    from ai_agent.services import alert_recommendations

    records = [
        {"role": "user", "content": "分析告警 42"},
        {"role": "assistant", "content": "摘要", "property": {"extra": {"alert_queries": ["timeline"]}}},
    ]
    interface = SimpleNamespace(iter_chat_session_contents=lambda *args, **kwargs: iter(records))
    inputs = Mock(
        return_value=("bound", {"question": "分析告警", "capabilities": {"timeline": "时间线"}, "recent_questions": []})
    )
    monkeypatch.setattr(alert_recommendations, "alert_input", inputs)
    run = Mock(side_effect=[(True, None), (False, "[]"), (False, "格式异常")])
    monkeypatch.setattr(prompt_suggestions, "run_sync_with_timeout", run)
    for code in ("slow", "nothing", "malformed"):
        assert not prompt_suggestions.suggest_for_session(
            interface, session_code=code, username="alice", agent_code="agent", bk_biz_id=7
        )
    assert run.call_count == 3


def test_non_alert_short_question_still_uses_general_suggestions(monkeypatch):
    rows = [{"role": "user", "content": "查看指标趋势"}, {"role": "assistant", "content": "当前有两条曲线。"}]
    interface = SimpleNamespace(iter_chat_session_contents=lambda *args, **kwargs: iter(rows))
    monkeypatch.setattr(prompt_suggestions, "_call_model", lambda *args: '["两条曲线何时开始分化？"]')
    assert prompt_suggestions.suggest_for_session(
        interface, session_code="general", username="alice", agent_code="agent"
    ) == ["两条曲线何时开始分化？"]


@pytest.mark.parametrize("outcome", ["empty", "duplicate", "timeout", "failed", "stale", "active"])
def test_fixed_start_survives_empty_suggestions_only_for_same_turn(monkeypatch, outcome):
    from unittest.mock import Mock

    from ai_agent.services import alert_followup

    options = {"start": "重新分析告警 42", "timeline": "查看告警 42 的时间线"}
    exchange = {"question": "分析告警 42", "recent_questions": [], "capabilities": ["timeline"]}
    context = ("bound", exchange, [], options)
    read = Mock(side_effect=[context, None if outcome == "stale" else context])
    monkeypatch.setattr(prompt_suggestions, "_suggestion_context", read)
    active = Mock(side_effect=[False, outcome == "active", False])
    monkeypatch.setattr(ChatRun, "is_active", active)
    remember = Mock()
    monkeypatch.setattr(alert_followup, "remember_suggestions", remember)
    raw = '[{"intent":"timeline","question":"分析告警 42"}]' if outcome == "duplicate" else "[]"
    model = Mock(return_value=(outcome == "timeout", raw))
    if outcome == "failed":
        model.side_effect = TimeoutError()
    monkeypatch.setattr(prompt_suggestions, "run_sync_with_timeout", model)
    result = prompt_suggestions.suggest_for_session(
        None, session_code="session", username="reader", agent_code="agent", bk_biz_id=7
    )
    assert result == ([] if outcome in ("stale", "active") else [options["start"]])
    assert read.call_count == (1 if outcome == "active" else 2)
    remember.assert_not_called()

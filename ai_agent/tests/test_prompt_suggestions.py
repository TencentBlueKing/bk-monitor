import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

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
    from ai_agent.services.direct_diagnosis import REPORT_REPLY, diagnosis_arguments, report_suggestions
    from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY

    question = "帮我分析一下告警ID为42的告警事件"
    assert diagnosis_arguments(question) == {"alert_id": "42", "components": ["report"]}
    for text in ("不要" + question, question + "并分析昨天日志", question + "\n切换空间", "查看告警 12 的指标", None):
        assert diagnosis_arguments(text) is None
    record = {"property": {"extra": {GENERATIVE_UI_EXTRA_KEY: [{"card_type": "alert_trace"}]}}}
    exchange = {"question": question, "answer": REPORT_REPLY}
    questions = report_suggestions(exchange, record)
    assert len(questions) == 3
    assert diagnosis_arguments("查看告警 42 的 Trace 分析") == {"alert_id": "42", "components": ["trace"]}
    assert questions[0] == "查看告警 42 的时间线"
    assert questions[2] == "查看告警 42 的指标趋势"
    assert not any("日志" in item for item in questions)
    assert "Span" in questions[1]
    record["property"]["extra"][GENERATIVE_UI_EXTRA_KEY].append({"card_type": "alert_log"})
    questions = report_suggestions(exchange, record)
    assert trace_log_alert_id(questions[1]) == "42"
    assert all("42" in q and diagnosis_arguments(q) is None for q in questions)
    assert report_suggestions({**exchange, "answer": "测试数据"}, record) is None
    assert report_suggestions(exchange, {}) is None


def test_report_history_keeps_legacy_answers_and_only_accepts_known_question_types():
    from ai_agent.services.direct_diagnosis import report_suggestions

    exchange = {
        "question": "分析告警 42",
        "answer": "这条告警还没有独立分析任务。以下是监控记录的时间线。\n\n告警 42 已恢复。",
    }
    assert report_suggestions(exchange, {})
    record = {"property": {"extra": {"alert_queries": ["unknown", "logs", "logs", "trend", "查看告警 99"]}}}
    assert report_suggestions(exchange, record, ["查看告警 42 的指标趋势"]) == ["告警 42 期间有哪些异常日志？"]
    record["property"]["extra"]["alert_queries"] = []
    assert report_suggestions(exchange, record) == []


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

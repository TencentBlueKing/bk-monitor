"""APM 日志追问只读校验，所有场景使用合成数据。"""

from pathlib import Path
from types import SimpleNamespace
import json
from unittest.mock import Mock

import pytest

from ai_agent.services import agui_api, direct_diagnosis, hermes_executor, log_records, observability_tools as obs
from ai_agent.services.alert_log_query import AlertLogScope, LogScopeError, log_alert_id, trace_log_alert_id
from ai_agent.services.generative_ui import TurnPublicationCollector
from ai_agent.tests.test_generative_ui import _fake_api, _install_fake_hermes
from ai_agent.tests.test_inline_observability_tools import _fake_request, _trend_alert

_READS = ["get_alert_info", "get_alert_log_relations", "get_index_set_fields", "search_logs"]
_MATCH = "告警 42 的错误日志能和 Trace 对上吗？"
_QUESTION = "告警 42 期间有哪些异常日志？"


def _alert():
    return {
        "id": "42",
        "bk_biz_id": 7,
        "status": "RECOVERED",
        "target_type": "APM-SERVICE",
        "target": "demo:sample",
        "dimensions": [{"key": "tags.service_name", "value": "sample"}],
        "begin_time": 1700000000,
        "end_time": 1700000060,
    }


def _index():
    return {
        "bk_biz_id": 7,
        "index_set_id": 3,
        "time_field": "dtEventTimeStamp",
        "is_group": False,
        "is_platform_index": False,
    }


def _fields():
    return {
        "time_field": "dtEventTimeStamp",
        "fields": [
            {"field_name": k, "field_type": v}
            for k, v in (
                ("dtEventTimeStamp", "date"),
                ("resource.service.name", "keyword"),
                ("severity_text", "keyword"),
                ("trace_id", "keyword"),
                ("body", "text"),
            )
        ],
    }


def _row():
    return {
        "resource.service.name": "sample",
        "severity_text": "ERROR",
        "dtEventTimeStamp": "2023-11-14T22:13:20Z",
        "body": "sample failure",
        "trace_id": "a" * 32,
    }


def test_scoped_log_question_and_binding():
    assert log_alert_id(_QUESTION) == "42"
    assert not log_alert_id(_QUESTION + "请对比昨天")
    assert not log_alert_id("告警 42 和 43 期间有哪些异常日志？")
    for update in ({"id": "43"}, {"bk_biz_id": 8}, {"truncated": True}, {"is_partial": True}):
        with pytest.raises(LogScopeError):
            AlertLogScope.from_alert({**_alert(), **update}, "42", 7)
    for update in (
        {"status": "ABNORMAL"},
        {"target": "demo:*"},
        {"target": "demo:another"},
        {"target_type": "HOST"},
        {"end_time": 1700086401},
        {"dimensions": []},
    ):
        assert AlertLogScope.from_alert({**_alert(), **update}, "42", 7) is None
    scope = AlertLogScope.from_alert(_alert(), "42", 7)
    for update in (
        {"is_group": True},
        {"is_platform_index": True},
        {"addition": ["extra"]},
        {"platform_index_filter": "extra"},
        {"bk_biz_id": 9},
    ):
        with pytest.raises(LogScopeError):
            scope.index_id([{**_index(), **update}])
    for update in (
        {"resource.service.name": "other"},
        {"severity_text": "WARN"},
        {"dtEventTimeStamp": "2023-11-14T22:13:19.999Z"},
        {"dtEventTimeStamp": "2023-11-14T22:14:20Z"},
        {"dtEventTimeStamp": "2023-11-14T22:13:20"},
        {"body": None},
    ):
        with pytest.raises(LogScopeError):
            scope.summarize({"list": [_row(), {**_row(), **update}], "total": 2})


def test_distinct_samples_without_claiming_completeness():
    scope = AlertLogScope.from_alert(_alert(), "42", 7)
    rows = [_row()] * 5 + [{**_row(), "trace_id": "A" * 32}, {**_row(), "trace_id": "b" * 32, "body": "second"}]
    summary = scope.summarize({"total": len(rows), "list": rows, "done": False})
    assert "2 个不同的 Trace ID" in summary.answer and "上游未确认查询完成" in summary.answer
    assert len(summary.samples) == 2 and "second" in summary.samples[1]
    with pytest.raises(LogScopeError):
        scope.summarize({"total": 0, "list": []})


def _traces():
    return {
        "query_config": {
            "app_name": "demo",
            "start_time": 1699999990000,
            "end_time": 1700000070000,
            "where": [{"key": "resource.service.name", "operator": "equal", "value": ["sample"]}],
        },
        "list": [{"app_name": "demo", "trace_id": "A" * 32, "error": True, "min_start_time": 1700000000000000}],
    }


def test_trace_match_counts_ids_separately_from_logs():
    assert trace_log_alert_id(_MATCH) == "42"
    assert trace_log_alert_id(_MATCH + "并分析根因") is None
    scope = AlertLogScope.from_alert(_alert(), "42", 7)
    rows = [_row(), _row(), {**_row(), "trace_id": "0" * 32}, {**_row(), "trace_id": "b" * 32}]
    logs = scope.summarize({"list": rows, "total": 8}, trace_only=True)
    data = _traces()
    trace = data["list"][0]
    data["list"].extend(
        [
            dict(trace),
            {**trace, "trace_id": "b" * 32, "min_start_time": 1700000060000},
            {**trace, "trace_id": "c" * 32, "min_start_time": 1699999999999999},
            {**trace, "trace_id": "d" * 32, "min_start_time": 1700000000001, "error": False},
        ]
    )
    answer = scope.match_traces(logs, data)
    assert "1 个相同" in answer and "对应 2 条" in answer and "1 条缺少" in answer
    assert "抽取了 4 条链路，2 条" in answer and "部分告警时段" not in answer
    assert "另有 1 个相同的 Trace ID 涉及 1 条日志" in answer and "未计入" in answer
    assert "上游未确认日志查询完成" in answer
    assert "b" * 32 not in answer and "a" * 32 in answer and "根因" in answer
    data = _traces()
    data["query_config"]["end_time"] -= 20000
    data["list"][0].update(trace_id="f" * 32)
    answer = scope.match_traces(logs, data)
    assert "没有找到相同" in answer and "只覆盖部分" in answer and "不能排除" in answer
    assert "没有返回关联" in scope.match_traces(logs, {"list": []})


@pytest.mark.parametrize("matched", [True, False])
def test_compact_trace_match_distinguishes_valid_logs_from_sample_size(matched):
    scope = AlertLogScope.from_alert(_alert(), "42", 7)
    rows = [{**_row(), "trace_id": key * 32} for key in ("a", "A", "b", "0")]
    rows.append({key: value for key, value in _row().items() if key != "trace_id"})
    logs = scope.summarize({"list": rows, "total": 20, "done": True}, trace_only=True)
    traces = _traces()
    if not matched:
        traces["list"][0]["trace_id"] = "f" * 32
    answer = scope.match_traces(logs, traces, compact=True)
    assert "5 条错误日志样本" in answer and "3 条带有效 Trace ID" in answer and "去重后 2 个" in answer
    assert "a" * 32 not in answer and "匹配示例" not in answer
    if matched:
        assert "1 个相同的 Trace ID，对应 2 条错误日志" in answer
    else:
        assert "没有找到相同的 Trace ID" in answer and "未匹配不能排除关联" in answer


@pytest.mark.parametrize(
    "delay,with_metric,expected_reads,first_evidence",
    [
        (4, False, [], None),
        (3.75, False, ["get_alert_info"], None),
        (3, False, _READS, 4),
        (0, False, [*_READS, "get_alert_traces"], 1),
        (0, True, ["get_alert_info", "alert_graph_query", *_READS[1:], "get_alert_traces"], 0.5),
    ],
)
def test_first_event_delay_counts_towards_log_budget(
    monkeypatch, settings, delay, with_metric, expected_reads, first_evidence
):
    settings.USE_TZ = True
    settings.BK_IAM_SYSTEM_ID = "sample"
    settings.BASE_DIR = str(Path(__file__).resolve().parents[2] / "bkmonitor")
    clock = Mock()
    clock.monotonic.return_value = 0
    monkeypatch.setattr(direct_diagnosis, "time", clock)
    alert = {**_trend_alert(), **_alert()} if with_metric else _alert()
    summary = {key: alert[key] for key in ("status", "begin_time", "end_time")}
    summary.update(alert_id="42", timeline="告警 42 已恢复。")

    async def publish(**kwargs):
        return json.dumps({"error": "analysis_task_missing", "alert_summary": summary})

    data = {
        "get_alert_info": alert,
        "alert_graph_query": {"series": [{"datapoints": [[9, 1700000040]]}]},
        "get_alert_log_relations": [_index()],
        "get_index_set_fields": _fields(),
        "search_logs": {"list": [_row()], "total": 1, "done": True},
        "get_alert_traces": _traces(),
    }
    store, reads = {}, []

    def execute(tool_name, tool_args, **kwargs):
        reads.append(tool_name)
        clock.monotonic.return_value += 0.25
        store[tool_name] = {"tool_name": tool_name, "arguments": tool_args, "bk_biz_id": 7, "data": data[tool_name]}
        return {"status": "success", "result_ref": tool_name}

    observations = Mock(return_value=[SimpleNamespace(name="execute_tool", handler=execute)])
    attrs = {}
    span = Mock(set_attribute=Mock(side_effect=attrs.__setitem__), is_recording=Mock(return_value=False))
    events = direct_diagnosis.diagnosis_events(
        SimpleNamespace(name="publish_alert_diagnosis", handler=publish),
        {"alert_id": "42", "components": ["report"]},
        "分析告警 42",
        span,
        observations=observations,
        collector=SimpleNamespace(bk_biz_id=7, evidence_store=store),
    )
    assert next(events)["tool_call"]["phase"] == "start"
    clock.monotonic.return_value += delay
    done = list(events)[-1]
    assert done["event"] == "done" and summary["timeline"] in done["content"]
    assert reads == expected_reads
    if not expected_reads:
        observations.assert_not_called()
    else:
        observations.assert_called_once_with(deadline=4 if delay else 2)
    if first_evidence is None:
        assert attrs["bk.alert_analysis.supplement"] == "timeout"
        assert attrs["bk.alert_analysis.answer_kind"] == "timeline_only"
        assert "bk.alert_analysis.first_evidence_seconds" not in attrs
    else:
        assert attrs["bk.alert_analysis.first_evidence_seconds"] == first_evidence
        if "get_alert_traces" not in reads:
            assert attrs["bk.alert_analysis.answer_kind"] == "logs"
            assert "暂未核实与 Trace 的关联" in done["content"]


@pytest.mark.parametrize(
    "case,expected_reads,expected_outcome",
    [
        ("match", [*_READS, "get_alert_traces"], "log_trace"),
        ("metric_match", [*_READS, "get_alert_traces"], "metric_log_trace"),
        ("metric_expired", _READS[:2], "verified"),
        ("metric_partial", [*_READS, "get_alert_traces"], "metric_logs"),
        ("trace_partial", [*_READS, "get_alert_traces"], "logs"),
        ("no_trace", _READS, "logs"),
        ("empty", _READS, "unsupported"),
        ("wrong_service", _READS, "unsupported"),
        ("denied", _READS[:2], "unsupported"),
        ("trace_denied", _READS, "logs"),
        ("expired", _READS[:2], "unsupported"),
        ("trace_expired", _READS, "logs"),
        ("disabled", _READS[:1], "unsupported"),
    ],
)
def test_first_answer_supplements(monkeypatch, settings, case, expected_reads, expected_outcome):
    _install_fake_hermes(monkeypatch)
    settings.BK_IAM_SYSTEM_ID = "sample"
    settings.USE_TZ = True
    settings.BASE_DIR = str(Path(__file__).resolve().parents[2] / "bkmonitor")
    clock = Mock()
    clock.monotonic.return_value = 10
    deadline = clock.monotonic() + 2
    monkeypatch.setattr(direct_diagnosis, "time", clock)
    monkeypatch.setattr(obs, "time", clock)
    monkeypatch.setattr(obs, "_action_display_name", lambda action: action)
    denied = {"denied": "get_index_set_fields", "trace_denied": "get_alert_traces"}.get(case)
    expires_after = {
        "expired": "get_alert_log_relations",
        "metric_expired": "get_alert_log_relations",
        "trace_expired": "search_logs",
    }.get(case)
    metric = case.startswith("metric_")
    alert = {**_trend_alert(), **_alert()} if metric else _alert()
    graph = Mock(return_value={"series": [{"datapoints": [[9, 1700000040]]}]})
    monkeypatch.setattr(obs, "_read_alert_graph", graph)
    checks, reads = [], []
    row = _row()
    if case == "no_trace":
        row["trace_id"] = "0" * 32
    if case == "wrong_service":
        row["resource.service.name"] = "other"
    rows = [] if case == "empty" else [row, row]

    def permit(tool, *args, **kwargs):
        checks.append(tool.name)
        return {
            "state": "missing" if tool.name == denied else "granted",
            "authorization_source": "native",
            "matched_action_id": "read",
        }

    def read(name, values):
        reads.append((name, values))
        if name == expires_after:
            clock.monotonic.return_value = deadline
        return {
            "get_alert_info": alert,
            "get_alert_log_relations": [_index()],
            "get_index_set_fields": _fields(),
            "search_logs": {"list": rows, "total": len(rows), "done": True},
            "get_alert_traces": {**_traces(), "is_partial": case in ("trace_partial", "metric_partial")},
        }[name]

    monkeypatch.setattr(obs, "session_permission_state", permit)
    monkeypatch.setattr(obs, "dispatch_tool", read)
    collector = TurnPublicationCollector(session_code="session", username="alice", bk_biz_id=7)
    tools = obs.build_inline_observability_tools(
        bk_biz_id=7,
        evidence_store=collector.evidence_store,
        request=_fake_request(),
        direct_alert_id="42",
        deadline=deadline,
    )
    summary = {key: _alert()[key] for key in ("status", "begin_time", "end_time")}
    events = direct_diagnosis._supplement(
        {**summary, "alert_id": "42"},
        collector,
        tools,
        direct_diagnosis._EvidenceTiming(clock.monotonic(), clock.monotonic()),
        deadline=deadline,
        include_logs=case != "disabled",
    )
    calls = []
    with pytest.raises(StopIteration) as done:
        while True:
            calls.append(next(events))
    facts, queries, outcome = done.value.value
    assert outcome == expected_outcome
    assert ("trace_match" in queries) == (case in ("match", "metric_match"))
    assert [name for name, _ in reads] == expected_reads
    expected_checks = [*expected_reads, denied] if denied else list(expected_reads)
    if metric:
        expected_checks.insert(1, "execute_range_query")
        graph.assert_called_once()
        assert "峰值为 9" in facts
    assert checks == expected_checks
    visible = json.dumps([calls, facts]).lower()
    assert row["body"] not in visible and row["trace_id"] not in visible
    if "search_logs" in expected_reads:
        values = dict(reads)["search_logs"]
        assert "trace_id" in values["keep_columns"] and "body" not in values["keep_columns"]
        assert values["start_time"] == "1700000000" and values["end_time"] == "1700000060"
    if case in ("match", "metric_match"):
        assert "1 个相同的 Trace ID" in facts and "对应 2 条" in facts
        assert "2 条带有效 Trace ID" in facts and "去重后 1 个" in facts
    elif case == "no_trace":
        assert "2 条" in facts and "缺少有效 Trace ID" in facts
    elif expected_outcome in ("logs", "metric_logs"):
        assert "2 条" in facts and "暂未核实" in facts and "对应 2 条" not in facts
    elif not metric:
        assert not facts


@pytest.mark.parametrize("stamp", [1699999999999999, 1700000060000])
def test_trace_ids_outside_alert_start_window_are_not_reported_as_absent(stamp):
    scope = AlertLogScope.from_alert(_alert(), "42", 7)
    logs = scope.summarize({"list": [_row(), _row()], "total": 2, "done": True}, trace_only=True)
    data = _traces()
    data["list"][0]["min_start_time"] = stamp
    data["list"].append(dict(data["list"][0]))
    answer = scope.match_traces(logs, data)
    assert "1 个相同的 Trace ID 涉及 2 条日志" in answer and "未计入时段内匹配" in answer
    assert "没有找到相同" not in answer and "a" * 32 not in answer
    assert "匹配示例" not in answer and "未确认日志查询完成" not in answer


def test_trace_match_rejects_ambiguous_scope():
    scope = AlertLogScope.from_alert(_alert(), "42", 7)
    logs = scope.summarize({"list": [_row()], "total": 1})
    for change in (
        {"app_name": "other"},
        {"start_time": 1700000060000},
        {"where": []},
        {"where": [{"key": "resource.service.name", "operator": "equal", "value": ["sample", "alt"]}]},
    ):
        data = _traces()
        data["query_config"].update(change)
        with pytest.raises(LogScopeError):
            scope.match_traces(logs, data)
    for change in (
        {"app_name": "other"},
        {"trace_id": None},
        {"error": False},
        {"min_start_time": 0},
        {"min_start_time": 1700000090000},
    ):
        data = _traces()
        data["list"].append({**data["list"][0], **change})
        with pytest.raises(LogScopeError):
            scope.match_traces(logs, data)


@pytest.mark.parametrize(
    "case",
    [
        *_READS,
        "match",
        "match_denied",
        "match_missing",
        "match_partial",
        "no_trace",
        "ok",
        "empty",
        "incomplete",
        "partial_alert",
        "multiple",
        "unusable",
        "outside",
        "partial",
        "truncated",
    ],
)
def test_log_stream_keeps_permissions_and_query_scope(monkeypatch, settings, case):
    _install_fake_hermes(monkeypatch)
    histogram = Mock(return_value={"series": [{"values": [[1699999980, 4], [1700000040, 2]]}]})
    monkeypatch.setattr(log_records, "_read_histogram", histogram)
    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    settings.AI_WHALE_GENERATIVE_UI_COMPONENT_PREFIX = "alert"
    settings.BK_IAM_SYSTEM_ID = "sample"
    settings.BASE_DIR = str(Path(__file__).resolve().parents[2] / "bkmonitor")
    monkeypatch.setattr(hermes_executor, "require_runtime", lambda: None)
    monkeypatch.setattr(hermes_executor.HermesChatExecutor, "prepare", lambda self: pytest.fail("unexpected model"))
    user = obs.capture_user_context(request=_fake_request())
    monkeypatch.setattr(obs, "capture_user_context", lambda **kwargs: user)
    monkeypatch.setattr(obs, "_action_display_name", lambda action: action)
    checks, reads = [], []
    matching = case.startswith("match")

    def permit(tool, request, biz, values, **kwargs):
        assert request.user.username == "alice" and biz == 7 and str(values["bk_biz_id"]) == "7"
        checks.append(tool.name)
        return {
            "state": "missing"
            if tool.name == case or (case == "match_denied" and tool.name == "get_alert_traces")
            else "granted",
            "authorization_source": "native",
            "matched_action_id": "read",
        }

    def read(name, values):
        reads.append(name)
        if name == "get_alert_info":
            assert values["id"] == "42"
            return {**_alert(), "is_partial": case == "partial_alert"}
        if name == "get_alert_log_relations":
            assert values["alert_id"] == "42"
            return [_index()] * (2 if case == "multiple" else 1)
        if name == "get_alert_traces":
            assert values["alert_id"] == "42" and int(values["limit"]) == 20
            return {**_traces(), "is_partial": case == "match_partial"}
        assert values["index_set_id"] == 3
        if name == "get_index_set_fields":
            fields = _fields()
            if case == "unusable":
                fields["fields"][1]["field_type"] = "text"
            return fields
        assert name == "search_logs"
        assert values["start_time"] == "1700000000" and values["end_time"] == "1700000060"
        assert values["conditions"] == {
            "field_list": [
                {"field_name": "resource.service.name", "op": "eq", "value": ["sample"]},
                {"field_name": "severity_text", "op": "eq", "value": ["ERROR", "FATAL"]},
            ],
            "condition_list": ["and"],
        }
        if case in ("empty", "incomplete"):
            return {"total": 0, "list": [], "done": case == "empty"}
        rows = [_row(), _row(), {**_row(), "body": "other failure", "trace_id": "b" * 32, "severity_text": "FATAL"}]
        assert ("body" in values["keep_columns"]) != matching
        if matching:
            for row in rows:
                row.pop("body")
        if case in ("match_missing", "no_trace"):
            for row in rows:
                row.pop("trace_id")
        if case == "outside":
            rows[-1]["dtEventTimeStamp"] = "2023-11-14T22:14:21Z"
        return {
            "total": 6,
            "list": rows,
            "done": False,
            "is_partial": case == "partial",
            "truncated": case == "truncated",
        }

    monkeypatch.setattr(obs, "session_permission_state", permit)
    monkeypatch.setattr(obs, "dispatch_tool", read)
    rows = [{"role": "user", "content": _MATCH if matching else _QUESTION, "property": {"turn_id": "logs"}}]
    interface = Mock()
    interface.iter_chat_session_contents.return_value = rows
    interface.api_client.api = _fake_api(rows)
    history, run = agui_api.prepare_history(interface, "session", "alice", bk_biz_id=7)
    response = hermes_executor.create_chat_completion(
        interface,
        session_code="session",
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
    answer = rows[-1]["content"]
    cards = [f["delta"] for f in frames if "```generative_ui" in f.get("delta", "")]
    assert histogram.call_count == int(case in ("ok", "no_trace"))
    if matching:
        assert not cards and "sample failure" not in answer
        assert checks == _READS + ([] if case == "match_missing" else ["get_alert_traces"])
        assert reads == (_READS if case == "match_denied" else checks)
        if case == "match":
            assert "1 个相同" in answer and "对应 2 条" in answer and "1 条链路标记为错误" in answer
            assert frames[-2]["name"] == "monitor.report_suggestions" and _MATCH not in frames[-2]["value"]["questions"]
        else:
            expected = {"match_missing": "没有带有效", "match_denied": "权限", "match_partial": "不完整"}
            assert expected[case] in answer and "a" * 32 not in answer
        return
    if case == "no_trace":
        assert cards and _MATCH not in frames[-2]["value"]["questions"]
        return
    if case in _READS:
        stop = _READS.index(case)
        assert reads == _READS[:stop] and checks == _READS[: stop + 1] and "权限" in answer
    else:
        end = {"partial_alert": 1, "multiple": 2, "unusable": 3}.get(case, 4)
        assert reads == checks == _READS[:end]
    if case != "ok":
        assert not cards and "命中 6 条" not in answer
        assert ("本次未命中" in answer) == (case == "empty")
        return
    assert "上游未确认查询完成" in answer
    assert "命中 6 条" in answer and "核对 3 条" in answer and "2 个不同的 Trace ID" in answer
    assert len(cards) == 1 and cards[0].count("sample failure") == 1 and "other failure" in cards[0]
    assert "1699999980000" in cards[0] and "severity_text IN" in cards[0]
    assert "2023-11-15 06:13:20" in cards[0] and '"matchCount":6' in cards[0].replace(" ", "")
    assert frames[-2]["name"] == "monitor.report_suggestions" and _QUESTION not in frames[-2]["value"]["questions"]

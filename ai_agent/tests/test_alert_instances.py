"""只在能核实服务和错误条件时按实例归纳 Span 样本。"""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from ai_agent.services import agui_api, hermes_executor, observability_tools as obs
from ai_agent.services.alert_instances import InstanceQuery, instance_alert_id, project_spans
from ai_agent.tests.test_alert_log_query import _alert
from ai_agent.tests.test_generative_ui import _fake_api, _install_fake_hermes
from ai_agent.tests.test_inline_observability_tools import _fake_request, _trend_alert

_QUESTION = "告警 42 影响了哪些实例？"


def _service():
    alert = {**_trend_alert(), **_alert()}
    alert["dimensions"].extend([{"key": "tags.kind", "value": "2"}, {"key": "app_name", "value": "demo"}])
    config = alert["graph_panel"]["targets"][0]["data"]["query_configs"][0]
    config["metrics"][0]["field"] = "bk_apm_count"
    config["group_by"] = ["service_name", "kind"]
    config["where"] = [
        {"key": key, "value": [value], "method": "eq"}
        for key, value in (("kind", "2"), ("service_name", "sample"), ("status_code", "2"))
    ]
    return alert


def _span():
    return {
        "trace_id": "a" * 32,
        "span_id": "b" * 16,
        "resource.service.name": "sample",
        "kind": 2,
        "status.code": 2,
        "start_time": 1700000000000000,
        "resource.k8s.pod.name": "pod-a",
        "resource.bk.instance.id": "instance-a",
    }


def test_instance_intent_and_graph_binding(settings):
    settings.USE_TZ = True
    assert instance_alert_id(_QUESTION) == "42"
    assert instance_alert_id(_QUESTION + "也分析根因") is None
    assert instance_alert_id("告警 42 和 43 影响了哪些实例？") is None
    for update in ({"group_by": ["other"]}, {"where": []}, {"functions": ["rate"]}):
        alert = _service()
        alert["graph_panel"]["targets"][0]["data"]["query_configs"][0].update(update)
        assert InstanceQuery.from_alert(alert, "42", 7) is None
    for index in range(3):
        alert = _service()
        alert["graph_panel"]["targets"][0]["data"]["query_configs"][0]["where"][index]["value"] = ["other"]
        assert InstanceQuery.from_alert(alert, "42", 7) is None
        alert = _service()
        alert["dimensions"][index]["value"] = "other"
        assert InstanceQuery.from_alert(alert, "42", 7) is None


def test_only_verified_spans_are_counted(settings):
    settings.USE_TZ = True
    query = InstanceQuery.from_alert(_service(), "42", 7)
    row = _span()
    rows = [row, row, {**row, "span_id": "c" * 16}, {**row, "trace_id": "d" * 32, "resource.k8s.pod.name": None}]
    answer = query.summarize({"data": rows, "total": 0})
    assert "3 个错误 Span" in answer and "2 条 Trace" in answer and "1 个 Span 缺少" in answer
    assert "`pod-a` · 2 个错误 Span" in answer and "全部受影响实例" in answer
    other = {**row, "span_id": "e" * 16, "resource.bk.instance.id": "instance-b"}
    combined = query.summarize({"data": [row, other]})
    assert "1 个不同的 Pod 名" in combined and "2 个实例" in combined
    assert query.summarize(project_spans({"data": [row] * 101})) is None
    assert "未返回" in query.summarize({"data": []})
    row.pop("resource.k8s.pod.name")
    assert "`instance-a`" in query.summarize({"data": [row]})
    row["resource.bk.instance.id"] = "[link](sample)"
    assert "缺少" in query.summarize({"data": [row]})
    assert "link" not in query.summarize({"data": [row]})
    assert "other" not in project_spans({"data": [dict(row, other="private")]})["data"][0]
    for update in (
        {"start_time": 1700000060000000},
        {"start_time": 1700000000000},
        {"kind": 3},
        {"resource.service.name": "other"},
        {"status.code": 0},
        {"span_id": "0" * 16},
        {"trace_id": None},
        {"resource.bk.instance.id": "conflict"},
    ):
        assert query.summarize({"data": [row, {**row, **update}]}) is None


@pytest.mark.parametrize("case", ["ok", "get_alert_info", "search_spans", "partial", "outside"])
def test_instance_stream_requires_both_permissions(monkeypatch, settings, case):
    _install_fake_hermes(monkeypatch)
    settings.USE_TZ = True
    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    settings.BK_IAM_SYSTEM_ID = "sample"
    settings.BASE_DIR = str(Path(__file__).resolve().parents[2] / "bkmonitor")
    monkeypatch.setattr(hermes_executor, "require_runtime", lambda: None)
    monkeypatch.setattr(hermes_executor.HermesChatExecutor, "prepare", lambda self: pytest.fail("unexpected model"))
    user = obs.capture_user_context(request=_fake_request())
    monkeypatch.setattr(obs, "capture_user_context", lambda **kwargs: user)
    monkeypatch.setattr(obs, "_action_display_name", lambda action: action)
    checks, reads = [], []

    def permit(tool, request, biz, values, **kwargs):
        assert request.user.username == "alice" and biz == 7 and str(values["bk_biz_id"]) == "7"
        checks.append(tool.name)
        return {
            "state": "missing" if tool.name == case else "granted",
            "authorization_source": "native",
            "matched_action_id": "read",
        }

    def read(name, values):
        reads.append(name)
        if name == "get_alert_info":
            assert values["id"] == "42"
            return _service()
        assert name == "search_spans" and values["app_name"] == "demo"
        assert values["start_time"] == "1700000000" and values["end_time"] == "1700000060"
        assert values["sort"] == ["-elapsed_time"] and values["limit"] == 100
        assert values["filters"] == [
            {"key": "resource.service.name", "operator": "equal", "value": ["sample"]},
            {"key": "kind", "operator": "equal", "value": ["2"]},
            {"key": "status.code", "operator": "equal", "value": ["2"]},
        ]
        row = dict(_span(), other="ignored" * 40000)
        if case == "outside":
            row["kind"] = 3
        return {"data": [row], "total": 0, "is_partial": case == "partial"}

    monkeypatch.setattr(obs, "session_permission_state", permit)
    monkeypatch.setattr(obs, "dispatch_tool", read)
    rows = [{"role": "user", "content": _QUESTION, "property": {"turn_id": "instances"}}]
    interface = Mock()
    interface.iter_chat_session_contents.return_value = rows
    interface.api_client.api = _fake_api(rows)
    if case == "ok":
        rows[:0] = [
            {"role": "user", "content": q}
            for q in (
                "查看告警 42 的时间线",
                "查看告警 42 的指标趋势",
                "告警 42 期间有哪些异常日志？",
                "告警 42 发生前后有哪些变更？",
            )
        ]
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
    assert checks == ["get_alert_info"] + ([] if case == "get_alert_info" else ["search_spans"])
    assert reads == [name for name in checks if name != case]
    assert "ignored" not in str(frames) and "ignored" not in str(rows)
    if case == "ok":
        assert "`pod-a`" in rows[-1]["content"]
        assert frames[-2]["name"] == "monitor.report_suggestions" and frames[-2]["value"]["questions"] == []
    else:
        assert "pod-a" not in str(rows) and "pod-a" not in str(frames)


def test_recent_questions_survive_tool_turns_on_replay(monkeypatch):
    from ai_agent.services import prompt_suggestions

    questions = ["查看告警 42 的时间线", "查看告警 42 的指标趋势", "告警 42 期间有哪些异常日志？"]
    records = [{"role": "user", "content": q} for q in questions]
    records.extend({"role": "tool", "content": "result"} for _ in range(40))
    records.append({"role": "user", "content": _QUESTION, "property": {"turn_id": "last"}})
    interface = Mock()
    interface.iter_chat_session_contents.return_value = records
    history, run = agui_api.prepare_history(interface, "session", "alice", bk_biz_id=7)
    run.close()
    assert set(questions) <= history.recent_questions
    records.extend({"role": "tool", "content": "result"} for _ in range(40))
    records.append({"role": "assistant", "content": "告警 42 的服务 已返回样本。"})
    monkeypatch.setattr(prompt_suggestions, "_call_model", lambda *args: pytest.fail("unexpected model"))
    # 已问过的方向全部去重，不推荐缺少依据的变更查询。
    assert not prompt_suggestions.suggest_for_session(
        interface, session_code="session", username="alice", agent_code="agent"
    )

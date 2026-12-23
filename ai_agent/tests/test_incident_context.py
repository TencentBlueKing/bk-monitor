"""独立分析优先，关联故障线索只在授权的结论卡片中展示。"""

import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rest_framework.exceptions import PermissionDenied

from ai_agent.services import observability_tools
from ai_agent.services.alert_diagnosis_cards import _fetch_standalone_alert_analysis, project_alert_analysis_result
from ai_agent.services.direct_diagnosis import diagnosis_events
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, TurnPublicationCollector, hydrate_history_records
from ai_agent.services.tool_presentation import build_generative_ui_tools
from ai_agent.tests.test_generative_ui import _install_fake_hermes
from kernel_api.unified_mcp import permissions, registry

ALERT = "17000000001"
SCOPE = {"session_code": "session", "username": "reader", "bk_biz_id": 7}


def _result():
    return {
        "status": "incident_context",
        "is_mock": False,
        "subject": {"type": "alert", "alert_id": ALERT},
        "incident_context": {
            "incident_id": "83",
            "summary": "${APMService:sample} 请求异常",
            "evidence": ["错误请求与告警时间重合"],
            "other_alerts": ["private"],
        },
    }


@pytest.fixture
def fetch(monkeypatch, settings):
    settings.AI_WHALE_ALERT_ANALYSIS_MOCK_ENABLED = False
    fetch = Mock(return_value=_result())
    api = SimpleNamespace(bk_incident=SimpleNamespace(get_alert_analysis_result=fetch))
    monkeypatch.setitem(sys.modules, "core.drf_resource", SimpleNamespace(api=api))
    return fetch


@pytest.mark.parametrize("component", ["report", "conclusion", "trace", "log", "dimension", "event"])
def test_opt_in_only_for_report_or_conclusion(fetch, component):
    result = _fetch_standalone_alert_analysis(alert_id=ALERT, bk_biz_id=7, components=[component], username="reader")
    params = {"bk_biz_id": 7, "alert_id": ALERT, "bk_username": "reader"}
    if component in ("report", "conclusion"):
        params.update(include_incident_context=True, include_incident=True)
        assert result["status"] == "ready" and result["source_type"] == "incident_context"
        assert result["summary"] == {"evidence_count": 1}
    else:
        assert "cards" not in result and "sample" not in str(result)
    fetch.assert_called_once_with(**params)


@pytest.mark.parametrize("mock", [True, False])
def test_no_unsolicited_context_when_mock_or_anonymous(fetch, settings, mock):
    settings.AI_WHALE_ALERT_ANALYSIS_MOCK_ENABLED = mock
    result = _fetch_standalone_alert_analysis(
        alert_id=ALERT, bk_biz_id=7, components=["report"], username="reader" if mock else ""
    )
    assert "include_incident_context" not in fetch.call_args.kwargs
    assert "cards" not in result and "sample" not in str(result)


@pytest.mark.parametrize(
    "change",
    [
        {"subject": {"type": "incident", "alert_id": ALERT}},
        {"subject": {"type": "alert", "alert_id": "43"}},
        {"source": {"incident_id": "92"}},
        {"source": {"type": "mock"}},
        {"is_mock": True},
        {"incident_context": None},
        {"incident_context": {"incident_id": "8/3", "summary": "sample"}},
        {"incident_context": {"incident_id": "83", "summary": "${unresolved}"}},
        {"incident_context": {"incident_id": "83", "summary": "<a>sample</a>"}},
        {"incident_context": {"incident_id": "83", "summary": "sample", "evidence": [{}]}},
    ],
)
def test_untrusted_context_is_never_displayed(change):
    result = project_alert_analysis_result({**_result(), **change}, components=["report"], alert_id=ALERT)
    assert "cards" not in result and "sample" not in str(result)


@pytest.mark.parametrize("field", ["subject", "is_mock"])
def test_context_requires_explicit_source_and_subject(field):
    raw = _result()
    del raw[field]
    result = project_alert_analysis_result(raw, components=["report"], alert_id=ALERT)
    assert "cards" not in result


def test_independent_report_never_merges_related_evidence(fetch):
    fetch.return_value.update(status="succeeded", analysis={"alert_summary": {"alert_cause_reason": "independent"}})
    result = _fetch_standalone_alert_analysis(alert_id=ALERT, bk_biz_id=7, components=["report"], username="reader")
    assert "independent" in str(result) and "sample" not in str(result)
    assert result["cards"][0]["data"]["variant"] == "unlinked"
    fetch.assert_called_once()


@pytest.mark.parametrize("case", ["granted", "denied", "unavailable", "other_tenant"])
def test_incident_card_is_scoped_across_direct_answer_and_history(fetch, settings, monkeypatch, case):
    _install_fake_hermes(monkeypatch)
    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    user = SimpleNamespace(username="reader", tenant_id="tenant")
    doc = SimpleNamespace(
        id=ALERT,
        bk_tenant_id="tenant",
        event=SimpleNamespace(bk_biz_id=7),
        status="RECOVERED",
        begin_time=1700000000,
        end_time=1700000060,
    )
    monkeypatch.setitem(
        sys.modules, "bkmonitor.documents", SimpleNamespace(AlertDocument=Mock(mget=Mock(return_value=[doc])))
    )
    monkeypatch.setattr(observability_tools, "capture_user_context", lambda: user)
    monkeypatch.setattr(observability_tools, "inprocess_request_scope", lambda *a: nullcontext("request"))
    monkeypatch.setattr(registry, "get_tool_registry", lambda: {"get_alert_info": "alert-tool"})
    monkeypatch.setattr(
        permissions, "session_permission_state", lambda *a, **kw: {"authorized": True, "state": "granted"}
    )
    check = Mock(
        side_effect={"denied": PermissionDenied(), "unavailable": permissions.AuthorizationUnavailable()}.get(case)
    )
    monkeypatch.setattr(permissions, "ensure_session_monitor_business_permission", check)
    collector = TurnPublicationCollector(**SCOPE, tenant_id="other" if case == "other_tenant" else "tenant")
    tool = next(t for t in build_generative_ui_tools(collector) if t.name == "publish_alert_diagnosis")
    args = {"alert_id": ALERT, "components": ["report"]}
    span = Mock()
    reads = Mock(side_effect=AssertionError("unexpected live read"))
    events = list(diagnosis_events(tool, args, f"分析告警{ALERT}", span, observations=reads, collector=collector))
    reads.assert_not_called()
    assert "sample" not in str(events) and "错误请求与告警时间重合" not in str(events)
    assert "sample" not in str(span.mock_calls)
    if case != "other_tenant":
        check.assert_called_once_with("request", 7, ("view_business_v2",))
    if case != "granted":
        assert not collector.refs
        assert "关联故障" not in str(collector.fences)
        if case == "other_tenant":
            fetch.assert_not_called()
            assert not events[-1]["direct_answer"] and "告警恢复" not in events[-1]["content"]
        else:
            assert events[1]["tool_call"]["is_error"]
            assert events[-1]["direct_answer"] and "告警恢复" in events[-1]["content"]
            assert "无权" in events[-1]["content"] if case == "denied" else "无法核实" in events[-1]["content"]
        return
    span.set_attribute.assert_any_call("bk.alert_analysis.answer_kind", "incident_context")
    assert events[-1]["direct_answer"] and "排查线索" in events[-1]["content"]
    assert events[-1]["alert_queries"] == ["timeline"]
    (fence,) = collector.fences
    assert "linked" in fence and "sample 请求异常" in fence and "关联故障 83" in fence
    assert "错误请求与告警时间重合" in fence and "${" not in fence and "private" not in fence
    collector.bind(assistant_message_id="message")
    record = {
        "role": "assistant",
        "content": events[-1]["content"],
        "property": {"extra": {GENERATIVE_UI_EXTRA_KEY: collector.refs}},
    }
    replay = hydrate_history_records([record], **SCOPE)
    assert "sample 请求异常" in replay[0]["content"]
    check.side_effect = PermissionDenied()
    hidden = hydrate_history_records(replay, **SCOPE)
    assert "sample" not in str(hidden) and "关联故障 83" not in str(hidden)
    assert "extra" not in hidden[0]["property"]

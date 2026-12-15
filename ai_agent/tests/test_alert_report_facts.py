import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ai_agent.services.alert_diagnosis_cards import load_and_project_alert_diagnosis


@pytest.fixture
def lookup(settings, monkeypatch):
    settings.AI_WHALE_ALERT_ANALYSIS_MOCK_ENABLED = False
    doc = SimpleNamespace(
        id="17000000001",
        bk_tenant_id="demo",
        event=SimpleNamespace(bk_biz_id=7, target_type="APM-SERVICE"),
        status="RECOVERED",
        severity=2,
        begin_time=1700000000,
        latest_time=1700000060,
        end_time=1700000120,
    )
    read = Mock(return_value=[doc])
    monkeypatch.setitem(sys.modules, "bkmonitor.documents", SimpleNamespace(AlertDocument=SimpleNamespace(mget=read)))
    raw = {
        "subject": {"type": "alert", "alert_id": doc.id},
        "schema_version": "1.0",
        "analysis_id": "alert-v1-" + "a" * 32,
        "source": {"type": "alert_analysis", "trigger_type": "manual"},
        "completed_at": "2023-11-14T22:14:20+00:00",
        "is_mock": False,
        "status": "succeeded",
        "analysis": {"alert_summary": {"alert_cause_reason": "sample"}},
    }
    fetch = Mock(return_value=raw)
    api = SimpleNamespace(bk_incident=SimpleNamespace(get_alert_analysis_result=fetch))
    monkeypatch.setitem(sys.modules, "core.drf_resource", SimpleNamespace(api=api))

    def load():
        result = load_and_project_alert_diagnosis(alert_id=doc.id, bk_biz_id=7, components=["report"], tenant_id="demo")
        read.assert_called_once()
        assert "event.target_type" in read.call_args.kwargs["fields"]
        fetch.assert_called_once_with(alert_id=doc.id, bk_biz_id=7)
        assert "_completion" not in result
        return result

    return doc, raw, load


def test_manual_report_distinguishes_completion_from_recovery(lookup):
    _, _, load = lookup
    note = load()["alert_summary"]["report_note"]
    assert note == "手动分析报告完成于北京时间 2023-11-15 06:14:20。报告完成后，监控记录到告警恢复。"


@pytest.mark.parametrize("latest, newer", [(1700000061, True), (1700000060, False), (1700000061000, False)])
def test_auto_report_only_mentions_verified_later_events(lookup, latest, newer):
    doc, raw, load = lookup
    raw["source"]["trigger_type"] = "auto"
    raw["completed_at"] = "2023-11-15T06:14:20+08:00"
    doc.status, doc.latest_time = "ABNORMAL", latest
    note = load()["alert_summary"]["report_note"]
    assert note.startswith("自动分析报告完成于北京时间 2023-11-15 06:14:20。")
    assert ("新的告警事件" in note) == newer
    assert "恢复" not in note


@pytest.mark.parametrize(
    "extra",
    [
        {"completed_at": "2023-11-14T22:14:20"},
        {"completed_at": "not-a-time"},
        {"completed_at": "9999-12-31T23:59:59Z"},
        {"analysis_id": None},
        {"source": {"type": "unknown"}},
        {"schema_version": "unknown"},
    ],
)
def test_invalid_metadata_does_not_change_card_or_invent_provenance(lookup, extra):
    _, raw, load = lookup
    raw.update(extra)
    result = load()
    assert result["status"] == "ready"
    assert "report_note" not in result["alert_summary"]


@pytest.mark.parametrize("verified", [False, True])
def test_only_verified_failed_tasks_can_offer_monitor_facts(lookup, verified):
    _, raw, load = lookup
    raw.update(status="failed", analysis=None)
    if not verified:
        del raw["is_mock"]
    result = load()
    assert result["status"] == "alert_analysis_failed"
    summary = result["alert_summary"]
    assert "report_note" not in summary
    assert ("timeline" in summary) == verified
    if verified:
        assert summary["trigger_note"] == "告警级别为预警，最近一次事件的监控对象是 APM 服务。"
    else:
        assert "trigger_note" not in summary


def test_unknown_target_and_invalid_severity_never_become_evidence(lookup):
    doc, raw, load = lookup
    raw["status"] = "running"
    doc.severity, doc.event.target_type = True, "<unknown>"
    summary = load()["alert_summary"]
    assert "timeline" in summary
    assert "trigger_note" not in summary

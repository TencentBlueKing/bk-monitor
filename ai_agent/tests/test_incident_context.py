"""独立分析优先，按授权范围展示故障分析面板或关联摘要。"""

import sys
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from rest_framework.exceptions import PermissionDenied

from ai_agent.services import observability_tools
from ai_agent.services.alert_diagnosis_cards import _fetch_standalone_alert_analysis, project_alert_analysis_result
from ai_agent.services.direct_diagnosis import diagnosis_events
from ai_agent.services.generative_ui import (
    GENERATIVE_UI_EXTRA_KEY,
    TurnPublicationCollector,
    build_card_spec,
    hydrate_history_records,
    validate_ui_spec,
)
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


@pytest.fixture
def authorized_alert(settings, monkeypatch):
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
    monkeypatch.setattr(
        registry, "get_tool_registry", lambda: {k: k for k in ("get_alert_info", "search_spans", "search_logs")}
    )
    monkeypatch.setattr(
        permissions,
        "session_permission_state",
        lambda *a, **kw: {"authorized": True, "state": "granted", "authorization_source": "native"},
    )
    check = Mock()
    monkeypatch.setattr(permissions, "ensure_session_monitor_business_permission", check)
    return check


@pytest.mark.parametrize("case", ["granted", "denied", "unavailable", "other_tenant"])
def test_incident_card_is_scoped_across_direct_answer_and_history(fetch, authorized_alert, case):
    check = authorized_alert
    check.side_effect = {"denied": PermissionDenied(), "unavailable": permissions.AuthorizationUnavailable()}.get(case)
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


@pytest.fixture
def incident():
    return {
        "schema_version": "1.0",
        "status": "succeeded",
        "subject": {"type": "alert", "alert_id": ALERT},
        "is_mock": False,
        "source": {
            "type": "incident_analysis",
            "reuse_incident": True,
            "mode": 1,
            "incident_id": "2",
            "workspace_version_id": 1,
        },
        "analysis": {
            "incident_summary": "合成结论",
            "incident_root_cause": " 合成结论 ",
            "incident_handling_suggestions": "合成建议",
            "alert_summary": {"alert_cause_reason": "单告警原因"},
            "alert_group": {"count": 2, "alert_ids": [ALERT, "3"]},
            "trace_summary": " T ",
            "logs_summary": " L ",
            "events_summary": " E ",
            "tool_call_results": {
                "alerts_analysis": {"dimension_drill": [{"dimensions": {"k": "v"}}]},
                "trace_analysis": {"trace_messages_analysis": [{"app_name": "app-a", "pattern": "trace-only"}]},
                "logs_analysis": {"logs_from_alerts": [{"index_set_id": 1, "pattern": "log-only"}]},
                "events_analysis": {"group": {"items": [{"title": "合成事件"}]}},
            },
        },
    }


def test_incident_report_projects_authorized_panels_in_order(fetch, incident, settings):
    settings.AI_WHALE_GENERATIVE_UI_COMPONENT_PREFIX = "alert"
    fetch.return_value = incident
    permission = Mock(return_value="granted")
    lookup = Mock()
    result = _fetch_standalone_alert_analysis(
        alert_id=ALERT,
        bk_biz_id=7,
        components=["report"],
        username="reader",
        resource_permission=permission,
        member_lookup=lookup,
    )
    lookup.assert_not_called()
    assert permission.call_args_list == [
        call("search_spans", {"app_name": "app-a"}),
        call("search_logs", {"index_set_id": 1}),
    ]
    assert result["status"] == "ready" and result["source_type"] == "incident_analysis" and result["is_mock"] is False
    assert result["missing_panels"] == [] and not result.get("panel_errors")
    assert result["summary"] == {
        "incident_id": "2",
        "workspace_version_id": 1,
        "dimension_count": 1,
        "trace_count": 1,
        "log_count": 1,
        "event_groups": 1,
    }
    cards = result["cards"]
    assert [c["card_type"] for c in cards] == [
        "alert_conclusion",
        "alert_dimension",
        "alert_trace",
        "alert_log",
        "alert_event",
    ]
    for card in cards:
        validate_ui_spec(build_card_spec(card["card_type"], card["data"], block_id="test"))
    assert cards[0]["data"]["variant"] == "linked"
    assert [f["value"] for f in cards[0]["data"]["fields"]] == [
        {"content": "合成结论", "format": "markdown"},
        {"content": "合成建议", "format": "markdown"},
        "关联故障 #2 的已有分析，结论适用于整个故障。",
    ]
    assert cards[1]["data"]["items"][0]["dimensions"] == {"k": "v"}
    assert cards[2]["query_context"] == {"app_name": "app-a"}
    assert cards[3]["query_context"] == {"index_set_id": 1}
    assert [c["data"]["summary"] for c in cards[2:]] == [
        {"content": "T", "format": "markdown"},
        {"content": "L", "format": "markdown"},
        {"content": "E", "format": "markdown"},
    ]


def test_incident_conclusion_shows_only_core_text_and_preserves_entities(incident):
    incident["analysis"].update(
        incident_summary=(
            "**最终结论：${APMService:sample} 异常。**\n涉及 **两项** 指标。\n\n"
            "- **影响面分析**：附加说明\n- 因果关系链：附加说明\n- 日志分析：附加说明"
        ),
        incident_root_cause="**合成原因**与**另一原因**",
        incident_handling_suggestions="请检查 **${APMService:sample}**。",
    )
    original = deepcopy(incident)
    result = project_alert_analysis_result(incident, components=["conclusion"], alert_id=ALERT)
    assert incident == original
    assert [field["value"] for field in result["cards"][0]["data"]["fields"]] == [
        {"content": "**最终结论：${APMService:sample} 异常。**\n涉及 **两项** 指标。", "format": "markdown"},
        {"content": "**合成原因**与**另一原因**", "format": "markdown"},
        {"content": "请检查 **${APMService:sample}**。", "format": "markdown"},
        "关联故障 #2 的已有分析，结论适用于整个故障。",
    ]


@pytest.mark.parametrize(
    "text",
    [
        "普通结论 - 补充说明\n- 第一点\n- 第二点",
        "最终结论：请核查以下两点\n- 指标变化\n- 采样时间",
        "最终结论：\n- 影响面分析：第一点\n- 告警详情：第二点",
        "**最终结论：**\n- **影响面分析**：第一点\n- 告警详情：第二点",
        "普通段落。\n" * 300,
        r"2**3**4 与 `**字面量**`、${APMService:a**b**}、\**转义\** 和 **未闭合",
    ],
)
def test_incident_conclusion_preserves_unstructured_text(incident, text):
    incident["analysis"]["incident_summary"] = text
    result = project_alert_analysis_result(incident, components=["conclusion"], alert_id=ALERT)
    assert result["cards"][0]["data"]["fields"][0]["value"] == {"content": text.strip(), "format": "markdown"}


def test_incident_conclusion_deduplicates_after_cleaning(incident):
    incident["analysis"]["incident_root_cause"] = "**合成结论**"
    result = project_alert_analysis_result(incident, components=["conclusion"], alert_id=ALERT)
    assert [field["label"] for field in result["cards"][0]["data"]["fields"]] == [
        "故障结论：",
        "处理建议：",
        "数据范围：",
    ]


@pytest.fixture
def shared_incident(incident):
    tools = incident["analysis"]["tool_call_results"]
    for key in ("trace_analysis", "logs_analysis"):
        tools[key]["evidence_scope"] = "incident"
    return incident


@pytest.mark.parametrize("existing", [False, True])
def test_shared_incident_panels_keep_evidence_and_label_scope_once(shared_incident, existing):
    analysis = shared_incident["analysis"]
    notice = "来自关联故障 2 的共享分析结果。"
    analysis.update(
        trace_summary=notice if existing else None, logs_summary="合成摘要。" + (notice if existing else "")
    )
    permission = Mock(return_value="granted")
    result = project_alert_analysis_result(
        shared_incident, components=["trace", "log"], alert_id=ALERT, resource_permission=permission
    )
    assert permission.call_args_list == [
        call("search_spans", {"app_name": "app-a"}),
        call("search_logs", {"index_set_id": 1}),
    ]
    trace, log = result["cards"]
    assert trace["data"]["items"] == [{"id": "trace-1", "appName": "app-a", "pattern": "trace-only"}]
    assert log["data"]["items"] == [{"id": "log-1", "pattern": "log-only"}]
    for card in (trace, log):
        summary = card["data"]["summary"]
        assert summary["format"] == "markdown"
        assert summary["content"].count("共享") == 1
        assert (notice if existing else "来自关联故障 #2 的共享分析证据。") in summary["content"]
    assert "合成摘要。" in log["data"]["summary"]["content"]


def test_independent_report_never_adds_incident_scope_from_panel_flag(shared_incident):
    shared_incident["source"] = {"type": "alert_analysis"}
    result = project_alert_analysis_result(
        shared_incident, components=["trace", "log"], alert_id=ALERT, resource_permission=Mock(return_value="granted")
    )
    assert [card["data"]["summary"] for card in result["cards"]] == [
        {"content": "T", "format": "markdown"},
        {"content": "L", "format": "markdown"},
    ]


def test_incident_report_with_only_dimensions_and_conclusion(incident):
    tools = incident["analysis"]["tool_call_results"]
    incident["analysis"]["tool_call_results"] = {"alerts_analysis": tools["alerts_analysis"]}
    permission = Mock()
    result = project_alert_analysis_result(
        incident, components=["report"], alert_id=ALERT, resource_permission=permission
    )
    assert result["status"] == "ready"
    assert [c["card_type"] for c in result["cards"]] == ["alert_conclusion", "alert_dimension"]
    assert result["missing_panels"] == ["trace", "log", "event"]
    assert not result.get("panel_errors")
    permission.assert_not_called()


@pytest.mark.parametrize("components", [["conclusion"], ["event", "log", "trace", "dimension"]])
def test_incident_projects_only_requested_panels_without_empty_summaries(incident, components):
    incident["analysis"].update(logs_summary=" ", trace_summary=None, events_summary=[])
    permission = Mock(return_value="granted")
    result = project_alert_analysis_result(
        incident, components=components, alert_id=ALERT, resource_permission=permission
    )
    assert [c["card_type"] for c in result["cards"]] == [f"alert_{name}" for name in components]
    assert not result["missing_panels"] and all("summary" not in c["data"] for c in result["cards"])
    if components == ["conclusion"]:
        permission.assert_not_called()


@pytest.mark.parametrize("conflict", [False, True])
def test_incident_panels_require_unambiguous_resources(shared_incident, conflict):
    tools = shared_incident["analysis"]["tool_call_results"]
    if conflict:
        tools["trace_analysis"]["app_name"] = "app-b"
        tools["logs_analysis"]["index_set_id"] = 2
    else:
        del tools["trace_analysis"]["trace_messages_analysis"][0]["app_name"]
        del tools["logs_analysis"]["logs_from_alerts"][0]["index_set_id"]
    permission = Mock(return_value="granted")
    result = project_alert_analysis_result(
        shared_incident, components=["trace", "log"], alert_id=ALERT, resource_permission=permission
    )
    assert not result["cards"] and result["missing_panels"] == ["trace", "log"]
    assert "trace-only" not in str(result) and "log-only" not in str(result)
    permission.assert_not_called()


@pytest.mark.parametrize(
    "panel,decision,hint",
    [
        ("trace", "permission_denied", "无权"),
        ("log", "authorization_unavailable", "无法核实"),
        ("log", "unsupported_log_index_set", "不支持"),
        ("trace", None, "无法核实"),
    ],
)
@pytest.mark.parametrize("partial", [True, False])
def test_incident_panel_failure_never_exposes_data_or_triggers_raw_lookup(
    shared_incident, panel, decision, hint, partial
):
    analysis = shared_incident["analysis"]
    analysis.update(trace_summary="hidden", logs_summary="hidden")
    if not partial:
        for key in ("incident_summary", "incident_root_cause", "incident_handling_suggestions"):
            del analysis[key]
    components = ["conclusion", panel]
    result = project_alert_analysis_result(
        shared_incident,
        components=components,
        alert_id=ALERT,
        resource_permission=Mock(return_value=decision) if decision else None,
    )
    error = decision or "authorization_unavailable"
    assert result["panel_errors"] == {panel: error} and hint in result["hint"]
    assert "hidden" not in str(result) and "-only" not in str(result) and "app-a" not in str(result)
    assert "共享" not in str(result)
    if partial:
        assert result["status"] == "ready" and result["missing_panels"] == []
        assert [c["card_type"] for c in result["cards"]] == ["alert_conclusion"]
        assert f"{panel}_count" not in result["summary"]
    else:
        assert result["status"] == error and not result["cards"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", "2.0"),
        ("is_mock", True),
        ("is_mock", 0),
        ("reuse_incident", 1),
        ("reuse_incident", False),
        ("mode", True),
        ("mode", 2),
        ("incident_id", "0"),
        ("workspace_version_id", True),
        ("workspace_version_id", 0),
        ("workspace_version_id", "1"),
    ],
)
def test_incident_invalid_contract_never_projects_panels(incident, field, value):
    target = incident if field in {"schema_version", "is_mock"} else incident["source"]
    target[field] = value
    permission = Mock(return_value="granted")
    result = project_alert_analysis_result(
        incident, components=["report"], alert_id=ALERT, resource_permission=permission
    )
    assert result["status"] == "alert_analysis_upstream_error" and not result.get("cards")
    permission.assert_not_called()


def test_unsolicited_incident_panel_is_rejected_before_resource_lookup(fetch, incident):
    fetch.return_value = incident
    permission = Mock(return_value="granted")
    result = _fetch_standalone_alert_analysis(
        alert_id=ALERT, bk_biz_id=7, components=["trace"], username="reader", resource_permission=permission
    )
    assert "include_incident" not in fetch.call_args.kwargs
    assert result["status"] == "alert_analysis_upstream_error" and "trace-only" not in str(result)
    permission.assert_not_called()


@pytest.mark.parametrize("denied", [False, True])
def test_incident_direct_report_never_supplements_denied_panels(
    fetch, shared_incident, authorized_alert, monkeypatch, denied
):
    if denied:
        tools = shared_incident["analysis"]["tool_call_results"]
        shared_incident["analysis"] = {"tool_call_results": {"logs_analysis": tools["logs_analysis"]}}
        monkeypatch.setattr(
            permissions, "session_permission_state", Mock(side_effect=[{"authorized": True}, PermissionDenied()])
        )
    fetch.return_value = shared_incident
    collector = TurnPublicationCollector(**SCOPE, tenant_id="tenant")
    tool = next(t for t in build_generative_ui_tools(collector) if t.name == "publish_alert_diagnosis")
    reads = Mock(side_effect=AssertionError("unexpected live read"))
    args = {"alert_id": ALERT, "components": ["report"]}
    events = list(diagnosis_events(tool, args, f"分析告警{ALERT}", None, observations=reads, collector=collector))
    reads.assert_not_called()
    fetch.assert_called_once()
    if denied:
        assert not collector.refs and "log-only" not in str(events)
        assert "无权" in events[-1]["content"] and "日志索引集" in events[-1]["content"]
        return
    authorized_alert.assert_called_once_with("request", 7, ("view_business_v2",))
    assert len(collector.refs) == 5 and "整个故障" in events[-1]["content"]
    assert "trace-only" in str(collector.fences) and "log-only" in str(collector.fences)
    assert str(collector.fences).count("来自关联故障 #2 的共享分析证据。") == 2


def test_sub_panel_summaries_preserve_raw_entity_tokens_and_bold_and_map_event_groups(incident):
    from ai_agent.services.alert_diagnosis_cards import project_diagnosis_panels

    raw_dim = "异常集中在 ${BcsCluster:BCS-K8S-00001}，命中 **3** 个组合。"
    raw_trace = "调用拓扑显示 ${APMService:order-svc} 依赖 ${APMService:query-svc}，共 **46** 次，分散在 **6** 个 Pod。"
    raw_log = "在 ${BcsPod:order-svc-0} 发现 **12** 条错误日志。"
    raw_event = "关联 ${BcsWorkload:Deployment:order-svc} 变更 **2** 次。"
    incident["analysis"].update(
        dimension_summary=f" {raw_dim} ",
        trace_summary=f" {raw_trace} ",
        logs_summary=f" {raw_log} ",
        events_summary=f" {raw_event} ",
    )
    incident["analysis"]["tool_call_results"]["events_analysis"] = {
        "k8s_warning_events": {"items": [{"title": "BackOff", "reason": "restarting"}], "total": 3},
        "incident_ticket_events": {"items": [{"title": "变更单"}], "total": 1},
    }
    projected = project_alert_analysis_result(
        incident,
        components=["report"],
        alert_id=ALERT,
        resource_permission=Mock(return_value="granted"),
    )
    by_type = {c["card_type"]: c["data"] for c in projected["cards"]}
    assert by_type["alert_dimension"]["summary"] == {"content": raw_dim, "format": "markdown"}
    assert by_type["alert_trace"]["summary"] == {"content": raw_trace, "format": "markdown"}
    assert by_type["alert_log"]["summary"] == {"content": raw_log, "format": "markdown"}
    assert by_type["alert_event"]["summary"] == {"content": raw_event, "format": "markdown"}
    groups = by_type["alert_event"]["groups"]
    assert [(g["id"], g["title"], g.get("source")) for g in groups] == [
        ("k8s_warning_events", "Kubernetes 警告事件", "bcs"),
        ("incident_ticket_events", "ITSM 变更与工单事件", "itsm"),
    ]
    for card in projected["cards"]:
        validate_ui_spec(build_card_spec(card["card_type"], card["data"], block_id="test"))

    legacy = project_diagnosis_panels(
        {
            "incident_diagnosis": {
                "sub_panels": {
                    "anomaly_analysis": {
                        "is_show": True,
                        "individual_summary": f" {raw_dim} ",
                        "content": {"dimension_drill": [{"dimensions": {"k": "v"}}]},
                    },
                    "trace_analysis": {
                        "is_show": True,
                        "individual_summary": f" {raw_trace} ",
                        "content": [{"app_name": "app-a", "pattern": "trace-only"}],
                    },
                    "log_analysis": {
                        "is_show": True,
                        "individual_summary": f" {raw_log} ",
                        "content": [{"index_set_id": 1, "pattern": "log-only"}],
                    },
                    "event_analysis": {
                        "is_show": True,
                        "individual_summary": f" {raw_event} ",
                        "content": {"k8s_warning_events": [{"title": "BackOff"}]},
                    },
                }
            }
        },
        components=["report"],
        alert_id=ALERT,
    )
    legacy_by_type = {c["card_type"]: c["data"] for c in legacy["cards"]}
    assert legacy_by_type["alert_dimension"]["summary"] == {"content": raw_dim, "format": "markdown"}
    assert legacy_by_type["alert_trace"]["summary"] == {"content": raw_trace, "format": "markdown"}
    assert legacy_by_type["alert_log"]["summary"] == {"content": raw_log, "format": "markdown"}
    assert legacy_by_type["alert_event"]["summary"] == {"content": raw_event, "format": "markdown"}
    for card in legacy["cards"]:
        validate_ui_spec(build_card_spec(card["card_type"], card["data"], block_id="test-legacy"))


def test_markdown_summary_and_conclusion_boundaries_and_backward_compat(authorized_alert):
    from ai_agent.services.alert_diagnosis_cards import (
        _markdown_text_value,
        normalize_alert_conclusion_data,
        project_diagnosis_panels,
    )
    from ai_agent.services.card_interactions import decorate_trusted_card_data

    # 1. Idempotent wrapping & rejection of untrusted action keys or empty inputs
    wrapped = _markdown_text_value("  命中 **46** 次 `${APMService:demo-svc}`  ")
    assert wrapped == {"content": "命中 **46** 次 `${APMService:demo-svc}`", "format": "markdown"}
    assert _markdown_text_value(wrapped) == wrapped
    for invalid in (
        None,
        "",
        "   ",
        [],
        {"content": "   ", "format": "markdown"},
        {"content": "ok", "format": "html"},
        {"content": "ok", "format": []},
        {"content": "ok", "format": {}},
        {"content": "ok", "format": 1},
        {"content": "ok", "format": True},
        {"content": "ok", "interaction": {"type": "link", "target": "https://evil.example.test"}},
    ):
        assert _markdown_text_value(invalid) is None

    # 2. Standalone alert_analysis + normalize_alert_conclusion_data + legacy conclusion markdown vs metadata boundary
    standalone = project_alert_analysis_result(
        {
            "status": "succeeded",
            "is_mock": True,
            "analysis": {
                "alert_summary": {
                    "alert_cause_reason": "主调 **${APMService:gateway-svc}** 请求超时",
                    "alert_impact_severity": "影响 **2** 个可用区",
                },
                "handling_suggestions": ["扩容 `gateway-svc` 实例", "检查下游 **连接池**"],
                "dimension_summary": {"content": "injected", "interaction": {"type": "none"}},
                "alerts_summary": "回退维度摘要 **3** 组",
                "tool_call_results": {
                    "alerts_analysis": {"dimension_drill": [{"dimensions": {"service": "gateway-svc"}}]},
                },
            },
        },
        components=["report"],
        alert_id=ALERT,
    )
    conc_card, dim_card = standalone["cards"]
    assert conc_card["data"]["fields"] == [
        {
            "label": "告警原因：",
            "value": {"content": "主调 **${APMService:gateway-svc}** 请求超时", "format": "markdown"},
            "panel": "summary",
        },
        {
            "label": "影响程度：",
            "value": {"content": "影响 **2** 个可用区", "format": "markdown"},
            "panel": "summary",
        },
        {
            "label": "处理建议：",
            "value": {"content": "1. 扩容 `gateway-svc` 实例\n2. 检查下游 **连接池**", "format": "markdown"},
            "panel": "suggestion",
        },
        {"label": "数据来源：", "value": "测试数据（仅用于联调展示核对，请勿据此执行线上操作）"},
    ]
    assert dim_card["data"]["summary"] == {"content": "回退维度摘要 **3** 组", "format": "markdown"}
    assert standalone["summary"]["conclusion"] == "主调 **${APMService:gateway-svc}** 请求超时"

    rt_conc = normalize_alert_conclusion_data(
        assessment="峰值达到 **98%**",
        impact="影响 `order-svc`",
        suggestions=["限流 **非核心** 接口"],
        source_label="实时核验",
        extra_fields=[{"label": "补充观察", "value": "重试率 **+15%**"}],
    )
    assert rt_conc["fields"][0]["value"] == {"content": "峰值达到 **98%**", "format": "markdown"}
    assert rt_conc["fields"][1]["value"] == {"content": "影响 `order-svc`", "format": "markdown"}
    assert rt_conc["fields"][2]["value"] == {"content": "1. 限流 **非核心** 接口", "format": "markdown"}
    assert rt_conc["fields"][3]["value"] == "实时核验"
    assert rt_conc["fields"][4] == {
        "label": "补充观察：",
        "value": {"content": "重试率 **+15%**", "format": "markdown"},
    }

    legacy_conc = project_diagnosis_panels(
        {
            "incident_diagnosis": {
                "sub_panels": {
                    "summary": {
                        "status": "finished",
                        "content": {"reason": "下游 **存储** 超时", "suggestion": "核查 `pool_size`"},
                    }
                }
            }
        },
        components=["conclusion"],
        alert_id=ALERT,
    )
    assert legacy_conc["cards"][0]["data"]["fields"] == [
        {"label": "告警原因：", "value": {"content": "下游 **存储** 超时", "format": "markdown"}, "panel": "reason"},
        {"label": "处理建议：", "value": {"content": "核查 `pool_size`", "format": "markdown"}, "panel": "suggestion"},
        {"label": "数据范围：", "value": "来自已有告警诊断"},
    ]

    # 3. Interactions & schema validation across both prefixes, plus legacy plain-string replay compatibility
    decorated_rt = decorate_trusted_card_data("alert_conclusion", rt_conc, bk_biz_id=7, source_alert_id=ALERT)
    assert decorated_rt["fields"][0]["value"]["format"] == "markdown"
    assert decorated_rt["fields"][0]["value"]["addToChat"] is True
    for prefix in ("alert", "whale"):
        validate_ui_spec(build_card_spec("alert_conclusion", decorated_rt, block_id="b-1", prefix=prefix))
        validate_ui_spec(build_card_spec("alert_dimension", dim_card["data"], block_id="b-2", prefix=prefix))

    collector = TurnPublicationCollector(**SCOPE, tenant_id="tenant")
    legacy_ref = collector.publish(
        "alert_trace",
        {"summary": "历史纯文本摘要", "items": [{"id": "t-1", "appName": "demo-app", "pattern": "timeout"}]},
        source_alert_id=ALERT,
    )
    md_ref = collector.publish(
        "alert_log",
        {
            "summary": {"content": "新版 **Markdown** 摘要 `${BcsPod:demo-0}`", "format": "markdown"},
            "items": [{"id": "l-1", "pattern": "error", "logCount": 2}],
        },
        source_alert_id=ALERT,
    )
    collector.bind(assistant_message_id="msg-compat")
    replayed = hydrate_history_records(
        [
            {
                "role": "assistant",
                "content": "分析完成",
                "property": {"extra": {GENERATIVE_UI_EXTRA_KEY: [legacy_ref, md_ref]}},
            }
        ],
        **SCOPE,
    )
    assert '"summary":"历史纯文本摘要"' in replayed[0]["content"]
    assert '"format":"markdown"' in replayed[0]["content"]
    assert "${BcsPod:demo-0}" in replayed[0]["content"]


def test_malformed_non_string_format_omits_optional_summary_without_dropping_valid_cards(fetch):
    from ai_agent.services.alert_diagnosis_cards import project_diagnosis_panels
    from ai_agent.services.card_interactions import decorate_trusted_card_data

    fetch.return_value = {
        "schema_version": "1.0",
        "subject": {"type": "alert", "alert_id": ALERT},
        "status": "succeeded",
        "is_mock": False,
        "source": {"type": "alert_analysis", "trigger_type": "auto"},
        "analysis": {
            "alert_summary": {
                "alert_cause_reason": "主调服务响应超时",
                "alert_impact_severity": {"content": "畸形布尔格式", "format": True},
            },
            "dimension_summary": {"content": "畸形数组格式", "format": []},
            "trace_summary": {"content": "畸形对象格式", "format": {}},
            "logs_summary": {"content": "畸形数值格式", "format": 123},
            "events_summary": {"content": "畸形嵌套数组", "format": ["markdown"]},
            "tool_call_results": {
                "alerts_analysis": {"dimension_drill": [{"dimensions": {"service": "order-svc"}}]},
                "trace_analysis": {"trace_messages_analysis": [{"app_name": "app-a", "pattern": "timeout"}]},
                "logs_analysis": {"logs_from_alerts": [{"index_set_id": 1, "pattern": "pool exhausted"}]},
                "events_analysis": {"k8s_events": {"items": [{"title": "BackOff"}], "total": 1}},
            },
        },
    }
    result = _fetch_standalone_alert_analysis(
        alert_id=ALERT,
        bk_biz_id=7,
        components=["report"],
        username="reader",
        resource_permission=Mock(return_value="granted"),
    )
    assert result["status"] == "ready"
    assert [c["card_type"] for c in result["cards"]] == [
        "alert_conclusion",
        "alert_dimension",
        "alert_trace",
        "alert_log",
        "alert_event",
    ]
    assert result["cards"][0]["data"]["fields"] == [
        {"label": "告警原因：", "value": {"content": "主调服务响应超时", "format": "markdown"}, "panel": "summary"}
    ]
    for sub_card in result["cards"][1:]:
        assert "summary" not in sub_card["data"]
        decorated = decorate_trusted_card_data(sub_card["card_type"], sub_card["data"], bk_biz_id=7)
        validate_ui_spec(build_card_spec(sub_card["card_type"], decorated, block_id="b-malformed"))

    legacy = project_diagnosis_panels(
        {
            "incident_diagnosis": {
                "sub_panels": {
                    "summary": {
                        "status": "finished",
                        "content": {
                            "reason": "下游连接超时",
                            "impact": {"content": "畸形格式", "format": []},
                        },
                    },
                    "trace_analysis": {
                        "is_show": True,
                        "individual_summary": {"content": "畸形摘要", "format": {}},
                        "content": [{"app_name": "app-a", "pattern": "timeout"}],
                    },
                }
            }
        },
        components=["report"],
        alert_id=ALERT,
    )
    assert legacy["status"] == "ready"
    assert [c["card_type"] for c in legacy["cards"]] == ["alert_conclusion", "alert_trace"]
    assert legacy["cards"][0]["data"]["fields"][0]["value"] == {"content": "下游连接超时", "format": "markdown"}
    assert "summary" not in legacy["cards"][1]["data"]

    decorated_conc = decorate_trusted_card_data(
        "alert_conclusion",
        {"variant": "unlinked", "fields": [{"label": "告警原因：", "value": {"content": "连接超时", "format": []}}]},
        bk_biz_id=7,
    )
    assert "format" not in decorated_conc["fields"][0]["value"]
    validate_ui_spec(build_card_spec("alert_conclusion", decorated_conc, block_id="b-conc-malformed"))

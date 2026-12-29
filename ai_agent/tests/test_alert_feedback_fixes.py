"""Regression tests for AI Whale alert diagnosis feedback fixes (synthetic data only)."""

import asyncio
from contextlib import nullcontext
from copy import deepcopy
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from django.conf import settings
import pytest

from ai_agent.services import observability_tools
from ai_agent.services.agent_trace import trace_footer
from ai_agent.services.agui import ChatRun, normalize_duration_ms, public_tool_call, stream_events
from ai_agent.services.agui_api import frontend_history, prepare_history
from ai_agent.services.agui_history import AguiSessionHistory
from ai_agent.services.alert_diagnosis_cards import (
    _extract_simple_promql_context,
    extract_observability_from_evidence,
    load_and_project_alert_diagnosis,
    normalize_alert_conclusion_data,
    normalize_metric_series_data,
    project_alert_analysis_result,
    summarize_metric_series,
)
from ai_agent.services.card_followup import (
    extract_explicit_trace_id,
    extract_explicit_trace_ids,
    is_trace_drilldown_question,
    resolve_recent_trace_targets,
)
from ai_agent.services.card_interactions import build_trace_hash_link, decorate_trusted_card_data
from ai_agent.services.component_tools import _trace_card, build_component_tools
from ai_agent.services.direct_diagnosis import PANEL_REPLY, REPORT_REPLY, direct_questions
from ai_agent.services.generative_ui import (
    CONTRACT_VERSION,
    GENERATIVE_UI_EXTRA_KEY,
    TurnEvidenceStore,
    TurnPublicationCollector,
    build_card_spec,
    sanitize_card_data,
    validate_ui_spec,
)
from ai_agent.services.hermes_executor import HermesChatExecutor, _prepare_trace_drilldown_runtime
from ai_agent.services.metric_series import normalize_metric_series
from ai_agent.services.tool_presentation import (
    build_generative_ui_tools,
    format_public_tool_arguments,
    format_public_tool_result,
    tool_display_name,
)
from ai_agent.services.trace_summary import annotate_trace_result, compact_trace_result
from kernel_api.unified_mcp import permissions, registry


def _mock_user_scope(monkeypatch, *, username="alice", tenant_id="default", perm_state="granted"):
    monkeypatch.setattr(
        observability_tools,
        "capture_user_context",
        lambda: SimpleNamespace(username=username, tenant_id=tenant_id),
    )
    monkeypatch.setattr(observability_tools, "inprocess_request_scope", lambda *args: nullcontext(SimpleNamespace()))
    monkeypatch.setattr(permissions, "authenticated_session_user", Mock())
    monkeypatch.setattr(permissions, "ensure_session_monitor_business_permission", Mock())
    monkeypatch.setattr(permissions, "session_permission_state", Mock(return_value={"state": perm_state}))
    monkeypatch.setattr(
        registry,
        "get_tool_registry",
        lambda: {"get_alert_info": object(), "get_trace_detail": object()},
    )


def _frame(event, **values):
    return f"data: {json.dumps({'event': event, **values}, ensure_ascii=False)}\n\n"


def _parse_agui(stream):
    return [json.loads(line[5:]) for line in stream if line.startswith("data:")]


def _memory_storage():
    records = []

    def write(*, json, headers):
        data = deepcopy(json)
        data["id"] = len(records) + 1
        records.append(data)
        return {"result": True, "data": data}

    return SimpleNamespace(create_chat_session_content=Mock(side_effect=write), records=records)


# ---------------------------------------------------------------------------
# 1. Trace drilldown detection, target resolution, tool exclusion & mismatch
# ---------------------------------------------------------------------------


def test_trace_drilldown_detection_and_explicit_id():
    tid = "a" * 32
    assert extract_explicit_trace_id(f"请查看 {tid.upper()} 为什么失败") == tid
    assert extract_explicit_trace_id("0" * 32) == ""
    assert extract_explicit_trace_id("short1234") == ""

    for positive in (
        "请结合这条 Trace 线索继续分析。",
        "请详细分析这条 Trace 的报错原因",
        "帮我排查这个 span 为什么失败",
        f"分析 trace {tid} 的错误属性",
        "上面那条调用链耗时最高的是哪个节点",
        "告警 42 的错误 Span 有哪些共同点？",
        "帮我分析告警 42 的错误 Span 有哪些共同点？",
    ):
        assert is_trace_drilldown_question(positive), positive

    for negative in (
        "帮我分析告警 10001",
        "查看告警 10001 的 Trace 分析",
        "这个告警的 Trace 分析",
        "这条告警的 trace 面板",
        "查看告警 10001 的日志分析",
        "最近有哪些告警",
        "",
    ):
        assert not is_trace_drilldown_question(negative), negative


def test_resolve_recent_trace_targets_unique_multiple_missing_and_isolation(monkeypatch):
    _mock_user_scope(monkeypatch)
    tid1 = "a" * 32
    tid2 = "b" * 32
    sid1 = "1" * 16

    collector = TurnPublicationCollector(
        session_code="sess-1", username="alice", bk_biz_id=7, turn_id="turn-1", tenant_id="default"
    )
    ref = collector.publish(
        "alert_trace",
        {
            "items": [
                {
                    "id": "t-1",
                    "appName": "demo-app",
                    "traceId": tid1,
                    "spanId": sid1,
                    "serviceName": "demo-svc",
                    "error": "sensitive-error-body-must-not-be-injected",
                    "pattern": "raw-pattern-must-not-be-injected",
                }
            ]
        },
        source_alert_id="10001",
        query_context={
            "alert_window": {"begin_time": 1700000000, "end_time": 1700000600},
            "trusted_trace_source": "alert_diagnosis",
        },
    )
    collector.bind(assistant_message_id="msg-1")
    last_assistant = {
        "id": "msg-1",
        "role": "assistant",
        "status": "complete",
        "content": "以下是分析结果",
        "property": {"turn_id": "turn-1", "extra": {GENERATIVE_UI_EXTRA_KEY: [ref]}},
    }

    resolved = resolve_recent_trace_targets(last_assistant, session_code="sess-1", username="alice", bk_biz_id=7)
    assert resolved["mode"] == "unique"
    assert resolved["target"] == {"app_name": "demo-app", "trace_id": tid1, "span_id": sid1}
    assert resolved["alert_id"] == "10001"
    assert permissions.session_permission_state.call_args.kwargs["native_only"] is True
    assert "sensitive-error-body" not in json.dumps(resolved)
    assert "raw-pattern" not in json.dumps(resolved)

    # Missing or mismatched assistant_message_id / turn_id must not reuse publication
    assert (
        resolve_recent_trace_targets(
            {**last_assistant, "id": "msg-other"}, session_code="sess-1", username="alice", bk_biz_id=7
        )["mode"]
        == "missing"
    )
    assert (
        resolve_recent_trace_targets(
            {**last_assistant, "property": {**last_assistant["property"], "turn_id": "turn-other"}},
            session_code="sess-1",
            username="alice",
            bk_biz_id=7,
        )["mode"]
        == "missing"
    )
    assert (
        resolve_recent_trace_targets(
            {"role": "assistant", "status": "complete", "property": {"extra": {GENERATIVE_UI_EXTRA_KEY: [ref]}}},
            session_code="sess-1",
            username="alice",
            bk_biz_id=7,
        )["mode"]
        == "missing"
    )

    # Freeform (no trusted_trace_source) and mock publications are never reused
    for bad_qctx in ({}, {"trusted_trace_source": "alert_diagnosis", "is_mock": True}):
        c_bad = TurnPublicationCollector(
            session_code="sess-bad", username="alice", bk_biz_id=7, turn_id="turn-bad", tenant_id="default"
        )
        ref_bad = c_bad.publish(
            "alert_trace",
            {"items": [{"id": "t-1", "appName": "demo-app", "traceId": tid1}]},
            query_context=bad_qctx,
        )
        c_bad.bind(assistant_message_id="msg-bad")
        bad_msg = {
            "id": "msg-bad",
            "role": "assistant",
            "status": "complete",
            "property": {"turn_id": "turn-bad", "extra": {GENERATIVE_UI_EXTRA_KEY: [ref_bad]}},
        }
        assert (
            resolve_recent_trace_targets(bad_msg, session_code="sess-bad", username="alice", bk_biz_id=7)["mode"]
            == "missing"
        )

    # Empty tenant_id is rejected when multi-tenant mode is enabled
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", True, raising=False)
    c_no_tenant = TurnPublicationCollector(session_code="sess-mt", username="alice", bk_biz_id=7, turn_id="t-mt")
    ref_mt = c_no_tenant.publish(
        "alert_trace",
        {"items": [{"id": "t-1", "appName": "demo-app", "traceId": tid1}]},
        query_context={"trusted_trace_source": "alert_diagnosis"},
    )
    c_no_tenant.bind(assistant_message_id="msg-mt")
    mt_msg = {
        "id": "msg-mt",
        "role": "assistant",
        "status": "complete",
        "property": {"turn_id": "t-mt", "extra": {GENERATIVE_UI_EXTRA_KEY: [ref_mt]}},
    }
    assert (
        resolve_recent_trace_targets(mt_msg, session_code="sess-mt", username="alice", bk_biz_id=7)["mode"] == "missing"
    )
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", False, raising=False)

    # APM-sourced trace card re-verifies get_trace_detail IAM with app_name
    c_apm = TurnPublicationCollector(
        session_code="sess-apm", username="alice", bk_biz_id=7, turn_id="t-apm", tenant_id="default"
    )
    ref_apm = c_apm.publish(
        "alert_trace",
        {"items": [{"id": "t-1", "appName": "demo-app", "traceId": tid1}]},
        query_context={"trusted_trace_source": "apm_trace_detail"},
    )
    c_apm.bind(assistant_message_id="msg-apm")
    apm_msg = {
        "id": "msg-apm",
        "role": "assistant",
        "status": "complete",
        "property": {"turn_id": "t-apm", "extra": {GENERATIVE_UI_EXTRA_KEY: [ref_apm]}},
    }
    assert (
        resolve_recent_trace_targets(apm_msg, session_code="sess-apm", username="alice", bk_biz_id=7)["mode"]
        == "unique"
    )
    _mock_user_scope(monkeypatch, perm_state="missing")
    assert (
        resolve_recent_trace_targets(apm_msg, session_code="sess-apm", username="alice", bk_biz_id=7)["mode"]
        == "permission_denied"
    )
    _mock_user_scope(monkeypatch)

    # Unknown historical component ref does not crash resolve_recent_trace_targets
    unknown_msg = {
        "id": "msg-unk",
        "role": "assistant",
        "status": "complete",
        "property": {"extra": {GENERATIVE_UI_EXTRA_KEY: [{"publication_id": "p-1", "component": "legacy.unknown"}]}},
    }
    assert resolve_recent_trace_targets(unknown_msg, session_code="sess-1", username="alice", bk_biz_id=7) is None

    # Cross-session / cross-user / cross-biz / cross-tenant isolation
    assert (
        resolve_recent_trace_targets(last_assistant, session_code="other", username="alice", bk_biz_id=7)["mode"]
        == "missing"
    )
    assert (
        resolve_recent_trace_targets(last_assistant, session_code="sess-1", username="alice", bk_biz_id=9)["mode"]
        == "missing"
    )
    assert (
        resolve_recent_trace_targets(last_assistant, session_code="sess-1", username="bob", bk_biz_id=7)["mode"]
        == "permission_denied"
    )
    _mock_user_scope(monkeypatch, tenant_id="other-tenant")
    assert (
        resolve_recent_trace_targets(last_assistant, session_code="sess-1", username="alice", bk_biz_id=7)["mode"]
        == "missing"
    )
    _mock_user_scope(monkeypatch, perm_state="missing")
    assert (
        resolve_recent_trace_targets(last_assistant, session_code="sess-1", username="alice", bk_biz_id=7)["mode"]
        == "permission_denied"
    )

    # Multiple targets + invalid entry filtering
    _mock_user_scope(monkeypatch)
    collector2 = TurnPublicationCollector(
        session_code="sess-2", username="alice", bk_biz_id=7, turn_id="turn-2", tenant_id="default"
    )
    ref2 = collector2.publish(
        "alert_trace",
        {
            "items": [
                {"id": "t-1", "appName": "demo-app", "traceId": tid1},
                {"id": "t-2", "appName": "demo-app-2", "traceId": tid2},
                {"id": "t-bad", "appName": "../evil", "traceId": tid1},
                {"id": "t-bad2", "appName": "demo-app", "traceId": "not-a-trace"},
            ]
        },
        query_context={"trusted_trace_source": "alert_diagnosis"},
    )
    collector2.bind(assistant_message_id="msg-2")
    multi_assistant = {
        "id": "msg-2",
        "role": "assistant",
        "status": "complete",
        "property": {"turn_id": "turn-2", "extra": {GENERATIVE_UI_EXTRA_KEY: [ref2]}},
    }
    multi = resolve_recent_trace_targets(multi_assistant, session_code="sess-2", username="alice", bk_biz_id=7)
    assert multi["mode"] == "multiple"
    assert [t["trace_id"] for t in multi["targets"]] == [tid1, tid2]

    # prepare_history wires trace_drilldown + trace_drilldown_context
    interface = SimpleNamespace(
        retrieve_owned_chat_session=Mock(),
        iter_chat_session_contents=lambda *args, **kwargs: [
            {"role": "user", "content": "帮我分析告警 10001"},
            last_assistant,
            {"role": "user", "content": "请结合这条 Trace 线索继续分析。", "property": {"turn_id": "t-next"}},
        ],
        api_client=SimpleNamespace(api=object()),
    )
    history, run = prepare_history(interface, session_code="sess-1", username="alice", bk_biz_id=7)
    run.close()
    assert history.trace_drilldown is True
    assert history.trace_drilldown_context["mode"] == "unique"
    assert history.trace_drilldown_context["target"]["trace_id"] == tid1

    # Explicit trace_id filters verified candidates and preserves matching app_name
    interface_explicit = SimpleNamespace(
        retrieve_owned_chat_session=Mock(),
        iter_chat_session_contents=lambda *args, **kwargs: [
            {"role": "user", "content": "帮我分析告警 10001"},
            multi_assistant,
            {"role": "user", "content": f"帮我排查 trace {tid2} 的错误原因", "property": {"turn_id": "t-next2"}},
        ],
        api_client=SimpleNamespace(api=object()),
    )
    h_exp, run_exp = prepare_history(interface_explicit, session_code="sess-2", username="alice", bk_biz_id=7)
    run_exp.close()
    assert h_exp.trace_drilldown is True
    assert h_exp.followup_context is None
    assert h_exp.trace_drilldown_context["mode"] == "unique"
    assert h_exp.trace_drilldown_context["target"]["app_name"] == "demo-app-2"
    assert h_exp.trace_drilldown_context["target"]["trace_id"] == tid2

    # Multi-card message: explicit trace_id picks its OWN card's alert_id/window, not the first card's
    c_multi_alert = TurnPublicationCollector(
        session_code="sess-ma", username="alice", bk_biz_id=7, turn_id="turn-ma", tenant_id="default"
    )
    ref_a1 = c_multi_alert.publish(
        "alert_trace",
        {"items": [{"id": "t-1", "appName": "app-a", "traceId": tid1}]},
        source_alert_id="10001",
        query_context={"trusted_trace_source": "alert_diagnosis", "alert_window": {"begin_time": 100, "end_time": 200}},
    )
    ref_a2 = c_multi_alert.publish(
        "alert_trace",
        {"items": [{"id": "t-2", "appName": "app-b", "traceId": tid2}]},
        source_alert_id="20002",
        query_context={"trusted_trace_source": "alert_diagnosis", "alert_window": {"begin_time": 300, "end_time": 400}},
    )
    c_multi_alert.bind(assistant_message_id="msg-ma")
    ma_msg = {
        "id": "msg-ma",
        "role": "assistant",
        "status": "complete",
        "property": {"turn_id": "turn-ma", "extra": {GENERATIVE_UI_EXTRA_KEY: [ref_a1, ref_a2]}},
    }
    res_a2 = resolve_recent_trace_targets(ma_msg, session_code="sess-ma", username="alice", bk_biz_id=7, trace_id=tid2)
    assert res_a2["mode"] == "unique"
    assert res_a2["target"]["app_name"] == "app-b"
    assert res_a2["alert_id"] == "20002"
    assert res_a2["alert_window"] == {"begin_time": 300, "end_time": 400}

    # Same trace_id across two apps stays multiple (never guesses the first app)
    c_dup_app = TurnPublicationCollector(
        session_code="sess-da", username="alice", bk_biz_id=7, turn_id="turn-da", tenant_id="default"
    )
    ref_da = c_dup_app.publish(
        "alert_trace",
        {
            "items": [
                {"id": "t-1", "appName": "app-a", "traceId": tid1},
                {"id": "t-2", "appName": "app-b", "traceId": tid1},
            ]
        },
        query_context={"trusted_trace_source": "alert_diagnosis"},
    )
    c_dup_app.bind(assistant_message_id="msg-da")
    da_msg = {
        "id": "msg-da",
        "role": "assistant",
        "status": "complete",
        "property": {"turn_id": "turn-da", "extra": {GENERATIVE_UI_EXTRA_KEY: [ref_da]}},
    }
    interface_da = SimpleNamespace(
        retrieve_owned_chat_session=Mock(),
        iter_chat_session_contents=lambda *args, **kwargs: [
            {"role": "user", "content": "查看 trace"},
            da_msg,
            {"role": "user", "content": f"排查 trace {tid1}", "property": {"turn_id": "turn-da-next"}},
        ],
        api_client=SimpleNamespace(api=object()),
    )
    h_da, run_da = prepare_history(interface_da, session_code="sess-da", username="alice", bk_biz_id=7)
    run_da.close()
    assert h_da.trace_drilldown_context["mode"] == "multiple"
    assert len(h_da.trace_drilldown_context["targets"]) == 2
    assert h_da.followup_context is None

    # 4th card in same turn sharing trace_id with 1st card across apps is NOT truncated away
    c_four = TurnPublicationCollector(
        session_code="sess-four", username="alice", bk_biz_id=7, turn_id="turn-four", tenant_id="default"
    )
    refs_four = [
        c_four.publish(
            "alert_trace",
            {"items": [{"id": "t-1", "appName": "app-a", "traceId": tid1}]},
            source_alert_id="10001",
            query_context={"trusted_trace_source": "alert_diagnosis"},
        ),
        c_four.publish(
            "alert_trace",
            {"items": [{"id": "t-2", "appName": "app-x", "traceId": tid2}]},
            query_context={"trusted_trace_source": "alert_diagnosis"},
        ),
        c_four.publish(
            "alert_trace",
            {"items": [{"id": "t-3", "appName": "app-y", "traceId": "c" * 32}]},
            query_context={"trusted_trace_source": "alert_diagnosis"},
        ),
        c_four.publish(
            "alert_trace",
            {"items": [{"id": "t-4", "appName": "app-b", "traceId": tid1}]},
            source_alert_id="20002",
            query_context={"trusted_trace_source": "alert_diagnosis"},
        ),
    ]
    c_four.bind(assistant_message_id="msg-four")
    four_msg = {
        "id": "msg-four",
        "role": "assistant",
        "status": "complete",
        "property": {"turn_id": "turn-four", "extra": {GENERATIVE_UI_EXTRA_KEY: refs_four}},
    }
    res_four = resolve_recent_trace_targets(
        four_msg, session_code="sess-four", username="alice", bk_biz_id=7, trace_id=tid1
    )
    assert res_four["mode"] == "multiple"
    assert {t["app_name"] for t in res_four["targets"]} == {"app-a", "app-b"}
    assert "alert_id" not in res_four


def test_trace_drilldown_excludes_publish_alert_diagnosis_and_injects_prompt(monkeypatch):
    monkeypatch.setitem(sys.modules, "hermes_core", SimpleNamespace(HermesTool=lambda **kw: SimpleNamespace(**kw)))
    _mock_user_scope(monkeypatch)
    collector = TurnPublicationCollector(session_code="sess-1", username="alice", bk_biz_id=7)
    genui_tools = build_generative_ui_tools(collector)
    trace_ctx = {
        "mode": "unique",
        "target": {"app_name": "demo-app", "trace_id": "a" * 32, "span_id": "1" * 16},
        "alert_id": "10001",
    }
    mounted, eff_followup, suffix = _prepare_trace_drilldown_runtime(
        genui_tools,
        None,
        trace_drilldown=True,
        trace_ctx=trace_ctx,
        user_input="请结合这条 Trace 线索继续分析。",
    )
    tool_names = [t.name for t in mounted]
    assert "publish_alert_diagnosis" not in tool_names
    assert "publish_metric_series_card" in tool_names
    assert eff_followup == {
        "app_name": "demo-app",
        "trace_id": "a" * 32,
        "span_id": "1" * 16,
        "alert_id": "10001",
    }
    assert "Trace/Span 下探约束" in suffix
    assert "demo-app" in suffix
    assert "a" * 32 in suffix
    assert "1" * 16 in suffix

    # Explicit different trace_id overrides previous card's trace_id
    other_tid = "c" * 32
    _, eff_override, suffix_override = _prepare_trace_drilldown_runtime(
        genui_tools,
        None,
        trace_drilldown=True,
        trace_ctx=trace_ctx,
        user_input=f"请分析 trace {other_tid}",
    )
    assert eff_override["trace_id"] == other_tid
    assert "a" * 32 not in suffix_override

    # Normal turn still mounts publish_alert_diagnosis
    normal_tools, _, normal_suffix = _prepare_trace_drilldown_runtime(
        genui_tools, None, trace_drilldown=False, trace_ctx=None
    )
    assert "publish_alert_diagnosis" in [t.name for t in normal_tools]
    assert normal_suffix == ""


def test_get_span_detail_flags_trace_id_mismatch(monkeypatch):
    _mock_user_scope(monkeypatch)
    tid_expected = "a" * 32
    tid_actual = "b" * 32
    sid = "1" * 16
    tool_def = SimpleNamespace(
        name="get_span_detail",
        iam_action="view_business_v2",
        read_only=True,
        native_permission=False,
        supports_time_range=False,
        input_schema={
            "type": "object",
            "properties": {"app_name": {"type": "string"}, "span_id": {"type": "string"}},
            "required": ["app_name", "span_id"],
        },
        limits={},
    )
    fake_registry = SimpleNamespace(
        catalog_version="test", get=lambda name: tool_def if name == "get_span_detail" else None
    )
    monkeypatch.setattr(observability_tools, "get_tool_registry", lambda: fake_registry)
    monkeypatch.setattr(
        observability_tools,
        "dispatch_tool",
        lambda name, values: {
            "span_id": sid,
            "trace_id": tid_actual,
            "status": {"code": 2, "message": "upstream timeout"},
        },
    )
    monkeypatch.setattr(observability_tools, "authenticated_session_user", Mock())
    monkeypatch.setattr(
        observability_tools,
        "session_permission_state",
        Mock(
            return_value={
                "authorized": True,
                "state": "granted",
                "authorization_source": "test",
                "matched_action_id": "view_business_v2",
            }
        ),
    )
    monkeypatch.setattr(observability_tools, "log_mcp_event", Mock())
    user_ctx = observability_tools.CapturedUserContext(
        user=SimpleNamespace(username="alice", is_authenticated=True),
        username="alice",
        tenant_id="default",
    )
    session = observability_tools.InlineObservabilitySession(
        user_ctx=user_ctx,
        bk_biz_id=7,
        followup_context={"trace_id": tid_expected},
    )
    monkeypatch.setattr(session, "_get_readonly_tool", lambda name: tool_def)
    res = session.execute_tool({"tool_name": "get_span_detail", "tool_args": {"app_name": "demo-app", "span_id": sid}})
    evidence = res.get("host_evidence") or {}
    assert evidence.get("trace_id_mismatch") is True
    assert evidence["expected_trace_id"] == tid_expected
    assert evidence["actual_trace_id"] == tid_actual
    assert "不能把该 Span 当作目标 Trace 的证据" in evidence["mismatch_hint"]

    # Matching trace_id does not flag mismatch
    session_ok = observability_tools.InlineObservabilitySession(
        user_ctx=user_ctx,
        bk_biz_id=7,
        followup_context={"trace_id": tid_actual},
    )
    monkeypatch.setattr(session_ok, "_get_readonly_tool", lambda name: tool_def)
    res_ok = session_ok.execute_tool(
        {"tool_name": "get_span_detail", "tool_args": {"app_name": "demo-app", "span_id": sid}}
    )
    assert "trace_id_mismatch" not in (res_ok.get("host_evidence") or {})


# ---------------------------------------------------------------------------
# 2. Trace bounded diagnostics & compaction
# ---------------------------------------------------------------------------


def test_trace_diagnostics_extracts_bounded_error_details_and_filters_unsafe_content():
    spans = [
        {
            "span_id": "1" * 16,
            "trace_id": "a" * 32,
            "parent_span_id": "",
            "resource.service.name": "demo-svc",
            "span_name": "GET /query?token=span-url-sec",
            "elapsed_time": 5000,
            "status": {
                "code": 2,
                "message": 'Authorization: Bearer secret-token-123 token="quoted-tok-99" Cookie: sid="abc"; csrf="xyz" failed',
            },
            "events": [
                {
                    "name": "exception",
                    "attributes": {"exception.type": "TimeoutError", "exception.message": "rpc timeout"},
                },
                {"name": "error", "attributes": {"error.message": "SELECT * FROM secret_table"}},
                {"name": "error", "attributes": {"error.message": "storage shard unavailable"}},
                {"name": "error", "attributes": {"error.message": "fourth event capped"}},
            ],
            "attributes": {
                "error.type": "timeout",
                "http.status_code": 504,
                "query-storage-missing": [{"cluster": "demo-cluster", "table_id_list": ["rt_a", "rt_b"]}],
                "datasource": "demo-ds",
                "db.system": "mysql",
                "db.operation": "query",
                "net.peer.name": "seventh-attr-capped",
                "auth_token": "struct-auth-sec",
                "id_token": "struct-id-sec",
                "custom.unlisted": "must-not-appear",
            },
        },
        {
            "span_id": "2" * 16,
            "trace_id": "a" * 32,
            "parent_span_id": "1" * 16,
            "bk_app_name": "other-app",
            "status": {"code": 2, "message": "cross-app-secret"},
        },
        {
            "span_id": "3" * 16,
            "trace_id": "a" * 32,
            "parent_span_id": "1" * 16,
            "status": {"code": 1, "message": "ok-span-not-error"},
            "attributes": {"error.message": "should-not-classify-as-error"},
        },
        {
            "span_id": "4" * 16,
            "trace_id": "a" * 32,
            "parent_span_id": "1" * 16,
            "status.code": 2,
            "status.message": "Traceback (most recent call last): File demo.py",
        },
    ]
    result = annotate_trace_result("get_trace_detail", {"trace_data": spans}, app_name="demo-app")
    summary = result["trace_summary"]
    assert summary["error_count"] == 3
    assert summary["ok_count"] == 1
    assert summary["app_name"] == "demo-app"

    by_id = {row["spanId"]: row for row in summary["error_samples"]}
    first = by_id["1" * 16]
    assert "[REDACTED]" in first["status_message"]
    assert "span-url-sec" not in json.dumps(result)
    assert "struct-auth-sec" not in json.dumps(result)
    assert "struct-id-sec" not in json.dumps(result)
    assert "secret-token-123" not in json.dumps(result)
    assert "quoted-tok-99" not in json.dumps(result)
    assert 'sid="abc"' not in json.dumps(result)
    assert 'csrf="xyz"' not in json.dumps(result)
    assert "abc" not in first["status_message"]
    assert "xyz" not in first["status_message"]
    assert len(first["error_events"]) == 2
    assert "SELECT * FROM" not in json.dumps(first)
    assert "fourth event capped" not in json.dumps(first)
    assert len(first["diagnostic_attributes"]) == 6
    assert "must-not-appear" not in json.dumps(first)
    assert "demo-cluster" in first["diagnostic_attributes"]["query-storage-missing"]

    # Cross-app span diagnostics suppressed in BOTH summary AND raw trace_data; status count still preserved
    assert "status_message" not in by_id["2" * 16]
    assert by_id["2" * 16]["cross_app"] is True
    assert "cross-app-secret" not in json.dumps(result)

    # Even when is_partial=True (summary skipped), raw cross-app spans & secrets are still redacted
    partial_res = annotate_trace_result(
        "get_trace_detail", {"is_partial": True, "trace_data": spans}, app_name="demo-app"
    )
    assert "trace_summary" not in partial_res
    assert "cross-app-secret" not in json.dumps(partial_res)
    assert "quoted-tok-99" not in json.dumps(partial_res)
    assert "csrf=xyz" not in json.dumps(partial_res)
    # _trace_card must never stamp current app_name onto cross-app span
    cross_card = _trace_card(result, app_name="demo-app")
    cross_item = next(it for it in cross_card["data"]["items"] if it.get("spanId") == "2" * 16)
    assert "appName" not in cross_item
    assert "error" not in cross_item
    # Traceback filtered
    assert "status_message" not in by_id["4" * 16]
    # OK span is not in error_samples
    assert "3" * 16 not in by_id


def test_trace_compaction_degrades_diagnostics_gracefully():
    spans = [
        {
            "span_id": f"{i:016x}",
            "trace_id": "a" * 32,
            "parent_span_id": "" if i == 0 else f"{0:016x}",
            "elapsed_time": 1000 + i,
            "status": {"code": 2, "message": f"upstream error detail {i} " + "x" * 120},
            "attributes": {"error.type": "timeout", "datasource": f"ds-{i}"},
        }
        for i in range(6)
    ]
    payload = {
        "tool_name": "get_trace_detail",
        "data": annotate_trace_result("get_trace_detail", {"trace_data": spans}, app_name="demo-app"),
    }
    # Medium budget strips diagnostics while STILL keeping error_samples (before dropping to 0)
    with_diag_size = len(
        json.dumps(
            compact_trace_result(payload, lambda c: len(json.dumps(c, ensure_ascii=False)) <= 2000),
            ensure_ascii=False,
        )
    )
    stripped = compact_trace_result(payload, lambda c: len(json.dumps(c, ensure_ascii=False)) <= with_diag_size - 100)
    assert stripped is not None
    assert stripped["data"]["trace_summary"]["error_count"] == 6
    assert len(stripped["data"]["trace_summary"]["error_samples"]) >= 1
    assert all("status_message" not in s for s in stripped["data"]["trace_summary"]["error_samples"])

    # Tiny budget degrades to counts-only (0 samples)
    counts_only = compact_trace_result(payload, lambda c: len(json.dumps(c, ensure_ascii=False)) <= 500)
    assert counts_only is not None
    assert counts_only["data"]["trace_summary"]["span_count"] == 6
    assert counts_only["data"]["trace_summary"]["error_samples"] == []


# ---------------------------------------------------------------------------
# 3. Stream recovery & empty-answer fallback
# ---------------------------------------------------------------------------


def test_hermes_stream_recovers_final_result_text_after_tool_calls_and_forwards_finish_reason():
    interface = SimpleNamespace(
        app_code="demo",
        app_secret="secret",
        api_client=SimpleNamespace(api=SimpleNamespace(create_chat_session_content=Mock())),
    )
    executor = HermesChatExecutor(interface, "sess-1", "agent-a", "alice", [], Mock())
    agent = Mock()
    agent.stream.return_value = iter(
        [
            SimpleNamespace(type="text_delta", delta="正在查询 Trace 详情..."),
            SimpleNamespace(type="tool_start", tool_call=SimpleNamespace(id="c1", name="execute_tool", arguments={})),
            SimpleNamespace(
                type="tool_end",
                tool_call=SimpleNamespace(
                    id="c1", name="execute_tool", arguments={}, result={"status": "success"}, elapsed_ms=12.6
                ),
            ),
            # No post-tool text_delta, only final result.text!
            SimpleNamespace(
                type="done", result=SimpleNamespace(text="已完成 Trace 下探：根因是下游超时。", finish_reason="stop")
            ),
        ]
    )
    output = list(executor._stream(agent, None, [], "请详细分析这条 Trace"))
    payloads = [json.loads(row[6:]) for row in output if row.startswith("data: {")]
    text_events = [p["content"] for p in payloads if p.get("event") == "text"]
    assert text_events == ["正在查询 Trace 详情...", "已完成 Trace 下探：根因是下游超时。"]
    done_event = next(p for p in payloads if p.get("event") == "done")
    assert done_event["finish_reason"] == "stop"

    # Unknown finish_reason is not forwarded; max_iterations is forwarded
    agent.stream.return_value = iter(
        [
            SimpleNamespace(type="done", result=SimpleNamespace(text="", finish_reason="max_iterations")),
        ]
    )
    payloads2 = [json.loads(row[6:]) for row in executor._stream(agent, None, [], "q") if row.startswith("data: {")]
    assert next(p for p in payloads2 if p.get("event") == "done")["finish_reason"] == "max_iterations"

    agent.stream.return_value = iter(
        [
            SimpleNamespace(type="done", result=SimpleNamespace(text="ok", finish_reason="arbitrary_internal_reason")),
        ]
    )
    payloads3 = [json.loads(row[6:]) for row in executor._stream(agent, None, [], "q") if row.startswith("data: {")]
    assert "finish_reason" not in next(p for p in payloads3 if p.get("event") == "done")


@pytest.mark.parametrize(
    ("trace_drilldown", "finish_reason", "expected_fragment"),
    [
        (True, "stop", "暂时无法继续下探确认具体原因"),
        (False, "max_iterations", "工具调用次数已达上限"),
    ],
)
def test_agui_empty_tail_after_tool_calls_emits_fallback_and_suppresses_publications(
    monkeypatch, trace_drilldown, finish_reason, expected_fragment
):
    monkeypatch.setattr(settings, "AI_AGENT_STREAM_PROTOCOL", "agui", raising=False)
    storage = _memory_storage()
    history = AguiSessionHistory(storage, "sess-1", username="alice", turn_id="t-1")
    history.trace_drilldown = trace_drilldown
    collector = TurnPublicationCollector(session_code="sess-1", username="alice", bk_biz_id=7)
    collector.publish("alert_conclusion", {"variant": "unlinked", "fields": [{"label": "结论：", "value": "旧卡片"}]})

    tool_start = {"id": "c1", "name": "execute_tool", "phase": "start", "arguments": "{}"}
    tool_end = {
        "id": "c1",
        "name": "execute_tool",
        "phase": "end",
        "arguments": "{}",
        "result": '{"status":"success"}',
        "is_error": False,
        "duration": 15,
    }
    chunks = [
        _frame("think", tool_call=tool_start),
        _frame("think", tool_call=tool_end),
        _frame("done", finish_reason=finish_reason, direct_answer=True),
        "data: [DONE]\n\n",
    ]
    run = ChatRun("sess-1", "alice")
    errors = []
    evts = _parse_agui(
        stream_events("sess-1", iter(chunks), history, run, errors.append, generative_ui_collector=collector)
    )
    assert not errors
    assert evts[-1]["type"] == "RUN_FINISHED"
    deltas = "".join(e["delta"] for e in evts if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert expected_fragment in deltas
    assert "generative_ui" not in deltas
    # Persisted assistant message matches fallback and has no bound stale publications
    final_assistant = storage.records[-1]
    assert final_assistant["role"] == "assistant"
    assert expected_fragment in final_assistant["content"]
    extra = (final_assistant.get("property") or {}).get("extra") or {}
    assert GENERATIVE_UI_EXTRA_KEY not in extra
    assert "direct_answer" not in extra


def test_agui_empty_tail_fallback_skips_suggested_alert_remember(monkeypatch):
    from ai_agent.services import alert_followup, alert_recommendations

    monkeypatch.setattr(settings, "AI_AGENT_STREAM_PROTOCOL", "agui", raising=False)
    remembered = []
    monkeypatch.setattr(alert_followup, "remember_alert", lambda *args, **kwargs: remembered.append((args, kwargs)))
    monkeypatch.setattr(alert_recommendations, "verified_queries", lambda *_args, **_kwargs: ["timeline"])

    storage = _memory_storage()
    history = AguiSessionHistory(storage, "sess-1", username="alice", turn_id="t-2")
    history.suggested_alert_id = "17000000001"
    collector = TurnPublicationCollector(session_code="sess-1", username="alice", bk_biz_id=7)
    tool_start = {"id": "c1", "name": "execute_tool", "phase": "start", "arguments": "{}"}
    tool_end = {
        "id": "c1",
        "name": "execute_tool",
        "phase": "end",
        "arguments": "{}",
        "result": '{"status":"success"}',
        "is_error": False,
        "duration": 15,
    }
    chunks = [
        _frame("think", tool_call=tool_start),
        _frame("think", tool_call=tool_end),
        _frame("done", finish_reason="max_iterations"),
        "data: [DONE]\n\n",
    ]
    run = ChatRun("sess-1", "alice")
    errors = []
    _parse_agui(stream_events("sess-1", iter(chunks), history, run, errors.append, generative_ui_collector=collector))
    assert not errors
    assert history.alert_queries == []
    assert remembered == []


# ---------------------------------------------------------------------------
# 4. Tool duration integer ms & tool presentation
# ---------------------------------------------------------------------------


def test_normalize_duration_ms_and_frontend_history_normalization(monkeypatch):
    monkeypatch.setattr(settings, "AI_AGENT_STREAM_PROTOCOL", "agui", raising=False)
    assert normalize_duration_ms(1410.7539999999999) == 1411
    assert type(normalize_duration_ms(1410.7539999999999)) is int
    assert normalize_duration_ms(12.4) == 12
    assert normalize_duration_ms(0) == 0
    assert normalize_duration_ms(-5.2) == 0
    assert normalize_duration_ms(float("nan")) == 0
    assert normalize_duration_ms(float("inf")) == 0
    assert normalize_duration_ms(True) == 0
    assert normalize_duration_ms(None) == 0
    assert normalize_duration_ms(10**400) == 0

    call = SimpleNamespace(
        id="c1",
        name="lookup_permissions",
        arguments={},
        result="{}",
        elapsed_ms=1410.7539999999999,
    )
    pub = public_tool_call(call, "end")
    assert pub["duration"] == 1411 and type(pub["duration"]) is int

    # Historical float duration is normalized on read without mutating source
    raw_history = [
        {
            "role": "tool",
            "content": "{}",
            "additional_kwargs": {"duration": 1410.7539999999999},
            "property": {
                "builtin_property": {
                    "additional_kwargs": {"duration": 1410.7539999999999},
                }
            },
        },
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "function": {"name": "execute_tool", "arguments": "{}"}, "duration": 1410.7539999999999}
            ],
            "property": {
                "builtin_property": {
                    "tool_calls": [
                        {
                            "id": "c1",
                            "function": {"name": "execute_tool", "arguments": "{}"},
                            "duration": 1410.7539999999999,
                        }
                    ]
                }
            },
        },
    ]
    monkeypatch.setitem(
        sys.modules,
        "ai_whale.mcp.sessions",
        SimpleNamespace(authorized_web_turns=lambda _s, _u, _b, _sess, _rec, protected: set(protected)),
    )
    rendered = frontend_history(
        {"result": True, "data": raw_history}, session_code="sess-1", username="alice", bk_biz_id=7
    )
    assert rendered[0]["additional_kwargs"]["duration"] == 1411
    assert rendered[0]["property"]["builtin_property"]["additional_kwargs"]["duration"] == 1411
    assert rendered[1]["tool_calls"][0]["duration"] == 1411
    assert rendered[1]["property"]["builtin_property"]["tool_calls"][0]["duration"] == 1411
    assert raw_history[0]["property"]["builtin_property"]["additional_kwargs"]["duration"] == 1410.7539999999999
    assert raw_history[1]["property"]["builtin_property"]["tool_calls"][0]["duration"] == 1410.7539999999999


def test_tool_display_name_and_public_arg_result_sanitization():
    assert tool_display_name("execute_tool", {"tool_name": "alert_graph_query"}) == "读取告警原图曲线"
    assert tool_display_name("lookup_tool", {"category": "apm"}) == "检索链路追踪工具"
    assert tool_display_name("lookup_tool", {"tool_name": "injected_unknown_name"}) == "检索可用监控工具"
    assert tool_display_name("publish_component", {"component": "alert.metric_series"}) == "发布卡片 · 指标趋势"
    assert tool_display_name("lookup_component", {"component": "alert.trace"}) == "查看组件 · Trace 分析"
    # Unknown component names must fall back safely without raising ValueError
    assert tool_display_name("publish_component", {"component": "unknown.widget"}) == "发布组件"
    assert tool_display_name("lookup_component", {"component": "unknown.widget"}) == "检索可用展示组件"

    big_args = format_public_tool_arguments("execute_tool", {"tool_name": "execute_range_query", "promql": "x" * 3000})
    parsed_args = json.loads(big_args)
    assert isinstance(parsed_args, dict)
    assert len(big_args) <= 2100

    receipt_str, is_err = format_public_tool_result(
        "publish_metric_series_card",
        {
            "__generative_ui_publication__": True,
            "status": "staged",
            "title": "Bearer secret-abc " + "标" * 200,
            "card_count": 1,
            "components": ["alert.metric_series"],
        },
    )
    assert is_err is False
    parsed_receipt = json.loads(receipt_str)
    assert "secret-abc" not in parsed_receipt["title"]
    assert "[REDACTED]" in parsed_receipt["title"]
    assert len(parsed_receipt["title"]) <= 160


# ---------------------------------------------------------------------------
# 5. Metric series projection, PromQL recovery, display rounding
# ---------------------------------------------------------------------------


def test_metric_series_no_by_promql_recovers_alias_dims_window_and_display_rounding():
    raw_series = [
        {
            "alias": "_result_",
            "target": "",
            "dimensions": {},
            "unit": "ms",
            "datapoints": [
                [1.8729280842343967, 1776218400000],
                [20776336.90833333, 1776218460000],
                [0.00012, 1776218520000],
            ],
            "stat": {"max": [1776218460000, 20776336.90833333]},
        }
    ]
    entry = {
        "ref_id": "ev-1",
        "tool_name": "execute_range_query",
        "arguments": {
            "promql": 'avg(custom:2_demo:__default__:req_latency{pod="demo-pod", service="api"})',
        },
        "time_window": {
            "start_local": "2026-04-15T10:00:00+08:00",
            "end_local": "2026-04-15T10:30:00+08:00",
        },
        "data": {"series": raw_series},
    }
    data, meta = extract_observability_from_evidence("metric_series", entry, title="请求耗时")
    assert meta["point_count"] == 3
    result = data["result"]
    assert result["title"] == "请求耗时 (ms) [04-15 10:00~10:30]"
    assert result["dimensions"] == [
        {"key": "pod", "alias": "pod", "value": "demo-pod"},
        {"key": "service", "alias": "service", "value": "api"},
    ]
    assert result["series"][0]["alias"] == "pod=demo-pod, service=api"
    assert result["series"][0]["datapoints"] == [
        [1.8729, 1776218400000],
        [20776336.9083, 1776218460000],
        [0.00012, 1776218520000],
    ]

    # Raw statistics remain completely exact (unrounded)
    stats = summarize_metric_series(raw_series)
    assert stats[0]["min"][0] == 0.00012
    assert stats[0]["max"][0] == 20776336.90833333
    recomputed = normalize_metric_series({"series": raw_series})
    assert recomputed["series"][0]["stat"]["max"] == [1776218460000, 20776336.90833333]
    validate_ui_spec(build_card_spec("metric_series", data))


def test_metric_series_complex_promql_rejected_and_duplicate_alias_disambiguated():
    for complex_q in (
        'sum(metric_a{pod="p1"}) / sum(metric_b{pod="p1"})',
        'avg(metric_a{pod=~"demo-.*"})',
        'avg(metric_a{pod!="canary"})',
        'metric_a{pod="a"} + metric_b{pod="b"}',
        'a-b{pod="test"}',
        'sum without (pod) (metric_a{service="api"})',
        'topk(5, metric_a{pod="a"})',
    ):
        assert _extract_simple_promql_context(complex_q) is None

    # Grouped PromQL (by (...)) does NOT inject filter labels as ungrouped alias/dimensions
    grouped_entry = {
        "ref_id": "ev-grp",
        "tool_name": "execute_range_query",
        "arguments": {"promql": 'sum by (pod) (demo_total{service="api"})'},
        "data": {"series": [{"alias": "_result_", "target": "", "datapoints": [[10, 1776218400000]]}]},
    }
    grp_data, _ = extract_observability_from_evidence("metric_series", grouped_entry, title="分组计数")
    assert grp_data["result"]["dimensions"] == []
    assert grp_data["result"]["series"][0]["alias"] == "demo_total"

    entry = {
        "ref_id": "ev-2",
        "tool_name": "execute_range_query",
        "arguments": {"promql": 'sum(a{pod=~"demo-.*"}) / sum(b{pod="p1"})'},
        "data": {"series": [{"alias": "_result_", "target": "", "datapoints": [[10, 1776218400000]]}]},
    }
    data, _ = extract_observability_from_evidence("metric_series", entry, title="错误比值")
    assert data["result"]["series"][0]["alias"] == "查询结果 1"
    assert data["result"]["dimensions"] == []

    # Segment key collision (literal x_seg1 vs segmented x) yields unique keys
    seg_data, _ = normalize_metric_series_data(
        title="分段去重",
        series=[
            {"key": "x_seg1", "alias": "a", "datapoints": [[1, 1776218400000]]},
            {
                "key": "x",
                "alias": "b",
                "datapoints": [[1, 1776218400000], [None, 1776218460000], [2, 1776218520000]],
            },
        ],
    )
    seg_keys = [s["key"] for s in seg_data["result"]["series"]]
    assert len(seg_keys) == len(set(seg_keys)) == 3

    # Duplicate aliases across multi-series are disambiguated and keys stay unique
    dup_data, _ = normalize_metric_series_data(
        title="多实例对比",
        series=[
            {"key": "dup", "alias": "web", "dimensions": {"pod": "web-1"}, "datapoints": [[1, 1776218400000]]},
            {"key": "dup", "alias": "web", "dimensions": {"pod": "web-2"}, "datapoints": [[2, 1776218400000]]},
        ],
    )
    assert [s["alias"] for s in dup_data["result"]["series"]] == ["web (pod=web-1)", "web (pod=web-2)"]
    assert len({s["key"] for s in dup_data["result"]["series"]}) == 2


def test_metric_series_evidence_first_unit_dimensions_title_and_component_paths(monkeypatch):
    _mock_user_scope(monkeypatch)
    monkeypatch.setitem(sys.modules, "hermes_core", SimpleNamespace(HermesTool=lambda **kw: SimpleNamespace(**kw)))

    # Boundary-safe unit check: "s" must still append to "HTTP status", while existing "（单位 %）" must not duplicate
    d_sec, _ = normalize_metric_series_data(
        title="HTTP status", unit="s", series=[{"alias": "api", "datapoints": [[1, 1776218400000]]}]
    )
    assert d_sec["result"]["title"] == "HTTP status (s)"
    d_pct, _ = normalize_metric_series_data(
        title="告警时段指标趋势（单位 %）", unit="%", series=[{"alias": "api", "datapoints": [[50, 1776218400000]]}]
    )
    assert d_pct["result"]["title"] == "告警时段指标趋势（单位 %）"

    # Explicit unitless evidence ("none"/"short") blocks model-supplied unit fallback
    unitless_entry = {
        "ref_id": "ev-unitless",
        "tool_name": "execute_range_query",
        "data": {"series": [{"alias": "cnt", "unit": "none", "datapoints": [[12, 1776218400000]]}]},
    }
    d_unitless, _ = extract_observability_from_evidence("metric_series", unitless_entry, title="请求数", unit="%")
    assert d_unitless["result"]["title"] == "请求数"

    # Series unit ("ms") takes precedence over wrapper unit ("none")
    series_override_entry = {
        "ref_id": "ev-override",
        "tool_name": "execute_range_query",
        "data": {"unit": "none", "series": [{"alias": "lat", "unit": "ms", "datapoints": [[12, 1776218400000]]}]},
    }
    d_override, _ = extract_observability_from_evidence("metric_series", series_override_entry, title="延迟", unit="%")
    assert d_override["result"]["title"] == "延迟 (ms)"

    # Evidence unit (percentunit -> 比值) overrides conflicting model unit (%), and fabricated dims are dropped
    store = TurnEvidenceStore(session_code="sess-1", username="alice", bk_biz_id=7)
    ref_id = store.record(
        "execute_range_query",
        {"series": [{"alias": "_result_", "unit": "percentunit", "datapoints": [[0.25, 1776218400000]]}]},
        arguments={"promql": 'avg(demo_ratio{pod="demo-pod"})'},
    )
    collector = TurnPublicationCollector(session_code="sess-1", username="alice", bk_biz_id=7, evidence_store=store)
    genui_tools = {t.name: t.handler for t in build_generative_ui_tools(collector)}
    receipt = json.loads(
        asyncio.run(
            genui_tools["publish_metric_series_card"](
                result_ref=ref_id,
                title="错误占比",
                unit="%",
                dimensions=[
                    {"key": "pod", "alias": "容器", "value": "demo-pod"},
                    {"key": "cluster", "alias": "伪造集群", "value": "fake"},
                ],
            )
        )
    )
    assert receipt["status"] == "staged"
    spec_json = collector.fences[-1].split("\n", 1)[1].rsplit("\n```", 1)[0]
    spec = json.loads(spec_json)
    validate_ui_spec(spec)
    res_obj = spec["elements"][spec["root"]]["props"]["data"]["result"]
    assert res_obj["title"] == "错误占比 (比值)"
    assert len(res_obj["dimensions"]) == 1
    assert res_obj["dimensions"][0]["key"] == "pod"
    assert res_obj["dimensions"][0]["alias"] == "容器"
    assert res_obj["dimensions"][0]["addToChat"] is True
    assert res_obj["dimensions"][0]["addToChatPrompt"]["text"]

    # publish_component(alert.metric_series, result_ref=...) preserves verified title/dimensions + decorates
    collector2 = TurnPublicationCollector(session_code="sess-1", username="alice", bk_biz_id=7, evidence_store=store)
    comp_tools = {t.name: t.handler for t in build_component_tools(collector2)}
    comp_receipt = json.loads(
        asyncio.run(
            comp_tools["publish_component"](
                component="alert.metric_series",
                version=CONTRACT_VERSION,
                result_ref=ref_id,
                props={
                    "data": {
                        "result": {
                            "title": "组件错误占比",
                            "dimensions": [{"key": "pod", "alias": "实例", "value": "demo-pod"}],
                        }
                    }
                },
            )
        )
    )
    assert comp_receipt["status"] == "staged"
    comp_spec = json.loads(collector2.fences[-1].split("\n", 1)[1].rsplit("\n```", 1)[0])
    validate_ui_spec(comp_spec)
    comp_res = comp_spec["elements"][comp_spec["root"]]["props"]["data"]["result"]
    assert comp_res["title"] == "组件错误占比 (比值)"
    assert comp_res["dimensions"][0]["alias"] == "实例"
    assert comp_res["dimensions"][0]["addToChat"] is True


# ---------------------------------------------------------------------------
# 6. Card interactions, trace card priority, conclusion wording & legacy compat
# ---------------------------------------------------------------------------


def test_card_interactions_trace_links_add_to_chat_and_schema_validation(monkeypatch):
    tid = "a" * 32
    sid = "1" * 16
    from urllib.parse import parse_qs

    link_span = build_trace_hash_link(app_name="demo-app", trace_id=tid, span_id=sid)
    assert link_span.startswith("#/trace/home?")
    assert "bizId=" not in link_span
    span_iq = json.loads(parse_qs(link_span.split("?", 1)[1])["incident_query"][0])
    assert span_iq == {"type": "spanDetail", "trace_id": tid, "span_id": sid}

    link_trace = build_trace_hash_link(app_name="demo-app", trace_id=tid)
    trace_iq = json.loads(parse_qs(link_trace.split("?", 1)[1])["incident_query"][0])
    assert trace_iq == {"type": "traceDetail", "trace_id": tid, "span_id": ""}

    assert build_trace_hash_link(app_name="../evil", trace_id=tid) == ""
    assert build_trace_hash_link(app_name="demo-app", trace_id="0" * 32) == ""

    trace_data = {
        "items": [
            {
                "id": "t-1",
                "appName": "demo-app",
                "serviceName": "order-svc",
                "traceId": tid,
                "spanId": sid,
                "error": "timeout",
            },
            {"id": "t-bad", "appName": "../bad", "traceId": tid, "spanId": "bad", "error": "x" * 600},
        ]
    }
    decorated = decorate_trusted_card_data("alert_trace", trace_data, is_mock=False)
    fi = decorated["items"][0]["fieldInteractions"]
    assert set(fi.keys()) == {"traceId", "spanId", "appName", "serviceName"}
    assert fi["traceId"]["type"] == "link" and fi["traceId"]["target"].startswith("#/trace/home?")
    assert fi["appName"]["target"] == "#/apm/application?filter-app_name=demo-app"
    assert fi["serviceName"]["target"] == "#/apm/service?filter-app_name=demo-app&filter-service_name=order-svc"
    assert decorated["items"][0]["addToChat"] is True
    assert decorated["items"][0]["addToChatPrompt"]["text"]
    assert tid in decorated["items"][0]["promptAction"]["text"]
    assert "fieldInteractions" not in decorated["items"][1]
    assert "addToChat" not in decorated["items"][1]
    assert "promptAction" not in decorated["items"][1]
    validate_ui_spec(build_card_spec("alert_trace", decorated))

    # Mock report disables real trace navigation links
    mock_decorated = decorate_trusted_card_data("alert_trace", trace_data, is_mock=True)
    assert "fieldInteractions" not in mock_decorated["items"][0]

    # Dimension card with dynamic/special keys sanitizes and validates cleanly
    dim_data = {"items": [{"id": "d-1", "dimensions": {"k8s.pod/name": "web-1", "service": "api"}}]}
    dim_decorated = decorate_trusted_card_data("alert_dimension", dim_data)
    assert dim_decorated["items"][0]["addToChat"] is True
    sanitized_dim = sanitize_card_data(dim_decorated)
    validate_ui_spec(build_card_spec("alert_dimension", sanitized_dim))

    # Freeform publish_component without verified evidence still strips all actions/interactions
    _mock_user_scope(monkeypatch)
    monkeypatch.setitem(sys.modules, "hermes_core", SimpleNamespace(HermesTool=lambda **kw: SimpleNamespace(**kw)))
    collector = TurnPublicationCollector(session_code="sess-1", username="alice", bk_biz_id=7)
    comp_tools = {t.name: t.handler for t in build_component_tools(collector)}
    receipt = json.loads(
        asyncio.run(
            comp_tools["publish_component"](
                component="alert.trace",
                version=CONTRACT_VERSION,
                props={
                    "data": {
                        "items": [
                            {
                                "id": "t-1",
                                "appName": "demo-app",
                                "traceId": tid,
                                "addToChat": True,
                                "addToChatPrompt": {"text": "injected"},
                                "fieldInteractions": {"traceId": {"type": "link", "target": "https://evil.example"}},
                            }
                        ]
                    }
                },
            )
        )
    )
    assert receipt["status"] == "staged"
    assert "evil.example" not in collector.fences[-1]
    assert "addToChatPrompt" not in collector.fences[-1]


def test_component_tools_trace_card_prioritizes_error_samples_and_decorates(monkeypatch):
    _mock_user_scope(monkeypatch)
    monkeypatch.setitem(sys.modules, "hermes_core", SimpleNamespace(HermesTool=lambda **kw: SimpleNamespace(**kw)))
    tid = "a" * 32
    err_sid = "2" * 16
    slow_sid = "3" * 16
    annotated = annotate_trace_result(
        "get_trace_detail",
        {
            "trace_data": [
                {
                    "span_id": "1" * 16,
                    "trace_id": tid,
                    "parent_span_id": "",
                    "elapsed_time": 10000,
                    "status": {"code": 1},
                },
                {
                    "span_id": err_sid,
                    "trace_id": tid,
                    "parent_span_id": "1" * 16,
                    "span_name": "call_db",
                    "elapsed_time": 500,
                    "status": {"code": 2, "message": "connection refused"},
                },
                {
                    "span_id": slow_sid,
                    "trace_id": tid,
                    "parent_span_id": "1" * 16,
                    "span_name": "slow_step",
                    "elapsed_time": 8000,
                    "status": {"code": 1},
                },
            ]
        },
        app_name="demo-app",
    )
    card = _trace_card(annotated)
    assert card["data"]["items"][0]["spanId"] == err_sid
    assert card["data"]["items"][0]["error"] == "connection refused"
    assert "错误 Span 样本" in card["data"]["summary"]

    store = TurnEvidenceStore(session_code="sess-1", username="alice", bk_biz_id=7)
    ref_id = store.record("get_trace_detail", annotated, arguments={"app_name": "demo-app", "trace_id": tid})
    collector = TurnPublicationCollector(session_code="sess-1", username="alice", bk_biz_id=7, evidence_store=store)
    comp_tools = {t.name: t.handler for t in build_component_tools(collector)}
    receipt = json.loads(
        asyncio.run(
            comp_tools["publish_component"](component="alert.trace", version=CONTRACT_VERSION, result_ref=ref_id)
        )
    )
    assert receipt["status"] == "staged"
    spec = json.loads(collector.fences[-1].split("\n", 1)[1].rsplit("\n```", 1)[0])
    validate_ui_spec(spec)
    first_item = spec["elements"][spec["root"]]["props"]["data"]["items"][0]
    assert first_item["fieldInteractions"]["traceId"]["target"].startswith("/?bizId=7#/trace/home?")
    assert first_item["fieldInteractions"]["spanId"]["target"].startswith("/?bizId=7#/trace/home?")
    assert first_item["addToChat"] is True


def test_review_fixes_credential_redaction_prefixed_and_json_strings():
    from ai_agent.services.tool_presentation import sanitize_value

    raw = (
        "bk_app_secret=sec-plain bk_access_token=tok-plain x-api-key: key-hdr x-auth-token=hdr-tok "
        'x-bkapi-authorization: {"bk_app_code": "demo", "bk_app_secret": "sec-json", "bk_access_token": "tok-json"} '
        'payload={"bk_refresh_token": "ref-json", "max_tokens": 128}'
    )
    cleaned = sanitize_value(raw)
    for leaked in ("sec-plain", "tok-plain", "key-hdr", "hdr-tok", "sec-json", "tok-json", "ref-json"):
        assert leaked not in cleaned
    assert "max_tokens" in cleaned and "128" in cleaned


def test_review_fixes_apm_trace_detail_history_replay_rechecks_iam(monkeypatch):
    from ai_agent.services.generative_ui import UNAUTHORIZED_PLACEHOLDER, hydrate_history_records

    monkeypatch.setattr(settings, "AI_WHALE_GENERATIVE_UI_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "ENABLE_MULTI_TENANT_MODE", False, raising=False)
    tid = "a" * 32
    granted = {"allowed": True}
    _mock_user_scope(monkeypatch)
    from kernel_api.unified_mcp import permissions as mcp_permissions

    monkeypatch.setattr(
        mcp_permissions,
        "session_permission_state",
        lambda tool, request, biz_id, tool_args=None, **kw: {
            "state": "granted" if granted["allowed"] else "missing",
            "authorized": granted["allowed"],
        },
    )

    collector = TurnPublicationCollector(
        session_code="sess-apm-hist", username="alice", bk_biz_id=7, turn_id="t-1", tenant_id="default"
    )
    ref = collector.publish(
        "alert_trace",
        {"items": [{"id": "s-1", "appName": "demo-app", "traceId": tid, "error": "private-db-err"}]},
        query_context={"trusted_trace_source": "apm_trace_detail", "app_name": "demo-app"},
    )
    collector.bind(assistant_message_id="msg-apm-1")
    record = {
        "role": "assistant",
        "content": "",
        "property": {"extra": {GENERATIVE_UI_EXTRA_KEY: [ref]}},
    }
    visible = hydrate_history_records([record], session_code="sess-apm-hist", username="alice", bk_biz_id=7)
    assert "private-db-err" in visible[0]["content"]

    granted["allowed"] = False
    hidden = hydrate_history_records([record], session_code="sess-apm-hist", username="alice", bk_biz_id=7)
    assert "private-db-err" not in hidden[0]["content"]
    assert hidden[0]["content"] == UNAUTHORIZED_PLACEHOLDER
    assert "extra" not in hidden[0]["property"]


def test_review_fixes_trace_log_exclusion_cross_alert_and_multi_trace_ids(monkeypatch):
    _mock_user_scope(monkeypatch)
    # 1. Exclude trace_log_alert_id full & short templates from trace drilldown
    assert is_trace_drilldown_question("告警 42 的错误日志能和 Trace 对上吗？") is False
    assert is_trace_drilldown_question("错误日志能和 Trace 对上吗？") is False

    # 2. Extract all unique explicit trace IDs in order
    tid1, tid2 = "a" * 32, "b" * 32
    assert extract_explicit_trace_ids(f"对比 trace {tid1} 和 {tid2} 以及 {tid1.upper()}") == [tid1, tid2]

    # 3. Cross-alert isolation: Alert A's trace card is not reused when asking about Alert B or switching alert context
    c_a = TurnPublicationCollector(
        session_code="sess-xa", username="alice", bk_biz_id=7, turn_id="t-a", tenant_id="default"
    )
    ref_a = c_a.publish(
        "alert_trace",
        {"items": [{"id": "t-1", "appName": "app-a", "traceId": tid1}]},
        source_alert_id="10001",
        query_context={"trusted_trace_source": "alert_diagnosis"},
    )
    c_a.bind(assistant_message_id="msg-a")
    msg_a = {
        "id": "msg-a",
        "role": "assistant",
        "status": "complete",
        "property": {"turn_id": "t-a", "extra": {GENERATIVE_UI_EXTRA_KEY: [ref_a]}},
    }
    iface_b_text = SimpleNamespace(
        retrieve_owned_chat_session=Mock(),
        iter_chat_session_contents=lambda *a, **kw: [
            {"role": "user", "content": "分析告警 10001"},
            msg_a,
            {"role": "user", "content": "告警 20002 的错误 Span 有哪些共同点？", "property": {"turn_id": "t-b"}},
        ],
        api_client=SimpleNamespace(api=object()),
    )
    h_b, r_b = prepare_history(iface_b_text, session_code="sess-xa", username="alice", bk_biz_id=7)
    r_b.close()
    assert h_b.trace_drilldown is True
    assert h_b.trace_drilldown_context == {"mode": "missing"}

    iface_b_ctx = SimpleNamespace(
        retrieve_owned_chat_session=Mock(),
        iter_chat_session_contents=lambda *a, **kw: [
            {"role": "user", "content": "分析告警 10001"},
            msg_a,
            {
                "role": "user",
                "content": "这些错误 Span 有哪些共同点？",
                "property": {"turn_id": "t-c", "extra": {"context": [{"__key": "alert_id", "__value": "20002"}]}},
            },
        ],
        api_client=SimpleNamespace(api=object()),
    )
    h_ctx, r_ctx = prepare_history(iface_b_ctx, session_code="sess-xa", username="alice", bk_biz_id=7)
    r_ctx.close()
    assert h_ctx.trace_drilldown_context == {"mode": "missing"}

    # 4. Multi-trace runtime keeps trace_ids (never pins only the first trace_id)
    mounted, eff_multi, multi_suffix = _prepare_trace_drilldown_runtime(
        [],
        None,
        trace_drilldown=True,
        trace_ctx={
            "mode": "multiple",
            "targets": [{"app_name": "app-a", "trace_id": tid1}],
            "total_targets": 12,
            "truncated": True,
        },
        user_input=f"对比 trace {tid1} 和 {tid2}",
    )
    assert "trace_id" not in eff_multi
    assert eff_multi["trace_ids"] == [tid1, tid2]
    assert "共含 12 条去重样本" in multi_suffix

    # 5. End-to-end dynamic suggested alert + unique Trace card keeps plain_turn=True and preserves alert binding
    from ai_agent.services import alert_followup

    monkeypatch.setattr(
        observability_tools,
        "capture_user_context",
        lambda: SimpleNamespace(username="alice", tenant_id="default", session_code="sess-xa", bk_biz_id=7),
    )
    remember_hist = SimpleNamespace(
        session_code="sess-xa",
        username="alice",
        turn_id="t-a",
        last_assistant_message_id="msg-a",
        direct_alert_id="10001",
        suggested_alert_id=None,
        alert_context=None,
        alert_queries=["trace_samples"],
        user_input="分析告警 10001",
        pending_publications=[ref_a],
    )
    remember_scope = SimpleNamespace(tenant_id="default", username="alice", session_code="sess-xa", bk_biz_id=7)
    alert_followup.remember_alert(remember_hist, remember_scope, "以下是分析结果")
    dyn_question = "错误 Span 有哪些共同点？"
    prev_user_row = {"role": "user", "content": "分析告警 10001", "status": "complete", "property": {"turn_id": "t-a"}}
    prev_assistant_row = {
        "id": "msg-a",
        "role": "assistant",
        "status": "complete",
        "content": "以下是分析结果",
        "property": {
            "turn_id": "t-a",
            "builtin_property": {"message_id": "msg-a"},
            "extra": {GENERATIVE_UI_EXTRA_KEY: [ref_a]},
        },
    }
    binding = alert_followup.confirmed_alert(prev_user_row, prev_assistant_row, remember_scope)
    assert binding is not None and binding[1] == "10001"
    alert_followup.remember_suggestions(binding[0], [dyn_question])
    iface_dyn = SimpleNamespace(
        retrieve_owned_chat_session=Mock(),
        iter_chat_session_contents=lambda *a, **kw: [
            prev_user_row,
            prev_assistant_row,
            {"role": "user", "content": dyn_question, "property": {"turn_id": "t-dyn"}},
        ],
        api_client=SimpleNamespace(api=object()),
    )
    h_dyn, r_dyn = prepare_history(iface_dyn, session_code="sess-xa", username="alice", bk_biz_id=7)
    r_dyn.close()
    assert h_dyn.trace_drilldown is True
    assert h_dyn.followup_context is None  # Keeps plain_turn=True so resolve_suggested_alert runs!
    assert h_dyn.trace_drilldown_context["mode"] == "unique"
    assert alert_followup.resolve_suggested_alert(h_dyn, remember_scope) == "10001"

    _, eff_dyn, _ = _prepare_trace_drilldown_runtime(
        [],
        {"dynamic_alert": True, "alert_id": "10001"},
        trace_drilldown=True,
        trace_ctx={
            "mode": "unique",
            "target": {"app_name": "app-a", "trace_id": tid1},
            "alert_id": "10001",
            "alert_window": {"begin_time": 100, "end_time": 200},
        },
        user_input=dyn_question,
    )
    assert eff_dyn == {
        "dynamic_alert": True,
        "alert_id": "10001",
        "app_name": "app-a",
        "trace_id": tid1,
        "alert_window": {"begin_time": 100, "end_time": 200},
    }
    # Mismatched alert_id trace target is not merged into dynamic alert followup
    _, eff_dyn_mismatch, _ = _prepare_trace_drilldown_runtime(
        [],
        {"dynamic_alert": True, "alert_id": "20002"},
        trace_drilldown=True,
        trace_ctx={"mode": "unique", "target": {"app_name": "app-a", "trace_id": tid1}, "alert_id": "10001"},
        user_input=dyn_question,
    )
    assert eff_dyn_mismatch == {"dynamic_alert": True, "alert_id": "20002"}

    # 6. Up to 10 targets preserved without truncation; >10 reports total_targets & truncated
    c_many = TurnPublicationCollector(
        session_code="sess-many", username="alice", bk_biz_id=7, turn_id="t-many", tenant_id="default"
    )
    items_10 = [{"id": f"i-{i}", "appName": "app-a", "traceId": f"{i + 1:032x}"} for i in range(10)]
    items_2 = [{"id": f"j-{i}", "appName": "app-a", "traceId": f"{i + 11:032x}"} for i in range(2)]
    r1 = c_many.publish("alert_trace", {"items": items_10}, query_context={"trusted_trace_source": "alert_diagnosis"})
    r2 = c_many.publish("alert_trace", {"items": items_2}, query_context={"trusted_trace_source": "alert_diagnosis"})
    c_many.bind(assistant_message_id="msg-many")
    msg_10 = {
        "id": "msg-many",
        "role": "assistant",
        "status": "complete",
        "property": {"turn_id": "t-many", "extra": {GENERATIVE_UI_EXTRA_KEY: [r1]}},
    }
    res_10 = resolve_recent_trace_targets(msg_10, session_code="sess-many", username="alice", bk_biz_id=7)
    assert res_10["mode"] == "multiple" and len(res_10["targets"]) == 10
    assert res_10["total_targets"] == 10 and res_10["truncated"] is False

    msg_12 = {
        "id": "msg-many",
        "role": "assistant",
        "status": "complete",
        "property": {"turn_id": "t-many", "extra": {GENERATIVE_UI_EXTRA_KEY: [r1, r2]}},
    }
    res_12 = resolve_recent_trace_targets(msg_12, session_code="sess-many", username="alice", bk_biz_id=7)
    assert res_12["mode"] == "multiple" and len(res_12["targets"]) == 10
    assert res_12["total_targets"] == 12 and res_12["truncated"] is True


def test_review_fixes_large_compressed_span_detail_and_multi_trace_check(monkeypatch):
    _mock_user_scope(monkeypatch)
    tid1, tid2, tid3 = "a" * 32, "b" * 32, "c" * 32
    sid = "1" * 16
    tool_def = SimpleNamespace(
        name="get_span_detail",
        iam_action="view_business_v2",
        read_only=True,
        native_permission=False,
        supports_time_range=False,
        input_schema={
            "type": "object",
            "properties": {
                "app_name": {"type": "string"},
                "span_id": {"type": "string"},
            },
            "required": ["app_name", "span_id"],
        },
        limits={},
    )
    fake_registry = SimpleNamespace(
        catalog_version="test", get=lambda name: tool_def if name == "get_span_detail" else None
    )
    monkeypatch.setattr(observability_tools, "get_tool_registry", lambda: fake_registry)
    huge_span = {
        "span_id": sid,
        "trace_id": tid3,
        "span_name": "huge_op",
        "elapsed_time": 9000,
        "attributes": {"big_payload": "x" * 30000},
    }
    monkeypatch.setattr(observability_tools, "dispatch_tool", lambda name, args: deepcopy(huge_span))
    monkeypatch.setattr(observability_tools, "authenticated_session_user", Mock())
    monkeypatch.setattr(
        observability_tools,
        "session_permission_state",
        Mock(
            return_value={
                "authorized": True,
                "state": "granted",
                "authorization_source": "test",
                "matched_action_id": "view_business_v2",
            }
        ),
    )
    monkeypatch.setattr(observability_tools, "log_mcp_event", Mock())
    user_ctx = observability_tools.CapturedUserContext(
        user=SimpleNamespace(username="alice", is_authenticated=True),
        username="alice",
        tenant_id="default",
    )

    # Even when _apply_row_keyword_and_cap compresses the large span into trace_summary, mismatch still fires
    session = observability_tools.InlineObservabilitySession(
        user_ctx=user_ctx,
        bk_biz_id=7,
        followup_context={"trace_id": tid1},
    )
    monkeypatch.setattr(session, "_get_readonly_tool", lambda name: tool_def)
    res = session.execute_tool({"tool_name": "get_span_detail", "tool_args": {"app_name": "demo-app", "span_id": sid}})
    assert "trace_summary" in res["data"]
    assert res["host_evidence"]["trace_id_mismatch"] is True
    assert res["host_evidence"]["actual_trace_id"] == tid3
    assert res["host_evidence"]["expected_trace_id"] == tid1

    # Multi-trace followup accepts spans from either tid1 or tid2 and warns only on tid3
    session_multi = observability_tools.InlineObservabilitySession(
        user_ctx=user_ctx,
        bk_biz_id=7,
        followup_context={"trace_ids": [tid1, tid2]},
    )
    monkeypatch.setattr(session_multi, "_get_readonly_tool", lambda name: tool_def)
    res_mismatch = session_multi.execute_tool(
        {"tool_name": "get_span_detail", "tool_args": {"app_name": "demo-app", "span_id": sid}}
    )
    assert res_mismatch["host_evidence"]["trace_id_mismatch"] is True
    assert res_mismatch["host_evidence"]["expected_trace_ids"] == [tid1, tid2]

    monkeypatch.setattr(
        observability_tools, "dispatch_tool", lambda name, args: {**deepcopy(huge_span), "trace_id": tid2}
    )
    res_match = session_multi.execute_tool(
        {"tool_name": "get_span_detail", "tool_args": {"app_name": "demo-app", "span_id": sid}}
    )
    assert "trace_id_mismatch" not in (res_match.get("host_evidence") or {})


def test_review_fixes_multi_biz_trace_link_and_safe_site_url(monkeypatch):
    tid, sid = "a" * 32, "1" * 16
    monkeypatch.setattr(settings, "SITE_URL", "/", raising=False)
    link = build_trace_hash_link(app_name="demo-app", trace_id=tid, span_id=sid, bk_biz_id=42)
    assert link.startswith("/?bizId=42#/trace/home?")

    monkeypatch.setattr(settings, "SITE_URL", "/o/bk_monitorv3/", raising=False)
    sub_link = build_trace_hash_link(app_name="demo-app", trace_id=tid, bk_biz_id=42)
    assert sub_link.startswith("/o/bk_monitorv3/?bizId=42#/trace/home?")

    # Unsafe protocol-relative SITE_URL falls back to safe root "/"
    monkeypatch.setattr(settings, "SITE_URL", "//evil.example/", raising=False)
    safe_link = build_trace_hash_link(app_name="demo-app", trace_id=tid, bk_biz_id=42)
    assert safe_link.startswith("/?bizId=42#/trace/home?")


def test_review_fixes_alert_context_blocks_unbound_apm_card_and_span_map_mismatch(monkeypatch):
    from ai_agent.services.alert_diagnosis_cards import _resolve_metric_unit

    _mock_user_scope(monkeypatch)
    tid_a, tid_b = "a" * 32, "b" * 32
    sid_a, sid_b, sid_shared = "1" * 16, "2" * 16, "3" * 16

    # 1. Page alert_context without explicit alert ID in text must NOT reuse an unbound apm_trace_detail card
    c_apm = TurnPublicationCollector(
        session_code="sess-apm-ctx", username="alice", bk_biz_id=7, turn_id="t-apm", tenant_id="default"
    )
    ref_apm = c_apm.publish(
        "alert_trace",
        {"items": [{"id": "s-1", "appName": "demo-app", "traceId": tid_a, "spanId": sid_a}]},
        query_context={"trusted_trace_source": "apm_trace_detail", "app_name": "demo-app"},
    )
    c_apm.bind(assistant_message_id="msg-apm")
    msg_apm = {
        "id": "msg-apm",
        "role": "assistant",
        "status": "complete",
        "property": {"turn_id": "t-apm", "extra": {GENERATIVE_UI_EXTRA_KEY: [ref_apm]}},
    }
    iface_ctx_only = SimpleNamespace(
        retrieve_owned_chat_session=Mock(),
        iter_chat_session_contents=lambda *a, **kw: [
            {"role": "user", "content": "查一下最近一条 Trace"},
            msg_apm,
            {
                "role": "user",
                "content": "这些错误 Span 有哪些共同点？",
                "property": {"turn_id": "t-alert", "extra": {"context": [{"__key": "alert_id", "__value": "20002"}]}},
            },
        ],
        api_client=SimpleNamespace(api=object()),
    )
    h_ctx, r_ctx = prepare_history(iface_ctx_only, session_code="sess-apm-ctx", username="alice", bk_biz_id=7)
    r_ctx.close()
    assert h_ctx.trace_drilldown is True
    assert h_ctx.trace_drilldown_context == {"mode": "missing"}

    # Explicit trace_id still allows reusing the matching unbound apm_trace_detail card
    iface_explicit = SimpleNamespace(
        retrieve_owned_chat_session=Mock(),
        iter_chat_session_contents=lambda *a, **kw: [
            {"role": "user", "content": "查一下最近一条 Trace"},
            msg_apm,
            {
                "role": "user",
                "content": f"排查 trace {tid_a} 的报错",
                "property": {"turn_id": "t-exp", "extra": {"context": [{"__key": "alert_id", "__value": "20002"}]}},
            },
        ],
        api_client=SimpleNamespace(api=object()),
    )
    h_exp, r_exp = prepare_history(iface_explicit, session_code="sess-apm-ctx", username="alice", bk_biz_id=7)
    r_exp.close()
    assert h_exp.trace_drilldown_context["mode"] == "unique"
    assert h_exp.trace_drilldown_context["target"]["trace_id"] == tid_a

    # 2. Multi-trace runtime builds unique (app_name, span_id) -> trace_id map and skips ambiguous spans
    _, eff_multi, _ = _prepare_trace_drilldown_runtime(
        [],
        None,
        trace_drilldown=True,
        trace_ctx={
            "mode": "multiple",
            "targets": [
                {"app_name": "demo-app", "trace_id": tid_a, "span_ids": [sid_a, sid_shared]},
                {"app_name": "demo-app", "trace_id": tid_b, "span_ids": [sid_b, sid_shared]},
            ],
            "total_targets": 2,
            "truncated": False,
        },
        user_input=f"对比 trace {tid_a} 和 {tid_b}",
    )
    assert eff_multi["span_trace_map"] == {f"demo-app:{sid_a}": tid_a, f"demo-app:{sid_b}": tid_b}
    assert f"demo-app:{sid_shared}" not in eff_multi["span_trace_map"]

    # Querying sid_a (expected tid_a) when downstream returns tid_b flags mismatch even though tid_b is in trace_ids
    tool_def = SimpleNamespace(
        name="get_span_detail",
        iam_action="view_business_v2",
        read_only=True,
        native_permission=False,
        supports_time_range=False,
        input_schema={
            "type": "object",
            "properties": {"app_name": {"type": "string"}, "span_id": {"type": "string"}},
            "required": ["app_name", "span_id"],
        },
        limits={},
    )
    fake_registry = SimpleNamespace(
        catalog_version="test", get=lambda name: tool_def if name == "get_span_detail" else None
    )
    monkeypatch.setattr(observability_tools, "get_tool_registry", lambda: fake_registry)
    monkeypatch.setattr(observability_tools, "authenticated_session_user", Mock())
    monkeypatch.setattr(
        observability_tools,
        "session_permission_state",
        Mock(
            return_value={
                "authorized": True,
                "state": "granted",
                "authorization_source": "test",
                "matched_action_id": "view_business_v2",
            }
        ),
    )
    monkeypatch.setattr(observability_tools, "log_mcp_event", Mock())
    monkeypatch.setattr(
        observability_tools,
        "dispatch_tool",
        lambda name, args: {"span_id": args["span_id"], "trace_id": tid_b, "span_name": "op"},
    )
    user_ctx = observability_tools.CapturedUserContext(
        user=SimpleNamespace(username="alice", is_authenticated=True),
        username="alice",
        tenant_id="default",
    )
    session = observability_tools.InlineObservabilitySession(
        user_ctx=user_ctx,
        bk_biz_id=7,
        followup_context=eff_multi,
    )
    monkeypatch.setattr(session, "_get_readonly_tool", lambda name: tool_def)
    res_mapped_mismatch = session.execute_tool(
        {"tool_name": "get_span_detail", "tool_args": {"app_name": "demo-app", "span_id": sid_a}}
    )
    assert res_mapped_mismatch["host_evidence"]["trace_id_mismatch"] is True
    assert res_mapped_mismatch["host_evidence"]["expected_trace_id"] == tid_a
    assert res_mapped_mismatch["host_evidence"]["actual_trace_id"] == tid_b

    # Ambiguous span_id falls back to set check (tid_b is in trace_ids -> no mismatch)
    res_shared_ok = session.execute_tool(
        {"tool_name": "get_span_detail", "tool_args": {"app_name": "demo-app", "span_id": sid_shared}}
    )
    assert "trace_id_mismatch" not in (res_shared_ok.get("host_evidence") or {})

    # 3. _resolve_metric_unit degrades gracefully when core.unit cannot be imported (minimal CI without six)
    monkeypatch.setitem(sys.modules, "core.unit", None)
    assert _resolve_metric_unit("%", allow_plain_text=True) == "%"
    assert _resolve_metric_unit("percentunit", allow_plain_text=True) == "比值"
    assert _resolve_metric_unit("none", allow_plain_text=True) == ""
    assert _resolve_metric_unit("bad\nunit", allow_plain_text=True) == ""


def test_conclusion_card_removes_internal_source_prepends_problem_and_keeps_legacy_compat(monkeypatch):
    # Real report omits internal BkFara source line; not_found hint omits internal name
    not_found = project_alert_analysis_result({"status": "not_found"}, components=["report"], alert_id="10001")
    assert "BkFara" not in not_found["hint"]

    raw_ready = {
        "schema_version": "1.0",
        "subject": {"type": "alert", "alert_id": "17000000001"},
        "status": "succeeded",
        "is_mock": False,
        "analysis": {
            "alert_summary": {
                "alert_cause_reason": "下游数据库超时",
                "alert_impact_severity": "部分请求失败",
            },
            "handling_suggestions": ["核查数据库连接池"],
        },
    }
    projected = project_alert_analysis_result(raw_ready, components=["report"], alert_id="17000000001")
    fields = projected["cards"][0]["data"]["fields"]
    assert not any("BkFara" in str(f.get("value", "")) for f in fields)
    assert not any(f.get("label") == "数据来源：" for f in fields)

    # Mock report keeps explicit mock warning
    mock_projected = project_alert_analysis_result(
        {**raw_ready, "is_mock": True}, components=["report"], alert_id="17000000001"
    )
    assert any("测试数据" in str(f.get("value", "")) for f in mock_projected["cards"][0]["data"]["fields"])

    # Realtime conclusion card omits default "结论来源：本轮实时查证"
    rt_conc = normalize_alert_conclusion_data(assessment="接口错误率升高")
    assert not any(f.get("label") == "结论来源：" for f in rt_conc["fields"])

    # load_and_project_alert_diagnosis never auto-prepends "告警问题：" on standalone or incident conclusion cards
    fake_doc = SimpleNamespace(
        id="17000000001",
        bk_tenant_id="default",
        event=SimpleNamespace(bk_biz_id=7, target_type="APM-SERVICE"),
        alert_name="接口错误率突增",
        severity=1,
        status="ABNORMAL",
        begin_time=1700000000,
        end_time=None,
        first_anomaly_time=1700000000,
        create_time=1700000000,
        latest_time=1700000300,
        duration="5m",
    )
    monkeypatch.setitem(
        sys.modules,
        "bkmonitor.documents",
        SimpleNamespace(AlertDocument=SimpleNamespace(mget=Mock(return_value=[fake_doc]))),
    )
    monkeypatch.setattr(
        "ai_agent.services.alert_diagnosis_cards._fetch_standalone_alert_analysis",
        Mock(return_value=projected),
    )
    loaded = load_and_project_alert_diagnosis(
        alert_id="17000000001", bk_biz_id=7, components=["report"], tenant_id="default", username="alice"
    )
    loaded_fields = loaded["cards"][0]["data"]["fields"]
    assert not any(str(f.get("label") or "").startswith("告警问题") for f in loaded_fields)
    assert loaded_fields[0] == {
        "label": "告警原因：",
        "value": {"content": "下游数据库超时", "format": "markdown"},
        "panel": "summary",
    }

    incident_projected = project_alert_analysis_result(
        {
            "schema_version": "1.0",
            "status": "succeeded",
            "subject": {"type": "alert", "alert_id": "17000000001"},
            "is_mock": False,
            "source": {
                "type": "incident_analysis",
                "reuse_incident": True,
                "mode": 1,
                "incident_id": "88",
                "workspace_version_id": 2,
            },
            "analysis": {
                "incident_summary": "下游 **存储集群** 抖动",
                "incident_handling_suggestions": "核查存储节点状态",
            },
        },
        components=["report"],
        alert_id="17000000001",
    )
    monkeypatch.setattr(
        "ai_agent.services.alert_diagnosis_cards._fetch_standalone_alert_analysis",
        Mock(return_value=incident_projected),
    )
    inc_loaded = load_and_project_alert_diagnosis(
        alert_id="17000000001", bk_biz_id=7, components=["report"], tenant_id="default", username="alice"
    )
    inc_fields = inc_loaded["cards"][0]["data"]["fields"]
    assert not any(str(f.get("label") or "").startswith("告警问题") for f in inc_fields)
    assert inc_fields[0] == {
        "label": "故障结论：",
        "value": {"content": "下游 **存储集群** 抖动", "format": "markdown"},
    }

    # direct_questions preserves compatibility with both new and legacy prefixes
    for reply in (REPORT_REPLY, "已读取这条告警的独立分析，详情见下方卡片。", "独立报告中展示了 1 组 Trace。"):
        assert direct_questions("分析告警 42", reply, [{"card_type": "alert_conclusion"}])
    for reply in (PANEL_REPLY, "以下是这条告警已有的分析明细。"):
        assert direct_questions("查看告警 42 的 Trace 分析", reply, [{"card_type": "alert_trace"}])

    # Agent trace footer wording clearly distinguishes agent execution trace
    monkeypatch.setattr(settings, "AI_WHALE_TRACE_URL", "", raising=False)
    monkeypatch.setattr(settings, "BK_MONITOR_HOST", "https://monitor.example.test", raising=False)
    monkeypatch.setattr(settings, "AI_WHALE_TRACE_APM_APP_NAME", "demo", raising=False)
    monkeypatch.setattr(settings, "AI_WHALE_TRACE_APM_BIZ_ID", "7", raising=False)
    assert trace_footer("a" * 32).startswith("[查看小鲸执行链路 ↗](https://monitor.example.test/")


def test_resolve_recent_trace_targets_linked_incident_checks_view_business(monkeypatch):
    from rest_framework.exceptions import PermissionDenied

    _mock_user_scope(monkeypatch)
    biz_check = Mock(return_value="view_business_v2")
    monkeypatch.setattr(permissions, "ensure_session_monitor_business_permission", biz_check)
    tid = "c" * 32
    collector = TurnPublicationCollector(
        session_code="sess-inc-trace", username="alice", bk_biz_id=7, turn_id="turn-inc", tenant_id="default"
    )
    ref = collector.publish(
        "alert_trace",
        {"items": [{"id": "t-1", "appName": "demo-app", "traceId": tid}]},
        source_alert_id="10002",
        query_context={"trusted_trace_source": "alert_diagnosis", "requires_incident_view": True},
    )
    collector.bind(assistant_message_id="msg-inc")
    last_assistant = {
        "id": "msg-inc",
        "role": "assistant",
        "status": "complete",
        "property": {"turn_id": "turn-inc", "extra": {GENERATIVE_UI_EXTRA_KEY: [ref]}},
    }

    resolved = resolve_recent_trace_targets(
        last_assistant, session_code="sess-inc-trace", username="alice", bk_biz_id=7
    )
    assert resolved["mode"] == "unique"
    assert resolved["target"] == {"app_name": "demo-app", "trace_id": tid}
    biz_check.assert_called_once()
    assert biz_check.call_args.args[1:] == (7, ("view_business_v2",))

    biz_check.side_effect = PermissionDenied("no view_business_v2")
    denied = resolve_recent_trace_targets(last_assistant, session_code="sess-inc-trace", username="alice", bk_biz_id=7)
    assert denied["mode"] == "permission_denied"


def test_full_diagnosis_and_observability_card_interactions_014(monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    from ai_agent.services.alert_diagnosis_cards import normalize_log_records_data

    monkeypatch.setattr(settings, "SITE_URL", "/monitor", raising=False)
    monkeypatch.setattr(settings, "BKLOGSEARCH_HOST", "https://logs.example.test/", raising=False)
    monkeypatch.setattr(settings, "BK_INCIDENT_SAAS_HOST", "https://incident.example.test/", raising=False)
    from bkm_space import scope as space_scope

    monkeypatch.setattr(space_scope, "bk_biz_id_to_scope_id", lambda biz: f"bkcc_{biz}")

    window = {"begin_time": 1700000000, "end_time": 1700000300}

    # 1. alert_dimension: APM, K8s (with tags. prefix), Host (IPv4 + cloud_id / bk_host_id), Strategy, Alert
    dim_card = decorate_trusted_card_data(
        "alert_dimension",
        {
            "items": [
                {
                    "id": "dim-k8s-apm",
                    "dimensions": {
                        "tags.app_name": "demo-app",
                        "tags.service_name": "order-svc",
                        "bcs_cluster_id": "BCS-K8S-00001",
                        "namespace": "prod-ns",
                        "pod_name": "order-svc-7d8f9-abc",
                        "ip": "127.0.1.10",
                        "bk_cloud_id": "0",
                        "strategy_id": "501",
                        "alert_id": "17000000009",
                        ".unsafe_key": "plain-val",
                    },
                    "alertCount": 4,
                    "score": 0.92,
                }
            ]
        },
        bk_biz_id=7,
        time_window=window,
        source_alert_id="17000000001",
    )
    sanitized_dim = sanitize_card_data(dim_card)
    validate_ui_spec(build_card_spec("alert_dimension", sanitized_dim))
    dim_item = sanitized_dim["items"][0]
    dim_fi = dim_item["fieldInteractions"]
    assert dim_fi["tags.app_name"]["target"].startswith("/monitor/?bizId=7#/apm/application?")
    assert "filter-service_name=order-svc" in dim_fi["tags.service_name"]["target"]
    k8s_pod_url = urlsplit(dim_fi["pod_name"]["target"])
    k8s_route, k8s_qs = k8s_pod_url.fragment.split("?", 1)
    assert k8s_route == "/k8s-new/"
    k8s_params = parse_qs(k8s_qs)
    assert k8s_params["cluster"] == ["BCS-K8S-00001"]
    assert json.loads(k8s_params["filterBy"][0]) == {"namespace": ["prod-ns"], "pod": ["order-svc-7d8f9-abc"]}
    assert "legacyIpv4=127.0.1.10-0" in dim_fi["ip"]["target"]
    assert dim_fi["strategy_id"]["target"] == "/monitor/?bizId=7#/strategy-config/detail/501"
    assert dim_fi["alert_id"]["target"] == "/monitor/?bizId=7#/trace/alarm-center/detail/17000000009"
    assert "字段：.unsafe_key" in dim_item["dimensions"]
    assert dim_item["addToChat"] is True and dim_item["addToChatPrompt"]["text"]
    assert "17000000001" in dim_item["promptAction"]["text"]
    assert not is_trace_drilldown_question(dim_item["promptAction"]["text"])

    # 2. alert_log & log_records: BKLogSearch links + addToChat + safe promptAction
    log_card = decorate_trusted_card_data(
        "alert_log",
        {
            "items": [
                {
                    "id": "log-1",
                    "pattern": "request failed trace_id $UUID code $NUMBER",
                    "sample": "2023-11-14 request failed trace_id 123 code 500",
                    "logCount": 46,
                }
            ]
        },
        bk_biz_id=7,
        time_window=window,
        query_context={"index_set_id": 2048},
        source_alert_id="17000000001",
    )
    validate_ui_spec(build_card_spec("alert_log", log_card))
    log_item = log_card["items"][0]
    assert log_item["fieldInteractions"]["pattern"]["target"].startswith(
        "https://logs.example.test/#/retrieve/2048?bizId=7&addition=%5B%5D&start_time="
    )
    assert "keyword=" not in log_item["fieldInteractions"]["pattern"]["target"]
    assert log_item["fieldInteractions"]["sample"]["target"] == log_item["fieldInteractions"]["pattern"]["target"]
    assert log_item["addToChat"] is True and log_item["addToChatPrompt"]["text"]
    assert not is_trace_drilldown_question(log_item["promptAction"]["text"])

    log_rec_data, _ = normalize_log_records_data(
        match_count=12,
        pattern="level:ERROR AND service:order-svc",
        samples=["2023-11-14 ERROR upstream timeout"],
    )
    log_rec_decorated = decorate_trusted_card_data(
        "log_records",
        log_rec_data,
        bk_biz_id=7,
        time_window=window,
        query_context={"index_set_id": 2048, "query_string": "level:ERROR AND service:order-svc"},
    )
    validate_ui_spec(build_card_spec("log_records", log_rec_decorated))
    assert "keyword=level%3AERROR" in log_rec_decorated["result"]["pattern"]["interaction"]["target"]
    assert log_rec_decorated["result"]["pattern"]["addToChat"] is True
    assert log_rec_decorated["result"]["samples"][0]["interaction"]["target"].startswith(
        "https://logs.example.test/#/retrieve/2048?"
    )

    # 3. alert_event: group promptAction + item addToChat
    evt_card = decorate_trusted_card_data(
        "alert_event",
        {
            "groups": [
                {
                    "id": "k8s_warning_events",
                    "title": "Kubernetes 警告事件",
                    "source": "bcs",
                    "total": 8,
                    "items": [{"id": "ev-1", "title": "BackOff", "eventName": "BackOff", "reason": "restarting"}],
                }
            ]
        },
        bk_biz_id=7,
        source_alert_id="17000000001",
    )
    validate_ui_spec(build_card_spec("alert_event", evt_card))
    grp = evt_card["groups"][0]
    assert "Kubernetes 警告事件这 8 个事件分别是什么？" in grp["promptAction"]["text"]
    assert not is_trace_drilldown_question(grp["promptAction"]["text"])
    assert grp["items"][0]["addToChat"] is True and grp["items"][0]["addToChatPrompt"]["text"]

    # 4. alert_conclusion: linked incident fault link, related alerts link, analysis scope link & addToChat
    conc_card = decorate_trusted_card_data(
        "alert_conclusion",
        {
            "variant": "linked",
            "fields": [
                {"label": "分析范围：", "value": "共 3 条告警，当前告警 17000000001"},
                {
                    "label": "故障结论：",
                    "value": {"content": "下游 **连接池** 耗尽", "format": "markdown"},
                    "panel": "summary",
                },
                {
                    "label": "处理建议：",
                    "value": {"content": "1. 扩容 **连接池**", "format": "markdown"},
                    "panel": "suggestion",
                },
                {"label": "已核验关联告警：", "value": "17000000002、17000000003"},
                {"label": "数据范围：", "value": "关联故障 #88 的已有分析，结论适用于整个故障。"},
            ],
        },
        bk_biz_id=7,
        time_window=window,
        diagnosis_summary={
            "incident_id": "88",
            "workspace_version_id": 3,
            "related_alert_ids": ["17000000002", "17000000003"],
        },
        source_alert_id="17000000001",
    )
    validate_ui_spec(build_card_spec("alert_conclusion", conc_card))
    by_label = {f["label"]: f["value"] for f in conc_card["fields"]}
    assert by_label["分析范围："]["interaction"]["target"] == "/monitor/?bizId=7#/trace/alarm-center/detail/17000000001"
    assert "addToChat" not in by_label["分析范围："] and "format" not in by_label["分析范围："]
    assert by_label["故障结论："]["addToChat"] is True and "interaction" not in by_label["故障结论："]
    assert by_label["故障结论："]["format"] == "markdown"
    assert by_label["处理建议："]["addToChat"] is True and by_label["处理建议："]["format"] == "markdown"
    assert "#/trace/alarm-center?" in by_label["已核验关联告警："]["interaction"]["target"]
    assert (
        by_label["数据范围："]["interaction"]["target"]
        == "https://incident.example.test/bkcc_7/record/fault/88?workspace_version_id=3"
    )
    assert "format" not in by_label["数据范围："]

    # 5. alert_list & event_records per-row field links + forged interaction stripping
    alert_list_decorated = decorate_trusted_card_data(
        "alert_list",
        {
            "result": {
                "alerts": [
                    {
                        "id": "17000000002",
                        "title": "Synthetic Alert",
                        "severity": "fatal",
                        "status": "recovered",
                        "beginTime": 1700000000000,
                        "fields": [
                            {
                                "key": "告警 ID",
                                "value": "17000000002",
                                "interaction": {"type": "link", "target": "https://evil.example"},
                            },
                            {"key": "目标IP", "value": "127.0.1.11"},
                        ],
                    }
                ]
            }
        },
        bk_biz_id=7,
        time_window=window,
    )
    validate_ui_spec(build_card_spec("alert_list", alert_list_decorated))
    row_fields = alert_list_decorated["result"]["alerts"][0]["fields"]
    assert row_fields[0]["interaction"]["target"] == "/monitor/?bizId=7#/trace/alarm-center/detail/17000000002"
    assert "keyword=127.0.1.11" in row_fields[1]["interaction"]["target"]

    evt_rec_decorated = decorate_trusted_card_data(
        "event_records",
        {
            "result": {
                "total": 1,
                "items": [
                    {
                        "id": "ev-1",
                        "eventName": "PodOOMKilled",
                        "time": 1700000050000,
                        "source": {"alias": "Kubernetes/BCS", "type": "BCS"},
                        "fields": [{"key": "目标", "value": "BCS-K8S-00001/prod-ns/Pod/order-svc-0"}],
                    }
                ],
            }
        },
        bk_biz_id=7,
        event_query={"table": "sample.events", "data_source_label": "custom", "data_type_label": "event"},
        time_window=window,
    )
    validate_ui_spec(build_card_spec("event_records", evt_rec_decorated))
    evt_target_link = evt_rec_decorated["result"]["items"][0]["fields"][0]["interaction"]["target"]
    assert evt_target_link.startswith("/monitor/?bizId=7#/k8s-new/?")


def test_restricted_panel_notices_apply_links_cross_space_redaction_and_no_data(monkeypatch):
    from ai_agent.services import direct_diagnosis, tool_presentation
    from ai_agent.services.alert_diagnosis_cards import sanitize_apply_url
    from ai_agent.services.generative_ui import GenerativeUIPublicationStore

    # 1. URL sanitizer strictly allows clean http(s) and blocks non-http(s) / credentials / markup
    assert sanitize_apply_url("https://iam.example.test/apply?id=101") == "https://iam.example.test/apply?id=101"
    assert sanitize_apply_url("http://iam.example.test:8080/apply(1)") == "http://iam.example.test:8080/apply%281%29"
    for bad_url in (
        "",
        None,
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "ftp://iam.example.test/apply",
        "//iam.example.test/apply",
        "https://user:secret@iam.example.test/apply",
        "https://iam.example.test/apply\n[inject](https://evil.example.test)",
        "https://iam.example.test/<script>",
        "https://iam.example.test：443/apply",
        "https://iam.example.test:99999/apply",
    ):
        assert sanitize_apply_url(bad_url) == ""

    # Forged non-http(s) interaction on 受限证据： must be unwrapped to plain read-only text
    sanitized_conc = decorate_trusted_card_data(
        "alert_conclusion",
        {
            "variant": "unlinked",
            "fields": [
                {"label": "告警原因：", "value": "合成存储连接超时", "panel": "summary"},
                {
                    "label": "受限证据：",
                    "value": {
                        "content": "伪造链接测试",
                        "interaction": {"type": "link", "target": "javascript:alert(1)"},
                    },
                },
            ],
        },
        bk_biz_id=101,
        source_alert_id="17000000101",
    )
    validate_ui_spec(build_card_spec("alert_conclusion", sanitized_conc))
    assert sanitized_conc["fields"][1]["value"] == "伪造链接测试"

    monkeypatch.setitem(sys.modules, "hermes_core", SimpleNamespace(HermesTool=lambda **kw: SimpleNamespace(**kw)))
    monkeypatch.setattr(
        observability_tools,
        "capture_user_context",
        lambda: SimpleNamespace(username="synth-reader", tenant_id="default", user=SimpleNamespace()),
    )
    monkeypatch.setattr(observability_tools, "inprocess_request_scope", lambda *args: nullcontext(SimpleNamespace()))
    monkeypatch.setattr(
        registry,
        "get_tool_registry",
        lambda: {
            "get_alert_info": SimpleNamespace(name="get_alert_info", iam_action="using_alarm_mcp", native_only=False),
            "search_logs": SimpleNamespace(name="search_logs", iam_action="using_log_mcp", native_only=False),
            "search_spans": SimpleNamespace(name="search_spans", iam_action="using_apm_mcp", native_only=False),
        },
    )

    alert_doc = SimpleNamespace(
        id="17000000101",
        bk_tenant_id="default",
        alert_name="合成网关延迟告警",
        severity=1,
        status="ABNORMAL",
        begin_time=1700000000,
        end_time=None,
        first_anomaly_time=1700000000,
        create_time=1700000010,
        latest_time=1700000120,
        duration=120,
        event=SimpleNamespace(bk_biz_id=101, target_type="SERVICE"),
    )
    monkeypatch.setitem(
        sys.modules,
        "bkmonitor.documents",
        SimpleNamespace(AlertDocument=SimpleNamespace(mget=lambda **kw: [alert_doc])),
    )

    base_raw = {
        "schema_version": "1.0",
        "is_mock": False,
        "subject": {"type": "alert", "alert_id": "17000000101"},
        "status": "succeeded",
        "analysis_id": "alert-v1-" + "a" * 32,
        "source": {"type": "alert_analysis", "trigger_type": "auto"},
        "analysis": {
            "alert_summary": {
                "alert_cause_reason": "下游订单存储响应缓慢",
                "alert_impact_severity": "订单创建成功率下降",
            },
            "handling_suggestions": "1. 检查下游连接池饱和度",
            "logs_summary": "PRIVATE_LOG_SUMMARY_MUST_NOT_LEAK",
            "trace_summary": "PRIVATE_TRACE_SUMMARY_MUST_NOT_LEAK",
            "tool_call_results": {
                "logs_analysis": {
                    "logs_from_alerts": [
                        {
                            "index_set_id": 9101,
                            "log_count": 24,
                            "pattern": "PRIVATE_LOG_PATTERN_TOKEN",
                            "demo_log": "PRIVATE_LOG_SAMPLE_BODY",
                        },
                        {
                            "index_set_id": 9101,
                            "log_count": 12,
                            "pattern": "PRIVATE_LOG_PATTERN_2",
                            "sample": "PRIVATE_LOG_SAMPLE_2",
                        },
                    ]
                },
                "trace_analysis": {
                    "trace_messages_analysis": [
                        {
                            "app_name": "order-demo",
                            "service_name": "PRIVATE_SVC_NAME",
                            "span_name": "PRIVATE_SPAN_NAME",
                            "trace_id": "f" * 32,
                            "span_id": "e" * 16,
                            "pattern": "PRIVATE_TRACE_PATTERN",
                            "error": "PRIVATE_TRACE_ERROR_BODY",
                            "log_count": 7,
                        }
                    ]
                },
            },
        },
    }
    monkeypatch.setitem(
        sys.modules,
        "core.drf_resource",
        SimpleNamespace(
            api=SimpleNamespace(bk_incident=SimpleNamespace(get_alert_analysis_result=lambda **kw: deepcopy(base_raw)))
        ),
    )

    def _assert_no_private_leak(blob: str):
        for secret in (
            "PRIVATE_LOG_SUMMARY_MUST_NOT_LEAK",
            "PRIVATE_TRACE_SUMMARY_MUST_NOT_LEAK",
            "PRIVATE_LOG_PATTERN",
            "PRIVATE_LOG_SAMPLE",
            "PRIVATE_SVC_NAME",
            "PRIVATE_SPAN_NAME",
            "PRIVATE_TRACE_PATTERN",
            "PRIVATE_TRACE_ERROR_BODY",
            "f" * 32,
            "e" * 16,
            "wrong-legacy-mcp.example.test",
            "using_log_mcp",
            "using_apm_mcp",
        ):
            assert secret not in blob

    # 2. Single restricted panel (log denied with verified index_set_id, trace granted):
    #    conclusion card gets clickable ContentValue link from fallback_permission (never top-level legacy MCP URL!)
    perm_calls = []

    def perm_single_log_denied(tool_def, req, biz, ctx=None, include_apply_guide=False, *, native_only=False):
        perm_calls.append((tool_def.name, include_apply_guide, native_only, ctx))
        if tool_def.name == "get_alert_info":
            return {"state": "granted", "authorized": True, "authorization_source": "native"}
        if tool_def.name == "search_spans":
            return {"state": "granted", "authorized": True, "authorization_source": "native"}
        assert include_apply_guide is True and native_only is True
        return {
            "state": "missing",
            "authorized": False,
            "authorization_source": "none",
            "action_id": "using_log_mcp",
            "apply_url": "https://wrong-legacy-mcp.example.test/apply-log",
            "resource": {"bk_biz_id": "101", "index_set_id": "9101"},
            "fallback_permission": {
                "system_id": "bk_log_search",
                "action_id": "search_log_v2",
                "resource_type": "indices",
                "apply_url": "https://iam.example.test/apply/log-9101",
            },
        }

    monkeypatch.setattr(permissions, "session_permission_state", perm_single_log_denied)
    collector = TurnPublicationCollector(
        session_code="sess-perm-1", username="synth-reader", bk_biz_id=101, turn_id="t-1", tenant_id="default"
    )
    diag_tool = next(t for t in build_generative_ui_tools(collector) if t.name == "publish_alert_diagnosis")
    events = list(
        direct_diagnosis.diagnosis_events(
            diag_tool,
            {"alert_id": "17000000101", "components": ["report"]},
            "帮我分析告警ID为17000000101的告警事件",
            None,
        )
    )
    done_text = events[-1]["content"]
    assert done_text.startswith(REPORT_REPLY)
    assert "日志分析另有 2 类聚类结果（日志索引集 #9101）" in done_text
    assert "search_log_v2" in done_text
    assert "[申请权限](https://iam.example.test/apply/log-9101)" in done_text
    assert [r["card_type"] for r in collector.refs] == ["alert_conclusion", "alert_trace"]
    collector.bind(assistant_message_id="msg-perm-1")
    stored_conc = GenerativeUIPublicationStore.get_authorized(
        collector.refs[0]["publication_id"], session_code="sess-perm-1", username="synth-reader", bk_biz_id=101
    )
    validate_ui_spec(stored_conc["spec"])
    conc_fields = stored_conc["spec"]["elements"][stored_conc["spec"]["root"]]["props"]["data"]["fields"]
    assert conc_fields[-1]["label"] == "受限证据："
    assert conc_fields[-1]["value"] == {
        "content": (
            "日志分析另有 2 类聚类结果（日志索引集 #9101），"
            "当前用户无权查看该日志索引集的分析数据（缺少日志检索（search_log_v2）权限），点击申请权限"
        ),
        "interaction": {"type": "link", "target": "https://iam.example.test/apply/log-9101"},
    }
    assert "addToChat" not in conc_fields[-1]["value"]
    for leak_secret in (
        "PRIVATE_LOG_SUMMARY_MUST_NOT_LEAK",
        "PRIVATE_LOG_PATTERN",
        "PRIVATE_LOG_SAMPLE",
        "wrong-legacy-mcp",
    ):
        assert leak_secret not in json.dumps(stored_conc) + done_text

    # Single-panel query (components=["log"], card_count == 0) also preserves panel_notices & apply link
    single_panel_events = list(
        direct_diagnosis.diagnosis_events(
            diag_tool,
            {"alert_id": "17000000101", "components": ["log"]},
            "查看告警 17000000101 的日志分析",
            None,
        )
    )
    single_panel_text = single_panel_events[-1]["content"]
    assert "日志分析另有 2 类聚类结果（日志索引集 #9101）" in single_panel_text
    assert "[申请权限](https://iam.example.test/apply/log-9101)" in single_panel_text

    # 3. Multiple restricted panels (both trace & log denied):
    #    conclusion card degrades to plain text, prose lists Markdown apply links item-by-item,
    #    and _ok_receipt carries structured panel_notices for freeform LLM turns.
    def perm_both_denied(tool_def, req, biz, ctx=None, include_apply_guide=False, *, native_only=False):
        if tool_def.name == "get_alert_info":
            return {"state": "granted", "authorized": True, "authorization_source": "native"}
        if tool_def.name == "search_spans":
            return {
                "state": "missing",
                "authorized": False,
                "action_id": "using_apm_mcp",
                "apply_url": "https://wrong-legacy-mcp.example.test/apply-apm",
                "resource": {"bk_biz_id": "101"},
                "fallback_permission": {
                    "system_id": "bk_monitorv3",
                    "action_id": "view_apm_application_v2",
                    "resource_type": "apm_application",
                    "apply_url": "https://iam.example.test/apply/trace-order-demo",
                },
            }
        return {
            "state": "missing",
            "authorized": False,
            "action_id": "using_log_mcp",
            "apply_url": "https://wrong-legacy-mcp.example.test/apply-log",
            "resource": {"bk_biz_id": "101", "index_set_id": "9101"},
            "fallback_permission": {
                "system_id": "bk_log_search",
                "action_id": "search_log_v2",
                "resource_type": "indices",
                "apply_url": "https://iam.example.test/apply/log-9101",
            },
        }

    monkeypatch.setattr(permissions, "session_permission_state", perm_both_denied)
    collector_multi = TurnPublicationCollector(
        session_code="sess-perm-2", username="synth-reader", bk_biz_id=101, turn_id="t-2", tenant_id="default"
    )
    diag_tool_multi = next(t for t in build_generative_ui_tools(collector_multi) if t.name == "publish_alert_diagnosis")
    raw_receipt = json.loads(asyncio.run(diag_tool_multi.handler(alert_id="17000000101", components=["report"])))
    assert [n["panel"] for n in raw_receipt["panel_notices"]] == ["trace", "log"]
    assert raw_receipt["panel_notices"][0]["action_id"] == "view_apm_application_v2"
    assert raw_receipt["panel_notices"][0]["resource_label"] == "Trace 应用 order-demo"
    assert raw_receipt["panel_notices"][1]["action_id"] == "search_log_v2"
    assert raw_receipt["panel_notices"][1]["resource_label"] == "日志索引集 #9101"
    multi_reply = direct_diagnosis._reply(raw_receipt, "report")
    assert "\n- Trace 分析另有 1 条调用链线索（Trace 应用 order-demo）" in multi_reply
    assert "[申请权限](https://iam.example.test/apply/trace-order-demo)" in multi_reply
    assert "\n- 日志分析另有 2 类聚类结果（日志索引集 #9101）" in multi_reply
    assert "[申请权限](https://iam.example.test/apply/log-9101)" in multi_reply
    collector_multi.bind(assistant_message_id="msg-perm-2")
    stored_multi = GenerativeUIPublicationStore.get_authorized(
        collector_multi.refs[0]["publication_id"], session_code="sess-perm-2", username="synth-reader", bk_biz_id=101
    )
    validate_ui_spec(stored_multi["spec"])
    multi_fields = stored_multi["spec"]["elements"][stored_multi["spec"]["root"]]["props"]["data"]["fields"]
    assert multi_fields[-1]["label"] == "受限证据："
    assert isinstance(multi_fields[-1]["value"], str)
    _assert_no_private_leak(
        json.dumps(raw_receipt, ensure_ascii=False) + json.dumps(stored_multi, ensure_ascii=False) + multi_reply
    )

    # Freeform LLM system prompt explicitly forbids reporting restricted panels as "no log / no Trace"
    genui_prompt = tool_presentation.build_generative_ui_system_prompt({"publish_alert_diagnosis"})
    assert (
        "panel_notices" in genui_prompt
        and "apply_url" in genui_prompt
        and "严禁将其表述为无日志或无 Trace" in genui_prompt
    )

    # 4. Cross-space invisible resources (PermissionDenied raised during catalog check):
    #    MUST NOT echo unverified index_set_id (9101) or app_name (order-demo)
    from rest_framework.exceptions import PermissionDenied

    def perm_cross_space_invisible(tool_def, req, biz, ctx=None, include_apply_guide=False, *, native_only=False):
        if tool_def.name == "get_alert_info":
            return {"state": "granted", "authorized": True, "authorization_source": "native"}
        raise PermissionDenied("not visible in requested business catalog")

    monkeypatch.setattr(permissions, "session_permission_state", perm_cross_space_invisible)
    collector_xspace = TurnPublicationCollector(
        session_code="sess-perm-3", username="synth-reader", bk_biz_id=101, turn_id="t-3", tenant_id="default"
    )
    diag_tool_xspace = next(
        t for t in build_generative_ui_tools(collector_xspace) if t.name == "publish_alert_diagnosis"
    )
    xspace_receipt = json.loads(asyncio.run(diag_tool_xspace.handler(alert_id="17000000101", components=["report"])))
    xspace_reply = direct_diagnosis._reply(xspace_receipt, "report")
    collector_xspace.bind(assistant_message_id="msg-perm-3")
    stored_xspace = GenerativeUIPublicationStore.get_authorized(
        collector_xspace.refs[0]["publication_id"], session_code="sess-perm-3", username="synth-reader", bk_biz_id=101
    )
    xspace_blob = (
        json.dumps(xspace_receipt, ensure_ascii=False) + json.dumps(stored_xspace, ensure_ascii=False) + xspace_reply
    )
    assert "关联日志索引集" in xspace_reply and "关联 Trace 应用" in xspace_reply
    assert "9101" not in xspace_blob and "order-demo" not in xspace_blob
    _assert_no_private_leak(xspace_blob)

    # 5. True NO_DATA (empty log/trace rows) MUST NOT emit panel_notices, 受限证据：, or false permission warnings
    empty_raw = deepcopy(base_raw)
    empty_raw["analysis"]["logs_summary"] = ""
    empty_raw["analysis"]["trace_summary"] = ""
    empty_raw["analysis"]["tool_call_results"] = {
        "logs_analysis": {"logs_from_alerts": []},
        "trace_analysis": {"trace_messages_analysis": []},
    }
    monkeypatch.setitem(
        sys.modules,
        "core.drf_resource",
        SimpleNamespace(
            api=SimpleNamespace(bk_incident=SimpleNamespace(get_alert_analysis_result=lambda **kw: deepcopy(empty_raw)))
        ),
    )
    collector_empty = TurnPublicationCollector(
        session_code="sess-perm-4", username="synth-reader", bk_biz_id=101, turn_id="t-4", tenant_id="default"
    )
    diag_tool_empty = next(t for t in build_generative_ui_tools(collector_empty) if t.name == "publish_alert_diagnosis")
    empty_receipt = json.loads(asyncio.run(diag_tool_empty.handler(alert_id="17000000101", components=["report"])))
    assert "panel_notices" not in empty_receipt and "panel_errors" not in empty_receipt
    assert "log" in empty_receipt["missing_panels"] and "trace" in empty_receipt["missing_panels"]
    assert direct_diagnosis._reply(empty_receipt, "report") == REPORT_REPLY
    collector_empty.bind(assistant_message_id="msg-perm-4")
    stored_empty = GenerativeUIPublicationStore.get_authorized(
        collector_empty.refs[0]["publication_id"], session_code="sess-perm-4", username="synth-reader", bk_biz_id=101
    )
    empty_labels = [
        f["label"] for f in stored_empty["spec"]["elements"][stored_empty["spec"]["root"]]["props"]["data"]["fields"]
    ]
    assert "受限证据：" not in empty_labels

    # 6. Malformed NFKC / out-of-range-port IAM apply_url in fallback_permission MUST NOT abort projection:
    #    conclusion & authorized trace cards still render, restricted log notice degrades to plain text without link.
    monkeypatch.setitem(
        sys.modules,
        "core.drf_resource",
        SimpleNamespace(
            api=SimpleNamespace(bk_incident=SimpleNamespace(get_alert_analysis_result=lambda **kw: deepcopy(base_raw)))
        ),
    )

    def perm_malformed_nfkc_apply_url(tool_def, req, biz, ctx=None, include_apply_guide=False, *, native_only=False):
        if tool_def.name in {"get_alert_info", "search_spans"}:
            return {"state": "granted", "authorized": True, "authorization_source": "native"}
        return {
            "state": "missing",
            "authorized": False,
            "resource": {"bk_biz_id": "101", "index_set_id": "9101"},
            "fallback_permission": {
                "system_id": "bk_log_search",
                "action_id": "search_log_v2",
                "resource_type": "indices",
                "apply_url": "https://iam.example.test：443/apply",
            },
        }

    monkeypatch.setattr(permissions, "session_permission_state", perm_malformed_nfkc_apply_url)
    collector_malformed = TurnPublicationCollector(
        session_code="sess-perm-5", username="synth-reader", bk_biz_id=101, turn_id="t-5", tenant_id="default"
    )
    diag_tool_malformed = next(
        t for t in build_generative_ui_tools(collector_malformed) if t.name == "publish_alert_diagnosis"
    )
    malformed_events = list(
        direct_diagnosis.diagnosis_events(
            diag_tool_malformed,
            {"alert_id": "17000000101", "components": ["report"]},
            "帮我分析告警ID为17000000101的告警事件",
            None,
        )
    )
    malformed_text = malformed_events[-1]["content"]
    assert malformed_text.startswith(REPORT_REPLY)
    assert "日志分析另有 2 类聚类结果（日志索引集 #9101）" in malformed_text
    assert "[申请权限]" not in malformed_text and "iam.example.test" not in malformed_text
    assert [r["card_type"] for r in collector_malformed.refs] == ["alert_conclusion", "alert_trace"]
    collector_malformed.bind(assistant_message_id="msg-perm-5")
    stored_malformed = GenerativeUIPublicationStore.get_authorized(
        collector_malformed.refs[0]["publication_id"],
        session_code="sess-perm-5",
        username="synth-reader",
        bk_biz_id=101,
    )
    validate_ui_spec(stored_malformed["spec"])
    malformed_fields = stored_malformed["spec"]["elements"][stored_malformed["spec"]["root"]]["props"]["data"]["fields"]
    assert malformed_fields[-1] == {
        "label": "受限证据：",
        "value": "日志分析另有 2 类聚类结果（日志索引集 #9101），当前用户无权查看该日志索引集的分析数据（缺少日志检索（search_log_v2）权限）。",
    }
    _assert_no_private_leak(json.dumps(stored_malformed, ensure_ascii=False) + malformed_text)


def test_prompts_and_receipts_forbid_ui_jargon_internal_codes_and_raw_timestamps():
    from ai_agent.services import tool_presentation

    prompt = tool_presentation.build_runtime_system_prompt(
        bk_biz_id=101,
        mounted_tool_names={
            "execute_tool",
            "publish_alert_diagnosis",
            "publish_metric_series_card",
        },
        include_generative_ui=True,
    )
    assert "严禁在回复中提及「卡片」「诊断卡片」「结论面板」「面板」「组件」「回执」「已登记」「发卡」" in prompt
    assert "analysis_task_missing" in prompt and "workspace_version_id" in prompt and "incident_version_id" in prompt
    assert "shown_evidence" in prompt
    assert "拒绝甩锅式免责腔" in prompt
    assert "严禁向用户直接输出裸 Unix 秒/毫秒时间戳" in prompt
    assert tool_presentation.tool_display_name("publish_alert_diagnosis") == "读取告警分析结果"
    assert tool_presentation.tool_display_name("lookup_tool_schema") == "核对查询参数"
    assert "提示用户查看卡片" not in prompt
    assert "收到卡片登记回执后" not in prompt
    assert "怎么分析出来的 / 依据是什么" in prompt
    assert "询问最新实时状态" in prompt
    assert "scope_limit=clue_only" in prompt
    assert "换词复读一遍" in prompt

    raw_receipt = tool_presentation._ok_receipt(
        title="告警 17000000101 分析结果",
        refs=[{"component": "alert.conclusion", "publication_id": "pub-synth-1"}],
    )
    parsed_receipt = json.loads(raw_receipt)
    assert parsed_receipt["status"] == "staged"
    assert parsed_receipt["card_count"] == 1
    assert parsed_receipt["components"] == ["alert.conclusion"]
    assert "已通过校验并登记" not in parsed_receipt["message"]
    assert "勿提及卡片、面板、已登记、工具名或内部版本号" in parsed_receipt["message"]

    public_json, is_err = tool_presentation.format_public_tool_result("publish_alert_diagnosis", raw_receipt)
    assert is_err is False
    public_summary = json.loads(public_json)
    assert public_summary["title"] == "告警 17000000101 分析结果"
    assert public_summary["publication_ids"] == ["pub-synth-1"]
    assert "诊断卡片" not in public_json


def test_alert_info_model_view_normalizes_utc_anomaly_time_and_strips_internal_version(settings):
    from ai_agent.services import tool_presentation
    from ai_agent.services.alert_metric_query import alert_metric_query

    settings.USE_TZ = True

    # 1700000120 -> 2023-11-14 22:15:20 UTC / 2023-11-15 06:15:20+08:00
    # 1700000221 -> 2023-11-14 22:17:01 UTC / 2023-11-15 06:17:01+08:00
    # 1700000460 -> 2023-11-14 22:21:00 UTC / 2023-11-15 06:21:00+08:00
    raw_alert = {
        "id": "17000002210001",
        "bk_biz_id": 101,
        "alert_name": "synthetic_rpc_error_count",
        "plugin_id": "bkmonitor",
        "status": "RECOVERED",
        "begin_time": 1700000120,
        "first_anomaly_time": 1700000120,
        "latest_time": 1700000120,
        "create_time": 1700000221,
        "end_time": 1700000460,
        "update_time": 1700000460,
        "graph_panel": {
            "type": "graph",
            "targets": [
                {
                    "data": {
                        "expression": "a",
                        "query_configs": [
                            {
                                "bk_biz_id": 101,
                                "data_source_label": "custom",
                                "data_type_label": "time_series",
                                "table": "synth_app.__default__",
                                "metrics": [{"field": "error_total", "method": "SUM", "alias": "a"}],
                                "interval": 60,
                                "group_by": ["service_name"],
                                "where": [
                                    {"key": "service_name", "method": "eq", "value": ["synth-api"], "condition": "and"}
                                ],
                            }
                        ],
                    }
                }
            ],
        },
        "extra_info": {
            "incident_version_id": "1700000999_synthver",
            "strategy": {
                "id": 501,
                "name": "合成服务错误计数策略",
                "scenario": "application_check",
                "labels": ["rpc", "gateway"],
                "detects": [{"level": 1, "trigger_config": {"count": 1, "check_window": 5}}],
                "items": [
                    {
                        "id": 601,
                        "name": "error_total",
                        "metric_type": "custom",
                        "expression": "a",
                        "algorithms": [
                            {"level": 1, "type": "Threshold", "config": [[{"method": "gte", "threshold": 15}]]}
                        ],
                        "blob": "x" * 1600,
                    }
                ],
                "notice": {"options": {"huge_blob": "y" * 1600}},
            },
            "origin_alarm": {
                "trigger_time": 1700000221,
                "data": {"time": 1700000120, "detect_time": 1700000221.25},
                "anomaly": {
                    "1": {
                        "anomaly_message": "SUM(error_total) >= 15, current 24",
                        "anomaly_time": "2023-11-14 22:17:01",
                    }
                },
            },
        },
    }
    metric_query = alert_metric_query(raw_alert, alert_id="17000002210001", bk_biz_id=101)
    assert metric_query is not None
    assert metric_query["time_range"]["start"].endswith("+08:00")
    assert metric_query["time_range"]["end"].endswith("+08:00")

    tool_result = {
        "status": "success",
        "tool_name": "get_alert_info",
        "host_evidence": {"alert_metric_query": metric_query},
        "data": raw_alert,
    }
    view = tool_presentation.bound_tool_result_for_model(tool_result, result_ref="ev-synth-alert")

    # Original evidence object stays intact for TurnEvidenceStore consumers.
    assert raw_alert["extra_info"]["incident_version_id"] == "1700000999_synthver"
    assert "graph_panel" in raw_alert
    assert "notice" in raw_alert["extra_info"]["strategy"]
    assert raw_alert["extra_info"]["origin_alarm"]["anomaly"]["1"]["anomaly_time"] == "2023-11-14 22:17:01"

    # Model-facing view strips internal version ID, compacts bulky graph_panel/strategy, and normalizes +08:00.
    serialized = json.dumps(view, ensure_ascii=False)
    assert "incident_version_id" not in serialized
    assert "1700000999_synthver" not in serialized
    assert "2023-11-14 22:17:01" not in serialized
    assert "graph_panel" not in view["data"]
    assert view["data"]["extra_info"]["strategy"] == {
        "id": 501,
        "name": "合成服务错误计数策略",
        "scenario": "application_check",
        "labels": ["rpc", "gateway"],
        "detects": [{"level": 1, "trigger_config": {"count": 1, "check_window": 5}}],
        "items": [
            {
                "id": 601,
                "name": "error_total",
                "metric_type": "custom",
                "expression": "a",
                "algorithms": [{"level": 1, "type": "Threshold", "config": [[{"method": "gte", "threshold": 15}]]}],
            }
        ],
    }
    assert view["data"]["extra_info"]["origin_alarm"]["anomaly"]["1"]["anomaly_time"] == "2023-11-15 06:17:01+08:00"
    assert view["host_evidence"]["timezone"] == "Asia/Shanghai (UTC+08:00)"
    assert list(view).index("host_evidence") < list(view).index("data")
    assert view["host_evidence"]["alert_time_beijing"] == {
        "first_anomaly_time": "2023-11-15 06:15:20+08:00",
        "begin_time": "2023-11-15 06:15:20+08:00",
        "create_time": "2023-11-15 06:17:01+08:00",
        "latest_time": "2023-11-15 06:15:20+08:00",
        "end_time": "2023-11-15 06:21:00+08:00",
        "update_time": "2023-11-15 06:21:00+08:00",
    }

    # Custom third-party push already carrying local +08:00 naive wall time must not be shifted +8h twice.
    custom_local = deepcopy(tool_result)
    custom_local["data"]["plugin_id"] = "custom_push"
    custom_local["data"]["extra_info"]["origin_alarm"]["anomaly"]["1"]["anomaly_time"] = "2023-11-15T06:17:01.250000"
    local_view = tool_presentation.bound_tool_result_for_model(custom_local)
    assert (
        local_view["data"]["extra_info"]["origin_alarm"]["anomaly"]["1"]["anomaly_time"] == "2023-11-15 06:17:01+08:00"
    )


def test_history_scrubs_workspace_version_id_and_range_query_annotates_stat_beijing(monkeypatch, settings):
    from contextlib import nullcontext

    from ai_agent.services import hermes_history, observability_tools, tool_presentation
    from ai_agent.services.alert_diagnosis_cards import project_alert_analysis_result
    from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, TurnPublicationCollector
    from kernel_api.unified_mcp import permissions, registry

    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    _mock_user_scope(monkeypatch)
    monkeypatch.setitem(sys.modules, "hermes_core", SimpleNamespace(HermesTool=lambda **kw: SimpleNamespace(**kw)))
    monkeypatch.setattr(
        observability_tools,
        "inprocess_request_scope",
        lambda u, b: nullcontext(SimpleNamespace(user=u)),
    )
    monkeypatch.setattr(
        registry,
        "get_tool_registry",
        lambda: SimpleNamespace(get=lambda _n: SimpleNamespace(iam_action="view_event_v2", native_only=False)),
    )
    monkeypatch.setattr(
        permissions,
        "session_permission_state",
        lambda *a, **kw: {"authorized": True, "state": "granted", "authorization_source": "native"},
    )
    monkeypatch.setattr(permissions, "ensure_session_monitor_business_permission", lambda *a, **kw: None)

    collector = TurnPublicationCollector(
        session_code="sess-synth-hist",
        username="alice",
        tenant_id="default",
        bk_biz_id=101,
        turn_id="turn-1",
    )
    ref = collector.publish(
        "alert_conclusion",
        {
            "variant": "linked",
            "fields": [{"label": "故障根因：", "value": "合成根因结论"}],
        },
        title="关联故障结论",
        source_alert_id="17000002210001",
        query_context={"requires_alert_view": True, "requires_incident_view": True},
    )
    collector.bind(assistant_message_id="msg-1")

    assistant_text = (
        "已复用[关联故障 #90101]"
        "(https://incident.example.test/bkcc_101/record/fault/90101?workspace_version_id=8801)"
        "的分析结果，详情另见"
        "[快照](https://incident.example.test/bkcc_101/record/fault/90101?workspace_version_id=8801&tab=graph)。"
    )
    records = [
        {"role": "user", "content": "帮我分析告警 17000002210001", "property": {"turn_id": "turn-1"}},
        {
            "role": "assistant",
            "content": assistant_text,
            "property": {
                "turn_id": "turn-1",
                "builtin_property": {"message_id": "msg-1"},
                "extra": {GENERATIVE_UI_EXTRA_KEY: [ref]},
            },
        },
        {"role": "user", "content": "这个故障是怎么分析出来的？", "property": {"turn_id": "turn-2"}},
    ]
    _, model_history, current_q = hermes_history.convert_session_context(
        records,
        session_code="sess-synth-hist",
        username="alice",
        bk_biz_id=101,
    )
    assert current_q == "这个故障是怎么分析出来的？"
    assert "workspace_version_id" not in json.dumps(model_history, ensure_ascii=False)
    assert "https://incident.example.test/bkcc_101/record/fault/90101)" in model_history[1]["content"]
    assert "https://incident.example.test/bkcc_101/record/fault/90101?tab=graph)" in model_history[1]["content"]
    # Stored record remains untouched for frontend jump links.
    assert "workspace_version_id=8801" in records[1]["content"]

    # Model-mounted publish_alert_diagnosis omits workspace_version_id, while direct mode preserves it.
    projected = project_alert_analysis_result(
        {
            "schema_version": "1.0",
            "subject": {"type": "alert", "alert_id": "17000002210001"},
            "status": "succeeded",
            "source": {
                "type": "incident_analysis",
                "reuse_incident": True,
                "mode": 1,
                "incident_id": "90101",
                "workspace_version_id": 8801,
            },
            "is_mock": False,
            "analysis": {"incident_summary": "合成故障摘要"},
        },
        alert_id="17000002210001",
        components=["report"],
    )
    monkeypatch.setattr(tool_presentation, "load_and_project_alert_diagnosis", lambda **kw: deepcopy(projected))

    llm_collector = TurnPublicationCollector(
        session_code="sess-llm", username="alice", tenant_id="default", bk_biz_id=101, turn_id="t-llm"
    )
    llm_tool = next(
        t
        for t in tool_presentation.build_generative_ui_tools(llm_collector, for_model=True)
        if t.name == "publish_alert_diagnosis"
    )
    llm_receipt = json.loads(asyncio.run(llm_tool.handler(alert_id="17000002210001", components=["report"])))
    assert llm_receipt["evidence_summary"] == {"incident_id": "90101"}
    assert "workspace_version_id" not in json.dumps(llm_receipt, ensure_ascii=False)

    direct_collector = TurnPublicationCollector(
        session_code="sess-direct", username="alice", tenant_id="default", bk_biz_id=101, turn_id="t-dir"
    )
    direct_tool = next(
        t
        for t in tool_presentation.build_generative_ui_tools(direct_collector, for_model=False)
        if t.name == "publish_alert_diagnosis"
    )
    direct_receipt = json.loads(asyncio.run(direct_tool.handler(alert_id="17000002210001", components=["report"])))
    assert direct_receipt["evidence_summary"] == {"incident_id": "90101", "workspace_version_id": 8801}

    # Non-compacted execute_range_query annotates stat_time_beijing without mutating raw series or empty payload.
    raw_metric = {
        "status": "success",
        "tool_name": "execute_range_query",
        "data": {
            "series": [
                {
                    "target": "synth_error_total",
                    "datapoints": [[0, 1700000040000], [24, 1700000160000], [0, 1700000220000]],
                    "stat": {
                        "min": [1700000040000, 0],
                        "max": [1700000160000, 24],
                        "first": [1700000040000, 0],
                        "last": [1700000220000, 0],
                        "avg": [0, 8.0],
                    },
                }
            ]
        },
    }
    metric_view = tool_presentation.bound_tool_result_for_model(raw_metric)
    assert metric_view["data"] == raw_metric["data"]
    assert metric_view["host_evidence"]["timezone"] == "Asia/Shanghai (UTC+08:00)"
    assert list(metric_view).index("host_evidence") < list(metric_view).index("data")
    assert metric_view["host_evidence"]["stat_time_beijing"] == [
        {
            "series": "synth_error_total",
            "min": "2023-11-15 06:14:00+08:00",
            "max": "2023-11-15 06:16:00+08:00",
            "first": "2023-11-15 06:14:00+08:00",
            "last": "2023-11-15 06:17:00+08:00",
        }
    ]
    empty_metric = {"tool_name": "execute_range_query", "data": {"series": []}}
    assert tool_presentation.bound_tool_result_for_model(empty_metric, limit=800) == empty_metric


def test_followup_turn_restores_authorized_shown_evidence_and_hides_on_permission_revocation(monkeypatch, settings):
    from contextlib import nullcontext

    from ai_agent.services import direct_diagnosis, hermes_history, observability_tools
    from ai_agent.services.generative_ui import (
        GENERATIVE_UI_EXTRA_KEY,
        GENERATIVE_UI_PUBLICATION_MARKER,
        TurnPublicationCollector,
    )
    from kernel_api.unified_mcp import permissions, registry

    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    _mock_user_scope(monkeypatch)
    monkeypatch.setattr(
        observability_tools,
        "inprocess_request_scope",
        lambda u, b: nullcontext(SimpleNamespace(user=u)),
    )
    monkeypatch.setattr(
        registry,
        "get_tool_registry",
        lambda: SimpleNamespace(get=lambda _n: SimpleNamespace(iam_action="view_event_v2", native_only=False)),
    )
    allow_incident = {"value": True}

    def fake_biz_perm(*_a, **_kw):
        from rest_framework.exceptions import PermissionDenied

        if not allow_incident["value"]:
            raise PermissionDenied("revoked")

    monkeypatch.setattr(
        permissions,
        "session_permission_state",
        lambda *a, **kw: {"authorized": True, "state": "granted", "authorization_source": "native"},
    )
    monkeypatch.setattr(permissions, "ensure_session_monitor_business_permission", fake_biz_perm)

    alert_id = "17000002210001"
    collector = TurnPublicationCollector(
        session_code="sess-shown-ev",
        username="alice",
        tenant_id="default",
        bk_biz_id=101,
        turn_id="turn-1",
    )
    refs = collector.publish_many(
        [
            {
                "card_type": "alert_conclusion",
                "title": f"告警 {alert_id} · 关联故障 #90101",
                "query_context": {
                    "derivation_notes": "- 影响面分析：影响 5 个实例\n- 因果关系链：9 位时间戳参数非法 -> 下游拒绝 -> 触发错误计数告警",
                    "derivation_scopes": [{"app_name": "synth_apm_app"}, {"index_set_id": 7001}],
                },
                "data": {
                    "variant": "linked",
                    "fields": [
                        {
                            "label": "故障结论：",
                            "value": {
                                "content": "${APMService:synth_gateway_web} 向下游查询引擎传入非法 9 位时间戳参数",
                                "format": "markdown",
                            },
                        },
                        {
                            "label": "故障根因：",
                            "value": {"content": "synth_gateway_web 参数校验缺失", "format": "markdown"},
                        },
                        {
                            "label": "处理建议：",
                            "value": {"content": "修复上游请求中的时间戳精度校验", "format": "markdown"},
                        },
                    ],
                },
            },
            {
                "card_type": "alert_dimension",
                "title": "异常维度分析",
                "data": {
                    "summary": {"content": "异常集中在 synth_gateway_web 副本集", "format": "markdown"},
                    "items": [
                        {
                            "id": "dim-1",
                            "dimensions": {"service_name": "synth_gateway_web", "namespace": "prod"},
                            "alertCount": 3,
                            "score": 0.964,
                        }
                    ],
                },
            },
            {
                "card_type": "alert_trace",
                "title": "Trace 分析",
                "query_context": {"app_name": "synth_apm_app"},
                "data": {
                    "summary": {
                        "content": "异常集中在 synth_gateway_web -> synth-query-engine，错误调用 46 条",
                        "format": "markdown",
                    },
                    "items": [
                        {
                            "id": "tr-1",
                            "serviceName": "synth_gateway_web",
                            "spanName": "POST /query/ts",
                            "traceId": "a" * 32,
                            "spanId": "b" * 16,
                            "error": "invalid timestamp length: 9",
                            "logCount": 46,
                        }
                    ],
                },
            },
            {
                "card_type": "alert_log",
                "title": "日志聚类分析",
                "query_context": {"index_set_id": 7001},
                "data": {
                    "summary": {
                        "content": "关联日志未见 50x、连接超时或连接池耗尽",
                        "format": "markdown",
                    },
                    "items": [{"id": "lg-1", "pattern": "IAM 400 minor warning", "logCount": 2}],
                },
            },
        ],
        source_alert_id=alert_id,
        query_context={"requires_alert_view": True, "requires_incident_view": True},
    )
    collector.bind(assistant_message_id="msg-turn-1")

    call = {
        "id": "call-diag-1",
        "function": {
            "name": "publish_alert_diagnosis",
            "arguments": json.dumps({"alert_id": alert_id, "components": ["report"]}),
        },
    }
    records = [
        {"role": "user", "content": f"帮我分析告警 {alert_id}", "property": {"turn_id": "turn-1"}},
        {
            "role": "assistant",
            "content": "",
            "property": {"turn_id": "turn-1", "builtin_property": {"tool_calls": [call]}},
        },
        {
            "role": "tool",
            "content": json.dumps(
                {
                    "status": "staged",
                    "title": f"告警 {alert_id} 分析结果",
                    "card_count": 4,
                    "components": ["alert.conclusion", "alert.dimension", "alert.trace", "alert.log"],
                },
                ensure_ascii=False,
            ),
            "property": {"turn_id": "turn-1", "builtin_property": {"tool_call_id": "call-diag-1"}},
        },
        {
            "role": "assistant",
            "content": (
                "已复用[关联故障 #90101]"
                "(https://incident.example.test/bkcc_101/record/fault/90101?workspace_version_id=8801)"
                "的分析结果。以下结论适用于整个故障。"
            ),
            "property": {
                "turn_id": "turn-1",
                "builtin_property": {"message_id": "msg-turn-1"},
                "extra": {GENERATIVE_UI_EXTRA_KEY: refs},
            },
        },
        {"role": "user", "content": "这个故障是怎么分析出来的？你的依据是啥？", "property": {"turn_id": "turn-2"}},
    ]

    _, model_history, current_q = hermes_history.convert_session_context(
        records,
        session_code="sess-shown-ev",
        username="alice",
        bk_biz_id=101,
    )
    assert current_q == "这个故障是怎么分析出来的？你的依据是啥？"
    tool_turn = next(t for t in model_history if t["role"] == "tool")
    tool_payload = json.loads(tool_turn["content"])
    shown = tool_payload["shown_evidence"]
    assert len(shown) == 4
    assert shown[0]["conclusion_fields"][0] == {
        "label": "故障结论",
        "value": "synth_gateway_web 向下游查询引擎传入非法 9 位时间戳参数",
    }
    assert "因果关系链" in shown[0]["derivation_basis"]
    assert shown[1]["top_dimensions"][0]["dimensions"] == {"service_name": "synth_gateway_web", "namespace": "prod"}
    assert shown[2]["app_name"] == "synth_apm_app"
    assert shown[2]["trace_samples"][0]["error"] == "invalid timestamp length: 9"
    assert shown[2]["trace_samples"][0]["count"] == 46
    assert shown[3]["index_set_id"] == 7001
    assert "${APMService:" not in tool_turn["content"]
    assert "workspace_version_id" not in json.dumps(model_history, ensure_ascii=False)
    # Original stored records remain untouched.
    assert "shown_evidence" not in records[2]["content"]

    # Direct incident_context reply uses natural colleague phrasing without UI jargon ("下方卡片").
    ctx_reply = direct_diagnosis._reply(
        {
            GENERATIVE_UI_PUBLICATION_MARKER: True,
            "card_count": 1,
            "source_type": "incident_context",
        },
        "report",
    )
    assert "排查线索" in ctx_reply and "卡片" not in ctx_reply

    # Revoking single-panel log index-set permission omits log_samples while keeping authorized conclusion/trace.
    denied_tools = {"search_logs"}
    monkeypatch.setattr(
        permissions,
        "session_permission_state",
        lambda tool_def, *a, **kw: (
            {"authorized": False, "state": "missing", "authorization_source": "native"}
            if getattr(tool_def, "name", "") in denied_tools
            else {"authorized": True, "state": "granted", "authorization_source": "native"}
        ),
    )
    monkeypatch.setattr(
        registry,
        "get_tool_registry",
        lambda: SimpleNamespace(get=lambda n: SimpleNamespace(name=n, iam_action="view_event_v2", native_only=False)),
    )
    _, partial_history, _ = hermes_history.convert_session_context(
        records,
        session_code="sess-shown-ev",
        username="alice",
        bk_biz_id=101,
    )
    partial_tool = json.loads(next(t for t in partial_history if t["role"] == "tool")["content"])
    assert partial_tool["shown_evidence"][0]["conclusion_fields"][0]["label"] == "故障结论"
    assert "derivation_basis" not in partial_tool["shown_evidence"][0]
    assert partial_tool["shown_evidence"][3]["restricted"] is True
    assert "7001" not in json.dumps(partial_tool["shown_evidence"][3], ensure_ascii=False)
    assert "IAM 400" not in json.dumps(partial_tool["shown_evidence"][3], ensure_ascii=False)

    # incident_context marks scope_limit="clue_only", preserves tail "受限证据：", and marks truncated card lists.
    clue_digest = hermes_history.summarize_authorized_publications(
        [
            {
                "publication_id": "pub-clue-1",
                "card_type": "alert_conclusion",
                "title": "关联故障线索",
                "source_alert_id": alert_id,
                "query_context": {"source_type": "incident_context"},
                "spec": {
                    "root": "card",
                    "elements": {
                        "card": {
                            "props": {
                                "data": {
                                    "fields": [
                                        *[{"label": f"字段{i}：", "value": f"合成值{i}"} for i in range(1, 6)],
                                        {"label": "受限证据：", "value": "Trace 分析因无权未展示"},
                                    ]
                                }
                            }
                        }
                    },
                },
            },
            {
                "publication_id": "pub-clue-2",
                "card_type": "alert_dimension",
                "title": "维度线索",
                "source_alert_id": alert_id,
                "query_context": {"source_type": "incident_context"},
                "spec": {
                    "root": "card",
                    "elements": {"card": {"props": {"data": {"summary": "合成超长摘要" * 40}}}},
                },
            },
        ],
        max_chars=380,
    )
    assert clue_digest[0]["source_type"] == "incident_context"
    assert clue_digest[0]["scope_limit"] == "clue_only"
    assert clue_digest[0]["conclusion_fields"][-1] == {"label": "受限证据", "value": "Trace 分析因无权未展示"}
    assert clue_digest[-1] == {"truncated": True}

    # Mock publication marks is_mock=True and never injects mock text as real diagnostic evidence.
    mock_collector = TurnPublicationCollector(
        session_code="sess-mock-ev",
        username="alice",
        tenant_id="default",
        bk_biz_id=101,
        turn_id="turn-m",
    )
    mock_ref = mock_collector.publish(
        "alert_conclusion",
        {"variant": "unlinked", "fields": [{"label": "原因：", "value": "假联调结论不应作为真实依据"}]},
        title="联调结论",
        source_alert_id=alert_id,
        query_context={"requires_alert_view": True, "is_mock": True},
    )
    mock_collector.bind(assistant_message_id="msg-m")
    mock_digest = hermes_history.summarize_authorized_publications(
        [
            {
                **mock_ref,
                "card_type": "alert_conclusion",
                "title": "联调结论",
                "source_alert_id": alert_id,
                "query_context": {"requires_alert_view": True, "is_mock": True},
                "spec": {"root": "card", "elements": {"card": {"props": {"data": {"fields": []}}}}},
            }
        ]
    )
    assert mock_digest[0]["is_mock"] is True and "假联调结论" not in json.dumps(mock_digest, ensure_ascii=False)

    # Revoking VIEW_BUSINESS fails closed and withholds shown_evidence completely from subsequent turns.
    denied_tools.clear()
    allow_incident["value"] = False
    _, revoked_history, _ = hermes_history.convert_session_context(
        records,
        session_code="sess-shown-ev",
        username="alice",
        bk_biz_id=101,
    )
    revoked_str = json.dumps(revoked_history, ensure_ascii=False)
    assert "shown_evidence" not in revoked_str
    assert "synth_gateway_web" not in revoked_str
    assert "请重新查询告警分析以确认关联范围。" in revoked_str


def test_derivation_scope_binding_cross_receipt_revocation_and_publication_id_matching(monkeypatch, settings):
    from contextlib import nullcontext

    from ai_agent.services import hermes_history, observability_tools, tool_presentation
    from ai_agent.services.alert_diagnosis_cards import project_alert_analysis_result
    from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, TurnPublicationCollector
    from kernel_api.unified_mcp import permissions, registry

    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    _mock_user_scope(monkeypatch)
    monkeypatch.setattr(
        observability_tools,
        "inprocess_request_scope",
        lambda u, b: nullcontext(SimpleNamespace(user=u)),
    )
    monkeypatch.setattr(
        registry,
        "get_tool_registry",
        lambda: SimpleNamespace(get=lambda n: SimpleNamespace(name=n, iam_action="view_event_v2", native_only=False)),
    )
    denied_scopes: set[tuple[str, str]] = set()

    def scoped_perm(tool_def, _req, _biz, scope=None, **_kw):
        t_name = getattr(tool_def, "name", "")
        key_val = ""
        if isinstance(scope, dict):
            key_val = str(scope.get("app_name") or scope.get("index_set_id") or scope.get("index_set_ids") or "")
        if (t_name, key_val) in denied_scopes:
            return {"authorized": False, "state": "missing", "authorization_source": "native"}
        return {"authorized": True, "state": "granted", "authorization_source": "native"}

    monkeypatch.setattr(permissions, "session_permission_state", scoped_perm)
    monkeypatch.setattr(permissions, "ensure_session_monitor_business_permission", lambda *a, **kw: None)

    alert_id = "17000003310001"
    base_incident = {
        "schema_version": "1.0",
        "subject": {"type": "alert", "alert_id": alert_id},
        "status": "succeeded",
        "is_mock": False,
        "source": {
            "type": "incident_analysis",
            "reuse_incident": True,
            "mode": 1,
            "incident_id": "90202",
            "workspace_version_id": 8802,
        },
        "analysis": {
            "incident_summary": (
                "最终结论：合成入口服务调用异常\n- 影响面分析：涉及 2 个副本\n- 因果关系链：调用链与日志同时记录到超时"
            ),
            "incident_root_cause": "下游超时",
            "trace_summary": "合成调用链摘要",
            "logs_summary": "合成日志摘要",
            "tool_call_results": {
                "trace_analysis": {
                    "app_name": "synth_app_alpha",
                    "trace_messages_analysis": [
                        {"app_name": "synth_app_alpha", "service_name": "svc_a", "span_name": "GET /ping"}
                    ],
                },
                "logs_analysis": {
                    "index_set_id": 7101,
                    "logs_from_alerts": [{"index_set_id": 7101, "pattern": "timeout error", "log_count": 3}],
                },
            },
        },
    }

    # 1. Single-panel components=["conclusion"] or missing resource_permission or ambiguous panel scope omits derivation_notes.
    only_conclusion = project_alert_analysis_result(
        deepcopy(base_incident),
        components=["conclusion"],
        alert_id=alert_id,
        resource_permission=lambda *a, **kw: "granted",
    )
    assert "derivation_notes" not in (only_conclusion["cards"][0].get("query_context") or {})

    no_perm_cb = project_alert_analysis_result(
        deepcopy(base_incident),
        components=["report"],
        alert_id=alert_id,
        resource_permission=None,
    )
    assert no_perm_cb["status"] == "authorization_unavailable" or "derivation_notes" not in (
        (no_perm_cb.get("cards") or [{}])[0].get("query_context") or {}
    )

    ambiguous_log = deepcopy(base_incident)
    ambiguous_log["analysis"]["tool_call_results"]["logs_analysis"]["index_set_id"] = 7999
    ambiguous_proj = project_alert_analysis_result(
        ambiguous_log,
        components=["report"],
        alert_id=alert_id,
        resource_permission=lambda *a, **kw: "granted",
    )
    assert "log" in ambiguous_proj["missing_panels"] and not ambiguous_proj.get("panel_errors")
    assert "derivation_notes" not in (ambiguous_proj["cards"][0].get("query_context") or {})

    ebpf_incident = deepcopy(base_incident)
    ebpf_incident["analysis"]["incident_summary"] += "\n- 基于 eBPF：内核重传升高"
    ebpf_proj = project_alert_analysis_result(
        ebpf_incident,
        components=["report"],
        alert_id=alert_id,
        resource_permission=lambda *a, **kw: "granted",
    )
    assert "derivation_notes" not in (ebpf_proj["cards"][0].get("query_context") or {})

    # Full report with verified unambiguous scopes binds derivation_scopes; replay re-checks every bound scope.
    full_proj = project_alert_analysis_result(
        deepcopy(base_incident),
        components=["report"],
        alert_id=alert_id,
        resource_permission=lambda *a, **kw: "granted",
    )
    conc_qctx = full_proj["cards"][0]["query_context"]
    assert "因果关系链" in conc_qctx["derivation_notes"]
    assert conc_qctx["derivation_scopes"] == [{"app_name": "synth_app_alpha"}, {"index_set_id": 7101}]

    solo_collector = TurnPublicationCollector(
        session_code="sess-solo-conc",
        username="alice",
        tenant_id="default",
        bk_biz_id=101,
        turn_id="turn-solo",
    )
    solo_ref = solo_collector.publish_many(
        [full_proj["cards"][0]],
        source_alert_id=alert_id,
        query_context={"requires_alert_view": True, "requires_incident_view": True},
    )
    solo_collector.bind(assistant_message_id="msg-solo")
    solo_records = [
        {"role": "user", "content": f"查看告警 {alert_id}", "property": {"turn_id": "turn-solo"}},
        {
            "role": "assistant",
            "content": "",
            "property": {
                "turn_id": "turn-solo",
                "builtin_property": {
                    "tool_calls": [
                        {
                            "id": "c-solo",
                            "function": {"name": "publish_alert_diagnosis", "arguments": "{}"},
                        }
                    ]
                },
            },
        },
        {
            "role": "tool",
            "content": tool_presentation.format_public_tool_result(
                "publish_alert_diagnosis",
                tool_presentation._ok_receipt(title="结论", refs=solo_ref),
            )[0],
            "property": {"turn_id": "turn-solo", "builtin_property": {"tool_call_id": "c-solo"}},
        },
        {
            "role": "assistant",
            "content": "以下是这条告警的分析结果。",
            "property": {
                "turn_id": "turn-solo",
                "builtin_property": {"message_id": "msg-solo"},
                "extra": {GENERATIVE_UI_EXTRA_KEY: solo_ref},
            },
        },
        {"role": "user", "content": "依据是什么？", "property": {"turn_id": "turn-solo-2"}},
    ]
    _, ok_solo_hist, _ = hermes_history.convert_session_context(
        solo_records, session_code="sess-solo-conc", username="alice", bk_biz_id=101
    )
    ok_solo_tool = json.loads(next(t for t in ok_solo_hist if t["role"] == "tool")["content"])
    assert "因果关系链" in ok_solo_tool["shown_evidence"][0]["derivation_basis"]
    assert "publication_ids" not in ok_solo_tool

    # Without access or when any bound scope in derivation_scopes loses permission, derivation_basis is omitted.
    denied_scopes.add(("search_logs", "7101"))
    _, denied_solo_hist, _ = hermes_history.convert_session_context(
        solo_records, session_code="sess-solo-conc", username="alice", bk_biz_id=101
    )
    denied_solo_tool = json.loads(next(t for t in denied_solo_hist if t["role"] == "tool")["content"])
    assert denied_solo_tool["shown_evidence"][0]["conclusion_fields"][0]["label"] == "故障结论"
    assert "derivation_basis" not in denied_solo_tool["shown_evidence"][0]

    # 2. Cross-receipt revocation & budget-truncation revocation both strip derivation_basis across the whole turn.
    split_collector = TurnPublicationCollector(
        session_code="sess-split-rev",
        username="alice",
        tenant_id="default",
        bk_biz_id=101,
        turn_id="turn-split",
    )
    # Conclusion binds only authorized trace scope, while separate receipt 2 binds revoked log scope 7101.
    ref_c1 = split_collector.publish(
        "alert_conclusion",
        full_proj["cards"][0]["data"],
        title="结论",
        source_alert_id=alert_id,
        query_context={
            "requires_alert_view": True,
            "requires_incident_view": True,
            "derivation_notes": "- 影响面分析：跨回执测试",
            "derivation_scopes": [{"app_name": "synth_app_alpha"}],
        },
    )
    ref_d1 = split_collector.publish(
        "alert_dimension",
        {"summary": {"content": "超长维度说明" * 35, "format": "markdown"}, "items": []},
        title="维度",
        source_alert_id=alert_id,
        query_context={"requires_alert_view": True},
    )
    ref_l1 = split_collector.publish(
        "alert_log",
        full_proj["cards"][2]["data"],
        title="日志",
        source_alert_id=alert_id,
        query_context={"requires_alert_view": True, "index_set_id": 7101},
    )
    split_collector.bind(assistant_message_id="msg-split")

    split_records = [
        {"role": "user", "content": "分步查看", "property": {"turn_id": "turn-split"}},
        {
            "role": "assistant",
            "content": "",
            "property": {
                "turn_id": "turn-split",
                "builtin_property": {
                    "tool_calls": [
                        {"id": "c-part-1", "function": {"name": "publish_alert_diagnosis", "arguments": "{}"}},
                        {"id": "c-part-2", "function": {"name": "publish_alert_diagnosis", "arguments": "{}"}},
                    ]
                },
            },
        },
        {
            "role": "tool",
            "content": tool_presentation.format_public_tool_result(
                "publish_alert_diagnosis",
                tool_presentation._ok_receipt(title="结论与维度", refs=[ref_c1, ref_d1]),
            )[0],
            "property": {"turn_id": "turn-split", "builtin_property": {"tool_call_id": "c-part-1"}},
        },
        {
            "role": "tool",
            "content": tool_presentation.format_public_tool_result(
                "publish_alert_diagnosis",
                tool_presentation._ok_receipt(title="日志", refs=[ref_l1]),
            )[0],
            "property": {"turn_id": "turn-split", "builtin_property": {"tool_call_id": "c-part-2"}},
        },
        {
            "role": "assistant",
            "content": "已展示结果。",
            "property": {
                "turn_id": "turn-split",
                "builtin_property": {"message_id": "msg-split"},
                "extra": {GENERATIVE_UI_EXTRA_KEY: [ref_c1, ref_d1, ref_l1]},
            },
        },
        {"role": "user", "content": "继续追问", "property": {"turn_id": "turn-split-2"}},
    ]
    _, split_hist, _ = hermes_history.convert_session_context(
        split_records, session_code="sess-split-rev", username="alice", bk_biz_id=101
    )
    split_tools = [json.loads(t["content"]) for t in split_hist if t["role"] == "tool"]
    assert "derivation_basis" not in split_tools[0]["shown_evidence"][0]
    assert split_tools[1]["shown_evidence"][0]["restricted"] is True

    # Budget truncation before reaching the revoked card also withholds derivation_basis.
    access_split = hermes_history.HistoryPublicationAccess("sess-split-rev", "alice", 101)
    auth_pubs, _ = access_split.authorized([ref_c1, ref_d1, ref_l1], turn_id="turn-split")
    truncated_enriched, _ = hermes_history._attach_shown_evidence_to_turn(
        split_records[1:5],
        auth_pubs,
        access=access_split,
        budget=360,
    )
    trunc_tool_0 = json.loads(truncated_enriched[1]["content"])
    assert trunc_tool_0["shown_evidence"][-1] == {"truncated": True}
    assert "derivation_basis" not in trunc_tool_0["shown_evidence"][0]
    denied_scopes.clear()

    # 3. Repeated and interleaved same-component publications (A -> A -> B and A -> B -> A) bind by publication_ids.
    dup_collector = TurnPublicationCollector(
        session_code="sess-dup-match",
        username="alice",
        tenant_id="default",
        bk_biz_id=101,
        turn_id="turn-dup",
    )
    metric_a = {
        "result": {
            "title": "合成 CPU 曲线 A",
            "dimensions": [],
            "series": [{"key": "cpu_a", "alias": "cpu_a", "datapoints": [[10, 1700000000000]]}],
        }
    }
    metric_b = {
        "result": {
            "title": "合成内存曲线 B",
            "dimensions": [],
            "series": [{"key": "mem_b", "alias": "mem_b", "datapoints": [[20, 1700000000000]]}],
        }
    }
    ref_a1 = dup_collector.publish("metric_series", deepcopy(metric_a), title="曲线 A")
    ref_a2 = dup_collector.publish("metric_series", deepcopy(metric_a), title="曲线 A")
    ref_b1 = dup_collector.publish("metric_series", deepcopy(metric_b), title="曲线 B")
    assert ref_a1["publication_id"] == ref_a2["publication_id"]
    assert ref_b1["publication_id"] != ref_a1["publication_id"]
    assert len(dup_collector.refs) == 2
    dup_collector.bind(assistant_message_id="msg-dup")

    for order_label, receipt_refs in (
        ("A_A_B", [[ref_a1, ref_a1], [ref_a2], [ref_b1]]),
        ("A_B_A", [[ref_a1], [ref_b1], [ref_a2]]),
    ):
        t_calls = [
            {"id": f"{order_label}-{i}", "function": {"name": "publish_metric_series_card", "arguments": "{}"}}
            for i in range(3)
        ]
        t_rows = [
            {
                "role": "tool",
                "content": tool_presentation.format_public_tool_result(
                    "publish_metric_series_card",
                    tool_presentation._ok_receipt(title=f"回执{i}", refs=r_list),
                )[0],
                "property": {"turn_id": "turn-dup", "builtin_property": {"tool_call_id": f"{order_label}-{i}"}},
            }
            for i, r_list in enumerate(receipt_refs)
        ]
        dup_records = [
            {"role": "user", "content": "对比指标", "property": {"turn_id": "turn-dup"}},
            {
                "role": "assistant",
                "content": "",
                "property": {"turn_id": "turn-dup", "builtin_property": {"tool_calls": t_calls}},
            },
            *t_rows,
            {
                "role": "assistant",
                "content": "已展示两条曲线。",
                "property": {
                    "turn_id": "turn-dup",
                    "builtin_property": {"message_id": "msg-dup"},
                    "extra": {GENERATIVE_UI_EXTRA_KEY: list(dup_collector.refs)},
                },
            },
            {"role": "user", "content": "哪条更高？", "property": {"turn_id": "turn-dup-2"}},
        ]
        _, dup_hist, _ = hermes_history.convert_session_context(
            dup_records, session_code="sess-dup-match", username="alice", bk_biz_id=101
        )
        dup_tools = [json.loads(t["content"]) for t in dup_hist if t["role"] == "tool"]
        expected_titles = (
            ["合成 CPU 曲线 A", "合成 CPU 曲线 A", "合成内存曲线 B"]
            if order_label == "A_A_B"
            else ["合成 CPU 曲线 A", "合成内存曲线 B", "合成 CPU 曲线 A"]
        )
        assert [len(item["shown_evidence"]) for item in dup_tools] == [1, 1, 1]
        assert [item["shown_evidence"][0]["title"] for item in dup_tools] == expected_titles
        assert all("publication_ids" not in item for item in dup_tools)


def test_incident_diagnosis_model_receipt_includes_clean_shown_digest_and_followup_preserves_trace_pattern(
    monkeypatch, settings
):
    from contextlib import nullcontext

    from ai_agent.services import hermes_history, observability_tools, tool_presentation
    from ai_agent.services.alert_diagnosis_cards import project_alert_analysis_result
    from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, TurnPublicationCollector
    from kernel_api.unified_mcp import permissions, registry

    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    _mock_user_scope(monkeypatch)
    monkeypatch.setattr(
        observability_tools,
        "inprocess_request_scope",
        lambda u, b: nullcontext(SimpleNamespace(user=u)),
    )
    monkeypatch.setattr(
        registry,
        "get_tool_registry",
        lambda: SimpleNamespace(get=lambda _n: SimpleNamespace(iam_action="view_event_v2", native_only=False)),
    )
    monkeypatch.setattr(
        permissions,
        "session_permission_state",
        lambda *a, **kw: {"authorized": True, "state": "granted", "authorization_source": "native"},
    )
    monkeypatch.setattr(
        permissions, "ensure_session_monitor_business_permission", lambda *_a, **_kw: "view_business_v2"
    )

    projected = project_alert_analysis_result(
        {
            "schema_version": "1.0",
            "subject": {"type": "alert", "alert_id": "17000003310001"},
            "status": "succeeded",
            "source": {
                "type": "incident_analysis",
                "reuse_incident": True,
                "mode": 1,
                "incident_id": "90202",
                "workspace_version_id": 9902,
            },
            "is_mock": False,
            "analysis": {
                "incident_summary": (
                    "**最终结论：[synth_query_api](https://monitor.example.invalid/?workspace_version_id=9902) "
                    "向下游传入非法 9 位时间戳参数导致调用失败。**"
                ),
                "suggestion": "修正上游时间戳参数精度校验",
                "trace_summary": "错误调用集中在 synth_query_api -> synth_ts_engine",
                "logs_summary": "关联日志未见连接超时",
                "tool_call_results": {
                    "alerts_analysis": {"dimension_drill": [{"dimensions": {"service_name": "synth_query_api"}}]},
                    "trace_analysis": {
                        "trace_messages_analysis": [
                            {
                                "app_name": "synth_apm_demo",
                                "service_name": "synth_query_api",
                                "span_name": "POST /ts/query",
                                "pattern": "timestamp must be 10 digits, got 9",
                                "log_count": 32,
                            }
                        ]
                    },
                    "logs_analysis": {
                        "logs_from_alerts": [
                            {"index_set_id": 8101, "pattern": "minor parameter warning", "log_count": 3}
                        ]
                    },
                },
            },
        },
        alert_id="17000003310001",
        components=["report"],
        resource_permission=lambda _tool, _scope: "granted",
    )
    monkeypatch.setattr(tool_presentation, "load_and_project_alert_diagnosis", lambda **kw: deepcopy(projected))

    llm_collector = TurnPublicationCollector(
        session_code="sess-inc-digest", username="alice", tenant_id="default", bk_biz_id=101, turn_id="t-1"
    )
    llm_tool = next(
        t
        for t in tool_presentation.build_generative_ui_tools(llm_collector, for_model=True)
        if t.name == "publish_alert_diagnosis"
    )
    raw_llm_receipt = asyncio.run(llm_tool.handler(alert_id="17000003310001", components=["report"]))
    llm_receipt = json.loads(raw_llm_receipt)
    assert llm_receipt["evidence_summary"] == {
        "incident_id": "90202",
        "dimension_count": 1,
        "trace_count": 1,
        "log_count": 1,
    }
    assert "workspace_version_id" not in raw_llm_receipt
    digest_by_panel = {item["panel"]: item for item in llm_receipt["shown_digest"]}
    assert "非法 9 位时间戳参数" in digest_by_panel["alert_conclusion"]["conclusion_fields"][0]["value"]
    assert digest_by_panel["alert_trace"]["trace_samples"][0]["pattern"] == "timestamp must be 10 digits, got 9"
    assert digest_by_panel["alert_log"]["log_samples"][0]["pattern"] == "minor parameter warning"

    # Public/persisted tool result strips shown_digest so card text never leaks into persisted tool receipts.
    public_json, is_err = tool_presentation.format_public_tool_result("publish_alert_diagnosis", raw_llm_receipt)
    assert is_err is False
    assert "shown_digest" not in json.loads(public_json)

    # Turn 2 history restoration also preserves pattern on alert_trace when demo_log/error is absent.
    llm_collector.bind(assistant_message_id="msg-inc-1")
    records = [
        {"role": "user", "content": "分析告警 17000003310001", "property": {"turn_id": "t-1"}},
        {
            "role": "assistant",
            "content": "",
            "property": {
                "turn_id": "t-1",
                "builtin_property": {
                    "tool_calls": [
                        {
                            "id": "call-inc-1",
                            "function": {
                                "name": "publish_alert_diagnosis",
                                "arguments": '{"alert_id":"17000003310001"}',
                            },
                        }
                    ]
                },
            },
        },
        {
            "role": "tool",
            "content": public_json,
            "property": {"turn_id": "t-1", "builtin_property": {"tool_call_id": "call-inc-1"}},
        },
        {
            "role": "assistant",
            "content": "结合关联故障 #90202，上游传入非法 9 位时间戳。",
            "property": {
                "turn_id": "t-1",
                "builtin_property": {"message_id": "msg-inc-1"},
                "extra": {GENERATIVE_UI_EXTRA_KEY: list(llm_collector.refs)},
            },
        },
        {"role": "user", "content": "这个结论的依据是什么？", "property": {"turn_id": "t-2"}},
    ]
    _, hist, _ = hermes_history.convert_session_context(
        records, session_code="sess-inc-digest", username="alice", bk_biz_id=101
    )
    restored_tool = json.loads(next(m["content"] for m in hist if m["role"] == "tool"))
    trace_ev = next(ev for ev in restored_tool["shown_evidence"] if ev.get("title") == "Trace 分析")
    assert trace_ev["app_name"] == "synth_apm_demo"
    assert trace_ev["trace_samples"][0]["pattern"] == "timestamp must be 10 digits, got 9"

    # Sub-panel re-query returning analysis_task_missing reminds model not to contradict prior shown_evidence.
    monkeypatch.setattr(
        tool_presentation,
        "load_and_project_alert_diagnosis",
        lambda **kw: {
            "status": "analysis_task_missing",
            "hint": "该告警尚无独立分析任务，可按需使用监控工具实时查证。",
        },
    )
    missing_receipt = json.loads(asyncio.run(llm_tool.handler(alert_id="17000003310001", components=["trace"])))
    assert missing_receipt["error"] == "analysis_task_missing"
    assert "shown_evidence" in missing_receipt["message"]
    assert "切勿向用户声称无独立分析任务" in missing_receipt["message"]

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
    assert h_exp.followup_context["app_name"] == "demo-app-2"
    assert h_exp.followup_context["trace_id"] == tid2
    assert h_exp.trace_drilldown_context["mode"] == "unique"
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
    assert h_da.followup_context == {"trace_id": tid1}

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
    assert eff_followup == {"app_name": "demo-app", "trace_id": "a" * 32}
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
            {"id": "t-1", "appName": "demo-app", "traceId": tid, "spanId": sid, "error": "timeout"},
            {"id": "t-bad", "appName": "../bad", "traceId": tid, "spanId": "bad", "error": "x" * 600},
        ]
    }
    decorated = decorate_trusted_card_data("alert_trace", trace_data, is_mock=False)
    fi = decorated["items"][0]["fieldInteractions"]
    assert set(fi.keys()) == {"traceId", "spanId"}
    assert fi["traceId"]["type"] == "link" and fi["traceId"]["target"].startswith("#/trace/home?")
    assert decorated["items"][0]["addToChat"] is True
    assert decorated["items"][0]["addToChatPrompt"]["text"]
    assert "fieldInteractions" not in decorated["items"][1]
    assert "addToChat" not in decorated["items"][1]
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
    assert first_item["fieldInteractions"]["traceId"]["target"].startswith("#/trace/home?")
    assert first_item["fieldInteractions"]["spanId"]["target"].startswith("#/trace/home?")
    assert first_item["addToChat"] is True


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

    # load_and_project_alert_diagnosis prepends 告警问题： on real ready conclusion card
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
    assert loaded_fields[0] == {"label": "告警问题：", "value": "接口错误率突增（告警级别：致命）", "panel": "summary"}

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

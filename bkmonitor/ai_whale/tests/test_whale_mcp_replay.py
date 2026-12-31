"""Exercise the Web AG-UI write path and both MCP consumers with synthetic evidence."""

import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import django
import pytest
from django.apps import apps
from django.conf import settings
from django.core.cache import cache, caches
from django.core.cache.backends.locmem import LocMemCache
from rest_framework.exceptions import PermissionDenied

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ai_whale.tests.offline_settings")
if not apps.ready:
    django.setup()

from ai_agent.services import agui, agui_api, generative_ui, hermes_executor, observability_tools, tool_presentation
from ai_agent.services.alert_diagnosis_cards import project_alert_analysis_result
from ai_agent.services.hermes_history import convert_session_context
from ai_agent.tests.test_alert_log_query import _alert, _fields, _index, _row
from ai_agent.tests.test_generative_ui import _fake_api, _install_fake_hermes
from ai_whale.mcp import executor, sessions
from ai_whale.mcp.coordination import WhaleSessionCoordinator
from ai_whale.mcp.identity import WhaleActor

CODE = "monitor-7-" + "e" * 32
ACTOR = WhaleActor(
    username="user-a",
    tenant_id="system",
    user=SimpleNamespace(username="user-a", is_authenticated=True, tenant_id="system", is_superuser=False),
)


@pytest.fixture
def interface(monkeypatch):
    assert isinstance(caches["default"], LocMemCache)
    cache.clear()
    _install_fake_hermes(monkeypatch)
    monkeypatch.setattr(settings, "AI_WHALE_GENERATIVE_UI_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "AI_WHALE_GENERATIVE_UI_REQUIRE_DB", False, raising=False)
    monkeypatch.setattr(settings, "AI_AGENT_INLINE_OBSERVABILITY_TOOLS_ENABLED", True, raising=False)
    monkeypatch.setattr(generative_ui, "_get_publication_model", lambda: None)
    monkeypatch.setattr(hermes_executor, "require_runtime", lambda: None)
    monkeypatch.setattr(sessions, "authorize_business_id", lambda actor, biz: {"bk_biz_id": biz})
    user = observability_tools.CapturedUserContext(ACTOR.user, ACTOR.username, ACTOR.tenant_id)
    monkeypatch.setattr(observability_tools, "capture_user_context", lambda **kwargs: user)
    records = []
    api = Mock()
    api.rows = records
    api.api_client.api = _fake_api(records)
    api.retrieve_owned_chat_session.return_value = {
        "data": {"session_code": CODE, "bk_biz_id": 7, "bk_tenant_id": "system"}
    }
    api.iter_chat_session_contents.side_effect = lambda *args, **kwargs: list(records)
    yield api
    cache.clear()


def _web_answer(interface, question, *, allow_manual_alert_submission=False):
    interface.rows.append({"role": "user", "content": question, "property": {"turn_id": "web"}})
    history, run = agui_api.prepare_history(interface, CODE, ACTOR.username, bk_biz_id=7)
    response = hermes_executor.create_chat_completion(
        interface,
        session_code=CODE,
        execute_kwargs={"stream": True},
        agent_code="agent",
        username=ACTOR.username,
        temperature=0,
        switch_agent_by_scene=False,
        agui_history=history,
        agui_run=run,
        allow_manual_alert_submission=allow_manual_alert_submission,
        bk_biz_id=7,
    )
    frames = [json.loads(line[6:]) for line in response.streaming_content if line.startswith(b"data: ")]
    assert frames[-1]["type"] == "RUN_FINISHED"
    return frames


@pytest.mark.parametrize("kind", ["direct", "diagnosis", "unattributed"])
def test_real_stream_publication_and_iam_replay(monkeypatch, interface, kind):
    from bkmonitor.documents import AlertDocument

    alert = SimpleNamespace(id="42", bk_tenant_id="system", event=SimpleNamespace(bk_biz_id=7))
    monkeypatch.setattr(AlertDocument, "mget", lambda **kwargs: [alert])
    granted = {"state": "granted", "authorized": True, "authorization_source": "native", "matched_action_id": "read"}
    monkeypatch.setattr(observability_tools, "session_permission_state", lambda *a, **kwargs: granted)
    monkeypatch.setattr("kernel_api.unified_mcp.permissions.session_permission_state", lambda *a, **kwargs: granted)
    reads = {
        "get_alert_info": _alert(),
        "get_alert_log_relations": [_index()],
        "get_index_set_fields": _fields(),
        "search_logs": {"list": [_row()], "total": 1, "done": True},
    }
    monkeypatch.setattr(observability_tools, "dispatch_tool", lambda name, values: reads[name])
    row = {"pattern": "synthetic", "log_count": 1}
    if kind == "diagnosis":
        row["index_set_id"] = 3
    analysis = {
        "status": "succeeded",
        "analysis": {"tool_call_results": {"logs_analysis": {"logs_from_alerts": [row]}}},
    }

    def load(**kwargs):
        return project_alert_analysis_result(
            analysis, components=["log"], alert_id="42", resource_permission=kwargs["resource_permission"]
        )

    monkeypatch.setattr(tool_presentation, "load_and_project_alert_diagnosis", load)
    frames = _web_answer(interface, "告警 42 期间有哪些异常日志？" if kind == "direct" else "查看告警 42 的日志分析")
    assert "whale_iam_scope" not in str(frames)
    if kind == "unattributed":
        assert "synthetic" not in str(frames) + str(interface.rows)
        assert not (interface.rows[-1]["property"].get("extra") or {}).get("generative_ui_publications")
        return
    assert interface.rows[-1]["property"]["extra"]["generative_ui_publications"]
    if kind == "direct":
        scopes = [(r["property"].get("extra") or {}).get("whale_iam_scope") for r in interface.rows]
        assert any(s and s["tool_name"] == "search_logs" and s["tool_args"]["index_set_id"] == 3 for s in scopes)
        assert all(not s or "conditions" not in s["tool_args"] for s in scopes)
    checks = []

    def authorize(actor, biz, name, *, resource_context):
        checks.append(name)
        assert not name.startswith("publish_")
        if name == "search_logs":
            assert resource_context["index_set_id"] == 3

    monkeypatch.setattr(sessions, "authorize_observability_tool", authorize)
    public = _web_history(interface)
    assert "whale_iam_scope" not in str(public) and "evidence_scopes" not in str(public)
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert interface.rows[-1]["content"] in public[-1]["content"] and "generative_ui" in public[-1]["content"]
    assert any(row["role"] == "tool" for row in public)
    assert not result["partial"] and result["answer_text"] == interface.rows[-1]["content"]
    assert result["artifacts"][0]["card_type"] == ("log_records" if kind == "direct" else "alert_log")
    assert "search_logs" in checks and "query_context" not in str(result)
    source_text = interface.rows[-1]["content"]
    _followup(interface, "derived", "card followup")
    scopes = interface.rows[-1]["property"]["extra"]["evidence_scopes"]
    assert any(item.get("publication_id") == result["artifacts"][0]["publication_id"] for item in scopes)
    run = SimpleNamespace(session_code=CODE, bk_biz_id=7, turn_id="next")
    interface.rows.append({"role": "user", "content": "continue", "property": {"turn_id": "next"}})
    owned = interface.retrieve_owned_chat_session.return_value
    assert len(sessions.authorized_model_history(ACTOR, run, owned, interface.rows)) == len(interface.rows)

    def revoked(actor, biz, name, *, resource_context):
        if name == "search_logs":
            raise PermissionDenied()

    monkeypatch.setattr(sessions, "authorize_observability_tool", revoked)
    revoked_web = _web_history(interface)
    assert all(row["role"] == "user" for row in _visible_web(revoked_web))
    assert (
        "synthetic" not in str(revoked_web)
        and source_text not in str(revoked_web)
        and "card followup" not in str(revoked_web)
    )
    assert sessions.authorized_model_history(ACTOR, run, owned, interface.rows) == [interface.rows[-1]]
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert result["partial"] and result["turns"][0]["artifacts"] == []
    assert "synthetic" not in str(result) and source_text not in str(result) and "card followup" not in str(result)


@pytest.mark.parametrize("panel", ["log", "trace"])
@pytest.mark.parametrize(
    ("access", "expected"),
    [
        ("denied", "无权"),
        ("unavailable", "暂时无法核实"),
        ("misconfigured", "暂时无法核实"),
        ("empty", "暂无现成的自动分析结论"),
    ],
)
def test_single_panel_distinguishes_missing_data_from_iam_errors(monkeypatch, interface, panel, access, expected):
    from django.core.exceptions import ImproperlyConfigured
    from kernel_api.unified_mcp import permissions

    def permission(tool, *args, native_only=False, **kwargs):
        if tool.name == "get_alert_info":
            return {"state": "granted", "authorized": True, "authorization_source": "native"}
        assert native_only and tool.name == ("search_logs" if panel == "log" else "search_spans")
        if access == "misconfigured":
            raise ImproperlyConfigured("private IAM settings")
        return {"state": "missing" if access == "denied" else "unavailable", "authorized": False}

    monkeypatch.setattr(permissions, "session_permission_state", permission)
    tools = {
        "logs_analysis": {"logs_from_alerts": [{"index_set_id": 3, "demo_log": "受限样本"}]},
        "trace_analysis": {"trace_messages_analysis": [{"app_name": "demo", "error": "受限样本"}]},
    }
    raw = {"status": "succeeded", "analysis": {"tool_call_results": {} if access == "empty" else tools}}

    def load(**kwargs):
        assert kwargs["components"] == [panel]
        return project_alert_analysis_result(
            raw, components=[panel], alert_id="42", resource_permission=kwargs["resource_permission"]
        )

    monkeypatch.setattr(tool_presentation, "load_and_project_alert_diagnosis", load)
    label = "日志" if panel == "log" else "Trace"
    frames = _web_answer(interface, f"查看告警 42 的{label}分析")
    text = interface.rows[-1]["content"]
    assert expected in text
    if access != "empty":
        assert label in text and "暂无" not in text and "继续查询" not in text
    assert "受限样本" not in str(frames) + str(interface.rows)
    assert "private IAM settings" not in str(frames) + str(interface.rows)


@pytest.mark.parametrize(
    "resource_access", ["unscoped", "denied", "unavailable", "mcp", "no_log_profile", "apm_lookup_error", "grouped"]
)
def test_manual_group_replay_uses_native_alert_access_for_web_and_model(monkeypatch, interface, resource_access):
    from ai_agent.services.alert_diagnosis_cards import normalize_alert_list_data
    from bkmonitor.documents import AlertDocument
    from kernel_api.unified_mcp import permissions

    alert = SimpleNamespace(id="42", bk_tenant_id=ACTOR.tenant_id, event=SimpleNamespace(bk_biz_id=7))
    monkeypatch.setattr(AlertDocument, "mget", lambda **kwargs: [alert])
    monkeypatch.setattr(permissions.settings, "MCP_LOG_IAM_PROFILE", {}, raising=False)
    allowed = True

    scoped = resource_access != "unscoped"
    checked = set()

    def permission(tool, *args, native_only=False, **kwargs):
        if tool.name in {"search_logs", "search_spans"}:
            assert native_only
            assert args[-1] == ({"app_name": "demo"} if tool.name == "search_spans" else {"index_set_id": 3})
            checked.add(tool.name)
            if resource_access == "unavailable":
                raise permissions.AuthorizationUnavailable()
            if resource_access == "grouped" and tool.name == "search_logs":
                permissions._log_resource({"resource_type": "indices"}, 7, {"is_group": True})
            if resource_access == "apm_lookup_error" and tool.name == "search_spans":
                raise RuntimeError("受限应用元数据")
            if resource_access == "no_log_profile" and tool.name == "search_logs":
                permissions._log_iam(ACTOR.user)
            if resource_access == "mcp":
                return {"state": "granted", "authorized": True, "authorization_source": "mcp"}
        granted = allowed and native_only and tool.name == "get_alert_info"
        return {"state": "granted" if granted else "missing", "authorized": granted, "authorization_source": "native"}

    monkeypatch.setattr("kernel_api.unified_mcp.permissions.session_permission_state", permission)
    data, _ = normalize_alert_list_data(
        alerts=[{"id": "43", "title": "关联成员", "severity": 2, "status": "abnormal", "begin_time": 1}]
    )
    raw = {
        "status": "succeeded",
        "source": {"type": "alert_analysis", "trigger_type": "manual"},
        "analysis": {
            "alert_summary": {"alert_cause_reason": "合成结论"},
            "logs_summary": "受限日志摘要",
            "trace_summary": "受限链路摘要",
            "alert_group": {"count": 2, "alert_ids": ["42", "43"]},
            "tool_call_results": {
                "alerts_analysis": {"dimension_drill": [{"dimensions": {"region": "test"}}]},
                "events_analysis": {"changes": [{"event_name": "合成事件"}]},
                "logs_analysis": {
                    "logs_from_alerts": [{"demo_log": "受限日志", **({"index_set_id": 3} if scoped else {})}]
                },
                "trace_analysis": {
                    "trace_messages_analysis": [
                        {"app_name": "demo", "error": "受限链路"},
                        {"app_name": "demo" if scoped else "other", "error": "受限链路"},
                    ]
                },
            },
        },
    }

    def project(**kwargs):
        return project_alert_analysis_result(
            raw,
            components=["report"],
            alert_id="42",
            member_lookup=lambda ids: {"43": data["result"]["alerts"][0]},
            resource_permission=kwargs["resource_permission"],
        )

    load = Mock(side_effect=project)
    monkeypatch.setattr(tool_presentation, "load_and_project_alert_diagnosis", load)
    frames = _web_answer(interface, "重新分析告警 42", allow_manual_alert_submission=True)
    assert load.call_args.kwargs["manual"]
    assert checked == ({"search_logs", "search_spans"} if scoped else set())
    combined_output = str(frames) + str(interface.rows)
    for secret in ("受限应用元数据", "受限日志", "受限链路"):
        assert secret not in combined_output
    if scoped:
        assert "受限证据：" in str(frames)
    visible = ("关联成员", "合成结论", "合成事件")
    assert all(text in str(frames) for text in visible)
    web = _web_history(interface)
    assert all(text in web[-1]["content"] for text in visible)
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert [item["card_type"] for item in result["artifacts"]] == [
        "alert_conclusion",
        "alert_list",
        "alert_dimension",
        "alert_event",
    ]
    assert "requires_alert_view" not in str(result)
    run = SimpleNamespace(session_code=CODE, bk_biz_id=7, turn_id="next")
    owned = interface.retrieve_owned_chat_session.return_value
    interface.rows.append({"role": "user", "content": "continue", "property": {"turn_id": "next"}})
    assert len(sessions.authorized_model_history(ACTOR, run, owned, interface.rows)) == len(interface.rows)

    allowed = False
    assert all(row["role"] == "user" for row in _visible_web(_web_history(interface)))
    assert sessions.authorized_model_history(ACTOR, run, owned, interface.rows) == [interface.rows[-1]]


def test_report_permission_flag_does_not_replace_other_resource_checks(monkeypatch, interface):
    from bkmonitor.documents import AlertDocument

    alert = SimpleNamespace(id="42", bk_tenant_id=ACTOR.tenant_id, event=SimpleNamespace(bk_biz_id=7))
    monkeypatch.setattr(AlertDocument, "mget", lambda **kwargs: [alert])
    check = sessions._artifact_access_checker(ACTOR, 7, check_tool=lambda name, args: name == "get_alert_info")
    context = {"requires_alert_view": True}
    for kind in ("alert_list", "alert_event"):
        assert not check({"card_type": kind, "source_alert_id": "42"})
        assert not check({"card_type": kind, "source_alert_id": "42", "query_context": {"requires_alert_view": "true"}})
        assert not check({"card_type": kind, "query_context": context})
    for kind in ("alert_log", "alert_trace", "metric_series"):
        assert not check({"card_type": kind, "source_alert_id": "42", "query_context": context})
    alert.bk_tenant_id = "other"
    for kind in ("alert_list", "alert_event"):
        assert not check({"card_type": kind, "source_alert_id": "42", "query_context": context})


@pytest.mark.parametrize(
    ("kind", "resource", "required"),
    [("alert_log", {"index_set_id": 3}, "search_logs"), ("alert_trace", {"app_name": "demo"}, "search_spans")],
)
def test_report_resource_panels_require_both_native_grants(monkeypatch, interface, kind, resource, required):
    from bkmonitor.documents import AlertDocument

    alert = SimpleNamespace(id="42", bk_tenant_id=ACTOR.tenant_id, event=SimpleNamespace(bk_biz_id=7))
    monkeypatch.setattr(AlertDocument, "mget", lambda **kwargs: [alert])
    grants = {"get_alert_info", required}

    def permission(tool, request, biz, ctx, *, native_only=False):
        granted = native_only and tool.name in grants
        if tool.name == required:
            granted = granted and resource.items() <= ctx.items()
        return {"state": "granted" if granted else "missing", "authorization_source": "native"}

    monkeypatch.setattr("kernel_api.unified_mcp.permissions.session_permission_state", permission)
    context = {"requires_alert_view": True, **resource}
    card = {"card_type": kind, "source_alert_id": "42", "query_context": context}
    assert sessions._artifact_access_checker(ACTOR, 7)(card)
    assert not sessions._artifact_access_checker(ACTOR, 7)({**card, "query_context": resource})
    assert not sessions._artifact_access_checker(ACTOR, 7)({**card, "query_context": {"requires_alert_view": True}})
    for name in ("get_alert_info", required):
        grants.remove(name)
        assert not sessions._artifact_access_checker(ACTOR, 7)(card)
        grants.add(name)


def _visible_web(rows):
    return [row for row in rows if row.get("role") != "hidden"]


def _web_history(interface):
    return agui_api.frontend_history(
        {"data": interface.rows},
        session_code=CODE,
        username=ACTOR.username,
        bk_biz_id=7,
        session=interface.retrieve_owned_chat_session.return_value,
    )


def _stream_tools(interface, collector, calls):
    interface.rows.append({"role": "user", "content": "question", "property": {"turn_id": collector.turn_id}})
    history, run = agui_api.prepare_history(interface, CODE, ACTOR.username, bk_biz_id=7)
    chunks = []
    for i, (name, arguments, result) in enumerate(calls):
        call = SimpleNamespace(id=f"call-{i}", name=name, arguments=arguments, result=result)
        chunks.append("data: " + json.dumps({"event": "think", "tool_call": agui.public_tool_call(call, "end")}))
    chunks.extend(['data: {"event":"text","content":"answer"}', 'data: {"event":"done"}'])
    frames = list(agui.stream_events(CODE, iter(chunks), history, run, Mock(), generative_ui_collector=collector))
    assert "RUN_FINISHED" in frames[-1] and "_result_ref" not in str(frames)
    return interface.rows[-1]["property"].get("extra", {})


@pytest.fixture
def collector(interface):
    return generative_ui.TurnPublicationCollector(
        session_code=CODE, username=ACTOR.username, tenant_id=ACTOR.tenant_id, bk_biz_id=7, turn_id="stream"
    )


@pytest.mark.parametrize("serialized", [False, True])
def test_large_tool_receipt_keeps_server_reference_outside_clipped_display(
    monkeypatch, interface, collector, serialized
):
    check = Mock()
    monkeypatch.setattr(sessions, "authorize_observability_tool", check)
    ref = collector.evidence_store.record("search_logs", {}, arguments={"index_set_id": 3})
    receipt = {"data": "x" * 18000, "result_ref": ref}
    args = {"tool_name": "search_logs", "tool_args": {"index_set_id": 8}}
    extra = _stream_tools(
        interface, collector, [("execute_tool", args, json.dumps(receipt) if serialized else receipt)]
    )
    assert "已截断" in interface.rows[-2]["content"] and ref not in interface.rows[-2]["content"]
    assert extra["evidence_scopes"] == [{"tool_name": "search_logs", "tool_args": {"bk_biz_id": 7, "index_set_id": 3}}]
    assert sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)["answer_text"] == "answer"
    check.assert_called_once_with(ACTOR, 7, "search_logs", resource_context={"bk_biz_id": 7, "index_set_id": 3})
    check.side_effect = PermissionDenied()
    hidden = _web_history(interface)
    assert _visible_web(hidden) == [interface.rows[0]]
    assert "answer" not in str(hidden) and "已截断" not in str(hidden)


@pytest.mark.parametrize(("allowed", "time_field"), [(True, "@timestamp"), (True, None), (False, None)])
def test_log_histogram_rechecks_index_and_replays_without_another_read(
    monkeypatch, interface, collector, allowed, time_field
):
    from asgiref.sync import async_to_sync
    from bkm_space import utils
    from bkmonitor.utils.request import get_request
    from kernel_api.resource import mcp_uq
    from kernel_api.unified_mcp import permissions

    checks, queries = [], []

    def authorize(tool, request, phase, client, iam_query, biz_id):
        checks.append(
            (tool.name, request.user.username, request.user.tenant_id, biz_id, iam_query.resources[0].id, phase)
        )
        return allowed

    def query(operation, params):
        queries.append((operation, get_request().user.username, params))
        return {"series": [{"values": [[1704067200, 7], [1704067260, 5]]}]}

    index = {
        "index_set_id": 3,
        "bk_biz_id": 7,
        "space_uid": "space",
        "is_group": False,
        "is_platform_index": False,
        "time_field": time_field,
    }
    catalog = Mock(return_value=[index])
    monkeypatch.setattr(permissions, "log_index_sets", catalog)
    monkeypatch.setattr(permissions, "_validate_business_scope", Mock())
    monkeypatch.setattr(permissions, "_business_resource", Mock())
    monkeypatch.setattr(permissions, "_monitor_permission", Mock())
    monkeypatch.setattr(permissions, "_log_iam", Mock())
    monkeypatch.setattr(permissions, "_checked_permission", authorize)
    monkeypatch.setattr(utils, "bk_biz_id_to_space_uid", lambda biz: "space")
    monkeypatch.setattr(utils, "space_uid_to_bk_biz_id", lambda uid: 7)
    monkeypatch.setattr(mcp_uq, "query_uq", query)
    monkeypatch.setattr(sessions, "authorize_observability_tool", Mock())
    filters = {"field_list": [{"field_name": "__dist_05", "op": "eq", "value": ["example"]}]}
    args = {"query_string": "error", "conditions": filters, "limit": 1, "offset": 2}
    ref = collector.evidence_store.record(
        "search_logs",
        {"total": 12, "list": [{"log": "example"}]},
        arguments=args,
        resource_scope={"index_set_id": 3, "target_type": "index_set"},
        time_window={"start_utc": "2024-01-01T00:00:00+00:00", "end_utc": "2024-01-01T00:02:00+00:00"},
    )
    tools = tool_presentation.build_generative_ui_tools(collector)
    publish = next(t.handler for t in tools if t.name == "publish_log_records_card")
    assert not queries
    assert json.loads(async_to_sync(publish)(result_ref=ref))["status"] == "staged"
    assert checks == [("search_logs", ACTOR.username, ACTOR.tenant_id, 7, "3", "native")]
    catalog.assert_called_once()
    if allowed:
        ((operation, user, params),) = queries
        assert (operation, user, params["space_uid"]) == ("query_reference", ACTOR.username, "space")
        assert (params["start_time"], params["end_time"], params["step"]) == ("1704067200000", "1704067320000", "1m")
        (item,) = params["query_list"]
        assert item["table_id"] == "bklog_index_set_3_clustered"
        assert item["field_name"] == (time_field or "dtEventTimeStamp")
        assert item["query_string"] == "error" and item["conditions"] == filters
        assert item["function"] == [{"method": "count"}, {"method": "date_histogram", "window": "1m"}]
        assert not {"limit", "offset", "order_by"}.intersection(params.keys() | item.keys())
    _stream_tools(
        interface, collector, [("execute_tool", {"tool_name": "search_logs", "tool_args": args}, {"result_ref": ref})]
    )
    history = str(_web_history(interface))
    assert "example" in history and "matchCount" in history and ("1704067260000" in history) == allowed
    assert len(queries) == int(allowed)


@pytest.mark.parametrize("tool", ["search_logs", "analyze_field"])
@pytest.mark.parametrize("supplied", [False, True])
def test_scene_replay_checks_all_routed_indices_and_ignores_caller_index(
    monkeypatch, interface, collector, tool, supplied
):
    from asgiref.sync import async_to_sync
    from ai_agent.services.component_tools import query_context_from_evidence
    from kernel_api.resource import log_search

    grant = {"state": "granted", "authorization_source": "native", "matched_action_id": "read"}
    monkeypatch.setattr(observability_tools, "session_permission_state", lambda *a, **kw: grant)
    catalog = [{"index_set_id": 4, "indices": [{"result_table_id": "physical"}]}]
    monkeypatch.setattr(observability_tools, "log_index_sets", lambda user, biz: catalog)
    monkeypatch.setattr(log_search, "bk_biz_id_to_space_uid", lambda biz: "space")
    payload = {"result_table_id": ["bklog_index_set_3", "physical", "physical"]}
    if tool == "search_logs":
        payload.update({"list": [{"log": "sample", "__index_set_id__": 3}], "total": 2})
    else:
        payload["series"] = []
    api = Mock(return_value=payload)
    monkeypatch.setattr(log_search, "call_log_api", api)
    handlers = observability_tools.build_inline_observability_tools(
        bk_biz_id=7, evidence_store=collector.evidence_store
    )
    execute = next(t.handler for t in handlers if t.name == "execute_tool")
    conditions = [[{"field_name": "scene", "op": "eq", "value": ["sample"]}]]
    values = {"target_type": "scene", "table_id_conditions": conditions}
    if supplied:
        values["index_set_id"] = 8
    if tool == "search_logs":
        values["keep_columns"] = ["log"]
    else:
        values.update(field_name="level", order_by="value")
    args = {"tool_name": tool, "tool_args": values, "time_range": {"lookback": 5, "unit": "minutes"}}
    receipt = execute(**args)
    assert receipt.get("status") == "success", receipt
    assert api.call_args.kwargs["table_id_conditions"] == conditions and "index_set_id" not in api.call_args.kwargs
    assert "_resource_scope" not in receipt
    entry = collector.evidence_store.get(receipt["result_ref"])
    expected = {"target_type": "scene", "index_set_ids": [3, 4]}
    assert entry["resource_scope"] == expected
    context = query_context_from_evidence(entry)
    assert expected.items() <= context.items() and "index_set_id" not in context
    if tool == "search_logs":
        tools = tool_presentation.build_generative_ui_tools(collector)
        publish = next(t.handler for t in tools if t.name == "publish_log_records_card")
        assert json.loads(async_to_sync(publish)(result_ref=receipt["result_ref"]))["status"] == "staged"
    extra = _stream_tools(interface, collector, [("execute_tool", args, receipt)])
    scope = {"tool_name": tool, "tool_args": {"bk_biz_id": 7, **expected}}
    assert scope in extra["evidence_scopes"] and "table_id_conditions" not in str(extra)
    checks = []
    denied = set()

    def authorize(actor, biz, name, *, resource_context):
        index = resource_context["index_set_id"]
        checks.append((name, index))
        if index in denied:
            raise PermissionDenied()

    monkeypatch.setattr(sessions, "authorize_observability_tool", authorize)
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert not result["partial"] and result["answer_text"] == "answer"
    assert set(checks) == {(tool, 3), (tool, 4)}
    assert bool(result["artifacts"]) == (tool == "search_logs")
    _followup(interface, "next", "derived")
    assert scope in interface.rows[-1]["property"]["extra"]["evidence_scopes"]
    denied.add(4)
    revoked_web = _web_history(interface)
    assert all(row["role"] == "user" for row in _visible_web(revoked_web))
    assert "derived" not in str(revoked_web) and "answer" not in str(revoked_web)
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert result["partial"] and "derived" not in str(result) and not result["turns"][0]["artifacts"]
    assert len(_followup(interface, "more", "fresh").model_records) == 1


@pytest.mark.parametrize("tool", ["search_logs", "analyze_field"])
def test_scene_cannot_fall_back_to_caller_index_or_incomplete_table_mapping(monkeypatch, interface, collector, tool):
    monkeypatch.setattr(observability_tools, "log_index_sets", lambda user, biz: [])
    for route in (
        {"result_table_id": ["bklog_index_set_3", "unknown"]},
        {"result_table_id": ["bklog_index_set_3"], "is_partial": True},
        {"index_set_ids": [3, True]},
        {"list": [{"__index_set_id__": 3}]},
    ):
        assert observability_tools._scene_index_set_ids(route, ACTOR.user, 7) == []
    assert observability_tools._scene_index_set_ids({"index_set_ids": [4, 3, 4]}, ACTOR.user, 7) == [3, 4]
    authorize = Mock()
    monkeypatch.setattr(sessions, "authorize_observability_tool", authorize)
    check = sessions._history_tool_access_checker(ACTOR, 7)
    values = {"target_type": "scene", "index_set_id": 8}
    for ids in (None, [], [True], [0], ["3"]):
        assert not check(tool, {**values, "index_set_ids": ids})
    authorize.assert_not_called()
    assert check(tool, {"target_type": "index_set", "index_set_id": 8})
    # A pre-fix receipt may have retained only the caller index in both attestations.
    ref = collector.evidence_store.record(tool, {}, arguments={"index_set_id": 8})
    args = {"tool_name": tool, "tool_args": values}
    _stream_tools(interface, collector, [("execute_tool", args, {"result_ref": ref})])
    assert sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)["partial"]
    assert _visible_web(_web_history(interface)) == [interface.rows[0]]


@pytest.mark.parametrize("error", ["timeout", "permission_denied"])
def test_timeline_survives_failed_supplement_but_not_alert_revocation(monkeypatch, interface, error):
    from ai_agent.tests.test_alert_instances import _service

    alert = _service()
    summary = {key: alert[key] for key in ("status", "begin_time", "end_time")}
    summary.update(alert_id="42", timeline="告警 42 已恢复。")
    diagnosis = {"status": "analysis_task_missing", "alert_summary": summary}
    monkeypatch.setattr(tool_presentation, "load_and_project_alert_diagnosis", lambda **kw: diagnosis)
    monkeypatch.setattr(
        "kernel_api.unified_mcp.permissions.session_permission_state", lambda *a, **kw: {"authorized": True}
    )
    monkeypatch.setattr(observability_tools, "_action_display_name", lambda action: action)
    monkeypatch.setattr(observability_tools, "dispatch_tool", lambda name, args: alert)
    granted = {"state": "granted", "authorization_source": "native", "matched_action_id": "read"}

    def permit(tool, *a, **kw):
        if tool.name == "execute_range_query":
            if error == "permission_denied":
                return {"state": "missing"}
            raise AssertionError("timed-out query should never execute")
        return granted

    monkeypatch.setattr(observability_tools, "session_permission_state", permit)
    if error == "timeout":
        clock = Mock()
        clock.monotonic.return_value = float("inf")
        monkeypatch.setattr(observability_tools, "time", clock)
    _web_answer(interface, "帮我分析告警ID为42的告警事件")
    answer = interface.rows[-1]["content"]
    assert "已恢复" in answer and error in interface.rows[-2]["content"]
    assert interface.rows[-3]["property"]["extra"] == {"whale_no_evidence": True}
    check = Mock()
    monkeypatch.setattr(sessions, "authorize_observability_tool", check)
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert not result["partial"] and result["answer_text"] == answer and result["tools"][-1]["status"] == "failed"
    assert {c.args[2] for c in check.call_args_list} == {"get_alert_info"}
    assert "whale_no_evidence" not in str(_web_history(interface))
    check.side_effect = PermissionDenied()
    assert answer not in str(sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface))
    check.side_effect = None
    interface.rows[-2]["status"] = "complete"
    assert sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)["partial"]


@pytest.mark.parametrize("receipt", [{"status": "success"}, {"isError": True, "error": "timeout", "data": [1]}])
def test_unattested_tool_output_is_not_a_confirmed_failure(interface, collector, receipt, monkeypatch):
    monkeypatch.setattr(sessions, "authorize_observability_tool", Mock())
    args = {"tool_name": "search_logs", "tool_args": {"index_set_id": 3}}
    extra = _stream_tools(interface, collector, [("execute_tool", args, receipt)])
    assert "evidence_scopes" not in extra and "whale_no_evidence" not in str(interface.rows)
    assert sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)["partial"]
    assert _visible_web(_web_history(interface)) == [interface.rows[0]]


@pytest.mark.parametrize("mixed", [True, False])
def test_permission_probe_rechecks_its_target_and_preserves_other_queries(monkeypatch, interface, collector, mixed):
    from kernel_api.unified_mcp import permissions

    monkeypatch.setattr(permissions, "_validate_business_scope", Mock())
    checked = []

    def probe(tool, request, biz, context, **kwargs):
        checked.append((tool.name, request.user.username, biz, context))
        return {"state": "missing", "authorized": False}

    monkeypatch.setattr(observability_tools, "session_permission_state", probe)
    authorize = Mock()
    monkeypatch.setattr(sessions, "authorize_observability_tool", authorize)
    args = {"tool_name": "search_logs", "resource_context": {"index_set_id": 8}}
    calls = [("lookup_permissions", args, {"authorized": False, "bk_biz_id": "7"})]
    if mixed:
        ref = collector.evidence_store.record("search_logs", {}, arguments={"index_set_id": 3})
        calls.append(("execute_tool", {"tool_name": "search_logs"}, {"result_ref": ref}))
    extra = _stream_tools(interface, collector, calls)
    assert {"tool_name": "lookup_permissions", "tool_args": args} in extra["evidence_scopes"]
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert result["answer_text"] == "answer" and not result["partial"]
    assert checked == [("search_logs", ACTOR.username, 7, {"index_set_id": 8})]
    assert [c.args[2] for c in authorize.call_args_list] == (["search_logs"] if mixed else [])
    _followup(interface, "derived", "followup")
    assert extra["evidence_scopes"] == interface.rows[-1]["property"]["extra"]["evidence_scopes"]
    if mixed:
        authorize.side_effect = PermissionDenied()
        assert sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)["partial"]
        authorize.side_effect = None
    monkeypatch.setattr(observability_tools, "session_permission_state", Mock(side_effect=PermissionDenied()))
    assert not any(row["role"] != "user" for row in _visible_web(_web_history(interface)))


def test_permission_probe_cannot_cross_business_or_impersonate_user(monkeypatch):
    probe = Mock()
    monkeypatch.setattr(observability_tools.InlineObservabilitySession, "call", probe)
    check = sessions._turn_access_checker(ACTOR, 7)
    assert not check([("lookup_permissions", {"bk_biz_id": 8})], [])
    other = sessions._turn_access_checker(WhaleActor("other", ACTOR.tenant_id, ACTOR.user), 7)
    assert not other([("lookup_permissions", {})], [])
    probe.assert_not_called()


def test_empty_trace_replay_requires_server_confirmation_and_alert_access(monkeypatch, interface, collector):
    authorize = Mock()
    monkeypatch.setattr(sessions, "authorize_observability_tool", authorize)
    args = {"tool_name": "get_alert_traces", "tool_args": {"alert_id": "42"}}
    ref = collector.evidence_store.record(
        "get_alert_traces", {"list": []}, arguments=args["tool_args"], resource_scope={"no_apm_target": True}
    )
    _stream_tools(interface, collector, [("execute_tool", args, {"result_ref": ref})])
    assert _web_history(interface)[-1]["content"] == "answer"
    assert {c.args[2] for c in authorize.call_args_list} == {"get_alert_info", "get_alert_traces"}
    authorize.side_effect = PermissionDenied()
    assert _visible_web(_web_history(interface)) == [interface.rows[0]]
    authorize.side_effect = None
    call = interface.rows[1]["property"]
    call["extra"].clear()
    args["tool_args"]["no_apm_target"] = True
    call["builtin_property"]["tool_calls"][0]["function"]["arguments"] = json.dumps(args)
    assert sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)["partial"]


def test_web_resource_checks_identity_and_live_iam_before_returning_tool_rows(monkeypatch, interface):
    from ai_agent.services import metrics_reporter
    from ai_whale.resources import resources

    monkeypatch.setattr(resources, "aidev_interface", interface)
    monkeypatch.setattr(resources, "get_request_username", lambda: ACTOR.username)
    monkeypatch.setattr(metrics_reporter, "get_request_username", lambda: ACTOR.username)
    check = Mock()
    monkeypatch.setattr(sessions, "authorize_observability_tool", check)
    _followup(interface, "protected", "log evidence", index=3)
    legacy = {"role": "assistant", "content": "ordinary"}
    interface.rows.insert(0, legacy)
    resource = resources.GetChatSessionContentsResource()
    args = {"session_code": CODE, "bk_biz_id": 7}
    visible = resource.perform_request(args)
    assert visible[-1]["content"] == "log evidence" and any(row["role"] == "tool" for row in visible)
    check.assert_called_once_with(ACTOR, 7, "search_logs", resource_context={"bk_biz_id": 7, "index_set_id": 3})
    interface.rows.append({"role": "tool", "content": "orphan", "property": {"turn_id": "orphan"}})
    assert resource.perform_request({"session_code": CODE}) == visible
    check.side_effect = PermissionDenied()
    denied_rows = resource.perform_request(args)
    assert _visible_web(denied_rows) == [legacy, interface.rows[1]]
    assert "log evidence" not in str(denied_rows) and "tool_calls" not in str(denied_rows)
    # Hidden rows preserve exact record IDs as safe role="hidden" placeholders so deleteTurn/resend can delete them.
    hidden_ids = [row["id"] for row in denied_rows if row["role"] == "hidden"]
    expected_hidden_ids = [row["id"] for row in interface.rows[2:] if row.get("id") is not None]
    assert hidden_ids == expected_hidden_ids and hidden_ids
    check.side_effect = None
    assert _visible_web(resource.perform_request({**args, "bk_biz_id": 8})) == [legacy, interface.rows[1]]
    interface.retrieve_owned_chat_session.return_value["data"]["bk_tenant_id"] = "other"
    assert _visible_web(resource.perform_request(args)) == [legacy, interface.rows[1]]


@pytest.mark.parametrize("hidden", ["revoked", "missing_card", "partial", "none"])
def test_short_question_never_crosses_a_filtered_turn(monkeypatch, interface, hidden):
    from ai_agent.services import alert_followup

    check = Mock()
    monkeypatch.setattr(sessions, "authorize_observability_tool", check)
    collector = generative_ui.TurnPublicationCollector(
        session_code=CODE, username=ACTOR.username, bk_biz_id=7, tenant_id=ACTOR.tenant_id
    )
    for turn, alert_id in (("first", "41"), ("second", "42")):
        history = _followup(
            interface, turn, "done", question=f"分析告警 {alert_id}", index=3 if turn == "second" else None
        )
        history.direct_alert_id = alert_id
        alert_followup.remember_alert(history, collector, "done")
    if hidden == "revoked":

        def authorize(actor, biz, name, *, resource_context):
            if name == "search_logs":
                raise PermissionDenied()

        check.side_effect = authorize
    elif hidden == "missing_card":
        interface.rows[-1]["property"]["extra"]["generative_ui_publications"] = ["missing"]
    elif hidden == "partial":
        interface.rows.insert(-1, {"role": "hidden", "property": {"turn_id": "second"}})
    current = _followup(interface, "third", "next", question="恢复了吗")
    resolved = alert_followup.resolve_suggested_alert(current, collector)
    if hidden == "none":
        assert resolved == "42"
    else:
        assert current.previous_exchange is None and resolved is None


@pytest.mark.parametrize("entry", ["worker", "web"])
def test_hermes_filters_both_legacy_and_revoked_evidence_before_model_preparation(monkeypatch, interface, entry):
    from aidev_agent.services import agent
    from ai_agent.services import metrics_reporter
    from ai_whale.resources import resources

    if entry == "worker":
        run, _ = WhaleSessionCoordinator.reserve_mcp_run(
            tenant_id=ACTOR.tenant_id,
            username=ACTOR.username,
            bk_biz_id=7,
            session_code=CODE,
            idempotency_key="ask",
            normalized_input={"message": "next"},
        )
        assert WhaleSessionCoordinator.mark_run_queued(run)
    else:
        run = SimpleNamespace(turn_id="web", user_message_id="web-user")

    def row(turn, role, content, **builtin):
        return {"role": role, "content": content, "property": {"turn_id": turn, "builtin_property": builtin}}

    interface.rows.extend([row("old", "assistant", "unattributed"), row("hidden", "hidden-assistant", "hidden")])
    for index in (3, 4):
        turn = str(index)
        call = {"id": turn, "function": {"name": "search_logs", "arguments": {"index_set_id": index}}}
        interface.rows.extend(
            [
                row(turn, "user", f"question-{turn}"),
                row(turn, "assistant", "", tool_calls=[call]),
                row(turn, "tool", f"result-{turn}", tool_call_id=turn),
                row(turn, "assistant", f"answer-{turn}"),
            ]
        )
        # A final row cannot erase a dependency recorded by a preceding tool.
        interface.rows[-1]["property"]["extra"] = {"evidence_scopes": []}
    interface.rows.append(row(run.turn_id, "user", "next", message_id=run.user_message_id))

    def authorize(actor, biz, name, *, resource_context):
        if resource_context["index_set_id"] == 4:
            raise PermissionDenied()

    monkeypatch.setattr(sessions, "authorize_observability_tool", authorize)
    monkeypatch.setattr(executor, "authorize_business_id", Mock())
    monkeypatch.setattr(executor, "_get_aidev_interface", lambda: interface)
    monkeypatch.setattr(settings, "AI_WHALE_GENERATIVE_UI_ENABLED", False)
    monkeypatch.setattr(settings, "AI_AGENT_INLINE_OBSERVABILITY_TOOLS_ENABLED", False)
    factory = Mock()
    factory.return_value._build_from_session.return_value = {
        "session_context_data": list(interface.rows),
        "agent_code": "agent",
        "switch_agent": False,
    }
    monkeypatch.setattr(agent, "AgentInstanceFactory", factory)
    captured = []

    def stream(self):
        captured.append(convert_session_context(self.context))
        yield 'data: {"event":"text","content":"ok"}\n\n'
        yield 'data: {"event":"done","content":"ok"}\n\n'

    monkeypatch.setattr(hermes_executor.HermesChatExecutor, "execute_stream", stream)
    interface.create_chat_completion.side_effect = lambda **kw: hermes_executor.create_chat_completion(interface, **kw)
    if entry == "worker":
        assert executor.execute_run(run.request_id) == "succeeded"
    else:
        monkeypatch.setattr(resources, "aidev_interface", interface)
        monkeypatch.setattr(resources, "get_request_username", lambda: ACTOR.username)
        monkeypatch.setattr(metrics_reporter, "get_request_username", lambda: ACTOR.username)
        monkeypatch.setattr(resources, "get_agent_code_by_scenario_route", lambda: settings.AIDEV_AGENT_APP_CODE)
        monkeypatch.setattr(settings, "AIDEV_AGENT_LLM_DEFAULT_TEMPERATURE", 0, raising=False)
        response = resources.CreateChatCompletionResource().perform_request(
            {"session_code": CODE, "bk_biz_id": 7, "execute_kwargs": {"stream": True}}
        )
        assert b"RUN_FINISHED" in b"".join(response.streaming_content)
    assert interface.rows[-1]["property"]["extra"]["evidence_scopes"] == [
        {"tool_name": "search_logs", "tool_args": {"index_set_id": 3}}
    ]
    prompt, history, message = captured[0]
    assert prompt is None and message == "next"
    assert "result-3" in str(history) and "answer-3" in str(history)
    assert all(secret not in str(history) for secret in ("unattributed", "hidden", "result-4", "answer-4"))


@pytest.mark.parametrize("question", ["重新分析告警 42", "重新分析告警 ID 为 42", "手动分析告警id：42"])
def test_mcp_manual_alert_question_cannot_create_a_task(monkeypatch, interface, question):
    from ai_agent.services import direct_diagnosis

    monkeypatch.setattr(executor, "authorize_business_id", Mock())
    monkeypatch.setattr(executor, "_get_aidev_interface", lambda: interface)
    interface.create_chat_completion.side_effect = lambda **kw: hermes_executor.create_chat_completion(interface, **kw)
    submission = Mock(side_effect=AssertionError("MCP must not submit an analysis"))
    monkeypatch.setattr(direct_diagnosis, "ManualAlertSubmission", submission)
    run, _ = WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id=ACTOR.tenant_id,
        username=ACTOR.username,
        bk_biz_id=7,
        session_code=CODE,
        idempotency_key="readonly",
        normalized_input={"message": question},
    )
    interface.rows.append(
        {
            "role": "user",
            "content": question,
            "property": {"turn_id": run.turn_id, "builtin_property": {"message_id": run.user_message_id}},
        }
    )
    assert WhaleSessionCoordinator.mark_run_queued(run)
    assert executor.execute_run(run.request_id) == "succeeded"
    submission.assert_not_called()
    assert "未发起分析" in interface.rows[-1]["content"]
    assert "manual_alert_task" not in interface.rows[-1]["property"].get("extra", {})
    if "ID 为" in question:
        interface.rows[-1]["tool_calls"] = "[]"
    if "id：" in question:
        interface.rows[-1]["property"].setdefault("builtin_property", {})["tool_calls"] = "[]"
    denied = Mock(side_effect=PermissionDenied())
    monkeypatch.setattr(sessions, "authorize_observability_tool", denied)
    saved = sessions.get_whale_session(ACTOR, request_id=run.request_id, interface=interface)
    assert not saved["partial"] and "未发起分析" in saved["answer_text"]
    denied.assert_not_called()

    from ai_agent.services.agui_history import EVIDENCE_SCOPES_KEY, NO_EVIDENCE_KEY, EvidenceScopes

    reply = interface.rows[-1]
    extra = reply["property"]["extra"]
    assert extra[NO_EVIDENCE_KEY] and extra[EVIDENCE_SCOPES_KEY] == []
    scopes = EvidenceScopes()
    for row in interface.rows:
        scopes.observe(row)
    assert scopes.snapshot() == []
    if "ID 为" in question:
        # 客户端标记或改写过的回答不能免除告警证据检查。
        reply["content"] += "附加内容"
        denied.reset_mock()
        hidden = sessions.get_whale_session(ACTOR, request_id=run.request_id, interface=interface)
        assert "附加内容" not in hidden["answer_text"]
        denied.assert_called()


@pytest.mark.parametrize("scenario", ["denied", "other_alert", "other_turn", "newer_question", "other_user"])
def test_manual_progress_survives_web_evidence_filter(monkeypatch, interface, scenario):
    from ai_agent.services.agui_history import EVIDENCE_SCOPES_KEY
    from ai_agent.services.direct_diagnosis import manual_diagnosis_request

    task_id = "alert-v1-" + "b" * 32
    extra = {
        "manual_alert_task": {"alert_id": "43" if scenario == "other_alert" else "42", "analysis_id": task_id},
        EVIDENCE_SCOPES_KEY: [{"tool_name": "get_alert_info", "tool_args": {"id": "42"}}],
    }
    interface.rows.extend(
        [
            {"role": "user", "content": "重新分析告警 42", "property": {"turn_id": "start"}},
            {
                "role": "assistant",
                "content": "private answer",
                "status": "complete",
                "property": {"turn_id": "other" if scenario == "other_turn" else "start", "extra": extra},
            },
        ]
    )
    if scenario == "newer_question":
        interface.rows.append({"role": "user", "content": "另一条问题", "property": {"turn_id": "other"}})
    interface.rows.append({"role": "user", "content": "查看告警 42 的分析进度", "property": {"turn_id": "progress"}})
    denied = Mock(side_effect=PermissionDenied())
    monkeypatch.setattr(sessions, "authorize_observability_tool", denied)
    username = "other" if scenario == "other_user" else ACTOR.username
    history_filter, reader = sessions.web_history_access(CODE, username, 7)
    history, _ = agui_api.prepare_history(
        interface, CODE, username, bk_biz_id=7, run=Mock(), history_filter=history_filter, alert_reader=reader
    )
    assert "private answer" not in str(history.model_records)
    assert task_id not in str(history.model_records)
    if scenario == "denied":
        denied.assert_called()
        assert history.previous_exchange is None
    assert manual_diagnosis_request(history, "42") == ("progress", task_id if scenario == "denied" else "")


@pytest.mark.parametrize("path", ["graph", "traces"])
def test_mcp_inline_direct_answer_rechecks_the_selected_resource(monkeypatch, interface, path):
    from ai_agent.tests.test_alert_log_query import _traces
    from ai_agent.tests.test_inline_observability_tools import _trend_alert
    from ai_whale.mcp import alert_evidence, identity

    granted = {"state": "granted", "authorized": True, "authorization_source": "native", "matched_action_id": "read"}
    monkeypatch.setattr(observability_tools, "session_permission_state", lambda *a, **kwargs: granted)
    monkeypatch.setattr(settings, "USE_TZ", True)
    monkeypatch.setattr(executor, "authorize_business_id", Mock())
    monkeypatch.setattr(executor, "_get_aidev_interface", lambda: interface)
    interface.create_chat_completion.side_effect = lambda **kw: hermes_executor.create_chat_completion(interface, **kw)
    reads = {
        "get_alert_info": _trend_alert() if path == "graph" else _alert(),
        "get_alert_log_relations": [_index()],
        "get_index_set_fields": _fields(),
        "search_logs": {"list": [_row()], "total": 1, "done": True},
    }
    checked = []

    def authorize(actor, biz, name, *, resource_context):
        checked.append((name, resource_context))

    monkeypatch.setattr(identity, "authorize_observability_tool", authorize)
    monkeypatch.setattr(observability_tools, "dispatch_tool", lambda name, args: reads[name])
    if path == "graph":
        question = "查看告警 42 的指标趋势"
        metric = {"data_source_label": "custom", "data_type_label": "time_series"}
        strategy = {"items": [{"query_configs": [metric]}]}
        alert = SimpleNamespace(id="42", event=SimpleNamespace(bk_biz_id=7), strategy=strategy)
        log = {"data_source_label": "bk_log_search", "data_type_label": "time_series", "index_set_id": 8}

        def graph(*, authorize_graph, **kwargs):
            authorize_graph(alert, {"bk_biz_id": 7, "include_trace": False, "query_configs": [log]})
            return {"series": [{"target": "series", "datapoints": [[9, 1700000040], [0, 1700000100]]}]}

        monkeypatch.setattr(observability_tools, "_read_alert_graph", graph)
        target = "search_logs", {"bk_biz_id": 7, "index_set_id": 8}
    else:
        question = "告警 42 的错误日志能和 Trace 对上吗？"
        reader = Mock(return_value=(_traces(), {"app_name": "demo"}))
        monkeypatch.setattr(alert_evidence, "_read_authorized_traces", reader)
        target = "search_spans", {"bk_biz_id": 7, "app_name": "demo", "alert_id": "42"}
    run, _ = WhaleSessionCoordinator.reserve_mcp_run(
        tenant_id=ACTOR.tenant_id,
        username=ACTOR.username,
        bk_biz_id=7,
        session_code=CODE,
        idempotency_key="ask",
        normalized_input={"message": question},
    )
    interface.rows.append(
        {
            "role": "user",
            "content": question,
            "property": {"turn_id": run.turn_id, "builtin_property": {"message_id": run.user_message_id}},
        }
    )
    assert WhaleSessionCoordinator.mark_run_queued(run)
    assert executor.execute_run(run.request_id) == "succeeded"
    if path == "graph":
        assert target in checked
    else:
        reader.assert_called_once_with(ACTOR, 7, "42")
    checked.clear()
    monkeypatch.setattr(sessions, "authorize_observability_tool", authorize)
    result = sessions.get_whale_session(ACTOR, request_id=run.request_id, interface=interface)
    assert not result["partial"] and result["answer_text"] and target in checked

    def revoke(actor, biz, name, *, resource_context):
        if (name, resource_context) == target:
            raise PermissionDenied()

    monkeypatch.setattr(sessions, "authorize_observability_tool", revoke)
    denied = sessions.get_whale_session(ACTOR, request_id=run.request_id, interface=interface)
    assert denied["partial"] and not denied["artifacts"] and result["answer_text"] not in str(denied)


def _followup(interface, turn, answer, *, index=None, question="continue", context=None):
    run = SimpleNamespace(session_code=CODE, bk_biz_id=7, turn_id=turn)
    user = {"role": "user", "content": question, "property": {"turn_id": turn}}
    if context:
        user["property"]["extra"] = {"context": context}
    interface.rows.append(user)
    history, handle = agui_api.prepare_history(
        interface,
        CODE,
        ACTOR.username,
        bk_biz_id=7,
        mark_final_answer=True,
        history_filter=lambda session, rows: sessions.authorized_model_history(ACTOR, run, session, rows),
    )
    try:
        if index:
            history.evidence_store = generative_ui.TurnEvidenceStore(
                session_code=CODE, username=ACTOR.username, bk_biz_id=7
            )
            args = {"index_set_id": index, "query_string": "private query"}
            ref = history.evidence_store.record("search_logs", {}, arguments=args)
            history.record({"type": "TOOL_CALL_START", "toolCallId": turn, "toolCallName": "execute_tool"})
            history.record(
                {
                    "type": "TOOL_CALL_ARGS",
                    "toolCallId": turn,
                    "delta": json.dumps({"tool_name": "search_logs", "tool_args": args}),
                }
            )
            history.record({"type": "TOOL_CALL_RESULT", "toolCallId": turn, "content": json.dumps({"result_ref": ref})})
        history.record({"type": "TEXT_MESSAGE_START", "messageId": turn + "-answer"})
        history.record({"type": "TEXT_MESSAGE_CONTENT", "delta": answer})
        history.finish()
        assert not history.failed
        return history
    finally:
        handle.close()


def test_followups_inherit_only_visible_tool_scopes_across_rounds(monkeypatch, interface):
    revoked = set()

    def authorize(actor, biz, name, *, resource_context):
        if resource_context.get("index_set_id") in revoked:
            raise PermissionDenied()

    monkeypatch.setattr(sessions, "authorize_observability_tool", authorize)
    _followup(interface, "first", "ordinary")
    assert interface.rows[-1]["property"]["extra"]["evidence_scopes"] == []
    _followup(interface, "source", "source result", index=3)
    _followup(interface, "text", "derived result")
    _followup(interface, "more", "combined result", index=4)
    scopes = interface.rows[-1]["property"]["extra"]["evidence_scopes"]
    assert [scope["tool_args"]["index_set_id"] for scope in scopes] == [3, 4]
    assert "private query" not in str(scopes)
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert not result["partial"] and [turn["answer_text"] for turn in result["turns"]] == [
        "ordinary",
        "source result",
        "derived result",
        "combined result",
    ]
    revoked.add(3)
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface, limit=1)
    assert result["partial"] and "combined result" not in str(result) and not result["tools"]
    current = _followup(interface, "fresh", "clean")
    assert [row["content"] for row in current.model_records] == ["continue", "ordinary", "continue"]
    assert interface.rows[-1]["property"]["extra"]["evidence_scopes"] == []
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert result["answer_text"] == "clean"
    assert all(value not in str(result) for value in ("derived result", "source result", "combined result"))


@pytest.mark.parametrize("scopes", [None, {}, [None], [{"tool_name": "search_logs", "tool_args": {}}]])
def test_missing_or_invalid_scopes_hide_legacy_reply_from_both_consumers(interface, scopes):
    extra = {} if scopes is None else {"evidence_scopes": scopes}
    interface.rows.append(
        {"role": "assistant", "content": "unverified", "property": {"turn_id": "old", "extra": extra}}
    )
    history = _followup(interface, "next", "visible")
    assert [row["content"] for row in history.model_records] == ["continue"]
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert result["partial"] and "unverified" not in str(result) and result["answer_text"] == "visible"


@pytest.mark.parametrize("source", ["instances", "page"])
def test_alert_source_revocation_hides_direct_answer_and_followup(monkeypatch, interface, source):
    from ai_agent.tests.test_alert_instances import _service, _span

    checks = []
    allow_alert = True

    def authorize(actor, biz, name, *, resource_context):
        checks.append(name)
        if name == "get_alert_info":
            assert str(resource_context["id"]) == "42"
            if not allow_alert:
                raise PermissionDenied()

    monkeypatch.setattr(sessions, "authorize_observability_tool", authorize)
    if source == "instances":
        monkeypatch.setattr(settings, "USE_TZ", True)
        granted = {"state": "granted", "authorization_source": "native", "matched_action_id": "read"}
        monkeypatch.setattr(observability_tools, "session_permission_state", lambda *a, **kwargs: granted)
        reads = {"get_alert_info": _service(), "search_spans": {"data": [_span()], "total": 1}}
        monkeypatch.setattr(observability_tools, "dispatch_tool", lambda name, values: reads[name])
        _web_answer(interface, "告警 42 影响了哪些实例？")
    else:
        _followup(interface, "page", "page answer", context=[{"__key": "alert_id", "__value": "42"}])
    answer = interface.rows[-1]["content"]
    scopes = interface.rows[-1]["property"]["extra"]["evidence_scopes"]
    assert {"tool_name": "get_alert_info", "tool_args": {"id": "42"}} in scopes
    # Older direct answers can have only search_spans, with the alert in the question or page context.
    scopes[:] = [scope for scope in scopes if scope.get("tool_name") != "get_alert_info"]
    _followup(interface, "second", "derived")
    assert {"tool_name": "get_alert_info", "tool_args": {"id": "42"}} in interface.rows[-1]["property"]["extra"][
        "evidence_scopes"
    ]
    assert "get_alert_info" in checks
    if source == "instances":
        assert "search_spans" in checks
    assert not sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)["partial"]
    allow_alert = False
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert result["partial"] and answer not in str(result) and "derived" not in str(result)
    history = _followup(interface, "next", "ok")
    assert history.model_records == [interface.rows[-2]]


@pytest.mark.parametrize("source", ["alert_trace", "alert_log", "alert_graph_query"])
def test_business_mcp_grant_never_replaces_instance_iam(monkeypatch, interface, source):
    from iam import Action, Request, Resource, Subject

    from ai_whale.mcp import alert_evidence, alert_graph
    from fta_web.alert_v2 import resources
    from kernel_api.unified_mcp import permissions

    monitor = Mock()
    monitor.make_request.side_effect = lambda action, resources: Request(
        "bk_monitorv3", Subject("user", ACTOR.username), Action(action), resources, None
    )
    checks = []
    denied = {"view_apm_application_v2", "search_log_v2"}

    def allowed(query):
        checks.append((query.action.id, query.resources[0].type, str(query.resources[0].id)))
        return query.action.id not in denied

    monitor.iam_client.is_allowed.side_effect = allowed
    monkeypatch.setattr(permissions, "_monitor_permission", lambda user: monitor)
    monkeypatch.setattr(permissions, "_log_iam", lambda user: monitor.iam_client)
    monkeypatch.setattr(permissions, "_validate_business_scope", Mock())
    monkeypatch.setattr(permissions, "_validate_alert_target", Mock())
    monkeypatch.setattr(permissions, "_business_resource", lambda biz: Resource("bk_monitorv3", "space", str(biz), {}))
    monkeypatch.setattr(
        permissions,
        "_apm_application_resource",
        lambda biz, context: Resource("bk_monitorv3", "apm_application", "12", {"name": context["app_name"]}),
    )
    monkeypatch.setattr(
        permissions,
        "log_index_sets",
        lambda user, biz: [
            {"index_set_id": 3, "bk_biz_id": biz, "space_uid": "bkcc__7", "is_platform_index": False, "is_group": False}
        ],
    )
    monkeypatch.setattr("bkm_space.utils.space_uid_to_bk_biz_id", lambda uid: 7)
    alert = SimpleNamespace(id="42", event=SimpleNamespace(bk_biz_id=7), bk_tenant_id="system")
    expected = ("search_log_v2", "indices", "3")
    if source == "alert_trace":
        expected = ("view_apm_application_v2", "apm_application", "12")
        target = {"app_name": "demo"}
        artifact = {"card_type": source, "query_context": target}
        read = Mock()

        def query(context):
            def request(**kwargs):
                context["authorize_traces"](alert, target)
                read()
                return {"list": []}

            return SimpleNamespace(request=request)

        monkeypatch.setattr(resources, "AlertTracesResource", query)
        with pytest.raises(PermissionDenied):
            alert_evidence._read_authorized_traces(ACTOR, 7, "42")
        read.assert_not_called()
        assert not sessions._artifact_access_checker(ACTOR, 7)(artifact)
        scope = {"tool_name": "get_alert_traces", "tool_args": {**target, "alert_id": "42"}}
    elif source == "alert_log":
        artifact = {"card_type": source, "query_context": {"index_set_id": 3}}
        assert not sessions._artifact_access_checker(ACTOR, 7)(artifact)
        scope = {"tool_name": "search_logs", "tool_args": {"index_set_id": 3}}
    else:
        config = {"data_source_label": "bk_log_search", "data_type_label": "log", "index_set_id": 3}
        alert.strategy = {"items": [{"query_configs": [config]}]}
        params = {"query_configs": [config], "bk_biz_id": 7, "include_trace": False}
        with pytest.raises(PermissionDenied):
            alert_graph.authorize_graph_query(ACTOR, 7, "42", alert, params)
        assert not sessions._history_tool_access_checker(ACTOR, 7)("alert_graph_query", {"id": "42"})
        scope = {"tool_name": source, "tool_args": {"id": "42", "index_set_ids": [3]}}
    assert expected in checks
    interface.rows.append(
        {
            "role": "assistant",
            "content": "restricted",
            "property": {"turn_id": "old", "extra": {"evidence_scopes": [scope]}},
        }
    )
    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert result["partial"] and "restricted" not in str(result)
    assert not any(action in {"using_log_mcp", "using_apm_mcp"} for action, _, _ in checks)
    denied.clear()
    assert sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)["answer_text"] == "restricted"


def test_interrupted_followup_turn_persists_inherited_scopes_and_hides_in_web_on_revoke(monkeypatch, interface):
    monkeypatch.setattr(sessions, "authorize_observability_tool", Mock())
    _followup(interface, "first", "secret-from-index-4", index=4)

    # Simulate an interrupted follow-up that repeats the previous turn's evidence without new tools.
    interface.rows.append({"role": "user", "content": "repeat it", "property": {"turn_id": "second"}})
    history, handle = agui_api.prepare_history(
        interface,
        CODE,
        ACTOR.username,
        bk_biz_id=7,
        history_filter=lambda session, rows: sessions.authorized_model_history(
            ACTOR, SimpleNamespace(session_code=CODE, bk_biz_id=7, turn_id="second"), session, rows
        ),
    )
    try:
        history.record({"type": "TEXT_MESSAGE_START", "messageId": "second-partial"})
        history.record({"type": "TEXT_MESSAGE_CONTENT", "delta": "repeating secret-from-index-4"})
        history.finish(interrupted=True)
    finally:
        handle.close()

    partial_row = interface.rows[-1]
    assert partial_row["status"] == "error"
    assert "final_answer" not in (partial_row["property"].get("extra") or {})
    assert partial_row["property"]["extra"]["evidence_scopes"]

    def revoke(_actor, _biz, name, *, resource_context):
        if name == "search_logs" and resource_context.get("index_set_id") == 4:
            raise PermissionDenied()

    monkeypatch.setattr(sessions, "authorize_observability_tool", revoke)
    web_rows = agui_api.frontend_history(
        {"data": interface.rows}, session_code=CODE, username=ACTOR.username, bk_biz_id=7
    )
    assert "secret-from-index-4" not in str(web_rows)
    mcp_res = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert mcp_res["partial"] and "secret-from-index-4" not in str(mcp_res)


def test_web_history_hides_unattested_followup_alert_and_turnless_tool_rows(monkeypatch, interface):
    monkeypatch.setattr(sessions, "authorize_observability_tool", Mock())
    legacy = {"role": "assistant", "content": "ordinary-before-evidence"}
    interface.rows.append(legacy)
    _followup(interface, "first", "secret-from-index-5", index=5)
    # Unattested follow-up turn after a protected turn (e.g., legacy or dropped scopes) must fail closed in Web.
    interface.rows.extend(
        [
            {"role": "user", "content": "summarize again", "property": {"turn_id": "second"}},
            {"role": "assistant", "content": "leaked-followup-summary", "property": {"turn_id": "second"}},
            {"role": "tool", "content": "turnless-tool-output"},
        ]
    )
    web_rows = agui_api.frontend_history(
        {"data": interface.rows}, session_code=CODE, username=ACTOR.username, bk_biz_id=7
    )
    assert any(row.get("content") == "ordinary-before-evidence" for row in web_rows)
    assert any(row.get("content") == "secret-from-index-5" for row in web_rows)
    assert "leaked-followup-summary" not in str(web_rows)
    assert "turnless-tool-output" not in str(web_rows)

    # Direct alert-context turn without evidence_scopes must also fail closed in Web history.
    alert_only = [
        {
            "role": "user",
            "content": "分析告警",
            "property": {"turn_id": "a1", "extra": {"context": [{"__key": "alert_id", "__value": "901"}]}},
        },
        {"role": "assistant", "content": "unattested-alert-body", "property": {"turn_id": "a1"}},
    ]
    filtered = agui_api.frontend_history({"data": alert_only}, session_code=CODE, username=ACTOR.username, bk_biz_id=7)
    assert len(filtered) == 1 and filtered[0]["role"] == "user"


def test_run_error_retains_evidence_scopes_for_authorized_user_and_hides_on_revoke(monkeypatch, interface):
    monkeypatch.setattr(sessions, "authorize_observability_tool", Mock())
    _followup(interface, "first", "evidence-from-index-6", index=6)
    interface.rows.append({"role": "user", "content": "continue", "property": {"turn_id": "second"}})
    history, handle = agui_api.prepare_history(
        interface,
        CODE,
        ACTOR.username,
        bk_biz_id=7,
        history_filter=lambda session, rows: sessions.authorized_model_history(
            ACTOR, SimpleNamespace(session_code=CODE, bk_biz_id=7, turn_id="second"), session, rows
        ),
    )
    try:
        history.record({"type": "TEXT_MESSAGE_START", "messageId": "second-partial"})
        history.record({"type": "TEXT_MESSAGE_CONTENT", "delta": "partial-index-6"})
        history.record({"type": "RUN_ERROR", "runId": "run-err-2", "message": "upstream timeout"})
    finally:
        handle.close()

    # Authorized user keeps both partial answer and error message in MCP & Web (no false permission hiding).
    mcp_ok = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert not mcp_ok["partial"]
    assert "partial-index-6" in (mcp_ok["answer_text"] or "") and "upstream timeout" in (mcp_ok["answer_text"] or "")
    web_ok = agui_api.frontend_history(
        {"data": interface.rows}, session_code=CODE, username=ACTOR.username, bk_biz_id=7
    )
    assert "partial-index-6" in str(web_ok) and "upstream timeout" in str(web_ok)

    # Once index 6 is revoked, both partial output and RUN_ERROR row are hidden on both MCP and Web.
    def revoke(_actor, _biz, name, *, resource_context):
        if name == "search_logs" and resource_context.get("index_set_id") == 6:
            raise PermissionDenied()

    monkeypatch.setattr(sessions, "authorize_observability_tool", revoke)
    mcp_revoked = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert (
        mcp_revoked["partial"]
        and "partial-index-6" not in str(mcp_revoked)
        and "upstream timeout" not in str(mcp_revoked)
    )
    web_revoked = agui_api.frontend_history(
        {"data": interface.rows}, session_code=CODE, username=ACTOR.username, bk_biz_id=7
    )
    assert "partial-index-6" not in str(web_revoked) and "upstream timeout" not in str(web_revoked)


def test_scene_index_set_ids_supports_suffixed_virtual_tables(monkeypatch):
    monkeypatch.setattr(observability_tools, "log_index_sets", lambda user, biz: [])
    assert observability_tools._scene_index_set_ids(
        {"result_table_id": ["bklog_index_set_3", "bklog_index_set_15_doris"]}, ACTOR.user, 7
    ) == [3, 15]
    assert observability_tools._scene_index_set_ids({"result_table_id": ["bklog_index_set_0_bad"]}, ACTOR.user, 7) == []


def test_tool_write_failure_still_marks_assistant_unverified_on_web_and_mcp(monkeypatch, interface):
    monkeypatch.setattr(sessions, "authorize_observability_tool", Mock())
    interface.rows.append({"id": 1, "role": "user", "content": "query logs", "property": {"turn_id": "t-fail"}})
    history, run = agui_api.prepare_history(interface, CODE, ACTOR.username, bk_biz_id=7)
    real_write = interface.api_client.api.create_chat_session_content
    calls = {"count": 0}

    def fail_first_tool_write(*, json, headers):
        calls["count"] += 1
        if calls["count"] == 1:
            return {"result": False}
        return real_write(json=json, headers=headers)

    interface.api_client.api.create_chat_session_content = Mock(side_effect=fail_first_tool_write)
    try:
        call = SimpleNamespace(
            id="c-1", name="execute_tool", arguments={"tool_name": "search_logs"}, result='{"ok":true}'
        )
        chunks = [
            "data: " + json.dumps({"event": "think", "tool_call": agui.public_tool_call(call, "end")}),
            'data: {"event":"text","content":"leaked-after-write-fail"}',
            'data: {"event":"done"}',
        ]
        list(agui.stream_events(CODE, iter(chunks), history, run, Mock()))
    finally:
        run.close()

    assert history.failed
    written_text_rows = [r for r in interface.rows if r.get("content") == "leaked-after-write-fail"]
    assert written_text_rows and written_text_rows[-1]["property"]["extra"].get("whale_unverified_evidence") is True
    web_rows = _web_history(interface)
    assert "leaked-after-write-fail" not in str(web_rows)
    mcp_res = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert mcp_res["partial"] and "leaked-after-write-fail" not in str(mcp_res)


def test_conflicting_turn_scopes_or_duplicate_user_turn_id_rejected(monkeypatch, interface):
    monkeypatch.setattr(sessions, "authorize_observability_tool", Mock())
    # Simulate a forged or collided turn_id where a trailing empty-scopes stop row tries to clobber earlier scopes.
    interface.rows.extend(
        [
            {"id": 1, "role": "user", "content": "followup", "property": {"turn_id": "shared"}},
            {
                "id": 2,
                "role": "assistant",
                "content": "restricted-summary",
                "status": "complete",
                "property": {
                    "turn_id": "shared",
                    "extra": {"evidence_scopes": [{"tool_name": "search_logs", "tool_args": {"index_set_id": 9}}]},
                },
            },
            {
                "id": 3,
                "role": "assistant",
                "content": "对话已停止",
                "status": "error",
                "property": {"turn_id": "shared", "extra": {"evidence_scopes": [], "whale_web_stopped": True}},
            },
        ]
    )
    mcp_res = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert mcp_res["partial"] and "restricted-summary" not in str(mcp_res)
    web_rows = _web_history(interface)
    assert "restricted-summary" not in str(web_rows)


def test_pure_discovery_tools_replay_allowed_and_lookup_metadata_requires_bcs_iam(monkeypatch, interface, collector):
    authorize = Mock()
    monkeypatch.setattr(sessions, "authorize_observability_tool", authorize)
    # 1) Pure lookup_tool + lookup_tool_schema turn must replay cleanly on both MCP and Web.
    _stream_tools(
        interface,
        collector,
        [
            ("lookup_tool", {"category": "log"}, {"tools": ["search_logs"]}),
            ("lookup_tool_schema", {"tool_name": "search_logs"}, {"input_schema": {}}),
        ],
    )
    mcp_ok = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert not mcp_ok["partial"] and mcp_ok["answer_text"] == "answer"
    assert any(row.get("content") == "answer" for row in _web_history(interface))
    authorize.assert_not_called()

    # 2) lookup_metadata executes list_bcs_clusters and must re-check list_bcs_clusters IAM.
    interface.rows.clear()
    collector2 = generative_ui.TurnPublicationCollector(
        session_code=CODE, username=ACTOR.username, tenant_id=ACTOR.tenant_id, bk_biz_id=7, turn_id="meta"
    )
    _stream_tools(interface, collector2, [("lookup_metadata", {}, {"bcs_clusters": ["BCS-K8S-1"]})])
    assert sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)["answer_text"] == "answer"
    authorize.assert_called_with(ACTOR, 7, "list_bcs_clusters", resource_context={"bk_biz_id": 7})
    authorize.side_effect = PermissionDenied()
    assert sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)["partial"]
    assert "answer" not in str(_web_history(interface))


def test_scene_multi_index_replay_reuses_single_log_catalog_and_batches_iam(monkeypatch, interface):
    from kernel_api.unified_mcp import permissions

    monkeypatch.setattr(permissions, "_validate_business_scope", Mock())
    monkeypatch.setattr("bkm_space.utils.space_uid_to_bk_biz_id", lambda uid: 7)
    catalog_calls = []

    def fake_catalog(user, biz):
        catalog_calls.append((user.username, biz))
        return [
            {
                "index_set_id": idx,
                "index_set_name": f"idx-{idx}",
                "bk_biz_id": 7,
                "space_uid": "bkcc__7",
                "is_platform_index": False,
                "is_group": False,
            }
            for idx in (3, 4, 5)
        ]

    monkeypatch.setattr(permissions, "log_index_sets", fake_catalog)
    batch_calls = []
    denied = set()

    class FakeLogIAM:
        def batch_is_allowed(self, request, resources_list):
            ids = [group[0].id for group in resources_list]
            batch_calls.append(ids)
            return {rid: rid not in denied for rid in ids}

    monkeypatch.setattr(permissions, "_log_iam", lambda user: FakeLogIAM())
    interface.rows.extend(
        [
            {"id": 1, "role": "user", "content": "scene search", "property": {"turn_id": "sc1"}},
            {
                "id": 2,
                "role": "assistant",
                "content": "scene-answer",
                "status": "complete",
                "property": {
                    "turn_id": "sc1",
                    "extra": {
                        "evidence_scopes": [
                            {
                                "tool_name": "search_logs",
                                "tool_args": {"bk_biz_id": 7, "target_type": "scene", "index_set_ids": [3, 4, 5]},
                            }
                        ]
                    },
                },
            },
        ]
    )
    res = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert not res["partial"] and res["answer_text"] == "scene-answer"
    assert len(catalog_calls) == 1
    assert batch_calls == [["3", "4", "5"]]

    denied.add("4")
    res_denied = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert res_denied["partial"] and "scene-answer" not in str(res_denied)


def test_deleting_earlier_evidence_turn_seals_unattested_followup(monkeypatch, interface):
    from ai_agent.services import metrics_reporter
    from ai_whale.resources import resources
    from rest_framework import serializers as drf_serializers

    monkeypatch.setattr(resources, "aidev_interface", interface)
    monkeypatch.setattr(resources, "get_request_username", lambda: ACTOR.username)
    monkeypatch.setattr(metrics_reporter, "get_request_username", lambda: ACTOR.username)
    monkeypatch.setattr(sessions, "authorize_observability_tool", Mock())

    def update_row(params, username):
        for row in interface.rows:
            if row.get("id") == params["id"]:
                row["property"] = params["property"]
                return {"result": True, "data": row}
        return {"result": False}

    interface.update_chat_session_content.side_effect = update_row
    interface.batch_delete_session_contents.side_effect = lambda params, username: (
        interface.rows.__setitem__(slice(None), [r for r in interface.rows if r.get("id") not in set(params["ids"])]),
        {"result": True, "data": True},
    )[1]

    _followup(interface, "t1", "log-evidence", index=3)
    interface.rows.extend(
        [
            {"id": "u2", "role": "user", "content": "repeat", "property": {"turn_id": "t2"}},
            {"id": "a2", "role": "assistant", "content": "unattested-summary", "property": {"turn_id": "t2"}},
        ]
    )
    get_res = resources.GetChatSessionContentsResource()
    loaded = get_res.perform_request({"session_code": CODE, "bk_biz_id": 7})
    assert "unattested-summary" not in str(loaded)
    # Turn 2 is now sealed in AIDEV with whale_unverified_evidence=True; deleting Turn 1 must NOT expose it.
    t1_ids = [r["id"] for r in interface.rows if (r.get("property") or {}).get("turn_id") == "t1" and r.get("id")]
    resources.BatchDeleteSessionContentResource().perform_request({"ids": t1_ids, "session_code": CODE})
    reloaded = get_res.perform_request({"session_code": CODE, "bk_biz_id": 7})
    assert "unattested-summary" not in str(reloaded)

    # If sealing fails before deletion, BatchDeleteSessionContentResource must abort instead of exposing follow-ups.
    interface.rows.clear()
    _followup(interface, "t1", "log-evidence", index=3)
    interface.rows.extend(
        [
            {"id": "u2", "role": "user", "content": "repeat", "property": {"turn_id": "t2"}},
            {"id": "a2", "role": "assistant", "content": "still-unsealed", "property": {"turn_id": "t2"}},
        ]
    )
    interface.update_chat_session_content.side_effect = RuntimeError("storage unavailable")
    get_res.perform_request({"session_code": CODE, "bk_biz_id": 7})
    t1_ids = [r["id"] for r in interface.rows if (r.get("property") or {}).get("turn_id") == "t1" and r.get("id")]
    with pytest.raises(drf_serializers.ValidationError):
        resources.BatchDeleteSessionContentResource().perform_request({"ids": t1_ids})


def test_ordinary_alert_duration_question_does_not_hide_legacy_web_answers(interface):
    rows = [
        {"id": 1, "role": "user", "content": "告警 5 分钟内重复通知怎么设置", "property": {"turn_id": "q1"}},
        {"id": 2, "role": "assistant", "content": "在告警通知规则里设置收敛周期即可。", "property": {"turn_id": "q1"}},
        {"id": 3, "role": "user", "content": "最近告警 3 次都是什么原因", "property": {"turn_id": "q2"}},
        {"id": 4, "role": "assistant", "content": "建议结合策略和事件列表排查。", "property": {"turn_id": "q2"}},
    ]
    visible = agui_api.frontend_history({"data": rows}, session_code=CODE, username=ACTOR.username, bk_biz_id=7)
    assert [row["content"] for row in visible] == [row["content"] for row in rows]


def test_delete_without_session_code_or_cache_resolves_owner_and_fails_closed(monkeypatch):
    from django.core.cache import cache
    from ai_agent.services import metrics_reporter
    from ai_whale.resources import resources
    from rest_framework import serializers as drf_serializers

    clean_code = "monitor-7-" + "b" * 32
    sessions_data = {
        clean_code: [{"id": "c1", "role": "user", "content": "hello", "property": {"turn_id": "clean-1"}}],
        CODE: [
            {"id": "u1", "role": "user", "content": "check logs", "property": {"turn_id": "t1"}},
            {
                "id": "a1",
                "role": "assistant",
                "content": "log-evidence",
                "status": "complete",
                "property": {
                    "turn_id": "t1",
                    "extra": {
                        "evidence_scopes": [
                            {"tool_name": "search_logs", "tool_args": {"bk_biz_id": 7, "index_set_id": 3}}
                        ]
                    },
                },
            },
            {"id": "u2", "role": "user", "content": "summarize", "property": {"turn_id": "t2"}},
            {"id": "a2", "role": "assistant", "content": "unattested-followup", "property": {"turn_id": "t2"}},
        ],
    }

    iface = Mock()
    iface.retrieve_owned_chat_session.side_effect = lambda code, username, access_only=False: {
        "result": True,
        "data": {"session_code": code, "created_by": username, "bk_biz_id": 7, "bk_tenant_id": "tenant-a"},
    }
    iface.list_chat_sessions.side_effect = lambda username, page=1, page_size=100, filter_protocol=False: {
        "result": True,
        "data": {
            "count": 2,
            "next": None,
            "results": [
                {"session_code": clean_code, "created_by": username},
                {"session_code": CODE, "created_by": username},
            ],
        },
    }
    iface.iter_chat_session_contents.side_effect = lambda code, username: iter(list(sessions_data[code]))

    def update_row(params, username):
        for rows in sessions_data.values():
            for row in rows:
                if row.get("id") == params["id"]:
                    row["property"] = params["property"]
                    return {"result": True, "data": row}
        return {"result": False}

    iface.update_chat_session_content.side_effect = update_row
    iface.destroy_chat_session_content.side_effect = lambda id, username: (
        [rows.__setitem__(slice(None), [r for r in rows if r.get("id") != id]) for rows in sessions_data.values()],
        {"result": True, "data": True},
    )[1]
    iface.batch_delete_session_contents.side_effect = lambda params, username: (
        [
            rows.__setitem__(slice(None), [r for r in rows if r.get("id") not in set(params["ids"])])
            for rows in sessions_data.values()
        ],
        {"result": True, "data": True},
    )[1]

    monkeypatch.setattr(resources, "aidev_interface", iface)
    monkeypatch.setattr(resources, "get_request_username", lambda: ACTOR.username)
    monkeypatch.setattr(metrics_reporter, "get_request_username", lambda: ACTOR.username)
    monkeypatch.setattr(sessions, "authorize_observability_tool", Mock())

    # 1. Cold cache + no prior GET + no session_code: single delete must still discover CODE, seal a2, then delete a1.
    cache.clear()
    resources.DestroyChatSessionContentResource().perform_request({"id": "a1"})
    a2_row = next(row for row in sessions_data[CODE] if row["id"] == "a2")
    assert a2_row["property"]["extra"]["whale_unverified_evidence"] is True
    reloaded = resources.GetChatSessionContentsResource().perform_request({"session_code": CODE, "bk_biz_id": 7})
    assert "unattested-followup" not in str(reloaded)

    # 2. Spoofed session_code pointing to a different clean session must NOT skip sealing the real owning session.
    cache.clear()
    sessions_data[CODE] = [
        {"id": "u1", "role": "user", "content": "check logs", "property": {"turn_id": "t1"}},
        {
            "id": "a1",
            "role": "assistant",
            "content": "log-evidence",
            "status": "complete",
            "property": {
                "turn_id": "t1",
                "extra": {
                    "evidence_scopes": [{"tool_name": "search_logs", "tool_args": {"bk_biz_id": 7, "index_set_id": 3}}]
                },
            },
        },
        {"id": "u2", "role": "user", "content": "summarize", "property": {"turn_id": "t2"}},
        {"id": "a2", "role": "assistant", "content": "spoof-protected", "property": {"turn_id": "t2"}},
    ]
    resources.BatchDeleteSessionContentResource().perform_request({"ids": ["u1", "a1"], "session_code": clean_code})
    a2_row = next(row for row in sessions_data[CODE] if row["id"] == "a2")
    assert a2_row["property"]["extra"]["whale_unverified_evidence"] is True

    # 3. Unknown / unowned content ID must fail closed without invoking platform deletion.
    cache.clear()
    iface.destroy_chat_session_content.reset_mock()
    iface.batch_delete_session_contents.reset_mock()
    with pytest.raises(drf_serializers.ValidationError):
        resources.DestroyChatSessionContentResource().perform_request({"id": "foreign-id"})
    with pytest.raises(drf_serializers.ValidationError):
        resources.BatchDeleteSessionContentResource().perform_request({"ids": ["foreign-id"]})
    iface.destroy_chat_session_content.assert_not_called()
    iface.batch_delete_session_contents.assert_not_called()


def test_json_stringified_history_lists_work_and_malformed_values_fail_closed(monkeypatch, interface):
    from django.core.cache import cache
    from ai_agent.services.agui import ChatRun
    from ai_agent.services.agui_history import EVIDENCE_SCOPES_KEY, EvidenceScopes
    from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, TurnPublicationCollector
    from ai_whale.mcp import executor as mcp_executor

    monkeypatch.setattr(sessions, "authorize_observability_tool", Mock())

    # 1. Plain legacy Web reply with JSON-encoded empty tool_calls ("[]") stays visible.
    legacy_rows = [
        {"id": 1, "role": "user", "content": "你好", "property": {"turn_id": "l1"}},
        {
            "id": 2,
            "role": "assistant",
            "content": "你好，请问有什么可以帮您？",
            "status": "complete",
            "tool_calls": "[]",
            "property": {"turn_id": "l1", "builtin_property": {"message_id": "m1", "tool_calls": "[]"}},
        },
    ]
    visible = agui_api.frontend_history({"data": legacy_rows}, session_code=CODE, username=ACTOR.username, bk_biz_id=7)
    assert [row["content"] for row in visible] == ["你好", "你好，请问有什么可以帮您？"]

    # 2. Authorized turn with JSON-stringified tool_calls, evidence_scopes, and publications succeeds across
    # projection, executor readback, continuation check, committed answer check, and EvidenceScopes.observe.
    collector = TurnPublicationCollector(
        session_code=CODE, username=ACTOR.username, bk_biz_id=7, tenant_id=ACTOR.tenant_id, turn_id="j1"
    )
    from ai_agent.services.alert_diagnosis_cards import normalize_log_records_data

    log_card_data, _ = normalize_log_records_data(match_count=1, pattern="timeout", samples=[{"log": "timeout"}])
    ref = collector.publish(
        "log_records",
        log_card_data,
        title="日志",
        query_context={"source_tool": "search_logs", "bk_biz_id": 7, "index_set_id": 3},
    )
    collector.bind(assistant_message_id="msg-j1")
    scopes_json = json.dumps(
        [
            {"tool_name": "search_logs", "tool_args": {"bk_biz_id": 7, "index_set_id": 3}},
            {"publication_id": ref["publication_id"], "turn_id": "j1", "assistant_message_id": "msg-j1"},
        ]
    )
    pubs_json = json.dumps([{"publication_id": ref["publication_id"], "card_type": "log_records"}])
    call_json = json.dumps(
        [
            {
                "id": "call-1",
                "type": "function",
                "function": {"name": "search_logs", "arguments": json.dumps({"bk_biz_id": 7, "index_set_id": 3})},
            }
        ]
    )
    interface.rows[:] = [
        {"id": 10, "role": "user", "content": "查日志", "property": {"turn_id": "j1"}},
        {
            "id": 11,
            "role": "assistant",
            "content": "",
            "status": "complete",
            "tool_calls": call_json,
            "property": {"turn_id": "j1", "builtin_property": {"message_id": "call-1:call", "tool_calls": call_json}},
        },
        {
            "id": 12,
            "role": "tool",
            "content": '{"ok": true}',
            "status": "complete",
            "property": {"turn_id": "j1", "builtin_property": {"tool_call_id": "call-1"}},
        },
        {
            "id": 13,
            "role": "assistant",
            "content": "日志确认异常",
            "status": "complete",
            "tool_calls": "[]",
            "property": {
                "turn_id": "j1",
                "builtin_property": {"message_id": "msg-j1", "tool_calls": "[]"},
                "extra": {
                    "final_answer": True,
                    EVIDENCE_SCOPES_KEY: scopes_json,
                    GENERATIVE_UI_EXTRA_KEY: pubs_json,
                },
            },
        },
    ]

    result = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert not result["partial"] and result["answer_text"] == "日志确认异常"
    assert len(result["artifacts"]) == 1

    state, msg_id = mcp_executor._check_assistant_answer_state(
        interface,
        session_code=CODE,
        username=ACTOR.username,
        turn_id="j1",
        expected_message_id="msg-j1",
        tenant_id=ACTOR.tenant_id,
        bk_biz_id=7,
    )
    assert (state, msg_id) == ("confirmed", "msg-j1")

    run_stub = SimpleNamespace(
        session_code=CODE,
        username=ACTOR.username,
        tenant_id=ACTOR.tenant_id,
        turn_id="j1",
        assistant_message_id="msg-j1",
        request_id="req-j1",
        lease_token="tok",
        generation=1,
    )
    sessions._ensure_ready_history(interface, run_stub)
    assert sessions._has_committed_answer(run_stub, interface.rows, result["turns"]) is True

    observed = EvidenceScopes()
    for row in interface.rows:
        observed.observe(row)
    assert isinstance(observed.snapshot(), list) and len(observed.snapshot()) == 2

    # Card followup authorization in prepare_history also decodes JSON-stringified publications.
    interface.rows.append(
        {
            "id": 14,
            "role": "user",
            "content": f"继续看\n\n[卡片上下文](#whale-context={ref['publication_id']}.0)",
            "property": {"turn_id": "j2"},
        }
    )
    history, prepared_run = agui_api.prepare_history(
        interface, CODE, ACTOR.username, bk_biz_id=7, history_filter=lambda _s, rows: rows
    )
    prepared_run.close()
    assert history.followup_context is not None

    # ChatRun.reconcile_web clears web-stopping lease when assistant row stores tool_calls as "[]".
    key = ChatRun.session_key(CODE, ACTOR.username)
    cache.set(key, "web-stopping:s1:tok", timeout=60)
    ChatRun.reconcile_web(
        CODE,
        ACTOR.username,
        lambda: [
            {
                "role": "assistant",
                "status": "error",
                "tool_calls": "[]",
                "property": {"turn_id": "s1", "builtin_property": {"tool_calls": "[]"}},
            }
        ],
    )
    assert cache.get(key) is None

    # 3. Malformed string values MUST still fail closed everywhere.
    for bad in ("{bad", "{}", '"[]"', "null", False):
        interface.rows[:] = [
            {"id": 20, "role": "user", "content": "查日志", "property": {"turn_id": "bad1"}},
            {
                "id": 21,
                "role": "assistant",
                "content": "should-hide",
                "status": "complete",
                "tool_calls": bad,
                "property": {
                    "turn_id": "bad1",
                    "builtin_property": {"message_id": "msg-bad", "tool_calls": bad},
                    "extra": {"final_answer": True, EVIDENCE_SCOPES_KEY: "[]"},
                },
            },
        ]
        denied = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
        assert denied["partial"] and "should-hide" not in str(denied)
        assert (
            mcp_executor._check_assistant_answer_state(
                interface, session_code=CODE, username=ACTOR.username, turn_id="bad1"
            )[0]
            == "absent"
        )
        with pytest.raises(sessions.SessionWebRequired):
            sessions._ensure_ready_history(interface, run_stub)


def test_seal_unattested_followups_batches_with_real_aidev_interface(monkeypatch):
    from ai_agent.core.aidev_interface import AIDevInterface
    from ai_agent.services import metrics_reporter
    from ai_whale.resources import resources

    real_iface = AIDevInterface.__new__(AIDevInterface)
    real_iface.api_client = Mock()
    api = real_iface.api_client.api
    page1 = [
        {"id": 1, "role": "user", "content": "check logs", "property": {"turn_id": "t1"}},
        {
            "id": 2,
            "role": "assistant",
            "content": "evidence",
            "status": "complete",
            "property": {
                "turn_id": "t1",
                "extra": {
                    "evidence_scopes": [{"tool_name": "search_logs", "tool_args": {"bk_biz_id": 7, "index_set_id": 3}}]
                },
            },
        },
        {"id": 3, "role": "user", "content": "q2", "property": {"turn_id": "t2"}},
        {"id": 4, "role": "assistant", "content": "followup-1", "property": {"turn_id": "t2"}},
    ]
    page2 = [
        {"id": 5, "role": "user", "content": "q3", "property": {"turn_id": "t3"}},
        {"id": 6, "role": "assistant", "content": "followup-2", "property": {"turn_id": "t3"}},
        {"id": 7, "role": "user", "content": "q4", "property": {"turn_id": "t4"}},
        {"id": 8, "role": "assistant", "content": "followup-3", "property": {"turn_id": "t4"}},
    ]
    api.list_chat_session.return_value = {
        "result": True,
        "data": {
            "count": 1,
            "results": [
                {
                    "session_code": CODE,
                    "protocol_version": "v2",
                    "created_by": ACTOR.username,
                    "is_temporary": False,
                    "bk_biz_id": 7,
                    "bk_tenant_id": ACTOR.tenant_id,
                }
            ],
        },
    }
    api.get_chat_session_contents.side_effect = [
        {"result": True, "data": {"count": 8, "next": "?page=2", "results": page1}},
        {"result": True, "data": {"count": 8, "next": None, "results": page2}},
    ]
    api.update_chat_session_content.return_value = {"result": True, "data": {"id": 4}}

    monkeypatch.setattr(resources, "aidev_interface", real_iface)
    monkeypatch.setattr(resources, "get_request_username", lambda: ACTOR.username)
    monkeypatch.setattr(metrics_reporter, "get_request_username", lambda: ACTOR.username)
    monkeypatch.setattr(sessions, "authorize_observability_tool", Mock())

    resources.GetChatSessionContentsResource().perform_request({"session_code": CODE, "bk_biz_id": 7})
    # Exact 2 history page reads total (0 re-reads per sealed record) and 3 targeted PUTs.
    assert api.get_chat_session_contents.call_count == 2
    assert api.retrieve_chat_session.call_count == 0
    assert api.update_chat_session_content.call_count == 3


def test_incident_linked_card_rechecks_view_business_in_mcp_replay(monkeypatch, interface):
    from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, TurnPublicationCollector

    incident_check = Mock()
    monkeypatch.setattr(sessions, "authorize_observability_tool", Mock())
    monkeypatch.setattr(sessions, "authorize_incident_view", incident_check)

    collector = TurnPublicationCollector(
        session_code=CODE, username=ACTOR.username, bk_biz_id=7, tenant_id=ACTOR.tenant_id, turn_id="inc1"
    )
    ref = collector.publish(
        "common.text",
        {"content": "incident-clue"},
        title="关联故障线索",
        query_context={"requires_incident_view": True},
    )
    collector.bind(assistant_message_id="msg-inc1")
    interface.rows[:] = [
        {"id": 1, "role": "user", "content": "查关联故障", "property": {"turn_id": "inc1"}},
        {
            "id": 2,
            "role": "assistant",
            "content": "关联故障提示",
            "status": "complete",
            "property": {
                "turn_id": "inc1",
                "builtin_property": {"message_id": "msg-inc1", "tool_calls": []},
                "extra": {
                    "evidence_scopes": [
                        {"publication_id": ref["publication_id"], "turn_id": "inc1", "assistant_message_id": "msg-inc1"}
                    ],
                    GENERATIVE_UI_EXTRA_KEY: [{"publication_id": ref["publication_id"], "card_type": "common.text"}],
                },
            },
        },
    ]

    ok = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert not ok["partial"] and ok["answer_text"] == "关联故障提示" and len(ok["artifacts"]) == 1
    incident_check.assert_called_once_with(ACTOR, 7)

    incident_check.reset_mock()
    incident_check.side_effect = PermissionDenied("no view_business_v2")
    denied = sessions.get_whale_session(ACTOR, session_code=CODE, interface=interface)
    assert denied["partial"] and "关联故障提示" not in str(denied) and denied["artifacts"] == []


def test_authorize_incident_view_uses_view_business_and_encodes_v3_v4(monkeypatch):
    from contextlib import nullcontext

    from ai_whale.mcp.identity import AuthorizationUnavailable, authorize_incident_view
    from bkmonitor.iam import ActionEnum, Permission
    from bkmonitor.iam.backends.v3.codec import MonitorV3Codec
    from bkmonitor.iam.backends.v3.provider import V3PermissionProvider
    from bkmonitor.iam.backends.v4.codec import MonitorV4Codec
    from bkmonitor.iam.backends.v4.provider import V4PermissionProvider
    from bkmonitor.iam import definitions
    from iam import Resource
    from iam_engine.core.config import AuthMode
    from kernel_api.unified_mcp import permissions as unified_permissions

    spy = Mock(return_value=ActionEnum.VIEW_BUSINESS.id)
    monkeypatch.setattr(observability_tools, "inprocess_request_scope", lambda *_a: nullcontext("scoped-req"))
    monkeypatch.setattr(unified_permissions, "ensure_session_monitor_business_permission", spy)

    authorize_incident_view(ACTOR, 7)
    spy.assert_called_once_with("scoped-req", 7, ("view_business_v2",))

    spy.side_effect = PermissionDenied("denied")
    with pytest.raises(PermissionDenied):
        authorize_incident_view(ACTOR, 7)

    spy.side_effect = RuntimeError("iam down")
    with pytest.raises(AuthorizationUnavailable):
        authorize_incident_view(ACTOR, 7)

    # Verify ensure_session_monitor_business_permission encodes ActionEnum.VIEW_BUSINESS.id properly for V3 & V4.
    monkeypatch.undo()
    monkeypatch.setattr(unified_permissions, "_validate_business_scope", lambda _user, _biz_id: None)
    monkeypatch.setattr(
        unified_permissions,
        "_business_resource",
        lambda biz_id: Resource(settings.BK_IAM_SYSTEM_ID, "space", str(biz_id), {"name": str(biz_id)}),
    )
    req = SimpleNamespace(user=ACTOR.user)

    # V3 mode: view_business_v2 -> decode -> view_business -> V3 encode -> view_business_v2
    v3_client = SimpleNamespace(
        make_resource=lambda rt, rid, ancestors=(), attribute=None: Resource(
            settings.BK_IAM_SYSTEM_ID, rt, rid, attribute or {}
        ),
        make_request=Mock(side_effect=lambda subject_id, action_id, resources: (subject_id, action_id, resources)),
        is_allowed_with_cache=Mock(return_value=True),
        is_allowed=Mock(return_value=True),
    )
    v3_provider = V3PermissionProvider(
        v3_client,
        settings.BK_IAM_SYSTEM_ID,
        codec=MonitorV3Codec(),
        schema=definitions,
        tenant_id=ACTOR.tenant_id,
        username=ACTOR.username,
    )
    v3_perm = Permission(ACTOR.username, bk_tenant_id=ACTOR.tenant_id)
    v3_perm.skip_check = False
    v3_perm.mode_provider = SimpleNamespace(get_mode=lambda resources=(): AuthMode.V3)
    v3_perm._providers = {"v3": v3_provider}
    monkeypatch.setattr(unified_permissions, "_monitor_permission", lambda _user: v3_perm)

    assert (
        unified_permissions.ensure_session_monitor_business_permission(req, 7, (ActionEnum.VIEW_BUSINESS.id,))
        == "view_business_v2"
    )
    assert v3_client.make_request.call_args.args[1] == "view_business_v2"
    v3_client.is_allowed_with_cache.assert_called_once()

    # V4 mode: view_business_v2 -> decode -> view_business -> V4 encode -> view_business
    v4_client = SimpleNamespace(direct_auth=Mock(return_value=True))
    v4_provider = V4PermissionProvider(
        v4_client,
        codec=MonitorV4Codec(),
        schema=definitions,
        system_id=settings.BK_IAM_SYSTEM_ID,
        tenant_id=ACTOR.tenant_id,
        username=ACTOR.username,
    )
    v4_perm = Permission(ACTOR.username, bk_tenant_id=ACTOR.tenant_id)
    v4_perm.skip_check = False
    v4_perm.mode_provider = SimpleNamespace(get_mode=lambda resources=(): AuthMode.V4)
    v4_perm._providers = {"v4": v4_provider}
    monkeypatch.setattr(unified_permissions, "_monitor_permission", lambda _user: v4_perm)

    assert (
        unified_permissions.ensure_session_monitor_business_permission(req, 7, (ActionEnum.VIEW_BUSINESS.id,))
        == "view_business_v2"
    )
    assert v4_client.direct_auth.call_args.kwargs["action_id"] == "view_business"


def test_search_event_log_total_origin_processor_and_mcp_replay_permissions(monkeypatch, interface):
    from ai_agent.services.alert_diagnosis_cards import (
        CardNormalizationError,
        extract_observability_from_evidence,
    )
    from ai_agent.services.card_interactions import decorate_trusted_card_data
    from kernel_api.resource import event as event_resource
    from monitor_web.data_explorer.event import resources as explorer_resources
    from monitor_web.data_explorer.event.core.processors.origin import OriginEventProcessor

    # 1. EventTotalResource handles 0-hit empty queryset cleanly without relying on IndexError fault tolerance.
    class _EmptyQS:
        def expression(self, *_a):
            return self

        def time_agg(self, *_a):
            return self

        def instant(self):
            return self

        def limit(self, *_a):
            return self

        def add_query(self, *_a):
            return self

        def __iter__(self):
            return iter([])

    monkeypatch.setattr(explorer_resources, "get_qs_from_req_data", lambda _d: _EmptyQS())
    monkeypatch.setattr(
        explorer_resources,
        "get_q_from_query_config",
        lambda _c: SimpleNamespace(alias=lambda *_a: SimpleNamespace(metric=lambda **_k: object())),
    )
    assert explorer_resources.EventTotalResource().perform_request({"query_configs": [{}]}) == {"total": 0}

    # 2. Real OriginEventProcessor output -> SearchEventLogResource (normal & APM, plus error/offset degradation).
    processed = OriginEventProcessor().process(
        [
            {
                "_meta": {"__doc_id": "synth-doc-1", "__data_label": "k8s_event", "_time_": 1700000120000},
                "time": 1700000120000,
                "event_name": "SyntheticRestart",
                "target": "cluster-a/ns-a/Pod/pod-1",
                "event": {"content": "synthetic restart"},
                "dimensions": {"type": "Warning"},
            }
        ]
    )
    monkeypatch.setattr(
        event_resource.EventLogsResource,
        "request",
        lambda _self, params: {"list": processed, "query_config": params},
    )
    monkeypatch.setattr(
        event_resource.APMEventLogsResource,
        "request",
        lambda _self, params: {
            "list": processed,
            "query_config": {**params, "query_configs": [{"mutated_by_apm": True}]},
        },
    )
    monkeypatch.setattr(event_resource.EventTotalResource, "validate_request_data", lambda _self, p: p)

    seen_apm_total_configs = []

    def validate_apm_total(_self, p):
        seen_apm_total_configs.append(p["query_configs"])
        return p

    monkeypatch.setattr(event_resource.APMEventTotalResource, "validate_request_data", validate_apm_total)
    monkeypatch.setattr(event_resource.EventTotalResource, "perform_request", lambda _self, _p: {"total": 14})

    base_req = {
        "bk_biz_id": 7,
        "data_source_label": "custom",
        "data_type_label": "event",
        "table": "sample.events",
        "query_string": "SyntheticRestart",
        "start_time": "1700000000",
        "end_time": "1700003600",
        "limit": 20,
        "offset": 0,
        "sort": [],
        "app_name": "",
        "service_name": "",
    }
    normal_res = event_resource.SearchEventLogResource().perform_request(base_req)
    assert normal_res["total"] == 14

    apm_req = {**base_req, "table": "builtin", "app_name": "demo-app", "service_name": "order-svc"}
    apm_res = event_resource.SearchEventLogResource().perform_request(apm_req)
    assert apm_res["total"] == 14
    assert seen_apm_total_configs == [
        [
            {
                "data_source_label": "custom",
                "data_type_label": "event",
                "table": "builtin",
                "query_string": "SyntheticRestart",
            }
        ]
    ]

    # Timeout/error in EventTotalResource degrades total to None instead of fake 0; inconsistent offset also degrades.
    monkeypatch.setattr(event_resource.EventTotalResource, "perform_request", lambda _self, _p: {"total": 2})
    assert event_resource.SearchEventLogResource().perform_request({**base_req, "offset": 5})["total"] is None

    monkeypatch.setattr(
        event_resource.EventTotalResource,
        "perform_request",
        Mock(side_effect=TimeoutError("unify-query timeout")),
    )
    failed_res = event_resource.SearchEventLogResource().perform_request(base_req)
    assert failed_res["total"] is None
    with pytest.raises(CardNormalizationError, match="未返回事件总数"):
        extract_observability_from_evidence(
            "event_records", {"tool_name": "search_event_log", "ref_id": "r-err", "data": failed_res}
        )

    # 3. Project real OriginEventProcessor output into 0.1.4 card and verify Whale MCP replay authorization.
    collector = generative_ui.TurnPublicationCollector(
        session_code=CODE, username=ACTOR.username, bk_biz_id=7, tenant_id=ACTOR.tenant_id, turn_id="evt-turn"
    )
    apm_card_data, _ = extract_observability_from_evidence(
        "event_records", {"tool_name": "search_event_log", "ref_id": "r-apm", "data": apm_res}
    )
    apm_card_data = decorate_trusted_card_data(
        "event_records",
        apm_card_data,
        bk_biz_id=7,
        event_query=apm_req,
        time_window={"start_time": 1700000000, "end_time": 1700003600},
    )
    norm_card_data, _ = extract_observability_from_evidence(
        "event_records", {"tool_name": "search_event_log", "ref_id": "r-norm", "data": normal_res}
    )
    norm_card_data = decorate_trusted_card_data(
        "event_records",
        norm_card_data,
        bk_biz_id=7,
        event_query=base_req,
        time_window={"start_time": 1700000000, "end_time": 1700003600},
    )
    apm_pub = collector.publish(
        "event_records",
        apm_card_data,
        title="APM 事件",
        query_context={
            "source_tool": "search_event_log",
            "bk_biz_id": 7,
            "table": "builtin",
            "data_source_label": "custom",
            "data_type_label": "event",
            "app_name": "demo-app",
            "service_name": "order-svc",
        },
    )
    norm_pub = collector.publish(
        "event_records",
        norm_card_data,
        title="普通事件",
        query_context={
            "source_tool": "search_event_log",
            "bk_biz_id": 7,
            "table": "sample.events",
            "data_source_label": "custom",
            "data_type_label": "event",
        },
    )
    collector.bind(assistant_message_id="msg-evt-replay")
    artifacts = generative_ui.GenerativeUIPublicationStore.list_authorized_for_mcp(
        [apm_pub, norm_pub],
        tenant_id=ACTOR.tenant_id,
        session_code=CODE,
        username=ACTOR.username,
        bk_biz_id=7,
        include_resource_context=True,
    )

    apm_granted = True
    normal_granted = False

    def auth_tool(_actor, _biz, tool_name, *, resource_context=None):
        ctx = resource_context or {}
        if (
            tool_name == "search_event_log"
            and ctx.get("app_name") == "demo-app"
            and ctx.get("service_name") == "order-svc"
        ):
            if apm_granted:
                return
            raise PermissionDenied("apm revoked")
        if tool_name == "search_event_log" and ctx.get("table") == "sample.events" and not ctx.get("app_name"):
            if normal_granted:
                return
            raise PermissionDenied("table denied")
        if tool_name == "list_events":
            return
        raise PermissionDenied(f"unexpected {tool_name} {ctx}")

    monkeypatch.setattr(sessions, "authorize_observability_tool", auth_tool)

    # User with ONLY APM app grant (no space explore_metric_v2): APM card allowed, normal table card denied.
    checker1 = sessions._artifact_access_checker(ACTOR, 7)
    assert checker1(artifacts[0]) is True
    assert checker1(artifacts[1]) is False

    # User with space explore_metric_v2 (`list_events` allowed) but revoked `demo-app` APM grant: APM card denied!
    apm_granted = False
    normal_granted = True
    checker2 = sessions._artifact_access_checker(ACTOR, 7)
    assert checker2(artifacts[0]) is False
    assert checker2(artifacts[1]) is True


def test_rum_application_reauthorization_enforces_instance_scope(monkeypatch):
    from ai_whale.mcp import identity
    from kernel_api.unified_mcp import permissions as auth
    from kernel_api.unified_mcp.registry import NATIVE_PERMISSIONS, load_tool_registry

    registry = load_tool_registry(native_tools=tuple(NATIVE_PERMISSIONS))
    monkeypatch.setattr("kernel_api.unified_mcp.registry.get_tool_registry", lambda: registry)
    monkeypatch.setattr(auth, "_validate_business_scope", lambda user, biz_id: None)

    for bad_app in ("", "  ", " trailing", None):
        ctx = {} if bad_app is None else {"app_name": bad_app}
        with pytest.raises(PermissionDenied):
            identity.authorize_observability_tool(ACTOR, 7, "search_rum_records", resource_context=ctx)

    called_states = []

    def fake_session_perm(tool, request, bk_biz_id, context=None, include_apply_guide=False, *, native_only=False):
        called_states.append((tool.name, context.get("app_name"), native_only))
        allowed = context.get("app_name") == "allowed-web"
        return {
            "state": "granted" if allowed else "missing",
            "authorized": allowed,
            "authorization_source": "native" if allowed else "none",
            "mode": "native_only",
            "action_id": "view_rum_application_v2",
            "apply_url": "https://iam.example.com/apply/rum",
        }

    monkeypatch.setattr(auth, "session_permission_state", fake_session_perm)
    granted = identity.authorize_observability_tool(
        ACTOR, 7, "search_rum_records", resource_context={"app_name": "allowed-web"}
    )
    assert granted["state"] == "granted"
    assert called_states[-1] == ("search_rum_records", "allowed-web", True)

    with pytest.raises(identity.ObservabilityPermissionDenied) as denied_exc:
        identity.authorize_observability_tool(
            ACTOR, 7, "search_rum_records", resource_context={"app_name": "denied-web"}
        )
    assert denied_exc.value.action_id == "view_rum_application_v2"
    assert denied_exc.value.resource == {"app_name": "denied-web"}

    check_tool = sessions._history_tool_access_checker(ACTOR, 7)
    assert check_tool("search_rum_records", {"bk_biz_id": 7}) is False
    assert check_tool("search_rum_records", {"bk_biz_id": 7, "app_name": "allowed-web"}) is True
    assert check_tool("search_rum_records", {"bk_biz_id": 7, "app_name": "denied-web"}) is False

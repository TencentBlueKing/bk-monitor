"""Only replay incident summaries while both current permissions still hold."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest
from rest_framework.exceptions import PermissionDenied

from ai_agent.services import observability_tools
from ai_agent.services.card_followup import resolve_followup
from ai_agent.services.generative_ui import (
    GENERATIVE_UI_EXTRA_KEY,
    UNAUTHORIZED_PLACEHOLDER,
    TurnPublicationCollector,
    hydrate_history_records,
)
from kernel_api.unified_mcp import permissions, registry

SCOPE = {"session_code": "session", "username": "reader", "bk_biz_id": 7}


@pytest.fixture
def access(settings, monkeypatch):
    settings.AI_WHALE_GENERATIVE_UI_ENABLED = True
    user = SimpleNamespace(username=SCOPE["username"], tenant_id="tenant")
    auth = SimpleNamespace(
        capture=Mock(return_value=user),
        incident=Mock(return_value="view_business_v2"),
        alert=Mock(return_value={"state": "granted"}),
    )
    monkeypatch.setattr(observability_tools, "capture_user_context", auth.capture)
    monkeypatch.setattr(observability_tools, "inprocess_request_scope", lambda *args: nullcontext("request"))
    monkeypatch.setattr(permissions, "ensure_session_monitor_business_permission", auth.incident)
    monkeypatch.setattr(permissions, "authenticated_session_user", Mock())
    monkeypatch.setattr(permissions, "session_permission_state", auth.alert)
    monkeypatch.setattr(registry, "get_tool_registry", lambda: {"get_alert_info": "alert-tool"})
    return auth


@pytest.mark.parametrize("prefix", ["whale", "alert"])
@pytest.mark.parametrize("tenant", ["tenant", ""])
def test_legacy_linked_card_rechecks_permissions_without_context_flag(access, prefix, tenant):
    collector = TurnPublicationCollector(**SCOPE, tenant_id=tenant, prefix=prefix)
    ref = collector.publish(
        "alert_conclusion",
        {"variant": "linked", "fields": [{"label": "关联线索", "value": "protected"}]},
        source_alert_id="42",
    )
    collector.bind(assistant_message_id="answer")
    record = {"role": "assistant", "content": "", "property": {"extra": {GENERATIVE_UI_EXTRA_KEY: collector.refs}}}
    token = ref["publication_id"] + ".0"
    if tenant:
        assert "protected" in hydrate_history_records([record], **SCOPE)[0]["content"]
        assert resolve_followup(token, **SCOPE)["alert_id"] == "42"
        assert access.incident.call_count == access.alert.call_count == 2
        access.incident.side_effect = PermissionDenied()
    assert hydrate_history_records([record], **SCOPE)[0]["content"] == UNAUTHORIZED_PLACEHOLDER
    with pytest.raises(PermissionDenied):
        resolve_followup(token, **SCOPE)


def _record(*, tenant="tenant", incident=True, ordinary=False):
    collector = TurnPublicationCollector(**SCOPE, tenant_id=tenant)
    if incident:
        collector.publish(
            "common.text",
            {"content": "protected"},
            title="private-title",
            query_context={"requires_incident_view": True},
        )
    if ordinary:
        collector.publish("common.text", {"content": "ordinary"})
    collector.bind(assistant_message_id="answer")
    return {"role": "assistant", "content": "", "property": {"extra": {GENERATIVE_UI_EXTRA_KEY: collector.refs}}}


@pytest.mark.parametrize("granted", [True, False])
@pytest.mark.parametrize("legacy", [True, False])
def test_report_replay_and_followup_require_native_alert_view(access, granted, legacy):
    # 原生告警权限与 MCP 工具权限相反，验证两种情况下均以原生权限为准。
    def check(tool, request, biz, *, native_only=False, **kwargs):
        allowed = granted if native_only else not granted
        return {"state": "granted" if allowed else "missing"}

    access.alert.side_effect = check
    collector = TurnPublicationCollector(**SCOPE, tenant_id="tenant")
    ref = collector.publish(
        "alert_conclusion",
        {"variant": "unlinked", "fields": [{"label": "原因", "value": "protected"}]},
        source_alert_id="42",
        query_context={} if legacy else {"requires_alert_view": True},
    )
    collector.bind(assistant_message_id="answer")
    row = {"role": "assistant", "content": "", "property": {"extra": {GENERATIVE_UI_EXTRA_KEY: collector.refs}}}
    content = hydrate_history_records([row], **SCOPE)[0]["content"]
    token = ref["publication_id"] + ".0"
    if granted:
        assert "protected" in content
        assert resolve_followup(token, **SCOPE)["alert_id"] == "42"
    else:
        assert content == UNAUTHORIZED_PLACEHOLDER
        with pytest.raises(PermissionDenied):
            resolve_followup(token, **SCOPE)
    access.incident.assert_not_called()


def test_recheck_once_per_replay_and_keep_ordinary_card_when_access_revoked(access):
    record = _record(ordinary=True)
    allowed = hydrate_history_records([record, record], **SCOPE)
    assert all("protected" in row["content"] for row in allowed)
    access.incident.assert_called_once_with("request", 7, ("view_business_v2",))
    access.alert.assert_called_once_with("alert-tool", "request", 7, native_only=True)

    access.alert.return_value = {"state": "missing"}
    denied = hydrate_history_records(allowed, **SCOPE)
    assert access.alert.call_count == 2
    ordinary_refs = record["property"]["extra"][GENERATIVE_UI_EXTRA_KEY][1:]
    for row in denied:
        assert "ordinary" in row["content"] and "protected" not in row["content"]
        assert row["property"]["extra"][GENERATIVE_UI_EXTRA_KEY] == ordinary_refs


@pytest.mark.parametrize("failure", [PermissionDenied(), RuntimeError()])
def test_failed_incident_check_does_not_break_other_history(access, failure):
    access.incident.side_effect = failure
    denied, plain = hydrate_history_records([_record(), {"role": "assistant", "content": "plain"}], **SCOPE)
    assert denied["content"] == UNAUTHORIZED_PLACEHOLDER
    assert "extra" not in denied["property"]
    assert plain["content"] == "plain"
    access.alert.assert_not_called()


@pytest.mark.parametrize("tenant", ["", "other"])
def test_check_tenant_per_card_even_after_authorized_replay(access, tenant):
    visible, hidden = hydrate_history_records([_record(), _record(tenant=tenant)], **SCOPE)
    assert "protected" in visible["content"]
    assert hidden["content"] == UNAUTHORIZED_PLACEHOLDER
    access.incident.assert_called_once()


def test_no_permission_lookup_for_ordinary_cards_or_mismatched_identity(access):
    ordinary = hydrate_history_records([_record(incident=False, ordinary=True)], **SCOPE)
    assert "ordinary" in ordinary[0]["content"]
    record = _record()
    other_biz = hydrate_history_records([record], **{**SCOPE, "bk_biz_id": 8})
    assert other_biz[0]["content"] == UNAUTHORIZED_PLACEHOLDER
    access.capture.assert_not_called()
    access.capture.return_value.username = "other"
    assert hydrate_history_records([record], **SCOPE)[0]["content"] == UNAUTHORIZED_PLACEHOLDER
    access.capture.return_value = None
    assert hydrate_history_records([record], **SCOPE)[0]["content"] == UNAUTHORIZED_PLACEHOLDER
    access.incident.assert_not_called()


def _linked_panel_records(*, binding=None, duplicate=False):
    from ai_agent.services.card_interactions import decorate_trusted_card_data

    collector = TurnPublicationCollector(**SCOPE, tenant_id="tenant", turn_id="legacy")
    context = {"requires_incident_view": True, "requires_alert_view": True, "trusted_trace_source": "alert_diagnosis"}
    if binding is not None:
        context["member_evidence"] = binding
    dimension = {"items": [{"id": "d1", "dimensions": {"unit": "alpha"}}]}
    data = decorate_trusted_card_data("alert_dimension", dimension, bk_biz_id=SCOPE["bk_biz_id"])
    collector.publish("alert_dimension", data, source_alert_id="42", query_context=context)
    collector.publish(
        "alert_log",
        {"items": [{"id": "l1", "sample": "other-unit"}]},
        source_alert_id="42",
        query_context={**context, "index_set_id": 17},
    )
    if duplicate:
        collector.publish("alert_dimension", data, source_alert_id="43", query_context=context)
    collector.bind(assistant_message_id="reply")
    assistant = {
        "role": "assistant",
        "content": "sensitive narrative",
        "property": {"turn_id": "legacy", "extra": {GENERATIVE_UI_EXTRA_KEY: collector.refs, "alert_queries": ["log"]}},
    }
    return assistant, collector.refs, dimension


@pytest.fixture
def replay(access, monkeypatch):
    from ai_agent.services import alert_diagnosis_cards

    access.alert.return_value = {"state": "granted", "authorization_source": "native"}
    monkeypatch.setattr(registry, "get_tool_registry", lambda: {"get_alert_info": "view", "search_logs": "logs"})
    access.read = Mock()
    monkeypatch.setattr(alert_diagnosis_cards, "_fetch_standalone_alert_analysis", access.read)
    return access


def _latest_member_panel(data):
    return {
        "status": "ready",
        "source_type": "incident_analysis",
        "is_mock": False,
        "summary": {"reuse_method": "workspace", "incident_id": "15", "workspace_version_id": 4},
        "cards": [{"card_type": "alert_dimension", "data": data}],
    }


def test_legacy_replay_intersection_scrubs_other_member_and_model(replay):
    from ai_agent.services.generative_ui import GenerativeUIPublicationStore, HistoryPublicationAccess

    record, refs, dimension = _linked_panel_records()
    replay.read.return_value = _latest_member_panel(dimension)
    hydrated = hydrate_history_records([record], **SCOPE)[0]
    assert "alpha" in hydrated["content"]
    assert "other-unit" not in hydrated["content"] and "sensitive narrative" not in hydrated["content"]
    assert hydrated["property"]["extra"] == {GENERATIVE_UI_EXTRA_KEY: refs[:1]}
    assert record["content"] == "sensitive narrative"
    replay.read.assert_called_once_with(
        username="reader", bk_biz_id=7, alert_id="42", components=["report"], resource_permission=ANY
    )
    assert HistoryPublicationAccess(**SCOPE).authorized(refs, turn_id="legacy") == ([], True)
    assert (
        GenerativeUIPublicationStore.get_authorized_for_mcp(
            refs[1]["publication_id"], tenant_id="tenant", turn_id="legacy", **SCOPE
        )
        is None
    )
    with pytest.raises(PermissionDenied):
        resolve_followup(refs[1]["publication_id"] + ".0", **SCOPE)


def test_legacy_same_kind_changed_content_and_distinct_members(replay):
    record, refs, _ = _linked_panel_records(duplicate=True)
    replay.read.return_value = _latest_member_panel({"items": [{"id": "d1", "dimensions": {"unit": "beta"}}]})
    hidden = hydrate_history_records([record], **SCOPE)[0]
    assert hidden["content"] == UNAUTHORIZED_PLACEHOLDER
    assert "extra" not in hidden["property"]
    assert [call.kwargs["alert_id"] for call in replay.read.call_args_list] == ["42", "43"]


@pytest.mark.parametrize("reason", ["upstream", "mock", "standalone", "denied", "tenant", "missing"])
def test_legacy_replay_unavailable_is_not_evidence(replay, reason):
    record, refs, dimension = _linked_panel_records()
    latest = _latest_member_panel(dimension)
    replay.read.return_value = latest
    if reason == "upstream":
        replay.read.side_effect = TimeoutError
    if reason == "mock":
        latest["is_mock"] = True
    if reason == "standalone":
        latest["source_type"] = "alert_analysis"
    if reason == "denied":
        replay.alert.return_value = {"state": "missing"}
    if reason == "tenant":
        replay.capture.return_value.tenant_id = "another"
    if reason == "missing":
        latest["cards"] = []
    assert hydrate_history_records([record], **SCOPE)[0]["content"] == UNAUTHORIZED_PLACEHOLDER
    if reason in {"denied", "tenant"}:
        replay.read.assert_not_called()


@pytest.mark.parametrize(
    "alert,version,kept", [("42", 9, True), ("43", 9, False), ("42", True, False), ("42", 0, False)]
)
def test_bound_member_skips_lookup_but_rechecks_resource(replay, alert, version, kept):
    record, refs, _ = _linked_panel_records(
        binding={"alert_id": alert, "incident_id": "13", "workspace_version_id": version}
    )
    replay.alert.side_effect = lambda tool, *a, **kw: {
        "state": "granted",
        "authorization_source": "native" if tool == "view" else "mcp",
    }
    hydrated = hydrate_history_records([record], **SCOPE)[0]
    assert ("alpha" in hydrated["content"]) is kept
    assert "other-unit" not in hydrated["content"]
    replay.read.assert_not_called()


@pytest.mark.parametrize("score,allowed", [(1, True), (2, False), (True, False), ("1", False)])
def test_score_json_roundtrip_requires_original_digest_without_mutating_storage(replay, score, allowed):
    from copy import deepcopy

    from ai_agent.services.generative_ui import GenerativeUIPublicationStore, compute_spec_digest
    from ai_agent.services.incident_card_replay import IncidentCardReplay

    _, refs, _ = _linked_panel_records(binding={"alert_id": "42", "incident_id": "19", "workspace_version_id": 5})
    record = deepcopy(GenerativeUIPublicationStore._load_record(refs[0]["publication_id"]))
    spec = record["spec"]
    item = spec["elements"][spec["root"]]["props"]["data"]["items"][0]
    item["score"] = 1.0
    record["content_digest"] = compute_spec_digest(
        "alert_dimension", spec, source_alert_id="42", query_context=record["query_context"]
    )
    item["score"] = score
    restored = IncidentCardReplay(lambda *_: True).verified(record)
    assert (restored is not None) is allowed
    assert type(item["score"]) is type(score)
    if allowed:
        assert type(restored["spec"]["elements"]["card"]["props"]["data"]["items"][0]["score"]) is float
    replay.read.assert_not_called()


@pytest.mark.parametrize("version,extra,retain", [(4, "", True), (5, "", False), (4, " private", False)])
def test_filtered_replay_only_preserves_verified_same_revision_link(replay, settings, version, extra, retain):
    settings.BK_INCIDENT_SAAS_HOST = "https://incident.example"
    from ai_agent.services.direct_diagnosis import _scope_reply

    collector = TurnPublicationCollector(**SCOPE, tenant_id="tenant", turn_id="original")
    ctx = {"requires_alert_view": True, "requires_incident_view": True}
    collector.publish(
        "alert_conclusion",
        {"variant": "linked", "fields": [{"label": "原因", "value": "known"}]},
        source_alert_id="42",
        query_context=ctx,
    )
    collector.publish(
        "alert_log",
        {"items": [{"id": "log", "sample": "protected"}]},
        source_alert_id="42",
        query_context={**ctx, "index_set_id": 17},
    )
    collector.bind(assistant_message_id="answer")
    replay.read.return_value = _latest_member_panel({})
    canonical = _scope_reply(
        {
            "source_type": "incident_analysis",
            "bk_biz_id": 7,
            "evidence_summary": {"incident_id": "15", "workspace_version_id": version, "reuse_method": "workspace"},
        }
    )
    assert "workspace_version_id" in canonical
    row = {
        "role": "assistant",
        "content": canonical + extra,
        "property": {"turn_id": "original", "extra": {GENERATIVE_UI_EXTRA_KEY: collector.refs}},
    }
    answer = hydrate_history_records([row], **SCOPE)[0]["content"]
    assert ("workspace_version_id" in answer) is retain
    assert "private" not in answer and "protected" not in answer and "known" in answer


@pytest.fixture
def web_sessions(replay, settings, monkeypatch):
    import sys
    from pathlib import Path
    from types import ModuleType

    # The isolated agent test environment does not initialize the Django application registry.
    host = ModuleType("ai_whale")
    host.__path__ = [str(Path(__file__).resolve().parents[2] / "bkmonitor" / "ai_whale")]
    monkeypatch.setitem(sys.modules, "ai_whale", host)
    monkeypatch.setitem(sys.modules, "bkmonitor.iam", SimpleNamespace(ActionEnum=Mock(), Permission=Mock()))
    from ai_whale.mcp import sessions

    settings.AI_AGENT_STREAM_PROTOCOL = "agui"
    settings.BK_INCIDENT_SAAS_HOST = "https://incident.example"
    replay.capture.return_value.user = Mock()
    monkeypatch.setattr(sessions, "authorize_business_id", Mock())
    return sessions


def test_web_read_does_not_invalidate_attested_turn_on_reload(web_sessions, monkeypatch):
    from ai_agent.services import agui_api
    from ai_agent.services.agui_history import EVIDENCE_SCOPES_KEY

    session = {"data": {"bk_biz_id": 7, "bk_tenant_id": "tenant"}}
    check = Mock(return_value=True)
    monkeypatch.setattr(web_sessions, "_turn_access_checker", lambda *args: check)
    evidence = {"tool_name": "get_alert_info", "tool_args": {"id": "42"}}
    rows = [
        {"role": "user", "content": "查看告警", "property": {"turn_id": "a", "extra": {"alert_id": "42"}}},
        {"role": "assistant", "id": "mid", "content": "正在查询", "property": {"turn_id": "a"}},
        {
            "role": "assistant",
            "id": "answer",
            "status": "complete",
            "content": "已核验的报告",
            "property": {"turn_id": "a", "extra": {EVIDENCE_SCOPES_KEY: [evidence]}},
        },
    ]
    api = SimpleNamespace(update_chat_session_content=Mock(return_value={"result": True}))
    for allowed in (True, False, True):
        check.return_value = allowed
        assert agui_api.seal_unattested_followups(api, "session", "reader", rows, verified_records=True)
        output = agui_api.frontend_history({"data": rows}, session=session, **SCOPE)
        assert ("已核验的报告" in str(output)) is allowed
        assert ("正在查询" in str(output)) is allowed
    api.update_chat_session_content.assert_not_called()


@pytest.mark.parametrize("reject", ["", "resource", "inherited", "binding", "tenant", "unverified", "digest"])
def test_web_history_rechecks_stale_scope_before_independent_render(replay, web_sessions, monkeypatch, reject):
    from ai_agent.services import agui_api
    from ai_agent.services.agui_history import EVIDENCE_SCOPES_KEY, UNVERIFIED_EVIDENCE_KEY
    from ai_agent.services.direct_diagnosis import _scope_reply
    from ai_agent.services.generative_ui import GenerativeUIPublicationStore

    sessions = web_sessions
    checked = []

    def check(tools, artifacts):
        for item in artifacts:
            if item["card_type"] == "alert_log":
                checked.append((item["query_context"]["index_set_id"], "spec" in item))
                return reject != "resource" and not (reject == "inherited" and len(artifacts) == 1)
        return True

    monkeypatch.setattr(sessions, "_turn_access_checker", lambda *args: check)
    replay.read.return_value = _latest_member_panel({})
    canonical = _scope_reply(
        {"source_type": "incident_analysis", "bk_biz_id": 7, "evidence_summary": replay.read.return_value["summary"]}
    )
    rows = []
    scopes = []
    for i in (1, 2):
        tid = f"turn{i}"
        mid = f"answer{i}"
        collector = TurnPublicationCollector(**SCOPE, tenant_id="tenant", turn_id=tid)
        ctx = {"requires_alert_view": True, "requires_incident_view": True}
        collector.publish(
            "alert_conclusion",
            {"variant": "linked", "fields": [{"label": "原因", "value": f"kept{i}"}]},
            source_alert_id="42",
            query_context=ctx,
        )
        if i == 1:
            ref = collector.publish(
                "alert_log",
                {"items": [{"id": "log", "sample": "other-member"}]},
                source_alert_id="42",
                query_context={**ctx, "index_set_id": 17},
            )
            scopes.append({"turn_id": tid, "assistant_message_id": mid, "publication_id": ref["publication_id"]})
        collector.bind(assistant_message_id=mid)
        extra = {
            GENERATIVE_UI_EXTRA_KEY: collector.refs,
            EVIDENCE_SCOPES_KEY: list(scopes),
            "alert_queries": ["private"],
        }
        if reject == "unverified":
            extra[UNVERIFIED_EVIDENCE_KEY] = True
        rows.extend(
            [
                {"role": "user", "content": "告警42", "property": {"turn_id": tid}},
                {
                    "role": "assistant",
                    "id": mid if reject != "binding" else "other",
                    "content": canonical,
                    "property": {"turn_id": tid, "extra": extra},
                },
            ]
        )
    if reject == "digest":
        original = GenerativeUIPublicationStore._load_record
        monkeypatch.setattr(
            GenerativeUIPublicationStore, "_load_record", lambda pid: {**original(pid), "content_digest": "bad"}
        )
    session = {"data": {"bk_biz_id": 7, "bk_tenant_id": "wrong" if reject == "tenant" else "tenant"}}
    answer = agui_api.frontend_history({"data": rows}, session=session, **SCOPE)
    assert "other-member" not in str(answer) and "private" not in str(answer)
    if reject in ("", "inherited"):
        assert "kept1" in answer[1]["content"] and canonical in answer[1]["content"]
        assert ("kept2" in answer[3]["content"]) is (reject == "")
        assert checked and all(pair == (17, False) for pair in checked)
    else:
        assert answer[1]["role"] == answer[3]["role"] == "hidden"
    actor = sessions.WhaleActor("reader", "tenant", Mock())
    assert not sessions._authorized_records(actor, "session", 7, rows)

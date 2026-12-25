"""Only replay incident summaries while both current permissions still hold."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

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

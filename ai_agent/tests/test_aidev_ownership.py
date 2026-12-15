"""Regression tests for AIDEV session ownership checks, pre-claimed AG-UI runs, and MCP artifact auth."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rest_framework.exceptions import NotFound

from ai_agent.core.aidev_interface import AIDevInterface
from ai_agent.services import agui_api
from ai_agent.services.agui import ChatRun
from ai_agent.services.alert_diagnosis_cards import normalize_metric_series_data
from ai_agent.services.generative_ui import (
    GenerativeUIPublicationStore,
    build_card_spec,
    compute_spec_digest,
)


@pytest.mark.parametrize("access_only", [True, False])
def test_retrieve_owned_chat_session_rejects_conflicting_owner_fields(access_only):
    """Conflicting username/created_by fields must fail closed in both access_only and full modes."""
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    interface.api_client.api.retrieve_chat_session.return_value = {
        "result": True,
        "data": {
            "session_code": "monitor-2-" + "a" * 32,
            "username": "user-a",
            "created_by": "user-b",
        },
    }
    interface.api_client.api.list_chat_session.return_value = {
        "result": True,
        "data": {"results": [{"session_code": "monitor-2-" + "a" * 32, "username": "user-a"}], "count": 1},
    }

    with pytest.raises(NotFound):
        interface.retrieve_owned_chat_session("monitor-2-" + "a" * 32, username="user-a", access_only=access_only)


@pytest.mark.parametrize("access_only", [True, False])
def test_retrieve_owned_chat_session_rejects_mismatched_session_code(access_only):
    """If AIDEV returns a different session_code than requested, refuse to trust it."""
    interface = AIDevInterface.__new__(AIDevInterface)
    interface.api_client = Mock()
    interface.api_client.api.retrieve_chat_session.return_value = {
        "result": True,
        "data": {
            "session_code": "monitor-2-" + "b" * 32,
            "username": "user-a",
        },
    }

    with pytest.raises(NotFound):
        interface.retrieve_owned_chat_session("monitor-2-" + "a" * 32, username="user-a", access_only=access_only)


def test_prepare_history_accepts_preclaimed_run_handle(monkeypatch):
    """Coordinated MCP workers pass a pre-claimed run handle so prepare_history skips duplicate lock acquisition."""
    chat_run_cls = Mock(
        side_effect=AssertionError("prepare_history must not create a new ChatRun when run is provided")
    )
    monkeypatch.setattr(agui_api, "ChatRun", chat_run_cls)

    preclaimed = ChatRun("monitor-2-" + "a" * 32, "user-a")
    interface = Mock()
    interface.api_client = SimpleNamespace(api=Mock())
    interface.retrieve_owned_chat_session.return_value = {"result": True, "data": {"is_temporary": False}}
    interface.iter_chat_session_contents.return_value = [
        {"id": 1, "role": "user", "content": "check alerts", "status": "complete", "property": {"turn_id": "turn-1"}}
    ]

    history, returned_run = agui_api.prepare_history(
        interface,
        "monitor-2-" + "a" * 32,
        "user-a",
        run=preclaimed,
    )
    assert returned_run is preclaimed
    assert history.user_input == "check alerts"
    chat_run_cls.assert_not_called()


def test_generative_ui_store_mcp_authorization_and_query_context_stripping(monkeypatch):
    """MCP artifact lookup enforces tenant/owner/biz/turn/message/bound/digest and strips query_context."""
    data, _ = normalize_metric_series_data(
        title="CPU Usage",
        unit="%",
        dimensions=[{"key": "host", "value": "node-01"}],
        series=[{"key": "cpu_total", "alias": "CPU", "datapoints": [[42.5, 1730000000000]]}],
    )
    spec = build_card_spec("metric_series", data)
    qctx = {"internal_sql": "SELECT secret FROM internal_table"}
    digest = compute_spec_digest("metric_series", spec, source_alert_id="12345", query_context=qctx)

    base_record = {
        "publication_id": "pub-valid-1",
        "tenant_id": "tenant-a",
        "username": "user-a",
        "bk_biz_id": 100,
        "session_code": "monitor-100-" + "a" * 32,
        "turn_id": "turn-1",
        "assistant_message_id": "msg-1",
        "sequence": 1,
        "status": "bound",
        "contract_version": "0.1.3",
        "card_type": "metric_series",
        "component": "bkm.metric_series",
        "block_id": "blk-1",
        "title": "CPU Usage",
        "spec": spec,
        "content_digest": digest,
        "fallback_text": "CPU 42.5%",
        "source_alert_id": "12345",
        "query_context": qctx,
    }
    records = {
        "pub-valid-1": base_record,
        "pub-tampered": {**base_record, "publication_id": "pub-tampered", "content_digest": "0" * 64},
        "pub-draft": {**base_record, "publication_id": "pub-draft", "status": "staged"},
        "pub-tenant-b": {**base_record, "publication_id": "pub-tenant-b", "tenant_id": "tenant-b"},
    }
    monkeypatch.setattr(GenerativeUIPublicationStore, "_load_record", classmethod(lambda cls, pid: records.get(pid)))

    artifact = GenerativeUIPublicationStore.get_authorized_for_mcp(
        "pub-valid-1",
        tenant_id="tenant-a",
        username="user-a",
        bk_biz_id=100,
        session_code=base_record["session_code"],
        turn_id="turn-1",
        assistant_message_id="msg-1",
    )
    assert artifact is not None
    assert artifact["publication_id"] == "pub-valid-1"
    assert artifact["card_type"] == "metric_series"
    assert "query_context" not in artifact
    assert "internal_sql" not in str(artifact)

    # Tampered digest, non-bound status, wrong tenant, or wrong turn must all fail closed.
    for bad_id in ("pub-tampered", "pub-draft", "pub-tenant-b"):
        assert (
            GenerativeUIPublicationStore.get_authorized_for_mcp(
                bad_id,
                tenant_id="tenant-a",
                username="user-a",
                bk_biz_id=100,
                session_code=base_record["session_code"],
                turn_id="turn-1",
                assistant_message_id="msg-1",
            )
            is None
        )

    listed = GenerativeUIPublicationStore.list_authorized_for_mcp(
        [{"publication_id": "pub-valid-1"}, {"publication_id": "pub-tampered"}, {"publication_id": "pub-draft"}],
        tenant_id="tenant-a",
        username="user-a",
        bk_biz_id=100,
        session_code=base_record["session_code"],
        turn_id="turn-1",
        assistant_message_id="msg-1",
    )
    assert [item["publication_id"] for item in listed] == ["pub-valid-1"]

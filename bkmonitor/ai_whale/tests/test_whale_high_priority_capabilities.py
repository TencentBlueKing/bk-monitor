"""Synthetic end-to-end tests for the 5 high-priority AI Whale capabilities in BlueKing Monitor."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
import threading
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import django
from django.apps import apps
from django.conf import settings as django_settings

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ai_whale.tests.offline_settings")
if not apps.ready:
    django.setup()

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import resolve
from PIL import Image
import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from ai_agent.services.agui import ChatRun
from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, GenerativeUIPublicationStore
from ai_agent.services.hermes_executor import HermesChatExecutor, build_model_config
from ai_agent.services.whale_capabilities import (
    get_steer_mailbox,
    prepare_monitor_doc_schema_runtime,
    steer_scope_key,
)
from ai_whale.resources import resources
from bkmonitor.iam.drf import BusinessActionPermission


def _make_png_bytes(width: int = 32, height: int = 32) -> bytes:
    buf = BytesIO()
    img = Image.new("RGB", (width, height), color=(24, 120, 200))
    img.save(buf, format="PNG")
    return buf.getvalue()


def _dispatch_url(method: str, path: str, *, data=None, format_name: str | None = "json", user=None, biz_id: int = 2):
    factory = APIRequestFactory()
    fn = getattr(factory, method.lower())
    kwargs = {}
    if data is not None:
        kwargs["data"] = data
        if format_name is not None:
            kwargs["format"] = format_name
    request = fn(path, **kwargs)
    request.biz_id = biz_id
    from bkmonitor.utils.request import set_request

    auth_user = user or SimpleNamespace(is_authenticated=True, username="demo-user", tenant_id="default")
    request.user = auth_user
    force_authenticate(request, user=auth_user)
    set_request(request)
    match = resolve(urlsplit(path).path, urlconf="ai_whale.urls")
    return match.func(request, **match.kwargs)


@pytest.fixture(autouse=True)
def _clean_cache_and_permissions(monkeypatch):
    cache.clear()
    monkeypatch.setattr(django_settings, "AI_AGENT_BACKEND", "hermes", raising=False)
    monkeypatch.setattr(django_settings, "AI_AGENT_STREAM_PROTOCOL", "agui", raising=False)
    monkeypatch.setattr(
        django_settings, "AIDEV_AGENT_LLM_GW_ENDPOINT", "https://aidev-gateway.example.com/v1", raising=False
    )
    monkeypatch.setattr(django_settings, "AI_AGENT_HERMES_LLM_API_KEY", "", raising=False)
    monkeypatch.setattr(django_settings, "AI_AGENT_HERMES_LLM_REASONING_EFFORT", "", raising=False)
    monkeypatch.setattr(BusinessActionPermission, "has_permission", lambda *args, **kwargs: True)
    monkeypatch.setattr(resources, "get_request_username", lambda: "demo-user")
    import ai_whale.views as whale_views

    monkeypatch.setattr(whale_views, "get_request_username", lambda: "demo-user")
    yield
    cache.clear()


# -------------------- 1. Agent Info & Session Fork -------------------- #


def test_agent_info_exposes_capabilities_and_safe_prompt_setting(monkeypatch):
    raw_payload = {
        "result": True,
        "data": {
            "agent_code": "synthetic-agent",
            "agent_name": "Synthetic Monitor Assistant",
            "saas_url": "https://internal.example.invalid",
            "otel_info": {"token": "secret-placeholder"},
            "related_skills": [{"id": 11, "skill_code": "log_triage", "skill_name": "Log Triage"}],
            "prompt_setting": {
                "llm_code": "model-alpha",
                "support_upload": True,
                "content": [
                    {"role": "system", "content": "CONFIDENTIAL SYSTEM PROMPT"},
                    {"role": "pause", "content": "请补充要查询的业务范围"},
                ],
            },
        },
    }
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "retrieve_agent_config",
        Mock(return_value=raw_payload),
    )

    resp = _dispatch_url("GET", "/chat/agent/info/")
    assert resp.status_code == 200
    body = json.loads(resp.render().content)
    assert body["result"] is True
    info = body["data"]
    assert "session_fork" in info["capabilities"]
    assert "session_steer" in info["capabilities"]
    assert "saas_url" not in info
    assert "otel_info" not in info
    assert info["prompt_setting"]["support_upload"] is True
    assert info["prompt_setting"]["content"] == [{"role": "pause", "content": "请补充要查询的业务范围"}]
    assert "CONFIDENTIAL" not in json.dumps(info)
    assert info["related_skills"][0]["skill_code"] == "log_triage"


def test_session_fork_clones_attachments_and_generative_ui_publications(monkeypatch):
    monkeypatch.setattr(django_settings, "AI_WHALE_GENERATIVE_UI_REQUIRE_DURABLE_STORE", False, raising=False)

    # Seed an attachment via HTTP upload and a bound generative UI publication in source session
    src_session = "monitor-2-" + "a" * 32
    dst_session = "monitor-2-" + "b" * 32
    monkeypatch.setattr(
        resources.aidev_interface,
        "retrieve_owned_chat_session",
        lambda code, username, **kw: {"result": True, "data": {"session_code": code, "created_by": username}},
    )
    seed_upload_resp = _dispatch_url(
        "POST",
        f"/chat/session/{src_session}/pv_files/upload/",
        data={"files": [SimpleUploadedFile("triage.md", b"# Synthetic note\nall clear", content_type="text/markdown")]},
        format_name="multipart",
    )
    assert seed_upload_resp.status_code == 200
    uploaded_path = json.loads(seed_upload_resp.render().content)["data"]["results"][0]["path"]

    from ai_agent.services.alert_diagnosis_cards import normalize_metric_series_data
    from ai_agent.services.generative_ui import build_card_spec

    metric_data, _ = normalize_metric_series_data(
        title="CPU Usage",
        unit="%",
        dimensions=[{"key": "host", "value": "host-node-01"}],
        series=[{"key": "cpu_total", "alias": "CPU 总使用率", "datapoints": [[42.5, 1730000000000]]}],
    )
    valid_spec = build_card_spec("metric_series", metric_data)

    pub_ref = GenerativeUIPublicationStore.save(
        session_code=src_session,
        username="demo-user",
        bk_biz_id=2,
        tenant_id="",
        turn_id="turn-1",
        assistant_message_id="msg-a1",
        sequence=0,
        card_type="metric_series",
        block_id="blk-1",
        title="CPU Usage",
        spec=valid_spec,
        query_context={},
        fallback_text="ok",
    )

    src_records = [
        {"id": 101, "role": "user", "content": "请总结指标状态", "property": {"turn_id": "turn-1"}},
        {
            "id": 102,
            "role": "assistant",
            "content": "以下是总结",
            "status": "complete",
            "property": {
                "turn_id": "turn-1",
                "builtin_property": {"message_id": "msg-a1"},
                "extra": {GENERATIVE_UI_EXTRA_KEY: [pub_ref]},
            },
        },
    ]
    dst_records = [
        {"id": 201, "role": "user", "content": "请总结指标状态", "property": {"turn_id": "turn-1"}},
        {
            "id": 202,
            "role": "assistant",
            "content": "以下是总结",
            "status": "complete",
            "property": {
                "turn_id": "turn-1",
                "builtin_property": {"message_id": "msg-a1"},
                "extra": {GENERATIVE_UI_EXTRA_KEY: [pub_ref]},
            },
        },
    ]

    monkeypatch.setattr(
        resources.aidev_interface,
        "retrieve_owned_chat_session",
        lambda code, username, **kw: {"result": True, "data": {"session_code": code, "created_by": username}},
    )
    monkeypatch.setattr(
        resources.aidev_interface,
        "iter_chat_session_contents",
        lambda code, username: iter(src_records if code == src_session else dst_records),
    )
    updated_batches = []
    monkeypatch.setattr(
        resources.aidev_interface,
        "update_verified_session_contents",
        lambda code, updates, **kw: updated_batches.append((code, updates)) or [{"result": True}],
    )
    fork_api_mock = Mock(
        return_value={
            "result": True,
            "data": {"session_code": dst_session, "session_name": "分支会话"},
        }
    )
    monkeypatch.setattr(resources.aidev_interface.api_client.api, "fork_chat_session", fork_api_mock, raising=False)

    # Reject content_id that does not belong to source session
    bad_resp = _dispatch_url("POST", f"/chat/session/{src_session}/fork/", data={"content_id": 999})
    assert bad_resp.status_code == 404

    # Valid fork
    ok_resp = _dispatch_url("POST", f"/chat/session/{src_session}/fork/", data={"content_id": 102})
    assert ok_resp.status_code == 200
    payload = json.loads(ok_resp.render().content)
    assert payload["result"] is True
    assert payload["data"]["session_code"] == dst_session

    # Attachment was cloned to forked session and can be downloaded under dst_session
    cloned_dl_resp = _dispatch_url(
        "GET",
        f"/chat/session/{dst_session}/pv_files/content/?path={uploaded_path}",
    )
    assert cloned_dl_resp.status_code == 200
    assert b"Synthetic note" in cloned_dl_resp.content

    # Generative UI publication was cloned and rewritten on copied assistant record
    assert len(updated_batches) == 1
    assert updated_batches[0][0] == dst_session
    new_refs = updated_batches[0][1][0]["property"]["extra"][GENERATIVE_UI_EXTRA_KEY]
    cloned_pub_id = new_refs[0]["publication_id"]
    assert cloned_pub_id != pub_ref["publication_id"]
    assert (
        GenerativeUIPublicationStore.get_authorized(
            cloned_pub_id, session_code=dst_session, username="demo-user", bk_biz_id=2
        )
        is not None
    )
    # Alias fallback also resolves if frontend inspected before content update finished
    assert (
        GenerativeUIPublicationStore.get_authorized(
            pub_ref["publication_id"], session_code=dst_session, username="demo-user", bk_biz_id=2
        )
        is not None
    )


@pytest.fixture
def fork_history(monkeypatch):
    from ai_agent.services.agui_history import EVIDENCE_SCOPES_KEY
    from ai_whale.mcp import sessions
    from bkmonitor.utils.request import get_request

    monkeypatch.setattr(resources, "get_local_request", get_request)

    root, branch = "monitor-2-" + "a" * 32, "b" * 32
    source = [
        {"id": 1, "role": "user", "content": "question", "property": {"turn_id": "first"}},
        {
            "id": 2,
            "role": "assistant",
            "content": "answer",
            "status": "complete",
            "property": {"turn_id": "first", "extra": {EVIDENCE_SCOPES_KEY: []}},
        },
    ]
    notice = {
        "id": 5,
        "role": "info",
        "content": "其他会话中继续",
        "property": {"fork_info": {"source_session_code": root, "source_content_id": 1, "last_copied_content_id": 2}},
    }
    rows = {root: source, branch: [dict(source[0], id=3), dict(source[1], id=4), notice]}
    metadata = {code: {"session_code": code, "tenant_id": "default"} for code in rows}
    interface = resources.aidev_interface
    monkeypatch.setattr(sessions, "authorize_business_id", lambda actor, biz: None)

    def owned(code, *, username, **kwargs):
        if username != "demo-user" or code not in metadata:
            raise sessions.NotFound()
        return {"data": metadata[code]}

    monkeypatch.setattr(interface, "retrieve_owned_chat_session", owned)
    monkeypatch.setattr(interface, "iter_chat_session_contents", lambda code, username: iter(rows[code]))
    monkeypatch.setattr(
        interface.api_client.api,
        "fork_chat_session",
        Mock(return_value={"result": True, "data": metadata[branch]}),
        raising=False,
    )
    return root, branch, rows, metadata


@pytest.mark.parametrize("chained", [False, True])
def test_web_fork_history_and_followup(fork_history, chained):
    from ai_whale.mcp import sessions

    root, branch, rows, metadata = fork_history
    response = _dispatch_url("POST", f"/chat/session/{root}/fork/", data={"content_id": 1})
    assert json.loads(response.render().content)["data"]["session_code"] == branch
    if chained:
        parent, branch = branch, "c" * 32
        metadata[branch] = {"session_code": branch, "tenant_id": "default"}
        info = {"source_session_code": parent, "source_content_id": 3, "last_copied_content_id": 4}
        rows[branch] = [
            dict(rows[parent][0], id=6),
            dict(rows[parent][1], id=7),
            dict(rows[parent][2], id=8, property={"fork_info": info}),
        ]
    # The fork remains an owned, independent session even after the source is deleted.
    for code in list(metadata):
        if code != branch:
            del metadata[code]
    response = _dispatch_url("GET", f"/chat/session_content/content/?session_code={branch}")
    history = json.loads(response.render().content)["data"]
    assert [(row["role"], row["content"]) for row in history] == [
        ("user", "question"),
        ("assistant", "answer"),
        ("info", "其他会话中继续"),
    ]
    assert history[-1]["property"]["fork_info"] == rows[branch][-1]["property"]["fork_info"]
    rows[branch].append({"role": "user", "content": "more", "property": {"turn_id": "next"}})
    check, reader = sessions.web_history_access(branch, "demo-user", 2)
    context, _ = resources.agui_api.prepare_history(
        resources.aidev_interface,
        branch,
        "demo-user",
        bk_biz_id=2,
        run=Mock(),
        history_filter=check,
        alert_reader=reader,
    )
    assert [row["content"] for row in context.model_records] == ["question", "answer", "more"]


@pytest.mark.parametrize("case", ["missing", "invalid", "duplicate", "cycle", "role", "tenant", "evidence"])
def test_web_fork_rejects_unverified_history(fork_history, case):
    from ai_agent.services.agui_history import EVIDENCE_SCOPES_KEY
    from ai_whale.mcp import sessions

    _, branch, rows, metadata = fork_history
    notice = rows[branch][-1]
    if case == "missing":
        rows[branch].pop()
    elif case == "invalid":
        notice["property"]["fork_info"]["last_copied_content_id"] = 0
    elif case == "duplicate":
        rows[branch].append(notice)
    elif case == "cycle":
        notice["property"]["fork_info"]["source_session_code"] = branch
    elif case == "tenant":
        metadata[branch]["tenant_id"] = "other"
    elif case == "role":
        notice["role"] = "user"
    elif case == "evidence":
        rows[branch][1]["property"]["extra"][EVIDENCE_SCOPES_KEY] = [
            {"tool_name": "lookup_tool", "tool_args": {"bk_biz_id": 3}}
        ]
    response = _dispatch_url("GET", f"/chat/session_content/content/?session_code={branch}")
    answer = json.loads(response.render().content)["data"][1]
    assert (answer["role"], answer["content"]) == ("hidden", "")
    current = {"role": "user", "content": "more", "property": {"turn_id": "next"}}
    check, _ = sessions.web_history_access(branch, "demo-user", 2)
    if case == "tenant":
        with pytest.raises(sessions.PermissionDenied):
            check({"data": metadata[branch]}, [*rows[branch], current])
    else:
        history = check({"data": metadata[branch]}, [*rows[branch], current])
        assert "answer" not in str(history)


@pytest.mark.parametrize(
    "resource", [resources.CreateChatSessionContentResource, resources.UpdateChatSessionContentResource]
)
def test_web_cannot_write_fork_info(resource):
    data = {"id": "1", "session_code": "b" * 32, "role": "info", "property": {"fork_info": {}}}
    serializer = resource.RequestSerializer(data=data)
    assert not serializer.is_valid()
    assert "property" in serializer.errors


@pytest.mark.parametrize("flatten", [True, False])
@pytest.mark.parametrize("persist_content_updates", [True, False])
def test_web_fork_replays_cards_aligns_mid_turn_id_and_supports_multi_hop(
    monkeypatch, persist_content_updates, flatten
):
    from copy import deepcopy

    from ai_agent.services.agui_history import EVIDENCE_SCOPES_KEY
    from ai_agent.services.alert_diagnosis_cards import normalize_metric_series_data
    from ai_agent.services.generative_ui import build_card_spec
    from ai_whale.mcp import sessions
    from bkmonitor.utils.request import get_request

    monkeypatch.setattr(django_settings, "AI_WHALE_GENERATIVE_UI_ENABLED", True, raising=False)
    monkeypatch.setattr(django_settings, "AI_WHALE_GENERATIVE_UI_REQUIRE_DURABLE_STORE", False, raising=False)
    monkeypatch.setattr(resources, "get_local_request", get_request)
    monkeypatch.setattr(sessions, "authorize_business_id", lambda actor, biz: None)
    monkeypatch.setattr(sessions, "authorize_observability_tool", lambda *args, **kwargs: None)

    root = "monitor-2-" + "a" * 32
    branch1 = "d" * 32
    branch2 = "e" * 32

    metric_data, _ = normalize_metric_series_data(
        title="Synthetic Request Latency",
        unit="ms",
        dimensions=[{"key": "service", "value": "demo-service"}],
        series=[{"key": "p99_latency", "alias": "P99 延迟", "datapoints": [[18.5, 1730000000000]]}],
    )
    metric_spec = build_card_spec("metric_series", metric_data)
    src_pub = GenerativeUIPublicationStore.save(
        session_code=root,
        username="demo-user",
        bk_biz_id=2,
        tenant_id="default",
        turn_id="card-turn-1",
        assistant_message_id="msg-card-final",
        sequence=0,
        card_type="metric_series",
        block_id="blk-lat-1",
        title="Synthetic Request Latency",
        spec=metric_spec,
        query_context={"bk_biz_id": 2},
        fallback_text="ok",
    )

    call_payload = [
        {
            "id": "call-metric-1",
            "type": "function",
            "function": {
                "name": "execute_range_query",
                "arguments": json.dumps({"bk_biz_id": 2}),
            },
        }
    ]
    root_rows = [
        {"id": 101, "role": "user", "content": "查看延迟曲线", "property": {"turn_id": "card-turn-1"}},
        {
            "id": 102,
            "role": "assistant",
            "content": "",
            "status": "complete",
            "property": {
                "turn_id": "card-turn-1",
                "builtin_property": {"message_id": "call-metric-1:call", "tool_calls": call_payload},
            },
        },
        {
            "id": 103,
            "role": "tool",
            "content": '{"status":"ok"}',
            "status": "complete",
            "property": {
                "turn_id": "card-turn-1",
                "builtin_property": {"message_id": "call-metric-1", "tool_call_id": "call-metric-1"},
            },
        },
        {
            "id": 104,
            "role": "assistant",
            "content": "已按指标查询生成曲线卡片。",
            "status": "complete",
            "property": {
                "turn_id": "card-turn-1",
                "builtin_property": {
                    "message_id": "msg-card-final",
                    "tool_calls": [],
                    "error": False,
                    "duration": 0,
                    "additional_kwargs": {"duration": 0},
                    "type": "text",
                },
                "extra": {
                    GENERATIVE_UI_EXTRA_KEY: [src_pub],
                    EVIDENCE_SCOPES_KEY: [
                        {"tool_name": "execute_range_query", "tool_args": {"bk_biz_id": 2}},
                        {
                            "publication_id": src_pub["publication_id"],
                            "turn_id": "card-turn-1",
                            "assistant_message_id": "msg-card-final",
                        },
                    ],
                },
            },
        },
    ]

    rows: dict[str, list[dict]] = {root: root_rows}
    metadata: dict[str, dict] = {
        root: {"session_code": root, "tenant_id": "default"},
        branch1: {"session_code": branch1, "tenant_id": "default"},
        branch2: {"session_code": branch2, "tenant_id": "default"},
    }
    interface = resources.aidev_interface

    def owned(code, *, username, **kwargs):
        if username != "demo-user" or code not in metadata:
            raise sessions.NotFound()
        return {"data": metadata[code]}

    fork_targets = [branch1, branch2]
    received_fork_cids: list[int | str] = []
    next_id = 200

    def fake_fork_api(*, path_params, json, **kwargs):
        nonlocal next_id
        src_code = path_params["session_code"]
        req_cid = json["content_id"]
        received_fork_cids.append(req_cid)
        dst_code = fork_targets.pop(0)
        copied: list[dict] = []
        last_copied_id = 0
        for row in rows[src_code]:
            next_id += 1
            cloned_row = deepcopy(row)
            cloned_row["id"] = next_id
            copied.append(cloned_row)
            last_copied_id = next_id
            if str(row["id"]) == str(req_cid):
                break
        next_id += 1
        copied.append(
            {
                "id": next_id,
                "role": "info",
                "content": "其他会话中继续",
                "property": {
                    "fork_info": {
                        "source_session_code": src_code,
                        "source_content_id": int(copied[0]["id"]),
                        "last_copied_content_id": last_copied_id,
                    }
                },
            }
        )
        rows[dst_code] = copied
        return {"result": True, "data": metadata[dst_code]}

    def fake_update_verified(code, updates, **kwargs):
        if not persist_content_updates:
            return [{"result": False} for _ in updates]
        by_id = {row["id"]: row for row in rows[code]}
        for upd in updates:
            target = by_id[upd["id"]]
            target["content"] = upd.get("content", target.get("content", ""))
            if "property" in upd:
                target["property"] = deepcopy(upd["property"])
        return [{"result": True} for _ in updates]

    def read_history(code, *, username):
        # The platform flattens builtin_property on reads, but replaces the whole property on updates.
        for row in deepcopy(rows[code]):
            if flatten:
                row.update(row["property"].pop("builtin_property", None) or {})
            yield row

    monkeypatch.setattr(interface, "retrieve_owned_chat_session", owned)
    monkeypatch.setattr(interface, "iter_chat_session_contents", read_history)
    monkeypatch.setattr(interface.api_client.api, "fork_chat_session", fake_fork_api, raising=False)
    monkeypatch.setattr(interface, "update_verified_session_contents", fake_update_verified)

    # Fork using mid-turn group[0] tool_calls row id=102; backend must align to turn end id=104
    fork_resp = _dispatch_url("POST", f"/chat/session/{root}/fork/", data={"content_id": 102})
    assert fork_resp.status_code == 200
    assert json.loads(fork_resp.render().content)["data"]["session_code"] == branch1
    assert received_fork_cids == [104]

    # Replay history on 32-hex forked session: card fence MUST hydrate (never degrade to role="hidden")
    hist_resp = _dispatch_url("GET", f"/chat/session_content/content/?session_code={branch1}")
    assert hist_resp.status_code == 200
    hist_data = json.loads(hist_resp.render().content)["data"]
    assistant_texts = [row["content"] for row in hist_data if row["role"] == "assistant" and row["content"]]
    assert len(assistant_texts) == 1
    assert "```generative_ui" in assistant_texts[0]
    assert "Synthetic Request Latency" in assistant_texts[0]
    assert not any(row["role"] == "hidden" for row in hist_data)

    if persist_content_updates:
        # Append a follow-up turn in branch1 inheriting the card's evidence_scopes, then fork again into branch2
        branch1_card_row = next(r for r in rows[branch1] if r.get("content") == "已按指标查询生成曲线卡片。")
        assert branch1_card_row["property"]["builtin_property"] == root_rows[-1]["property"]["builtin_property"]
        branch1_pub_id = branch1_card_row["property"]["extra"][GENERATIVE_UI_EXTRA_KEY][0]["publication_id"]
        rows[branch1].extend(
            [
                {
                    "id": 501,
                    "role": "user",
                    "content": f"继续看峰值\n\n[卡片上下文](#whale-context={branch1_pub_id}.0)",
                    "property": {"turn_id": "followup-turn-2", "builtin_property": {"message_id": "question-2"}},
                },
                {
                    "id": 502,
                    "role": "assistant",
                    "content": "峰值出现在 18.5 ms。",
                    "status": "complete",
                    "property": {
                        "turn_id": "followup-turn-2",
                        "builtin_property": {"message_id": "msg-followup-2", "tool_calls": []},
                        "extra": {
                            EVIDENCE_SCOPES_KEY: [
                                {"tool_name": "execute_range_query", "tool_args": {"bk_biz_id": 2}},
                                {
                                    "publication_id": branch1_pub_id,
                                    "turn_id": "card-turn-1",
                                    "assistant_message_id": "msg-card-final",
                                },
                            ]
                        },
                    },
                },
            ]
        )
        fork2_resp = _dispatch_url("POST", f"/chat/session/{branch1}/fork/", data={"content_id": 502})
        assert fork2_resp.status_code == 200
        assert json.loads(fork2_resp.render().content)["data"]["session_code"] == branch2

        # branch2 now contains 2 distinct fork_info notices + inherited card scope + rewritten #whale-context
        hist2_resp = _dispatch_url("GET", f"/chat/session_content/content/?session_code={branch2}")
        assert hist2_resp.status_code == 200
        hist2_data = json.loads(hist2_resp.render().content)["data"]
        assert not any(row["role"] == "hidden" for row in hist2_data)
        hydrated_answers = [row["content"] for row in hist2_data if row["role"] == "assistant" and row["content"]]
        assert len(hydrated_answers) == 2
        assert "```generative_ui" in hydrated_answers[0]
        assert "峰值出现在 18.5 ms。" in hydrated_answers[1]
        rewritten_user = next(r for r in rows[branch2] if r["role"] == "user" and "#whale-context=" in r["content"])
        assert branch1_pub_id not in rewritten_user["content"]
        assert rewritten_user["property"]["builtin_property"] == {"message_id": "question-2"}


def _save_fork_card(code, turn, message_id, sequence):
    from ai_agent.services.generative_ui import build_card_spec

    return GenerativeUIPublicationStore.save(
        session_code=code,
        username="demo-user",
        bk_biz_id=2,
        tenant_id="default",
        turn_id=turn,
        assistant_message_id=message_id,
        sequence=sequence,
        card_type="common.text",
        spec=build_card_spec("common.text", {"content": f"panel-{turn}-{sequence}"}),
    )


@pytest.mark.parametrize(
    "case", ["valid", "wrong_id", "wrong_scope", "no_scope", "revoked", "after_notice", "normal", "partial"]
)
def test_fork_missing_message_id_requires_verified_copied_card(fork_history, monkeypatch, case):
    from ai_agent.services.agui_history import EVIDENCE_SCOPES_KEY
    from ai_whale.mcp import sessions

    root, branch, rows, metadata = fork_history
    code = root if case == "normal" else branch
    monkeypatch.setattr(django_settings, "AI_WHALE_GENERATIVE_UI_ENABLED", True, raising=False)

    def authorize(*args, **kwargs):
        if case == "revoked":
            raise sessions.PermissionDenied()

    monkeypatch.setattr(sessions, "authorize_observability_tool", authorize)
    ref = _save_fork_card(code, "first", "answer-1", 0)
    answer = rows[code][1]
    scope = {
        "turn_id": "first",
        "assistant_message_id": "other" if case == "wrong_scope" else "answer-1",
        "publication_id": ref["publication_id"],
    }
    answer["property"] = {
        "turn_id": "first",
        "builtin_property": None,
        "extra": {
            GENERATIVE_UI_EXTRA_KEY: [ref],
            EVIDENCE_SCOPES_KEY: json.dumps(
                [{"tool_name": "execute_range_query", "tool_args": {}}] + ([] if case == "no_scope" else [scope])
            ),
        },
    }
    if case == "wrong_id":
        answer["message_id"] = "unrelated"
    if case == "partial":
        other = _save_fork_card(code, "first", "answer-1", 1)
        answer["property"]["extra"][GENERATIVE_UI_EXTRA_KEY].append(other)
    if case == "after_notice":
        rows[code].insert(0, rows[code].pop())

    response = _dispatch_url("GET", f"/chat/session_content/content/?session_code={code}")
    history = json.loads(response.render().content)["data"]
    result = next(row for row in history if row["id"] == answer["id"])
    assert ("```generative_ui" in result["content"]) == (case == "valid")
    assert result["role"] == ("assistant" if case == "valid" else "hidden")

    check, _ = sessions.web_history_access(code, "demo-user", 2)
    question = {"role": "user", "content": "next", "property": {"turn_id": "second"}}
    context = check({"data": metadata[code]}, [*rows[code], question])
    assert any(row["role"] == "assistant" for row in context.records) == (case == "valid")


def test_legacy_fork_recovers_each_turn_without_reusing_inherited_message_ids(fork_history, monkeypatch):
    from ai_agent.services.agui_history import EVIDENCE_SCOPES_KEY

    _, branch, rows, _ = fork_history
    monkeypatch.setattr(django_settings, "AI_WHALE_GENERATIVE_UI_ENABLED", True, raising=False)
    notice = rows[branch][-1]
    copied, scopes = [], []
    for index in range(2):
        turn = f"turn-{index}"
        message_id = f"answer-{index}"
        refs = []
        for seq in range(4):
            ref = _save_fork_card(branch, turn, message_id, seq)
            refs.append(ref)
            scopes.append(
                {"turn_id": turn, "assistant_message_id": message_id, "publication_id": ref["publication_id"]}
            )
        copied.append({"id": 2 * index + 1, "role": "user", "content": "show panels", "property": {"turn_id": turn}})
        extra = {GENERATIVE_UI_EXTRA_KEY: refs, EVIDENCE_SCOPES_KEY: list(scopes)}
        copied.append(
            {
                "id": 2 * index + 2,
                "role": "assistant",
                "content": "panels",
                "property": {"turn_id": turn, "builtin_property": None, "extra": extra},
            }
        )
    rows[branch] = [*copied, notice]
    response = _dispatch_url("GET", f"/chat/session_content/content/?session_code={branch}")
    history = json.loads(response.render().content)["data"]
    answers = [row["content"] for row in history if row["role"] == "assistant"]
    assert [text.count("```generative_ui") for text in answers] == [4, 4]
    assert "panel-turn-0-0" in answers[0] and "panel-turn-0-0" not in answers[1]
    assert "panel-turn-1-0" in answers[1]
    assert all("message_id" not in row for row in copied)


@pytest.mark.parametrize("linked_panel", [False, True])
def test_web_fork_replays_linked_alert_diagnosis_multi_panel_cards(monkeypatch, linked_panel):
    """Exact reproduction of forking a multi-panel linked-incident AI diagnosis turn (with text_only & JSON extras)."""
    from copy import deepcopy

    from ai_agent.services import generative_ui as genui_mod
    from ai_agent.services.agui_history import EVIDENCE_SCOPES_KEY
    from ai_agent.services.alert_diagnosis_cards import project_alert_analysis_result
    from ai_agent.services.generative_ui import build_card_spec
    from ai_whale.mcp import sessions
    from bkmonitor.utils.request import get_request

    monkeypatch.setattr(django_settings, "AI_WHALE_GENERATIVE_UI_ENABLED", True, raising=False)
    monkeypatch.setattr(django_settings, "AI_WHALE_GENERATIVE_UI_REQUIRE_DURABLE_STORE", False, raising=False)
    monkeypatch.setattr(resources, "get_local_request", get_request)
    monkeypatch.setattr(sessions, "authorize_business_id", lambda actor, biz: None)
    monkeypatch.setattr(sessions, "authorize_incident_view", lambda actor, biz: None)
    monkeypatch.setattr(sessions, "authorize_observability_tool", lambda *args, **kwargs: None)
    monkeypatch.setattr(genui_mod, "_can_replay_diagnosis", lambda username, biz_id, tenant_id, incident: True)

    class _FakeAlertDoc:
        id = "100001"
        bk_tenant_id = "default"
        event = SimpleNamespace(bk_biz_id=2)

    import bkmonitor.documents as doc_mod

    monkeypatch.setattr(doc_mod.AlertDocument, "mget", staticmethod(lambda ids, fields=None: [_FakeAlertDoc()]))

    root = "monitor-2-" + "1" * 32
    branch = "2" * 32

    projected = project_alert_analysis_result(
        {
            "status": "succeeded",
            "is_mock": False,
            "analysis": {
                "alert_summary": {
                    "alert_cause_reason": "最终结论：示例查询参数 **9** 位时间戳非法",
                    "alert_impact_severity": "影响 **2** 个服务实例",
                },
                "handling_suggestions": ["核对查询时间参数位数"],
                "alerts_summary": "异常维度汇总 **1** 组",
                "tool_call_results": {
                    "alerts_analysis": {"dimension_drill": [{"dimensions": {"service": "demo_web"}}]},
                },
            },
        },
        components=["report"],
        alert_id="100001",
    )
    conc_card, dim_card = projected["cards"]
    conc_data = {**conc_card["data"], "variant": "linked"}
    conclusion_spec = build_card_spec("alert_conclusion", conc_data)
    dim_spec = build_card_spec("alert_dimension", dim_card["data"])

    # 回放已授权的原始发布物，不依赖上游当前是否可用。
    lookup = Mock(side_effect=TimeoutError)
    monkeypatch.setattr("ai_agent.services.alert_diagnosis_cards._fetch_standalone_alert_analysis", lookup)
    panel_context = {"bk_biz_id": 2, "requires_alert_view": True}
    if linked_panel:
        panel_context.update(requires_incident_view=True, trusted_trace_source="alert_diagnosis")
    c_ref = GenerativeUIPublicationStore.save(
        session_code=root,
        username="demo-user",
        bk_biz_id=2,
        tenant_id="default",
        turn_id="diag-turn-9",
        assistant_message_id="msg-diag-9-final",
        sequence=0,
        card_type="alert_conclusion",
        block_id="blk-conc-9",
        title="故障结论",
        spec=conclusion_spec,
        query_context={"bk_biz_id": 2, "requires_alert_view": True, "requires_incident_view": True},
        source_alert_id="100001",
    )
    t_ref = GenerativeUIPublicationStore.save(
        session_code=root,
        username="demo-user",
        bk_biz_id=2,
        tenant_id="default",
        turn_id="diag-turn-9",
        assistant_message_id="msg-diag-9-final",
        sequence=1,
        card_type="alert_dimension",
        block_id="blk-dim-9",
        title="告警异常维度分析",
        spec=dim_spec,
        query_context=panel_context,
        source_alert_id="100001",
    )

    diag_call = [
        {
            "id": "call-diag-9",
            "type": "function",
            "function": {
                "name": "publish_alert_diagnosis",
                "arguments": json.dumps({"alert_id": "100001", "components": ["report"]}),
            },
        }
    ]
    # Include both an intermediate text_only segment and JSON-stringified extra lists
    root_rows = [
        {
            "id": 901,
            "role": "user",
            "content": "帮我分析告警ID为100001的告警事件",
            "property": {"turn_id": "diag-turn-9"},
        },
        {
            "id": 902,
            "role": "assistant",
            "content": "正在拉取关联分析...",
            "status": "complete",
            "property": {
                "turn_id": "diag-turn-9",
                "builtin_property": {"message_id": "msg-diag-9-pre", "tool_calls": []},
                "extra": {GENERATIVE_UI_EXTRA_KEY: json.dumps([{**c_ref, "text_only": True}])},
            },
        },
        {
            "id": 903,
            "role": "assistant",
            "content": "",
            "status": "complete",
            "property": {
                "turn_id": "diag-turn-9",
                "builtin_property": {"message_id": "call-diag-9:call", "tool_calls": diag_call},
            },
        },
        {
            "id": 904,
            "role": "tool",
            "content": '{"status":"ok"}',
            "status": "complete",
            "property": {
                "turn_id": "diag-turn-9",
                "builtin_property": {"message_id": "call-diag-9", "tool_call_id": "call-diag-9"},
            },
        },
        {
            "id": 905,
            "role": "assistant",
            "content": "已复用关联故障 #90001 的分析结果。",
            "status": "complete",
            "property": {
                "turn_id": "diag-turn-9",
                "builtin_property": {"message_id": "msg-diag-9-final", "tool_calls": []},
                "extra": {
                    GENERATIVE_UI_EXTRA_KEY: json.dumps([c_ref, t_ref]),
                    EVIDENCE_SCOPES_KEY: json.dumps(
                        [
                            {"tool_name": "get_alert_info", "tool_args": {"id": "100001"}},
                            {
                                "publication_id": c_ref["publication_id"],
                                "turn_id": "diag-turn-9",
                                "assistant_message_id": "msg-diag-9-final",
                            },
                            {
                                "publication_id": t_ref["publication_id"],
                                "turn_id": "diag-turn-9",
                                "assistant_message_id": "msg-diag-9-final",
                            },
                        ]
                    ),
                },
            },
        },
    ]

    rows = {root: root_rows}
    metadata = {
        root: {"session_code": root, "tenant_id": "default"},
        branch: {"session_code": branch, "tenant_id": "default"},
    }
    interface = resources.aidev_interface

    def owned(code, *, username, **kwargs):
        if username != "demo-user" or code not in metadata:
            raise sessions.NotFound()
        return {"data": metadata[code]}

    def fake_fork_api(*, path_params, json, **kwargs):
        req_cid = json["content_id"]
        copied = []
        for idx, row in enumerate(rows[path_params["session_code"]], start=1001):
            cloned_row = deepcopy(row)
            cloned_row["id"] = idx
            copied.append(cloned_row)
            if str(row["id"]) == str(req_cid):
                break
        copied.append(
            {
                "id": 1099,
                "role": "info",
                "content": "其他会话中继续",
                "property": {
                    "fork_info": {
                        "source_session_code": root,
                        "source_content_id": 1001,
                        "last_copied_content_id": copied[-1]["id"],
                    }
                },
            }
        )
        rows[branch] = copied
        return {"result": True, "data": metadata[branch]}

    def fake_update_verified(code, updates, **kwargs):
        by_id = {row["id"]: row for row in rows[code]}
        for upd in updates:
            by_id[upd["id"]]["property"] = deepcopy(upd["property"])
        return [{"result": True} for _ in updates]

    monkeypatch.setattr(interface, "retrieve_owned_chat_session", owned)
    monkeypatch.setattr(interface, "iter_chat_session_contents", lambda code, username: iter(deepcopy(rows[code])))
    monkeypatch.setattr(interface.api_client.api, "fork_chat_session", fake_fork_api, raising=False)
    monkeypatch.setattr(interface, "update_verified_session_contents", fake_update_verified)

    # Fork from intermediate row 902 -> aligns to final row 905 and deduplicates shared publication clone
    fork_resp = _dispatch_url("POST", f"/chat/session/{root}/fork/", data={"content_id": 902})
    assert fork_resp.status_code == 200

    hist_resp = _dispatch_url("GET", f"/chat/session_content/content/?session_code={branch}")
    assert hist_resp.status_code == 200
    hist_data = json.loads(hist_resp.render().content)["data"]
    assert not any(row["role"] == "hidden" for row in hist_data)
    final_row = next(r for r in hist_data if r["role"] == "assistant" and "已复用关联故障 #90001" in r["content"])
    assert final_row["content"].count("```generative_ui") == 2
    assert "示例查询参数 **9** 位时间戳非法" in final_row["content"]
    assert "demo_web" in final_row["content"]
    # Intermediate text_only segment stays visible prose without duplicating cards
    pre_row = next(r for r in hist_data if r["role"] == "assistant" and "正在拉取关联分析" in r["content"])
    assert "```generative_ui" not in pre_row["content"]
    lookup.assert_not_called()


# -------------------- 2. PvFiles Upload, Download & Multimodal Hydration -------------------- #


def test_pv_files_upload_download_delete_and_multimodal_hydration(monkeypatch):
    session_code = "monitor-2-" + "c" * 32
    monkeypatch.setattr(
        resources.aidev_interface,
        "retrieve_owned_chat_session",
        lambda code, username, **kw: {"result": True, "data": {"session_code": code, "created_by": username}},
    )

    png_file = SimpleUploadedFile("chart.png", _make_png_bytes(), content_type="image/png")
    md_file = SimpleUploadedFile("runbook.md", b"CPU spike checklist", content_type="text/markdown")

    upload_resp = _dispatch_url(
        "POST",
        f"/chat/session/{session_code}/pv_files/upload/",
        data={"files": [png_file, md_file]},
        format_name="multipart",
    )
    assert upload_resp.status_code == 200
    upload_body = json.loads(upload_resp.render().content)
    assert upload_body["result"] is True
    assert upload_body["data"]["count"] == 2
    assert upload_body["data"]["succeeded"] == 2
    img_item, doc_item = upload_body["data"]["results"]

    # Resolve download URL metadata
    dl_info_resp = _dispatch_url(
        "GET",
        f"/chat/session/{session_code}/pv_files/download_url/?path={img_item['path']}&expires_in=300",
    )
    assert dl_info_resp.status_code == 200
    dl_info = json.loads(dl_info_resp.render().content)["data"]
    assert "pv_files/content/" in dl_info["download_url"]
    assert dl_info["size"] == img_item["size"]

    # Authenticated binary content fetch sets nosniff + inline for safe image, attachment for markdown
    img_content_resp = _dispatch_url(
        "GET",
        f"/chat/session/{session_code}/pv_files/content/?path={img_item['path']}",
    )
    assert img_content_resp.status_code == 200
    assert img_content_resp["X-Content-Type-Options"] == "nosniff"
    assert img_content_resp["Content-Disposition"].startswith("inline;")

    doc_content_resp = _dispatch_url(
        "GET",
        f"/chat/session/{session_code}/pv_files/content/?path={doc_item['path']}",
    )
    assert doc_content_resp.status_code == 200
    assert doc_content_resp["Content-Disposition"].startswith("attachment;")

    # Legacy binary upload endpoint + delete endpoint
    legacy_resp = _dispatch_url(
        "POST",
        f"/chat/session/{session_code}/upload/legacy_note.txt/",
        data={"file": SimpleUploadedFile("legacy_note.txt", b"legacy payload", content_type="text/plain")},
        format_name="multipart",
    )
    assert legacy_resp.status_code == 200
    legacy_data = json.loads(legacy_resp.render().content)["data"]
    assert legacy_data["session_code"] == session_code

    del_resp = _dispatch_url(
        "DELETE",
        f"/chat/session/{session_code}/pv_files/?path={legacy_data['path']}",
    )
    assert del_resp.status_code == 200
    assert json.loads(del_resp.render().content)["data"]["deleted"] is True

    # History reload refreshes binary block URLs
    records = [
        {
            "id": 301,
            "role": "user",
            "content": [
                {"type": "text", "text": "请结合截图和文档排查"},
                {"type": "binary", "output_id": img_item["path"]},
            ],
            "property": {
                "turn_id": "turn-mm",
                "docSchema": [
                    [{"type": "tag", "data": {"type": "file", "label": "runbook.md", "value": doc_item["path"]}}]
                ],
            },
        }
    ]
    monkeypatch.setattr(
        resources.aidev_interface,
        "iter_chat_session_contents",
        lambda code, username: iter(records),
    )
    hist_resp = _dispatch_url("GET", f"/chat/session_content/content/?session_code={session_code}")
    assert hist_resp.status_code == 200
    hist_rows = json.loads(hist_resp.render().content)["data"]
    assert "pv_files/content/" in hist_rows[0]["content"][1]["url"]
    assert hist_rows[0]["content"][1]["mime_type"] == "image/png"

    # Executor hydrates multimodal blocks and enforces vision model capability
    cfg_mgr = SimpleNamespace(
        get_config=lambda *args, **kw: SimpleNamespace(
            llm_model_name="vision-model",
            role_prompt="You are a synthetic assistant.",
            agent_name="Synthetic",
        )
    )
    fake_iface = SimpleNamespace(app_code="demo-app", app_secret="demo-secret", api_client=SimpleNamespace())

    from hermes_core.whale import AttachmentValidationError, extract_turn_resource_selection

    selection = extract_turn_resource_selection(records)
    non_vision_executor = HermesChatExecutor(
        fake_iface,
        session_code,
        "synthetic-agent",
        "demo-user",
        records,
        cfg_mgr,
        bk_biz_id=2,
        available_llms=[{"llm_code": "vision-model", "property": {"support_vision": False}}],
        resource_selection=selection,
    )
    with pytest.raises(AttachmentValidationError, match="不支持图片输入"):
        non_vision_executor.prepare()

    vision_executor = HermesChatExecutor(
        fake_iface,
        session_code,
        "synthetic-agent",
        "demo-user",
        records,
        cfg_mgr,
        bk_biz_id=2,
        available_llms=[{"llm_code": "vision-model", "property": {"support_vision": True}}],
        resource_selection=selection,
    )
    agent, _, _, hydrated_message = vision_executor.prepare()
    try:
        assert vision_executor._has_attachments is True
        assert isinstance(hydrated_message, list)
        assert hydrated_message[0]["type"] == "text"
        assert "<untrusted_attachment" in hydrated_message[0]["text"]
        assert "CPU spike checklist" in hydrated_message[0]["text"]
        assert hydrated_message[1]["type"] == "image_url"
        assert hydrated_message[1]["image_url"]["url"].startswith("data:image/")
    finally:
        agent.close()


# -------------------- 3. /技能工具 & @ 知识库 (property.docSchema) -------------------- #


def test_doc_schema_narrows_tools_locks_knowledgebase_and_rejects_unauthorized():
    from hermes_core import HermesTool
    from hermes_core.whale import WhaleResourcePermissionError

    kb_queries = []
    raw_agent_cfg = {
        "result": True,
        "data": {
            "agent_code": "synthetic-agent",
            "related_tools": ["platform_ping", "platform_unused"],
            "knowledgebase_settings": {"knowledgebases": [10, 20]},
            "related_skills": [
                {
                    "id": 7,
                    "skill_code": "cpu_playbook",
                    "skill_name": "CPU Playbook",
                    "skill_markdown": "Step 1: inspect saturation.",
                }
            ],
            "mcp_server_config": {"mcpServers": {}},
        },
    }

    def construct_tool(code: str):
        return SimpleNamespace(
            name=code,
            description=f"Tool {code}",
            args_schema={"type": "object", "properties": {"target": {"type": "string"}}},
            func=lambda target="default": {"tool": code, "target": target},
        )

    fake_interface = SimpleNamespace(
        api_client=SimpleNamespace(
            api=SimpleNamespace(retrieve_agent_config=Mock(return_value=raw_agent_cfg)),
            construct_tool=construct_tool,
            knowledge_query=lambda params: kb_queries.append(params) or {"chunks": ["doc-hit"]},
        )
    )

    host_tools = [
        HermesTool(
            name="lookup_component",
            description="ui",
            parameters={"type": "object", "properties": {}},
            handler=lambda: {},
        ),
        HermesTool(
            name="publish_component",
            description="ui",
            parameters={"type": "object", "properties": {}},
            handler=lambda: {},
        ),
        HermesTool(
            name="host_extra_query",
            description="host",
            parameters={"type": "object", "properties": {}},
            handler=lambda: {},
        ),
    ]

    records = [
        {
            "role": "user",
            "content": "按手册排查高负载",
            "property": {
                "docSchema": [
                    [
                        {"type": "tag", "data": {"type": "tool", "label": "Ping", "value": "platform_ping"}},
                        {"type": "tag", "data": {"type": "knowledgebase", "label": "OpsKB", "value": "10"}},
                        {"type": "tag", "data": {"type": "skill", "label": "Playbook", "value": "cpu_playbook"}},
                    ]
                ]
            },
        }
    ]

    selection, narrowed_tools, guidance = prepare_monitor_doc_schema_runtime(
        fake_interface,
        agent_code="synthetic-agent",
        username="demo-user",
        session_records=records,
        host_tools=host_tools,
        pinned_tool_names=("lookup_component", "publish_component"),
    )
    tool_names = [tool.name for tool in narrowed_tools]
    assert selection.tool_codes == ("platform_ping",)
    # Unselected host_extra_query & platform_unused are excluded; pinned UI tools remain
    assert "lookup_component" in tool_names
    assert "publish_component" in tool_names
    assert "platform_ping" in tool_names
    assert "host_extra_query" not in tool_names
    assert "platform_unused" not in tool_names
    assert "aidev_knowledge_query" in tool_names
    assert "Step 1: inspect saturation." in guidance

    kb_tool = next(tool for tool in narrowed_tools if tool.name == "aidev_knowledge_query")
    kb_tool.handler(query="saturation")
    assert kb_queries == [{"knowledgebase_ids": [10], "knowledge_ids": [], "query": "saturation", "type": "knowledge"}]

    # Unauthorized knowledgebase ID must be rejected
    forged_records = [
        {
            "role": "user",
            "content": "越权查询",
            "property": {
                "docSchema": [[{"type": "tag", "data": {"type": "knowledgebase", "label": "Other", "value": "999"}}]]
            },
        }
    ]
    with pytest.raises(WhaleResourcePermissionError):
        prepare_monitor_doc_schema_runtime(
            fake_interface,
            agent_code="synthetic-agent",
            username="demo-user",
            session_records=forged_records,
            host_tools=host_tools,
        )


# -------------------- 4. LLMs Listing, Model Switch & Tri-State reasoning_effort -------------------- #


def test_llms_endpoint_and_tristate_reasoning_effort(monkeypatch):
    monkeypatch.setattr(django_settings, "AI_AGENT_HERMES_LLM_REASONING_EFFORT", "medium", raising=False)
    llms_mock = Mock(
        return_value={
            "result": True,
            "data": [
                {
                    "id": 1,
                    "llm_code": "model-reasoning",
                    "llm_name": "Reasoning Model",
                    "llm_type": "chat.completion",
                    "max_token_size": 128000,
                    "property": {"support_vision": True, "support_tools": True, "reasoning": {"enabled": True}},
                },
                {
                    "id": 2,
                    "llm_code": "model-fast",
                    "llm_name": "Fast Non-Reasoning Model",
                    "llm_type": "chat.completion",
                    "max_token_size": 64000,
                    "property": {"support_vision": False, "support_tools": True},
                },
            ],
        }
    )
    monkeypatch.setattr(resources.aidev_interface.api_client.api, "list_agents_v1_llms", llms_mock, raising=False)

    # GET /chat/llms/?supports=vision
    resp = _dispatch_url("GET", "/chat/llms/?supports=vision")
    assert resp.status_code == 200
    items = json.loads(resp.render().content)["data"]
    assert [item["llm_code"] for item in items] == ["model-reasoning"]

    # PUT /chat/session/{code}/ validates reasoning_effort & model access
    session_code = "monitor-2-" + "d" * 32
    monkeypatch.setattr(
        resources.aidev_interface,
        "update_chat_session",
        lambda session_code, params, username: {"result": True, "data": {**params, "session_code": session_code}},
    )
    from core.drf_resource.exceptions import CustomException

    with pytest.raises(CustomException, match="不支持的思考深度档位"):
        _dispatch_url("PUT", f"/chat/session/{session_code}/", data={"reasoning_effort": "invalid-tier"})

    unauth_model = _dispatch_url("PUT", f"/chat/session/{session_code}/", data={"model": "unauthorized-model"})
    assert unauth_model.status_code == 400
    assert "不在当前空间可用模型列表内" in json.dumps(
        json.loads(unauth_model.render().content)["message"], ensure_ascii=False
    )

    ok_update = _dispatch_url(
        "PUT", f"/chat/session/{session_code}/", data={"model": "model-reasoning", "reasoning_effort": "high"}
    )
    assert ok_update.status_code == 200
    assert json.loads(ok_update.render().content)["data"]["reasoning_effort"] == "high"

    # Fallback check when upstream AIDEV rejects direct-LLM reasoning_effort on PUT /chat/session/{code}/
    monkeypatch.setattr(
        resources.aidev_interface,
        "retrieve_owned_chat_session",
        lambda session_code, username, **kw: {
            "result": True,
            "data": {"session_code": session_code, "created_by": username, "model": "model-reasoning"},
        },
    )

    def _reject_effort_update(session_code, params, username):
        if params.get("reasoning_effort") not in (None, "", "none"):
            raise RuntimeError("400 Client Error: Bad Request for url: http://aidev.example.invalid/chat/session/")
        return {"result": True, "data": {**params, "session_code": session_code}}

    monkeypatch.setattr(resources.aidev_interface, "update_chat_session", _reject_effort_update)
    fallback_put = _dispatch_url("PUT", f"/chat/session/{session_code}/", data={"reasoning_effort": "low"})
    assert fallback_put.status_code == 200
    assert json.loads(fallback_put.render().content)["data"]["reasoning_effort"] == "low"

    overlaid_get = _dispatch_url("GET", f"/chat/session/{session_code}/")
    assert overlaid_get.status_code == 200
    assert json.loads(overlaid_get.render().content)["data"]["reasoning_effort"] == "low"

    # Tri-state check in CreateChatCompletionResource.RequestSerializer + build_model_config
    slz_omitted = resources.CreateChatCompletionResource.RequestSerializer(
        data={"session_code": session_code, "execute_kwargs": {"stream": True}}
    )
    assert slz_omitted.is_valid(), slz_omitted.errors
    assert "reasoning_effort" not in slz_omitted.validated_data

    slz_null = resources.CreateChatCompletionResource.RequestSerializer(
        data={"session_code": session_code, "execute_kwargs": {"stream": True}, "reasoning_effort": None}
    )
    assert slz_null.is_valid(), slz_null.errors
    assert "reasoning_effort" in slz_null.validated_data
    assert slz_null.validated_data["reasoning_effort"] is None

    # Explicit None MUST NOT inject host AI_AGENT_HERMES_LLM_REASONING_EFFORT
    cfg_null = build_model_config("sdk-s1", "model-fast", "app", "sec", 0.3, reasoning_effort=None)
    assert "reasoning_effort" not in cfg_null.request_overrides

    cfg_high = build_model_config("sdk-s1", "model-reasoning", "app", "sec", 0.3, reasoning_effort="high")
    assert cfg_high.request_overrides["reasoning_effort"] == "high"
    assert cfg_high.request_overrides["extra_headers"]["X-Model-Name"] == "model-reasoning"


# -------------------- 5. Mid-Generation Steering (chat_steer/ & AG-UI on_user_message) -------------------- #


def test_chat_steer_409_when_ended_and_202_live_stream_continuation(monkeypatch, tmp_path):
    monkeypatch.setattr(django_settings, "AI_AGENT_HERMES_HOME", str(tmp_path / "hermes-home"), raising=False)
    session_code = "monitor-2-" + "e" * 32

    monkeypatch.setattr(
        resources.aidev_interface,
        "retrieve_owned_chat_session",
        lambda code, username, **kw: {
            "result": True,
            "data": {"session_code": code, "created_by": username, "is_temporary": False},
        },
    )
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "list_agents_v1_llms",
        Mock(
            return_value={
                "result": True,
                "data": [
                    {"id": 1, "llm_code": "model-a", "llm_name": "Model A", "property": {"support_tools": True}},
                    {"id": 2, "llm_code": "model-b", "llm_name": "Model B", "property": {"support_tools": True}},
                ],
            }
        ),
        raising=False,
    )

    # 1. When no run is active, POST /chat/chat_steer/ returns HTTP 409 with top-level code == STEER_RUN_ENDED
    ended_resp = _dispatch_url(
        "POST",
        "/chat/chat_steer/",
        data={"session_code": session_code, "message_id": "steer-0", "input": "补充条件"},
    )
    assert ended_resp.status_code == 409
    ended_json = json.loads(ended_resp.content)
    assert ended_json["result"] is False
    assert ended_json["code"] == "STEER_RUN_ENDED"

    # 2. Spin up a local loopback OpenAI-compatible server to drive a real HermesAgent AG-UI stream
    llm_requests: list[dict] = []
    tool_started_gate = threading.Event()
    allow_tool_finish = threading.Event()

    class _LoopbackLLMHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = json.dumps(
                {
                    "object": "list",
                    "data": [
                        {"id": "model-a", "object": "model"},
                        {"id": "model-b", "object": "model"},
                    ],
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            payload = json.loads(raw)
            if "messages" not in payload:
                self.send_error(404)
                return
            req_record = {
                "model": payload.get("model"),
                "x_model": self.headers.get("X-Model-Name"),
                "messages": payload.get("messages", []),
                "reasoning_effort": payload.get("reasoning_effort"),
            }
            llm_requests.append(req_record)
            call_no = len(llm_requests)
            if call_no == 1:
                assistant_msg = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call-slow-1",
                            "type": "function",
                            "function": {"name": "slow_probe", "arguments": "{}"},
                        }
                    ],
                }
                finish = "tool_calls"
            else:
                assistant_msg = {
                    "role": "assistant",
                    "content": "已按补充指令切换至新窗口完成分析。",
                }
                finish = "stop"

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            delta = {k: v for k, v in assistant_msg.items() if v is not None}
            for tc in delta.get("tool_calls", []):
                tc["index"] = 0
            chunk1 = {
                "id": f"resp-{call_no}",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": payload.get("model", "model-a"),
                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
            }
            chunk2 = {
                "id": f"resp-{call_no}",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": payload.get("model", "model-a"),
                "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            }
            self.wfile.write(f"data: {json.dumps(chunk1)}\n\n".encode())
            self.wfile.write(f"data: {json.dumps(chunk2)}\n\ndata: [DONE]\n\n".encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), _LoopbackLLMHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    monkeypatch.setattr(
        django_settings,
        "AIDEV_AGENT_LLM_GW_ENDPOINT",
        f"http://127.0.0.1:{server.server_port}/v1",
        raising=False,
    )

    persisted_contents: list[dict] = []
    initial_user = {
        "id": 501,
        "role": "user",
        "content": "排查当前延迟升高",
        "property": {"turn_id": "turn-steer-1", "builtin_property": {"message_id": "u-501"}},
    }
    persisted_contents.append(initial_user)

    def _create_content(*, json=None, params=None, **kw):
        body = dict(json or params or {})
        new_row = {"id": 500 + len(persisted_contents) + 1, **body}
        persisted_contents.append(new_row)
        return {"result": True, "data": new_row}

    monkeypatch.setattr(resources.aidev_interface.api_client.api, "create_chat_session_content", _create_content)
    monkeypatch.setattr(
        resources.aidev_interface,
        "iter_chat_session_contents",
        lambda code, username: iter(list(persisted_contents)),
    )

    from hermes_core import HermesTool

    def _slow_probe():
        tool_started_gate.set()
        allow_tool_finish.wait(timeout=5.0)
        return {"latency_ms": 180}

    slow_tool = HermesTool(
        name="slow_probe",
        description="Synthetic slow probe",
        parameters={"type": "object", "properties": {}},
        handler=_slow_probe,
    )

    cfg_mgr = SimpleNamespace(
        get_config=lambda *args, **kw: SimpleNamespace(
            llm_model_name="model-a",
            role_prompt="You are a synthetic assistant.",
            agent_name="Synthetic",
        )
    )
    run = ChatRun(session_code, "demo-user")
    from ai_agent.services.agui import stream_events
    from ai_agent.services.agui_history import AguiSessionHistory

    history = AguiSessionHistory(
        resources.aidev_interface.api_client.api,
        session_code,
        username="demo-user",
        turn_id="turn-steer-1",
    )
    s_key = steer_scope_key(username="demo-user", session_code=session_code)
    get_steer_mailbox().open_run(s_key, run.run_id)
    executor = HermesChatExecutor(
        resources.aidev_interface,
        session_code,
        "synthetic-agent",
        "demo-user",
        [initial_user],
        cfg_mgr,
        extra_tools=[slow_tool],
        steer_scope_key=s_key,
        steer_run_id=run.run_id,
    )
    executor.agui_history = history
    agui_stream = stream_events(session_code, executor.execute_stream(), history, run, lambda err: None)

    collected_frames: list[dict] = []

    def _consume():
        for raw_chunk in agui_stream:
            text = raw_chunk.decode("utf-8") if isinstance(raw_chunk, bytes) else raw_chunk
            if text.startswith("data: "):
                collected_frames.append(json.loads(text[6:]))

    consumer = threading.Thread(target=_consume, daemon=True)
    try:
        consumer.start()
        assert tool_started_gate.wait(timeout=5.0), "slow_probe tool did not start in time"

        # Send mid-run steer with live model switch from model-a -> model-b!
        steer_resp = _dispatch_url(
            "POST",
            "/chat/chat_steer/",
            data={
                "session_code": session_code,
                "message_id": "steer-msg-1",
                "input": "只看最近 15 分钟的数据",
                "model": "model-b",
            },
        )
        assert steer_resp.status_code == 202
        steer_body = json.loads(steer_resp.content)
        assert steer_body["result"] is True
        assert steer_body["data"]["status"] == "accepted"

        # Idempotent retry returns 202 duplicate; conflicting payload for same message_id returns 409
        dup_resp = _dispatch_url(
            "POST",
            "/chat/chat_steer/",
            data={
                "session_code": session_code,
                "message_id": "steer-msg-1",
                "input": "只看最近 15 分钟的数据",
                "model": "model-b",
            },
        )
        assert dup_resp.status_code == 202
        assert json.loads(dup_resp.content)["data"]["status"] == "duplicate"

        conflict_resp = _dispatch_url(
            "POST",
            "/chat/chat_steer/",
            data={
                "session_code": session_code,
                "message_id": "steer-msg-1",
                "input": "篡改同 ID 内容",
            },
        )
        assert conflict_resp.status_code == 409
        assert json.loads(conflict_resp.content)["code"] == "STEER_MESSAGE_CONFLICT"

        allow_tool_finish.set()
        consumer.join(timeout=8.0)
        assert not consumer.is_alive()
    finally:
        allow_tool_finish.set()
        server.shutdown()

    # Verify LLM round 2 received steered instruction AND live-switched model-b header
    assert len(llm_requests) >= 2
    assert llm_requests[0]["x_model"] == "model-a"
    assert llm_requests[-1]["x_model"] == "model-b"
    assert llm_requests[-1]["reasoning_effort"] is None
    assert any("只看最近 15 分钟的数据" in str(m.get("content")) for m in llm_requests[-1]["messages"])

    # Verify AG-UI stream emitted RUN_STARTED, user steer TEXT_MESSAGE_* with on_user_message, and RUN_FINISHED
    frame_types = [f["type"] for f in collected_frames]
    assert frame_types[0] == "RUN_STARTED"
    assert frame_types[-1] == "RUN_FINISHED"
    user_starts = [f for f in collected_frames if f["type"] == "TEXT_MESSAGE_START" and f.get("role") == "user"]
    assert len(user_starts) == 1
    assert user_starts[0]["rawEvent"]["name"] == "on_user_message"
    assert user_starts[0]["rawEvent"]["data"]["input_id"] == "steer-msg-1"

    # Verify steered user message was persisted separately as role="user" and NOT mixed into assistant reply
    user_rows = [r for r in persisted_contents if r.get("role") == "user"]
    assistant_rows = [r for r in persisted_contents if r.get("role") == "assistant" and r.get("content")]
    assert any(r.get("content") == "只看最近 15 分钟的数据" for r in user_rows)
    assert all("只看最近 15 分钟的数据" not in r.get("content", "") for r in assistant_rows)

    # After run finishes, subsequent chat_steer/ returns 409 STEER_RUN_ENDED
    post_end_resp = _dispatch_url(
        "POST",
        "/chat/chat_steer/",
        data={"session_code": session_code, "message_id": "steer-after", "input": "太晚了"},
    )
    assert post_end_resp.status_code == 409
    assert json.loads(post_end_resp.content)["code"] == "STEER_RUN_ENDED"


def test_pr_review_regressions_optional_sdk_raw_binary_upload_and_expired_fork_source(monkeypatch):
    """Cover default non-Hermes deployment without bkai-hermes-core, raw binary legacy upload, and expired fork source."""
    import sys

    session_code = "monitor-2-" + "f" * 32
    monkeypatch.setattr(
        resources.aidev_interface,
        "retrieve_owned_chat_session",
        lambda code, username, **kw: {
            "result": True,
            "data": {"session_code": code, "created_by": username, "is_temporary": False},
        },
    )

    # 1. Raw binary upload (image/png & application/octet-stream) on SessionLegacyUploadView MUST NOT return 415
    raw_png = _make_png_bytes(16, 16)
    factory = APIRequestFactory()
    match = resolve(f"/chat/session/{session_code}/upload/raw_shot.png/", urlconf="ai_whale.urls")
    raw_req = factory.generic(
        "POST",
        f"/chat/session/{session_code}/upload/raw_shot.png/?bk_biz_id=2",
        data=raw_png,
        content_type="image/png",
    )
    force_authenticate(
        raw_req,
        user=SimpleNamespace(username="demo-user", is_authenticated=True, is_superuser=False, tenant_id="default"),
    )
    raw_req.biz_id = 2
    raw_resp = match.func(raw_req, *match.args, **match.kwargs)
    assert raw_resp.status_code == 200, f"Expected 200 on raw binary upload, got {raw_resp.status_code}"
    raw_data = json.loads(raw_resp.render().content)["data"]
    assert raw_data["session_code"] == session_code
    assert raw_data["path"].startswith("files/raw_shot_")

    match_bin = resolve(f"/chat/session/{session_code}/upload/trace.log/", urlconf="ai_whale.urls")
    bin_req = factory.generic(
        "POST",
        f"/chat/session/{session_code}/upload/trace.log/?bk_biz_id=2",
        data=b"SYNTHETIC-RAW-OCTET-STREAM\n",
        content_type="application/octet-stream",
    )
    force_authenticate(
        bin_req,
        user=SimpleNamespace(username="demo-user", is_authenticated=True, is_superuser=False, tenant_id="default"),
    )
    bin_req.biz_id = 2
    bin_resp = match_bin.func(bin_req, *match_bin.args, **match_bin.kwargs)
    assert bin_resp.status_code == 200
    bin_data = json.loads(bin_resp.render().content)["data"]
    assert bin_data["session_code"] == session_code
    assert bin_data["path"].startswith("files/trace_")
    fetched_bin = _dispatch_url("GET", f"/chat/session/{session_code}/pv_files/content/?path={bin_data['path']}")
    assert fetched_bin.status_code == 200
    assert fetched_bin.content == b"SYNTHETIC-RAW-OCTET-STREAM\n"

    # 2. Fork card alias resolution STILL works when the source session's publication record has expired/been evicted
    from ai_agent.services.alert_diagnosis_cards import normalize_metric_series_data
    from ai_agent.services.generative_ui import build_card_spec

    metric_data, _ = normalize_metric_series_data(
        title="CPU Usage",
        unit="%",
        dimensions=[{"key": "host", "value": "host-node-01"}],
        series=[{"key": "cpu_total", "alias": "CPU 总使用率", "datapoints": [[42.5, 1730000000000]]}],
    )
    valid_spec = build_card_spec("metric_series", metric_data)

    src_ref = GenerativeUIPublicationStore.save(
        session_code="src-exp-1",
        username="demo-user",
        bk_biz_id=2,
        tenant_id="",
        turn_id="t1",
        assistant_message_id="m1",
        sequence=0,
        card_type="metric_series",
        block_id="b1",
        title="CPU Usage",
        spec=valid_spec,
        query_context={},
        fallback_text="fallback",
    )
    src_pub_id = src_ref["publication_id"]
    cloned_ref = GenerativeUIPublicationStore.save(
        session_code="forked-exp-2",
        username="demo-user",
        bk_biz_id=2,
        tenant_id="",
        turn_id="t1",
        assistant_message_id="m1",
        sequence=0,
        card_type="metric_series",
        block_id="b1",
        title="CPU Usage",
        spec=valid_spec,
        query_context={},
        fallback_text="fallback",
    )
    GenerativeUIPublicationStore.register_fork_alias(
        session_code="forked-exp-2",
        username="demo-user",
        source_publication_id=src_pub_id,
        cloned_publication_id=cloned_ref["publication_id"],
    )
    # Evict the source publication record so cls._load_record(src_pub_id) returns None
    cache.delete(GenerativeUIPublicationStore._cache_key(src_pub_id))
    assert GenerativeUIPublicationStore._load_record(src_pub_id) is None
    resolved_after_evict = GenerativeUIPublicationStore.get_authorized(
        src_pub_id, session_code="forked-exp-2", username="demo-user", bk_biz_id=2
    )
    assert isinstance(resolved_after_evict, dict)
    assert resolved_after_evict["publication_id"] == cloned_ref["publication_id"]

    # 3. Simulate default deployment where bkai-hermes-core is NOT installed (ImportError)
    monkeypatch.setattr(django_settings, "AI_AGENT_BACKEND", "aidev", raising=False)
    for mod_name in [k for k in list(sys.modules) if k == "hermes_core" or k.startswith("hermes_core.")]:
        monkeypatch.setitem(sys.modules, mod_name, None)
    monkeypatch.setitem(sys.modules, "hermes_core", None)
    monkeypatch.setitem(sys.modules, "hermes_core.whale", None)

    updated_calls: list[dict] = []
    monkeypatch.setattr(
        resources.aidev_interface,
        "update_chat_session",
        lambda session_code, params, username: updated_calls.append(dict(params))
        or {"result": True, "data": {**params, "session_code": session_code}},
    )

    put_no_sdk = _dispatch_url(
        "PUT",
        f"/chat/session/{session_code}/",
        data={"session_name": "默认镜像会话", "reasoning_effort": None},
    )
    assert put_no_sdk.status_code == 200
    assert updated_calls and updated_calls[-1]["session_name"] == "默认镜像会话"

    # Serializer fallback validation without hermes_core installed
    slz_valid = resources.CreateChatCompletionResource.RequestSerializer(
        data={"session_code": session_code, "execute_kwargs": {"stream": True}, "reasoning_effort": "medium"}
    )
    assert slz_valid.is_valid(), slz_valid.errors
    assert slz_valid.validated_data["reasoning_effort"] == "medium"

    slz_bad = resources.CreateChatCompletionResource.RequestSerializer(
        data={"session_code": session_code, "execute_kwargs": {"stream": True}, "reasoning_effort": "bad-tier"}
    )
    assert not slz_bad.is_valid()
    assert "reasoning_effort" in slz_bad.errors

    # chat_steer without hermes_core installed returns 409 STEER_UNSUPPORTED (never 500 ModuleNotFoundError)
    steer_no_sdk = _dispatch_url(
        "POST",
        "/chat/chat_steer/",
        data={"session_code": session_code, "message_id": "m-no-sdk", "input": "补充"},
    )
    assert steer_no_sdk.status_code == 409
    assert json.loads(steer_no_sdk.content)["code"] == "STEER_UNSUPPORTED"


def test_plan_a_multi_model_slider_contract_and_dual_channel_executor_routing(monkeypatch, tmp_path):
    """Verify Plan A AIDEV-first model listing, supported_efforts slider contract, and direct+LLMGW routing."""
    monkeypatch.setattr(django_settings, "AI_AGENT_BACKEND", "hermes", raising=False)
    monkeypatch.setattr(django_settings, "AI_AGENT_STREAM_PROTOCOL", "agui", raising=False)
    monkeypatch.setattr(django_settings, "AI_AGENT_HERMES_HOME", str(tmp_path / "hermes-home"), raising=False)
    monkeypatch.setattr(django_settings, "AI_AGENT_HERMES_LLM_API_KEY", "sk-synthetic-direct", raising=False)
    monkeypatch.setattr(
        django_settings, "AI_AGENT_HERMES_LLM_BASE_URL", "https://direct.example.invalid/v1", raising=False
    )
    monkeypatch.setattr(django_settings, "AI_AGENT_HERMES_LLM_MODEL", "hy4-flash", raising=False)
    monkeypatch.setattr(django_settings, "AI_AGENT_HERMES_LLM_PROVIDER", "tokenlink", raising=False)
    monkeypatch.setattr(
        django_settings, "AIDEV_AGENT_LLM_GW_ENDPOINT", "https://llmgw.example.invalid/v1", raising=False
    )

    aidev_llms = [
        {
            "id": None,
            "llm_code": "hy4-flash",
            "llm_name": "hy4-flash",
            "property": {
                "support_vision": True,
                "support_thinking": True,
                "support_thinking_quick": True,
                "max_model_len": 256000,
                "reasoning": {
                    "supported_efforts": [
                        {"key": "none", "value": "关闭思考"},
                        {"key": "high", "value": "高"},
                    ],
                    "default_effort": "none",
                    "mandatory": False,
                },
            },
        },
        {
            "id": None,
            "llm_code": "hy4",
            "llm_name": "hy4",
            "property": {
                "support_vision": True,
                "support_thinking": True,
                "support_thinking_quick": True,
                "max_model_len": 256000,
                "reasoning": {
                    "supported_efforts": [
                        {"key": "none", "value": "关闭思考"},
                        {"key": "high", "value": "高"},
                    ],
                    "default_effort": "none",
                    "mandatory": False,
                },
            },
        },
        {
            "id": None,
            "llm_code": "deepseek-v4.1-flash",
            "llm_name": "deepseek-v4.1-flash",
            "property": {
                "support_vision": False,
                "support_thinking": True,
                "support_thinking_quick": True,
                "max_model_len": 1024000,
                "reasoning": {
                    "supported_efforts": [
                        {"key": "low", "value": "低"},
                        {"key": "high", "value": "高"},
                    ],
                    "default_effort": "low",
                    "mandatory": True,
                },
            },
        },
    ]
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "list_agents_v1_llms",
        Mock(return_value={"result": True, "data": aidev_llms}),
        raising=False,
    )
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "retrieve_agent_config",
        Mock(
            return_value={
                "result": True,
                "data": {
                    "agent_code": "synthetic-agent",
                    "prompt_setting": {"llm_code": "legacy-saas-model", "content": []},
                },
            }
        ),
        raising=False,
    )

    # 1. GET /chat/agent/info/ exposes host direct default model (hy4-flash) in prompt_setting.llm_code
    info_resp = _dispatch_url("GET", "/chat/agent/info/")
    assert info_resp.status_code == 200
    assert json.loads(info_resp.render().content)["data"]["prompt_setting"]["llm_code"] == "hy4-flash"

    # 2. GET /chat/llms/ returns full AIDEV model list (+ extra direct family if missing) with supported_efforts
    llms_resp = _dispatch_url("GET", "/chat/llms/")
    assert llms_resp.status_code == 200
    listed = json.loads(llms_resp.render().content)["data"]
    listed_codes = [item["llm_code"] for item in listed]
    assert "hy4-flash" in listed_codes
    assert "hy4" in listed_codes
    assert "deepseek-v4.1-flash" in listed_codes

    # Fallback when AIDEV list_agents_v1_llms fails still emits supported_efforts slider contract
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "list_agents_v1_llms",
        Mock(side_effect=RuntimeError("AIDEV offline")),
        raising=False,
    )
    fallback_resp = _dispatch_url("GET", "/chat/llms/")
    assert fallback_resp.status_code == 200
    fb_items = json.loads(fallback_resp.render().content)["data"]
    assert [m["llm_code"] for m in fb_items] == ["hy4-flash", "hy4", "hy3"]
    assert [e["key"] for e in fb_items[0]["property"]["reasoning"]["supported_efforts"]] == [
        "none",
        "low",
        "medium",
        "high",
    ]

    # 3. HermesChatExecutor dual-channel routing: hy4 -> direct, deepseek-v4.1-flash -> LLMGW with mandatory effort "low"
    cfg_mgr = SimpleNamespace(
        get_config=lambda _code, _client: SimpleNamespace(
            llm_model_name="legacy-saas-model",
            role_prompt="你是测试助手",
            agent_name="Synthetic Whale",
        )
    )
    exec_hy4 = HermesChatExecutor(
        resources.aidev_interface,
        "sess-hy4",
        "synthetic-agent",
        "demo-user",
        [{"role": "user", "content": "测试直连 hy4"}],
        cfg_mgr,
        requested_model="hy4",
        requested_reasoning_effort="high",
        available_llms=listed,
        enforce_model_access=True,
    )
    agent_hy4, _, _, _ = exec_hy4.prepare()
    assert agent_hy4.config.base_url == "https://direct.example.invalid/v1"
    assert agent_hy4.config.model == "hy4"
    assert agent_hy4.config.request_overrides.get("reasoning_effort") == "high"
    assert agent_hy4.telemetry.provider_name == "tokenlink"

    exec_ds = HermesChatExecutor(
        resources.aidev_interface,
        "sess-ds",
        "synthetic-agent",
        "demo-user",
        [{"role": "user", "content": "测试网关 deepseek-v4.1-flash"}],
        cfg_mgr,
        requested_model="deepseek-v4.1-flash",
        session_data={"model": "hy4-flash", "reasoning_effort": "none"},
        available_llms=listed,
        enforce_model_access=True,
    )
    agent_ds, _, _, _ = exec_ds.prepare()
    assert agent_ds.config.base_url == "https://llmgw.example.invalid/v1"
    assert agent_ds.config.model == "deepseek-v4.1-flash"
    assert agent_ds.config.request_overrides["extra_headers"]["X-Model-Name"] == "deepseek-v4.1-flash"
    assert agent_ds.config.request_overrides.get("reasoning_effort") == "low"
    assert agent_ds.telemetry.provider_name == "bkaidev"

    # Session-saved model without per-turn requested_model also enforces authorization & loads mandatory effort
    exec_session_ds = HermesChatExecutor(
        resources.aidev_interface,
        "sess-saved-ds",
        "synthetic-agent",
        "demo-user",
        [{"role": "user", "content": "沿用会话保存的 deepseek-v4.1-flash"}],
        cfg_mgr,
        session_data={"model": "deepseek-v4.1-flash", "reasoning_effort": "none"},
        available_llms=listed,
        enforce_model_access=True,
    )
    agent_saved_ds, _, _, _ = exec_session_ds.prepare()
    assert agent_saved_ds.config.base_url == "https://llmgw.example.invalid/v1"
    assert agent_saved_ds.config.model == "deepseek-v4.1-flash"
    assert agent_saved_ds.config.request_overrides.get("reasoning_effort") == "low"

    from hermes_core.whale import WhaleModelError

    exec_unauth_session = HermesChatExecutor(
        resources.aidev_interface,
        "sess-saved-unauth",
        "synthetic-agent",
        "demo-user",
        [{"role": "user", "content": "会话内未授权模型"}],
        cfg_mgr,
        session_data={"model": "revoked-model"},
        available_llms=listed,
        enforce_model_access=True,
    )
    with pytest.raises(WhaleModelError):
        exec_unauth_session.prepare()

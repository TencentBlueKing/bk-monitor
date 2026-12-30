"""Synthetic end-to-end tests for the 7 remaining AI Whale capabilities in BlueKing Monitor."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
import threading
import time
from types import SimpleNamespace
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

from ai_agent.services.generative_ui import GENERATIVE_UI_EXTRA_KEY, GenerativeUIPublicationStore
from ai_agent.services.whale_capabilities import (
    get_interrupt_store,
    get_stream_hub,
    interrupt_scope_key,
    stream_scope_key,
)
from ai_whale.resources import resources
from bkmonitor.iam.drf import BusinessActionPermission


def _synthetic_png() -> bytes:
    buf = BytesIO()
    img = Image.new("RGB", (16, 16), color=(30, 110, 190))
    img.save(buf, format="PNG")
    return buf.getvalue()


def _dispatch(
    method: str,
    path: str,
    *,
    data=None,
    format_name: str | None = "json",
    username: str = "demo-user",
    tenant_id: str = "default",
    biz_id: int = 2,
    monkeypatch=None,
):
    factory = APIRequestFactory()
    fn = getattr(factory, method.lower())
    kwargs = {}
    if data is not None:
        kwargs["data"] = data
        if format_name is not None:
            kwargs["format"] = format_name
    request = fn(path, **kwargs)
    request.biz_id = biz_id
    auth_user = SimpleNamespace(is_authenticated=True, username=username, tenant_id=tenant_id)
    request.user = auth_user
    force_authenticate(request, user=auth_user)
    from bkmonitor.utils.request import set_request

    set_request(request)
    if monkeypatch is not None:
        import ai_whale.views as whale_views

        monkeypatch.setattr(resources, "get_request_username", lambda: username)
        monkeypatch.setattr(whale_views, "get_request_username", lambda: username)
    match = resolve(urlsplit(path).path, urlconf="ai_whale.urls")
    return match.func(request, **match.kwargs)


def _json_body(resp) -> dict:
    if hasattr(resp, "render"):
        resp.render()
    return json.loads(resp.content)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    cache.clear()
    monkeypatch.setattr(django_settings, "AI_AGENT_BACKEND", "hermes", raising=False)
    monkeypatch.setattr(django_settings, "AI_AGENT_STREAM_PROTOCOL", "agui", raising=False)
    monkeypatch.setattr(
        django_settings,
        "AIDEV_AGENT_LLM_GW_ENDPOINT",
        "https://llm-gateway.example.invalid/v1",
        raising=False,
    )
    monkeypatch.setattr(django_settings, "AI_AGENT_HERMES_LLM_API_KEY", "", raising=False)
    monkeypatch.setattr(BusinessActionPermission, "has_permission", lambda *args, **kwargs: True)
    import ai_whale.views as whale_views

    monkeypatch.setattr(resources, "get_request_username", lambda: "demo-user")
    monkeypatch.setattr(whale_views, "get_request_username", lambda: "demo-user")
    yield
    cache.clear()


# -------------------- 1. Batch Delete & Cascade Cleanup -------------------- #


def test_monitor_batch_delete_preauthorizes_blocks_running_and_cleans_local_state(monkeypatch):
    s1 = "monitor-2-" + "1" * 32
    s2 = "monitor-2-" + "2" * 32
    owned = {s1, s2}

    def _retrieve_owned(code, *, username, **_kw):
        if username != "demo-user" or code not in owned:
            from rest_framework.exceptions import NotFound

            raise NotFound("会话不存在")
        return {"result": True, "data": {"session_code": code, "created_by": username}}

    monkeypatch.setattr(resources.aidev_interface, "retrieve_owned_chat_session", _retrieve_owned)
    batch_calls = []
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "batch_delete_chat_session",
        lambda **kw: batch_calls.append(kw) or {"result": True, "data": "OK"},
        raising=False,
    )

    # Empty list returns 0 without touching AIDEV
    empty_resp = _dispatch("POST", "/chat/session/batch_delete/", data={"session_codes": []})
    assert empty_resp.status_code == 200
    assert _json_body(empty_resp)["data"] == 0
    assert batch_calls == []

    # Seed an attachment on s1
    up_resp = _dispatch(
        "POST",
        f"/chat/session/{s1}/pv_files/upload/",
        data={"files": [SimpleUploadedFile("note.txt", b"hello monitor", content_type="text/plain")]},
        format_name="multipart",
    )
    assert up_resp.status_code == 200

    # Active stream blocks batch delete with HTTP 409 before upstream delete
    s_key = stream_scope_key(username="demo-user", session_code=s2, tenant_id="default")
    gate = threading.Event()
    sub = get_stream_hub().start_producer(
        s_key,
        lambda _h: (gate.wait(timeout=2.0) and False) or iter(['data: {"type":"RUN_STARTED"}\n\n']),
        run_id="active-run-1",
    )
    conflict_resp = _dispatch("POST", "/chat/session/batch_delete/", data={"session_codes": [s1, s2]})
    assert conflict_resp.status_code == 409
    assert batch_calls == []
    gate.set()
    list(sub)

    # Unowned session in batch prevents deleting s1
    not_found_resp = _dispatch(
        "POST", "/chat/session/batch_delete/", data={"session_codes": [s1, "monitor-2-" + "9" * 32]}
    )
    assert not_found_resp.status_code == 404
    assert batch_calls == []

    # Valid deduplicated batch delete succeeds and clears s1's attachments
    ok_resp = _dispatch("POST", "/chat/session/batch_delete/", data={"session_codes": [s1, s2, s1]})
    assert ok_resp.status_code == 200
    assert _json_body(ok_resp)["data"] == 2
    assert len(batch_calls) == 1
    assert batch_calls[0]["json"] == {"session_codes": [s1, s2]}

    list_after = _dispatch("GET", f"/chat/session/{s1}/pv_files/")
    assert _json_body(list_after)["data"]["count"] == 0


# -------------------- 2. pv_files List, Stat, Preview & Delete -------------------- #


def test_monitor_pv_files_list_stat_utf8_preview_and_415_binary(monkeypatch):
    s_code = "monitor-2-" + "3" * 32
    monkeypatch.setattr(
        resources.aidev_interface,
        "retrieve_owned_chat_session",
        lambda code, username, **_kw: {"result": True, "data": {"session_code": code, "created_by": username}},
    )

    up_resp = _dispatch(
        "POST",
        f"/chat/session/{s_code}/pv_files/upload/",
        data={
            "files": [
                SimpleUploadedFile("report.md", "# 报告\n多字节截断核验内容".encode(), content_type="text/markdown"),
                SimpleUploadedFile("icon.png", _synthetic_png(), content_type="image/png"),
            ]
        },
        format_name="multipart",
    )
    uploaded = _json_body(up_resp)["data"]["results"]
    md_path = uploaded[0]["path"]
    png_path = uploaded[1]["path"]

    # GET pv_files/ preserves {count, results} inside data (not hijacked by MonitorJSONRenderer pagination)
    list_resp = _dispatch("GET", f"/chat/session/{s_code}/pv_files/?path=files")
    list_body = _json_body(list_resp)
    assert list_body["result"] is True
    assert list_body["data"]["count"] == 2
    assert len(list_body["data"]["results"]) == 2

    # GET pv_files/stat/ returns exists=False for missing file and exists=True for md_path
    stat_missing = _json_body(_dispatch("GET", f"/chat/session/{s_code}/pv_files/stat/?path=files/missing.txt"))
    assert stat_missing["data"] == {"exists": False, "path": "files/missing.txt", "is_dir": False}

    stat_ok = _json_body(_dispatch("GET", f"/chat/session/{s_code}/pv_files/stat/?path={md_path}"))["data"]
    assert stat_ok["exists"] is True
    assert stat_ok["name"] == "report.md"

    # GET pv_files/preview/ truncates cleanly on multi-byte UTF-8 boundary and sets X-Truncated
    cut_bytes = len("# 报".encode()) - 1
    prev_resp = _dispatch("GET", f"/chat/session/{s_code}/pv_files/preview/?path={md_path}&max_bytes={cut_bytes}")
    assert prev_resp.status_code == 200
    assert prev_resp["X-Truncated"] == "true"
    assert prev_resp["X-Content-Type-Options"] == "nosniff"
    assert prev_resp.content.decode("utf-8") == "# "

    # Binary PNG preview returns HTTP 415
    bin_prev = _dispatch("GET", f"/chat/session/{s_code}/pv_files/preview/?path={png_path}")
    assert bin_prev.status_code == 415

    # Idempotent DELETE
    del1 = _json_body(_dispatch("DELETE", f"/chat/session/{s_code}/pv_files/?path={md_path}"))["data"]
    del2 = _json_body(_dispatch("DELETE", f"/chat/session/{s_code}/pv_files/?path={md_path}"))["data"]
    assert del1["deleted"] is True
    assert del2["deleted"] is False


# -------------------- 3. Three-Layer Authorized Session Share -------------------- #


def test_monitor_session_share_enforces_tenant_biz_and_card_permissions(monkeypatch):
    monkeypatch.setattr(django_settings, "AI_WHALE_GENERATIVE_UI_REQUIRE_DURABLE_STORE", False, raising=False)
    monkeypatch.setattr(
        django_settings, "AI_WHALE_SHARE_PAGE_URL", "https://monitor.example.invalid/whale", raising=False
    )

    s_code = "monitor-2-" + "4" * 32
    monkeypatch.setattr(
        resources.aidev_interface,
        "retrieve_owned_chat_session",
        lambda code, username, **_kw: {"result": True, "data": {"session_code": code, "created_by": username}},
    )

    up = _json_body(
        _dispatch(
            "POST",
            f"/chat/session/{s_code}/pv_files/upload/",
            data={"files": [SimpleUploadedFile("diag.txt", b"synthetic-evidence-body", content_type="text/plain")]},
            format_name="multipart",
        )
    )["data"]["results"][0]

    from ai_agent.services.alert_diagnosis_cards import normalize_metric_series_data
    from ai_agent.services.generative_ui import build_card_spec

    metric_data, _ = normalize_metric_series_data(
        title="Synthetic Latency",
        unit="ms",
        dimensions=[{"key": "node", "value": "node-a"}],
        series=[{"key": "p95", "alias": "P95", "datapoints": [[12.0, 1730000000000]]}],
    )
    pub_ref = GenerativeUIPublicationStore.save(
        session_code=s_code,
        username="demo-user",
        bk_biz_id=2,
        tenant_id="default",
        turn_id="t-share",
        assistant_message_id="m-share",
        sequence=0,
        card_type="metric_series",
        block_id="blk-s1",
        title="Synthetic Latency",
        spec=build_card_spec("metric_series", metric_data),
        query_context={"bk_biz_id": 2},
        fallback_text="ok",
    )

    records = [
        {
            "id": 501,
            "role": "user",
            "content": [
                {"type": "text", "text": "查看延迟指标"},
                {"type": "binary", "output_id": up["path"]},
            ],
            "property": {"turn_id": "t-share"},
        },
        {
            "id": 502,
            "role": "assistant",
            "content": "延迟趋势平稳",
            "property": {
                "turn_id": "t-share",
                "extra": {GENERATIVE_UI_EXTRA_KEY: [pub_ref], "evidence_scopes": [{"secret": True}]},
            },
        },
    ]
    monkeypatch.setattr(resources.aidev_interface, "iter_chat_session_contents", lambda *_a, **_kw: iter(records))
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "share_chat_session",
        lambda **_kw: {
            "result": True,
            "data": {"share_token": "tok_monitor_share_01", "session_code": s_code, "expired_at": 0},
        },
        raising=False,
    )
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "get_shared_chat",
        lambda **_kw: {
            "result": True,
            "data": {"session_name": "延迟排查", "agent_name": "监控助手", "session_contents": records},
        },
        raising=False,
    )

    create_resp = _dispatch("POST", "/chat/share/", data={"session_code": s_code, "content_ids": [501]})
    assert create_resp.status_code == 200
    created_data = _json_body(create_resp)["data"]
    assert created_data["share_page"] == "https://monitor.example.invalid/whale/"

    # Cross-tenant viewer is rejected with 403
    cross_tenant = _dispatch(
        "GET",
        "/chat/share/tok_monitor_share_01/",
        username="colleague-user",
        tenant_id="other-tenant",
        monkeypatch=monkeypatch,
    )
    assert cross_tenant.status_code == 403

    # Unauthenticated viewer is rejected with 403
    unauth_resp = _dispatch(
        "GET",
        "/chat/share/tok_monitor_share_01/",
        username="",
        tenant_id="default",
        monkeypatch=monkeypatch,
    )
    assert unauth_resp.status_code == 403

    # Logged-in colleague in same tenant gets hydrated card, stripped extra, and downloadable asset (user-scoped, no bk_biz_id gate)
    ok_view = _dispatch(
        "GET",
        "/chat/share/tok_monitor_share_01/",
        username="colleague-user",
        tenant_id="default",
        monkeypatch=monkeypatch,
    )
    assert ok_view.status_code == 200
    shared_payload = _json_body(ok_view)["data"]
    assert shared_payload["assets_expired"] is False
    asst_msg = shared_payload["session_contents"][1]
    assert "```generative_ui" in asst_msg["content"]
    assert "property" not in asst_msg or "extra" not in asst_msg["property"]

    dl_url_resp = _dispatch(
        "GET",
        f"/chat/share/tok_monitor_share_01/pv_files/download_url/?path={up['path']}",
        username="colleague-user",
        tenant_id="default",
        monkeypatch=monkeypatch,
    )
    assert dl_url_resp.status_code == 200

    content_resp = _dispatch(
        "GET",
        f"/chat/share/tok_monitor_share_01/pv_files/content/?path={up['path']}",
        username="colleague-user",
        tenant_id="default",
        monkeypatch=monkeypatch,
    )
    assert content_resp.status_code == 200
    assert content_resp.content == b"synthetic-evidence-body"


# -------------------- 4. stream_mode=attach & Session Running Overlay -------------------- #


def test_monitor_stream_attach_409_when_idle_and_replays_active_run(monkeypatch):
    s_code = "monitor-2-" + "5" * 32
    monkeypatch.setattr(
        resources.aidev_interface,
        "retrieve_owned_chat_session",
        lambda session_code, username, **_kw: {
            "result": True,
            "data": {"session_code": session_code, "created_by": username, "status": "finished"},
        },
    )

    # Idle attach returns raw HTTP 409 containing "No active or replayable stream"
    idle_resp = _dispatch(
        "POST",
        "/chat/chat_completion/",
        data={"session_code": s_code, "execute_kwargs": {"stream": True, "stream_mode": "attach"}},
    )
    assert idle_resp.status_code == 409
    assert "No active or replayable stream" in _json_body(idle_resp)["message"]

    # Launch active background stream in hub; session detail overlays status="running" and attach tails frames
    s_key = stream_scope_key(username="demo-user", session_code=s_code, tenant_id="default")
    gate = threading.Event()

    def _bg_producer(_handle):
        yield 'data: {"type":"RUN_STARTED","threadId":"' + s_code + '","runId":"r-att"}\n\n'
        gate.wait(timeout=2.0)
        yield 'data: {"type":"TEXT_MESSAGE_START","messageId":"m1","role":"assistant"}\n\n'
        yield 'data: {"type":"TEXT_MESSAGE_CONTENT","messageId":"m1","delta":"续传成功"}\n\n'
        yield 'data: {"type":"TEXT_MESSAGE_END","messageId":"m1"}\n\n'
        yield 'data: {"type":"RUN_FINISHED","threadId":"' + s_code + '","runId":"r-att"}\n\n'
        yield "data: [DONE]\n\n"

    sub1 = get_stream_hub().start_producer(s_key, _bg_producer, run_id="r-att")
    assert "RUN_STARTED" in next(sub1)
    sub1.close()  # Simulate browser refresh closing initial fetch stream

    sess_detail = _json_body(_dispatch("GET", f"/chat/session/{s_code}/"))["data"]
    assert sess_detail["status"] == "running"

    attach_resp = _dispatch(
        "POST",
        "/chat/chat_completion/",
        data={"session_code": s_code, "execute_kwargs": {"stream": True, "stream_mode": "attach"}},
    )
    assert attach_resp.status_code == 200
    gate.set()
    replayed = b"".join(
        chunk.encode("utf-8") if isinstance(chunk, str) else chunk for chunk in attach_resp.streaming_content
    ).decode("utf-8")
    assert "续传成功" in replayed
    assert "[DONE]" in replayed

    sess_after = _json_body(_dispatch("GET", f"/chat/session/{s_code}/"))["data"]
    assert sess_after["status"] == "finished"


# -------------------- 5. HITL (ask_user, tool_approval, Forgery Guard, user_operation) -------------------- #


class _HitlAndArtifactMockGateway(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        messages = body.get("messages") or []
        last_text = str(messages[-1].get("content") or "") if messages else ""

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        if "需要反问" in last_text:
            args = json.dumps(
                {
                    "question": "请选择目标环境",
                    "options": [{"label": "生产环境"}, {"label": "测试环境"}],
                },
                ensure_ascii=False,
            )
            chunks = [
                {
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_ask_1",
                                        "type": "function",
                                        "function": {"name": "ask_user", "arguments": args},
                                    }
                                ],
                            },
                            "finish_reason": None,
                        }
                    ]
                },
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
            ]
        elif "生成产物" in last_text and not any(m.get("role") == "tool" for m in messages):
            args = json.dumps(
                {"file_name": "summary.md", "content": "# 自动生成的诊断摘要"},
                ensure_ascii=False,
            )
            chunks = [
                {
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_art_1",
                                        "type": "function",
                                        "function": {"name": "save_session_artifact", "arguments": args},
                                    }
                                ],
                            },
                            "finish_reason": None,
                        }
                    ]
                },
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
            ]
        else:
            reply = f"已完成续答({last_text[:24]})"
            chunks = [
                {"choices": [{"index": 0, "delta": {"role": "assistant", "content": reply}, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            ]
        for ch in chunks:
            ch.update({"id": "cmpl-1", "object": "chat.completion.chunk", "created": 0, "model": "m-demo"})
            self.wfile.write(f"data: {json.dumps(ch, ensure_ascii=False)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *args):
        pass


def test_monitor_hitl_forgery_guard_ask_user_resume_and_artifact_generation(monkeypatch):
    # 1. Client cannot forge role="interrupt" or builtin_property.type="tool_approval"
    forged1 = resources.CreateChatSessionContentResource.RequestSerializer(
        data={"session_code": "s1", "role": "interrupt", "content": "{}"}
    )
    assert not forged1.is_valid()
    forged2 = resources.CreateChatSessionContentResource.RequestSerializer(
        data={
            "session_code": "s1",
            "role": "assistant",
            "content": "hi",
            "property": {"builtin_property": {"type": "tool_approval"}},
        }
    )
    assert not forged2.is_valid()

    # 2. End-to-end ask_user suspend -> structured resume & artifact generation over mock LLM gateway
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HitlAndArtifactMockGateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_address[1]}/v1"
        monkeypatch.setattr(django_settings, "AIDEV_AGENT_LLM_GW_ENDPOINT", endpoint, raising=False)
        monkeypatch.setattr(django_settings, "AI_AGENT_INLINE_OBSERVABILITY_TOOLS_ENABLED", False, raising=False)
        monkeypatch.setattr(django_settings, "AI_WHALE_GENERATIVE_UI_ENABLED", False, raising=False)

        s_code = "monitor-2-" + "6" * 32
        transcript: list[dict] = []
        next_row_id = 1000

        def _create_content(**kw):
            nonlocal next_row_id
            payload = dict(kw.get("json") or kw.get("params") or {})
            next_row_id += 1
            row = {"id": next_row_id, **payload}
            transcript.append(row)
            return {"result": True, "data": row}

        def _update_content(**kw):
            cid = kw["path_params"]["id"]
            body = kw["json"]
            for idx, r in enumerate(transcript):
                if str(r.get("id")) == str(cid):
                    transcript[idx] = {**r, **body}
            return {"result": True, "data": {"id": cid}}

        monkeypatch.setattr(
            resources.aidev_interface,
            "retrieve_owned_chat_session",
            lambda code, username, **_kw: {
                "result": True,
                "data": {"session_code": code, "created_by": username, "tenant_id": "default"},
            },
        )
        monkeypatch.setattr(
            resources.aidev_interface,
            "iter_chat_session_contents",
            lambda *_a, **_kw: iter(list(transcript)),
        )
        monkeypatch.setattr(
            resources.aidev_interface.api_client.api,
            "create_chat_session_content",
            _create_content,
            raising=False,
        )
        monkeypatch.setattr(
            resources.aidev_interface.api_client.api,
            "update_chat_session_content",
            _update_content,
            raising=False,
        )
        monkeypatch.setattr(
            resources.aidev_interface.api_client.api,
            "get_chat_session_context",
            lambda **_kw: {"result": True, "data": list(transcript)},
            raising=False,
        )
        monkeypatch.setattr(
            resources.aidev_interface.api_client.api,
            "retrieve_agent_config",
            lambda **_kw: {
                "result": True,
                "data": {
                    "agent_code": "demo-agent",
                    "agent_name": "监控助手",
                    "prompt_setting": {"llm_code": "m-demo", "content": [], "non_thinking_llm": ""},
                    "non_thinking_llm": "",
                    "intent_recognition": {},
                    "knowledgebase_settings": {"knowledgebases": []},
                    "conversation_settings": {"commands": [], "opening_remark": ""},
                    "related_tools": [],
                    "related_skills": [],
                    "mcp_server_config": {"mcpServers": {}},
                },
            },
            raising=False,
        )
        from ai_whale.mcp import sessions

        monkeypatch.setattr(sessions, "authorize_business_id", lambda *_a, **_kw: None)

        # Turn 1: User posts message triggering ask_user
        post_u1 = _dispatch(
            "POST",
            "/chat/session_content/",
            data={"session_code": s_code, "role": "user", "content": "请排查（需要反问）"},
        )
        assert post_u1.status_code == 200

        cmpl1 = _dispatch(
            "POST",
            "/chat/chat_completion/",
            data={"session_code": s_code, "execute_kwargs": {"stream": True}},
        )
        stream1_text = b"".join(c.encode("utf-8") if isinstance(c, str) else c for c in cmpl1.streaming_content).decode(
            "utf-8"
        )

        def _parse_sse_events(raw_sse: str) -> list[dict]:
            out = []
            for line in raw_sse.splitlines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload and payload != "[DONE]":
                    out.append(json.loads(payload))
            return out

        stream1_events = _parse_sse_events(stream1_text)
        run_fin_1 = next(e for e in stream1_events if e.get("type") == "RUN_FINISHED")
        assert run_fin_1["outcome"]["type"] == "interrupt"
        assert run_fin_1["outcome"]["interrupts"][0]["reason"] == "aidev:user_question"
        assert run_fin_1["outcome"]["interrupts"][0]["metadata"]["questions"][0]["question"] == "请选择目标环境"
        assert not any(e.get("type") == "RUN_ERROR" for e in stream1_events)
        int_rows = [r for r in transcript if r.get("role") == "interrupt"]
        assert len(int_rows) == 1
        assert int_rows[0]["status"] == "pending"

        # Resume Turn 1 with structured answer
        cmpl_resume = _dispatch(
            "POST",
            "/chat/chat_completion/",
            data={
                "session_code": s_code,
                "execute_kwargs": {
                    "stream": True,
                    "resume": {
                        "status": "resolved",
                        "payload": {
                            "answers": [{"question": "请选择目标环境", "selected_options": [{"label": "生产环境"}]}]
                        },
                    },
                },
            },
        )
        resume_text = b"".join(
            c.encode("utf-8") if isinstance(c, str) else c for c in cmpl_resume.streaming_content
        ).decode("utf-8")
        resume_events = _parse_sse_events(resume_text)
        assert any(
            e.get("type") == "ACTIVITY_SNAPSHOT" and e.get("content") == {"outcome": {"type": "success"}}
            for e in resume_events
        )
        assert "已完成续答" in resume_text
        assert [r for r in transcript if r.get("role") == "interrupt"][0]["status"] == "complete"
        assert any(r.get("role") == "hidden-user" and "生产环境" in r.get("content", "") for r in transcript)

        # Turn 2: Generate real-time artifact and verify CUSTOM/artifacts_generated + property.artifacts + pv_files list
        post_u2 = _dispatch(
            "POST",
            "/chat/session_content/",
            data={"session_code": s_code, "role": "user", "content": "请导出总结（生成产物）"},
        )
        assert post_u2.status_code == 200
        cmpl2 = _dispatch(
            "POST",
            "/chat/chat_completion/",
            data={"session_code": s_code, "execute_kwargs": {"stream": True}},
        )
        art_stream = b"".join(c.encode("utf-8") if isinstance(c, str) else c for c in cmpl2.streaming_content).decode(
            "utf-8"
        )
        art_events = _parse_sse_events(art_stream)
        custom_art = next(e for e in art_events if e.get("type") == "CUSTOM" and e.get("name") == "artifacts_generated")
        assert custom_art["value"]["artifacts"][0]["outputId"] == "artifacts/summary.md"
        asst_with_art = [
            r for r in transcript if r.get("role") == "assistant" and (r.get("property") or {}).get("artifacts")
        ]
        assert len(asst_with_art) == 1
        pv_list = _json_body(_dispatch("GET", f"/chat/session/{s_code}/pv_files/?path=artifacts"))["data"]
        assert pv_list["count"] == 1
        assert pv_list["results"][0]["path"] == "artifacts/summary.md"
    finally:
        server.shutdown()


def test_monitor_is_resume_user_operation_flow_agent_and_access_version_chat_group(monkeypatch):
    s_code = "monitor-2-" + "7" * 32
    monkeypatch.setattr(
        resources.aidev_interface,
        "retrieve_owned_chat_session",
        lambda code, username, **_kw: {"result": True, "data": {"session_code": code, "created_by": username}},
    )

    # Seed a pending tool_approval interrupt -> is_resume False -> user_operation approval_cancel -> is_resume True
    from hermes_core.whale import InterruptRecord

    i_key = interrupt_scope_key(username="demo-user", session_code=s_code, tenant_id="default")
    get_interrupt_store().save(
        i_key,
        InterruptRecord(
            interrupt_id="appr-demo-1",
            kind="tool_approval",
            tool_call_id="call-1",
            message_id="msg-appr-1",
            tool_name="sensitive_op",
            tool_args={"x": 1},
            expires_at=int(time.time()) + 600,
        ),
    )
    assert _json_body(_dispatch("GET", f"/chat/session/{s_code}/is_resume/"))["data"] is False

    monkeypatch.setattr(django_settings, "AI_WHALE_PLATFORM_USER_OPERATION_ENABLED", False, raising=False)
    cancel_resp = _dispatch(
        "POST",
        "/chat/user_operation/",
        data={"session_code": s_code, "operation": "approval_cancel", "payload": {"interrupt_id": "appr-demo-1"}},
    )
    assert cancel_resp.status_code == 200
    assert _json_body(cancel_resp)["data"]["ok"] is True
    assert _json_body(_dispatch("GET", f"/chat/session/{s_code}/is_resume/"))["data"] is True

    # flow_agent/* lifecycle + cross-user task isolation
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "flow_agent_start",
        lambda **_kw: {"result": True, "data": {"task_id": "ftask-1", "state": "RUNNING"}},
        raising=False,
    )
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "flow_agent_task_info",
        lambda **_kw: {"result": True, "data": {"task_id": "ftask-1", "state": "FINISHED", "summary": "流程完成"}},
        raising=False,
    )
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "flow_agent_task_node_info",
        lambda **_kw: {"result": True, "data": {"node_id": "n-1", "state": "FAILED"}},
        raising=False,
    )
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "flow_agent_task_pause",
        lambda **_kw: {"result": True, "data": {"state": "PAUSED"}},
        raising=False,
    )
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "flow_agent_skip_node",
        lambda **_kw: {"result": True, "data": {"ok": True}},
        raising=False,
    )

    f_start = _dispatch("POST", "/chat/flow_agent/start/", data={"session_code": s_code})
    assert f_start.status_code == 200
    assert _json_body(f_start)["data"]["task_id"] == "ftask-1"

    # Cross-user task_info query is blocked with 403
    f_intruder = _dispatch(
        "GET",
        "/chat/flow_agent/ftask-1/task_info/",
        username="intruder-user",
        monkeypatch=monkeypatch,
    )
    assert f_intruder.status_code == 403

    # Owner task_info, task_node_info, pause, and skip SSE succeed
    assert (
        _dispatch(
            "GET", "/chat/flow_agent/ftask-1/task_info/", username="demo-user", monkeypatch=monkeypatch
        ).status_code
        == 200
    )
    assert _dispatch("GET", "/chat/flow_agent/ftask-1/task_node_info/n-1/").status_code == 200
    assert _dispatch("POST", "/chat/flow_agent/pause/", data={"session_code": s_code}).status_code == 200
    skip_sse = _dispatch("POST", f"/chat/flow_agent/{s_code}/node/n-1/skip/", data={"task_id": "ftask-1"})
    assert skip_sse.status_code == 200
    skip_text = b"".join(c.encode("utf-8") if isinstance(c, str) else c for c in skip_sse.streaming_content).decode(
        "utf-8"
    )
    assert "flow_agent_restart" in skip_text
    assert "流程完成" in skip_text

    # Agent version, user-level platform access status/apply, and chat_group
    from packaging.version import Version

    ver_body = _json_body(_dispatch("GET", "/chat/agent/version/"))["data"]
    assert Version(ver_body["bkai-hermes-core"]) >= Version("0.8.7")

    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "get_agent_access_status",
        lambda **_kw: {
            "result": True,
            "data": {
                "status": "unauthorized",
                "apply_url": "https://aidev.example.invalid/apply-agent",
                "reject_reason": "未加入智能体使用者组",
            },
        },
        raising=False,
    )
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "apply_agent_access",
        lambda **_kw: {"result": True, "data": {"apply_url": "https://aidev.example.invalid/apply-agent"}},
        raising=False,
    )
    acc_resp = _dispatch("GET", "/chat/agent/access/status/")
    assert acc_resp.status_code == 200
    assert _json_body(acc_resp)["data"] == {
        "status": "unauthorized",
        "apply_url": "https://aidev.example.invalid/apply-agent",
        "reject_reason": "未加入智能体使用者组",
    }
    apply_resp = _dispatch("POST", "/chat/agent/access/apply/", data={"reason": "日常值班"})
    assert _json_body(apply_resp)["data"] == {"apply_url": "https://aidev.example.invalid/apply-agent"}
    monkeypatch.setattr(django_settings, "AI_WHALE_CHAT_GROUP_ENABLED", True, raising=False)
    monkeypatch.setattr(django_settings, "AI_WHALE_CHAT_GROUP_STAFF", "oncall_alpha", raising=False)
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "create_chat_group",
        lambda **kw: {"result": True, "data": {"group_id": "grp-100", "task_status": "SUCCESS", "sent": kw["json"]}},
        raising=False,
    )
    grp_resp = _dispatch(
        "POST",
        "/chat/chat_group/",
        data={
            "session_code": s_code,
            "messages": [
                {"role": "system", "content": "INTERNAL"},
                {"role": "user", "content": "协助看下延迟升高"},
            ],
        },
    )
    assert grp_resp.status_code == 200
    grp_data = _json_body(grp_resp)["data"]
    assert grp_data["group_id"] == "grp-100"
    assert grp_data["sent"]["users"] == ["oncall_alpha", "demo-user"]
    assert len(grp_data["sent"]["messages"]) == 1


def _parse_sse_events(raw_sse: str) -> list[dict]:
    out = []
    for line in raw_sse.splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload and payload != "[DONE]":
            out.append(json.loads(payload))
    return out


def _setup_mock_hitl_session(
    monkeypatch, *, endpoint: str, session_code: str, transcript: list[dict], create_override=None
):
    monkeypatch.setattr(django_settings, "AIDEV_AGENT_LLM_GW_ENDPOINT", endpoint, raising=False)
    monkeypatch.setattr(django_settings, "AI_AGENT_INLINE_OBSERVABILITY_TOOLS_ENABLED", False, raising=False)
    monkeypatch.setattr(django_settings, "AI_WHALE_GENERATIVE_UI_ENABLED", False, raising=False)

    next_row_id = 5000

    def _default_create(**kw):
        nonlocal next_row_id
        payload = dict(kw.get("json") or kw.get("params") or {})
        if create_override is not None:
            override_res = create_override(payload)
            if override_res is not ...:
                return override_res
        next_row_id += 1
        row = {"id": next_row_id, **payload}
        transcript.append(row)
        return {"result": True, "data": row}

    def _update_content(**kw):
        cid = kw["path_params"]["id"]
        body = kw["json"]
        for idx, r in enumerate(transcript):
            if str(r.get("id")) == str(cid):
                transcript[idx] = {**r, **body}
        return {"result": True, "data": {"id": cid}}

    monkeypatch.setattr(
        resources.aidev_interface,
        "retrieve_owned_chat_session",
        lambda code, username, **_kw: {
            "result": True,
            "data": {"session_code": code, "created_by": username, "tenant_id": "default"},
        },
    )
    monkeypatch.setattr(
        resources.aidev_interface,
        "iter_chat_session_contents",
        lambda *_a, **_kw: iter(list(transcript)),
    )
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "create_chat_session_content",
        _default_create,
        raising=False,
    )
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "update_chat_session_content",
        _update_content,
        raising=False,
    )
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "get_chat_session_context",
        lambda **_kw: {"result": True, "data": list(transcript)},
        raising=False,
    )
    monkeypatch.setattr(
        resources.aidev_interface.api_client.api,
        "retrieve_agent_config",
        lambda **_kw: {
            "result": True,
            "data": {
                "agent_code": "demo-agent",
                "agent_name": "监控助手",
                "prompt_setting": {"llm_code": "m-demo", "content": [], "non_thinking_llm": ""},
                "non_thinking_llm": "",
                "intent_recognition": {},
                "knowledgebase_settings": {"knowledgebases": []},
                "conversation_settings": {"commands": [], "opening_remark": ""},
                "related_tools": [],
                "related_skills": [],
                "mcp_server_config": {"mcpServers": {}},
            },
        },
        raising=False,
    )
    from ai_whale.mcp import sessions

    monkeypatch.setattr(sessions, "authorize_business_id", lambda *_a, **_kw: None)


@pytest.mark.parametrize(
    "failure_mode",
    ["write_exception", "result_false", "missing_id", "dropped_builtin", "cache_failure"],
)
def test_monitor_hitl_interrupt_persistence_and_cache_failure_emit_run_error(monkeypatch, failure_mode):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HitlAndArtifactMockGateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_address[1]}/v1"
        s_code = "monitor-2-" + "8" * 32
        transcript: list[dict] = []

        def _inject_interrupt_write_failure(payload: dict):
            if payload.get("role") != "interrupt":
                return ...
            if failure_mode == "write_exception":
                raise RuntimeError("simulated session-content timeout")
            if failure_mode == "result_false":
                return {"result": False, "message": "platform rejected interrupt write", "data": None}
            if failure_mode == "missing_id":
                return {"result": True, "data": {"role": "interrupt"}}
            if failure_mode == "dropped_builtin":
                return {
                    "result": True,
                    "data": {
                        "id": 9999,
                        "role": "interrupt",
                        "content": payload.get("content", ""),
                        "property": {"builtin_property": {}},
                    },
                }
            return ...

        _setup_mock_hitl_session(
            monkeypatch,
            endpoint=endpoint,
            session_code=s_code,
            transcript=transcript,
            create_override=_inject_interrupt_write_failure,
        )

        if failure_mode == "cache_failure":
            store = get_interrupt_store()
            monkeypatch.setattr(
                store,
                "save",
                lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("simulated cache write failure")),
            )

        post_u = _dispatch(
            "POST",
            "/chat/session_content/",
            data={"session_code": s_code, "role": "user", "content": "请排查（需要反问）"},
        )
        assert post_u.status_code == 200

        cmpl = _dispatch(
            "POST",
            "/chat/chat_completion/",
            data={"session_code": s_code, "execute_kwargs": {"stream": True}},
        )
        stream_text = b"".join(c.encode("utf-8") if isinstance(c, str) else c for c in cmpl.streaming_content).decode(
            "utf-8"
        )
        events = _parse_sse_events(stream_text)

        # Client must NEVER receive a recoverable interrupt outcome when persistence or cache is unconfirmed.
        assert any(e.get("type") == "RUN_ERROR" for e in events)
        assert not any(
            e.get("type") == "RUN_FINISHED" and (e.get("outcome") or {}).get("type") == "interrupt" for e in events
        )

        i_key = interrupt_scope_key(username="demo-user", session_code=s_code, tenant_id="default")
        if failure_mode != "cache_failure":
            assert get_interrupt_store().get(i_key) is None
        else:
            # Pre-write cache failure leaves zero dangling pending interrupt row and closes turn with error row.
            assert not any(r.get("role") == "interrupt" for r in transcript)
            assert any(r.get("role") == "assistant" and r.get("status") == "error" for r in transcript)
    finally:
        server.shutdown()


def test_monitor_hitl_resume_preclaims_lock_and_recovers_failed_continuation_once(monkeypatch):
    from hermes_core.whale import InterruptRecord, build_persisted_interrupt_session_content

    from ai_agent.services.agui import ChatRun

    llm_calls = 0

    class _CountingGateway(BaseHTTPRequestHandler):
        def do_POST(self):
            nonlocal llm_calls
            length = int(self.headers.get("Content-Length", "0"))
            req_body = json.loads(self.rfile.read(length) or b"{}")
            if req_body.get("stream"):
                llm_calls += 1
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.end_headers()
            chunks = [
                {
                    "id": "cmpl-r",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": "m-demo",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": "审批工具续答完成"},
                            "finish_reason": None,
                        }
                    ],
                },
                {
                    "id": "cmpl-r",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": "m-demo",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                },
            ]
            for ch in chunks:
                self.wfile.write(f"data: {json.dumps(ch, ensure_ascii=False)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _CountingGateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_address[1]}/v1"
        s_code = "monitor-2-" + "9" * 32
        transcript: list[dict] = []
        _setup_mock_hitl_session(monkeypatch, endpoint=endpoint, session_code=s_code, transcript=transcript)

        tool_executions = 0

        def _approved_handler(target: str) -> dict:
            nonlocal tool_executions
            tool_executions += 1
            return {"status": "restarted", "target": target}

        monkeypatch.setattr(
            django_settings,
            "AI_WHALE_APPROVAL_TOOL_HANDLERS",
            {"restart_worker": _approved_handler},
            raising=False,
        )

        # Seed initial user message + pending approved tool_approval interrupt row & store state.
        post_u = _dispatch(
            "POST",
            "/chat/session_content/",
            data={"session_code": s_code, "role": "user", "content": "请重启异常实例"},
        )
        assert post_u.status_code == 200
        turn_id = transcript[-1]["property"]["turn_id"]
        # Close the web-pending reservation left by CreateChatSessionContentResource to simulate end of Turn 1.
        ChatRun(s_code, "demo-user", user_message=transcript[-1]).close()

        rec = InterruptRecord(
            interrupt_id="appr-retry-1",
            kind="tool_approval",
            tool_call_id="call-appr-1",
            message_id="msg-appr-1",
            turn_id=turn_id,
            tool_name="restart_worker",
            tool_args={"target": "worker-a"},
            approval_status="approved",
            expires_at=int(time.time()) + 600,
        )
        int_row_payload = build_persisted_interrupt_session_content(rec, session_code=s_code)
        int_row_payload["property"]["turn_id"] = turn_id
        created_int = resources.aidev_interface.api_client.api.create_chat_session_content(json=int_row_payload)
        rec.content_id = created_int["data"]["id"]
        i_key = interrupt_scope_key(username="demo-user", session_code=s_code, tenant_id="default")
        get_interrupt_store().save(i_key, rec)

        resume_req = {
            "session_code": s_code,
            "execute_kwargs": {"stream": True, "resume": {"interrupt_id": "appr-retry-1", "status": "resolved"}},
        }

        # 1. Active ChatRun lock blocks BEFORE settlement: approved tool must NOT execute.
        active_lock = ChatRun(s_code, "demo-user")
        try:
            locked_resp = _dispatch("POST", "/chat/chat_completion/", data=resume_req)
            assert locked_resp.status_code == 400
            assert "正在执行的请求" in str(locked_resp.data)
            assert tool_executions == 0
            assert get_interrupt_store().get(i_key, "appr-retry-1").state == "pending"
        finally:
            active_lock.close()

        # 2. Settlement succeeds (tool runs once), THEN prepare_history fails: lock & continuation roll back cleanly.
        orig_prepare = resources.agui_api.prepare_history
        fail_prepare_once = {"enabled": True}

        def _flaky_prepare(*args, **kwargs):
            if fail_prepare_once["enabled"]:
                fail_prepare_once["enabled"] = False
                raise ValueError("注入历史加载异常")
            return orig_prepare(*args, **kwargs)

        monkeypatch.setattr(resources.agui_api, "prepare_history", _flaky_prepare)
        failed_prep_resp = _dispatch("POST", "/chat/chat_completion/", data=resume_req)
        assert failed_prep_resp.status_code == 400
        assert tool_executions == 1
        assert llm_calls == 0
        assert not ChatRun.is_active(s_code, "demo-user")

        # 3. Retry after prepare_history failure, now inject create_chat_completion startup failure:
        #    tool must STILL not re-run and hidden-user must not duplicate.
        orig_create_cmpl = resources.aidev_interface.create_chat_completion
        fail_start_once = {"enabled": True}

        def _flaky_create_cmpl(*args, **kwargs):
            if fail_start_once["enabled"]:
                fail_start_once["enabled"] = False
                raise ValueError("注入续答启动异常")
            return orig_create_cmpl(*args, **kwargs)

        monkeypatch.setattr(resources.aidev_interface, "create_chat_completion", _flaky_create_cmpl)
        failed_start_resp = _dispatch("POST", "/chat/chat_completion/", data=resume_req)
        assert failed_start_resp.status_code == 400
        assert tool_executions == 1
        assert llm_calls == 0
        assert len([r for r in transcript if r.get("role") == "hidden-user"]) == 1
        assert not ChatRun.is_active(s_code, "demo-user")

        # 4. Third retry succeeds: runs LLM continuation ONCE without re-executing the approved tool!
        ok_resume = _dispatch("POST", "/chat/chat_completion/", data=resume_req)
        ok_text = b"".join(c.encode("utf-8") if isinstance(c, str) else c for c in ok_resume.streaming_content).decode(
            "utf-8"
        )
        ok_events = _parse_sse_events(ok_text)
        assert "审批工具续答完成" in ok_text
        assert any(e.get("type") == "ACTIVITY_SNAPSHOT" for e in ok_events)
        assert tool_executions == 1
        assert llm_calls == 1
        assert len([r for r in transcript if r.get("role") == "hidden-user"]) == 1

        # 5. Post-completion duplicate resume is an idempotent no-op: neither tool nor LLM runs again.
        dup_resume = _dispatch("POST", "/chat/chat_completion/", data=resume_req)
        dup_text = b"".join(
            c.encode("utf-8") if isinstance(c, str) else c for c in dup_resume.streaming_content
        ).decode("utf-8")
        dup_events = _parse_sse_events(dup_text)
        assert any(e.get("type") == "ACTIVITY_SNAPSHOT" for e in dup_events)
        assert "审批工具续答完成" not in dup_text
        assert tool_executions == 1
        assert llm_calls == 1
    finally:
        server.shutdown()

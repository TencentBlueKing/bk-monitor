"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is
distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and limitations under the License.
"""

import json
from io import BytesIO
from types import SimpleNamespace

import pytest
from opentelemetry.instrumentation.requests import RequestsInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF
from opentelemetry.trace import StatusCode
from requests import Response, Session
from requests.adapters import HTTPAdapter
from urllib3.response import HTTPResponse

from bkmonitor.trace.django import response_hook as django_response_hook
from bkmonitor.trace.requests import requests_response_hook
from bkmonitor.trace.utils import is_blueking_success, set_response_code


@pytest.mark.parametrize(
    ("code", "stream", "expected_status", "result"),
    [
        (0, False, StatusCode.OK, None),
        (91, False, StatusCode.ERROR, None),
        (91, True, StatusCode.UNSET, None),
        # 数据平台成功时 code 为 1500200，result 为 true
        ("1500200", False, StatusCode.OK, True),
        (0, False, StatusCode.ERROR, False),
        # AIDev 成功时 code 为 success，result 为 true
        ("success", False, StatusCode.OK, True),
    ],
)
def test_requests_span_enrichment(monkeypatch, code, stream, expected_status, result):
    body = {"code": code, "message": "fixture response", "errors": "fixture"}
    if result is not None:
        body["result"] = result

    def send(adapter, request, **kwargs):
        raw = HTTPResponse(
            body=BytesIO(json.dumps(body).encode()),
            headers={"x-bkapi-request-id": "fixture-request-id"},
            status=200,
            preload_content=False,
        )
        return adapter.build_response(request, raw)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = RequestsInstrumentor()
    instrumentor.instrument(tracer_provider=provider, response_hook=requests_response_hook)
    try:
        with Session() as session:
            session.trust_env = False
            with session.post(
                "https://api.example.com",
                json={"metric": "fixture"},
                headers={"x-bkapi-authorization": '{"bk_username": "fixture-user", "bk_app_secret": "fixture-secret"}'},
                stream=stream,
            ) as response:
                assert response._content_consumed == (not stream)
                assert response.json()["code"] == code
        (span,) = exporter.get_finished_spans()
        assert span.status.status_code == expected_status
        assert "fixture-secret" not in str(span.attributes)
        if stream:
            assert "http.response.code" not in span.attributes
        else:
            code_key, other_key = "http.response.code", "http.response.code_text"
            if code == "success":
                code_key, other_key = other_key, code_key
            assert str(span.attributes[code_key]) == str(int(code) if code_key == "http.response.code" else code)
            assert other_key not in span.attributes
            assert span.attributes["http.response.message"] == "fixture response"
            assert span.attributes["http.response.errors"] == "fixture"
            assert span.attributes["request_id"] == "fixture-request-id"
            assert span.attributes["user.username"] == "fixture-user"
            assert json.loads(span.attributes["request.body"]) == {"metric": "fixture"}
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


JSON_HEADERS = {"Content-Type": "application/json", "x-bkapi-request-id": "fixture-request-id"}


def send_request(monkeypatch, status, content, *, headers=None, stream=False, sampler=None, after=None):
    """经 Session 与 RequestsInstrumentor 发一次请求，返回导出的 span 和响应；after(response) 在响应关闭前调用"""

    def send(adapter, request, **kwargs):
        raw = HTTPResponse(body=BytesIO(content), headers=headers or {}, status=status, preload_content=False)
        return adapter.build_response(request, raw)

    monkeypatch.setattr(HTTPAdapter, "send", send)
    exporter = InMemorySpanExporter()
    provider = TracerProvider(sampler=sampler)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = RequestsInstrumentor()
    instrumentor.instrument(tracer_provider=provider, response_hook=requests_response_hook)
    try:
        with Session() as session:
            session.trust_env = False
            with session.post(
                "https://api.example.com",
                json={"metric": "fixture"},
                headers={"x-bkapi-authorization": '{"bk_username": "fixture-user", "bk_app_secret": "fixture-secret"}'},
                stream=stream,
            ) as response:
                if after:
                    after(response)
        return exporter.get_finished_spans(), response
    finally:
        instrumentor.uninstrument()
        provider.shutdown()


@pytest.fixture
def body_reads(monkeypatch):
    """记录对 Response.json() 和 Response.text 的调用"""
    reads = []
    original_json = Response.json
    original_text = Response.text

    def json_spy(self, **kwargs):
        reads.append(("json", self.status_code))
        return original_json(self, **kwargs)

    def text_spy(self):
        reads.append(("text", self.status_code))
        return original_text.fget(self)

    monkeypatch.setattr(Response, "json", json_spy)
    monkeypatch.setattr(Response, "text", property(text_spy))
    return reads


def test_http_error_records_blueking_error(monkeypatch):
    body = {"result": False, "code": 1640001, "message": "app is not allowed", "data": None}
    (span,), _ = send_request(monkeypatch, 400, json.dumps(body).encode(), headers=JSON_HEADERS)

    assert span.status.status_code == StatusCode.ERROR
    assert span.status.description == "HTTP 400 1640001 app is not allowed"
    assert span.attributes["http.status_code"] == 400
    assert span.attributes["http.response.code"] == 1640001
    assert span.attributes["http.response.message"] == "app is not allowed"
    assert span.attributes["request_id"] == "fixture-request-id"
    assert span.attributes["user.username"] == "fixture-user"
    # 只验证失败时也记录了请求体；请求体的编码方式沿用原有逻辑，与本用例无关
    assert "metric" in span.attributes["request.body"]
    assert "http.response.body_excerpt" not in span.attributes
    assert "fixture-secret" not in str(span.attributes)


@pytest.mark.parametrize(
    ("status", "body", "code", "message", "description"),
    [
        # OpenAI 兼容接口
        (
            404,
            {"error": {"message": "model not found", "type": "invalid_request_error", "code": "model_not_found"}},
            "model_not_found",
            "model not found",
            "HTTP 404 model_not_found model not found",
        ),
        (
            429,
            {"error": {"message": "rate limited", "type": "rate_limit_error", "code": None}},
            "rate_limit_error",
            "rate limited",
            "HTTP 429 rate_limit_error rate limited",
        ),
        (401, {"error": "unauthorized"}, None, "unauthorized", "HTTP 401 unauthorized"),
    ],
)
def test_http_error_records_other_error_shapes(monkeypatch, status, body, code, message, description):
    (span,), _ = send_request(monkeypatch, status, json.dumps(body).encode(), headers=JSON_HEADERS)

    assert span.status.status_code == StatusCode.ERROR
    assert span.status.description == description
    # 非数字的错误码不能写进整数类型的 http.response.code，否则整条 span 被 trace 存储拒收
    assert "http.response.code" not in span.attributes
    assert span.attributes.get("http.response.code_text") == code
    assert span.attributes["http.response.message"] == message
    assert "http.response.body_excerpt" not in span.attributes


# 一个小于、一个大于 64 KiB 的解析上限：非 JSON 类型的失败响应不论大小都不解析
@pytest.mark.parametrize("filler", [5000, 70000])
def test_http_error_with_non_json_body_records_bounded_excerpt(monkeypatch, body_reads, filler):
    page = "<html><body><h1>502 Bad Gateway</h1>" + "x" * filler + "</body></html>"
    (span,), _ = send_request(monkeypatch, 502, page.encode(), headers={"Content-Type": "text/html; charset=utf-8"})

    assert body_reads == []
    assert span.status.status_code == StatusCode.ERROR
    assert span.status.description == "HTTP 502"
    assert span.attributes["http.response.body_excerpt"] == page[:512]
    assert "http.response.message" not in span.attributes
    assert "http.response.code" not in span.attributes


def test_http_error_with_oversized_json_is_not_parsed(monkeypatch, body_reads):
    content = json.dumps({"code": 500, "message": "fixture message", "data": "d" * 70000}).encode()
    (span,), _ = send_request(monkeypatch, 500, content, headers=JSON_HEADERS)

    assert body_reads == []
    assert span.status.description == "HTTP 500"
    assert span.attributes["http.response.body_excerpt"] == content.decode()[:512]
    assert "http.response.message" not in span.attributes


def test_small_json_error_without_content_type_is_parsed(monkeypatch, body_reads):
    body = {"code": 1640001, "message": "app is not allowed"}
    (span,), _ = send_request(monkeypatch, 400, json.dumps(body).encode(), headers={})

    assert ("json", 400) in body_reads
    assert span.status.description == "HTTP 400 1640001 app is not allowed"
    assert span.attributes["http.response.code"] == 1640001
    assert span.attributes["http.response.message"] == "app is not allowed"


@pytest.mark.parametrize(
    ("content_type", "content", "excerpt"),
    [
        ("text/plain; charset=gbk", "服务暂时不可用".encode("gbk"), "服务暂时不可用"),
        ("text/plain; charset=no-such-codec", b"bad \xff\xfe body", "bad �� body"),
        # Python 有这三种编码，但不支持 errors="replace"，解码直接抛 UnicodeError
        ("text/html; charset=undefined", "网关错误".encode(), "网关错误"),
        ("text/html; charset=idna", "网关错误".encode(), "网关错误"),
        ("text/html; charset=punycode", "网关错误".encode(), "网关错误"),
    ],
)
def test_http_error_excerpt_decodes_declared_encoding(monkeypatch, body_reads, content_type, content, excerpt):
    (span,), response = send_request(monkeypatch, 503, content, headers={"Content-Type": content_type})

    # 埋点解不了响应体时，调用方仍要拿到原响应
    assert (response.status_code, response.content) == (503, content)
    assert body_reads == []
    assert span.status.description == "HTTP 503"
    assert span.attributes["http.response.body_excerpt"] == excerpt


def test_http_error_with_unrecognized_json_records_excerpt(monkeypatch):
    content = json.dumps({"detail": "permission denied"}).encode()
    (span,), _ = send_request(monkeypatch, 403, content, headers=JSON_HEADERS)

    assert span.status.description == "HTTP 403"
    assert span.attributes["http.response.body_excerpt"] == content.decode()


def test_http_error_masks_sensitive_values(monkeypatch):
    body = {
        "code": 401,
        "message": 'invalid bk_token=fixture-v1; "access_token": "fixture-v2", Authorization: Bearer fixture-v3',
        "errors": (
            "password=fixture-v4&api_key=fixture-v5, app_secret: fixture-v6, bk_ticket=fixture-v7\nCookie: fixture-v8"
        ),
    }
    (span,), _ = send_request(monkeypatch, 401, json.dumps(body).encode(), headers=JSON_HEADERS)

    recorded = str(span.attributes) + span.status.description
    for index in range(1, 9):
        assert f"fixture-v{index}" not in recorded
    assert span.attributes["http.response.message"].startswith("invalid bk_token=******;")
    assert "HTTP 401 401 invalid bk_token=******;" in span.status.description


def test_http_error_truncates_long_text(monkeypatch):
    body = {"code": 500, "message": "m" * 5000, "errors": "e" * 5000}
    (span,), _ = send_request(monkeypatch, 500, json.dumps(body).encode(), headers=JSON_HEADERS)

    assert span.attributes["http.response.message"] == "m" * 1024
    assert span.attributes["http.response.errors"] == "e" * 1024
    assert span.status.description == ("HTTP 500 500 " + "m" * 1024)[:256]


def test_success_response_truncates_long_text(monkeypatch):
    body = {"result": False, "code": 91, "message": "m" * 5000, "errors": "e" * 5000}
    (span,), _ = send_request(monkeypatch, 200, json.dumps(body).encode(), headers=JSON_HEADERS)

    assert span.status.status_code == StatusCode.ERROR
    assert span.attributes["http.response.code"] == 91
    assert span.attributes["http.response.message"] == "m" * 1024
    assert span.attributes["http.response.errors"] == "e" * 1024


# 错误信息在 emoji 中间被截断时，JSON 里只剩半个代理对
HALF_EMOJI = {"code": "bad\ud83d", "message": "模型调用失败\ud83d", "errors": ["\ud83d"]}


@pytest.mark.parametrize("status", [200, 500])
def test_unencodable_text_does_not_break_span_export(monkeypatch, status):
    (span,), _ = send_request(monkeypatch, status, json.dumps(HALF_EMOJI).encode(), headers=JSON_HEADERS)

    assert_exportable(span)
    assert span.attributes["http.response.code_text"] == "bad?"
    assert span.attributes["http.response.message"] == "模型调用失败?"


def assert_exportable(span):
    """OTLP 按 UTF-8 编码所有文本：属性编码不了会被丢掉，状态描述编码不了时同一批 span 都发不出去"""
    texts = [span.status.description or ""]
    for attributes in (span.attributes, *(event.attributes for event in span.events)):
        texts.extend(value for value in attributes.values() if isinstance(value, str))
    for text in texts:
        text.encode("utf-8")


def test_http_error_is_not_marked_ok_by_business_result(monkeypatch):
    body = {"result": True, "code": 0, "message": "fixture response"}
    (span,), _ = send_request(monkeypatch, 400, json.dumps(body).encode(), headers=JSON_HEADERS)

    assert span.status.status_code == StatusCode.ERROR
    assert span.status.description == "HTTP 400 0 fixture response"


def test_streamed_http_error_does_not_read_body(monkeypatch):
    body = {"code": 1640001, "message": "app is not allowed"}
    seen = {}

    def after(response):
        seen["consumed"] = response._content_consumed
        seen["json"] = response.json()

    (span,), _ = send_request(
        monkeypatch, 400, json.dumps(body).encode(), headers=JSON_HEADERS, stream=True, after=after
    )

    assert seen == {"consumed": False, "json": body}
    assert span.status.status_code == StatusCode.ERROR
    assert span.status.description == "HTTP 400"
    assert span.attributes["request_id"] == "fixture-request-id"
    assert "http.response.message" not in span.attributes


@pytest.mark.parametrize("status", [200, 400])
def test_unsampled_span_does_not_parse_response(monkeypatch, body_reads, status):
    content = json.dumps({"code": 0, "message": "fixture response"}).encode()
    spans, _ = send_request(monkeypatch, status, content, headers=JSON_HEADERS, sampler=ALWAYS_OFF)

    assert spans == ()
    assert body_reads == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"result": True, "code": 200}, True),
        ({"result": True, "code": "1500200"}, True),
        ({"result": False, "code": 0}, False),
        ({"code": 0}, True),
        ({"code": "00"}, True),
        ({"code": 200}, True),
        ({"code": 91}, False),
        ({"result": "true", "code": 91}, False),
        ({}, True),
    ],
)
def test_is_blueking_success(body, expected):
    assert is_blueking_success(body) is expected


# trace 存储里 http.response.code 是 64 位整数，期望值按「能否不丢信息地按整数写入」给出
@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (0, {"http.response.code": 0}),
        (1302100, {"http.response.code": 1302100}),
        (-1, {"http.response.code": -1}),
        ("1500200", {"http.response.code": 1500200}),
        ("00", {"http.response.code": 0}),
        ("success", {"http.response.code_text": "success"}),
        # 布尔、小数和超出 64 位范围的整数，按整数写入会丢信息或写不进
        (True, {"http.response.code_text": "True"}),
        ("4.04", {"http.response.code_text": "4.04"}),
        (10**20, {"http.response.code_text": "100000000000000000000"}),
        ("x" * 200, {"http.response.code_text": "x" * 128}),
        ("", {}),
        (None, {}),
    ],
)
def test_set_response_code(code, expected):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer(__name__).start_as_current_span("fixture") as span:
        set_response_code(span, code)
    (finished,) = exporter.get_finished_spans()
    assert dict(finished.attributes) == expected


def test_django_response_hook_keeps_span_exportable():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer(__name__).start_as_current_span("fixture") as span:
        django_response_hook(span, SimpleNamespace(user=None), SimpleNamespace(data={"result": False, **HALF_EMOJI}))
    (finished,) = exporter.get_finished_spans()
    assert_exportable(finished)
    assert finished.attributes["http.response.message"] == "模型调用失败?"
    assert finished.events[0].attributes["exception.message"]


def test_django_response_hook_records_text_code():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    response = SimpleNamespace(data={"result": True, "code": "success", "message": "OK"})
    with provider.get_tracer(__name__).start_as_current_span("fixture") as span:
        django_response_hook(span, SimpleNamespace(user=None), response)
    (finished,) = exporter.get_finished_spans()
    assert finished.attributes["http.response.code_text"] == "success"
    assert "http.response.code" not in finished.attributes
    assert finished.status.status_code == StatusCode.OK

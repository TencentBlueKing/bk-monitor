"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
import re
from typing import Any

from opentelemetry.trace import Span, Status, StatusCode
from requests import PreparedRequest, Response

from bkmonitor.trace.utils import MAX_PARAMS_SIZE, encodable, is_blueking_success, jsonify, set_response_code

# 写入 span 的响应文本上限（字符）：错误信息、errors 各 1024，非 JSON 响应体摘录 512，
# 状态描述 256（完整错误信息在 http.response.message），错误码 128
MAX_RESPONSE_TEXT_SIZE = 1024
MAX_BODY_EXCERPT_SIZE = 512
MAX_STATUS_DESCRIPTION_SIZE = 256
MAX_RESPONSE_CODE_SIZE = 128
# 摘录只解码响应体开头这么多字节（UTF-8 每个字符最多 4 字节），不对整个响应体解码或做编码探测
MAX_BODY_EXCERPT_BYTES = MAX_BODY_EXCERPT_SIZE * 4
# HTTP 失败响应只在不超过这个字节数时按 JSON 解析：蓝鲸、API 网关和 OpenAI 兼容接口的错误信封都只有几百字节，
# 更大的失败响应（如网关错误页、整页报错）只取摘录，埋点不为它整包解码
MAX_ERROR_JSON_PARSE_BYTES = 64 * 1024

# 敏感字段后面的值替换为 ******，如 token=xxx、"password": "xxx"、Authorization: Bearer xxx
SENSITIVE_VALUE_PATTERN = re.compile(
    r"(?i)(password|secret|token|authorization|api[_-]?key|access[_-]?key|bk_ticket|cookie)"
    r"([\"']?\s*[:=]\s*[\"']?)([^,\n;}&]+)"
)


def mask_and_truncate(value: Any, limit: int) -> str:
    """脱敏后截断到 limit 个字符，结果一定能编码成 UTF-8；先截到 2 倍长度，避免超长文本整段做正则替换。"""
    if value is None:
        return ""
    text = encodable(str(value)[: limit * 2])
    return SENSITIVE_VALUE_PATTERN.sub(r"\1\2******", text)[:limit]


def requests_response_hook(span: Span, request: PreparedRequest, response: Response) -> None:
    """将 requests 的请求和返回中的有用信息记录在 span 中"""
    # Response 的布尔值等于 response.ok，状态码 >= 400 时为假，判空只能用 is None。
    # 未采样的 span 不记录属性，不必解析响应体。
    if response is None or not span.is_recording():
        return

    request_id = response.headers.get("x-bkapi-request-id") or response.headers.get("x-request-id")
    if request_id:
        span.set_attribute("request_id", request_id)

    failed = (response.status_code or 0) >= 400
    # 非流式请求的响应体已由 Session.send 读取。埋点不能提前读取流式响应。
    if not response._content_consumed:
        if failed:
            span.set_status(Status(StatusCode.ERROR, f"HTTP {response.status_code}"))
        return

    if failed:
        json_result = parse_json(response) if is_small_json_candidate(response) else None
        record_failed_response(span, response, json_result)
    else:
        json_result = parse_json(response)
        if not isinstance(json_result, dict):
            return
        record_blueking_result(span, json_result)

    if not request_id and isinstance(json_result, dict) and json_result.get("request_id"):
        span.set_attribute("request_id", json_result["request_id"])

    record_request(span, request, response)


def parse_json(response: Response) -> Any:
    try:
        return response.json()
    except Exception:  # pylint: disable=broad-except # noqa
        return None


def is_small_json_candidate(response: Response) -> bool:
    """失败响应是否值得按 JSON 解析：类型头声明了 JSON 或没有类型头，且不超过解析上限"""
    content_type = response.headers.get("Content-Type", "").lower()
    if content_type and "json" not in content_type:
        return False
    return len(response.content or b"") <= MAX_ERROR_JSON_PARSE_BYTES


def record_blueking_result(span: Span, json_result: dict) -> None:
    """HTTP 成功时按蓝鲸接口的 result/code 判定业务成败"""
    errors = mask_and_truncate(json_result.get("errors", ""), MAX_RESPONSE_TEXT_SIZE)
    if errors:
        span.set_attribute("http.response.errors", errors)

    if is_blueking_success(json_result):
        span.set_status(Status(StatusCode.OK))
    else:
        span.set_status(Status(StatusCode.ERROR))

    set_response_code(span, json_result.get("code", 0))
    span.set_attribute(
        "http.response.message", mask_and_truncate(json_result.get("message", ""), MAX_RESPONSE_TEXT_SIZE)
    )


def get_error_code_and_message(json_result: dict) -> tuple[Any, Any]:
    """从失败响应中取错误码和错误信息：蓝鲸/API 网关 {code, message}，OpenAI 兼容 {error: {code, type, message}}，
    以及 {error: "..."}"""
    code, message = json_result.get("code"), json_result.get("message")
    error = json_result.get("error")
    if isinstance(error, dict):
        if code is None:
            code = error.get("code") or error.get("type")
        message = message or error.get("message")
    elif error and not message:
        message = error
    return code, message


def record_failed_response(span: Span, response: Response, json_result: Any) -> None:
    """HTTP 状态码 >= 400：记录错误码和错误信息，状态始终为 ERROR，不按响应体里的业务 result 改成 OK"""
    code, message = get_error_code_and_message(json_result) if isinstance(json_result, dict) else (None, None)
    if code is not None and not isinstance(code, int | float):
        code = mask_and_truncate(code, MAX_RESPONSE_CODE_SIZE)
    message = mask_and_truncate(message, MAX_RESPONSE_TEXT_SIZE)

    set_response_code(span, code)
    if message:
        span.set_attribute("http.response.message", message)
    else:
        # 非 JSON 或认不出错误信息的响应（如网关返回的 HTML 错误页），只保留响应体开头一段
        excerpt = mask_and_truncate(get_body_head(response), MAX_BODY_EXCERPT_SIZE)
        if excerpt:
            span.set_attribute("http.response.body_excerpt", excerpt)

    if isinstance(json_result, dict):
        errors = mask_and_truncate(json_result.get("errors"), MAX_RESPONSE_TEXT_SIZE)
        if errors:
            span.set_attribute("http.response.errors", errors)

    description = " ".join(
        str(part) for part in (f"HTTP {response.status_code}", code, message) if part not in (None, "")
    )
    span.set_status(Status(StatusCode.ERROR, description[:MAX_STATUS_DESCRIPTION_SIZE]))


def get_body_head(response: Response) -> str:
    """只解码响应体开头的一段字节，不经 response.text，不对整个响应体解码或做编码探测；声明的编码不存在或解不了时按 UTF-8"""
    head = (response.content or b"")[:MAX_BODY_EXCERPT_BYTES]
    try:
        return head.decode(response.encoding or "utf-8", errors="replace").strip()
    except (LookupError, UnicodeError):  # undefined、idna、punycode 不支持 errors="replace"
        return head.decode("utf-8", errors="replace").strip()


def record_request(span: Span, request: PreparedRequest, response: Response) -> None:
    """记录请求用户和请求体"""
    # 重定向时使用实际产生该响应的请求。
    req = response.request or request
    body = req.body

    try:
        authorization = json.loads(req.headers.get("x-bkapi-authorization") or "{}")
    except (TypeError, ValueError):
        try:
            authorization = json.loads(body) if body else {}
        except (TypeError, ValueError):
            authorization = {}

    username = authorization.get("bk_username") if isinstance(authorization, dict) else None
    if username:
        span.set_attribute("user.username", username)

    span.set_attribute("request.body", jsonify(body)[:MAX_PARAMS_SIZE])

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging

import six
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from bkmonitor.utils.common_utils import failed
from kernel_api.metric_collector_errors import CONFIGMAP_WRITE_ERRORS

logger = logging.getLogger(__name__)


IGNORE_EXCEPTIONS = (ValidationError,)


def api_exception_handler(exc, context):
    """
    针对CustomException返回的错误进行特殊处理，增加了传递数据的特性
    """
    from core.errors.recording_rule import RecordingRulePreviewError

    # 有些预期内的错误， 比如ValidationError， 不需要记录日志
    if not isinstance(exc, IGNORE_EXCEPTIONS):
        logger.exception(exc)

    json_data = failed(six.text_type(exc))
    code = getattr(exc, "code", 500)
    if hasattr(exc, "detail"):
        # drf exc
        json_data["detail"] = exc.detail
        code = getattr(exc, "status_code", code)

    # 透传 CustomException 的结构化字段 error_code/next_actions（failed() 默认清空 data）。
    # 只放行这两个自有键，不整体透出 exc.data——BKAPIError 等会把上游原始响应体塞进 data，
    # 整体透出会让所有 API 角色端点泄露内部信息。
    exc_data = getattr(exc, "data", None)
    if isinstance(exc_data, dict):
        structured = {key: exc_data[key] for key in ("error_code", "next_actions") if key in exc_data}
        if structured:
            json_data["data"] = structured
    if isinstance(exc, RecordingRulePreviewError):
        # 只透传本地预解析构造的错误条目，不放开其他异常的上游原始 data。
        json_data["data"] = {"errors": exc.data["errors"]}
    if isinstance(exc, CONFIGMAP_WRITE_ERRORS):
        json_data["data"] = exc.data

    json_data["code"] = code
    json_data.pop("msg", None)

    response = Response(json_data, content_type="application/json")
    request = context.get("request") if isinstance(context, dict) else None
    raw_request = getattr(request, "_request", request)
    if raw_request is not None and getattr(raw_request, "unified_mcp_operation", ""):
        # DRF Request 只是 Django request 的包装；状态必须写回原请求，外层 Middleware 才能读取。
        # 只传递整数结果码，不复制异常或响应正文。
        raw_request.unified_mcp_response_failed = True
        if type(code) is int:
            raw_request.unified_mcp_result_code = code
    return response

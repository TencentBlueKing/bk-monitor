"""Single error contract for Whale MCP, including responses issued before DRF dispatch."""

from secrets import token_hex

from django.http import JsonResponse
from rest_framework.response import Response

from bkmonitor.utils.request import get_mcp_trace_id


def whale_error(request, status, error_code, message, *, data=None, retry_after=None, drf=False):
    request = getattr(request, "_request", request)
    if request is not None:
        request.unified_mcp_response_failed = True
        request.unified_mcp_result_code = status
    payload = {
        "result": False,
        "code": status,
        "message": message,
        "data": {**(data or {}), "error_code": error_code},
        "trace_id": get_mcp_trace_id(request) or token_hex(16),
    }
    response = (Response if drf else JsonResponse)(payload, status=status)
    if status in (429, 503):
        response["Retry-After"] = str(max(1, int(retry_after or 5)))
    return response

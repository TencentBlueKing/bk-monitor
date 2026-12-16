import json
import re

from django.conf import settings
from django.utils.deprecation import MiddlewareMixin
from rest_framework.response import Response

from bkm_space.utils import inject_space_field


_PATTERN_GROUP_PATH = re.compile(
    r"/api/v1/pattern/[^/]+/(?:remark|update_remark|delete_remark|owner|pattern_strategy)/?$"
)


class ParamInjectMiddleware(MiddlewareMixin):
    """
    空间参数注入器
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.inject_request_enabled = getattr(settings, "BKM_SPACE_INJECT_REQUEST_ENABLED", True)
        self.inject_request_excluded_paths = frozenset(getattr(settings, "BKM_SPACE_INJECT_REQUEST_EXCLUDED_PATHS", ()))
        self.inject_response_enabled = getattr(settings, "BKM_SPACE_INJECT_RESPONSE_ENABLED", False)

    def process_request(self, request, **kwargs):
        if not self.inject_request_enabled or request.path_info in self.inject_request_excluded_paths:
            return

        request.GET = inject_space_field(request.GET.copy())
        request.POST = inject_space_field(request.POST.copy())

        if request.content_type == "application/json":
            try:
                body = json.loads(request.body)
                # 备注、负责人和告警策略的 groups 是原始日志维度，字段名即使是 bk_biz_id 也不代表请求空间。
                if _PATTERN_GROUP_PATH.search(request.path_info):
                    body = inject_space_field(body, max_depth=0)
                else:
                    body = inject_space_field(body)
                request._body = json.dumps(body).encode("utf-8")
            except Exception:
                pass

    def process_response(self, request, response):
        if not self.inject_response_enabled:
            return response

        if isinstance(response, Response):
            try:
                content = json.loads(request.content)
                request.content = json.dumps(inject_space_field(content)).encode("utf-8")
            except Exception:
                pass
        return response

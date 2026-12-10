"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.http import HttpRequest
from django.middleware.gzip import GZipMiddleware
from django.utils.cache import patch_vary_headers
from django.utils.text import compress_string
from werkzeug.http import parse_accept_header


class NegotiatedGZipMiddleware(GZipMiddleware):
    def __init__(self, get_response, *, methods=None):
        super().__init__(get_response)
        self.methods = methods

    def process_response(self, request, response):
        if self.methods is not None and request.method not in self.methods:
            return response

        patch_vary_headers(response, ("Accept-Encoding",))
        encodings = parse_accept_header(request.headers.get("Accept-Encoding"))
        identity_allowed = "identity" not in encodings or encodings["identity"] > 0
        if encodings.best_match(("gzip", "identity")) != "gzip":
            if not identity_allowed:
                response.status_code = 406
                response.content = b""
                response["Content-Length"] = "0"
            return response

        # Pass the negotiated encoding to Django's literal gzip check.
        gzip_request = HttpRequest()
        gzip_request.META["HTTP_ACCEPT_ENCODING"] = "gzip"
        response = super().process_response(gzip_request, response)
        if not identity_allowed and not response.has_header("Content-Encoding"):
            # Django may skip compression for short bodies or when gzip would increase their size.
            response.content = compress_string(response.content, max_random_bytes=self.max_random_bytes)
            response["Content-Length"] = str(len(response.content))
            response["Content-Encoding"] = "gzip"
            etag = response.get("ETag", "")
            if etag.startswith('"'):
                response["ETag"] = f"W/{etag}"
        return response

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from types import SimpleNamespace
from unittest import mock

import pytest
from rest_framework import serializers

from core.drf_resource.contrib import exception as fault_tolerant
from core.drf_resource.contrib.exception import FaultTolerantResource

DEFAULT = {"list": []}


class BackendFailedResource(FaultTolerantResource):
    DEFAULT_RESPONSE_DATA = DEFAULT

    class RequestSerializer(serializers.Serializer):
        value = serializers.IntegerField()

    def perform_request(self, validated_request_data):
        raise ValueError("backend failed")


class EarlyDefaultResource(BackendFailedResource):
    @classmethod
    def is_return_default_early(cls, validated_request_data):
        return True


def _request(headers=None):
    return SimpleNamespace(META=dict(headers or {}))


def _run(resource_cls, request, data=None):
    with mock.patch.object(fault_tolerant, "get_request", return_value=request):
        return resource_cls().request(data or {"value": 1})


@pytest.mark.parametrize(
    "request_obj",
    [
        None,
        _request(),
        _request({"HTTP_X_BKM_FAULT_TOLERANCE": "lenient"}),
        _request({"HTTP_X_BKM_FAULT_TOLERANCE": ""}),
    ],
)
def test_backend_error_returns_default_data_without_strict_header(request_obj):
    # Pages and callers without the header keep the fault tolerance they rely on.
    assert _run(BackendFailedResource, request_obj) == DEFAULT


@pytest.mark.parametrize("value", ["strict", "STRICT", " strict "])
def test_strict_header_raises_the_backend_error(value):
    request = _request({"HTTP_X_BKM_FAULT_TOLERANCE": value})
    with pytest.raises(ValueError, match="backend failed"):
        _run(BackendFailedResource, request)


@pytest.mark.parametrize("request_obj", [None, _request({"HTTP_X_BKM_FAULT_TOLERANCE": "strict"})])
def test_invalid_request_data_raises_with_or_without_strict_header(request_obj):
    # Parameter validation errors were never tolerated; the backend is not reached.
    with pytest.raises(Exception) as excinfo:
        _run(BackendFailedResource, request_obj, data={"value": "not-a-number"})
    assert "backend failed" not in str(excinfo.value)


def test_early_default_is_not_an_error_even_in_strict_mode():
    # Returning default data early is a normal outcome, not a swallowed failure.
    request = _request({"HTTP_X_BKM_FAULT_TOLERANCE": "strict"})
    assert _run(EarlyDefaultResource, request) == DEFAULT


def test_strict_mode_without_request_context_is_off():
    with mock.patch.object(fault_tolerant, "get_request", return_value=None):
        assert fault_tolerant.is_fault_tolerance_disabled() is False

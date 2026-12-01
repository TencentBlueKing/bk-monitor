"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2026 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from copy import deepcopy

import pytest

from apm_web.constants import DEFAULT_TRACE_VIEW_CONFIG, TRPC_TRACE_VIEW_CONFIG
from apm_web.meta.resources import ListApplicationInfoResource


APPLICATIONS = [
    {"application_id": 1, "app_name": "app-a"},
    {"application_id": 2, "app_name": "app-b"},
]


def list_applications(mocker, settings, trpc_apps, application_configs=None):
    settings.APM_TRPC_APPS = trpc_apps
    queryset = mocker.Mock()
    queryset.filter.return_value = queryset
    mocker.patch("apm_web.meta.resources.Application.objects.filter", return_value=queryset)
    serializer = mocker.patch.object(ListApplicationInfoResource, "ApplicationInfoResponseSerializer")
    serializer.return_value.data = deepcopy(APPLICATIONS)
    config_queryset = mocker.patch("apm_web.meta.resources.ApmMetaConfig.objects.filter")
    config_queryset.return_value.values_list.return_value = application_configs or []
    return ListApplicationInfoResource().perform_request({"bk_biz_id": 150})


@pytest.mark.parametrize(
    ("trpc_apps", "expected_configs"),
    [
        ({"150": ["app-a"]}, [TRPC_TRACE_VIEW_CONFIG, DEFAULT_TRACE_VIEW_CONFIG]),
        ({"150": ["*"]}, [TRPC_TRACE_VIEW_CONFIG, TRPC_TRACE_VIEW_CONFIG]),
        ({"151": ["*"]}, [DEFAULT_TRACE_VIEW_CONFIG, DEFAULT_TRACE_VIEW_CONFIG]),
    ],
)
def test_trpc_trace_view_config_supports_app_and_biz_scope(mocker, settings, trpc_apps, expected_configs):
    result = list_applications(mocker, settings, trpc_apps)

    assert [app["view_config"] for app in result] == expected_configs


def test_application_trace_view_config_overrides_trpc_biz_scope(mocker, settings):
    custom_config = {"span_config": {"display_columns": ["span_id"]}}

    result = list_applications(mocker, settings, {"150": ["*"]}, [("1", custom_config)])

    assert result[0]["view_config"] == custom_config
    assert result[1]["view_config"] == TRPC_TRACE_VIEW_CONFIG

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import pytest
from django.test import override_settings

from bkmonitor.utils.nodeman_site import get_nodeman_page_urls


def test_v3_uses_v3_routes():
    with override_settings(ENABLE_NODEMAN_V3=True, BK_NODEMAN_HOST="https://nodemgr.example.com"):
        assert get_nodeman_page_urls() == {
            "agent": "https://nodemgr.example.com/#/node-manager/agent",
            "plugin": "https://nodemgr.example.com/#/node-manager/plugin",
        }


def test_v2_keeps_original_routes():
    """未开启 V3 时地址与改动前前端拼接的结果一致。"""
    with override_settings(ENABLE_NODEMAN_V3=False, BK_NODEMAN_HOST="https://bknodeman.example.com/"):
        assert get_nodeman_page_urls() == {
            "agent": "https://bknodeman.example.com/#/agent-manager/status",
            "plugin": "https://bknodeman.example.com/#/plugin-manager/list",
        }


@pytest.mark.parametrize(
    ("site_url", "expected"),
    [
        ("https://nodemgr.example.com", "https://nodemgr.example.com/#/node-manager/agent"),
        ("https://nodemgr.example.com/", "https://nodemgr.example.com/#/node-manager/agent"),
        (" https://paas.example.com/o/bk_nodeman/ ", "https://paas.example.com/o/bk_nodeman/#/node-manager/agent"),
    ],
)
def test_site_url_trailing_slash_normalized(site_url, expected):
    with override_settings(ENABLE_NODEMAN_V3=True, BK_NODEMAN_HOST=site_url):
        assert get_nodeman_page_urls()["agent"] == expected


@pytest.mark.parametrize("enabled", [False, True])
def test_empty_site_returns_empty_page_urls(enabled):
    with override_settings(ENABLE_NODEMAN_V3=enabled, BK_NODEMAN_HOST=""):
        assert get_nodeman_page_urls() == {"agent": "", "plugin": ""}

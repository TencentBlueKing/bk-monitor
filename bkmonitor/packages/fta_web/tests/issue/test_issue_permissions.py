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

import pytest
from rest_framework.exceptions import PermissionDenied

from bkmonitor.iam import ActionEnum, drf
from bkmonitor.iam.resource import ResourceEnum
from fta_web.issue.views import IssueViewSet


@pytest.fixture
def checked(monkeypatch):
    calls = []

    def check(request, actions, resources):
        biz_id = resources[0].id
        calls.append((actions, biz_id))
        if biz_id == "2":
            raise PermissionDenied
        return True

    monkeypatch.setattr(drf, "_fw_check_any", check)
    monkeypatch.setattr(ResourceEnum.BUSINESS, "create_instance", lambda key: SimpleNamespace(type="space", id=key))
    return calls


def permitted(action, data, biz_id=None, query=None):
    view = IssueViewSet()
    view.action = action
    request = SimpleNamespace(data=data, biz_id=biz_id, query_params=query or {})
    return view.get_permissions()[0].has_permission(request, view)


@pytest.mark.parametrize(
    "action, data, biz_id, query",
    [
        ("issue/create_from_alert", {"bk_biz_id": 2, "bk_biz_ids": [1]}, "2", {}),
        ("issue/create_from_alert", {"bk_biz_id": 2}, "1", {"bk_biz_id": "1"}),
        ("issue/search", {"issues": [{"bk_biz_id": 1}], "bk_biz_ids": [2]}, None, {}),
        ("issue/assign", {"issues": [{"bk_biz_id": 1}, {"bk_biz_id": 2}], "bk_biz_id": 1}, "1", {}),
        ("issue/detail", {"bk_biz_id": 1}, "1", {"bk_biz_id": "2"}),
        ("issue/search", {"bk_biz_ids": [1], "space_uids": ["bkcc__2"]}, None, {}),
    ],
)
def test_denied_business(action, data, biz_id, query, checked):
    with pytest.raises(PermissionDenied):
        permitted(action, data, biz_id, query)


@pytest.mark.parametrize("endpoint", ["search", "top_n", "trend", "recent_assignees", "log_content"])
def test_list_checks_only_requested_businesses(endpoint, checked):
    data = {"bk_biz_ids": [1, "1", -3], "bk_biz_id": 2, "issues": [{"bk_biz_id": 2}]}
    assert permitted(f"issue/{endpoint}", data, "2")
    assert sorted(checked, key=lambda call: call[1]) == [([ActionEnum.VIEW_EVENT], key) for key in ("-3", "1")]


@pytest.mark.parametrize(
    "endpoint", ["assign", "resolve", "reopen", "archive", "restore", "update_priority", "add_follow_up", "export"]
)
def test_batch_checks_only_issue_businesses(endpoint, checked):
    data = {"issues": [{"bk_biz_id": 1}, {"bk_biz_id": "1"}], "bk_biz_id": 2, "bk_biz_ids": [2]}
    assert permitted(f"issue/{endpoint}", data, "2")
    action = ActionEnum.VIEW_EVENT if endpoint == "export" else ActionEnum.MANAGE_EVENT
    assert checked == [([action], "1")]


def test_missing_business(checked):
    for action in ("issue/search", "issue/top_n", "issue/recent_assignees"):
        assert permitted(action, {"bk_biz_ids": [], "bk_biz_id": 2}, "2")
    assert not permitted("issue/create_from_alert", {"bk_biz_ids": [1]}, "1")
    assert not permitted("issue/trend", {"bk_biz_id": 1}, "1")
    assert not permitted("issue/assign", {"bk_biz_id": 1}, "1")
    assert not checked


def test_invalid_business_scope(checked):
    assert not permitted("issue/top_n", {"space_uids": ["bkcc__invalid"]})
    assert not permitted("issue/search", {"bk_biz_ids": [{}]})
    assert not permitted("issue/assign", {"issues": [{}]}, "1")
    assert not checked


def test_single_business_sources(checked):
    assert permitted("issue/detail", {"bk_biz_id": 2}, "2", {"bk_biz_id": "1"})
    data = {"bk_biz_id": 1, "bk_biz_ids": [2], "issues": [{}], "space_uids": ["bkcc__invalid"]}
    assert permitted("issue/create_from_alert", data, "2", {"bk_biz_id": "2"})
    assert checked == [([ActionEnum.VIEW_EVENT], "1"), ([ActionEnum.MANAGE_EVENT], "1")]

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from unittest.mock import patch

import pytest

from bkmonitor.models.issue import IssueMergeRelation
from fta_web.issue.handlers.issue import IssueQueryHandler
from fta_web.issue.resources import IssueAlertDateHistogramResultResource


@pytest.fixture
def trend_handler():
    return IssueQueryHandler(
        bk_biz_ids=[1],
        authorized_bizs=[1],
        unauthorized_bizs=[],
        username="tester",
        trend_start_time=60,
        trend_end_time=120,
    )


@pytest.mark.parametrize("display_count", [99, 100, 101])
def test_merged_issue_counts_shared_alert_once_across_batches(trend_handler, display_count):
    # 同一告警同时关联主单和子单。每个匹配的 filters 桶只统计一次。
    def histogram(*, issue_scope_map, conditions, **kwargs):
        assert len(issue_scope_map) <= 100
        assert set(conditions[0]["value"]) == {item for scope in issue_scope_map.values() for item in scope}
        return {
            (("issue_id", issue_id),): {"ABNORMAL": {60000: 1}}
            for issue_id, scope in issue_scope_map.items()
            if {"main", "member"}.intersection(scope)
        }

    with (
        patch.object(IssueMergeRelation.objects, "filter") as query,
        patch.object(IssueAlertDateHistogramResultResource, "request", side_effect=histogram) as request,
    ):
        query.return_value.values.return_value = [
            {
                "main_issue_id": "main",
                "member_issue_id": "member",
                "merge_reasons": [],
                "create_user": "tester",
                "create_time": None,
            }
        ]
        ids = ["main", "member"] + [f"other-{i}" for i in range(display_count - 1)]
        trends = trend_handler.get_alert_trend(ids)

    assert trends["main"] == trends["member"] == [[60000, 1]]
    assert trends["other-0"] == [[60000, 0], [120000, 0]]
    assert request.call_args_list[0].kwargs["issue_scope_map"]["main"] == ["main", "member"]


def test_trend_limits_expanded_issue_count_before_query(trend_handler):
    members = [{"member_issue_id": f"member-{i}"} for i in range(1000)]
    with (
        patch("bkmonitor.issue_merge.MergeResolverContext.load"),
        patch("bkmonitor.issue_merge.MergeResolverContext.members_of", return_value=members),
        patch.object(IssueAlertDateHistogramResultResource, "request") as histogram,
        pytest.raises(ValueError, match="1000"),
    ):
        trend_handler.get_alert_trend(["main"])
    histogram.assert_not_called()

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

kernel_api v4 告警跟进（CreateFromAlertResource / UpdateDeadlineResource / Merge 取消子提醒）单测。
"""

from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
from django.utils import timezone

from bkmonitor.documents.issue import IssueDocument
from bkmonitor.issue_followup.reminder import upsert_reminder_schedule
from bkmonitor.models.issue import IssueReminderSchedule
from constants.issue import IssueFollowUpConstant, IssueSource, IssueStatus
from kernel_api.views.v4.issue import CreateFromAlertResource, MergeResource, UpdateDeadlineResource

pytestmark = pytest.mark.django_db


class TestKernelIssueFollowUpV4:
    def test_create_from_alert_sets_manual_source_and_synthetic_fingerprint(self):
        persisted = []

        def fake_bulk_create(docs, action=None, skip_empty=True, **kwargs):
            persisted.extend(docs)

        with (
            mock.patch.object(IssueDocument, "bulk_create", side_effect=fake_bulk_create),
            mock.patch.object(IssueDocument, "_write_activities", return_value=[]),
        ):
            res = CreateFromAlertResource().request(
                bk_biz_id=2,
                name="人工排查 CPU 告警",
                operator="tester",
                expected_resolve_time=1800000000,
                strategy_id="100",
                alert_id="a_001",
            )

        assert res["status"] == IssueStatus.UNRESOLVED
        assert res["source"] == IssueSource.MANUAL
        assert res["assignee"] == ["tester"]
        assert len(persisted) == 1
        doc = persisted[0]
        assert doc.is_manual() is True
        assert doc.fingerprint == f"{IssueFollowUpConstant.MANUAL_FINGERPRINT_PREFIX}{doc.id}"

    def test_update_deadline_persists_expected_resolve_time(self):
        doc = IssueDocument(
            id="1700000000999888",
            bk_biz_id="2",
            name="超时排查",
            status=IssueStatus.UNRESOLVED,
            source=IssueSource.MANUAL,
            fingerprint="manual:1700000000999888",
            expected_resolve_time=1800000000,
        )
        with (
            mock.patch.object(IssueDocument, "get_issue_or_raise", return_value=doc),
            mock.patch.object(IssueDocument, "_persist_and_cache") as mock_persist,
            mock.patch.object(IssueDocument, "_write_activities", return_value=[]),
        ):
            res = UpdateDeadlineResource().request(
                bk_biz_id=2,
                issue_id=doc.id,
                expected_resolve_time=1800003600,
                operator="tester",
            )
            assert res["expected_resolve_time"] == 1800003600
            assert doc.expected_resolve_time == 1800003600
            assert mock_persist.called

            # 清空预期解决时间时 skip_empty=False，真正写入 null
            res_clear = UpdateDeadlineResource().request(
                bk_biz_id=2,
                issue_id=doc.id,
                expected_resolve_time=None,
                operator="tester",
            )
            assert res_clear["expected_resolve_time"] is None
            assert mock_persist.call_args.kwargs["skip_empty"] is False

    def test_merge_cancels_member_reminders(self):
        now_dt = timezone.now()
        upsert_reminder_schedule(
            bk_biz_id=2,
            issue_id="1700000000000002",
            operator="alice",
            expected_resolve_time=now_dt + timedelta(hours=3),
            remind_receivers=[{"type": "user", "id": "alice"}],
            now=now_dt,
        )
        main_doc = SimpleNamespace(id="1700000000000001", bk_biz_id="2", status=IssueStatus.UNRESOLVED, name="main")
        member_doc = SimpleNamespace(id="1700000000000002", bk_biz_id="2", status=IssueStatus.UNRESOLVED, name="member")

        def fake_get(iid, bk_biz_id=None):
            return main_doc if iid == main_doc.id else member_doc

        with (
            mock.patch.object(IssueDocument, "get_issue_or_raise", side_effect=fake_get),
            mock.patch.object(IssueDocument, "search") as mock_search,
            mock.patch("kernel_api.views.v4.issue.IssueActivityDocument.bulk_create"),
        ):
            hit_main = SimpleNamespace(
                meta=SimpleNamespace(id=main_doc.id), bk_biz_id="2", status=IssueStatus.UNRESOLVED
            )
            hit_member = SimpleNamespace(
                meta=SimpleNamespace(id=member_doc.id), bk_biz_id="2", status=IssueStatus.UNRESOLVED
            )
            mock_search.return_value.filter.return_value.source.return_value.params.return_value.execute.return_value.hits = [
                hit_main,
                hit_member,
            ]
            MergeResource().request(
                bk_biz_id=2,
                main_issue_id=main_doc.id,
                members=[member_doc.id],
                reasons=["同根因"],
                operator="alice",
            )

        sched = IssueReminderSchedule.objects.get(issue_id=member_doc.id)
        assert sched.is_active is False

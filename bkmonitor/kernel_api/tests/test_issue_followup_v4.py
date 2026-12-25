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

from alarm_backends.service.converge.shield.shield_obj import ShieldObj
from bkmonitor.documents.issue import IssueDocument, IssueNotFoundError
from bkmonitor.issue_followup.reminder import upsert_reminder_schedule
from bkmonitor.models.base import Shield
from bkmonitor.models.issue import IssueReminderSchedule
from constants.issue import IssueFollowUpConstant, IssueSource, IssueStatus
from constants.shield import ShieldCategory, ShieldEndPolicy
from kernel_api.views.v4.issue import (
    CreateFromAlertResource,
    EvaluateShieldCoverageResource,
    MergeResource,
    UpdateDeadlineResource,
)

pytestmark = pytest.mark.django_db(databases="__all__")


class TestKernelIssueFollowUpV4:
    def test_create_from_alert_sets_manual_source_synthetic_fingerprint_and_wait_for_refresh(self):
        persisted = []
        captured_kwargs = {}

        def fake_bulk_create(docs, action=None, skip_empty=True, **kwargs):
            persisted.extend(docs)
            captured_kwargs.update(kwargs)

        with (
            mock.patch.object(IssueDocument, "get_issue_or_raise", side_effect=IssueNotFoundError()),
            mock.patch.object(IssueDocument, "bulk_create", side_effect=fake_bulk_create),
            mock.patch.object(IssueDocument, "_write_activities", return_value=[]),
        ):
            res = CreateFromAlertResource().request(
                bk_biz_id=2,
                issue_id="1700000000123456",
                name="人工排查 CPU 告警",
                operator="tester",
                expected_resolve_time=1800000000,
                strategy_id="100",
                alert_id="a_001",
            )

        assert res["issue_id"] == "1700000000123456"
        assert res["status"] == IssueStatus.UNRESOLVED
        assert res["source"] == IssueSource.MANUAL
        assert res["assignee"] == ["tester"]
        assert captured_kwargs.get("refresh") == "wait_for"
        assert len(persisted) == 1
        doc = persisted[0]
        assert doc.is_manual() is True
        assert doc.fingerprint == f"{IssueFollowUpConstant.MANUAL_FINGERPRINT_PREFIX}{doc.id}"

    def test_evaluate_shield_coverage_filters_cross_biz_and_separates_issue_vs_other(self):
        now_dt = timezone.now()
        s_issue = Shield.objects.create(
            bk_biz_id=2,
            category=ShieldCategory.ALERT,
            end_policy=ShieldEndPolicy.NOTIFY_ONCE,
            begin_time=now_dt - timedelta(minutes=5),
            end_time=now_dt + timedelta(hours=2),
            failure_time=now_dt + timedelta(hours=2),
            cycle_config={"type": 1, "week_list": [], "day_list": [], "begin_time": "", "end_time": ""},
            dimension_config={"strategy_id": 100},
            notice_config={},
            description="issue shield",
            is_quick=True,
            is_enabled=True,
        )
        a_biz2 = SimpleNamespace(
            id="alert_b2",
            strategy_id=100,
            alert_name="CPU 高",
            event=SimpleNamespace(bk_biz_id=2),
            to_dict=lambda: {"bk_biz_id": 2, "event": {"bk_biz_id": 2}},
        )
        a_biz9 = SimpleNamespace(
            id="alert_b9",
            strategy_id=200,
            alert_name="其他业务告警",
            event=SimpleNamespace(bk_biz_id=9),
            to_dict=lambda: {"bk_biz_id": 9, "event": {"bk_biz_id": 9}},
        )
        fake_matcher = mock.MagicMock()
        fake_matcher.is_match.return_value = True

        with (
            mock.patch("bkmonitor.documents.alert.AlertDocument.mget", return_value=[a_biz2, a_biz9]),
            mock.patch("alarm_backends.service.converge.shield.shield_obj.AlertShieldObj", return_value=fake_matcher),
        ):
            res = EvaluateShieldCoverageResource().request(
                bk_biz_id=2,
                alert_ids=["alert_b2", "alert_b9"],
                issue_shield_ids=[s_issue.id],
            )

        assert res["summary"]["total_alerts"] == 1
        assert res["summary"]["covered_count"] == 1
        assert [c["alert_id"] for c in res["alerts_coverage"]] == ["alert_b2"]
        assert res["alerts_coverage"][0]["is_shielded_by_issue_rules"] is True
        assert res["shield_covered_alerts"][str(s_issue.id)] == ["alert_b2"]

    def test_shield_obj_parses_dimension_conditions_for_event_category(self):
        """P1-6：category=EVENT 的存量屏蔽编辑 dimension_conditions 后可被 ShieldObj 正常解析。"""
        now_dt = timezone.now()
        obj = ShieldObj(
            {
                "id": 99,
                "bk_biz_id": 2,
                "category": ShieldCategory.EVENT,
                "begin_time": now_dt - timedelta(minutes=5),
                "end_time": now_dt + timedelta(hours=1),
                "cycle_config": {"type": 1},
                "dimension_config": {
                    "strategy_id": 100,
                    "dimension_conditions": [{"key": "host", "method": "eq", "value": ["host-a"], "condition": "and"}],
                },
                "is_quick": True,
                "scope_type": "",
            }
        )
        assert obj.dimension_check.is_match({"strategy_id": 100, "host": "host-a"}) is True
        assert obj.dimension_check.is_match({"strategy_id": 100, "host": "host-b"}) is False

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


class TestEvaluateShieldCoverageDegrade:
    """Gap 2: EvaluateShieldCoverageResource 在 mget 异常或漏返告警时必须以 unknown 保留而非静默丢弃。"""

    def test_mget_exception_returns_unknown_for_all_requested_alerts(self):
        with mock.patch("bkmonitor.documents.alert.AlertDocument.mget", side_effect=RuntimeError("es timeout")):
            resp = EvaluateShieldCoverageResource().request(
                bk_biz_id=2,
                alert_ids=["a-1", "a-2"],
                issue_shield_ids=[101],
            )
        assert resp["read_partial"] is True
        assert resp["summary"]["total_alerts"] == 2
        assert resp["summary"]["covered_count"] == 0
        assert resp["summary"]["uncovered_alert_ids"] == []
        assert resp["summary"]["unknown_alert_ids"] == ["a-1", "a-2"]
        assert [c["effective_shield_status"] for c in resp["alerts_coverage"]] == ["unknown", "unknown"]

    def test_mget_partial_miss_preserves_missing_as_unknown_and_drops_cross_biz(self):
        in_biz_alert = SimpleNamespace(
            id="a-ok",
            strategy_id=10,
            alert_name="OK Alert",
            event=SimpleNamespace(bk_biz_id=2),
        )
        cross_biz_alert = SimpleNamespace(
            id="a-cross",
            strategy_id=20,
            alert_name="Other Biz",
            event=SimpleNamespace(bk_biz_id=99),
        )
        with (
            mock.patch("bkmonitor.documents.alert.AlertDocument.mget", return_value=[in_biz_alert, cross_biz_alert]),
            mock.patch("bkmonitor.models.base.Shield.objects.filter") as mock_filter,
        ):
            mock_filter.return_value.order_by.return_value = []
            resp = EvaluateShieldCoverageResource().request(
                bk_biz_id=2,
                alert_ids=["a-ok", "a-missing", "a-cross"],
                issue_shield_ids=[],
            )
        assert resp["read_partial"] is True
        assert resp["summary"]["total_alerts"] == 2
        assert resp["summary"]["uncovered_alert_ids"] == ["a-ok"]
        assert resp["summary"]["unknown_alert_ids"] == ["a-missing"]
        returned_ids = [c["alert_id"] for c in resp["alerts_coverage"]]
        assert returned_ids == ["a-ok", "a-missing"]
        assert "a-cross" not in returned_ids

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

告警跟进与 Issue 跟踪（FR-1 ~ FR-5）及向前兼容性单元测试。
"""

import json
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
from django.utils import timezone

from bkmonitor.documents.issue import IssueDocument, migrate_legacy_active_issues
from bkmonitor.issue_followup.alert_relation import (
    append_issue_id_to_alert_doc,
    build_issue_alert_es_query,
    normalize_alert_issue_ids,
)
from bkmonitor.issue_followup.reminder import (
    cancel_reminders_for_issues,
    dispatch_due_issue_reminders,
    is_issue_overdue,
    reactivate_reminder_for_issue,
    resolve_remind_recipients,
    upsert_reminder_schedule,
)
from bkmonitor.models.base import Shield
from bkmonitor.models.issue import (
    IssueAlertRelation,
    IssueShieldRelation,
)
from bkmonitor.models.strategy import DutyArrange, UserGroup
from bkmonitor.utils.template import AlarmNoticeTemplate
from constants.issue import IssueFollowUpConstant, IssueSource, IssueStatus
from constants.shield import ShieldCategory, ShieldEndPolicy
from core.errors.issue import IssueAlertLinkFailedError, IssueAlertNotFoundError
from fta_web.issue.followup_resources import (
    AlertIssuesResource,
    CreateIssueFromAlertResource,
    CreateIssueShieldsResource,
    LinkAlertToIssueResource,
    ListIssueShieldsResource,
    UpdateIssueDeadlineResource,
)
from monitor_adapter.home.views import AUTO_SHOW_ACTION_TO_BATCH_ACTION, BATCH_ACTION_TO_AUTO_SHOW_ACTION
from monitor_web.shield.resources.backend_resources import EditShieldResource

pytestmark = pytest.mark.django_db(databases="__all__")


def _make_fake_alert(alert_id="alert_001", bk_biz_id=2, strategy_id=100, issue_id=None, issue_ids=None):
    alert = SimpleNamespace(
        id=alert_id,
        alert_name="CPU 使用率过高",
        strategy_id=strategy_id,
        severity=1,
        begin_time=1700000000,
        issue_id=issue_id,
        issue_ids=issue_ids,
        event=SimpleNamespace(bk_biz_id=bk_biz_id, description="cpu > 90%"),
        strategy={"id": strategy_id, "name": "主机 CPU 策略", "labels": ["host"]},
        dimensions=[],
    )
    alert.to_dict = lambda: {"id": alert_id, "bk_biz_id": bk_biz_id, "event": {"bk_biz_id": bk_biz_id}}
    return alert


class TestAlertIssueMultiLinkForwardCompat:
    """Alert ↔ Issue 多对多关联及向前兼容性测试。"""

    def test_normalize_alert_issue_ids_dedup_and_compat(self):
        assert normalize_alert_issue_ids("i1", None) == ["i1"]
        assert normalize_alert_issue_ids("i1", ["i1", "i2", "i3"]) == ["i1", "i2", "i3"]
        assert normalize_alert_issue_ids(None, ["i2", "i2", "i1"]) == ["i2", "i1"]
        assert normalize_alert_issue_ids(None, None) == []

    def test_append_issue_id_preserves_single_issue_id_and_appends_issue_ids(self):
        """向前兼容核心：AlertDocument.issue_id 保持单字符串不覆写，issue_ids 保留全部关联。"""
        alert = _make_fake_alert(alert_id="a_multi_1", issue_id="issue_auto_1", issue_ids=["issue_auto_1"])
        captured = []

        def fake_bulk_create(docs, action=None, **kwargs):
            captured.extend(docs)

        with mock.patch("bkmonitor.documents.alert.AlertDocument.bulk_create", side_effect=fake_bulk_create):
            merged = append_issue_id_to_alert_doc("a_multi_1", "issue_manual_2", alert=alert)

        assert merged == ["issue_auto_1", "issue_manual_2"]
        assert alert.issue_id == "issue_auto_1"
        assert alert.issue_ids == ["issue_auto_1", "issue_manual_2"]
        assert len(captured) == 1
        assert captured[0].issue_id == "issue_auto_1"
        assert isinstance(captured[0].issue_id, str)
        assert list(captured[0].issue_ids) == ["issue_auto_1", "issue_manual_2"]

    def test_build_issue_alert_es_query_matches_both_fields(self):
        q = build_issue_alert_es_query(["i1", "i2"]).to_dict()
        should = q["bool"]["should"]
        assert {"terms": {"issue_id": ["i1", "i2"]}} in should
        assert {"terms": {"issue_ids": ["i1", "i2"]}} in should


class TestManualIssueAndLegacyMigrationCompat:
    """人工新建 Issue 语义与 legacy fingerprint 迁移防误杀兼容测试。"""

    def test_manual_issue_skips_auto_redis_cache(self):
        doc = IssueDocument(
            id="1700000000123456",
            bk_biz_id="2",
            status=IssueStatus.UNRESOLVED,
            source=IssueSource.MANUAL,
            fingerprint="manual:1700000000123456",
        )
        # 未配置 worker Redis 也不会触发缓存读写异常
        doc._update_redis_cache()
        doc._delete_redis_cache()

    def test_migrate_legacy_active_issues_excludes_manual_source(self):
        manual_hit = SimpleNamespace(
            meta=SimpleNamespace(id="manual_no_fp"),
            bk_biz_id="2",
            status=IssueStatus.UNRESOLVED,
            source=IssueSource.MANUAL,
        )
        legacy_hit = SimpleNamespace(
            meta=SimpleNamespace(id="legacy_no_fp"),
            bk_biz_id="2",
            status=IssueStatus.PENDING_REVIEW,
        )
        mock_search = mock.MagicMock()
        mock_search.filter.return_value = mock_search
        mock_search.exclude.return_value = mock_search
        mock_search.params.return_value = mock_search
        mock_search.scan.return_value = [manual_hit, legacy_hit]
        updated_ids = []

        def fake_bulk_update(docs, action=None, **kwargs):
            updated_ids.extend(d.id for d in docs)

        with (
            mock.patch.object(IssueDocument, "rollover"),
            mock.patch("bkmonitor.documents.issue.IssueActivityDocument.rollover"),
            mock.patch.object(IssueDocument, "search", return_value=mock_search),
            mock.patch.object(IssueDocument, "bulk_create", side_effect=fake_bulk_update),
            mock.patch("bkmonitor.documents.issue.IssueActivityDocument.bulk_create"),
        ):
            count = migrate_legacy_active_issues()

        assert count == 1
        assert updated_ids == ["legacy_no_fp"]


class TestFollowUpResourcesFR1:
    """FR-1：从告警新建/关联已有 Issue、幂等重试、屏蔽解耦测试。"""

    def test_create_from_alert_idempotent_and_shield_failure_does_not_fail_followup(self):
        alert = _make_fake_alert(alert_id="a_create_1", bk_biz_id=2)
        create_resp = {
            "issue_id": "issue_new_101",
            "bk_biz_id": 2,
            "name": "跟进测试",
            "status": IssueStatus.UNRESOLVED,
            "source": IssueSource.MANUAL,
            "assignee": ["alice"],
            "expected_resolve_time": int((timezone.now() + timedelta(hours=24)).timestamp()),
        }
        fake_issue = SimpleNamespace(
            id="issue_new_101",
            bk_biz_id="2",
            name="跟进测试",
            status=IssueStatus.UNRESOLVED,
            assignee=["alice"],
        )

        with (
            mock.patch("fta_web.issue.followup_resources._fetch_alert_in_biz", return_value=alert),
            mock.patch("fta_web.issue.followup_resources.get_request_username", return_value="alice"),
            mock.patch(
                "fta_web.issue.followup_resources.api.issue.create_from_alert", return_value=create_resp
            ) as m_create,
            mock.patch("bkmonitor.documents.alert.AlertDocument.bulk_create"),
            mock.patch(
                "fta_web.issue.followup_resources._create_single_issue_shield", side_effect=RuntimeError("shield down")
            ),
            mock.patch.object(IssueDocument, "get_issue_or_raise", return_value=fake_issue),
        ):
            res1 = CreateIssueFromAlertResource().request(
                bk_biz_id=2,
                alert_id="a_create_1",
                name="跟进测试",
                client_request_id="req-idem-001",
                shield={
                    "enabled": True,
                    "begin_time": "2026-12-18 20:00:00",
                    "end_time": "2026-12-19 20:00:00",
                },
            )
            assert res1["created"] is True
            assert res1["associated"] is True
            assert res1["shield_result"]["requested"] is True
            assert res1["shield_result"]["status"] == "failed"
            assert IssueAlertRelation.objects.filter(
                bk_biz_id=2, alert_id="a_create_1", issue_id="issue_new_101"
            ).exists()

            # 同幂等键重提：不再调用 create_from_alert 多建 Issue
            res2 = CreateIssueFromAlertResource().request(
                bk_biz_id=2,
                alert_id="a_create_1",
                name="跟进测试",
                client_request_id="req-idem-001",
            )
            assert res2["created"] is False
            assert res2["issue_id"] == "issue_new_101"
            assert m_create.call_count == 1

    def test_create_from_alert_link_failure_exposes_issue_id_for_retry(self):
        alert = _make_fake_alert(alert_id="a_link_fail", bk_biz_id=2)
        create_resp = {
            "issue_id": "issue_created_before_fail",
            "bk_biz_id": 2,
            "name": "建单后关联失败",
            "status": IssueStatus.UNRESOLVED,
            "source": IssueSource.MANUAL,
            "assignee": ["alice"],
            "expected_resolve_time": int((timezone.now() + timedelta(hours=24)).timestamp()),
        }
        with (
            mock.patch("fta_web.issue.followup_resources._fetch_alert_in_biz", return_value=alert),
            mock.patch("fta_web.issue.followup_resources.get_request_username", return_value="alice"),
            mock.patch("fta_web.issue.followup_resources.api.issue.create_from_alert", return_value=create_resp),
            mock.patch("fta_web.issue.followup_resources.link_alert_to_issue", side_effect=RuntimeError("es timeout")),
        ):
            with pytest.raises(IssueAlertLinkFailedError) as exc_info:
                CreateIssueFromAlertResource().request(bk_biz_id=2, alert_id="a_link_fail", name="建单后关联失败")
            assert exc_info.value.extra["issue_id"] == "issue_created_before_fail"

    def test_create_from_alert_missing_alert_raises_not_found(self):
        with mock.patch("fta_web.issue.followup_resources._fetch_alert_in_biz", return_value=None):
            with pytest.raises(IssueAlertNotFoundError):
                CreateIssueFromAlertResource().request(bk_biz_id=2, alert_id="missing_alert")

    def test_link_existing_archived_issue_preserves_status_and_idempotency(self):
        alert = _make_fake_alert(alert_id="a_archived_link", bk_biz_id=2)
        archived_issue = SimpleNamespace(
            id="issue_archived_1",
            bk_biz_id="2",
            name="历史归档问题",
            status=IssueStatus.ARCHIVED,
            assignee=["bob"],
        )
        with (
            mock.patch("fta_web.issue.followup_resources._fetch_alert_in_biz", return_value=alert),
            mock.patch("fta_web.issue.followup_resources.get_request_username", return_value="alice"),
            mock.patch.object(IssueDocument, "get_issue_or_raise", return_value=archived_issue),
            mock.patch("bkmonitor.documents.alert.AlertDocument.bulk_create"),
            mock.patch("fta_web.issue.followup_resources.IssueActivityDocument.bulk_create"),
        ):
            r1 = LinkAlertToIssueResource().request(
                bk_biz_id=2, alert_id="a_archived_link", issue_id="issue_archived_1"
            )
            r2 = LinkAlertToIssueResource().request(
                bk_biz_id=2, alert_id="a_archived_link", issue_id="issue_archived_1"
            )

        assert r1["status"] == IssueStatus.ARCHIVED
        assert r1["already_linked"] is False
        assert r2["already_linked"] is True
        assert archived_issue.status == IssueStatus.ARCHIVED

    def test_alert_issues_returns_not_found_and_readback_union(self):
        with mock.patch("fta_web.issue.followup_resources._fetch_alert_in_biz", return_value=None):
            res_missing = AlertIssuesResource().request(bk_biz_id=2, alert_id="unknown_1")
        assert res_missing["alert_found"] is False
        assert res_missing["issues"] == []

        IssueAlertRelation.objects.create(bk_biz_id=2, alert_id="a_union_1", issue_id="i_manual_1", create_user="alice")
        alert = _make_fake_alert(alert_id="a_union_1", bk_biz_id=2, issue_id="i_auto_1")
        hit_auto = SimpleNamespace(
            meta=SimpleNamespace(id="i_auto_1"),
            name="自动问题",
            status=IssueStatus.UNRESOLVED,
            source=IssueSource.AUTO,
            assignee=["bob"],
            expected_resolve_time=None,
        )
        hit_manual = SimpleNamespace(
            meta=SimpleNamespace(id="i_manual_1"),
            name="人工问题",
            status=IssueStatus.UNRESOLVED,
            source=IssueSource.MANUAL,
            assignee=["alice"],
            expected_resolve_time=None,
        )
        mock_search = mock.MagicMock()
        mock_search.filter.return_value = mock_search
        mock_search.params.return_value = mock_search
        mock_search.execute.return_value = SimpleNamespace(hits=[hit_auto, hit_manual])

        with (
            mock.patch("fta_web.issue.followup_resources._fetch_alert_in_biz", return_value=alert),
            mock.patch.object(IssueDocument, "search", return_value=mock_search),
        ):
            res = AlertIssuesResource().request(bk_biz_id=2, alert_id="a_union_1")

        assert res["alert_found"] is True
        assert res["followup_api_version"] == IssueFollowUpConstant.FOLLOWUP_API_VERSION
        assert [i["id"] for i in res["issues"]] == ["i_auto_1", "i_manual_1"]


class TestShieldEditAndCoverageFR3:
    """FR-3：已创建告警屏蔽编辑维度、逐条创建部分失败与覆盖度评估。"""

    def test_edit_alert_shield_updates_dimension_conditions_and_cleans_flat_keys(self):
        now_dt = timezone.now()
        shield = Shield.objects.create(
            bk_biz_id=2,
            category=ShieldCategory.ALERT,
            end_policy=ShieldEndPolicy.NOTIFY_ONCE,
            begin_time=now_dt,
            end_time=now_dt + timedelta(hours=2),
            failure_time=now_dt + timedelta(hours=2),
            cycle_config={"type": 1, "week_list": [], "day_list": [], "begin_time": "", "end_time": ""},
            dimension_config={
                "_alert_id": "a_1",
                "strategy_id": 100,
                "_severity": 1,
                "bk_target_ip": "192.0.2.10",
                "device_name": "eth0",
                "_dimensions": "bk_target_ip=192.0.2.10,device_name=eth0",
            },
            notice_config={},
            description="old",
            is_quick=True,
        )
        new_conds = [{"key": "bk_target_ip", "method": "eq", "value": ["192.0.2.10"], "condition": "and"}]
        with mock.patch(
            "monitor_web.shield.resources.backend_resources.handle_shield_time",
            return_value=(now_dt, now_dt + timedelta(hours=24)),
        ):
            EditShieldResource().request(
                id=shield.id,
                bk_biz_id=2,
                begin_time="2026-12-18 20:00:00",
                end_time="2026-12-19 20:00:00",
                cycle_config={"type": 1, "week_list": [], "day_list": [], "begin_time": "", "end_time": ""},
                shield_notice=False,
                description="updated",
                dimension_conditions=new_conds,
            )
        shield.refresh_from_db()
        assert shield.dimension_config["dimension_conditions"] == new_conds
        assert shield.dimension_config["strategy_id"] == 100
        assert "bk_target_ip" not in shield.dimension_config
        assert "device_name" not in shield.dimension_config
        assert "192.0.2.10" in shield.dimension_config["_dimensions"]

    def test_create_issue_shields_partial_failure_and_list_coverage_unknown(self):
        fake_issue = SimpleNamespace(id="issue_s_1", bk_biz_id="2", status=IssueStatus.UNRESOLVED)
        calls = {"n": 0}

        def fake_create_single(bk_biz_id, issue_id, item, operator):
            calls["n"] += 1
            if calls["n"] == 1:
                return {
                    "alert_id": item["alert_id"],
                    "shield_id": 5001,
                    "begin_time": item["begin_time"],
                    "end_time": item["end_time"],
                }
            raise RuntimeError("bad dimension")

        with (
            mock.patch.object(IssueDocument, "get_issue_or_raise", return_value=fake_issue),
            mock.patch("fta_web.issue.followup_resources.get_request_username", return_value="alice"),
            mock.patch("fta_web.issue.followup_resources._create_single_issue_shield", side_effect=fake_create_single),
        ):
            res = CreateIssueShieldsResource().request(
                bk_biz_id=2,
                issue_id="issue_s_1",
                items=[
                    {"alert_id": "a1", "begin_time": "2026-12-18 20:00:00", "end_time": "2026-12-19 20:00:00"},
                    {"alert_id": "a2", "begin_time": "2026-12-18 20:00:00", "end_time": "2026-12-19 20:00:00"},
                ],
            )
        assert len(res["succeeded"]) == 1
        assert res["succeeded"][0]["shield_id"] == 5001
        assert len(res["failed"]) == 1
        assert res["failed"][0]["alert_id"] == "a2"

        # 覆盖率评估：当规则匹配抛出异常时，绝不显示为 unshielded，必须标 unknown
        now_dt = timezone.now()
        s_active = Shield.objects.create(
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
        IssueShieldRelation.objects.create(bk_biz_id=2, issue_id="issue_s_1", shield_id=s_active.id, alert_ids=["a1"])
        alert_1 = _make_fake_alert(alert_id="a1", bk_biz_id=2)
        with (
            mock.patch.object(IssueDocument, "get_issue_or_raise", return_value=fake_issue),
            mock.patch("bkmonitor.documents.alert.AlertDocument.mget", return_value=[alert_1]),
            mock.patch(
                "alarm_backends.service.converge.shield.shield_obj.AlertShieldObj", side_effect=RuntimeError("boom")
            ),
        ):
            cov = ListIssueShieldsResource().request(bk_biz_id=2, issue_id="issue_s_1", alert_ids="a1")

        assert cov["read_partial"] is True
        assert cov["alerts_coverage"][0]["effective_shield_status"] == "unknown"
        assert cov["summary"]["unknown_alert_ids"] == ["a1"]
        assert cov["summary"]["uncovered_alert_ids"] == []


class TestDeadlineRemindersAndLifecycleFR4FR5:
    """FR-4 / FR-5：预期解决时间、通知组解析、至多一次发送、改期/解决/合并取消/重开恢复。"""

    def test_resolve_remind_recipients_merges_group_user_and_assignee(self):
        ug = UserGroup.objects.create(bk_biz_id=2, name="核心值班组", need_duty=False, desc="")
        DutyArrange.objects.create(
            user_group_id=ug.id,
            users=[{"type": "user", "id": "bob"}, {"type": "user", "id": "carol"}],
        )
        users, errors = resolve_remind_recipients(
            bk_biz_id=2,
            remind_receivers=[
                {"type": "group", "id": ug.id},
                {"type": "group", "id": 999999},  # 无效通知组
                {"type": "user", "id": "dave"},
            ],
            assignees=["alice", "bob"],
        )
        assert users == ["alice", "bob", "dave", "carol"]
        assert len(errors) == 1
        assert "999999" in errors[0]

    def test_pre_remind_and_timeout_strictly_at_most_once(self):
        base_now = timezone.now().replace(microsecond=0)
        due_time = base_now + timedelta(minutes=30)
        sched, imm = upsert_reminder_schedule(
            bk_biz_id=2,
            issue_id="issue_rem_1",
            operator="alice",
            expected_resolve_time=due_time,
            remind_receivers=[{"type": "user", "id": "bob"}],
        )
        assert imm is False
        assert sched.schedule_version == 1

        fake_issue = SimpleNamespace(
            id="issue_rem_1",
            bk_biz_id="2",
            name="磁盘满",
            status=IssueStatus.UNRESOLVED,
            assignee=["alice"],
        )
        sent_calls = []

        def fake_send_msg(**kwargs):
            sent_calls.append(kwargs)
            return {"username_check": {"invalid": []}, "message_detail": {}}

        with (
            mock.patch.object(IssueDocument, "get_issue_or_raise", return_value=fake_issue),
            mock.patch("core.drf_resource.api.cmsi.send_msg", side_effect=fake_send_msg),
        ):
            # 到期前 10 分钟：触发一次到期前提醒
            t_pre = due_time - timedelta(minutes=10)
            s1 = dispatch_due_issue_reminders(now=t_pre, issue_id="issue_rem_1")
            s2 = dispatch_due_issue_reminders(now=t_pre + timedelta(minutes=1), issue_id="issue_rem_1")
            assert s1["pre_reminded"] == 1
            assert s2["pre_reminded"] == 0
            assert len(sent_calls) == 1
            assert "alice" in sent_calls[0]["receiver__username"]
            assert "bob" in sent_calls[0]["receiver__username"]

            # 到达超时点：触发一次独立超时通知，随后停用不再重复
            t_due = due_time + timedelta(minutes=1)
            s3 = dispatch_due_issue_reminders(now=t_due, issue_id="issue_rem_1")
            s4 = dispatch_due_issue_reminders(now=t_due + timedelta(minutes=5), issue_id="issue_rem_1")
            assert s3["timeout_notified"] == 1
            assert s4["timeout_notified"] == 0
            assert len(sent_calls) == 2

    def test_update_deadline_reschedules_without_touching_shield_and_short_window_immediate(self):
        base_now = timezone.now().replace(microsecond=0)
        sched, imm1 = upsert_reminder_schedule(
            bk_biz_id=2,
            issue_id="issue_resched_1",
            operator="alice",
            expected_resolve_time=base_now + timedelta(hours=5),
            remind_receivers=[{"type": "user", "id": "alice"}],
            now=base_now,
        )
        assert imm1 is False

        # 仅改提醒人不递增版本
        sched2, imm2 = upsert_reminder_schedule(
            bk_biz_id=2,
            issue_id="issue_resched_1",
            operator="alice",
            remind_receivers=[{"type": "user", "id": "bob"}],
            update_deadline=False,
            update_receivers=True,
            now=base_now,
        )
        assert sched2.schedule_version == 1
        assert imm2 is False

        # 改期到 10 分钟后：递增版本且触发立即提醒
        sched3, imm3 = upsert_reminder_schedule(
            bk_biz_id=2,
            issue_id="issue_resched_1",
            operator="alice",
            expected_resolve_time=base_now + timedelta(minutes=10),
            update_deadline=True,
            update_receivers=False,
            now=base_now,
        )
        assert sched3.schedule_version == 2
        assert imm3 is True

        # 通过 Web Resource 改期：调用 api.issue.update_deadline 并返回序列化提醒状态
        fake_issue = SimpleNamespace(
            id="issue_resched_1",
            bk_biz_id="2",
            status=IssueStatus.UNRESOLVED,
            expected_resolve_time=int((base_now + timedelta(hours=4)).timestamp()),
        )
        new_due_ts = int((base_now + timedelta(hours=8)).timestamp())
        with (
            mock.patch.object(IssueDocument, "get_issue_or_raise", return_value=fake_issue),
            mock.patch("fta_web.issue.followup_resources.get_request_username", return_value="alice"),
            mock.patch(
                "fta_web.issue.followup_resources.api.issue.update_deadline",
                return_value={"expected_resolve_time": new_due_ts, "activities": []},
            ),
        ):
            web_res = UpdateIssueDeadlineResource().request(
                bk_biz_id=2,
                issue_id="issue_resched_1",
                expected_resolve_time=new_due_ts,
                remind_receivers=[{"type": "user", "id": "carol"}],
            )
        assert web_res["expected_resolve_time"] == new_due_ts
        assert web_res["reminder"]["remind_receivers"] == [{"type": "user", "id": "carol"}]

    def test_cancel_on_merge_and_reactivate_expired_no_backfill(self):
        base_now = timezone.now().replace(microsecond=0)
        sched, _ = upsert_reminder_schedule(
            bk_biz_id=2,
            issue_id="issue_member_1",
            operator="alice",
            expected_resolve_time=base_now + timedelta(hours=2),
            remind_receivers=[{"type": "user", "id": "alice"}],
            now=base_now,
        )
        assert sched.is_active is True

        cancelled = cancel_reminders_for_issues(["issue_member_1"])
        assert cancelled == 1
        sched.refresh_from_db()
        assert sched.is_active is False

        # 过期后重新打开：展示超时，但绝不补发旧通知
        fake_reopened = SimpleNamespace(id="issue_member_1", status=IssueStatus.UNRESOLVED)
        after_due = base_now + timedelta(hours=3)
        reactivate_reminder_for_issue(fake_reopened, now=after_due)
        sched.refresh_from_db()
        assert sched.is_active is False
        assert is_issue_overdue(IssueStatus.UNRESOLVED, sched.expected_resolve_time, now=after_due) is True


class TestWeComNoticeEntryFR2:
    """FR-2：企微通知卡片/Markdown 模板新增「跟进处理」及代理路由映射。"""

    def test_event_center_proxy_action_mappings_include_followup(self):
        assert BATCH_ACTION_TO_AUTO_SHOW_ACTION["followup"] == "followup"
        assert AUTO_SHOW_ACTION_TO_BATCH_ACTION["followup"] == "followup"

    def test_layouts_templates_render_valid_json_for_single_and_summary_alerts(self):
        ctx_single = {
            "alarm": SimpleNamespace(
                level=1,
                redirect_infos=[],
                quick_ack_url="https://example.test/?autoShowAlertAction=confirm",
                quick_shield_url="https://example.test/?autoShowAlertAction=shield",
                quick_followup_url="https://example.test/?autoShowAlertAction=followup",
            ),
            "level_name": "致命",
            "alert": SimpleNamespace(alert_name="测试告警"),
            "user_content": "详情内容",
            "notice_way": "qy_weixin",
            "mentioned_users": "",
        }
        rendered_cn = AlarmNoticeTemplate("notice/abnormal/action/layouts_content.jinja").render(ctx_single)
        parsed_cn = json.loads(rendered_cn)
        action_bar = parsed_cn[-1]
        assert action_bar["num_inline"] == 3
        assert action_bar["weight"] == [1, 1, 1]
        assert [c["text"] for c in action_bar["components"]] == ["告警确认", "告警屏蔽", "跟进处理"]

        # 汇总通知：屏蔽按钮隐藏，保留「告警确认」和「跟进处理」
        ctx_summary = {
            **ctx_single,
            "alarm": SimpleNamespace(
                level=2,
                redirect_infos=[],
                quick_ack_url="https://example.test/?autoShowAlertAction=confirm",
                quick_shield_url=None,
                quick_followup_url="https://example.test/?autoShowAlertAction=followup",
            ),
        }
        rendered_summary = AlarmNoticeTemplate("notice/abnormal/action/layouts_content_en.jinja").render(ctx_summary)
        parsed_summary = json.loads(rendered_summary)
        action_bar_en = parsed_summary[-1]
        assert action_bar_en["num_inline"] == 2
        assert action_bar_en["weight"] == [1, 1]
        assert [c["text"] for c in action_bar_en["components"]] == ["Ack alarm", "Follow up"]

    def test_markdown_templates_include_followup_link(self):
        ctx = {
            "alarm": SimpleNamespace(
                level=1,
                detail_url="https://example.test/?collectId=1",
                link_layouts=False,
                quick_ack_url="https://example.test/?autoShowAlertAction=confirm",
                quick_shield_url=None,
                quick_followup_url="https://example.test/?autoShowAlertAction=followup",
                redirect_infos=[],
            ),
            "level_name": "致命",
            "alert": SimpleNamespace(alert_name="测试告警"),
            "user_content": "内容",
            "notice_way": "qy_weixin",
            "mentioned_users": "",
        }
        md_cn = AlarmNoticeTemplate("notice/abnormal/action/markdown_content.jinja").render(ctx)
        md_en = AlarmNoticeTemplate("notice/abnormal/action/markdown_content_en.jinja").render(ctx)
        assert "[跟进处理](https://example.test/?autoShowAlertAction=followup)" in md_cn
        assert "[告警屏蔽]" not in md_cn
        assert "[Follow up](https://example.test/?autoShowAlertAction=followup)" in md_en

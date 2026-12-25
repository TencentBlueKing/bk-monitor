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
from unittest.mock import MagicMock, patch

import pytest
from django.db import connections, router
from django.utils import timezone

from bkmonitor.documents.base import BulkActionType
from bkmonitor.documents.issue import IssueDocument, IssueNotFoundError, migrate_legacy_active_issues
from bkmonitor.issue_followup.alert_relation import (
    append_issue_id_to_alert_doc,
    build_alert_issue_append_doc,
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
    IssueReminderSchedule,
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
    _create_single_issue_shield,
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

    def test_append_issue_id_preserves_single_issue_id_and_uses_scripted_update_on_real_index(self):
        """向前兼容 + 并发安全 + 跨天防幽灵文档：必须使用真实 _index 与 painless script UPDATE。"""
        alert = _make_fake_alert(alert_id="17000000001", issue_id="issue_auto_1", issue_ids=["issue_auto_1"])
        alert.meta = SimpleNamespace(index="bkfta_alert_20261221_0")
        captured_docs = []
        captured_actions = []

        def fake_bulk_create(docs, action=None, **kwargs):
            captured_docs.extend(docs)
            captured_actions.append(action)

        with mock.patch("bkmonitor.documents.alert.AlertDocument.bulk_create", side_effect=fake_bulk_create):
            merged = append_issue_id_to_alert_doc("17000000001", "issue_manual_2", alert=alert, bk_biz_id=2)

        assert merged == ["issue_auto_1", "issue_manual_2"]
        assert alert.issue_id == "issue_auto_1"
        assert alert.issue_ids == ["issue_auto_1", "issue_manual_2"]
        assert captured_actions == [BulkActionType.UPDATE]
        assert len(captured_docs) == 1
        action_body = captured_docs[0].prepare_action(action=BulkActionType.UPDATE)
        assert action_body["_op_type"] == "update"
        assert action_body["_index"] == "bkfta_alert_20261221_0"
        assert action_body["retry_on_conflict"] == 3
        assert "script" in action_body
        assert "doc" not in action_body
        assert action_body["script"]["params"]["primary_issue_id"] == "issue_auto_1"
        assert action_body["script"]["params"]["issue_ids"] == ["issue_auto_1", "issue_manual_2"]

    def test_append_issue_id_skips_es_write_when_live_alert_missing_no_ghost_upsert(self):
        """ES 查无此告警时绝不盲目 UPSERT 造跨天残缺幽灵文档。"""
        with (
            mock.patch(
                "bkmonitor.issue_followup.alert_relation._resolve_alert_live_doc",
                return_value=(None, None, None, None),
            ),
            mock.patch("bkmonitor.documents.alert.AlertDocument.bulk_create") as mock_bulk,
        ):
            merged = append_issue_id_to_alert_doc("17000000009", "issue_manual_x", alert=None, bk_biz_id=2)
        assert merged == ["issue_manual_x"]
        mock_bulk.assert_not_called()

    def test_build_alert_issue_append_doc_preserves_target_index(self):
        doc = build_alert_issue_append_doc(
            "17000000002", "i_main", ["i_main", "i_sub"], target_index="bkfta_alert_today"
        )
        body = doc.prepare_action(action=BulkActionType.UPDATE)
        assert body["_index"] == "bkfta_alert_today"
        assert body["script"]["params"]["issue_ids"] == ["i_main", "i_sub"]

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
        alert.meta = SimpleNamespace(index="bkfta_alert_20261221_0")
        due_ts = int((timezone.now() + timedelta(hours=24)).timestamp())

        def fake_create_from_alert(**kwargs):
            return {
                "issue_id": kwargs.get("issue_id") or "issue_new_101",
                "bk_biz_id": 2,
                "name": kwargs["name"],
                "status": IssueStatus.UNRESOLVED,
                "source": IssueSource.MANUAL,
                "assignee": kwargs["assignee"],
                "expected_resolve_time": due_ts,
            }

        with (
            mock.patch("fta_web.issue.followup_resources._fetch_alert_in_biz", return_value=alert),
            mock.patch("fta_web.issue.followup_resources.get_request_username", return_value="alice"),
            mock.patch(
                "api.issue.default.CreateFromAlertResource.request", side_effect=fake_create_from_alert
            ) as m_create,
            mock.patch("bkmonitor.documents.alert.AlertDocument.bulk_create"),
            patch("fta_web.issue.followup_resources._ensure_downtime_permission"),
            patch("fta_web.issue.followup_resources.IssueActivityDocument.bulk_create"),
            patch(
                "monitor_web.shield.resources.backend_resources.AddShieldResource.request",
                side_effect=[RuntimeError("shield down"), {"id": 1}, {"id": 2}],
            ) as add,
        ):
            shield = {"enabled": True, "begin_time": "2026-01-01 00:00:00", "end_time": "2026-01-01 01:00:00"}
            params = dict(
                bk_biz_id=2, alert_id=alert.id, name="跟进测试", client_request_id="req-idem-001", shield=shield
            )
            res1 = CreateIssueFromAlertResource().request(**params)
            issue_id = res1["issue_id"]
            assert res1["created"] and res1["associated"]
            assert res1["shield_result"]["status"] == "failed"
            assert IssueAlertRelation.objects.filter(bk_biz_id=2, alert_id=alert.id, issue_id=issue_id).exists()

            issue = SimpleNamespace(
                id=issue_id, bk_biz_id="2", name="跟进测试", status=IssueStatus.UNRESOLVED, assignee=["alice"]
            )
            with patch.object(IssueDocument, "get_issue_or_raise", return_value=issue):
                retry = CreateIssueFromAlertResource().request(**params)
                assert retry["created"] is False
                assert retry["issue_id"] == issue_id
                assert retry["shield_result"]["status"] == "succeeded"
                assert retry["shield_result"]["shield_id"] == 1
                # 详情页为另一条告警新增屏蔽，仍须复用原请求创建的规则。
                _create_single_issue_shield(2, issue_id, {**shield, "alert_id": "other"}, "alice")
                replay = CreateIssueFromAlertResource().request(**params)
                assert replay["shield_result"] == retry["shield_result"]
            assert add.call_count == 3
            assert m_create.call_count == 1

    @pytest.mark.parametrize("visible", [True, False])
    def test_retry_uses_reserved_deadline_and_recovers_schedule(self, visible):
        """首次 RPC 超时可能发生在 ES 落盘之前或之后。两条路径共用同一份预占期限。"""
        now = timezone.now().replace(microsecond=0)
        alert = _make_fake_alert()
        params = dict(bk_biz_id=2, alert_id=alert.id, client_request_id="retry-default")
        with (
            patch("fta_web.issue.followup_resources._fetch_alert_in_biz", return_value=alert),
            patch("fta_web.issue.followup_resources.get_request_username", return_value="tester"),
            patch("api.issue.default.CreateFromAlertResource.request") as create,
            patch("fta_web.issue.followup_resources.link_alert_to_issue") as link,
            patch("fta_web.issue.followup_resources.time") as clock,
            patch.object(IssueDocument, "get_issue_or_raise") as lookup,
        ):
            clock.time.return_value = now.timestamp()
            create.side_effect = TimeoutError()
            with pytest.raises(TimeoutError):
                CreateIssueFromAlertResource().request(**params)
            schedule = IssueReminderSchedule.objects.get(create_request_id=params["client_request_id"])
            assert not schedule.is_active
            issue = SimpleNamespace(id=schedule.issue_id, name="sample", status=IssueStatus.UNRESOLVED, assignee=[])
            if visible:
                lookup.return_value = issue
            else:
                lookup.side_effect = IssueNotFoundError()
            clock.time.return_value += 1800
            create.side_effect = lambda **kwargs: dict(kwargs, status=IssueStatus.UNRESOLVED)
            result = CreateIssueFromAlertResource().request(**params)
            schedule.refresh_from_db()
            assert result["associated"] and schedule.is_active
            link.assert_called_once()
            assert create.call_count == (1 if visible else 2)
            due = int((now + timedelta(hours=24)).timestamp())
            assert create.call_args.kwargs["expected_resolve_time"] == result["expected_resolve_time"] == due
            assert int(schedule.expected_resolve_time.timestamp()) == due

    def test_overlapping_create_does_not_reset_claimed_reminder(self):
        """首个 RPC 返回前，重试先完成补建并派发提醒，随后原请求才恢复执行。"""
        now = timezone.now().replace(microsecond=0)
        due = now + timedelta(minutes=10)
        alert = _make_fake_alert()
        params = dict(
            bk_biz_id=2, alert_id=alert.id, client_request_id="overlap", expected_resolve_time=int(due.timestamp())
        )
        created_ids = []

        def create(**kwargs):
            created_ids.append(kwargs["issue_id"])
            if len(created_ids) == 1:
                CreateIssueFromAlertResource().request(**params)
                assert send.call_count == 1
            return dict(kwargs, status=IssueStatus.UNRESOLVED)

        with (
            patch("fta_web.issue.followup_resources._fetch_alert_in_biz", return_value=alert),
            patch("fta_web.issue.followup_resources.get_request_username", return_value="tester"),
            patch("api.issue.default.CreateFromAlertResource.request", side_effect=create),
            patch("fta_web.issue.followup_resources.link_alert_to_issue"),
            patch.object(IssueDocument, "get_issue_or_raise", side_effect=IssueNotFoundError()),
            patch("bkmonitor.issue_followup.reminder.send_issue_reminder_notice", return_value=(True, "")) as send,
        ):
            result = CreateIssueFromAlertResource().request(**params)
            issue_id = result["issue_id"]
            assert created_ids == [issue_id, issue_id]
            issue = SimpleNamespace(id=issue_id, status=IssueStatus.UNRESOLVED)
            for at in (now, due, due):
                dispatch_due_issue_reminders(now=at, issue_id=issue_id, known_issues={issue_id: issue})
            assert [call.kwargs["notice_kind"] for call in send.call_args_list] == ["pre_remind", "timeout"]

    def test_create_from_alert_link_failure_exposes_issue_id_in_data_for_retry(self):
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
            mock.patch("api.issue.default.CreateFromAlertResource.request", return_value=create_resp),
            mock.patch("fta_web.issue.followup_resources.link_alert_to_issue", side_effect=RuntimeError("es timeout")),
        ):
            with pytest.raises(IssueAlertLinkFailedError) as exc_info:
                CreateIssueFromAlertResource().request(bk_biz_id=2, alert_id="a_link_fail", name="建单后关联失败")
            assert exc_info.value.data["issue_id"] == "issue_created_before_fail"

    def test_create_from_alert_shield_enforces_manage_downtime_permission(self):
        """无屏蔽管理权限时，建单与关联仍成功，屏蔽结果报 failed 而非绕过 IAM。"""
        alert = _make_fake_alert(alert_id="a_no_downtime", bk_biz_id=2)
        alert.meta = SimpleNamespace(index="bkfta_alert_20261221_0")
        create_resp = {
            "issue_id": "issue_no_dt_1",
            "bk_biz_id": 2,
            "name": "无屏蔽权限测试",
            "status": IssueStatus.UNRESOLVED,
            "source": IssueSource.MANUAL,
            "assignee": ["alice"],
            "expected_resolve_time": int((timezone.now() + timedelta(hours=24)).timestamp()),
        }
        with (
            mock.patch("fta_web.issue.followup_resources._fetch_alert_in_biz", return_value=alert),
            mock.patch("fta_web.issue.followup_resources.get_request_username", return_value="alice"),
            mock.patch("api.issue.default.CreateFromAlertResource.request", return_value=create_resp),
            mock.patch("bkmonitor.documents.alert.AlertDocument.bulk_create"),
            mock.patch("fta_web.issue.followup_resources.Permission.is_allowed_by_biz", return_value=False),
            mock.patch("monitor_web.shield.resources.backend_resources.AddShieldResource.request") as mock_add_shield,
        ):
            res = CreateIssueFromAlertResource().request(
                bk_biz_id=2,
                alert_id="a_no_downtime",
                name="无屏蔽权限测试",
                shield={
                    "enabled": True,
                    "begin_time": "2026-12-18 20:00:00",
                    "end_time": "2026-12-19 20:00:00",
                },
            )
        assert res["associated"] is True
        assert res["shield_result"]["status"] == "failed"
        assert "屏蔽管理权限" in res["shield_result"]["error"]
        mock_add_shield.assert_not_called()

    def test_link_alert_checks_biz_before_frozen_no_cross_biz_leak(self):
        """跨业务传入已冻结子 Issue 时应先抛 IssueNotFoundError，而非泄露冻结状态。"""
        alert = _make_fake_alert(alert_id="a_cross_biz_1", bk_biz_id=2)
        with (
            mock.patch("fta_web.issue.followup_resources._fetch_alert_in_biz", return_value=alert),
            mock.patch("fta_web.issue.followup_resources.get_request_username", return_value="alice"),
            mock.patch.object(IssueDocument, "get_issue_or_raise", side_effect=IssueNotFoundError("not found")),
            mock.patch("fta_web.issue.followup_resources.IssueMergeResolver.assert_not_frozen") as mock_frozen,
        ):
            with pytest.raises(IssueNotFoundError):
                LinkAlertToIssueResource().request(
                    bk_biz_id=2, alert_id="a_cross_biz_1", issue_id="other_biz_frozen_issue"
                )
        mock_frozen.assert_not_called()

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
                "host": "host-a",
                "device_name": "eth0",
                "_dimensions": "host=host-a,device_name=eth0",
            },
            notice_config={},
            description="old",
            is_quick=True,
        )
        new_conds = [{"key": "host", "method": "eq", "value": ["host-a"], "condition": "and"}]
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
        assert "host" not in shield.dimension_config
        assert "device_name" not in shield.dimension_config
        assert "host-a" in shield.dimension_config["_dimensions"]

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

        # 覆盖率评估：web role 委派 api.issue.evaluate_shield_coverage；过滤跨业务告警；RPC 异常降级 unknown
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
        alert_other_biz = _make_fake_alert(alert_id="a_other", bk_biz_id=999)
        with (
            mock.patch.object(IssueDocument, "get_issue_or_raise", return_value=fake_issue),
            mock.patch("bkmonitor.documents.alert.AlertDocument.mget", return_value=[alert_1, alert_other_biz]),
            mock.patch(
                "api.issue.default.EvaluateShieldCoverageResource.request",
                side_effect=RuntimeError("api unavailable"),
            ) as mock_eval,
        ):
            cov = ListIssueShieldsResource().request(bk_biz_id=2, issue_id="issue_s_1", alert_ids="a1,a_other")

        # 确认跨业务告警 a_other 被拦截，不透传给评估接口也不出现在结果中
        assert mock_eval.call_args.kwargs["alert_ids"] == ["a1"]
        assert cov["read_partial"] is True
        assert [a["alert_id"] for a in cov["alerts_coverage"]] == ["a1"]
        assert cov["alerts_coverage"][0]["effective_shield_status"] == "unknown"
        assert cov["summary"]["unknown_alert_ids"] == ["a1"]
        assert cov["summary"]["uncovered_alert_ids"] == []

    def test_edit_alert_shield_rejects_empty_dimension_conditions(self):
        """显式传 dimension_conditions=[] 必须被拒绝，防止静默扩大屏蔽范围到整条策略。"""
        slz = EditShieldResource.RequestSerializer(
            data={
                "id": 1,
                "bk_biz_id": 2,
                "begin_time": "2026-12-18 20:00:00",
                "end_time": "2026-12-19 20:00:00",
                "cycle_config": {"type": 1},
                "shield_notice": False,
                "dimension_conditions": [],
            }
        )
        assert not slz.is_valid()
        assert "dimension_conditions" in slz.errors


class TestDeadlineRemindersAndLifecycleFR4FR5:
    """FR-4 / FR-5：预期解决时间、通知组解析、至多一次发送、改期/解决/合并取消/重开恢复。"""

    def test_resolve_remind_recipients_merges_group_cmdb_role_user_and_assignee(self):
        ug = UserGroup.objects.create(bk_biz_id=2, name="核心值班组", need_duty=False, desc="")
        DutyArrange.objects.create(user_group_id=ug.id, users=[])
        DutyArrange.objects.create(
            user_group_id=ug.id,
            users=[{"type": "user", "id": "bob"}, {"type": "group", "id": "bk_biz_maintainer"}],
        )
        with mock.patch(
            "bkmonitor.issue_followup.reminder._get_biz_role_users",
            return_value={"bk_biz_maintainer": ["carol", "bob"]},
        ):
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

    def test_dispatch_grace_window_and_known_issues_and_failed_send_no_timestamp(self):
        """ES refresh 宽限期内不误失活；known_issues 直发不查 ES；发送失败不写 pre_reminded_time。"""
        base_now = timezone.now().replace(microsecond=0)
        due_time = base_now + timedelta(minutes=10)
        sched, imm = upsert_reminder_schedule(
            bk_biz_id=2,
            issue_id="issue_grace_1",
            operator="alice",
            expected_resolve_time=due_time,
            remind_receivers=[{"type": "user", "id": "alice"}],
            now=base_now,
        )
        assert imm is True

        # 1. 后台扫描在刚创建 120s 内遇 IssueNotFoundError：跳过重试，不置 is_active=False
        with mock.patch.object(IssueDocument, "get_issue_or_raise", side_effect=IssueNotFoundError("not refreshed")):
            s_grace = dispatch_due_issue_reminders(now=base_now, issue_id="issue_grace_1")
        sched.refresh_from_db()
        assert s_grace["cancelled"] == 0
        assert sched.is_active is True

        # 2. 透传 known_issues 时绕过 ES search，发送失败则记录 last_error 且 pre_reminded_time 保持 None
        known = SimpleNamespace(
            id="issue_grace_1", bk_biz_id="2", name="刚建单", status=IssueStatus.UNRESOLVED, assignee=["alice"]
        )
        with (
            mock.patch.object(IssueDocument, "get_issue_or_raise", side_effect=AssertionError("should not query ES")),
            mock.patch("core.drf_resource.api.cmsi.send_msg", side_effect=RuntimeError("cmsi error")),
        ):
            s_fail = dispatch_due_issue_reminders(
                now=base_now, issue_id="issue_grace_1", known_issues={"issue_grace_1": known}
            )
        sched.refresh_from_db()
        assert s_fail["failed"] == 1
        assert sched.pre_reminded_version == sched.schedule_version
        assert sched.pre_reminded_time is None
        assert "cmsi error" in sched.last_error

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
                "api.issue.default.UpdateDeadlineResource.request",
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

    def test_converge_templates_include_followup_and_hide_when_disallowed(self):
        ctx_allowed = {
            "alarm": SimpleNamespace(
                level=1,
                collect_count=5,
                detail_url="https://example.test/?collectId=99",
                example_detail_url="https://example.test/?collectId=100",
                quick_followup_url="https://example.test/?collectId=99&autoShowAlertAction=followup",
            ),
            "level_name": "致命",
            "alert": SimpleNamespace(alert_name="汇总代表告警"),
            "user_content": "内容",
        }
        md_cn = AlarmNoticeTemplate("notice/abnormal/converge/markdown_content.jinja").render(ctx_allowed)
        md_en = AlarmNoticeTemplate("notice/abnormal/converge/markdown_content_en.jinja").render(ctx_allowed)
        wx_cn = AlarmNoticeTemplate("notice/abnormal/converge/weixin_content.jinja").render(ctx_allowed)
        wx_en = AlarmNoticeTemplate("notice/abnormal/converge/weixin_content_en.jinja").render(ctx_allowed)
        assert "[跟进处理](https://example.test/?collectId=99&autoShowAlertAction=followup)" in md_cn
        assert "[Follow up](https://example.test/?collectId=99&autoShowAlertAction=followup)" in md_en
        assert "https://example.test/?collectId=99&autoShowAlertAction=followup" in wx_cn
        assert "https://example.test/?collectId=99&autoShowAlertAction=followup" in wx_en

        ctx_disallowed = {
            **ctx_allowed,
            "alarm": SimpleNamespace(
                level=2,
                collect_count=5,
                detail_url="https://example.test/?collectId=99",
                example_detail_url="https://example.test/?collectId=100",
                quick_followup_url=None,
            ),
        }
        assert "跟进处理" not in AlarmNoticeTemplate("notice/abnormal/converge/markdown_content.jinja").render(
            ctx_disallowed
        )
        assert "Follow up" not in AlarmNoticeTemplate("notice/abnormal/converge/markdown_content_en.jinja").render(
            ctx_disallowed
        )
        assert "跟进处理" not in AlarmNoticeTemplate("notice/abnormal/converge/weixin_content.jinja").render(
            ctx_disallowed
        )
        assert "Follow up" not in AlarmNoticeTemplate("notice/abnormal/converge/weixin_content_en.jinja").render(
            ctx_disallowed
        )


class TestReviewRegressionRealTypes:
    """针对外部 Review 发现的真实类型/路由/并发/状态机边界的回归测试。"""

    def test_attrlist_in_normalize_and_append_never_writes_empty_brackets(self):
        from elasticsearch_dsl.utils import AttrList

        assert normalize_alert_issue_ids(None, AttrList([])) == []
        assert normalize_alert_issue_ids(AttrList([]), AttrList([])) == []
        assert normalize_alert_issue_ids(AttrList(["A"]), AttrList(["A", "B"])) == ["A", "B"]

        mock_alert = SimpleNamespace(
            id="alert-attrlist-1",
            issue_id=None,
            issue_ids=AttrList([]),
            meta=SimpleNamespace(index="v2_alert_20261222"),
            event=SimpleNamespace(bk_biz_id=2),
        )
        captured_docs = []
        with patch(
            "bkmonitor.documents.alert.AlertDocument.bulk_create",
            side_effect=lambda docs, **kw: captured_docs.extend(docs),
        ):
            merged = append_issue_id_to_alert_doc("alert-attrlist-1", "ISSUE-C", alert=mock_alert, bk_biz_id=2)

        assert merged == ["ISSUE-C"]
        assert mock_alert.issue_id == "ISSUE-C"
        assert mock_alert.issue_ids == ["ISSUE-C"]
        assert captured_docs[0]._es_update_script["params"]["primary_issue_id"] == "ISSUE-C"
        assert captured_docs[0]._es_update_script["params"]["issue_ids"] == ["ISSUE-C"]

    def test_attrdict_buckets_work_in_alert_trend_issue_stats_and_log_content(self):
        from elasticsearch_dsl.utils import AttrDict
        from fta_web.alert.handlers.alert import AlertQueryHandler
        from fta_web.issue.handlers.issue import IssueQueryHandler
        from fta_web.issue.resources import IssueLogContentResource

        # 1) AlertQueryHandler._get_buckets with real AttrDict
        handler = object.__new__(AlertQueryHandler)
        out = {}
        agg_node = AttrDict(
            {
                "issue_id": AttrDict(
                    {
                        "buckets": AttrDict(
                            {
                                "ISSUE-1": AttrDict({"doc_count": 3}),
                                "ISSUE-2": AttrDict({"doc_count": 5}),
                            }
                        )
                    }
                )
            }
        )
        handler._get_buckets(out, {}, agg_node, ["issue_id"])
        assert out[(("issue_id", "ISSUE-1"),)].doc_count == 3
        assert out[(("issue_id", "ISSUE-2"),)].doc_count == 5

        # 2) IssueQueryHandler._fill_anomaly_message with real AttrDict buckets
        issue_handler = object.__new__(IssueQueryHandler)
        issue_handler.bk_biz_id = 2
        issue_handler._merge_ctx = None
        fake_res = SimpleNamespace(
            aggs=AttrDict(
                {
                    "issues_by_display": AttrDict(
                        {
                            "buckets": AttrDict(
                                {
                                    "ISSUE-1": AttrDict(
                                        {
                                            "doc_count": 4,
                                            "latest_alert": AttrDict(
                                                {
                                                    "hits": AttrDict(
                                                        {
                                                            "hits": [
                                                                AttrDict(
                                                                    {
                                                                        "_source": {
                                                                            "event": {"description": "CPU > 90%"},
                                                                        }
                                                                    }
                                                                )
                                                            ]
                                                        }
                                                    )
                                                }
                                            ),
                                        }
                                    ),
                                    "ISSUE-2": AttrDict(
                                        {
                                            "doc_count": 0,
                                            "latest_alert": AttrDict({"hits": AttrDict({"hits": []})}),
                                        }
                                    ),
                                }
                            )
                        }
                    )
                }
            )
        )
        fill_result = {}
        with patch("fta_web.issue.handlers.issue.AlertDocument.search") as mock_search:
            mock_s = MagicMock()
            mock_s.filter.return_value = mock_s
            mock_s.__getitem__.return_value.execute.return_value = fake_res
            mock_search.return_value = mock_s
            issue_handler._fill_anomaly_message(["ISSUE-1", "ISSUE-2"], 1700000000, 1700003600, fill_result)
        assert fill_result["alert_count_map"]["ISSUE-1"] == 4
        assert fill_result["anomaly_message_map"]["ISSUE-1"] == "CPU > 90%"
        assert fill_result["alert_count_map"]["ISSUE-2"] == 0

        # 3) IssueLogContentResource with real AttrDict buckets
        fake_issue_hit = SimpleNamespace(
            meta=SimpleNamespace(id="ISSUE-LOG-1"),
            strategy_id="100",
            first_alert_time=1700000000,
        )
        fake_alert_data = SimpleNamespace(
            aggs=AttrDict(
                {
                    "issues": AttrDict(
                        {
                            "buckets": AttrDict(
                                {
                                    "ISSUE-LOG-1": AttrDict(
                                        {
                                            "latest_alert": AttrDict(
                                                {
                                                    "hits": AttrDict(
                                                        {
                                                            "hits": [
                                                                AttrDict(
                                                                    {
                                                                        "_source": {
                                                                            "id": "a-log-1",
                                                                            "begin_time": 1700000000,
                                                                            "latest_time": 1700000010,
                                                                            "event": {
                                                                                "bk_biz_id": 2,
                                                                                "time": 1700000000,
                                                                            },
                                                                        }
                                                                    }
                                                                )
                                                            ]
                                                        }
                                                    )
                                                }
                                            )
                                        }
                                    )
                                }
                            )
                        }
                    )
                }
            )
        )
        mock_issue_s = MagicMock()
        mock_issue_s.filter.return_value = mock_issue_s
        mock_issue_s.source.return_value = mock_issue_s
        mock_issue_s.params.return_value = mock_issue_s
        mock_issue_s.execute.return_value = SimpleNamespace(hits=[fake_issue_hit])

        mock_alert_s = MagicMock()
        mock_alert_s.filter.return_value = mock_alert_s
        mock_alert_s.__getitem__.return_value.execute.return_value = fake_alert_data

        with (
            patch("fta_web.issue.resources.IssueDocument.search", return_value=mock_issue_s),
            patch("fta_web.issue.resources.AlertDocument.search", return_value=mock_alert_s),
            patch(
                "fta_web.issue.resources.QueryConfigModel.objects.filter",
                return_value=MagicMock(values=MagicMock(return_value=[])),
            ),
            patch(
                "fta_web.issue.resources.get_alert_relation_info",
                return_value="matched log line",
            ) as mock_rel_info,
        ):
            res = IssueLogContentResource().perform_request({"bk_biz_ids": [2], "issue_ids": ["ISSUE-LOG-1"]})
        assert mock_rel_info.called
        assert res["ISSUE-LOG-1"] == {"log_content": "matched log line"}

    def test_alert_query_handler_preserves_or_and_no_double_transform(self):
        from elasticsearch_dsl import Search
        from fta_web.alert.handlers.alert import AlertQueryHandler

        handler = object.__new__(AlertQueryHandler)
        handler.bk_biz_ids = [2]
        handler.authorized_bizs = [2]
        handler.start_time = 1700000000
        handler.end_time = 1700003600
        handler.page = 1
        handler.page_size = 10
        handler.query_context = {}
        handler.partial_reasons = []
        handler.query_transformer = MagicMock()
        handler.query_transformer.transform_condition_fields.side_effect = lambda conds: conds

        # 1) status=ABNORMAL OR issue_id=I-1 must stay OR (bool.should)
        handler.conditions = [
            {"key": "status", "origin_key": "status", "method": "eq", "value": ["ABNORMAL"], "condition": "and"},
            {"key": "issue_id", "origin_key": "issue_id", "method": "eq", "value": ["I-1"], "condition": "or"},
        ]
        s = handler.add_conditions(Search())
        dsl = s.to_dict()
        # No double transform when conditions=None
        assert handler.query_transformer.transform_condition_fields.call_count == 0
        filters = dsl["query"]["bool"]["filter"]
        assert len(filters) == 1
        assert "should" in filters[0]["bool"]
        assert len(filters[0]["bool"]["should"]) == 2

        # 2) action_name must not be double-transformed (stays origin_key=action_name, key=id)
        handler.conditions = [
            {"key": "id", "origin_key": "action_name", "method": "eq", "value": ["通知套餐"], "condition": "and"},
        ]
        with patch("fta_web.alert.handlers.alert.get_alert_ids_by_action_name", return_value=["a-1"]) as mock_fn:
            s2 = handler.add_conditions(Search())
        assert mock_fn.called
        assert handler.query_transformer.transform_condition_fields.call_count == 0
        assert s2.to_dict()["query"]["bool"]["filter"] == [{"ids": {"values": ["a-1"]}}]

        # 3) issue_id neq produces must_not
        handler.conditions = [
            {"key": "issue_id", "origin_key": "issue_id", "method": "neq", "value": ["I-NEG"], "condition": "and"},
        ]
        s3 = handler.add_conditions(Search())
        assert "must_not" in s3.to_dict()["query"]["bool"]["filter"][0]["bool"]

    def test_edit_and_followup_shield_reject_empty_value_and_invalid_regex(self):
        from monitor_web.shield.resources.backend_resources import EditShieldResource
        from fta_web.issue.followup_resources import FollowUpShieldItemSerializer, InlineShieldConfigSerializer

        base_edit = {
            "id": 1,
            "bk_biz_id": 2,
            "begin_time": "2026-12-22 10:00:00",
            "end_time": "2026-12-22 12:00:00",
            "cycle_config": {"type": 1, "week_list": [], "day_list": [], "begin_time": "", "end_time": ""},
            "shield_notice": False,
            "description": "test",
        }
        # Empty value with neq/exclude must be rejected
        slz_empty = EditShieldResource.RequestSerializer(
            data={**base_edit, "dimension_conditions": [{"key": "ip", "method": "neq", "value": []}]}
        )
        assert not slz_empty.is_valid()
        assert "dimension_conditions" in slz_empty.errors

        # Invalid regex with nreg must be rejected
        slz_bad_re = EditShieldResource.RequestSerializer(
            data={**base_edit, "dimension_conditions": [{"key": "ip", "method": "nreg", "value": ["[unclosed"]}]}
        )
        assert not slz_bad_re.is_valid()
        assert "dimension_conditions" in slz_bad_re.errors

        # Valid condition passes
        slz_ok = EditShieldResource.RequestSerializer(
            data={**base_edit, "dimension_conditions": [{"key": "ip", "method": "nreg", "value": ["^10\\.0\\."]}]}
        )
        assert slz_ok.is_valid(), slz_ok.errors

        # FollowUp serializers enforce the same rule
        f_slz = FollowUpShieldItemSerializer(
            data={
                "alert_id": "a-1",
                "begin_time": "2026-12-22 10:00:00",
                "end_time": "2026-12-22 12:00:00",
                "dimension_conditions": [{"key": "ip", "method": "exclude", "value": []}],
            }
        )
        assert not f_slz.is_valid()
        i_slz = InlineShieldConfigSerializer(
            data={
                "enabled": True,
                "begin_time": "2026-12-22 10:00:00",
                "end_time": "2026-12-22 12:00:00",
                "dimension_conditions": [{"key": "ip", "method": "reg", "value": ["(broken"]}],
            }
        )
        assert not i_slz.is_valid()

    def test_failed_create_retry_after_180s_still_activates_schedule_and_sends_reminders(self):
        now_dt = timezone.now()
        due_dt = now_dt + timedelta(minutes=30)
        due_ts = int(due_dt.timestamp())
        req_id = "req-p1-7-retry-after-180s"
        fake_alert = SimpleNamespace(
            id="alert-p1-7",
            alert_name="Retry Alert",
            strategy_id=10,
            begin_time=int(now_dt.timestamp()),
            event=SimpleNamespace(bk_biz_id=2),
            issue_id=None,
            issue_ids=[],
            meta=SimpleNamespace(index="v2_alert_20261222"),
        )

        # 1) First attempt fails during ES create_from_alert -> placeholder stays is_active=False
        with (
            patch("fta_web.issue.followup_resources.get_request_username", return_value="alice"),
            patch("fta_web.issue.followup_resources._fetch_alert_in_biz", return_value=fake_alert),
            patch("api.issue.default.CreateFromAlertResource.request", side_effect=RuntimeError("es down")),
        ):
            with pytest.raises(RuntimeError, match="es down"):
                CreateIssueFromAlertResource().request(
                    bk_biz_id=2,
                    alert_id="alert-p1-7",
                    expected_resolve_time=due_ts,
                    remind_receivers=[{"type": "user", "id": "alice"}],
                    client_request_id=req_id,
                )

        sched = IssueReminderSchedule.objects.get(bk_biz_id=2, create_request_id=req_id)
        assert sched.is_active is False

        # 2) 180s later cron runs while ES still missing -> placeholder untouched
        with patch("bkmonitor.documents.issue.IssueDocument.search") as mock_es:
            dispatch_due_issue_reminders(now=now_dt + timedelta(seconds=180), issue_id=sched.issue_id)
            assert not mock_es.called

        # 3) Retry succeeds -> schedule is activated (is_active=True)
        with (
            patch("fta_web.issue.followup_resources.get_request_username", return_value="alice"),
            patch("fta_web.issue.followup_resources._fetch_alert_in_biz", return_value=fake_alert),
            patch(
                "fta_web.issue.followup_resources.IssueDocument.get_issue_or_raise",
                side_effect=IssueNotFoundError(),
            ),
            patch(
                "api.issue.default.CreateFromAlertResource.request",
                return_value={
                    "issue_id": sched.issue_id,
                    "name": "Retry Alert",
                    "status": IssueStatus.UNRESOLVED,
                    "assignee": ["alice"],
                    "expected_resolve_time": due_ts,
                },
            ),
            patch("bkmonitor.documents.alert.AlertDocument.bulk_create"),
        ):
            resp = CreateIssueFromAlertResource().request(
                bk_biz_id=2,
                alert_id="alert-p1-7",
                expected_resolve_time=due_ts,
                remind_receivers=[{"type": "user", "id": "alice"}],
                client_request_id=req_id,
            )
        assert resp["issue_id"] == sched.issue_id
        sched.refresh_from_db()
        assert sched.is_active is True

        # 4) Pre-remind AND timeout BOTH fire at their due times
        live_issue = SimpleNamespace(
            id=sched.issue_id, bk_biz_id="2", name="Retry Alert", status=IssueStatus.UNRESOLVED, assignee=["alice"]
        )
        sent_kinds = []
        with patch(
            "bkmonitor.issue_followup.reminder.send_issue_reminder_notice",
            side_effect=lambda s, i, notice_kind, now=None: sent_kinds.append(notice_kind) or (True, ""),
        ):
            dispatch_due_issue_reminders(
                now=due_dt - timedelta(minutes=10),
                issue_id=sched.issue_id,
                known_issues={sched.issue_id: live_issue},
            )
            dispatch_due_issue_reminders(
                now=due_dt + timedelta(minutes=1),
                issue_id=sched.issue_id,
                known_issues={sched.issue_id: live_issue},
            )
        assert sent_kinds == ["pre_remind", "timeout"]

    def test_inline_shield_rolls_back_on_relation_failure(self, django_capture_on_commit_callbacks):
        now = timezone.now()
        alert = _make_fake_alert()
        issue_id = "test-rollback"
        IssueReminderSchedule.objects.create(bk_biz_id=2, issue_id=issue_id)
        alias = router.db_for_write(Shield)
        count = Shield.objects.count()

        def fail_relation(*args, **kwargs):
            assert connections[alias].in_atomic_block
            assert Shield.objects.count() == count + 1
            raise RuntimeError("relation failed")

        with (
            patch("fta_web.issue.followup_resources._ensure_downtime_permission"),
            patch("bkmonitor.documents.alert.AlertDocument.get", return_value=alert),
            patch("bkmonitor.documents.alert.AlertDocument.bulk_create") as update,
            patch(
                "monitor_web.shield.resources.backend_resources.handle_shield_time",
                return_value=(now, now + timedelta(hours=1)),
            ),
            patch("bkmonitor.utils.model_manager.get_global_user", return_value="tester"),
            patch.object(IssueShieldRelation, "save", side_effect=fail_relation),
            django_capture_on_commit_callbacks(using=alias, execute=True) as callbacks,
            pytest.raises(RuntimeError, match="relation failed"),
        ):
            item = {"alert_id": alert.id, "begin_time": "2026-01-01 00:00:00", "end_time": "2026-01-01 01:00:00"}
            _create_single_issue_shield(2, issue_id, item, "tester", reuse_existing_inline=True)
        assert Shield.objects.count() == count
        assert not IssueShieldRelation.objects.filter(issue_id=issue_id).exists()
        assert not callbacks
        update.assert_not_called()

    def test_list_issue_shields_reconciles_missing_alerts_from_api_as_unknown(self):
        fake_alert_1 = SimpleNamespace(
            id="a-rec-1",
            strategy_id=11,
            alert_name="Alert One",
            event=SimpleNamespace(bk_biz_id=2),
        )
        fake_alert_2 = SimpleNamespace(
            id="a-rec-2",
            strategy_id=12,
            alert_name="Alert Two",
            event=SimpleNamespace(bk_biz_id=2),
        )
        with (
            patch("fta_web.issue.followup_resources.IssueDocument.get_issue_or_raise"),
            patch("fta_web.issue.followup_resources.AlertDocument.mget", return_value=[fake_alert_1, fake_alert_2]),
            patch(
                "api.issue.default.EvaluateShieldCoverageResource.request",
                return_value={
                    "bk_biz_id": 2,
                    "read_partial": True,
                    "shield_covered_alerts": {},
                    "alerts_coverage": [
                        {
                            "alert_id": "a-rec-1",
                            "strategy_id": 0,
                            "alert_name": "",
                            "effective_shield_status": "unknown",
                            "is_shielded_by_issue_rules": False,
                            "is_shielded_by_other_rules": False,
                            "matched_issue_shield_ids": [],
                            "matched_other_shield_ids": [],
                        }
                    ],
                    "summary": {
                        "total_alerts": 1,
                        "covered_count": 0,
                        "uncovered_alert_ids": [],
                        "unknown_alert_ids": ["a-rec-1"],
                    },
                },
            ),
        ):
            resp = ListIssueShieldsResource().request(
                bk_biz_id=2,
                issue_id="ISSUE-REC",
                alert_ids="a-rec-1,a-rec-2",
            )
        assert resp["read_partial"] is True
        assert resp["summary"]["total_alerts"] == 2
        assert resp["summary"]["unknown_alert_ids"] == ["a-rec-1", "a-rec-2"]
        by_id = {c["alert_id"]: c for c in resp["alerts_coverage"]}
        # Backfilled metadata from web alert + reconciled missing a-rec-2 as unknown
        assert by_id["a-rec-1"]["alert_name"] == "Alert One"
        assert by_id["a-rec-1"]["strategy_id"] == 11
        assert by_id["a-rec-2"]["effective_shield_status"] == "unknown"
        assert by_id["a-rec-2"]["alert_name"] == "Alert Two"

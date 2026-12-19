"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import logging
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import pytz
from django.conf import settings
from django.db.models import F, Q
from django.utils import timezone

from constants.issue import IssueFollowUpConstant, IssueStatus

logger = logging.getLogger("fta_action.issue")


def _ts_to_dt(ts: int | float | datetime | None) -> datetime | None:
    if ts is None:
        return None
    if isinstance(ts, datetime):
        if timezone.is_naive(ts):
            return timezone.make_aware(ts, pytz.UTC)
        return ts
    return datetime.fromtimestamp(int(ts), tz=pytz.UTC)


def _dt_to_ts(dt: datetime | None) -> int | None:
    if dt is None:
        return None
    return int(dt.timestamp())


def normalize_remind_receivers(receivers: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """规范化并去重提醒人配置（支持 user 和 group 两类对象）。"""
    if not receivers:
        return []
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in receivers:
        if not isinstance(item, dict):
            continue
        rtype = str(item.get("type") or "").strip().lower()
        rid = item.get("id")
        if rtype not in ("user", "group") or rid is None or str(rid).strip() == "":
            continue
        if rtype == "group":
            try:
                rid_val: Any = int(rid)
            except (TypeError, ValueError):
                continue
        else:
            rid_val = str(rid).strip()
        key = (rtype, str(rid_val))
        if key in seen:
            continue
        seen.add(key)
        normalized.append({"type": rtype, "id": rid_val})
    return normalized


def is_issue_overdue(
    status: str | None, expected_resolve_time: int | datetime | None, now: datetime | None = None
) -> bool:
    """判断 Issue 是否已超时：仅活跃态且到达/超过预期解决时间时为 True。"""
    if status not in IssueStatus.ACTIVE_STATUSES:
        return False
    due_dt = _ts_to_dt(expected_resolve_time)
    if due_dt is None:
        return False
    ref_now = now or timezone.now()
    return ref_now >= due_dt


def serialize_reminder_schedule(schedule) -> dict[str, Any] | None:
    """序列化 IssueReminderSchedule 供详情接口返回。"""
    if schedule is None:
        return None
    return {
        "expected_resolve_time": _dt_to_ts(schedule.expected_resolve_time),
        "remind_receivers": schedule.remind_receivers or [],
        "pre_remind_at": _dt_to_ts(schedule.pre_remind_at),
        "pre_reminded_time": _dt_to_ts(schedule.pre_reminded_time),
        "timeout_notified_time": _dt_to_ts(schedule.timeout_notified_time),
        "is_active": bool(schedule.is_active),
        "last_error": schedule.last_error or "",
        "last_error_time": _dt_to_ts(schedule.last_error_time),
    }


def upsert_reminder_schedule(
    bk_biz_id: int,
    issue_id: str,
    operator: str,
    expected_resolve_time: int | datetime | None = None,
    remind_receivers: list[dict[str, Any]] | None = None,
    is_active: bool = True,
    create_request_id: str | None = None,
    update_deadline: bool = True,
    update_receivers: bool = True,
    now: datetime | None = None,
):
    """创建或更新 Issue 期限与提醒计划。

    规则（对齐 PRD FR-4 / FR-5）：
    - 仅当 ``expected_resolve_time`` 发生实际变化时递增 ``schedule_version`` 并重置待发计划；
    - 仅改 ``remind_receivers`` 不递增版本，不重发本周期已发提醒；
    - 新建或实际改期后，若仍活跃且距到期 ``0 < delta <= 15min``，返回 ``should_immediate_pre_remind=True``；
    - 若新期限已过期（``<= now``），不补发到期前提醒（直接置 ``pre_reminded_version = schedule_version``）。
    """
    from bkmonitor.models.issue import IssueReminderSchedule

    ref_now = now or timezone.now()
    lead_delta = timedelta(seconds=IssueFollowUpConstant.PRE_REMIND_LEAD_SECONDS)

    schedule = IssueReminderSchedule.objects.filter(issue_id=str(issue_id)).first()
    created = schedule is None
    deadline_changed = False

    if created:
        due_dt = _ts_to_dt(expected_resolve_time)
        pre_dt = (due_dt - lead_delta) if due_dt is not None else None
        normalized_receivers = normalize_remind_receivers(remind_receivers)
        active_flag = bool(is_active and due_dt is not None)
        pre_reminded_ver = 1 if (due_dt is not None and due_dt <= ref_now) else 0
        schedule = IssueReminderSchedule.objects.create(
            bk_biz_id=int(bk_biz_id),
            issue_id=str(issue_id),
            expected_resolve_time=due_dt,
            remind_receivers=normalized_receivers,
            schedule_version=1,
            pre_remind_at=pre_dt,
            pre_reminded_version=pre_reminded_ver,
            timeout_notified_version=0,
            is_active=active_flag,
            create_request_id=create_request_id,
            create_user=operator,
            update_user=operator,
        )
        deadline_changed = due_dt is not None
    else:
        update_fields = ["update_user", "update_time"]
        schedule.update_user = operator

        if update_receivers:
            schedule.remind_receivers = normalize_remind_receivers(remind_receivers)
            update_fields.append("remind_receivers")

        if update_deadline:
            new_due_dt = _ts_to_dt(expected_resolve_time)
            old_due_ts = _dt_to_ts(schedule.expected_resolve_time)
            new_due_ts = _dt_to_ts(new_due_dt)
            if old_due_ts != new_due_ts:
                deadline_changed = True
                schedule.expected_resolve_time = new_due_dt
                schedule.pre_remind_at = (new_due_dt - lead_delta) if new_due_dt is not None else None
                schedule.schedule_version = int(schedule.schedule_version or 0) + 1
                schedule.last_error = ""
                schedule.last_error_time = None
                if new_due_dt is not None and new_due_dt <= ref_now:
                    # 期限已过不再补发到期前提醒
                    schedule.pre_reminded_version = schedule.schedule_version
                update_fields.extend(
                    [
                        "expected_resolve_time",
                        "pre_remind_at",
                        "schedule_version",
                        "pre_reminded_version",
                        "last_error",
                        "last_error_time",
                    ]
                )

        new_active = bool(is_active and schedule.expected_resolve_time is not None)
        if schedule.is_active != new_active:
            schedule.is_active = new_active
            update_fields.append("is_active")

        schedule.save(update_fields=list(dict.fromkeys(update_fields)))

    should_immediate_pre_remind = bool(
        deadline_changed
        and schedule.is_active
        and schedule.expected_resolve_time is not None
        and ref_now < schedule.expected_resolve_time
        and (schedule.expected_resolve_time - ref_now) <= lead_delta
        and schedule.pre_reminded_version < schedule.schedule_version
    )
    return schedule, should_immediate_pre_remind


def cancel_reminders_for_issues(issue_ids: list[str]) -> int:
    """取消指定 Issue 的未发送提醒计划（用于解决、归档、或子 Issue 并入主 Issue 冻结）。"""
    ids = [str(iid) for iid in issue_ids if iid]
    if not ids:
        return 0
    try:
        from bkmonitor.models.issue import IssueReminderSchedule

        return IssueReminderSchedule.objects.filter(issue_id__in=ids, is_active=True).update(
            is_active=False,
            update_time=timezone.now(),
        )
    except Exception:
        logger.warning("[issue-reminder] cancel reminders failed (fail-open, issue_ids=%s)", ids, exc_info=True)
        return 0


def reactivate_reminder_for_issue(issue, operator: str | None = None, now: datetime | None = None) -> None:
    """重开 / 恢复归档 / 拆分恢复独立后，按原期限决定是否恢复提醒计划（PRD FR-5）。

    - 无期限：不安排提醒；
    - 原期限已过：不补发旧到期前提醒和旧超时通知，保持 ``is_active=False``（前端仍按 ``expected_resolve_time`` 展示已超时）；
    - 原期限未到：恢复 ``is_active=True``；若剩余不足 15 分钟且当前版本未发过到期前提醒，立即提醒一次。
    """
    try:
        from bkmonitor.models.issue import IssueReminderSchedule

        schedule = IssueReminderSchedule.objects.filter(issue_id=str(issue.id)).first()
        if schedule is None or schedule.expected_resolve_time is None:
            return

        ref_now = now or timezone.now()
        lead_delta = timedelta(seconds=IssueFollowUpConstant.PRE_REMIND_LEAD_SECONDS)

        if issue.status not in IssueStatus.ACTIVE_STATUSES:
            if schedule.is_active:
                schedule.is_active = False
                schedule.save(update_fields=["is_active", "update_time"])
            return

        if schedule.expected_resolve_time <= ref_now:
            # 已过期不补发旧通知，将当前版本标记为跳过并关闭调度
            schedule.is_active = False
            schedule.pre_reminded_version = max(schedule.pre_reminded_version, schedule.schedule_version)
            schedule.timeout_notified_version = max(schedule.timeout_notified_version, schedule.schedule_version)
            schedule.save(
                update_fields=[
                    "is_active",
                    "pre_reminded_version",
                    "timeout_notified_version",
                    "update_time",
                ]
            )
            return

        if not schedule.is_active:
            schedule.is_active = True
            schedule.save(update_fields=["is_active", "update_time"])

        if (
            schedule.expected_resolve_time - ref_now
        ) <= lead_delta and schedule.pre_reminded_version < schedule.schedule_version:
            dispatch_due_issue_reminders(now=ref_now, issue_id=str(issue.id))
    except Exception:
        logger.warning(
            "[issue-reminder] reactivate reminder failed (fail-open, issue_id=%s)",
            getattr(issue, "id", None),
            exc_info=True,
        )


def resolve_remind_recipients(
    bk_biz_id: int,
    remind_receivers: list[dict[str, Any]] | None,
    assignees: list[str] | None,
    now: datetime | None = None,
) -> tuple[list[str], list[str]]:
    """实时解析最终企微收件人列表（通知组有效成员/值班人 + 直选人员 + 当前负责人，合并去重）。

    Returns:
        ``(usernames, errors)``
    """
    from bkmonitor.models.strategy import DutyArrange, DutyPlan, UserGroup
    from bkmonitor.utils import time_tools

    ref_now = now or timezone.now()
    users: list[str] = []
    errors: list[str] = []

    def _add_user(u: Any):
        val = str(u).strip() if u is not None else ""
        if val and val not in users:
            users.append(val)

    # 1. 当前负责人（始终合并去重）
    for assignee in assignees or []:
        _add_user(assignee)

    group_ids: list[int] = []
    for item in remind_receivers or []:
        if not isinstance(item, dict):
            continue
        rtype = item.get("type")
        rid = item.get("id")
        if rtype == "user":
            _add_user(rid)
        elif rtype == "group":
            try:
                gid = int(rid)
                if gid not in group_ids:
                    group_ids.append(gid)
            except (TypeError, ValueError):
                errors.append(f"invalid_group_id:{rid}")

    if not group_ids:
        return users, errors

    # 2. 解析通知组（区分轮值组与普通组）
    groups = {g.id: g for g in UserGroup.objects.filter(id__in=group_ids, bk_biz_id=int(bk_biz_id), is_deleted=False)}

    for gid in group_ids:
        group = groups.get(gid)
        if group is None:
            errors.append(f"通知组 {gid} 不存在或已失效")
            continue

        group_resolved: list[str] = []
        if group.need_duty:
            try:
                tz = pytz.timezone(group.timezone or "Asia/Shanghai")
            except Exception:
                tz = pytz.timezone("Asia/Shanghai")
            local_now_str = time_tools.datetime2str(ref_now.astimezone(tz))
            plans = list(
                DutyPlan.objects.filter(
                    user_group_id=group.id,
                    is_effective=1,
                    start_time__lte=local_now_str,
                    finished_time__gte=local_now_str,
                ).order_by("order")
            )
            plans_by_rule: dict[int, list] = {}
            for plan in plans:
                plans_by_rule.setdefault(plan.duty_rule_id, []).append(plan)

            hit_first = (group.duty_notice or {}).get("hit_first_duty", True)
            for rule_id in group.duty_rules or []:
                rule_matched = False
                for plan in plans_by_rule.get(rule_id, []):
                    if hasattr(plan, "is_active_plan") and not plan.is_active_plan(data_time=local_now_str):
                        continue
                    rule_matched = True
                    for entry in plan.users or []:
                        if entry.get("type") == "user" and entry.get("id"):
                            if entry["id"] not in group_resolved:
                                group_resolved.append(entry["id"])
                if rule_matched and hit_first:
                    break
        else:
            arrange = DutyArrange.objects.filter(user_group_id=group.id).order_by("id").first()
            if arrange:
                for entry in arrange.users or []:
                    if entry.get("type") == "user" and entry.get("id"):
                        if entry["id"] not in group_resolved:
                            group_resolved.append(entry["id"])

        if not group_resolved:
            errors.append(f"通知组「{group.name or gid}」当前无有效成员或值班人员")
        else:
            for u in group_resolved:
                _add_user(u)

    return users, errors


def _get_expiring_issue_shield_hint(bk_biz_id: int, issue_id: str, now: datetime) -> str:
    """若该 Issue 关联的屏蔽规则仍在有效期内，返回其真实结束时间提示。"""
    try:
        from bkmonitor.models.base import Shield
        from bkmonitor.models.issue import IssueShieldRelation

        shield_ids = list(
            IssueShieldRelation.objects.filter(bk_biz_id=int(bk_biz_id), issue_id=str(issue_id)).values_list(
                "shield_id", flat=True
            )
        )
        if not shield_ids:
            return ""
        active_shields = list(
            Shield.objects.filter(id__in=shield_ids, is_enabled=True, end_time__gt=now).order_by("end_time")
        )
        if not active_shields:
            return ""
        nearest = active_shields[0]
        end_str = timezone.localtime(nearest.end_time).strftime("%Y-%m-%d %H:%M:%S")
        return f"\n关联屏蔽结束时间：{end_str}（规则 #{nearest.id}）"
    except Exception:
        return ""


def send_issue_reminder_notice(schedule, issue, notice_kind: str, now: datetime | None = None) -> tuple[bool, str]:
    """通过企业微信独立发送到期前提醒（pre_remind）或超时通知（timeout），不受告警屏蔽影响。"""
    from bkmonitor.utils.tenant import bk_biz_id_to_bk_tenant_id
    from core.drf_resource import api

    ref_now = now or timezone.now()
    users, resolve_errors = resolve_remind_recipients(
        bk_biz_id=schedule.bk_biz_id,
        remind_receivers=schedule.remind_receivers,
        assignees=list(getattr(issue, "assignee", None) or []),
        now=ref_now,
    )
    if not users:
        err_msg = "；".join(resolve_errors) if resolve_errors else "无有效提醒收件人"
        _record_schedule_error(schedule, err_msg, ref_now)
        return False, err_msg

    due_local = timezone.localtime(schedule.expected_resolve_time).strftime("%Y-%m-%d %H:%M:%S %Z")
    query = urlencode(
        {
            "alarmType": "issues",
            "showDetail": "true",
            "detailId": str(issue.id),
            "detailBizId": int(schedule.bk_biz_id),
        }
    )
    detail_url = f"{settings.BK_MONITOR_HOST.rstrip('/')}/?bizId={schedule.bk_biz_id}#/trace/alarm-center?{query}"
    issue_name = getattr(issue, "name", "") or str(issue.id)

    if notice_kind == "pre_remind":
        title = f"[蓝鲸监控] Issue 即将超时提醒：{issue_name}"
        shield_hint = _get_expiring_issue_shield_hint(schedule.bk_biz_id, str(issue.id), ref_now)
        content = (
            f"Issue「{issue_name}」即将到达预期解决时间，请及时跟进处理。\n"
            f"预期解决时间：{due_local}{shield_hint}\n"
            f"详情链接：{detail_url}"
        )
    else:
        title = f"[蓝鲸监控] Issue 超时通知：{issue_name}"
        content = (
            f"Issue「{issue_name}」已超过预期解决时间且仍未解决，请尽快处理。\n"
            f"预期解决时间：{due_local}\n"
            f"详情链接：{detail_url}"
        )

    try:
        results = api.cmsi.send_msg(
            bk_tenant_id=bk_biz_id_to_bk_tenant_id(schedule.bk_biz_id),
            msg_type="rtx",
            receiver__username=",".join(users),
            title=title,
            content=content,
        )
        invalid = (results or {}).get("username_check", {}).get("invalid") or []
        detail_errors = (results or {}).get("message_detail") or {}
        err_parts = list(resolve_errors)
        if invalid:
            err_parts.append(f"无效收件人: {','.join(str(u) for u in invalid)}")
        if detail_errors:
            err_parts.append(f"发送失败明细: {','.join(str(k) for k in detail_errors.keys())}")
        if err_parts:
            err_msg = "；".join(err_parts)
            _record_schedule_error(schedule, err_msg, ref_now)
            # 只要不是全部失败，仍视作部分送达
            sent_any = len(invalid) < len(users) and len(detail_errors) < len(users)
            return sent_any, err_msg
        if schedule.last_error:
            _record_schedule_error(schedule, "", None)
        return True, ""
    except Exception as exc:
        err_msg = f"企微通知发送异常: {type(exc).__name__}: {exc}"
        logger.warning(
            "[issue-reminder] send notice failed, issue_id=%s kind=%s: %s",
            issue.id,
            notice_kind,
            exc,
        )
        _record_schedule_error(schedule, err_msg, ref_now)
        return False, err_msg


def _record_schedule_error(schedule, error_msg: str, err_time: datetime | None) -> None:
    try:
        from bkmonitor.models.issue import IssueReminderSchedule

        IssueReminderSchedule.objects.filter(pk=schedule.pk).update(
            last_error=error_msg[:1000],
            last_error_time=err_time,
            update_time=timezone.now(),
        )
        schedule.last_error = error_msg[:1000]
        schedule.last_error_time = err_time
    except Exception:
        logger.warning("[issue-reminder] persist last_error failed, schedule_id=%s", schedule.pk, exc_info=True)


def dispatch_due_issue_reminders(now: datetime | None = None, issue_id: str | None = None) -> dict[str, int]:
    """扫描并派发到点的到期前提醒与超时通知（严格至多一次，多副本并发安全）。"""
    from bkmonitor.documents.issue import IssueDocument, IssueNotFoundError
    from bkmonitor.issue_merge import IssueMergeResolver
    from bkmonitor.models.issue import IssueReminderSchedule

    ref_now = now or timezone.now()
    stats = {"pre_reminded": 0, "timeout_notified": 0, "cancelled": 0, "failed": 0}

    qs = IssueReminderSchedule.objects.filter(is_active=True, expected_resolve_time__isnull=False)
    if issue_id:
        qs = qs.filter(issue_id=str(issue_id))

    # 筛选出本轮有任一待触发通知的计划
    due_qs = qs.filter(
        Q(pre_remind_at__lte=ref_now, expected_resolve_time__gt=ref_now, pre_reminded_version__lt=F("schedule_version"))
        | Q(expected_resolve_time__lte=ref_now, timeout_notified_version__lt=F("schedule_version"))
    ).order_by("expected_resolve_time")[:500]

    for schedule in due_qs:
        try:
            issue = IssueDocument.get_issue_or_raise(schedule.issue_id, bk_biz_id=schedule.bk_biz_id)
        except IssueNotFoundError:
            IssueReminderSchedule.objects.filter(pk=schedule.pk).update(is_active=False, update_time=ref_now)
            stats["cancelled"] += 1
            continue
        except Exception as exc:
            logger.warning("[issue-reminder] fetch issue failed, issue_id=%s: %s", schedule.issue_id, exc)
            stats["failed"] += 1
            continue

        # 发送前重新核对 Issue 状态和合并冻结状态
        is_frozen = False
        try:
            IssueMergeResolver.assert_not_frozen(issue.id)
        except Exception:
            is_frozen = True

        if issue.status not in IssueStatus.ACTIVE_STATUSES or is_frozen:
            IssueReminderSchedule.objects.filter(pk=schedule.pk).update(is_active=False, update_time=ref_now)
            stats["cancelled"] += 1
            continue

        ver = schedule.schedule_version

        # 分支 1：已到达/超过预期解决时间 → 发送一次超时通知（不补发到期前提醒）
        if schedule.expected_resolve_time <= ref_now and schedule.timeout_notified_version < ver:
            claimed = IssueReminderSchedule.objects.filter(
                pk=schedule.pk,
                is_active=True,
                schedule_version=ver,
                timeout_notified_version__lt=ver,
            ).update(
                timeout_notified_version=ver,
                timeout_notified_time=ref_now,
                pre_reminded_version=ver,
                is_active=False,
                update_time=ref_now,
            )
            if claimed:
                ok, _ = send_issue_reminder_notice(schedule, issue, notice_kind="timeout", now=ref_now)
                stats["timeout_notified" if ok else "failed"] += 1
            continue

        # 分支 2：到期前 15 分钟窗口内 → 发送一次即将超时提醒
        if (
            schedule.pre_remind_at is not None
            and schedule.pre_remind_at <= ref_now < schedule.expected_resolve_time
            and schedule.pre_reminded_version < ver
        ):
            claimed = IssueReminderSchedule.objects.filter(
                pk=schedule.pk,
                is_active=True,
                schedule_version=ver,
                pre_reminded_version__lt=ver,
            ).update(
                pre_reminded_version=ver,
                pre_reminded_time=ref_now,
                update_time=ref_now,
            )
            if claimed:
                ok, _ = send_issue_reminder_notice(schedule, issue, notice_kind="pre_remind", now=ref_now)
                stats["pre_reminded" if ok else "failed"] += 1

    return stats

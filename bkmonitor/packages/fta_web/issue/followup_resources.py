"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

告警跟进与 Issue 跟踪 SaaS Resource（FR-1 / FR-3 / FR-4 / FR-5）。
"""

import json
import logging
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from bkmonitor.documents.alert import AlertDocument
from bkmonitor.documents.issue import IssueActivityDocument, IssueDocument, IssueNotFoundError
from bkmonitor.iam import ActionEnum
from bkmonitor.iam.permission import Permission
from bkmonitor.issue_followup.alert_relation import (
    build_issue_alert_es_query,
    get_alert_linked_issue_ids,
    link_alert_to_issue,
)
from bkmonitor.issue_followup.reminder import (
    dispatch_due_issue_reminders,
    is_issue_overdue,
    normalize_remind_receivers,
    serialize_reminder_schedule,
    upsert_reminder_schedule,
)
from bkmonitor.issue_merge import IssueMergeResolver, MergeResolverContext
from bkmonitor.models.base import Shield
from bkmonitor.models.issue import IssueAlertRelation, IssueReminderSchedule, IssueShieldRelation
from bkmonitor.utils.issue_id import generate_issue_style_id
from bkmonitor.utils.request import get_request_tenant_id, get_request_username
from bkmonitor.utils.shield import format_dimension_conditions_display
from constants.issue import (
    IssueActivityType,
    IssueFollowUpConstant,
    IssuePriority,
    IssueSource,
    IssueStatus,
)
from constants.shield import ShieldCategory, ShieldEndPolicy
from core.drf_resource import Resource, api, resource
from core.errors.issue import IssueAlertLinkFailedError, IssueAlertNotFoundError
from monitor_web.shield.serializers import DimensionConditionSlz, validate_shield_dimension_conditions

logger = logging.getLogger("fta_web.issue")


class RemindReceiverSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=["user", "group"], label="对象类型")
    id = serializers.JSONField(label="用户名或通知组ID")


class FollowUpShieldItemSerializer(serializers.Serializer):
    alert_id = serializers.CharField(label="代表告警ID")
    alert_ids = serializers.ListField(
        label="本次屏蔽关联的目标告警ID列表",
        child=serializers.CharField(),
        required=False,
        default=list,
    )
    begin_time = serializers.CharField(label="屏蔽开始时间")
    end_time = serializers.CharField(label="屏蔽结束时间")
    description = serializers.CharField(label="屏蔽原因", required=False, allow_blank=True, default="告警认领屏蔽")
    dimension_conditions = serializers.ListField(
        label="维度条件",
        child=DimensionConditionSlz(required=True),
        required=False,
        default=list,
    )
    dimension_keys = serializers.ListField(
        label="保留维度键",
        child=serializers.CharField(),
        required=False,
        allow_null=True,
        default=None,
    )
    cycle_config = serializers.DictField(
        label="周期配置",
        required=False,
        default=lambda: {"type": 1, "week_list": [], "day_list": [], "begin_time": "", "end_time": ""},
    )
    shield_notice = serializers.BooleanField(label="是否开启屏蔽通知", required=False, default=False)
    notice_config = serializers.DictField(label="屏蔽通知配置", required=False, default=dict)

    def validate_dimension_conditions(self, value):
        return validate_shield_dimension_conditions(value)


class InlineShieldConfigSerializer(serializers.Serializer):
    enabled = serializers.BooleanField(label="是否创建屏蔽", default=False)
    begin_time = serializers.CharField(label="屏蔽开始时间", required=False, allow_blank=True, default="")
    end_time = serializers.CharField(label="屏蔽结束时间", required=False, allow_blank=True, default="")
    description = serializers.CharField(label="屏蔽原因", required=False, allow_blank=True, default="告警认领屏蔽")
    dimension_conditions = serializers.ListField(
        label="维度条件",
        child=DimensionConditionSlz(required=True),
        required=False,
        default=list,
    )
    dimension_keys = serializers.ListField(
        label="保留维度键",
        child=serializers.CharField(),
        required=False,
        allow_null=True,
        default=None,
    )
    cycle_config = serializers.DictField(
        label="周期配置",
        required=False,
        default=lambda: {"type": 1, "week_list": [], "day_list": [], "begin_time": "", "end_time": ""},
    )
    shield_notice = serializers.BooleanField(label="是否开启屏蔽通知", required=False, default=False)
    notice_config = serializers.DictField(label="屏蔽通知配置", required=False, default=dict)

    def validate_dimension_conditions(self, value):
        return validate_shield_dimension_conditions(value)


def _is_alert_in_biz(alert: AlertDocument | None, bk_biz_id: int) -> bool:
    """校验告警文档是否归属目标业务空间。"""
    if alert is None:
        return False
    alert_biz = getattr(getattr(alert, "event", None), "bk_biz_id", None)
    if alert_biz is None:
        alert_dict = alert.to_dict() if hasattr(alert, "to_dict") else {}
        alert_biz = alert_dict.get("bk_biz_id") or (alert_dict.get("event") or {}).get("bk_biz_id")
    if alert_biz is None:
        return False
    try:
        return int(alert_biz) == int(bk_biz_id)
    except (TypeError, ValueError):
        return False


def _fetch_alert_in_biz(alert_id: str, bk_biz_id: int) -> AlertDocument | None:
    """按 alert_id 读取告警并校验业务归属；不存在或跨业务返回 None。"""
    try:
        alert = AlertDocument.get(str(alert_id))
    except Exception:
        return None
    if not _is_alert_in_biz(alert, bk_biz_id):
        return None
    return alert


def _ensure_downtime_permission(bk_biz_id: int, operator: str) -> None:
    """校验当前用户是否具备目标业务的屏蔽管理权限（与 ShieldViewSet 保持一致）。"""
    if not operator:
        raise PermissionDenied("当前用户无该业务屏蔽管理权限")
    perm = Permission(username=operator, bk_tenant_id=get_request_tenant_id())
    if not perm.is_allowed_by_biz(int(bk_biz_id), ActionEnum.MANAGE_DOWNTIME):
        raise PermissionDenied(f"当前用户无业务 {bk_biz_id} 的屏蔽管理权限")


def _create_single_issue_shield(
    bk_biz_id: int,
    issue_id: str,
    item: dict[str, Any],
    operator: str,
    reuse_existing_inline: bool = False,
) -> dict[str, Any]:
    """创建单条告警屏蔽规则并原子写入 IssueShieldRelation 与活动日志。

    当 ``reuse_existing_inline=True``（用于建单内联快捷屏蔽）时，会在数据库事务内通过
    ``IssueReminderSchedule.select_for_update()`` 串行化同一 Issue 的内联建屏蔽操作，
    并无条件检查是否已存在 ``source="issue_followup"`` 关系，杜绝并发重试或中途崩溃导致重复建屏蔽。
    """
    _ensure_downtime_permission(bk_biz_id, operator)

    alert_id = str(item["alert_id"])
    alert = _fetch_alert_in_biz(alert_id, bk_biz_id)
    if alert is None:
        raise IssueAlertNotFoundError()

    # 校验所有传入的 target alert_ids 均归属当前业务，防止写入跨业务告警 ID
    raw_target_ids = list(dict.fromkeys([str(a) for a in (item.get("alert_ids") or [alert_id]) if a]))
    extra_target_ids = [aid for aid in raw_target_ids if aid != alert_id]
    if extra_target_ids:
        valid_extra = {a.id for a in AlertDocument.mget(ids=extra_target_ids) if _is_alert_in_biz(a, bk_biz_id)}
        target_alert_ids = [alert_id] + [aid for aid in extra_target_ids if aid in valid_extra]
    else:
        target_alert_ids = [alert_id]

    dim_config: dict[str, Any] = {"alert_id": alert_id}
    if item.get("dimension_conditions"):
        dim_config["dimension_conditions"] = item["dimension_conditions"]

    payload: dict[str, Any] = {
        "bk_biz_id": int(bk_biz_id),
        "category": ShieldCategory.ALERT,
        "end_policy": ShieldEndPolicy.NOTIFY_ONCE,
        "begin_time": item["begin_time"],
        "end_time": item["end_time"],
        "dimension_config": dim_config,
        "cycle_config": item.get("cycle_config")
        or {"type": 1, "week_list": [], "day_list": [], "begin_time": "", "end_time": ""},
        "shield_notice": bool(item.get("shield_notice", False)),
        "notice_config": item.get("notice_config") or {},
        "description": item.get("description") or "告警认领屏蔽",
        "is_quick": True,
        "source": "issue_followup",
    }
    if item.get("dimension_keys") is not None:
        payload["dimension_keys"] = item["dimension_keys"]

    strategy_id = int(getattr(alert, "strategy_id", 0) or 0)
    reused_shield_id: int | None = None

    with transaction.atomic():
        if reuse_existing_inline:
            IssueReminderSchedule.objects.select_for_update().filter(
                bk_biz_id=int(bk_biz_id),
                issue_id=str(issue_id),
            ).first()
            existing_rel = (
                IssueShieldRelation.objects.filter(
                    bk_biz_id=int(bk_biz_id),
                    issue_id=str(issue_id),
                    source="issue_followup",
                )
                .order_by("-id")
                .first()
            )
            if existing_rel is not None:
                reused_shield_id = existing_rel.shield_id

        if reused_shield_id is None:
            created = resource.shield.add_shield(payload)
            shield_id = int(created["id"])
            IssueShieldRelation.objects.get_or_create(
                bk_biz_id=int(bk_biz_id),
                issue_id=str(issue_id),
                shield_id=shield_id,
                defaults={
                    "alert_ids": target_alert_ids,
                    "strategy_id": strategy_id,
                    "source": "issue_followup",
                    "create_user": operator,
                    "update_user": operator,
                },
            )
        else:
            shield_id = reused_shield_id

    if reused_shield_id is None:
        # 活动日志失败不阻塞屏蔽成功
        try:
            now_ts = int(time.time())
            IssueActivityDocument.bulk_create(
                [
                    IssueActivityDocument(
                        issue_id=str(issue_id),
                        bk_biz_id=str(bk_biz_id),
                        activity_type=IssueActivityType.SHIELD_CREATE,
                        from_value=None,
                        to_value=str(shield_id),
                        operator=operator,
                        content=json.dumps(
                            {
                                "shield_id": shield_id,
                                "alert_ids": target_alert_ids,
                                "begin_time": item["begin_time"],
                                "end_time": item["end_time"],
                            },
                            ensure_ascii=False,
                        ),
                        time=now_ts,
                        create_time=now_ts,
                    )
                ]
            )
        except Exception:
            logger.warning(
                "[issue-followup] write SHIELD_CREATE activity failed, issue(%s) shield(%s)", issue_id, shield_id
            )

    return {
        "alert_id": alert_id,
        "shield_id": shield_id,
        "begin_time": item["begin_time"],
        "end_time": item["end_time"],
    }


def _shield_status_info(shield: Shield, now_dt: datetime) -> tuple[str, str]:
    if not shield.is_enabled:
        return "disabled", "已解除"
    if shield.end_time and shield.end_time <= now_dt:
        return "expired", "已过期"
    if shield.begin_time and shield.begin_time > now_dt:
        return "pending", "未开始"
    return "active", "屏蔽中"


class AlertIssuesResource(Resource):
    """查询单条告警已关联的全部 Issue 列表（合并 MySQL 权威关系与 ES 关系，保存后立即可读）。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        alert_id = serializers.CharField(label="告警ID")

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = int(validated_request_data["bk_biz_id"])
        alert_id = str(validated_request_data["alert_id"])

        alert = _fetch_alert_in_biz(alert_id, bk_biz_id)
        if alert is None:
            return {
                "followup_api_version": IssueFollowUpConstant.FOLLOWUP_API_VERSION,
                "bk_biz_id": bk_biz_id,
                "alert_id": alert_id,
                "alert_found": False,
                "read_partial": False,
                "partial_errors": [],
                "issues": [],
            }

        raw_issue_ids, relation_meta, read_partial, partial_errors = get_alert_linked_issue_ids(
            bk_biz_id=bk_biz_id,
            alert_id=alert_id,
            alert=alert,
        )
        if not raw_issue_ids:
            return {
                "followup_api_version": IssueFollowUpConstant.FOLLOWUP_API_VERSION,
                "bk_biz_id": bk_biz_id,
                "alert_id": alert_id,
                "alert_found": True,
                "read_partial": read_partial,
                "partial_errors": partial_errors,
                "issues": [],
            }

        # 合并关系解析：若告警挂在子 Issue 上，返回对应主 Issue 并标注 redirected_from
        ctx = MergeResolverContext(bk_biz_id)
        try:
            ctx.load()
        except Exception as exc:
            read_partial = True
            partial_errors.append(f"merge_ctx_error: {type(exc).__name__}")

        display_pairs: list[tuple[str, str | None, str]] = []
        seen_display: set[str] = set()
        for raw_iid in raw_issue_ids:
            display_id = IssueMergeResolver.resolve_display_id(raw_iid, ctx) if not ctx.degraded else raw_iid
            if display_id in seen_display:
                continue
            seen_display.add(display_id)
            redirected = raw_iid if display_id != raw_iid else None
            display_pairs.append((display_id, redirected, raw_iid))

        display_ids = [d for d, _, _ in display_pairs]
        issue_map: dict[str, Any] = {}
        try:
            hits = (
                IssueDocument.search(all_indices=True)
                .filter("terms", _id=display_ids)
                .filter("term", bk_biz_id=str(bk_biz_id))
                .params(size=len(display_ids))
                .execute()
                .hits
            )
            issue_map = {h.meta.id: h for h in hits}
        except Exception as exc:
            read_partial = True
            partial_errors.append(f"issue_es_error: {type(exc).__name__}")

        schedule_map: dict[str, IssueReminderSchedule] = {}
        try:
            schedule_map = {
                s.issue_id: s
                for s in IssueReminderSchedule.objects.filter(bk_biz_id=bk_biz_id, issue_id__in=display_ids)
            }
        except Exception as exc:
            read_partial = True
            partial_errors.append(f"reminder_db_error: {type(exc).__name__}")

        status_labels = dict(IssueStatus.CHOICES)
        now_dt = timezone.now()
        items: list[dict[str, Any]] = []
        for display_id, redirected_from, raw_iid in display_pairs:
            hit = issue_map.get(display_id)
            sched = schedule_map.get(display_id)
            meta = relation_meta.get(raw_iid) or relation_meta.get(display_id) or {}
            if hit is None:
                read_partial = True
                partial_errors.append(f"issue_missing:{display_id}")
                continue
            status_val = getattr(hit, "status", "") or ""
            # MySQL IssueReminderSchedule 存在时以其 expected_resolve_time 为权威（含显式清空为 None）
            if sched is not None:
                due_ts = int(sched.expected_resolve_time.timestamp()) if sched.expected_resolve_time else None
            else:
                due_ts = (
                    int(getattr(hit, "expected_resolve_time", 0))
                    if getattr(hit, "expected_resolve_time", None)
                    else None
                )
            items.append(
                {
                    "id": display_id,
                    "name": getattr(hit, "name", "") or display_id,
                    "status": status_val,
                    "status_display": str(status_labels.get(status_val, status_val)),
                    "source": getattr(hit, "source", None) or IssueSource.AUTO,
                    "assignee": list(getattr(hit, "assignee", None) or []),
                    "expected_resolve_time": due_ts,
                    "is_overdue": is_issue_overdue(status_val, due_ts, now=now_dt),
                    "remind_receivers": list(sched.remind_receivers or []) if sched else [],
                    "relation_source": meta.get("relation_source", IssueAlertRelation.SOURCE_MANUAL),
                    "linked_at": meta.get("linked_at"),
                    "linked_by": meta.get("linked_by", ""),
                    "redirected_from": redirected_from,
                }
            )

        return {
            "followup_api_version": IssueFollowUpConstant.FOLLOWUP_API_VERSION,
            "bk_biz_id": bk_biz_id,
            "alert_id": alert_id,
            "alert_found": True,
            "read_partial": read_partial,
            "partial_errors": partial_errors,
            "issues": items,
        }


class CreateIssueFromAlertResource(Resource):
    """从告警人工新建 Issue，建立告警关联、写入期限提醒计划，并可选执行快捷屏蔽（不触发 AI 分析）。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        alert_id = serializers.CharField(label="告警ID")
        name = serializers.CharField(label="Issue 名称", required=False, allow_blank=True, max_length=255)
        assignee = serializers.ListField(label="负责人列表", child=serializers.CharField(min_length=1), required=False)
        priority = serializers.ChoiceField(
            label="优先级",
            choices=[c[0] for c in IssuePriority.CHOICES],
            required=False,
            default=IssuePriority.DEFAULT,
        )
        expected_resolve_time = serializers.IntegerField(label="预期解决时间(Unix秒)", required=False, allow_null=True)
        remind_receivers = serializers.ListField(
            label="提醒人列表", child=RemindReceiverSerializer(), required=False, default=None
        )
        description = serializers.CharField(label="跟进备注", required=False, allow_blank=True, default="")
        client_request_id = serializers.CharField(
            label="幂等请求ID", required=False, allow_blank=True, allow_null=True, default=None, max_length=64
        )
        shield = InlineShieldConfigSerializer(label="可选快捷屏蔽配置", required=False, default=None)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = int(validated_request_data["bk_biz_id"])
        alert_id = str(validated_request_data["alert_id"])
        operator = get_request_username()

        alert = _fetch_alert_in_biz(alert_id, bk_biz_id)
        if alert is None:
            raise IssueAlertNotFoundError()

        now_ts = int(time.time())
        if "expected_resolve_time" not in validated_request_data:
            expected_resolve_time: int | None = now_ts + IssueFollowUpConstant.DEFAULT_DEADLINE_OFFSET_SECONDS
        else:
            raw_due = validated_request_data["expected_resolve_time"]
            expected_resolve_time = int(raw_due) if raw_due is not None else None

        raw_receivers = validated_request_data.get("remind_receivers")
        if raw_receivers is None:
            remind_receivers = [{"type": "user", "id": operator}] if operator else []
        else:
            remind_receivers = normalize_remind_receivers(raw_receivers)

        assignees = validated_request_data.get("assignee") or ([operator] if operator else [])
        client_request_id = (validated_request_data.get("client_request_id") or "").strip() or None

        alert_name = getattr(alert, "alert_name", "") or getattr(alert, "strategy_name", "") or f"Alert {alert_id}"
        planned_name = (validated_request_data.get("name") or "").strip() or alert_name
        strategy_id = str(getattr(alert, "strategy_id", "") or "")
        strategy_name = ""
        labels: list[str] = []
        strategy_snap = getattr(alert, "strategy", None)
        if isinstance(strategy_snap, dict):
            strategy_name = strategy_snap.get("name") or ""
            labels = [lb for lb in (strategy_snap.get("labels") or []) if isinstance(lb, str)]

        ref_now = timezone.now()
        lead_delta = timedelta(seconds=IssueFollowUpConstant.PRE_REMIND_LEAD_SECONDS)

        def _materialize_issue(target_issue_id: str | None) -> dict[str, Any]:
            rpc_kwargs = {
                "bk_biz_id": bk_biz_id,
                "name": planned_name,
                "assignee": assignees,
                "priority": validated_request_data.get("priority") or IssuePriority.DEFAULT,
                "expected_resolve_time": expected_resolve_time,
                "strategy_id": strategy_id,
                "strategy_name": strategy_name,
                "labels": labels,
                "first_alert_time": int(getattr(alert, "begin_time", 0) or now_ts),
                "alert_id": alert_id,
                "description": validated_request_data.get("description") or "",
                "operator": operator,
            }
            if target_issue_id:
                rpc_kwargs["issue_id"] = target_issue_id
            return api.issue.create_from_alert(**rpc_kwargs)

        created_new_issue = False
        should_immediate_pre_remind = False
        sched: IssueReminderSchedule | None = None

        def _activate_schedule_after_materialize(schedule_obj: IssueReminderSchedule, status_val: str) -> bool:
            """ES 建单确认落盘后再激活提醒调度，避免建单失败 >120s 后 cron 误停导致永久失活。"""
            now_dt = timezone.now()
            if schedule_obj.expected_resolve_time is None or status_val not in IssueStatus.ACTIVE_STATUSES:
                return False
            pre_ver = (
                schedule_obj.schedule_version
                if schedule_obj.expected_resolve_time <= now_dt
                else schedule_obj.pre_reminded_version
            )
            IssueReminderSchedule.objects.filter(pk=schedule_obj.pk).update(
                is_active=True,
                pre_reminded_version=pre_ver,
                update_time=now_dt,
            )
            schedule_obj.is_active = True
            schedule_obj.pre_reminded_version = pre_ver
            return bool(
                now_dt < schedule_obj.expected_resolve_time
                and (schedule_obj.expected_resolve_time - now_dt) <= lead_delta
                and schedule_obj.pre_reminded_version < schedule_obj.schedule_version
            )

        if client_request_id:
            # 两阶段原子占位：
            # 1) 利用 (bk_biz_id, create_request_id) DB 唯一约束先落 is_active=False 占位行锁定 issue_id，
            #    避免 ES 尚未落盘时被提醒 cron 扫描停用；
            # 2) ES 建单成功后激活 is_active=True（重试补建或激活前崩溃恢复均走同一激活逻辑）。
            planned_issue_id = generate_issue_style_id(now_ts)
            due_dt = (
                datetime.fromtimestamp(int(expected_resolve_time), tz=timezone.utc)
                if expected_resolve_time is not None
                else None
            )
            pre_dt = (due_dt - lead_delta) if due_dt is not None else None
            pre_reminded_ver = 1 if (due_dt is not None and due_dt <= ref_now) else 0
            try:
                sched, reserved_created = IssueReminderSchedule.objects.get_or_create(
                    bk_biz_id=bk_biz_id,
                    create_request_id=client_request_id,
                    defaults={
                        "issue_id": planned_issue_id,
                        "expected_resolve_time": due_dt,
                        "remind_receivers": remind_receivers,
                        "schedule_version": 1,
                        "pre_remind_at": pre_dt,
                        "pre_reminded_version": pre_reminded_ver,
                        "timeout_notified_version": 0,
                        "is_active": False,
                        "create_user": operator,
                        "update_user": operator,
                    },
                )
            except IntegrityError:
                sched = IssueReminderSchedule.objects.get(bk_biz_id=bk_biz_id, create_request_id=client_request_id)
                reserved_created = False

            issue_id = sched.issue_id
            if reserved_created:
                create_resp = _materialize_issue(issue_id)
                issue_name = create_resp["name"]
                issue_status = create_resp["status"]
                issue_assignees = list(create_resp.get("assignee") or assignees)
                issue_due = create_resp.get("expected_resolve_time")
                issue_receivers = list(sched.remind_receivers or [])
                created_new_issue = True
                should_immediate_pre_remind = _activate_schedule_after_materialize(sched, issue_status)
            else:
                try:
                    existing_issue = IssueDocument.get_issue_or_raise(issue_id, bk_biz_id=bk_biz_id)
                    issue_name = existing_issue.name
                    issue_status = existing_issue.status
                    issue_assignees = list(existing_issue.assignee or [])
                    issue_due = int(sched.expected_resolve_time.timestamp()) if sched.expected_resolve_time else None
                    issue_receivers = list(sched.remind_receivers or [])
                    # 若上次 ES 已落盘但在激活调度前中断，重试时安全补激活（已超时发过通知或已冻结合并的不重开）
                    if (
                        not sched.is_active
                        and sched.expected_resolve_time is not None
                        and issue_status in IssueStatus.ACTIVE_STATUSES
                        and sched.timeout_notified_version < sched.schedule_version
                        and not IssueMergeResolver.is_frozen(issue_id)
                    ):
                        should_immediate_pre_remind = _activate_schedule_after_materialize(sched, issue_status)
                except IssueNotFoundError:
                    # 上次抢占后 ES 建单未完成：按同一个预分配 issue_id 补齐 ES 持久化并激活调度（幂等）
                    create_resp = _materialize_issue(issue_id)
                    issue_name = create_resp["name"]
                    issue_status = create_resp["status"]
                    issue_assignees = list(create_resp.get("assignee") or assignees)
                    issue_due = create_resp.get("expected_resolve_time")
                    issue_receivers = list(sched.remind_receivers or [])
                    created_new_issue = True
                    should_immediate_pre_remind = _activate_schedule_after_materialize(sched, issue_status)
        else:
            create_resp = _materialize_issue(None)
            issue_id = str(create_resp["issue_id"])
            issue_name = create_resp["name"]
            issue_status = create_resp["status"]
            issue_assignees = list(create_resp.get("assignee") or assignees)
            issue_due = create_resp.get("expected_resolve_time")
            created_new_issue = True

            sched, should_immediate_pre_remind = upsert_reminder_schedule(
                bk_biz_id=bk_biz_id,
                issue_id=issue_id,
                operator=operator,
                expected_resolve_time=issue_due,
                remind_receivers=remind_receivers,
                is_active=(issue_status in IssueStatus.ACTIVE_STATUSES),
                create_request_id=None,
            )
            issue_receivers = list(sched.remind_receivers or [])

        # 建立告警 ↔ Issue 关联（失败时在 data.issue_id 返回已建 Issue ID，供前端仅重试关联）
        try:
            link_alert_to_issue(
                bk_biz_id=bk_biz_id,
                alert_id=alert_id,
                issue_id=issue_id,
                operator=operator,
                source=IssueAlertRelation.SOURCE_MANUAL,
                idempotency_key=client_request_id,
                alert=alert,
            )
        except Exception as exc:
            logger.exception(
                "[issue-followup] link alert failed after create, bk_biz_id=%s issue_id=%s alert_id=%s",
                bk_biz_id,
                issue_id,
                alert_id,
            )
            raise IssueAlertLinkFailedError(data={"issue_id": issue_id, "alert_id": alert_id}) from exc

        # 距到期不足 15 分钟且未到期：新建确认关联后立即提醒一次（透传已知内存态 Issue 防 ES refresh 延迟误取消）
        if should_immediate_pre_remind:
            try:
                known_issue = SimpleNamespace(
                    id=issue_id,
                    bk_biz_id=str(bk_biz_id),
                    name=issue_name,
                    status=issue_status,
                    assignee=issue_assignees,
                )
                dispatch_due_issue_reminders(issue_id=issue_id, known_issues={issue_id: known_issue})
            except Exception:
                logger.warning("[issue-followup] immediate pre-remind failed, issue(%s)", issue_id, exc_info=True)

        # 确认关联成功后再按需执行快捷屏蔽；屏蔽失败不影响跟进成功
        # 无条件先做幂等复用快路径，再经由事务行锁 + 已有关系复用防止并发重试或中途崩溃重复创建屏蔽规则
        shield_cfg = validated_request_data.get("shield")
        shield_result: dict[str, Any] = {"requested": False, "status": "skipped", "shield_id": None, "error": None}
        if shield_cfg and shield_cfg.get("enabled"):
            shield_result["requested"] = True
            existing_shield_rel = (
                IssueShieldRelation.objects.filter(
                    bk_biz_id=bk_biz_id,
                    issue_id=issue_id,
                    source="issue_followup",
                )
                .order_by("-id")
                .first()
            )
            if existing_shield_rel is not None:
                shield_result["status"] = "succeeded"
                shield_result["shield_id"] = existing_shield_rel.shield_id
            else:
                try:
                    shield_item = {
                        **shield_cfg,
                        "alert_id": alert_id,
                        "alert_ids": [alert_id],
                    }
                    created_shield = _create_single_issue_shield(
                        bk_biz_id=bk_biz_id,
                        issue_id=issue_id,
                        item=shield_item,
                        operator=operator,
                        reuse_existing_inline=True,
                    )
                    shield_result["status"] = "succeeded"
                    shield_result["shield_id"] = created_shield["shield_id"]
                except Exception as exc:
                    logger.warning(
                        "[issue-followup] inline shield creation failed (issue linked ok), issue(%s) alert(%s): %s",
                        issue_id,
                        alert_id,
                        exc,
                    )
                    shield_result["status"] = "failed"
                    shield_result["error"] = str(exc)

        return {
            "issue_id": issue_id,
            "bk_biz_id": bk_biz_id,
            "name": issue_name,
            "status": issue_status,
            "source": IssueSource.MANUAL,
            "assignee": issue_assignees,
            "expected_resolve_time": issue_due,
            "remind_receivers": issue_receivers,
            "created": created_new_issue,
            "associated": True,
            "shield_result": shield_result,
        }


class LinkAlertToIssueResource(Resource):
    """告警关联已有 Issue（仅建立关联，保留原有状态、负责人、期限和提醒设置，不重开不建屏蔽）。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        alert_id = serializers.CharField(label="告警ID")
        issue_id = serializers.CharField(label="目标 Issue ID")

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = int(validated_request_data["bk_biz_id"])
        alert_id = str(validated_request_data["alert_id"])
        issue_id = str(validated_request_data["issue_id"])
        operator = get_request_username()

        alert = _fetch_alert_in_biz(alert_id, bk_biz_id)
        if alert is None:
            raise IssueAlertNotFoundError()

        # 先校验业务归属再检查冻结态，避免跨业务探测已合并子 Issue
        issue = IssueDocument.get_issue_or_raise(issue_id, bk_biz_id=bk_biz_id)
        IssueMergeResolver.assert_not_frozen(issue.id)

        created, _ = link_alert_to_issue(
            bk_biz_id=bk_biz_id,
            alert_id=alert_id,
            issue_id=issue.id,
            operator=operator,
            source=IssueAlertRelation.SOURCE_MANUAL,
            alert=alert,
        )

        # 仅在首次建立关系时记录 ALERT_LINK 审计活动，绝不修改 Issue 状态或触发/重置期限提醒
        if created:
            try:
                now_ts = int(time.time())
                IssueActivityDocument.bulk_create(
                    [
                        IssueActivityDocument(
                            issue_id=issue.id,
                            bk_biz_id=str(bk_biz_id),
                            activity_type=IssueActivityType.ALERT_LINK,
                            from_value=None,
                            to_value=alert_id,
                            operator=operator,
                            content=json.dumps({"alert_id": alert_id}, ensure_ascii=False),
                            time=now_ts,
                            create_time=now_ts,
                        )
                    ]
                )
            except Exception:
                logger.warning(
                    "[issue-followup] write ALERT_LINK activity failed, issue(%s) alert(%s)", issue.id, alert_id
                )

        return {
            "bk_biz_id": bk_biz_id,
            "alert_id": alert_id,
            "issue_id": issue.id,
            "display_issue_id": issue.id,
            "status": issue.status,
            "already_linked": not created,
            "associated": True,
        }


class UpdateIssueDeadlineResource(Resource):
    """修改 Issue 预期解决时间与提醒人配置（不修改已创建的屏蔽规则结束时间）。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        issue_id = serializers.CharField(label="Issue ID")
        expected_resolve_time = serializers.IntegerField(label="预期解决时间(Unix秒)", required=False, allow_null=True)
        remind_receivers = serializers.ListField(label="提醒人列表", child=RemindReceiverSerializer(), required=False)

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = int(validated_request_data["bk_biz_id"])
        issue_id = str(validated_request_data["issue_id"])
        operator = get_request_username()

        # 先校验业务归属再检查冻结态，避免跨业务探测已合并子 Issue
        issue = IssueDocument.get_issue_or_raise(issue_id, bk_biz_id=bk_biz_id)
        IssueMergeResolver.assert_not_frozen(issue.id)

        update_deadline = "expected_resolve_time" in validated_request_data
        update_receivers = "remind_receivers" in validated_request_data
        raw_due = validated_request_data.get("expected_resolve_time")
        raw_receivers = validated_request_data.get("remind_receivers")

        activities = []
        if update_deadline:
            resp = api.issue.update_deadline(
                bk_biz_id=bk_biz_id,
                issue_id=issue.id,
                expected_resolve_time=raw_due,
                operator=operator,
            )
            activities = resp.get("activities") or []
            current_due = resp.get("expected_resolve_time")
        else:
            current_due = int(issue.expected_resolve_time) if issue.expected_resolve_time else None

        sched, should_immediate_pre_remind = upsert_reminder_schedule(
            bk_biz_id=bk_biz_id,
            issue_id=issue.id,
            operator=operator,
            expected_resolve_time=raw_due if update_deadline else current_due,
            remind_receivers=raw_receivers if update_receivers else None,
            is_active=(issue.status in IssueStatus.ACTIVE_STATUSES),
            update_deadline=update_deadline,
            update_receivers=update_receivers,
        )

        if should_immediate_pre_remind:
            try:
                dispatch_due_issue_reminders(issue_id=issue.id, known_issues={issue.id: issue})
                sched.refresh_from_db()
            except Exception:
                logger.warning(
                    "[issue-followup] immediate pre-remind after deadline update failed, issue(%s)", issue.id
                )

        return {
            "bk_biz_id": bk_biz_id,
            "issue_id": issue.id,
            "expected_resolve_time": int(sched.expected_resolve_time.timestamp())
            if sched.expected_resolve_time
            else None,
            "is_overdue": is_issue_overdue(issue.status, sched.expected_resolve_time),
            "reminder": serialize_reminder_schedule(sched),
            "activities": activities,
        }


class CreateIssueShieldsResource(Resource):
    """为 Issue 关联告警批量/逐条创建快捷屏蔽（逐条返回 shield_id，部分失败支持仅重试失败项）。"""

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        issue_id = serializers.CharField(label="Issue ID")
        items = serializers.ListField(
            label="待创建的屏蔽项列表", child=FollowUpShieldItemSerializer(), min_length=1, max_length=50
        )

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = int(validated_request_data["bk_biz_id"])
        issue_id = str(validated_request_data["issue_id"])
        operator = get_request_username()

        # 校验 Issue 存在且归属当前业务；若是已合并子 Issue 则归属到主 Issue
        ctx = MergeResolverContext(bk_biz_id)
        ctx.load()
        canonical_issue_id = IssueMergeResolver.resolve_display_id(issue_id, ctx)
        IssueDocument.get_issue_or_raise(canonical_issue_id, bk_biz_id=bk_biz_id)

        succeeded: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        for idx, item in enumerate(validated_request_data["items"]):
            try:
                res = _create_single_issue_shield(
                    bk_biz_id=bk_biz_id,
                    issue_id=canonical_issue_id,
                    item=item,
                    operator=operator,
                )
                succeeded.append({"index": idx, **res})
            except Exception as exc:
                logger.warning(
                    "[issue-followup] create shield item[%d] failed, issue(%s) alert(%s): %s",
                    idx,
                    canonical_issue_id,
                    item.get("alert_id"),
                    exc,
                )
                failed.append(
                    {
                        "index": idx,
                        "alert_id": str(item.get("alert_id") or ""),
                        "error": str(exc),
                    }
                )

        return {
            "bk_biz_id": bk_biz_id,
            "issue_id": canonical_issue_id,
            "succeeded": succeeded,
            "failed": failed,
        }


class ListIssueShieldsResource(Resource):
    """回读 Issue 关联屏蔽规则与各关联告警的真实屏蔽覆盖状态（区分本次规则、其他规则与 unknown）。"""

    MAX_EVAL_ALERTS = 200

    class RequestSerializer(serializers.Serializer):
        bk_biz_id = serializers.IntegerField(label="业务ID")
        issue_id = serializers.CharField(label="Issue ID")
        alert_ids = serializers.CharField(label="可选逗号分隔告警ID", required=False, allow_blank=True, default="")

    def perform_request(self, validated_request_data: dict[str, Any]) -> dict[str, Any]:
        bk_biz_id = int(validated_request_data["bk_biz_id"])
        issue_id = str(validated_request_data["issue_id"])
        now_dt = timezone.now()
        read_partial = False

        ctx = MergeResolverContext(bk_biz_id)
        try:
            ctx.load()
        except Exception:
            read_partial = True

        canonical_issue_id = IssueMergeResolver.resolve_display_id(issue_id, ctx) if not ctx.degraded else issue_id
        scope_issue_ids = (
            IssueMergeResolver.expand_to_full_ids([canonical_issue_id], ctx)
            if not ctx.degraded
            else [canonical_issue_id]
        )
        IssueDocument.get_issue_or_raise(canonical_issue_id, bk_biz_id=bk_biz_id)

        # 1. 读取该 Issue 组关联的所有屏蔽规则
        relations = list(
            IssueShieldRelation.objects.filter(bk_biz_id=bk_biz_id, issue_id__in=scope_issue_ids).order_by("-id")
        )
        rel_by_shield: dict[int, IssueShieldRelation] = {r.shield_id: r for r in relations}
        issue_shield_ids = list(rel_by_shield.keys())
        issue_shield_objs = {s.id: s for s in Shield.objects.filter(bk_biz_id=bk_biz_id, id__in=issue_shield_ids)}

        # 2. 收集待评估的关联告警（过滤非当前业务空间的告警）
        explicit_ids = [s.strip() for s in (validated_request_data.get("alert_ids") or "").split(",") if s.strip()]
        alerts: list[AlertDocument] = []
        try:
            if explicit_ids:
                alerts = [
                    a
                    for a in AlertDocument.mget(ids=explicit_ids[: self.MAX_EVAL_ALERTS])
                    if _is_alert_in_biz(a, bk_biz_id)
                ]
            else:
                db_alert_ids = list(
                    IssueAlertRelation.objects.filter(bk_biz_id=bk_biz_id, issue_id__in=scope_issue_ids).values_list(
                        "alert_id", flat=True
                    )[: self.MAX_EVAL_ALERTS]
                )
                es_hits = (
                    AlertDocument.search(all_indices=True)
                    .filter("term", **{"event.bk_biz_id": bk_biz_id})
                    .filter(build_issue_alert_es_query(scope_issue_ids))
                    .sort("-begin_time")
                    .params(size=self.MAX_EVAL_ALERTS)
                    .execute()
                    .hits
                )
                by_id: dict[str, AlertDocument] = {}
                for h in es_hits:
                    by_id[h.meta.id] = AlertDocument(**h.to_dict())
                missing_db_ids = [aid for aid in db_alert_ids if aid not in by_id]
                if missing_db_ids:
                    for a in AlertDocument.mget(ids=missing_db_ids):
                        if _is_alert_in_biz(a, bk_biz_id):
                            by_id[a.id] = a
                alerts = list(by_id.values())[: self.MAX_EVAL_ALERTS]
        except Exception:
            read_partial = True
            logger.warning("[issue-followup] load alerts for shield coverage failed, issue(%s)", canonical_issue_id)

        # 3. 委派给 api role 的 EvaluateShieldCoverageResource 执行真实 AlertShieldObj 匹配
        #    （web role 无 REDIS_CELERY_CONF，禁止在 web 进程导入 alarm_backends.service.converge.shield.shield_obj）
        shield_covered_alerts: dict[int, list[str]] = {sid: [] for sid in issue_shield_ids}
        alerts_coverage: list[dict[str, Any]] = []
        covered_count = 0
        uncovered_alert_ids: list[str] = []
        unknown_alert_ids: list[str] = []

        if alerts:
            web_alert_map = {a.id: a for a in alerts}
            try:
                eval_resp = api.issue.evaluate_shield_coverage(
                    bk_biz_id=bk_biz_id,
                    alert_ids=[a.id for a in alerts],
                    issue_shield_ids=issue_shield_ids,
                )
                if eval_resp.get("read_partial"):
                    read_partial = True
                raw_covered = eval_resp.get("shield_covered_alerts") or {}
                for sid in issue_shield_ids:
                    shield_covered_alerts[sid] = list(raw_covered.get(str(sid)) or raw_covered.get(sid) or [])
                seen_eval_ids: set[str] = set()
                for entry in eval_resp.get("alerts_coverage") or []:
                    aid = str(entry.get("alert_id") or "")
                    if not aid or aid in seen_eval_ids:
                        continue
                    seen_eval_ids.add(aid)
                    web_alert = web_alert_map.get(aid)
                    item_copy = dict(entry)
                    if web_alert is not None:
                        if not item_copy.get("strategy_id"):
                            item_copy["strategy_id"] = int(getattr(web_alert, "strategy_id", 0) or 0)
                        if not item_copy.get("alert_name"):
                            item_copy["alert_name"] = getattr(web_alert, "alert_name", "") or ""
                    alerts_coverage.append(item_copy)

                # 对账：web 侧已确认归属本业务的告警若 api 侧未返回（如 ES mget 失败或漏返），补齐为 unknown
                for alert in alerts:
                    if alert.id not in seen_eval_ids:
                        read_partial = True
                        alerts_coverage.append(
                            {
                                "alert_id": alert.id,
                                "strategy_id": int(getattr(alert, "strategy_id", 0) or 0),
                                "alert_name": getattr(alert, "alert_name", "") or "",
                                "effective_shield_status": "unknown",
                                "is_shielded_by_issue_rules": False,
                                "is_shielded_by_other_rules": False,
                                "matched_issue_shield_ids": [],
                                "matched_other_shield_ids": [],
                            }
                        )

                for entry in alerts_coverage:
                    st = entry.get("effective_shield_status")
                    if st == "shielded":
                        covered_count += 1
                    elif st == "unshielded":
                        uncovered_alert_ids.append(entry["alert_id"])
                    else:
                        unknown_alert_ids.append(entry["alert_id"])
            except Exception as exc:
                # 滚动升级窗口或 api 不可用时 fail-open 降级为 unknown，绝不误报为 unshielded（PRD §6）
                read_partial = True
                logger.warning(
                    "[issue-followup] evaluate_shield_coverage rpc failed (degrade to unknown), issue(%s): %s",
                    canonical_issue_id,
                    exc,
                )
                for alert in alerts:
                    unknown_alert_ids.append(alert.id)
                    alerts_coverage.append(
                        {
                            "alert_id": alert.id,
                            "strategy_id": int(getattr(alert, "strategy_id", 0) or 0),
                            "alert_name": getattr(alert, "alert_name", "") or "",
                            "effective_shield_status": "unknown",
                            "is_shielded_by_issue_rules": False,
                            "is_shielded_by_other_rules": False,
                            "matched_issue_shield_ids": [],
                            "matched_other_shield_ids": [],
                        }
                    )

        # 5. 组装 Issue 关联屏蔽规则列表
        issue_shields_out: list[dict[str, Any]] = []
        for rel in relations:
            s = issue_shield_objs.get(rel.shield_id)
            if s is None:
                continue
            st_code, st_label = _shield_status_info(s, now_dt)
            dim_cfg = s.dimension_config or {}
            dim_conds = dim_cfg.get("dimension_conditions") or []
            dim_display = (
                format_dimension_conditions_display(dim_conds) if dim_conds else dim_cfg.get("_dimensions", "")
            )
            issue_shields_out.append(
                {
                    "shield_id": s.id,
                    "status": st_code,
                    "status_display": st_label,
                    "is_enabled": bool(s.is_enabled),
                    "category": s.category,
                    "strategy_id": rel.strategy_id or int(dim_cfg.get("strategy_id") or 0),
                    "begin_time": timezone.localtime(s.begin_time).strftime("%Y-%m-%d %H:%M:%S")
                    if s.begin_time
                    else "",
                    "end_time": timezone.localtime(s.end_time).strftime("%Y-%m-%d %H:%M:%S") if s.end_time else "",
                    "failure_time": (
                        timezone.localtime(s.failure_time).strftime("%Y-%m-%d %H:%M:%S") if s.failure_time else ""
                    ),
                    "description": s.description or "",
                    "dimensions_display": dim_display,
                    "dimension_conditions": dim_conds,
                    "target_alert_ids": list(rel.alert_ids or []),
                    "covered_alert_ids": shield_covered_alerts.get(s.id, []),
                    "create_user": rel.create_user or s.create_user or "",
                    "create_time": int(rel.create_time.timestamp()) if rel.create_time else 0,
                }
            )

        return {
            "bk_biz_id": bk_biz_id,
            "issue_id": canonical_issue_id,
            "read_partial": read_partial,
            "issue_shields": issue_shields_out,
            "alerts_coverage": alerts_coverage,
            "summary": {
                "total_alerts": len(alerts),
                "covered_count": covered_count,
                "uncovered_alert_ids": uncovered_alert_ids,
                "unknown_alert_ids": unknown_alert_ids,
            },
        }

# Generated manually for 043-alert-followup-issue (additive only, forward-compatible)

from django.db import migrations, models

import bkmonitor.utils.db.fields


class Migration(migrations.Migration):
    dependencies = [
        ("bkmonitor", "0215_strategy_bcs_rule_key"),
    ]

    operations = [
        migrations.CreateModel(
            name="IssueAlertRelation",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("is_enabled", models.BooleanField(default=True, verbose_name="是否启用")),
                ("is_deleted", models.BooleanField(default=False, verbose_name="是否删除")),
                ("create_user", models.CharField(blank=True, default="", max_length=32, verbose_name="创建人")),
                ("create_time", models.DateTimeField(auto_now_add=True, verbose_name="创建时间")),
                ("update_user", models.CharField(blank=True, default="", max_length=32, verbose_name="最后修改人")),
                ("update_time", models.DateTimeField(auto_now=True, verbose_name="最后修改时间")),
                ("bk_biz_id", models.IntegerField(verbose_name="业务 ID")),
                ("alert_id", models.CharField(max_length=64, verbose_name="告警 ID")),
                ("issue_id", models.CharField(max_length=64, verbose_name="Issue ID")),
                ("source", models.CharField(default="manual", max_length=16, verbose_name="关联来源")),
                (
                    "idempotency_key",
                    models.CharField(blank=True, default=None, max_length=64, null=True, verbose_name="幂等键"),
                ),
            ],
            options={
                "verbose_name": "Issue 告警关联关系",
                "db_table": "bkmonitor_issue_alert_relation",
                "indexes": [
                    models.Index(fields=["bk_biz_id", "alert_id"], name="idx_iar_biz_alert"),
                    models.Index(fields=["bk_biz_id", "issue_id"], name="idx_iar_biz_issue"),
                    models.Index(fields=["issue_id"], name="idx_iar_issue"),
                    models.Index(fields=["bk_biz_id", "idempotency_key"], name="idx_iar_biz_idem"),
                ],
            },
        ),
        migrations.AddConstraint(
            model_name="issuealertrelation",
            constraint=models.UniqueConstraint(
                fields=("bk_biz_id", "alert_id", "issue_id"),
                name="uniq_issue_alert_relation",
            ),
        ),
        migrations.CreateModel(
            name="IssueShieldRelation",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("is_enabled", models.BooleanField(default=True, verbose_name="是否启用")),
                ("is_deleted", models.BooleanField(default=False, verbose_name="是否删除")),
                ("create_user", models.CharField(blank=True, default="", max_length=32, verbose_name="创建人")),
                ("create_time", models.DateTimeField(auto_now_add=True, verbose_name="创建时间")),
                ("update_user", models.CharField(blank=True, default="", max_length=32, verbose_name="最后修改人")),
                ("update_time", models.DateTimeField(auto_now=True, verbose_name="最后修改时间")),
                ("bk_biz_id", models.IntegerField(verbose_name="业务 ID")),
                ("issue_id", models.CharField(max_length=64, verbose_name="Issue ID")),
                ("shield_id", models.IntegerField(verbose_name="屏蔽规则 ID")),
                (
                    "alert_ids",
                    bkmonitor.utils.db.fields.JsonField(
                        blank=True, default=list, verbose_name="创建时指定的告警 ID 列表"
                    ),
                ),
                ("strategy_id", models.IntegerField(default=0, verbose_name="策略 ID")),
                ("source", models.CharField(default="issue_followup", max_length=32, verbose_name="创建来源")),
            ],
            options={
                "verbose_name": "Issue 屏蔽规则关联关系",
                "db_table": "bkmonitor_issue_shield_relation",
                "indexes": [
                    models.Index(fields=["bk_biz_id", "issue_id"], name="idx_isr_biz_issue"),
                    models.Index(fields=["shield_id"], name="idx_isr_shield"),
                ],
            },
        ),
        migrations.AddConstraint(
            model_name="issueshieldrelation",
            constraint=models.UniqueConstraint(
                fields=("bk_biz_id", "issue_id", "shield_id"),
                name="uniq_issue_shield_relation",
            ),
        ),
        migrations.CreateModel(
            name="IssueReminderSchedule",
            fields=[
                ("id", models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("is_enabled", models.BooleanField(default=True, verbose_name="是否启用")),
                ("is_deleted", models.BooleanField(default=False, verbose_name="是否删除")),
                ("create_user", models.CharField(blank=True, default="", max_length=32, verbose_name="创建人")),
                ("create_time", models.DateTimeField(auto_now_add=True, verbose_name="创建时间")),
                ("update_user", models.CharField(blank=True, default="", max_length=32, verbose_name="最后修改人")),
                ("update_time", models.DateTimeField(auto_now=True, verbose_name="最后修改时间")),
                ("bk_biz_id", models.IntegerField(db_index=True, verbose_name="业务 ID")),
                ("issue_id", models.CharField(max_length=64, unique=True, verbose_name="Issue ID")),
                (
                    "expected_resolve_time",
                    models.DateTimeField(blank=True, db_index=True, null=True, verbose_name="预期解决时间"),
                ),
                (
                    "remind_receivers",
                    bkmonitor.utils.db.fields.JsonField(blank=True, default=list, verbose_name="提醒人配置"),
                ),
                ("schedule_version", models.IntegerField(default=1, verbose_name="计划版本号")),
                (
                    "pre_remind_at",
                    models.DateTimeField(blank=True, db_index=True, null=True, verbose_name="到期前提醒时间"),
                ),
                ("pre_reminded_version", models.IntegerField(default=0, verbose_name="已发到期前提醒版本号")),
                ("pre_reminded_time", models.DateTimeField(blank=True, null=True, verbose_name="最近到期前提醒时间")),
                ("timeout_notified_version", models.IntegerField(default=0, verbose_name="已发超时通知版本号")),
                ("timeout_notified_time", models.DateTimeField(blank=True, null=True, verbose_name="最近超时通知时间")),
                ("is_active", models.BooleanField(db_index=True, default=True, verbose_name="调度是否启用")),
                ("last_error", models.TextField(blank=True, default="", verbose_name="最近一次发送异常")),
                ("last_error_time", models.DateTimeField(blank=True, null=True, verbose_name="最近异常时间")),
                (
                    "create_request_id",
                    models.CharField(blank=True, default=None, max_length=64, null=True, verbose_name="建单幂等键"),
                ),
            ],
            options={
                "verbose_name": "Issue 期限提醒计划",
                "db_table": "bkmonitor_issue_reminder_schedule",
                "indexes": [
                    models.Index(fields=["is_active", "pre_remind_at"], name="idx_irs_active_pre"),
                    models.Index(fields=["is_active", "expected_resolve_time"], name="idx_irs_active_due"),
                ],
            },
        ),
        migrations.AddConstraint(
            model_name="issuereminderschedule",
            constraint=models.UniqueConstraint(
                fields=("bk_biz_id", "create_request_id"),
                name="uniq_irs_biz_req_id",
            ),
        ),
    ]

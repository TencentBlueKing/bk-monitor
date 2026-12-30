"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from datetime import timedelta

from django.db import models
from django.db.models import Q
from django.utils import timezone


def local_day():
    return timezone.localdate(timezone.now(), timezone.get_default_timezone())


class ESIndexMaintenancePolicy(models.Model):
    """空租户、集群 0 为全局默认。只从物理集群归属租户继承，避免调用方改变并发。"""

    id = models.BigAutoField(primary_key=True)
    bk_tenant_id = models.CharField(max_length=64, default="", blank=True)
    cluster_id = models.BigIntegerField(default=0)
    enabled = models.BooleanField(null=True)
    paused = models.BooleanField(null=True)
    plan_ahead_days = models.PositiveIntegerField(null=True)
    execution_mode = models.CharField(max_length=16, null=True)
    max_concurrency = models.PositiveIntegerField(null=True)
    time_windows = models.JSONField(null=True)
    delete_config = models.JSONField(default=dict)
    warm_config = models.JSONField(default=dict)
    description = models.TextField(blank=True, default="")
    create_time = models.DateTimeField(auto_now_add=True)
    update_time = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = (("bk_tenant_id", "cluster_id"),)

    @classmethod
    def resolve(cls, cluster_id):
        from .storage import ClusterInfo

        rows = {(p.bk_tenant_id, p.cluster_id): p for p in cls.objects.filter(cluster_id__in=(0, cluster_id))}
        policy = dict(
            enabled=False,
            paused=False,
            plan_ahead_days=1,
            execution_mode="serial",
            max_concurrency=1,
            time_windows=[],
            delete_config={},
            warm_config={},
        )
        if not rows:
            return policy
        tenant = None
        if any(owner for owner, _ in rows):
            tenant = ClusterInfo.objects.filter(cluster_id=cluster_id).values_list("bk_tenant_id", flat=True).first()
        for key in [("", 0), (tenant, 0), (tenant, cluster_id), ("", cluster_id)]:
            row = rows.get(key)
            if row is None:
                continue
            for field in policy:
                value = getattr(row, field)
                if isinstance(value, dict):
                    policy[field].update({k: v for k, v in value.items() if v is not None})
                elif value is not None:
                    policy[field] = value
        return policy


def in_window(now, windows):
    minute = timezone.localtime(now, timezone.get_default_timezone()).strftime("%H:%M")
    for window in windows:
        start, end = window["start"], window["end"]
        if start <= minute < end or (start > end and (minute >= start or minute < end)):
            return True
    return not windows


class ESIndexOperation(models.Model):
    """按计划日保存维护操作。同一物理索引允许先清别名再降冷。"""

    DELETE = "DELETE"
    DELETE_ALIAS = "DELETE_ALIAS"
    REALLOCATE = "REALLOCATE"
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    CONFIRMING = "CONFIRMING"
    DONE = "DONE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    id = models.BigAutoField(primary_key=True)
    bk_tenant_id = models.CharField(max_length=256)
    cluster_id = models.BigIntegerField()
    table_id = models.CharField(max_length=128)
    index_name = models.CharField(max_length=255)
    operation = models.CharField(max_length=16)
    reason = models.CharField(max_length=24)
    status = models.CharField(max_length=16, default=PENDING)
    plan_date = models.DateField(default=local_day)
    scheduled_at = models.DateTimeField(default=timezone.now)
    index_size_bytes = models.BigIntegerField(null=True)
    shard_count = models.PositiveIntegerField(null=True)
    marked_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    started_at = models.DateTimeField(null=True)
    submitted_at = models.DateTimeField(null=True)
    next_check_at = models.DateTimeField(null=True)
    execution_policy = models.CharField(max_length=16, default="completion")
    target = models.JSONField(default=dict)
    finished_at = models.DateTimeField(null=True)
    attempts = models.PositiveIntegerField(default=0)
    next_retry_at = models.DateTimeField(null=True)
    last_error = models.CharField(max_length=128, default="")

    class Meta:
        unique_together = (("bk_tenant_id", "cluster_id", "index_name", "plan_date", "operation"),)
        indexes = [
            models.Index(fields=["cluster_id", "status", "operation", "plan_date", "scheduled_at"], name="es_op_queue"),
            models.Index(fields=["cluster_id", "status", "next_check_at"], name="es_op_confirm"),
            models.Index(fields=["cluster_id", "operation", "submitted_at"], name="es_op_submit"),
        ]

    @classmethod
    def plan_summary(cls, cluster_id, through_date):
        """按原计划日期列出截至指定日的积压与在途量。别名清理不计入物理存储量。"""
        tasks = cls.objects.filter(
            cluster_id=cluster_id, plan_date__lte=through_date, status__in=(cls.PENDING, cls.RUNNING, cls.CONFIRMING)
        )
        physical = ~Q(operation=cls.DELETE_ALIAS)
        return (
            tasks.values("plan_date", "operation", "status")
            .annotate(
                index_count=models.Count("index_name", distinct=True),
                size_bytes=models.Sum("index_size_bytes", filter=physical),
                unknown_size=models.Count("pk", filter=physical & Q(index_size_bytes=None)),
                shards=models.Sum("shard_count", filter=physical),
                unknown_shards=models.Count("pk", filter=physical & Q(shard_count=None)),
            )
            .order_by("plan_date", "operation", "status")
        )

    @classmethod
    def mark(cls, storage, cluster_id, indices, reason, *, scheduled_at=None, index_stats=None, shard_counts=None):
        if not indices:
            return
        now = timezone.now()
        due = scheduled_at or now
        day = timezone.localdate(due, timezone.get_default_timezone())
        operation = {"WARM": cls.REALLOCATE, "ALIAS": cls.DELETE_ALIAS, "HISTORY_ALIAS": cls.DELETE_ALIAS}.get(
            reason, cls.DELETE
        )
        scope = dict(bk_tenant_id=storage.bk_tenant_id, cluster_id=cluster_id, table_id=storage.table_id)
        rows = cls.objects.filter(**scope, index_name__in=indices)
        active = rows.filter(status__in=[cls.PENDING, cls.RUNNING, cls.CONFIRMING])
        if operation == cls.DELETE:
            rows.filter(status=cls.PENDING, plan_date__gte=day).exclude(operation=cls.DELETE).update(
                status=cls.CANCELLED, finished_at=now
            )
        else:
            blocked = set(active.filter(operation=cls.DELETE, plan_date__lte=day).values_list("index_name", flat=True))
            indices = [name for name in indices if name not in blocked]
            if not indices:
                return
        # 已有积压不按天复制。提前到期的任务可替代未来的同类计划。
        same = rows.filter(operation=operation)
        same.filter(plan_date__gt=day, status=cls.PENDING, index_name__in=indices).update(
            status=cls.CANCELLED, finished_at=now
        )
        existing = set(active.filter(operation=operation, plan_date__lte=day).values_list("index_name", flat=True))
        today = same.filter(plan_date=day, index_name__in=indices)
        values = dict(
            reason=reason,
            scheduled_at=due,
            status=cls.PENDING,
            marked_at=now,
            updated_at=now,
            attempts=0,
            next_retry_at=None,
            started_at=None,
            submitted_at=None,
            next_check_at=None,
            finished_at=None,
            last_error="",
            target={},
        )
        today.filter(status__in=[cls.FAILED, cls.CANCELLED]).exclude(index_name__in=existing).update(**values)
        stats = (index_stats or {}).get("indices", {})
        shard_counts = shard_counts or {}
        # 只更新尚未领取的计划估算，避免用重扫覆盖重试状态、领取时间或提交结果。
        existing.update(today.values_list("index_name", flat=True))
        changed = []
        for row in today.filter(status=cls.PENDING, attempts=0):
            size = stats.get(row.index_name, {}).get("total", {}).get("store", {}).get("size_in_bytes")
            count = shard_counts.get(row.index_name, row.shard_count)
            if size is None:
                size = row.index_size_bytes
            if (size, count) != (row.index_size_bytes, row.shard_count):
                row.index_size_bytes, row.shard_count = size, count
                changed.append(row)
        if changed:
            today.filter(status=cls.PENDING).bulk_update(changed, ["index_size_bytes", "shard_count"], batch_size=500)
        cls.objects.bulk_create(
            [
                cls(
                    **scope,
                    operation=operation,
                    index_name=name,
                    plan_date=day,
                    **values,
                    shard_count=shard_counts.get(name),
                    index_size_bytes=stats.get(name, {}).get("total", {}).get("store", {}).get("size_in_bytes"),
                )
                for name in indices
                if name not in existing
            ],
            ignore_conflicts=True,
            batch_size=500,
        )

    @property
    def warm(self):
        return self.operation == self.REALLOCATE

    def config(self, policy):
        return policy.get("warm_config" if self.warm else "delete_config", {})

    def interval(self, config):
        if self.operation == self.DELETE_ALIAS:
            return 0
        if not self.warm and self.index_size_bytes is not None:
            for rule in sorted(config.get("size_intervals", []), key=lambda item: item["max_gib"]):
                if self.index_size_bytes <= rule["max_gib"] * 1024**3:
                    return rule["seconds"]
        return config.get("interval_seconds", 0 if self.warm else 60)

    @classmethod
    def take_next(cls, cluster_id, policy):
        """在物理集群锁内领取。确认中的操作跨调度周期占用并发。"""
        now = timezone.now()
        rows = cls.objects.filter(cluster_id=cluster_id)
        active = list(rows.filter(status__in=[cls.RUNNING, cls.CONFIRMING]))
        if len(active) >= policy.get("max_concurrency", 1):
            return None
        pending = rows.filter(
            Q(next_retry_at=None) | Q(next_retry_at__lte=now),
            status=cls.PENDING,
            scheduled_at__lte=now,
            plan_date__lte=local_day(),
        ).exclude(index_name__in=[r.index_name for r in active])
        choices = []
        for op in (cls.DELETE, cls.DELETE_ALIAS, cls.REALLOCATE):
            warm = op == cls.REALLOCATE
            if policy.get("execution_mode", "serial") != "parallel" and any(r.warm != warm for r in active):
                continue
            cfg = policy.get("warm_config" if warm else "delete_config", {})
            if not cfg.get("enabled", True) or not in_window(
                now, cfg.get("time_windows", policy.get("time_windows", []))
            ):
                continue
            if sum(r.warm == warm for r in active) >= cfg.get("max_concurrency", 1):
                continue
            # 同类请求尚未完成提交，无法确定按大小限速的起点。
            if (
                op != cls.DELETE_ALIAS
                and any(r.operation == op and r.status == cls.RUNNING for r in active)
                and (cfg.get("interval_seconds", 0 if warm else 60) or cfg.get("size_intervals"))
            ):
                continue
            group = pending.filter(operation=op)
            if op != cls.DELETE:
                group = group.exclude(
                    index_name__in=rows.filter(operation=cls.DELETE, status=cls.PENDING, scheduled_at__lte=now).values(
                        "index_name"
                    )
                )
            task = group.order_by("plan_date", "marked_at", "id").first()
            if not task:
                continue
            last = rows.filter(operation=op, submitted_at__isnull=False).order_by("-submitted_at").first()
            if last:
                base = last.submitted_at
                if last.finished_at and (last.execution_policy == "interval" or cfg.get("max_concurrency", 1) == 1):
                    base = last.finished_at
                if now < base + timedelta(seconds=last.interval(cfg)):
                    continue
            choices.append(task)
        if not choices:
            return None

        first_batch = not rows.filter(started_at__isnull=False, plan_date=local_day()).exists()

        def priority(item):
            supplement = timezone.localdate(item.marked_at, timezone.get_default_timezone()) >= item.plan_date
            # 同日预排的删除先执行，临时补录按到达顺序，防止持续补录饿死降冷。
            return (
                item.plan_date,
                supplement,
                item.warm if first_batch or not supplement else False,
                item.marked_at,
                item.id,
            )

        task = min(choices, key=priority)
        task.started_at = now
        task.next_check_at = now + timedelta(minutes=10)
        task.submitted_at = None
        task.status = cls.RUNNING
        task.execution_policy = task.config(policy).get("execution_policy", "completion")
        if rows.filter(pk=task.pk, status=cls.PENDING).update(
            status=cls.RUNNING,
            started_at=now,
            execution_policy=task.execution_policy,
            next_check_at=task.next_check_at,
            submitted_at=None,
        ):
            return task
        return None

    def submitting(self, target=None):
        self.submitted_at = timezone.now()
        self.target = target or {}
        self.save(update_fields=["submitted_at", "target", "index_size_bytes", "updated_at"])

    def finish(self, error="", *, cancelled=False):
        now = timezone.now()
        self.finished_at = now
        self.next_retry_at = None
        self.next_check_at = None
        self.last_error = error
        self.status = self.CANCELLED if cancelled else self.DONE
        if not cancelled:
            self.attempts += 1
            if error:
                self.status = self.FAILED
                if self.attempts < 3:
                    self.status = self.PENDING
                    self.next_retry_at = now + timedelta(minutes=self.attempts)
                    self.finished_at = None
        self.save()

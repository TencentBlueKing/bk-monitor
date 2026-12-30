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

from django.conf import settings
from django.db import models
from django.db.models import Max, Q
from django.utils import timezone


def maintenance_clusters():
    return settings.ES_INDEX_MAINTENANCE_CONFIG.get("cluster_ids", [])


class ESIndexOperation(models.Model):
    """按租户、实际集群和物理索引保存当前维护任务。"""

    DELETE = "DELETE"
    REALLOCATE = "REALLOCATE"
    PENDING = "PENDING"
    RUNNING = "RUNNING"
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
    marked_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    finished_at = models.DateTimeField(null=True)
    attempts = models.PositiveIntegerField(default=0)
    next_retry_at = models.DateTimeField(null=True)
    last_error = models.CharField(max_length=128, default="")
    last_delete_at = models.DateTimeField(null=True)
    last_reallocate_at = models.DateTimeField(null=True)

    class Meta:
        unique_together = (("bk_tenant_id", "cluster_id", "index_name"),)
        indexes = [
            models.Index(fields=["cluster_id", "status", "operation", "marked_at"], name="es_op_queue"),
            models.Index(fields=["cluster_id", "last_delete_at"], name="es_op_delete"),
            models.Index(fields=["cluster_id", "last_reallocate_at"], name="es_op_reallocate"),
        ]

    @classmethod
    def mark(cls, storage, cluster_id, indices, reason):
        if not indices:
            return
        operation = cls.REALLOCATE if reason == "WARM" else cls.DELETE
        scope = dict(bk_tenant_id=storage.bk_tenant_id, cluster_id=cluster_id, table_id=storage.table_id)
        values = dict(operation=operation, reason=reason)
        rows = cls.objects.filter(**scope, index_name__in=indices)
        existing = set(rows.values_list("index_name", flat=True))
        cls.objects.bulk_create(
            [cls(**scope, **values, index_name=name) for name in indices if name not in existing],
            ignore_conflicts=True,
            batch_size=500,
        )
        # 同一轮中索引仍在 ES，降冷扫描不能覆盖待删标记。重复扫描保留重试次数和排队时间。
        replace = Q(status=cls.CANCELLED) | Q(status=cls.FAILED, operation=operation)
        if operation == cls.DELETE:
            replace |= Q(operation=cls.REALLOCATE)
        else:
            replace |= Q(status=cls.DONE, operation=cls.REALLOCATE)
        now = timezone.now()
        rows.filter(replace).exclude(status=cls.RUNNING).update(
            **values,
            status=cls.PENDING,
            marked_at=now,
            updated_at=now,
            attempts=0,
            next_retry_at=None,
            finished_at=None,
            last_error="",
        )

    @classmethod
    def take_next(cls, cluster_id, policy):
        """在集群执行锁内调用。按请求结束时间限速，冷却期间不占用 worker。"""
        now = timezone.now()
        rows = cls.objects.filter(cluster_id=cluster_id)
        # 取得独占锁后遗留的 RUNNING 来自中断的执行，按结果未知处理。
        interrupted = rows.filter(status=cls.RUNNING).first()
        if interrupted:
            interrupted.finish("Interrupted")
            return None
        last = rows.aggregate(delete=Max("last_delete_at"), cold=Max("last_reallocate_at"))
        pending = rows.filter(status=cls.PENDING)
        deleting = pending.filter(operation=cls.DELETE).exists()
        delay = policy.get("delete_interval_seconds", 60) if deleting else policy.get("cooldown_seconds", 1800)
        if last["delete"] and now < last["delete"] + timedelta(seconds=delay):
            return None
        if last["cold"] and now < last["cold"] + timedelta(seconds=policy.get("reallocate_interval_seconds", 120)):
            return None
        task = (
            pending.filter(
                Q(next_retry_at=None) | Q(next_retry_at__lte=now),
                operation=cls.DELETE if deleting else cls.REALLOCATE,
            )
            .order_by("marked_at", "id")
            .first()
        )
        if task and rows.filter(pk=task.pk, status=cls.PENDING, operation=task.operation).update(
            status=cls.RUNNING, updated_at=now
        ):
            task.status = cls.RUNNING
            return task
        return None

    def finish(self, error="", *, cancelled=False):
        now = timezone.now()
        self.finished_at = now
        self.next_retry_at = None
        self.last_error = error
        self.status = self.CANCELLED if cancelled else self.DONE
        if not cancelled:
            if self.operation == self.DELETE:
                self.last_delete_at = now
            else:
                self.last_reallocate_at = now
            self.attempts += 1
            if error:
                self.status = self.FAILED
                if self.attempts < 3:
                    self.status = self.PENDING
                    self.next_retry_at = now + timedelta(minutes=self.attempts)
                    self.finished_at = None
        self.save()

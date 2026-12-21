"""
索引组聚类路由同步、删组清理与失败恢复的异步任务。
"""

from blueapps.contrib.celery_tools.periodic import periodic_task
from celery.schedules import crontab
from django.utils import timezone

from apps.log_clustering.handlers.group import (
    GroupClusteringDeleteTaskRunner,
    GroupClusteringRouteSyncer,
)
from apps.log_clustering.models import (
    ClusteringGroupDeleteTask,
    ClusteringGroupRouteState,
)
from apps.utils.log import logger
from apps.utils.task import high_priority_task


@high_priority_task(
    ignore_result=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def sync_group_clustering_routes(group_id: int, tenant_id: str | None = None):
    result = GroupClusteringRouteSyncer(group_id, tenant_id=tenant_id).sync()
    return result


@high_priority_task(
    ignore_result=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def run_group_clustering_delete_task(task_id: int):
    GroupClusteringDeleteTaskRunner(task_id).run()


@periodic_task(run_every=crontab(minute="*/2"))
def reconcile_group_clustering_routes():
    """补发入队丢失或执行失败的路由同步、删组任务与未完成策略操作。"""
    for tenant_id, group_id in ClusteringGroupRouteState.objects.filter(pending_sync=True).values_list(
        "bk_tenant_id", "index_set_id"
    )[:500]:
        try:
            sync_group_clustering_routes.delay(group_id, tenant_id)
        except Exception:
            ClusteringGroupRouteState.objects.filter(
                bk_tenant_id=tenant_id, index_set_id=group_id
            ).update(last_error="dispatch_failed", updated_at=timezone.now())
            logger.exception(
                "reconcile group clustering route dispatch failed, tenant=%s group_id=%s",
                tenant_id,
                group_id,
            )
    for task_id in ClusteringGroupDeleteTask.objects.exclude(
        stage=ClusteringGroupDeleteTask.Stage.DONE
    ).values_list("pk", flat=True)[:500]:
        try:
            run_group_clustering_delete_task.delay(task_id)
        except Exception:
            logger.exception("reconcile group delete task dispatch failed, task_id=%s", task_id)


@high_priority_task(
    ignore_result=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 5},
)
def sync_remark_owner_notice(kind: str, target_id: int):
    """负责人变更后按绑定重试通知组同步，任务执行前重读最新状态避免旧任务覆盖。"""
    from apps.log_clustering.handlers.group_pattern import (
        sync_group_binding_owner_notice,
        sync_single_remark_owner_notice,
    )

    if kind == "group":
        sync_group_binding_owner_notice(target_id)
    elif kind == "single":
        sync_single_remark_owner_notice(target_id)

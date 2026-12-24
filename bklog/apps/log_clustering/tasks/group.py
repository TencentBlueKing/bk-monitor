from django.db import transaction

from apps.log_clustering.exceptions import ClusteringGroupLockException
from apps.log_clustering.handlers.group import sync_group_clustering_routes
from apps.utils.lock import RedisLock
from apps.utils.task import high_priority_task


@high_priority_task(
    ignore_result=True, autoretry_for=(Exception,), retry_backoff=4, retry_jitter=False, retry_kwargs={"max_retries": 5}
)
def sync_group_routes(group_id):
    lock = RedisLock(f"bklog:group_clustering:{group_id}", ttl=60)
    if not lock.acquire():
        raise ClusteringGroupLockException(ClusteringGroupLockException.MESSAGE.format(group_id=group_id))
    try:
        sync_group_clustering_routes(group_id)
    finally:
        lock.release()


def schedule_group_clustering_route_sync(group_ids):
    for group_id in set(group_ids):
        transaction.on_commit(lambda pk=group_id: sync_group_routes.delay(pk), robust=True)

"""
幂等补建存量索引组聚类路由，并按统一有效成员口径清理 M=0 的空组路由。
"""

from django.core.management.base import BaseCommand

from apps.log_clustering.handlers.group import schedule_group_clustering_route_sync
from apps.log_clustering.models import ClusteringGroupDeleteTask
from apps.log_search.models import LogIndexSet, Space


class Command(BaseCommand):
    help = "幂等同步存量索引组的日志聚类路由"

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=200)
        parser.add_argument("--group-ids", type=int, nargs="*", default=None)

    def handle(self, *args, **options):
        batch_size = max(1, options["batch_size"])
        queryset = LogIndexSet.objects.filter(is_group=True).order_by("index_set_id")
        if options["group_ids"]:
            queryset = queryset.filter(index_set_id__in=options["group_ids"])
        deleting_ids = set(
            ClusteringGroupDeleteTask.objects.exclude(
                stage=ClusteringGroupDeleteTask.Stage.DONE
            ).values_list("index_set_id", flat=True)
        )
        pending = []
        scheduled = 0
        for group in queryset.iterator(chunk_size=batch_size):
            if group.index_set_id in deleting_ids:
                continue
            tenant_id = Space.get_tenant_id(space_uid=group.space_uid, is_need_default=False)
            if not tenant_id:
                continue
            pending.append((tenant_id, group.index_set_id))
            if len(pending) >= batch_size:
                for tenant_id, group_id in pending:
                    schedule_group_clustering_route_sync([group_id], tenant_id=tenant_id)
                    scheduled += 1
                pending = []
        for tenant_id, group_id in pending:
            schedule_group_clustering_route_sync([group_id], tenant_id=tenant_id)
            scheduled += 1
        self.stdout.write(self.style.SUCCESS(f"scheduled {scheduled} group clustering route sync tasks"))

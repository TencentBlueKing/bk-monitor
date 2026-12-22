from django.core.management.base import BaseCommand

from apps.log_clustering.constants import ClusteringRuntimePhaseEnum as Phase
from apps.log_clustering.handlers.group import schedule_group_clustering_route_sync
from apps.log_clustering.models import LogClusteringRuntime
from apps.log_search.constants import IndexSetDataType
from apps.log_search.models import LogIndexSetData, Scenario


class Command(BaseCommand):
    help = "补建自采聚类子集所属索引组的聚类路由，或指定索引组重新同步"

    def add_arguments(self, parser):
        parser.add_argument("--group-id", type=int, action="append")

    def handle(self, **options):
        group_ids = options["group_id"]
        if not group_ids:
            children = LogClusteringRuntime.objects.filter(
                source_type=Scenario.LOG, phase__in=[Phase.RUNNING.value, Phase.UPDATING.value]
            ).values_list("index_set_id", flat=True)
            group_ids = (
                LogIndexSetData.objects.filter(
                    type=IndexSetDataType.INDEX_SET.value, result_table_id__in=list(children)
                )
                .values_list("index_set_id", flat=True)
                .distinct()
            )
        schedule_group_clustering_route_sync(group_ids)

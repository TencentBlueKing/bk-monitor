"""索引组共享子集的聚类结果，不创建独立的聚类任务。"""

from functools import cached_property

from django.db import transaction
from rest_framework.exceptions import ValidationError

from apps.api import TransferApi
from apps.log_clustering.constants import QUIX_SIGNATURE_FIELD, SIGNATURE_FIELD, ClusteringRuntimePhaseEnum as Phase
from apps.log_clustering.handlers.quix.adapter import DISTANCE_THRESHOLD, build_store_targets
from apps.log_clustering.models import ClusteringConfig, LogClusteringRuntime
from apps.log_databus.constants import STORAGE_CLUSTER_TYPE
from apps.log_databus.models import CollectorConfig
from apps.log_search.handlers.index_set import BaseIndexSetHandler, IndexSetHandler
from apps.log_search.models import LogIndexSet, Scenario, Space
from bkm_space.utils import parse_space_uid, space_uid_to_bk_biz_id


GROUP_QUERY_CONFIG = {"distance_threshold": DISTANCE_THRESHOLD}


def group_config(group, *, for_update=False):
    configs = ClusteringConfig.objects.filter(index_set_id=group.index_set_id, is_group=True)
    if for_update:
        # 首次写入尚无配置行可锁，先锁索引组，再读取最新配置。
        LogIndexSet.objects.filter(is_group=True).select_for_update().get(pk=group.pk)
        configs = configs.select_for_update()
    config = configs.first()
    if config:
        return config
    # 只读请求使用内存默认值，首次配置分组字段或策略时再落库。
    biz_id = space_uid_to_bk_biz_id(group.space_uid)
    config = ClusteringConfig(
        index_set_id=group.index_set_id,
        bk_biz_id=biz_id,
        related_space_pre_bk_biz_id=biz_id,
        is_group=True,
        signature_enable=False,
        access_finished=False,
        min_members=0,
        max_log_length=0,
        max_dist_list="",
        predefined_varibles="",
        delimeter="",
        clustering_fields="",
        group_fields=[],
    )
    if for_update:
        config.save()
    return config


class GroupClusteringContext:
    def __init__(self, group):
        self.group = group
        self.group_id = group.index_set_id
        self.tenant_id = Space.get_tenant_id(space_uid=group.space_uid)
        members = (
            LogIndexSet.objects.filter(index_set_id__in=group.get_child_index_set_ids(), is_active=True, is_group=False)
            .order_by("index_set_id")
            .values_list("index_set_id", "index_set_name", "space_uid", "is_platform_index")
        )
        # 聚类路由只注册在组空间，不继承平台级子集的行过滤。范围外成员仅计数。
        self.children = {
            pk: name for pk, name, space_uid, platform in members if space_uid == group.space_uid and not platform
        }
        self.excluded_count = len(members) - len(self.children)
        runtimes = LogClusteringRuntime.objects.filter(
            bk_tenant_id=self.tenant_id, index_set_id__in=self.children
        ).only("index_set_id", "source_type", "table_id", "active_config", "phase")
        self.bkdata_ids = {rt.index_set_id for rt in runtimes if rt.is_bkdata}
        runtimes = [rt for rt in runtimes if rt.source_type == Scenario.LOG]
        self.runtimes = {
            rt.index_set_id: rt
            for rt in runtimes
            if rt.phase in (Phase.RUNNING.value, Phase.UPDATING.value) and rt.active_config
        }
        self.transitioning = any(
            rt.phase in (Phase.ENABLING.value, Phase.DISABLING.value, Phase.REOPENING.value) for rt in runtimes
        )

    def can_drill_down(self):
        if not self.runtimes and self.excluded_count:
            raise ValidationError("索引组暂无可用于聚类下钻的同空间非平台级子集")
        return bool(self.runtimes)

    def summary(self):
        unsupported = self.bkdata_ids | set(
            ClusteringConfig.objects.filter(
                index_set_id__in=self.children,
                signature_enable=True,
                access_finished=True,
            )
            .exclude(clustered_rt="")
            .exclude(clustered_rt__isnull=True)
            .values_list("index_set_id", flat=True)
        )
        unsupported.difference_update(self.runtimes)
        return {
            "total_count": len(self.children) + self.excluded_count,
            "excluded_count": self.excluded_count,
            "clustered_count": len(self.runtimes),
            "unsupported_bkdata_count": len(unsupported),
            "children": [
                {
                    "index_set_id": key,
                    "index_set_name": name,
                    "status": "clustered"
                    if key in self.runtimes
                    else "unsupported_bkdata"
                    if key in unsupported
                    else "unconnected",
                }
                for key, name in self.children.items()
            ],
        }

    def config_payload(self):
        config = group_config(self.group)
        return {
            "index_set_id": self.group_id,
            "index_set_name": self.group.index_set_name,
            "is_group": True,
            "clustering_fields": "",
            "access_finished": bool(self.runtimes),
            "signature_enable": bool(self.runtimes),
            "placeholder_analysis_supported": False,
            "group_fields": config.group_fields or [],
            "group_summary": self.summary(),
            "new_cls_strategy_enable": config.new_cls_strategy_enable,
            "normal_strategy_enable": config.normal_strategy_enable,
        }

    def table_id(self, child_id, kind):
        return f"bklog_index_set_{self.group_id}_c_{child_id}_{kind}.__default__"

    @cached_property
    def aliases(self):
        if not self.group.query_alias_settings:
            return {}
        return IndexSetHandler.get_rt_alias_settings(
            self.group_id,
            self.group.query_alias_settings,
            required_table_ids={rt.table_id for rt in self.runtimes.values()},
        )[0]

    @cached_property
    def nanos_tables(self):
        return set(
            CollectorConfig.objects.filter(
                table_id__in=[rt.table_id for rt in self.runtimes.values()], is_nanos=True
            ).values_list("table_id", flat=True)
        )

    def table_info(self, rt, kind):
        origin = build_store_targets(rt, rt.active_config.get("result_mode"))[kind]["table_id"]
        info = {
            "table_id": self.table_id(rt.index_set_id, kind),
            "origin_table_id": origin,
            "source_type": Scenario.LOG,
            "storage_type": STORAGE_CLUSTER_TYPE,
            "follow_origin_storage": True,
            "is_enable": True,
            "index_set": origin.replace(".", "_"),
            "options": [{"name": "need_add_time", "value_type": "bool", "value": "true"}],
        }
        if kind == "clustered":
            aliases = [{"field_name": QUIX_SIGNATURE_FIELD, "query_alias": SIGNATURE_FIELD}]
            aliases.extend(a for a in self.aliases.get(rt.table_id, []) if a["query_alias"] != SIGNATURE_FIELD)
            if rt.table_id in self.nanos_tables:
                aliases.append({"field_name": "dtEventTimeStampNanos", "query_alias": "dtEventTimeStamp"})
            info["query_alias_settings"] = aliases
        return info


def sync_group_clustering_routes(group_id):
    from apps.log_clustering.handlers.quix.cleanup import ClusteringAlertCleaner

    # 软删后仍需用原空间清理路由，重试也按当前成员重算。
    group = LogIndexSet.origin_objects.get(index_set_id=group_id, is_group=True)
    space_type, space_id = parse_space_uid(group.space_uid)
    space = {"space_type": space_type, "space_id": space_id}
    context = GroupClusteringContext(group)
    label = BaseIndexSetHandler.get_data_label(group_id)
    if not group.is_deleted:
        if context.runtimes:
            for kind in ("clustered", "pattern"):
                TransferApi.bulk_create_or_update_log_router(
                    {
                        **space,
                        "data_label": f"{label}_{kind}",
                        "table_info": [context.table_info(rt, kind) for rt in context.runtimes.values()],
                    },
                    bk_tenant_id=context.tenant_id,
                )
            return
        # 过渡期保留策略；若成员超出纳管范围，先撤下可能仍包含该成员的旧路由。
        if context.transitioning and not context.excluded_count:
            return

    if group.is_deleted or not context.transitioning:
        ClusteringAlertCleaner(group_id, is_group=True).run()
    labels = [f"{label}_clustered", f"{label}_pattern"]
    if group.is_deleted:
        ClusteringConfig.objects.filter(index_set_id=group_id, is_group=True).delete()
        labels.extend([label, f"{label}_analysis"])
    for data_label in labels:
        TransferApi.clean_log_router({**space, "data_label": data_label}, bk_tenant_id=context.tenant_id)


def schedule_group_clustering_route_sync(group_ids):
    from apps.log_clustering.tasks.group import sync_group_routes

    for group_id in set(group_ids):
        transaction.on_commit(lambda pk=group_id: sync_group_routes.delay(pk), robust=True)


def schedule_parent_group_clustering_sync(index_set_id, sync_normal_route=False):
    parent_ids = LogIndexSet(index_set_id=index_set_id).get_parent_index_set_ids()
    if sync_normal_route:
        BaseIndexSetHandler.schedule_sync_router_by_ids(parent_ids)
    else:
        schedule_group_clustering_route_sync(parent_ids)

"""监控 Worker 和独立基础库共用的 PaaS 网关空间同步逻辑。"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any

from django.db import transaction
from django.db.models import F, QuerySet

logger = logging.getLogger("metadata")


def sync_paas_space_resources(
    *,
    resources: QuerySet[Any],
    data_sources: QuerySet[Any],
    space_type: str,
    tenants: dict[str, str | None],
    dimensions: dict[str, list[dict[str, Any]]],
    cluster_data_ids: dict[str, int],
    common_data_ids: list[int],
) -> None:
    """按应用原子更新命名空间和集群授权，失败的应用下轮重试。

    Args:
        resources: 当前服务写库的空间资源查询集。
        data_sources: 同一写库的空间数据源查询集。
        space_type: 蓝鲸应用空间类型。
        tenants: 空间 ID 到租户 ID 的映射。
        dimensions: 仅含查询成功的应用，空列表表示已解绑。
        cluster_data_ids: 集群 ID 到内置指标 DataID 的映射。
        common_data_ids: 不随集群解绑撤销的 PaaS 公共 DataID。
    """
    resources = resources.filter(space_type_id=space_type, resource_type=space_type)
    data_sources = data_sources.filter(space_type_id=space_type)
    previous = dict(
        resources.filter(space_id__in=dimensions.keys(), resource_id=F("space_id")).values_list(
            "space_id", "dimension_values"
        )
    )
    existing: dict[str, set[int]] = defaultdict(set)
    authorized: dict[str, set[int]] = defaultdict(set)
    rows = data_sources.filter(space_id__in=dimensions.keys()).values_list(
        "space_id", "bk_data_id", "from_authorization"
    )
    for space_id, data_id, granted in rows:
        existing[space_id].add(data_id)
        if granted:
            authorized[space_id].add(data_id)

    # 尚未分配内置指标的集群可能返回 0。只管理能识别的集群授权，不删除空间自有数据源。
    cluster_data_ids = {cluster: data_id for cluster, data_id in cluster_data_ids.items() if data_id}
    managed = set(cluster_data_ids.values())
    common = set(common_data_ids)
    for space_id, values in dimensions.items():
        clusters = {value["cluster_id"] for value in values}
        desired = common | {cluster_data_ids[cluster] for cluster in clusters if cluster in cluster_data_ids}
        removed = (authorized[space_id] & managed) - desired
        added = desired - existing[space_id]
        if not removed and not added and previous.get(space_id) == values:
            continue

        try:
            with transaction.atomic(using=resources.db):
                if previous.get(space_id) != values:
                    resources.update_or_create(
                        space_type_id=space_type,
                        space_id=space_id,
                        resource_type=space_type,
                        resource_id=space_id,
                        defaults={"dimension_values": values, "bk_tenant_id": tenants[space_id]},
                    )
                if removed:
                    data_sources.filter(space_id=space_id, from_authorization=True, bk_data_id__in=removed).delete()
                if added:
                    data_sources.bulk_create(
                        [
                            data_sources.model(
                                space_type_id=space_type,
                                space_id=space_id,
                                bk_tenant_id=tenants[space_id],
                                bk_data_id=data_id,
                                from_authorization=True,
                            )
                            for data_id in added
                        ]
                    )
        except Exception:
            logger.exception("sync PaaS space failed, space_id: %s, removed: %s, added: %s", space_id, removed, added)

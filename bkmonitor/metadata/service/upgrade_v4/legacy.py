"""明确废弃的最早期内置组件；不按来源名称匹配新版 plugin。"""

from metadata import models
from metadata.service.upgrade_v4.common import require_single_tenant, run_batch

LEGACY_COMPONENT_ETLS = {
    "bk_component_mysql": "MySQL",
    "bk_component_redis": "Redis",
    "bk_component_apache": "Apache",
    "bk_component_nginx": "Nginx",
    "bk_component_tomcat": "Tomcat",
}


def disable_legacy_component(data_id, *, bk_tenant_id="system"):
    require_single_tenant()
    source = models.DataSource.objects.get(bk_tenant_id=bk_tenant_id, bk_data_id=data_id)
    if source.etl_config not in LEGACY_COMPONENT_ETLS:
        raise ValueError("来源不属于已确认废弃的五类内置组件，不能通过此入口停用")
    was_enabled = source.is_enable
    if was_enabled:
        source.is_enable = False
        source.save(update_fields=["is_enable"])
    # 先保存停用标志；即使上次清理失败，重跑也必须继续删除旧 Transfer 配置。
    source.delete_consul_config()
    return {
        "data_id": data_id,
        "action": "disabled_legacy_component",
        "was_enabled": was_enabled,
        "etl_config": source.etl_config,
        "skipped": "废弃内置组件已停用，不创建 V4 链路；保留结果表和存储",
        "table_ids": [],
        "spaces": [],
    }


def disable_legacy_components(data_ids=None, *, bk_tenant_id="system", **route_options):
    if data_ids is None:
        data_ids = list(
            models.DataSource.objects.filter(bk_tenant_id=bk_tenant_id, etl_config__in=LEGACY_COMPONENT_ETLS)
            .order_by("bk_data_id")
            .values_list("bk_data_id", flat=True)
        )
    route_options.setdefault("route_refresh", "none")
    return run_batch(
        list(dict.fromkeys(data_ids)),
        lambda data_id: disable_legacy_component(data_id, bk_tenant_id=bk_tenant_id),
        bk_tenant_id=bk_tenant_id,
        **route_options,
    )

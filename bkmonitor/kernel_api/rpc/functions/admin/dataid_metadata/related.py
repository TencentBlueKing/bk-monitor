"""有独立产品权限的上游资源。分页与计数仅作用于已授权候选。"""

from functools import reduce
from itertools import islice
from operator import or_

from django.db.models import Q

from apm import models as apm_models
from bkmonitor.iam import ActionEnum
from bkmonitor.models.fta.plugin import EventPluginInstance
from kernel_api.rpc.functions.admin import apm, bcs_cluster, config_delivery
from metadata import models
from monitor_web.models.collecting import CollectConfigMeta
from monitor_web.models.plugin import CollectorPluginMeta
from rum import models as rum_models

from . import page, section


def application_page(permission, biz, ds, table_ids, params, *, rum):
    kinds = (
        {"rum": rum_models.RumDataSource, "metric": rum_models.MetricDataSource}
        if rum
        else {kind: apm._datasource_model(kind) for kind in apm.DATASOURCE_TYPES}
    )
    match = Q(bk_data_id=ds.bk_data_id) | Q(result_table_id__in=table_ids)
    sources = {kind: model.objects.filter(match, bk_biz_id=biz) for kind, model in kinds.items()}
    app_model = rum_models.RumApplication if rum else apm_models.ApmApplication
    rows = app_model.objects.filter(bk_tenant_id=permission.bk_tenant_id, bk_biz_id=biz).filter(
        reduce(or_, (Q(app_name__in=rows.values("app_name")) for rows in sources.values()))
    )
    visible = permission.filter_visible_resource_ids(
        ActionEnum.VIEW_RUM_APPLICATION if rum else ActionEnum.VIEW_APM_APPLICATION,
        "rum_application" if rum else "apm_application",
        rows.values_list("id", flat=True),
        bk_biz_id=biz,
    )
    if not visible.all_granted:
        rows = rows.filter(pk__in=visible.visible_ids)
    result = page(rows.order_by("pk").values("id", "app_name", "app_alias"), params)
    names = {r["app_name"] for r in result["items"]}
    hits = {name: [] for name in names}
    for kind, source in sources.items():
        for name, source_id, table in source.filter(app_name__in=names).values_list(
            "app_name", "bk_data_id", "result_table_id"
        ):
            hits[name].append(
                {
                    "kind": kind,
                    "field": "bk_data_id" if source_id == ds.bk_data_id else "result_table_id",
                    "value": ds.bk_data_id if source_id == ds.bk_data_id else table,
                }
            )
    for row in result["items"]:
        row["matches"] = hits[row["app_name"]]
    return result


def related_resources(space, permission, ds, tables, p):
    biz, tenant, data_id = space.get_bk_biz_id(), permission.bk_tenant_id, ds.bk_data_id

    def clusters():
        fields = bcs_cluster.DATA_ID_FIELD_NAMES
        rows = models.BCSClusterInfo.objects.filter(bk_tenant_id=tenant, bk_biz_id=biz).filter(
            reduce(or_, (Q(**{f: data_id}) for f in fields))
        )
        result = page(rows.order_by("pk").values("cluster_id", "status", *fields), p)
        for row in result["items"]:
            row["matched_fields"] = [f for f in fields if row.pop(f) == data_id]
        return result

    def permitted(action, load):
        return section(lambda: load() if permission.is_allowed_by_biz(biz, action) else None)

    products = {
        "apm": section(lambda: application_page(permission, biz, ds, tables, p, rum=False)),
        "rum": section(lambda: application_page(permission, biz, ds, tables, p, rum=True)),
        "bcs": section(clusters),
        "alarm_sources": section(
            lambda: page(
                EventPluginInstance.objects.filter(bk_biz_id=biz, data_id=data_id)
                .order_by("pk")
                .values("id", "name", "plugin_id", "version", "is_enabled"),
                p,
            )
        ),
    }
    for key, model, action in (
        ("custom_metric", models.TimeSeriesGroup, ActionEnum.VIEW_CUSTOM_METRIC),
        ("custom_event", models.EventGroup, ActionEnum.VIEW_CUSTOM_EVENT),
        ("custom_log", models.LogGroup, ActionEnum.VIEW_COLLECTION),
    ):
        products[key] = permitted(
            action,
            lambda: page(
                model.objects.filter(Q(bk_data_id=data_id) | Q(table_id__in=tables), bk_tenant_id=tenant, bk_biz_id=biz)
                .order_by("pk")
                .values(model.GROUP_ID_FIELD, model.GROUP_NAME_FIELD, "is_enable", "is_delete", "table_id"),
                p,
            ),
        )

    def report_subscriptions():
        rows = config_delivery.CustomReportSubscription.objects.filter(bk_biz_id=biz, bk_data_id=data_id)
        return page(rows.order_by("pk").values("subscription_id"), p)

    products["report_subscriptions"] = permitted(ActionEnum.VIEW_CUSTOM_METRIC, report_subscriptions)

    def log_subscriptions():
        rows = config_delivery._build_log_subscription_queryset({"bk_biz_id": biz}, tenant)
        matches = (
            {"log_name": r.log_name, "subscription_id": r.subscription_id}
            for r in rows.iterator(chunk_size=100)
            if any(
                str(ctx.get("log_data_id")) == str(data_id)
                for ctx in config_delivery._extract_config_contexts(r.config)
            )
        )
        size, number = p["page_size"], p["detail_page"]
        start = (number - 1) * size
        items = list(islice(matches, start, start + size + 1))
        return {"items": items[:size], "page": number, "page_size": size, "has_more": len(items) > size}

    products["log_subscriptions"] = permitted(ActionEnum.VIEW_COLLECTION, log_subscriptions)
    for key, item in products.items():
        if item == {"status": "ok", "data": None}:
            products[key] = {"status": "forbidden"}
    return products


def collection_configs(space, permission, ds, p):
    biz = space.get_bk_biz_id()
    if not all(
        permission.is_allowed_by_biz(biz, action) for action in (ActionEnum.VIEW_COLLECTION, ActionEnum.VIEW_PLUGIN)
    ):
        return {"status": "forbidden"}
    # 仅反查原生 accessor 定义了 data_name 的插件类型，再用目标采集配置的正向 data_id 确认。
    filters = Q(pk__in=[])
    for kind, _label in CollectorPluginMeta.PLUGIN_TYPE_CHOICES:
        prefix = kind + "_"
        if kind == "process" or not ds.data_name.lower().startswith(prefix.lower()):
            continue
        identifier = ds.data_name[len(prefix) :]
        if kind in ("log", "snmp_trap"):
            for plugin_biz in (biz, 0):
                suffix = "_" + str(plugin_biz)
                if identifier.endswith(suffix):
                    filters |= Q(plugin_type=kind, plugin_id__iexact=identifier[: -len(suffix)], bk_biz_id=plugin_biz)
        else:
            filters |= Q(plugin_type=kind, plugin_id__iexact=identifier)
    plugins = CollectorPluginMeta.objects.filter(filters, bk_tenant_id=ds.bk_tenant_id, bk_biz_id__in=[0, biz])
    if not plugins.exists():
        return {"status": "unsupported"}
    configs = (
        CollectConfigMeta.objects.filter(
            bk_tenant_id=ds.bk_tenant_id, bk_biz_id=biz, plugin_id__in=plugins.values("plugin_id")
        )
        .select_related("deployment_config__plugin_version__config")
        .order_by("pk")
    )
    # 每个插件的正向 accessor 使用同一 release_version，仅按插件确认一次。
    confirmed = {
        cfg.plugin_id
        for cfg in (configs.filter(plugin_id=pid).first() for pid in plugins.values_list("plugin_id", flat=True))
        if cfg and cfg.data_id == ds.bk_data_id
    }
    result = page(configs.filter(plugin_id__in=confirmed), p)
    return {"status": "ok", "data": {**result, "items": [deployed_config_summary(cfg) for cfg in result["items"]]}}


def deployed_config_summary(cfg):
    deployed = cfg.deployment_config
    version = deployed.plugin_version if deployed else None
    args = []
    for definition in (version.config.config_json or []) if version else []:
        name, kind = definition.get("name"), definition.get("type")
        mode = "collector" if definition.get("mode") == "collector" else "plugin"
        params = (deployed.params or {}).get(mode) or {}
        item = {"name": name, "type": kind, "configured": name in params or definition.get("default") is not None}
        if kind not in ("password", "encrypt") and name in ("interval", "period", "timeout", "retries", "port"):
            value = params.get(name, definition.get("default"))
            if isinstance(value, int | float | bool):
                item["value"] = value
        args.append(item)
    return {
        "id": cfg.id,
        "name": cfg.name,
        "plugin_id": cfg.plugin_id,
        "config_version": version.config_version if version else None,
        "info_version": version.info_version if version else None,
        "parameters": args,
    }

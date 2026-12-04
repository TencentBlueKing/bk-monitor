"""已通过业务 IAM 的 DataID 查询；所有下钻目标均由该根派生。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import cached_property
import re

from django.db.models import Q
from rest_framework import serializers

from kernel_api.rpc.functions.admin import datasource, datalink, kafka_sample
from kernel_api.rpc.functions.admin.dataid_metadata.redaction import redact
from metadata import models
from metadata.models.vm.short_link import VMShortLinkRecord

INCLUDES = (
    "fields",
    "options",
    "storage_details",
    "storage_history",
    "components",
    "gse_routes",
    "related_resources",
    "collection_configs",
    "cluster_health",
    "runtime_metrics",
    "kafka_sample",
    "kafka_freshness",
)


class Query(serializers.Serializer):
    bk_data_id = serializers.IntegerField(min_value=1)
    include = serializers.ListField(child=serializers.ChoiceField(choices=INCLUDES), default=list)
    page = serializers.IntegerField(min_value=1, default=1)
    page_size = serializers.IntegerField(min_value=1, max_value=100, default=20)
    detail_page = serializers.IntegerField(min_value=1, default=1)
    sections_only = serializers.BooleanField(default=False)
    sample_size = serializers.IntegerField(min_value=1, max_value=5, default=1)


def page(rows, params, key="detail_page"):
    number, size = params[key], params["page_size"]
    start = (number - 1) * size
    batch = list(rows[start : start + size + 1])
    return {"items": batch[:size], "page": number, "page_size": size, "has_more": len(batch) > size}


def section(load):
    try:
        return {"status": "ok", "data": load()}
    except Exception:
        # 上游异常可能含 URL、凭据或采样内容，对外只返回模块状态。
        return {"status": "unavailable"}


# kind, model, RT 外键, 集群外键, 存储标识和可展开的配置
STORAGES = (
    (
        "es",
        models.ESStorage,
        "table_id",
        "storage_cluster_id",
        ("origin_table_id",),
        ("retention", "slice_size", "date_format"),
    ),
    (
        "doris",
        models.DorisStorage,
        "table_id",
        "storage_cluster_id",
        ("bkbase_table_id", "origin_table_id"),
        ("expire_days", "table_type", "physical_tables"),
    ),
    ("vm", models.AccessVMRecord, "result_table_id", "vm_cluster_id", ("vm_result_table_id",), ("data_type",)),
    ("kafka", models.KafkaStorage, "table_id", "storage_cluster_id", ("topic",), ("partition", "retention")),
    ("surrealdb", models.SurrealDBStorage, "table_id", "storage_cluster_id", (), ("table_type",)),
    (
        "bkbase",
        models.BkBaseResultTable,
        "monitor_table_id",
        None,
        ("bkbase_table_id", "data_link_name"),
        ("storage_type", "status"),
    ),
)


def storage_pages(tenant, table_ids, params, *, details=False):
    result = {}
    for kind, model, table_key, cluster_key, refs, extra in STORAGES:
        columns = [table_key, *refs]
        if cluster_key:
            columns.append(cluster_key)
        if details:
            columns.extend(extra)
        rows = model.objects.filter(bk_tenant_id=tenant, **{table_key + "__in": table_ids})
        batch = page(rows.order_by(table_key, "pk").values(*columns), params)
        for row in batch["items"]:
            row["table_id"] = row.pop(table_key)
            if cluster_key:
                row["cluster_id"] = row.pop(cluster_key)
        result[kind] = batch
    return result


def options(tenant, data_id, table_ids, params):
    # 只公开已知标量配置，不把任意 options JSON、接入参数或密文带入结果。
    names = (
        "is_virtual_table",
        "segmented_query_enable",
        "enable_field_black_list",
        "enable_plugin_v4_data_link",
        "enable_log_v4_data_link",
        "es_type",
        "es_format",
        "es_doc_values",
        "es_index",
        "influxdb_disabled",
        "is_split_measurement",
        "allow_dimensions_missing",
        "inject_local_time",
        "timestamp_precision",
        "time_field",
        "time_unit",
        "record_per_msg",
        "align_time_unit",
        "enable_default_value",
    )

    def collect(model, **filters):
        rows = model.objects.filter(bk_tenant_id=tenant, name__in=names, **filters).order_by("pk")
        result = page(rows, params)
        items = []
        for opt in result["items"]:
            value = opt.get_value()
            if isinstance(value, bool | int | float | str):
                items.append(
                    {
                        "name": opt.name,
                        "value": value,
                        **({"table_id": opt.table_id} if hasattr(opt, "table_id") else {}),
                        **({"field_name": opt.field_name} if hasattr(opt, "field_name") else {}),
                    }
                )
        return {**result, "items": items}

    return {
        "datasource": collect(models.DataSourceOption, bk_data_id=data_id),
        "result_tables": collect(models.ResultTableOption, table_id__in=table_ids),
        "fields": collect(models.ResultTableFieldOption, table_id__in=table_ids),
    }


def components(tenant, links, params):
    result = {}
    for kind in (*datalink.DATALINK_DETAIL_KIND_ORDER, "SurrealDBBinding"):
        if kind not in datalink.COMPONENT_CLASS_MAP:
            continue
        fields = [k for k in datalink.KIND_EXTRA_FIELDS.get(kind, []) if k not in ("options", "physical_tables")]
        rows = datalink.COMPONENT_CLASS_MAP[kind].objects.filter(bk_tenant_id=tenant, data_link_name__in=links)
        if kind in ("DataId", "Databus"):
            rows = rows.filter(bk_data_id=params["bk_data_id"])
        result[kind] = page(
            rows.order_by("namespace", "name", "pk").values("name", "namespace", "status", "data_link_name", *fields),
            params,
        )
    return result


def gse_routes(ds):
    return [
        {
            "name": route.get("name"),
            "stream_to_id": datasource._get_route_stream_to_id(route),
            "topic": datasource._get_route_topic_name(route),
        }
        for group in datasource.query_gse_routes(ds.bk_data_id) or []
        for route in group.get("route") or []
    ]


def runtime_targets(ds, params):
    if ds.created_from == "bkdata":
        rows = datalink.COMPONENT_CLASS_MAP["Databus"].objects.filter(
            bk_tenant_id=ds.bk_tenant_id, bk_data_id=ds.bk_data_id
        )
        return page(rows.order_by("namespace", "name", "pk").values("namespace", "name"), params)
    return {"items": [], "has_more": False, "page": params["detail_page"], "page_size": params["page_size"]}


def probe_cluster(cluster):
    check = section(lambda: cluster.health_check(timeout=3))
    data = check.get("data", {})
    return {
        "cluster_id": cluster.cluster_id,
        "cluster_type": cluster.cluster_type,
        "status": data.get("status", "unavailable"),
        "reason": (data.get("error") or {}).get("code"),
        "checked_at": datetime.now(UTC).isoformat(),
    }


def metadata(args, space, permission):
    serializer = Query(data=args)
    serializer.is_valid(raise_exception=True)
    p = serializer.validated_data
    includes = set(p["include"])
    tenant, data_id = permission.bk_tenant_id, p["bk_data_id"]
    ds = models.DataSource.objects.filter(bk_tenant_id=tenant, bk_data_id=data_id).first()
    if ds is None:
        return None
    authorized = (
        models.SpaceDataSource.objects.filter(
            bk_tenant_id=tenant, bk_data_id=data_id, space_type_id=space.space_type_id, space_id=space.space_id
        )
        .values_list("from_authorization", flat=True)
        .first()
    )
    if authorized is None and not ds.is_platform_data_id:
        return None
    owner = authorized is False
    access = "owner" if owner else "authorized" if authorized else "global"
    query = DataIdQuery(ds, {**p, "space_type": space.space_type_id, "space_id": space.space_id})
    result = {} if p["sections_only"] else query.core(access)

    def business_resources():
        from .related import related_resources

        return related_resources(space, permission, ds, query.table_ids, p)

    def collect():
        from .related import collection_configs

        return collection_configs(space, permission, ds, p)

    loaders = {
        "fields": query.fields,
        "options": lambda: options(tenant, data_id, query.table_ids, p),
        "storage_details": query.storage_details,
        "storage_history": query.history,
        "components": lambda: components(tenant, [r["data_link_name"] for r in query.links["items"]], p),
        "cluster_health": query.health,
        "gse_routes": lambda: gse_routes(ds),
        "related_resources": business_resources,
        "collection_configs": collect,
        "runtime_metrics": lambda: runtime_targets(ds, p),
    }
    sections = {}
    for key in includes.intersection(loaders):
        block = section(loaders[key])
        sections[key] = block["data"] if key == "collection_configs" and block["status"] == "ok" else block
    requested = includes.intersection(("kafka_sample", "kafka_freshness"))
    if requested:
        if owner:
            sample = section(
                lambda: kafka_sample.kafka_sample(
                    {"bk_data_id": data_id, "bk_tenant_id": tenant, "size": p["sample_size"]}
                )["data"]
            )
        else:
            sample = {"status": "forbidden"}
        for key in requested:
            if sample["status"] != "ok":
                sections[key] = sample
            elif key == "kafka_sample":
                sections[key] = {"status": "ok", "data": {"items": sample["data"]["items"][: p["sample_size"]]}}
            else:
                sections[key] = {
                    "status": "ok",
                    "data": {
                        k: sample["data"][k]
                        for k in (
                            "checked_at",
                            "latest_timestamp",
                            "status",
                            "has_data",
                            "age_seconds",
                            "timestamp_field",
                            "freshness_threshold_seconds",
                        )
                    },
                }
    return redact({**result, "sections": sections})


class DataIdQuery:
    """各查询共用当前根的一页关系；显式展开时才加载对应依赖。"""

    def __init__(self, ds, params):
        self.ds, self.params, self.tenant = ds, params, ds.bk_tenant_id

    @cached_property
    def tables(self):
        relations = models.DataSourceResultTable.objects.filter(
            bk_tenant_id=self.tenant, bk_data_id=self.ds.bk_data_id
        ).values("table_id")
        rows = models.ResultTable.objects.filter(bk_tenant_id=self.tenant, table_id__in=relations)
        return page(
            rows.order_by("table_id").values(
                "table_id", "table_name_zh", "data_label", "schema_type", "default_storage", "is_enable", "is_deleted"
            ),
            self.params,
            "page",
        )

    @property
    def table_ids(self):
        return [r["table_id"] for r in self.tables["items"]]

    @cached_property
    def links(self):
        rows = models.DataLink.objects.filter(bk_tenant_id=self.tenant, bk_data_id=self.ds.bk_data_id)
        batch = page(
            rows.order_by("namespace", "data_link_name").values(
                "namespace", "data_link_name", "data_link_strategy", "table_ids"
            ),
            self.params,
            "page",
        )
        linked = {t for row in batch["items"] for t in row["table_ids"] or []}
        ids = set(
            models.DataSourceResultTable.objects.filter(
                bk_tenant_id=self.tenant, bk_data_id=self.ds.bk_data_id, table_id__in=linked
            ).values_list("table_id", flat=True)
        )
        for row in batch["items"]:
            refs = page(sorted(ids.intersection(row["table_ids"] or [])), self.params)
            row["table_ids"] = refs["items"]
            row["table_ids_has_more"] = refs["has_more"]
        return batch

    @cached_property
    def bindings(self):
        return storage_pages(self.tenant, self.table_ids, self.params)

    @cached_property
    def clusters(self):
        ids = {r["cluster_id"] for batch in self.bindings.values() for r in batch["items"] if r.get("cluster_id")}
        ids.add(self.ds.mq_cluster_id)
        rows = models.ClusterInfo.objects.filter(bk_tenant_id=self.tenant, cluster_id__in=ids)
        rows = rows.only("cluster_id", "cluster_type", "cluster_name")
        return {c.cluster_id: c for c in rows}

    def core(self, access):
        ds = self.ds
        for batch in self.bindings.values():
            for row in batch["items"]:
                c = self.clusters.get(row.get("cluster_id"))
                if c:
                    row["cluster_name"] = c.cluster_name
        topics = models.KafkaTopicInfo.objects.filter(bk_data_id=ds.bk_data_id).values("topic", "partition")
        topic = topics.filter(pk=ds.mq_config_id).first() or topics.order_by("pk").first()
        basic = {
            key: getattr(ds, key)
            for key in (
                "bk_data_id",
                "data_name",
                "data_description",
                "created_from",
                "source_system",
                "type_label",
                "source_label",
                "is_enable",
                "is_platform_data_id",
                "datalink_version",
            )
        }
        basic.update(
            access=access,
            has_token=bool(ds.token),
            etl_config=ds.etl_config if re.fullmatch(r"[\w.-]+", ds.etl_config) else "custom",
        )
        mq = self.clusters.get(ds.mq_cluster_id)
        return {
            "datasource": basic,
            "ingest": {
                "mq_cluster_id": ds.mq_cluster_id,
                "mq_cluster_name": mq.cluster_name if mq else None,
                "mq_config_id": ds.mq_config_id,
                "configured_topic": topic,
                "transfer_cluster_id": ds.transfer_cluster_id,
            },
            "result_tables": self.tables,
            "storage_bindings": self.bindings,
            "data_links": self.links,
        }

    def fields(self):
        rows = models.ResultTableField.objects.filter(bk_tenant_id=self.tenant, table_id__in=self.table_ids)
        return page(
            rows.order_by("table_id", "field_name", "pk").values(
                "table_id", "field_name", "field_type", "description", "unit", "tag", "is_disabled"
            ),
            self.params,
        )

    def storage_details(self):
        p = self.params
        short = VMShortLinkRecord.objects.filter(
            bk_tenant_id=self.tenant, table_id__in=self.table_ids, space_type=p["space_type"]
        ).filter(Q(space_id=p["space_id"]) | Q(is_global=True))
        return {
            "bindings": storage_pages(self.tenant, self.table_ids, p, details=True),
            "vm_short_links": page(
                short.order_by("table_id").values("table_id", "vm_result_table_id", "vm_cluster_id", "is_enabled"), p
            ),
            "virtual_tables": {
                kind: page(
                    model.objects.filter(bk_tenant_id=self.tenant, origin_table_id__in=self.table_ids)
                    .order_by("table_id")
                    .values("origin_table_id", "table_id"),
                    p,
                )
                for kind, model in (("es", models.ESStorage), ("doris", models.DorisStorage))
            },
        }

    def health(self):
        match = Q(cluster_id=self.ds.mq_cluster_id)
        for _kind, model, table_key, cluster_key, *_ in STORAGES:
            if cluster_key:
                used = model.objects.filter(bk_tenant_id=self.tenant, **{table_key + "__in": self.table_ids})
                match |= Q(cluster_id__in=used.values(cluster_key))
        batch = page(
            models.ClusterInfo.objects.filter(match, bk_tenant_id=self.tenant).order_by("cluster_id"), self.params
        )
        with ThreadPoolExecutor(max_workers=4) as pool:
            batch["items"] = list(pool.map(probe_cluster, batch["items"]))
        return batch

    def history(self):
        origins = set()
        for model in (models.ESStorage, models.DorisStorage):
            rows = model.objects.filter(bk_tenant_id=self.tenant, table_id__in=self.table_ids)
            origins.update(origin or table for table, origin in rows.values_list("table_id", "origin_table_id"))
        rows = models.StorageClusterRecord.objects.filter(bk_tenant_id=self.tenant, table_id__in=origins)
        result = page(
            rows.order_by("table_id", "-create_time", "pk").values(
                "table_id",
                "cluster_id",
                "bkbase_table_id",
                "physical_tables",
                "is_current",
                "is_deleted",
                "enable_time",
                "disable_time",
            ),
            self.params,
        )
        ids = {r["cluster_id"] for r in result["items"]}
        clusters = {
            pk: (name, kind)
            for pk, name, kind in models.ClusterInfo.objects.filter(
                bk_tenant_id=self.tenant, cluster_id__in=ids
            ).values_list("cluster_id", "cluster_name", "cluster_type")
        }
        for row in result["items"]:
            row["cluster_name"], row["cluster_type"] = clusters.get(row["cluster_id"], (None, None))
        return result

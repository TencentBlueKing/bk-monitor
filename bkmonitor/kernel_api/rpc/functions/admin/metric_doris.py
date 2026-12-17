"""指标 Doris 链路与 Metadata 托管的周期任务。这里只读本地元数据，不连接 FE。"""

from django.db.models import Q

from core.drf_resource.exceptions import CustomException
from kernel_api.rpc import KernelRPCRegistry
from kernel_api.rpc.functions.admin.common import (
    PAGE_LIST_TENANT_SCHEMA,
    REQUIRED_TENANT_SCHEMA,
    _mask_sensitive_fields,
    build_response,
    get_page_list_bk_tenant_id,
    normalize_pagination,
    paginate_queryset,
    require_bk_tenant_id,
    serialize_model,
)
from metadata.models import DorisStorage
from metadata.models.data_link import DorisJobConfig, MetricDorisPipeline
from metadata.service.metric_doris import options_for

JOB_FIELDS = [
    "id",
    "name",
    "cluster_id",
    "database",
    "interval_minutes",
    "template_key",
    "reconcile_status",
    "pending_action",
    "status_reason",
    "create_time",
    "last_modify_time",
]


def _job_summary(job):
    return {
        **serialize_model(job, JOB_FIELDS),
        "bk_tenant_id": job.data_link.bk_tenant_id,
        "data_link_name": job.data_link_id,
        "bk_data_id": job.data_link.bk_data_id,
        "namespace": job.data_link.namespace,
        "remote_id": str(job.remote_id) if job.remote_id is not None else None,
    }


def _job_relations(job):
    # 每条依赖独立保留。仅物理表以及组件已删除时仍能看到原始库表和方向。
    items = []
    for relation in job.table_relations.select_related("result_table", "doris_binding").order_by("id"):
        item = serialize_model(relation, ["direction", "component_kind", "database", "table"])
        component = relation.result_table or relation.doris_binding
        if component and component.bk_tenant_id == job.data_link.bk_tenant_id:
            item["component"] = serialize_model(component, ["id", "name", "namespace", "table_id", "data_link_name"])
        items.append(item)
    return items


def metric_pipeline(link):
    tenant = link.bk_tenant_id
    pipeline = (
        MetricDorisPipeline.objects.select_related("result_table", "source", "output")
        .filter(data_link=link, result_table__bk_tenant_id=tenant)
        .first()
    )
    if not pipeline:
        return None
    rt = pipeline.result_table
    data = {
        **serialize_model(pipeline, ["phase", "status_reason", "layout"]),
        "table_id": rt.table_id,
        "is_enable": rt.is_enable,
        "options": _mask_sensitive_fields(options_for(rt)),
        "storage": DorisStorage.objects.filter(bk_tenant_id=tenant, table_id=rt.table_id)
        .values("storage_cluster_id", "bkbase_table_id", "physical_tables", "expire_days")
        .first(),
    }
    if pipeline.source and pipeline.source.bk_tenant_id == tenant:
        data["source_table_id"] = pipeline.source.table_id
        data["source_data_link_name"] = (
            MetricDorisPipeline.objects.filter(result_table=pipeline.source, data_link__bk_tenant_id=tenant)
            .values_list("data_link_id", flat=True)
            .first()
        )
    if pipeline.output and pipeline.output.bk_tenant_id == tenant:
        data["output"] = serialize_model(pipeline.output, ["name", "namespace", "bkbase_table_id"])
        # 与 ensure_running 一样按期望输出和集群定位，切换期间不能取最近更新的历史 Job。
        if pipeline.source_id:
            job = link.doris_jobs.filter(
                name=pipeline.output.name, cluster_id=pipeline.layout.get("cluster_id")
            ).first()
            if job:
                data["job"] = {**_job_summary(job), "relations": _job_relations(job)}
    return data


@KernelRPCRegistry.register(
    "admin.datalink.doris_job_list",
    summary="查询 Metadata 托管的 DorisJob",
    description="分页查询本地声明及调谐状态，包含尚未创建的任务和历史版本，不查询 Doris 集群。",
    params_schema={
        "bk_tenant_id": PAGE_LIST_TENANT_SCHEMA,
        "search": "任务名称模糊匹配",
        "data_link_name": "所属链路精确匹配",
        "bk_data_id": "所属链路的 DataID",
        "table_id": "源或目标组件的逻辑结果表 ID，精确匹配",
        "cluster_id": "Doris 集群 ID",
        "remote_id": "Doris FE Job ID，数字字符串",
        "reconcile_status": "调谐状态精确匹配",
        "page": "页码，默认 1",
        "page_size": "每页条数，默认 20，最大 100",
    },
    example_params={"bk_tenant_id": "system", "reconcile_status": "pending", "page": 1, "page_size": 20},
)
def list_doris_jobs(params):
    tenant = get_page_list_bk_tenant_id(params)
    page, page_size = normalize_pagination(params)
    jobs = DorisJobConfig.objects.select_related("data_link").defer("insert_sql", "template_inputs")
    if tenant:
        jobs = jobs.filter(data_link__bk_tenant_id=tenant)
    for param, field in (
        ("search", "name__icontains"),
        ("data_link_name", "data_link_id"),
        ("bk_data_id", "data_link__bk_data_id"),
        ("cluster_id", "cluster_id"),
        ("remote_id", "remote_id"),
        ("reconcile_status", "reconcile_status"),
    ):
        if params.get(param) not in (None, ""):
            jobs = jobs.filter(**{field: params[param]})
    if table_id := params.get("table_id"):
        jobs = jobs.filter(
            Q(table_relations__result_table__table_id=table_id) | Q(table_relations__doris_binding__table_id=table_id)
        ).distinct()
    rows, total = paginate_queryset(jobs.order_by("-id"), page=page, page_size=page_size)
    return build_response(
        operation="datalink.doris_job_list",
        func_name="admin.datalink.doris_job_list",
        bk_tenant_id=tenant,
        data={"items": [_job_summary(job) for job in rows], "total": total, "page": page, "page_size": page_size},
    )


@KernelRPCRegistry.register(
    "admin.datalink.doris_job_detail",
    summary="查询 Metadata 托管的 DorisJob 详情",
    description="按租户和本地配置 ID 查询模板、INSERT SQL、上下游依赖和调谐结果。",
    params_schema={"bk_tenant_id": REQUIRED_TENANT_SCHEMA, "id": "必填，DorisJobConfig 本地 ID"},
    example_params={"bk_tenant_id": "system", "id": 1},
)
def get_doris_job(params):
    tenant = require_bk_tenant_id(params)
    try:
        job = DorisJobConfig.objects.select_related("data_link").get(
            data_link__bk_tenant_id=tenant, pk=params.get("id")
        )
    except (DorisJobConfig.DoesNotExist, ValueError, TypeError) as error:
        raise CustomException(message="未找到指定的 DorisJob 配置") from error
    return build_response(
        operation="datalink.doris_job_detail",
        func_name="admin.datalink.doris_job_detail",
        bk_tenant_id=tenant,
        data={
            **_job_summary(job),
            "relations": _job_relations(job),
            "insert_sql": job.insert_sql,
            "template_inputs": _mask_sensitive_fields(job.template_inputs),
        },
    )

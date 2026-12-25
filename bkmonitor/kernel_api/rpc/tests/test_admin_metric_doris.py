import pytest

from core.drf_resource.exceptions import CustomException
from kernel_api.rpc import KernelRPCRegistry
from kernel_api.rpc.functions.admin.datalink import get_datalink_detail, list_components
from kernel_api.rpc.functions.admin.metric_doris import get_doris_job, list_doris_jobs
from kernel_api.rpc.functions.admin.result_table import get_result_table_detail
from metadata.config import DATABASE_CONNECTION_NAME
from metadata.models import ClusterInfo, DorisStorage, ResultTable
from metadata.models.data_link import (
    DataLink,
    DorisJobConfig,
    DorisJobTableRelation,
    DorisStorageBindingConfig,
    MetricDorisPipeline,
    ResultTableConfig,
)

pytestmark = pytest.mark.django_db(databases=[DATABASE_CONNECTION_NAME])


@pytest.fixture
def pipeline():
    source = ResultTable.objects.create(table_id="metric.raw", default_storage="doris", is_custom_table=True)
    raw = DataLink.objects.create(data_link_name="raw", data_link_strategy=DataLink.METRIC_DORIS_RAW)
    MetricDorisPipeline.objects.create(result_table=source, data_link=raw, phase="")
    rt = ResultTable.objects.create(table_id="metric.sum", default_storage="doris", is_custom_table=True)
    link = DataLink.objects.create(
        data_link_name="rollup",
        data_link_strategy=DataLink.METRIC_DORIS_AGGREGATE,
        table_ids=[rt.table_id],
        bk_data_id=5,
    )
    output = ResultTableConfig.objects.create(
        data_link_name=link.pk, table_id=rt.table_id, bk_biz_id=2, name="next", bkbase_table_id="2_next"
    )
    DorisStorage.objects.create(table_id=rt.table_id, storage_cluster_id=7, physical_tables={"main": "db.old"})
    return MetricDorisPipeline.objects.create(
        result_table=rt, data_link=link, output=output, source=source, layout={"cluster_id": 8}, phase="wait"
    )


def create_job(link, cluster_id):
    return DorisJobConfig.objects.create(
        data_link=link,
        name="next",
        cluster_id=cluster_id,
        database="db",
        interval_minutes=2,
        remote_id=9007199254740993,
        reconcile_status="verifying",
        pending_action="create",
        insert_sql="INSERT INTO db.next SELECT * FROM db.src",
    )


def test_pipeline_separates_published_table_and_desired_job(pipeline):
    params = {"bk_tenant_id": "system", "data_link_name": pipeline.data_link_id}
    assert "job" not in get_datalink_detail(params)["data"]["metric_pipeline"]
    job = create_job(pipeline.data_link, 8)
    create_job(pipeline.data_link, 7)
    data = get_datalink_detail(params)["data"]["metric_pipeline"]
    assert data["job"]["id"] == job.pk
    assert data["job"]["remote_id"] == "9007199254740993"
    assert "insert_sql" not in data["job"]
    components = list_components({"bk_tenant_id": "system", "kind": "ResultTable", "search": "metric.sum"})["data"]
    assert components["items"][0]["id"] == pipeline.output.pk
    assert data["source_data_link_name"] == "raw"
    assert data["source_table_id"] == "metric.raw"
    assert data["output"]["bkbase_table_id"] == "2_next"
    assert data["storage"]["physical_tables"]["main"] == "db.old"
    assert data["phase"] == "wait"
    raw = get_datalink_detail({**params, "data_link_name": "raw"})["data"]["metric_pipeline"]
    assert raw["phase"] == "" and "job" not in raw and "output" not in raw
    result = get_result_table_detail({"bk_tenant_id": "system", "table_id": "metric.sum"})["data"]
    assert result["metric_data_link_name"] == pipeline.data_link_id


def test_managed_jobs_tenant_pagination_and_independent_relations(pipeline):
    job = create_job(pipeline.data_link, 8)
    create_job(pipeline.data_link, 7)
    create_job(DataLink.objects.create(data_link_name="other", bk_tenant_id="other"), 9)
    source = DorisStorageBindingConfig.objects.create(
        name="src", bk_biz_id=2, data_link_name="raw", table_id="metric.raw"
    )
    DorisJobTableRelation.objects.create(
        job=job, direction="source", component_kind="DorisBinding", doris_binding=source
    )
    DorisJobTableRelation.objects.create(job=job, direction="source", database="db", table="physical")
    DorisJobTableRelation.objects.create(
        job=job, direction="target", component_kind="ResultTable", result_table=pipeline.output
    )
    params = {"bk_tenant_id": "system"}
    page = list_doris_jobs({**params, "page_size": 1, "page": 2})["data"]
    assert page["total"] == 2 and page["items"][0]["id"] == job.pk
    assert "insert_sql" not in page["items"][0] and "relations" not in page["items"][0]
    for table_id in ("metric.raw", "metric.sum"):
        filtered = list_doris_jobs({**params, "table_id": table_id, "bk_data_id": 5, "cluster_id": 8})["data"]
        assert filtered["items"] == page["items"]
    detail = get_doris_job({**params, "id": job.pk})["data"]
    assert detail["insert_sql"] == job.insert_sql
    first, second, target = detail["relations"]
    assert first["component"]["data_link_name"] == "raw"
    assert "component" not in second and second["table"] == "physical"
    assert target["component"]["table_id"] == "metric.sum"
    source.delete()
    assert "component" not in get_doris_job({**params, "id": job.pk})["data"]["relations"][0]
    for tenant in ("", "other"):
        with pytest.raises(CustomException):
            get_doris_job({"bk_tenant_id": tenant, "id": job.pk})


def call(action, **params):
    return KernelRPCRegistry.execute(f"admin.datalink.doris_job_{action}", {"bk_tenant_id": "system", **params})


def test_preview_save_create_and_cancel(pipeline, mocker):
    connect = mocker.patch("metadata.service.doris_job.connect")
    ClusterInfo.objects.create(
        cluster_id=8,
        cluster_name="test_doris",
        cluster_type="doris",
        domain_name="localhost",
        port=9030,
        is_default_cluster=False,
    )
    config = {
        "name": "draft",
        "cluster_id": 8,
        "database": "db",
        "interval_minutes": 1,
        "template_key": "window_projection",
        "params": {"columns": ["value"], "time_column": "ts", "lookback_minutes": 5},
        "sources": {"src": {"database": "db", "table": "raw"}},
        "targets": {"dst": {"database": "db", "table": "agg", "source": "src"}},
    }
    preview = call("preview", config=config)["data"]["jobs"][0]
    assert not DorisJobConfig.objects.exists()
    params = {"data_link_name": pipeline.data_link_id, "config": config}
    response = call("save", **params)
    (job_id,) = response["data"]["ids"]
    assert response["meta"]["safety_level"] == "write"
    assert preview["insert_sql"] == DorisJobConfig.objects.get(pk=job_id).insert_sql
    assert call("save", id=job_id, **params)["data"]["ids"] == [job_id]
    assert call("create", id=job_id)["data"]["pending_action"] == "create"
    with pytest.raises(CustomException, match="请等待"):
        call("detach", id=job_id)
    assert call("cancel", id=job_id)["data"]["reconcile_status"] == "draft"
    assert call("detach", id=job_id)["meta"]["safety_level"] == "destructive"
    assert not DorisJobConfig.objects.exists()
    connect.assert_not_called()


@pytest.mark.parametrize("action", ["pause", "resume", "drop"])
def test_action_is_bound_to_operation_and_tenant(pipeline, action):
    job = create_job(pipeline.data_link, 8)
    job.reconcile_status = "ready"
    job.pending_action = ""
    job.save()
    with pytest.raises(CustomException):
        call(action, id=job.pk, bk_tenant_id="other")
    response = call(action, id=job.pk)
    assert response["data"] == {"id": job.pk, "reconcile_status": "pending", "pending_action": action}
    assert response["meta"]["safety_level"] == ("destructive" if action == "drop" else "write")
    DorisJobConfig.objects.filter(pk=job.pk).update(reconcile_status="failed")
    retry = call("retry", id=job.pk)
    assert retry["meta"]["safety_level"] == "destructive"
    assert retry["data"]["pending_action"] == action


def test_register_relations_and_adopt(pipeline, mocker):
    job = create_job(pipeline.data_link, 8)
    job.remote_id = None
    job.reconcile_status = "draft"
    job.save()
    config = {"sources": {"src": {"table": "src"}}, "targets": {}}
    call("relations", id=job.pk, config=config)
    assert job.table_relations.get().table == "src"
    remote_id = 9007199254740993
    mocker.patch("metadata.service.doris_job_config.connect")
    mocker.patch(
        "metadata.service.doris_job_config.remote_job",
        return_value={
            "Id": remote_id,
            "RecurringStrategy": "EVERY 3 MINUTE",
            "ExecuteType": "RECURRING",
            "ExecuteSql": "INSERT INTO db.dst SELECT * FROM db.src",
        },
    )
    call("adopt", id=job.pk, remote_id=str(remote_id), config=config)
    job.refresh_from_db()
    assert (job.remote_id, job.interval_minutes, job.reconcile_status) == (remote_id, 3, "ready")

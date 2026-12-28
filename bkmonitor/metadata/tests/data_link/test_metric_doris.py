"""通过公开 RT 入口验证资源身份、独立停启和汇总换代。"""

import json
import os
import time
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from django.db import connections

from metadata import models
from metadata.config import DATABASE_CONNECTION_NAME
from metadata.models.data_link import DataBusConfig, DataIdConfig, DataLink, DorisJobConfig, MetricDorisPipeline
from metadata.models.data_link.constants import DataLinkKind
from metadata.models.data_link.metric_options import MetricAggregateOption, MetricIngestOption
from metadata.models.data_link.relation import _get_single_data_source_table_id
from metadata.models.data_link.utils import find_registered_bkdata_data_id_name, get_data_source_related_info
from metadata.resources.resources import CreateResultTableResource, KafkaTailResource, ModifyResultTableResource
from metadata.service import doris_job, metric_doris_reconcile, vm_storage
from metadata.service.metric_aggregate import successful_cutover
from metadata.service.metric_doris import binding_for, compose_metric_configs
from metadata.service.metric_doris_reconcile import reconcile_pipeline

pytestmark = pytest.mark.django_db(databases=[DATABASE_CONNECTION_NAME])
RAW = "arbitrary_name.__default__"
AGG = "timeseries_agg_testing.__default__"
INGEST = {
    "metrics": ["rpc_client_handled_total", "rpc_client_handled_seconds_bucket"],
    "dimensions": {
        "service_name": "service_name",
        "le": "le",
        "caller_ip": "caller_ip",
        "11": "dimension_11",
        "target": "dimension_target",
    },
    "dimension_filters": {"service_name": "foo"},
    "task_num": 4,
}
AGGREGATE = {"source_table_id": RAW, "without": ["caller_ip"], "output_prefix": "sum_"}


def create(name, cluster=42, tenant="system", data_id=123456):
    return CreateResultTableResource()(
        bk_tenant_id=tenant,
        bk_data_id=data_id,
        bk_biz_id=2,
        operator="tester",
        table_id=name,
        table_name_zh=name,
        schema_type="free",
        is_custom_table=True,
        default_storage="doris",
        default_storage_config={
            "storage_cluster_id": cluster,
            "expire_days": 7,
            "doris_storage_config": {"replication_num": 1, "buckets": 1},
        },
        is_time_field_only=True,
        is_sync_db=False,
    )


def modify(name, **changes):
    return ModifyResultTableResource()(bk_tenant_id="system", table_id=name, operator="tester", **changes)


def pipeline(name):
    return MetricDorisPipeline.objects.get(result_table__table_id=name, result_table__bk_tenant_id="system")


@pytest.fixture
def setup_links(mocker, settings):
    settings.DEFAULT_BKDATA_BIZ_ID = 23456
    settings.ENABLE_MULTI_TENANT_MODE = False
    settings.DATA_LINK_COMPONENT_REUSE_STRATEGIES = set()
    models.Label.objects.get_or_create(label_id="others", defaults={"label_type": "result_table_label"})
    for cid, kind in ((41, "kafka"), (42, "doris"), (43, "doris")):
        models.ClusterInfo.objects.create(
            cluster_id=cid,
            cluster_type=kind,
            cluster_name=f"test{cid}",
            domain_name="localhost",
            port=9030,
            is_default_cluster=False,
            bk_tenant_id="system",
        )
    ds = models.DataSource.objects.create(
        bk_data_id=123456,
        bk_tenant_id="system",
        data_name="test_metrics",
        mq_cluster_id=41,
        mq_config_id=1,
        is_custom_source=False,
        etl_config="bk_standard_v2_time_series",
    )
    models.KafkaTopicInfo.objects.create(bk_data_id=ds.pk, topic="existing_topic", partition=4)
    DataIdConfig.objects.create(
        name="primary_metrics", bk_data_id=ds.pk, bk_biz_id=2, namespace="bkmonitor", bk_tenant_id="system"
    )
    vm = DataLink.objects.create(
        data_link_name="unrelated_vm",
        bk_data_id=ds.pk,
        bk_tenant_id="system",
        namespace="bkmonitor",
        data_link_strategy=DataLink.BK_STANDARD_V2_TIME_SERIES,
        table_ids=["original.__default__"],
    )
    DataBusConfig.objects.create(
        name="original_shipper",
        bk_data_id=ds.pk,
        bk_biz_id=2,
        bk_tenant_id="system",
        namespace="bkmonitor",
        data_link_name=vm.pk,
        consumer_group="existing_vm_group",
    )
    primary = {
        "metadata": {"name": "primary_metrics"},
        "spec": {
            "predefined": {
                "channel": {"kind": "KafkaChannel", "namespace": "bkmonitor", "name": "actual_channel"},
                "topic": "existing_topic",
                "dataId": ds.pk,
            }
        },
    }
    remote = {("bkmonitor", "dataids", "primary_metrics"): primary}

    def apply(*, config, bk_tenant_id):
        for item in config:
            meta = item["metadata"]
            remote[meta["namespace"], DataLinkKind.get_choice_value(item["kind"]), meta["name"]] = {
                **deepcopy(item),
                "status": {"phase": "Ok"},
            }

    def get(*, namespace, kind, name, **kwargs):
        return deepcopy(remote.get((namespace, kind, name)))

    mocker.patch("metadata.models.data_link.data_link.api.bkdata.get_data_link", side_effect=get)
    mocker.patch("metadata.models.data_link.data_link.api.bkdata.apply_data_link", side_effect=apply)
    mocker.patch("metadata.resources.resources.ModifyResultTableResource._push_result_table_routes")
    mocker.patch("metadata.service.metric_doris_reconcile.refresh_routes")
    mocker.patch("metadata.task.datalink.reconcile_metric_doris_rt.delay")
    return ds, remote


@pytest.fixture
def original_table(setup_links):
    ds, _ = setup_links
    models.ResultTable.objects.create(
        table_id="original.__default__",
        table_name_zh="VM",
        bk_tenant_id="system",
        bk_biz_id=2,
        is_custom_table=True,
        schema_type="free",
        default_storage="influxdb",
    )
    models.DataSourceResultTable.objects.create(
        table_id="original.__default__", bk_data_id=ds.pk, bk_tenant_id="system"
    )
    return "original.__default__"


def test_metric_ingest_custom_flush_timeout(setup_links):
    ds, _ = setup_links
    create(RAW)
    modify(
        RAW,
        option={"metric_ingest": INGEST},
        external_storage={"doris": {"doris_storage_config": {"flush_timeout": 5}}},
    )
    raw = pipeline(RAW)
    _, _, binding, _ = compose_metric_configs(raw.data_link, data_source=ds, table_id=RAW)
    assert binding["spec"]["storage_config"]["flush_timeout"] == 5


def test_independent_ingest_and_multiple_aggregates(setup_links, original_table, mocker):
    ds, remote = setup_links
    conn = mocker.patch("metadata.service.doris_job.connect_cluster")
    conn.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = {
        "Create Table": '"dynamic_partition.start" = "-7"'
    }
    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    raw = pipeline(RAW)
    reconcile_pipeline(raw.pk)
    raw.refresh_from_db()
    assert (raw.phase, raw.status_reason) == ("", "")
    ids = (raw.data_link_id, raw.output.name)
    configs = compose_metric_configs(raw.data_link, data_source=ds, table_id=RAW)
    alias, rt, binding, bus = configs
    assert alias["spec"]["eventType"] == "log"
    assert alias["spec"]["predefined"] == {
        "dataId": ds.pk,
        "topic": "existing_topic",
        "channel": {"kind": "KafkaChannel", "namespace": "bkmonitor", "name": "actual_channel"},
    }
    assert rt["metadata"]["name"].startswith("bkm_mdr_123456_")
    assert binding["spec"]["storage_config"]["table_type"] == "duplicate_table"
    assert binding["spec"]["storage_config"]["flush_timeout"] == 10
    assert (bus["spec"]["subTaskNum"], bus["spec"]["autoOffsetReset"]) == (4, "latest")
    assert bus["spec"]["sources"][0]["name"] == alias["metadata"]["name"]
    clean = bus["spec"]["transforms"][0]
    assert clean["filter_rules"]["And"]["lval"]["Or"]["rval"]["BinOp"]["Eq"]["rval"] == {
        "Const": "rpc_client_handled_seconds_bucket"
    }
    assert (
        dict((r["output_id"], r["operator"].get("key_index")) for r in clean["rules"])["dimension_11"]
        == 'dimension."11"'
    )
    assert list(
        models.ResultTableField.objects.filter(table_id=RAW, field_name="metric_value").values_list(
            "field_type", flat=True
        )
    ) == ["double"]
    assert find_registered_bkdata_data_id_name(ds, "bklog") is None
    assert find_registered_bkdata_data_id_name(ds, "bkmonitor") == "primary_metrics"

    for name, without in ((AGG, ["caller_ip"]), ("another.__default__", ["caller_ip", "target"])):
        create(name)
        modify(name, option={"metric_aggregate": {**AGGREGATE, "without": without}})
        agg = pipeline(name)
        assert agg.source_id == raw.pk and agg.output.name.startswith("bkm_mda_")
        _, agg_binding = compose_metric_configs(agg.data_link, data_source=ds, table_id=name)
        assert agg_binding["spec"]["storage_config"]["flush_timeout"] is None
        assert not DataBusConfig.objects.filter(data_link_name=agg.data_link_id).exists()
    create("wrong.__default__", cluster=43)
    with pytest.raises(ValueError, match="同一个 Doris 集群"):
        modify("wrong.__default__", option={"metric_aggregate": AGGREGATE})
    assert models.ResultTableOption.objects.filter(table_id="wrong.__default__", name="metric_aggregate").count() == 0

    group = bus["spec"]["consumerGroup"]
    for params, stopped in (
        ({"is_enable": False}, True),
        ({"is_enable": True}, False),
        ({"option": {}}, True),
        ({"option": {"metric_ingest": INGEST}}, False),
        ({"table_name_zh": "renamed"}, False),
    ):
        modify(RAW, **params)
        reconcile_pipeline(raw.pk)
        observed = remote["bklog", "databuses", rt["metadata"]["name"]]
        assert observed["metadata"]["annotations"]["task_stopped"] == str(stopped).lower()
        assert observed["spec"]["consumerGroup"] == group
        assert (pipeline(RAW).data_link_id, pipeline(RAW).output.name) == ids
    mocker.patch.object(models.DataSource, "get_transfer_storage_conf", return_value=[])
    transfer_tables = {row["result_table"] for row in ds.to_json(is_consul_config=True)["result_table_list"]}
    assert original_table in transfer_tables
    assert transfer_tables.isdisjoint({RAW, AGG, "another.__default__"})
    assert DataBusConfig.objects.get(name="original_shipper").consumer_group == "existing_vm_group"
    assert remote["bkmonitor", "dataids", "primary_metrics"]["spec"].get("eventType") is None


def test_vm_and_bcs_queries_keep_primary_rt(setup_links, original_table):
    ds, _ = setup_links
    cluster = models.BCSClusterInfo.objects.create(cluster_id="sample", bk_biz_id=2, port=1, K8sMetricDataID=ds.pk)
    models.AccessVMRecord.objects.create(
        result_table_id=original_table, vm_result_table_id="sample_vm", bk_base_data_id=1
    )
    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    create(AGG)
    modify(AGG, option={"metric_aggregate": AGGREGATE})
    bus = DataBusConfig.objects.get(name="original_shipper")

    def check_original():
        for query in (vm_storage.query_vm_datalink, vm_storage.query_vm_datalink_all):
            assert [rt["result_table"] for rt in query(ds.pk)["result_table_list"]] == [original_table]
        assert get_data_source_related_info(ds.pk)["result_table_id"] == original_table
        assert vm_storage.query_bcs_cluster_vm_rts(cluster.cluster_id)["k8s_metric_rt"] == "sample_vm"
        assert _get_single_data_source_table_id(bus, ds) == original_table

    check_original()
    modify(RAW, is_enable=False)
    check_original()
    modify(RAW, is_enable=True, option={})
    check_original()
    assert models.DataSourceResultTable.objects.filter(bk_data_id=ds.pk).count() == 3


def test_old_worker_can_register_without_event_type_override(setup_links):
    ds, _ = setup_links
    # 滚动更新期间，旧进程的 INSERT 不包含新列，也不会使用新模型的 Python 默认值。
    with connections[DATABASE_CONNECTION_NAME].cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO metadata_dataidconfig
                (namespace, create_time, last_modify_time, status, data_link_name, bk_biz_id, bk_tenant_id, name, bk_data_id)
            VALUES ('bklog', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'Ok', '', 2, %s, 'old_worker', %s)
            """,
            [ds.bk_tenant_id, ds.pk],
        )
    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    assert find_registered_bkdata_data_id_name(ds, namespace="bklog") == "old_worker"


def test_extra_rt_before_original_registration(setup_links, mocker):
    from metadata.task.config_refresh import refresh_datasource

    ds, _ = setup_links
    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    refresh = mocker.patch.object(models.DataSource, "refresh_outer_config")
    refresh_datasource()
    refresh.assert_not_called()

    # 旁路先登记时仍可创建原采集组，同名 RT 和已有主表的约束保持不变。
    table_id = "later.samples"
    validate = models.TimeSeriesGroup._validate_datasource_result_table_relation
    validate(ds.pk, table_id, ds.bk_tenant_id)
    with pytest.raises(ValueError):
        validate(ds.pk, RAW, ds.bk_tenant_id)
    models.ResultTable.objects.create(table_id=table_id, is_custom_table=True, bk_biz_id=2)
    models.DataSourceResultTable.objects.create(table_id=table_id, bk_data_id=ds.pk)
    with pytest.raises(ValueError):
        validate(ds.pk, "more.samples", ds.bk_tenant_id)
    refresh_datasource()
    refresh.assert_called_once()

    models.DataSource.objects.filter(pk=ds.pk).update(created_from="bkdata")
    models.AccessVMRecord.objects.create(
        result_table_id=table_id, bk_base_data_id=1, bk_base_data_name="primary_metrics"
    )
    tail = mocker.patch("metadata.resources.resources.api.bkdata.tail_kafka_data", return_value=[])
    KafkaTailResource().perform_request(
        dict(bk_tenant_id=ds.bk_tenant_id, bk_data_id=ds.pk, size=1, use_gse_config=False, namespace="bkmonitor")
    )
    tail.assert_called_once_with(bk_tenant_id=ds.bk_tenant_id, namespace="bkmonitor", name="primary_metrics", limit=1)


def test_primary_relations_are_tenant_scoped(setup_links):
    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    other = models.DataSourceResultTable.objects.create(bk_tenant_id="another", bk_data_id=7, table_id=RAW)
    assert list(models.DataSourceResultTable.get_primary_relations(table_id=RAW)) == [other]


def test_builtin_check_leaves_extra_link_in_bklog(setup_links, original_table, settings, mocker):
    from metadata.task import tasks

    settings.ENABLE_V2_VM_DATA_LINK = settings.ENABLE_SPACE_BUILTIN_DATA_LINK = True
    settings.SPACE_BUILTIN_DATA_LINK_MODE = "biz"
    settings.ENABLE_PING_ALARM = False
    ds, _ = setup_links
    ds.data_name = "base_2_bkmonitorbeat_gather_up"
    ds.save(update_fields=["data_name"])
    for task in (
        "create_basereport_datalink_for_bkcc",
        "create_base_event_datalink_for_bkcc",
        "create_system_proc_datalink_for_bkcc",
    ):
        mocker.patch.object(tasks, task)
    rebuild = mocker.patch.object(tasks, "create_gather_up_datalink_for_bkcc")
    models.BkBaseResultTable.objects.create(data_link_name="unrelated_vm", monitor_table_id=original_table)
    extra_id = "z_extra.samples"
    create(extra_id)
    modify(extra_id, option={"metric_ingest": INGEST})
    extra = pipeline(extra_id)
    extra.data_link.apply_data_link(data_source=ds, table_id=extra_id)
    tasks.check_bkcc_space_builtin_datalink([("system", 2)])
    rebuild.assert_not_called()
    extra.data_link.refresh_from_db()
    extra.output.refresh_from_db()
    assert extra.data_link.namespace == extra.output.namespace == "bklog"
    assert DataBusConfig.objects.get(data_link_name=extra.data_link_id).namespace == "bklog"


@pytest.mark.parametrize("kind", ["dorisbindings", "databuses"])
def test_ingest_update_waits_for_remote_status_despite_cached_ok(setup_links, mocker, kind):
    _, remote = setup_links
    mocker.patch("metadata.service.doris_job.connect_cluster")
    mocker.patch.object(metric_doris_reconcile, "sync_retention")
    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    raw = pipeline(RAW)
    reconcile_pipeline(raw.pk)
    create(AGG)
    modify(AGG, option={"metric_aggregate": AGGREGATE})
    MetricDorisPipeline.objects.filter(source_id=raw.pk).update(phase="")

    updated = {**INGEST, "dimensions": {**INGEST["dimensions"], "region": "region"}}
    modify(RAW, option={"metric_ingest": updated})
    raw.refresh_from_db()
    bus = DataBusConfig.objects.get(data_link_name=raw.data_link_id)
    assert raw.output.status == binding_for(raw.output).status == bus.status == "Ok"
    key = (raw.output.namespace, kind, raw.output.name)
    apply = DataLink.apply_data_link

    def apply_pending(link, **kwargs):
        apply(link, **kwargs)
        remote[key]["status"]["phase"] = "Pending"

    mocker.patch.object(DataLink, "apply_data_link", apply_pending)
    publish = mocker.spy(metric_doris_reconcile, "publish_storage")
    routes = mocker.patch.object(metric_doris_reconcile, "refresh_routes")
    reconcile_pipeline(raw.pk)
    raw.refresh_from_db()
    assert (raw.phase, raw.status_reason) == ("wait", "")
    publish.assert_not_called()
    routes.assert_not_called()
    assert pipeline(AGG).phase == ""

    remote[key]["status"]["phase"] = "Ok"
    reconcile_pipeline(raw.pk)
    publish.assert_called_once()
    routes.assert_called_once()
    assert pipeline(RAW).phase == ""
    assert pipeline(AGG).phase == "plan"


def test_retry_and_cluster_selection_keep_the_consumer(setup_links, mocker):
    ds, remote = setup_links
    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    p = pipeline(RAW)
    original = p.output.name
    failure = mocker.patch.object(DataLink, "apply_data_link_with_retry", side_effect=RuntimeError("BKBase offline"))
    reconcile_pipeline(p.pk)
    assert pipeline(RAW).status_reason == "BKBase offline"
    mocker.stop(failure)
    conn = mocker.patch("metadata.service.doris_job.connect_cluster")
    conn.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = {
        "Create Table": '"dynamic_partition.start" = "-7"'
    }
    reconcile_pipeline(p.pk)
    assert pipeline(RAW).output.name == original
    bus = DataBusConfig.objects.get(data_link_name=p.data_link_id)
    modify(RAW, external_storage={"doris": {"storage_cluster_id": 43}})
    assert models.DorisStorage.objects.get(table_id=RAW).storage_cluster_id == 42
    assert pipeline(RAW).output.name != original
    reconcile_pipeline(p.pk)
    assert models.DorisStorage.objects.get(table_id=RAW).storage_cluster_id == 43
    assert DataBusConfig.objects.get(data_link_name=p.data_link_id).consumer_group == bus.consumer_group
    assert remote["bklog", "databuses", bus.name]["spec"]["sinks"][0]["name"] == pipeline(RAW).output.name
    assert find_registered_bkdata_data_id_name(ds, "bkmonitor") == "primary_metrics"


def test_aggregate_schedule_offset(setup_links, mocker):
    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    create(AGG)
    modify(AGG, option={"metric_aggregate": AGGREGATE})
    agg = pipeline(AGG)
    storage = models.DorisStorage.objects.get(table_id=AGG)
    mocker.patch.object(metric_doris_reconcile, "published_source", return_value=binding_for(pipeline(RAW).output))
    mocker.patch.object(metric_doris_reconcile, "component_ready", return_value=True)
    metric_doris_reconcile.ensure_running(agg, storage, binding_for(agg.output))
    job = agg.data_link.doris_jobs.get()
    assert job.template_inputs["params"]["schedule_offset_seconds"] == 20
    assert job.template_inputs["params"]["lookback_minutes"] == 5
    assert "dtEventTimeStamp >= end_ms - 300000" in job.insert_sql
    job.reconcile_status = "ready"
    job.pending_action = ""
    job.remote_id = 7
    job.save()
    modify(AGG, option={"metric_aggregate": {**AGGREGATE, "schedule_offset_seconds": 0}})
    updated = pipeline(AGG)
    assert updated.output_id == agg.output_id
    metric_doris_reconcile.ensure_running(updated, storage, binding_for(updated.output))
    job.refresh_from_db()
    assert job.pending_action == "drop"


def test_candidate_keeps_published_target_until_success(setup_links):
    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    create(AGG)
    modify(AGG, option={"metric_aggregate": AGGREGATE})
    first = pipeline(AGG)
    first_binding = first.output.name
    modify(AGG, option={"metric_aggregate": {**AGGREGATE, "lookback_minutes": 20}})
    assert pipeline(AGG).output.name == first_binding
    modify(AGG, option={"metric_aggregate": {**AGGREGATE, "without": ["target", "caller_ip"]}})
    assert pipeline(AGG).output.name != first_binding
    assert pipeline(AGG).layout["labels"] == ["dimension_11", "dimension_target", "le", "service_name"]
    assert models.DorisStorage.objects.get(table_id=AGG).bkbase_table_id is None
    assert not DorisJobConfig.objects.exists()
    assert not first.data_link._get_absent_components_to_delete([], force_delete=True)
    # 一个后台的通用 sync 不得把尚未就绪的候选发布成当前 RT。
    models.DorisStorage.objects.filter(table_id=AGG).update(bkbase_table_id=first.output.bkbase_table_id)
    first.data_link.sync_metadata(AGG, storage_cluster_id=42)
    mapping = models.BkBaseResultTable.objects.get(data_link_name=first.data_link_id)
    assert mapping.bkbase_rt_name == first_binding


def test_create_dispatches_after_commit_and_isolates_same_table_id(
    setup_links, django_capture_on_commit_callbacks, mocker
):
    ds, remote = setup_links
    from metadata.task.datalink import reconcile_metric_doris_rt

    with django_capture_on_commit_callbacks(using=DATABASE_CONNECTION_NAME, execute=True):
        CreateResultTableResource()(
            bk_tenant_id="system",
            bk_data_id=ds.pk,
            bk_biz_id=2,
            operator="tester",
            table_id=RAW,
            table_name_zh="raw",
            schema_type="free",
            is_custom_table=True,
            is_time_field_only=True,
            default_storage="doris",
            default_storage_config={"storage_cluster_id": 42},
            option={"metric_ingest": INGEST},
        )
        reconcile_metric_doris_rt.delay.assert_not_called()
        assert len(remote) == 1
    reconcile_metric_doris_rt.delay.assert_called_once_with(pipeline(RAW).pk)
    models.ResultTableOption.create_option(RAW, "foreign", "private", "tester", bk_tenant_id="another")
    response = modify(RAW, table_name_zh="new")
    assert "foreign" not in response["option"]
    assert response["option"]["metric_ingest"]["task_num"] == 4


def test_normalization_requires_an_explicit_index():
    raw = MetricIngestOption(metrics=["calls"], dimensions={"callee_method": "callee_method"})
    option = MetricAggregateOption(source_table_id=RAW, callee_method_index="sample.v1")
    assert "callee_method_index" not in option.layout(raw)
    with pytest.raises(ValueError, match="callee_method_index"):
        MetricAggregateOption(source_table_id=RAW, normalize_callee_method=True)


def test_cutover_requires_successful_full_window():
    cursor = MagicMock()
    job = SimpleNamespace(remote_id=4, template_inputs={"params": {"window_minutes": 2, "lookback_minutes": 10}})
    old = SimpleNamespace(remote_id=3, template_inputs={"params": {"window_minutes": 3, "lookback_minutes": 12}})
    cursor.fetchone.return_value = None
    assert successful_cutover(cursor, job, old, 300) is None
    cursor.fetchone.return_value = {"started": 495, "finished": 496}
    # B=360 是 2/3 分钟的共同边界，最后一个旧点为 360，新窗口 (360,480]。
    assert successful_cutover(cursor, job, old, 300) == 361
    job.template_inputs["params"]["window_alignment"] = "start"
    assert successful_cutover(cursor, job, old, 300) == 360
    assert successful_cutover(cursor, job, old, 400) is None
    cursor.fetchone.return_value = {"started": 495, "finished": 1250}
    assert successful_cutover(cursor, job, old, 300) is None


@pytest.mark.skipif(not os.getenv("METRIC_DORIS_TEST_HOST"), reason="需要独立的 Doris 测试集群")
def test_fe_job_and_historical_minutes(setup_links, mocker):
    """真实 FE/BE，仅模拟 BKBase API；明细物理表模拟 Binding 建表后的状态。"""
    from contextlib import closing
    from metadata.models.space.space_table_id_redis import SpaceTableIDRedis
    from metadata.service.metric_aggregate import qualified
    from metadata.service.metric_doris import binding_for, physical_ref

    host = os.environ["METRIC_DORIS_TEST_HOST"]
    models.ClusterInfo.objects.filter(pk=42).update(
        domain_name=host,
        port=int(os.getenv("METRIC_DORIS_TEST_PORT", "9030")),
        username=os.getenv("METRIC_DORIS_TEST_USER", "root"),
    )
    cluster = models.ClusterInfo.objects.get(pk=42)
    cluster.password = os.getenv("METRIC_DORIS_TEST_PASSWORD", "")
    cluster.save()
    tables = []
    with closing(doris_job.connect_cluster("system", 42)) as conn, conn.cursor() as cur:

        def mod_and_track(option, name=AGG):
            modify(name, option={"metric_aggregate": option})
            p = pipeline(name)
            table = qualified(physical_ref(binding_for(p.output)))
            if table not in tables:
                tables.append(table)
            return p

        def converge(name, timeout=210):
            until = time.monotonic() + timeout
            while time.monotonic() < until:
                p = pipeline(name)
                for job in p.data_link.doris_jobs.all():
                    doris_job.reconcile_job(job.pk)
                reconcile_pipeline(p.pk)
                p.refresh_from_db()
                assert not p.status_reason, p.status_reason
                if not p.phase:
                    return p
                time.sleep(2)
            pytest.fail(f"{name} 超时，phase={p.phase}")

        create(RAW)
        ingest = {**INGEST, "dimensions": {**INGEST["dimensions"], "callee_method": "callee_method"}}
        aggregate = {**AGGREGATE, "normalize_callee_method": True, "callee_method_index": "sample.v1"}
        modify(RAW, option={"metric_ingest": ingest})
        p = pipeline(RAW)
        raw_ref = physical_ref(binding_for(p.output))
        raw = qualified(raw_ref)
        tables.append(raw)
        cur.execute(f"CREATE DATABASE IF NOT EXISTS `{raw_ref['database']}`")
        conn.select_db(raw_ref["database"])
        cur.execute(f"""CREATE TABLE {raw} (thedate INT, dtEventTimeStamp BIGINT, metric_name STRING,
            metric_value DOUBLE, target STRING, le STRING, caller_ip STRING, service_name STRING,
            dimension_target STRING, dimension_11 STRING, callee_method STRING) DUPLICATE KEY(thedate,dtEventTimeStamp)
            PARTITION BY RANGE(thedate) () DISTRIBUTED BY HASH(dtEventTimeStamp) BUCKETS 1 PROPERTIES
            ("replication_num"="1","dynamic_partition.enable"="true","dynamic_partition.time_unit"="DAY",
             "dynamic_partition.time_zone"="Asia/Shanghai","dynamic_partition.start"="-7","dynamic_partition.end"="1",
             "dynamic_partition.prefix"="p","dynamic_partition.create_history_partition"="true","dynamic_partition.buckets"="1")""")
        try:
            converge(RAW)
            cur.execute("SELECT (UNIX_TIMESTAMP() DIV 60)*60000 AS t")
            end = int(cur.fetchone()["t"])

            def insert(ts, val, ip, index="sample.v1"):
                day = datetime.fromtimestamp(ts / 1000, ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
                cur.execute(
                    f"INSERT INTO {raw} VALUES (%s,%s,'rpc_client_handled_total',%s,NULL,'+Inf',%s,'foo',NULL,'x',%s)",
                    (day, ts, val, ip, f"/{index}/_doc/{ip}"),
                )

            insert(end - 120000, 11, "ip1", index="sample-v1")
            insert(end - 59999, 3, "ip1")
            insert(end - 1, 4, "ip2")
            create(AGG)
            first = mod_and_track(aggregate)
            other = "independent_rollup.__default__"
            create(other)
            sibling = mod_and_track({**AGGREGATE, "without": ["target", "caller_ip"]}, other)
            reconcile_pipeline(sibling.pk)
            doris_job.reconcile_job(sibling.data_link.doris_jobs.get().pk)
            converge(AGG)
            converge(other)
            old_job = first.data_link.doris_jobs.get()
            old_id = old_job.remote_id
            old_table = qualified(physical_ref(binding_for(first.output)))
            cur.execute(
                f"SELECT metric_value,source_sample_count,callee_method,le,target,dtEventTime FROM {old_table} WHERE dtEventTimeStamp=%s",
                (end - 60000,),
            )
            row = cur.fetchone()
            assert row == {
                "metric_value": 7.0,
                "source_sample_count": 2,
                "callee_method": "/sample.v1/_doc/:id",
                "le": "+Inf",
                "target": "",
                "dtEventTime": datetime.fromtimestamp((end - 60000) / 1000, ZoneInfo("Asia/Shanghai")).strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
            }
            cur.execute(
                f"SELECT metric_value,callee_method FROM {old_table} WHERE dtEventTimeStamp=%s", (end - 120000,)
            )
            assert cur.fetchone() == {"metric_value": 11.0, "callee_method": "/sample-v1/_doc/ip1"}
            insert(end - 1000, 5, "ip3")
            mod_and_track({**aggregate, "lookback_minutes": 15})
            converge(AGG)
            old_job.refresh_from_db()
            assert old_id != old_job.remote_id and old_job.name == first.output.name
            # 等新同名 Job 实际重算，验证迟到样本覆盖旧分组。
            deadline = time.monotonic() + 115
            while time.monotonic() < deadline:
                cur.execute(
                    f"SELECT metric_value,source_sample_count FROM {old_table} WHERE dtEventTimeStamp=%s",
                    (end - 60000,),
                )
                if cur.fetchone() == {"metric_value": 12.0, "source_sample_count": 3}:
                    break
                time.sleep(2)
            else:
                pytest.fail("迟到窗口未补齐")

            second = mod_and_track({**aggregate, "without": []})
            assert second.output_id != first.output_id
            failed_prepare = mocker.patch(
                "metadata.service.metric_doris_reconcile.create_aggregate_table",
                side_effect=RuntimeError("candidate offline"),
            )
            reconcile_pipeline(second.pk)
            assert pipeline(AGG).status_reason == "candidate offline"
            mocker.stop(failed_prepare)
            old_mapping = models.DorisStorage.objects.get(table_id=AGG).bkbase_table_id
            assert old_mapping == first.output.bkbase_table_id
            # 在交接边界两侧都有输入；共同边界当天的分区均已创建。
            start = int(second.output.create_time.timestamp() // 60 * 60000)
            for i in range(5):
                insert(start + i * 60000, 10 + i, "ip1")
                insert(start + i * 60000, 20 + i, "ip2")
            converge(AGG, timeout=250)
            cur.execute('SELECT Status FROM jobs("type"="insert") WHERE Id=%s', (old_job.remote_id,))
            assert cur.fetchone()["Status"] == "PAUSED"
            routes, _ = SpaceTableIDRedis()._compose_log_table_id_detail(bk_tenant_id="system", table_id_list=[AGG])
            history = sorted(routes[AGG]["storage_cluster_records"], key=lambda h: h["enable_time"])
            assert [h["bkbase_table_id"] for h in history] == [old_mapping, second.output.bkbase_table_id]
            boundary = history[1]["enable_time"] * 1000
            cur.execute(
                f"""SELECT dtEventTimeStamp AS t,SUM(metric_value) AS v,SUM(source_sample_count) AS n FROM
                   (SELECT * FROM (SELECT dtEventTimeStamp,metric_value,source_sample_count FROM {old_table}
                       WHERE dtEventTimeStamp < %s) a UNION ALL SELECT dtEventTimeStamp,metric_value,source_sample_count
                       FROM {tables[-1]} WHERE dtEventTimeStamp >= %s) b
                   WHERE dtEventTimeStamp BETWEEN %s AND %s GROUP BY t ORDER BY t""",
                (boundary, boundary, boundary - 60000, boundary),
            )
            assert [(r["t"], r["v"], r["n"]) for r in cur.fetchall()] == [
                (ts, 30 + 2 * ((ts - start) // 60000), 2) for ts in (boundary - 60000, boundary)
            ]
            modify(AGG, is_enable=False)
            converge(AGG)
            cur.execute(
                'SELECT Status FROM jobs("type"="insert") WHERE Id=%s', (sibling.data_link.doris_jobs.get().remote_id,)
            )
            assert cur.fetchone()["Status"] == "RUNNING"
            modify(AGG, is_enable=True)
            converge(AGG)
            assert pipeline(AGG).output_id == second.output_id
        finally:
            for job in DorisJobConfig.objects.filter(
                data_link__metricdorispipeline__result_table__table_id__in=[AGG, "independent_rollup.__default__"]
            ):
                cur.execute('SELECT Id FROM jobs("type"="insert") WHERE Name=%s', (job.name,))
                row = cur.fetchone()
                if row and int(row["Id"]) == job.remote_id:
                    cur.execute("DROP JOB WHERE jobName=%s", (job.name,))
            for table in tables:
                cur.execute(f"DROP TABLE IF EXISTS {table} FORCE")


@pytest.mark.skipif(not os.getenv("METRIC_KAFKA_TEST_BROKERS"), reason="需要独立的 Kafka 测试集群")
def test_real_offsets_across_stop_and_resume(setup_links, mocker):
    from confluent_kafka import Consumer, Producer, TopicPartition
    from confluent_kafka.admin import AdminClient, NewTopic

    _, remote = setup_links
    brokers = os.environ["METRIC_KAFKA_TEST_BROKERS"]
    conn = mocker.patch("metadata.service.doris_job.connect_cluster")
    conn.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = {
        "Create Table": '"dynamic_partition.start" = "-7"'
    }
    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    raw = pipeline(RAW)
    topic = f"test-{raw.output.name}"
    remote["bkmonitor", "dataids", "primary_metrics"]["spec"]["predefined"]["topic"] = topic
    admin = AdminClient({"bootstrap.servers": brokers})
    admin.create_topics([NewTopic(topic, 1, 1)])[topic].result(timeout=20)
    producer = Producer({"bootstrap.servers": brokers})

    def consumer(spec):
        return Consumer(
            {
                "bootstrap.servers": brokers,
                "group.id": spec["consumerGroup"],
                "auto.offset.reset": spec["autoOffsetReset"],
                "enable.auto.commit": False,
            }
        )

    def publish(value):
        producer.produce(topic, value, partition=0)
        assert producer.flush(10) == 0

    try:
        reconcile_pipeline(raw.pk)
        key = ("bklog", "databuses", raw.output.name)
        before = remote[key]["spec"]
        alias = before["sources"][0]["name"]
        assert remote["bklog", "dataids", alias]["spec"]["predefined"]["topic"] == topic
        reader = consumer(before)
        try:
            reader.subscribe([topic])
            deadline = time.monotonic() + 15
            while not reader.assignment() and time.monotonic() < deadline:
                reader.poll(0.2)
            assert reader.assignment()
            reader.poll(0.5)
            publish(b"processed")
            msg = reader.poll(10)
            assert msg is not None and not msg.error() and msg.offset() == 0
            reader.commit(message=msg, asynchronous=False)
        finally:
            reader.close()
        modify(RAW, is_enable=False)
        reconcile_pipeline(raw.pk)
        publish(b"queued while stopped")
        modify(RAW, is_enable=True)
        reconcile_pipeline(raw.pk)
        reader = consumer(remote[key]["spec"])
        try:
            assert reader.committed([TopicPartition(topic, 0)], timeout=10)[0].offset == 1
            reader.subscribe([topic])
            msg = reader.poll(10)
            assert msg is not None and not msg.error()
            assert (msg.offset(), msg.value()) == (1, b"queued while stopped")
        finally:
            reader.close()
    finally:
        admin.delete_topics([topic])[topic].result(timeout=20)


@pytest.fixture
def counter_samples(mocker):
    """在 SQLite 执行生成的窗口 SQL，替换日期和整数除法。"""
    import sqlite3

    from metadata.service import metric_aggregate

    mocker.patch.object(metric_aggregate, "day_number", return_value="1")
    sql = metric_aggregate._counter_samples({"database": "main", "table": "raw"}, ["instance"], 600000, 60000)
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE raw (metric_name, instance, dtEventTimeStamp INTEGER, metric_value, thedate)")
        yield db, sql.replace(" DIV ", " / ")


def test_counter_windows_preserve_series_until_after_increase(counter_samples):
    db, sql = counter_samples
    with db:
        db.executemany(
            "INSERT INTO raw VALUES ('requests', ?, ?, ?, 1)",
            [
                ("a", 120000, 110),
                ("a", 60000, 100),
                ("a", 90000, 105),
                ("a", 90000, 105),
                ("b", 60000, 200),
                ("b", 90000, 208),
                ("b", 120000, 3),
                ("c", 60000, 100),
                ("c", 70000, 98),
                ("c", 80000, 101),
                ("d", 65000, 2),
                ("e", 65000, 1000),
                ("reset", 70000, 100),
                ("reset", 80000, 5),
                ("partial", 70000, 100),
                ("partial", 80000, 95),
            ],
        )
        values = db.execute(
            "WITH bounds AS (SELECT 180000 AS end_ms)"
            + sql
            + " SELECT instance, SUM(metric_value) FROM increments WHERE dtEventTimeStamp > 60000 GROUP BY instance"
        )
        assert dict(values) == {"a": 10, "b": 11, "c": 3, "d": 2, "e": 0, "reset": 5, "partial": 0}


def test_counter_skips_empty_windows_but_keeps_real_zero(counter_samples):
    db, sql = counter_samples
    db.executemany(
        "INSERT INTO raw VALUES ('requests', 'sparse', ?, ?, 1)",
        [(50000, 100), (130000, 110), (190000, 110)],
    )
    rows = db.execute(
        "WITH bounds AS (SELECT 240000 AS end_ms)"
        + sql
        + " SELECT (dtEventTimeStamp / 60000) * 60000 AS window_start, SUM(metric_value), COUNT(*)"
        " FROM increments WHERE dtEventTimeStamp >= 60000 GROUP BY window_start ORDER BY window_start"
    ).fetchall()
    assert rows == [(120000, 10, 1), (180000, 0, 1)]


def test_counter_route_lifecycle(original_table, mocker):
    from metadata.resources.resources import QueryMetricRollupResource
    from metadata.service import metric_rollup
    from metadata.service.doris_job_config import render_configs

    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    create(AGG)
    counter = {**AGGREGATE, "time_function": "increase"}
    modify(AGG, option={"metric_aggregate": counter})
    output = pipeline(AGG).output_id
    assert not QueryMetricRollupResource()(bk_tenant_id="system", table_id=original_table)["success"]
    counter["query_table_id"] = original_table
    modify(AGG, option={"metric_aggregate": counter})
    agg = pipeline(AGG)
    assert agg.output_id == output
    assert "caller_ip" in agg.layout["series_labels"] and "caller_ip" not in agg.layout["labels"]
    config = {
        "template_key": "sum_without",
        "params": {**agg.layout, "lookback_minutes": 10},
        "sources": {"raw": {"database": "db", "table": "input"}},
        "targets": {"aggregate": {"database": "db", "table": "output"}},
    }
    sql = render_configs(config)[0]["insert_sql"]
    assert "LAG(metric_value" in sql and "FROM increments" in sql
    assert "caller_ip" not in sql.split("WITH bounds")[0]
    name = models.ResultTableOption.OPTION_METRIC_ROLLUP_QUERY
    other = {"target_table_id": "other.minute", "metrics": ["other"]}
    option = models.ResultTableOption.create_option(original_table, name, [other], "test", "system")
    push = mocker.patch.object(metric_rollup.SpaceTableIDRedis, "push_table_id_detail")
    mocker.patch.object(metric_doris_reconcile, "pause_jobs", return_value=True)
    connect = mocker.patch.object(doris_job, "connect")
    for stage in (pipeline(RAW), agg):
        models.BkBaseResultTable.objects.update_or_create(
            data_link_name=stage.data_link_id,
            defaults={
                "bk_tenant_id": "system",
                "status": "Ok",
                "bkbase_table_id": stage.output.bkbase_table_id,
                "monitor_table_id": stage.result_table.table_id,
            },
        )
    MetricDorisPipeline.objects.filter(pk=agg.source_id).update(phase="")
    MetricDorisPipeline.objects.filter(pk=agg.pk).update(phase="retire")
    push.side_effect = RuntimeError("publish failed")
    reconcile_pipeline(agg.pk)
    assert pipeline(AGG).phase == "publish"
    push.side_effect = None
    push.reset_mock()
    reconcile_pipeline(agg.pk)
    push.assert_called_once_with(bk_tenant_id="system", table_id_list=[original_table], is_publish=True)
    option.refresh_from_db()
    previous, rule = option.get_value()
    assert previous == other and rule["retention_days"] == 7
    assert {"available_from", "available_until", "data_delay"}.isdisjoint(rule)
    assert rule["rewrite"]["metrics"][INGEST["metrics"][0]]["time_function"] == "increase"
    assert rule["rewrite"]["dimensions"]["mapping"]["target"] == "dimension_target"
    assert rule["exclude_dimensions"] == ["caller_ip"]
    status = QueryMetricRollupResource()(bk_tenant_id="system", table_id=AGG)
    assert status["success"] and pipeline(AGG).phase == ""

    # 已收敛的汇总不会继续派发、访问 FE 或刷新原表。
    dispatch = mocker.patch("metadata.task.datalink.reconcile_metric_doris_rt.delay")
    metric_doris_reconcile.reconcile_pending_pipelines()
    dispatch.assert_not_called()
    reconcile_pipeline(agg.pk)
    connect.assert_not_called()
    push.assert_called_once()

    modify(AGG, is_enable=False)
    push.side_effect = RuntimeError("publish failed")
    reconcile_pipeline(agg.pk)
    assert pipeline(AGG).phase == "revoke_stop"
    option.refresh_from_db()
    assert option.get_value() == [other]
    push.side_effect = None
    reconcile_pipeline(agg.pk)
    assert pipeline(AGG).phase == ""


def test_remove_rollup_declaration_withdraws_old_candidate(original_table, mocker):
    from metadata.service import metric_rollup

    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    create(AGG)
    modify(AGG, option={"metric_aggregate": {**AGGREGATE, "query_table_id": original_table}})
    option = models.ResultTableOption.create_option(
        original_table,
        models.ResultTableOption.OPTION_METRIC_ROLLUP_QUERY,
        [{"target_table_id": AGG}],
        "test",
        "system",
    )
    modify(AGG, option={"metric_aggregate": AGGREGATE})
    agg = pipeline(AGG)
    assert metric_doris_reconcile.advance(agg) == "revoke_apply"
    option.refresh_from_db()
    assert option.get_value() == []
    push = mocker.patch.object(metric_rollup.SpaceTableIDRedis, "push_table_id_detail")
    agg.phase = "revoke_apply"
    assert metric_doris_reconcile.advance(agg) == "apply"
    push.assert_called_once_with(bk_tenant_id="system", table_id_list=[original_table], is_publish=True)


@pytest.mark.parametrize("change", ["disabled", "apply", "routes", "unpublished"])
def test_rollup_waits_for_ingest_before_registration(original_table, mocker, change):
    from metadata.service import metric_rollup

    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    create(AGG)
    modify(AGG, option={"metric_aggregate": {**AGGREGATE, "query_table_id": original_table}})
    raw, agg = pipeline(RAW), pipeline(AGG)
    MetricDorisPipeline.objects.filter(pk=raw.pk).update(phase=change if change in ("apply", "routes") else "")
    if change == "disabled":
        models.ResultTable.objects.filter(pk=raw.pk).update(is_enable=False)
    models.BkBaseResultTable.objects.update_or_create(
        data_link_name=raw.data_link_id,
        defaults={
            "bk_tenant_id": "system",
            "status": "Pending" if change == "unpublished" else "Ok",
            "bkbase_table_id": raw.output.bkbase_table_id,
            "monitor_table_id": RAW,
        },
    )
    push = mocker.patch.object(metric_rollup.SpaceTableIDRedis, "push_table_id_detail")
    MetricDorisPipeline.objects.filter(pk=agg.pk).update(phase="retire")
    reconcile_pipeline(agg.pk)
    assert pipeline(AGG).phase == "retire"
    assert not metric_rollup.source_options(agg).exists()
    push.assert_not_called()

    models.ResultTable.objects.filter(pk=raw.pk).update(is_enable=True)
    models.BkBaseResultTable.objects.filter(data_link_name=raw.data_link_id).update(status="Ok")
    MetricDorisPipeline.objects.filter(pk=raw.pk).update(phase="routes")
    reconcile_pipeline(raw.pk)
    assert pipeline(RAW).phase == ""
    reconcile_pipeline(agg.pk)
    assert pipeline(AGG).phase == ""
    assert metric_rollup.source_options(agg).get().get_value()[0]["target_table_id"] == AGG
    push.assert_called_once_with(bk_tenant_id="system", table_id_list=[original_table], is_publish=True)


def test_rollup_revoke_before_failed_plan(original_table, mocker):
    from metadata.service import metric_rollup

    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    create(AGG)
    modify(AGG, option={"metric_aggregate": {**AGGREGATE, "query_table_id": original_table}})
    other = {"target_table_id": "other.minute"}
    option = models.ResultTableOption.create_option(
        original_table,
        models.ResultTableOption.OPTION_METRIC_ROLLUP_QUERY,
        [other, {"target_table_id": AGG}],
        "test",
        "system",
    )
    agg = pipeline(AGG)
    MetricDorisPipeline.objects.filter(pk=agg.pk).update(phase="plan")
    push = mocker.patch.object(
        metric_rollup.SpaceTableIDRedis, "push_table_id_detail", side_effect=RuntimeError("publish failed")
    )
    declare = mocker.patch.object(metric_doris_reconcile, "declare", side_effect=ValueError("invalid layout"))
    reconcile_pipeline(agg.pk)
    assert pipeline(AGG).phase == "revoke_plan"
    declare.assert_not_called()
    push.side_effect = None
    reconcile_pipeline(agg.pk)
    push.assert_called_with(bk_tenant_id="system", table_id_list=[original_table], is_publish=True)
    assert push.call_count == 2
    assert pipeline(AGG).phase == "plan"
    assert pipeline(AGG).status_reason == "invalid layout"
    option.refresh_from_db()
    assert option.get_value() == [other]


def test_rollup_excludes_normalized_callee_method(mocker):
    from metadata.service import metric_rollup

    ingest = MetricIngestOption(metrics=["requests"], dimensions={"callee_method": "callee_method", "le": "le"})
    mocker.patch.object(metric_rollup, "get_source_option", return_value=ingest)
    option = MetricAggregateOption(
        source_table_id=RAW,
        normalize_callee_method=True,
        callee_method_index="calls",
        query_table_id="original.__default__",
    )
    agg = SimpleNamespace(source=None, layout=option.layout(ingest), result_table=MagicMock(table_id=AGG))
    (rule,) = metric_rollup.build_rules(agg, option)
    assert rule["rewrite"]["dimensions"]["mapping"] == {"le": "le"}
    assert rule["exclude_dimensions"] == ["callee_method"]


@pytest.mark.parametrize("fallback,expected", [(False, (28, 3)), (True, (127, 4))])
def test_mixed_job_filters_before_windows_and_groups_once(mocker, fallback, expected):
    import sqlite3

    from metadata.service import metric_aggregate
    from metadata.service.doris_job_config import render_configs

    source = MetricIngestOption(metrics=["requests"], dimensions={"service": "service"})
    option = MetricAggregateOption(
        source_table_id=RAW,
        without=["service"],
        rules=[
            {"filters": [{"field": "service", "operator": "in", "value": ["a'b"]}], "time_function": "increase"},
            {
                "filters": [
                    {"field": "service", "operator": "not_in", "value": ["skip"]},
                    {"field": "target", "operator": "in", "value": ["x"]},
                ]
            },
            *([{}] if fallback else []),
        ],
    )
    mocker.patch.object(metric_aggregate, "day_number", return_value="1")
    mocker.patch.object(metric_aggregate, "window_date", return_value="window_time")
    (job,) = render_configs(
        {
            "template_key": "sum_without",
            "sources": {"raw": {"database": "main", "table": "raw"}},
            "targets": {"aggregate": {"database": "main", "table": "agg"}},
            "params": {**option.layout(source), "lookback_minutes": 1},
        }
    )
    sql = job["insert_sql"].replace(" DIV ", " / ")
    assert sql.count("INSERT INTO") == sql.count("UNION ALL") == 1
    with sqlite3.connect(":memory:") as db:
        db.create_function("UNIX_TIMESTAMP", 0, lambda: 120)
        db.create_function("NOW", 0, lambda: 120)
        db.create_function("DATE_FORMAT", 2, lambda value, fmt: value)
        db.create_function("CONCAT", 2, lambda a, b: a + b)
        db.execute("CREATE TABLE raw (metric_name, target, service, dtEventTimeStamp INTEGER, metric_value, thedate)")
        db.execute(
            "CREATE TABLE agg (thedate, dtEventTimeStamp, metric_name, target, metric_value, source_sample_count, refreshed_at, dtEventTime)"
        )
        db.executemany(
            "INSERT INTO raw VALUES ('requests', 'x', ?, ?, ?, 1)",
            [
                ("a'b", 59999, 100),
                ("a'b", 60000, 107),
                ("b", 60000, 10),
                ("b", 119999, 11),
                ("b", 120000, 99),
                ("skip", 90000, 99),
            ],
        )
        db.execute(sql)
        assert db.execute("SELECT dtEventTimeStamp, metric_value, source_sample_count FROM agg").fetchall() == [
            (60000, *expected)
        ]


def test_mixed_rules_reject_top_level_time_function():
    with pytest.raises(ValueError, match="使用 rules 时请在规则内配置 time_function"):
        MetricAggregateOption(source_table_id=RAW, time_function="increase", rules=[{}])


def test_mixed_rules_require_declared_dimensions():
    option = MetricAggregateOption(
        source_table_id=RAW, rules=[{"filters": [{"field": "unknown", "operator": "in", "value": ["a"]}]}]
    )
    with pytest.raises(ValueError, match="rules 过滤条件需要使用明细 RT 声明的维度列名"):
        option.layout(MetricIngestOption.model_validate(INGEST))


def test_mixed_rules_require_fallback_last():
    with pytest.raises(ValueError, match="空过滤条件只能作为 rules 的最后一条兜底规则"):
        MetricAggregateOption(
            source_table_id=RAW,
            rules=[
                {"filters": []},
                {"filters": [{"field": "service_name", "operator": "in", "value": ["a"]}], "time_function": "increase"},
            ],
        )


def test_mixed_routes_replace_both_candidates(original_table, mocker):
    from metadata.service import metric_rollup

    create(RAW)
    modify(RAW, option={"metric_ingest": {**INGEST, "dimension_filters": {}}})
    create(AGG)
    base = {**AGGREGATE, "query_table_id": original_table}
    rules = [
        {"filters": [{"field": "service_name", "operator": "in", "value": ["a"]}], "time_function": "increase"},
        {},
    ]
    modify(AGG, option={"metric_aggregate": {**base, "rules": rules}})
    agg = pipeline(AGG)
    mocker.patch.object(metric_rollup, "_stage_ready", return_value=True)
    assert metric_rollup.register(agg) == "publish"
    metric_rollup.register(agg)
    candidates = metric_rollup.source_options(agg).get().get_value()
    assert [r["target_table_id"] for r in candidates] == [AGG, AGG]
    for metric in INGEST["metrics"]:
        counter, normal = [r["rewrite"]["metrics"][metric] for r in candidates]
        assert counter == {**normal, "time_function": "increase"}
    before = {"target_table_id": "before.minute"}
    after = {"target_table_id": "after.minute"}
    stored = metric_rollup.source_options(agg).get()
    stored.value = json.dumps([before, {"target_table_id": AGG}, after, {"target_table_id": AGG}])
    stored.save(update_fields=["value"])
    metric_rollup.register(agg)
    stored.refresh_from_db()
    assert stored.get_value() == [before, *candidates, after]
    assert metric_rollup.withdraw(agg)
    stored.refresh_from_db()
    assert stored.get_value() == [before, after]

    metric_rollup.register(agg)
    modify(AGG, option={"metric_aggregate": base})
    updated = pipeline(AGG)
    assert updated.output_id != agg.output_id
    metric_rollup.register(updated)
    assert metric_rollup.source_options(updated).get().get_value() == [before, after, candidates[1]]


def test_auto_route_waits_for_unique_source(original_table, mocker):
    from metadata.service import metric_rollup

    create(RAW)
    modify(RAW, option={"metric_ingest": INGEST})
    create(AGG)
    modify(AGG, option={"metric_aggregate": {**AGGREGATE, "query_table_id": "auto"}})
    agg = pipeline(AGG)
    mocker.patch.object(metric_rollup, "_stage_ready", return_value=True)
    original = models.ResultTable.objects.get(table_id=original_table)
    other = "other_source.__default__"
    models.ResultTable.objects.create(
        table_id=other,
        bk_tenant_id="system",
        bk_biz_id=2,
        default_storage="influxdb",
        is_enable=True,
        is_custom_table=True,
        schema_type="free",
    )
    models.DataSourceResultTable.objects.create(
        table_id=other, bk_tenant_id="system", bk_data_id=agg.data_link.bk_data_id
    )
    assert metric_rollup.register(agg) == "retire"
    assert not metric_rollup.source_options(agg).exists()
    models.ResultTable.objects.filter(table_id__in=[original_table, other]).update(is_enable=False)
    assert metric_rollup.register(agg) == "retire"
    original.is_enable = True
    original.save(update_fields=["is_enable"])
    assert metric_rollup.register(agg) == "publish"
    stored = metric_rollup.source_options(agg).get()
    assert stored.table_id == original_table
    assert stored.get_value()[0]["window_alignment"] == "start"

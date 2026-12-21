import copy
import datetime
import json

import pytest
from django.test import TestCase
from django.utils import timezone

from metadata import config, models
from metadata.models.data_link.data_link import StaleClusteringConfig
from metadata.models.data_link.log_clustering import (
    PATTERN_FIELDS,
    PATTERN_KEYS,
    RESULT_FIELDS,
    prepare_clustering_stores,
)
from metadata.models.space.space_table_id_redis import SpaceTableIDRedis
from metadata.models.constants import DataIdCreatedFromSystem
from metadata.resources.log_clustering import OperateLogClusteringResource, apply_log_clustering_sink_only
from metadata.resources.resources import ModifyResultTableResource
from metadata.task.datalink import apply_log_datalink
from metadata.task.tasks import publish_clustering_routes_for_sink, retry_clustering_routes
from metadata.resources.log_datalink import BulkCreateOrUpdateLogRouter
from metadata.tests.data_link.test_log_clustering_sink import (
    BINDING,
    CLUSTERED_TARGET,
    LOG_TABLE_ID,
    PATTERN_TARGET,
    RAW_SINK,
    compose,
    create_clustering_sink,
    create_log_datalink,
)

pytestmark = pytest.mark.django_db(databases="__all__")


@pytest.mark.parametrize("timestamp_is_key", [False, True])
def test_log_source_and_append_table_match_es_document_keys(log_datalink, timestamp_is_key):
    option = models.ResultTableOption.objects.get(
        table_id=LOG_TABLE_ID, name=models.ResultTableOption.OPTION_V4_LOG_DATA_LINK
    )
    config = json.loads(option.value)
    keys = ["log", "dtEventTimeStamp"] if timestamp_is_key else ["log"]
    config["es_storage_config"]["unique_field_list"] = keys
    option.value = json.dumps(config)
    option.save(update_fields=["value"])
    for name, kind in [("log", "string"), ("dtEventTimeStamp", "timestamp")]:
        models.ResultTableField.objects.create(
            table_id=LOG_TABLE_ID,
            bk_tenant_id="system",
            field_name=name,
            field_type=kind,
            tag="dimension",
            is_config_by_user=True,
        )

    configs, _ = compose(*log_datalink)
    source = next(c for c in configs if c["kind"] == "ResultTable")
    assert source["spec"]["dataType"] == "log"
    assert ("dtEventTimeStamp" in {f["field_name"] for f in source["spec"]["fields"]}) == timestamp_is_key

    rt = models.ResultTableConfig.objects.get(table_id=LOG_TABLE_ID)
    sink = create_clustering_sink(result={"mode": "append"})
    configs, _ = compose(*log_datalink)
    rt.refresh_from_db()
    assert rt.data_type == "log"
    sink.refresh_from_db()
    for name in (source["metadata"]["name"], sink.result["result_table"]["name"]):
        result = next(c for c in configs if c["kind"] == "ResultTable" and c["metadata"]["name"] == name)
        binding = next(c for c in configs if c["kind"] == "ElasticSearchBinding" and c["spec"]["data"]["name"] == name)
        fields = {f["field_name"]: f["field_type"] for f in result["spec"]["fields"]}
        assert result["spec"]["dataType"] == "log"
        assert binding["spec"]["unique_field_list"] == keys
        assert set(keys) <= fields.keys()
        assert fields.get("dtEventTimeStamp") == ("timestamp" if timestamp_is_key else None)

    # 解绑、再次下发及重开复用同一源表；只有 Databus 的写入目标随 attached 变化。
    for attached in (False, False, True):
        sink.attached = attached
        sink.save(update_fields=["attached"])
        configs, _ = compose(*log_datalink)
        rt.refresh_from_db()
        result = next(c for c in configs if c["kind"] == "ResultTable" and c["metadata"]["name"] == rt.name)
        assert rt.data_type == result["spec"]["dataType"] == "log"
        assert ("dtEventTimeStamp" in {f["field_name"] for f in result["spec"]["fields"]}) == timestamp_is_key
        databus = next(c for c in configs if c["kind"] == "Databus")
        assert databus["spec"]["sinks"][0]["kind"] == ("LogClusteringSink" if attached else "ElasticSearchBinding")


@pytest.mark.parametrize("result", [{"mode": "update_original"}, {"mode": "append"}])
def test_first_full_apply_composes_sink_with_prepared_pattern_store(log_datalink, result):
    """首次开启走完整下发时，Sink 只有日志平台声明的表，组装须使用本轮准备的引用。"""
    sink = create_clustering_sink(result=result)

    configs, _ = compose(*log_datalink)

    sink.refresh_from_db()
    assert sink.pattern_store["result_table"]["name"] == f"bklog_index_set_{BINDING['index_id']}_pattern"
    clustering = next(c for c in configs if c["kind"] == "LogClusteringSink")["spec"]["clustering"]
    assert clustering["pattern_store"] == bkbase_refs(sink.pattern_store)
    assert next(c for c in configs if c["kind"] == "Databus")["spec"]["sinks"][0]["kind"] == "LogClusteringSink"


def test_pattern_table_must_be_declared(log_datalink):
    sink = create_clustering_sink(pattern_store={})
    with pytest.raises(ValueError, match="pattern storage is not declared"):
        prepare_clustering_stores(sink)


def test_existing_log_source_corrects_metric_without_clustering(log_datalink):
    compose(*log_datalink)
    rt = models.ResultTableConfig.objects.get(table_id=LOG_TABLE_ID)
    rt.data_type = "metric"
    rt.save(update_fields=["data_type"])
    configs, _ = compose(*log_datalink)
    rt.refresh_from_db()
    assert rt.data_type == "log"
    assert next(c for c in configs if c["kind"] == "ResultTable")["spec"]["dataType"] == "log"


def test_append_registers_original_fields_and_separate_targets(log_datalink, mocker):
    models.ResultTableField.objects.create(
        bk_tenant_id="system",
        table_id=LOG_TABLE_ID,
        field_name="message",
        field_type="string",
        tag="dimension",
        is_config_by_user=True,
    )
    models.ResultTableFieldOption.create_option(
        LOG_TABLE_ID, "message", "es_type", "text", creator="system", bk_tenant_id="system"
    )
    sink = create_clustering_sink(result={"mode": "append"})
    configs = prepare_clustering_stores(sink)
    assert prepare_clustering_stores(sink) == configs
    rt, binding = configs[2:]
    assert rt["metadata"]["name"] == f"bklog_index_set_{BINDING['index_id']}_clustered"
    fields = {f["field_name"]: f["field_type"] for f in rt["spec"]["fields"]}
    assert fields["message"] == "string"
    assert all(fields[k] == v for k, v in RESULT_FIELDS.items())
    assert sink.result["result_table"] != sink.pattern_store["result_table"]
    assert binding["spec"]["data"] == sink.result["result_table"]
    rt_model = models.ResultTableConfig.objects.get(name=rt["metadata"]["name"])
    storage = models.ESStorage.objects.get(table_id=rt_model.table_id)
    assert storage.need_create_index is True
    assert storage.index_name == binding["metadata"]["annotations"]["physical_table_name"]
    assert binding["spec"]["write_alias"] == {
        "TimeBased": {"format": f"write_%Y%m%d_{storage.index_name}", "timezone": 0}
    }
    assert storage.index_body["mappings"]["properties"]["message"]["type"] == "text"
    assert storage.index_body["mappings"]["properties"]["__log_signature"]["type"] == "keyword"
    assert storage.index_body["mappings"]["properties"]["__log_cluster_publish_revision"]["type"] == "long"
    assert sink.compose_config(RAW_SINK)["spec"]["clustering"]["result"] == bkbase_refs(sink.result)
    # 表名由日志平台声明，物理名与原日志表一样由 table_id 推导。
    assert rt_model.table_id == CLUSTERED_TARGET["table_id"]
    assert storage.index_name == CLUSTERED_TARGET["table_id"].replace(".", "_")
    assert pattern_storage(sink).index_name == PATTERN_TARGET["table_id"].replace(".", "_")
    assert set(fields) == {"message", "__log_signature", "__log_cluster_publish_revision"}
    # 旧表重新生成时补齐系统字段，保留原日志中与旧系统字段同名的业务列。
    models.ResultTableField.objects.filter(table_id=rt_model.table_id, field_name__in=RESULT_FIELDS).delete()
    models.ResultTableField.objects.create(
        table_id=LOG_TABLE_ID,
        bk_tenant_id="system",
        field_name="log_signature",
        field_type="int",
        tag="dimension",
        is_config_by_user=True,
    )
    updated = prepare_clustering_stores(sink)[2]
    declared = {f["field_name"]: f["field_type"] for f in updated["spec"]["fields"]}
    assert declared["log_signature"] == "int"
    assert declared["__log_signature"] == "string"
    assert models.ResultTableField.objects.filter(table_id=rt_model.table_id, field_name__in=RESULT_FIELDS).count() == 2
    old_result = copy.deepcopy(sink.result)
    old_pattern = copy.deepcopy(sink.pattern_store)
    old_config = sink.compose_config(RAW_SINK)
    switch_source(710102, timezone.now())
    switched_configs = prepare_clustering_stores(sink)
    assert sink.result["result_table"] == old_result["result_table"]
    assert sink.result["es_binding"] == old_result["es_binding"]
    assert sink.pattern_store["es_binding"] == old_pattern["es_binding"]
    assert switched_configs[1]["spec"]["storage"]["name"] == "pattern-test-710102"
    assert switched_configs[3]["spec"]["storage"]["name"] == "pattern-test-710102"
    assert (
        models.ESStorageBindingConfig.objects.filter(
            bk_tenant_id=sink.bk_tenant_id,
            namespace=sink.namespace,
            table_id=CLUSTERED_TARGET["table_id"],
        ).count()
        == 1
    )
    merged = models.DataLink.merge_component_config(old_config, sink.compose_config(RAW_SINK))
    assert merged["spec"]["clustering"]["result"] == bkbase_refs(sink.result)


def test_source_switch_updates_clustering_routes_and_publishes_history(log_datalink, mocker):
    sink = create_clustering_sink(result={"mode": "append"})
    prepare_clustering_stores(sink)
    routes = []
    for suffix, ref in (("pattern", sink.pattern_store), ("clustered", sink.result)):
        table = models.ResultTableConfig.objects.get(name=ref["result_table"]["name"])
        storage = models.ESStorage.objects.get(table_id=table.table_id)
        route = f"bklog_index_set_{BINDING['index_id']}_{suffix}.__default__"
        routes.append(route)
        models.ResultTable.objects.create(
            table_id=route, bk_tenant_id="system", default_storage="elasticsearch", is_custom_table=True
        )
        models.ESStorage.objects.create(
            table_id=route,
            bk_tenant_id="system",
            origin_table_id=table.table_id,
            source_type="es",
            index_set=storage.index_set,
            storage_cluster_id=storage.storage_cluster_id,
        )
    publish = mocker.patch.object(SpaceTableIDRedis, "push_table_id_detail")
    switch_source(710102, timezone.now())
    enqueue = mocker.patch.object(
        publish_clustering_routes_for_sink, "apply_async", side_effect=ConnectionError("queue unavailable")
    )
    with TestCase.captureOnCommitCallbacks(using=config.DATABASE_CONNECTION_NAME, execute=True):
        prepare_clustering_stores(sink)
        enqueue.assert_not_called()
    enqueue.assert_called_once_with(args=("system", sink.pk), retry=False)
    publish.assert_not_called()
    sink.refresh_from_db()
    assert sink.route_sync_pending is True
    assert sink.route_sync_version == 1
    # 首次入队失败，集群 ID 已落库时重放也应补发。
    enqueue.reset_mock(side_effect=True)
    with TestCase.captureOnCommitCallbacks(using=config.DATABASE_CONNECTION_NAME, execute=True):
        prepare_clustering_stores(sink)
        enqueue.assert_not_called()
    enqueue.assert_called_once_with(args=("system", sink.pk), retry=False)
    publish.assert_not_called()
    sink.refresh_from_db()
    assert sink.route_sync_pending is True
    assert sink.route_sync_version == 2
    assert set(models.ESStorage.objects.filter(table_id__in=routes).values_list("storage_cluster_id", flat=True)) == {
        710102
    }
    detail, _ = SpaceTableIDRedis()._compose_log_table_id_detail(bk_tenant_id="system", table_id_list=routes)
    assert len(detail) == 2
    for route, suffix in zip(routes, ("pattern", "clustered")):
        assert detail[route]["storage_id"] == 710102
        assert len(detail[route]["storage_cluster_records"]) == 2
        assert {r["db"] for r in detail[route]["storage_cluster_records"]} == {
            f"2_bklog_index_set_{BINDING['index_id']}_{suffix}"
        }


def test_append_index_preparation_failure_retries_before_apply(log_datalink, mocker):
    datalink, _ = log_datalink
    sink = create_clustering_sink(result={"mode": "append"})
    prepare_index = mocker.patch.object(
        models.ESStorage, "update_index_and_aliases", side_effect=[True, False, True, True]
    )
    apply = mocker.patch.object(datalink, "apply_data_link_with_retry")
    mocker.patch.object(datalink, "get_existing_component_config", return_value=None)
    with pytest.raises(RuntimeError, match="索引或写别名未准备完成"):
        apply_log_clustering_sink_only(datalink, sink, RAW_SINK)
    apply.assert_not_called()
    apply_log_clustering_sink_only(datalink, sink, RAW_SINK)
    assert prepare_index.call_count == 4
    assert prepare_index.call_args.kwargs["strict"] is True
    configs = apply.call_args.args[0]
    assert len(configs) == 5
    assert configs[-1]["spec"]["clustering"]["result"] == bkbase_refs(sink.result)


@pytest.fixture
def log_datalink(mocker):
    mocker.patch.object(models.ESStorage, "update_index_and_aliases", return_value=True)
    mocker.patch("bkmonitor.utils.tenant.get_tenant_default_biz_id", return_value=2)
    return create_log_datalink()


def bkbase_refs(store):
    return {key: value for key, value in store.items() if key not in ("table_id", "cluster_id")}


def pattern_storage(sink):
    ref = sink.pattern_store["result_table"]
    rt = models.ResultTableConfig.objects.get(
        bk_tenant_id=sink.bk_tenant_id, namespace=ref["namespace"], name=ref["name"]
    )
    return models.ESStorage.objects.get(bk_tenant_id=sink.bk_tenant_id, table_id=rt.table_id)


def switch_source(cluster_id, when):
    models.ClusterInfo.objects.get_or_create(
        cluster_id=cluster_id,
        bk_tenant_id="system",
        defaults={
            "cluster_name": f"pattern-test-{cluster_id}",
            "cluster_type": "elasticsearch",
            "domain_name": "example.com",
            "port": 9200,
            "is_default_cluster": False,
        },
    )
    models.ESStorage.objects.filter(table_id=LOG_TABLE_ID, bk_tenant_id="system").update(storage_cluster_id=cluster_id)
    models.StorageClusterRecord.switch_current_cluster(
        table_id=LOG_TABLE_ID,
        bk_tenant_id="system",
        target_cluster_id=cluster_id,
        target_storage_type="elasticsearch",
        switch_time=when,
        creator="system",
    )


@pytest.mark.parametrize("existing_mapping", [None, {}, {"dynamic": "strict"}])
def test_pattern_mapping_allows_periodic_alias_maintenance(log_datalink, mocker, existing_mapping):
    from metadata.task.tasks import _manage_es_storage

    models.ESStorage.objects.filter(table_id=LOG_TABLE_ID).update(index_settings=json.dumps({"number_of_shards": 3}))
    sink = create_clustering_sink()
    if existing_mapping is not None:
        prepare_clustering_stores(sink)
        models.ESStorage.objects.filter(pk=pattern_storage(sink).pk).update(
            mapping_settings=json.dumps(existing_mapping)
        )
    prepare_clustering_stores(sink)
    storage = pattern_storage(sink)
    assert json.loads(storage.mapping_settings) == (existing_mapping or {"properties": {}})
    assert storage.index_body["mappings"]["properties"]["signature"]["type"] == "keyword"

    mocker.patch.object(storage, "index_exist", return_value=True)
    update = mocker.patch.object(storage, "update_index_and_aliases")
    for method in ("create_snapshot", "clean_index_v2", "clean_history_es_index", "clean_snapshot", "reallocate_index"):
        mocker.patch.object(storage, method)
    _manage_es_storage(storage)
    update.assert_called_once_with(ahead_time=storage.slice_gap)


def test_register_managed_pattern_once_per_index(log_datalink):
    settings = {"index.routing.allocation.include.rack": "test-rack", "number_of_shards": 3}
    models.ESStorage.objects.filter(table_id=LOG_TABLE_ID).update(index_settings=json.dumps(settings), retention=7)
    sink = create_clustering_sink()
    first = prepare_clustering_stores(sink)
    assert prepare_clustering_stores(sink) == first
    sink.binding = {**sink.binding, "generation": 2}
    assert prepare_clustering_stores(sink) == first
    rt, binding = first
    assert rt["spec"]["dataType"] == "log"
    assert rt["metadata"]["name"] == f"bklog_index_set_{BINDING['index_id']}_pattern"
    expected_index = PATTERN_TARGET["table_id"].replace(".", "_")
    assert binding["metadata"]["annotations"]["physical_table_name"] == expected_index
    assert {field["field_name"]: field["field_type"] for field in rt["spec"]["fields"]} == PATTERN_FIELDS
    assert binding["spec"]["data"] == sink.pattern_store["result_table"]
    assert binding["spec"]["write_alias"]["TimeBased"]["format"] == f"write_%Y%m%d_{expected_index}"
    assert binding["spec"]["doc_value_fields"] == PATTERN_KEYS
    assert binding["spec"]["unique_field_list"] == PATTERN_KEYS
    storage = pattern_storage(sink)
    assert storage.index_set == binding["metadata"]["annotations"]["physical_table_name"]
    assert storage.storage_cluster_id == models.ESStorage.objects.get(table_id=LOG_TABLE_ID).storage_cluster_id
    assert storage.need_create_index is True
    assert storage.index_body["settings"] == settings
    assert storage.retention == 7
    assert storage.source_type == "log"
    assert storage.index_name == expected_index
    assert storage.index_body["mappings"]["properties"]["signature"]["type"] == "keyword"
    assert storage.index_body["mappings"]["properties"]["dtEventTimeStamp"] == {
        "type": "date",
        "format": "epoch_millis",
    }
    models.ESStorage.objects.filter(pk=storage.pk).update(need_create_index=False)
    assert prepare_clustering_stores(sink) == first
    storage.refresh_from_db()
    assert storage.need_create_index is True
    assert models.StorageClusterRecord.objects.filter(table_id=storage.table_id).count() == 1
    assert not models.DataSourceResultTable.objects.filter(table_id=storage.table_id).exists()
    other = create_clustering_sink(
        name="other-pattern",
        data_link_name="other-link",
        binding={**BINDING, "index_id": "other"},
        pattern_store={**PATTERN_TARGET, "table_id": "2_bklog.other_pattern"},
    )
    prepare_clustering_stores(other)
    assert pattern_storage(other).table_id != storage.table_id


@pytest.mark.parametrize("reapply", [False, True], ids=["register", "reapply"])
def test_pattern_daily_alias_with_hourly_source(log_datalink, reapply):
    hourly = "%Y%m%d%H"
    source = models.ESStorage.objects.get(table_id=LOG_TABLE_ID)
    source.date_format = hourly
    source.save(update_fields=["date_format"])
    sink = create_clustering_sink(result={"mode": "append"})
    if reapply:
        prepare_clustering_stores(sink)
        # 模拟此前沿用了源表小时格式的 Pattern 登记。
        models.ESStorage.objects.filter(pk=pattern_storage(sink).pk).update(date_format=hourly)

    _, binding, clustered_rt, _ = prepare_clustering_stores(sink)

    pattern = pattern_storage(sink)
    assert pattern.date_format == "%Y%m%d"
    at = datetime.datetime(2026, 1, 2, 13)
    alias = f"write_{at.strftime(pattern.date_format)}_{pattern.index_name}"
    assert alias == at.strftime(binding["spec"]["write_alias"]["TimeBased"]["format"])
    source.refresh_from_db()
    assert source.date_format == hourly
    table = models.ResultTableConfig.objects.get(name=clustered_rt["metadata"]["name"])
    assert models.ESStorage.objects.get(table_id=table.table_id).date_format == hourly


def test_switch_storage_keeps_fixed_name_and_all_history(log_datalink):
    sink = create_clustering_sink()
    first = prepare_clustering_stores(sink)
    storage = pattern_storage(sink)
    original_cluster = storage.storage_cluster_id
    expected_binding_name = f"bklog_index_set_{BINDING['index_id']}_pattern"
    assert first[1]["metadata"]["name"] == expected_binding_name
    second_time = timezone.now()
    switch_source(710102, second_time)
    second = prepare_clustering_stores(sink)
    assert second[0] == first[0]
    assert second[1]["metadata"]["annotations"] == first[1]["metadata"]["annotations"]
    assert second[1]["metadata"]["name"] == first[1]["metadata"]["name"] == expected_binding_name
    assert second[1]["spec"]["storage"]["name"] == "pattern-test-710102"
    assert (
        models.ESStorageBindingConfig.objects.filter(
            bk_tenant_id=sink.bk_tenant_id,
            namespace=sink.namespace,
            table_id=storage.table_id,
        ).count()
        == 1
    )
    prepare_clustering_stores(sink)
    third_time = second_time + datetime.timedelta(seconds=30)
    switch_source(original_cluster, third_time)
    third = prepare_clustering_stores(sink)
    assert third[1]["metadata"]["name"] == expected_binding_name
    records = list(models.StorageClusterRecord.objects.filter(table_id=storage.table_id).order_by("enable_time"))
    assert [r.cluster_id for r in records] == [original_cluster, 710102, original_cluster]
    assert [r.is_current for r in records] == [False, False, True]
    assert all(not r.is_deleted for r in records)
    assert records[1].enable_time == second_time


@pytest.mark.parametrize(
    "mode",
    ["from_existing_db_binding", "from_target_ref_only"],
    ids=["from_existing_db_binding", "from_target_ref_only"],
)
def test_switch_storage_preserves_legacy_cluster_suffixed_binding_name(log_datalink, mode):
    sink = create_clustering_sink(result={"mode": "append"})
    prepare_clustering_stores(sink)
    pattern_name = f"bklog_index_set_{BINDING['index_id']}_pattern"
    clustered_name = f"bklog_index_set_{BINDING['index_id']}_clustered"
    legacy_pattern_binding = f"{pattern_name}_710101"
    legacy_clustered_binding = f"{clustered_name}_710101"

    if mode == "from_existing_db_binding":
        models.ESStorageBindingConfig.objects.filter(name=pattern_name).update(name=legacy_pattern_binding)
        models.ESStorageBindingConfig.objects.filter(name=clustered_name).update(name=legacy_clustered_binding)
        sink.pattern_store.pop("es_binding", None)
        sink.result.pop("es_binding", None)
    else:
        models.ESStorageBindingConfig.objects.filter(name__in=[pattern_name, clustered_name]).delete()
        sink.pattern_store["es_binding"]["name"] = legacy_pattern_binding
        sink.result["es_binding"]["name"] = legacy_clustered_binding
    sink.save(update_fields=["pattern_store", "result"])

    switch_source(710102, timezone.now())
    configs = prepare_clustering_stores(sink)

    assert configs[1]["metadata"]["name"] == legacy_pattern_binding
    assert configs[1]["spec"]["storage"]["name"] == "pattern-test-710102"
    assert sink.pattern_store["es_binding"]["name"] == legacy_pattern_binding
    assert configs[3]["metadata"]["name"] == legacy_clustered_binding
    assert configs[3]["spec"]["storage"]["name"] == "pattern-test-710102"
    assert sink.result["es_binding"]["name"] == legacy_clustered_binding
    assert (
        models.ESStorageBindingConfig.objects.filter(
            bk_tenant_id=sink.bk_tenant_id,
            namespace=sink.namespace,
            data_link_name=pattern_name,
        ).count()
        == 1
    )
    assert (
        models.ESStorageBindingConfig.objects.filter(
            bk_tenant_id=sink.bk_tenant_id,
            namespace=sink.namespace,
            data_link_name=clustered_name,
        ).count()
        == 1
    )


def test_reapply_recovers_original_binding_after_legacy_failed_cluster_switch(log_datalink):
    """旧代码切集群失败后已落库新后缀 Binding 并改写 target 引用时，重新保存自动恢复原最早 Binding。"""
    sink = create_clustering_sink(result={"mode": "append"})
    prepare_clustering_stores(sink)
    pattern_name = f"bklog_index_set_{BINDING['index_id']}_pattern"
    clustered_name = f"bklog_index_set_{BINDING['index_id']}_clustered"
    original_pattern_binding = f"{pattern_name}_710101"
    drifted_pattern_binding = f"{pattern_name}_710102"
    original_clustered_binding = f"{clustered_name}_710101"
    drifted_clustered_binding = f"{clustered_name}_710102"

    models.ESStorageBindingConfig.objects.filter(name=pattern_name).update(name=original_pattern_binding)
    models.ESStorageBindingConfig.objects.filter(name=clustered_name).update(name=original_clustered_binding)
    # 模拟旧代码切集群到 710102 时多建了一条带新集群后缀的 Binding，且改写了 sink 引用
    models.ESStorageBindingConfig.objects.create(
        bk_tenant_id=sink.bk_tenant_id,
        namespace=sink.namespace,
        name=drifted_pattern_binding,
        data_link_name=pattern_name,
        bk_biz_id=sink.bk_biz_id,
        table_id=PATTERN_TARGET["table_id"],
        bkbase_result_table_name=pattern_name,
        es_cluster_name="pattern-test-710102",
        timezone=0,
    )
    models.ESStorageBindingConfig.objects.create(
        bk_tenant_id=sink.bk_tenant_id,
        namespace=sink.namespace,
        name=drifted_clustered_binding,
        data_link_name=clustered_name,
        bk_biz_id=sink.bk_biz_id,
        table_id=CLUSTERED_TARGET["table_id"],
        bkbase_result_table_name=clustered_name,
        es_cluster_name="pattern-test-710102",
        timezone=0,
    )
    sink.pattern_store["es_binding"]["name"] = drifted_pattern_binding
    sink.result["es_binding"]["name"] = drifted_clustered_binding
    sink.save(update_fields=["pattern_store", "result"])

    switch_source(710102, timezone.now())
    configs = prepare_clustering_stores(sink)

    assert configs[1]["metadata"]["name"] == original_pattern_binding
    assert configs[1]["spec"]["storage"]["name"] == "pattern-test-710102"
    assert sink.pattern_store["es_binding"]["name"] == original_pattern_binding
    assert configs[3]["metadata"]["name"] == original_clustered_binding
    assert configs[3]["spec"]["storage"]["name"] == "pattern-test-710102"
    assert sink.result["es_binding"]["name"] == original_clustered_binding
    assert (
        models.ESStorageBindingConfig.objects.get(name=original_pattern_binding).es_cluster_name
        == "pattern-test-710102"
    )
    assert (
        models.ESStorageBindingConfig.objects.get(name=original_clustered_binding).es_cluster_name
        == "pattern-test-710102"
    )


@pytest.mark.parametrize(
    "legacy_binding_name",
    ["bklog_foo_bar", "bklog_foo_bar_710101"],
    ids=["fixed_overlapping_prefix", "suffixed_overlapping_prefix"],
)
def test_switch_table_with_overlapping_prefix_does_not_reuse_other_binding(log_datalink, legacy_binding_name):
    """换表后若旧表 Binding 名与新表存在前缀重叠，不得误复用或覆盖旧表 Binding。"""
    sink = create_clustering_sink(pattern_store={"table_id": "2_bklog.foo_bar", "cluster_id": 710101})
    prepare_clustering_stores(sink)
    if legacy_binding_name != "bklog_foo_bar":
        models.ESStorageBindingConfig.objects.filter(name="bklog_foo_bar").update(name=legacy_binding_name)
        sink.pattern_store["es_binding"]["name"] = legacy_binding_name
        sink.save(update_fields=["pattern_store"])

    # 模拟 SetLogClusteringConfigResource 浅合并换表，target 中仍残留旧表的 es_binding 引用
    sink.pattern_store = {**sink.pattern_store, "table_id": "2_bklog.foo", "cluster_id": 710101}
    sink.save(update_fields=["pattern_store"])

    configs = prepare_clustering_stores(sink)

    assert configs[1]["metadata"]["name"] == "bklog_foo"
    assert sink.pattern_store["es_binding"]["name"] == "bklog_foo"
    assert models.ESStorageBindingConfig.objects.get(name=legacy_binding_name).table_id == "2_bklog.foo_bar"
    assert models.ESStorageBindingConfig.objects.get(name="bklog_foo").table_id == "2_bklog.foo"


@pytest.mark.parametrize("multi_tenant, expected_biz", [(False, 91), (True, 17)])
def test_pattern_physical_name_follows_declared_table(log_datalink, settings, multi_tenant, expected_biz):
    settings.ENABLE_MULTI_TENANT_MODE = multi_tenant
    settings.DEFAULT_BKDATA_BIZ_ID = 91
    sink = create_clustering_sink(
        bk_biz_id=17,
        binding={**BINDING, "index_id": "42"},
        pattern_store={"table_id": "17_bklog.index_set_42_pattern", "cluster_id": 710101},
    )
    rt, binding = prepare_clustering_stores(sink)
    assert rt["metadata"]["name"] == "bklog_index_set_42_pattern"
    assert rt["spec"]["bizId"] == expected_biz
    # 物理名通过注解指定，与 BKBase 侧业务 ID 无关。
    assert binding["metadata"]["annotations"]["physical_table_name"] == "17_bklog_index_set_42_pattern"
    assert pattern_storage(sink).table_id == "17_bklog.index_set_42_pattern"
    assert pattern_storage(sink).index_set == "17_bklog_index_set_42_pattern"


def test_failed_apply_retries_same_pattern_resources(log_datalink, mocker):
    datalink, _ = log_datalink
    compose(*log_datalink)
    sink = create_clustering_sink()
    mocker.patch.object(datalink, "get_existing_component_config", return_value=None)
    apply = mocker.patch.object(
        datalink, "apply_data_link_with_retry", side_effect=[RuntimeError("apply failed"), None]
    )
    with pytest.raises(RuntimeError, match="apply failed"):
        apply_log_clustering_sink_only(datalink, sink, RAW_SINK)
    payload = copy.deepcopy(apply.call_args.args[0])
    apply_log_clustering_sink_only(datalink, sink, RAW_SINK)
    assert apply.call_args.args[0] == payload
    assert [c["kind"] for c in payload] == ["ResultTable", "ResultTable", "ElasticSearchBinding", "LogClusteringSink"]
    assert payload[-1]["spec"]["clustering"]["result"]["mode"] == "update_original"
    assert set(RESULT_FIELDS) <= {field["field_name"] for field in payload[0]["spec"]["fields"]}
    assert not any(config["kind"] == "Databus" for config in payload)


@pytest.mark.parametrize("mode", ["update_original", "append"])
def test_detached_clustering_does_not_prepare_stores(log_datalink, mode):
    sink = create_clustering_sink(result={"mode": mode})
    compose(*log_datalink)
    sink.refresh_from_db()
    original_cluster = pattern_storage(sink).storage_cluster_id
    sink.attached = False
    sink.save()
    switch_source(710102, timezone.now())
    configs, context = compose(*log_datalink)
    assert not any(c["kind"] == "LogClusteringSink" for c in configs)
    assert not any(c["metadata"]["name"].endswith(("_pattern", "_clustered")) for c in configs)
    databus = next(c for c in configs if c["kind"] == "Databus")
    assert databus["spec"]["sinks"][0]["kind"] == "ElasticSearchBinding"
    assert "preferCluster" not in databus["spec"]
    # 未接入聚类时普通下发不处理聚类资源。
    assert pattern_storage(sink).storage_cluster_id == original_cluster
    assert not context.leftover().get(models.ResultTableConfig)
    assert not context.leftover().get(models.ESStorageBindingConfig)


def test_same_index_in_different_tenants_gets_separate_pattern_table(log_datalink, settings):
    settings.ENABLE_MULTI_TENANT_MODE = True
    first = create_clustering_sink()
    prepare_clustering_stores(first)
    models.ClusterInfo.objects.create(
        bk_tenant_id="other",
        cluster_id=710103,
        cluster_name="other-es",
        cluster_type="elasticsearch",
        domain_name="example.com",
        port=9200,
        is_default_cluster=False,
    )
    models.ESStorage.objects.create(bk_tenant_id="other", table_id=LOG_TABLE_ID, storage_cluster_id=710103)
    other = create_clustering_sink(
        bk_tenant_id="other",
        name="other-sink",
        data_link_name="other-link",
        pattern_store={**PATTERN_TARGET, "cluster_id": 710103},
    )
    configs = prepare_clustering_stores(other)
    assert other.pattern_store["result_table"]["name"] == first.pattern_store["result_table"]["name"]
    assert pattern_storage(other).pk != pattern_storage(first).pk
    assert all(ref["tenant"] == "other" for ref in bkbase_refs(other.pattern_store).values())
    assert configs[1]["spec"]["storage"]["name"] == "other-es"


def test_full_apply_retries_with_clustering_stores(log_datalink, mocker):
    datalink, data_source = log_datalink
    create_clustering_sink()
    mocker.patch.object(datalink, "get_existing_component_config", return_value=None)
    apply = mocker.patch.object(datalink, "apply_data_link_with_retry", side_effect=[RuntimeError("apply failed"), {}])
    with pytest.raises(RuntimeError, match="apply failed"):
        datalink.apply_data_link(bk_biz_id=2, data_source=data_source, table_id=LOG_TABLE_ID)
    datalink.apply_data_link(bk_biz_id=2, data_source=data_source, table_id=LOG_TABLE_ID)
    configs = apply.call_args.args[0]
    sink = next(c for c in configs if c["kind"] == "LogClusteringSink")
    assert sink["spec"]["clustering"]["result"]["mode"] == "update_original"
    assert len([c for c in configs if c["kind"] == "ResultTable"]) == 2
    assert len([c for c in configs if c["kind"] == "ElasticSearchBinding"]) == 2
    databus = next(c for c in configs if c["kind"] == "Databus")
    assert [ref["kind"] for ref in databus["spec"]["sinks"]] == ["LogClusteringSink"]
    assert "preferCluster" not in databus["spec"]
    assert "runtime_cluster" not in sink["spec"]["clustering"]


@pytest.mark.parametrize("mode", ["update_original", "append"])
def test_result_schema_and_normal_query_alias_survive_reapply(log_datalink, mocker, mode):
    models.ESStorage.objects.filter(table_id=LOG_TABLE_ID).update(index_settings="{}", mapping_settings="{}")
    models.ResultTableField.objects.create(
        table_id=LOG_TABLE_ID,
        bk_tenant_id="system",
        field_name="message",
        field_type="string",
        tag="dimension",
        is_config_by_user=True,
    )
    models.ResultTableFieldOption.create_option(
        LOG_TABLE_ID, "message", "es_type", "text", creator="system", bk_tenant_id="system"
    )
    route = "bklog_index_set_schema_test.__default__"
    models.ResultTable.objects.create(
        table_id=route, bk_tenant_id="system", default_storage="elasticsearch", bk_biz_id=2, is_custom_table=True
    )
    models.ESStorage.objects.create(
        table_id=route,
        bk_tenant_id="system",
        origin_table_id=LOG_TABLE_ID,
        source_type="es",
        index_set="source_logs",
        storage_cluster_id=710101,
    )
    for table_id in (LOG_TABLE_ID, route):
        models.ESFieldQueryAliasOption.objects.create(
            table_id=table_id, bk_tenant_id="system", query_alias="body", field_path="message", path_type="text"
        )
    sink = create_clustering_sink(result={"mode": mode})
    publish = mocker.patch.object(SpaceTableIDRedis, "push_table_id_detail")
    for attached in (True, False, True):
        sink.attached = attached
        sink.save(update_fields=["attached"])
        configs, _ = compose(*log_datalink)
        sink.refresh_from_db()
        source_rt = models.ResultTableConfig.objects.get(table_id=LOG_TABLE_ID)
        source_config = next(
            c for c in configs if c["kind"] == "ResultTable" and c["metadata"]["name"] == source_rt.name
        )
        fields = {f["field_name"] for f in source_config["spec"]["fields"]}
        assert (set(RESULT_FIELDS) <= fields) == (mode == "update_original")
        source = models.ESStorage.objects.get(table_id=LOG_TABLE_ID)
        mapping = source.index_body["mappings"]["properties"]
        assert mapping["message"]["type"] == "text"
        if mode == "update_original":
            assert mapping["__log_signature"]["type"] == "keyword"
            assert mapping["__log_cluster_publish_revision"]["type"] == "long"
        else:
            assert "__log_signature" not in mapping
        detail, _ = SpaceTableIDRedis()._compose_log_table_id_detail(bk_tenant_id="system", table_id_list=[route])
        # signature 别名由日志平台随路由下发，metadata 不改业务别名。
        assert detail[route]["field_alias"] == {"body": "message"}
        # 查询路由由日志平台注册和发布，metadata 不重新发布源表路由。
        assert not any(route in call.kwargs.get("table_id_list", []) for call in publish.call_args_list)


def test_pattern_timestamp_added_to_existing_table_and_rotation(log_datalink, mocker):
    sink = create_clustering_sink()
    prepare_clustering_stores(sink)
    storage = pattern_storage(sink)
    # 模拟升级前的登记；只靠新表初始化不能修复这些存量表。
    models.ResultTableField.objects.filter(table_id=storage.table_id, field_name="dtEventTimeStamp").delete()
    models.ResultTableFieldOption.objects.filter(table_id=storage.table_id, field_name="dtEventTimeStamp").delete()
    checked = []

    def prepare_index(self, **kwargs):
        if self.table_id == storage.table_id:
            checked.append(self.index_body["mappings"]["properties"]["dtEventTimeStamp"])
        return True

    mocker.patch.object(models.ESStorage, "update_index_and_aliases", new=prepare_index)
    for _ in range(2):
        configs = prepare_clustering_stores(sink)
        timestamp = next(f for f in configs[0]["spec"]["fields"] if f["field_name"] == "dtEventTimeStamp")
        assert timestamp["field_type"] == "long"
    assert checked == [{"type": "date", "format": "epoch_millis"}] * 2
    assert models.ResultTableField.objects.filter(table_id=storage.table_id, field_name="dtEventTimeStamp").count() == 1
    # 后续轮转重新加载持久化配置仍生成同一时间 mapping。
    reloaded = models.ESStorage.objects.get(pk=storage.pk)
    assert reloaded.index_body["mappings"]["properties"]["dtEventTimeStamp"] == checked[-1]


HOT_KEY = "index.routing.allocation.include.zone"


def tiered_sink():
    policy = {
        "is_enabled": True,
        "hot_attr_name": "zone",
        "hot_attr_value": "fast",
        "warm_attr_name": "zone",
        "warm_attr_value": "slow",
    }
    models.ClusterInfo.objects.filter(cluster_id=PATTERN_TARGET["cluster_id"]).update(
        custom_option=json.dumps({"hot_warm_config": policy})
    )
    models.ESStorage.objects.filter(table_id=LOG_TABLE_ID).update(
        retention=10,
        warm_phase_days=2,
        index_settings=json.dumps({"number_of_shards": 2}),
        warm_phase_settings={
            "allocation_type": "include",
            "allocation_attr_name": "zone",
            "allocation_attr_value": "slow",
        },
    )
    sink = create_clustering_sink(result={"mode": "append"})
    prepare_clustering_stores(sink)
    return sink


def test_only_pattern_disables_warm_phase(log_datalink):
    sink = tiered_sink()
    for _ in range(2):
        pattern = pattern_storage(sink)
        assert (pattern.retention, pattern.warm_phase_days, pattern.warm_phase_settings) == (10, 0, {})
        assert json.loads(pattern.index_settings) == {"number_of_shards": 2, HOT_KEY: "fast"}
        for table in (LOG_TABLE_ID, CLUSTERED_TARGET["table_id"]):
            storage = models.ESStorage.objects.get(table_id=table)
            assert storage.warm_phase_days == 2
            assert storage.warm_phase_settings["allocation_attr_value"] == "slow"
        prepare_clustering_stores(sink)


@pytest.mark.parametrize("mode", ["append", "update_original"])
def test_switch_during_filter_update_and_retry_old_sink(log_datalink, mocker, mode):
    link, ds = log_datalink
    sink = create_clustering_sink(result={"mode": mode})
    prepare_clustering_stores(sink)
    old_store = dict(sink.pattern_store)
    if mode == "update_original":
        route = f"bklog_index_set_{BINDING['index_id']}_clustered.__default__"
        models.ESStorage.objects.create(
            bk_tenant_id=sink.bk_tenant_id, table_id=route, origin_table_id=LOG_TABLE_ID, storage_cluster_id=710101
        )
    sink.binding = {**sink.binding, "config_revision": 2}
    sink.save(update_fields=["binding"])
    remote = sink.compose_config(raw_sink=RAW_SINK)
    remote["spec"]["clustering"]["binding"]["config_revision"] = 1
    remote["status"] = {"phase": "Updating"}
    mocker.patch.object(
        link,
        "get_existing_component_config",
        side_effect=lambda kind, *args, **kwargs: remote if kind == sink.kind else None,
    )
    apply = mocker.patch.object(link, "apply_data_link_with_retry")
    switch_source(710102, timezone.now())
    link.apply_data_link(bk_biz_id=2, data_source=ds, table_id=LOG_TABLE_ID)
    sink.refresh_from_db()
    assert sink.pattern_store["cluster_id"] == 710102
    assert sink.pattern_store["es_binding"] == old_store["es_binding"]
    if mode == "append":
        assert sink.result["cluster_id"] == 710102
    if mode == "update_original":
        assert models.ESStorage.objects.get(table_id=route).storage_cluster_id == 710102
    sink.pattern_store = old_store
    apply_log_clustering_sink_only(link, sink, RAW_SINK)
    assert apply.call_count == 2
    for call in apply.call_args_list:
        configs = call.args[0]
        bindings = [c for c in configs if c["kind"] == "ElasticSearchBinding"]
        assert bindings and all(c["spec"]["storage"]["name"] == "pattern-test-710102" for c in bindings)
        applied = next(c for c in configs if c["kind"] == sink.kind)
        assert applied["spec"]["clustering"]["binding"]["config_revision"] == 2
    assert pattern_storage(sink).storage_cluster_id == 710102


@pytest.mark.parametrize(
    "version, supported",
    [
        (None, False),
        ("", False),
        ("unknown", False),
        ("9.x", False),
        ("7.17.1", False),
        ("8.15.2", False),
        ("8.16", True),
        ("8.16.0", True),
        ("9.0", True),
    ],
)
def test_derived_settings_follow_es_version(log_datalink, version, supported):
    sink = create_clustering_sink(result={"mode": "append"})
    options = {"index.mapping.ignore_above": 256, "index": {"mapping": {"ignore_above": 256}, "refresh_interval": "5s"}}
    models.ESStorage.objects.filter(table_id=LOG_TABLE_ID).update(index_settings=json.dumps(options))
    models.ClusterInfo.objects.filter(cluster_id=710101).update(version=version)
    prepare_clustering_stores(sink)
    for target in (sink.pattern_store, sink.result):
        inherited = json.loads(models.ESStorage.objects.get(table_id=target["table_id"]).index_settings)
        assert ("index.mapping.ignore_above" in inherited) == supported
        assert inherited["index"] == (options["index"] if supported else {"refresh_interval": "5s"})
    assert json.loads(models.ESStorage.objects.get(table_id=LOG_TABLE_ID).index_settings) == options


@pytest.mark.parametrize("change", ["storage", "filter", "detach"])
def test_bkbase_retry_checks_latest_sink_and_storage(log_datalink, mocker, change):
    link, _ = log_datalink
    sink = create_clustering_sink(result={"mode": "append"})
    configs = prepare_clustering_stores(sink) + [sink.compose_config(RAW_SINK)]
    submit = mocker.patch(
        "metadata.models.data_link.data_link.api.bkdata.apply_data_link", side_effect=[TimeoutError(), {}]
    )

    def during_backoff(_):
        if change == "storage":
            switch_source(710102, timezone.now())
        elif change == "filter":
            sink.binding = {**sink.binding, "log_filter": {"op": "or"}}
            sink.save(update_fields=["binding"])
        else:
            sink.attached = False
            sink.save(update_fields=["attached"])

    sleep = mocker.patch.object(link.apply_data_link_with_retry.retry, "sleep", side_effect=during_backoff)
    with pytest.raises(StaleClusteringConfig):
        link.apply_data_link_with_retry(configs)
    sleep.assert_called_once()
    submit.assert_called_once()
    if change == "storage":
        # 外层重新组装后提交到新集群。
        mocker.patch.object(link, "get_existing_component_config", return_value=None)
        apply_log_clustering_sink_only(link, sink, RAW_SINK)
        assert submit.call_count == 2
        bindings = [c for c in submit.call_args.kwargs["config"] if c["kind"] == "ElasticSearchBinding"]
        assert len(bindings) == 2
        assert all(b["spec"]["storage"]["name"] == "pattern-test-710102" for b in bindings)


@pytest.fixture
def active_clustering_link(log_datalink, mocker):
    link, ds = log_datalink
    ds.created_from = DataIdCreatedFromSystem.BKDATA.value
    ds.save(update_fields=["created_from"])
    models.DataSourceResultTable.objects.create(
        bk_tenant_id="system", table_id=LOG_TABLE_ID, bk_data_id=ds.bk_data_id, creator="test"
    )
    models.ResultTableOption.objects.filter(table_id=LOG_TABLE_ID).update(value_type=models.ResultTableOption.TYPE_DICT)
    models.ResultTableOption.objects.create(
        bk_tenant_id="system",
        table_id=LOG_TABLE_ID,
        name=models.ResultTableOption.OPTION_ENABLE_V4_LOG_DATA_LINK,
        value="true",
        value_type=models.ResultTableOption.TYPE_BOOL,
        creator="test",
    )
    link.table_ids = [LOG_TABLE_ID]
    link.bk_data_id = ds.bk_data_id
    link.save()
    sink = create_clustering_sink()
    mocker.patch("metadata.task.datalink.find_registered_bkdata_data_id_name", return_value="registered")
    mocker.patch.object(models.DataLink, "get_existing_component_config", return_value=None)
    submit = mocker.patch("metadata.models.data_link.data_link.api.bkdata.apply_data_link", return_value={})
    apply_log_datalink("system", LOG_TABLE_ID)
    sink.refresh_from_db()
    submit.reset_mock()
    return sink, submit


@pytest.mark.django_db(databases="__all__", transaction=True)
def test_source_refresh_does_not_wait_for_derived_routes(active_clustering_link, mocker, settings, route_locks):
    settings.ENABLE_BMW_ROUTE_REFRESH = True
    sink, submit = active_clustering_link
    route = f"bklog_index_set_{BINDING['index_id']}_pattern.__default__"
    clustered = f"bklog_index_set_{BINDING['index_id']}_clustered.__default__"
    ordinary = "demo_search.__default__"
    for table_id, origin in [
        (route, sink.pattern_store["table_id"]),
        (clustered, LOG_TABLE_ID),
        (ordinary, LOG_TABLE_ID),
    ]:
        models.ResultTable.objects.create(
            table_id=table_id, bk_tenant_id="system", default_storage="elasticsearch", is_custom_table=True
        )
        models.ESStorage.objects.create(
            bk_tenant_id="system", table_id=table_id, origin_table_id=origin, storage_cluster_id=710101
        )
    models.ClusterInfo.objects.create(
        bk_tenant_id="system",
        cluster_id=710102,
        cluster_name="pattern-test-710102",
        cluster_type=models.ClusterInfo.TYPE_ES,
        domain_name="example.com",
        port=9200,
        is_default_cluster=False,
    )
    mocker.patch("metadata.models.space.utils.get_space_by_table_id", return_value={})
    mocker.patch.object(ModifyResultTableResource, "_notify_bkdata_if_needed")

    publish = mocker.patch("metadata.models.space.space_table_id_redis.api.bmw.refresh_result_table_route")
    enqueue = mocker.patch.object(publish_clustering_routes_for_sink, "apply_async")
    ModifyResultTableResource().request(
        bk_tenant_id="system",
        table_id=LOG_TABLE_ID,
        operator="test",
        external_storage={models.ClusterInfo.TYPE_ES: {"storage_cluster_id": 710102}},
    )
    submit.assert_called_once()
    assert models.ESStorage.objects.get(table_id=route).storage_cluster_id == 710102
    publish.assert_called_once_with(bk_tenant_id="system", table_ids=[LOG_TABLE_ID, ordinary], is_publish=True)
    enqueue.assert_called_once_with(args=("system", sink.pk), retry=False)
    publish.reset_mock()
    publish_clustering_routes_for_sink(*enqueue.call_args.kwargs["args"])
    publish.assert_called_once_with(
        bk_tenant_id="system", table_ids=sorted([route, clustered]), is_publish=True
    )
    assert len(route_locks.call_args_list) == 2
    assert all(
        call.args[0].endswith(f":system:{table_id}")
        for call, table_id in zip(route_locks.call_args_list, sorted([route, clustered]))
    )
    sink.refresh_from_db()
    assert sink.route_sync_pending is False


@pytest.fixture
def route_locks(mocker):
    from threading import Lock

    locks = {}

    def make_lock(name, **kwargs):
        lock = locks.setdefault(name, Lock())
        return mocker.Mock(acquire=lock.acquire, release=lock.release)

    factory = mocker.patch("alarm_backends.core.lock.service_lock.Cache").return_value.lock
    factory.side_effect = make_lock
    return factory


def test_clustering_route_empty_task_never_triggers_full_refresh(mocker):
    push = mocker.patch.object(SpaceTableIDRedis, "push_table_id_detail")
    retry_clustering_routes("system", [])
    push.assert_not_called()


@pytest.mark.parametrize("failure", ["hmset_to_redis", "publish"])
def test_clustering_route_redis_failure_retries(failure, route_locks, mocker, settings):
    from metadata.utils.redis_tools import RedisTools

    settings.ENABLE_BMW_ROUTE_REFRESH = False
    route = "bklog_index_set_42_pattern.__default__"
    mocker.patch.object(SpaceTableIDRedis, "_compose_metric_table_id_detail", return_value={})
    mocker.patch.object(
        SpaceTableIDRedis, "_compose_log_table_id_detail", return_value=({route: {"storage_id": 1}}, {route})
    )
    for method in ("hmset_to_redis", "publish"):
        mocker.patch.object(
            RedisTools, method, side_effect=ConnectionError("redis unavailable") if method == failure else None
        )
    retry = mocker.patch.object(retry_clustering_routes, "retry", side_effect=ConnectionError("retry scheduled"))
    with pytest.raises(ConnectionError, match="retry scheduled"):
        retry_clustering_routes.run("system", [route])
    assert str(retry.call_args.kwargs["exc"]) == "redis unavailable"


def test_clustering_route_alias_read_failure_preserves_redis(log_datalink, route_locks, mocker, settings):
    from django.db import DatabaseError

    from metadata.utils.redis_tools import RedisTools

    settings.ENABLE_BMW_ROUTE_REFRESH = False
    route = "bklog_index_set_42_clustered.__default__"
    models.ResultTable.objects.create(
        bk_tenant_id="system", table_id=route, default_storage=models.ClusterInfo.TYPE_ES, is_custom_table=True
    )
    models.ESStorage.objects.create(
        bk_tenant_id="system",
        table_id=route,
        origin_table_id=LOG_TABLE_ID,
        storage_cluster_id=710101,
        source_type="log",
        index_set="demo",
    )
    mocker.patch.object(SpaceTableIDRedis, "_compose_metric_table_id_detail", return_value={})
    write = mocker.patch.object(RedisTools, "hmset_to_redis")
    notify = mocker.patch.object(RedisTools, "publish")
    retry = mocker.patch.object(retry_clustering_routes, "retry", side_effect=RuntimeError("retry scheduled"))
    failure = DatabaseError("alias query failed")
    query = mocker.patch.object(models.ESFieldQueryAliasOption.objects, "filter", side_effect=failure)
    with pytest.raises(RuntimeError, match="retry scheduled"):
        retry_clustering_routes.run("system", [route])
    assert retry.call_args.kwargs["exc"] is failure
    write.assert_not_called()
    notify.assert_not_called()

    # 普通刷新保持原有容错，查询失败仍允许空映射。
    SpaceTableIDRedis().push_table_id_detail(bk_tenant_id="system", table_id_list=[route])
    write.assert_called_once()
    mocker.stop(query)
    write.reset_mock()
    # 查询成功且没有别名是正常状态，允许清空已有映射。
    retry_clustering_routes.run("system", [route])
    write.assert_called_once()
    assert json.loads(next(iter(write.call_args.args[1].values())))["field_alias"] == {}
    notify.assert_called_once()

    models.ESFieldQueryAliasOption.objects.create(
        bk_tenant_id="system",
        table_id=route,
        query_alias="signature",
        field_path="__log_signature",
        path_type="keyword",
    )
    retry_clustering_routes.run("system", [route])
    assert json.loads(next(iter(write.call_args.args[1].values())))["field_alias"] == {"signature": "__log_signature"}


def test_clustering_route_lost_lease_skips_redis_write(mocker, settings):
    from contextlib import nullcontext

    from core.errors.alarm_backends import CronLeaseLost
    from metadata.utils.redis_tools import RedisTools

    settings.ENABLE_BMW_ROUTE_REFRESH = False
    route = "bklog_index_set_42_pattern.__default__"
    check = mocker.Mock(side_effect=CronLeaseLost())
    mocker.patch("alarm_backends.core.lock.service_lock.renewing_share_lock", return_value=nullcontext(check))
    mocker.patch.object(SpaceTableIDRedis, "_compose_metric_table_id_detail", return_value={})
    compose = mocker.patch.object(
        SpaceTableIDRedis, "_compose_log_table_id_detail", return_value=({route: {"storage_id": 1}}, {route})
    )
    write = mocker.patch.object(RedisTools, "hmset_to_redis")
    with pytest.raises(CronLeaseLost):
        SpaceTableIDRedis().push_clustering_routes("system", [route])
    compose.assert_called_once()
    write.assert_not_called()


def test_concurrent_clustering_route_refresh_rereads_after_contention(route_locks, mocker, settings):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from core.errors.alarm_backends import LockError
    from metadata.utils.redis_tools import RedisTools

    settings.ENABLE_BMW_ROUTE_REFRESH = False
    route = "bklog_index_set_42_pattern.__default__"
    cluster = 1
    writes = []
    reading = Event()
    resume = Event()

    def compose_route(**kwargs):
        snapshot = cluster
        if snapshot == 1:
            reading.set()
            assert resume.wait(5)
        return {route: {"storage_id": snapshot}}, {route}

    mocker.patch.object(SpaceTableIDRedis, "_compose_metric_table_id_detail", return_value={})
    compose = mocker.patch.object(SpaceTableIDRedis, "_compose_log_table_id_detail", side_effect=compose_route)
    mocker.patch.object(
        RedisTools,
        "hmset_to_redis",
        side_effect=lambda _, values: writes.append(json.loads(values[route])["storage_id"]),
    )
    mocker.patch.object(RedisTools, "publish")
    retry = mocker.patch.object(retry_clustering_routes, "retry", side_effect=RuntimeError("retry scheduled"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(retry_clustering_routes.run, "system", [route])
        try:
            assert reading.wait(5)
            cluster = 2
            with pytest.raises(RuntimeError, match="retry scheduled"):
                retry_clustering_routes.run("system", [route])
            assert isinstance(retry.call_args.kwargs["exc"], LockError)
            compose.assert_called_once()
        finally:
            resume.set()
        first.result(timeout=5)

    cluster = 3
    retry_clustering_routes.run("system", [route])
    assert writes == [1, 3]


@pytest.mark.django_db(databases="__all__", transaction=True)
@pytest.mark.parametrize("reattach", [False, True])
def test_detach_retry_cannot_restore_old_binding(active_clustering_link, mocker, reattach):
    sink, submit = active_clustering_link
    submit.side_effect = [TimeoutError(), {}, {}]

    def during_backoff(_):
        from django.db import transaction

        if reattach:
            OperateLogClusteringResource().request(bk_tenant_id="system", table_id=LOG_TABLE_ID, action="attach")
        else:
            with transaction.atomic(using=config.DATABASE_CONNECTION_NAME):
                switch_source(710102, timezone.now())
                apply_log_datalink("system", LOG_TABLE_ID)

    mocker.patch.object(models.DataLink.apply_data_link_with_retry.retry, "sleep", side_effect=during_backoff)
    with pytest.raises(StaleClusteringConfig, match="attachment changed" if reattach else "source ES cluster changed"):
        OperateLogClusteringResource().request(bk_tenant_id="system", table_id=LOG_TABLE_ID, action="detach")
    sink.refresh_from_db()
    assert sink.attached == reattach
    assert submit.call_count == 2
    if reattach:
        assert any(c["kind"] == sink.kind for c in submit.call_args.kwargs["config"])
        return
    assert [
        c["spec"]["storage"]["name"]
        for call in submit.call_args_list
        for c in call.kwargs["config"]
        if c["kind"] == "ElasticSearchBinding"
    ] == ["es_clustering_demo", "pattern-test-710102"]


@pytest.mark.django_db(databases="__all__", transaction=True)
@pytest.mark.parametrize(
    "operation,repeatable_read",
    [("sink_only", False), ("sink_only", True), ("full", False), ("full", True), ("route", False), ("route", True)],
)
def test_clustering_waits_for_source_switch(active_clustering_link, mocker, operation, repeatable_read, route_locks):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from django.db import connections, transaction

    db = config.DATABASE_CONNECTION_NAME
    if not connections[db].features.has_select_for_update:
        pytest.skip("requires row locks")
    if repeatable_read and connections[db].vendor != "mysql":
        pytest.skip("requires MySQL isolation levels")
    sink, submit = active_clustering_link
    link = models.DataLink.objects.get(data_link_name=sink.data_link_name)
    routes = {
        f"bklog_index_set_{BINDING['index_id']}_pattern.__default__": PATTERN_TARGET["table_id"],
        f"bklog_index_set_{BINDING['index_id']}_clustered.__default__": LOG_TABLE_ID,
    }
    if operation == "route":
        models.Space.objects.create(
            bk_tenant_id="system", space_type_id="bkcc", space_id="2", space_code="demo", space_name="demo"
        )
        mocker.patch("metadata.resources.log_datalink.get_request_tenant_id", return_value="system")
        mocker.patch.object(SpaceTableIDRedis, "push_space_table_ids")
        mocker.patch.object(SpaceTableIDRedis, "push_table_id_detail")
        mocker.patch.object(SpaceTableIDRedis, "push_data_label_table_ids")

    waiting = Event()
    target = models.LogClusteringSinkConfig if operation == "route" else models.ResultTable

    def observe_lock(execute, sql, params, many, context):
        if "FOR UPDATE" in sql and connections[db].ops.quote_name(target._meta.db_table) in sql:
            waiting.set()
        return execute(sql, params, many, context)

    def update():
        try:
            if repeatable_read:
                with connections[db].cursor() as cursor:
                    cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            with connections[db].execute_wrapper(observe_lock):
                if operation == "route":
                    BulkCreateOrUpdateLogRouter().request(
                        bk_tenant_id="system",
                        space_type="bkcc",
                        space_id="2",
                        data_label="",
                        table_info=[
                            {
                                "table_id": route,
                                "origin_table_id": origin,
                                "source_type": "log",
                                "index_set": "demo",
                                "follow_origin_storage": True,
                            }
                            for route, origin in routes.items()
                        ],
                    )
                elif operation == "full":
                    apply_log_datalink("system", LOG_TABLE_ID)
                else:
                    apply_log_clustering_sink_only(link, sink, RAW_SINK)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(using=db):
            # 模拟 ResultTable.modify 在申请 DataLink 前已经持有原表和回写字段的锁。
            models.ResultTable.objects.select_for_update().get(table_id=LOG_TABLE_ID)
            models.ResultTableField.objects.select_for_update().get(table_id=LOG_TABLE_ID, field_name="__log_signature")
            switch_source(710102, timezone.now())
            if operation == "route":
                # 切群尚未提交，首次注册路由需要等待 Sink 行锁。
                models.LogClusteringSinkConfig.objects.select_for_update().get(pk=sink.pk)
            pending = pool.submit(update)
            assert waiting.wait(timeout=10)
            models.DataLink.objects.select_for_update().get(pk=link.pk)
            apply_log_datalink("system", LOG_TABLE_ID)
        pending.result(timeout=15)

    assert pattern_storage(sink).storage_cluster_id == 710102
    assert models.BkBaseResultTable.objects.get(monitor_table_id=LOG_TABLE_ID).storage_cluster_id == 710102
    if operation == "route":
        for route in routes:
            assert models.ESStorage.objects.get(table_id=route).storage_cluster_id == 710102
        return
    assert submit.call_count == 2
    for call in submit.call_args_list:
        bindings = [c for c in call.kwargs["config"] if c["kind"] == "ElasticSearchBinding"]
        assert bindings and all(c["spec"]["storage"]["name"] == "pattern-test-710102" for c in bindings)


@pytest.mark.django_db(databases="__all__", transaction=True)
def test_sink_only_retry_releases_transaction_during_backoff(log_datalink, mocker):
    from django.db import connections

    link, _ = log_datalink
    sink = create_clustering_sink(result={"mode": "append"})
    mocker.patch.object(link, "get_existing_component_config", return_value=None)
    submit = mocker.patch(
        "metadata.models.data_link.data_link.api.bkdata.apply_data_link", side_effect=[TimeoutError(), {}]
    )
    backoff_transactions = []

    def during_backoff(_):
        backoff_transactions.append(connections[config.DATABASE_CONNECTION_NAME].in_atomic_block)

    mocker.patch.object(link.apply_data_link_with_retry.retry, "sleep", side_effect=during_backoff)
    apply_log_clustering_sink_only(link, sink, RAW_SINK)
    assert backoff_transactions == [False]
    assert submit.call_count == 2
    assert submit.call_args_list[0] == submit.call_args_list[1]

"""从零构造模型记录；迁移/注册/组装/回填均走真实代码，仅替换外部 I/O。"""

import importlib
import json
from copy import deepcopy
from io import StringIO

import pytest
from django.core.management.base import CommandError

from core.drf_resource import api
from metadata import models
from metadata.models.data_link import MetricDorisPipeline
from metadata.models.data_link.constants import DataLinkKind
from metadata.management.commands.upgrade_v4 import Command
from metadata.service.metric_doris_reconcile import reconcile_pipeline
from metadata.service.upgrade_v4 import common, events, metrics, migration, plugins, prerequisites, routes, uptimecheck
from metadata.task import datalink

inventory = importlib.import_module("metadata.service.upgrade_v4.inventory").inventory
verification = importlib.import_module("metadata.service.upgrade_v4.verification")
pytestmark = pytest.mark.django_db(databases="__all__", transaction=True)


@pytest.fixture(autouse=True)
def settings_and_io(settings, mocker):
    settings.ENABLE_MULTI_TENANT_MODE = False
    settings.ENABLE_V2_VM_DATA_LINK = True
    settings.DEFAULT_BKDATA_BIZ_ID = 2
    configs = {}

    def apply(**kwargs):
        for config in kwargs["config"]:
            configs[
                (
                    DataLinkKind.get_choice_value(config["kind"]),
                    config["metadata"]["namespace"],
                    config["metadata"]["name"],
                )
            ] = deepcopy(config)
        return {}

    def get(**kwargs):
        config = configs.get((kwargs["kind"], kwargs["namespace"], kwargs["name"]))
        return {**deepcopy(config), "status": {"phase": "Ok"}} if config else None

    mocker.patch.object(api.bkdata, "apply_data_link", side_effect=apply)
    mocker.patch.object(api.bkdata, "get_data_link", side_effect=get)
    mocker.patch.object(api.bkdata, "delete_data_link", return_value={})
    mocker.patch.object(models.DataSource, "delete_consul_config")
    return configs


@pytest.fixture
def records():
    kafka = models.ClusterInfo.objects.create(
        cluster_name="synthetic_kafka",
        cluster_type="kafka",
        domain_name="localhost",
        port=9092,
        is_default_cluster=False,
    )
    vm = models.ClusterInfo.objects.create(
        cluster_name="synthetic_vm",
        cluster_type=models.ClusterInfo.TYPE_VM,
        domain_name="localhost",
        port=80,
        is_default_cluster=True,
    )
    es = models.ClusterInfo.objects.create(
        cluster_name="synthetic_es",
        cluster_type=models.ClusterInfo.TYPE_ES,
        domain_name="localhost",
        port=9200,
        is_default_cluster=False,
    )
    models.Label.objects.get_or_create(
        label_id="other", defaults={"label_name": "Other", "label_type": models.Label.LABEL_TYPE_RESULT_TABLE}
    )

    def create(
        data_id=701, name="synthetic_source", etl="bk_standard_v2_time_series", storage="influxdb", table_id=None
    ):
        topic = models.KafkaTopicInfo.objects.create(bk_data_id=data_id, topic=f"synthetic_{data_id}", partition=1)
        source = models.DataSource.objects.create(
            bk_data_id=data_id,
            data_name=name,
            etl_config=etl,
            mq_cluster_id=kafka.pk,
            mq_config_id=topic.pk,
            created_from="bkgse",
            is_enable=True,
            is_custom_source=True,
        )
        table = models.ResultTable.objects.create(
            table_id=table_id or f"{name}.sample",
            bk_biz_id=2,
            table_name_zh="Synthetic",
            default_storage=storage,
            is_enable=True,
            is_custom_table=True,
            label="other",
            creator="system",
        )
        models.DataSourceResultTable.objects.create(bk_data_id=data_id, table_id=table.table_id, creator="system")
        if storage == models.ClusterInfo.TYPE_ES:
            models.ESStorage.objects.create(
                table_id=table.table_id, storage_cluster_id=es.pk, date_format="%Y%m%d", slice_size=10, retention=7
            )
        return source, table

    return create, vm


def invoke(*args):
    command = Command(stdout=StringIO())
    options = vars(command.create_parser("manage.py", "upgrade_v4").parse_args(args))
    command.handle(**options)
    return json.loads(command.stdout.getvalue())


@pytest.mark.parametrize(
    "entry",
    [
        lambda: prerequisites.prepare_storage(),
        lambda: prerequisites.register_kafka_to_gse([1]),
        lambda: prerequisites.register_clusters([1]),
        lambda: routes.refresh_routes(table_ids=["synthetic.table"]),
        lambda: migration.migrate_apm_trace(701),
        lambda: metrics.sync_metric_metadata([701]),
    ],
)
def test_multitenant_direct_writers_rejected(settings, entry):
    settings.ENABLE_MULTI_TENANT_MODE = True
    with pytest.raises(ValueError, match="单租户"):
        entry()
    assert not models.DataLink.objects.exists()
    api.bkdata.apply_data_link.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [
        ("prepare-storage",),
        ("sync-metrics", "--data-ids", "701"),
        ("storage-status",),
        ("register-kafka", "--storage-cluster-ids", "1"),
        ("register-clusters", "--storage-cluster-ids", "1"),
        ("routes", "--table-ids", "synthetic.table", "--mode", "rt"),
        ("prepare", "host", "--vm-cluster-name", "synthetic_vm"),
        ("finalize", "--data-ids", "701"),
        ("switch-uptime", "--task-ids", "1"),
        ("deploy-uptime", "--task-ids", "1"),
        ("migrate", "--from-inventory", "unused", "--all", "--output", "/dev/null"),
    ],
)
def test_multitenant_cli_rejected(settings, args):
    settings.ENABLE_MULTI_TENANT_MODE = True
    with pytest.raises(CommandError):
        invoke(*args)
    api.bkdata.apply_data_link.assert_not_called()


@pytest.mark.parametrize("case", ["disabled", "log", "no_link", "no_dataid", "excluded", "blocked"])
def test_finalize_rejects_wrong_scope(records, case):
    source, table = records[0](name="bklog_synthetic" if case == "log" else "synthetic_source")
    if case == "blocked":
        common.set_option(table.table_id, "graph_relation_v4_data_link", {})
        assert inventory([source.pk])["items"][0]["state"] == "blocked"
    if case == "disabled":
        source.is_enable = False
        source.save(update_fields=["is_enable"])
    if case == "excluded":
        source.etl_config = "bk_component_mysql"
        source.save(update_fields=["etl_config"])
    if case != "no_link":
        models.DataLink.objects.create(
            data_link_name="synthetic_link", bk_data_id=source.pk, table_ids=[table.table_id]
        )
    if case != "no_dataid":
        source.register_to_bkbase(2, update_created_from=False)
    with pytest.raises(ValueError):
        common.finalize_transfer([source.pk])
    source.refresh_from_db()
    assert source.created_from == "bkgse"
    models.DataSource.delete_consul_config.assert_not_called()


def test_finalize_pending_default_and_explicit_skip_retry(records):
    source, table = records[0]()
    source.register_to_bkbase(2, update_created_from=False)
    models.DataLink.objects.create(data_link_name="synthetic_link", bk_data_id=source.pk, table_ids=[table.table_id])
    with pytest.raises(CommandError):
        invoke("finalize", "--data-ids", str(source.pk))
    models.DataSource.delete_consul_config.assert_not_called()
    models.DataSource.delete_consul_config.side_effect = [RuntimeError("synthetic I/O interruption"), None]
    with pytest.raises(CommandError):
        invoke("finalize", "--data-ids", str(source.pk), "--skip-status-check")
    source.refresh_from_db()
    assert source.created_from == "bkdata"
    assert invoke("finalize", "--data-ids", str(source.pk), "--skip-status-check")["success"]


def test_registration_retry_uses_committed_identity(records):
    source, _ = records[0]()
    api.bkdata.apply_data_link.side_effect = [RuntimeError("synthetic I/O interruption"), {}]
    with pytest.raises(RuntimeError):
        source.register_to_bkbase(2, update_created_from=False)
    name = models.DataIdConfig.objects.get(bk_data_id=source.pk).name
    source.register_to_bkbase(2, update_created_from=False)
    assert models.DataIdConfig.objects.get(bk_data_id=source.pk).name == name
    source.refresh_from_db()
    assert source.created_from == "bkgse"


def test_legacy_not_disabled_by_all_and_excluded_checked_first(records, tmp_path):
    source, _ = records[0](etl="bk_component_mysql")
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"step": "inventory", **inventory([source.pk])}))
    with pytest.raises(CommandError):
        invoke("migrate", "--from-inventory", str(path), "--output", str(tmp_path / "out.json"))
    report = invoke("migrate", "--all", "--from-inventory", str(path), "--output", str(tmp_path / "out.json"))
    assert report["results"][0]["skipped"]
    models.DataSource.delete_consul_config.assert_not_called()
    item = inventory([source.pk])["items"][0]
    item.update(state="excluded", reasons=["excluded"])
    assert migration.migrate_item(item, None, include_legacy=True)["skipped"]
    assert invoke(
        "migrate", "--scenes", "legacy-component", "--from-inventory", str(path), "--output", str(tmp_path / "out.json")
    )["success"]
    source.refresh_from_db()
    assert not source.is_enable


@pytest.mark.parametrize("case", ["cmdb", "deleted_group", "disabled_group", "wrong_group", "empty"])
def test_plugin_precheck_rejects_before_writing(records, case):
    name = "exporter_synthetic"
    source, table = records[0](name=name, etl="bk_exporter", table_id=f"{name}.sample_cmdb" if case == "cmdb" else None)
    if case == "empty":
        models.DataSourceResultTable.objects.filter(bk_data_id=source.pk).delete()
        table.delete()
    if case.endswith("group"):
        models.TimeSeriesGroup.objects.create(
            bk_data_id=source.pk,
            bk_biz_id=2,
            table_id="wrong.table" if case == "wrong_group" else f"{name}.__default__",
            time_series_group_name="synthetic",
            is_delete=case == "deleted_group",
            is_enable=case != "disabled_group",
        )
    with pytest.raises(ValueError):
        plugins.prepare_plugin(source.pk, vm_cluster_name=records[1].cluster_name)
    assert not models.DataLink.objects.exists()
    assert not models.ResultTable.objects.filter(table_id=f"{name}.__default__").exists()


@pytest.mark.parametrize("public", [False, True])
def test_plugin_real_migration_options_and_retry(records, public):
    source, table = records[0](name="exporter_synthetic", etl="bk_exporter")
    models.ResultTableField.objects.create(
        table_id=table.table_id,
        field_name="value",
        field_type="double",
        tag="metric",
        creator="system",
        is_config_by_user=True,
    )
    if public:
        table.bk_biz_id = 0
        table.save(update_fields=["bk_biz_id"])
    models.SpaceDataSource.objects.create(space_type_id="bkcc", space_id="2", bk_data_id=source.pk)
    remote_apply = api.bkdata.apply_data_link.side_effect
    api.bkdata.apply_data_link.side_effect = RuntimeError("synthetic interruption after group preparation")
    failed = plugins.migrate_plugins([source.pk], vm_cluster_name=records[1].cluster_name, route_refresh="none")
    assert not failed["results"][0]["success"]
    group_id = models.TimeSeriesGroup.objects.get(bk_data_id=source.pk).pk
    api.bkdata.apply_data_link.side_effect = remote_apply
    for _ in range(2):
        report = plugins.migrate_plugins([source.pk], vm_cluster_name=records[1].cluster_name, route_refresh="none")
        assert report["results"][0]["success"], report
        assert report["results"][0]["spaces"] == [("bkcc", "2")]
    default = f"{source.data_name}.__default__"
    assert models.ResultTableOption.objects.get(
        table_id=default, name=models.ResultTableOption.OPTION_CMDB_LEVEL_CONFIG
    ).get_value() == ["bk_set_id", "bk_module_id"]
    assert models.DataSourceOption.objects.get(bk_data_id=source.pk, name="is_split_measurement").get_value() is True
    assert models.TimeSeriesGroup.objects.get(bk_data_id=source.pk).is_split_measurement
    assert models.TimeSeriesGroup.objects.get(bk_data_id=source.pk).pk == group_id
    assert models.AccessVMRecord.objects.filter(result_table_id=default).count() == 1
    assert models.DataLink.objects.filter(bk_data_id=source.pk).count() == 1
    assert models.ResultTable.objects.filter(table_id=table.table_id).exists()


@pytest.mark.parametrize("shared", [False, True])
def test_apm_es_without_vm_and_preserves_config(records, shared):
    from apm.models import TraceDataSource
    from apm.models.shared_datasource import SharedTraceDataSource

    source, table = records[0](
        name="bkapm_shared_trace_synthetic" if shared else "2_bkapm.trace_synthetic",
        etl="bk_flat_batch",
        storage=models.ClusterInfo.TYPE_ES,
    )
    models.ClusterInfo.objects.filter(pk=records[1].pk).delete()
    if shared:
        trace = SharedTraceDataSource.objects.create(
            bk_data_id=source.pk, is_enabled=True, bkdata_datalink_config={"keep": "synthetic"}
        )
    else:
        trace = TraceDataSource.objects.create(
            bk_data_id=source.pk, bk_biz_id=2, app_name="synthetic", bkdata_datalink_config={"keep": "synthetic"}
        )
    for _ in range(2):
        item = inventory([source.pk])["items"][0]
        assert item["state"] == "pending" and item["target_storage"]["type"] == "existing-es"
        report = migration.migrate_items([item])
        assert report["success"], report
    trace.refresh_from_db()
    assert trace.bkdata_datalink_config == {"keep": "synthetic", "version": 4}
    assert models.DataLink.objects.filter(bk_data_id=source.pk).count() == 1
    table.is_enable = False
    table.save(update_fields=["is_enable"])
    assert migration.migrate_apm_trace(source.pk)["skipped"]
    source.is_enable = False
    source.save(update_fields=["is_enable"])
    assert migration.migrate_apm_trace(source.pk)["skipped"]


def test_missing_topic_and_event_without_active_table(records):
    source, table = records[0](etl="bk_standard_v2_event", storage=models.ClusterInfo.TYPE_ES)
    models.KafkaTopicInfo.objects.all().delete()
    assert prerequisites.check_data_sources([source.pk])[0]["topic_config_missing"]
    assert events.migrate_event(source.pk)["skipped"]
    api.bkdata.apply_data_link.assert_not_called()


def test_empty_prepare_and_routes_fail():
    for args in [("prepare", "custom-event", "--data-ids", "999"), ("routes", "--mode", "rt")]:
        with pytest.raises(CommandError):
            invoke(*args)


@pytest.mark.parametrize("since", [10**15])
def test_invalid_verification_window(since):
    with pytest.raises(ValueError, match="时间窗"):
        verification.inspect_items([], since=since)


@pytest.mark.parametrize(
    "result,state",
    [({}, "not_checked"), ({"outputs": []}, "no_targets"), ({"kafka": {"state": "future_time"}}, "input_time_invalid")],
)
def test_empty_checks_never_report_verified(result, state):
    report = verification.assess(result)
    assert not report["success"] and report["state"] == state


@pytest.mark.parametrize("event", [False, True])
def test_bkdata_owner_without_v4_registration_is_registered(records, event):
    from apm.models import TraceDataSource

    source, table = records[0](
        etl="bk_standard_v2_event" if event else "bk_flat_batch", storage=models.ClusterInfo.TYPE_ES
    )
    source.created_from = "bkdata"
    source.save(update_fields=["created_from"])
    if event:
        common.set_option(table.table_id, models.ResultTableOption.OPTION_ES_DOCUMENT_ID, ["event_id"])
        common.set_option(table.table_id, models.ResultTableOption.OPTION_ENABLE_V4_EVENT_GROUP_DATA_LINK, True)

        def operation():
            datalink.apply_event_group_datalink("system", table.table_id, finalize=False, refresh_route=False)
    else:
        common.set_option(table.table_id, models.ResultTableOption.OPTION_ENABLE_V4_LOG_DATA_LINK, True)
        common.set_option(
            table.table_id,
            models.ResultTableOption.OPTION_V4_LOG_DATA_LINK,
            TraceDataSource._build_v4_datalink_option(),
        )

        def operation():
            datalink.apply_log_datalink("system", table.table_id, finalize=False)

    operation()
    name = models.DataIdConfig.objects.get(bk_data_id=source.pk, namespace="bklog").name
    operation()
    assert models.DataIdConfig.objects.get(bk_data_id=source.pk, namespace="bklog").name == name
    assert models.DataLink.objects.filter(bk_data_id=source.pk).count() == 1


def test_log_orphan_link_reused_after_registration_failure(records):
    from apm.models import TraceDataSource

    source, table = records[0](etl="bk_flat_batch", storage=models.ClusterInfo.TYPE_ES)
    common.set_option(table.table_id, models.ResultTableOption.OPTION_ENABLE_V4_LOG_DATA_LINK, True)
    common.set_option(
        table.table_id, models.ResultTableOption.OPTION_V4_LOG_DATA_LINK, TraceDataSource._build_v4_datalink_option()
    )
    # 恢复“DataLink 已提交，apply 尚未声明 BkBaseResultTable”的中断状态。
    link = models.DataLink.objects.create(
        data_link_name="synthetic_orphan",
        namespace="bklog",
        data_link_strategy=models.DataLink.BK_LOG,
        bk_data_id=source.pk,
        table_ids=[table.table_id],
    )
    api.bkdata.apply_data_link.side_effect = RuntimeError("synthetic interruption")
    with pytest.raises(RuntimeError):
        datalink.apply_log_datalink("system", table.table_id, finalize=False)
    api.bkdata.apply_data_link.side_effect = None
    api.bkdata.apply_data_link.return_value = {}
    datalink.apply_log_datalink("system", table.table_id, finalize=False)
    assert models.DataLink.objects.get(bk_data_id=source.pk).pk == link.pk
    assert models.BkBaseResultTable.objects.get(monitor_table_id=table.table_id).data_link_name == link.pk


def test_uptime_switch_requires_vm_link_and_is_repeatable(records):
    from monitor_web.models.uptime_check import UptimeCheckTask
    from monitor_web.commons.data_access import UptimecheckDataAccessor
    from monitor.models import ApplicationConfig

    task = UptimeCheckTask.objects.create(
        bk_biz_id=2, name="synthetic", protocol="TCP", status="stoped", indepentent_dataid=False
    )
    accessor = UptimecheckDataAccessor(task)
    source, table = records[0](name=accessor.data_name)
    models.TimeSeriesGroup.objects.create(
        bk_data_id=source.pk, bk_biz_id=2, table_id=table.table_id, time_series_group_name="synthetic", is_enable=True
    )
    for has_link in [False, True]:
        if has_link:
            models.DataLink.objects.create(
                data_link_name="synthetic_link", bk_data_id=source.pk, table_ids=[table.table_id]
            )
        with pytest.raises(ValueError, match="尚未建立"):
            uptimecheck.switch_uptimecheck_tasks([task.pk])
        task.refresh_from_db()
        assert not task.indepentent_dataid
        assert not ApplicationConfig.objects.filter(cc_biz_id=2).exists()
    models.AccessVMRecord.objects.create(
        result_table_id=table.table_id,
        bk_base_data_id=source.pk,
        vm_cluster_id=records[1].pk,
        vm_result_table_id="synthetic_vmrt",
    )
    for _ in range(2):
        assert not uptimecheck.switch_uptimecheck_tasks([task.pk], deploy=True)[0]["deploy_requested"]
    task.refresh_from_db()
    assert task.indepentent_dataid
    assert ApplicationConfig.objects.filter(cc_biz_id=2).count() == 1


@pytest.mark.parametrize("from_report", [False, True])
def test_plugin_verify_only_checks_vm_target(records, mocker, from_report):
    source, legacy = records[0](name="exporter_synthetic", etl="bk_exporter")
    target = models.ResultTable.objects.create(
        table_id=f"{source.data_name}.__default__",
        bk_biz_id=2,
        is_custom_table=True,
        default_storage="influxdb",
        schema_type="free",
        creator="system",
    )
    models.DataSourceResultTable.objects.create(bk_data_id=source.pk, table_id=target.table_id, creator="system")
    models.AccessVMRecord.objects.create(
        result_table_id=target.table_id,
        bk_base_data_id=source.pk,
        vm_cluster_id=records[1].pk,
        vm_result_table_id="synthetic_vmrt",
    )
    # 查询引擎属于外部 I/O；output_status / AccessVMRecord 查询使用真实实现。
    query = mocker.patch.object(
        api.unify_query,
        "query_data",
        return_value={"series": [{"columns": ["_time", "_value"], "values": [[1, 1]]}], "is_partial": False},
    )
    item = inventory([source.pk])["items"][0]
    if from_report:
        item["verification_table_ids"] = [target.table_id]
    result = verification.inspect_items([item], check_kafka=False, workers=1)
    assert [r["table_id"] for r in result["results"][0]["outputs"]] == [target.table_id]
    assert query.call_count == 1


def test_status_report_uses_target_dataids(tmp_path):
    path = tmp_path / "migration.json"
    path.write_text(
        json.dumps(
            {
                "step": "migrate",
                "results": [{"success": True, "data_id": 701, "target_data_ids": [702], "table_ids": []}],
            }
        )
    )
    command = Command()
    report = command.execute_step({"step": "status", "from_report": [str(path)]})
    assert report["results"][0]["item"] == 702


def test_custom_format_preserves_transfer_consumer_group(records):
    from apm.models import TraceDataSource
    from metadata.models.data_link.utils import compose_transfer_consumer_group

    source, table = records[0](etl="bk_custom_format", storage=models.ClusterInfo.TYPE_ES)
    option = TraceDataSource._build_v4_datalink_option()
    option.update(target_storage_type=models.ClusterInfo.TYPE_ES)
    common.set_option(table.table_id, models.ResultTableOption.OPTION_CUSTOM_FORMAT_V4_DATA_LINK, option)
    common.set_option(table.table_id, models.ResultTableOption.OPTION_ENABLE_CUSTOM_FORMAT_V4_DATA_LINK, True)
    for _ in range(2):
        datalink.apply_custom_format_datalink("system", table.table_id, finalize=False)
    link = models.DataLink.objects.get(bk_data_id=source.pk)
    assert models.DataBusConfig.objects.get(data_link_name=link.pk).consumer_group == compose_transfer_consumer_group(
        source
    )
    source.refresh_from_db()
    assert source.created_from == "bkgse"


@pytest.fixture
def extra_metric_tables(records, mocker):
    source, original = records[0]()
    cluster = models.ClusterInfo.objects.create(
        cluster_name="sample_doris", cluster_type="doris", domain_name="localhost", port=9030, is_default_cluster=False
    )
    mocker.patch("metadata.task.datalink.reconcile_metric_doris_rt.delay")
    mocker.patch("metadata.service.metric_doris_reconcile.refresh_routes")
    raw, aggregate = "extra.samples", "extra.totals"
    for name, option in (
        (raw, {"metric_ingest": {"metrics": ["calls"]}}),
        (aggregate, {"metric_aggregate": {"source_table_id": raw}}),
    ):
        models.ResultTable.create_result_table(
            bk_data_id=source.pk,
            table_id=name,
            table_name_zh=name,
            operator="tester",
            bk_biz_id=original.bk_biz_id,
            label=original.label,
            schema_type="free",
            is_custom_table=True,
            is_time_field_only=True,
            default_storage="doris",
            default_storage_config={"storage_cluster_id": cluster.pk, "expire_days": 7},
            option=option,
        )
    pipeline = MetricDorisPipeline.objects.get(result_table__table_id=raw)
    pipeline.data_link.apply_data_link(data_source=source, table_id=raw)
    return source, original


@pytest.mark.parametrize("skip_status", [False, True])
@pytest.mark.parametrize("stopped", [False, True])
def test_extra_metric_tables_cannot_finalize_transfer(extra_metric_tables, skip_status, stopped):
    source, original = extra_metric_tables
    if stopped:
        raw = models.ResultTable.objects.get(table_id="extra.samples")
        raw.is_enable = False
        raw.save(update_fields=["is_enable"])
        raw.delete_datalink()
        reconcile_pipeline(raw.pk)
        assert not MetricDorisPipeline.objects.get(result_table=raw).phase
    item = inventory([source.pk])["items"][0]
    assert item["state"] == "pending"
    assert [t["table_id"] for t in item["tables"]] == [original.table_id]
    status = verification.component_status(source.pk)
    assert not status["ready"] and not status["links"] and not status["components"]
    args = ["--skip-status-check"] if skip_status else []
    with pytest.raises(CommandError):
        invoke("finalize", "--data-ids", str(source.pk), *args)
    source.refresh_from_db()
    assert source.created_from == "bkgse"
    models.DataSource.delete_consul_config.assert_not_called()


def test_extra_data_id_cannot_replace_the_original_registration(extra_metric_tables):
    source, original = extra_metric_tables
    models.DataLink.objects.create(data_link_name="primary_link", bk_data_id=source.pk, table_ids=[original.table_id])
    with pytest.raises(ValueError, match="尚未登记 V4 DataId"):
        common.finalize_transfer([source.pk])
    models.DataSource.delete_consul_config.assert_not_called()


def test_upgrade_and_finalize_only_the_original_table(extra_metric_tables, records):
    source, original = extra_metric_tables
    result = metrics.migrate_metric(source.pk, vm_cluster_name=records[1].cluster_name)
    assert result["table_ids"] == [original.table_id]
    assert invoke("finalize", "--data-ids", str(source.pk))["success"]
    models.DataSource.delete_consul_config.assert_called_once_with()


def test_original_multi_table_check_still_applies(extra_metric_tables, records):
    source, _ = extra_metric_tables
    table = models.ResultTable.objects.create(
        table_id="other.sample", is_custom_table=True, bk_biz_id=2, default_storage="influxdb"
    )
    models.DataSourceResultTable.objects.create(bk_data_id=source.pk, table_id=table.table_id)
    assert inventory([source.pk])["items"][0]["state"] == "blocked"
    with pytest.raises(ValueError, match="多个启用结果表"):
        metrics.migrate_metric(source.pk, vm_cluster_name=records[1].cluster_name)


def test_finalize_default_succeeds_with_ready_components(records):
    from metadata.service.upgrade_v4.metrics import migrate_metric

    source, _ = records[0]()
    migrate_metric(source.pk, vm_cluster_name=records[1].cluster_name)
    source.refresh_from_db()
    assert source.created_from == "bkgse"
    models.DataSource.delete_consul_config.assert_not_called()
    status = verification.component_status(source.pk)
    assert status["components"] and status["ready"], status
    assert all(component["status"] == "Ok" for component in status["components"])
    assert invoke("finalize", "--data-ids", str(source.pk))["success"]
    source.refresh_from_db()
    assert source.created_from == "bkdata"
    models.DataSource.delete_consul_config.assert_called_once_with()


@pytest.mark.parametrize("biz_kind", ["business", "public", "space"])
@pytest.mark.parametrize("partial", [False, True])
def test_event_output_uses_scoped_unify_query(records, mocker, biz_kind, partial):
    _, table = records[0](etl="bk_standard_v2_event", storage=models.ClusterInfo.TYPE_ES, table_id="synthetic_event")
    table.data_label = "synthetic_events"
    expected_space = "bkcc__2"
    if biz_kind == "public":
        table.bk_biz_id = 0
        expected_space = None
    elif biz_kind == "space":
        space = models.Space.objects.create(space_type_id="bkci", space_id="synthetic", space_name="Synthetic")
        table.bk_biz_id = -space.pk
        expected_space = "bkci__synthetic"
    table.save(update_fields=["data_label", "bk_biz_id"])
    raw = mocker.patch.object(
        api.unify_query,
        "query_raw",
        return_value={
            "list": [{"synthetic": True}],
            "total": 1,
            "status": {"is_partial": partial},
        },
    )
    direct = mocker.patch.object(models.ESStorage, "get_client")
    result = verification.output_status(table.table_id, start=1, end=2, before_migration=True)
    assert result["state"] == ("error" if partial else "has_data")
    assert raw.call_args.kwargs["space_uid"] == expected_space
    assert raw.call_args.kwargs["query_list"][0]["table_id"] == "synthetic_event.__default__"
    direct.assert_not_called()


@pytest.mark.parametrize("existing", [None, ["event_id"]])
def test_legacy_event_without_unique_fields_retries(records, existing):
    source, table = records[0](etl="bk_standard_v2_event", storage=models.ClusterInfo.TYPE_ES)
    models.EventGroup.objects.create(
        bk_data_id=source.pk,
        table_id=table.table_id,
        bk_biz_id=2,
        event_group_name="Synthetic",
        is_enable=True,
        is_delete=False,
    )
    if existing is not None:
        common.set_option(table.table_id, models.ResultTableOption.OPTION_ES_DOCUMENT_ID, existing)
    first = events.migrate_event(source.pk)
    link = models.DataLink.objects.get(bk_data_id=source.pk)
    second = events.migrate_event(source.pk)
    assert first == second
    assert models.DataLink.objects.get(bk_data_id=source.pk).pk == link.pk
    option = models.ResultTableOption.objects.get(
        table_id=table.table_id, name=models.ResultTableOption.OPTION_ES_DOCUMENT_ID
    )
    assert option.get_value() == (existing or [])
    assert verification.component_status(source.pk)["ready"]
    source.refresh_from_db()
    assert source.created_from == "bkgse"


def test_platform_source_collects_spaces_without_explicit_associations(records):
    source, table = records[0]()
    source.is_platform_data_id = True
    source.space_type_id = "bkcc"
    source.save(update_fields=["is_platform_data_id", "space_type_id"])
    models.Space.objects.create(space_type_id="bkcc", space_id="synthetic", space_name="Synthetic")
    models.Space.objects.create(space_type_id="bkci", space_id="synthetic", space_name="Synthetic")
    assert common.changed(source, [table.table_id])["spaces"] == [("bkcc", "synthetic")]


def test_sync_metric_metadata_is_reentrant_and_keeps_owner(records, mocker):
    from metadata.service.upgrade_v4.metrics import migrate_metric, sync_metric_metadata

    source, table = records[0]()
    group = models.TimeSeriesGroup.objects.create(
        bk_data_id=source.pk,
        bk_biz_id=2,
        table_id=table.table_id,
        time_series_group_name="Synthetic",
        is_enable=True,
        is_delete=False,
    )
    migrate_metric(source.pk, vm_cluster_name=records[1].cluster_name)
    mocker.patch.object(
        api.bkdata,
        "query_metric_and_dimension",
        return_value={"metrics": [{"name": "synthetic_value", "update_time": 100000, "dimensions": []}]},
    )
    route = mocker.patch("metadata.service.upgrade_v4.routes.UpgradeRouter.push_table_id_detail")
    first = sync_metric_metadata([source.pk])
    second = sync_metric_metadata([source.pk])
    assert first["success"] and second["success"]
    assert first["results"][0]["metric_count"] == 1
    assert models.TimeSeriesMetric.objects.filter(group_id=group.pk, field_name="synthetic_value").count() == 1
    assert models.ResultTableField.objects.filter(table_id=table.table_id, field_name="synthetic_value").count() == 1
    source.refresh_from_db()
    assert source.created_from == "bkgse"
    route.assert_not_called()
    assert sync_metric_metadata([source.pk], route_refresh="rt")["success"]
    route.assert_called_once()


@pytest.mark.parametrize("failure", [False, True])
def test_sync_metric_metadata_empty_or_failed_discovery(records, mocker, failure):
    source, table = records[0]()
    group = models.TimeSeriesGroup.objects.create(
        bk_data_id=source.pk,
        bk_biz_id=2,
        table_id=table.table_id,
        time_series_group_name="Synthetic",
        is_enable=True,
        is_delete=False,
    )
    metrics.migrate_metric(source.pk, vm_cluster_name=records[1].cluster_name)
    mocker.patch.object(
        api.bkdata,
        "query_metric_and_dimension",
        return_value={"metrics": []},
        side_effect=RuntimeError("unavailable") if failure else None,
    )
    result = metrics.sync_metric_metadata([source.pk])
    assert result["success"] is (not failure)
    if not failure:
        assert result["results"][0]["metric_count"] == 0
        assert result["results"][0]["updated"] is False
    assert not models.TimeSeriesMetric.objects.filter(group_id=group.pk).exists()


def test_prepare_storage_selects_vm_default_and_is_reentrant(records):
    vm = records[1]
    vm.cluster_name = "vm_default"
    vm.is_default_cluster = False
    vm.save(update_fields=["cluster_name", "is_default_cluster"])
    first = prerequisites.prepare_storage(check_status=False)
    second = prerequisites.prepare_storage(check_status=False)
    vm.refresh_from_db()
    assert vm.is_default_cluster
    assert first["success"] and second["success"]
    assert first["results"][0]["changes"] == {"is_default_cluster": {"before": False, "after": True}}
    assert "changes" not in second["results"][0]
    api.bkdata.apply_data_link.assert_not_called()


def test_prepare_storage_preserves_existing_default_vm(records):
    fallback = models.ClusterInfo.objects.create(
        cluster_type=models.ClusterInfo.TYPE_VM,
        cluster_name="vm_default",
        domain_name="localhost",
        port=80,
        is_default_cluster=False,
    )
    assert prerequisites.prepare_storage(check_status=False)["success"]
    fallback.refresh_from_db()
    records[1].refresh_from_db()
    assert not fallback.is_default_cluster and records[1].is_default_cluster


def test_prepare_storage_does_not_choose_arbitrary_vm(records):
    vm = records[1]
    vm.is_default_cluster = False
    vm.save(update_fields=["is_default_cluster"])
    assert not prerequisites.prepare_storage(check_status=False)["success"]
    vm.refresh_from_db()
    assert not vm.is_default_cluster


@pytest.mark.parametrize("host", ["bk-kafka", "synthetic-kafka", "bk-kafka.blueking.svc.cluster.local"])
def test_prepare_storage_kafka_address_and_reregistration(records, host):
    source, _ = records[0]()
    kafka = models.ClusterInfo.objects.get(pk=source.mq_cluster_id)
    kafka.domain_name = host
    kafka.gse_stream_to_id = 7
    kafka.registered_to_bkbase = True
    kafka.save(update_fields=["domain_name", "gse_stream_to_id", "registered_to_bkbase"])
    expected = "bk-kafka.blueking.svc.cluster.local" if host == "bk-kafka" else host
    for _ in range(2):
        assert prerequisites.prepare_storage([kafka.pk], check_status=False)["success"]
    kafka.refresh_from_db()
    assert kafka.domain_name == expected
    calls = api.bkdata.apply_data_link.call_args_list
    assert len(calls) == 4
    for call in calls:
        config = call.kwargs["config"][0]
        assert config["spec"]["host"] == expected
        assert config["metadata"]["name"] == kafka.cluster_name
    assert prerequisites.ClusterConfig.objects.filter(name=kafka.cluster_name).count() == 2


def test_storage_status_does_not_repair_configuration(records):
    source, _ = records[0]()
    kafka = models.ClusterInfo.objects.get(pk=source.mq_cluster_id)
    kafka.domain_name = "bk-kafka"
    kafka.save(update_fields=["domain_name"])
    vm = records[1]
    vm.cluster_name = "vm_default"
    vm.is_default_cluster = False
    vm.save(update_fields=["cluster_name", "is_default_cluster"])
    result = prerequisites.prepare_storage([kafka.pk], register=False, check_status=False)
    assert not result["success"]
    kafka.refresh_from_db()
    vm.refresh_from_db()
    assert kafka.domain_name == "bk-kafka" and not vm.is_default_cluster
    api.bkdata.apply_data_link.assert_not_called()


def test_storage_registration_retry_after_address_saved(records, mocker):
    source, _ = records[0]()
    kafka = models.ClusterInfo.objects.get(pk=source.mq_cluster_id)
    kafka.domain_name = "bk-kafka"
    kafka.gse_stream_to_id = 7
    kafka.save(update_fields=["domain_name", "gse_stream_to_id"])
    remote = api.bkdata.apply_data_link
    apply = remote.side_effect
    remote.side_effect = RuntimeError("synthetic registration failure")
    assert not prerequisites.prepare_storage([kafka.pk], check_status=False)["success"]
    kafka.refresh_from_db()
    assert kafka.domain_name == "bk-kafka.blueking.svc.cluster.local"
    remote.side_effect = apply
    assert prerequisites.prepare_storage([kafka.pk], check_status=False)["success"]


def run_phase(phase, directory, *args):
    command = Command(stdout=StringIO(), stderr=StringIO())
    options = vars(command.create_parser("manage.py", "upgrade_v4").parse_args([phase, str(directory), *args]))
    command.handle(**options)
    return command.stdout.getvalue()


@pytest.fixture
def phase_io(records, mocker):
    """仅模拟集群、查询、Kafka 和路由外部接口，实际执行 ORM、分配和命令报告读写。"""
    kafka = models.ClusterInfo.objects.get(cluster_type="kafka")
    kafka.gse_stream_to_id = 7
    kafka.save(update_fields=["gse_stream_to_id"])
    other = models.ClusterInfo.objects.create(
        cluster_name="synthetic_other",
        cluster_type=models.ClusterInfo.TYPE_VM,
        domain_name="localhost",
        port=81,
        is_default_cluster=False,
    )
    statuses = {kafka.cluster_name: "Ok", records[1].cluster_name: "Ok", other.cluster_name: "Ok"}

    def list_clusters(**kwargs):
        return [{"metadata": {"name": name}, "status": {"phase": status}} for name, status in statuses.items()]

    mocker.patch.object(api.bkdata, "list_data_link", side_effect=list_clusters)
    mocker.patch.object(api.unify_query, "query_data_by_promql", return_value={})
    mocker.patch.object(
        api.unify_query, "query_data", return_value={"series": [{"columns": ["_value"], "values": [[1]]}]}
    )
    mocker.patch.object(verification, "tail_partitions", return_value=[])
    mocker.patch.object(routes.UpgradeRouter, "push_table_id_detail")
    mocker.patch.object(routes.UpgradeRouter, "push_data_label_table_ids")
    mocker.patch.object(routes.UpgradeRouter, "push_space_table_ids")
    return other, statuses


def test_phases_real_storage_plan_apply_verify_and_finalize(phase_io, records, tmp_path, mocker):
    other, _ = phase_io
    readiness = mocker.spy(verification, "component_status")
    create, default = records
    first, one = create()
    second, two = create(702, "synthetic_second")
    create(703, "synthetic_old", etl="bk_component_mysql")
    overview = run_phase("preflight", tmp_path, "--wait-timeout", "0")
    assert default.cluster_name in overview and other.cluster_name in overview
    assert not models.DataLink.objects.exists()
    baseline = (tmp_path / "inventory.json").read_text()
    assert json.loads(baseline)["baseline"]["results"]
    options = [
        "--all",
        "--vm-for-scene",
        "builtin-metric",
        other.cluster_name,
        "--vm-for-biz",
        "2",
        default.cluster_name,
        "--vm-for-data-id",
        str(first.pk),
        other.cluster_name,
    ]
    run_phase("apply", tmp_path, *options, "--preview")
    preview = json.loads((tmp_path / "preview.json").read_text())
    assert preview["vm_by_data_id"] == {"701": other.cluster_name, "702": default.cluster_name}
    assert not preview["blocked"]
    assert not models.DataLink.objects.exists()
    assert not (tmp_path / "migrate.json").exists()

    for attempt in range(2):
        run_phase("apply", tmp_path, *options)
        migration_report = json.loads((tmp_path / "migrate.json").read_text())
        assert migration_report["vm_by_data_id"] == preview["vm_by_data_id"]
        assert set(migration_report["targets"]["table_ids"]) == {one.table_id, two.table_id}
        assert models.DataLink.objects.filter(bk_data_id__in=[first.pk, second.pk]).count() == 2
        assert models.AccessVMRecord.objects.get(result_table_id=one.table_id).vm_cluster_id == other.pk
        assert models.AccessVMRecord.objects.get(result_table_id=two.table_id).vm_cluster_id == default.pk
        assert routes.UpgradeRouter.push_table_id_detail.call_count == attempt + 1
        assert routes.UpgradeRouter.push_data_label_table_ids.call_count == attempt + 1
    readiness.assert_not_called()
    models.DataSource.delete_consul_config.assert_not_called()
    run_phase("results", tmp_path, "--wait-timeout", "0")
    assert readiness.call_count == 2
    models.DataSource.delete_consul_config.assert_not_called()
    run_phase("results", tmp_path, "--wait-timeout", "0", "--finalize")
    result = json.loads((tmp_path / "verify.json").read_text())
    assert result["summary"]["has_output"] == 2
    assert result["display"]["已交接"] == 2
    assert models.DataSource.delete_consul_config.call_count == 2
    assert (tmp_path / "inventory.json").read_text() == baseline
    assert models.DataSource.objects.get(bk_data_id=703).is_enable


def test_phases_reject_unready_vm_before_writes(phase_io, records, tmp_path):
    other, statuses = phase_io
    records[0]()
    statuses[other.cluster_name] = "Pending"
    run_phase("preflight", tmp_path, "--wait-timeout", "0")
    assert json.loads((tmp_path / "preflight.json").read_text())["vm_choices"]["unavailable"] == [other.cluster_name]
    for args in (
        [],
        ["--all", "--data-ids", "701"],
        ["--all", "--vm-cluster-name", other.cluster_name],
        ["--all", "--vm-for-data-id", "999", other.cluster_name],
    ):
        with pytest.raises(CommandError):
            run_phase("apply", tmp_path, *args)
    assert not models.DataLink.objects.exists()
    routes.UpgradeRouter.push_table_id_detail.assert_not_called()
    statuses[other.cluster_name] = "Ok"
    run_phase(
        "apply", tmp_path, "--data-ids", "701", "--vm-cluster-name", other.cluster_name, "--route-refresh", "none"
    )
    assert models.AccessVMRecord.objects.get().vm_cluster_id == other.pk
    routes.UpgradeRouter.push_table_id_detail.assert_not_called()


def test_phases_no_output_or_query_failure_cannot_finalize(phase_io, records, tmp_path):
    records[0]()
    run_phase("preflight", tmp_path, "--wait-timeout", "0")
    run_phase("apply", tmp_path, "--all")
    api.unify_query.query_data.return_value = {"series": []}
    run_phase("results", tmp_path, "--wait-timeout", "0", "--finalize")
    result = json.loads((tmp_path / "verify.json").read_text())
    assert result["summary"]["no_input_before_and_after"] == 1
    api.unify_query.query_data.side_effect = RuntimeError("synthetic query failure")
    with pytest.raises(CommandError):
        run_phase("results", tmp_path, "--wait-timeout", "0", "--finalize")
    advice = json.loads((tmp_path / "verify.json").read_text())["next_step"]
    assert "重试 results" in advice and "先处理未完成的迁移" not in advice
    assert "--finalize" in advice
    models.DataSource.delete_consul_config.assert_not_called()


@pytest.mark.parametrize("phase", ["preflight", "apply", "results"])
def test_phases_reject_multitenant_before_writes(settings, tmp_path, phase):
    settings.ENABLE_MULTI_TENANT_MODE = True
    with pytest.raises(CommandError, match="单租户"):
        run_phase(phase, tmp_path)
    assert not list(tmp_path.iterdir())
    api.bkdata.apply_data_link.assert_not_called()


@pytest.mark.parametrize(
    ("protocol", "etl"),
    [
        ("TCP", "bk_uptimecheck_tcp"),
        ("HTTP", "bk_uptimecheck_http"),
        ("UDP", "bk_uptimecheck_udp"),
        ("ICMP", "bk_standard"),
    ],
)
def test_phases_uptime_reentry_preserves_shared_source(phase_io, records, tmp_path, mocker, settings, protocol, etl):
    from monitor_web.commons.data_access import UptimecheckDataAccessor
    from monitor_web.models.uptime_check import UptimeCheckTask

    settings.BKBASE_INNER_KAFKA_CHANNEL_MAP = {"system:bkmonitor": "synthetic-inner"}
    deploy = mocker.patch("bk_monitor_base.uptime_check.control_task")
    task = UptimeCheckTask.objects.create(
        bk_biz_id=2,
        name="synthetic",
        protocol=protocol,
        status=UptimeCheckTask.Status.RUNNING,
        indepentent_dataid=False,
    )
    original = UptimecheckDataAccessor.DATAID_MAP[protocol]
    source, table = records[0](original, "synthetic_shared", etl=etl)
    run_phase("preflight", tmp_path, "--wait-timeout", "0")
    for _ in range(2):
        run_phase("apply", tmp_path, "--all")
        report = json.loads((tmp_path / "migrate.json").read_text())
        assert report["results"][0]["data_id"] == original
        assert report["results"][0]["table_ids"] == [table.table_id]
        link = models.DataLink.objects.get(bk_data_id=original)
        assert link.data_link_strategy == (
            models.DataLink.BK_STANDARD_TIME_SERIES if protocol == "ICMP" else models.DataLink.UPTIMECHECK_TIME_SERIES
        )
        source.refresh_from_db()
        task.refresh_from_db()
        assert source.created_from == "bkgse"
        assert not task.indepentent_dataid
        assert models.DataSource.objects.count() == 1
        deploy.assert_not_called()
        models.DataSource.delete_consul_config.assert_not_called()
    run_phase("results", tmp_path, "--finalize", "--wait-timeout", "0")
    result = json.loads((tmp_path / "verify.json").read_text())
    assert result["results"][0]["data_id"] == original
    assert result["display"]["已交接"] == 1
    models.DataSource.delete_consul_config.assert_called_once()


def test_uptime_inventory_keeps_idle_shared_source_and_excludes_heartbeat(records):
    from monitor_web.commons.data_access import UptimecheckDataAccessor
    from monitor_web.models.uptime_check import UptimeCheckTask

    original = UptimecheckDataAccessor.DATAID_MAP["HTTP"]
    records[0](original, "synthetic_shared", etl="bk_uptimecheck_http")
    heartbeat, _ = records[0](name="synthetic_heartbeat", etl="bk_uptimecheck_heartbeat")
    UptimeCheckTask.objects.create(bk_biz_id=2, name="synthetic", protocol="HTTP", indepentent_dataid=False)
    states = {row["data_id"]: row["state"] for row in inventory(scene="uptimecheck")["items"]}
    assert states == {original: "pending", heartbeat.pk: "excluded"}


def test_independent_uptime_reuses_existing_data_id(records):
    from monitor_web.commons.data_access import UptimecheckDataAccessor
    from monitor_web.models.uptime_check import UptimeCheckTask

    task = UptimeCheckTask.objects.create(
        bk_biz_id=2, name="synthetic", protocol="TCP", status=UptimeCheckTask.Status.RUNNING, indepentent_dataid=True
    )
    source, table = records[0](name=UptimecheckDataAccessor(task).data_name)
    items = inventory(scene="uptimecheck")["items"]
    result = migration.migrate_items(items, vm_cluster_name=records[1].cluster_name)
    assert result["success"]
    assert result["results"][0]["table_ids"] == [table.table_id]
    assert (
        models.DataLink.objects.get(bk_data_id=source.pk).data_link_strategy
        == models.DataLink.BK_STANDARD_V2_TIME_SERIES
    )


def test_phases_storage_failure_stops_before_migration(phase_io, records, tmp_path):
    _, statuses = phase_io
    records[0]()
    run_phase("preflight", tmp_path, "--wait-timeout", "0")
    statuses[records[1].cluster_name] = "Pending"
    with pytest.raises(CommandError):
        run_phase("preflight", tmp_path, "--wait-timeout", "0")
    with pytest.raises(CommandError, match="preflight"):
        run_phase("apply", tmp_path, "--all")
    assert not models.DataLink.objects.exists()
    assert not (tmp_path / "migrate.json").exists()


def test_preflight_syncs_once_and_excludes_builtin_events(phase_io, records, tmp_path, mocker, settings):
    create, vm = records
    create()
    create(702, "synthetic_external", etl="bk_fta_event")
    create(703, "synthetic_builtin")
    settings.GSE_CUSTOM_EVENT_DATAID = 703
    vm.is_default_cluster = False
    vm.save()

    def sync(*args, **kwargs):
        vm.is_default_cluster = True
        vm.save()

    command = mocker.patch.object(prerequisites, "call_command", side_effect=sync)
    for _ in range(2):
        run_phase("preflight", tmp_path, "--wait-timeout", "0")
    command.assert_called_once_with("sync_cluster_config", bk_tenant_id="system")
    run_phase("apply", tmp_path, "--all")
    for name in ("preflight.md", "migrate.md"):
        text = (tmp_path / name).read_text()
        assert "701" in text and "702" not in text and "703" not in text
    assert "可以继续迁移" in (tmp_path / "preflight.md").read_text()
    plan = json.loads((tmp_path / "migrate.json").read_text())
    assert not plan["blocked"]
    assert plan["summary"]["跳过"] == len(plan["skipped"]) == 0
    assert 'upgrade_v4 results "$D"' in (tmp_path / "migrate.md").read_text()


@pytest.mark.parametrize("failure", [None, ValueError("synthetic failure")])
def test_preflight_sync_failure_explains_next_step(phase_io, records, tmp_path, mocker, failure):
    vm = records[1]
    vm.is_default_cluster = False
    vm.save()
    mocker.patch.object(prerequisites, "call_command", side_effect=failure)
    with pytest.raises(CommandError):
        run_phase("preflight", tmp_path, "--wait-timeout", "0")
    text = (tmp_path / "preflight.md").read_text()
    assert "BKBase VM 初始化" in text and "暂不执行迁移" in text
    assert "upgrade_v4 apply" not in text
    assert not (tmp_path / "inventory.json").exists()


def test_existing_input_issue_passes_without_cleanup(phase_io, records, tmp_path, mocker):
    records[0]()
    mocker.patch.object(verification, "tail_partitions", side_effect=ValueError("Kafka topic 元数据不可用"))
    run_phase("preflight", tmp_path, "--wait-timeout", "0")
    run_phase("apply", tmp_path, "--all")
    api.unify_query.query_data.return_value = {"series": []}
    run_phase("results", tmp_path, "--wait-timeout", "0", "--finalize")
    report = (tmp_path / "verify.md").read_text()
    assert "验收通过" in report and "Kafka topic 元数据不可用" in report and "保留旧链路" in report
    models.DataSource.delete_consul_config.assert_not_called()


def test_blocked_preflight_exits_nonzero_and_can_retry_in_place(phase_io, records, tmp_path):
    create, _ = records
    create()
    source, _ = create(704, "synthetic_special", etl="synthetic_unsupported")
    command = Command(stdout=StringIO(), stderr=StringIO())
    argv = ["manage.py", "upgrade_v4", "--skip-checks", "preflight", str(tmp_path), "--wait-timeout", "0"]
    with pytest.raises(SystemExit) as exc:
        command.run_from_argv(argv)
    assert exc.value.code == 1
    report = json.loads((tmp_path / "preflight.json").read_text())
    assert not report["success"] and "迁移入口" in report["blocked"]["704"][0]
    assert "preflight" in report["next_step"]
    text = (tmp_path / "preflight.md").read_text()
    assert "704" in text and "synthetic_special" in text and "迁移入口" in text and "upgrade_v4 apply" not in text
    with pytest.raises(CommandError, match="preflight"):
        run_phase("apply", tmp_path, "--all")
    source.etl_config = "bk_standard_v2_time_series"
    source.save(update_fields=["etl_config"])
    command.run_from_argv(argv)
    assert json.loads((tmp_path / "preflight.json").read_text())["success"]
    assert json.loads((tmp_path / "inventory.json").read_text())["summary"]["states"]["pending"] == 2


@pytest.mark.parametrize("args", [[], ["--preview"]])
@pytest.mark.parametrize("vm_args", [[], ["--vm-for-data-id", "702", "synthetic_vm"]])
def test_apply_stops_if_source_becomes_blocked(phase_io, records, tmp_path, args, vm_args, mocker):
    create, _ = records
    create()
    source, _ = create(702, "synthetic_second")
    run_phase("preflight", tmp_path, "--wait-timeout", "0")
    source.etl_config = "synthetic_unsupported"
    source.save(update_fields=["etl_config"])
    snapshot = (tmp_path / "inventory.json").read_bytes()
    choices = mocker.patch("metadata.service.upgrade_v4.workflow.vm_choices")
    with pytest.raises(CommandError):
        run_phase("apply", tmp_path, "--all", *args, *vm_args)
    choices.assert_not_called()
    mocker.stop(choices)
    path = tmp_path / ("preview.json" if args else "migrate.json")
    report = json.loads(path.read_text())
    assert not report["success"] and "702" in report["blocked"]
    assert report["vm_by_data_id"] == {}
    assert "preflight" in report["next_step"]
    assert "upgrade_v4 preflight" in path.with_suffix(".md").read_text()
    assert not models.DataLink.objects.exists()
    with pytest.raises(CommandError):
        run_phase("preflight", tmp_path, "--wait-timeout", "0")
    assert (tmp_path / "inventory.json").read_bytes() == snapshot


@pytest.mark.parametrize("probe", ["tail_partitions", "output_status"])
def test_preflight_reports_unexpected_probe_errors(phase_io, records, tmp_path, mocker, probe):
    records[0]()
    if probe == "tail_partitions":
        mocker.patch.object(verification, probe, side_effect=RuntimeError("synthetic timeout"))
    else:
        mocker.patch.object(verification, probe, return_value={"state": "error", "error": "synthetic timeout"})
    with pytest.raises(CommandError):
        run_phase("preflight", tmp_path, "--wait-timeout", "0")
    report = json.loads((tmp_path / "preflight.json").read_text())
    assert "synthetic timeout" in report["blocked"]["701"][0]


def test_preflight_rejects_future_input(phase_io, records, tmp_path, mocker):
    records[0]()
    mocker.patch.object(verification, "kafka_status", return_value={"state": "future_time"})
    with pytest.raises(CommandError):
        run_phase("preflight", tmp_path, "--wait-timeout", "0")
    assert "上报时区" in (tmp_path / "preflight.md").read_text()


def test_preflight_rechecks_live_states_and_fills_only_skipped_samples(phase_io, records, tmp_path, mocker):
    create, _ = records
    create()
    create(702, "synthetic_second")
    path = tmp_path / "inventory.json"
    models.DataSource.objects.filter(bk_data_id=702).update(is_enable=False)
    run_phase("preflight", tmp_path, "--wait-timeout", "0")
    original = json.loads(path.read_text())["baseline"]["results"]
    assert original[1]["skipped"] == "skipped"

    models.DataSource.objects.filter(bk_data_id=701).update(is_enable=False)
    run_phase("preflight", tmp_path, "--wait-timeout", "0")
    text = (tmp_path / "preflight.md").read_text()
    assert "暂无可迁移来源" in text and "需单独处理的来源" not in text
    assert text.count("| 跳过 |") == 2 and "| 待迁移 |" not in text

    models.DataSource.objects.filter(bk_data_id=702).update(is_enable=True)
    mocker.patch.object(verification, "tail_partitions", side_effect=ValueError("Kafka topic 元数据不可用"))
    run_phase("preflight", tmp_path, "--wait-timeout", "0")
    text = (tmp_path / "preflight.md").read_text()
    assert "| 702 | synthetic_second | 待迁移 |" in text and text.count("| 跳过 |") == 1
    samples = json.loads(path.read_text())["baseline"]["results"]
    assert samples[0] == original[0]
    assert samples[1]["data_id"] == 702 and samples[1]["kafka"]["state"] == "error"
    run_phase("apply", tmp_path, "--all")
    api.unify_query.query_data.return_value = {"series": []}
    run_phase("results", tmp_path, "--wait-timeout", "0")
    assert json.loads((tmp_path / "verify.json").read_text())["summary"]["existing_input_issue"] == 1


@pytest.mark.parametrize("scope", ["--task-ids", "--biz-ids", "--all"])
def test_prepare_uptimecheck_uses_current_sources(records, settings, scope):
    from monitor_web.commons.data_access import UptimecheckDataAccessor
    from monitor_web.models.uptime_check import UptimeCheckTask

    settings.BKBASE_INNER_KAFKA_CHANNEL_MAP = {"system:bkmonitor": "synthetic-inner"}
    shared, independent = [
        UptimeCheckTask.objects.create(
            bk_biz_id=biz,
            name=f"synthetic_{biz}",
            protocol="TCP",
            status=UptimeCheckTask.Status.RUNNING,
            indepentent_dataid=own,
        )
        for biz, own in [(2, False), (3, True)]
    ]
    original = UptimecheckDataAccessor.DATAID_MAP["TCP"]
    records[0](original, "synthetic_shared", etl="bk_uptimecheck_tcp")
    source, _ = records[0](name=UptimecheckDataAccessor(independent).data_name)
    args = {"--task-ids": [str(shared.pk)], "--biz-ids": ["3"], "--all": []}
    expected = {"--task-ids": {original}, "--biz-ids": {source.pk}, "--all": {original, source.pk}}
    result = invoke("prepare", "uptimecheck", "--vm-cluster-name", records[1].cluster_name, scope, *args[scope])
    assert {row["data_id"] for row in result["results"]} == expected[scope]
    assert set(models.DataLink.objects.values_list("bk_data_id", flat=True)) == expected[scope]
    assert models.DataSource.objects.count() == 2
    assert not models.TimeSeriesGroup.objects.exists()
    shared.refresh_from_db()
    assert not shared.indepentent_dataid

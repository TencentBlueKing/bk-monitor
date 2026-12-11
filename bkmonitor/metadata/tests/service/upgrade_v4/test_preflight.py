"""前三步：使用合成对象验证 API 失败、注册重入、Pending 与只读盘点。"""

import importlib
from types import SimpleNamespace

import pytest

from metadata import models
from monitor_web.models.uptime_check import UptimeCheckTask
from metadata.service.upgrade_v4 import prerequisites

inventory_module = importlib.import_module("metadata.service.upgrade_v4.inventory")


def cluster(cluster_id, kind, stream=1):
    return SimpleNamespace(
        cluster_id=cluster_id,
        cluster_name=f"test_{cluster_id}",
        cluster_type=kind,
        gse_stream_to_id=stream,
        domain_name="synthetic-kafka",
        is_default_cluster=kind == models.ClusterInfo.TYPE_VM,
    )


def test_api_failure_is_reported_and_other_queries_continue(mocker):
    remote = mocker.patch.object(
        prerequisites.api.bkdata, "list_data_link", side_effect=[RuntimeError("denied"), [], [], []]
    )
    result = prerequisites.check_bkbase_api()
    assert not result["success"]
    assert result["results"][0]["error"] == "denied"
    assert remote.call_count == 4


def test_registration_reuses_scope_and_never_registers_vm(mocker):
    scope = [cluster(1, "kafka"), cluster(2, "elasticsearch"), cluster(3, "victoria_metrics")]
    mocker.patch.object(prerequisites, "storage_scope", return_value=scope)
    register = mocker.patch.object(prerequisites, "register_clusters")
    gse = mocker.patch.object(prerequisites, "register_kafka_to_gse")
    wait = mocker.patch.object(prerequisites, "wait_storage_status")
    for _ in range(2):
        report = prerequisites.prepare_storage(check_status=False)
        assert report["success"] and not report["status_checked"]
    assert [call.args[0] for call in register.call_args_list] == [[1], [2], [1], [2]]
    gse.assert_not_called()
    wait.assert_not_called()


def test_gse_only_when_missing_and_register_failure_continues(mocker):
    mocker.patch.object(
        prerequisites,
        "storage_scope",
        return_value=[cluster(1, "kafka", -1), cluster(2, "elasticsearch"), cluster(3, "victoria_metrics")],
    )
    calls = []
    mocker.patch.object(prerequisites, "register_kafka_to_gse", side_effect=lambda *a, **k: calls.append("gse"))

    def register(ids, **kwargs):
        calls.append(ids[0])
        if ids == [1]:
            raise RuntimeError("failed")

    mocker.patch.object(prerequisites, "register_clusters", side_effect=register)
    report = prerequisites.prepare_storage(check_status=False)
    assert not report["success"] and calls == ["gse", 1, 2]
    assert report["results"][1]["success"]


def test_status_only_does_not_register(mocker):
    mocker.patch.object(prerequisites, "storage_scope", return_value=[cluster(3, "victoria_metrics")])
    register = mocker.patch.object(prerequisites, "register_clusters")
    mocker.patch.object(prerequisites, "wait_storage_status", return_value={"success": True})
    assert prerequisites.prepare_storage(register=False)["success"]
    register.assert_not_called()


def test_missing_default_vm_is_failure(mocker):
    mocker.patch.object(prerequisites, "storage_scope", return_value=[])
    assert not prerequisites.prepare_storage(register=False, check_status=False)["success"]


def test_pending_times_out_with_actionable_problem(mocker):
    mocker.patch.object(
        prerequisites,
        "check_cluster_registration",
        return_value=[
            {
                "cluster_id": 2,
                "cluster_name": "synthetic_es",
                "cluster_type": "elasticsearch",
                "namespaces": {"bklog": {"registered": True, "status": {"phase": "Pending", "message": "unreachable"}}},
            }
        ],
    )
    mocker.patch.object(prerequisites.time, "monotonic", side_effect=[0, 0, 1])
    sleep = mocker.patch.object(prerequisites.time, "sleep")
    report = prerequisites.wait_storage_status([2], wait_timeout=1, poll_interval=1)
    assert not report["success"] and report["attempts"] == 2
    assert report["problems"][0]["message"] == "unreachable"
    assert "storage-status" in report["message"]
    sleep.assert_called_once_with(1)


@pytest.mark.parametrize("direct_apm", [False, True])
def test_inventory_keeps_bkdata_and_merges_shared_consumers(mocker, settings, direct_apm):
    settings.SNAPSHOT_DATAID = 91
    settings.PROCESS_PERF_DATAID = 92
    settings.PROCESS_PORT_DATAID = 93
    settings.GSE_BASE_ALARM_DATAID = 94
    source = SimpleNamespace(
        bk_data_id=1,
        data_name="synthetic_metric",
        etl_config="bk_standard_v2_time_series",
        created_from="bkdata",
        mq_cluster_id=2,
        is_enable=True,
    )
    table = SimpleNamespace(
        table_id="synthetic.table", is_enable=True, is_deleted=False, bk_biz_id=1, default_storage="influxdb"
    )
    if direct_apm:
        from apm.models import DataLink, MetricDataSource, TraceDataSource

        source.data_name = "apm_global.synthetic"
        source.etl_config = "bk_flat_batch"
        table.default_storage = "elasticsearch"
        mocker.patch.object(
            DataLink.objects, "values_list", return_value=[{"cluster": [{"table_name": table.table_id}]}]
        )
        from apm.models.shared_datasource import SharedTraceDataSource

        mocker.patch.object(SharedTraceDataSource.objects, "filter", return_value=[])
        for model in (MetricDataSource, TraceDataSource):
            mocker.patch.object(model.objects, "filter").return_value.values.return_value = []
    group = SimpleNamespace(bk_data_id=1, bk_biz_id=1, table_id=table.table_id, is_enable=True, is_delete=False)
    mocker.patch.object(models.DataSource.objects, "filter").return_value.order_by.return_value = [source]
    mocker.patch.object(models.TimeSeriesGroup.objects, "filter", return_value=[group, group])
    mocker.patch.object(models.EventGroup.objects, "filter", return_value=[])
    mocker.patch.object(models.BCSClusterInfo.objects, "filter").return_value.exclude.return_value = []
    mocker.patch.object(UptimeCheckTask.objects, "all").return_value.order_by.return_value = []
    mocker.patch.object(models.DataSourceResultTable.objects, "filter").return_value.values_list.return_value = [
        (1, table.table_id)
    ]
    mocker.patch.object(models.ResultTable.objects, "filter", return_value=[table])
    mocker.patch.object(models.ESStorage.objects, "filter").return_value.values_list.return_value = []
    mocker.patch.object(models.ResultTableOption.objects, "filter").return_value.values_list.return_value = []
    mocker.patch.object(
        models.ClusterInfo.objects, "filter", return_value=[cluster(2, "kafka"), cluster(3, "victoria_metrics")]
    )
    result = inventory_module.inventory()
    assert result["summary"]["total"] == 1
    assert result["items"][0]["state"] == ("excluded" if direct_apm else "pending")
    assert result["items"][0]["created_from"] == "bkdata"
    assert result["items"][0]["shared"]
    if direct_apm:
        assert result["items"][0]["target_storage"]["type"] == "unchanged"
        assert "不经过 Transfer" in result["items"][0]["reasons"][0]
    else:
        assert result["items"][0]["target_storage"]["cluster_ids"] == [3]


def test_icmp_shared_source_classified_as_uptime_even_without_tasks(mocker, settings):
    settings.SNAPSHOT_DATAID = 91
    settings.PROCESS_PERF_DATAID = 92
    settings.PROCESS_PORT_DATAID = 93
    settings.GSE_BASE_ALARM_DATAID = 94
    from monitor_web.commons.data_access import UptimecheckDataAccessor

    mocker.patch.object(UptimecheckDataAccessor, "DATAID_MAP", {"ICMP": 5})
    source = SimpleNamespace(bk_data_id=5, data_name="uptimecheck_icmp", etl_config="bk_standard")
    assert inventory_module.source_scene(source) == "uptimecheck"


def test_log_source_uses_explicit_source_or_table_naming():
    assert inventory_module.is_log_source("7_bklog_synthetic", [])
    assert inventory_module.is_log_source("unrelated", ["7_bklog.synthetic"])
    assert inventory_module.is_log_source("space_42_bklog_synthetic", [])
    assert inventory_module.is_log_source("unrelated", ["space_42_bklog.synthetic"])
    assert not inventory_module.is_log_source("space_42_bkapm_trace_synthetic", [])
    assert not inventory_module.is_log_source("synthetic", ["synthetic.table"])


@pytest.mark.parametrize("partial", [True, False])
def test_query_preflight_uses_unify_query(mocker, settings, partial):
    settings.DEFAULT_BKDATA_BIZ_ID = 2
    remote = mocker.patch.object(
        prerequisites.api.unify_query, "query_data_by_promql", return_value={"series": [], "is_partial": partial}
    )
    direct = mocker.patch.object(prerequisites.api.bkdata, "query_data")
    result = prerequisites.check_unify_query_api()
    assert result["success"] is (not partial)
    assert result["sample_query_verified"] is False
    assert remote.call_args.kwargs["promql"] == "vector(1)"
    assert remote.call_args.kwargs["bk_biz_ids"] == ["2"]
    direct.assert_not_called()


def test_query_preflight_failure_is_reported(mocker):
    mocker.patch.object(prerequisites.api.unify_query, "query_data_by_promql", side_effect=RuntimeError("unavailable"))
    assert prerequisites.check_unify_query_api()["success"] is False


def test_query_preflight_reports_embedded_route_error(mocker):
    mocker.patch.object(
        prerequisites.api.unify_query,
        "query_data_by_promql",
        return_value={"series": [], "status": {"code": "SPACE_TABLE_ID_FIELD_IS_NOT_EXISTS", "message": "missing"}},
    )
    assert prerequisites.check_unify_query_api()["success"] is False

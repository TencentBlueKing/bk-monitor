"""合成对象验证选择边界、重入和独立验收，不连接外部环境。"""

import importlib
import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

migration = importlib.import_module("metadata.service.upgrade_v4.migration")
verification = importlib.import_module("metadata.service.upgrade_v4.verification")


def item(data_id, biz=1, scene="custom-metric"):
    return {
        "data_id": data_id,
        "scenes": [scene],
        "state": "pending",
        "target_storage": {"type": "vm"},
        "reasons": [],
        "etl_config": "bk_standard_v2_time_series",
        "tables": [{"table_id": "synthetic.table", "biz_id": biz, "enabled": True}],
        "consumers": [],
    }


def test_selector_intersects_scope_but_preserves_shared_tables():
    shared = item(1)
    shared["tables"].append({"table_id": "synthetic.other", "biz_id": 2, "enabled": True})
    chosen = migration.select_items([shared, item(2, biz=3)], biz_ids=[2], data_ids=[1], scenes=["custom-metric"])
    assert chosen == [shared] and len(chosen[0]["tables"]) == 2


def test_partial_failure_can_repeat_original_selection(mocker):
    mocker.patch.object(migration, "resolve_vm", return_value="synthetic_vm")
    calls = []

    def migrate(value, vm, **kwargs):
        calls.append(value["data_id"])
        if calls == [1]:
            raise RuntimeError("interrupted after remote apply")
        return {"table_ids": ["synthetic.table"], "spaces": []}

    mocker.patch.object(migration, "migrate_item", side_effect=migrate)
    first = migration.migrate_items([item(1), item(2)])
    second = migration.migrate_items([item(1), item(2)])
    assert not first["success"] and first["results"][1]["success"]
    assert second["success"] and calls == [1, 2, 1, 2]


def test_default_and_explicit_vm_resolution(mocker):
    queryset = mocker.patch.object(migration.models.ClusterInfo.objects, "filter").return_value
    queryset.get.return_value = SimpleNamespace(cluster_name="target")
    assert migration.resolve_vm() == "target"
    queryset.get.assert_called_with(is_default_cluster=True)
    migration.resolve_vm("other")
    queryset.get.assert_called_with(cluster_name="other")


def test_log_exclusion_never_invokes_migration(mocker):
    metric = mocker.patch.object(migration.metrics, "migrate_metric")
    row = item(1, scene="log")
    row.update(state="excluded", reasons=["owned by log platform"])
    assert migration.migrate_item(row, "vm")["skipped"]
    metric.assert_not_called()


def test_standard_metric_explicit_vm_is_passed_through(mocker):
    metric = mocker.patch.object(migration.metrics, "migrate_metric", return_value={})
    migration.migrate_item(item(1), "other_vm")
    metric.assert_called_once_with(1, vm_cluster_name="other_vm", bcs_cluster_id=None)


def test_nested_partial_scene_error_is_retained(mocker):
    mocker.patch.object(migration, "resolve_vm", return_value="vm")
    mocker.patch.object(
        migration.plugins, "migrate_plugins", return_value={"results": [{"success": False, "error": "bad"}]}
    )
    report = migration.migrate_items([item(1, scene="plugin")])
    assert not report["success"] and report["results"][0]["results"][0]["error"] == "bad"


@pytest.mark.parametrize(
    "result,baseline,state,success",
    [
        ({"components": {"ready": False}}, None, "not_ready", False),
        ({"outputs": [{"state": "error"}]}, None, "query_error", False),
        (
            {"outputs": [{"state": "no_data", "has_data": False}], "kafka": {"state": "has_data"}},
            None,
            "input_without_output",
            False,
        ),
        (
            {"outputs": [{"state": "no_data", "has_data": False}]},
            {"outputs": [{"has_data": False}]},
            "no_data_before_and_after",
            True,
        ),
        (
            {"outputs": [{"state": "no_data", "has_data": False}]},
            {"outputs": [{"has_data": None}]},
            "inconclusive",
            False,
        ),
        (
            {"outputs": [{"state": "no_data", "has_data": False}]},
            {"outputs": [{"has_data": True}]},
            "output_lost",
            False,
        ),
        ({"outputs": [{"state": "has_data", "has_data": True}]}, None, "has_output", True),
    ],
)
def test_assessment_distinguishes_unknown_empty_and_failure(result, baseline, state, success):
    report = verification.assess(result, baseline)
    assert report["state"] == state and report["success"] is success


def test_kafka_stale_sample_not_reported_as_live_input(mocker):
    mocker.patch.object(
        verification,
        "tail_partitions",
        return_value=[{"data": [{"timestamp": (time.time() - 3600) * 1000}]}],
    )
    assert verification.kafka_status(1)["state"] == "stale"


def test_gse_utctime_is_utc_even_when_process_timezone_is_not_utc(monkeypatch):
    import os

    previous = os.environ.get("TZ")
    try:
        monkeypatch.setenv("TZ", "Asia/Shanghai")
        time.tzset()
        expected = datetime(2020, 1, 2, 3, 4, 5, tzinfo=timezone.utc).timestamp()
        assert verification.payload_times({"data": {"utctime": "2020-01-02 03:04:05"}}) == [expected]
    finally:
        if previous is None:
            monkeypatch.delenv("TZ", raising=False)
        else:
            monkeypatch.setenv("TZ", previous)
        time.tzset()


@pytest.mark.parametrize("state", ["unavailable", "unsupported"])
def test_empty_baseline_does_not_pass_unknown_current_output(state):
    result = {"outputs": [{"state": state, "has_data": None}]}
    baseline = {"outputs": [{"state": "no_data", "has_data": False}]}
    assert verification.assess(result, baseline) == {
        "state": "inconclusive",
        "success": False,
        "reason": "基线未知或未检查，不能宣告数据验收通过",
    }


def test_baseline_influx_unknown_is_not_zero_samples(mocker):
    table = SimpleNamespace(bk_tenant_id="system", table_id="synthetic.table", default_storage="influxdb")
    mocker.patch.object(verification.models.ResultTable.objects, "get", return_value=table)
    mocker.patch.object(verification.models.AccessVMRecord.objects, "filter").return_value.last.return_value = None
    report = verification.output_status(table.table_id, start=0, end=1, before_migration=True)
    assert report["state"] == "unavailable" and report["has_data"] is None


def test_empty_kafka_before_and_after_allows_empty_vm_with_unavailable_influx():
    result = {"kafka": {"state": "no_data"}, "outputs": [{"state": "no_data", "has_data": False}]}
    baseline = {"kafka": {"state": "no_data"}, "outputs": [{"state": "unavailable", "has_data": None}]}
    assert verification.assess(result, baseline)["state"] == "no_input_before_and_after"
    assert verification.assess(result, baseline)["success"]


@pytest.mark.parametrize("value,has_data", [(0, True), (2, True), (None, False)])
@pytest.mark.parametrize("biz_id", [0, 2])
def test_vm_query_uses_unify_query_and_retains_zero_samples(mocker, settings, value, has_data, biz_id):
    settings.ENABLE_MULTI_TENANT_MODE = False
    table = SimpleNamespace(bk_tenant_id="system", bk_biz_id=biz_id, table_id="synthetic.table")
    record = SimpleNamespace(vm_cluster_id=7)
    mocker.patch.object(verification.models.ClusterInfo.objects, "get", return_value=SimpleNamespace(cluster_name="vm"))
    query = mocker.patch.object(
        verification.api.unify_query,
        "query_data",
        return_value={
            "series": [{"columns": ["_time", "_value"], "values": [[100, value]]}],
            "is_partial": False,
        },
    )
    direct = mocker.patch.object(verification.api.bkdata, "query_data")
    assert verification.vm_status(table, record, 0, 100)["has_data"] is has_data
    assert query.call_args.kwargs["space_uid"] == ("bkcc__2" if biz_id else None)
    assert query.call_args.kwargs["query_list"][0]["table_id"] == table.table_id
    assert query.call_args.kwargs["query_list"][0]["is_regexp"] is True
    assert query.call_args.kwargs["query_list"][0]["function"] == [{"method": "count", "dimensions": []}]
    direct.assert_not_called()


def test_custom_metric_filter_does_not_include_apm_or_container_metrics():
    own = item(1)
    apm = item(2)
    apm["scenes"] = ["apm", "custom-metric"]
    container = item(3)
    container["scenes"] = ["container", "custom-metric"]
    assert migration.select_items([own, apm, container], scenes=["custom-metric"]) == [own]


def test_component_check_is_single_read_and_keeps_pending_reason(mocker):
    common = importlib.import_module("metadata.service.upgrade_v4.common")
    component = SimpleNamespace(name="synthetic", namespace="bkmonitor", kind="DataId")
    mocker.patch.object(common.DataIdConfig.objects, "filter", return_value=[component])
    mocker.patch.object(common.models.DataLink.objects, "filter", return_value=[])
    query = mocker.patch.object(
        common.api.bkdata,
        "get_data_link",
        create=True,
        return_value={"status": {"phase": "Pending", "message": "synthetic wait"}},
    )
    result = common.check_data_link(1)
    assert result["components"][0]["status"] == "Pending"
    assert result["components"][0]["message"] == "synthetic wait"
    assert query.call_count == 1


def test_kafka_probe_checks_cold_and_active_partitions_without_commits(mocker):
    import sys

    probe = importlib.import_module("metadata.service.upgrade_v4.kafka_probe")
    consumer = mocker.Mock()
    consumer.list_topics.return_value = SimpleNamespace(
        topics={"synthetic": SimpleNamespace(error=None, partitions={0: None, 1: None, 2: None})}
    )
    consumer.get_watermark_offsets.side_effect = [(0, 2), (0, 0), (0, 4)]
    old, recent = time.time() - 3600, time.time()

    def message(partition, offset, timestamp):
        return SimpleNamespace(
            error=lambda: None,
            partition=lambda: partition,
            offset=lambda: offset,
            value=lambda: json.dumps({"time": timestamp}).encode(),
        )

    consumer.poll.side_effect = [message(0, 1, old), message(2, 3, recent)]
    factory = mocker.Mock(return_value=consumer)
    mocker.patch.dict(
        sys.modules,
        {
            "confluent_kafka": SimpleNamespace(
                Consumer=factory,
                KafkaException=RuntimeError,
                TopicPartition=lambda topic, partition, offset=None: (topic, partition, offset),
            )
        },
    )
    mocker.patch.object(probe, "source_connection", return_value=("synthetic", {"enable.auto.commit": False}))
    samples = probe.tail_partitions(1)
    assert len(samples) == 2 and max(verification.payload_times(samples)) == recent
    assert consumer.assign.call_args_list == [mocker.call([("synthetic", 0, 1)]), mocker.call([("synthetic", 2, 3)])]
    consumer.subscribe.assert_not_called()
    consumer.commit.assert_not_called()
    consumer.close.assert_called_once()


def test_kafka_probe_failure_is_not_empty_input(mocker):
    mocker.patch.object(verification, "tail_partitions", side_effect=TimeoutError("synthetic read timeout"))
    report = verification.kafka_status(1)
    assert report["state"] == "error" and report["has_data"] is None


@pytest.mark.parametrize("field,value,count", [("perf", [], 0), ("processes", None, 0), ("perf", [{}], 1)])
def test_process_payload_counts_records_separately_from_messages(mocker, settings, field, value, count):
    settings.PROCESS_PERF_DATAID = 71
    settings.PROCESS_PORT_DATAID = 72
    mocker.patch.object(verification, "tail_partitions", return_value=[{"time": time.time(), "data": {field: value}}])
    report = verification.kafka_status(71 if field == "perf" else 72)
    assert report["has_data"] and report["sample_record_count"] == count
    result = verification.assess({"kafka": report, "outputs": [{"state": "no_data", "has_data": False}]})
    assert result["state"] == ("no_records_observed" if count == 0 else "input_without_output")
    assert not result["success"]


def test_unknown_process_payload_is_not_zero_records(mocker, settings):
    settings.PROCESS_PERF_DATAID = 71
    mocker.patch.object(verification, "tail_partitions", return_value=[{"time": time.time(), "data": {}}])
    assert "sample_record_count" not in verification.kafka_status(71)


def test_uptime_explicit_missing_task_is_not_silent_success(mocker):
    uptime = importlib.import_module("metadata.service.upgrade_v4.uptimecheck")
    from monitor_web.models.uptime_check import UptimeCheckTask

    query = mocker.patch.object(UptimeCheckTask.objects, "filter").return_value
    query.filter.return_value.order_by.return_value.values_list.return_value = []
    with pytest.raises(ValueError, match="不存在"):
        uptime._tasks([123], None)
    UptimeCheckTask.objects.filter.assert_called_once_with(is_deleted=False)


def test_future_payload_timestamp_is_not_recent_input(mocker):
    mocker.patch.object(verification, "tail_partitions", return_value=[{"timestamp": time.time() + 3600}])
    kafka = verification.kafka_status(1)
    assert kafka["state"] == "future_time"
    result = verification.assess({"kafka": kafka, "outputs": [{"state": "no_data", "has_data": False}]})
    assert result["state"] == "input_time_invalid" and not result["success"]


@pytest.mark.parametrize("kafka_count", [0, 1, 2])
def test_kafka_probe_ignores_non_kafka_routes(mocker, settings, kafka_count):
    from metadata.service.upgrade_v4 import kafka_probe

    settings.ENABLE_MULTI_TENANT_MODE = False
    routes = [{"stream_to": {"stream_to_id": 10, "redis": {}}}]
    routes.extend(
        {"stream_to": {"stream_to_id": 20 + i, "kafka": {"topic_name": f"synthetic_{i}"}}} for i in range(kafka_count)
    )
    mocker.patch.object(kafka_probe.api.gse, "query_route", return_value=[{"route": routes}])
    streams = mocker.patch.object(
        kafka_probe.api.gse,
        "query_stream_to",
        return_value=[{"kafka": {"storage_address": [{"ip": "localhost", "port": 9092}]}}],
    )
    if kafka_count != 1:
        with pytest.raises(ValueError, match="路由缺失或有多个目标"):
            kafka_probe.source_connection(1)
        streams.assert_not_called()
    else:
        topic, options = kafka_probe.source_connection(1)
        assert topic == "synthetic_0"
        assert streams.call_args.kwargs["condition"]["stream_to_id"] == 20
        assert options["enable.auto.commit"] is False
        assert options["enable.auto.offset.store"] is False


@pytest.mark.parametrize("code", ["SPACE_TABLE_ID_FIELD_IS_NOT_EXISTS", "QUERY_TS_PARTIAL"])
def test_output_rejects_embedded_query_error(code):
    with pytest.raises(ValueError, match=code):
        verification.require_complete_query({"series": [], "status": {"code": code, "message": "synthetic"}})


def test_public_table_query_is_single_tenant_only(settings):
    settings.ENABLE_MULTI_TENANT_MODE = True
    with pytest.raises(ValueError, match="单租户"):
        verification.query_space(SimpleNamespace(bk_biz_id=0))


@pytest.mark.parametrize("error", ["data/query_route: not found", "Kafka topic 元数据不可用"])
def test_existing_input_problem_never_hides_a_regression(error):
    kafka = {"state": "error", "error": error}
    before = {"kafka": kafka, "outputs": [{"has_data": None}]}
    current = {"kafka": kafka, "outputs": [{"state": "no_data", "has_data": False}]}
    assert verification.assess(current, before)["state"] == "existing_input_issue"
    assert verification.assess(current, before)["success"]
    assert not verification.assess(current)["success"]
    assert not verification.assess({**current, "components": {"ready": False}}, before)["success"]
    assert not verification.assess({**current, "outputs": [{"state": "error"}]}, before)["success"]
    assert verification.assess(current, {**before, "outputs": [{"has_data": True}]})["state"] == "output_lost"
    unknown = {"state": "error", "error": "timeout"}
    assert not verification.assess({**current, "kafka": unknown}, {"kafka": unknown})["success"]


@pytest.mark.parametrize("error", ["data/query_route: not found", "Kafka topic 元数据不可用"])
def test_existing_input_issue_with_shared_es_output_keeps_transfer(error):
    from metadata.service.upgrade_v4.workflow import verified_sources

    output = {"table_id": "synthetic.event", "storage": "elasticsearch", "state": "has_data", "has_data": True}
    baseline = {"data_id": 1, "kafka": {"state": "error", "error": error}, "outputs": [output]}
    current = {**baseline, "components": {"ready": True}}
    current["assessment"] = verification.assess(current, baseline)
    assert current["assessment"]["success"]
    assert verified_sources([item(1, scene="custom-event")], {"results": [current]}) == []
    assert current["assessment"]["state"] == "existing_input_issue"

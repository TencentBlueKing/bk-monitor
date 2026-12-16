"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import copy
import json
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import Mock, patch

import fakeredis
import pytest
import redis
from fakeredis import FakeServer

from alarm_backends.core.cache import key
from alarm_backends.core.control.mixins.detect import DetectMixin
from alarm_backends.service.access.data import processor as access
from alarm_backends.service.access.data.processor import AccessDataProcess
from alarm_backends.service.detect import DataPoint, acd_batch as batch
from alarm_backends.service.detect.process import DetectProcess
from alarm_backends.service.detect import tasks


class TestItem(DetectMixin):
    __test__ = False


@pytest.fixture
def item(settings):
    settings.ACD_SINGLE_TIMESTAMP_STRATEGY_IDS = [101]
    result = TestItem()
    result.id = 201
    result.bk_tenant_id = "system"
    result.name, result.unit = "test", ""
    result.data_sources, result.data_type_labels = [], set()
    result.expression, result.functions = "a", []
    result.query = SimpleNamespace(
        is_partial=False, metrics=[{"field": "value"}], dimensions=["cluster", "logical_tag", "partition_id"]
    )
    result.metric_ids = set()
    result.item_config = {"query_md5": "synthetic"}
    result.no_data_config = {"is_enabled": False}
    result.query_configs = [{"intelligent_detect": {"use_sdk": True}, "agg_interval": 60}]
    result.algorithms = [
        {
            "type": "AbnormalCluster",
            "level": 2,
            "config": {"group": ["cluster", "logical_tag"], "args": {"$sensitivity": 5}},
        },
        {"type": "Threshold", "level": 2, "config": [[{"method": "lt", "threshold": 10}]]},
    ]
    result.algorithm_connectors = {2: "and"}
    result.strategy = SimpleNamespace(
        use_api_sdk=True,
        id=101,
        strategy_id=101,
        scenario="os",
        notice={},
        priority=None,
        priority_group_key=None,
        strategy_group_key="synthetic",
        bk_biz_id=1,
        name="synthetic",
        config={"is_enabled": True, "detects": [{"level": 2, "connector": "and"}]},
        items=[result],
        snapshot_key="test-snapshot",
        gen_strategy_snapshot=Mock(),
    )
    return result


def record(task="task", partition="0", timestamp=600, cluster="c", value=100):
    dims = {"cluster": cluster, "logical_tag": task, "partition_id": partition}
    return {
        "record_id": f"{cluster}_{task}_{partition}.{timestamp}",
        "dimensions": dims,
        "dimension_fields": list(dims),
        "time": timestamp,
        "value": value,
        "values": {},
        "access_time": 500,
    }


def response(request, anomaly=False):
    return [
        {
            **row,
            "is_anomaly": int(anomaly and row["value"] < 10),
            "cluster": json.dumps({"partition_id": row["partition_id"]}),
            "upper_bound": 120,
            "lower_bound": 80,
        }
        for row in request["data"]
    ]


@pytest.fixture
def queue(item):
    # The global Redis mock hides constructor arguments from fakeredis signature inspection.
    with patch("redis.Redis", redis.client.Redis):
        client = fakeredis.FakeRedis(server=FakeServer(), decode_responses=True)
    target = key.DATA_LIST_KEY.get_key(strategy_id=101, item_id=201)
    client.delete(target)
    with (
        patch.object(key.DATA_LIST_KEY, "_cache", client),
        patch.object(key.DATA_SIGNAL_KEY, "_cache", client),
        patch.object(key.ACCESS_RUN_TIMESTAMP_KEY, "_cache", client),
    ):
        yield client, target


def accessed(row, duplicate=False):
    return SimpleNamespace(
        data=row,
        time=row["time"],
        is_duplicate=duplicate,
        is_retains=defaultdict(lambda: True),
        inhibitions=defaultdict(bool),
    )


def producer(item, records):
    proc = AccessDataProcess("synthetic")
    proc.items, proc.record_list = [item], records
    proc.acd_batches = batch.enabled(proc.items)
    return proc


def consumer(item):
    with patch("alarm_backends.service.detect.process.Strategy", return_value=item.strategy):
        return DetectProcess("101", inline_trigger_enabled=False)


@pytest.mark.parametrize(
    "value,is_anomaly,expected", [(0, True, 1), (9, True, 1), (10, True, 0), (200, True, 0), (0, False, 0)]
)
def test_original_algorithm_threshold_and_partition_requests_are_unchanged(item, queue, value, is_anomaly, expected):
    from alarm_backends.service.detect.strategy.abnormal_cluster import AbnormalCluster

    rows = [record(partition="0", value=value), record(partition="1", value=100)]

    def predict(**request):
        result = response(request)
        result[0]["is_anomaly"] = int(is_anomaly)
        return result

    with (
        patch.object(AbnormalCluster, "PREDICT_FUNC", side_effect=predict) as remote,
        patch.object(item, "_update_monitor_d_checkpoint") as checkpoints,
    ):
        original = item.detect([DataPoint(copy.deepcopy(r), item) for r in rows])
        proc = producer(item, [accessed(r) for r in copy.deepcopy(rows)])
        proc._push(item, proc.record_list)
        detect = consumer(item)
        detect.pull_data(item)
        detect.handle_data(item)
        actual = detect.outputs[item.id]
    assert len(original) == len(actual) == expected
    assert remote.call_count == 2
    assert remote.call_args_list[0] == remote.call_args_list[1]
    assert remote.call_args.kwargs["predict_args"]["cluster"] == "partition_id"
    assert {r["partition_id"] for r in remote.call_args.kwargs["data"]} == {"0", "1"}
    assert [r["data"]["record_id"] for r in actual] == [r["data"]["record_id"] for r in original]
    assert [r["anomaly"]["2"]["anomaly_message"] for r in actual] == [
        r["anomaly"]["2"]["anomaly_message"] for r in original
    ]
    assert checkpoints.call_count == 2


def test_interleaved_peers_and_one_timestamp_per_task(item, queue):
    client, channel = queue
    rows = [accessed(record(partition=str(p), timestamp=t)) for p in range(3) for t in range(60, 1860, 60)]
    proc = producer(item, rows)
    proc._push(item, rows)
    for t in range(60, 1860, 60):
        detect = consumer(item)
        detect.pull_data(item)
        points = detect.inputs[item.id]
        assert [p.time for p in points] == [t] * 3
        assert {p.dimensions["partition_id"] for p in points} == {"0", "1", "2"}
        assert all(batch.SIZE not in p.as_dict() for p in points)
        assert detect.is_busy == (t != 1800)
    assert not client.exists(channel)


@pytest.mark.parametrize("bad", [2, 0, -1, "invalid"])
def test_damaged_batch_skipped_before_next_header(item, queue, bad):
    client, channel = queue
    client.lpush(channel, json.dumps({batch.SIZE: bad, **record()}))
    rows = [accessed(record(timestamp=660))]
    producer(item, rows)._push(item, rows)
    detect = consumer(item)
    detect.pull_data(item)
    assert detect.inputs[item.id] == []
    assert detect.is_busy and detect.acd_batch
    assert client.llen(channel) == 1
    detect = consumer(item)
    detect.pull_data(item)
    assert [p.time for p in detect.inputs[item.id]] == [660]


def test_legacy_backlog_stops_at_first_boundary(item, queue):
    client, channel = queue
    client.lpush(channel, json.dumps(record(timestamp=1)))
    rows = [accessed(record())]
    producer(item, rows)._push(item, rows)
    detect = consumer(item)
    detect.pull_data(item)
    assert [p.time for p in detect.inputs[item.id]] == [1]
    assert detect.is_busy
    assert client.llen(channel) == 1


def test_opt_in_requires_isolated_sdk_outlier(item, settings):
    assert batch.enabled([item])
    assert not batch.enabled([item, item])
    settings.ACD_SINGLE_TIMESTAMP_STRATEGY_IDS = []
    assert not batch.enabled([item])
    settings.ACD_SINGLE_TIMESTAMP_STRATEGY_IDS = [102]
    assert not batch.enabled([item])
    settings.ACD_SINGLE_TIMESTAMP_STRATEGY_IDS = [101]
    item.strategy.use_api_sdk = False
    assert not batch.enabled([item])
    item.strategy.use_api_sdk = True
    item.algorithms = [{"type": "Threshold"}]
    assert not batch.enabled([item])


@pytest.mark.parametrize("selected", [True, False])
def test_backlog_stays_on_worker(selected):
    with (
        patch.object(tasks, "DetectProcess") as ctor,
        patch.object(tasks, "metrics"),
        patch.object(tasks.run_detect, "apply_async") as normal,
        patch.object(tasks.run_detect_with_sdk, "apply_async") as sdk,
    ):
        ctor.return_value.is_busy = True
        ctor.return_value.acd_batch = selected
        tasks.run_detect("101")
        assert normal.call_count == int(not selected)
        assert sdk.call_count == int(selected)


@pytest.mark.parametrize("failed", [False, True])
def test_access_checkpoint_and_dedupe_follow_successful_enqueue(item, queue, failed):
    row = accessed(record())
    row.items = [item]
    proc = producer(item, [row])
    proc.dup_obj = Mock()
    with (
        patch.object(proc, "_limit_records_by_time_points", return_value=([row], 600, set())),
        patch.object(proc, "_update_checkpoint", return_value=600) as checkpoint,
        patch.object(proc, "_can_merge_access_detect", return_value=False),
        patch.object(proc, "_push", side_effect=ConnectionError if failed else None) as enqueue,
    ):
        if failed:
            with pytest.raises(ConnectionError):
                proc.push()
            proc.dup_obj.refresh_cache.assert_not_called()
            checkpoint.assert_not_called()
        else:
            proc.push()
            proc.dup_obj.refresh_cache.assert_called_once()
            checkpoint.assert_called_once_with(600)
        enqueue.assert_called_once()


def test_allowlist_is_default_off_and_limited_to_eight(settings):
    from bkmonitor.define.global_config import ADVANCED_OPTIONS
    from rest_framework.exceptions import ValidationError

    field = ADVANCED_OPTIONS["ACD_SINGLE_TIMESTAMP_STRATEGY_IDS"]
    assert field.default == []
    assert field.run_validation(list(range(1, 9))) == list(range(1, 9))
    with pytest.raises(ValidationError):
        field.run_validation(list(range(1, 10)))


@pytest.mark.parametrize("selected", [True, False])
def test_new_partition_restores_only_its_timestamp_peers(item, settings, selected):
    settings.ACD_SINGLE_TIMESTAMP_STRATEGY_IDS = [101] if selected else []
    proc = producer(item, [])
    rows = [
        {"_time_": t, "_result_": 1, "logical_tag": "a", "cluster": "c", "partition_id": part}
        for t, part in [(60, "old"), (120, "old"), (120, "new")]
    ]
    rows.extend([{**rows[1], "logical_tag": "b"}, {**rows[1], "cluster": "other"}])
    with (
        patch.object(access, "Duplicate") as duplicate,
        patch.object(access, "calculate_record_id", side_effect=lambda row, _: (row["partition_id"], row["_time_"])),
    ):
        duplicate.return_value.is_duplicate_by_id.side_effect = lambda rid, t: rid == "old"
        proc.filter_duplicates(rows)
    assert [r.time for r in proc.record_list] == ([120, 120] if selected else [120])
    if selected:
        assert proc.record_list[-1].clean().data["replaces_check_result"] is True


@pytest.mark.parametrize("partial", [True, False])
def test_sort_before_access_fanout_and_skip_partial_query(item, settings, partial):
    proc = producer(item, [])
    settings.ACCESS_DATA_BATCH_PROCESS_THRESHOLD = 1
    proc.from_timestamp, proc.until_timestamp = 0, 600
    item.query.is_partial = partial
    rows = [{"_time_": t} for t in (120, 60, 120, 60)]
    with (
        patch.object(proc, "_check_circuit_breaking_before_pull", return_value=False),
        patch.object(proc, "get_query_time_range"),
        patch.object(proc, "query_data", return_value=rows),
        patch.object(proc, "send_batch_data", return_value=[]) as split,
        patch.object(proc, "filter_duplicates"),
        patch.object(access, "get_node_by_strategy_id", return_value=SimpleNamespace(node_alias="test")),
    ):
        if partial:
            with pytest.raises(ValueError, match="partial"):
                proc.pull()
            split.assert_not_called()
        else:
            proc.pull()
            assert [r["_time_"] for r in split.call_args.args[0]] == [60, 60, 120, 120]


def test_oversized_timestamp_is_not_partially_published(item, queue, settings):
    client, channel = queue
    settings.SQL_MAX_LIMIT = 1
    rows = [accessed(record(partition=p)) for p in ("a", "b")]
    with pytest.raises(ValueError, match="batch size"):
        producer(item, rows)._push(item, rows)
    assert not client.exists(channel)


def test_original_queue_remains_readable_when_disabled(item, queue, settings):
    client, channel = queue
    rows = [accessed(record(timestamp=t)) for t in (60, 120)]
    producer(item, rows)._push(item, rows)
    settings.ACD_SINGLE_TIMESTAMP_STRATEGY_IDS = []
    detect = consumer(item)
    detect.pull_data(item)
    assert [p.time for p in detect.inputs[item.id]] == [60, 120]
    assert not client.exists(channel)


def test_split_writes_are_atomic(item, queue):
    client, channel = queue
    rows = [accessed(record(partition=str(i))) for i in range(5)]
    with patch.object(batch, "CHUNK", 2), patch.object(client, "pipeline", wraps=client.pipeline) as pipeline:
        producer(item, rows)._push(item, rows)
        pipeline.assert_called_once_with(transaction=True)
    assert client.llen(channel) == 5
    detect = consumer(item)
    detect.pull_data(item)
    assert [p.dimensions["partition_id"] for p in detect.inputs[item.id]] == list("01234")


@pytest.mark.parametrize("times,expected", [([60, 120, 120], [60]), ([120, 120, 180], [180]), ([120, 120], [])])
def test_size_limit_does_not_stall_successful_timestamps(item, queue, settings, times, expected):
    settings.SQL_MAX_LIMIT = 1
    rows = [accessed(record(timestamp=t)) for t in times]
    for row in rows:
        row.items = [item]
    proc = producer(item, rows)
    proc.dup_obj = Mock(strategy_id=None)
    proc.max_queried_data_time = max(times)
    with (
        patch.object(access, "Checkpoint") as checkpoint,
        patch.object(proc, "_can_merge_access_detect", return_value=False),
        patch.object(proc, "_push_noise_data"),
    ):
        checkpoint.return_value.get.return_value = 30
        proc.push()
        checkpoint.return_value.set.assert_called_once_with(max(expected or [30]))
    assert queue[0].llen(queue[1]) == len(expected)
    proc.dup_obj.pending_to_add.pop.assert_called_once()


def test_replayed_anomaly_only_signals_once(item, queue):
    client, _ = queue
    channel = key.ANOMALY_LIST_KEY.get_key(strategy_id=101, item_id=item.id)
    client.delete(channel, f"{channel}.acd.600")
    with (
        patch.object(key.ANOMALY_LIST_KEY, "_cache", client),
        patch.object(DetectProcess, "publish_anomaly_signals") as signal,
    ):
        for level in ("2", "2", "1"):
            detect = consumer(item)
            detect.acd_item_id = item.id
            detect.outputs[item.id] = [{"data": record(), "anomaly": {level: {"anomaly_id": "id." + level}}}]
            detect.push_data()
        assert signal.call_count == 2
        assert client.llen(channel) == 2
        assert client.ttl(f"{channel}.acd.600") > 0


@pytest.mark.parametrize(
    "case,expected",
    [
        ("success", 180),
        ("missing", 60),
        ("empty", 60),
        ("oversized", 180),
        ("failed", 60),
        ("limited", 120),
        ("duplicate", 60),
        ("legacy", 60),
        ("first_failed", 0),
    ],
)
def test_split_progress_uses_only_contiguous_successes(item, case, expected):
    proc = producer(item, [])
    proc.acd_split = True
    proc.batch_timestamp, proc.batch_count = 42, 3
    results = [
        {
            "sub_task_id": f"42.{i}",
            "result": True,
            "process_counts": {"acd_checkpoint": {"time": 60 * i, "complete": True}},
            "error": "",
        }
        for i in (1, 2, 3)
    ]
    if case in ("empty", "oversized"):
        results[1]["process_counts"]["acd_checkpoint"].update(time=0, oversized=case == "oversized")
    elif case == "missing":
        results.pop(1)
    elif case == "failed":
        results[1]["result"] = False
    elif case == "first_failed":
        results[0]["result"] = False
    elif case == "limited":
        results[1]["process_counts"]["acd_checkpoint"]["complete"] = False
    elif case == "duplicate":
        results.append(results[1])
    elif case == "legacy":
        results[1]["process_counts"].clear()
    with patch.object(access, "Checkpoint") as checkpoint:
        checkpoint.return_value.get.return_value = 30
        proc.batch_log(results[::-1])
        if expected:
            checkpoint.return_value.set.assert_called_once_with(expected)
        else:
            checkpoint.return_value.set.assert_not_called()


def test_duplicate_only_subtask_reports_previously_delivered_time(item, queue):
    proc = producer(item, [])
    proc.sub_task_id = "42.2"
    proc.max_queried_data_time = 120
    proc.dup_obj = Mock()
    with patch.object(proc, "_can_merge_access_detect", return_value=False):
        proc.push()
    assert proc.process_counts["acd_checkpoint"] == {"time": 120, "complete": True, "oversized": False}

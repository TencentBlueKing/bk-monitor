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
from contextlib import ExitStack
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
from alarm_backends.service.detect import DataPoint, timestamp_batch as batch
from alarm_backends.service.detect.process import DetectProcess
from alarm_backends.service.detect import tasks


class TestItem(DetectMixin):
    __test__ = False


@pytest.fixture
def item(settings):
    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = [101]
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
    result.item_config = {"query_md5": "single_timestamp:101:synthetic"}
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
    client.flushall()
    # These synthetic sources have completed the explicit pre-upgrade producer drain.
    for group in ("shared", "original", "independent"):
        client.sadd(key.ACCESS_BATCH_PENDING_KEY.get_key(strategy_group_key=group), "tracked")
    target = key.DATA_LIST_KEY.get_key(strategy_id=101, item_id=201)
    with (
        patch.object(key.DATA_LIST_KEY, "_cache", client),
        patch.object(key.DATA_SIGNAL_KEY, "_cache", client),
        patch.object(key.ACCESS_RUN_TIMESTAMP_KEY, "_cache", client),
        patch.object(key.ACCESS_BATCH_PENDING_KEY, "_cache", client),
        patch.object(key.ACCESS_BATCH_DATA_KEY, "_cache", client),
        patch("alarm_backends.core.lock.Cache", return_value=client),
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
    proc.sub_task_id = None
    return proc


def consumer(item):
    with patch("alarm_backends.service.detect.process.Strategy", return_value=item.strategy):
        return DetectProcess("101", inline_trigger_enabled=False)


def test_thirty_windows_preserve_all_groups_and_cross_old_point_limit(item, queue, settings):
    client, target = queue
    settings.SQL_MAX_LIMIT = 10
    rows = [
        accessed(record(cluster=c, task=g, partition=str(p), timestamp=t))
        for t in range(600, 2400, 60)
        for c in ("a", "b")
        for g in ("x", "y")
        for p in range(3)
    ]
    proc = producer(item, rows)
    proc._push(item, rows)
    assert client.llen(target) == 30
    received = []
    for t in range(600, 2400, 60):
        detect = consumer(item)
        detect.pull_data(item)
        points = detect.inputs[item.id]
        assert len(points) == 12 > settings.SQL_MAX_LIMIT
        assert {p.timestamp for p in points} == {t}
        assert {
            (p.dimensions["cluster"], p.dimensions["logical_tag"], p.dimensions["partition_id"]) for p in points
        } == {(c, g, str(p)) for c in ("a", "b") for g in ("x", "y") for p in range(3)}
        assert detect.is_busy == (t < 2340)
        received.extend(p.record_id for p in points)
    assert len(received) == len(set(received)) == len(rows)
    assert client.llen(target) == 0


def test_duplicate_peers_are_kept_but_unchanged_times_are_not_requeued(item, queue):
    client, target = queue
    changed = accessed(record(partition="new"))
    peer = accessed(record(partition="old"), duplicate=True)
    old_time = accessed(record(timestamp=540), duplicate=True)
    proc = producer(item, [changed, peer, old_time])
    proc._push(item, [changed])
    rows = batch.unpack(json.loads(client.lindex(target, -1)))
    assert {r["dimensions"]["partition_id"] for r in rows} == {"new", "old"}
    assert {r["time"] for r in rows} == {600}


def test_filter_duplicates_retains_seen_peers_for_selected_only(item, settings):
    points = [
        {"_time_": 600, "_result_": 100, "cluster": "a", "logical_tag": "x", "partition_id": p} for p in ("old", "new")
    ]
    duplicate = Mock()
    duplicate.is_duplicate_by_id.side_effect = lambda rid, t: rid.endswith("old")
    with (
        patch.object(access, "Duplicate", return_value=duplicate),
        patch.object(access, "calculate_record_id", side_effect=lambda r, i: (r["partition_id"], 600)),
    ):
        for selected in (True, False):
            settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = [101] if selected else []
            proc = producer(item, [])
            proc.batch_timestamp = 1
            proc.filter_duplicates(points)
            assert len(proc.record_list) == (2 if selected else 1)
            assert sum(r.is_duplicate for r in proc.record_list) == int(selected)


@pytest.mark.parametrize("partial,subtask", [(True, None), (False, "old-batch")])
def test_partial_or_old_access_subtask_cannot_enqueue(item, queue, partial, subtask):
    client, target = queue
    row = accessed(record())
    proc = producer(item, [row])
    proc.sub_task_id, item.query.is_partial = subtask, partial
    with pytest.raises(ValueError, match="sliced/partial"):
        proc._push(item, [row])
    assert client.llen(target) == 0


def test_legacy_backlog_blocks_cutover_without_removing_points(item, queue):
    client, target = queue
    client.lpush(target, json.dumps(record()))
    with pytest.raises(ValueError, match="Drain legacy"):
        consumer(item).pull_data(item)
    proc = producer(item, [accessed(record())])
    with pytest.raises(ValueError, match="Drain legacy"):
        proc._push(item, proc.record_list)
    assert client.llen(target) == 1


@pytest.mark.parametrize(
    "payload",
    [
        {batch.BATCH_FIELD: 600, "records": []},
        {batch.BATCH_FIELD: 600, "records": [record(timestamp=660)]},
        {batch.BATCH_FIELD: 600, "records": [None]},
    ],
)
def test_bad_envelope_stays_in_queue(item, queue, payload):
    client, target = queue
    client.lpush(target, json.dumps(payload))
    with pytest.raises(ValueError):
        consumer(item).pull_data(item)
    assert client.llen(target) == 1


def test_nonselected_keeps_old_queue_behavior_and_rollback_requires_drain(item, queue, settings):
    client, target = queue
    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = []
    proc = producer(item, [accessed(record(timestamp=t)) for t in (600, 660)])
    proc._push(item, proc.record_list)
    detect = consumer(item)
    detect.pull_data(item)
    assert {p.timestamp for p in detect.inputs[item.id]} == {600, 660}
    assert client.llen(target) == 0
    client.lpush(target, json.dumps({batch.BATCH_FIELD: 600, "records": [record()]}))
    with pytest.raises(ValueError, match="before disabling"):
        consumer(item).pull_data(item)
    assert client.llen(target) == 1


@pytest.mark.parametrize("selected", [True, False])
def test_next_task_uses_existing_aiops_queue_only_for_selected(item, settings, selected):
    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = [101] if selected else []
    with (
        patch.object(tasks, "DetectProcess", return_value=Mock(is_busy=True, strategy=item.strategy)),
        patch.object(tasks.run_detect_with_sdk, "apply_async") as sdk,
        patch.object(tasks.run_detect, "apply_async") as legacy,
    ):
        tasks.run_detect_with_sdk("101")
    assert sdk.call_count == int(selected)
    assert legacy.call_count == int(not selected)


def test_empty_allowlist_and_mixed_access_groups(item, settings):
    assert batch.access_enabled([item])
    with pytest.raises(ValueError, match="share"):
        batch.access_enabled([item, SimpleNamespace(strategy=SimpleNamespace(id=102))])
    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = []
    assert not batch.access_enabled([object()])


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


@pytest.mark.parametrize("selected,partial", [(True, False), (True, True), (False, False)])
def test_access_never_slices_selected_timestamp_before_pack(item, settings, selected, partial):
    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = [101] if selected else []
    settings.ACCESS_DATA_BATCH_PROCESS_THRESHOLD = 1
    item.query.is_partial = partial
    proc = producer(item, [])
    proc.from_timestamp, proc.until_timestamp = 0, 600
    rows = [{"sample": 1}, {"sample": 2}]
    with (
        patch.object(proc, "_check_circuit_breaking_before_pull", return_value=False),
        patch.object(proc, "get_query_time_range"),
        patch.object(proc, "query_data", return_value=rows),
        patch.object(proc, "send_batch_data", return_value=rows) as split,
        patch.object(proc, "filter_duplicates") as filtered,
        patch.object(access, "get_node_by_strategy_id", return_value=SimpleNamespace(node_alias="test")),
    ):
        if partial:
            with pytest.raises(ValueError, match="Partial"):
                proc.pull()
            filtered.assert_not_called()
        else:
            proc.pull()
            filtered.assert_called_once_with(rows)
        assert split.call_count == int(not selected)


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

    field = ADVANCED_OPTIONS["DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS"]
    assert field.default == []
    assert field.run_validation(list(range(1, 9))) == list(range(1, 9))
    with pytest.raises(ValidationError):
        field.run_validation(list(range(1, 10)))


@pytest.mark.parametrize("change", ["items", "algorithm", "sdk"])
def test_unsupported_strategy_cannot_enter_timestamp_mode(item, change):
    if change == "items":
        item.strategy.items = [item, item]
    elif change == "algorithm":
        item.algorithms = [{"type": "IntelligentDetect"}]
    else:
        item.query_configs[0]["intelligent_detect"]["use_sdk"] = False
    with pytest.raises(ValueError, match="requires"):
        batch.access_enabled([item])


def capacity_key(item):
    return key.DATA_BATCH_CAPACITY_KEY.get_key(strategy_id=item.strategy.id, item_id=item.id)


@pytest.mark.parametrize("limit", ["points", "bytes", "messages"])
def test_queue_capacity_rejects_entire_enqueue_and_recovers_after_consumption(item, queue, settings, limit):
    client, target = queue
    first = producer(item, [accessed(record())])
    first._push(item, first.record_list)
    stats_key = capacity_key(item)
    before = client.hgetall(stats_key)
    if limit == "points":
        settings.DETECT_BATCH_QUEUE_MAX_POINTS = 2
    elif limit == "bytes":
        settings.DETECT_BATCH_QUEUE_MAX_BYTES = int(client.hget(stats_key, "bytes")) * 2
    else:
        settings.DETECT_BATCH_QUEUE_MAX_MESSAGES = 2
    following = producer(item, [accessed(record(timestamp=t)) for t in (660, 720)])
    with pytest.raises(ValueError, match="capacity"):
        following._push(item, following.record_list)
    assert client.hgetall(stats_key) == before
    assert client.llen(target) == 1
    consumer(item).pull_data(item)
    assert not client.exists(stats_key)
    following._push(item, following.record_list)
    assert client.llen(target) == 2
    assert int(client.hget(stats_key, "points")) == 2


@pytest.mark.parametrize("limit", ["points", "bytes"])
def test_oversized_complete_group_is_rejected_without_partial_enqueue(item, queue, settings, limit):
    client, target = queue
    rows = [accessed(record(partition=str(p))) for p in range(3)]
    if limit == "points":
        settings.DETECT_BATCH_MAX_POINTS = 2
    else:
        settings.DETECT_BATCH_MAX_BYTES = 10
    with pytest.raises(ValueError, match="capacity"):
        producer(item, rows)._push(item, rows)
    assert client.llen(target) == 0 and not client.exists(capacity_key(item))


def test_capacity_failure_does_not_advance_checkpoint_or_duplicate_state(item, queue, settings):
    settings.DETECT_BATCH_MAX_POINTS = 1
    rows = [accessed(record(partition=str(p))) for p in range(2)]
    for row in rows:
        row.items = [item]
    proc = producer(item, rows)
    proc.dup_obj = Mock()
    with (
        patch.object(proc, "_limit_records_by_time_points", return_value=(rows, 600, set())),
        patch.object(proc, "_update_checkpoint") as checkpoint,
    ):
        with pytest.raises(ValueError, match="capacity"):
            proc.push()
    checkpoint.assert_not_called()
    proc.dup_obj.refresh_cache.assert_not_called()
    assert queue[0].llen(queue[1]) == 0


def test_capacity_counts_points_and_utf8_bytes_and_uses_queue_ttl(item, queue):
    client, target = queue
    rows = [accessed(record(task="合成", partition=str(p), timestamp=t)) for t in (600, 660) for p in range(2)]
    producer(item, rows)._push(item, rows)
    stats_key = capacity_key(item)
    expected_bytes = sum(len(v.encode() if isinstance(v, str) else v) for v in client.lrange(target, 0, -1))
    assert [int(client.hget(stats_key, field)) for field in ("messages", "points", "bytes")] == [2, 4, expected_bytes]
    assert abs(client.ttl(stats_key) - client.ttl(target)) <= 1
    oldest = client.lindex(target, -1)
    oldest_size = len(oldest.encode() if isinstance(oldest, str) else oldest)
    consumer(item).pull_data(item)
    assert [int(client.hget(stats_key, field)) for field in ("messages", "points", "bytes")] == [
        1,
        2,
        expected_bytes - oldest_size,
    ]


def test_missing_capacity_counters_fail_closed_without_consuming(item, queue):
    client, target = queue
    rows = [accessed(record())]
    producer(item, rows)._push(item, rows)
    client.delete(capacity_key(item))
    with pytest.raises(ValueError, match="accounting"):
        consumer(item).pull_data(item)
    with pytest.raises(ValueError, match="accounting"):
        producer(item, rows)._push(item, rows)
    assert client.llen(target) == 1


def test_capacity_rebuilt_when_empty_queue_has_orphan_counter(item, queue):
    client, target = queue
    client.hset(capacity_key(item), mapping={"messages": 99, "points": 99, "bytes": 99})
    rows = [accessed(record())]
    producer(item, rows)._push(item, rows)
    assert int(client.hget(capacity_key(item), "points")) == 1
    assert int(client.hget(capacity_key(item), "messages")) == 1
    assert client.llen(target) == 1


def test_concurrent_enqueues_cannot_exceed_capacity(item, queue, settings):
    from concurrent.futures import ThreadPoolExecutor

    client, target = queue
    settings.DETECT_BATCH_QUEUE_MAX_POINTS = 1
    packet = {batch.BATCH_FIELD: 600, "records": [record()]}

    def enqueue(_):
        try:
            batch.enqueue(client, target, capacity_key(item), [packet], 60)
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(4) as pool:
        outcomes = list(pool.map(enqueue, range(4)))
    assert sum(outcomes) == 1
    assert client.llen(target) == 1
    assert int(client.hget(capacity_key(item), "points")) == 1


@pytest.mark.parametrize("sdk", [False, True])
def test_continuation_preserves_original_worker_class(item, settings, sdk):
    item.strategy.use_api_sdk = sdk
    with (
        patch.object(
            tasks, "DetectProcess", return_value=SimpleNamespace(is_busy=True, strategy=item.strategy, process=Mock())
        ),
        patch.object(tasks.run_detect_with_sdk, "apply_async") as aiops,
        patch.object(tasks.run_detect, "apply_async") as normal,
    ):
        tasks.run_detect("101")
    assert aiops.call_count == int(sdk)
    assert normal.call_count == int(not sdk)


def test_point_algorithm_can_use_generic_batches_without_changing_results(item, queue):
    item.algorithms = [item.algorithms[1]]
    item.query_configs[0]["intelligent_detect"]["use_sdk"] = False
    assert batch.access_enabled([item])
    rows = [record(partition="0", value=9), record(partition="1", value=10)]
    with patch.object(item, "_update_monitor_d_checkpoint"):
        original = item.detect([DataPoint(copy.deepcopy(r), item) for r in rows])
        proc = producer(item, [accessed(r) for r in rows])
        proc._push(item, proc.record_list)
        detect = consumer(item)
        detect.pull_data(item)
        detect.handle_data(item)
    assert len(original) == len(detect.outputs[item.id]) == 1
    assert original[0]["data"]["record_id"] == detect.outputs[item.id][0]["data"]["record_id"]


def test_shared_query_gets_distinct_access_and_checkpoint_identities(item, settings):
    from alarm_backends.core.cache.strategy import StrategyCacheManager
    from alarm_backends.core.control.checkpoint import Checkpoint

    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = [101, 102]
    strategies = []
    for sid in (101, 102, 103, 104):
        strategy = {
            "id": sid,
            "bk_biz_id": 1,
            "update_time": 600,
            "create_time": 600,
            "items": [
                {
                    "id": sid + 100,
                    "target": [[]],
                    "expression": "a",
                    "algorithms": [],
                    "query_configs": [
                        {
                            "data_source_label": "prometheus",
                            "data_type_label": "time_series",
                            "promql": "synthetic_metric",
                            "agg_interval": 60,
                        }
                    ],
                }
            ],
        }
        assert StrategyCacheManager.handle_strategy(strategy)
        strategies.append(strategy)
    groups = [s["items"][0]["query_md5"] for s in strategies]
    assert len(set(groups)) == 3 and groups[2] == groups[3]
    assert groups[2] == StrategyCacheManager.get_query_md5(1, strategies[2]["items"][0])
    assert len({Checkpoint(g)._key for g in groups}) == 3


def test_stale_shared_access_group_keeps_unselected_strategy_running(item, settings):
    legacy = copy.copy(item)
    legacy.id = 202
    legacy.strategy = SimpleNamespace(id=102, items=[legacy])
    legacy.item_config = {"query_md5": "legacy-query"}
    item.item_config = {"query_md5": "single_timestamp:101:legacy-query"}
    group = {"101": [201], "102": [202]}
    with (
        patch.object(access.StrategyCacheManager, "get_strategy_group_detail", return_value=group),
        patch.object(access, "Strategy", side_effect=lambda sid: item.strategy if sid == 101 else legacy.strategy),
    ):
        assert AccessDataProcess("legacy-query").items == [legacy]
        assert AccessDataProcess(batch.access_group_key("legacy-query", 101)).items == [item]
    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = []
    assert batch.access_group_key("legacy-query", 101) == "legacy-query"
    assert batch.matches_access_group(101, "single_timestamp:101:legacy-query")
    assert not batch.matches_access_group(102, "single_timestamp:101:legacy-query")


def test_batch_limits_reject_invalid_configuration():
    from bkmonitor.define.global_config import ADVANCED_OPTIONS
    from rest_framework.exceptions import ValidationError

    for name in (
        "DETECT_BATCH_MAX_POINTS",
        "DETECT_BATCH_MAX_BYTES",
        "DETECT_BATCH_QUEUE_MAX_POINTS",
        "DETECT_BATCH_QUEUE_MAX_BYTES",
        "DETECT_BATCH_QUEUE_MAX_MESSAGES",
    ):
        with pytest.raises(ValidationError):
            ADVANCED_OPTIONS[name].run_validation(0)


def test_capacity_script_resolves_strategy_router_before_eval(item):
    from alarm_backends.core.storage.redis_cluster import RedisProxy

    proxy = RedisProxy("queue")
    client = Mock()
    client.eval.return_value = [1, 1, 1, 10]
    target = key.DATA_LIST_KEY.get_key(strategy_id=item.strategy.id, item_id=item.id)
    with (
        patch.object(proxy, "get_client", return_value=client) as get_client,
        patch("alarm_backends.core.storage.redis_cluster.get_node_by_strategy_id", return_value="node") as route,
    ):
        batch._run_script(proxy, batch.ENQUEUE, target, capacity_key(item), 60)
    route.assert_called_once_with(item.strategy.id)
    get_client.assert_called_once_with("node")
    client.eval.assert_called_once_with(batch.ENQUEUE, 2, target, capacity_key(item), 60)


def test_consumer_limit_reduction_preserves_queued_complete_timestamp(item, queue, settings):
    rows = [accessed(record(partition=str(p))) for p in range(2)]
    producer(item, rows)._push(item, rows)
    settings.DETECT_BATCH_MAX_POINTS = 1
    with pytest.raises(ValueError, match="capacity"):
        consumer(item).pull_data(item)
    assert queue[0].llen(queue[1]) == 1
    assert int(queue[0].hget(capacity_key(item), "points")) == 2


def test_access_isolation_preserves_cross_strategy_target_suppression():
    from alarm_backends.core.cache.strategy import StrategyCacheManager

    strategies = [
        {
            "id": sid,
            "bk_biz_id": 1,
            "items": [
                {
                    "query_md5": group,
                    "target": [[{"field": "synthetic"}]],
                    "query_configs": [{"data_source_label": "prometheus", "data_type_label": "time_series"}],
                }
            ],
        }
        for sid, group in ((101, "single_timestamp:101:shared"), (102, "shared"))
    ]
    with (
        patch("alarm_backends.core.cache.strategy.api.cmdb.get_mainline_object_topo", return_value=[]),
        patch("alarm_backends.core.cache.strategy.TargetShieldProcessor") as shield,
    ):
        StrategyCacheManager.add_target_shield_condition(strategies)
    shield.assert_called_once_with(strategies, [])
    assert shield.return_value.insert_target.call_count == 2


def test_consumer_rejects_unsupported_algorithm_after_configuration_change(item, queue):
    rows = [accessed(record())]
    producer(item, rows)._push(item, rows)
    item.algorithms = [{"type": "IntelligentDetect"}]
    with pytest.raises(ValueError, match="supported algorithm"):
        consumer(item).pull_data(item)
    assert queue[0].llen(queue[1]) == 1


def test_refresh_preserves_isolated_state_after_batch_format_is_disabled(item, queue, settings):
    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager

    client, _ = queue
    strategies = []
    for sid in (101, 102):
        strategies.append(
            {
                "id": sid,
                "bk_biz_id": 1,
                "update_time": 600,
                "create_time": 600,
                "items": [
                    {
                        "id": sid + 100,
                        "target": [[]],
                        "expression": "a",
                        "algorithms": [],
                        "query_configs": [
                            {
                                "data_source_label": "prometheus",
                                "data_type_label": "time_series",
                                "promql": "synthetic_metric",
                                "agg_interval": 60,
                            }
                        ],
                    }
                ],
            }
        )
    with patch.object(Manager, "cache", client), patch.object(Manager, "add_source_identity"):
        for strategy in strategies:
            assert Manager.handle_strategy(strategy)
        Manager.refresh_strategy(strategies)
        selected, legacy = [s["items"][0]["query_md5"] for s in strategies]
        assert Manager.get_strategy_group_detail(selected)["101"] == [201]
        assert "102" not in Manager.get_strategy_group_detail(selected)
        assert Manager.get_strategy_group_detail(legacy)["102"] == [202]
        assert "101" not in Manager.get_strategy_group_detail(legacy)
        settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = []
        for strategy in strategies:
            assert Manager.handle_strategy(strategy)
        Manager.refresh_strategy(strategies)
        assert Manager.get_strategy_group_detail(selected)["101"] == [201]
        assert "101" not in Manager.get_strategy_group_detail(legacy)
        assert Manager.get_strategy_group_detail(legacy)["102"] == [202]


@pytest.mark.parametrize("lookback", [9, 15, 30, 100])
def test_seen_lookback_times_do_not_exclude_new_complete_groups(item, queue, settings, lookback):
    settings.ACCESS_DATA_MAX_TIME_POINTS = 10
    item.data_type_labels = {"time_series"}
    old = [accessed(record(timestamp=600 + t * 60), duplicate=True) for t in range(lookback + 1)]
    latest = old[-1].time + 60
    rows = old + [
        accessed(record(timestamp=latest, partition="seen"), duplicate=True),
        accessed(record(timestamp=latest, partition="late")),
    ]
    for row in rows:
        row.items = [item]
    proc = producer(item, rows)
    proc.dup_obj = Mock()
    with (
        patch.object(proc, "_push_noise_data"),
        patch.object(proc, "_update_checkpoint", return_value=latest) as checkpoint,
    ):
        proc.push()
    payload = json.loads(queue[0].lindex(queue[1], -1))
    assert payload[batch.BATCH_FIELD] == latest
    assert {r["dimensions"]["partition_id"] for r in payload["records"]} == {"seen", "late"}
    assert queue[0].llen(queue[1]) == 1
    assert {r.time for r in proc.record_list} == {latest}
    checkpoint.assert_called_once()


def test_late_timestamp_cannot_move_selected_checkpoint_backwards(item):
    proc = producer(item, [accessed(record(timestamp=600))])
    checkpoint = Mock()
    checkpoint.get.return_value = 1200
    with patch.object(access, "Checkpoint", return_value=checkpoint):
        assert proc._update_checkpoint(600) == 1200
    checkpoint.set.assert_called_once_with(1200)


@pytest.mark.parametrize("limit", ["points", "bytes", "messages"])
def test_capacity_prefix_commits_only_accepted_times_and_resumes(item, queue, settings, limit):
    from alarm_backends.service.access.data.duplicate import Duplicate

    client, target = queue
    item.data_type_labels = {"time_series"}
    rows = [accessed(record(timestamp=t, partition=str(p))) for t in (600, 660, 720) for p in range(2)]
    for row in rows:
        row.items = [item]
    sample = json.dumps({batch.BATCH_FIELD: 600, "records": [r.data for r in rows[:2]]})
    if limit == "points":
        settings.DETECT_BATCH_QUEUE_MAX_POINTS = 4
    elif limit == "bytes":
        settings.DETECT_BATCH_QUEUE_MAX_BYTES = len(sample.encode()) * 2
    else:
        settings.DETECT_BATCH_QUEUE_MAX_MESSAGES = 2
    proc = producer(item, rows)
    with patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", client):
        proc.dup_obj = Duplicate(proc.strategy_group_key, strategy_id=item.strategy.id)
        for row in rows:
            proc.dup_obj.add_record_by_id(row.data["record_id"], row.time)
        with (
            patch.object(proc, "_push_noise_data"),
            patch.object(proc, "_update_checkpoint", return_value=660) as checkpoint,
        ):
            proc.push()
        checkpoint.assert_called_once_with(660)
        assert [json.loads(v)[batch.BATCH_FIELD] for v in client.lrange(target, 0, -1)] == [660, 600]
        future = key.ACCESS_DUPLICATE_KEY.get_key(strategy_group_key=proc.strategy_group_key, dt_event_time=720)
        assert not client.exists(future)
        assert {r.time for r in proc.record_list} == {600, 660}
        consumer(item).pull_data(item)
        consumer(item).pull_data(item)
        following = producer(item, rows[4:])
        following.dup_obj = Duplicate(following.strategy_group_key, strategy_id=item.strategy.id)
        for row in rows[4:]:
            following.dup_obj.add_record_by_id(row.data["record_id"], row.time)
        with (
            patch.object(following, "_push_noise_data"),
            patch.object(following, "_update_checkpoint", return_value=720),
        ):
            following.push()
        assert json.loads(client.lindex(target, -1))[batch.BATCH_FIELD] == 720
        assert client.scard(future) == 2


def test_filled_queue_does_not_commit_any_new_progress(item, queue, settings):
    settings.DETECT_BATCH_QUEUE_MAX_MESSAGES = 1
    rows = [accessed(record())]
    producer(item, rows)._push(item, rows)
    new = accessed(record(timestamp=660))
    new.items = [item]
    proc = producer(item, [new])
    proc.dup_obj = Mock()
    with patch.object(proc, "_update_checkpoint") as checkpoint:
        with pytest.raises(ValueError, match="no capacity"):
            proc.push()
    checkpoint.assert_not_called()
    proc.dup_obj.refresh_cache.assert_not_called()
    assert queue[0].llen(queue[1]) == 1


def test_state_handoff_copies_dedupe_before_cursor_and_never_rewinds_target(queue):
    client, _ = queue
    source, target = "original", "single_timestamp:101:original"
    old_cursor = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=source)
    new_cursor = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=target)
    old_seen = key.ACCESS_DUPLICATE_KEY.get_key(strategy_group_key=source, dt_event_time=600)
    new_seen = key.ACCESS_DUPLICATE_KEY.get_key(strategy_group_key=target, dt_event_time=600)
    client.set(old_cursor, 600, ex=3600)
    client.sadd(old_seen, "synthetic-a", "synthetic-b")
    client.expire(old_seen, 120)
    with (
        patch.object(key.STRATEGY_CHECKPOINT_KEY, "_cache", client),
        patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", client),
    ):
        batch.inherit_access_state(source, target, 102, 101)
        assert int(client.get(new_cursor)) == 600
        assert client.smembers(new_seen) == client.smembers(old_seen)
        assert 0 < client.ttl(new_seen) <= 120
        client.set(new_cursor, 660, ex=3600)
        client.delete(old_seen)
        batch.inherit_access_state(source, target, 102, 101)
        assert int(client.get(new_cursor)) == 660 and client.scard(new_seen) == 2
        assert int(client.get(old_cursor)) == 600


def test_failed_state_copy_never_publishes_target_checkpoint(queue):
    client, _ = queue
    source, target = "original", "single_timestamp:101:original"
    old_cursor = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=source)
    new_cursor = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=target)
    old_seen = key.ACCESS_DUPLICATE_KEY.get_key(strategy_group_key=source, dt_event_time=600)
    client.set(old_cursor, 600, ex=3600)
    client.sadd(old_seen, "synthetic")
    client.expire(old_seen, 120)
    with (
        patch.object(key.STRATEGY_CHECKPOINT_KEY, "_cache", client),
        patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", client),
    ):
        with patch.object(client, "pipeline", side_effect=ConnectionError):
            with pytest.raises(ConnectionError):
                batch.inherit_access_state(source, target, 101, 101)
        assert client.get(new_cursor) is None
        batch.inherit_access_state(source, target, 101, 101)
        assert int(client.get(new_cursor)) == 600


def test_refresh_inherits_state_from_original_shared_group_before_publication(queue, settings):
    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager

    client, _ = queue
    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = [102]
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, "shared", json.dumps({"101": [201], "102": [202], "bk_biz_id": 1}))
    strategies = [{"id": 102, "bk_biz_id": 1, "items": [{"id": 202, "query_md5": "single_timestamp:102:shared"}]}]
    with (
        patch.object(Manager, "cache", client),
        patch.object(Manager, "add_source_identity"),
        patch("alarm_backends.core.cache.strategy.inherit_access_state") as inherit,
    ):
        inherit.side_effect = ConnectionError
        Manager.refresh_strategy(strategies)
        assert strategies[0]["items"][0]["query_md5"] == "shared"
        assert client.hget(Manager.STRATEGY_GROUP_CACHE_KEY, "single_timestamp:102:shared") is None
        inherit.side_effect = None
        Manager.refresh_strategy(strategies)
        assert inherit.call_args.args == ("shared", "single_timestamp:102:shared", 101, 102, 60, 1)
        assert inherit.call_args.kwargs["replace_unpublished"] is True
        assert Manager.get_strategy_group_detail("single_timestamp:102:shared")["102"] == [202]


def test_cold_start_with_thirty_timestamps_drains_through_capacity_prefixes(item, queue, settings):
    from alarm_backends.service.access.data.duplicate import Duplicate

    client, target = queue
    settings.DETECT_BATCH_QUEUE_MAX_MESSAGES = 2
    item.data_type_labels = {"time_series"}
    times = list(range(600, 2400, 60))
    pending = [accessed(record(timestamp=t, partition=str(p))) for t in times for p in range(3)]
    for row in pending:
        row.items = [item]
    checkpoints, delivered = [], []
    with patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", client):
        while pending:
            proc = producer(item, pending)
            proc.dup_obj = Duplicate(proc.strategy_group_key, strategy_id=item.strategy.id)
            for row in pending:
                proc.dup_obj.add_record_by_id(row.data["record_id"], row.time)
            with (
                patch.object(proc, "_push_noise_data"),
                patch.object(
                    proc,
                    "_update_checkpoint",
                    side_effect=lambda t: checkpoints.append(t or max(r.time for r in proc.record_list))
                    or checkpoints[-1],
                ),
            ):
                proc.push()
            assert client.llen(target) == 2
            for _ in range(2):
                raw = client.lindex(target, -1)
                payload = json.loads(raw)
                assert len(payload["records"]) == 3
                delivered.append(payload[batch.BATCH_FIELD])
                consumer(item).pull_data(item)
            pending = [row for row in pending if row.time > checkpoints[-1]]
    assert delivered == times
    assert checkpoints == times[1::2]
    assert client.llen(target) == 0 and not client.exists(capacity_key(item))


def test_source_progress_change_aborts_handoff_until_source_is_quiescent(queue):
    client, _ = queue
    source, target = "original", "single_timestamp:101:original"
    old_cursor = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=source)
    new_cursor = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=target)
    old_seen = key.ACCESS_DUPLICATE_KEY.get_key(strategy_group_key=source, dt_event_time=600)
    client.set(old_cursor, 600, ex=3600)
    client.sadd(old_seen, "synthetic")
    client.expire(old_seen, 120)
    original_pipeline = client.pipeline

    def racing_pipeline(*args, **kwargs):
        pipeline = original_pipeline(*args, **kwargs)
        execute = pipeline.execute

        def advance():
            result = execute()
            client.set(old_cursor, 660, ex=3600)
            return result

        pipeline.execute = advance
        return pipeline

    with (
        patch.object(key.STRATEGY_CHECKPOINT_KEY, "_cache", client),
        patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", client),
    ):
        with patch.object(client, "pipeline", side_effect=racing_pipeline):
            with pytest.raises(ValueError, match="Drain source"):
                batch.inherit_access_state(source, target, 101, 101)
        assert client.get(new_cursor) is None
        batch.inherit_access_state(source, target, 101, 101)
        assert int(client.get(new_cursor)) == 660


def test_active_access_writer_blocks_handoff_and_publication(queue):
    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager
    from alarm_backends.core.lock.service_lock import service_lock

    client, _ = queue
    source, target = "shared", "single_timestamp:101:shared"
    old_cursor = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=source)
    new_cursor = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=target)
    client.set(old_cursor, 600)
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, source, json.dumps({"101": [201], "102": [202]}))
    strategies = [{"id": 101, "bk_biz_id": 1, "items": [{"id": 201, "query_md5": target}]}]
    with (
        patch.object(Manager, "cache", client),
        patch.object(Manager, "add_source_identity"),
        patch.object(key.STRATEGY_CHECKPOINT_KEY, "_cache", client),
        patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", client),
    ):
        with service_lock(key.SERVICE_LOCK_ACCESS, strategy_group_key=source):
            # The writer has changed dedupe but has not committed its cursor yet.
            client.sadd(key.ACCESS_DUPLICATE_KEY.get_key(strategy_group_key=source, dt_event_time=660), "late")
            Manager.refresh_strategy(strategies)
            assert strategies[0]["items"][0]["query_md5"] == source
            assert client.get(new_cursor) is None
            assert not client.hexists(Manager.STRATEGY_GROUP_CACHE_KEY, target)
            client.set(old_cursor, 660)
        Manager.refresh_strategy(strategies)
        assert int(client.get(new_cursor)) == 660
        assert client.smembers(key.ACCESS_DUPLICATE_KEY.get_key(strategy_group_key=target, dt_event_time=660)) == {
            "late"
        }


def test_failed_group_publication_recopies_latest_source_before_retry(queue):
    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager

    client, _ = queue
    source, target = "shared", "single_timestamp:101:shared"
    source_cursor = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=source)
    target_cursor = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=target)
    lock_key = key.SERVICE_LOCK_ACCESS.get_key(strategy_group_key=source)
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, source, json.dumps({"101": [201], "102": [202]}))
    client.set(source_cursor, 600)
    strategies = [
        {"id": sid, "bk_biz_id": 1, "items": [{"id": sid + 100, "query_md5": group}]}
        for sid, group in [(101, target), (102, source)]
    ]
    original_pipeline = client.pipeline
    fail = True

    def publishing_pipeline(*args, **kwargs):
        pipeline = original_pipeline(*args, **kwargs)
        execute = pipeline.execute

        def publish():
            is_publication = any(
                cmd[0][0] == "HSET" and len(cmd[0]) > 2 and cmd[0][2] == target for cmd in pipeline.command_stack
            )
            if is_publication and not client.hexists(Manager.STRATEGY_GROUP_CACHE_KEY, target):
                assert client.get(lock_key) is not None
                if fail:
                    raise ConnectionError("synthetic cache publication failure")
            return execute()

        pipeline.execute = publish
        return pipeline

    with (
        patch.object(Manager, "cache", client),
        patch.object(Manager, "add_source_identity"),
        patch.object(key.STRATEGY_CHECKPOINT_KEY, "_cache", client),
        patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", client),
        patch.object(client, "pipeline", side_effect=publishing_pipeline),
    ):
        Manager.refresh_strategy(strategies)
        assert int(client.get(target_cursor)) == 600
        assert not client.hexists(Manager.STRATEGY_GROUP_CACHE_KEY, target)
        assert client.get(lock_key) is None
        client.set(source_cursor, 660)
        client.sadd(key.ACCESS_DUPLICATE_KEY.get_key(strategy_group_key=source, dt_event_time=660), "new-peer")
        fail = False
        Manager.refresh_strategy(strategies)
        assert int(client.get(target_cursor)) == 660
        assert client.smembers(key.ACCESS_DUPLICATE_KEY.get_key(strategy_group_key=target, dt_event_time=660)) == {
            "new-peer"
        }
        assert client.hexists(Manager.STRATEGY_GROUP_CACHE_KEY, target)
        assert Manager.get_strategy_group_detail(source)[batch.DUPLICATE_ROUTE_FIELD] == 101
        client.set(target_cursor, 720)
        Manager.refresh_strategy(strategies)
        assert int(client.get(target_cursor)) == 720
        assert Manager.get_strategy_group_detail(source)[batch.DUPLICATE_ROUTE_FIELD] == 101


def test_handoff_lost_lock_never_publishes_cursor(queue):
    from core.errors.alarm_backends import LockError

    client, _ = queue
    source, target = "shared", "single_timestamp:101:shared"
    client.set(key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=source), 600)
    lock = Mock()
    lock.refresh.side_effect = [True, True, True, False]
    with (
        patch.object(key.STRATEGY_CHECKPOINT_KEY, "_cache", client),
        patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", client),
    ):
        with pytest.raises(LockError, match="lost its source lock"):
            batch.inherit_access_state(source, target, 101, 101, source_lock=lock)
    assert client.get(key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=target)) is None


@pytest.mark.parametrize("published", [False, True])
def test_unselected_access_keeps_original_duplicate_route_after_split(item, queue, published):
    from alarm_backends.core.storage.redis_cluster import RedisProxy

    client, _ = queue
    item.strategy.id = 102
    item.item_config = {"query_md5": "shared"}
    group = {"101": [301], "102": [item.id]}
    if published:
        group = {"102": [item.id], batch.DUPLICATE_ROUTE_FIELD: 101}
    seen = key.ACCESS_DUPLICATE_KEY.get_key(strategy_group_key="shared", dt_event_time=600)
    client.sadd(seen, "synthetic-seen")
    proxy = RedisProxy("queue")
    other_node = Mock()
    other_node.smembers.return_value = set()
    with (
        patch.object(access.StrategyCacheManager, "get_strategy_group_detail", return_value=group),
        patch.object(
            access, "Strategy", side_effect=lambda sid: item.strategy if sid == 102 else SimpleNamespace(items=[])
        ),
        patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", proxy),
        patch("alarm_backends.core.storage.redis_cluster.get_node_by_strategy_id", side_effect=lambda sid: sid),
        patch.object(proxy, "get_client", side_effect=lambda node: client if node == 101 else other_node),
    ):
        proc = AccessDataProcess("shared")
        proc.filter_duplicates([])
        assert proc.items == [item]
        assert proc.dup_obj.strategy_id == 101
        assert proc.dup_obj.get_record_ids(600) == {"synthetic-seen"}
        other_node.smembers.assert_not_called()


def test_access_scheduler_ignores_duplicate_route_metadata():
    from alarm_backends.service.access.handler import AccessBeater

    beater = AccessBeater(name="access_beater", targets=[102], service=None)
    beater.max_access_data_period = 50
    with (
        patch.object(
            access.StrategyCacheManager,
            "get_all_groups",
            return_value={"shared": json.dumps({"102": [202], batch.DUPLICATE_ROUTE_FIELD: 101})},
        ),
        patch.object(
            access.StrategyCacheManager,
            "get_strategy_by_id",
            return_value={"items": [{"query_configs": [{"agg_interval": 60}]}]},
        ) as get_strategy,
    ):
        beater.refresh_agg_strategy_group_interval()
    get_strategy.assert_called_once_with("102")
    assert beater.interval_map[50] == {"shared"}


def test_two_targets_share_one_source_lock_until_cache_publication(queue):
    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager

    client, _ = queue
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, "shared", json.dumps({"101": [201], "102": [202]}))
    client.set(key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key="shared"), 600)
    strategies = [
        {"id": sid, "bk_biz_id": 1, "items": [{"id": sid + 100, "query_md5": f"single_timestamp:{sid}:shared"}]}
        for sid in (101, 102)
    ]
    with (
        patch.object(Manager, "cache", client),
        patch.object(Manager, "add_source_identity"),
        patch.object(key.STRATEGY_CHECKPOINT_KEY, "_cache", client),
        patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", client),
    ):
        Manager.refresh_strategy(strategies)
        for sid in (101, 102):
            group = f"single_timestamp:{sid}:shared"
            assert Manager.get_strategy_group_detail(group)[str(sid)] == [sid + 100]
            assert int(client.get(key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=group))) == 600
    assert not client.exists(key.SERVICE_LOCK_ACCESS.get_key(strategy_group_key="shared"))


@pytest.mark.parametrize("stale_target", [False, True])
def test_expired_source_does_not_publish_stale_unpublished_target(queue, stale_target):
    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager

    client, _ = queue
    target = "single_timestamp:101:shared"
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, "shared", json.dumps({"101": [201]}))
    if stale_target:
        client.set(key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=target), 600)
    strategies = [{"id": 101, "bk_biz_id": 1, "items": [{"id": 201, "query_md5": target}]}]
    with (
        patch.object(Manager, "cache", client),
        patch.object(Manager, "add_source_identity"),
        patch.object(key.STRATEGY_CHECKPOINT_KEY, "_cache", client),
    ):
        Manager.refresh_strategy(strategies)
        assert Manager.get_strategy_group_detail("shared")["101"] == [201]
        assert strategies[0]["items"][0]["query_md5"] == "shared"
    assert not client.exists(key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=target))
    assert not client.hexists(Manager.STRATEGY_GROUP_CACHE_KEY, target)


@pytest.mark.parametrize("failure", ["access_busy", "lease_lost", "source_missing", "legacy_queue", "detect_busy"])
def test_deferred_group_preserves_legacy_path_without_blocking_other_groups(queue, settings, failure):
    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager
    from alarm_backends.core.lock import RedisLock
    from alarm_backends.core.lock.service_lock import service_lock

    client, data_queue = queue
    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = [101, 103]
    source, destination = "shared", "single_timestamp:101:shared"
    source_cursor = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=source)
    target_cursor = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=destination)
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, source, json.dumps({"101": [201], "102": [202]}))
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, "independent", json.dumps({"103": [203]}))
    client.set(source_cursor, 600)
    client.set(key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key="independent"), 600)
    strategies = [
        {"id": sid, "name": "updated", "bk_biz_id": 1, "items": [{"id": sid + 100, "query_md5": group}]}
        for sid, group in [(101, destination), (102, source), (103, "single_timestamp:103:independent"), (104, "other")]
    ]
    original = copy.deepcopy(strategies[0])
    original["items"][0]["query_md5"] = source
    original["name"] = "before update"
    client.set(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=101), json.dumps(original))
    with (
        patch.object(Manager, "cache", client),
        patch.object(Manager, "add_source_identity"),
        patch.object(key.STRATEGY_CHECKPOINT_KEY, "_cache", client),
        patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", client),
    ):
        with ExitStack() as blockers:
            if failure == "access_busy":
                blockers.enter_context(service_lock(key.SERVICE_LOCK_ACCESS, strategy_group_key=source))
            elif failure == "detect_busy":
                blockers.enter_context(service_lock(key.SERVICE_LOCK_DETECT, strategy_id=101))
            elif failure == "lease_lost":
                refresh = RedisLock.refresh
                lock_name = key.SERVICE_LOCK_ACCESS.get_key(strategy_group_key=source)
                blockers.enter_context(
                    patch.object(RedisLock, "refresh", lambda lock: False if lock.name == lock_name else refresh(lock))
                )
            elif failure == "source_missing":
                client.delete(source_cursor)
                client.set(target_cursor, 540)
            else:
                client.lpush(data_queue, json.dumps(record()))
            Manager.refresh_strategy(strategies)
            assert Manager.get_strategy_group_detail(source)["101"] == [201]
            assert not Manager.get_strategy_group_detail(destination)
            updated = json.loads(client.get(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=101)))
            assert updated == strategies[0]
            assert updated["name"] == "updated"
            assert Manager.get_strategy_group_detail("single_timestamp:103:independent")["103"] == [203]
            assert json.loads(client.get(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=104)))["name"] == "updated"
            if failure == "source_missing":
                assert client.get(target_cursor) is None
        # Once the prerequisite recovers, the same requested configuration can be retried.
        client.delete(data_queue)
        client.set(source_cursor, 660)
        Manager.refresh_strategy(strategies)
        assert Manager.get_strategy_group_detail(destination)["101"] == [201]
        assert Manager.get_strategy_group_detail(source)["102"] == [202]
        assert int(client.get(target_cursor)) == 660


def test_pending_allowlist_uses_legacy_access_and_detection_until_publication(item, queue):
    item.item_config["query_md5"] = "synthetic"
    with (
        patch.object(access.StrategyCacheManager, "get_strategy_group_detail", return_value={"101": [201]}),
        patch.object(access, "Strategy", return_value=item.strategy),
    ):
        proc = AccessDataProcess("synthetic")
        assert proc.items == [item]
    assert not batch.access_enabled([item])
    rows = [accessed(record(timestamp=t)) for t in (600, 660)]
    producer(item, rows)._push(item, rows)
    assert queue[0].llen(queue[1]) == 2
    detect = consumer(item)
    detect.pull_data(item)
    assert {point.timestamp for point in detect.inputs[item.id]} == {600, 660}
    assert queue[0].llen(queue[1]) == 0


def test_detect_reloads_published_format_after_obtaining_its_lock(item, queue):
    old = copy.deepcopy(item.strategy)
    old.items[0].item_config["query_md5"] = "synthetic"
    with patch("alarm_backends.service.detect.process.Strategy", return_value=old):
        detector = DetectProcess("101", inline_trigger_enabled=False)
    rows = [accessed(record())]
    producer(item, rows)._push(item, rows)

    def published(strategy_id):
        assert queue[0].exists(key.SERVICE_LOCK_DETECT.get_key(strategy_id=strategy_id))
        return item.strategy

    with (
        patch("alarm_backends.service.detect.process.Strategy", side_effect=published),
        patch.object(detector, "handle_data"),
        patch.object(detector, "double_check"),
        patch.object(detector, "push_data"),
        patch.object(detector, "run_inline_trigger"),
    ):
        detector.process()
    assert len(detector.inputs[item.id]) == 1
    assert queue[0].llen(queue[1]) == 0


@pytest.mark.parametrize("partial", [False, True])
def test_pending_handoff_publishes_config_and_shared_membership_updates(queue, settings, partial):
    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager

    client, data_queue = queue
    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = [101]
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, "shared", json.dumps({"101": [201], "102": [202]}))
    client.lpush(data_queue, json.dumps(record()))
    strategies = [
        {
            "id": sid,
            "bk_biz_id": 1,
            "name": "changed",
            "items": [{"id": sid + 100, "query_md5": group, "query_configs": [{"agg_interval": interval}]}],
        }
        for sid, group, interval in [(101, "single_timestamp:101:shared", 120), (103, "shared", 180)]
    ]
    strategies[0]["items"][0].update(target=[[{"value": "synthetic-target"}]], algorithms=[{"config": 2}])
    with (
        patch.object(Manager, "cache", client),
        patch.object(Manager, "add_source_identity"),
        patch("alarm_backends.core.cache.strategy.inherit_access_state") as inherit,
    ):
        for _ in range(2):
            Manager.refresh_strategy(strategies, old_groups=["shared"] if partial else None)
            members = Manager.get_strategy_group_detail("shared")
            assert {k for k in members if k.isdigit()} == {"101", "103"}
            assert members["interval_list"] == [120, 180]
            for strategy in strategies:
                assert json.loads(client.get(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=strategy["id"]))) == strategy
            assert strategies[0]["items"][0]["query_md5"] == "shared"
            inherit.assert_not_called()


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("published_private", [False, True])
@pytest.mark.parametrize("new_shared_exists", [False, True])
def test_query_edit_never_loses_scheduling_or_reverts_published_queue_format(
    queue, settings, partial, published_private, new_shared_exists
):
    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager

    client, _ = queue
    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = [101]
    old = "single_timestamp:101:old" if published_private else "old"
    new = "single_timestamp:101:new"
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, old, json.dumps({"101": [201]}))
    if new_shared_exists:
        client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, "new", json.dumps({"102": [202]}))
    strategies = [
        {"id": sid, "bk_biz_id": 1, "items": [{"id": sid + 100, "query_md5": group}]}
        for sid, group in [(101, new), (102, "new")]
    ]
    with (
        patch.object(Manager, "cache", client),
        patch.object(Manager, "add_source_identity"),
        patch.object(key.STRATEGY_CHECKPOINT_KEY, "_cache", client),
        patch("alarm_backends.core.cache.strategy.inherit_access_state", wraps=batch.inherit_access_state) as inherit,
    ):
        for _ in range(2):
            Manager.refresh_strategy(strategies, old_groups=[old, "new"] if partial else None)
            current = json.loads(client.get(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=101)))
            group = current["items"][0]["query_md5"]
            assert group == (new if published_private else "new")
            assert Manager.get_strategy_group_detail(group)["101"] == [201]
            assert Manager.get_strategy_group_detail("new")["102"] == [202]
            assert not Manager.get_strategy_group_detail(old)
            if published_private:
                inherit.assert_not_called()


def test_refresh_snapshot_cannot_overwrite_concurrent_isolation(queue, settings):
    from redis.exceptions import WatchError

    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager

    client, _ = queue
    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = [101]
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, "shared", json.dumps({"101": [201]}))
    strategies = [{"id": 101, "bk_biz_id": 1, "items": [{"id": 201, "query_md5": "single_timestamp:101:shared"}]}]
    published = copy.deepcopy(strategies[0])
    factory = client.pipeline

    def racing_pipeline(*args, **kwargs):
        pipe = factory(*args, **kwargs)
        execute = pipe.execute

        def publish():
            client.hdel(Manager.STRATEGY_GROUP_CACHE_KEY, "shared")
            client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, "single_timestamp:101:shared", json.dumps({"101": [201]}))
            client.set(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=101), json.dumps(published))
            return execute()

        pipe.execute = publish
        return pipe

    with (
        patch.object(Manager, "cache", client),
        patch.object(Manager, "add_source_identity"),
        patch.object(client, "pipeline", side_effect=racing_pipeline),
    ):
        with pytest.raises(WatchError):
            Manager.refresh_strategy(strategies)
        assert json.loads(client.get(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=101))) == published
        assert not Manager.get_strategy_group_detail("shared")
        assert Manager.get_strategy_group_detail("single_timestamp:101:shared")["101"] == [201]


@pytest.mark.parametrize("during_copy", [False, True])
def test_handoff_cannot_overwrite_newer_strategy_configuration(queue, during_copy):
    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager

    client, _ = queue
    target = "single_timestamp:101:shared"
    original = {"id": 101, "bk_biz_id": 1, "items": [{"id": 201, "query_md5": "shared"}]}
    changed = dict(original, name="new configuration")
    detail_key = Manager.CACHE_KEY_TEMPLATE.format(strategy_id=101)
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, "shared", json.dumps({"101": [201]}))
    client.set(detail_key, json.dumps(original if during_copy else changed))

    def change_during_copy(*args, **kwargs):
        client.set(detail_key, json.dumps(changed))
        return True

    with (
        patch.object(Manager, "cache", client),
        patch("alarm_backends.core.cache.strategy.inherit_access_state", side_effect=change_during_copy) as inherit,
    ):
        Manager._isolate_access_groups({"shared": [(original, target)]})
        assert json.loads(client.get(detail_key)) == changed
        assert Manager.get_strategy_group_detail("shared")["101"] == [201]
        assert not Manager.get_strategy_group_detail(target)
        assert inherit.call_count == int(during_copy)


def test_failed_query_publication_preserves_existing_private_group(queue, settings):
    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager

    client, _ = queue
    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = [101]
    old, new = "single_timestamp:101:old", "single_timestamp:101:new"
    original = {"id": 101, "bk_biz_id": 1, "items": [{"id": 201, "query_md5": old}]}
    changed = copy.deepcopy(original)
    changed["items"][0]["query_md5"] = new
    detail_key = Manager.CACHE_KEY_TEMPLATE.format(strategy_id=101)
    client.set(detail_key, json.dumps(original))
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, old, json.dumps({"101": [201]}))
    factory = client.pipeline

    def failing_pipeline(*args, **kwargs):
        pipe = factory(*args, **kwargs)
        pipe.execute = Mock(side_effect=ConnectionError("synthetic publication failure"))
        return pipe

    with (
        patch.object(Manager, "cache", client),
        patch.object(Manager, "add_source_identity"),
        patch.object(client, "pipeline", side_effect=failing_pipeline),
    ):
        with pytest.raises(ConnectionError):
            Manager.refresh_strategy([changed])
        assert json.loads(client.get(detail_key)) == original
        assert Manager.get_strategy_group_detail(old)["101"] == [201]
        assert not Manager.get_strategy_group_detail(new)


def test_handoff_compares_serialized_configuration(queue):
    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager

    client, _ = queue
    target = "single_timestamp:101:shared"
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, "shared", json.dumps({"101": [201]}))
    strategy = {
        "id": 101,
        "bk_biz_id": 1,
        "items": [{"id": 201, "query_md5": target, "synthetic_metadata": {1: ("a", "b")}}],
    }
    with (
        patch.object(Manager, "cache", client),
        patch.object(Manager, "add_source_identity"),
        patch("alarm_backends.core.cache.strategy.inherit_access_state", return_value=True),
    ):
        Manager.refresh_strategy([strategy])
        assert Manager.get_strategy_group_detail(target)["101"] == [201]


@pytest.mark.parametrize("state", ["queued", "running", "unknown"])
def test_legacy_producers_block_handoff_even_when_detection_queue_is_empty(queue, state):
    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager
    from alarm_backends.service.access.data import batch_state

    client, data_queue = queue
    source, target = "shared", "single_timestamp:101:shared"
    index = key.ACCESS_BATCH_PENDING_KEY.get_key(strategy_group_key=source)
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, source, json.dumps({"101": [201]}))
    client.set(key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=source), 600)
    strategy = {"id": 101, "bk_biz_id": 1, "items": [{"id": 201, "query_md5": target}]}
    if state == "unknown":
        client.delete(index)
    else:
        batch_state.register(source, "1.2")
    with (
        ExitStack() as attempts,
        patch.object(Manager, "cache", client),
        patch.object(Manager, "add_source_identity"),
        patch.object(key.STRATEGY_CHECKPOINT_KEY, "_cache", client),
        patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", client),
        patch("alarm_backends.core.cache.strategy.inherit_access_state", wraps=batch.inherit_access_state) as inherit,
    ):
        if state == "running":
            attempts.enter_context(batch_state.track_producer(source, "1.2"))
        Manager.refresh_strategy([strategy])
        assert client.llen(data_queue) == 0
        assert Manager.get_strategy_group_detail(source)["101"] == [201]
        assert not Manager.get_strategy_group_detail(target)
        inherit.assert_not_called()
        if state == "running":
            # A child loaded before handoff still writes legacy points while the source remains published.
            client.lpush(data_queue, json.dumps(record(partition="late-child")))
            attempts.close()
            Manager.refresh_strategy([strategy])
            assert not Manager.get_strategy_group_detail(target)
            client.rpop(data_queue)
            Manager.refresh_strategy([strategy])
            assert Manager.get_strategy_group_detail(target)["101"] == [201]
            with batch_state.track_producer(source, "1.2") as duplicate:
                assert duplicate is None


@pytest.mark.parametrize("initial", [[], ["tracked", "unverified"], ["tracked"]])
def test_initial_drain_requires_explicit_locked_confirmation(queue, initial):
    from django.core.management import call_command
    from django.core.management.base import CommandError

    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager
    from alarm_backends.core.lock.service_lock import service_lock
    from alarm_backends.service.access.data import batch_state

    client, _ = queue
    name = key.ACCESS_BATCH_PENDING_KEY.get_key(strategy_group_key="fresh")
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, "fresh", json.dumps({"101": [201]}))
    if initial:
        client.sadd(name, *initial)
    with patch.object(Manager, "cache", client):
        with pytest.raises(CommandError, match="Verify"):
            call_command("confirm_access_batch_drain", group="fresh")
        with service_lock(key.SERVICE_LOCK_ACCESS, strategy_group_key="fresh"):
            with pytest.raises(CommandError):
                call_command("confirm_access_batch_drain", group="fresh", confirm_drained=True)
        assert client.smembers(name) == set(initial)
        with batch_state.track_producer("fresh"):
            with pytest.raises(CommandError, match="pending"):
                call_command("confirm_access_batch_drain", group="fresh", confirm_drained=True)
        if initial != ["tracked"]:
            with pytest.raises(ValueError, match="unverified"):
                batch_state.require_drained("fresh")
        batch_state.register("fresh", "1.2")
        with pytest.raises(CommandError, match="pending"):
            call_command("confirm_access_batch_drain", group="fresh", confirm_drained=True)
        assert client.sismember(name, "queued:1.2")
        with batch_state.track_producer("fresh", "1.2") as check:
            check()
        call_command("confirm_access_batch_drain", group="fresh", confirm_drained=True)
        batch_state.require_drained("fresh")
        assert client.smembers(name) == {"tracked"}
        assert client.ttl(name) == -1


def test_expired_child_blocks_drain_and_cannot_resume_publishing(queue, item):
    from alarm_backends.service.access.data import batch_state

    client, data_queue = queue
    name = key.ACCESS_BATCH_PENDING_KEY.get_key(strategy_group_key="shared")
    batch_state.register("shared", "1.2")
    with pytest.raises(batch_state.DeliveryBusy), batch_state.track_producer("shared", "1.2") as check:
        lease = f"{name}:queued:1.2"
        assert client.ttl(lease) > 0
        with pytest.raises(ValueError):
            batch_state.require_drained("shared")
        client.delete(lease)
        with pytest.raises(ValueError, match="pending"):
            batch_state.require_drained("shared")
        item.item_config["query_md5"] = "shared"
        proc = producer(item, [accessed(record())])
        proc.check_batch_lease = check
        with pytest.raises(RuntimeError, match="Lost legacy"):
            proc._push(item, proc.record_list)
        assert client.llen(data_queue) == 0


def test_live_attempt_renews_lease(queue, monkeypatch):
    import threading
    from redis.lock import Lock
    from alarm_backends.service.access.data import batch_state

    renewed = threading.Event()
    original = Lock.reacquire

    def reacquire(lock):
        result = original(lock)
        renewed.set()
        return result

    monkeypatch.setattr(Lock, "reacquire", reacquire)
    monkeypatch.setattr(batch_state, "LEASE_SECONDS", 2)
    with batch_state.track_producer("shared") as check:
        assert renewed.wait(timeout=4)
        check()
        with pytest.raises(ValueError):
            batch_state.require_drained("shared")
    batch_state.require_drained("shared")


def test_batch_tracking_is_default_off_and_unselected_groups_keep_legacy_tasks(queue, settings):
    from alarm_backends.service.access import tasks as access_tasks
    from alarm_backends.service.access.data import batch_state

    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = []
    with patch.object(batch_state, "_index") as index:
        assert not batch_state.tracking_required("shared")
        index.assert_not_called()
    settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS = [101]
    with (
        patch.object(access.StrategyCacheManager, "get_strategy_group_detail", return_value={"102": [202]}),
        patch.object(access_tasks, "AccessBatchDataProcess") as constructor,
        patch.object(batch_state, "track_producer") as claim,
    ):
        access_tasks.run_access_batch_data.run("unselected", "1.2")
        constructor.return_value.process.assert_called_once()
        claim.assert_not_called()


def test_main_producer_blocks_cutover_before_fanout_and_after_children_finish(queue):
    from alarm_backends.service.access.data import batch_state

    with batch_state.track_producer("shared"):
        with pytest.raises(ValueError, match="pending"):
            batch_state.require_drained("shared")
        batch_state.register("shared", "1.2")
        with batch_state.track_producer("shared", "1.2") as check:
            check()
        with pytest.raises(ValueError, match="pending"):
            batch_state.require_drained("shared")
    batch_state.require_drained("shared")
    with pytest.raises(RuntimeError):
        with batch_state.track_producer("shared"):
            raise RuntimeError("synthetic producer failure")
    batch_state.require_drained("shared")


@pytest.mark.parametrize("failure", ["payload", "dispatch"])
def test_fanout_has_no_phantom_parent_or_unsent_payload(item, queue, failure):
    from alarm_backends.service.access import tasks as access_tasks
    from alarm_backends.service.access.data import batch_state

    client, _ = queue
    parent = object.__new__(AccessDataProcess)
    parent.strategy_group_key = "shared"
    parent.items = [item]
    parent.alarmd_v2_execution_id = None
    points = [{"time": 600}, {"time": 660}, {"time": 720}]
    name = key.ACCESS_BATCH_PENDING_KEY.get_key(strategy_group_key="shared")
    with (
        patch.object(key.ACCESS_BATCH_DATA_KEY, "_cache", client),
        patch.object(access_tasks.run_tracked_access_batch, "delay", side_effect=ConnectionError("dispatch")),
        pytest.raises(ConnectionError, match=failure),
        batch_state.track_producer("shared") as check,
        patch.object(client, "set", side_effect=ConnectionError("payload")) if failure == "payload" else ExitStack(),
    ):
        parent.check_batch_lease = check
        parent.send_batch_data(points, batch_threshold=1)
    expected = {"tracked"}
    if failure == "dispatch":
        # A broker error cannot establish that no delivery was accepted.
        expected.add(f"queued:{parent.batch_timestamp}.2")
    assert client.smembers(name) == expected


@pytest.mark.parametrize("error", [None, ValueError("synthetic failure")])
def test_terminal_child_releases_claim_and_rejects_redelivery(queue, error):
    from alarm_backends.service.access import tasks as access_tasks
    from alarm_backends.service.access.data import batch_state

    batch_state.register("shared", "1.2")
    queue[0].set(key.ACCESS_BATCH_DATA_KEY.get_key(strategy_group_key="shared", sub_task_id="1.2"), "data")
    processor = Mock()
    processor.process.side_effect = error
    with (
        patch.object(access.StrategyCacheManager, "get_strategy_group_detail", return_value={"101": [201]}),
        patch.object(access_tasks, "AccessBatchDataProcess", return_value=processor) as constructor,
    ):
        with pytest.raises(ValueError, match="synthetic") if error else ExitStack():
            access_tasks.run_access_batch_data.run("shared", "1.2")
        batch_state.require_drained("shared")
        access_tasks.run_access_batch_data.run("shared", "1.2")
        assert constructor.call_count == 1


@pytest.mark.parametrize("child", [False, True])
def test_caught_processing_error_does_not_leave_an_unclaimable_attempt(queue, child):
    from alarm_backends.service.access import tasks as access_tasks
    from alarm_backends.service.access.data import batch_state

    client, _ = queue
    with (
        patch.object(access.StrategyCacheManager, "get_strategy_group_detail", return_value={"101": [201]}),
        patch.object(AccessDataProcess, "_load_items", return_value=[]),
        patch.object(access.base.BaseAccessProcess, "process", return_value=ValueError("synthetic")),
        patch.object(key.ACCESS_BATCH_DATA_RESULT_KEY, "_cache", client),
        patch.object(access_tasks, "TokenBucket"),
        patch.object(access_tasks.metrics, "report_all"),
    ):
        if child:
            client.set(key.ACCESS_BATCH_DATA_KEY.get_key(strategy_group_key="shared", sub_task_id="1.2"), "data")
            batch_state.register("shared", "1.2")
            access_tasks.run_access_batch_data.run("shared", "1.2")
            result = key.ACCESS_BATCH_DATA_RESULT_KEY.get_key(strategy_group_key="shared", timestamp=1)
            assert json.loads(client.rpop(result))["result"] is False
        else:
            access_tasks.run_access_data.run("shared", 60)
        batch_state.require_drained("shared")


def test_registered_missing_payload_retries_without_receipts_until_retired(queue):
    from celery.exceptions import Retry
    from alarm_backends.service.access import tasks as access_tasks
    from alarm_backends.service.access.data import batch_state

    client, _ = queue
    task = access_tasks.run_tracked_access_batch
    batch_state.register("fresh", "1.2")
    with (
        patch.object(key.ACCESS_BATCH_DATA_RESULT_KEY, "_cache", client),
        patch.object(task, "retry", side_effect=Retry()) as retry,
        patch.object(access.StrategyCacheManager, "get_strategy_group_detail", return_value={"101": [201]}),
    ):
        for _ in range(2):
            with pytest.raises(Retry):
                task.run("fresh", "1.2", 101)
        assert retry.call_count == 2
        result = key.ACCESS_BATCH_DATA_RESULT_KEY.get_key(strategy_group_key="fresh", timestamp=1)
        assert client.llen(result) == 0
        with pytest.raises(ValueError, match="pending"):
            batch_state.confirm_drained("fresh")
        batch_state.confirm_drained("fresh", retire_task="1.2")
        task.run("fresh", "1.2", 101)
        batch_state.confirm_drained("fresh")


def test_confirmed_drain_unlocks_real_group_handoff(queue):
    from django.core.management import call_command

    from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager

    client, _ = queue
    group = "fresh"
    target = "single_timestamp:101:fresh"
    client.hset(Manager.STRATEGY_GROUP_CACHE_KEY, group, json.dumps({"101": [201]}))
    client.set(key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=group), 600)
    strategy = {"id": 101, "bk_biz_id": 1, "items": [{"id": 201, "query_md5": target}]}
    with (
        patch.object(Manager, "cache", client),
        patch.object(Manager, "add_source_identity"),
        patch.object(key.STRATEGY_CHECKPOINT_KEY, "_cache", client),
        patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", client),
    ):
        Manager.refresh_strategy([strategy])
        assert not Manager.get_strategy_group_detail(target)
        call_command("confirm_access_batch_drain", group=group, confirm_drained=True)
        Manager.refresh_strategy([strategy])
        assert Manager.get_strategy_group_detail(target)["101"] == [201]
        assert int(client.get(key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=target))) == 600


@pytest.mark.parametrize("lose_detect_lease", [False, True])
def test_long_state_copy_renews_every_held_lease_per_chunk(queue, lose_detect_lease):
    client, _ = queue
    clock = [0]

    class Lease:
        def __init__(self, ttl):
            self.ttl, self.deadline, self.renewals = ttl, ttl, 0

        def refresh(self):
            if clock[0] >= self.deadline:
                return False
            self.deadline = clock[0] + self.ttl
            self.renewals += 1
            return True

    source, detect_a, detect_b = Lease(180), Lease(60), Lease(60)
    client.set(key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key="shared"), 600)
    seen = key.ACCESS_DUPLICATE_KEY.get_key(strategy_group_key="shared", dt_event_time=600)
    client.sadd(seen, *(str(i) for i in range(30001)))
    client.expire(seen, 3600)
    factory = client.pipeline

    def slow_pipeline(*args, **kwargs):
        pipe = factory(*args, **kwargs)
        execute = pipe.execute

        def slow_execute():
            clock[0] += 25
            if lose_detect_lease:
                detect_a.deadline = clock[0]
            return execute()

        pipe.execute = slow_execute
        return pipe

    with (
        patch.object(key.STRATEGY_CHECKPOINT_KEY, "_cache", client),
        patch.object(key.ACCESS_DUPLICATE_KEY, "_cache", client),
        patch.object(client, "pipeline", side_effect=slow_pipeline),
    ):
        if lose_detect_lease:
            from core.errors.alarm_backends import LockError

            with pytest.raises(LockError):
                batch.inherit_access_state(
                    "shared", "target", 101, 101, source_lock=source, additional_locks=[detect_a, detect_b]
                )
            assert client.get(key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key="target")) is None
        else:
            assert batch.inherit_access_state(
                "shared", "target", 101, 101, source_lock=source, additional_locks=[detect_a, detect_b]
            )
            assert clock[0] == 100
            assert min(detect_a.renewals, detect_b.renewals) >= 8


def test_live_duplicate_retries_then_abandoned_payload_is_taken_over(queue, item):
    import base64
    import gzip
    from celery.exceptions import Retry
    from alarm_backends.service.access import tasks as access_tasks
    from alarm_backends.service.access.data import batch_state

    client, _ = queue
    name = key.ACCESS_BATCH_PENDING_KEY.get_key(strategy_group_key="shared")
    payload = key.ACCESS_BATCH_DATA_KEY.get_key(strategy_group_key="shared", sub_task_id="1.2")
    client.set(payload, base64.b64encode(gzip.compress(json.dumps([{"time": 60}]).encode())), ex=300)
    batch_state.register("shared", "1.2")
    task = access_tasks.run_tracked_access_batch
    assert task.reject_on_worker_lost
    with (
        patch.object(key.ACCESS_BATCH_DATA_KEY, "_cache", client),
        patch.object(key.ACCESS_BATCH_DATA_RESULT_KEY, "_cache", client),
        patch.object(access.AccessBatchDataProcess, "items", [item], create=True),
        patch.object(access.AccessBatchDataProcess, "filter_duplicates") as consume,
        patch.object(access.AccessBatchDataProcess, "handle"),
        patch.object(access.AccessBatchDataProcess, "push") as push,
        patch.object(task, "retry", side_effect=Retry()) as retry,
    ):
        with pytest.raises(batch_state.DeliveryBusy), batch_state.track_producer("shared", "1.2"):
            with pytest.raises(Retry):
                task.run("shared", "1.2", 101)
            assert retry.call_args.kwargs["countdown"] > 0
            consume.assert_not_called()
            client.delete(f"{name}:queued:1.2")
            with pytest.raises(ValueError, match="pending"):
                batch_state.require_drained("shared")
            task.run("shared", "1.2", 101)
            consume.assert_called_once_with([{"time": 60}])
            push.assert_called_once()
            assert not client.exists(payload)
        task.run("shared", "1.2", 101)
        push.assert_called_once()
        batch_state.require_drained("shared")


def test_crashed_attempt_cannot_release_successor(queue):
    from alarm_backends.service.access.data import batch_state

    client, _ = queue
    name = key.ACCESS_BATCH_PENDING_KEY.get_key(strategy_group_key="shared")
    batch_state.register("shared", "1.2")
    with ExitStack() as previous:
        previous.enter_context(batch_state.track_producer("shared", "1.2"))
        client.delete(f"{name}:queued:1.2")
        with batch_state.track_producer("shared", "1.2") as verify:
            with pytest.raises(batch_state.DeliveryBusy):
                previous.close()
            verify()
            with pytest.raises(ValueError, match="pending"):
                batch_state.require_drained("shared")
    batch_state.require_drained("shared")


def test_dispatch_reconciliation_is_explicit_scoped_and_refuses_live_owner(queue):
    from django.core.management import call_command
    from django.core.management.base import CommandError
    from alarm_backends.service.access.data import batch_state

    client, _ = queue
    name = key.ACCESS_BATCH_PENDING_KEY.get_key(strategy_group_key="shared")
    for task_id in ("1.2", "1.3"):
        batch_state.register("shared", task_id)
    args = dict(group="shared", retire_task="1.2", confirm_drained=True)
    with patch.object(access.StrategyCacheManager, "get_strategy_group_detail", return_value={"101": [201]}):
        with pytest.raises(CommandError):
            call_command("confirm_access_batch_drain", **dict(args, confirm_drained=False))
        call_command("confirm_access_batch_drain", **args)
        assert client.smembers(name) == {"tracked", "queued:1.3"}
        with batch_state.track_producer("shared", "1.3"):
            with pytest.raises(CommandError, match="active"):
                call_command("confirm_access_batch_drain", **dict(args, retire_task="1.3"))
        batch_state.require_drained("shared")


def test_worker_exit_before_pull_leaves_delivery_recoverable(queue):
    from alarm_backends.service.access.data import batch_state

    batch_state.register("shared", "1.2")
    with pytest.raises(SystemExit), batch_state.track_producer("shared", "1.2"):
        raise SystemExit(1)
    with pytest.raises(ValueError, match="pending"):
        batch_state.require_drained("shared")
    with batch_state.track_producer("shared", "1.2") as check:
        check()
    batch_state.require_drained("shared")


def test_payload_outlives_claim_and_renewal_on_producer_route(queue):
    from alarm_backends.service.access.data import batch_state

    client, _ = queue
    payload = key.ACCESS_BATCH_DATA_KEY.get_key(strategy_group_key="shared", sub_task_id="1.2")
    payload.strategy_id = 101
    client.set(payload, "data", ex=1)
    lock = batch_state.PayloadLock(client, "test-lease", timeout=batch_state.LEASE_SECONDS, payload_key=payload)
    with (
        patch.object(key.ACCESS_BATCH_DATA_KEY, "_cache", client),
        patch.object(client, "expire", wraps=client.expire) as expire,
    ):
        assert lock.acquire(blocking=False)
        assert client.ttl(payload) > client.ttl(lock.name) + batch_state.LEASE_SECONDS
        client.pexpire(payload, 900)
        lock.reacquire()
        assert client.ttl(payload) > client.ttl(lock.name) + batch_state.LEASE_SECONDS
        assert expire.call_count == 2
        assert all(call.args[0].strategy_id == 101 for call in expire.call_args_list)
        client.delete(payload)
        client.pexpire(lock.name, 900)
        with pytest.raises(batch_state.LockError):
            lock.reacquire()
        assert client.pttl(lock.name) <= 900
        lock.release()


def test_payload_lost_inside_claim_cannot_retire_delivery(queue):
    from alarm_backends.service.access.data import batch_state

    client, _ = queue
    payload = key.ACCESS_BATCH_DATA_KEY.get_key(strategy_group_key="shared", sub_task_id="1.2")
    payload.strategy_id = 101
    batch_state.register("shared", "1.2")
    with patch.object(key.ACCESS_BATCH_DATA_KEY, "_cache", client):
        client.set(payload, "data", ex=1)
        with pytest.raises(batch_state.MissingPayload), batch_state.track_producer("shared", "1.2", payload):
            assert client.ttl(payload) > 2 * batch_state.LEASE_SECONDS
            client.delete(payload)
        with pytest.raises(ValueError, match="pending"):
            batch_state.require_drained("shared")
        client.set(payload, "restored", ex=1)
        with batch_state.track_producer("shared", "1.2", payload) as check:
            check()
            assert client.exists(payload)
        batch_state.require_drained("shared")
        assert not client.exists(payload)


@pytest.mark.parametrize("legacy", [False, True])
def test_unverified_duplicate_never_resurrects_completed_child(queue, legacy):
    from alarm_backends.service.access import tasks as access_tasks
    from alarm_backends.service.access.data import batch_state

    client, _ = queue
    name = key.ACCESS_BATCH_PENDING_KEY.get_key(strategy_group_key="fresh")
    payload = key.ACCESS_BATCH_DATA_KEY.get_key(strategy_group_key="fresh", sub_task_id="1.2")
    payload.strategy_id = 101
    client.set(payload, "data", ex=420)
    if legacy:
        task, args = access_tasks.run_access_batch_data, ("fresh", "1.2")
    else:
        batch_state.register("fresh", "1.2", payload, 4)
        assert client.ttl(payload) == -1
        task, args = access_tasks.run_tracked_access_batch, ("fresh", "1.2", 101)
    with (
        patch.object(access.StrategyCacheManager, "get_strategy_group_detail", return_value={"101": [201]}),
        patch.object(access_tasks, "AccessBatchDataProcess") as ctor,
    ):
        task.run(*args)
        assert not client.exists(payload)
        task.run(*args)
        ctor.return_value.process.assert_called_once()
        assert client.smembers(name) == {"tracked", "unverified"}
        assert not client.exists(name + ":reserved")
        batch_state.confirm_drained("fresh")


@pytest.mark.parametrize("limit", ["DETECT_BATCH_QUEUE_MAX_BYTES", "DETECT_BATCH_QUEUE_MAX_MESSAGES"])
def test_queued_storage_is_bounded_and_manual_retirement_releases_it(queue, settings, limit):
    from alarm_backends.service.access.data import batch_state

    client, _ = queue
    setattr(settings, limit, 1)
    keys = []
    for task_id in ("1.2", "1.3"):
        payload = key.ACCESS_BATCH_DATA_KEY.get_key(strategy_group_key="shared", sub_task_id=task_id)
        payload.strategy_id = 101
        client.set(payload, "a", ex=420)
        keys.append(payload)
    batch_state.register("shared", "1.2", keys[0], 1)
    with pytest.raises(ValueError, match="capacity"):
        batch_state.register("shared", "1.3", keys[1], 1)
    assert not client.exists(keys[1])
    with patch.object(access.StrategyCacheManager, "get_strategy_group_detail", return_value={"101": [201]}):
        batch_state.confirm_drained("shared", retire_task="1.2")
    assert not client.exists(keys[0])
    client.set(keys[1], "a", ex=420)
    batch_state.register("shared", "1.3", keys[1], 1)


def test_drained_shared_group_no_longer_tracks_unselected_peers(queue):
    from alarm_backends.service.access.data import batch_state

    with patch.object(
        access.StrategyCacheManager,
        "get_strategy_group_detail",
        return_value={"102": [202], "duplicate_strategy_id": 101},
    ):
        assert not batch_state.tracking_required("shared")


def test_pre_upgrade_payload_lookup_survives_group_membership_change(queue):
    from alarm_backends.core.storage import redis_cluster
    from alarm_backends.service.access.data import batch_state

    client, _ = queue
    proxy = redis_cluster.RedisProxy("service")
    old_node, new_node = SimpleNamespace(id=1), SimpleNamespace(id=2)
    routers = [SimpleNamespace(node=old_node, strategy_score=102), SimpleNamespace(node=new_node, strategy_score=500)]
    original = key.ACCESS_BATCH_DATA_KEY.get_key(strategy_group_key="shared", sub_task_id="1.2")
    client.set(original, "data", ex=1)
    other = Mock()
    other.exists.return_value = False
    with (
        patch.object(key.ACCESS_BATCH_DATA_KEY, "_cache", proxy),
        patch.object(redis_cluster, "STRATEGY_ROUTER_CACHE", routers),
        patch.object(redis_cluster, "_refresh_strategy_router_cache"),
        patch.object(proxy, "get_client", side_effect=lambda node: client if node.id == 1 else other),
    ):
        found = batch_state.legacy_payload_key("shared", "1.2")
        assert proxy.get(found) == "data"
        assert proxy.expire(found, 420)
        assert client.ttl(original) > 400
        other.get.assert_not_called()

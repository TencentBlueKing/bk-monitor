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
    settings.AIOPS_ACD_SINGLE_TIMESTAMP_STRATEGY_IDS = [101]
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
    result.item_config = {}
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
    client = fakeredis.FakeRedis(decode_responses=True)
    client.flushall()
    target = key.DATA_LIST_KEY.get_key(strategy_id=101, item_id=201)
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
            settings.AIOPS_ACD_SINGLE_TIMESTAMP_STRATEGY_IDS = [101] if selected else []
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
    settings.AIOPS_ACD_SINGLE_TIMESTAMP_STRATEGY_IDS = []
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
    settings.AIOPS_ACD_SINGLE_TIMESTAMP_STRATEGY_IDS = [101] if selected else []
    with (
        patch.object(tasks, "DetectProcess", return_value=Mock(is_busy=True)),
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
    settings.AIOPS_ACD_SINGLE_TIMESTAMP_STRATEGY_IDS = []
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
    settings.AIOPS_ACD_SINGLE_TIMESTAMP_STRATEGY_IDS = [101] if selected else []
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

    field = ADVANCED_OPTIONS["AIOPS_ACD_SINGLE_TIMESTAMP_STRATEGY_IDS"]
    assert field.default == []
    assert field.run_validation(list(range(1, 9))) == list(range(1, 9))
    with pytest.raises(ValidationError):
        field.run_validation(list(range(1, 10)))


@pytest.mark.parametrize("change", ["items", "algorithm", "sdk"])
def test_unsupported_strategy_cannot_enter_timestamp_mode(item, change):
    if change == "items":
        item.strategy.items = [item, item]
    elif change == "algorithm":
        item.algorithms = [item.algorithms[1]]
    else:
        item.query_configs[0]["intelligent_detect"]["use_sdk"] = False
    with pytest.raises(ValueError, match="one SDK ACD item"):
        batch.access_enabled([item])

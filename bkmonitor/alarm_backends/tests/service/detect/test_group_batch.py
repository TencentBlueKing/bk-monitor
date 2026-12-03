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
from alarm_backends.service.access.data.group_batch import enqueue_records, grouped_access
from alarm_backends.service.detect import DataPoint
from alarm_backends.service.detect import group_batch_runner as runner
from alarm_backends.service.detect.group_batch import (
    MAX_INFLIGHT,
    POINTS_PER_TASK,
    GroupBatchError,
    PredictionCache,
    build_windows,
    configured,
    request_key,
    validate_response,
)
from alarm_backends.service.detect.group_batch_store import WindowStore, text


class TestItem(DetectMixin):
    __test__ = False


@pytest.fixture
def item(settings):
    settings.AIOPS_ACD_GROUP_TASK_STRATEGY_IDS = [101]
    result = TestItem()
    result.id = 201
    result.bk_tenant_id = "system"
    result.name, result.unit = "test", ""
    result.data_sources, result.data_type_labels = [], set()
    result.expression, result.functions = "a", []
    result.query = SimpleNamespace(is_partial=False)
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
def store(item):
    client = fakeredis.FakeRedis(decode_responses=True)
    client.flushall()
    return WindowStore(item.strategy.id, item.id, client)


@pytest.fixture
def work(item, store):
    window = build_windows(item, [record(partition=str(i), value=0 if i == 0 else 100) for i in range(4)])[0]
    store.enqueue(window)
    with patch.object(runner, "load_item", return_value=item), patch.object(runner, "WindowStore", return_value=store):
        yield item, store, window


def test_complete_groups_across_thirty_points_and_chunk_boundary(item):
    records = [
        record(task=str(g), partition=str(p), timestamp=t * 60)
        for g in range(65)
        for p in range(3)
        for t in range(1, 31)
    ]
    windows = build_windows(item, records)
    assert len(windows) == 30
    for window in windows:
        assert [len(c) for c in window["chunks"]] == [64, 1]
        assert len(window["records"]) == 195
        for chunk in window["chunks"]:
            for request in chunk:
                assert request["predict_args"]["cluster"] == "partition_id"
                assert {p["partition_id"] for p in request["data"]} == {"0", "1", "2"}
                assert {p["timestamp"] for p in request["data"]} == {window["timestamp"] * 1000}


def test_same_task_in_two_clusters_is_not_combined(item):
    window = build_windows(item, [record(cluster="a"), record(cluster="b")])[0]
    assert len(window["chunks"][0]) == 2


def test_point_limit_never_slices_group(item):
    records = [record(task=str(g), partition=str(p)) for g in range(3) for p in range(2000)]
    chunks = build_windows(item, records)[0]["chunks"]
    assert [len(c) for c in chunks] == [2, 1]
    assert [len(r["data"]) for c in chunks for r in c] == [2000] * 3


def test_oversize_group_is_rejected_without_truncation(item):
    with pytest.raises(GroupBatchError, match="refusing to split"):
        build_windows(item, [record(partition=str(i)) for i in range(POINTS_PER_TASK + 1)])


@pytest.mark.parametrize("field", ["cluster", "logical_tag", "partition_id"])
def test_missing_dimension_is_rejected(item, field):
    row = record()
    row["dimension_fields"].remove(field)
    with pytest.raises(GroupBatchError):
        build_windows(item, [row])


def test_single_partition_and_equal_groups_are_not_skipped(item):
    window = build_windows(item, [record(task="single"), record(task="equal"), record(task="equal", partition="1")])[0]
    assert [len(r["data"]) for r in window["chunks"][0]] == [1, 2]


def test_policy_gate_is_explicit_and_does_not_change_other_strategies(item, settings):
    assert configured("101")
    assert not configured(102)
    settings.AIOPS_ACD_GROUP_TASK_STRATEGY_IDS = []
    assert not grouped_access([item])


def test_mixed_query_group_cannot_enter_new_path(item):
    other = copy.copy(item)
    other.strategy = SimpleNamespace(id=102)
    with pytest.raises(GroupBatchError, match="share"):
        grouped_access([item, other])


def test_policy_change_is_rejected(item):
    item.algorithms[0]["config"]["group"] = ["cluster"]
    with pytest.raises(GroupBatchError, match="Unsupported"):
        build_windows(item, [record()])


def test_replay_identity_ignores_access_clock_and_query_order(item, store):
    rows = [record(partition="0"), record(partition="1")]
    first = build_windows(item, rows)[0]
    rows.reverse()
    for r in rows:
        r["access_time"] = 9999
    replay = build_windows(item, rows)[0]
    assert store.enqueue(first)
    assert not store.enqueue(replay)
    assert store.client.zcard(store.pending_key) == 1
    assert store.client.ttl(store.window_key(600)) == -1


def test_conflicting_replay_does_not_replace_pending_data(item, store):
    store.enqueue(build_windows(item, [record(value=100)])[0])
    with pytest.raises(GroupBatchError, match="Conflicting"):
        store.enqueue(build_windows(item, [record(value=0)])[0])
    assert store.load(600)["records"][0]["value"] == 100


def test_backpressure_preserves_all_accepted_windows(item, store):
    for n in range(1, 31):
        store.enqueue(build_windows(item, [record(timestamp=60 * n)])[0])
    with pytest.raises(GroupBatchError, match="limit reached"):
        store.enqueue(build_windows(item, [record(timestamp=1860)])[0])
    assert store.client.zcard(store.pending_key) == 30
    assert store.head() == 60


def test_atomic_claim_cap_and_expired_owner_fencing(item, store):
    window = build_windows(item, [record(task=str(i)) for i in range(64 * 10)])[0]
    store.enqueue(window)
    owners = [store.claim(600, i) for i in range(10)]
    assert sum(bool(t) for t in owners) == MAX_INFLIGHT
    store.client.hset(store.window_key(600), "until:0", 0)
    successor = store.claim(600, 0)
    assert successor and successor != owners[0]
    with pytest.raises(GroupBatchError, match="lease"):
        store.write(600, 0, owners[0], "done:0", True)
    store.write(600, 0, successor, "done:0", True)


@pytest.mark.parametrize("mutation", ["empty", "missing", "duplicate", "index", "timestamp", "flag"])
def test_invalid_receipt_cannot_mark_groups_normal(item, mutation):
    request = build_windows(item, [record(), record(partition="1")])[0]["chunks"][0][0]
    output = response(request)
    if mutation == "empty":
        output = []
    if mutation == "missing":
        output.pop()
    if mutation == "duplicate":
        output[1] = output[0]
    if mutation == "index":
        output[0]["__index__"] = "wrong"
    if mutation == "timestamp":
        output[0]["timestamp"] -= 60000
    if mutation == "flag":
        output[0].pop("is_anomaly")
    with pytest.raises(GroupBatchError):
        validate_response(request, output)


def test_partial_prediction_failure_retries_only_missing_groups(item, store):
    window = build_windows(item, [record(task="a"), record(task="b")])[0]
    store.enqueue(window)
    calls = []

    def predict(**request):
        calls.append(request["dimensions"]["logical_tag"])
        if calls.count("b") == 1 and request["dimensions"]["logical_tag"] == "b":
            raise TimeoutError()
        return response(request)

    with (
        patch.object(runner, "load_work", return_value=(item, store, window)),
        patch.object(runner, "BoundedAcdPredictResource", return_value=predict),
    ):
        token = store.claim(600, 0)
        with pytest.raises(GroupBatchError, match="incomplete"):
            runner.predict_batch(101, 201, 600, 0, token)
        assert store.read(600, "done:0") is None
        assert len(store.results(600, window["chunks"][0])) == 1
        store.client.hset(store.window_key(600), "until:0", 0)
        runner.predict_batch(101, 201, 600, 0, store.claim(600, 0))
    assert calls.count("a") == 1 and calls.count("b") == 2
    assert store.read(600, "done:0") is True


def test_duplicate_late_delivery_makes_no_http_call(work):
    item, store, window = work
    token = store.claim(600, 0)
    store.client.hset(store.window_key(600), "until:0", 0)
    store.claim(600, 0)
    with patch.object(runner, "BoundedAcdPredictResource") as predict:
        runner.predict_batch(101, 201, 600, 0, token)
    predict.assert_not_called()


def test_atomic_result_outbox_does_not_duplicate_anomaly_on_retry(work):
    item, store, window = work
    token = store.claim(600, "final")
    output = {"data": {"record_id": "one"}, "anomaly": {"2": {"anomaly_id": "stable"}}}
    store.write(600, "final", token, "plan", {"outputs": [output]})
    store.emit(600, token, [output])
    store.emit(600, token, [output])
    target = key.ANOMALY_LIST_KEY.get_key(strategy_id=101, item_id=201)
    assert store.client.llen(target) == 1
    with patch.object(runner.BaseAbnormalPushProcessor, "publish_anomaly_signals", side_effect=ConnectionError):
        with pytest.raises(ConnectionError):
            runner.publish_and_finish(store, 600, window)
    assert store.head() == 600 and store.state(600) == "emitted"
    assert store.client.ttl(target) == -1
    with patch.object(runner.BaseAbnormalPushProcessor, "publish_anomaly_signals") as signals:
        runner.dispatch(101)
        runner.dispatch(101)
    signals.assert_called_once_with(["101.201"])
    assert store.head() is None
    assert store.client.llen(target) == 1
    assert 0 < store.client.ttl(target) <= key.ANOMALY_LIST_KEY.ttl
    assert {text(k) for k in store.client.hkeys(store.window_key(600))} == {"state", "fingerprint"}


def test_checkpoint_watermark_cannot_regress_after_completion(work):
    item, store, window = work
    token = store.claim(600, "final")
    store.emit(600, token, [])
    store.finish(600)
    with pytest.raises(GroupBatchError, match="watermark"):
        store.enqueue(build_windows(item, [record(timestamp=540)])[0])


def test_finalize_incomplete_window_has_no_side_effects(work):
    item, store, _ = work
    token = store.claim(600, "final")
    with patch.object(item, "detect") as detect, patch.object(store, "emit") as emit:
        with pytest.raises(GroupBatchError, match="incomplete"):
            runner.finalize(101, 201, 600, token)
    detect.assert_not_called()
    emit.assert_not_called()


def test_predicted_cache_is_deep_copied_and_failure_is_visible(item):
    request = build_windows(item, [record()])[0]["chunks"][0][0]
    original = response(request)
    cache = PredictionCache({request_key(request): original})
    cache(**request)[0]["value"] = -999
    assert original[0]["value"] == 100
    request["dimensions"]["logical_tag"] = "missing"
    with pytest.raises(KeyError):
        cache(**request)
    with pytest.raises(GroupBatchError):
        cache.check()


def test_access_restores_duplicate_peers_and_rejects_partial_queries(item, store):
    def accessed(partition):
        return SimpleNamespace(
            data=record(partition=partition), is_retains=defaultdict(lambda: True), inhibitions=defaultdict(bool)
        )

    changed, unchanged = accessed("0"), accessed("1")
    with (
        patch("alarm_backends.service.access.data.group_batch.WindowStore", return_value=store),
        patch.object(key.DATA_LIST_KEY, "_cache", store.client),
    ):
        enqueue_records(item, [changed], [changed, unchanged])
        assert len(store.load(600)["chunks"][0][0]["data"]) == 2
        item.query.is_partial = True
        with pytest.raises(GroupBatchError, match="Partial"):
            enqueue_records(item, [changed], [changed, unchanged])


def test_legacy_nonempty_queue_blocks_cutover(item, store):
    target = key.DATA_LIST_KEY.get_key(strategy_id=101, item_id=201)
    store.client.lpush(target, "old data")
    with patch.object(key.DATA_LIST_KEY, "_cache", store.client):
        with pytest.raises(GroupBatchError, match="Legacy"):
            enqueue_records(item, [], [])
    assert store.client.llen(target) == 1


def test_scoped_task_time_limits_and_recovery_registration():
    from alarm_backends.service.detect.tasks import predict_acd_batch, finalize_acd_window, recover_acd_windows

    for task in (predict_acd_batch, finalize_acd_window):
        assert task.time_limit == 60 and task.soft_time_limit == 45
        assert task.acks_late and task.reject_on_worker_lost
    assert recover_acd_windows.name in recover_acd_windows.app.conf.beat_schedule


@pytest.mark.parametrize(
    ("value", "is_anomaly", "expected"), [(0, True, 1), (9, True, 1), (10, True, 0), (200, True, 0), (0, False, 0)]
)
def test_original_acd_and_threshold_match_cached_execution(item, value, is_anomaly, expected):
    from alarm_backends.service.detect.strategy.abnormal_cluster import AbnormalCluster

    rows = [record(partition="0", value=value), record(partition="1", value=100)]
    window = build_windows(item, rows)[0]
    request = window["chunks"][0][0]
    receipts = response(request)
    receipts[0]["is_anomaly"] = int(is_anomaly)
    checkpoints = []

    def capture(records, anomalies, level):
        checkpoints.append((level, [a.data_point.record_id for a in anomalies]))

    remote = Mock(return_value=copy.deepcopy(receipts))
    with patch.object(AbnormalCluster, "PREDICT_FUNC", remote):
        original = item.detect([DataPoint(copy.deepcopy(r), item) for r in rows], checkpoint_writer=capture)
        cache = PredictionCache({request_key(request): receipts})
        replayed = item.detect(
            [DataPoint(copy.deepcopy(r), item) for r in rows], acd_predictions=cache, checkpoint_writer=capture
        )
    cache.check()
    assert remote.call_count == 1
    assert request_key(remote.call_args.kwargs) == request_key(request)
    assert len(original) == len(replayed) == expected
    assert checkpoints[0] == checkpoints[1]
    assert [r["data"]["record_id"] for r in original] == [r["data"]["record_id"] for r in replayed]
    assert [r["anomaly"]["2"]["anomaly_message"] for r in original] == [
        r["anomaly"]["2"]["anomaly_message"] for r in replayed
    ]


def test_finalizer_retries_frozen_plan_after_checkpoint_failure(work):
    item, store, window = work
    token = store.claim(600, 0)
    receipts = {request_key(r): response(r) for r in window["chunks"][0]}
    for identity, receipt in receipts.items():
        store.write(600, 0, token, f"result:{identity}", receipt)
    store.write(600, 0, token, "done:0", True)
    token = store.claim(600, "final")
    output = {"data": {"record_id": "stable"}, "anomaly": {"2": {"anomaly_id": "stable-id"}}}

    def detect(points, acd_predictions, checkpoint_writer):
        checkpoint_writer(points, [], 2)
        return [output]

    with (
        patch.object(item, "detect", side_effect=detect) as detector,
        patch.object(item, "_update_monitor_d_checkpoint", side_effect=[ConnectionError(), None]) as checkpoint,
        patch.object(runner.BaseAbnormalPushProcessor, "publish_anomaly_signals") as signal,
    ):
        with pytest.raises(ConnectionError):
            runner.finalize(101, 201, 600, token)
        assert store.read(600, "plan")["outputs"] == [output]
        assert store.state(600) == "pending"
        signal.assert_not_called()
        store.client.hset(store.window_key(600), "until:final", 0)
        runner.finalize(101, 201, 600, store.claim(600, "final"))
        assert detector.call_count == 1
        assert checkpoint.call_count == 2
        assert all(c.kwargs["strict"] for c in checkpoint.call_args_list)
        signal.assert_called_once_with(["101.201"])
    assert store.head() is None


def test_rollout_disabled_and_changed_config_leave_data_intact(work, settings):
    item, store, window = work
    token = store.claim(600, 0)
    settings.AIOPS_ACD_GROUP_TASK_STRATEGY_IDS = []
    with pytest.raises(GroupBatchError, match="allowlist"):
        runner.predict_batch(101, 201, 600, 0, token)
    settings.AIOPS_ACD_GROUP_TASK_STRATEGY_IDS = [101]
    item.algorithms[1]["config"][0][0]["threshold"] = 20
    with pytest.raises(GroupBatchError, match="policy changed"):
        runner.predict_batch(101, 201, 600, 0, token)
    assert store.load(600) == window


def test_dispatch_recovers_lost_broker_publish_after_lease(work):
    item, store, window = work
    from alarm_backends.service.detect.tasks import predict_acd_batch

    with patch.object(predict_acd_batch, "delay", side_effect=ConnectionError):
        with pytest.raises(ConnectionError):
            runner.dispatch(101)
    assert store.load(600) == window
    with patch.object(predict_acd_batch, "delay") as send:
        runner.dispatch(101)
        send.assert_not_called()
        store.client.hset(store.window_key(600), "until:0", 0)
        runner.dispatch(101)
    send.assert_called_once()


def test_persistent_access_cursor_survives_legacy_checkpoint_floor(item, store):
    from alarm_backends.service.access.data.group_batch import access_cursor, advance_access_cursor

    with patch("alarm_backends.service.access.data.group_batch.WindowStore", return_value=store):
        assert access_cursor([item], 600) == 600
        assert access_cursor([item], 6000) == 600
        advance_access_cursor([item], 720)
        advance_access_cursor([item], 660)
        assert access_cursor([item], 6000) == 720


def test_unselected_strategy_still_uses_original_detect_process(settings):
    from alarm_backends.service.detect.tasks import run_detect_with_sdk

    settings.AIOPS_ACD_GROUP_TASK_STRATEGY_IDS = [101]
    with (
        patch("alarm_backends.service.detect.tasks.DetectProcess") as process,
        patch("alarm_backends.service.detect.group_batch_runner.dispatch") as dispatch,
    ):
        process.return_value.is_busy = False
        run_detect_with_sdk(102)
    process.assert_called_once_with(102, inline_trigger_enabled=False)
    process.return_value.process.assert_called_once()
    dispatch.assert_not_called()


@pytest.mark.parametrize("fail_enqueue", [False, True])
def test_access_commits_dedup_and_checkpoint_only_after_durable_enqueue(item, store, fail_enqueue):
    from alarm_backends.service.access.data.processor import AccessDataProcess

    item.no_data_config = {"is_enabled": False}
    item.strategy.strategy_group_key = "test-group"
    data = SimpleNamespace(
        data=record(),
        items=[item],
        is_duplicate=False,
        is_retains=defaultdict(lambda: True),
        inhibitions=defaultdict(bool),
    )
    process = AccessDataProcess("test-group")
    process.items = [item]
    process.record_list = [data]
    process.dup_obj = Mock()
    process._update_checkpoint = Mock(return_value=600)
    with (
        patch.object(process, "_limit_records_by_time_points", return_value=([data], 600, [])),
        patch.object(process, "_can_merge_access_detect", return_value=False),
        patch.object(process, "_push_noise_data"),
        patch("alarm_backends.service.access.data.processor.PriorityChecker.check_records"),
        patch("alarm_backends.service.access.data.group_batch.WindowStore", return_value=store),
        patch.object(key.DATA_LIST_KEY, "_cache", store.client),
        patch.object(key.DATA_SIGNAL_KEY, "_cache", store.client),
        patch.object(key.ACCESS_RUN_TIMESTAMP_KEY, "_cache", store.client),
    ):
        if fail_enqueue:
            with patch.object(store, "enqueue", side_effect=ConnectionError):
                with pytest.raises(ConnectionError):
                    process.push()
            process.dup_obj.refresh_cache.assert_not_called()
            process._update_checkpoint.assert_not_called()
        else:
            process.push()
            assert store.head() == 600
            process.dup_obj.refresh_cache.assert_called_once()
            process._update_checkpoint.assert_called_once()


def test_grouped_query_remains_bounded_when_cursor_is_old(item, store):
    from alarm_backends.service.access.data.group_batch import access_cursor
    from alarm_backends.service.access.data.processor import AccessDataProcess

    item.item_config = {"update_time": 0}
    item.access_lookback_periods = 1
    item.data_source_labels, item.data_source_types = set(), set()
    item.time_delay = 60
    process = AccessDataProcess("test-group")
    process.items = [item]
    with (
        patch("alarm_backends.service.access.data.group_batch.WindowStore", return_value=store),
        patch("alarm_backends.service.access.data.processor.Checkpoint.get", return_value=4200),
    ):
        assert access_cursor([item], 600) == 600
        process.get_query_time_range(6000)
    assert process.from_timestamp == 540
    assert process.until_timestamp - process.from_timestamp == 30 * 60


def test_prediction_task_reads_only_its_bounded_chunk(work):
    item, store, window = work
    token = store.claim(600, 0)
    with (
        patch.object(store, "load", side_effect=AssertionError("full window read")),
        patch.object(runner, "BoundedAcdPredictResource", return_value=lambda **r: response(r)),
    ):
        runner.predict_batch(101, 201, 600, 0, token)
    assert store.read(600, "done:0") is True


def test_complete_detection_writes_original_result_cache_and_signal_once(work):
    from contextlib import ExitStack

    from alarm_backends.core.detect_result import ANOMALY_LABEL

    item, store, window = work
    with ExitStack() as stack:
        for data_key in (
            key.CHECK_RESULT_CACHE_KEY,
            key.LAST_CHECKPOINTS_CACHE_KEY,
            key.MD5_TO_DIMENSION_CACHE_KEY,
            key.ANOMALY_SIGNAL_KEY,
        ):
            stack.enter_context(patch.object(data_key, "_cache", store.client))
        stack.enter_context(
            patch.object(
                runner, "BoundedAcdPredictResource", return_value=lambda **request: response(request, anomaly=True)
            )
        )
        token = store.claim(600, 0)
        runner.predict_batch(101, 201, 600, 0, token)
        token = store.claim(600, "final")
        runner.finalize(101, 201, 600, token)
        runner.finalize(101, 201, 600, token)

    abnormal_key = key.CHECK_RESULT_CACHE_KEY.get_key(strategy_id=101, item_id=201, dimensions_md5="c_task_0", level=2)
    normal_key = key.CHECK_RESULT_CACHE_KEY.get_key(strategy_id=101, item_id=201, dimensions_md5="c_task_1", level=2)
    assert [text(v) for v in store.client.zrange(abnormal_key, 0, -1)] == [f"600|{ANOMALY_LABEL}"]
    assert [text(v) for v in store.client.zrange(normal_key, 0, -1)] == ["600|100"]
    anomalies = key.ANOMALY_LIST_KEY.get_key(strategy_id=101, item_id=201)
    assert store.client.llen(anomalies) == 1
    assert [text(v) for v in store.client.lrange(key.ANOMALY_SIGNAL_KEY.get_key(), 0, -1)] == ["101.201"]
    output = json.loads(store.client.lindex(anomalies, 0))
    # The existing ACD adapter stores the outlier count in alert data; the
    # threshold still evaluated the original flow value (covered above).
    assert output["data"]["value"] == 1
    assert output["data"]["dimensions"]["partition_id"] == "0"
    assert set(output["anomaly"]) == {"2"}
    assert store.head() is None


def test_disabled_strategy_cannot_publish_pending_work(item, store):
    item.strategy.config["is_enabled"] = False
    with patch.object(runner, "Strategy", return_value=item.strategy):
        with pytest.raises(GroupBatchError, match="disabled"):
            runner.load_item(101)


def test_same_delivery_token_can_start_only_one_worker(work):
    from concurrent.futures import ThreadPoolExecutor

    _, store, _ = work
    token = store.claim(600, 0)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: store.activate(600, 0, token), range(16)))
    assert sum(results) == 1
    store.client.hset(store.window_key(600), "until:0", 0)
    new_token = store.claim(600, 0)
    assert store.activate(600, 0, new_token)
    assert not store.activate(600, 0, token)


def test_concurrent_dispatchers_cannot_exceed_inflight_limit(item, store):
    from concurrent.futures import ThreadPoolExecutor

    store.enqueue(build_windows(item, [record(task=str(i)) for i in range(64 * 16)])[0])
    with ThreadPoolExecutor(max_workers=16) as pool:
        tokens = list(pool.map(lambda i: store.claim(600, i), range(16)))
    assert sum(bool(token) for token in tokens) == MAX_INFLIGHT


def test_missing_outbox_plan_cannot_silently_finish(work):
    _, store, window = work
    token = store.claim(600, "final")
    store.emit(600, token, [])
    with pytest.raises(GroupBatchError, match="no frozen result plan"):
        runner.publish_and_finish(store, 600, window)
    assert store.head() == 600


def test_empty_allowlist_does_not_inspect_legacy_items(settings):
    from alarm_backends.service.access.data.group_batch import grouped_access

    settings.AIOPS_ACD_GROUP_TASK_STRATEGY_IDS = []
    assert grouped_access([object()]) is False

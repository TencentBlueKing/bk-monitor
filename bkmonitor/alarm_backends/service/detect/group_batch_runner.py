"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

"""Short prediction tasks and ordered, replayable result publication for ACD."""

import concurrent.futures
import logging
import time
from types import SimpleNamespace

from alarm_backends.core.control.strategy import Strategy
from alarm_backends.core.i18n import i18n
from alarm_backends.core.processor.base import BaseAbnormalPushProcessor
from alarm_backends.service.detect import DataPoint
from alarm_backends.service.detect.group_batch import (
    MAX_INFLIGHT,
    GroupBatchError,
    PredictionCache,
    config_digest,
    configured,
    request_key,
    validate_item,
    validate_response,
)
from alarm_backends.service.detect.group_batch_store import WindowStore
from api.aiops_sdk.default import AcdPredictResource

logger = logging.getLogger("detect")


class BoundedAcdPredictResource(AcdPredictResource):
    # This resource is private to opted-in jobs; the shared SDK timeout is unchanged.
    TIMEOUT = 10


def load_item(strategy_id):
    strategy = Strategy(strategy_id)
    if not strategy.config or not strategy.config.get("is_enabled", True):
        raise GroupBatchError("Strategy disabled or missing; retain pending ACD windows")
    item = strategy.items[0]
    validate_item(item)
    i18n.set_biz(strategy.bk_biz_id)
    return item


def load_work(strategy_id, item_id, timestamp):
    if not configured(strategy_id):
        raise GroupBatchError("ACD task allowlist disabled; pending work is retained")
    item = load_item(strategy_id)
    if item.id != item_id:
        raise GroupBatchError("ACD item changed")
    store = WindowStore(strategy_id, item_id)
    window = store.metadata(timestamp)
    if window and window["config"] != config_digest(item):
        raise GroupBatchError("ACD policy changed; do not replay under a different policy")
    return item, store, window


def dispatch(strategy_id):
    from alarm_backends.service.detect.tasks import finalize_acd_window, predict_acd_batch

    if not configured(strategy_id):
        return
    item = load_item(strategy_id)
    store = WindowStore(strategy_id, item.id)
    timestamp = store.head()
    if timestamp is None:
        return
    window = store.metadata(timestamp)
    if not window or window["config"] != config_digest(item):
        raise GroupBatchError("Missing or changed ACD window; refusing to skip data")
    if store.state(timestamp) == "emitted":
        publish_and_finish(store, timestamp, window)
        return
    count = len(window["group_counts"])
    done, active = store.progress(timestamp, count)
    if len(done) == count:
        token = store.claim(timestamp, "final")
        if token:
            finalize_acd_window.delay(strategy_id, item.id, timestamp, token)
    else:
        for index in range(count):
            if len(active) >= MAX_INFLIGHT:
                break
            if index in done or index in active:
                continue
            token = store.claim(timestamp, index)
            if token:
                # Claim before publish. A lost publish is recovered after its lease,
                # while duplicate/late messages cannot steal another owner's work.
                predict_acd_batch.delay(strategy_id, item.id, timestamp, index, token)
                active.add(index)
    logger.info(
        "[acd groups] strategy(%s) timestamp(%s) expected_groups(%s) completed_batches(%s/%s) "
        "pending_windows(%s) oldest_age(%s)",
        strategy_id,
        timestamp,
        sum(window["group_counts"]),
        len(done),
        count,
        store.client.zcard(store.pending_key),
        int(time.time()) - timestamp,
    )


def predict_batch(strategy_id, item_id, timestamp, chunk, token):
    _, store, window = load_work(strategy_id, item_id, timestamp)
    if not window or not store.activate(timestamp, chunk, token):
        return
    started = time.monotonic()
    requests = store.read(timestamp, f"chunk:{chunk}")
    results = store.results(timestamp, requests)
    missing = [r for r in requests if request_key(r) not in results]
    failures = []
    predictor = BoundedAcdPredictResource()
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
        pending = {executor.submit(predictor, **r): r for r in missing}
        for future in concurrent.futures.as_completed(pending):
            request = pending[future]
            try:
                result = future.result()
                validate_response(request, result)
                results[request_key(request)] = result
                store.write(timestamp, chunk, token, f"result:{request_key(request)}", result)
            except Exception as exc:
                failures.append(type(exc).__name__)
    logger.info(
        "[acd groups] strategy(%s) timestamp(%s) batch(%s) expected(%s) success(%s) errors(%s) seconds(%.3f)",
        strategy_id,
        timestamp,
        chunk,
        len(requests),
        len(results),
        len(failures),
        time.monotonic() - started,
    )
    if failures:
        raise GroupBatchError(f"ACD batch incomplete: {len(failures)} failed requests; successful receipts retained")
    store.write(timestamp, chunk, token, f"done:{chunk}", True)


def finalize(strategy_id, item_id, timestamp, token):
    item, store, window = load_work(strategy_id, item_id, timestamp)
    if not window or not store.activate(timestamp, "final", token):
        return
    if store.head() != timestamp:
        raise GroupBatchError("Only the oldest ACD window may advance detection checkpoints")
    window = store.load(timestamp)
    started = time.monotonic()
    plan = store.read(timestamp, "plan")
    if plan is None:
        done, _ = store.progress(timestamp, len(window["chunks"]))
        if len(done) != len(window["chunks"]):
            raise GroupBatchError("Do not finalize incomplete ACD predictions")
        results = {}
        for requests in window["chunks"]:
            results.update(store.results(timestamp, requests))
        cache = PredictionCache(results)
        checkpoints = []

        def capture(records, anomalies, level):
            cache.check()
            checkpoints.append({"level": level, "anomalies": [a.data_point.record_id for a in anomalies]})

        item.strategy.gen_strategy_snapshot()
        points = [DataPoint(r, item) for r in window["records"]]
        outputs = item.detect(points, acd_predictions=cache, checkpoint_writer=capture)
        cache.check()
        # Freeze output before any checkpoint writes. A retry replays exactly the
        # same normal/abnormal decisions even if the old adapter's order varies.
        plan = {"outputs": outputs, "checkpoints": checkpoints}
        store.write(timestamp, "final", token, "plan", plan)

    points = [DataPoint(r, item) for r in window["records"]]
    for checkpoint in plan["checkpoints"]:
        if not store.owned(timestamp, "final", token):
            raise GroupBatchError("ACD finalizer lost ownership before checkpoint writes")
        ids = set(checkpoint["anomalies"])
        anomalies = [SimpleNamespace(data_point=p) for p in points if p.record_id in ids]
        item._update_monitor_d_checkpoint(points, anomalies, checkpoint["level"], strict=True)
    store.emit(timestamp, token, plan["outputs"])
    publish_and_finish(store, timestamp, window)
    logger.info(
        "[acd groups] strategy(%s) timestamp(%s) finalized_points(%s) anomalies(%s) seconds(%.3f)",
        strategy_id,
        timestamp,
        len(points),
        len(plan["outputs"]),
        time.monotonic() - started,
    )


def publish_and_finish(store, timestamp, window):
    # Signal keys can live on a different Redis shard. Keep the emitted outbox
    # until that publish succeeds. Repeated signals are harmless to Trigger;
    # the anomaly list itself is appended exactly once by the Lua commit.
    plan = store.read(timestamp, "plan")
    if plan is None:
        if store.state(timestamp) == "done":
            return
        raise GroupBatchError("ACD emitted window has no frozen result plan")
    if plan.get("outputs"):
        BaseAbnormalPushProcessor.publish_anomaly_signals([f"{store.strategy_id}.{window['item_id']}"])
    store.finish(timestamp)

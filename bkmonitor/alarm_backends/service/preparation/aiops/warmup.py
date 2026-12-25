"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

from alarm_backends.core.cluster import get_cluster
from alarm_backends.core.control.mixins.detect import algorithm_extra_config
from alarm_backends.core.control.strategy import Strategy
from alarm_backends.core.lock.service_lock import renewing_share_lock
from alarm_backends.core.storage.redis import Cache
from constants.aiops import SDKDetectStatus

logger = logging.getLogger("preparation.aiops")
MAX_DIMENSIONS = 256
QUEUE_INTERVAL = 300
DIMENSION_BACKOFF = 3600


def is_missing_history(error):
    data = getattr(error, "data", None)
    if isinstance(data, dict) and str(data.get("code")) == "1583143":
        return True
    # The HTTP 500 wrapper can contain a bytes repr of the SDK's (code, message) tuple.
    message = data.get("message", "") if isinstance(data, dict) else str(error)
    return bool(re.search(r"""\(['"]1583143['"],""", str(message).replace("\\", "")))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def dimension_id(dimensions):
    # The SDK identifies a series by the sorted names and string values.
    return digest({k: str(v) for k, v in dimensions.items()})


def revision_for(item):
    strategy = item.strategy
    if not item.query_configs:
        return None
    query = item.query_configs[0]
    route = query.get("intelligent_detect") or {}
    if not route.get("use_sdk") or route.get("status") != SDKDetectStatus.READY:
        return None
    if not strategy.config.get("is_enabled", True):
        return None
    return digest(
        [
            item.bk_tenant_id,
            strategy.id,
            strategy.config.get("update_time"),
            item.id,
            strategy.strategy_group_key,
            query.get("id"),
            query.get("agg_dimension"),
            route,
            item.algorithms,
        ]
    )


def enqueue_missing_history(item, failures):
    from alarm_backends.service.preparation.tasks import warmup_kpi_dimensions

    targets = {}
    for dimensions, error, before in failures:
        if is_missing_history(error) and dimensions.get("strategy_id") == item.strategy.id:
            key = dimension_id(dimensions)
            targets[key] = min(targets.get(key, before), before)
    if not targets:
        return
    revision = revision_for(item)
    if not revision:
        return
    cache = Cache("service-lock")
    prefix = f"{get_cluster().name}:kpi-warmup:{revision}"
    if not cache.set(f"{prefix}:scheduled", 1, nx=True, ex=QUEUE_INTERVAL):
        return

    # Bound the message and rotate past recently attempted dimensions on the next pass.
    pending = []
    ordered = sorted(targets)
    for offset in range(0, len(ordered), MAX_DIMENSIONS):
        chunk = ordered[offset : offset + MAX_DIMENSIONS]
        with cache.pipeline(transaction=False) as pipe:
            for key in chunk:
                pipe.exists(f"{prefix}:{key}")
            pending.extend(key for key, seen in zip(chunk, pipe.execute()) if not seen)
        if len(pending) >= MAX_DIMENSIONS:
            break
    if pending:
        warmup_kpi_dimensions.apply_async(
            args=(item.strategy.id, revision, {k: targets[k] for k in pending[:MAX_DIMENSIONS]}),
            expires=QUEUE_INTERVAL,
        )


class ObsoleteWarmup(Exception):
    pass


@dataclass
class Warmup:
    strategy_id: int
    revision: str
    targets: dict[str, int]
    check_lease: Callable

    def check_current(self):
        self.check_lease()
        current = Strategy(self.strategy_id)
        if not current.items or revision_for(current.item) != self.revision:
            raise ObsoleteWarmup

    def cutoff(self, dimensions):
        return self.targets.get(dimension_id({**dimensions, "strategy_id": self.strategy_id}), 0)


def warmup_dimensions(strategy_id, revision, dimensions):
    from alarm_backends.service.preparation.aiops.processor import INIT_DEPEND_MAPPINGS, TsDependPreparationProcess

    strategy = Strategy(strategy_id)
    if not strategy.items or revision_for(strategy.item) != revision:
        return
    item = strategy.item
    algorithms = [a for a in item.algorithms if a["type"] == "IntelligentDetect"]
    if len(algorithms) != 1:
        return
    algorithm = algorithms[0]
    prefix = f"{get_cluster().name}:kpi-warmup:{revision}"
    with renewing_share_lock(f"kpi-warmup:{strategy_id}") as check_lease:
        if check_lease is None:
            return
        with Cache("service-lock").pipeline(transaction=False) as pipe:
            for key in dimensions:
                pipe.set(f"{prefix}:{key}", 1, nx=True, ex=DIMENSION_BACKOFF)
            targets = {key: dimensions[key] for key, acquired in zip(dimensions, pipe.execute()) if acquired}
        if not targets:
            return

        warmup = Warmup(strategy_id, revision, targets, check_lease)
        process = TsDependPreparationProcess()
        extra = algorithm_extra_config(algorithm, item)
        start, end = process.generate_depend_time_range(item, extra)
        end = min(end, max(targets.values()))
        processed = set()
        try:
            process.init_depend_data(
                strategy,
                INIT_DEPEND_MAPPINGS[algorithm["type"]],
                start,
                end,
                processed,
                extra_config=extra,
                warmup=warmup,
            )
        except ObsoleteWarmup:
            logger.info("Stopped stale KPI warmup strategy(%s)", strategy_id)
            return
        logger.info("KPI warmup strategy(%s) requested=%s found=%s", strategy_id, len(targets), len(processed))

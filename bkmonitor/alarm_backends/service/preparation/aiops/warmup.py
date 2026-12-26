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
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from django.core.cache.backends.locmem import LocMemCache

from alarm_backends.core.cluster import get_cluster
from alarm_backends.core.control.mixins.detect import algorithm_extra_config
from alarm_backends.core.control.strategy import Strategy
from alarm_backends.core.lock.service_lock import renewing_share_lock
from alarm_backends.core.storage.redis import Cache
from bkmonitor.data_source.data_source import TimeSeriesDataSource
from constants.aiops import SDKDetectStatus

logger = logging.getLogger("preparation.aiops")
MAX_CANDIDATES = 256
MAX_DIMENSIONS = 64
MAX_WINDOW = 8 * 86400
BASE_QUERY_STEP = 8 * 3600
MAX_RECORDS = 32000
MAX_PARTITIONS = 384
QUEUE_INTERVAL = 300
DIMENSION_BACKOFF = 3600
EMPTY_HISTORY_BACKOFF = 6 * DIMENSION_BACKOFF
_cooled_batches = LocMemCache("kpi-warmup-cooled-batches", {"OPTIONS": {"MAX_ENTRIES": 1024}})


def is_missing_history(error):
    data = getattr(error, "data", None)
    if isinstance(data, dict) and str(data.get("code")) == "1583143":
        return True
    # The HTTP 500 wrapper can contain a bytes repr of the SDK's (code, message) tuple.
    message = data.get("message", "") if isinstance(data, dict) else str(error)
    message = str(message).replace("\\", "")
    return (
        "SDK模型预测历史依赖" in message
        or bool(re.search(r"""\(\s*['"]1583143['"]\s*,""", message))
        or bool(re.search(r"""['"]code['"]\s*:\s*['"]?1583143['"]?\s*[,}]""", message))
    )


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
            int(strategy.id),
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

    strategy_id = int(item.strategy.id)
    fields = supported_fields(item)
    if not fields or sum(a["type"] == "IntelligentDetect" for a in item.algorithms) != 1:
        return
    targets = {}
    for dimensions, error, before in failures:
        if is_missing_history(error) and str(dimensions.get("strategy_id")) == str(strategy_id):
            if set(dimensions) != fields | {"strategy_id"} or not safe_values(dimensions):
                continue
            dimensions = {**dimensions, "strategy_id": strategy_id}
            key = dimension_id(dimensions)
            if key not in targets or before < targets[key][0]:
                targets[key] = (int(before), dimensions)
    if not targets:
        return
    revision = revision_for(item)
    if not revision:
        return
    cache = Cache("service-lock")
    prefix = f"{get_cluster().name}:kpi-warmup:{revision}"
    scheduled = f"{prefix}:scheduled"
    if cache.exists(scheduled):
        return

    # Rotate the bounded candidate window without scanning one Redis key per failed series.
    ordered = sorted(targets)
    if len(ordered) > MAX_CANDIDATES:
        start = (int(time.time()) // QUEUE_INTERVAL * MAX_CANDIDATES) % len(ordered)
        ordered = (ordered[start:] + ordered[:start])[:MAX_CANDIDATES]
    # Skip repeated scans only for this exact set, never for a new batch of the same strategy.
    batch = digest([prefix, ordered])
    if _cooled_batches.get(batch):
        return
    started = time.monotonic()
    with cache.pipeline(transaction=False) as pipe:
        for key in ordered:
            pipe.pttl(f"{prefix}:{key}")
        remaining = pipe.execute()
    # PTTL returns -2 for a missing key and -1 for an existing key without an expiry.
    pending = select_targets({k: targets[k] for k, ttl in zip(ordered, remaining) if ttl == -2}, fields)
    if not pending:
        timeout = min(QUEUE_INTERVAL, min(remaining) / 1000) - (time.monotonic() - started)
        if timeout > 0:
            _cooled_batches.set(batch, True, timeout=timeout)
        return

    # Only a producer with eligible targets can claim the shared slot.
    if cache.set(scheduled, 1, nx=True, ex=QUEUE_INTERVAL):
        warmup_kpi_dimensions.apply_async(
            args=(strategy_id, revision, pending),
            argsrepr=f"({strategy_id}, <revision>, {len(pending)} targets)",
            expires=QUEUE_INTERVAL,
        )


def supported_fields(item):
    # Arbitrary expressions, OR predicates and PromQL cannot safely be narrowed this way.
    if len(item.query_configs) != 1 or len(item.data_sources) != 1 or item.functions or item.query_output_config:
        return set()
    source = item.data_sources[0]
    if not isinstance(source, TimeSeriesDataSource) or source.functions or source.time_offset:
        return set()
    fields = set(item.query_configs[0].get("agg_dimension") or [])
    if not fields or "strategy_id" in fields or fields != set(source.group_by) or len(fields) > 8:
        return set()
    if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field) or "__" in field for field in fields):
        return set()
    if any(str(cond.get("condition", "and")).lower() == "or" for cond in source.where):
        return set()
    if any(f"{field}__eq" in source.filter_dict or field in source.filter_dict for field in fields):
        return set()
    if int(item.query_configs[0].get("agg_interval", 60)) < 60:
        return set()
    return fields


def safe_values(dimensions):
    return all(type(v) in (str, int) and 0 < len(str(v).strip()) and len(str(v)) <= 128 for v in dimensions.values())


def select_targets(candidates, fields, limit=None):
    limit = MAX_DIMENSIONS if limit is None else limit
    # Filters are OR within a field and AND between fields. Bound their Cartesian product too.
    values = {field: set() for field in fields}
    selected = {}
    for key, target in candidates.items():
        _, dimensions = target
        expanded = {field: seen | {str(dimensions[field])} for field, seen in values.items()}
        if math.prod(map(len, expanded.values())) <= limit:
            selected[key] = target
            values = expanded
        if len(selected) >= limit:
            break
    return selected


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

    strategy_id = int(strategy_id)
    strategy = Strategy(strategy_id)
    if not strategy.items or revision_for(strategy.item) != revision:
        return
    item = strategy.item
    algorithms = [a for a in item.algorithms if a["type"] == "IntelligentDetect"]
    if len(algorithms) != 1:
        return
    algorithm = algorithms[0]
    fields = supported_fields(item)
    if not fields or not dimensions or len(dimensions) > MAX_DIMENSIONS:
        return
    for key, target in dimensions.items():
        if not isinstance(target, list | tuple) or len(target) != 2:
            return
        before, values = target
        if (
            not isinstance(before, int)
            or not isinstance(values, dict)
            or values.get("strategy_id") != strategy_id
            or set(values) != fields | {"strategy_id"}
            or not safe_values(values)
            or dimension_id(values) != key
        ):
            return
    if len(select_targets(dimensions, fields)) != len(dimensions):
        return
    prefix = f"{get_cluster().name}:kpi-warmup:{revision}"
    # Bound the combined load across strategies and workers in the same cluster.
    with renewing_share_lock("kpi-warmup") as check_lease:
        if check_lease is None:
            return
        process = TsDependPreparationProcess()
        extra = algorithm_extra_config(algorithm, item)
        start, end = process.generate_depend_time_range(item, extra)
        start = max(start, end - MAX_WINDOW)
        dimensions = {key: target for key, target in dimensions.items() if target[0] > start}
        if start >= end or not dimensions:
            return
        # Each selected series writes one Redis hash field per slice. Keep its complete
        # history window and defer excess series without putting them on cooldown.
        slices = math.ceil((end - start) / BASE_QUERY_STEP)
        limit = min(MAX_DIMENSIONS, MAX_PARTITIONS // slices)
        dimensions = select_targets(dimensions, fields, limit)
        with Cache("service-lock").pipeline(transaction=False) as pipe:
            for key in dimensions:
                pipe.set(f"{prefix}:{key}", 1, nx=True, ex=DIMENSION_BACKOFF)
            targets = {key: dimensions[key][0] for key, acquired in zip(dimensions, pipe.execute()) if acquired}
        if not targets:
            return

        warmup = Warmup(strategy_id, revision, targets, check_lease)
        end = min(end, max(targets.values()))
        processed = set()
        source = item.data_sources[0]
        original = source.filter_dict
        filters = {f"{field}__eq": sorted({str(dimensions[k][1][field]) for k in targets}) for field in fields}
        # An empty recent slice may be an outage. Cover the full window, combining
        # slices only when even the dense Cartesian product fits the point budget.
        combinations = math.prod(len(values) for values in filters.values())
        points_per_series = math.ceil((end - start) / 60) + 1
        step = end - start if combinations * points_per_series <= MAX_RECORDS else BASE_QUERY_STEP
        source.filter_dict = {**original, **filters}
        try:
            while start < end:
                warmup.check_current()
                lower = max(start, end - step)
                records = item.query_record(lower, end)
                if len(records) > MAX_RECORDS or item.query.is_partial:
                    logger.warning("Aborted oversized or partial KPI warmup strategy(%s)", strategy_id)
                    return
                if records:
                    process.init_depend_data_by_records(
                        strategy,
                        INIT_DEPEND_MAPPINGS[algorithm["type"]],
                        records,
                        processed,
                        extra_config=extra,
                        warmup=warmup,
                    )
                end = lower
            # Only a complete scan proves absence. Match the same normalized identity
            # as cutoff(), even if the data source returned numeric labels as strings.
            found = {dimension_id({**dict(labels), "strategy_id": strategy_id}) for labels in processed}
            missing = targets.keys() - found
            if missing:
                warmup.check_current()
                with Cache("service-lock").pipeline(transaction=False) as pipe:
                    for key in missing:
                        pipe.expire(f"{prefix}:{key}", EMPTY_HISTORY_BACKOFF)
                    pipe.execute()
        except ObsoleteWarmup:
            logger.info("Stopped stale KPI warmup strategy(%s)", strategy_id)
            return
        finally:
            source.filter_dict = original
        logger.info("KPI warmup strategy(%s) requested=%s found=%s", strategy_id, len(targets), len(processed))

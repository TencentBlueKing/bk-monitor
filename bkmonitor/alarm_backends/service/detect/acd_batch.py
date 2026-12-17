"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
import logging
from collections import Counter, defaultdict

from django.conf import settings

from alarm_backends.core.cache import key
from alarm_backends.core.storage.redis_cluster import routed_client

logger = logging.getLogger("detect")
CHUNK = 10000
SIZE = "__acd_batch_size"


def enabled(items):
    ids = settings.ACD_SINGLE_TIMESTAMP_STRATEGY_IDS
    if not ids or len(items) != 1:
        return False
    item = items[0]
    if int(item.strategy.id) not in ids or len(item.strategy.items) != 1 or not item.strategy.use_api_sdk:
        return False
    types = {algorithm["type"] for algorithm in item.algorithms}
    return sum(a["type"] == "AbnormalCluster" for a in item.algorithms) == 1 and types in (
        {"AbnormalCluster"},
        {"AbnormalCluster", "Threshold"},
    )


def restored_peers(item, fresh, duplicates):
    config = next(a["config"] for a in item.algorithms if a["type"] == "AbnormalCluster")
    fields = config.get("group") or []
    changed = {(p.time, tuple(p.raw_data.get(f) for f in fields)) for p in fresh}
    for stamp, rows in duplicates.items():
        for row in rows:
            if (stamp, tuple(row.get(f) for f in fields)) in changed:
                yield row


def limit_size(records, group):
    counts = Counter(r.time for r in records)
    rejected = {t for t, n in counts.items() if n > settings.SQL_MAX_LIMIT}
    if not rejected:
        return records, rejected
    logger.error("ACD group %s skipping oversized timestamps: %s", group, sorted(rejected))
    return [r for r in records if r.time not in rejected], rejected


def contiguous_checkpoint(results, timestamp, count):
    receipts = defaultdict(list)
    for result in results:
        receipts[result["sub_task_id"]].append(result)
    stamp = 0
    for index in range(1, count + 1):
        matches = receipts[f"{timestamp}.{index}"]
        if len(matches) != 1 or not matches[0]["result"]:
            break
        progress = matches[0]["process_counts"].get("acd_checkpoint")
        if not progress or (not progress["time"] and not progress.get("oversized")):
            break
        stamp = max(stamp, progress["time"])
        if not progress["complete"]:
            break
    return stamp


def enqueue(client, queue, records, ttl):
    by_time = defaultdict(list)
    for record in records:
        by_time[record.time].append(record.data)
    with routed_client(client, queue) as direct:
        for stamp in sorted(by_time):
            rows = by_time[stamp]
            if len(rows) > settings.SQL_MAX_LIMIT:
                raise ValueError("ACD batch size exceeds SQL_MAX_LIMIT")
            # MULTI keeps chunks together. Zero marks continuations even if a legacy reader took the header.
            pipe = direct.pipeline(transaction=True)
            for offset in range(0, len(rows), CHUNK):
                pipe.lpush(
                    queue,
                    *(
                        json.dumps({SIZE: len(rows) if i == 0 else 0, **row})
                        for i, row in enumerate(rows[offset : offset + CHUNK], offset)
                    ),
                )
            pipe.expire(queue, ttl)
            pipe.execute()


def has_header(raw):
    prefix = '{"' + SIZE + '":'
    return raw.startswith(prefix.encode() if isinstance(raw, bytes) else prefix)


def read(client, queue):
    first = client.lindex(queue, -1)
    if first is None or not has_header(first):
        return None
    try:
        size = json.loads(first)[SIZE]
        if type(size) is not int or not 0 < size <= settings.SQL_MAX_LIMIT:
            raise ValueError("Invalid ACD batch size")
        rows = [json.loads(raw) for raw in reversed(client.lrange(queue, -size, -1))]
        if len(rows) != size or any(
            row.pop(SIZE, None) != (0 if i else size)
            or row["time"] != rows[0]["time"]
            or not {"record_id", "value", "dimensions", "dimension_fields"} <= row.keys()
            for i, row in enumerate(rows)
        ):
            raise ValueError("Incomplete ACD timestamp batch")
        return rows
    except (ValueError, AttributeError, KeyError, TypeError):
        # Stop before the next header or legacy record, and bound cleanup per task.
        count = 1
        for raw in reversed(client.lrange(queue, -CHUNK, -2)):
            try:
                if json.loads(raw).get(SIZE) != 0:
                    break
            except (ValueError, AttributeError):
                pass
            count += 1
        logger.exception("Discarding %s corrupted ACD records from %s", count, queue)
        client.ltrim(queue, 0, -count - 1)
        return []


def publish(strategy_id, item_id, outputs):
    """Under the strategy detect lock, publish new anomaly IDs and remember them in one transaction."""
    if not outputs:
        return 0
    queue = key.ANOMALY_LIST_KEY.get_key(strategy_id=strategy_id, item_id=item_id)
    seen = f"{queue}.acd.{outputs[0]['data']['time']}"
    with routed_client(key.ANOMALY_LIST_KEY.client, queue) as direct:
        known = {v.decode() if isinstance(v, bytes) else v for v in direct.smembers(seen)}
        new_ids = set()
        payloads = []
        for output in outputs:
            levels = {}
            for level, info in output["anomaly"].items():
                ident = info["anomaly_id"]
                if ident not in known and ident not in new_ids:
                    levels[level] = info
                    new_ids.add(ident)
            if levels:
                payloads.append(json.dumps({**output, "anomaly": levels}))
        if payloads:
            pipe = direct.pipeline(transaction=True)
            pipe.lpush(queue, *payloads)
            pipe.expire(queue, key.ANOMALY_LIST_KEY.ttl)
            pipe.sadd(seen, *new_ids)
            pipe.expire(seen, key.ANOMALY_LIST_KEY.ttl)
            pipe.execute()
        return len(payloads)

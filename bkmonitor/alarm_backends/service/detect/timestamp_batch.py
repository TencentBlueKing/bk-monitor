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
from collections import defaultdict

from django.conf import settings

BATCH_FIELD = "__detect_timestamp__"
GROUP_PREFIX = "single_timestamp:"
# Only adapters whose temporal requirements have regression coverage may opt in.
ALGORITHM_REQUIREMENTS = {"Threshold": "point", "AbnormalCluster": "complete_peers"}


def enabled(strategy_id):
    return str(strategy_id) in {str(i) for i in settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS}


def access_group_key(query_key, strategy_id):
    return f"{GROUP_PREFIX}{strategy_id}:{query_key}" if enabled(strategy_id) else query_key


def matches_access_group(strategy_id, group_key):
    if enabled(strategy_id):
        return group_key.startswith(f"{GROUP_PREFIX}{strategy_id}:")
    return not group_key.startswith(GROUP_PREFIX)


def access_enabled(items):
    if not settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS:
        return False
    selected = [item for item in items if enabled(item.strategy.id)]
    if not selected:
        return False
    if len(selected) != len(items) or len({str(item.strategy.id) for item in selected}) != 1:
        raise ValueError("Single-timestamp strategies must not share an access group")
    for item in selected:
        types = {a["type"] for a in item.algorithms}
        if len(item.strategy.items) != 1 or not types or not types <= ALGORITHM_REQUIREMENTS.keys():
            raise ValueError("Single-timestamp mode requires one item with supported algorithm requirements")
        if any(ALGORITHM_REQUIREMENTS[t] == "complete_peers" for t in types) and not any(
            q.get("intelligent_detect", {}).get("use_sdk") for q in item.query_configs
        ):
            raise ValueError("Complete-peer detection requires an SDK query")
    return True


def pack(item, changed, complete):
    # A late/new peer needs the complete comparison set, including already-seen peers.
    timestamps = {record.time for record in changed}
    groups = defaultdict(list)
    for record in complete:
        if record.time in timestamps and record.is_retains[item.id] and not record.inhibitions[item.id]:
            groups[record.time].append(record.data)
            if len(groups[record.time]) > settings.DETECT_BATCH_MAX_POINTS:
                raise ValueError("Detection batch point capacity exceeded")
    return [{BATCH_FIELD: timestamp, "records": records} for timestamp, records in sorted(groups.items())]


def is_packed(raw):
    prefix = '{"' + BATCH_FIELD + '":'
    return raw.startswith(prefix.encode() if isinstance(raw, bytes) else prefix)


def unpack(payload):
    if not isinstance(payload, dict) or BATCH_FIELD not in payload:
        raise ValueError("Drain legacy data before enabling single-timestamp mode")
    records = payload.get("records")
    if (
        not isinstance(records, list)
        or not records
        or any(not isinstance(r, dict) or r.get("time") != payload[BATCH_FIELD] for r in records)
    ):
        raise ValueError("Invalid complete-timestamp message; keep it in the queue")
    if len(records) > settings.DETECT_BATCH_MAX_POINTS:
        raise ValueError("Detection batch point capacity exceeded")
    return records


def decode(raw):
    size = len(raw.encode() if isinstance(raw, str) else raw)
    if size > settings.DETECT_BATCH_MAX_BYTES:
        raise ValueError("Detection batch byte capacity exceeded")
    return unpack(json.loads(raw))


# Keep counters and queue mutations atomic; LLEN now counts timestamps, not points.
ENQUEUE = """
local n = redis.call('LLEN', KEYS[1])
local points, bytes = 0, 0
if n > 0 then
    local stats = redis.call('HMGET', KEYS[2], 'messages', 'points', 'bytes')
    if tonumber(stats[1]) ~= n or not tonumber(stats[2]) or not tonumber(stats[3]) then
        return {-2, n}
    end
    points, bytes = tonumber(stats[2]), tonumber(stats[3])
end
local added = #ARGV - 6
local total_points = points + tonumber(ARGV[5])
local total_bytes = bytes + tonumber(ARGV[6])
if n + added > tonumber(ARGV[2]) or total_points > tonumber(ARGV[3]) or total_bytes > tonumber(ARGV[4]) then
    return {-1, n, points, bytes}
end
for i = 7, #ARGV do redis.call('LPUSH', KEYS[1], ARGV[i]) end
redis.call('HSET', KEYS[2], 'messages', n + added, 'points', total_points, 'bytes', total_bytes)
redis.call('EXPIRE', KEYS[1], ARGV[1])
redis.call('EXPIRE', KEYS[2], ARGV[1])
return {1, n + added, total_points, total_bytes}
"""

REMOVE = """
local n = redis.call('LLEN', KEYS[1])
if redis.call('LINDEX', KEYS[1], -1) ~= ARGV[1] then return -1 end
local stats = redis.call('HMGET', KEYS[2], 'messages', 'points', 'bytes')
local points, bytes = tonumber(stats[2]), tonumber(stats[3])
if tonumber(stats[1]) ~= n or not points or not bytes or points < tonumber(ARGV[2]) or bytes < #ARGV[1] then
    return -2
end
redis.call('RPOP', KEYS[1])
if n == 1 then
    redis.call('DEL', KEYS[2])
else
    redis.call('HINCRBY', KEYS[2], 'messages', -1)
    redis.call('HINCRBY', KEYS[2], 'points', -tonumber(ARGV[2]))
    redis.call('HINCRBY', KEYS[2], 'bytes', -#ARGV[1])
end
return n - 1
"""


def _run_script(client, script, queue_key, capacity_key, *args):
    from alarm_backends.core.storage.redis_cluster import RedisProxy, get_node_by_strategy_id

    # RedisProxy routes by the first argument; EVAL's first argument is Lua, not a key.
    if isinstance(client, RedisProxy):
        client = client.get_client(get_node_by_strategy_id(queue_key.strategy_id))
    return client.eval(script, 2, queue_key, capacity_key, *args)


def enqueue(client, queue_key, capacity_key, batches, ttl):
    payloads, points, size = [], 0, 0
    for batch in batches:
        records = unpack(batch)
        raw = json.dumps(batch)
        decode(raw)
        payloads.append(raw)
        points += len(records)
        size += len(raw.encode())
        if (
            len(payloads) > settings.DETECT_BATCH_QUEUE_MAX_MESSAGES
            or points > settings.DETECT_BATCH_QUEUE_MAX_POINTS
            or size > settings.DETECT_BATCH_QUEUE_MAX_BYTES
        ):
            raise ValueError("Detection batch input exceeds queue capacity")
    if not payloads:
        return [0, 0, 0]
    previous = client.lindex(queue_key, -1)
    if previous:
        decode(previous)
    result = _run_script(
        client,
        ENQUEUE,
        queue_key,
        capacity_key,
        ttl,
        settings.DETECT_BATCH_QUEUE_MAX_MESSAGES,
        settings.DETECT_BATCH_QUEUE_MAX_POINTS,
        settings.DETECT_BATCH_QUEUE_MAX_BYTES,
        points,
        size,
        *payloads,
    )
    if result[0] < 0:
        raise ValueError(f"Detection batch queue capacity/accounting rejected enqueue: {result}")
    return result[1:]


def remove(client, queue_key, capacity_key, raw, records):
    remaining = _run_script(client, REMOVE, queue_key, capacity_key, raw, len(records))
    if remaining < 0:
        raise ValueError("Detection batch queue changed or capacity accounting missing; keep data")
    return remaining

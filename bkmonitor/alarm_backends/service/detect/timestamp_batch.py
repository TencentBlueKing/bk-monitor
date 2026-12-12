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
from contextlib import nullcontext

from django.conf import settings

BATCH_FIELD = "__detect_timestamp__"
GROUP_PREFIX = "single_timestamp:"
DUPLICATE_ROUTE_FIELD = "duplicate_strategy_id"
# Only adapters whose temporal requirements have regression coverage may opt in.
ALGORITHM_REQUIREMENTS = {"Threshold": "point", "AbnormalCluster": "complete_peers"}


def enabled(strategy_id):
    return str(strategy_id) in {str(i) for i in settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS}


def access_group_key(query_key, strategy_id):
    return f"{GROUP_PREFIX}{strategy_id}:{query_key}" if enabled(strategy_id) else query_key


def matches_access_group(strategy_id, group_key, item_group=None):
    if item_group:
        return item_group == group_key
    if group_key.startswith(GROUP_PREFIX):
        return group_key.startswith(f"{GROUP_PREFIX}{strategy_id}:")
    return True


def item_enabled(item):
    # The allowlist expresses intent; published collection identity commits the format switch.
    return enabled(item.strategy.id) and item.item_config.get("query_md5", "").startswith(
        f"{GROUP_PREFIX}{item.strategy.id}:"
    )


def duplicate_route_id(members):
    if DUPLICATE_ROUTE_FIELD in members:
        return int(members[DUPLICATE_ROUTE_FIELD])
    return min((int(sid) for sid in members if str(sid).isdigit()), default=None)


def access_enabled(items):
    if not settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS:
        return False
    selected = [item for item in items if item_enabled(item)]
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
CAPACITY_READ = """
local n = redis.call('LLEN', KEYS[1])
local points, bytes = 0, 0
if n > 0 then
    local stats = redis.call('HMGET', KEYS[2], 'messages', 'points', 'bytes')
    if tonumber(stats[1]) ~= n or not tonumber(stats[2]) or not tonumber(stats[3]) then
        return {-2, n}
    end
    points, bytes = tonumber(stats[2]), tonumber(stats[3])
end
"""

CAPACITY = CAPACITY_READ + "return {n, points, bytes}"
ENQUEUE = (
    CAPACITY_READ
    + """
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
)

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


def _routed_client(client, strategy_id):
    from alarm_backends.core.storage.redis_cluster import RedisProxy, get_node_by_strategy_id

    return client.get_client(get_node_by_strategy_id(strategy_id)) if isinstance(client, RedisProxy) else client


def _run_script(client, script, queue_key, capacity_key, *args):
    # RedisProxy routes by the first argument; EVAL's first argument is Lua, not a key.
    return _routed_client(client, queue_key.strategy_id).eval(script, 2, queue_key, capacity_key, *args)


def capacity_boundary(item, records, client=None):
    """Choose an oldest prefix; enqueue still atomically rechecks the budget before writing."""
    from alarm_backends.core.cache import key

    queue_key = key.DATA_LIST_KEY.get_key(strategy_id=item.strategy.id, item_id=item.id)
    capacity_key = key.DATA_BATCH_CAPACITY_KEY.get_key(strategy_id=item.strategy.id, item_id=item.id)
    client = client or key.DATA_LIST_KEY.client
    stats = _run_script(client, CAPACITY, queue_key, capacity_key)
    if stats[0] < 0:
        raise ValueError("Detection batch queue capacity accounting is missing")
    messages, points, size = stats
    changed = [record for record in records if not record.is_duplicate]
    for batch in pack(item, changed, records):
        raw = json.dumps(batch)
        decode(raw)
        messages += 1
        points += len(batch["records"])
        size += len(raw.encode())
        if (
            messages > settings.DETECT_BATCH_QUEUE_MAX_MESSAGES
            or points > settings.DETECT_BATCH_QUEUE_MAX_POINTS
            or size > settings.DETECT_BATCH_QUEUE_MAX_BYTES
        ):
            boundary = batch[BATCH_FIELD]
            if not any(record.time < boundary for record in records):
                raise ValueError("Detection batch queue has no capacity for the oldest timestamp")
            return boundary
    return None


def require_access_lock(lock):
    from core.errors.alarm_backends import LockError

    if not lock.refresh():
        raise LockError(msg="Access state handoff lost its source lock")


def inherit_access_state(
    source_group,
    target_group,
    source_strategy_id,
    target_strategy_id,
    interval=60,
    lookback=1,
    *,
    source_lock=None,
    replace_unpublished=False,
    additional_locks=(),
):
    """Copy under the access writer's lock; cache refresh holds it through group publication."""
    from alarm_backends.core.cache import key
    from alarm_backends.core.lock.service_lock import service_lock

    guard = (
        nullcontext(source_lock)
        if source_lock is not None
        else service_lock(key.SERVICE_LOCK_ACCESS, strategy_group_key=source_group)
    )
    with guard as lock:

        def renew_locks():
            for held in (lock, *additional_locks):
                require_access_lock(held)

        renew_locks()
        checkpoints = key.STRATEGY_CHECKPOINT_KEY.client
        source_checkpoint = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=source_group)
        target_checkpoint = key.STRATEGY_CHECKPOINT_KEY.get_key(strategy_group_key=target_group)
        if not replace_unpublished and checkpoints.get(target_checkpoint) is not None:
            return True
        checkpoint = checkpoints.get(source_checkpoint)
        if checkpoint is None:
            if replace_unpublished:
                checkpoints.delete(target_checkpoint)
            return False
        source = _routed_client(key.ACCESS_DUPLICATE_KEY.client, source_strategy_id)
        target = _routed_client(key.ACCESS_DUPLICATE_KEY.client, target_strategy_id)
        # Probe only the aligned lookback window, never SCAN a shared Redis database.
        last_time = int(checkpoint)
        for timestamp in range(last_time - lookback * interval, last_time + 1, interval):
            renew_locks()
            source_key = key.ACCESS_DUPLICATE_KEY.get_key(strategy_group_key=source_group, dt_event_time=timestamp)
            ttl = source.ttl(source_key)
            if ttl == -2 or ttl == 0:
                continue
            members = list(source.smembers(source_key))
            renew_locks()
            if not members:
                continue
            target_key = key.ACCESS_DUPLICATE_KEY.get_key(strategy_group_key=target_group, dt_event_time=timestamp)
            for offset in range(0, len(members), 10000):
                renew_locks()
                pipeline = target.pipeline(transaction=False)
                pipeline.sadd(target_key, *members[offset : offset + 10000])
                pipeline.expire(target_key, ttl if ttl > 0 else key.ACCESS_DUPLICATE_KEY.ttl)
                pipeline.execute()
                renew_locks()
        if checkpoints.get(source_checkpoint) != checkpoint:
            raise ValueError("Drain source access tasks before moving collection state")
        renew_locks()
        # An unpublished target has no consumers; a failed cache publication must refresh its snapshot.
        checkpoints.set(target_checkpoint, checkpoint, ex=key.STRATEGY_CHECKPOINT_KEY.ttl, nx=not replace_unpublished)
        return True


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

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from contextlib import contextmanager
from uuid import uuid4

from django.conf import settings
from redis.exceptions import LockError
from redis.lock import Lock

from alarm_backends.core.cache import key
from alarm_backends.core.lock.service_lock import renewing_redis_lock, service_lock
from alarm_backends.service.detect.timestamp_batch import GROUP_PREFIX, _routed_client, require_access_lock

LEASE_SECONDS = 180


def payload_ttl():
    return max(key.ACCESS_BATCH_DATA_KEY.ttl, 2 * LEASE_SECONDS + 60)


REGISTER = """
if redis.call('SISMEMBER', KEYS[1], ARGV[1]) == 1 then return 0 end
if ARGV[2] ~= '' then
    local used = 0
    if redis.call('HLEN', KEYS[2]) >= tonumber(ARGV[4]) then return -1 end
    for _, reservation in ipairs(redis.call('HVALS', KEYS[2])) do
        used = used + tonumber(string.match(reservation, '^%d+'))
    end
    if used + tonumber(ARGV[2]) > tonumber(ARGV[5]) then return -1 end
    redis.call('HSET', KEYS[2], ARGV[1], ARGV[2] .. ':' .. ARGV[3])
end
if redis.call('EXISTS', KEYS[1]) == 0 then
    redis.call('SADD', KEYS[1], 'unverified')
end
return redis.call('SADD', KEYS[1], ARGV[1])
"""


class MissingPayload(ValueError):
    """A failed receipt cannot prove this delivery was consumed."""


class PayloadLock(Lock):
    """Refresh the separately routed payload before extending the lease."""

    def __init__(self, *args, payload_key, **kwargs):
        super().__init__(*args, **kwargs)
        self.payload_key = payload_key

    def refresh_payload(self):
        # Leave a full lease plus a retry margin for takeover after SIGKILL.
        return key.ACCESS_BATCH_DATA_KEY.client.expire(self.payload_key, payload_ttl())

    def do_acquire(self, token):
        # A missing payload still needs the normal duplicate check or failure receipt.
        self.available = self.refresh_payload()
        return super().do_acquire(token)

    def do_reacquire(self):
        if not self.refresh_payload():
            raise LockError("Access batch payload expired during renewal")
        return super().do_reacquire()


class DeliveryBusy(Exception):
    """A duplicate delivery must wait for the current owner."""


# The queued marker stays until terminal completion. Losing the child lease
# allows takeover but never constitutes proof of completion.
START = """
if redis.call('GET', KEYS[2]) ~= ARGV[1] then return -1 end
if redis.call('EXISTS', KEYS[1]) == 0 then
    redis.call('SADD', KEYS[1], 'unverified')
end
if ARGV[2] ~= '' and redis.call('SISMEMBER', KEYS[1], ARGV[2]) == 0
    and (ARGV[4] == '0' or redis.call('SISMEMBER', KEYS[1], 'unverified') == 0) then
    return 0
end
redis.call('SADD', KEYS[1], 'tracked', ARGV[3])
return 1
"""

FINISH = """
if redis.call('GET', KEYS[2]) ~= ARGV[1] then return 0 end
redis.call('HDEL', KEYS[3], ARGV[2])
return redis.call('SREM', KEYS[1], ARGV[2])
"""

RETIRE = """
if redis.call('EXISTS', KEYS[2]) == 1 then return -1 end
redis.call('HDEL', KEYS[3], ARGV[1])
return redis.call('SREM', KEYS[1], ARGV[1])
"""

# Never infer a successful initial drain from a normal producer exit. Only
# reap this version's leased attempts, never unleased or queued deliveries.
DRAIN = """
local ready = false
local unknown = false
for _, member in ipairs(redis.call('SMEMBERS', KEYS[1])) do
    if member == 'tracked' then ready = true
    elseif member == 'unverified' then unknown = true
    elseif string.sub(member, 1, 11) == 'running:v2:' and
           redis.call('EXISTS', KEYS[1] .. ':' .. member) == 0 then
        redis.call('SREM', KEYS[1], member)
    else return 0 end
end
if ARGV[1] == 'confirm' then
    redis.call('SADD', KEYS[1], 'tracked')
    redis.call('SREM', KEYS[1], 'unverified')
    return 1
end
return ready and not unknown and 1 or 0
"""


def _index(group):
    # Lifecycle state uses the same fixed route as the group's access lock/checkpoint.
    return _routed_client(key.ACCESS_BATCH_PENDING_KEY.client, 0), key.ACCESS_BATCH_PENDING_KEY.get_key(
        strategy_group_key=group
    )


def tracking_required(group):
    if not settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS or group.startswith(GROUP_PREFIX):
        return False
    from alarm_backends.core.cache.strategy import StrategyCacheManager

    # A drained source keeps its index after isolation. It must not opt its remaining peers in.
    ids = set(StrategyCacheManager.get_strategy_group_detail(group))
    return bool(ids & {str(sid) for sid in settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS})


@contextmanager
def track_producer(group, task_id=None, payload_key=None, *, legacy=False):
    """Yield a lease check, or None for a completed child delivery."""
    client, name = _index(group)
    queued = f"queued:{task_id}" if task_id is not None else ""
    member = queued or f"running:v2:{uuid4().hex}"
    lock_name = f"{name}:{member}"
    if payload_key is None:
        lock = client.lock(lock_name, timeout=LEASE_SECONDS, thread_local=False)
    else:
        lock = PayloadLock(client, lock_name, timeout=LEASE_SECONDS, thread_local=False, payload_key=payload_key)
    with renewing_redis_lock(lock, LEASE_SECONDS) as check:
        if check is None:
            if task_id is not None:
                raise DeliveryBusy(task_id)
            raise RuntimeError("Cannot acquire legacy access attempt lease")
        token = lock.local.token
        # Only a pre-upgrade delivery with real data can lack a registration.
        adopt = int(legacy and payload_key is not None and lock.available)
        started = client.eval(START, 2, name, lock.name, token, queued, member, adopt)
        if started < 0:
            raise RuntimeError("Legacy access attempt lease expired before registration")
        if not started:
            yield None
            return

        if payload_key is not None and not lock.available:
            raise MissingPayload("Legacy access batch payload missing or expired")

        def verify():
            check()
            if not lock.owned():
                raise RuntimeError("Lost legacy access attempt lease")

        def finish():
            if payload_key is not None:
                check()
                if not lock.refresh_payload():
                    raise MissingPayload("Legacy access batch payload missing or expired")
            return client.eval(FINISH, 3, name, lock.name, name + ":reserved", token, member)

        try:
            yield verify
        except MissingPayload:
            # Block handoff until recovery or explicit reconciliation.
            raise
        except Exception:
            # Ordinary task errors are terminal. A killed worker never retires
            # the marker, and an expired owner cannot finish its successor.
            finish()
            raise
        else:
            retired = finish()
            if queued and not retired:
                raise DeliveryBusy(task_id)
            if payload_key is not None:
                # Never delete recovery data before the owner has committed completion.
                key.ACCESS_BATCH_DATA_KEY.client.delete(payload_key)


def register(group, task_id, payload_key=None, size=None):
    client, name = _index(group)
    result = client.eval(
        REGISTER,
        2,
        name,
        name + ":reserved",
        f"queued:{task_id}",
        size if payload_key is not None else "",
        getattr(payload_key, "strategy_id", ""),
        settings.DETECT_BATCH_QUEUE_MAX_MESSAGES,
        settings.DETECT_BATCH_QUEUE_MAX_BYTES,
    )
    if result < 0:
        key.ACCESS_BATCH_DATA_KEY.client.delete(payload_key)
        raise ValueError("Over-capacity legacy access delivery")
    if not result:
        raise ValueError("Duplicate legacy access delivery")
    # Queue residence is unbounded. Only budgeted, registered payloads may
    # outlive their staging TTL. The first claim restores the finite lease TTL.
    if payload_key is not None and not key.ACCESS_BATCH_DATA_KEY.client.persist(payload_key):
        raise MissingPayload("Cannot retain queued access batch payload")


def legacy_payload_key(group, task_id):
    """Old messages carry no routing ID. Probe this exact key on each service shard."""
    from alarm_backends.core.storage import redis_cluster

    payload = key.ACCESS_BATCH_DATA_KEY.get_key(strategy_group_key=group, sub_task_id=task_id)
    client = key.ACCESS_BATCH_DATA_KEY.client
    if isinstance(client, redis_cluster.RedisProxy):
        with redis_cluster.routing_snapshot():
            for router in redis_cluster.STRATEGY_ROUTER_CACHE or ():
                if client.get_client(router.node).exists(payload):
                    payload.strategy_id = router.strategy_score - 1
                    return payload
    payload.strategy_id = 0
    return payload


def require_drained(group):
    client, name = _index(group)
    if not client.eval(DRAIN, 1, name, "check"):
        raise ValueError("Legacy access batches are pending or their initial drain is unverified; defer isolation")


def confirm_drained(group, retire_task=None):
    """Caller has separately verified pre-upgrade broker deliveries and stopped scheduling."""
    from alarm_backends.core.cache.strategy import StrategyCacheManager

    with service_lock(key.SERVICE_LOCK_ACCESS, strategy_group_key=group) as lock:
        members = StrategyCacheManager.get_strategy_group_detail(group)
        if group.startswith(GROUP_PREFIX) or not any(str(sid).isdigit() for sid in members):
            raise ValueError("Expected an existing legacy source group")
        client, name = _index(group)
        require_access_lock(lock)
        if retire_task is not None:
            # Explicit reconciliation is separate from confirming the entire group.
            queued = f"queued:{retire_task}"
            reserved = name + ":reserved"
            reservation = client.hget(reserved, queued)
            if client.eval(RETIRE, 3, name, f"{name}:{queued}", reserved, queued) != 1:
                raise ValueError("Delivery is active or not pending")
            if reservation:
                payload = key.ACCESS_BATCH_DATA_KEY.get_key(strategy_group_key=group, sub_task_id=retire_task)
                if isinstance(reservation, bytes):
                    reservation = reservation.decode()
                payload.strategy_id = int(reservation.split(":")[1])
                key.ACCESS_BATCH_DATA_KEY.client.delete(payload)
            return
        if not client.eval(DRAIN, 1, name, "confirm"):
            raise ValueError("Source group still has pending access producers")

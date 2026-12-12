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

from alarm_backends.core.cache import key
from alarm_backends.core.lock.service_lock import renewing_redis_lock, service_lock
from alarm_backends.service.detect.timestamp_batch import GROUP_PREFIX, _routed_client, require_access_lock

LEASE_SECONDS = 180

REGISTER = """
if redis.call('EXISTS', KEYS[1]) == 0 then
    redis.call('SADD', KEYS[1], 'unverified')
end
return redis.call('SADD', KEYS[1], ARGV[1])
"""

# Only deliveries waiting in the broker have queued markers. A started attempt
# owns a renewable lease, including during the query and before the first split.
START = """
if redis.call('EXISTS', KEYS[2]) == 0 then return -1 end
if redis.call('EXISTS', KEYS[1]) == 0 then
    redis.call('SADD', KEYS[1], 'unverified')
end
if ARGV[1] ~= '' and redis.call('SREM', KEYS[1], ARGV[1]) == 0
    and redis.call('SISMEMBER', KEYS[1], 'unverified') == 0
    and redis.call('SISMEMBER', KEYS[1], 'tracked') == 1
    and redis.call('SISMEMBER', KEYS[1], ARGV[2]) == 0 then
    return 0
end
redis.call('SADD', KEYS[1], 'tracked', ARGV[2])
return 1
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
    client, name = _index(group)
    if client.exists(name):
        return True
    from alarm_backends.core.cache.strategy import StrategyCacheManager

    ids = set(StrategyCacheManager.get_strategy_group_detail(group))
    return bool(ids & {str(sid) for sid in settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS})


@contextmanager
def track_producer(group, task_id=None):
    """Yield a lease check, or None for a previously claimed child delivery."""
    client, name = _index(group)
    member = f"running:v2:{uuid4().hex}"
    lock = client.lock(f"{name}:{member}", timeout=LEASE_SECONDS, thread_local=False)
    with renewing_redis_lock(lock, LEASE_SECONDS) as check:
        if check is None:
            raise RuntimeError("Cannot acquire legacy access attempt lease")
        queued = f"queued:{task_id}" if task_id is not None else ""
        started = client.eval(START, 2, name, lock.name, queued, member)
        if started < 0:
            raise RuntimeError("Legacy access attempt lease expired before registration")
        if not started:
            yield None
            return

        def verify():
            check()
            if not lock.owned():
                raise RuntimeError("Lost legacy access attempt lease")

        try:
            yield verify
        finally:
            # The original tasks do not retry terminal errors. An unsuccessful
            # attempt is still finished and cannot publish additional points.
            client.srem(name, member)


def register(group, task_id):
    client, name = _index(group)
    client.eval(REGISTER, 1, name, f"queued:{task_id}")


def require_drained(group):
    client, name = _index(group)
    if not client.eval(DRAIN, 1, name, "check"):
        raise ValueError("Legacy access batches are pending or their initial drain is unverified; defer isolation")


def confirm_drained(group):
    """Caller has separately verified pre-upgrade broker deliveries and stopped scheduling."""
    from alarm_backends.core.cache.strategy import StrategyCacheManager

    with service_lock(key.SERVICE_LOCK_ACCESS, strategy_group_key=group) as lock:
        members = StrategyCacheManager.get_strategy_group_detail(group)
        if group.startswith(GROUP_PREFIX) or not any(str(sid).isdigit() for sid in members):
            raise ValueError("Expected an existing legacy source group")
        client, name = _index(group)
        require_access_lock(lock)
        if not client.eval(DRAIN, 1, name, "confirm"):
            raise ValueError("Source group still has pending access producers")

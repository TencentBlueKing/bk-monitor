"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

"""Track legacy fan-out until every queued delivery and active producer has finished.

The index deliberately has no TTL: expiry/crash is not proof of a drained producer.
An existing group's absent index is unknown. Operators must quiesce old producers,
drain broker deliveries and data, then initialize it to TRACKED before enabling a
format handoff. Runtime registration never grants that initial drain proof.
"""

from contextlib import contextmanager
from uuid import uuid4

from django.conf import settings

from alarm_backends.core.cache import key
from alarm_backends.service.detect.timestamp_batch import GROUP_PREFIX, _routed_client

TRACKED = "tracked"
UNVERIFIED = "unverified"

REGISTER = """
if redis.call('EXISTS', KEYS[1]) == 0 then
    redis.call('SADD', KEYS[1], 'unverified')
end
redis.call('SADD', KEYS[1], 'tracked', ARGV[1])
return 1
"""

CLAIM = """
if redis.call('SISMEMBER', KEYS[1], ARGV[1]) == 0 then
    if redis.call('SISMEMBER', KEYS[1], 'tracked') == 1
       and redis.call('SISMEMBER', KEYS[1], 'unverified') == 0 then
        return 0
    end
    redis.call('SADD', KEYS[1], 'tracked', 'unverified', ARGV[1])
end
redis.call('SADD', KEYS[1], ARGV[2])
return 1
"""

FINISH = """
redis.call('SREM', KEYS[1], ARGV[2])
if ARGV[3] == '1' then redis.call('SREM', KEYS[1], ARGV[1]) end
return 1
"""


def _index(group):
    # Lifecycle state uses the same fixed route as the group's access lock/checkpoint.
    return _routed_client(key.ACCESS_BATCH_PENDING_KEY.client, 0), key.ACCESS_BATCH_PENDING_KEY.get_key(
        strategy_group_key=group
    )


def tracking_required(group, items=None):
    if not settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS or group.startswith(GROUP_PREFIX):
        return False
    client, name = _index(group)
    if client.exists(name):
        return True
    if items is not None:
        ids = {str(item.strategy.id) for item in items}
    else:
        from alarm_backends.core.cache.strategy import StrategyCacheManager

        ids = set(StrategyCacheManager.get_strategy_group_detail(group))
    return bool(ids & {str(sid) for sid in settings.DETECT_SINGLE_TIMESTAMP_STRATEGY_IDS})


def register(group, task_id):
    client, name = _index(group)
    client.eval(REGISTER, 1, name, f"queued:{task_id}")


def claim(group, task_id):
    client, name = _index(group)
    token = f"running:{task_id}:{uuid4().hex}"
    return token if client.eval(CLAIM, 1, name, f"queued:{task_id}", token) else None


def finish(group, task_id, token, success):
    client, name = _index(group)
    client.eval(FINISH, 1, name, f"queued:{task_id}", token, int(success))


@contextmanager
def track_producer(group):
    outcome = {"success": False}
    if not tracking_required(group):
        yield outcome
        return
    task_id = f"access:{uuid4().hex}"
    register(group, task_id)
    token = claim(group, task_id)
    try:
        yield outcome
    finally:
        finish(group, task_id, token, outcome["success"])


def require_drained(group):
    client, name = _index(group)
    members = {m.decode() if isinstance(m, bytes) else m for m in client.smembers(name)}
    if members != {TRACKED}:
        raise ValueError("Legacy access batches are pending or their initial drain is unverified; defer isolation")

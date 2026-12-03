"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

"""Redis outbox for opt-in ACD windows. Pending work never expires automatically."""

import json
import uuid

from alarm_backends.core.cache import key
from alarm_backends.core.storage.redis_cluster import get_node_by_strategy_id
from alarm_backends.service.detect.group_batch import (
    DONE_TTL,
    LEASE_SECONDS,
    MAX_PENDING_WINDOWS,
    GroupBatchError,
    dumps,
    request_key,
)


def text(value):
    return value.decode() if isinstance(value, bytes) else value


ENQUEUE = """
local previous = redis.call('HGET', KEYS[2], 'fingerprint')
if previous then
    if previous ~= ARGV[2] then return -2 end
    return 0
end
if tonumber(ARGV[1]) <= tonumber(redis.call('GET', KEYS[3]) or '0') then return -3 end
local head = redis.call('ZRANGE', KEYS[1], 0, 0)
if #head > 0 and tonumber(ARGV[1]) < tonumber(head[1]) then return -3 end
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[4]) then return -1 end
redis.call('HSET', KEYS[2], 'fingerprint', ARGV[2], 'payload', ARGV[3], 'state', 'pending', 'count', ARGV[5])
redis.call('HSET', KEYS[2], 'records', ARGV[6])
for i=7,#ARGV do redis.call('HSET', KEYS[2], 'chunk:' .. (i-7), ARGV[i]) end
redis.call('ZADD', KEYS[1], ARGV[1], ARGV[1])
return 1
"""

CLAIM = """
if redis.call('HGET', KEYS[1], 'state') ~= 'pending' then return 0 end
if redis.call('HEXISTS', KEYS[1], 'done:' .. ARGV[1]) == 1 then return 0 end
local now = tonumber(redis.call('TIME')[1])
local deadline = tonumber(redis.call('HGET', KEYS[1], 'until:' .. ARGV[1]) or '0')
if deadline > now then return 0 end
if ARGV[1] ~= 'final' then
    local active = 0
    for i=0,tonumber(redis.call('HGET', KEYS[1], 'count'))-1 do
        if redis.call('HEXISTS', KEYS[1], 'done:' .. i) == 0
           and tonumber(redis.call('HGET', KEYS[1], 'until:' .. i) or '0') > now then active = active + 1 end
    end
    if active >= tonumber(ARGV[4]) then return 0 end
end
redis.call('HSET', KEYS[1], 'owner:' .. ARGV[1], ARGV[2], 'until:' .. ARGV[1], now + tonumber(ARGV[3]))
return 1
"""

WRITE_OWNED = """
local now = tonumber(redis.call('TIME')[1])
if redis.call('HGET', KEYS[1], 'owner:' .. ARGV[1]) ~= ARGV[2]
   or tonumber(redis.call('HGET', KEYS[1], 'until:' .. ARGV[1]) or '0') <= now then return 0 end
redis.call('HSET', KEYS[1], ARGV[3], ARGV[4])
return 1
"""

ACTIVATE = """
local now = tonumber(redis.call('TIME')[1])
if redis.call('HGET', KEYS[1], 'owner:' .. ARGV[1]) ~= ARGV[2]
   or tonumber(redis.call('HGET', KEYS[1], 'until:' .. ARGV[1]) or '0') <= now
   or redis.call('HGET', KEYS[1], 'started:' .. ARGV[1]) == ARGV[2] then return 0 end
redis.call('HSET', KEYS[1], 'started:' .. ARGV[1], ARGV[2], 'until:' .. ARGV[1], now + tonumber(ARGV[3]))
return 1
"""

EMIT = """
if redis.call('HGET', KEYS[1], 'state') == 'emitted' then return 0 end
local now = tonumber(redis.call('TIME')[1])
if redis.call('HGET', KEYS[1], 'owner:final') ~= ARGV[1]
   or tonumber(redis.call('HGET', KEYS[1], 'until:final') or '0') <= now then return -1 end
for i=2,#ARGV do redis.call('LPUSH', KEYS[2], ARGV[i]) end
-- Unpublished anomalies must outlive a signal-backend outage.
if #ARGV >= 2 then redis.call('PERSIST', KEYS[2]) end
redis.call('HSET', KEYS[1], 'state', 'emitted')
return 1
"""

FINISH = """
if redis.call('HGET', KEYS[2], 'state') ~= 'emitted' then return 0 end
redis.call('ZREM', KEYS[1], ARGV[1])
local fingerprint = redis.call('HGET', KEYS[2], 'fingerprint')
redis.call('DEL', KEYS[2])
redis.call('HSET', KEYS[2], 'state', 'done', 'fingerprint', fingerprint)
redis.call('EXPIRE', KEYS[2], ARGV[2])
redis.call('SET', KEYS[3], ARGV[1])
redis.call('EXPIRE', KEYS[4], ARGV[3])
return 1
"""


class WindowStore:
    def __init__(self, strategy_id, item_id, client=None):
        self.strategy_id = int(strategy_id)
        self.item_id = int(item_id)
        self.prefix = str(key.DATA_LIST_KEY.get_key(strategy_id=strategy_id, item_id=item_id)) + ".acd-v1"
        self.pending_key = self.prefix + ".pending"
        # EVAL must be routed explicitly: RedisProxy normally routes by its first
        # argument, which for EVAL is a script, not a strategy-tagged Redis key.
        self.client = (
            client
            if client is not None
            else key.DATA_LIST_KEY.client.get_client(get_node_by_strategy_id(self.strategy_id))
        )

    def window_key(self, timestamp):
        return f"{self.prefix}.{int(timestamp)}"

    def enqueue(self, window):
        metadata = {k: v for k, v in window.items() if k not in {"records", "chunks"}}
        metadata["group_counts"] = [len(chunk) for chunk in window["chunks"]]
        metadata["point_count"] = len(window["records"])
        result = self.client.eval(
            ENQUEUE,
            3,
            self.pending_key,
            self.window_key(window["timestamp"]),
            self.prefix + ".last-finalized",
            window["timestamp"],
            window["fingerprint"],
            dumps(metadata),
            MAX_PENDING_WINDOWS,
            len(window["chunks"]),
            dumps(window["records"]),
            *[dumps(chunk) for chunk in window["chunks"]],
        )
        if result == -1:
            raise GroupBatchError("ACD pending window limit reached; access checkpoint must not advance")
        if result == -2:
            raise GroupBatchError("Conflicting replay of an immutable ACD window; retain work for inspection")
        if result == -3:
            raise GroupBatchError("ACD timestamp precedes the committed watermark; refusing checkpoint regression")
        return result == 1

    def head(self):
        pending = self.client.zrange(self.pending_key, 0, 0)
        return int(pending[0]) if pending else None

    def metadata(self, timestamp):
        payload = self.client.hget(self.window_key(timestamp), "payload")
        return json.loads(payload) if payload else None

    def load(self, timestamp):
        window = self.metadata(timestamp)
        if window:
            count = len(window.pop("group_counts"))
            window.pop("point_count")
            window["records"] = self.read(timestamp, "records", [])
            window["chunks"] = [self.read(timestamp, f"chunk:{i}") for i in range(count)]
        return window

    def state(self, timestamp):
        return text(self.client.hget(self.window_key(timestamp), "state"))

    def claim(self, timestamp, chunk):
        token = uuid.uuid4().hex
        from alarm_backends.service.detect.group_batch import MAX_INFLIGHT

        claimed = self.client.eval(CLAIM, 1, self.window_key(timestamp), chunk, token, LEASE_SECONDS, MAX_INFLIGHT)
        return token if claimed else None

    def owned(self, timestamp, chunk, token):
        owner, deadline = self.client.hmget(self.window_key(timestamp), [f"owner:{chunk}", f"until:{chunk}"])
        return text(owner) == token and int(deadline or 0) > int(self.client.time()[0])

    def activate(self, timestamp, chunk, token):
        # Reserve-to-start wait must not consume the running task's lease. Only
        # one delivery of a token may start; broker redelivery cannot run twins.
        return bool(self.client.eval(ACTIVATE, 1, self.window_key(timestamp), chunk, token, LEASE_SECONDS))

    def write(self, timestamp, chunk, token, field, value):
        if not self.client.eval(WRITE_OWNED, 1, self.window_key(timestamp), chunk, token, field, dumps(value)):
            raise GroupBatchError("ACD task lost its lease; refusing to commit")

    def read(self, timestamp, field, default=None):
        value = self.client.hget(self.window_key(timestamp), field)
        return json.loads(value) if value is not None else default

    def results(self, timestamp, requests):
        indexes = [request_key(request) for request in requests]
        values = self.client.hmget(self.window_key(timestamp), [f"result:{index}" for index in indexes])
        return {index: json.loads(value) for index, value in zip(indexes, values) if value is not None}

    def progress(self, timestamp, count):
        fields = [f"done:{i}" for i in range(count)] + [f"until:{i}" for i in range(count)]
        values = self.client.hmget(self.window_key(timestamp), fields)
        now = int(self.client.time()[0])
        done = {i for i, v in enumerate(values[:count]) if v is not None}
        active = {i for i, v in enumerate(values[count:]) if i not in done and int(v or 0) > now}
        return done, active

    def emit(self, timestamp, token, outputs):
        target = key.ANOMALY_LIST_KEY.get_key(strategy_id=self.strategy_id, item_id=self.item_id)
        result = self.client.eval(EMIT, 2, self.window_key(timestamp), target, token, *[dumps(x) for x in outputs])
        if result < 0:
            raise GroupBatchError("ACD finalizer lost its lease")

    def finish(self, timestamp):
        self.client.eval(
            FINISH,
            4,
            self.pending_key,
            self.window_key(timestamp),
            self.prefix + ".last-finalized",
            key.ANOMALY_LIST_KEY.get_key(strategy_id=self.strategy_id, item_id=self.item_id),
            timestamp,
            DONE_TTL,
            key.ANOMALY_LIST_KEY.ttl,
        )

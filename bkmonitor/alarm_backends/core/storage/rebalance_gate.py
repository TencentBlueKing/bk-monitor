"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

Opt-in, strategy-scoped writer admission on the cluster's default service database.

Only enroll a strategy after creating its owner record. All producer/consumer
processes must be enrolled before pre-copy. Never age out an in-flight operation:
a suspended writer can resume after any timeout.
"""

import json
import os
import time
import uuid
from contextlib import contextmanager
from functools import lru_cache
from itertools import islice

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

ENROLLED = frozenset(
    int(value) for value in os.getenv("BK_ALARM_REBALANCE_IDS", "").split(",") if value.strip() and int(value) > 0
)


def require(condition, message):
    if not condition:
        raise RedisError(message)


# Keep admission and the authoritative owner in one non-expiring hash. An
# unavailable/missing owner must never implicitly fall back to a stale route.
_ENTER = """
local owner=redis.call('HGET',KEYS[1],'owner')
if not tonumber(owner) or tonumber(owner)<=0 then return redis.error_reply('missing rebalance owner') end
local phase=redis.call('HGET',KEYS[1],'phase')
if phase=='frozen' then return 0 end
if phase~='idle' and phase~='copy' then return redis.error_reply('invalid phase') end
redis.call('HSET',KEYS[1],ARGV[1],1)
return tonumber(owner)
"""
_FINISH = """
if redis.call('HEXISTS',KEYS[1],ARGV[1])==0 then return redis.error_reply('lost admission') end
if redis.call('HGET',KEYS[1],'phase')~='idle' then
 if #ARGV>2 then redis.call('SADD',KEYS[2],unpack(ARGV,3)) end
end
if ARGV[2]=='done' then return redis.call('HDEL',KEYS[1],ARGV[1]) end
return 1
"""
_START = """
if redis.call('HGET',KEYS[1],'owner')~=ARGV[1] or redis.call('HGET',KEYS[1],'phase')~='idle'
then return 0 end
redis.call('HSET',KEYS[1],'phase','copy','token',ARGV[2],'target',ARGV[3])
return 1
"""
_TRANSITION = """
if redis.call('HGET',KEYS[1],'token')~=ARGV[1] or redis.call('HGET',KEYS[1],'phase')~=ARGV[2] then return 0 end
if ARGV[3]=='idle' then
 local owner=redis.call('HGET',KEYS[1],'owner')
 if ARGV[4]~=owner then
  if ARGV[2]~='frozen' or redis.call('HGET',KEYS[1],'target')~=ARGV[4] or
     redis.call('HLEN',KEYS[1])~=6 or redis.call('SCARD',KEYS[2])~=0 then return 0 end
  redis.call('HSET',KEYS[1],'previous',owner,'owner',ARGV[4],'staged',0)
 end
 redis.call('HDEL',KEYS[1],'token','target')
 redis.call('UNLINK',KEYS[2])
end
redis.call('HSET',KEYS[1],'phase',ARGV[3])
return 1
"""


class Gate:
    def __init__(self, control, prefix, sid):
        self.control = control
        self.sid = sid
        self.key = f"{prefix}.redis.rebalance.{sid}"
        self.dirty = self.key + ".dirty"

    def initialize(self, owner):
        require(
            self.control.eval(
                """
        if redis.call('EXISTS',KEYS[1])==1 then return 0 end
        redis.call('HSET',KEYS[1],'owner',ARGV[1],'phase','idle','previous',0,'staged',0)
        return 1
        """,
                1,
                self.key,
                owner,
            ),
            "already initialized",
        )

    def state(self):
        return self.control.hmget(self.key, ["owner", "phase", "previous", "target", "token"])

    @contextmanager
    def admit(self, backend, keys):
        ticket = uuid.uuid4().hex
        until = time.monotonic() + 15
        while not (owner := self.control.eval(_ENTER, 1, self.key, ticket)):
            require(time.monotonic() < until, "rebalance freeze timeout")
            time.sleep(0.025)
        try:
            yield owner
        except (RedisConnectionError, RedisTimeoutError, OSError):
            # A server may still execute a command after the client times out.
            # Retain its ticket and block promotion until independently reconciled.
            raise
        except BaseException:
            self.finish(ticket, backend, keys)
            raise
        else:
            self.finish(ticket, backend, keys)

    def finish(self, ticket, backend, keys):
        # Journal on completion, including partial pipelines. A concurrent
        # sync may have copied an earlier value while the request was running.
        entries = (json.dumps([backend, str(key), field]) for key, field in keys)
        while True:
            batch = list(islice(entries, 256))
            final = len(batch) < 256
            self.control.eval(_FINISH, 2, self.key, self.dirty, ticket, "done" if final else "more", *batch)
            if final:
                break

    def start(self, owner, target, token):
        require(self.control.eval(_START, 1, self.key, owner, token, target), "busy or stale owner")

    def mark_staged(self, token):
        require(
            self.control.eval(
                """
        if redis.call('HGET',KEYS[1],'token')~=ARGV[1] or redis.call('HGET',KEYS[1],'phase')~='copy' then return 0 end
        redis.call('HSET',KEYS[1],'staged',redis.call('HGET',KEYS[1],'target'))
        return 1
        """,
                1,
                self.key,
                token,
            ),
            "staging fence changed",
        )

    def transition(self, token, old, new, owner):
        require(self.control.eval(_TRANSITION, 2, self.key, self.dirty, token, old, new, owner), "fence changed")

    def drained(self):
        # owner, phase, previous, staged, target, token. Each active writer adds one field.
        return self.control.hlen(self.key) == 6


@lru_cache(maxsize=128)
def gate(sid):
    from alarm_backends.core.cache.key import KEY_PREFIX, CHECK_RESULT_CACHE_KEY
    from bkmonitor.models import CacheNode
    from alarm_backends.core.cluster import get_cluster

    default = CacheNode.objects.get(cluster_name=get_cluster().name, is_default=True, is_enable=True)
    client = CHECK_RESULT_CACHE_KEY.client.get_client(default)
    return Gate(client._instance, KEY_PREFIX, sid)


@lru_cache(maxsize=128)
def load_node(node_id):
    from alarm_backends.core.cluster import get_cluster
    from bkmonitor.models import CacheNode

    return CacheNode.objects.get(cluster_name=get_cluster().name, pk=node_id, is_enable=True)


class TrackedClient:
    """Track extra keys used by native transactions (e.g. NewSeries WATCH/MULTI)."""

    def __init__(self, client, keys):
        self.client = client
        self.keys = keys

    def __enter__(self):
        self.client.__enter__()
        return self

    def __exit__(self, *args):
        return self.client.__exit__(*args)

    def __getattr__(self, name):
        attr = getattr(self.client, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            if name == "pipeline":
                return TrackedClient(attr(*args, **kwargs), self.keys)
            key = args[0] if args else kwargs.get("name")
            if name in ("eval", "evalsha"):
                self.keys.update((k, None) for k in args[2 : 2 + int(args[1])])
            elif name in ("delete", "unlink", "watch"):
                self.keys.update((k, None) for k in args)
            elif name in ("hset", "hmset", "hdel"):
                # Journal individual hash fields so a hot checkpoint never needs
                # a second, million-field copy during the final pause.
                if name == "hdel":
                    fields = args[1:]
                elif name == "hmset":
                    fields = args[1] if len(args) > 1 else kwargs.get("mapping", {})
                else:
                    fields = list(kwargs.get("mapping") or (args[3] if len(args) > 3 else {}) or {})
                    field = args[1] if len(args) > 1 else kwargs.get("key")
                    if field is not None:
                        fields.append(field)
                if fields and all(isinstance(f, int | str) for f in fields) and not kwargs.get("items"):
                    self.keys.update((key, str(f)) for f in fields)
                else:
                    self.keys.add((key, None))
            elif name in ("expire", "pexpire", "expireat", "pexpireat", "persist"):
                self.keys.add((key, False))
            elif name not in {
                "get",
                "hget",
                "hmget",
                "hgetall",
                "exists",
                "ttl",
                "pttl",
                "zrange",
                "zrangebyscore",
                "zcard",
                "llen",
                "lrange",
                "smembers",
                "scard",
                "multi",
                "execute",
                "reset",
                "unwatch",
            }:
                self.keys.add((key, None))
            result = attr(*args, **kwargs)
            return self if result is self.client else result

        return call

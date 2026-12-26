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
import re
import time
import uuid
from collections import defaultdict
from contextlib import nullcontext
from string import Formatter

from alarm_backends.core.storage.rebalance_gate import require

PAGE = 64


def key_patterns(sid):
    """Only match strategy-scoped keys on shared sharded backends."""
    from alarm_backends.core.cache import key
    from alarm_backends.core.storage.redis_cluster import RedisProxy

    require(sid > 0, "invalid strategy")
    patterns = defaultdict(set)
    for spec in vars(key).values():
        if not isinstance(spec, key.RedisDataKey) or "{strategy_id}" not in spec.key_tpl:
            continue
        if not isinstance(spec.client, RedisProxy):
            continue
        prefix = key.PUBLIC_KEY_PREFIX if spec.is_global else key.KEY_PREFIX
        tpl = spec.key_tpl if spec.key_tpl.startswith(prefix) else prefix + "." + spec.key_tpl
        expr = ""
        for literal, field, _, _ in Formatter().parse(tpl):
            expr += re.escape(literal)
            if field:
                expr += str(sid) if field == "strategy_id" else ("[^.]+" if field == "service_type" else ".+")
        patterns[spec.client.backend].add(expr)
    return {b: re.compile("|".join(sorted(parts))) for b, parts in patterns.items()}


# Read payload and expiration together. Use portable Redis values instead of
# RESTORE: rollback may cross RDB format versions. Large hashes are streamed.
_READ = """
local t=redis.call('TYPE',KEYS[1]).ok
if t=='none' then return {'none',-2,{}} end
local ttl=redis.call('PTTL',KEYS[1])
if ttl>=0 then
 local now=redis.call('TIME')
 ttl=ttl+now[1]*1000+math.floor(now[2]/1000)
end
if t=='hash' then return {t,ttl,redis.call('HLEN',KEYS[1])} end
if redis.call('MEMORY','USAGE',KEYS[1])>1048576 then return redis.error_reply('oversize value') end
if t=='string' then return {t,ttl,redis.call('GET',KEYS[1])} end
if t=='zset' then return {t,ttl,redis.call('ZRANGE',KEYS[1],0,-1,'WITHSCORES')} end
if t=='list' then return {t,ttl,redis.call('LRANGE',KEYS[1],0,-1)} end
if t=='set' then return {t,ttl,redis.call('SMEMBERS',KEYS[1])} end
return redis.error_reply('unsupported value type')
"""


def read(client, keys):
    with client.pipeline(transaction=False) as p:
        for k in keys:
            p.eval(_READ, 1, k)
        return p.execute()


def compatible(before, after):
    kind, expires, value = before
    other, deadline, payload = after
    if other == b"none" and 0 <= expires <= time.time() * 1000:
        return True
    if kind != other or abs(expires - deadline) > 2:
        return False
    return set(value) == set(payload) if kind == b"set" else value == payload


def replace(pipe, k, record):
    kind, expires, value = record
    pipe.unlink(k)
    if kind == b"none":
        return
    if kind == b"string":
        pipe.set(k, value)
    elif kind == b"zset":
        pipe.zadd(k, dict(zip(value[::2], value[1::2])))
    elif kind == b"list":
        pipe.rpush(k, *value)
    elif kind == b"set":
        pipe.sadd(k, *value)
    else:
        raise ValueError("unsupported value type")
    if expires >= 0:
        pipe.pexpireat(k, expires)


class Transfer:
    """One inactive destination per strategy. Never delete active-source data."""

    def __init__(self, gate, patterns, pairs, source, target):
        self.gate = gate
        self.source_strategy = gate.sid
        self.patterns = patterns
        self.pairs = pairs
        self.source = source
        self.target = target
        self.token = uuid.uuid4().hex
        self.deadline = None
        self.hashes = set()
        self.health = {}
        self.last_check = 0
        self.rollback = False

    def check(self, force=False):
        now = time.monotonic()
        require(not self.deadline or now < self.deadline, "pause budget exceeded")
        if not force and now - self.last_check < 1:
            return
        self.last_check = now
        require(self.gate.state()[4] == self.token, "controller lost ownership")
        source, target = next(iter(self.pairs.values()))
        for client in (self.gate.control, source, target):
            info = client.info()
            require(info["role"] == "master" and not info["cluster_enabled"], "unsupported topology")
            require(
                info["maxmemory_policy"]
                in ("noeviction", "volatile-lru", "volatile-lfu", "volatile-random", "volatile-ttl"),
                "unsafe eviction policy",
            )
            stamp = (info["run_id"], info["evicted_keys"])
            require(self.health.setdefault(client, stamp) == stamp, "restart or eviction during copy")
            if client is not source and info["maxmemory"]:
                limit = 0.98 if self.rollback and client is target else 0.85
                require(info["used_memory"] < info["maxmemory"] * limit, "insufficient headroom")
            sec, usec = client.time()
            require(abs(time.time() - sec - usec / 1e6) < 0.05, "clock skew")
        require(not self.deadline or time.monotonic() < self.deadline, "pause budget exceeded")
        require(len({s[0] for s in self.health.values()}) == 3, "control and data nodes must be distinct")

    def pages(self, backend, client):
        cursor = 0
        while True:
            self.check()
            cursor, keys = client.scan(cursor, match=f"*.{self.source_strategy}*", count=1024)
            hits = [k.decode() for k in keys if self.patterns[backend].fullmatch(k.decode(errors="replace"))]
            for i in range(0, len(hits), PAGE):
                yield hits[i : i + PAGE]
            if not cursor:
                break
            time.sleep(0.001)

    def sync_hash(self, b, k, fields, expires):
        src, dst = self.pairs[b]
        self.hashes.add((b, k))
        if fields is None:
            dst.unlink(k)
            cursor = 0
            while True:
                self.check()
                cursor, data = src.hscan(k, cursor, count=512)
                if data:
                    dst.hset(k, mapping=data)
                    require(dst.hmget(k, list(data)) == list(data.values()), "hash copy mismatch")
                if not cursor:
                    break
        elif fields:
            data = dict(zip(fields, src.hmget(k, fields)))
            present = {f: v for f, v in data.items() if v is not None}
            if present:
                dst.hset(k, mapping=present)
            missing = set(fields) - present.keys()
            if missing:
                dst.hdel(k, *missing)
            require(dst.hmget(k, fields) == list(data.values()), "hash delta mismatch")
        if expires >= 0:
            dst.pexpireat(k, expires)
        else:
            dst.persist(k)

    def sync(self, b, changes):
        self.check()
        src, dst = self.pairs[b]
        keys = list(changes)
        records = read(src, keys)
        with dst.pipeline(transaction=False) as pipe:
            for k, record in zip(keys, records):
                if record[0] == b"hash":
                    self.sync_hash(b, k, changes[k], record[1])
                else:
                    replace(pipe, k, record)
            pipe.execute()
        for before, after in zip(records, read(dst, keys)):
            if before[0] != b"hash":
                require(compatible(before, after), "destination differs from sampled value")

    def catch_up(self, rounds):
        for _ in range(rounds):
            self.check()
            changes = defaultdict(dict)
            entries = self.gate.control.spop(self.gate.dirty, PAGE)
            if not entries:
                return
            for entry in entries:
                b, k, field = json.loads(entry)
                require(b in self.patterns and self.patterns[b].fullmatch(k), "unknown dirty key")
                group = changes[b]
                if field is None:
                    group[k] = None
                elif group.setdefault(k, set()) is not None and field is not False:
                    group[k].add(field)
            for b, group in changes.items():
                self.sync(b, group)

    def run(self, commit, read_owner, *, rollback=False, prepare=nullcontext):
        owner, phase, previous, _, _ = self.gate.state()
        require(self.source != self.target and phase == "idle" and int(owner) == self.source, "stale route")
        require(rollback == (int(previous) == self.target), "wrong rollback destination or mode")
        self.rollback = rollback
        self.gate.start(self.source, self.target, self.token)
        frozen = False
        attempted = False
        try:
            self.check(True)
            staged = int(self.gate.control.hget(self.gate.key, "staged"))
            require(staged in (0, self.target), "previous staging on another shard")
            for b, (_, dst) in self.pairs.items():
                for page in self.pages(b, dst):
                    require(rollback or staged == self.target, "destination contains existing strategy keys")
                    # Remove stale rollback keys by reconciling from current owner.
                    self.sync(b, dict.fromkeys(page))
            self.gate.mark_staged(self.token)
            for b, (src, _) in self.pairs.items():
                for page in self.pages(b, src):
                    self.sync(b, dict.fromkeys(page))
            self.catch_up(10000)
            require(self.gate.control.scard(self.gate.dirty) <= PAGE, "cannot keep up with writers")
            # Validate both full SQL impact sets while clients can still write.
            # The new route stays uncommitted until final replay and verification.
            with prepare():
                self.catch_up(128)
                require(self.gate.control.scard(self.gate.dirty) <= PAGE, "excessive SQL-window backlog")
                self.gate.transition(self.token, "copy", "frozen", self.source)
                frozen = True
                self.deadline = time.monotonic() + 5
                while not self.gate.drained():
                    self.check()
                    time.sleep(0.01)
                self.catch_up(128)
                require(not self.gate.control.scard(self.gate.dirty), "unreconciled writes")
                for b, k in self.hashes:
                    self.check()
                    src, dst = self.pairs[b]
                    require(compatible(read(src, [k])[0], read(dst, [k])[0]), "hash size or expiry mismatch")
                self.check(True)
                attempted = True
                commit()
        finally:
            # A lost SQL reply is not proof of rollback. Keep admission closed
            # if the primary cannot establish the committed owner.
            actual = read_owner() if attempted else self.source
            require(actual in (self.source, self.target), "unknown committed owner")
            self.gate.transition(self.token, "frozen" if frozen else "copy", "idle", actual)
        require(actual == self.target, "route not committed")

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import shutil
import subprocess
import time
from contextlib import ExitStack, contextmanager
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest
from redis.client import Redis
from redis.exceptions import ConnectionError, RedisError

from alarm_backends.core.cache import key
from alarm_backends.core.storage import rebalance_gate as fence, redis_cluster
from alarm_backends.core.storage.rebalance import Transfer, key_patterns
from alarm_backends.management.commands import rebalance_alarm_redis as cli


@pytest.fixture(scope="module")
def shards():
    if not shutil.which("redis-server"):
        pytest.skip("redis-server not installed")
    with ExitStack() as stack:
        folder = stack.enter_context(TemporaryDirectory(dir="/tmp"))
        clients = []
        for i in range(3):
            path = f"{folder}/{i}.sock"
            proc = stack.enter_context(
                subprocess.Popen(
                    [
                        "redis-server",
                        "--port",
                        "0",
                        "--save",
                        "",
                        "--dir",
                        folder,
                        "--appendonly",
                        "no",
                        "--unixsocket",
                        path,
                    ],
                    stdout=subprocess.DEVNULL,
                )
            )
            stack.callback(proc.terminate)
            client = Redis(unix_socket_path=path, decode_responses=i == 0)
            stack.callback(client.close)
            clients.append(client)
            for _ in range(200):
                try:
                    if client.ping():
                        break
                except ConnectionError:
                    time.sleep(0.01)
            else:
                pytest.fail("local redis unavailable")
        yield clients


@pytest.fixture
def move(shards):
    control, src, dst = shards
    for client in shards:
        client.flushdb()
    gate = fence.Gate(control, "synthetic", 7)
    gate.initialize(1)
    return Transfer(gate, key_patterns(7), {"service": (src, dst)}, 1, 2)


def result(sid=7):
    return key.CHECK_RESULT_CACHE_KEY.get_key(strategy_id=sid, item_id=3, dimensions_md5="example", level=1)


def test_exact_boundaries():
    patterns = key_patterns(7)
    assert patterns["service"].fullmatch(result())
    assert not patterns["service"].fullmatch(result(70))
    assert not patterns["service"].fullmatch(result(17))
    assert not patterns["service"].fullmatch("unknown.7")
    assert patterns["queue"].fullmatch(key.ANOMALY_LIST_KEY.get_key(strategy_id=7, item_id=3))


def test_plan_only_moves_one_strategy(monkeypatch):
    def api(req):
        if req["operation"] == "snapshot":
            return {
                "cluster_name": "test",
                "max_strategy_id": 20,
                "topology_validation": {"valid": True},
                "snapshot_id": "s",
                "nodes": [{"id": i, "is_default": False, "is_enable": True} for i in (1, 2)],
                "raw_routes": [{"strategy_score": i, "node_id": n} for i, n in ((0, 2), (7, 2), (22, 1))],
            }
        return {
            "expected_after_snapshot_id": "after",
            "after": {},
            "plan_id": "p",
            "impact_summary": {
                "apply_allowed": True,
                "affected_strategy_count": 1,
                "affected_enabled_strategy_count": 1,
            },
        }

    monkeypatch.setattr(cli, "list_cache_routing", api)
    monkeypatch.setattr(cli, "_load_cluster_strategy_rows", lambda **kwargs: [])
    monkeypatch.setattr(cli, "_build_plan", lambda *a, **kw: {"impact_summary": {"apply_allowed": True}})
    _, source, params = cli.preview(7, 2)
    assert source == 1
    routes = params["desired_routes"]
    for sid in range(1, 22):
        node = next(r["node_id"] for r in routes if r["strategy_score"] > sid)
        assert node == (2 if sid <= 7 else 1)


def test_copy_live_changes_and_reverse_sync(move, shards, monkeypatch):
    _, src, dst = shards
    history = result()
    cp = key.LAST_CHECKPOINTS_CACHE_KEY.get_key(strategy_id=7, item_id=3)
    dedup = key.KEY_PREFIX + ".alert.builder.7.sample.content"
    q = key.ANOMALY_LIST_KEY.get_key(strategy_id=7, item_id=3)
    move.pairs["queue"] = (src, dst)
    src.rpush(q, b"1", b"2", b"1")
    src.zadd(history, {"bad": 1, "good": 2})
    src.pexpire(history, 60000)
    src.hset(cp, mapping={str(i): i for i in range(1500)})
    src.set(dedup, b"\x00\xff")
    src.set(result(70), "other")
    original = move.catch_up

    def inject(n):
        if not move.deadline:
            keys = set()
            with move.gate.admit("service", keys) as owner:
                assert owner == 1
                client = fence.TrackedClient(src, keys)
                client.zadd(history, {"recovered": 3})
                client.hset(cp, "1", 100)
                client.hdel(cp, "1499")
        original(n)

    monkeypatch.setattr(move, "catch_up", inject)
    move.run(lambda: None, lambda: 2)
    assert dst.hgetall(cp) == src.hgetall(cp)
    assert dst.get(dedup) == b"\x00\xff"
    assert dst.lrange(q, 0, -1) == src.lrange(q, 0, -1)
    assert not dst.exists(result(70))
    assert dst.zrange(history, 0, -1, withscores=True) == src.zrange(history, 0, -1, withscores=True)
    assert 0 < dst.pttl(history) <= src.pttl(history) + 2
    dst.zadd(history, {"later": 4})
    dst.delete(dedup)
    dst.hdel(cp, "1")
    reverse = Transfer(move.gate, move.patterns, {"service": (dst, src), "queue": (dst, src)}, 2, 1)
    reverse.run(lambda: None, lambda: 1, rollback=True)
    assert src.hgetall(cp) == dst.hgetall(cp)
    assert not src.exists(dedup)
    assert src.zscore(history, "later") == 4
    assert move.gate.state()[:3] == ["1", "idle", "2"]


def test_busy_stale_or_inflight_writer_cannot_switch(move):
    gate = move.gate
    with gate.admit("service", {(result(), None)}):
        gate.start(1, 2, "first")
        with pytest.raises(RedisError):
            gate.start(1, 2, "second")
        with pytest.raises(RedisError):
            gate.transition("other", "copy", "idle", 1)
        gate.transition("first", "copy", "frozen", 1)
        assert not gate.drained()
        with pytest.raises(RedisError):
            gate.transition("first", "frozen", "idle", 2)
    assert gate.drained()
    with pytest.raises(RedisError):
        gate.transition("first", "frozen", "idle", 2)
    gate.transition("first", "frozen", "idle", 1)


@pytest.mark.parametrize("committed", [True, False])
def test_ambiguous_commit_uses_primary(move, committed):
    def fail():
        raise RuntimeError("lost reply")

    with pytest.raises(RuntimeError):
        move.run(fail, lambda: 2 if committed else 1)
    assert move.gate.state()[:2] == ["2" if committed else "1", "idle"]


def test_unknown_owner_stays_frozen(move):
    with pytest.raises(RedisError):
        move.run(lambda: None, lambda: None)
    assert move.gate.state()[1] == "frozen"


def test_no_overwrite_unowned_data(move, shards):
    dst = shards[2]
    dst.set(result(), "foreign")
    with pytest.raises(RedisError, match="existing"):
        move.run(lambda: pytest.fail("must not switch"), lambda: 1)
    assert dst.get(result()) == b"foreign"
    assert move.gate.state()[:2] == ["1", "idle"]


def test_partial_pipeline_and_new_key(move, shards, monkeypatch):
    _, src, dst = shards
    original = move.catch_up

    def inject(n):
        if not move.deadline:
            keys = set()
            with pytest.raises(ValueError), move.gate.admit("service", keys):
                client = fence.TrackedClient(src, keys)
                client.set(result(), "created")
                raise ValueError
        original(n)

    monkeypatch.setattr(move, "catch_up", inject)
    move.run(lambda: None, lambda: 2)
    assert dst.get(result()) == b"created"


def test_queued_before_move_executes_on_new_owner(move, shards, monkeypatch):
    _, src, dst = shards
    nodes = {i: SimpleNamespace(id=i) for i in (1, 2)}
    monkeypatch.setattr(fence, "ENROLLED", {7})
    monkeypatch.setattr(fence, "gate", lambda sid: move.gate)
    monkeypatch.setattr(fence, "load_node", nodes.get)
    monkeypatch.setattr(redis_cluster, "_refresh_strategy_router_cache", lambda: None)
    monkeypatch.setattr(redis_cluster, "_resolve_node", lambda *args: nodes[1])
    proxy = redis_cluster.RedisProxy("service")
    proxy._client_pool = {1: src, 2: dst}
    pipe = proxy.pipeline(transaction=False)
    pipe.set(result(70), "foreign")
    pipe.set(result(), "moved")
    pipe.get(result(70))
    pipe.get(result())
    move.run(lambda: None, lambda: 2)
    assert pipe.execute() == [True, True, b"foreign", b"moved"]
    assert not src.exists(result())
    assert proxy.get(result()) == b"moved"


def test_new_writes_during_sql_validation_and_freeze(move, shards):
    _, src, dst = shards
    waiting = Event()

    def waiting_client():
        waiting.set()
        with move.gate.admit("service", set()) as owner:
            return owner

    @contextmanager
    def prepare():
        assert move.gate.state()[1] == "copy"
        with move.gate.admit("service", {(result(), None)}):
            src.set(result(), "after-preview")
        yield
        assert move.gate.state()[1] == "frozen"

    futures = []

    def commit():
        futures.append(pool.submit(waiting_client))
        assert waiting.wait(timeout=1)
        assert not futures[0].done()

    with ThreadPoolExecutor() as pool:
        move.run(commit, lambda: 2, prepare=prepare)
        assert futures[0].result(timeout=2) == 2
    assert dst.get(result()) == b"after-preview"


def test_stale_plan_aborts_and_can_retry(move, shards):
    _, src, dst = shards
    src.set(result(), "before")

    @contextmanager
    def stale():
        raise RuntimeError("stale plan")
        yield

    with pytest.raises(RuntimeError, match="stale"):
        move.run(lambda: pytest.fail("unexpected commit"), lambda: 1, prepare=stale)
    assert move.gate.state()[:2] == ["1", "idle"]
    assert dst.get(result()) == b"before"
    src.delete(result())
    retry = Transfer(move.gate, move.patterns, move.pairs, 1, 2)
    retry.run(lambda: None, lambda: 2)
    assert not dst.exists(result())


def test_mismatch_blocks_switch(move, shards, monkeypatch):
    _, src, dst = shards
    src.set(result(), "source")
    from alarm_backends.core.storage import rebalance

    original = rebalance.read

    def corrupt(client, keys):
        if client is dst:
            dst.set(result(), "corrupt")
        return original(client, keys)

    monkeypatch.setattr(rebalance, "read", corrupt)
    with pytest.raises(RedisError, match="destination differs"):
        move.run(lambda: pytest.fail("unexpected commit"), lambda: 1)
    assert move.gate.state()[:2] == ["1", "idle"]
    assert src.get(result()) == b"source"


def test_unclassified_delta_aborts(move, shards, monkeypatch):
    first = move.catch_up

    def inject(n):
        with move.gate.admit("service", {("unrelated", None)}):
            pass
        first(n)

    monkeypatch.setattr(move, "catch_up", inject)
    with pytest.raises(RedisError, match="unknown dirty"):
        move.run(lambda: pytest.fail("unexpected commit"), lambda: 1)
    assert move.gate.state()[:2] == ["1", "idle"]


def test_field_batch_and_expiration(move, shards):
    _, src, dst = shards
    cp = key.LAST_CHECKPOINTS_CACHE_KEY.get_key(strategy_id=7, item_id=3)
    src.hset(cp, "first", "one")

    @contextmanager
    def write_deltas():
        keys = set()
        with move.gate.admit("service", keys):
            with fence.TrackedClient(src, keys).pipeline() as pipe:
                pipe.hset(cp, mapping={str(i): i for i in range(800)}).expire(cp, 60).execute()
        assert move.gate.control.scard(move.gate.dirty) == 801
        yield

    move.run(lambda: None, lambda: 2, prepare=write_deltas)
    assert src.hgetall(cp) == dst.hgetall(cp)
    assert 0 < dst.pttl(cp) <= src.pttl(cp) + 2


def test_wrong_reverse_target_rejected(move):
    with pytest.raises(RedisError, match="wrong rollback"):
        move.run(lambda: pytest.fail("unexpected commit"), lambda: 1, rollback=True)


@pytest.mark.django_db(databases=["default", "monitor_api"])
def test_command_route_transaction_and_rollback(monkeypatch, shards):
    from bkmonitor.models import CacheNode, CacheRouter, StrategyModel
    from alarm_backends.core import cluster

    control, src, dst = shards
    for client in shards:
        client.flushdb()
    test_cluster = SimpleNamespace(name="synthetic", match=lambda *a: True)
    monkeypatch.setattr(cluster, "get_cluster", lambda: test_cluster)
    monkeypatch.setattr(cli, "get_cluster", lambda: test_cluster)
    nodes = [
        CacheNode.objects.create(
            cluster_name="synthetic",
            node_alias=f"sample{i}",
            host="example.invalid",
            port=6379,
            cache_type="RedisCache",
            is_default=i == 0,
            connection_kwargs={},
        )
        for i in range(4)
    ]
    CacheRouter.objects.create(cluster_name="synthetic", node=nodes[1], strategy_score=22)
    StrategyModel.objects.bulk_create(
        [StrategyModel(id=i, bk_biz_id=1, name=f"s{i}", type="monitor", scenario="os") for i in (6, 7, 8, 9)]
    )
    g = fence.Gate(control, "synthetic", 7)
    monkeypatch.setattr(cli, "gate", lambda sid: g)
    monkeypatch.setattr(cli, "load_node", lambda i: next(n for n in nodes if n.id == i))
    monkeypatch.setattr(cli, "binary_client", lambda node, b: src if node == nodes[1] else dst)
    monkeypatch.setattr(fence, "ENROLLED", {7})
    options = dict(operator="operator", confirmed=True, exclusive_change_window=True, workers_enrolled=True)
    command = cli.Command()
    with pytest.raises(RedisError, match="reverse route blocked"):
        cli.preview(7, nodes[2].id)
    CacheRouter.objects.create(cluster_name="synthetic", node=nodes[3], strategy_score=7)
    _, _, plan = cli.preview(7, nodes[2].id)
    command.run_transfer("prepare", 7, nodes[2].id, plan_id=plan["plan_id"], **options)
    src.set(result(), "original")
    command.run_transfer("move", 7, nodes[2].id, plan_id=plan["plan_id"], **options)
    assert dst.get(result()) == b"original"
    assert g.state()[0] == str(nodes[2].id)
    dst.set(result(), "after")
    _, _, reverse = cli.preview(7, nodes[1].id)
    assert reverse["operation"] == "drain_apply"
    command.run_transfer("rollback", 7, nodes[1].id, plan_id=reverse["plan_id"], **options)
    assert src.get(result()) == b"after"
    assert g.state()[0] == str(nodes[1].id)
    assert set(CacheRouter.objects.filter(cluster_name="synthetic").values_list("node_id", flat=True)) == {
        nodes[1].id,
        nodes[3].id,
    }


def test_ambiguous_writer_blocks_promotion(move):
    gate = move.gate
    with pytest.raises(ConnectionError):
        with gate.admit("service", {(result(), None)}):
            raise ConnectionError("unknown reply")
    gate.start(1, 2, "attempt")
    gate.transition("attempt", "copy", "frozen", 1)
    assert not gate.drained()
    with pytest.raises(RedisError):
        gate.transition("attempt", "frozen", "idle", 2)
    gate.transition("attempt", "frozen", "idle", 1)
    assert gate.state()[:2] == ["1", "idle"]


def test_control_lost_does_not_fallback(move):
    move.gate.control.delete(move.gate.key)
    with pytest.raises(RedisError, match="missing rebalance owner"):
        with move.gate.admit("service", set()):
            pytest.fail("no fallback")


def test_failed_admission_does_not_replay_previous_commands(move, shards, monkeypatch):
    _, src, dst = shards
    nodes = {i: SimpleNamespace(id=i) for i in (1, 2)}
    monkeypatch.setattr(fence, "ENROLLED", {7})
    monkeypatch.setattr(fence, "gate", lambda sid: move.gate)
    monkeypatch.setattr(fence, "load_node", nodes.get)
    monkeypatch.setattr(redis_cluster, "_refresh_strategy_router_cache", lambda: None)
    monkeypatch.setattr(redis_cluster, "_resolve_node", lambda *args: nodes[1])
    proxy = redis_cluster.RedisProxy("service")
    proxy._client_pool = {1: src, 2: dst}
    pipe = proxy.pipeline(transaction=False)
    pipe.set(result(70), "before")
    pipe.set(result(), "guarded")
    move.gate.control.delete(move.gate.key)
    with pytest.raises(RedisError):
        pipe.execute()
    pipe.get(result(70))
    assert pipe.execute() == [None]
    assert not src.exists(result(70))

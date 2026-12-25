"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

策略ID列表与离场标记的发布，连一个私有的 redis-server 跑真实的 Lua 脚本和真实的 redis-py。

时间线用假秒数；读方对缺席策略的宽限是 600 秒。四组场景：
- A：业务缓存暂缺时增量刷新把启用中的策略移出列表；同一分钟里全量刷新被增量抢先，也要按最新列表把它加回，不能拖过宽限。
- B：本轮读库之后，别的刷新已经发布；即便本轮中途遇到连接错误、换了一个连接，旧结果也不能覆盖那次发布。
- C：本轮查库确认停用之后、写入之前，用户又启用了它：不移除、不标记。
- R：标记写下之后策略又启用了，但增量的历史游标看不到（不写历史的启用、启用的事务晚于读到它的那一轮提交、
  那一轮没构建成）：读方确认标记之前，必须有一轮查过库、把它列回去。
"""

import json
import shutil
import subprocess
import tempfile
import time as wall_time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from redis.client import Redis
from redis.exceptions import ConnectionError

from alarm_backends.core.cache import strategy as module
from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager
from alarm_backends.core.storage import redis as storage

GRACE = 600


@pytest.fixture(scope="module")
def isolated_redis():
    executable = shutil.which("redis-server")
    if not executable:
        pytest.skip("redis-server is required for the strategy publication script tests")
    with tempfile.TemporaryDirectory(prefix="strategy-ids-", dir="/tmp") as directory:
        socket_path = directory + "/redis.sock"
        process = subprocess.Popen(
            [
                executable,
                "--port",
                "0",
                "--unixsocket",
                socket_path,
                "--dir",
                directory,
                "--save",
                "",
                "--appendonly",
                "no",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        client = Redis(unix_socket_path=socket_path, decode_responses=True)
        try:
            for _ in range(200):
                try:
                    if client.ping():
                        break
                except ConnectionError:
                    if process.poll() is not None:
                        pytest.fail("private redis-server failed to start")
                    wall_time.sleep(0.01)
            else:
                pytest.fail("private redis-server did not become ready")
            yield SimpleNamespace(client=client, socket_path=socket_path)
        finally:
            client.close()
            process.terminate()
            process.wait(timeout=5)


class Histories(list):
    def exists(self):
        return bool(self)

    def values(self, *fields):
        return [{field: getattr(row, field) for field in fields} for row in self]


class HistoryTable:
    """StrategyHistoryModel.objects：filter(create_time__gt=...) 读到目前为止写下的历史。"""

    def __init__(self):
        self.rows = []
        self.next_id = 100

    def add(self, strategy_id, operate, content, at):
        self.next_id += 1
        self.rows.append(
            SimpleNamespace(
                id=self.next_id,
                strategy_id=strategy_id,
                operate=operate,
                content=content,
                create_time=datetime.fromtimestamp(at),
            )
        )

    def filter(self, create_time__gt):
        return Histories([row for row in self.rows if row.create_time > create_time__gt])


class QuerySet:
    def __init__(self, rows):
        self.rows = rows

    def values_list(self, *fields, flat=False):
        if fields == ("id", "bk_biz_id"):
            return list(self.rows)
        assert flat and fields == ("id",)
        return [strategy_id for strategy_id, _ in self.rows]

    def exclude(self, **kwargs):
        return self


class StrategyTable:
    """StrategyModel.objects：问的那一刻数据库里的 is_enabled（业务取 biz，没登记的取 2）。"""

    def __init__(self):
        self.enabled = set()
        self.biz = {}
        self.after_query = []  # 查完这一次之后发生的事（用户在这次查库之后的操作）

    def filter(self, id__in=(), is_enabled=None, **kwargs):
        assert is_enabled is True
        rows = [(strategy_id, self.biz.get(strategy_id, 2)) for strategy_id in id__in if strategy_id in self.enabled]
        pending, self.after_query = self.after_query, []
        for hook in pending:
            hook()
        return QuerySet(rows)


def strategy(strategy_id, biz=2, update_time=900, enabled=True):
    return {
        "id": strategy_id,
        "bk_biz_id": biz,
        "bk_tenant_id": "system",
        "is_enabled": enabled,
        "update_time": update_time,
        "items": [
            {
                "id": strategy_id * 10,
                "query_md5": "",
                "no_data_config": {"is_enabled": False},
                "query_configs": [
                    {
                        "agg_interval": 60,
                        "data_source_label": "bk_monitor",
                        "data_type_label": "time_series",
                        "intelligent_detect": {},
                    }
                ],
            }
        ],
    }


@pytest.fixture
def world(isolated_redis, monkeypatch):
    client = isolated_redis.client
    client.flushall()
    clock = [1000]
    monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: clock[0]))
    histories = HistoryTable()
    db = StrategyTable()
    biz = {"keys": [2, 3]}
    catalog = {}  # 策略号 -> 当前启用的配置，list_strategy 会返回的那些
    monkeypatch.setattr(module.StrategyHistoryModel, "objects", histories)
    monkeypatch.setattr(module.StrategyModel, "objects", db)
    monkeypatch.setattr(module.BusinessManager, "keys", lambda: list(biz["keys"]))
    monkeypatch.setattr(Manager, "get_disabled_bkms_biz_ids", classmethod(lambda cls: set()))
    monkeypatch.setattr(module, "sync_aiops_strategy_signal", Mock())
    monkeypatch.setattr(module.metrics, "report_all", Mock())

    def enabled_configs(bk_biz_ids=None):
        return {
            strategy_id: json.loads(json.dumps(config))
            for strategy_id, config in catalog.items()
            if strategy_id in db.enabled and (not bk_biz_ids or config["bk_biz_id"] in bk_biz_ids)
        }

    monkeypatch.setattr(Manager, "get_strategies_map", classmethod(lambda cls, b=None: enabled_configs(b)))
    monkeypatch.setattr(Manager, "get_strategies", classmethod(lambda cls, b=None: list(enabled_configs(b).values())))
    hooks = {"mid_round": []}

    def mid_round(strategies):
        # add_enabled_cluster_condition 在本轮读库之后、写列表之前执行：用户操作或别的刷新落在本轮中间的时刻
        pending, hooks["mid_round"] = hooks["mid_round"], []
        for hook in pending:
            hook()

    monkeypatch.setattr(Manager, "add_target_shield_condition", Mock(__name__="add_target_shield_condition"))
    monkeypatch.setattr(
        Manager, "add_enabled_cluster_condition", Mock(__name__="add_enabled_cluster_condition", side_effect=mid_round)
    )
    for name in (
        "refresh_strategy",
        "refresh_real_time_strategy_ids",
        "refresh_gse_alarm_strategy_ids",
        "refresh_fta_alert_strategy_ids",
        "refresh_nodata_strategy_ids",
        "refresh_aiops_sdk_strategy_ids",
    ):
        monkeypatch.setattr(Manager, name, Mock(__name__=name))
    monkeypatch.setattr(Manager, "cache", client)
    monkeypatch.setattr(Manager, "_scripts_supported", None)
    monkeypatch.setattr(Manager, "_scripts_last_known", None)

    def listed():
        return sorted(json.loads(client.get(Manager.IDS_CACHE_KEY) or "[]"))

    def marks():
        return {int(field): json.loads(value) for field, value in client.hgetall(Manager.DEPARTED_CACHE_KEY).items()}

    def refreshed_at():
        value = client.get(Manager.REFRESHED_AT_CACHE_KEY)
        return int(value) if value else None

    def publish_details(*configs):
        for config in configs:
            client.set(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=config["id"]), json.dumps(config))

    return SimpleNamespace(
        client=client,
        socket_path=isolated_redis.socket_path,
        clock=clock,
        histories=histories,
        db=db,
        biz=biz,
        catalog=catalog,
        hooks=hooks,
        listed=listed,
        marks=marks,
        refreshed_at=refreshed_at,
        publish_details=publish_details,
        monkeypatch=monkeypatch,
    )


def base_state(w, listed, enabled, details):
    w.client.set(Manager.BK_BIZ_IDS_CACHE_KEY, "[2, 3]")
    w.client.set(Manager.LAST_UPDATED_CACHE_KEY, 900)
    w.client.set(Manager.IDS_CACHE_KEY, json.dumps(listed))
    w.db.enabled = set(enabled)
    for config in details:
        w.catalog[config["id"]] = config
        w.db.biz[config["id"]] = config["bk_biz_id"]
    w.publish_details(*details)


# ---------------------------------------------------------------------------------------------------------------
# 脚本本身
# ---------------------------------------------------------------------------------------------------------------
def test_the_publish_script_writes_only_on_the_generation_it_was_given(world):
    w = world
    w.client.hset(Manager.DEPARTED_CACHE_KEY, mapping={"3": "old", "4": "kept"})
    assert Manager.read_publication_generation() == ""
    assert Manager.publish_strategy_ids("", {1, 2}, ["3"], {"5": "new"})
    assert w.listed() == [1, 2]
    assert w.client.hgetall(Manager.DEPARTED_CACHE_KEY) == {"4": "kept", "5": "new"}
    assert Manager.read_publication_generation() == "1"
    assert 0 < w.client.ttl(Manager.IDS_CACHE_KEY) <= Manager.CACHE_TIMEOUT

    # 拿着旧代号的写入什么都不动
    assert not Manager.publish_strategy_ids("", {9}, ["4"], {"6": "stale"})
    assert w.listed() == [1, 2]
    assert w.client.hgetall(Manager.DEPARTED_CACHE_KEY) == {"4": "kept", "5": "new"}
    assert Manager.read_publication_generation() == "1"


def test_the_probe_finds_scripts_supported_on_a_plain_redis(world):
    w = world
    # 三个键都有值时，脚本里读到的和直接读到的一致
    w.client.set(Manager.PUBLICATION_GENERATION_CACHE_KEY, 7)
    w.client.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    w.client.hset(Manager.DEPARTED_CACHE_KEY, "3", "mark")
    assert Manager._eval(
        Manager.PROBE_SCRIPT,
        [Manager.PUBLICATION_GENERATION_CACHE_KEY, Manager.IDS_CACHE_KEY, Manager.DEPARTED_CACHE_KEY],
        [],
    ) == ["7", "[1, 2]", "1"]
    assert Manager.scripts_supported()
    assert Manager._scripts_supported is True


def test_the_refresh_time_script_writes_the_round_start_with_the_cache_ttl(world):
    w = world
    Manager.record_refresh_completed(1000.7)
    assert w.client.get(Manager.REFRESHED_AT_CACHE_KEY) == "1000"
    assert 0 < w.client.ttl(Manager.REFRESHED_AT_CACHE_KEY) <= Manager.CACHE_TIMEOUT


def test_the_expired_mark_script_drops_only_values_still_as_read(world):
    w = world
    w.client.hset(Manager.DEPARTED_CACHE_KEY, mapping={"5": "expired", "6": "rewritten"})
    assert Manager.drop_expired_marks({"5": "expired", "6": "expired-as-read", "7": "gone"}) == 1
    assert w.client.hgetall(Manager.DEPARTED_CACHE_KEY) == {"6": "rewritten"}


WEEK = 7 * 24 * 3600


def mark_departed_at(w, **departed_at):
    """field（去掉前缀 s）-> departed_at；值为字符串时原样写入，当作解不开的标记。"""
    for field, at in departed_at.items():
        value = at if isinstance(at, str) else json.dumps({"departed_at": at, "state": "disabled", "version": 1})
        w.client.hset(Manager.DEPARTED_CACHE_KEY, field[1:], value)


def cleanup_lines(caplog):
    return [r.getMessage().split("]: ", 1)[1] for r in caplog.records if "departed marks cleanup" in r.getMessage()]


def test_every_full_refresh_says_what_the_cleanup_did(world, caplog):
    w = world
    base_state(w, [1], {1}, [strategy(1)])
    w.clock[0] = WEEK + 1000
    # 策略 1 在列表里：标记到期了也不归清理管，随发布删
    mark_departed_at(w, s1=1000, s7=1001, s8=1000, s9="not json")

    with caplog.at_level("INFO", logger="cache"):
        Manager.refresh()
        assert sorted(w.client.hkeys(Manager.DEPARTED_CACHE_KEY)) == ["7"]
        Manager.refresh()

    assert cleanup_lines(caplog) == [
        "departed marks cleanup done, scanned=4, expired=2, dropped=2",
        "departed marks cleanup done, scanned=1, expired=0, dropped=0",
    ]


def test_a_mark_rewritten_after_it_was_read_is_not_counted_as_dropped(world, caplog):
    w = world
    base_state(w, [1], {1}, [strategy(1)])
    w.clock[0] = WEEK + 1000
    mark_departed_at(w, s7=1000, s8=1000)
    drop = Manager.drop_expired_marks

    def rewritten_first(expired):
        mark_departed_at(w, s7=WEEK + 1000)
        return drop(expired)

    w.monkeypatch.setattr(Manager, "drop_expired_marks", rewritten_first)
    with caplog.at_level("INFO", logger="cache"):
        Manager.refresh()

    assert cleanup_lines(caplog) == ["departed marks cleanup done, scanned=2, expired=2, dropped=1"]
    assert w.client.hkeys(Manager.DEPARTED_CACHE_KEY) == ["7"]


def test_a_full_refresh_that_has_to_publish_again_cleans_up_once(world, caplog):
    w = world
    base_state(w, [1], {1}, [strategy(1)])
    w.clock[0] = WEEK + 1000
    mark_departed_at(w, s8=1000)
    publish, results = Manager.publish_strategy_ids, []

    def overtaken_once(*args):
        if not results:  # 读完代号之后、写入之前，别的刷新先发布了
            w.client.incr(Manager.PUBLICATION_GENERATION_CACHE_KEY)
        results.append(publish(*args))
        return results[-1]

    w.monkeypatch.setattr(Manager, "publish_strategy_ids", overtaken_once)
    with caplog.at_level("INFO", logger="cache"):
        Manager.refresh()

    assert results == [False, True]
    assert cleanup_lines(caplog) == ["departed marks cleanup done, scanned=1, expired=1, dropped=1"]


def test_an_incremental_round_says_so_only_when_a_mark_expired(world, caplog):
    w = world
    base_state(w, [1], {1}, [strategy(1)])
    w.clock[0] = WEEK + 1000
    mark_departed_at(w, s7=1030)

    with caplog.at_level("INFO", logger="cache"):
        for tick in (WEEK + 1000, WEEK + 1060):
            w.clock[0] = tick
            w.histories.add(1, "update", strategy(1, update_time=tick - 10), at=tick - 10)
            Manager.smart_refresh()

    assert cleanup_lines(caplog) == ["departed marks cleanup done, scanned=1, expired=1, dropped=1"]
    assert w.marks() == {}


def test_a_failed_cleanup_says_why_and_still_fails_the_step(world, caplog):
    w = world
    base_state(w, [1], {1}, [strategy(1)])
    w.clock[0] = WEEK + 1000
    mark_departed_at(w, s8=1000)
    w.monkeypatch.setattr(Manager, "drop_expired_marks", Mock(side_effect=ConnectionError("redis went away")))
    before = w.client.get(Manager.PUBLICATION_GENERATION_CACHE_KEY)

    with caplog.at_level("INFO", logger="cache"):
        Manager.refresh()

    assert cleanup_lines(caplog) == [
        "departed marks cleanup failed, reason=ConnectionError, scanned=1, expired=1: redis went away"
    ]
    assert w.client.get(Manager.PUBLICATION_GENERATION_CACHE_KEY) == before
    assert "refresh strategy error when refresh_strategy_ids" in caplog.text


# ---------------------------------------------------------------------------------------------------------------
# A：同一分钟的增量抢先，全量也要把暂时移出的启用策略加回来
# ---------------------------------------------------------------------------------------------------------------
def drop_strategy_2_by_business_cache_gap(w):
    """t=1000：业务缓存暂缺业务 3 时跑了一轮增量（已有行为：策略 2 被移出列表，不写标记）。"""
    base_state(w, [1, 2], {1, 2}, [strategy(1, biz=2), strategy(2, biz=3)])
    w.histories.add(1, "update", strategy(1, biz=2, update_time=960), at=960)
    w.biz["keys"] = [2]
    w.clock[0] = 1000
    Manager.smart_refresh()
    assert w.listed() == [1]
    assert w.marks() == {}
    w.biz["keys"] = [2, 3]  # 业务缓存随即恢复


def full_refresh_at(w, tick, concurrent_smart_refresh):
    w.clock[0] = tick
    if concurrent_smart_refresh:
        # 前一分钟有人保存了策略 1；每分钟的增量和每 6 分钟的全量在同一分钟启动，增量在全量构建时先发布
        w.histories.add(1, "update", strategy(1, biz=2, update_time=tick - 30), at=tick - 30)

        def smart_refresh_same_minute():
            saved = w.clock[0]
            w.clock[0] = tick + 5
            Manager.smart_refresh()
            w.clock[0] = saved + 20

        w.hooks["mid_round"].append(smart_refresh_same_minute)
    Manager.refresh()


def test_a_full_refresh_brings_back_an_enabled_strategy_within_the_grace(world):
    w = world
    drop_strategy_2_by_business_cache_gap(w)
    full_refresh_at(w, 1360, concurrent_smart_refresh=False)
    assert w.listed() == [1, 2]


def test_a_full_refresh_overtaken_in_the_same_minute_still_brings_it_back_within_the_grace(world):
    w = world
    drop_strategy_2_by_business_cache_gap(w)
    full_refresh_at(w, 1360, concurrent_smart_refresh=True)
    assert w.listed() == [1, 2], "the full refresh that lost to the smart refresh of its minute must still publish"
    assert w.clock[0] - 1000 < GRACE
    assert w.marks() == {}


# ---------------------------------------------------------------------------------------------------------------
# B/C：本轮读库与写入之间，用户重新启用、或别的刷新发布
# ---------------------------------------------------------------------------------------------------------------
def disabled_7(w):
    """策略 7 以 update_time=900 那一版列在表里；用户在 950 停用了它。"""
    base_state(w, [1, 7], {1}, [strategy(1, biz=2), strategy(7, biz=2, update_time=900)])
    w.histories.add(7, "update", strategy(7, biz=2, update_time=950, enabled=False), at=950)


def reenable_7(w, at=1005, history=True):
    w.db.enabled.add(7)
    w.catalog[7] = strategy(7, biz=2, update_time=at)
    if history:
        w.histories.add(7, "update", strategy(7, biz=2, update_time=at), at=at)


def test_a_reenable_inside_the_round_is_neither_removed_nor_marked(world):
    w = world
    disabled_7(w)
    w.hooks["mid_round"].append(lambda: reenable_7(w))  # 1005 用户在本轮中间重新启用 7
    w.clock[0] = 1000
    Manager.smart_refresh()
    assert w.listed() == [1, 7]
    assert w.marks() == {}
    assert int(w.client.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900

    w.clock[0] = 1060
    Manager.smart_refresh()
    assert w.listed() == [1, 7] and w.marks() == {}


def run_round_with_concurrent_publication(w, inject_connection_error, publication):
    disabled_7(w)
    cache = storage.RedisCache({"unix_socket_path": w.socket_path, "db": 0}, redis_class=Redis)
    w.monkeypatch.setattr(Manager, "cache", cache)
    first_client = cache._instance
    injected = {"calls": 0}
    if inject_connection_error:
        real_hgetall = first_client.hgetall

        def flaky_hgetall(*args, **kwargs):
            # 本轮读库之后的一次读遇到一次网络错误：包装器（storage/redis.py BaseRedisCache.__getattr__）
            # refresh_instance() 换连接，再重试同一条命令
            injected["calls"] += 1
            if injected["calls"] == 1:
                raise ConnectionError("injected transient error")
            return real_hgetall(*args, **kwargs)

        first_client.hgetall = flaky_hgetall

    def concurrent_publication():
        publication()
        saved = w.clock[0]
        w.clock[0] = 1010
        Manager.smart_refresh()  # 并发的一轮增量读到最新状态并发布
        w.clock[0] = saved + 20

    w.hooks["mid_round"].append(concurrent_publication)
    w.clock[0] = 1000
    Manager.smart_refresh()
    return injected, cache._instance is not first_client


@pytest.mark.parametrize("inject_connection_error", [False, True])
def test_a_round_overtaken_by_a_reenable_publication_writes_nothing(world, inject_connection_error):
    w = world
    injected, refreshed = run_round_with_concurrent_publication(w, inject_connection_error, lambda: reenable_7(w))
    if inject_connection_error:
        assert injected["calls"] == 2 and refreshed
    assert 7 in w.db.enabled
    assert w.listed() == [1, 7]
    assert w.marks() == {}
    # 本轮放弃：游标留在并发那轮推进到的位置，不倒回本轮的开始时刻
    assert int(w.client.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1010


@pytest.mark.parametrize("inject_connection_error", [False, True])
def test_a_round_overtaken_by_another_publication_does_not_overwrite_it(world, inject_connection_error):
    # 7 仍是停用，数据库复查拦不住；拦住旧结果的只有发布代号：并发那轮新加的策略 9 不能被本轮的旧列表盖掉
    w = world

    def create_9():
        w.db.enabled.add(9)
        w.catalog[9] = strategy(9, biz=2, update_time=1004)
        w.histories.add(9, "create", strategy(9, biz=2, update_time=1004), at=1004)

    injected, refreshed = run_round_with_concurrent_publication(w, inject_connection_error, create_9)
    if inject_connection_error:
        assert injected["calls"] == 2 and refreshed
    assert 9 in w.listed()
    # 旧结果没有提交：游标留在并发那轮推进到的位置，不倒回本轮的开始时刻
    assert int(w.client.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1010
    assert int(w.client.get(Manager.REFRESHED_AT_CACHE_KEY)) == 1010


# ---------------------------------------------------------------------------------------------------------------
# R：标记之后又启用、历史游标看不到的，读方确认之前要有一轮查过库并列回去
# ---------------------------------------------------------------------------------------------------------------
MARGIN = 2  # 读方要求完成时刻不早于 departed_at + 2


def reader_would_remove(w, strategy_id, listed_under=900, listed_version=900):
    """读方的判法（对照 alarmd departedMarkResult）：策略不在列表里，标记新于读方最后一次列出它，且已被确认。"""
    if strategy_id in w.listed():
        return False
    mark = w.marks().get(strategy_id)
    refreshed = w.refreshed_at() or 0
    return bool(
        mark
        and mark["state"] in ("disabled", "deleted")
        and mark["departed_at"] >= listed_under
        and 0 < listed_version < mark.get("changed_at", 0)
        and refreshed >= mark["departed_at"] + MARGIN
    )


def mark_7_at_1000(w):
    disabled_7(w)
    w.clock[0] = 1000
    Manager.smart_refresh()
    assert w.listed() == [1] and w.marks()[7]["departed_at"] == 1000
    # 写标记的这一轮自己的完成时刻不确认它
    assert w.refreshed_at() == 1000 and not reader_would_remove(w, 7)


def test_r_control_a_reenable_with_history_lists_it_again(world):
    w = world
    mark_7_at_1000(w)
    reenable_7(w, at=1030)
    w.clock[0] = 1060
    Manager.smart_refresh()
    assert w.listed() == [1, 7] and w.marks() == {}
    assert not reader_would_remove(w, 7)


def test_r_a_reenable_without_history_is_listed_again_before_the_mark_is_confirmed(world):
    # 1030 经不写历史的入口重新启用（API v4 开关、导入 update(is_enabled=True)）：没有历史，下一轮按历史是安静轮
    w = world
    mark_7_at_1000(w)
    reenable_7(w, at=1030, history=False)
    w.clock[0] = 1060
    Manager.smart_refresh()
    assert w.listed() == [1, 7] and w.marks() == {}
    assert w.refreshed_at() == 1060
    assert not reader_would_remove(w, 7)
    # 列回去这一轮推进游标，读方据此重读策略
    assert int(w.client.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1060


def test_r_an_enable_committed_after_the_round_that_read_its_history_is_not_confirmed_and_is_listed_again(world):
    # Strategy.save 先写历史、后提交事务：1060 这一轮读到 1050 的启用历史时，库里还是停用
    w = world
    mark_7_at_1000(w)
    w.histories.add(7, "update", strategy(7, biz=2, update_time=1050), at=1050)
    w.clock[0] = 1060
    Manager.smart_refresh()
    # 本轮列不回去，也就不写完成时刻：读方继续按宽限，不确认这条标记
    assert w.listed() == [1] and 7 in w.marks()
    assert w.refreshed_at() == 1000
    assert not reader_would_remove(w, 7)
    assert int(w.client.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1060

    reenable_7(w, at=1050, history=False)  # 1062 事务提交
    w.clock[0] = 1120
    Manager.smart_refresh()  # 历史游标已经过了那笔启用，按库补回
    assert w.listed() == [1, 7] and w.marks() == {}
    assert w.refreshed_at() == 1120
    assert not reader_would_remove(w, 7)


def test_r_a_rolled_back_enable_delays_the_confirmation_by_one_round_only(world):
    # 写了启用历史、事务却回滚：本轮不写完成时刻，下一轮库里仍是停用，照常写，读方随即确认
    w = world
    mark_7_at_1000(w)
    w.histories.add(7, "update", strategy(7, biz=2, update_time=1050), at=1050)
    w.clock[0] = 1060
    Manager.smart_refresh()
    assert w.refreshed_at() == 1000
    w.clock[0] = 1120
    Manager.smart_refresh()
    assert w.listed() == [1] and w.refreshed_at() == 1120
    assert reader_would_remove(w, 7)


def test_r_an_enabled_strategy_that_fails_to_build_keeps_the_refresh_time_back_until_it_is_listed(world):
    # 重新启用后，那一轮构建它失败（比如一次 CMDB 错误把它跳过）：不确认标记，下一轮再构建
    w = world
    mark_7_at_1000(w)
    reenable_7(w, at=1030)
    config = w.catalog.pop(7)
    w.clock[0] = 1060
    Manager.smart_refresh()
    assert w.listed() == [1] and 7 in w.marks()
    assert w.refreshed_at() == 1000
    assert not reader_would_remove(w, 7)

    w.catalog[7] = config
    w.clock[0] = 1120
    Manager.smart_refresh()
    assert w.listed() == [1, 7] and w.marks() == {}
    assert w.refreshed_at() == 1120


@pytest.mark.parametrize("age, relisted", [(0, True), (1, False)])
def test_r_marks_older_than_the_recheck_window_are_not_looked_up(world, age, relisted):
    # 离场超过 DEPARTED_RECHECK_SECONDS 的标记，读方已按宽限处理：安静轮不为它查库、不重建；正好在边界上的仍复查
    w = world
    mark_7_at_1000(w)
    reenable_7(w, at=1030, history=False)
    w.clock[0] = 1000 + Manager.DEPARTED_RECHECK_SECONDS + age
    Manager.smart_refresh()
    assert (w.listed() == [1, 7]) is relisted
    assert (7 in w.marks()) is not relisted
    assert w.refreshed_at() == w.clock[0]


def test_r_an_enable_without_history_during_a_quiet_round_keeps_its_refresh_time_back(world):
    # 安静轮开头查库时 7 还是停用；查完之后经不写历史的入口启用：写完成时刻之前再查一次，本轮不写，下一轮列回
    w = world
    withheld = Mock()
    w.monkeypatch.setattr(module.metrics, "ALARM_CACHE_STRATEGY_REFRESH_TIME_WITHHELD_COUNT", withheld)
    mark_7_at_1000(w)
    w.db.after_query.append(lambda: reenable_7(w, at=1061, history=False))
    w.clock[0] = 1060
    Manager.smart_refresh()
    assert 7 in w.db.enabled
    assert w.listed() == [1] and 7 in w.marks()
    assert w.refreshed_at() == 1000
    assert not reader_would_remove(w, 7)
    withheld.labels.assert_called_once_with(reason="DEPARTED_STRATEGY_ENABLED_DURING_ROUND")

    w.clock[0] = 1120
    Manager.smart_refresh()
    assert w.listed() == [1, 7] and w.marks() == {}
    assert w.refreshed_at() == 1120


def test_r_an_enable_with_history_in_the_middle_of_a_round_keeps_its_refresh_time_back(world):
    # 本轮因策略 1 的变更重建；开头查库、构建都在 7 启用之前，7 的启用历史晚于本轮读历史：
    # 写完成时刻之前再查一次，7 已启用却不在本轮发布的列表里，本轮不写，下一轮按那笔历史列回
    w = world
    mark_7_at_1000(w)
    w.histories.add(1, "update", strategy(1, biz=2, update_time=1040), at=1040)
    w.hooks["mid_round"].append(lambda: reenable_7(w, at=1065))
    w.clock[0] = 1060
    Manager.smart_refresh()
    assert 7 in w.db.enabled
    assert w.listed() == [1] and 7 in w.marks()
    assert w.refreshed_at() == 1000
    assert not reader_would_remove(w, 7)
    assert int(w.client.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1060

    w.clock[0] = 1120
    Manager.smart_refresh()
    assert w.listed() == [1, 7] and w.marks() == {}
    assert w.refreshed_at() == 1120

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
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock

import fakeredis
import pytest
import redis

try:  # redis-py 认得的错误码会剥掉前缀、换成专门的异常类；用它自己的解析器造报错，和线上收到的一样
    from redis._parsers.base import BaseParser
except ImportError:  # redis-py 4.x
    from redis.connection import BaseParser

from alarm_backends.core.cache import strategy as module
from alarm_backends.core.cache.strategy import StrategyCacheManager as Manager


def strategy(strategy_id=1, biz=2, group="new", sdk=False, nodata=False):
    return {
        "id": strategy_id,
        "bk_biz_id": biz,
        "is_enabled": True,
        "items": [
            {
                "id": strategy_id * 10,
                "query_md5": group,
                "no_data_config": {"is_enabled": nodata},
                "query_configs": [
                    {
                        "agg_interval": 60,
                        "data_source_label": "bk_monitor",
                        "data_type_label": "time_series",
                        "intelligent_detect": {"use_sdk": sdk},
                    }
                ],
            }
        ],
    }


def run_script(cache, script, keys, args):
    """fakeredis 不带 Lua：按 PUBLISH_SCRIPT、DROP_EXPIRED_MARKS_SCRIPT 的语义在这里照做一遍（单线程下等价于原子）；
    脚本本身连真实 redis-server 测，见 test_strategy_departed_marks_real_redis.py。"""
    if script == Manager.PUBLISH_SCRIPT:
        generation_key, ids_key, marks_key = keys
        if (cache.get(generation_key) or "") != str(args[0]):
            return 0
        drops = int(args[3])
        fields, pairs = [str(field) for field in args[4 : 4 + drops]], args[4 + drops :]
        if fields:
            cache.hdel(marks_key, *fields)
        for index in range(0, len(pairs) - 1, 2):
            cache.hset(marks_key, pairs[index], pairs[index + 1])
        cache.expire(marks_key, int(args[2]))
        cache.set(ids_key, args[1], ex=int(args[2]))
        cache.incr(generation_key)
        cache.expire(generation_key, int(args[2]))
        return 1
    if script == Manager.PROBE_SCRIPT:
        generation_key, ids_key, marks_key = keys
        return [cache.get(generation_key) or "", cache.get(ids_key) or "", str(cache.hlen(marks_key))]
    if script == Manager.RECORD_REFRESHED_SCRIPT:
        (refreshed_key,) = keys
        cache.set(refreshed_key, args[0], ex=int(args[1]))
        return 1
    if script == Manager.DROP_EXPIRED_MARKS_SCRIPT:
        (marks_key,) = keys
        dropped = 0
        for index in range(0, len(args) - 1, 2):
            if cache.hget(marks_key, args[index]) == args[index + 1]:
                cache.hdel(marks_key, args[index])
                dropped += 1
        return dropped
    raise AssertionError("unexpected script")


class Histories(list):
    def exists(self):
        return bool(self)

    def values(self, *fields):
        return [{field: getattr(row, field) for field in fields} for row in self]


@pytest.fixture
def state(monkeypatch):
    # 全局 Redis Mock 会影响 fakeredis 按构造器签名识别 decode_responses。
    with monkeypatch.context() as patch:
        patch.setattr(redis, "Redis", redis.client.Redis)
        cache = fakeredis.FakeStrictRedis(server=fakeredis.FakeServer(), decode_responses=True)
    cache.flushall()
    cache.set(Manager.BK_BIZ_IDS_CACHE_KEY, "[2, 3]")
    monkeypatch.setattr(Manager, "cache", cache)
    monkeypatch.setattr(Manager, "_scripts_supported", None)
    monkeypatch.setattr(Manager, "_scripts_last_known", None)
    monkeypatch.setattr(
        Manager, "_eval", classmethod(lambda cls, script, keys, args: run_script(cache, script, keys, args))
    )
    for name in ("add_source_identity", "add_target_shield_condition", "add_enabled_cluster_condition"):
        monkeypatch.setattr(Manager, name, Mock(__name__=name))
    monkeypatch.setattr(module.BusinessManager, "keys", lambda: [2, 3])
    spaces = Mock(return_value=[])
    monkeypatch.setattr(module.Space.objects, "filter", Mock(return_value=SimpleNamespace(values=spaces)))
    monkeypatch.setattr(module.metrics, "report_all", Mock())
    monkeypatch.setattr(module, "sync_aiops_strategy_signal", Mock())
    current = strategy()
    histories = Histories(
        [SimpleNamespace(operate="update", strategy_id=1, content=current, create_time=datetime.fromtimestamp(990))]
    )
    history_filter = Mock(return_value=histories)
    monkeypatch.setattr(module.StrategyHistoryModel.objects, "filter", history_filter)
    model_filter = Mock()
    model_filter.return_value.values_list.return_value = [1]
    model_filter.return_value.exclude.return_value = model_filter.return_value
    strategy_biz = {}

    def enabled_with_biz(*fields, **kwargs):
        # 按 (id, bk_biz_id) 取时：values_list.return_value 里、且在这次 id__in 里的策略，业务默认 2
        if fields != ("id", "bk_biz_id"):
            return DEFAULT
        asked = set(model_filter.call_args.kwargs.get("id__in", ()))
        enabled = model_filter.return_value.values_list.return_value
        return [(strategy_id, strategy_biz.get(strategy_id, 2)) for strategy_id in enabled if strategy_id in asked]

    model_filter.return_value.values_list.side_effect = enabled_with_biz
    monkeypatch.setattr(module.StrategyModel.objects, "filter", model_filter)
    get_strategies = Mock(return_value=[current])
    monkeypatch.setattr(Manager, "get_strategies", get_strategies)
    clock = [1000]
    monkeypatch.setattr(module.time, "time", lambda: clock[0])
    cache.set(Manager.LAST_UPDATED_CACHE_KEY, 900)
    return SimpleNamespace(
        cache=cache,
        current=current,
        histories=histories,
        history_filter=history_filter,
        model_filter=model_filter,
        strategy_biz=strategy_biz,
        get_strategies=get_strategies,
        clock=clock,
        spaces=spaces,
    )


def put_group(state, name, ids, biz=2):
    group = {str(sid): [sid * 10] for sid in ids}
    group.update(bk_biz_id=biz, interval_list=[60])
    state.cache.hset(Manager.STRATEGY_GROUP_CACHE_KEY, name, json.dumps(group))


def test_sdk_index_uses_any_item_and_preserves_other_business(state):
    state.current["items"].append(strategy(sdk=True)["items"][0])
    state.get_strategies.return_value += [strategy(2, nodata=True), strategy(3, sdk=False)]
    state.cache.set(Manager.AIOPS_SDK_CACHE_KEY, json.dumps([3, 99]))
    Manager.smart_refresh()
    assert set(Manager.get_aiops_sdk_strategy_ids()) == {1, 99}
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1000


def test_sdk_full_index_scans_all_queries_and_deduplicates_strategy_ids(state):
    state.current["items"][0]["query_configs"].append({"intelligent_detect": {"use_sdk": True}})
    state.current["items"].append(strategy(sdk=True)["items"][0])
    Manager.refresh_aiops_sdk_strategy_ids([state.current])
    assert Manager.get_aiops_sdk_strategy_ids() == [1]


def test_sdk_incremental_index_and_signal_find_later_item_query(state):
    state.current["items"][0]["query_configs"][0]["intelligent_detect"] = {"use_sdk": False}
    sdk_item = strategy(sdk=True)["items"][0]
    state.current["items"].append(sdk_item)
    Manager.smart_refresh()

    assert Manager.get_aiops_sdk_strategy_ids() == [1]
    module.sync_aiops_strategy_signal.assert_called_once_with("modify", 1, 990.0)


@pytest.mark.parametrize("failure", ["read", "publish", "signal"])
def test_failed_refresh_keeps_success_cursor(state, monkeypatch, failure):
    if failure == "read":
        state.get_strategies.side_effect = RuntimeError("read failed")
    elif failure == "publish":
        monkeypatch.setattr(Manager, "refresh_strategy", Mock(side_effect=RuntimeError("publish failed")))
    else:
        state.current["items"][0]["query_configs"][0]["intelligent_detect"]["use_sdk"] = True
        module.sync_aiops_strategy_signal.side_effect = RuntimeError("signal failed")
    try:
        Manager.smart_refresh()
    except RuntimeError:
        pass
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900


def test_first_failure_keeps_fixed_replay_window(state):
    state.cache.delete(Manager.LAST_UPDATED_CACHE_KEY)
    state.get_strategies.side_effect = RuntimeError("read failed")
    Manager.smart_refresh()
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 700
    first_lower_bound = state.history_filter.call_args.kwargs["create_time__gt"]
    state.clock[0] += 600
    Manager.smart_refresh()
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 700
    second_lower_bound = state.history_filter.call_args.kwargs["create_time__gt"]
    assert second_lower_bound == first_lower_bound


def test_first_deferred_tick_replays_sdk_change_on_next_tick(state, monkeypatch):
    state.cache.delete(Manager.LAST_UPDATED_CACHE_KEY)
    configs = module.ActionConfigCacheManager
    monkeypatch.setattr(configs, "cache", state.cache)
    monkeypatch.setattr(configs, "_queue_refresh", Mock())
    state.cache.set(configs.FULL_REFRESH_LOCK, "full")
    state.histories[0].create_time = datetime.fromtimestamp(730)
    state.current["items"][0]["query_configs"][0]["intelligent_detect"] = {"use_sdk": True}
    state.history_filter.side_effect = lambda create_time__gt: Histories(
        row for row in state.histories if row.create_time > create_time__gt
    )

    module.smart_refresh()
    state.history_filter.assert_not_called()
    module.sync_aiops_strategy_signal.assert_not_called()

    state.clock[0] += 60
    state.cache.delete(configs.FULL_REFRESH_LOCK)
    module.smart_refresh()
    state.history_filter.assert_called_once_with(create_time__gt=datetime.fromtimestamp(700))
    module.sync_aiops_strategy_signal.assert_called_once_with("modify", 1, 730)
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1060


def test_read_failure_does_not_delete_details_or_groups(state):
    put_group(state, "old", [1])
    key = Manager.CACHE_KEY_TEMPLATE.format(strategy_id=1)
    state.cache.set(key, json.dumps(state.current))
    state.histories[0].content["is_enabled"] = False
    state.model_filter.return_value.values_list.return_value = []
    state.get_strategies.side_effect = RuntimeError("read failed")
    Manager.smart_refresh()
    assert state.cache.exists(key)
    assert state.cache.hexists(Manager.STRATEGY_GROUP_CACHE_KEY, "old")


def test_query_change_cleans_old_group_even_after_detail_was_overwritten(state):
    state.cache.set(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=1), json.dumps(state.current))
    put_group(state, "old", [1])
    put_group(state, "other-business", [99], biz=3)
    Manager.smart_refresh()
    assert state.cache.hlen(Manager.STRATEGY_GROUP_CACHE_KEY) == 2
    assert state.cache.hexists(Manager.STRATEGY_GROUP_CACHE_KEY, "new")
    assert state.cache.hexists(Manager.STRATEGY_GROUP_CACHE_KEY, "other-business")


def test_shared_group_rebuilt_with_surviving_member(state):
    put_group(state, "old", [1, 2])
    state.get_strategies.return_value.append(strategy(2, group="old"))
    Manager.smart_refresh()
    old = json.loads(state.cache.hget(Manager.STRATEGY_GROUP_CACHE_KEY, "old"))
    assert "1" not in old
    assert old["2"] == [20]


@pytest.mark.parametrize("members", [[7], [1, 7]])
def test_group_with_unbuilt_enabled_strategy_is_preserved(state, members):
    put_group(state, "old", members)
    Manager.smart_refresh()
    old = json.loads(state.cache.hget(Manager.STRATEGY_GROUP_CACHE_KEY, "old"))
    assert "7" in old


def test_delete_with_missing_detail_recovers_business_from_group(state):
    state.histories[0].operate = "delete"
    state.histories[0].content = {}
    state.model_filter.return_value.values_list.return_value = []
    state.get_strategies.return_value = []
    state.cache.set(Manager.IDS_CACHE_KEY, "[1]")
    put_group(state, "old", [1])
    Manager.smart_refresh()
    state.get_strategies.assert_called_once_with({2})
    assert Manager.get_strategy_ids() == []
    assert not state.cache.hexists(Manager.STRATEGY_GROUP_CACHE_KEY, "old")


def test_delete_without_any_cached_business_does_not_query_all_strategies(state):
    state.histories[0].operate = "delete"
    state.histories[0].content = {}
    state.model_filter.return_value.values_list.return_value = []
    state.cache.set(Manager.IDS_CACHE_KEY, "[1]")
    Manager.smart_refresh()
    state.get_strategies.assert_not_called()
    assert Manager.get_strategy_ids() == []


def test_delete_retry_recovers_shared_group_after_detail_was_removed(state, monkeypatch):
    state.histories[0].operate = "delete"
    state.histories[0].content = {}
    state.model_filter.return_value.values_list.return_value = [2]
    state.get_strategies.return_value = [strategy(2, group="old")]
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    deleted_key = Manager.CACHE_KEY_TEMPLATE.format(strategy_id=1)
    state.cache.set(deleted_key, json.dumps(strategy(1, group="old")))
    put_group(state, "old", [1, 2])
    with monkeypatch.context() as patch:
        patch.setattr(Manager, "get_query_md5", Mock(return_value="old"))
        patch.setattr(Manager, "refresh_strategy", Mock(side_effect=RuntimeError("publication failed")))
        Manager.smart_refresh()

    assert not state.cache.exists(deleted_key)
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900
    assert "1" in json.loads(state.cache.hget(Manager.STRATEGY_GROUP_CACHE_KEY, "old"))

    state.get_strategies.reset_mock()
    state.clock[0] = 1060
    Manager.smart_refresh()

    state.get_strategies.assert_called_once_with({2})
    group = json.loads(state.cache.hget(Manager.STRATEGY_GROUP_CACHE_KEY, "old"))
    assert "1" not in group
    assert group["2"] == [20]
    assert Manager.get_strategy_ids() == [2]
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1060


def test_stale_disable_does_not_remove_reenabled_strategy(state):
    state.current["items"][0]["query_configs"][0]["intelligent_detect"]["use_sdk"] = True
    state.cache.set(Manager.AIOPS_SDK_CACHE_KEY, "[1]")
    state.histories[0].content = {**state.current, "is_enabled": False}
    state.cache.set(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=1), json.dumps(state.current))
    _, deleted = Manager.handle_history_strategies(state.histories)
    assert not deleted
    Manager.smart_refresh()
    assert Manager.get_strategy_by_id(1)["is_enabled"] is True
    assert Manager.get_aiops_sdk_strategy_ids() == [1]


def test_full_ids_remove_deleted_and_disabled_but_keep_enabled_missing_build(state):
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2, 3, 4]")
    for sid in (1, 2, 3, 4):
        state.cache.set(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=sid), json.dumps(strategy(sid)))
    state.model_filter.return_value.values_list.return_value = [4]
    Manager.refresh_strategy_ids([state.current])
    state.model_filter.assert_called_once_with(id__in={2, 3, 4}, is_enabled=True)
    assert set(Manager.get_strategy_ids()) == {1, 4}
    assert not Manager.get_strategy_by_id(2)
    assert not Manager.get_strategy_by_id(3)
    assert Manager.get_strategy_by_id(4)


def test_full_ids_database_failure_does_not_publish_or_delete(state):
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    key = Manager.CACHE_KEY_TEMPLATE.format(strategy_id=2)
    state.cache.set(key, json.dumps(strategy(2)))
    state.model_filter.side_effect = RuntimeError("database unavailable")
    with pytest.raises(RuntimeError, match="database unavailable"):
        Manager.refresh_strategy_ids([state.current])
    assert json.loads(state.cache.get(Manager.IDS_CACHE_KEY)) == [1, 2]
    assert state.cache.exists(key)


@pytest.mark.parametrize("deleted", [None, [6]])
def test_batch_detail_read_preserves_missing_null_and_key_identity(state, deleted):
    state.cache.set(Manager.IDS_CACHE_KEY, json.dumps(list(range(1, 9))))
    details = {
        2: json.dumps({"id": 2, "bk_biz_id": 9}),
        4: "null",
        5: "{}",
        6: json.dumps({"id": 6, "bk_biz_id": 2}),
        7: json.dumps({"id": 99, "bk_biz_id": 9}),
        8: "",
    }
    for sid, raw in details.items():
        state.cache.set(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=sid), raw)
    state.model_filter.return_value.values_list.return_value = [3, 4, 5, 8]
    Manager.refresh_strategy_ids([state.current], to_be_deleted_strategy_ids=deleted)
    assert set(Manager.get_strategy_ids()) == {1, 3, 4, 5, 8}
    for sid in [2, 6, 7]:
        assert not state.cache.exists(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=sid))
    for sid in [4, 5, 8]:
        assert state.cache.exists(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=sid))


def test_missing_details_use_bounded_mget_without_individual_get(state, monkeypatch):
    old_ids = set(range(1, 1003))
    state.cache.set(Manager.IDS_CACHE_KEY, json.dumps(list(old_ids)))
    for sid in old_ids:
        state.cache.set(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=sid), json.dumps({"id": sid, "bk_biz_id": 2}))
    mget = Mock(wraps=state.cache.mget)
    get = Mock(wraps=state.cache.get)
    monkeypatch.setattr(state.cache, "mget", mget)
    monkeypatch.setattr(state.cache, "get", get)
    Manager.refresh_strategy_ids([state.current], to_be_deleted_strategy_ids=[])
    assert [len(call.args[0]) for call in mget.call_args_list] == [1000, 1]
    expected_keys = {Manager.CACHE_KEY_TEMPLATE.format(strategy_id=sid) for sid in old_ids - {1}}
    assert {key for call in mget.call_args_list for key in call.args[0]} == expected_keys
    assert all(call.args[0] not in expected_keys for call in get.call_args_list)
    assert set(Manager.get_strategy_ids()) == old_ids


def test_empty_missing_set_does_not_read_details(state, monkeypatch):
    state.cache.set(Manager.IDS_CACHE_KEY, "[1]")
    mget = Mock(wraps=state.cache.mget)
    monkeypatch.setattr(state.cache, "mget", mget)
    Manager.refresh_strategy_ids([state.current], to_be_deleted_strategy_ids=[])
    mget.assert_not_called()
    assert Manager.get_strategy_ids() == [1]


def test_non_string_detail_uses_mget_missing_value_semantics(state):
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    detail_key = Manager.CACHE_KEY_TEMPLATE.format(strategy_id=2)
    state.cache.hset(detail_key, mapping={"unexpected": "hash"})
    Manager.refresh_strategy_ids([state.current], to_be_deleted_strategy_ids=[])
    assert set(Manager.get_strategy_ids()) == {1, 2}
    assert state.cache.type(detail_key) in ("hash", b"hash")


@pytest.mark.parametrize("failure_batch", [1, 2])
def test_mget_failure_keeps_ids_and_details_unchanged(state, monkeypatch, failure_batch):
    state.cache.set(Manager.IDS_CACHE_KEY, json.dumps(list(range(1, 1003))))
    real_mget = state.cache.mget
    calls = []

    def read(keys):
        calls.append(keys)
        if len(calls) == failure_batch:
            raise RuntimeError("read failed")
        return real_mget(keys)

    monkeypatch.setattr(state.cache, "mget", read)
    publish = Mock(wraps=state.cache.set)
    delete = Mock(wraps=state.cache.delete)
    monkeypatch.setattr(state.cache, "set", publish)
    monkeypatch.setattr(state.cache, "delete", delete)
    with pytest.raises(RuntimeError, match="read failed"):
        Manager.refresh_strategy_ids([state.current], to_be_deleted_strategy_ids=[2])
    publish.assert_not_called()
    delete.assert_not_called()
    assert len(calls) == failure_batch


@pytest.mark.parametrize("raw, exception", [("invalid", json.JSONDecodeError), ('{"id": 2}', KeyError)])
def test_invalid_cached_detail_keeps_ids_and_details_unchanged(state, monkeypatch, raw, exception):
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    detail_key = Manager.CACHE_KEY_TEMPLATE.format(strategy_id=2)
    state.cache.set(detail_key, raw)
    publish = Mock(wraps=state.cache.set)
    delete = Mock(wraps=state.cache.delete)
    monkeypatch.setattr(state.cache, "set", publish)
    monkeypatch.setattr(state.cache, "delete", delete)
    with pytest.raises(exception):
        Manager.refresh_strategy_ids([state.current], to_be_deleted_strategy_ids=[])
    publish.assert_not_called()
    delete.assert_not_called()
    assert Manager.get_strategy_ids() == [1, 2]
    assert state.cache.get(detail_key) in (raw, raw.encode())


def test_disabled_bkms_scope_reads_fresh_spaces_and_uses_negative_ids(state):
    state.spaces.return_value = [
        {"id": 101, "space_type_id": "bkci", "space_id": "bkms-disabled", "status": "disabled"},
        {"id": 102, "space_type_id": "bkci", "space_id": "bkms-active", "status": "normal"},
        {"id": 103, "space_type_id": "bkci", "space_id": "other-project", "status": "disabled"},
        {"id": 104, "space_type_id": "bkcc", "space_id": "bkms-other-type", "status": "disabled"},
        {"id": 105, "space_type_id": "bkci", "space_id": "BKMS-uppercase", "status": "disabled"},
    ]
    assert Manager.get_disabled_bkms_biz_ids() == {-101}
    module.Space.objects.filter.assert_called_once_with(
        space_type_id="bkci", space_id__icontains="bkms-", status="disabled"
    )
    state.spaces.assert_called_once_with("id", "bk_tenant_id", "space_type_id", "space_id", "status")


def test_disabled_bkms_scope_requires_tenant_prefix_in_multi_tenant_mode(state, settings):
    settings.ENABLE_MULTI_TENANT_MODE = True
    state.spaces.return_value = [
        {
            "id": 101,
            "bk_tenant_id": "system",
            "space_type_id": "bkci",
            "space_id": "system-bkms-a",
            "status": "disabled",
        },
        {
            "id": 102,
            "bk_tenant_id": "system",
            "space_type_id": "bkci",
            "space_id": "bkms-unprefixed",
            "status": "disabled",
        },
        {
            "id": 103,
            "bk_tenant_id": "other",
            "space_type_id": "bkci",
            "space_id": "system-bkms-b",
            "status": "disabled",
        },
    ]
    assert Manager.get_disabled_bkms_biz_ids() == {-101}


def test_get_strategies_map_excludes_only_disabled_bkms_and_restores_on_enable(state, monkeypatch):
    disabled = {"id": 101, "space_type_id": "bkci", "space_id": "bkms-disabled", "status": "disabled"}
    state.spaces.return_value = [disabled]
    configs = [strategy(1, biz=-101), strategy(2, biz=-102), strategy(3, biz=2)]
    reader = Mock(return_value={"data": configs})
    monkeypatch.setattr(module, "list_strategy", reader)
    monkeypatch.setattr(Manager, "handle_strategy", lambda config: True)
    assert set(Manager.get_strategies_map()) == {2, 3}
    disabled["status"] = "normal"
    assert set(Manager.get_strategies_map()) == {1, 2, 3}
    assert all(config["is_enabled"] for config in configs)


def test_full_refresh_removes_disabled_bkms_from_all_indexes_and_restores(state, monkeypatch):
    disabled = {"id": 101, "space_type_id": "bkci", "space_id": "bkms-disabled", "status": "disabled"}
    state.spaces.return_value = [disabled]
    monkeypatch.setattr(module.BusinessManager, "keys", lambda: [-101, 2])
    state.histories.clear()
    configs = [
        strategy(1, biz=-101, group="bkms", sdk=True, nodata=True),
        strategy(2, biz=2, group="healthy"),
        strategy(3, biz=-101, group="gse"),
        strategy(4, biz=-101, group="fta"),
    ]
    configs[0]["items"][0]["query_configs"][0].update(agg_method="REAL_TIME", result_table_id="custom.fixture")
    configs[2]["items"][0]["query_configs"][0].update(data_type_label="event")
    configs[3]["items"][0]["query_configs"][0].update(
        data_source_label="bk_fta", data_type_label="alert", alert_name="fixture"
    )
    monkeypatch.setattr(module, "list_strategy", Mock(return_value={"data": configs}))
    monkeypatch.setattr(Manager, "handle_strategy", lambda config: True)
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2, 3, 4]")
    state.model_filter.return_value.values_list.return_value = [1, 2, 3, 4]
    for config in configs:
        state.cache.set(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=config["id"]), json.dumps(config))
    put_group(state, "bkms", [1], biz=-101)
    put_group(state, "healthy", [2])
    for refresh in [
        Manager.refresh_real_time_strategy_ids,
        Manager.refresh_gse_alarm_strategy_ids,
        Manager.refresh_fta_alert_strategy_ids,
        Manager.refresh_nodata_strategy_ids,
        Manager.refresh_aiops_sdk_strategy_ids,
    ]:
        refresh(configs)
    assert Manager.get_real_time_data_strategy_ids()["custom.fixture"]["-101"] == [1]
    assert Manager.get_gse_alarm_strategy_ids()["-101"] == [3]
    assert Manager.get_fta_alert_strategy_ids(alert_name="fixture") == {"-101": [4]}

    Manager.refresh()
    assert Manager.get_strategy_ids() == [2]
    assert not Manager.get_strategy_by_id(1)
    assert Manager.get_strategy_by_id(2)
    assert not state.cache.hexists(Manager.STRATEGY_GROUP_CACHE_KEY, "bkms")
    assert Manager.get_real_time_data_strategy_ids() == {}
    assert Manager.get_gse_alarm_strategy_ids() == {}
    assert Manager.get_fta_alert_strategy_ids(alert_name="fixture") == {}
    assert Manager.get_nodata_strategy_ids() == []
    assert Manager.get_aiops_sdk_strategy_ids() == []

    disabled["status"] = "normal"
    Manager.refresh()
    assert set(Manager.get_strategy_ids()) == {1, 2, 3, 4}
    assert Manager.get_strategy_by_id(1)
    assert state.cache.hexists(Manager.STRATEGY_GROUP_CACHE_KEY, "bkms")
    assert Manager.get_nodata_strategy_ids() == [1]
    assert Manager.get_aiops_sdk_strategy_ids() == [1]
    assert Manager.get_real_time_data_strategy_ids()["custom.fixture"]["-101"] == [1]
    assert Manager.get_gse_alarm_strategy_ids()["-101"] == [3]
    assert Manager.get_fta_alert_strategy_ids(alert_name="fixture")["-101"] == [4]


def test_space_status_without_strategy_history_waits_for_full_refresh(state):
    state.histories.clear()
    state.cache.set(Manager.IDS_CACHE_KEY, "[1]")
    state.cache.set(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=1), json.dumps(state.current))
    Manager.smart_refresh()
    state.spaces.assert_not_called()
    assert Manager.get_strategy_ids() == [1]


def test_disabled_bkms_id_is_removed_even_when_cached_detail_is_missing(state):
    state.spaces.return_value = [
        {"id": 101, "space_type_id": "bkci", "space_id": "bkms-disabled", "status": "disabled"}
    ]
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    state.model_filter.return_value.values_list.return_value = [2]
    Manager.refresh_strategy_ids([])
    state.model_filter.return_value.exclude.assert_called_once_with(bk_biz_id__in={-101})
    assert Manager.get_strategy_ids() == [2]


# 停用、删除的策略写在策略ID列表同前缀下的 departed_strategies（hash，field 为策略号），执行端据此不等缺席宽限
DEPARTED_KEY = Manager.IDS_CACHE_KEY[: -len(".strategy_ids")] + ".departed_strategies"
DAY = 86400


def alarmd_decodes(field, raw):
    """按告警执行端的读法解一条标记：策略号是规范十进制正整数；值是 JSON 对象，version 为 1，
    state 为 disabled 或 deleted，record_revision 为非负整数，departed_at 为正整数，bk_tenant_id 非空，
    changed_at 有就必须是正整数（没有时执行端不认它提前移除）；缺一个、类型不对（布尔、小数都不算整数）就跳过这条。"""
    if not field.isdigit() or field != str(int(field)) or int(field) == 0:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None

    def integer(name):
        number = value.get(name)
        return number if isinstance(number, int) and not isinstance(number, bool) else None

    if not isinstance(value, dict) or integer("version") != 1 or value.get("state") not in ("disabled", "deleted"):
        return None
    revision, departed_at, tenant = integer("record_revision"), integer("departed_at"), value.get("bk_tenant_id")
    if revision is None or revision < 0 or departed_at is None or departed_at <= 0:
        return None
    if not isinstance(tenant, str) or not tenant:
        return None
    if "changed_at" in value and (integer("changed_at") is None or integer("changed_at") <= 0):
        return None
    return value


def marks(state):
    return {int(field): json.loads(raw) for field, raw in state.cache.hgetall(DEPARTED_KEY).items()}


def put_mark(state, strategy_id, departed_at, state_name="disabled", revision=1):
    value = {
        "bk_tenant_id": "system",
        "departed_at": departed_at,
        "record_revision": revision,
        "state": state_name,
        "version": 1,
    }
    state.cache.hset(DEPARTED_KEY, str(strategy_id), json.dumps(value))


def history(strategy_id, operate, history_id, at, content):
    return SimpleNamespace(
        id=history_id,
        operate=operate,
        strategy_id=strategy_id,
        content=content,
        create_time=datetime.fromtimestamp(at),
    )


def departing(state, operate="update", history_id=41, tenant="system"):
    """策略 1 在本轮停用（或删除），策略 2 照常在列表里；数据库确认 1 已不启用。"""
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    detail = dict(state.current)
    if tenant:
        detail["bk_tenant_id"] = tenant
    state.cache.set(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=1), json.dumps(detail))
    state.cache.set(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=2), json.dumps(strategy(2)))
    content = {} if operate == "delete" else {**state.current, "is_enabled": False}
    state.histories[:] = [history(1, operate, history_id, 990, content)]
    state.model_filter.return_value.values_list.return_value = []
    state.get_strategies.return_value = [strategy(2)]


@pytest.mark.parametrize("operate, expected_state", [("update", "disabled"), ("delete", "deleted")])
def test_departure_is_marked_with_the_contract_value(state, operate, expected_state):
    departing(state, operate=operate)
    state.clock[0] = 1000.4
    Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [2]
    raw = state.cache.hgetall(DEPARTED_KEY)
    assert set(raw) == {"1"}
    assert json.loads(raw["1"]) == {
        "bk_tenant_id": "system",
        # 那笔停用或删除写进历史的时刻：执行端拿它和最后一次列出该策略那一版的 update_time 比
        "changed_at": 990,
        # 不早于写入的那一刻：执行端拿它和最后一次在列表里读到该策略的时刻比
        "departed_at": 1001,
        "record_revision": 41,
        "state": expected_state,
        "version": 1,
    }
    assert alarmd_decodes("1", raw["1"])
    assert state.cache.ttl(DEPARTED_KEY) > 0


def test_departed_at_is_not_earlier_than_the_round_that_removed_it(state, monkeypatch):
    # 执行端拿 departed_at 和「最后一次在列表里读到该策略那一轮」的 last_updated 比，后者是那一轮的 int(开始时刻)；
    # 所以取本进程这一轮的时刻（不早于本轮开始），不取历史或数据库里的变更时间
    departing(state)
    state.histories[0].create_time = datetime.fromtimestamp(5000)
    ticks = iter([1000.7 + 0.1 * tick for tick in range(1000)])
    monkeypatch.setattr(module.time, "time", lambda: next(ticks))
    Manager.smart_refresh()
    departed_at = marks(state)[1]["departed_at"]
    last_updated = int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY))
    assert last_updated == 1000
    assert last_updated <= departed_at < last_updated + 60


def test_mark_and_ids_are_written_together_or_not_at_all(state, monkeypatch):
    # 列表和标记在同一个脚本里写：脚本没执行成，两样都不变，这一轮也不算完成
    departing(state)

    def publish_fails(cls, script, keys, args):
        if script == Manager.PUBLISH_SCRIPT:
            raise redis.ConnectionError("write failed")
        return run_script(state.cache, script, keys, args)

    monkeypatch.setattr(Manager, "_eval", classmethod(publish_fails))
    Manager.smart_refresh()
    assert json.loads(state.cache.get(Manager.IDS_CACHE_KEY)) == [1, 2]
    assert not state.cache.exists(DEPARTED_KEY)
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900
    assert not state.cache.exists(Manager.REFRESHED_AT_CACHE_KEY)


def test_mark_is_removed_when_the_strategy_is_published_again(state):
    departing(state, history_id=41)
    Manager.smart_refresh()
    assert marks(state)[1]["record_revision"] == 41

    state.clock[0] = 1060
    state.histories[:] = [history(1, "update", 42, 1030, dict(state.current))]
    state.model_filter.return_value.values_list.return_value = [1]
    state.get_strategies.return_value = [state.current, strategy(2)]
    Manager.smart_refresh()
    assert set(Manager.get_strategy_ids()) == {1, 2}
    assert marks(state) == {}

    # 再次停用写的是之后那一笔历史，修订号变大，执行端不会把它当成上一条
    state.clock[0] = 1120
    departing(state, history_id=57)
    Manager.smart_refresh()
    assert marks(state)[1]["record_revision"] == 57


def test_a_listed_strategy_never_keeps_a_mark(state):
    # 并发的全量刷新可能把刚标记的策略又写回列表；只要它在列表里，标记就要去掉
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    put_mark(state, 2, 950)
    Manager.smart_refresh()
    assert set(Manager.get_strategy_ids()) == {1, 2}
    assert 2 not in marks(state)


def test_disable_and_enable_in_one_round_leave_no_mark(state):
    state.cache.set(Manager.IDS_CACHE_KEY, "[1]")
    state.cache.set(
        Manager.CACHE_KEY_TEMPLATE.format(strategy_id=1), json.dumps({**state.current, "bk_tenant_id": "system"})
    )
    state.histories[:] = [
        history(1, "update", 41, 950, {**state.current, "is_enabled": False}),
        history(1, "update", 42, 960, dict(state.current)),
    ]
    Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [1]
    assert marks(state) == {}


def test_strategy_dropped_for_a_missing_business_gets_no_mark(state, monkeypatch):
    # 业务暂时读不到时策略会被移出列表又加回（已知的抖动），这条路不写标记，执行端照旧走缺席宽限
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    state.cache.set(
        Manager.CACHE_KEY_TEMPLATE.format(strategy_id=2), json.dumps({**strategy(2, biz=3), "bk_tenant_id": "system"})
    )
    monkeypatch.setattr(module.BusinessManager, "keys", lambda: [2])
    Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [1]
    assert marks(state) == {}


def test_departure_without_a_cached_tenant_takes_the_tenant_of_its_business(state, monkeypatch):
    monkeypatch.setattr(module, "bk_biz_id_to_bk_tenant_id", lambda bk_biz_id: f"tenant-of-{bk_biz_id}")
    departing(state, tenant=None)
    Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [2]
    assert marks(state)[1]["bk_tenant_id"] == "tenant-of-2"


def test_a_deletion_whose_detail_a_full_refresh_removed_takes_the_business_of_its_group(state, monkeypatch):
    # 全量刷新先删了详情，删除的历史里也没有内容：业务从它还在的查询分组里取
    monkeypatch.setattr(module, "bk_biz_id_to_bk_tenant_id", lambda bk_biz_id: f"tenant-of-{bk_biz_id}")
    departing(state, operate="delete")
    state.cache.delete(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=1))
    put_group(state, "old", [1], biz=3)
    Manager.smart_refresh()
    assert marks(state)[1]["bk_tenant_id"] == "tenant-of-3"
    assert marks(state)[1]["state"] == "deleted"


def test_departure_whose_tenant_cannot_be_told_is_not_marked(state, monkeypatch):
    def unknown(bk_biz_id):
        raise ValueError(f"convert bk_biz_id to bk_tenant_id failed, bk_biz_id: {bk_biz_id}")

    monkeypatch.setattr(module, "bk_biz_id_to_bk_tenant_id", unknown)
    departing(state, tenant=None)
    Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [2]
    assert marks(state) == {}


def test_a_round_that_read_a_disable_does_not_undo_a_later_publication(state):
    # 四步：A 查库确认策略 1 已停用；用户重新启用；B 读到最新状态，把 1 发布回列表并删掉标记；A 恢复执行。
    # A 不能再把 1 移出列表、写一条比 B 的发布还新的标记，也不能推进游标或删详情
    departing(state)
    put_mark(state, 1, 900)

    def republished_meanwhile(_bk_biz_ids):
        Manager.refresh_strategy_ids([state.current, strategy(2)], to_be_deleted_strategy_ids=[])
        return [strategy(2)]

    state.get_strategies.side_effect = republished_meanwhile
    Manager.smart_refresh()

    assert set(Manager.get_strategy_ids()) == {1, 2}
    assert marks(state) == {}
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900
    assert state.cache.exists(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=1))

    # 下一轮从同一个窗口重做：历史里停用之后还有启用，数据库确认启用，策略留在列表里
    state.clock[0] = 1060
    state.histories[:] = [
        history(1, "update", 41, 990, {**state.current, "is_enabled": False}),
        history(1, "update", 42, 1000, dict(state.current)),
    ]
    state.model_filter.return_value.values_list.return_value = [1]
    state.get_strategies.side_effect = None
    state.get_strategies.return_value = [state.current, strategy(2)]
    Manager.smart_refresh()
    assert set(Manager.get_strategy_ids()) == {1, 2}
    assert marks(state) == {}
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1060


def test_a_round_overtaken_by_a_publication_writes_no_group_or_index(state, monkeypatch):
    departing(state)
    put_group(state, "new", [1, 2])
    refresh_strategy = Mock(side_effect=AssertionError("a dropped round must not write groups or details"))
    monkeypatch.setattr(Manager, "refresh_strategy", refresh_strategy)

    def republished_meanwhile(_bk_biz_ids):
        Manager.refresh_strategy_ids([state.current, strategy(2), strategy(3)], to_be_deleted_strategy_ids=[])
        return [strategy(2)]

    state.get_strategies.side_effect = republished_meanwhile
    Manager.smart_refresh()
    assert set(Manager.get_strategy_ids()) == {1, 2, 3}
    refresh_strategy.assert_not_called()
    module.sync_aiops_strategy_signal.assert_not_called()
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900
    assert not state.cache.exists(Manager.REFRESHED_AT_CACHE_KEY)


def test_a_round_whose_departure_is_enabled_again_before_the_write_is_dropped(state):
    # 查库确认停用之后、写入之前，用户又启用了它（没有别的刷新发布）：写标记之前再查一次库，本轮不移除、不标记
    departing(state)

    def enabled_again_meanwhile(_bk_biz_ids):
        state.model_filter.return_value.values_list.return_value = [1]
        return [strategy(2)]

    state.get_strategies.side_effect = enabled_again_meanwhile
    Manager.smart_refresh()
    assert set(Manager.get_strategy_ids()) == {1, 2}
    assert marks(state) == {}
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900
    assert state.cache.exists(Manager.CACHE_KEY_TEMPLATE.format(strategy_id=1))
    assert not state.cache.exists(Manager.REFRESHED_AT_CACHE_KEY)


def test_a_full_refresh_overtaken_by_a_publication_publishes_on_the_latest_list(state, monkeypatch):
    # 全量读库期间增量刷新发布了一次：全量按最新列表重算、核对数据库后再写，不因为同一分钟的增量就跳过整轮
    state.histories.clear()
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    put_mark(state, 1, 900)
    state.model_filter.return_value.values_list.return_value = [2, 3]

    def snapshot(bk_biz_ids=None):
        Manager.refresh_strategy_ids([state.current, strategy(2), strategy(3)], to_be_deleted_strategy_ids=[])
        return {1: state.current}

    monkeypatch.setattr(Manager, "get_strategies_map", snapshot)
    Manager.refresh()
    assert set(Manager.get_strategy_ids()) == {1, 2, 3}
    assert marks(state) == {}
    assert int(state.cache.get(Manager.PUBLICATION_GENERATION_CACHE_KEY)) == 2


def test_a_full_refresh_overtaken_on_every_attempt_skips_only_the_ids_and_marks(state, monkeypatch):
    # 几次都被抢先才放弃列表和标记这一笔；只有全量会整份重写的索引照常写
    state.histories.clear()
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    put_mark(state, 1, 900)
    publish = Mock(return_value=False)
    monkeypatch.setattr(Manager, "publish_strategy_ids", publish)

    def snapshot(bk_biz_ids=None):
        return {1: state.current}

    monkeypatch.setattr(Manager, "get_strategies_map", snapshot)
    rewritten = {}
    for name in (
        "refresh_strategy",
        "refresh_real_time_strategy_ids",
        "refresh_gse_alarm_strategy_ids",
        "refresh_fta_alert_strategy_ids",
        "refresh_bk_biz_ids",
    ):
        rewritten[name] = Mock(__name__=name)
        monkeypatch.setattr(Manager, name, rewritten[name])
    Manager.refresh()
    assert json.loads(state.cache.get(Manager.IDS_CACHE_KEY)) == [1, 2]
    assert 1 in marks(state)
    assert publish.call_count == Manager.FULL_PUBLICATION_ATTEMPTS
    for name, processor in rewritten.items():
        assert processor.call_count == 1, name


def test_a_full_refresh_overtaken_between_its_read_and_its_write_tries_again(state, monkeypatch):
    # 全量每次尝试先读代号；在它读完、写入之前别的刷新发布了一次：按最新列表重算再写，两边的变化都留下
    state.histories.clear()
    state.cache.set(Manager.IDS_CACHE_KEY, "[1]")
    monkeypatch.setattr(Manager, "get_strategies_map", lambda bk_biz_ids=None: {1: state.current, 2: strategy(2)})
    state.model_filter.return_value.values_list.return_value = [2, 3]
    publish = Manager.publish_strategy_ids
    attempts = []

    def overtaken_once(generation, strategy_ids, dropped_marks, new_marks):
        attempts.append(set(strategy_ids))
        if len(attempts) == 1:
            Manager.refresh_strategy_ids([state.current, strategy(3)], to_be_deleted_strategy_ids=[])
        return publish(generation, strategy_ids, dropped_marks, new_marks)

    monkeypatch.setattr(Manager, "publish_strategy_ids", overtaken_once)
    Manager.refresh()
    assert set(Manager.get_strategy_ids()) == {1, 2, 3}
    assert attempts == [{1, 2}, {1, 3}, {1, 2, 3}]


@pytest.mark.parametrize("still_enabled, listed", [([2], {1, 2}), ([], {1})])
def test_a_full_refresh_adds_back_only_what_is_still_enabled(state, monkeypatch, still_enabled, listed):
    # 快照读库在前：列表里没有、快照里有的策略，加回之前再查一次库，期间被停用的不加回
    state.histories.clear()
    state.cache.set(Manager.IDS_CACHE_KEY, "[1]")
    monkeypatch.setattr(Manager, "get_strategies_map", lambda bk_biz_ids=None: {1: state.current, 2: strategy(2)})
    state.model_filter.return_value.values_list.return_value = still_enabled
    Manager.refresh()
    assert set(Manager.get_strategy_ids()) == listed


def test_a_full_refresh_not_overtaken_publishes_ids_and_drops_listed_marks(state, monkeypatch):
    state.histories.clear()
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    put_mark(state, 1, 900)
    monkeypatch.setattr(Manager, "get_strategies_map", lambda bk_biz_ids=None: {1: state.current})
    state.model_filter.return_value.values_list.return_value = [2]
    Manager.refresh()
    assert set(Manager.get_strategy_ids()) == {1, 2}
    assert marks(state) == {}


def test_full_refresh_drops_old_and_unreadable_marks_with_hscan(state, monkeypatch):
    now = 1000
    state.cache.set(Manager.IDS_CACHE_KEY, "[1]")
    put_mark(state, 1, now - DAY)  # 在列表里：去掉
    put_mark(state, 5, now - 8 * DAY)  # 过了 7 天：去掉
    put_mark(state, 6, now - 6 * DAY)  # 7 天内、不在列表：保留
    state.cache.hset(DEPARTED_KEY, "7", "not json")  # 解不开：去掉
    # 执行端整读这张表时超过上限就判为读不了，所以这里逐段扫，不整读
    monkeypatch.setattr(state.cache, "hgetall", Mock(side_effect=AssertionError("whole-hash read")))
    monkeypatch.setattr(state.cache, "hkeys", Mock(side_effect=AssertionError("whole-hash read")))
    Manager.refresh_strategy_ids([state.current])
    assert set(state.cache.hscan(DEPARTED_KEY, count=100)[1]) == {"6"}


def test_expired_marks_are_dropped_even_when_the_publication_loses(state, monkeypatch):
    # 清理过期标记和发布列表解耦：本轮被抢先、什么都没发布，过期标记照样清掉，标记表不会因此一直长
    departing(state)
    put_mark(state, 5, 1000 - 8 * DAY)
    put_mark(state, 6, 1000 - DAY)
    monkeypatch.setattr(Manager, "publish_strategy_ids", Mock(return_value=False))
    Manager.smart_refresh()
    assert set(marks(state)) == {6}
    assert json.loads(state.cache.get(Manager.IDS_CACHE_KEY)) == [1, 2]


def test_an_expired_mark_rewritten_after_it_was_read_is_kept(state, monkeypatch):
    # 读到过期值之后，别的刷新又给这个策略写了新标记：只删值没变的，新标记留下
    state.cache.set(Manager.IDS_CACHE_KEY, "[1]")
    put_mark(state, 5, 1000 - 8 * DAY)
    stale = state.cache.hget(DEPARTED_KEY, "5")
    put_mark(state, 5, 1000, revision=9)
    monkeypatch.setattr(Manager, "get_departed_marks", classmethod(lambda cls: {"5": stale}))
    Manager.refresh_strategy_ids([state.current])
    assert marks(state)[5]["record_revision"] == 9


@pytest.mark.parametrize(
    "refusal",
    [
        "ERR unknown command `eval`, with args beginning with: ",
        "NOPERM this user has no permissions to run the 'eval' command",
        "CROSSSLOT Keys in request don't hash to the same slot",
    ],
)
def test_where_scripts_cannot_run_ids_are_published_as_before_and_no_mark_or_refresh_time_is_written(
    state, monkeypatch, caplog, refusal
):
    # 部署的 Redis 跑不了脚本（不认 EVAL、无权限、按槽分片）：退回改动前的写法，列表照常发布、列表里的标记照常删；
    # 不写新标记，也删掉完成时刻，残留的标记不会再被读方当真；每次都计数、告警
    def no_scripts(cls, script, keys, args):
        raise BaseParser.parse_error(refusal)

    fallback = Mock()
    monkeypatch.setattr(module.metrics, "ALARM_CACHE_STRATEGY_PUBLICATION_FALLBACK_COUNT", fallback)
    monkeypatch.setattr(Manager, "_eval", classmethod(no_scripts))
    departing(state)
    put_mark(state, 2, 950)
    put_mark(state, 5, 1000 - 8 * DAY)
    state.cache.set(Manager.REFRESHED_AT_CACHE_KEY, 940)
    with caplog.at_level("WARNING", logger="cache"):
        Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [2]
    assert marks(state) == {}
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1000
    assert not state.cache.exists(Manager.REFRESHED_AT_CACHE_KEY)
    assert "reason=SCRIPTS_UNSUPPORTED, step=publish_strategy_ids" in caplog.text
    fallback.labels.assert_any_call(step="publish_strategy_ids")

    # 安静轮也不写完成时刻，旧值照样删掉
    state.histories.clear()
    state.clock[0] = 1060
    state.cache.set(Manager.REFRESHED_AT_CACHE_KEY, 1000)
    Manager.smart_refresh()
    assert not state.cache.exists(Manager.REFRESHED_AT_CACHE_KEY)


def test_a_fallback_publication_drops_the_refresh_time_even_if_the_round_then_fails(state, monkeypatch):
    def no_scripts(cls, script, keys, args):
        raise BaseParser.parse_error("ERR unknown command `eval`, with args beginning with: ")

    monkeypatch.setattr(Manager, "_eval", classmethod(no_scripts))
    monkeypatch.setattr(Manager, "refresh_strategy", Mock(side_effect=RuntimeError("publication of groups failed")))
    departing(state)
    state.cache.set(Manager.REFRESHED_AT_CACHE_KEY, 940)
    Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [2]
    assert not state.cache.exists(Manager.REFRESHED_AT_CACHE_KEY)


@pytest.mark.parametrize(
    "refusal",
    [
        "OOM command not allowed when used memory > 'maxmemory'.",
        "READONLY You can't write against a read only replica.",
        "ERR Error running script (call to f_0123): @user_script:9: @user_script: 9: "
        "-OOM command not allowed when used memory > 'maxmemory'.",
        "ERR Error running script (call to f_0123): @user_script:2: @user_script: 2: "
        "This Redis command is not allowed from scripts",
    ],
)
def test_a_full_memory_fails_the_round_and_is_not_taken_for_missing_scripts(state, monkeypatch, refusal):
    # 内存满、脚本运行出错是这一次的问题：本轮失败、不推进游标，进程不记成「跑不了脚本」，下一轮照常走脚本
    full = [True]

    def out_of_memory(cls, script, keys, args):
        if script == Manager.PUBLISH_SCRIPT and full[0]:
            raise BaseParser.parse_error(refusal)
        return run_script(state.cache, script, keys, args)

    monkeypatch.setattr(Manager, "_eval", classmethod(out_of_memory))
    departing(state)
    Manager.smart_refresh()
    assert json.loads(state.cache.get(Manager.IDS_CACHE_KEY)) == [1, 2]
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900
    assert Manager._scripts_supported is True

    full[0] = False
    state.clock[0] = 1060
    Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [2]
    assert 1 in marks(state)


def test_keys_a_script_reads_on_another_node_send_publication_to_the_fallback(state, monkeypatch):
    # 按首键路由脚本的代理：脚本里读到的三个键和直接读到的对不上（这里脚本里读不到列表），就走退路，并计一次转入
    changes = Mock()
    monkeypatch.setattr(module.metrics, "ALARM_CACHE_STRATEGY_SCRIPTS_SUPPORT_CHANGE_COUNT", changes)

    def first_key_routed(cls, script, keys, args):
        if script == Manager.PROBE_SCRIPT:
            return [state.cache.get(keys[0]) or "", "", "0"]
        return run_script(state.cache, script, keys, args)

    monkeypatch.setattr(Manager, "_eval", classmethod(first_key_routed))
    departing(state)
    Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [2]
    assert marks(state) == {}
    assert Manager._scripts_supported is False
    changes.labels.assert_called_once_with(state="unsupported", reason="KEYS_ON_DIFFERENT_NODES")


def test_a_list_not_read_back_after_the_script_drops_the_round_and_turns_to_the_fallback(state, monkeypatch):
    # 三个键都还不存在时探测比不出来；脚本把列表写到了别的节点，脚本外读回来不对：本轮放弃，不重写，下一轮走退路
    def misrouted(cls, script, keys, args):
        if script == Manager.PUBLISH_SCRIPT:
            run_script(state.cache, script, [keys[0], "elsewhere." + keys[1], keys[2]], args)
            return 1
        return run_script(state.cache, script, keys, args)

    monkeypatch.setattr(Manager, "_eval", classmethod(misrouted))
    departing(state)
    Manager.smart_refresh()
    assert json.loads(state.cache.get(Manager.IDS_CACHE_KEY)) == [1, 2]
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900
    assert Manager._scripts_supported is False

    state.clock[0] = 1060
    Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [2]
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1060


def test_a_publication_after_ours_is_not_taken_for_a_list_on_another_node(state, monkeypatch):
    # 我们的脚本发布之后、读回之前别的进程又发布了一次：代号已经超过期望值加一，列表不是我们的，这不算写错节点
    def overtaken_after_us(cls, script, keys, args):
        applied = run_script(state.cache, script, keys, args)
        if script == Manager.PUBLISH_SCRIPT and applied:
            state.cache.set(Manager.IDS_CACHE_KEY, "[2, 9]")
            state.cache.incr(Manager.PUBLICATION_GENERATION_CACHE_KEY)
        return applied

    monkeypatch.setattr(Manager, "_eval", classmethod(overtaken_after_us))
    departing(state)
    Manager.smart_refresh()
    assert Manager._scripts_supported is True
    assert 1 in marks(state)
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1000


def test_each_full_refresh_probes_again_and_recovers_the_scripts(state, monkeypatch):
    # 跑不了脚本不是到进程重启为止：每次全量刷新重探，能跑了就回到比较交换，并计一次恢复
    changes = Mock()
    monkeypatch.setattr(module.metrics, "ALARM_CACHE_STRATEGY_SCRIPTS_SUPPORT_CHANGE_COUNT", changes)
    monkeypatch.setattr(Manager, "_scripts_supported", False)
    monkeypatch.setattr(Manager, "_scripts_last_known", False)
    state.histories.clear()
    state.cache.set(Manager.IDS_CACHE_KEY, "[1]")
    monkeypatch.setattr(Manager, "get_strategies_map", lambda bk_biz_ids=None: {1: state.current})
    Manager.refresh()
    assert Manager._scripts_supported is True
    changes.labels.assert_called_once_with(state="supported", reason="PROBE_PASSED")
    assert int(state.cache.get(Manager.PUBLICATION_GENERATION_CACHE_KEY)) == 1


def test_a_quiet_round_notices_scripts_lost_after_the_probe(state, monkeypatch):
    # 进程里探测过能跑脚本，之后部署换成跑不了的（比如切到按槽分片的代理）：安静轮写完成时刻时发现，删掉旧值、改走退路
    state.histories.clear()
    Manager.smart_refresh()
    assert int(state.cache.get(Manager.REFRESHED_AT_CACHE_KEY)) == 1000
    assert Manager._scripts_supported is True

    def lost(cls, script, keys, args):
        raise BaseParser.parse_error("CROSSSLOT Keys in request don't hash to the same slot")

    monkeypatch.setattr(Manager, "_eval", classmethod(lost))
    state.clock[0] = 1060
    Manager.smart_refresh()
    assert not state.cache.exists(Manager.REFRESHED_AT_CACHE_KEY)
    assert Manager._scripts_supported is False


def test_the_script_probe_runs_once_per_process_and_a_transient_failure_is_not_remembered(state, monkeypatch):
    probes = []
    loading = [True]

    def probing(cls, script, keys, args):
        if script == Manager.PROBE_SCRIPT:
            probes.append(keys)
            if loading[0]:
                raise redis.ResponseError("LOADING Redis is loading the dataset in memory")
        return run_script(state.cache, script, keys, args)

    monkeypatch.setattr(Manager, "_eval", classmethod(probing))
    departing(state)
    Manager.smart_refresh()
    # 瞬时错误：本轮失败，不推进游标，也不记成「跑不了脚本」
    assert json.loads(state.cache.get(Manager.IDS_CACHE_KEY)) == [1, 2]
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900
    assert Manager._scripts_supported is None

    loading[0] = False
    state.clock[0] = 1060
    Manager.smart_refresh()
    state.clock[0] = 1120
    state.histories.clear()
    Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [2]
    assert 1 in marks(state)
    # 探测拿的是发布用到的同一组键，进程里成功一次后不再探测
    assert probes[1:] == [[Manager.PUBLICATION_GENERATION_CACHE_KEY, Manager.IDS_CACHE_KEY, DEPARTED_KEY]]


@pytest.mark.parametrize("failure", [redis.ConnectionError("connection reset"), redis.TimeoutError("timed out")])
def test_a_connection_failure_of_the_script_fails_the_round_instead_of_bypassing_it(state, monkeypatch, failure):
    # 网络抖动不是「不提供 EVAL」：本轮失败，不写、不推进游标、不写完成时刻，下一轮重试
    def flaky(cls, script, keys, args):
        if script == Manager.PUBLISH_SCRIPT:
            raise failure
        return run_script(state.cache, script, keys, args)

    monkeypatch.setattr(Manager, "_eval", classmethod(flaky))
    departing(state)
    Manager.smart_refresh()
    assert json.loads(state.cache.get(Manager.IDS_CACHE_KEY)) == [1, 2]
    assert marks(state) == {}
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900
    assert not state.cache.exists(Manager.REFRESHED_AT_CACHE_KEY)


def test_a_script_error_other_than_a_missing_eval_is_not_taken_for_one(state, monkeypatch):
    def broken_script(cls, script, keys, args):
        raise redis.ResponseError("ERR Error running script")

    monkeypatch.setattr(Manager, "_eval", classmethod(broken_script))
    departing(state)
    Manager.smart_refresh()
    assert json.loads(state.cache.get(Manager.IDS_CACHE_KEY)) == [1, 2]
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900


def test_a_quiet_round_records_that_it_completed(state):
    state.histories.clear()
    state.clock[0] = 1000.6
    Manager.smart_refresh()
    assert int(state.cache.get(Manager.REFRESHED_AT_CACHE_KEY)) == 1000
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900


def test_a_round_that_publishes_records_that_it_completed(state):
    departing(state)
    Manager.smart_refresh()
    assert int(state.cache.get(Manager.REFRESHED_AT_CACHE_KEY)) == 1000


def test_a_round_that_fails_does_not_record_that_it_completed(state):
    departing(state)
    state.get_strategies.side_effect = RuntimeError("read failed")
    Manager.smart_refresh()
    assert not state.cache.exists(Manager.REFRESHED_AT_CACHE_KEY)


def test_full_refresh_writes_no_mark(state):
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    state.cache.set(
        Manager.CACHE_KEY_TEMPLATE.format(strategy_id=2), json.dumps({**strategy(2), "bk_tenant_id": "system"})
    )
    state.model_filter.return_value.values_list.return_value = []
    Manager.refresh_strategy_ids([state.current])
    assert Manager.get_strategy_ids() == [1]
    assert not state.cache.exists(DEPARTED_KEY)


@pytest.mark.parametrize(
    "field, value",
    [
        ("01", {"bk_tenant_id": "system", "departed_at": 1, "record_revision": 1, "state": "disabled", "version": 1}),
        ("1", {"bk_tenant_id": "system", "departed_at": 1, "record_revision": 1, "state": "disabled"}),
        ("1", {"bk_tenant_id": "", "departed_at": 1, "record_revision": 1, "state": "disabled", "version": 1}),
        ("1", {"bk_tenant_id": "system", "departed_at": 1.0, "record_revision": 1, "state": "disabled", "version": 1}),
        ("1", {"bk_tenant_id": "system", "departed_at": 1, "record_revision": True, "state": "disabled", "version": 1}),
        ("1", {"bk_tenant_id": "system", "departed_at": 1, "record_revision": 1, "state": "paused", "version": 1}),
        (
            "1",
            {
                "bk_tenant_id": "system",
                "changed_at": 0,
                "departed_at": 1,
                "record_revision": 1,
                "state": "disabled",
                "version": 1,
            },
        ),
    ],
)
def test_alarmd_reading_skips_marks_off_the_contract(field, value):
    # 对照：这条读法确实会跳过不合合同的值，上面用例里「能解开」才有意义
    assert alarmd_decodes(field, json.dumps(value)) is None


# ---------------------------------------------------------------------------------------------------------------
# 写完成时刻之前复查近期有标记的策略（不写历史的重新启用、启用的事务晚于读到它的那一轮提交、那一轮没构建成）
# ---------------------------------------------------------------------------------------------------------------
def test_departed_at_is_taken_after_the_last_database_check(state):
    # 每次查库耗时 5 秒：departed_at 不能早于写标记之前那次复查结束的时刻，否则复查期间开始的一轮会读不到这条标记
    departing(state)
    checked = []

    def slow_query(*args, **kwargs):
        state.clock[0] += 5
        checked.append(state.clock[0])
        return DEFAULT

    state.model_filter.side_effect = slow_query
    Manager.smart_refresh()
    assert marks(state)[1]["departed_at"] >= checked[-1]


def test_a_quiet_round_without_recent_marks_does_not_query_the_database(state):
    state.histories.clear()
    put_mark(state, 3, 1000 - Manager.DEPARTED_RECHECK_SECONDS - 1)
    Manager.smart_refresh()
    state.model_filter.assert_not_called()
    state.get_strategies.assert_not_called()
    assert int(state.cache.get(Manager.REFRESHED_AT_CACHE_KEY)) == 1000


def test_a_quiet_round_relists_a_recently_marked_strategy_enabled_without_history(state, monkeypatch):
    state.histories.clear()
    state.cache.set(Manager.IDS_CACHE_KEY, "[2]")
    put_mark(state, 1, 990)
    state.strategy_biz[1] = 3
    monkeypatch.setattr(Manager, "get_disabled_bkms_biz_ids", classmethod(lambda cls: {-5}))
    state.get_strategies.return_value = [strategy(1, biz=3)]
    Manager.smart_refresh()
    state.get_strategies.assert_called_once_with({3})
    # 判据与全量加回相同：停用空间里的策略不列回
    state.model_filter.return_value.exclude.assert_any_call(bk_biz_id__in={-5})
    assert set(Manager.get_strategy_ids()) == {1, 2}
    assert marks(state) == {}
    assert int(state.cache.get(Manager.REFRESHED_AT_CACHE_KEY)) == 1000
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1000


def test_a_recently_marked_strategy_not_listed_again_withholds_the_refresh_time(state, monkeypatch, caplog):
    # 本轮历史最后一笔是启用、库里还没启用（事务未提交）：列不回去，不写完成时刻，计数并记原因
    withheld = Mock()
    monkeypatch.setattr(module.metrics, "ALARM_CACHE_STRATEGY_REFRESH_TIME_WITHHELD_COUNT", withheld)
    state.cache.set(Manager.IDS_CACHE_KEY, "[2]")
    put_mark(state, 1, 990)
    state.cache.set(Manager.REFRESHED_AT_CACHE_KEY, 950)
    state.histories[:] = [history(1, "update", 42, 995, dict(state.current))]
    state.model_filter.return_value.values_list.return_value = []
    state.get_strategies.return_value = [strategy(2)]
    with caplog.at_level("WARNING", logger="cache"):
        Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [2]
    assert 1 in marks(state)
    assert int(state.cache.get(Manager.REFRESHED_AT_CACHE_KEY)) == 950
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 1000
    withheld.labels.assert_called_once_with(reason="DEPARTED_STRATEGY_NOT_RELISTED")
    withheld.labels.return_value.inc.assert_called_once_with()
    assert "refresh time withheld, reason=DEPARTED_STRATEGY_NOT_RELISTED, strategies=[1]" in caplog.text


def test_a_recent_disable_after_an_enable_in_the_same_round_does_not_withhold(state):
    # 本轮历史里先启用后停用：最后一笔是停用，照常写新标记和完成时刻
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    state.cache.set(
        Manager.CACHE_KEY_TEMPLATE.format(strategy_id=1), json.dumps({**state.current, "bk_tenant_id": "system"})
    )
    put_mark(state, 1, 950)
    state.histories[:] = [
        history(1, "update", 42, 960, dict(state.current)),
        history(1, "update", 43, 970, {**state.current, "is_enabled": False}),
    ]
    state.model_filter.return_value.values_list.return_value = []
    state.get_strategies.return_value = [strategy(2)]
    Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [2]
    assert marks(state)[1]["record_revision"] == 43
    assert int(state.cache.get(Manager.REFRESHED_AT_CACHE_KEY)) == 1000


def test_a_round_reads_the_generation_before_it_looks_up_recently_marked_strategies(state):
    # 本轮查到 1 又启用了；查完之后它又被停用，另一轮把它留在列表外并写了新标记。本轮按旧结果列回去的写入要被代号拦下
    state.histories.clear()
    state.cache.set(Manager.IDS_CACHE_KEY, "[2]")
    put_mark(state, 1, 990)
    state.model_filter.return_value.values_list.return_value = [1]
    state.get_strategies.return_value = [state.current, strategy(2)]
    lookup = state.model_filter.return_value.values_list.side_effect
    newer = Manager.encode_departed_mark("disabled", 77, 1001, "system", 1000)

    def disabled_again_after_the_lookup(*fields, **kwargs):
        rows = lookup(*fields, **kwargs)
        if fields == ("id", "bk_biz_id"):
            assert Manager.publish_strategy_ids(Manager.read_publication_generation(), {2}, [], {"1": newer})
        return rows

    state.model_filter.return_value.values_list.side_effect = disabled_again_after_the_lookup
    Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [2]
    assert marks(state)[1]["record_revision"] == 77
    assert int(state.cache.get(Manager.LAST_UPDATED_CACHE_KEY)) == 900
    assert not state.cache.exists(Manager.REFRESHED_AT_CACHE_KEY)


def test_a_recently_marked_strategy_deleted_in_the_round_does_not_withhold(state):
    # 停用留下标记之后又删除：本轮历史最后一笔是删除，改写成 deleted 标记，照常写完成时刻
    state.cache.set(Manager.IDS_CACHE_KEY, "[2]")
    put_mark(state, 1, 950)
    state.histories[:] = [history(1, "delete", 44, 970, {})]
    state.model_filter.return_value.values_list.return_value = []
    state.get_strategies.return_value = [strategy(2)]
    put_group(state, "old", [1])
    Manager.smart_refresh()
    assert Manager.get_strategy_ids() == [2]
    assert marks(state)[1]["state"] == "deleted"
    assert int(state.cache.get(Manager.REFRESHED_AT_CACHE_KEY)) == 1000


def test_a_recently_marked_strategy_still_in_the_list_counts_as_listed(state):
    # 判据是发布出去的列表，不是本轮构建的策略：还在列表里的（本轮没构建它），标记照删，完成时刻照写
    state.histories.clear()
    state.cache.set(Manager.IDS_CACHE_KEY, "[1, 2]")
    put_mark(state, 1, 990)
    state.get_strategies.return_value = [strategy(2)]
    Manager.smart_refresh()
    assert set(Manager.get_strategy_ids()) == {1, 2}
    assert marks(state) == {}
    assert int(state.cache.get(Manager.REFRESHED_AT_CACHE_KEY)) == 1000

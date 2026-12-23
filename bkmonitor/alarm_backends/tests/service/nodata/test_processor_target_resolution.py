"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import copy
import json
from contextlib import nullcontext

import fakeredis
import pytest
import redis
import requests

from alarm_backends.constants import LATEST_NO_DATA_CHECK_POINT, NO_DATA_TAG_DIMENSION
from alarm_backends.core.cache import key
from alarm_backends.service.nodata import processor as nodata_processor
from alarm_backends.service.nodata.processor import CheckProcessor
from alarm_backends.service.nodata.scenarios import base
from alarm_backends.tests.service.nodata.mock import (
    MockCheckResult,
    MockStrategy,
    generate_mock_hosts,
)
from alarm_backends.tests.service.nodata.mock_settings import HOST_SCENARIO_GET_HOSTS
from core.drf_resource import api
from core.errors.api import BKAPIError


SYNTHETIC_HOSTS_INFO = [
    {
        "bk_cloud_id": 0,
        "bk_host_innerip": "192.0.2.1",
        "topo": [
            [
                {"id": "module|111", "bk_obj_id": "module", "bk_inst_id": 111},
                {"id": "set|11", "bk_obj_id": "set", "bk_inst_id": 11},
                {"id": "biz|2", "bk_obj_id": "biz", "bk_inst_id": 2},
            ]
        ],
    },
    {
        "bk_cloud_id": 0,
        "bk_host_innerip": "192.0.2.2",
        "topo": [
            [
                {"id": "module|111", "bk_obj_id": "module", "bk_inst_id": 111},
                {"id": "set|11", "bk_obj_id": "set", "bk_inst_id": 11},
                {"id": "biz|2", "bk_obj_id": "biz", "bk_inst_id": 2},
            ]
        ],
    },
]


def _make_record(ip: str, timestamp: int) -> str:
    return json.dumps(
        {
            "record_id": f"{ip}.{timestamp}",
            "value": 1.0,
            "values": {"timestamp": timestamp, "idle": 1.0},
            "dimensions": {"bk_target_ip": ip, "bk_target_cloud_id": "0"},
            "time": timestamp,
        }
    )


def _build_processor(mocker):
    item_config = {
        "id": 11,
        "name": "item1",
        "item_config": {},
        "algorithms": [
            {
                "config": [{"method": "gte", "threshold": 10.0}],
                "type": "Threshold",
                "id": 111,
                "level": 1,
            }
        ],
        "no_data_config": {
            "continuous": 5,
            "is_enabled": True,
            "agg_dimension": ["bk_target_ip", "bk_target_cloud_id"],
        },
        "query_configs": [
            {
                "agg_condition": [],
                "agg_dimension": ["bk_target_ip", "bk_target_cloud_id"],
                "agg_interval": 60,
                "agg_method": "AVG",
                "id": 200,
                "metric_field": "idle",
                "result_table_id": "system.cpu_summary",
                "unit": "%",
                "metric_id": "bk_monitor.system.cpu_summary.idle",
                "data_source_label": "bk_monitor",
                "data_type_label": "time_series",
            }
        ],
        "target": [[{"field": "host_topo_node", "method": "eq", "value": [{"bk_inst_id": 11, "bk_obj_id": "set"}]}]],
    }
    strategy_config = {
        "id": 100,
        "name": "strategy1",
        "bk_biz_id": 2,
        "scenario": "os",
        "items": [item_config],
        "detects": [
            {
                "level": 1,
                "connector": "and",
                "expression": "",
                "recovery_config": {"check_window": 2},
                "trigger_config": {"check_window": 1, "count": 1},
            }
        ],
    }
    strategy = MockStrategy(strategy_config)
    strategy.gen_strategy_snapshot = mocker.MagicMock(return_value="snapshot_key")
    item = strategy.items[0]
    item.item_config = {}
    item.origin_agg_condition_obj = None
    item.extra_agg_condition_obj = None

    processor = object.__new__(CheckProcessor)
    processor.strategy_id = str(strategy.id)
    processor.inputs = {}
    processor.outputs = {}
    processor.strategy = strategy

    mocker.patch.object(nodata_processor, "service_lock", return_value=nullcontext())
    mocker.patch.object(nodata_processor, "metrics")
    push_abnormal_data = mocker.patch.object(processor, "push_abnormal_data", return_value=0)
    return processor, item, push_abnormal_data


@pytest.fixture(autouse=True)
def _fake_redis(mocker):
    # conftest 替换 redis.Redis 后 fakeredis 无法从其签名读取 decode_responses，直接指定连接池。
    fake_redis = redis.StrictRedis(
        connection_pool=redis.ConnectionPool(
            connection_class=fakeredis.FakeConnection,
            server=fakeredis.FakeServer(),
            decode_responses=True,
        )
    )
    mocker.patch.object(key.RedisDataKey, "client", new_callable=mocker.PropertyMock, return_value=fake_redis)
    return fake_redis


def _seed_queue_and_checkpoint(strategy_id, item, last_checkpoint: int, records: list[str]):
    data_channel = key.NO_DATA_LIST_KEY.get_key(strategy_id=strategy_id, item_id=item.id)
    if records:
        key.NO_DATA_LIST_KEY.client.rpush(data_channel, *records)
    checkpoint_key = key.LAST_CHECKPOINTS_CACHE_KEY.get_key(strategy_id=strategy_id, item_id=item.id)
    checkpoint_field = key.LAST_CHECKPOINTS_CACHE_KEY.get_field(
        dimensions_md5=LATEST_NO_DATA_CHECK_POINT,
        level=item.no_data_level,
    )
    key.LAST_CHECKPOINTS_CACHE_KEY.client.hset(checkpoint_key, checkpoint_field, last_checkpoint)
    return data_channel, checkpoint_key, checkpoint_field


@pytest.fixture
def cold_inventory(mocker):
    mocker.patch.object(api.cmdb, "get_cached_host_dict_by_biz", return_value=None)
    return mocker.patch.object(base, "Cache").return_value.lock.return_value


@pytest.mark.parametrize("error", [None, redis.ConnectionError("unavailable")])
def test_process_keeps_queue_and_checkpoint_on_host_lock_failure(mocker, cold_inventory, error):
    processor, item, _ = _build_processor(mocker)
    records = [_make_record("192.0.2.1", 9960)]
    channel, checkpoint, field = _seed_queue_and_checkpoint(processor.strategy_id, item, 9900, records)
    cold_inventory.acquire.side_effect = error
    cold_inventory.acquire.return_value = False
    load = mocker.patch.object(api.cmdb, "get_host_dict_by_biz")

    processor.process(10020)

    load.assert_not_called()
    cold_inventory.release.assert_not_called()
    assert key.NO_DATA_LIST_KEY.client.lrange(channel, 0, -1) == records
    assert key.LAST_CHECKPOINTS_CACHE_KEY.client.hget(checkpoint, field) == "9900"
    assert processor.outputs == {}


def test_process_skips_without_draining_queue_or_advancing_checkpoint_on_cmdb_rate_limit(mocker, cold_inventory):
    processor, item, push_abnormal_data = _build_processor(mocker)
    records = [_make_record("192.0.2.1", 9960), _make_record("192.0.2.2", 9960)]
    data_channel, checkpoint_key, checkpoint_field = _seed_queue_and_checkpoint(
        processor.strategy_id, item, last_checkpoint=9900, records=records
    )

    mocker.patch.object(
        api.cmdb,
        "get_host_dict_by_biz",
        side_effect=BKAPIError(
            system_name="cmdb",
            url="list_biz_hosts_topo",
            result={"code": 1642902, "message": "rate limit exceeded"},
        ),
    )

    # now_timestamp=10020 -> check_timestamp=9960
    processor.process(10020)

    assert key.NO_DATA_LIST_KEY.client.llen(data_channel) == 2
    assert key.LAST_CHECKPOINTS_CACHE_KEY.client.hget(checkpoint_key, checkpoint_field) == "9900"
    assert processor.inputs == {}
    assert processor.outputs == {}
    push_abnormal_data.assert_called_once_with({}, processor.strategy_id, [])


def test_process_recovers_buffered_records_on_next_round_after_target_resolution_failure(mocker):
    processor, item, _ = _build_processor(mocker)
    records = [_make_record("192.0.2.1", 9960), _make_record("192.0.2.2", 9960)]
    data_channel, checkpoint_key, checkpoint_field = _seed_queue_and_checkpoint(
        processor.strategy_id, item, last_checkpoint=9900, records=records
    )

    mocker.patch(
        "alarm_backends.service.nodata.scenarios.base.CheckResult",
        MockCheckResult({}),
    )
    refresh_mock = mocker.patch(
        HOST_SCENARIO_GET_HOSTS,
        side_effect=[
            BKAPIError(
                system_name="cmdb",
                url="list_biz_hosts_topo",
                result={"code": 1642902, "message": "rate limit exceeded"},
            ),
            generate_mock_hosts(SYNTHETIC_HOSTS_INFO),
        ],
    )

    # 第 1 轮 CMDB 限流（check_timestamp=9960）：本轮跳过，队列与 checkpoint 均不动
    processor.process(10020)
    assert key.NO_DATA_LIST_KEY.client.llen(data_channel) == 2
    assert key.LAST_CHECKPOINTS_CACHE_KEY.client.hget(checkpoint_key, checkpoint_field) == "9900"

    # 第 2 轮 CMDB 恢复（check_timestamp=10020）：仍能拉到第 1 轮积压点，且不产出误告，且目标解析不重复调用
    processor.process(10080)
    assert refresh_mock.call_count == 2
    assert key.NO_DATA_LIST_KEY.client.llen(data_channel) == 0
    assert key.LAST_CHECKPOINTS_CACHE_KEY.client.hget(checkpoint_key, checkpoint_field) == "10020"
    assert len(processor.inputs[item.id]) == 2
    assert processor.outputs[item.id] == []


def test_process_skips_on_request_exception_without_touching_queue_or_checkpoint(mocker, cold_inventory):
    processor, item, push_abnormal_data = _build_processor(mocker)
    records = [_make_record("192.0.2.1", 9960)]
    data_channel, checkpoint_key, checkpoint_field = _seed_queue_and_checkpoint(
        processor.strategy_id, item, last_checkpoint=9900, records=records
    )

    mocker.patch.object(
        api.cmdb,
        "get_host_dict_by_biz",
        side_effect=requests.ConnectionError("connection reset"),
    )

    processor.process(10020)

    assert key.NO_DATA_LIST_KEY.client.llen(data_channel) == 1
    assert key.LAST_CHECKPOINTS_CACHE_KEY.client.hget(checkpoint_key, checkpoint_field) == "9900"
    assert processor.outputs == {}
    push_abnormal_data.assert_called_once_with({}, processor.strategy_id, [])


def test_process_empty_target_instances_is_distinct_from_resolution_failure(mocker):
    processor, item, _ = _build_processor(mocker)
    _, checkpoint_key, checkpoint_field = _seed_queue_and_checkpoint(
        processor.strategy_id, item, last_checkpoint=9900, records=[]
    )

    mocker.patch(
        "alarm_backends.service.nodata.scenarios.base.CheckResult",
        MockCheckResult({}),
    )
    refresh_mock = mocker.patch(
        HOST_SCENARIO_GET_HOSTS,
        return_value={},
    )

    processor.process(10020)

    # 目标成功解析为空列表时，不应二次调用 CMDB，且正常推进 checkpoint 并走既有整体无数据语义
    assert refresh_mock.call_count == 1
    assert key.LAST_CHECKPOINTS_CACHE_KEY.client.hget(checkpoint_key, checkpoint_field) == "9960"
    assert len(processor.outputs[item.id]) == 1
    assert processor.outputs[item.id][0]["data"]["dimensions"] == {NO_DATA_TAG_DIMENSION: True}


def test_process_skips_when_checkpoint_advanced_during_slow_target_resolution(mocker):
    processor, item, _ = _build_processor(mocker)
    records = [_make_record("192.0.2.1", 9960)]
    data_channel, checkpoint_key, checkpoint_field = _seed_queue_and_checkpoint(
        processor.strategy_id, item, last_checkpoint=9900, records=records
    )

    def _slow_resolve():
        # 模拟目标解析期间锁超时，其他 worker 已完成 checkpoint=9960 的检测
        key.LAST_CHECKPOINTS_CACHE_KEY.client.hset(checkpoint_key, checkpoint_field, 9960)
        return ([], [])

    mocker.patch.object(item, "resolve_target_instances_dimensions", side_effect=_slow_resolve)
    pull_spy = mocker.spy(processor, "pull_data")
    handle_spy = mocker.spy(processor, "handle_data")

    processor.process(10020)

    pull_spy.assert_not_called()
    handle_spy.assert_not_called()
    assert key.NO_DATA_LIST_KEY.client.llen(data_channel) == 1
    assert processor.outputs == {}


def test_process_unexpected_error_before_pull_preserves_queue_and_checkpoint(mocker):
    processor, item, _ = _build_processor(mocker)
    records = [_make_record("192.0.2.1", 9960), _make_record("192.0.2.2", 9960)]
    data_channel, checkpoint_key, checkpoint_field = _seed_queue_and_checkpoint(
        processor.strategy_id, item, last_checkpoint=9900, records=records
    )

    mocker.patch.object(item, "resolve_target_instances_dimensions", side_effect=RuntimeError("unexpected"))

    with pytest.raises(RuntimeError, match="unexpected"):
        processor.process(10020)

    assert key.NO_DATA_LIST_KEY.client.llen(data_channel) == 2
    assert key.LAST_CHECKPOINTS_CACHE_KEY.client.hget(checkpoint_key, checkpoint_field) == "9900"


def _access_push(channel, timestamps):
    """与 access 一致，从左侧推入。同一批里有多个序列时，时间不是递增的"""
    key.NO_DATA_LIST_KEY.client.lpush(channel, *[_make_record("192.0.2.1", timestamp) for timestamp in timestamps])


def _queued_times(channel):
    return [json.loads(record)["time"] for record in key.NO_DATA_LIST_KEY.client.lrange(channel, 0, -1)][::-1]


@pytest.mark.parametrize("error", [requests.ConnectionError("reset"), RuntimeError("unexpected")])
@pytest.mark.parametrize(
    "agg_interval,pushed,kept",
    [
        # 有效期 10 分钟，正好 10 分钟的留下
        (60, [9000, 9359, 9360, 9960], [9360, 9960]),
        # 周期长时有效期是 5 个周期
        (600, [6900, 6959, 6960, 9960], [6960, 9960]),
        # 最后一批有两个序列，各带两个点
        (60, [9239, 9240, 9900, 9840, 9900, 9840], [9240, 9900, 9840, 9900, 9840]),
        # 按队列里的数据时间算，整体晚到一小时的数据不丢
        (60, [6300, 6360], [6300, 6360]),
        (60, [], []),
        # 积压超过一批
        (60, [100] * 10001 + [9960], [9960]),
    ],
)
def test_queue_keeps_only_recent_data_while_target_resolution_fails(mocker, error, agg_interval, pushed, kept):
    processor, item, _ = _build_processor(mocker)
    item.query_configs[0]["agg_interval"] = agg_interval
    channel, *_ = _seed_queue_and_checkpoint(processor.strategy_id, item, 0, [])
    if pushed:
        _access_push(channel, pushed)
    mocker.patch.object(item, "resolve_target_instances_dimensions", side_effect=error)

    with pytest.raises(RuntimeError) if isinstance(error, RuntimeError) else nullcontext():
        processor.process(10020)

    assert _queued_times(channel) == kept


@pytest.mark.parametrize("error", [requests.ConnectionError("reset"), RuntimeError("unexpected")])
def test_delayed_tasks_still_find_their_data_after_one_failure(mocker, error):
    """任务积压 15 分钟后连续执行，第一轮失败，后面每一轮都要能取到自己那个周期的数据"""
    processor, item, _ = _build_processor(mocker)
    channel, *_ = _seed_queue_and_checkpoint(processor.strategy_id, item, 0, [])
    _access_push(channel, range(9060, 10020, 60))
    mocker.patch.object(item, "resolve_target_instances_dimensions", side_effect=[error] + [([], [])] * 15)
    checked_times = []
    mocker.patch.object(
        item, "check", side_effect=lambda points, *args, **kwargs: checked_times.append([p.timestamp for p in points])
    )

    with pytest.raises(RuntimeError) if isinstance(error, RuntimeError) else nullcontext():
        processor.process(9120)
    for now_timestamp in range(9180, 10080, 60):
        processor.inputs = {item.id: []}
        processor.process(now_timestamp)

    assert checked_times == [[9120, 9060]] + [[timestamp] for timestamp in range(9180, 10020, 60)]


def test_queues_of_remaining_items_are_trimmed_when_one_item_raises(mocker):
    processor, item, _ = _build_processor(mocker)
    disabled_item, last_item = copy.copy(item), copy.copy(item)
    disabled_item.id, last_item.id = item.id + 1, item.id + 2
    disabled_item.no_data_config = {"is_enabled": False}
    processor.strategy.items = [item, disabled_item, last_item]
    channels = [_seed_queue_and_checkpoint(processor.strategy_id, i, 0, [])[0] for i in processor.strategy.items]
    for channel in channels:
        _access_push(channel, [100, 9960])
    mocker.patch.object(item, "resolve_target_instances_dimensions", side_effect=RuntimeError("unexpected"))

    with pytest.raises(RuntimeError):
        processor.process(10020)

    assert [_queued_times(channel) for channel in channels] == [[9960], [100, 9960], [9960]]


@pytest.mark.parametrize("record", ["not json", "[]", "null", '{"value": 1}', '{"time": null}', '{"time": "9960"}'])
def test_malformed_records_do_not_block_trimming(mocker, record):
    processor, item, _ = _build_processor(mocker)
    channel, *_ = _seed_queue_and_checkpoint(processor.strategy_id, item, 0, [])
    client = key.NO_DATA_LIST_KEY.client
    client.lpush(channel, record, _make_record("192.0.2.1", 100), record, _make_record("192.0.2.1", 9960))
    mocker.patch.object(item, "resolve_target_instances_dimensions", side_effect=requests.ConnectionError("reset"))

    processor.process(10020)

    assert _queued_times(channel) == [9960]

    # 最新一条格式不对时算不出该留多久，这一轮不清理
    client.lpush(channel, record)
    processor.process(20040)
    assert client.llen(channel) == 2


@pytest.mark.parametrize("error", [requests.ConnectionError("reset"), RuntimeError("unexpected")])
def test_trim_failure_does_not_hide_error_or_affect_other_items(mocker, error):
    processor, item, _ = _build_processor(mocker)
    last_item = copy.copy(item)
    last_item.id = item.id + 1
    processor.strategy.items = [item, last_item]
    channel, last_channel = (
        _seed_queue_and_checkpoint(processor.strategy_id, i, 0, [])[0] for i in processor.strategy.items
    )
    _access_push(channel, [100, 9960])
    _access_push(last_channel, [100, 9960])
    client = key.NO_DATA_LIST_KEY.client
    lindex = client.lindex

    def lindex_failed_for_first_item(name, index):
        if name == channel:
            raise redis.ConnectionError("unavailable")
        return lindex(name, index)

    mocker.patch.object(client, "lindex", side_effect=lindex_failed_for_first_item)
    mocker.patch.object(item, "resolve_target_instances_dimensions", side_effect=error)
    mocker.patch.object(last_item, "resolve_target_instances_dimensions", return_value=([], []))
    check = mocker.patch.object(last_item, "check", return_value=[])

    if isinstance(error, RuntimeError):
        with pytest.raises(RuntimeError, match="unexpected"):
            processor.process(10020)
        assert _queued_times(last_channel) == [9960]
    else:
        processor.process(10020)
        assert sorted(point.timestamp for point in check.call_args.args[0]) == [100, 9960]
    assert _queued_times(channel) == [100, 9960]


def test_late_data_is_still_checked_when_target_resolution_succeeds(mocker):
    processor, item, _ = _build_processor(mocker)
    channel, *_ = _seed_queue_and_checkpoint(processor.strategy_id, item, 9900, [])
    _access_push(channel, [6360, 9960])
    mocker.patch.object(item, "resolve_target_instances_dimensions", return_value=([], []))
    check = mocker.patch.object(item, "check", return_value=[])

    processor.process(10020)

    assert sorted(point.timestamp for point in check.call_args.args[0]) == [6360, 9960]


def test_handle_data_backward_compat_without_pre_resolved_targets(mocker):
    processor, item, _ = _build_processor(mocker)
    processor.inputs[item.id] = []
    check_mock = mocker.patch.object(item, "check", return_value=[])

    processor.handle_data(item, 9960)

    check_mock.assert_called_once_with([], 9960)
    assert processor.outputs[item.id] == []

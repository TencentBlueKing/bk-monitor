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
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import fakeredis
import pytest

from alarm_backends.service.preparation import tasks
from alarm_backends.service.preparation.aiops import processor, warmup
from bkmonitor.data_source.data_source import BkMonitorTimeSeriesDataSource
from core.errors.api import BKAPIError


@pytest.fixture
def setup_warmup(monkeypatch):
    warmup._cooled_batches.clear()
    cache = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    monkeypatch.setattr(warmup, "Cache", lambda backend: cache)
    monkeypatch.setattr(warmup, "renewing_share_lock", lambda key: nullcontext(Mock()))
    publish = Mock()
    monkeypatch.setattr(tasks.warmup_kpi_dimensions, "apply_async", publish)
    init = Mock()
    monkeypatch.setitem(processor.INIT_DEPEND_MAPPINGS, "IntelligentDetect", init)
    strategy = SimpleNamespace(id=101, bk_tenant_id="tenant-a", strategy_group_key="group", config={"update_time": 10})
    query = {
        "agg_dimension": ["host", "device"],
        "intelligent_detect": {"use_sdk": True, "status": "ready", "bkfara_resource": "kpi-bkm"},
    }
    algorithm = {"type": "IntelligentDetect", "config": {"plan_id": 5, "grey_to_bkfara": True}}
    source = BkMonitorTimeSeriesDataSource(
        table="test.kpi", metrics=[{"field": "usage", "method": "avg"}], interval=60, group_by=["host", "device"]
    )
    strategy.item = SimpleNamespace(
        data_sources=[source],
        query=SimpleNamespace(is_partial=False),
        functions=[],
        query_output_config=None,
        strategy=strategy,
        bk_tenant_id=strategy.bk_tenant_id,
        query_configs=[query],
        id=1,
        algorithms=[algorithm],
        query_record=Mock(return_value=[]),
    )
    strategy.items = [strategy.item]
    monkeypatch.setattr(warmup, "Strategy", lambda pk: strategy)
    monkeypatch.setattr(processor.TsDependPreparationProcess, "generate_depend_time_range", lambda *args: (0, 300))
    return strategy, cache, publish, init


def shortage():
    error = RuntimeError()
    error.data = {"code": "1500500", "message": r"""b'{"message": "(\\'1583143\\', ... )"}'"""}
    return error


def failed(host):
    return ({"host": host, "device": "disk", "strategy_id": 101}, shortage(), 180)


def test_only_missing_dimensions_are_initialized(setup_warmup):
    strategy, cache, publish, init = setup_warmup
    item = strategy.item
    item.query_record.return_value = [
        {"host": "a", "device": "disk", "_time_": 60, "_result_": 1},
        {"host": "a", "device": "other", "_time_": 60, "_result_": 2},
        {"host": "b", "device": "disk", "_time_": 60, "_result_": 3},
        {"host": "a", "device": "disk", "_time_": 180, "_result_": 4},
        {"host": "a", "_time_": 60, "_result_": 4},
    ]
    inputs = [failed("a"), failed("a"), (failed("b")[0], TimeoutError("1583143 ms"), 180)]
    warmup.enqueue_missing_history(item, inputs)
    warmup.enqueue_missing_history(item, inputs)
    publish.assert_called_once()
    args = publish.call_args.kwargs["args"]
    assert len(args[2]) == 1
    warmup.warmup_dimensions(*args)
    warmup.warmup_dimensions(*args)
    init.assert_called_once()
    data = init.call_args.kwargs
    assert data["bk_tenant_id"] == "tenant-a"
    assert data["serving_config"] == {
        "grey_to_bkfara": True,
        "service_name": "strict",
        "enable_week_compare": False,
        "bkfara_resource": "kpi-bkm",
    }
    assert len(data["dependency_data"]) == 1
    series = data["dependency_data"][0]
    assert series["dimensions"] == failed("a")[0]
    assert series["partition"] and str(series["partition"]) != "0"
    assert series["data"] == [{"timestamp": 60000, "value": 1}]
    assert item.query_configs[0]["intelligent_detect"]["status"] == "ready"
    assert all(cache.ttl(key) > 0 for key in cache.keys())


@pytest.mark.parametrize("change", ["strategy", "route", "tenant", "disabled"])
def test_stale_work_is_discarded(setup_warmup, change):
    strategy, _, publish, init = setup_warmup
    warmup.enqueue_missing_history(strategy.item, [failed("a")])
    if change == "strategy":
        strategy.config["update_time"] += 1
    elif change == "route":
        strategy.item.query_configs[0]["intelligent_detect"]["bkfara_resource"] = ""
    elif change == "tenant":
        strategy.item.bk_tenant_id = "tenant-b"
    else:
        strategy.config["is_enabled"] = False
    warmup.warmup_dimensions(*publish.call_args.kwargs["args"])
    strategy.item.query_record.assert_not_called()
    init.assert_not_called()


def test_change_during_query_prevents_upload(setup_warmup):
    strategy, _, publish, init = setup_warmup

    def changed(*args):
        strategy.config["update_time"] += 1
        return [{"host": "a", "device": "disk", "_time_": 60, "_result_": 1}]

    strategy.item.query_record.side_effect = changed
    warmup.enqueue_missing_history(strategy.item, [failed("a")])
    warmup.warmup_dimensions(*publish.call_args.kwargs["args"])
    init.assert_not_called()


def test_no_history_does_not_fabricate_points_or_starve_new_targets(setup_warmup):
    strategy, cache, publish, init = setup_warmup
    failures = [failed(str(i)) for i in range(225)]
    warmup.enqueue_missing_history(strategy.item, failures)
    args = publish.call_args.kwargs["args"]
    assert len(args[2]) == warmup.MAX_DIMENSIONS
    warmup.warmup_dimensions(*args)
    init.assert_not_called()
    cache.delete(*cache.keys("*:scheduled"))
    warmup.enqueue_missing_history(strategy.item, [*failures, failed("next")])
    second = publish.call_args.kwargs["args"][2]
    assert len(second) == warmup.MAX_DIMENSIONS
    assert not second.keys() & args[2].keys()


def test_preparing_and_unrelated_errors_do_not_enqueue(setup_warmup):
    strategy, _, publish, _ = setup_warmup
    dim, error, before = failed("a")
    warmup.enqueue_missing_history(strategy.item, [(dim, RuntimeError("name 'anomaly_alert' is not defined"), before)])
    strategy.item.query_configs[0]["intelligent_detect"]["status"] = "preparing"
    error.data = {"code": 1583143}
    assert warmup.is_missing_history(error)
    warmup.enqueue_missing_history(strategy.item, [(dim, error, before)])
    publish.assert_not_called()


def test_budget_and_busy_worker_do_not_consume_dimension_cooldown(setup_warmup, monkeypatch):
    strategy, cache, publish, init = setup_warmup
    monkeypatch.setattr(warmup, "MAX_DIMENSIONS", 2)
    warmup.enqueue_missing_history(strategy.item, [failed(str(i)) for i in range(3)])
    args = publish.call_args.kwargs["args"]
    assert len(args[2]) == 2
    monkeypatch.setattr(warmup, "renewing_share_lock", lambda key: nullcontext(None))
    warmup.warmup_dimensions(*args)
    assert cache.keys() == cache.keys("*:scheduled")
    init.assert_not_called()


def test_distinct_prediction_cutoffs_and_duplicate_requests(setup_warmup):
    strategy, _, publish, init = setup_warmup
    dim, err, _ = failed("a")
    warmup.enqueue_missing_history(strategy.item, [failed("a"), (dim, err, 90), failed("b")])
    strategy.item.query_record.return_value = [
        {"host": host, "device": "disk", "_time_": ts, "_result_": ts}
        for host in ("a", "b")
        for ts in (60, 90, 120, 180, 240)
    ]
    warmup.warmup_dimensions(*publish.call_args.kwargs["args"])
    points = init.call_args.kwargs["dependency_data"]
    assert {s["dimensions"]["host"]: [x["timestamp"] for x in s["data"]] for s in points} == {
        "a": [60000],
        "b": [60000, 90000, 120000],
    }


@pytest.mark.parametrize(
    "result",
    [
        {"code": 1583143},
        {"code": "1500500", "message": "SDK模型预测历史依赖不足"},
        {"message": str(json.dumps({"code": "1583143"}).encode())},
        {"message": str(json.dumps({"code": 1583143, "result": False}).encode())},
        {"message": "('1583143', 'short history')"},
    ],
)
def test_detect_string_id_and_worker_integer_id_share_revision(setup_warmup, result):
    strategy, _, publish, init = setup_warmup
    strategy.id = "101"
    warmup.enqueue_missing_history(strategy.item, [(failed("a")[0], BKAPIError(result=result), 180)])
    args = publish.call_args.kwargs["args"]
    assert args[0] == 101
    strategy.id = 101
    assert warmup.revision_for(strategy.item) == args[1]
    strategy.item.query_record.return_value = [{"host": "a", "device": "disk", "_time_": 60, "_result_": 3}]
    warmup.warmup_dimensions(*json.loads(json.dumps(args)))
    assert init.call_args.kwargs["dependency_data"][0]["dimensions"] == failed("a")[0]


@pytest.mark.parametrize("message", ['{"code":15831430}', '{"count":1583143}', "HTTP 500", "SDK模型预测失败"])
def test_other_errors_do_not_touch_redis_or_query(setup_warmup, message):
    strategy, cache, publish, _ = setup_warmup
    warmup.enqueue_missing_history(strategy.item, [(failed("a")[0], BKAPIError(result=message), 180)])
    assert not cache.keys()
    publish.assert_not_called()
    strategy.item.query_record.assert_not_called()


@pytest.mark.parametrize("hours, expected", [(50, 1), (192, 24)])
def test_query_bound_pushdown_and_exact_post_filter(setup_warmup, monkeypatch, hours, expected):
    strategy, cache, publish, init = setup_warmup
    item = strategy.item
    source = item.data_sources[0]
    original = {"zone__eq": ["east"]}
    source.filter_dict = original
    end = 200 * 3600
    monkeypatch.setattr(
        processor.TsDependPreparationProcess, "generate_depend_time_range", lambda *a: (end - hours * 3600, end)
    )

    def query(start, stop):
        assert stop - start <= (hours * 3600 if expected == 1 else warmup.BASE_QUERY_STEP)
        conditions = source.to_unify_query_config()[0]["conditions"]
        assert conditions["condition_list"] == ["and", "and"]
        assert all(field["op"] == "contains" for field in conditions["field_list"])
        assert {c["field_name"]: c["value"] for c in conditions["field_list"]} == {
            "zone": ["east"],
            "host": ["a", "b"],
            "device": ["disk", "net"],
        }
        return [
            {"host": h, "device": d, "_time_": stop - 60, "_result_": 1} for h in ["a", "b"] for d in ["disk", "net"]
        ]

    item.query_record.side_effect = query
    first = failed("a")[0]
    second = dict(failed("b")[0], device="net")
    failures = [(first, shortage(), end), (second, shortage(), end)]
    warmup.enqueue_missing_history(item, failures)
    for _ in range(5):
        warmup.enqueue_missing_history(item, failures)
    publish.assert_called_once()
    args = publish.call_args.kwargs["args"]
    warmup.warmup_dimensions(*args)
    warmup.warmup_dimensions(*args)
    assert len(cache.keys()) == 3
    assert item.query_record.call_count == expected == init.call_count
    for call in init.call_args_list:
        assert [r["dimensions"] for r in call.kwargs["dependency_data"]] == [first, second]
    assert source.filter_dict is original


@pytest.mark.parametrize("case", ["or", "existing", "multi", "partial", "oversize", "empty", "invalid"])
def test_no_full_scan_or_unbounded_retry(setup_warmup, monkeypatch, case):
    strategy, _, publish, init = setup_warmup
    item = strategy.item
    source = item.data_sources[0]
    if case == "or":
        source.where = [{"condition": "or"}]
    elif case == "existing":
        source.filter_dict = {"host__eq": ["other"]}
    elif case == "multi":
        item.query_configs *= 2
    elif case == "partial":
        item.query.is_partial = True
        item.query_record.return_value = [{"host": "a", "device": "disk", "_time_": 120, "_result_": 0}]
    elif case == "oversize":
        item.query_record.return_value = [{}] * (warmup.MAX_RECORDS + 1)
    original = source.filter_dict
    end = 8 * 86400
    monkeypatch.setattr(processor.TsDependPreparationProcess, "generate_depend_time_range", lambda *a: (0, end))
    warmup.enqueue_missing_history(item, [(failed("a")[0], shortage(), end)])
    if case in ("multi", "or", "existing"):
        publish.assert_not_called()
    else:
        args = publish.call_args.kwargs["args"]
        if case == "invalid":
            next(iter(args[2].values()))[1]["host"] = "changed"
        warmup.warmup_dimensions(*args)
    assert item.query_record.call_count == int(case in ("partial", "empty", "oversize"))
    assert source.filter_dict is original
    init.assert_not_called()


def test_many_failures_bound_redis_commands_and_batch_size(setup_warmup, monkeypatch):
    strategy, cache, publish, _ = setup_warmup
    counted = []
    pipeline = cache.pipeline

    def track(**kwargs):
        pipe = pipeline(**kwargs)
        execute = pipe.execute

        def execute_and_count():
            counted.append(len(pipe.command_stack))
            return execute()

        pipe.execute = execute_and_count
        return pipe

    monkeypatch.setattr(cache, "pipeline", track)
    failures = [failed(str(i)) for i in range(1000)]
    warmup.enqueue_missing_history(strategy.item, failures)
    warmup.enqueue_missing_history(strategy.item, failures)
    args = publish.call_args.kwargs["args"]
    warmup.warmup_dimensions(*args)
    assert counted == [256, 64, 64]  # Candidate check, reservation and empty-window expiry.
    assert len(cache.keys()) == 65
    assert strategy.item.query_record.call_count == 1


@pytest.mark.parametrize("hours, slices, selected", [(50, 7, 54), (192, 24, 16)])
def test_redis_partition_budget_preserves_full_history_for_selected_series(
    setup_warmup, monkeypatch, hours, slices, selected
):
    strategy, cache, publish, init = setup_warmup
    item = strategy.item
    end = 200 * 3600
    monkeypatch.setattr(
        processor.TsDependPreparationProcess, "generate_depend_time_range", lambda *a: (end - hours * 3600, end)
    )

    def query(start, stop):
        return [
            {"host": host, "device": "disk", "_time_": stop - 60, "_result_": 1}
            for host in item.data_sources[0].filter_dict["host__eq"]
        ]

    item.query_record.side_effect = query
    failures = [(failed(str(i))[0], shortage(), end) for i in range(64)]
    warmup.enqueue_missing_history(item, failures)
    args = publish.call_args.kwargs["args"]
    warmup.warmup_dimensions(*args)
    assert item.query_record.call_count == init.call_count == slices
    batches = [call.kwargs["dependency_data"] for call in init.call_args_list]
    assert all(len(batch) == selected for batch in batches)
    assert sum(map(len, batches)) <= warmup.MAX_PARTITIONS
    assert len(cache.keys()) == 1 + selected
    cache.delete(*cache.keys("*:scheduled"))
    warmup.enqueue_missing_history(item, failures)
    pending = publish.call_args.kwargs["args"][2]
    assert len(pending) == 64 - selected
    assert not set(pending).intersection(warmup.dimension_id(record["dimensions"]) for record in batches[0])


@pytest.mark.parametrize("unrelated", [False, True])
def test_intermittent_series_after_empty_or_unrelated_slice(setup_warmup, monkeypatch, unrelated):
    strategy, cache, publish, init = setup_warmup
    item = strategy.item
    end = 200 * 3600
    start = end - warmup.MAX_WINDOW
    monkeypatch.setattr(processor.TsDependPreparationProcess, "generate_depend_time_range", lambda *a: (start, end))
    first = failed("a")[0]
    second = dict(failed("b")[0], device="net")

    def query(lower, upper):
        if lower == start:
            return [{"host": "b", "device": "net", "_time_": lower + 60, "_result_": 1}]
        if unrelated:
            return [{"host": "a", "device": "net", "_time_": upper - 60, "_result_": 2}]
        return []

    item.query_record.side_effect = query
    warmup.enqueue_missing_history(item, [(first, shortage(), end), (second, shortage(), end)])
    warmup.warmup_dimensions(*publish.call_args.kwargs["args"])
    assert item.query_record.call_count == 24
    init.assert_called_once()
    assert init.call_args.kwargs["dependency_data"][0]["dimensions"] == second
    assert len(init.call_args.kwargs["dependency_data"]) == 1
    assert cooldown(cache, first) > warmup.DIMENSION_BACKOFF
    assert 0 < cooldown(cache, second) <= warmup.DIMENSION_BACKOFF


def test_single_new_series_checks_entire_window_once(setup_warmup, monkeypatch):
    strategy, _, publish, init = setup_warmup
    end = 200 * 3600
    start = end - warmup.MAX_WINDOW
    monkeypatch.setattr(processor.TsDependPreparationProcess, "generate_depend_time_range", lambda *a: (start, end))
    warmup.enqueue_missing_history(strategy.item, [(failed("a")[0], shortage(), end)])
    warmup.warmup_dimensions(*publish.call_args.kwargs["args"])
    strategy.item.query_record.assert_called_once_with(start, end)
    init.assert_not_called()


def cooldown(cache, dimensions):
    (key,) = cache.keys(f"*:{warmup.dimension_id(dimensions)}")
    return cache.ttl(key)


def test_only_queried_targets_receive_backoff_and_numeric_labels_match(setup_warmup, monkeypatch):
    strategy, cache, publish, init = setup_warmup
    monkeypatch.setattr(processor.TsDependPreparationProcess, "generate_depend_time_range", lambda *args: (60, 300))
    stale = failed("stale")[0]
    item = strategy.item
    item.query_record.return_value = [{"host": 7, "device": "disk", "_time_": 120, "_result_": 0}]
    warmup.enqueue_missing_history(item, [(stale, shortage(), 60), failed("7"), failed("empty")])
    warmup.warmup_dimensions(*publish.call_args.kwargs["args"])
    init.assert_called_once()
    assert not cache.keys(f"*:{warmup.dimension_id(stale)}")
    assert 0 < cooldown(cache, failed("7")[0]) <= warmup.DIMENSION_BACKOFF
    assert cooldown(cache, failed("empty")[0]) > warmup.DIMENSION_BACKOFF


def test_empty_backoff_expires_and_does_not_block_new_dimensions(setup_warmup, monkeypatch):
    strategy, cache, publish, init = setup_warmup
    item = strategy.item
    now = warmup.time.time()
    monkeypatch.setattr(warmup.time, "time", lambda: now)

    def request(*hosts):
        publish.reset_mock()
        warmup.enqueue_missing_history(item, [failed(host) for host in hosts])
        if publish.called:
            warmup.warmup_dimensions(*publish.call_args.kwargs["args"])

    request("a")
    assert cooldown(cache, failed("a")[0]) == warmup.EMPTY_HISTORY_BACKOFF
    now += warmup.DIMENSION_BACKOFF + 1
    request("a")
    publish.assert_not_called()
    item.query_record.assert_called_once()
    request("a", "b")
    assert list(publish.call_args.kwargs["args"][2]) == [warmup.dimension_id(failed("b")[0])]
    now += warmup.EMPTY_HISTORY_BACKOFF
    item.query_record.return_value = [{"host": "a", "device": "disk", "_time_": 60, "_result_": 0}]
    request("a")
    init.assert_called_once()
    assert cooldown(cache, failed("a")[0]) == warmup.DIMENSION_BACKOFF


def test_cooled_batch_does_not_reserve_next_batch_slot(setup_warmup, monkeypatch):
    strategy, _, publish, _ = setup_warmup
    item = strategy.item
    now = warmup.time.time()
    monkeypatch.setattr(warmup.time, "time", lambda: now)
    warmup.enqueue_missing_history(item, [failed("a")])
    warmup.warmup_dimensions(*publish.call_args.kwargs["args"])
    publish.reset_mock()

    for i in range(11):
        now += warmup.QUEUE_INTERVAL + 1
        warmup.enqueue_missing_history(item, [failed("a")])
        warmup.enqueue_missing_history(item, [failed(f"new-{i}")])
        assert publish.call_count == i + 1
        assert list(publish.call_args.kwargs["args"][2]) == [warmup.dimension_id(failed(f"new-{i}")[0])]
    item.query_record.assert_called_once()


def test_repeated_cooled_set_skips_scan_until_first_expiry(setup_warmup, monkeypatch):
    strategy, cache, publish, _ = setup_warmup
    item = strategy.item
    now = warmup.time.time()
    monkeypatch.setattr(warmup.time, "time", lambda: now)
    failures = [failed("a"), failed("b")]
    warmup.enqueue_missing_history(item, failures)
    warmup.warmup_dimensions(*publish.call_args.kwargs["args"])
    publish.reset_mock()
    now += warmup.QUEUE_INTERVAL + 1
    (key,) = cache.keys(f"*:{warmup.dimension_id(failures[0][0])}")
    cache.expire(key, 30)
    pipeline = Mock(wraps=cache.pipeline)
    monkeypatch.setattr(cache, "pipeline", pipeline)
    warmup.enqueue_missing_history(item, failures)
    warmup.enqueue_missing_history(item, reversed(failures))
    publish.assert_not_called()
    pipeline.assert_called_once()
    now += 31
    warmup.enqueue_missing_history(item, failures)
    publish.assert_called_once()
    assert list(publish.call_args.kwargs["args"][2]) == [warmup.dimension_id(failures[0][0])]


def test_racing_publishers_share_one_schedule_slot(setup_warmup, monkeypatch):
    strategy, cache, publish, _ = setup_warmup
    # Both producers see a free slot before either has claimed it.
    monkeypatch.setattr(cache, "exists", lambda key: 0)
    warmup.enqueue_missing_history(strategy.item, [failed("a")])
    warmup.enqueue_missing_history(strategy.item, [failed("b")])
    publish.assert_called_once()


@pytest.mark.parametrize("case", ["partial", "oversize", "error", "changed", "lost"])
def test_unconfirmed_empty_window_keeps_normal_cooldown(setup_warmup, monkeypatch, case):
    strategy, cache, publish, _ = setup_warmup
    item = strategy.item
    check = Mock()
    monkeypatch.setattr(warmup, "renewing_share_lock", lambda key: nullcontext(check))

    def query(*args):
        if case == "partial":
            item.query.is_partial = True
        elif case == "oversize":
            return [{}] * (warmup.MAX_RECORDS + 1)
        elif case == "error":
            raise TimeoutError
        elif case == "changed":
            strategy.config["update_time"] += 1
        elif case == "lost":
            check.side_effect = TimeoutError
        return []

    item.query_record.side_effect = query
    warmup.enqueue_missing_history(item, [failed("a")])
    with pytest.raises(TimeoutError) if case in ("error", "lost") else nullcontext():
        warmup.warmup_dimensions(*publish.call_args.kwargs["args"])
    assert 0 < cooldown(cache, failed("a")[0]) <= warmup.DIMENSION_BACKOFF

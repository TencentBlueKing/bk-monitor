"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import fakeredis
import pytest

from alarm_backends.service.preparation import tasks
from alarm_backends.service.preparation.aiops import processor, warmup


@pytest.fixture
def setup_warmup(monkeypatch):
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
    strategy.item = SimpleNamespace(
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
    assert len(args[2]) == 225
    warmup.warmup_dimensions(*args)
    init.assert_not_called()
    cache.delete(*cache.keys("*:scheduled"))
    warmup.enqueue_missing_history(strategy.item, [*failures, failed("next")])
    assert publish.call_args.kwargs["args"][2] == {warmup.dimension_id(failed("next")[0]): 180}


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

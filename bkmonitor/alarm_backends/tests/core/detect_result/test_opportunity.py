from unittest.mock import call

import pytest

from alarm_backends.core.cache import key
from alarm_backends.core.detect_result import CheckResult
from alarm_backends.core.detect_result import opportunity


def test_opportunity_minute_is_stable_and_in_cycle_middle():
    minute = opportunity.opportunity_minute("group-a")

    assert minute == opportunity.opportunity_minute("group-a")
    assert 30 <= minute < 90


def test_claim_only_writes_marker_in_group_candidate_minute(mocker):
    group_key = "group-a"
    cycle_id = 7
    candidate_timestamp = (
        cycle_id * opportunity.OPPORTUNITY_PERIOD_SECONDS + opportunity.opportunity_minute(group_key) * 60
    )
    marker = mocker.patch.object(key, "CHECK_RESULT_OPPORTUNITY_TRIM_MARKER_KEY")
    marker.get_key.return_value = "marker-key"
    marker.client.set.return_value = True

    assert opportunity.claim_opportunity_trim(group_key, candidate_timestamp - 60) is False
    marker.client.set.assert_not_called()

    assert opportunity.claim_opportunity_trim(group_key, candidate_timestamp) is True
    marker.get_key.assert_called_once_with(strategy_group_key=group_key, cycle_id=cycle_id)
    marker.client.set.assert_called_once_with(
        "marker-key",
        1,
        ex=opportunity.OPPORTUNITY_MARKER_TTL_SECONDS,
        nx=True,
    )


def test_trim_strategy_group_uses_bounded_hscan_and_zrem_only(mocker):
    strategy = {
        "id": 1,
        "detects": [],
        "items": [{"id": 11, "no_data_config": {"is_enabled": False}}],
    }
    mocker.patch.object(
        opportunity.StrategyCacheManager,
        "get_strategy_group_detail",
        return_value={"1": [11]},
    )
    mocker.patch.object(
        opportunity.StrategyCacheManager,
        "get_strategy_by_ids",
        return_value=[strategy],
    )
    mocker.patch.object(opportunity, "detect_result_point_required", return_value=30)
    last_checkpoint_key = mocker.patch.object(key, "LAST_CHECKPOINTS_CACHE_KEY")
    last_checkpoint_key.get_key.return_value = "checkpoint-key"
    last_checkpoint_key.client.hscan.side_effect = [
        (5, {"checkpoint.dimension-a.1": 100}),
        (0, {"checkpoint.dimension-b.1": 200}),
    ]
    check_result_key = mocker.patch.object(key, "CHECK_RESULT_CACHE_KEY")
    check_result_key.get_key.side_effect = ["result-a", "result-b"]
    trim = mocker.patch.object(CheckResult, "trim_check_result_caches", side_effect=[[2], [3]])

    result = opportunity.trim_strategy_group("group-a")

    assert result == {
        "strategy_count": 1,
        "item_count": 1,
        "scanned_fields": 2,
        "zrem_commands": 2,
        "removed_members": 5,
    }
    assert last_checkpoint_key.client.hscan.call_args_list == [
        call(
            "checkpoint-key",
            cursor=0,
            count=opportunity.settings.CHECK_RESULT_CLEAN_HSCAN_COUNT,
        ),
        call(
            "checkpoint-key",
            cursor=5,
            count=opportunity.settings.CHECK_RESULT_CLEAN_HSCAN_COUNT,
        ),
    ]
    assert trim.call_args_list == [
        call(["result-a"], 30),
        call(["result-b"], 30),
    ]
    last_checkpoint_key.client.hkeys.assert_not_called()
    check_result_key.client.zcard.assert_not_called()
    last_checkpoint_key.client.hdel.assert_not_called()


def test_trim_strategy_group_skips_unsafe_no_data_item(mocker):
    strategy = {
        "id": 1,
        "detects": [],
        "items": [{"id": 11, "no_data_config": {"is_enabled": True, "continuous": 40}}],
    }
    mocker.patch.object(
        opportunity.StrategyCacheManager,
        "get_strategy_group_detail",
        return_value={"1": [11]},
    )
    mocker.patch.object(
        opportunity.StrategyCacheManager,
        "get_strategy_by_ids",
        return_value=[strategy],
    )
    mocker.patch.object(opportunity, "detect_result_point_required", return_value=30)
    last_checkpoint_key = mocker.patch.object(key, "LAST_CHECKPOINTS_CACHE_KEY")

    result = opportunity.trim_strategy_group("group-a")

    assert result["item_count"] == 0
    last_checkpoint_key.client.hscan.assert_not_called()


def test_trim_strategy_group_skips_invalid_no_data_config(mocker):
    strategy = {
        "id": 1,
        "detects": [],
        "items": [{"id": 11, "no_data_config": []}],
    }
    mocker.patch.object(
        opportunity.StrategyCacheManager,
        "get_strategy_group_detail",
        return_value={"1": [11]},
    )
    mocker.patch.object(
        opportunity.StrategyCacheManager,
        "get_strategy_by_ids",
        return_value=[strategy],
    )
    mocker.patch.object(opportunity, "detect_result_point_required", return_value=30)
    last_checkpoint_key = mocker.patch.object(key, "LAST_CHECKPOINTS_CACHE_KEY")

    result = opportunity.trim_strategy_group("group-a")

    assert result["item_count"] == 0
    last_checkpoint_key.client.hscan.assert_not_called()


def _nx_marker(mocker):
    marker = mocker.patch.object(key, "CHECK_RESULT_OPPORTUNITY_TRIM_MARKER_KEY")
    claimed = set()

    def set_nx(marker_key, *args, **kwargs):
        if marker_key in claimed:
            return False
        claimed.add(marker_key)
        return True

    marker.get_key.side_effect = lambda **kwargs: (kwargs["strategy_group_key"], kwargs["cycle_id"])
    marker.client.set.side_effect = set_nx
    return marker


def test_scheduled_trim_handles_whole_allowlist_once_per_cycle(settings, mocker):
    marker = _nx_marker(mocker)
    clock = mocker.patch.object(opportunity, "time")
    lookup = mocker.patch.object(opportunity.StrategyCacheManager, "get_strategy_by_id", return_value=None)
    settings.CHECK_RESULT_TRIM_STRATEGY_IDS = []
    opportunity.trim_scheduled_strategy()
    marker.client.set.assert_not_called()
    settings.CHECK_RESULT_TRIM_STRATEGY_IDS = [3, 1, 2, 3]
    # 投递晚到几分钟仍处理整份名单；同一半小时的重复投递只由标记去重。
    for timestamp in (17 * 60 + 59, 25 * 60, 47 * 60 + 30, 59 * 60):
        clock.time.return_value = timestamp
        opportunity.trim_scheduled_strategy()
    assert lookup.call_args_list == [call(1), call(2), call(3)] * 2
    assert {c.kwargs["ex"] for c in marker.client.set.call_args_list} == {opportunity.SCHEDULED_TRIM_CYCLE_SECONDS}


def test_scheduled_trim_delayed_run_keeps_its_own_cycle(settings, mocker):
    _nx_marker(mocker)
    clock = mocker.patch.object(opportunity, "time")
    lookup = mocker.patch.object(opportunity.StrategyCacheManager, "get_strategy_by_id", return_value=None)
    settings.CHECK_RESULT_TRIM_STRATEGY_IDS = [1]
    # :17 的任务排队到跨过半点（:44）才执行，仍记在本轮周期，准点 :47 和下一轮 :17 照常处理。
    for timestamp in (44 * 60, 47 * 60, 77 * 60):
        clock.time.return_value = timestamp
        opportunity.trim_scheduled_strategy()
    assert lookup.call_args_list == [call(1)] * 3


def test_scheduled_trim_skips_unsafe_nodata_and_wrong_strategy(settings, mocker):
    settings.CHECK_RESULT_TRIM_STRATEGY_IDS = [1]
    mocker.patch.object(opportunity, "time", mocker.Mock(time=lambda: 600))
    mocker.patch.object(key, "CHECK_RESULT_OPPORTUNITY_TRIM_MARKER_KEY")
    trim = mocker.patch.object(opportunity, "_trim_item")
    mocker.patch.object(opportunity, "detect_result_point_required", return_value=30)
    mocker.patch.object(
        opportunity.StrategyCacheManager,
        "get_strategy_by_id",
        side_effect=[
            {"id": 2, "detects": [{}], "items": [{"id": 1, "no_data_config": {"is_enabled": False}}]},
            {
                "id": 1,
                "detects": [{}],
                "items": [
                    {"id": 1, "no_data_config": []},
                    {"id": 2, "no_data_config": {"is_enabled": "false"}},
                    {"id": 3, "no_data_config": {"is_enabled": True, "continuous": 40}},
                ],
            },
        ],
    )
    opportunity.trim_scheduled_strategy()
    opportunity.trim_scheduled_strategy()
    trim.assert_not_called()


@pytest.mark.parametrize("invalid", [[True], [0], [-1], "123", list(range(1, 22))])
def test_scheduled_trim_rejects_invalid_allowlist(settings, mocker, invalid):
    settings.CHECK_RESULT_TRIM_STRATEGY_IDS = invalid
    marker = mocker.patch.object(key, "CHECK_RESULT_OPPORTUNITY_TRIM_MARKER_KEY")
    with pytest.raises(ValueError):
        opportunity.trim_scheduled_strategy()
    marker.client.set.assert_not_called()


def test_scheduled_trim_isolates_failures_and_rescans_next_cycle(settings, mocker):
    settings.CHECK_RESULT_TRIM_STRATEGY_IDS = [2, 1]
    clock = mocker.patch.object(opportunity, "time")
    clock.time.side_effect = [600, 600, 2400]
    _nx_marker(mocker)
    items = [{"id": 9, "no_data_config": {"is_enabled": False}}, {"id": 10, "no_data_config": {"is_enabled": False}}]
    first = {"id": 1, "detects": [{}], "items": items}
    second = {"id": 2, "detects": [{}], "items": items[:1]}
    lookup = mocker.patch.object(
        opportunity.StrategyCacheManager,
        "get_strategy_by_id",
        side_effect=[first, RuntimeError("strategy cache"), first, second],
    )
    mocker.patch.object(opportunity, "detect_result_point_required", return_value=30)
    checkpoint = mocker.patch.object(key, "LAST_CHECKPOINTS_CACHE_KEY")
    checkpoint.client.hscan.return_value = (0, {"checkpoint.a.1": 1})
    trim = mocker.patch.object(
        CheckResult, "trim_check_result_caches", side_effect=[RuntimeError("maxmemory"), [1], [1], [1], [1]]
    )
    # 单个监控项失败不影响同策略后续项，单个策略失败不影响名单后续策略，下个周期从头重扫。
    opportunity.trim_scheduled_strategy()
    opportunity.trim_scheduled_strategy()
    assert lookup.call_count == 2
    assert trim.call_count == 2
    opportunity.trim_scheduled_strategy()
    assert lookup.call_args_list == [call(1), call(2), call(1), call(2)]
    assert trim.call_count == 5
    assert [c.kwargs["cursor"] for c in checkpoint.client.hscan.call_args_list] == [0] * 5
    checkpoint.client.hdel.assert_not_called()


def test_scheduled_trim_cron_registration(settings):
    from celery.schedules import crontab
    from django.utils.module_loading import import_string

    ((path, expr, kind),) = [
        entry for entry in settings.DEFAULT_CRONTAB if entry[0].endswith(".trim_scheduled_strategy")
    ]
    assert kind == "global"
    assert import_string(path) is opportunity.trim_scheduled_strategy
    assert crontab(*expr.split()).minute == {17, 47}

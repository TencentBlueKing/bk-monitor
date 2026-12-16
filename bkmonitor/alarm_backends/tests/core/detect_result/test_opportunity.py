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


def test_scheduled_trim_spreads_targets_and_skips_cleanup_start(settings, mocker):
    marker = mocker.patch.object(key, "CHECK_RESULT_OPPORTUNITY_TRIM_MARKER_KEY")
    clock = mocker.patch.object(opportunity, "time")
    lookup = mocker.patch.object(opportunity.StrategyCacheManager, "get_strategy_by_id", return_value=None)
    settings.CHECK_RESULT_TRIM_STRATEGY_IDS = []
    opportunity.trim_scheduled_strategy()
    marker.client.set.assert_not_called()
    settings.CHECK_RESULT_TRIM_STRATEGY_IDS = [3, 1, 2, 3]
    for minute in range(60):
        clock.time.return_value = minute * 60
        count = lookup.call_count
        opportunity.trim_scheduled_strategy()
        assert lookup.call_count - count <= (minute % 30 >= 10)
    assert lookup.call_args_list == [call(1), call(2), call(3)] * 2


def test_scheduled_trim_skips_unknown_nodata_and_wrong_strategy(settings, mocker):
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
            {"id": 1, "detects": [{}], "items": [{"id": 1}, {"id": 2, "no_data_config": {"is_enabled": "false"}}]},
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


def test_scheduled_trim_stops_on_failure_and_rescans_next_cycle(settings, mocker):
    settings.CHECK_RESULT_TRIM_STRATEGY_IDS = [1]
    clock = mocker.patch.object(opportunity, "time")
    clock.time.side_effect = [600, 600, 2400]
    marker = mocker.patch.object(key, "CHECK_RESULT_OPPORTUNITY_TRIM_MARKER_KEY")
    marker.client.set.side_effect = [True, False, True]
    strategy = {"id": 1, "detects": [{}], "items": [{"id": 9, "no_data_config": {"is_enabled": False}}]}
    mocker.patch.object(opportunity.StrategyCacheManager, "get_strategy_by_id", return_value=strategy)
    mocker.patch.object(opportunity, "detect_result_point_required", side_effect=[30, 100])
    checkpoint = mocker.patch.object(key, "LAST_CHECKPOINTS_CACHE_KEY")
    checkpoint.client.hscan.side_effect = [(1, {"checkpoint.a.1": 1}), (0, {"checkpoint.b.1": 1})]
    trim = mocker.patch.object(CheckResult, "trim_check_result_caches", side_effect=[RuntimeError("maxmemory"), [1]])
    with pytest.raises(RuntimeError, match="maxmemory"):
        opportunity.trim_scheduled_strategy()
    opportunity.trim_scheduled_strategy()
    assert trim.call_count == 1
    opportunity.trim_scheduled_strategy()
    assert [c.args[1] for c in trim.call_args_list] == [30, 100]
    assert [c.kwargs["cursor"] for c in checkpoint.client.hscan.call_args_list] == [0, 0]
    checkpoint.client.hdel.assert_not_called()


def test_scheduled_trim_cron_registration(settings):
    from celery.schedules import crontab
    from django.utils.module_loading import import_string

    ((path, expr, kind),) = [
        entry for entry in settings.DEFAULT_CRONTAB if entry[0].endswith(".trim_scheduled_strategy")
    ]
    assert kind == "global"
    assert import_string(path) is opportunity.trim_scheduled_strategy
    assert crontab(*expr.split()).minute == set(range(10, 30)) | set(range(40, 60))

"""小鲸文字统计与趋势卡使用同一批采样点。"""

from copy import deepcopy

import pytest

from ai_agent.services.alert_diagnosis_cards import normalize_metric_series_data, summarize_metric_series
from ai_agent.services.metric_series import normalize_metric_series


def test_range_stat_excludes_the_unplotted_end_point():
    start = 1700000000000
    end = start + 120000
    points = [[-4, start], [2, start + 60000]]
    row = {
        "target": "sample",
        "datapoints": points,
        "stat": {"min": [start, -4], "max": [end, 8], "last": [end, 8], "avg": [0, 2], "count": [0, 3]},
    }
    raw = {"metrics": [], "series": [row]}
    original = deepcopy(raw)
    result = normalize_metric_series(raw)
    assert raw == original
    assert result["metrics"] == []
    updated = result["series"][0]
    assert updated["target"] == "sample"
    assert updated["stat"] == {
        "count": [0, 2],
        "min": [start, -4],
        "max": [start + 60000, 2],
        "last": [start + 60000, 2],
        "avg": [0, -1],
    }
    card, _ = normalize_metric_series_data(title="sample", series=result["series"])
    assert card["result"]["series"][0]["datapoints"] == points
    assert updated["stat"]["last"] == card["result"]["series"][0]["datapoints"][-1][::-1]


def test_stat_uses_latest_valid_sample_and_matches_compact_summary():
    t = 1700000000
    points = [[None, t + 5], [False, t + 4], [float("nan"), t + 3], {"value": 0, "time": t + 2}, [3, t]]
    stat = {"first": [], "last": [], "max": [], "min": [], "sum": [], "count": [], "avg": []}
    rows = [{"datapoints": points, "stat": stat}, {"datapoints": [[None, t]], "stat": stat}]
    first, empty = normalize_metric_series({"series": rows})["series"]
    stats = first["stat"]
    summary = summarize_metric_series(rows)[0]
    assert stats["first"] == [t * 1000, 3]
    assert stats["last"] == summary["last_valid"][::-1] == [(t + 2) * 1000, 0]
    assert stats["max"] == summary["max"][::-1]
    assert stats["min"] == summary["min"][::-1]
    assert stats["count"] == [0, 2]
    assert stats["avg"] == [0, 1.5]
    assert stats["sum"] == [0, 3]
    assert empty["stat"] == {"count": [0, 0]}


@pytest.mark.parametrize("points", [[], None, [[1, "bad"]], [[1]], [[float("inf"), 1700000000]]])
def test_invalid_or_empty_series_never_exposes_stale_last_value(points):
    row = {"datapoints": points, "stat": {"last": [1700000000000, 123]}}
    result = normalize_metric_series({"series": [row, {"datapoints": []}, None]})
    assert result["series"] == [{"datapoints": points, "stat": {}}, {"datapoints": []}, None]


def test_overflow_does_not_publish_nonfinite_or_stale_statistics():
    points = [[1e308, 1700000000], [1e308, 1700000060]]
    stat = {"sum": [0, 1], "avg": [0, 1], "last": [1700000120000, 1], "other": [0, 1]}
    row = normalize_metric_series({"series": [{"datapoints": points, "stat": stat}]})["series"][0]
    assert row["stat"] == {"last": [1700000060000, 1e308]}

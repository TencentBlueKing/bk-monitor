"""主动 Profiling 空样本的采集参数建议：失败原因的文本与 bkmonitorbeat 采集端 emptyProfileError 一致。"""

import pytest

from kernel_api.resource.apm_active_profiling_suggestion import build_suggestion, parse_go_duration


def empty_host(cpu_used, duration_sec=30, frequency_hz=99, **overrides):
    message = (
        "perf script contains no samples: empty profile: "
        f"target processes used {cpu_used} of CPU during the {duration_sec}s sampling window; "
        f"at {frequency_hz}hz a sample needs 10.1ms of CPU from one thread on one CPU; "
        "if the target is mostly idle, raise frequency_hz or duration_sec, or profile while it is busy"
    )
    return {"error_type": "empty_profile", "message": message, **overrides}


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("0s", 0), ("100µs", 0.0001), ("100us", 0.0001), ("30.7ms", 0.0307), ("1.5s", 1.5), ("1m2.5s", 62.5)],
)
def test_parse_go_duration(text, seconds):
    assert parse_go_duration(text) == pytest.approx(seconds)


@pytest.mark.parametrize("text", ["", "30.7", "ms", "30.7 ms", "abc", "-1s"])
def test_parse_go_duration_rejects_other_formats(text):
    assert parse_go_duration(text) is None


@pytest.mark.parametrize(
    ("cpu_used", "duration_sec", "frequency_hz", "expected"),
    [
        # 先保持时长逐档调高频率
        ("500ms", 30, 99, {"frequency_hz": 499, "duration_sec": 30}),
        ("130ms", 10, 99, {"frequency_hz": 999, "duration_sec": 10}),
        # 频率到上限仍不够时拉长时长，按 10 秒取整
        ("30.7ms", 30, 99, {"frequency_hz": 999, "duration_sec": 100}),
        ("30.7ms", 30, 999, {"frequency_hz": 999, "duration_sec": 100}),
    ],
)
def test_suggests_enough_samples(cpu_used, duration_sec, frequency_hz, expected):
    suggestion = build_suggestion(empty_host(cpu_used, duration_sec, frequency_hz))
    assert suggestion["collector_config"] == expected
    assert "frequency_hz={frequency_hz}、duration_sec={duration_sec}".format(**expected) in suggestion["message"]


@pytest.mark.parametrize("cpu_used", ["0s", "5ms"])
def test_idle_process_gets_advice_without_parameters(cpu_used):
    """调到上限也采不到足够样本时不给参数，避免调用方按建议反复重试"""
    suggestion = build_suggestion(empty_host(cpu_used))
    assert "collector_config" not in suggestion
    assert "业务繁忙时" in suggestion["message"]


@pytest.mark.parametrize(
    "host",
    [
        # 按原参数估算样本已经足够，没采到不是因为频率太低
        empty_host("2s"),
        empty_host("130ms", error_type="collect_failed"),
        {"error_type": "empty_profile", "message": "target processes exited during the 30s sampling window"},
        {"error_type": "empty_profile", "message": "go pprof endpoint returned no data"},
        {"error_type": "empty_profile", "message": None},
        {"error_type": "", "message": "采集成功"},
    ],
)
def test_no_suggestion_without_evidence(host):
    assert build_suggestion(host) is None

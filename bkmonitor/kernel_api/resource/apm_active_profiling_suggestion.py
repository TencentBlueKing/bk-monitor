"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

"""
主动 Profiling 没采到样本时的采集参数建议。

采集端对 perf 空样本的失败原因写明了采集窗口内目标进程用掉的 CPU 时间、采集时长与采样频率，据此估算要把频率或时长
调到多少才采得到足够样本。其余采集方式（Golang，以及 PR #14127 将开放的 Java、Python）的失败原因里没有 CPU 用量，不给建议。
"""

import math
import re

from django.utils.translation import gettext as _

from apm_web.profile.active_collection.constants import COLLECTOR_MAX_DURATION_SEC

ERROR_TYPE_EMPTY_PROFILE = "empty_profile"
# 采集端对采样频率的上限，与 bkmonitorbeat configs.ActiveProfileMaxFrequencyHz 一致
MAX_FREQUENCY_HZ = 999
# 按 perf 惯用的奇数档位逐级调高，避免与周期性任务同步采样
FREQUENCY_STEPS = (99, 199, 499, MAX_FREQUENCY_HZ)
# 建议参数预计采到的样本数下限。按“CPU 时间 × 频率”估算偏乐观（估算有几个样本，实际可能一个都没有），因此留足余量
MIN_SAMPLES = 100
# 需要拉长采集时长时按该粒度向上取整
DURATION_STEP_SEC = 10

# 与 bkmonitorbeat 采集端 emptyProfileError 的文本对应
EMPTY_PROFILE_CPU_PATTERN = re.compile(
    r"target processes used (?P<cpu_used>\S+) of CPU during the (?P<duration_sec>\d+)s sampling window; "
    r"at (?P<frequency_hz>\d+)hz a sample needs"
)
GO_DURATION_UNITS = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "μs": 1e-6, "ms": 1e-3, "s": 1, "m": 60, "h": 3600}
# 多字符单位放在前面，避免 30.7ms 先匹配到 m
GO_DURATION_PART_PATTERN = re.compile(r"(\d+(?:\.\d+)?)(ns|us|µs|μs|ms|s|m|h)")


def parse_go_duration(text):
    """解析 Go time.Duration 的字符串形式（如 30.7ms、1m2.5s），返回秒数；格式不符时返回 None"""
    parts = GO_DURATION_PART_PATTERN.findall(text)
    if not parts or "".join(number + unit for number, unit in parts) != text:
        return None
    return sum(float(number) * GO_DURATION_UNITS[unit] for number, unit in parts)


def suggest_collector_config(cpu_per_sec, duration_sec, frequency_hz):
    """先保持采集时长逐档调高频率，频率到上限仍不够再拉长时长；拉满仍不够时返回 None"""
    if cpu_per_sec <= 0:
        return None
    for frequency in FREQUENCY_STEPS:
        if frequency > frequency_hz and cpu_per_sec * duration_sec * frequency >= MIN_SAMPLES:
            return {"frequency_hz": frequency, "duration_sec": duration_sec}
    needed_sec = MIN_SAMPLES / (cpu_per_sec * MAX_FREQUENCY_HZ)
    # 减去微小量，避免浮点误差把正好整档的时长多进一档
    duration = math.ceil(needed_sec / DURATION_STEP_SEC - 1e-9) * DURATION_STEP_SEC
    if duration > COLLECTOR_MAX_DURATION_SEC:
        return None
    return {"frequency_hz": MAX_FREQUENCY_HZ, "duration_sec": max(duration, duration_sec)}


def build_suggestion(host):
    """没采到样本的主机返回 {message, collector_config}，collector_config 可直接合并进下一次下发的采集参数；
    进程太闲、调参也采不到时只有 message。失败原因里没有 CPU 用量，或按原参数估算样本已经足够（不是频率太低）时返回 None"""
    if host.get("error_type") != ERROR_TYPE_EMPTY_PROFILE:
        return None
    matched = EMPTY_PROFILE_CPU_PATTERN.search(host.get("message") or "")
    if not matched:
        return None
    cpu_used_sec = parse_go_duration(matched["cpu_used"])
    duration_sec, frequency_hz = int(matched["duration_sec"]), int(matched["frequency_hz"])
    if cpu_used_sec is None or not duration_sec or cpu_used_sec * frequency_hz >= MIN_SAMPLES:
        return None

    cpu_per_sec = cpu_used_sec / duration_sec
    observed = _("目标进程在 {} 秒内只用了 {}ms CPU，按 {}Hz 估算约 {} 个样本。").format(
        duration_sec, f"{round(cpu_used_sec * 1000, 1):g}", frequency_hz, round(cpu_used_sec * frequency_hz)
    )
    config = suggest_collector_config(cpu_per_sec, duration_sec, frequency_hz)
    if config is None:
        return {"message": observed + _("进程基本空闲，频率和时长调到上限也采不到足够样本，请在业务繁忙时采集。")}
    return {
        "message": observed
        + _("建议 frequency_hz={}、duration_sec={}，预计约 {} 个样本。").format(
            config["frequency_hz"],
            config["duration_sec"],
            round(cpu_per_sec * config["duration_sec"] * config["frequency_hz"]),
        ),
        "collector_config": config,
    }

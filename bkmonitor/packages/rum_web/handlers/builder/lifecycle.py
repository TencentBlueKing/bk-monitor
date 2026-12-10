"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from rum_web.handlers.builder.utils import get_safe_number, view_start_time
from semconv.rum.constants import SessionPhase, ViewPhase

MAX_DURATION_US: int = 4 * 60 * 60 * 1_000_000


@dataclass(frozen=True, slots=True)
class Lifecycle:
    start_time: int | float | None
    end_time: int | float | None
    duration: int | float | None
    status: str | None
    is_active: bool | None


def session_time_range(spans: Sequence[dict[str, Any]]) -> tuple[int | float | None, int | float | None]:
    """开始取 start/rotate 的最早起点，结束取 end 的最晚终点。"""
    starts: list[int | float] = []
    ends: list[int | float] = []
    for span in spans:
        phase: Any = span.get("attributes.session.phase")
        if phase in (SessionPhase.START.value, SessionPhase.ROTATE.value):
            if (start := get_safe_number(span.get("start_time"), None)) is not None:
                starts.append(start)
        elif phase == SessionPhase.END.value:
            if (end := get_safe_number(span.get("end_time"), None)) is not None:
                ends.append(end)
    return min(starts, default=None), max(ends, default=None)


def view_time_range(views: Iterable[dict[str, Any]]) -> tuple[int | float | None, int | float | None]:
    """开始取最早 View 快照的起点，结束取 end 快照的最晚终点。"""
    snapshots: list[dict[str, Any]] = list(views)
    ends: list[int | float] = [
        end
        for view in snapshots
        if view.get("attributes.view.phase") == ViewPhase.END.value
        and (end := get_safe_number(view.get("end_time"), None)) is not None
    ]
    return view_start_time(snapshots), max(ends, default=None)


def resolve_lifecycle(
    spans: Iterable[dict[str, Any]],
    start_time: int | float | None,
    end_time: int | float | None,
    *,
    now: float | None = None,
) -> Lifecycle:
    """共用生命周期时长与存活状态计算（时间单位均为微秒）。"""
    records: list[dict[str, Any]] = list(spans)
    start: int | float | None = (
        start_time
        if start_time is not None
        else min(
            (start_ts for item in records if (start_ts := get_safe_number(item.get("start_time"), None)) is not None),
            default=None,
        )
    )
    end: int | float | None = (
        end_time
        if end_time is not None
        else max(
            (end_ts for item in records if (end_ts := get_safe_number(item.get("end_time"), None)) is not None),
            default=None,
        )
    )
    if start is None or end is None:
        return Lifecycle(start_time=start, end_time=end, duration=None, status=None, is_active=None)

    current_time: float = time.time() if now is None else now
    status: str
    if end_time is not None:
        status = "ended"
    elif current_time * 1_000_000 - start >= MAX_DURATION_US:
        status = "expired"
    else:
        status = "active"
    return Lifecycle(
        start_time=start,
        end_time=end,
        duration=max(0, end - start),
        status=status,
        is_active=status == "active",
    )

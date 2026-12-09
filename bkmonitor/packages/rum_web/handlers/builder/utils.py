"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import math
from collections.abc import Iterable
from typing import Any, overload

from bkmonitor.data_source.format import flatten_dict_data
from semconv.constants import FieldUnit
from semconv.rum.constants import RatingLevel, ViewPhase
from semconv.rum.field import RatingThreshold
from semconv.rum.trace import SpanSpec
from rum_web.handlers.builder.hover import Hover, get_rating_hover


def flatten_rum_data(record: dict[str, Any]) -> dict[str, Any]:
    """打平 RUM 记录，保留新增 Action 字段的数组类型。"""
    flat = flatten_dict_data(record)
    for key in ("attributes.action.ids", "attributes.action.target.path"):
        if isinstance(value := flat.get(key), str):
            flat[key] = [value]
    return flat


def get_action_ids(flatten_data: dict[str, Any]) -> list[str]:
    """还原打平后的 action.ids，字段缺失时读取旧版 action.id。"""
    value = flatten_data.get("attributes.action.ids", flatten_data.get("attributes.action.id"))
    if isinstance(value, str):
        return [value] if value else []
    if "attributes.action.ids" in flatten_data and isinstance(value, list):
        return [action_id for action_id in value if isinstance(action_id, str) and action_id]
    return []


@overload
def get_safe_number(value: Any, default: int | float = 0) -> int | float: ...


@overload
def get_safe_number(value: Any, default: int | float | None) -> int | float | None: ...


def get_safe_number(value: Any, default: int | float | None = 0) -> int | float | None:
    """将输入转为有限数值，非法值返回 default；default=None 可区分字段缺失和有效零值。"""
    if value is None:
        return default
    try:
        number = float(value)
        if not math.isfinite(number):
            return default
        return int(number) if number.is_integer() else number
    except (TypeError, ValueError):
        return default


VIEW_SNAPSHOT_PHASE_FIELD = "attributes.view.phase"
VIEW_SNAPSHOT_PHASE_ORDER = {ViewPhase.START.value: 1, ViewPhase.UPDATE.value: 2, ViewPhase.END.value: 3}


def view_snapshot_key(snapshot: dict[str, Any]) -> tuple[int | float, int]:
    """按结束时间和生命周期阶段排序，同一时间未知阶段排在已知阶段之前。"""
    phase = snapshot.get(VIEW_SNAPSHOT_PHASE_FIELD)
    return (
        get_safe_number(snapshot.get("end_time")),
        VIEW_SNAPSHOT_PHASE_ORDER.get(phase, 0) if isinstance(phase, str) else 0,
    )


def view_start_time(snapshots: Iterable[dict[str, Any]]) -> int | float | None:
    """返回最早可见 View 快照的 Span 开始时间（微秒）。"""
    return min(
        (start for span in snapshots if (start := get_safe_number(span.get("start_time"), None)) is not None),
        default=None,
    )


def safe_diff(minuend: int | float | None, subtrahend: int | float | None) -> int | float | None:
    return None if minuend is None or subtrahend is None else minuend - subtrahend


def select_latest_vitals(records: Iterable[dict[str, Any]], metrics: Iterable[str]) -> dict[str, dict[str, Any]]:
    """按指标选取最新 Vital 快照，View 列表汇总与详情共用"""
    allowed = {metric.lower() for metric in metrics}
    snapshots: dict[tuple[str, str], tuple[int | float, int | float, dict[str, Any]]] = {}
    for record in records:
        metric = record.get("attributes.vital.metric")
        if not isinstance(metric, str) or metric.lower() not in allowed:
            continue
        vital_id = record.get("attributes.vital.id")
        if not isinstance(vital_id, str):
            vital_id = ""
        version = get_safe_number(record.get("attributes.vital.version")) if vital_id else 0
        end_time = get_safe_number(record.get("end_time"))
        key = (metric.lower(), vital_id)
        previous = snapshots.get(key)
        if previous is None or (version, end_time) > previous[:2]:
            snapshots[key] = (version, end_time, record)

    latest: dict[str, tuple[int | float, dict[str, Any]]] = {}
    for (metric, _), (_, end_time, record) in snapshots.items():
        previous = latest.get(metric)
        if previous is None or end_time > previous[0]:
            latest[metric] = (end_time, record)
    return {metric: record for metric, (_, record) in latest.items()}


def phase(
    key: str,
    alias: str,
    start: int | float | None,
    duration: int | float | None,
    *,
    min_start: int | float | None = None,
    hover: Hover | None = None,
) -> dict[str, Any] | None:
    """缺少起点或时长、时长为负或起点低于 min_start 时，整段省略。"""
    if start is None or duration is None or duration < 0 or (min_start is not None and start < min_start):
        return None
    result: dict[str, Any] = {"key": key, "alias": alias, "start": start, "duration": duration}
    if hover is not None:
        result["hover"] = hover
    return result


def waterfall(
    phases: Iterable[dict[str, Any] | None], total: int | float | None = None, **extras: Any
) -> dict[str, Any] | None:
    """没有有效段及附加标记时省略瀑布，total 本身不构成时序数据。"""
    phases = [item for item in phases if item]
    if not phases and not any(extras.values()):
        return None
    data: dict[str, Any] = {"unit": FieldUnit.MS.value, "phases": phases, **extras}
    if total is not None:
        data["total_duration"] = total
    return data


def build_rating_config(metric: str) -> list[dict[str, Any]]:
    """与 view_config 共用 SpanSpec 中的阈值，仅补充评级别名。"""
    return [
        {
            "rating": level.rating,
            **({"value": level.value} if level.value is not None else {}),
            "alias": RatingLevel(level.rating).label,
            **({"hover": hover} if (hover := get_rating_hover(level.rating)) is not None else {}),
        }
        for level in SpanSpec.from_field(metric.upper()).rating_config
    ]


def match_rating(metric: str, value: float | int) -> RatingThreshold | None:
    """按包含性上界匹配，未设置阈值的末项承接剩余值。"""
    return next(
        (
            level
            for level in SpanSpec.from_field(metric.upper()).rating_config
            if level.value is None or value <= level.value
        ),
        None,
    )

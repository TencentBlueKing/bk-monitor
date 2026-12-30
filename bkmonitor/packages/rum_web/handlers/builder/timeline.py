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
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from semconv.rum.constants import RumSpanType
from semconv.rum.trace import SpanSpec

from rum_web.handlers.builder.lifecycle import Lifecycle, resolve_lifecycle, session_time_range
from rum_web.handlers.builder.span import build as build_span
from rum_web.handlers.builder.span.timing.view import ViewTimingLayout
from rum_web.handlers.builder.utils import (
    VIEW_SNAPSHOT_PHASE_FIELD,
    flatten_rum_data,
    get_action_ids,
    get_safe_number,
    view_snapshot_key,
    view_start_time,
)


ACTION_MEMBER_TYPES = (RumSpanType.RESOURCE.value, RumSpanType.ERROR.value, RumSpanType.LONG_TASK.value)
LIFECYCLE_TYPES = (RumSpanType.SESSION.value, RumSpanType.VIEW.value, RumSpanType.VITAL.value)
EVENT_TYPES = (RumSpanType.ERROR.value, RumSpanType.LONG_TASK.value)


def summary(
    spans: Sequence[dict[str, Any]],
    start_time: int | float | None,
    end_time: int | float | None,
) -> dict[str, Any]:
    """规范会话或 View 的时间范围，再计算时长和状态。"""
    lifecycle: Lifecycle = resolve_lifecycle(spans, start_time, end_time, now=time.time())
    if lifecycle.start_time is None or lifecycle.end_time is None or lifecycle.duration is None:
        return {"start_time": None, "end_time": None, "duration": None, "status": lifecycle.status}
    return {
        "start_time": lifecycle.start_time / 1000,
        "end_time": lifecycle.end_time / 1000,
        "duration": lifecycle.duration / 1000,
        "status": lifecycle.status,
    }


@dataclass
class _Span:
    origin_data: dict[str, Any]
    flatten_data: dict[str, Any]


@dataclass
class ViewGroup:
    snapshots: list[_Span] = field(default_factory=list)
    vitals: list[_Span] = field(default_factory=list)
    members: list[_Span] = field(default_factory=list)


def _partition(spans: Sequence[dict[str, Any]]) -> tuple[list[_Span], dict[tuple[str | None, str], ViewGroup]]:
    """保留会话辅助记录，按 Session 和 View ID 分组，并过滤重复的 Span ID。"""
    sessions: list[_Span] = []
    groups: dict[tuple[str | None, str], ViewGroup] = {}
    seen: set[str] = set()
    for span in spans:
        span_id = span.get("span_id")
        if not span_id or span_id in seen:
            continue
        seen.add(span_id)

        item = _Span(origin_data=span, flatten_data=flatten_rum_data(span))
        span_type = item.flatten_data.get("attributes.span_type")
        if span_type == RumSpanType.SESSION.value:
            sessions.append(item)
            continue
        view_id = item.flatten_data.get("attributes.view.id")
        if not view_id:
            continue
        session_id = item.flatten_data.get("attributes.session.id")
        if not isinstance(session_id, str) or not session_id:
            session_id = None
        group = groups.setdefault((session_id, view_id), ViewGroup())
        if span_type == RumSpanType.VIEW.value:
            group.snapshots.append(item)
        elif span_type == RumSpanType.VITAL.value:
            group.vitals.append(item)
        else:
            group.members.append(item)
    return sessions, groups


def _node(span_id: str, children: Sequence[dict[str, Any]] = ()) -> dict[str, Any]:
    return {"span_id": span_id, **({"children": list(children)} if children else {})}


def _attach(members: Sequence[_Span], session_id: str | None) -> list[dict[str, Any]]:
    """按开始时间挂载成员。新字段只关联同一 Session 和 View 内的 Action。"""
    nodes: dict[str, dict[str, Any]] = {}
    actions: dict[str, dict[str, Any]] = {}
    for item in members:
        span_id: str = item.origin_data["span_id"]
        nodes[span_id] = _node(span_id)
        if item.flatten_data.get("attributes.span_type") != RumSpanType.ACTION.value:
            continue
        action_id = item.flatten_data.get("attributes.action.id")
        if isinstance(action_id, str) and action_id:
            actions.setdefault(action_id, nodes[span_id])
    children: list[dict[str, Any]] = []
    for item in sorted(members, key=lambda item: get_safe_number(item.flatten_data.get("start_time"))):
        node = nodes[item.origin_data["span_id"]]
        flat = item.flatten_data
        span_type = flat.get("attributes.span_type")
        if span_type == RumSpanType.ACTION.value or (
            "attributes.action.ids" in flat and (session_id is None or span_type not in ACTION_MEMBER_TYPES)
        ):
            children.append(node)
            continue

        matched_ids = actions.keys() & get_action_ids(flat)
        if not matched_ids:
            children.append(node)
        for action_id in matched_ids:
            actions[action_id].setdefault("children", []).append(node)
    return children


_KEY_INFO_FIELDS = {
    "duration": ("duration", "is_active"),
    "loading": ("attributes.view.loading_type", "attributes.view.loading_time"),
    "error_type": ("events.attributes.exception.type",),
}
_RECORD_FIELDS = ("span_name", "start_time", "elapsed_time")
_COMMON_ATTRIBUTES = (
    "span_type",
    "session.id",
    "view.id",
    "action.id",
    "action.ids",
)


def _pick(data: dict[str, Any], *fields: str, prefix: str = "") -> dict[str, Any]:
    return {field: value for field in fields if (value := data.get(f"{prefix}{field}")) is not None}


@dataclass(frozen=True)
class _TimelineRecordFilter:
    attributes: tuple[str, ...] = ()
    status_fields: tuple[str, ...] = ("code",)
    script_fields: tuple[str, str] | None = None
    section_keys: tuple[str, ...] = ()

    def filter(self, span: _Span, related_spans: Sequence[dict[str, Any]]) -> dict[str, Any]:
        flat = span.flatten_data
        origin = _pick(flat, *_RECORD_FIELDS)
        origin["attributes"] = _pick(flat, *_COMMON_ATTRIBUTES, *self.attributes, prefix="attributes.")
        origin["status"] = _pick(flat, *self.status_fields, prefix="status.")

        links = span.origin_data.get("links")
        if isinstance(links, list) and links and isinstance(links[0], dict) and (trace := _pick(links[0], "trace_id")):
            origin["links"] = [trace]

        events = span.origin_data.get("events")
        if self.script_fields and isinstance(events, list):
            url_field, duration_field = self.script_fields
            scripts = [
                {"attributes": _pick(attributes, url_field, duration_field)}
                for event in events
                if isinstance(event, dict)
                and isinstance(attributes := event.get("attributes"), dict)
                and attributes.get(url_field)
            ]
            if scripts:
                origin["events"] = scripts

        record = {"span_id": span.origin_data["span_id"], "origin_data": origin}
        if self.section_keys:
            detail = build_span(span.origin_data, related_spans)
            if sections := self._filter_sections(detail["sections"], origin["attributes"]):
                record["sections"] = sections
        return record

    def _filter_sections(self, sections: Sequence[dict[str, Any]], attributes: dict[str, Any]) -> list[dict[str, Any]]:
        result = []
        for section in sections:
            key, data = section["key"], section.get("data", {})
            if key not in self.section_keys:
                continue
            if key == "key_info":
                data = {
                    name: fields
                    for name, keys in _KEY_INFO_FIELDS.items()
                    if (fields := _pick(data.get(name, {}), *keys))
                }
                if (loading_type := data.get("loading", {}).get("attributes.view.loading_type")) is not None:
                    attributes["view.loading_type"] = loading_type
            elif key == "web_vitals":
                data = {
                    metric: _pick(item, "attributes.vital.value", "display.rating_config", "hover")
                    for metric, item in data.items()
                    if item.get("attributes.vital.value") is not None
                }
            elif key == "loading_timing":
                data = _pick(data, "unit", "total_duration", "groups", "markers", "milestones")
            else:
                continue
            if data:
                result.append({"key": key, "type": section["type"], "data": data})
        return result


_DEFAULT_RECORD_FILTER = _TimelineRecordFilter()
_RECORD_FILTERS = {
    RumSpanType.RESOURCE.value: _TimelineRecordFilter(
        attributes=(
            "resource.type",
            "url.full",
            "resource.size",
            "http.request.method",
            "http.response.status_code",
        ),
    ),
    RumSpanType.ACTION.value: _TimelineRecordFilter(
        attributes=(
            "action.type",
            "action.target.name",
            "action.target.tag",
            "action.frustration.type",
            "action.target.selector",
            "action.target.path",
        ),
    ),
    RumSpanType.LONG_TASK.value: _TimelineRecordFilter(
        attributes=("long_task.entry_type", "long_task.blocking_duration"),
        script_fields=("long_task.script.source_url", "long_task.script.duration"),
    ),
    RumSpanType.ERROR.value: _TimelineRecordFilter(
        attributes=("blank_screen.id", "code.filepath", "code.lineno", "code.column", "error.source"),
        section_keys=("key_info",),
    ),
    RumSpanType.WEBSOCKET.value: _TimelineRecordFilter(
        attributes=("websocket.connection.id",),
    ),
    RumSpanType.CUSTOM.value: _TimelineRecordFilter(status_fields=("code", "message")),
    RumSpanType.VIEW.value: _TimelineRecordFilter(
        attributes=(
            "view.url_template",
            "view.url",
            "browser.viewport.width",
            "browser.viewport.height",
            "view.loading_type",
        ),
        section_keys=("key_info", "web_vitals", "loading_timing"),
    ),
}


_COMMON_FIELDS = (
    "span_id",
    "end_time",
    *_RECORD_FIELDS,
    "attributes.span_type",
    "attributes.session.id",
    "attributes.view.id",
    # Doris 的 Nested 字段按根字段解码，以保留数组结构。
    "links",
)
_ACTION_FIELDS = ("attributes.action.id", "attributes.action.ids")


def _timeline_fields(extra_fields: tuple[str, ...], span_types: Sequence[str]) -> tuple[str, ...]:
    """合并树构建依赖和指定 Span 类型的展示字段。"""
    fields = [*_COMMON_FIELDS, *extra_fields]
    for span_type in span_types:
        record_filter = _RECORD_FILTERS.get(span_type, _DEFAULT_RECORD_FILTER)
        fields.extend(f"attributes.{name}" for name in record_filter.attributes)
        fields.extend(f"status.{name}" for name in record_filter.status_fields)
    return tuple(dict.fromkeys(fields))


LIFECYCLE_FIELDS = _timeline_fields(
    (
        "attributes.session.phase",
        VIEW_SNAPSHOT_PHASE_FIELD,
        "attributes.view.loading_time",
        "attributes.view.loading_time_source",
        "attributes.vital.id",
        "attributes.vital.version",
        "attributes.vital.metric",
        "attributes.vital.value",
        *(
            name
            for name in (spec.get_full_field_name() for spec in SpanSpec.fields())
            if name.startswith(ViewTimingLayout.TIMING_PREFIX)
        ),
    ),
    LIFECYCLE_TYPES,
)
EVENT_FIELDS = _timeline_fields((*_ACTION_FIELDS, "events"), EVENT_TYPES)
MEMBER_FIELDS = _timeline_fields(
    _ACTION_FIELDS,
    [span_type for span_type in RumSpanType.values() if span_type not in (*LIFECYCLE_TYPES, *EVENT_TYPES)],
)


def _timeline_record(span: _Span, related_spans: Sequence[dict[str, Any]] = ()) -> dict[str, Any]:
    span_type = span.flatten_data.get("attributes.span_type")
    record_filter = _RECORD_FILTERS.get(span_type, _DEFAULT_RECORD_FILTER)
    return record_filter.filter(span, related_spans)


def build(spans: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """组装完整的时间线树和事件展示字段。"""
    sessions, groups = _partition(spans)
    tree: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    view_groups = [
        (session_id, group, view_start_time(item.flatten_data for item in group.snapshots))
        for (session_id, _), group in groups.items()
        if group.snapshots
    ]
    for session_id, group, start_time in sorted(view_groups, key=lambda item: item[2] or 0):
        # 最早快照用于标识节点；展示字段由 Span builder 从最新快照回填。
        view = min(group.snapshots, key=lambda item: view_snapshot_key(item.flatten_data))
        tree.append(_node(view.origin_data["span_id"], _attach(group.members, session_id)))
        related_spans = [item.origin_data for item in (*group.snapshots, *group.vitals)]
        record = _timeline_record(view, related_spans)
        if start_time is None:
            record["origin_data"].pop("start_time", None)
        else:
            record["origin_data"]["start_time"] = start_time
        records.append(record)
        records.extend(_timeline_record(item) for item in group.members)
    start_time, end_time = session_time_range([item.flatten_data for item in sessions])
    return {"start_time": start_time, "end_time": end_time, "tree": tree, "records": records}

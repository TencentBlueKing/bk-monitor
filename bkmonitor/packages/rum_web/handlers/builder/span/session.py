from collections.abc import Sequence
from typing import Any

from django.utils.translation import gettext_lazy as _

from bkmonitor.data_source.format import flatten_dict_data
from rum_web.handlers.builder.base import NamedKeyValueItem
from rum_web.handlers.builder.span.base import SpanBuilder, SpanOverview, SpanTypeItem, named
from rum_web.handlers.builder.utils import get_safe_number
from semconv.rum.constants import RumSpanType, SessionPhase


class SessionSpanOverview(SpanOverview):
    ITEMS = (
        SpanTypeItem(),
        *named("app_name"),
        NamedKeyValueItem("enter_url_template", _("入口页面")),
        NamedKeyValueItem("exit_url_template", _("退出页面")),
        *named("start_time", "end_time", "attributes.user.id", "resource.deployment.environment.name"),
    )


def session_time_range(spans: Sequence[dict[str, Any]]) -> tuple[int | float | None, int | float | None]:
    """开始取 start/rotate 的最早起点，结束取 end 的最晚终点。"""
    starts: list[int | float] = []
    ends: list[int | float] = []
    for span in spans:
        phase = span.get("attributes.session.phase")
        if phase in (SessionPhase.START.value, SessionPhase.ROTATE.value):
            if (start := get_safe_number(span.get("start_time"), None)) is not None:
                starts.append(start)
        elif phase == SessionPhase.END.value:
            if (end := get_safe_number(span.get("end_time"), None)) is not None:
                ends.append(end)
    return min(starts, default=None), max(ends, default=None)


class SessionSpanBuilder(SpanBuilder):
    RECORD_ID_FIELD = "attributes.session.id"
    RELATED_SPAN_TYPES = (RumSpanType.SESSION.value, RumSpanType.VIEW.value)
    OVERVIEW = SessionSpanOverview

    @classmethod
    def _prepare_flatten_data(
        cls, span: dict[str, Any], related_spans: Sequence[dict[str, Any]] = ()
    ) -> dict[str, Any]:
        flat = flatten_dict_data(span)
        related = [flat.copy(), *(flatten_dict_data(item) for item in related_spans)]
        related = [item for item in related if item.get("attributes.span_type") in cls.RELATED_SPAN_TYPES]
        sessions = [item for item in related if item.get("attributes.span_type") == RumSpanType.SESSION.value]
        views = [item for item in related if item.get("attributes.span_type") == RumSpanType.VIEW.value]
        flat.update(max(sessions, key=lambda item: get_safe_number(item.get("end_time"))))

        user_key = "attributes.user.id"
        if not flat.get(user_key):
            latest_user_span = max(
                (item for item in related if item.get(user_key)),
                key=lambda item: get_safe_number(item.get("end_time")),
                default={},
            )
            flat[user_key] = latest_user_span.get(user_key)

        flat["start_time"], flat["end_time"] = session_time_range(sessions)

        # 按每个 View 的首条可见快照排序，忽略同一页面后续的更新或结束快照。
        seen_view_ids: set[str] = set()
        ordered_views = sorted(
            (view for view in views if get_safe_number(view.get("start_time"), None) is not None),
            key=lambda view: get_safe_number(view["start_time"]),
        )
        if ordered_views:
            flat["enter_url_template"] = ordered_views[0].get("attributes.view.url_template")
        for view in ordered_views:
            view_id = view.get("attributes.view.id")
            if isinstance(view_id, str) and view_id:
                if view_id in seen_view_ids:
                    continue
                seen_view_ids.add(view_id)
            flat["exit_url_template"] = view.get("attributes.view.url_template")
        return flat

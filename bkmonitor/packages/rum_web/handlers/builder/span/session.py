from collections.abc import Mapping, Sequence
from typing import Any

from django.utils.translation import gettext_lazy as _

from bkmonitor.data_source.format import flatten_dict_data
from rum_web.handlers.builder.base import KeyInfoSection, NamedKeyValueItem, group
from rum_web.handlers.builder.lifecycle import Lifecycle, resolve_lifecycle, session_time_range
from rum_web.handlers.builder.span.base import SpanBuilder, SpanOverview, SpanTypeItem, named
from rum_web.handlers.builder.utils import get_safe_number
from semconv.rum.constants import RumSpanType
from semconv.rum.field import FieldSpec


class SessionSpanOverview(SpanOverview):
    BADGES = named("duration", "is_active")
    ITEMS = (
        SpanTypeItem(),
        *named("app_name"),
        NamedKeyValueItem("enter_url_template", _("入口页面")),
        NamedKeyValueItem("exit_url_template", _("退出页面")),
        *SpanOverview.TIME_ITEMS,
        *named("attributes.user.id", "resource.deployment.environment.name"),
    )


class SessionKeyInfoSection(KeyInfoSection):
    DATA = (
        group("duration", "duration", "is_active"),
        group(
            "counts",
            "view_count",
            "action_count",
            "request_count",
            "request_error_count",
            "js_error_count",
        ),
    )


class SessionSpanBuilder(SpanBuilder):
    RECORD_ID_FIELD = "attributes.session.id"
    RELATED_SPAN_TYPES = (RumSpanType.SESSION.value, RumSpanType.VIEW.value)
    OVERVIEW = SessionSpanOverview
    SECTIONS = (SessionKeyInfoSection,)
    COUNT_FIELDS = (
        "view_count",
        "action_count",
        "request_count",
        "request_error_count",
        "js_error_count",
    )

    @classmethod
    def process(
        cls,
        span: dict[str, Any],
        related_spans: Sequence[dict[str, Any]] = (),
        summary: Mapping[str, Any] | None = None,
        *,
        origin_fields: Sequence[FieldSpec] | None = None,
    ) -> dict[str, Any]:
        return cls._render(
            span,
            cls._prepare_flatten_data(span, related_spans, summary=summary),
            origin_fields=origin_fields,
            summary=summary,
        )

    @classmethod
    def _prepare_flatten_data(
        cls,
        span: dict[str, Any],
        related_spans: Sequence[dict[str, Any]] = (),
        summary: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        summary_data: Mapping[str, Any] = summary or {}
        flat: dict[str, Any] = flatten_dict_data(span)
        related: list[dict[str, Any]] = [flat.copy(), *(flatten_dict_data(item) for item in related_spans)]
        related = [item for item in related if item.get("attributes.span_type") in cls.RELATED_SPAN_TYPES]
        sessions: list[dict[str, Any]] = [
            item for item in related if item.get("attributes.span_type") == RumSpanType.SESSION.value
        ]
        views: list[dict[str, Any]] = [
            item for item in related if item.get("attributes.span_type") == RumSpanType.VIEW.value
        ]
        flat.update(max(sessions, key=lambda item: get_safe_number(item.get("end_time")), default={}))

        user_key = "attributes.user.id"
        if not flat.get(user_key):
            latest_user_span: dict[str, Any] = max(
                (item for item in related if item.get(user_key)),
                key=lambda item: get_safe_number(item.get("end_time")),
                default={},
            )
            flat[user_key] = latest_user_span.get(user_key)

        start_time: int | float | None
        end_time: int | float | None
        start_time, end_time = session_time_range(sessions)
        summary_start: int | float | None = get_safe_number(summary_data.get("start_time"), None)
        summary_end: int | float | None = get_safe_number(summary_data.get("end_time"), None)
        observed: list[dict[str, Any]] = [
            flat,
            *related,
            *([{"start_time": summary_start}] if summary_start is not None else []),
            *([{"end_time": summary_end}] if summary_end is not None else []),
        ]
        lifecycle: Lifecycle = resolve_lifecycle(observed, start_time, end_time)

        seen_view_ids: set[str] = set()
        ordered_views = sorted(
            (view for view in views if get_safe_number(view.get("start_time"), None) is not None),
            key=lambda view: get_safe_number(view["start_time"]),
        )
        enter_url_template: Any = ordered_views[0].get("attributes.view.url_template") if ordered_views else None
        exit_url_template: Any = None
        for view in ordered_views:
            view_id = view.get("attributes.view.id")
            if isinstance(view_id, str) and view_id:
                if view_id in seen_view_ids:
                    continue
                seen_view_ids.add(view_id)
            exit_url_template = view.get("attributes.view.url_template")

        flat.update(
            {
                "span_name": flat.get("span_name") if sessions else RumSpanType.SESSION.value,
                "attributes.span_type": RumSpanType.SESSION.value,
                "start_time": start_time,
                "end_time": end_time,
                "close_reason": "normal" if end_time is not None else None,
                "close_time": end_time,
                "duration": lifecycle.duration,
                "is_active": lifecycle.is_active,
                "enter_url_template": enter_url_template,
                "exit_url_template": exit_url_template,
                "view_count": len(seen_view_ids),
            }
        )
        for field in ("duration", "is_active", *cls.COUNT_FIELDS):
            if summary_data.get(field) is not None:
                flat[field] = summary_data[field]
        for field in ("enter_url_template", "exit_url_template"):
            if flat[field] is None:
                flat[field] = summary_data.get(field)
        return flat

"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import gzip
import json
from copy import deepcopy
from unittest.mock import MagicMock

import pytest
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIRequestFactory

from bkmonitor.data_source.format import flatten_dict_data
from bkmonitor.data_source.unify_query.builder import QueryHelper
from bkmonitor.data_source.utils.apm import FilterOperator, TraceDatasourceTarget
from bkmonitor.iam import ActionEnum, ResourceEnum
from bkmonitor.views.renderers import MonitorJSONRenderer
from rum_web.handlers.builder.span import build as build_span
from rum_web.handlers.builder.timeline import build as build_timeline
from rum_web.handlers.builder.timeline import summary as build_timeline_summary
from rum_web.handlers.level.span import SpanLevelHandler
from rum_web.models.application import Application
from rum_web.query.resources import RumTimelineResource
from rum_web.query.serializers import RumTimelineRequestSerializer
from rum_web.query.views import SearchViewSet
from semconv.rum.trace import SpanSpec


def _span(span_id, span_type, start_time=1_000_000, view_id="view-1", attrs=None, **root):
    attributes = {"span_type": span_type, "session.id": "session-1", **(attrs or {})}
    if view_id is not None:
        attributes["view.id"] = view_id
    return {
        "span_id": span_id,
        "span_name": span_id,
        "start_time": start_time,
        "end_time": start_time,
        "elapsed_time": 0,
        "attributes": attributes,
        **root,
    }


def _view(span_id="view-span-1", view_id="view-1", attrs=None, **root):
    return _span(span_id, "view", view_id=view_id, attrs={"view.phase": "start", **(attrs or {})}, **root)


def _handler():
    target = TraceDatasourceTarget.build(bk_biz_id=2, app_name="rum-demo", table_id="bk_rum.demo.span")
    return SpanLevelHandler([target])


class TestTimelineRequest:
    @pytest.mark.parametrize("scope", [{"session_id": "session-1"}, {"view_id": "view-1"}])
    def test_accepts_one_scope_without_time_window(self, scope):
        serializer = RumTimelineRequestSerializer(data={"bk_biz_id": 2, "app_name": "rum-demo", **scope})
        assert serializer.is_valid(), serializer.errors
        assert serializer.validated_data == {"bk_biz_id": 2, "app_name": "rum-demo", **scope}

    @pytest.mark.parametrize(
        "scope",
        [
            {},
            {"session_id": "session-1", "view_id": "view-1"},
            {"session_id": ""},
            {"view_id": " "},
            {"session_id": None},
        ],
    )
    def test_rejects_missing_ambiguous_or_empty_scope(self, scope):
        serializer = RumTimelineRequestSerializer(data={"bk_biz_id": 2, "app_name": "rum-demo", **scope})
        assert not serializer.is_valid()

    def test_protocol_only_exposes_application_and_scope(self):
        assert set(RumTimelineRequestSerializer().fields) == {"bk_biz_id", "app_name", "session_id", "view_id"}


class TestTimelineResource:
    @pytest.mark.parametrize("scope", [{"session_id": "session-1"}, {"view_id": "view-1"}])
    def test_uses_application_table_and_retention(self, mocker, scope):
        application = MagicMock(
            bk_biz_id=2, app_name="rum-demo", span_result_table_id="bk_rum.authorized.span", retention_days=14
        )
        get_application = mocker.patch("rum_web.query.resources._get_application", return_value=application)
        handler = MagicMock()
        handler.timeline.return_value = {"start_time": None, "end_time": None, "tree": [], "records": []}
        create = mocker.patch("rum_web.query.resources.SpanLevelHandler", return_value=handler)

        result = RumTimelineResource().perform_request({"bk_biz_id": 2, "app_name": "rum-demo", **scope})

        get_application.assert_called_once_with(2, "rum-demo")
        create.assert_called_once()
        (targets,) = create.call_args.args
        assert len(targets) == 1
        assert targets[0].table_id == "bk_rum.authorized.span"
        assert targets[0].retention == 14
        assert targets[0].app.bk_biz_id == 2
        assert targets[0].app.app_name == "rum-demo"
        handler.timeline.assert_called_once_with(session_id=scope.get("session_id"), view_id=scope.get("view_id"))
        assert result == handler.timeline.return_value

    def test_post_route_and_application_view_permission(self, mocker):
        routes = [route for route in SearchViewSet.resource_routes if route.endpoint == "timeline"]
        assert len(routes) == 1
        assert routes[0].method.upper() == "POST"
        assert routes[0].resource_class is RumTimelineResource

        permission = mocker.patch("rum_web.query.views.InstanceActionForDataPermission")
        view = SearchViewSet()
        view.action = "timeline"
        assert view.get_permissions() == [permission.return_value]
        permission.assert_called_once_with(
            "app_name",
            [ActionEnum.VIEW_RUM_APPLICATION],
            ResourceEnum.RUM_APPLICATION,
            get_instance_id=Application.get_application_id_by_app_name,
        )

    @pytest.mark.parametrize(
        ("accept_encoding", "compressed"),
        [(None, False), ("br, gzip", True), ("identity", False), ("gzip;q=0", False), ("gzip;q=0.5, identity", False)],
    )
    def test_timeline_negotiates_gzip(self, mocker, accept_encoding, compressed):
        from rum_web.query.urls import router

        payload = {
            "records": [{"span_id": str(index), "origin_data": {"span_name": "repeated"}} for index in range(50)]
        }
        mocker.patch.object(RumTimelineResource, "request", return_value=payload)
        mocker.patch.object(SearchViewSet, "get_permissions", return_value=[])
        mocker.patch.object(SearchViewSet, "renderer_classes", [MonitorJSONRenderer])
        headers = {"HTTP_ACCEPT_ENCODING": accept_encoding} if accept_encoding is not None else {}
        request = APIRequestFactory().post("/rum/search/timeline/", {}, format="json", **headers)

        timeline_view = next(pattern.callback for pattern in router.urls if pattern.name == "search-timeline")
        response = timeline_view(request)
        response.render()

        assert response.status_code == 200
        assert "Accept-Encoding" in response["Vary"]
        assert response.get("Content-Encoding") == ("gzip" if compressed else None)
        body = gzip.decompress(response.content) if compressed else response.content
        assert json.loads(body)["data"] == payload


class TestTimelineBuilder:
    def test_sorts_views_and_children_with_action_affinity(self):
        spans = [
            _view("view-span-2", "view-2", start_time=2_000_000),
            _span("cross-view", "resource", 2_010_000, "view-2", {"action.ids": ["action-1"]}),
            _span("cross-view-legacy", "resource", 2_020_000, "view-2", {"action.id": "action-1"}),
            _span("resource-2", "resource", 1_040_000, attrs={"action.ids": ["action-1", "action-2"]}),
            _span("action", "action", 1_020_000, attrs={"action.id": "action-1"}),
            _span("action-2", "action", 1_045_000, attrs={"action.id": "action-2"}),
            _span("resource-1", "resource", 1_030_000, attrs={"action.ids": ["action-1"]}),
            _span("long-task", "long_task", 1_010_000, attrs={"action.ids": ["action-1"]}),
            _span("error", "error", 1_050_000, attrs={"action.ids": ["action-1"]}),
            _span("custom", "custom", 1_060_000),
            _span("websocket", "websocket", 1_070_000),
            _view(start_time=1_000_000),
        ]

        result = build_timeline(spans)

        assert result["tree"] == [
            {
                "span_id": "view-span-1",
                "children": [
                    {
                        "span_id": "action",
                        "children": [
                            {"span_id": "long-task"},
                            {"span_id": "resource-1"},
                            {"span_id": "resource-2"},
                            {"span_id": "error"},
                        ],
                    },
                    {"span_id": "action-2", "children": [{"span_id": "resource-2"}]},
                    {"span_id": "custom"},
                    {"span_id": "websocket"},
                ],
            },
            {
                "span_id": "view-span-2",
                "children": [{"span_id": "cross-view"}, {"span_id": "cross-view-legacy"}],
            },
        ]
        assert {record["span_id"] for record in result["records"]} == {span["span_id"] for span in spans}

    def test_projects_event_fields_without_exposing_detail_payloads(self):
        resource = _span(
            "resource",
            "resource",
            attrs={
                "action.id": "legacy-action",
                "action.ids": ["action-1"],
                "outcome.type": "failure",
                "resource.type": "fetch",
                "resource.url": "https://example.com/legacy",
                "url.full": "https://example.com/orders",
                "resource.size": 0,
                "http.request.method": "POST",
                "http.response.status_code": 200,
            },
            status={"code": 0, "message": "ignored"},
            links=[{"trace_id": "first", "span_id": "hidden"}, {"trace_id": "second"}],
            resource={"url": "https://example.com/legacy-resource"},
        )
        action = _span(
            "action",
            "action",
            attrs={
                "action.id": "action-1",
                "action.type": "click",
                "action.target.tag": "button",
                "action.frustration.type": "dead_click",
                "action.target.selector": "button.submit",
                "action.target.path": ["button.submit"],
            },
        )
        long_task = _span(
            "long",
            "long_task",
            attrs={
                "action.ids": ["action-1"],
                "long_task.entry_type": "long-animation-frame",
                "long_task.blocking_duration": 0,
            },
            events=[
                {"attributes": {"long_task.script.duration": 12}},
                {
                    "attributes": {
                        "long_task.script.source_url": "https://example.com/main.js",
                        "long_task.script.duration": 0,
                        "long_task.script.function_name": "hidden",
                    }
                },
            ],
        )
        error = _span(
            "error",
            "error",
            attrs={
                "action.ids": ["action-1"],
                "blank_screen.id": "bs-1",
                "code.filepath": "dashboard.js",
                "code.lineno": 142,
                "code.column": 18,
                "error.source": "window.error",
            },
            events=[{"attributes": {"exception.type": "TypeError", "exception.stacktrace": "hidden"}}],
        )
        websocket = _span(
            "websocket",
            "websocket",
            attrs={"websocket.connection.id": "ws-1", "websocket.close.reason": "ignored"},
        )
        custom = _span("custom", "custom", status={"code": 2, "message": "Refresh failed"})
        view = _view(attrs={"view.version": 42})
        spans = [view, resource, action, long_task, error, websocket, custom]
        before = deepcopy(spans)

        records = {record["span_id"]: record for record in build_timeline(spans)["records"]}

        assert records[view["span_id"]]["origin_data"]["attributes"] == {
            "span_type": "view",
            "session.id": "session-1",
            "view.id": "view-1",
        }
        assert records["resource"] == {
            "span_id": "resource",
            "origin_data": {
                "span_name": "resource",
                "start_time": 1_000_000,
                "elapsed_time": 0,
                "attributes": {
                    "span_type": "resource",
                    "session.id": "session-1",
                    "view.id": "view-1",
                    "action.id": "legacy-action",
                    "action.ids": ["action-1"],
                    "resource.type": "fetch",
                    "url.full": "https://example.com/orders",
                    "resource.size": 0,
                    "http.request.method": "POST",
                    "http.response.status_code": 200,
                },
                "status": {"code": 0},
                "links": [{"trace_id": "first"}],
            },
        }
        assert records["action"]["origin_data"]["attributes"] == {
            "span_type": "action",
            "session.id": "session-1",
            "view.id": "view-1",
            "action.id": "action-1",
            "action.type": "click",
            "action.target.tag": "button",
            "action.frustration.type": "dead_click",
            "action.target.selector": "button.submit",
            "action.target.path": ["button.submit"],
        }
        assert records["action"]["origin_data"]["status"] == {}
        long_origin = records["long"]["origin_data"]
        assert long_origin["attributes"] == {
            "span_type": "long_task",
            "session.id": "session-1",
            "view.id": "view-1",
            "action.ids": ["action-1"],
            "long_task.entry_type": "long-animation-frame",
            "long_task.blocking_duration": 0,
        }
        assert long_origin["events"] == [
            {
                "attributes": {
                    "long_task.script.source_url": "https://example.com/main.js",
                    "long_task.script.duration": 0,
                }
            }
        ]
        assert records["error"]["origin_data"]["attributes"] == {
            "span_type": "error",
            "session.id": "session-1",
            "view.id": "view-1",
            "action.ids": ["action-1"],
            "blank_screen.id": "bs-1",
            "code.filepath": "dashboard.js",
            "code.lineno": 142,
            "code.column": 18,
            "error.source": "window.error",
        }
        assert records["websocket"]["origin_data"]["attributes"] == {
            "span_type": "websocket",
            "session.id": "session-1",
            "view.id": "view-1",
            "websocket.connection.id": "ws-1",
        }
        assert "events" not in records["error"]["origin_data"]
        assert records["error"]["sections"] == [
            {
                "key": "key_info",
                "type": "summary_cards",
                "data": {"error_type": {"events.attributes.exception.type": "TypeError"}},
            }
        ]
        assert records["custom"]["origin_data"]["status"] == {"code": 2, "message": "Refresh failed"}
        assert spans == before

    def test_keeps_unmatched_members_and_actions_on_the_view(self):
        spans = [
            _view(),
            _span("other-action", "action", 1_015_000, attrs={"action.id": "action-2"}),
            _span("action", "action", 1_020_000, attrs={"action.id": "action-1"}),
            _span("legacy-resource", "resource", 1_025_000, attrs={"action.id": "action-1"}),
            _span("legacy-custom", "custom", 1_026_000, attrs={"action.id": "action-1"}),
            _span("owned-error", "error", 1_030_000, attrs={"action.id": "action-2", "action.ids": ["action-1"]}),
            _span("loose-error", "error", 1_040_000, attrs={"action.ids": ["missing"]}),
            _span("no-action", "long_task", 1_045_000, attrs={"action.id": "action-1", "action.ids": []}),
            _span("plain", "long_task", 1_050_000),
            _span("new-custom", "custom", 1_055_000, attrs={"action.ids": ["action-1"]}),
        ]

        result = build_timeline(spans)

        assert result["tree"] == [
            {
                "span_id": "view-span-1",
                "children": [
                    {"span_id": "other-action"},
                    {
                        "span_id": "action",
                        "children": [
                            {"span_id": "legacy-resource"},
                            {"span_id": "legacy-custom"},
                            {"span_id": "owned-error"},
                        ],
                    },
                    {"span_id": "loose-error"},
                    {"span_id": "no-action"},
                    {"span_id": "plain"},
                    {"span_id": "new-custom"},
                ],
            }
        ]

    def test_sorts_views_by_minimum_snapshot_start_and_uses_earliest_end_for_node(self):
        spans = [
            _view("other-view", "view-2", start_time=3000, end_time=4000),
            _view("view-update", start_time=500, end_time=6000, attrs={"view.phase": "update"}),
            _view("view-start", start_time=4000, end_time=5000),
        ]

        result = build_timeline(spans)

        assert result["tree"] == [{"span_id": "view-start"}, {"span_id": "other-view"}]
        assert [(record["span_id"], record["origin_data"]["start_time"]) for record in result["records"]] == [
            ("view-start", 500),
            ("other-view", 3000),
        ]

    def test_missing_view_timestamps_omit_lifecycle_fields(self):
        view = _view(start_time=None, end_time=None, attrs={"view.loading_time": 100})
        (record,) = build_timeline([view])["records"]
        key_info = next(section for section in record["sections"] if section["key"] == "key_info")
        assert "duration" not in key_info["data"]

    def test_snapshot_selection_uses_end_time_for_node_and_display(self, mocker):
        mocker.patch("rum_web.handlers.builder.lifecycle.time.time", return_value=5 * 3600)
        first = _view("view-first", start_time=1000, end_time=2000)
        middle = _view("view-middle", start_time=1000, end_time=3000, attrs={"view.loading_time": 100})
        latest = _view("view-last", start_time=1000, end_time=4000, attrs={"view.loading_time": 200})

        result = build_timeline([latest, middle, first])

        assert result["tree"] == [{"span_id": "view-first"}]
        (record,) = result["records"]
        assert record["span_id"] == first["span_id"]
        assert record["origin_data"]["start_time"] == first["start_time"]
        assert "overview" not in record
        key_info = next(section for section in record["sections"] if section["key"] == "key_info")
        assert key_info["data"] == {
            "duration": {"duration": 3000, "is_active": False},
            "loading": {"attributes.view.loading_time": 200},
        }

    @pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
    def test_tied_view_snapshots_agree_across_detail_and_timeline(self, mocker, reverse):
        from rum_web.handlers.level.view import ViewLevelHandler

        navigation = {"view.loading_type": "initial_load", "timing.start_time": 0, "timing.fetch_start": 5}
        loaded = {**navigation, "view.loading_time": 820, "timing.dom_complete": 680}
        first = _view("start-span", attrs=navigation)
        latest = _view("end-span", attrs={**loaded, "view.phase": "end"})
        snapshots = [first, _view("update-span", attrs={**loaded, "view.phase": "update"}), latest]
        if reverse:
            snapshots.reverse()

        handler = ViewLevelHandler(_handler().query.data_sources)
        mocker.patch.object(
            handler.query.raw_query, "query_list", side_effect=lambda **kwargs: snapshots[: kwargs["limit"]]
        )
        mocker.patch.object(handler.query, "query_summary", return_value={})
        detail = handler.record_detail("view-1")
        timeline = build_timeline(snapshots)

        assert detail["span_id"] == snapshots[0]["span_id"]
        assert detail["origin_data"]["attributes"]["view.id"] == "view-1"
        assert detail["origin_data"]["attributes"]["view.loading_time"] == 820
        assert detail["origin_data"]["attributes"]["timing.dom_complete"] == 680
        assert detail["origin_data"]["attributes"]["timing.start_time"] == 0
        assert "span_type" not in detail["origin_data"]["attributes"]
        assert timeline["tree"] == [{"span_id": "start-span"}]
        (node,) = timeline["records"]
        assert node["origin_data"]["span_name"] == first["span_name"]
        assert node["origin_data"]["attributes"]["view.loading_type"] == "initial_load"
        timing = next(section for section in node["sections"] if section["key"] == "loading_timing")
        assert "phases" not in timing["data"]
        assert timing["data"]["groups"]
        for record in (detail, node):
            key_info = next(section for section in record["sections"] if section["key"] == "key_info")
            assert key_info["data"]["duration"]["is_active"] is False
            assert key_info["data"]["loading"]["attributes.view.loading_time"] == 820
            timing = next(section for section in record["sections"] if section["key"] == "loading_timing")
            assert {point["key"]: point["value"] for point in timing["data"]["milestones"]}["dom_complete"] == 680

    @pytest.mark.parametrize(
        "first_start,latest_start,expected_order",
        [
            (1200, None, ["other-view", "view-first"]),
            (1200, "invalid", ["other-view", "view-first"]),
            (1200, "NaN", ["other-view", "view-first"]),
            (1200, float("inf"), ["other-view", "view-first"]),
            (1200, float("-inf"), ["other-view", "view-first"]),
            (1200, 0, ["view-first", "other-view"]),
            (None, "invalid", ["view-first", "other-view"]),
        ],
        ids=["missing", "invalid", "nan", "positive-inf", "negative-inf", "zero", "all-invalid"],
    )
    def test_view_sort_ignores_invalid_snapshot_starts_and_preserves_zero(
        self, first_start, latest_start, expected_order
    ):
        spans = [
            _view("view-first", start_time=first_start, end_time=3000),
            _view("view-update", start_time=latest_start, end_time=4000),
            _view("other-view", "view-2", start_time=1000),
        ]

        result = build_timeline(spans)

        assert result["tree"] == [{"span_id": span_id} for span_id in expected_order]
        assert [record["span_id"] for record in result["records"]] == expected_order

    @pytest.mark.parametrize("flatten", [False, True])
    def test_collapses_view_snapshots_into_projected_record(self, mocker, flatten):
        canonical = _view("view-first", start_time=1_020_000)
        latest = _view("view-last", start_time=1_100_000, end_time=1_100_000)
        latest["attributes"].update({"view.phase": "end", "view.loading_time": 75})
        old_vital = _span("vital-old", "vital", 1_040_000, attrs={"vital.metric": "lcp", "vital.value": 32})
        new_vital = _span("vital-new", "vital", 1_090_000, attrs={"vital.metric": "lcp", "vital.value": 52})
        cls = _span("cls", "vital", attrs={"vital.metric": "cls", "vital.value": 0})
        spans = [latest, old_vital, canonical, new_vital, cls]
        if flatten:
            spans = [flatten_dict_data(span) for span in spans]
            canonical = flatten_dict_data(canonical)
        before = deepcopy(spans)

        result = build_timeline(spans)

        assert result["tree"] == [{"span_id": "view-first"}]
        assert len(result["records"]) == 1
        assert spans == before
        (record,) = result["records"]
        assert record["origin_data"] == {
            "span_name": canonical["span_name"],
            "start_time": canonical["start_time"],
            "elapsed_time": 0,
            "attributes": {"span_type": "view", "session.id": "session-1", "view.id": "view-1"},
            "status": {},
        }
        vitals = next(section["data"] for section in record["sections"] if section["key"] == "web_vitals")
        assert set(vitals) == {"lcp", "cls"}
        assert vitals["lcp"]["attributes.vital.value"] == 52
        assert vitals["cls"]["attributes.vital.value"] == 0
        assert set(vitals["cls"]) == {"attributes.vital.value", "display.rating_config", "hover"}

        handler = _handler()
        mocker.patch.object(handler.query, "query_detail", return_value=canonical)
        mocker.patch.object(handler.query, "query_list", return_value=spans)
        assert handler.record_detail("view-first") == build_span(canonical, spans)

    def test_excludes_orphans_and_vitals(self):
        spans = [
            _view(),
            _span("orphan", "resource", view_id="absent"),
            _span("no-view", "action", view_id=None),
            _span("vital", "vital", attrs={"vital.metric": "lcp", "vital.value": 15}),
            {"attributes": {"span_type": "action", "view.id": "view-1"}},
        ]

        result = build_timeline(spans)

        assert result["tree"] == [{"span_id": "view-span-1"}]
        assert [record["span_id"] for record in result["records"]] == ["view-span-1"]

    def test_repeated_span_ids_only_create_one_node_and_detail(self):
        view = _view()
        resource = _span("resource", "resource", 1_010_000)

        result = build_timeline([view, resource, deepcopy(view), deepcopy(resource)])

        assert result["tree"] == [{"span_id": "view-span-1", "children": [{"span_id": "resource"}]}]
        assert [record["span_id"] for record in result["records"]] == ["view-span-1", "resource"]

    @pytest.mark.parametrize(
        "phases,expected_start,expected_end",
        [
            ([("start", 100), ("rotate", 50), ("end", 200), ("end", 300)], 50, 300),
            ([("start", 100)], 100, None),
            ([("end", 300)], None, 300),
            ([], None, None),
        ],
    )
    def test_session_boundaries_only_use_session_lifecycle(self, phases, expected_start, expected_end):
        spans = [
            _span(f"session-{index}", "session", timestamp, None, {"session.phase": phase})
            for index, (phase, timestamp) in enumerate(phases)
        ]
        spans.append(_view())

        result = build_timeline(spans)

        assert result["start_time"] == expected_start
        assert result["end_time"] == expected_end
        assert [record["span_id"] for record in result["records"]] == ["view-span-1"]

    def test_empty_query_is_stable(self):
        assert build_timeline([]) == {"start_time": None, "end_time": None, "tree": [], "records": []}


class TestTimelineHandler:
    @pytest.mark.parametrize("scope", [{}, {"session_id": ""}, {"view_id": ""}])
    def test_missing_id_does_not_query_storage(self, mocker, scope):
        handler = _handler()
        query = mocker.patch.object(handler.query, "query_timeline")

        with pytest.raises(ValidationError, match="至少提供一个"):
            handler.timeline(**scope)

        query.assert_not_called()

    def test_session_skips_views_without_span_id(self, mocker):
        handler = _handler()
        missing_id = _view(view_id="missing-id", start_time=1_010_000)
        del missing_id["span_id"]
        empty_id = _view("", "empty-id", start_time=1_020_000)
        start = _span("session-start", "session", 1_000_000, None, {"session.phase": "start"})
        end = _span("session-end", "session", 1_500_000, None, {"session.phase": "end"})
        first = _view(start_time=1_100_000)
        resource = _span("resource", "resource", 1_200_000)
        query = mocker.patch.object(
            handler.query, "query_timeline", return_value=[start, missing_id, empty_id, first, resource, end]
        )

        result = handler.timeline(session_id="session-1")

        assert result["tree"] == [{"span_id": "view-span-1", "children": [{"span_id": "resource"}]}]
        assert [record["span_id"] for record in result["records"]] == ["view-span-1", "resource"]
        query.assert_called_once()

    @pytest.mark.parametrize("scope", [{"session_id": "session-1"}, {"view_id": "view-1"}])
    def test_merges_query_groups_with_a_global_span_limit(self, mocker, scope):
        handler = _handler()
        late_view_id = "view-2" if "session_id" in scope else "view-1"
        snapshots = [_view(), _view("view-after-limit", late_view_id, start_time=1_030_000)]
        errors = [_span("z-error-after-limit", "error", 1_030_000)]
        members = [
            *(_span(f"resource-{index}", "resource", 1_010_000 + index) for index in range(9998)),
            _span("resource-at-limit", "resource", 1_030_000),
            _span("resource-after-limit", "resource", 1_040_000),
        ]
        execute = mocker.patch.object(QueryHelper, "query", side_effect=[snapshots, errors, members])
        total = mocker.patch.object(handler.query, "query_total")

        result = handler.timeline(**scope)

        assert len(result["records"]) == 10000
        span_ids = {record["span_id"] for record in result["records"]}
        assert "resource-at-limit" in span_ids
        assert span_ids.isdisjoint({"view-after-limit", "resource-after-limit", "z-error-after-limit"})
        assert result["end_time"] == 1030
        assert execute.call_count == 3
        scope_key, scope_id = next(iter(scope.items()))
        scope_field = "attributes.session.id" if scope_key == "session_id" else "attributes.view.id"
        scope_filter = {f"{scope_field}__eq": [scope_id]}
        lifecycle_types = ["session", "view", "vital"] if scope_key == "session_id" else ["view", "vital"]
        expected_filters = (
            {"attributes.span_type__eq": lifecycle_types},
            {"attributes.span_type__eq": ["error", "long_task"]},
            {
                "__q_to_dict_or": [
                    {"attributes.span_type__neq": ["session", "view", "vital", "error", "long_task"]},
                    {"attributes.span_type__nexists": [""]},
                ]
            },
        )
        time_ranges = set()
        for call, type_filter in zip(execute.call_args_list, expected_filters, strict=True):
            body = call.kwargs["query_body"]
            (config,) = body["query_configs"]
            assert config["filter_dict"] == {**scope_filter, **type_filter}
            assert body["limit"] == 10000
            assert body["offset"] == 0
            assert body["order_by"] == ["start_time", "span_id"]
            time_ranges.add((body["start_time"], body["end_time"]))
        assert len(time_ranges) == 1
        total.assert_not_called()
        assert "duration" in result and "status" in result

    def test_record_detail_and_timeline_reuse_vital_data(self, mocker):
        handler = _handler()
        mocker.patch.object(handler, "RELATED_SPAN_LIMIT", 5)
        first = _view()
        latest = _view("latest", start_time=1_200_000, end_time=1_200_000)
        latest["attributes"]["view.phase"] = "end"
        spans = [
            first,
            _view("middle", start_time=1_020_000),
            _span("fcp", "vital", 1_050_000, attrs={"vital.metric": "fcp", "vital.value": 25}),
            _span("lcp", "vital", 1_100_000, attrs={"vital.metric": "lcp", "vital.value": 50}),
            latest,
        ]

        def query_records(**kwargs):
            sort = kwargs.get("sort") or handler.query.DEFAULT_SORT
            records = sorted(spans, key=lambda span: span["end_time"], reverse=sort[0].startswith("-"))
            return records[kwargs["offset"] : kwargs["offset"] + kwargs["limit"]]

        query = mocker.patch.object(handler.query, "query_list", side_effect=query_records)
        timeline_query = mocker.patch.object(handler.query, "query_timeline", return_value=spans)
        mocker.patch.object(handler.query, "query_detail", return_value=first)

        timeline = handler.timeline(session_id="session-1")
        detail = handler.record_detail("view-span-1")

        (record,) = timeline["records"]
        assert record["span_id"] == detail["span_id"]
        assert "overview" in detail and "overview" not in record
        for span_record in (record, detail):
            web_vitals = next(section for section in span_record["sections"] if section["key"] == "web_vitals")
            assert web_vitals["data"]["fcp"]["attributes.vital.value"] == 25
            assert web_vitals["data"]["lcp"]["attributes.vital.value"] == 50
        timeline_query.assert_called_once()
        query.assert_called_once()
        assert query.call_args.kwargs["offset"] == 0

    @pytest.mark.parametrize(
        ("now", "session_status", "second_active"), [(4, "active", True), (4 * 3600 + 4, "expired", False)]
    )
    def test_session_timeline_reports_activity_per_view(self, mocker, now, session_status, second_active):
        handler = _handler()
        mocker.patch("rum_web.handlers.builder.lifecycle.time.time", return_value=now)
        spans = [
            _span("session", "session", view_id=None, attrs={"session.phase": "start"}),
            _view("first"),
            _view("closed", attrs={"view.phase": "end"}, end_time=2_000_000),
            _view("second", "view-2", start_time=3_000_000),
        ]
        mocker.patch.object(handler.query, "query_timeline", return_value=spans)

        result = handler.timeline(session_id="session-1")

        assert result["status"] == session_status
        assert {
            record["span_id"]: section["data"]["duration"]
            for record in result["records"]
            for section in record["sections"]
            if section["key"] == "key_info"
        } == {
            "first": {"duration": 1_000_000, "is_active": False},
            "second": {"duration": 0, "is_active": second_active},
        }

    @pytest.mark.parametrize("ended", [False, True])
    def test_single_view_uses_snapshot_start_and_end(self, mocker, ended):
        handler = _handler()
        mocker.patch("rum_web.handlers.builder.timeline.time.time", return_value=2)
        first = _view(start_time=1_234_000)
        middle = _view("middle", start_time=1_100_000, end_time=1_650_000, attrs={"view.phase": "update"})
        latest = _view("latest", start_time=1_800_000)
        latest["attributes"]["view.phase"] = "end" if ended else "update"
        mocker.patch.object(handler.query, "query_timeline", return_value=[first, middle, latest])

        result = handler.timeline(view_id="view-1")

        assert result["start_time"] == 1100
        assert result["end_time"] == 1800
        assert result["duration"] == 700
        assert result["status"] == ("ended" if ended else "active")
        assert result["tree"] == [{"span_id": "view-span-1"}]
        key_info = next(section for section in result["records"][0]["sections"] if section["key"] == "key_info")
        assert key_info["data"]["duration"]["is_active"] is (not ended)

    @pytest.mark.parametrize("scope", [{"session_id": "absent"}, {"view_id": "absent"}])
    def test_missing_record_returns_not_found(self, mocker, scope):
        handler = _handler()
        mocker.patch.object(handler.query, "query_timeline", return_value=[])
        with pytest.raises(ValidationError, match="记录不存在"):
            handler.timeline(**scope)

    def test_partial_view_history_excludes_earlier_member_from_start(self, mocker):
        handler = _handler()
        view = _view(start_time=1_500_000, end_time=1_500_000)
        view["attributes"]["view.phase"] = "end"
        member = _span("resource", "resource", start_time=1_000_000)
        mocker.patch.object(handler.query, "query_timeline", return_value=[member, view])

        result = handler.timeline(view_id="view-1")

        assert result["start_time"] == result["end_time"] == 1500
        assert result["status"] == "ended"


class TestTimelineSummary:
    @pytest.mark.parametrize(
        "start,end,observed_start,observed_end,age,status,expected_end,duration",
        [
            (100, 1600, 0, 2000, 5 * 3600, "ended", 1600, 1.5),
            (100, None, 0, 2000, 4 * 3600 - 1, "active", 2000, 1.9),
            (100, None, 0, 2000, 4 * 3600, "expired", 2000, 1.9),
            (None, None, 100, 2100, 4 * 3600, "expired", 2100, 2),
            (None, 1600, 0, 2000, 3600, "ended", 1600, 1.6),
            (100, None, 500, 2000, 5 * 3600, "expired", 2000, 1.9),
            (None, None, 100, 2100, 3600, "active", 2100, 2),
            (0, 0, 0, 0, 0, "ended", 0, 0),
        ],
    )
    def test_duration_and_status(
        self, mocker, start, end, observed_start, observed_end, age, status, expected_end, duration
    ):
        origin = start if start is not None else observed_start or 0
        mocker.patch("rum_web.handlers.builder.timeline.time.time", return_value=origin / 1_000_000 + age)

        result = build_timeline_summary([{"start_time": observed_start, "end_time": observed_end}], start, end)

        assert result == {
            "start_time": (start if start is not None else observed_start) / 1000,
            "end_time": expected_end / 1000,
            "duration": duration,
            "status": status,
        }

    @pytest.mark.parametrize("scope", [{"session_id": "session-1"}, {"view_id": "view-1"}])
    def test_handler_uses_raw_spans_including_records_outside_tree(self, mocker, scope):
        handler = _handler()
        mocker.patch("rum_web.handlers.builder.timeline.time.time", return_value=2)
        spans = [
            _view(),
            _span("vital", "vital", 1_010_000, attrs={"vital.metric": "fcp", "vital.value": 50}, end_time=1_050_000),
        ]
        query = mocker.patch.object(handler.query, "query_timeline", return_value=spans)

        result = handler.timeline(**scope)

        query.assert_called_once()
        assert result["duration"] == 50
        assert result["status"] == "active"
        assert result["start_time"] == 1000
        assert result["end_time"] == 1050
        assert [record["span_id"] for record in result["records"]] == ["view-span-1"]

    @pytest.mark.parametrize("ended", [False, True])
    def test_handler_uses_session_lifecycle(self, mocker, ended):
        handler = _handler()
        mocker.patch("rum_web.handlers.builder.timeline.time.time", return_value=2)
        spans = [
            _span("start", "session", 1_000_000, None, {"session.phase": "start"}),
            _view(start_time=1_100_000),
            _span("resource", "resource", 1_300_000, end_time=1_500_000),
        ]
        if ended:
            spans.append(_span("end", "session", 1_600_000, None, {"session.phase": "end"}))
        mocker.patch.object(handler.query, "query_timeline", return_value=spans)

        result = handler.timeline(session_id="session-1")

        assert result["duration"] == (600 if ended else 500)
        assert result["status"] == ("ended" if ended else "active")
        assert result["start_time"] == 1000
        assert result["end_time"] == (1600 if ended else 1500)

    @pytest.mark.parametrize("scope", [{"session_id": "session-1"}, {"view_id": "view-1"}])
    @pytest.mark.parametrize("ended", [False, True])
    def test_lifecycle_end_precedes_observed_end_after_expiration(self, mocker, scope, ended):
        handler = _handler()
        mocker.patch("rum_web.handlers.builder.timeline.time.time", return_value=1 + 4 * 3600)
        view = _view(end_time=1_100_000)
        spans = [view, _span("resource", "resource", 1_200_000, end_time=1_300_000)]
        expected_end = 1300
        if ended:
            if "session_id" in scope:
                spans.append(_span("session-end", "session", 1_150_000, None, {"session.phase": "end"}))
                expected_end = 1150
            else:
                view["attributes"]["view.phase"] = "end"
                expected_end = 1100
        mocker.patch.object(handler.query, "query_timeline", return_value=spans)

        result = handler.timeline(**scope)

        assert result["start_time"] == 1000
        assert result["end_time"] == expected_end
        assert result["duration"] == expected_end - 1000
        assert result["status"] == ("ended" if ended else "expired")


class TestTimelineQuery:
    @pytest.mark.parametrize("encode_nested", [False, True])
    def test_session_loads_view_subtrees_with_projected_spans(self, mocker, encode_nested):
        start = _span("session-start", "session", 1_000_000, None, {"session.phase": "start"})
        end = _span("session-end", "session", 1_800_000, None, {"session.phase": "end"})
        first = _view(
            start_time=1_100_000,
            attrs={
                "view.url": "https://example.com",
                "view.loading_type": "initial_load",
                "view.loading_time": 60,
                "timing.start_time": 0,
                "timing.fetch_start": 5,
                "timing.response_start": 10,
                "timing.response_end": 25,
                "timing.dom_interactive": 35,
                "timing.load_event_start": 50,
            },
        )
        second = _view(
            "view-span-2",
            "view-2",
            start_time=1_500_000,
            attrs={
                "view.loading_type": "initial_load",
                "view.loading_time": 90,
                "timing.start_time": 0,
                "timing.fetch_start": 5,
                "timing.dom_complete": 80,
            },
        )
        old_vital = _span(
            "ttfb-old",
            "vital",
            1_650_000,
            "view-2",
            {"vital.id": "ttfb", "vital.version": 1, "vital.metric": "ttfb", "vital.value": 10},
        )
        new_vital = _span(
            "ttfb-new",
            "vital",
            1_550_000,
            "view-2",
            {
                "vital.id": "ttfb",
                "vital.version": 2,
                "vital.metric": "ttfb",
                "vital.value": 25,
            },
        )
        action = _span(
            "action-1-span",
            "action",
            start_time=1_150_000,
            attrs={"action.id": "action-1", "action.type": "click", "action.target.name": "Submit"},
        )
        resource = _span(
            "resource-1",
            "resource",
            start_time=1_200_000,
            attrs={"action.ids": ["action-1"], "url.full": "https://example.com/orders", "timing.response_end": 35},
            events=[{"attributes": {"exception.stacktrace": "ignored"}}],
            links=[{"trace_id": "related-trace"}],
        )
        websocket = _span(
            "websocket-1",
            "websocket",
            start_time=1_205_000,
            attrs={"websocket.connection.id": "ws-1"},
        )
        unknown = _span("unknown-type", "unknown", 1_210_000)
        untyped = _span("untyped", "custom", 1_220_000)
        del untyped["attributes"]["span_type"]
        scripts = [
            {
                "attributes": {
                    "long_task.script.source_url": "https://example.com/main.js",
                    "long_task.script.duration": 5,
                }
            }
        ]
        long_task = _span("long-task", "long_task", 1_600_000, "view-2", end_time=1_800_000, events=scripts)
        error = _span(
            "error",
            "error",
            1_700_000,
            "view-2",
            attrs={"blank_screen.id": "bs-1"},
            events=[{"attributes": {"exception.type": "TypeError", "exception.stacktrace": "hidden"}}],
        )
        spans = [
            start,
            first,
            second,
            old_vital,
            new_vital,
            action,
            resource,
            websocket,
            unknown,
            untyped,
            long_task,
            error,
            end,
        ]

        def query_raw(**params):
            (query,) = params["query_list"]
            fields = set(query["keep_columns"])
            conditions = query["conditions"]["field_list"]
            type_filters = [condition for condition in conditions if condition["field_name"] == "attributes.span_type"]
            rows = []
            for span in spans:
                span_type = span["attributes"].get("span_type")
                if not any(
                    (item["op"] == "eq" and span_type in item["value"])
                    or (item["op"] == "ne" and span_type is not None and span_type not in item["value"])
                    or (item["op"] == "nexisted" and span_type is None)
                    for item in type_filters
                ):
                    continue
                row = flatten_dict_data({key: value for key, value in span.items() if key not in {"events", "links"}})
                for field in {"events", "links"} & span.keys():
                    row[field] = json.dumps(span[field]) if encode_nested else span[field]
                rows.append({key: value for key, value in row.items() if key in fields})
            return {"list": rows}

        execute = mocker.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_raw",
            side_effect=query_raw,
        )

        result = _handler().timeline(session_id="session-1")

        expected = build_timeline(spans)
        expected.update(build_timeline_summary(spans, expected["start_time"], expected["end_time"]))
        assert result == expected
        records = {record["span_id"]: record for record in result["records"]}
        assert any(section["key"] == "loading_timing" for section in records["view-span-1"]["sections"])
        view_sections = {section["key"]: section["data"] for section in records["view-span-2"]["sections"]}
        assert view_sections["web_vitals"]["ttfb"]["attributes.vital.value"] == 25
        assert view_sections["loading_timing"]["total_duration"] == 90
        assert [milestone["field_name"] for milestone in view_sections["loading_timing"]["milestones"]] == [
            "attributes.timing.dom_complete"
        ]
        assert {"unknown-type", "untyped"} <= records.keys()
        assert records["view-span-1"]["origin_data"]["attributes"]["view.id"] == "view-1"
        assert records["action-1-span"]["origin_data"]["attributes"]["action.id"] == "action-1"
        assert records["action-1-span"]["origin_data"]["attributes"]["action.target.name"] == "Submit"
        assert records["resource-1"]["origin_data"]["attributes"]["action.ids"] == ["action-1"]
        assert records["websocket-1"]["origin_data"]["attributes"]["websocket.connection.id"] == "ws-1"
        assert records["error"]["origin_data"]["attributes"]["blank_screen.id"] == "bs-1"
        assert execute.call_count == 3
        registered_fields = {spec.get_full_field_name() for spec in SpanSpec.fields()}
        field_sets = []
        for call in execute.call_args_list:
            (query,) = call.kwargs["query_list"]
            fields = query["keep_columns"]
            assert len(fields) == len(set(fields))
            assert set(fields) >= {
                "span_id",
                "start_time",
                "end_time",
                "attributes.span_type",
                "attributes.view.id",
                "attributes.session.id",
                "status.code",
                "links",
            }
            assert set(fields) <= registered_fields
            assert set(fields).isdisjoint({"attributes", "resource", "status"})
            field_sets.append(set(fields))
        lifecycle_fields, event_fields, member_fields = field_sets
        assert lifecycle_fields >= {
            "attributes.view.phase",
            "attributes.view.url",
            "attributes.session.phase",
            "attributes.timing.start_time",
            "attributes.vital.metric",
        }
        assert event_fields >= {
            "events",
            "attributes.action.id",
            "attributes.action.ids",
            "attributes.blank_screen.id",
            "attributes.error.source",
        }
        assert "attributes.action.target.name" not in lifecycle_fields | event_fields
        assert member_fields >= {
            "attributes.action.id",
            "attributes.action.ids",
            "attributes.action.target.name",
            "attributes.url.full",
            "attributes.websocket.connection.id",
            "attributes.http.response.status_code",
        }
        assert "events" not in lifecycle_fields | member_fields
        assert not any(
            field.startswith(("attributes.timing.", "attributes.vital.")) for field in event_fields | member_fields
        )

    def test_query_preserves_scope_filters_and_paging(self, mocker):
        query = _handler().query
        mocker.patch.object(query, "_get_time_range", return_value=(1000, 2000))
        early = _span("early", "resource", 100)
        late = _span("late", "resource", 200)
        execute = mocker.patch.object(QueryHelper, "query", return_value=[late, early])

        result = query.query_list(
            start_time=None,
            end_time=None,
            offset=0,
            limit=10000,
            filters=[
                {"key": "attributes.view.id", "value": ["view-1"], "operator": FilterOperator.EQUAL},
                {"key": "attributes.span_type", "value": ["session"], "operator": FilterOperator.NOT_EQUAL},
            ],
            sort=["start_time", "span_id"],
        )

        assert result == [early, late]
        body = execute.call_args.kwargs["query_body"]
        assert body["bk_biz_id"] == 2
        assert body["is_es_batch"] is False
        assert body["offset"] == 0
        assert body["limit"] == 10000
        assert body["start_time"] == 1000
        assert body["end_time"] == 2000
        assert body["is_time_align"] is False
        assert body["order_by"] == ["start_time", "span_id"]
        assert len(body["query_configs"]) == 1
        config = body["query_configs"][0]
        assert config["table"] == "bk_rum.demo.span"
        assert config["time_field"] == "end_time"
        assert config["filter_dict"] == {
            "attributes.view.id__eq": ["view-1"],
            "attributes.span_type__neq": ["session"],
        }

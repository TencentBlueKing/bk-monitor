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
                "error": True,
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
            error=True,
        )
        action = _span(
            "action",
            "action",
            attrs={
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
            attrs={"long_task.entry_type": "long-animation-frame", "long_task.blocking_duration": 0},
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
                "code.filepath": "dashboard.js",
                "code.lineno": 142,
                "code.column": 18,
                "error.source": "window.error",
            },
            events=[{"attributes": {"exception.type": "TypeError", "exception.stacktrace": "hidden"}}],
        )
        custom = _span("custom", "custom", status={"code": 2, "message": "Refresh failed"})
        view = _view(attrs={"view.started_at": 123, "view.version": 42})
        spans = [view, resource, action, long_task, error, custom]
        before = deepcopy(spans)

        records = {record["span_id"]: record for record in build_timeline(spans)["records"]}

        assert records[view["span_id"]]["origin_data"]["attributes"] == {
            "span_type": "view",
            "view.started_at": view["start_time"],
        }
        assert records["resource"] == {
            "span_id": "resource",
            "origin_data": {
                "span_name": "resource",
                "start_time": 1_000_000,
                "elapsed_time": 0,
                "attributes": {
                    "span_type": "resource",
                    "error": True,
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
            "code.filepath": "dashboard.js",
            "code.lineno": 142,
            "code.column": 18,
            "error.source": "window.error",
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
        assert [record["origin_data"]["attributes"]["view.started_at"] for record in result["records"]] == [500, 3000]

    def test_snapshot_selection_uses_end_time_for_node_and_display(self):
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
            "duration": {"duration": 3000},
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
        detail = handler.record_detail("view-1")
        timeline = build_timeline(snapshots)

        assert detail["span_id"] == snapshots[0]["span_id"]
        assert detail["origin_data"] is snapshots[0]
        assert timeline["tree"] == [{"span_id": "start-span"}]
        (node,) = timeline["records"]
        assert node["origin_data"]["span_name"] == first["span_name"]
        assert node["origin_data"]["attributes"]["view.loading_type"] == "initial_load"
        timing = next(section for section in node["sections"] if section["key"] == "loading_timing")
        assert "phases" not in timing["data"]
        assert timing["data"]["groups"]
        for record in (detail, node):
            key_info = next(section for section in record["sections"] if section["key"] == "key_info")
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
            "attributes": {"span_type": "view", "view.started_at": canonical["start_time"]},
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
        query = mocker.patch.object(handler.query, "query_list")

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
            handler.query, "query_list", return_value=[start, missing_id, empty_id, first, resource, end]
        )

        result = handler.timeline(session_id="session-1")

        assert result["tree"] == [{"span_id": "view-span-1", "children": [{"span_id": "resource"}]}]
        assert [record["span_id"] for record in result["records"]] == ["view-span-1", "resource"]
        query.assert_called_once()

    @pytest.mark.parametrize("scope", [{"session_id": "session-1"}, {"view_id": "view-1"}])
    def test_queries_once_even_when_result_reaches_limit(self, mocker, scope):
        handler = _handler()
        spans = [
            _view(),
            *(_span(f"resource-{index}", "resource", 1_010_000 + index) for index in range(9999)),
        ]
        query = mocker.patch.object(
            handler.query, "query_list", side_effect=[spans, [_span("after-limit", "resource", 2_000_000)]]
        )
        total = mocker.patch.object(handler.query, "query_total")

        result = handler.timeline(**scope)

        assert len(result["records"]) == 10000
        assert "after-limit" not in {record["span_id"] for record in result["records"]}
        if "session_id" in scope:
            filters = [{"key": "attributes.session.id", "value": ["session-1"], "operator": FilterOperator.EQUAL}]
        else:
            filters = [
                {"key": "attributes.view.id", "value": ["view-1"], "operator": FilterOperator.EQUAL},
                {"key": "attributes.span_type", "value": ["session"], "operator": FilterOperator.NOT_EQUAL},
            ]
        query.assert_called_once_with(
            start_time=None,
            end_time=None,
            offset=0,
            limit=10000,
            filters=filters,
            sort=["start_time", "span_id"],
        )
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
        assert query.call_count == 2
        assert [call.kwargs["offset"] for call in query.call_args_list] == [0, 0]

    @pytest.mark.parametrize("ended", [False, True])
    def test_single_view_uses_snapshot_start_and_end(self, mocker, ended):
        handler = _handler()
        mocker.patch("rum_web.handlers.builder.timeline.time.time", return_value=2)
        first = _view(start_time=1_234_000)
        middle = _view("middle", start_time=1_100_000, end_time=1_650_000, attrs={"view.phase": "update"})
        latest = _view("latest", start_time=1_800_000)
        latest["attributes"]["view.phase"] = "end" if ended else "update"
        mocker.patch.object(handler.query, "query_list", return_value=[first, middle, latest])

        result = handler.timeline(view_id="view-1")

        assert result["start_time"] == 1100
        assert result["end_time"] == 1800
        assert result["duration"] == 700
        assert result["status"] == ("ended" if ended else "active")
        assert result["tree"] == [{"span_id": "view-span-1"}]

    @pytest.mark.parametrize("scope", [{"session_id": "absent"}, {"view_id": "absent"}])
    def test_missing_record_returns_not_found(self, mocker, scope):
        handler = _handler()
        mocker.patch.object(handler.query, "query_list", return_value=[])
        with pytest.raises(ValidationError, match="记录不存在"):
            handler.timeline(**scope)

    def test_partial_view_history_excludes_earlier_member_from_start(self, mocker):
        handler = _handler()
        view = _view(start_time=1_500_000, end_time=1_500_000)
        view["attributes"]["view.phase"] = "end"
        member = _span("resource", "resource", start_time=1_000_000)
        mocker.patch.object(handler.query, "query_list", return_value=[member, view])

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
        query = mocker.patch.object(handler.query, "query_list", return_value=spans)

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
        mocker.patch.object(handler.query, "query_list", return_value=spans)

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
        mocker.patch.object(handler.query, "query_list", return_value=spans)

        result = handler.timeline(**scope)

        assert result["start_time"] == 1000
        assert result["end_time"] == expected_end
        assert result["duration"] == expected_end - 1000
        assert result["status"] == ("ended" if ended else "expired")


class TestTimelineQuery:
    def test_session_loads_all_view_subtrees_in_one_query(self, mocker):
        start = _span("session-start", "session", 1_000_000, None, {"session.phase": "start"})
        first = _view(start_time=1_100_000)
        second = _view("view-span-2", "view-2", start_time=1_500_000)
        first_resource = _span("resource-1", "resource", start_time=1_200_000)
        last_resource = _span("resource-2", "resource", start_time=1_600_000, view_id="view-2", end_time=1_800_000)
        execute = mocker.patch.object(
            QueryHelper, "query", return_value=[start, first, first_resource, second, last_resource]
        )

        result = _handler().timeline(session_id="session-1")

        assert result["tree"] == [
            {"span_id": "view-span-1", "children": [{"span_id": "resource-1"}]},
            {"span_id": "view-span-2", "children": [{"span_id": "resource-2"}]},
        ]
        assert {record["span_id"] for record in result["records"]} == {
            "view-span-1",
            "view-span-2",
            "resource-1",
            "resource-2",
        }
        assert result["duration"] == 800
        execute.assert_called_once()
        body = execute.call_args.kwargs["query_body"]
        assert body["query_configs"][0]["filter_dict"] == {"attributes.session.id__eq": ["session-1"]}
        assert body["limit"] == 10000
        assert body["order_by"] == ["start_time", "span_id"]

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

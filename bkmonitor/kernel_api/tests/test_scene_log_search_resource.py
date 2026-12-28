"""场景化日志 MCP Resource 测试。"""

import sys
from types import ModuleType
from unittest.mock import Mock

import pytest
from django.test import override_settings
from rest_framework.exceptions import ValidationError as DRFValidationError

from core.drf_resource import api
from kernel_api.resource.log_search import (
    GetSceneLogFieldsResource,
    ListLogScenesResource,
    ListSceneDimensionValuesResource,
    SearchLogResource,
    normalize_timestamp_to_milliseconds,
    project_log_items,
)


SCENE_CONDITIONS = [[{"field_name": "scene", "value": ["k8s"], "op": "eq"}]]


def build_search_request(**kwargs):
    return {
        "bk_biz_id": 2,
        "start_time": "1710000000",
        "end_time": "1710003600",
        **kwargs,
    }


@pytest.mark.parametrize(
    "timestamp, expected",
    [
        ("1710000000", "1710000000000"),
        ("1710000000000", "1710000000000"),
        ("1710000000000000000", "1710000000000"),
    ],
    ids=["seconds", "milliseconds", "nanoseconds"],
)
def test_normalize_timestamp_to_milliseconds(timestamp, expected):
    assert normalize_timestamp_to_milliseconds(timestamp) == expected


def test_project_log_items_supports_nested_objects_and_arrays():
    items = [
        {
            "dtEventTimeStamp": "1710000000000",
            "log": "large log content",
            "resource": {"cluster_id": "BCS-K8S-00000", "namespace": "default"},
            "containers": [{"name": "api", "image": "example/api:v1"}],
        }
    ]

    result = project_log_items(items, ["dtEventTimeStamp", "resource.cluster_id", "containers.name"])

    assert result == [
        {
            "dtEventTimeStamp": "1710000000000",
            "resource": {"cluster_id": "BCS-K8S-00000"},
            "containers": [{"name": "api"}],
        }
    ]


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
@pytest.mark.parametrize(
    "request_data",
    [
        build_search_request(index_set_id=375, table_id_conditions=SCENE_CONDITIONS),
        build_search_request(
            target_type="scene",
            index_set_id=375,
            table_id_conditions=SCENE_CONDITIONS,
            keep_columns=["log"],
            order_by=["-dtEventTimeStamp"],
            offset=10,
            limit=51,
        ),
    ],
    ids=["index-set", "scene"],
)
def test_search_log_serializer_accepts_both_target_types(request_data):
    serializer = SearchLogResource.RequestSerializer(data=request_data)

    assert serializer.is_valid(), serializer.errors


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
@pytest.mark.parametrize(
    "request_data",
    [
        build_search_request(),
        build_search_request(target_type="scene", table_id_conditions=[]),
        build_search_request(target_type="scene", table_id_conditions=[[]]),
    ],
    ids=["missing-index-set", "empty-scene-conditions", "empty-scene-condition-group"],
)
def test_search_log_serializer_requires_target(request_data):
    serializer = SearchLogResource.RequestSerializer(data=request_data)

    assert not serializer.is_valid()


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
def test_search_log_serializer_rejects_conditions_for_scene():
    serializer = SearchLogResource.RequestSerializer(
        data=build_search_request(
            target_type="scene",
            table_id_conditions=SCENE_CONDITIONS,
            conditions={
                "field_list": [{"field_name": "level", "op": "eq", "value": ["ERROR"]}],
                "condition_list": [],
            },
        )
    )

    assert not serializer.is_valid()
    assert serializer.errors == {
        "conditions": ["conditions is not supported when target_type is scene; use query_string instead."]
    }


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
@pytest.mark.parametrize(
    "serializer_class, request_data",
    [
        (
            SearchLogResource.RequestSerializer,
            build_search_request(
                target_type="scene",
                table_id_conditions=[[{"field_name": "scene", "value": ["k8s"], "op": "like"}]],
            ),
        ),
        (
            GetSceneLogFieldsResource.RequestSerializer,
            {"bk_biz_id": 2, "table_id_conditions": [[{"value": ["k8s"], "op": "eq"}]]},
        ),
    ],
    ids=["search-invalid-op", "fields-missing-field-name"],
)
def test_scene_resources_validate_condition_structure(serializer_class, request_data):
    serializer = serializer_class(data=request_data)

    assert not serializer.is_valid()


def test_search_log_resource_routes_scene_request_to_log_platform(monkeypatch):
    platform_result = {
        "list": [
            {
                "dtEventTimeStamp": "1710000000000",
                "log": "large log content",
                "resource": {"cluster_id": "BCS-K8S-00000"},
            }
        ],
        "origin_log_list": [{"log": "duplicated log content"}],
        "fields": {"log": {"max_length": 1024}},
        "aggregations": {},
        "total": 21,
        "took": 12,
        "raw_took": 8,
    }
    scene_search = Mock(return_value=platform_result)
    monkeypatch.setattr(api.log_search, "scene_search", scene_search)
    monkeypatch.setattr("kernel_api.resource.log_search.bk_biz_id_to_space_uid", lambda bk_biz_id: "bkcc__2")

    result = SearchLogResource().perform_request(
        build_search_request(
            target_type="scene",
            table_id_conditions=SCENE_CONDITIONS,
            query_string="level:ERROR",
            keep_columns=["dtEventTimeStamp", "resource.cluster_id"],
            offset=20,
            order_by=["-dtEventTimeStamp", "log"],
            limit=100,
        )
    )

    scene_search.assert_called_once_with(
        space_uid="bkcc__2",
        bk_biz_id=2,
        table_id_conditions=SCENE_CONDITIONS,
        keyword="level:ERROR",
        start_time="1710000000000",
        end_time="1710003600000",
        begin=20,
        size=100,
        sort_list=[["dtEventTimeStamp", "desc"], ["log", "asc"]],
        record_history=False,
    )
    assert result == {
        "list": [
            {
                "dtEventTimeStamp": "1710000000000",
                "resource": {"cluster_id": "BCS-K8S-00000"},
            }
        ],
        "total": 21,
        "took": 12,
    }


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
@pytest.mark.parametrize(
    "start_time, end_time",
    [
        ("1710000000000", "1710003600000"),
        ("1710000000000000000", "1710003600000000000"),
    ],
    ids=["milliseconds", "nanoseconds"],
)
def test_search_log_resource_normalizes_scene_timestamps_to_milliseconds(monkeypatch, start_time, end_time):
    scene_search = Mock(return_value={})
    monkeypatch.setattr(api.log_search, "scene_search", scene_search)
    monkeypatch.setattr("kernel_api.resource.log_search.bk_biz_id_to_space_uid", lambda bk_biz_id: "bkcc__2")
    request_data = build_search_request(
        target_type="scene",
        table_id_conditions=SCENE_CONDITIONS,
        start_time=start_time,
        end_time=end_time,
    )
    serializer = SearchLogResource.RequestSerializer(data=request_data)
    assert serializer.is_valid(), serializer.errors

    SearchLogResource().perform_request(serializer.validated_data)

    assert scene_search.call_args.kwargs["start_time"] == "1710000000000"
    assert scene_search.call_args.kwargs["end_time"] == "1710003600000"


def test_list_log_scenes_resource_calls_log_platform(monkeypatch):
    platform_result = [
        {
            "id": "k8s",
            "name": "Kubernetes",
            "dimensions": [{"key": "cluster_id", "choices_type": "dynamic"}],
        }
    ]
    list_scenes = Mock(return_value=platform_result)
    monkeypatch.setattr(api.log_search, "list_scenes", list_scenes)

    result = ListLogScenesResource().perform_request({"bk_biz_id": 2})

    list_scenes.assert_called_once_with(bk_biz_id=2)
    assert result == {"scenes": platform_result}


def test_list_scene_dimension_values_resource_calls_log_platform(monkeypatch):
    platform_result = {"dimension_key": "cluster_id", "values": ["BCS-K8S-00000"]}
    scene_dimension_values = Mock(return_value=platform_result)
    monkeypatch.setattr(api.log_search, "scene_dimension_values", scene_dimension_values)
    request_data = {
        "bk_biz_id": 2,
        "scene": "k8s",
        "dimension_key": "cluster_id",
        "filters": [{"field_name": "stream", "value": ["stdout"], "op": "eq"}],
    }
    serializer = ListSceneDimensionValuesResource.RequestSerializer(data=request_data)
    assert serializer.is_valid(), serializer.errors

    result = ListSceneDimensionValuesResource().perform_request(serializer.validated_data)

    scene_dimension_values.assert_called_once_with(**request_data)
    assert result is platform_result


def test_get_scene_log_fields_resource_calls_log_platform(monkeypatch):
    platform_result = {
        "fields": [{"field_name": "log", "field_type": "text"}],
        "time_field": "dtEventTimeStamp",
        "display_fields": ["dtEventTimeStamp", "log"],
        "config": [{"id": "log", "name": "Log"}],
        "user_custom_config": {"display_fields": ["log"]},
    }
    scene_fields = Mock(return_value=platform_result)
    monkeypatch.setattr(api.log_search, "scene_fields", scene_fields)
    monkeypatch.setattr("kernel_api.resource.log_search.bk_biz_id_to_space_uid", lambda bk_biz_id: "bkcc__2")

    result = GetSceneLogFieldsResource().perform_request({"bk_biz_id": 2, "table_id_conditions": SCENE_CONDITIONS})

    scene_fields.assert_called_once_with(
        space_uid="bkcc__2",
        bk_biz_id=2,
        table_id_conditions=SCENE_CONDITIONS,
    )
    assert result == {
        "fields": platform_result["fields"],
        "time_field": "dtEventTimeStamp",
    }


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
@pytest.mark.parametrize(
    "extra, expected",
    [
        ({}, False),
        ({"allow_partial_results": False}, False),
        ({"allow_partial_results": True}, True),
    ],
    ids=["omitted", "false", "true"],
)
def test_search_log_serializer_allow_partial_results(extra, expected):
    serializer = SearchLogResource.RequestSerializer(data=build_search_request(index_set_id=375, **extra))

    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["allow_partial_results"] is expected


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
def test_search_log_serializer_rejects_allow_partial_results_for_scene():
    serializer = SearchLogResource.RequestSerializer(
        data=build_search_request(
            target_type="scene",
            table_id_conditions=SCENE_CONDITIONS,
            allow_partial_results=True,
        )
    )

    assert not serializer.is_valid()
    assert serializer.errors == {
        "allow_partial_results": ["allow_partial_results is not supported when target_type is scene."]
    }


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
def test_search_log_mcp_request_preserves_structured_400_for_scene_partial(monkeypatch):
    monkeypatch.setattr("kernel_api.resource.mcp_response.is_mcp_request", lambda: True)

    with pytest.raises(DRFValidationError) as exc:
        SearchLogResource().validate_request_data(
            build_search_request(
                target_type="scene",
                table_id_conditions=SCENE_CONDITIONS,
                allow_partial_results=True,
            )
        )

    assert dict(exc.value.detail) == {
        "allow_partial_results": ["allow_partial_results is not supported when target_type is scene."]
    }


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
@pytest.mark.parametrize(
    "extra, expected_present",
    [
        ({}, False),
        ({"allow_partial_results": False}, False),
        ({"allow_partial_results": True}, True),
    ],
    ids=["omitted", "false", "true"],
)
def test_search_log_index_set_partial_results_passthrough(monkeypatch, extra, expected_present):
    partial_result = {
        "list": [{"log": "partial"}],
        "total": 1,
        "status": {"code": "QUERY_RAW_PARTIAL", "message": "shard failure"},
        "is_partial": True,
    }
    query_raw = Mock(return_value=partial_result if expected_present else {"list": [], "total": 0})
    monkeypatch.setattr(api.unify_query, "query_raw", query_raw)
    monkeypatch.setattr("kernel_api.resource.log_search.bk_biz_id_to_space_uid", lambda bk_biz_id: "bkcc__2")
    monkeypatch.setattr("kernel_api.resource.log_search.is_mcp_request", lambda: False)
    serializer = SearchLogResource.RequestSerializer(data=build_search_request(index_set_id=375, **extra))
    assert serializer.is_valid(), serializer.errors
    original_params = dict(serializer.validated_data)

    result = SearchLogResource().perform_request(serializer.validated_data)

    query_raw.assert_called_once()
    params = query_raw.call_args.kwargs
    expected_keys = {"query_list", "metric_merge", "start_time", "end_time", "step", "limit", "_from", "space_uid"}
    if expected_present:
        expected_keys.add("allow_partial_es_results")
    assert set(params) == expected_keys
    assert ("allow_partial_es_results" in params) is expected_present
    if expected_present:
        assert params["allow_partial_es_results"] is True
        assert result == partial_result
        assert result["status"]["code"] == "QUERY_RAW_PARTIAL"
        assert result["is_partial"] is True
    else:
        assert result == {"list": [], "total": 0}
    assert "allow_partial_results" not in params
    assert serializer.validated_data == original_params


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
def test_search_log_index_set_partial_results_maps_for_mcp_request(monkeypatch):
    partial_result = {
        "list": [{"log": "partial"}],
        "total": 1,
        "status": {"code": "QUERY_RAW_PARTIAL", "message": "shard failure"},
        "is_partial": True,
    }
    query_uq = Mock(return_value=partial_result)
    module = ModuleType("kernel_api.resource.mcp_uq")
    module.query_uq = query_uq
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr("kernel_api.resource.log_search.bk_biz_id_to_space_uid", lambda bk_biz_id: "bkcc__2")
    monkeypatch.setattr("kernel_api.resource.log_search.is_mcp_request", lambda: True)
    serializer = SearchLogResource.RequestSerializer(
        data=build_search_request(index_set_id=375, allow_partial_results=True)
    )
    assert serializer.is_valid(), serializer.errors

    result = SearchLogResource().perform_request(serializer.validated_data)

    query_uq.assert_called_once()
    assert query_uq.call_args.args[0] == "query_raw"
    params = query_uq.call_args.args[1]
    assert set(params) == {
        "query_list",
        "metric_merge",
        "start_time",
        "end_time",
        "step",
        "limit",
        "_from",
        "space_uid",
        "allow_partial_es_results",
    }
    assert params["allow_partial_es_results"] is True
    assert "allow_partial_results" not in params
    assert result == partial_result
    assert result["status"]["code"] == "QUERY_RAW_PARTIAL"
    assert result["is_partial"] is True


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
@pytest.mark.parametrize("is_mcp", [False, True], ids=["non-mcp", "mcp"])
def test_search_log_index_set_propagates_non_degradable_query_errors(monkeypatch, is_mcp):
    error = TimeoutError("query timeout")
    if is_mcp:
        query_uq = Mock(side_effect=error)
        module = ModuleType("kernel_api.resource.mcp_uq")
        module.query_uq = query_uq
        monkeypatch.setitem(sys.modules, module.__name__, module)
    else:
        query_raw = Mock(side_effect=error)
        monkeypatch.setattr(api.unify_query, "query_raw", query_raw)
    monkeypatch.setattr("kernel_api.resource.log_search.bk_biz_id_to_space_uid", lambda bk_biz_id: "bkcc__2")
    monkeypatch.setattr("kernel_api.resource.log_search.is_mcp_request", lambda: is_mcp)
    serializer = SearchLogResource.RequestSerializer(
        data=build_search_request(index_set_id=375, allow_partial_results=True)
    )
    assert serializer.is_valid(), serializer.errors

    with pytest.raises(TimeoutError, match="query timeout"):
        SearchLogResource().perform_request(serializer.validated_data)

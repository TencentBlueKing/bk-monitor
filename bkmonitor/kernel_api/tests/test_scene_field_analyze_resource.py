"""场景化字段分析 MCP Resource 测试。"""

import sys
from types import ModuleType
from unittest.mock import Mock

import pytest
from django.test import override_settings
from rest_framework.exceptions import ValidationError as DRFValidationError

from core.drf_resource import api
from kernel_api.resource.log_search import FieldAnalyzeResource


SCENE_CONDITIONS = [[{"field_name": "scene", "value": ["k8s"], "op": "eq"}]]


def build_request(**kwargs):
    return {
        "bk_biz_id": 2,
        "field_name": "level",
        "start_time": "1710000000",
        "end_time": "1710003600",
        **kwargs,
    }


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
def test_serializer_requires_target():
    serializer = FieldAnalyzeResource.RequestSerializer(data=build_request())

    assert not serializer.is_valid()
    assert "index_set_id" in serializer.errors


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
def test_serializer_accepts_scene_target():
    serializer = FieldAnalyzeResource.RequestSerializer(
        data=build_request(target_type="scene", table_id_conditions=SCENE_CONDITIONS)
    )

    assert serializer.is_valid(), serializer.errors


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
def test_serializer_rejects_scene_conditions():
    serializer = FieldAnalyzeResource.RequestSerializer(
        data=build_request(
            target_type="scene",
            table_id_conditions=SCENE_CONDITIONS,
            conditions={"field_list": [], "condition_list": []},
        )
    )

    assert not serializer.is_valid()
    assert "conditions" in serializer.errors


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
def test_serializer_rejects_scene_without_conditions():
    serializer = FieldAnalyzeResource.RequestSerializer(data=build_request(target_type="scene"))

    assert not serializer.is_valid()
    assert "table_id_conditions" in serializer.errors


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
def test_serializer_rejects_time_span_over_one_day():
    serializer = FieldAnalyzeResource.RequestSerializer(data=build_request(index_set_id=123, end_time="1710086401"))

    assert not serializer.is_valid()


def test_scene_request_routes_to_log_platform(monkeypatch):
    scene_analyze = Mock(return_value={"series": []})
    monkeypatch.setattr(api.log_search, "scene_field_analyze", scene_analyze)
    monkeypatch.setattr("kernel_api.resource.log_search.bk_biz_id_to_space_uid", lambda bk_biz_id: "bkcc__2")

    result = FieldAnalyzeResource().perform_request(
        build_request(
            target_type="scene",
            table_id_conditions=SCENE_CONDITIONS,
            query_string="level:ERROR",
            group_by=True,
            order_by="value",
            limit=20,
            step="5m",
        )
    )

    scene_analyze.assert_called_once_with(
        space_uid="bkcc__2",
        bk_biz_id=2,
        table_id_conditions=SCENE_CONDITIONS,
        field_name="level",
        keyword="level:ERROR",
        group_by=True,
        order_by="value",
        limit=20,
        step="5m",
        start_time="1710000000000",
        end_time="1710003600000",
    )
    assert result == {"series": []}


def test_index_set_request_keeps_existing_query(monkeypatch):
    query_reference = Mock(return_value={"series": []})
    monkeypatch.setattr(api.unify_query, "query_reference", query_reference)
    monkeypatch.setattr("kernel_api.resource.log_search.bk_biz_id_to_space_uid", lambda bk_biz_id: "bkcc__2")

    result = FieldAnalyzeResource().perform_request(build_request(index_set_id=123))

    query_reference.assert_called_once()
    params = query_reference.call_args.kwargs
    assert params["query_list"][0]["table_id"] == "bklog_index_set_123"
    assert params["query_list"][0]["function"] == [{"method": "count", "dimensions": ["level"]}]
    assert params["order_by"] == ["-dtEventTimeStamp", "-gseIndex", "-iterationIndex"]
    assert params["space_uid"] == "bkcc__2"
    assert result == {"series": []}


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
def test_serializer_allow_partial_results(extra, expected):
    serializer = FieldAnalyzeResource.RequestSerializer(data=build_request(index_set_id=123, **extra))

    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["allow_partial_results"] is expected


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
def test_serializer_rejects_allow_partial_results_for_scene():
    serializer = FieldAnalyzeResource.RequestSerializer(
        data=build_request(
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
def test_mcp_request_preserves_structured_400_for_scene_partial(monkeypatch):
    monkeypatch.setattr("kernel_api.resource.mcp_response.is_mcp_request", lambda: True)

    with pytest.raises(DRFValidationError) as exc:
        FieldAnalyzeResource().validate_request_data(
            build_request(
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
def test_index_set_partial_results_passthrough(monkeypatch, extra, expected_present):
    partial_result = {"series": [], "is_partial": True, "status": {"code": "QUERY_TS_PARTIAL"}}
    query_reference = Mock(return_value=partial_result if expected_present else {"series": []})
    monkeypatch.setattr(api.unify_query, "query_reference", query_reference)
    monkeypatch.setattr("kernel_api.resource.log_search.bk_biz_id_to_space_uid", lambda bk_biz_id: "bkcc__2")
    monkeypatch.setattr("kernel_api.resource.log_search.is_mcp_request", lambda: False)
    serializer = FieldAnalyzeResource.RequestSerializer(data=build_request(index_set_id=123, **extra))
    assert serializer.is_valid(), serializer.errors
    original_params = dict(serializer.validated_data)

    result = FieldAnalyzeResource().perform_request(serializer.validated_data)

    query_reference.assert_called_once()
    params = query_reference.call_args.kwargs
    expected_keys = {"query_list", "metric_merge", "order_by", "step", "start_time", "end_time", "space_uid"}
    if expected_present:
        expected_keys.add("allow_partial_es_results")
    assert set(params) == expected_keys
    assert ("allow_partial_es_results" in params) is expected_present
    if expected_present:
        assert params["allow_partial_es_results"] is True
        assert result == partial_result
        assert result["is_partial"] is True
        assert result["status"]["code"] == "QUERY_TS_PARTIAL"
    else:
        assert result == {"series": []}
    assert "allow_partial_results" not in params
    assert serializer.validated_data == original_params


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
def test_index_set_partial_results_maps_for_mcp_request(monkeypatch):
    partial_result = {"series": [{"values": [[0, 1]]}], "is_partial": True, "status": {"code": "QUERY_TS_PARTIAL"}}
    query_uq = Mock(return_value=partial_result)
    module = ModuleType("kernel_api.resource.mcp_uq")
    module.query_uq = query_uq
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr("kernel_api.resource.log_search.bk_biz_id_to_space_uid", lambda bk_biz_id: "bkcc__2")
    monkeypatch.setattr("kernel_api.resource.log_search.is_mcp_request", lambda: True)
    serializer = FieldAnalyzeResource.RequestSerializer(
        data=build_request(index_set_id=123, allow_partial_results=True)
    )
    assert serializer.is_valid(), serializer.errors

    result = FieldAnalyzeResource().perform_request(serializer.validated_data)

    query_uq.assert_called_once()
    assert query_uq.call_args.args[0] == "query_reference"
    params = query_uq.call_args.args[1]
    assert set(params) == {
        "query_list",
        "metric_merge",
        "order_by",
        "step",
        "start_time",
        "end_time",
        "space_uid",
        "allow_partial_es_results",
    }
    assert params["allow_partial_es_results"] is True
    assert "allow_partial_results" not in params
    assert result == partial_result


@override_settings(MCP_MAX_TIME_SPAN_SECONDS=86400)
@pytest.mark.parametrize("is_mcp", [False, True], ids=["non-mcp", "mcp"])
def test_index_set_propagates_non_degradable_query_errors(monkeypatch, is_mcp):
    error = TimeoutError("query timeout")
    if is_mcp:
        query_uq = Mock(side_effect=error)
        module = ModuleType("kernel_api.resource.mcp_uq")
        module.query_uq = query_uq
        monkeypatch.setitem(sys.modules, module.__name__, module)
    else:
        query_reference = Mock(side_effect=error)
        monkeypatch.setattr(api.unify_query, "query_reference", query_reference)
    monkeypatch.setattr("kernel_api.resource.log_search.bk_biz_id_to_space_uid", lambda bk_biz_id: "bkcc__2")
    monkeypatch.setattr("kernel_api.resource.log_search.is_mcp_request", lambda: is_mcp)
    serializer = FieldAnalyzeResource.RequestSerializer(
        data=build_request(index_set_id=123, allow_partial_results=True)
    )
    assert serializer.is_valid(), serializer.errors

    with pytest.raises(TimeoutError, match="query timeout"):
        FieldAnalyzeResource().perform_request(serializer.validated_data)

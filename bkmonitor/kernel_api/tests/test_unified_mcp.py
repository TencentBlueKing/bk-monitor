"""Unit coverage for the unified MCP facade."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from django.test import RequestFactory
from rest_framework.exceptions import ValidationError

from bkmonitor.iam import ActionEnum
from kernel_api.middlewares.authentication import AuthenticationMiddleware
from kernel_api.resource import unified_mcp
from kernel_api.unified_mcp import dispatcher, registry as unified_registry
from kernel_api.unified_mcp.registry import SOURCE_FILES, load_tool_registry


def _assert_complete_bilingual_schema(schema, path):
    if schema.get("type") == "object" and "properties" not in schema:
        assert schema.get("additionalProperties") in (True, {"type": "string"}), f"{path} must define its fields"

    for name, property_schema in (schema.get("properties") or {}).items():
        description = property_schema.get("description", "")
        assert re.search(r"[A-Za-z]", description), f"{path}.{name} is missing an English description"
        assert re.search(r"[\u4e00-\u9fff]", description), f"{path}.{name} is missing a Chinese description"
        _assert_complete_bilingual_schema(property_schema, f"{path}.{name}")

    if schema.get("type") == "array":
        assert "items" in schema, f"{path} is missing its item schema"
        _assert_complete_bilingual_schema(schema["items"], f"{path}[]")


class FakePermission:
    def __init__(self, *, allowed_actions=(), allowed_biz=()):
        self.allowed_actions = set(allowed_actions)
        self.allowed_biz = set(allowed_biz)
        self.checked = []

    def filter_space_list_by_action(self, action):
        action_id = getattr(action, "id", action)
        if action_id not in self.allowed_actions:
            return []
        return [{"bk_biz_id": 789, "display_name": "demo"}]

    def is_allowed_by_biz(self, bk_biz_id, action_id, raise_exception=False):
        self.checked.append((int(bk_biz_id), action_id, raise_exception))
        return (int(bk_biz_id), action_id) in self.allowed_biz

    def get_apply_url(self, action_ids, resources):
        return "https://iam.example.test/apply"


def test_registry_loads_all_repository_mcp_tools():
    root = Path(__file__).resolve().parents[2] / "support-files" / "apigw" / "resources" / "internal" / "user"
    registry = load_tool_registry(root)

    assert len(registry) == 159
    expected_category_counts = {
        "metrics": 5,
        "log": 13,
        "alert": 12,
        "event": 3,
        "apm": 32,
        "dashboard": 5,
        "relation": 2,
        "alert_handling": 18,
        "log_collection": 20,
        "log_extract": 7,
        "metadata": 2,
        "recording_rule": 7,
        "uptime_check": 13,
        "metric_collection": 12,
        "rum": 8,
    }
    assert {category: len(registry.list(category=category)) for category in unified_registry.CATEGORIES} == (
        expected_category_counts
    )
    assert registry.get("search_logs").prerequisites == ("list_index_sets", "get_index_set_fields")
    assert registry.get("list_log_storage_clusters").capabilities == ("discovery",)
    storage = registry.get("update_log_collector_storage")
    assert storage.requires_confirmation and storage.forwards_confirmation
    assert storage.prerequisites == ("get_log_collector",)
    assert registry.get("calculate_by_range").iam_action == "using_apm_mcp"
    export = registry.get("export_profile_pprof")
    assert export.risk == "data_export"
    assert export.requires_confirmation and export.forwards_confirmation
    assert export.iam_action == "using_apm_mcp"
    assert unified_registry.NATIVE_PERMISSIONS["llm_mcp_search_spans"]["resource_type"] == "apm_application"
    assert unified_registry.NATIVE_PERMISSIONS["search_rum_records"]["resource_type"] == "rum_application"
    assert registry.get("search_rum_records").prerequisites == ("list_rum_applications", "list_rum_fields")
    assert registry.get("list_rum_applications").iam_action == "view_business_v2"
    assert "apm_mcp_calculate_by_range" not in registry.names


def test_public_mcp_contracts_have_complete_bilingual_descriptions():
    root = Path(__file__).resolve().parents[2] / "support-files" / "apigw" / "resources" / "internal" / "user"
    document = yaml.safe_load((root / "unified_mcp.yaml").read_text())
    for path, path_item in document["paths"].items():
        operation = path_item["post"]
        description = operation.get("description", "")
        assert re.search(r"[A-Za-z]", description), f"{path} is missing an English description"
        assert re.search(r"[\u4e00-\u9fff]", description), f"{path} is missing a Chinese description"
        _assert_complete_bilingual_schema(
            operation["requestBody"]["content"]["application/json"]["schema"],
            path,
        )

    registry = load_tool_registry(root)
    for tool in registry.list():
        assert re.search(r"[A-Za-z]", tool.description), f"{tool.name} is missing an English description"
        assert re.search(r"[\u4e00-\u9fff]", tool.description), f"{tool.name} is missing a Chinese description"
        # Preserve the established bilingual-field gate for the original 43
        # contracts; newly reused MCP schemas remain owned by their source files.
        if tool.category in {"metrics", "log", "alert", "event", "apm", "dashboard", "relation"} and tool.name not in {
            "create_dashboard",
            "update_dashboard",
        }:
            _assert_complete_bilingual_schema(tool.input_schema, tool.name)


def test_log_mcp_partial_results_schema_and_descriptions():
    root = Path(__file__).resolve().parents[2] / "support-files" / "apigw" / "resources" / "internal" / "user"
    document = yaml.safe_load((root / "log_mcp.yaml").read_text())
    operations = {
        operation["operationId"]: operation
        for methods in document["paths"].values()
        for operation in methods.values()
    }
    markers = {
        "search_logs": ("status", "QUERY_RAW_PARTIAL"),
        "analyze_field": ("is_partial", "QUERY_TS_PARTIAL"),
    }
    for op_id in ("search_logs", "analyze_field"):
        operation = operations[op_id]
        schema = operation["requestBody"]["content"]["application/json"]["schema"]
        partial = schema["properties"]["allow_partial_results"]
        assert partial["type"] == "boolean"
        assert partial["default"] is False
        assert "allow_partial_results" not in schema.get("required", [])
        property_description = partial["description"]
        assert "86400" not in property_description
        assert "1800" not in property_description
        for marker in markers[op_id]:
            assert marker in property_description
        assert "incomplete" in property_description.lower()
        assert "不完整" in property_description

        operation_description = operation["description"]
        assert "allow_partial_results" in operation_description
        for marker in markers[op_id]:
            assert marker in operation_description
        assert "incomplete" in operation_description.lower()
        assert "不完整" in operation_description

    registry = load_tool_registry(root)
    for tool_name in ("search_logs", "analyze_field"):
        tool = registry.get(tool_name)
        assert tool.input_schema["properties"]["allow_partial_results"]["type"] == "boolean"
        assert "allow_partial_results" in tool.description
        for marker in markers[tool_name]:
            assert marker in tool.description
        assert "incomplete" in tool.description.lower()
        assert "不完整" in tool.description
        baseline_schema = {
            **tool.input_schema,
            "properties": {
                name: value
                for name, value in tool.input_schema["properties"].items()
                if name != "allow_partial_results"
            },
        }
        assert unified_registry._extract_limits(tool.input_schema) == unified_registry._extract_limits(baseline_schema)


def test_registry_rejects_unreviewed_mcp_source_file(tmp_path):
    source_root = Path(__file__).resolve().parents[2] / "support-files" / "apigw" / "resources" / "internal" / "user"
    for filenames in SOURCE_FILES.values():
        for filename in filenames:
            shutil.copy2(source_root / filename, tmp_path / filename)
    (tmp_path / "future_mcp.yaml").write_text("paths: {}")

    with pytest.raises(RuntimeError, match="source-file drift"):
        load_tool_registry(tmp_path)


def test_private_mcp_sources_are_excluded_from_tool_search():
    root = Path(__file__).resolve().parents[2] / "support-files" / "apigw" / "resources" / "internal" / "user"
    registry = load_tool_registry(root)

    assert unified_registry.IGNORED_SOURCE_FILES == {
        "ai_whale_mcp.yaml",
        "openclaw_recovering_mcp.yaml",
        "operation_mcp.yaml",
        "ops_mcp.yaml",
    }
    for tool_name in (
        "whale_list_spaces",
        "whale_get_duty_brief",
        "whale_get_alert_evidence",
        "whale_list_sessions",
        "whale_get_session",
        "whale_ask",
        "whale_cancel_run",
        "search_openclaw_spans",
        "get_openclaw_trace_detail",
        "search_openclaw_logs",
        "query_datalink_metadata",
        "query_data_link_info",
        "diagnose_metadata_datalink",
        "get_data_link_metadata",
        "list_operation_metrics",
        "get_operation_metric",
        "get_operation_overview",
    ):
        with pytest.raises(KeyError):
            registry.get(tool_name)


def test_registry_rejects_source_tool_without_product_metadata(tmp_path):
    source_root = Path(__file__).resolve().parents[2] / "support-files" / "apigw" / "resources" / "internal" / "user"
    for filenames in SOURCE_FILES.values():
        for filename in filenames:
            shutil.copy2(source_root / filename, tmp_path / filename)
    log_path = tmp_path / "log_mcp.yaml"
    document = yaml.safe_load(log_path.read_text())
    document["paths"]["/mcp/new_query/"] = {
        "get": {
            "operationId": "new_query",
            "description": "Synthetic registry drift test tool.",
            "tags": ["log_mcp"],
        }
    }
    log_path.write_text(yaml.safe_dump(document, sort_keys=False))

    with pytest.raises(RuntimeError, match="missing_metadata"):
        load_tool_registry(tmp_path)


def test_registry_rejects_duplicate_public_tool_name(tmp_path):
    source_root = Path(__file__).resolve().parents[2] / "support-files" / "apigw" / "resources" / "internal" / "user"
    for filenames in SOURCE_FILES.values():
        for filename in filenames:
            shutil.copy2(source_root / filename, tmp_path / filename)
    event_path = tmp_path / "event_mcp.yaml"
    document = yaml.safe_load(event_path.read_text())
    document["paths"]["/mcp/list_events/"]["post"]["operationId"] = "list_index_sets"
    event_path.write_text(yaml.safe_dump(document, sort_keys=False))

    with pytest.raises(RuntimeError, match="duplicate unified MCP tool name"):
        load_tool_registry(tmp_path)


def test_catalog_version_includes_product_metadata(monkeypatch):
    root = Path(__file__).resolve().parents[2] / "support-files" / "apigw" / "resources" / "internal" / "user"
    original_version = load_tool_registry(root).catalog_version

    monkeypatch.setitem(unified_registry.TITLES, "list_events", "更新后的事件标题")

    assert load_tool_registry(root).catalog_version != original_version


@pytest.mark.parametrize("action", ["set", "update", "delete"])
def test_clustering_remark_registry_requires_confirmation(action):
    tool = load_tool_registry().get(f"{action}_log_clustering_remark")
    assert tool.category == "log"
    assert tool.iam_action == "using_log_mcp"
    assert tool.capabilities == ("mutation",)
    assert tool.prerequisites == ("search_log_clustering_pattern",)
    assert tool.requires_confirmation and tool.forwards_confirmation
    assert "confirm" in tool.input_schema["required"]
    assert tool.input_schema["properties"]["confirm"]["enum"] == [True]
    assert tool.input_schema["properties"]["bk_biz_id"]["type"] == "string"
    assert tool.input_schema["properties"]["groups"]["additionalProperties"] == {"type": "string"}


@pytest.mark.parametrize("native", [True, False])
def test_remark_scope_is_consistent_in_lookup_and_schema(native):
    names = tuple(f"{action}_log_clustering_remark" for action in ("set", "update", "delete"))
    registry = load_tool_registry(native_tools=names if native else ())
    for name in names:
        tool = registry.get(name)
        for payload in (tool.summary(), tool.schema_payload(registry.catalog_version)):
            assert "仅支持本业务普通索引集" in payload["description"]
            assert "不支持跨空间、平台级或分组索引集" in payload["description"]
            assert "需使用原 MCP 权限" not in payload["description"]
            assert "require the original MCP permission" not in payload["description"]


def test_registry_requires_confirmation_for_dashboard_writes():
    registry = load_tool_registry(
        Path(__file__).resolve().parents[2] / "support-files" / "apigw" / "resources" / "internal" / "user"
    )

    for name in ("create_dashboard", "update_dashboard"):
        tool = registry.get(name)
        assert tool.risk == "mutation"
        assert tool.requires_confirmation is True
        assert tool.forwards_confirmation is False
        assert tool.input_schema["properties"]["configs"]["type"] == "object"
        assert tool.input_schema["properties"]["confirm"]["enum"] == [True]
        assert "confirm" in tool.input_schema["required"]

    log_collection = registry.get("list_log_collectors")
    assert log_collection.legacy_action_ids == ("using_log_collection_mcp", "view_business_v2")


def test_find_metrics_mode_matches_kernel_and_unified_contract():
    from kernel_api.resource.resource_find import FindMetricsResource
    from kernel_api.resource.unified_mcp import LookupToolSchemaResource

    schema = LookupToolSchemaResource().request(tool_name="find_metrics")["input_schema"]
    mode = FindMetricsResource.RequestSerializer().fields["mode"]
    assert "mode" not in schema["required"]
    assert "diagnostic" in mode.choices
    assert set(schema["properties"]["mode"]["enum"]) == set(mode.choices)
    assert schema["properties"]["mode"]["default"] == mode.default


def test_new_query_schemas_match_backend_constraints():
    root = Path(__file__).resolve().parents[2] / "support-files" / "apigw" / "resources" / "internal" / "user"
    apm = yaml.safe_load((root / "apm_mcp.yaml").read_text())
    relation = yaml.safe_load((root / "relation_mcp.yaml").read_text())

    profile_label_schema = apm["paths"]["/mcp/get_profile_label/"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    service_list_schema = apm["paths"]["/mcp/list_apm_services/"]["post"]["requestBody"]["content"]["application/json"][
        "schema"
    ]

    assert {"start_time", "end_time"} <= set(profile_label_schema["required"])
    assert service_list_schema["properties"]["service_names"]["default"] == []
    assert (
        relation["paths"]["/mcp/find_relations/"]["post"]["requestBody"]["content"]["application/json"]["schema"][
            "properties"
        ]["query_list"]["minItems"]
        == 1
    )
    assert (
        relation["paths"]["/mcp/find_relations_range/"]["post"]["requestBody"]["content"]["application/json"]["schema"][
            "properties"
        ]["query_list"]["minItems"]
        == 1
    )


def test_registry_hides_backend_derived_alert_fields():
    registry = load_tool_registry(
        Path(__file__).resolve().parents[2] / "support-files" / "apigw" / "resources" / "internal" / "user"
    )
    schema = registry.get("list_alerts").input_schema

    assert "bk_biz_ids" not in schema["properties"]
    assert "bk_biz_ids" not in schema["required"]
    assert "bk_biz_id" in schema["required"]


def test_every_executable_tool_has_exactly_one_executor():
    registry = load_tool_registry(
        Path(__file__).resolve().parents[2] / "support-files" / "apigw" / "resources" / "internal" / "user"
    )

    assert set(dispatcher.TOOL_EXECUTORS) == set(registry.names)


def test_alert_dispatcher_derives_backend_biz_array(monkeypatch):
    captured = {}

    def fake_request(_self, **kwargs):
        captured.update(kwargs)
        return {"ok": True}

    monkeypatch.setattr(dispatcher.ListAlertResource, "request", fake_request)

    result = dispatcher.dispatch_tool(
        "list_alerts",
        {"bk_biz_id": "789", "start_time": "1", "end_time": "2"},
    )

    assert result == {"ok": True}
    assert captured["bk_biz_id"] == "789"
    assert captured["bk_biz_ids"] == ["789"]


@pytest.mark.parametrize(
    ("tool_name", "resource_class", "tool_args"),
    [
        (
            "list_events",
            dispatcher.ListEventsResource,
            {"bk_biz_id": "789", "data_source_label": "custom", "data_type_label": "event"},
        ),
        (
            "search_spans",
            dispatcher.ListApmSpanResource,
            {"bk_biz_id": "789", "app_name": "demo", "start_time": "1", "end_time": "2"},
        ),
        (
            "get_profile_type",
            dispatcher.GetProfileTypeResource,
            {
                "bk_biz_id": "789",
                "app_name": "demo",
                "service_name": "api",
                "start_time": "1",
                "end_time": "2",
            },
        ),
        (
            "get_dashboard_detail_by_uid",
            dispatcher.GetDashboardDetail,
            {"bk_biz_id": "789", "dashboard_uid": "demo-dashboard"},
        ),
        (
            "get_dashboard_variable_value",
            dispatcher.GetDashboardVariableValueResource,
            {"bk_biz_id": "789", "type": "collect", "scenario": "os", "params": {}},
        ),
        (
            "find_relations",
            dispatcher.QueryMultiResourceRelationResource,
            {"bk_biz_id": "789", "query_list": [{"timestamp": 1, "source_info": {"pod": "demo"}}]},
        ),
    ],
)
def test_new_query_domain_dispatchers_reuse_existing_resources(monkeypatch, tool_name, resource_class, tool_args):
    captured = {}

    def fake_request(_self, **kwargs):
        captured.update(kwargs)
        return {"ok": True}

    monkeypatch.setattr(resource_class, "request", fake_request)

    assert dispatcher.dispatch_tool(tool_name, tool_args) == {"ok": True}
    assert captured == tool_args


def test_event_dispatcher_rejects_cross_space_table(monkeypatch):
    backend_called = False
    monkeypatch.setattr(
        dispatcher.ListEventsResource,
        "request",
        lambda _self, **_kwargs: [{"id": "allowed.event"}],
    )

    def fake_backend(_self, **_kwargs):
        nonlocal backend_called
        backend_called = True

    monkeypatch.setattr(dispatcher.SearchEventLogResource, "request", fake_backend)

    with pytest.raises(ValidationError):
        dispatcher.dispatch_tool(
            "search_event_log",
            {
                "bk_biz_id": "789",
                "data_source_label": "custom",
                "data_type_label": "event",
                "table": "other.event",
                "start_time": "1",
                "end_time": "2",
            },
        )

    assert backend_called is False


def test_apm_event_dispatcher_preserves_application_permission(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        dispatcher,
        "_ensure_apm_application_permission",
        lambda tool_args: captured.update(tool_args),
    )
    monkeypatch.setattr(
        dispatcher.SearchEventLogResource,
        "request",
        lambda _self, **kwargs: kwargs,
    )
    tool_args = {
        "bk_biz_id": "789",
        "data_source_label": "custom",
        "data_type_label": "event",
        "table": "apm.event",
        "start_time": "1",
        "end_time": "2",
        "app_name": "demo",
        "service_name": "api",
    }

    assert dispatcher.dispatch_tool("search_event_log", tool_args) == tool_args
    assert captured == tool_args


@pytest.mark.parametrize(
    ("tool_name", "resource_class"),
    [
        ("calculate_by_range", dispatcher.CalculateByRangeResource),
        ("list_apm_services", dispatcher.ServiceListResource),
        ("llm_mcp_search_traces", dispatcher.LLMListTracesResource),
        ("llm_mcp_search_flows", dispatcher.LLMListFlowsResource),
        ("llm_mcp_search_spans", dispatcher.LLMListSpansResource),
        ("llm_mcp_calculate_by_range", dispatcher.LLMCalculateByRangeResource),
    ],
)
def test_apm_web_dispatchers_preserve_application_permission(monkeypatch, tool_name, resource_class):
    captured = {}
    app_query = SimpleNamespace(
        values_list=lambda *_args, **_kwargs: SimpleNamespace(first=lambda: 9),
        values=lambda *_args: SimpleNamespace(
            first=lambda: {"application_id": 9, "app_name": "demo", "bk_biz_id": 789}
        ),
    )
    monkeypatch.setattr(dispatcher.Application.objects, "filter", lambda **kwargs: app_query)

    class FakeAPMPermission:
        def is_allowed(self, action, resources, raise_exception=False):
            captured["action"] = action.id
            captured["resources"] = resources
            captured["raise_exception"] = raise_exception
            return True

    monkeypatch.setattr(dispatcher, "Permission", FakeAPMPermission)
    monkeypatch.setattr(resource_class, "request", lambda _self, **kwargs: kwargs)
    tool_args = {"bk_biz_id": "789", "app_name": "demo"}

    assert dispatcher.dispatch_tool(tool_name, tool_args) == tool_args
    assert captured["action"] == ActionEnum.VIEW_APM_APPLICATION.id
    assert len(captured["resources"]) == 1
    assert captured["raise_exception"] is True


def test_lookup_tool_is_deterministic_and_permission_filtered(monkeypatch):
    permission = FakePermission(allowed_actions={"using_log_mcp"})
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: permission)

    result = unified_mcp.LookupToolResource().request(
        category="log",
        capability="query",
        available_only=True,
    )

    assert [tool["name"] for tool in result["tools"]] == ["search_logs"]
    assert result["tools"][0]["permission_state"] == "granted"
    assert "recommended_tool" not in result


def test_lookup_tool_filters_permission_for_target_space(monkeypatch):
    permission = FakePermission(
        allowed_actions={"using_log_mcp"},
        allowed_biz={(789, "using_log_mcp")},
    )
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: permission)

    allowed = unified_mcp.LookupToolResource().request(
        category="log",
        capability="query",
        bk_biz_id=789,
        available_only=True,
    )
    denied = unified_mcp.LookupToolResource().request(
        category="log",
        capability="query",
        bk_biz_id=790,
        available_only=True,
    )

    assert [tool["name"] for tool in allowed["tools"]] == ["search_logs"]
    assert denied["tools"] == []


def test_lookup_tool_requires_every_declared_execution_action(monkeypatch):
    primary_only = FakePermission(allowed_biz={(789, "using_log_collection_mcp")})
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: primary_only)

    denied = unified_mcp.LookupToolResource().request(
        tool_name="list_log_collectors",
        bk_biz_id=789,
        available_only=True,
    )

    assert denied["tools"] == []

    complete = FakePermission(allowed_biz={(789, "using_log_collection_mcp"), (789, "view_business_v2")})
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: complete)
    allowed = unified_mcp.LookupToolResource().request(
        tool_name="list_log_collectors",
        bk_biz_id=789,
        available_only=True,
    )

    assert allowed["tools"][0]["permission_state"] == "granted"


def test_lookup_tool_rejects_unknown_exact_name(monkeypatch):
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: FakePermission())

    with pytest.raises(ValidationError):
        unified_mcp.LookupToolResource().request(tool_name="query_logs")


def test_lookup_tool_schema_returns_permission_and_prerequisites():
    result = unified_mcp.LookupToolSchemaResource().request(tool_name="search_logs")

    assert result["permission"] == {
        "action_id": "using_log_mcp",
        "resource_type": "space",
        "resource_arg": "bk_biz_id",
    }
    assert [item["tool"] for item in result["prerequisites"]] == [
        "list_index_sets",
        "get_index_set_fields",
    ]
    assert result["limits"]["max_results"] == 10000
    assert result["execution"] == {"status": "executable", "requires_confirmation": False, "reason": ""}


def test_lookup_permissions_lists_current_user_scope(monkeypatch):
    permission = FakePermission(allowed_actions={"using_log_mcp"})
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: permission)

    result = unified_mcp.LookupPermissionsResource().request(category="log")

    assert result["authorized"] is True
    assert result["scopes"] == [
        {
            "category": "log",
            "tool_name": None,
            "action_id": "using_log_mcp",
            "resource": {"bk_biz_id": "789", "space_name": "demo"},
            "authorized": True,
        }
    ]
    assert result["missing_permissions"] == []


@pytest.mark.parametrize(
    ("category", "action_id"),
    [
        ("event", "using_log_mcp"),
        ("relation", "using_metrics_mcp"),
    ],
)
def test_lookup_permissions_preserves_categories_that_share_actions(monkeypatch, category, action_id):
    permission = FakePermission(allowed_biz={(789, action_id)})
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: permission)

    result = unified_mcp.LookupPermissionsResource().request(category=category, bk_biz_id=789)

    assert result["scopes"][0]["category"] == category
    assert result["scopes"][0]["action_id"] == action_id
    assert result["authorized"] is True


def test_lookup_permissions_returns_apply_guide_for_missing_scope(monkeypatch):
    permission = FakePermission()
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: permission)

    result = unified_mcp.LookupPermissionsResource().request(
        bk_biz_id=789,
        tool_name="search_logs",
        include_apply_guide=True,
    )

    assert result["authorized"] is False
    assert result["missing_permissions"][0]["action_id"] == "using_log_mcp"
    assert result["missing_permissions"][0]["apply_url"] == "https://iam.example.test/apply"
    assert permission.checked == [(789, "using_log_mcp", False)]


def test_legacy_fallback_requires_additional_execution_action():
    """The tool now uses native dual permissions; retain its legacy all-actions rule."""
    permission = FakePermission(allowed_biz={(789, "using_log_collection_mcp")})
    tool = unified_registry.get_tool_registry().get("list_log_collectors")
    states = unified_mcp._permission_state_by_action(permission, set(tool.legacy_action_ids), 789)
    assert states == {"using_log_collection_mcp": "granted", "view_business_v2": "missing"}
    assert unified_mcp._legacy_tool_state(tool, states) == "missing"
    permission.allowed_biz.add((789, "view_business_v2"))
    states = unified_mcp._permission_state_by_action(permission, set(tool.legacy_action_ids), 789)
    assert unified_mcp._legacy_tool_state(tool, states) == "granted"


def test_lookup_permissions_preserves_exempt_space_discovery(monkeypatch):
    monkeypatch.setattr(
        unified_mcp,
        "get_permission_client",
        lambda: (_ for _ in ()).throw(AssertionError("permission must not be queried")),
    )

    result = unified_mcp.LookupPermissionsResource().request(tool_name="search_spaces")

    assert result["authorized"] is True
    assert result["scopes"][0]["state"] == "exempt"
    assert result["missing_permissions"] == []


def test_lookup_metadata_formats_platform_visible_spaces(monkeypatch):
    monkeypatch.setattr(
        unified_mcp.ListSpacesResource,
        "request",
        lambda _self, **_kwargs: {
            "count": 2,
            "list": [
                {"id": 1, "space_uid": "bkcc__789", "space_type_id": "bkcc", "space_name": "demo"},
                {"id": 15, "space_uid": "bkci__project", "space_type_id": "bkci", "space_name": "project"},
            ],
        },
    )

    result = unified_mcp.LookupMetadataResource().request(metadata_type="spaces", space_name="demo")

    assert result["spaces"] == [
        {"space_name": "demo", "space_type": "bkcc", "bk_biz_id": "789"},
        {"space_name": "project", "space_type": "bkci", "bk_biz_id": "-15"},
    ]


def test_log_dispatcher_rejects_cross_space_index_set(monkeypatch):
    monkeypatch.setattr(
        dispatcher.GetIndexSetListResource,
        "request",
        lambda _self, **_kwargs: [{"index_set_id": 10001}],
    )
    monkeypatch.setattr(dispatcher.SearchLogResource, "request", lambda _self, **_kwargs: {"ok": True})

    with pytest.raises(ValidationError):
        dispatcher.dispatch_tool(
            "search_logs",
            {"bk_biz_id": "789", "index_set_id": 10002, "start_time": "1", "end_time": "2"},
        )

    assert dispatcher.dispatch_tool(
        "search_logs",
        {"bk_biz_id": "789", "index_set_id": 10001, "start_time": "1", "end_time": "2"},
    ) == {"ok": True}


def test_time_series_table_rejects_cross_space_reference(monkeypatch):
    from kernel_api.resource import metrics

    group = SimpleNamespace(bk_biz_id=999, bk_data_id=1)
    group_query = SimpleNamespace(first=lambda: group)
    data_source_query = SimpleNamespace(exists=lambda: False)
    monkeypatch.setattr(metrics.TimeSeriesGroup.objects, "filter", lambda **_kwargs: group_query)
    monkeypatch.setattr(metrics.DataSource.objects, "filter", lambda **_kwargs: data_source_query)
    monkeypatch.setattr(metrics, "get_request_tenant_id", lambda: "default")

    with pytest.raises(ValidationError):
        dispatcher._ensure_time_series_table_belongs_to_biz({"bk_biz_id": "789", "table_id": "other.table"})


@pytest.fixture
def execute_request(monkeypatch):
    request = RequestFactory().post("/")
    monkeypatch.setattr(unified_mcp, "get_request", lambda peaceful=False: request)
    return request


def test_execute_tool_checks_permission_and_dispatches(monkeypatch, execute_request):
    permission = FakePermission(allowed_biz={(789, "using_log_mcp")})
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: permission)
    monkeypatch.setattr(
        unified_mcp,
        "dispatch_tool",
        lambda tool_name, tool_args: {"called": tool_name, "args": tool_args},
    )

    result = unified_mcp.ExecuteToolResource().request(
        tool_name="list_index_sets",
        tool_args={"bk_biz_id": "789"},
    )

    assert result["status"] == "success"
    assert result["data"]["called"] == "list_index_sets"
    assert execute_request.biz_id == 789
    assert permission.checked == [(789, "using_log_mcp", True)]


def test_execute_tool_rejects_private_mcp_tool_as_unknown():
    with pytest.raises(ValidationError, match="unknown unified MCP tool"):
        unified_mcp.ExecuteToolResource().request(tool_name="search_openclaw_spans", tool_args={})


def test_execute_tool_requires_confirmation_and_strips_unified_only_field(monkeypatch, execute_request):
    permission = FakePermission(allowed_biz={(789, "using_dashboard_mcp")})
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: permission)
    dispatch = Mock(return_value={"ok": True})
    monkeypatch.setattr(unified_mcp, "dispatch_tool", dispatch)
    args = {"bk_biz_id": "789", "configs": {"grafana/demo.json": "{}"}}

    with pytest.raises(ValidationError, match="confirm"):
        unified_mcp.ExecuteToolResource().request(tool_name="create_dashboard", tool_args=args)
    dispatch.assert_not_called()

    result = unified_mcp.ExecuteToolResource().request(
        tool_name="create_dashboard",
        tool_args={**args, "confirm": True},
    )

    assert result["data"] == {"ok": True}
    dispatch.assert_called_once_with("create_dashboard", args)


def test_unified_probe_requires_and_forwards_explicit_confirmation(monkeypatch, execute_request):
    name = "run_uptime_check_test"
    permission = FakePermission(allowed_biz={(789, "using_uptime_check_edit_mcp")})
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: permission)
    dispatch = Mock(return_value={"ok": True})
    monkeypatch.setattr(unified_mcp, "dispatch_tool", dispatch)
    args = {"bk_biz_id": "789", "protocol": "ICMP", "config": {}, "node_id_list": [11]}

    for extra in ({}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}):
        with pytest.raises(ValidationError):
            unified_mcp.ExecuteToolResource().request(tool_name=name, tool_args={**args, **extra})
    dispatch.assert_not_called()

    confirmed = {**args, "confirm": True}
    unified_mcp.ExecuteToolResource().request(tool_name=name, tool_args=confirmed)
    assert permission.checked == [(789, "using_uptime_check_edit_mcp", True)]
    dispatch.assert_called_once_with(name, confirmed)


def test_execute_tool_preserves_permission_exempt_space_discovery(monkeypatch):
    monkeypatch.setattr(
        unified_mcp,
        "get_permission_client",
        lambda: (_ for _ in ()).throw(AssertionError("permission must not be queried")),
    )
    dispatch = Mock(return_value={"ok": True})
    monkeypatch.setattr(unified_mcp, "dispatch_tool", dispatch)

    result = unified_mcp.ExecuteToolResource().request(
        tool_name="search_spaces",
        tool_args={"space_name": "demo"},
    )

    assert result["data"] == {"ok": True}
    dispatch.assert_called_once_with("search_spaces", {"space_name": "demo"})


def test_execute_tool_requires_space_context(monkeypatch):
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: FakePermission())

    with pytest.raises(ValidationError):
        unified_mcp.ExecuteToolResource().request(tool_name="list_index_sets", tool_args={})


def test_execute_tool_rejects_invalid_business_id(monkeypatch):
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: FakePermission())

    with pytest.raises(ValidationError):
        unified_mcp.ExecuteToolResource().request(
            tool_name="list_index_sets",
            tool_args={"bk_biz_id": "not-an-id"},
        )


def test_execute_tool_rejects_undeclared_nested_arguments(monkeypatch):
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: FakePermission())

    with pytest.raises(ValidationError, match="target_info_show"):
        unified_mcp.ExecuteToolResource().request(
            tool_name="find_relations",
            tool_args={
                "bk_biz_id": "789",
                "query_list": [
                    {
                        "timestamp": 1,
                        "source_info": {"pod": "demo"},
                        "target_info_show": True,
                    }
                ],
            },
        )


def test_execute_tool_accepts_apm_event_scope(monkeypatch, execute_request):
    permission = FakePermission(allowed_biz={(789, "using_log_mcp")})
    monkeypatch.setattr(unified_mcp, "get_permission_client", lambda: permission)
    monkeypatch.setattr(unified_mcp, "dispatch_tool", lambda tool_name, tool_args: tool_args)
    tool_args = {
        "bk_biz_id": "789",
        "data_source_label": "custom",
        "data_type_label": "event",
        "table": "apm.event",
        "start_time": "1",
        "end_time": "2",
        "app_name": "demo",
        "service_name": "api",
    }

    result = unified_mcp.ExecuteToolResource().request(tool_name="search_event_log", tool_args=tool_args)

    assert result["data"] == tool_args


def test_execute_tool_rejects_global_profile_label_scope():
    tool_args = {
        "bk_biz_id": "789",
        "app_name": "demo",
        "service_name": "api",
        "start_time": 1,
        "end_time": 2,
        "global_query": True,
    }

    with pytest.raises(ValidationError, match="global_query"):
        unified_mcp.ExecuteToolResource().request(tool_name="get_profile_label", tool_args=tool_args)


def test_middleware_exempts_only_unified_facade_lookup_path(monkeypatch):
    monkeypatch.setattr(AuthenticationMiddleware, "_report_mcp_metric", lambda *_args, **_kwargs: None)
    middleware = AuthenticationMiddleware(lambda _request: None)

    unified_request = RequestFactory().post(
        "/api/v4/unified_mcp/lookup_tool/",
        data=json.dumps({"category": "log"}),
        content_type="application/json",
        HTTP_X_BKAPI_MCP_SERVER_NAME="bk-monitor-prod-unified",
    )
    other_request = RequestFactory().post(
        "/api/v4/other/lookup_tool/",
        data=json.dumps({"category": "log"}),
        content_type="application/json",
        HTTP_X_BKAPI_MCP_SERVER_NAME="bk-monitor-prod-unified",
    )

    # Only the business action is exempt. A username without a verified gateway identity is insufficient.
    assert middleware._handle_mcp_auth(unified_request, username="test-user").status_code == 403
    for request in (unified_request, other_request):
        request.user = SimpleNamespace(username="test-user", tenant_id="demo", is_authenticated=True)
        request.jwt = SimpleNamespace(is_valid=True, user={"verified": True, "username": request.user.username})
        request.META["HTTP_X_BK_TENANT_ID"] = request.user.tenant_id

    assert middleware._handle_mcp_auth(unified_request, username="test-user") is None
    denied = middleware._handle_mcp_auth(other_request, username="test-user")
    assert denied.status_code == 403
    assert denied.content == b"Missing bk_biz_id in request parameters"


def test_middleware_routes_unified_execute_permission_from_inner_tool(monkeypatch):
    captured = {}

    class FakeMCPPermission:
        def __init__(self, action):
            captured["action"] = action.id
            self.actions = [action]

        def has_permission(self, request, _view):
            captured["bk_biz_id"] = request.biz_id
            return True

    monkeypatch.setattr("bkmonitor.iam.action.get_action_by_id", lambda action_id: SimpleNamespace(id=action_id))
    monkeypatch.setattr("bkmonitor.iam.drf.MCPPermission", FakeMCPPermission)
    monkeypatch.setattr(AuthenticationMiddleware, "_report_mcp_metric", lambda *_args, **_kwargs: None)

    request = RequestFactory().post(
        "/api/v4/unified_mcp/execute_tool/",
        data=json.dumps({"tool_name": "search_logs", "tool_args": {"bk_biz_id": "789"}}),
        content_type="application/json",
        HTTP_X_BKAPI_MCP_SERVER_NAME="bk-monitor-prod-unified",
    )
    request.user = SimpleNamespace(username="test-user", tenant_id="default")

    response = AuthenticationMiddleware(lambda _request: None)._handle_mcp_auth(request, username="test-user")

    assert response is None
    assert captured == {"action": "using_log_mcp", "bk_biz_id": 789}
    assert request.unified_mcp_permission_checked is True


def test_middleware_rejects_unknown_unified_inner_tool(monkeypatch):
    monkeypatch.setattr(AuthenticationMiddleware, "_report_mcp_metric", lambda *_args, **_kwargs: None)
    request = RequestFactory().post(
        "/api/v4/unified_mcp/execute_tool/",
        data=json.dumps({"tool_name": "unknown_tool", "tool_args": {"bk_biz_id": "789"}}),
        content_type="application/json",
        HTTP_X_BKAPI_MCP_SERVER_NAME="bk-monitor-prod-unified",
    )

    response = AuthenticationMiddleware(lambda _request: None)._handle_mcp_auth(request, username="test-user")

    assert response.status_code == 403
    assert response.content == b"Invalid unified MCP tool"


def test_middleware_rejects_private_mcp_tool_as_unknown(monkeypatch):
    monkeypatch.setattr(AuthenticationMiddleware, "_report_mcp_metric", lambda *_args, **_kwargs: None)
    request = RequestFactory().post(
        "/api/v4/unified_mcp/execute_tool/",
        data=json.dumps({"tool_name": "search_openclaw_spans", "tool_args": {}}),
        content_type="application/json",
        HTTP_X_BKAPI_MCP_SERVER_NAME="bk-monitor-prod-unified",
    )

    response = AuthenticationMiddleware(lambda _request: None)._handle_mcp_auth(request, username="test-user")

    assert response.status_code == 403
    assert response.content == b"Invalid unified MCP tool"


def test_middleware_preserves_exempt_space_discovery(monkeypatch):
    report = Mock()
    monkeypatch.setattr(AuthenticationMiddleware, "_report_mcp_metric", report)
    request = RequestFactory().post(
        "/api/v4/unified_mcp/execute_tool/",
        data=json.dumps({"tool_name": "search_spaces", "tool_args": {"space_name": "demo"}}),
        content_type="application/json",
        HTTP_X_BKAPI_MCP_SERVER_NAME="bk-monitor-prod-unified",
    )

    response = AuthenticationMiddleware(lambda _request: None)._handle_mcp_auth(request, username="test-user")

    assert response is None
    assert request.unified_mcp_permission_checked is True
    report.assert_called_once()


def test_middleware_rejects_non_object_unified_tool_args(monkeypatch):
    monkeypatch.setattr(AuthenticationMiddleware, "_report_mcp_metric", lambda *_args, **_kwargs: None)
    request = RequestFactory().post(
        "/api/v4/unified_mcp/execute_tool/",
        data=json.dumps({"tool_name": "search_logs", "tool_args": ["invalid"]}),
        content_type="application/json",
        HTTP_X_BKAPI_MCP_SERVER_NAME="bk-monitor-prod-unified",
    )

    response = AuthenticationMiddleware(lambda _request: None)._handle_mcp_auth(request, username="test-user")

    assert response.status_code == 403
    assert response.content == b"Invalid unified MCP tool_args"

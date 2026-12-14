"""Unit tests for the dashboard variable value MCP facade."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rest_framework.exceptions import PermissionDenied, ValidationError

from constants.data_source import DataSourceLabel, DataTypeLabel
from constants.strategy import SYSTEM_EVENT_RT_TABLE_ID
from kernel_api.resource import dashboard_variable as dv
from kernel_api.unified_mcp import permissions as mcp_permissions


def _mcp_request(username="alice", tenant_id="system", verified=True):
    return SimpleNamespace(
        META={
            "HTTP_X_BKAPI_MCP_SERVER_NAME": "bk-monitor-prod-dashboard-query",
            "HTTP_X_BK_TENANT_ID": tenant_id,
        },
        user=SimpleNamespace(is_authenticated=True, username=username, tenant_id=tenant_id),
        jwt=SimpleNamespace(is_valid=True, user={"verified": verified, "username": username}),
        native_mcp_tool="get_dashboard_variable_value",
        unified_mcp_operation=None,
    )


def _patch_space(monkeypatch, *, space_uid="bkcc__2", is_global=False, exists=True):
    monkeypatch.setattr(dv, "bk_biz_id_to_space_uid", lambda bk_biz_id: space_uid if exists else None)
    monkeypatch.setattr(
        dv.SpaceApi,
        "get_space_detail",
        lambda space_uid=None: SimpleNamespace(space_uid=space_uid, is_global=is_global) if exists else None,
    )


def _patch_basic_env(monkeypatch, *, request=None, allowed_actions=None):
    req = request or _mcp_request()
    monkeypatch.setattr(dv, "get_request", lambda peaceful=True: req)
    monkeypatch.setattr("kernel_api.resource.mcp_response.get_request", lambda peaceful=True: req)
    monkeypatch.setattr(dv, "get_request_tenant_id", lambda: req.user.tenant_id)
    _patch_space(monkeypatch)

    checked_actions: list[tuple[int, tuple[str, ...]]] = []

    def fake_monitor_perm(r, bk_biz_id, action_ids):
        checked_actions.append((bk_biz_id, tuple(action_ids)))
        if allowed_actions is not None and not any(a in allowed_actions for a in action_ids):
            raise PermissionDenied("denied")
        return action_ids[0]

    monkeypatch.setattr(dv, "ensure_monitor_business_permission", fake_monitor_perm)
    return req, checked_actions


@pytest.mark.parametrize(
    ("scenario", "scope_type", "params", "expected_action", "backend_method"),
    [
        (
            "os",
            "host",
            {"label_field": "bk_host_name", "value_field": "bk_host_innerip", "where": []},
            "view_host_v2",
            "query_cmdb",
        ),
        (
            "os",
            "module",
            {"label_field": "bk_module_name", "value_field": "bk_module_id"},
            "view_host_v2",
            "query_cmdb",
        ),
        (
            "os",
            "set",
            {"label_field": "", "value_field": "bk_set_id"},
            "view_host_v2",
            "query_cmdb",
        ),
        (
            "os",
            "service_instance",
            {"label_field": "name", "value_field": "service_instance_id"},
            "view_host_v2",
            "query_cmdb",
        ),
        ("os", "collect", {}, "view_collection_v2", "query_collect"),
        (
            "os",
            "prometheus",
            {"promql": "label_values(up, instance)", "start_time": 1700000000, "end_time": 1700003600},
            "explore_metric_v2",
            "query_promql",
        ),
        (
            "kubernetes",
            "cluster",
            {"label_field": "name", "value_field": "bcs_cluster_id"},
            "view_business_v2",
            "query_kubernetes",
        ),
        (
            "kubernetes",
            "namespace",
            {"label_field": "namespace", "value_field": "namespace"},
            "view_business_v2",
            "query_kubernetes",
        ),
        (
            "kubernetes",
            "pod",
            {"label_field": "name", "value_field": "name"},
            "view_business_v2",
            "query_kubernetes",
        ),
        (
            "kubernetes",
            "container",
            {"label_field": "name", "value_field": "pod_name|name"},
            "view_business_v2",
            "query_kubernetes",
        ),
        (
            "kubernetes",
            "node",
            {"label_field": "name", "value_field": "ip"},
            "view_business_v2",
            "query_kubernetes",
        ),
        (
            "kubernetes",
            "service",
            {"label_field": "name", "value_field": "name"},
            "view_business_v2",
            "query_kubernetes",
        ),
    ],
)
def test_all_non_dimension_types_validate_authorize_and_normalize(
    monkeypatch, scenario, scope_type, params, expected_action, backend_method
):
    _, checked_actions = _patch_basic_env(monkeypatch)
    monkeypatch.setattr(dv.api.cmdb, "get_object_attribute", lambda bk_obj_id=None: [])
    monkeypatch.setattr(
        dv.GetVariableValue,
        backend_method,
        lambda self, *args, **kwargs: [{"label": 123, "value": None}, {"label": "ok", "value": "v1"}],
    )

    result = dv.GetDashboardVariableValueResource().request(
        bk_biz_id=2,
        scenario=scenario,
        type=scope_type,
        params=params,
    )

    assert result == [{"label": "123", "value": ""}, {"label": "ok", "value": "v1"}]
    assert len(checked_actions) == 1
    assert checked_actions[0][0] == 2
    assert expected_action in checked_actions[0][1]


def test_negative_bcs_space_is_supported_and_global_space_is_rejected(monkeypatch):
    _patch_basic_env(monkeypatch)
    _patch_space(monkeypatch, space_uid="bkci__demo", is_global=False)
    monkeypatch.setattr(
        dv.GetVariableValue,
        "query_kubernetes",
        lambda self, scope_type, bk_biz_id, params: [{"label": "ns-a", "value": "ns-a"}],
    )

    result = dv.GetDashboardVariableValueResource().request(
        bk_biz_id=-1001,
        scenario="kubernetes",
        type="namespace",
        params={"label_field": "namespace", "value_field": "namespace"},
    )
    assert result == [{"label": "ns-a", "value": "ns-a"}]

    _patch_space(monkeypatch, space_uid="bkcc__global", is_global=True)
    with pytest.raises(ValidationError, match="Global query spaces"):
        dv.GetDashboardVariableValueResource().request(
            bk_biz_id=-1001,
            scenario="kubernetes",
            type="namespace",
            params={"label_field": "namespace", "value_field": "namespace"},
        )


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        ({"bk_biz_id": 0, "type": "collect", "params": {}}, "0 is not allowed"),
        ({"bk_biz_id": 2, "scenario": "os", "type": "cluster", "params": {}}, "Unsupported variable type"),
        ({"bk_biz_id": 2, "scenario": "kubernetes", "type": "host", "params": {}}, "Unsupported variable type"),
        ({"bk_biz_id": 2, "type": "collect", "params": {"extra": 1}}, "Unsupported parameter keys"),
        (
            {"bk_biz_id": 2, "type": "host", "params": {"label_field": "bk_host_name", "value_field": ""}},
            "non-empty string",
        ),
        (
            {"bk_biz_id": 2, "type": "host", "params": {"label_field": "bk_host_name", "value_field": "|||"}},
            "at least one field",
        ),
        (
            {"bk_biz_id": 2, "type": "host", "params": {"label_field": "__class__", "value_field": "bk_host_id"}},
            "Unsupported label_field",
        ),
        (
            {
                "bk_biz_id": 2,
                "scenario": "kubernetes",
                "type": "node",
                "params": {"label_field": "namespace", "value_field": "ip"},
            },
            "Unsupported label_field",
        ),
        (
            {
                "bk_biz_id": 2,
                "type": "prometheus",
                "params": {"promql": "label_values(up, job)", "start_time": 200, "end_time": 100},
            },
            "greater than start_time",
        ),
        (
            {
                "bk_biz_id": 2,
                "type": "dimension",
                "params": {
                    "data_source_label": "prometheus",
                    "data_type_label": "time_series",
                    "field": "instance",
                    "metric_field": "up",
                    "result_table_id": "default",
                },
            },
            "type='prometheus'",
        ),
        (
            {
                "bk_biz_id": 2,
                "type": "dimension",
                "params": {
                    "data_source_label": "bk_monitor",
                    "data_type_label": "time_series",
                    "field": "device_name",
                    "metric_field": "usage",
                    "result_table_id": "system.cpu_summary",
                    "filter_dict": {"bk_biz_id": 999},
                },
            },
            "filter_dict",
        ),
        (
            {
                "bk_biz_id": 2,
                "type": "dimension",
                "params": {
                    "data_source_label": "bk_monitor",
                    "data_type_label": "time_series",
                    "field": "device_name",
                    "metric_field": "usage",
                    "result_table_id": "system.cpu_summary",
                    "start_time": 100,
                },
            },
            "provided together",
        ),
        (
            {
                "bk_biz_id": 2,
                "type": "dimension",
                "params": {
                    "data_source_label": "bk_monitor",
                    "data_type_label": "time_series",
                    "field": "device_name",
                    "metric_field": "usage",
                    "result_table_id": "system.cpu_summary",
                    "where": [{"key": "ip", "method": "bad_op", "value": ["127.0.0.1"]}],
                },
            },
            "not supported",
        ),
        (
            {
                "bk_biz_id": 2,
                "type": "dimension",
                "params": {
                    "data_source_label": "bk_monitor",
                    "data_type_label": "time_series",
                    "field": "device_name",
                    "metric_field": "usage",
                    "result_table_id": "system.cpu_summary",
                    "where": [{"key": "ip", "method": "eq", "value": [{"nested": True}]}],
                },
            },
            "scalar value",
        ),
    ],
)
def test_validation_rejects_malformed_requests_with_400(monkeypatch, payload, match):
    _patch_basic_env(monkeypatch)
    monkeypatch.setattr(dv.api.cmdb, "get_object_attribute", lambda bk_obj_id=None: [])
    with pytest.raises(ValidationError, match=match):
        dv.GetDashboardVariableValueResource().request(**payload)


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        ({"bk_biz_id": "2.0", "type": "collect", "params": {}}, "valid integer"),
        ({"bk_biz_id": True, "type": "collect", "params": {}}, "valid integer"),
        (
            {
                "bk_biz_id": 2,
                "type": "host",
                "params": {
                    "label_field": "bk_host_name",
                    "value_field": "bk_host_innerip",
                    "where": [{"key": "_extra_attr", "method": "eq", "value": ["x"]}],
                },
            },
            "Unsupported where",
        ),
        (
            {
                "bk_biz_id": 2,
                "scenario": "kubernetes",
                "type": "node",
                "params": {
                    "label_field": "name",
                    "value_field": "ip",
                    "where": [{"key": "namespace", "method": "eq", "value": ["default"]}],
                },
            },
            "Unsupported where",
        ),
        (
            {
                "bk_biz_id": 2,
                "scenario": "kubernetes",
                "type": "node",
                "params": {
                    "label_field": "name",
                    "value_field": "ip",
                    "where": [{"key": "name", "method": "gt", "value": ["1"]}],
                },
            },
            "not supported",
        ),
        (
            {
                "bk_biz_id": 2,
                "type": "host",
                "params": {
                    "label_field": "bk_host_name",
                    "value_field": "bk_host_id",
                    "where": [{"key": "bk_host_id", "method": "gt", "value": []}],
                },
            },
            "must be non-empty",
        ),
        (
            {
                "bk_biz_id": 2,
                "type": "host",
                "params": {
                    "label_field": "bk_host_name",
                    "value_field": "bk_host_id",
                    "where": [{"key": "bk_host_id", "method": "gte", "value": ["not-a-num"]}],
                },
            },
            "must be numeric",
        ),
        (
            {
                "bk_biz_id": 2,
                "type": "host",
                "params": {
                    "label_field": "bk_host_name",
                    "value_field": "bk_host_id",
                    "where": [{"key": "bk_host_id", "method": "gt", "value": [10**400]}],
                },
            },
            "must be numeric",
        ),
        ({"bk_biz_id": "²", "type": "collect", "params": {}}, "valid integer"),
        (
            {
                "bk_biz_id": 2,
                "type": "host",
                "params": {
                    "label_field": "bk_host_name",
                    "value_field": "bk_host_id",
                    "where": [{"key": "bk_host_name", "method": "reg", "value": ["[unclosed"]}],
                },
            },
            "not a valid regex",
        ),
        (
            {
                "bk_biz_id": 2,
                "type": "dimension",
                "params": {
                    "data_source_label": "bk_log_search",
                    "data_type_label": "log",
                    "field": "level",
                    "metric_field": "_index",
                    "result_table_id": "2_bklog.demo",
                    "index_set_id": 42,
                    "query_string": "level:error",
                },
            },
            "Unsupported parameter keys: query_string",
        ),
    ],
)
def test_hardened_validation_rejects_bad_biz_id_where_and_query_string(monkeypatch, payload, match):
    _patch_basic_env(monkeypatch)
    monkeypatch.setattr(dv.api.cmdb, "get_object_attribute", lambda bk_obj_id=None: [])
    with pytest.raises(ValidationError, match=match):
        dv.GetDashboardVariableValueResource().request(**payload)


def test_cmdb_permission_runs_before_cmdb_metadata_lookup(monkeypatch):
    _patch_basic_env(monkeypatch, allowed_actions=set())
    cmdb_meta = Mock()
    monkeypatch.setattr(dv.api.cmdb, "get_object_attribute", cmdb_meta)

    with pytest.raises(PermissionDenied):
        dv.GetDashboardVariableValueResource().request(
            bk_biz_id=2,
            type="host",
            params={"label_field": "bk_host_name", "value_field": "bk_host_innerip"},
        )
    cmdb_meta.assert_not_called()


def test_dimension_metric_checks_permission_table_ownership_and_disables_cookies(monkeypatch):
    _, checked_actions = _patch_basic_env(monkeypatch)
    ownership = Mock()
    monkeypatch.setattr(dv, "_ensure_metric_result_table_belongs_to_biz", ownership)
    captured = {}

    def fake_exec(
        self,
        bk_biz_id,
        resolved,
        *,
        allow_cookies_filter=True,
        restrict_translation_to_biz=False,
        space_uid=None,
    ):
        captured["bk_biz_id"] = bk_biz_id
        captured["resolved"] = resolved
        captured["allow_cookies_filter"] = allow_cookies_filter
        captured["restrict_translation_to_biz"] = restrict_translation_to_biz
        captured["space_uid"] = space_uid
        return [{"label": "cpu-total", "value": "cpu-total"}]

    monkeypatch.setattr(dv.GetVariableValue, "query_dimension_from_resolved", fake_exec)

    result = dv.GetDashboardVariableValueResource().request(
        bk_biz_id=2,
        type="dimension",
        params={
            "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
            "data_type_label": "",
            "field": "tags.device_name",
            "metric_field": "usage",
            "result_table_id": "system.cpu_summary",
            "where": [{"key": "bk_target_ip", "method": "eq", "value": ["127.0.0.1"], "condition": "and"}],
        },
    )

    assert result == [{"label": "cpu-total", "value": "cpu-total"}]
    assert checked_actions == [(2, ("explore_metric_v2", "using_metrics_mcp"))]
    ownership.assert_called_once_with(
        2,
        "system.cpu_summary",
        data_source_label=DataSourceLabel.BK_MONITOR_COLLECTOR,
        data_type_label=DataTypeLabel.TIME_SERIES,
        data_label="",
    )
    assert captured["allow_cookies_filter"] is False
    assert captured["restrict_translation_to_biz"] is True
    assert captured["space_uid"] == "bkcc__2"
    assert captured["resolved"]["fields"] == ["device_name"]
    assert captured["resolved"]["data_type_label"] == DataTypeLabel.TIME_SERIES


def test_dimension_bkdata_checks_bkbase_table_ownership(monkeypatch):
    _, checked_actions = _patch_basic_env(monkeypatch)
    bkbase_check = Mock(side_effect=ValidationError({"table_id": "foreign bkbase table"}))
    monkeypatch.setattr(dv, "ensure_bkbase_result_table_belongs_to_biz", bkbase_check)
    exec_mock = Mock()
    monkeypatch.setattr(dv.GetVariableValue, "query_dimension_from_resolved", exec_mock)

    with pytest.raises(ValidationError, match="foreign bkbase table"):
        dv.GetDashboardVariableValueResource().request(
            bk_biz_id=2,
            type="dimension",
            params={
                "data_source_label": DataSourceLabel.BK_DATA,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "field": "region",
                "metric_field": "cnt",
                "result_table_id": "999_other_table",
            },
        )

    assert checked_actions == [(2, ("explore_metric_v2", "using_metrics_mcp"))]
    bkbase_check.assert_called_once_with(2, "999_other_table")
    exec_mock.assert_not_called()

    # Even for an authorized BkBase table, SQL expressions in field / metric_field / where.key are rejected.
    monkeypatch.setattr(dv, "ensure_bkbase_result_table_belongs_to_biz", lambda bk_biz_id, table_id: None)
    for bad_params, match in (
        (
            {
                "data_source_label": DataSourceLabel.BK_DATA,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "field": "region FROM other_table",
                "metric_field": "cnt",
                "result_table_id": "2_ok_table",
            },
            "Invalid BkBase dimension identifier",
        ),
        (
            {
                "data_source_label": DataSourceLabel.BK_DATA,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "field": "region",
                "metric_field": "cnt; DROP TABLE x",
                "result_table_id": "2_ok_table",
            },
            "Invalid BkBase metric identifier",
        ),
        (
            {
                "data_source_label": DataSourceLabel.BK_DATA,
                "data_type_label": DataTypeLabel.TIME_SERIES,
                "field": "region",
                "metric_field": "cnt",
                "result_table_id": "2_ok_table",
                "where": [{"key": "a=1 OR 1", "method": "eq", "value": ["1"]}],
            },
            "Invalid BkBase where",
        ),
    ):
        with pytest.raises(ValidationError, match=match):
            dv.GetDashboardVariableValueResource().request(bk_biz_id=2, type="dimension", params=bad_params)
    exec_mock.assert_not_called()


def test_dimension_log_checks_index_set_visibility_and_permission(monkeypatch):
    req, _ = _patch_basic_env(monkeypatch)
    log_perm = Mock()
    monkeypatch.setattr(dv, "ensure_log_index_set_permission", log_perm)
    monkeypatch.setattr(
        dv.GetVariableValue,
        "query_dimension_from_resolved",
        lambda self, bk_biz_id, resolved, **kwargs: [{"label": "err", "value": "err"}],
    )

    result = dv.GetDashboardVariableValueResource().request(
        bk_biz_id=2,
        type="dimension",
        params={
            "data_source_label": "log",
            "data_type_label": "log",
            "field": "level",
            "metric_field": "_index",
            "result_table_id": "2_bklog.demo",
            "index_set_id": 42,
        },
    )

    assert result == [{"label": "err", "value": "err"}]
    log_perm.assert_called_once_with(req, 2, 42)


def test_dimension_system_event_checks_permission_even_for_static_result(monkeypatch):
    _, checked_actions = _patch_basic_env(monkeypatch, allowed_actions={"explore_metric_v2"})

    result = dv.GetDashboardVariableValueResource().request(
        bk_biz_id=2,
        type="dimension",
        params={
            "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
            "data_type_label": DataTypeLabel.EVENT,
            "field": "signal",
            "metric_field": "corefile-gse",
            "result_table_id": SYSTEM_EVENT_RT_TABLE_ID,
        },
    )
    assert len(result) > 0
    assert checked_actions == [(2, ("explore_metric_v2", "using_log_mcp"))]

    _patch_basic_env(monkeypatch, allowed_actions=set())
    with pytest.raises(PermissionDenied):
        dv.GetDashboardVariableValueResource().request(
            bk_biz_id=2,
            type="dimension",
            params={
                "data_source_label": DataSourceLabel.BK_MONITOR_COLLECTOR,
                "data_type_label": DataTypeLabel.EVENT,
                "field": "signal",
                "metric_field": "corefile-gse",
                "result_table_id": SYSTEM_EVENT_RT_TABLE_ID,
            },
        )


def test_dimension_unknown_data_source_fails_closed(monkeypatch):
    _patch_basic_env(monkeypatch)
    with pytest.raises(ValidationError, match="Unsupported dimension data source"):
        dv.GetDashboardVariableValueResource().request(
            bk_biz_id=2,
            type="dimension",
            params={
                "data_source_label": "unknown_source",
                "data_type_label": "time_series",
                "field": "env",
                "metric_field": "cnt",
                "result_table_id": "demo.table",
            },
        )


def test_ensure_log_index_set_permission_falls_back_to_owner_space_search_log_v2(monkeypatch):
    req = _mcp_request()
    monkeypatch.setattr(mcp_permissions, "_principal", lambda request, bk_biz_id=None: req.user)
    monkeypatch.setattr(
        mcp_permissions,
        "log_index_sets",
        lambda user, bk_biz_id: [
            {
                "index_set_id": 42,
                "index_set_name": "demo-log",
                "bk_biz_id": -7,
                "space_uid": "bkci__demo",
                "is_platform_index": False,
                "is_group": False,
            }
        ],
    )
    monkeypatch.setattr("bkm_space.utils.space_uid_to_bk_biz_id", lambda uid: -7 if uid == "bkci__demo" else None)

    monitor_client = Mock()
    monitor_client.is_allowed.return_value = False
    monkeypatch.setattr(
        mcp_permissions,
        "_monitor_permission",
        lambda user: SimpleNamespace(
            iam_client=monitor_client,
            make_request=lambda action, resources: SimpleNamespace(action=action, resources=resources),
        ),
    )
    monkeypatch.setattr(
        mcp_permissions,
        "_business_resource",
        lambda bk_biz_id: SimpleNamespace(system="bk_monitorv3", type="space", id=str(bk_biz_id)),
    )

    log_client = Mock()
    log_client.is_allowed.return_value = True
    monkeypatch.setattr(mcp_permissions, "_log_iam", lambda user: log_client)

    item = mcp_permissions.ensure_log_index_set_permission(req, 2, 42)
    assert item["index_set_id"] == 42
    native_query = log_client.is_allowed.call_args.args[0]
    assert native_query.system == "bk_log_search"
    assert native_query.action.id == "search_log_v2"
    assert native_query.resources[0].attribute["bk_biz_id"] == "-7"
    assert native_query.resources[0].attribute["_bk_iam_path_"] == "/space,-7/"


def test_principal_rejects_malformed_biz_id_with_validation_error():
    req = _mcp_request()
    for bad_value in ("not-an-int", "2.0", 2.0, True, "²", "١٢٣"):
        with pytest.raises(ValidationError):
            mcp_permissions._principal(req, bad_value)


def test_related_space_log_index_set_does_not_bypass_owner_space_iam(monkeypatch):
    req = _mcp_request()
    monkeypatch.setattr(mcp_permissions, "_principal", lambda request, bk_biz_id=None: req.user)
    monkeypatch.setattr(
        mcp_permissions,
        "log_index_sets",
        lambda user, bk_biz_id: [
            {
                "index_set_id": 42,
                "index_set_name": "related-log",
                "bk_biz_id": -7,
                "space_uid": "bkci__related",
                "is_platform_index": False,
                "is_group": False,
            }
        ],
    )
    monkeypatch.setattr("bkm_space.utils.space_uid_to_bk_biz_id", lambda uid: -7 if uid == "bkci__related" else None)

    checked_legacy_spaces: list[str] = []
    monitor_client = Mock()
    monitor_client.is_allowed.side_effect = lambda query: (
        checked_legacy_spaces.append(query.resources[0].id),
        query.resources[0].id == "2",
    )[1]
    monkeypatch.setattr(
        mcp_permissions,
        "_monitor_permission",
        lambda user: SimpleNamespace(
            iam_client=monitor_client,
            make_request=lambda action, resources: SimpleNamespace(action=action, resources=resources),
        ),
    )
    monkeypatch.setattr(
        mcp_permissions,
        "_business_resource",
        lambda bk_biz_id: SimpleNamespace(system="bk_monitorv3", type="space", id=str(bk_biz_id)),
    )
    log_client = Mock()
    log_client.is_allowed.return_value = False
    monkeypatch.setattr(mcp_permissions, "_log_iam", lambda user: log_client)

    # Even though using_log_mcp is granted on requesting biz 2, owner space -7 has neither using_log_mcp nor search_log_v2.
    with pytest.raises(PermissionDenied):
        mcp_permissions.ensure_log_index_set_permission(req, 2, 42)
    assert checked_legacy_spaces == ["-7"]


def test_platform_log_index_set_rejected_before_legacy_log_mcp(monkeypatch):
    req = _mcp_request()
    monkeypatch.setattr(mcp_permissions, "_principal", lambda request, bk_biz_id=None: req.user)
    monkeypatch.setattr(
        mcp_permissions,
        "log_index_sets",
        lambda user, bk_biz_id: [
            {
                "index_set_id": 99,
                "index_set_name": "platform-log",
                "bk_biz_id": 2,
                "space_uid": "bkcc__2",
                "is_platform_index": True,
                "is_group": False,
            }
        ],
    )
    monitor_mock = Mock()
    monkeypatch.setattr(mcp_permissions, "_monitor_permission", monitor_mock)

    with pytest.raises(ValidationError, match="platform or grouped"):
        mcp_permissions.ensure_log_index_set_permission(req, 2, 99)
    monitor_mock.assert_not_called()


def test_all_referenced_iam_actions_are_registered():
    from bkmonitor.iam.action import get_action_by_id

    for action_id in (
        "view_dashboard_v2",
        "view_host_v2",
        "view_collection_v2",
        "view_business_v2",
        "explore_metric_v2",
        dv.METRICS_MCP_ACTION,
        dv.EVENT_MCP_ACTION,
    ):
        action = get_action_by_id(action_id)
        assert action.id == action_id


def test_promql_variable_disables_cookie_filtering_end_to_end(monkeypatch):
    from monitor_web.grafana.resources.unify_query import DimensionPromqlQueryResource, GraphPromqlQueryResource

    cookies_spy = Mock(return_value={"bk_set_name": "secret"})
    monkeypatch.setattr("monitor_web.grafana.resources.unify_query.get_cookies_filter", cookies_spy)

    captured_label = {}
    monkeypatch.setattr(
        "monitor_web.grafana.resources.unify_query.api.unify_query.get_promql_label_values",
        lambda params: (captured_label.update(params), {"values": {"instance": ["127.0.0.1"]}})[1],
    )
    dim_resource = DimensionPromqlQueryResource()
    validated_dim = dim_resource.validate_request_data(
        {
            "bk_biz_id": 2,
            "promql": "label_values(up, instance)",
            "start_time": "1700000000",
            "end_time": "1700003600",
        }
    )
    values = dim_resource.execute_dimension_query(validated_dim, allow_cookies_filter=False)
    assert values == ["127.0.0.1"]
    assert captured_label["match"] == ["up"]
    cookies_spy.assert_not_called()

    captured_promql = {}
    monkeypatch.setattr(
        "monitor_web.grafana.resources.unify_query.api.unify_query.query_data_by_promql",
        lambda **kwargs: (captured_promql.update(kwargs), {"series": []})[1],
    )
    graph_resource = GraphPromqlQueryResource()
    validated_graph = graph_resource.validate_request_data(
        {"bk_biz_id": 2, "promql": "up", "start_time": 1700000000, "end_time": 1700003600}
    )
    graph_resource._perform_query(validated_graph, allow_cookies_filter=False)
    assert captured_promql["match"] == ""
    cookies_spy.assert_not_called()
    # Public Grafana RequestSerializer does not accept allow_cookies_filter override.
    assert "allow_cookies_filter" not in validated_dim
    assert "allow_cookies_filter" not in validated_graph


def test_dimension_translate_restricts_biz_and_cluster_metadata_to_authorized_space(monkeypatch):
    from monitor_web.grafana.resources import time_series as ts

    monkeypatch.setattr(ts, "get_request_tenant_id", lambda: "system")
    get_business = Mock(return_value=[SimpleNamespace(bk_biz_id=2, bk_biz_name="Demo Biz")])
    monkeypatch.setattr(ts.api.cmdb, "get_business", get_business)

    biz_result = ts.GetVariableValue.dimension_translate(
        2,
        {"field": "bk_biz_id", "result_table_id": "system.cpu_summary"},
        ["2", "999"],
        restrict_to_biz=True,
    )
    assert biz_result == [{"label": "Demo Biz", "value": "2"}, {"label": "999", "value": "999"}]
    get_business.assert_called_once_with(bk_biz_ids=[2])

    fetch_tenant_clusters = Mock()
    monkeypatch.setattr(ts.api.kubernetes, "fetch_k8s_cluster_list", fetch_tenant_clusters)
    monkeypatch.setattr(
        ts.BCSCluster.objects,
        "filter_by_biz_id",
        lambda bk_biz_id: SimpleNamespace(
            values=lambda *fields: [{"bcs_cluster_id": "BCS-K8S-00001", "name": "biz2-cluster"}]
        ),
    )
    cluster_result = ts.GetVariableValue.dimension_translate(
        2,
        {"field": "bcs_cluster_id", "result_table_id": "system.cpu_summary"},
        ["BCS-K8S-00001", "BCS-K8S-99999"],
        restrict_to_biz=True,
    )
    assert cluster_result == [
        {"label": "BCS-K8S-00001(biz2-cluster)", "value": "BCS-K8S-00001"},
        {"label": "BCS-K8S-99999", "value": "BCS-K8S-99999"},
    ]
    fetch_tenant_clusters.assert_not_called()


def test_legacy_get_variable_value_handles_null_filter_dict_and_missing_labels(monkeypatch):
    from monitor_web.grafana.resources import time_series as ts

    monkeypatch.setattr(ts, "get_request_tenant_id", lambda: "system")
    monkeypatch.setattr(ts, "get_cookies_filter", lambda: {})
    monkeypatch.setattr(
        ts.MetricListCache.objects,
        "filter",
        lambda **kwargs: SimpleNamespace(
            first=lambda: SimpleNamespace(
                data_source_label=DataSourceLabel.BK_MONITOR_COLLECTOR,
                data_type_label=DataTypeLabel.TIME_SERIES,
            )
        ),
    )
    data_source = SimpleNamespace(bk_tenant_id="system")
    monkeypatch.setattr(ts, "load_data_source", lambda s, t: Mock(return_value=data_source))
    query = Mock()
    query.query_dimensions.return_value = {"values": {"device_name": ["cpu-total"]}}
    monkeypatch.setattr(ts, "UnifyQuery", Mock(return_value=query))

    result = ts.GetVariableValue().query_dimension(
        bk_biz_id=2,
        params={
            "field": "device_name",
            "metric_field": "usage",
            "result_table_id": "system.cpu_summary",
            "where": [],
            "filter_dict": None,
        },
    )
    assert result == [{"label": "cpu-total", "value": "cpu-total"}]


def test_bcs_negative_space_shared_cluster_namespace_filter_isolation(monkeypatch):
    from bkmonitor.models.bcs_base import BCSBaseManager, BcsClusterType

    captured_q = {}

    class FakeModel:
        @staticmethod
        def has_namespace_field():
            return True

    class DummyManager(BCSBaseManager):
        model = FakeModel

        def filter(self, q):
            captured_q["q"] = q
            return ["scoped-queryset"]

    monkeypatch.setattr(
        "bkmonitor.models.bcs_base.api.kubernetes.get_cluster_info_from_bcs_space",
        lambda payload: {
            "BCS-K8S-SHARED": {"cluster_type": BcsClusterType.SHARED, "namespace_list": ["ns-allowed"]},
            "BCS-K8S-SINGLE": {"cluster_type": BcsClusterType.SINGLE, "namespace_list": []},
        },
    )

    from django.db.models import Q

    manager = DummyManager()
    manager.model = FakeModel
    qs = manager.filter_by_biz_id(-1001)
    assert qs == ["scoped-queryset"]
    expected_q = Q(bcs_cluster_id="BCS-K8S-SHARED", namespace__in=["ns-allowed"]) | Q(bcs_cluster_id="BCS-K8S-SINGLE")
    assert captured_q["q"] == expected_q


def test_response_size_guard_rejects_oversized_options(monkeypatch):
    _patch_basic_env(monkeypatch)
    monkeypatch.setattr("kernel_api.resource.mcp_response.get_max_response_bytes", lambda: 128)
    monkeypatch.setattr(
        dv.GetVariableValue,
        "query_collect",
        lambda self, bk_biz_id, params: [{"label": str(i), "value": "x" * 40} for i in range(10)],
    )

    with pytest.raises(ValidationError) as exc_info:
        dv.GetDashboardVariableValueResource().request(bk_biz_id=2, type="collect", params={})
    assert "result_too_large" in str(exc_info.value)


def test_metric_result_table_ownership_checks_rt_group_platform_and_cache(monkeypatch):
    monkeypatch.setattr(dv, "get_request_tenant_id", lambda: "system")

    def _patch_models(*, rt=None, ds_ids=(), platform_ids=(), ts_group=None, in_cache=False):
        monkeypatch.setattr(
            dv.ResultTable.objects,
            "filter",
            lambda **kwargs: SimpleNamespace(first=lambda: rt),
        )
        monkeypatch.setattr(
            dv.DataSourceResultTable.objects,
            "filter",
            lambda **kwargs: SimpleNamespace(values_list=lambda *a, **kw: list(ds_ids)),
        )
        monkeypatch.setattr(
            dv.DataSource.objects,
            "filter",
            lambda **kwargs: SimpleNamespace(
                values_list=lambda *a, **kw: [d for d in kwargs.get("bk_data_id__in", []) if d in platform_ids]
            ),
        )
        monkeypatch.setattr(
            dv.TimeSeriesGroup.objects,
            "filter",
            lambda **kwargs: SimpleNamespace(first=lambda: ts_group),
        )
        cache_calls = []

        def fake_cache_filter(**kwargs):
            cache_calls.append(kwargs)
            return SimpleNamespace(exists=lambda: in_cache)

        monkeypatch.setattr(dv.MetricListCache.objects, "filter", fake_cache_filter)
        return cache_calls

    # Built-in biz=0 ResultTable allowed
    _patch_models(rt=SimpleNamespace(bk_biz_id=0, data_label="cpu_summary"))
    dv._ensure_metric_result_table_belongs_to_biz(
        2,
        "system.cpu_summary",
        data_source_label="bk_monitor",
        data_type_label="time_series",
        data_label="cpu_summary",
    )

    # Mismatched data_label rejected even when result_table_id is authorized
    with pytest.raises(ValidationError, match="data_label does not match"):
        dv._ensure_metric_result_table_belongs_to_biz(
            2,
            "system.cpu_summary",
            data_source_label="bk_monitor",
            data_type_label="time_series",
            data_label="other_biz_label",
        )

    # Same-biz ResultTable allowed
    _patch_models(rt=SimpleNamespace(bk_biz_id=2, data_label=""))
    dv._ensure_metric_result_table_belongs_to_biz(
        2, "2_custom.metric", data_source_label="custom", data_type_label="time_series"
    )

    # Foreign-biz ResultTable allowed only when ALL linked DataSources are platform
    _patch_models(rt=SimpleNamespace(bk_biz_id=99, data_label=""), ds_ids=[1001, 1002], platform_ids={1001, 1002})
    dv._ensure_metric_result_table_belongs_to_biz(
        2, "99_platform.metric", data_source_label="bk_monitor", data_type_label="time_series"
    )

    # Mixed platform + non-platform DataSources rejected
    _patch_models(rt=SimpleNamespace(bk_biz_id=99, data_label=""), ds_ids=[1001, 1002], platform_ids={1001})
    with pytest.raises(ValidationError, match="does not belong"):
        dv._ensure_metric_result_table_belongs_to_biz(
            2, "99_mixed.metric", data_source_label="bk_monitor", data_type_label="time_series"
        )

    # Foreign TimeSeriesGroup rejected
    _patch_models(ts_group=SimpleNamespace(bk_biz_id=99, bk_data_id=2002, data_label=""), platform_ids=set())
    with pytest.raises(ValidationError, match="does not belong"):
        dv._ensure_metric_result_table_belongs_to_biz(
            2, "99_ts.__default__", data_source_label="custom", data_type_label="time_series"
        )

    # MetricListCache fallback binds data_source_label, data_type_label, result_table_id, and data_label
    cache_calls = _patch_models(in_cache=True)
    dv._ensure_metric_result_table_belongs_to_biz(
        2,
        "uptimecheck.http",
        data_source_label="bk_monitor",
        data_type_label="time_series",
        data_label="uptimecheck_http",
    )
    assert cache_calls == [
        {
            "bk_tenant_id": "system",
            "data_source_label": "bk_monitor",
            "data_type_label": "time_series",
            "result_table_id": "uptimecheck.http",
            "bk_biz_id__in": [0, 2],
            "data_label": "uptimecheck_http",
        }
    ]

    # Non-existent table rejected
    _patch_models()
    with pytest.raises(ValidationError, match="does not exist"):
        dv._ensure_metric_result_table_belongs_to_biz(
            2, "missing.table", data_source_label="bk_monitor", data_type_label="time_series"
        )


@pytest.mark.parametrize(
    ("scope_type", "extra_params"),
    [
        ("prometheus", {"promql": "label_values(up, instance)"}),
        (
            "dimension",
            {
                "data_source_label": "bk_monitor",
                "data_type_label": "time_series",
                "field": "device_name",
                "metric_field": "usage",
                "result_table_id": "system.cpu_summary",
            },
        ),
    ],
)
def test_time_span_limit_enforced_for_prometheus_and_dimension(monkeypatch, settings, scope_type, extra_params):
    settings.MCP_MAX_TIME_SPAN_SECONDS = 86400
    _patch_basic_env(monkeypatch)
    monkeypatch.setattr(dv, "_ensure_metric_result_table_belongs_to_biz", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        dv.GetVariableValue, "query_promql", lambda self, *args, **kwargs: [{"label": "a", "value": "a"}]
    )
    monkeypatch.setattr(
        dv.GetVariableValue,
        "resolve_dimension_target",
        lambda bk_biz_id, params: {
            "data_source_label": "bk_monitor",
            "data_type_label": "time_series",
            "fields": ["device_name"],
            "index_set_id": None,
            "params": dict(params),
        },
    )
    monkeypatch.setattr(
        dv.GetVariableValue,
        "query_dimension_from_resolved",
        lambda self, *args, **kwargs: [{"label": "cpu0", "value": "cpu0"}],
    )

    # Exact limit (86400s) is accepted
    ok_payload = {
        "bk_biz_id": 2,
        "type": scope_type,
        "params": {**extra_params, "start_time": 1700000000, "end_time": 1700086400},
    }
    assert dv.GetDashboardVariableValueResource().request(**ok_payload)

    # Exceeding limit by 1s is rejected with 400
    bad_payload = {
        "bk_biz_id": 2,
        "type": scope_type,
        "params": {**extra_params, "start_time": 1700000000, "end_time": 1700086401},
    }
    with pytest.raises(ValidationError, match="86400 seconds"):
        dv.GetDashboardVariableValueResource().request(**bad_payload)

    # Custom settings.MCP_MAX_TIME_SPAN_SECONDS is honored dynamically
    settings.MCP_MAX_TIME_SPAN_SECONDS = 3600
    custom_bad = {
        "bk_biz_id": 2,
        "type": scope_type,
        "params": {**extra_params, "start_time": 1700000000, "end_time": 1700003601},
    }
    with pytest.raises(ValidationError, match="3600 seconds"):
        dv.GetDashboardVariableValueResource().request(**custom_bad)


def test_unified_catalog_extracts_dashboard_variable_time_span_limit():
    from kernel_api.unified_mcp.registry import get_tool_registry

    registry = get_tool_registry()
    spec = registry.get("get_dashboard_variable_value")
    payload = spec.schema_payload(registry.catalog_version)
    assert payload["limits"].get("max_time_span_seconds") == 86400

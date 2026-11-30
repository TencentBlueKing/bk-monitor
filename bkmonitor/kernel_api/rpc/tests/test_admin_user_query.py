from unittest.mock import Mock

import pytest
from django.db import connections, router
from django.db.utils import ConnectionHandler

from apm.models import ApmApplication
from bkmonitor.iam import ActionEnum
from core.drf_resource.exceptions import CustomException
from iam_engine.provider.requests import VisibleResult
from kernel_api.rpc.functions.admin import user_query as endpoint
from metadata.models import Space
from rum.models import RumApplication


@pytest.fixture
def user_data(monkeypatch, django_db_blocker):
    local = ConnectionHandler({"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}})["default"]
    models = (Space, ApmApplication, RumApplication)
    for alias in {"default", *(router.db_for_read(m) for m in models), *(router.db_for_write(m) for m in models)}:
        monkeypatch.setattr(connections._connections, alias, local, raising=False)
    with django_db_blocker.unblock():
        try:
            with local.schema_editor() as editor:
                for model in models:
                    editor.create_model(model)
            for pk, tenant, kind, key in [
                (1, "ops", "bkcc", "2"),
                (12, "ops", "bkci", "project"),
                (13, "other", "bkcc", "3"),
            ]:
                Space.objects.bulk_create(
                    [Space(id=pk, bk_tenant_id=tenant, space_type_id=kind, space_id=key, space_name=key)]
                )
            for model in (ApmApplication, RumApplication):
                model.objects.bulk_create(
                    [
                        model(id=i, app_name=f"app{i}", app_alias="应用", bk_tenant_id="ops", bk_biz_id=biz)
                        for i, biz in [(1, -12), (2, -12), (3, 2)]
                    ]
                )
            permission = Mock(bk_tenant_id="ops", username="alice")
            permission.is_allowed_by_biz.return_value = True
            permission.filter_visible_resource_ids.side_effect = lambda action, resource_type, ids, *, bk_biz_id: (
                VisibleResult(visible_ids=tuple(str(i) for i in ids if i == 2))
            )
            constructor = Mock(return_value=permission)
            monkeypatch.setattr(endpoint, "Permission", constructor)
            yield permission, constructor
        finally:
            local.close()


def call(name, query, **scope):
    return endpoint.user_query(
        {"username": "alice", "bk_tenant_id": "ops", "operation": name, "query": query, **scope}
    )["data"]


@pytest.mark.parametrize("name,key", [("apm.application_list", "application_id"), ("rum.application_list", "id")])
def test_application_visibility_precedes_count_and_page(user_data, name, key):
    permission, ctor = user_data
    data = call(name, {"page_size": 1}, space_uid="bkci__project")
    assert data["allowed"] and data["result"]["total"] == 1
    row = data["result"]["items"][0]
    assert row[key] == 2 and row["bk_biz_id"] == -12
    assert "token" not in row and "apm_token" not in row
    assert call(name, {"page": 2, "page_size": 1}, bk_biz_id=-12)["result"]["items"] == []
    ctor.assert_called_with(username="alice", bk_tenant_id="ops")
    assert permission.skip_check is False


def test_instance_and_tenant_boundaries(user_data):
    p, _ = user_data
    assert (
        call("apm.application_detail", {"application_id": 2}, bk_biz_id=-12)["result"]["application"]["app_name"]
        == "app2"
    )
    for op, query in [
        ("apm.service_list", {"application_id": 1}),
        ("apm.topo", {"application_id": 3}),
        ("rum.config_list", {"app_name": "app1"}),
        ("rum.datasource_list", {"app_name": "app3"}),
    ]:
        assert call(op, query, bk_biz_id=-12) == {"allowed": False, "result": None}
    p.filter_visible_resource_ids.reset_mock()
    for scope in [{"bk_biz_id": 3}, {"bk_biz_id": 2, "space_uid": "bkci__project"}]:
        assert not call("apm.application_detail", {"application_id": 2}, **scope)["allowed"]
    p.filter_visible_resource_ids.assert_not_called()
    with pytest.raises(CustomException):
        call("apm.application_detail", {"application_id": 2})
    with pytest.raises(CustomException):
        call("record_rule_v4.apply", {"id": 1}, bk_biz_id=2)
    with pytest.raises(CustomException):
        call("custom_report.list", {"bk_biz_ids": [2]}, bk_biz_id=-12)


@pytest.mark.parametrize(
    "name,query,action",
    [
        ("alarm_strategy.detail", {"strategy_id": 4}, ActionEnum.VIEW_RULE),
        ("alarm_config.user_group_detail", {"id": 4}, ActionEnum.VIEW_NOTIFY_TEAM),
        ("alarm_config.assignment_detail", {"id": 4}, ActionEnum.VIEW_RULE),
        ("alarm_config.shield_detail", {"id": 4}, ActionEnum.VIEW_DOWNTIME),
        ("collect_plugin.version_list", {"plugin_id": "x"}, ActionEnum.VIEW_PLUGIN),
        ("collect_config.version_list", {"id": 1}, ActionEnum.VIEW_COLLECTION),
        ("record_rule_v4.config", {"id": 1}, ActionEnum.VIEW_RECORDING_RULE),
        ("custom_report.detail", {"report_type": "custom_event", "group_id": 1}, ActionEnum.VIEW_CUSTOM_EVENT),
        ("custom_report.metric_list", {"group_id": 1}, ActionEnum.VIEW_CUSTOM_METRIC),
        ("uptime_check.task_detail", {"task_id": 1}, ActionEnum.VIEW_SYNTHETIC),
    ],
)
def test_permission_denial_precedes_config_access(user_data, monkeypatch, name, query, action):
    p, _ = user_data
    p.is_allowed_by_biz.return_value = False
    dispatch = Mock(side_effect=AssertionError("未授权不应读取资源"))
    monkeypatch.setattr(endpoint.KernelRPCRegistry, "execute", dispatch)
    assert not call(name, query, bk_biz_id=2)["allowed"]
    p.is_allowed_by_biz.assert_called_with(2, action)
    dispatch.assert_not_called()


@pytest.mark.parametrize("name", endpoint.BUSINESS_ID_QUERIES)
def test_new_queries_require_business_id_even_with_space(name):
    with pytest.raises(CustomException, match="bk_biz_id"):
        call(name, {}, space_uid="bkci__project")


@pytest.mark.parametrize(
    "name,query,action,alternative",
    [
        ("metric.search", {"query": "cpu", "page": 2}, ActionEnum.EXPLORE_METRIC, ActionEnum.VIEW_RULE),
        ("metric.detail", {"metric_id": "cpu"}, ActionEnum.EXPLORE_METRIC, ActionEnum.VIEW_RULE),
        ("alarm_source.plugin_list", {}, ActionEnum.VIEW_BUSINESS, ActionEnum.MANAGE_COLLECTION),
        ("alarm_source.instance_detail", {"instance_id": 2}, ActionEnum.VIEW_BUSINESS, ActionEnum.MANAGE_COLLECTION),
    ],
)
def test_new_business_queries_use_product_actions_and_server_scope(
    user_data, monkeypatch, name, query, action, alternative
):
    permission, _ = user_data
    dispatch = Mock(return_value={"data": {"items": [], "total": 1}})
    monkeypatch.setattr(endpoint.KernelRPCRegistry, "execute", dispatch)
    permission.is_allowed_by_biz.return_value = False
    assert not call(name, query, bk_biz_id=-12)["allowed"]
    dispatch.assert_not_called()
    for grant in (action, alternative):
        permission.is_allowed_by_biz.side_effect = lambda biz, check: biz == -12 and check == grant
        assert call(name, query, bk_biz_id=-12)["allowed"]
        expected = {**query, "bk_biz_id": -12, "bk_tenant_id": "ops"}
        if name == "alarm_source.plugin_list":
            expected["is_latest"] = True
        dispatch.assert_called_with("admin." + name, expected)


@pytest.mark.parametrize("name", ["apm.trace_list", "apm.span_list", "apm.trace_detail"])
def test_trace_queries_need_business_and_application(user_data, monkeypatch, name):
    permission, _ = user_data
    row = {"trace_id": "t", "span_id": "s", "resource": {"service.name": "api"}, "attributes": {"hidden": 1}}
    data = {"spans": {"items": [row]}} if name == "apm.trace_detail" else {"items": [row]}
    dispatch = Mock(return_value={"data": data, "warnings": []})
    monkeypatch.setattr(endpoint.KernelRPCRegistry, "execute", dispatch)
    for app_name in ["app1", "app3"]:
        assert not call(name, {"app_name": app_name, "trace_id": "t"}, bk_biz_id=-12)["allowed"]
    query = {"app_name": "app2", "trace_id": "t"}
    permission.is_allowed_by_biz.return_value = False
    assert not call(name, query, bk_biz_id=-12)["allowed"]
    dispatch.assert_not_called()
    permission.is_allowed_by_biz.return_value = True
    result = call(name, query, bk_biz_id=-12)["result"]
    item = result.get("spans", result)["items"][0]
    assert item["trace_id"] == "t" and "resource" not in item and "attributes" not in item
    dispatch.assert_called_once_with("admin." + name, {**query, "bk_biz_id": -12, "bk_tenant_id": "ops"})


def test_issue_activity_requires_visible_parent(user_data, monkeypatch):
    from kernel_api.rpc.functions.admin.evidence import incidents

    permission, _ = user_data
    permission.is_allowed_by_biz.side_effect = lambda biz, action: action == ActionEnum.VIEW_EVENT
    parents = Mock()
    monkeypatch.setattr(incidents, "scoped_docs", lambda model, params: parents)
    owned = parents.filter.return_value
    owned.filter.return_value.count.return_value = 0
    activities = Mock(return_value={"data": {"items": []}})
    monkeypatch.setattr(incidents, "activities", activities)
    assert not call("issue.activity_list", {"issue_id": "other"}, bk_biz_id=-12)["allowed"]
    parents.filter.assert_called_once_with("term", assignee="alice")
    activities.assert_not_called()
    owned.filter.return_value.count.return_value = 1
    assert call("issue.activity_list", {"issue_id": "mine"}, bk_biz_id=-12)["allowed"]
    assert activities.call_args.args[0]["bk_biz_id"] == -12

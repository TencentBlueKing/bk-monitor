"""主动 Profiling 外部应用态接口测试：应用态请求不经过 MCP 用户与权限校验，页面接口、CMDB 与制品库全部替换为桩。"""

import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from django.core.exceptions import PermissionDenied
from rest_framework.exceptions import ValidationError

from core.drf_resource.exceptions import CustomException
from core.drf_resource.viewsets import ResourceViewSet
from kernel_api.middlewares import authentication
from kernel_api.resource import apm as facade
from kernel_api.resource import apm_active_profiling as app_api

BASE = Path(__file__).resolve().parents[2]
APIGW = BASE / "support-files" / "apigw"
WEB = facade.active_collection
SCHEDULED_AT = 1_800_000_000_000
STARTED_AT = 1_800_000_001_000
FINISHED_AT = 1_800_000_031_000
# 同一业务同一毫秒的两次立即执行，task_id 即执行行 id
TASK_ID = 31
OTHER_TASK_ID = 32
PLAN_ID = 7


@pytest.fixture(autouse=True)
def app_request(monkeypatch):
    """应用态请求：没有已验证的用户，也不是 MCP 请求；MCP 的用户与权限校验一旦被调用即失败。
    默认不是网关请求，按业务复核应用授权的用例另行设置网关标记"""
    request = SimpleNamespace(
        user=SimpleNamespace(username="pipeline", tenant_id="system", is_authenticated=True),
        jwt=SimpleNamespace(
            is_valid=True,
            app=authentication.BkJWTClient.AttrDict(app_code="pipeline-app", verified=True),
            user={"verified": False},
        ),
        META={},
        biz_id=None,
    )
    monkeypatch.setattr(facade, "get_request", lambda *args, **kwargs: request)
    monkeypatch.setattr(app_api, "get_request", lambda *args, **kwargs: request)
    monkeypatch.setattr(app_api, "get_request_tenant_id", lambda *args, **kwargs: "system")
    monkeypatch.setattr(facade, "_principal", Mock(side_effect=AssertionError("MCP principal check")))
    monkeypatch.setattr(facade, "Permission", Mock(side_effect=AssertionError("MCP permission check")))
    return request


@pytest.fixture(autouse=True)
def disabled_businesses(monkeypatch):
    disabled = set()
    monkeypatch.setattr(
        WEB.ActiveProfilingMetaConfigResource,
        "_is_enabled",
        staticmethod(lambda bk_biz_id: bk_biz_id not in disabled),
    )
    return disabled


def _host(status="succeed", started_at=STARTED_AT, finished_at=FINISHED_AT, **extra):
    return {
        "bk_host_id": 1,
        "ip": "127.0.0.1",
        "processes": [],
        "status": status,
        "error_type": "",
        "message": "",
        "started_at": started_at,
        "finished_at": finished_at,
        **extra,
    }


def _detail(*hosts, execution_id=TASK_ID):
    return {
        "host_columns": [{"id": "ip"}],
        "id": execution_id,
        "schedule_type": "immediate",
        "scheduled_at": SCHEDULED_AT,
        "execution_status": "succeed",
        "status_summary": {"succeed": len(hosts) or 1},
        "total_hosts": len(hosts) or 1,
        "config": {},
        "hosts": list(hosts) or [_host()],
    }


def _list_executions(bk_biz_id, start_time, end_time, filters=None, **_kwargs):
    """业务 2 在 SCHEDULED_AT 有两次立即执行与计划 7 的一次执行；任务历史的 task_id 筛选只匹配计划"""
    if bk_biz_id != 2 or not start_time <= SCHEDULED_AT <= end_time:
        return {"data": []}
    filters = filters or {}
    if filters.get("schedule_types") == ["immediate"]:
        return {
            "data": [{"id": TASK_ID, "scheduled_at": SCHEDULED_AT}, {"id": OTHER_TASK_ID, "scheduled_at": SCHEDULED_AT}]
        }
    if filters.get("task_id") == PLAN_ID:
        return {"data": [{"id": 40, "task_id": PLAN_ID, "scheduled_at": SCHEDULED_AT}]}
    return {"data": []}


@pytest.fixture
def web(monkeypatch):
    """页面主动采集 Resource 的桩，返回值按 Resource 名称配置；执行详情默认按 task_id 区分两次立即执行"""
    calls = {}
    returns = {
        "SubmitTaskResource": {"task_id": TASK_ID},
        "ListExecutionsResource": _list_executions,
        "ExecutionDetailResource": lambda task_id=TASK_ID, **_kwargs: _detail(execution_id=task_id),
    }

    def stub(name):
        def request(_self, **kwargs):
            calls.setdefault(name, []).append(kwargs)
            value = returns.get(name)
            return value(**kwargs) if callable(value) else value

        return request

    for name in (
        "SubmitTaskResource",
        "ListExecutionsResource",
        "ExecutionDetailResource",
        "QueryResultsResource",
        "QueryResultDataTypesResource",
        "ExportResultsResource",
    ):
        monkeypatch.setattr(getattr(WEB, name), "request", stub(name))
    return SimpleNamespace(calls=calls, returns=returns)


@pytest.fixture
def cmdb(monkeypatch):
    """按 IP 查询只命中主机 1（127.0.0.1）"""

    def list_biz_hosts_topo(params):
        values = {value for rule in params["host_property_filter"]["rules"] for value in rule["value"]}
        info = []
        if "127.0.0.1" in values:
            host = {"bk_host_id": 1, "bk_cloud_id": 0, "bk_host_innerip": "127.0.0.1", "bk_host_innerip_v6": ""}
            info.append({"host": host, "topo": []})
        return {"count": len(info), "info": info}

    monkeypatch.setattr(facade, "cmdb_client", SimpleNamespace(list_biz_hosts_topo=list_biz_hosts_topo))


@pytest.fixture
def storage(monkeypatch):
    client = Mock(endpoint_url="https://artifacts.example.com", project="demo", bucket="private")
    client.get_client.return_value.hooks = {"response": []}
    client.get_bucket_metadata.return_value = {"public": False}
    client.generate_presigned_url.return_value = "https://artifacts.example.com/download?token=synthetic"
    monkeypatch.setattr(
        facade,
        "ProfilingFileHandler",
        Mock(return_value=SimpleNamespace(bk_repo_storage=SimpleNamespace(client=client))),
    )
    return client


@pytest.fixture
def gateway_app(app_request, monkeypatch):
    """网关应用态请求；应用 pipeline-app 只被授权业务 2"""
    app_request.META = {"HTTP_X_BKAPI_FROM": "apigw", authentication.BkJWTClient.JWT_KEY_NAME: "verified-jwt"}
    monkeypatch.setattr(authentication, "APP_CODE_TOKENS", {"system": {"pipeline-app": ["biz#2"]}})
    monkeypatch.setattr(authentication, "APP_CODE_UPDATE_TIME", {"system": time.time()})
    return app_request


START_ARGS = {
    "bk_biz_id": 2,
    "collection_type": "native_cpu",
    "ips": ["127.0.0.1"],
    "process_selector": {"type": "command", "config": {"match_pattern": "demo"}},
    "collector_config": {"duration_sec": 10},
}

# -------------------- 下发 -------------------- #


def test_start_returns_task_id_without_confirmation_or_user(web, cmdb):
    before = int(time.time() * 1000)
    result = app_api.StartActiveProfilingAppResource().request(**START_ARGS)

    payload = web.calls["SubmitTaskResource"][0]
    assert payload["bk_biz_id"] == 2
    assert payload["target_config"] == {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 1}]}
    assert payload["schedule"]["type"] == "immediate"
    assert payload["collector_config"] == {"duration_sec": 10, "frequency_hz": 99, "stack_unwind": "fp"}
    assert result["schedule_type"] == "immediate"
    assert result["scheduled_at"] == payload["schedule"]["execute_at"] >= before
    assert result["task_id"] == TASK_ID
    assert result["hosts"] == [{"bk_host_id": 1, "ip": "127.0.0.1"}]


@pytest.mark.parametrize("bk_biz_id", [None, 0, "abc"])
def test_start_requires_a_concrete_business(web, bk_biz_id):
    with pytest.raises(ValidationError):
        app_api.StartActiveProfilingAppResource().request(
            bk_biz_id=bk_biz_id, collection_type="go_cpu", bk_host_ids=[1]
        )
    assert "SubmitTaskResource" not in web.calls


def test_start_rejects_disabled_business_before_submit(web, cmdb, disabled_businesses):
    disabled_businesses.add(2)
    with pytest.raises(ValidationError) as error:
        app_api.StartActiveProfilingAppResource().request(bk_biz_id=2, collection_type="go_cpu", ips=["127.0.0.1"])
    assert "bk_biz_id" in error.value.detail
    assert "SubmitTaskResource" not in web.calls


def test_start_rejects_hosts_outside_business(web, cmdb):
    with pytest.raises(ValidationError):
        app_api.StartActiveProfilingAppResource().request(bk_biz_id=2, collection_type="go_cpu", ips=["127.0.0.3"])
    assert "SubmitTaskResource" not in web.calls


# -------------------- 按实际业务复核应用授权 -------------------- #


@pytest.mark.parametrize("middleware_biz_id", [None, "2"])
def test_gateway_app_is_checked_against_the_business_it_operates(web, cmdb, gateway_app, middleware_biz_id):
    # 中间件可能从查询参数或其他业务字段取到已授权的业务 2，实际操作的是请求体里的业务 3
    gateway_app.biz_id = middleware_biz_id
    with pytest.raises(PermissionDenied):
        app_api.StartActiveProfilingAppResource().request(**{**START_ARGS, "bk_biz_id": 3})
    with pytest.raises(PermissionDenied):
        app_api.QueryActiveProfilingAppResource().request(
            bk_biz_id=3, schedule_type="immediate", scheduled_at=SCHEDULED_AT, task_id=TASK_ID
        )
    assert web.calls == {}
    assert gateway_app.biz_id == middleware_biz_id


def test_gateway_app_authorized_business_passes(web, cmdb, gateway_app):
    assert app_api.StartActiveProfilingAppResource().request(**START_ARGS)["task_id"] == TASK_ID


def test_gateway_app_without_business_scope_keeps_gateway_approval_only(web, cmdb, gateway_app):
    authentication.APP_CODE_TOKENS["system"] = {}
    assert app_api.StartActiveProfilingAppResource().request(**{**START_ARGS, "bk_biz_id": 2})["task_id"] == TASK_ID


# -------------------- 查询 -------------------- #

EXECUTION_KEY = {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT, "task_id": TASK_ID}


def _table():
    return {
        "table_data": {
            "total": 200,
            "items": [
                {"id": "main", "name": "main", "self": 10, "total": 200},
                {"id": "hot", "name": "hot", "self": 120, "total": 150},
                {"id": "total", "name": "total", "self": 0, "total": 200},
            ],
        },
        "unit": "nanoseconds",
    }


def test_query_locates_immediate_execution_by_task_id(web):
    result = app_api.QueryActiveProfilingAppResource().request(**{**EXECUTION_KEY, "task_id": OTHER_TASK_ID})

    assert web.calls["ListExecutionsResource"][0]["filters"] == {"schedule_types": ["immediate"]}
    assert web.calls["ExecutionDetailResource"] == [{**EXECUTION_KEY, "task_id": OTHER_TASK_ID}]
    assert result["id"] == OTHER_TASK_ID
    assert result["result"] is None
    assert "host_columns" not in result


def test_query_rejects_unknown_immediate_task_id_before_detail(web):
    with pytest.raises(ValidationError):
        app_api.QueryActiveProfilingAppResource().request(**{**EXECUTION_KEY, "task_id": 99})
    assert "ExecutionDetailResource" not in web.calls


def test_query_without_task_id_keeps_locating_by_time(web):
    key = {key: value for key, value in EXECUTION_KEY.items() if key != "task_id"}
    app_api.QueryActiveProfilingAppResource().request(**key)
    assert web.calls["ExecutionDetailResource"] == [key]


def test_query_planned_execution_requires_task_id(web):
    with pytest.raises(CustomException, match="task_id"):
        app_api.QueryActiveProfilingAppResource().request(bk_biz_id=2, schedule_type="cron", scheduled_at=SCHEDULED_AT)
    app_api.QueryActiveProfilingAppResource().request(
        bk_biz_id=2, schedule_type="cron", scheduled_at=SCHEDULED_AT, task_id=PLAN_ID
    )
    assert web.calls["ListExecutionsResource"][-1]["filters"] == {"schedule_types": ["cron"], "task_id": PLAN_ID}


def test_query_rejects_foreign_execution_before_detail(web):
    with pytest.raises(ValidationError):
        app_api.QueryActiveProfilingAppResource().request(**{**EXECUTION_KEY, "bk_biz_id": 9})
    assert "ExecutionDetailResource" not in web.calls


def test_query_succeeded_host_returns_top_functions_filtered_by_task_id(web):
    web.returns.update(
        QueryResultDataTypesResource={"data_types": [{"key": "cpu/nanoseconds"}]},
        QueryResultsResource=_table(),
    )
    result = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY, bk_host_id=1, limit=1)

    assert web.calls["QueryResultsResource"][0] == {
        "bk_biz_id": 2,
        "scheduled_at": SCHEDULED_AT,
        "bk_host_id": 1,
        "started_at": STARTED_AT,
        "finished_at": FINISHED_AT,
        "task_id": TASK_ID,
        "data_type": "cpu/nanoseconds",
        "diagram_types": ["table"],
    }
    assert result["result"]["data_type"] == "cpu/nanoseconds"
    assert result["result"]["truncated"] is True
    assert result["result"]["items"] == [
        {"name": "hot", "self": 120, "self_percent": 60.0, "total": 150, "total_percent": 75.0}
    ]


@pytest.mark.parametrize(
    "host",
    [
        _host(status="running", finished_at=None),
        # 已结束但数据还未刷盘，样本可能查不到或不完整，不取数，调用方继续轮询
        _host(status="parsing"),
        # 真实的下发失败同时写入开始与结束时间
        _host(status="failed", error_type="dispatch_failed", message="job api error: internal detail"),
        _host(status="outdate"),
    ],
)
def test_query_host_without_ready_result_returns_null(web, host):
    web.returns["ExecutionDetailResource"] = _detail(host)
    result = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY, ip="127.0.0.1")

    assert result["hosts"][0]["status"] == host["status"]
    assert result["result"] is None
    assert "QueryResultDataTypesResource" not in web.calls


def test_query_hides_raw_dispatch_failure(web):
    web.returns["ExecutionDetailResource"] = _detail(
        _host(status="failed", error_type="dispatch_failed", message="job api error: internal detail")
    )
    host = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY)["hosts"][0]

    assert host["error_type"] == "dispatch_failed"
    assert "internal detail" not in host["message"]


def test_query_succeeded_host_without_samples_returns_empty_items(web):
    web.returns["QueryResultDataTypesResource"] = {"data_types": []}
    result = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY, ip="127.0.0.1")

    assert result["result"]["data_types"] == []
    assert result["result"]["items"] == []
    assert "QueryResultsResource" not in web.calls


@pytest.mark.parametrize("host", [{"ip": "127.0.0.3"}, {"bk_host_id": 9}])
def test_query_rejects_host_outside_execution(web, host):
    with pytest.raises(ValidationError) as error:
        app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY, **host)
    assert "get_active_profiling_execution" not in str(error.value.detail)


# -------------------- 导出 -------------------- #


def test_export_filters_samples_by_task_id(web, storage):
    web.returns.update(
        QueryResultDataTypesResource={"data_types": [{"key": "cpu/nanoseconds"}]},
        ExportResultsResource=SimpleNamespace(content=b"gzip-pprof"),
    )
    result = app_api.ExportActiveProfilingAppResource().request(**EXECUTION_KEY, ip="127.0.0.1")

    export_call = web.calls["ExportResultsResource"][0]
    assert (export_call["bk_host_id"], export_call["task_id"]) == (1, TASK_ID)
    assert storage.upload_fileobj.call_args.args[0] == b"gzip-pprof"
    assert result["download_url"] == "https://artifacts.example.com/download?token=synthetic"
    assert result["data_type"] == "cpu/nanoseconds"
    assert result["host"]["bk_host_id"] == 1


@pytest.mark.parametrize(
    ("host", "message"),
    [
        (_host(status="parsing"), "仍在入库"),
        (_host(status="running", finished_at=None), "running"),
        (_host(status="failed", error_type="dispatch_failed"), "failed"),
    ],
)
def test_export_rejects_host_without_ready_result(web, storage, host, message):
    web.returns["ExecutionDetailResource"] = _detail(host)
    with pytest.raises(ValidationError, match=message):
        app_api.ExportActiveProfilingAppResource().request(**EXECUTION_KEY, bk_host_id=1)
    assert "QueryResultDataTypesResource" not in web.calls
    storage.upload_fileobj.assert_not_called()


def test_export_requires_a_host(web, storage):
    # 请求参数校验失败由 Resource 包装为 CustomException
    with pytest.raises(CustomException, match="bk_host_id 与 ip 至少传一个"):
        app_api.ExportActiveProfilingAppResource().request(**EXECUTION_KEY)
    assert "ExecutionDetailResource" not in web.calls


# -------------------- 路由与网关定义 -------------------- #


def test_external_gateway_resources_route_to_app_viewset():
    from core.drf_resource.routers import ResourceRouter
    from kernel_api.views.v4.apm import ApmActiveProfilingViewSet

    assert issubclass(ApmActiveProfilingViewSet, ResourceViewSet)
    prefix = ResourceRouter().get_default_basename(ApmActiveProfilingViewSet)
    routes = {
        f"/api/v4/{prefix}/{route.endpoint}/": route.resource_class
        for route in ApmActiveProfilingViewSet.resource_routes
    }
    assert routes == {
        "/api/v4/apm_active_profiling/start/": app_api.StartActiveProfilingAppResource,
        "/api/v4/apm_active_profiling/query_result/": app_api.QueryActiveProfilingAppResource,
        "/api/v4/apm_active_profiling/export_result/": app_api.ExportActiveProfilingAppResource,
    }

    paths = yaml.safe_load((APIGW / "resources" / "external" / "app" / "apm.yaml").read_text())["paths"]
    resources = {
        path: method_data
        for path, path_data in paths.items()
        if path.startswith("/app/apm/active_profiling/")
        for method_data in path_data.values()
    }
    assert {resource["x-bk-apigateway-resource"]["backend"]["path"] for resource in resources.values()} == set(routes)
    for resource in resources.values():
        gateway = resource["x-bk-apigateway-resource"]
        assert gateway["backend"]["method"] == "post"
        assert gateway["authConfig"]["userVerifiedRequired"] is False
        assert (APIGW / "docs" / "zh" / f"{resource['operationId']}.md").exists()

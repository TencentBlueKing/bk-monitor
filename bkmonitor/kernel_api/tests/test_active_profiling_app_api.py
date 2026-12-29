"""主动 Profiling 外部接口测试（应用态与用户态）：不经过 MCP 用户与权限校验，页面接口、CMDB 与制品库全部替换为桩。"""

import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import unquote

import pytest
import yaml
from django.urls import include, path, resolve
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIRequestFactory

from bkmonitor.iam.permission import Permission
from core.drf_resource.exceptions import CustomException
from core.drf_resource.routers import ResourceRouter
from core.drf_resource.viewsets import ResourceViewSet
from core.errors.iam import PermissionDeniedError
from kernel_api.exceptions import api_exception_handler
from kernel_api.mcp_read_routes import is_user_gateway_route
from kernel_api.middlewares import authentication
from kernel_api.resource import apm as facade
from kernel_api.resource import apm_active_profiling as app_api
from kernel_api.resource import apm_active_profiling_plan as plan_api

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
        path_info="/api/v4/apm_active_profiling/start/",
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


def _detail(*hosts, execution_id=TASK_ID, schedule_type="immediate"):
    return {
        "id": execution_id,
        "schedule_type": schedule_type,
        "scheduled_at": SCHEDULED_AT,
        "execution_status": "succeed",
        "status_summary": {"succeed": len(hosts) or 1},
        "total_hosts": len(hosts) or 1,
        "config": {},
        "hosts": list(hosts) or [_host()],
    }


# 业务 2 在 SCHEDULED_AT 的执行：两次立即执行（task_id 即执行行 id），计划 7 的一次执行（执行行 id 40）
EXECUTIONS = [
    {"id": TASK_ID, "task_id": TASK_ID, "schedule_type": "immediate"},
    {"id": OTHER_TASK_ID, "task_id": OTHER_TASK_ID, "schedule_type": "immediate"},
    {"id": 40, "task_id": PLAN_ID, "schedule_type": "cron"},
]


# 业务 2 的计划，已停用
PLAN = {
    "task_id": PLAN_ID,
    "name": "baseline",
    "task_status": "disabled",
    "deployment_status": "success",
    "collection_method": "perf",
    "collection_type": "native_cpu",
    "target_config": {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 1}]},
    "process_selector": {"type": "command", "config": {"match_pattern": "demo", "enable_dynamic_collection": True}},
    "schedule": {"type": "cron", "timezone": "Asia/Shanghai", "cron_expression": "0 2 * * *"},
    "collector_config": {"duration_sec": 30, "frequency_hz": 99, "stack_unwind": "fp"},
    "resource_guard_config": {"auto_stop_on_resource_pressure": True, "max_disk_usage": 1024, "min_mem_level": 100},
}


def _backend_detail(bk_biz_id, scheduled_at, task_id=None, schedule_type=None, **_kwargs):
    """按后台 get_execution 的规则过滤：不带 task_id 时只找立即执行，带 task_id 时按 task_id，
    传入执行方式时再按执行方式过滤；按执行方式的过滤在后台的真实逻辑见 apm 侧的撞号用例"""
    rows = [row for row in EXECUTIONS if bk_biz_id == 2 and scheduled_at == SCHEDULED_AT]
    rows = [row for row in rows if row["schedule_type"] == "immediate"] if task_id is None else rows
    rows = [row for row in rows if task_id is None or row["task_id"] == task_id]
    rows = [row for row in rows if not schedule_type or row["schedule_type"] == schedule_type]
    if not rows:
        raise ValueError("执行记录不存在")
    return _detail(execution_id=rows[0]["id"], schedule_type=rows[0]["schedule_type"])


@pytest.fixture
def web(monkeypatch):
    """页面主动采集 Resource 与后台执行详情的桩，返回值按名称配置；任务历史与页面执行详情不应再被调用"""
    calls = {}
    returns = {
        "SubmitTaskResource": {"task_id": TASK_ID},
        "BackendExecutionDetail": _backend_detail,
        "QueryResultDataTypesResource": {"data_types": []},
        "ListTasksResource": {"columns": [], "data": [PLAN], "page": 1, "page_size": 100, "total": 1},
    }

    def stub(name):
        def request(_self, request_data=None, **kwargs):
            kwargs = {**(request_data or {}), **kwargs}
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
        "ActiveProfilingMetaConfigResource",
        "ListTasksResource",
        "EditTaskResource",
        "SwitchTaskResource",
        "DeleteTaskResource",
    ):
        monkeypatch.setattr(getattr(WEB, name), "request", stub(name))
    monkeypatch.setattr(app_api.QueryActiveProfilingExecutionDetailResource, "request", stub("BackendExecutionDetail"))
    monkeypatch.setattr(app_api, "ActiveProfilingExecution", SimpleNamespace(objects=_ExecutionTable()))
    return SimpleNamespace(calls=calls, returns=returns)


class _ExecutionTable:
    """执行表的桩：只支持等值过滤后取第一行，业务 2、租户 system 下是 EXECUTIONS 这几行"""

    def __init__(self, rows=None):
        self.rows = rows or [
            {"bk_tenant_id": "system", "bk_biz_id": 2, "scheduled_at": SCHEDULED_AT, **row} for row in EXECUTIONS
        ]

    def filter(self, **conditions):
        return _ExecutionTable([row for row in self.rows if conditions.items() <= row.items()] or [None])

    def first(self):
        return self.rows[0] and SimpleNamespace(**self.rows[0])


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


def test_start_without_task_id_from_backend_still_returns(web, cmdb):
    # 采集已下发，取不到 task_id（如滚动升级时请求到旧版本后台）也不能报错，否则调用方重试会重复采集
    web.returns["SubmitTaskResource"] = None
    result = app_api.StartActiveProfilingAppResource().request(**START_ARGS)
    assert result["task_id"] is None
    assert len(web.calls["SubmitTaskResource"]) == 1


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


UNAUTHORIZED_REQUESTS = [
    ("start", {**START_ARGS, "bk_biz_id": 3}),
    ("query_result", {"bk_biz_id": 3, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT, "task_id": 31}),
    (
        "export_result",
        {
            "bk_biz_id": 3,
            "schedule_type": "immediate",
            "scheduled_at": SCHEDULED_AT,
            "task_id": 31,
            "ip": "127.0.0.1",
        },
    ),
    ("get_config", {"bk_biz_id": 3}),
    ("create_plan", {**START_ARGS, "bk_biz_id": 3, "name": "baseline", "schedule": PLAN["schedule"]}),
    ("list_plans", {"bk_biz_id": 3}),
    ("update_plan", {"bk_biz_id": 3, "task_id": PLAN_ID, "name": "renamed"}),
    ("switch_plan", {"bk_biz_id": 3, "task_id": PLAN_ID, "enabled": True}),
    ("delete_plan", {"bk_biz_id": 3, "task_id": PLAN_ID}),
    ("list_executions", {"bk_biz_id": 3, "start_time": SCHEDULED_AT, "end_time": SCHEDULED_AT}),
]


@pytest.fixture
def dispatch(monkeypatch):
    """按请求路径经真实路由与 API 角色的异常处理调用外部接口"""
    from kernel_api.views.v4 import apm as apm_views

    for viewset in (apm_views.ApmActiveProfilingViewSet, apm_views.UserApmActiveProfilingViewSet):
        monkeypatch.setattr(viewset, "get_exception_handler", lambda self: api_exception_handler)
    router = ResourceRouter()
    router.register_module(apm_views)

    def _dispatch(request):
        match = resolve(request.path, urlconf=(path("api/v4/", include(router.urls)),))
        return match.func(request, **match.kwargs).data

    return _dispatch


@pytest.fixture
def post(dispatch):
    """请求应用态接口"""

    def _post(endpoint, payload):
        return dispatch(APIRequestFactory().post(f"/api/v4/apm_active_profiling/{endpoint}/", payload, format="json"))

    return _post


@pytest.fixture
def through_gateway(monkeypatch):
    """网关请求经真实中间件处理，返回 (请求, 中间件的拒绝响应)；只替换验签与用户加载，身份由 JWT 声明决定"""
    monkeypatch.setattr(authentication.AuthenticationMiddleware, "get_apigw_public_keys", staticmethod(dict))
    monkeypatch.setattr(
        authentication.auth,
        "authenticate",
        lambda username, bk_tenant_id: SimpleNamespace(
            username=username, tenant_id=bk_tenant_id, is_authenticated=True, is_active=True
        ),
    )

    def _send(backend_path, payload, *, user, app=None):
        def validate(client):
            client.is_valid = True
            client.app = client.AttrDict(app or {})
            client.user = client.AttrDict(user)
            return True, ""

        monkeypatch.setattr(authentication.BkJWTClient, "validate", validate)
        request = APIRequestFactory().post(
            backend_path,
            payload,
            format="json",
            HTTP_X_BKAPI_FROM="apigw",
            HTTP_X_BKAPI_JWT="signed-by-gateway",
        )
        request.biz_id = str(payload["bk_biz_id"])
        middleware = authentication.AuthenticationMiddleware(lambda _request: None)
        rejection = middleware.process_view(request, lambda _request: None)
        monkeypatch.setattr(app_api, "get_request", lambda *args, **kwargs: request)
        return request, rejection

    return _send


@pytest.mark.parametrize(("endpoint", "payload"), UNAUTHORIZED_REQUESTS)
def test_routes_report_unauthorized_business_as_permission_error(web, cmdb, gateway_app, post, endpoint, payload):
    """越权返回权限错误（403），流水线不会当作服务端故障重试"""
    response = post(endpoint, payload)

    assert response["result"] is False
    assert response["code"] == 403
    assert web.calls == {}


# -------------------- 带操作人时按页面权限校验 -------------------- #


@pytest.fixture
def operator_checks(gateway_app, monkeypatch):
    """网关请求带未验证的操作人 alice，应用没有登记业务范围；权限中心只放行 alice 访问业务 2。
    桩打在权限中心请求这一层，API 角色默认跳过 IAM 校验的开关仍然生效；返回每次鉴权的 (用户, 动作, 业务)"""
    authentication.APP_CODE_TOKENS["system"] = {}
    gateway_app.method = "POST"
    gateway_app.jwt.user = {"verified": False, "username": "alice"}
    gateway_app.user.username = "alice"
    checks = []

    def is_allowed(_self, request, **_kwargs):
        checks.append((request.subject.id, request.action_id, request.resource.id))
        return checks[-1] == ("alice", "view_business", "2")

    monkeypatch.setattr(Permission, "_is_allowed_request", is_allowed)
    monkeypatch.setattr(Permission, "_application_data", lambda *args, **kwargs: ({}, "https://iam.example.com/apply"))
    return checks


@pytest.mark.parametrize(("endpoint", "payload"), UNAUTHORIZED_REQUESTS)
def test_operator_without_business_permission_is_rejected(web, cmdb, operator_checks, post, endpoint, payload):
    response = post(endpoint, payload)

    assert response["result"] is False
    assert response["code"] == PermissionDeniedError.code
    assert "业务访问" in response["message"]
    assert operator_checks == [("alice", "view_business", "3")]
    assert web.calls == {}


def test_operator_is_checked_against_the_business_it_operates(web, cmdb, gateway_app, operator_checks):
    # 中间件取到的业务与请求体不同时，按实际操作的业务校验；校验不改动原请求，后续调用不受影响
    gateway_app.biz_id = "3"
    assert app_api.StartActiveProfilingAppResource().request(**START_ARGS)["task_id"] == TASK_ID
    assert operator_checks == [("alice", "view_business", "2")]
    assert gateway_app.biz_id == "3"
    assert not hasattr(gateway_app, "skip_check")


def test_gateway_request_without_operator_only_checks_the_app(web, cmdb, gateway_app, operator_checks):
    # 没带操作人时网关仍会下发空的 username，中间件换成后台用户，不能拿后台用户去校验
    gateway_app.jwt.user = {"verified": False, "username": ""}
    gateway_app.user.username = "backend"
    assert app_api.StartActiveProfilingAppResource().request(**START_ARGS)["task_id"] == TASK_ID
    assert operator_checks == []


@pytest.mark.parametrize(("operator", "allowed"), [("alice", True), ("bob", False)])
def test_operator_declared_to_the_gateway_reaches_the_permission_check(
    web, cmdb, operator_checks, through_gateway, operator, allowed
):
    """经真实中间件：网关 JWT 里未验证的操作人成为 request.user，接口按这个人校验"""
    _request, rejection = through_gateway(
        "/api/v4/apm_active_profiling/start/",
        START_ARGS,
        user={"verified": False, "username": operator},
        app={"verified": True, "app_code": "pipeline-app"},
    )
    assert rejection is None

    if allowed:
        assert app_api.StartActiveProfilingAppResource().request(**START_ARGS)["task_id"] == TASK_ID
    else:
        with pytest.raises(PermissionDeniedError):
            app_api.StartActiveProfilingAppResource().request(**START_ARGS)
        assert web.calls == {}
    assert operator_checks == [(operator, "view_business", "2")]


# -------------------- 用户态接口 -------------------- #


@pytest.mark.parametrize("endpoint", [endpoint for endpoint, __ in UNAUTHORIZED_REQUESTS])
@pytest.mark.parametrize(
    "user",
    [
        pytest.param({"verified": False, "username": "alice"}, id="declared_by_app"),
        pytest.param({"verified": False, "username": ""}, id="app_only"),
        pytest.param({}, id="no_user_claims"),
    ],
)
def test_user_api_rejects_requests_without_a_verified_user(through_gateway, endpoint, user):
    """已验证的应用不能代替用户，否则用户态接口会退回到只校验应用授权"""
    _request, rejection = through_gateway(
        f"/api/v4/user_apm_active_profiling/{endpoint}/",
        {"bk_biz_id": 2},
        user=user,
        app={"verified": True, "app_code": "pipeline-app"},
    )
    assert rejection is not None
    assert rejection.status_code == 403


@pytest.fixture
def user_post(through_gateway, dispatch):
    """用 alice 的 token 请求用户态接口，默认没有应用身份"""

    def _post(endpoint, payload, app=None):
        request, rejection = through_gateway(
            f"/api/v4/user_apm_active_profiling/{endpoint}/",
            payload,
            user={"verified": True, "username": "alice"},
            app=app,
        )
        assert rejection is None
        assert request.user.username == "alice"
        return dispatch(request)

    return _post


@pytest.mark.parametrize(("endpoint", "payload"), UNAUTHORIZED_REQUESTS)
def test_user_api_rejects_token_owner_without_business_permission(
    web, cmdb, operator_checks, user_post, endpoint, payload
):
    response = user_post(endpoint, payload)

    assert response["result"] is False
    assert response["code"] == PermissionDeniedError.code
    assert operator_checks == [("alice", "view_business", "3")]
    assert web.calls == {}


def test_user_api_starts_queries_and_exports_with_a_personal_token(web, cmdb, storage, operator_checks, user_post):
    web.returns.update(
        QueryResultDataTypesResource={"data_types": [{"key": "cpu/nanoseconds"}]},
        QueryResultsResource=_table(),
        ExportResultsResource=SimpleNamespace(content=b"gzip-pprof"),
    )

    assert user_post("start", START_ARGS)["task_id"] == TASK_ID
    host = {**EXECUTION_KEY, "ip": "127.0.0.1"}
    assert user_post("query_result", host)["result"]["data_types"] == ["cpu/nanoseconds"]
    assert user_post("export_result", host)["download_url"].startswith("https://artifacts.example.com/")
    assert operator_checks == [("alice", "view_business", "2")] * 3


def test_user_api_ignores_the_business_scope_of_the_app(web, cmdb, operator_checks, user_post):
    """用户的 token 也可能由某个应用签发，应用被限定的业务范围不影响用户本人的权限"""
    authentication.APP_CODE_TOKENS["system"] = {"pipeline-app": ["biz#3"]}
    response = user_post("start", START_ARGS, app={"verified": True, "app_code": "pipeline-app"})

    assert response.get("task_id") == TASK_ID, response
    assert operator_checks == [("alice", "view_business", "2")]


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


def _backend_key(**overrides):
    """传给后台执行详情的定位参数：执行方式一并下传，后台在执行表与 Event 回查中都按它过滤"""
    key = {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT, "task_id": TASK_ID, **overrides}
    return {field: value for field, value in key.items() if value is not None}


def test_query_locates_immediate_execution_by_task_id_without_listing(web):
    result = app_api.QueryActiveProfilingAppResource().request(**{**EXECUTION_KEY, "task_id": OTHER_TASK_ID})

    assert web.calls["BackendExecutionDetail"] == [_backend_key(task_id=OTHER_TASK_ID)]
    # 不再经过任务历史分页，也不走页面执行详情
    assert "ListExecutionsResource" not in web.calls
    assert "ExecutionDetailResource" not in web.calls
    assert result["id"] == OTHER_TASK_ID
    assert result["result"] is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"task_id": 99},
        # 执行不属于请求的业务时后台同样查不到
        {"bk_biz_id": 9},
        # 按立即执行传入计划 ID：执行方式下传给后台，查不到计划执行
        {"task_id": PLAN_ID},
    ],
)
def test_query_rejects_execution_not_found_as_bad_request(web, overrides):
    with pytest.raises(ValidationError, match="执行记录不存在"):
        app_api.QueryActiveProfilingAppResource().request(**{**EXECUTION_KEY, **overrides})
    assert "QueryResultDataTypesResource" not in web.calls


def test_query_without_task_id_keeps_locating_by_time(web):
    key = {key: value for key, value in EXECUTION_KEY.items() if key != "task_id"}
    app_api.QueryActiveProfilingAppResource().request(**key)
    assert web.calls["BackendExecutionDetail"] == [_backend_key(task_id=None)]


def test_query_planned_execution_requires_task_id(web):
    with pytest.raises(CustomException, match="task_id"):
        app_api.QueryActiveProfilingAppResource().request(bk_biz_id=2, schedule_type="cron", scheduled_at=SCHEDULED_AT)
    result = app_api.QueryActiveProfilingAppResource().request(
        bk_biz_id=2, schedule_type="cron", scheduled_at=SCHEDULED_AT, task_id=PLAN_ID
    )
    assert web.calls["BackendExecutionDetail"] == [_backend_key(schedule_type="cron", task_id=PLAN_ID)]
    assert result["schedule_type"] == "cron"
    assert result["id"] == 40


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
    web.returns["BackendExecutionDetail"] = _detail(host)
    result = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY, ip="127.0.0.1")

    assert result["hosts"][0]["status"] == host["status"]
    assert result["result"] is None
    assert "QueryResultDataTypesResource" not in web.calls


def test_query_hides_raw_dispatch_failure(web):
    web.returns["BackendExecutionDetail"] = _detail(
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


# -------------------- 按执行 ID 定位 -------------------- #


@pytest.mark.parametrize(
    ("execution_id", "backend_key"),
    [
        # 同一毫秒的两次立即执行各自定位
        (TASK_ID, {}),
        (OTHER_TASK_ID, {"task_id": OTHER_TASK_ID}),
        # 计划执行的执行 ID 是执行行 id，换成计划 ID 去查
        (40, {"schedule_type": "cron", "task_id": PLAN_ID}),
    ],
)
def test_query_by_execution_id_only(web, execution_id, backend_key):
    result = app_api.QueryActiveProfilingAppResource().request(bk_biz_id=2, execution_id=execution_id)

    assert web.calls["BackendExecutionDetail"] == [_backend_key(**backend_key)]
    assert result["execution_id"] == execution_id


@pytest.mark.parametrize(
    "overrides",
    [
        {"execution_id": 99},
        {"bk_biz_id": 9},
        # 同时传了其他定位字段但不是同一次执行，不能悄悄按其中一个查
        {"task_id": OTHER_TASK_ID},
        {"schedule_type": "cron"},
        {"scheduled_at": SCHEDULED_AT + 1},
    ],
)
def test_query_by_execution_id_rejects_missing_or_mismatched_execution(web, overrides):
    with pytest.raises(ValidationError, match="执行记录不存在"):
        app_api.QueryActiveProfilingAppResource().request(**{"bk_biz_id": 2, "execution_id": TASK_ID, **overrides})
    assert "BackendExecutionDetail" not in web.calls


def test_query_by_execution_id_of_execution_reported_without_task_id(web):
    """早期的立即执行没有上报 task_id，执行行里是 0，不能拿 0 去匹配样本标签"""
    row = {"id": 5, "task_id": 0, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT}
    app_api.ActiveProfilingExecution.objects.rows = [{"bk_tenant_id": "system", "bk_biz_id": 2, **row}]
    app_api.QueryActiveProfilingAppResource().request(bk_biz_id=2, execution_id=5)
    assert web.calls["BackendExecutionDetail"] == [_backend_key(task_id=None)]


@pytest.mark.parametrize(
    ("key", "field"),
    [
        ({}, "schedule_type"),
        ({"schedule_type": "immediate"}, "scheduled_at"),
        ({"scheduled_at": SCHEDULED_AT}, "schedule_type"),
    ],
)
def test_query_requires_execution_id_or_the_full_key(web, key, field):
    with pytest.raises(CustomException, match=field):
        app_api.QueryActiveProfilingAppResource().request(bk_biz_id=2, **key)


# -------------------- 结果链接 -------------------- #


def _link_state(url):
    """拆出链接的业务与页面状态；前端按 collection.result 定位这次执行"""
    site, profiling = url.split("#/trace/profiling-explore?profiling=")
    state = json.loads(unquote(profiling))
    assert (state["view"], state["collection"]["tab"]) == ({"tab": "collection"}, "results")
    return site, state["collection"]["result"]


@pytest.fixture
def monitor_host(settings):
    settings.BK_MONITOR_HOST = "https://monitor.example.com/o/bk_monitorv3/"
    return settings.BK_MONITOR_HOST


def test_start_returns_execution_id_and_report_url(web, cmdb, monitor_host):
    result = app_api.StartActiveProfilingAppResource().request(**START_ARGS)

    assert result["execution_id"] == result["task_id"] == TASK_ID
    assert _link_state(result["report_url"]) == (
        f"{monitor_host}?bizId=2",
        {"schedule_type": "immediate", "scheduled_at": result["scheduled_at"], "scope": "execution"},
    )


def test_query_report_url_opens_the_requested_host(web, monitor_host):
    key = {"schedule_type": "immediate", "scheduled_at": SCHEDULED_AT}
    result = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY)
    assert _link_state(result["report_url"])[1] == {**key, "scope": "execution"}

    result = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY, ip="127.0.0.1")
    assert _link_state(result["report_url"])[1] == {**key, "scope": "host", "bk_host_id": 1}


def test_planned_execution_report_url_carries_the_plan_id(web, monitor_host):
    # 前端恢复计划执行的链接时必须有计划 ID，否则整个定位条件被丢弃
    result = app_api.QueryActiveProfilingAppResource().request(bk_biz_id=2, execution_id=40)
    assert _link_state(result["report_url"])[1] == {
        "schedule_type": "cron",
        "scheduled_at": SCHEDULED_AT,
        "task_id": PLAN_ID,
        "scope": "execution",
    }


# -------------------- 就绪与终止标志 -------------------- #


@pytest.fixture
def seconds_after_finish(monkeypatch):
    """把当前时间固定在采集结束后若干秒"""

    def _set(seconds):
        monkeypatch.setattr(app_api.time, "time", lambda: FINISHED_AT / 1000 + seconds)

    return _set


@pytest.mark.parametrize(
    ("status", "data_types", "seconds", "ready", "terminal"),
    [
        ("running", [], 0, False, False),
        ("parsing", [], 10, False, False),
        # 成功但数据还没入库：继续等；超过 5 分钟仍没有就不再等
        ("succeed", [], 60, False, False),
        ("succeed", [], 301, False, True),
        ("succeed", [{"key": "cpu/nanoseconds"}], 40, True, True),
        ("partial_succeed", [{"key": "cpu/nanoseconds"}], 40, True, True),
        ("failed", [], 1, False, True),
        ("timeout", [], 1, False, True),
        ("cancelled", [], 1, False, True),
        ("unknown", [], 1, False, True),
        ("outdate", [], 1, False, True),
    ],
)
def test_query_tells_whether_to_keep_waiting(web, seconds_after_finish, status, data_types, seconds, ready, terminal):
    seconds_after_finish(seconds)
    web.returns["BackendExecutionDetail"] = _detail(_host(status=status))
    web.returns["QueryResultDataTypesResource"] = {"data_types": data_types}
    result = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY)

    host = result["hosts"][0]
    assert (host["ready"], host["terminal"]) == (ready, terminal)
    assert (result["ready"], result["terminal"]) == (ready, terminal)


def test_execution_is_terminal_only_when_every_host_is(web, seconds_after_finish):
    """按主机各自查数据：一台已入库、一台失败、一台还没入库时继续等；等到后整次执行不用再等，但不算全部就绪"""
    seconds_after_finish(60)
    hosts = [_host(bk_host_id=1), _host(bk_host_id=2, status="failed"), _host(bk_host_id=3)]
    web.returns["BackendExecutionDetail"] = lambda **_kwargs: _detail(*[dict(host) for host in hosts])
    stored = {1}
    web.returns["QueryResultDataTypesResource"] = lambda bk_host_id, **_kwargs: {
        "data_types": [{"key": "cpu/nanoseconds"}] if bk_host_id in stored else []
    }

    result = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY)
    assert [host["ready"] for host in result["hosts"]] == [True, False, False]
    assert (result["ready"], result["terminal"]) == (False, False)

    stored.add(3)
    result = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY)
    assert [host["ready"] for host in result["hosts"]] == [True, False, True]
    assert (result["ready"], result["terminal"]) == (False, True)
    # 失败的主机没有数据可查，样本按 task_id 标签精确匹配
    assert {call["bk_host_id"] for call in web.calls["QueryResultDataTypesResource"]} == {1, 3}
    assert {call["task_id"] for call in web.calls["QueryResultDataTypesResource"]} == {TASK_ID}


def test_query_suggests_collector_config_for_empty_profile(web):
    message = (
        "empty profile: target processes used 130ms of CPU during the 10s sampling window; "
        "at 99hz a sample needs 10.1ms of CPU from one thread on one CPU"
    )
    web.returns["BackendExecutionDetail"] = _detail(
        _host(bk_host_id=1, status="failed", error_type="empty_profile", message=message),
        _host(bk_host_id=2, status="failed", error_type="process_not_found", message="no process"),
    )
    hosts = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY)["hosts"]

    assert hosts[0]["suggestion"]["collector_config"] == {"frequency_hz": 999, "duration_sec": 10}
    assert "suggestion" not in hosts[1]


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


def test_export_by_execution_id_returns_the_host_link(web, storage, monitor_host):
    web.returns.update(
        QueryResultDataTypesResource={"data_types": [{"key": "cpu/nanoseconds"}]},
        ExportResultsResource=SimpleNamespace(content=b"gzip-pprof"),
    )
    result = app_api.ExportActiveProfilingAppResource().request(bk_biz_id=2, execution_id=40, bk_host_id=1)

    assert web.calls["ExportResultsResource"][0]["task_id"] == PLAN_ID
    link = _link_state(result["report_url"])[1]
    assert (link["scope"], link["bk_host_id"], link["task_id"]) == ("host", 1, PLAN_ID)


@pytest.mark.parametrize(
    ("host", "message"),
    [
        (_host(status="parsing"), "仍在入库"),
        (_host(status="running", finished_at=None), "running"),
        (_host(status="failed", error_type="dispatch_failed"), "failed"),
    ],
)
def test_export_rejects_host_without_ready_result(web, storage, host, message):
    web.returns["BackendExecutionDetail"] = _detail(host)
    with pytest.raises(ValidationError, match=message):
        app_api.ExportActiveProfilingAppResource().request(**EXECUTION_KEY, bk_host_id=1)
    assert "QueryResultDataTypesResource" not in web.calls
    storage.upload_fileobj.assert_not_called()


def test_export_requires_a_host(web, storage):
    # 请求参数校验失败由 Resource 包装为 CustomException
    with pytest.raises(CustomException, match="bk_host_id 与 ip 至少传一个"):
        app_api.ExportActiveProfilingAppResource().request(**EXECUTION_KEY)
    assert "BackendExecutionDetail" not in web.calls


# -------------------- 计划、执行列表与配置 -------------------- #

CREATE_ARGS = {**START_ARGS, "name": "nightly", "schedule": {"type": "cron", "cron_expression": "0 2 * * *"}}


def test_create_plan_returns_the_plan_id_from_backend(web, cmdb):
    web.returns["SubmitTaskResource"] = {"task_id": 8}
    result = plan_api.CreateActiveProfilingPlanAppResource().request(**CREATE_ARGS)

    (payload,) = web.calls["SubmitTaskResource"]
    assert payload["bk_biz_id"] == 2
    assert payload["schedule"]["cron_expression"] == "0 2 * * *"
    assert payload["target_config"] == {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 1}]}
    # 未传的采集参数用页面默认值
    assert payload["collector_config"] == {"duration_sec": 10, "frequency_hz": 99, "stack_unwind": "fp"}
    assert (result["task_id"], result["name"]) == (8, "nightly")
    assert result["hosts"] == [{"bk_host_id": 1, "ip": "127.0.0.1"}]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"name": PLAN["name"]}, "已被计划 7 使用"),
        ({"ips": ["127.0.0.3"]}, "127.0.0.3"),
        ({"schedule": {"type": "cron", "cron_expression": "每天"}}, "cron_expression"),
    ],
)
def test_create_plan_reports_bad_requests_before_submit(web, cmdb, overrides, message):
    with pytest.raises(ValidationError, match=message):
        plan_api.CreateActiveProfilingPlanAppResource().request(**{**CREATE_ARGS, **overrides})
    assert "SubmitTaskResource" not in web.calls


def test_plan_page_checks_are_reported_as_bad_requests(web, cmdb):
    """页面 Resource 用 ValueError 报的业务错误（如主机要先手动升级 bkmonitorbeat）按 400 返回原因"""

    def reject(**_kwargs):
        raise ValueError("以下主机需要手动升级")

    web.returns["SubmitTaskResource"] = reject
    with pytest.raises(ValidationError, match="手动升级"):
        plan_api.CreateActiveProfilingPlanAppResource().request(**CREATE_ARGS)


def test_list_plans_drops_page_columns(web):
    result = plan_api.ListActiveProfilingPlansAppResource().request(bk_biz_id=2)
    assert result["data"] == [PLAN]
    assert "columns" not in result
    assert web.calls["ListTasksResource"] == [{"bk_biz_id": 2, "page": 1, "page_size": 20}]


def test_update_plan_keeps_fields_not_passed(web):
    plan_api.UpdateActiveProfilingPlanAppResource().request(
        bk_biz_id=2, task_id=PLAN_ID, collector_config={"frequency_hz": 199}
    )
    (payload,) = web.calls["EditTaskResource"]
    assert payload["collector_config"] == {"duration_sec": 30, "frequency_hz": 199, "stack_unwind": "fp"}
    assert {field: payload[field] for field in ("name", "schedule", "target_config")} == {
        field: PLAN[field] for field in ("name", "schedule", "target_config")
    }


def test_switch_plan(web):
    result = plan_api.SwitchActiveProfilingPlanAppResource().request(bk_biz_id=2, task_id=PLAN_ID, enabled=True)
    assert result == {"task_id": PLAN_ID, "enabled": True}
    assert web.calls["SwitchTaskResource"] == [{"bk_biz_id": 2, "task_id": PLAN_ID, "enabled": True}]


def test_delete_plan_requires_disabling_first(web):
    web.returns["ListTasksResource"] = {"data": [{**PLAN, "task_status": "enabled"}], "total": 1}
    with pytest.raises(ValidationError, match="请先停用"):
        plan_api.DeleteActiveProfilingPlanAppResource().request(bk_biz_id=2, task_id=PLAN_ID)
    assert "DeleteTaskResource" not in web.calls

    web.returns["ListTasksResource"] = {"data": [PLAN], "total": 1}
    result = plan_api.DeleteActiveProfilingPlanAppResource().request(bk_biz_id=2, task_id=PLAN_ID)
    assert result == {"task_id": PLAN_ID, "deleted": True}
    assert web.calls["DeleteTaskResource"] == [{"bk_biz_id": 2, "task_id": PLAN_ID}]


@pytest.mark.parametrize(
    ("resource", "params", "page_resource"),
    [
        ("UpdateActiveProfilingPlanAppResource", {"name": "renamed"}, "EditTaskResource"),
        ("SwitchActiveProfilingPlanAppResource", {"enabled": True}, "SwitchTaskResource"),
        ("DeleteActiveProfilingPlanAppResource", {}, "DeleteTaskResource"),
    ],
)
def test_plan_of_another_business_is_rejected(web, resource, params, page_resource):
    # 列表只返回业务 2 自己的计划，计划 9 不在其中
    with pytest.raises(ValidationError, match="计划 9 不属于业务 2"):
        getattr(plan_api, resource)().request(bk_biz_id=2, task_id=9, **params)
    assert page_resource not in web.calls


def test_list_executions_of_a_plan_returns_execution_ids(web):
    web.returns["ListExecutionsResource"] = {
        "task_columns": [],
        "data": [{"id": 40, "task_id": PLAN_ID}, {"id": None, "task_id": PLAN_ID}],
        "total": None,
    }
    # 秒与毫秒都接受，统一换成毫秒；不受 MCP 查询 24 小时跨度的限制
    result = plan_api.ListActiveProfilingExecutionsAppResource().request(
        bk_biz_id=2, task_id=PLAN_ID, start_time=1_800_000_000, end_time=SCHEDULED_AT + 7 * 86400 * 1000
    )
    assert web.calls["ListExecutionsResource"] == [
        {
            "bk_biz_id": 2,
            "start_time": SCHEDULED_AT,
            "end_time": SCHEDULED_AT + 7 * 86400 * 1000,
            "offset": 0,
            "limit": 20,
            "filters": {"task_id": PLAN_ID},
        }
    ]
    assert [row["execution_id"] for row in result["data"]] == [40, None]
    assert (result["total"], "task_columns" in result) == (None, False)


def test_list_executions_without_plan_lists_the_whole_business(web):
    web.returns["ListExecutionsResource"] = {"data": [], "total": 0}
    plan_api.ListActiveProfilingExecutionsAppResource().request(
        bk_biz_id=2, start_time=SCHEDULED_AT, end_time=SCHEDULED_AT
    )
    assert "filters" not in web.calls["ListExecutionsResource"][0]
    with pytest.raises(CustomException, match="start_time 不能大于 end_time"):
        plan_api.ListActiveProfilingExecutionsAppResource().request(
            bk_biz_id=2, start_time=SCHEDULED_AT + 1, end_time=SCHEDULED_AT
        )


def test_config_and_plan_list_work_before_the_business_is_enabled(web, disabled_businesses):
    """未开通时要能读到开通状态与已有计划，其余接口都先提示开通"""
    disabled_businesses.add(2)
    web.returns["ActiveProfilingMetaConfigResource"] = {"enabled": False}
    assert plan_api.GetActiveProfilingConfigAppResource().request(bk_biz_id=2) == {"enabled": False}
    assert plan_api.ListActiveProfilingPlansAppResource().request(bk_biz_id=2)["data"] == [PLAN]
    with pytest.raises(ValidationError, match="未开通"):
        plan_api.SwitchActiveProfilingPlanAppResource().request(bk_biz_id=2, task_id=PLAN_ID, enabled=True)


# -------------------- 路由与网关定义 -------------------- #


@pytest.mark.parametrize(
    ("directory", "viewset_name", "module", "auth_config"),
    [
        (
            "app",
            "ApmActiveProfilingViewSet",
            "apm_active_profiling",
            {"appVerifiedRequired": True, "userVerifiedRequired": False, "resourcePermissionRequired": True},
        ),
        (
            "user",
            "UserApmActiveProfilingViewSet",
            "user_apm_active_profiling",
            {
                "appVerifiedRequired": False,
                "userVerifiedRequired": True,
                "resourcePermissionRequired": True,
                "oauth2PersonalClientEnabled": True,
            },
        ),
    ],
)
def test_external_gateway_resources_route_to_viewset(directory, viewset_name, module, auth_config):
    from kernel_api.views.v4 import apm as apm_views

    viewset = getattr(apm_views, viewset_name)
    assert issubclass(viewset, ResourceViewSet)
    assert ResourceRouter().get_default_basename(viewset) == module
    routes = {f"/api/v4/{module}/{route.endpoint}/": route.resource_class for route in viewset.resource_routes}
    assert routes == {
        f"/api/v4/{module}/start/": app_api.StartActiveProfilingAppResource,
        f"/api/v4/{module}/query_result/": app_api.QueryActiveProfilingAppResource,
        f"/api/v4/{module}/export_result/": app_api.ExportActiveProfilingAppResource,
        f"/api/v4/{module}/get_config/": plan_api.GetActiveProfilingConfigAppResource,
        f"/api/v4/{module}/create_plan/": plan_api.CreateActiveProfilingPlanAppResource,
        f"/api/v4/{module}/list_plans/": plan_api.ListActiveProfilingPlansAppResource,
        f"/api/v4/{module}/update_plan/": plan_api.UpdateActiveProfilingPlanAppResource,
        f"/api/v4/{module}/switch_plan/": plan_api.SwitchActiveProfilingPlanAppResource,
        f"/api/v4/{module}/delete_plan/": plan_api.DeleteActiveProfilingPlanAppResource,
        f"/api/v4/{module}/list_executions/": plan_api.ListActiveProfilingExecutionsAppResource,
    }
    # 每个接口都有越权用例，新增接口漏掉业务权限校验时会失败
    assert {route.endpoint for route in viewset.resource_routes} == {endpoint for endpoint, __ in UNAUTHORIZED_REQUESTS}
    # 用户态路由必须登记，中间件才会强制要求网关验证过的用户
    assert {is_user_gateway_route(path) for path in routes} == {directory == "user"}

    paths = yaml.safe_load((APIGW / "resources" / "external" / directory / "apm.yaml").read_text())["paths"]
    resources = {
        path: method_data
        for path, path_data in paths.items()
        if path.startswith(f"/{directory}/apm/active_profiling/")
        for method_data in path_data.values()
    }
    assert {resource["x-bk-apigateway-resource"]["backend"]["path"] for resource in resources.values()} == set(routes)
    for gateway_path, resource in resources.items():
        gateway = resource["x-bk-apigateway-resource"]
        assert gateway["backend"]["method"] == "post"
        assert gateway["backend"]["path"].rsplit("/", 2)[1] == gateway_path.rsplit("/", 2)[1]
        assert gateway["authConfig"] == auth_config
        assert (APIGW / "docs" / "zh" / f"{resource['operationId']}.md").exists()


@pytest.mark.parametrize(
    "operation",
    [
        "start_active_profiling",
        "query_active_profiling_result",
        "export_active_profiling_result",
        "get_active_profiling_config",
        "create_active_profiling_plan",
        "list_active_profiling_plans",
        "update_active_profiling_plan",
        "switch_active_profiling_plan",
        "delete_active_profiling_plan",
        "list_active_profiling_executions",
    ],
)
def test_user_api_docs_share_parameters_and_responses_with_the_app_docs(operation):
    """两套接口共用实现，文档只有功能与认证说明不同，参数和返回部分一起修改"""

    def body(prefix):
        text = (APIGW / "docs" / "zh" / f"{prefix}{operation}.md").read_text()
        return text.split("### 请求参数\n", 1)[1].replace("user_apm_", "apm_")

    assert body("user_apm_") == body("apm_")

"""主动 Profiling 外部接口测试（应用态与用户态）：不经过 MCP 用户与权限校验，页面接口、CMDB 与制品库全部替换为桩。"""

import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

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
    returns = {"SubmitTaskResource": {"task_id": TASK_ID}, "BackendExecutionDetail": _backend_detail}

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
    ):
        monkeypatch.setattr(getattr(WEB, name), "request", stub(name))
    monkeypatch.setattr(app_api.QueryActiveProfilingExecutionDetailResource, "request", stub("BackendExecutionDetail"))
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


@pytest.mark.parametrize("endpoint", ["start", "query_result", "export_result"])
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
    }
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
    "operation", ["start_active_profiling", "query_active_profiling_result", "export_active_profiling_result"]
)
def test_user_api_docs_share_parameters_and_responses_with_the_app_docs(operation):
    """两套接口共用实现，文档只有功能与认证说明不同，参数和返回部分一起修改"""

    def body(prefix):
        text = (APIGW / "docs" / "zh" / f"{prefix}{operation}.md").read_text()
        return text.split("### 请求参数\n", 1)[1].replace("user_apm_", "apm_")

    assert body("user_apm_") == body("apm_")

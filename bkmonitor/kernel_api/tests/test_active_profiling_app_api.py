"""主动 Profiling 外部应用态接口测试：应用态请求不经过 MCP 用户与权限校验，页面接口、CMDB 与制品库全部替换为桩。"""

import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from rest_framework.exceptions import ValidationError

from core.drf_resource.exceptions import CustomException
from core.drf_resource.viewsets import ResourceViewSet
from kernel_api.resource import apm as facade
from kernel_api.resource import apm_active_profiling as app_api

BASE = Path(__file__).resolve().parents[2]
APIGW = BASE / "support-files" / "apigw"
WEB = facade.active_collection
SCHEDULED_AT = 1_800_000_000_000
STARTED_AT = 1_800_000_001_000
FINISHED_AT = 1_800_000_031_000


@pytest.fixture(autouse=True)
def app_request(monkeypatch):
    """应用态请求：网关只验证了应用，没有已验证的用户，也不是 MCP 请求；MCP 的用户与权限校验一旦被调用即失败"""
    request = SimpleNamespace(
        user=SimpleNamespace(username="pipeline", tenant_id="system", is_authenticated=True),
        jwt=SimpleNamespace(is_valid=True, app={"app_code": "pipeline", "verified": True}, user={"verified": False}),
        META={},
    )
    monkeypatch.setattr(facade, "get_request", lambda *args, **kwargs: request)
    monkeypatch.setattr(facade, "_principal", Mock(side_effect=AssertionError("MCP principal check")))
    permission = Mock(side_effect=AssertionError("MCP permission check"))
    monkeypatch.setattr(facade, "Permission", permission)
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


def _detail(*hosts):
    return {
        "host_columns": [{"id": "ip"}],
        "id": 11,
        "schedule_type": "immediate",
        "scheduled_at": SCHEDULED_AT,
        "execution_status": "succeed",
        "status_summary": {"succeed": len(hosts)},
        "total_hosts": len(hosts),
        "config": {},
        "hosts": list(hosts) or [_host()],
    }


@pytest.fixture
def web(monkeypatch):
    """页面主动采集 Resource 的桩：业务 2 下只有一次立即执行 SCHEDULED_AT，返回值按 Resource 名称配置"""
    calls = {}
    returns = {
        "ListExecutionsResource": lambda bk_biz_id, start_time, end_time, filters=None, **_kwargs: {
            "data": [{"scheduled_at": SCHEDULED_AT}]
            if bk_biz_id == 2 and start_time <= SCHEDULED_AT <= end_time and "task_id" not in (filters or {})
            else []
        },
        "ExecutionDetailResource": _detail(),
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
            info.append(
                {
                    "host": {
                        "bk_host_id": 1,
                        "bk_cloud_id": 0,
                        "bk_host_innerip": "127.0.0.1",
                        "bk_host_innerip_v6": "",
                    },
                    "topo": [],
                }
            )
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


# -------------------- 下发 -------------------- #


def test_start_needs_no_confirmation_or_user(web, cmdb):
    before = int(time.time() * 1000)
    result = app_api.StartActiveProfilingAppResource().request(
        bk_biz_id=2,
        collection_type="native_cpu",
        ips=["127.0.0.1"],
        process_selector={"type": "command", "config": {"match_pattern": "demo"}},
        collector_config={"duration_sec": 10},
    )

    payload = web.calls["SubmitTaskResource"][0]
    assert payload["bk_biz_id"] == 2
    assert payload["target_config"] == {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 1}]}
    assert payload["schedule"]["type"] == "immediate"
    assert payload["collector_config"] == {"duration_sec": 10, "frequency_hz": 99, "stack_unwind": "fp"}
    assert result["schedule_type"] == "immediate"
    assert result["scheduled_at"] == payload["schedule"]["execute_at"] >= before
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


# -------------------- 查询 -------------------- #

EXECUTION_KEY = {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT}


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


def test_query_without_host_returns_execution_status_only(web):
    result = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY)

    assert web.calls["ExecutionDetailResource"] == [EXECUTION_KEY]
    assert result["execution_status"] == "succeed"
    assert result["hosts"][0]["ip"] == "127.0.0.1"
    assert result["result"] is None
    assert "host_columns" not in result
    assert "QueryResultsResource" not in web.calls


def test_query_running_host_returns_status_without_result(web):
    web.returns["ExecutionDetailResource"] = _detail(_host(status="running", finished_at=None))
    result = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY, ip="127.0.0.1")

    assert result["hosts"][0]["status"] == "running"
    assert result["result"] is None
    assert "QueryResultDataTypesResource" not in web.calls


def test_query_finished_host_returns_top_functions(web):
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
        "data_type": "cpu/nanoseconds",
        "diagram_types": ["table"],
    }
    assert result["execution_status"] == "succeed"
    assert result["result"]["data_type"] == "cpu/nanoseconds"
    assert result["result"]["truncated"] is True
    assert result["result"]["items"] == [
        {"name": "hot", "self": 120, "self_percent": 60.0, "total": 150, "total_percent": 75.0}
    ]


def test_query_parsing_host_returns_empty_items(web):
    web.returns.update(
        ExecutionDetailResource=_detail(_host(status="parsing")),
        QueryResultDataTypesResource={"data_types": []},
    )
    result = app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY, ip="127.0.0.1")

    assert result["result"]["data_types"] == []
    assert result["result"]["items"] == []
    assert "QueryResultsResource" not in web.calls


@pytest.mark.parametrize("host", [{"ip": "127.0.0.3"}, {"bk_host_id": 9}])
def test_query_rejects_host_outside_execution(web, host):
    with pytest.raises(ValidationError) as error:
        app_api.QueryActiveProfilingAppResource().request(**EXECUTION_KEY, **host)
    assert "get_active_profiling_execution" not in str(error.value.detail)


def test_query_rejects_foreign_execution_before_detail(web):
    with pytest.raises(ValidationError):
        app_api.QueryActiveProfilingAppResource().request(**{**EXECUTION_KEY, "bk_biz_id": 9})
    assert "ExecutionDetailResource" not in web.calls


# -------------------- 导出 -------------------- #


def test_export_needs_no_confirmation(web, storage):
    web.returns.update(
        QueryResultDataTypesResource={"data_types": [{"key": "cpu/nanoseconds"}]},
        ExportResultsResource=SimpleNamespace(content=b"gzip-pprof"),
    )
    result = app_api.ExportActiveProfilingAppResource().request(**EXECUTION_KEY, ip="127.0.0.1")

    assert web.calls["ExportResultsResource"][0]["bk_host_id"] == 1
    assert storage.upload_fileobj.call_args.args[0] == b"gzip-pprof"
    assert result["download_url"] == "https://artifacts.example.com/download?token=synthetic"
    assert result["data_type"] == "cpu/nanoseconds"
    assert result["host"]["bk_host_id"] == 1


@pytest.mark.parametrize(
    "host",
    [_host(status="running", finished_at=None), _host(status="failed", started_at=None, finished_at=None)],
)
def test_export_rejects_host_without_finished_collection(web, storage, host):
    web.returns["ExecutionDetailResource"] = _detail(host)
    with pytest.raises(ValidationError):
        app_api.ExportActiveProfilingAppResource().request(**EXECUTION_KEY, bk_host_id=1)
    assert "ExportResultsResource" not in web.calls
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

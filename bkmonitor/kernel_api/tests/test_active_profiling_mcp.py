"""Profiling 主动采集 MCP 门面测试：验证参数补全、资源归属与返回裁剪，页面接口与 CMDB 全部替换为桩。"""

import ast
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError

from api.cmdb.default import _host_from_raw
from api.cmdb.define import Host

from kernel_api.resource import apm as facade
from kernel_api.unified_mcp.registry import ACTIVE_PROFILING_TARGETS, NATIVE_PERMISSIONS, load_tool_registry

BASE = Path(__file__).resolve().parents[2]
SOURCE_ROOT = BASE / "support-files" / "apigw" / "resources" / "internal" / "user"
WEB = facade.active_collection

QUERY_TOOLS = {
    "get_active_profiling_config",
    "list_active_profiling_plans",
    "search_active_profiling_executions",
    "search_active_profiling_host_executions",
    "get_active_profiling_execution",
    "query_active_profiling_result",
}
# 导出与持续 Profiling 的 export_profile_pprof 一样放在 profiling-query，但需要用户确认
EXPORT_TOOLS = {"export_active_profiling_result"}
COLLECT_TOOLS = {
    "preview_active_profiling_processes",
    "start_active_profiling",
    "create_active_profiling_plan",
    "update_active_profiling_plan",
    "switch_active_profiling_plan",
    "delete_active_profiling_plan",
    "cancel_active_profiling",
    "update_active_profiling_execution_name",
}
SCHEDULED_AT = 1_800_000_000_000


def raw_host(bk_host_id, innerip, bk_cloud_id=0, innerip_v6=""):
    return {
        "bk_host_id": bk_host_id,
        "bk_cloud_id": bk_cloud_id,
        "bk_host_innerip": innerip,
        "bk_host_innerip_v6": innerip_v6,
    }


# 主机 2 有两个内网 IP，主机 3、4 在不同云区域使用同一个 IP，主机 5 只有 IPv6（CMDB 存展开格式）
RAW_HOSTS = [
    raw_host(1, "127.0.0.1"),
    raw_host(2, "127.0.0.2,127.0.1.10"),
    raw_host(3, "127.0.0.3", 0),
    raw_host(4, "127.0.0.3", 5),
    raw_host(5, "", 0, "0000:0000:0000:0000:0000:0000:0000:0001"),
]


def normalized(raw):
    """经过 CMDB 接口真实的归一化：多 IP 字段只保留第一个地址"""
    return Host(_host_from_raw({"host": dict(raw), "topo": []}, 2))


@pytest.fixture(autouse=True)
def authenticated(monkeypatch):
    """与拨测 MCP 测试一致：已验证的网关用户，尚未经过 MCP 权限链，Permission 换成桩"""
    request = SimpleNamespace(
        user=SimpleNamespace(username="alice", tenant_id="system", is_authenticated=True),
        jwt=SimpleNamespace(is_valid=True, user={"username": "alice", "verified": True}),
        META={"HTTP_X_BKAPI_MCP_SERVER_NAME": "bk-monitor-prod-profiling-collect"},
        mcp_permission_source="none",
        skip_check=False,
    )
    monkeypatch.setattr(facade, "get_request", lambda *args, **kwargs: request)
    monkeypatch.setattr("kernel_api.resource.mcp_response.get_request", lambda *args, **kwargs: request)
    monkeypatch.setattr("bkmonitor.utils.tenant.is_biz_in_tenant", lambda *args: True)
    permission = Mock()
    monkeypatch.setattr(facade, "Permission", permission)
    return SimpleNamespace(request=request, permission=permission)


@pytest.fixture(autouse=True)
def disabled_businesses(monkeypatch):
    """开通状态按页面条件判断，默认所有业务已开通；把业务 ID 加入集合即模拟未开通"""
    disabled = set()
    monkeypatch.setattr(
        WEB.ActiveProfilingMetaConfigResource,
        "_is_enabled",
        staticmethod(lambda bk_biz_id: bk_biz_id not in disabled),
    )
    return disabled


@pytest.fixture
def web(monkeypatch):
    """把页面主动采集 Resource 的 request 替换为记录调用的桩，返回值按 Resource 名称配置；
    默认业务 2 下只有一次立即执行 SCHEDULED_AT 与计划 7"""
    calls = {}
    returns = {
        "ListExecutionsResource": lambda bk_biz_id, start_time, end_time, filters=None, **_kwargs: {
            "data": [{"scheduled_at": SCHEDULED_AT}]
            if bk_biz_id == 2 and start_time <= SCHEDULED_AT <= end_time and "task_id" not in (filters or {})
            else []
        },
        "ListTasksResource": {"data": [{"task_id": 7, "name": "nightly"}], "total": 1},
    }

    def stub(name):
        def request(_self, **kwargs):
            calls.setdefault(name, []).append(kwargs)
            value = returns.get(name)
            return value(**kwargs) if callable(value) else value

        return request

    for name in (
        "ActiveProfilingMetaConfigResource",
        "ListTasksResource",
        "SubmitTaskResource",
        "EditTaskResource",
        "DeleteTaskResource",
        "SwitchTaskResource",
        "QueryHostsResource",
        "ListExecutionsResource",
        "ExecutionDetailResource",
        "CancelExecutionResource",
        "PreviewProcessesResource",
        "QueryResultsResource",
        "QueryResultDataTypesResource",
        "ExportResultsResource",
        "RenameExecutionResource",
    ):
        monkeypatch.setattr(getattr(WEB, name), "request", stub(name))
    return SimpleNamespace(calls=calls, returns=returns)


@pytest.fixture
def cmdb(monkeypatch):
    """按 IP 查询走 list_biz_hosts_topo：in 条件命中多 IP 字段中的任一地址，返回未归一化的原始记录；
    按 ID 查询返回归一化后的主机（多 IP 字段只保留第一个）。返回值记录按 IP 查询的请求参数"""
    queries = []

    def list_biz_hosts_topo(params):
        queries.append(params)
        rules = params["host_property_filter"]["rules"]
        info = [
            {"host": dict(raw), "topo": []}
            for raw in RAW_HOSTS
            if any(set(rule["value"]) & set(filter(None, raw[rule["field"]].split(","))) for rule in rules)
        ]
        return {"count": len(info), "info": info}

    fake = SimpleNamespace(
        get_host_by_id=lambda bk_biz_id, bk_host_ids: [
            normalized(raw) for raw in RAW_HOSTS if raw["bk_host_id"] in bk_host_ids
        ],
    )
    monkeypatch.setattr(facade, "api", SimpleNamespace(cmdb=fake))
    monkeypatch.setattr(facade, "cmdb_client", SimpleNamespace(list_biz_hosts_topo=list_biz_hosts_topo))
    return queries


# -------------------- 目标主机解析与归属 -------------------- #


def test_resolve_target_nodes_merges_ids_and_ips_without_duplicates(cmdb):
    nodes = facade.resolve_target_nodes(2, ips=["127.0.1.10", "127.0.0.1"], bk_host_ids=[1, 1])
    assert nodes == [{"bk_host_id": 1, "ip": "127.0.0.1"}, {"bk_host_id": 2, "ip": "127.0.0.2"}]


def test_secondary_inner_ip_resolves_to_snapshot_ip(cmdb):
    """按次 IP 能选中主机，返回的 ip 是执行端写入快照的主内网 IP，后续查询与取消才能按它匹配"""
    assert normalized(RAW_HOSTS[1]).bk_host_innerip == "127.0.0.2"
    assert facade.resolve_target_nodes(2, ips=["127.0.1.10"]) == [{"bk_host_id": 2, "ip": "127.0.0.2"}]


def test_ips_are_resolved_in_one_batched_query(cmdb):
    """多个 IP 合并为一次 CMDB 查询，不按 IP 逐个请求"""
    ips = ["127.0.0.1", "127.0.1.10", "::1"]
    nodes = facade.resolve_target_nodes(2, ips=ips)
    assert nodes == [
        {"bk_host_id": 1, "ip": "127.0.0.1"},
        {"bk_host_id": 2, "ip": "127.0.0.2"},
        {"bk_host_id": 5, "ip": "0000:0000:0000:0000:0000:0000:0000:0001"},
    ]
    assert len(cmdb) == 1
    assert cmdb[0]["host_property_filter"] == {
        "condition": "OR",
        "rules": [
            {"field": "bk_host_innerip", "operator": "in", "value": ["127.0.0.1", "127.0.1.10"]},
            {"field": "bk_host_innerip_v6", "operator": "in", "value": ["0000:0000:0000:0000:0000:0000:0000:0001"]},
        ],
    }
    assert cmdb[0]["fields"] == facade.HOST_LOOKUP_FIELDS


def test_resolve_target_nodes_rejects_ambiguous_and_unknown_ips(cmdb):
    with pytest.raises(ValidationError) as error:
        facade.resolve_target_nodes(2, ips=["127.0.0.3", "127.0.1.11"])
    message = str(error.value.detail["ips"])
    assert "127.0.1.11" in message
    assert "bk_host_id=3, bk_cloud_id=0" in message and "bk_host_id=4, bk_cloud_id=5" in message
    assert "bk_host_ids" in message


def test_resolve_target_nodes_rejects_hosts_outside_business(cmdb):
    with pytest.raises(ValidationError) as error:
        facade.resolve_target_nodes(2, bk_host_ids=[1, 99])
    assert "99" in str(error.value.detail["bk_host_ids"])


def test_resolve_target_nodes_requires_a_target(cmdb):
    with pytest.raises(ValidationError):
        facade.resolve_target_nodes(2)


def test_target_hosts_resolved_once_per_request(web, cmdb):
    """统一 MCP 入口在查 IAM 前与 Resource 内各校验一次主机归属，同一请求里参数相同时只查一次 CMDB"""
    context = {"ips": ["127.0.1.10"], "bk_host_ids": [1]}
    facade.ensure_active_profiling_target_belongs_to_biz("active_profiling_hosts", 2, context)
    result = facade.StartActiveProfilingResource().request(
        confirm=True, bk_biz_id=2, collection_type="go_cpu", **context
    )
    assert len(cmdb) == 1
    assert result["hosts"] == [{"bk_host_id": 1, "ip": "127.0.0.1"}, {"bk_host_id": 2, "ip": "127.0.0.2"}]

    # 参数不同或业务不同时重新查询；解析失败不记录
    facade.resolve_target_nodes(2, ips=["127.0.0.1"])
    assert len(cmdb) == 2
    for _ in range(2):
        with pytest.raises(ValidationError):
            facade.resolve_target_nodes(2, ips=["127.0.1.11"])
    assert len(cmdb) == 4


def test_cmdb_errors_are_not_treated_as_owned(monkeypatch):
    def unavailable(*_args, **_kwargs):
        raise RuntimeError("cmdb unavailable")

    monkeypatch.setattr(facade, "api", SimpleNamespace(cmdb=SimpleNamespace(get_host_by_id=unavailable)))
    monkeypatch.setattr(facade, "cmdb_client", SimpleNamespace(list_biz_hosts_topo=unavailable))
    with pytest.raises(RuntimeError):
        facade.resolve_target_nodes(2, ips=["127.0.0.1"])
    with pytest.raises(RuntimeError):
        facade.resolve_target_nodes(2, bk_host_ids=[1])


# -------------------- 计划与执行的归属 -------------------- #


def test_execution_must_belong_to_business(web):
    key = facade.ensure_active_profiling_execution_belongs_to_biz(
        {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT}
    )
    assert key == {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT}
    assert web.calls["ListExecutionsResource"][0] == {
        "bk_biz_id": 2,
        "start_time": SCHEDULED_AT,
        "end_time": SCHEDULED_AT,
        "filters": {"schedule_types": ["immediate"]},
        "limit": 1,
    }
    for other in (
        {"bk_biz_id": 9, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT},
        {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT + 1},
        {"bk_biz_id": 2, "schedule_type": "cron", "scheduled_at": SCHEDULED_AT, "task_id": 8},
    ):
        with pytest.raises(ValidationError):
            facade.ensure_active_profiling_execution_belongs_to_biz(other)


def test_plan_must_belong_to_business(web):
    assert facade.ensure_active_profiling_plan_belongs_to_biz(2, 7)["task_id"] == 7
    with pytest.raises(ValidationError):
        facade.ensure_active_profiling_plan_belongs_to_biz(2, 8)


def test_ownership_lookup_errors_are_raised(web):
    def unavailable(**_kwargs):
        raise RuntimeError("backend unavailable")

    web.returns["ListExecutionsResource"] = unavailable
    with pytest.raises(RuntimeError):
        facade.ensure_active_profiling_execution_belongs_to_biz(
            {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT}
        )


@pytest.mark.parametrize(
    "target_kind,context,ok",
    [
        ("active_profiling_execution", {"schedule_type": "immediate", "scheduled_at": SCHEDULED_AT}, True),
        ("active_profiling_execution", {"schedule_type": "immediate", "scheduled_at": SCHEDULED_AT + 1}, False),
        ("active_profiling_execution", {"schedule_type": "cron", "scheduled_at": SCHEDULED_AT}, False),
        ("active_profiling_plan", {"task_id": 7}, True),
        ("active_profiling_plan", {"task_id": 8}, False),
        ("active_profiling_plan", {"task_id": 7, "ips": ["127.0.1.11"]}, False),
        ("active_profiling_hosts", {"ips": ["127.0.0.1"]}, True),
        ("active_profiling_hosts", {"bk_host_ids": [99]}, False),
    ],
)
def test_native_target_validation_uses_same_checks(web, cmdb, target_kind, context, ok):
    if ok:
        facade.ensure_active_profiling_target_belongs_to_biz(target_kind, 2, context)
    else:
        with pytest.raises(ValidationError):
            facade.ensure_active_profiling_target_belongs_to_biz(target_kind, 2, context)


def test_native_target_validation_skips_business_level_probe(web):
    for target_kind in facade.ACTIVE_PROFILING_TARGET_KINDS:
        facade.ensure_active_profiling_target_belongs_to_biz(target_kind, 2, {})
    assert web.calls == {}


# -------------------- 查询 -------------------- #


def test_event_list_converts_seconds_and_strips_columns(web):
    web.returns["ListExecutionsResource"] = {"task_columns": [{"field": "x"}], "data": [{"scheduled_at": 1}]}
    result = facade.SearchActiveProfilingExecutionsResource().request(
        bk_biz_id=2, start_time=1_800_000_000, end_time=1_800_003_600_000, limit=1
    )
    assert web.calls["ListExecutionsResource"][0]["start_time"] == 1_800_000_000_000
    assert web.calls["ListExecutionsResource"][0]["end_time"] == 1_800_003_600_000
    assert result == {"items": [{"scheduled_at": 1}], "offset": 0, "limit": 1, "total": None, "has_more": True}


def test_event_list_reuses_page_validation_and_caps_limit():
    assert issubclass(facade.EventListSerializer, facade.EventListRequestSerializer)
    serializer = facade.EventListSerializer(
        data={"bk_biz_id": 2, "start_time": 1, "end_time": 2, "limit": facade.LIST_MAX_LIMIT + 1}
    )
    assert not serializer.is_valid()
    assert "limit" in serializer.errors
    assert not facade.EventListSerializer(data={"bk_biz_id": 2, "start_time": 3, "end_time": 2}).is_valid()
    assert not facade.EventListSerializer(
        data={"bk_biz_id": 2, "start_time": 1, "end_time": 2, "filters": {"status": "bogus"}}
    ).is_valid()


def test_execution_detail_checks_ownership_and_drops_task_id_for_immediate(web):
    web.returns["ExecutionDetailResource"] = {"host_columns": [], "hosts": [], "task_name": "demo"}
    result = facade.GetActiveProfilingExecutionResource().request(
        bk_biz_id=2, schedule_type="immediate", scheduled_at=SCHEDULED_AT, task_id=7
    )
    assert web.calls["ExecutionDetailResource"][0] == {
        "bk_biz_id": 2,
        "schedule_type": "immediate",
        "scheduled_at": SCHEDULED_AT,
    }
    assert result == {"hosts": [], "task_name": "demo"}


def test_foreign_execution_is_rejected_before_detail(web):
    with pytest.raises(ValidationError):
        facade.GetActiveProfilingExecutionResource().request(
            bk_biz_id=9, schedule_type="immediate", scheduled_at=SCHEDULED_AT
        )
    with pytest.raises(ValidationError):
        facade.GetActiveProfilingExecutionResource().request(
            bk_biz_id=2, schedule_type="cron", scheduled_at=SCHEDULED_AT
        )
    assert "ExecutionDetailResource" not in web.calls


# -------------------- 结果 TopN -------------------- #


def _detail(status="succeed", finished_at=1_800_000_031_000):
    return {
        "hosts": [
            {
                "bk_host_id": 1,
                "ip": "127.0.0.1",
                "status": status,
                "started_at": 1_800_000_001_000,
                "finished_at": finished_at,
            }
        ]
    }


def _table():
    return {
        "table_data": {
            "total": 200,
            "items": [
                {"id": "main", "name": "main", "self": 10, "total": 200},
                {"id": "pkg/a.go:hot", "name": "hot", "self": 120, "total": 150},
                {"id": "warm", "name": "warm", "self": 50, "total": 60},
                {"id": "total", "name": "total", "self": 0, "total": 200},
            ],
        },
        "type": "cpu",
        "unit": "nanoseconds",
    }


def _owned_cron_execution(**_kwargs):
    return {"data": [{"scheduled_at": SCHEDULED_AT, "task_id": 7}]}


def test_result_returns_top_functions_by_self(web):
    web.returns.update(
        ListExecutionsResource=_owned_cron_execution,
        ExecutionDetailResource=_detail(),
        QueryResultDataTypesResource={"data_types": [{"key": "cpu/nanoseconds", "name": "CPU"}]},
        QueryResultsResource=_table(),
    )
    result = facade.QueryActiveProfilingResultResource().request(
        bk_biz_id=2, schedule_type="cron", scheduled_at=SCHEDULED_AT, task_id=7, ip="127.0.0.1", limit=2
    )

    assert web.calls["ListExecutionsResource"][0]["filters"] == {"schedule_types": ["cron"], "task_id": 7}
    assert web.calls["QueryResultsResource"][0] == {
        "bk_biz_id": 2,
        "scheduled_at": SCHEDULED_AT,
        "bk_host_id": 1,
        "started_at": 1_800_000_001_000,
        "finished_at": 1_800_000_031_000,
        "task_id": 7,
        "data_type": "cpu/nanoseconds",
        "diagram_types": ["table"],
    }
    assert result["data_type"] == "cpu/nanoseconds"
    assert result["unit"] == "nanoseconds"
    assert (result["total"], result["function_count"], result["truncated"]) == (200, 3, True)
    assert result["items"] == [
        {"name": "hot", "id": "pkg/a.go:hot", "self": 120, "self_percent": 60.0, "total": 150, "total_percent": 75.0},
        {"name": "warm", "self": 50, "self_percent": 25.0, "total": 60, "total_percent": 30.0},
    ]


PROCESSES = [{"process_name": "nginx", "pid": 101}, {"process_name": "nginx", "pid": 102}]


def test_result_filters_one_process_by_pid(web):
    """多进程 perf 合并采集时样本带 pid 标签：pid 透传给页面的采样类型与结果接口，返回主机本次采集到的进程"""
    detail = _detail()
    detail["hosts"][0]["processes"] = PROCESSES
    web.returns.update(
        ExecutionDetailResource=detail,
        QueryResultDataTypesResource={"data_types": [{"key": "cpu/nanoseconds", "name": "CPU"}]},
        QueryResultsResource=_table(),
    )
    base = {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT, "bk_host_id": 1}

    merged = facade.QueryActiveProfilingResultResource().request(**base)
    assert "pid" not in web.calls["QueryResultsResource"][0] and "pid" not in merged
    assert merged["host"]["processes"] == PROCESSES

    result = facade.QueryActiveProfilingResultResource().request(**base, pid=102)
    assert web.calls["QueryResultDataTypesResource"][-1]["pid"] == 102
    assert web.calls["QueryResultsResource"][-1]["pid"] == 102
    assert result["pid"] == 102

    # 采集端上报了进程列表时，PID 不在其中直接报错并列出可选进程
    with pytest.raises(ValidationError) as error:
        facade.QueryActiveProfilingResultResource().request(**base, pid=999)
    assert "nginx:101" in str(error.value.detail["pid"])
    assert len(web.calls["QueryResultsResource"]) == 2

    # 没有进程列表（如 Golang 采集）时不校验，交给样本查询
    web.returns["ExecutionDetailResource"] = _detail()
    facade.QueryActiveProfilingResultResource().request(**base, pid=999)
    assert web.calls["QueryResultsResource"][-1]["pid"] == 999


def test_result_sorts_by_total_and_omits_task_id_for_immediate(web):
    web.returns.update(
        ExecutionDetailResource=_detail(),
        QueryResultDataTypesResource={"data_types": [{"key": "cpu/nanoseconds", "name": "CPU"}]},
        QueryResultsResource=_table(),
    )
    result = facade.QueryActiveProfilingResultResource().request(
        bk_biz_id=2, schedule_type="immediate", scheduled_at=SCHEDULED_AT, bk_host_id=1, sort_by="total"
    )
    assert "task_id" not in web.calls["QueryResultsResource"][0]
    assert [item["name"] for item in result["items"]] == ["main", "hot", "warm"]
    assert result["truncated"] is False


def test_result_rejects_foreign_host_unknown_data_type_and_unfinished_host(web):
    web.returns.update(
        ExecutionDetailResource=_detail(),
        QueryResultDataTypesResource={"data_types": [{"key": "cpu/nanoseconds", "name": "CPU"}]},
    )
    base = {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT}
    with pytest.raises(ValidationError):
        facade.QueryActiveProfilingResultResource().request(**base, bk_host_id=99)
    with pytest.raises(ValidationError) as error:
        facade.QueryActiveProfilingResultResource().request(**base, bk_host_id=1, data_type="alloc_space/bytes")
    assert "cpu/nanoseconds" in str(error.value.detail["data_type"])

    web.returns["ExecutionDetailResource"] = _detail(status="running", finished_at=None)
    with pytest.raises(ValidationError) as error:
        facade.QueryActiveProfilingResultResource().request(**base, bk_host_id=1)
    assert "running" in str(error.value.detail["detail"])
    assert "QueryResultsResource" not in web.calls


def test_result_without_samples_returns_empty_items(web):
    web.returns.update(
        ExecutionDetailResource=_detail(status="parsing"), QueryResultDataTypesResource={"data_types": []}
    )
    result = facade.QueryActiveProfilingResultResource().request(
        bk_biz_id=2, schedule_type="immediate", scheduled_at=SCHEDULED_AT, bk_host_id=1
    )
    assert result["items"] == [] and result["host"]["status"] == "parsing"
    assert "QueryResultsResource" not in web.calls


def test_result_turns_local_value_errors_into_validation_errors(web):
    def too_many_stacks(**_kwargs):
        raise ValueError("该次采集的调用栈超过 100 条")

    web.returns.update(
        ExecutionDetailResource=_detail(),
        QueryResultDataTypesResource={"data_types": [{"key": "cpu/nanoseconds", "name": "CPU"}]},
        QueryResultsResource=too_many_stacks,
    )
    with pytest.raises(ValidationError) as error:
        facade.QueryActiveProfilingResultResource().request(
            bk_biz_id=2, schedule_type="immediate", scheduled_at=SCHEDULED_AT, bk_host_id=1
        )
    assert "调用栈" in str(error.value.detail["detail"])


# -------------------- 采集 -------------------- #


def test_start_fills_defaults_and_returns_execution_key(web, cmdb):
    before = int(time.time() * 1000)
    result = facade.StartActiveProfilingResource().request(
        confirm=True,
        bk_biz_id=2,
        collection_type="native_cpu",
        ips=["127.0.0.1"],
        process_selector={"type": "command", "config": {"match_pattern": "nginx"}},
        collector_config={"duration_sec": 10},
    )

    payload = web.calls["SubmitTaskResource"][0]
    assert payload["collection_method"] == "perf"
    assert payload["target_config"] == {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 1}]}
    assert payload["schedule"]["type"] == "immediate"
    assert payload["schedule"]["execute_at"] == result["scheduled_at"] >= before
    assert payload["collector_config"] == {"duration_sec": 10, "frequency_hz": 99, "stack_unwind": "fp"}
    assert payload["resource_guard_config"] == facade.META_CONFIG["resource_guard_config"]
    assert payload["process_selector"] == {
        "type": "command",
        "config": {"match_pattern": "nginx", "enable_dynamic_collection": True},
    }
    assert payload["name"].startswith("native_cpu_")
    assert result["schedule_type"] == "immediate"
    assert result["hosts"] == [{"bk_host_id": 1, "ip": "127.0.0.1"}]


def test_start_rejects_foreign_hosts_before_submit(web, cmdb):
    with pytest.raises(ValidationError):
        facade.StartActiveProfilingResource().request(
            confirm=True, bk_biz_id=2, collection_type="go_cpu", bk_host_ids=[99]
        )
    assert "SubmitTaskResource" not in web.calls


def test_start_golang_drops_process_selector_and_selected_pids_disable_dynamic(web, cmdb):
    facade.StartActiveProfilingResource().request(
        confirm=True,
        bk_biz_id=2,
        collection_type="go_heap",
        bk_host_ids=[1],
        process_selector={"type": "pid", "config": {"pids": "1"}},
    )
    payload = web.calls["SubmitTaskResource"][0]
    assert payload["collection_method"] == "golang"
    assert "process_selector" not in payload
    assert payload["collector_config"] == {"ip_address": "127.0.0.1", "port": 6060}

    selector = facade.build_process_selector(
        {"type": "command", "config": {"match_pattern": "x", "host_pids": [{"bk_host_id": 1, "pid": 9}]}}
    )
    assert selector["config"]["enable_dynamic_collection"] is False


@pytest.mark.parametrize(
    ("collection_type", "collection_method"),
    [("java_cpu", "java"), ("java_allocation", "java"), ("python_cpu", "python"), ("python_wall", "python")],
)
def test_start_java_and_python_require_process_selector(web, cmdb, collection_type, collection_method):
    request = {"confirm": True, "bk_biz_id": 2, "collection_type": collection_type, "ips": ["127.0.0.1"]}
    with pytest.raises(ValidationError):
        facade.StartActiveProfilingResource().request(**request)
    assert "SubmitTaskResource" not in web.calls

    facade.StartActiveProfilingResource().request(
        **request, process_selector={"type": "command", "config": {"match_pattern": "demo"}}
    )
    payload = web.calls["SubmitTaskResource"][0]
    assert (payload["collection_method"], payload["collection_type"]) == (collection_method, collection_type)
    assert payload["collector_config"] == {"duration_sec": 30}
    assert payload["process_selector"]["config"]["match_pattern"] == "demo"


def test_create_plan_converts_schedule_and_looks_up_task_id(web, cmdb):
    execute_at = int(time.time()) + 3600
    created = {"task_id": 501, "name": "nightly", "deployment_status": "deploying"}
    others = [{"task_id": n, "name": f"other-{n}"} for n in range(100)]

    def list_tasks(page, **_kwargs):
        # 提交前用于查重名，提交后才能按名称查到新计划
        rows = others + ([created] if "SubmitTaskResource" in web.calls else [{"task_id": 502, "name": "other"}])
        return {"data": rows[(page - 1) * 100 : page * 100], "total": len(rows)}

    web.returns["ListTasksResource"] = list_tasks

    result = facade.CreateActiveProfilingPlanResource().request(
        confirm=True,
        bk_biz_id=2,
        name="nightly",
        collection_type="go_cpu",
        bk_host_ids=[2],
        schedule={"type": "once_at", "execute_at": execute_at, "timezone": "Asia/Shanghai"},
    )

    payload = web.calls["SubmitTaskResource"][0]
    assert payload["schedule"] == {"type": "once_at", "timezone": "Asia/Shanghai", "execute_at": execute_at * 1000}
    assert (result["task_id"], result["deployment_status"]) == (501, "deploying")
    # 提交前查重名、提交后回查计划 ID，各翻两页
    assert [call["page"] for call in web.calls["ListTasksResource"]] == [1, 2, 1, 2]


def test_plan_name_must_be_unique_before_submit(web, cmdb):
    """任务名重复时后台会抛 ValueError 并被包装成 500，提交前先按名称查重，返回 400"""
    web.returns["ListTasksResource"] = {
        "data": [CURRENT_PLAN, {**CURRENT_PLAN, "task_id": 8, "name": "weekly"}],
        "total": 2,
    }
    with pytest.raises(ValidationError) as error:
        facade.CreateActiveProfilingPlanResource().request(
            confirm=True,
            bk_biz_id=2,
            name="weekly",
            collection_type="go_cpu",
            bk_host_ids=[1],
            schedule={"type": "cron", "cron_expression": "0 * * * *"},
        )
    assert "8" in str(error.value.detail["name"])

    # 修改时改成其他计划的名字报错；名字不变或改成新名字都放行
    with pytest.raises(ValidationError) as error:
        facade.UpdateActiveProfilingPlanResource().request(confirm=True, bk_biz_id=2, task_id=7, name="weekly")
    assert "weekly" in str(error.value.detail["name"])
    assert "SubmitTaskResource" not in web.calls and "EditTaskResource" not in web.calls

    facade.UpdateActiveProfilingPlanResource().request(confirm=True, bk_biz_id=2, task_id=7, name="nightly")
    facade.UpdateActiveProfilingPlanResource().request(confirm=True, bk_biz_id=2, task_id=7, name="hourly")
    assert [call["name"] for call in web.calls["EditTaskResource"]] == ["nightly", "hourly"]


def test_delete_enabled_plan_asks_to_disable_first(web):
    """后台对启用中的计划抛 ValueError 并被包装成 500，删除前先按计划状态提示停用"""
    web.returns["ListTasksResource"] = {"data": [{**CURRENT_PLAN, "task_status": "enabled"}], "total": 1}
    with pytest.raises(ValidationError) as error:
        facade.DeleteActiveProfilingPlanResource().request(confirm=True, bk_biz_id=2, task_id=7)
    assert "switch_active_profiling_plan" in str(error.value.detail["task_id"])
    assert "DeleteTaskResource" not in web.calls

    web.returns["ListTasksResource"] = {"data": [{**CURRENT_PLAN, "task_status": "disabled"}], "total": 1}
    facade.DeleteActiveProfilingPlanResource().request(confirm=True, bk_biz_id=2, task_id=7)
    assert web.calls["DeleteTaskResource"] == [{"bk_biz_id": 2, "task_id": 7}]


def test_planned_schedule_validation():
    past = facade.PlannedScheduleSerializer(data={"type": "once_at", "execute_at": int(time.time()) - 60})
    assert not past.is_valid()
    assert not facade.PlannedScheduleSerializer(data={"type": "cron"}).is_valid()

    cron = facade.PlannedScheduleSerializer(
        data={"type": "cron", "cron_expression": "0 * * * *", "effective_end_at": 1_900_000_000}
    )
    assert cron.is_valid(), cron.errors
    schedule = facade.build_planned_schedule(cron.validated_data, default_timezone="UTC")
    assert schedule == {
        "type": "cron",
        "timezone": "UTC",
        "cron_expression": "0 * * * *",
        "effective_end_at": 1_900_000_000_000,
    }


CURRENT_PLAN = {
    "task_id": 7,
    "name": "nightly",
    "collection_method": "perf",
    "collection_type": "native_cpu",
    "target_config": {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 1}]},
    "process_selector": {"type": "pid", "config": {"pids": "1;2"}},
    "schedule": {"type": "cron", "timezone": "Asia/Tokyo", "cron_expression": "0 * * * *"},
    "collector_config": {"duration_sec": 30, "frequency_hz": 49, "stack_unwind": "dwarf"},
    "resource_guard_config": {"auto_stop_on_resource_pressure": False, "max_disk_usage": 10, "min_mem_level": 1},
}


def test_update_plan_merges_partial_fields(web, cmdb):
    web.returns["ListTasksResource"] = {"data": [CURRENT_PLAN], "total": 1}
    facade.UpdateActiveProfilingPlanResource().request(
        confirm=True,
        bk_biz_id=2,
        task_id=7,
        collector_config={"duration_sec": 60},
        resource_guard_config={"max_disk_usage": 20},
        schedule={"type": "cron", "cron_expression": "0 3 * * *"},
    )
    payload = web.calls["EditTaskResource"][0]
    assert payload["name"] == "nightly"
    assert payload["target_config"] == CURRENT_PLAN["target_config"]
    assert payload["process_selector"] == CURRENT_PLAN["process_selector"]
    assert payload["collector_config"] == {"duration_sec": 60, "frequency_hz": 49, "stack_unwind": "dwarf"}
    assert payload["resource_guard_config"] == {
        "auto_stop_on_resource_pressure": False,
        "max_disk_usage": 20,
        "min_mem_level": 1,
    }
    # 未传时区时沿用原计划的时区
    assert payload["schedule"] == {"type": "cron", "timezone": "Asia/Tokyo", "cron_expression": "0 3 * * *"}


def test_update_plan_changing_type_resets_collector_and_selector(web, cmdb):
    web.returns["ListTasksResource"] = {"data": [CURRENT_PLAN], "total": 1}
    facade.UpdateActiveProfilingPlanResource().request(
        confirm=True, bk_biz_id=2, task_id=7, collection_type="go_cpu", ips=["127.0.0.2"]
    )
    payload = web.calls["EditTaskResource"][0]
    assert payload["collection_method"] == "golang"
    assert "process_selector" not in payload
    assert payload["collector_config"] == {"ip_address": "127.0.0.1", "port": 6060, "duration_sec": 30}
    assert payload["target_config"]["nodes"] == [{"bk_host_id": 2}]


@pytest.mark.parametrize(
    "resource_class,extra",
    [
        (facade.UpdateActiveProfilingPlanResource, {"name": "x"}),
        (facade.SwitchActiveProfilingPlanResource, {"enabled": False}),
        (facade.DeleteActiveProfilingPlanResource, {}),
    ],
)
def test_foreign_plan_is_rejected_before_write(web, resource_class, extra):
    with pytest.raises(ValidationError):
        resource_class().request(confirm=True, bk_biz_id=2, task_id=8, **extra)
    assert not {"EditTaskResource", "SwitchTaskResource", "DeleteTaskResource"} & set(web.calls)


def test_preview_limits_hosts_before_running_job(web, monkeypatch):
    nodes = [{"bk_host_id": n, "ip": f"host-{n}"} for n in range(facade.PROCESS_PREVIEW_MAX_HOSTS + 1)]
    monkeypatch.setattr(facade, "resolve_target_nodes", lambda *_args: nodes)
    with pytest.raises(ValidationError):
        facade.PreviewActiveProfilingProcessesResource().request(
            confirm=True, bk_biz_id=2, bk_host_ids=[1], process_selector={"type": "pid", "config": {"pids": "1"}}
        )
    assert "PreviewProcessesResource" not in web.calls


def test_cancel_defaults_to_running_hosts(web):
    web.returns["ExecutionDetailResource"] = {
        "hosts": [
            {"bk_host_id": 1, "ip": "127.0.0.1", "status": "running"},
            {"bk_host_id": 2, "ip": "127.0.0.2", "status": "succeed"},
        ]
    }
    result = facade.CancelActiveProfilingResource().request(
        confirm=True, bk_biz_id=2, schedule_type="immediate", scheduled_at=SCHEDULED_AT
    )
    assert web.calls["CancelExecutionResource"][0]["hosts"] == [{"bk_host_id": 1, "ip": "127.0.0.1"}]
    assert result["skipped_hosts"] == [{"bk_host_id": 2, "ip": "127.0.0.2", "status": "succeed"}]


def test_cancel_skips_call_without_running_hosts_and_rejects_outside_hosts(web):
    web.returns["ExecutionDetailResource"] = {"hosts": [{"bk_host_id": 2, "ip": "127.0.0.2", "status": "failed"}]}
    base = {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT}
    result = facade.CancelActiveProfilingResource().request(confirm=True, **base, ips=["127.0.0.2"])
    assert result["cancelled_hosts"] == []
    assert "CancelExecutionResource" not in web.calls

    with pytest.raises(ValidationError) as error:
        facade.CancelActiveProfilingResource().request(confirm=True, **base, bk_host_ids=[9])
    assert "9" in str(error.value.detail["detail"])

    with pytest.raises(ValidationError):
        facade.CancelActiveProfilingResource().request(confirm=True, **{**base, "bk_biz_id": 9})
    assert "CancelExecutionResource" not in web.calls


def test_switch_and_delete_pass_through(web):
    assert facade.SwitchActiveProfilingPlanResource().request(confirm=True, bk_biz_id=2, task_id=7, enabled=False) == {
        "task_id": 7,
        "enabled": False,
    }
    assert facade.DeleteActiveProfilingPlanResource().request(confirm=True, bk_biz_id=2, task_id=7) == {
        "task_id": 7,
        "deleted": True,
    }
    assert web.calls["SwitchTaskResource"] == [{"bk_biz_id": 2, "task_id": 7, "enabled": False}]
    assert web.calls["DeleteTaskResource"] == [{"bk_biz_id": 2, "task_id": 7}]


# -------------------- 工具目录、执行器与路由 -------------------- #


def test_registry_separates_query_and_collection_tools():
    registry = load_tool_registry(SOURCE_ROOT)
    tools = {tool.name: tool for tool in registry.list(category="apm") if tool.name in ACTIVE_PROFILING_TARGETS}

    assert set(tools) == set(ACTIVE_PROFILING_TARGETS) == QUERY_TOOLS | EXPORT_TOOLS | COLLECT_TOOLS
    for name, tool in tools.items():
        # MCP 层是业务级的 using_apm_mcp，SaaS 兜底是业务查看，均不涉及 APM 应用实例
        assert tool.iam_action == ("using_profiling_collect_mcp" if name in COLLECT_TOOLS else "using_apm_mcp")
        assert (NATIVE_PERMISSIONS[name]["action_id"], NATIVE_PERMISSIONS[name]["resource_type"]) == (
            "view_business_v2",
            "space",
        )
        assert (tool.backend_method, tool.backend_path) == ("POST", f"/api/v4/apm_mcp/{name}/")
        confirmed = name in COLLECT_TOOLS | EXPORT_TOOLS
        assert tool.requires_confirmation is confirmed, name
        assert ("confirm" in tool.input_schema.get("required", [])) is confirmed, name
    assert tools["export_active_profiling_result"].risk == "data_export"
    assert all(tools[name].forwards_confirmation for name in COLLECT_TOOLS | EXPORT_TOOLS)


TOOL_RESOURCES = {
    "get_active_profiling_config": facade.GetActiveProfilingConfigResource,
    "list_active_profiling_plans": facade.ListActiveProfilingPlansResource,
    "search_active_profiling_executions": facade.SearchActiveProfilingExecutionsResource,
    "search_active_profiling_host_executions": facade.SearchActiveProfilingHostExecutionsResource,
    "get_active_profiling_execution": facade.GetActiveProfilingExecutionResource,
    "query_active_profiling_result": facade.QueryActiveProfilingResultResource,
    "export_active_profiling_result": facade.ExportActiveProfilingResultResource,
    "preview_active_profiling_processes": facade.PreviewActiveProfilingProcessesResource,
    "start_active_profiling": facade.StartActiveProfilingResource,
    "create_active_profiling_plan": facade.CreateActiveProfilingPlanResource,
    "update_active_profiling_plan": facade.UpdateActiveProfilingPlanResource,
    "switch_active_profiling_plan": facade.SwitchActiveProfilingPlanResource,
    "delete_active_profiling_plan": facade.DeleteActiveProfilingPlanResource,
    "cancel_active_profiling": facade.CancelActiveProfilingResource,
    "update_active_profiling_execution_name": facade.UpdateActiveProfilingExecutionNameResource,
}
# confirm 由鉴权 mixin 在序列化前检查；source 是页面列表序列化器继承来的查询源，不对外开放
SCHEMA_ONLY_FIELDS = {"confirm"}
SERIALIZER_ONLY_FIELDS = {"source"}


def _schema_type(field):
    if isinstance(field, serializers.ListField):
        return "array"
    if isinstance(field, serializers.BooleanField):
        return "boolean"
    if isinstance(field, serializers.IntegerField):
        return "integer"
    if isinstance(field, serializers.ChoiceField | serializers.CharField):
        return "string"
    if isinstance(field, serializers.DictField | serializers.Serializer):
        return "object"
    return type(field).__name__


def _schema_mismatches(path, schema, field, top_level=False):
    """逐字段比对网关 Schema 与序列化器的类型、枚举与必填，返回不一致的描述"""
    expected, actual = _schema_type(field), schema.get("type")
    if expected != actual:
        return [f"{path}: Schema 为 {actual}，序列化器为 {expected}"]
    problems = []
    # Schema 漏写 enum 也算不一致，调用方无从得知可选值
    if isinstance(field, serializers.ChoiceField) and set(schema.get("enum") or []) != set(field.choices):
        problems.append(f"{path}: 枚举 {schema.get('enum')} 与 {list(field.choices)} 不一致")
    if isinstance(field, serializers.ListField):
        problems += _schema_mismatches(f"{path}[]", schema.get("items") or {}, field.child)
    if isinstance(field, serializers.Serializer):
        properties, fields = schema.get("properties") or {}, field.fields
        # 导出的 confirm 由序列化器校验，其余写工具的 confirm 由 mixin 校验
        schema_only = SCHEMA_ONLY_FIELDS - set(fields) if top_level else set()
        serializer_only = SERIALIZER_ONLY_FIELDS if top_level else set()
        for name in set(properties) - set(fields) - schema_only:
            problems.append(f"{path}.{name}: Schema 有、序列化器没有")
        for name in set(fields) - set(properties) - serializer_only:
            problems.append(f"{path}.{name}: 序列化器有、Schema 没有")
        for name in set(properties) & set(fields):
            problems += _schema_mismatches(f"{path}.{name}", properties[name], fields[name])
        required = set(schema.get("required") or []) - schema_only
        if required != {name for name, sub in fields.items() if sub.required}:
            problems.append(f"{path}: 必填 {sorted(required)} 与序列化器不一致")
    return problems


def test_gateway_schema_matches_resource_serializers():
    """网关 Schema 是调用方的契约，必须与 Resource 实际校验的字段类型、枚举、必填一致；
    曾因 filters.status 声明为单值而序列化器要求列表，导致按 Schema 传参必然 400"""
    document = yaml.safe_load((SOURCE_ROOT / "apm_mcp.yaml").read_text())
    operations = {
        operation["operationId"]: operation
        for path_item in document["paths"].values()
        for operation in path_item.values()
        if isinstance(operation, dict) and "operationId" in operation
    }
    assert set(TOOL_RESOURCES) == set(ACTIVE_PROFILING_TARGETS)

    problems = []
    for name, resource_class in TOOL_RESOURCES.items():
        schema = operations[name]["requestBody"]["content"]["application/json"]["schema"]
        problems += _schema_mismatches(name, schema, resource_class.RequestSerializer(), top_level=True)
    assert problems == []


def test_executors_call_the_routed_resources():
    """注册表、执行器与网关的工具名一致，执行器调用的就是后端路由上的同一个 Resource"""
    source = ast.parse((BASE / "kernel_api" / "views" / "v4" / "apm.py").read_text())
    viewset = next(node for node in source.body if getattr(node, "name", None) == "ApmMcpViewSet")
    routes = next(node.value for node in viewset.body if isinstance(node, ast.Assign)).elts
    routed = {
        keyword.value.value: (route.args[0].value, route.args[1].id)
        for route in routes
        for keyword in route.keywords
        if keyword.arg == "endpoint"
    }

    dispatcher = ast.parse((BASE / "kernel_api" / "unified_mcp" / "dispatcher.py").read_text())
    executors = next(
        node.value for node in dispatcher.body if isinstance(node, ast.AnnAssign) and node.target.id == "TOOL_EXECUTORS"
    )
    executed = {
        key.value: value.args[0].id
        for key, value in zip(executors.keys, executors.values)
        if key.value in ACTIVE_PROFILING_TARGETS
    }
    # 主动采集只要求业务权限，执行器不能套用 APM 应用实例的归属与权限校验
    wrappers = {value.func.id for key, value in zip(executors.keys, executors.values) if key.value in executed}
    assert wrappers == {"_resource_executor"}

    assert set(executed) == set(ACTIVE_PROFILING_TARGETS)
    assert {name: routed[name] for name in executed} == {name: ("POST", executed[name]) for name in executed}


# -------------------- 结果导出 pprof -------------------- #


@pytest.fixture
def storage(monkeypatch):
    """与持续 Profiling 导出测试相同的制品库桩：私有仓库、签名链接"""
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


EXPORT_ARGS = {
    "bk_biz_id": 2,
    "schedule_type": "immediate",
    "scheduled_at": SCHEDULED_AT,
    "bk_host_id": 1,
    "confirm": True,
}


def test_export_reuses_page_export_and_pprof_download(web, storage):
    web.returns.update(
        ExecutionDetailResource=_detail(),
        QueryResultDataTypesResource={"data_types": [{"key": "inuse_space/bytes"}, {"key": "alloc_space/bytes"}]},
        ExportResultsResource=SimpleNamespace(content=b"gzip-pprof"),
    )
    result = facade.ExportActiveProfilingResultResource().request(**EXPORT_ARGS, data_type="alloc_space/bytes")

    assert web.calls["ExportResultsResource"][0] == {
        "bk_biz_id": 2,
        "scheduled_at": SCHEDULED_AT,
        "bk_host_id": 1,
        "started_at": 1_800_000_001_000,
        "finished_at": 1_800_000_031_000,
        "data_type": "alloc_space/bytes",
    }
    key = storage.upload_fileobj.call_args.kwargs["key"]
    assert key.startswith(facade.PROFILE_MCP_EXPORT_PATH) and key.endswith(result["filename"])
    assert storage.upload_fileobj.call_args.args[0] == b"gzip-pprof"
    assert storage.get_client.return_value.hooks["response"] == [
        facade.ExportProfilePprofResource._redact_storage_request
    ]
    assert result["download_url"] == "https://artifacts.example.com/download?token=synthetic"
    assert (result["size_bytes"], result["expires_in_seconds"]) == (len(b"gzip-pprof"), 15 * 60)
    assert result["data_type"] == "alloc_space/bytes"
    assert result["data_types"] == ["inuse_space/bytes", "alloc_space/bytes"]
    assert result["host"]["ip"] == "127.0.0.1"


def test_export_one_process_by_pid(web, storage):
    detail = _detail()
    detail["hosts"][0]["processes"] = PROCESSES
    web.returns.update(
        ExecutionDetailResource=detail,
        QueryResultDataTypesResource={"data_types": [{"key": "cpu/nanoseconds"}]},
        ExportResultsResource=SimpleNamespace(content=b"gzip-pprof"),
    )
    result = facade.ExportActiveProfilingResultResource().request(**EXPORT_ARGS, pid=101)
    assert web.calls["ExportResultsResource"][0]["pid"] == 101
    assert result["pid"] == 101
    assert result["host"]["processes"] == PROCESSES


def test_export_without_samples_never_uploads(web, storage):
    from apm_web.profile.views import EmptyProfileExport

    def empty(**_kwargs):
        raise EmptyProfileExport("当前查询条件未查询到有效 Profiling 数据，无法导出")

    web.returns.update(ExecutionDetailResource=_detail(), QueryResultDataTypesResource={"data_types": []})
    with pytest.raises(ValidationError) as error:
        facade.ExportActiveProfilingResultResource().request(**EXPORT_ARGS)
    assert error.value.get_codes() == {"profile": "empty_profile"}

    web.returns.update(
        QueryResultDataTypesResource={"data_types": [{"key": "cpu/nanoseconds"}]}, ExportResultsResource=empty
    )
    with pytest.raises(ValidationError) as error:
        facade.ExportActiveProfilingResultResource().request(**EXPORT_ARGS)
    assert error.value.get_codes() == {"profile": "empty_profile"}
    storage.upload_fileobj.assert_not_called()


def test_export_requires_confirmation_and_owned_execution(web, storage):
    assert not facade.ExportActiveProfilingResultResource.RequestSerializer(
        data={**EXPORT_ARGS, "confirm": False}
    ).is_valid()
    with pytest.raises(ValidationError):
        facade.ExportActiveProfilingResultResource().request(**{**EXPORT_ARGS, "bk_biz_id": 9})
    assert "ExportResultsResource" not in web.calls
    storage.upload_fileobj.assert_not_called()


def test_rename_execution_checks_ownership_and_passes_key(web):
    result = facade.UpdateActiveProfilingExecutionNameResource().request(
        confirm=True, bk_biz_id=2, schedule_type="immediate", scheduled_at=SCHEDULED_AT, task_id=7, task_name="线上排查"
    )
    assert web.calls["RenameExecutionResource"] == [
        {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT, "task_name": "线上排查"}
    ]
    assert result == {"schedule_type": "immediate", "scheduled_at": SCHEDULED_AT, "task_name": "线上排查"}

    with pytest.raises(ValidationError):
        facade.UpdateActiveProfilingExecutionNameResource().request(
            confirm=True, bk_biz_id=9, schedule_type="immediate", scheduled_at=SCHEDULED_AT, task_name="x"
        )
    assert len(web.calls["RenameExecutionResource"]) == 1


# -------------------- 评审意见回归 -------------------- #

COLLECT_RESOURCES = [
    facade.PreviewActiveProfilingProcessesResource,
    facade.StartActiveProfilingResource,
    facade.CreateActiveProfilingPlanResource,
    facade.UpdateActiveProfilingPlanResource,
    facade.SwitchActiveProfilingPlanResource,
    facade.DeleteActiveProfilingPlanResource,
    facade.CancelActiveProfilingResource,
    facade.UpdateActiveProfilingExecutionNameResource,
]


def test_direct_call_checks_mcp_action_unless_permission_chain_ran(web, authenticated):
    """未经 MCP 权限链时，查询按 using_apm_mcp、采集按独立的管理权限检查；已放行时不重复检查"""
    web.returns["ActiveProfilingMetaConfigResource"] = {"enabled": True}
    check = authenticated.permission.return_value.is_allowed_by_biz

    facade.GetActiveProfilingConfigResource().request(bk_biz_id=2)
    authenticated.permission.assert_called_once_with("alice", bk_tenant_id="system")
    check.assert_called_once_with(2, "using_apm_mcp", raise_exception=True)

    check.reset_mock()
    facade.SwitchActiveProfilingPlanResource().request(confirm=True, bk_biz_id=2, task_id=7, enabled=False)
    check.assert_called_once_with(2, "using_profiling_collect_mcp", raise_exception=True)

    authenticated.permission.reset_mock()
    authenticated.request.mcp_permission_source = "native"
    facade.GetActiveProfilingConfigResource().request(bk_biz_id=2)
    authenticated.permission.assert_not_called()


def test_denied_or_unverified_direct_calls_never_reach_export_or_jobs(web, authenticated, cmdb):
    check = authenticated.permission.return_value.is_allowed_by_biz
    check.side_effect = PermissionDenied("no permission")
    with pytest.raises(PermissionDenied):
        facade.StartActiveProfilingResource().request(
            confirm=True, bk_biz_id=2, collection_type="go_cpu", bk_host_ids=[1]
        )
    with pytest.raises(PermissionDenied):
        facade.ExportActiveProfilingResultResource().request(**EXPORT_ARGS)

    check.side_effect = None
    authenticated.request.jwt.user["verified"] = False
    with pytest.raises(PermissionDenied):
        facade.PreviewActiveProfilingProcessesResource().request(
            confirm=True, bk_biz_id=2, bk_host_ids=[1], process_selector={"type": "pid", "config": {"pids": "1"}}
        )
    assert not {"SubmitTaskResource", "ExportResultsResource", "PreviewProcessesResource"} & set(web.calls)


@pytest.mark.parametrize("resource_class", COLLECT_RESOURCES)
@pytest.mark.parametrize("confirm", [None, False])
def test_collect_tools_require_confirmation(web, resource_class, confirm):
    kwargs = {"bk_biz_id": 2} if confirm is None else {"bk_biz_id": 2, "confirm": confirm}
    with pytest.raises(ValidationError) as error:
        resource_class().request(**kwargs)
    assert "confirm" in error.value.detail
    assert web.calls == {}


def test_page_cancel_accepts_hosts_without_ip():
    """执行时 CMDB 取不到 IP 的主机执行记录里 IP 为空，取消按主机 ID 下发，页面取消接口要能接受空 IP"""
    from apm_web.profile.active_collection.serializers import ExecutionCancelRequestSerializer

    serializer = ExecutionCancelRequestSerializer(
        data={
            "bk_biz_id": 2,
            "schedule_type": "immediate",
            "scheduled_at": SCHEDULED_AT,
            "hosts": [{"bk_host_id": 1, "ip": ""}, {"bk_host_id": 2}],
        }
    )
    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["hosts"] == [{"bk_host_id": 1, "ip": ""}, {"bk_host_id": 2, "ip": ""}]


def test_cancel_rejects_explicit_empty_filters_and_ambiguous_ips(web):
    web.returns["ExecutionDetailResource"] = {
        "hosts": [
            {"bk_host_id": 3, "ip": "127.0.0.3", "status": "running"},
            {"bk_host_id": 4, "ip": "127.0.0.3", "status": "running"},
        ]
    }
    base = {"confirm": True, "bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT}
    for empty in ({"ips": []}, {"bk_host_ids": []}, {"ips": [], "bk_host_ids": []}):
        with pytest.raises(ValidationError) as error:
            facade.CancelActiveProfilingResource().request(**base, **empty)
        assert "ips" in error.value.detail
    with pytest.raises(ValidationError) as error:
        facade.CancelActiveProfilingResource().request(**base, ips=["127.0.0.3"])
    assert "bk_host_ids" in str(error.value.detail["ips"])
    assert "CancelExecutionResource" not in web.calls

    result = facade.CancelActiveProfilingResource().request(**base, bk_host_ids=[4])
    assert web.calls["CancelExecutionResource"][0]["hosts"] == [{"bk_host_id": 4, "ip": "127.0.0.3"}]
    assert result["cancelled_hosts"] == [{"bk_host_id": 4, "ip": "127.0.0.3"}]


def test_event_list_enforces_mcp_time_span(settings):
    settings.MCP_MAX_TIME_SPAN_SECONDS = 86400
    within = facade.EventListSerializer(data={"bk_biz_id": 2, "start_time": 1_800_000_000, "end_time": 1_800_086_400})
    assert within.is_valid(), within.errors
    for start_time, end_time in ((1_800_000_000, 1_800_086_401), (1_800_000_000_000, 1_800_086_401_000)):
        serializer = facade.EventListSerializer(data={"bk_biz_id": 2, "start_time": start_time, "end_time": end_time})
        assert not serializer.is_valid()
        assert "time_span" in serializer.errors


def test_event_list_uses_total_when_available(web):
    args = {"bk_biz_id": 2, "start_time": 1_800_000_000, "end_time": 1_800_003_600, "limit": 1}
    web.returns["ListExecutionsResource"] = {"data": [{"scheduled_at": 1}], "total": 1}
    result = facade.SearchActiveProfilingExecutionsResource().request(**args)
    assert (result["total"], result["has_more"]) == (1, False)

    web.returns["ListExecutionsResource"] = {"data": [{"scheduled_at": 1}], "total": 3}
    result = facade.SearchActiveProfilingExecutionsResource().request(**args)
    assert (result["total"], result["has_more"]) == (3, True)


def test_page_serializer_errors_return_400_before_submit(web, cmdb):
    with pytest.raises(ValidationError) as error:
        facade.StartActiveProfilingResource().request(
            confirm=True,
            bk_biz_id=2,
            collection_type="native_cpu",
            bk_host_ids=[1],
            process_selector={"type": "pid", "config": {"pids": "abc"}},
        )
    assert "process_selector" in error.value.detail
    assert "SubmitTaskResource" not in web.calls


def test_scheduled_at_in_seconds_is_rejected_with_hint(web):
    with pytest.raises(ValidationError) as error:
        facade.GetActiveProfilingExecutionResource().request(
            bk_biz_id=2, schedule_type="immediate", scheduled_at=1_800_000_000
        )
    assert "毫秒" in str(error.value.detail["scheduled_at"])
    assert web.calls == {}


def test_create_plan_hints_when_task_id_lookup_fails(web, cmdb):
    web.returns["ListTasksResource"] = {"data": [], "total": 0}
    result = facade.CreateActiveProfilingPlanResource().request(
        confirm=True,
        bk_biz_id=2,
        name="nightly",
        collection_type="go_cpu",
        bk_host_ids=[1],
        schedule={"type": "cron", "cron_expression": "0 * * * *"},
    )
    assert result["task_id"] is None
    assert "list_active_profiling_plans" in result["message"]


def test_disabled_business_is_rejected_with_hint_before_any_call(web, cmdb, disabled_businesses):
    """业务未开通时后台接口会抛 ValueError 并被包装成 500，MCP 先判断开通状态，按 400 提示开通"""
    disabled_businesses.add(2)
    key = {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT}
    for resource_class, kwargs in (
        (facade.StartActiveProfilingResource, {"confirm": True, "collection_type": "go_cpu", "ips": ["127.0.0.1"]}),
        (facade.SearchActiveProfilingExecutionsResource, {"start_time": 1_800_000_000, "end_time": 1_800_003_600}),
        (
            facade.CancelActiveProfilingResource,
            {"confirm": True, "schedule_type": "immediate", "scheduled_at": SCHEDULED_AT},
        ),
    ):
        with pytest.raises(ValidationError) as error:
            resource_class().request(**{"bk_biz_id": 2, **kwargs})
        assert "未开通" in str(error.value.detail["bk_biz_id"])

    # 原生权限链在查 IAM 前做执行归属校验，同样先提示未开通
    with pytest.raises(ValidationError) as error:
        facade.ensure_active_profiling_execution_belongs_to_biz(key)
    assert "未开通" in str(error.value.detail["bk_biz_id"])
    assert web.calls == {}
    assert cmdb == []

    # 未开通时仍可查看开通状态与计划列表
    web.returns["ActiveProfilingMetaConfigResource"] = {"enabled": False}
    assert facade.GetActiveProfilingConfigResource().request(bk_biz_id=2) == {"enabled": False}
    facade.ListActiveProfilingPlansResource().request(bk_biz_id=2)
    assert set(web.calls) == {"ActiveProfilingMetaConfigResource", "ListTasksResource"}


def test_create_plan_succeeds_when_task_id_lookup_raises(web, cmdb):
    """计划已提交后回查报错，仍按提交成功返回并提示按名称查询，避免调用方重试撞上重名"""

    def timeout(**_kwargs):
        # 提交前的查重名正常，提交后回查超时
        if "SubmitTaskResource" in web.calls:
            raise RuntimeError("upstream timeout")
        return {"data": [], "total": 0}

    web.returns["ListTasksResource"] = timeout
    result = facade.CreateActiveProfilingPlanResource().request(
        confirm=True,
        bk_biz_id=2,
        name="nightly",
        collection_type="go_cpu",
        bk_host_ids=[1],
        schedule={"type": "cron", "cron_expression": "0 * * * *"},
    )
    assert len(web.calls["SubmitTaskResource"]) == 1
    assert result["task_id"] is None
    assert "list_active_profiling_plans" in result["message"]


def test_start_result_hosts_can_be_passed_to_query_and_cancel(web, cmdb):
    """按次 IP 启动后，把返回的 hosts[].ip 原样传给结果查询与取消，都要能按执行快照匹配到主机"""
    started = facade.StartActiveProfilingResource().request(
        confirm=True, bk_biz_id=2, collection_type="go_cpu", ips=["127.0.1.10"]
    )
    assert started["hosts"] == [{"bk_host_id": 2, "ip": "127.0.0.2"}]

    # 执行端按主机 ID 取主内网 IP 写入快照
    snapshot = [{"bk_host_id": 2, "ip": "127.0.0.2", "status": "running", "started_at": None, "finished_at": None}]
    web.returns["ListExecutionsResource"] = lambda **_kwargs: {"data": [{"scheduled_at": started["scheduled_at"]}]}
    web.returns["ExecutionDetailResource"] = {"hosts": snapshot}
    key = {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": started["scheduled_at"]}
    ip = started["hosts"][0]["ip"]

    with pytest.raises(ValidationError) as error:
        facade.QueryActiveProfilingResultResource().request(**key, ip=ip)
    assert "尚未结束" in str(error.value.detail["detail"])

    result = facade.CancelActiveProfilingResource().request(confirm=True, **key, ips=[ip])
    assert result["cancelled_hosts"] == [{"bk_host_id": 2, "ip": "127.0.0.2"}]

    with pytest.raises(ValidationError) as error:
        facade.CancelActiveProfilingResource().request(confirm=True, **key, ips=["127.0.1.10"])
    assert "get_active_profiling_execution" in str(error.value.detail["ips"])


def test_collect_permission_is_registered_in_iam():
    import json

    from bkmonitor.iam import ActionEnum
    from bkmonitor.iam.definitions import Roles
    from constants.mcp import get_mcp_permission_action_by_server_name

    action = ActionEnum.USING_PROFILING_COLLECT_MCP
    assert (action.id, action.type) == ("using_profiling_collect_mcp", "manage")
    assert list(action.related_actions) == [ActionEnum.USING_APM_MCP.id]

    iam_json = json.loads((BASE / "support-files/iam/0020_profiling_collect_mcp.json").read_text())
    upserted = {op["data"]["id"] for op in iam_json["operations"] if op["operation"] == "upsert_action"}
    assert upserted == {action.id}
    groups = next(op["data"] for op in iam_json["operations"] if op["operation"] == "upsert_action_groups")
    mcp_actions = [item["id"] for group in groups if group["name"] == "监控平台MCP" for item in group["actions"]]
    assert action.id in mcp_actions
    assert action.id in {binding.action_id for binding in Roles.SPACE_OPERATOR.actions}
    assert get_mcp_permission_action_by_server_name("bk-monitor-prod-profiling-collect") == action.id

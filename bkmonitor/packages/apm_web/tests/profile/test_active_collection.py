"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import base64
import gzip
import json
import string
from types import SimpleNamespace

import pytest
from django.http import HttpResponse, QueryDict
from django.urls import reverse
from opentelemetry.trace import StatusCode
from rest_framework.test import APIRequestFactory

from apm.models import ProfileDataSource
from apm_web.profile.active_collection.constants import META_CONFIG
from apm_web.profile.active_collection.constants import (
    COLLECTION_MIN_VERSIONS,
    COLLECTION_TYPES_BY_METHOD,
    EXECUTION_DETAIL_HOST_COLUMNS,
    EXECUTION_LIST_TASK_COLUMNS,
    HOST_QUERY_COLUMNS,
    PREVIEW_MIN_VERSION,
    PROCESS_PREVIEW_COLUMNS,
    PROCESS_PREVIEW_MAX_HOSTS,
    PROCESS_SELECTOR_MAX_HOST_PIDS,
    PROCESS_SELECTOR_MAX_PID_PATHS,
    PROCESS_SELECTOR_MAX_PIDS,
    PROCESS_SELECTOR_MAX_TEXT_LENGTH,
    RUNNING_EXECUTION_WINDOW_MS,
    TASK_LIST_COLUMNS,
)
from apm_web.profile.active_collection.resources import (
    ActiveProfilingMetaConfigResource,
    CancelExecutionResource,
    CheckPluginVersionResource,
    DeleteTaskResource,
    EditTaskResource,
    EnableActiveCollectionResource,
    ExecutionDetailResource,
    ExportResultsResource,
    ListExecutionsResource,
    ListTasksResource,
    PreviewProcessesResource,
    QueryHostsResource,
    QueryResultDataTypesResource,
    QueryResultsResource,
    QueryTopKResource,
    RenameExecutionResource,
    SubmitTaskResource,
    SwitchTaskResource,
)
from apm_web.profile.active_collection.serializers import (
    EnableRequestSerializer,
    EventListRequestSerializer,
    ExecutionCancelRequestSerializer,
    ExecutionDetailRequestSerializer,
    ExecutionRenameRequestSerializer,
    PlannedTaskSubmitRequestSerializer,
    PluginVersionCheckRequestSerializer,
    ProcessPreviewRequestSerializer,
    ResultDataTypesRequestSerializer,
    ResultExportRequestSerializer,
    ResultQueryRequestSerializer,
    TaskEditRequestSerializer,
    TaskListRequestSerializer,
    TaskSubmitRequestSerializer,
    TopKRequestSerializer,
)
from apm_web.profile.active_collection.views import (
    ActiveProfilingMetaConfigViewSet,
    EnableViewSet,
    ExecutionsListViewSet,
    ExecutionsViewSet,
    HostsViewSet,
    ProcessesViewSet,
    ResultsViewSet,
    TasksViewSet,
    TopKViewSet,
)
from apm_web.profile.constants import CallGraphResponseDataMode
from apm_web.profile.diagrams import get_diagrammer
from apm_web.profile.diagrams.tree_converter import TreeConverter
from apm_web.profile.doris.converter import DorisProfileConverter
from apm_web.profile.views import ProfileQueryViewSet
from apm_web.tasks import check_active_profiling_lag
from bkmonitor.iam.drf import ViewBusinessPermission
from bkmonitor.trace.django import response_hook

PROCESS_PREVIEW_REQUEST = {
    "bk_biz_id": 2,
    "target_config": {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 456}]},
    "process_selector": {"type": "command", "config": {"match_pattern": "/data/order-api", "exclude_pattern": ""}},
}

PLUGIN_VERSION_CHECK_REQUEST = {
    "bk_biz_id": 2,
    "target_config": {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 456}, {"bk_host_id": 457}]},
}

DYNAMIC_COMMAND_SELECTOR = {
    "type": "command",
    "config": {"match_pattern": "/data/order-api", "exclude_pattern": "", "enable_dynamic_collection": True},
}
STATIC_COMMAND_SELECTOR = {
    "type": "command",
    "config": {
        "match_pattern": "/data/order-api",
        "exclude_pattern": "",
        "enable_dynamic_collection": False,
        "host_pids": [{"bk_host_id": 456, "pid": 2341}, {"bk_host_id": 456, "pid": 2342}],
    },
}

RESOURCE_GUARD_CONFIG = {
    "auto_stop_on_resource_pressure": True,
    "max_disk_usage": 1024,
    "min_mem_level": 100,
}

TASK_SUBMIT_REQUEST = {
    "bk_biz_id": 2,
    "name": "java-cpu-daily",
    "collection_method": "perf",
    "collection_type": "native_cpu",
    "target_config": {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 456}]},
    "process_selector": {"type": "pid_file", "config": {"pid_path": "/var/run/demo.pid"}},
    "schedule": {
        "type": "cron",
        "cron_expression": "0 */2 * * *",
        "timezone": "Asia/Shanghai",
        "effective_start_at": 1788310800000,
        "effective_end_at": 1788915600000,
    },
    "collector_config": {"duration_sec": 30, "frequency_hz": 99, "stack_unwind": "fp"},
    "resource_guard_config": RESOURCE_GUARD_CONFIG,
}

GOLANG_TASK_SUBMIT_REQUEST = {
    "bk_biz_id": 2,
    "name": "go-cpu-once",
    "collection_method": "golang",
    "collection_type": "go_cpu",
    "target_config": {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 456}]},
    "schedule": {
        "type": "immediate",
        "execute_at": 1788310800000,
        "timezone": "Asia/Shanghai",
    },
    "collector_config": {"ip_address": "127.0.0.1", "port": 6060, "duration_sec": 30},
    "resource_guard_config": RESOURCE_GUARD_CONFIG,
}

EVENT_LIST_REQUEST = {
    "bk_biz_id": 2,
    "start_time": 1787706000000,
    "end_time": 1788510800000,
    "filters": {
        "ips": [],
        "task_name": "",
        "process_names": [],
        "process_pids": [],
        "schedule_types": [],
        "collection_methods": [],
        "collection_types": [],
        "status": [],
    },
    "offset": 0,
    "limit": 20,
}

EXECUTION_DETAIL_REQUEST = {
    "bk_biz_id": 2,
    "schedule_type": "cron",
    "scheduled_at": 1788310800000,
    "task_id": 123,
}

CANCEL_REQUEST = {
    **EXECUTION_DETAIL_REQUEST,
    "hosts": [{"bk_host_id": 456, "ip": "127.0.0.1"}, {"bk_host_id": 457, "ip": "127.0.0.2"}],
}

RENAME_REQUEST = {**EXECUTION_DETAIL_REQUEST, "task_name": "java-cpu-renamed"}

TOPK_REQUEST = {
    "bk_biz_id": 2,
    "start_time": EVENT_LIST_REQUEST["start_time"],
    "end_time": EVENT_LIST_REQUEST["end_time"],
    "field": "task_name",
}

IMMEDIATE_TASK_SUBMIT_REQUEST = {
    **TASK_SUBMIT_REQUEST,
    "schedule": {"type": "immediate", "execute_at": 1788310800000, "timezone": "Asia/Shanghai"},
}

TWO_HOSTS_TARGET_CONFIG = {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 456}, {"bk_host_id": 457}]}


@pytest.fixture(autouse=True)
def nodeman(mocker):
    """节点管理的主机、部署策略与策略管控的主机，默认都为空即不需要升级；下发的插件版本为 3.0.0"""
    mocker.patch(
        "apm_web.profile.active_collection.handlers.settings",
        SimpleNamespace(ENABLE_NODEMAN_V3=False, ACTIVE_PROFILING_PLUGIN_VERSION="3.0.0"),
    )
    mocker.patch.dict(COLLECTION_MIN_VERSIONS, {"perf": "2.10.0", "golang": "2.9.0"})
    state = SimpleNamespace(versions={}, policies=[], policy_hosts={}, other_biz_hosts=set())

    def search_hosts(bk_host_id, conditions, **__):
        bk_host_ids = set(bk_host_id) & set(state.versions)
        for condition in conditions:
            if condition["key"] == "source_id":
                bk_host_ids &= {host for policy_id in condition["value"] for host in state.policy_hosts[policy_id]}
        return {
            "list": [
                {
                    "bk_host_id": bk_host_id,
                    "bk_biz_id": 3 if bk_host_id in state.other_biz_hosts else 2,
                    "inner_ip": f"127.0.0.{bk_host_id - 455}",
                    "inner_ipv6": "",
                    "bk_cloud_id": 0,
                    "plugin_status": [{"name": "bkmonitorbeat", "version": state.versions[bk_host_id]}],
                }
                for bk_host_id in sorted(bk_host_ids)
            ]
        }

    state.search_hosts = mocker.patch("core.drf_resource.api.node_man.plugin_search").request.refresh
    state.search_hosts.side_effect = search_hosts
    state.search_policy = mocker.patch(
        "core.drf_resource.api.node_man.search_deploy_policy", side_effect=lambda **__: {"list": state.policies}
    )
    return state


def with_filters(**filters):
    return {**EVENT_LIST_REQUEST, "filters": {**EVENT_LIST_REQUEST["filters"], **filters}}


RESULT_QUERY_REQUEST = {
    "bk_biz_id": 2,
    "scheduled_at": 1788310800000,
    "bk_host_id": 456,
    "started_at": 1788310801000,
    "finished_at": 1788310832000,
    "data_type": "cpu/nanoseconds",
    "diagram_types": ["flamegraph", "table"],
}


def _patch_profile(mocker, profile):
    mocker.patch.object(ProfileDataSource.objects, "filter", return_value=mocker.Mock(first=lambda: profile))


@pytest.fixture
def lag_check(mocker):
    return mocker.patch("apm_web.profile.active_collection.resources.check_active_profiling_lag.delay")


def test_meta_config_enabled_when_profile_data_id_exists(mocker, lag_check):
    _patch_profile(mocker, mocker.Mock(bk_data_id=1001))
    event_group = mocker.patch("core.drf_resource.api.metadata.single_query_event_group")
    mocker.patch("apm_web.profile.active_collection.resources.get_request_tenant_id", return_value="tenant-a")

    result = ActiveProfilingMetaConfigResource().request({"bk_biz_id": 2})

    assert result == {**META_CONFIG, "enabled": True}
    # 页面打开时异步判定预计算是否落后，后续列表查询直接读结论；worker 里没有请求上下文，租户随任务传
    lag_check.assert_called_once_with(2, "tenant-a")
    # 事件分组与 Profiling 数据源由 enable 一起创建，开通状态只看 Profiling 数据源
    event_group.assert_not_called()
    # parsing 只用于展示主机行，不提供筛选；后台 MySQL 能按 unknown 筛选
    assert set(result["execution_statuses"]) - set(result["execution_status_filters"]) == {"parsing"}
    assert "unknown" in result["execution_status_filters"]
    assert "outdate" in result["execution_statuses"]
    assert "outdate" in result["deployment_statuses"]
    assert result["diagram_types"] == ["flamegraph", "table", "callgraph"]
    assert result["collection_methods"] == ["perf", "golang"]
    assert "java" not in result["collection_types_by_method"]


@pytest.mark.parametrize("bk_data_id", [None, -1])
def test_meta_config_disabled_until_profile_data_id_exists(mocker, lag_check, bk_data_id):
    profile = None if bk_data_id is None else mocker.Mock(bk_data_id=bk_data_id)
    _patch_profile(mocker, profile)

    assert ActiveProfilingMetaConfigResource().request({"bk_biz_id": 2})["enabled"] is False
    # 没开通就没有事件分组，不用判定
    lag_check.assert_not_called()


def test_meta_config_returns_when_lag_check_dispatch_fails(mocker, lag_check):
    _patch_profile(mocker, mocker.Mock(bk_data_id=1001))
    lag_check.side_effect = ConnectionError("broker unavailable")

    # 页面依赖本接口打开，判定投递失败不影响返回
    assert ActiveProfilingMetaConfigResource().request({"bk_biz_id": 2})["enabled"] is True


def test_check_lag_task_sends_each_tenant_in_consecutive_calls(mocker):
    # worker 连续处理不同租户的业务，每次都按任务带的租户请求后台，不沿用上一次的租户；在 HTTP 层拦截，不出网
    mocker.patch("core.drf_resource.contrib.api.make_userinfo", return_value={"bk_username": "admin"})
    send = mocker.patch("requests.sessions.Session.request")
    send.return_value.json.return_value = {"result": True, "code": 0, "data": {"lagging": False}}

    check_active_profiling_lag(2, "tenant-a")
    check_active_profiling_lag(3, "tenant-b")

    assert [
        (call.kwargs["json"]["bk_biz_id"], call.kwargs["headers"]["X-Bk-Tenant-Id"]) for call in send.call_args_list
    ] == [(2, "tenant-a"), (3, "tenant-b")]


def test_enable_delegates_to_backend_apm(mocker):
    enable = mocker.patch("core.drf_resource.api.apm_api.enable_active_profiling")

    assert EnableActiveCollectionResource().request({"bk_biz_id": 2}) is None

    enable.assert_called_once_with(bk_biz_id=2)


MATCHED_PROCESS = {
    "pid": 2341,
    "process_name": "java",
    "command": "java -jar app.jar",
    "started_at": 1789032616000,
}


@pytest.fixture
def fast_execute_script(mocker):
    mock = mocker.patch("core.drf_resource.resource.commons.fast_execute_script")
    mock.return_value = {
        "success": [
            {
                "bk_host_id": 456,
                "ip": "127.0.0.1",
                "log_content": json.dumps({"processes": [MATCHED_PROCESS]}),
            }
        ],
        "pending": [],
        "failed": [],
    }
    return mock


def test_preview_processes_returns_matched_rows(fast_execute_script):
    result = PreviewProcessesResource().request(PROCESS_PREVIEW_REQUEST)

    assert result["columns"] == PROCESS_PREVIEW_COLUMNS
    assert result["data"] == [{"bk_host_id": 456, "ip": "127.0.0.1", **MATCHED_PROCESS}]


def test_preview_processes_returns_host_row_when_nothing_matched(fast_execute_script):
    fast_execute_script.return_value["success"][0]["log_content"] = json.dumps({"processes": []})

    assert PreviewProcessesResource().request(PROCESS_PREVIEW_REQUEST)["data"] == [
        {"bk_host_id": 456, "ip": "127.0.0.1"}
    ]


@pytest.mark.parametrize(
    ("errmsg", "exit_code", "failure"),
    [
        # 采集端失败时 stdout 是带 error_type 的 JSON
        (
            json.dumps({"error_type": "collect_failed", "message": "list host processes: permission denied"}),
            1,
            {"error_type": "collect_failed", "err_msg": "list host processes: permission denied"},
        ),
        # 旧版采集端只输出错误文本，其中没有预览命令的版本输出参数用法，换成版本提示
        (
            "flag provided but not defined: -active-profile-match\nUsage of ./bkmonitorbeat:\n  -c value",
            2,
            {"error_type": "config_invalid", "err_msg": f"采集器版本低于 {PREVIEW_MIN_VERSION}，暂时无法预览进程"},
        ),
        ("invalid selector", 1, {"error_type": "config_invalid", "err_msg": "invalid selector"}),
        # 退出码为 0 是作业平台没有执行成功
        ("任务执行超时", 0, {"error_type": "dispatch_failed", "err_msg": "任务执行超时"}),
    ],
)
def test_preview_processes_reports_failed_hosts_with_error_type(fast_execute_script, errmsg, exit_code, failure):
    fast_execute_script.return_value["failed"] = [
        {"bk_host_id": 457, "ip": "127.0.0.2", "errmsg": errmsg, "exit_code": exit_code}
    ]

    assert PreviewProcessesResource().request(PROCESS_PREVIEW_REQUEST)["data"] == [
        {"bk_host_id": 456, "ip": "127.0.0.1", **MATCHED_PROCESS},
        {"bk_host_id": 457, "ip": "127.0.0.2", **failure},
    ]


def test_preview_processes_keeps_user_input_out_of_the_script(fast_execute_script):
    """选择器只能经 base64 进入脚本参数，脚本体必须是不含用户输入的常量"""
    injection = '"; rm -rf / #'
    PreviewProcessesResource().request(
        {
            **PROCESS_PREVIEW_REQUEST,
            "process_selector": {"type": "command", "config": {"match_pattern": injection, "exclude_pattern": ""}},
        }
    )

    kwargs = fast_execute_script.call_args.kwargs
    assert injection not in kwargs["script_content"]
    assert (
        kwargs["script_content"]
        == 'echo "$1" | base64 -d | /usr/local/gse/plugins/bin/bkmonitorbeat -active-profile-match\n'
    )
    assert json.loads(base64.b64decode(kwargs["script_param"])) == {
        "process_selector": {"type": "command", "match_pattern": injection, "exclude_pattern": ""}
    }
    assert set(kwargs["script_param"]) <= set(string.ascii_letters + string.digits + "+/=")


@pytest.mark.parametrize(
    ("selector", "cli_selector"),
    [
        (
            {"type": "pid_file", "config": {"pid_path": "/var/run/a.pid;/var/run/b.pid"}},
            {"type": "pid_file", "pid_path": "/var/run/a.pid;/var/run/b.pid"},
        ),
        ({"type": "pid", "config": {"pids": "2341;2342"}}, {"type": "pid", "pids": "2341;2342"}),
    ],
)
def test_preview_processes_sends_selector_to_all_hosts_in_one_job(fast_execute_script, selector, cli_selector):
    PreviewProcessesResource().request(
        {
            **PROCESS_PREVIEW_REQUEST,
            "target_config": {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 456}, {"bk_host_id": 457}]},
            "process_selector": selector,
        }
    )

    fast_execute_script.assert_called_once()
    kwargs = fast_execute_script.call_args.kwargs
    assert kwargs["host_list"] == [{"bk_host_id": 456}, {"bk_host_id": 457}]
    # 采集端的选择器是扁平结构，config 展开后下发
    assert json.loads(base64.b64decode(kwargs["script_param"])) == {"process_selector": cli_selector}


def test_preview_processes_rejects_too_many_hosts(fast_execute_script):
    nodes = [{"bk_host_id": index} for index in range(PROCESS_PREVIEW_MAX_HOSTS + 1)]

    with pytest.raises(ValueError):
        PreviewProcessesResource().request(
            {**PROCESS_PREVIEW_REQUEST, "target_config": {"node_type": "INSTANCE", "nodes": nodes}}
        )

    fast_execute_script.assert_not_called()


@pytest.mark.parametrize("exclude_pattern", ["[unclosed", "(?P<name>", "*"])
def test_process_selector_rejects_invalid_exclude_pattern(exclude_pattern):
    serializer = ProcessPreviewRequestSerializer(
        data={
            **PROCESS_PREVIEW_REQUEST,
            "process_selector": {
                "type": "command",
                "config": {"match_pattern": "java", "exclude_pattern": exclude_pattern},
            },
        }
    )

    assert not serializer.is_valid()


RESULT_STARTED_AT = 1788411801000
RESULT_FINISHED_AT = 1788411832000
PLANNED_RESULT_REQUEST = {
    "bk_biz_id": 2,
    "scheduled_at": 1788411800000,
    "bk_host_id": 456,
    "task_id": 123,
    "started_at": RESULT_STARTED_AT,
    "finished_at": RESULT_FINISHED_AT,
    "data_type": "cpu/nanoseconds",
    "diagram_types": ["flamegraph", "table"],
}
IMMEDIATE_RESULT_REQUEST = {key: value for key, value in PLANNED_RESULT_REQUEST.items() if key != "task_id"}
# 导出不需要 diagram_types
PLANNED_EXPORT_REQUEST = {key: value for key, value in PLANNED_RESULT_REQUEST.items() if key != "diagram_types"}
IMMEDIATE_EXPORT_REQUEST = {key: value for key, value in PLANNED_EXPORT_REQUEST.items() if key != "task_id"}
# 采样类型查询只需要定位单次采集
PLANNED_DATA_TYPES_REQUEST = {key: value for key, value in PLANNED_EXPORT_REQUEST.items() if key != "data_type"}
IMMEDIATE_DATA_TYPES_REQUEST = {key: value for key, value in PLANNED_DATA_TYPES_REQUEST.items() if key != "task_id"}


def profile_sample(value, *root_to_leaf):
    """Doris 样本行，调用栈按叶子到根存储"""
    return {
        "dtEventTimeStamp": str(RESULT_STARTED_AT + 4000),
        "sample_type": "cpu/nanoseconds",
        "value": str(value),
        "stacktrace": json.dumps(
            [
                {"lines": [{"line": 1, "function": {"name": name, "systemName": name, "fileName": "demo.c"}}]}
                for name in reversed(root_to_leaf)
            ]
        ),
    }


PROFILE_SAMPLES = [profile_sample(700, "main", "work"), profile_sample(100, "main")]


@pytest.fixture
def result_apis(mocker):
    profile_datasource = mocker.patch("apm_web.profile.active_collection.handlers.ProfileDataSource")
    profile_datasource.objects.filter.return_value.first.return_value = SimpleNamespace(
        bk_data_id=777, result_table_id="2_profile_active_profiling_builtin_1"
    )
    return {
        "profile_datasource": profile_datasource,
        "query": mocker.patch("bkmonitor.data_source.unify_query.builder.QueryHelper.query"),
        "bkdata": mocker.patch(
            "core.drf_resource.api.bkdata.query_profile_data", return_value={"list": list(PROFILE_SAMPLES)}
        ),
        # 调用图由 Graphviz 渲染 SVG，本地不依赖 dot 可执行文件
        "svg": mocker.patch(
            "apm_web.profile.diagrams.callgraph.Digraph.pipe", return_value=b"<svg><title>main</title><g/></svg>"
        ),
    }


def sent_profile_query(bkdata):
    (call,) = bkdata.call_args_list
    return json.loads(call.kwargs["sql"])


def expected_diagrams(diagram_types):
    converter = TreeConverter()
    converter.convert({"list": PROFILE_SAMPLES})
    expected = {}
    for diagram_type in diagram_types:
        expected.update(
            get_diagrammer(diagram_type).draw(
                converter, sort="-total", data_mode=CallGraphResponseDataMode.IMAGE_DATA_MODE
            )
        )
    return {**expected, "type": "cpu", "unit": "nanoseconds"}


def test_query_planned_results_locates_samples_by_task(result_apis):
    result = QueryResultsResource().request(PLANNED_RESULT_REQUEST)

    assert result == expected_diagrams(["flamegraph", "table"])
    assert [child["name"] for child in result["flame_data"]["children"]] == ["main"]
    # 定位键和起止时间都由请求传入，不回查执行 Event
    result_apis["query"].assert_not_called()
    profile_query = sent_profile_query(result_apis["bkdata"])
    assert profile_query["result_table_id"] == "2_profile_active_profiling_builtin_1"
    api_params = profile_query["api_params"]
    assert (api_params["biz_id"], api_params["app"], api_params["service_name"]) == (
        "2",
        "active_profiling_builtin_allocation_source",
        "active_allocation",
    )
    assert api_params["label_filter"] == {"scheduled_at": "1788411800000", "bk_host_id": "456", "task_id": "123"}
    assert api_params["general_filters"] == {"sample_type": "op_eq|cpu/nanoseconds"}
    assert (api_params["start"], api_params["end"]) == (
        RESULT_STARTED_AT - RUNNING_EXECUTION_WINDOW_MS,
        RESULT_FINISHED_AT + RUNNING_EXECUTION_WINDOW_MS,
    )
    assert api_params["limit"] == {"offset": 0, "rows": 10001}


def test_query_immediate_results_locates_samples_without_task(result_apis):
    QueryResultsResource().request({**IMMEDIATE_RESULT_REQUEST, "data_type": "inuse_space/bytes"})

    api_params = sent_profile_query(result_apis["bkdata"])["api_params"]
    assert api_params["label_filter"] == {"scheduled_at": "1788411800000", "bk_host_id": "456"}
    assert api_params["general_filters"] == {"sample_type": "op_eq|inuse_space/bytes"}


@pytest.mark.parametrize("diagram_types", [["flamegraph"], ["table"], ["callgraph"]])
def test_query_results_only_return_requested_diagrams(result_apis, diagram_types):
    result = QueryResultsResource().request({**IMMEDIATE_RESULT_REQUEST, "diagram_types": diagram_types})

    assert result == expected_diagrams(diagram_types)


def test_query_results_draws_callgraph_as_svg(result_apis):
    result = QueryResultsResource().request({**IMMEDIATE_RESULT_REQUEST, "diagram_types": ["callgraph"]})

    # 与 query/samples 一致，call_graph_data 是去掉 title 的 SVG 字符串
    assert (result["call_graph_data"], result["call_graph_all"]) == ("<svg><g/></svg>", 800)
    assert (result["type"], result["unit"]) == ("cpu", "nanoseconds")


def test_query_results_returns_empty_when_no_samples(result_apis):
    result_apis["bkdata"].return_value = {"list": []}

    assert QueryResultsResource().request(IMMEDIATE_RESULT_REQUEST) == {}


def test_query_results_rejects_samples_over_limit(result_apis, mocker):
    mocker.patch("apm_web.profile.active_collection.handlers.NORMAL_SERVICE_MAX_QUERY_SIZE", 1)

    with pytest.raises(ValueError):
        QueryResultsResource().request(IMMEDIATE_RESULT_REQUEST)

    assert sent_profile_query(result_apis["bkdata"])["api_params"]["limit"] == {"offset": 0, "rows": 2}


def test_query_results_requires_enabled_profile_datasource(result_apis):
    result_apis["profile_datasource"].objects.filter.return_value.first.return_value = None

    with pytest.raises(ValueError):
        QueryResultsResource().request(IMMEDIATE_RESULT_REQUEST)

    result_apis["bkdata"].assert_not_called()


def test_query_result_data_types_groups_single_collection_by_sample_type(result_apis):
    result_apis["bkdata"].return_value = {
        "list": [
            {"sample_type": sample_type, "count(*)": 3}
            for sample_type in ["inuse_space/bytes", "alloc_objects/count", "inuse_objects/count", "alloc_space/bytes"]
        ]
    }

    result = QueryResultDataTypesResource().request(PLANNED_DATA_TYPES_REQUEST)

    assert result == {
        "data_types": [
            {"key": "alloc_objects/count", "name": "ALLOC_OBJECTS"},
            {"key": "alloc_space/bytes", "name": "ALLOC_SPACE"},
            {"key": "inuse_objects/count", "name": "INUSE_OBJECTS"},
            {"key": "inuse_space/bytes", "name": "INUSE_SPACE"},
        ]
    }
    profile_query = sent_profile_query(result_apis["bkdata"])
    assert profile_query["api_type"] == "select_aggregate"
    api_params = profile_query["api_params"]
    assert (api_params["dimension_fields"], api_params["metric_fields"]) == ("sample_type", "count(*)")
    assert api_params["label_filter"] == {"scheduled_at": "1788411800000", "bk_host_id": "456", "task_id": "123"}
    assert "general_filters" not in api_params
    assert (api_params["start"], api_params["end"]) == (
        RESULT_STARTED_AT - RUNNING_EXECUTION_WINDOW_MS,
        RESULT_FINISHED_AT + RUNNING_EXECUTION_WINDOW_MS,
    )


def test_query_result_data_types_reuses_profiling_count_filter(result_apis):
    result_apis["bkdata"].return_value = {
        "list": [{"sample_type": "samples/count", "count(*)": 2}, {"sample_type": "cpu/nanoseconds", "count(*)": 2}]
    }

    result = QueryResultDataTypesResource().request(IMMEDIATE_DATA_TYPES_REQUEST)

    assert result == {"data_types": [{"key": "cpu/nanoseconds", "name": "CPU"}]}
    assert sent_profile_query(result_apis["bkdata"])["api_params"]["label_filter"] == {
        "scheduled_at": "1788411800000",
        "bk_host_id": "456",
    }


def test_query_result_data_types_returns_empty_when_no_samples(result_apis):
    result_apis["bkdata"].return_value = {"list": []}

    assert QueryResultDataTypesResource().request(IMMEDIATE_DATA_TYPES_REQUEST) == {"data_types": []}


def export_profile_sample(value, *root_to_leaf):
    """带齐 pprof 转换字段的 Doris 样本行"""
    return {
        "dtEventTimeStamp": str(RESULT_STARTED_AT + 4000),
        "sample_type": "cpu/nanoseconds",
        "period_type": "cpu/nanoseconds",
        "period": 10000000,
        "value": str(value),
        "stacktrace": json.dumps(
            [
                {
                    "mapping": None,
                    "address": 1,
                    "isFolded": False,
                    "lines": [
                        {
                            "line": 1,
                            "function": {
                                "name": name,
                                "systemName": name,
                                "fileName": "demo.c",
                                "startLine": 1,
                            },
                        }
                    ],
                }
                for name in reversed(root_to_leaf)
            ]
        ),
    }


def test_export_returns_gzip_pprof(result_apis):
    samples = [export_profile_sample(700, "main", "work"), export_profile_sample(100, "main")]
    result_apis["bkdata"].return_value = {"list": samples}

    response = ExportResultsResource().request(PLANNED_EXPORT_REQUEST)

    assert isinstance(response, HttpResponse)
    assert response["Content-Type"] == "application/octet-stream"
    assert response["Content-Encoding"] == "gzip"
    disposition = response["Content-Disposition"]
    assert disposition.startswith('attachment; filename="active_profiling_builtin_allocation_source-cpu/nanoseconds-')
    assert disposition.endswith('.pprof"')
    converter = DorisProfileConverter()
    converter.convert(
        {"list": samples},
        agg_interval=ProfileQueryViewSet.get_agg_interval(
            RESULT_STARTED_AT - RUNNING_EXECUTION_WINDOW_MS,
            RESULT_FINISHED_AT + RUNNING_EXECUTION_WINDOW_MS,
        ),
    )
    assert gzip.decompress(response.content) == converter.profile.SerializeToString()
    result_apis["query"].assert_not_called()
    api_params = sent_profile_query(result_apis["bkdata"])["api_params"]
    assert api_params["label_filter"] == {"scheduled_at": "1788411800000", "bk_host_id": "456", "task_id": "123"}
    assert (api_params["biz_id"], api_params["app"], api_params["service_name"]) == (
        "2",
        "active_profiling_builtin_allocation_source",
        "active_allocation",
    )
    assert (api_params["start"], api_params["end"]) == (
        RESULT_STARTED_AT - RUNNING_EXECUTION_WINDOW_MS,
        RESULT_FINISHED_AT + RUNNING_EXECUTION_WINDOW_MS,
    )
    assert api_params["limit"] == {"offset": 0, "rows": 10001}


def test_export_rejects_empty_samples(result_apis):
    result_apis["bkdata"].return_value = {"list": []}

    with pytest.raises(ValueError, match="无法导出"):
        ExportResultsResource().request(IMMEDIATE_EXPORT_REQUEST)


def test_export_rejects_samples_over_limit(result_apis, mocker):
    mocker.patch("apm_web.profile.active_collection.handlers.NORMAL_SERVICE_MAX_QUERY_SIZE", 1)

    with pytest.raises(ValueError, match="无法完整查看或导出"):
        ExportResultsResource().request(IMMEDIATE_EXPORT_REQUEST)


@pytest.mark.parametrize(
    ("resource_cls", "request_data"),
    [
        (QueryResultsResource, PLANNED_RESULT_REQUEST),
        (QueryResultDataTypesResource, PLANNED_DATA_TYPES_REQUEST),
        (ExportResultsResource, PLANNED_EXPORT_REQUEST),
    ],
)
def test_results_filter_single_process_by_pid(result_apis, resource_cls, request_data):
    result_apis["bkdata"].return_value = {"list": [export_profile_sample(700, "main", "work")]}

    resource_cls().request({**request_data, "pid": 2341})

    # 查看、采样类型与导出共用定位条件，只多一个 pid 标签，不按 comm 过滤
    assert sent_profile_query(result_apis["bkdata"])["api_params"]["label_filter"] == {
        "scheduled_at": "1788411800000",
        "bk_host_id": "456",
        "task_id": "123",
        "pid": "2341",
    }


@pytest.mark.parametrize("pid", [None, ""])
@pytest.mark.parametrize(
    ("resource_cls", "request_data"),
    [
        (QueryResultsResource, PLANNED_RESULT_REQUEST),
        (QueryResultDataTypesResource, PLANNED_DATA_TYPES_REQUEST),
        (ExportResultsResource, PLANNED_EXPORT_REQUEST),
    ],
)
def test_results_empty_pid_returns_all_processes(result_apis, resource_cls, request_data, pid):
    result_apis["bkdata"].return_value = {"list": [export_profile_sample(700, "main", "work")]}

    resource_cls().request({**request_data, "pid": pid})

    # 前端“全部进程”传 null 或空串，与不传一样不带 pid
    assert sent_profile_query(result_apis["bkdata"])["api_params"]["label_filter"] == {
        "scheduled_at": "1788411800000",
        "bk_host_id": "456",
        "task_id": "123",
    }


def test_result_query_keeps_multi_values_of_form_data_with_empty_pid():
    # 表单编码的同名多值字段，去掉空 pid 后仍要保留为列表
    request_data = {**RESULT_QUERY_REQUEST, "pid": ""}
    form_data = QueryDict(mutable=True)
    for key, value in request_data.items():
        form_data.setlist(key, value if isinstance(value, list) else [value])

    serializer = ResultQueryRequestSerializer(data=form_data)

    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["diagram_types"] == ["flamegraph", "table"]
    assert "pid" not in serializer.validated_data
    # 不改调用方传入的原对象
    assert form_data["pid"] == ""


@pytest.mark.parametrize("data", [["pid"], "pid", None])
def test_result_query_rejects_non_object_body(data):
    # 请求体不是对象时按格式错误校验失败，不因取 pid 抛异常
    assert not ResultQueryRequestSerializer(data=data).is_valid()


@pytest.fixture
def beat_plugin_status(mocker):
    mocker.patch("apm_web.profile.active_collection.resources.PREVIEW_MIN_VERSION", "2.10.0")
    mock = mocker.patch("apm_web.profile.active_collection.resources.host_queries.beat_plugin_status")
    mock.return_value = [
        {
            "bk_host_id": 456,
            "inner_ip": "127.0.0.1",
            "inner_ipv6": "",
            "bk_cloud_id": 0,
            "plugin_status": [{"name": "bkmonitorbeat", "version": "2.10.0"}],
        },
        {
            "bk_host_id": 457,
            "inner_ip": "127.0.0.2",
            "inner_ipv6": "",
            "bk_cloud_id": 0,
            "plugin_status": [{"name": "bkmonitorbeat", "version": "v3.1.2\n"}],
        },
    ]
    return mock


def test_check_plugin_version_passes_when_all_hosts_meet_min_version(beat_plugin_status):
    assert CheckPluginVersionResource().request(PLUGIN_VERSION_CHECK_REQUEST) == {
        "is_valid": True,
        "plugin_version": {"bkmonitorbeat": "2.10.0"},
        "invalid_host": {},
    }
    beat_plugin_status.assert_called_once_with(bk_biz_ids=[2], bk_host_ids=[456, 457])


@pytest.mark.parametrize(
    "plugin_status",
    [
        [{"name": "bkmonitorbeat", "version": "2.9.9"}],
        # 未安装 bkmonitorbeat
        [{"name": "bkunifylogbeat", "version": "7.7.2"}],
        [],
        # 版本号为空或无法比较
        [{"name": "bkmonitorbeat", "version": ""}],
        [{"name": "bkmonitorbeat", "version": "unknown"}],
    ],
)
def test_check_plugin_version_reports_hosts_below_min_version(beat_plugin_status, plugin_status):
    beat_plugin_status.return_value[1]["plugin_status"] = plugin_status

    result = CheckPluginVersionResource().request(PLUGIN_VERSION_CHECK_REQUEST)

    assert result["is_valid"] is False
    assert result["plugin_version"] == {"bkmonitorbeat": "2.10.0"}
    assert dict(result["invalid_host"]) == {"bkmonitorbeat": [("127.0.0.2", 0)]}


def test_check_plugin_version_falls_back_to_ipv6_for_hosts_without_ipv4(beat_plugin_status):
    beat_plugin_status.return_value[0].update(
        {"inner_ip": "", "inner_ipv6": "fe80::1", "bk_cloud_id": 3, "plugin_status": []}
    )

    result = CheckPluginVersionResource().request(PLUGIN_VERSION_CHECK_REQUEST)

    assert dict(result["invalid_host"]) == {"bkmonitorbeat": [("fe80::1", 3)]}


def test_check_plugin_version_skips_hosts_unknown_to_nodeman(beat_plugin_status):
    beat_plugin_status.return_value = []

    assert CheckPluginVersionResource().request(PLUGIN_VERSION_CHECK_REQUEST)["is_valid"] is True


def test_every_collection_method_declares_min_version():
    assert set(COLLECTION_MIN_VERSIONS) == set(COLLECTION_TYPES_BY_METHOD)


def test_check_plugin_version_before_submit_uses_min_version_of_collection_method(nodeman):
    nodeman.versions = {456: "2.9.5", 457: "2.10.0"}
    nodeman.policies = [{"id": 7, "name": "beat-policy", "enable": True}]
    nodeman.policy_hosts = {7: [456, 457]}

    # 同一批主机满足 golang 的最低版本，但不满足 perf 的
    golang = CheckPluginVersionResource().request({**PLUGIN_VERSION_CHECK_REQUEST, "collection_method": "golang"})
    assert golang == {
        "is_valid": True,
        "plugin_version": {"bkmonitorbeat": "2.9.0"},
        "invalid_host": {},
        "manual_upgrade_hosts": [],
    }

    perf = CheckPluginVersionResource().request({**PLUGIN_VERSION_CHECK_REQUEST, "collection_method": "perf"})
    assert perf == {
        "is_valid": False,
        "plugin_version": {"bkmonitorbeat": "2.10.0"},
        "invalid_host": {"bkmonitorbeat": [("127.0.0.1", 0)]},
        "manual_upgrade_hosts": [
            {"bk_host_id": 456, "ip": "127.0.0.1", "bk_cloud_id": 0, "version": "2.9.5", "policy_name": "beat-policy"}
        ],
    }


def test_check_plugin_version_before_submit_hides_hosts_to_be_upgraded_automatically(nodeman):
    # 停用的策略不会管控主机，节点管理允许一次性升级
    nodeman.versions = {456: "", 457: "2.9.9"}
    nodeman.policies = [{"id": 7, "name": "disabled-policy", "enable": False}]
    nodeman.policy_hosts = {7: [456, 457]}

    result = CheckPluginVersionResource().request({**PLUGIN_VERSION_CHECK_REQUEST, "collection_method": "perf"})

    assert (result["is_valid"], result["manual_upgrade_hosts"]) == (True, [])
    assert nodeman.search_policy.call_args.kwargs["bk_biz_ids"] == [2]
    assert nodeman.search_policy.call_args.kwargs["conditions"] == [{"key": "plugin_name", "value": "bkmonitorbeat"}]


def mock_plan(mocker, **overrides):
    """后台按 ID 返回的计划，默认启用中，目标主机为 456、457"""
    plan = {
        **TASK_SUBMIT_REQUEST,
        "task_id": 1,
        "task_status": "enabled",
        "target_config": {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 456}, {"bk_host_id": 457}]},
        **overrides,
    }
    return mocker.patch(
        "core.drf_resource.api.apm_api.list_active_profiling_tasks", return_value={"data": [plan], "total": 1}
    )


def submit_task(mocker, nodes=(456, 457), resource_cls=SubmitTaskResource, **overrides):
    """提交或编辑采集，返回转发给后台的参数"""
    api_name = "edit_active_profiling_task" if resource_cls is EditTaskResource else "submit_active_profiling_task"
    backend_api = mocker.patch(f"core.drf_resource.api.apm_api.{api_name}")
    target_config = {"node_type": "INSTANCE", "nodes": [{"bk_host_id": bk_host_id} for bk_host_id in nodes]}
    try:
        resource_cls().request({**TASK_SUBMIT_REQUEST, "target_config": target_config, **overrides})
    except ValueError:
        backend_api.assert_not_called()
        raise
    return backend_api.call_args.kwargs


@pytest.mark.parametrize(("resource_cls", "overrides"), [(SubmitTaskResource, {}), (EditTaskResource, {"task_id": 1})])
def test_submit_and_edit_pass_low_version_hosts_to_backend(mocker, nodeman, resource_cls, overrides):
    nodeman.versions = {456: "2.9.9", 457: "2.10.0"}
    mock_plan(mocker)

    params = submit_task(mocker, resource_cls=resource_cls, **overrides)

    assert params["upgrade_host_ids"] == [456]


def test_edit_disabled_plan_neither_checks_nor_upgrades(mocker, nodeman):
    # 停用中的计划不会采集：不升级，主机被策略管控时也能保存
    nodeman.versions = {456: "2.9.9", 457: "2.9.9"}
    nodeman.policies = [{"id": 7, "name": "beat-policy", "enable": True}]
    nodeman.policy_hosts = {7: [456, 457]}
    mock_plan(mocker, task_status="disabled")

    assert "upgrade_host_ids" not in submit_task(mocker, resource_cls=EditTaskResource, task_id=1)
    nodeman.search_hosts.assert_not_called()


def test_enable_plan_checks_current_config_and_passes_low_version_hosts(mocker, nodeman):
    # 两台都低于 perf 的最低版本，只有 456 低于 golang 的，按计划自己的采集方式校验
    nodeman.versions = {456: "2.8.0", 457: "2.9.5"}
    query_plan = mock_plan(mocker, task_status="disabled", collection_method="golang")
    backend_api = mocker.patch("core.drf_resource.api.apm_api.switch_active_profiling_task")

    SwitchTaskResource().request({"bk_biz_id": 2, "task_id": 1, "enabled": True})

    assert query_plan.call_args.kwargs == {"bk_biz_id": 2, "task_id": 1, "page": 1, "page_size": 1}
    assert backend_api.call_args.kwargs == {"bk_biz_id": 2, "task_id": 1, "enabled": True, "upgrade_host_ids": [456]}


def test_enable_plan_rejects_hosts_controlled_by_deploy_policy(mocker, nodeman):
    nodeman.versions = {456: "2.9.9"}
    nodeman.policies = [{"id": 7, "name": "beat-policy", "enable": True}]
    nodeman.policy_hosts = {7: [456]}
    mock_plan(mocker, task_status="disabled")
    backend_api = mocker.patch("core.drf_resource.api.apm_api.switch_active_profiling_task")

    with pytest.raises(ValueError, match="由节点管理部署策略「beat-policy」管控"):
        SwitchTaskResource().request({"bk_biz_id": 2, "task_id": 1, "enabled": True})

    backend_api.assert_not_called()


def test_disable_plan_never_checks_version(mocker, nodeman):
    query_plan = mock_plan(mocker)
    backend_api = mocker.patch("core.drf_resource.api.apm_api.switch_active_profiling_task")

    SwitchTaskResource().request({"bk_biz_id": 2, "task_id": 1, "enabled": False})

    query_plan.assert_not_called()
    nodeman.search_hosts.assert_not_called()
    assert backend_api.call_args.kwargs == {"bk_biz_id": 2, "task_id": 1, "enabled": False}


def test_enable_ignores_other_plan_returned_by_old_backend(mocker, nodeman):
    # 滚动升级时旧版本后台不识别 task_id，返回的是最近更新的计划，不能拿它的主机去升级
    nodeman.versions = {456: "2.9.9"}
    mock_plan(mocker, task_id=99)
    backend_api = mocker.patch("core.drf_resource.api.apm_api.switch_active_profiling_task")

    SwitchTaskResource().request({"bk_biz_id": 2, "task_id": 1, "enabled": True})

    assert "upgrade_host_ids" not in backend_api.call_args.kwargs


def test_submit_never_upgrades_hosts_of_other_biz(mocker, nodeman):
    # 升级以管理员身份执行，其他业务的主机不能因为被填进目标主机就被升级
    nodeman.versions = {456: "2.9.9", 457: "2.9.9"}
    nodeman.other_biz_hosts = {457}

    assert submit_task(mocker)["upgrade_host_ids"] == [456]


def test_submit_omits_upgrade_hosts_when_all_versions_satisfied(mocker, nodeman):
    # 达到最低版本但低于下发版本的主机不升级；节点管理查不到的主机（457）不参与校验
    nodeman.versions = {456: "2.10.0"}

    assert "upgrade_host_ids" not in submit_task(mocker)
    nodeman.search_policy.assert_not_called()


def test_submit_rejects_hosts_controlled_by_deploy_policy(mocker, nodeman):
    nodeman.versions = {456: "2.9.9", 457: "2.9.8"}
    nodeman.policies = [{"id": 7, "name": "beat-policy", "enable": True}]
    nodeman.policy_hosts = {7: [456]}

    with pytest.raises(ValueError) as error:
        submit_task(mocker)

    # 只列出要手动升级的主机，457 可以自动升级
    assert str(error.value) == (
        "以下主机的 bkmonitorbeat 低于该采集方式要求的版本 2.10.0，且无法自动升级，请手动升级后重试："
        "127.0.0.1（当前版本 2.9.9，由节点管理部署策略「beat-policy」管控）"
    )


@pytest.mark.parametrize("plugin_version", ["latest", "2.9.9"])
def test_submit_rejects_low_hosts_when_target_version_cannot_satisfy(mocker, nodeman, plugin_version):
    mocker.patch(
        "apm_web.profile.active_collection.handlers.settings",
        SimpleNamespace(ENABLE_NODEMAN_V3=False, ACTIVE_PROFILING_PLUGIN_VERSION=plugin_version),
    )
    nodeman.versions = {456: "", 457: "2.10.0"}

    with pytest.raises(ValueError, match="127.0.0.1（当前版本 未知）$"):
        submit_task(mocker)


def test_submit_treats_hosts_as_upgradable_when_policy_query_fails(mocker, nodeman):
    # 节点管理会忽略被策略管控主机的升级，后台按升级结果给出原因
    nodeman.versions = {456: "2.9.9"}
    nodeman.search_policy.side_effect = RuntimeError("nodeman error")

    assert submit_task(mocker)["upgrade_host_ids"] == [456]


def test_submit_is_not_blocked_by_nodeman_failure(mocker, nodeman):
    nodeman.search_hosts.side_effect = RuntimeError("nodeman error")

    assert "upgrade_host_ids" not in submit_task(mocker)


def test_submit_skips_version_check_when_nodeman_v3_enabled(mocker, nodeman):
    mocker.patch(
        "apm_web.profile.active_collection.handlers.settings",
        SimpleNamespace(ENABLE_NODEMAN_V3=True, ACTIVE_PROFILING_PLUGIN_VERSION="3.0.0"),
    )
    nodeman.versions = {456: "2.9.9"}

    assert "upgrade_host_ids" not in submit_task(mocker)
    nodeman.search_hosts.assert_not_called()


def test_check_plugin_version_failure_is_not_traced_as_request_error(mocker, beat_plugin_status):
    """Trace 响应钩子把返回值里的 result 当作请求成败，版本不满足属于正常结果，不能让 Span 记成异常"""
    beat_plugin_status.return_value[1]["plugin_status"] = []
    data = CheckPluginVersionResource().request(PLUGIN_VERSION_CHECK_REQUEST)
    span = mocker.Mock()

    response_hook(span, SimpleNamespace(user=None), SimpleNamespace(data=data))

    span.set_status.assert_called_once()
    assert span.set_status.call_args.args[0].status_code == StatusCode.OK
    span.record_exception.assert_not_called()


@pytest.mark.parametrize(
    "viewset_cls",
    [
        ActiveProfilingMetaConfigViewSet,
        EnableViewSet,
        ProcessesViewSet,
        TasksViewSet,
        HostsViewSet,
        ExecutionsListViewSet,
        TopKViewSet,
        ExecutionsViewSet,
        ResultsViewSet,
    ],
)
def test_viewsets_require_business_permission(viewset_cls):
    viewset = viewset_cls()
    viewset.request = APIRequestFactory().get("/")
    viewset.action = "list"

    assert [type(permission) for permission in viewset.get_permissions()] == [ViewBusinessPermission]


def test_active_collection_routes_are_registered():
    assert reverse("apm_web:active_profiling_meta_config-list") == (
        "/apm/profile_api/active_collection/active_profiling_meta_config/"
    )
    assert reverse("apm_web:enable-list") == "/apm/profile_api/active_collection/enable/"
    assert reverse("apm_web:tasks-list") == "/apm/profile_api/active_collection/tasks/"
    assert reverse("apm_web:tasks-edit") == "/apm/profile_api/active_collection/tasks/edit/"
    assert reverse("apm_web:tasks-delete") == "/apm/profile_api/active_collection/tasks/delete/"
    assert reverse("apm_web:tasks-switch") == "/apm/profile_api/active_collection/tasks/switch/"
    assert reverse("apm_web:processes-preview") == "/apm/profile_api/active_collection/processes/preview/"
    assert reverse("apm_web:hosts-query") == "/apm/profile_api/active_collection/hosts/query/"
    assert reverse("apm_web:hosts-check-plugin-version") == (
        "/apm/profile_api/active_collection/hosts/check_plugin_version/"
    )
    assert reverse("apm_web:executions_list-list") == "/apm/profile_api/active_collection/executions/list/"
    assert reverse("apm_web:topk-list") == "/apm/profile_api/active_collection/topk/"
    assert reverse("apm_web:executions-detail") == "/apm/profile_api/active_collection/executions/detail/"
    assert reverse("apm_web:executions-cancel") == "/apm/profile_api/active_collection/executions/cancel/"
    assert reverse("apm_web:executions-rename") == "/apm/profile_api/active_collection/executions/rename/"
    assert reverse("apm_web:results-query") == "/apm/profile_api/active_collection/results/query/"
    assert reverse("apm_web:results-data-types") == "/apm/profile_api/active_collection/results/data_types/"
    assert reverse("apm_web:results-export") == "/apm/profile_api/active_collection/results/export/"


@pytest.mark.parametrize(
    ("serializer_cls", "params"),
    [
        (EnableRequestSerializer, {"bk_biz_id": 2}),
        (ProcessPreviewRequestSerializer, PROCESS_PREVIEW_REQUEST),
        (PluginVersionCheckRequestSerializer, PLUGIN_VERSION_CHECK_REQUEST),
        (
            ProcessPreviewRequestSerializer,
            {
                **PROCESS_PREVIEW_REQUEST,
                "process_selector": {"type": "pid_file", "config": {"pid_path": "/var/run/demo.pid"}},
            },
        ),
        (
            ProcessPreviewRequestSerializer,
            {
                **PROCESS_PREVIEW_REQUEST,
                "process_selector": {"type": "pid", "config": {"pids": "2341"}},
            },
        ),
        (TaskSubmitRequestSerializer, TASK_SUBMIT_REQUEST),
        (
            TaskSubmitRequestSerializer,
            {
                **TASK_SUBMIT_REQUEST,
                "process_selector": {"type": "pid", "config": {"pids": " 2341; 2342;"}},
            },
        ),
        (TaskSubmitRequestSerializer, {**TASK_SUBMIT_REQUEST, "process_selector": DYNAMIC_COMMAND_SELECTOR}),
        (TaskSubmitRequestSerializer, {**TASK_SUBMIT_REQUEST, "process_selector": STATIC_COMMAND_SELECTOR}),
        (
            TaskSubmitRequestSerializer,
            {
                **TASK_SUBMIT_REQUEST,
                "process_selector": {"type": "pid_file", "config": {"pid_path": "/var/run/a.pid; /var/run/b.pid"}},
            },
        ),
        (TaskSubmitRequestSerializer, GOLANG_TASK_SUBMIT_REQUEST),
        # Golang 带空的 process_selector 按未传处理
        (TaskSubmitRequestSerializer, {**GOLANG_TASK_SUBMIT_REQUEST, "process_selector": {}}),
        (TaskSubmitRequestSerializer, {**GOLANG_TASK_SUBMIT_REQUEST, "process_selector": None}),
        (
            TaskEditRequestSerializer,
            {
                **GOLANG_TASK_SUBMIT_REQUEST,
                "schedule": TASK_SUBMIT_REQUEST["schedule"],
                "process_selector": {},
                "task_id": 123,
            },
        ),
        (PlannedTaskSubmitRequestSerializer, TASK_SUBMIT_REQUEST),
        (TaskEditRequestSerializer, {**TASK_SUBMIT_REQUEST, "task_id": 123}),
        (EventListRequestSerializer, EVENT_LIST_REQUEST),
        (TopKRequestSerializer, TOPK_REQUEST),
        (TopKRequestSerializer, {**TOPK_REQUEST, "field": "process_names", "limit": 5}),
        (TopKRequestSerializer, {**TOPK_REQUEST, "field": "process_pids"}),
        (TopKRequestSerializer, {**TOPK_REQUEST, "keyword": "java"}),
        (TopKRequestSerializer, {**TOPK_REQUEST, "keyword": ""}),
        (ExecutionRenameRequestSerializer, RENAME_REQUEST),
        (
            ExecutionRenameRequestSerializer,
            {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": 1788310800000, "task_name": "adhoc"},
        ),
        (EventListRequestSerializer, with_filters(task_id=123)),
        (ExecutionDetailRequestSerializer, EXECUTION_DETAIL_REQUEST),
        (
            ExecutionDetailRequestSerializer,
            {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": 1788310800000},
        ),
        (ExecutionCancelRequestSerializer, CANCEL_REQUEST),
        (
            ExecutionCancelRequestSerializer,
            {
                "bk_biz_id": 2,
                "schedule_type": "immediate",
                "scheduled_at": 1788310800000,
                "hosts": [{"bk_host_id": 456, "ip": "127.0.0.1"}],
            },
        ),
        (ResultQueryRequestSerializer, RESULT_QUERY_REQUEST),
        (ResultQueryRequestSerializer, {**PLANNED_RESULT_REQUEST, "data_type": "inuse_space/bytes"}),
        (ResultExportRequestSerializer, PLANNED_EXPORT_REQUEST),
        (ResultExportRequestSerializer, IMMEDIATE_EXPORT_REQUEST),
        (ResultDataTypesRequestSerializer, PLANNED_DATA_TYPES_REQUEST),
        (ResultDataTypesRequestSerializer, IMMEDIATE_DATA_TYPES_REQUEST),
        (ResultQueryRequestSerializer, {**IMMEDIATE_RESULT_REQUEST, "pid": 2341}),
        (ResultExportRequestSerializer, {**PLANNED_EXPORT_REQUEST, "pid": 2341}),
        (ResultDataTypesRequestSerializer, {**PLANNED_DATA_TYPES_REQUEST, "pid": 2341}),
    ],
)
def test_request_serializers_accept_doc_payload(serializer_cls, params):
    serializer = serializer_cls(data=params)
    assert serializer.is_valid(), serializer.errors


@pytest.mark.parametrize(
    ("serializer_cls", "params"),
    [
        (
            ProcessPreviewRequestSerializer,
            {**PROCESS_PREVIEW_REQUEST, "process_selector": {"type": "pid", "config": {"pids": " ; "}}},
        ),
        # pid 是分号分隔的字符串，不接受列表、逐主机结构、非正整数与全角数字
        (
            ProcessPreviewRequestSerializer,
            {**PROCESS_PREVIEW_REQUEST, "process_selector": {"type": "pid", "config": {"pids": [2341]}}},
        ),
        (
            TaskSubmitRequestSerializer,
            {
                **TASK_SUBMIT_REQUEST,
                "process_selector": {"type": "pid", "config": {"host_pids": [{"bk_host_id": 456, "pid": 2341}]}},
            },
        ),
        (
            TaskSubmitRequestSerializer,
            {**TASK_SUBMIT_REQUEST, "process_selector": {"type": "pid", "config": {"pids": "2341;0"}}},
        ),
        (
            TaskSubmitRequestSerializer,
            {**TASK_SUBMIT_REQUEST, "process_selector": {"type": "pid", "config": {"pids": "2341;abc"}}},
        ),
        (
            TaskSubmitRequestSerializer,
            {**TASK_SUBMIT_REQUEST, "process_selector": {"type": "pid", "config": {"pids": "２３４１"}}},
        ),
        (
            TaskSubmitRequestSerializer,
            {**TASK_SUBMIT_REQUEST, "resource_guard_config": {"auto_stop_on_resource_pressure": True}},
        ),
        (
            TaskSubmitRequestSerializer,
            {**TASK_SUBMIT_REQUEST, "collection_type": "go_cpu"},
        ),
        (
            TaskSubmitRequestSerializer,
            {**TASK_SUBMIT_REQUEST, "collection_method": "java", "collection_type": "java_cpu"},
        ),
        (
            TaskSubmitRequestSerializer,
            {k: v for k, v in TASK_SUBMIT_REQUEST.items() if k != "process_selector"},
        ),
        # Perf 传空对象仍视为缺少 process_selector
        (TaskSubmitRequestSerializer, {**TASK_SUBMIT_REQUEST, "process_selector": {}}),
        (
            TaskSubmitRequestSerializer,
            {
                **GOLANG_TASK_SUBMIT_REQUEST,
                "process_selector": TASK_SUBMIT_REQUEST["process_selector"],
            },
        ),
        (
            TaskSubmitRequestSerializer,
            {
                **TASK_SUBMIT_REQUEST,
                "collection_method": "perf",
                "collection_type": "native_cpu",
                "collector_config": {"duration_sec": 30},
            },
        ),
        (PlannedTaskSubmitRequestSerializer, GOLANG_TASK_SUBMIT_REQUEST),
        (
            TaskEditRequestSerializer,
            {**GOLANG_TASK_SUBMIT_REQUEST, "task_id": 123},
        ),
        (
            ExecutionDetailRequestSerializer,
            {**EXECUTION_DETAIL_REQUEST, "schedule_type": "immediate"},
        ),
        (
            ExecutionDetailRequestSerializer,
            {"bk_biz_id": 2, "schedule_type": "cron", "scheduled_at": 1788310800000},
        ),
        (ExecutionCancelRequestSerializer, {**CANCEL_REQUEST, "hosts": []}),
        (ExecutionCancelRequestSerializer, {**CANCEL_REQUEST, "schedule_type": "immediate"}),
        (ResultQueryRequestSerializer, {**RESULT_QUERY_REQUEST, "diagram_types": []}),
        (ResultQueryRequestSerializer, {**RESULT_QUERY_REQUEST, "diagram_types": ["tendency"]}),
        (ResultQueryRequestSerializer, {**RESULT_QUERY_REQUEST, "finished_at": None}),
        (ResultQueryRequestSerializer, {**RESULT_QUERY_REQUEST, "finished_at": RESULT_QUERY_REQUEST["started_at"] - 1}),
        # 查看仍要求 diagram_types，导出不需要
        (ResultQueryRequestSerializer, PLANNED_EXPORT_REQUEST),
        (ResultExportRequestSerializer, {**PLANNED_EXPORT_REQUEST, "finished_at": RESULT_STARTED_AT - 1}),
        # 查看与导出都要求前端按 results/data_types 的返回指定 data_type
        (ResultQueryRequestSerializer, {**PLANNED_DATA_TYPES_REQUEST, "diagram_types": ["table"]}),
        (ResultExportRequestSerializer, PLANNED_DATA_TYPES_REQUEST),
        (ResultDataTypesRequestSerializer, {**PLANNED_DATA_TYPES_REQUEST, "finished_at": RESULT_STARTED_AT - 1}),
        # pid 只接受单个正整数
        (ResultQueryRequestSerializer, {**PLANNED_RESULT_REQUEST, "pid": 0}),
        (ResultQueryRequestSerializer, {**PLANNED_RESULT_REQUEST, "pid": [2341]}),
        (ResultExportRequestSerializer, {**PLANNED_EXPORT_REQUEST, "pid": "abc"}),
        (
            ExecutionCancelRequestSerializer,
            {
                "bk_biz_id": 2,
                "schedule_type": "cron",
                "scheduled_at": 1788310800000,
                "hosts": [{"bk_host_id": 456, "ip": "127.0.0.1"}],
            },
        ),
    ],
)
def test_request_serializers_reject_invalid_nested_config(serializer_cls, params):
    assert not serializer_cls(data=params).is_valid()


@pytest.mark.parametrize(
    ("serializer_cls", "params"),
    [
        (TaskListRequestSerializer, {"bk_biz_id": 2, "page": 0}),
        (EventListRequestSerializer, {**EVENT_LIST_REQUEST, "start_time": 2, "end_time": 1}),
        (EventListRequestSerializer, {**EVENT_LIST_REQUEST, "offset": -1}),
        (EventListRequestSerializer, {**EVENT_LIST_REQUEST, "limit": 0}),
        # 状态是固定枚举，不提供候选值
        (TopKRequestSerializer, {**TOPK_REQUEST, "field": "status"}),
        (TopKRequestSerializer, {**TOPK_REQUEST, "limit": 0}),
        (TopKRequestSerializer, {**TOPK_REQUEST, "start_time": 2, "end_time": 1}),
        (
            TaskSubmitRequestSerializer,
            {
                **TASK_SUBMIT_REQUEST,
                "collector_config": {**TASK_SUBMIT_REQUEST["collector_config"], "duration_sec": 0},
            },
        ),
        (
            TaskSubmitRequestSerializer,
            {
                **TASK_SUBMIT_REQUEST,
                "collector_config": {**TASK_SUBMIT_REQUEST["collector_config"], "duration_sec": 301},
            },
        ),
        (
            TaskSubmitRequestSerializer,
            {
                **TASK_SUBMIT_REQUEST,
                "process_selector": {
                    "type": "command",
                    "config": {**STATIC_COMMAND_SELECTOR["config"], "host_pids": [{"bk_host_id": 999, "pid": 2341}]},
                },
            },
        ),
        # 动态采集与 host_pids 互斥：开启时不能传，关闭时必须传
        (
            TaskSubmitRequestSerializer,
            {
                **TASK_SUBMIT_REQUEST,
                "process_selector": {
                    "type": "command",
                    "config": {
                        **DYNAMIC_COMMAND_SELECTOR["config"],
                        "host_pids": [{"bk_host_id": 456, "pid": 2341}],
                    },
                },
            },
        ),
        (
            TaskSubmitRequestSerializer,
            {
                **TASK_SUBMIT_REQUEST,
                "process_selector": {
                    "type": "command",
                    "config": {**DYNAMIC_COMMAND_SELECTOR["config"], "enable_dynamic_collection": False},
                },
            },
        ),
        (
            TaskSubmitRequestSerializer,
            {
                **TASK_SUBMIT_REQUEST,
                "process_selector": {
                    "type": "command",
                    "config": {
                        k: v for k, v in DYNAMIC_COMMAND_SELECTOR["config"].items() if k != "enable_dynamic_collection"
                    },
                },
            },
        ),
        (
            TaskSubmitRequestSerializer,
            {
                **TASK_SUBMIT_REQUEST,
                "process_selector": {"type": "pid_file", "config": {"pid_path": " ; "}},
            },
        ),
        (
            TaskSubmitRequestSerializer,
            {
                **GOLANG_TASK_SUBMIT_REQUEST,
                "collector_config": {"ip_address": "127.0.0.1", "port": 0, "duration_sec": 30},
            },
        ),
        (
            TaskSubmitRequestSerializer,
            {
                **TASK_SUBMIT_REQUEST,
                "collection_method": "perf",
                "collection_type": "native_cpu",
                "collector_config": {"duration_sec": 30, "frequency_hz": 0, "stack_unwind": "fp"},
            },
        ),
        (
            TaskSubmitRequestSerializer,
            {**TASK_SUBMIT_REQUEST, "schedule": {**TASK_SUBMIT_REQUEST["schedule"], "timezone": "Mars/Olympus"}},
        ),
        (EventListRequestSerializer, {**EVENT_LIST_REQUEST, "source": "kafka"}),
        (ExecutionRenameRequestSerializer, {**RENAME_REQUEST, "task_name": ""}),
        (ExecutionRenameRequestSerializer, {**RENAME_REQUEST, "task_name": "a" * 129}),
        # 计划执行必须带 task_id 定位
        (ExecutionRenameRequestSerializer, {key: value for key, value in RENAME_REQUEST.items() if key != "task_id"}),
        (EventListRequestSerializer, with_filters(task_id=0)),
    ],
)
def test_request_serializers_reject_invalid_boundaries(serializer_cls, params):
    assert not serializer_cls(data=params).is_valid()


def test_task_submit_accepts_max_duration():
    serializer = TaskSubmitRequestSerializer(
        data={
            **TASK_SUBMIT_REQUEST,
            "collector_config": {**TASK_SUBMIT_REQUEST["collector_config"], "duration_sec": 300},
        }
    )

    assert serializer.is_valid(), serializer.errors


MAX_TEXT = PROCESS_SELECTOR_MAX_TEXT_LENGTH


def command_selector(**config):
    return {"type": "command", "config": {**DYNAMIC_COMMAND_SELECTOR["config"], **config}}


def pid_file_selector(pid_paths):
    return {"type": "pid_file", "config": {"pid_path": ";".join(pid_paths)}}


def pid_selector(pids):
    return {"type": "pid", "config": {"pids": ";".join(str(pid) for pid in pids)}}


def static_command_selector(count):
    return command_selector(
        enable_dynamic_collection=False, host_pids=[{"bk_host_id": 456, "pid": pid} for pid in range(1, count + 1)]
    )


@pytest.mark.parametrize(
    ("process_selector", "valid"),
    [
        (command_selector(match_pattern="a" * MAX_TEXT, exclude_pattern="b" * MAX_TEXT), True),
        (command_selector(match_pattern="a" * (MAX_TEXT + 1)), False),
        (command_selector(exclude_pattern="b" * (MAX_TEXT + 1)), False),
        (pid_file_selector(["/" + "a" * (MAX_TEXT - 1)]), True),
        (pid_file_selector(["/" + "a" * MAX_TEXT]), False),
        (pid_file_selector([f"/{index}" for index in range(PROCESS_SELECTOR_MAX_PID_PATHS)]), True),
        (pid_file_selector([f"/{index}" for index in range(PROCESS_SELECTOR_MAX_PID_PATHS + 1)]), False),
        # 整串不超过 4096 个字符，分号也计入
        (pid_file_selector(["/" + "a" * 1022] * 4), True),
        (pid_file_selector(["/" + "a" * 1023] * 4), False),
        (pid_selector(list(range(1, PROCESS_SELECTOR_MAX_PIDS + 1))), True),
        (pid_selector(list(range(1, PROCESS_SELECTOR_MAX_PIDS + 2))), False),
        (static_command_selector(PROCESS_SELECTOR_MAX_HOST_PIDS), True),
        (static_command_selector(PROCESS_SELECTOR_MAX_HOST_PIDS + 1), False),
    ],
)
def test_task_submit_bounds_process_selector_size(process_selector, valid):
    """选择器会进入每条 Event 的配置快照，大小受采集端 event.content 上限约束"""
    serializer = TaskSubmitRequestSerializer(data={**TASK_SUBMIT_REQUEST, "process_selector": process_selector})

    assert serializer.is_valid() is valid, serializer.errors


def test_preview_bounds_pid_count():
    serializer = ProcessPreviewRequestSerializer(
        data={
            **PROCESS_PREVIEW_REQUEST,
            "process_selector": pid_selector(list(range(1, PROCESS_SELECTOR_MAX_PIDS + 2))),
        }
    )

    assert not serializer.is_valid()


@pytest.mark.parametrize(
    "process_selector",
    [
        STATIC_COMMAND_SELECTOR,
        {"type": "pid", "config": {"pids": "2341"}},
        {"type": "pid_file", "config": {"pid_path": "/var/run/demo.pid"}},
    ],
)
def test_task_submit_keeps_all_target_hosts(process_selector):
    """选择器下发到用户选择的全部主机，没有勾选进程的主机也照常下发"""
    serializer = TaskSubmitRequestSerializer(
        data={**TASK_SUBMIT_REQUEST, "target_config": TWO_HOSTS_TARGET_CONFIG, "process_selector": process_selector}
    )

    assert serializer.is_valid(), serializer.errors
    assert serializer.validated_data["target_config"]["nodes"] == TWO_HOSTS_TARGET_CONFIG["nodes"]


@pytest.mark.parametrize(
    "cron_expression",
    [
        "not cron",
        "0 0 * *",
        "0 0 * * * *",
        "0 25 * * *",
        "0 0 * * 7",
    ],
)
def test_task_submit_rejects_invalid_cron_expression(cron_expression):
    serializer = TaskSubmitRequestSerializer(
        data={
            **TASK_SUBMIT_REQUEST,
            "schedule": {**TASK_SUBMIT_REQUEST["schedule"], "cron_expression": cron_expression},
        }
    )

    assert not serializer.is_valid()


@pytest.mark.parametrize(
    ("resource_cls", "api_name", "request_data", "backend_result", "expected"),
    [
        (
            ListTasksResource,
            "list_active_profiling_tasks",
            {"bk_biz_id": 2, "page": 1, "page_size": 20},
            {"data": [], "page": 1, "page_size": 20, "total": 0},
            {"columns": TASK_LIST_COLUMNS, "data": [], "page": 1, "page_size": 20, "total": 0},
        ),
        (
            QueryHostsResource,
            "query_active_profiling_hosts",
            with_filters(status=["unknown"]),
            {"data": [{"bk_host_id": 456}], "total": 21},
            {"columns": HOST_QUERY_COLUMNS, "data": [{"bk_host_id": 456}], "total": 21},
        ),
        (
            ListExecutionsResource,
            "list_active_profiling_executions",
            EVENT_LIST_REQUEST,
            # 总行数未知（ES 读到查询上限）时原样透出 None
            {"data": [{"task_name": "native-cpu"}], "total": None},
            {"task_columns": EXECUTION_LIST_TASK_COLUMNS, "data": [{"task_name": "native-cpu"}], "total": None},
        ),
        # API 模块还没升级时两个列表返回的是行列表，按总行数未知处理
        (
            QueryHostsResource,
            "query_active_profiling_hosts",
            EVENT_LIST_REQUEST,
            [{"bk_host_id": 456}],
            {"columns": HOST_QUERY_COLUMNS, "data": [{"bk_host_id": 456}], "total": None},
        ),
        (
            ListExecutionsResource,
            "list_active_profiling_executions",
            EVENT_LIST_REQUEST,
            [],
            {"task_columns": EXECUTION_LIST_TASK_COLUMNS, "data": [], "total": None},
        ),
        (
            QueryTopKResource,
            "query_active_profiling_top_k",
            {"bk_biz_id": 2, "start_time": 1, "end_time": 2, "field": "target", "keyword": "127"},
            [{"value": "127.0.0.1", "alias": "127.0.0.1", "count": 1}],
            [{"value": "127.0.0.1", "alias": "127.0.0.1", "count": 1}],
        ),
        (
            ExecutionDetailResource,
            "query_active_profiling_execution_detail",
            EXECUTION_DETAIL_REQUEST,
            {"task_id": 123, "hosts": []},
            {"host_columns": EXECUTION_DETAIL_HOST_COLUMNS, "task_id": 123, "hosts": []},
        ),
    ],
)
def test_backend_queries_forward_request_and_add_columns(
    mocker, resource_cls, api_name, request_data, backend_result, expected
):
    backend_api = mocker.patch(f"core.drf_resource.api.apm_api.{api_name}", return_value=backend_result)

    assert resource_cls().request(request_data) == expected

    # 参数原样转给后台
    sent = backend_api.call_args.kwargs
    assert {key: sent[key] for key in request_data} == request_data


@pytest.mark.parametrize(
    ("resource_cls", "api_name", "request_data"),
    [
        (QueryHostsResource, "query_active_profiling_hosts", EVENT_LIST_REQUEST),
        (ListExecutionsResource, "list_active_profiling_executions", EVENT_LIST_REQUEST),
        (QueryTopKResource, "query_active_profiling_top_k", TOPK_REQUEST),
        (ExecutionDetailResource, "query_active_profiling_execution_detail", EXECUTION_DETAIL_REQUEST),
    ],
)
@pytest.mark.parametrize(("source", "expected_source"), [(None, "mysql"), ("mysql", "mysql"), ("es", "es")])
def test_backend_queries_forward_query_source(mocker, resource_cls, api_name, request_data, source, expected_source):
    backend_api = mocker.patch(f"core.drf_resource.api.apm_api.{api_name}", return_value={"data": [], "total": 0})
    if source:
        request_data = {**request_data, "source": source}

    resource_cls().request(request_data)

    assert backend_api.call_args.kwargs["source"] == expected_source


@pytest.mark.parametrize(
    ("resource_cls", "api_name", "request_data"),
    [
        (EditTaskResource, "edit_active_profiling_task", {**TASK_SUBMIT_REQUEST, "task_id": 123}),
        (DeleteTaskResource, "delete_active_profiling_task", {"bk_biz_id": 2, "task_id": 123}),
        (SwitchTaskResource, "switch_active_profiling_task", {"bk_biz_id": 2, "task_id": 123, "enabled": False}),
        (
            CancelExecutionResource,
            "cancel_active_profiling_execution",
            {**EXECUTION_DETAIL_REQUEST, "hosts": [{"bk_host_id": 456, "ip": "127.0.0.1"}]},
        ),
        (RenameExecutionResource, "rename_active_profiling_execution", RENAME_REQUEST),
    ],
)
def test_backend_operations_forward_request_and_return_nothing(mocker, resource_cls, api_name, request_data):
    # 查不到计划时照常转发，由后台报计划不存在
    mocker.patch("core.drf_resource.api.apm_api.list_active_profiling_tasks", return_value={"data": [], "total": 0})
    backend_api = mocker.patch(f"core.drf_resource.api.apm_api.{api_name}")

    assert resource_cls().request(request_data) is None

    assert backend_api.call_args.kwargs["bk_biz_id"] == 2


def test_task_submit_returns_task_id_from_backend(mocker):
    backend_api = mocker.patch(
        "core.drf_resource.api.apm_api.submit_active_profiling_task", return_value={"task_id": 31}
    )

    # 页面不使用返回值；外部接口按它精确定位立即执行
    assert SubmitTaskResource().request(IMMEDIATE_TASK_SUBMIT_REQUEST) == {"task_id": 31}
    assert backend_api.call_args.kwargs["bk_biz_id"] == 2


def test_task_submit_forwards_source_task_of_immediate(mocker):
    backend_api = mocker.patch("core.drf_resource.api.apm_api.submit_active_profiling_task")

    SubmitTaskResource().request({**IMMEDIATE_TASK_SUBMIT_REQUEST, "source_task_id": 123})

    # 从计划点立即执行时带上该计划 ID，后台按计划筛选执行时一并命中
    assert backend_api.call_args.kwargs["source_task_id"] == 123


@pytest.mark.parametrize(
    ("serializer_cls", "params"),
    [
        # 只能随立即执行提交
        (TaskSubmitRequestSerializer, {**TASK_SUBMIT_REQUEST, "source_task_id": 123}),
        (TaskEditRequestSerializer, {**TASK_SUBMIT_REQUEST, "task_id": 123, "source_task_id": 123}),
        (TaskSubmitRequestSerializer, {**IMMEDIATE_TASK_SUBMIT_REQUEST, "source_task_id": 0}),
    ],
)
def test_task_submit_rejects_invalid_source_task(serializer_cls, params):
    assert not serializer_cls(data=params).is_valid()

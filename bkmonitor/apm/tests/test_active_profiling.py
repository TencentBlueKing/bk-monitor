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
import itertools
import json
from types import SimpleNamespace
from typing import Any

import fakeredis
import pytest
from django.core.cache import caches
from django.db.models import Q

from apm.constants import ACTIVE_PROFILING_PARSING_MS
from apm.core.handlers.profile.active_profiling import (
    CONSUL_PATH_PREFIX,
    ActiveProfilingConsulHandler,
    ActiveProfilingExecutionQueryHandler,
    ActiveProfilingExecutionWriter,
    ActiveProfilingNodeManHandler,
    aggregate_execution_status,
)
from apm.core.handlers.profile.active_profiling_es import ActiveProfilingEventQueryHandler
from apm.models import ActiveProfilingExecution, ActiveProfilingHostExecution, ActiveProfilingTask, ProfileDataSource
from apm.resources import (
    ACTIVE_PROFILING_QUERY_HANDLERS,
    CancelActiveProfilingExecutionResource,
    CheckActiveProfilingLagResource,
    DeleteActiveProfilingTaskResource,
    EditActiveProfilingTaskResource,
    EnableActiveProfilingResource,
    ListActiveProfilingExecutionsResource,
    ListActiveProfilingTasksResource,
    QueryActiveProfilingExecutionDetailResource,
    QueryActiveProfilingHostsResource,
    QueryActiveProfilingTopKResource,
    RenameActiveProfilingExecutionResource,
    SubmitActiveProfilingTaskResource,
    SwitchActiveProfilingTaskResource,
)
from apm.task.tasks import (
    deploy_active_profiling_after_upgrade,
    dispatch_active_profiling_after_upgrade,
    stop_expired_active_profiling_tasks,
)
from constants.apm import BUILTIN_EVENT_GROUP_LABEL, BUILTIN_EVENT_GROUP_NAME, BUILTIN_PROFILING_APP_NAME
from core.drf_resource.exceptions import CustomException
from core.errors.api import BKAPIError
from metadata.models import DataSource

HANDLER_MODULE = "apm.core.handlers.profile.active_profiling"
ES_HANDLER_MODULE = "apm.core.handlers.profile.active_profiling_es"


@pytest.fixture
def enable_apis(mocker):
    mocker.patch("apm.resources.get_request_username", return_value="admin")
    mocks = {
        name: mocker.patch(f"core.drf_resource.resource.metadata.{name}", return_value=return_value)
        for name, return_value in [
            ("query_event_group", []),
            ("query_data_source", {"bk_data_id": 1001}),
            ("create_data_id", {"bk_data_id": 1002}),
            ("create_event_group", {"event_group_id": 555}),
        ]
    }
    mocks["apply_datasource"] = mocker.patch.object(ProfileDataSource, "apply_datasource")
    mocks["refresh_consul"] = mocker.patch("apm.task.tasks.refresh_active_profiling_consul_config.delay")
    return mocks


def test_enable_creates_builtin_profiling_datasource_and_event_group(enable_apis):
    enable_apis["query_data_source"].side_effect = DataSource.DoesNotExist

    assert EnableActiveProfilingResource().request({"bk_biz_id": 2}) is None

    enable_apis["apply_datasource"].assert_called_once_with(
        bk_biz_id=2, app_name=BUILTIN_PROFILING_APP_NAME, option=True
    )
    assert enable_apis["create_data_id"].call_args.kwargs["data_name"] == f"2_{BUILTIN_EVENT_GROUP_NAME}"
    enable_apis["create_event_group"].assert_called_once_with(
        operator="admin",
        bk_data_id=1002,
        bk_biz_id=2,
        event_group_name=BUILTIN_EVENT_GROUP_NAME,
        label=BUILTIN_EVENT_GROUP_LABEL,
        data_label=BUILTIN_EVENT_GROUP_NAME,
    )
    enable_apis["refresh_consul"].assert_called_once_with(2)


def test_enable_skips_existing_event_group(enable_apis):
    enable_apis["query_event_group"].return_value = [{"event_group_id": 555}]

    assert EnableActiveProfilingResource().request({"bk_biz_id": 2}) is None

    enable_apis["query_data_source"].assert_not_called()
    enable_apis["create_data_id"].assert_not_called()
    enable_apis["create_event_group"].assert_not_called()
    enable_apis["refresh_consul"].assert_called_once_with(2)


def test_enable_reuses_existing_event_data_id(enable_apis):
    EnableActiveProfilingResource().request({"bk_biz_id": 2})

    enable_apis["create_data_id"].assert_not_called()
    assert enable_apis["create_event_group"].call_args.kwargs["bk_data_id"] == 1001


class FakeQuerySet(list):
    def values(self, *fields: str) -> "FakeQuerySet":
        return FakeQuerySet({field: row[field] for field in fields} for row in self)

    def values_list(self, *fields: str, flat: bool = False) -> "FakeQuerySet":
        if flat:
            return FakeQuerySet(row[fields[0]] for row in self)
        return FakeQuerySet(tuple(row[field] for field in fields) for row in self)


@pytest.fixture
def consul_rows(mocker):
    """业务 2 已开通且 DataID 启用；业务 3 的事件分组 DataID 已停用"""
    rows: dict[str, list[Any]] = {
        "profiles": [{"bk_biz_id": 2}, {"bk_biz_id": 3}],
        "event_groups": [
            {"bk_tenant_id": "system", "bk_biz_id": 2, "bk_data_id": 1001},
            {"bk_tenant_id": "system", "bk_biz_id": 3, "bk_data_id": 1002},
        ],
        "data_sources": [{"bk_data_id": 1001, "mq_cluster_id": 9}],
        "topics": [{"bk_data_id": 1001, "topic": "topic_1001"}],
        "clusters": [SimpleNamespace(cluster_id=9, domain_name="kafka.local", port=9092, username="u", password="p")],
    }
    filters = {
        "profiles": mocker.patch.object(ProfileDataSource.objects, "filter"),
        "event_groups": mocker.patch(f"{HANDLER_MODULE}.EventGroup.objects.filter"),
        "data_sources": mocker.patch(f"{HANDLER_MODULE}.DataSource.objects.filter"),
        "topics": mocker.patch(f"{HANDLER_MODULE}.KafkaTopicInfo.objects.filter"),
        "clusters": mocker.patch(f"{HANDLER_MODULE}.ClusterInfo.objects.filter"),
    }
    for name, patched in filters.items():
        patched.side_effect = lambda *args, _name=name, **kwargs: FakeQuerySet(rows[_name])

    hash_consul = mocker.patch(f"{HANDLER_MODULE}.consul_tools.HashConsul").return_value
    hash_consul.list_keys.return_value = (1, [])
    return SimpleNamespace(rows=rows, filters=filters, consul=hash_consul)


def test_check_update_puts_enabled_data_ids_and_deletes_stale_keys(consul_rows):
    consul_rows.consul.list_keys.return_value = (
        1,
        [f"{CONSUL_PATH_PREFIX}1001", f"{CONSUL_PATH_PREFIX}1002", f"{CONSUL_PATH_PREFIX}1003"],
    )

    ActiveProfilingConsulHandler.check_update()

    consul_rows.filters["profiles"].assert_called_once_with(app_name=BUILTIN_PROFILING_APP_NAME)
    consul_rows.filters["event_groups"].assert_called_once_with(
        bk_biz_id__in=[2, 3], event_group_name=BUILTIN_EVENT_GROUP_NAME, is_delete=False, is_enable=True
    )
    consul_rows.filters["data_sources"].assert_called_once_with(bk_data_id__in=[1001, 1002], is_enable=True)
    consul_rows.consul.put.assert_called_once_with(
        key=f"{CONSUL_PATH_PREFIX}1001",
        value={
            "bk_tenant_id": "system",
            "bk_biz_id": 2,
            "bk_data_id": 1001,
            "kafka_info": {"host": "kafka.local:9092", "username": "u", "password": "p", "topic": "topic_1001"},
        },
        bk_data_id=1001,
    )
    deleted = [call.args[0] for call in consul_rows.consul.delete.call_args_list]
    assert deleted == [f"{CONSUL_PATH_PREFIX}1002", f"{CONSUL_PATH_PREFIX}1003"]


def test_check_update_keeps_old_value_when_kafka_info_incomplete(consul_rows):
    consul_rows.rows["topics"] = []
    consul_rows.consul.list_keys.return_value = (1, [f"{CONSUL_PATH_PREFIX}1001"])

    ActiveProfilingConsulHandler.check_update()

    consul_rows.consul.put.assert_not_called()
    consul_rows.consul.delete.assert_not_called()


def test_check_update_isolates_consul_put_failure(consul_rows):
    consul_rows.rows["data_sources"].append({"bk_data_id": 1002, "mq_cluster_id": 9})
    consul_rows.rows["topics"].append({"bk_data_id": 1002, "topic": "topic_1002"})
    consul_rows.consul.put.side_effect = [RuntimeError("consul unavailable"), True]

    ActiveProfilingConsulHandler.check_update()

    assert consul_rows.consul.put.call_count == 2
    consul_rows.consul.delete.assert_not_called()


def test_refresh_only_puts_target_biz(consul_rows):
    ActiveProfilingConsulHandler.refresh(2)

    consul_rows.filters["event_groups"].assert_called_once_with(
        bk_biz_id__in=[2], event_group_name=BUILTIN_EVENT_GROUP_NAME, is_delete=False, is_enable=True
    )
    consul_rows.consul.put.assert_called_once()
    consul_rows.consul.list_keys.assert_not_called()
    consul_rows.consul.delete.assert_not_called()


NOW_MS = 1788400000000
DAY_MS = 24 * 3600 * 1000
# 保留期 7 天：RECENT、MID 未过期，OLD 已过期
RECENT_AT = NOW_MS - 3600 * 1000
MID_AT = NOW_MS - 2 * 3600 * 1000
OLD_AT = NOW_MS - 8 * DAY_MS
TIME_RANGE = {"bk_biz_id": 2, "start_time": NOW_MS - 9 * DAY_MS, "end_time": NOW_MS}


def create_execution(hosts, collector_config=None, **fields):
    execution = ActiveProfilingExecution.objects.create(
        bk_biz_id=2,
        creator="admin",
        target_count=len(hosts),
        config={
            "target_config": {"node_type": "INSTANCE", "nodes": [{"bk_host_id": host["bk_host_id"]} for host in hosts]},
            "collector_config": collector_config or {"duration_sec": 30},
        },
        **fields,
    )
    for host in hosts:
        ActiveProfilingHostExecution.objects.create(
            execution_id=execution.id,
            bk_biz_id=2,
            scheduled_at=execution.scheduled_at,
            event_time=host.get("started_at") or 0,
            **host,
        )
    return execution


@pytest.fixture
def event_es(mocker):
    """MySQL 查询回退用的 Event ES，与 MySQL 查询同一时刻；按 scheduled_at、主机列表、执行方式与计划时间范围筛选后
    分页返回，默认没有 Event"""
    mocker.patch(f"{ES_HANDLER_MODULE}.get_request_tenant_id", return_value="system")
    mocker.patch(f"{ES_HANDLER_MODULE}.time").time.return_value = NOW_MS / 1000
    profile_datasource = mocker.patch(f"{ES_HANDLER_MODULE}.ProfileDataSource")
    profile_datasource.objects.filter.return_value.first.return_value = SimpleNamespace(bk_data_id=777, retention=7)
    event_group = mocker.patch(f"{ES_HANDLER_MODULE}.EventGroup")
    event_group.objects.filter.return_value.first.return_value = SimpleNamespace(table_id="2_bkmonitor_event_555")
    events = []

    def query(table_id, query_body):
        filter_dict = query_body["query_configs"][0]["filter_dict"]
        matched = [
            event
            for event in events
            if all(
                event["dimensions"][field] in filter_dict[field]
                for field in ("scheduled_at", "bk_host_id", "schedule_type")
                if isinstance(filter_dict.get(field), list)
            )
            and filter_dict.get("scheduled_at__gte", 0) <= int(event["dimensions"]["scheduled_at"])
            and int(event["dimensions"]["scheduled_at"]) <= filter_dict.get("scheduled_at__lte", NOW_MS)
        ]
        return matched[query_body["offset"] : query_body["offset"] + query_body["limit"]]

    # 预计算是否落后的探测默认没落后；判定结论按业务存在共享缓存，用例前后都清掉
    latest_planned = mocker.patch.object(
        ActiveProfilingEventQueryHandler, "query_latest_planned_execution", return_value=None
    )
    caches["default"].clear()
    yield SimpleNamespace(
        events=events,
        query=mocker.patch("bkmonitor.data_source.unify_query.builder.QueryHelper.query", side_effect=query),
        latest_planned=latest_planned,
    )
    caches["default"].clear()


@pytest.fixture
def fallback_signals(mocker):
    """回退的告警信号：改查 ES 且 ES 有数据时打 warning 日志并计 switch，按 Event 校正了主机行时计 reconcile"""
    counter = mocker.patch("core.prometheus.metrics.APM_ACTIVE_PROFILING_ES_FALLBACK_TOTAL")
    logger = mocker.patch(f"{HANDLER_MODULE}.logger")
    return SimpleNamespace(
        counted=lambda: [
            (call.kwargs["method"], call.kwargs["action"], call.kwargs["reason"])
            for call in counter.labels.call_args_list
        ],
        warnings=lambda: [call.args for call in logger.warning.call_args_list],
    )


@pytest.fixture
def query_rows(mocker, event_es):
    """一次 cron 执行（一台成功、一台占位）、一次已过期的立即执行、一次改造前没有 task_id 的立即执行；
    Event ES 默认没有 Event，即预计算正常、unknown 是真的没有 finished"""
    mocker.patch(f"{HANDLER_MODULE}.time").time.return_value = NOW_MS / 1000
    mocker.patch.object(ActiveProfilingExecutionQueryHandler, "_get_retention_ms", return_value=7 * DAY_MS)
    cron = create_execution(
        [
            {
                "bk_host_id": 456,
                "ip": "127.0.0.1",
                "status": "succeed",
                "started_at": RECENT_AT + 100,
                "finished_at": RECENT_AT + 31100,
                "process_names": "order_api",
                "process_pids": "2341",
                "processes": [{"pid": 2341, "process_name": "order,api"}],
            },
            {"bk_host_id": 457, "ip": "127.0.0.2", "status": "running"},
        ],
        schedule_type="cron",
        task_id=12,
        scheduled_at=RECENT_AT,
        task_name="order-api-cpu",
        collection_method="perf",
        collection_type="native_cpu",
        execution_status="running",
        status_summary={"succeed": 1, "running": 1},
        started_at=RECENT_AT + 100,
    )
    expired = create_execution(
        [
            {
                "bk_host_id": 456,
                "ip": "127.0.0.1",
                "status": "succeed",
                "started_at": OLD_AT + 100,
                "finished_at": OLD_AT + 1100,
                "process_names": "java",
                "process_pids": "3000",
                "processes": [{"pid": 3000, "process_name": "java"}],
            },
            {
                "bk_host_id": 458,
                "ip": "127.0.0.3",
                "status": "failed",
                "started_at": OLD_AT + 200,
                "finished_at": OLD_AT + 200,
                "error_type": "dispatch_failed",
                "message": "agent not ready",
            },
        ],
        schedule_type="immediate",
        task_id=30521,
        scheduled_at=OLD_AT,
        task_name="order-api-cpu-adhoc",
        collection_method="java",
        collection_type="java_cpu",
        execution_status="partial_succeed",
        status_summary={"succeed": 1, "failed": 1},
        started_at=OLD_AT + 100,
        finished_at=OLD_AT + 1100,
    )
    legacy = create_execution(
        [{"bk_host_id": 459, "ip": "127.0.1.10", "status": "unknown", "started_at": MID_AT + 100}],
        schedule_type="immediate",
        scheduled_at=MID_AT,
        task_name="go-cpu-legacy",
        collection_method="golang",
        collection_type="go_cpu",
        execution_status="unknown",
        status_summary={"unknown": 1},
        started_at=MID_AT + 100,
    )
    return SimpleNamespace(cron=cron, expired=expired, legacy=legacy)


def query_hosts(**filters):
    return QueryActiveProfilingHostsResource().request({**TIME_RANGE, "filters": filters})["data"]


def host_keys(rows):
    return [(row["scheduled_at"], row["bk_host_id"]) for row in rows]


@pytest.mark.django_db(databases="__all__")
def test_query_hosts_orders_by_scheduled_at_and_derives_outdate(query_rows):
    rows = query_hosts()

    # 同一毫秒内按执行、主机同向倒序
    assert host_keys(rows) == [(RECENT_AT, 457), (RECENT_AT, 456), (MID_AT, 459), (OLD_AT, 458), (OLD_AT, 456)]
    assert rows[1] == {
        "bk_host_id": 456,
        "ip": "127.0.0.1",
        "processes": [{"pid": 2341, "process_name": "order,api"}],
        "status": "succeed",
        "started_at": RECENT_AT + 100,
        "finished_at": RECENT_AT + 31100,
        # 采集时长取执行配置的 duration_sec
        "duration_ms": 30000,
        "task": {"task_id": 12, "name": "order-api-cpu", "schedule_type": "cron"},
        "collection_method": "perf",
        "collection_type": "native_cpu",
        "creator": "admin",
        "scheduled_at": RECENT_AT,
    }
    # 占位行没有开始时间；历史立即执行不返回 task_id；过保留期的成功结果展示为 outdate
    assert rows[0]["started_at"] is None
    assert rows[2]["task"] == {"name": "go-cpu-legacy", "schedule_type": "immediate"}
    assert [row["status"] for row in rows[3:]] == ["failed", "outdate"]
    # 只有失败的行带失败类型和原始执行信息，供前端悬浮在状态上时展示、查看详情时展示原始信息
    assert [(row.get("error_type"), row.get("message")) for row in rows] == [
        (None, None),
        (None, None),
        (None, None),
        ("dispatch_failed", "agent not ready"),
        (None, None),
    ]

    page = QueryActiveProfilingHostsResource().request({**TIME_RANGE, "offset": 1, "limit": 2})["data"]
    assert host_keys(page) == [(RECENT_AT, 456), (MID_AT, 459)]


@pytest.mark.django_db(databases="__all__")
def test_lists_return_total_of_filtered_rows(query_rows):
    def totals(resource_cls, **request):
        result = resource_cls().request({**TIME_RANGE, **request})
        return len(result["data"]), result["total"]

    # 总行数是筛选后的全部行，不随翻页变化；翻过末尾为空页，总行数不变
    assert totals(QueryActiveProfilingHostsResource) == (5, 5)
    assert totals(QueryActiveProfilingHostsResource, limit=2) == (2, 5)
    assert totals(QueryActiveProfilingHostsResource, offset=4, limit=2) == (1, 5)
    assert totals(QueryActiveProfilingHostsResource, offset=20) == (0, 5)
    assert totals(QueryActiveProfilingHostsResource, filters={"ips": ["127.0.0.1"]}, limit=1) == (1, 2)
    assert totals(QueryActiveProfilingHostsResource, filters={"status": ["outdate", "running"]}) == (2, 2)
    assert totals(ListActiveProfilingExecutionsResource) == (3, 3)
    assert totals(ListActiveProfilingExecutionsResource, limit=1) == (1, 3)
    assert totals(ListActiveProfilingExecutionsResource, offset=20) == (0, 3)
    assert totals(ListActiveProfilingExecutionsResource, filters={"schedule_types": ["immediate"]}, limit=1) == (1, 2)
    # MySQL 与 ES 都没有匹配行
    assert totals(QueryActiveProfilingHostsResource, filters={"task_id": 77}) == (0, 0)


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"ips": ["0.0.2"]}, [(RECENT_AT, 457)]),
        # 进程名里的逗号已由采集端归一化为 _，查询词同样归一化
        ({"process_names": ["order,api"]}, [(RECENT_AT, 456)]),
        ({"process_pids": ["3000", "2341"]}, [(RECENT_AT, 456), (OLD_AT, 456)]),
        # PID 候选的 进程名:PID 按 processes 中同一进程的原始进程名与 PID 精确匹配，多选命中任一
        ({"process_pids": ["java:3000", "order,api:2341"]}, [(RECENT_AT, 456), (OLD_AT, 456)]),
        ({"process_pids": ["java:2341"]}, []),
        ({"process_pids": ["java:300"]}, []),
        ({"schedule_types": ["immediate"]}, [(MID_AT, 459), (OLD_AT, 458), (OLD_AT, 456)]),
        # 任务名可以改，按计划查历史用任务 ID 精确匹配
        ({"task_id": 12}, [(RECENT_AT, 457), (RECENT_AT, 456)]),
        ({"task_name": "adhoc", "ips": ["127.0.0.1"]}, [(OLD_AT, 456)]),
        ({"status": ["unknown"]}, [(MID_AT, 459)]),
        ({"status": ["succeed"]}, [(RECENT_AT, 456)]),
        ({"status": ["outdate"]}, [(OLD_AT, 456)]),
        # 状态多选命中任一即可
        ({"status": ["unknown", "outdate"]}, [(MID_AT, 459), (OLD_AT, 456)]),
    ],
)
@pytest.mark.django_db(databases="__all__")
def test_query_hosts_filters(query_rows, filters, expected):
    assert host_keys(query_hosts(**filters)) == expected


@pytest.mark.django_db(databases="__all__")
def test_filter_by_task_id_includes_immediates_triggered_by_plan(query_rows):
    # 从计划 12 点立即执行：task_id 是执行行自己的 id，触发计划另记
    triggered = create_execution(
        [{"bk_host_id": 460, "ip": "127.0.0.12", "status": "running"}],
        schedule_type="immediate",
        task_id=30600,
        source_task_id=12,
        scheduled_at=MID_AT + 2000,
        task_name="order-api-cpu",
        collection_method="perf",
        collection_type="native_cpu",
        execution_status="running",
        status_summary={"running": 1},
    )
    # 普通立即执行的行 id 恰好等于计划 ID，不属于该计划
    create_execution(
        [{"bk_host_id": 461, "ip": "127.0.0.13", "status": "running"}],
        schedule_type="immediate",
        task_id=12,
        scheduled_at=MID_AT + 1000,
        task_name="adhoc",
        collection_method="perf",
        collection_type="native_cpu",
        execution_status="running",
        status_summary={"running": 1},
    )

    def executions(**filters):
        rows = ListActiveProfilingExecutionsResource().request({**TIME_RANGE, "filters": filters})["data"]
        return [(row["scheduled_at"], row["schedule_type"], row.get("task_id")) for row in rows]

    # 计划执行与该计划触发的立即执行都命中，执行方式仍为立即执行，立即执行照旧不返回 task_id
    assert host_keys(query_hosts(task_id=12)) == [(RECENT_AT, 457), (RECENT_AT, 456), (MID_AT + 2000, 460)]
    assert executions(task_id=12) == [(RECENT_AT, "cron", 12), (MID_AT + 2000, "immediate", None)]
    # 与执行方式筛选同时满足
    assert executions(task_id=12, schedule_types=["immediate"]) == [(MID_AT + 2000, "immediate", None)]
    assert executions(task_id=12, schedule_types=["cron"]) == [(RECENT_AT, "cron", 12)]
    # 按立即执行自己的 task_id 不再命中
    assert executions(task_id=triggered.task_id) == []
    # 详情带上触发计划，供重新采集继续关联；计划执行与普通立即执行不带
    detail = QueryActiveProfilingExecutionDetailResource().request({"bk_biz_id": 2, "scheduled_at": MID_AT + 2000})
    assert detail["source_task_id"] == 12
    for request in ({"task_id": 12, "scheduled_at": RECENT_AT}, {"scheduled_at": MID_AT + 1000}):
        assert "source_task_id" not in QueryActiveProfilingExecutionDetailResource().request(
            {"bk_biz_id": 2, **request}
        )
    # MySQL 没有匹配行时回查 ES，ES 不支持按计划筛选立即执行，返回空
    assert query_hosts(task_id=77, schedule_types=["immediate"]) == []


@pytest.mark.django_db(databases="__all__")
def test_hosts_display_parsing_until_result_stored(query_rows):
    # 刚结束 1 秒的成功主机还在解析入库，结束 30 秒的已可查看
    scheduled_at = NOW_MS - 60 * 1000
    create_execution(
        [
            {"bk_host_id": 460, "ip": "127.0.1.11", "status": "succeed", "finished_at": NOW_MS - 1000},
            {"bk_host_id": 461, "ip": "127.0.1.12", "status": "succeed", "finished_at": NOW_MS - 30 * 1000},
        ],
        schedule_type="cron",
        task_id=14,
        scheduled_at=scheduled_at,
        task_name="fresh-cpu",
        collection_method="perf",
        collection_type="native_cpu",
        execution_status="succeed",
        status_summary={"succeed": 2},
    )

    assert [row["status"] for row in query_hosts()[:2]] == ["succeed", "parsing"]
    # 按成功筛选时排除还在解析中的行
    assert host_keys(query_hosts(status=["succeed"])) == [(scheduled_at, 461), (RECENT_AT, 456)]

    detail = QueryActiveProfilingExecutionDetailResource().request(
        {"bk_biz_id": 2, "task_id": 14, "scheduled_at": scheduled_at}
    )
    assert [host["status"] for host in detail["hosts"]] == ["parsing", "succeed"]
    assert (detail["execution_status"], detail["status_summary"]) == ("succeed", {"succeed": 2})


@pytest.mark.django_db(databases="__all__")
def test_go_heap_has_no_duration(query_rows):
    # Go Heap 是即时快照，配置里没有 duration_sec
    create_execution(
        [{"bk_host_id": 460, "ip": "127.0.1.11", "status": "failed", "finished_at": NOW_MS - 60 * 1000}],
        collector_config={"ip_address": "127.0.0.1", "port": 6060},
        schedule_type="cron",
        task_id=15,
        scheduled_at=NOW_MS - 2 * 60 * 1000,
        task_name="go-heap",
        collection_method="golang",
        collection_type="go_heap",
        execution_status="failed",
        status_summary={"failed": 1},
    )

    assert query_hosts()[0]["duration_ms"] is None
    assert ListActiveProfilingExecutionsResource().request({**TIME_RANGE, "limit": 1})["data"][0]["duration_ms"] is None


@pytest.mark.django_db(databases="__all__")
def test_list_executions_selects_by_host_but_keeps_all_hosts(query_rows):
    rows = ListActiveProfilingExecutionsResource().request({**TIME_RANGE, "filters": {"ips": ["127.0.0.3"]}})["data"]

    # 立即执行不返回 task_id，与一期协议一致；id 是执行表行 id
    assert rows == [
        {
            "id": query_rows.expired.id,
            "task_name": "order-api-cpu-adhoc",
            "schedule_type": "immediate",
            "scheduled_at": OLD_AT,
            "collection_method": "java",
            "collection_type": "java_cpu",
            "creator": "admin",
            "started_at": OLD_AT + 100,
            "finished_at": OLD_AT + 1100,
            "duration_ms": 30000,
            # 过保留期后执行状态与状态计数里的成功类都展示为 outdate
            "execution_status": "outdate",
            "status_summary": {"failed": 1, "outdate": 1},
            "target_count": 2,
            "hosts": [{"bk_host_id": 456, "ip": "127.0.0.1"}, {"bk_host_id": 458, "ip": "127.0.0.3"}],
        }
    ]


@pytest.mark.django_db(databases="__all__")
def test_list_executions_orders_and_filters_by_execution_status(query_rows):
    def scheduled_ats(**filters):
        rows = ListActiveProfilingExecutionsResource().request({**TIME_RANGE, "filters": filters})["data"]
        return [row["scheduled_at"] for row in rows]

    assert scheduled_ats() == [RECENT_AT, MID_AT, OLD_AT]
    assert scheduled_ats(status=["running"]) == [RECENT_AT]
    assert scheduled_ats(status=["outdate"]) == [OLD_AT]
    assert scheduled_ats(status=["partial_succeed"]) == []
    assert scheduled_ats(status=["running", "outdate"]) == [RECENT_AT, OLD_AT]
    assert scheduled_ats(collection_methods=["golang"]) == [MID_AT]

    legacy = ListActiveProfilingExecutionsResource().request({**TIME_RANGE, "offset": 1, "limit": 1})["data"][0]
    assert "task_id" not in legacy


@pytest.mark.django_db(databases="__all__")
def test_list_executions_orders_same_millisecond_by_task_id_desc(query_rows):
    # 整点触发的多个计划落在同一毫秒，按 task_id 倒序保证翻页稳定
    create_execution(
        [{"bk_host_id": 460, "ip": "127.0.1.11", "status": "running"}],
        schedule_type="cron",
        task_id=99,
        scheduled_at=RECENT_AT,
        task_name="other-cron",
        collection_method="perf",
        collection_type="native_cpu",
        execution_status="running",
        status_summary={"running": 1},
    )

    rows = ListActiveProfilingExecutionsResource().request({**TIME_RANGE, "limit": 2})["data"]

    assert [(row["scheduled_at"], row["task_id"]) for row in rows] == [(RECENT_AT, 99), (RECENT_AT, 12)]


@pytest.mark.django_db(databases="__all__")
def test_executions_return_row_id_to_tell_same_named_runs_apart(query_rows):
    # 同一计划的下一次执行：task_id、任务名都与 RECENT_AT 那次相同，只能靠执行表行 id 区分
    next_run = create_execution(
        [{"bk_host_id": 456, "ip": "127.0.0.1", "status": "running"}],
        schedule_type="cron",
        task_id=12,
        scheduled_at=RECENT_AT + 60 * 1000,
        task_name="order-api-cpu",
        collection_method="perf",
        collection_type="native_cpu",
        execution_status="running",
        status_summary={"running": 1},
    )

    rows = ListActiveProfilingExecutionsResource().request(TIME_RANGE)["data"]

    assert [(row["id"], row.get("task_id"), row["task_name"]) for row in rows] == [
        (next_run.id, 12, "order-api-cpu"),
        (query_rows.cron.id, 12, "order-api-cpu"),
        (query_rows.legacy.id, None, "go-cpu-legacy"),
        (query_rows.expired.id, None, "order-api-cpu-adhoc"),
    ]
    # 详情与列表同一个 id，计划执行与立即执行都有
    for request, execution in (
        ({"task_id": 12, "scheduled_at": RECENT_AT}, query_rows.cron),
        ({"scheduled_at": OLD_AT}, query_rows.expired),
    ):
        detail = QueryActiveProfilingExecutionDetailResource().request({"bk_biz_id": 2, **request})
        assert detail["id"] == execution.id


@pytest.mark.parametrize(
    ("field", "limit", "expected"),
    [
        ("target", 1, [("127.0.0.1", "127.0.0.1", 2)]),
        # 执行级字段按执行的主机数累加
        ("task_name", 2, [("order-api-cpu", "order-api-cpu", 2), ("order-api-cpu-adhoc", "order-api-cpu-adhoc", 2)]),
    ],
)
@pytest.mark.django_db(databases="__all__")
def test_topk_counts_host_executions(query_rows, field, limit, expected):
    candidates = QueryActiveProfilingTopKResource().request({**TIME_RANGE, "field": field, "limit": limit})

    assert sorted((item["value"], item["alias"], item["count"]) for item in candidates) == sorted(expected)


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        # 点选后按进程名筛选，所以按进程名去重；计数是含有该进程的主机执行数
        ("process_names", [("order_api", 1), ("java", 2)]),
        # 同名进程的每个 PID 各是一个候选，取 processes 中的原始进程名，点选后按同一进程精确匹配
        ("process_pids", [("order,api:2341", 1), ("java:4000", 1), ("java:4001", 1), ("java:3000", 1)]),
    ],
)
@pytest.mark.django_db(databases="__all__")
def test_topk_lists_recent_processes(query_rows, field, expected):
    # 同名进程在另一次采集里换了 PID，同一次采集里也有两个同名进程
    create_execution(
        [
            {
                "bk_host_id": 460,
                "ip": "127.0.1.11",
                "status": "succeed",
                "started_at": MID_AT + 100,
                "process_names": "java,java",
                "process_pids": "4000,4001",
                "processes": [{"pid": 4000, "process_name": "java"}, {"pid": 4001, "process_name": "java"}],
            }
        ],
        schedule_type="cron",
        task_id=13,
        scheduled_at=MID_AT,
        task_name="java-cpu",
        collection_method="java",
        collection_type="java_cpu",
        execution_status="succeed",
        status_summary={"succeed": 1},
    )

    candidates = QueryActiveProfilingTopKResource().request({**TIME_RANGE, "field": field})

    # 按最近出现排序，显示与取值相同
    assert [(item["value"], item["count"]) for item in candidates] == expected
    assert all(item["alias"] == item["value"] for item in candidates)


@pytest.mark.parametrize(
    ("field", "expected"), [("process_names", ["order_api"]), ("process_pids", ["order,api:2341"])]
)
@pytest.mark.django_db(databases="__all__")
def test_topk_reads_limited_recent_rows_for_processes(query_rows, mocker, field, expected):
    mocker.patch(f"{HANDLER_MODULE}.ACTIVE_PROFILING_PROCESS_TOPK_RECENT_ROWS", 1)

    candidates = QueryActiveProfilingTopKResource().request({**TIME_RANGE, "field": field})

    assert [item["value"] for item in candidates] == expected


@pytest.mark.parametrize(
    ("field", "keyword", "expected"),
    [
        ("target", "0.0.3", [("127.0.0.3", 1)]),
        ("task_name", "adhoc", [("order-api-cpu-adhoc", 2)]),
        # 进程名里的逗号已由采集端归一化为 _，关键字同样归一化
        ("process_names", "order,api", [("order_api", 1)]),
        # PID 候选按进程名或 PID 片段命中
        ("process_pids", "300", [("java:3000", 1)]),
        ("process_pids", "order", [("order,api:2341", 1)]),
        # 空关键字等同不传
        ("process_names", "", [("order_api", 1), ("java", 1)]),
    ],
)
@pytest.mark.django_db(databases="__all__")
def test_topk_filters_candidates_by_keyword(query_rows, field, keyword, expected):
    candidates = QueryActiveProfilingTopKResource().request({**TIME_RANGE, "field": field, "keyword": keyword})

    assert [(item["value"], item["count"]) for item in candidates] == expected


@pytest.mark.django_db(databases="__all__")
def test_topk_keyword_reads_matching_rows_beyond_recent_rows(query_rows, mocker):
    mocker.patch(f"{HANDLER_MODULE}.ACTIVE_PROFILING_PROCESS_TOPK_RECENT_ROWS", 1)
    create_execution(
        [
            {
                "bk_host_id": 460,
                "ip": "127.0.0.12",
                "status": "succeed",
                "started_at": MID_AT + 100,
                "process_names": "java,nginx",
                "process_pids": "4000,812",
                "processes": [{"pid": 4000, "process_name": "java"}, {"pid": 812, "process_name": "nginx"}],
            }
        ],
        schedule_type="cron",
        task_id=13,
        scheduled_at=MID_AT,
        task_name="java-cpu",
        collection_method="java",
        collection_type="java_cpu",
        execution_status="succeed",
        status_summary={"succeed": 1},
    )

    candidates = QueryActiveProfilingTopKResource().request({**TIME_RANGE, "field": "process_pids", "keyword": "java"})

    # 只读包含关键字的行，最近一行之外的进程也能搜到；同一行里不包含关键字的 nginx 不作为候选
    assert [item["value"] for item in candidates] == ["java:4000"]


@pytest.mark.django_db(databases="__all__")
def test_rename_immediate_execution_allows_duplicated_name(query_rows, mocker):
    mocker.patch("apm.resources.get_request_tenant_id", return_value="system")

    for scheduled_at in (MID_AT, OLD_AT):
        request = {"bk_biz_id": 2, "scheduled_at": scheduled_at, "task_name": "renamed"}
        assert RenameActiveProfilingExecutionResource().request(request) is None

    # 任务名只存在执行行，任务历史、已采数据与详情都读它
    rows = ListActiveProfilingExecutionsResource().request({**TIME_RANGE, "filters": {"task_name": "renamed"}})["data"]
    assert [row["scheduled_at"] for row in rows] == [MID_AT, OLD_AT]
    assert {row["task"]["name"] for row in query_hosts(task_name="renamed")} == {"renamed"}


@pytest.mark.django_db(databases="__all__")
def test_rename_planned_execution_by_task_id(query_rows, mocker):
    mocker.patch("apm.resources.get_request_tenant_id", return_value="system")
    request = {"bk_biz_id": 2, "scheduled_at": RECENT_AT, "task_name": "renamed"}

    # 不带 task_id 只按立即执行定位
    with pytest.raises(ValueError):
        RenameActiveProfilingExecutionResource().request(request)
    with pytest.raises(CustomException):
        RenameActiveProfilingExecutionResource().request({**request, "task_id": 12, "task_name": ""})

    assert RenameActiveProfilingExecutionResource().request({**request, "task_id": 12}) is None

    # 只改这一次执行的任务名，计划的历史按任务 ID 筛选，不受改名影响
    rows = ListActiveProfilingExecutionsResource().request({**TIME_RANGE, "filters": {"task_id": 12}})["data"]
    assert [(row["scheduled_at"], row["task_name"]) for row in rows] == [(RECENT_AT, "renamed")]


@pytest.mark.django_db(databases="__all__")
def test_execution_detail_returns_all_hosts(query_rows):
    # 前端不给立即执行传 task_id，按立即执行与计划时间定位，响应也不返回 task_id
    detail = QueryActiveProfilingExecutionDetailResource().request({"bk_biz_id": 2, "scheduled_at": OLD_AT})

    assert "task_id" not in detail
    assert (detail["execution_status"], detail["total_hosts"]) == ("outdate", 2)
    assert detail["config"] == query_rows.expired.config
    # 成功的不带原因，过期后仍显示采集成功
    assert (detail["hosts"][0]["status"], detail["hosts"][0]["message"]) == ("outdate", "采集成功")
    assert detail["hosts"][1] == {
        "bk_host_id": 458,
        "ip": "127.0.0.3",
        "processes": [],
        "status": "failed",
        "error_type": "dispatch_failed",
        "message": "agent not ready",
        "started_at": OLD_AT + 200,
        "finished_at": OLD_AT + 200,
        "duration_ms": 30000,
    }
    assert "target_count" not in detail


@pytest.mark.django_db(databases="__all__")
def test_execution_detail_locates_legacy_immediate_without_task_id(query_rows):
    detail = QueryActiveProfilingExecutionDetailResource().request({"bk_biz_id": 2, "scheduled_at": MID_AT})

    assert "task_id" not in detail
    assert [(host["bk_host_id"], host["message"]) for host in detail["hosts"]] == [
        (459, "请检查agent状态及版本信息，若持续异常请联系管理员")
    ]

    with pytest.raises(ValueError):
        QueryActiveProfilingExecutionDetailResource().request({"bk_biz_id": 2, "task_id": 12, "scheduled_at": MID_AT})


@pytest.mark.django_db(databases="__all__")
def test_execution_detail_displays_cancelled_hosts(query_rows):
    create_execution(
        [
            # 采集端取消不归类，原始信息是英文
            {
                "bk_host_id": 460,
                "ip": "127.0.0.12",
                "status": "cancelled",
                "started_at": MID_AT + 100,
                "finished_at": MID_AT + 200,
                "message": "execution cancelled by user",
            },
            # SaaS 取消时的临时写入，还没有真实 finished，带取消人
            {
                "bk_host_id": 461,
                "ip": "127.0.0.13",
                "status": "cancelled",
                "finished_at": MID_AT + 300,
                "cancelled_by": "admin",
            },
        ],
        schedule_type="cron",
        task_id=13,
        scheduled_at=MID_AT,
        task_name="java-cpu",
        collection_method="java",
        collection_type="java_cpu",
        execution_status="cancelled",
        status_summary={"cancelled": 2},
    )

    detail = QueryActiveProfilingExecutionDetailResource().request(
        {"bk_biz_id": 2, "task_id": 13, "scheduled_at": MID_AT}
    )

    # error_type 保持为空，前端直接显示执行信息；取消人按主机行显示，没有记录的行不带用户名
    assert [(host["status"], host["error_type"], host["message"]) for host in detail["hosts"]] == [
        ("cancelled", "", "采集已被用户取消"),
        ("cancelled", "", "采集已被用户 admin 取消"),
    ]

    # 已采数据只有失败和取消的行带执行信息，取消的与执行详情一致；其余行不带
    rows = QueryActiveProfilingHostsResource().request(TIME_RANGE)["data"]
    assert {row["bk_host_id"]: row["message"] for row in rows if row["status"] == "cancelled"} == {
        460: "采集已被用户取消",
        461: "采集已被用户 admin 取消",
    }
    assert all("message" not in row for row in rows if row["status"] not in ("failed", "cancelled"))


@pytest.mark.django_db(databases="__all__")
def test_queries_require_enabled_biz():
    with pytest.raises(ValueError):
        QueryActiveProfilingHostsResource().request(TIME_RANGE)


@pytest.mark.parametrize(
    ("resource_cls", "request_data", "method"),
    [
        (QueryActiveProfilingHostsResource, TIME_RANGE, "query_hosts"),
        (ListActiveProfilingExecutionsResource, TIME_RANGE, "list_executions"),
        (QueryActiveProfilingTopKResource, {**TIME_RANGE, "field": "task_name"}, "query_topk"),
        (
            QueryActiveProfilingExecutionDetailResource,
            {"bk_biz_id": 2, "scheduled_at": RECENT_AT},
            "query_execution_detail",
        ),
    ],
)
@pytest.mark.parametrize(("source", "expected"), [(None, "mysql"), ("mysql", "mysql"), ("es", "es")])
def test_queries_default_to_mysql_and_route_es_by_source(mocker, resource_cls, request_data, method, source, expected):
    handlers = {name: mocker.MagicMock() for name in ACTIVE_PROFILING_QUERY_HANDLERS}
    mocker.patch.dict(ACTIVE_PROFILING_QUERY_HANDLERS, handlers)
    if source:
        request_data = {**request_data, "source": source}

    resource_cls().request(request_data)

    handlers[expected].assert_called_once_with(2)
    getattr(handlers[expected].return_value, method).assert_called_once()
    for name, handler in handlers.items():
        if name != expected:
            handler.assert_not_called()


DISPATCH_NOW_MS = 1788310801000
RESOURCE_GUARD_CONFIG = {"auto_stop_on_resource_pressure": True, "max_disk_usage": 1024, "min_mem_level": 100}
PROCESS_SELECTOR = {"type": "pid_file", "config": {"pid_path": "/var/run/demo.pid"}}
TWO_HOSTS_TARGET_CONFIG = {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 456}, {"bk_host_id": 457}]}
TASK_SUBMIT_REQUEST = {
    "bk_biz_id": 2,
    "name": "java-cpu-daily",
    "collection_method": "java",
    "collection_type": "java_cpu",
    "target_config": {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 456}]},
    "process_selector": PROCESS_SELECTOR,
    "schedule": {
        "type": "cron",
        "cron_expression": "0 */2 * * *",
        "timezone": "Asia/Shanghai",
        "effective_start_at": 1788310800000,
        "effective_end_at": 1788915600000,
    },
    "collector_config": {"duration_sec": 30},
    "resource_guard_config": RESOURCE_GUARD_CONFIG,
}
IMMEDIATE_SCHEDULE = {"type": "immediate", "execute_at": 1788310800000, "timezone": "Asia/Shanghai"}
IMMEDIATE_REQUEST = {**TASK_SUBMIT_REQUEST, "schedule": IMMEDIATE_SCHEDULE, "target_config": TWO_HOSTS_TARGET_CONFIG}


@pytest.fixture
def deploy_apis(mocker):
    """作业平台、节点管理与 CMDB 都替换掉；业务已开通，新建的订阅 ID 从 9001 递增"""
    mocker.patch(f"{HANDLER_MODULE}.get_request_tenant_id", return_value="system")
    mocker.patch(f"{HANDLER_MODULE}.get_request_username", return_value="admin")
    mocker.patch(f"{HANDLER_MODULE}.time").time.return_value = DISPATCH_NOW_MS / 1000
    profile_datasource = mocker.patch(f"{HANDLER_MODULE}.ProfileDataSource")
    profile_datasource.objects.filter.return_value.first.return_value = SimpleNamespace(bk_data_id=777)
    event_group = mocker.patch(f"{HANDLER_MODULE}.EventGroup")
    event_group.objects.filter.return_value.first.return_value = SimpleNamespace(bk_data_id=555)
    subscription_ids = itertools.count(9001)

    def submit_job(**kwargs):
        bk_host_id = kwargs["target_server"]["host_id_list"][0]
        return {"job_instance_id": 1000 + bk_host_id, "step_instance_id": 2000 + bk_host_id}

    return {
        "job": mocker.patch("core.drf_resource.api.job.fast_execute_script", side_effect=submit_job),
        "hosts": mocker.patch(
            "core.drf_resource.api.cmdb.get_host_by_id",
            return_value=[
                SimpleNamespace(bk_host_id=456, bk_host_innerip="127.0.0.1", bk_host_innerip_v6=""),
                SimpleNamespace(bk_host_id=457, bk_host_innerip="", bk_host_innerip_v6="fd00::9"),
            ],
        ),
        "create": mocker.patch(
            "core.drf_resource.api.node_man.create_subscription",
            side_effect=lambda **kwargs: {"subscription_id": next(subscription_ids)},
        ),
        "update": mocker.patch("core.drf_resource.api.node_man.update_subscription"),
        "switch": mocker.patch("core.drf_resource.api.node_man.switch_subscription"),
        "run": mocker.patch("core.drf_resource.api.node_man.run_subscription"),
        "profile_datasource": profile_datasource,
        "event_group": event_group,
    }


def decode_cli_config(call):
    """作业平台传输层 base64 之内还有一层 base64，才是脚本读到的 $1"""
    return json.loads(base64.b64decode(base64.b64decode(call.kwargs["script_param"])))


def host_states(execution, *fields):
    return list(
        ActiveProfilingHostExecution.objects.filter(execution_id=execution.id)
        .order_by("bk_host_id")
        .values_list("bk_host_id", *fields)
    )


def beat_task(task_id, bk_host_id=456, **overrides):
    """下发给 Beat 的单机 task，三类执行都带 task_id"""
    return {
        "schedule": TASK_SUBMIT_REQUEST["schedule"],
        "collector_config": TASK_SUBMIT_REQUEST["collector_config"],
        "resource_guard_config": RESOURCE_GUARD_CONFIG,
        "task_id": task_id,
        "bk_tenant_id": "system",
        "bk_biz_id": 2,
        "name": TASK_SUBMIT_REQUEST["name"],
        "creator": "admin",
        "collection_method": "java",
        "collection_type": "java_cpu",
        "event_data_id": 555,
        "profile_data_id": 777,
        "profile_app_name": BUILTIN_PROFILING_APP_NAME,
        "profile_service_name": "active_allocation",
        "bk_host_id": bk_host_id,
        "process_selector": {"type": "pid_file", "pid_path": "/var/run/demo.pid"},
        **overrides,
    }


@pytest.mark.django_db(databases="__all__")
def test_immediate_creates_rows_then_dispatches_with_execution_id_as_task_id(deploy_apis):
    result = SubmitActiveProfilingTaskResource().request(IMMEDIATE_REQUEST)

    execution = ActiveProfilingExecution.objects.get(bk_biz_id=2, schedule_type="immediate")
    assert execution.task_id == execution.id
    # 返回执行行 id 作为 task_id，调用方可据此精确定位同一毫秒的多次立即执行
    assert result == {"task_id": execution.id}
    assert (execution.scheduled_at, execution.task_name, execution.creator) == (
        1788310800000,
        "java-cpu-daily",
        "admin",
    )
    # 执行配置是提交的完整配置，target_config 含全部目标主机
    assert execution.config == {
        "schedule": IMMEDIATE_SCHEDULE,
        "collector_config": {"duration_sec": 30},
        "resource_guard_config": RESOURCE_GUARD_CONFIG,
        "target_config": TWO_HOSTS_TARGET_CONFIG,
        "process_selector": PROCESS_SELECTOR,
    }

    job_calls = deploy_apis["job"].call_args_list
    assert [call.kwargs["target_server"] for call in job_calls] == [{"host_id_list": [456]}, {"host_id_list": [457]}]
    assert base64.b64decode(job_calls[0].kwargs["script_content"]).decode() == (
        'echo "$1" | base64 -d | /usr/local/gse/plugins/bin/bkmonitorbeat '
        "-c /usr/local/gse/plugins/etc/bkmonitorbeat.conf -active-profile-run\n"
    )
    assert decode_cli_config(job_calls[0]) == beat_task(execution.id, schedule=IMMEDIATE_SCHEDULE)

    # 作业受理后主机行由占位行直接更新为 started，不再上报 Event，执行行随之重算
    assert host_states(execution, "ip", "status", "started_at", "event_time") == [
        (456, "127.0.0.1", "running", DISPATCH_NOW_MS, DISPATCH_NOW_MS),
        (457, "fd00::9", "running", DISPATCH_NOW_MS, DISPATCH_NOW_MS),
    ]
    execution.refresh_from_db()
    assert (execution.execution_status, execution.status_summary, execution.target_count, execution.started_at) == (
        "running",
        {"running": 2},
        2,
        DISPATCH_NOW_MS,
    )


@pytest.mark.django_db(databases="__all__")
def test_immediate_job_failure_writes_failed_host_and_continues(deploy_apis):
    submit_job = deploy_apis["job"].side_effect

    def fail_first_host(**kwargs):
        if kwargs["target_server"]["host_id_list"] == [456]:
            raise BKAPIError(system_name="bk-job", url="", result={"message": "agent not ready"})
        return submit_job(**kwargs)

    deploy_apis["job"].side_effect = fail_first_host

    SubmitActiveProfilingTaskResource().request(IMMEDIATE_REQUEST)

    # 下发失败的主机不会再有采集端的 finished，直接写失败终态
    execution = ActiveProfilingExecution.objects.get(bk_biz_id=2, schedule_type="immediate")
    (failed_host, running_host) = host_states(execution, "status", "error_type", "started_at", "finished_at", "message")
    assert failed_host[:5] == (456, "failed", "dispatch_failed", DISPATCH_NOW_MS, DISPATCH_NOW_MS)
    assert "agent not ready" in failed_host[5]
    assert running_host[:2] == (457, "running")
    execution.refresh_from_db()
    assert (execution.execution_status, execution.status_summary) == ("running", {"failed": 1, "running": 1})


@pytest.mark.django_db(databases="__all__")
def test_immediate_keeps_dispatching_when_host_write_fails(deploy_apis, mocker):
    mocker.patch.object(
        ActiveProfilingExecutionWriter, "write_started", autospec=True, side_effect=RuntimeError("db gone")
    )

    result = SubmitActiveProfilingTaskResource().request(IMMEDIATE_REQUEST)

    # 写库失败只记日志，其余主机照常下发；主机保留占位行，终态由采集端的 finished 经 BMW 补上
    assert deploy_apis["job"].call_count == 2
    execution = ActiveProfilingExecution.objects.get(bk_biz_id=2, schedule_type="immediate")
    assert result == {"task_id": execution.id}
    assert host_states(execution, "status", "started_at", "event_time", "unknown_at") == [
        (456, "running", None, 0, 1788310800000 + 330 * 1000),
        (457, "running", None, 0, 1788310800000 + 330 * 1000),
    ]


@pytest.mark.django_db(databases="__all__")
def test_immediate_requires_enabled_biz_before_creating_rows(deploy_apis):
    deploy_apis["profile_datasource"].objects.filter.return_value.first.return_value = None

    with pytest.raises(ValueError):
        SubmitActiveProfilingTaskResource().request(IMMEDIATE_REQUEST)

    assert not ActiveProfilingExecution.objects.exists()
    deploy_apis["job"].assert_not_called()


def create_plan(bk_biz_id=2, **fields):
    return ActiveProfilingTask.objects.create(
        bk_biz_id=bk_biz_id, name="java-cpu-daily", collection_method="java", collection_type="java_cpu", **fields
    )


@pytest.mark.django_db(databases="__all__")
def test_immediate_from_plan_records_source_task_and_keeps_own_task_id(deploy_apis):
    # 停用的计划也可以立即执行
    plan = create_plan(is_enabled=False)

    result = SubmitActiveProfilingTaskResource().request({**IMMEDIATE_REQUEST, "source_task_id": plan.id})

    execution = ActiveProfilingExecution.objects.get(bk_biz_id=2, schedule_type="immediate")
    # 触发计划另记一列；task_id 仍是执行行自己的 id，下发给采集端的执行键不变
    assert (execution.source_task_id, execution.task_id) == (plan.id, execution.id)
    assert result == {"task_id": execution.id}
    assert decode_cli_config(deploy_apis["job"].call_args_list[0]) == beat_task(
        execution.id, schedule=IMMEDIATE_SCHEDULE
    )


@pytest.mark.django_db(databases="__all__")
def test_immediate_without_plan_leaves_source_task_empty(deploy_apis):
    SubmitActiveProfilingTaskResource().request(IMMEDIATE_REQUEST)

    assert ActiveProfilingExecution.objects.get(bk_biz_id=2).source_task_id is None


@pytest.mark.django_db(databases="__all__")
def test_immediate_keeps_source_task_of_deleted_plan(deploy_apis):
    plan = create_plan()
    ActiveProfilingTask.origin_objects.filter(id=plan.id).update(is_deleted=True)

    # 重新采集已删除计划的历史执行：删除计划不阻止采集，仍关联原计划
    SubmitActiveProfilingTaskResource().request({**IMMEDIATE_REQUEST, "source_task_id": plan.id})

    assert ActiveProfilingExecution.objects.get(bk_biz_id=2).source_task_id == plan.id


@pytest.mark.django_db(databases="__all__")
def test_immediate_rejects_unknown_source_task_before_creating_rows(deploy_apis):
    other_biz_plan = create_plan(bk_biz_id=3)

    # 其他业务的、不存在的计划不能关联
    for source_task_id in (other_biz_plan.id, other_biz_plan.id + 1000):
        with pytest.raises(ValueError):
            SubmitActiveProfilingTaskResource().request({**IMMEDIATE_REQUEST, "source_task_id": source_task_id})

    assert not ActiveProfilingExecution.objects.exists()
    deploy_apis["job"].assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_source_task_only_accepted_with_immediate(deploy_apis):
    plan = create_plan()

    with pytest.raises(CustomException):
        SubmitActiveProfilingTaskResource().request({**TASK_SUBMIT_REQUEST, "source_task_id": plan.id})
    with pytest.raises(CustomException):
        EditActiveProfilingTaskResource().request(
            {**TASK_SUBMIT_REQUEST, "task_id": plan.id, "source_task_id": plan.id}
        )


def create_running_execution(hosts, schedule_type="cron", task_id=123, scheduled_at=DISPATCH_NOW_MS - 60 * 1000):
    execution = ActiveProfilingExecution.objects.create(
        bk_biz_id=2,
        schedule_type=schedule_type,
        task_id=task_id,
        scheduled_at=scheduled_at,
        task_name="java-cpu-daily",
        creator="admin",
        collection_method="java",
        collection_type="java_cpu",
        execution_status="running",
        target_count=len(hosts),
        config={"collector_config": {"duration_sec": 30}},
    )
    for host in hosts:
        ActiveProfilingHostExecution.objects.create(
            execution_id=execution.id, bk_biz_id=2, scheduled_at=scheduled_at, **host
        )
    return execution


# 456 已开始采集，457 还没有任何 Event 的占位行，458 已成功结束
CANCEL_HOSTS = [
    {
        "bk_host_id": 456,
        "ip": "127.0.0.1",
        "status": "running",
        "started_at": DISPATCH_NOW_MS - 50000,
        "event_time": DISPATCH_NOW_MS,
    },
    {"bk_host_id": 457, "ip": "127.0.0.2", "status": "running", "event_time": 0},
    {
        "bk_host_id": 458,
        "ip": "127.0.0.3",
        "status": "succeed",
        "started_at": DISPATCH_NOW_MS - 50000,
        "finished_at": DISPATCH_NOW_MS - 20000,
        "event_time": DISPATCH_NOW_MS - 20000,
    },
]


def cancel_request(execution, *bk_host_ids, **overrides):
    ips = {host["bk_host_id"]: host["ip"] for host in CANCEL_HOSTS}
    return {
        "bk_biz_id": 2,
        "task_id": execution.task_id,
        "scheduled_at": execution.scheduled_at,
        "hosts": [{"bk_host_id": bk_host_id, "ip": ips.get(bk_host_id, "127.0.1.10")} for bk_host_id in bk_host_ids],
        **overrides,
    }


@pytest.mark.django_db(databases="__all__")
def test_cancel_dispatches_running_hosts_and_writes_cancelled(deploy_apis):
    execution = create_running_execution(CANCEL_HOSTS)

    assert CancelActiveProfilingExecutionResource().request(cancel_request(execution, 456, 457, 458)) is None

    job_calls = deploy_apis["job"].call_args_list
    assert [call.kwargs["target_server"] for call in job_calls] == [{"host_id_list": [456]}, {"host_id_list": [457]}]
    assert decode_cli_config(job_calls[0]) == {
        "bk_tenant_id": "system",
        "bk_biz_id": 2,
        "task_id": 123,
        "schedule_type": "cron",
        "scheduled_at": execution.scheduled_at,
        "bk_host_id": 456,
    }
    # 只改仍为 running 的主机行，event_time 不变，之后真实的 finished 会覆盖
    assert host_states(execution, "status", "finished_at", "event_time") == [
        (456, "cancelled", DISPATCH_NOW_MS, DISPATCH_NOW_MS),
        (457, "cancelled", DISPATCH_NOW_MS, 0),
        (458, "succeed", DISPATCH_NOW_MS - 20000, DISPATCH_NOW_MS - 20000),
    ]
    # 取消人只写到这次取消的主机行
    assert host_states(execution, "cancelled_by") == [(456, "admin"), (457, "admin"), (458, None)]
    execution.refresh_from_db()
    assert (execution.execution_status, execution.status_summary, execution.finished_at) == (
        "partial_succeed",
        {"cancelled": 2, "succeed": 1},
        DISPATCH_NOW_MS,
    )


@pytest.mark.django_db(databases="__all__")
def test_cancel_writes_placeholder_even_if_dispatch_fails(deploy_apis):
    execution = create_running_execution(CANCEL_HOSTS)
    deploy_apis["job"].side_effect = BKAPIError(system_name="bk-job", url="", result={})

    # 上报过 Event 的主机下发失败要报错重试；占位行没有证据表明在采集，仍写 cancelled
    with pytest.raises(ValueError, match="127.0.0.1"):
        CancelActiveProfilingExecutionResource().request(cancel_request(execution, 456, 457))

    assert host_states(execution, "status") == [(456, "running"), (457, "cancelled"), (458, "succeed")]


@pytest.mark.django_db(databases="__all__")
def test_cancel_rejects_host_outside_execution(deploy_apis):
    execution = create_running_execution(CANCEL_HOSTS)

    with pytest.raises(ValueError, match="127.0.1.10"):
        CancelActiveProfilingExecutionResource().request(cancel_request(execution, 456, 999))

    deploy_apis["job"].assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_cancel_accepts_hosts_without_ip(deploy_apis):
    """执行时 CMDB 取不到 IP 的主机执行记录里 IP 为空，取消按主机 ID 下发；报错文案用主机 ID 代替 IP"""
    execution = create_running_execution(CANCEL_HOSTS)
    request = cancel_request(execution, 456, 457)
    for host in request["hosts"]:
        host["ip"] = ""
    deploy_apis["job"].side_effect = BKAPIError(system_name="bk-job", url="", result={})

    with pytest.raises(ValueError, match="456"):
        CancelActiveProfilingExecutionResource().request(request)
    assert host_states(execution, "status") == [(456, "running"), (457, "cancelled"), (458, "succeed")]

    request["hosts"] = [{"bk_host_id": 999}]
    with pytest.raises(ValueError, match="999"):
        CancelActiveProfilingExecutionResource().request(request)


@pytest.mark.django_db(databases="__all__")
def test_cancel_locates_immediate_without_task_id(deploy_apis):
    execution = create_running_execution(CANCEL_HOSTS[:1], schedule_type="immediate", task_id=30521)
    request = cancel_request(execution, 456)
    del request["task_id"]

    CancelActiveProfilingExecutionResource().request(request)

    payload = decode_cli_config(deploy_apis["job"].call_args)
    assert (payload["schedule_type"], payload["task_id"]) == ("immediate", 30521)


@pytest.mark.django_db(databases="__all__")
def test_cancel_records_operator_after_finished_landed(deploy_apis):
    """下发与写库之间真实 finished 已落库：终态不动，只补取消人；已有取消人的不覆盖"""
    finished = {"status": "cancelled", "finished_at": DISPATCH_NOW_MS - 1000, "event_time": DISPATCH_NOW_MS - 1000}
    execution = create_running_execution(
        [
            {**CANCEL_HOSTS[0], **finished},
            {**CANCEL_HOSTS[1], **finished, "cancelled_by": "other"},
            CANCEL_HOSTS[2],
        ]
    )

    ActiveProfilingExecutionWriter(execution).cancel_hosts([456, 457, 458], DISPATCH_NOW_MS, "admin")

    assert host_states(execution, "status", "finished_at", "cancelled_by") == [
        (456, "cancelled", DISPATCH_NOW_MS - 1000, "admin"),
        (457, "cancelled", DISPATCH_NOW_MS - 1000, "other"),
        (458, "succeed", DISPATCH_NOW_MS - 20000, None),
    ]


@pytest.mark.django_db(databases="__all__")
def test_saas_writes_never_regress_finished_host(deploy_apis):
    """BMW 已写入更新的终态时，SaaS 的受理与下发失败写入都跳过"""
    execution = create_running_execution([{**CANCEL_HOSTS[2], "bk_host_id": 456, "event_time": DISPATCH_NOW_MS + 1000}])
    writer = ActiveProfilingExecutionWriter(execution)

    writer.write_started(456, DISPATCH_NOW_MS)
    writer.write_dispatch_failed(456, DISPATCH_NOW_MS, "agent not ready")

    assert host_states(execution, "status", "event_time") == [(456, "succeed", DISPATCH_NOW_MS + 1000)]


def create_planned_task(**overrides):
    request = {**TASK_SUBMIT_REQUEST, **overrides}
    result = SubmitActiveProfilingTaskResource().request(request)
    task = ActiveProfilingTask.objects.get(bk_biz_id=request["bk_biz_id"], name=request["name"])
    # 计划提交返回计划 ID
    assert result == {"task_id": task.id}
    return task


def sent_host_tasks(call):
    return call.kwargs["steps"][0]["params"]["context"]["host_tasks"]


@pytest.mark.django_db(databases="__all__")
def test_submit_planned_task_persists_and_deploys_with_task_id(deploy_apis):
    task = create_planned_task()

    assert (task.collection_type, task.schedule, task.process_selector) == (
        "java_cpu",
        TASK_SUBMIT_REQUEST["schedule"],
        PROCESS_SELECTOR,
    )
    assert (task.deployment_status, task.subscription_id, task.is_enabled) == ("success", 9001, True)
    kwargs = deploy_apis["create"].call_args.kwargs
    assert kwargs["bk_tenant_id"] == "system"
    step = kwargs["steps"][0]
    assert step["config"] == {
        "plugin_name": "bkmonitorbeat",
        "plugin_version": "latest",
        "config_templates": [{"name": "bkmonitorbeat_active_profile.conf", "version": "latest"}],
    }
    assert step["params"]["context"] == {
        "host_tasks": {"456": [beat_task(task.id, creator=task.create_user)]},
        "target_hosts": [{"bk_host_id": 456, "ip": "127.0.0.1"}],
    }
    deploy_apis["switch"].assert_called_once_with(bk_tenant_id="system", subscription_id=9001, action="enable")


@pytest.mark.django_db(databases="__all__")
def test_submit_rejects_duplicated_name_in_same_biz(deploy_apis):
    create_planned_task()

    with pytest.raises(ValueError):
        SubmitActiveProfilingTaskResource().request(TASK_SUBMIT_REQUEST)


@pytest.mark.django_db(databases="__all__")
def test_list_tasks_returns_tasks_and_paginates(deploy_apis, mocker):
    mocker.patch("apm.resources.time.time", return_value=1788310800)
    task = create_planned_task()
    create_planned_task(name="java-cpu-hourly")
    create_planned_task(bk_biz_id=3, name="other-biz")

    result = ListActiveProfilingTasksResource().request({"bk_biz_id": 2, "page": 2, "page_size": 1})

    assert (result["page"], result["page_size"], result["total"]) == (2, 1, 2)
    assert result["data"] == [
        {
            "task_id": task.id,
            "task_status": "enabled",
            "deployment_status": "success",
            "creator": task.create_user,
            "updated_at": int(ActiveProfilingTask.objects.get(id=task.id).update_time.timestamp() * 1000),
            **{field: TASK_SUBMIT_REQUEST[field] for field in ActiveProfilingTask.CONFIG_FIELDS},
        }
    ]


@pytest.mark.parametrize(
    ("deployment_status", "schedule", "now_sec", "expected"),
    [
        ("success", TASK_SUBMIT_REQUEST["schedule"], 1788915600 + 1, "outdate"),
        ("success", {"type": "once_at", "execute_at": 1788310800000}, 1788310800 + 1, "outdate"),
        ("success", {"type": "cron", "cron_expression": "0 */2 * * *"}, 1788915600 + 1, "success"),
        ("failed", TASK_SUBMIT_REQUEST["schedule"], 1788915600 + 1, "failed"),
    ],
)
def test_list_tasks_displays_expired_only_for_finished_successful_schedules(
    mocker, deployment_status, schedule, now_sec, expected
):
    mocker.patch("apm.resources.time.time", return_value=now_sec)
    task = SimpleNamespace(deployment_status=deployment_status, schedule=schedule)

    assert ListActiveProfilingTasksResource._display_deployment_status(task) == expected


@pytest.mark.django_db(databases="__all__")
def test_edit_task_updates_in_place_and_redeploys(deploy_apis):
    task = create_planned_task()

    EditActiveProfilingTaskResource().request(
        {**TASK_SUBMIT_REQUEST, "task_id": task.id, "name": "java-cpu-hourly", "target_config": TWO_HOSTS_TARGET_CONFIG}
    )

    task.refresh_from_db()
    assert (task.name, task.deployment_status) == ("java-cpu-hourly", "success")
    kwargs = deploy_apis["update"].call_args.kwargs
    assert (kwargs["subscription_id"], kwargs["scope"]["nodes"]) == (9001, TWO_HOSTS_TARGET_CONFIG["nodes"])
    assert set(sent_host_tasks(deploy_apis["update"].call_args)) == {"456", "457"}


@pytest.mark.django_db(databases="__all__")
@pytest.mark.filterwarnings("ignore:DateTimeField.*received a naive datetime:RuntimeWarning")
def test_switch_then_delete_task(deploy_apis):
    task = create_planned_task()

    with pytest.raises(ValueError):
        DeleteActiveProfilingTaskResource().request({"bk_biz_id": 2, "task_id": task.id})

    SwitchActiveProfilingTaskResource().request({"bk_biz_id": 2, "task_id": task.id, "enabled": False})
    task.refresh_from_db()
    assert (task.is_enabled, task.deployment_status) == (False, "success")
    assert deploy_apis["run"].call_args.kwargs["actions"] == {"bkmonitorbeat_active_profile": "STOP"}

    DeleteActiveProfilingTaskResource().request({"bk_biz_id": 2, "task_id": task.id})
    assert deploy_apis["run"].call_args.kwargs["actions"] == {"bkmonitorbeat_active_profile": "UNINSTALL_AND_DELETE"}
    assert ActiveProfilingTask.origin_objects.filter(id=task.id, is_deleted=True).exists()
    # 软删后名称可复用
    create_planned_task()


@pytest.mark.django_db(databases="__all__")
def test_task_operations_reject_other_biz_task(deploy_apis):
    task = create_planned_task()

    with pytest.raises(ValueError):
        SwitchActiveProfilingTaskResource().request({"bk_biz_id": 3, "task_id": task.id, "enabled": False})


UPGRADE_MODULE = "apm.core.handlers.profile.active_profiling_upgrade"
UPGRADE_JOB_ID = 3001
UPGRADE_TIMEOUT_SEC = 600
UPGRADE_IMMEDIATE_REQUEST = {**IMMEDIATE_REQUEST, "upgrade_host_ids": [456]}


@pytest.fixture
def upgrade_apis(deploy_apis, mocker):
    """节点管理的插件升级与异步任务投递；升级任务 ID 从 3001 递增，结果由 set_job 指定"""
    mocker.patch(f"{HANDLER_MODULE}.set_local_tenant_id")
    mocker.patch(f"{HANDLER_MODULE}.bk_biz_id_to_bk_tenant_id", return_value="system")
    mocker.patch(f"{UPGRADE_MODULE}.settings", SimpleNamespace(ACTIVE_PROFILING_PLUGIN_VERSION="3.73.5016"))
    clock = mocker.patch(f"{UPGRADE_MODULE}.time").time
    clock.return_value = DISPATCH_NOW_MS / 1000
    job_ids = itertools.count(UPGRADE_JOB_ID)
    caches["default"].clear()
    redis_client = fakeredis.FakeRedis()
    mocker.patch(f"{UPGRADE_MODULE}.ApmCacheHandler.get_redis_client", return_value=redis_client)
    yield {
        **deploy_apis,
        "clock": clock,
        "redis": redis_client,
        "operate": mocker.patch(
            "core.drf_resource.api.node_man.plugin_operate", side_effect=lambda **__: {"job_id": next(job_ids)}
        ),
        "job_detail": mocker.patch("core.drf_resource.api.node_man.job_detail"),
        "dispatch_later": mocker.patch("apm.task.tasks.dispatch_active_profiling_after_upgrade.apply_async"),
        "deploy_later": mocker.patch("apm.task.tasks.deploy_active_profiling_after_upgrade.apply_async"),
    }
    caches["default"].clear()


def set_job(upgrade_apis, status, **host_statuses):
    """host_statuses 形如 h456=("SUCCESS", "执行成功")"""
    upgrade_apis["job_detail"].side_effect = None
    upgrade_apis["job_detail"].return_value = {
        "status": status,
        "list": [
            {"bk_host_id": int(name[1:]), "status": host_status, "status_display": display}
            for name, (host_status, display) in host_statuses.items()
        ],
    }


def run_later(upgrade_apis, name):
    """执行最近一次投递的异步任务，返回它是否又投递了下一次"""
    task = {
        "dispatch_later": dispatch_active_profiling_after_upgrade,
        "deploy_later": deploy_active_profiling_after_upgrade,
    }[name]
    scheduled = upgrade_apis[name]
    count = scheduled.call_count
    task(*scheduled.call_args.kwargs["args"])
    return scheduled.call_count > count


def submit_upgrading_immediate(request=UPGRADE_IMMEDIATE_REQUEST):
    task_id = SubmitActiveProfilingTaskResource().request(request)["task_id"]
    return ActiveProfilingExecution.objects.get(id=task_id)


def job_hosts(call_mock):
    return [call.kwargs["target_server"]["host_id_list"][0] for call in call_mock.call_args_list]


@pytest.mark.django_db(databases="__all__")
def test_immediate_dispatches_low_version_host_after_upgrade(upgrade_apis):
    execution = submit_upgrading_immediate()

    # 版本满足的主机不等升级，直接下发；其余只提交升级，占位行推迟转为 unknown 的时间
    assert job_hosts(upgrade_apis["job"]) == [457]
    upgrade_apis["operate"].assert_called_once_with(
        bk_tenant_id="system",
        job_type="MAIN_INSTALL_PLUGIN",
        plugin_params={"name": "bkmonitorbeat", "version": "3.73.5016"},
        bk_host_id=[456],
    )
    assert host_states(execution, "status", "started_at", "event_time", "unknown_at", "message") == [
        (
            456,
            "running",
            None,
            0,
            1788310800000 + (330 + UPGRADE_TIMEOUT_SEC) * 1000,
            "正在升级 bkmonitorbeat，完成后开始采集",
        ),
        (457, "running", DISPATCH_NOW_MS, DISPATCH_NOW_MS, DISPATCH_NOW_MS + 330 * 1000, ""),
    ]
    deadline = DISPATCH_NOW_MS // 1000 + UPGRADE_TIMEOUT_SEC
    upgrade_apis["dispatch_later"].assert_called_once_with(
        args=(execution.id, {UPGRADE_JOB_ID: [456]}, deadline), countdown=10
    )

    set_job(upgrade_apis, "RUNNING", h456=("RUNNING", "正在 安装插件包"))
    assert run_later(upgrade_apis, "dispatch_later") is True
    assert job_hosts(upgrade_apis["job"]) == [457]

    set_job(upgrade_apis, "SUCCESS", h456=("SUCCESS", "执行成功"))
    assert run_later(upgrade_apis, "dispatch_later") is False
    # 异步任务由执行行还原配置，下发内容与不升级时一致
    assert job_hosts(upgrade_apis["job"]) == [457, 456]
    assert decode_cli_config(upgrade_apis["job"].call_args) == beat_task(execution.id, schedule=IMMEDIATE_SCHEDULE)
    assert host_states(execution, "status", "started_at", "unknown_at", "message")[0] == (
        456,
        "running",
        DISPATCH_NOW_MS,
        DISPATCH_NOW_MS + 330 * 1000,
        "",
    )
    assert upgrade_apis["job_detail"].call_args.kwargs == {
        "bk_tenant_id": "system",
        "id": UPGRADE_JOB_ID,
        "page": 1,
        "pagesize": -1,
    }

    # 异步任务重复执行时不再下发
    run_later(upgrade_apis, "dispatch_later")
    assert job_hosts(upgrade_apis["job"]) == [457, 456]


@pytest.mark.parametrize(
    ("job_status", "hosts", "reason"),
    [
        ("FAILED", {"h456": ("FAILED", "安装插件包 失败")}, "安装插件包 失败"),
        # 被部署策略管控的主机全部忽略时，节点管理的任务状态是成功
        ("SUCCESS", {"h456": ("IGNORED", "已被策略【beat-policy】抑制")}, "已被策略【beat-policy】抑制"),
        ("SUCCESS", {}, "节点管理没有执行该主机的升级"),
    ],
)
@pytest.mark.django_db(databases="__all__")
def test_immediate_marks_host_failed_when_upgrade_fails(upgrade_apis, job_status, hosts, reason):
    execution = submit_upgrading_immediate()
    set_job(upgrade_apis, job_status, **hosts)

    assert run_later(upgrade_apis, "dispatch_later") is False

    assert job_hosts(upgrade_apis["job"]) == [457]
    failed_host, running_host = host_states(execution, "status", "error_type", "message")
    assert failed_host == (456, "failed", "upgrade_failed", f"bkmonitorbeat 升级失败（节点管理任务 3001）：{reason}")
    assert running_host[:2] == (457, "running")
    execution.refresh_from_db()
    assert execution.status_summary == {"failed": 1, "running": 1}


@pytest.mark.django_db(databases="__all__")
def test_immediate_dispatches_each_host_once_upgraded(upgrade_apis):
    execution = submit_upgrading_immediate({**IMMEDIATE_REQUEST, "upgrade_host_ids": [456, 457]})
    set_job(upgrade_apis, "RUNNING", h456=("RUNNING", "正在 下发安装包"), h457=("SUCCESS", "执行成功"))

    assert run_later(upgrade_apis, "dispatch_later") is True

    # 先升级完的先采集，继续等的只剩没完成的主机
    assert job_hosts(upgrade_apis["job"]) == [457]
    assert upgrade_apis["dispatch_later"].call_args.kwargs["args"][:2] == (execution.id, {UPGRADE_JOB_ID: [456]})


@pytest.mark.django_db(databases="__all__")
def test_immediate_keeps_waiting_when_job_query_fails_until_timeout(upgrade_apis):
    execution = submit_upgrading_immediate()
    upgrade_apis["job_detail"].side_effect = RuntimeError("nodeman error")
    assert run_later(upgrade_apis, "dispatch_later") is True

    # 任务刚提交时结果里还没有主机，继续等
    set_job(upgrade_apis, "PENDING")
    assert run_later(upgrade_apis, "dispatch_later") is True

    upgrade_apis["clock"].return_value = DISPATCH_NOW_MS / 1000 + UPGRADE_TIMEOUT_SEC + 1
    assert run_later(upgrade_apis, "dispatch_later") is False
    assert host_states(execution, "status", "error_type", "message")[0] == (
        456,
        "failed",
        "upgrade_failed",
        "bkmonitorbeat 升级失败（节点管理任务 3001）：等待超时",
    )


@pytest.mark.django_db(databases="__all__")
def test_immediate_cancelled_during_upgrade_is_not_dispatched(upgrade_apis):
    execution = submit_upgrading_immediate()
    CancelActiveProfilingExecutionResource().request(cancel_request(execution, 456))
    upgrade_apis["job"].reset_mock()
    set_job(upgrade_apis, "SUCCESS", h456=("SUCCESS", "执行成功"))

    assert run_later(upgrade_apis, "dispatch_later") is False

    upgrade_apis["job"].assert_not_called()
    assert host_states(execution, "status")[0] == (456, "cancelled")


@pytest.mark.django_db(databases="__all__")
def test_immediate_marks_host_failed_when_upgrade_cannot_be_submitted(upgrade_apis):
    upgrade_apis["operate"].side_effect = BKAPIError(system_name="bk-nodeman", url="", result={"message": "denied"})

    execution = submit_upgrading_immediate()

    # 其余主机照常采集；原始异常只进日志
    assert job_hosts(upgrade_apis["job"]) == [457]
    upgrade_apis["dispatch_later"].assert_not_called()
    assert host_states(execution, "status", "error_type", "message")[0] == (
        456,
        "failed",
        "upgrade_failed",
        "bkmonitorbeat 升级任务提交失败，请稍后重试",
    )


@pytest.mark.django_db(databases="__all__")
def test_host_being_upgraded_reuses_the_running_job(upgrade_apis):
    submit_upgrading_immediate()
    second = submit_upgrading_immediate({**IMMEDIATE_REQUEST, "upgrade_host_ids": [456, 457]})

    # 456 正在升级，第二次提交只为 457 新建升级任务，两个任务都要等
    assert [call.kwargs["bk_host_id"] for call in upgrade_apis["operate"].call_args_list] == [[456], [457]]
    assert upgrade_apis["dispatch_later"].call_args.kwargs["args"][:2] == (
        second.id,
        {UPGRADE_JOB_ID: [456], UPGRADE_JOB_ID + 1: [457]},
    )

    # 失败的任务不再沿用，重新提交会重新升级
    set_job(upgrade_apis, "FAILED", h456=("FAILED", "安装插件包 失败"), h457=("FAILED", "安装插件包 失败"))
    run_later(upgrade_apis, "dispatch_later")
    submit_upgrading_immediate()
    assert upgrade_apis["operate"].call_args.kwargs["bk_host_id"] == [456]


@pytest.mark.django_db(databases="__all__")
def test_stale_failure_keeps_the_newer_upgrade_of_same_host(upgrade_apis):
    # 计划等 456、457 两台，456 失败、457 仍在升级，每轮都会再次查到 456 的失败
    create_planned_task(target_config=TWO_HOSTS_TARGET_CONFIG, upgrade_host_ids=[456, 457])
    set_job(upgrade_apis, "RUNNING", h456=("FAILED", "安装插件包 失败"), h457=("RUNNING", "正在 安装插件包"))
    assert run_later(upgrade_apis, "deploy_later") is True

    submit_upgrading_immediate()
    assert run_later(upgrade_apis, "deploy_later") is True

    # 456 已重新提交升级，旧任务的失败不能清掉新任务的登记，再次提交沿用新任务
    submit_upgrading_immediate()
    assert [call.kwargs["bk_host_id"] for call in upgrade_apis["operate"].call_args_list] == [[456, 457], [456]]
    assert upgrade_apis["dispatch_later"].call_args.kwargs["args"][1] == {UPGRADE_JOB_ID + 1: [456]}


@pytest.mark.django_db(databases="__all__")
def test_upgrade_is_submitted_under_lock(upgrade_apis):
    locked = []
    upgrade_apis["operate"].side_effect = lambda **__: locked.append(upgrade_apis["redis"].keys()) or {"job_id": 1}

    submit_upgrading_immediate()

    assert locked == [[b"apm.tasks.active_profiling_beat_upgrade.bk_tenant_id_system"]]
    assert upgrade_apis["redis"].keys() == []


@pytest.mark.django_db(databases="__all__")
def test_host_cancelled_while_others_are_dispatched_is_skipped(upgrade_apis):
    execution = submit_upgrading_immediate({**IMMEDIATE_REQUEST, "upgrade_host_ids": [456, 457]})
    set_job(upgrade_apis, "SUCCESS", h456=("SUCCESS", "执行成功"), h457=("SUCCESS", "执行成功"))

    def cancel_next_host(**__):
        ActiveProfilingHostExecution.objects.filter(execution_id=execution.id, bk_host_id=457).update(
            status="cancelled"
        )

    upgrade_apis["job"].side_effect = cancel_next_host
    run_later(upgrade_apis, "dispatch_later")

    assert job_hosts(upgrade_apis["job"]) == [456]
    assert host_states(execution, "status")[1] == (457, "cancelled")


@pytest.mark.django_db(databases="__all__")
def test_host_cancelled_while_querying_failed_upgrade_stays_cancelled(upgrade_apis):
    execution = submit_upgrading_immediate()

    def cancel_then_fail(**__):
        ActiveProfilingHostExecution.objects.filter(execution_id=execution.id, bk_host_id=456).update(
            status="cancelled"
        )
        return {
            "status": "FAILED",
            "list": [{"bk_host_id": 456, "status": "FAILED", "status_display": "安装插件包 失败"}],
        }

    upgrade_apis["job_detail"].side_effect = cancel_then_fail
    run_later(upgrade_apis, "dispatch_later")

    assert host_states(execution, "status")[0] == (456, "cancelled")


@pytest.mark.parametrize("request_cls", [SubmitActiveProfilingTaskResource, EditActiveProfilingTaskResource])
def test_upgrade_hosts_must_belong_to_target(request_cls):
    serializer = request_cls.RequestSerializer(data={**TASK_SUBMIT_REQUEST, "task_id": 1, "upgrade_host_ids": [999]})

    assert not serializer.is_valid()


def create_upgrading_plan(upgrade_apis, **overrides):
    task = create_planned_task(target_config=TWO_HOSTS_TARGET_CONFIG, upgrade_host_ids=[456], **overrides)
    # 升级期间计划保持部署中，还没有建订阅
    assert (task.deployment_status, task.subscription_id) == ("deploying", 0)
    upgrade_apis["create"].assert_not_called()
    return task


@pytest.mark.django_db(databases="__all__")
def test_plan_is_deployed_after_all_upgrades_end(upgrade_apis):
    task = create_upgrading_plan(upgrade_apis)

    set_job(upgrade_apis, "RUNNING", h456=("RUNNING", "正在 安装插件包"))
    assert run_later(upgrade_apis, "deploy_later") is True
    upgrade_apis["create"].assert_not_called()

    set_job(upgrade_apis, "SUCCESS", h456=("SUCCESS", "执行成功"))
    assert run_later(upgrade_apis, "deploy_later") is False
    task.refresh_from_db()
    assert (task.deployment_status, task.subscription_id) == ("success", 9001)
    assert set(sent_host_tasks(upgrade_apis["create"].call_args)) == {"456", "457"}

    # 下发后计划已更新，异步任务重复执行时不会再下发
    run_later(upgrade_apis, "deploy_later")
    upgrade_apis["create"].assert_called_once()
    upgrade_apis["update"].assert_not_called()


@pytest.mark.parametrize(
    ("upgrade_host_ids", "expected"),
    [([456], ("success", 9001)), ([456, 457], ("failed", 0))],
)
@pytest.mark.django_db(databases="__all__")
def test_plan_fails_only_when_every_host_failed_to_upgrade(upgrade_apis, upgrade_host_ids, expected):
    task = create_planned_task(target_config=TWO_HOSTS_TARGET_CONFIG, upgrade_host_ids=upgrade_host_ids)
    set_job(upgrade_apis, "FAILED", h456=("FAILED", "安装插件包 失败"), h457=("FAILED", "安装插件包 失败"))

    assert run_later(upgrade_apis, "deploy_later") is False

    task.refresh_from_db()
    assert (task.deployment_status, task.subscription_id) == expected


@pytest.mark.django_db(databases="__all__")
def test_plan_marked_failed_when_upgrade_cannot_be_submitted(upgrade_apis):
    upgrade_apis["operate"].side_effect = RuntimeError("nodeman error")

    task = create_planned_task(upgrade_host_ids=[456])

    assert task.deployment_status == "failed"
    upgrade_apis["deploy_later"].assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_plan_retries_after_unexpected_error_and_fails_after_deadline(upgrade_apis, mocker):
    task = create_upgrading_plan(upgrade_apis)
    set_job(upgrade_apis, "SUCCESS", h456=("SUCCESS", "执行成功"))
    mocker.patch(f"{HANDLER_MODULE}.bk_biz_id_to_bk_tenant_id", side_effect=RuntimeError("db error"))

    # 到期前继续重试，不能让计划停在部署中没有后续
    assert run_later(upgrade_apis, "deploy_later") is True
    task.refresh_from_db()
    assert task.deployment_status == "deploying"

    mocker.patch(f"{HANDLER_MODULE}.time").time.return_value = DISPATCH_NOW_MS / 1000 + UPGRADE_TIMEOUT_SEC + 1
    assert run_later(upgrade_apis, "deploy_later") is False
    task.refresh_from_db()
    assert task.deployment_status == "failed"
    upgrade_apis["create"].assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_plan_changed_during_upgrade_is_left_to_the_later_operation(upgrade_apis):
    task = create_upgrading_plan(upgrade_apis)
    set_job(upgrade_apis, "SUCCESS", h456=("SUCCESS", "执行成功"))

    # 升级期间停用：停用操作自己建好订阅且不下发到主机，先前的异步任务不再处理
    SwitchActiveProfilingTaskResource().request({"bk_biz_id": 2, "task_id": task.id, "enabled": False})
    assert run_later(upgrade_apis, "deploy_later") is False

    upgrade_apis["create"].assert_called_once()
    assert upgrade_apis["create"].call_args.kwargs["run_immediately"] is False
    upgrade_apis["update"].assert_not_called()
    task.refresh_from_db()
    assert (task.is_enabled, task.subscription_id) == (False, 9001)


@pytest.mark.django_db(databases="__all__")
def test_plan_edited_during_upgrade_waits_for_hosts_of_the_latest_edit(upgrade_apis):
    task = create_upgrading_plan(upgrade_apis)
    first_args = upgrade_apis["deploy_later"].call_args.kwargs["args"]
    EditActiveProfilingTaskResource().request(
        {**TASK_SUBMIT_REQUEST, "task_id": task.id, "target_config": TWO_HOSTS_TARGET_CONFIG}
        | {"upgrade_host_ids": [456, 457]}
    )

    # 第一次提交的主机已升级完，但编辑后新增的 457 还在升级，不能提前下发，更不能两边各建一个订阅
    set_job(upgrade_apis, "SUCCESS", h456=("SUCCESS", "执行成功"), h457=("RUNNING", "正在 安装插件包"))
    deploy_active_profiling_after_upgrade(*first_args)
    upgrade_apis["create"].assert_not_called()
    assert run_later(upgrade_apis, "deploy_later") is True

    set_job(upgrade_apis, "SUCCESS", h456=("SUCCESS", "执行成功"), h457=("SUCCESS", "执行成功"))
    assert run_later(upgrade_apis, "deploy_later") is False
    upgrade_apis["create"].assert_called_once()


def create_disabled_plan(upgrade_apis, **overrides):
    """已建过订阅、停用中的计划，返回前清掉建立过程中的节点管理调用记录"""
    task = create_planned_task(**overrides)
    SwitchActiveProfilingTaskResource().request({"bk_biz_id": 2, "task_id": task.id, "enabled": False})
    for name in ("create", "switch", "run"):
        upgrade_apis[name].reset_mock()
    return task


@pytest.mark.django_db(databases="__all__")
def test_disabled_plan_is_started_after_hosts_upgraded(upgrade_apis):
    task = create_disabled_plan(upgrade_apis)

    # 999 不在计划的目标主机里（校验之后计划又被编辑），不升级
    SwitchActiveProfilingTaskResource().request(
        {"bk_biz_id": 2, "task_id": task.id, "enabled": True, "upgrade_host_ids": [456, 999]}
    )

    task.refresh_from_db()
    assert (task.is_enabled, task.deployment_status) == (True, "deploying")
    assert upgrade_apis["operate"].call_args.kwargs["bk_host_id"] == [456]
    upgrade_apis["run"].assert_not_called()

    set_job(upgrade_apis, "RUNNING", h456=("RUNNING", "正在 安装插件包"))
    assert run_later(upgrade_apis, "deploy_later") is True
    set_job(upgrade_apis, "SUCCESS", h456=("SUCCESS", "执行成功"))
    assert run_later(upgrade_apis, "deploy_later") is False

    # 与不升级时的启用一致：打开巡检并执行 START，不重复建订阅
    assert upgrade_apis["switch"].call_args.kwargs["action"] == "enable"
    assert upgrade_apis["run"].call_args.kwargs["actions"] == {"bkmonitorbeat_active_profile": "START"}
    upgrade_apis["create"].assert_not_called()
    upgrade_apis["update"].assert_not_called()
    task.refresh_from_db()
    assert task.deployment_status == "success"


@pytest.mark.django_db(databases="__all__")
def test_enabled_plan_is_marked_failed_when_all_hosts_fail_to_upgrade(upgrade_apis):
    task = create_disabled_plan(upgrade_apis)
    SwitchActiveProfilingTaskResource().request(
        {"bk_biz_id": 2, "task_id": task.id, "enabled": True, "upgrade_host_ids": [456]}
    )
    set_job(upgrade_apis, "FAILED", h456=("FAILED", "安装插件包 失败"))

    assert run_later(upgrade_apis, "deploy_later") is False

    upgrade_apis["run"].assert_not_called()
    task.refresh_from_db()
    assert task.deployment_status == "failed"


@pytest.mark.django_db(databases="__all__")
def test_plan_disabled_again_during_upgrade_is_not_started(upgrade_apis):
    task = create_disabled_plan(upgrade_apis)
    SwitchActiveProfilingTaskResource().request(
        {"bk_biz_id": 2, "task_id": task.id, "enabled": True, "upgrade_host_ids": [456]}
    )
    SwitchActiveProfilingTaskResource().request({"bk_biz_id": 2, "task_id": task.id, "enabled": False})
    set_job(upgrade_apis, "SUCCESS", h456=("SUCCESS", "执行成功"))

    assert run_later(upgrade_apis, "deploy_later") is False

    actions = [call.kwargs["actions"]["bkmonitorbeat_active_profile"] for call in upgrade_apis["run"].call_args_list]
    assert actions == ["STOP"]


@pytest.mark.django_db(databases="__all__")
def test_list_tasks_can_be_limited_to_one_plan(deploy_apis):
    create_planned_task()
    task = create_planned_task(name="another-plan")
    query = {"bk_biz_id": 2, "page": 1, "page_size": 1}

    result = ListActiveProfilingTasksResource().request({**query, "task_id": task.id})

    assert (result["total"], [row["task_id"] for row in result["data"]]) == (1, [task.id])
    # 其他业务查不到
    assert ListActiveProfilingTasksResource().request({**query, "bk_biz_id": 3, "task_id": task.id})["data"] == []


@pytest.mark.django_db(databases="__all__")
def test_edited_plan_keeps_current_subscription_until_upgraded(upgrade_apis):
    task = create_planned_task()
    EditActiveProfilingTaskResource().request(
        {**TASK_SUBMIT_REQUEST, "task_id": task.id, "target_config": TWO_HOSTS_TARGET_CONFIG, "upgrade_host_ids": [457]}
    )
    task.refresh_from_db()
    assert task.deployment_status == "deploying"
    upgrade_apis["update"].assert_not_called()

    set_job(upgrade_apis, "SUCCESS", h457=("SUCCESS", "执行成功"))
    run_later(upgrade_apis, "deploy_later")

    task.refresh_from_db()
    assert task.deployment_status == "success"
    assert set(sent_host_tasks(upgrade_apis["update"].call_args)) == {"456", "457"}


def planned_task(task_id, is_enabled=True, subscription_id=0, **overrides):
    """不落库的计划，id 即下发给 Beat 的 task_id"""
    config = {**TASK_SUBMIT_REQUEST, **overrides}
    return ActiveProfilingTask(
        id=task_id,
        bk_biz_id=2,
        is_enabled=is_enabled,
        subscription_id=subscription_id,
        create_user="admin",
        **{field: config.get(field, {}) for field in ActiveProfilingTask.CONFIG_FIELDS},
    )


def test_nodeman_deploy_failure_marks_task_failed(deploy_apis, mocker):
    mocker.patch.object(ActiveProfilingTask, "save")
    task = planned_task(1)
    deploy_apis["create"].side_effect = BKAPIError(system_name="bk-nodeman", url="", result={"message": "failed"})

    assert ActiveProfilingNodeManHandler(2).deploy(task) is False

    assert (task.subscription_id, task.deployment_status) == (0, "failed")
    deploy_apis["switch"].assert_not_called()


STOP_NOW_MS = 1788411900000
ONE_DAY_MS = 24 * 3600 * 1000


def test_stop_expired_tasks_disables_tasks_one_day_after_last_run(deploy_apis, mocker):
    mocker.patch.object(ActiveProfilingTask, "save")
    mocker.patch(f"{HANDLER_MODULE}.time").time.return_value = STOP_NOW_MS / 1000
    mocker.patch(f"{HANDLER_MODULE}.bk_biz_id_to_bk_tenant_id", return_value="system")
    set_tenant = mocker.patch(f"{HANDLER_MODULE}.set_local_tenant_id")
    objects = mocker.patch.object(ActiveProfilingTask, "objects")
    endless_schedule = {k: v for k, v in TASK_SUBMIT_REQUEST["schedule"].items() if k != "effective_end_at"}
    tasks = [
        planned_task(1, subscription_id=8001, schedule={"type": "once_at", "execute_at": STOP_NOW_MS - ONE_DAY_MS - 1}),
        planned_task(
            2, subscription_id=8002, schedule={**endless_schedule, "effective_end_at": STOP_NOW_MS - ONE_DAY_MS - 1}
        ),
        planned_task(3, subscription_id=8003, schedule={"type": "once_at", "execute_at": STOP_NOW_MS - ONE_DAY_MS + 1}),
        planned_task(4, subscription_id=8004, schedule=endless_schedule),
    ]
    objects.filter.return_value.exclude.return_value = tasks

    stop_expired_active_profiling_tasks()

    # 最后一次执行过去 1 天的计划走手动停用的同一流程；没设生效结束时间的 cron 一直有效
    assert [task.is_enabled for task in tasks] == [False, False, True, True]
    assert [call.kwargs["subscription_id"] for call in deploy_apis["run"].call_args_list] == [8001, 8002]
    assert [task.deployment_status for task in tasks[:2]] == ["outdate", "outdate"]
    # 停用失败的计划保持部署失败，第二天再试；订阅没建成的计划不处理
    objects.filter.assert_called_once_with(Q(is_enabled=True) | Q(deployment_status="failed"))
    objects.filter.return_value.exclude.assert_called_once_with(subscription_id=0)
    set_tenant.assert_called_once_with("system")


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
EXECUTION_DETAIL_REQUEST = {"bk_biz_id": 2, "scheduled_at": 1788310800000, "task_id": 123}
STATIC_COMMAND_SELECTOR = {
    "type": "command",
    "config": {
        "match_pattern": "/data/order-api",
        "exclude_pattern": "",
        "enable_dynamic_collection": False,
        "host_pids": [{"bk_host_id": 456, "pid": 2341}, {"bk_host_id": 456, "pid": 2342}],
    },
}


def query_es_hosts(request):
    return QueryActiveProfilingHostsResource().request({**request, "source": "es"})["data"]


def list_es_executions(request):
    return ListActiveProfilingExecutionsResource().request({**request, "source": "es"})["data"]


def query_es_topk(request):
    return QueryActiveProfilingTopKResource().request({**request, "source": "es"})


def query_es_detail(request):
    return QueryActiveProfilingExecutionDetailResource().request({**request, "source": "es"})


HOST_QUERY_NOW = 1788411900000
RETENTION_DAYS = 7
EXPIRE_BEFORE = HOST_QUERY_NOW - RETENTION_DAYS * 24 * 3600 * 1000
# 采集时长上限 300 秒 + unknown 判定的 300 秒
UNKNOWN_WINDOW_MS = 600 * 1000


def active_event(
    event_name,
    content,
    status,
    bk_host_id=456,
    target="127.0.0.1",
    scheduled_at=1788411800000,
    task_id=None,
    schedule_type=None,
):
    """按 ES 返回形态构造一条 Event，dimension 都是字符串；改造后的立即执行也带 task_id，要显式给出执行方式"""
    dimensions = {
        "bk_tenant_id": "system",
        "bk_biz_id": "2",
        "task_name": "native-cpu" if task_id is None else "java-cpu-daily",
        "creator": "admin",
        "bk_host_id": str(bk_host_id),
        "schedule_type": schedule_type or ("immediate" if task_id is None else "cron"),
        "scheduled_at": str(scheduled_at),
        "collection_method": "perf",
        "collection_type": "native_cpu",
        "status": status,
    }
    if task_id is not None:
        dimensions["task_id"] = str(task_id)
    return {
        "event_name": event_name,
        "target": target,
        "dimensions": dimensions,
        "event": {"content": json.dumps({"schema_version": 1, **content})},
    }


def host_config(bk_host_id=456, collector_config=None, process_selector=TASK_SUBMIT_REQUEST["process_selector"]):
    """Event 里的配置快照只含当机，Golang 不带 process_selector"""
    config = {
        "schedule": IMMEDIATE_SCHEDULE,
        "target_config": {"node_type": "INSTANCE", "nodes": [{"bk_host_id": bk_host_id}]},
        "collector_config": collector_config or {"duration_sec": 30},
        "resource_guard_config": RESOURCE_GUARD_CONFIG,
    }
    if process_selector:
        config["process_selector"] = process_selector
    return config


def started_event(started_at, config=None, **kwargs):
    content = {"started_at": started_at, "config": config or host_config(kwargs.get("bk_host_id", 456))}
    return active_event("active_profiling_started", content, "running", **kwargs)


def finished_event(status, started_at, finished_at, processes=(), config=None, message="", error_type="", **kwargs):
    content = {
        "started_at": started_at,
        "finished_at": finished_at,
        "execution_duration_ms": finished_at - started_at,
        "config": config or host_config(kwargs.get("bk_host_id", 456)),
        "processes": list(processes),
        "error_type": error_type,
        "message": message,
    }
    return active_event("active_profiling_finished", content, status, **kwargs)


def with_filters(**filters):
    return {**EVENT_LIST_REQUEST, "filters": {**EVENT_LIST_REQUEST["filters"], **filters}}


@pytest.fixture
def host_query_apis(mocker):
    mocker.patch(f"{ES_HANDLER_MODULE}.get_request_tenant_id", return_value="system")
    mocker.patch(f"{ES_HANDLER_MODULE}.time").time.return_value = HOST_QUERY_NOW / 1000
    profile_datasource = mocker.patch(f"{ES_HANDLER_MODULE}.ProfileDataSource")
    profile_datasource.objects.filter.return_value.first.return_value = SimpleNamespace(
        bk_data_id=777, retention=RETENTION_DAYS
    )
    event_group = mocker.patch(f"{ES_HANDLER_MODULE}.EventGroup")
    event_group.objects.filter.return_value.first.return_value = SimpleNamespace(table_id="2_bkmonitor_event_555")
    # 按 ES 排序后的结果，查询按 offset/limit 切片返回
    events = []

    def query(table_id, query_body):
        return events[query_body["offset"] : query_body["offset"] + query_body["limit"]]

    return {
        "events": events,
        "query": mocker.patch("bkmonitor.data_source.unify_query.builder.QueryHelper.query", side_effect=query),
        "event_group": event_group,
        "profile_datasource": profile_datasource,
    }


def sent_query_bodies(query):
    return [call.kwargs["query_body"] for call in query.call_args_list]


def test_es_query_hosts_pairs_events_into_host_execution_rows(host_query_apis):
    host_query_apis["events"].extend(
        [
            started_event(1788411801000, bk_host_id=458, target="127.0.0.3"),
            finished_event(
                "succeed",
                1788310801000,
                1788310832000,
                processes=[{"pid": 1234, "process_name": "java"}],
                task_id=123,
                scheduled_at=1788310800000,
            ),
            started_event(1788310801000, task_id=123, scheduled_at=1788310800000),
            started_event(1788210801000, bk_host_id=457, target="127.0.0.2", scheduled_at=1788210800000),
            finished_event(
                "partial_succeed", EXPIRE_BEFORE - 999, EXPIRE_BEFORE - 500, scheduled_at=EXPIRE_BEFORE - 1000
            ),
        ]
    )

    result = query_es_hosts(EVENT_LIST_REQUEST)

    assert result[:2] == [
        {
            "bk_host_id": 458,
            "ip": "127.0.0.3",
            "processes": [],
            "task": {"name": "native-cpu", "schedule_type": "immediate"},
            "collection_method": "perf",
            "collection_type": "native_cpu",
            "creator": "admin",
            "scheduled_at": 1788411800000,
            "started_at": 1788411801000,
            "finished_at": None,
            # 采集时长取配置的 duration_sec，采集中的主机同样返回
            "duration_ms": 30000,
            "status": "running",
        },
        {
            "bk_host_id": 456,
            "ip": "127.0.0.1",
            "processes": [{"pid": 1234, "process_name": "java"}],
            "task": {"task_id": 123, "name": "java-cpu-daily", "schedule_type": "cron"},
            "collection_method": "perf",
            "collection_type": "native_cpu",
            "creator": "admin",
            "scheduled_at": 1788310800000,
            "started_at": 1788310801000,
            "finished_at": 1788310832000,
            "duration_ms": 30000,
            "status": "succeed",
        },
    ]
    # 只有 started 且超过“采集时长 + 300 秒”为 unknown；成功结果按 scheduled_at 超过保留期为 outdate
    assert [row["status"] for row in result[2:]] == ["unknown", "outdate"]
    assert result[3]["finished_at"] == EXPIRE_BEFORE - 500


def test_es_query_hosts_uses_latest_duplicated_event(host_query_apis):
    host_query_apis["events"].extend(
        [
            finished_event("failed", 1788411801000, 1788411802000),
            finished_event("succeed", 1788411801000, 1788411832000),
        ]
    )

    assert [row["status"] for row in query_es_hosts(EVENT_LIST_REQUEST)] == ["failed"]


def test_es_query_hosts_returns_error_type_only_on_failed_rows(host_query_apis):
    legacy_failed = finished_event("failed", 1788210801000, 1788210802000, message="perf unsuccessful")
    content = json.loads(legacy_failed["event"]["content"])
    # 旧版采集端不上报 error_type
    del content["error_type"]
    legacy_failed["event"]["content"] = json.dumps(content)
    legacy_failed["dimensions"]["scheduled_at"] = "1788210800000"
    host_query_apis["events"].extend(
        [
            finished_event("failed", 1788411801000, 1788411802000, error_type="report_failed", message="send failed"),
            finished_event("succeed", 1788310801000, 1788310832000, scheduled_at=1788310800000),
            legacy_failed,
        ]
    )

    rows = query_es_hosts(EVENT_LIST_REQUEST)

    # 失败的行带原始执行信息，旧版采集端同样带上，成功的行不带
    assert [(row["status"], row.get("error_type"), row.get("message")) for row in rows] == [
        ("failed", "report_failed", "send failed"),
        ("succeed", None, None),
        ("failed", "", "perf unsuccessful"),
    ]


def test_es_query_hosts_treats_omitted_processes_as_empty(host_query_apis):
    event = finished_event("failed", 1788411801000, 1788411801100)
    content = json.loads(event["event"]["content"])
    # 旧版采集端没拿到进程时省略 processes 字段
    del content["processes"]
    event["event"]["content"] = json.dumps(content)
    host_query_apis["events"].append(event)

    assert query_es_hosts(EVENT_LIST_REQUEST)[0]["processes"] == []


@pytest.mark.parametrize(("elapsed_ms", "status"), [(300 * 1000, "running"), (300 * 1000 + 1, "unknown")])
def test_es_query_hosts_counts_go_heap_duration_as_zero(host_query_apis, elapsed_ms, status):
    host_query_apis["events"].append(
        started_event(
            HOST_QUERY_NOW - elapsed_ms, config=host_config(collector_config={"ip_address": "127.0.0.1", "port": 6060})
        )
    )

    row = query_es_hosts(EVENT_LIST_REQUEST)[0]
    # Go Heap 是即时快照，没有采集时长
    assert (row["status"], row["duration_ms"]) == (status, None)


def test_es_query_hosts_pushes_filters_down_to_es(host_query_apis):
    query_es_hosts(
        with_filters(
            ips=["127.0.0.1"],
            task_id=123,
            task_name="cpu",
            process_names=["my,app", "java"],
            process_pids=["1234", "postgres: writer:812"],
            schedule_types=["cron"],
            collection_methods=["perf"],
            collection_types=["native_cpu"],
            status=["failed"],
        )
    )

    (query_body,) = sent_query_bodies(host_query_apis["query"])
    query_config = query_body["query_configs"][0]
    assert query_config["table"] == "2_bkmonitor_event_555"
    assert query_config["filter_dict"] == {
        "bk_tenant_id": "system",
        "bk_biz_id": 2,
        "event_name": ["active_profiling_started", "active_profiling_finished"],
        "target__include": ["127.0.0.1"],
        # 同一筛选项的多个值命中任一即可，查询词里的逗号按采集端归一化为 _
        "process_names__include": ["my_app", "java"],
        # 维度无法按同一进程配对，PID 候选的 进程名:PID 只取最后一个冒号后的 PID
        "process_pids__include": ["1234", "812"],
        "task_id": "123",
        "task_name__include": "cpu",
        "schedule_type": ["cron"],
        "collection_method": ["perf"],
        "collection_type": ["native_cpu"],
        "status": ["failed"],
        "scheduled_at__gte": EVENT_LIST_REQUEST["start_time"],
        "scheduled_at__lte": EVENT_LIST_REQUEST["end_time"],
    }
    assert query_config["where"] == []
    assert query_body["order_by"] == [
        "-dimensions.scheduled_at",
        "dimensions.schedule_type",
        "dimensions.task_id",
        "dimensions.bk_host_id",
        "event_name",
        "-time",
    ]
    # 行按 scheduled_at 选取，窗口末尾执行的 finished 可能晚于 end_time 上报
    assert (query_body["start_time"], query_body["end_time"]) == (
        EVENT_LIST_REQUEST["start_time"],
        EVENT_LIST_REQUEST["end_time"] + UNKNOWN_WINDOW_MS,
    )


@pytest.mark.parametrize(
    ("schedule_types", "expected"),
    [([], ["once_at", "cron"]), (["immediate", "cron"], ["cron"])],
)
def test_es_task_id_filter_only_matches_planned_executions(host_query_apis, schedule_types, expected):
    # 立即执行 Event 的 task_id 是执行行自己的 id，按计划筛选时不能命中
    query_es_hosts(with_filters(task_id=123, schedule_types=schedule_types))

    (query_body,) = sent_query_bodies(host_query_apis["query"])
    filter_dict = query_body["query_configs"][0]["filter_dict"]
    assert (filter_dict["task_id"], filter_dict["schedule_type"]) == ("123", expected)


def test_es_rejects_task_id_filter_for_immediate_only(host_query_apis):
    # 从计划点立即执行的关联只记在执行表，Event 里没有
    for query in (query_es_hosts, list_es_executions):
        with pytest.raises(ValueError):
            query(with_filters(task_id=123, schedule_types=["immediate"]))
    host_query_apis["query"].assert_not_called()


def test_es_query_hosts_skips_empty_filters(host_query_apis):
    query_es_hosts(EVENT_LIST_REQUEST)

    (query_body,) = sent_query_bodies(host_query_apis["query"])
    assert set(query_body["query_configs"][0]["filter_dict"]) == {
        "bk_tenant_id",
        "bk_biz_id",
        "event_name",
        "scheduled_at__gte",
        "scheduled_at__lte",
    }
    assert query_body["query_configs"][0]["where"] == []


@pytest.mark.parametrize(
    ("status", "status_filter", "scheduled_at_range"),
    [
        ("succeed", ["succeed"], (EXPIRE_BEFORE, EVENT_LIST_REQUEST["end_time"])),
        ("partial_succeed", ["partial_succeed"], (EXPIRE_BEFORE, EVENT_LIST_REQUEST["end_time"])),
        ("outdate", ["succeed", "partial_succeed"], (EVENT_LIST_REQUEST["start_time"], EXPIRE_BEFORE - 1)),
        ("running", None, (HOST_QUERY_NOW - UNKNOWN_WINDOW_MS, EVENT_LIST_REQUEST["end_time"])),
    ],
)
def test_es_query_hosts_narrows_scheduled_at_for_derived_status(
    host_query_apis, status, status_filter, scheduled_at_range
):
    query_es_hosts(with_filters(status=[status]))

    filter_dict = sent_query_bodies(host_query_apis["query"])[0]["query_configs"][0]["filter_dict"]
    assert filter_dict.get("status") == status_filter
    assert (filter_dict["scheduled_at__gte"], filter_dict["scheduled_at__lte"]) == scheduled_at_range


@pytest.mark.parametrize(
    ("statuses", "status_filter", "scheduled_at_range"),
    [
        # 终态多选下推各状态的并集，outdate 展开为成功类终态；时间范围取各状态的并集
        (
            ["outdate", "failed"],
            ["succeed", "partial_succeed", "failed"],
            (EVENT_LIST_REQUEST["start_time"], EVENT_LIST_REQUEST["end_time"]),
        ),
        (
            ["succeed", "partial_succeed"],
            ["succeed", "partial_succeed"],
            (EXPIRE_BEFORE, EVENT_LIST_REQUEST["end_time"]),
        ),
        # 带 running 时不能按 status 维度筛
        (["running", "succeed"], None, (EXPIRE_BEFORE, EVENT_LIST_REQUEST["end_time"])),
    ],
)
def test_es_query_hosts_pushes_down_union_for_multiple_statuses(
    host_query_apis, statuses, status_filter, scheduled_at_range
):
    query_es_hosts(with_filters(status=statuses))

    filter_dict = sent_query_bodies(host_query_apis["query"])[0]["query_configs"][0]["filter_dict"]
    assert filter_dict.get("status") == status_filter
    assert (filter_dict["scheduled_at__gte"], filter_dict["scheduled_at__lte"]) == scheduled_at_range


def test_es_query_hosts_multiple_statuses_match_any(host_query_apis):
    host_query_apis["events"].extend(
        [
            finished_event("succeed", 1788411801000, 1788411832000, bk_host_id=456),
            started_event(1788411801000, bk_host_id=456),
            finished_event("failed", 1788411801000, 1788411832000, bk_host_id=457),
            started_event(1788411801000, bk_host_id=457),
            started_event(1788411801000, bk_host_id=458),
        ]
    )

    result = query_es_hosts(with_filters(status=["running", "failed"]))

    assert [(row["bk_host_id"], row["status"]) for row in result] == [(457, "failed"), (458, "running")]


def test_es_query_hosts_running_filter_skips_finished_rows(host_query_apis):
    host_query_apis["events"].extend(
        [
            finished_event("succeed", 1788411801000, 1788411832000, bk_host_id=457),
            started_event(1788411801000, bk_host_id=457),
            started_event(1788411801000, bk_host_id=458),
        ]
    )

    result = query_es_hosts(with_filters(status=["running"]))

    assert [(row["bk_host_id"], row["status"]) for row in result] == [(458, "running")]


@pytest.mark.parametrize(
    ("status", "finished_at", "expected"),
    [
        ("succeed", HOST_QUERY_NOW - ACTIVE_PROFILING_PARSING_MS + 1, "parsing"),
        ("partial_succeed", HOST_QUERY_NOW - ACTIVE_PROFILING_PARSING_MS + 1, "parsing"),
        ("succeed", HOST_QUERY_NOW - ACTIVE_PROFILING_PARSING_MS, "succeed"),
        ("failed", HOST_QUERY_NOW - 1, "failed"),
    ],
)
def test_es_query_hosts_displays_parsing_until_result_stored(host_query_apis, status, finished_at, expected):
    host_query_apis["events"].append(finished_event(status, finished_at - 1000, finished_at))

    assert query_es_hosts(EVENT_LIST_REQUEST)[0]["status"] == expected


def test_es_query_hosts_succeed_filter_skips_parsing_rows(host_query_apis):
    host_query_apis["events"].extend(
        [
            finished_event("succeed", HOST_QUERY_NOW - 2000, HOST_QUERY_NOW - 1000, bk_host_id=457),
            finished_event("succeed", 1788411801000, 1788411832000, bk_host_id=458),
        ]
    )

    result = query_es_hosts(with_filters(status=["succeed"]))

    assert [(row["bk_host_id"], row["status"]) for row in result] == [(458, "succeed")]


def test_es_query_hosts_rejects_unknown_status_filter(host_query_apis):
    with pytest.raises(ValueError):
        query_es_hosts(with_filters(status=["unknown"]))

    host_query_apis["query"].assert_not_called()


def test_es_query_hosts_paginates_by_rows(host_query_apis):
    host_query_apis["events"].extend(
        started_event(1788411801000, bk_host_id=bk_host_id) for bk_host_id in range(456, 461)
    )

    result = query_es_hosts({**EVENT_LIST_REQUEST, "offset": 1, "limit": 2})

    assert [row["bk_host_id"] for row in result] == [457, 458]
    # 首批按每行最多两条事件估算：2 * (offset + limit) + 1
    assert [(body["offset"], body["limit"]) for body in sent_query_bodies(host_query_apis["query"])] == [(0, 7)]


def test_es_query_hosts_reads_next_batch_until_last_row_is_complete(host_query_apis, mocker):
    mocker.patch(f"{ES_HANDLER_MODULE}.ACTIVE_PROFILING_ES_QUERY_BATCH_SIZE", 2)
    host_query_apis["events"].extend(
        [
            finished_event("succeed", 1788411801000, 1788411832000),
            finished_event("failed", 1788411801000, 1788411802000),
            started_event(1788411801000),
            started_event(1788411801000, bk_host_id=457),
        ]
    )

    result = query_es_hosts({**EVENT_LIST_REQUEST, "limit": 1})

    assert [(row["bk_host_id"], row["status"]) for row in result] == [(456, "succeed")]
    # 首批 3 条都属于第一行，要读到下一行的事件才能确认第一行已完整
    assert [(body["offset"], body["limit"]) for body in sent_query_bodies(host_query_apis["query"])] == [
        (0, 3),
        (3, 2),
    ]


def test_es_query_hosts_rejects_when_scanned_events_exceed_limit(host_query_apis, mocker):
    mocker.patch(f"{ES_HANDLER_MODULE}.ACTIVE_PROFILING_ES_QUERY_MAX_SIZE", 4)
    host_query_apis["events"].extend(
        finished_event("succeed", 1788411801000, 1788411832000, bk_host_id=bk_host_id) for bk_host_id in range(456, 462)
    )

    with pytest.raises(ValueError):
        query_es_hosts({**EVENT_LIST_REQUEST, "limit": 5})


def test_es_lists_return_total_of_filtered_rows(host_query_apis, mocker):
    mocker.patch(f"{ES_HANDLER_MODULE}.ACTIVE_PROFILING_ES_QUERY_BATCH_SIZE", 2)
    mocker.patch(f"{ES_HANDLER_MODULE}.ACTIVE_PROFILING_ES_EXECUTION_BATCH_SIZE", 2)
    for index, bk_host_id in enumerate(range(456, 461)):
        scheduled_at = 1788411800000 - index * 1000
        status = "failed" if bk_host_id % 2 else "succeed"
        host_query_apis["events"].extend(
            [
                finished_event(
                    status, scheduled_at, scheduled_at + 100, bk_host_id=bk_host_id, scheduled_at=scheduled_at
                ),
                started_event(scheduled_at, bk_host_id=bk_host_id, scheduled_at=scheduled_at),
            ]
        )

    def totals(query, **request):
        result = query({**EVENT_LIST_REQUEST, "source": "es", **request})
        return len(result["data"]), result["total"]

    hosts = QueryActiveProfilingHostsResource().request
    executions = ListActiveProfilingExecutionsResource().request
    # 凑够本页后接着读完，总行数是筛选后的全部行；内存中筛选的状态同样计入
    assert totals(hosts, limit=2) == (2, 5)
    assert totals(hosts, offset=4, limit=2) == (1, 5)
    assert totals(hosts, offset=20) == (0, 5)
    assert totals(hosts, limit=1, filters={"status": ["failed"]}) == (1, 2)
    assert totals(executions, limit=2) == (2, 5)
    assert totals(executions, limit=1, filters={"status": ["failed"]}) == (1, 2)


def test_es_lists_return_unknown_total_when_events_exceed_limit(host_query_apis, mocker):
    mocker.patch(f"{ES_HANDLER_MODULE}.ACTIVE_PROFILING_ES_QUERY_MAX_SIZE", 4)
    host_query_apis["events"].extend(
        finished_event("succeed", 1788411801000, 1788411832000, bk_host_id=bk_host_id) for bk_host_id in range(456, 462)
    )

    # 本页读得到，读完全部 Event 会超出查询上限：本页照常返回，总行数未知
    result = QueryActiveProfilingHostsResource().request({**EVENT_LIST_REQUEST, "source": "es", "limit": 1})
    assert ([row["bk_host_id"] for row in result["data"]], result["total"]) == ([456], None)


def process_events():
    """同一 PID 先后被不同进程使用，另有包含该数字的 PID；采集端把进程名里的逗号归一化为 _"""
    hosts = [
        (456, [{"pid": 1234, "process_name": "java"}, {"pid": 99, "process_name": "nginx"}], "java,nginx", "1234,99"),
        (457, [{"pid": 1234, "process_name": "node"}], "node", "1234"),
        (458, [{"pid": 12345, "process_name": "java"}], "java", "12345"),
        (459, [{"pid": 77, "process_name": "order,api"}], "order_api", "77"),
    ]
    return [
        with_processes(
            finished_event(
                "succeed",
                1788411801000,
                1788411832000,
                processes=processes,
                bk_host_id=bk_host_id,
                scheduled_at=1788411800000 - index * 1000,
            ),
            process_names,
            process_pids,
        )
        for index, (bk_host_id, processes, process_names, process_pids) in enumerate(hosts)
    ]


@pytest.mark.parametrize(
    ("process_pids", "expected"),
    [
        # 进程名:PID 按同一进程精确匹配：复用该 PID 的其他进程、包含该数字的其他 PID 都不命中
        (["java:1234"], [456]),
        (["nginx:99"], [456]),
        # 候选来自维度时进程名里的逗号已归一化，两边归一化后比较
        (["order_api:77"], [459]),
        (["order,api:77"], [459]),
        (["java:99"], []),
        # 多个值命中任一即可；直接输入的 PID 仍按包含匹配
        (["java:1234", "node:1234"], [456, 457]),
        (["java:1234", "77"], [456, 459]),
        (["1234"], [456, 457, 458]),
    ],
)
def test_es_lists_match_process_name_and_pid_of_same_process(host_query_apis, process_pids, expected):
    host_query_apis["query"].side_effect = es_filtered_query(process_events())
    request = with_filters(process_pids=process_pids)

    hosts = QueryActiveProfilingHostsResource().request({**request, "source": "es"})
    executions = ListActiveProfilingExecutionsResource().request({**request, "source": "es"})

    assert ([row["bk_host_id"] for row in hosts["data"]], hosts["total"]) == (expected, len(expected))
    assert [row["hosts"][0]["bk_host_id"] for row in executions["data"]] == expected
    assert executions["total"] == len(expected)
    # 先按 PID 下推粗筛，配对后再精确筛选
    pushed = sent_query_bodies(host_query_apis["query"])[0]["query_configs"][0]["filter_dict"]["process_pids__include"]
    assert pushed == [value.rsplit(":", 1)[-1] for value in process_pids]


def test_es_list_executions_counts_status_matched_executions_selected_by_host(host_query_apis):
    events = []
    for index, status in enumerate(["failed", "succeed", "failed", "failed"]):
        scheduled_at = 1788411800000 - index * 1000
        events.append(finished_event(status, scheduled_at, scheduled_at + 100, scheduled_at=scheduled_at))
    host_query_apis["query"].side_effect = es_filtered_query(events)

    result = ListActiveProfilingExecutionsResource().request(
        {**with_filters(ips=["127.0.0.1"], status=["failed"]), "source": "es", "limit": 1}
    )

    # 本页之后命中的执行再回查一次，按汇总后的状态计入总行数
    assert ([row["scheduled_at"] for row in result["data"]], result["total"]) == ([1788411800000], 3)


def test_es_query_hosts_requires_enabled_event_group(host_query_apis):
    host_query_apis["event_group"].objects.filter.return_value.first.return_value = None

    with pytest.raises(ValueError):
        query_es_hosts(EVENT_LIST_REQUEST)

    host_query_apis["query"].assert_not_called()


def test_es_query_hosts_requires_enabled_profile_datasource(host_query_apis):
    host_query_apis["profile_datasource"].objects.filter.return_value.first.return_value = None

    with pytest.raises(ValueError):
        query_es_hosts(EVENT_LIST_REQUEST)

    host_query_apis["query"].assert_not_called()


def es_filtered_query(events):
    """按 IP、进程名、PID 的包含条件与 scheduled_at 过滤后再分页，任务历史两段查询只依赖这几项筛选"""

    def query(table_id, query_body):
        filter_dict = query_body["query_configs"][0]["filter_dict"]

        def contains(value, fragments):
            return not fragments or any(fragment in value for fragment in fragments)

        matched = [
            event
            for event in events
            if contains(event["target"], filter_dict.get("target__include"))
            and contains(event["dimensions"].get("process_names", ""), filter_dict.get("process_names__include"))
            and contains(event["dimensions"].get("process_pids", ""), filter_dict.get("process_pids__include"))
            and event["dimensions"]["scheduled_at"]
            in filter_dict.get("scheduled_at", [event["dimensions"]["scheduled_at"]])
        ]
        return matched[query_body["offset"] : query_body["offset"] + query_body["limit"]]

    return query


def test_es_list_executions_aggregates_all_hosts_into_execution_rows(host_query_apis):
    expired_scheduled_at = EXPIRE_BEFORE - 1000
    host_query_apis["events"].extend(
        [
            finished_event("succeed", 1788411801000, 1788411832000),
            started_event(1788411801000),
            started_event(1788411802000, bk_host_id=457, target="127.0.0.2"),
            finished_event("succeed", 1788310801000, 1788310832000, task_id=123, scheduled_at=1788310800000),
            finished_event(
                "failed",
                1788310801000,
                1788310840000,
                bk_host_id=457,
                target="127.0.0.2",
                task_id=123,
                scheduled_at=1788310800000,
            ),
            finished_event(
                "succeed",
                expired_scheduled_at + 1000,
                expired_scheduled_at + 31000,
                scheduled_at=expired_scheduled_at,
            ),
        ]
    )

    result = list_es_executions(EVENT_LIST_REQUEST)

    # immediate 不返回 task_id；仍有主机运行时外层不结束；只在 ES 里的执行没有执行行 id
    assert result[:2] == [
        {
            "id": None,
            "task_name": "native-cpu",
            "schedule_type": "immediate",
            "scheduled_at": 1788411800000,
            "collection_method": "perf",
            "collection_type": "native_cpu",
            "creator": "admin",
            "started_at": 1788411801000,
            "finished_at": None,
            "duration_ms": 30000,
            "execution_status": "running",
            "status_summary": {"succeed": 1, "running": 1},
            "target_count": 2,
            "hosts": [{"bk_host_id": 456, "ip": "127.0.0.1"}, {"bk_host_id": 457, "ip": "127.0.0.2"}],
        },
        {
            "id": None,
            "task_id": 123,
            "task_name": "java-cpu-daily",
            "schedule_type": "cron",
            "scheduled_at": 1788310800000,
            "collection_method": "perf",
            "collection_type": "native_cpu",
            "creator": "admin",
            "started_at": 1788310801000,
            "finished_at": 1788310840000,
            "duration_ms": 30000,
            "execution_status": "partial_succeed",
            "status_summary": {"succeed": 1, "failed": 1},
            "target_count": 2,
            "hosts": [{"bk_host_id": 456, "ip": "127.0.0.1"}, {"bk_host_id": 457, "ip": "127.0.0.2"}],
        },
    ]
    assert (result[2]["execution_status"], result[2]["status_summary"]) == (
        "outdate",
        {"outdate": 1},
    )
    # 没有主机/进程筛选时一次扫描，首批至少读一整批
    (query_body,) = sent_query_bodies(host_query_apis["query"])
    assert (query_body["offset"], query_body["limit"]) == (0, 500)


def test_es_list_executions_pushes_execution_filters_down_to_es(host_query_apis):
    list_es_executions(
        with_filters(
            task_name="cpu",
            schedule_types=["cron"],
            collection_methods=["perf"],
            collection_types=["native_cpu"],
            status=["failed"],
        )
    )

    (query_body,) = sent_query_bodies(host_query_apis["query"])
    query_config = query_body["query_configs"][0]
    # 执行状态由全部主机汇总，不能按主机的 status 维度筛
    assert query_config["filter_dict"] == {
        "bk_tenant_id": "system",
        "bk_biz_id": 2,
        "event_name": ["active_profiling_started", "active_profiling_finished"],
        "task_name__include": "cpu",
        "schedule_type": ["cron"],
        "collection_method": ["perf"],
        "collection_type": ["native_cpu"],
        "scheduled_at__gte": EVENT_LIST_REQUEST["start_time"],
        "scheduled_at__lte": EVENT_LIST_REQUEST["end_time"],
    }
    assert query_config["where"] == []
    assert (query_body["start_time"], query_body["end_time"]) == (
        EVENT_LIST_REQUEST["start_time"],
        EVENT_LIST_REQUEST["end_time"] + UNKNOWN_WINDOW_MS,
    )


@pytest.mark.parametrize(
    ("status", "scheduled_at_range"),
    [
        ("succeed", (EXPIRE_BEFORE, EVENT_LIST_REQUEST["end_time"])),
        ("partial_succeed", (EXPIRE_BEFORE, EVENT_LIST_REQUEST["end_time"])),
        ("outdate", (EVENT_LIST_REQUEST["start_time"], EXPIRE_BEFORE - 1)),
        ("running", (HOST_QUERY_NOW - UNKNOWN_WINDOW_MS, EVENT_LIST_REQUEST["end_time"])),
        ("failed", (EVENT_LIST_REQUEST["start_time"], EVENT_LIST_REQUEST["end_time"])),
    ],
)
def test_es_list_executions_narrows_scheduled_at_for_status(host_query_apis, status, scheduled_at_range):
    list_es_executions(with_filters(status=[status]))

    filter_dict = sent_query_bodies(host_query_apis["query"])[0]["query_configs"][0]["filter_dict"]
    assert "status" not in filter_dict
    assert (filter_dict["scheduled_at__gte"], filter_dict["scheduled_at__lte"]) == scheduled_at_range


def test_es_list_executions_filters_aggregated_status_in_memory(host_query_apis):
    host_query_apis["events"].extend(
        [
            started_event(1788411801000),
            finished_event("succeed", 1788310801000, 1788310832000, task_id=123, scheduled_at=1788310800000),
            finished_event(
                "failed", 1788310801000, 1788310840000, bk_host_id=457, task_id=123, scheduled_at=1788310800000
            ),
            finished_event("succeed", 1788210801000, 1788210832000, scheduled_at=1788210800000),
        ]
    )

    result = list_es_executions(with_filters(status=["partial_succeed"]))

    assert [(row["scheduled_at"], row["execution_status"]) for row in result] == [(1788310800000, "partial_succeed")]


def test_es_list_executions_rejects_unknown_status_filter(host_query_apis):
    with pytest.raises(ValueError):
        list_es_executions(with_filters(status=["unknown"]))

    host_query_apis["query"].assert_not_called()


def test_es_list_executions_paginates_by_execution_rows(host_query_apis):
    scheduled_ats = [1788411800000 - index * 1000 for index in range(5)]
    host_query_apis["events"].extend(
        started_event(scheduled_at + 1000, scheduled_at=scheduled_at) for scheduled_at in scheduled_ats
    )

    result = list_es_executions({**EVENT_LIST_REQUEST, "offset": 1, "limit": 2})

    assert [row["scheduled_at"] for row in result] == scheduled_ats[1:3]
    assert [(body["offset"], body["limit"]) for body in sent_query_bodies(host_query_apis["query"])] == [(0, 500)]


def test_es_list_executions_reads_next_batch_until_last_execution_is_complete(host_query_apis, mocker):
    mocker.patch(f"{ES_HANDLER_MODULE}.ACTIVE_PROFILING_ES_EXECUTION_BATCH_SIZE", 2)
    for bk_host_id in (456, 457, 458):
        host_query_apis["events"].extend(
            [
                finished_event("succeed", 1788411801000, 1788411832000, bk_host_id=bk_host_id),
                started_event(1788411801000, bk_host_id=bk_host_id),
            ]
        )
    host_query_apis["events"].append(started_event(1788310801000, scheduled_at=1788310800000))

    result = list_es_executions({**EVENT_LIST_REQUEST, "limit": 1})

    assert [(row["scheduled_at"], row["target_count"]) for row in result] == [(1788411800000, 3)]
    # 首批按 2 * 行数 + 1 估算；要读到下一次执行的 Event 才能确认第一次执行的主机已经完整
    # 续读的批次逐次翻倍，凑够本页后读完剩下的 Event 才能统计总行数
    assert [(body["offset"], body["limit"]) for body in sent_query_bodies(host_query_apis["query"])] == [
        (0, 3),
        (3, 2),
        (5, 4),
    ]


@pytest.mark.parametrize("filters", [{"ips": ["127.0.0.2"]}, {"process_names": ["jav"]}, {"process_pids": ["81"]}])
def test_es_list_executions_selects_by_host_then_aggregates_all_hosts(host_query_apis, filters):
    matched_host = finished_event(
        "failed",
        1788411801000,
        1788411802000,
        processes=[{"pid": 812, "process_name": "java"}],
        bk_host_id=457,
        target="127.0.0.2",
    )
    matched_host["dimensions"].update(process_names="java", process_pids="812")
    events = [
        # 同一毫秒的另一次执行，回查时按执行键排除
        finished_event("succeed", 1788411801000, 1788411832000, bk_host_id=458, target="127.0.0.3", task_id=123),
        finished_event("succeed", 1788411801000, 1788411832000),
        matched_host,
        finished_event("succeed", 1788310801000, 1788310832000, scheduled_at=1788310800000),
    ]
    host_query_apis["query"].side_effect = es_filtered_query(events)

    result = list_es_executions(with_filters(**filters))

    # 主机/进程只决定选中哪些执行，汇总仍基于该执行的全部主机
    assert [
        (row["scheduled_at"], row["execution_status"], row["status_summary"], row["target_count"]) for row in result
    ] == [(1788411800000, "partial_succeed", {"succeed": 1, "failed": 1}, 2)]
    select_body, fetch_body = sent_query_bodies(host_query_apis["query"])
    assert (select_body["offset"], select_body["limit"]) == (0, 500)
    fetch_config = fetch_body["query_configs"][0]
    # 回查不带主机级筛选
    assert not {"target__include", "process_names__include", "process_pids__include"} & set(fetch_config["filter_dict"])
    assert fetch_config["filter_dict"]["scheduled_at"] == ["1788411800000"]
    assert (fetch_body["offset"], fetch_body["limit"]) == (0, 10000)


def test_es_list_executions_skips_fetch_when_no_execution_matches_host(host_query_apis):
    host_query_apis["query"].side_effect = es_filtered_query([finished_event("succeed", 1788411801000, 1788411832000)])

    assert list_es_executions(with_filters(ips=["127.0.1.10"])) == []
    assert host_query_apis["query"].call_count == 1


def test_es_list_executions_fetches_only_current_page_when_selecting_by_host(host_query_apis):
    scheduled_ats = [1788411800000 - index * 1000 for index in range(3)]
    host_query_apis["query"].side_effect = es_filtered_query(
        [
            finished_event(
                "succeed", scheduled_at + 1000, scheduled_at + 31000, target="127.0.0.2", scheduled_at=scheduled_at
            )
            for scheduled_at in scheduled_ats
        ]
    )

    result = list_es_executions({**with_filters(ips=["127.0.0.2"]), "offset": 1, "limit": 1})

    assert [row["scheduled_at"] for row in result] == [scheduled_ats[1]]
    # 不筛状态时每个命中的执行就是一行，offset 之前的执行不用回查
    fetch_body = sent_query_bodies(host_query_apis["query"])[1]
    assert fetch_body["query_configs"][0]["filter_dict"]["scheduled_at"] == [str(scheduled_ats[1])]


def test_es_list_executions_keeps_selecting_until_status_filter_fills_page(host_query_apis):
    host_query_apis["query"].side_effect = es_filtered_query(
        [
            finished_event("succeed", 1788411801000, 1788411832000, target="127.0.0.2"),
            finished_event("failed", 1788410801000, 1788410802000, target="127.0.0.2", scheduled_at=1788410800000),
            finished_event("failed", 1788409801000, 1788409802000, target="127.0.0.2", scheduled_at=1788409800000),
        ]
    )

    result = list_es_executions({**with_filters(ips=["127.0.0.2"], status=["failed"]), "limit": 2})

    assert [row["scheduled_at"] for row in result] == [1788410800000, 1788409800000]
    # 回查后才知道执行状态，第一轮只命中一行，再接着找还缺的一个执行
    assert [
        body["query_configs"][0]["filter_dict"]["scheduled_at"]
        for body in sent_query_bodies(host_query_apis["query"])[1:]
    ] == [["1788411800000", "1788410800000"], ["1788409800000"]]
    # 多轮查询共用同一个事件表 ID
    host_query_apis["event_group"].objects.filter.assert_called_once()


def test_es_list_executions_rejects_when_fetched_events_exceed_limit(host_query_apis, mocker):
    mocker.patch(f"{ES_HANDLER_MODULE}.ACTIVE_PROFILING_ES_QUERY_MAX_SIZE", 2)
    host_query_apis["query"].side_effect = es_filtered_query(
        [
            finished_event("succeed", 1788411801000, 1788411832000),
            finished_event("failed", 1788411801000, 1788411802000, bk_host_id=457, target="127.0.0.2"),
        ]
    )

    with pytest.raises(ValueError):
        list_es_executions(with_filters(ips=["127.0.0.2"]))


TOPK_REQUEST = {
    "bk_biz_id": 2,
    "start_time": EVENT_LIST_REQUEST["start_time"],
    "end_time": EVENT_LIST_REQUEST["end_time"],
    "field": "task_name",
}


def test_es_topk_counts_field_values_with_event_topk_query(host_query_apis):
    # 按事件检索 TopK 的分组计数结果返回，已按主机执行数倒序
    host_query_apis["events"].extend(
        [
            {"task_name": "java-cpu-daily", "_result_": 4},
            {"task_name": "native-cpu", "_result_": 2},
            {"task_name": "", "_result_": 1},
        ]
    )

    result = query_es_topk({**TOPK_REQUEST, "limit": 3})

    # 空值不作为候选
    assert result == [
        {"value": "java-cpu-daily", "alias": "java-cpu-daily", "count": 4},
        {"value": "native-cpu", "alias": "native-cpu", "count": 2},
    ]
    (query_body,) = sent_query_bodies(host_query_apis["query"])
    query_config = query_body["query_configs"][0]
    assert (query_config["group_by"], query_config["metrics"]) == (
        ["task_name"],
        [{"field": "task_name", "method": "COUNT", "alias": "a"}],
    )
    # 与两个列表一样按 scheduled_at 选取；每次主机执行一条 started，只数 started，与 MySQL 按主机执行计数同一口径
    assert query_config["filter_dict"] == {
        "bk_tenant_id": "system",
        "bk_biz_id": 2,
        "event_name": ["active_profiling_started"],
        "scheduled_at__gte": EVENT_LIST_REQUEST["start_time"],
        "scheduled_at__lte": EVENT_LIST_REQUEST["end_time"],
    }
    assert (query_body["start_time"], query_body["end_time"], query_body["limit"]) == (
        EVENT_LIST_REQUEST["start_time"],
        EVENT_LIST_REQUEST["end_time"] + UNKNOWN_WINDOW_MS,
        3,
    )


def with_processes(event, process_names, process_pids):
    event["dimensions"].update(process_names=process_names, process_pids=process_pids)
    return event


@pytest.mark.parametrize(
    ("field", "limit", "expected"),
    [
        # 点选后按进程名筛选，所以按进程名去重；同一次采集的同名进程只计一次
        ("process_names", 2, [("java", 2), ("nginx", 1)]),
        # PID 按位置配上进程名，显示与取值都是 进程名:PID；PID 被别的进程复用时是另一个候选
        ("process_pids", 4, [("java:1234", 2), ("nginx:812", 1), ("java:1235", 1), ("python:1234", 1)]),
    ],
)
def test_es_topk_lists_recent_processes(host_query_apis, field, limit, expected):
    # 按 ES 排序后的最近 Event：started 与下发失败补发的 finished 没有进程维度
    host_query_apis["events"].extend(
        [
            started_event(1788411801000, bk_host_id=458),
            with_processes(finished_event("succeed", 1788411801000, 1788411832000), "java,nginx,java", "1234,812,1235"),
            finished_event("failed", 1788311801000, 1788311801000, bk_host_id=457, scheduled_at=1788311800000),
            with_processes(
                finished_event("succeed", 1788211801000, 1788211832000, scheduled_at=1788211800000), "java", "1234"
            ),
            with_processes(
                finished_event("succeed", 1788111801000, 1788111832000, scheduled_at=1788111800000), "python", "1234"
            ),
        ]
    )

    result = query_es_topk({**TOPK_REQUEST, "field": field, "limit": limit})

    # 按最近出现排序
    assert [(item["value"], item["count"]) for item in result] == expected
    assert all(item["alias"] == item["value"] for item in result)
    # 不做分组计数，只按两个列表的排序读最近的有限条 Event
    (query_body,) = sent_query_bodies(host_query_apis["query"])
    assert (query_body["query_configs"][0].get("group_by"), query_body["limit"]) == ([], 1000)


def test_es_topk_reads_limited_recent_events_for_processes(host_query_apis, mocker):
    mocker.patch(f"{ES_HANDLER_MODULE}.ACTIVE_PROFILING_PROCESS_TOPK_RECENT_ROWS", 1)
    host_query_apis["events"].extend(
        [
            with_processes(finished_event("succeed", 1788411801000, 1788411832000), "java", "1234"),
            with_processes(
                finished_event("succeed", 1788211801000, 1788211832000, scheduled_at=1788211800000), "nginx", "812"
            ),
        ]
    )

    result = query_es_topk({**TOPK_REQUEST, "field": "process_names"})

    assert result == [{"value": "java", "alias": "java", "count": 1}]


def test_es_topk_rejects_keyword(host_query_apis):
    with pytest.raises(ValueError):
        query_es_topk({**TOPK_REQUEST, "field": "process_names", "keyword": "java"})

    host_query_apis["query"].assert_not_called()


IMMEDIATE_DETAIL_REQUEST = {"bk_biz_id": 2, "schedule_type": "immediate", "scheduled_at": 1788411800000}


def test_es_execution_detail_returns_all_hosts_of_execution(host_query_apis):
    host_query_apis["events"].extend(
        [
            finished_event("succeed", 1788411801000, 1788411832000, processes=[{"pid": 1234, "process_name": "java"}]),
            started_event(1788411802000, bk_host_id=457, target="127.0.0.2"),
        ]
    )

    result = query_es_detail(IMMEDIATE_DETAIL_REQUEST)

    # immediate 不返回 task_id；仍有主机运行时外层不结束；执行表查不到才回查 ES，没有执行行 id
    assert result == {
        "id": None,
        "task_name": "native-cpu",
        "schedule_type": "immediate",
        "scheduled_at": 1788411800000,
        "collection_method": "perf",
        "collection_type": "native_cpu",
        "creator": "admin",
        "started_at": 1788411801000,
        "finished_at": None,
        "duration_ms": 30000,
        "execution_status": "running",
        "status_summary": {"succeed": 1, "running": 1},
        "total_hosts": 2,
        "config": {
            **host_config(),
            "target_config": {"node_type": "INSTANCE", "nodes": [{"bk_host_id": 456}, {"bk_host_id": 457}]},
        },
        "hosts": [
            {
                "bk_host_id": 456,
                "ip": "127.0.0.1",
                "processes": [{"pid": 1234, "process_name": "java"}],
                "status": "succeed",
                "error_type": "",
                "message": "采集成功",
                "started_at": 1788411801000,
                "finished_at": 1788411832000,
                "duration_ms": 30000,
            },
            {
                "bk_host_id": 457,
                "ip": "127.0.0.2",
                "processes": [],
                "status": "running",
                "error_type": "",
                "message": "",
                "started_at": 1788411802000,
                "finished_at": None,
                "duration_ms": 30000,
            },
        ],
    }
    filter_dict = sent_query_bodies(host_query_apis["query"])[0]["query_configs"][0]["filter_dict"]
    assert (filter_dict["schedule_type"], "task_id" in filter_dict) == ("immediate", False)


def test_es_execution_detail_locates_planned_execution_by_task(host_query_apis):
    host_query_apis["events"].extend(
        [
            finished_event("succeed", 1788310801000, 1788310832000, task_id=123, scheduled_at=1788310800000),
            finished_event(
                "failed",
                1788310801000,
                1788310840000,
                message="Profiling 发送失败",
                error_type="report_failed",
                bk_host_id=457,
                target="127.0.0.2",
                task_id=123,
                scheduled_at=1788310800000,
            ),
        ]
    )

    result = query_es_detail(EXECUTION_DETAIL_REQUEST)

    assert (result["task_id"], result["task_name"], result["schedule_type"]) == (123, "java-cpu-daily", "cron")
    assert (result["execution_status"], result["status_summary"]) == ("partial_succeed", {"succeed": 1, "failed": 1})
    # 外层从最早开始的主机算到最晚结束的主机；采集时长取配置
    assert (result["started_at"], result["finished_at"], result["duration_ms"]) == (
        1788310801000,
        1788310840000,
        30000,
    )
    # error_type 供前端给出展示文案，message 保留原始错误
    assert (result["hosts"][1]["error_type"], result["hosts"][1]["message"]) == ("report_failed", "Profiling 发送失败")

    # 计划执行按 task_id + scheduled_at 定位，执行方式取自 Event 维度
    (query_body,) = sent_query_bodies(host_query_apis["query"])
    assert query_body["query_configs"][0]["filter_dict"] == {
        "bk_tenant_id": "system",
        "bk_biz_id": 2,
        "event_name": ["active_profiling_started", "active_profiling_finished"],
        "scheduled_at": 1788310800000,
        "task_id": 123,
    }
    assert result["schedule_type"] == "cron"
    assert (query_body["offset"], query_body["limit"]) == (0, 10000)
    # 迟到的 finished 也要取到，窗口放到当前
    assert (query_body["start_time"], query_body["end_time"]) == (
        1788310800000 - UNKNOWN_WINDOW_MS,
        HOST_QUERY_NOW + UNKNOWN_WINDOW_MS,
    )


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        (["succeed", "running"], "running"),
        (["unknown", "running"], "running"),
        (["cancelled", "cancelled"], "cancelled"),
        (["unknown"], "unknown"),
        (["succeed", "partial_succeed"], "partial_succeed"),
        (["succeed", "failed"], "partial_succeed"),
        (["partial_succeed", "unknown"], "partial_succeed"),
        (["outdate", "failed"], "outdate"),
        (["failed", "timeout", "cancelled"], "failed"),
        (["unknown", "failed"], "failed"),
    ],
)
def test_es_execution_detail_aggregates_host_statuses(statuses, expected):
    assert ActiveProfilingEventQueryHandler._aggregate_status(statuses) == expected


def test_es_execution_detail_marks_expired_execution_outdate(host_query_apis):
    scheduled_at = EXPIRE_BEFORE - 1000
    host_query_apis["events"].extend(
        [
            finished_event("succeed", scheduled_at + 1000, scheduled_at + 31000, scheduled_at=scheduled_at),
            finished_event(
                "failed", scheduled_at + 1000, scheduled_at + 2000, bk_host_id=457, scheduled_at=scheduled_at
            ),
        ]
    )

    result = query_es_detail({**IMMEDIATE_DETAIL_REQUEST, "scheduled_at": scheduled_at})

    assert (result["execution_status"], result["status_summary"]) == ("outdate", {"outdate": 1, "failed": 1})


def test_es_execution_detail_displays_parsing_only_on_hosts(host_query_apis):
    host_query_apis["events"].extend(
        [
            finished_event("succeed", HOST_QUERY_NOW - 2000, HOST_QUERY_NOW - 1000),
            finished_event("succeed", 1788411801000, 1788411832000, bk_host_id=457, target="127.0.0.2"),
        ]
    )

    result = query_es_detail(IMMEDIATE_DETAIL_REQUEST)

    assert [(host["bk_host_id"], host["status"]) for host in result["hosts"]] == [(456, "parsing"), (457, "succeed")]
    assert (result["execution_status"], result["status_summary"]) == ("succeed", {"succeed": 2})


def test_es_execution_detail_keeps_error_type_empty_for_legacy_events(host_query_apis):
    event = finished_event("failed", 1788411801000, 1788411802000, message="perf unsuccessful")
    content = json.loads(event["event"]["content"])
    # 旧版采集端不上报 error_type
    del content["error_type"]
    event["event"]["content"] = json.dumps(content)
    host_query_apis["events"].append(event)

    (host,) = query_es_detail(IMMEDIATE_DETAIL_REQUEST)["hosts"]

    assert (host["error_type"], host["message"]) == ("", "perf unsuccessful")


def test_es_execution_detail_displays_cancelled_host(host_query_apis):
    # 采集端取消不归类，原始信息是英文
    host_query_apis["events"].append(
        finished_event("cancelled", 1788411801000, 1788411802000, message="execution cancelled by user")
    )

    (host,) = query_es_detail(IMMEDIATE_DETAIL_REQUEST)["hosts"]

    assert (host["status"], host["error_type"], host["message"]) == ("cancelled", "", "采集已被用户取消")
    # 已采数据的取消行同样带执行信息，Event 里没有取消人
    (row,) = query_es_hosts(EVENT_LIST_REQUEST)
    assert (row["status"], row["message"]) == ("cancelled", "采集已被用户取消")
    assert "error_type" not in row


def test_es_execution_detail_explains_unknown_host(host_query_apis):
    host_query_apis["events"].extend(
        [
            finished_event("failed", 1788411801000, 1788411802000, message="Profiling 发送失败"),
            started_event(HOST_QUERY_NOW - UNKNOWN_WINDOW_MS, bk_host_id=457, target="127.0.0.2"),
        ]
    )

    result = query_es_detail(IMMEDIATE_DETAIL_REQUEST)

    assert [(host["status"], host["message"]) for host in result["hosts"]] == [
        ("failed", "Profiling 发送失败"),
        ("unknown", "请检查agent状态及版本信息，若持续异常请联系管理员"),
    ]


def test_es_execution_detail_returns_selector_as_submitted(host_query_apis):
    host_query_apis["events"].extend(
        [
            finished_event(
                "succeed", 1788411801000, 1788411832000, config=host_config(process_selector=STATIC_COMMAND_SELECTOR)
            ),
            finished_event(
                "succeed",
                1788411801000,
                1788411832000,
                config=host_config(457, process_selector=STATIC_COMMAND_SELECTOR),
                bk_host_id=457,
            ),
        ]
    )

    config = query_es_detail(IMMEDIATE_DETAIL_REQUEST)["config"]

    assert config["target_config"]["nodes"] == [{"bk_host_id": 456}, {"bk_host_id": 457}]
    assert config["process_selector"] == STATIC_COMMAND_SELECTOR


def test_es_execution_detail_keeps_golang_config_without_selector(host_query_apis):
    golang_config = host_config(
        collector_config={"ip_address": "127.0.0.1", "port": 6060, "duration_sec": 30}, process_selector=None
    )
    host_query_apis["events"].append(finished_event("succeed", 1788411801000, 1788411832000, config=golang_config))

    assert query_es_detail(IMMEDIATE_DETAIL_REQUEST)["config"] == golang_config


def test_es_execution_detail_requires_existing_execution(host_query_apis):
    with pytest.raises(ValueError):
        query_es_detail(IMMEDIATE_DETAIL_REQUEST)


def test_es_execution_detail_rejects_when_events_exceed_limit(host_query_apis, mocker):
    mocker.patch(f"{ES_HANDLER_MODULE}.ACTIVE_PROFILING_ES_QUERY_MAX_SIZE", 2)
    host_query_apis["events"].extend(
        finished_event("succeed", 1788411801000, 1788411832000, bk_host_id=bk_host_id) for bk_host_id in (456, 457)
    )

    with pytest.raises(ValueError):
        query_es_detail(IMMEDIATE_DETAIL_REQUEST)


# MySQL 查询回退 Event ES：预计算停摆或漏写时，页内待校正的主机行按 Event 校正，MySQL 没有匹配行时改查 ES

STALE_AT = NOW_MS - 20 * 60 * 1000
STALE_STARTED_AT = STALE_AT + 1000
# 采集 30 秒 + 300 秒宽限后应转 unknown，现在早已过了
STALE_UNKNOWN_AT = STALE_STARTED_AT + 330 * 1000
STALE_FINISHED_AT = STALE_STARTED_AT + 31 * 1000
STALE_EVENT_KWARGS = {"task_id": 9001, "schedule_type": "immediate", "scheduled_at": STALE_AT}
PLANNED_AT = NOW_MS - 30 * 60 * 1000
PLANNED_EVENT_KWARGS = {"task_id": 77, "scheduled_at": PLANNED_AT}
JAVA_PROCESSES = [{"pid": 1234, "process_name": "java"}]


def create_stale_immediate():
    """预计算停摆：SaaS 建的立即执行两台主机都已受理，过了 unknown_at 仍是 running"""
    return create_execution(
        [
            {
                "bk_host_id": bk_host_id,
                "ip": ip,
                "status": "running",
                "started_at": STALE_STARTED_AT,
                "unknown_at": STALE_UNKNOWN_AT,
            }
            for bk_host_id, ip in ((456, "127.0.0.1"), (457, "127.0.0.2"))
        ],
        schedule_type="immediate",
        task_id=9001,
        scheduled_at=STALE_AT,
        task_name="native-cpu",
        collection_method="perf",
        collection_type="native_cpu",
        execution_status="running",
        status_summary={"running": 2},
        started_at=STALE_STARTED_AT,
    )


def stale_host_events():
    """456 采集完成并上报了 finished，457 没有任何 Event"""
    return [
        finished_event("succeed", STALE_STARTED_AT, STALE_FINISHED_AT, processes=JAVA_PROCESSES, **STALE_EVENT_KWARGS),
        started_event(STALE_STARTED_AT, **STALE_EVENT_KWARGS),
    ]


def planned_execution_events():
    """预计算停摆期间的一次 cron 执行：执行行由预计算按 Event 建，MySQL 里没有，只有 Event"""
    host_457 = {"bk_host_id": 457, "target": "127.0.0.2", **PLANNED_EVENT_KWARGS}
    return [
        finished_event(
            "succeed", PLANNED_AT + 1000, PLANNED_AT + 32000, processes=JAVA_PROCESSES, **PLANNED_EVENT_KWARGS
        ),
        started_event(PLANNED_AT + 1000, **PLANNED_EVENT_KWARGS),
        finished_event("failed", PLANNED_AT + 1000, PLANNED_AT + 2000, message="no process", **host_457),
        started_event(PLANNED_AT + 1000, **host_457),
    ]


@pytest.mark.django_db(databases="__all__")
def test_query_hosts_reconciles_overdue_hosts_by_events(query_rows, event_es):
    create_stale_immediate()
    event_es.events.extend(stale_host_events())

    rows = query_hosts()

    # Event 里有 finished 的以 Event 为准；没有任何 Event 的按超时派生为 unknown，不再一直显示 running
    assert [
        (row["bk_host_id"], row["status"], row["started_at"], row["finished_at"], row["processes"]) for row in rows[:2]
    ] == [
        (457, "unknown", STALE_STARTED_AT, None, []),
        (456, "succeed", STALE_STARTED_AT, STALE_FINISHED_AT, JAVA_PROCESSES),
    ]
    # 行的其余字段仍来自执行表，立即执行不返回 task_id
    assert rows[1]["task"] == {"name": "native-cpu", "schedule_type": "immediate"}
    # 一页只回查一次：按页内待校正行（含改造前的 unknown 立即执行）的计划时间与主机筛选，窗口放到当前
    (query_body,) = sent_query_bodies(event_es.query)
    filter_dict = query_body["query_configs"][0]["filter_dict"]
    assert (filter_dict["scheduled_at"], filter_dict["bk_host_id"]) == (
        [str(MID_AT), str(STALE_AT)],
        ["456", "457", "459"],
    )
    assert (query_body["start_time"], query_body["end_time"]) == (
        MID_AT - UNKNOWN_WINDOW_MS,
        NOW_MS + UNKNOWN_WINDOW_MS,
    )


@pytest.mark.django_db(databases="__all__")
def test_execution_detail_reconciles_legacy_immediate_without_task_id(query_rows, event_es):
    # 改造前上报的立即执行 Event 没有 task_id，执行表记为 0，按同一执行键匹配
    event_es.events.append(
        finished_event(
            "failed",
            MID_AT + 100,
            MID_AT + 5000,
            message="upload failed",
            error_type="upload_failed",
            bk_host_id=459,
            target="127.0.1.10",
            scheduled_at=MID_AT,
        )
    )

    detail = QueryActiveProfilingExecutionDetailResource().request({"bk_biz_id": 2, "scheduled_at": MID_AT})

    assert [(host["status"], host["error_type"], host["message"], host["finished_at"]) for host in detail["hosts"]] == [
        ("failed", "upload_failed", "upload failed", MID_AT + 5000)
    ]
    # 执行汇总按校正后的全部主机重算
    assert (detail["execution_status"], detail["status_summary"], detail["finished_at"]) == (
        "failed",
        {"failed": 1},
        MID_AT + 5000,
    )


@pytest.mark.django_db(databases="__all__")
def test_list_executions_recalculates_summary_after_reconciling(query_rows, event_es):
    create_stale_immediate()
    event_es.events.extend(stale_host_events())

    rows = ListActiveProfilingExecutionsResource().request(
        {**TIME_RANGE, "filters": {"schedule_types": ["immediate"]}}
    )["data"]

    stale = rows[0]
    assert (stale["scheduled_at"], stale["execution_status"], stale["status_summary"]) == (
        STALE_AT,
        "partial_succeed",
        {"succeed": 1, "unknown": 1},
    )
    # 不再有 running 主机，外层结束时间取已结束主机中最晚的一台
    assert (stale["started_at"], stale["finished_at"], stale["target_count"]) == (
        STALE_STARTED_AT,
        STALE_FINISHED_AT,
        2,
    )
    assert stale["hosts"] == [{"bk_host_id": 456, "ip": "127.0.0.1"}, {"bk_host_id": 457, "ip": "127.0.0.2"}]
    # 没有待校正主机的执行保持库里的汇总
    assert rows[2]["status_summary"] == {"failed": 1, "outdate": 1}


@pytest.mark.django_db(databases="__all__")
def test_reconcile_skips_es_without_overdue_hosts(query_rows, event_es):
    # 还没到 unknown_at 的 running、终态行都不回查 ES
    create_execution(
        [
            {
                "bk_host_id": 460,
                "ip": "127.0.1.11",
                "status": "running",
                "started_at": NOW_MS - 60 * 1000,
                "unknown_at": NOW_MS + 270 * 1000,
            }
        ],
        schedule_type="cron",
        task_id=12,
        scheduled_at=NOW_MS - 61 * 1000,
        task_name="order-api-cpu",
        collection_method="perf",
        collection_type="native_cpu",
        execution_status="running",
        status_summary={"running": 1},
    )

    assert host_keys(query_hosts(task_id=12)) == [(NOW_MS - 61 * 1000, 460), (RECENT_AT, 457), (RECENT_AT, 456)]
    ListActiveProfilingExecutionsResource().request({**TIME_RANGE, "filters": {"task_id": 12}})
    QueryActiveProfilingExecutionDetailResource().request({"bk_biz_id": 2, "task_id": 12, "scheduled_at": RECENT_AT})

    event_es.query.assert_not_called()


@pytest.mark.django_db(databases="__all__")
def test_queries_fall_back_to_es_when_mysql_has_no_rows(query_rows, event_es, fallback_signals):
    event_es.events.extend(planned_execution_events())
    request = {**TIME_RANGE, "filters": {"task_id": 77}}
    task = {"task_id": 77, "name": "java-cpu-daily", "schedule_type": "cron"}

    hosts = QueryActiveProfilingHostsResource().request(request)["data"]
    executions = ListActiveProfilingExecutionsResource().request(request)["data"]
    detail = QueryActiveProfilingExecutionDetailResource().request(
        {"bk_biz_id": 2, "task_id": 77, "scheduled_at": PLANNED_AT}
    )

    assert [(row["bk_host_id"], row["status"], row["task"]) for row in hosts] == [
        (456, "succeed", task),
        (457, "failed", task),
    ]
    assert [(row["task_id"], row["execution_status"], row["status_summary"]) for row in executions] == [
        (77, "partial_succeed", {"succeed": 1, "failed": 1})
    ]
    assert (detail["task_id"], detail["total_hosts"], [host["status"] for host in detail["hosts"]]) == (
        77,
        2,
        ["succeed", "failed"],
    )
    # 每次切换都打一条带关键字的 warning 日志并计 switch，用于配置告警
    assert fallback_signals.counted() == [
        ("query_hosts", "switch", "no_rows"),
        ("list_executions", "switch", "no_rows"),
        ("query_execution_detail", "switch", "no_rows"),
    ]
    assert len(fallback_signals.warnings()) == 3
    assert all("switched to es" in args[0] and args[1] == "no_rows" for args in fallback_signals.warnings())


def colliding_planned_and_immediate_events():
    """同一业务同一毫秒只有 Event 的两次执行：计划 77 的一次执行（主机 456），
    以及执行行 id 恰好也是 77 的一次立即执行（主机 457）；计划 ID 与执行行 id 取值空间不同，数值可能相同"""
    immediate = {"bk_host_id": 457, "target": "127.0.0.2", "schedule_type": "immediate", **PLANNED_EVENT_KWARGS}
    return [
        finished_event("succeed", PLANNED_AT + 1000, PLANNED_AT + 32000, **PLANNED_EVENT_KWARGS),
        started_event(PLANNED_AT + 1000, **PLANNED_EVENT_KWARGS),
        finished_event("failed", PLANNED_AT + 1000, PLANNED_AT + 2000, message="no process", **immediate),
        started_event(PLANNED_AT + 1000, **immediate),
    ]


@pytest.mark.django_db(databases="__all__")
@pytest.mark.parametrize(
    ("schedule_type", "bk_host_ids"),
    [
        ("cron", [456]),
        ("immediate", [457]),
        # 不传执行方式时保持原行为，按时间与 task_id 回查
        (None, [456, 457]),
    ],
)
def test_es_detail_separates_colliding_task_id_by_schedule_type(
    query_rows, event_es, fallback_signals, schedule_type, bk_host_ids
):
    event_es.events.extend(colliding_planned_and_immediate_events())
    request = {"bk_biz_id": 2, "task_id": 77, "scheduled_at": PLANNED_AT}
    if schedule_type:
        request["schedule_type"] = schedule_type

    detail = QueryActiveProfilingExecutionDetailResource().request(request)

    assert [host["bk_host_id"] for host in detail["hosts"]] == bk_host_ids
    if schedule_type:
        assert detail["schedule_type"] == schedule_type


@pytest.mark.django_db(databases="__all__")
def test_mysql_detail_filters_task_id_by_schedule_type(query_rows, event_es, fallback_signals):
    # 立即执行的 task_id 是执行行 id；按计划执行查同一 task_id 时不能命中这次立即执行，执行表查不到再回查 Event
    execution = create_execution(
        [
            {
                "bk_host_id": 456,
                "ip": "127.0.0.1",
                "status": "succeed",
                "started_at": PLANNED_AT + 1000,
                "finished_at": PLANNED_AT + 31000,
            }
        ],
        schedule_type="immediate",
        scheduled_at=PLANNED_AT,
        task_name="adhoc",
        collection_method="perf",
        collection_type="native_cpu",
        execution_status="succeed",
    )
    execution.task_id = execution.id
    execution.save(update_fields=["task_id"])
    request = {"bk_biz_id": 2, "task_id": execution.id, "scheduled_at": PLANNED_AT}

    assert QueryActiveProfilingExecutionDetailResource().request({**request, "schedule_type": "immediate"})["id"] == (
        execution.id
    )
    with pytest.raises(ValueError):
        QueryActiveProfilingExecutionDetailResource().request({**request, "schedule_type": "cron"})
    # 不传执行方式时保持原行为
    assert QueryActiveProfilingExecutionDetailResource().request(request)["id"] == execution.id


@pytest.mark.django_db(databases="__all__")
def test_fallback_signals_only_when_es_has_data(query_rows, event_es, fallback_signals):
    # MySQL 与 ES 都没有数据：不算切换；页内只有真 unknown、ES 也没有 finished：不算校正
    assert query_hosts(task_id=77) == []
    query_hosts()
    assert (fallback_signals.counted(), fallback_signals.warnings()) == ([], [])

    # 按 Event 校正了预计算没写入的行只计 reconcile，不打 warning，偶发的处理不过来不会触发告警
    create_stale_immediate()
    event_es.events.extend(stale_host_events())
    query_hosts()
    assert (fallback_signals.counted(), fallback_signals.warnings()) == (
        [("query_hosts", "reconcile", "overdue")],
        [],
    )


@pytest.mark.django_db(databases="__all__")
def test_execution_detail_requires_execution_in_mysql_or_es(query_rows, event_es):
    with pytest.raises(ValueError):
        QueryActiveProfilingExecutionDetailResource().request(
            {"bk_biz_id": 2, "task_id": 77, "scheduled_at": PLANNED_AT}
        )


@pytest.mark.django_db(databases="__all__")
def test_fallback_keeps_one_source_per_query_when_paging(query_rows, event_es):
    event_es.events.extend(planned_execution_events())

    # MySQL 有匹配行时空页只是翻到了末尾，不改查 ES
    assert QueryActiveProfilingHostsResource().request({**TIME_RANGE, "offset": 20})["data"] == []
    event_es.query.assert_not_called()
    # MySQL 一行都没有时各页都走 ES，offset 按 ES 的行计
    page = QueryActiveProfilingHostsResource().request({**TIME_RANGE, "filters": {"task_id": 77}, "offset": 1})["data"]
    assert [row["bk_host_id"] for row in page] == [457]


@pytest.mark.django_db(databases="__all__")
def test_es_failure_keeps_mysql_result(query_rows, event_es):
    create_stale_immediate()
    event_es.query.side_effect = RuntimeError("unify-query unavailable")

    # 回查失败不影响查询：过了 unknown_at 的 running 按超时派生为 unknown，空结果仍返回空
    assert [(row["bk_host_id"], row["status"]) for row in query_hosts()[:2]] == [(457, "unknown"), (456, "unknown")]
    assert query_hosts(task_id=77) == []


@pytest.mark.django_db(databases="__all__")
def test_host_status_filter_treats_overdue_running_as_unknown(query_rows, event_es):
    create_stale_immediate()

    # 预计算停摆时过了 unknown_at 的 running 不会转为 unknown，筛选与展示同一口径
    assert host_keys(query_hosts(status=["running"])) == [(RECENT_AT, 457)]
    assert host_keys(query_hosts(status=["unknown"])) == [(STALE_AT, 457), (STALE_AT, 456), (MID_AT, 459)]

    # 筛选按库里的状态选行；校正后的状态与筛选不符时仍保留该行，不让前端的分页提前结束
    event_es.events.extend(stale_host_events())
    assert [row["status"] for row in query_hosts(status=["unknown"])] == ["unknown", "succeed", "unknown"]


@pytest.mark.django_db(databases="__all__")
def test_reconcile_keeps_host_running_when_events_show_late_start(query_rows, event_es):
    # 主机离线错过计划时间、上线后才开始采集：预计算没收到 started，占位行已转 unknown，Event 显示仍在采集
    create_execution(
        [{"bk_host_id": 460, "ip": "127.0.1.11", "status": "unknown"}],
        schedule_type="once_at",
        task_id=31,
        scheduled_at=STALE_AT,
        task_name="once-cpu",
        collection_method="perf",
        collection_type="native_cpu",
        execution_status="unknown",
        status_summary={"unknown": 1},
    )
    event_es.events.append(
        started_event(
            NOW_MS - 60 * 1000,
            bk_host_id=460,
            target="127.0.1.11",
            task_id=31,
            schedule_type="once_at",
            scheduled_at=STALE_AT,
        )
    )

    detail = QueryActiveProfilingExecutionDetailResource().request(
        {"bk_biz_id": 2, "task_id": 31, "scheduled_at": STALE_AT}
    )

    assert [(host["status"], host["started_at"]) for host in detail["hosts"]] == [("running", NOW_MS - 60 * 1000)]
    assert (detail["execution_status"], detail["finished_at"]) == ("running", None)


@pytest.mark.django_db(databases="__all__")
def test_reconcile_ignores_last_group_when_events_reach_limit(query_rows, event_es, mocker):
    mocker.patch(f"{ES_HANDLER_MODULE}.ACTIVE_PROFILING_ES_QUERY_MAX_SIZE", 3)
    create_stale_immediate()
    host_457 = {"bk_host_id": 457, "target": "127.0.0.2", **STALE_EVENT_KWARGS}
    event_es.events.extend(
        [
            *stale_host_events(),
            finished_event("failed", STALE_STARTED_AT, STALE_FINISHED_AT, **host_457),
            started_event(STALE_STARTED_AT, **host_457),
        ]
    )

    # 读满上限时最后一组可能不完整，不用它校正，按超时派生
    assert [(row["bk_host_id"], row["status"]) for row in query_hosts()[:2]] == [(457, "unknown"), (456, "succeed")]


@pytest.mark.django_db(databases="__all__")
def test_reconcile_skips_host_filter_for_many_hosts(query_rows, event_es, mocker):
    mocker.patch(f"{ES_HANDLER_MODULE}.ACTIVE_PROFILING_ES_FALLBACK_MAX_HOST_TERMS", 2)
    create_stale_immediate()

    query_hosts()

    # 待校正主机多于上限时只按 scheduled_at 下推
    (query_body,) = sent_query_bodies(event_es.query)
    assert "bk_host_id" not in query_body["query_configs"][0]["filter_dict"]


@pytest.mark.django_db(databases="__all__")
def test_topk_falls_back_to_es_without_mysql_candidates(query_rows, event_es):
    scheduled_at = NOW_MS - 61 * 1000
    event_es.events.append(
        with_processes(
            finished_event("succeed", scheduled_at + 1000, scheduled_at + 31000, scheduled_at=scheduled_at),
            "java",
            "1234",
        )
    )
    request = {"bk_biz_id": 2, "start_time": NOW_MS - 10 * 60 * 1000, "end_time": NOW_MS, "field": "process_names"}

    assert QueryActiveProfilingTopKResource().request(request) == [{"value": "java", "alias": "java", "count": 1}]
    # ES 不支持关键字，带关键字时不回退
    event_es.query.reset_mock()
    assert QueryActiveProfilingTopKResource().request({**request, "keyword": "ja"}) == []
    event_es.query.assert_not_called()


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        (["succeed", "running"], "running"),
        (["unknown", "unknown"], "unknown"),
        (["succeed", "unknown"], "partial_succeed"),
        (["unknown", "failed"], "failed"),
    ],
)
def test_aggregate_execution_status(statuses, expected):
    assert aggregate_execution_status(statuses) == expected


@pytest.mark.django_db(databases="__all__")
def test_reconcile_checks_running_hosts_before_unknown_at(query_rows, event_es):
    # 采集 30 秒、开始已 2 分钟：还没到 unknown_at 但早该结束，预计算停摆时按 Event 尽早展示结果
    scheduled_at = NOW_MS - 121 * 1000
    started_at = NOW_MS - 120 * 1000
    create_execution(
        [
            {
                "bk_host_id": bk_host_id,
                "ip": ip,
                "status": "running",
                "started_at": started_at,
                "unknown_at": started_at + 330 * 1000,
            }
            for bk_host_id, ip in ((456, "127.0.0.1"), (457, "127.0.0.2"))
        ],
        schedule_type="immediate",
        task_id=9002,
        scheduled_at=scheduled_at,
        task_name="native-cpu",
        collection_method="perf",
        collection_type="native_cpu",
        execution_status="running",
        status_summary={"running": 2},
        started_at=started_at,
    )
    event_kwargs = {"task_id": 9002, "schedule_type": "immediate", "scheduled_at": scheduled_at}
    event_es.events.extend(
        [
            finished_event("succeed", started_at, started_at + 31 * 1000, **event_kwargs),
            started_event(started_at, **event_kwargs),
        ]
    )

    detail = QueryActiveProfilingExecutionDetailResource().request({"bk_biz_id": 2, "scheduled_at": scheduled_at})

    # Event 里已结束的展示终态；没有 finished 的还没到 unknown_at，仍为采集中
    assert [host["status"] for host in detail["hosts"]] == ["succeed", "running"]
    assert (detail["execution_status"], detail["status_summary"]) == ("running", {"succeed": 1, "running": 1})


LAG_CHECK_RANGE = (NOW_MS - 24 * 3600 * 1000, NOW_MS - 5 * 60 * 1000)


def check_lag():
    """页面打开时 SaaS 异步调用的落后判定，结论写入共享缓存，之后的列表请求读取"""
    return CheckActiveProfilingLagResource().request({"bk_biz_id": 2})


def lagging_event_es(event_es, check=True):
    """预计算停摆：ES 里 5 分钟前已上报的最新一次计划执行（PLANNED_AT），执行表里没有。
    执行表里最新一次计划执行是 RECENT_AT 的 cron，落后区间从它往前一个运行窗口算起，这次执行也取自 ES。
    check 为 True 时先做一次落后判定，模拟页面已打开、结论已写入缓存"""
    event_es.latest_planned.return_value = ("cron", PLANNED_AT, 77)
    recent_cron = {"task_id": 12, "scheduled_at": RECENT_AT}
    event_es.events.extend(
        [
            *planned_execution_events(),
            finished_event("succeed", RECENT_AT + 100, RECENT_AT + 31100, processes=JAVA_PROCESSES, **recent_cron),
            started_event(RECENT_AT + 100, **recent_cron),
            # 预计算只处理了这次执行的一部分：457 的 finished 还没写入执行表
            finished_event(
                "failed", RECENT_AT + 100, RECENT_AT + 200, bk_host_id=457, target="127.0.0.2", **recent_cron
            ),
        ]
    )
    if check:
        assert check_lag() == {"lagging": True}
    return event_es


@pytest.mark.django_db(databases="__all__")
def test_lists_merge_lagging_planned_executions_from_es(query_rows, event_es, fallback_signals):
    lagging_event_es(event_es)
    # 停摆期间提交的立即执行：456 已受理还没有 Event，457 下发失败，都只有 SaaS 写入的行
    immediate_at = NOW_MS - 20 * 60 * 1000
    immediate = create_execution(
        [
            {"bk_host_id": 456, "ip": "127.0.0.1", "status": "running", "unknown_at": NOW_MS + 60 * 1000},
            {
                "bk_host_id": 457,
                "ip": "127.0.0.2",
                "status": "failed",
                "started_at": immediate_at,
                "finished_at": immediate_at,
                "error_type": "dispatch_failed",
                "message": "agent not ready",
            },
        ],
        schedule_type="immediate",
        task_id=9100,
        scheduled_at=immediate_at,
        task_name="native-cpu-adhoc",
        collection_method="perf",
        collection_type="native_cpu",
        execution_status="running",
        status_summary={"running": 1, "failed": 1},
    )

    hosts = QueryActiveProfilingHostsResource().request(TIME_RANGE)
    executions = ListActiveProfilingExecutionsResource().request(TIME_RANGE)

    # 落后区间内的计划执行取自 ES，停摆期间的不会漏、只处理了一部分的按 Event 补全；
    # 立即执行与区间之前的行仍读 MySQL，没有 Event 的占位行、下发失败都还在
    assert [(row["scheduled_at"], row["bk_host_id"], row["status"]) for row in hosts["data"]] == [
        (immediate_at, 457, "failed"),
        (immediate_at, 456, "running"),
        (PLANNED_AT, 456, "succeed"),
        (PLANNED_AT, 457, "failed"),
        (RECENT_AT, 456, "succeed"),
        (RECENT_AT, 457, "failed"),
        (MID_AT, 459, "unknown"),
        (OLD_AT, 458, "failed"),
        (OLD_AT, 456, "outdate"),
    ]
    assert hosts["data"][0]["error_type"] == "dispatch_failed"
    # 取自 ES 的行在执行表已建行时带上行 id（RECENT_AT），还没建行的为空（PLANNED_AT）
    assert [
        (row["id"], row.get("task_id"), row["scheduled_at"], row["status_summary"]) for row in executions["data"]
    ] == [
        (immediate.id, None, immediate_at, {"running": 1, "failed": 1}),
        (None, 77, PLANNED_AT, {"succeed": 1, "failed": 1}),
        (query_rows.cron.id, 12, RECENT_AT, {"succeed": 1, "failed": 1}),
        (query_rows.legacy.id, None, MID_AT, {"unknown": 1}),
        (query_rows.expired.id, None, OLD_AT, {"failed": 1, "outdate": 1}),
    ]
    # 总行数为两路之和，切换前后口径一致
    assert (hosts["total"], executions["total"]) == (9, 5)
    # 只比最新一次计划执行；列表请求只读页面打开时写入的结论，不再查 ES 判定
    event_es.latest_planned.assert_called_once_with(*LAG_CHECK_RANGE)
    assert fallback_signals.counted() == [
        ("query_hosts", "switch", "lagging"),
        ("list_executions", "switch", "lagging"),
    ]
    # 日志带上预计算没处理的那次执行，便于人工介入
    assert all(
        "switched to es" in args[0] and args[1] == "lagging" and args[4] == ("cron", PLANNED_AT, 77)
        for args in fallback_signals.warnings()
    )


@pytest.mark.django_db(databases="__all__")
def test_lagging_merge_paginates_across_sources(query_rows, event_es):
    lagging_event_es(event_es)
    all_keys = host_keys(QueryActiveProfilingHostsResource().request(TIME_RANGE)["data"])

    pages = [
        QueryActiveProfilingHostsResource().request({**TIME_RANGE, "offset": offset, "limit": 2})
        for offset in range(0, 8, 2)
    ]

    # 两路归并后分页：各页拼起来与一次取全一致，不重不漏；每页的总行数相同，翻过末尾为空页
    assert [key for page in pages for key in host_keys(page["data"])] == all_keys
    assert [page["total"] for page in pages] == [7, 7, 7, 7]
    assert QueryActiveProfilingHostsResource().request({**TIME_RANGE, "offset": 20}) == {"data": [], "total": 7}
    # ES 的行与 MySQL 的行在同一页内
    assert host_keys(pages[1]["data"]) == [(RECENT_AT, 456), (RECENT_AT, 457)]
    assert host_keys(pages[2]["data"]) == [(MID_AT, 459), (OLD_AT, 458)]


@pytest.mark.django_db(databases="__all__")
def test_lagging_merge_applies_filters_to_both_sources(query_rows, event_es):
    lagging_event_es(event_es)

    # 状态筛选两路各自生效：ES 配对后在内存中筛，MySQL 按库里的状态筛
    failed = QueryActiveProfilingHostsResource().request({**TIME_RANGE, "filters": {"status": ["failed"]}})
    assert (host_keys(failed["data"]), failed["total"]) == (
        [(PLANNED_AT, 457), (RECENT_AT, 457), (OLD_AT, 458)],
        3,
    )
    executions = ListActiveProfilingExecutionsResource().request(
        {**TIME_RANGE, "filters": {"status": ["partial_succeed"]}}
    )
    assert [row["scheduled_at"] for row in executions["data"]] == [PLANNED_AT, RECENT_AT]
    assert executions["total"] == 2


def cancel_and_rename_lagging_cron(query_rows, event_es):
    """落后区间内执行表已有的 RECENT_AT cron：SaaS 受理了 457 的取消、把任务改了名，457 的 finished 还没上报，
    Event 里只有 started（采集 30 秒、开始已 1 小时，配出来是 unknown）"""
    lagging_event_es(event_es)
    finished_457 = event_es.events.pop()
    assert (finished_457["event_name"], finished_457["dimensions"]["bk_host_id"]) == (
        "active_profiling_finished",
        "457",
    )
    event_es.events.append(
        started_event(RECENT_AT + 100, bk_host_id=457, target="127.0.0.2", task_id=12, scheduled_at=RECENT_AT)
    )
    ActiveProfilingHostExecution.objects.filter(execution_id=query_rows.cron.id, bk_host_id=457).update(
        status="cancelled", started_at=RECENT_AT + 100, finished_at=RECENT_AT + 5000, cancelled_by="admin"
    )
    query_rows.cron.task_name = "order-api-renamed"
    query_rows.cron.save(update_fields=["task_name"])


@pytest.mark.django_db(databases="__all__")
def test_lagging_merge_keeps_mysql_cancel_and_rename(query_rows, event_es):
    cancel_and_rename_lagging_cron(query_rows, event_es)

    hosts = QueryActiveProfilingHostsResource().request(TIME_RANGE)["data"]
    executions = ListActiveProfilingExecutionsResource().request(TIME_RANGE)["data"]

    # 落后区间内的执行仍取自 ES，SaaS 写入的取消与改名覆盖上去，不会回到采集中
    recent_hosts = [row for row in hosts if row["scheduled_at"] == RECENT_AT]
    assert [(row["bk_host_id"], row["status"], row["finished_at"]) for row in recent_hosts] == [
        (456, "succeed", RECENT_AT + 31100),
        (457, "cancelled", RECENT_AT + 5000),
    ]
    # 取消人只有 MySQL 有，覆盖后的取消行同样显示
    assert [row.get("message") for row in recent_hosts] == [None, "采集已被用户 admin 取消"]
    assert {row["task"]["name"] for row in recent_hosts} == {"order-api-renamed"}
    recent_execution = next(row for row in executions if row["scheduled_at"] == RECENT_AT)
    # 执行汇总按覆盖后的主机重算
    assert (
        recent_execution["task_name"],
        recent_execution["execution_status"],
        recent_execution["status_summary"],
    ) == ("order-api-renamed", "partial_succeed", {"succeed": 1, "cancelled": 1})
    # 执行表里没有的执行不受影响
    planned = next(row for row in executions if row["scheduled_at"] == PLANNED_AT)
    assert (planned["task_name"], planned["status_summary"]) == ("java-cpu-daily", {"succeed": 1, "failed": 1})


@pytest.mark.django_db(databases="__all__")
def test_lagging_merge_shows_canceller_after_cancelled_finished_reported(query_rows, event_es):
    cancel_and_rename_lagging_cron(query_rows, event_es)
    # 采集端的 finished 已上报为 cancelled、预计算还没处理：状态与结束时间以 Event 为准，取消人仍取自 MySQL
    event_es.events[-1] = finished_event(
        "cancelled",
        RECENT_AT + 100,
        RECENT_AT + 4000,
        bk_host_id=457,
        target="127.0.0.2",
        task_id=12,
        scheduled_at=RECENT_AT,
        message="execution cancelled by user",
    )

    hosts = QueryActiveProfilingHostsResource().request(TIME_RANGE)["data"]

    row = next(row for row in hosts if (row["scheduled_at"], row["bk_host_id"]) == (RECENT_AT, 457))
    assert (row["status"], row["finished_at"], row["message"]) == (
        "cancelled",
        RECENT_AT + 4000,
        "采集已被用户 admin 取消",
    )


@pytest.mark.django_db(databases="__all__")
def test_lagging_merge_filters_by_overridden_status_and_task_name(query_rows, event_es):
    cancel_and_rename_lagging_cron(query_rows, event_es)

    def request(resource_cls, **filters):
        result = resource_cls().request({**TIME_RANGE, "filters": filters})
        keys = [
            (row["scheduled_at"], row["bk_host_id"]) if "bk_host_id" in row else row["scheduled_at"]
            for row in result["data"]
        ]
        return keys, result["total"]

    hosts, executions = QueryActiveProfilingHostsResource, ListActiveProfilingExecutionsResource
    # 状态按覆盖后的值筛：Event 里还是 started 的 457 按 cancelled 命中
    assert request(hosts, status=["cancelled"]) == ([(RECENT_AT, 457)], 1)
    # 任务名按覆盖后的名称筛：改名后的命中，Event 里的原名不再命中
    assert request(hosts, task_name="renamed") == ([(RECENT_AT, 456), (RECENT_AT, 457)], 2)
    assert request(hosts, task_name="java-cpu") == ([(PLANNED_AT, 456), (PLANNED_AT, 457)], 2)
    assert request(executions, task_name="renamed") == ([RECENT_AT], 1)
    # 主机条件选中执行后，覆盖后的任务名、执行状态同样在回查汇总后筛选
    assert request(executions, ips=["127.0.0.2"], task_name="renamed") == ([RECENT_AT], 1)
    assert request(executions, ips=["127.0.0.2"], status=["partial_succeed"]) == ([PLANNED_AT, RECENT_AT], 2)
    # 有覆盖时状态与任务名不下推 ES，在内存中按覆盖后的值筛
    pushed = [call.kwargs["query_body"]["query_configs"][0]["filter_dict"] for call in event_es.query.call_args_list]
    assert not any({"status", "task_name__include"} & set(filter_dict) for filter_dict in pushed)


@pytest.mark.django_db(databases="__all__")
def test_lagging_keeps_mysql_when_query_excludes_lag_gap(query_rows, event_es, fallback_signals):
    lagging_event_es(event_es, check=False)

    # 只筛立即执行：落后的只有计划执行，不用查 ES，连落后结论都不读
    immediate = QueryActiveProfilingHostsResource().request(
        {**TIME_RANGE, "filters": {"schedule_types": ["immediate"]}}
    )
    assert (host_keys(immediate["data"]), immediate["total"]) == ([(MID_AT, 459), (OLD_AT, 458), (OLD_AT, 456)], 3)
    event_es.latest_planned.assert_not_called()

    # 已判定落后，查询范围在落后区间（RECENT_AT 往前一个运行窗口）之前：只读 MySQL
    check_lag()
    before_gap = {**TIME_RANGE, "end_time": MID_AT}
    assert host_keys(QueryActiveProfilingHostsResource().request(before_gap)["data"]) == [
        (MID_AT, 459),
        (OLD_AT, 458),
        (OLD_AT, 456),
    ]
    assert [row["scheduled_at"] for row in ListActiveProfilingExecutionsResource().request(before_gap)["data"]] == [
        MID_AT,
        OLD_AT,
    ]
    # 只有页内校正按主机回查了 Event，没有按落后区间查 ES
    assert all(
        "bk_host_id" in call.kwargs["query_body"]["query_configs"][0]["filter_dict"]
        for call in event_es.query.call_args_list
    )
    assert fallback_signals.counted() == []


@pytest.mark.django_db(databases="__all__")
def test_lagging_takes_all_planned_executions_from_es_without_mysql_planned_rows(query_rows, event_es):
    lagging_event_es(event_es)
    # 执行表里一次计划执行都没有（预计算一开始就没消费）：落后区间不设起点，计划执行全部取自 ES
    ActiveProfilingHostExecution.objects.filter(execution_id=query_rows.cron.id).delete()
    query_rows.cron.delete()

    hosts = QueryActiveProfilingHostsResource().request(TIME_RANGE)

    assert host_keys(hosts["data"])[:4] == [(PLANNED_AT, 456), (PLANNED_AT, 457), (RECENT_AT, 456), (RECENT_AT, 457)]
    assert hosts["total"] == 7


@pytest.mark.django_db(databases="__all__")
def test_lagging_merge_falls_back_to_mysql_when_es_fails(query_rows, event_es):
    lagging_event_es(event_es)
    event_es.query.side_effect = RuntimeError("unify-query unavailable")

    # ES 查询失败：仍按 MySQL 返回，落后区间内的计划执行不排除
    hosts = QueryActiveProfilingHostsResource().request(TIME_RANGE)
    assert (len(hosts["data"]), hosts["total"]) == (5, 5)
    assert host_keys(hosts["data"])[:2] == [(RECENT_AT, 457), (RECENT_AT, 456)]


@pytest.mark.django_db(databases="__all__")
def test_lagging_total_is_unknown_when_lag_gap_exceeds_es_limit(query_rows, event_es, mocker):
    lagging_event_es(event_es)
    mocker.patch(f"{ES_HANDLER_MODULE}.ACTIVE_PROFILING_ES_QUERY_MAX_SIZE", 6)

    # 落后区间内的 Event 超出查询上限：本页照常返回，总行数未知
    hosts = QueryActiveProfilingHostsResource().request({**TIME_RANGE, "limit": 2})
    assert host_keys(hosts["data"]) == [(PLANNED_AT, 456), (PLANNED_AT, 457)]
    assert hosts["total"] is None


@pytest.mark.django_db(databases="__all__")
def test_topk_merges_lagging_candidates_from_es(query_rows, event_es, mocker):
    lagging_event_es(event_es)
    group_counts = mocker.patch.object(
        ActiveProfilingEventQueryHandler,
        "_query_group_counts",
        return_value=[(("java-cpu-daily",), 4), (("order-api-cpu",), 3)],
    )

    topk = QueryActiveProfilingTopKResource().request({**TIME_RANGE, "field": "task_name"})

    # 落后区间内的计划执行（含执行表里已有的 RECENT_AT 那次 cron）只按 ES 计，MySQL 一侧排除，不重复计数
    assert [(item["value"], item["count"]) for item in topk] == [
        ("java-cpu-daily", 4),
        ("order-api-cpu", 3),
        ("order-api-cpu-adhoc", 2),
        ("go-cpu-legacy", 1),
    ]
    # ES 只查落后区间内的计划执行
    gap_params = group_counts.call_args.args[0]
    assert gap_params["start_time"] == RECENT_AT - 600 * 1000
    assert gap_params["filters"]["schedule_types"] == ["once_at", "cron"]


@pytest.mark.parametrize(
    ("field", "es_method", "es_result", "expected"),
    [
        # 主机级字段：RECENT_AT 那次 cron 的 127.0.0.1、127.0.0.2 只按 ES 计
        (
            "target",
            "_query_group_counts",
            [(("127.0.0.1",), 2), (("127.0.0.2",), 2)],
            [("127.0.0.1", 3), ("127.0.0.2", 2), ("127.0.0.3", 1), ("127.0.1.10", 1)],
        ),
        # 进程候选按最近出现排序，落后区间内的在前；order_api 只出现在 RECENT_AT 那次 cron，只计一次
        (
            "process_names",
            "_query_recent_processes",
            [{"value": "java", "alias": "java", "count": 2}, {"value": "order_api", "alias": "order_api", "count": 1}],
            [("java", 3), ("order_api", 1)],
        ),
    ],
)
@pytest.mark.django_db(databases="__all__")
def test_topk_excludes_lagging_planned_executions_from_mysql_candidates(
    query_rows, event_es, mocker, field, es_method, es_result, expected
):
    lagging_event_es(event_es)
    mocker.patch.object(ActiveProfilingEventQueryHandler, es_method, return_value=es_result)

    topk = QueryActiveProfilingTopKResource().request({**TIME_RANGE, "field": field})

    assert [(item["value"], item["count"]) for item in topk] == expected


@pytest.mark.django_db(databases="__all__")
def test_topk_keeps_all_mysql_candidates_when_lagging_es_fails(query_rows, event_es, mocker):
    lagging_event_es(event_es)
    mocker.patch.object(ActiveProfilingEventQueryHandler, "_query_group_counts", side_effect=RuntimeError("down"))

    topk = QueryActiveProfilingTopKResource().request({**TIME_RANGE, "field": "task_name"})

    # ES 查询失败时不排除落后区间，按 MySQL 的全部候选返回
    assert [(item["value"], item["count"]) for item in topk] == [
        ("order-api-cpu", 2),
        ("order-api-cpu-adhoc", 2),
        ("go-cpu-legacy", 1),
    ]


@pytest.mark.django_db(databases="__all__")
def test_lists_stay_on_mysql_when_latest_planned_execution_written(query_rows, event_es, fallback_signals):
    event_es.latest_planned.return_value = ("cron", RECENT_AT, 12)
    assert check_lag() == {"lagging": False}

    assert host_keys(query_hosts()) == [(RECENT_AT, 457), (RECENT_AT, 456), (MID_AT, 459), (OLD_AT, 458), (OLD_AT, 456)]
    event_es.latest_planned.assert_called_once()
    assert fallback_signals.counted() == []


@pytest.mark.django_db(databases="__all__")
def test_lagging_keeps_mysql_for_queries_es_does_not_support(query_rows, event_es, fallback_signals):
    event_es.latest_planned.return_value = ("cron", PLANNED_AT, 77)
    event_es.events.extend(planned_execution_events())

    # ES 不支持按 unknown 筛选、带关键字的候选，仍查 MySQL 并补上终态，连落后结论都不读
    assert host_keys(query_hosts(status=["unknown"])) == [(MID_AT, 459)]
    topk = QueryActiveProfilingTopKResource().request({**TIME_RANGE, "field": "task_name", "keyword": "legacy"})
    assert [item["value"] for item in topk] == ["go-cpu-legacy"]
    event_es.latest_planned.assert_not_called()
    assert fallback_signals.counted() == []


@pytest.mark.django_db(databases="__all__")
def test_lag_check_failure_keeps_mysql_and_is_cached(query_rows, event_es, fallback_signals):
    event_es.latest_planned.side_effect = RuntimeError("unify-query unavailable")

    # 判定失败按没落后处理，结论同样缓存
    assert check_lag() == {"lagging": False}
    assert len(query_hosts()) == 5
    assert len(ListActiveProfilingExecutionsResource().request(TIME_RANGE)["data"]) == 3
    event_es.latest_planned.assert_called_once()
    assert fallback_signals.counted() == []


@pytest.mark.django_db(databases="__all__")
def test_lists_read_mysql_without_lag_conclusion(query_rows, event_es, fallback_signals):
    lagging_event_es(event_es, check=False)

    # 页面刚打开、异步判定还没写入结论：按没落后只读 MySQL，列表请求不同步查 ES 判定
    assert host_keys(query_hosts()) == [(RECENT_AT, 457), (RECENT_AT, 456), (MID_AT, 459), (OLD_AT, 458), (OLD_AT, 456)]
    ListActiveProfilingExecutionsResource().request(TIME_RANGE)
    QueryActiveProfilingTopKResource().request({**TIME_RANGE, "field": "task_name"})
    event_es.latest_planned.assert_not_called()
    assert fallback_signals.counted() == []

    # 页面打开时触发的判定写入结论后，之后的请求合并落后区间内取自 ES 的计划执行
    check_lag()
    assert host_keys(query_hosts())[:2] == [(PLANNED_AT, 456), (PLANNED_AT, 457)]
    assert fallback_signals.counted() == [("query_hosts", "switch", "lagging")]


@pytest.mark.django_db(databases="__all__")
def test_lag_conclusion_is_kept_in_shared_cache_for_five_minutes(query_rows, event_es, mocker):
    cache_set = mocker.spy(caches["default"], "set")
    lagging_event_es(event_es)

    # api 有上百个进程，进程内缓存几乎命中不了；结论存在共享缓存里，各进程读同一份
    handler = ActiveProfilingExecutionQueryHandler(2)
    key = handler.lag_cache_key(handler.bk_tenant_id, 2)
    cache_set.assert_called_once_with(key, ("cron", PLANNED_AT, 77), 5 * 60)
    caches["locmem"].clear()
    assert host_keys(query_hosts())[:2] == [(PLANNED_AT, 456), (PLANNED_AT, 457)]


def test_es_query_latest_planned_execution(host_query_apis):
    handler = ActiveProfilingEventQueryHandler(2)
    assert handler.query_latest_planned_execution(1788300000000, 1788400000000) is None

    host_query_apis["events"].append(
        finished_event("succeed", 1788310801000, 1788310832000, task_id=123, scheduled_at=1788310800000)
    )

    assert handler.query_latest_planned_execution(1788300000000, 1788400000000) == ("cron", 1788310800000, 123)
    # 只看计划执行，时间范围按上报时间，按 scheduled_at 倒序只取 1 条
    query_body = sent_query_bodies(host_query_apis["query"])[-1]
    assert query_body["query_configs"][0]["filter_dict"]["schedule_type"] == ["once_at", "cron"]
    assert (query_body["start_time"], query_body["end_time"], query_body["limit"]) == (1788300000000, 1788400000000, 1)
    assert query_body["order_by"][0] == "-dimensions.scheduled_at"

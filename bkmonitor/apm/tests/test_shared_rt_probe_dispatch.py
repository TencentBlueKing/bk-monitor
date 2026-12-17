"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import datetime
import json
import logging
from types import SimpleNamespace
from typing import Any

import fakeredis
import pytest
import pytz
import requests
from celery.exceptions import Retry
from redis.lock import Lock

from alarm_backends.service.scheduler.tasks import cron
from apm.constants import ApmCacheType
from apm.core.discover.base import DiscoverBase, TopoHandler
from apm.core.discover.endpoint import EndpointDiscover
from apm.core.discover.host import HostDiscover
from apm.core.discover.instance import InstanceDiscover
from apm.core.discover.node import NodeDiscover
from apm.core.discover.relation import RelationDiscover
from apm.core.discover.remote_service_relation import RemoteServiceRelationDiscover
from apm.core.discover.root_endpoint import RootEndpointDiscover
from apm.core.handlers.apm_cache_handler import ApmCacheHandler
from apm.models import (
    ApmApplication,
    EbpfApplicationConfig,
    Endpoint,
    HostInstance,
    RemoteServiceRelation,
    RootEndpoint,
    TopoInstance,
    TopoNode,
    TopoRelation,
    TraceDataSource,
)
from apm.task import tasks
from bkmonitor.utils.tenant import get_local_tenant_id, set_local_tenant_id
from constants.common import DEFAULT_TENANT_ID
from core.errors.alarm_backends import CronLeaseLost
from metadata.models import ESStorage


@pytest.fixture
def fake_redis(mocker):
    client = fakeredis.FakeRedis()
    mocker.patch.object(ApmCacheHandler, "get_redis_client", return_value=client)

    def release(lock: Lock, token: bytes) -> None:
        assert lock.redis.get(lock.name) == token
        lock.redis.delete(lock.name)

    mocker.patch.object(Lock, "do_release", release)
    return client


def test_parent_guards_zero_quick_interval_batches_150_and_keeps_silent_out_of_sent(
    fake_redis, mocker, settings
) -> None:
    now = datetime.datetime(2026, 10, 26, 17, 0, tzinfo=datetime.timezone.utc)
    old_created = now - datetime.timedelta(hours=2)
    settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL = 0
    settings.APM_APPLICATION_QUICK_REFRESH_DELTA = 30
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = [9]
    mocker.patch.object(tasks.timezone, "now", return_value=now)
    mocker.patch.object(tasks.time, "time", return_value=now.timestamp())
    mocker.patch.object(tasks.EbpfApplicationConfig.objects, "all").return_value.values.return_value = []
    mocker.patch.object(cron.metrics, "report_all")

    shared_apps: list[tuple[int, str, int, datetime.datetime]] = [
        (2, f"demo-{idx:03d}", 1000 + idx * 10, old_created) for idx in range(155)
    ]
    extra_apps: list[tuple[int, str, int, datetime.datetime]] = [
        (2, "quick-due", 20, now - datetime.timedelta(minutes=5)),
        (2, "quick-skip", 21, now - datetime.timedelta(minutes=5)),
        (9, "black-biz-demo", 30, old_created),
        (2, "exclusive-demo", 50, old_created),
    ]
    mocker.patch.object(tasks.ApmApplication.objects, "filter").return_value.values_list.return_value = (
        shared_apps + extra_apps
    )

    shared_rt_map: dict[int, str | None] = {app_id: "apm_global.shared_trace_0002" for _, _, app_id, _ in shared_apps}
    shared_rt_map[50] = None
    query_spy = mocker.patch.object(tasks, "query_shared_rts_by_app_ids", return_value=shared_rt_map)
    cleanup_spy = mocker.patch.object(tasks, "_cleanup_idle_shared_apps")

    probe_batches: list[int] = []
    active_end_us = float((int(now.timestamp()) - 30) * 1_000_000)

    def fake_probe(rt_id: str, candidate_names: list[str], probe_now: int) -> dict[str, int]:
        probe_batches.append(len(candidate_names))
        if "demo-000" in candidate_names:
            return {"demo-000": int(active_end_us), "demo-001": int(active_end_us)}
        return {"demo-154": int(active_end_us)}

    mocker.patch.object(tasks, "_probe_shared_rt_latest_end_us", side_effect=fake_probe)

    # 让 demo-001 首次入队失败触发父任务 30s 重试；重试时 demo-002 新产生数据应能被重新探活捕获（因静默未写入 sent）。
    def fake_apply_async(*, args: tuple[int, str], headers: dict[str, Any]) -> SimpleNamespace:
        if args == (2, "demo-001") and fake_apply_async.failed_once is False:
            fake_apply_async.failed_once = True
            raise RuntimeError("broker transient failure")
        return SimpleNamespace(id=f"task-{args[1]}")

    fake_apply_async.failed_once = False  # type: ignore[attr-defined]
    send_handler = mocker.patch.object(tasks.handler, "apply_async", side_effect=fake_apply_async)

    with pytest.raises(Retry) as retry_exc:
        cron.apm_task_tasks_topo_discover_cron.apply(headers={"discovery_scheduled_at": now.timestamp()}, throw=True)

    initial_queried_ids = query_spy.call_args_list[0].args[0]
    assert 20 not in initial_queried_ids
    assert 30 not in initial_queried_ids
    assert probe_batches == [150, 5]
    assert [call.kwargs["args"] for call in send_handler.call_args_list] == [
        (2, "quick-due"),
        (9, "black-biz-demo"),
        (2, "exclusive-demo"),
        (2, "demo-000"),
        (2, "demo-001"),
        (2, "demo-154"),
    ]
    round_minute = int(now.timestamp() // 60)
    sent_key = f"apm.tasks.topo.discover.{settings.PLATFORM}.{settings.ENVIRONMENT}.{round_minute}"
    sent_ids = {int(v) for v in fake_redis.smembers(sent_key)}
    # 仅成功派发的 5 个应用记入 sent；失败的 demo-001（1010）与 152 个静默应用均不在 sent 中，且异常优先重抛不提前执行清理。
    assert sent_ids == {20, 30, 50, 1000, 2540}
    assert cleanup_spy.call_count == 0

    def fake_probe_on_retry(rt_id: str, candidate_names: list[str], probe_now: int) -> dict[str, int]:
        assert "demo-000" not in candidate_names
        assert "demo-154" not in candidate_names
        return {name: int(active_end_us) for name in ("demo-001", "demo-002") if name in candidate_names}

    before_retry_calls = send_handler.call_count
    mocker.patch.object(tasks, "_probe_shared_rt_latest_end_us", side_effect=fake_probe_on_retry)
    retry_exc.value.sig.apply(throw=True)
    assert [call.kwargs["args"] for call in send_handler.call_args_list[before_retry_calls:]] == [
        (2, "demo-001"),
        (2, "demo-002"),
    ]
    assert cleanup_spy.call_count == 1


@pytest.mark.django_db(databases="__all__")
def test_query_shared_rts_picks_lowest_pk_datasource_and_excludes_disabled_or_ebpf() -> None:
    app_shared = ApmApplication.objects.create(
        bk_biz_id=2, app_name="shared-demo", app_alias="shared-demo", description="", is_enabled=True
    )
    app_dup = ApmApplication.objects.create(
        bk_biz_id=2, app_name="dup-demo", app_alias="dup-demo", description="", is_enabled=True
    )
    app_empty_rt = ApmApplication.objects.create(
        bk_biz_id=2, app_name="empty-rt-demo", app_alias="empty-rt-demo", description="", is_enabled=True
    )
    app_no_ds = ApmApplication.objects.create(
        bk_biz_id=2, app_name="no-ds-demo", app_alias="no-ds-demo", description="", is_enabled=True
    )
    app_disabled = ApmApplication.objects.create(
        bk_biz_id=2, app_name="disabled-demo", app_alias="disabled-demo", description="", is_enabled=False
    )
    app_ebpf = ApmApplication.objects.create(
        bk_biz_id=2, app_name="ebpf-demo", app_alias="ebpf-demo", description="", is_enabled=True
    )
    EbpfApplicationConfig.objects.create(bk_biz_id=2, application_id=app_ebpf.id)

    TraceDataSource.objects.create(
        bk_biz_id=2,
        app_name="shared-demo",
        bk_data_id=1001,
        result_table_id="apm_global.shared_trace_0002",
        shared_datasource_id=1,
    )
    # 同一 (bk_biz_id, app_name) 首条为独占、次条为共享时，必须对齐 .first() 语义返回 None。
    TraceDataSource.objects.create(
        bk_biz_id=2,
        app_name="dup-demo",
        bk_data_id=1002,
        result_table_id="2_bkapm_trace_dup_demo.base",
        shared_datasource_id=None,
    )
    TraceDataSource.objects.create(
        bk_biz_id=2,
        app_name="dup-demo",
        bk_data_id=1001,
        result_table_id="apm_global.shared_trace_0002",
        shared_datasource_id=1,
    )
    TraceDataSource.objects.create(
        bk_biz_id=2,
        app_name="empty-rt-demo",
        bk_data_id=1001,
        result_table_id="",
        shared_datasource_id=1,
    )
    TraceDataSource.objects.create(
        bk_biz_id=2,
        app_name="disabled-demo",
        bk_data_id=1001,
        result_table_id="apm_global.shared_trace_0002",
        shared_datasource_id=1,
    )
    TraceDataSource.objects.create(
        bk_biz_id=2,
        app_name="ebpf-demo",
        bk_data_id=1001,
        result_table_id="apm_global.shared_trace_0002",
        shared_datasource_id=1,
    )

    result = tasks.query_shared_rts_by_app_ids(
        [app_shared.id, app_dup.id, app_empty_rt.id, app_no_ds.id, app_disabled.id, app_ebpf.id]
    )

    assert result == {
        app_shared.id: "apm_global.shared_trace_0002",
        app_dup.id: None,
        app_empty_rt.id: None,
        app_no_ds.id: None,
    }


def test_probe_microsecond_boundaries_same_name_independent_checkpoints_and_zero_checkpoint_write(
    fake_redis, mocker, settings
) -> None:
    rt_id = "apm_global.shared_trace_0002"
    probe_now = 10_020
    last_check = 8_200
    scheduled_time = datetime.datetime.fromtimestamp(probe_now, tz=datetime.timezone.utc).replace(
        second=0, microsecond=0
    )
    old_created = scheduled_time - datetime.timedelta(hours=2)
    settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL = 2
    settings.APM_APPLICATION_QUICK_REFRESH_DELTA = 30
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
    mocker.patch.object(tasks.time, "time", return_value=float(probe_now) + 0.4)
    mocker.patch.object(tasks.EbpfApplicationConfig.objects, "all").return_value.values.return_value = []

    # round_minute = 10020 // 60 = 167 -> scheduled_time.minute % 10 == 7，因此构造 app_id % 10 == 7。
    # (167 // 10) % 36 == 16，让 pure-idle 使用 app_id = 167（167 // 10 == 16）命中 6h 清理槽位，其余静默应用不命中。
    due_apps: list[tuple[int, str, int, datetime.datetime]] = [
        (2, "demo-shared-recent", 17, old_created),
        (3, "demo-shared-recent", 27, old_created),
        (2, "demo-shared-ckpt", 37, old_created),
        (3, "demo-shared-ckpt", 47, old_created),
        (2, "boundary-before", 57, old_created),
        (2, "boundary-exact", 67, old_created),
        (2, "boundary-after", 77, old_created),
        (2, "bad-checkpoint", 87, old_created),
        (2, "pure-idle", 167, old_created),
    ]
    mocker.patch.object(tasks.ApmApplication.objects, "filter").return_value.values_list.return_value = due_apps
    mocker.patch.object(
        tasks,
        "query_shared_rts_by_app_ids",
        return_value={app_id: rt_id for _, _, app_id, _ in due_apps},
    )

    checkpoints: dict[tuple[int, str], Any] = {
        (2, "demo-shared-recent"): str(probe_now - 50),
        (3, "demo-shared-recent"): str(probe_now - 50),
        (2, "demo-shared-ckpt"): str(last_check),
        (3, "demo-shared-ckpt"): "8400",
        (2, "boundary-before"): str(last_check),
        (2, "boundary-exact"): str(last_check),
        (2, "boundary-after"): str(last_check),
        (2, "bad-checkpoint"): b"\xff\xfe",
        (2, "pure-idle"): str(last_check),
    }
    for (biz_id, app_name), val in checkpoints.items():
        ck_key = ApmCacheHandler.get_cache_key(ApmCacheType.TRACE_DISCOVERY_CHECK, biz_id, app_name)
        fake_redis.set(ck_key, val, ex=1800)

    observed_tenant_in_uq: list[str | None] = []

    def fake_query_ref_with_status(self_uq: Any, **kwargs: Any) -> tuple[list[dict[str, Any]], bool]:
        observed_tenant_in_uq.append(get_local_tenant_id())
        assert kwargs["start_time"] == (probe_now - 3600) * 1000
        assert kwargs["end_time"] == probe_now * 1000
        assert kwargs["limit"] == 7
        assert kwargs["instant"] is True
        assert kwargs["time_alignment"] is False
        return (
            [
                {"app_name": "demo-shared-recent", "_result_": float((probe_now - 120) * 1_000_000)},
                {"app_name": "demo-shared-ckpt", "_result_": float(8_300 * 1_000_000)},
                {"app_name": "boundary-before", "_result_": float(last_check * 1_000_000 - 1)},
                {"app_name": "boundary-exact", "_result_": float(last_check * 1_000_000)},
                {"app_name": "boundary-after", "_result_": float(last_check * 1_000_000 + 1)},
                {"app_name": "bad-checkpoint", "_result_": float((probe_now - 3500) * 1_000_000)},
            ],
            True,
        )

    mocker.patch.object(tasks.UnifyQuery, "query_reference_with_status", fake_query_ref_with_status)
    mocker.patch.object(
        tasks.ESStorage.objects,
        "filter",
        return_value=SimpleNamespace(values_list=lambda *a, **kw: SimpleNamespace(get=lambda: 7)),
    )
    cleanup_spy = mocker.patch.object(tasks.TopoHandler, "cleanup_idle")
    send_handler = mocker.patch.object(tasks.handler, "apply_async", return_value=SimpleNamespace(id="child-h"))

    set_local_tenant_id("custom-tenant")
    try:
        tasks._dispatch_discovery_round(scheduled_time, scheduled_time)
        assert get_local_tenant_id() == "custom-tenant"
    finally:
        set_local_tenant_id(None)

    assert observed_tenant_in_uq == [DEFAULT_TENANT_ID]
    assert [call.kwargs["args"] for call in send_handler.call_args_list] == [
        (2, "demo-shared-recent"),
        (3, "demo-shared-recent"),
        (2, "demo-shared-ckpt"),
        (2, "boundary-exact"),
        (2, "boundary-after"),
        (2, "bad-checkpoint"),
    ]
    # 3 个确认静默应用（demo-shared-ckpt@biz3、boundary-before、pure-idle）中仅命中 6h 槽位的 pure-idle 执行清理。
    assert [call.args for call in cleanup_spy.call_args_list] == [(2, "pure-idle", 7)]

    for (biz_id, app_name), expected_val in checkpoints.items():
        ck_key = ApmCacheHandler.get_cache_key(ApmCacheType.TRACE_DISCOVERY_CHECK, biz_id, app_name)
        raw_now = fake_redis.get(ck_key)
        if isinstance(expected_val, bytes):
            assert raw_now == expected_val
        else:
            assert ApmCacheHandler.decode_redis_value(raw_now) == expected_val
        assert 0 < fake_redis.ttl(ck_key) <= 1800


def test_staggered_cleanup_slot_hits_exactly_four_times_per_24h() -> None:
    for app_id in (10, 27, 167, 1024, 9999):
        due_minute_mod = app_id % 10
        hits = sum(
            1 for round_minute in range(due_minute_mod, 24 * 60, 10) if tasks._is_idle_cleanup_due(app_id, round_minute)
        )
        assert hits == 4


@pytest.mark.parametrize(
    "network_exc",
    [
        requests.Timeout("unify-query read timed out"),
        requests.ConnectionError("unify-query connection refused"),
    ],
)
def test_network_errors_short_circuit_remaining_shared_rt_batches(
    fake_redis, mocker, settings, network_exc: Exception
) -> None:
    scheduled_time = datetime.datetime(2026, 10, 26, 17, 0, tzinfo=datetime.timezone.utc)
    old_created = scheduled_time - datetime.timedelta(hours=2)
    settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL = 2
    settings.APM_APPLICATION_QUICK_REFRESH_DELTA = 30
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
    mocker.patch.object(tasks.time, "time", return_value=scheduled_time.timestamp())
    mocker.patch.object(tasks.EbpfApplicationConfig.objects, "all").return_value.values.return_value = []
    mocker.patch.object(tasks.ApmApplication.objects, "filter").return_value.values_list.return_value = [
        (2, "rt1-demo", 10, old_created),
        (2, "rt2-demo", 20, old_created),
        (2, "rt3-demo", 30, old_created),
    ]
    mocker.patch.object(
        tasks,
        "query_shared_rts_by_app_ids",
        return_value={
            10: "apm_global.shared_trace_0001",
            20: "apm_global.shared_trace_0002",
            30: "apm_global.shared_trace_0003",
        },
    )
    uq_spy = mocker.patch.object(
        tasks.UnifyQuery,
        "query_reference_with_status",
        side_effect=network_exc,
    )
    send_handler = mocker.patch.object(tasks.handler, "apply_async", return_value=SimpleNamespace(id="fallback-h"))

    tasks._dispatch_discovery_round(scheduled_time, scheduled_time)

    # 首个共享表请求发生连接或超时异常后立即开启本轮短路，不再对后续共享表重复发起 UQ 请求。
    assert uq_spy.call_count == 1
    assert [call.kwargs["args"] for call in send_handler.call_args_list] == [
        (2, "rt1-demo"),
        (2, "rt2-demo"),
        (2, "rt3-demo"),
    ]


@pytest.mark.parametrize(
    "failure_kind",
    [
        "mget_error",
        "uq_unusable",
        "malformed_bool_record",
        "malformed_fractional_record",
        "initial_subquery_db_error",
        "recheck_db_error",
        "black_biz_cache_error",
    ],
)
def test_probe_failures_fall_back_to_direct_handler_without_cleanup(
    fake_redis, mocker, settings, failure_kind: str
) -> None:
    rt_bad = "apm_global.shared_trace_0002"
    rt_healthy = "apm_global.shared_trace_0003"
    scheduled_time = datetime.datetime(2026, 10, 26, 17, 0, tzinfo=datetime.timezone.utc)
    old_created = scheduled_time - datetime.timedelta(hours=2)
    settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL = 2
    settings.APM_APPLICATION_QUICK_REFRESH_DELTA = 30
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
    mocker.patch.object(tasks.time, "time", return_value=scheduled_time.timestamp())
    mocker.patch.object(tasks.EbpfApplicationConfig.objects, "all").return_value.values.return_value = []
    # round_minute = 29883900，(29883900 // 10) % 36 == 30，因此 app_id = 300 命中 6h 清理槽位，确保零清理断言具有真实判别力。
    mocker.patch.object(tasks.ApmApplication.objects, "filter").return_value.values_list.return_value = [
        (2, "demo-a", 300, old_created),
        (2, "demo-b", 20, old_created),
        (2, "other-rt-idle", 40, old_created),
    ]
    rt_map: dict[int, str | None] = {300: rt_bad, 20: rt_bad, 40: rt_healthy}
    mocker.patch.object(tasks, "query_shared_rts_by_app_ids", return_value=rt_map)
    uq_spy = None
    expect_second_rt_probed = False

    if failure_kind == "mget_error":
        mocker.patch.object(fake_redis, "mget", side_effect=[RuntimeError("redis unavailable"), [None]])
        uq_spy = mocker.patch.object(tasks.UnifyQuery, "query_reference_with_status", return_value=([], True))
        expect_second_rt_probed = True
    elif failure_kind == "uq_unusable":
        uq_spy = mocker.patch.object(
            tasks.UnifyQuery,
            "query_reference_with_status",
            side_effect=[([], False), ([], True)],
        )
        expect_second_rt_probed = True
    elif failure_kind == "malformed_bool_record":
        uq_spy = mocker.patch.object(
            tasks.UnifyQuery,
            "query_reference_with_status",
            side_effect=[([{"app_name": "demo-a", "_result_": True}], True), ([], True)],
        )
        expect_second_rt_probed = True
    elif failure_kind == "malformed_fractional_record":
        uq_spy = mocker.patch.object(
            tasks.UnifyQuery,
            "query_reference_with_status",
            side_effect=[([{"app_name": "demo-a", "_result_": 0.5}], True), ([], True)],
        )
        expect_second_rt_probed = True
    elif failure_kind == "initial_subquery_db_error":
        mocker.patch.object(tasks, "query_shared_rts_by_app_ids", side_effect=RuntimeError("db down"))
        uq_spy = mocker.patch.object(tasks.UnifyQuery, "query_reference_with_status")
    elif failure_kind == "recheck_db_error":
        uq_spy = mocker.patch.object(tasks.UnifyQuery, "query_reference_with_status", return_value=([], True))
        mocker.patch.object(
            tasks,
            "query_shared_rts_by_app_ids",
            side_effect=[rt_map, RuntimeError("recheck db down")],
        )
    else:
        uq_spy = mocker.patch.object(tasks.UnifyQuery, "query_reference_with_status")

        class _BrokenBlacklistSettings:
            def __getattr__(self, name: str) -> Any:
                if name == "APM_UNIFY_QUERY_BLACK_BIZ_LIST":
                    raise ConnectionError("django cache down")
                return getattr(settings, name)

        mocker.patch.object(tasks, "settings", _BrokenBlacklistSettings())

    cleanup_spy = mocker.patch.object(tasks.TopoHandler, "cleanup_idle")
    send_handler = mocker.patch.object(tasks.handler, "apply_async", return_value=SimpleNamespace(id="fallback-h"))

    set_local_tenant_id("tenant-before-probe")
    try:
        tasks._dispatch_discovery_round(scheduled_time, scheduled_time)
        assert get_local_tenant_id() == "tenant-before-probe"
    finally:
        set_local_tenant_id(None)

    cleanup_spy.assert_not_called()
    if expect_second_rt_probed:
        # 局部批次失败仅回退故障 RT，健康 RT 仍正常探活跳过静默应用（不扩大为全轮短路）。
        expected_uq_calls = 1 if failure_kind == "mget_error" else 2
        assert uq_spy is not None and uq_spy.call_count == expected_uq_calls
        assert [call.kwargs["args"] for call in send_handler.call_args_list] == [(2, "demo-a"), (2, "demo-b")]
    else:
        if failure_kind != "recheck_db_error" and uq_spy is not None:
            uq_spy.assert_not_called()
        assert [call.kwargs["args"] for call in send_handler.call_args_list] == [
            (2, "demo-a"),
            (2, "demo-b"),
            (2, "other-rt-idle"),
        ]


@pytest.mark.django_db(databases="__all__")
def test_concurrent_migration_7d_to_15d_recheck_dispatches_handler_and_preserves_10d_endpoint(
    fake_redis, mocker, settings
) -> None:
    old_rt = "apm_global.shared_trace_0001"
    new_rt = "apm_global.shared_trace_0002"
    settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL = 2
    settings.APM_APPLICATION_QUICK_REFRESH_DELTA = 30
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []

    ESStorage.objects.create(table_id=old_rt, bk_tenant_id=DEFAULT_TENANT_ID, retention=7, storage_cluster_id=1)
    ESStorage.objects.create(table_id=new_rt, bk_tenant_id=DEFAULT_TENANT_ID, retention=15, storage_cluster_id=1)

    migrated_app = ApmApplication.objects.create(
        id=9100, bk_biz_id=2, app_name="migrated-demo", app_alias="migrated-demo", description="", is_enabled=True
    )
    staying_idle_app = ApmApplication.objects.create(
        id=9110,
        bk_biz_id=2,
        app_name="staying-idle-demo",
        app_alias="staying-idle-demo",
        description="",
        is_enabled=True,
    )
    disabled_app = ApmApplication.objects.create(
        id=9120,
        bk_biz_id=2,
        app_name="disabled-in-flight",
        app_alias="disabled-in-flight",
        description="",
        is_enabled=True,
    )
    old_created = datetime.datetime(2026, 10, 20, 0, 0, tzinfo=datetime.timezone.utc)
    ApmApplication.objects.filter(pk__in=[migrated_app.pk, staying_idle_app.pk, disabled_app.pk]).update(
        create_time=old_created
    )

    migrated_ds = TraceDataSource.objects.create(
        bk_biz_id=2, app_name="migrated-demo", bk_data_id=101, result_table_id=old_rt, shared_datasource_id=1
    )
    TraceDataSource.objects.create(
        bk_biz_id=2, app_name="staying-idle-demo", bk_data_id=101, result_table_id=old_rt, shared_datasource_id=1
    )
    TraceDataSource.objects.create(
        bk_biz_id=2, app_name="disabled-in-flight", bk_data_id=101, result_table_id=old_rt, shared_datasource_id=1
    )

    ten_days_ago = datetime.datetime.now(tz=pytz.UTC) - datetime.timedelta(days=10)
    ep_migrated = Endpoint.objects.create(
        bk_biz_id=2,
        app_name="migrated-demo",
        endpoint_name="GET /survive-15d",
        service_name="service-a",
        category_id="http",
        category_kind_key="http.method",
        category_kind_value="GET",
        span_kind=2,
    )
    Endpoint.objects.filter(pk=ep_migrated.pk).update(updated_at=ten_days_ago)
    ep_staying = Endpoint.objects.create(
        bk_biz_id=2,
        app_name="staying-idle-demo",
        endpoint_name="GET /expire-7d",
        service_name="service-a",
        category_id="http",
        category_kind_key="http.method",
        category_kind_value="GET",
        span_kind=2,
    )
    Endpoint.objects.filter(pk=ep_staying.pk).update(updated_at=ten_days_ago)

    # 三个应用主键尾数均为 0，在同一分钟槽位一并进入探活；探活期间模拟迁表提交至 15 天新表及另一应用停用。
    scheduled_time = datetime.datetime(2026, 10, 26, 17, 0, tzinfo=datetime.timezone.utc)
    mocker.patch.object(tasks.time, "time", return_value=scheduled_time.timestamp())
    mocker.patch.object(tasks, "_is_idle_cleanup_due", return_value=True)

    def fake_uq_during_migration(self_uq: Any, **kwargs: Any) -> tuple[list[dict[str, Any]], bool]:
        TraceDataSource.objects.filter(pk=migrated_ds.pk).update(result_table_id=new_rt, shared_datasource_id=2)
        ApmApplication.objects.filter(pk=disabled_app.pk).update(is_enabled=False)
        return [], True

    mocker.patch.object(tasks.UnifyQuery, "query_reference_with_status", fake_uq_during_migration)
    mocker.patch.object(NodeDiscover, "clear_expired")
    send_handler = mocker.patch.object(tasks.handler, "apply_async", return_value=SimpleNamespace(id="mig-h"))

    tasks._dispatch_discovery_round(scheduled_time, scheduled_time)

    assert [call.kwargs["args"] for call in send_handler.call_args_list] == [(2, "migrated-demo")]
    assert Endpoint.objects.filter(pk=ep_migrated.pk).exists() is True
    assert Endpoint.objects.filter(pk=ep_staying.pk).exists() is False


@pytest.mark.django_db(databases="__all__")
def test_cleanup_idle_handles_six_cached_tables_including_root_endpoint_and_deletes_emptied_cache_key(
    fake_redis, mocker
) -> None:
    now_utc = datetime.datetime.now(tz=pytz.UTC)
    stale_10d = now_utc - datetime.timedelta(days=10)
    fresh_1d_ts = int((now_utc - datetime.timedelta(days=1)).timestamp())

    # 禁止 cleanup_idle 访问 DiscoverBase.application 属性，防止隐式 3x N+1 SQL 回归。
    mocker.patch.object(
        DiscoverBase,
        "application",
        new_callable=mocker.PropertyMock,
        side_effect=AssertionError("cleanup_idle must not access DiscoverBase.application"),
    )
    mocker.patch.object(NodeDiscover, "clear_expired")

    ep_alive = Endpoint.objects.create(
        bk_biz_id=2,
        app_name="demo",
        endpoint_name="GET /redis-alive",
        service_name="service-a",
        category_id="http",
        category_kind_key="http.method",
        category_kind_value="GET",
        span_kind=2,
    )
    ep_expired = Endpoint.objects.create(
        bk_biz_id=2,
        app_name="demo",
        endpoint_name="GET /expired",
        service_name="service-a",
        category_id="http",
        category_kind_key="http.method",
        category_kind_value="GET",
        span_kind=2,
    )
    Endpoint.objects.filter(pk__in=[ep_alive.pk, ep_expired.pk]).update(updated_at=stale_10d)

    root_expired = RootEndpoint.objects.create(
        bk_biz_id=2,
        app_name="demo",
        endpoint_name="GET /root-only-expired",
        service_name="service-a",
        category_id="http",
    )
    RootEndpoint.objects.filter(pk=root_expired.pk).update(updated_at=stale_10d)
    root_alive = RootEndpoint.objects.create(
        bk_biz_id=2,
        app_name="demo-root-alive",
        endpoint_name="GET /root-redis-alive",
        service_name="service-a",
        category_id="http",
    )
    RootEndpoint.objects.filter(pk=root_alive.pk).update(updated_at=stale_10d)

    rel_alive = TopoRelation.objects.create(
        bk_biz_id=2,
        app_name="demo",
        from_topo_key="service-a",
        to_topo_key="service-b",
        kind="sync",
        to_topo_key_kind="service",
        to_topo_key_category="http",
        extra_data={},
    )
    TopoRelation.objects.filter(pk=rel_alive.pk).update(updated_at=stale_10d)

    inst_alive = TopoInstance.objects.create(
        bk_biz_id=2,
        app_name="demo",
        instance_id="inst-1",
        instance_topo_kind="service",
        topo_node_key="service-a",
        sdk_name="opentelemetry",
        sdk_version="1.0.0",
        sdk_language="python",
        extra_data={},
    )
    TopoInstance.objects.filter(pk=inst_alive.pk).update(updated_at=stale_10d)

    host_alive = HostInstance.objects.create(
        bk_biz_id=2,
        app_name="demo",
        bk_cloud_id=0,
        ip="127.0.0.1",
        bk_host_id=1,
        topo_node_key="service-a",
        extra_data={},
    )
    HostInstance.objects.filter(pk=host_alive.pk).update(updated_at=stale_10d)

    assert RemoteServiceRelation.objects.filter(bk_biz_id=2, app_name="demo").count() == 0
    rsr_alive = RemoteServiceRelation.objects.create(
        bk_biz_id=2,
        app_name="demo-root-alive",
        topo_node_key="service-a",
        from_endpoint_name="GET /outbound",
        category="http",
    )
    RemoteServiceRelation.objects.filter(pk=rsr_alive.pk).update(updated_at=stale_10d)

    ep_cache_key = ApmCacheHandler.get_cache_key(EndpointDiscover._get_cache_type(), 2, "demo")
    ep_alive_ckey = EndpointDiscover.to_cache_key(
        EndpointDiscover.build_instance_data(Endpoint.objects.get(pk=ep_alive.pk))
    )
    ep_exp_ckey = EndpointDiscover.to_cache_key(
        EndpointDiscover.build_instance_data(Endpoint.objects.get(pk=ep_expired.pk))
    )
    fake_redis.set(
        ep_cache_key, json.dumps({ep_alive_ckey: fresh_1d_ts, ep_exp_ckey: int(stale_10d.timestamp())}), ex=3600
    )

    root_cache_key = ApmCacheHandler.get_cache_key(RootEndpointDiscover._get_cache_type(), 2, "demo")
    root_exp_ckey = RootEndpointDiscover.to_cache_key(
        RootEndpointDiscover.build_instance_data(RootEndpoint.objects.get(pk=root_expired.pk))
    )
    fake_redis.set(root_cache_key, json.dumps({root_exp_ckey: int(stale_10d.timestamp())}), ex=3600)

    alive_entries: list[tuple[type, type, int, str]] = [
        (RelationDiscover, TopoRelation, rel_alive.pk, "demo"),
        (InstanceDiscover, TopoInstance, inst_alive.pk, "demo"),
        (HostDiscover, HostInstance, host_alive.pk, "demo"),
        (RootEndpointDiscover, RootEndpoint, root_alive.pk, "demo-root-alive"),
        (RemoteServiceRelationDiscover, RemoteServiceRelation, rsr_alive.pk, "demo-root-alive"),
    ]
    alive_cache_expectations: list[tuple[type, int, str, str]] = []
    for disc_cls, mdl, pk, target_app in alive_entries:
        c_key = ApmCacheHandler.get_cache_key(disc_cls._get_cache_type(), 2, target_app)
        item_key = disc_cls.to_cache_key(disc_cls.build_instance_data(mdl.objects.get(pk=pk)))
        fake_redis.set(c_key, json.dumps({item_key: fresh_1d_ts}), ex=100)
        alive_cache_expectations.append((mdl, pk, c_key, item_key))

    rsr_empty_cache_key = ApmCacheHandler.get_cache_key(RemoteServiceRelationDiscover._get_cache_type(), 2, "demo")
    get_spy = mocker.spy(fake_redis, "get")
    expire_spy = mocker.spy(fake_redis, "expire")

    TopoHandler.cleanup_idle(2, "demo", retention_days=7)
    TopoHandler.cleanup_idle(2, "demo-root-alive", retention_days=7)

    assert Endpoint.objects.filter(pk=ep_alive.pk).exists() is True
    assert Endpoint.objects.filter(pk=ep_expired.pk).exists() is False
    assert json.loads(fake_redis.get(ep_cache_key)) == {ep_alive_ckey: fresh_1d_ts}

    assert RootEndpoint.objects.filter(pk=root_expired.pk).exists() is False
    assert fake_redis.exists(root_cache_key) == 0
    assert fake_redis.exists(rsr_empty_cache_key) == 0

    read_keys = {call.args[0] for call in get_spy.call_args_list}
    expired_keys = {call.args[0] for call in expire_spy.call_args_list}
    assert rsr_empty_cache_key not in read_keys
    assert rsr_empty_cache_key not in expired_keys

    for mdl, pk, c_key, item_key in alive_cache_expectations:
        assert mdl.objects.filter(pk=pk).exists() is True
        assert json.loads(fake_redis.get(c_key)) == {item_key: fresh_1d_ts}
        assert fake_redis.ttl(c_key) > 86400
        assert c_key in expired_keys


@pytest.mark.django_db(databases="__all__")
def test_clear_if_overflow_only_evicts_current_application_records(settings) -> None:
    settings.USE_TZ = False
    other_node = TopoNode.objects.create(
        bk_biz_id=2,
        app_name="collector",
        topo_key="service-oldest-other-app",
        extra_data={"category": "http", "kind": "service"},
        source=["trace"],
    )
    TopoNode.objects.filter(pk=other_node.pk).update(updated_at=datetime.datetime(2020, 1, 1, 0, 0, 0))

    own_nodes = [
        TopoNode.objects.create(
            bk_biz_id=2,
            app_name="gateway",
            topo_key=f"service-{idx}",
            extra_data={"category": "http", "kind": "service"},
            source=["log"],
        )
        for idx in range(3)
    ]
    for idx, node in enumerate(own_nodes):
        TopoNode.objects.filter(pk=node.pk).update(updated_at=datetime.datetime(2026, 1, idx + 1, 0, 0, 0))

    discoverer = NodeDiscover(2, "gateway", rule_instances=[])
    discoverer.MAX_COUNT = 2
    discoverer.clear_if_overflow()

    assert TopoNode.objects.filter(pk=other_node.pk).exists() is True
    remaining_keys = set(TopoNode.objects.filter(bk_biz_id=2, app_name="gateway").values_list("topo_key", flat=True))
    assert remaining_keys == {"service-1", "service-2"}


def test_idle_cleanup_isolates_locked_migrated_or_failing_application(fake_redis, mocker, settings, caplog) -> None:
    rt_id = "apm_global.shared_trace_0002"
    mocker.patch.object(
        tasks.ESStorage.objects,
        "filter",
        return_value=SimpleNamespace(values_list=lambda *a, **kw: SimpleNamespace(get=lambda: 7)),
    )
    mocker.patch.object(
        tasks,
        "query_shared_rts_by_app_ids",
        side_effect=lambda ids: {app_id: ("apm_global.shared_trace_0001" if app_id == 4 else rt_id) for app_id in ids},
    )
    locked_key = f"apm.tasks.topo.discover.app.{settings.PLATFORM}.{settings.ENVIRONMENT}.2.locked-demo.lock"
    held_lock = fake_redis.lock(locked_key, timeout=60, thread_local=False)
    assert held_lock.acquire(blocking=False) is True

    cleaned_apps: list[str] = []

    def fake_cleanup(
        bk_biz_id: int,
        app_name: str,
        retention_days: int,
        check_lease: Any = None,
    ) -> None:
        assert callable(check_lease)
        if app_name == "failing-demo":
            raise RuntimeError("transient mysql timeout")
        cleaned_apps.append(app_name)

    mocker.patch.object(tasks.TopoHandler, "cleanup_idle", side_effect=fake_cleanup)

    try:
        with caplog.at_level(logging.INFO, logger="apm"):
            tasks._cleanup_idle_shared_apps(
                {
                    rt_id: [
                        (1, 2, "locked-demo"),
                        (2, 2, "failing-demo"),
                        (3, 2, "healthy-demo"),
                        (4, 2, "migrated-before-lock-demo"),
                    ]
                },
                round_minute=280000,
            )
    finally:
        held_lock.release()

    assert cleaned_apps == ["healthy-demo"]
    assert "reason=app_lock_held" in caplog.text
    assert "event=idle_cleanup_failed" in caplog.text


@pytest.mark.django_db(databases="__all__")
def test_cleanup_idle_aborts_pending_writes_when_lease_lost(fake_redis, mocker, settings) -> None:
    """验证去重、缓存表过期清理与 TopoNode 超量淘汰在选完待删主键后若失租，均在写库/写缓存前中止。"""
    settings.USE_TZ = True
    mocker.patch.object(NodeDiscover, "clear_expired")
    stale_dt = datetime.datetime.now(tz=pytz.UTC) - datetime.timedelta(days=10)
    lease_state = {"lost": False}

    def check_lease() -> None:
        if lease_state["lost"]:
            raise CronLeaseLost("app lock lease lost before write")

    # 1. 缓存表过期删除（紧邻 delete_queryset.delete 前）：cleanup_started 日志后失租不删库不删键，持租重跑正常清理。
    ep_stale = Endpoint.objects.create(
        bk_biz_id=2,
        app_name="lease-exp-app",
        endpoint_name="GET /expired",
        service_name="svc-a",
        category_id="http",
        category_kind_key="http.method",
        category_kind_value="GET",
        span_kind=2,
    )
    Endpoint.objects.filter(pk=ep_stale.pk).update(updated_at=stale_dt)
    ep_cache_key = ApmCacheHandler.get_cache_key(EndpointDiscover._get_cache_type(), 2, "lease-exp-app")
    ep_item_key = EndpointDiscover.to_cache_key(
        EndpointDiscover.build_instance_data(Endpoint.objects.get(pk=ep_stale.pk))
    )
    fake_redis.set(ep_cache_key, json.dumps({ep_item_key: int(stale_dt.timestamp())}), ex=3600)

    orig_log = logging.Logger.log

    def lose_on_cleanup_log(self_logger, level, msg, *args, **kwargs):
        orig_log(self_logger, level, msg, *args, **kwargs)
        if "event=cleanup_started" in str(msg):
            lease_state["lost"] = True

    log_patch = mocker.patch.object(logging.Logger, "log", autospec=True, side_effect=lose_on_cleanup_log)
    with pytest.raises(CronLeaseLost):
        TopoHandler.cleanup_idle(2, "lease-exp-app", retention_days=7, check_lease=check_lease)
    assert Endpoint.objects.filter(pk=ep_stale.pk).exists() is True
    assert fake_redis.exists(ep_cache_key) == 1

    mocker.stop(log_patch)
    lease_state["lost"] = False
    TopoHandler.cleanup_idle(2, "lease-exp-app", retention_days=7, check_lease=check_lease)
    assert Endpoint.objects.filter(pk=ep_stale.pk).exists() is False
    assert fake_redis.exists(ep_cache_key) == 0

    # 2. 缓存表 get_remain_data 去重删除：分组收集完重复主键后失租，保留两条记录。
    for _ in range(2):
        Endpoint.objects.create(
            bk_biz_id=2,
            app_name="lease-dup-app",
            endpoint_name="GET /dup",
            service_name="svc-dup",
            category_id="http",
            category_kind_key="http.method",
            category_kind_value="GET",
            span_kind=2,
        )
    orig_to_found_key = EndpointDiscover._to_found_key
    seen = 0

    def lose_after_second_dup(instance_data):
        nonlocal seen
        seen += 1
        if seen == 2:
            lease_state["lost"] = True
        return orig_to_found_key(instance_data)

    mocker.patch.object(EndpointDiscover, "_to_found_key", side_effect=lose_after_second_dup)
    with pytest.raises(CronLeaseLost):
        EndpointDiscover(2, "lease-dup-app", rule_instances=[], check_lease=check_lease).cleanup_idle(retention_days=7)
    assert Endpoint.objects.filter(bk_biz_id=2, app_name="lease-dup-app").count() == 2

    # 3. TopoNode 超量淘汰：SELECT pk 物化完成后失租，保留两条节点。
    lease_state["lost"] = False
    for idx, key in enumerate(("svc-old", "svc-new"), start=1):
        node = TopoNode.objects.create(
            bk_biz_id=2,
            app_name="lease-node-app",
            topo_key=key,
            extra_data={"category": "http", "kind": "service"},
            source=["log"],
        )
        TopoNode.objects.filter(pk=node.pk).update(
            updated_at=datetime.datetime(2026, 12, idx, 0, 0, 0, tzinfo=pytz.UTC)
        )
    mocker.patch.object(NodeDiscover, "MAX_COUNT", 1)
    orig_fetch_all = TopoNode.objects.get_queryset().__class__._fetch_all

    def lose_on_node_pk_fetch(qs) -> None:
        had_cache = qs._result_cache is not None
        orig_fetch_all(qs)
        if not had_cache and qs.model is TopoNode and qs._fields == ("pk",):
            lease_state["lost"] = True

    mocker.patch.object(
        TopoNode.objects.get_queryset().__class__, "_fetch_all", autospec=True, side_effect=lose_on_node_pk_fetch
    )
    with pytest.raises(CronLeaseLost):
        NodeDiscover(2, "lease-node-app", rule_instances=[], check_lease=check_lease).clear_if_overflow()
    assert TopoNode.objects.filter(bk_biz_id=2, app_name="lease-node-app").count() == 2

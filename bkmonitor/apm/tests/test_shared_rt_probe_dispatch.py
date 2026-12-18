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

import fakeredis
import pytest
import pytz
import requests
from celery.exceptions import Retry
from django.db import connections
from redis.lock import Lock

from alarm_backends.service.scheduler.tasks import cron
from apm.constants import ApmCacheType
from apm.core.discover.base import TopoHandler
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
from metadata.models import ESStorage


@pytest.fixture
def fake_redis(mocker):
    client = fakeredis.FakeRedis()
    mocker.patch.object(ApmCacheHandler, "get_redis_client", return_value=client)

    def release(lock, token):
        assert lock.redis.get(lock.name) == token
        lock.redis.delete(lock.name)

    mocker.patch.object(Lock, "do_release", release)
    return client


def _make_uq_reference_response(rows, *, is_partial=False, status=None):
    return {
        "is_partial": is_partial,
        "status": status,
        "series": [
            {
                "name": "_result0",
                "columns": ["_time", "_value"],
                "types": ["float", "float"],
                "group_keys": ["app_name"],
                "group_values": [app_name],
                "values": [[1797395377000, value]],
            }
            for app_name, value in rows
        ],
    }


def test_shared_rt_probe_batches_and_retry_resilience(fake_redis, mocker, settings):
    now = datetime.datetime(2026, 10, 26, 17, 0, tzinfo=datetime.timezone.utc)
    old_created = now - datetime.timedelta(hours=2)
    settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL = 0
    settings.APM_APPLICATION_QUICK_REFRESH_DELTA = 30
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = [9]
    mocker.patch.object(tasks.timezone, "now", return_value=now)
    mocker.patch.object(tasks.time, "time", return_value=now.timestamp())
    mocker.patch.object(tasks.EbpfApplicationConfig.objects, "all").return_value.values.return_value = []
    mocker.patch.object(cron.metrics, "report_all")

    shared_apps = [(2, f"demo-{idx:03d}", 1000 + idx * 10, old_created) for idx in range(155)]
    extra_apps = [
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

    probe_batches = []
    active_end_us = (int(now.timestamp()) - 30) * 1_000_000

    def fake_probe(rt_id, candidate_names, probe_now):
        probe_batches.append(len(candidate_names))
        if "demo-000" in candidate_names:
            return {"demo-000": active_end_us, "demo-001": active_end_us}
        return {"demo-154": active_end_us}

    mocker.patch.object(tasks, "_probe_shared_rt_latest_end_us", side_effect=fake_probe)

    failed_once = False

    def fake_apply_async(*, args, headers):
        nonlocal failed_once
        if args == (2, "demo-001") and not failed_once:
            failed_once = True
            raise RuntimeError("broker transient failure")
        return SimpleNamespace(id=f"task-{args[1]}")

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
    assert sent_ids == {20, 30, 50, 1000, 2540}
    assert cleanup_spy.call_count == 0

    def fake_probe_on_retry(rt_id, candidate_names, probe_now):
        assert "demo-000" not in candidate_names
        assert "demo-154" not in candidate_names
        return {name: active_end_us for name in ("demo-001", "demo-002") if name in candidate_names}

    before_retry_calls = send_handler.call_count
    mocker.patch.object(tasks, "_probe_shared_rt_latest_end_us", side_effect=fake_probe_on_retry)
    retry_exc.value.sig.apply(throw=True)
    assert [call.kwargs["args"] for call in send_handler.call_args_list[before_retry_calls:]] == [
        (2, "demo-001"),
        (2, "demo-002"),
    ]
    final_sent_ids: set[int] = {int(v) for v in fake_redis.smembers(sent_key)}
    assert final_sent_ids == {20, 30, 50, 1000, 1010, 1020, 2540}
    assert cleanup_spy.call_count == 1
    cleanup_due_by_rt: dict[str, list[tuple[int, str, int]]] = cleanup_spy.call_args.args[0]
    cleaned_ids: list[int] = [app_id for _, _, app_id in cleanup_due_by_rt["apm_global.shared_trace_0002"]]
    assert 1020 not in cleaned_ids
    assert cleaned_ids == [1380, 1740, 2100, 2460]


@pytest.mark.django_db(databases="__all__")
def test_query_shared_rts_picks_lowest_pk_datasource(settings):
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


def test_probe_window_threshold_and_readonly_checkpoint(fake_redis, mocker, settings):
    rt_id = "apm_global.shared_trace_0002"
    mapped_rt_id = "apm_global.mapped_shared_trace_0002"
    probe_now = 10_020
    last_check = 8_200
    scheduled_time = datetime.datetime.fromtimestamp(probe_now, tz=datetime.timezone.utc).replace(
        second=0, microsecond=0
    )
    old_created = scheduled_time - datetime.timedelta(hours=2)
    settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL = 2
    settings.APM_APPLICATION_QUICK_REFRESH_DELTA = 30
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
    settings.UNIFY_QUERY_TABLE_MAPPING_CONFIG = {rt_id: mapped_rt_id}
    mocker.patch.object(tasks.time, "time", return_value=float(probe_now) + 0.4)
    mocker.patch.object(tasks.EbpfApplicationConfig.objects, "all").return_value.values.return_value = []

    due_apps = [
        (2, "demo-shared-recent", 17, old_created),
        (3, "demo-shared-recent", 27, old_created),
        (2, "demo-shared-ckpt", 37, old_created),
        (3, "demo-shared-ckpt", 47, old_created),
        (2, "boundary-before", 57, old_created),
        (2, "boundary-exact", 67, old_created),
        (2, "boundary-after", 77, old_created),
        (2, "missing-checkpoint", 87, old_created),
        (2, "clock-rollback", 97, old_created),
        (2, "pure-idle", 167, old_created),
    ]
    mocker.patch.object(tasks.ApmApplication.objects, "filter").return_value.values_list.return_value = due_apps
    mocker.patch.object(
        tasks,
        "query_shared_rts_by_app_ids",
        return_value={app_id: rt_id for _, _, app_id, _ in due_apps},
    )

    checkpoints = {
        (2, "demo-shared-recent"): str(probe_now - 50),
        (3, "demo-shared-recent"): str(probe_now - 50),
        (2, "demo-shared-ckpt"): str(last_check),
        (3, "demo-shared-ckpt"): "8400",
        (2, "boundary-before"): str(last_check),
        (2, "boundary-exact"): str(last_check),
        (2, "boundary-after"): str(last_check),
        (2, "clock-rollback"): str(probe_now + 60),
        (2, "pure-idle"): str(last_check),
    }
    for (biz_id, app_name), val in checkpoints.items():
        ck_key = ApmCacheHandler.get_cache_key(ApmCacheType.TRACE_DISCOVERY_CHECK, biz_id, app_name)
        fake_redis.set(ck_key, val, ex=1800)

    observed_tenant_in_uq = []

    def fake_api_query_reference(**params):
        observed_tenant_in_uq.append(get_local_tenant_id())
        assert params["space_uid"] is None
        assert params["start_time"] == str(probe_now - 3600)
        assert params["end_time"] == str(probe_now)
        assert params["instant"] is True
        assert params["step"] == "1m"
        assert len(params["query_list"]) == 1
        query_item = params["query_list"][0]
        assert query_item["table_id"] == mapped_rt_id
        assert query_item["field_name"] == "end_time"
        assert query_item["time_field"] == "end_time"
        assert query_item["dimensions"] == ["app_name"]
        assert query_item["function"] == [{"method": "max", "dimensions": ["app_name"]}]
        assert query_item["time_aggregation"] == {}
        assert query_item["conditions"] == {
            "field_list": [
                {
                    "field_name": "app_name",
                    "value": [
                        "demo-shared-recent",
                        "demo-shared-ckpt",
                        "boundary-before",
                        "boundary-exact",
                        "boundary-after",
                        "missing-checkpoint",
                        "clock-rollback",
                        "pure-idle",
                    ],
                    "op": "eq",
                }
            ],
            "condition_list": [],
        }
        assert query_item["limit"] == 8
        assert query_item["from"] == 0
        return _make_uq_reference_response(
            [
                ("demo-shared-recent", float((probe_now - 120) * 1_000_000)),
                ("demo-shared-ckpt", float(8_300 * 1_000_000)),
                ("boundary-before", float(last_check * 1_000_000 - 1)),
                ("boundary-exact", float(last_check * 1_000_000)),
                ("boundary-after", float(last_check * 1_000_000 + 1)),
                ("missing-checkpoint", float((probe_now - 3500) * 1_000_000)),
                ("clock-rollback", float((probe_now - 3500) * 1_000_000)),
            ],
            status={"code": "NON_FATAL_MAPPING_HINT", "message": "ok"},
        )

    mocker.patch.object(
        tasks.api.unify_query,
        "query_reference",
        side_effect=fake_api_query_reference,
    )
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
        (2, "missing-checkpoint"),
        (2, "clock-rollback"),
    ]
    assert [call.args for call in cleanup_spy.call_args_list] == [(2, "pure-idle", 7)]
    missing_ck_key = ApmCacheHandler.get_cache_key(ApmCacheType.TRACE_DISCOVERY_CHECK, 2, "missing-checkpoint")
    assert fake_redis.exists(missing_ck_key) == 0

    for (biz_id, app_name), expected_val in checkpoints.items():
        ck_key = ApmCacheHandler.get_cache_key(ApmCacheType.TRACE_DISCOVERY_CHECK, biz_id, app_name)
        assert ApmCacheHandler.decode_redis_value(fake_redis.get(ck_key)) == expected_val
        assert 0 < fake_redis.ttl(ck_key) <= 1800


def test_staggered_cleanup_slot_hits_four_times_per_day(fake_redis, mocker, settings):
    base_time = datetime.datetime(2026, 10, 26, 0, 0, tzinfo=datetime.timezone.utc)
    old_created = base_time - datetime.timedelta(days=1)
    settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL = 2
    settings.APM_APPLICATION_QUICK_REFRESH_DELTA = 30
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
    app_ids = (10, 27, 167, 1024, 9999)
    rt_id = "apm_global.shared_trace_0002"
    mocker.patch.object(tasks.EbpfApplicationConfig.objects, "all").return_value.values.return_value = []
    mocker.patch.object(tasks.ApmApplication.objects, "filter").return_value.values_list.return_value = [
        (2, f"demo-{app_id}", app_id, old_created) for app_id in app_ids
    ]
    mocker.patch.object(
        tasks,
        "query_shared_rts_by_app_ids",
        side_effect=lambda ids: {app_id: rt_id for app_id in ids},
    )
    mocker.patch.object(tasks, "_probe_shared_rt_latest_end_us", return_value={})
    cleanup_hits = {app_id: 0 for app_id in app_ids}

    def record_cleanup(cleanups_by_rt, *, round_minute, redis_client):
        for _, _, app_id in cleanups_by_rt[rt_id]:
            cleanup_hits[app_id] += 1

    mocker.patch.object(tasks, "_cleanup_idle_shared_apps", side_effect=record_cleanup)

    for minute_offset in range(24 * 60):
        tick = base_time + datetime.timedelta(minutes=minute_offset)
        tasks._dispatch_discovery_round(tick, tick)

    assert cleanup_hits == {app_id: 4 for app_id in app_ids}


@pytest.mark.parametrize(
    "network_exc",
    [
        requests.Timeout("unify-query read timed out"),
        requests.ConnectionError("unify-query connection refused"),
    ],
)
def test_network_errors_short_circuit_remaining_batches(fake_redis, mocker, settings, network_exc):
    scheduled_time = datetime.datetime(2026, 10, 26, 17, 0, tzinfo=datetime.timezone.utc)
    old_created = scheduled_time - datetime.timedelta(hours=2)
    settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL = 2
    settings.APM_APPLICATION_QUICK_REFRESH_DELTA = 30
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
    settings.UNIFY_QUERY_TABLE_MAPPING_CONFIG = {}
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
        tasks.api.unify_query,
        "query_reference",
        side_effect=network_exc,
    )
    send_handler = mocker.patch.object(tasks.handler, "apply_async", return_value=SimpleNamespace(id="fallback-h"))

    tasks._dispatch_discovery_round(scheduled_time, scheduled_time)

    assert uq_spy.call_count == 1
    assert [call.kwargs["args"] for call in send_handler.call_args_list] == [
        (2, "rt1-demo"),
        (2, "rt2-demo"),
        (2, "rt3-demo"),
    ]


@pytest.mark.parametrize(
    "bad_probe_effect",
    [
        _make_uq_reference_response([], is_partial=True),
        _make_uq_reference_response([], status={"code": "QUERY_TS_PARTIAL", "message": "one shard failed"}),
        RuntimeError("unify-query http 500"),
        "mget_error",
    ],
)
def test_partial_or_failed_probe_falls_back_single_batch(fake_redis, mocker, settings, bad_probe_effect):
    rt_bad = "apm_global.shared_trace_0002"
    rt_healthy = "apm_global.shared_trace_0003"
    scheduled_time = datetime.datetime(2026, 10, 26, 17, 0, tzinfo=datetime.timezone.utc)
    old_created = scheduled_time - datetime.timedelta(hours=2)
    settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL = 2
    settings.APM_APPLICATION_QUICK_REFRESH_DELTA = 30
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
    settings.UNIFY_QUERY_TABLE_MAPPING_CONFIG = {}
    mocker.patch.object(tasks.time, "time", return_value=scheduled_time.timestamp())
    mocker.patch.object(tasks.EbpfApplicationConfig.objects, "all").return_value.values.return_value = []
    # round_minute = 29883900，(29883900 // 10) % 36 == 30，令 300 与 660 均命中 6 h 清理槽位并提供有效保留期正控。
    mocker.patch.object(tasks.ApmApplication.objects, "filter").return_value.values_list.return_value = [
        (2, "demo-a", 300, old_created),
        (2, "demo-b", 20, old_created),
        (2, "other-rt-idle", 660, old_created),
    ]
    mocker.patch.object(
        tasks,
        "query_shared_rts_by_app_ids",
        return_value={300: rt_bad, 20: rt_bad, 660: rt_healthy},
    )
    mocker.patch.object(
        tasks.ESStorage.objects,
        "filter",
        return_value=SimpleNamespace(values_list=lambda *a, **kw: SimpleNamespace(get=lambda: 7)),
    )
    healthy_empty = {"result_table_id": [], "series": []}
    if bad_probe_effect == "mget_error":
        mocker.patch.object(fake_redis, "mget", side_effect=[RuntimeError("redis unavailable"), [None]])
        uq_spy = mocker.patch.object(tasks.api.unify_query, "query_reference", return_value=healthy_empty)
    else:
        uq_spy = mocker.patch.object(
            tasks.api.unify_query,
            "query_reference",
            side_effect=[bad_probe_effect, healthy_empty],
        )
    cleanup_spy = mocker.patch.object(tasks.TopoHandler, "cleanup_idle")
    send_handler = mocker.patch.object(tasks.handler, "apply_async", return_value=SimpleNamespace(id="fallback-h"))

    set_local_tenant_id("tenant-before-probe")
    try:
        tasks._dispatch_discovery_round(scheduled_time, scheduled_time)
        assert get_local_tenant_id() == "tenant-before-probe"
    finally:
        set_local_tenant_id(None)

    assert uq_spy.call_count == (1 if bad_probe_effect == "mget_error" else 2)
    assert [call.args for call in cleanup_spy.call_args_list] == [(2, "other-rt-idle", 7)]
    assert [call.kwargs["args"] for call in send_handler.call_args_list] == [(2, "demo-a"), (2, "demo-b")]


def test_wildcard_blacklist_dispatches_all_without_probing(fake_redis, mocker, settings):
    scheduled_time = datetime.datetime(2026, 10, 26, 17, 0, tzinfo=datetime.timezone.utc)
    old_created = scheduled_time - datetime.timedelta(hours=2)
    settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL = 2
    settings.APM_APPLICATION_QUICK_REFRESH_DELTA = 30
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = ["*"]
    mocker.patch.object(tasks.EbpfApplicationConfig.objects, "all").return_value.values.return_value = []
    mocker.patch.object(tasks.ApmApplication.objects, "filter").return_value.values_list.return_value = [
        (2, "shared-a", 10, old_created),
        (3, "shared-b", 20, old_created),
    ]
    query_rt_spy = mocker.patch.object(tasks, "query_shared_rts_by_app_ids")
    uq_spy = mocker.patch.object(tasks.api.unify_query, "query_reference")
    send_handler = mocker.patch.object(tasks.handler, "apply_async", return_value=SimpleNamespace(id="direct-h"))

    tasks._dispatch_discovery_round(scheduled_time, scheduled_time)

    query_rt_spy.assert_not_called()
    uq_spy.assert_not_called()
    assert [call.kwargs["args"] for call in send_handler.call_args_list] == [(2, "shared-a"), (3, "shared-b")]


@pytest.mark.django_db(databases="__all__")
def test_cleanup_idle_evicts_expired_and_maintains_cache(fake_redis, mocker):
    now_utc = datetime.datetime.now(tz=pytz.UTC)
    stale_10d = now_utc - datetime.timedelta(days=10)
    fresh_1d_ts = int((now_utc - datetime.timedelta(days=1)).timestamp())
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
        endpoint_name="GET /root:expired",
        service_name="service-a",
        category_id="http",
    )
    # 与 root_expired 生成相同的冒号拼接缓存键，覆盖全量淘汰下的键碰撞与孤立缓存清理边界。
    root_expired_collision = RootEndpoint.objects.create(
        bk_biz_id=2,
        app_name="demo",
        endpoint_name="GET /root",
        service_name="expired:service-a",
        category_id="http",
    )
    RootEndpoint.objects.filter(pk__in=[root_expired.pk, root_expired_collision.pk]).update(updated_at=stale_10d)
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
        ep_cache_key,
        json.dumps(
            {
                ep_alive_ckey: fresh_1d_ts,
                ep_exp_ckey: int(stale_10d.timestamp()),
                "GET /orphan:service-b:http:http.method:GET:2": fresh_1d_ts,
            }
        ),
        ex=3600,
    )

    root_cache_key = ApmCacheHandler.get_cache_key(RootEndpointDiscover._get_cache_type(), 2, "demo")
    root_exp_ckey = RootEndpointDiscover.to_cache_key(
        RootEndpointDiscover.build_instance_data(RootEndpoint.objects.get(pk=root_expired.pk))
    )
    fake_redis.set(
        root_cache_key,
        json.dumps(
            {
                root_exp_ckey: int(stale_10d.timestamp()),
                "GET /orphan:service-b:http": fresh_1d_ts,
            }
        ),
        ex=3600,
    )

    alive_entries = [
        (RelationDiscover, TopoRelation, rel_alive.pk, "demo"),
        (InstanceDiscover, TopoInstance, inst_alive.pk, "demo"),
        (HostDiscover, HostInstance, host_alive.pk, "demo"),
        (RootEndpointDiscover, RootEndpoint, root_alive.pk, "demo-root-alive"),
        (RemoteServiceRelationDiscover, RemoteServiceRelation, rsr_alive.pk, "demo-root-alive"),
    ]
    alive_cache_expectations = []
    for disc_cls, mdl, pk, target_app in alive_entries:
        c_key = ApmCacheHandler.get_cache_key(disc_cls._get_cache_type(), 2, target_app)
        item_key = disc_cls.to_cache_key(disc_cls.build_instance_data(mdl.objects.get(pk=pk)))
        fake_redis.set(c_key, json.dumps({item_key: fresh_1d_ts}), ex=100)
        alive_cache_expectations.append((mdl, pk, c_key, item_key))

    rsr_empty_cache_key = ApmCacheHandler.get_cache_key(RemoteServiceRelationDiscover._get_cache_type(), 2, "demo")
    get_spy = mocker.spy(fake_redis, "get")
    expire_spy = mocker.spy(fake_redis, "expire")

    executed_sqls = []

    def record_sql(execute, sql, params, many, context):
        executed_sqls.append(sql)
        return execute(sql, params, many, context)

    with connections[ApmApplication.objects.db].execute_wrapper(record_sql):
        TopoHandler.cleanup_idle(2, "demo", retention_days=7)
        TopoHandler.cleanup_idle(2, "demo-root-alive", retention_days=7)

    forbidden_tables = (
        ApmApplication._meta.db_table,
        TraceDataSource._meta.db_table,
        "apm_apmtopodiscoverrule",
    )
    assert not any(table in sql for sql in executed_sqls for table in forbidden_tables)

    assert Endpoint.objects.filter(pk=ep_alive.pk).exists() is True
    assert Endpoint.objects.filter(pk=ep_expired.pk).exists() is False
    assert json.loads(fake_redis.get(ep_cache_key)) == {ep_alive_ckey: fresh_1d_ts}

    assert RootEndpoint.objects.filter(pk__in=[root_expired.pk, root_expired_collision.pk]).exists() is False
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
def test_clear_if_overflow_scopes_to_current_application(settings):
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

    discoverer = NodeDiscover(2, "gateway")
    discoverer.MAX_COUNT = 2
    discoverer.clear_if_overflow()

    assert TopoNode.objects.filter(pk=other_node.pk).exists() is True
    remaining_keys = set(TopoNode.objects.filter(bk_biz_id=2, app_name="gateway").values_list("topo_key", flat=True))
    assert remaining_keys == {"service-1", "service-2"}


def test_idle_cleanup_isolates_locked_or_failing_app(fake_redis, mocker, settings, caplog):
    rt_id = "apm_global.shared_trace_0002"
    missing_rt = "apm_global.shared_trace_missing"

    def fake_es_filter(*, table_id, bk_tenant_id):
        if table_id == missing_rt:
            raise ESStorage.DoesNotExist("missing storage")
        return SimpleNamespace(values_list=lambda *a, **kw: SimpleNamespace(get=lambda: 7))

    mocker.patch.object(tasks.ESStorage.objects, "filter", side_effect=fake_es_filter)
    locked_key = f"apm.tasks.topo.discover.app.{settings.PLATFORM}.{settings.ENVIRONMENT}.2.locked-demo.lock"
    held_lock = fake_redis.lock(locked_key, timeout=60, thread_local=False)
    assert held_lock.acquire(blocking=False) is True

    cleaned_apps: list[tuple[int, str, int]] = []

    def fake_cleanup(bk_biz_id: int, app_name: str, retention_days: int) -> None:
        if app_name == "failing-demo":
            raise RuntimeError("transient mysql timeout")
        cleaned_apps.append((bk_biz_id, app_name, retention_days))

    mocker.patch.object(tasks.TopoHandler, "cleanup_idle", side_effect=fake_cleanup)

    try:
        with caplog.at_level(logging.INFO, logger="apm"):
            tasks._cleanup_idle_shared_apps(
                {
                    missing_rt: [(2, "missing-rt-demo", 9)],
                    rt_id: [
                        (2, "locked-demo", 1),
                        (2, "failing-demo", 2),
                        (2, "healthy-demo", 3),
                    ],
                },
                round_minute=280000,
                redis_client=fake_redis,
            )
    finally:
        held_lock.release()

    assert cleaned_apps == [(2, "healthy-demo", 7)]
    assert "event=probe_retention_failed" in caplog.text
    assert "reason=app_lock_held" in caplog.text
    assert "event=idle_cleanup_failed" in caplog.text

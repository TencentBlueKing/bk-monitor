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
from types import SimpleNamespace

import fakeredis
import pytest
from redis.lock import Lock

from apm.constants import ApmCacheType
from apm.core.handlers.apm_cache_handler import ApmCacheHandler
from apm.models import ApmApplication, TraceDataSource
from apm.task import tasks
from bkmonitor.data_source.unify_query.query import UnifyQuery
from bkmonitor.utils.tenant import get_local_tenant_id, set_local_tenant_id
from constants.common import DEFAULT_TENANT_ID
from core.drf_resource import api


@pytest.fixture
def fake_redis(mocker):
    client = fakeredis.FakeRedis()
    mocker.patch.object(ApmCacheHandler, "get_redis_client", return_value=client)

    def release(lock, token):
        assert lock.redis.get(lock.name) == token
        lock.redis.delete(lock.name)

    mocker.patch.object(Lock, "do_release", release)
    return client


def _make_uq_reference_response(rows):
    return {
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
        ]
    }


@pytest.mark.django_db(databases="__all__")
def test_query_shared_rts_picks_lowest_pk_datasource():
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

    result = tasks.query_shared_rts_by_app_ids([app_shared.id, app_dup.id, app_empty_rt.id, app_no_ds.id])

    assert result == {app_shared.id: "apm_global.shared_trace_0002"}


def test_probe_window_threshold_cross_biz_and_readonly_checkpoint(fake_redis, mocker, settings):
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
    mocker.patch.object(UnifyQuery, "get_observe_labels", return_value={})
    mocker.patch("bkmonitor.data_source.unify_query.query.metrics")

    due_apps = [
        (2, "exclusive-demo", 7, old_created),
        (2, "demo-shared-recent", 17, old_created),
        (3, "demo-shared-recent", 27, old_created),
        (2, "demo-shared-ckpt", 37, old_created),
        (3, "demo-shared-ckpt", 47, old_created),
        (2, "boundary-before", 57, old_created),
        (2, "boundary-exact", 67, old_created),
        (2, "boundary-after", 77, old_created),
        (2, "missing-checkpoint", 87, old_created),
        (2, "pure-idle", 97, old_created),
    ]
    mocker.patch.object(tasks.ApmApplication.objects, "filter").return_value.values_list.return_value = due_apps
    rt_map = {app_id: rt_id for _, _, app_id, _ in due_apps if app_id != 7}
    mocker.patch.object(tasks, "query_shared_rts_by_app_ids", return_value=rt_map)

    checkpoints = {
        (2, "demo-shared-recent"): str(probe_now - 50),
        (3, "demo-shared-recent"): str(probe_now - 50),
        (2, "demo-shared-ckpt"): str(last_check),
        (3, "demo-shared-ckpt"): "8400",
        (2, "boundary-before"): str(last_check),
        (2, "boundary-exact"): str(last_check),
        (2, "boundary-after"): str(last_check),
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
        query_item = params["query_list"][0]
        assert query_item["table_id"] == mapped_rt_id
        assert query_item["function"] == [{"method": "max", "dimensions": ["app_name"]}]
        assert query_item["conditions"]["field_list"][0]["value"] == [
            "demo-shared-recent",
            "demo-shared-ckpt",
            "boundary-before",
            "boundary-exact",
            "boundary-after",
            "missing-checkpoint",
            "pure-idle",
        ]
        assert query_item["limit"] == 7
        return _make_uq_reference_response(
            [
                ("demo-shared-recent", float((probe_now - 120) * 1_000_000)),
                ("demo-shared-ckpt", float(8_300 * 1_000_000)),
                ("boundary-before", float(last_check * 1_000_000 - 1)),
                ("boundary-exact", float(last_check * 1_000_000)),
                ("boundary-after", float(last_check * 1_000_000 + 1)),
                ("missing-checkpoint", float((probe_now - 3500) * 1_000_000)),
            ]
        )

    mocker.patch.object(api.unify_query, "query_reference", side_effect=fake_api_query_reference)
    send_handler = mocker.patch.object(tasks.handler, "apply_async", return_value=SimpleNamespace(id="child-h"))

    set_local_tenant_id("custom-tenant")
    try:
        tasks._dispatch_discovery_round(scheduled_time, scheduled_time)
        assert get_local_tenant_id() == "custom-tenant"
    finally:
        set_local_tenant_id(None)

    assert observed_tenant_in_uq == [DEFAULT_TENANT_ID]
    assert [call.kwargs["args"] for call in send_handler.call_args_list] == [
        (2, "exclusive-demo"),
        (2, "demo-shared-recent"),
        (3, "demo-shared-recent"),
        (2, "demo-shared-ckpt"),
        (2, "boundary-exact"),
        (2, "boundary-after"),
        (2, "missing-checkpoint"),
    ]


def test_already_sent_apps_are_excluded_from_probe_and_dispatch(fake_redis, mocker, settings):
    scheduled_time = datetime.datetime(2026, 10, 26, 17, 0, tzinfo=datetime.timezone.utc)
    old_created = scheduled_time - datetime.timedelta(hours=2)
    settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL = 2
    settings.APM_APPLICATION_QUICK_REFRESH_DELTA = 30
    mocker.patch.object(tasks.time, "time", return_value=scheduled_time.timestamp())
    mocker.patch.object(tasks.EbpfApplicationConfig.objects, "all").return_value.values.return_value = []
    mocker.patch.object(tasks.ApmApplication.objects, "filter").return_value.values_list.return_value = [
        (2, "already-sent-shared", 10, old_created),
        (2, "pending-active-shared", 20, old_created),
        (2, "pending-idle-shared", 30, old_created),
    ]
    round_minute = int(scheduled_time.timestamp() // 60)
    sent_key = f"apm.tasks.topo.discover.{settings.PLATFORM}.{settings.ENVIRONMENT}.{round_minute}"
    fake_redis.sadd(sent_key, 10)

    query_rts = mocker.patch.object(
        tasks,
        "query_shared_rts_by_app_ids",
        return_value={20: "apm_global.shared_trace_0002", 30: "apm_global.shared_trace_0002"},
    )
    probe_spy = mocker.patch.object(
        tasks,
        "_probe_shared_rt_latest_end_us",
        return_value={"pending-active-shared": int(scheduled_time.timestamp()) * 1_000_000},
    )
    send_handler = mocker.patch.object(tasks.handler, "apply_async", return_value=SimpleNamespace(id="child-h"))

    tasks._dispatch_discovery_round(scheduled_time, scheduled_time)

    query_rts.assert_called_once_with([20, 30])
    probe_spy.assert_called_once_with(
        "apm_global.shared_trace_0002",
        ["pending-active-shared", "pending-idle-shared"],
        int(scheduled_time.timestamp()),
    )
    assert [call.kwargs["args"] for call in send_handler.call_args_list] == [(2, "pending-active-shared")]
    assert {int(v) for v in fake_redis.smembers(sent_key)} == {10, 20}


@pytest.mark.parametrize("failure_mode", ["uq_error", "mget_error", "db_error"])
def test_probe_failure_falls_back_to_dispatch_all(fake_redis, mocker, settings, failure_mode):
    rt_id = "apm_global.shared_trace_0002"
    scheduled_time = datetime.datetime(2026, 10, 26, 17, 0, tzinfo=datetime.timezone.utc)
    old_created = scheduled_time - datetime.timedelta(hours=2)
    settings.APM_APPLICATION_QUICK_REFRESH_INTERVAL = 2
    settings.APM_APPLICATION_QUICK_REFRESH_DELTA = 30
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
    settings.UNIFY_QUERY_TABLE_MAPPING_CONFIG = {}
    mocker.patch.object(tasks.time, "time", return_value=scheduled_time.timestamp())
    mocker.patch.object(tasks.EbpfApplicationConfig.objects, "all").return_value.values.return_value = []
    mocker.patch.object(UnifyQuery, "get_observe_labels", return_value={})
    mocker.patch("bkmonitor.data_source.unify_query.query.metrics")
    mocker.patch.object(tasks.ApmApplication.objects, "filter").return_value.values_list.return_value = [
        (2, "demo-a", 10, old_created),
        (2, "demo-b", 20, old_created),
    ]

    if failure_mode == "db_error":
        mocker.patch.object(tasks, "query_shared_rts_by_app_ids", side_effect=RuntimeError("db unavailable"))
    else:
        mocker.patch.object(tasks, "query_shared_rts_by_app_ids", return_value={10: rt_id, 20: rt_id})
    if failure_mode == "mget_error":
        mocker.patch.object(fake_redis, "mget", side_effect=RuntimeError("redis unavailable"))
    # 探活查询无数据时两个应用均会被判静默，回退派发只能来自异常处理。
    uq_error = RuntimeError("unify-query http 500") if failure_mode == "uq_error" else None
    mocker.patch.object(api.unify_query, "query_reference", side_effect=uq_error, return_value={"series": []})
    send_handler = mocker.patch.object(tasks.handler, "apply_async", return_value=SimpleNamespace(id="fallback-h"))

    set_local_tenant_id("tenant-before-probe")
    try:
        tasks._dispatch_discovery_round(scheduled_time, scheduled_time)
        assert get_local_tenant_id() == "tenant-before-probe"
    finally:
        set_local_tenant_id(None)

    assert [call.kwargs["args"] for call in send_handler.call_args_list] == [(2, "demo-a"), (2, "demo-b")]

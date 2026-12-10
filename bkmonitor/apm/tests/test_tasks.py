import datetime
from types import SimpleNamespace

from pytest_mock import MockerFixture

from apm.task import tasks


class FixedDatetime(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 1, 1, 0, 0, tzinfo=tz)


class FakeApplicationQuerySet(list):
    def values_list(self, *fields):
        return [(application.bk_biz_id, application.app_name) for application in self]


def make_app(bk_biz_id: int, app_name: str):
    return SimpleNamespace(bk_biz_id=bk_biz_id, app_name=app_name)


def test_refresh_apm_config_keeps_all_apps_for_delivery_layer(settings, mocker):
    settings.NEW_ENV_START_BIZ_ID = "10"
    settings.NEW_ENV_BIZ_BLACK_LIST = [12, 0]
    settings.NEW_ENV_BIZ_WHITE_LIST = [5]

    mocker.patch("apm.task.tasks.datetime.datetime", FixedDatetime)
    mocker.patch(
        "apm.task.tasks.ApmApplication.objects.filter",
        return_value=FakeApplicationQuerySet(
            [
                make_app(12, "black"),
                make_app(10, "threshold"),
                make_app(5, "white"),
                make_app(11, "new"),
            ]
        ),
    )
    refresh_apm_application_config = mocker.patch("apm.task.tasks.refresh_apm_application_config.delay")

    tasks.refresh_apm_config()

    refresh_apm_application_config.assert_called_once_with(12, "black", skip_k8s=True)


def test_refresh_apm_config_to_k8s_keeps_all_apps_for_delivery_layer(settings, mocker):
    settings.NEW_ENV_START_BIZ_ID = "10"
    settings.NEW_ENV_BIZ_BLACK_LIST = [12, 0]
    settings.NEW_ENV_BIZ_WHITE_LIST = [5]

    applications = [
        make_app(12, "black"),
        make_app(10, "threshold"),
        make_app(5, "white"),
        make_app(11, "new"),
    ]
    mocker.patch("apm.task.tasks.ApmApplication.objects.filter", return_value=FakeApplicationQuerySet(applications))
    refresh_k8s = mocker.patch("apm.task.tasks.ApplicationConfig.refresh_k8s")

    tasks.refresh_apm_config_to_k8s()

    refresh_k8s.assert_called_once_with(applications, need_config_cache=True)


def test_datasource_handler_splits_by_discoverer_and_accepts_old_arguments(mocker) -> None:
    discover = mocker.Mock(SPLIT_SECONDS=200)
    registry = mocker.patch("apm.task.tasks.DiscoverContainer.list_discovers", return_value=[discover])
    source = make_app(2, "app")
    tasks.datasource_discover_handler(source, 10, 100)
    assert discover.return_value.discover.call_args_list == [
        mocker.call(100, 300),
        mocker.call(300, 500),
        mocker.call(500, 700),
    ]
    registry.assert_called_once_with("metric")
    discover.reset_mock()
    discover.SPLIT_SECONDS = None
    tasks.datasource_discover_handler(source, 10, 100, "log")
    discover.return_value.discover.assert_called_once_with(100, 700)
    registry.assert_called_with("log")


def test_datasource_cron_dispatches_independent_module_switches(mocker: MockerFixture) -> None:
    now = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    mocker.patch("apm.task.tasks.timezone.now", return_value=now)
    mocker.patch("apm.task.tasks.ApmApplication.objects.filter").return_value.values.return_value = [
        {"id": 10, "bk_biz_id": 2, "app_name": "log_only", "is_enabled_log": True, "is_enabled_metric": False},
        {"id": 20, "bk_biz_id": 2, "app_name": "metric_only", "is_enabled_log": False, "is_enabled_metric": True},
        {"id": 21, "bk_biz_id": 2, "app_name": "next_minute", "is_enabled_log": True, "is_enabled_metric": True},
    ]
    sources = [make_app(2, name) for name in ("log_only", "metric_only", "next_minute", "disabled")]
    mocker.patch("apm.task.tasks.MetricDataSource.objects.filter", return_value=sources)
    mocker.patch("apm.task.tasks.LogDataSource.objects.filter", return_value=sources)
    client = tasks.ApmCacheHandler().redis_client

    def check_dispatch_lock(source: SimpleNamespace, interval: int, start_time: int, data_type: str) -> None:
        app_id = {"log_only": 10, "metric_only": 20}[source.app_name]
        assert client.get(f"apm.tasks.datasource.discover.{app_id}") is not None

    dispatch = mocker.patch("apm.task.tasks.datasource_discover_handler.delay", side_effect=check_dispatch_lock)
    lock = mocker.spy(tasks.ApmCacheHandler, "distributed_lock")
    tasks.datasource_discover_cron()
    assert dispatch.call_args_list == [
        mocker.call(sources[1], 10, int(now.timestamp()) - 600, "metric"),
        mocker.call(sources[0], 10, int(now.timestamp()) - 600, "log"),
    ]
    assert [call.kwargs["app_id"] for call in lock.call_args_list] == [20, 10]
    assert client.get("apm.tasks.datasource.discover.10") is None
    assert client.get("apm.tasks.datasource.discover.20") is None


def test_datasource_cron_skips_legacy_locked_app_and_continues(mocker: MockerFixture) -> None:
    now = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    mocker.patch("apm.task.tasks.timezone.now", return_value=now)
    mocker.patch("apm.task.tasks.ApmApplication.objects.filter").return_value.values.return_value = [
        {"id": 10, "bk_biz_id": 2, "app_name": "locked", "is_enabled_log": True, "is_enabled_metric": True},
        {"id": 20, "bk_biz_id": 2, "app_name": "another", "is_enabled_log": True, "is_enabled_metric": True},
    ]
    sources = [make_app(2, name) for name in ("locked", "another")]
    mocker.patch("apm.task.tasks.MetricDataSource.objects.filter", return_value=sources)
    mocker.patch("apm.task.tasks.LogDataSource.objects.filter", return_value=sources)
    dispatch = mocker.patch("apm.task.tasks.datasource_discover_handler.delay")
    cache = tasks.ApmCacheHandler()
    with cache.distributed_lock("datasource_discover", app_id=10):
        token = cache.redis_client.get("apm.tasks.datasource.discover.10")
        tasks.datasource_discover_cron()
        assert cache.redis_client.get("apm.tasks.datasource.discover.10") == token
    assert dispatch.call_args_list == [
        mocker.call(sources[1], 10, int(now.timestamp()) - 600, "metric"),
        mocker.call(sources[1], 10, int(now.timestamp()) - 600, "log"),
    ]


def test_datasource_cron_releases_lock_and_continues_when_dispatch_fails(mocker: MockerFixture) -> None:
    mocker.patch("apm.task.tasks.timezone.now", return_value=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC))
    mocker.patch("apm.task.tasks.ApmApplication.objects.filter").return_value.values.return_value = [
        {"id": 10, "bk_biz_id": 2, "app_name": "app", "is_enabled_log": False, "is_enabled_metric": True},
        {"id": 20, "bk_biz_id": 2, "app_name": "next", "is_enabled_log": False, "is_enabled_metric": True},
    ]
    sources = [make_app(2, "app"), make_app(2, "next")]
    mocker.patch("apm.task.tasks.MetricDataSource.objects.filter", return_value=sources)
    mocker.patch("apm.task.tasks.LogDataSource.objects.filter", return_value=[])
    client = tasks.ApmCacheHandler().redis_client

    def fail_dispatch(source: SimpleNamespace, interval: int, start_time: int, data_type: str) -> None:
        if source.app_name == "app":
            assert client.get("apm.tasks.datasource.discover.10") is not None
            raise RuntimeError("dispatch failed")

    dispatch = mocker.patch("apm.task.tasks.datasource_discover_handler.delay", side_effect=fail_dispatch)
    tasks.datasource_discover_cron()
    assert [call.args[0].app_name for call in dispatch.call_args_list] == ["app", "next"]
    assert client.get("apm.tasks.datasource.discover.10") is None
    assert client.get("apm.tasks.datasource.discover.20") is None


def test_profile_cron_filters_enabled_apps_and_runs_synchronously(mocker: MockerFixture) -> None:
    applications = mocker.patch("apm.task.tasks.ApmApplication.objects.filter")
    applications.return_value.values.return_value = [
        {"bk_biz_id": 2, "app_name": "enabled"},
        {"bk_biz_id": 2, "app_name": "another"},
    ]
    mocker.patch(
        "apm.task.tasks.ProfileDataSource.objects.all",
        return_value=[make_app(2, "enabled"), make_app(2, "disabled"), make_app(2, "another")],
    )
    handler = mocker.patch("apm.task.tasks.profile_handler")
    tasks.profile_discover_cron()
    applications.assert_called_once_with(is_enabled=True, is_enabled_profiling=True)
    assert handler.call_args_list == [mocker.call(2, "enabled"), mocker.call(2, "another")]
    handler.delay.assert_not_called()


def test_profile_cron_continues_after_one_app_query_failure(mocker: MockerFixture) -> None:
    mocker.patch("apm.task.tasks.ApmApplication.objects.filter").return_value.values.return_value = [
        {"bk_biz_id": 2, "app_name": "failed"},
        {"bk_biz_id": 2, "app_name": "another"},
    ]
    mocker.patch(
        "apm.task.tasks.ProfileDataSource.objects.all", return_value=[make_app(2, "failed"), make_app(2, "another")]
    )
    discover = mocker.patch("apm.task.tasks.ProfileDiscoverHandler")
    discover.return_value.discover.side_effect = [RuntimeError("query failed"), None]
    log = mocker.patch("apm.task.tasks.logger.error")
    delay = mocker.patch("apm.task.tasks.profile_handler.delay")
    tasks.profile_discover_cron()
    assert discover.call_args_list == [mocker.call(2, "failed"), mocker.call(2, "another")]
    assert discover.return_value.discover.call_count == 2
    assert "query failed" in log.call_args.args[0]
    delay.assert_not_called()


def mock_bmw_task_cron_plan(mocker: MockerFixture) -> tuple:
    get_mapping = mocker.patch(
        "apm.task.tasks.PreCalculateCheck.get_application_info_mapping", return_value=({}, {}, ["removed-task"])
    )
    mocker.patch("apm.task.tasks.PreCalculateCheck.calculate_distribution", return_value={"1001": "apm-01"})
    distribute = mocker.patch("apm.task.tasks.PreCalculateCheck.distribute")
    batch_remove = mocker.patch("apm.task.tasks.PreCalculateCheck.batch_remove")
    return get_mapping, distribute, batch_remove


def test_bmw_task_cron_dry_run_skips_all(settings, mocker: MockerFixture) -> None:
    settings.APM_BMW_TASK_CRON_DRY_RUN = True
    get_mapping, distribute, batch_remove = mock_bmw_task_cron_plan(mocker)

    tasks.bmw_task_cron()

    get_mapping.assert_not_called()
    distribute.assert_not_called()
    batch_remove.assert_not_called()


def test_bmw_task_cron_distributes_and_removes_without_dry_run(settings, mocker: MockerFixture) -> None:
    settings.APM_BMW_TASK_CRON_DRY_RUN = False
    _, distribute, batch_remove = mock_bmw_task_cron_plan(mocker)

    tasks.bmw_task_cron()

    distribute.assert_called_once_with({"1001": "apm-01"})
    batch_remove.assert_called_once_with(["removed-task"])


def test_profile_handler_logs_query_failure(mocker) -> None:
    mocker.patch("apm.task.tasks.ProfileDiscoverHandler").return_value.discover.side_effect = RuntimeError(
        "query failed"
    )
    log = mocker.patch("apm.task.tasks.logger.error")
    tasks.profile_handler(2, "app")
    assert "query failed" in log.call_args.args[0]


def _mock_tail_sampling_es_sync(mocker: MockerFixture, settings, *, should_sync=True, trace_exists=True):
    settings.ENABLE_MULTI_TENANT_MODE = False
    trace = SimpleNamespace(bk_biz_id=2, app_name="demo") if trace_exists else None
    queryset = mocker.Mock()
    queryset.first.return_value = trace
    mocker.patch.object(tasks.TraceDataSource.objects, "filter", return_value=queryset)
    flow = mocker.Mock()
    flow_cls = mocker.patch.object(tasks, "TailSamplingFlow", return_value=flow)
    flow_cls.should_sync_v4_es_storage.return_value = should_sync
    report = mocker.patch.object(tasks.EventReportHelper, "report")
    return trace, flow_cls, flow, report


def test_sync_tail_sampling_es_storage_reports_switched_flow(mocker: MockerFixture, settings) -> None:
    trace, flow_cls, flow, report = _mock_tail_sampling_es_sync(mocker, settings)
    flow.sync_v4_es_storage.return_value = ("es-old(10)", "es-new(20)")

    tasks.sync_tail_sampling_es_storage(2, "demo")

    flow_cls.assert_called_once_with(trace, {})
    # 通知中带切换前后的集群，便于确认切换结果
    assert report.call_args.args[0] == "应用：(2)demo 尾部采样 Flow 已切换存储集群：es-old(10) -> es-new(20)"


def test_sync_tail_sampling_es_storage_unchanged_flow_does_not_report(mocker: MockerFixture, settings) -> None:
    _, _, flow, report = _mock_tail_sampling_es_sync(mocker, settings)
    flow.sync_v4_es_storage.return_value = None

    tasks.sync_tail_sampling_es_storage(2, "demo")

    report.assert_not_called()


def test_sync_tail_sampling_es_storage_logs_failure_without_raising(mocker: MockerFixture, settings) -> None:
    _, _, flow, report = _mock_tail_sampling_es_sync(mocker, settings)
    flow.sync_v4_es_storage.side_effect = ValueError("boom")

    tasks.sync_tail_sampling_es_storage(2, "demo")

    flow.logger.exception.assert_called_once()
    assert "切换存储集群失败" in report.call_args.args[0]


def test_sync_tail_sampling_es_storage_skips_disabled_tail_sampling(mocker: MockerFixture, settings) -> None:
    _, flow_cls, _, report = _mock_tail_sampling_es_sync(mocker, settings, should_sync=False)

    tasks.sync_tail_sampling_es_storage(2, "demo")

    flow_cls.assert_not_called()
    report.assert_not_called()

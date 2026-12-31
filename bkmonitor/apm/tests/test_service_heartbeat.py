import logging
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
from django.db import OperationalError, connections, router
from django.db.models.query import QuerySet
from django.utils import timezone

from apm.core.discover.log.service import ServiceDiscover as LogServiceDiscover
from apm.core.discover.metric.service import ServiceDiscover as MetricServiceDiscover
from apm.core.discover.profile.service import ServiceDiscover as ProfileServiceDiscover
from apm.models import ProfileService, TopoNode
from apm.resources import QueryTopoNodeResource
from bkmonitor.data_source.utils.query import BaseQuery


pytestmark = pytest.mark.django_db(databases="__all__")


def make_node(name: str = "demo", **kwargs: Any) -> TopoNode:
    return TopoNode.objects.create(
        bk_biz_id=kwargs.pop("bk_biz_id", 2),
        app_name=kwargs.pop("app_name", "app"),
        topo_key=name,
        extra_data=kwargs.pop("extra_data", {"category": "other", "kind": "service"}),
        **kwargs,
    )


def datasource() -> SimpleNamespace:
    return SimpleNamespace(bk_biz_id=2, app_name="app", result_table_id="2_apm.app", retention=7, index_set_id=123)


@pytest.fixture
def heartbeat_lock_wait_timeout() -> Iterator[None]:
    """为错误注入用例固定原生等待预算，兼容 SQLite 和 MySQL 测试库。"""
    connection = connections[router.db_for_write(TopoNode)]

    def query_timeout(execute: Callable[..., Any], sql: str, params: Any, many: bool, context: dict[str, Any]) -> Any:
        if sql == "SELECT @@SESSION.innodb_lock_wait_timeout":
            return execute("SELECT 50", params, many, context)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(query_timeout):
        yield


def test_heartbeat_monotonic_and_preserves_unrequested_fields() -> None:
    node = make_node(heartbeat={"metric": {"last_data_at": 100, "checked_at": 110}})
    updated_at = node.updated_at
    for data_type, data_time, checked_at in (("trace", 150, 160), ("trace", 120, 130), ("trace", None, 200)):
        TopoNode.touch_heartbeat(2, "app", data_type, {"demo": data_time}, checked_at)
    node.refresh_from_db()
    assert node.heartbeat == {
        "metric": {"last_data_at": 100, "checked_at": 110},
        "trace": {"last_data_at": 150, "checked_at": 200},
    }
    assert node.updated_at == updated_at
    assert node.source == ["trace"]


@pytest.mark.parametrize("data_type", ["trace", "metric", "log", "profiling"])
@pytest.mark.parametrize("last_data_at", [0, 80])
def test_heartbeat_observation_repairs_source(data_type: str, last_data_at: int) -> None:
    original_source = ["metric"] if data_type != "metric" else ["trace"]
    node = make_node(source=original_source, heartbeat={data_type: {"last_data_at": 100, "checked_at": 110}})
    updated_at = node.updated_at

    assert TopoNode.touch_heartbeat(2, "app", data_type, {"demo": None}, 120)
    node.refresh_from_db()
    assert node.source == original_source
    assert node.heartbeat == {data_type: {"last_data_at": 100, "checked_at": 120}}

    for checked_at in (130, 140):
        assert TopoNode.touch_heartbeat(2, "app", data_type, {"demo": last_data_at}, checked_at)
    node.refresh_from_db()
    assert node.source == [*original_source, data_type]
    assert node.heartbeat == {data_type: {"last_data_at": 100, "checked_at": 140}}
    assert node.updated_at == updated_at


def test_heartbeat_scope_duplicates_empty_and_missing_nodes() -> None:
    nodes = [make_node(), make_node()]
    other_app = make_node(app_name="other")
    other_biz = make_node(bk_biz_id=3)
    unobserved = make_node("unobserved", source=["trace"])
    TopoNode.touch_heartbeat(2, "app", "log", {"demo": None, "missing": 200}, 300)
    for node in nodes:
        node.refresh_from_db()
        assert node.heartbeat == {"log": {"checked_at": 300}}
        assert node.source == []
    TopoNode.touch_heartbeat(2, "app", "log", {"demo": 200, "missing": 200}, 310)
    for node in nodes:
        node.refresh_from_db()
        assert node.heartbeat == {"log": {"last_data_at": 200, "checked_at": 310}}
        assert node.source == ["log"]
    for node in (other_app, other_biz, unobserved):
        source = node.source
        updated_at = node.updated_at
        node.refresh_from_db()
        assert node.heartbeat == {}
        assert node.source == source
        assert node.updated_at == updated_at
    assert TopoNode.objects.count() == 5
    TopoNode.touch_heartbeat(2, "app", "log", {}, 400)
    nodes[0].refresh_from_db()
    assert nodes[0].heartbeat["log"]["checked_at"] == 310
    assert nodes[0].source == ["log"]


@pytest.mark.django_db(databases="__all__", transaction=True)
def test_heartbeat_locks_and_rolls_back_on_routed_database() -> None:
    node = make_node(source=["metric"])
    database = router.db_for_write(TopoNode)
    assert not connections[database].in_atomic_block
    select_for_update = QuerySet.select_for_update
    bulk_update = QuerySet.bulk_update

    def lock(queryset: QuerySet, *args: Any, **kwargs: Any) -> QuerySet:
        assert queryset.db == database
        assert connections[database].in_atomic_block
        return select_for_update(queryset, *args, **kwargs)

    def fail_after_update(queryset: QuerySet, *args: Any, **kwargs: Any) -> None:
        bulk_update(queryset, *args, **kwargs)
        raise RuntimeError("write completed then failed")

    with (
        mock.patch.object(QuerySet, "select_for_update", lock),
        mock.patch.object(QuerySet, "bulk_update", fail_after_update),
    ):
        with pytest.raises(RuntimeError):
            TopoNode.touch_heartbeat(2, "app", "trace", {"demo": 100}, 110)
    node.refresh_from_db()
    assert node.heartbeat == {}
    assert node.source == ["metric"]


def log_response(name: str = "demo", timestamp: int | str | None = 1791877020000) -> list[dict[str, Any]]:
    return [{"resource": {"service": {"name": name}, "server": name}, "time": timestamp}]


@pytest.mark.parametrize(
    ("first_time", "second_time", "expected_last_data_at"),
    [
        pytest.param(1791877019000, 1791877020128, 1791877020, id="millisecond_timestamps"),
        pytest.param("1791877019000", "1791877020128", 1791877020, id="millisecond_strings"),
        pytest.param(1791877019, 1791877020, 1791877020, id="second_timestamps"),
        pytest.param("1791877019", "1791877020", 1791877020, id="second_strings"),
        pytest.param("1791877019.999", "1791877020.128", 1791877020, id="fractional_second_strings"),
        pytest.param(0, 0, 0, id="zero_timestamp"),
        pytest.param(
            "2026-10-13T07:37:00.128000000Z",
            "2026-10-13T07:36:59.999999999Z",
            1791877020,
            id="iso_utc",
        ),
        pytest.param(
            "2026-10-13T15:36:59.999999999+08:00",
            "2026-10-13T15:37:00.128000000+08:00",
            1791877020,
            id="iso_timezone_offset",
        ),
        pytest.param(1791877021128, "2026-10-13T07:37:00.128000000Z", 1791877021, id="mixed_formats"),
    ],
)
def test_log_discover_creates_nodes_and_merges_fields(
    first_time: int | str, second_time: int | str, expected_last_data_at: int
) -> None:
    existing = make_node("existing", source=["trace"], heartbeat={"trace": {"last_data_at": 80, "checked_at": 90}})
    with (
        mock.patch(
            "bkmonitor.data_source.unify_query.builder.QueryHelper.query",
            side_effect=[log_response(timestamp=first_time), log_response(timestamp=second_time)],
        ) as query,
        mock.patch.object(TopoNode, "get_empty_extra_data", return_value={"kind": "service", "category": "other"}),
    ):
        LogServiceDiscover(datasource()).discover(100, 200)
    created = TopoNode.objects.get(topo_key="demo")
    assert created.source == ["log"]
    assert created.heartbeat["log"]["last_data_at"] == expected_last_data_at
    assert query.call_count == 2
    existing.refresh_from_db()
    assert "log" not in existing.heartbeat
    assert existing.heartbeat["trace"] == {"last_data_at": 80, "checked_at": 90}


def test_log_discover_iso_time_updates_existing_node() -> None:
    previous = {
        "trace": {"last_data_at": 1791877010, "checked_at": 1791877020},
        "metric": {"last_data_at": 1791877000, "checked_at": 1791877030},
    }
    node = make_node("bkm.web", source=["trace", "metric"], heartbeat=previous)
    with (
        mock.patch(
            "bkmonitor.data_source.unify_query.builder.QueryHelper.query",
            side_effect=[
                [{"resource": {"service.name": "bkm.web"}, "time": "2026-10-13T07:37:00.128000000Z"}],
                [{"resource": {"server": "bkm.web"}, "time": 1791877019000}],
            ],
        ),
        mock.patch.object(TopoNode, "get_empty_extra_data", return_value={"kind": "service", "category": "other"}),
        mock.patch("apm.core.discover.log.service.time.time", return_value=1791877449),
    ):
        LogServiceDiscover(datasource()).discover(1791876420, 1791877020)
    node.refresh_from_db()
    assert node.source == ["trace", "metric", "log"]
    assert node.heartbeat == {**previous, "log": {"last_data_at": 1791877020, "checked_at": 1791877449}}
    assert TopoNode.objects.count() == 1


@pytest.mark.parametrize(
    ("second_response", "error_type"),
    [
        (RuntimeError("failed"), RuntimeError),
        (log_response("new", timestamp="invalid-time"), ValueError),
        (log_response("new", timestamp="2026-10-13"), ValueError),
        (log_response("new", timestamp="2026-10-13T07:37:00"), ValueError),
        (log_response("new", timestamp=None), ValueError),
    ],
)
def test_log_failure_does_not_write_or_renew(
    second_response: Exception | list[dict[str, Any]], error_type: type[Exception]
) -> None:
    previous = {"log": {"last_data_at": 90, "checked_at": 100}}
    node = make_node(heartbeat=previous)
    with (
        mock.patch(
            "bkmonitor.data_source.unify_query.builder.QueryHelper.query",
            side_effect=[log_response("new"), second_response],
        ),
        pytest.raises(error_type),
    ):
        LogServiceDiscover(datasource()).discover(100, 200)
    node.refresh_from_db()
    assert node.heartbeat == previous
    assert TopoNode.objects.count() == 1


def metric_series(keys: list[str], values: list[str], points: list[list[Any]]) -> dict[str, Any]:
    return {"group_keys": keys, "group_values": values, "columns": ["_time", "_value"], "values": points}


def test_metric_heartbeat_uses_sample_times_for_all_service_keys() -> None:
    for name in ("demo", "demo-redis", "demo-kafka", "http:remote", "empty"):
        make_node(name)
    series = [
        metric_series(
            ["service_name"],
            ["demo"],
            [[150000, 140.9], [190000, 140.9], [195000, None], [200000, 0], [200000, 140]],
        ),
        metric_series(["service_name", "db_system"], ["demo", "redis"], [[190000, 160]]),
        metric_series(["service_name", "messaging_system"], ["demo", "kafka"], [[190000, 170]]),
        metric_series(["peer_service"], ["remote"], [[190000, 180]]),
    ]
    with mock.patch(
        "apm.core.discover.metric.service.api.unify_query.query_data_by_promql",
        return_value={"series": series},
    ) as query:
        MetricServiceDiscover(datasource()).discover_heartbeat(100, 200)
    assert {
        node.topo_key: node.heartbeat["metric"]["last_data_at"] for node in TopoNode.objects.exclude(topo_key="empty")
    } == {
        "demo": 170,
        "demo-redis": 160,
        "demo-kafka": 170,
        "http:remote": 180,
    }
    assert TopoNode.objects.get(topo_key="empty").heartbeat == {}
    assert TopoNode.objects.get(topo_key="empty").source == []
    assert TopoNode.objects.get(topo_key="demo").source == ["metric"]
    assert "trace" not in TopoNode.objects.get(topo_key="demo").heartbeat
    for name, timestamp in (("demo-redis", 160), ("demo-kafka", 170), ("http:remote", 180)):
        node = TopoNode.objects.get(topo_key=name)
        assert node.heartbeat["trace"]["last_data_at"] == timestamp
        assert node.source == ["metric", "trace"]
    query.assert_called_once()
    query_params = query.call_args.args[0]
    assert query_params["step"] == "100s"
    assert '__name__="custom:2_apm:app:bk_apm_count"' in query_params["promql"]


@pytest.mark.parametrize(
    "response",
    [
        RuntimeError("failed"),
        {"series": [], "is_partial": True},
        {"series": [], "status": {"code": "QUERY_TS_PARTIAL"}},
        {"series": [], "status": {"code": "SPACE_TABLE_ID_FIELD_IS_NOT_EXISTS"}},
        {"series": [], "status": {"code": "EXCEEDS_MAXIMUM_LIMIT"}},
        {"series": [], "status": {"code": "EXCEEDS_MAXIMUM_SLIMIT"}},
    ],
)
def test_metric_query_error_or_empty_result_keeps_heartbeat(response: Any) -> None:
    node = make_node(heartbeat={"metric": {"last_data_at": 90, "checked_at": 100}})
    with mock.patch(
        "apm.core.discover.metric.service.api.unify_query.query_data_by_promql",
        side_effect=response if isinstance(response, Exception) else None,
        return_value=response,
    ):
        MetricServiceDiscover(datasource()).discover_heartbeat(100, 200)
    node.refresh_from_db()
    assert node.heartbeat == {"metric": {"last_data_at": 90, "checked_at": 100}}


def test_topology_includes_all_discovery_sources() -> None:
    for name, sources in (
        ("legacy", []),
        ("trace", ["trace"]),
        ("metric", ["metric"]),
        ("log", ["log"]),
        ("profile", ["profiling"]),
        ("both", ["log", "profiling"]),
        ("reverse", ["profiling", "log"]),
        ("mixed", ["log", "trace"]),
    ):
        make_node(
            name, source=sources, heartbeat={"trace": {"last_data_at": 10, "checked_at": 20}} if name == "trace" else {}
        )
    with mock.patch(
        "apm.resources.DiscoverHandler.get_retention_filter_params", return_value={"bk_biz_id": 2, "app_name": "app"}
    ):
        nodes = QueryTopoNodeResource().perform_request({"bk_biz_id": 2, "app_name": "app"})
    assert {node["topo_key"] for node in nodes} == {
        "legacy",
        "trace",
        "metric",
        "mixed",
        "log",
        "profile",
        "both",
        "reverse",
    }
    stored = {node.topo_key: node for node in TopoNode.objects.all()}
    for node in nodes:
        assert node["heartbeat"] == stored[node["topo_key"]].heartbeat
        assert node["source"] == stored[node["topo_key"]].source


def test_upsert_preserves_metadata_and_legacy_empty_source() -> None:
    legacy = make_node()
    trace = make_node("trace", source=["trace"], extra_data={"kind": "service", "category": "rpc"})
    template = {"kind": "service", "category": "other"}
    TopoNode.upsert_telemetry_nodes(2, "app", "profiling", {"demo", "trace", "new"}, template)
    TopoNode.upsert_telemetry_nodes(2, "app", "profiling", {"trace"}, template)
    legacy.refresh_from_db()
    trace.refresh_from_db()
    assert legacy.source == []
    assert trace.source == ["trace", "profiling"]
    assert trace.extra_data == {"kind": "service", "category": "rpc"}
    created = TopoNode.objects.get(topo_key="new")
    assert created.source == ["profiling"]
    assert created.extra_data == template


def test_empty_log_result_keeps_heartbeat_unchanged() -> None:
    node = make_node(heartbeat={"log": {"last_data_at": 90, "checked_at": 100}})
    response = []
    with (
        mock.patch("bkmonitor.data_source.unify_query.builder.QueryHelper.query", return_value=response),
        mock.patch.object(TopoNode, "get_empty_extra_data", return_value={}),
    ):
        LogServiceDiscover(datasource()).discover(100, 200)
    node.refresh_from_db()
    assert node.heartbeat["log"]["last_data_at"] == 90
    assert node.heartbeat["log"]["checked_at"] == 100


def profile_builder(results: list[Any]) -> mock.MagicMock:
    builder = mock.MagicMock()
    for name in (
        "with_api_type",
        "with_time",
        "with_metric_fields",
        "with_dimension_fields",
        "with_offset_limit",
        "with_service_filter",
        "with_type",
        "with_general_filters",
    ):
        getattr(builder, name).return_value = builder
    builder.execute.side_effect = results
    return builder


def test_profile_discover_keeps_old_table_and_creates_topology() -> None:
    existing = make_node("trace", source=["trace"], heartbeat={"trace": {"last_data_at": 90, "checked_at": 100}})
    builder = profile_builder(
        [
            [
                {"service_name": "service-a", "type": "cpu", "sample_type": "cpu/nanoseconds", "count": 10_001},
                {"service_name": "service-a", "type": "space", "sample_type": "alloc_objects/count", "count": 10_000},
                {"service_name": "service-b", "type": "cpu", "sample_type": "cpu/nanoseconds", "count": 10_001},
            ],
            [{"period": 10_000_000, "period_type": "cpu/nanoseconds", "type": "cpu", "value": 100}],
            [{"period": 10, "period_type": "space/bytes", "type": "space", "value": 100}],
            [],
        ]
    )
    check_time = timezone.now()
    completed_at = int(check_time.timestamp()) + 30
    discover = ProfileServiceDiscover(datasource())
    with (
        mock.patch.object(discover, "get_builder", return_value=builder),
        mock.patch.object(discover, "clear_expired"),
        mock.patch("apm.core.discover.profile.service.timezone.now", return_value=check_time),
        mock.patch("apm.core.discover.profile.service.time.time", return_value=completed_at),
    ):
        discover.discover(1789956912000, 1789957512000)
    node = TopoNode.objects.get(topo_key="service-a")
    assert node.source == ["profiling"]
    assert node.extra_data == TopoNode.get_empty_extra_data()
    assert node.heartbeat["profiling"]["last_data_at"] == int(check_time.timestamp())
    profiles = {profile.sample_type: profile for profile in ProfileService.objects.filter(name="service-a")}
    assert set(profiles) == {"cpu/nanoseconds", "alloc_objects/count"}
    cpu_profile = profiles["cpu/nanoseconds"]
    space_profile = profiles["alloc_objects/count"]
    assert cpu_profile.last_check_time == space_profile.last_check_time == check_time
    assert cpu_profile.is_large is True
    assert space_profile.is_large is False
    assert cpu_profile.frequency == 100
    assert node.heartbeat["profiling"]["checked_at"] == completed_at
    assert not ProfileService.objects.filter(name="service-b").exists()
    assert not TopoNode.objects.filter(topo_key="service-b").exists()
    builder.with_metric_fields.assert_called_once_with("count(*) AS count")
    assert builder.execute.call_count == 4
    existing.refresh_from_db()
    assert existing.heartbeat["trace"] == {"last_data_at": 90, "checked_at": 100}
    assert "profiling" not in existing.heartbeat


def test_profile_discover_keeps_legacy_count_for_group_without_type() -> None:
    group = {"service_name": "service-a", "type": "", "sample_type": "cpu/nanoseconds", "count": 1}
    sample = {"period": 10_000_000, "period_type": "cpu/nanoseconds", "type": "cpu", "value": 100}
    with (
        mock.patch(
            "apm.core.handlers.profile.query.api.bkdata.query_profile_data",
            side_effect=[
                {"list": [group]},
                {"list": [sample]},
                {"list": [{"service_name": "service-a", "count": 10_001}]},
            ],
        ) as query,
        mock.patch.object(ProfileServiceDiscover, "clear_expired"),
    ):
        ProfileServiceDiscover(datasource()).discover(1789956912000, 1789957512000)

    assert ProfileService.objects.get(name="service-a", data_type="").is_large is True
    assert query.call_count == 3


def test_profile_failed_sample_query_does_not_touch_heartbeat() -> None:
    node = make_node(heartbeat={"profiling": {"last_data_at": 90, "checked_at": 100}})
    builder = profile_builder(
        [[{"service_name": "demo", "type": "cpu", "sample_type": "cpu", "count": 1}], RuntimeError("sample failed")]
    )
    discover = ProfileServiceDiscover(datasource())
    with mock.patch.object(discover, "get_builder", return_value=builder), pytest.raises(RuntimeError):
        discover.discover(100000, 200000)
    node.refresh_from_db()
    assert node.heartbeat == {"profiling": {"last_data_at": 90, "checked_at": 100}}
    assert ProfileService.objects.count() == 0


def test_log_limit_result_only_updates_observed_services() -> None:
    unknown = make_node("unknown", heartbeat={"log": {"last_data_at": 90, "checked_at": 100}})
    with (
        mock.patch.object(BaseQuery, "QUERY_MAX_LIMIT", 1),
        mock.patch("bkmonitor.data_source.unify_query.builder.QueryHelper.query", side_effect=[log_response(), []]),
        mock.patch.object(TopoNode, "get_empty_extra_data", return_value={"kind": "service"}),
    ):
        LogServiceDiscover(datasource()).discover(100, 200)
    unknown.refresh_from_db()
    assert unknown.heartbeat == {"log": {"last_data_at": 90, "checked_at": 100}}
    assert TopoNode.objects.get(topo_key="demo").heartbeat["log"]["last_data_at"] == 1791877020


def test_log_without_index_set_does_not_query_or_renew() -> None:
    source = datasource()
    source.index_set_id = None
    node = make_node(heartbeat={"log": {"last_data_at": 90, "checked_at": 100}})
    with mock.patch("bkmonitor.data_source.unify_query.builder.QueryHelper.query") as query:
        LogServiceDiscover(source).discover(100, 200)
    query.assert_not_called()
    node.refresh_from_db()
    assert node.heartbeat == {"log": {"last_data_at": 90, "checked_at": 100}}


@pytest.mark.parametrize("error_code", [1205, 1213, 2006])
def test_database_lock_failure_rolls_back_but_other_errors_propagate(error_code: int) -> None:
    node = make_node(source=["metric"], heartbeat={"trace": {"last_data_at": 80, "checked_at": 90}})
    original = QuerySet.bulk_update

    def fail_after_write(queryset: QuerySet, *args: Any, **kwargs: Any) -> None:
        original(queryset, *args, **kwargs)
        raise OperationalError(error_code, "database failure")

    with mock.patch.object(QuerySet, "bulk_update", fail_after_write):
        if error_code == 2006:
            with pytest.raises(OperationalError):
                TopoNode.touch_heartbeat(2, "app", "trace", {"demo": 100}, 110)
        else:
            assert TopoNode.touch_heartbeat(2, "app", "trace", {"demo": 100}, 110) is False
    node.refresh_from_db()
    assert node.heartbeat == {"trace": {"last_data_at": 80, "checked_at": 90}}
    assert node.source == ["metric"]


@pytest.mark.django_db(databases="__all__", transaction=True)
@pytest.mark.usefixtures("heartbeat_lock_wait_timeout")
@pytest.mark.parametrize("error_code", [1205, 1213])
def test_heartbeat_retries_rolled_back_observation_and_reloads_latest_values(error_code: int) -> None:
    node = make_node("service-a", source=["metric"], heartbeat={"metric": {"last_data_at": 80, "checked_at": 90}})
    updated_at = node.updated_at
    database = router.db_for_write(TopoNode)
    bulk_update = QuerySet.bulk_update
    attempts = []
    observed = {"service-a": 100}

    def write_then_fail(queryset: QuerySet, *args: Any, **kwargs: Any) -> None:
        attempts.append(1)
        bulk_update(queryset, *args, **kwargs)
        if len(attempts) < 3:
            raise OperationalError(error_code, "lock conflict")

    def concurrent_update(delay: float) -> None:
        assert not connections[database].in_atomic_block
        node.refresh_from_db()
        # 前两次写入都已回滚，重试不能沿用失败事务中的 Python 对象。
        assert "trace" not in node.heartbeat
        TopoNode.objects.filter(pk=node.pk).update(
            heartbeat={
                "metric": {"last_data_at": 200, "checked_at": 210},
                "log": {"last_data_at": 300, "checked_at": 310},
            }
        )

    with (
        mock.patch.object(QuerySet, "bulk_update", write_then_fail),
        mock.patch("apm.models.topo.time") as clock,
    ):
        # 前两次冲突各耗时约 50 秒，仍应保留第三次重放原观测的机会。
        clock.monotonic.side_effect = [0, 50, 50.1, 100.1, 100.3]
        clock.sleep.side_effect = concurrent_update
        assert TopoNode.touch_heartbeat(2, "app", "trace", observed, 110)
    node.refresh_from_db()
    assert node.heartbeat == {
        "metric": {"last_data_at": 200, "checked_at": 210},
        "log": {"last_data_at": 300, "checked_at": 310},
        "trace": {"last_data_at": 100, "checked_at": 110},
    }
    assert node.source == ["metric", "trace"]
    assert node.updated_at == updated_at
    assert observed == {"service-a": 100}
    assert len(attempts) == 3
    assert clock.sleep.call_args_list == [mock.call(0.1), mock.call(0.2)]


@pytest.mark.django_db(databases="__all__", transaction=True)
@pytest.mark.usefixtures("heartbeat_lock_wait_timeout")
@pytest.mark.parametrize("error_code", [1205, 1213])
def test_heartbeat_exhausted_retries_keep_persisted_values(error_code: int) -> None:
    previous = {"metric": {"last_data_at": 80, "checked_at": 90}}
    node = make_node("service-a", source=["metric"], heartbeat=previous)
    bulk_update = QuerySet.bulk_update

    def fail_after_write(queryset: QuerySet, *args: Any, **kwargs: Any) -> None:
        bulk_update(queryset, *args, **kwargs)
        raise OperationalError(error_code, "persistent lock conflict")

    with (
        mock.patch.object(QuerySet, "bulk_update", autospec=True, side_effect=fail_after_write) as write,
        mock.patch("apm.models.topo.time.sleep") as sleep,
    ):
        assert TopoNode.touch_heartbeat(2, "app", "trace", {"service-a": 100}, 110) is False
    node.refresh_from_db()
    assert node.heartbeat == previous
    assert node.source == ["metric"]
    assert write.call_count == 3
    assert sleep.call_count == 2


@pytest.mark.django_db(databases="__all__", transaction=True)
@pytest.mark.usefixtures("heartbeat_lock_wait_timeout")
@pytest.mark.parametrize("elapsed", [150.25, 151.0])
def test_heartbeat_does_not_retry_without_time_for_backoff(elapsed: float) -> None:
    node = make_node("service-a")
    with (
        mock.patch.object(QuerySet, "bulk_update", side_effect=OperationalError(1205, "lock timeout")) as write,
        mock.patch("apm.models.topo.time") as clock,
    ):
        clock.monotonic.side_effect = [0, elapsed]
        assert TopoNode.touch_heartbeat(2, "app", "log", {"service-a": 100}, 110) is False
    assert write.call_count == 1
    clock.sleep.assert_not_called()
    node.refresh_from_db()
    assert node.heartbeat == {}


@pytest.mark.django_db(databases="__all__", transaction=True)
@pytest.mark.usefixtures("heartbeat_lock_wait_timeout")
def test_heartbeat_does_not_start_retry_after_backoff_exceeds_budget() -> None:
    make_node("service-a")
    with (
        mock.patch.object(QuerySet, "bulk_update", side_effect=OperationalError(1213, "deadlock")) as write,
        mock.patch("apm.models.topo.time") as clock,
    ):
        clock.monotonic.side_effect = [0, 150.15, 150.35]
        assert TopoNode.touch_heartbeat(2, "app", "log", {"service-a": 100}, 110) is False
    assert write.call_count == 1
    clock.sleep.assert_called_once()


@pytest.mark.django_db(databases="__all__", transaction=True)
@pytest.mark.parametrize("error", [OperationalError(2006, "connection lost"), OperationalError()])
def test_heartbeat_does_not_retry_other_database_errors(error: OperationalError) -> None:
    node = make_node("service-a")
    with (
        mock.patch.object(QuerySet, "bulk_update", side_effect=error) as write,
        mock.patch("apm.models.topo.time.sleep") as sleep,
        pytest.raises(OperationalError) as raised,
    ):
        TopoNode.touch_heartbeat(2, "app", "trace", {"service-a": 100}, 110)
    assert raised.value is error
    assert write.call_count == 1
    sleep.assert_not_called()
    node.refresh_from_db()
    assert node.heartbeat == {}


def test_log_discover_logs_heartbeat_failure(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="apm")
    with (
        mock.patch(
            "bkmonitor.data_source.unify_query.builder.QueryHelper.query", return_value=log_response("service-a")
        ),
        mock.patch.object(TopoNode, "get_empty_extra_data", return_value={"kind": "service"}),
        mock.patch.object(TopoNode, "touch_heartbeat", return_value=False) as touch,
    ):
        assert LogServiceDiscover(datasource()).discover(100, 200) is None
    assert touch.call_args.args[3] == {"service-a": 1791877020}
    assert "[LogServiceDiscover] bk_biz_id=2 app_name=app services=1 heartbeat_success=False" in caplog.text


def test_metric_heartbeat_failure_does_not_skip_trace_heartbeat(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    discover = MetricServiceDiscover(datasource())
    with (
        mock.patch.object(
            discover,
            "query_dimensions",
            return_value=[{"service_name": "service-a", "peer_service": "service-b", "last_data_at": 100}],
        ),
        mock.patch("apm.core.discover.metric.service.time.time", return_value=210),
        mock.patch.object(TopoNode, "touch_heartbeat", side_effect=[False, True]) as touch,
    ):
        assert discover.discover_heartbeat(100, 200) is None
    assert touch.call_args_list == [
        mock.call(2, "app", "metric", {"service-a": 100, "http:service-b": 100}, 210),
        mock.call(2, "app", "trace", {"http:service-b": 100}, 210),
    ]
    assert "window_start=100 window_end=200" in caplog.text
    assert "metric_heartbeat_success=False trace_heartbeat_success=True" in caplog.text


def test_profile_discover_logs_heartbeat_failure(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="apm")
    builder = profile_builder(
        [
            [{"service_name": "service-a", "type": "cpu", "sample_type": "cpu", "count": 1}],
            [{"period": 10_000_000, "period_type": "cpu/nanoseconds", "type": "cpu", "value": 100}],
            [{"service_name": "service-a", "count": 1}],
        ]
    )
    discover = ProfileServiceDiscover(datasource())
    with (
        mock.patch.object(discover, "get_builder", return_value=builder),
        mock.patch.object(discover, "clear_expired"),
        mock.patch.object(TopoNode, "touch_heartbeat", return_value=False) as touch,
    ):
        assert discover.discover(100000, 200000) is None
    assert set(touch.call_args.args[3]) == {"service-a"}
    assert "[ProfileServiceDiscover] bk_biz_id=2 app_name=app services=1 heartbeat_success=False" in caplog.text


def test_empty_profile_result_keeps_heartbeat_unchanged() -> None:
    node = make_node(heartbeat={"profiling": {"last_data_at": 90, "checked_at": 100}})
    with (
        mock.patch("apm.core.handlers.profile.query.api.bkdata.query_profile_data", return_value={"list": []}),
        mock.patch.object(ProfileServiceDiscover, "clear_expired"),
    ):
        ProfileServiceDiscover(datasource()).discover(1789956912000, 1789957512000)
    node.refresh_from_db()
    assert node.heartbeat["profiling"]["last_data_at"] == 90
    assert node.heartbeat["profiling"]["checked_at"] == 100
    assert ProfileService.objects.count() == 0


def test_profile_later_sample_failure_keeps_existing_profile_and_heartbeat() -> None:
    discover = ProfileServiceDiscover(datasource())
    groups = [{"service_name": "demo", "type": "cpu", "sample_type": "cpu/nanoseconds", "count": 10001}]
    sample = {"period": "10000000", "period_type": "cpu/nanoseconds", "type": "cpu", "value": "1"}
    with (
        mock.patch(
            "apm.core.handlers.profile.query.api.bkdata.query_profile_data",
            side_effect=[{"list": groups}, {"list": [sample]}],
        ),
        mock.patch.object(discover, "clear_expired"),
    ):
        discover.discover(1789956912000, 1789957512000)
    profile = ProfileService.objects.get(name="demo")
    node = TopoNode.objects.get(topo_key="demo")
    old_heartbeat = node.heartbeat
    old_check_time = profile.last_check_time

    groups = [
        {"service_name": name, "type": "cpu", "sample_type": "cpu/nanoseconds", "count": 1}
        for name in ["demo", "new-service"]
    ]
    with (
        mock.patch(
            "apm.core.handlers.profile.query.api.bkdata.query_profile_data",
            side_effect=[{"list": groups}, {"list": [sample]}, RuntimeError("later sample failed")],
        ),
        pytest.raises(RuntimeError),
    ):
        discover.discover(1789957512000, 1789958112000)
    profile.refresh_from_db()
    node.refresh_from_db()
    assert profile.is_large is True
    assert profile.last_check_time == old_check_time
    assert node.heartbeat == old_heartbeat
    assert ProfileService.objects.count() == TopoNode.objects.count() == 1

    with (
        mock.patch(
            "apm.core.handlers.profile.query.api.bkdata.query_profile_data",
            side_effect=[{"list": groups[:1]}, {"list": [sample]}],
        ),
        mock.patch.object(discover, "clear_expired"),
    ):
        discover.discover(1789957512000, 1789958112000)
    profile.refresh_from_db()
    node.refresh_from_db()
    assert ProfileService.objects.count() == 1
    assert profile.is_large is False
    assert profile.last_check_time >= old_check_time
    assert node.heartbeat["profiling"]["last_data_at"] == int(profile.last_check_time.timestamp())


@pytest.mark.parametrize("sample_time", [90, 0, None])
def test_metric_old_or_missing_samples_do_not_advance_data_time(sample_time: Any) -> None:
    node = make_node(heartbeat={"metric": {"last_data_at": 90, "checked_at": 100}})
    series = metric_series(["service_name"], ["demo"], [[150000, sample_time], [200000, sample_time]])
    with mock.patch(
        "apm.core.discover.metric.service.api.unify_query.query_data_by_promql",
        return_value={"series": [series]},
    ):
        MetricServiceDiscover(datasource()).discover_heartbeat(100, 200)
    node.refresh_from_db()
    assert node.heartbeat["metric"]["last_data_at"] == 90
    assert (node.heartbeat["metric"]["checked_at"] > 100) == (sample_time is not None)


def test_sparse_heartbeat_only_updates_observed_nodes() -> None:
    previous = {"log": {"last_data_at": 80, "checked_at": 90}}
    for index in range(100):
        make_node(str(index), heartbeat=previous)
    TopoNode.touch_heartbeat(2, "app", "log", {str(index): 100 for index in range(10)}, 110)
    for node in TopoNode.objects.all():
        assert node.heartbeat == (
            {"log": {"last_data_at": 100, "checked_at": 110}} if int(node.topo_key) < 10 else previous
        )
        assert node.source == (["log"] if int(node.topo_key) < 10 else [])
    with mock.patch.object(TopoNode.objects, "using") as query:
        assert TopoNode.touch_heartbeat(2, "app", "log", {}, 200)
        query.assert_not_called()
    TopoNode.touch_heartbeat(2, "app", "log", {"0": None}, 200)
    assert TopoNode.objects.get(topo_key="0").heartbeat["log"] == {"last_data_at": 100, "checked_at": 200}
    assert TopoNode.objects.get(topo_key="1").heartbeat["log"]["checked_at"] == 110


def test_metric_dimensions_optional_sample_time_and_single_window() -> None:
    discover = MetricServiceDiscover(datasource())
    series = metric_series(["service_name"], ["demo"], [[150000, 90], [190000, None]])
    with mock.patch(
        "apm.core.discover.metric.service.api.unify_query.query_data_by_promql", return_value={"series": [series]}
    ):
        assert discover.query_dimensions("query", 100, 300) == [{"service_name": "demo"}]
        assert discover.query_dimensions("query", 100, 300, True) == [{"service_name": "demo", "last_data_at": 90}]
    node = make_node()
    with mock.patch(
        "apm.core.discover.metric.service.api.unify_query.query_data_by_promql",
        side_effect=[{"series": []}, {"series": []}, {"series": [series]}],
    ) as query:
        discover.discover(100, 300)
    assert query.call_count == 3
    assert all(
        (c.args[0]["start"], c.args[0]["end"], c.args[0]["step"]) == (100, 300, "200s") for c in query.call_args_list
    )
    node.refresh_from_db()
    assert node.heartbeat["metric"]["last_data_at"] == 90


def test_metric_heartbeat_creates_missing_nodes_and_refreshes_existing_updated_at() -> None:
    stale_time = timezone.now() - timezone.timedelta(days=200)
    existing = make_node(
        "svc-existing",
        source=["trace"],
        extra_data={"category": "http", "kind": "service", "predicate_value": "GET", "service_language": "python"},
    )
    TopoNode.objects.filter(pk=existing.pk).update(updated_at=stale_time)
    existing.refresh_from_db()

    series = [
        metric_series(["service_name"], ["svc-existing"], [[190000, 150]]),
        metric_series(["service_name", "db_system"], ["svc-new", "mysql"], [[190000, 160]]),
        metric_series(["service_name", "messaging_system"], ["svc-new", "kafka"], [[190000, 170]]),
        metric_series(["peer_service"], ["remote.example"], [[190000, 180]]),
    ]
    template = {"category": "other", "kind": "service", "predicate_value": "", "service_language": ""}
    with (
        mock.patch(
            "apm.core.discover.metric.service.api.unify_query.query_data_by_promql",
            return_value={"series": series},
        ),
        mock.patch.object(TopoNode, "get_empty_extra_data", return_value=template),
    ):
        MetricServiceDiscover(datasource()).discover_heartbeat(100, 200)

    existing.refresh_from_db()
    assert existing.updated_at > stale_time
    assert existing.extra_data == {
        "category": "http",
        "kind": "service",
        "predicate_value": "GET",
        "service_language": "python",
    }
    assert existing.source == ["trace", "metric"]
    assert existing.heartbeat["metric"]["last_data_at"] == 150

    created_service = TopoNode.objects.get(topo_key="svc-new")
    assert created_service.extra_data == template
    assert created_service.source == ["metric"]
    assert created_service.heartbeat["metric"]["last_data_at"] == 170
    assert "trace" not in created_service.heartbeat

    created_db = TopoNode.objects.get(topo_key="svc-new-mysql")
    assert created_db.extra_data == {
        "category": "db",
        "kind": "component",
        "predicate_value": "mysql",
        "service_language": "",
    }
    assert created_db.source == ["metric", "trace"]
    assert created_db.heartbeat["metric"]["last_data_at"] == 160
    assert created_db.heartbeat["trace"]["last_data_at"] == 160

    created_mq = TopoNode.objects.get(topo_key="svc-new-kafka")
    assert created_mq.extra_data == {
        "category": "messaging",
        "kind": "component",
        "predicate_value": "kafka",
        "service_language": "",
    }
    assert created_mq.source == ["metric", "trace"]
    assert created_mq.heartbeat["metric"]["last_data_at"] == 170
    assert created_mq.heartbeat["trace"]["last_data_at"] == 170

    created_remote = TopoNode.objects.get(topo_key="http:remote.example")
    assert created_remote.extra_data == {
        "category": "http",
        "kind": "remote_service",
        "predicate_value": "remote.example",
        "service_language": "",
    }
    assert created_remote.source == ["metric", "trace"]
    assert created_remote.heartbeat["metric"]["last_data_at"] == 180
    assert created_remote.heartbeat["trace"]["last_data_at"] == 180


def test_metric_discover_creates_node_when_only_bk_apm_count_exists() -> None:
    discover = MetricServiceDiscover(datasource())
    series = metric_series(["service_name"], ["svc-only-apm-count"], [[190000, 190]])
    template = {"category": "other", "kind": "service", "predicate_value": "", "service_language": ""}
    with (
        mock.patch(
            "apm.core.discover.metric.service.api.unify_query.query_data_by_promql",
            side_effect=[{"series": []}, {"series": []}, {"series": [series]}],
        ) as query,
        mock.patch.object(TopoNode, "get_empty_extra_data", return_value=template),
    ):
        discover.discover(100, 300)

    assert query.call_count == 3
    created = TopoNode.objects.get(topo_key="svc-only-apm-count")
    assert created.extra_data == template
    assert created.source == ["metric"]
    assert created.heartbeat["metric"]["last_data_at"] == 190
